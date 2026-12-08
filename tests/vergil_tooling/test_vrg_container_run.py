"""Tests for vergil_tooling.bin.vrg_container_run."""

from __future__ import annotations

import io
import os
import sys
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

import pytest

from tests.vergil_tooling.conftest import (
    FIXTURE_WINDOW,
    local_settings_violation,
    window_default_resolution,
)
from vergil_tooling.bin.vrg_container_run import _test_context, _test_tuning_env, main
from vergil_tooling.lib import container, local_settings, trivy_scan
from vergil_tooling.lib.container import VERSION_WINDOW_MOUNT
from vergil_tooling.lib.platform_env import Platform
from vergil_tooling.lib.versions.window import WINDOW_ENV

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path
    from unittest.mock import MagicMock

    from vergil_tooling.lib.versions.resolve import Resolution


@pytest.fixture(autouse=True)
def trivy_home(tmp_path: Path) -> Iterator[Path]:
    # Every launch creates the per-user Trivy cache directory; keep it out of
    # the real home. XDG_CACHE_HOME, when a test sets it, still wins.
    home = tmp_path / "trivy-home"
    real = trivy_scan.default_cache_dir
    with patch(
        "vergil_tooling.bin.vrg_container_run.trivy_scan.default_cache_dir",
        side_effect=lambda environ: real(environ, home=home),
    ):
        yield home


@pytest.fixture(autouse=True)
def _cwd_at_repo_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Most tests resolve the repo root to tmp_path; run from there, as a real
    # run does, so the not-at-repo-root warning (#4594) stays out of their way.
    monkeypatch.chdir(tmp_path)


@pytest.fixture(autouse=True)
def _host_platform() -> Iterator[None]:
    # Platform resolution probes the network and filesystem; pin it so every
    # run is hermetic. Tests that care override it explicitly.
    with patch(
        "vergil_tooling.bin.vrg_container_run.platform_env.current_platform",
        return_value=Platform.PHYSICAL_HOST,
    ):
        yield


@pytest.fixture(autouse=True)
def _marker_language_resolution() -> Iterator[None]:
    # Most tests drop only a language marker (no vergil.toml); resolve the
    # detected language to its newest fixture-window version. The resolution
    # tests below put the real resolver back.
    with patch(
        "vergil_tooling.bin.vrg_container_run.repo_resolution",
        side_effect=window_default_resolution,
    ):
        yield


# -- help output --------------------------------------------------------------


def test_help_flag(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--help"]) == 0
    out = capsys.readouterr().out
    assert "usage: vrg-container-run" in out
    assert "GH_TOKEN" not in out
    # The no-language fallback is the prod-prefixed base image by default (#3833).
    assert "<prefix>-base:latest: prod-base:latest" in out
    assert "falls back to dev-base" not in out


def test_h_flag(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["-h"]) == 0
    assert "usage: vrg-container-run" in capsys.readouterr().out


def test_help_after_separator_not_intercepted(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image") as mock_cache,
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", env, clear=True),
    ):
        mock_cache.return_value = "img:1"
        main(["--", "some-tool", "--help"])
    args = mock_exec.call_args[0][1]
    assert args[-2:] == ["some-tool", "--help"]


def test_python_container_gets_version_and_source(tmp_path: Path) -> None:
    # The resolved version and the interpreter source both reach uv, so a repo's
    # own python-preference cannot make it fetch a managed Python (#3410).
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image", return_value="img:1"),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", {}, clear=True),
    ):
        main(["--", "true"])
    args = mock_exec.call_args[0][1]
    assert args[args.index("UV_PYTHON=3.14") - 1] == "-e"
    assert args[args.index("UV_PYTHON_PREFERENCE=only-system") - 1] == "-e"


def test_python_cache_build_gets_version_and_source(tmp_path: Path) -> None:
    # The cache build's warmup runs with the same env as the run, so a repo's
    # python-preference cannot make it fetch a managed Python either (#3421).
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch(
            "vergil_tooling.bin.vrg_container_run.ensure_cached_image", return_value="img:1"
        ) as mock_cache,
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp"),
        patch.dict("os.environ", {}, clear=True),
    ):
        main(["--", "true"])
    assert mock_cache.call_args.kwargs["build_env"] == {
        "UV_PYTHON": "3.14",
        "UV_PYTHON_PREFERENCE": "only-system",
    }


