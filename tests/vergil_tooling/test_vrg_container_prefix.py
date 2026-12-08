"""Tests for the vrg-container-prefix resolver CLI."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from vergil_tooling.bin import vrg_container_prefix as cli

if TYPE_CHECKING:
    from pathlib import Path

_VALID_TOML = """\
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
"""


def _run(root: Path, argv: list[str]) -> int:
    with patch("vergil_tooling.bin.vrg_container_prefix.git.repo_root", return_value=root):
        return cli.main(argv)


def test_no_config_prints_prod(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(tmp_path, []) == 0
    assert capsys.readouterr().out == "prod\n"


def test_config_prefix_is_printed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "vergil.toml").write_text(
        _VALID_TOML + '[container]\nenv-prefixes = []\nprefix = "dev"\n'
    )
    assert _run(tmp_path, []) == 0
    assert capsys.readouterr().out == "dev\n"


def test_config_without_prefix_key_prints_prod(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "vergil.toml").write_text(_VALID_TOML)
    assert _run(tmp_path, []) == 0
    assert capsys.readouterr().out == "prod\n"


def test_flag_overrides_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "vergil.toml").write_text(
        _VALID_TOML + '[container]\nenv-prefixes = []\nprefix = "dev"\n'
    )
    assert _run(tmp_path, ["--prefix", "prod"]) == 0
    assert capsys.readouterr().out == "prod\n"


def test_flag_dev_without_config_prints_dev(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, ["--prefix", "dev"]) == 0
    assert capsys.readouterr().out == "dev\n"


def test_output_is_exactly_one_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _run(tmp_path, [])
    lines = capsys.readouterr().out.splitlines()
    assert lines == ["prod"]


def test_invalid_configured_value_exits_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "vergil.toml").write_text(
        _VALID_TOML + '[container]\nenv-prefixes = []\nprefix = "staging"\n'
    )
    assert _run(tmp_path, []) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error:" in captured.err
    assert "'staging'" in captured.err


def test_invalid_flag_value_exits_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        _run(tmp_path, ["--prefix", "staging"])
    assert excinfo.value.code != 0
    assert "staging" in capsys.readouterr().err


def test_help_flag_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        cli.main(["--help"])
    assert excinfo.value.code == 0
    assert "--prefix" in capsys.readouterr().out


def test_resolves_the_repo_root_not_the_cwd(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Run from a subdirectory with no vergil.toml: the repo root decides.
    sub = tmp_path / "pkg"
    sub.mkdir()
    (tmp_path / "vergil.toml").write_text(
        _VALID_TOML + '[container]\nenv-prefixes = []\nprefix = "dev"\n'
    )
    monkeypatch.chdir(sub)
    assert _run(tmp_path, []) == 0
    assert capsys.readouterr().out == "dev\n"
