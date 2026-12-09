"""Tests for the ``vrg-diagram`` command (``bin/vrg_diagram.py``)."""

from __future__ import annotations

import os
import stat
import subprocess
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

from vergil_tooling.bin import vrg_diagram

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_MOD = "vergil_tooling.bin.vrg_diagram"

_FAKE_D2 = """\
#!/bin/sh
src="$3"
out="$4"
if grep -q BAD "$src"; then
    echo "fake d2: line 1: unexpected token" >&2
    exit 1
fi
printf '<?xml version="1.0"?><svg/>' > "$out"
"""


@pytest.fixture
def fake_d2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    script = bin_dir / "d2"
    script.write_text(_FAKE_D2)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")


@pytest.fixture
def in_container() -> Iterator[MagicMock]:
    with patch(_MOD + ".in_dev_container", return_value=True) as mock:
        yield mock


def _git_repo(path: Path) -> None:
    subprocess.run(["git", "-C", str(path), "init", "-q"], check=True, capture_output=True)  # noqa: S603, S607


def test_render_outside_container_exits_1(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with patch(_MOD + ".in_dev_container", return_value=False):
        assert vrg_diagram.main(["render"]) == 1
    err = capsys.readouterr().err
    assert "vrg-container-run" in err


def test_render_with_no_sources_exits_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    in_container: MagicMock,
) -> None:
    _git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)

    assert vrg_diagram.main(["render"]) == 1
    assert "no .d2 source found" in capsys.readouterr().err


def test_render_outside_a_repo_exits_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    in_container: MagicMock,
) -> None:
    not_a_repo = tmp_path / "plain"
    not_a_repo.mkdir()
    monkeypatch.chdir(not_a_repo)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))

    assert vrg_diagram.main(["render"]) == 1
    assert "ERROR: git failed" in capsys.readouterr().err


def test_render_default_renders_every_discovered_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    in_container: MagicMock,
    fake_d2: None,
) -> None:
    _git_repo(tmp_path)
    (tmp_path / "context.d2").write_text("a -> b\n")
    monkeypatch.chdir(tmp_path)

    assert vrg_diagram.main(["render"]) == 0
    assert (tmp_path / "context.svg").read_text().startswith("<?xml")
    assert str(tmp_path / "context.svg") in capsys.readouterr().out


def test_render_named_paths_exit_0(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    in_container: MagicMock,
    fake_d2: None,
) -> None:
    source = tmp_path / "flow.d2"
    source.write_text("a -> b\n")

    assert vrg_diagram.main(["render", str(source)]) == 0
    assert (tmp_path / "flow.svg").exists()
    assert capsys.readouterr().err == ""


def test_render_reports_each_problem_and_exits_1(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    in_container: MagicMock,
    fake_d2: None,
) -> None:
    good = tmp_path / "good.d2"
    good.write_text("a -> b\n")
    bad = tmp_path / "bad.d2"
    bad.write_text("BAD ->\n")
    missing = tmp_path / "missing.d2"

    assert vrg_diagram.main(["render", str(bad), str(good), str(missing)]) == 1

    err = capsys.readouterr().err
    assert f"ERROR: {bad}" in err
    assert "unexpected token" in err
    assert f"ERROR: {missing}: no such source file" in err
    assert (tmp_path / "good.svg").exists()
    assert not (tmp_path / "bad.svg").exists()
