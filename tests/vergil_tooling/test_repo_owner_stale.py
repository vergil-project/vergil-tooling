"""Staleness of a repo ownership: its task or epic closed (spec §5.6, epic #1818).

A failed issue read raises :class:`stale.IssueReadError`; it never means stale.
"""

from __future__ import annotations

import contextlib
import subprocess
from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.repo_owner_stubs import ALPHA, EPIC, OTHER_TASK, TASK, make_run, record
from vergil_tooling.lib import github
from vergil_tooling.lib.repo_owner import stale
from vergil_tooling.lib.repo_owner.refs import OwnerState

if TYPE_CHECKING:
    from pathlib import Path

_SHA = "a" * 40


def _states(tmp_path: Path) -> OwnerState:
    run_ = make_run(tmp_path, "r1")
    return OwnerState(sha=_SHA, record=record((ALPHA,), run_), error="")


def test_absent_is_not_stale() -> None:
    verdict = stale.judge(OwnerState(sha=None, record=None, error=""))
    assert verdict.stale is False


def test_unreadable_is_not_stale_with_reason() -> None:
    verdict = stale.judge(OwnerState(sha=_SHA, record=None, error="unreadable"))
    assert verdict == stale.Staleness(stale=False, reason="unreadable")


def test_stale_when_task_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    states = {TASK: "CLOSED", EPIC: "OPEN"}
    monkeypatch.setattr(stale, "_issue_state", lambda ref: states[ref])
    verdict = stale.judge(_states(tmp_path))
    assert verdict == stale.Staleness(stale=True, reason="task closed")


def test_stale_when_epic_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    states = {TASK: "OPEN", EPIC: "CLOSED"}
    monkeypatch.setattr(stale, "_issue_state", lambda ref: states[ref])
    verdict = stale.judge(_states(tmp_path))
    assert verdict == stale.Staleness(stale=True, reason="epic closed")


def test_open_task_and_epic_is_not_stale(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stale, "_issue_state", lambda ref: "OPEN")
    assert stale.judge(_states(tmp_path)).stale is False


def test_issue_read_failure_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def failing_read(*args: str) -> object:
        del args
        raise subprocess.CalledProcessError(1, ["gh"], output="", stderr="HTTP 502")

    monkeypatch.setattr(github, "read_json", failing_read)
    monkeypatch.setattr(github, "target_org", lambda org: contextlib.nullcontext())
    with pytest.raises(stale.IssueReadError, match="could not read"):
        stale.judge(_states(tmp_path))


def test_other_task_holder_is_judged_on_its_own_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    def state_of(ref: str) -> str:
        seen.append(ref)
        return "OPEN"

    monkeypatch.setattr(stale, "_issue_state", state_of)
    run_ = make_run(tmp_path, "r9")
    held = OwnerState(sha=_SHA, record=record((ALPHA,), run_, task=OTHER_TASK), error="")
    assert stale.judge(held).stale is False
    assert seen == [OTHER_TASK, EPIC]


@pytest.mark.parametrize("reply", [{}, {"state": "WEIRD"}])
def test_unexpected_issue_reply_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: dict[str, object]
) -> None:
    monkeypatch.setattr(github, "read_json", lambda *args: reply)
    monkeypatch.setattr(github, "target_org", lambda org: contextlib.nullcontext())
    with pytest.raises(stale.IssueReadError, match="no OPEN or CLOSED state"):
        stale.judge(_states(tmp_path))


def test_issue_state_reads_the_open_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github, "read_json", lambda *args: {"state": "OPEN"})
    monkeypatch.setattr(github, "target_org", lambda org: contextlib.nullcontext())
    assert stale._issue_state(TASK) == "OPEN"
