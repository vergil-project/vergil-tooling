"""Tests for vergil_tooling.bin.vrg_scorecard."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from vergil_tooling.bin.vrg_scorecard import main

if TYPE_CHECKING:
    from pathlib import Path


def test_help_flag(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--help"]) == 0
    out = capsys.readouterr().out
    assert "usage: vrg-scorecard" in out
    assert "scorecard" in out.lower()


def test_h_flag(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["-h"]) == 0
    assert "usage: vrg-scorecard" in capsys.readouterr().out


# -- token injection and container exec ----------------------------------------


def test_injects_token_and_calls_execvp(tmp_path: Path) -> None:
    with (
        patch("vergil_tooling.bin.vrg_scorecard.git.repo_root", return_value=tmp_path),
        patch(
            "vergil_tooling.bin.vrg_scorecard.github.get_installation_token",
            return_value="test-token-123",
        ),
        patch("vergil_tooling.bin.vrg_scorecard.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_scorecard.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_scorecard.build_container_args") as mock_build,
        patch("vergil_tooling.lib.process.os.execvp") as mock_exec,
    ):
        mock_build.return_value = [
            "docker",
            "run",
            "--rm",
            "ghcr.io/vergil-project/prod-base:latest",
            "scorecard",
            "--repo=github.com/org/repo",
        ]
        main(["--repo=github.com/org/repo"])

    args = mock_exec.call_args[0][1]
    assert mock_exec.call_args[0][0] == "docker"
    token_idx = args.index("-e")
    assert args[token_idx + 1] == "GH_TOKEN=test-token-123"
    image_idx = args.index("ghcr.io/vergil-project/prod-base:latest")
    assert token_idx < image_idx
    assert args[-2:] == ["scorecard", "--repo=github.com/org/repo"]


def test_build_container_args_receives_correct_image_and_command(tmp_path: Path) -> None:
    image = "ghcr.io/vergil-project/prod-base:latest"
    with (
        patch("vergil_tooling.bin.vrg_scorecard.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_scorecard.github.get_installation_token", return_value="tok"),
        patch("vergil_tooling.bin.vrg_scorecard.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_scorecard.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_scorecard.build_container_args") as mock_build,
        patch("vergil_tooling.lib.process.os.execvp"),
    ):
        mock_build.return_value = [
            "docker",
            "run",
            "--rm",
            image,
            "scorecard",
            "--repo=github.com/org/repo",
            "--format=json",
        ]
        main(["--repo=github.com/org/repo", "--format=json"])

    call_args = mock_build.call_args
    assert call_args[0][0] == tmp_path
    assert call_args[0][1] == image
    assert call_args[0][2] == ["scorecard", "--repo=github.com/org/repo", "--format=json"]


def test_no_args_still_runs_scorecard(tmp_path: Path) -> None:
    image = "ghcr.io/vergil-project/prod-base:latest"
    with (
        patch("vergil_tooling.bin.vrg_scorecard.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_scorecard.github.get_installation_token", return_value="tok"),
        patch("vergil_tooling.bin.vrg_scorecard.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_scorecard.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_scorecard.build_container_args") as mock_build,
        patch("vergil_tooling.lib.process.os.execvp"),
    ):
        mock_build.return_value = ["docker", "run", "--rm", image, "scorecard"]
        main([])

    assert mock_build.call_args[0][2] == ["scorecard"]


# -- --prefix flag ------------------------------------------------------------


def test_cli_prefix_used(tmp_path: Path) -> None:
    image = "ghcr.io/vergil-project/dev-base:latest"
    with (
        patch("vergil_tooling.bin.vrg_scorecard.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_scorecard.github.get_installation_token", return_value="tok"),
        patch("vergil_tooling.bin.vrg_scorecard.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_scorecard.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_scorecard.build_container_args") as mock_build,
        patch("vergil_tooling.lib.process.os.execvp"),
    ):
        mock_build.return_value = ["docker", "run", "--rm", image, "scorecard"]
        main(["--prefix", "dev", "--repo=github.com/org/repo"])

    assert mock_build.call_args[0][1] == image
    assert mock_build.call_args[0][2] == ["scorecard", "--repo=github.com/org/repo"]


def test_invalid_prefix(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--prefix", "staging"]) == 1
    assert "invalid prefix" in capsys.readouterr().err


def test_prefix_missing_value(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--prefix"]) == 1
    assert "--prefix requires a value" in capsys.readouterr().err


_SCORECARD_TOML = """\
[project]
repository-type = "library"
versioning-scheme = "semver"
branching-model = "library-release"
release-model = "tagged-release"
primary-language = "python"

