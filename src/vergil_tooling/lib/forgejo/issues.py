"""Issue operations on the local forge (epic vergil-project/.github#2172, spec 7.2 and 7.4).

Links are Forgejo issue dependencies. Membership: the epic (or archive)
*depends on* each of its tasks. Ordering: the blocked task *depends on* its
blocker. This module only writes the dependency it is told to; telling
membership from ordering is the caller's, by the dependent issue's labels.

Every row the forge returns is read through the row accessors of
:mod:`vergil_tooling.lib.forgejo.client`: a row that is reshaped, or lacks or
nulls a field the tooling needs, is a :class:`ForgejoError` naming its ref and key.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from vergil_tooling.lib.forgejo.client import (
    BlockedCloseError,
    ForgejoError,
    as_object,
    as_rows,
    row_field,
    row_int,
    row_list,
    row_object,
    row_text,
)
from vergil_tooling.lib.issue_ref import IssueRef

if TYPE_CHECKING:
    from vergil_tooling.lib.forgejo.client import ForgejoClient


@dataclass(frozen=True)
class ForgeIssue:
    """An issue or pull request as the forge reports it.

    ``author`` is the account the forge holds the text under; ``original_author``
    is the GitHub author a migration recorded (``None`` when none was), and
    ``created_at`` is the creation time the forge reports, the original GitHub
    time for a migrated item (``""`` when it reports none). Content posted by Ghost or
    the migration account with no original author is of unknown authorship (see
    :func:`is_unknown_author`).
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


GHOST_ACCOUNT = "Ghost"
"""The forge's deleted or unknown user (the account of poster ``-1``)."""

MIGRATION_ACCOUNT = "migrator"
"""The account a migration posts history under when it records no original author."""


def is_unknown_author(author: str, original_author: str | None) -> bool:
    """Whether a forge item's authorship is unknown: posted by Ghost or the migration account.

    True only when *original_author* is unset (``None`` or empty) and *author* is
    :data:`GHOST_ACCOUNT` or :data:`MIGRATION_ACCOUNT`. An item that records an
    original author is attributed to that GitHub author, so it is never unknown.
    """
    return not original_author and author in (GHOST_ACCOUNT, MIGRATION_ACCOUNT)


def _path(ref: IssueRef, tail: str = "") -> str:
    return f"/repos/{ref.owner}/{ref.repo}/issues/{ref.number}{tail}"


def _split_repo(repo: str) -> tuple[str, str]:
    owner, sep, name = repo.partition("/")
    if not sep or not owner or not name or "/" in name:
        raise ValueError(f"repo {repo!r} must be <owner>/<repo>")
    return owner, name


def _ref_of(row: dict[str, Any], what: str) -> IssueRef:
    """The ref of a dependency row: its repository's full name and its number."""
    full = row_text(row_object(row, "repository", what), "full_name", what)
    owner, sep, name = full.partition("/")
    if not sep or not owner or not name or "/" in name:
        message = f"the forge row for {what} has a malformed 'full_name' {full!r}"
        raise ForgejoError(200, "GET", what, message)
    return IssueRef(owner, name, row_int(row, "number", what))


def _body(row: dict[str, Any], what: str) -> str:
    """A row's ``body``: required, though it may be null (read as the empty text)."""
    if row_field(row, "body", what, nullable=True) is None:
        return ""
    return row_text(row, "body", what)


def _labels_of(row: dict[str, Any], what: str) -> list[tuple[str, int]]:
    """The ``(name, id)`` of each label an issue row carries."""
    return [
        (row_text(label, "name", what), row_int(label, "id", what))
        for label in row_list(row, "labels", what)
    ]


