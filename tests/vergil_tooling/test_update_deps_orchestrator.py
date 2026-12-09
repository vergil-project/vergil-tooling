from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from vergil_tooling.lib.update_deps.context import (
    TAIL_HEADING,
    DepsFailure,
    FailureKind,
    UpdateDepsContext,
    UpdateDepsError,
)
from vergil_tooling.lib.update_deps.orchestrator import (
    DEFAULT_REGISTRY,
    UpdateDepsState,
    build_stages,
    finalize_stage,
    fix_task_stage,
    merge_stage,
    preflight_stage,
    prepare_pr_stage,
    run_update,
    run_updaters_stage,
    status_stage,
    validate_stage,
)
from vergil_tooling.lib.update_deps.report import HeldBack
from vergil_tooling.lib.update_deps.updater import Updater, UpdateResult
from vergil_tooling.lib.update_deps.updaters.cargo import CargoUpdater
from vergil_tooling.lib.update_deps.updaters.npm import NpmUpdater

if TYPE_CHECKING:
    from collections.abc import Callable


class _Changed:
    name = "changed"

    def applies(self, ctx: UpdateDepsContext) -> bool:
        return True

    def apply(self, ctx: UpdateDepsContext) -> UpdateResult:  # noqa: ARG002
        return UpdateResult(
            updater="changed", changed=True, summary="s", commit_message="chore(deps): s"
        )


class _NoChange:
    name = "nochange"

    def applies(self, ctx: UpdateDepsContext) -> bool:
        return True

    def apply(self, ctx: UpdateDepsContext) -> UpdateResult:  # noqa: ARG002
        return UpdateResult(updater="nochange", changed=False, summary="", commit_message="")


_MOD = "vergil_tooling.lib.update_deps.orchestrator"


def _preflight_returning(
    ctx: UpdateDepsContext, calls: list[bool] | None = None
) -> Callable[..., UpdateDepsContext]:
    """A stand-in for preflight returning *ctx*, recording each fast_forward in *calls*."""

    def _preflight(*, repo_root: Path, fast_forward: bool) -> UpdateDepsContext:  # noqa: ARG001
        if calls is not None:
            calls.append(fast_forward)
        return ctx

    return _preflight


def _state() -> tuple[UpdateDepsState, UpdateDepsContext]:
    state = UpdateDepsState(repo_root=Path("/tmp/r"))  # noqa: S108
    ctx = UpdateDepsContext(repo="o/r", repo_root=Path("/tmp/r"))  # noqa: S108
    ctx.branch = "chore/dep-update-20260610"
    ctx.worktree_path = Path("/tmp/r/.worktrees/chore-dep-update-20260610")  # noqa: S108
    state.ctx = ctx
    return state, ctx


def test_default_registry_names() -> None:
    assert [u.name for u in DEFAULT_REGISTRY] == [
        "python",
        "cargo",
        "npm",
        "vergil",
        "images",
        "hook",
    ]


def test_require_ctx_raises_when_missing() -> None:
    state = UpdateDepsState(repo_root=Path("/tmp/r"))  # noqa: S108
    with pytest.raises(UpdateDepsError, match="context missing"):
        run_updaters_stage(state)


def test_preflight_stage_populates_ctx_and_bump(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_ctx = UpdateDepsContext(repo="o/r", repo_root=Path("/tmp/r"))  # noqa: S108
    monkeypatch.setattr(_MOD + ".preflight", _preflight_returning(fake_ctx))
    state = UpdateDepsState(repo_root=Path("/tmp/r"), vergil_bump="v2.2")  # noqa: S108
    preflight_stage(state)
    assert state.ctx is fake_ctx
    assert fake_ctx.vergil_bump == "v2.2"


def test_run_updaters_commits_changed_only(monkeypatch: pytest.MonkeyPatch) -> None:
    runs: list[tuple[str, ...]] = []
    monkeypatch.setattr(_MOD + ".git.run", lambda *a: runs.append(a))
    state, ctx = _state()
    state.registry = [_Changed(), _NoChange()]
    run_updaters_stage(state)
    assert ctx.any_changes is True
    assert ("commit", "-m", "chore(deps): s") in runs
    assert sum(1 for r in runs if r[0] == "commit") == 1


def test_run_updaters_no_changes_sets_flag_false(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_MOD + ".git.run", lambda *a: None)
    state, ctx = _state()
    state.registry = [_NoChange()]
    run_updaters_stage(state)
    assert ctx.any_changes is False


def test_run_updaters_honors_skip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_MOD + ".git.run", lambda *a: None)
    state, ctx = _state()
    state.registry = [_Changed(), _NoChange()]
    state.skip = ["changed"]
    run_updaters_stage(state)
    assert [r.updater for r in ctx.results] == ["nochange"]
    assert ctx.any_changes is False