[dependencies]
vergil = "v2.0"

[ci]
versions = ["3.14"]

[container]
env-prefixes = []
prefix = "{prefix}"
"""


def _scorecard_image_for(tmp_path: Path, argv: list[str]) -> tuple[int, MagicMock | AsyncMock]:
    with (
        patch("vergil_tooling.bin.vrg_scorecard.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_scorecard.github.get_installation_token", return_value="t"),
        patch("vergil_tooling.bin.vrg_scorecard.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_scorecard.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_scorecard.build_container_args") as mock_build,
        patch("vergil_tooling.lib.process.os.execvp"),
    ):
        mock_build.side_effect = lambda _root, image, cmd, **_kw: [
            "docker",
            "run",
            "--rm",
            image,
            *cmd,
        ]
        rc = main(argv)
    return rc, mock_build


def test_config_prefix_used_without_flag(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_SCORECARD_TOML.format(prefix="dev"))
    _rc, mock_build = _scorecard_image_for(tmp_path, ["--repo=github.com/org/repo"])
    assert mock_build.call_args[0][1] == "ghcr.io/vergil-project/dev-base:latest"


def test_flag_overrides_config_prefix(tmp_path: Path) -> None:
    (tmp_path / "vergil.toml").write_text(_SCORECARD_TOML.format(prefix="dev"))
    _rc, mock_build = _scorecard_image_for(tmp_path, ["--prefix", "prod", "--repo=x"])
    assert mock_build.call_args[0][1] == "ghcr.io/vergil-project/prod-base:latest"


def test_no_config_prefix_defaults_to_prod(tmp_path: Path) -> None:
    _rc, mock_build = _scorecard_image_for(tmp_path, ["--repo=x"])
    assert mock_build.call_args[0][1] == "ghcr.io/vergil-project/prod-base:latest"


def test_invalid_configured_prefix_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "vergil.toml").write_text(_SCORECARD_TOML.format(prefix="staging"))
    rc, mock_build = _scorecard_image_for(tmp_path, ["--repo=x"])
    assert rc == 1
    mock_build.assert_not_called()
    assert "'staging'" in capsys.readouterr().err


# -- error handling -----------------------------------------------------------


def test_no_token_returns_error(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        patch("vergil_tooling.bin.vrg_scorecard.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_scorecard.github.get_installation_token", return_value=None),
    ):
        assert main([]) == 1
    assert "no GitHub App credentials" in capsys.readouterr().err


# -- argv=None default --------------------------------------------------------


def test_argv_none_uses_sys_argv(tmp_path: Path) -> None:
    image = "ghcr.io/vergil-project/prod-base:latest"
    with (
        patch("vergil_tooling.bin.vrg_scorecard.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_scorecard.github.get_installation_token", return_value="tok"),
        patch("vergil_tooling.bin.vrg_scorecard.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_scorecard.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_scorecard.build_container_args") as mock_build,
        patch("vergil_tooling.lib.process.os.execvp"),
        patch(
            "vergil_tooling.bin.vrg_scorecard.sys.argv",
            ["vrg-scorecard", "--repo=github.com/org/repo"],
        ),
    ):
        mock_build.return_value = ["docker", "run", "--rm", image, "scorecard"]
        main()

    assert mock_build.call_args[0][2] == ["scorecard", "--repo=github.com/org/repo"]


# -- a package.json that cannot be parsed (epic vergil-project/.github#1174) ----


def test_scorecard_reports_broken_package_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # build_container_args resolves the language for the workspace mount; a repo
    # with no declared language and a broken package.json stops there.
    (tmp_path / "package.json").write_text("{not json")
    with (
        patch("vergil_tooling.bin.vrg_scorecard.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_scorecard.github.get_installation_token", return_value="tok"),
        patch("vergil_tooling.bin.vrg_scorecard.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_scorecard.assert_runtime_available"),
        patch("vergil_tooling.lib.process.os.execvp") as mock_exec,
        pytest.raises(SystemExit) as excinfo,
    ):
        main(["--repo=github.com/org/repo"])
    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert err.startswith(f"ERROR: package.json at {tmp_path / 'package.json'} cannot be parsed")
    assert "Traceback" not in err
    mock_exec.assert_not_called()
