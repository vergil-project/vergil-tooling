"""Tests for ``vrg-repo-steering``: it prints a repo's own steering at a revision."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from typing import TYPE_CHECKING, Any

import pytest

from vergil_tooling.bin import vrg_repo_steering
from vergil_tooling.lib import forge_access, repo_config, repo_steering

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


# --- the dispatch mode ----------------------------------------------------------

_OWN = (
    "# CLAUDE.md\n\nThis file provides guidance to Claude Code.\n\nOwn rule\n\n"
    f"{_BEGIN}\n- t\n{_END}\n"
)


def _make_repo(
    root: Path, org: str, name: str, *, claude_md: str | None = _OWN, origin: str | None = ""
) -> Path:
    """Create a git repo at ``root/org/name`` with ``origin/develop`` and ``vergil.toml``."""
    repo = root / org / name
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "develop")
    (repo / "vergil.toml").write_text("[repo]\n")
    if claude_md is not None:
        (repo / "CLAUDE.md").write_text(claude_md)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    if origin is not None:
        _git(repo, "remote", "add", "origin", f"https://github.com/{origin or f'{org}/{name}'}.git")
        _git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    return repo


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A projects root with a session repo ``o/sess`` and the org home ``o/.github``."""
    root = tmp_path / "projects"
    _make_repo(root, "o", "sess", claude_md=None)
    _make_repo(root, "o", ".github")
    return root


def _dispatch(tree: Path, ref: str, *extra: str) -> int:
    return vrg_repo_steering.main(
        ["--task-repo", ref, "--project-dir", str(tree / "o" / "sess"), *extra]
    )


def test_dispatch_prints_the_framed_steering(tree: Path, capsys: Cap) -> None:
    _make_repo(tree, "o", "x")
    code = _dispatch(tree, "o/x")
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == repo_steering.framed("o/x", "Own rule\n")
    assert captured.err == ""


def test_dispatch_reads_origin_develop_not_the_working_tree(tree: Path, capsys: Cap) -> None:
    clone = _make_repo(tree, "o", "x")
    (clone / "CLAUDE.md").write_text(f"Edited rule\n\n{_BEGIN}\n- t\n{_END}\n")
    code = _dispatch(tree, "o/x")
    assert code == 0
    assert capsys.readouterr().out == repo_steering.framed("o/x", "Own rule\n")


def test_empty_own_text_prints_nothing(tree: Path, capsys: Cap) -> None:
    template = repo_config.load_claude_md_template()
    _make_repo(tree, "o", "x", claude_md=f"{_BEGIN}\n{template}{_END}\n")
    code = _dispatch(tree, "o/x")
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == ""


def test_session_repo_prints_nothing(tree: Path, capsys: Cap) -> None:
    code = _dispatch(tree, "O/Sess")
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == ""
    assert captured.err == ""


_FORGE = "http://forge.home.arpa:3300/"


@pytest.fixture(autouse=True)
def _no_forge(monkeypatch: pytest.MonkeyPatch) -> None:
    """No forge is configured unless a test sets one, so the host's origin file is never read."""
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: None)


def test_session_repo_on_forge_prints_nothing(
    tree: Path, monkeypatch: pytest.MonkeyPatch, capsys: Cap
) -> None:
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: _FORGE)
    _git(tree / "o" / "sess", "remote", "set-url", "origin", f"{_FORGE}o/sess.git")
    code = _dispatch(tree, "o/sess")
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == ""
    assert captured.err == ""


def test_dispatch_from_a_worktree_launch(tree: Path, capsys: Cap) -> None:
    _make_repo(tree, "o", "x")
    session = tree / "o" / "sess"
    worktree = session / ".worktrees" / "w"
    _git(session, "worktree", "add", "-q", "-b", "feature/w", str(worktree))
    code = vrg_repo_steering.main(["--task-repo", "o/x", "--project-dir", str(worktree)])
    assert code == 0
    assert capsys.readouterr().out == repo_steering.framed("o/x", "Own rule\n")


def test_dispatch_no_claude_md_exits_3(tree: Path, capsys: Cap) -> None:
    _make_repo(tree, "o", "x", claude_md=None)
    code = _dispatch(tree, "o/x")
    captured = capsys.readouterr()
    assert code == 3
    assert captured.out == ""
    assert captured.err == "vrg-repo-steering: o/x: no CLAUDE.md at origin/develop\n"