def test_run_updaters_honors_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_MOD + ".git.run", lambda *a: None)
    state, ctx = _state()
    state.registry = [_Changed(), _NoChange()]
    state.only = ["changed"]
    run_updaters_stage(state)
    assert [r.updater for r in ctx.results] == ["changed"]
    assert ctx.any_changes is True


def test_validate_stage_skips_when_no_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    called = {"ran": False}
    monkeypatch.setattr(_MOD + ".validate.run_validation", lambda: called.update(ran=True))
    state, ctx = _state()
    ctx.any_changes = False
    validate_stage(state)
    assert called["ran"] is False


def test_prepare_pr_stage_runs_only_on_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}
    monkeypatch.setattr(_MOD + ".pr.prepare_pr", lambda ctx: calls.update(n=calls["n"] + 1))  # noqa: ARG005
    state, ctx = _state()
    prepare_pr_stage(state)  # no changes -> skip
    ctx.any_changes = True
    prepare_pr_stage(state)  # changes -> run
    assert calls["n"] == 1


def test_merge_stage_runs_only_on_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}
    monkeypatch.setattr(_MOD + ".pr.arm_and_wait", lambda ctx, **kw: calls.update(n=calls["n"] + 1))  # noqa: ARG005
    state, ctx = _state()
    merge_stage(state)  # no changes -> skip
    ctx.any_changes = True
    merge_stage(state)  # changes -> run
    assert calls["n"] == 1


