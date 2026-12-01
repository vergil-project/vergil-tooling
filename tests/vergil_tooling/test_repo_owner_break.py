"""Breaking a repo's ownership: ``vrg-repo-owner break`` and ``breaking.break_owner`` (spec §5.2).

The library side runs against local bare origins (:mod:`tests.vergil_tooling.repo_owner_stubs`); the
GitHub comment is recorded, never posted. The CLI side runs through
:func:`vergil_tooling.bin.vrg_repo_owner.main`.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.repo_owner_stubs import (
    ALPHA,
    EPIC,
    OTHER_TASK,
    TASK,
    make_origins,
    make_run,
    record,
)
from vergil_tooling.bin import vrg_repo_owner
from vergil_tooling.lib import github, identity_mode
from vergil_tooling.lib.repo_owner import breaking, clones, history, refs
from vergil_tooling.lib.repo_owner.breaking import BreakError, BreakNotAppliedError
from vergil_tooling.lib.repo_owner.model import OwnerReadError, OwnerWriteError, to_json

if TYPE_CHECKING:
    from pathlib import Path

    from tests.vergil_tooling.release_lock_stubs import Origin

ACTOR = "human on host-a"
REASON = "the owner left the project"


def _as_read(text: str) -> str:
    """The file text as the ref transport reads it: git's output has its trailing newline cut."""
    return text.rstrip("\n")


@pytest.fixture
def posted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Every (task, body) the break posts, recorded instead of sent to GitHub."""
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(breaking, "_comment", lambda task, body: calls.append((task, body)))
    return calls


@pytest.fixture
def human(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(identity_mode, "is_agent", lambda: False)
    monkeypatch.setattr(identity_mode, "any_agent_signal", lambda: False)
    monkeypatch.setattr(identity_mode, "current_mode", lambda: identity_mode.IdentityMode.HUMAN)


def _held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, task: str = TASK
) -> tuple[dict[str, Origin], str]:
    """A bare origin for ALPHA with its ownership taken; the origins and the ref's sha."""
    origins = make_origins(tmp_path, monkeypatch, [ALPHA])
    sha = refs.take_owner(ALPHA, record((ALPHA,), make_run(tmp_path, "r1"), task=task))
    assert sha is not None
    return origins, sha


def _fail_delete(monkeypatch: pytest.MonkeyPatch, detail: str = "the push was refused") -> None:
    def delete(repo: str, *, expected: str) -> refs.DeleteOutcome:
        msg = f"deleting {refs.OWNER_REF} failed: {detail}"
        raise OwnerWriteError(msg)

    monkeypatch.setattr(refs, "delete_owner", delete)


def _read_fails_after_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """The first read of the ownership succeeds; every later one fails."""
    real = refs.read_owner
    calls: list[str] = []

    def read(repo: str) -> refs.OwnerState:
        calls.append(repo)
        if len(calls) > 1:
            msg = "the re-read timed out"
            raise OwnerReadError(msg)
        return real(repo)

    monkeypatch.setattr(refs, "read_owner", read)


def _no_read(monkeypatch: pytest.MonkeyPatch) -> None:
    def read(repo: str) -> refs.OwnerState:
        msg = f"{repo} was read"
        raise AssertionError(msg)

    monkeypatch.setattr(refs, "read_owner", read)


