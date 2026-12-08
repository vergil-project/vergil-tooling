from __future__ import annotations

import dataclasses
import subprocess
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.group_rule_stubs import GroupRule
from vergil_tooling.lib import (
    auto_merge,
    finalize_watch,
    github,
    linkage,
    pr_create,
    pr_merge,
    pr_path,
    trust,
)
from vergil_tooling.lib.release_lock.model import LockRecord
from vergil_tooling.lib.release_lock.refs import LockState
from vergil_tooling.lib.update_deps import pr
from vergil_tooling.lib.update_deps.changes import PackageChange
from vergil_tooling.lib.update_deps.context import (
    DepsFailure,
    FailureKind,
    UpdateDepsContext,
    UpdateDepsError,
)
from vergil_tooling.lib.update_deps.failure import failure_summary, tail_output
from vergil_tooling.lib.update_deps.orchestrator import run_update
from vergil_tooling.lib.update_deps.report import HeldBack
from vergil_tooling.lib.update_deps.updater import UpdateResult

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import NoReturn

_MOD = "vergil_tooling.lib.update_deps.pr"


def _ctx() -> UpdateDepsContext:
    ctx = UpdateDepsContext(
        repo="o/r",
        repo_root=Path("/tmp/r"),  # noqa: S108
        version="2.1.243",
        branch="deps/update-2.1.243",
        worktree_path=Path("/tmp/r/.worktrees/deps-update-2.1.243"),  # noqa: S108
    )
    ctx.results = [
        UpdateResult(
            updater="python",
            changed=True,
            summary="uv lock --upgrade",
            commit_message="m",
            held_back=[HeldBack(source="python", name="p", current="1", latest="2")],
        )
    ]
    return ctx


def _failed(kind: FailureKind = "validation") -> DepsFailure:
    return DepsFailure(
        kind=kind,
        message="m",
        output_tail="boom",
        reproduce="vrg-container-run -- vrg-validate",
    )


def test_fix_task_title() -> None:
    assert pr.fix_task_title("2.1.243") == "Fix failed dependency update for 2.1.243"


def test_pr_body_has_updates_and_report_and_no_stale_ref() -> None:
    body = pr.build_pr_body(_ctx())
    assert "**python** — uv lock --upgrade" in body
    assert "## Held back by declared bounds" in body
    assert "| python | p | 1 | 2 |  |" in body
    assert "#1379" not in body
    assert "## Failure" not in body
    assert pr.FIX_TASK_PREFIX not in body


def test_pr_body_lists_package_changes_after_the_unchanged_updated_lines() -> None:
    ctx = _ctx()
    ctx.results[0].packages = [PackageChange("requests", "2.31.0", "2.32.0")]
    body = pr.build_pr_body(ctx)
    # The "## Updated" lines stay as they were; the detail follows in its own section.
    assert "## Updated\n\n- **python** — uv lock --upgrade\n\n## Package changes\n" in body
    assert "- **python** — 1 package\n" in body
    assert "| python | requests | 2.31.0 | 2.32.0 |" in body
    assert body.index("## Package changes") < body.index("## Held back by declared bounds")


def test_pr_body_includes_warnings_and_skips_unchanged() -> None:
    ctx = UpdateDepsContext(repo="o/r", repo_root=Path("/tmp/r"))  # noqa: S108
    ctx.results = [
        UpdateResult(updater="a", changed=False, summary="", commit_message="", warnings=["w1"]),
        UpdateResult(updater="b", changed=True, summary="did b", commit_message="m"),
    ]
    body = pr.build_pr_body(ctx)
    assert "## Warnings" in body
    assert "- w1" in body
    assert "did b" in body
    assert "**a**" not in body
    assert "No dependencies are held back" in body


def test_pr_body_includes_failure_and_fix_task() -> None:
    ctx = _ctx()
    ctx.failure = _failed()
    ctx.fix_issue_url = "https://github.com/o/r/issues/10"
    body = pr.build_pr_body(ctx)
    assert "## Failure: validation" in body
    assert "\nFix task: https://github.com/o/r/issues/10\n" in body


def test_pr_body_stays_under_github_limit() -> None:
    """Review Focus 1: an enormous failure and report still fit GitHub's limit."""
    ctx = _ctx()
    ctx.results[0].held_back = [
        HeldBack(
            source="python",
            name=f"pkg{i}",
            current="1.0.0",
            latest="2.0.0",
            note="pyproject: pkg>=1,<2",
        )
        for i in range(2000)
    ]
    huge = "\n".join("E" * 300 for _ in range(10_000))
    ctx.failure = DepsFailure(
        kind="validation", message="m", output_tail=tail_output(huge), reproduce="r"
    )
    ctx.fix_issue_url = "https://github.com/o/r/issues/10"
    assert len(pr.build_pr_body(ctx)) < 65_536


def test_pr_body_carries_no_closing_line_for_a_typical_context() -> None:
    """The dependency-update PR body never carries a closing line (epic #1672)."""
    assert linkage.closing_lines(pr.build_pr_body(_ctx())) == Counter()


def test_pr_body_escapes_linkage_text_quoted_from_failure_output() -> None:
    """Output quoted into the body that reads as a closing line does not count as one."""
    ctx = _ctx()
    ctx.failure = DepsFailure(
        kind="merge",
        message="The dependency-update PR could not merge.",
        output_tail="Closes #5\n- Fixes #6\nRef #7\nsee #8 in prose",
        reproduce="https://github.com/o/r/pull/1/checks",
    )
    body = pr.build_pr_body(ctx)
    assert linkage.closing_lines(body) == Counter()
    assert "Closes \\#5" in body
    assert "see #8 in prose" in body


def test_prepare_pr_pushes_ensures_label_and_labels_pr(monkeypatch: pytest.MonkeyPatch) -> None:
    runs: list[list[str]] = []
    git_runs: list[tuple[str, ...]] = []
    monkeypatch.setattr(_MOD + ".ensure_labels", lambda repo, names: runs.append([repo, *names]))
    monkeypatch.setattr(_MOD + ".git.run", lambda *a: git_runs.append(a))
    created: dict[str, object] = {}

    def fake_create(**kw: object) -> str:
        created.update(kw)
        created["body"] = Path(str(kw["body_file"])).read_text(encoding="utf-8")
        return "https://github.com/o/r/pull/9"

    monkeypatch.setattr(_MOD + ".github.create_pr", fake_create)
    monkeypatch.setattr(_MOD + ".git.read_output", lambda *a: "h0")
    ctx = _ctx()
    pr.prepare_pr(ctx)
    assert git_runs == [("push", "-u", "origin", "deps/update-2.1.243")]
    assert runs == [["o/r", "dependency-update"]]
    assert created["retry"] is False
    assert created["labels"] == ["dependency-update"]
    assert created["base"] == "develop"
    assert created["title"] == "chore(deps): dependency update for 2.1.243"
    assert "uv lock --upgrade" in str(created["body"])
    assert not Path(str(created["body_file"])).exists()
    assert ctx.pr_url == "https://github.com/o/r/pull/9"


