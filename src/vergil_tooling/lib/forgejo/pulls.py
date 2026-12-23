"""Pull requests on the local forge (epic vergil-project/.github#2172, spec 7.4).

Open a PR, list the open ones into a base branch, read one PR's state and wait
for the human to stop it being open. There is no merge call and no auto-merge
here: until the forge has a required check the human merges every PR by hand
(spec 3.3, 7.6).

A branch lookup (:func:`pulls_for_branch`) finds a PR by its head branch name,
so it cannot find a PR whose head branch is gone: once the branch is deleted the
forge reports the PR's head ref as ``refs/pull/<N>/head``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from vergil_tooling.lib.forgejo.client import (
    ForgejoError,
    as_object,
    as_rows,
    row_field,
    row_int,
    row_object,
    row_text,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from vergil_tooling.lib.forgejo.client import ForgejoClient


@dataclass(frozen=True)
class OpenPull:
    """An open pull request as the forge reports it."""

    number: int
    url: str
    head: str
    base: str


@dataclass(frozen=True)
class Pull:
    """One pull request as the forge reports it, with its state and head commit.

    *state* is the forge's ``open`` or ``closed``; a merged PR is ``closed`` with
    *merged* true and *merge_sha* its merge commit (``None`` until it has one).
    *same_repo* is true when the head is in the base repository, not a fork.
    *body* is the PR's description; the forge's null for an empty one is ``""``.
    """

    number: int
    url: str
    title: str
    head: str
    head_sha: str
    base: str
    state: str
    merged: bool
    merge_sha: str | None
    author: str
    created_at: str
    same_repo: bool
    body: str = ""

    @property
    def status(self) -> Literal["merged", "closed", "open"]:
        """``merged``, ``closed`` (without a merge) or ``open``."""
        if self.state == "open":
            return "open"
        if self.state == "closed":
            return "merged" if self.merged else "closed"
        msg = f"pull request {self.number} has an unknown state {self.state!r}"
        raise ForgejoError(200, "GET", f"pulls/{self.number}", msg)


class PullAwaitTimeout(Exception):  # noqa: N818 - the name says what happened
    """A PR still open when :func:`wait_for_merge` ran out of time; *pull* is its last state."""

    def __init__(self, pull: Pull) -> None:
        super().__init__(f"pull request {pull.number} is still open")
        self.pull = pull


def pull_url(c: ForgejoClient, repo: str, number: int) -> str:
    """The web URL of pull request *number* of *repo* (``owner/repo``) on the client's forge."""
    return f"{c.origin}/{repo}/pulls/{number}"


def create_pull(  # noqa: PLR0913
    c: ForgejoClient, repo: str, head: str, base: str, title: str, body: str
) -> int:
    """Open a PR of *head* into *base* on *repo* (``owner/repo``) and return its number.

    Auto-merge is never set: this makes the one create request and nothing else.
    """
    got = c.request(
        "POST",
        f"/repos/{repo}/pulls",
        json={"head": head, "base": base, "title": title, "body": body},
        ok=(201,),
    )
    return row_int(got, "number", repo)


def open_pulls(c: ForgejoClient, repo: str, *, base: str) -> list[OpenPull]:
    """Every open PR on *repo* (``owner/repo``) into *base*, across all pages.

    A row the forge reshapes, or lacks a field the tooling reads, is a
    :class:`~vergil_tooling.lib.forgejo.client.ForgejoError` naming *repo*.
    """
    rows = as_rows(c.request("GET", f"/repos/{repo}/pulls?state=open", paged=True), repo)
    found: list[OpenPull] = []
    for row in rows:
        pull_base = row_text(row_object(row, "base", repo), "ref", repo)
        if pull_base != base:
            continue
        number = row_int(row, "number", repo)
        found.append(
            OpenPull(
                number=number,
                url=str(row.get("html_url") or pull_url(c, repo, number)),
                head=row_text(row_object(row, "head", repo), "ref", repo),
                base=pull_base,
            )
        )
    return found


