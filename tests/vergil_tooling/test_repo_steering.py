"""Tests for ``vergil_tooling.lib.repo_steering``: a repo's own CLAUDE.md steering."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from vergil_tooling.lib import forge_access, repo_config, repo_steering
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


# --- the dispatch mode's lookups ------------------------------------------------


def make_repo(
    root: Path,
    org: str,
    name: str,
    *,
    claude_md: str | None = None,
    vergil_toml: bool = True,
    origin: str | None = "",
    path: Path | None = None,
) -> Path:
    """Create a git repo at ``root/org/name`` (or *path*) with ``origin/develop`` set.

    *origin* is the slug its origin names (default ``org/name``, ``None`` for no
    origin remote).
    """
    repo = path if path is not None else root / org / name
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "develop")
    (repo / "README.md").write_text("# r\n")
    if claude_md is not None:
        (repo / "CLAUDE.md").write_text(claude_md)
    if vergil_toml:
        (repo / "vergil.toml").write_text("[repo]\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    if origin is not None:
        slug = origin or f"{org}/{name}"
        _git(repo, "remote", "add", "origin", f"https://github.com/{slug}.git")
        _git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    return repo


@pytest.mark.parametrize("ref", ["../x", "a/..", "./b", "a/b/c", "a", "a/", "/b", "", "a/b c"])
def test_rejects_unsafe_ref_components(ref: str) -> None:
    with pytest.raises(repo_steering.SteeringResolveError):
        repo_steering.parse_task_repo(ref)


def test_accepts_plain_ref() -> None:
    assert repo_steering.parse_task_repo("vergil-project/.github") == ("vergil-project", ".github")


def test_projects_root_from_main_clone(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    session = make_repo(root, "o", "sess")
    assert repo_steering.session_clone(session) == session.resolve()
    assert repo_steering.projects_root(session) == root.resolve()


def test_projects_root_from_worktree_launch(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    session = make_repo(root, "o", "sess")
    worktree = session / ".worktrees" / "w"
    _git(session, "worktree", "add", "-q", "-b", "feature/w", str(worktree))
    assert repo_steering.projects_root(worktree) == root.resolve()


def test_projects_root_resolves_symlinked_launch_dir(tmp_path: Path) -> None:
    target_root = tmp_path / "vergil" / "projects"
    session = make_repo(target_root, "o", "sess")
    host = tmp_path / "host" / "o"
    host.mkdir(parents=True)
    launch = host / "sess"
    launch.symlink_to(session, target_is_directory=True)
    assert repo_steering.projects_root(launch) == target_root.resolve()


def test_session_outside_a_checkout_is_resolve_error(tmp_path: Path) -> None:
    with pytest.raises(repo_steering.SteeringResolveError, match="not in a readable git checkout"):
        repo_steering.session_clone(tmp_path)


_FORGE = "http://forge.home.arpa:3300/"


@pytest.fixture(autouse=True)
def _no_forge(monkeypatch: pytest.MonkeyPatch) -> None:
    """No forge is configured unless a test sets one, so the host's origin file is never read."""
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: None)


def test_is_origin_true_for_a_forge_clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: _FORGE)
    repo = make_repo(tmp_path, "o", "x", origin=None)
    _git(repo, "remote", "add", "origin", f"{_FORGE}o/x.git")
    assert repo_steering.is_origin(repo, "o/x")
    assert not repo_steering.is_origin(repo, "o/other")


def test_is_origin_false_for_a_forge_clone_with_no_forge(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, "o", "x", origin=None)
    _git(repo, "remote", "add", "origin", f"{_FORGE}o/x.git")
    assert not repo_steering.is_origin(repo, "o/x")


def test_is_origin_ignores_case(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, "Org", "Repo")
    assert repo_steering.is_origin(repo, "org/repo")
    assert not repo_steering.is_origin(repo, "org/other")
    assert not repo_steering.is_origin(make_repo(tmp_path, "o", "bare", origin=None), "o/bare")


def test_task_clone_conventional_path(tmp_path: Path) -> None:
    clone = make_repo(tmp_path, "o", "x")
    assert repo_steering.task_clone("o", "x", tmp_path) == clone.resolve()