_DEPS_PR = "https://github.com/o/r/pull/9"
_TIMEOUT = github.GitHubAPIError(1, ("gh", "pr", "create"), "", "HTTP 504: Gateway Timeout")
_OPEN_DEPS_PR = trust.PRRef(
    number=9,
    url=_DEPS_PR,
    title="chore(deps): dependency update for 2.1.243",
    head="deps/update-2.1.243",
    head_oid="h0",
    base="develop",
    author_role=trust.Role.AGENTS,
    state="OPEN",
)


def _prepare_with_create(
    monkeypatch: pytest.MonkeyPatch, create_effect: list[object], open_prs: list[object]
) -> tuple[UpdateDepsContext, list[dict[str, object]], list[tuple[str, ...]], list[float]]:
    """Run prepare_pr with gh pr create and the open-PR lookup scripted (#4699)."""
    monkeypatch.setattr(_MOD + ".ensure_labels", lambda _repo, _names: None)
    monkeypatch.setattr(_MOD + ".git.run", lambda *_a: None)
    monkeypatch.setattr(_MOD + ".git.read_output", lambda *_a: "h0")
    creates: list[dict[str, object]] = []
    effects = iter(create_effect)

    def fake_create(**kw: object) -> str:
        creates.append(kw)
        effect = next(effects)
        if isinstance(effect, BaseException):
            raise effect
        return str(effect)

    lookups = iter(open_prs)
    gh_runs: list[tuple[str, ...]] = []
    slept: list[float] = []
    monkeypatch.setattr(_MOD + ".github.create_pr", fake_create)
    monkeypatch.setattr(
        "vergil_tooling.lib.pr_create.open_trusted_prs", lambda *_a, **_kw: next(lookups)
    )
    monkeypatch.setattr(_MOD + ".github.run", lambda *a: gh_runs.append(a))
    monkeypatch.setattr(pr_create.time, "sleep", slept.append)
    ctx = _ctx()
    pr.prepare_pr(ctx)
    return ctx, creates, gh_runs, slept


def test_prepare_pr_adopts_the_pr_a_failed_create_opened_and_labels_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The label is added after the create, so an adopted PR is labelled again."""
    ctx, creates, gh_runs, slept = _prepare_with_create(monkeypatch, [_TIMEOUT], [[_OPEN_DEPS_PR]])
    assert ctx.pr_url == _DEPS_PR
    assert len(creates) == 1
    assert gh_runs == [("pr", "edit", _DEPS_PR, "--add-label", "dependency-update")]
    assert slept == []


def test_prepare_pr_refuses_an_open_pr_it_did_not_open(monkeypatch: pytest.MonkeyPatch) -> None:
    other = dataclasses.replace(_OPEN_DEPS_PR, head_oid="ffff")
    with pytest.raises(UpdateDepsError, match="was not adopted") as exc:
        _prepare_with_create(monkeypatch, [_TIMEOUT], [[other]])
    assert exc.value.phase == "prepare-pr"
    assert _DEPS_PR in str(exc.value)
    assert "its head commit is 'ffff', not 'h0'" in str(exc.value)


def test_prepare_pr_create_that_really_failed_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, creates, gh_runs, slept = _prepare_with_create(monkeypatch, [_TIMEOUT, _DEPS_PR], [[]])
    assert ctx.pr_url == _DEPS_PR
    assert len(creates) == 2
    assert gh_runs == []
    assert len(slept) == 1


def test_prepare_pr_raises_without_branch() -> None:
    ctx = UpdateDepsContext(repo="o/r", repo_root=Path("/tmp/r"))  # noqa: S108
    with pytest.raises(UpdateDepsError, match="No branch"):
        pr.prepare_pr(ctx)


_PR_URL = "https://github.com/o/r/pull/9"
_HEAD = "0123456789abcdef0123456789abcdef01234567"


def _snapshot(labels: tuple[str, ...]) -> finalize_watch.Snapshot:
    return finalize_watch.Snapshot(
        node_id="PR_kw9",
        url=_PR_URL,
        title="chore(deps): dependency update for 2.1.243",
        state="OPEN",
        base="develop",
        head_ref="deps/update-2.1.243",
        head=_HEAD,
        auto_merge_on=False,
        merge_state="BLOCKED",
        rollup=(),
        merge_commit="",
        labels=labels,
    )


class _Path:
    """A stand-in for ``pr_path.arm`` returning *outcome*, recording each call."""

    def __init__(self, outcome: pr_path.ArmOutcome, detail: str = "") -> None:
        self.outcome = outcome
        self.detail = detail
        self.calls: list[tuple[str, Path | None, str | None]] = []
        self.passes: list[str | None] = []

    def __call__(
        self,
        pr_url: str,
        *,
        clone: Path | None = None,
        head: str | None = None,
        holder_pass: str | None = None,
    ) -> pr_path.ArmResult:
        self.calls.append((pr_url, clone, head))
        self.passes.append(holder_pass)
        return pr_path.ArmResult(
            outcome=self.outcome, pr_url=pr_url, head=_HEAD, method="MERGE", detail=self.detail
        )


def _arm_ctx(monkeypatch: pytest.MonkeyPatch) -> UpdateDepsContext:
    monkeypatch.setattr(_MOD + ".git.read_output", lambda *a: _HEAD)  # noqa: ARG005
    # The update never merges its PR itself: GitHub's auto-merge does (spec §5.4).
    monkeypatch.setattr(_MOD + ".pr_merge.wait_and_merge", _never("wait_and_merge"))
    monkeypatch.setattr("vergil_tooling.lib.github.merge", _never("github.merge"))
    # The branch is deleted by finalize, once the worktree holding it is gone (#4952).
    monkeypatch.setattr(_MOD + ".delete_merged_branch", _never("delete_merged_branch"))
    ctx = _ctx()
    ctx.pr_url = _PR_URL
    return ctx


def _never(name: str) -> Callable[..., None]:
    def _fail(*a: object, **k: object) -> None:
        pytest.fail(f"{name} called with {a} {k}")

    return _fail


def _real_path_under(
    monkeypatch: pytest.MonkeyPatch, lock: LockState
) -> tuple[list[str], list[int]]:
    """Run the real ``pr_path.arm`` with *lock* as the release lock, GitHub stubbed.

    Returns the PRs auto-merge was turned on for and the PRs an arming ref
    was created for.
    """
    snap = _snapshot(("dependency-update",))
    read = pr_path._PR(snap=snap, draft=False, repo="o/r", number=9, branch=snap.head_ref)  # noqa: SLF001
    monkeypatch.setattr("vergil_tooling.lib.pr_path._read", lambda url: read)  # noqa: ARG005
    monkeypatch.setattr("vergil_tooling.lib.pr_path._require_clone", lambda clone, pr: None)  # noqa: ARG005
    monkeypatch.setattr("vergil_tooling.lib.pr_path._violations", lambda url: "")  # noqa: ARG005
    monkeypatch.setattr("vergil_tooling.lib.pr_path._gates", lambda pr, branch, clone: "")  # noqa: ARG005
    monkeypatch.setattr("vergil_tooling.lib.release_lock.refs.read_lock", lambda repo: lock)  # noqa: ARG005
    created: list[int] = []

    def _create(repo: str, number: int) -> str:  # noqa: ARG001
        created.append(number)
        return "a" * 40

    monkeypatch.setattr("vergil_tooling.lib.release_lock.arming.create", _create)
    monkeypatch.setattr(
        "vergil_tooling.lib.release_lock.arming.delete",
        lambda repo, n, *, expected: True,  # noqa: ARG005
    )
    enabled: list[str] = []

    def _enable(url: str, *, head: str, method: str) -> auto_merge.AutoMergeResult:  # noqa: ARG001
        enabled.append(url)
        return auto_merge.AutoMergeResult(merged_now=False)

    monkeypatch.setattr("vergil_tooling.lib.auto_merge._enable", _enable)
    return enabled, created


def _held_lock(token: str) -> LockState:
    record = LockRecord(
        holder_identity="maintainer",
        holder_host="laptop",
        version="2.1.243",
        worktree="",
        tracking_issue="o/r#40",
        stage="update-deps",
        health="running",
        broken_stage="",
        started_at="2026-11-27T10:00:00Z",
        heartbeat_at="2026-11-27T10:00:00Z",
        token=token,
    )
    return LockState(sha="c" * 40, record=record, error="")


def test_holder_pass_lets_the_release_deps_pr_arm_under_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The release's own update arms with the holder's pass while its lock is held."""
    token = "t" * 32
    enabled, created = _real_path_under(monkeypatch, _held_lock(token))
    waits: list[str] = []
    monkeypatch.setattr(
        _MOD + ".pr_merge.wait_until_merged",
        lambda url, *, deadline_secs: waits.append(url),  # noqa: ARG005
    )
    ctx = _arm_ctx(monkeypatch)
    pr.arm_and_wait(ctx, holder_pass=token)
    # The holder skips the arming gate's handshake: no arming ref, armed at once.
    assert enabled == [_PR_URL]
    assert created == []
    assert waits == [_PR_URL]
    assert ctx.merged is True
    assert not ctx.held


