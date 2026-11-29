"""Declarative stage pipeline for vrg-update-deps.

Validation, merge and updater failures are recorded on the context rather than
raised (spec §5.2): the labelled PR stays open (an updater failure has none),
a fix task is filed, cleanup runs, and the ``status`` stage then surfaces the
failure as a non-zero exit.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from vergil_tooling.lib import git
from vergil_tooling.lib.process_errors import command_text, failure_message
from vergil_tooling.lib.progress import Stage
from vergil_tooling.lib.update_deps import pr, report, validate
from vergil_tooling.lib.update_deps.context import (
    TAIL_HEADING,
    DepsFailure,
    UpdateDepsContext,
    UpdateDepsError,
)
from vergil_tooling.lib.update_deps.failure import (
    combined_output,
    failure_summary,
    tail_output,
)
from vergil_tooling.lib.update_deps.preflight import preflight
from vergil_tooling.lib.update_deps.updater import (
    Updater,
    applicable_updaters,
    select_updaters,
)
from vergil_tooling.lib.update_deps.updaters.cargo import CargoUpdater
from vergil_tooling.lib.update_deps.updaters.images import ImagesUpdater
from vergil_tooling.lib.update_deps.updaters.npm import NpmUpdater
from vergil_tooling.lib.update_deps.updaters.python_uv import PythonUvUpdater
from vergil_tooling.lib.update_deps.updaters.repo_hook import RepoHookUpdater
from vergil_tooling.lib.update_deps.updaters.vergil_eco import VergilUpdater

if TYPE_CHECKING:
    from pathlib import Path

# The repo hook is always last: it sees what the built-in updaters produced (spec §6.2).
DEFAULT_REGISTRY: list[Updater] = [
    PythonUvUpdater(),
    CargoUpdater(),
    NpmUpdater(),
    VergilUpdater(),
    ImagesUpdater(),
    RepoHookUpdater(),
]


@dataclass
class UpdateDepsState:
    """Pipeline state; ``ctx`` is populated by the preflight stage."""

    repo_root: Path
    ctx: UpdateDepsContext | None = None
    registry: list[Updater] = field(default_factory=lambda: list(DEFAULT_REGISTRY))
    only: list[str] | None = None
    skip: list[str] | None = None
    vergil_bump: str | None = None
    # Set only by vrg-release's update-deps stage (see preflight).
    fast_forward: bool = False
    # The release lock's token, set only by vrg-release's update-deps stage:
    # the release's own update arms under its lock (spec §5.3 of epic
    # vergil-project/.github#1664). Standalone vrg-update-deps passes none.
    holder_pass: str | None = None


def _require_ctx(state: UpdateDepsState) -> UpdateDepsContext:
    if state.ctx is None:
        raise UpdateDepsError(
            phase="update",
            command="update_deps",
            message="Pipeline context missing — preflight did not run.",
        )
    return state.ctx


def preflight_stage(state: UpdateDepsState) -> None:
    state.ctx = preflight(repo_root=state.repo_root, fast_forward=state.fast_forward)
    state.ctx.vergil_bump = state.vergil_bump


def run_updaters_stage(state: UpdateDepsState) -> None:
    """Run each applicable updater; record (don't raise) the first failure (spec §5.2).

    A failing updater stops the run: later updaters would build on a half-applied
    tree. Nothing is pushed for an ``update`` failure, so no PR is opened; the
    fix-task stage still files a fix task for it (#3550).
    """
    ctx = _require_ctx(state)
    if ctx.landed_pr_url is not None:
        # The update for this version already merged (#3330): with no updater
        # run there are no changes, so every later stage is a no-op.
        return
    selected = select_updaters(state.registry, only=state.only, skip=state.skip)
    for updater in applicable_updaters(ctx, registry=selected):
        try:
            result = updater.apply(ctx)
        except UpdateDepsError as exc:
            ctx.failure = DepsFailure(
                kind="update",
                message=f"{updater.name}: {exc}",
                output_tail=tail_output(exc.detail or ""),
                reproduce=exc.command,
                updater=updater.name,
            )
            return
        except subprocess.CalledProcessError as exc:
            ctx.failure = DepsFailure(
                kind="update",
                message=f"{updater.name}: {failure_message(exc)}",
                output_tail=tail_output(combined_output(exc)),
                reproduce=command_text(exc.cmd),
                updater=updater.name,
            )
            return
        ctx.results.append(result)
        if result.changed:
            ctx.any_changes = True
            git.run("add", "-A")
            git.run("commit", "-m", result.commit_message)


def validate_stage(state: UpdateDepsState) -> None:
    """Run the single validation; a red result is recorded, and the PR still opens."""
    ctx = _require_ctx(state)
    if not ctx.has_work:
        print("No dependency changes to validate — skipping validation.")
        return
    try:
        validate.run_validation()
    except UpdateDepsError as exc:
        ctx.failure = DepsFailure(
            kind="validation",
            message=str(exc),
            output_tail=tail_output(exc.detail or ""),
            reproduce=exc.command,
            output_heading=exc.detail_heading or TAIL_HEADING,
        )


def prepare_pr_stage(state: UpdateDepsState) -> None:
    """Open the labelled PR whenever there is work, including after a red validation."""
    ctx = _require_ctx(state)
    if ctx.has_work:
        pr.prepare_pr(ctx)


def merge_stage(state: UpdateDepsState) -> None:
    """Arm only a green update through the one PR path; a red one stays open for its fix task."""
    ctx = _require_ctx(state)
    if ctx.has_work and ctx.failure is None:
        pr.arm_and_wait(ctx, holder_pass=state.holder_pass)


def fix_task_stage(state: UpdateDepsState) -> None:
    """File the fix task for any recorded failure.

    A validation or merge failure's task is linked from its open PR; an
    ``update`` failure has no PR, so its task stands on its own (#3550).
    """
    ctx = _require_ctx(state)
    if ctx.failure is not None:
        pr.file_fix_task(ctx)


def finalize_stage(state: UpdateDepsState) -> None:
    """Print the held-back report (spec §7.1), remove the worktree, delete a merged branch.

    The branch is deleted, on origin and locally, only once its PR is
    confirmed merged: by this run's merge, or found already merged by
    preflight on a re-run. A failed deletion raises, so the run fails (#4952).
    """
    ctx = _require_ctx(state)
    if ctx.landed_pr_url is not None:
        print(f"Dependency update for {ctx.version} already merged: {ctx.landed_pr_url}")
        pr.delete_merged_branch(ctx)
        return
    print("Held back by declared bounds:")
    print(report.render_markdown(report.collect(ctx.results)))
    if ctx.failure is not None:
        print(f"Dependency update did not land ({ctx.failure.kind}).")
    elif not ctx.any_changes:
        print("No updates found — removing worktree.")
    elif ctx.held:
        print(f"Dependency update {ctx.pr_url} is {ctx.held}; the release's re-arm sweep arms it.")
    else:
        print(f"Dependency update merged: {ctx.pr_url}")
    pr.cleanup_worktree(ctx)
    if ctx.merged:
        pr.delete_merged_branch(ctx)


def status_stage(state: UpdateDepsState) -> None:
    """Surface a recorded failure as a non-zero exit, after cleanup has run."""
    ctx = _require_ctx(state)
    if ctx.failure is None:
        return
    raise UpdateDepsError(
        phase="status",
        command="vrg-update-deps",
        message=failure_summary(ctx),
        detail=ctx.failure.output_tail,
    )


def build_stages() -> list[Stage]:
    """The vrg-update-deps pipeline, in execution order."""
    return [
        Stage("preflight", preflight_stage, mode="fail_fast"),
        Stage("update", run_updaters_stage, mode="fail_fast"),
        Stage("validate", validate_stage, mode="fail_fast"),
        Stage("prepare-pr", prepare_pr_stage, mode="fail_fast"),
        Stage("merge", merge_stage, mode="fail_fast"),
        Stage("fix-task", fix_task_stage, mode="fail_fast"),
        Stage("finalize", finalize_stage, mode="fail_defer"),
        Stage("status", status_stage, mode="fail_defer"),
    ]


def run_update(
    *,
    repo_root: Path,
    registry: list[Updater] | None = None,
    fast_forward: bool = False,
    holder_pass: str | None = None,
) -> UpdateDepsContext:
    """Run the pipeline as plain calls, for callers already inside a pipeline.

    vrg-release's update-deps stage uses this rather than nesting
    ``progress.run_pipeline``, which holds one module-global session. Cleanup
    always runs once preflight has created the worktree. A recorded failure is
    returned on the context, not raised: the caller decides how to surface it.
    Preflight errors and unexpected exceptions propagate.

    *fast_forward* is passed to preflight: only vrg-release's update-deps stage
    sets it, so a ``develop`` behind ``origin/develop`` is fast-forwarded there
    rather than refused. ``vrg-update-deps`` never does.

    *holder_pass*, the release lock's token, is passed on to
    :func:`pr.arm_and_wait`: only vrg-release's update-deps stage sets it.
    """
    state = UpdateDepsState(repo_root=repo_root, fast_forward=fast_forward, holder_pass=holder_pass)
    if registry is not None:
        state.registry = list(registry)
    preflight_stage(state)
    ctx = _require_ctx(state)
    try:
        for stage_fn in (
            run_updaters_stage,
            validate_stage,
            prepare_pr_stage,
            merge_stage,
            fix_task_stage,
        ):
            stage_fn(state)
    finally:
        finalize_stage(state)
    return ctx
