"""Tests for the forge branch of vrg-pr-await (spec 7.11, vergil-tooling#5951).

A forge PR is waited for on the fake forge (:class:`ForgeFake`) through a real
:class:`ForgejoClient`. The forge branch never reads GitHub or the release lock,
so every GitHub read and the GitHub merge waiter are replaced by a function that
fails the test if a forge PR reaches it.
"""

from __future__ import annotations

import functools
import json
from typing import TYPE_CHECKING, Any

import pytest

from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.bin.vrg_pr_await import (
    EXIT_CANNOT_MERGE,
    EXIT_ERROR,
    EXIT_MERGED,
    main,
    on_forge_branch,
)
from vergil_tooling.lib import finalize_watch, forge_access, forge_pr_flow, github, pr_await
from vergil_tooling.lib.forgejo import pulls
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoClient

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

SLUG = f"{OWNER}/{REPO}"
ORIGIN = "http://forge.home.arpa:3300/"
HEAD_SHA = "a" * 40
MERGE_SHA = "c" * 40
_REAL_WAIT = pulls.wait_for_merge


def _forbid(name: str) -> Callable[..., object]:
    """A stand-in that fails the test: a forge PR must not reach *name*."""

    def _raise(*_args: object, **_kwargs: object) -> object:
        msg = f"{name} was called for a forge PR; the forge branch must not reach it"
        raise AssertionError(msg)

    return _raise


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[ForgeFake]:
    """This clone is a forge clone of :data:`SLUG`; the forge is the fake, GitHub reads forbidden."""
    with ForgeFake() as forge:
        monkeypatch.setattr(forge_pr_flow, "forge_client", lambda: ForgejoClient(forge.origin, "t"))
        monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: ORIGIN)
        monkeypatch.setattr(forge_pr_flow, "on_forge", lambda: True)
        monkeypatch.setattr(forge_pr_flow, "current_repo", lambda: SLUG)
        monkeypatch.setattr(github, "current_repo", _forbid("github.current_repo"))
        monkeypatch.setattr(finalize_watch, "snapshot", _forbid("finalize_watch.snapshot"))
        monkeypatch.setattr(pr_await, "wait_for_merge", _forbid("pr_await.wait_for_merge"))
        yield forge


class _Clock:
    """A fake clock: ``sleep`` moves it on, after *on_sleep* runs (a test merges a PR there)."""

    def __init__(self, on_sleep: Callable[[], None] | None = None) -> None:
        self.now = 0.0
        self.slept: list[float] = []
        self._on_sleep = on_sleep

    def monotonic(self) -> float:
        return self.now

    def sleep(self, secs: float) -> None:
        self.slept.append(secs)
        if self._on_sleep is not None:
            self._on_sleep()
        self.now += secs


def _clock(monkeypatch: pytest.MonkeyPatch, on_sleep: Callable[[], None] | None = None) -> _Clock:
    """Run the forge wait on a fake clock, so no test sleeps for real."""
    clock = _Clock(on_sleep)
    monkeypatch.setattr(
        pulls,
        "wait_for_merge",
        functools.partial(_REAL_WAIT, sleep=clock.sleep, monotonic=clock.monotonic),
    )
    return clock


def _url(fake: ForgeFake, number: int) -> str:
    """The URL the forge branch reports PR *number* by: the forge the client reads."""
    return f"{fake.origin}{SLUG}/pulls/{number}"


def _pr_arg(number: int) -> str:
    """PR *number* as a forge PR URL on the configured forge (:data:`ORIGIN`)."""
    return f"{ORIGIN}{SLUG}/pulls/{number}"


def _merged_pr(fake: ForgeFake, number: int = 7) -> None:
    fake.add_pull(
        number,
        head=f"feature/{number}-a",
        head_sha=HEAD_SHA,
        state="closed",
        merged=True,
        merge_sha=MERGE_SHA,
    )


def _json(out: str) -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(out)
    return payload


def _github_result(*_args: object, **_kwargs: object) -> pr_await.AwaitResult:
    return pr_await.AwaitResult(
        pr="https://github.com/o/r/pull/7",
        reason=None,
        detail="",
        head_sha="abc",
        merge_state_status="UNKNOWN",
        merge_commit="def",
    )


# -- the branch -----------------------------------------------------------------


