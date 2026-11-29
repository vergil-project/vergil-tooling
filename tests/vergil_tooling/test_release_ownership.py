"""Tests for the repo-ownership check a release runs (spec §5.3 of epic #1818)."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

from vergil_tooling.lib.release.context import ReleaseError
from vergil_tooling.lib.release.ownership import OwnershipRefusedError, check
from vergil_tooling.lib.repo_owner.model import OwnerReadError, OwnerRecord, RunIdentity
from vergil_tooling.lib.repo_owner.refs import OwnerState

if TYPE_CHECKING:
    from collections.abc import Iterator

_READ = "vergil_tooling.lib.release.ownership.read_owner"
_REPO = "owner/repo"
_EPIC = "owner/epic-repo#1818"
_TASK = "owner/release-repo#5356"
_SHA = "a" * 40


def _record(epic: str = _EPIC, task: str = _TASK) -> OwnerRecord:
    run = RunIdentity(identity="maintainer", host="laptop", run_dir="/state/run", token="t0k")
    return OwnerRecord(
        epic=epic,
        task=task,
        group=("owner/release-repo", "owner/repo"),
        run=run,
        taken_at="2026-11-29T10:00:00Z",
    )


def _unowned() -> OwnerState:
    return OwnerState(sha=None, record=None, error="")


def _owned(epic: str = _EPIC, task: str = _TASK) -> OwnerState:
    return OwnerState(sha=_SHA, record=_record(epic, task), error="")


def _unreadable() -> OwnerState:
    return OwnerState(sha=_SHA, record=None, error="refs/vergil/repo-owner is unreadable: bad")


@pytest.fixture
def owner_state() -> Iterator[object]:
    """Patch the ownership read; a test sets the state it returns (or the error it raises)."""
    with patch(_READ, return_value=_unowned()) as read:
        yield read


def test_plain_release_unowned_runs(owner_state: MagicMock) -> None:
    check(_REPO, epic=None, task=None)


def test_plain_release_owned_fails_naming_owner(owner_state: MagicMock) -> None:
    owner_state.return_value = _owned()
    with pytest.raises(OwnershipRefusedError, match=_EPIC) as exc:
        check(_REPO, epic=None, task=None)
    assert _TASK in str(exc.value)
    assert "vrg-repo-owner status" in str(exc.value)


def test_unreadable_owner_fails_plain_release(owner_state: MagicMock) -> None:
    owner_state.side_effect = OwnerReadError("the remote could not be reached")
    with pytest.raises(OwnershipRefusedError, match="could not be reached"):
        check(_REPO, epic=None, task=None)


def test_held_but_unreadable_owner_fails_plain_release(owner_state: MagicMock) -> None:
    owner_state.return_value = _unreadable()
    with pytest.raises(OwnershipRefusedError, match="is unreadable: bad"):
        check(_REPO, epic=None, task=None)


def test_unreadable_owner_fails_with_epic(owner_state: MagicMock) -> None:
    owner_state.side_effect = OwnerReadError("the remote could not be reached")
    with pytest.raises(OwnershipRefusedError, match="could not be reached"):
        check(_REPO, epic=_EPIC, task=_TASK)


def test_held_but_unreadable_owner_fails_with_epic(owner_state: MagicMock) -> None:
    owner_state.return_value = _unreadable()
    with pytest.raises(OwnershipRefusedError, match="is unreadable: bad"):
        check(_REPO, epic=_EPIC, task=_TASK)


def test_epic_task_match_runs(owner_state: MagicMock) -> None:
    owner_state.return_value = _owned()
    check(_REPO, epic=_EPIC, task=_TASK)


def test_epic_match_other_task_refused(owner_state: MagicMock) -> None:
    owner_state.return_value = _owned(task="owner/release-repo#9999")
    with pytest.raises(OwnershipRefusedError, match="owner/release-repo#9999") as exc:
        check(_REPO, epic=_EPIC, task=_TASK)
    assert _TASK in str(exc.value)


def test_other_epic_refused(owner_state: MagicMock) -> None:
    owner_state.return_value = _owned(epic="owner/other-epic#7")
    with pytest.raises(OwnershipRefusedError, match="owner/other-epic#7"):
        check(_REPO, epic=_EPIC, task=_TASK)


def test_epic_and_task_given_but_repo_unowned_refused(owner_state: MagicMock) -> None:
    with pytest.raises(OwnershipRefusedError, match="not owned"):
        check(_REPO, epic=_EPIC, task=_TASK)


def test_epic_without_task_raises_value_error(owner_state: MagicMock) -> None:
    with pytest.raises(ValueError, match="together, or neither"):
        check(_REPO, epic=_EPIC, task=None)
    owner_state.assert_not_called()


def test_task_without_epic_raises_value_error(owner_state: MagicMock) -> None:
    with pytest.raises(ValueError, match="together, or neither"):
        check(_REPO, epic=None, task=_TASK)
    owner_state.assert_not_called()


def test_refusals_are_release_errors() -> None:
    assert issubclass(OwnershipRefusedError, ReleaseError)


def test_release_never_writes_owner_refs() -> None:
    states = [
        _unowned(),
        _owned(),
        _unreadable(),
        OwnerState(sha=None, record=None, error=""),
    ]
    with (
        patch("vergil_tooling.lib.repo_owner.refs.take_owner") as take,
        patch("vergil_tooling.lib.repo_owner.refs.delete_owner") as delete,
    ):
        for state in states:
            with patch(_READ, return_value=state):
                for epic, task in ((None, None), (_EPIC, _TASK)):
                    with contextlib.suppress(OwnershipRefusedError):
                        check(_REPO, epic=epic, task=task)
        take.assert_not_called()
        delete.assert_not_called()
