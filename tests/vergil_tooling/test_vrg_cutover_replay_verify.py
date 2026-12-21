"""Tests for ``vrg-cutover replay`` and ``vrg-cutover verify``."""

from __future__ import annotations

import http.client
from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.cutover_graph import CAPTURED_AT, edge, graph
from tests.vergil_tooling.forgejo_fake import ForgeFake
from vergil_tooling.bin import vrg_cutover
from vergil_tooling.lib.cutover.graph import FleetItem, OutsideItem, write_graph
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoClient

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

ACCOUNTS = '[[account]]\nlogin = "wphillipmoore"\ntype = "User"\n'
LATER = "2026-12-10T08:00:00Z"


@pytest.fixture
def forge(monkeypatch: pytest.MonkeyPatch) -> Iterator[ForgeFake]:
    with ForgeFake() as fake:
        for n in (1, 2, 3):
            fake.add_issue(n)
        monkeypatch.setattr(vrg_cutover, "forge_client", lambda: ForgejoClient(fake.origin, "t"))
        yield fake


@pytest.fixture
def files(tmp_path: Path) -> tuple[Path, Path]:
    accounts = tmp_path / "accounts.toml"
    accounts.write_text(ACCOUNTS)
    path = tmp_path / "graph.json"
    write_graph(
        path,
        graph(
            [edge("repo#1", "repo#2")],
            outside=[OutsideItem("comment", "repo#3", 1, "mallory")],
        ),
    )
    return path, accounts


def argv(command: str, files: tuple[Path, Path], *extra: str) -> list[str]:
    path, accounts = files
    return [
        command,
        "--graph",
        str(path),
        "--forge-org",
        "org",
        "--accounts",
        str(accounts),
        *("--repo", "repo") * (command == "verify"),
        *extra,
    ]