@pytest.mark.parametrize("signal", ["is_agent", "any_agent_signal"])
def test_break_refused_under_agent_signal(
    signal: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(identity_mode, "is_agent", lambda: signal == "is_agent")
    monkeypatch.setattr(identity_mode, "any_agent_signal", lambda: signal == "any_agent_signal")
    _no_read(monkeypatch)

    def no_clone(repo: str, roots: object = None) -> str:
        msg = f"a clone of {repo} was resolved"
        raise AssertionError(msg)

    monkeypatch.setattr(clones, "main_clone", no_clone)

    def no_break(repo: str, **kwargs: str) -> None:
        msg = f"{repo} was broken"
        raise AssertionError(msg)

    monkeypatch.setattr(breaking, "break_owner", no_break)
    rc = vrg_repo_owner.main(["break", "--repo", ALPHA, "--reason", "stuck"])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "human maintainer action" in captured.err


def test_break_records_history_then_comments_then_deletes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origins, _sha = _held(tmp_path, monkeypatch)
    rec_text = _as_read(to_json(record((ALPHA,), make_run(tmp_path, "r1"))))
    events: list[str] = []
    real_delete = refs.delete_owner

    def comment(task: str, body: str) -> None:
        actions = [entry.action for entry in history.read_history(ALPHA)]
        events.append(f"comment {task} after {actions}: {body}")

    def delete(repo: str, *, expected: str) -> refs.DeleteOutcome:
        events.append("delete")
        return real_delete(repo, expected=expected)

    monkeypatch.setattr(breaking, "_comment", comment)
    monkeypatch.setattr(refs, "delete_owner", delete)
    breaking.break_owner(ALPHA, reason="  owner left  ", actor=ACTOR)
    assert events == [
        f"comment {TASK} after ['break']: Ownership of {ALPHA} broken by {ACTOR}: owner left",
        "delete",
    ]
    assert origins[ALPHA].sha(refs.OWNER_REF) is None
    [entry] = history.read_history(ALPHA)
    assert (entry.action, entry.record, entry.actor, entry.reason) == (
        "break",
        rec_text,
        ACTOR,
        "owner left",
    )
    assert entry.at.endswith("Z")


def test_break_unreadable_ref_records_raw_text_no_comment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, posted: list[tuple[str, str]]
) -> None:
    origins = make_origins(tmp_path, monkeypatch, [ALPHA])
    raw = "this is not the ownership record\n"
    origins[ALPHA].set_ref(refs.OWNER_REF, origins[ALPHA].commit(refs.OWNER_FILE, raw))
    breaking.break_owner(ALPHA, reason=REASON, actor=ACTOR)
    assert posted == []
    assert origins[ALPHA].sha(refs.OWNER_REF) is None
    [entry] = history.read_history(ALPHA)
    assert entry.action == "break"
    assert entry.record == _as_read(raw)
    assert entry.reason.startswith(f"{REASON} (the record was unreadable: ")
    assert f"{refs.OWNER_REF} is unreadable" in entry.reason


def test_break_transport_failure_records_not_applied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, posted: list[tuple[str, str]]
) -> None:
    origins, sha = _held(tmp_path, monkeypatch)
    _fail_delete(monkeypatch, "the push was refused")
    with pytest.raises(BreakNotAppliedError, match="did not apply") as exc:
        breaking.break_owner(ALPHA, reason=REASON, actor=ACTOR)
    assert "the push was refused" in str(exc.value)
    assert origins[ALPHA].sha(refs.OWNER_REF) == sha
    entries = history.read_history(ALPHA)
    assert [entry.action for entry in entries] == ["break", "break-not-applied"]
    not_applied = entries[1]
    assert not_applied.record == _as_read(to_json(record((ALPHA,), make_run(tmp_path, "r1"))))
    assert not_applied.actor == ACTOR
    assert "the delete failed" in not_applied.reason
    assert "the push was refused" in not_applied.reason
    assert [task for task, _body in posted] == [TASK, TASK]
    follow_up = posted[1][1]
    assert "did not apply" in follow_up
    assert f"held by epic {EPIC}, task {TASK}" in follow_up


def test_break_not_applied_comment_failure_names_ref_still_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origins, sha = _held(tmp_path, monkeypatch)
    _fail_delete(monkeypatch)
    calls: list[str] = []

    def comment(task: str, body: str) -> None:
        calls.append(body)
        if len(calls) == 2:
            msg = f"commenting on the task {task} failed: gh is down"
            raise BreakError(msg)

    monkeypatch.setattr(breaking, "_comment", comment)
    with pytest.raises(BreakError) as exc:
        breaking.break_owner(ALPHA, reason=REASON, actor=ACTOR)
    assert not isinstance(exc.value, BreakNotAppliedError)
    message = str(exc.value)
    assert f"{refs.OWNER_REF} on {ALPHA} is still held" in message
    assert "gh is down" in message
    assert "already written" in message
    assert origins[ALPHA].sha(refs.OWNER_REF) == sha
    assert [entry.action for entry in history.read_history(ALPHA)] == [
        "break",
        "break-not-applied",
    ]
    assert len(calls) == 2


