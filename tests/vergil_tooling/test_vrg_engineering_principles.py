"""Tests for ``vrg-engineering-principles``: it prints CLAUDE.md's principles at a revision."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from vergil_tooling.bin import vrg_engineering_principles
from vergil_tooling.lib import repo_config

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

Cap = pytest.CaptureFixture[str]

_BEGIN = "<!-- vergil:template:claude-md:begin -->"
_END = "<!-- vergil:template:claude-md:end -->"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            *args,
        ],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.fixture
def commit_claude_md(tmp_path: Path) -> Callable[[str], Path]:
    """Return a function that commits a CLAUDE.md with the given text in a fresh repo."""

    def commit(text: str) -> Path:
        _git(tmp_path, "init", "-q", "-b", "develop")
        (tmp_path / "CLAUDE.md").write_text(text)
        _git(tmp_path, "add", "CLAUDE.md")
        _git(tmp_path, "commit", "-q", "-m", "base")
        return tmp_path

    return commit


def test_prints_the_section_and_exits_0(
    commit_claude_md: Callable[[str], Path], capsys: Cap
) -> None:
    root = commit_claude_md(f"{_BEGIN}\n## Engineering principles\n- rule\n\n## Next\n{_END}\n")
    code = vrg_engineering_principles.main(["--rev", "HEAD", "--repo-root", str(root)])
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == "## Engineering principles\n- rule\n"
    assert captured.err == ""


def test_prints_the_section_of_the_template_region(
    commit_claude_md: Callable[[str], Path], capsys: Cap
) -> None:
    template = repo_config.load_claude_md_template()
    root = commit_claude_md(f"{_BEGIN}\n{template}{_END}\n")
    code = vrg_engineering_principles.main(["--rev", "HEAD", "--repo-root", str(root)])
    assert code == 0
    assert capsys.readouterr().out == repo_config.engineering_principles(
        f"{_BEGIN}\n{template}{_END}\n"
    )


def test_missing_section_exits_1_with_a_named_error(
    commit_claude_md: Callable[[str], Path], capsys: Cap
) -> None:
    root = commit_claude_md(f"{_BEGIN}\n## Memory\n- x\n{_END}\n")
    code = vrg_engineering_principles.main(["--rev", "HEAD", "--repo-root", str(root)])
    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "ERROR:" in captured.err
    assert "Engineering principles" in captured.err


def test_missing_region_exits_1_with_a_named_error(
    commit_claude_md: Callable[[str], Path], capsys: Cap
) -> None:
    root = commit_claude_md("## Engineering principles\n- rule\n")
    code = vrg_engineering_principles.main(["--rev", "HEAD", "--repo-root", str(root)])
    captured = capsys.readouterr()
    assert code == 1
    assert "no template markers" in captured.err


def test_missing_claude_md_at_rev_exits_1(tmp_path: Path, capsys: Cap) -> None:
    _git(tmp_path, "init", "-q", "-b", "develop")
    (tmp_path / "README.md").write_text("# r\n")
    _git(tmp_path, "add", "README.md")
    _git(tmp_path, "commit", "-q", "-m", "base")
    code = vrg_engineering_principles.main(["--rev", "HEAD", "--repo-root", str(tmp_path)])
    assert code == 1
    assert "ERROR:" in capsys.readouterr().err


def test_unknown_rev_exits_1(commit_claude_md: Callable[[str], Path], capsys: Cap) -> None:
    root = commit_claude_md(f"{_BEGIN}\n## Engineering principles\n- rule\n{_END}\n")
    code = vrg_engineering_principles.main(["--rev", "no-such-rev", "--repo-root", str(root)])
    assert code == 1
    assert "ERROR:" in capsys.readouterr().err


def test_rev_is_required(capsys: Cap) -> None:
    with pytest.raises(SystemExit) as exc:
        vrg_engineering_principles.main([])
    assert exc.value.code == 2
    assert "--rev" in capsys.readouterr().err
