"""Tests for ``vrg-design-sources fetch``: the exit codes and the written sources."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from vergil_tooling.bin.vrg_design_sources import main, parse_args
from vergil_tooling.lib import design_sources, forge_epics, github
from vergil_tooling.lib.design_sources import Resolution, Source
from vergil_tooling.lib.epics import IssueRef
from vergil_tooling.lib.forgejo.client import ForgejoError
from vergil_tooling.lib.trusted_authors import TrustedAuthorsNotConfiguredError

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

_MOD = "vergil_tooling.bin.vrg_design_sources"
EPIC = IssueRef("org", ".github", 12)
REF = "org/repo#42"
SPEC = Source("spec", "epics/12-x/spec.md")
PLAN = Source("plan", "epics/12-x/plan.md")


def _api_error() -> github.GitHubAPIError:
    return github.GitHubAPIError(1, ["gh", "api"], output="", stderr="HTTP 404: Not Found")


@pytest.fixture
def resolve() -> Generator[MagicMock | AsyncMock]:
    """Patch resolve() and read_sources(), so these tests check the CLI's own logic."""
    with (
        patch(f"{_MOD}.design_sources.resolve") as mock_resolve,
        patch(f"{_MOD}.design_sources.read_sources") as read,
    ):
        mock_resolve.return_value = Resolution(EPIC, (SPEC, PLAN), "FETCH_HEAD")
        read.return_value = [(SPEC, b"# Spec\r\n"), (PLAN, b"# Plan\n")]
        yield mock_resolve


def _fetch(out: Path, ref: str = REF) -> list[str]:
    return ["fetch", "--issue", ref, "--out", str(out)]


def test_writes_each_source_and_prints_the_list(
    resolve: MagicMock, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "sources"
    assert main(_fetch(out)) == 0
    assert (out / "design-0-spec.md").read_bytes() == b"# Spec\r\n"
    assert (out / "design-1-plan.md").read_bytes() == b"# Plan\n"
    assert json.loads(capsys.readouterr().out) == [
        {"kind": "spec", "path": "epics/12-x/spec.md", "file": str(out / "design-0-spec.md")},
        {"kind": "plan", "path": "epics/12-x/plan.md", "file": str(out / "design-1-plan.md")},
    ]


def test_resolves_the_issue_ref(resolve: MagicMock, tmp_path: Path) -> None:
    main(_fetch(tmp_path))
    resolve.assert_called_once_with(REF, rev=None)


def test_rev_is_passed_to_resolve(
    resolve: MagicMock, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*_fetch(tmp_path), "--rev", "feature/5598"]) == 0
    resolve.assert_called_once_with(REF, rev="feature/5598")
    assert (tmp_path / "design-0-spec.md").read_bytes() == b"# Spec\r\n"
    assert len(json.loads(capsys.readouterr().out)) == 2