def _issue_of(row: dict[str, Any], ref: IssueRef) -> ForgeIssue:
    what = ref.slug
    return ForgeIssue(
        ref=ref,
        title=row_text(row, "title", what),
        body=_body(row, what),
        state=row_text(row, "state", what),
        labels=frozenset(name for name, _ in _labels_of(row, what)),
        author=row_text(row_object(row, "user", what), "login", what),
        original_author=row.get("original_author") or None,
        is_pull=row.get("pull_request") is not None,
        created_at=row.get("created_at") or "",
    )


def get_issue(c: ForgejoClient, ref: IssueRef) -> ForgeIssue:
    """Read one issue or pull request."""
    return _issue_of(as_object(c.request("GET", _path(ref)), ref.slug), ref)


_STATES = ("open", "closed", "all")
_KINDS = ("issues", "pulls")


def list_issues(  # noqa: PLR0913
    c: ForgejoClient,
    repo: str,
    *,
    state: str = "all",
    labels: tuple[str, ...] = (),
    query: str | None = None,
    kind: str | None = None,
) -> list[ForgeIssue]:
    """Read the issues and pull requests of *repo* (``owner/repo``) the filters pick.

    *state* is ``open``, ``closed`` or ``all`` (the default); *kind* is ``issues``,
    ``pulls`` or ``None`` for both. *labels* are names an item must all carry, and
    *query* is text its title or body contains. Any other *state* or *kind* is a
    :class:`ValueError`, as is a label name holding a comma (the forge reads the
    labels as a comma-separated list). With no filters every item of the repo is read.

    Every page is read; a failure on any page is raised as the client raises it
    (a :class:`ForgejoError` whose path names the repo), never swallowed.
    """
    if state not in _STATES:
        raise ValueError(f"state {state!r} must be one of {', '.join(_STATES)}")
    if kind is not None and kind not in _KINDS:
        raise ValueError(f"kind {kind!r} must be one of {', '.join(_KINDS)}")
    if any("," in label for label in labels):
        raise ValueError(f"a label name cannot hold a comma: {list(labels)!r}")
    owner, name = _split_repo(repo)
    params: list[tuple[str, str]] = [("state", state)]
    if kind is not None:
        params.append(("type", kind))
    if labels:
        params.append(("labels", ",".join(labels)))
    if query:
        params.append(("q", query))
    path = f"/repos/{owner}/{name}/issues?{urlencode(params)}"
    rows = as_rows(c.request("GET", path, paged=True), repo)
    return [_issue_of(row, IssueRef(owner, name, row_int(row, "number", repo))) for row in rows]


# Forgejo 17 counts the comment rows of two types into an issue's ``comments`` field,
# but its comments route lists only one of them (see :func:`_counted_reviews`).
_UNCOUNTED_REVIEW_STATES = ("PENDING", "REQUEST_REVIEW")


def _counted_reviews(c: ForgejoClient, ref: IssueRef) -> int:
    """How many of a PR's reviews have a row in the forge's ``comments`` count.

    Forgejo 17 (codeberg.org/forgejo/forgejo, branch v17.0) counts the comment rows of
    types ``CommentTypeComment`` and ``CommentTypeReview`` into an issue's
    ``num_comments``: ``models/issues/comment.go``, ``UpdateIssueNumCommentsBuilder``,
    with the types from ``ConversationCountedCommentType``. A published review gets one
    ``CommentTypeReview`` row (``models/issues/review.go``, ``SubmitReview``, and
    ``InsertReviews`` on the migration path). A pending review or a review request gets
    none. The comments route lists only ``CommentTypeComment`` rows
    (``routers/api/v1/repo/issue_comment.go``, ``ListIssueComments``), so each published
    review is in the count and not in the read.

    The reviews route (``routers/api/v1/repo/pull_review.go``, ``ListPullReviews``, via
    ``FindReviews`` with no type filter) lists pending and requested reviews too, so
    those states are not counted here. The route is paged, and every page is read. A
    review without a text ``state`` is an error.
    """
    path = f"/repos/{ref.owner}/{ref.repo}/pulls/{ref.number}/reviews"
    rows = as_rows(c.request("GET", path, paged=True), ref.slug)
    return sum(
        1 for row in rows if row_text(row, "state", ref.slug) not in _UNCOUNTED_REVIEW_STATES
    )


