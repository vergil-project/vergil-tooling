"""Tests for the forge branch of vrg-finalize-pr (spec 7.11, vergil-tooling#5951).

A forge clone is watched on the fake forge (:class:`ForgeFake`), its merged PRs'
closing issues are closed there, and its merged branches are named there. The
release lock, ``ReleaseGuard`` and the CD run are not read on a forge, and
``--release`` is refused. Every GitHub read or GitHub-only step is replaced by a
function that fails the test if a forge clone calls it.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import ANY, MagicMock

import pytest

from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.bin import vrg_finalize_pr as finalize
from vergil_tooling.bin.vrg_finalize_pr import (
    EXIT_ERROR,
    FORGE_ADVISORY_LINE,
    FORGE_CD_LINE,
    FORGE_CD_WAIT_NOTE,
    FinalizeContext,
    FinalizeError,
    ReleaseGuard,
    _forge_merged_branches,
    _merged_branches,
    _stage_advisory_sync,
    _stage_cd_check,
    _stage_close_refs,
    _watch_prs,
    parse_args,
)
from vergil_tooling.lib import (
    closing_refs,
    finalize_watch,
    forge_access,
    forge_pr_flow,
    git,
    github,
    security_records,
    trusted_authors,
    worktrees,
)
from vergil_tooling.lib.forgejo.client import ForgejoClient
from vergil_tooling.lib.pr_workflow.local_transport import LocalFileTransport
from vergil_tooling.lib.pr_workflow.state import WorkflowState

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

SLUG = f"{OWNER}/{REPO}"
BRANCH = "feature/7-a"
HEAD_SHA = "a" * 40
AUTHORS = trusted_authors.TrustedAuthors(human=("human",), agents=("agent",))
ISSUE_PATH = f"/api/v1/repos/{SLUG}/issues/5"


def _forbid(name: str) -> Callable[..., object]:
    """A stand-in that fails the test: a forge clone must not reach *name*."""

    def _raise(*_args: object, **_kwargs: object) -> object:
        msg = f"{name} was called on a forge clone; a forge clone must not reach it"
        raise AssertionError(msg)

    return _raise


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[ForgeFake]:
    """This clone is a forge clone of :data:`SLUG` on the fake forge; GitHub reads are forbidden."""
    with ForgeFake() as forge:
        monkeypatch.setattr(forge_pr_flow, "forge_client", lambda: ForgejoClient(forge.origin, "t"))
        monkeypatch.setattr(forge_pr_flow, "on_forge", lambda: True)
        monkeypatch.setattr(forge_pr_flow, "current_repo", lambda: SLUG)
        monkeypatch.setattr(finalize, "load_trusted_authors", lambda: AUTHORS)
        monkeypatch.setattr(worktrees, "load_trusted_authors", lambda: AUTHORS)
        for name in ("current_repo", "close_issue", "pr_repo_and_number", "head_ref", "read_json"):
            monkeypatch.setattr(github, name, _forbid(f"github.{name}"))
        monkeypatch.setattr(closing_refs, "read_closing_refs", _forbid("closing_refs"))
        monkeypatch.setattr(
            security_records, "sync_issues", _forbid("security_records.sync_issues")
        )
        monkeypatch.setattr(
            finalize, "_confirmed_merged_branch", _forbid("_confirmed_merged_branch")
        )
        monkeypatch.setattr(finalize, "_report_cd_run", _forbid("_report_cd_run"))
        monkeypatch.setattr(finalize, "_wait_for_cd_run", _forbid("_wait_for_cd_run"))
        monkeypatch.setattr(git, "remote_url", _forbid("git.remote_url"))
        monkeypatch.setattr(forge_access, "origin_repo", _forbid("forge_access.origin_repo"))
        yield forge


def _ctx(argv: list[str], *, root: Path | None = None) -> FinalizeContext:
    """A settle-phase context whose merged PRs are the PR arguments in *argv*."""
    args = parse_args(argv)
    merged = [pr.strip() for pr in args.pr.split(",")] if args.pr else []
    return FinalizeContext(args=args, root=root or Path("/repo"), merged_prs=merged)


def _pr_url(fake: ForgeFake, number: int) -> str:
    return f"{fake.origin}{SLUG}/pulls/{number}"


def _merged_pr(fake: ForgeFake, number: int, *, body: str = "", **overrides: Any) -> None:
    """Add a merged, same-repo PR by a trusted author, closing what *body* says."""
    fields: dict[str, Any] = {
        "head": f"feature/{number}-x",
        "head_sha": HEAD_SHA,
        "state": "closed",
        "merged": True,
        "merge_sha": "b" * 40,
        "body": body,
    }
    fields.update(overrides)
    fake.add_pull(number, **fields)


def _comments_posted(fake: ForgeFake) -> list[tuple[str, Any]]:
    return [
        (path, payload)
        for _method, path, _auth, payload in fake.calls("POST")
        if path.endswith("/comments")
    ]


# -- --release and the watch ----------------------------------------------------


def test_release_is_refused_on_a_forge_before_anything_else(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(git, "repo_root", _forbid("git.repo_root"))
    rc = finalize._run_from_main_clone(parse_args(["7", "--release"]))
    assert rc == EXIT_ERROR
    err = capsys.readouterr().err
    assert "refused on a forge: releases are the human's" in err
    assert "no release cascade" in err
    assert fake.calls() == []


def test_watch_on_a_forge_is_the_forge_watch_and_no_lock_watch(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = [object()]
    watch = MagicMock(return_value=result)
    monkeypatch.setattr(forge_pr_flow, "watch", watch)
    monkeypatch.setattr(finalize_watch, "watch", _forbid("finalize_watch.watch"))
    assert _watch_prs(["7", "8"]) is result
    watch.assert_called_once_with(["7", "8"])


def test_watch_off_a_forge_is_the_release_lock_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(forge_pr_flow, "on_forge", lambda: False)
    monkeypatch.setattr(forge_pr_flow, "watch", _forbid("forge_pr_flow.watch"))
    watch = MagicMock(return_value=[])
    monkeypatch.setattr(finalize_watch, "watch", watch)
    assert _watch_prs(["7"]) == []
    watch.assert_called_once_with(["7"], lock=ANY)


# -- close-refs -----------------------------------------------------------------


def test_close_refs_closes_an_open_closing_issue_with_a_comment(fake: ForgeFake) -> None:
    fake.add_issue(5, state="open")
    _merged_pr(fake, 7, body="Closes #5")
    ctx = _ctx(["7"])
    _stage_close_refs(ctx)
    assert fake.issues[5]["state"] == "closed"
    assert _comments_posted(fake) == [
        (
            f"/api/v1/repos/{SLUG}/issues/5/comments",
            {"body": f"Completed by PR {_pr_url(fake, 7)}."},
        )
    ]
    assert [ref.slug for ref in ctx.closed_issues] == [f"{SLUG}#5"]


def test_close_refs_leaves_an_issue_already_closed_alone_but_counts_it(fake: ForgeFake) -> None:
    fake.add_issue(5, state="closed")
    _merged_pr(fake, 7, body="Closes #5")
    ctx = _ctx(["7"])
    _stage_close_refs(ctx)
    assert fake.calls("POST") == []
    assert fake.calls("PATCH") == []
    assert [ref.slug for ref in ctx.closed_issues] == [f"{SLUG}#5"]


def test_close_refs_closes_each_issue_once_and_ignores_a_ref_that_does_not_close(
    fake: ForgeFake,
) -> None:
    fake.add_issue(5, state="open")
    fake.add_issue(6, state="open")
    _merged_pr(fake, 7, body="Closes #5\nCloses #5\nRef #6")
    ctx = _ctx(["7"])
    _stage_close_refs(ctx)
    assert fake.issues[5]["state"] == "closed"
    assert fake.issues[6]["state"] == "open"
    assert [ref.number for ref in ctx.closed_issues] == [5]


def test_close_refs_reports_and_leaves_a_cross_repo_closing_ref(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    _merged_pr(fake, 7, body="Closes other/repo#3")
    ctx = _ctx(["7"])
    _stage_close_refs(ctx)
    assert "other/repo#3: left open: a closing reference of another repo" in capsys.readouterr().out
    assert ctx.closed_issues == []
    assert [path for _m, path, _a, _p in fake.calls()] == [f"/api/v1/repos/{SLUG}/pulls/7"]


def test_close_refs_of_a_pr_with_no_closing_refs_says_so(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    _merged_pr(fake, 7, body="")
    _stage_close_refs(_ctx(["7"]))
    assert f"PR {_pr_url(fake, 7)} has no closing issue references." in capsys.readouterr().out


@pytest.mark.parametrize(
    ("overrides", "why"),
    [
        ({"author": "stranger"}, "not a same-repo PR with a trusted author"),
        ({"same_repo": False}, "not a same-repo PR with a trusted author"),
    ],
    ids=["untrusted-author", "a-fork"],
)
def test_close_refs_leaves_a_pr_that_does_not_count_alone(
    fake: ForgeFake,
    overrides: dict[str, Any],
    why: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake.add_issue(5, state="open")
    _merged_pr(fake, 7, body="Closes #5", **overrides)
    ctx = _ctx(["7"])
    _stage_close_refs(ctx)
    assert why in capsys.readouterr().out
    assert fake.issues[5]["state"] == "open"
    assert ctx.closed_issues == []


def test_close_refs_refuses_a_pr_that_is_not_merged(fake: ForgeFake) -> None:
    fake.add_pull(7, head=BRANCH, head_sha=HEAD_SHA, body="Closes #5")
    with pytest.raises(FinalizeError, match="is open, not merged"):
        _stage_close_refs(_ctx(["7"]))


def test_close_refs_names_a_pr_it_cannot_read(fake: ForgeFake) -> None:
    with pytest.raises(FinalizeError, match="could not read the closing issue references of PR 99"):
        _stage_close_refs(_ctx(["99"]))


def test_close_refs_names_an_issue_it_cannot_close_and_still_closes_the_rest(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_issue(5, state="open")
    fake.add_issue(6, state="open")
    fake.force("PATCH", ISSUE_PATH, 500, {"message": "boom"})
    _merged_pr(fake, 7, body="Closes #5\nCloses #6")
    ctx = _ctx(["7"])
    with pytest.raises(
        FinalizeError, match=rf"could not close {SLUG}#5, left open after PR"
    ) as exc:
        _stage_close_refs(ctx)
    assert "close each by hand" in str(exc.value)
    assert f"ERROR: could not close {SLUG}#5" in capsys.readouterr().err
    assert fake.issues[6]["state"] == "closed"
    assert [ref.number for ref in ctx.closed_issues] == [6]


def test_close_refs_handles_every_merged_pr_then_fails_naming_each(fake: ForgeFake) -> None:
    fake.add_issue(5, state="open")
    _merged_pr(fake, 7, body="Closes #5")
    ctx = _ctx(["7,99"])
    with pytest.raises(FinalizeError, match="could not read the closing issue references of PR 99"):
        _stage_close_refs(ctx)
    assert fake.issues[5]["state"] == "closed"


def test_close_refs_dry_run_reads_and_writes_nothing(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_issue(5, state="open")
    _merged_pr(fake, 7, body="Closes #5")
    _stage_close_refs(_ctx(["--dry-run", "7"]))
    assert "[dry-run] close any closing-reference issue" in capsys.readouterr().out
    assert fake.calls() == []


# -- advisory sync --------------------------------------------------------------


def test_advisory_sync_on_a_forge_is_a_one_line_skip(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    ctx = _ctx(["7"])
    ctx.closed_issues.append(finalize.IssueRef(owner=OWNER, repo=REPO, number=5))
    _stage_advisory_sync(ctx)
    assert capsys.readouterr().out == f"{FORGE_ADVISORY_LINE}\n"
    assert fake.calls() == []


# -- merged branches ------------------------------------------------------------


def _record(path: Path, number: int) -> None:
    """Write *path*'s PR record, as submit does, naming PR *number* as submitted."""
    path.mkdir(parents=True, exist_ok=True)
    state = WorkflowState(
        issue="7",
        branch=BRANCH,
        base="develop",
        status="ready",
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
        git={},
        submitted={"pr_number": number, "pr_url": f"http://forge/x/pulls/{number}"},
    )
    LocalFileTransport(path).write(state)