def get_pull(c: ForgejoClient, repo: str, number: int) -> Pull:
    """Pull request *number* of *repo* (``owner/repo``): its state, merge and head commit.

    An unknown number is the forge's 404 as a :class:`ForgejoError`.
    """
    return _pull(c.request("GET", f"/repos/{repo}/pulls/{number}"), repo)


def pulls_for_branch(
    c: ForgejoClient, repo: str, branch: str, *, state: Literal["open", "all"]
) -> list[Pull]:
    """Every PR on *repo* in *state* whose head ref is *branch*, across all pages.

    See the module docstring for the deleted-branch limit: such a PR is not found.
    """
    rows = as_rows(c.request("GET", f"/repos/{repo}/pulls?state={state}", paged=True), repo)
    pulls = [_pull(row, repo) for row in rows]
    return [pull for pull in pulls if pull.head == branch]


def wait_for_merge(  # noqa: PLR0913
    c: ForgejoClient,
    repo: str,
    number: int,
    *,
    timeout: float,
    interval: float,
    sleep: Callable[[float], object] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> Pull:
    """Poll PR *number* until it is no longer open, and return it.

    The first read is at once; then the PR is read again every *interval*
    seconds (never past the deadline, so the last read is at it). When it is
    still open at the deadline, :class:`PullAwaitTimeout` carries the last read.
    No read is retried: a :class:`ForgejoError` propagates.
    """
    deadline = monotonic() + timeout
    while True:
        pull = get_pull(c, repo, number)
        if pull.status != "open":
            return pull
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise PullAwaitTimeout(pull)
        sleep(min(interval, remaining))


def _pull(row: object, repo: str) -> Pull:
    """A forge PR row as a :class:`Pull`; a reshaped row is a :class:`ForgejoError`.

    The error names *repo*.
    """
    head = row_object(row, "head", repo)
    base = row_object(row, "base", repo)
    head_repo = row_field(head, "repo", repo, nullable=True)
    base_repo_name = row_text(row_object(base, "repo", repo), "full_name", repo)
    head_repo_name = (
        None if head_repo is None else row_text(as_object(head_repo, repo), "full_name", repo)
    )
    state = row_text(row, "state", repo)
    if state not in ("open", "closed"):
        message = f"the forge row for {repo} has an unknown state {state!r}"
        raise ForgejoError(200, "GET", repo, message)
    merge_sha = row_field(row, "merge_commit_sha", repo, nullable=True)
    if merge_sha is not None and not isinstance(merge_sha, str):
        raise ForgejoError(200, "GET", repo, f"the forge row for {repo} has a non-text merge sha")
    return Pull(
        number=row_int(row, "number", repo),
        url=row_text(row, "html_url", repo),
        title=row_text(row, "title", repo),
        head=row_text(head, "ref", repo),
        head_sha=row_text(head, "sha", repo),
        base=row_text(base, "ref", repo),
        state=state,
        merged=_bool(row, "merged", repo),
        merge_sha=merge_sha,
        author=row_text(row_object(row, "user", repo), "login", repo),
        created_at=row_text(row, "created_at", repo),
        same_repo=head_repo_name is not None and head_repo_name == base_repo_name,
        body=_body(row, repo),
    )


def _body(row: object, repo: str) -> str:
    """A PR's description: its text, or ``""`` for the forge's null (an empty body)."""
    value = row_field(row, "body", repo, nullable=True)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ForgejoError(200, "GET", repo, f"the forge row for {repo} has a non-text 'body'")
    return value


def _bool(row: object, key: str, repo: str) -> bool:
    """A required boolean field of a row; any other type is a :class:`ForgejoError`."""
    value = row_field(row, key, repo)
    if not isinstance(value, bool):
        raise ForgejoError(200, "GET", repo, f"the forge row for {repo} has a non-boolean {key!r}")
    return value
