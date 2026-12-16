"""Tests for ``vrg-cutover capture``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from tests.vergil_tooling.cutover_fake import OUTSIDER, FakeOrg
from vergil_tooling.bin import vrg_cutover
from vergil_tooling.lib import github
from vergil_tooling.lib.cutover import capture as capture_lib

if TYPE_CHECKING:
    from pathlib import Path

ACCOUNTS = '[[account]]\nlogin = "wphillipmoore"\ntype = "User"\n'


@pytest.fixture
def accounts(tmp_path: Path) -> Path:
    path = tmp_path / "accounts.toml"
    path.write_text(ACCOUNTS)
    return path


@pytest.fixture
def org(monkeypatch: pytest.MonkeyPatch) -> FakeOrg:
    fake = FakeOrg()
    monkeypatch.setattr(github, "graphql", fake)
    monkeypatch.setattr(github, "target_org", _target_org)
    monkeypatch.setattr(github, "read_json_paginated", _rest_listing(fake))
    return fake


def _target_org(_org: str | None) -> Any:
    from contextlib import nullcontext

    return nullcontext()


def _rest_listing(fake: FakeOrg) -> Any:
    """The REST release listing of ``repos/<org>/<repo>/releases``, answered by *fake*."""

    def paginated(endpoint: str, key: str | None = None, *, jq: str | None = None) -> list[object]:
        repo = endpoint.split("/")[2]
        return list(fake.rest_releases("org", repo))

    return paginated


def argv(accounts: Path, out: Path, *extra: str) -> list[str]:
    return ["capture", "--org", "org", "--accounts", str(accounts), "--out", str(out), *extra]


def test_capture_writes_the_graph_and_lists_outside_items(
    org: FakeOrg, accounts: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    org.issue("repo", 1, labels=("epic",), subs=("repo#2",))
    org.issue(
        "repo",
        2,
        parent="repo#1",
        by=OUTSIDER,
        body="hidden text",
        comments=[(OUTSIDER, "more hidden")],
    )
    out = tmp_path / "graph.json"
    assert vrg_cutover.main(argv(accounts, out)) == 0
    shown = capsys.readouterr().out
    assert "Problems: 0" in shown
    assert "Outside items: 2" in shown
    assert "issue-body by mallory: 1" in shown
    assert "comment repo#2 id" in shown
    assert "hidden text" not in shown
    assert out.read_text().startswith("{")
    assert "hidden text" not in out.read_text()
    assert "Wrote" in shown


def test_check_writes_nothing(
    org: FakeOrg, accounts: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    org.issue("repo", 1)
    out = tmp_path / "graph.json"
    assert vrg_cutover.main(argv(accounts, out, "--check")) == 0
    assert not out.exists()
    assert "Wrote" not in capsys.readouterr().out


@pytest.mark.parametrize("extra", [(), ("--check",)])
def test_a_problem_blocks_the_write(
    org: FakeOrg,
    accounts: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    extra: tuple[str, ...],
) -> None:
    org.issue("repo", 2, body="Parent: org/repo#1")
    org.issue("repo", 1, labels=("epic",))
    out = tmp_path / "graph.json"
    assert vrg_cutover.main(argv(accounts, out, *extra)) == 1
    captured = capsys.readouterr()
    assert "body-only-parent: 1" in captured.out
    assert "body-only-parent: repo#1, repo#2" in captured.out
    assert "no graph is written" in captured.err
    assert not out.exists()


def test_the_org_is_required_and_named(
    accounts: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        vrg_cutover.main(["capture", "--accounts", str(accounts), "--out", str(tmp_path / "g")])
    assert exc.value.code == 2
    assert "--org" in capsys.readouterr().err


def test_a_bad_accounts_file_ends_the_run(
    org: FakeOrg, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "bad.toml"
    bad.write_text("")
    assert vrg_cutover.main(argv(bad, tmp_path / "g.json")) == 1
    assert "vrg-cutover:" in capsys.readouterr().err


def test_a_failed_read_ends_the_run(
    accounts: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(github, "target_org", _target_org)

    def fail(*_args: object, **_kwargs: object) -> None:
        raise capture_lib.CaptureError("boom")

    monkeypatch.setattr(capture_lib, "capture", fail)
    assert vrg_cutover.main(argv(accounts, tmp_path / "g.json")) == 1
    assert "vrg-cutover: boom" in capsys.readouterr().err
