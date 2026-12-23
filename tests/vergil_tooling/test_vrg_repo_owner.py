"""The ``vrg-repo-owner`` command: take, give-up, handoff, break, status, group and
member (spec §5.2, epic #1818).

Driven through :func:`vergil_tooling.bin.vrg_repo_owner.main`, against local bare origins
(:mod:`tests.vergil_tooling.repo_owner_stubs`) and real clones under a projects root.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import socket
import stat
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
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
from vergil_tooling.lib import (
    coordinated_release,
    epic_audit,
    epics,
    git,
    github,
    identity_mode,
    issue_body,
    proxies,
    trust,
)
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoError
from vergil_tooling.lib.repo_owner import refs, run, stale, status, take
from vergil_tooling.lib.repo_owner.model import OwnerReadError, OwnerRecord, RunIdentity

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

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


def _take_argv(run_dir: Path | str, roots: Path, repos: tuple[str, ...], *extra: str) -> list[str]:
    args = ["take", "--epic", EPIC, "--task", TASK, "--run-dir", str(run_dir)]
    for repo in repos:
        args += ["--repo", repo]
    return [*args, "--root", str(roots), *extra]


def _take_args(run_: RunIdentity, roots: Path, repos: tuple[str, ...], *extra: str) -> list[str]:
    return _take_argv(run_.run_dir, roots, repos, *extra)


def _home(tmp_path: Path, name: str) -> Path:
    """A main clone's home directory under *tmp_path*, with no state made yet."""
    home = tmp_path / name
    home.mkdir(exist_ok=True)
    return home


def _run_dir(home: Path) -> Path:
    """The run directory of task #5354 in the main clone at *home*, not yet made."""
    return home / "build" / ".vergil-state" / "operational" / "5354"


def _run_json(run_dir: Path) -> dict[str, str]:
    data: dict[str, str] = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    return data


def test_take_cli_success_exit_0_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    roots = _roots(tmp_path, GROUP)
    code = vrg_repo_owner.main([*_take_args(_run(tmp_path, "r1"), roots, GROUP, "--json")])
    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert out["taken"] == list(GROUP)
    assert out["held"] == []


def test_missing_main_clone_takes_nothing_exit_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    origins = make_origins(tmp_path, monkeypatch, GROUP)
    roots = _roots(tmp_path, (ALPHA,))
    code = vrg_repo_owner.main(_take_args(_run(tmp_path, "r1"), roots, (ALPHA, BETA)))
    assert code == 1
    assert origins[ALPHA].sha(refs.OWNER_REF) is None
    assert BETA in capsys.readouterr().err


def test_take_cli_exit_3_for_task_hold_names_holder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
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


