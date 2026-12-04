"""Tests for ``vrg-repo-steering``: it prints a repo's own steering at a revision."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from vergil_tooling.bin import vrg_repo_steering
from vergil_tooling.lib import repo_config, repo_steering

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


def test_prints_own_text_and_exits_0(commit_claude_md: Callable[[str], Path], capsys: Cap) -> None:
    root = commit_claude_md(
        f"# CLAUDE.md\n\nThis file provides guidance to Claude Code when working.\n\n"
        f"Own rule\n\n{_BEGIN}\n## Memory\n- x\n{_END}\n"
    )
    code = vrg_repo_steering.main(["--rev", "HEAD", "--repo-root", str(root)])
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == "Own rule\n"
    assert captured.err == ""


def test_template_only_prints_nothing_and_exits_0(
    commit_claude_md: Callable[[str], Path], capsys: Cap
) -> None:
    template = repo_config.load_claude_md_template()
    root = commit_claude_md(f"{_BEGIN}\n{template}{_END}\n")
    code = vrg_repo_steering.main(["--rev", "HEAD", "--repo-root", str(root)])
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == ""
    assert captured.err == ""


def test_read_failure_exits_1_with_a_named_line(
    commit_claude_md: Callable[[str], Path], capsys: Cap
) -> None:
    root = commit_claude_md(f"{_BEGIN}\n- x\n{_END}\n")
    code = vrg_repo_steering.main(["--rev", "no-such-rev", "--repo-root", str(root)])
    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert captured.err.startswith(f"vrg-repo-steering: {root}: ")


def test_git_that_cannot_run_exits_1(
    commit_claude_md: Callable[[str], Path], capsys: Cap, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = commit_claude_md(f"{_BEGIN}\n- x\n{_END}\n")

    def cannot_run(*_args: object) -> str:
        msg = "No such file or directory: 'git'"
        raise FileNotFoundError(msg)

    monkeypatch.setattr(repo_steering, "own_steering_at", cannot_run)
    code = vrg_repo_steering.main(["--rev", "HEAD", "--repo-root", str(root)])
    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert captured.err == (
        f"vrg-repo-steering: {root}: could not run git: No such file or directory: 'git'\n"
    )


def test_refused_rev_exits_2(commit_claude_md: Callable[[str], Path], capsys: Cap) -> None:
    root = commit_claude_md(f"{_BEGIN}\n- x\n{_END}\n")
    code = vrg_repo_steering.main(["--rev", "", "--repo-root", str(root)])
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert captured.err.startswith(f"vrg-repo-steering: {root}: ")


def test_no_claude_md_exits_3(tmp_path: Path, capsys: Cap) -> None:
    _git(tmp_path, "init", "-q", "-b", "develop")
    (tmp_path / "README.md").write_text("# r\n")
    _git(tmp_path, "add", "README.md")
    _git(tmp_path, "commit", "-q", "-m", "base")
    code = vrg_repo_steering.main(["--rev", "HEAD", "--repo-root", str(tmp_path)])
    captured = capsys.readouterr()
    assert code == 3
    assert captured.out == ""
    assert captured.err == f"vrg-repo-steering: {tmp_path}: no CLAUDE.md at HEAD\n"


def test_broken_markers_exit_4(commit_claude_md: Callable[[str], Path], capsys: Cap) -> None:
    root = commit_claude_md("# CLAUDE.md\n\nno markers here\n")
    code = vrg_repo_steering.main(["--rev", "HEAD", "--repo-root", str(root)])
    captured = capsys.readouterr()
    assert code == 4
    assert captured.out == ""
    assert captured.err.startswith(f"vrg-repo-steering: {root}: ")


def test_rev_is_required(capsys: Cap) -> None:
    with pytest.raises(SystemExit) as exc:
        vrg_repo_steering.main([])
    assert exc.value.code == 2
    assert "--rev" in capsys.readouterr().err