def test_dispatch_broken_markers_exit_4_with_the_fix(tree: Path, capsys: Cap) -> None:
    _make_repo(tree, "o", "x", claude_md="# CLAUDE.md\n\nno markers\n")
    code = _dispatch(tree, "o/x")
    captured = capsys.readouterr()
    assert code == 4
    assert captured.out == ""
    assert captured.err.startswith("vrg-repo-steering: o/x: CLAUDE.md at origin/develop: ")
    assert "template sync" in captured.err
    assert "config audit's fix" in captured.err
    assert "fetch the repo's main clone" in captured.err
    assert captured.err.count("\n") == 1


@pytest.mark.parametrize("ref", ["../x", "o/..", "./b", "a/b/c", "a", "a/", "/b"])
def test_dispatch_refuses_a_traversal_ref(tree: Path, capsys: Cap, ref: str) -> None:
    code = _dispatch(tree, ref)
    captured = capsys.readouterr()
    assert code == 5
    assert captured.out == ""
    assert captured.err.startswith(f"vrg-repo-steering: {ref}: ")


def test_dispatch_missing_clone_exits_5(tree: Path, capsys: Cap) -> None:
    code = _dispatch(tree, "o/nothere")
    captured = capsys.readouterr()
    assert code == 5
    assert "o/nothere" in captured.err
    assert captured.err.count("\n") == 1


def test_dispatch_two_clones_exits_5_in_one_line(tree: Path, capsys: Cap) -> None:
    _make_repo(tree, "a", "x1", origin="o/x")
    _make_repo(tree, "b", "x2", origin="o/x")
    code = _dispatch(tree, "o/x")
    captured = capsys.readouterr()
    assert code == 5
    assert captured.out == ""
    assert captured.err.startswith("vrg-repo-steering: o/x: ")
    assert captured.err.count("\n") == 1
    assert "Traceback" not in captured.err


def test_dispatch_not_a_fleet_repo_exits_5(tree: Path, capsys: Cap) -> None:
    clone = _make_repo(tree, "o", "x")
    _git(clone, "rm", "-q", "vergil.toml")
    _git(clone, "commit", "-q", "-m", "drop")
    _git(clone, "update-ref", "refs/remotes/origin/develop", "HEAD")
    code = _dispatch(tree, "o/x")
    captured = capsys.readouterr()
    assert code == 5
    assert "not a fleet repo" in captured.err


def test_dispatch_project_dir_outside_a_checkout_exits_5(tmp_path: Path, capsys: Cap) -> None:
    code = vrg_repo_steering.main(["--task-repo", "o/x", "--project-dir", str(tmp_path)])
    captured = capsys.readouterr()
    assert code == 5
    assert captured.err.startswith("vrg-repo-steering: o/x: ")
    assert captured.err.count("\n") == 1


def test_deadline_exits_failure(
    tree: Path, tmp_path: Path, capsys: Cap, monkeypatch: pytest.MonkeyPatch
) -> None:
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    spawned: list[int] = []

    class Spy(subprocess.Popen[bytes]):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            spawned.append(self.pid)

    def slow_lookup(*_args: object) -> Path:
        subprocess.run(["git", "hash-object", str(fifo)], check=False)  # blocks opening the fifo
        raise AssertionError("the deadline did not interrupt the lookup")

    monkeypatch.setattr(subprocess, "Popen", Spy)
    monkeypatch.setattr(repo_steering.clones, "main_clone", slow_lookup)
    started = time.monotonic()
    code = _dispatch(tree, "o/x", "--deadline-seconds", "1")
    elapsed = time.monotonic() - started
    captured = capsys.readouterr()
    assert code == 5
    assert captured.err == "vrg-repo-steering: o/x: timed out after 1s\n"
    assert elapsed < 10
    blocked = spawned[-1]
    with pytest.raises(ProcessLookupError):
        os.kill(blocked, 0)


def test_alarm_is_cleared_after_a_run(tree: Path) -> None:
    _make_repo(tree, "o", "x")
    _dispatch(tree, "o/x")
    assert signal.alarm(0) == 0


@pytest.mark.parametrize(
    "argv",
    [
        ["--task-repo", "o/x", "--project-dir", ".", "--rev", "HEAD"],
        ["--task-repo", "o/x", "--project-dir", ".", "--repo-root", "."],
        ["--task-repo", "o/x"],
        ["--project-dir", "."],
        ["--rev", "HEAD", "--deadline-seconds", "3"],
        ["--task-repo", "o/x", "--project-dir", ".", "--deadline-seconds", "0"],
    ],
)
def test_mode_mix_is_a_usage_error(argv: list[str], capsys: Cap) -> None:
    with pytest.raises(SystemExit) as exc:
        vrg_repo_steering.main(argv)
    assert exc.value.code == 2
    assert capsys.readouterr().out == ""
