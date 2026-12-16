"""Tests for ``vrg-cutover fold-advisories``."""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any

import pytest

from vergil_tooling.bin import vrg_cutover
from vergil_tooling.lib import github, security_records
from vergil_tooling.lib.cutover import advisories
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoError

ARGV = ["fold-advisories", "--org", "gh", "--forge-org", "forge"]


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    orgs: list[str | None] = []
    monkeypatch.setattr(github, "target_org", lambda org: orgs.append(org) or nullcontext())
    monkeypatch.setattr(vrg_cutover, "forge_client", lambda: "client")

    def fold(c: object, org: str, forge_org: str, *, close: bool) -> advisories.FoldSummary:
        seen.append({"c": c, "org": org, "forge_org": forge_org, "close": close, "scoped": orgs[:]})
        return advisories.FoldSummary(written=2, present=1, closed=1 if close else 0)

    monkeypatch.setattr(advisories, "fold", fold)
    return seen


def test_fold_prints_counts_and_exits_0(
    calls: list[dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert vrg_cutover.main(ARGV) == 0
    shown = capsys.readouterr().out
    assert "Written: 2" in shown
    assert "Present: 1" in shown
    assert "Closed: 0" in shown
    assert calls == [
        {"c": "client", "org": "gh", "forge_org": "forge", "close": False, "scoped": ["gh"]}
    ]


def test_close_flag_is_passed_on(calls: list[dict[str, Any]]) -> None:
    assert vrg_cutover.main([*ARGV, "--close"]) == 0
    assert calls[0]["close"] is True


def test_refused_lists_ids_and_exits_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(github, "target_org", lambda _org: nullcontext())
    monkeypatch.setattr(vrg_cutover, "forge_client", lambda: "client")
    summary = advisories.FoldSummary(
        written=0,
        present=0,
        refused=["GHSA-1"],
        listed_apart=["GHSA-2: tracks no issue"],
        skipped_moved=["GHSA-3"],
    )
    monkeypatch.setattr(advisories, "fold", lambda *_a, **_k: summary)
    assert vrg_cutover.main(ARGV) == 1
    shown = capsys.readouterr().out
    assert "Refused: 1" in shown
    assert "  GHSA-1" in shown
    assert "Listed apart: 1" in shown
    assert "  GHSA-2: tracks no issue" in shown
    assert "Skipped (moved): 1" in shown
    assert "  GHSA-3" in shown


def test_listed_apart_and_moved_alone_exit_0(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(github, "target_org", lambda _org: nullcontext())
    monkeypatch.setattr(vrg_cutover, "forge_client", lambda: "client")
    summary = advisories.FoldSummary(
        written=0, present=0, listed_apart=["x"], skipped_moved=["GHSA-3"]
    )
    monkeypatch.setattr(advisories, "fold", lambda *_a, **_k: summary)
    assert vrg_cutover.main(ARGV) == 0


@pytest.mark.parametrize(
    "error",
    [
        ForgeCredentialError("no token"),
        ForgejoError(500, "GET", "/x", "boom"),
        github.GitHubAPIError(1, ["gh"], None, "denied"),
        security_records.CloseError("nope"),
        ValueError("bad row"),
    ],
)
def test_failures_exit_1_on_stderr(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    monkeypatch.setattr(github, "target_org", lambda _org: nullcontext())

    def boom(*_a: object, **_k: object) -> None:
        raise error

    monkeypatch.setattr(vrg_cutover, "forge_client", boom)
    assert vrg_cutover.main(ARGV) == 1
    assert capsys.readouterr().err.startswith("vrg-cutover: ")


def test_a_failed_fold_exits_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(github, "target_org", lambda _org: nullcontext())
    monkeypatch.setattr(vrg_cutover, "forge_client", lambda: "client")

    def boom(*_a: object, **_k: object) -> None:
        raise ForgejoError(404, "GET", "/x", "gone")

    monkeypatch.setattr(advisories, "fold", boom)
    assert vrg_cutover.main(ARGV) == 1
    assert "vrg-cutover: " in capsys.readouterr().err


@pytest.mark.parametrize("missing", ["--org", "--forge-org"])
def test_org_flags_are_required(missing: str) -> None:
    argv = [a for a in ARGV if a != missing]
    i = ARGV.index(missing)
    argv = ARGV[:i] + ARGV[i + 2 :]
    with pytest.raises(SystemExit) as exc:
        vrg_cutover.parse_args(argv)
    assert exc.value.code == 2
