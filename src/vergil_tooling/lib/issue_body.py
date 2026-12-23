"""Read, write and edit an issue body line by line, keeping its line endings.

The commands that rewrite one marked region of an issue body
(``vrg-epic-docs``, ``vrg-checkpoint``) share this module: the body is split
into lines that keep their endings (:func:`split_lines`), so a ``\\r\\n`` body
(GitHub's web editor saves those) keeps every byte outside the region, and
written back whole (:func:`write_body`). A command that records its edit in
the issue's log posts the record with :func:`post_comment`.

The read is the trust layer's: :func:`read_body` goes through
:func:`vergil_tooling.lib.trust.read_issue`, and the forge's own reader is a
separate task. The write and the comment pick their forge by the clone's
origin: in a clone whose ``origin`` is on the local forge they go to the forge
(:mod:`vergil_tooling.lib.forgejo.issues`), else to GitHub, as before. A forge
call is never retried.

A caller that reports a failed write or comment catches :data:`WRITE_ERRORS`,
which names every error the write and the comment can raise: the GitHub error
(:class:`~vergil_tooling.lib.github.GitHubAPIError`) and, in a forge clone, the
forge's :data:`FORGE_WRITE_ERRORS`. A caller that already handles the GitHub
error alone catches :data:`FORGE_WRITE_ERRORS` as well, so a forge clone gets
the same named failure.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from vergil_tooling.lib import forge_access, github, trust
from vergil_tooling.lib.epics import IssueRef
from vergil_tooling.lib.forgejo import issues as forge_issues
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoError, forge_client

if TYPE_CHECKING:
    from vergil_tooling.lib.forgejo.client import ForgejoClient
    from vergil_tooling.lib.trusted_authors import TrustedAuthors

# The errors a forge clone's write or comment raises: the forge's HTTP error
# and the forge credential refused before any request was sent.
FORGE_WRITE_ERRORS: tuple[type[Exception], ...] = (ForgejoError, ForgeCredentialError)

# Every error :func:`write_body` and :func:`post_comment` raise, in either clone.
WRITE_ERRORS: tuple[type[Exception], ...] = (github.GitHubAPIError, *FORGE_WRITE_ERRORS)


def split_lines(body: str) -> list[str]:
    """*body*'s lines, each with its line ending.

    Only ``\\n`` (with an optional ``\\r`` before it) ends a line, as in
    Markdown; :meth:`str.splitlines` would also split on a form feed, U+2028
    and the like, which render inside one line.
    """
    parts = body.split("\n")
    lines = [part + "\n" for part in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def line_content(line: str) -> str:
    """*line* without its line ending."""
    return line.rstrip("\r\n")


def line_ending(body: str) -> str:
    """The body's line ending: that of its first line break, ``\\n`` by default."""
    index = body.find("\n")
    return "\r\n" if index > 0 and body[index - 1] == "\r" else "\n"


def _issue_endpoint(owner: str, repo: str, number: int) -> str:
    return f"repos/{owner}/{repo}/issues/{number}"


def read_body(owner: str, repo: str, number: int, *, authors: TrustedAuthors | None = None) -> str:
    """The body of issue *owner*/*repo*#*number*, read only when the trust layer trusts it.

    A command that parses the body and writes it back reads it through
    :func:`vergil_tooling.lib.trust.read_issue` with ``require_body=True``
    (spec §5.2 of epic vergil-project/.github#1467): a body whose author or
    an editor holds no role raises
    :class:`~vergil_tooling.lib.trust.UntrustedContentError` (metadata only),
    and a read the layer cannot complete raises
    :class:`~vergil_tooling.lib.trust.TrustReadError`. An issue with no body
    gives ``""``. *authors* defaults to the loaded configuration, whose
    errors propagate.
    """
    content = trust.read_issue(f"{owner}/{repo}", number, require_body=True, authors=authors)
    return content.body or ""


def _forge_client() -> ForgejoClient | None:
    """The forge client when this clone's ``origin`` is on the forge, else ``None``.

    The test is :func:`vergil_tooling.lib.forge_access.forge_remote`, as ``vrg-git`` uses.
    """
    return forge_client() if forge_access.forge_remote(Path.cwd()) else None


def write_body(owner: str, repo: str, number: int, body: str) -> None:
    """Replace issue *owner*/*repo*#*number*'s body with *body*; on the forge in a forge clone.

    A failure raises one of :data:`WRITE_ERRORS` for the caller to report.
    """
    client = _forge_client()
    if client is None:
        github.write_json("PATCH", _issue_endpoint(owner, repo, number), {"body": body})
        return
    forge_issues.edit_body(client, IssueRef(owner, repo, number), body)


def post_comment(owner: str, repo: str, number: int, body: str) -> None:
    """Post *body* as a comment on issue *owner*/*repo*#*number*, exactly once.

    A comment is a create: a failure may hide one that landed, so the POST is
    never retried (:func:`vergil_tooling.lib.github.post_json_once`, or the
    forge's comment call in a forge clone), and a failure raises
    :class:`~vergil_tooling.lib.github.GitHubAPIError` (or one of
    :data:`FORGE_WRITE_ERRORS` on the forge; together they are
    :data:`WRITE_ERRORS`) for the caller to report.
    """
    client = _forge_client()
    if client is None:
        github.post_json_once(f"{_issue_endpoint(owner, repo, number)}/comments", {"body": body})
        return
    forge_issues.comment(client, IssueRef(owner, repo, number), body)