def test_cache_space_error_fails_cleanly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Too little disk for the cache build stops the run with the message, not a
    # traceback, and nothing is launched (#3571).
    from vergil_tooling.lib.cache_space import CacheSpaceError

    (tmp_path / "pyproject.toml").write_text("[project]\n")
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch(
            "vergil_tooling.bin.vrg_container_run.ensure_cached_image",
            side_effect=CacheSpaceError("not enough disk space"),
        ),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", {}, clear=True),
    ):
        assert main(["--", "true"]) == 1
    assert "error: not enough disk space" in capsys.readouterr().err
    mock_exec.assert_not_called()


def test_help_alone_after_separator_not_intercepted(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image") as mock_cache,
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", env, clear=True),
    ):
        mock_cache.return_value = "img:1"
        main(["--", "--help"])
    args = mock_exec.call_args[0][1]
    assert args[-1] == "--help"


# -- argument parsing ---------------------------------------------------------


def test_no_args() -> None:
    with patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"):
        assert main([]) == 1


def test_no_command_after_separator() -> None:
    with patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"):
        assert main(["--"]) == 1


# -- GH_TOKEN assertion -------------------------------------------------------


def test_launches_without_gh_token(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image") as mock_cache,
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", {}, clear=True),
    ):
        mock_cache.return_value = "ghcr.io/vergil-project/prod-python:3.14"
        main(["--", "uv", "run", "vrg-validate"])
    mock_exec.assert_called_once()


# -- image selection ----------------------------------------------------------


def test_fallback_image_no_language(tmp_path: Path) -> None:
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image") as mock_cache,
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", env, clear=True),
    ):
        mock_cache.return_value = "ghcr.io/vergil-project/prod-base:latest"
        main(["--", "echo", "hi"])
    args = mock_exec.call_args[0][1]
    assert "ghcr.io/vergil-project/prod-base:latest" in args


def test_language_detected_image(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", env, clear=True),
    ):
        main(["--", "echo", "hi"])
    args = mock_exec.call_args[0][1]
    assert "ghcr.io/vergil-project/prod-python:3.14" in args


def test_cli_prefix_used(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image") as mock_cache,
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp"),
        patch.dict("os.environ", env, clear=True),
    ):
        mock_cache.return_value = "ghcr.io/vergil-project/dev-python:3.14"
        main(["--prefix", "dev", "--", "echo", "hi"])
    mock_cache.assert_called_once()
    assert mock_cache.call_args[0][2] == "ghcr.io/vergil-project/dev-python:3.14"


def test_invalid_prefix(capsys: pytest.CaptureFixture[str]) -> None:
    with patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"):
        assert main(["--prefix", "staging", "--", "echo"]) == 1
    assert "invalid prefix" in capsys.readouterr().err


def test_prefix_missing_value(capsys: pytest.CaptureFixture[str]) -> None:
    with patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"):
        assert main(["--prefix"]) == 1
    assert "--prefix requires a value" in capsys.readouterr().err


def test_config_prefix_used_without_flag(tmp_path: Path) -> None:
    # [container].prefix in the repo's vergil.toml picks the image with no flag.
    _write_prefix_config(tmp_path, "dev")
    _rc, mock_cache = _run_resolving(tmp_path)
    assert mock_cache.call_args[0][2] == "ghcr.io/vergil-project/dev-python:3.12"


def test_flag_overrides_config_prefix(tmp_path: Path) -> None:
    _write_prefix_config(tmp_path, "dev")
    _rc, mock_cache = _run_resolving(tmp_path, argv=["--prefix", "prod", "--", "cmd"])
    assert mock_cache.call_args[0][2] == "ghcr.io/vergil-project/prod-python:3.12"


def test_no_config_prefix_defaults_to_prod(tmp_path: Path) -> None:
    _write_python_config(tmp_path, '["3.12"]')
    _rc, mock_cache = _run_resolving(tmp_path)
    assert mock_cache.call_args[0][2] == "ghcr.io/vergil-project/prod-python:3.12"


def test_invalid_configured_prefix_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_prefix_config(tmp_path, "staging")
    rc, mock_cache = _run_resolving(tmp_path)
    assert rc == 1
    mock_cache.assert_not_called()
    err = capsys.readouterr().err
    assert "error:" in err
    assert "'staging'" in err