def test_a_forge_url_takes_the_forge_branch_on_a_github_clone(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(forge_pr_flow, "on_forge", lambda: False)
    _merged_pr(fake)
    assert main([_pr_arg(7)]) == EXIT_MERGED


def test_a_bare_number_on_a_forge_clone_is_in_its_repo(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    _merged_pr(fake)
    assert main(["7"]) == EXIT_MERGED
    assert _json(capsys.readouterr().out)["pr"] == _url(fake, 7)
    assert fake.calls("GET")[-1][1] == f"/api/v1/repos/{SLUG}/pulls/7"


def test_a_bare_number_on_a_github_clone_keeps_the_github_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(forge_pr_flow, "on_forge", lambda: False)
    monkeypatch.setattr(pr_await, "wait_for_merge", _github_result)
    assert main(["7"]) == EXIT_MERGED


def test_a_github_url_on_a_forge_clone_keeps_the_github_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pr_await, "wait_for_merge", _github_result)
    assert main(["https://github.com/o/r/pull/7"]) == EXIT_MERGED


def test_on_forge_branch_is_a_forge_url_or_a_bare_number_on_a_forge_clone(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert on_forge_branch(_pr_arg(7))
    assert on_forge_branch("7")
    monkeypatch.setattr(forge_pr_flow, "on_forge", lambda: False)
    assert not on_forge_branch("7")
    assert not on_forge_branch("https://github.com/o/r/pull/7")


# -- the outcomes ---------------------------------------------------------------


def test_merged_before_the_wait_exits_0_with_the_json(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    _merged_pr(fake)
    assert main([_pr_arg(7)]) == EXIT_MERGED
    captured = capsys.readouterr()
    assert captured.err == ""
    assert _json(captured.out) == {
        "pr": _url(fake, 7),
        "outcome": "merged",
        "reason": None,
        "detail": "",
        "head_sha": HEAD_SHA,
        "merge_commit": MERGE_SHA,
        "merge_state_status": None,
        "failed_checks": [],
        "orphaned_checks": [],
    }


def test_merged_during_the_wait_exits_0_after_one_poll(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_pull(7, head="feature/7-a", head_sha=HEAD_SHA)
    clock = _clock(monkeypatch, on_sleep=lambda: fake.merge_pull(7, merge_sha=MERGE_SHA))
    assert main([_pr_arg(7)]) == EXIT_MERGED
    assert clock.slept == [forge_pr_flow.FORGE_POLL_SECS]
    payload = _json(capsys.readouterr().out)
    assert (payload["outcome"], payload["merge_commit"]) == ("merged", MERGE_SHA)


def test_closed_without_a_merge_exits_1_with_reason_closed(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_pull(7, head="feature/7-a", head_sha=HEAD_SHA, state="closed")
    assert main([_pr_arg(7)]) == EXIT_CANNOT_MERGE
    captured = capsys.readouterr()
    payload = _json(captured.out)
    assert (payload["outcome"], payload["reason"], payload["merge_commit"]) == (
        "cannot_merge",
        "closed",
        None,
    )
    assert "cannot merge (closed): the PR was closed without merging" in captured.err


def test_closed_during_the_wait_exits_1(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_pull(7, head="feature/7-a", head_sha=HEAD_SHA)
    _clock(monkeypatch, on_sleep=lambda: fake.close_pull(7))
    assert main([_pr_arg(7)]) == EXIT_CANNOT_MERGE
    assert _json(capsys.readouterr().out)["reason"] == "closed"


def test_still_open_at_the_deadline_exits_1_timed_out_never_6(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(finalize_watch.DEADLINE_ENV, "30")
    fake.add_pull(7, head="feature/7-a", head_sha=HEAD_SHA)
    clock = _clock(monkeypatch)
    assert main([_pr_arg(7)]) == EXIT_CANNOT_MERGE
    assert clock.slept == [forge_pr_flow.FORGE_POLL_SECS, forge_pr_flow.FORGE_POLL_SECS]
    captured = capsys.readouterr()
    payload = _json(captured.out)
    assert (payload["outcome"], payload["reason"], payload["head_sha"]) == (
        "cannot_merge",
        "timed_out",
        HEAD_SHA,
    )
    assert "30s deadline (VRG_FINALIZE_DEADLINE)" in payload["detail"]
    assert "cannot merge (timed_out)" in captured.err


def test_the_json_keys_are_the_github_paths_keys(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    _merged_pr(fake)
    main([_pr_arg(7)])
    assert set(_json(capsys.readouterr().out)) == set(_github_result().to_output())


def test_a_merged_pr_with_no_merge_commit_is_an_error_exit_2(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_pull(7, head="feature/7-a", head_sha=HEAD_SHA, state="closed", merged=True)
    assert main([_pr_arg(7)]) == EXIT_ERROR
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "merged but names no merge commit" in captured.err


# -- errors ---------------------------------------------------------------------


@pytest.mark.parametrize("value", ["soon", "0", "-5"])
def test_a_malformed_deadline_exits_2_before_any_forge_read(
    fake: ForgeFake,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    value: str,
) -> None:
    monkeypatch.setenv(finalize_watch.DEADLINE_ENV, value)
    monkeypatch.setattr(pulls, "wait_for_merge", _forbid("pulls.wait_for_merge"))
    assert main([_pr_arg(7)]) == EXIT_ERROR
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "VRG_FINALIZE_DEADLINE must be a positive whole number" in captured.err
    assert fake.calls() == []


def test_a_read_error_exits_2_with_the_message_and_no_stdout(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    # PR 7 is not on the forge, so its read is the forge's 404.
    assert main([_pr_arg(7)]) == EXIT_ERROR
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "404" in captured.err


def test_a_missing_forge_credential_exits_2(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_credential() -> ForgejoClient:
        raise ForgeCredentialError("no forge credential at /x/token")

    monkeypatch.setattr(forge_pr_flow, "forge_client", no_credential)
    assert main([_pr_arg(7)]) == EXIT_ERROR
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "no forge credential" in captured.err


def test_a_bare_number_whose_clone_names_no_repo_exits_2(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_repo() -> str:
        raise forge_pr_flow.ForgeFlowError("cannot tell which repo this clone is")

    monkeypatch.setattr(forge_pr_flow, "current_repo", no_repo)
    assert main(["7"]) == EXIT_ERROR
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "cannot tell which repo this clone is" in captured.err


def test_the_removed_flags_are_still_refused_on_a_forge(fake: ForgeFake) -> None:
    with pytest.raises(SystemExit) as exc:
        main([_pr_arg(7), "--since-sha", "x"])
    assert exc.value.code == EXIT_ERROR
