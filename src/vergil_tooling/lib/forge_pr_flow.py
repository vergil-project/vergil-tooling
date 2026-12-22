"""The forge branch of the PR tools (epic vergil-project/.github#2172, spec 7.11).

A clone whose ``origin`` is on the local forge is a forge clone (:func:`on_forge`).
``vrg-pr-workflow`` and the other PR tools ask here for the repository a clone
is, and for a forge PR. The GitHub reads stay where they are: :func:`current_repo`
falls back to :func:`github.current_repo` on a GitHub clone.
"""

from __future__ import annotations

import re
import sys
import time
from typing import TYPE_CHECKING

from vergil_tooling.lib import (
    agent_gates,
    epics,
    finalize_watch,
    forge_access,
    git,
    github,
    linkage,
    trust,
)
from vergil_tooling.lib.forgejo import pulls
from vergil_tooling.lib.forgejo.client import (
    ForgeCredentialError,
    ForgejoClient,
    ForgejoError,
    forge_client,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from vergil_tooling.lib.trusted_authors import TrustedAuthors


class ForgeFlowError(Exception):
    """A forge PR step that cannot go on; the message names why."""


#: The errors a forge PR read raises: a failed request, no credential, or a PR that is not one.
FORGE_READ_ERRORS = (ForgejoError, ForgeCredentialError, ForgeFlowError)

#: How often a forge watch reads a PR that is still open (seconds).
FORGE_POLL_SECS = 15.0

_PULL_PATH = re.compile(r"([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)/pulls/([0-9]+)")
_NUMBER = re.compile(r"[0-9]+")


def on_forge() -> bool:
    """Whether this clone's ``origin`` is on the local forge (:func:`trust.on_forge`)."""
    return trust.on_forge()


def current_repo() -> str:
    """This clone's ``owner/repo``: from its forge ``origin`` on a forge clone.

    A forge origin that names no repository is :class:`ForgeFlowError`. On a
    GitHub clone this is :func:`github.current_repo`.
    """
    if not on_forge():
        return github.current_repo()
    repo = forge_access.origin_repo(git.remote_url("origin"))
    if repo is None:
        raise ForgeFlowError(
            "cannot tell which repo this clone is: its origin is not a forge repository"
        )
    return repo


def parse_pr_url(url: str) -> tuple[str, int] | None:
    """``(owner/repo, number)`` for a PR URL on the configured forge, else ``None``.

    The URL must be ``<configured forge origin><owner>/<repo>/pulls/<N>`` with
    nothing after the number. A GitHub URL, a URL on another host, a URL with
    trailing text and a machine with no forge configured are all ``None``.
    """
    origin = forge_access.configured_forge_origin()
    if origin is None or not url.startswith(origin):
        return None
    match = _PULL_PATH.fullmatch(url[len(origin) :])
    if match is None:
        return None
    owner, name, number = match.group(1), match.group(2), int(match.group(3))
    repo = forge_access.forge_repo(f"{origin}{owner}/{name}", origin)
    if repo is None:
        return None
    return repo, number


def _locate(pr: str) -> tuple[str, int]:
    """The ``(owner/repo, number)`` of PR *pr*: a forge PR URL, or a number in this clone's repo."""
    if _NUMBER.fullmatch(pr) is not None:
        return current_repo(), int(pr)
    parsed = parse_pr_url(pr)
    if parsed is None:
        raise ForgeFlowError(f"{pr!r} is neither a PR number nor a PR URL on this forge")
    return parsed


def read_pull(pr: str) -> tuple[str, pulls.Pull]:
    """The repo and state of PR *pr*: a forge PR URL, or a bare number in this clone's repo.

    Reads it with the machine's forge client. A PR that is neither is
    :class:`ForgeFlowError`; a forge read that fails propagates as
    :class:`~vergil_tooling.lib.forgejo.client.ForgejoError`.
    """
    repo, number = _locate(pr)
    return repo, pulls.get_pull(forge_client(), repo, number)


def author_judgement(pull: pulls.Pull, *, authors: TrustedAuthors) -> trust.Judgement:
    """The trust layer's judgement of *pull*'s author: its forge role, or why it has none.

    The one rule the forge PR steps share (submit's provenance check, finalize's
    close-refs and merged-branch reads, the worktree PR lookup): see :func:`trust.forge_role`.
    """
    return trust.forge_role(pull.author, authors=authors)


def watch(
    prs: Sequence[str],
    *,
    interval: float = FORGE_POLL_SECS,
    sleep: Callable[[float], object] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> list[finalize_watch.PRResult]:
    """Wait for each PR in *prs* to merge, close or run out of time, and say how each ended.

    The PRs are waited for in order against one deadline,
    :func:`finalize_watch.deadline_secs` seconds from the start, shared by all of them.
    Each PR is read at once, so a PR already merged is merged even past the deadline. A
    PR closed without a merge is ``failed: closed``; one still open at the deadline is
    ``timed out``. Nothing is merged here: the human merges on the forge. A PR given
    twice is watched once. A bad PR or a failed read raises
    :class:`finalize_watch.FinalizeWatchError`, naming it.
    """
    budget = finalize_watch.deadline_secs()
    start = monotonic()
    try:
        client = forge_client()
    except ForgeCredentialError as exc:
        raise finalize_watch.FinalizeWatchError(str(exc)) from exc
    results: list[finalize_watch.PRResult] = []
    seen: set[tuple[str, int]] = set()
    for pr in prs:
        try:
            repo, number = _locate(pr)
        except ForgeFlowError as exc:
            raise finalize_watch.FinalizeWatchError(str(exc)) from exc
        if (repo, number) in seen:
            continue
        seen.add((repo, number))
        url = pulls.pull_url(client, repo, number)
        print(f"waiting for the human to merge {url}", file=sys.stderr)
        remaining = budget - (monotonic() - start)
        try:
            pull = pulls.wait_for_merge(
                client,
                repo,
                number,
                timeout=remaining,
                interval=interval,
                sleep=sleep,
                monotonic=monotonic,
            )
        except pulls.PullAwaitTimeout as exc:
            results.append(_ended(url, exc.pull, "timed out", "still open at the deadline"))
        except ForgejoError as exc:
            raise finalize_watch.FinalizeWatchError(f"could not read {url}: {exc}") from exc
        else:
            if pull.status == "merged":
                results.append(_ended(url, pull, "merged", ""))
            else:
                results.append(_ended(url, pull, "failed: closed", "closed without a merge"))
    return results


def _ended(
    url: str, pull: pulls.Pull, outcome: finalize_watch.Outcome, detail: str
) -> finalize_watch.PRResult:
    """How the watched PR *pull*, at *url*, ended, as the watch reports it."""
    return finalize_watch.PRResult(
        pr=url,
        outcome=outcome,
        detail=detail,
        head=pull.merge_sha or pull.head_sha,
        title=pull.title,
        branch=pull.head,
        labels=(),
    )


def open_pull(repo: str, head: str, base: str, title: str, body: str, head_sha: str) -> str:  # noqa: PLR0913
    """Open the PR of *head* into *base* on *repo* and return its URL.

    One create request, never retried. When it fails, the open PR of *head* into
    *base* is adopted only if it is this submit's PR: its head commit is *head_sha*,
    its title is *title*, and its head is in *repo*, not a fork. Any other open PR,
    or none at all, is a :class:`ForgeFlowError` naming what failed.
    """
    c = forge_client()
    try:
        number = pulls.create_pull(c, repo, head, base, title, body)
    except ForgejoError as exc:
        return _adopt(c, repo, head, base, title, head_sha, exc)
    return pulls.pull_url(c, repo, number)


def _adopt(  # noqa: PLR0913
    c: ForgejoClient,
    repo: str,
    head: str,
    base: str,
    title: str,
    head_sha: str,
    cause: ForgejoError,
) -> str:
    """The URL of the open PR of *head* into *base* that a failed create left, when it is ours."""
    open_prs = [
        pull for pull in pulls.pulls_for_branch(c, repo, head, state="open") if pull.base == base
    ]
    what = f"could not open a PR of {head} into {base} on {repo}: {cause}"
    if not open_prs:
        raise ForgeFlowError(what) from cause
    if len(open_prs) == 1 and _is_this_submit(open_prs[0], head_sha, title):
        return open_prs[0].url
    named = "; ".join(
        f"PR #{pull.number} ({pull.url}) at {pull.head_sha[:12]}, titled {pull.title!r}"
        for pull in open_prs
    )
    raise ForgeFlowError(
        f"{what}; an open PR of that branch is not this submit's PR (it is at "
        f"{head_sha[:12]} titled {title!r}), so it is not adopted: {named}"
    ) from cause


def _is_this_submit(pull: pulls.Pull, head_sha: str, title: str) -> bool:
    """Whether *pull* is the PR a submit opens: at its head commit, titled as it, from this repo."""
    return pull.head_sha == head_sha and pull.title == title and pull.same_repo


# --- the forge push (epic vergil-project/.github#2172, vergil-tooling#5977) ----

_DEVELOP = "develop"
_DEVELOP_TRACKING = f"refs/remotes/origin/{_DEVELOP}"


def push_refusal(pull: pulls.Pull, branch: str, *, authors: TrustedAuthors) -> str | None:
    """Why the forge push path does not accept the PR *pull* of *branch*, ``None`` when it does.

    It accepts an open PR into ``develop`` from this repo (not a fork), whose head ref is
    *branch* and whose author holds a trusted forge role. A head ref that is not *branch*,
    such as Forgejo's ``refs/pull/<N>/head`` once the head branch is deleted, is refused by name.
    """
    if pull.status != "open":
        return f"it is {pull.status}, not open"
    if pull.base != _DEVELOP:
        return f"its base is {pull.base}, not {_DEVELOP}"
    if not pull.same_repo:
        return "it is from a fork, not this repo"
    if pull.head != branch:
        return f"its head branch is {pull.head}, not {branch}"
    judgement = author_judgement(pull, authors=authors)
    if judgement.role is None:
        return f"its author {pull.author!r} has no trusted forge role ({judgement.cause})"
    return None


def push_task_refs(pull: pulls.Pull, repo: str) -> list[epics.IssueRef]:
    """The task issues *pull*'s body links (``Ref`` or ``Closes`` lines), in body order.

    A bare ``#N`` is in *repo*. A ref that cannot be parsed raises :class:`ValueError`.
    """
    return [
        epics.parse_issue_ref(ref, default_repo=repo)
        for _keyword, ref in linkage.extract_tracking_refs(pull.body)
    ]


def gates_required(pull: pulls.Pull, *, pusher_is_agent: bool, authors: TrustedAuthors) -> bool:
    """Whether a push of a new head to *pull* is gated: an agent pushes it, or an agent wrote it."""
    return pusher_is_agent or author_judgement(pull, authors=authors).role is trust.Role.AGENTS


def fetch_develop_for_gates(clone: Path, head: str) -> str:
    """Fetch ``develop`` into *clone*, which must already hold *head*; the fetched develop's SHA.

    Only ``origin/develop`` moves: the PR branch's remote-tracking ref is the lease a push is
    made under, so it is never fetched here. A *head* missing from *clone* raises.
    """
    where = str(clone)
    git.read_output(
        "-C",
        where,
        "fetch",
        "--no-write-fetch-head",
        "origin",
        f"+refs/heads/{_DEVELOP}:{_DEVELOP_TRACKING}",
    )
    git.read_output("-C", where, "cat-file", "-e", f"{head}^{{commit}}")
    return git.read_output("-C", where, "rev-parse", "--verify", f"{_DEVELOP_TRACKING}^{{commit}}")


def gates_refusal(
    clone: Path, pull: pulls.Pull, repo: str, head: str, *, authors: TrustedAuthors
) -> str:
    """Why *head*, a commit of *clone* about to be pushed to *pull*, fails the agent gates.

    ``""`` when it passes. The gates judge ``origin/develop...head`` for the PR's task issues,
    each qualified ``owner/repo#N``. A fetch that fails, or a judgement that cannot be made, raises.
    """
    refs = [ref.slug for ref in push_task_refs(pull, repo)]
    base = fetch_develop_for_gates(clone, head)
    result = agent_gates.evaluate(clone, base=base, head=head, issue_refs=refs, authors=authors)
    return "" if result.ok else "; ".join(result.reasons)
