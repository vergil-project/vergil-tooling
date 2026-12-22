"""GitHub CLI (``gh``) subprocess wrappers.

All functions that use ``check=True`` retry transparently on transient
GitHub API errors (HTTP 401, 502, 503, 504, 429, GraphQL "Something went
wrong while executing your query", and ``net/http``
transport failures such as TLS handshake/i/o timeouts, connection
refused, DNS lookup failures, and EOF) with exponential backoff.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import http.client
import json
import logging
import os
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast

from vergil_tooling.lib import forge_access, gh_version, linkage, retry
from vergil_tooling.lib.process_errors import error_text, failure_detail, failure_message
from vergil_tooling.lib.ref_refusal import ruleset_hint

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Generator, Iterable, Iterator, Sequence

log = logging.getLogger(__name__)

_token_cache: dict[str, tuple[str, float]] = {}
_installation_cache: dict[str, str] | None = None

# The owner whose App installation should mint tokens for lib calls made in
# the current context. Set by commands that act on an EXPLICIT cross-org
# target (a --repo/--owner/--org/--epic/--task argument) via target_org();
# read by _gh_env() at call time so it propagates through any call depth
# (epics, roadmap, …) without re-plumbing each function. Unset (None) keeps
# the historical behavior: resolve the org from the cwd git remote. See #2070.
_target_org: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "vrg_target_org", default=None
)


class TokenProvider(Protocol):  # pragma: no cover
    """A source of the GitHub token every ``gh`` and ``git`` call starts with.

    :meth:`token` returns the token that is current at the moment of the call,
    renewing it first when it is due (``app_token.AppTokenSource``, epic
    vergil-project/.github#1168).
    """

    def token(self) -> str: ...


# The registered token source (#4496). When set, _gh_env() and git._git_env()
# take every call's token from it, and the retrying callers rebuild their
# environment for every attempt, so a renewal reaches the next call even in
# the middle of a long wait_for_checks poll. Unset (None) keeps every call
# exactly as it was before token sources existed.
_token_source: contextvars.ContextVar[TokenProvider | None] = contextvars.ContextVar(
    "vrg_token_source", default=None
)

# The agent App mode's settings (_load_app_config). A token source refuses to
# run alongside them, so its repo-scoped tokens and the App mode's cached
# installation-wide tokens can never mix (spec §6.1).
_APP_MODE_ENV_VARS = ("VRG_APP_ID", "VRG_PRIVATE_KEY_PATH")


class TokenSourceConflictError(RuntimeError):
    """A token source is registered while the agent App mode is configured."""


def _refuse_app_mode() -> None:
    """Raise :class:`TokenSourceConflictError` if an App-mode variable is set."""
    for name in _APP_MODE_ENV_VARS:
        if name in os.environ:
            msg = (
                f"a token source is registered but {name} is set: the token source "
                "and the agent App mode cannot both be configured. Unset "
                f"{name} for this run."
            )
            raise TokenSourceConflictError(msg)


def set_token_source(source: TokenProvider | None) -> None:
    """Register *source* for every later ``gh`` and ``git`` call; ``None`` clears it.

    Raises :class:`TokenSourceConflictError`, registering nothing, when the
    agent App mode is configured (``VRG_APP_ID`` or ``VRG_PRIVATE_KEY_PATH``).
    """
    if source is not None:
        _refuse_app_mode()
    _token_source.set(source)


@contextlib.contextmanager
def token_source(source: TokenProvider | None) -> Generator[None]:
    """Register *source* for the block and restore the previous source on exit.

    Refuses as :func:`set_token_source` does.
    """
    if source is not None:
        _refuse_app_mode()
    handle = _token_source.set(source)
    try:
        yield
    finally:
        _token_source.reset(handle)


def has_token_source() -> bool:
    """True when a token source is registered."""
    return _token_source.get() is not None


def registered_token() -> str | None:
    """The registered source's current token, or ``None`` when none is registered.

    Checked on every call, not only at registration: an App-mode variable
    set later still raises :class:`TokenSourceConflictError`.
    """
    source = _token_source.get()
    if source is None:
        return None
    _refuse_app_mode()
    return source.token()


class NoInstallationError(Exception):
    """The GitHub App has no installation for the requested owner."""

    def __init__(self, org: str, known: list[str]) -> None:
        super().__init__(f"no App installation for owner {org!r}")
        self.org = org
        self.known = known


class AppAuthError(Exception):
    """GitHub App credentials are configured but no installation token could be minted.

    Raised instead of falling back to ambient ``gh`` auth (#3214). On a host
    where a human is logged in to ``gh``, that fallback let an agent whose App
    key was broken (rotated away, unreadable, rejected) silently act as the
    human, bypassing the user/audit App permission model.

    Deliberately *not* a :class:`subprocess.CalledProcessError`: handlers that
    interpret ``gh`` failures (transient-retry classification, "not found"
    probes such as :func:`repo_exists`) must never mistake a broken credential
    for an API answer. If a command's ``main`` lets it escape, the
    :func:`vergil_tooling.lib.cli.cli_main` boundary prints it as
    :func:`app_auth_message` instead of a traceback and exits 1.
    """

    def __init__(self, org: str, app_id: str, key_path: Path, detail: str) -> None:
        super().__init__(f"GitHub App authentication failed for owner {org!r}: {detail}")
        self.org = org
        self.app_id = app_id
        self.key_path = key_path
        self.detail = detail


class NoTargetOrgError(AppAuthError):
    """GitHub App credentials are configured but no target org could be determined.

    The App token is minted per installation, and the installation is chosen
    by the target org: an explicit owner (``-R owner/repo``, a
    :func:`target_org` context, a clone URL) or the cwd repo's ``origin``
    remote. With neither, no App token can be selected, and returning
    ``None`` would let ``gh``/``git`` use ambient auth (a human's login)
    silently (#3217). A subclass of :class:`AppAuthError` so every existing
    App-auth failure handler covers it.
    """

    def __init__(self, app_id: str, key_path: Path, detail: str | None = None) -> None:
        super().__init__(
            "",
            app_id,
            key_path,
            detail
            or (
                "no target org could be determined (no explicit owner was given and "
                "the current directory is not a repo with a GitHub 'origin' remote)"
            ),
        )


def app_auth_message(exc: AppAuthError) -> str:
    """A consistent, actionable message for a failed App token mint."""
    if isinstance(exc, NoTargetOrgError):
        return (
            f"GitHub App mode is configured (App ID {exc.app_id}, private key "
            f"{exc.key_path}) but {exc.detail}.\n"
            "Refusing to fall back to ambient gh auth, which would act under a "
            "different identity. Run the command inside a repo whose 'origin' "
            "remote is on GitHub, or name the target explicitly (for example "
            "pass -R owner/repo to vrg-gh)."
        )
    return (
        f"GitHub App authentication failed for owner '{exc.org}' "
        f"(App ID {exc.app_id}, private key {exc.key_path}): {exc.detail}\n"
        "Refusing to fall back to ambient gh auth, which would act under a "
        "different identity. Check that the private key file exists, is "
        "readable, and is a key the App still accepts (it may have been "
        "rotated or deleted on GitHub), and that the App ID is correct."
    )


def _load_app_config() -> tuple[str, Path] | None:
    """Read GitHub App credentials from env vars or ~/.config/vergil/.

    Returns ``(app_id, key_path)`` or ``None`` when App mode is
    not configured.
    """
    app_id = os.environ.get("VRG_APP_ID", "")
    key_path_str = os.environ.get("VRG_PRIVATE_KEY_PATH", "")

    if app_id and key_path_str:
        return app_id, Path(key_path_str).expanduser()

    env_file = Path.home() / ".config" / "vergil" / "app.env"
    key_file = Path.home() / ".config" / "vergil" / "app.pem"
    if not env_file.exists() or not key_file.exists():
        return None

    values: dict[str, str] = {}
    for line in env_file.read_text().splitlines():
        stripped = line.strip()
        if "=" in stripped and not stripped.startswith("#"):
            k, v = stripped.split("=", 1)
            values[k.strip()] = v.strip()

    app_id = app_id or values.get("APP_ID", "")

    if not app_id:
        return None

    return app_id, key_file


# The github.com part of a remote URL, in the forms git accepts: a URL
# (``https``, ``http``, ``ssh``, ``git``, ``git+ssh`` or ``ssh+git``, with an
# optional user and port) or scp-style ``[user@]github.com:``. The user part
# excludes ``@``, ``/``, ``?``, ``#``, ``\`` and whitespace, so the host matched
# is the host a URL parser sees (``https://evil.example#@github.com/o/r`` is on
# evil.example, not github.com).
_GITHUB_URL_HOST = r"(?:https?|ssh|git|git\+ssh|ssh\+git)://(?:[^@/?#\\\s]+@)?github\.com(?::\d+)?"
_GITHUB_SCP_HOST = r"(?:[^@/:?#\\\s]+@)?github\.com:"
# A remote URL on github.com, whatever its path.
_GITHUB_HOST_RE = re.compile(rf"^(?:{_GITHUB_URL_HOST}(?:/|$)|{_GITHUB_SCP_HOST})", re.IGNORECASE)
# A remote URL naming one repo on github.com: the path is exactly
# ``<owner>/<repo>``, with an optional ``.git`` and trailing slash (and, in the
# scp form, an optional leading slash, which GitHub serves too).
_GITHUB_REMOTE_RE = re.compile(
    rf"^(?:{_GITHUB_URL_HOST}/|{_GITHUB_SCP_HOST}/?)"
    r"(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)


def github_remote_repo(url: str) -> str | None:
    """``owner/repo`` of a github.com remote *url*, or ``None`` if it names none.

    The one parser of GitHub remote URLs, shared with :func:`is_github_url`
    (which reads the same host grammar) and used by :func:`detect_org` and
    ``vrg-promote``, so they agree on which URLs are on github.com. It never
    echoes *url*, which can carry credentials; a caller refusing a ``None``
    must not echo it either.
    """
    m = _GITHUB_REMOTE_RE.match(url.strip())
    if m is None:
        return None
    return f"{m.group('owner')}/{m.group('repo')}"


def detect_org(*, cwd: str | Path | None = None) -> str | None:
    """Detect the GitHub org from a checkout's ``origin`` remote.

    *cwd* names the checkout to read (default: the current directory), so a
    caller acting on another clone resolves that clone's org rather than the
    org of the directory it was started in (#3463). ``None`` when origin
    cannot be read or is not a repo on github.com (see
    :func:`github_remote_repo`).
    """
    try:
        result = subprocess.run(  # noqa: S603
            ["git", "remote", "get-url", "origin"],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
            cwd=cwd,
        )
    except subprocess.CalledProcessError, FileNotFoundError:
        return None
    repo = github_remote_repo(result.stdout)
    if repo is None:
        return None
    return repo.split("/", 1)[0]


def is_github_url(url: str) -> bool:
    """True when the remote *url* points at github.com, whatever its path.

    Broader than :func:`github_remote_repo` on purpose: a remote on github.com
    whose path names no ``owner/repo`` still counts, so :func:`has_github_remote`
    fails closed on it rather than hand it to ambient auth (#3217). The host
    grammar is the same, so the two never disagree on the host.
    """
    return bool(_GITHUB_HOST_RE.match(url.strip()))


def has_github_remote(*, cwd: str | Path) -> bool:
    """True when any remote of the checkout at *cwd* points at github.com.

    Reads ``git remote -v``, whose URLs have ``url.*.insteadOf`` rewrites
    applied, so a remote rewritten onto GitHub counts. A *cwd* that is not a
    readable checkout raises ``CalledProcessError`` rather than reading as "no
    GitHub remote".
    """
    result = subprocess.run(  # noqa: S603
        ["git", "remote", "-v"],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
        cwd=cwd,
    )
    return any(
        is_github_url(fields[1])
        for fields in (line.split() for line in result.stdout.splitlines())
        if len(fields) >= 2
    )


def repo_installation_token(repo: str | Path) -> str | None:
    """Return the installation token for git run against the checkout *repo*.

    The token of *repo*'s own ``origin`` org, never the CWD's (#3463): a ``git
    -C <repo>`` call in a multi-repo sweep must not borrow the org of the
    directory it was started in. A checkout with no remote on github.com gets
    ``None`` — there is nothing on GitHub to authenticate, and the token header
    is scoped to ``https://github.com/`` anyway (#3624). A checkout that does
    have a GitHub remote but no org readable from ``origin`` raises
    :class:`NoTargetOrgError` in App mode rather than return ``None``, which
    would hand the call to ambient auth (#3217).
    """
    org = detect_org(cwd=repo)
    if org is not None:
        return get_installation_token(org)
    if not has_github_remote(cwd=repo):
        return None
    config = _load_app_config()
    if config is None:
        return None
    raise NoTargetOrgError(
        *config,
        f"{repo} has a remote on GitHub but no GitHub org could be read from its 'origin' remote",
    )


@functools.cache
def _repo_probe(name_with_owner: str) -> str:
    """Return *name_with_owner*'s ``nameWithOwner`` as GitHub reports it.

    The existence probe under :func:`repo_exists`; it requests the name and
    nothing else. Fail-loud: a ``gh`` error (missing repo, auth, network)
    propagates as :class:`GitHubAPIError` from :func:`read_output`, and an
    empty result is also an error. Memoized per process, so an audit or
    roadmap sweep probes each repo once; an error is never memoized.
    """
    data = read_json("repo", "view", name_with_owner, "--json", "nameWithOwner")
    found = data.get("nameWithOwner") if isinstance(data, dict) else None
    if not isinstance(found, str) or not found:
        raise GitHubAPIError(
            1,
            f"gh repo view {name_with_owner} --json nameWithOwner",
            "empty or missing nameWithOwner",
        )
    return found


def repo_exists(owner: str, name: str) -> bool:
    """True iff ``<owner>/<name>`` is a real repository the caller can see.

    A direct existence probe, not list membership. No silent failure: only
    GitHub's genuine "not found" answer yields False, and every other error
    (auth, network, rate limit) propagates.
    """
    try:
        _repo_probe(f"{owner}/{name}")
    except GitHubAPIError as exc:
        if is_repo_not_found(exc):
            return False
        raise
    return True


def repo_is_archived(owner: str, name: str) -> bool:
    """True iff ``<owner>/<name>`` is archived, so GitHub refuses every write to it.

    Read fresh on every call, never memoized: a repo being retired is archived
    while the fleet's automation still runs against it (#5212). Fail-loud: a
    ``gh`` error propagates as :class:`GitHubAPIError`, and an answer with no
    boolean ``isArchived`` raises it too, rather than read as not archived.
    """
    data = read_json("repo", "view", f"{owner}/{name}", "--json", "isArchived")
    archived = data.get("isArchived") if isinstance(data, dict) else None
    if not isinstance(archived, bool):
        raise GitHubAPIError(
            1,
            f"gh repo view {owner}/{name} --json isArchived",
            "missing or non-boolean isArchived",
        )
    return archived


def is_archived_repo_refusal(exc: GitHubAPIError) -> bool:
    """True when *exc* is GitHub's refusal to write to an archived repository.

    Matches only its "Repository was archived so is read-only" answer; every
    other failure is False, so it is never taken for this one.
    """
    detail = ((exc.stderr or "") + (exc.stdout or "")).lower()
    return "repository was archived so is read-only" in detail


def is_repo_not_found(exc: GitHubAPIError) -> bool:
    """True when *exc* is GitHub's genuine "repository does not exist" answer.

    Matches ``gh repo view``'s GraphQL "Could not resolve to a Repository" and a
    REST "Not Found"; every other failure (auth, network, rate limit) is False.
    """
    detail = ((exc.stderr or "") + (exc.stdout or "")).lower()
    return "could not resolve to a repository" in detail or "not found" in detail


def _jwt_api_request(endpoint: str, jwt_token: str, *, method: str = "GET") -> Any:
    """Make a GitHub API request with JWT Bearer authentication.

    The ``gh`` CLI sends ``GH_TOKEN`` values as ``Authorization: token``
    but GitHub requires JWTs to use ``Authorization: Bearer``.

    A transient HTTP error (see :func:`_is_retryable_jwt_status`) is retried
    with :func:`retry.compute_delay` backoff, each retry logged with its
    request ID, up to :data:`retry.MAX_RETRIES` times (#4168). So is a
    transient network error (see :func:`_is_retryable_jwt_network_error`),
    with the same backoff and bound (#4186). The last error, or any other
    one, is raised unchanged. The whole backoff stays well inside the JWT's
    lifetime, so a retry never sends an expired JWT.
    """
    url = f"https://api.github.com{endpoint}"
    data = b"" if method == "POST" else None
    req = urllib.request.Request(url, method=method, data=data)  # noqa: S310
    req.add_header("Authorization", f"Bearer {jwt_token}")
    req.add_header("Accept", "application/vnd.github+json")

    for attempt in range(retry.MAX_RETRIES + 1):
        try:
            with urllib.request.urlopen(req) as resp:  # noqa: S310
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            if attempt == retry.MAX_RETRIES or not _is_retryable_jwt_status(exc.code):
                raise
            delay = retry.compute_delay(attempt)
            log.warning(
                "GitHub App installation request failed with %s on %s%s (attempt %d/%d), "
                "retrying in %.1fs",
                exc,
                endpoint,
                _request_id_suffix(exc),
                attempt + 1,
                retry.MAX_RETRIES + 1,
                delay,
            )
            exc.close()
            time.sleep(delay)
        except OSError as exc:
            if attempt == retry.MAX_RETRIES or not _is_retryable_jwt_network_error(exc):
                raise
            delay = retry.compute_delay(attempt)
            log.warning(
                "GitHub App installation request failed with %s on %s (attempt %d/%d), "
                "retrying in %.1fs",
                exc,
                endpoint,
                attempt + 1,
                retry.MAX_RETRIES + 1,
                delay,
            )
            time.sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover


def _is_retryable_jwt_network_error(exc: OSError) -> bool:
    """True for a network-level failure that may be a blip on the App token path.

    The ``urllib`` counterparts of the transport failures
    :mod:`vergil_tooling.lib.retry` retries for ``gh`` (#4186): a timeout, a
    reset, refused or dropped connection, a DNS lookup failure and a TLS
    connection cut off mid-handshake (``EOF``). ``urlopen`` wraps a failure
    while connecting in a :class:`urllib.error.URLError` whose ``reason`` is
    the socket error, so that reason is what is judged; one raised while
    reading the response arrives bare. Any other error (a certificate that
    fails to verify, a malformed URL) fails at once.
    """
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    return isinstance(reason, TimeoutError | ConnectionError | socket.gaierror | ssl.SSLEOFError)


def _is_retryable_jwt_status(status: int) -> bool:
    """True for an HTTP status that may be a GitHub-side blip on the App token path.

    A 401 is retried as :mod:`vergil_tooling.lib.retry` retries it for ``gh``:
    GitHub intermittently rejects valid credentials (the 2026-11-08 prune
    failure, #4168), and a 401 is refused before anything is minted. A 429 and
    any 5xx are retried too: a repeated token exchange only mints another
    short-lived token, so even a 500 that landed server-side is harmless. Any
    other status (403, 404, 422 ...) is an answer and fails at once. A key
    GitHub truly rejects still fails, once :data:`retry.MAX_RETRIES` retries
    have run out.
    """
    return status in {401, 429} or 500 <= status <= 599  # noqa: PLR2004


def _request_id_suffix(exc: urllib.error.HTTPError) -> str:
    """`` (request ID <id>)`` from GitHub's ``X-GitHub-Request-Id`` header, or ``""``.

    The ID is what GitHub needs to trace a failed request, and the only way to
    tell a GitHub-side failure from a local one after the fact (#4168).
    """
    request_id = exc.headers.get("X-GitHub-Request-Id") if exc.headers else None
    return f" (request ID {request_id})" if request_id else ""


_JWT_ERROR_MESSAGE_MAX = 300


def _jwt_http_error_detail(exc: urllib.error.HTTPError) -> str:
    """Describe a rejected JWT request: status, endpoint and GitHub's message.

    A bare ``HTTP Error 401: Unauthorized`` cannot tell a JWT claim GitHub
    judged out of range (clock skew) from a key it no longer accepts; the
    response's JSON ``message`` names the cause (#3825), and its
    ``X-GitHub-Request-Id`` header lets GitHub trace the request (#4168). The
    request URL, the request ID and the error body carry neither the JWT nor a
    token. An unreadable or
    non-JSON body is reported as such rather than dropped.
    """
    path = urllib.parse.urlsplit(exc.url or "").path or "(unknown endpoint)"
    base = f"{exc} on {path}{_request_id_suffix(exc)}"
    try:
        body = exc.read()
    except (OSError, http.client.HTTPException) as read_exc:
        return f"{base} (response body unreadable: {read_exc})"
    try:
        data = json.loads(body)
    except ValueError:
        return f"{base} (response body was not JSON)" if body else base
    message = data.get("message") if isinstance(data, dict) else None
    if not isinstance(message, str) or not message:
        return base
    return f"{base}: GitHub said: {message[:_JWT_ERROR_MESSAGE_MAX]}"


def _resolve_installations(jwt_token: str) -> dict[str, str]:
    """Fetch all App installations and return an org → installation ID map."""
    global _installation_cache  # noqa: PLW0603
    if _installation_cache is not None:
        return _installation_cache

    data = _jwt_api_request("/app/installations", jwt_token)

    mapping: dict[str, str] = {}
    for item in data:
        login = item.get("account", {}).get("login", "")
        inst_id = item.get("id")
        if login and inst_id is not None:
            mapping[login] = str(inst_id)

    _installation_cache = mapping
    return mapping


def _installation_for(installations: dict[str, str], org: str) -> str | None:
    """Return *org*'s installation ID from *installations*, ignoring case.

    GitHub treats owner logins case-insensitively, so ``Vergil-Project``
    names the same owner as ``vergil-project``; the map is keyed by each
    installation's login as GitHub spells it (#5053).
    """
    wanted = org.casefold()
    for login, installation_id in installations.items():
        if login.casefold() == wanted:
            return installation_id
    return None


# GitHub rejects an App JWT with 401 when its ``iat`` is in the future or its
# ``exp`` is more than 10 minutes ahead, both judged by GitHub's clock. The
# ``iat`` backdate covers a local clock running behind; the ``exp`` margin
# covers one running ahead. An ``exp`` of exactly ``now + 600`` had no margin:
# a local clock even a fraction of a second fast (``int()`` truncation decides
# per call) made some mints fail with a bare 401 (#3825).
_JWT_CLOCK_SKEW_SECS = 60
_JWT_LIFETIME_SECS = 600 - _JWT_CLOCK_SKEW_SECS


def _generate_jwt(app_id: str, key_path: Path) -> str:
    """Generate an RS256 JWT for GitHub App authentication.

    Uses ``openssl`` for RSA signing to avoid adding a
    cryptography dependency. ``iat`` is backdated and ``exp`` kept short of
    GitHub's 10-minute ceiling by the same clock-skew allowance.
    """
    import base64 as _b64

    def b64url(data: bytes) -> str:
        return _b64.urlsafe_b64encode(data).rstrip(b"=").decode()

    now = int(time.time())
    header = b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claims = {
        "iat": now - _JWT_CLOCK_SKEW_SECS,
        "exp": now + _JWT_LIFETIME_SECS,
        "iss": int(app_id),
    }
    payload = b64url(json.dumps(claims).encode())

    signing_input = f"{header}.{payload}"

    result = subprocess.run(  # noqa: S603
        [  # noqa: S607
            "openssl",
            "dgst",
            "-sha256",
            "-sign",
            str(key_path),
            "-binary",
        ],
        input=signing_input.encode(),
        capture_output=True,
        check=True,
    )

    signature = b64url(result.stdout)
    return f"{header}.{payload}.{signature}"


def get_installation_token(
    org: str | None = None, *, require_installation: bool = False
) -> str | None:
    """Return a GitHub App installation token, or ``None`` if not in App mode.

    Resolves the installation ID dynamically by calling
    ``GET /app/installations`` and matching the org in any case. If *org* is
    ``None``, detects it from the current repo's git remote.
    Tokens are cached per-org for 55 minutes.

    When App credentials are configured, a failure to mint the token
    (JWT signing, installation lookup, token exchange, or an unusable
    response) raises :class:`AppAuthError` — it never returns ``None``,
    because ``None`` means "use ambient gh auth", which may be a
    different identity (#3214).

    With *require_installation*, an org that has no App installation
    raises :class:`NoInstallationError` instead of returning ``None``
    — an App token minted for a different installation cannot write
    to the requested owner's repos or use the permissions granted
    there, so silently falling back would mask the failure as a
    missing grant. Without it, a
    no-installation org still returns ``None`` (with a warning): the
    cwd-scoped callers (#2070 kept ``vrg-finalize-pr`` on it
    deliberately, and anonymous ``git fetch`` of public repos) depend on
    that path; ``vrg-epic-audit`` left it in #3513 and scopes every read
    to the audited org. Without App credentials
    configured, ``None`` is returned (ambient gh auth is the human-mode
    path and is not installation-scoped).

    When App credentials are configured but no org is given and none can
    be detected from the cwd remote, :class:`NoTargetOrgError` is raised:
    there is no installation to mint for, and ``None`` would silently hand
    the call to ambient auth (#3217).
    """
    if org is None:
        org = detect_org()
    if org is None:
        no_org_config = _load_app_config()
        if no_org_config is None:
            return None
        raise NoTargetOrgError(*no_org_config)

    cached = _token_cache.get(org)
    if cached is not None:
        token, expiry = cached
        if time.time() < expiry:
            return token

    config = _load_app_config()
    if config is None:
        return None

    app_id, key_path = config
    try:
        jwt_token = _generate_jwt(app_id, key_path)

        installations = _resolve_installations(jwt_token)
        installation_id = _installation_for(installations, org)
        if not installation_id:
            if require_installation:
                raise NoInstallationError(org, sorted(installations))
            _warn_no_installation_fallback(org, sorted(installations))
            return None

        data = _jwt_api_request(
            f"/app/installations/{installation_id}/access_tokens",
            jwt_token,
            method="POST",
        )
    except (subprocess.CalledProcessError, OSError, ValueError) as exc:
        if isinstance(exc, subprocess.CalledProcessError):
            output = exc.stderr or b""
            if isinstance(output, bytes):
                output = output.decode(errors="replace")
            detail = output.strip() or failure_message(exc)
        elif isinstance(exc, urllib.error.HTTPError):
            detail = _jwt_http_error_detail(exc)
        else:
            detail = str(exc)
        raise AppAuthError(org, app_id, key_path, detail) from exc

    minted = data.get("token") if isinstance(data, dict) else None
    if not isinstance(minted, str) or not minted:
        # An empty GH_TOKEN makes gh use its stored login, so never hand one out.
        missing = "token exchange response carried no installation token"
        raise AppAuthError(org, app_id, key_path, missing)
    _token_cache[org] = (minted, time.time() + 3300)
    return minted


_warned_no_installation: set[str] = set()


def _warn_no_installation_fallback(org: str, known: list[str]) -> None:
    """Warn (once per owner) that a cwd-scoped call is using ambient auth.

    The App has no installation for *org*, so no App token can reach it.
    Cwd-scoped callers keep the historical ambient fallback (see
    :func:`get_installation_token`); the warning keeps that identity switch
    visible rather than silent.
    """
    if org in _warned_no_installation:
        return
    _warned_no_installation.add(org)
    log.warning(
        "GitHub App has no installation for owner %r (known: %s); using ambient gh/git auth for it",
        org,
        ", ".join(known) or "none",
    )


def is_app_mode() -> bool:
    """Return True when running with GitHub App credentials.

    True in either of two cases:

    1. vergil-tooling holds the App private key and mints its own
       installation token (``_load_app_config`` finds credentials).
    2. The ambient token ``gh`` will use is already a GitHub App
       installation token (``ghs_`` prefix) — e.g. one minted upstream
       by ``actions/create-github-app-token`` and passed in as
       ``GH_TOKEN``.

    GitHub App installation tokens cannot read ruleset ``bypass_actors``
    (the API returns an empty list regardless of the real configuration),
    so the audit must skip that comparison whenever either case holds.
    Case 2 is the path used by the reusable ops workflows, which mint the
    token in a separate step rather than handing the private key to
    vergil-tooling.
    """
    if _load_app_config() is not None:
        return True
    # ``gh`` resolves GH_TOKEN ahead of GITHUB_TOKEN; mirror that order.
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    return token.startswith("ghs_")


# The release-time tools that read GitHub on purpose, so they stay allowed in a
# forge clone: releases and read-only release evidence stay GitHub-side (spec
# section 7.11 of vergil-project/.github epics/2172-forgejo-migration/spec.md).
# ``vrg-release`` and every ``vrg-release-*`` tool are allowed too; see
# :func:`forge_clone_allows`.
FORGE_CLONE_ALLOWED_TOOLS: frozenset[str] = frozenset({"vrg-ci-evidence", "vrg-docs-stage"})

_FORGE_CLONE_RELEASE_PREFIX = "vrg-release-"


def forge_clone_allows(tool: str) -> bool:
    """Whether *tool* may read or write GitHub from a forge clone.

    Allowed: the names in :data:`FORGE_CLONE_ALLOWED_TOOLS`, ``vrg-release``
    and any ``vrg-release-*`` tool. Every other name is refused, including a
    near miss such as ``vrg-releasefoo``.
    """
    return (
        tool in FORGE_CLONE_ALLOWED_TOOLS
        or tool == "vrg-release"
        or tool.startswith(_FORGE_CLONE_RELEASE_PREFIX)
    )


def calling_tool() -> str:
    """The name of the running tool, from ``sys.argv[0]``.

    A ``.py`` suffix is dropped and ``_`` becomes ``-``, so the module run as
    ``vrg_release.py`` and the console script ``vrg-release`` both give
    ``vrg-release``.
    """
    name = Path(sys.argv[0]).name
    name = name.removesuffix(".py")
    return name.replace("_", "-")


class ForgeCloneError(SystemExit):
    """A GitHub item operation refused because the clone's origin is on the local forge.

    A ``SystemExit`` on purpose: it is not an ``Exception``, so no caller's
    ``except Exception`` handler can swallow it (no silent failure). Uncaught,
    it prints the message to stderr and exits 1.
    """

    def __init__(self, tool: str) -> None:
        name = tool or "this tool"
        super().__init__(
            f"ERROR: {name}: this clone's origin is on the local forge, and the GitHub "
            "copy of its repositories is not the live one, so a GitHub item operation "
            "is refused here. Use vrg-forge-issue for issues and vrg-forge-pr for pull "
            f"requests. {name} has no forge path yet, so it stays refused in a forge clone."
        )


def refuse_in_forge_clone() -> None:
    """Refuse a GitHub item operation when the cwd's ``origin`` is on the local forge.

    Called first by :func:`_gh_env`, which every ``gh`` wrapper in this module
    reaches, so the refusal fires at the first GitHub call, not on entering a
    :func:`target_org` context: a forge-aware path (the trust layer, the issue
    body writes) makes no GitHub call and is not blocked. Only ``origin``
    counts, so a ``github`` remote beside a forge ``origin`` is still refused.
    A tool named by :func:`forge_clone_allows` passes. With no forge configured
    on this machine, or a cwd that is no repository, nothing is refused and no
    subprocess runs.

    Raises:
        ForgeCloneError: the cwd is a forge clone and the calling tool is not allowed.
    """
    if not forge_access.forge_remote(Path.cwd()):
        return
    tool = calling_tool()
    if not forge_clone_allows(tool):
        raise ForgeCloneError(tool)


@contextlib.contextmanager
def target_org(org: str | None) -> Generator[None]:
    """Scope App-token minting to an explicit target *org* for the block.

    Within the context, every lib call that mints an App installation token
    (everything through :func:`_gh_env` / :func:`_run_with_retry`) selects the
    installation for *org* instead of resolving the org from the cwd git
    remote — the fix for cross-org commands minting a cwd-scoped token and
    getting a cryptic ``403`` (#2070). A missing installation fails loudly
    with :class:`NoInstallationError` rather than silently falling back to a
    wrong-org token, exactly as ``vrg-gh`` already does (#1413).

    A *None* org is a no-op (cwd detection, the pre-existing behavior), so a
    caller can pass a possibly-unset owner uniformly. The context is restored
    on exit, so nesting and reuse are safe.

    This context makes no GitHub call and is not refused in a forge clone: the
    refusal is at the first GitHub call (:func:`_gh_env`), so a forge-aware
    caller that reads the forge inside the block is not blocked.
    """
    handle = _target_org.set(org)
    try:
        yield
    finally:
        _target_org.reset(handle)


def no_installation_message(exc: NoInstallationError) -> str:
    """A consistent, actionable message for a missing App installation.

    Shared by every command that scopes work to an explicit target owner so
    the "no installation for owner X" failure reads the same everywhere.
    """
    known = ", ".join(exc.known) if exc.known else "none"
    return (
        f"the GitHub App has no installation for owner '{exc.org}'. Known installations: {known}."
    )


def require_gh() -> None:
    """Refuse unless the gh on PATH is at least :data:`gh_version.MIN_GH_VERSION`.

    The one check every direct ``gh`` call in vergil-tooling passes through
    (issue #5046): :func:`_gh_env`, which builds the environment of every
    ``gh`` call made through this module, calls it first, and the few callers
    that run ``gh`` outside this module call it themselves. The version is
    cached per gh binary (:mod:`~vergil_tooling.lib.gh_version`), so the
    check adds no ``gh`` call.

    Raises:
        gh_version.GhVersionError: gh is missing, its version cannot be read,
            or it is older than the minimum.
    """
    gh_version.require_minimum()


def _gh_env() -> dict[str, str] | None:
    """Return env dict with App installation token, or ``None`` for ambient auth.

    gh is checked first (:func:`require_gh`), before any token is minted, so
    an old gh is refused with the version it needs rather than failing with
    its own unknown-flag error (#5046).

    When a :func:`target_org` context is active, the token is minted for that
    owner and a missing installation raises :class:`NoInstallationError`;
    otherwise the org is resolved from the cwd git remote (the default). In
    App mode with no resolvable org, :class:`NoTargetOrgError` propagates
    rather than returning ``None`` (ambient auth) (#3217).

    A registered token source (:func:`set_token_source`) comes first: its
    current token is the call's ``GH_TOKEN``, and the App mode is not
    consulted (#4496).

    The forge-clone check (:func:`refuse_in_forge_clone`) runs first: a forge
    clone refuses with :class:`ForgeCloneError` before gh is checked or a token
    minted. Every ``gh`` wrapper here reaches this function, directly or
    through :func:`_gh_env_factory`.

    Raises:
        ForgeCloneError: the cwd is a forge clone and the calling tool is not allowed.
        gh_version.GhVersionError: see :func:`require_gh`.
    """
    refuse_in_forge_clone()
    require_gh()
    source_token = registered_token()
    if source_token is not None:
        return {**os.environ, "GH_TOKEN": source_token}
    org = _target_org.get()
    token = get_installation_token(org=org, require_installation=org is not None)
    if token is None:
        return None
    return {**os.environ, "GH_TOKEN": token}


class GitHubAPIError(subprocess.CalledProcessError):
    """``CalledProcessError`` that includes captured API output in its message.

    A REST refs write refused with a bare 422 also gets
    :func:`~vergil_tooling.lib.ref_refusal.ruleset_hint`'s note (#3997).
    """

    def __str__(self) -> str:
        hint = ruleset_hint(self)
        detail = failure_detail(self)
        return f"{detail}\n{hint}" if hint else detail


# gh in a GitHub Actions runner exits non-zero with this guidance when no auth
# token is present. It is a configuration error (a step that forgot to pass a
# token), not a tooling bug, so we surface it as a distinct, catchable error
# with an actionable message instead of a raw traceback. The value is a
# substring of gh's stderr matched to classify the failure — not a credential,
# so S105 (which flags the word "token") is a false positive here.
_MISSING_TOKEN_SIGNATURE = "gh_token environment variable"  # noqa: S105


def _is_missing_token_error(stderr: str | None) -> bool:
    """True when *stderr* is gh's "no token available" message."""
    return stderr is not None and _MISSING_TOKEN_SIGNATURE in stderr.lower()


class MissingGitHubTokenError(GitHubAPIError):
    """A ``gh`` failure caused solely by the absence of an auth token.

    Distinct from a generic :class:`GitHubAPIError` so entry points can catch
    it and print :func:`missing_token_message` — a configuration fix — rather
    than letting a raw traceback reach the operator.
    """


def missing_token_message(tool: str) -> str:
    """An actionable message for the "no GitHub token" configuration error."""
    return (
        f"{tool}: no GitHub token available. Set GH_TOKEN (or GITHUB_TOKEN) in "
        "the environment. In a GitHub Actions step, add:\n"
        "    env:\n"
        "      GH_TOKEN: ${{ github.token }}"
    )


_POLL_INTERVAL_SECS = 5
# How often a waiter re-reports still-pending checks when nothing has changed.
_PROGRESS_INTERVAL_SECS = 60
# Ceiling for how long the check-poll waiters block on still-PENDING checks
# before giving up. Default 75 min. Most PR CI is short (fleet medians 1-3 min,
# vergil-tooling release PRs p95 ~12 min), so 180s once failed normal PRs
# (#2809), but the longest is vergil-containers' full image-tree build: a PR
# that touches a shared image input rebuilds pkg-ubuntu:24.04 and all its
# descendants per architecture. Run 42932275640 (2026-11-11) took 29.5 min
# (amd64 28.6, arm64 27.6), and run 43034784731 (PR vergil-containers#834,
# same day) built amd64 in 35.7 min, the run 36.5 min, which timed out the
# old 1800s deadline about 6 min before it passed (#4200). 75 min is roughly
# 2x that run, as the CD watch is sized (cd_runs.cd_timeout_secs /
# $VRG_CD_TIMEOUT, #3316), with room for a growing image tree and a
# slow-runner day. A merely-pending check is waited out to this deadline; a
# *failed* check (pr_merge.failed_check_names) or an *orphaned* one
# (OrphanedCheckError, caught while waiting) still aborts earlier, so a long
# ceiling only costs time when a check sits queued or a job hangs mid-run. At
# the deadline, ChecksTimeoutError.running names the checks whose own job is still
# in progress, so the abort can say "wait, then resume" rather than "re-run". Single
# source of truth: every check waiter — release, update-deps — reads
# it via checks_timeout_secs(), so the waiters can never drift apart again
# (#2809). The release waiter used to stream ``gh pr checks --watch``, which
# had no deadline at all and hung a release for 12+ hours on one stale
# check-run (#3170); it now shares this bounded poller. Override per
# invocation with $VRG_CHECKS_TIMEOUT.
_POLL_TIMEOUT_SECS = 4500
CHECKS_TIMEOUT_ENV = "VRG_CHECKS_TIMEOUT"
# While waiting, how often a pending check's backing Actions run is re-probed
# for completion (once per run, not per check or per poll), and how long a
# pending check may sit over a *completed* run before its backing job's own
# conclusion decides it. The grace absorbs normal API lag between a run
# finishing and its check-runs turning terminal; past it the check-run is stale
# and must not hold the merge to the deadline (#3358).
_RUN_PROBE_INTERVAL_SECS = 30
_STALE_GRACE_SECS = _PROGRESS_INTERVAL_SECS
# How long a check-run may sit pending over a *completed* run before it is
# declared orphaned. Until then it is only a *suspected* orphan and is
# re-polled: during a GitHub Actions incident job results are written back
# late, which looks identical to a real orphan at the moment of checking. An
# early verdict advised a close/reopen that threw away results already on their
# way (#3431). Override with $VRG_ORPHAN_GRACE.
_ORPHAN_GRACE_SECS = 300
ORPHAN_GRACE_ENV = "VRG_ORPHAN_GRACE"


def _positive_secs_env(name: str, default: int) -> int:
    """``$name`` as a positive whole number of seconds, or *default* when unset.

    A malformed or non-positive value is a configuration error and raises
    rather than silently falling back.
    """
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        secs = int(raw)
    except ValueError:
        secs = 0
    if secs <= 0:
        msg = f"{name} must be a positive whole number of seconds, got {raw!r}"
        raise ValueError(msg)
    return secs


def checks_timeout_secs() -> int:
    """The pending-checks deadline in seconds: ``$VRG_CHECKS_TIMEOUT`` or 4500.

    A malformed or non-positive override is a configuration error and raises
    rather than silently falling back — the deadline is what keeps a stale check
    from hanging a merge forever, so it cannot be disabled (#3170).
    """
    return _positive_secs_env(CHECKS_TIMEOUT_ENV, _POLL_TIMEOUT_SECS)


def orphan_grace_secs() -> int:
    """The suspected-orphan grace period in seconds: ``$VRG_ORPHAN_GRACE`` or 300.

    A check-run pending over a completed run is re-polled for this long before
    it is declared orphaned (#3431). A malformed or non-positive override is a
    configuration error and raises, like :func:`checks_timeout_secs`.
    """
    return _positive_secs_env(ORPHAN_GRACE_ENV, _ORPHAN_GRACE_SECS)


def _gh_env_factory() -> Callable[[], dict[str, str] | None]:
    """The per-attempt environment builder for a retrying ``gh`` caller.

    With a token source registered, every attempt calls :func:`_gh_env` afresh,
    so a retry (after HTTP 401 or any other transient error) and every later
    call get the source's current token (#4496). With none, the environment is
    built once, here, and reused for every attempt, exactly as before.
    """
    if has_token_source():
        return lambda: _gh_env()
    env = _gh_env()
    return lambda: env


def _run_with_retry(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
    if "env" not in kwargs:
        kwargs["env_factory"] = _gh_env_factory()
    try:
        return retry.run_with_retry(*args, **kwargs)
    except subprocess.CalledProcessError as exc:
        detail = ((exc.stderr or "") + (exc.stdout or "")).strip()
        if _is_missing_token_error(exc.stderr):
            raise MissingGitHubTokenError(exc.returncode, exc.cmd, exc.stdout, exc.stderr) from exc
        if detail:
            raise GitHubAPIError(exc.returncode, exc.cmd, exc.stdout, exc.stderr) from exc
        raise


def run_tolerating(
    cmd: tuple[str, ...],
    *,
    is_answer: Callable[[subprocess.CompletedProcess[str]], bool],
) -> subprocess.CompletedProcess[str]:
    """Run a gh command whose non-zero exit can itself be a valid answer.

    Some ``gh`` invocations exit non-zero to report *state*, not failure —
    ``gh pr checks`` exits 1/8 for failing/pending checks (with JSON on
    stdout) or 1 with "no checks reported", and ``gh api -i`` exits 1 on a
    404 that callers treat as "absent". Those cannot use ``check=True``, so
    this wrapper gives them the same bounded, logged retry as
    :func:`_run_with_retry` (#3151):

    * exit 0, or a non-zero exit for which *is_answer* is true, returns the
      result immediately — a check-state exit is **never** retried;
    * any other non-zero exit is retried with :func:`retry.compute_delay`
      backoff while :func:`retry.is_retryable` classifies it as transient;
    * a non-transient error, or a transient one that outlasts
      :data:`retry.MAX_RETRIES`, raises :class:`GitHubAPIError`
      (:class:`MissingGitHubTokenError` for a missing token) carrying the
      original exit code and output.

    Each attempt's environment comes from :func:`_gh_env_factory`, so with a
    token source registered a retry gets the current token (#4496).
    """
    env_factory = _gh_env_factory()
    attempt = 0
    while True:
        kwargs: dict[str, Any] = {}
        env = env_factory()
        if env is not None:
            kwargs["env"] = env
        result = subprocess.run(  # noqa: S603
            cmd, check=False, text=True, capture_output=True, **kwargs
        )
        if result.returncode == 0 or is_answer(result):
            checked: subprocess.CompletedProcess[str] = result
            return checked
        exc = subprocess.CalledProcessError(result.returncode, cmd, result.stdout, result.stderr)
        if attempt == retry.MAX_RETRIES or not retry.is_retryable(exc):
            missing_token = _is_missing_token_error(result.stderr)
            error_type = MissingGitHubTokenError if missing_token else GitHubAPIError
            raise error_type(result.returncode, cmd, result.stdout, result.stderr)
        delay = retry.compute_delay(attempt)
        log.warning(
            "GitHub API error (attempt %d/%d), retrying in %.1fs",
            attempt + 1,
            retry.MAX_RETRIES + 1,
            delay,
        )
        time.sleep(delay)
        attempt += 1


def http_status_line(result: subprocess.CompletedProcess[str]) -> str:
    """First line of ``gh api -i`` output — the HTTP status line."""
    return result.stdout.split("\n")[0] if result.stdout else ""


def is_http_404(result: subprocess.CompletedProcess[str]) -> bool:
    """True when a ``gh api -i`` result reports HTTP 404 (an answer, not an error)."""
    return "404" in http_status_line(result)


def run(*args: str, echo: bool = True) -> None:
    """Run a gh command and raise on failure.

    gh's stdout is echoed to the terminal unless *echo* is false, for a caller
    whose command prints nothing worth showing (such as the URL ``gh issue
    edit`` prints for every edit). gh's stderr is always echoed.
    """
    result = _run_with_retry(("gh", *args), check=True, capture_output=True, text=True)  # noqa: S607
    if result.stdout and echo:
        print(result.stdout, end="")
    if result.stderr:
        print(result.stderr, end="", file=sys.stderr)


def read_output(*args: str) -> str:
    """Run a gh command and return stripped stdout."""
    result = _run_with_retry(
        ("gh", *args),  # noqa: S607
        check=True,
        text=True,
        capture_output=True,
    )
    return result.stdout.strip()


def read_json(*args: str) -> dict[str, object] | list[object]:
    """Run a gh command and return parsed JSON from stdout."""
    raw = read_output(*args)
    result: dict[str, object] | list[object] = json.loads(raw)
    return result


_PAGE_SIZE = 100


def _iter_json_documents(raw: str) -> Iterator[object]:
    """Yield each JSON document in *raw*, a stream of concatenated documents.

    ``gh api --paginate`` writes one JSON document per page back to back
    (``{...}{...}``), which a single :func:`json.loads` rejects as extra data.
    """
    decoder = json.JSONDecoder()
    index = 0
    length = len(raw)
    while True:
        while index < length and raw[index].isspace():
            index += 1
        if index >= length:
            return
        document, index = decoder.raw_decode(raw, index)
        yield document


def read_json_paginated(
    endpoint: str, key: str | None = None, *, jq: str | None = None
) -> list[object]:
    """GET every page of a REST list *endpoint* and return the flattened items.

    A bare ``gh api`` call returns only the first page — 30 items by default —
    so any item past it silently vanishes (issue #3160: the release gate missed
    a required evidence artifact that landed on page 2). This requests
    ``per_page=100`` and ``--paginate`` so ``gh`` follows every ``Link: next``
    page, then flattens the result: for an object envelope such as
    ``{"total_count": N, "artifacts": [...]}`` pass the list's *key*; for a
    bare-array endpoint leave *key* ``None``.

    No ``-f``/``-F`` field is used — ``gh api`` would switch to POST — so the
    page size rides the URL query string. Retries are inherited from
    :func:`read_output`. A page that lacks *key*, or whose list is not a list,
    raises :class:`ValueError` rather than being treated as empty.

    *jq*, when given, is passed as ``--jq`` and applied by ``gh`` to **each
    page** before it reaches stdout, so fields the caller must never hold in
    its output (an advisory's text, say) are projected away at the source. The
    filter must emit one JSON array per page (``[.[] | {...}]``) for a bare
    array endpoint, or an object carrying *key* for an envelope endpoint.
    """
    separator = "&" if "?" in endpoint else "?"
    paged = f"{endpoint}{separator}per_page={_PAGE_SIZE}"
    args = ["api", "--paginate", paged]
    if jq is not None:
        args += ["--jq", jq]
    raw = read_output(*args)
    items: list[object] = []
    for document in _iter_json_documents(raw):
        page: object = document
        if key is not None:
            if not isinstance(document, dict) or key not in document:
                msg = f"paginated response from {endpoint!r} has no {key!r} list"
                raise ValueError(msg)
            page = cast("dict[str, object]", document)[key]
        if not isinstance(page, list):
            msg = f"paginated response from {endpoint!r} is not a list: {type(page).__name__}"
            raise ValueError(msg)
        items.extend(cast("list[object]", page))
    return items


def json_objects(items: list[object]) -> list[dict[str, Any]]:
    """The items of a :func:`read_json_paginated` result, each checked to be a JSON object.

    A non-object item raises ``ValueError`` rather than being passed on as one.
    """
    objects: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            msg = f"paginated response has a non-object item: {item!r}"
            raise ValueError(msg)
        objects.append(item)
    return objects


RATE_LIMIT_MAX_WAIT_SECS = 900
RATE_LIMIT_ENV = "VRG_RATE_LIMIT_MAX_WAIT_SECS"
# Slack past GitHub's reported reset, so the retry does not land a little early
# on a clock that disagrees with GitHub's.
_RATE_LIMIT_MARGIN_SECS = 5.0


class GraphQLRateLimitError(GitHubAPIError):
    """The GraphQL rate limit was still exceeded, and waiting for it would pass the bound (#5449).

    A :class:`GitHubAPIError`, so every caller that catches one still does. Its
    message names the reset time GitHub reported, or that it could not be read,
    and the bound that stopped the wait.
    """

    def __init__(self, message: str, last: subprocess.CalledProcessError) -> None:
        super().__init__(last.returncode, last.cmd, last.stdout, last.stderr)
        self.message = message

    def __str__(self) -> str:
        return self.message


def _rate_limit_max_wait_secs() -> int:
    """The rate-limit wait bound in seconds: ``$VRG_RATE_LIMIT_MAX_WAIT_SECS``, else the default."""
    return _positive_secs_env(RATE_LIMIT_ENV, RATE_LIMIT_MAX_WAIT_SECS)


def _epoch_now() -> float:
    return time.time()


def _iso_utc(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def _graphql_reset_epoch() -> float | None:
    """GitHub's reset time for the GraphQL limit as epoch seconds, or None if it cannot be read.

    Read from REST ``/rate_limit``, which is not counted against the GraphQL
    limit. None means the caller backs off instead; why is logged, not hidden.
    """
    try:
        raw = read_output("api", "rate_limit", "--jq", ".resources.graphql.reset")
    except MissingGitHubTokenError:
        raise
    except subprocess.CalledProcessError as exc:
        log.warning(
            "cannot read the GraphQL rate-limit reset time (%s), backing off", error_text(exc)
        )
        return None
    try:
        return float(int(raw))
    except ValueError:
        log.warning("GraphQL rate-limit reset time %r is not an epoch, backing off", raw)
        return None


def _refusal_wait(exc: subprocess.CalledProcessError, attempt: int) -> tuple[float, str]:
    """The seconds to wait before retrying a refused call, and what GitHub reported (#5449, #5530).

    A secondary limit waits GitHub's ``Retry-After`` interval, exactly as reported.
    A primary limit waits until GitHub's reset time plus a margin. Either falls
    back to :func:`retry.compute_delay` backoff when its interval or reset time
    cannot be read; the reason is logged by the caller's wait, not hidden.
    """
    if retry.is_secondary_rate_limited(exc):
        interval = retry.retry_after_secs(exc)
        if interval is None:
            log.warning("GraphQL secondary rate limit has no readable Retry-After, backing off")
            return retry.compute_delay(attempt), "its Retry-After interval could not be read"
        return interval, f"GitHub reports a secondary rate limit with Retry-After of {interval:g}s"
    reset = _graphql_reset_epoch()
    if reset is None:
        return retry.compute_delay(attempt), "its reset time could not be read"
    delay = max(reset - _epoch_now(), 0.0) + _RATE_LIMIT_MARGIN_SECS
    return delay, f"GitHub reports that it resets at {_iso_utc(reset)}"


def _wait_out_rate_limit(call: Callable[[], str]) -> str:
    """The stdout of *call*, a ``gh api graphql`` run, waiting out the rate limit (#5449).

    A call refused for the primary rate limit is retried after GitHub's reset time
    plus a small margin; one refused for a secondary limit (#5530) after the
    ``Retry-After`` interval GitHub reports. Either falls back to
    :func:`retry.compute_delay` backoff when its time cannot be read. Retries are
    at most :data:`retry.MAX_RETRIES`. Each wait goes through :func:`retry.pause`,
    so an enclosing :func:`retry.bounded` block still holds. The waits together may
    not exceed ``$VRG_RATE_LIMIT_MAX_WAIT_SECS`` (default 900): a wait further away
    than what is left raises :class:`GraphQLRateLimitError` at once, naming the
    reset time or ``Retry-After`` interval. Any other failure propagates unchanged.
    """
    waited = 0.0
    for attempt in range(retry.MAX_RETRIES + 1):
        try:
            return call()
        except subprocess.CalledProcessError as exc:
            if not retry.is_rate_limited(exc):
                raise
            max_wait = float(_rate_limit_max_wait_secs())
            delay, when = _refusal_wait(exc, attempt)
            if attempt == retry.MAX_RETRIES:
                msg = (
                    f"the GraphQL rate limit was still exceeded after {retry.MAX_RETRIES} "
                    f"retries ({when}): {error_text(exc)}"
                )
                raise GraphQLRateLimitError(msg, exc) from exc
            if waited + delay > max_wait:
                msg = (
                    f"the GraphQL rate limit is exceeded and {when}, but waiting for it would "
                    f"pass the {max_wait:g}s bound (${RATE_LIMIT_ENV}): {error_text(exc)}"
                )
                raise GraphQLRateLimitError(msg, exc) from exc
            log.warning(
                "GraphQL rate limit exceeded (%s), waiting %.0fs before retrying",
                when,
                delay,
            )
            retry.pause(delay)
            waited += delay
    raise AssertionError("unreachable")  # pragma: no cover


_HTTP_STATUS_LINE = re.compile(r"HTTP/\d+(?:\.\d+)? \d{3}")


def _graphql_body(stdout: str) -> str:
    """The JSON body of a ``gh api graphql -i`` stdout, its status line and headers removed (#5541).

    ``-i`` puts the HTTP status line, the response headers, a blank line and then
    the body on stdout. The headers stay on stdout so :func:`retry.retry_after_secs`
    can read a refusal's ``Retry-After``; a successful answer's body is what the
    caller parses. Only one header block is read: a stdout with no status line, or
    with no blank line after its headers, raises :class:`RuntimeError` rather than
    being guessed at. The body is never echoed into the error.
    """
    parts = re.split(r"\r?\n\r?\n", stdout, maxsplit=1)
    if len(parts) != 2:
        msg = "GraphQL response has no blank line between its HTTP headers and body (gh api -i)"
        raise RuntimeError(msg)
    head, body = parts
    first_line = head.splitlines()[0] if head else ""
    if _HTTP_STATUS_LINE.match(first_line) is None:
        msg = "GraphQL response has no HTTP status line first (gh api -i)"
        raise RuntimeError(msg)
    checked: str = body
    return checked


_RATE_LIMIT_HEADERS = ("x-ratelimit-remaining", "x-ratelimit-used", "x-ratelimit-reset")


def _reset_text(raw: str) -> str:
    """*raw* as an ISO UTC time when it is an epoch the platform can show, else as it was given."""
    if re.fullmatch(r"[0-9]+", raw) is None:
        return raw
    try:
        return _iso_utc(int(raw))
    except OverflowError, OSError, ValueError:
        return raw


def _log_rate_limit(stdout: str) -> None:
    """Log the GraphQL budget that a ``gh api graphql -i`` answer reports in its headers (#5911).

    The header block is everything before the first blank line, its status line
    skipped, and header names match whatever their case. The remaining count, the
    used count and the reset time are logged at info level, the reset as an ISO UTC
    time when it is an epoch. An answer reporting none of the three says so. Nothing
    here raises, and the answer's body is left to :func:`_graphql_body`.
    """
    head = re.split(r"\r?\n\r?\n", stdout, maxsplit=1)[0]
    found: dict[str, str] = {}
    for line in head.splitlines()[1:]:
        name, sep, value = line.partition(":")
        if sep and name.strip().lower() in _RATE_LIMIT_HEADERS:
            found[name.strip().lower()] = value.strip()
    if len(found) != len(_RATE_LIMIT_HEADERS):
        log.info("GraphQL rate limit: not reported in the response headers")
        return
    log.info(
        "GraphQL rate limit: %s remaining, %s used, resets at %s",
        found["x-ratelimit-remaining"],
        found["x-ratelimit-used"],
        _reset_text(found["x-ratelimit-reset"]),
    )


def graphql(query: str, **variables: object) -> dict[str, object]:
    """Run a GraphQL query/mutation via ``gh api graphql`` and return ``data``.

    String variables pass with ``-f`` (kept verbatim — e.g. node IDs); other
    scalars use ``-F`` (typed, e.g. an ``Int`` issue number). ``gh`` exits
    non-zero when the GraphQL response carries errors, so those surface as
    :class:`GitHubAPIError` from :func:`read_output`; the explicit ``errors``
    check guards the rarer 200-with-errors case. A response with no ``data``
    object raises :class:`RuntimeError` too, rather than read as an empty
    answer (#4058). A call refused for the GraphQL rate limit waits for its
    reset and is retried (see :func:`_wait_out_rate_limit`, #5449); a mutation is
    safe to retry there because the request is refused before it runs.
    """
    # -i puts the response headers on stdout, so a refusal's Retry-After is readable (#5541).
    args = ["api", "graphql", "-i", "-f", f"query={query}"]
    for name, value in variables.items():
        args += ["-f" if isinstance(value, str) else "-F", f"{name}={value}"]
    stdout = _wait_out_rate_limit(lambda: read_output(*args))
    _log_rate_limit(stdout)
    payload = json.loads(_graphql_body(stdout))
    if isinstance(payload, dict) and payload.get("errors"):
        raise RuntimeError(f"GraphQL errors: {payload['errors']}")
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        msg = f"GraphQL response has no data object: {payload!r}"
        raise RuntimeError(msg)
    return cast("dict[str, object]", data)


def write_json(method: str, endpoint: str, body: dict[str, object]) -> None:
    """Call gh api with a JSON body via stdin."""
    _run_with_retry(
        ("gh", "api", endpoint, "-X", method, "--input", "-"),  # noqa: S607
        input=json.dumps(body),
        check=True,
        text=True,
        capture_output=True,
    )


def post_json_once(
    endpoint: str, body: dict[str, object], *, timeout: float | None = None
) -> dict[str, Any]:
    """POST a JSON *body* to *endpoint* **exactly once** and return the response object.

    Unlike :func:`write_json`, this never goes through :func:`_run_with_retry`:
    it is for a create whose duplicate cannot be undone (a draft security
    advisory has no delete), where a transient error may have hidden a POST
    that landed, so a retry could create a second record. The caller decides
    what a failure means. Any non-zero exit raises :class:`GitHubAPIError`
    (:class:`MissingGitHubTokenError` for a missing token); a response that is
    not a JSON object raises :class:`GitHubAPIError` too.

    *timeout* (seconds) bounds the call; ``None`` waits as long as ``gh`` takes.
    A call that runs past it is killed and raises :class:`GitHubAPIError`, so a
    hung POST takes the same path as any other failure: whether it landed is
    unknown, and the caller decides how to find out.
    """
    cmd = ("gh", "api", endpoint, "-X", "POST", "--input", "-")
    kwargs: dict[str, Any] = {}
    env = _gh_env()
    if env is not None:
        kwargs["env"] = env
    if timeout is not None:
        kwargs["timeout"] = timeout
    try:
        result = subprocess.run(  # noqa: S603
            cmd, input=json.dumps(body), check=False, text=True, capture_output=True, **kwargs
        )
    except subprocess.TimeoutExpired as exc:
        detail = f"the POST to {endpoint} timed out after {timeout} seconds"
        raise GitHubAPIError(1, cmd, None, detail) from exc
    if result.returncode != 0:
        missing_token = _is_missing_token_error(result.stderr)
        error_type = MissingGitHubTokenError if missing_token else GitHubAPIError
        raise error_type(result.returncode, cmd, result.stdout, result.stderr)
    payload = json.loads(result.stdout)
    if not isinstance(payload, dict):
        raise GitHubAPIError(1, cmd, None, "response is not a JSON object")
    return cast("dict[str, Any]", payload)


def post_json_with_status(
    endpoint: str, body: dict[str, object]
) -> subprocess.CompletedProcess[str]:
    """POST a JSON *body* to *endpoint* once with ``gh api -i`` and return the result.

    The caller reads ``returncode`` and decides what a failure means; this
    raises only :class:`MissingGitHubTokenError`. ``-i`` puts the HTTP status
    line first on stdout (:func:`http_status_line`), even on the failure where
    ``gh`` reports no status of its own: an error status whose JSON-typed body
    is empty makes ``gh`` exit 1 with only Go's ``unexpected end of JSON
    input`` (#4371). It is never retried, so a POST whose failure hid a landed
    create is never repeated; the caller re-reads the resource to find out.
    """
    cmd = ("gh", "api", endpoint, "-X", "POST", "-i", "--input", "-")
    kwargs: dict[str, Any] = {}
    env = _gh_env()
    if env is not None:
        kwargs["env"] = env
    result = subprocess.run(  # noqa: S603
        cmd, input=json.dumps(body), check=False, text=True, capture_output=True, **kwargs
    )
    if result.returncode != 0 and _is_missing_token_error(result.stderr):
        raise MissingGitHubTokenError(result.returncode, cmd, result.stdout, result.stderr)
    checked: subprocess.CompletedProcess[str] = result
    return checked


def delete(endpoint: str) -> None:
    """Call gh api with DELETE method."""
    _run_with_retry(
        ("gh", "api", endpoint, "-X", "DELETE"),  # noqa: S607
        check=True,
        text=True,
        capture_output=True,
    )


def delete_if_exists(endpoint: str) -> bool:
    """Call gh api DELETE; return True if deleted (2xx), False if 404.

    Transient errors are retried; any other failure raises rather than
    reading as "deleted" (#3151).
    """
    result = run_tolerating(
        ("gh", "api", endpoint, "-X", "DELETE", "-i"),
        is_answer=is_http_404,
    )
    return not is_http_404(result)


def create_pr(
    *,
    base: str,
    title: str,
    body_file: str,
    head: str | None = None,
    labels: Sequence[str] = (),
    repo: str | None = None,
    retry: bool = True,
) -> str:
    """Create a pull request and return its URL.

    *repo* (``OWNER/REPO``) is passed as ``--repo``, so the PR is opened in that
    repo whatever the cwd. A caller outside any checkout of it (the
    mechanized-PR flow, epic vergil-project/.github#1064) passes it, with
    *head*. ``None`` leaves ``gh`` to resolve the repo from the cwd, unchanged.

    *head* names the source branch explicitly (``gh pr create --head``). It is
    required when the PR is opened from outside the branch's worktree — the
    worktree-free relay path in ``vrg-submit-pr`` runs from the main worktree, so
    ``gh``'s default "current branch" head would be wrong. The in-worktree paths
    leave it ``None`` and rely on the checked-out branch, unchanged.

    *labels* are applied at creation (``--label``, repeatable), so the PR is never
    visible unlabelled — the dependency-update release gate depends on that.

    *retry* ``False`` runs ``gh pr create`` **exactly once**. A transient error
    can hide a create that landed, and a blind retry is then refused with "a
    pull request for branch … already exists", so the caller looks for the open
    PR before it tries again (``vrg-submit-pr``, #4696). Any non-zero exit
    raises :class:`GitHubAPIError` (:class:`MissingGitHubTokenError` for a
    missing token).
    """
    args = ["pr", "create", "--base", base, "--title", title, "--body-file", body_file]
    if repo is not None:
        args += ["--repo", repo]
    if head is not None:
        args += ["--head", head]
    for label in labels:
        args += ["--label", label]
    if retry:
        return read_output(*args)
    return _read_output_once(*args)


def _read_output_once(*args: str) -> str:
    """Run a gh command exactly once, never retried, and return stripped stdout."""
    cmd = ("gh", *args)
    kwargs: dict[str, Any] = {}
    env = _gh_env()
    if env is not None:
        kwargs["env"] = env
    result: subprocess.CompletedProcess[str] = subprocess.run(  # noqa: S603
        cmd, check=False, text=True, capture_output=True, **kwargs
    )
    if result.returncode != 0:
        missing_token = _is_missing_token_error(result.stderr)
        error_type = MissingGitHubTokenError if missing_token else GitHubAPIError
        raise error_type(result.returncode, cmd, result.stdout, result.stderr)
    return result.stdout.strip()


def create_issue(
    *,
    repo: str,
    title: str,
    body: str = "",
    body_file: str | None = None,
    labels: list[str] | None = None,
    assignees: list[str] | None = None,
) -> str:
    """Create an issue and return its URL. Prefers *body_file* over inline *body*."""
    args = ["issue", "create", "--repo", repo, "--title", title]
    if body_file is not None:
        args += ["--body-file", body_file]
    else:
        args += ["--body", body]
    for label in labels or []:
        args += ["--label", label]
    for assignee in assignees or []:
        args += ["--assignee", assignee]
    return read_output(*args)


class ClosingLineError(RuntimeError):
    """A body handed to :func:`edit_pr_body` carries closing lines.

    The rule is epic vergil-project/.github#1672.
    """


def edit_pr_body(pr: str, *, body: str) -> None:
    """Replace a dependency-update PR's body, passing the text via a temp file.

    The only caller is the dependency-update tooling, whose PR bodies carry no
    closing lines: linkage is set by ``vrg-submit-pr`` (epic
    vergil-project/.github#1672). That is enforced at this boundary, so
    :class:`ClosingLineError` is raised before ``gh`` runs when *body* carries a
    ``Ref``, ``Closes``, ``Fixes`` or ``Resolves`` line. The PR itself is not read.
    """
    lines = linkage.closing_lines(body)
    if lines:
        named = ", ".join(sorted(lines.elements()))
        raise ClosingLineError(
            f"The body for PR {pr} carries closing lines ({named}), but the PR bodies of "
            "dependency updates never do: linkage comes from 'vrg-submit-pr' "
            "(epic vergil-project/.github#1672)."
        )
    with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False) as f:
        f.write(body)
        tmp_path = f.name
    try:
        run("pr", "edit", pr, "--body-file", tmp_path)
    finally:
        Path(tmp_path).unlink(missing_ok=True)


# gh pr checks exits 1 with this stderr when the current head has no
# registered checks — transient right after PR creation or a head move.
_NO_CHECKS_MARKER = "no checks reported"


def _is_checks_answer(result: subprocess.CompletedProcess[str]) -> bool:
    """True when a ``gh pr checks --json`` exit carries check state, not an error.

    ``gh pr checks`` exits non-zero for failing/pending checks but still prints
    the JSON, and exits 1 with "no checks reported" when the head has none.
    Both are answers that must never be retried; only an exit with neither
    (a GitHub API error) is a candidate for :func:`run_tolerating`'s retry.
    """
    return bool(result.stdout.strip()) or _NO_CHECKS_MARKER in (result.stderr or "").lower()


class OrphanedCheckError(Exception):
    """A required check is stuck non-terminal after its backing run completed.

    GitHub occasionally leaves a check-run in a non-terminal state
    (``queued``/``in_progress``) even though the workflow run that owns it has
    finished. Waiting on such a check would block forever, so the bounded
    waiter surfaces it as this error instead of hanging (and never merges past
    it). The message tells the operator how to recover.
    """


class ChecksTimeoutError(GitHubAPIError):
    """Checks were still pending when the wait deadline expired (#3170).

    A :class:`GitHubAPIError` subclass so existing handlers keep working;
    ``pending`` carries ``(name, link)`` for every still-pending check so a
    caller can name each one — and where to re-run it — in its own error.
    ``running`` carries ``(name, run_url)`` for each of those whose own Actions
    job was in progress at the deadline (#4200): such a check is most likely
    slow rather than stuck, and the recovery is to wait for the run rather
    than re-run it.
    """

    def __init__(
        self,
        pr: str,
        detail: str,
        pending: list[tuple[str, str]],
        running: list[tuple[str, str]] | None = None,
    ) -> None:
        super().__init__(1, ("gh", "pr", "checks", pr), stderr=detail)
        self.pending = pending
        self.running = [] if running is None else running


# A check-run conclusion mapped to gh's bucket, mirroring ``gh pr checks``' own
# state->bucket table. A conclusion GitHub has not (yet) set, or one gh itself
# reads as pending (``STALE``), has no entry.
_CONCLUSION_BUCKETS: dict[str, str] = {
    "SUCCESS": "pass",
    "SKIPPED": "skipping",
    "NEUTRAL": "skipping",
    "FAILURE": "fail",
    "ERROR": "fail",
    "TIMED_OUT": "fail",
    "ACTION_REQUIRED": "fail",
    "STARTUP_FAILURE": "fail",
    "CANCELLED": "cancel",
}
_PENDING_BUCKET = "pending"
# Plain-language outcome for each terminal bucket, for the stale-check warning.
_BUCKET_WORDS = {"pass": "passed", "fail": "failed", "cancel": "cancelled", "skipping": "skipped"}
# Check-run links already warned about as stale, so a long wait warns once per run.
_warned_stale_links: set[str] = set()


def check_run_bucket(status: str | None, conclusion: str | None) -> str:
    """Classify a check-run by its ``status`` and ``conclusion`` into a gh bucket.

    The **conclusion** is authoritative: a check-run with a conclusion is
    terminal whatever its ``status`` says. GitHub occasionally leaves a finished
    check-run at ``status=IN_PROGRESS`` with ``conclusion=SUCCESS`` and
    ``completedAt`` set (#3170); ``gh pr checks`` derives its state from
    ``status`` unless that is ``COMPLETED``, so it reports such a check
    ``pending`` forever. A run with no recognised conclusion is ``pending``.
    *status* is accepted for the caller's clarity but never overrides a
    conclusion.
    """
    del status  # the conclusion decides; status is the field GitHub leaves stale
    return _CONCLUSION_BUCKETS.get((conclusion or "").upper(), _PENDING_BUCKET)


def _shape_error(cmd: tuple[str, ...], detail: str) -> GitHubAPIError:
    """A :class:`GitHubAPIError` for a ``gh`` answer that is not the shape asked for.

    Raised rather than read as an empty or default answer (#4058), so a caller
    that handles ``gh`` failures handles it the same way.
    """
    return GitHubAPIError(1, cmd, stderr=f"unexpected response shape: {detail}")


def _status_check_rollup(pr: str) -> list[dict[str, object]]:
    """*pr*'s ``statusCheckRollup`` nodes.

    gh exports an absent rollup as ``null``, read here as no nodes; any other
    non-list, or a node that is not an object, raises :class:`GitHubAPIError`
    rather than read as "no checks" (#4058).
    """
    cmd = ("pr", "view", pr, "--json", "statusCheckRollup", "--jq", ".statusCheckRollup")
    gh_cmd = ("gh", *cmd)
    rollup = _optional_list(read_json(*cmd), gh_cmd, "statusCheckRollup")
    nodes: list[dict[str, object]] = []
    for node in rollup:
        if not isinstance(node, dict):
            raise _shape_error(gh_cmd, f"a statusCheckRollup node is {node!r}")
        nodes.append(node)
    return nodes


def _rollup_check_runs(pr: str) -> dict[str, tuple[str, str]]:
    """Map each CheckRun's ``detailsUrl`` to its ``(status, conclusion)`` from statusCheckRollup.

    ``gh pr checks`` exposes only its derived ``state``/``bucket``; the raw
    ``status``/``conclusion`` pair lives in GraphQL ``statusCheckRollup``. The
    ``detailsUrl`` is what ``gh pr checks`` reports as a check's ``link``, so it
    keys a pending check back to its exact check-run (names repeat across runs).
    """
    runs: dict[str, tuple[str, str]] = {}
    for node in _status_check_rollup(pr):
        url = node.get("detailsUrl")
        if node.get("__typename") == "CheckRun" and url:
            runs[str(url)] = (str(node.get("status") or ""), str(node.get("conclusion") or ""))
    return runs


def _reconcile_stale_checks(pr: str, checks: list[dict[str, str]]) -> list[dict[str, str]]:
    """Re-classify ``pending`` checks GitHub has actually concluded (#3170).

    Only when some check is pending is ``statusCheckRollup`` consulted; each
    pending check whose check-run carries a conclusion is re-bucketed by
    :func:`check_run_bucket` (its ``state`` set to the conclusion). A warning
    names the check only when its rollup ``status`` is not ``COMPLETED`` — the
    genuinely stale case; a ``COMPLETED`` check merely finished between the two
    calls and is re-classified silently (#3182). Every other check is returned
    unchanged.
    """
    pending = [c for c in checks if c.get("bucket") == _PENDING_BUCKET]
    if not pending:
        return checks
    runs = _rollup_check_runs(pr)
    for check in pending:
        status, conclusion = runs.get(str(check.get("link") or ""), ("", ""))
        bucket = check_run_bucket(status, conclusion)
        if bucket == _PENDING_BUCKET:
            continue
        link = str(check.get("link") or "")
        # A COMPLETED rollup status just means the check finished between the
        # ``gh pr checks`` call and the rollup call (#3182): normal, not stale.
        stale = status.upper() != "COMPLETED"
        if stale and link not in _warned_stale_links:  # once per check-run, not per poll
            _warned_stale_links.add(link)
            print(
                f"Warning: GitHub still shows check {check.get('name')!r} as "
                f"{status or 'unknown'}, but it already finished with {conclusion}. "
                f"Treating it as {_BUCKET_WORDS[bucket]} (known GitHub glitch, #3170). "
                f"Job: {link}",
                file=sys.stderr,
            )
        check["bucket"] = bucket
        check["state"] = conclusion.upper()
    return checks


# A check ``link`` for an Actions job looks like
# ``https://github.com/<owner>/<repo>/actions/runs/<run_id>/job/<job_id>``.
# App-posted statuses (Semgrep OSS/Trivy) use a different, non-Actions link
# with no run id to probe, so they never match.
_ACTIONS_RUN_LINK_RE = re.compile(r"/actions/runs/(\d+)/job/")
# The ``owner/repo`` that owns an Actions job link's run.
_ACTIONS_RUN_REPO_LINK_RE = re.compile(r"github\.com/([^/]+/[^/]+)/actions/runs/(\d+)/job/")


def actions_run_of(link: str) -> tuple[str, str] | None:
    """The ``(owner/repo, run_id)`` of an Actions job *link*, or ``None`` for a non-Actions link.

    The run must be looked up in the repo that owns it, not the cwd's (#3829),
    so an Actions job link whose repo cannot be read is an error rather than a
    run silently looked up elsewhere or skipped.
    """
    if _ACTIONS_RUN_LINK_RE.search(link) is None:
        return None
    match = _ACTIONS_RUN_REPO_LINK_RE.search(link)
    if match is None:
        msg = f"cannot read the repository of Actions job link {link!r}"
        raise ValueError(msg)
    repo: str = match.group(1)
    run_id: str = match.group(2)
    return repo, run_id


def run_completed(repo: str, run_id: str) -> bool:
    """True if workflow run *run_id* of *repo* (``owner/repo``) has reached a terminal status.

    *repo* is passed to ``gh`` explicitly: without it ``gh run view`` resolves
    the current directory's repo, which 404s when the watched PR lives in
    another repo (#3829). A response with no string ``status`` raises
    :class:`GitHubAPIError` rather than read as "not completed" (#4058).
    """
    cmd = ("run", "view", run_id, "--repo", repo, "--json", "status")
    data = read_json(*cmd)
    status = data.get("status") if isinstance(data, dict) else None
    if not isinstance(status, str) or not status:
        raise _shape_error(("gh", *cmd), f"no run status in {data!r}")
    return status == "completed"


@dataclass(frozen=True)
class WorkflowRun:
    """One workflow run on a commit, as the Actions runs API lists it.

    *conclusion* is ``""`` while the run has none. Two runs are runs of the
    same workflow for the same trigger when *workflow_id* and *event* match.
    """

    run_id: int
    workflow_id: int
    event: str
    status: str
    conclusion: str


_HEAD_RUNS_JQ = (
    "{workflow_runs: [.workflow_runs[] | "
    '{id, workflow_id, event, status, conclusion: (.conclusion // "")}]}'
)


def head_workflow_runs(repo: str, sha: str) -> dict[int, WorkflowRun]:
    """Every workflow run of *repo* (``owner/repo``) on commit *sha*, by run id.

    It reads every page of ``GET /repos/{repo}/actions/runs?head_sha=<sha>``,
    so a newer run that has not registered a check-run yet is listed too
    (#4692). A run that is not an object with an integer ``id`` and
    ``workflow_id`` and string ``event``, ``status`` and ``conclusion``
    raises :class:`GitHubAPIError` rather than being skipped (#4058).
    """
    endpoint = f"repos/{repo}/actions/runs?head_sha={sha}"
    runs: dict[int, WorkflowRun] = {}
    for item in read_json_paginated(endpoint, "workflow_runs", jq=_HEAD_RUNS_JQ):
        if not isinstance(item, dict):
            raise _shape_error(("gh", "api", endpoint), f"a workflow run is {item!r}")
        run_id, workflow_id = item.get("id"), item.get("workflow_id")
        texts = [item.get(key) for key in ("event", "status", "conclusion")]
        if (
            not isinstance(run_id, int)
            or not isinstance(workflow_id, int)
            or not all(isinstance(text, str) for text in texts)
        ):
            raise _shape_error(("gh", "api", endpoint), f"a workflow run is {item!r}")
        event, status, conclusion = (str(text) for text in texts)
        runs[run_id] = WorkflowRun(run_id, workflow_id, event, status, conclusion)
    return runs


# The repo and job id of an Actions job link, for reading the job itself.
_ACTIONS_JOB_LINK_RE = re.compile(r"github\.com/([^/]+/[^/]+)/actions/runs/\d+/job/(\d+)")


def job_conclusion(repo: str, job_id: str) -> str | None:
    """The Actions job's own ``conclusion`` (``success``, ``failure``, ...), or None if unset.

    Read from the jobs API, which can be authoritative while the job's check-run
    is still stuck ``pending`` (#3358). A gh/API failure propagates, and so
    does a response that is not a JSON object (#4058).
    """
    conclusion = _read_job(repo, job_id).get("conclusion")
    return str(conclusion) if conclusion else None


def job_status(repo: str, job_id: str) -> str:
    """The Actions job's own ``status`` (``queued``, ``in_progress``, ``completed``, ...).

    Read from the jobs API, like :func:`job_conclusion`. A gh/API failure
    propagates, as does a response with no string ``status`` (#4058).
    """
    data = _read_job(repo, job_id)
    status = data.get("status")
    if not isinstance(status, str) or not status:
        endpoint = f"repos/{repo}/actions/jobs/{job_id}"
        raise _shape_error(("gh", "api", endpoint), f"no job status in {data!r}")
    return status


def _read_job(repo: str, job_id: str) -> dict[str, Any]:
    """The jobs API's object for *repo*'s job *job_id*; a non-object answer raises (#4058)."""
    endpoint = f"repos/{repo}/actions/jobs/{job_id}"
    data = read_json("api", endpoint)
    if not isinstance(data, dict):
        raise _shape_error(("gh", "api", endpoint), f"the job is {type(data).__name__}")
    return data


_ORPHAN_RECOVERY = (
    "Close and reopen the PR to re-run the gate, then re-run the waiting "
    "command (vrg-release --resume, or vrg-update-deps)."
)


class _StaleCheckProbe:
    """Detect check-runs left pending after their backing Actions run completed (#3358).

    One instance lives for one :func:`wait_for_checks` call. Each poll, every
    pending check with an Actions job link has its run probed for completion
    (throttled to once per :data:`_RUN_PROBE_INTERVAL_SECS` per run; a completed
    run is never re-probed). A check still pending :data:`_STALE_GRACE_SECS`
    after its run was first seen completed is stale, and its job's own
    conclusion decides it: ``success`` re-buckets the check ``pass`` (warned by
    name, once); anything else — another conclusion, none, or an unreadable job
    — makes it a *suspected* orphan.

    A suspected orphan is not declared at once (#3431): during a GitHub Actions
    incident results are written back late, and a late result looks exactly
    like an orphan at the moment of checking. It is re-polled — its job re-read
    at most once per :data:`_RUN_PROBE_INTERVAL_SECS` — until *grace* seconds
    after its run was first seen completed, with a warning naming the suspects
    whenever that set changes. A result that arrives in time takes the check out
    of ``pending`` (or its job's success passes it) as normal; only once the
    grace runs out does :class:`OrphanedCheckError` name every such check, and
    how long each waited, at once.

    A stale check is only passed when it is *not* a required status check of
    the base branch (#3379): GitHub keeps a required check that it reports
    pending blocking the merge, so passing it here would just move the stall to
    the merge. *required* is the base branch's required set, or ``None`` when
    :func:`required_check_names` could not read it — then whether GitHub will
    block on the stale check is unknown, and it is an orphan too.
    """

    def __init__(self, required: Collection[str] | None, grace: float) -> None:
        self._required = required
        self._grace = grace
        self._probed_at: dict[str, float] = {}
        self._completed_at: dict[str, float] = {}
        self._passed: set[tuple[str, str]] = set()
        self._job_reads: dict[tuple[str, str], tuple[float, str | None, Exception | None]] = {}
        self._suspected: tuple[str, ...] = ()

    def _run_done_since(self, repo: str, run_id: str, now: float) -> float | None:
        """When *repo*'s run *run_id* was first seen completed, probing if due; else None."""
        if run_id not in self._completed_at:
            last = self._probed_at.get(run_id)
            if last is not None and now - last < _RUN_PROBE_INTERVAL_SECS:
                return None
            self._probed_at[run_id] = now
            if not run_completed(repo, run_id):
                return None
            self._completed_at[run_id] = now
        return self._completed_at[run_id]

    def _job_problem(
        self, key: tuple[str, str], link: str, now: float, *, final: bool
    ) -> tuple[str | None, Exception | None]:
        """:func:`_stale_job_problem` for *link*, re-read when due or for the *final* verdict."""
        cached = self._job_reads.get(key)
        if final or cached is None or now - cached[0] >= _RUN_PROBE_INTERVAL_SECS:
            cached = (now, *_stale_job_problem(link))
            self._job_reads[key] = cached
        return cached[1], cached[2]

    def _announce(self, suspected: list[str]) -> None:
        """Say (once per change of the set) which check-runs are suspected orphans."""
        current = tuple(suspected)
        if current and current != self._suspected:
            print(
                f"Warning: {len(current)} check-run(s) have a completed run but no "
                f"result yet ({', '.join(current)}) — GitHub may be delayed; "
                f"re-checking for up to {format_wait(self._grace)} after each run "
                "completed before treating them as orphaned (#3431).",
                file=sys.stderr,
            )
        self._suspected = current

    def apply(self, checks: list[dict[str, str]], now: float) -> bool:
        """Re-bucket (in place) stale checks whose job succeeded; raise on expired suspects.

        Returns True when any check was re-bucketed, so the caller knows to
        re-evaluate whether the checks are now terminal.
        """
        orphans: list[str] = []
        suspected: list[str] = []
        cause: Exception | None = None
        changed = False
        for check in checks:
            if check.get("bucket") != _PENDING_BUCKET:
                continue
            name, link = str(check.get("name")), str(check.get("link") or "")
            key = (name, link)
            if key not in self._passed:
                run = actions_run_of(link)
                if run is None:
                    continue  # app-posted status: no run to probe
                done = self._run_done_since(*run, now)
                if done is None or now - done < _STALE_GRACE_SECS:
                    continue
                waited = now - done
                final = waited >= self._grace
                problem, error = self._job_problem(key, link, now, final=final)
                problem = problem or self._required_problem(name)
                if problem and not final:
                    suspected.append(name)  # GitHub may yet write the result back
                    continue
                if problem:
                    cause = cause or error
                    orphans.append(
                        f"{name} ({problem}; still pending {format_wait(waited)} "
                        f"after its run completed; {link})"
                    )
                    continue
                self._passed.add(key)
                print(
                    f"Warning: {name!r} check-run stale; backing job succeeded. GitHub "
                    f"still reports it pending {format_wait(now - done)} after its "
                    f"workflow run completed, so it is treated as passed (#3358). Job: {link}",
                    file=sys.stderr,
                )
            check["bucket"], check["state"] = "pass", "SUCCESS"
            changed = True
        if orphans:
            msg = (
                "GitHub left check-runs pending after their backing workflow run "
                "completed, and no result arrived within the "
                f"{format_wait(self._grace)} grace period for delayed results "
                f"(orphaned check-run): {'; '.join(orphans)}. {_ORPHAN_RECOVERY}"
            )
            raise OrphanedCheckError(msg) from cause
        self._announce(suspected)
        return changed

    def _required_problem(self, name: str) -> str | None:
        """Why a stale check whose job succeeded still cannot pass, or None if it can."""
        if self._required is None:
            return (
                "job succeeded, but the base branch's required status checks could "
                "not be read (see the warning above), so whether GitHub will block "
                "the merge on this pending check is unknown"
            )
        if name in self._required:
            return (
                "job succeeded, but it is a required status check GitHub still "
                "reports pending, so GitHub will block the merge until it settles"
            )
        return None


def _stale_job_problem(link: str) -> tuple[str | None, Exception | None]:
    """Why the stale check at *link* is an orphan (None: its job succeeded), and any read error."""
    match = _ACTIONS_JOB_LINK_RE.search(link)
    if match is None:
        return "job conclusion could not be read: unrecognised job link", None
    try:
        conclusion = job_conclusion(match.group(1), match.group(2))
    except (subprocess.CalledProcessError, ValueError) as exc:
        detail = (getattr(exc, "stderr", None) or error_text(exc)).strip()
        return f"job conclusion could not be read: {detail}", exc
    if conclusion == "success":
        return None, None
    return f"job concluded {conclusion or 'with no conclusion'}", None


def _checks_terminal(checks: list[dict[str, str]], required: Collection[str]) -> bool:
    """True when *checks* is non-empty, none is pending, and no required check is outstanding."""
    return (
        bool(checks)
        and all(c.get("bucket") != "pending" for c in checks)
        and not outstanding_required_checks(checks, required)
    )


# The fleet's required checks that a workflow job's output creates under another
# name, mapped to the job that produces each (#4294). Both come from
# vergil-actions' ci-security.yml: its ``semgrep`` and ``trivy`` jobs upload SARIF,
# and the GitHub Advanced Security app then registers ``Semgrep OSS`` and ``Trivy``
# with no ``<job> /`` prefix (see ``github_config.desired_ci_gates_rulesets``). A
# producing job that fails before its upload leaves its check unregistered for good.
UPLOADED_CHECK_JOBS: dict[str, str] = {
    "Semgrep OSS": "semgrep",
    "Trivy": "trivy",
}


def producer_job_names(check: str, names: Iterable[str]) -> list[str]:
    """The *names* that are the producing job of required *check*, in order.

    A producing job is reported as ``<caller job> / <job>`` (``security /
    semgrep``), or as the bare job name in a workflow that runs it directly. A
    check with no known producer has none.
    """
    job = UPLOADED_CHECK_JOBS.get(check)
    if job is None:
        return []
    return [n for n in names if n == job or n.endswith(f" / {job}")]


def describe_check_results(checks: list[dict[str, str]], names: Iterable[str]) -> str:
    """Render each of *names* with its result in *checks*: ``security / semgrep (failed)``."""
    buckets = {str(c.get("name")): str(c.get("bucket")) for c in checks}
    return ", ".join(
        f"{name} ({_BUCKET_WORDS.get(buckets.get(name, ''), 'no result')})" for name in names
    )


def _failure_decided_names(checks: list[dict[str, str]], required: Collection[str]) -> list[str]:
    """The failed checks that already decide *checks* while required ones are unregistered.

    Empty unless some *required* check is not registered (#4294). Then, when
    a failed check is the producing job of an unregistered required check
    (:data:`UPLOADED_CHECK_JOBS`), those producers are returned at once,
    whether or not other checks are still pending: ``Semgrep OSS`` never
    registers once ``security / semgrep`` has failed before its upload, and
    the failure refuses the merge whatever registers later. For an
    unregistered check with no known producer the fallback is generic: once
    no registered check is pending, every failed check is returned. The
    names come from the bucket alone: the caller confirms them with
    :func:`failed_check_names`, which leaves out check-runs of superseded runs
    (#2897).
    """
    outstanding = outstanding_required_checks(checks, required)
    unregistered = [name for name, why in outstanding.items() if why == "not registered"]
    if not unregistered:
        return []
    failed = [str(c.get("name")) for c in checks if c.get("bucket") in _FAILED_BUCKETS]
    producers = dict.fromkeys(p for u in unregistered for p in producer_job_names(u, failed))
    if producers:
        return list(producers)
    if any(c.get("bucket") == _PENDING_BUCKET for c in checks):
        return []
    return failed


def all_checks_terminal(pr: str, required: Collection[str] = ()) -> bool:
    """True when *pr* has a check, none is ``pending``, and every *required* check is in.

    An empty check set is deliberately **not** terminal. Zero registered checks
    means CI has not registered yet — transient right after PR creation or a head
    move — so the waiter must keep waiting rather than conclude "all done" from a
    vacuous ``all([])`` and hand a check-less PR straight to the merge gate. That
    vacuous-true short-circuit was the primary defect behind the finalize
    registration-race crash (#2623): GitHub's post-outage timing widened the
    window where a freshly-created PR briefly has no checks, and the old
    ``all([]) is True`` made ``wait_for_checks`` return immediately.

    *required* names the base branch's required status checks (see
    :func:`required_check_names`). Each must be **registered** and non-pending:
    CI aggregator jobs (``test / evidence`` …) are not registered as checks until
    their dependencies finish, so "every registered check is terminal" can hold
    while a required check does not exist yet — and the merge is then refused by
    branch policy (#3061).
    """
    return _checks_terminal(pr_checks(pr), required)


def outstanding_required_checks(
    checks: list[dict[str, str]], required: Collection[str]
) -> dict[str, str]:
    """Map each *required* check not yet terminal to why: ``not registered`` or ``pending``.

    A required check counts as terminal once *some* registered check of that
    name is non-pending (its pass/fail verdict is ``failed_check_names``' job).
    The result is ordered by name so progress output is stable.
    """
    buckets: dict[str, list[str]] = {}
    for check in checks:
        buckets.setdefault(str(check.get("name")), []).append(str(check.get("bucket")))
    outstanding: dict[str, str] = {}
    for name in sorted(required):
        seen = buckets.get(name)
        if not seen:
            outstanding[name] = "not registered"
        elif all(b == "pending" for b in seen):
            outstanding[name] = "pending"
    return outstanding


def describe_outstanding(outstanding: dict[str, str]) -> str:
    """Render :func:`outstanding_required_checks` output as ``name (reason), ...``."""
    return ", ".join(f"{name} ({reason})" for name, reason in outstanding.items())


def required_checks_outstanding(pr: str, required: Collection[str]) -> dict[str, str]:
    """:func:`outstanding_required_checks` for *pr*'s current checks (no call if none required)."""
    if not required:
        return {}
    return outstanding_required_checks(pr_checks(pr), required)


_PR_URL_REPO_RE = re.compile(r"github\.com/([^/]+/[^/]+)/pull/\d+")


def _repo_of_pr_url(url: object, pr: str, purpose: str) -> str:
    """Return ``OWNER/REPO`` from *pr*'s own URL, as ``gh pr view`` resolved it.

    A PR given by URL may live in another repo than the current directory's,
    so its repo is never guessed from the cwd's remote (#3976, #4013). A URL
    that does not parse raises :class:`GitHubAPIError` naming *purpose*.
    """
    match = _PR_URL_REPO_RE.search(url) if isinstance(url, str) else None
    if match is None:
        raise GitHubAPIError(
            1,
            ("gh", "pr", "view", pr),
            stderr=f"cannot read the repository of PR {pr} from its URL {url!r} for {purpose}",
        )
    checked: str = match.group(1)
    return checked


def pr_repo_and_number(pr: str, purpose: str) -> tuple[str, int]:
    """Return the ``OWNER/REPO`` and number of *pr*, read from the PR itself.

    *pr* is anything ``gh pr view`` accepts (a URL, a number, a branch). The
    repo comes from the PR's own URL, not the current directory's remote
    (#3976, #4013). A PR whose repo or number cannot be read raises
    :class:`GitHubAPIError` naming *purpose*, rather than guessing.
    """
    info = read_json("pr", "view", pr, "--json", "number,url")
    fields: dict[str, object] = info if isinstance(info, dict) else {}
    number = fields.get("number")
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        raise GitHubAPIError(
            1,
            ("gh", "pr", "view", pr),
            stderr=f"cannot read the number of PR {pr} for {purpose}",
        )
    return _repo_of_pr_url(fields.get("url"), pr, purpose), number


def _as_obj(value: object) -> dict[str, Any]:
    """*value* as a JSON object, or an empty one when it is not a dict."""
    return cast("dict[str, Any]", value) if isinstance(value, dict) else {}


def _optional_obj(value: object, cmd: tuple[str, ...], what: str) -> dict[str, Any]:
    """*value* as a JSON object, ``{}`` when absent (``None``); any other type raises (#4058)."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise _shape_error(cmd, f"{what} is {value!r}")
    return cast("dict[str, Any]", value)


def _optional_list(value: object, cmd: tuple[str, ...], what: str) -> list[object]:
    """*value* as a JSON list, ``[]`` when absent (``None``); any other type raises (#4058)."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise _shape_error(cmd, f"{what} is {value!r}")
    return cast("list[object]", value)


def _check_contexts(checks: object, cmd: tuple[str, ...]) -> set[str]:
    """The context of each {context, ...} object in a JSON list (absent: none).

    A list that is not one of objects with a string ``context`` raises (#4058).
    """
    names: set[str] = set()
    for item in _optional_list(checks, cmd, "a required checks list"):
        context = _as_obj(item).get("context")
        if not isinstance(context, str) or not context:
            raise _shape_error(cmd, f"a required check is {item!r}")
        names.add(context)
    return names


def _protection_required_checks(repo: str, branch: str) -> set[str]:
    """Required check contexts from classic branch protection on *branch*.

    Reads ``GET /repos/{repo}/branches/{branch}``, whose ``protection`` summary is
    visible with plain read access (the dedicated ``/protection`` endpoint needs
    admin). Both the legacy ``contexts`` list and the newer ``checks`` objects
    are honoured; an ``enforcement_level`` of ``off`` contributes nothing. An
    absent field means none is required; a field of the wrong type raises
    :class:`GitHubAPIError` rather than read as "none required" (#4058).
    """
    endpoint = f"repos/{repo}/branches/{branch}"
    cmd = ("gh", "api", endpoint)
    data = read_json("api", endpoint)
    if not isinstance(data, dict):
        raise GitHubAPIError(1, cmd, stderr="unexpected response shape")
    protection = _optional_obj(data.get("protection"), cmd, "protection")
    rsc = _optional_obj(
        protection.get("required_status_checks"), cmd, "protection.required_status_checks"
    )
    if rsc.get("enforcement_level") == "off":
        return set()
    names: set[str] = set()
    for context in _optional_list(rsc.get("contexts"), cmd, "required_status_checks.contexts"):
        if not isinstance(context, str) or not context:
            raise _shape_error(cmd, f"a required status check context is {context!r}")
        names.add(context)
    return names | _check_contexts(rsc.get("checks"), cmd)


def _ruleset_required_checks(repo: str, branch: str) -> set[str]:
    """Required check contexts from repository rulesets that apply to *branch*.

    Reads ``GET /repos/{repo}/rules/branches/{branch}`` — the rules in effect for
    the branch across every active ruleset (repo- and org-level) — and collects
    the ``context`` of each ``required_status_checks`` rule's checks. A rule
    that is not an object, or rule parameters of the wrong type, raise
    :class:`GitHubAPIError` rather than read as "none required" (#4058).
    """
    endpoint = f"repos/{repo}/rules/branches/{branch}"
    cmd = ("gh", "api", endpoint)
    data = read_json("api", endpoint)
    if not isinstance(data, list):
        raise GitHubAPIError(1, cmd, stderr="unexpected response shape")
    names: set[str] = set()
    for rule in data:
        if not isinstance(rule, dict):
            raise _shape_error(cmd, f"a branch rule is {rule!r}")
        if rule.get("type") == "required_status_checks":
            params = _optional_obj(rule.get("parameters"), cmd, "a rule's parameters")
            names |= _check_contexts(params.get("required_status_checks"), cmd)
    return names


def required_check_names(pr: str) -> frozenset[str] | None:
    """Return the required status checks of *pr*'s base branch, or ``None`` if unreadable.

    The union of classic branch protection (:func:`_protection_required_checks`)
    and repository rulesets (:func:`_ruleset_required_checks`) — repos may use
    either or both. The repo is taken from the PR's own URL, never the current
    directory's remote: a PR given by URL may live in another repo (#4013).

    A lookup failure (permissions, API error, unexpected payload) is **not**
    fatal: it prints a visible warning and returns ``None`` so callers fall back
    to waiting on registered checks only (the pre-#3061 behaviour). Two errors
    propagate instead: a missing auth token (a configuration error), and a PR
    whose URL names no repo (:class:`GitHubAPIError`) — there is no repo to look
    in, and guessing the cwd's would read another repo's rules.
    """

    def _warn(exc: Exception) -> None:
        lines = error_text(exc).strip().splitlines()
        detail = lines[-1] if lines else type(exc).__name__
        print(
            f"Warning: could not read the base branch's required status checks for PR {pr} "
            f"({detail}). Falling back to waiting on registered checks only — a required "
            "check that has not registered yet will not be waited for.",
            file=sys.stderr,
        )

    try:
        info = read_json("pr", "view", pr, "--json", "baseRefName,url")
        if not isinstance(info, dict) or not info.get("baseRefName"):
            raise GitHubAPIError(
                1, ("gh", "pr", "view", pr), stderr="no baseRefName in pr view response"
            )
    except MissingGitHubTokenError:
        raise
    except (subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        _warn(exc)
        return None
    branch = str(info["baseRefName"])
    repo = _repo_of_pr_url(info.get("url"), pr, "the required-check lookup")
    try:
        names = _protection_required_checks(repo, branch) | _ruleset_required_checks(repo, branch)
    except MissingGitHubTokenError:
        raise
    except (subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        _warn(exc)
        return None
    return frozenset(names)


def orphaned_check_names(pr: str) -> list[str]:
    """Return names of non-terminal checks whose backing Actions run is completed.

    A still-``pending`` check whose backing workflow run has already finished is
    a GitHub orphan — it will never reach a terminal state on its own. Only
    checks whose ``link`` is an Actions job link are probed; app-posted statuses
    (no ``/actions/runs/.../job/`` link) have no run to query and are excluded.
    """
    orphans: list[str] = []
    for check in pr_checks(pr):
        if check.get("bucket") != "pending":
            continue
        run = actions_run_of(check.get("link") or "")
        if run is None:
            continue
        if run_completed(*run):
            orphans.append(str(check.get("name")))
    return orphans


def running_check_runs(pending: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """``(name, run_url)`` of each *pending* check whose own Actions job is in progress.

    *pending* is ``(name, link)`` pairs as :func:`_pending_checks` gives them.
    The job itself is read (:func:`job_status`), not its workflow run: a run
    stays uncompleted while one of its jobs sits queued for a runner or while
    another job is still going, and neither makes *this* check's job a running
    one. Only a job reported ``in_progress`` counts (#4200); a queued, waiting
    or completed job, a check with no Actions job link (an app-posted status)
    and a link with no readable job id are all left out. A gh/API failure
    propagates, as in :func:`orphaned_check_names`.
    """
    running: list[tuple[str, str]] = []
    for name, link in pending:
        run = actions_run_of(link)
        job = _ACTIONS_JOB_LINK_RE.search(link)
        if run is None or job is None:
            continue
        if job_status(job.group(1), job.group(2)) == "in_progress":
            repo, run_id = run
            running.append((name, f"https://github.com/{repo}/actions/runs/{run_id}"))
    return running


def format_wait(secs: float) -> str:
    """Render a wait duration as ``1h02m`` / ``3m05s`` / ``42s``."""
    whole = int(secs)
    hours, rest = divmod(whole, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours}h{minutes:02d}m"
    if minutes:
        return f"{minutes}m{seconds:02d}s"
    return f"{seconds}s"


def _pending_checks(checks: list[dict[str, str]]) -> list[tuple[str, str]]:
    """``(name, link)`` of every check still in the ``pending`` bucket, in order."""
    return [
        (str(c.get("name")), str(c.get("link") or ""))
        for c in checks
        if c.get("bucket") == _PENDING_BUCKET
    ]


def wait_for_checks(
    pr: str,
    *,
    poll_interval: int = _POLL_INTERVAL_SECS,
    poll_timeout: int | None = None,
    required: Collection[str] | None,
) -> None:
    """Block until all checks on *pr* reach a terminal state, bounded by a deadline.

    The single check waiter behind every merge path — ``vrg-release``
    (merge-release, back-merge-bump) and ``vrg-update-deps``.
    Polls :func:`pr_checks` (which re-classifies a
    stale check-run GitHub has already concluded, #3170) until every check is
    terminal **and** every required status check of the base branch is
    registered and non-pending (#3061), then returns — leaving ``pr_merge``'s
    ``failed_check_names`` gate to catch any failure. It also returns at once
    when a required check is unregistered and its producing job
    (:data:`UPLOADED_CHECK_JOBS`) has failed, live per
    :func:`failed_check_names`, while other checks may still be pending: the
    check (``Semgrep OSS``) can then never arrive, and the failure already
    refuses the merge (#4294). A required check with no known producer gets
    the generic rule: the wait returns once every registered check has
    finished and a live one has failed. Zero registered checks is
    not terminal (#2623), and the head is re-read on every poll, so a moved head
    is followed rather than pinned. *required* is the caller's
    :func:`required_check_names` result, passed through unchanged — a
    collection (empty to disable), or ``None`` when the lookup failed. An unknown set
    (``None``) falls back to waiting on registered checks only (#3061), but a
    stale check can then never be passed (see below, #3379).

    While waiting it prints each pending check with how long this wait has seen
    it pending — whenever the pending set changes and at least every
    :data:`_PROGRESS_INTERVAL_SECS` — so a stuck check is obvious long before the
    deadline.

    Stale check-runs are caught *while* waiting, not only at the deadline
    (#3358): a pending check still pending :data:`_STALE_GRACE_SECS` after its
    backing Actions run completed is decided by the backing job's own
    conclusion (:class:`_StaleCheckProbe`). A job that succeeded passes the check
    with a warning naming it — unless the check is a required status check, or
    the required set is unknown, since GitHub would then still block the merge
    on it (#3379). Those, and any other or unreadable conclusion, are suspected
    orphans: re-polled, with a warning naming them, for the
    :func:`orphan_grace_secs` grace period (``$VRG_ORPHAN_GRACE``, else 300s)
    after their run completed, since GitHub may be writing results back late
    (#3431). A result arriving in that window lets the wait finish normally;
    only once it runs out is :class:`OrphanedCheckError` raised, naming how long
    each check waited. A genuinely failing check is untouched and still caught
    by ``pr_merge.failed_check_names``.

    *poll_timeout* defaults to :func:`checks_timeout_secs`
    (``$VRG_CHECKS_TIMEOUT``, else 4500s) and remains the backstop for
    genuinely long-running checks. When it elapses with checks still
    pending, each is cross-checked against its backing workflow run: a
    non-terminal check over a *completed* run is a GitHub orphan and raises
    :class:`OrphanedCheckError`; otherwise :class:`ChecksTimeoutError` names every
    still-pending check and its link, and its ``running`` lists those whose
    own job is in progress (:func:`running_check_runs`), so the
    caller can tell a slow job from a stuck one (#4200).

    Transient GitHub API errors (401/502/503/504/429) are retried
    automatically via the library-level retry wrapper.
    """
    timeout = checks_timeout_secs() if poll_timeout is None else poll_timeout
    grace = orphan_grace_secs()
    # An unreadable required set gates on registered checks only (#3061); the
    # stale probe still sees it as unknown and refuses to pass a stale check.
    gate = frozenset() if required is None else required
    deadline = time.monotonic() + timeout
    announced: dict[str, str] = {}
    first_seen: dict[tuple[str, str], float] = {}
    reported: tuple[tuple[str, str], ...] = ()
    last_report = 0.0
    stale = _StaleCheckProbe(required, grace)
    # The failed-bucket names last found to live only on superseded runs, so
    # the rollup is not re-read on every poll for the same set (#4294).
    dismissed: tuple[str, ...] = ()
    while True:
        checks = pr_checks(pr)
        if _checks_terminal(checks, gate):
            return  # let pr_merge.failed_check_names catch any failure
        now = time.monotonic()
        # At the deadline the orphan backstop below decides instead.
        if now < deadline and stale.apply(checks, now) and _checks_terminal(checks, gate):
            return  # every still-pending check was stale over a successful job
        outstanding = outstanding_required_checks(checks, gate)
        decided = tuple(_failure_decided_names(checks, gate))
        if decided and decided != dismissed:
            live = set(failed_check_names(pr))
            decisive = [name for name in decided if name in live]
            if decisive:
                unregistered = [n for n, why in outstanding.items() if why == "not registered"]
                print(
                    f"Required checks not registered: {', '.join(unregistered)}; "
                    f"{describe_check_results(checks, decisive)} already refuses the "
                    "merge. Not waiting for them."
                )
                return  # pr_merge's failed-checks gate reports the failure
            dismissed = decided
        if outstanding and outstanding != announced:
            print(f"Awaiting required checks: {describe_outstanding(outstanding)}")
        announced = outstanding
        pending = _pending_checks(checks)
        for key in pending:
            first_seen.setdefault(key, now)
        current = tuple(pending)
        if pending and (current != reported or now - last_report >= _PROGRESS_INTERVAL_SECS):
            waits = ", ".join(
                f"{name} ({format_wait(now - first_seen[(name, link)])})" for name, link in pending
            )
            print(f"Pending checks: {waits}")
            reported, last_report = current, now
        if now >= deadline:
            orphans = orphaned_check_names(pr)
            if orphans:
                # The close/reopen recovery this advises replaces the run,
                # leaving cancelled check-runs from the superseded attempt on the
                # commit. Those are now harmless: failed_check_names ignores
                # check-runs that live only on a superseded run (#2897).
                raise OrphanedCheckError(
                    f"GitHub left {', '.join(orphans)} non-terminal after its "
                    f"backing workflow run completed (orphaned check-run). {_ORPHAN_RECOVERY}"
                )
            detail = f"checks still pending after {timeout}s"
            if pending:
                detail += ": " + ", ".join(
                    f"{name} ({link or 'no link'})" for name, link in pending
                )
            elif not checks:
                detail += "; no checks registered on the PR head"
            if outstanding:
                detail += f"; outstanding required checks: {describe_outstanding(outstanding)}"
            raise ChecksTimeoutError(pr, detail, pending, running_check_runs(pending))
        time.sleep(poll_interval)


_FAILED_BUCKETS = frozenset({"fail", "cancel"})


def _superseded_check_names(pr: str) -> set[str]:
    """Names of check-runs that exist only on *superseded* workflow runs.

    A commit can carry check-runs from several runs of the same workflow — e.g.
    when ``concurrency: cancel-in-progress`` cancels an earlier attempt after a
    close/reopen, or a re-run supersedes a prior one. GitHub keeps every such
    check-run on the commit, and a cancelled attempt often carries the
    *unexpanded* matrix job name (``… / ${{ matrix.version }}``) because it was
    killed before its matrix expanded, so it never shares a name with — and is
    never superseded by — the latest run's expanded, passing checks
    (``… / 3.12``).

    Those stale check-runs are not real failures (GitHub's own merge-state
    ignores them, reporting the PR ``CLEAN``), but ``failed_check_names`` would
    otherwise count their ``cancel`` bucket as a failure and block an
    otherwise-clean merge (#2897). This returns the names to subtract: a name is
    superseded when *every* occurrence of it belongs to a run older than the
    latest run of its workflow. A ``cancel``/``fail`` on the *latest* run keeps
    its name live and is therefore still reported.

    Run identity comes from the Actions run id in each check's ``detailsUrl``
    (:data:`_ACTIONS_RUN_LINK_RE`); a check-run with no resolvable run id, or a
    non-``CheckRun`` status context (an app-posted status), is treated as live
    and never suppressed.
    """
    parsed: list[tuple[str, object, int | None]] = []
    latest: dict[object, int] = {}
    for node in _status_check_rollup(pr):
        if node.get("__typename") != "CheckRun":
            continue
        name = str(node.get("name"))
        workflow = node.get("workflowName")
        match = _ACTIONS_RUN_LINK_RE.search(str(node.get("detailsUrl") or ""))
        run_id = int(match.group(1)) if match else None
        parsed.append((name, workflow, run_id))
        if run_id is not None and run_id > latest.get(workflow, 0):
            latest[workflow] = run_id
    all_names = {name for name, _, _ in parsed}
    live = {
        name
        for name, workflow, run_id in parsed
        if run_id is None or run_id == latest.get(workflow)
    }
    return all_names - live


def failed_check_names(pr: str) -> list[str]:
    """Return the names of checks on *pr* whose result is a genuine failure.

    ``gh pr checks --watch`` (without ``--fail-fast``) exits 0 even when a
    check fails — its non-zero exit code 8 signals *pending*, not *failure* —
    so a green verdict cannot be inferred from the watch command's exit
    status.  This reads each check's ``bucket`` (gh's categorization of the
    check ``state`` into ``pass``/``fail``/``pending``/``skipping``/``cancel``)
    and returns the names whose bucket is ``fail`` or ``cancel``.  An empty
    list means every check passed or was skipped.

    ``gh pr checks`` reports check-runs across *all* workflow runs on the head
    commit, so a cancelled check-run left behind by a superseded earlier run
    (common after a close/reopen under ``concurrency: cancel-in-progress``)
    would otherwise be miscounted as a failure and block a PR that GitHub itself
    reports ``MERGEABLE``/``CLEAN`` (#2897). Names that exist only on superseded
    runs are subtracted via :func:`_superseded_check_names`; a ``cancel``/``fail``
    on the *latest* run still counts. The rollup is queried only when at least
    one check is failing, so the all-green path stays a single ``gh`` call. A
    still-``pending`` check GitHub has in fact concluded is re-bucketed by its
    conclusion first (:func:`_reconcile_stale_checks`, #3170), so a stale
    check-run that concluded in failure is still reported.

    ``gh pr checks`` exits non-zero when checks are failing or pending but
    still emits the requested JSON on stdout, so the call tolerates a
    non-zero exit and derives the verdict from the data rather than the exit
    code.  A real API error (non-zero exit with neither JSON nor "no checks
    reported") is retried while transient and then surfaced via
    :func:`run_tolerating` (#3151); a check-state exit is never retried.
    Empty stdout on a zero exit is surfaced as an error rather than silently
    treated as a pass.
    """
    cmd = ("gh", "pr", "checks", pr, "--json", "name,bucket,link")
    result = run_tolerating(cmd, is_answer=_is_checks_answer)
    out = result.stdout.strip()
    if not out:
        if _NO_CHECKS_MARKER in (result.stderr or "").lower():
            # Zero checks registered for the head — transient (right after PR
            # creation or a head move), not a real API error. No checks means no
            # *known* failures, mirroring pr_checks' handling of the same marker.
            # Raising here (instead of tolerating) was the defect that crashed the
            # finalize merge gate during the registration race (#2623).
            return []
        raise GitHubAPIError(result.returncode or 1, cmd, stderr=result.stderr)
    checks = _reconcile_stale_checks(pr, cast("list[dict[str, str]]", json.loads(out)))
    failing = [str(c["name"]) for c in checks if c.get("bucket") in _FAILED_BUCKETS]
    if not failing:
        return []
    superseded = _superseded_check_names(pr)
    return [name for name in failing if name not in superseded]


def pr_checks(pr: str) -> list[dict[str, str]]:
    """Return the PR's checks as ``{name, bucket, state, link}`` dicts.

    ``gh pr checks`` exits non-zero while checks are failing or pending but
    still emits the requested JSON, so the verdict is derived from the data,
    not the exit code. When *no* checks are registered for the head commit,
    ``gh`` prints nothing and reports "no checks reported"; that is a valid
    empty result (checks may not have started), distinct from an API error,
    which is retried while transient and then surfaced (#3151). Empty stdout
    on a zero exit is surfaced as an error too.

    ``link`` is included so orphan detection can map a still-pending check
    back to its backing Actions run (see :func:`orphaned_check_names`), and so
    a pending check GitHub has in fact concluded is re-bucketed by its
    conclusion (:func:`_reconcile_stale_checks`, #3170).
    """
    cmd = ("gh", "pr", "checks", pr, "--json", "name,bucket,state,link")
    result = run_tolerating(cmd, is_answer=_is_checks_answer)
    out = result.stdout.strip()
    if out:
        return _reconcile_stale_checks(pr, cast("list[dict[str, str]]", json.loads(out)))
    if "no checks reported" in result.stderr.lower():
        return []
    raise GitHubAPIError(result.returncode or 1, cmd, stderr=result.stderr)


def post_check_run(
    repo: str,
    *,
    name: str,
    head_sha: str,
    conclusion: str,
    title: str,
    summary: str,
) -> None:
    """Post a completed check-run to ``repo`` for ``head_sha``.

    Check-runs are GitHub-App-only; ``write_json`` injects the App installation
    token via :func:`_gh_env`. The check is bound to ``head_sha``, so a later
    push leaves the new commit unchecked until a fresh run is posted — the
    per-commit semantics the merge gate relies on (§10).
    """
    write_json(
        "POST",
        f"repos/{repo}/check-runs",
        {
            "name": name,
            "head_sha": head_sha,
            "status": "completed",
            "conclusion": conclusion,
            "output": {"title": title, "summary": summary},
        },
    )


def mergeable(pr: str) -> str:
    """Return the PR's mergeable status (e.g. ``MERGEABLE``, ``CONFLICTING``, ``UNKNOWN``)."""
    return read_output(
        "pr",
        "view",
        pr,
        "--json",
        "mergeable",
        "--jq",
        ".mergeable",
    )


def merge_state_status(pr: str) -> str:
    """Return the PR's mergeStateStatus (e.g. ``CLEAN``, ``BEHIND``, ``DIRTY``)."""
    return read_output(
        "pr",
        "view",
        pr,
        "--json",
        "mergeStateStatus",
        "--jq",
        ".mergeStateStatus",
    )


def merge_status(pr: str) -> dict[str, str]:
    """Return merge state and review decision for a PR.

    Single API call returning ``{"mergeStateStatus": ..., "reviewDecision": ...}``.
    """
    result = read_json(
        "pr",
        "view",
        pr,
        "--json",
        "mergeStateStatus,reviewDecision",
    )
    if not isinstance(result, dict):
        msg = f"unexpected API response for pr view {pr}"
        raise GitHubAPIError(1, f"gh pr view {pr}", msg)
    state = str(result.get("mergeStateStatus", ""))
    review = result.get("reviewDecision")
    return {"mergeStateStatus": state, "reviewDecision": str(review) if review else ""}


def current_repo(*, cwd: str | Path | None = None) -> str:
    """Return ``OWNER/REPO`` for the git remote of *cwd* (default: the current directory).

    *cwd* lets a caller resolve another local checkout (e.g. a fleet sweep's
    clone) the same way, without changing the process's directory. The App
    token is then minted for the clone's own org, read from its ``origin``
    remote, never the org of the process's directory, so the call runs under
    the installation of the org that owns the clone (#3463). A clone
    whose org cannot be detected raises :class:`ValueError`, and an org with
    no App installation raises :class:`NoInstallationError`.
    """
    args = ("repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner")
    if cwd is None:
        return read_output(*args)
    org = detect_org(cwd=cwd)
    if org is None:
        msg = f"cannot determine the GitHub owner of {cwd}: no GitHub 'origin' remote"
        raise ValueError(msg)
    with target_org(org):
        result = _run_with_retry(  # noqa: S607
            ("gh", *args), check=True, text=True, capture_output=True, cwd=cwd
        )
    return result.stdout.strip()


def current_org() -> str:
    """Return the OWNER of the current directory's git remote."""
    return current_repo().split("/", 1)[0]


def head_sha(pr: str) -> str:
    """Return the HEAD commit SHA for a PR."""
    return read_output("pr", "view", pr, "--json", "headRefOid", "--jq", ".headRefOid")


def update_branch(pr: str) -> None:
    """Fast-forward merge the base branch into the PR branch.

    Uses the GitHub REST API ``PUT /repos/{owner}/{repo}/pulls/{number}/update-branch``.
    Only appropriate when the branch is behind the base — not when there are
    merge conflicts.

    The repo is read from the PR's own URL, as ``gh pr view`` resolved it, not
    from the current directory's remote: a PR given by URL from a checkout of
    another repo would otherwise update the wrong PR or 404 (#3976). A PR whose
    repo or number cannot be read is an error rather than a guess.
    """
    repo, number = pr_repo_and_number(pr, "update-branch")
    read_output("api", f"repos/{repo}/pulls/{number}/update-branch", "-X", "PUT")


_UPDATE_BRANCH_REBASE_MUTATION = """
mutation($id: ID!, $head: GitObjectID!) {
  updatePullRequestBranch(
    input: {pullRequestId: $id, expectedHeadOid: $head, updateMethod: REBASE}
  ) {
    pullRequest { headRefOid }
  }
}
"""


def _update_branch_rebase_error(pr: str, detail: str) -> GitHubAPIError:
    return GitHubAPIError(
        1,
        ("gh", "api", "graphql", "updatePullRequestBranch"),
        stderr=f"update-branch by rebase failed for PR {pr}: {detail}",
    )


def update_branch_rebase(pr: str, *, expected_head: str) -> None:
    """Rebase *pr*'s head branch onto its base, server-side.

    A batch PR stays linear, one commit per issue, so it is never updated by
    merging its base in (:func:`update_branch`), which adds a merge commit
    (epic vergil-project/.github#1019). This calls GraphQL
    ``updatePullRequestBranch`` with ``updateMethod: REBASE`` and
    ``expectedHeadOid``, so GitHub refuses the update if the head has moved
    off *expected_head*. The PR is resolved by ``gh pr view``, so a URL names
    its own repo. A failed read or update, GraphQL errors included, raises
    :class:`GitHubAPIError`, and so does a response with no updated pull
    request, rather than read as done.
    """
    node_id = read_output("pr", "view", pr, "--json", "id", "--jq", ".id")
    if not node_id:
        raise _update_branch_rebase_error(pr, "the PR's node ID could not be read")
    try:
        data = graphql(_UPDATE_BRANCH_REBASE_MUTATION, id=node_id, head=expected_head)
    except RuntimeError as exc:
        raise _update_branch_rebase_error(pr, str(exc)) from exc
    updated = _as_obj(_as_obj(data.get("updatePullRequestBranch")).get("pullRequest"))
    if not isinstance(updated.get("headRefOid"), str):
        raise _update_branch_rebase_error(pr, f"no updated pull request in the response: {data!r}")


def pr_state(pr: str) -> str:
    """Return the PR state: ``OPEN``, ``CLOSED``, or ``MERGED``."""
    return read_output("pr", "view", pr, "--json", "state", "--jq", ".state")


def is_draft(pr: str) -> bool:
    """Return True if *pr* is a draft."""
    return read_output("pr", "view", pr, "--json", "isDraft", "--jq", ".isDraft") == "true"


def head_ref(pr: str) -> str:
    """Return the PR's head branch name."""
    return read_output("pr", "view", pr, "--json", "headRefName", "--jq", ".headRefName")


def base_ref(pr: str) -> str:
    """Return the PR's base (target) branch name."""
    return read_output("pr", "view", pr, "--json", "baseRefName", "--jq", ".baseRefName")


def merge_commit_sha(pr: str) -> str:
    """Return the SHA of the commit *pr*'s merge produced on the base branch.

    ``mergeCommit.oid`` is the resulting base-branch commit regardless of
    strategy — the merge commit for ``--merge``, the squashed commit for
    ``--squash``, the last rebased commit for ``--rebase`` — and is the
    ``headSha`` the base-branch push event hands to the CD workflow. Empty
    string if the PR is not yet merged (no merge commit exists).
    """
    return read_output("pr", "view", pr, "--json", "mergeCommit", "--jq", '.mergeCommit.oid // ""')


# GraphQL caps a connection page at 100 nodes. A PR closing more than that is
# not expected; if one does, the read refuses rather than act on part of it.
_CLOSING_REFS_PAGE = 100

_CLOSING_REFS_QUERY = f"""
query($owner: String!, $name: String!, $number: Int!) {{
  repository(owner: $owner, name: $name) {{
    pullRequest(number: $number) {{
      state
      mergedAt
      closingIssuesReferences(first: {_CLOSING_REFS_PAGE}) {{
        totalCount
        nodes {{ number state repository {{ nameWithOwner }} }}
      }}
    }}
  }}
}}
"""


@dataclass(frozen=True)
class ClosingIssue:
    """One issue GitHub lists as closed by a PR (its ``closingIssuesReferences``)."""

    repo: str
    number: int
    state: str

    @property
    def ref(self) -> str:
        """The issue as ``OWNER/REPO#N``."""
        return f"{self.repo}#{self.number}"


@dataclass(frozen=True)
class PRClosingReferences:
    """A PR's state and the issues GitHub itself says it closes."""

    repo: str
    number: int
    state: str
    merged_at: str | None
    issues: tuple[ClosingIssue, ...]

    @property
    def ref(self) -> str:
        """The PR as ``OWNER/REPO#N``."""
        return f"{self.repo}#{self.number}"


def _closing_refs_error(pr: str, detail: str) -> GitHubAPIError:
    return GitHubAPIError(
        1,
        ("gh", "api", "graphql"),
        stderr=f"cannot read the closing issue references of PR {pr}: {detail}",
    )


def _closing_issue(pr: str, node: object) -> ClosingIssue:
    fields = _as_obj(node)
    number = fields.get("number")
    state = fields.get("state")
    repo = _as_obj(fields.get("repository")).get("nameWithOwner")
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        raise _closing_refs_error(pr, f"a reference has no valid number: {node!r}")
    if state not in ("OPEN", "CLOSED"):
        raise _closing_refs_error(pr, f"a reference has an unknown state: {node!r}")
    if not isinstance(repo, str) or "/" not in repo:
        raise _closing_refs_error(pr, f"a reference has no repository: {node!r}")
    return ClosingIssue(repo=repo, number=number, state=state)


def pr_closing_references(pr: str) -> PRClosingReferences:
    """Return *pr*'s state and the issues GitHub lists as its closing references.

    The list is GitHub's own ``closingIssuesReferences`` (closing keywords and
    manual Development links), never parsed from the PR text, so an issue the
    PR only mentions is never in it (issue #4002). The repo is read from the
    PR itself, and each reference keeps its own repo, so a cross-repo
    reference is never mistaken for one in the PR's repo. A response that is
    not what was asked for, or a list longer than one page, raises
    :class:`GitHubAPIError` rather than return a partial or guessed answer.
    """
    repo, number = pr_repo_and_number(pr, "its closing issue references")
    owner, name = repo.split("/", 1)
    data = graphql(_CLOSING_REFS_QUERY, owner=owner, name=name, number=number)
    node = _as_obj(_as_obj(data.get("repository")).get("pullRequest"))
    state = node.get("state")
    if state not in ("OPEN", "CLOSED", "MERGED"):
        raise _closing_refs_error(pr, f"no pull request state in the response: {data!r}")
    merged_at = node.get("mergedAt")
    if merged_at is not None and not isinstance(merged_at, str):
        raise _closing_refs_error(pr, f"mergedAt is not a timestamp: {merged_at!r}")
    refs = _as_obj(node.get("closingIssuesReferences"))
    total = refs.get("totalCount")
    nodes = refs.get("nodes")
    if not isinstance(total, int) or isinstance(total, bool) or not isinstance(nodes, list):
        raise _closing_refs_error(pr, f"no closingIssuesReferences in the response: {data!r}")
    issues = tuple(_closing_issue(pr, item) for item in cast("list[object]", nodes))
    if total != len(issues):
        raise _closing_refs_error(
            pr, f"GitHub lists {total} closing references but returned {len(issues)}"
        )
    return PRClosingReferences(
        repo=repo, number=number, state=state, merged_at=merged_at, issues=issues
    )


def close_issue(
    repo: str,
    number: int,
    *,
    comment: str,
    reason: Literal["completed", "not planned"] = "completed",
) -> None:
    """Close *repo*#*number* with *reason*, posting *comment*; raise on failure.

    *reason* is ``"completed"`` unless the caller says otherwise, so the existing
    callers close as completed as before.
    """
    run(
        "issue",
        "close",
        str(number),
        "--repo",
        repo,
        "--reason",
        reason,
        "--comment",
        comment,
    )


def merge(pr: str, *, strategy: str, match_head: str | None = None, admin: bool = False) -> None:
    """Merge a PR synchronously (without ``--auto``).

    ``strategy`` is one of ``"merge"``, ``"squash"``, ``"rebase"`` — passed
    through as ``--merge``, ``--squash``, ``--rebase``.

    ``match_head``, when given, is passed as ``--match-head-commit``: GitHub
    merges only while the PR's head is still that commit, so a head pushed
    after the caller checked it is refused, never merged unchecked (a batch
    PR, epic vergil-project/.github#1019).

    ``admin`` passes ``--admin``: the merge uses the caller's ruleset and
    branch-protection bypass, which also skips the base branch's required
    checks and reviews. It requires ``match_head``, so a bypassed merge is
    always pinned to the head the caller checked; the release PR's merge into
    ``main`` is its only use (vergil-project/vergil-tooling#5095).

    Does not pass ``--delete-branch`` — branch cleanup is the caller's
    own step after the merge completes.
    """
    if admin and match_head is None:
        msg = "an --admin merge must be pinned with match_head"
        raise ValueError(msg)
    args = ["pr", "merge", f"--{strategy}"]
    if admin:
        args.append("--admin")
    if match_head is not None:
        args += ["--match-head-commit", match_head]
    run(*args, pr)


#: Upper bound on a ``gh issue list`` / ``gh repo list`` / ``gh search`` lookup
#: (#4038). ``gh search`` returns at most 1000 results however many pages it
#: follows, so a search can never usefully ask for more.
LISTING_LIMIT = 1000


class EpicListTruncatedError(ValueError):
    """A listing reached its limit, so a row the caller needs may lie beyond it."""


def refuse_truncated(rows: object, limit: int, what: str) -> None:
    """Raise :class:`EpicListTruncatedError` if *rows* is a list *limit* long or more.

    gh stops at ``--limit`` without saying so, so a result that long may be cut
    off and nothing read from it, absence above all, can be trusted.
    """
    if isinstance(rows, list) and len(rows) >= limit:
        raise EpicListTruncatedError(
            f"{what} reached its {limit}-row limit; refusing to act on a possibly truncated list"
        )


def list_org_repos(org: str) -> list[str]:
    """Return the bare names of all (non-archived) repositories in *org*.

    Asks for up to :data:`~vergil_tooling.lib.github.LISTING_LIMIT` repos and
    raises :class:`EpicListTruncatedError` when it
    gets that many, since the list may then be cut off (#4051). A response
    that is not a list, or a row with no string ``name``, raises
    :class:`TypeError` rather than read as an empty or shorter fleet (#4058).
    """
    raw: Any = read_json(
        "repo",
        "list",
        org,
        "--no-archived",
        "--limit",
        str(LISTING_LIMIT),
        "--json",
        "name",
    )
    refuse_truncated(raw, LISTING_LIMIT, f"the repo list of {org}")
    if not isinstance(raw, list):
        msg = f"gh repo list {org} returned {type(raw).__name__}, expected a list"
        raise TypeError(msg)
    names: list[str] = []
    for row in raw:
        name = row.get("name") if isinstance(row, dict) else None
        if not isinstance(name, str) or not name:
            msg = f"gh repo list {org} returned a row with no repo name: {row!r}"
            raise TypeError(msg)
        names.append(name)
    return names


def list_project_repos(owner: str, project: str) -> list[str]:
    """Return sorted, unique repos of *owner* linked to GitHub Project *project*.

    Lists up to :data:`~vergil_tooling.lib.github.LISTING_LIMIT` of *owner*'s
    repos and filters them here rather than through ``--jq``, so the
    truncation check sees every row gh returned: a listing that reaches the
    limit raises :class:`EpicListTruncatedError`
    instead of silently dropping the project repos past it (#4051).
    """
    if not project.isdigit():
        msg = f"project must be a GitHub Project number, got {project!r}"
        raise ValueError(msg)
    number = int(project)
    raw: Any = read_json(
        "repo",
        "list",
        owner,
        "--limit",
        str(LISTING_LIMIT),
        "--json",
        "nameWithOwner,projectsV2",
    )
    refuse_truncated(raw, LISTING_LIMIT, f"the repo list of {owner}")
    if not isinstance(raw, list):
        msg = f"gh repo list {owner} returned {type(raw).__name__}, expected a list"
        raise TypeError(msg)
    repos: set[str] = set()
    for row in raw:
        projects = row.get("projectsV2") if isinstance(row, dict) else None
        nodes = projects.get("Nodes") if isinstance(projects, dict) else None
        if not isinstance(nodes, list):
            continue
        if any(isinstance(n, dict) and n.get("number") == number for n in nodes):
            repos.add(str(row["nameWithOwner"]))
    return sorted(repos)


def download_api_binary(endpoint: str, dest: Path) -> None:
    """GET a binary REST *endpoint* (e.g. an artifact ``/zip``) into *dest*.

    :func:`read_output` decodes stdout as text, which corrupts a binary body,
    so the response is streamed straight from ``gh api``'s stdout into *dest*.
    Each attempt reopens *dest* for writing, so a transient failure retried by
    :func:`retry.call_with_retry` never leaves a partial earlier body behind.
    A failure raises :class:`GitHubAPIError` (:class:`MissingGitHubTokenError`
    for a missing token) carrying ``gh``'s stderr, exactly like the other
    wrappers (issue #3171). With a token source registered, every attempt
    gets the source's current token (#4496).
    """
    cmd = ("gh", "api", endpoint)

    def _attempt(env: dict[str, str] | None) -> subprocess.CompletedProcess[str]:
        kwargs: dict[str, Any] = {} if env is None else {"env": env}
        with dest.open("wb") as fh:
            checked: subprocess.CompletedProcess[str] = subprocess.run(  # noqa: S603
                cmd, check=True, stdout=fh, stderr=subprocess.PIPE, text=True, **kwargs
            )
            return checked

    try:
        retry.call_with_retry(_attempt, env_factory=_gh_env_factory())
    except subprocess.CalledProcessError as exc:
        error_type = (
            MissingGitHubTokenError if _is_missing_token_error(exc.stderr) else GitHubAPIError
        )
        raise error_type(exc.returncode, exc.cmd, None, exc.stderr) from exc
