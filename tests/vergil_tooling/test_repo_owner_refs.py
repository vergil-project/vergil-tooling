"""The ownership ref and its history ref (epic vergil-project/.github#1818, spec §5.1).

Exercised against a local bare repository served as ``origin``; see
:mod:`tests.vergil_tooling.release_lock_stubs`.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.release_lock_stubs import REPO, FlakyPush, Origin, make_bare
from vergil_tooling.lib import develop_clone, retry
from vergil_tooling.lib.ref_store import transport
from vergil_tooling.lib.release_lock.model import ReleaseLockError
from vergil_tooling.lib.repo_owner import history, refs
from vergil_tooling.lib.repo_owner.model import (
    OwnerReadError,
    OwnerRecord,
    OwnerWriteError,
    RunIdentity,
    to_json,
)

if TYPE_CHECKING:
    from pathlib import Path

_TOKEN = "a" * 40
_OTHER = "b" * 40


def _record(epic: str = "org/repo#1818", token: str = "r1") -> OwnerRecord:  # noqa: S107
    return OwnerRecord(
        epic=epic,
        task="org/.github#5300",
        group=("org/repo",),
        run=RunIdentity(identity="human", host="mac.local", run_dir="/state/run", token=token),
        taken_at="2026-11-29T10:00:00Z",
    )


@pytest.fixture
def origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Origin:
    """The bare origin the ownership refs are served from: the repo-owner GitHub origin."""
    bare = make_bare(tmp_path, monkeypatch)
    monkeypatch.setattr(develop_clone, "clone_url", lambda repo: str(bare.path))
    return bare


def test_take_owner_create_only_second_returns_none(origin: Origin) -> None:
    first = refs.take_owner(REPO, _record(token="r1"))
    assert first is not None
    assert origin.sha(refs.OWNER_REF) == first
    assert refs.take_owner(REPO, _record(epic="org/other#1", token="r2")) is None
    assert origin.sha(refs.OWNER_REF) == first


def test_delete_owner_reports_each_outcome(origin: Origin) -> None:
    sha = refs.take_owner(REPO, _record())
    assert sha is not None
    # A compare-and-swap mismatch deletes nothing.
    assert refs.delete_owner(REPO, expected=_OTHER) is refs.DeleteOutcome.NOT_APPLIED
    assert origin.sha(refs.OWNER_REF) == sha
    # The ref at the expected sha is deleted.
    assert refs.delete_owner(REPO, expected=sha) is refs.DeleteOutcome.DELETED
    assert origin.sha(refs.OWNER_REF) is None
    # Once gone, a delete finds it absent, whatever it expected, and still leaves it absent.
    assert refs.delete_owner(REPO, expected=sha) is refs.DeleteOutcome.ABSENT
    assert refs.delete_owner(REPO, expected=_OTHER) is refs.DeleteOutcome.ABSENT
    assert origin.sha(refs.OWNER_REF) is None


def test_delete_owner_never_taken_is_absent(origin: Origin) -> None:
    assert origin.sha(refs.OWNER_REF) is None
    assert refs.delete_owner(REPO, expected=_OTHER) is refs.DeleteOutcome.ABSENT
    assert origin.sha(refs.OWNER_REF) is None


def test_delete_owner_ref_vanishing_before_lease_push_is_absent(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Another writer deletes the ref after delete_owner's pre-read and before its lease push.
    # The lease sees it absent and is refused; the re-read then finds it absent, which must be
    # reported as already absent, not as a delete this call made.
    sha = refs.take_owner(REPO, _record())
    assert sha is not None
    real_remote_sha = transport.remote_sha
    vanished: list[str] = []

    def vanish_after_pre_read(where: Path, ref: str, *, read_error: type[Exception]) -> str | None:
        found = real_remote_sha(where, ref, read_error=read_error)
        if not vanished:
            vanished.append(ref)
            origin.git("update-ref", "-d", ref)
        return found

    monkeypatch.setattr(transport, "remote_sha", vanish_after_pre_read)
    assert refs.delete_owner(REPO, expected=sha) is refs.DeleteOutcome.ABSENT
    assert vanished == [refs.OWNER_REF]
    assert origin.sha(refs.OWNER_REF) is None


def test_delete_owner_ref_replaced_before_lease_push_is_not_applied(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Another writer replaces the ref after the pre-read: the lease is refused and the ref is
    # held by someone else, so the delete did not apply.
    sha = refs.take_owner(REPO, _record(token="r1"))
    assert sha is not None
    real_remote_sha = transport.remote_sha
    replaced: list[str] = []

    def replace_after_pre_read(where: Path, ref: str, *, read_error: type[Exception]) -> str | None:
        found = real_remote_sha(where, ref, read_error=read_error)
        if not replaced:
            replaced.append(ref)
            origin.git("update-ref", "-d", ref)
            assert refs.take_owner(REPO, _record(epic="org/other#1", token="r2")) is not None
        return found

    monkeypatch.setattr(transport, "remote_sha", replace_after_pre_read)
    assert refs.delete_owner(REPO, expected=sha) is refs.DeleteOutcome.NOT_APPLIED
    assert origin.sha(refs.OWNER_REF) is not None


def test_read_owner_reports_the_record_it_took(origin: Origin) -> None:
    del origin
    sha = refs.take_owner(REPO, _record())
    state = refs.read_owner(REPO)
    assert state.held
    assert state.sha == sha
    assert state.record == _record()
    assert state.error == ""


def test_read_owner_absent_is_not_held(origin: Origin) -> None:
    del origin
    state = refs.read_owner(REPO)
    assert not state.held
    assert state.record is None


def test_unparseable_owner_ref_reads_as_held(origin: Origin) -> None:
    sha = origin.commit(refs.OWNER_FILE, "{not json")
    origin.set_ref(refs.OWNER_REF, sha)
    state = refs.read_owner(REPO)
    assert state.held
    assert state.record is None
    assert "not valid JSON" in state.error


def test_owner_read_has_no_trusted_author_check(origin: Origin) -> None:
    sha = origin.commit(refs.OWNER_FILE, to_json(_record()), author="Anyone", email="any@x.invalid")
    origin.set_ref(refs.OWNER_REF, sha)
    state = refs.read_owner(REPO)
    assert state.held
    assert state.record == _record()


def test_applied_then_failed_push_reconciled_as_success(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Each push lands and then reports a transient failure: the write still succeeds.
    FlakyPush(monkeypatch, apply=True)
    sha = refs.take_owner(REPO, _record())
    assert sha is not None
    assert origin.sha(refs.OWNER_REF) == sha

    FlakyPush(monkeypatch, apply=True)
    assert refs.delete_owner(REPO, expected=sha) is refs.DeleteOutcome.DELETED
    assert origin.sha(refs.OWNER_REF) is None

    FlakyPush(monkeypatch, apply=True)
    history.append(
        REPO,
        action="take",
        record=to_json(_record()),
        actor="human",
        at="2026-11-29T10:00:00Z",
        reason="",
    )
    assert [entry.action for entry in history.read_history(REPO)] == ["take"]


def test_history_entry_with_a_wrong_typed_field_is_unreadable(origin: Origin) -> None:
    entry = {
        "action": "take",
        "record": to_json(_record()),
        "actor": "human",
        "at": "2026-11-29T10:00:00Z",
        "reason": ["not", "text"],
    }
    origin.set_ref(refs.HISTORY_REF, origin.commit(history.HISTORY_FILE, json.dumps(entry)))
    with pytest.raises(OwnerReadError, match="wrong type"):
        history.read_history(REPO)


def test_owner_errors_not_release_lock_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_bare(tmp_path, monkeypatch)
    missing = str(tmp_path / "no-such-origin.git")
    monkeypatch.setattr(develop_clone, "clone_url", lambda repo: missing)
    monkeypatch.setattr(retry, "compute_delay", lambda attempt: 0.0)

    with pytest.raises(OwnerReadError) as read_failure:
        refs.read_owner(REPO)
    assert not isinstance(read_failure.value, ReleaseLockError)

    with pytest.raises(OwnerWriteError) as write_failure:
        refs.take_owner(REPO, _record())
    assert not isinstance(write_failure.value, ReleaseLockError)