def _worktrees(monkeypatch: pytest.MonkeyPatch, *found: worktrees.Worktree) -> None:
    monkeypatch.setattr(worktrees, "list_worktrees", lambda _root: list(found))


def test_merged_branches_names_a_merged_pr_by_its_head_branch(fake: ForgeFake) -> None:
    _merged_pr(fake, 7, head=BRANCH)
    assert _merged_branches(_ctx(["7"])) == [BRANCH]


def test_merged_branches_recovers_a_deleted_head_branch_from_its_worktree_record(
    fake: ForgeFake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _merged_pr(fake, 7, head="refs/pull/7/head")
    mine = tmp_path / ".worktrees" / "issue-7"
    _record(mine, 7)
    _worktrees(monkeypatch, worktrees.Worktree(path=mine, branch=BRANCH))
    assert _merged_branches(_ctx(["7"], root=tmp_path)) == [BRANCH]


def test_merged_branches_keeps_a_deleted_head_branch_no_worktree_records(
    fake: ForgeFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _merged_pr(fake, 7, head="refs/pull/7/head")
    _worktrees(monkeypatch)
    assert _merged_branches(_ctx(["7"], root=tmp_path)) == []
    assert (
        "no worktree records it; its local branch and worktree are kept" in capsys.readouterr().out
    )


def test_merged_branches_refuses_two_worktrees_that_record_the_same_pr(
    fake: ForgeFake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _merged_pr(fake, 7, head="refs/pull/7/head")
    _record(tmp_path / "a", 7)
    _record(tmp_path / "b", 7)
    _worktrees(
        monkeypatch,
        worktrees.Worktree(path=tmp_path / "a", branch=BRANCH),
        worktrees.Worktree(path=tmp_path / "b", branch="feature/7-b"),
    )
    with pytest.raises(FinalizeError, match="could not name the branch of merged PR 7"):
        _merged_branches(_ctx(["7"], root=tmp_path))


@pytest.mark.parametrize(
    "overrides",
    [
        {"state": "open", "merged": False, "merge_sha": None},
        {"same_repo": False},
        {"author": "stranger"},
    ],
    ids=["not-merged", "a-fork", "untrusted-author"],
)
def test_merged_branches_keeps_a_pr_that_does_not_count(
    fake: ForgeFake,
    overrides: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _merged_pr(fake, 7, head=BRANCH, **overrides)
    assert _merged_branches(_ctx(["7"])) == []
    assert "its local branch and worktree are kept" in capsys.readouterr().out


def test_merged_branches_names_a_pr_it_cannot_read(fake: ForgeFake) -> None:
    with pytest.raises(FinalizeError, match="could not read the head branch of merged PR 99"):
        _merged_branches(_ctx(["99"]))


def test_merged_branches_dry_run_names_nothing(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    _merged_pr(fake, 7, head=BRANCH)
    assert _merged_branches(_ctx(["--dry-run", "7"])) == []
    assert "[dry-run] delete each merged PR's local branch and worktree" in capsys.readouterr().out
    assert fake.calls() == []


def test_forge_merged_branches_with_no_prs_reads_nothing(fake: ForgeFake, tmp_path: Path) -> None:
    assert _forge_merged_branches(tmp_path, []) == []
    assert fake.calls() == []


# -- ReleaseGuard ---------------------------------------------------------------


def test_release_guard_keeps_nothing_on_a_forge_and_reads_no_lock(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worktrees, "lock_protection", _forbid("worktrees.lock_protection"))
    monkeypatch.setattr(worktrees, "release_protection", _forbid("worktrees.release_protection"))
    guard = ReleaseGuard()
    assert guard.keeps("release/1.0", Path("/repo/.worktrees/release-1.0"), Path("/repo")) is False
    assert guard.keeps(BRANCH, Path("/repo/.worktrees/issue-7"), Path("/repo")) is False
    assert (guard.lock, guard.protection, guard.error) == (None, None, None)


# -- the CD check ---------------------------------------------------------------


def test_cd_check_on_a_forge_is_the_no_cd_line(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    ctx = _ctx(["7"])
    lock = MagicMock()
    ctx.lock_stack = lock
    _stage_cd_check(ctx)
    lock.close.assert_called_once_with()
    assert ctx.cd_line == FORGE_CD_LINE
    assert capsys.readouterr().out == f"{FORGE_CD_LINE}\n"


def test_cd_check_on_a_forge_says_wait_cd_has_nothing_to_wait_for(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    ctx = _ctx(["--wait-cd", "7"])
    _stage_cd_check(ctx)
    assert ctx.cd_line == FORGE_CD_LINE + FORGE_CD_WAIT_NOTE
    assert capsys.readouterr().out == f"{FORGE_CD_LINE}{FORGE_CD_WAIT_NOTE}\n"
