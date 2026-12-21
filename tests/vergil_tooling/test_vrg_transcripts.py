from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.vergil_tooling.planning_home_world import (
    configure_forge,
    forge_hosted_home,
    make_clone,
    no_forge_configured,
)
from tests.vergil_tooling.transcript_world import (
    AUTHORS,
    NOW,
    World,
    install,
    make_paths,
    make_session,
    sid,
    workspace_slug,
)
from vergil_tooling.bin import vrg_transcripts
from vergil_tooling.lib import (
    identity_mode,
    platform_env,
    session_store,
    shared_paths,
    trusted_authors,
)
from vergil_tooling.lib import transcript_sweep as ts
from vergil_tooling.lib.shared_paths import SharedPaths, SharedPathsError
from vergil_tooling.lib.trusted_authors import TrustedAuthorsNotConfiguredError


@pytest.fixture(autouse=True)
def _no_forge(monkeypatch: pytest.MonkeyPatch) -> None:
    """No forge is configured here, so the sweep and archive read GitHub as they always have."""
    no_forge_configured(monkeypatch)


@pytest.fixture()
def paths(tmp_path: Path) -> SharedPaths:
    return make_paths(tmp_path)


@pytest.fixture()
def env(paths: SharedPaths, monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setattr(platform_env, "is_cloud", lambda: False)
    monkeypatch.setattr(shared_paths, "load_shared_paths", lambda: paths)
    monkeypatch.setattr(trusted_authors, "load_trusted_authors", lambda: AUTHORS)
    monkeypatch.setattr(session_store, "open_session_ids", lambda _claude_dir: set())
    monkeypatch.setattr(vrg_transcripts, "_now", lambda: NOW)
    return install(monkeypatch)


def _empty_report(
    *,
    archived: dict[str, tuple[int, int]] | None = None,
    deleted: int = 0,
    off_convention: list[str] | None = None,
    failures: list[str] | None = None,
    stopped: str | None = None,
) -> ts.SweepReport:
    return ts.SweepReport(
        archived=archived if archived is not None else {},
        deleted=deleted,
        off_convention=off_convention if off_convention is not None else [],
        skipped=[],
        failures=failures if failures is not None else [],
        stopped=stopped,
    )


@pytest.mark.parametrize("argv", [["sweep"], ["archive", "org/.github#7"], ["list"]])
def test_refuses_on_cloud_box(
    argv: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(platform_env, "is_cloud", lambda: True)

    def forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("read on a cloud box")

    monkeypatch.setattr(shared_paths, "load_shared_paths", forbidden)
    monkeypatch.setattr(trusted_authors, "load_trusted_authors", forbidden)
    monkeypatch.setattr(ts, "sweep", forbidden)
    assert vrg_transcripts.main(argv) == 1
    err = capsys.readouterr().err
    assert "only on the Mac" in err
    assert "cloud" in err


def test_exit_codes_and_json(
    env: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    reports = {
        "clean": _empty_report(archived={"epic-7": (2, 300)}, deleted=3, off_convention=["x"]),
        "failed": _empty_report(failures=["epic-implement-9: boom"]),
    }
    current = {"name": "clean"}
    monkeypatch.setattr(ts, "sweep", lambda *_a, **_k: reports[current["name"]])
    assert vrg_transcripts.main(["sweep", "--org", "org"]) == 0
    text = capsys.readouterr().out
    assert "org" in text
    assert "epic-7" in text
    assert vrg_transcripts.main(["sweep", "--org", "org", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["orgs"]["org"]["archived"]["epic-7"] == {"sessions": 2, "bytes": 300}
    assert data["orgs"]["org"]["deleted"] == 3
    assert data["stopped"] is None
    current["name"] = "failed"
    assert vrg_transcripts.main(["sweep", "--org", "org"]) == 1
    assert "epic-implement-9: boom" in capsys.readouterr().out
    assert vrg_transcripts.main(["sweep", "--org", "org", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["orgs"]["org"]["failures"] == [
        "epic-implement-9: boom"
    ]


def test_sweep_stopped_prints_partial_report(
    env: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[str] = []

    def fake(_paths: object, org: str, **_k: object) -> ts.SweepReport:
        calls.append(org)
        if org == "org":
            raise ts.SweepStopped(_empty_report(deleted=2, stopped="AppAuthError: rejected"))
        return _empty_report()

    monkeypatch.setattr(ts, "sweep", fake)
    assert vrg_transcripts.main(["sweep"]) == 1
    assert calls == ["org"]
    out = capsys.readouterr()
    assert "AppAuthError: rejected" in out.out + out.err
    assert (out.out + out.err).count("AppAuthError: rejected") == 1


def test_sweep_every_vergil_org(
    env: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[str] = []

    def fake(_paths: object, org: str, **kwargs: object) -> ts.SweepReport:
        calls.append(org)
        assert kwargs["authors"] is AUTHORS
        return _empty_report(failures=["boom"] if org == "org" else [])

    monkeypatch.setattr(ts, "sweep", fake)
    assert vrg_transcripts.main(["sweep"]) == 1
    assert calls == ["org", "other"]
    out = capsys.readouterr().out
    assert "org" in out
    assert "other" in out
    calls.clear()
    assert vrg_transcripts.main(["sweep", "--org", "other"]) == 0
    assert calls == ["other"]


def test_sweep_refuses_absent_live_store(
    env: World, paths: SharedPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    paths.live_store.rmdir()
    assert vrg_transcripts.main(["sweep"]) == 1
    err = capsys.readouterr().err
    assert str(paths.live_store) in err


def test_shared_paths_error_stops(
    env: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse() -> None:
        msg = "no shared-paths.toml: run `vrg-vm update --all`"
        raise SharedPathsError(msg)

    monkeypatch.setattr(shared_paths, "load_shared_paths", refuse)
    assert vrg_transcripts.main(["list"]) == 1
    assert "shared-paths.toml" in capsys.readouterr().err


def test_trusted_authors_failure_stops(
    env: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse() -> None:
        msg = "no trusted authors configured"
        raise TrustedAuthorsNotConfiguredError(msg)

    monkeypatch.setattr(trusted_authors, "load_trusted_authors", refuse)
    assert vrg_transcripts.main(["sweep"]) == 1
    assert "no trusted authors configured" in capsys.readouterr().err


def test_archive_refuses_open_item(
    env: World, paths: SharedPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    env.add(7, state="OPEN")
    make_session(paths, 1, "epic-implement-7:org/.github", 30)
    assert vrg_transcripts.main(["archive", "org/.github#7"]) == 1
    assert "open" in capsys.readouterr().err
    assert (paths.live_store / workspace_slug(paths) / f"{sid(1)}.jsonl").exists()


def test_archive_refuses_planning_without_planned_as(
    env: World, paths: SharedPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    env.add(3, state="CLOSED", reason="completed", epic="not-epic")
    make_session(paths, 1, "epic-create-3:org/.github", 30)
    assert vrg_transcripts.main(["archive", "org/.github#3"]) == 1
    assert "Planned as" in capsys.readouterr().err
    assert (paths.live_store / workspace_slug(paths) / f"{sid(1)}.jsonl").exists()


def test_archive_refuses_a_bad_ref(env: World, capsys: pytest.CaptureFixture[str]) -> None:
    assert vrg_transcripts.main(["archive", "not-a-ref"]) == 1
    assert "not an issue ref" in capsys.readouterr().err


def test_archive_moves_closed_epic(
    env: World,
    paths: SharedPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env.add(7, state="CLOSED")
    make_session(paths, 1, "epic-implement-7:org/.github", 30)
    make_session(paths, 2, "epic-implement-7:org/.github", 100)
    make_session(paths, 3, "epic-implement-7:org/.github", 2)
    monkeypatch.setattr(session_store, "open_session_ids", lambda _claude_dir: {sid(2)})
    assert vrg_transcripts.main(["archive", "org/.github#7"]) == 0
    live = paths.live_store / workspace_slug(paths)
    assert not (live / f"{sid(1)}.jsonl").exists()
    assert (live / f"{sid(2)}.jsonl").exists()
    assert (live / f"{sid(3)}.jsonl").exists()
    archived = paths.archive_root / "org" / "epic-7" / "implement" / workspace_slug(paths)
    assert (archived / f"{sid(1)}.jsonl").is_file()
    assert "epic-7" in capsys.readouterr().out


def test_archive_moves_planning_under_epic(env: World, paths: SharedPaths) -> None:
    env.add(3, state="CLOSED", reason="completed", comments=["Planned as org/.github#9"])
    env.items[3].epic = "not-epic"
    env.add(9)
    make_session(paths, 1, "epic-create-3:org/.github", 30)
    make_session(paths, 2, "epic-create-3:org/.github", 2)
    assert vrg_transcripts.main(["archive", "org/.github#3"]) == 0
    live = paths.live_store / workspace_slug(paths)
    assert not (live / f"{sid(1)}.jsonl").exists()
    assert (live / f"{sid(2)}.jsonl").exists()
    archived = paths.archive_root / "org" / "epic-9" / "create" / workspace_slug(paths)
    assert (archived / f"{sid(1)}.jsonl").is_file()


def test_archive_failure_exits_1(
    env: World, paths: SharedPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    from vergil_tooling.lib import github

    env.add(7, state="CLOSED")
    env.status_errors[7] = github.GitHubAPIError(1, ("gh",), "", "HTTP 502")
    make_session(paths, 1, "epic-implement-7:org/.github", 30)
    assert vrg_transcripts.main(["archive", "org/.github#7"]) == 1
    assert "epic-implement-7" in capsys.readouterr().out


def test_list_prints_the_archive(
    env: World, paths: SharedPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    env.add(7, state="CLOSED")
    make_session(paths, 1, "epic-implement-7:org/.github", 30)
    ts.sweep(paths, "org", now=NOW, open_ids=set(), authors=AUTHORS)
    assert vrg_transcripts.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "epic-7" in out
    assert vrg_transcripts.main(["list", "--org", "org", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["org"][0]["item"] == "epic-7"
    assert data["org"][0]["sessions"] == 1
    assert data["org"][0]["bytes"] > 0
    assert vrg_transcripts.main(["list", "--org", "other", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"other": []}


def test_no_identity_mode_check(env: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(identity_mode, "is_agent", lambda: True)
    monkeypatch.setattr(identity_mode, "any_agent_signal", lambda: True)
    assert vrg_transcripts.main(["list"]) == 0


def test_invalid_trusted_authors_configuration_stops(
    env: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def invalid() -> None:
        msg = "identities.toml: orgs.x: bad"
        raise ValueError(msg)

    monkeypatch.setattr(trusted_authors, "load_trusted_authors", invalid)
    assert vrg_transcripts.main(["list"]) == 1
    assert "identities.toml: orgs.x: bad" in capsys.readouterr().err


def test_sweep_stops_on_a_store_that_is_not_there(
    env: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(*_a: object, **_k: object) -> None:
        msg = "the live transcript store is not a real directory"
        raise SharedPathsError(msg)

    monkeypatch.setattr(ts, "sweep", refuse)
    assert vrg_transcripts.main(["sweep"]) == 1
    assert "not a real directory" in capsys.readouterr().err


def test_archive_failures_of_the_epic_read_are_named(
    env: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*_a: object, **_k: object) -> None:
        raise RuntimeError("the chain head lacks the 'epic' label")

    monkeypatch.setattr(ts, "archive_item", broken)
    assert vrg_transcripts.main(["archive", "org/.github#7"]) == 1
    assert "cannot read org/.github#7" in capsys.readouterr().err


def test_archive_authentication_failure_reaches_the_cli_boundary(
    env: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from vergil_tooling.lib import github

    def unauthenticated(*_a: object, **_k: object) -> None:
        raise github.AppAuthError("org", "1", Path("/key.pem"), "rejected")

    monkeypatch.setattr(ts, "archive_item", unauthenticated)
    with pytest.raises(SystemExit) as raised:
        vrg_transcripts.main(["archive", "org/.github#7"])
    assert raised.value.code == 1
    assert "rejected" in capsys.readouterr().err


def test_archive_stopped_prints_the_report_so_far(
    env: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def stopped(*_a: object, **_k: object) -> None:
        raise ts.SweepStopped(_empty_report(stopped="MissingGitHubTokenError: no token"))

    monkeypatch.setattr(ts, "archive_item", stopped)
    assert vrg_transcripts.main(["archive", "org/.github#7"]) == 1
    assert "MissingGitHubTokenError: no token" in capsys.readouterr().out


def test_archive_refuses_an_absent_live_store(
    env: World, paths: SharedPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    env.add(7, state="CLOSED")
    paths.live_store.rmdir()
    assert vrg_transcripts.main(["archive", "org/.github#7"]) == 1
    assert str(paths.live_store) in capsys.readouterr().err


def test_list_reports_a_malformed_manifest(
    env: World, paths: SharedPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    manifests = paths.archive_root / "org" / "epic-7" / "manifests"
    manifests.mkdir(parents=True)
    (manifests / f"{sid(1)}.json").write_text("not json")
    assert vrg_transcripts.main(["list", "--org", "org"]) == 1
    assert "cannot list the archive of org" in capsys.readouterr().err


def test_now_is_timezone_aware() -> None:
    assert vrg_transcripts._now().tzinfo is not None


def test_list_says_when_nothing_is_archived(env: World, capsys: pytest.CaptureFixture[str]) -> None:
    assert vrg_transcripts.main(["list", "--org", "org"]) == 0
    assert "nothing archived" in capsys.readouterr().out


def test_sweep_refuses_a_forge_hosted_home_and_deletes_nothing(
    env: World,
    paths: SharedPaths,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    forge_hosted_home(monkeypatch, tmp_path / "roots", "org")
    make_session(paths, 1, "adhoc-spike:org/.github", 500)
    assert vrg_transcripts.main(["sweep", "--org", "org"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "vrg-transcripts: org/.github is forge-hosted" in captured.err
    assert "#5947" in captured.err
    assert (paths.live_store / workspace_slug(paths) / f"{sid(1)}.jsonl").exists()


def test_sweep_refuses_an_undeterminable_home(
    env: World,
    paths: SharedPaths,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_forge(monkeypatch, [tmp_path / "no-clone-here"])
    make_session(paths, 1, "adhoc-spike:org/.github", 500)
    assert vrg_transcripts.main(["sweep", "--org", "org"]) == 1
    assert "vrg-transcripts: cannot tell where the home of org/.github is" in (
        capsys.readouterr().err
    )
    assert (paths.live_store / workspace_slug(paths) / f"{sid(1)}.jsonl").exists()


def test_sweep_checks_every_org_before_sweeping_any(
    env: World,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "roots"
    make_clone(root, "org", "git@github.com:org/.github.git")
    forge_hosted_home(monkeypatch, root, "other")
    calls: list[str] = []

    def fake(_paths: object, org: str, **_kwargs: object) -> ts.SweepReport:
        calls.append(org)
        return _empty_report()

    monkeypatch.setattr(ts, "sweep", fake)
    assert vrg_transcripts.main(["sweep"]) == 1
    assert calls == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "vrg-transcripts: other/.github is forge-hosted" in captured.err


def test_archive_refuses_a_forge_hosted_home(
    env: World,
    paths: SharedPaths,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    forge_hosted_home(monkeypatch, tmp_path / "roots", "org")
    env.add(7, state="CLOSED")
    make_session(paths, 1, "epic-implement-7:org/.github", 100)
    assert vrg_transcripts.main(["archive", "org/.github#7"]) == 1
    assert "vrg-transcripts: org/.github is forge-hosted" in capsys.readouterr().err
    assert (paths.live_store / workspace_slug(paths) / f"{sid(1)}.jsonl").exists()