def test_standalone_update_deps_held_under_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """A standalone vrg-update-deps passes no holder's pass: its PR is held, never armed."""
    enabled, created = _real_path_under(monkeypatch, _held_lock("t" * 32))
    monkeypatch.setattr(_MOD + ".pr_merge.wait_until_merged", _never("wait_until_merged"))
    monkeypatch.setattr(_MOD + ".record_merge_failure", _never("record_merge_failure"))
    ctx = _arm_ctx(monkeypatch)
    pr.arm_and_wait(ctx)
    assert enabled == []
    assert created == [9]
    assert ctx.held == "held for release 2.1.243"
    assert ctx.merged is False


def test_a_stale_holder_pass_is_held_too(monkeypatch: pytest.MonkeyPatch) -> None:
    """A pass that is not the token of the lock as it stands is no pass at all."""
    enabled, _created = _real_path_under(monkeypatch, _held_lock("t" * 32))
    monkeypatch.setattr(_MOD + ".pr_merge.wait_until_merged", _never("wait_until_merged"))
    ctx = _arm_ctx(monkeypatch)
    pr.arm_and_wait(ctx, holder_pass="x" * 32)
    assert enabled == []
    assert ctx.held == "held for release 2.1.243"


def test_run_update_passes_holder_pass_to_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """``run_update(holder_pass=…)`` reaches ``pr_path.arm`` through the merge stage."""
    orchestrator = "vergil_tooling.lib.update_deps.orchestrator"
    state_ctx = _arm_ctx(monkeypatch)
    state_ctx.pr_url = None
    state_ctx.any_changes = True

    def _preflight(*, repo_root: Path, fast_forward: bool) -> UpdateDepsContext:  # noqa: ARG001
        return state_ctx

    monkeypatch.setattr(orchestrator + ".preflight", _preflight)
    monkeypatch.setattr(orchestrator + ".run_updaters_stage", lambda state: None)  # noqa: ARG005
    monkeypatch.setattr(orchestrator + ".validate.run_validation", lambda: None)
    monkeypatch.setattr(
        orchestrator + ".pr.prepare_pr", lambda ctx: setattr(ctx, "pr_url", _PR_URL)
    )
    monkeypatch.setattr(orchestrator + ".finalize_stage", lambda state: None)  # noqa: ARG005
    path = _Path("armed")
    monkeypatch.setattr(_MOD + ".pr_path.arm", path)
    monkeypatch.setattr(
        _MOD + ".pr_merge.wait_until_merged",
        lambda url, *, deadline_secs: None,  # noqa: ARG005
    )
    run_update(repo_root=Path("/tmp/r"), holder_pass="t" * 32)  # noqa: S108
    assert path.passes == ["t" * 32]
    # Standalone vrg-update-deps passes none.
    path.passes.clear()
    state_ctx.pr_url = None
    run_update(repo_root=Path("/tmp/r"))  # noqa: S108
    assert path.passes == [None]


