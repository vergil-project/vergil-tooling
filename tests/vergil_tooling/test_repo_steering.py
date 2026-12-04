"""Tests for ``vergil_tooling.lib.repo_steering``: a repo's own CLAUDE.md steering."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from vergil_tooling.lib import repo_config, repo_steering
from vergil_tooling.lib.repo_config import ClaudeMdMarkerError

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_BEGIN = "<!-- vergil:template:claude-md:begin -->"
_END = "<!-- vergil:template:claude-md:end -->"
_WRAPPED_HEADER = (
    "# CLAUDE.md\n\nThis file provides guidance to Claude Code (claude.ai/code) when working in\n"
    "this repository.\n\n"
)
_ONE_LINE_HEADER = (
    "# CLAUDE.md\n\nThis file provides guidance to Claude Code when working in this repository.\n\n"
)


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


def test_own_text_above_and_below_region() -> None:
    text = f"{_WRAPPED_HEADER}Above note\n\n{_BEGIN}\n## Memory\n- x\n{_END}\n\nBelow note\n"
    assert repo_steering.own_steering(text) == "Above note\n\nBelow note\n"


def test_standard_header_dropped() -> None:
    region = f"{_BEGIN}\n## Memory\n- x\n{_END}\n"
    for header in (_WRAPPED_HEADER, _ONE_LINE_HEADER):
        assert repo_steering.own_steering(f"{header}Kept\n\n{region}") == "Kept\n"


def test_only_template_is_empty() -> None:
    template = repo_config.load_claude_md_template()
    text = f"{_WRAPPED_HEADER}{_BEGIN}\n{template}{_END}\n"
    assert repo_steering.own_steering(text) == ""


def test_fixture_project_name_kept() -> None:
    template = repo_config.load_claude_md_template()
    text = f"{_ONE_LINE_HEADER}**Project name**: x\n\n{_BEGIN}\n{template}{_END}\n"
    assert repo_steering.own_steering(text) == "**Project name**: x\n"


@pytest.mark.parametrize(
    "text",
    [
        "# CLAUDE.md\n\nno markers here\n",
        f"{_BEGIN}\n- a\n{_BEGIN}\n- b\n{_END}\n",
        f"{_END}\n- a\n{_BEGIN}\n",
    ],
    ids=["none", "two-begins", "end-before-begin"],
)
def test_broken_markers_raise(text: str) -> None:
    with pytest.raises(ClaudeMdMarkerError):
        repo_steering.own_steering(text)


def test_reads_committed_not_worktree(commit_claude_md: Callable[[str], Path]) -> None:
    root = commit_claude_md(f"{_BEGIN}\n- committed\n{_END}\nHEAD note\n")
    (root / "CLAUDE.md").write_text(f"{_BEGIN}\n- edited\n{_END}\nWorktree note\n")
    assert repo_steering.own_steering_at(root, "HEAD") == "HEAD note\n"


def test_missing_claude_md_at_rev(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q", "-b", "develop")
    (tmp_path / "README.md").write_text("# r\n")
    _git(tmp_path, "add", "README.md")
    _git(tmp_path, "commit", "-q", "-m", "base")
    with pytest.raises(repo_steering.MissingClaudeMdError):
        repo_steering.own_steering_at(tmp_path, "HEAD")


def test_unknown_rev(commit_claude_md: Callable[[str], Path]) -> None:
    root = commit_claude_md(f"{_BEGIN}\n- x\n{_END}\n")
    with pytest.raises(subprocess.CalledProcessError):
        repo_steering.own_steering_at(root, "no-such-rev")


@pytest.mark.parametrize("rev", ["", "-x", "--no-such-option"])
def test_option_like_rev_refused(commit_claude_md: Callable[[str], Path], rev: str) -> None:
    root = commit_claude_md(f"{_BEGIN}\n- x\n{_END}\n")
    with pytest.raises(ValueError, match="not a git revision"):
        repo_steering.own_steering_at(root, rev)
