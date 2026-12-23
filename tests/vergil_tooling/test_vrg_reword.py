"""Tests for vergil_tooling.bin.vrg_reword."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from vergil_tooling.bin import vrg_reword
from vergil_tooling.bin.vrg_reword import (
    _dispatch_editor,
    _is_protected_branch,
    _msg_edit,
    _seq_edit,
    main,
    parse_args,
)
from vergil_tooling.lib import forge_pr_flow, github, pr_path, trust
from vergil_tooling.lib.pr_workflow import engine
from vergil_tooling.lib.pr_workflow.freeze import FreezeCheck
from vergil_tooling.lib.pr_workflow.local_transport import LocalFileTransport
from vergil_tooling.lib.release_lock import refs as lock_refs
from vergil_tooling.lib.release_lock import status as lock_status
from vergil_tooling.lib.release_lock import submit_guard

if TYPE_CHECKING:
    import argparse
    from collections.abc import Iterator

_MOD = "vergil_tooling.bin.vrg_reword"


@pytest.fixture(autouse=True)
def lock_clear_and_pr_open(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """A GitHub origin whose release lock is clear, and whose PR reads as open, auto-merge on.

    Every test runs with these, so no push reaches the real lock or the real PR. The lock
    and state tests override them. Returns the lock's clear, for the tests that judge it.
    """
    clear = MagicMock(return_value=False)
    monkeypatch.setattr(lock_status, "origin_repo", lambda: "o/r")
    monkeypatch.setattr(submit_guard, "clear", clear)
    monkeypatch.setattr(pr_path, "describe_state", lambda _url: "open, auto-merge on (SQUASH)")
    return clear


# --------------------------------------------------------------------------
# parse_args
# --------------------------------------------------------------------------


def test_parse_args_required() -> None:
    args = parse_args(["abc123", "--type", "feat", "--scope", "core", "--message", "do thing"])
    assert args.sha == "abc123"
    assert args.commit_type == "feat"
    assert args.scope == "core"
    assert args.message == "do thing"
    assert args.allow_foreign_author is False
    assert args.no_push is False


def test_parse_args_missing_sha() -> None:
    with pytest.raises(SystemExit):
        parse_args(["--type", "feat", "--scope", "core", "--message", "x"])


def test_parse_args_invalid_type() -> None:
    with pytest.raises(SystemExit):
        parse_args(["abc", "--type", "bogus", "--scope", "core", "--message", "x"])


# --------------------------------------------------------------------------
# protected-branch helper
# --------------------------------------------------------------------------


@pytest.mark.parametrize("branch", ["develop", "main", "release/1.2.3"])
def test_is_protected_branch_true(branch: str) -> None:
    assert _is_protected_branch(branch) is True


@pytest.mark.parametrize("branch", ["feature/1-x", "bugfix/9-y", "chore/3-z"])
def test_is_protected_branch_false(branch: str) -> None:
    assert _is_protected_branch(branch) is False


# --------------------------------------------------------------------------
# scripted editors
# --------------------------------------------------------------------------


def test_seq_edit_flips_target_pick_to_reword(tmp_path: Path) -> None:
    todo = tmp_path / "todo"
    todo.write_text("pick aaaaaaa first\npick bbbbbbb second\npick ccccccc third\n")
    assert _seq_edit(todo, "bbbbbbbdeadbeef") == 0
    lines = todo.read_text().splitlines()
    assert lines == ["pick aaaaaaa first", "reword bbbbbbb second", "pick ccccccc third"]


def test_seq_edit_missing_target_fails(tmp_path: Path) -> None:
    todo = tmp_path / "todo"
    todo.write_text("pick aaaaaaa first\n")
    assert _seq_edit(todo, "ffffffffff") == 1


def test_msg_edit_overwrites_commit_message(tmp_path: Path) -> None:
    source = tmp_path / "new.msg"
    source.write_text("feat(core): reworded\n")
    target = tmp_path / "COMMIT_EDITMSG"
    target.write_text("old message\n")
    assert _msg_edit(target, source) == 0
    assert target.read_text() == "feat(core): reworded\n"


def test_dispatch_editor_routes_seq(tmp_path: Path) -> None:
    todo = tmp_path / "todo"
    todo.write_text("pick aaaaaaa first\n")
    with patch.dict("os.environ", {"VRG_REWORD_TARGET": "aaaaaaadead"}, clear=False):
        rc = _dispatch_editor(["--seq-edit", str(todo)])
    assert rc == 0
    assert todo.read_text().startswith("reword ")


def test_dispatch_editor_routes_msg(tmp_path: Path) -> None:
    source = tmp_path / "new.msg"
    source.write_text("feat(core): x\n")
    target = tmp_path / "COMMIT_EDITMSG"
    target.write_text("old\n")
    with patch.dict("os.environ", {"VRG_REWORD_MSG_FILE": str(source)}, clear=False):
        rc = _dispatch_editor(["--msg-edit", str(target)])
    assert rc == 0
    assert target.read_text() == "feat(core): x\n"


def test_dispatch_editor_returns_none_for_normal_args() -> None:
    assert _dispatch_editor(["abc", "--type", "feat"]) is None
    assert _dispatch_editor([]) is None


def test_dispatch_editor_seq_without_env_target_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("VRG_REWORD_TARGET", raising=False)
    assert _dispatch_editor(["--seq-edit", str(tmp_path / "todo")]) == 1


def test_dispatch_editor_msg_without_env_source_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("VRG_REWORD_MSG_FILE", raising=False)
    assert _dispatch_editor(["--msg-edit", str(tmp_path / "msg")]) == 1


def test_main_dispatches_editor_before_argparse(tmp_path: Path) -> None:
    """The bare editor flags must not reach argparse (which would reject them)."""
    todo = tmp_path / "todo"
    todo.write_text("pick aaaaaaa first\n")
    with patch.dict("os.environ", {"VRG_REWORD_TARGET": "aaaaaaadead"}, clear=False):
        assert main(["--seq-edit", str(todo)]) == 0


def test_main_reads_sys_argv_when_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """main(None) falls back to sys.argv."""
    todo = tmp_path / "todo"
    todo.write_text("pick aaaaaaa first\n")
    monkeypatch.setenv("VRG_REWORD_TARGET", "aaaaaaadead")
    monkeypatch.setattr("sys.argv", ["vrg-reword", "--seq-edit", str(todo)])
    assert main() == 0


# --------------------------------------------------------------------------
# guard validation (mocked)
# --------------------------------------------------------------------------


def _args(
    *,
    sha: str = "deadbeef",
    body: str = "",
    allow_foreign_author: bool = False,
    no_push: bool = False,
) -> argparse.Namespace:
    argv = [sha, "--type", "feat", "--scope", "core", "--message", "do thing"]
    if body:
        argv += ["--body", body]
    if allow_foreign_author:
        argv.append("--allow-foreign-author")
    if no_push:
        argv.append("--no-push")
    return parse_args(argv)


def test_validate_rejects_protected_branch() -> None:
    with patch(f"{_MOD}.git.current_branch", return_value="develop"):
        rc, sha, branch = vrg_reword._validate(_args())
    assert rc == 1
    assert sha == ""


def test_validate_rejects_detached_head(capsys: pytest.CaptureFixture[str]) -> None:
    # Refused before any rev-parse, the protected-branch check or the rewrite.
    with (
        patch(f"{_MOD}.git.current_branch", return_value="HEAD"),
        patch(f"{_MOD}._rev_parse") as rev_parse,
    ):
        rc, sha, branch = vrg_reword._validate(_args())
    assert rc == 1
    assert (sha, branch) == ("", "")
    rev_parse.assert_not_called()
    err = capsys.readouterr().err
    assert "refusing to reword on a detached HEAD." in err
    assert "Check out the branch first" in err


def test_validate_rejects_unknown_sha() -> None:
    with (
        patch(f"{_MOD}.git.current_branch", return_value="feature/1-x"),
        patch(f"{_MOD}._rev_parse", return_value=None),
    ):
        rc, sha, _ = vrg_reword._validate(_args())
    assert rc == 1


def test_validate_rejects_commit_not_on_branch() -> None:
    with (
        patch(f"{_MOD}.git.current_branch", return_value="feature/1-x"),
        patch(f"{_MOD}._rev_parse", return_value="fullsha"),
        patch(f"{_MOD}._is_ancestor", return_value=False),
    ):
        rc, _, _ = vrg_reword._validate(_args())
    assert rc == 1


def test_validate_rejects_ancestor_of_base() -> None:
    # reachable from HEAD, and also an ancestor of base → shared history.
    with (
        patch(f"{_MOD}.git.current_branch", return_value="feature/1-x"),
        patch(f"{_MOD}._rev_parse", side_effect=lambda ref: "fullsha"),
        patch(f"{_MOD}._is_ancestor", side_effect=[True, True]),
    ):
        rc, _, _ = vrg_reword._validate(_args())
    assert rc == 1


def test_validate_rejects_unresolvable_base() -> None:
    # target resolves, but neither origin/develop nor develop exists.
    with (
        patch(f"{_MOD}.git.current_branch", return_value="feature/1-x"),
        patch(f"{_MOD}._rev_parse", side_effect=["fullsha", None, None]),
        patch(f"{_MOD}._is_ancestor", return_value=True),
    ):
        rc, sha, _ = vrg_reword._validate(_args())
    assert rc == 1
    assert sha == ""


def test_validate_rejects_foreign_author_without_override() -> None:
    with (
        patch(f"{_MOD}.git.current_branch", return_value="feature/1-x"),
        patch(f"{_MOD}._rev_parse", side_effect=lambda ref: "fullsha"),
        patch(f"{_MOD}._is_ancestor", side_effect=[True, False]),
        patch(f"{_MOD}._author_email", return_value="someone@else.com"),
        patch(f"{_MOD}._current_identity_email", return_value="me@here.com"),
    ):
        rc, _, _ = vrg_reword._validate(_args())
    assert rc == 1


def test_validate_allows_foreign_author_with_override() -> None:
    with (
        patch(f"{_MOD}.git.current_branch", return_value="feature/1-x"),
        patch(f"{_MOD}._rev_parse", side_effect=lambda ref: "fullsha"),
        patch(f"{_MOD}._is_ancestor", side_effect=[True, False]),
        patch(f"{_MOD}.git.working_tree_status", return_value=""),
    ):
        rc, sha, branch = vrg_reword._validate(_args(allow_foreign_author=True))
    assert rc == 0
    assert sha == "fullsha"
    assert branch == "feature/1-x"


def test_validate_rejects_missing_identity() -> None:
    with (
        patch(f"{_MOD}.git.current_branch", return_value="feature/1-x"),
        patch(f"{_MOD}._rev_parse", side_effect=lambda ref: "fullsha"),
        patch(f"{_MOD}._is_ancestor", side_effect=[True, False]),
        patch(f"{_MOD}._author_email", return_value="me@here.com"),
        patch(f"{_MOD}._current_identity_email", return_value=""),
    ):
        rc, _, _ = vrg_reword._validate(_args())
    assert rc == 1


def test_validate_rejects_dirty_tree() -> None:
    with (
        patch(f"{_MOD}.git.current_branch", return_value="feature/1-x"),
        patch(f"{_MOD}._rev_parse", side_effect=lambda ref: "fullsha"),
        patch(f"{_MOD}._is_ancestor", side_effect=[True, False]),
        patch(f"{_MOD}._author_email", return_value="me@here.com"),
        patch(f"{_MOD}._current_identity_email", return_value="me@here.com"),
        patch(f"{_MOD}.git.working_tree_status", return_value=" M file.py"),
    ):
        rc, _, _ = vrg_reword._validate(_args())
    assert rc == 1


def test_validate_passes_all_guards() -> None:
    with (
        patch(f"{_MOD}.git.current_branch", return_value="feature/1-x"),
        patch(f"{_MOD}._rev_parse", side_effect=lambda ref: "fullsha"),
        patch(f"{_MOD}._is_ancestor", side_effect=[True, False]),
        patch(f"{_MOD}._author_email", return_value="me@here.com"),
        patch(f"{_MOD}._current_identity_email", return_value="ME@here.com"),
        patch(f"{_MOD}.git.working_tree_status", return_value=""),
    ):
        rc, sha, branch = vrg_reword._validate(_args())
    assert rc == 0
    assert sha == "fullsha"


# --------------------------------------------------------------------------
# body auto-close guard in main()
# --------------------------------------------------------------------------


def test_main_rejects_autoclose_body() -> None:
    rc = main(["abc", "--type", "feat", "--scope", "core", "--message", "x", "--body", "Closes #5"])
    assert rc == 1


def test_autoclose_rejection_message_directs_to_pr_submit(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The rejection guidance points at PR-submit linkage, not a stale 'Ref #N'."""
    rc = main(["abc", "--type", "feat", "--scope", "core", "--message", "x", "--body", "Closes #5"])
    assert rc == 1
    err = capsys.readouterr().err
    assert "Ref #N" not in err
    assert "report-ready" in err
    assert "no issue-linkage keyword" in err