def test_deps_pr_armed_with_merge_method(monkeypatch: pytest.MonkeyPatch) -> None:
    """The path works MERGE out from the dependency-update label, pinned to the pushed head."""
    snap = _snapshot(("dependency-update",))
    read = pr_path._PR(snap=snap, draft=False, repo="o/r", number=9, branch=snap.head_ref)  # noqa: SLF001
    monkeypatch.setattr("vergil_tooling.lib.pr_path._read", lambda url: read)  # noqa: ARG005
    monkeypatch.setattr("vergil_tooling.lib.pr_path._require_clone", lambda clone, pr: None)  # noqa: ARG005
    monkeypatch.setattr("vergil_tooling.lib.pr_path._violations", lambda url: "")  # noqa: ARG005
    monkeypatch.setattr("vergil_tooling.lib.pr_path._gates", lambda pr, branch, clone: "")  # noqa: ARG005
    # A free release lock: the arming gate's handshake goes through.
    free = LockState(sha=None, record=None, error="")
    monkeypatch.setattr("vergil_tooling.lib.release_lock.refs.read_lock", lambda repo: free)  # noqa: ARG005
    monkeypatch.setattr("vergil_tooling.lib.release_lock.arming.create", lambda repo, n: "a" * 40)  # noqa: ARG005
    monkeypatch.setattr(
        "vergil_tooling.lib.release_lock.arming.renew",
        lambda repo, n, *, expected: "b" * 40,  # noqa: ARG005
    )
    monkeypatch.setattr(
        "vergil_tooling.lib.release_lock.arming.delete",
        lambda repo, n, *, expected: True,  # noqa: ARG005
    )
    enabled: list[tuple[str, str, str]] = []

    def _enable(url: str, *, head: str, method: str) -> auto_merge.AutoMergeResult:
        enabled.append((url, head, method))
        return auto_merge.AutoMergeResult(merged_now=False)

    monkeypatch.setattr("vergil_tooling.lib.auto_merge._enable", _enable)
    waits: list[str] = []
    monkeypatch.setattr(
        _MOD + ".pr_merge.wait_until_merged",
        lambda url, *, deadline_secs: waits.append(url),  # noqa: ARG005
    )
    ctx = _arm_ctx(monkeypatch)
    pr.arm_and_wait(ctx)
    assert enabled == [(_PR_URL, _HEAD, "MERGE")]
    assert waits == [_PR_URL]
    assert ctx.merged is True


def test_deps_pr_waits_and_never_merges(monkeypatch: pytest.MonkeyPatch) -> None:
    """``armed``: wait until GitHub merges it, with the finalize deadline; no merge call."""
    path = _Path("armed")
    monkeypatch.setattr(_MOD + ".pr_path.arm", path)
    monkeypatch.setenv("VRG_FINALIZE_DEADLINE", "1234")
    waits: list[tuple[str, int]] = []
    monkeypatch.setattr(
        _MOD + ".pr_merge.wait_until_merged",
        lambda url, *, deadline_secs: waits.append((url, deadline_secs)),
    )
    ctx = _arm_ctx(monkeypatch)
    pr.arm_and_wait(ctx)
    assert path.calls == [(_PR_URL, ctx.repo_root, _HEAD)]
    assert waits == [(_PR_URL, 1234)]
    assert ctx.failure is None
    assert ctx.merged is True


def test_deps_pr_merged_by_the_path_returns_without_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_MOD + ".pr_path.arm", _Path("merged"))
    monkeypatch.setattr(_MOD + ".pr_merge.wait_until_merged", _never("wait_until_merged"))
    ctx = _arm_ctx(monkeypatch)
    pr.arm_and_wait(ctx)
    assert ctx.failure is None
    assert ctx.merged is True


def test_deps_pr_refused_recorded_with_reason_no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_MOD + ".pr_path.arm", _Path("refused", "provenance violations found"))
    monkeypatch.setattr(_MOD + ".pr_merge.wait_until_merged", _never("wait_until_merged"))
    recorded: list[str] = []
    monkeypatch.setattr(_MOD + ".record_merge_failure", lambda ctx, msg: recorded.append(msg))
    ctx = _arm_ctx(monkeypatch)
    pr.arm_and_wait(ctx)
    assert recorded == [f"The one PR path refused {_PR_URL}: provenance violations found"]
    # A PR that did not merge keeps its branch for a resume (#4952).
    assert ctx.merged is False


