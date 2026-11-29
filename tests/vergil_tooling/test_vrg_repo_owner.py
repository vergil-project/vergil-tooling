"""The ``vrg-repo-owner`` command: take, give-up, handoff and status (spec §5.2, epic #1818).

Driven through :func:`vergil_tooling.bin.vrg_repo_owner.main`, against local bare origins
(:mod:`tests.vergil_tooling.repo_owner_stubs`) and real clones under a projects root.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.repo_owner_stubs import (
    ALPHA,
    BETA,
    EPIC,
    GAMMA,
    GROUP,
    OTHER_TASK,
    TASK,
    make_origins,
    record,
)
from vergil_tooling.bin import vrg_repo_owner
from vergil_tooling.lib import git, github, identity_mode
from vergil_tooling.lib.repo_owner import refs, run, stale, status, take

if TYPE_CHECKING:
    from vergil_tooling.lib.repo_owner.model import RunIdentity

_STATUS_KEYS = {
    "repo",
    "owned",
    "epic",
    "task",
    "group",
    "run",
    "taken_at",
    "age_secs",
    "stale",
    "stale_reason",
    "error",
}


@pytest.fixture(autouse=True)
def _human(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(identity_mode, "current_mode", lambda: identity_mode.IdentityMode.HUMAN)
    monkeypatch.setattr(stale, "_issue_state", lambda ref: "OPEN")


def _roots(tmp_path: Path, repos: tuple[str, ...]) -> Path:
    """A projects root holding one real clone per repo, ``<root>/<org>/<repo>``."""
    root = tmp_path / "projects"
    for repo in repos:
        checkout = root / repo
        checkout.mkdir(parents=True)
        git.read_output("init", "--quiet", str(checkout))
        git.read_output(
            "-C", str(checkout), "remote", "add", "origin", f"https://github.com/{repo}.git"
        )
    return root


def _run(tmp_path: Path, name: str) -> RunIdentity:
    """A run of the coordinated release task #5354, its state under ``tmp_path/name``."""
    home = tmp_path / name
    home.mkdir(exist_ok=True)
    return run.load_or_create(home, 5354)


def _take_args(run_: RunIdentity, roots: Path, repos: tuple[str, ...], *extra: str) -> list[str]:
    args = ["take", "--epic", EPIC, "--task", TASK, "--run-dir", run_.run_dir]
    for repo in repos:
        args += ["--repo", repo]
    return [*args, "--root", str(roots), *extra]


def test_take_cli_success_exit_0_json(tmp_path: Path, monkeypatch, capsys) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    roots = _roots(tmp_path, GROUP)
    code = vrg_repo_owner.main([*_take_args(_run(tmp_path, "r1"), roots, GROUP, "--json")])
    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert out["taken"] == list(GROUP)
    assert out["held"] == []


def test_missing_main_clone_takes_nothing_exit_1(tmp_path: Path, monkeypatch, capsys) -> None:
    origins = make_origins(tmp_path, monkeypatch, GROUP)
    roots = _roots(tmp_path, (ALPHA,))
    code = vrg_repo_owner.main(_take_args(_run(tmp_path, "r1"), roots, (ALPHA, BETA)))
    assert code == 1
    assert origins[ALPHA].sha(refs.OWNER_REF) is None
    assert BETA in capsys.readouterr().err


def test_take_cli_exit_3_for_task_hold_names_holder(tmp_path: Path, monkeypatch, capsys) -> None:
    origins = make_origins(tmp_path, monkeypatch, GROUP)
    holder = _run(tmp_path, "r2")
    refs.take_owner(ALPHA, record((ALPHA,), holder, task=OTHER_TASK))
    roots = _roots(tmp_path, GROUP)
    code = vrg_repo_owner.main(_take_args(_run(tmp_path, "r1"), roots, (ALPHA, BETA)))
    out = capsys.readouterr().out
    assert code == 3
    assert ALPHA in out
    assert OTHER_TASK in out
    assert origins[BETA].sha(refs.OWNER_REF) is None


def test_take_cli_json_lists_every_hold_with_held_by(tmp_path: Path, monkeypatch, capsys) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    mine = _run(tmp_path, "r1")
    refs.take_owner(ALPHA, record((ALPHA,), _run(tmp_path, "r2"), task=OTHER_TASK))
    refs.take_owner(BETA, record(GROUP, mine))
    roots = _roots(tmp_path, GROUP)
    code = vrg_repo_owner.main(_take_args(mine, roots, (ALPHA, BETA), "--json"))
    out = json.loads(capsys.readouterr().out)
    assert code == 4
    assert [(hold["repo"], hold["held_by"]) for hold in out["held"]] == [
        (ALPHA, "task"),
        (BETA, "run"),
    ]


def test_take_cli_exit_5_for_unreadable_ref(tmp_path: Path, monkeypatch, capsys) -> None:
    origins = make_origins(tmp_path, monkeypatch, GROUP)
    origins[ALPHA].set_ref(refs.OWNER_REF, origins[ALPHA].commit(refs.OWNER_FILE, "junk"))
    roots = _roots(tmp_path, GROUP)
    code = vrg_repo_owner.main(_take_args(_run(tmp_path, "r1"), roots, (ALPHA, BETA), "--json"))
    out = json.loads(capsys.readouterr().out)
    assert code == 5
    assert [hold["held_by"] for hold in out["held"]] == ["unreadable"]


