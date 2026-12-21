"""The Forgejo HTTP client and the choice of credential (epic vergil-project/.github#2172).

:class:`ForgejoClient` is a thin wrapper over the v1 API: one request per call,
no retry, and any status outside the caller's ``ok`` raises
:class:`ForgejoError`. It never follows a redirect, so the token is only ever
sent to the origin it was made for.

:func:`forge_client` picks the machine's one forge credential through
:func:`vergil_tooling.lib.forge_access.in_guest`: in an agent VM the agent's
injected guest token, otherwise the human's own token. It never resolves an
identity and never reads an identity's ``forge_token_path``; in a guest a
missing token is an error naming its path, never a fallback to the host's
credential.
"""

from __future__ import annotations

import json as jsonlib
import re
import urllib.error
import urllib.request
from typing import TYPE_CHECKING, Any, cast

from vergil_tooling.lib import forge_access

if TYPE_CHECKING:
    from email.message import Message
    from pathlib import Path

    from vergil_tooling.lib.epics import IssueRef

API_PREFIX = "/api/v1"
PAGE_LIMIT = 50
# A paged read gives up after this many pages: far above any real list, so a forge that
# never runs out of rows fails loudly instead of looping forever.
MAX_PAGES = 1000
TIMEOUT_SECONDS = 30
# The count of every row a paged list holds, on each page of a paged read.
TOTAL_COUNT_HEADER = "X-Total-Count"


class ForgejoError(Exception):
    """A request the forge answered with a status the caller did not accept, or not at all."""

    def __init__(self, status: int, method: str, path: str, message: str) -> None:
        super().__init__(f"{method} {path}: {status}: {message}")
        self.status = status
        self.method = method
        self.path = path
        self.message = message


class BlockedCloseError(ForgejoError):
    """A close the forge refused because the issue has open dependencies (blockers)."""

    def __init__(
        self, status: int, method: str, path: str, message: str, blockers: list[IssueRef]
    ) -> None:
        super().__init__(status, method, path, message)
        self.blockers = blockers


class ForgeCredentialError(RuntimeError):
    """The forge credential is missing, unreadable or unsafe; the message names its path."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect, so the Authorization header never leaves the origin."""

    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