def test_break_cas_mismatch_deletes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, posted: list[tuple[str, str]]
) -> None:
    origins, _sha = _held(tmp_path, monkeypatch)
    moved = record((ALPHA,), make_run(tmp_path, "r2", host="host-b"), task=OTHER_TASK)
    moved_sha = origins[ALPHA].commit(refs.OWNER_FILE, to_json(moved))
    real_delete = refs.delete_owner

    def race(repo: str, *, expected: str) -> refs.DeleteOutcome:
        # Another writer takes the ref between the read and the delete.
        origins[repo].set_ref(refs.OWNER_REF, moved_sha)
        return real_delete(repo, expected=expected)

    monkeypatch.setattr(refs, "delete_owner", race)
    with pytest.raises(BreakNotAppliedError, match="compare-and-swap mismatch"):
        breaking.break_owner(ALPHA, reason=REASON, actor=ACTOR)
    assert origins[ALPHA].sha(refs.OWNER_REF) == moved_sha
    entries = history.read_history(ALPHA)
    assert [entry.action for entry in entries] == ["break", "break-not-applied"]
    assert entries[1].record == _as_read(to_json(moved))
    assert [task for task, _body in posted] == [TASK, TASK]
    assert f"held by epic {EPIC}, task {OTHER_TASK}" in posted[1][1]


def test_break_requires_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, posted: list[tuple[str, str]]
) -> None:
    origins, sha = _held(tmp_path, monkeypatch)
    _no_read(monkeypatch)
    for reason in ("", "   "):
        with pytest.raises(BreakError, match="non-empty reason"):
            breaking.break_owner(ALPHA, reason=reason, actor=ACTOR)
    assert origins[ALPHA].sha(refs.OWNER_REF) == sha
    assert history.read_history(ALPHA) == []
    assert posted == []


def test_break_absent_ref_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, posted: list[tuple[str, str]]
) -> None:
    origins = make_origins(tmp_path, monkeypatch, [ALPHA])
    with pytest.raises(BreakError, match="nothing to break"):
        breaking.break_owner(ALPHA, reason=REASON, actor=ACTOR)
    assert origins[ALPHA].sha(refs.OWNER_REF) is None
    assert history.read_history(ALPHA) == []
    assert posted == []


def test_break_read_failure_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, posted: list[tuple[str, str]]
) -> None:
    origins, sha = _held(tmp_path, monkeypatch)

    def read(repo: str) -> refs.OwnerState:
        msg = "the ref could not be read"
        raise OwnerReadError(msg)

    monkeypatch.setattr(refs, "read_owner", read)
    with pytest.raises(OwnerReadError, match="could not be read"):
        breaking.break_owner(ALPHA, reason=REASON, actor=ACTOR)
    assert origins[ALPHA].sha(refs.OWNER_REF) == sha
    assert history.read_history(ALPHA) == []
    assert posted == []


def test_break_history_failure_deletes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, posted: list[tuple[str, str]]
) -> None:
    origins, sha = _held(tmp_path, monkeypatch)

    def append(repo: str, **kwargs: str) -> None:
        msg = "the history push was refused"
        raise OwnerWriteError(msg)

    monkeypatch.setattr(history, "append", append)
    _no_delete(monkeypatch)
    with pytest.raises(BreakError, match="recording the break in"):
        breaking.break_owner(ALPHA, reason=REASON, actor=ACTOR)
    assert origins[ALPHA].sha(refs.OWNER_REF) == sha
    assert posted == []


def _no_delete(monkeypatch: pytest.MonkeyPatch) -> None:
    def delete(repo: str, *, expected: str) -> refs.DeleteOutcome:
        msg = f"{repo} was deleted"
        raise AssertionError(msg)

    monkeypatch.setattr(refs, "delete_owner", delete)


def test_break_comment_failure_before_delete_does_not_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origins, sha = _held(tmp_path, monkeypatch)
    _no_delete(monkeypatch)
    calls: list[str] = []

    def comment(task: str, body: str) -> None:
        calls.append(body)
        if len(calls) == 1:
            msg = f"commenting on the task {task} failed: gh is down"
            raise BreakError(msg)

    monkeypatch.setattr(breaking, "_comment", comment)
    with pytest.raises(BreakNotAppliedError, match="gh is down"):
        breaking.break_owner(ALPHA, reason=REASON, actor=ACTOR)
    assert origins[ALPHA].sha(refs.OWNER_REF) == sha
    assert [entry.action for entry in history.read_history(ALPHA)] == [
        "break",
        "break-not-applied",
    ]
    assert len(calls) == 2
    assert "did not apply" in calls[1]