# --------------------------------------------------------------------------
# push behavior
# --------------------------------------------------------------------------


def test_maybe_push_skips_when_no_push() -> None:
    assert vrg_reword._maybe_push("feature/1-x", no_push=True) == 0


def test_maybe_push_skips_when_no_remote_branch() -> None:
    with patch(f"{_MOD}._rev_parse", return_value=None):
        assert vrg_reword._maybe_push("feature/1-x", no_push=False) == 0


def test_maybe_push_runs_force_with_lease() -> None:
    with (
        patch(f"{_MOD}._rev_parse", return_value="remotesha"),
        patch(f"{_MOD}.pr_path.open_develop_pr_url", return_value=None),
        patch(f"{_MOD}.git.run") as run,
    ):
        rc = vrg_reword._maybe_push("feature/1-x", no_push=False)
    assert rc == 0
    run.assert_called_once_with("push", "--force-with-lease", "origin", "feature/1-x")


def test_maybe_push_reports_rejected_push() -> None:
    err = subprocess.CalledProcessError(1, ("git", "push"))
    with (
        patch(f"{_MOD}._rev_parse", return_value="remotesha"),
        patch(f"{_MOD}.pr_path.open_develop_pr_url", return_value=None),
        patch(f"{_MOD}.git.run", side_effect=err),
    ):
        rc = vrg_reword._maybe_push("feature/1-x", no_push=False)
    assert rc == 1