def test_env_image_override(tmp_path: Path) -> None:
    env = {"GH_TOKEN": "tok", "DOCKER_DEV_IMAGE": "custom:img"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", env, clear=True),
    ):
        main(["--", "echo", "hi"])
    args = mock_exec.call_args[0][1]
    assert "custom:img" in args


# -- command passthrough ------------------------------------------------------


def test_command_after_separator(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", env, clear=True),
    ):
        main(["--", "vrg-prepare-release", "--issue", "42"])
    args = mock_exec.call_args[0][1]
    assert args[-3:] == ["vrg-prepare-release", "--issue", "42"]


def test_command_without_separator(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", env, clear=True),
    ):
        main(["echo", "hi"])
    args = mock_exec.call_args[0][1]
    assert args[-2:] == ["echo", "hi"]


# -- network output -----------------------------------------------------------


def test_network_printed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    env = {"GH_TOKEN": "tok", "DOCKER_NETWORK": "mynet"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp"),
        patch.dict("os.environ", env, clear=True),
    ):
        main(["--", "cmd"])
    assert "Network:  mynet" in capsys.readouterr().out


# -- current directory vs resolved repo root (#4594) --------------------------


def _launch_from(
    cwd: Path, repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> MagicMock | AsyncMock:
    monkeypatch.chdir(cwd)
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=repo_root),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image") as mock_cache,
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", {"GH_TOKEN": "tok"}, clear=True),
    ):
        mock_cache.return_value = "ghcr.io/vergil-project/prod-base:latest"
        main(["--", "vrg-validate", "--check", "lint"])
    return mock_exec


def test_no_warning_at_repo_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mock_exec = _launch_from(tmp_path, tmp_path, monkeypatch)
    mock_exec.assert_called_once()
    assert "WARNING" not in capsys.readouterr().err


def test_warns_below_repo_root_and_carries_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A copied fixture with no .git of its own resolves the enclosing repo.
    copy = tmp_path / "build" / "tmp" / "fixture-copy"
    copy.mkdir(parents=True)
    mock_exec = _launch_from(copy, tmp_path, monkeypatch)
    # It warns and still runs, mounting the resolved root.
    mock_exec.assert_called_once()
    assert f"{tmp_path}:/workspace" in mock_exec.call_args[0][1]
    err = capsys.readouterr().err
    assert "WARNING: the current directory is not the root of the repo this run resolved." in err
    assert f"current directory: {copy}\n" in err
    assert f"repo root:         {tmp_path}\n" in err


def test_no_warning_when_root_is_named_through_a_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The same directory under two spellings is the repo root, not a mismatch.
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    _launch_from(real, link, monkeypatch)
    assert "WARNING" not in capsys.readouterr().err


# -- argv=None uses sys.argv --------------------------------------------------


def test_argv_none_uses_sys_argv(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch(
            "vergil_tooling.bin.vrg_container_run.sys.argv",
            ["vrg-container-run", "--", "echo"],
        ),
        patch.dict("os.environ", env, clear=True),
    ):
        main()
    mock_exec.assert_called_once()
    assert mock_exec.call_args[0][1][-1] == "echo"


# -- execvp call --------------------------------------------------------------


def test_calls_execvp(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", env, clear=True),
    ):
        main(["--", "cmd"])
    mock_exec.assert_called_once()
    assert mock_exec.call_args[0][0] == "docker"


def test_calls_execvp_nerdctl(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="nerdctl"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", env, clear=True),
    ):
        main(["--", "cmd"])
    mock_exec.assert_called_once()
    assert mock_exec.call_args[0][0] == "nerdctl"


# -- cache-aware image selection ----------------------------------------------


def test_non_python_uses_cached_image(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text("module example\n")
    cached = "ghcr.io/vergil-project/dev-go:1.26--feature-42--abcd1234"
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image", return_value=cached),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", env, clear=True),
    ):
        main(["--", "vrg-validate"])
    args = mock_exec.call_args[0][1]
    assert cached in args
    assert args[-1] == "vrg-validate"


