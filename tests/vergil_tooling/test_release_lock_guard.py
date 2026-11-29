"""The unlock path of a release with a tracking issue (spec §5.3 step 2 of epic #1664)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from tests.vergil_tooling.release_stubs import FakeLockOwner
from vergil_tooling.lib.release.context import ReleaseContext, ReleaseError
from vergil_tooling.lib.release.lock_guard import UnlockGuard, rearm, release_lock
from vergil_tooling.lib.release_lock import sweeps
from vergil_tooling.lib.release_lock.holder import LockLost
from vergil_tooling.lib.release_lock.model import RefReadError, RefWriteError
from vergil_tooling.lib.release_lock.refs import LockState

if TYPE_CHECKING:
    from collections.abc import Callable

_MOD = "vergil_tooling.lib.release.lock_guard"
_URL = "https://github.com/owner/repo/pull/"


def _ctx(owner: FakeLockOwner | None) -> ReleaseContext:
    ctx = ReleaseContext(
        repo="owner/repo",
        version="2.1.0",
        repo_root=Path("/tmp/repo"),  # noqa: S108
        version_override=None,
    )
    ctx.lock = owner  # ty: ignore[invalid-assignment]
    return ctx


def test_release_deletes_the_lock_and_drops_the_owner(capsys: pytest.CaptureFixture[str]) -> None:
    owner = FakeLockOwner()
    ctx = _ctx(owner)
    release_lock(ctx, phase="unlock", remedy="retry")
    assert owner.events == [("release",)]
    assert ctx.lock is None
    assert "Released the release lock on owner/repo." in capsys.readouterr().out


def test_a_lost_lock_is_no_longer_the_runs() -> None:
    owner = FakeLockOwner()
    owner.release_error = LockLost(
        "the lock was broken", phase="unlock", cause=None, outside_change=False
    )
    ctx = _ctx(owner)
    with pytest.raises(ReleaseError, match="the lock was broken. retry"):
        release_lock(ctx, phase="unlock", remedy="retry")
    assert ctx.lock is None


def test_no_owner_and_an_unreadable_lock_refuses_naming_it() -> None:
    held = LockState(sha="a" * 40, record=None, error="lock.json is not JSON")
    with (
        patch(_MOD + ".lock_refs.read_lock", return_value=held),
        pytest.raises(ReleaseError, match="could not be read \\(lock.json is not JSON\\)") as info,
    ):
        release_lock(_ctx(None), phase="unlock", remedy="retry")
    message = str(info.value)
    assert "vrg-release --resume 2.1.0" in message
    # Issue #5352: whose an unreadable lock is cannot be known, so the refusal
    # never calls it another release's; it names the read error and the escape hatch.
    assert "not release 2.1.0's own" not in message
    assert "`unlock` will not delete it" in message
    assert 'vrg-release-lock break --reason "<why>"' in message


def test_no_owner_and_a_failed_lock_read_raises() -> None:
    with (
        patch(_MOD + ".lock_refs.read_lock", side_effect=RefReadError("ls-remote failed")),
        pytest.raises(ReleaseError, match="ls-remote failed"),
    ):
        release_lock(_ctx(None), phase="unlock", remedy="retry")


def test_rearm_returns_the_sweep_result(capsys: pytest.CaptureFixture[str]) -> None:
    result = sweeps.RearmResult(armed=[f"{_URL}1"], merged=[], held=[], refused=[])
    with patch(_MOD + ".sweeps.rearm_all", return_value=result) as m_rearm:
        assert rearm(_ctx(None), phase="rearm", remedy="resume") is result
    m_rearm.assert_called_once_with("owner/repo")
    assert f"Re-armed 1 PR(s): {_URL}1" in capsys.readouterr().out


def test_rearm_passes_the_holders_pass_to_the_sweep() -> None:
    """While the lock is held (the rearm stage, before unlock) the sweep carries its token."""
    result = sweeps.RearmResult(armed=[], merged=[], held=[], refused=[])
    with patch(_MOD + ".sweeps.rearm_all", return_value=result) as m_rearm:
        rearm(_ctx(None), phase="rearm", remedy="resume", holder_pass="held-token")
    m_rearm.assert_called_once_with("owner/repo", holder_pass="held-token")


def test_rearm_that_could_not_offer_some_prs_names_them_and_the_rest() -> None:
    rest = sweeps.RearmResult(armed=[f"{_URL}1"], merged=[], held=[f"{_URL}2"], refused=[])
    failure = sweeps.RearmSweepError(rest, [(f"{_URL}3", "reading the PR failed")])
    with (
        patch(_MOD + ".sweeps.rearm_all", side_effect=failure),
        pytest.raises(ReleaseError) as info,
    ):
        rearm(_ctx(None), phase="rearm", remedy="Run vrg-release --resume 2.1.0.")
    message = str(info.value)
    assert f"{_URL}3: reading the PR failed" in message
    assert "still disarmed" in message
    assert "Run vrg-release --resume 2.1.0." in message
    assert f"Not re-armed (held): {_URL}2" in message


# --- the early-exit unlock path (UnlockGuard.unlock) ----------------------------


def _disarmed_guard(owner: FakeLockOwner) -> UnlockGuard:
    """A guard armed on *owner*'s lock, whose disarm sweep has started."""
    guard = UnlockGuard()
    guard.arm("owner/repo", owner)  # ty: ignore[invalid-argument-type]
    guard.disarm_started()
    return guard