def test_task_clone_wrong_origin_falls_back(tmp_path: Path) -> None:
    make_repo(tmp_path, "o", "x", origin="other/x")
    real = make_repo(tmp_path, "elsewhere", "x2", origin="o/x")
    assert repo_steering.task_clone("o", "x", tmp_path) == real.resolve()


def test_task_clone_missing(tmp_path: Path) -> None:
    make_repo(tmp_path, "o", "y")
    with pytest.raises(repo_steering.SteeringResolveError, match="o/x"):
        repo_steering.task_clone("o", "x", tmp_path)


def test_task_clone_two_clones_is_resolve_error(tmp_path: Path) -> None:
    make_repo(tmp_path, "a", "x1", origin="o/x")
    make_repo(tmp_path, "b", "x2", origin="o/x")
    with pytest.raises(repo_steering.SteeringResolveError, match="o/x"):
        repo_steering.task_clone("o", "x", tmp_path)


def test_unreadable_origin_is_resolve_error(tmp_path: Path) -> None:
    broken = make_repo(tmp_path, "a", "broken")
    (broken / ".git" / "config").write_text("[remote\n")
    with pytest.raises(repo_steering.SteeringResolveError, match="cannot read the origin"):
        repo_steering.task_clone("o", "x", tmp_path)


def test_missing_root_is_resolve_error(tmp_path: Path) -> None:
    with pytest.raises(repo_steering.SteeringResolveError, match="does not exist"):
        repo_steering.task_clone("o", "x", tmp_path / "nowhere")


def test_deadline_error_is_never_caught_by_the_lookups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def deadline(*_args: object) -> Path:
        raise repo_steering.SteeringDeadlineError

    monkeypatch.setattr(repo_steering.clones, "main_clone", deadline)
    with pytest.raises(repo_steering.SteeringDeadlineError):
        repo_steering.task_clone("o", "x", tmp_path)


def test_fleet_repo_passes(tmp_path: Path) -> None:
    clone = make_repo(tmp_path, "o", "x")
    make_repo(tmp_path, "o", ".github")
    repo_steering.check_fleet_repo("o", "x", clone, tmp_path)


def test_not_fleet_without_vergil_toml(tmp_path: Path) -> None:
    clone = make_repo(tmp_path, "o", "x", vergil_toml=False)
    make_repo(tmp_path, "o", ".github")
    with pytest.raises(repo_steering.SteeringResolveError, match="vergil.toml"):
        repo_steering.check_fleet_repo("o", "x", clone, tmp_path)


def test_not_fleet_without_org_home(tmp_path: Path) -> None:
    clone = make_repo(tmp_path, "o", "x")
    with pytest.raises(repo_steering.SteeringResolveError, match=r"o/\.github"):
        repo_steering.check_fleet_repo("o", "x", clone, tmp_path)


def test_framed_block() -> None:
    assert repo_steering.framed("o/x", "Own rule\n") == (
        "## Steering for o/x (its CLAUDE.md, outside the managed template)\n\n"
        "These rules apply to work in o/x, in addition to the session's\n"
        "CLAUDE.md. Where the two differ, these govern that repo's work: the more\n"
        "specific rule wins.\n\n"
        "Own rule\n"
    )


def test_is_origin_unreadable_is_resolve_error(tmp_path: Path) -> None:
    broken = make_repo(tmp_path, "a", "broken")
    (broken / ".git" / "config").write_text("[remote\n")
    with pytest.raises(repo_steering.SteeringResolveError, match="cannot read the origin"):
        repo_steering.is_origin(broken, "o/x")


def test_fleet_check_git_that_cannot_run_is_resolve_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = make_repo(tmp_path, "o", "x")

    def cannot_run(*_args: object, **_kwargs: object) -> object:
        msg = "No such file or directory: 'git'"
        raise FileNotFoundError(msg)

    monkeypatch.setattr(repo_steering.subprocess, "run", cannot_run)
    with pytest.raises(repo_steering.SteeringResolveError, match="could not run git"):
        repo_steering.check_fleet_repo("o", "x", clone, tmp_path)