def test_already_landed_update_is_a_clean_noop(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Preflight found deps/update-<v>'s PR merged (#3330): nothing runs, exit 0."""
    monkeypatch.setattr(_MOD + ".git.run", lambda *a: pytest.fail("git ran"))
    monkeypatch.setattr(_MOD + ".pr.cleanup_worktree", lambda ctx: pytest.fail("cleaned up"))  # noqa: ARG005
    deleted: list[str | None] = []
    monkeypatch.setattr(_MOD + ".pr.delete_merged_branch", lambda ctx: deleted.append(ctx.branch))
    state = UpdateDepsState(repo_root=Path("/tmp/r"))  # noqa: S108
    ctx = UpdateDepsContext(
        repo="o/r",
        repo_root=Path("/tmp/r"),  # noqa: S108
        branch="deps/update-2.1.243",
        version="2.1.243",
        landed_pr_url="https://github.com/o/r/pull/7",
    )
    state.ctx = ctx
    state.registry = [_Changed()]
    for stage in build_stages()[1:]:
        stage.fn(state)
    assert ctx.results == []
    assert ctx.any_changes is False
    assert ctx.failure is None
    out = capsys.readouterr().out
    assert "Dependency update for 2.1.243 already merged: https://github.com/o/r/pull/7" in out
    assert "Held back" not in out
    # The PR is confirmed merged, so its leftover branch is deleted (#4952).
    assert deleted == ["deps/update-2.1.243"]


def test_finalize_removes_worktree_on_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    cleaned = {"done": False}
    monkeypatch.setattr(_MOD + ".pr.cleanup_worktree", lambda ctx: cleaned.update(done=True))  # noqa: ARG005
    state, ctx = _state()
    ctx.any_changes = False
    finalize_stage(state)
    assert cleaned["done"] is True


def test_finalize_removes_worktree_then_deletes_the_merged_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    monkeypatch.setattr(_MOD + ".pr.cleanup_worktree", lambda ctx: order.append("cleanup"))  # noqa: ARG005
    monkeypatch.setattr(_MOD + ".pr.delete_merged_branch", lambda ctx: order.append("delete"))  # noqa: ARG005
    state, ctx = _state()
    ctx.any_changes = True
    ctx.pr_url = "https://x/pr/1"
    ctx.merged = True
    finalize_stage(state)
    assert order == ["cleanup", "delete"]


def test_finalize_reports_a_held_pr_and_keeps_its_branch(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A PR a release holds is not merged: finalize says so and keeps its branch."""
    monkeypatch.setattr(_MOD + ".pr.cleanup_worktree", lambda ctx: None)  # noqa: ARG005
    monkeypatch.setattr(_MOD + ".pr.delete_merged_branch", lambda ctx: pytest.fail("deleted"))  # noqa: ARG005
    state, ctx = _state()
    ctx.any_changes = True
    ctx.pr_url = "https://x/pr/1"
    ctx.held = "held for release 2.1.244"
    finalize_stage(state)
    out = capsys.readouterr().out
    assert (
        "Dependency update https://x/pr/1 is held for release 2.1.244; "
        "the release's re-arm sweep arms it." in out
    )
    assert "Dependency update merged" not in out


@pytest.mark.parametrize("kind", ["validation", "merge"])
def test_finalize_keeps_the_branch_of_a_pr_that_did_not_merge(
    monkeypatch: pytest.MonkeyPatch, kind: FailureKind
) -> None:
    """An unmerged PR's branch stays on origin for a resume (#4952)."""
    monkeypatch.setattr(_MOD + ".pr.cleanup_worktree", lambda ctx: None)  # noqa: ARG005
    monkeypatch.setattr(_MOD + ".pr.delete_merged_branch", lambda ctx: pytest.fail("deleted"))  # noqa: ARG005
    state, ctx = _state()
    ctx.any_changes = True
    ctx.pr_url = "https://x/pr/1"
    ctx.failure = DepsFailure(kind=kind, message="m", output_tail="t", reproduce="r")
    finalize_stage(state)


def test_run_update_raises_when_the_merged_branch_cannot_be_deleted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed deletion fails the update, after the worktree is gone (#4952)."""
    state_ctx = UpdateDepsContext(repo="o/r", repo_root=Path("/tmp/r"))  # noqa: S108
    state_ctx.branch = "deps/update-2.1.243"
    monkeypatch.setattr(_MOD + ".preflight", _preflight_returning(state_ctx))
    monkeypatch.setattr(_MOD + ".git.run", lambda *a: None)
    cleaned: list[bool] = []
    monkeypatch.setattr(_MOD + ".validate.run_validation", lambda: None)
    monkeypatch.setattr(
        _MOD + ".pr.prepare_pr", lambda ctx: setattr(ctx, "pr_url", "https://x/pr/1")
    )
    monkeypatch.setattr(_MOD + ".pr.arm_and_wait", lambda ctx, **kw: setattr(ctx, "merged", True))
    monkeypatch.setattr(_MOD + ".pr.cleanup_worktree", lambda ctx: cleaned.append(True))  # noqa: ARG005

    def _fail(ctx: UpdateDepsContext) -> None:  # noqa: ARG001
        raise UpdateDepsError(phase="finalize", command="gh api", message="could not delete")

    monkeypatch.setattr(_MOD + ".pr.delete_merged_branch", _fail)
    with pytest.raises(UpdateDepsError, match="could not delete"):
        run_update(repo_root=Path("/tmp/r"), registry=[_Changed()])  # noqa: S108
    assert cleaned == [True]


def test_build_stages_names_and_modes() -> None:
    assert [(s.name, s.mode) for s in build_stages()] == [
        ("preflight", "fail_fast"),
        ("update", "fail_fast"),
        ("validate", "fail_fast"),
        ("prepare-pr", "fail_fast"),
        ("merge", "fail_fast"),
        ("fix-task", "fail_fast"),
        ("finalize", "fail_defer"),
        ("status", "fail_defer"),
    ]


class _Boom:
    name = "boom"

    def applies(self, ctx: UpdateDepsContext) -> bool:  # noqa: ARG002
        return True

    def apply(self, ctx: UpdateDepsContext) -> UpdateResult:  # noqa: ARG002
        raise UpdateDepsError(
            phase="update", command="hook-cmd", message="hook failed", detail="trace"
        )


class _ProcBoom:
    name = "procboom"

    def applies(self, ctx: UpdateDepsContext) -> bool:  # noqa: ARG002
        return True

    def apply(self, ctx: UpdateDepsContext) -> UpdateResult:  # noqa: ARG002
        raise subprocess.CalledProcessError(
            1, ("uv", "lock", "--upgrade"), output="resolving", stderr="no solution"
        )


def _failure(kind: FailureKind) -> DepsFailure:
    return DepsFailure(kind=kind, message="m", output_tail="t", reproduce="r")


def test_updater_error_is_recorded_and_stops_updaters(monkeypatch: pytest.MonkeyPatch) -> None:
    runs: list[tuple[str, ...]] = []
    monkeypatch.setattr(_MOD + ".git.run", lambda *a: runs.append(a))
    state, ctx = _state()
    state.registry = [_Changed(), _Boom(), _NoChange()]
    run_updaters_stage(state)
    assert ctx.failure is not None
    assert ctx.failure.kind == "update"
    assert ctx.failure.message == "boom: hook failed"
    assert ctx.failure.output_tail == "trace"
    assert ctx.failure.reproduce == "hook-cmd"
    assert ctx.failure.updater == "boom"
    assert [r.updater for r in ctx.results] == ["changed"]
    assert ctx.any_changes is True
    assert ctx.has_work is False


def test_updater_error_without_detail(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Bare(_Boom):
        def apply(self, ctx: UpdateDepsContext) -> UpdateResult:  # noqa: ARG002
            raise UpdateDepsError(phase="update", command="c", message="bare")

    monkeypatch.setattr(_MOD + ".git.run", lambda *a: None)
    state, ctx = _state()
    state.registry = [_Bare()]
    run_updaters_stage(state)
    assert ctx.failure is not None
    assert ctx.failure.output_tail == ""
    assert ctx.failure.output_heading == TAIL_HEADING


def test_updater_process_error_is_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_MOD + ".git.run", lambda *a: None)
    state, ctx = _state()
    state.registry = [_ProcBoom(), _Changed()]
    run_updaters_stage(state)
    assert ctx.failure is not None
    assert ctx.failure.kind == "update"
    assert ctx.failure.message.startswith("procboom: ")
    assert ctx.failure.output_tail == "resolving\nno solution"
    assert ctx.failure.reproduce == "uv lock --upgrade"
    assert ctx.failure.updater == "procboom"
    assert ctx.results == []


def test_validation_failure_is_recorded_not_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    def _red() -> None:
        raise UpdateDepsError(
            phase="validate",
            command="vrg-container-run -- vrg-validate",
            message="Validation failed.",
            detail="E assert 1 == 2",
            detail_heading="Output of the failing vrg-validate stage (test):",
        )

    monkeypatch.setattr(_MOD + ".validate.run_validation", _red)
    state, ctx = _state()
    ctx.any_changes = True
    validate_stage(state)
    assert ctx.failure is not None
    assert ctx.failure.kind == "validation"
    assert ctx.failure.message == "Validation failed."
    assert "E assert 1 == 2" in ctx.failure.output_tail
    assert ctx.failure.output_heading == "Output of the failing vrg-validate stage (test):"
    assert ctx.failure.reproduce == "vrg-container-run -- vrg-validate"


def test_validation_failure_without_detail(monkeypatch: pytest.MonkeyPatch) -> None:
    def _red() -> None:
        raise UpdateDepsError(phase="validate", command="v", message="Validation failed.")

    monkeypatch.setattr(_MOD + ".validate.run_validation", _red)
    state, ctx = _state()
    ctx.any_changes = True
    validate_stage(state)
    assert ctx.failure is not None
    assert ctx.failure.output_tail == ""
    assert ctx.failure.output_heading == TAIL_HEADING


def test_validate_stage_runs_on_green(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(_MOD + ".validate.run_validation", lambda: calls.append("v"))
    state, ctx = _state()
    ctx.any_changes = True
    validate_stage(state)
    assert calls == ["v"]
    assert ctx.failure is None


def test_validation_failure_still_opens_pr_but_skips_merge(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(_MOD + ".pr.prepare_pr", lambda ctx: calls.append("prepare"))  # noqa: ARG005
    monkeypatch.setattr(_MOD + ".pr.arm_and_wait", lambda ctx, **kw: calls.append("merge"))  # noqa: ARG005
    monkeypatch.setattr(_MOD + ".pr.file_fix_task", lambda ctx: calls.append("fix"))  # noqa: ARG005
    state, ctx = _state()
    ctx.any_changes = True
    ctx.failure = _failure("validation")
    prepare_pr_stage(state)
    merge_stage(state)
    fix_task_stage(state)
    assert calls == ["prepare", "fix"]


def test_merge_failure_files_fix_task(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def _merge(ctx: UpdateDepsContext, **_kw: object) -> None:
        calls.append("merge")
        ctx.failure = _failure("merge")

    monkeypatch.setattr(_MOD + ".pr.arm_and_wait", _merge)
    monkeypatch.setattr(_MOD + ".pr.file_fix_task", lambda ctx: calls.append("fix"))  # noqa: ARG005
    state, ctx = _state()
    ctx.any_changes = True
    merge_stage(state)
    fix_task_stage(state)
    assert calls == ["merge", "fix"]


def test_fix_task_stage_noop_on_success(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(_MOD + ".pr.file_fix_task", lambda ctx: calls.append("fix"))  # noqa: ARG005
    state, ctx = _state()
    ctx.any_changes = True
    fix_task_stage(state)
    assert calls == []


def test_update_failure_opens_no_pr_but_files_a_task(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(_MOD + ".pr.prepare_pr", lambda ctx: calls.append("prepare"))  # noqa: ARG005
    monkeypatch.setattr(_MOD + ".pr.arm_and_wait", lambda ctx, **kw: calls.append("merge"))  # noqa: ARG005
    monkeypatch.setattr(_MOD + ".pr.file_fix_task", lambda ctx: calls.append("fix"))  # noqa: ARG005
    monkeypatch.setattr(_MOD + ".validate.run_validation", lambda: calls.append("validate"))
    state, ctx = _state()
    ctx.any_changes = True
    ctx.failure = _failure("update")
    validate_stage(state)
    prepare_pr_stage(state)
    merge_stage(state)
    fix_task_stage(state)
    # No PR, but the fix task is still filed, so the failure is not silent (#3550).
    assert calls == ["fix"]


def test_finalize_prints_report_on_noop(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(_MOD + ".pr.cleanup_worktree", lambda ctx: None)  # noqa: ARG005
    state, ctx = _state()
    ctx.results = [
        UpdateResult(
            updater="python",
            changed=False,
            summary="",
            commit_message="",
            held_back=[HeldBack(source="python", name="p", current="1", latest="2")],
        )
    ]
    finalize_stage(state)
    out = capsys.readouterr().out
    assert "Held back by declared bounds:" in out
    assert "| python | p | 1 | 2 |" in out
    assert "No updates found" in out


def test_finalize_prints_empty_report(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(_MOD + ".pr.cleanup_worktree", lambda ctx: None)  # noqa: ARG005
    state, _ = _state()
    finalize_stage(state)
    assert "No dependencies are held back" in capsys.readouterr().out


def test_finalize_reports_failure_and_still_cleans_up(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cleaned: list[bool] = []
    monkeypatch.setattr(_MOD + ".pr.cleanup_worktree", lambda ctx: cleaned.append(True))  # noqa: ARG005
    state, ctx = _state()
    ctx.any_changes = True
    ctx.failure = _failure("validation")
    finalize_stage(state)
    out = capsys.readouterr().out
    assert "did not land (validation)" in out
    assert "merged" not in out
    assert cleaned == [True]


def test_status_stage_raises_on_recorded_failure() -> None:
    state, ctx = _state()
    ctx.version = "2.1.243"
    ctx.failure = DepsFailure(kind="update", message="hook failed", output_tail="t", reproduce="r")
    with pytest.raises(UpdateDepsError, match=r"2\.1\.243") as info:
        status_stage(state)
    assert info.value.phase == "status"
    assert info.value.detail == "t"


def test_status_stage_quiet_on_success() -> None:
    state, _ = _state()
    status_stage(state)  # no raise


def test_run_update_runs_stages_in_order_and_always_cleans_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    ctx = UpdateDepsContext(repo="o/r", repo_root=Path("/tmp/r"))  # noqa: S108
    monkeypatch.setattr(_MOD + ".preflight", _preflight_returning(ctx))
    for name in (
        "run_updaters_stage",
        "validate_stage",
        "prepare_pr_stage",
        "merge_stage",
        "fix_task_stage",
    ):
        monkeypatch.setattr(f"{_MOD}.{name}", lambda s, n=name: order.append(n))  # noqa: ARG005
    monkeypatch.setattr(_MOD + ".finalize_stage", lambda s: order.append("finalize"))  # noqa: ARG005
    assert run_update(repo_root=Path("/tmp/r")) is ctx  # noqa: S108
    assert order == [
        "run_updaters_stage",
        "validate_stage",
        "prepare_pr_stage",
        "merge_stage",
        "fix_task_stage",
        "finalize",
    ]


def test_run_update_uses_given_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = UpdateDepsContext(repo="o/r", repo_root=Path("/tmp/r"))  # noqa: S108
    seen: list[list[object]] = []
    monkeypatch.setattr(_MOD + ".preflight", _preflight_returning(ctx))
    monkeypatch.setattr(_MOD + ".run_updaters_stage", lambda s: seen.append(list(s.registry)))
    for name in ("validate_stage", "prepare_pr_stage", "merge_stage", "fix_task_stage"):
        monkeypatch.setattr(f"{_MOD}.{name}", lambda s: None)  # noqa: ARG005
    monkeypatch.setattr(_MOD + ".finalize_stage", lambda s: None)  # noqa: ARG005
    registry: list[Updater] = [_NoChange()]
    run_update(repo_root=Path("/tmp/r"), registry=registry)  # noqa: S108
    assert seen == [registry]
    run_update(repo_root=Path("/tmp/r"))  # noqa: S108
    assert seen[1] == list(DEFAULT_REGISTRY)


def test_run_update_passes_fast_forward_to_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a caller that asks (vrg-release's stage) gets the fast-forwarding preflight."""
    ctx = UpdateDepsContext(repo="o/r", repo_root=Path("/tmp/r"))  # noqa: S108
    calls: list[bool] = []
    monkeypatch.setattr(_MOD + ".preflight", _preflight_returning(ctx, calls))
    for name in (
        "run_updaters_stage",
        "validate_stage",
        "prepare_pr_stage",
        "merge_stage",
        "fix_task_stage",
        "finalize_stage",
    ):
        monkeypatch.setattr(f"{_MOD}.{name}", lambda s: None)  # noqa: ARG005
    run_update(repo_root=Path("/tmp/r"))  # noqa: S108
    run_update(repo_root=Path("/tmp/r"), fast_forward=True)  # noqa: S108
    assert calls == [False, True]


def test_run_update_returns_recorded_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = UpdateDepsContext(repo="o/r", repo_root=Path("/tmp/r"))  # noqa: S108
    monkeypatch.setattr(_MOD + ".preflight", _preflight_returning(ctx))

    def _fail(state: UpdateDepsState) -> None:
        assert state.ctx is not None
        state.ctx.failure = _failure("update")

    filed: list[UpdateDepsContext] = []
    monkeypatch.setattr(_MOD + ".run_updaters_stage", _fail)
    monkeypatch.setattr(_MOD + ".pr.file_fix_task", filed.append)
    monkeypatch.setattr(_MOD + ".pr.cleanup_worktree", lambda c: None)  # noqa: ARG005
    result = run_update(repo_root=Path("/tmp/r"))  # noqa: S108
    assert result.failure is not None
    assert result.failure.kind == "update"
    assert filed == [ctx]


def test_run_update_cleans_up_when_a_stage_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []
    ctx = UpdateDepsContext(repo="o/r", repo_root=Path("/tmp/r"))  # noqa: S108
    monkeypatch.setattr(_MOD + ".preflight", _preflight_returning(ctx))

    def boom(state: UpdateDepsState) -> None:  # noqa: ARG001
        msg = "git commit failed"
        raise RuntimeError(msg)

    monkeypatch.setattr(_MOD + ".run_updaters_stage", boom)
    monkeypatch.setattr(_MOD + ".finalize_stage", lambda s: order.append("finalize"))  # noqa: ARG005
    with pytest.raises(RuntimeError, match="git commit failed"):
        run_update(repo_root=Path("/tmp/r"))  # noqa: S108
    assert order == ["finalize"]


def test_run_update_preflight_error_propagates_without_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cleaned: list[bool] = []

    def _bad(*, repo_root: Path, fast_forward: bool) -> UpdateDepsContext:  # noqa: ARG001
        raise UpdateDepsError(phase="preflight", command="c", message="dirty")

    monkeypatch.setattr(_MOD + ".preflight", _bad)
    monkeypatch.setattr(_MOD + ".finalize_stage", lambda s: cleaned.append(True))  # noqa: ARG005
    with pytest.raises(UpdateDepsError, match="dirty"):
        run_update(repo_root=Path("/tmp/r"))  # noqa: S108
    assert cleaned == []


def test_cargo_in_default_registry() -> None:
    names = [u.name for u in DEFAULT_REGISTRY]
    assert isinstance(DEFAULT_REGISTRY[names.index("cargo")], CargoUpdater)
    # After python, and before the repo hook, which always runs last.
    assert names.index("python") < names.index("cargo") < names.index("hook") == len(names) - 1


class _HeldPython:
    name = "python"

    def applies(self, ctx: UpdateDepsContext) -> bool:  # noqa: ARG002
        return True

    def apply(self, ctx: UpdateDepsContext) -> UpdateResult:  # noqa: ARG002
        return UpdateResult(
            updater="python",
            changed=False,
            summary="",
            commit_message="",
            held_back=[HeldBack(source="python", name="p", current="1", latest="2")],
        )


_CARGO_LOCK = (
    'version = 4\n\n[[package]]\nname = "serde"\nversion = "1.0.0"\n'
    'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
)
_CARGO_METADATA = {
    "workspace_members": ["app"],
    "packages": [
        {
            "id": "app",
            "name": "app",
            "rust_version": None,
            "dependencies": [
                {
                    "name": "serde",
                    "req": "^1",
                    "source": "registry+https://github.com/rust-lang/crates.io-index",
                }
            ],
        }
    ],
}


def _index_down(url: str) -> bytes:
    raise OSError("index unreachable")


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("index", "Sparse index read failed for serde: index unreachable"),
        ("lock", "Cannot read Cargo.lock"),
        ("manifest", "Cannot read Cargo.toml"),
    ],
)
def test_orchestrator_records_cargo_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: str,
    message: str,
) -> None:
    cargo_mod = "vergil_tooling.lib.update_deps.updaters.cargo"
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "app"\nversion = "0.1.0"\n')
    (tmp_path / "Cargo.lock").write_text(_CARGO_LOCK)
    if case == "manifest":
        (tmp_path / "Cargo.toml").write_text("[package\n")

    def update(cmd: list[str], **kw: object) -> int:
        if case == "lock":
            (tmp_path / "Cargo.lock").write_text("[[package]\n")
        return 0

    monkeypatch.setattr(cargo_mod + ".progress.run", update)
    monkeypatch.setattr(cargo_mod + ".git.read_output", lambda *a: " M Cargo.lock")
    monkeypatch.setattr(
        cargo_mod + ".run_captured",
        lambda cmd: subprocess.CompletedProcess(cmd, 0, json.dumps(_CARGO_METADATA), ""),
    )
    monkeypatch.setattr(_MOD + ".git.run", lambda *a: None)
    monkeypatch.setattr(_MOD + ".pr.cleanup_worktree", lambda ctx: None)  # noqa: ARG005
    state = UpdateDepsState(repo_root=tmp_path)
    state.ctx = UpdateDepsContext(repo="o/r", repo_root=tmp_path)
    state.registry = [_HeldPython(), CargoUpdater(fetch=_index_down)]

    run_updaters_stage(state)
    ctx = state.ctx
    assert ctx.failure is not None
    assert ctx.failure.kind == "update"
    assert ctx.failure.updater == "cargo"
    assert message in ctx.failure.message
    assert [r.updater for r in ctx.results] == ["python"]

    finalize_stage(state)
    out = capsys.readouterr().out
    assert "Held back by declared bounds:" in out
    assert "| python | p | 1 | 2 |" in out
    assert "did not land (update)" in out


def test_npm_in_default_registry() -> None:
    names = [u.name for u in DEFAULT_REGISTRY]
    assert isinstance(DEFAULT_REGISTRY[names.index("npm")], NpmUpdater)
    assert names.index("cargo") + 1 == names.index("npm") < names.index("hook")


_NPM_LOCK = json.dumps(
    {
        "lockfileVersion": 3,
        "packages": {"": {"name": "app"}, "node_modules/x": {"version": "1.0.0", "license": "MIT"}},
    }
)


def _npm_outdated(cmd: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
    if "ci" in cmd:
        return subprocess.CompletedProcess(cmd, 0, "", "")
    return subprocess.CompletedProcess(cmd, 1, '{"error": {"summary": "ENOTFOUND"}}', "")


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("outdated", "npm outdated reported an error"),
        ("update", "npm update failed (exit 1)"),
        ("lock", "Cannot read package-lock.json"),
        ("manifest", "Cannot read package.json"),
        ("save", "npm update changed package.json"),
    ],
)
def test_orchestrator_records_npm_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: str,
    message: str,
) -> None:
    npm_mod = "vergil_tooling.lib.update_deps.updaters.npm"
    (tmp_path / "package.json").write_text('{"name": "app"}\n')
    (tmp_path / "package-lock.json").write_text(_NPM_LOCK)
    if case == "manifest":
        (tmp_path / "package.json").write_text("{")

    def update(cmd: list[str], **kw: object) -> int:
        if case == "update":
            raise subprocess.CalledProcessError(1, tuple(cmd), output="", stderr="ETIMEDOUT")
        if case == "lock":
            (tmp_path / "package-lock.json").write_text("{")
        if case == "save":
            (tmp_path / "package.json").write_text('{"name": "app", "x": 1}\n')
        return 0

    monkeypatch.setattr(npm_mod + ".progress.run", update)
    monkeypatch.setattr(_MOD + ".git.run", lambda *a: None)
    monkeypatch.setattr(_MOD + ".pr.cleanup_worktree", lambda ctx: None)  # noqa: ARG005
    state = UpdateDepsState(repo_root=tmp_path)
    state.ctx = UpdateDepsContext(repo="o/r", repo_root=tmp_path)
    state.registry = [_HeldPython(), NpmUpdater(run=_npm_outdated)]

    run_updaters_stage(state)
    ctx = state.ctx
    assert ctx.failure is not None
    assert ctx.failure.kind == "update"
    assert ctx.failure.updater == "npm"
    assert message in ctx.failure.message
    assert [r.updater for r in ctx.results] == ["python"]

    finalize_stage(state)
    out = capsys.readouterr().out
    assert "| python | p | 1 | 2 |" in out
    assert "did not land (update)" in out