class ForgejoClient:
    """A client for one forge origin and one token."""

    def __init__(self, origin: str, token: str) -> None:
        if not origin.startswith(("http://", "https://")):
            raise ValueError(f"forge origin {origin!r} must start with http:// or https://")
        self._origin = origin.rstrip("/")
        self._token = token

    def __repr__(self) -> str:
        return f"ForgejoClient({self._origin!r})"

    @property
    def origin(self) -> str:
        """The forge's origin, without a trailing slash."""
        return self._origin

    def request(
        self,
        method: str,
        path: str,
        *,
        json: object | None = None,
        ok: tuple[int, ...] = (200,),
        paged: bool = False,
    ) -> object:
        """Send one request to ``/api/v1<path>`` and return its decoded JSON body.

        A status outside *ok* raises :class:`ForgejoError`, with no retry. An
        empty body is returned as ``None``.

        With ``paged=True`` (a ``GET`` list) pages are read with ``page``/``limit``
        and the concatenated list is returned. A short page is never the end: the
        read stops on an empty page, or, when the forge sends
        :data:`TOTAL_COUNT_HEADER`, once the rows reach that count. A forge that caps
        ``limit`` below :data:`PAGE_LIMIT` is therefore read in full. On an empty
        page with the header present, the rows must equal the count; a count that
        is not an integer, or rows past it, is an error. With no header, the empty
        page ends the read.

        A paged read fails loudly, never truncating or looping: a non-empty page
        that repeats the one before it, or running past :data:`MAX_PAGES`, is a
        :class:`ForgejoError` naming *path*. Only an endpoint that takes
        ``page``/``limit`` may be paged; the issue-comments route does not (see
        :func:`vergil_tooling.lib.forgejo.issues.list_comments`).
        """
        if not path.startswith("/"):
            raise ValueError(f"forge path {path!r} must start with '/'")
        if not paged:
            value, _ = self._fetch(method, path, path, json, ok)
            return value
        rows: list[object] = []
        previous: list[object] | None = None
        for page in range(1, MAX_PAGES + 1):
            sep = "&" if "?" in path else "?"
            got, headers = self._fetch(
                method, f"{path}{sep}page={page}&limit={PAGE_LIMIT}", path, json, ok
            )
            if not isinstance(got, list):
                raise ForgejoError(200, method, path, "a paged read did not return a list")
            total = _total_count(method, path, headers)
            if not got:
                if total is not None and len(rows) != total:
                    message = (
                        f"the paged read returned {len(rows)} rows but "
                        f"{TOTAL_COUNT_HEADER} says {total}"
                    )
                    raise ForgejoError(200, method, path, message)
                return rows
            if got == previous:
                message = f"page {page} repeats page {page - 1}; the forge ignores paging"
                raise ForgejoError(200, method, path, message)
            rows.extend(got)
            previous = got
            if total is not None:
                if len(rows) > total:
                    message = (
                        f"the paged read returned {len(rows)} rows, more than "
                        f"{TOTAL_COUNT_HEADER} says ({total})"
                    )
                    raise ForgejoError(200, method, path, message)
                if len(rows) == total:
                    return rows
        raise ForgejoError(200, method, path, f"a paged read ran past {MAX_PAGES} pages")

    def request_bytes(self, path: str, *, ok: tuple[int, ...] = (200,)) -> bytes:
        """``GET`` ``/api/v1<path>`` and return the body undecoded (a raw file or an archive).

        A status outside *ok* raises :class:`ForgejoError`, with no retry, and a
        redirect is never followed, as for :meth:`request`.
        """
        if not path.startswith("/"):
            raise ValueError(f"forge path {path!r} must start with '/'")
        _, raw, _ = self._exchange("GET", path, path, None, ok)
        return raw

    def _fetch(  # noqa: PLR0913
        self,
        method: str,
        path: str,
        shown: str,
        body: object | None,
        ok: tuple[int, ...],
    ) -> tuple[object, Message]:
        """Send one request; return its decoded JSON body (``None`` when empty) and its headers."""
        status, raw, headers = self._exchange(method, path, shown, body, ok)
        if not raw:
            return None, headers
        try:
            return jsonlib.loads(raw), headers
        except ValueError as exc:
            raise ForgejoError(status, method, shown, "the response is not JSON") from exc

    def _exchange(  # noqa: PLR0913
        self,
        method: str,
        path: str,
        shown: str,
        body: object | None,
        ok: tuple[int, ...],
    ) -> tuple[int, bytes, Message]:
        data = None if body is None else jsonlib.dumps(body).encode()
        req = urllib.request.Request(  # noqa: S310 - the origin is checked to be http(s)
            f"{self._origin}{API_PREFIX}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"token {self._token}",
                "Accept": "application/json",
                **({"Content-Type": "application/json"} if data is not None else {}),
            },
        )
        try:
            with _OPENER.open(req, timeout=TIMEOUT_SECONDS) as resp:
                status, raw, headers = resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as exc:
            status, raw, headers = exc.code, exc.read(), exc.headers
        except (urllib.error.URLError, OSError) as exc:
            raise ForgejoError(0, method, shown, f"request failed: {exc}") from exc
        if status not in ok:
            raise ForgejoError(status, method, shown, _message(raw))
        return int(status), bytes(raw), cast("Message", headers)


def _total_count(method: str, path: str, headers: Message) -> int | None:
    """The :data:`TOTAL_COUNT_HEADER` count of a page, or ``None`` when it is absent."""
    raw = headers.get(TOTAL_COUNT_HEADER)
    if raw is None:
        return None
    digits = raw.strip()
    if re.fullmatch(r"[0-9]+", digits) is None:
        raise ForgejoError(200, method, path, f"{TOTAL_COUNT_HEADER} {raw!r} is not a count")
    return int(digits)


def _message(raw: bytes) -> str:
    """The forge's own error message, or the body text when it is not JSON."""
    text = raw.decode(errors="replace").strip()
    try:
        parsed = jsonlib.loads(text)
    except ValueError:
        return text or "(no message)"
    if isinstance(parsed, dict) and isinstance(parsed.get("message"), str):
        return str(parsed["message"])
    return text or "(no message)"