def test_status_json_fields(tmp_path: Path, monkeypatch, capsys) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    take.take(epic=EPIC, task=TASK, repos=[ALPHA], run=_run(tmp_path, "r1"))
    code = vrg_repo_owner.main(["status", "--repo", ALPHA, "--json"])
    rows = json.loads(capsys.readouterr().out)
    assert code == 0
    assert len(rows) == 1
    assert set(rows[0]) == _STATUS_KEYS
    assert rows[0]["owned"] is True
    assert rows[0]["epic"] == EPIC
    assert rows[0]["stale"] is False
    assert rows[0]["error"] == ""


def test_status_unreadable_repo_exit_1_lists_rest(tmp_path: Path, monkeypatch, capsys) -> None:
    origins = make_origins(tmp_path, monkeypatch, GROUP)
    origins[ALPHA].set_ref(refs.OWNER_REF, origins[ALPHA].commit(refs.OWNER_FILE, "junk"))
    shutil.rmtree(origins[GAMMA].path)
    code = vrg_repo_owner.main(
        ["status", "--repo", ALPHA, "--repo", BETA, "--repo", GAMMA, "--json"]
    )
    rows = {row["repo"]: row for row in json.loads(capsys.readouterr().out)}
    assert code == 1
    assert set(rows) == {ALPHA, BETA, GAMMA}
    assert rows[ALPHA]["error"] != ""
    assert rows[GAMMA]["owned"] is None
    assert rows[GAMMA]["error"] != ""
    assert rows[BETA]["owned"] is False
    assert rows[BETA]["error"] == ""