def test_non_python_command_not_wrapped(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text("module example\n")
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch(
            "vergil_tooling.bin.vrg_container_run.ensure_cached_image",
            return_value="ghcr.io/vergil-project/dev-go:1.26",
        ),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", env, clear=True),
    ):
        main(["--", "echo", "hi"])
    args = mock_exec.call_args[0][1]
    assert args[-2:] == ["echo", "hi"]


def test_cached_image_diagnostic(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "go.mod").write_text("module example\n")
    cached = "ghcr.io/vergil-project/dev-go:1.26--feature-42--abcd1234"
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image", return_value=cached),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp"),
        patch.dict("os.environ", env, clear=True),
    ):
        main(["--", "cmd"])
    out = capsys.readouterr().out
    assert "(cached)" in out


# -- pull policy integration --------------------------------------------------


def test_cached_image_uses_pull_never(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text("module example\n")
    cached = "ghcr.io/vergil-project/dev-go:1.26--feature-42--abcd1234"
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image", return_value=cached),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", env, clear=True),
    ):
        main(["--", "cmd"])
    args = mock_exec.call_args[0][1]
    assert "--pull=always" not in args


def test_registry_image_uses_pull_always(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text("module example\n")
    base = "ghcr.io/vergil-project/prod-go:1.26"
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image", return_value=base),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", env, clear=True),
    ):
        main(["--", "cmd"])
    args = mock_exec.call_args[0][1]
    assert "--pull=always" in args


# -- [ci].versions authoritative container selection (issue #2468) ------------


def _write_python_config(root: Path, versions: str) -> None:
    (root / "vergil.toml").write_text(
        "[project]\n"
        'repository-type = "tooling"\n'
        'versioning-scheme = "semver"\n'
        'branching-model = "library-release"\n'
        'release-model = "tagged-release"\n'
        'primary-language = "python"\n'
        "[dependencies]\n"
        'vergil = "v2.1"\n'
        f"[ci]\nversions = {versions}\n"
    )


def _run_resolving(
    root: Path,
    resolver: Callable[[Path, str], Resolution | None] = container.repo_resolution,
    argv: list[str] | None = None,
) -> tuple[int, MagicMock | AsyncMock]:
    env = {"GH_TOKEN": "tok", WINDOW_ENV: str(FIXTURE_WINDOW)}
    with (
        patch("vergil_tooling.bin.vrg_container_run.repo_resolution", side_effect=resolver),
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=root),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch(
            "vergil_tooling.bin.vrg_container_run.ensure_cached_image", return_value="cached:img"
        ) as mock_cache,
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp"),
        patch.dict("os.environ", env, clear=True),
    ):
        rc = main(argv if argv is not None else ["--", "cmd"])
    return rc, mock_cache


def _write_prefix_config(root: Path, prefix: str) -> None:
    _write_python_config(root, '["3.12"]')
    text = (root / "vergil.toml").read_text()
    (root / "vergil.toml").write_text(
        text + f'[container]\nenv-prefixes = []\nprefix = "{prefix}"\n'
    )


def test_resolved_version_selects_container(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The resolver's primary version picks the container — the same resolution
    # CI uses, read from the window (epic vergil-project/.github#407).
    _write_python_config(tmp_path, '["3.12"]')
    _rc, mock_cache = _run_resolving(tmp_path)
    # ensure_cached_image(repo_root, lang, base, ...) — the base carries 3.12.
    assert mock_cache.call_args[0][2] == "ghcr.io/vergil-project/prod-python:3.12"
    assert "WARNING" not in capsys.readouterr().err


def test_pin_outside_window_stops_the_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # No fallback container: a pin the window does not build fails loudly.
    _write_python_config(tmp_path, '["3.11"]')
    rc, mock_cache = _run_resolving(tmp_path)
    assert rc == 1
    mock_cache.assert_not_called()
    err = capsys.readouterr().err
    assert "3.11" in err
    assert "DOCKER_DEV_IMAGE" in err


def test_app_multi_pin_stops_the_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # An app (repository-type tooling) builds exactly one version, so a list
    # of two fails loudly instead of picking one.
    _write_python_config(tmp_path, '["3.12", "3.13"]')
    rc, mock_cache = _run_resolving(tmp_path)
    assert rc == 1
    mock_cache.assert_not_called()
    err = capsys.readouterr().err
    assert "error: [ci].versions pins 2 versions (3.13, 3.12)" in err
    assert "pin a single version" in err


# -- validation-command override ([validation] in vergil.toml) ----------------


def test_validate_command_rewritten_by_override(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image", return_value="img:1"),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch(
            "vergil_tooling.bin.vrg_container_run.validation_container_command",
            return_value="uv run vrg-validate",
        ),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", env, clear=True),
    ):
        main(["--", "vrg-validate"])
    args = mock_exec.call_args[0][1]
    assert args[-3:] == ["uv", "run", "vrg-validate"]