@pytest.mark.parametrize(
    "failure",
    [
        ValueError("'nope' does not resolve to a commit in this clone"),
        ValueError(
            "--rev 'main' reads this clone, whose origin is other/fork, not org/.github, "
            "the epic's home"
        ),
    ],
)
def test_rev_refused_exit_1_names_the_problem(
    resolve: MagicMock, tmp_path: Path, capsys: pytest.CaptureFixture[str], failure: ValueError
) -> None:
    resolve.side_effect = failure
    assert main([*_fetch(tmp_path), "--rev", "main"]) == 1
    assert f"vrg-design-sources: {failure}" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (design_sources.NoDesignSourceError("org/repo#42 has no design source yet"), 3),
        (design_sources.UndeterminedSourcesError("org/.github has 2 directories for epic 12"), 4),
    ],
)
def test_rev_keeps_exits_3_and_4(
    resolve: MagicMock,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    failure: Exception,
    code: int,
) -> None:
    resolve.side_effect = failure
    assert main([*_fetch(tmp_path), "--rev", "main"]) == code
    assert str(failure) in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_ad_hoc_task_exit_3(
    resolve: MagicMock, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    resolve.side_effect = design_sources.NoDesignSourceError(
        "org/repo#42 is an ad-hoc task, which has no design source"
    )
    assert main(_fetch(tmp_path)) == 3
    assert "vrg-design-sources: org/repo#42 is an ad-hoc task" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_undetermined_exit_4(
    resolve: MagicMock, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    resolve.side_effect = design_sources.UndeterminedSourcesError(
        "org/.github has 2 directories for epic 12"
    )
    assert main(_fetch(tmp_path)) == 4
    assert "2 directories for epic 12" in capsys.readouterr().err


def test_chain_drift_exit_4(
    resolve: MagicMock, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    resolve.side_effect = design_sources.UndeterminedSourcesError(
        "cannot determine the epic of org/repo#42: chain drift: org/repo#7 breaks the "
        "label rule: the continuation lost its epic label"
    )
    assert main(_fetch(tmp_path)) == 4
    err = capsys.readouterr().err
    assert "chain drift" in err
    assert list(tmp_path.iterdir()) == []


def test_evolution_heading_twice_exit_4(
    resolve: MagicMock, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with patch(
        f"{_MOD}.design_sources.read_sources",
        side_effect=design_sources.UndeterminedSourcesError(
            "epics/12-x/plan.md has an ambiguous plan: the heading "
            "'## Evolution during execution' occurs 2 times: the Evolution log must be one section"
        ),
    ):
        assert main(_fetch(tmp_path)) == 4
    err = capsys.readouterr().err
    assert "occurs 2 times" in err
    assert "Evolution log" in err
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "failure",
    [
        subprocess.CalledProcessError(128, ["git", "fetch"]),
        _api_error(),
        TrustedAuthorsNotConfiguredError("no trusted authors"),
        ValueError("not an issue ref"),
        ForgejoError(500, "GET", "/api/v1/repos/org/.github/issues/12", "server error"),
        forge_epics.ForgeEpicError("the forge read of org/.github#12 failed: boom"),
        forge_epics.ForgeEpicError("org/repo#42 is a member of more than one epic or archive"),
    ],
)
def test_read_or_fetch_failure_exit_1(
    resolve: MagicMock, tmp_path: Path, capsys: pytest.CaptureFixture[str], failure: Exception
) -> None:
    resolve.side_effect = failure
    assert main(_fetch(tmp_path)) == 1
    assert "vrg-design-sources:" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_forge_read_failure_exit_1_names_the_message(
    resolve: MagicMock, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    resolve.side_effect = ForgejoError(500, "GET", "/api/v1/repos/org/.github/issues/12", "boom")
    assert main(_fetch(tmp_path)) == 1
    assert (
        "vrg-design-sources: GET /api/v1/repos/org/.github/issues/12: 500: boom"
        in capsys.readouterr().err
    )
    assert list(tmp_path.iterdir()) == []


def test_unreadable_source_exit_1(
    resolve: MagicMock, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with patch(f"{_MOD}.design_sources.read_sources", side_effect=ValueError("not UTF-8")):
        assert main(_fetch(tmp_path)) == 1
    assert "not UTF-8" in capsys.readouterr().err


def test_no_installation_exit_1(
    resolve: MagicMock, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    resolve.side_effect = github.NoInstallationError("org", ["x"])
    assert main(_fetch(tmp_path)) == 1
    assert "no installation for owner 'org'" in capsys.readouterr().err


def test_missing_token_is_left_to_cli_main(resolve: MagicMock, tmp_path: Path) -> None:
    resolve.side_effect = github.MissingGitHubTokenError(4, ("gh", "api"), "", "no token")
    with pytest.raises(SystemExit):
        main(_fetch(tmp_path))


def test_unwritable_out_exit_1(
    resolve: MagicMock, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("not a directory")
    assert main(_fetch(blocker)) == 1
    assert "cannot write" in capsys.readouterr().err


def test_bad_ref_exit_1_before_any_lookup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with patch("vergil_tooling.lib.epics.task_epic") as task_epic:
        assert main(_fetch(tmp_path, ref="nonsense")) == 1
    task_epic.assert_not_called()
    assert "not an issue ref" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [[], ["fetch"], ["fetch", "--issue", REF], ["list"]])
def test_bad_arguments_exit_2(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2


def test_parse_args_fetch() -> None:
    args = parse_args(["fetch", "--issue", REF, "--out", "d"])
    assert (args.command, args.issue, args.out, args.rev) == ("fetch", REF, "d", None)


def test_parse_args_fetch_rev() -> None:
    args = parse_args(["fetch", "--issue", REF, "--out", "d", "--rev", "feature/x"])
    assert args.rev == "feature/x"