def test_give_up_cli_by_bound_run_exit_0_other_run_exit_1(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    owner = _run(tmp_path, "r1")
    take.take(epic=EPIC, task=TASK, repos=[ALPHA], run=owner)
    other = _run(tmp_path, "r2")
    assert other.token != owner.token
    assert (
        vrg_repo_owner.main(
            ["give-up", "--task", TASK, "--run-dir", other.run_dir, "--repo", ALPHA]
        )
        == 1
    )
    assert "break" in capsys.readouterr().err
    assert (
        vrg_repo_owner.main(
            ["give-up", "--task", TASK, "--run-dir", owner.run_dir, "--repo", ALPHA]
        )
        == 0
    )
    assert refs.read_owner(ALPHA).sha is None


def _handoff(run_: RunIdentity, *repos: str, check: bool = False) -> list[str]:
    args = ["handoff", "--run-dir", run_.run_dir]
    for repo in repos:
        args += ["--repo", repo]
    return [*args, "--check"] if check else args


def test_handoff_writes_run_from_run_json(tmp_path: Path, monkeypatch) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    mine = _run(tmp_path, "r1")
    take.take(epic=EPIC, task=TASK, repos=[ALPHA, BETA], run=mine)
    assert vrg_repo_owner.main(_handoff(mine, ALPHA, BETA)) == 0
    written = json.loads(
        (
            tmp_path / "r1" / "build" / ".vergil-state" / "operational" / "5354" / "handoff.json"
        ).read_text(encoding="utf-8")
    )
    assert written["run"] == {
        "identity": mine.identity,
        "host": mine.host,
        "run_dir": mine.run_dir,
        "token": mine.token,
    }


def test_handoff_refuses_repo_not_bound_to_run(tmp_path: Path, monkeypatch, capsys) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    mine = _run(tmp_path, "r1")
    take.take(epic=EPIC, task=TASK, repos=[ALPHA], run=mine)
    refs.take_owner(BETA, record((BETA,), _run(tmp_path, "r2"), task=OTHER_TASK))
    assert vrg_repo_owner.main(_handoff(mine, ALPHA, BETA)) == 1
    assert BETA in capsys.readouterr().err
    assert not Path(mine.run_dir, "handoff.json").exists()


def test_handoff_check_passes_for_same_run(tmp_path: Path, monkeypatch) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    mine = _run(tmp_path, "r1")
    take.take(epic=EPIC, task=TASK, repos=[ALPHA], run=mine)
    assert vrg_repo_owner.main(_handoff(mine, ALPHA)) == 0
    assert vrg_repo_owner.main(_handoff(mine, ALPHA, check=True)) == 0


def test_handoff_check_fails_for_other_run(tmp_path: Path, monkeypatch, capsys) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    mine = _run(tmp_path, "r1")
    other = _run(tmp_path, "r2")
    take.take(epic=EPIC, task=TASK, repos=[ALPHA], run=mine)
    assert vrg_repo_owner.main(_handoff(mine, ALPHA)) == 0
    handoff = tmp_path / "r1" / "build" / ".vergil-state" / "operational" / "5354" / "handoff.json"
    data = json.loads(handoff.read_text(encoding="utf-8"))
    data["run"] = {
        "identity": other.identity,
        "host": other.host,
        "run_dir": other.run_dir,
        "token": other.token,
    }
    handoff.write_text(json.dumps(data), encoding="utf-8")
    assert vrg_repo_owner.main(_handoff(mine, ALPHA, check=True)) == 1
    assert "records another run" in capsys.readouterr().err


def test_handoff_check_fails_without_handoff_json(tmp_path: Path, monkeypatch, capsys) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    mine = _run(tmp_path, "r1")
    take.take(epic=EPIC, task=TASK, repos=[ALPHA], run=mine)
    assert vrg_repo_owner.main(_handoff(mine, ALPHA, check=True)) == 1
    assert "handoff.json" in capsys.readouterr().err


def test_bad_arguments_are_usage_errors(tmp_path: Path) -> None:
    for argv in (
        ["status", "--repo", "not-a-repo"],
        ["give-up", "--task", "bad", "--run-dir", str(tmp_path)],
        ["status", "--repo", ALPHA, "--root", str(tmp_path)],
    ):
        with pytest.raises(SystemExit) as caught:
            vrg_repo_owner.main(argv)
        assert caught.value.code == 2


def test_status_without_repo_covers_the_fleet_under_the_root(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    make_origins(tmp_path, monkeypatch, [ALPHA])
    roots = _roots(tmp_path, (ALPHA,))
    monkeypatch.setattr(github, "repo_exists", lambda org, name: True)
    code = vrg_repo_owner.main(["status", "--root", str(roots)])
    assert code == 0
    assert capsys.readouterr().out.startswith(f"{ALPHA}: unowned")


def test_status_text_lines(tmp_path: Path, monkeypatch, capsys) -> None:
    delta = "org/delta"
    origins = make_origins(tmp_path, monkeypatch, [*GROUP, delta])
    monkeypatch.setattr(stale, "_issue_state", lambda ref: "CLOSED" if ref == TASK else "OPEN")
    take.take(epic=EPIC, task=TASK, repos=[ALPHA], run=_run(tmp_path, "r1"))
    origins[GAMMA].set_ref(refs.OWNER_REF, origins[GAMMA].commit(refs.OWNER_FILE, "junk"))
    shutil.rmtree(origins[delta].path)
    code = vrg_repo_owner.main(
        ["status", "--repo", ALPHA, "--repo", BETA, "--repo", GAMMA, "--repo", delta]
    )
    lines = {line.split(":", 1)[0]: line for line in capsys.readouterr().out.splitlines()}
    assert code == 1
    assert "stale: yes (task closed)" in lines[ALPHA]
    assert lines[BETA] == f"{BETA}: unowned"
    assert lines[GAMMA].startswith(f"{GAMMA}: held, error:")
    assert lines[delta].startswith(f"{delta}: error:")


def test_status_issue_read_failure_is_an_error_row(tmp_path: Path, monkeypatch, capsys) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    take.take(epic=EPIC, task=TASK, repos=[ALPHA], run=_run(tmp_path, "r1"))

    def failing(ref: str) -> str:
        msg = f"could not read the state of {ref}"
        raise stale.IssueReadError(msg)

    monkeypatch.setattr(stale, "_issue_state", failing)
    code = vrg_repo_owner.main(["status", "--repo", ALPHA, "--json"])
    (row,) = json.loads(capsys.readouterr().out)
    assert code == 1
    assert row["owned"] is True
    assert row["stale"] is None
    assert "could not read" in row["error"]
    assert vrg_repo_owner.main(["status", "--repo", ALPHA]) == 1
    assert "stale: unknown" in capsys.readouterr().out


def test_gather_needs_a_timezone_aware_now() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        status.gather([], now=datetime(2026, 1, 1))


def test_take_cli_wait_retries_until_the_holder_releases(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    roots = _roots(tmp_path, GROUP)
    refs.take_owner(ALPHA, record((ALPHA,), _run(tmp_path, "r2"), task=OTHER_TASK))

    def release(seconds: float) -> None:
        del seconds
        state = refs.read_owner(ALPHA)
        assert state.sha is not None
        refs.delete_owner(ALPHA, expected=state.sha)

    monkeypatch.setattr(vrg_repo_owner.time, "sleep", release)
    code = vrg_repo_owner.main(_take_args(_run(tmp_path, "r1"), roots, (ALPHA, BETA), "--wait"))
    out = capsys.readouterr().out
    assert code == 0
    assert "waiting: " in out
    assert "taken: org/alpha, org/beta" in out


def test_take_cli_wait_json_prints_only_the_result(tmp_path: Path, monkeypatch, capsys) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    roots = _roots(tmp_path, GROUP)
    refs.take_owner(ALPHA, record((ALPHA,), _run(tmp_path, "r2"), task=OTHER_TASK))

    def release(seconds: float) -> None:
        del seconds
        state = refs.read_owner(ALPHA)
        assert state.sha is not None
        refs.delete_owner(ALPHA, expected=state.sha)

    monkeypatch.setattr(vrg_repo_owner.time, "sleep", release)
    argv = _take_args(_run(tmp_path, "r1"), roots, (ALPHA, BETA), "--wait", "--json")
    code = vrg_repo_owner.main(argv)
    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert out["taken"] == [ALPHA, BETA]