def list_comments(c: ForgejoClient, ref: IssueRef) -> list[ForgeComment]:
    """Read every comment of an issue, oldest first, and check the count against the issue.

    The issue-comments route takes no ``page``/``limit`` in Forgejo 17: its
    swagger (``templates/swagger/v1_json.tmpl`` in codeberg.org/forgejo/forgejo,
    branch v17.0, commit a6161221d8ee540e12e947f9ce8deca6acde2404; operation
    ``issueGetComments``) lists neither, and the forge returns every comment on
    each page, so a paged read would never end. The comments are therefore one
    unpaged read.

    The issue's ``comments`` count is the expected row count. For a PR that count
    also holds one row per published review, so the expected comment rows are the
    count less the PR's counted reviews (:func:`_counted_reviews`). A PR whose
    reviews outnumber its count is an error, not a clamp. A read whose row count
    differs from the expected count is incomplete and raises. A non-list reply is
    an error.
    """
    issue_path = _path(ref)
    issue = as_object(c.request("GET", issue_path), ref.slug)
    count = row_int(issue, "comments", ref.slug)
    expected, reviews = count, None
    if issue.get("pull_request") is not None:
        reviews = _counted_reviews(c, ref)
        expected = count - reviews
        if expected < 0:
            message = (
                f"the issue says {ref.slug} has {count} comments, fewer than the {reviews} "
                f"reviews of the PR it counts, so the expected comment rows would be negative"
            )
            raise ForgejoError(200, "GET", issue_path, message)
    path = _path(ref, "/comments")
    value = c.request("GET", path)
    if not isinstance(value, list):
        raise ForgejoError(200, "GET", path, "the comments read did not return a list")
    rows = as_rows(value, ref.slug)
    if len(rows) != expected:
        message = (
            f"the comments read of {ref.slug} returned {len(rows)} comments, but the issue "
            f"says it has {count}"
        )
        if reviews is not None:
            message += (
                f" ({reviews} reviews of the PR subtracted, so {expected} comments are expected)"
            )
        raise ForgejoError(200, "GET", path, message)
    return [
        ForgeComment(
            id=row_int(row, "id", ref.slug),
            body=_body(row, ref.slug),
            author=row_text(row_object(row, "user", ref.slug), "login", ref.slug),
            original_author=row.get("original_author") or None,
            created_at=row.get("created_at") or "",
        )
        for row in rows
    ]


def create_issue(c: ForgejoClient, repo: str, title: str, body: str, labels: list[str]) -> IssueRef:
    """Create an issue in ``<owner>/<repo>``, with *labels* by name; return its ref.

    The issue exists once it is created. When labelling then fails, the error
    keeps the labelling request's status, method and path, and its message names
    the created ref, so the caller can tell the issue was made.
    """
    owner, name = _split_repo(repo)
    row = as_object(
        c.request(
            "POST",
            f"/repos/{owner}/{name}/issues",
            json={"title": title, "body": body},
            ok=(201,),
        ),
        repo,
    )
    ref = IssueRef(owner, name, row_int(row, "number", repo))
    if labels:
        try:
            add_labels(c, ref, labels)
        except ForgejoError as exc:
            message = f"{exc.message} (issue {ref.slug} was created, but labelling it failed)"
            raise ForgejoError(exc.status, exc.method, exc.path, message) from exc
    return ref


def comment(c: ForgejoClient, ref: IssueRef, body: str) -> int:
    """Post a comment; return its id."""
    row = as_object(
        c.request("POST", _path(ref, "/comments"), json={"body": body}, ok=(201,)), ref.slug
    )
    return row_int(row, "id", ref.slug)


