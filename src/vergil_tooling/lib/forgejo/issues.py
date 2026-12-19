"""Issue operations on the local forge (epic vergil-project/.github#2172, spec 7.2 and 7.4).

Links are Forgejo issue dependencies. Membership: the epic (or archive)
*depends on* each of its tasks. Ordering: the blocked task *depends on* its
blocker. This module only writes the dependency it is told to; telling
membership from ordering is the caller's, by the dependent issue's labels.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from vergil_tooling.lib.epics import IssueRef
from vergil_tooling.lib.forgejo.client import BlockedCloseError, ForgejoError

if TYPE_CHECKING:
    from vergil_tooling.lib.forgejo.client import ForgejoClient


@dataclass(frozen=True)
class ForgeIssue:
    """An issue or pull request as the forge reports it.

    ``author`` is the account the forge holds the text under; ``original_author``
    is the GitHub author a migration recorded (``None`` when none was), and
    ``created_at`` is the creation time the forge reports, the original GitHub
    time for a migrated item (``""`` when it reports none). Content attributed to the
    migration account is history of unknown authorship.
    """

    ref: IssueRef
    title: str
    body: str
    state: str
    labels: frozenset[str]
    author: str
    original_author: str | None
    is_pull: bool
    created_at: str = ""


@dataclass(frozen=True)
class ForgeComment:
    """A comment as the forge reports it."""

    id: int
    body: str
    author: str
    original_author: str | None
    created_at: str = ""


def _path(ref: IssueRef, tail: str = "") -> str:
    return f"/repos/{ref.owner}/{ref.repo}/issues/{ref.number}{tail}"


def _dict(value: object, what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TypeError(f"the forge returned {type(value).__name__} for {what}, not an object")
    return cast("dict[str, Any]", value)


def _rows(value: object, what: str) -> list[dict[str, Any]]:
    """Every row of a paged read (the client has already checked it is a list)."""
    return [_dict(row, what) for row in cast("list[object]", value)]


def _split_repo(repo: str) -> tuple[str, str]:
    owner, sep, name = repo.partition("/")
    if not sep or not owner or not name or "/" in name:
        raise ValueError(f"repo {repo!r} must be <owner>/<repo>")
    return owner, name


def _ref_of(row: dict[str, Any]) -> IssueRef:
    owner, name = _split_repo(row["repository"]["full_name"])
    return IssueRef(owner, name, int(row["number"]))


def _issue_of(row: dict[str, Any], ref: IssueRef) -> ForgeIssue:
    return ForgeIssue(
        ref=ref,
        title=row["title"],
        body=row["body"] or "",
        state=row["state"],
        labels=frozenset(label["name"] for label in row["labels"]),
        author=row["user"]["login"],
        original_author=row.get("original_author") or None,
        is_pull=row.get("pull_request") is not None,
        created_at=row.get("created_at") or "",
    )


def get_issue(c: ForgejoClient, ref: IssueRef) -> ForgeIssue:
    """Read one issue or pull request."""
    return _issue_of(_dict(c.request("GET", _path(ref)), ref.slug), ref)


def list_issues(c: ForgejoClient, repo: str) -> list[ForgeIssue]:
    """Read every issue and every pull request of *repo* (``owner/repo``), open or closed.

    Every page is read; a failure on any page is raised as the client raises it
    (a :class:`ForgejoError` whose path names the repo), never swallowed.
    """
    owner, name = _split_repo(repo)
    rows = _rows(c.request("GET", f"/repos/{owner}/{name}/issues?state=all", paged=True), repo)
    return [_issue_of(row, IssueRef(owner, name, int(row["number"]))) for row in rows]


def list_comments(c: ForgejoClient, ref: IssueRef) -> list[ForgeComment]:
    """Read every comment of an issue, oldest first, in one unpaged read.

    The issue-comments route takes no ``page``/``limit`` in Forgejo 17: its
    swagger (``templates/swagger/v1_json.tmpl`` in codeberg.org/forgejo/forgejo,
    branch v17.0, commit a6161221d8ee540e12e947f9ce8deca6acde2404; operation
    ``issueGetComments``) lists neither, and the forge returns every comment on
    each page, so a paged read would never end. A non-list reply is an error.
    """
    path = _path(ref, "/comments")
    value = c.request("GET", path)
    if not isinstance(value, list):
        raise ForgejoError(200, "GET", path, "the comments read did not return a list")
    rows = _rows(value, ref.slug)
    return [
        ForgeComment(
            id=int(row["id"]),
            body=row["body"] or "",
            author=row["user"]["login"],
            original_author=row.get("original_author") or None,
            created_at=row.get("created_at") or "",
        )
        for row in rows
    ]


def create_issue(c: ForgejoClient, repo: str, title: str, body: str, labels: list[str]) -> IssueRef:
    """Create an issue in ``<owner>/<repo>``, with *labels* by name; return its ref."""
    owner, name = _split_repo(repo)
    row = _dict(
        c.request(
            "POST",
            f"/repos/{owner}/{name}/issues",
            json={"title": title, "body": body},
            ok=(201,),
        ),
        repo,
    )
    ref = IssueRef(owner, name, int(row["number"]))
    if labels:
        add_labels(c, ref, labels)
    return ref


def comment(c: ForgejoClient, ref: IssueRef, body: str) -> int:
    """Post a comment; return its id."""
    row = _dict(
        c.request("POST", _path(ref, "/comments"), json={"body": body}, ok=(201,)), ref.slug
    )
    return int(row["id"])


def add_labels(c: ForgejoClient, ref: IssueRef, labels: list[str]) -> None:
    """Add labels, by name, to an issue."""
    c.request("POST", _path(ref, "/labels"), json={"labels": labels}, ok=(200,))


def remove_label(c: ForgejoClient, ref: IssueRef, label: str) -> None:
    """Remove a label, by name, from an issue; the issue must carry it."""
    row = _dict(c.request("GET", _path(ref)), ref.slug)
    ids = [x["id"] for x in row["labels"] if x["name"] == label]
    if not ids:
        raise ForgejoError(
            404, "DELETE", _path(ref, f"/labels/{label}"), "the issue has no such label"
        )
    c.request("DELETE", _path(ref, f"/labels/{ids[0]}"), ok=(204,))


def dependencies(c: ForgejoClient, ref: IssueRef) -> list[IssueRef]:
    """The issues *ref* depends on: its blockers, or (for an epic) its member tasks."""
    return [
        _ref_of(row)
        for row in _rows(c.request("GET", _path(ref, "/dependencies"), paged=True), ref.slug)
    ]


def blocks(c: ForgejoClient, ref: IssueRef) -> list[IssueRef]:
    """The issues that depend on *ref*."""
    return [
        _ref_of(row) for row in _rows(c.request("GET", _path(ref, "/blocks"), paged=True), ref.slug)
    ]


def _meta(blocker: IssueRef) -> dict[str, object]:
    return {"index": blocker.number, "owner": blocker.owner, "repo": blocker.repo}


def add_dependency(c: ForgejoClient, dependent: IssueRef, blocker: IssueRef) -> None:
    """Make *dependent* depend on *blocker*; a no-op if it already does."""
    if blocker in dependencies(c, dependent):
        return
    c.request("POST", _path(dependent, "/dependencies"), json=_meta(blocker), ok=(201,))


def remove_dependency(c: ForgejoClient, dependent: IssueRef, blocker: IssueRef) -> None:
    """Remove *dependent*'s dependency on *blocker*."""
    c.request("DELETE", _path(dependent, "/dependencies"), json=_meta(blocker), ok=(201,))


def _open_blockers(c: ForgejoClient, ref: IssueRef) -> list[IssueRef]:
    rows = _rows(c.request("GET", _path(ref, "/dependencies"), paged=True), ref.slug)
    return [_ref_of(row) for row in rows if row["state"] == "open"]


def close(c: ForgejoClient, ref: IssueRef) -> None:
    """Close an issue. The forge refuses (412) while it has an open dependency.

    That refusal is raised as :class:`BlockedCloseError` carrying the open
    blockers, read from the issue's dependencies.
    """
    try:
        c.request("PATCH", _path(ref), json={"state": "closed"}, ok=(200, 201))
    except ForgejoError as exc:
        if exc.status != 412:
            raise
        raise BlockedCloseError(
            exc.status, exc.method, exc.path, exc.message, _open_blockers(c, ref)
        ) from exc