# --------------------------------------------------------------------------
# an open PR's branch: the push goes through the one PR path (spec §5.4)
# --------------------------------------------------------------------------

_PR_URL = "https://github.com/o/r/pull/7"
_SHAS = {"refs/remotes/origin/feature/1-x": "remotesha", "refs/heads/feature/1-x": "localsha"}


def _push_through_path(
    result: pr_path.PushResult | Exception,
) -> tuple[int, MagicMock | AsyncMock, MagicMock | AsyncMock]:
    """Run ``_maybe_push`` on a branch with an open PR, the path answering *result*."""
    path_push = MagicMock()
    if isinstance(result, Exception):
        path_push.side_effect = result
    else:
        path_push.return_value = result
    with (
        patch(f"{_MOD}._rev_parse", side_effect=_SHAS.get),
        patch(f"{_MOD}.pr_path.open_develop_pr_url", return_value=_PR_URL),
        patch(f"{_MOD}.pr_path.push_to_open_pr", path_push),
        patch(f"{_MOD}.git.run") as run,
    ):
        rc = vrg_reword._maybe_push("feature/1-x", no_push=False)
    return rc, path_push, run


def test_reword_unreadable_local_head_not_pushed(capsys: pytest.CaptureFixture[str]) -> None:
    remote_only = {"refs/remotes/origin/feature/1-x": "remotesha"}
    with (
        patch(f"{_MOD}._rev_parse", side_effect=remote_only.get),
        patch(f"{_MOD}.pr_path.open_develop_pr_url", return_value=_PR_URL),
        patch(f"{_MOD}.pr_path.push_to_open_pr") as path_push,
        patch(f"{_MOD}.git.run") as run,
    ):
        rc = vrg_reword._maybe_push("feature/1-x", no_push=False)
    assert rc == 1
    path_push.assert_not_called()
    run.assert_not_called()
    assert "its local head refs/heads/feature/1-x could not be read" in capsys.readouterr().err