def _sweep_into(owner: FakeLockOwner, *, error: Exception | None = None) -> Callable[..., object]:
    """A re-arm sweep that logs itself into *owner*'s events, to show its order."""

    def sweep(repo: str, *, holder_pass: str | None = None) -> sweeps.RearmResult:
        owner.events.append(("rearm", repo, holder_pass))
        if error is not None:
            raise error
        return sweeps.RearmResult(armed=[f"{_URL}1"], merged=[], held=[], refused=[])

    return sweep


def test_unlock_sweeps_with_the_token_before_releasing_the_lock() -> None:
    owner = FakeLockOwner()
    guard = _disarmed_guard(owner)
    with patch(_MOD + ".sweeps.rearm_all", side_effect=_sweep_into(owner)):
        guard.unlock(RuntimeError("worktree add crashed"))
    # The sweep runs while the lock is still held, with its token as the pass,
    # and the release comes after it.
    assert owner.events == [("rearm", "owner/repo", owner.token), ("release",)]
    assert not guard.armed


def test_unlock_without_a_disarm_releases_and_never_sweeps() -> None:
    owner = FakeLockOwner()
    guard = UnlockGuard()
    guard.arm("owner/repo", owner)  # ty: ignore[invalid-argument-type]
    with patch(_MOD + ".sweeps.rearm_all") as m_rearm:
        guard.unlock(RuntimeError("cut failed"))
    m_rearm.assert_not_called()
    assert owner.events == [("release",)]


def test_unlock_sweep_failure_still_releases_and_names_the_cause() -> None:
    owner = FakeLockOwner()
    guard = _disarmed_guard(owner)
    failure = sweeps.SweepError("gh pr list failed")
    with (
        patch(_MOD + ".sweeps.rearm_all", side_effect=_sweep_into(owner, error=failure)),
        pytest.raises(ReleaseError) as info,
    ):
        guard.unlock(RuntimeError("cut failed"))
    message = str(info.value)
    assert "cut failed" in message
    assert "gh pr list failed" in message
    assert "still disarmed" in message
    # The failed sweep does not keep the lock held: the release still happens, after it.
    assert owner.events == [("rearm", "owner/repo", owner.token), ("release",)]
    assert info.value.__cause__ is failure


def test_unlock_unexpected_sweep_error_still_releases_the_lock() -> None:
    owner = FakeLockOwner()
    guard = _disarmed_guard(owner)
    with (
        patch(
            _MOD + ".sweeps.rearm_all",
            side_effect=_sweep_into(owner, error=RuntimeError("the listing crashed")),
        ),
        pytest.raises(ReleaseError, match="the listing crashed"),
    ):
        guard.unlock(RuntimeError("cut failed"))
    assert owner.events[-1] == ("release",)


def test_unlock_release_failure_after_a_good_sweep_is_reported(
    capsys: pytest.CaptureFixture[str],
) -> None:
    owner = FakeLockOwner()
    owner.release_error = RefWriteError("push rejected")
    guard = _disarmed_guard(owner)
    with (
        patch(_MOD + ".sweeps.rearm_all", side_effect=_sweep_into(owner)),
        pytest.raises(ReleaseError) as info,
    ):
        guard.unlock(RuntimeError("cut failed"))
    message = str(info.value)
    assert "push rejected" in message
    assert 'vrg-release-lock break --reason "<why>"' in message
    assert "still disarmed" not in message
    assert owner.events == [("rearm", "owner/repo", owner.token), ("release",)]
    assert f"Re-armed 1 PR(s) on owner/repo: {_URL}1" in capsys.readouterr().out


def test_unlock_sweep_and_release_both_failing_names_both() -> None:
    owner = FakeLockOwner()
    owner.release_error = RefWriteError("push rejected")
    guard = _disarmed_guard(owner)
    with (
        patch(
            _MOD + ".sweeps.rearm_all",
            side_effect=_sweep_into(owner, error=sweeps.SweepError("gh pr list failed")),
        ),
        pytest.raises(ReleaseError) as info,
    ):
        guard.unlock(RuntimeError("cut failed"))
    message = str(info.value)
    assert "gh pr list failed" in message
    assert "still disarmed" in message
    assert "push rejected" in message
    assert 'vrg-release-lock break --reason "<why>"' in message
    assert owner.events == [("rearm", "owner/repo", owner.token), ("release",)]
