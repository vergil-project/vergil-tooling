"""Taking, adopting, giving back and giving up ownership, and the run identity (spec §5.1, §5.2).

The library side of ``vrg-repo-owner take`` and ``give-up``, against local bare
origins (:mod:`tests.vergil_tooling.repo_owner_stubs`).
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from tests.vergil_tooling.repo_owner_stubs import (
    ALPHA,
    BETA,
    EPIC,
    GAMMA,
    GROUP,
    OTHER_TASK,
    TASK,
    THIRD_TASK,
    make_origins,
    make_run,
    record,
)
from vergil_tooling.lib import identity_mode
from vergil_tooling.lib.merge_review.state import StateDirError
from vergil_tooling.lib.repo_owner import history, model, refs, run, take
from vergil_tooling.lib.repo_owner.model import OwnerReadError, OwnerWriteError, RunIdentity


@pytest.fixture(autouse=True)
def _human(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(identity_mode, "current_mode", lambda: identity_mode.IdentityMode.HUMAN)


def _take(run_: RunIdentity, repos: tuple[str, ...] = GROUP, task: str = TASK) -> take.TakeResult:
    return take.take(epic=EPIC, task=task, repos=list(repos), run=run_)


def _owner(repo: str) -> str | None:
    """The run token holding *repo*, or None when it is free."""
    state = refs.read_owner(repo)
    if state.record is None:
        return None if state.sha is None else "unreadable"
    return state.record.run.token


def test_take_group_sorted_order_records_group_and_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, [GAMMA, ALPHA, BETA])
    run_ = make_run(tmp_path, "r1")
    result = take.take(epic=EPIC, task=TASK, repos=[GAMMA, ALPHA, BETA], run=run_)
    assert result.taken == GROUP
    assert result.held == ()
    assert result.given_back == ()
    for repo in GROUP:
        rec = refs.read_owner(repo).record
        assert rec is not None
        assert (rec.epic, rec.task, rec.group, rec.run) == (EPIC, TASK, GROUP, run_)
    taken = json.loads((tmp_path / "run-r1" / "taken.json").read_text(encoding="utf-8"))
    assert taken == {"repos": list(GROUP)}


def test_overlapping_takes_one_wins_loser_holds_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    runs = {"first": make_run(tmp_path, "r1"), "second": make_run(tmp_path, "r2", "host-b")}
    groups = {"first": (ALPHA, BETA), "second": (BETA, GAMMA)}
    outcomes: dict[str, take.TakeResult] = {}
    barrier = threading.Barrier(2)

    def attempt(name: str) -> None:
        barrier.wait()
        outcomes[name] = _take(runs[name], groups[name])

    threads = [threading.Thread(target=attempt, args=(name,)) for name in runs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    winners = [name for name, result in outcomes.items() if result.taken]
    assert len(winners) == 1
    loser = next(name for name in runs if name not in winners)
    assert outcomes[loser].taken == ()
    assert all(_owner(repo) != runs[loser].token for repo in GROUP)


def test_rerun_same_run_adopts_and_completes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origins = make_origins(tmp_path, monkeypatch, GROUP)
    run_ = make_run(tmp_path, "r1")
    assert refs.take_owner(ALPHA, record((ALPHA, BETA), run_)) is not None
    adopted_sha = origins[ALPHA].sha(refs.OWNER_REF)
    result = _take(run_, (ALPHA, BETA))
    assert result.taken == (ALPHA, BETA)
    assert result.held == ()
    assert origins[ALPHA].sha(refs.OWNER_REF) == adopted_sha
    assert _owner(BETA) == run_.token
    assert [entry.action for entry in history.read_history(ALPHA)] == []
    assert [entry.action for entry in history.read_history(BETA)] == ["take"]


def test_rerun_other_host_exit_4_gives_back_nothing_foreign(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origins = make_origins(tmp_path, monkeypatch, GROUP)
    mine = make_run(tmp_path, "r1")
    other = make_run(tmp_path, "r2", host="host-b")
    assert refs.take_owner(ALPHA, record((ALPHA, BETA), other)) is not None
    sha = origins[ALPHA].sha(refs.OWNER_REF)
    result = _take(mine, (ALPHA, BETA))
    assert result.taken == ()
    assert result.given_back == ()
    assert [(hold.repo, hold.kind) for hold in result.held] == [(ALPHA, "run")]
    assert origins[ALPHA].sha(refs.OWNER_REF) == sha
    assert origins[BETA].sha(refs.OWNER_REF) is None
    assert take.take_exit_code(result) == 4


def test_same_task_other_group_is_held_by_run_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origins = make_origins(tmp_path, monkeypatch, GROUP)
    mine = make_run(tmp_path, "r1")
    assert refs.take_owner(ALPHA, record(GROUP, mine)) is not None
    result = _take(mine, (ALPHA, BETA))
    assert [(hold.repo, hold.kind) for hold in result.held] == [(ALPHA, "run")]
    assert origins[BETA].sha(refs.OWNER_REF) is None


def test_held_by_other_task_exit_3_json_names_epic_task_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    holder = make_run(tmp_path, "r2", host="host-b")
    assert refs.take_owner(ALPHA, record((ALPHA,), holder, task=OTHER_TASK, epic=EPIC)) is not None
    result = _take(make_run(tmp_path, "r1"), (ALPHA,))
    assert result.held == (
        take.Held(repo=ALPHA, kind="task", epic=EPIC, task=OTHER_TASK, run=holder),
    )
    assert take.take_exit_code(result) == 3


def test_two_repos_held_by_two_tasks_both_named_nothing_written_after_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origins = make_origins(tmp_path, monkeypatch, GROUP)
    refs.take_owner(ALPHA, record((ALPHA,), make_run(tmp_path, "r2"), task=OTHER_TASK))
    refs.take_owner(BETA, record((BETA,), make_run(tmp_path, "r3"), task=THIRD_TASK))
    result = _take(make_run(tmp_path, "r1"))
    assert [(hold.repo, hold.task) for hold in result.held] == [
        (ALPHA, OTHER_TASK),
        (BETA, THIRD_TASK),
    ]
    assert result.taken == ()
    assert origins[GAMMA].sha(refs.OWNER_REF) is None


def test_hold_by_other_task_and_by_own_run_exits_4_not_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    mine = make_run(tmp_path, "r1")
    refs.take_owner(ALPHA, record((ALPHA, GAMMA), mine))
    refs.take_owner(BETA, record((BETA,), make_run(tmp_path, "r2"), task=OTHER_TASK))
    result = _take(mine)
    assert [hold.kind for hold in result.held] == ["run", "task"]
    assert take.take_exit_code(result) == 4


def test_unreadable_ref_exit_5(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    origins = make_origins(tmp_path, monkeypatch, GROUP)
    sha = origins[ALPHA].commit(refs.OWNER_FILE, "this is not json")
    origins[ALPHA].set_ref(refs.OWNER_REF, sha)
    result = _take(make_run(tmp_path, "r1"))
    assert [hold.kind for hold in result.held] == ["unreadable"]
    assert result.held[0].detail
    assert take.take_exit_code(result) == 5


def test_give_back_failure_names_repos_still_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    refs.take_owner(GAMMA, record(GROUP, make_run(tmp_path, "r2"), task=OTHER_TASK))
    real_delete = refs.delete_owner
    calls: list[str] = []

    def flaky_delete(repo: str, *, expected: str) -> refs.DeleteOutcome:
        calls.append(repo)
        if len(calls) == 2:
            msg = "the push was refused"
            raise OwnerWriteError(msg)
        return real_delete(repo, expected=expected)

    monkeypatch.setattr(refs, "delete_owner", flaky_delete)
    with pytest.raises(take.GiveBackError) as caught:
        _take(make_run(tmp_path, "r1"))
    assert BETA in str(caught.value)
    assert ALPHA not in str(caught.value)


def test_wait_retries_only_on_task_hold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    origins = make_origins(tmp_path, monkeypatch, GROUP)
    holder = make_run(tmp_path, "r2")
    refs.take_owner(ALPHA, record((ALPHA,), holder, task=OTHER_TASK))
    sleeps: list[float] = []

    def release_then_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        state = refs.read_owner(ALPHA)
        assert state.sha is not None
        assert refs.delete_owner(ALPHA, expected=state.sha) is refs.DeleteOutcome.DELETED

    result = take.take_waiting(
        epic=EPIC,
        task=TASK,
        repos=list(GROUP),
        run=make_run(tmp_path, "r1"),
        sleep=release_then_sleep,
        on_hold=lambda _result: None,
    )
    assert sleeps == [model.OWNERSHIP_RETRY_SECS]
    assert result.taken == GROUP
    assert origins[ALPHA].sha(refs.OWNER_REF) is not None

    sleeps.clear()
    run_hold = take.take_waiting(
        epic=EPIC,
        task=TASK,
        repos=[ALPHA, BETA],
        run=make_run(tmp_path, "r4"),
        sleep=release_then_sleep,
        on_hold=lambda _result: None,
    )
    assert sleeps == []
    assert take.take_exit_code(run_hold) == 4


def test_wait_holds_nothing_between_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origins = make_origins(tmp_path, monkeypatch, GROUP)
    mine = make_run(tmp_path, "r1")
    holder = make_run(tmp_path, "r2")
    refs.take_owner(BETA, record((BETA,), holder, task=OTHER_TASK))
    seen: list[dict[str, str | None]] = []

    def inspect_then_release(seconds: float) -> None:
        del seconds
        seen.append({repo: _owner(repo) for repo in GROUP})
        state = refs.read_owner(BETA)
        assert state.sha is not None
        refs.delete_owner(BETA, expected=state.sha)

    result = take.take_waiting(
        epic=EPIC,
        task=TASK,
        repos=list(GROUP),
        run=mine,
        sleep=inspect_then_release,
        on_hold=lambda _result: None,
    )
    assert seen == [{ALPHA: None, BETA: holder.token, GAMMA: None}]
    assert result.taken == GROUP
    assert origins[GAMMA].sha(refs.OWNER_REF) is not None


def test_give_up_refuses_other_run_and_names_break(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    owner = make_run(tmp_path, "r1")
    _take(owner)
    with pytest.raises(take.NotBoundError, match="break"):
        take.give_up(task=TASK, repos=[ALPHA], run=make_run(tmp_path, "r2", host="host-b"))
    assert _owner(ALPHA) == owner.token


def test_give_up_refuses_foreign_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    mine = make_run(tmp_path, "r1")
    refs.take_owner(ALPHA, record((ALPHA,), mine, task=OTHER_TASK))
    with pytest.raises(take.ForeignOwnerError):
        take.give_up(task=TASK, repos=[ALPHA], run=mine)
    assert _owner(ALPHA) == mine.token


def test_give_up_unowned_counts_as_given_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    assert take.give_up(task=TASK, repos=[ALPHA], run=make_run(tmp_path, "r1")) == (ALPHA,)


def test_give_up_ref_gone_at_the_delete_counts_as_given_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origins = make_origins(tmp_path, monkeypatch, GROUP)
    mine = make_run(tmp_path, "r1")
    _take(mine, (ALPHA,))
    real_delete = refs.delete_owner

    def vanish_then_delete(repo: str, *, expected: str) -> refs.DeleteOutcome:
        # Another writer removes the ref between the give-up's read and its delete.
        origins[repo].git("update-ref", "-d", refs.OWNER_REF)
        return real_delete(repo, expected=expected)

    monkeypatch.setattr(refs, "delete_owner", vanish_then_delete)
    assert take.give_up(task=TASK, repos=[ALPHA], run=mine) == (ALPHA,)
    assert origins[ALPHA].sha(refs.OWNER_REF) is None
    assert history.read_history(ALPHA)[-1].action == "give-up"


def test_give_up_no_repo_reads_taken_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    origins = make_origins(tmp_path, monkeypatch, GROUP)
    mine = make_run(tmp_path, "r1")
    _take(mine)
    assert take.give_up(task=TASK, repos=None, run=mine) == GROUP
    for repo in GROUP:
        assert origins[repo].sha(refs.OWNER_REF) is None


def test_give_up_no_repo_without_taken_json_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    with pytest.raises(run.RunDirError, match="taken.json"):
        take.give_up(task=TASK, repos=None, run=make_run(tmp_path, "r1"))


def test_every_take_and_give_up_in_history_with_actor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    mine = make_run(tmp_path, "r1")
    _take(mine, (ALPHA,))
    take.give_up(task=TASK, repos=[ALPHA], run=mine)
    entries = history.read_history(ALPHA)
    assert [(entry.action, entry.actor) for entry in entries] == [
        ("take", mine.identity),
        ("give-up", mine.identity),
    ]
    assert model.from_json(entries[0].record).run == mine


def _main(tmp_path: Path) -> Path:
    main = tmp_path / "main"
    main.mkdir()
    return main


def test_run_dir_is_operational_state_dir(tmp_path: Path) -> None:
    main = _main(tmp_path)
    created = run.load_or_create(main, 5354)
    run_dir = main / "build" / ".vergil-state" / "operational" / "5354"
    assert created.run_dir == str(run_dir)
    assert run_dir.is_dir()
    assert run_dir.stat().st_mode & 0o777 == 0o700
    assert (run_dir / "run.json").stat().st_mode & 0o777 == 0o600
    assert run.load_or_create(main, 5354) == created
    assert run.current(run_dir) == created


def test_run_dir_symlinked_level_refused(tmp_path: Path) -> None:
    main = _main(tmp_path)
    (main / "build").mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    (main / "build" / ".vergil-state").symlink_to(elsewhere)
    with pytest.raises(StateDirError, match="symlink"):
        run.load_or_create(main, 5354)


def test_run_dir_wrong_mode_refused(tmp_path: Path) -> None:
    main = _main(tmp_path)
    state = main / "build" / ".vergil-state"
    (state / "operational" / "5354").mkdir(parents=True)
    state.chmod(0o700)
    (state / "operational").chmod(0o700)
    (state / "operational" / "5354").chmod(0o755)
    with pytest.raises(StateDirError, match="mode"):
        run.load_or_create(main, 5354)


def test_current_rechecks_levels_creates_nothing(tmp_path: Path) -> None:
    main = _main(tmp_path)
    run.load_or_create(main, 5354)
    operational = main / "build" / ".vergil-state" / "operational"
    run_dir = operational / "5354"
    absent = operational / "9999"
    with pytest.raises(run.RunDirError):
        run.current(absent)
    assert not absent.exists()
    run_json = (run_dir / "run.json").read_text(encoding="utf-8")
    (run_dir / "run.json").unlink()
    with pytest.raises(run.RunDirError, match="absent"):
        run.current(run_dir)
    assert not (run_dir / "run.json").exists()
    (run_dir / "run.json").write_text(run_json, encoding="utf-8")
    operational.chmod(0o755)
    with pytest.raises(run.RunDirError, match="mode"):
        run.current(run_dir)
    assert not any(path.name == "absent" for path in operational.iterdir())


def test_listing_failure_is_unreadable_hold_exit_5(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    real_read = refs.read_owner

    def failing_for_beta(repo: str) -> refs.OwnerState:
        if repo == BETA:
            msg = "the ref listing failed"
            raise OwnerReadError(msg)
        return real_read(repo)

    monkeypatch.setattr(refs, "read_owner", failing_for_beta)
    result = _take(make_run(tmp_path, "r1"))
    assert [(hold.repo, hold.kind) for hold in result.held] == [(BETA, "unreadable")]
    assert "listing failed" in result.held[0].detail
    assert take.take_exit_code(result) == 5
    assert _owner(ALPHA) is None


def test_lost_create_race_classifies_the_winner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    real_take_owner = refs.take_owner
    winner = make_run(tmp_path, "r2", host="host-b")

    def race_for_beta(repo: str, rec: model.OwnerRecord) -> str | None:
        if repo == BETA:
            real_take_owner(BETA, record((BETA,), winner, task=OTHER_TASK))
            return None
        return real_take_owner(repo, rec)

    monkeypatch.setattr(refs, "take_owner", race_for_beta)
    result = _take(make_run(tmp_path, "r1"))
    assert [(hold.repo, hold.kind) for hold in result.held] == [(BETA, "task")]
    assert take.take_exit_code(result) == 3
    assert _owner(ALPHA) is None


def test_create_refused_with_ref_absent_is_a_write_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    real_take_owner = refs.take_owner

    def refuse_beta(repo: str, rec: model.OwnerRecord) -> str | None:
        if repo == BETA:
            return None
        return real_take_owner(repo, rec)

    monkeypatch.setattr(refs, "take_owner", refuse_beta)
    with pytest.raises(OwnerWriteError, match="refused"):
        _take(make_run(tmp_path, "r1"))
    assert _owner(ALPHA) is None


def test_write_failure_gives_back_what_it_took(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    real_take_owner = refs.take_owner

    def fail_beta(repo: str, rec: model.OwnerRecord) -> str | None:
        if repo == BETA:
            msg = "the push was refused"
            raise OwnerWriteError(msg)
        return real_take_owner(repo, rec)

    monkeypatch.setattr(refs, "take_owner", fail_beta)
    with pytest.raises(OwnerWriteError, match="push was refused"):
        _take(make_run(tmp_path, "r1"))
    assert _owner(ALPHA) is None


def test_give_back_refused_compare_and_swap_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    refs.take_owner(GAMMA, record(GROUP, make_run(tmp_path, "r2"), task=OTHER_TASK))
    real_delete = refs.delete_owner

    def moved_for_beta(repo: str, *, expected: str) -> refs.DeleteOutcome:
        if repo == BETA:
            return refs.DeleteOutcome.NOT_APPLIED
        return real_delete(repo, expected=expected)

    monkeypatch.setattr(refs, "delete_owner", moved_for_beta)
    with pytest.raises(take.GiveBackError, match="moved before the give-back"):
        _take(make_run(tmp_path, "r1"))


def test_give_back_history_failure_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    refs.take_owner(GAMMA, record(GROUP, make_run(tmp_path, "r2"), task=OTHER_TASK))

    def failing_append(*args: object) -> None:
        del args
        msg = "the history push was refused"
        raise OwnerWriteError(msg)

    monkeypatch.setattr(take, "_append", failing_append)
    with pytest.raises(take.GiveBackError, match="history entry failed"):
        _take(make_run(tmp_path, "r1"))


def test_wait_reports_only_when_holders_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    refs.take_owner(ALPHA, record((ALPHA,), make_run(tmp_path, "r2"), task=OTHER_TASK))
    reports: list[take.TakeResult] = []
    sleeps: list[float] = []

    def release_on_second(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 2:
            state = refs.read_owner(ALPHA)
            assert state.sha is not None
            refs.delete_owner(ALPHA, expected=state.sha)

    result = take.take_waiting(
        epic=EPIC,
        task=TASK,
        repos=list(GROUP),
        run=make_run(tmp_path, "r1"),
        sleep=release_on_second,
        on_hold=reports.append,
    )
    assert len(reports) == 1
    assert len(sleeps) == 2
    assert result.taken == GROUP


def test_give_up_unreadable_listing_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    mine = make_run(tmp_path, "r1")
    _take(mine, (ALPHA,))

    def failing(repo: str) -> refs.OwnerState:
        del repo
        msg = "the ref listing failed"
        raise OwnerReadError(msg)

    monkeypatch.setattr(refs, "read_owner", failing)
    with pytest.raises(take.GiveUpError, match="nothing was given up"):
        take.give_up(task=TASK, repos=[ALPHA], run=mine)


def test_give_up_unreadable_record_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origins = make_origins(tmp_path, monkeypatch, GROUP)
    origins[ALPHA].set_ref(refs.OWNER_REF, origins[ALPHA].commit(refs.OWNER_FILE, "junk"))
    with pytest.raises(take.GiveUpError, match="unreadable"):
        take.give_up(task=TASK, repos=[ALPHA], run=make_run(tmp_path, "r1"))


def test_give_up_delete_failures_are_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    mine = make_run(tmp_path, "r1")
    _take(mine, (ALPHA,))

    def refused(repo: str, *, expected: str) -> refs.DeleteOutcome:
        del repo, expected
        msg = "the push was refused"
        raise OwnerWriteError(msg)

    monkeypatch.setattr(refs, "delete_owner", refused)
    with pytest.raises(take.GiveUpError, match="could not give up: org/alpha"):
        take.give_up(task=TASK, repos=[ALPHA], run=mine)

    not_applied = refs.DeleteOutcome.NOT_APPLIED
    monkeypatch.setattr(refs, "delete_owner", lambda repo, *, expected: not_applied)
    with pytest.raises(take.GiveUpError, match="moved before the give-up"):
        take.give_up(task=TASK, repos=[ALPHA], run=mine)


def test_give_up_history_failure_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    mine = make_run(tmp_path, "r1")
    _take(mine, (ALPHA,))

    def failing_append(*args: object) -> None:
        del args
        msg = "the history push was refused"
        raise OwnerWriteError(msg)

    monkeypatch.setattr(take, "_append", failing_append)
    with pytest.raises(take.GiveUpError, match="history entry failed"):
        take.give_up(task=TASK, repos=[ALPHA], run=mine)


def test_give_up_corrupt_taken_json_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    mine = make_run(tmp_path, "r1")
    taken = Path(mine.run_dir) / "taken.json"
    taken.write_text("not json", encoding="utf-8")
    with pytest.raises(run.RunDirError, match="cannot be read"):
        take.give_up(task=TASK, repos=None, run=mine)
    taken.write_text('{"repos": "org/alpha"}', encoding="utf-8")
    with pytest.raises(run.RunDirError, match="does not list repos"):
        take.give_up(task=TASK, repos=None, run=mine)


def test_current_relative_path_refused() -> None:
    with pytest.raises(run.RunDirError, match="absolute"):
        run.current(Path("relative/5354"))


def test_current_outside_the_state_layout_refused(tmp_path: Path) -> None:
    with pytest.raises(run.RunDirError, match="is not build"):
        run.current(tmp_path / "a" / "b")


def test_run_dir_that_is_a_file_refused(tmp_path: Path) -> None:
    main = _main(tmp_path)
    state = main / "build" / ".vergil-state"
    (state / "operational").mkdir(parents=True)
    state.chmod(0o700)
    (state / "operational").chmod(0o700)
    (state / "operational" / "5354").write_text("x", encoding="utf-8")
    with pytest.raises(run.RunDirError, match="not a directory"):
        run.current(state / "operational" / "5354")


def test_run_dir_symlink_refused(tmp_path: Path) -> None:
    main = _main(tmp_path)
    run.load_or_create(main, 5354)
    operational = main / "build" / ".vergil-state" / "operational"
    real = operational / "real"
    (operational / "5354").rename(real)
    (operational / "5354").symlink_to(real)
    with pytest.raises(run.RunDirError, match="symlink"):
        run.current(operational / "5354")


def test_run_json_problems_refused(tmp_path: Path) -> None:
    main = _main(tmp_path)
    run.load_or_create(main, 5354)
    run_dir = main / "build" / ".vergil-state" / "operational" / "5354"
    run_json = run_dir / "run.json"
    fields = json.loads(run_json.read_text(encoding="utf-8"))
    cases = {
        "junk": "not json",
        "a list": "[]",
        "a missing field": json.dumps({k: v for k, v in fields.items() if k != "token"}),
        "a non-string field": json.dumps({**fields, "token": 5}),
        "an empty field": json.dumps({**fields, "identity": ""}),
        "another directory": json.dumps({**fields, "run_dir": "/elsewhere"}),
    }
    for text in cases.values():
        run_json.write_text(text, encoding="utf-8")
        with pytest.raises(run.RunDirError):
            run.current(run_dir)
    run_json.unlink()
    run_json.mkdir()
    with pytest.raises(run.RunDirError, match="not a regular file"):
        run.current(run_dir)


def test_handoff_refuses_absent_and_unreadable_repos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origins = make_origins(tmp_path, monkeypatch, GROUP)
    mine = make_run(tmp_path, "r1")
    origins[BETA].set_ref(refs.OWNER_REF, origins[BETA].commit(refs.OWNER_FILE, "junk"))
    with pytest.raises(run.HandoffError) as caught:
        run.write_handoff(mine, GROUP, at="2026-11-29T10:00:00Z")
    message = str(caught.value)
    assert f"{ALPHA} is not held by this run" in message
    assert f"{BETA} is held but unreadable" in message
    assert not (Path(mine.run_dir) / run.HANDOFF_FILE).exists()


def test_check_handoff_problems_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    mine = make_run(tmp_path, "r1")
    take.take(epic=EPIC, task=TASK, repos=[ALPHA], run=mine)
    handoff = Path(mine.run_dir) / run.HANDOFF_FILE
    run.write_handoff(mine, [ALPHA], at="2026-11-29T10:00:00Z")
    handoff.write_text("not json", encoding="utf-8")
    with pytest.raises(run.HandoffError, match="not valid JSON"):
        run.check_handoff(mine, [ALPHA])
    handoff.write_text("[]", encoding="utf-8")
    with pytest.raises(run.HandoffError, match="does not record a run"):
        run.check_handoff(mine, [ALPHA])
    handoff.unlink()
    handoff.mkdir()
    with pytest.raises(run.HandoffError, match="cannot be read"):
        run.check_handoff(mine, [ALPHA])
    handoff.rmdir()
    run.write_handoff(mine, [ALPHA], at="2026-11-29T10:00:00Z")
    state = refs.read_owner(ALPHA)
    assert state.sha is not None
    refs.delete_owner(ALPHA, expected=state.sha)
    with pytest.raises(run.HandoffError, match="no longer holds"):
        run.check_handoff(mine, [ALPHA])


def test_lost_race_then_unreadable_is_an_unreadable_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    real_take_owner = refs.take_owner
    real_read = refs.read_owner

    def failing_for_beta(repo: str) -> refs.OwnerState:
        if repo == BETA:
            msg = "the ref listing failed"
            raise OwnerReadError(msg)
        return real_read(repo)

    def race_for_beta(repo: str, rec: model.OwnerRecord) -> str | None:
        if repo == BETA:
            monkeypatch.setattr(refs, "read_owner", failing_for_beta)
            return None
        return real_take_owner(repo, rec)

    monkeypatch.setattr(refs, "take_owner", race_for_beta)
    result = _take(make_run(tmp_path, "r1"))
    assert [(hold.repo, hold.kind) for hold in result.held] == [(BETA, "unreadable")]
    assert take.take_exit_code(result) == 5


def test_write_failure_before_any_take_raises_as_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)

    def refuse(repo: str, rec: model.OwnerRecord) -> str | None:
        del repo, rec
        msg = "the push was refused"
        raise OwnerWriteError(msg)

    monkeypatch.setattr(refs, "take_owner", refuse)
    with pytest.raises(OwnerWriteError, match="push was refused"):
        _take(make_run(tmp_path, "r1"))
