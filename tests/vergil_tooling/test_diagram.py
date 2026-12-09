"""Tests for the D2 render wrapper and source discovery (``lib/diagram.py``).

The D2 binary is replaced by a small shell script on ``PATH`` that copies
its output file and fails on a marker word, so these tests pin the wrapper's
behaviour (the arguments it passes, where the SVG lands, how a failure is
reported) without depending on D2's own output.
"""

from __future__ import annotations

import os
import stat
import subprocess
from typing import TYPE_CHECKING

import pytest

from vergil_tooling.lib import diagram

if TYPE_CHECKING:
    from pathlib import Path

_FAKE_D2 = """\
#!/bin/sh
# Fake d2: args are --layout elk <src> <out>.
src="$3"
out="$4"
if [ ! -f "$src" ]; then
    echo "fake d2: cannot read $src" >&2
    exit 2
fi
if grep -q BAD "$src"; then
    echo "fake d2: line 1: unexpected token" >&2
    exit 1
fi
printf '<?xml version="1.0"?><svg/>' > "$out"
"""


@pytest.fixture
def fake_d2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    script = bin_dir / "d2"
    script.write_text(_FAKE_D2)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return script


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)  # noqa: S603, S607


def test_render_writes_svg_beside_source(tmp_path: Path, fake_d2: Path) -> None:
    source = tmp_path / "context.d2"
    source.write_text("a -> b\n")

    svg = diagram.render(source)

    assert svg == tmp_path / "context.svg"
    assert svg.read_text().startswith("<?xml")


def test_render_reports_d2_failure(tmp_path: Path, fake_d2: Path) -> None:
    source = tmp_path / "broken.d2"
    source.write_text("BAD ->\n")

    with pytest.raises(diagram.DiagramError, match="unexpected token") as info:
        diagram.render(source)

    assert str(source) in str(info.value)
    assert not (tmp_path / "broken.svg").exists()


def test_render_names_missing_source(tmp_path: Path, fake_d2: Path) -> None:
    source = tmp_path / "gone.d2"

    with pytest.raises(diagram.DiagramError, match="no such source file"):
        diagram.render(source)


def test_render_reports_missing_d2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