def test_arm_and_wait_held_returns_without_waiting(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A standalone update held by a release: reported, no wait, no merge failure recorded."""
    monkeypatch.setattr(_MOD + ".pr_path.arm", _Path("held", "held for release 2.1.244"))
    monkeypatch.setattr(_MOD + ".pr_merge.wait_until_merged", _never("wait_until_merged"))
    monkeypatch.setattr(_MOD + ".record_merge_failure", _never("record_merge_failure"))
    ctx = _arm_ctx(monkeypatch)
    pr.arm_and_wait(ctx)
    assert ctx.failure is None
    assert ctx.merged is False
    assert ctx.held == "held for release 2.1.244"
    out = capsys.readouterr().out
    assert f"{_PR_URL}: held for release 2.1.244; the release's re-arm sweep arms it" in out


def test_deps_pr_path_error_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def _broken(
        url: str,
        *,
        clone: Path | None = None,
        head: str | None = None,
        holder_pass: str | None = None,
    ) -> NoReturn:  # noqa: ARG001
        msg = f"{url}: reading the PR failed: boom"
        raise pr_path.PRPathError(msg)

    monkeypatch.setattr(_MOD + ".pr_path.arm", _broken)
    ctx = _arm_ctx(monkeypatch)
    with pytest.raises(UpdateDepsError, match="reading the PR failed: boom") as info:
        pr.arm_and_wait(ctx)
    assert info.value.phase == "merge"
    assert ctx.failure is None
    assert ctx.merged is False


def test_deps_pr_bad_deadline_refuses_before_arming(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_MOD + ".pr_path.arm", _never("pr_path.arm"))
    monkeypatch.setenv("VRG_FINALIZE_DEADLINE", "soon")
    ctx = _arm_ctx(monkeypatch)
    with pytest.raises(UpdateDepsError, match="VRG_FINALIZE_DEADLINE"):
        pr.arm_and_wait(ctx)


def test_deps_pr_raises_without_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_MOD + ".pr_path.arm", _never("pr_path.arm"))
    ctx = _arm_ctx(monkeypatch)
    ctx.branch = None
    with pytest.raises(UpdateDepsError, match="No branch"):
        pr.arm_and_wait(ctx)


@pytest.mark.parametrize(
    ("existed", "message"),
    [
        (True, "Deleted merged branch deps/update-2.1.243 on origin."),
        (False, "Branch deps/update-2.1.243 already deleted on origin."),
    ],
)
def test_delete_merged_branch_deletes_on_origin(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], existed: bool, message: str
) -> None:
    """The merged branch is deleted as its own API step, not gh pr merge --delete-branch."""
    endpoints: list[str] = []
    monkeypatch.setattr(
        _MOD + ".github.delete_if_exists", lambda ep: endpoints.append(ep) or existed
    )
    monkeypatch.setattr(_MOD + ".git.ref_exists", lambda ref: False)  # noqa: ARG005
    monkeypatch.setattr(_MOD + ".git.run", lambda *a: pytest.fail(f"git ran: {a}"))
    pr.delete_merged_branch(_ctx())
    assert endpoints == ["repos/o/r/git/refs/heads/deps/update-2.1.243"]
    assert message in capsys.readouterr().out


def test_delete_merged_branch_counts_a_422_missing_reference_as_deleted(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """delete-on-merge got there first: GitHub answers 422 "Reference does not exist"."""

    def _gone(ep: str) -> bool:
        raise github.GitHubAPIError(
            1,
            ("gh", "api", ep, "-X", "DELETE", "-i"),
            output='HTTP/2.0 422 Unprocessable Entity\n\n{"message":"Reference does not exist"}',
            stderr="gh: Reference does not exist (HTTP 422)",
        )

    monkeypatch.setattr(_MOD + ".github.delete_if_exists", _gone)
    monkeypatch.setattr(_MOD + ".git.ref_exists", lambda ref: False)  # noqa: ARG005
    pr.delete_merged_branch(_ctx())
    assert "Branch deps/update-2.1.243 already deleted on origin." in capsys.readouterr().out


def test_delete_merged_branch_other_422_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def _refused(ep: str) -> bool:
        raise github.GitHubAPIError(1, ("gh", "api", ep), stderr="gh: Validation Failed (HTTP 422)")

    monkeypatch.setattr(_MOD + ".github.delete_if_exists", _refused)
    with pytest.raises(UpdateDepsError, match="on origin failed"):
        pr.delete_merged_branch(_ctx())


def test_delete_merged_branch_deletes_a_local_copy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A local branch left by an earlier run is deleted too (#4952)."""
    monkeypatch.setattr(_MOD + ".github.delete_if_exists", lambda ep: True)  # noqa: ARG005
    refs: list[str] = []
    monkeypatch.setattr(_MOD + ".git.ref_exists", lambda ref: refs.append(ref) or True)
    runs: list[tuple[str, ...]] = []
    monkeypatch.setattr(_MOD + ".git.run", lambda *a: runs.append(a))
    pr.delete_merged_branch(_ctx())
    assert refs == ["refs/heads/deps/update-2.1.243"]
    assert runs == [("branch", "-D", "deps/update-2.1.243")]
    assert "Deleted merged branch deps/update-2.1.243 locally." in capsys.readouterr().out


def test_delete_merged_branch_origin_failure_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed deletion on origin is loud and fails the run (#4952)."""

    def _fail(ep: str) -> bool:
        raise subprocess.CalledProcessError(1, ["gh", "api", ep], stderr="HTTP 403")

    monkeypatch.setattr(_MOD + ".github.delete_if_exists", _fail)
    monkeypatch.setattr(_MOD + ".git.run", lambda *a: pytest.fail(f"git ran: {a}"))
    ctx = _ctx()
    ctx.pr_url = "https://x/pr/1"
    with pytest.raises(UpdateDepsError) as excinfo:
        pr.delete_merged_branch(ctx)
    message = str(excinfo.value)
    assert "https://x/pr/1 merged, but deleting its branch deps/update-2.1.243 on origin" in message
    assert "HTTP 403" in message
    assert "git push origin --delete deps/update-2.1.243" in message


def test_delete_merged_branch_local_failure_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_MOD + ".github.delete_if_exists", lambda ep: False)  # noqa: ARG005
    monkeypatch.setattr(_MOD + ".git.ref_exists", lambda ref: True)  # noqa: ARG005

    def _fail(*args: str) -> None:
        raise subprocess.CalledProcessError(1, ["git", *args], stderr="checked out at /wt")

    monkeypatch.setattr(_MOD + ".git.run", _fail)
    ctx = _ctx()
    ctx.landed_pr_url = "https://x/pr/7"
    with pytest.raises(UpdateDepsError) as excinfo:
        pr.delete_merged_branch(ctx)
    message = str(excinfo.value)
    assert "https://x/pr/7 merged, but deleting its local branch deps/update-2.1.243" in message
    assert "checked out at /wt" in message
    assert excinfo.value.command == "git branch -D deps/update-2.1.243"


def test_delete_merged_branch_raises_without_branch() -> None:
    ctx = _ctx()
    ctx.branch = None
    with pytest.raises(UpdateDepsError, match="No branch"):
        pr.delete_merged_branch(ctx)


def test_arm_and_wait_raises_without_pr_url() -> None:
    ctx = _ctx()
    ctx.pr_url = None
    with pytest.raises(UpdateDepsError, match="No PR URL"):
        pr.arm_and_wait(ctx)


def test_arm_and_wait_records_a_failed_wait_instead_of_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _abort(url: str, *, deadline_secs: int) -> NoReturn:  # noqa: ARG001
        msg = "nope"
        raise pr_merge.MergeAbortError(msg)

    recorded: list[str] = []
    monkeypatch.setattr(_MOD + ".pr_path.arm", _Path("armed"))
    monkeypatch.setattr(_MOD + ".pr_merge.wait_until_merged", _abort)
    monkeypatch.setattr(_MOD + ".record_merge_failure", lambda ctx, msg: recorded.append(msg))
    ctx = _arm_ctx(monkeypatch)
    pr.arm_and_wait(ctx)
    assert recorded == ["nope"]
    # A PR that did not merge keeps its branch for a resume (#4952).
    assert ctx.merged is False


def test_record_merge_failure_lists_failed_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_MOD + ".github.failed_check_names", lambda url: ["test / 3.12"])
    edits: list[tuple[str, str]] = []
    monkeypatch.setattr(
        _MOD + ".github.edit_pr_body", lambda url, *, body: edits.append((url, body))
    )
    ctx = _ctx()
    ctx.pr_url = "https://github.com/o/r/pull/9"
    pr.record_merge_failure(ctx, "required checks failed")
    assert ctx.failure is not None
    assert ctx.failure.kind == "merge"
    assert "required checks failed" in ctx.failure.output_tail
    assert "- test / 3.12" in ctx.failure.output_tail
    assert ctx.failure.reproduce == "https://github.com/o/r/pull/9/checks"
    assert edits[0][0] == "https://github.com/o/r/pull/9"
    assert "## Failure: merge" in edits[0][1]


def test_record_merge_failure_without_failed_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_MOD + ".github.failed_check_names", lambda url: [])
    monkeypatch.setattr(_MOD + ".github.edit_pr_body", lambda url, *, body: None)
    ctx = _ctx()
    ctx.pr_url = "https://github.com/o/r/pull/9"
    pr.record_merge_failure(ctx, "merge conflict")
    assert ctx.failure is not None
    assert ctx.failure.output_tail == "merge conflict"