def edit_body(c: ForgejoClient, ref: IssueRef, body: str) -> None:
    """Replace an issue's body. A PATCH is not retried, as no other forge write is."""
    c.request("PATCH", _path(ref), json={"body": body}, ok=(200, 201))


def reopen(c: ForgejoClient, ref: IssueRef) -> None:
    """Reopen a closed issue."""
    c.request("PATCH", _path(ref), json={"state": "open"}, ok=(200, 201))


def ensure_label(
    c: ForgejoClient, repo: str, name: str, *, color: str = "#ededed", description: str = ""
) -> bool:
    """Create the label *name* in *repo* (``owner/repo``) unless it exists; True when created."""
    owner, repo_name = _split_repo(repo)
    rows = as_rows(c.request("GET", f"/repos/{owner}/{repo_name}/labels", paged=True), repo)
    if any(row_text(row, "name", repo) == name for row in rows):
        return False
    c.request(
        "POST",
        f"/repos/{owner}/{repo_name}/labels",
        json={"name": name, "color": color, "description": description},
        ok=(201,),
    )
    return True


def add_labels(c: ForgejoClient, ref: IssueRef, labels: list[str]) -> None:
    """Add labels, by name, to an issue; every name must be a label the repo has.

    Forgejo 17 does not refuse a name the repo lacks. Its ``AddIssueLabels`` route
    (routers/api/v1/repo/issue_label.go, codeberg.org/forgejo/forgejo branch v17.0)
    resolves the names with ``GetLabelIDsInRepoByNames`` (models/issues/label.go),
    which drops any name that matches nothing, adds the rest, and answers 200 with
    the issue's full label list. So the 200 body is read back here: a name the
    issue does not then carry is refused as a 422 :class:`ForgejoError` naming it.

    Known names in the same call are added; the unknown ones are not. A non-list
    reply is an error.
    """
    path = _path(ref, "/labels")
    value = c.request("POST", path, json={"labels": labels}, ok=(200,))
    if not isinstance(value, list):
        raise ForgejoError(200, "POST", path, "the label add did not return a list")
    carried = {row_text(row, "name", ref.slug) for row in as_rows(value, ref.slug)}
    missing = [name for name in labels if name not in carried]
    if missing:
        named = ", ".join(repr(name) for name in missing)
        message = (
            f"the repo has no label named {named}; Forgejo drops an unknown label name "
            f"with a 200, so it was not added to {ref.slug}"
        )
        raise ForgejoError(422, "POST", path, message)


def remove_label(c: ForgejoClient, ref: IssueRef, label: str) -> None:
    """Remove a label, by name, from an issue; the issue must carry it."""
    row = as_object(c.request("GET", _path(ref)), ref.slug)
    ids = [label_id for name, label_id in _labels_of(row, ref.slug) if name == label]
    if not ids:
        raise ForgejoError(
            404, "DELETE", _path(ref, f"/labels/{label}"), "the issue has no such label"
        )
    c.request("DELETE", _path(ref, f"/labels/{ids[0]}"), ok=(204,))


def dependencies(c: ForgejoClient, ref: IssueRef) -> list[IssueRef]:
    """The issues *ref* depends on: its blockers, or (for an epic) its member tasks."""
    rows = as_rows(c.request("GET", _path(ref, "/dependencies"), paged=True), ref.slug)
    return [_ref_of(row, ref.slug) for row in rows]


def blocks(c: ForgejoClient, ref: IssueRef) -> list[IssueRef]:
    """The issues that depend on *ref*."""
    rows = as_rows(c.request("GET", _path(ref, "/blocks"), paged=True), ref.slug)
    return [_ref_of(row, ref.slug) for row in rows]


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
    rows = as_rows(c.request("GET", _path(ref, "/dependencies"), paged=True), ref.slug)
    return [_ref_of(row, ref.slug) for row in rows if row_text(row, "state", ref.slug) == "open"]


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
