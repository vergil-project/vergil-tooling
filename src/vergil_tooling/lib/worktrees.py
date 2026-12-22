"""Discover and select canonical ``.worktrees/`` worktrees.

Single home for worktree-convention logic: enumeration of worktrees
under the canonical ``.worktrees/`` container, branch lookup, and
interactive selection. Worktrees elsewhere (developer-managed,
outside the convention) are deliberately ignored — auto-acting on
them would surprise the user. Issue #315.

The one exception is the read-only status view: ``discover_repo_worktrees``
lists the main checkout and every linked worktree wherever it lives, so
nothing with code on disk goes unseen (issue #3386). It never feeds the
finalize or sweep paths.
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from vergil_tooling.lib import (
    branch_names,
    forge_access,
    forge_pr_flow,
    git,
    github,
    trust,
    worktree_log,
)
from vergil_tooling.lib.forgejo import pulls as forge_pulls
from vergil_tooling.lib.pr_workflow.errors import WorkflowError
from vergil_tooling.lib.pr_workflow.local_transport import LocalFileTransport
from vergil_tooling.lib.process_errors import error_text, failure_message
from vergil_tooling.lib.release.context import ReleaseError
from vergil_tooling.lib.release.resume import _open_release_issues, _trusted_release_issues
from vergil_tooling.lib.release_lock import refs
from vergil_tooling.lib.release_lock.model import ReleaseLockError
from vergil_tooling.lib.repo_init import prompt_choice, prompt_multi_choice
from vergil_tooling.lib.trusted_authors import (
    TrustedAuthorsNotConfiguredError,
    load_trusted_authors,
)

if TYPE_CHECKING:
    from collections.abc import Iterable


@dataclass(frozen=True)
class Worktree:
    """A canonical worktree and the branch it has checked out."""

    path: Path
    branch: str


@dataclass(frozen=True)
class RawWorktree:
    """A worktree under the canonical container exactly as git reports it.

    Unlike ``Worktree``, this keeps **detached-HEAD** worktrees — ``branch`` is
    ``None`` when no branch is checked out, the normal state during a paused
    rebase. Discovery retains them so a status view can surface an in-flight
    worktree rather than dropping it and reporting "none" (issue #2634).
    """

    path: Path
    branch: str | None


class WorktreeState(StrEnum):
    """Lifecycle state of a canonical worktree, derived from PR + local signals."""

    OPEN_PR = "open-pr"
    REBASING = "rebasing"
    DETACHED = "detached"
    NO_PR = "no-pr"
    DRAFT = "draft"
    MERGED = "merged"
    CLOSED = "closed"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class WorktreeStatus:
    """A worktree's derived lifecycle state and the signals behind it."""

    worktree: Worktree
    state: WorktreeState
    pr_number: int | None
    ahead: int
    dirty: bool
    detail: str | None = None
    # True when the PR is merged/closed but the worktree is *not* removable —
    # a finished-but-stuck worktree (dirty tree, or a reused branch name that
    # withheld the merged verdict, issue #1719). These are neither live work
    # nor removable cruft: they need a human's attention. Set by
    # classify_worktree; defaulted so callers that build a WorktreeStatus by
    # hand are unaffected. See _summary in vrg_repo_status.
    needs_attention: bool = False
    # Local pr-workflow handoff signals (.vergil/pr-workflow.json). Defaulted so
    # classify_worktree and the finalize sweep, which do not gather them, are
    # unaffected; gather_worktree_status attaches them. See _probe_pr_workflow.
    workflow_status: str | None = None
    workflow_error: str | None = None
    pr_prepared: bool = False
    # Freshness signals (epoch seconds), attached by gather_worktree_status
    # only when called with with_freshness=True (vrg-repo-status). Left
    # None for the finalize sweep, which neither needs nor pays for them.
    last_commit_ts: float | None = None
    last_modified_ts: float | None = None
    # Why the worktree's open PR cannot merge as it stands, attached by
    # vrg-repo-status (vergil-tooling#4678): one of pr_await.Reason, with its
    # words in merge_detail. merge_error is set instead when the PR's merge
    # state could not be read. All None for a PR that can still merge, or
    # for a worktree with no open PR.
    merge_reason: str | None = None
    merge_detail: str | None = None
    merge_error: str | None = None

    @property
    def removable(self) -> bool:
        """True when the worktree is finished cruft safe to delete.

        Merged or closed PRs are removable — unless the tree is dirty,
        in which case there is uncommitted work to rescue first.
        """
        return self.state in (WorktreeState.MERGED, WorktreeState.CLOSED) and not self.dirty


def classify_worktree(
    worktree: Worktree,
    *,
    pr_number: int | None,
    pr_state: str | None,
    pr_lookup_failed: bool,
    ahead: int,
    dirty: bool,
    detail: str | None = None,
    merged_head_matches_tip: bool = True,
) -> WorktreeStatus:
    """Map already-gathered signals to a WorktreeStatus. Pure: no I/O.

    A failed PR lookup yields UNKNOWN with *detail* — never a silent
    downgrade to NO_PR, which would mislabel real work as stalled.

    ``merged_head_matches_tip`` guards against a reused branch name
    (issue #1719). A closed/merged PR is matched to a branch by *name*,
    but a name reused after that PR merged points at an entirely new tip
    whose commits were never merged. When the merged PR's head no longer
    equals the branch tip, the MERGED/CLOSED verdict is dropped and the
    branch is classified by its local commits (NO_PR / DRAFT) — never
    removable — so the straggler sweep cannot delete unmerged work.

    A merged/closed PR whose worktree is *not* removable — the tree is
    dirty, or the branch name was reused — is flagged ``needs_attention``.
    Such a worktree is finished-but-stuck: not live work, but not safe to
    delete either. The flag keeps ``_summary`` from miscounting it as
    ``active`` and hiding it behind a "0 cruft" message (issue #2347).
    """
    if pr_lookup_failed:
        state = WorktreeState.UNKNOWN
    elif pr_state == "OPEN":
        state = WorktreeState.OPEN_PR
    elif pr_state in ("MERGED", "CLOSED") and not merged_head_matches_tip:
        # Name-matched a merged/closed PR, but the branch tip has moved
        # past it — the name was reused. Treat the current tip as unmerged
        # work: stalled if it has commits, an empty draft otherwise.
        state = WorktreeState.NO_PR if ahead > 0 else WorktreeState.DRAFT
    elif pr_state == "MERGED":
        state = WorktreeState.MERGED
    elif pr_state == "CLOSED":
        state = WorktreeState.CLOSED
    elif ahead > 0:
        state = WorktreeState.NO_PR
    else:
        state = WorktreeState.DRAFT
    # Finished (PR merged/closed) but not removable → needs attention: either
    # the tree is dirty, or the merged verdict was withheld for a reused
    # branch name. Removable cruft (merged/closed + clean + matching tip) and
    # live work never qualify.
    needs_attention = pr_state in ("MERGED", "CLOSED") and (dirty or not merged_head_matches_tip)
    return WorktreeStatus(
        worktree=worktree,
        state=state,
        pr_number=pr_number,
        ahead=ahead,
        dirty=dirty,
        detail=detail,
        needs_attention=needs_attention,
    )


class BranchPRError(Exception):
    """A branch's PRs cannot be read as one answer: several are open on it."""


# A failed branch PR lookup: gh, the trust layer's read or its missing
# trusted-authors configuration, or an ambiguous answer. Each is reported as
# the lookup's failure, never a traceback.
_LOOKUP_ERRORS = (
    subprocess.CalledProcessError,
    trust.TrustReadError,
    TrustedAuthorsNotConfiguredError,
    BranchPRError,
)


def branch_prs(branch: str, *, state: Literal["open", "all"]) -> list[trust.PRRef]:
    """The same-repo PRs with a trusted author whose head is *branch*.

    Read through :func:`trust.prs_for_branch` in the current repo
    (GHSA-r4j2-cwcp-xg56): a fork PR on the same branch name, or a PR whose
    author holds no role, never matches. Each one skipped is reported on
    stderr, metadata only. A read failure raises :class:`trust.TrustReadError`.
    On a forge clone the repo is the forge slug of its origin, and a clone whose
    origin names no repo raises :class:`BranchPRError`.
    """
    repo = _forge_slug() if trust.on_forge() else github.current_repo()
    prs, skipped = trust.prs_for_branch(repo, branch, state=state)
    trust.report_skipped(skipped, stream=sys.stderr)
    return prs


def _forge_slug() -> str:
    """The forge ``owner/repo`` of this clone's ``origin``; none raises :class:`BranchPRError`."""
    slug = forge_access.origin_repo(git.remote_url("origin"))
    if slug is None:
        msg = "the origin of this clone names no forge repository: no PR lookup is possible"
        raise BranchPRError(msg)
    return slug


def _open_pr_of(branch: str, prs: Iterable[trust.PRRef]) -> trust.PRRef | None:
    """The one open PR among *prs*; several raise :class:`BranchPRError`, never the first."""
    opened = [pr for pr in prs if pr.state == "OPEN"]
    if len(opened) > 1:
        numbers = ", ".join(f"#{pr.number}" for pr in opened)
        msg = f"{len(opened)} open PRs on {branch} ({numbers}): name the PR to act on"
        raise BranchPRError(msg)
    return opened[0] if opened else None


def _latest_closed_pr_of(prs: Iterable[trust.PRRef]) -> trust.PRRef | None:
    """The most recent (highest-numbered) closed or merged PR among *prs*."""
    return max((pr for pr in prs if pr.state != "OPEN"), key=lambda pr: pr.number, default=None)


def open_pr_for_branch(branch: str) -> trust.PRRef | None:
    """The open same-repo trusted PR on *branch*, or ``None`` (see :func:`branch_prs`)."""
    return _open_pr_of(branch, branch_prs(branch, state="open"))


def closed_pr_for_branch(branch: str) -> trust.PRRef | None:
    """The most recent closed or merged same-repo trusted PR on *branch*, or ``None``.

    Merge evidence for the finalize branch sweep (issue #1445): a fork PR
    closed on the same branch name is no evidence (GHSA-r4j2-cwcp-xg56).
    The lookup is by branch name only, also on a forge: a forge PR whose head
    branch is deleted is not found here (see :func:`_resolve_pr_state`).
    """
    return _latest_closed_pr_of(branch_prs(branch, state="all"))


def recorded_pr_number(worktree: Path) -> int | None:
    """The PR number *worktree*'s ``.vergil/pr-workflow.json`` records as submitted, or ``None``.

    A worktree with no record, or one not yet submitted, has none. A record
    that cannot be read, or whose ``pr_number`` is not a number, raises
    :class:`BranchPRError` naming the worktree: it is never taken for "no PR".
    """
    try:
        state = LocalFileTransport(worktree).read()
    except (WorkflowError, OSError) as exc:
        msg = f"could not read the PR record of {worktree}: {exc}"
        raise BranchPRError(msg) from exc
    if state is None or state.submitted is None:
        return None
    number = state.submitted.get("pr_number")
    if number is None:
        return None
    if not isinstance(number, int) or isinstance(number, bool):
        msg = f"the PR record of {worktree} names no PR number: {number!r}"
        raise BranchPRError(msg)
    return number


def worktree_of_pr_number(number: int, repo_root: Path) -> Worktree | None:
    """The one canonical worktree whose PR record says it submitted PR *number*, or ``None``.

    The forge's branch name for a PR whose head branch is deleted is no longer
    the branch (``refs/pull/<N>/head``), so the number, recorded by submit, is
    what names the branch. Several worktrees recording *number* raise
    :class:`BranchPRError`.
    """
    found = [wt for wt in list_worktrees(repo_root) if recorded_pr_number(wt.path) == number]
    if len(found) > 1:
        paths = ", ".join(str(wt.path) for wt in found)
        msg = f"more than one worktree records PR #{number}: {paths}"
        raise BranchPRError(msg)
    return found[0] if found else None


def _resolve_pr_state(
    branch: str, worktree: Path | None = None
) -> tuple[int | None, str | None, str | None]:
    """Resolve ``(pr_number, pr_state, pr_head_sha)`` for *branch*.

    An open PR wins; otherwise the most recent closed/merged PR, with its
    ``MERGED`` or ``CLOSED`` state; otherwise ``(None, None, None)`` for a
    branch with no PR. Only same-repo PRs with a trusted author count
    (:func:`branch_prs`), and several open PRs raise :class:`BranchPRError`.

    On a forge, a branch whose head is deleted has no PR by name (the forge
    reports ``refs/pull/<N>/head``), so when *worktree* is given and the
    name finds no PR, the PR its record names is read instead
    (:func:`_forge_pr_state_by_number`).

    ``pr_head_sha`` is the closed/merged PR's head commit, used to confirm
    the PR actually corresponds to the branch's current tip rather than a
    same-named PR that merged before the name was reused (issue #1719). It
    is ``None`` for an open PR, where the name match is authoritative.
    """
    prs = branch_prs(branch, state="all")
    open_pr = _open_pr_of(branch, prs)
    if open_pr is not None:
        return open_pr.number, "OPEN", None
    closed = _latest_closed_pr_of(prs)
    if closed is not None:
        return closed.number, closed.state, closed.head_oid
    if worktree is not None and trust.on_forge():
        return _forge_pr_state_by_number(worktree)
    return None, None, None


def _forge_pr_state_by_number(worktree: Path) -> tuple[int | None, str | None, str | None]:
    """The state of the forge PR *worktree*'s record names, read by its number.

    Only a same-repo PR with a trusted author counts, as the branch lookup
    counts them: any other is reported and not counted. A failed read raises
    :class:`BranchPRError` naming the PR.
    """
    number = recorded_pr_number(worktree)
    if number is None:
        return None, None, None
    try:
        pull = forge_pulls.get_pull(forge_pr_flow.forge_client(), _forge_slug(), number)
        judgement = forge_pr_flow.author_judgement(pull, authors=load_trusted_authors())
        status = pull.status
    except forge_pr_flow.FORGE_READ_ERRORS as exc:
        msg = f"could not read PR #{number} recorded by {worktree}: {exc}"
        raise BranchPRError(msg) from exc
    if not pull.same_repo or judgement.role is None:
        print(
            f"  PR #{number} recorded by {worktree} is not a same-repo PR with a trusted "
            "author; it is not counted",
            file=sys.stderr,
        )
        return None, None, None
    if status == "open":
        return number, "OPEN", None
    return number, status.upper(), pull.head_sha


def _lookup_failure(exc: Exception) -> str:
    """Why a branch's PR lookup failed: gh's stderr, or the trust layer's message."""
    if isinstance(exc, subprocess.CalledProcessError):
        checked: str = (exc.stderr or failure_message(exc)).strip()
        return checked
    return str(exc)


def _newest_mtime(path: Path) -> float | None:
    """Return the newest mtime across *path*'s tracked + untracked files.

    The file set is ``git ls-files`` (tracked) ∪ ``ls-files --others
    --exclude-standard`` (untracked, not gitignored), so ``.gitignore`` is
    honored and ``.venv`` / ``node_modules`` / build artifacts are skipped.
    A file listed but gone by the time it is stat'd (a benign race) is
    skipped, not an error. Returns ``None`` when no eligible files exist.
    """
    tracked = git.read_output("-C", str(path), "ls-files")
    untracked = git.read_output("-C", str(path), "ls-files", "--others", "--exclude-standard")
    names = [n for n in (*tracked.splitlines(), *untracked.splitlines()) if n]
    newest: float | None = None
    for name in names:
        try:
            mtime = (path / name).stat().st_mtime
        except FileNotFoundError:
            continue
        if newest is None or mtime > newest:
            newest = mtime
    return newest


def _probe_pr_workflow(worktree: Worktree) -> tuple[str | None, str | None, bool]:
    """Read the worktree's local ``.vergil/pr-workflow.json`` prep signals.

    Returns ``(workflow_status, workflow_error, pr_prepared)``:

    - **Absent file** (the normal pre-report-ready case) →
      ``(None, None, False)``.
    - **Loaded** → ``(state.status, None, prepared)`` where ``prepared`` is
      ``True`` only when PR metadata is present *and* the worktree is not yet
      marked submitted — exactly the ``vrg-submit-pr`` ready gate (which skips
      already-submitted worktrees).
    - **Unreadable/malformed** → ``(None, <reason>, False)``. The error is
      captured and surfaced by the caller, never swallowed; a real read error
      is not collapsed into the "no file" case.
    """
    try:
        state = LocalFileTransport(worktree.path).read()
    except (WorkflowError, OSError) as exc:
        return None, str(exc), False
    if state is None:
        return None, None, False
    prepared = state.pr_metadata is not None and state.submitted is None
    return state.status, None, prepared


def _describe_dirt(porcelain: str, *, limit: int = 5) -> str:
    """Render ``git status --porcelain`` output as a human-readable summary.

    Shows the count of uncommitted paths and up to *limit* of them (stripped
    of the two-char porcelain status prefix) so the human can see at a glance
    that the dirt is, e.g., just build output. Overflow is reported as a
    ``(+N more)`` tail rather than a wall of paths.
    """
    paths = [line[3:].strip() for line in porcelain.splitlines() if line.strip()]
    count = len(paths)
    shown = paths[:limit]
    preview = ", ".join(shown)
    if count > limit:
        preview += f" (+{count - limit} more)"
    return f"{count} uncommitted path(s): {preview}"


def gather_worktree_status(
    worktree: Worktree, *, target: str, with_freshness: bool = False
) -> WorktreeStatus:
    """Gather local + remote signals for *worktree* and classify it.

    The single source of truth shared by ``vrg-repo-status`` and the
    ``vrg-finalize-pr`` straggler sweep. A failed ``gh`` PR lookup is
    surfaced as ``UNKNOWN`` with the captured reason — never a silent
    failure that would misclassify the worktree.

    For a closed/merged PR, the PR's head SHA is compared against the
    branch's current tip. When they differ — the branch name was reused
    after a same-named PR merged (issue #1719) — the merged verdict is
    withheld so the branch is never classified removable; the mismatch is
    recorded in ``detail`` rather than swallowed.

    Freshness timestamps (last_commit_ts / last_modified_ts) are gathered
    only when ``with_freshness`` is set — the display-only concern of
    ``vrg-repo-status``; the finalize sweep leaves them unset.
    """
    ahead = git.commits_ahead(target, worktree.branch)
    porcelain = git.read_output("-C", str(worktree.path), "status", "--porcelain")
    dirty = bool(porcelain)
    workflow_status, workflow_error, pr_prepared = _probe_pr_workflow(worktree)
    # Freshness is opt-in: only vrg-repo-status needs it. The finalize
    # straggler sweep also drives this function and must not pay for (or be
    # broken by) the extra git log + filesystem walk. At AHEAD 0 the branch has
    # no commits of its own: HEAD is the base commit, whose age says nothing
    # about the branch, so LAST COMMIT is left unset (shown '-', #3828).
    last_commit_ts = (
        git.committer_timestamp(worktree.path) if with_freshness and ahead > 0 else None
    )
    last_modified_ts = _newest_mtime(worktree.path) if with_freshness else None

    def _with_workflow(status: WorktreeStatus) -> WorktreeStatus:
        return replace(
            status,
            workflow_status=workflow_status,
            workflow_error=workflow_error,
            pr_prepared=pr_prepared,
            last_commit_ts=last_commit_ts,
            last_modified_ts=last_modified_ts,
        )

    detail: str | None = None
    try:
        pr_number, pr_state, pr_head_sha = _resolve_pr_state(worktree.branch, worktree.path)
    except _LOOKUP_ERRORS as exc:
        detail = _lookup_failure(exc)
        return _with_workflow(
            classify_worktree(
                worktree,
                pr_number=None,
                pr_state=None,
                pr_lookup_failed=True,
                ahead=ahead,
                dirty=dirty,
                detail=detail,
            )
        )

    merged_head_matches_tip = True
    if pr_state in ("MERGED", "CLOSED"):
        tip = git.branch_commit(worktree.branch)
        # A missing head SHA is treated as a mismatch: without positive
        # proof the PR covers this tip, withholding removal is the safe
        # default (never delete unproven-merged work — issue #1719).
        merged_head_matches_tip = pr_head_sha is not None and pr_head_sha == tip
        if not merged_head_matches_tip:
            shown = (pr_head_sha or "unknown")[:8]
            detail = (
                f"closed PR #{pr_number} head {shown} does not match branch "
                f"tip {tip[:8]} — branch name reused after that PR merged "
                f"(issue #1719); current commits are unmerged"
            )
        elif dirty:
            # Merged/closed and the tip matches, but the tree is dirty, so the
            # worktree is stuck: not removable cruft, not live work. Surface an
            # actionable note showing *what* the dirt is (often just build
            # output) so the human can clear it and run vrg-finalize-pr (#2347).
            verb = "merged" if pr_state == "MERGED" else "closed"
            detail = (
                f"{verb} PR #{pr_number} but worktree is dirty — "
                f"{_describe_dirt(porcelain)}. "
                f"Commit, stash, or discard the changes, then run vrg-finalize-pr."
            )

    return _with_workflow(
        classify_worktree(
            worktree,
            pr_number=pr_number,
            pr_state=pr_state,
            pr_lookup_failed=False,
            ahead=ahead,
            dirty=dirty,
            detail=detail,
            merged_head_matches_tip=merged_head_matches_tip,
        )
    )


def discover_worktrees(repo_root: Path) -> list[RawWorktree]:
    """Return every worktree under ``repo_root/.worktrees/``, detached included.

    Parses ``git worktree list --porcelain`` and keeps one ``RawWorktree`` per
    worktree inside the canonical container. ``branch`` is the checked-out
    branch, or ``None`` when HEAD is detached (a worktree paused mid-rebase).
    Worktrees outside the canonical container are ignored, as with
    ``list_worktrees``.

    This is the full-fidelity discovery a status view needs: a detached-HEAD
    worktree still physically exists and must never be silently dropped
    (issue #2634). ``list_worktrees`` layers the branch-only filter on top for
    the callers (finalize/submit sweeps) that must not act on a mid-operation
    worktree.
    """
    return [raw for raw in _list_all_worktrees() if is_canonical_worktree(raw.path, repo_root)]


def _list_all_worktrees() -> list[RawWorktree]:
    """Parse ``git worktree list --porcelain`` into one record per worktree.

    Every worktree git knows about, in git's order (the main checkout first),
    with resolved paths. ``branch`` is ``None`` for a detached HEAD.
    """
    output = git.read_output("worktree", "list", "--porcelain")

    records: list[RawWorktree] = []
    current_path: Path | None = None
    current_branch: str | None = None

    def flush() -> None:
        nonlocal current_path, current_branch
        if current_path is not None:
            records.append(RawWorktree(path=current_path.resolve(), branch=current_branch))
        current_path = None
        current_branch = None

    # Porcelain output is one blank-line-separated block per worktree, each
    # opening with a `worktree <path>` line; `branch` is present only when a
    # branch is checked out (absent for detached HEAD). Flush the previous
    # block when a new `worktree` line opens the next, and once more at the end.
    for line in output.splitlines():
        if line.startswith("worktree "):
            flush()
            current_path = Path(line.removeprefix("worktree ").strip())
        elif line.startswith("branch ") and current_path is not None:
            ref = line.removeprefix("branch ").strip()
            current_branch = ref.removeprefix("refs/heads/")
    flush()
    return records


def is_canonical_worktree(path: Path, repo_root: Path) -> bool:
    """Return True when *path* lies inside ``repo_root/.worktrees/``."""
    try:
        path.resolve().relative_to((repo_root / ".worktrees").resolve())
    except ValueError:
        return False
    return True


@dataclass(frozen=True)
class RepoWorktrees:
    """Every worktree in the repo: the main checkout and all linked worktrees.

    ``linked`` includes worktrees outside ``.worktrees/`` and detached ones.
    Only the read-only status view uses this; finalize and sweep keep using
    ``discover_worktrees`` / ``list_worktrees`` (issue #3386).
    """

    main: RawWorktree
    linked: tuple[RawWorktree, ...]


def discover_repo_worktrees() -> RepoWorktrees:
    """Return the main checkout and every linked worktree git knows about.

    Git always lists the main worktree first.
    """
    main, *linked = _list_all_worktrees()
    return RepoWorktrees(main=main, linked=tuple(linked))


class WorktreeKind(StrEnum):
    """The status-view section a linked worktree belongs to (issue #3386)."""

    DEVELOPMENT = "development"
    MACHINERY = "machinery"
    OTHER = "other"


# Branch prefixes the release and dependency-update tooling creates:
# release/<version>, release/post-<version> and deps/update-<version>.
_MACHINERY_PREFIXES = ("release/", "deps/update-")


def worktree_kind(branch: str | None, *, canonical: bool) -> WorktreeKind:
    """Classify a linked worktree by its branch and location.

    An issue branch under ``.worktrees/`` — any ``<type>/<N>-<slug>`` whose
    type is in ``branch_names.ISSUE_BRANCH_TYPES`` (``feature``, ``bugfix``,
    ``hotfix``, ``chore``) — is development work; the release and
    dependency-update branches are machinery; everything else — any other
    branch, an issue prefix without an issue number, a detached HEAD, or any
    worktree outside ``.worktrees/`` — is other.
    """
    if not canonical or branch is None:
        return WorktreeKind.OTHER
    if branch_names.is_valid_issue_branch(branch):
        return WorktreeKind.DEVELOPMENT
    if branch.startswith(_MACHINERY_PREFIXES):
        return WorktreeKind.MACHINERY
    return WorktreeKind.OTHER


def worktree_still_present(
    raw: RawWorktree, repo_root: Path, *, any_location: bool = False
) -> bool:
    """Return True if *raw* still exists exactly as discovered.

    ``discover_worktrees`` is a snapshot; a concurrent operation (e.g. a
    parallel ``vrg-finalize-pr``) can remove a worktree and delete its branch
    before a status scan reaches it (issue #3187). A caller whose per-worktree
    git call failed uses this to tell that race apart from a genuine failure:
    the worktree is still present only if it is re-discovered at the same path
    with the same branch and, when it has one, that branch ref still exists.

    ``any_location`` re-discovers across the whole repo rather than only under
    ``.worktrees/``, for a caller that listed every worktree (issue #3386).
    """
    rediscovered = _list_all_worktrees() if any_location else discover_worktrees(repo_root)
    if raw not in rediscovered:
        return False
    return raw.branch is None or git.ref_exists(f"refs/heads/{raw.branch}")


def list_worktrees(repo_root: Path) -> list[Worktree]:
    """Return worktrees under ``repo_root/.worktrees/`` with their branches.

    Detached worktrees (no ``branch`` line in the porcelain output) and
    worktrees outside the canonical container are excluded — a mid-operation
    worktree is deliberately not a finalize/submit candidate. Use
    ``discover_worktrees`` when detached worktrees must be surfaced too.
    """
    return [
        Worktree(path=raw.path, branch=raw.branch)
        for raw in discover_worktrees(repo_root)
        if raw.branch is not None
    ]


def _branch_from_worktree_name(name: str) -> str | None:
    """Map a canonical worktree directory name to its feature branch.

    ``issue-<N>-<slug>`` -> ``feature/<N>-<slug>``. Returns ``None`` for a name
    that does not follow the convention, so a caller can fall back rather than
    inventing a branch. Used to recover the intended branch of a detached
    worktree from its directory name (issue #2634).
    """
    remainder = name.removeprefix("issue-")
    if remainder == name or not remainder:
        return None
    return f"feature/{remainder}"


def _rebase_head_name(git_dir: Path) -> str | None:
    """Return the branch a paused rebase is rebuilding, or ``None``.

    Git records the original branch as ``refs/heads/<branch>`` in the
    ``head-name`` file of the in-progress rebase state directory —
    ``rebase-merge/`` (merge backend, the modern default) or ``rebase-apply/``
    (apply backend). Returns the short branch name, or ``None`` when no rebase
    is in progress or the file is absent/empty.
    """
    for backend in ("rebase-merge", "rebase-apply"):
        try:
            ref = (git_dir / backend / "head-name").read_text().strip()
        except OSError:
            continue
        if ref:
            return ref.removeprefix("refs/heads/")
    return None


def _rebase_in_progress(git_dir: Path) -> bool:
    """Return True when *git_dir* holds an in-progress rebase's state directory."""
    return (git_dir / "rebase-merge").is_dir() or (git_dir / "rebase-apply").is_dir()


def gather_detached_status(
    raw: RawWorktree, *, target: str, with_freshness: bool = False
) -> WorktreeStatus:
    """Classify a detached-HEAD worktree — the state a paused rebase leaves.

    A detached worktree has no checked-out branch, so it never resolves to a
    lifecycle state via ``gather_worktree_status``; without this it would be
    dropped from discovery entirely and the worktree would look like it
    vanished (issue #2634). The intended branch is recovered from the paused
    rebase's ``head-name`` metadata, falling back to the ``issue-<N>-<slug>``
    directory name, and the state is ``REBASING`` when a rebase is in progress
    or ``DETACHED`` otherwise: the local state, never a PR lifecycle.

    The recovered branch's **open** PR is still looked up, so a submitted PR
    whose branch is mid-rebase (pr-repair rebasing it onto a moved base) keeps
    its PR number (vergil-tooling#4678); the lookup used to be skipped, which
    showed such a PR as ``-``. A failed lookup is added to ``detail``, never
    read as "no PR".

    Freshness timestamps mirror ``gather_worktree_status`` — gathered only when
    ``with_freshness`` is set (``vrg-repo-status``).
    """
    git_dir = git.worktree_git_dir(raw.path)
    rebasing = _rebase_in_progress(git_dir)
    branch = _rebase_head_name(git_dir) or _branch_from_worktree_name(raw.path.name)
    worktree = Worktree(path=raw.path, branch=branch or "(detached)")

    porcelain = git.read_output("-C", str(raw.path), "status", "--porcelain")
    dirty = bool(porcelain)
    # The branch ref still points at its pre-rebase tip during a rebase, so
    # commits-ahead is meaningful — but only when the resolved branch actually
    # exists; a name recovered solely from the directory may not.
    if branch and git.ref_exists(branch):
        ahead = git.commits_ahead(target, branch)
        measured = True
    else:
        ahead = 0
        measured = False
    workflow_status, workflow_error, pr_prepared = _probe_pr_workflow(worktree)
    # As in gather_worktree_status: at a measured AHEAD 0, LAST COMMIT is left
    # unset (#3828). An unmeasured 0 (no branch ref) says nothing about HEAD's
    # own commits, so HEAD's age is still shown there.
    show_last_commit = with_freshness and (ahead > 0 or not measured)
    last_commit_ts = git.committer_timestamp(raw.path) if show_last_commit else None
    last_modified_ts = _newest_mtime(raw.path) if with_freshness else None

    if rebasing:
        detail = (
            "rebase in progress (detached HEAD) — resolve conflicts and run "
            "'vrg-git rebase --continue', or 'vrg-git rebase --abort' to undo"
        )
    else:
        detail = "detached HEAD — no branch checked out; check out a branch to resume work"

    pr_number: int | None = None
    if branch:
        try:
            open_pr = open_pr_for_branch(branch)
        except _LOOKUP_ERRORS as exc:
            detail += f"; open-PR lookup for {branch} failed: {_lookup_failure(exc)}"
        else:
            pr_number = open_pr.number if open_pr is not None else None

    return WorktreeStatus(
        worktree=worktree,
        state=WorktreeState.REBASING if rebasing else WorktreeState.DETACHED,
        pr_number=pr_number,
        ahead=ahead,
        dirty=dirty,
        detail=detail,
        workflow_status=workflow_status,
        workflow_error=workflow_error,
        pr_prepared=pr_prepared,
        last_commit_ts=last_commit_ts,
        last_modified_ts=last_modified_ts,
    )


@dataclass(frozen=True)
class MainCheckoutStatus:
    """The main checkout's state, for the status view's first section.

    ``branch`` is the checked-out branch; during a paused rebase it is the
    branch being rebuilt, and ``None`` for any other detached HEAD.
    """

    path: Path
    branch: str | None
    integration: str
    dirty: bool
    rebasing: bool
    notes: tuple[str, ...]
    last_commit_ts: float | None

    @property
    def problems(self) -> tuple[str, ...]:
        """Why the main checkout needs attention; empty when it is fine."""
        found: list[str] = []
        if self.branch != self.integration:
            found.append(f"not on {self.integration}")
        if self.dirty:
            found.append("dirty")
        if self.rebasing:
            found.append("mid-rebase")
        return tuple(found)


def gather_main_checkout_status(raw: RawWorktree, *, integration: str) -> MainCheckoutStatus:
    """Gather the main checkout's branch, dirty and mid-rebase signals.

    The main checkout should sit clean on *integration* (issue #3386). The
    notes say what the dirt is and how to finish a paused rebase.
    """
    git_dir = git.worktree_git_dir(raw.path)
    rebasing = _rebase_in_progress(git_dir)
    branch = raw.branch or _rebase_head_name(git_dir)
    porcelain = git.read_output("-C", str(raw.path), "status", "--porcelain")
    notes: list[str] = []
    if porcelain:
        notes.append(_describe_dirt(porcelain))
    if rebasing:
        notes.append(
            "rebase in progress — resolve conflicts and run 'vrg-git rebase --continue', "
            "or 'vrg-git rebase --abort' to undo"
        )
    return MainCheckoutStatus(
        path=raw.path,
        branch=branch,
        integration=integration,
        dirty=bool(porcelain),
        rebasing=rebasing,
        notes=tuple(notes),
        last_commit_ts=git.committer_timestamp(raw.path),
    )


def gone_branches(branches: Iterable[str]) -> set[str]:
    """Return the *branches* whose upstream was deleted on its remote.

    A branch counts as gone when it tracks a remote branch that the remote no
    longer has. A branch with no upstream (never pushed) is not gone. Each
    remote is queried once with ``ls-remote``; a failed query raises
    ``CalledProcessError`` for the caller to report.
    """
    upstreams = git.branch_upstreams()
    tracked = {b: upstreams[b] for b in branches if b in upstreams}
    remotes = {remote for remote, _ in tracked.values()}
    heads = {remote: git.remote_branches(remote) for remote in remotes}
    return {b for b, (remote, ref) in tracked.items() if ref not in heads[remote]}


def worktree_for_branch(branch: str, repo_root: Path) -> Path | None:
    """Return the canonical worktree path that has *branch* checked out, or None."""
    for wt in list_worktrees(repo_root):
        if wt.branch == branch:
            return wt.path
    return None


# The branch prefix of every release worktree: release/<version> and
# release/post-<version>.
RELEASE_BRANCH_PREFIX = "release/"


@dataclass(frozen=True)
class ReleaseProtection:
    """Whether cleanup must keep every ``release/*`` worktree, and why.

    Spec §5.8 of epic vergil-project/.github#1664 (the fix for issue #5187,
    then the lock's key from Task 27). ``active`` while the release lock is
    held, while it cannot be read (an unreadable lock is held, never absent),
    or while an open release tracking issue with a trusted body exists. The
    tracking-issue key keeps a broken release's worktree protected after a
    ``break`` has deleted its lock, until its tracking issue closes.

    ``worktree`` is the path the lock names (``""`` when no lock is held, the
    lock names none yet, or it cannot be read): cleanup keeps that worktree,
    whatever its branch. An unreadable lock names no path, but the worktree
    a release runs in is a ``release/*`` worktree, which ``active`` keeps.
    """

    active: bool
    reason: str
    worktree: str = ""

    def names(self, path: Path, root: Path) -> bool:
        """Whether *path* is the worktree the lock names; a relative name is under *root*."""
        if not self.worktree:
            return False
        named = Path(self.worktree)
        if not named.is_absolute():
            named = root / named
        return named.resolve() == path.resolve()


class ProtectionReadError(Exception):
    """The release lock or the open release tracking issues could not be read.

    Cleanup treats it as protected: a release worktree is never removed on a
    read that did not complete.
    """


# Every way the tracking-issue read can fail: a gh failure (GitHubAPIError and
# MissingGitHubTokenError are CalledProcessErrors), a refused or malformed
# listing or an untrusted-author read (ReleaseError), JSON that does not parse
# (ValueError), no App installation or token (AppAuthError,
# NoInstallationError, RuntimeError) and gh not runnable (OSError).
PROTECTION_READ_ERRORS = (
    subprocess.CalledProcessError,
    ValueError,
    OSError,
    RuntimeError,
    github.AppAuthError,
    github.NoInstallationError,
)


def lock_protection(repo: str) -> ReleaseProtection:
    """The protection the release lock of *repo* alone gives.

    Active while the lock is held, readable or not, and naming the worktree a
    readable lock records. The lock is read with no trusted-author check
    (spec §5.10). When whether the lock is held cannot be told, it raises
    :class:`ProtectionReadError`.
    """
    try:
        state = refs.read_lock(repo)
    except (ReleaseLockError, ValueError) as exc:
        msg = f"could not read the release lock of {repo}: {error_text(exc)}"
        raise ProtectionReadError(msg) from exc
    if not state.held:
        return ReleaseProtection(active=False, reason="no release lock is held")
    if state.record is None:
        return ReleaseProtection(
            active=True, reason=f"the release lock cannot be read ({state.error})"
        )
    rec = state.record
    return ReleaseProtection(
        active=True,
        reason=f"release lock held: release {rec.version} ({rec.health}, stage {rec.stage})",
        worktree=rec.worktree,
    )


def release_protection(repo: str, *, lock: ReleaseProtection | None = None) -> ReleaseProtection:
    """Whether a release is running in *repo*: the lock is held, or a tracking issue is open.

    *lock* is :func:`lock_protection`'s result when the caller already has
    it; otherwise the lock is read here. A held lock, readable or not, is
    enough, and the tracking issues are then not read. Otherwise only a
    ``release: X.Y.Z`` issue with a trusted body counts, by the rule a fresh
    ``vrg-release`` start uses (``resume._trusted_release_issues``). A
    read that cannot complete raises :class:`ProtectionReadError`.
    """
    if lock is None:
        lock = lock_protection(repo)
    if lock.active:
        return lock
    try:
        issues = _trusted_release_issues(_open_release_issues(repo, phase="cleanup"), repo)
    except ReleaseError as exc:
        detail = f" ({exc.detail})" if exc.detail else ""
        msg = f"could not read the open release tracking issues of {repo}: {exc}{detail}"
        raise ProtectionReadError(msg) from exc
    except PROTECTION_READ_ERRORS as exc:
        msg = f"could not read the open release tracking issues of {repo}: {error_text(exc)}"
        raise ProtectionReadError(msg) from exc
    if not issues:
        return ReleaseProtection(
            active=False, reason="no release lock is held and no release tracking issue is open"
        )
    names = ", ".join(f"release {ver} (#{number})" for ver, number, _ in issues)
    return ReleaseProtection(active=True, reason=f"open tracking issue: {names}")


def log_removal(path: Path, branch: str, reason: str) -> None:
    """Record one worktree removal: on stderr and in the running command's run log.

    Every removal is logged, naming the worktree, its branch and why it was
    judged removable (spec §5.8 of epic vergil-project/.github#1664). The
    line is :func:`worktree_log.log_removal`'s, the one
    ``managed_worktree.remove_worktree`` writes too.
    """
    worktree_log.log_removal(path, branch, reason)


def require_tty(context: str) -> None:
    """Fail fast when an interactive prompt cannot reach the human.

    These tools are human touch points by design: a human is assumed to
    be present, and EOF-as-default would be a silent failure. Scripted
    use is served by explicit arguments, not by piping into prompts.

    Both stdin and stdout must be terminals: a non-TTY stdin means the
    answer cannot be typed; a non-TTY stdout means the prompt text is
    written into a pipe the human never sees — the prompt blocks
    invisibly instead of failing fast (issue #1448).
    """
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        msg = (
            f"{context} requires an interactive terminal.\n"
            "  Pass the target explicitly to run non-interactively."
        )
        raise SystemExit(msg)


def select_worktree(
    candidates: list[Worktree],
    *,
    purpose: str,
    labels: list[str],
) -> Worktree:
    """Choose among candidate worktrees; prompt only when there are several.

    ``labels`` must parallel ``candidates`` one-to-one and is what the
    menu displays.
    """
    if not candidates:
        msg = "select_worktree requires at least one candidate"
        raise ValueError(msg)
    if len(candidates) == 1:
        return candidates[0]
    require_tty(purpose)
    chosen = prompt_choice(purpose, labels)
    return candidates[labels.index(chosen)]


def select_worktrees(
    candidates: list[Worktree],
    *,
    purpose: str,
    labels: list[str],
) -> list[Worktree]:
    """Choose one or more candidate worktrees via a checkbox-style menu.

    A single candidate is returned without prompting. With several, a TTY is
    required and a multi-select menu (numbers or 'all') is shown. ``labels``
    parallels ``candidates`` one-to-one.
    """
    if not candidates:
        msg = "select_worktrees requires at least one candidate"
        raise ValueError(msg)
    if len(candidates) == 1:
        return [candidates[0]]
    require_tty(purpose)
    return [candidates[i] for i in prompt_multi_choice(purpose, labels)]


def match_worktrees(candidates: list[Worktree], tokens: list[str]) -> list[Worktree]:
    """Resolve *tokens* (issue numbers or worktree dir names) to worktrees.

    Each token matches a candidate by directory name (``wt.path.name``) or by
    the issue number in a canonical ``issue-<N>-<slug>`` name. Result order
    follows *tokens*. Unmatched or ambiguous tokens raise ``ValueError``
    naming them — never a silent skip.
    """
    by_name = {wt.path.name: wt for wt in candidates}
    by_issue: dict[str, list[Worktree]] = {}
    for wt in candidates:
        name = wt.path.name
        if name.startswith("issue-") and len(name.split("-", 2)) >= 2:
            by_issue.setdefault(name.split("-", 2)[1], []).append(wt)

    selected: list[Worktree] = []
    unmatched: list[str] = []
    ambiguous: list[str] = []
    for raw in tokens:
        tok = raw.strip()
        if tok in by_name:
            selected.append(by_name[tok])
        elif tok in by_issue and len(by_issue[tok]) == 1:
            selected.append(by_issue[tok][0])
        elif tok in by_issue:
            ambiguous.append(tok)
        else:
            unmatched.append(tok)

    if unmatched or ambiguous:
        parts = []
        if unmatched:
            parts.append(f"no ready worktree matches: {', '.join(unmatched)}")
        if ambiguous:
            parts.append(f"ambiguous (multiple worktrees): {', '.join(ambiguous)}")
        raise ValueError("; ".join(parts))
    return selected