# -- response rows -----------------------------------------------------------
#
# The forge's rows are data from outside the tooling: a reshaped row must raise a
# ForgejoError naming the ref (*what*) and the key, never a raw KeyError or TypeError.


def as_object(value: object, what: str) -> dict[str, Any]:
    """*value* as a JSON object; any other shape is a :class:`ForgejoError` naming *what*."""
    if not isinstance(value, dict):
        message = f"the forge returned {type(value).__name__} for {what}, not an object"
        raise ForgejoError(200, "GET", what, message)
    return cast("dict[str, Any]", value)


def as_rows(value: object, what: str) -> list[dict[str, Any]]:
    """Every row of a list read, each an object; *what* names the ref or repo read.

    *value* is a list already: the paged read and the comments read check that first.
    """
    return [as_object(row, what) for row in cast("list[object]", value)]


def row_field(row: object, key: str, what: str, *, nullable: bool = False) -> Any:
    """``row[key]``, which must be present; a null is refused unless *nullable*."""
    obj = as_object(row, what)
    if key not in obj:
        raise ForgejoError(200, "GET", what, f"the forge row for {what} has no {key!r}")
    if obj[key] is None and not nullable:
        raise ForgejoError(200, "GET", what, f"the forge row for {what} has a null {key!r}")
    return obj[key]


def row_text(row: object, key: str, what: str) -> str:
    """A required string field of a row."""
    value = row_field(row, key, what)
    if not isinstance(value, str):
        raise ForgejoError(200, "GET", what, f"the forge row for {what} has a non-text {key!r}")
    return value


def row_int(row: object, key: str, what: str) -> int:
    """A required integer field of a row (a boolean is not one)."""
    value = row_field(row, key, what)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ForgejoError(200, "GET", what, f"the forge row for {what} has a non-integer {key!r}")
    return value


def row_object(row: object, key: str, what: str) -> dict[str, Any]:
    """A required nested object field of a row."""
    return as_object(row_field(row, key, what), what)


def row_list(row: object, key: str, what: str) -> list[dict[str, Any]]:
    """A required list field of a row, each entry an object."""
    value = row_field(row, key, what)
    if not isinstance(value, list):
        raise ForgejoError(200, "GET", what, f"the forge row for {what} has a non-list {key!r}")
    return [as_object(entry, what) for entry in cast("list[object]", value)]


def _read_token(path: Path, who: str) -> str:
    """Return the token in *path*, a mode-0600 file that must hold one; else name the path."""
    try:
        mode = path.stat().st_mode & 0o777
        text = path.read_text().strip()
    except OSError as exc:
        raise ForgeCredentialError(f"the {who} forge token {path} is unreadable: {exc}") from exc
    if mode != 0o600:
        raise ForgeCredentialError(
            f"the {who} forge token {path} is mode {mode:04o}; it must be 0600"
        )
    if not text:
        raise ForgeCredentialError(f"the {who} forge token {path} holds no token")
    return text


def machine_token() -> str:
    """Return this machine's own forge token: the agent's in a guest, else the human's.

    In a guest (:func:`forge_access.in_guest`) it is the agent's
    ``~/.config/vergil/forge-token``; on the host it is the human's
    ``~/.config/vergil/forge-human-token``. Raises :class:`ForgeCredentialError`
    naming the token path when it is missing, not mode 0600 or empty; the other
    path is never read, and no identity's ``forge_token_path`` is ever opened.
    """
    if forge_access.in_guest():
        return _read_token(forge_access.guest_token_path(), "guest")
    return _read_token(forge_access.human_token_path(), "human")


def forge_client() -> ForgejoClient:
    """Return a client for the machine's forge, with this machine's own credential.

    The token is :func:`machine_token`. The origin is the services host's
    ``services-forge-origin`` file, which ``inject_forge_access`` also writes
    into every guest.
    """
    token = machine_token()
    origin = forge_access.read_forge_origin(forge_access.services_forge_origin_path())
    return ForgejoClient(origin, token)
