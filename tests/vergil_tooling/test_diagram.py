"""Tests for the D2 render wrapper and source discovery (``lib/diagram.py``).

The render tests run the real ``d2`` binary that the dev container ships
(pinned, see ``vergil-containers`` ``docker/pins``). They fail when ``d2`` is
not on ``PATH``; there is no skip and no fake binary. Only the test that
checks the missing-binary error removes ``d2`` from ``PATH``.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from vergil_tooling.lib import diagram

if TYPE_CHECKING:
    from pathlib import Path


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)  # noqa: S603, S607


def test_render_writes_svg_beside_source(tmp_path: Path) -> None:
    source = tmp_path / "context.d2"
    source.write_text("a -> b\n")

    svg = diagram.render(source)

    assert svg == tmp_path / "context.svg"
    assert svg.is_file()
    assert svg.read_text().startswith(("<?xml", "<svg"))


def test_render_reports_d2_failure(tmp_path: Path) -> None:
    source = tmp_path / "broken.d2"
    source.write_text("a -> {\n")

    with pytest.raises(diagram.DiagramError, match=r"d2 failed \(exit [1-9]\d*\): \S") as info:
        diagram.render(source)

    assert str(source) in str(info.value)
    assert not (tmp_path / "broken.svg").exists()


def test_render_names_missing_source(tmp_path: Path) -> None:
    source = tmp_path / "gone.d2"

    with pytest.raises(diagram.DiagramError, match="no such source file"):
        diagram.render(source)


def test_render_reports_missing_d2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "context.d2"
    source.write_text("a -> b\n")
    empty_bin = tmp_path / "emptybin"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin))

    with pytest.raises(diagram.DiagramError, match="d2 is not on PATH"):
        diagram.render(source)


def test_find_sources_includes_untracked_source(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text("ignored.d2\n")
    (tmp_path / "staged.d2").write_text("a -> b\n")
    _git(tmp_path, "add", "staged.d2", ".gitignore")
    (tmp_path / "untracked.d2").write_text("a -> b\n")
    (tmp_path / "ignored.d2").write_text("a -> b\n")
    (tmp_path / "notes.md").write_text("not a source\n")

    found = diagram.find_sources(tmp_path)

    assert found == [tmp_path / "staged.d2", tmp_path / "untracked.d2"]