def test_record_merge_failure_raises_without_pr_url() -> None:
    ctx = _ctx()
    with pytest.raises(UpdateDepsError, match="No PR URL"):
        pr.record_merge_failure(ctx, "x")


def test_fix_task_body_explains_branch_and_reproduce() -> None:
    ctx = _ctx()
    ctx.pr_url = "https://github.com/o/r/pull/9"
    ctx.failure = _failed()
    body = pr.build_fix_task_body(ctx)
    assert "https://github.com/o/r/pull/9" in body
    assert "chore/<this issue number>-dep-update-2.1.243" in body
    assert "origin/deps/update-2.1.243" in body
    assert "boom" in body
    assert "`vrg-container-run -- vrg-validate`" in body


def test_fix_task_body_says_release_closes_the_pr_not_github() -> None:
    # Squash-merged fix PRs never mark the deps PR merged (#3286): the next
    # vrg-release preflight closes it once this fix task closes as completed.
    ctx = _ctx()
    ctx.pr_url = "https://github.com/o/r/pull/9"
    ctx.failure = _failed()
    body = " ".join(pr.build_fix_task_body(ctx).split())
    assert "marks the dependency-update PR merged" not in body
    assert "the next `vrg-release` closes the dependency-update PR and the gate clears" in body


def _update_failed(updater: str | None = "hook") -> DepsFailure:
    return DepsFailure(
        kind="update",
        message="hook: exit 3",
        output_tail="hook trace",
        reproduce="./scripts/deps-hook.sh",
        updater=updater,
    )


def test_update_fix_task_body_stands_alone() -> None:
    # No PR exists for an update failure (#3550): the task names the updater,
    # the error and how to reproduce it, and points at develop, not a deps branch.
    ctx = _ctx()
    ctx.failure = _update_failed()
    body = " ".join(pr.build_fix_task_body(ctx).split())
    assert "failed in the `hook` updater, before validation" in body
    assert "no PR was opened" in body
    assert "None" not in body
    assert "origin/deps/update" not in body
    assert "`chore/<this issue number>-dep-update-2.1.243` from `origin/develop`" in body
    assert "re-run `vrg-update-deps --only hook`" in body
    assert "hook: exit 3" in body
    assert "hook trace" in body
    assert "Reproduce on `develop`: `./scripts/deps-hook.sh`" in body


def test_update_fix_task_body_without_updater_name() -> None:
    ctx = _ctx()
    ctx.failure = _update_failed(updater=None)
    body = " ".join(pr.build_fix_task_body(ctx).split())
    assert "failed in an updater, before validation" in body
    assert "re-run `vrg-update-deps` from a clean `develop`" in body


def _no_open_tasks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_MOD + ".github.read_json", lambda *a: [])