def test_validate_override_preserves_trailing_args(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image", return_value="img:1"),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch(
            "vergil_tooling.bin.vrg_container_run.validation_container_command",
            return_value="uv run vrg-validate",
        ),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", env, clear=True),
    ):
        main(["--", "vrg-validate", "--check", "common"])
    args = mock_exec.call_args[0][1]
    assert args[-5:] == ["uv", "run", "vrg-validate", "--check", "common"]


def test_validate_override_printed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image", return_value="img:1"),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch(
            "vergil_tooling.bin.vrg_container_run.validation_container_command",
            return_value="uv run vrg-validate",
        ),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp"),
        patch.dict("os.environ", env, clear=True),
    ):
        main(["--", "vrg-validate"])
    assert "Command:  uv run vrg-validate" in capsys.readouterr().out


def test_non_validate_command_not_rewritten(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image", return_value="img:1"),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch(
            "vergil_tooling.bin.vrg_container_run.validation_container_command",
            return_value="uv run vrg-validate",
        ) as mock_override,
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", env, clear=True),
    ):
        main(["--", "echo", "hi"])
    args = mock_exec.call_args[0][1]
    assert args[-2:] == ["echo", "hi"]
    mock_override.assert_not_called()


def test_validate_default_no_override_passthrough(tmp_path: Path) -> None:
    # No vergil.toml in tmp_path: validation_container_command falls back to the
    # default "vrg-validate", so the command is unchanged (real-helper path).
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image", return_value="img:1"),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", env, clear=True),
    ):
        main(["--", "vrg-validate"])
    args = mock_exec.call_args[0][1]
    assert args[-1] == "vrg-validate"


# -- asserted primary-language drives image selection (issue #2858) -----------

_CPP_VERGIL_TOML = """\
[project]
repository-type = "library"
versioning-scheme = "semver"
branching-model = "library-release"
release-model = "tagged-release"
primary-language = "cpp"

[dependencies]
vergil = "v2.0"

[ci]
versions = ["clang-20"]
"""


def test_asserted_cpp_language_selects_cpp_image_without_markers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The reported bug: a freshly bootstrapped C++ repo declares
    # primary-language = "cpp" but has no CMakeLists.txt/conanfile yet. Image
    # selection must key off the asserted language, not filesystem markers, so
    # the C++ image is chosen instead of the base image (whose missing toolchain
    # produced the misleading `FileNotFoundError: conan`).
    (tmp_path / "vergil.toml").write_text(_CPP_VERGIL_TOML)
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch(
            "vergil_tooling.bin.vrg_container_run.ensure_cached_image", return_value="cached:img"
        ) as mock_cache,
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp"),
        patch.dict("os.environ", env, clear=True),
    ):
        main(["--", "echo", "hi"])
    # ensure_cached_image(repo_root, lang, base, ...) — lang and base both cpp.
    assert mock_cache.call_args[0][1] == "cpp"
    assert mock_cache.call_args[0][2] == "ghcr.io/vergil-project/prod-cpp-clang:20"
    assert "Language: cpp" in capsys.readouterr().out


def test_python_routes_through_cache(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    env = {"GH_TOKEN": "tok"}
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image") as mock_cache,
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp"),
        patch.dict("os.environ", env, clear=True),
    ):
        mock_cache.return_value = "ghcr.io/vergil-project/dev-python:3.14--develop--aabbccdd"
        main(["--", "uv", "run", "pytest"])
    mock_cache.assert_called_once()