def test_reword_on_open_pr_branch_pushes_through_path(
    capsys: pytest.CaptureFixture[str],
) -> None:
    done = pr_path.PushResult(pushed=True, pr_url=_PR_URL, detail="pushed localsha to feature/1-x")

    rc, path_push, run = _push_through_path(done)

    assert rc == 0
    # The local branch's head, leased on the head this clone last saw on origin.
    path_push.assert_called_once_with("feature/1-x", head="localsha", lease="remotesha")
    run.assert_not_called()
    assert "pushed localsha to feature/1-x" in capsys.readouterr().out


@pytest.mark.parametrize(
    "result",
    [
        pr_path.PushResult(
            pushed=False, pr_url=_PR_URL, detail="the gates refused the head localsha: no record"
        ),
        pr_path.PRPathError(f"{_PR_URL}: pushing localsha to feature/1-x failed: stale info"),
    ],
    ids=["refused", "path-error"],
)
def test_reword_refused_head_not_pushed(
    result: pr_path.PushResult | Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, path_push, run = _push_through_path(result)

    assert rc == 1
    path_push.assert_called_once()
    # Nothing pushed around the path: the remote branch stays as it was.
    run.assert_not_called()
    err = capsys.readouterr().err
    reason = result.detail if isinstance(result, pr_path.PushResult) else str(result)
    assert reason in err
    assert "the reword succeeded locally" in err
    assert "vrg-submit-pr --push --force-with-lease" in err
    # vrg-git refuses every push to an open PR's branch: its push is never offered here.
    assert "vrg-git push" not in err


@pytest.mark.parametrize(
    "result",
    [
        pr_path.PushResult(pushed=False, pr_url=_PR_URL, detail="it is closed, not open"),
        pr_path.PRPathError(f"{_PR_URL}: reading the PR failed: HTTP 502"),
    ],
    ids=["refused", "path-error"],
)
def test_reword_on_closed_pr_branch_names_only_the_plain_push(
    result: pr_path.PushResult | Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    # A closed or merged PR is routed through the path, which refuses it: vrg-submit-pr
    # refuses a closed PR, so the hint names the plain push alone, which vrg-git allows.
    path_push = MagicMock()
    if isinstance(result, Exception):
        path_push.side_effect = result
    else:
        path_push.return_value = result
    with (
        patch(f"{_MOD}._rev_parse", side_effect=_SHAS.get),
        patch(f"{_MOD}.pr_path.open_develop_pr_url", return_value=None),
        patch(f"{_MOD}.pr_path.closed_develop_pr_url", return_value=_PR_URL),
        patch(f"{_MOD}.pr_path.push_to_open_pr", path_push),
        patch(f"{_MOD}.git.run") as run,
    ):
        rc = vrg_reword._maybe_push("feature/1-x", no_push=False)
    assert rc == 1
    path_push.assert_called_once_with("feature/1-x", head="localsha", lease="remotesha")
    # Nothing pushed around the path: the remote branch stays as it was.
    run.assert_not_called()
    err = capsys.readouterr().err
    reason = result.detail if isinstance(result, pr_path.PushResult) else str(result)
    assert "feature/1-x was not pushed" in err
    assert reason in err
    assert (
        "`vrg-git push --force-with-lease origin feature/1-x` (its PR into develop is closed "
        "or merged, so it has no open PR)" in err
    )
    assert "vrg-submit-pr" not in err


def test_reword_on_branch_with_no_pr_pushes_as_today() -> None:
    with (
        patch(f"{_MOD}._rev_parse", side_effect=_SHAS.get),
        patch(f"{_MOD}.pr_path.open_develop_pr_url", return_value=None) as lookup,
        patch(f"{_MOD}.pr_path.push_to_open_pr") as path_push,
        patch(f"{_MOD}.git.run") as run,
    ):
        rc = vrg_reword._maybe_push("feature/1-x", no_push=False)
    assert rc == 0
    lookup.assert_called_once_with("feature/1-x", judge_untrusted=True)
    path_push.assert_not_called()
    run.assert_called_once_with("push", "--force-with-lease", "origin", "feature/1-x")


def test_reword_refuses_branch_with_open_untrusted_pr(
    capsys: pytest.CaptureFixture[str],
) -> None:
    refusal = pr_path.UntrustedOpenPRError(
        "PR #9 on o/r is open into develop on feature/1-x and its author is untrusted: "
        "the one PR path does not accept it"
    )
    with (
        patch(f"{_MOD}._rev_parse", side_effect=_SHAS.get),
        patch(f"{_MOD}.pr_path.open_develop_pr_url", side_effect=refusal),
        patch(f"{_MOD}.pr_path.closed_develop_pr_url") as closed,
        patch(f"{_MOD}.pr_path.push_to_open_pr") as path_push,
        patch(f"{_MOD}.git.run") as run,
    ):
        rc = vrg_reword._maybe_push("feature/1-x", no_push=False)
    # Refused, not plain-pushed: the remote branch stays as it was.
    assert rc == 1
    closed.assert_not_called()
    path_push.assert_not_called()
    run.assert_not_called()
    err = capsys.readouterr().err
    assert "feature/1-x was not pushed" in err
    assert "the one PR path refuses it: PR #9 on o/r is open into develop" in err
    assert "`vrg-submit-pr --push --force-with-lease`" in err
    assert "vrg-git push" not in err


# --------------------------------------------------------------------------
# the checks vrg-submit-pr --push makes around the push (vergil_tooling.lib.open_pr_push)
# --------------------------------------------------------------------------

_PUSHED = pr_path.PushResult(pushed=True, pr_url=_PR_URL, detail="pushed localsha to feature/1-x")


def test_reword_refuses_the_push_while_a_release_holds_the_lock(
    lock_clear_and_pr_open: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    lock_clear_and_pr_open.side_effect = submit_guard.LockedByReleaseError(
        "vrg-reword: the repository o/r is locked by another process, most likely a release, "
        "and may stay locked for a long time.\nNothing was pushed."
    )
    rc, path_push, run = _push_through_path(_PUSHED)
    assert rc == 1
    path_push.assert_not_called()
    run.assert_not_called()
    err = capsys.readouterr().err
    assert "most likely a release" in err
    assert "origin is unchanged" in err
    assert "`vrg-submit-pr --push --force-with-lease`" in err
    # vrg-submit-pr's own wait flag is named for the push that can wait, never reword's.
    assert "add `--wait-for-release`" in err


def test_reword_refuses_a_closed_pr_push_while_a_release_holds_the_lock(
    lock_clear_and_pr_open: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    # A closed or merged PR is routed through the path too. The held lock is refused with the
    # plain push, never vrg-submit-pr, which refuses a closed PR.
    lock_clear_and_pr_open.side_effect = submit_guard.LockedByReleaseError(
        "vrg-reword: the repository o/r is locked by another process, most likely a release, "
        "and may stay locked for a long time.\nNothing was pushed."
    )
    path_push = MagicMock()
    with (
        patch(f"{_MOD}._rev_parse", side_effect=_SHAS.get),
        patch(f"{_MOD}.pr_path.open_develop_pr_url", return_value=None),
        patch(f"{_MOD}.pr_path.closed_develop_pr_url", return_value=_PR_URL),
        patch(f"{_MOD}.pr_path.push_to_open_pr", path_push),
        patch(f"{_MOD}.git.run") as run,
    ):
        rc = vrg_reword._maybe_push("feature/1-x", no_push=False)
    assert rc == 1
    path_push.assert_not_called()
    run.assert_not_called()
    err = capsys.readouterr().err
    assert "most likely a release" in err
    assert "origin is unchanged" in err
    assert (
        "`vrg-git push --force-with-lease origin feature/1-x` (its PR into develop is closed "
        "or merged, so it has no open PR)" in err
    )
    assert "vrg-submit-pr" not in err
    assert "--wait-for-release" not in err


def test_reword_checks_the_lock_without_waiting_and_with_its_own_wording(
    lock_clear_and_pr_open: MagicMock,
) -> None:
    # Reword never waits for a held lock (--wait-for-release is vrg-submit-pr's), so there is
    # no rebase onto a develop that moved under a wait: the push goes ahead on the lease alone.
    rc, path_push, _run = _push_through_path(_PUSHED)
    assert rc == 0
    lock_clear_and_pr_open.assert_called_once()
    assert lock_clear_and_pr_open.call_args.args == ("o/r",)
    assert lock_clear_and_pr_open.call_args.kwargs["wait"] is False
    assert lock_clear_and_pr_open.call_args.kwargs["wording"] == vrg_reword._LOCK_WORDING
    path_push.assert_called_once_with("feature/1-x", head="localsha", lease="remotesha")


def test_reword_refuses_the_push_when_the_lock_cannot_be_read(
    lock_clear_and_pr_open: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    lock_clear_and_pr_open.side_effect = submit_guard.LockGuardError(
        "vrg-reword: cannot read the release lock on o/r, so it cannot be told whether a "
        "release holds it: boom; nothing was pushed."
    )
    rc, path_push, run = _push_through_path(_PUSHED)
    assert rc == 1
    path_push.assert_not_called()
    run.assert_not_called()
    err = capsys.readouterr().err
    assert "cannot read the release lock on o/r" in err
    assert "origin is unchanged" in err


@pytest.mark.parametrize(
    ("origin_repo", "reason"),
    [
        (
            OSError("git not found"),
            "vrg-reword: cannot read origin's URL, so the repository's release lock cannot be "
            "checked: ",
        ),
        (
            None,
            "vrg-reword: origin does not name a GitHub repository, so the repository's release "
            "lock cannot be checked; nothing was pushed.",
        ),
    ],
    ids=["origin-unreadable", "origin-not-github"],
)
def test_reword_refuses_the_push_when_origin_names_no_lockable_repository(
    origin_repo: OSError | None,
    reason: str,
    lock_clear_and_pr_open: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def origin() -> str | None:
        if isinstance(origin_repo, OSError):
            raise origin_repo
        return origin_repo

    monkeypatch.setattr(lock_status, "origin_repo", origin)
    rc, path_push, run = _push_through_path(_PUSHED)
    assert rc == 1
    # The lock is unchecked, so nothing can be said to be clear: the push is refused.
    lock_clear_and_pr_open.assert_not_called()
    path_push.assert_not_called()
    run.assert_not_called()
    assert reason in capsys.readouterr().err


@pytest.mark.parametrize(
    ("state", "shown"),
    [
        ("open, auto-merge on (SQUASH)", "open, auto-merge on (SQUASH)"),
        ("open, auto-merge off", "open, auto-merge off (held for release 2.1.357)"),
    ],
    ids=["auto-merge-on", "auto-merge-off-held"],
)
def test_reword_reads_the_pr_state_after_the_push(
    state: str, shown: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    reads = MagicMock(return_value=state)
    monkeypatch.setattr(pr_path, "describe_state", reads)
    held = SimpleNamespace(held=True, record=SimpleNamespace(version="2.1.357"), error=None)
    monkeypatch.setattr(lock_refs, "read_lock", lambda _repo: held)
    rc, _path_push, _run = _push_through_path(_PUSHED)
    assert rc == 0
    reads.assert_called_once_with(_PR_URL)
    assert capsys.readouterr().out.endswith(
        f"pushed localsha to feature/1-x ({_PR_URL}); the PR is now {shown}.\n"
    )


def test_reword_no_push_makes_no_lookup_and_no_lock_check(
    lock_clear_and_pr_open: MagicMock,
) -> None:
    # vrg-submit-pr --push's mode-flag refusals do not apply: --no-push, reword's only push
    # flag, returns before any PR lookup, so no push is selected and nothing is checked.
    with patch(f"{_MOD}.pr_path.open_develop_pr_url") as lookup:
        assert vrg_reword._maybe_push("feature/1-x", no_push=True) == 0
    lookup.assert_not_called()
    lock_clear_and_pr_open.assert_not_called()


@pytest.mark.parametrize(
    "extra", [["--release"], ["origin/feature/1-x"]], ids=["release", "branch"]
)
def test_parse_args_refuses_the_forge_only_refusals_arguments(extra: list[str]) -> None:
    # vrg-submit-pr's forge refusals (--release, relay branch arguments) do not apply: reword
    # takes neither, so parse_args refuses both.
    with pytest.raises(SystemExit):
        parse_args(["HEAD", "--type", "fix", "--scope", "reword", "--message", "m", *extra])


@pytest.fixture
def github_branch_prs(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A GitHub clone whose branch lookup is the trust layer's, with its skip records."""
    monkeypatch.setattr(forge_pr_flow, "on_forge", lambda: False)
    monkeypatch.setattr(pr_path, "_here", lambda: (Path("/clone"), "o/r"))
    yield


@pytest.mark.parametrize(
    ("skip", "reason"),
    [
        (
            trust.Skipped(
                "o/r", 9, "pr", "forker", "2026-12-01T10:00:00Z", "head", "cross-repository"
            ),
            "its head is cross-repository",
        ),
        (
            trust.Skipped("o/r", 9, "pr", "rando", "2026-12-01T10:00:00Z", "author", "untrusted"),
            "its author is untrusted",
        ),
    ],
    ids=["fork", "untrusted-author"],
)
def test_reword_refuses_github_branch_with_open_fork_or_untrusted_pr(
    github_branch_prs: None,
    skip: trust.Skipped,
    reason: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The open PR is judged by the trust layer's skip record and its base, never its body.
    monkeypatch.setattr(trust, "prs_for_branch", lambda *_a, **_k: ([], [skip]))
    answer = {"baseRefName": "develop", "state": "OPEN"}
    monkeypatch.setattr(github, "read_json", lambda *_a: answer)
    with (
        patch(f"{_MOD}._rev_parse", side_effect=_SHAS.get),
        patch(f"{_MOD}.pr_path.push_to_open_pr") as path_push,
        patch(f"{_MOD}.git.run") as run,
    ):
        rc = vrg_reword._maybe_push("feature/1-x", no_push=False)
    assert rc == 1
    path_push.assert_not_called()
    run.assert_not_called()
    err = capsys.readouterr().err
    assert "feature/1-x was not pushed" in err
    assert f"PR #9 on o/r is open into develop on feature/1-x and {reason}" in err


def test_reword_on_github_branch_with_fork_pr_into_other_base_pushes_as_today(
    github_branch_prs: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    skip = trust.Skipped(
        "o/r", 9, "pr", "forker", "2026-12-01T10:00:00Z", "head", "cross-repository"
    )
    monkeypatch.setattr(trust, "prs_for_branch", lambda *_a, **_k: ([], [skip]))
    monkeypatch.setattr(github, "read_json", lambda *_a: {"baseRefName": "main", "state": "OPEN"})
    with (
        patch(f"{_MOD}._rev_parse", side_effect=_SHAS.get),
        patch(f"{_MOD}.pr_path.push_to_open_pr") as path_push,
        patch(f"{_MOD}.git.run") as run,
    ):
        rc = vrg_reword._maybe_push("feature/1-x", no_push=False)
    assert rc == 0
    path_push.assert_not_called()
    run.assert_called_once_with("push", "--force-with-lease", "origin", "feature/1-x")


def test_open_pr_lookup_failure_refuses_push(capsys: pytest.CaptureFixture[str]) -> None:
    failure = pr_path.PRPathError("push mode: reading the open PRs on feature/1-x failed: HTTP 502")
    with (
        patch(f"{_MOD}._rev_parse", side_effect=_SHAS.get),
        patch(f"{_MOD}.pr_path.open_develop_pr_url", side_effect=failure),
        patch(f"{_MOD}.pr_path.push_to_open_pr") as path_push,
        patch(f"{_MOD}.git.run") as run,
    ):
        rc = vrg_reword._maybe_push("feature/1-x", no_push=False)
    # Fail closed: a lookup that fails refuses the push, naming the error.
    assert rc == 1
    path_push.assert_not_called()
    run.assert_not_called()
    err = capsys.readouterr().err
    assert "HTTP 502" in err
    assert "feature/1-x was not pushed" in err
    # The PR state is unknown, so both paths are named, each with its condition.
    assert (
        "`vrg-submit-pr --push --force-with-lease` (the branch of an open PR into develop)" in err
    )
    assert "`vrg-git push --force-with-lease origin feature/1-x` (a branch with no open PR)" in err


# --------------------------------------------------------------------------
# rebase failure paths
# --------------------------------------------------------------------------


def test_run_reword_rebase_reports_failure() -> None:
    failed = subprocess.CompletedProcess(args=[], returncode=1)
    with patch(f"{_MOD}.subprocess.run", return_value=failed) as run:
        rc = vrg_reword._run_reword_rebase("deadbeef", "feat(core): x\n")
    assert rc == 1
    # The rebase is driven with the scripted editors via env.
    _, kwargs = run.call_args
    assert kwargs["env"]["GIT_SEQUENCE_EDITOR"].endswith("--seq-edit")
    assert kwargs["env"]["GIT_EDITOR"].endswith("--msg-edit")


def test_main_returns_rebase_failure_before_push() -> None:
    with (
        patch(f"{_MOD}.git.repo_root"),
        patch(f"{_MOD}.freeze.check_worktree", return_value=FreezeCheck(frozen=False)),
        patch(f"{_MOD}._validate", return_value=(0, "fullsha", "feature/1-x")),
        patch(f"{_MOD}._later_commits", return_value=[]),
        patch(f"{_MOD}._run_reword_rebase", return_value=1),
        patch(f"{_MOD}._maybe_push") as push,
    ):
        rc = main(["fullsha", "--type", "feat", "--scope", "core", "--message", "x"])
    assert rc == 1
    push.assert_not_called()


# --------------------------------------------------------------------------
# end-to-end: a real git repo exercising the scripted rebase
# --------------------------------------------------------------------------


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        ("git", *args),
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    return result.stdout.strip()


@pytest.fixture
def reword_repo(tmp_path: Path) -> Iterator[tuple[Path, str]]:
    """A repo with a `develop` base and a feature branch of three commits.

    The target (B) is authored by the current identity (so the own-identity
    guard passes). The *later* commit (C) carries a distinct author and a
    distinct committer, so the test can prove rewording B preserves C's
    author while re-stamping its committer. Returns (repo, sha_of_B).
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "develop")
    _git(repo, "config", "user.name", "Me")
    _git(repo, "config", "user.email", "me@here.com")

    (repo / "base.txt").write_text("base\n")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-q", "-m", "chore(core): base on develop")

    _git(repo, "switch", "-q", "-c", "feature/1-x")

    (repo / "a.txt").write_text("a\n")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "feat(core): commit A")

    (repo / "b.txt").write_text("b\n")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-q", "-m", "feat(core): bad B message")
    sha_b = _git(repo, "rev-parse", "HEAD")

    # Commit C: distinct author and committer, both different from "me".
    c_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Other",
        "GIT_AUTHOR_EMAIL": "other@x.com",
        "GIT_COMMITTER_NAME": "Orig Committer",
        "GIT_COMMITTER_EMAIL": "orig-committer@x.com",
    }
    (repo / "c.txt").write_text("c\n")
    _git(repo, "add", "c.txt")
    _git(repo, "commit", "-q", "-m", "feat(core): commit C", env=c_env)

    yield repo, sha_b


def test_reword_midchain_commit_end_to_end(
    reword_repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, sha_b = reword_repo
    monkeypatch.chdir(repo)

    rc = main(
        [
            sha_b,
            "--type",
            "feat",
            "--scope",
            "core",
            "--message",
            "good B message",
            "--no-push",
        ]
    )
    assert rc == 0

    subjects = _git(repo, "log", "--format=%s", "develop..HEAD").splitlines()
    # Newest first: C, reworded B, A.
    assert subjects == [
        "feat(core): commit C",
        "feat(core): good B message",
        "feat(core): commit A",
    ]

    # The reworded commit carries no AI co-author trailer (#3200).
    b_body = _git(repo, "log", "--format=%B", "-1", "HEAD~1")
    assert "Co-Authored-By" not in b_body

    # Commit C (applied after B) keeps its author but gets a new committer —
    # the design note made observable.
    c_author = _git(repo, "log", "--format=%ae", "-1", "HEAD")
    c_committer = _git(repo, "log", "--format=%ce", "-1", "HEAD")
    assert c_author == "other@x.com"
    assert c_committer == "me@here.com"

    # The original B sha is gone; history was rewritten.
    assert sha_b not in _git(repo, "rev-parse", "HEAD~1")


def test_reword_head_commit_end_to_end(
    reword_repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reword HEAD (no later commits) — exercises the no-note and override paths.

    HEAD here (commit C) is authored by a foreign identity, so the run also
    needs ``--allow-foreign-author`` end-to-end.
    """
    repo, _ = reword_repo
    monkeypatch.chdir(repo)
    head = _git(repo, "rev-parse", "HEAD")

    rc = main(
        [
            head,
            "--type",
            "feat",
            "--scope",
            "core",
            "--message",
            "renamed C",
            "--allow-foreign-author",
            "--no-push",
        ]
    )
    assert rc == 0

    assert _git(repo, "log", "--format=%s", "-1", "HEAD") == "feat(core): renamed C"
    # No AI co-author trailer is stamped (#3200).
    assert "Co-Authored-By" not in _git(repo, "log", "--format=%B", "-1", "HEAD")


def test_reword_refuses_shared_history_end_to_end(
    reword_repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _ = reword_repo
    monkeypatch.chdir(repo)
    base_sha = _git(repo, "rev-parse", "develop")

    rc = main(
        [base_sha, "--type", "chore", "--scope", "core", "--message", "rewrite base", "--no-push"]
    )
    assert rc == 1
    # develop's tip is untouched.
    assert _git(repo, "rev-parse", "develop") == base_sha


@pytest.mark.parametrize("extra", [["--no-push"], []], ids=["no-push", "push"])
def test_reword_refuses_detached_head_end_to_end(
    reword_repo: tuple[Path, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    extra: list[str],
) -> None:
    repo, sha_b = reword_repo
    origin = _publish(repo, tmp_path)
    _git(repo, "checkout", "-q", "--detach")
    monkeypatch.chdir(repo)
    head_before = _git(repo, "rev-parse", "HEAD")
    origin_before = _git(origin, "rev-parse", "feature/1-x")

    rc = main([sha_b, "--type", "feat", "--scope", "core", "--message", "good B message", *extra])

    assert rc == 1
    assert "refusing to reword on a detached HEAD." in capsys.readouterr().err
    # Nothing rewritten locally, nothing pushed, and HEAD is still detached.
    assert _git(repo, "rev-parse", "HEAD") == head_before
    assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"
    assert _git(origin, "rev-parse", "feature/1-x") == origin_before


# --------------------------------------------------------------------------
# post-report-ready freeze (#3772): the same gate vrg-commit and the vrg-git
# push path enforce — a frozen branch is never rewritten or pushed.
# --------------------------------------------------------------------------


def _record_workflow(repo: Path, *, ready: bool) -> None:
    """Write the worktree's PR-workflow state, reported ready or implementing."""
    head = _git(repo, "rev-parse", "HEAD")
    state = engine.init_state(
        issues=["1"],
        branch="feature/1-x",
        base="origin/develop",
        head_sha=head,
        base_sha=_git(repo, "rev-parse", "develop"),
        now="2026-10-28T00:00:00Z",
    )
    if ready:
        state = engine.apply_report_ready(
            state,
            title="t",
            summary="s",
            notes="n",
            linkage="Ref",
            head_sha=head,
            now="2026-10-28T01:00:00Z",
        )
    LocalFileTransport(repo).write(state)
    # The state file is local bookkeeping, never part of the tree.
    (repo / ".git" / "info" / "exclude").write_text(".vergil/\n")


def _publish(repo: Path, tmp_path: Path) -> Path:
    """Give the repo a bare origin carrying develop and the feature branch."""
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(origin))
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-q", "origin", "develop", "feature/1-x")
    _git(repo, "fetch", "-q", "origin")
    return origin


def test_reword_refuses_frozen_branch_end_to_end(
    reword_repo: tuple[Path, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, sha_b = reword_repo
    origin = _publish(repo, tmp_path)
    _record_workflow(repo, ready=True)
    monkeypatch.chdir(repo)
    head_before = _git(repo, "rev-parse", "HEAD")
    origin_before = _git(origin, "rev-parse", "feature/1-x")

    rc = main([sha_b, "--type", "feat", "--scope", "core", "--message", "good B message"])

    assert rc == 1
    err = capsys.readouterr().err
    assert "refusing to reword a commit" in err
    assert "FROZEN" in err
    assert "vrg-pr-workflow unfreeze" in err
    # Nothing rewritten locally, nothing pushed.
    assert _git(repo, "rev-parse", "HEAD") == head_before
    assert _git(origin, "rev-parse", "feature/1-x") == origin_before


def test_reword_works_on_implementing_branch_end_to_end(
    reword_repo: tuple[Path, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, sha_b = reword_repo
    origin = _publish(repo, tmp_path)
    _record_workflow(repo, ready=False)
    monkeypatch.chdir(repo)
    origin_before = _git(origin, "rev-parse", "feature/1-x")
    # A branch with no open PR into develop: the local origin is not GitHub.
    monkeypatch.setattr(pr_path, "open_develop_pr_url", lambda _branch, **_kwargs: None)

    rc = main([sha_b, "--type", "feat", "--scope", "core", "--message", "good B message"])

    assert rc == 0
    assert _git(repo, "log", "--format=%s", "-1", "HEAD~1") == "feat(core): good B message"
    # The rewrite was pushed with --force-with-lease.
    origin_after = _git(origin, "rev-parse", "feature/1-x")
    assert origin_after != origin_before
    assert origin_after == _git(repo, "rev-parse", "HEAD")


def test_main_warns_but_proceeds_on_freeze_read_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        patch(f"{_MOD}.git.repo_root"),
        patch(
            f"{_MOD}.freeze.check_worktree",
            return_value=FreezeCheck(frozen=False, read_error="bad json"),
        ),
        patch(f"{_MOD}._validate", return_value=(1, "", "")) as validate,
    ):
        rc = main(["fullsha", "--type", "feat", "--scope", "core", "--message", "x"])
    assert rc == 1
    validate.assert_called_once()
    err = capsys.readouterr().err
    assert "could not read PR-workflow state (bad json)" in err
    assert "proceeding without a freeze check" in err