def test_file_fix_task_for_update_failure_needs_no_pr(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_open_tasks(monkeypatch)
    bodies: list[str] = []

    def fake_run(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        bodies.append(Path(cmd[cmd.index("--body-file") + 1]).read_text(encoding="utf-8"))
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout="Created https://github.com/o/r/issues/11, linked under epic o/.github#5.\n",
            stderr="",
        )

    def no_edit(url: str, *, body: str) -> NoReturn:  # noqa: ARG001
        msg = "an update failure has no PR body to edit"
        raise AssertionError(msg)

    monkeypatch.setattr(_MOD + ".subprocess.run", fake_run)
    monkeypatch.setattr(_MOD + ".github.edit_pr_body", no_edit)
    ctx = _ctx()
    ctx.failure = _update_failed()
    pr.file_fix_task(ctx)
    assert ctx.fix_issue_url == "https://github.com/o/r/issues/11"
    assert "`hook` updater" in bodies[0]


def test_fix_task_body_requires_failure() -> None:
    with pytest.raises(ValueError, match="without a recorded failure"):
        pr.build_fix_task_body(_ctx())


def test_file_fix_task_creates_adhoc_issue_and_links_pr(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_open_tasks(monkeypatch)
    seen: dict[str, object] = {}
    cmds: list[list[str]] = []

    def fake_run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        cmds.append(list(cmd))
        seen["kw"] = kw
        seen["body"] = Path(cmd[cmd.index("--body-file") + 1]).read_text(encoding="utf-8")
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout="Created https://github.com/o/r/issues/10, linked under epic o/.github#5.\n",
            stderr="",
        )

    monkeypatch.setattr(_MOD + ".subprocess.run", fake_run)
    edits: list[str] = []
    monkeypatch.setattr(_MOD + ".github.edit_pr_body", lambda url, *, body: edits.append(body))
    ctx = _ctx()
    ctx.pr_url = "https://github.com/o/r/pull/9"
    ctx.failure = _failed()
    pr.file_fix_task(ctx)
    [cmd] = cmds
    assert cmd[:5] == ["vrg-issue-create", "--epic", "adhoc", "--repo", "o/r"]
    assert cmd[cmd.index("--title") + 1] == "Fix failed dependency update for 2.1.243"
    assert "origin/deps/update-2.1.243" in str(seen["body"])
    assert not Path(cmd[cmd.index("--body-file") + 1]).exists()
    assert seen["kw"] == {"check": False, "capture_output": True, "text": True}
    assert ctx.fix_issue_url == "https://github.com/o/r/issues/10"
    assert "Fix task: https://github.com/o/r/issues/10" in edits[0]


@pytest.mark.parametrize(
    ("version", "url", "kind"),
    [(None, "u", "validation"), ("2.1.243", None, "validation"), (None, None, "update")],
)
def test_file_fix_task_requires_version_and_pr(
    version: str | None, url: str | None, kind: FailureKind
) -> None:
    ctx = _ctx()
    ctx.version = version
    ctx.pr_url = url
    ctx.failure = _failed(kind)
    with pytest.raises(UpdateDepsError, match="No version or PR"):
        pr.file_fix_task(ctx)


def test_file_fix_task_without_failure_requires_pr() -> None:
    ctx = _ctx()
    with pytest.raises(UpdateDepsError, match="No version or PR"):
        pr.file_fix_task(ctx)


def test_file_fix_task_requires_failure() -> None:
    ctx = _ctx()
    ctx.pr_url = "u"
    with pytest.raises(ValueError, match="without a recorded failure"):
        pr.file_fix_task(ctx)


def test_file_fix_task_fails_loud_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_open_tasks(monkeypatch)
    monkeypatch.setattr(
        _MOD + ".subprocess.run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="no installation"),
    )
    ctx = _ctx()
    ctx.pr_url = "u"
    ctx.failure = _failed()
    with pytest.raises(UpdateDepsError, match="vrg-issue-create failed") as info:
        pr.file_fix_task(ctx)
    assert info.value.detail == "no installation"


def test_file_fix_task_fails_loud_on_unparseable_output(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_open_tasks(monkeypatch)
    monkeypatch.setattr(
        _MOD + ".subprocess.run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr=""),
    )
    ctx = _ctx()
    ctx.pr_url = "u"
    ctx.failure = _failed()
    with pytest.raises(UpdateDepsError, match="could not find the created issue URL"):
        pr.file_fix_task(ctx)


def test_cleanup_worktree_chdir_remove_delete(monkeypatch: pytest.MonkeyPatch) -> None:
    chdirs: list[Path] = []
    removed: list[Path] = []
    runs: list[tuple[str, ...]] = []
    monkeypatch.setattr(_MOD + ".os.chdir", lambda p: chdirs.append(Path(p)))
    monkeypatch.setattr(_MOD + ".remove_worktree", lambda p, **_kw: removed.append(p))
    monkeypatch.setattr(_MOD + ".git.run", lambda *a: runs.append(a))
    ctx = _ctx()
    pr.cleanup_worktree(ctx)
    assert chdirs == [Path("/tmp/r")]  # noqa: S108
    assert removed == [ctx.worktree_path]
    assert ("branch", "-D", "deps/update-2.1.243") in runs


def test_cleanup_worktree_noop_without_path() -> None:
    ctx = UpdateDepsContext(repo="o/r", repo_root=Path("/tmp/r"))  # noqa: S108
    ctx.worktree_path = None
    pr.cleanup_worktree(ctx)  # returns early; no error


def test_cleanup_worktree_skips_branch_delete_when_none(monkeypatch: pytest.MonkeyPatch) -> None:
    removed: list[Path] = []
    runs: list[tuple[str, ...]] = []
    monkeypatch.setattr(_MOD + ".os.chdir", lambda p: None)
    monkeypatch.setattr(_MOD + ".remove_worktree", lambda p, **_kw: removed.append(p))
    monkeypatch.setattr(_MOD + ".git.run", lambda *a: runs.append(a))
    ctx = _ctx()
    ctx.branch = None
    pr.cleanup_worktree(ctx)
    assert removed == [ctx.worktree_path]
    assert runs == []


# The fix-task bodies the trust layer reads, by number; None is an
# untrusted body, reported as skipped. A number not listed is a read the test
# did not expect.
_BODIES: dict[int, str | None] = {}
_OUTSIDER = "drive-by"
_AT = "2026-11-22T00:00:00Z"
_SPAM = "SPAM-MARKER-TEXT see https://example.invalid/x"


def _read_issue(repo: str, number: int) -> trust.IssueContent:
    body = _BODIES[number]
    skipped = (
        ()
        if body is not None
        else (trust.Skipped(repo, number, "issue", _OUTSIDER, _AT, "body", trust.UNTRUSTED),)
    )
    role = None if body is None else trust.Role.AUTOMATION
    return trust.IssueContent(
        body=body,
        body_role=role,
        author_role=role,
        comments=(),
        skipped=skipped,
        created_at="2026-11-01T09:30:00Z",
    )


@pytest.fixture(autouse=True)
def _trusted_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    _BODIES.clear()
    monkeypatch.setattr(_MOD + ".trust.read_issue", _read_issue)


@pytest.fixture(autouse=True)
def _no_group_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole-group rule's closing read answers no closing reference, so an arm passes it."""
    GroupRule().install(monkeypatch)


def _task(number: int, title: str, kind: str) -> dict[str, object]:
    """An open issue as the search lists it; the trust layer reads the same body."""
    body = f"Intro.\n\n## Failure: {kind}\n\nm\n"
    _BODIES[number] = body
    return {
        "number": number,
        "url": f"https://github.com/o/r/issues/{number}",
        "title": title,
        "body": body,
    }


def test_find_open_fix_task_matches_title_and_failure_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    # GitHub search is a broad net: filter for the exact title and the same
    # failure kind, and reuse the oldest match (#3560).
    title = "Fix failed dependency update for 2.1.243"
    calls: list[tuple[str, ...]] = []

    def fake_read_json(*args: str) -> list[object]:
        calls.append(args)
        return [
            _task(30, title, "update"),
            _task(29, "Fix failed dependency update for 2.1.24", "update"),
            _task(28, title, "validation"),
            _task(27, title, "update"),
            "not an issue",
        ]

    monkeypatch.setattr(_MOD + ".github.read_json", fake_read_json)
    found = pr.find_open_fix_task("o/r", "2.1.243", "update")
    assert found == "https://github.com/o/r/issues/27"
    [args] = calls
    assert args[:4] == ("issue", "list", "--repo", "o/r")
    assert args[args.index("--search") + 1] == f'"{title}" in:title'
    assert args[args.index("--state") + 1] == "open"
    assert set(args[args.index("--json") + 1].split(",")) == {"number", "url", "title"}


_TITLE = "Fix failed dependency update for 2.1.243"


def test_fix_task_by_outsider_not_adopted(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An outsider's look-alike fix task is never adopted, and it is reported."""
    rows = [_task(27, _TITLE, "update")]
    _BODIES[27] = None
    rows[0]["body"] = f"{_SPAM}\n\n## Failure: update\n"
    monkeypatch.setattr(_MOD + ".github.read_json", lambda *a: rows)
    assert pr.find_open_fix_task("o/r", "2.1.243", "update") is None
    err = capsys.readouterr().err
    assert err == (
        f"skipped untrusted content: o/r#27 issue {_OUTSIDER} at {_AT} on body (untrusted)\n"
    )
    assert "SPAM-MARKER-TEXT" not in err


def test_older_outsider_fix_task_never_hides_a_trusted_one(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [_task(27, _TITLE, "update"), _task(31, _TITLE, "update")]
    _BODIES[27] = None
    monkeypatch.setattr(_MOD + ".github.read_json", lambda *a: rows)
    assert pr.find_open_fix_task("o/r", "2.1.243", "update") == "https://github.com/o/r/issues/31"


def test_fix_task_judged_from_the_trusted_body(monkeypatch: pytest.MonkeyPatch) -> None:
    """The failure heading is read from the trust layer's body, not the listing's."""
    rows = [_task(27, _TITLE, "update")]
    _BODIES[27] = "Intro.\n\n## Failure: validation\n"
    monkeypatch.setattr(_MOD + ".github.read_json", lambda *a: rows)
    assert pr.find_open_fix_task("o/r", "2.1.243", "update") is None


def test_fix_task_trust_read_failure_files_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_MOD + ".github.read_json", lambda *a: [_task(27, _TITLE, "update")])

    def _fail(*_a: object, **_k: object) -> NoReturn:
        raise trust.TrustReadError("read_issue o/r#27", "the GraphQL call failed")

    monkeypatch.setattr(_MOD + ".trust.read_issue", _fail)
    with pytest.raises(UpdateDepsError, match="Could not read who wrote an open fix task") as info:
        pr.find_open_fix_task("o/r", "2.1.243", "update")
    assert info.value.phase == "fix-task"
    assert "the GraphQL call failed" in (info.value.detail or "")


def test_find_open_fix_task_none_for_other_version_or_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        _MOD + ".github.read_json",
        lambda *a: [
            _task(29, "Fix failed dependency update for 2.1.242", "update"),
            _task(28, "Fix failed dependency update for 2.1.243", "merge"),
        ],
    )
    assert pr.find_open_fix_task("o/r", "2.1.243", "update") is None


def _limited(rows: list[dict[str, object]]) -> Callable[..., list[dict[str, object]]]:
    """A ``gh issue list`` stand-in that returns at most ``--limit`` rows (30 without one)."""

    def fake(*args: str) -> list[dict[str, object]]:
        return rows[: int(args[args.index("--limit") + 1]) if "--limit" in args else 30]

    return fake


def _other_tasks(count: int) -> list[dict[str, object]]:
    title = "Fix failed dependency update for 2.1.24"
    return [_task(100 + i, title, "update") for i in range(count)]


def test_find_open_fix_task_sees_a_task_past_row_30(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [*_other_tasks(30), _task(27, "Fix failed dependency update for 2.1.243", "update")]
    monkeypatch.setattr(_MOD + ".github.read_json", _limited(rows))
    assert pr.find_open_fix_task("o/r", "2.1.243", "update") == "https://github.com/o/r/issues/27"


def test_find_open_fix_task_refuses_a_search_that_may_be_truncated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A matching task past the limit would be filed again, so a full page refuses.
    rows = _other_tasks(pr._FIX_TASK_SEARCH_LIMIT)
    monkeypatch.setattr(_MOD + ".github.read_json", _limited(rows))
    with pytest.raises(UpdateDepsError, match="may be truncated; no fix task was filed"):
        pr.find_open_fix_task("o/r", "2.1.243", "update")


def test_find_open_fix_task_fails_loud_when_lookup_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    # Never guess: a failed lookup must not silently file a possible duplicate.
    def _fail(*args: str) -> NoReturn:
        raise subprocess.CalledProcessError(1, ["gh", *args], stderr="HTTP 502")

    monkeypatch.setattr(_MOD + ".github.read_json", _fail)
    with pytest.raises(UpdateDepsError, match="Could not look for an open fix task") as info:
        pr.find_open_fix_task("o/r", "2.1.243", "update")
    assert "HTTP 502" in (info.value.detail or "")


def test_find_open_fix_task_fails_loud_on_unexpected_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_MOD + ".github.read_json", lambda *a: {"message": "odd"})
    with pytest.raises(UpdateDepsError, match="unexpected JSON"):
        pr.find_open_fix_task("o/r", "2.1.243", "update")


def _no_issue_create(cmd: list[str], **_kw: object) -> NoReturn:
    msg = f"a repeat failure must not file a new fix task: {cmd}"
    raise AssertionError(msg)


def test_file_fix_task_repeat_update_failure_comments_on_open_task(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Re-running at the same version after a transient failure (#3560): the
    # open task gets the new failure as a comment, and the summary links it.
    monkeypatch.setattr(
        _MOD + ".github.read_json",
        lambda *a: [_task(11, "Fix failed dependency update for 2.1.243", "update")],
    )
    comments: list[tuple[str, ...]] = []
    monkeypatch.setattr(_MOD + ".github.run", lambda *a: comments.append(a))
    monkeypatch.setattr(_MOD + ".subprocess.run", _no_issue_create)
    ctx = _ctx()
    ctx.failure = _update_failed()
    pr.file_fix_task(ctx)
    assert ctx.fix_issue_url == "https://github.com/o/r/issues/11"
    [args] = comments
    assert args[:3] == ("issue", "comment", "https://github.com/o/r/issues/11")
    body = args[args.index("--body") + 1]
    assert "failed again" in body
    assert "No PR was opened" in body
    assert "## Failure: update" in body
    assert "hook trace" in body
    assert "Fix task already open" in capsys.readouterr().out
    assert "Fix task: https://github.com/o/r/issues/11." in failure_summary(ctx)


def test_file_fix_task_repeat_validation_failure_links_pr(monkeypatch: pytest.MonkeyPatch) -> None:
    # A validation failure after the earlier PR was closed unmerged: the new
    # PR links the existing task, and the comment names the new PR.
    monkeypatch.setattr(
        _MOD + ".github.read_json",
        lambda *a: [_task(12, "Fix failed dependency update for 2.1.243", "validation")],
    )
    comments: list[tuple[str, ...]] = []
    monkeypatch.setattr(_MOD + ".github.run", lambda *a: comments.append(a))
    monkeypatch.setattr(_MOD + ".subprocess.run", _no_issue_create)
    edits: list[str] = []
    monkeypatch.setattr(_MOD + ".github.edit_pr_body", lambda url, *, body: edits.append(body))
    ctx = _ctx()
    ctx.pr_url = "https://github.com/o/r/pull/40"
    ctx.failure = _failed()
    pr.file_fix_task(ctx)
    assert ctx.fix_issue_url == "https://github.com/o/r/issues/12"
    body = comments[0][comments[0].index("--body") + 1]
    assert "Its PR stays open: https://github.com/o/r/pull/40" in body
    assert "Fix task: https://github.com/o/r/issues/12" in edits[0]


def test_file_fix_task_files_new_task_for_a_different_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        _MOD + ".github.read_json",
        lambda *a: [_task(11, "Fix failed dependency update for 2.1.242", "update")],
    )

    def fake_run(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout="Created https://github.com/o/r/issues/13, linked under epic o/.github#5.\n",
            stderr="",
        )

    monkeypatch.setattr(_MOD + ".subprocess.run", fake_run)
    ctx = _ctx()
    ctx.failure = _update_failed()
    pr.file_fix_task(ctx)
    assert ctx.fix_issue_url == "https://github.com/o/r/issues/13"