def test_break_comment_then_entry_failure_names_ref_still_held_without_comment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origins, sha = _held(tmp_path, monkeypatch)
    _no_delete(monkeypatch)
    real_append = history.append

    def append(
        repo: str,
        *,
        action: history.Action,
        record: str,
        actor: str,
        at: str,
        reason: str,
    ) -> None:
        if action == "break-not-applied":
            msg = "the history push was refused"
            raise OwnerWriteError(msg)
        real_append(repo, action=action, record=record, actor=actor, at=at, reason=reason)

    def comment(task: str, body: str) -> None:
        msg = f"commenting on the task {task} failed: gh is down"
        raise BreakError(msg)

    monkeypatch.setattr(breaking, "_comment", comment)
    monkeypatch.setattr(history, "append", append)
    with pytest.raises(BreakError) as exc:
        breaking.break_owner(ALPHA, reason=REASON, actor=ACTOR)
    assert not isinstance(exc.value, BreakNotAppliedError)
    message = str(exc.value)
    assert f"{refs.OWNER_REF} on {ALPHA} is still held" in message
    assert "the `break` history entry is already written" in message
    assert "its comment" not in message
    assert origins[ALPHA].sha(refs.OWNER_REF) == sha


def test_break_not_applied_entry_failure_names_ref_still_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, posted: list[tuple[str, str]]
) -> None:
    origins, sha = _held(tmp_path, monkeypatch)
    _fail_delete(monkeypatch)
    real_append = history.append

    def append(
        repo: str,
        *,
        action: history.Action,
        record: str,
        actor: str,
        at: str,
        reason: str,
    ) -> None:
        if action == "break-not-applied":
            msg = "the history push was refused"
            raise OwnerWriteError(msg)
        real_append(repo, action=action, record=record, actor=actor, at=at, reason=reason)

    monkeypatch.setattr(history, "append", append)
    with pytest.raises(BreakError) as exc:
        breaking.break_owner(ALPHA, reason=REASON, actor=ACTOR)
    assert not isinstance(exc.value, BreakNotAppliedError)
    message = str(exc.value)
    assert f"{refs.OWNER_REF} on {ALPHA} is still held" in message
    assert "the history push was refused" in message
    assert "the `break` history entry and its comment on" in message
    assert origins[ALPHA].sha(refs.OWNER_REF) == sha
    assert [task for task, _body in posted] == [TASK]


def test_break_ref_gone_at_a_failed_delete_records_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, posted: list[tuple[str, str]]
) -> None:
    origins, _sha = _held(tmp_path, monkeypatch)

    def gone_then_fail(repo: str, *, expected: str) -> refs.DeleteOutcome:
        origins[repo].git("update-ref", "-d", refs.OWNER_REF)
        msg = "the push failed after the ref was removed"
        raise OwnerWriteError(msg)

    monkeypatch.setattr(refs, "delete_owner", gone_then_fail)
    with pytest.raises(BreakNotAppliedError, match=f"{refs.OWNER_REF} is absent"):
        breaking.break_owner(ALPHA, reason=REASON, actor=ACTOR)
    entries = history.read_history(ALPHA)
    assert [entry.action for entry in entries] == ["break", "break-not-applied"]
    assert entries[1].record == f"{refs.OWNER_REF} is absent"
    assert [task for task, _body in posted] == [TASK, TASK]


def _vanish_then_delete(monkeypatch: pytest.MonkeyPatch, origin: Origin) -> None:
    """The ref is removed between the break's read and its delete, by another writer."""
    real_delete = refs.delete_owner

    def vanish(repo: str, *, expected: str) -> refs.DeleteOutcome:
        origin.git("update-ref", "-d", refs.OWNER_REF)
        return real_delete(repo, expected=expected)

    monkeypatch.setattr(refs, "delete_owner", vanish)


def test_break_ref_already_absent_at_the_delete_records_not_applied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, posted: list[tuple[str, str]]
) -> None:
    origins, _sha = _held(tmp_path, monkeypatch)
    _vanish_then_delete(monkeypatch, origins[ALPHA])
    with pytest.raises(BreakNotAppliedError, match="already absent at the delete") as exc:
        breaking.break_owner(ALPHA, reason=REASON, actor=ACTOR)
    assert "Nothing was deleted" in str(exc.value)
    assert f"{refs.OWNER_REF} is absent" in str(exc.value)
    assert origins[ALPHA].sha(refs.OWNER_REF) is None
    entries = history.read_history(ALPHA)
    assert [entry.action for entry in entries] == ["break", "break-not-applied"]
    assert entries[1].record == f"{refs.OWNER_REF} is absent"
    assert entries[1].actor == ACTOR
    assert "the ref was already absent at the delete" in entries[1].reason
    assert [task for task, _body in posted] == [TASK, TASK]
    follow_up = posted[1][1]
    assert "did not apply" in follow_up
    assert f"What is there now: {refs.OWNER_REF} is absent." in follow_up