def test_replay_writes_the_links_and_prints_the_summary(
    forge: ForgeFake, files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert vrg_cutover.main(argv("replay", files)) == 0
    shown = capsys.readouterr().out
    assert forge.deps == {1: [2]}
    assert "Written: 1" in shown
    assert "Already present: 0" in shown
    assert "Outside edges skipped: 0" in shown
    assert "Continuations closed: 0" in shown
    assert vrg_cutover.main(argv("replay", files)) == 0
    assert "Already present: 1" in capsys.readouterr().out


def test_replay_refuses_a_missing_ref_naming_it(
    forge: ForgeFake, files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    del forge.issues[2]
    assert vrg_cutover.main(argv("replay", files)) == 1
    err = capsys.readouterr().err
    assert "repo#2" in err
    assert not forge.calls("POST")


def test_verify_exits_1_and_prints_each_difference(
    forge: ForgeFake, files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    forge.add_comment(3, "secret text", author="migrator", original_author="mallory")
    assert vrg_cutover.main(argv("verify", files)) == 1
    shown = capsys.readouterr().out
    assert "missing-dependency repo#1: repo#2" in shown
    assert "outside-author repo#3: comment by mallory" in shown
    assert "secret text" not in shown
    assert "Differences: 2" in shown


def test_verify_exits_0_when_clean(
    forge: ForgeFake, files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    vrg_cutover.main(argv("replay", files))
    capsys.readouterr()
    assert vrg_cutover.main(argv("verify", files)) == 0
    assert "Differences: 0" in capsys.readouterr().out


def test_a_decision_clears_an_outside_item(
    forge: ForgeFake, files: tuple[Path, Path], tmp_path: Path
) -> None:
    vrg_cutover.main(argv("replay", files))
    forge.add_comment(3, "x", author="migrator", original_author="mallory")
    assert vrg_cutover.main(argv("verify", files)) == 1
    decisions = tmp_path / "decisions.toml"
    decisions.write_text('keep = [{ ref = "repo#3", author = "mallory" }]\n')
    assert vrg_cutover.main(argv("verify", files, "--decisions", str(decisions))) == 0


def test_after_capture_lists_later_outside_item_apart(
    forge: ForgeFake, files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    vrg_cutover.main(argv("replay", files))
    forge.add_comment(
        3, "late secret", author="migrator", original_author="trudy", created_at=LATER
    )
    capsys.readouterr()
    assert vrg_cutover.main(argv("verify", files, "--after-capture")) == 0
    flagged = capsys.readouterr().out
    assert "After capture (not differences): 1" in flagged
    assert "outside-author repo#3: comment by trudy" in flagged
    assert "late secret" not in flagged
    assert CAPTURED_AT not in flagged
    assert vrg_cutover.main(argv("verify", files)) == 1
    assert "After capture" not in capsys.readouterr().out


def test_replay_does_not_take_after_capture(files: tuple[Path, Path]) -> None:
    with pytest.raises(SystemExit) as exc:
        vrg_cutover.main(argv("replay", files, "--after-capture"))
    assert exc.value.code == 2


@pytest.mark.parametrize("bad", ["bad repo", "bad\nrepo", "a/b/c", "../x", "é"])
def test_verify_refuses_a_malformed_repo_name_naming_it(
    forge: ForgeFake, files: tuple[Path, Path], capsys: pytest.CaptureFixture[str], bad: str
) -> None:
    assert vrg_cutover.main(argv("verify", files, "--repo", bad)) == 1
    err = capsys.readouterr().err
    assert err.startswith("vrg-cutover: ")
    assert repr(bad) in err
    assert "Traceback" not in err
    assert not forge.calls()


def test_verify_refuses_a_malformed_forge_org_naming_it(
    forge: ForgeFake, files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    path, accounts = files
    code = vrg_cutover.main(
        ["replay", "--graph", str(path), "--forge-org", "a/b", "--accounts", str(accounts)]
    )
    assert code == 1
    err = capsys.readouterr().err
    assert err.startswith("vrg-cutover: ")
    assert "'a/b'" in err
    assert not forge.calls()


@pytest.mark.parametrize("command", ["replay", "verify"])
@pytest.mark.parametrize("ref", ["bad repo#1", "../x#1", "a/b/c#1"])
def test_a_graph_ref_with_a_malformed_name_is_refused_naming_it(
    forge: ForgeFake,
    files: tuple[Path, Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    command: str,
    ref: str,
) -> None:
    _, accounts = files
    path = tmp_path / "bad-graph.json"
    write_graph(path, graph([edge(ref, "repo#2")]))
    assert vrg_cutover.main(argv(command, (path, accounts))) == 1
    err = capsys.readouterr().err
    assert err.startswith("vrg-cutover: ")
    assert repr(ref) in err
    assert "Traceback" not in err
    assert not forge.calls("POST")


@pytest.mark.parametrize("command", ["replay", "verify"])
@pytest.mark.parametrize(
    "exc", [ValueError("bad value"), OSError("bad socket"), http.client.InvalidURL("bad url")]
)
def test_a_malformed_forge_request_is_shown_not_a_traceback(
    forge: ForgeFake,
    files: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
    exc: Exception,
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise exc

    monkeypatch.setattr(vrg_cutover, command, refuse)
    assert vrg_cutover.main(argv(command, files)) == 1
    err = capsys.readouterr().err
    assert err == f"vrg-cutover: the forge request was malformed: {exc}\n"


@pytest.mark.parametrize("command", ["replay", "verify"])
@pytest.mark.parametrize("missing", ["--graph", "--forge-org", "--accounts"])
def test_the_flags_are_required_and_named(
    command: str, missing: str, files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    given = argv(command, files)
    at = given.index(missing)
    del given[at : at + 2]
    with pytest.raises(SystemExit) as exc:
        vrg_cutover.main(given)
    assert exc.value.code == 2
    assert missing in capsys.readouterr().err


@pytest.mark.parametrize("command", ["replay", "verify"])
def test_a_bad_input_ends_the_run(
    command: str,
    forge: ForgeFake,  # noqa: ARG001
    files: tuple[Path, Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bad = tmp_path / "bad"
    bad.write_text("not toml [")
    path, accounts = files
    for given, shown in (
        (argv(command, (bad, accounts)), "link graph"),
        (argv(command, (path, bad)), "accounts"),
        (argv(command, files, "--decisions", str(bad)), "decisions"),
        (argv(command, files, "--decisions", str(tmp_path / "none")), "none"),
    ):
        assert vrg_cutover.main(given) == 1
        err = capsys.readouterr().err
        assert err.startswith("vrg-cutover:")
        assert shown in err


@pytest.mark.parametrize("command", ["replay", "verify"])
def test_a_forge_failure_ends_the_run(
    command: str,
    forge: ForgeFake,
    files: tuple[Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    forge.force("GET", "/api/v1/repos/org/repo/issues/1", 500, {"message": "down"})
    assert vrg_cutover.main(argv(command, files)) == 1
    assert "vrg-cutover:" in capsys.readouterr().err


@pytest.mark.parametrize("command", ["replay", "verify"])
def test_a_missing_credential_ends_the_run(
    command: str,
    files: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def refuse() -> ForgejoClient:
        raise ForgeCredentialError("the human forge token /x is unreadable")

    monkeypatch.setattr(vrg_cutover, "forge_client", refuse)
    assert vrg_cutover.main(argv(command, files)) == 1
    assert "/x is unreadable" in capsys.readouterr().err


def test_verify_requires_a_repo_and_replay_takes_none(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    given = argv("verify", files)
    at = given.index("--repo")
    del given[at : at + 2]
    with pytest.raises(SystemExit) as exc:
        vrg_cutover.main(given)
    assert exc.value.code == 2
    assert "--repo" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exc:
        vrg_cutover.main(argv("replay", files, "--repo", "repo"))
    assert exc.value.code == 2


def test_verify_walks_every_repo_given_and_reports_an_unlinked_outside_item(
    forge: ForgeFake, files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    vrg_cutover.main(argv("replay", files))
    forge.add_issue(7, repo="other")
    forge.add_comment(7, "secret text", author="migrator", original_author="trudy")
    capsys.readouterr()
    assert vrg_cutover.main(argv("verify", files)) == 0
    assert vrg_cutover.main(argv("verify", files, "--repo", "other")) == 1
    shown = capsys.readouterr().out
    assert "outside-author other#7: comment by trudy" in shown
    assert "secret text" not in shown


def test_a_failed_listing_ends_verify_naming_the_repo(
    forge: ForgeFake, files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    forge.force("GET", "/api/v1/repos/org/other/issues", 500, {"message": "down"})
    assert vrg_cutover.main(argv("verify", files, "--repo", "other")) == 1
    err = capsys.readouterr().err
    assert err.startswith("vrg-cutover:")
    assert "repos/org/other/issues" in err


def test_verify_prints_a_lost_authorship_difference_with_its_detail(
    forge: ForgeFake, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    accounts = tmp_path / "accounts.toml"
    accounts.write_text(ACCOUNTS + 'forge_login = "wphillipmoore"\ngithub_id = 3788880\n')
    path = tmp_path / "graph.json"
    write_graph(path, graph(fleet=[FleetItem("comment", "repo#1", 9, "wphillipmoore", 3788880)]))
    forge.add_comment(1, "posted as ghost", author="Ghost")
    assert vrg_cutover.main(argv("verify", (path, accounts))) == 1
    shown = capsys.readouterr().out
    assert (
        "lost-authorship wphillipmoore: 1 comment(s) not authored by forge account "
        "wphillipmoore; first repo#1"
    ) in shown
    assert "Differences: 1" in shown