def test_take_cli_json_lists_every_hold_with_held_by(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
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


def test_take_cli_exit_5_for_unreadable_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    origins = make_origins(tmp_path, monkeypatch, GROUP)
    origins[ALPHA].set_ref(refs.OWNER_REF, origins[ALPHA].commit(refs.OWNER_FILE, "junk"))
    roots = _roots(tmp_path, GROUP)
    code = vrg_repo_owner.main(_take_args(_run(tmp_path, "r1"), roots, (ALPHA, BETA), "--json"))
    out = json.loads(capsys.readouterr().out)
    assert code == 5
    assert [hold["held_by"] for hold in out["held"]] == ["unreadable"]


def test_status_json_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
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


def test_status_unreadable_repo_exit_1_lists_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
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
    args: list[str] = ["handoff", "--run-dir", run_.run_dir]
    for repo in repos:
        args += ["--repo", repo]
    return [*args, "--check"] if check else args


def test_handoff_writes_run_from_run_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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


def test_handoff_refuses_repo_not_bound_to_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    mine = _run(tmp_path, "r1")
    take.take(epic=EPIC, task=TASK, repos=[ALPHA], run=mine)
    refs.take_owner(BETA, record((BETA,), _run(tmp_path, "r2"), task=OTHER_TASK))
    assert vrg_repo_owner.main(_handoff(mine, ALPHA, BETA)) == 1
    assert BETA in capsys.readouterr().err
    assert not Path(mine.run_dir, "handoff.json").exists()


def test_handoff_check_passes_for_same_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    mine = _run(tmp_path, "r1")
    take.take(epic=EPIC, task=TASK, repos=[ALPHA], run=mine)
    assert vrg_repo_owner.main(_handoff(mine, ALPHA)) == 0
    assert vrg_repo_owner.main(_handoff(mine, ALPHA, check=True)) == 0


def test_handoff_check_fails_for_other_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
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


def test_handoff_check_fails_without_handoff_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_origins(tmp_path, monkeypatch, [ALPHA])
    roots = _roots(tmp_path, (ALPHA,))
    monkeypatch.setattr(github, "repo_exists", lambda org, name: True)
    code = vrg_repo_owner.main(["status", "--root", str(roots)])
    assert code == 0
    assert capsys.readouterr().out.startswith(f"{ALPHA}: unowned")


def test_status_text_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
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


def test_status_issue_read_failure_is_an_error_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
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


def test_take_cli_wait_json_prints_only_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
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
    argv = _take_args(_run(tmp_path, "r1"), roots, (ALPHA, BETA), "--wait", "--json")
    code = vrg_repo_owner.main(argv)
    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert out["taken"] == [ALPHA, BETA]


def test_take_creates_run_json_when_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    roots = _roots(tmp_path, GROUP)
    run_dir = _run_dir(_home(tmp_path, "r1"))
    assert vrg_repo_owner.main(_take_argv(run_dir, roots, GROUP)) == 0
    assert "taken: " in capsys.readouterr().out
    data = _run_json(run_dir)
    assert data == {
        "identity": identity_mode.IdentityMode.HUMAN.value,
        "host": socket.gethostname(),
        "run_dir": str(run_dir),
        "token": data["token"],
    }
    assert len(data["token"]) == 32
    assert stat.S_IMODE((run_dir / "run.json").stat().st_mode) == 0o600
    assert stat.S_IMODE(run_dir.stat().st_mode) == 0o700


def test_take_reads_existing_run_json_and_keeps_its_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origins = make_origins(tmp_path, monkeypatch, GROUP)
    roots = _roots(tmp_path, GROUP)
    run_dir = _run_dir(_home(tmp_path, "r1"))
    assert vrg_repo_owner.main(_take_argv(run_dir, roots, (ALPHA,))) == 0
    token = _run_json(run_dir)["token"]
    assert vrg_repo_owner.main(_take_argv(run_dir, roots, (BETA,))) == 0
    assert _run_json(run_dir)["token"] == token
    state = refs.read_owner(BETA)
    assert state.record is not None
    assert state.record.run.token == token
    assert origins[BETA].sha(refs.OWNER_REF) is not None


def test_take_after_lost_run_directory_is_held_by_the_earlier_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    roots = _roots(tmp_path, GROUP)
    earlier = _run(tmp_path, "r1")
    take.take(epic=EPIC, task=TASK, repos=[ALPHA], run=earlier)
    shutil.rmtree(earlier.run_dir)
    code = vrg_repo_owner.main(_take_args(earlier, roots, (ALPHA, BETA), "--json"))
    out = json.loads(capsys.readouterr().out)
    assert code == 4
    assert [(hold["repo"], hold["held_by"]) for hold in out["held"]] == [(ALPHA, "run")]
    assert _run_json(Path(earlier.run_dir))["token"] != earlier.token


def test_take_refuses_a_symlinked_level_and_creates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    roots = _roots(tmp_path, GROUP)
    home = _home(tmp_path, "r1")
    state = home / "build" / ".vergil-state"
    state.mkdir(parents=True, mode=0o700)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (state / "operational").symlink_to(elsewhere, target_is_directory=True)
    assert vrg_repo_owner.main(_take_argv(_run_dir(home), roots, (ALPHA,))) == 1
    assert "symlink" in capsys.readouterr().err
    assert list(elsewhere.iterdir()) == []


def test_take_refuses_a_build_symlink_and_creates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    roots = _roots(tmp_path, GROUP)
    home = _home(tmp_path, "r1")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (home / "build").symlink_to(elsewhere, target_is_directory=True)
    assert vrg_repo_owner.main(_take_argv(_run_dir(home), roots, (ALPHA,))) == 1
    assert "symlink" in capsys.readouterr().err
    assert list(elsewhere.iterdir()) == []


def test_take_refuses_a_run_directory_with_mode_755_and_repairs_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    roots = _roots(tmp_path, GROUP)
    run_dir = _run_dir(_home(tmp_path, "r1"))
    run_dir.parent.mkdir(parents=True, mode=0o700)
    run_dir.mkdir(mode=0o700)
    run_dir.chmod(0o755)
    assert vrg_repo_owner.main(_take_argv(run_dir, roots, (ALPHA,))) == 1
    assert "has mode 755" in capsys.readouterr().err
    assert not (run_dir / "run.json").exists()
    assert stat.S_IMODE(run_dir.stat().st_mode) == 0o755


def test_take_refuses_a_run_directory_not_of_the_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    roots = _roots(tmp_path, GROUP)
    home = _home(tmp_path, "r1")
    for run_dir in (
        tmp_path / "elsewhere" / "5354",
        home / "build" / "5354",
        _run_dir(home).parent / "05354",
        Path("build", ".vergil-state", "operational", "5354"),
    ):
        assert vrg_repo_owner.main(_take_argv(run_dir, roots, (ALPHA,))) == 1
    assert not (tmp_path / "elsewhere").exists()
    assert not (home / "build").exists()


def test_take_refuses_a_run_json_that_is_not_a_regular_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    roots = _roots(tmp_path, GROUP)
    run_dir = _run_dir(_home(tmp_path, "r1"))
    assert vrg_repo_owner.main(_take_argv(run_dir, roots, (ALPHA,))) == 0
    decoy = tmp_path / "decoy.json"
    decoy.write_text("{}", encoding="utf-8")
    (run_dir / "run.json").unlink()
    (run_dir / "run.json").symlink_to(decoy)
    assert vrg_repo_owner.main(_take_argv(run_dir, roots, (BETA,))) == 1
    assert "not a regular file" in capsys.readouterr().err
    assert decoy.read_text(encoding="utf-8") == "{}"


def test_load_or_create_in_refuses_an_identity_naming_another_run_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = _run_dir(_home(tmp_path, "r1"))
    other = RunIdentity(
        identity="human", host="host-a", run_dir=str(tmp_path / "elsewhere"), token="t"
    )
    monkeypatch.setattr(run, "load_or_create", lambda main_clone, task: other)
    with pytest.raises(run.RunDirError, match="is not where its run identity is recorded"):
        run.load_or_create_in(run_dir)


def test_give_up_and_handoff_fail_without_run_json_and_create_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_origins(tmp_path, monkeypatch, GROUP)
    mine = _run(tmp_path, "r1")
    take.take(epic=EPIC, task=TASK, repos=[ALPHA], run=mine)
    run_dir = Path(mine.run_dir)
    (run_dir / "run.json").unlink()
    before = sorted(entry.name for entry in run_dir.iterdir())
    give_up = ["give-up", "--task", TASK, "--run-dir", str(run_dir), "--repo", ALPHA]
    assert vrg_repo_owner.main(give_up) == 1
    assert "run.json" in capsys.readouterr().err
    assert vrg_repo_owner.main(_handoff(mine, ALPHA)) == 1
    assert vrg_repo_owner.main(_handoff(mine, ALPHA, check=True)) == 1
    assert sorted(entry.name for entry in run_dir.iterdir()) == before
    assert refs.read_owner(ALPHA).sha is not None


# The group and member commands (spec §5.4): the coordinated release task is _GROUP,
# filed under _PRIMARY; _MEMBER is its member in org/tooling, whose line is _LINE.
_PRIMARY = "org/.github#1000"
_GROUP = "org/.github#900"
_OTHER = "org/.github#901"
_MEMBER = "org/tooling#10"
_OTHER_MEMBER = "org/other#20"
_LINE = f"Coordinated release: {_GROUP}"


def _ref(slug: str) -> epics.IssueRef:
    return epics.parse_issue_ref(slug, default_repo="")


def _group(task: str = _GROUP, members: tuple[str, ...] = (_MEMBER,)) -> coordinated_release.Group:
    by_repo: dict[str, tuple[str, ...]] = {}
    for member in members:
        repo = member.rsplit("#", 1)[0]
        by_repo[repo] = (*by_repo.get(repo, ()), member)
    return coordinated_release.Group(
        task=task,
        members=tuple(sorted(members)),
        repos=tuple(sorted(by_repo)),
        by_repo=by_repo,
    )


def _held(task: str) -> refs.OwnerState:
    """The ownership of org/tooling, taken for *task* by a run."""
    record = OwnerRecord(
        epic=_PRIMARY,
        task=task,
        group=("org/tooling",),
        run=RunIdentity("someone", "host", "/run", "token"),
        taken_at="2026-11-29T00:00:00+00:00",
    )
    return refs.OwnerState(sha="abc123", record=record, error="")


@pytest.fixture
def members(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The bodies, owners and groups the group and member commands read, stubbed.

    A test sets ``bodies`` (by ref), ``owners`` (by repo) and ``groups`` (by coordinated
    release task); ``writes`` collects each body the member command writes. ``scope`` is
    the org the active ``target_org`` names, and ``io_scopes`` records the scope in effect
    at each body read and write.
    """
    env = SimpleNamespace(
        bodies={}, owners={}, groups={}, writes=[], scope=None, io_scopes=[], write_error=None
    )

    @contextlib.contextmanager
    def target_org(org: str | None) -> Generator[None]:
        previous = env.scope
        env.scope = org
        try:
            yield
        finally:
            env.scope = previous

    def read_body(owner: str, repo: str, number: int, *, authors: object = None) -> str:
        env.io_scopes.append(env.scope)
        body: str = env.bodies[f"{owner}/{repo}#{number}"]
        return body

    def write_body(owner: str, repo: str, number: int, body: str) -> None:
        env.io_scopes.append(env.scope)
        if env.write_error is not None:
            raise env.write_error
        env.bodies[f"{owner}/{repo}#{number}"] = body
        env.writes.append(body)

    def read_owner(repo: str) -> refs.OwnerState:
        owner: refs.OwnerState = env.owners.get(
            repo, refs.OwnerState(sha=None, record=None, error="")
        )
        return owner

    monkeypatch.setattr(github, "target_org", target_org)
    monkeypatch.setattr(issue_body, "read_body", read_body)
    monkeypatch.setattr(issue_body, "write_body", write_body)
    monkeypatch.setattr(epics, "task_epic", lambda _task: SimpleNamespace(epic=_ref(_PRIMARY)))
    monkeypatch.setattr(coordinated_release, "find_group", lambda _epic, task: env.groups[task])
    monkeypatch.setattr(coordinated_release, "check_group", lambda _group: None)
    monkeypatch.setattr(refs, "read_owner", read_owner)
    return env


def test_member_set_writes_line(members: SimpleNamespace) -> None:
    members.bodies[_MEMBER] = "Intro\n"
    members.groups[_GROUP] = _group()
    rc = vrg_repo_owner.main(["member", "--task", _MEMBER, "--set", _GROUP])
    assert rc == 0
    assert members.writes == [f"Intro\n\n{_LINE}\n"]


@pytest.mark.parametrize(
    "exc",
    [
        ForgejoError(500, "PATCH", "/repos/org/tooling/issues/10", "the forge is down"),
        ForgeCredentialError("the forge token /h/forge-token holds no token"),
    ],
)
def test_member_forge_write_failure_is_named_without_the_body(
    members: SimpleNamespace, capsys: pytest.CaptureFixture[str], exc: Exception
) -> None:
    members.bodies[_MEMBER] = "Intro\n"
    members.groups[_GROUP] = _group()
    members.write_error = exc
    rc = vrg_repo_owner.main(["member", "--task", _MEMBER, "--set", _GROUP])
    assert rc == vrg_repo_owner.EXIT_ERROR
    assert members.writes == []
    err = capsys.readouterr().err
    assert (
        f"vrg-repo-owner: {_MEMBER}: the line may not have been written ({exc}); "
        "re-read the issue to confirm"
    ) in err
    assert "Intro" not in err
    assert "Traceback" not in err


def test_member_clear_removes_line(members: SimpleNamespace) -> None:
    members.bodies[_MEMBER] = f"Intro\n\n{_LINE}\n"
    members.groups[_GROUP] = _group()
    rc = vrg_repo_owner.main(["member", "--task", _MEMBER, "--clear"])
    assert rc == 0
    assert members.writes == ["Intro\n"]


def test_member_same_line_no_write(members: SimpleNamespace) -> None:
    # Already carrying the requested line: exit 0, no write, and no group is read.
    members.bodies[_MEMBER] = f"Intro\n\n{_LINE}\n"
    rc = vrg_repo_owner.main(["member", "--task", _MEMBER, "--set", _GROUP])
    assert rc == 0
    assert members.writes == []


_FOREIGN_MEMBER = "other/tooling#10"


def test_member_set_reads_and_writes_in_the_members_org_scope(members: SimpleNamespace) -> None:
    # A member in another org is read and written with that org's token, not the cwd's.
    members.bodies[_FOREIGN_MEMBER] = "Intro\n"
    members.groups[_GROUP] = _group(members=(_FOREIGN_MEMBER,))
    rc = vrg_repo_owner.main(["member", "--task", _FOREIGN_MEMBER, "--set", _GROUP])
    assert rc == 0
    assert members.writes == [f"Intro\n\n{_LINE}\n"]
    assert members.io_scopes == ["other", "other"]


def test_member_clear_reads_and_writes_in_the_members_org_scope(members: SimpleNamespace) -> None:
    members.bodies[_FOREIGN_MEMBER] = f"Intro\n\n{_LINE}\n"
    members.groups[_GROUP] = _group(members=(_FOREIGN_MEMBER,))
    rc = vrg_repo_owner.main(["member", "--task", _FOREIGN_MEMBER, "--clear"])
    assert rc == 0
    assert members.writes == ["Intro\n"]
    assert members.io_scopes == ["other", "other"]


def test_member_refused_once_group_taken(
    members: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    members.bodies[_MEMBER] = "Intro\n"
    members.groups[_GROUP] = _group()
    members.owners["org/tooling"] = _held(_GROUP)
    rc = vrg_repo_owner.main(["member", "--task", _MEMBER, "--set", _GROUP])
    assert rc == 3
    assert members.writes == []
    err = capsys.readouterr().err
    assert "org/tooling" in err
    assert _GROUP in err


def test_member_clear_refused_once_old_group_taken(
    members: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    # The line being removed names a group that is taken: the refusal holds for it too.
    members.bodies[_MEMBER] = f"Intro\n\n{_LINE}\n"
    members.groups[_GROUP] = _group()
    members.owners["org/tooling"] = _held(_GROUP)
    rc = vrg_repo_owner.main(["member", "--task", _MEMBER, "--clear"])
    assert rc == 3
    assert members.writes == []
    assert _GROUP in capsys.readouterr().err


def test_member_refused_on_unreadable_owner(
    members: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    members.bodies[_MEMBER] = "Intro\n"
    members.groups[_GROUP] = _group()
    members.owners["org/tooling"] = refs.OwnerState(
        sha="abc123", record=None, error="refs/vergil/repo-owner is unreadable"
    )
    rc = vrg_repo_owner.main(["member", "--task", _MEMBER, "--set", _GROUP])
    assert rc == 3
    assert members.writes == []
    assert "org/tooling" in capsys.readouterr().err


def test_member_untrusted_body_exits_1(
    members: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def untrusted(owner: str, repo: str, number: int, *, authors: object = None) -> str:
        item = trust.Skipped(
            repo=f"{owner}/{repo}",
            number=number,
            kind="issue",
            login="someone",
            at="",
            field="body",
            cause=trust.UNTRUSTED,
        )
        raise trust.UntrustedContentError(item, "the body's author holds no role")

    monkeypatch.setattr(issue_body, "read_body", untrusted)
    with pytest.raises(SystemExit) as caught:
        vrg_repo_owner.main(["member", "--task", _MEMBER, "--set", _GROUP])
    assert caught.value.code == 1
    assert members.writes == []


def test_member_json_reports_the_action(
    members: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    members.bodies[_MEMBER] = "Intro\n"
    members.groups[_GROUP] = _group()
    rc = vrg_repo_owner.main(["member", "--task", _MEMBER, "--set", _GROUP, "--json"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out) == {
        "task": _MEMBER,
        "action": "set",
        "line": _LINE,
    }


def test_member_set_replaces_the_line(members: SimpleNamespace) -> None:
    members.bodies[_MEMBER] = f"Intro\n\nCoordinated release: {_OTHER}\n"
    members.groups[_OTHER] = _group(task=_OTHER)
    members.groups[_GROUP] = _group()
    rc = vrg_repo_owner.main(["member", "--task", _MEMBER, "--set", _GROUP, "--json"])
    assert rc == 0
    assert members.writes == [f"Intro\n\n{_LINE}\n"]


def test_member_set_on_an_empty_body_writes_only_the_line(members: SimpleNamespace) -> None:
    members.bodies[_MEMBER] = ""
    members.groups[_GROUP] = _group()
    rc = vrg_repo_owner.main(["member", "--task", _MEMBER, "--set", _GROUP])
    assert rc == 0
    assert members.writes == [f"{_LINE}\n"]


def test_member_set_not_refused_by_another_groups_owner(members: SimpleNamespace) -> None:
    # Only the group's own task refuses: a repo owned by some other task does not.
    members.bodies[_MEMBER] = "Intro\n"
    members.groups[_GROUP] = _group()
    members.owners["org/tooling"] = _held(_OTHER)
    rc = vrg_repo_owner.main(["member", "--task", _MEMBER, "--set", _GROUP])
    assert rc == 0
    assert members.writes == [f"Intro\n\n{_LINE}\n"]


def test_member_refused_when_owner_cannot_be_read(
    members: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    members.bodies[_MEMBER] = "Intro\n"
    members.groups[_GROUP] = _group()

    def unreadable(repo: str) -> refs.OwnerState:
        msg = "cannot tell whether the ownership ref is present"
        raise OwnerReadError(msg)

    monkeypatch.setattr(refs, "read_owner", unreadable)
    rc = vrg_repo_owner.main(["member", "--task", _MEMBER, "--set", _GROUP])
    assert rc == 3
    assert members.writes == []
    assert "org/tooling" in capsys.readouterr().err


def test_member_refused_when_group_task_has_no_epic(
    members: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    members.bodies[_MEMBER] = "Intro\n"
    monkeypatch.setattr(epics, "task_epic", lambda _task: SimpleNamespace(epic=None))
    rc = vrg_repo_owner.main(["member", "--task", _MEMBER, "--set", _GROUP])
    assert rc == 1
    assert members.writes == []
    assert f"{_GROUP} is not filed under an epic" in capsys.readouterr().err


def test_member_repeated_line_exits_1(
    members: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    members.bodies[_MEMBER] = f"{_LINE}\n{_LINE}\n"
    rc = vrg_repo_owner.main(["member", "--task", _MEMBER, "--clear"])
    assert rc == 1
    assert members.writes == []
    assert "2 'Coordinated release:' lines" in capsys.readouterr().err


def test_group_cli_member_that_moved_exits_1(
    members: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A member whose line now names another group no longer belongs to this one.
    members.groups[_GROUP] = _group(members=(_MEMBER,))
    monkeypatch.setattr(
        coordinated_release, "line_of", lambda _ref: f"Coordinated release: {_OTHER}"
    )
    rc = vrg_repo_owner.main(["group", "--epic", _PRIMARY, "--task", _GROUP])
    assert rc == 1
    assert f"{_MEMBER} no longer names {_GROUP}" in capsys.readouterr().err


def test_group_cli_prints_members_repos_and_lines(
    members: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    members.groups[_GROUP] = _group(members=(_MEMBER, _OTHER_MEMBER))
    monkeypatch.setattr(coordinated_release, "line_of", lambda _ref: _LINE)
    rc = vrg_repo_owner.main(["group", "--epic", _PRIMARY, "--task", _GROUP])
    assert rc == 0
    out = capsys.readouterr().out.splitlines()
    assert f"group {_GROUP}" in out
    assert f"member {_MEMBER}: {_LINE}" in out
    assert f"member {_OTHER_MEMBER}: {_LINE}" in out
    assert f"repo org/tooling: {_MEMBER}" in out
    assert f"repo org/other: {_OTHER_MEMBER}" in out


def test_group_cli_json_lists_the_group(
    members: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    members.groups[_GROUP] = _group(members=(_MEMBER,))
    monkeypatch.setattr(coordinated_release, "line_of", lambda _ref: _LINE)
    rc = vrg_repo_owner.main(["group", "--epic", _PRIMARY, "--task", _GROUP, "--json"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out) == {
        "task": _GROUP,
        "members": [{"ref": _MEMBER, "line": _LINE}],
        "repos": ["org/tooling"],
        "by_repo": {"org/tooling": [_MEMBER]},
    }


def test_group_cli_group_error_exits_1_naming_repo(
    members: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    members.groups[_GROUP] = _group(members=(_MEMBER, _OTHER_MEMBER))

    def refused(_group: object) -> None:
        raise coordinated_release.GroupError("org/tooling: 2 tasks are not one release group")

    monkeypatch.setattr(coordinated_release, "check_group", refused)
    rc = vrg_repo_owner.main(["group", "--epic", _PRIMARY, "--task", _GROUP])
    assert rc == 1
    assert "org/tooling" in capsys.readouterr().err


def test_group_cli_untrusted_line_exits_1(
    members: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    members.groups[_GROUP] = _group()

    def untrusted(ref: str) -> str:
        item = trust.Skipped(
            repo="org/tooling",
            number=10,
            kind="issue",
            login="someone",
            at="",
            field="body",
            cause=trust.UNTRUSTED,
        )
        raise trust.UntrustedContentError(item, "the body's author holds no role")

    monkeypatch.setattr(coordinated_release, "line_of", untrusted)
    with pytest.raises(SystemExit) as caught:
        vrg_repo_owner.main(["group", "--epic", _PRIMARY, "--task", _GROUP])
    assert caught.value.code == 1


def _listing_api_error() -> github.GitHubAPIError:
    return github.GitHubAPIError(1, ["gh", "api", "graphql"], "", "HTTP 502: Bad Gateway")


def test_group_cli_api_error_exits_1_naming_the_epic(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The epic's tasks cannot be listed: a named error and exit 1, never a traceback.
    def failing(_epic: epics.IssueRef) -> list[epics.ChildState]:
        raise _listing_api_error()

    monkeypatch.setattr(epic_audit, "epic_children", failing)
    rc = vrg_repo_owner.main(["group", "--epic", _PRIMARY, "--task", _GROUP])
    assert rc == 1
    err = capsys.readouterr().err
    assert _PRIMARY in err
    assert "HTTP 502" in err


def test_member_api_error_exits_1_naming_the_epic(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The owner check reads the group, and the group's tasks cannot be listed.
    def failing(_epic: epics.IssueRef) -> list[epics.ChildState]:
        raise _listing_api_error()

    monkeypatch.setattr(github, "target_org", lambda _org: contextlib.nullcontext())
    monkeypatch.setattr(issue_body, "read_body", lambda *_args, **_kwargs: "Intro\n")
    monkeypatch.setattr(epics, "task_epic", lambda _task: SimpleNamespace(epic=_ref(_PRIMARY)))
    monkeypatch.setattr(epic_audit, "epic_children", failing)
    rc = vrg_repo_owner.main(["member", "--task", _MEMBER, "--set", _GROUP])
    assert rc == 1
    err = capsys.readouterr().err
    assert _PRIMARY in err
    assert "HTTP 502" in err


# The read errors on the group's read path (#5611). Each is injected at the real read that raises
# it: the task listing, a proxy's trusted comments, or a proxy's Primary: line. ``member --set``
# reads the same group for its owner check, so each error is checked through both commands.
_PROXY = "org/.github#50"
_OTHER_PRIMARY = "org/.github#999"
_COMMAND_ARGV = {
    "group": ["group", "--epic", _PRIMARY, "--task", _GROUP],
    "member": ["member", "--task", _MEMBER, "--set", _GROUP],
}


def _item() -> trust.Skipped:
    return trust.Skipped(
        repo="org/.github",
        number=50,
        kind="issue",
        login="someone",
        at="",
        field="body",
        cause=trust.UNTRUSTED,
    )


def _no_installation(monkeypatch: pytest.MonkeyPatch) -> None:
    def listing(_epic: epics.IssueRef) -> list[epics.ChildState]:
        raise github.NoInstallationError("org", ["org/other"])

    monkeypatch.setattr(epics, "child_states", listing)


def _app_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    def listing(_epic: epics.IssueRef) -> list[epics.ChildState]:
        raise github.AppAuthError("org", "123", Path("/keys/app.pem"), "the key was rejected")

    monkeypatch.setattr(epics, "child_states", listing)


def _untrusted_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    def primary_of(_proxy: epics.IssueRef) -> epics.IssueRef:
        raise trust.UntrustedContentError(_item(), "the body's author holds no role")

    monkeypatch.setattr(epics, "child_states", lambda _epic: [])
    monkeypatch.setattr(proxies, "proxies_of", lambda _primary: (_ref(_PROXY),))
    monkeypatch.setattr(proxies, "primary_of", primary_of)


def _trust_read(monkeypatch: pytest.MonkeyPatch) -> None:
    def proxies_of(_primary: epics.IssueRef) -> tuple[epics.IssueRef, ...]:
        raise trust.TrustReadError("gh api graphql", "the comments were cut short")

    monkeypatch.setattr(epics, "child_states", lambda _epic: [])
    monkeypatch.setattr(proxies, "proxies_of", proxies_of)


def _broken_proxy_link(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(epics, "child_states", lambda _epic: [])
    monkeypatch.setattr(proxies, "proxies_of", lambda _primary: (_ref(_PROXY),))
    monkeypatch.setattr(proxies, "primary_of", lambda _proxy: _ref(_OTHER_PRIMARY))


def _unreadable_blockers(monkeypatch: pytest.MonkeyPatch) -> None:
    def listing(_epic: epics.IssueRef) -> list[epics.ChildState]:
        raise epics.NativeBlockersReadError(f"no blockedBy list for {_PRIMARY}: None")

    monkeypatch.setattr(epics, "child_states", listing)


def _prepare_member(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(issue_body, "read_body", lambda *_args, **_kwargs: "Intro\n")
    monkeypatch.setattr(epics, "task_epic", lambda _task: SimpleNamespace(epic=_ref(_PRIMARY)))


@pytest.mark.parametrize("command", ["group", "member"])
@pytest.mark.parametrize(
    ("install", "fragment"),
    [
        pytest.param(_no_installation, "has no installation for owner 'org'", id="no-installation"),
        pytest.param(_app_auth, "the key was rejected", id="app-auth"),
        pytest.param(_untrusted_proxy, "stopped before any write", id="untrusted-content"),
        pytest.param(_trust_read, "the comments were cut short", id="trust-read"),
    ],
)
def test_group_and_member_cli_boundary_errors_exit_1(
    command: str,
    install: Callable[[pytest.MonkeyPatch], None],
    fragment: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # These escape main to the cli_main boundary: one line on stderr, exit 1, no traceback.
    if command == "member":
        _prepare_member(monkeypatch)
    install(monkeypatch)
    with pytest.raises(SystemExit) as caught:
        vrg_repo_owner.main(_COMMAND_ARGV[command])
    assert caught.value.code == 1
    err = capsys.readouterr().err
    assert err.startswith("vrg-repo-owner: ")
    assert fragment in err


@pytest.mark.parametrize("command", ["group", "member"])
@pytest.mark.parametrize(
    ("install", "fragment"),
    [
        pytest.param(_broken_proxy_link, "names org/.github#999", id="proxy-link"),
        pytest.param(_unreadable_blockers, "no blockedBy list", id="native-blockers"),
    ],
)
def test_group_and_member_read_errors_exit_1_naming_the_epic(
    command: str,
    install: Callable[[pytest.MonkeyPatch], None],
    fragment: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Converted to a GroupError that names the epic: a named message on stderr, exit 1.
    if command == "member":
        _prepare_member(monkeypatch)
    install(monkeypatch)
    rc = vrg_repo_owner.main(_COMMAND_ARGV[command])
    assert rc == 1
    err = capsys.readouterr().err
    assert err.startswith(f"vrg-repo-owner: {_PRIMARY}: ")
    assert fragment in err