def test_break_unreadable_ref_not_applied_records_failure_no_comment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, posted: list[tuple[str, str]]
) -> None:
    origins = make_origins(tmp_path, monkeypatch, [ALPHA])
    raw = "still not the ownership record\n"
    sha = origins[ALPHA].commit(refs.OWNER_FILE, raw)
    origins[ALPHA].set_ref(refs.OWNER_REF, sha)
    _fail_delete(monkeypatch)
    with pytest.raises(BreakNotAppliedError):
        breaking.break_owner(ALPHA, reason=REASON, actor=ACTOR)
    assert origins[ALPHA].sha(refs.OWNER_REF) == sha
    entries = history.read_history(ALPHA)
    assert [entry.action for entry in entries] == ["break", "break-not-applied"]
    assert entries[0].record == _as_read(raw)
    assert entries[1].record.startswith(f"{refs.OWNER_REF} is unreadable: ")
    assert posted == []


def test_break_not_applied_reread_failure_records_the_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, posted: list[tuple[str, str]]
) -> None:
    origins, sha = _held(tmp_path, monkeypatch)
    _fail_delete(monkeypatch)
    _read_fails_after_first(monkeypatch)
    with pytest.raises(BreakNotAppliedError, match="the re-read timed out"):
        breaking.break_owner(ALPHA, reason=REASON, actor=ACTOR)
    assert origins[ALPHA].sha(refs.OWNER_REF) == sha
    entries = history.read_history(ALPHA)
    assert [entry.action for entry in entries] == ["break", "break-not-applied"]
    assert entries[1].record == f"the re-read of {refs.OWNER_REF} failed: the re-read timed out"
    assert [task for task, _body in posted] == [TASK, TASK]


def test_comment_posts_on_the_task_through_gh(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[str, ...]] = []

    def run(*args: str, echo: bool = True) -> None:
        assert echo is False
        sent.append(args)

    monkeypatch.setattr(github, "run", run)
    breaking._comment(TASK, "Ownership of org/alpha broken by human on host-a: stuck")
    assert sent == [
        (
            "issue",
            "comment",
            "5300",
            "--repo",
            "org/.github",
            "--body",
            "Ownership of org/alpha broken by human on host-a: stuck",
        )
    ]


def test_comment_gh_failure_is_a_break_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(*args: str, echo: bool = True) -> None:
        raise subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 502")

    monkeypatch.setattr(github, "run", run)
    with pytest.raises(BreakError, match=f"commenting on the task {TASK} failed"):
        breaking._comment(TASK, "body")


@pytest.mark.usefixtures("human")
def test_break_cli_success_exit_0_and_names_the_actor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    posted: list[tuple[str, str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    origins, _sha = _held(tmp_path, monkeypatch)
    monkeypatch.setattr(vrg_repo_owner.socket, "gethostname", lambda: "host-a")
    rc = vrg_repo_owner.main(["break", "--repo", ALPHA, "--reason", REASON])
    assert rc == 0
    assert capsys.readouterr().out == f"broke {ALPHA}'s ownership\n"
    assert origins[ALPHA].sha(refs.OWNER_REF) is None
    [entry] = history.read_history(ALPHA)
    assert entry.actor == ACTOR
    assert posted == [(TASK, f"Ownership of {ALPHA} broken by {ACTOR}: {REASON}")]


@pytest.mark.usefixtures("human")
def test_break_cli_not_applied_exit_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    posted: list[tuple[str, str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _held(tmp_path, monkeypatch)
    _fail_delete(monkeypatch)
    rc = vrg_repo_owner.main(["break", "--repo", ALPHA, "--reason", REASON])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"vrg-repo-owner: the break of {ALPHA} did not apply" in captured.err


@pytest.mark.usefixtures("human")
def test_break_cli_ref_already_absent_exit_1_and_follow_up(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    posted: list[tuple[str, str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    origins, _sha = _held(tmp_path, monkeypatch)
    _vanish_then_delete(monkeypatch, origins[ALPHA])
    rc = vrg_repo_owner.main(["break", "--repo", ALPHA, "--reason", REASON])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"vrg-repo-owner: the break of {ALPHA} did not apply" in captured.err
    assert "already absent at the delete" in captured.err
    assert [entry.action for entry in history.read_history(ALPHA)] == [
        "break",
        "break-not-applied",
    ]
    assert [task for task, _body in posted] == [TASK, TASK]


@pytest.mark.usefixtures("human")
def test_break_cli_requires_reason_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        vrg_repo_owner.main(["break", "--repo", ALPHA])
    assert exc.value.code == 2