def test_banner_flushed_before_exec_when_stdout_is_not_a_tty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Issue #3396: a pipe or file makes Python block-buffer stdout, and execvp
    # replaces the process without flushing it, so the banner was silently
    # lost. Model that stream and record what had reached it when execvp ran.
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="utf-8"))
    written_at_exec: list[str] = []

    def _exec(_prog: str, _args: list[str]) -> None:
        written_at_exec.append(raw.getvalue().decode())

    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch(
            "vergil_tooling.bin.vrg_container_run.ensure_cached_image", return_value="cached:img"
        ),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp", side_effect=_exec),
        patch.dict("os.environ", {"GH_TOKEN": "tok"}, clear=True),
    ):
        main(["--", "echo", "hi"])

    assert len(written_at_exec) == 1
    assert "Language: python" in written_at_exec[0]
    assert "Command:  echo hi" in written_at_exec[0]
    assert written_at_exec[0].rstrip().endswith("---")


# -- test-tuning env (issue #3322) ------------------------------------------


def test_test_context_explicit_passes_through() -> None:
    env = {"VRG_TEST_CONTEXT": "cloud-vm", "GITHUB_ACTIONS": "true"}
    with patch.dict("os.environ", env, clear=True):
        assert _test_context() == "cloud-vm"


def test_test_context_github_actions_is_ci() -> None:
    with patch.dict("os.environ", {"GITHUB_ACTIONS": "true"}, clear=True):
        assert _test_context() == "ci"


def test_test_context_falls_back_to_platform() -> None:
    with (
        patch.dict("os.environ", {}, clear=True),
        patch(
            "vergil_tooling.bin.vrg_container_run.platform_env.current_platform",
            return_value=Platform.LOCAL_VM,
        ),
    ):
        assert _test_context() == "local-vm"


def test_test_tuning_env_forwards_workers_override() -> None:
    with patch.dict("os.environ", {"VRG_TEST_WORKERS": " 12 "}, clear=True):
        assert _test_tuning_env() == {
            "VRG_TEST_CONTEXT": "physical-host",
            "VRG_TEST_WORKERS": "12",
        }


def test_test_tuning_env_omits_unset_workers() -> None:
    with patch.dict("os.environ", {}, clear=True):
        assert _test_tuning_env() == {"VRG_TEST_CONTEXT": "physical-host"}


def test_main_passes_test_tuning_env_to_container(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image", return_value="img"),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", {"GITHUB_ACTIONS": "true"}, clear=True),
    ):
        main(["--", "vrg-validate"])
    assert "VRG_TEST_CONTEXT=ci" in mock_exec.call_args[0][1]


def _launch_for_trivy(
    tmp_path: Path, runtime: str, env: dict[str, str]
) -> tuple[int, MagicMock | AsyncMock]:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    (repo / "pyproject.toml").write_text("[project]\n")
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=repo),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image", return_value="img"),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value=runtime),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", env, clear=True),
    ):
        rc = main(["--", "vrg-validate"])
    return rc, mock_exec


@pytest.mark.parametrize("runtime", ["docker", "nerdctl"])
@pytest.mark.parametrize("existing", [False, True], ids=["missing", "existing"])
def test_main_bind_mounts_the_trivy_cache_dir(
    tmp_path: Path, trivy_home: Path, runtime: str, existing: bool
) -> None:
    # The trivy stage's vulnerability database outlives the --rm container in
    # a per-user host directory, never in the bind-mounted working tree (issue
    # #4445). A bind mount, not a named volume, so nerdctl does not warn that
    # the volume already exists on every launch (issue #4469).
    host = trivy_home / ".cache" / "vergil" / "trivy"
    if existing:
        host.mkdir(parents=True)
        (host / "db").write_text("kept")
    rc, mock_exec = _launch_for_trivy(tmp_path, runtime, {})
    assert rc == 0
    assert mock_exec.call_args[0][0] == runtime
    args = mock_exec.call_args[0][1]
    mount = f"{host}:/var/cache/vergil/trivy"
    assert args[args.index(mount) - 1] == "-v"
    assert "VRG_TRIVY_CACHE_DIR=/var/cache/vergil/trivy" in args
    assert args.index(mount) < args.index("img")
    assert host.is_dir()
    if existing:
        assert (host / "db").read_text() == "kept"
    assert not any("vergil-trivy-cache" in a for a in args)
    assert not any(a in {"volume", "volumes"} for a in args)


def test_main_trivy_cache_dir_follows_xdg_cache_home(tmp_path: Path) -> None:
    xdg = tmp_path / "xdg"
    rc, mock_exec = _launch_for_trivy(tmp_path, "nerdctl", {"XDG_CACHE_HOME": str(xdg)})
    assert rc == 0
    host = xdg / "vergil" / "trivy"
    assert host.is_dir()
    assert f"{host}:/var/cache/vergil/trivy" in mock_exec.call_args[0][1]


@pytest.mark.parametrize("runtime", ["docker", "nerdctl"])
def test_main_fails_when_the_trivy_cache_dir_cannot_be_created(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], runtime: str
) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a directory")
    rc, mock_exec = _launch_for_trivy(tmp_path, runtime, {"XDG_CACHE_HOME": str(blocker)})
    assert rc == 1
    mock_exec.assert_not_called()
    err = capsys.readouterr().err
    assert "error: cannot create the Trivy cache directory:" in err
    assert str(blocker) in err


# -- Conan audit token injection (issue #2902) ----------------------------------

_TOKEN_ENV = "CONAN_AUDIT_PROVIDER_TOKEN_CONANCENTER"  # noqa: S105


def _run_cpp(
    tmp_path: Path, env: dict[str, str], conan_env: str | None = None
) -> tuple[int, list[str], dict[str, str]]:
    """Run main() for a cpp repo; return (rc, argv, environ seen at exec time)."""
    (tmp_path / "vergil.toml").write_text(_CPP_VERGIL_TOML)
    home = tmp_path / "home"
    home.mkdir()
    env_file = home / "conan.env"
    if conan_env is not None:
        env_file.write_text(conan_env)
    seen: dict[str, str] = {}
    argv: list[str] = []

    def _exec(_prog: str, args: list[str]) -> None:
        argv.extend(args)
        seen.update(os.environ)

    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch(
            "vergil_tooling.bin.vrg_container_run.ensure_cached_image", return_value="cached:img"
        ),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp", side_effect=_exec),
        patch("vergil_tooling.lib.conan_token.conan_env_path", return_value=env_file),
        patch.dict("os.environ", env, clear=True),
    ):
        rc = main(["--", "vrg-validate"])
    return rc, argv, seen


def test_cpp_injects_token_from_conan_env_by_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # No token in the ambient env (a zsh or non-interactive shell): the token is
    # read from conan.env and handed to the runtime through its environment.
    rc, argv, seen = _run_cpp(
        tmp_path, {}, conan_env=f"export {_TOKEN_ENV}=placeholder-from-file\n"
    )
    assert rc == 0
    assert argv[argv.index(_TOKEN_ENV) - 1] == "-e"
    assert not any("placeholder-from-file" in a for a in argv)
    assert seen[_TOKEN_ENV] == "placeholder-from-file"
    out = capsys.readouterr().out
    assert "conan.env" in out
    assert "placeholder-from-file" not in out


def test_cpp_explicit_env_token_wins(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, argv, seen = _run_cpp(
        tmp_path,
        {_TOKEN_ENV: "placeholder-from-env"},
        conan_env=f"export {_TOKEN_ENV}=placeholder-from-file\n",
    )
    assert rc == 0
    assert _TOKEN_ENV in argv
    assert seen[_TOKEN_ENV] == "placeholder-from-env"
    assert "environment" in capsys.readouterr().out


def test_cpp_without_token_injects_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Absent everywhere: keep the #2895 behaviour (vrg-validate skips the scan).
    rc, argv, seen = _run_cpp(tmp_path, {})
    assert rc == 0
    assert _TOKEN_ENV not in argv
    assert _TOKEN_ENV not in seen
    assert "no audit token" in capsys.readouterr().out


def test_cpp_malformed_conan_env_fails_loudly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, argv, _ = _run_cpp(tmp_path, {}, conan_env="export do-not-print-me\n")
    assert rc == 1
    assert argv == []
    err = capsys.readouterr().err
    assert "Conan audit token" in err
    assert "conan.env" in err
    assert "do-not-print-me" not in err


def test_non_cpp_repo_never_resolves_token(tmp_path: Path) -> None:
    # The token is only consumed by the cpp audit; other repos never read the
    # files, so a broken token file cannot fail them.
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image", return_value="img"),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch("vergil_tooling.lib.conan_token.resolve_conan_audit_token") as mock_resolve,
        patch.dict("os.environ", {}, clear=True),
    ):
        main(["--", "echo", "hi"])
    mock_resolve.assert_not_called()
    assert _TOKEN_ENV not in mock_exec.call_args[0][1]


# -- VRG_VERSION_WINDOW override (issue #3392) ---------------------------------


def _run_with_env(
    tmp_path: Path, env: dict[str, str]
) -> tuple[int, MagicMock | AsyncMock, MagicMock | AsyncMock]:
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch(
            "vergil_tooling.bin.vrg_container_run.ensure_cached_image", return_value="cached:img"
        ) as mock_cache,
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", env, clear=True),
    ):
        rc = main(["--", "vrg-ci-resolve"])
    return rc, mock_cache, mock_exec


def test_version_window_set_is_mounted_and_rewritten(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    window_file = tmp_path / "window.json"
    window_file.write_text(FIXTURE_WINDOW.read_text())
    rc, _cache, mock_exec = _run_with_env(tmp_path, {WINDOW_ENV: str(window_file)})
    assert rc == 0
    args = mock_exec.call_args[0][1]
    assert f"{window_file.resolve()}:{VERSION_WINDOW_MOUNT}:ro" in args
    assert f"{WINDOW_ENV}={VERSION_WINDOW_MOUNT}" in args
    assert f"{WINDOW_ENV}={window_file}" not in args
    assert f"Window:   {window_file.resolve()} (VRG_VERSION_WINDOW)" in capsys.readouterr().out


def test_version_window_unset_changes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, _cache, mock_exec = _run_with_env(tmp_path, {})
    assert rc == 0
    args = mock_exec.call_args[0][1]
    assert not any(VERSION_WINDOW_MOUNT in a for a in args)
    assert not any(a.startswith(WINDOW_ENV) for a in args)
    assert "Window:" not in capsys.readouterr().out


def test_version_window_missing_file_fails_on_host(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "absent" / "window.json"
    rc, mock_cache, mock_exec = _run_with_env(tmp_path, {WINDOW_ENV: str(missing)})
    assert rc == 1
    mock_cache.assert_not_called()
    mock_exec.assert_not_called()
    err = capsys.readouterr().err
    assert str(missing.resolve()) in err
    assert WINDOW_ENV in err


# -- local-settings guard (epic vergil-project/.github#558) -------------------


def test_vrg_container_run_refuses_for_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = local_settings_violation(tmp_path, monkeypatch)
    with (
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime") as mock_runtime,
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", {"VRG_IDENTITY_MODE": "user"}, clear=True),
    ):
        assert main(["--", "vrg-validate"]) == 1
    mock_runtime.assert_not_called()
    mock_exec.assert_not_called()
    lines = capsys.readouterr().err.splitlines()
    assert lines[0] == local_settings.REFUSAL_TEMPLATE.format(path=path)
    assert lines[1] == local_settings.AGENT_LINE


def test_vrg_container_run_warns_for_human(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = local_settings_violation(tmp_path, monkeypatch)
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.assert_runtime_available"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image", return_value="img:1"),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", {}, clear=True),
    ):
        main(["--", "true"])
    mock_exec.assert_called_once()
    assert local_settings.WARNING_TEMPLATE.format(path=path) in capsys.readouterr().err.splitlines()


# -- a package.json that cannot be parsed (epic vergil-project/.github#1174) ----


def test_container_run_reports_broken_package_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # No declared language, so detection reads the broken package.json: the run
    # stops with one ERROR line and no traceback, before any image work.
    (tmp_path / "package.json").write_text("{not json")
    with (
        patch("vergil_tooling.bin.vrg_container_run.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_container_run.detect_runtime", return_value="docker"),
        patch("vergil_tooling.bin.vrg_container_run.ensure_cached_image") as mock_cache,
        patch("vergil_tooling.bin.vrg_container_run.os.execvp") as mock_exec,
        patch.dict("os.environ", {}, clear=True),
        pytest.raises(SystemExit) as excinfo,
    ):
        main(["--", "echo", "hi"])
    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert err.startswith(f"ERROR: package.json at {tmp_path / 'package.json'} cannot be parsed")
    assert "Traceback" not in err
    mock_cache.assert_not_called()
    mock_exec.assert_not_called()
