"""Tests for ``vrg-writer-ledger``, the writer-commits ledger of ``issue-implement``."""

from __future__ import annotations

import stat
import subprocess
from typing import TYPE_CHECKING

import pytest

from vergil_tooling.bin import vrg_writer_ledger
from vergil_tooling.lib import git
from vergil_tooling.lib.merge_review.state import ensure_task_dir

if TYPE_CHECKING:
    from pathlib import Path

Cap = pytest.CaptureFixture[str]

ISSUE = "acme/widget#42"
ISSUE_REPO_URL = "https://github.com/acme/widget.git"
ZERO_SHA = "0" * 40


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A main clone of the issue's repository, with one commit, as the cwd."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{var}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{var}_EMAIL", "test@example.com")
    path = (tmp_path / "repo").resolve()
    path.mkdir()
    _git(path, "init", "-q", "-b", "develop")
    _git(path, "remote", "add", "origin", ISSUE_REPO_URL)
    (path / ".gitignore").write_text("build/\n")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "base")
    monkeypatch.chdir(path)
    return path


def _commit(repo: Path, subject: str) -> str:
    """An empty commit with *subject*; return its full SHA."""
    _git(repo, "commit", "-q", "--allow-empty", "-m", subject)
    return _git(repo, "rev-parse", "HEAD")


def _head(repo: Path) -> str:
    return _git(repo, "rev-parse", "HEAD")


def _run(argv: list[str], capsys: Cap) -> tuple[int, str, str]:
    code = vrg_writer_ledger.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _add(sha: str, kind: str = "writer") -> list[str]:
    return ["add", "--issue", ISSUE, "--kind", kind, "--commit", sha]


def _check_argv(base: str, *, after_rebase: bool = False) -> list[str]:
    argv = ["check", "--issue", ISSUE, "--base", base]
    return [*argv, "--after-rebase"] if after_rebase else argv


def _ledger(repo: Path) -> Path:
    return repo / "build" / ".vergil-state" / "issue-implement" / "42" / "writer-commits"


def _state_dir(repo: Path) -> Path:
    return repo / "build" / ".vergil-state" / "issue-implement" / "42"


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


def _write_ledger(repo: Path, text: str | bytes) -> Path:
    """Create the task's directory and write *text* as its ledger."""
    ensure_task_dir(repo, "issue-implement", 42)
    path = _ledger(repo)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8")
    return path


# --- add: the line, the subject, the refusals -----------------------------------


def test_add_writes_the_exact_line_with_the_subject_from_git(repo: Path, capsys: Cap) -> None:
    sha = _commit(repo, "feat: first change")
    code, out, err = _run(_add(sha), capsys)
    assert (code, err) == (0, "")
    assert out == f"writer\t{sha}\tfeat: first change\n"
    assert _ledger(repo).read_text(encoding="utf-8") == out
    assert [_mode(path) for path in (_state_dir(repo), _ledger(repo))] == [0o700, 0o600]


@pytest.mark.parametrize("kind", ["writer", "security-fix", "rebase"])
def test_add_records_each_kind(repo: Path, capsys: Cap, kind: str) -> None:
    sha = _commit(repo, "fix: a security finding")
    code, out, _err = _run(_add(sha, kind), capsys)
    assert code == 0
    assert out == f"{kind}\t{sha}\tfix: a security finding\n"


def test_add_several_commits_keeps_their_order(repo: Path, capsys: Cap) -> None:
    first = _commit(repo, "feat: one")
    second = _commit(repo, "feat: two")
    argv = ["add", "--issue", ISSUE, "--kind", "writer", "--commit", first, "--commit", second]
    code, out, _err = _run(argv, capsys)
    assert code == 0
    assert out == f"writer\t{first}\tfeat: one\nwriter\t{second}\tfeat: two\n"


def test_add_re_run_skips_an_identical_line(repo: Path, capsys: Cap) -> None:
    sha = _commit(repo, "feat: once")
    _run(_add(sha), capsys)
    code, out, err = _run(_add(sha), capsys)
    assert code == 0
    assert out == ""
    assert err == (
        f"vrg-writer-ledger: already in the ledger, skipped: writer\t{sha}\tfeat: once\n"
    )
    assert _ledger(repo).read_text(encoding="utf-8") == f"writer\t{sha}\tfeat: once\n"


def test_add_skips_a_repeated_commit_within_one_call(repo: Path, capsys: Cap) -> None:
    sha = _commit(repo, "feat: twice")
    argv = ["add", "--issue", ISSUE, "--kind", "writer", "--commit", sha, "--commit", sha]
    code, out, err = _run(argv, capsys)
    assert code == 0
    assert out == f"writer\t{sha}\tfeat: twice\n"
    assert "skipped" in err


def test_add_refuses_all_or_nothing_on_an_unknown_sha(repo: Path, capsys: Cap) -> None:
    good = _commit(repo, "feat: good")
    argv = ["add", "--issue", ISSUE, "--kind", "writer", "--commit", good, "--commit", "deadbeef"]
    code, out, err = _run(argv, capsys)
    assert (code, out) == (1, "")
    assert "not a commit git can resolve: 'deadbeef'" in err
    assert not (repo / "build").exists()


def test_add_refuses_a_commit_that_is_not_an_ancestor_of_head(repo: Path, capsys: Cap) -> None:
    _git(repo, "checkout", "-q", "-b", "side")
    side = _commit(repo, "feat: side branch")
    _git(repo, "checkout", "-q", "develop")
    code, out, err = _run(_add(side), capsys)
    assert (code, out) == (1, "")
    assert "is not an ancestor of HEAD" in err
    assert not _ledger(repo).exists()


def test_add_refuses_when_git_cannot_say_whether_it_is_an_ancestor(
    repo: Path, capsys: Cap, monkeypatch: pytest.MonkeyPatch
) -> None:
    sha = _commit(repo, "feat: unchecked")

    def fail(_ancestor: str, _descendant: str, repo: object = None) -> bool:
        raise subprocess.CalledProcessError(128, ("git", "merge-base"))

    monkeypatch.setattr(git, "is_ancestor", fail)
    code, out, err = _run(_add(sha), capsys)
    assert (code, out) == (1, "")
    assert "cannot check whether" in err
    assert "exit 128" in err


def test_add_refuses_an_empty_subject(repo: Path, capsys: Cap) -> None:
    _git(repo, "commit", "-q", "--allow-empty", "--allow-empty-message", "-m", "")
    sha = _head(repo)
    code, out, err = _run(_add(sha), capsys)
    assert (code, out) == (1, "")
    assert "is empty or holds a tab, CR or newline" in err
    assert not _ledger(repo).exists()


def test_add_refuses_a_tab_in_the_subject(repo: Path, capsys: Cap) -> None:
    sha = _commit(repo, "feat:\ttabbed")
    code, out, err = _run(_add(sha), capsys)
    assert (code, out) == (1, "")
    assert "holds a tab, CR or newline" in err


def test_add_refuses_a_git_failure_naming_the_command(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: Cap
) -> None:
    sha = _commit(repo, "feat: git fails")

    def fail() -> Path:
        raise subprocess.CalledProcessError(128, ("git", "rev-parse", "--git-common-dir"))

    monkeypatch.setattr(git, "main_worktree_root", fail)
    code, out, err = _run(_add(sha), capsys)
    assert (code, out) == (1, "")
    assert err == "ERROR: git failed (exit 128): git rev-parse --git-common-dir\n"


def test_add_refuses_a_symlinked_state_directory(repo: Path, tmp_path: Path, capsys: Cap) -> None:
    sha = _commit(repo, "feat: linked")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    (repo / "build").mkdir()
    (repo / "build" / ".vergil-state").symlink_to(elsewhere)
    code, out, err = _run(_add(sha), capsys)
    assert (code, out) == (1, "")
    assert ".vergil-state is a symlink, not a directory" in err
    assert list(elsewhere.iterdir()) == []


def test_add_refuses_a_loose_state_directory(repo: Path, capsys: Cap) -> None:
    sha = _commit(repo, "feat: loose")
    state = repo / "build" / ".vergil-state"
    state.mkdir(parents=True)
    state.chmod(0o755)
    code, out, err = _run(_add(sha), capsys)
    assert (code, out) == (1, "")
    assert "has mode 755, not 700" in err
    assert not _ledger(repo).exists()


def test_add_refuses_a_symlinked_ledger(repo: Path, tmp_path: Path, capsys: Cap) -> None:
    sha = _commit(repo, "feat: symlinked ledger")
    target = tmp_path / "target.txt"
    target.write_text("untouched\n", encoding="utf-8")
    ensure_task_dir(repo, "issue-implement", 42)
    _ledger(repo).symlink_to(target)
    code, out, err = _run(_add(sha), capsys)
    assert (code, out) == (1, "")
    assert "is a symlink: the writer-commits ledger must be a regular file" in err
    assert target.read_text(encoding="utf-8") == "untouched\n"


def test_add_refuses_a_ledger_that_is_not_a_regular_file(repo: Path, capsys: Cap) -> None:
    sha = _commit(repo, "feat: directory ledger")
    ensure_task_dir(repo, "issue-implement", 42)
    _ledger(repo).mkdir(mode=0o700)
    code, out, err = _run(_add(sha), capsys)
    assert (code, out) == (1, "")
    assert "is not a regular file" in err


def test_add_refuses_an_unterminated_ledger(repo: Path, capsys: Cap) -> None:
    sha = _commit(repo, "feat: after a torn line")
    path = _write_ledger(repo, "writer\tabc\tpartial")
    code, out, err = _run(_add(sha), capsys)
    assert (code, out) == (1, "")
    assert "last line is not newline-ended" in err
    assert path.read_text(encoding="utf-8") == "writer\tabc\tpartial"


def test_add_refuses_a_ledger_that_is_not_utf8(repo: Path, capsys: Cap) -> None:
    sha = _commit(repo, "feat: bad bytes")
    _write_ledger(repo, b"\xff\n")
    code, out, err = _run(_add(sha), capsys)
    assert (code, out) == (1, "")
    assert "is not UTF-8 text" in err


def test_add_refuses_a_clone_of_another_repository(repo: Path, capsys: Cap) -> None:
    sha = _commit(repo, "feat: wrong clone")
    _git(repo, "remote", "set-url", "origin", "https://github.com/acme/other.git")
    code, out, err = _run(_add(sha), capsys)
    assert (code, out) == (1, "")
    assert "run vrg-writer-ledger in a clone of acme/widget" in err


def test_add_outside_a_git_clone_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Cap
) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    outside = (tmp_path / "outside").resolve()
    outside.mkdir()
    monkeypatch.chdir(outside)
    code, out, err = _run(_add("HEAD"), capsys)
    assert (code, out) == (1, "")
    assert "ERROR: cannot read the push URL of the 'origin' remote" in err


def test_add_from_a_linked_worktree_writes_to_the_main_clone(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Cap
) -> None:
    sha = _commit(repo, "feat: from a worktree")
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", "-b", "other", str(linked), "develop")
    monkeypatch.chdir(linked)
    code, out, _err = _run(_add(sha), capsys)
    assert code == 0
    assert out == f"writer\t{sha}\tfeat: from a worktree\n"
    assert _ledger(repo).is_file()
    assert not (linked / "build").exists()


def test_add_refuses_a_bad_issue_reference(repo: Path, capsys: Cap) -> None:
    sha = _commit(repo, "feat: bad ref")
    code, out, err = _run(
        ["add", "--issue", "acme/widget", "--kind", "writer", "--commit", sha], capsys
    )
    assert (code, out) == (1, "")
    assert "--issue must be owner/name#N" in err


def test_add_refuses_a_commit_argument_that_is_an_option(repo: Path, capsys: Cap) -> None:
    code, out, err = _run(["add", "--issue", ISSUE, "--kind", "writer", "--commit=-x"], capsys)
    assert (code, out) == (1, "")
    assert "not a commit: '-x'" in err


@pytest.mark.parametrize(
    "argv",
    [
        ["add", "--issue", ISSUE, "--kind", "writer"],
        ["add", "--issue", ISSUE, "--kind", "bogus", "--commit", "HEAD"],
        ["check", "--issue", ISSUE],
        ["bogus"],
    ],
)
def test_usage_errors_exit_2(repo: Path, capsys: Cap, argv: list[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        vrg_writer_ledger.main(argv)
    assert caught.value.code == 2
    assert capsys.readouterr().out == ""


# --- check: the gate ------------------------------------------------------------


def test_check_passes_when_every_commit_is_on_the_ledger(repo: Path, capsys: Cap) -> None:
    base = _head(repo)
    sha = _commit(repo, "feat: recorded")
    _run(_add(sha), capsys)
    code, out, err = _run(_check_argv(base), capsys)
    assert (code, err) == (0, "")
    assert out == f"OK: 1 commit(s) in {base}..HEAD, every one in the ledger\n"


def test_check_refuses_a_missing_ledger_when_no_state_exists(repo: Path, capsys: Cap) -> None:
    base = _head(repo)
    _commit(repo, "feat: never recorded")
    code, out, err = _run(_check_argv(base), capsys)
    assert (code, out) == (1, "")
    assert "the writer-commits ledger" in err
    assert str(_ledger(repo)) in err
    assert "is missing" in err
    assert "the run must not continue" in err


def test_check_refuses_a_missing_ledger_file_in_an_existing_directory(
    repo: Path, capsys: Cap
) -> None:
    base = _head(repo)
    _commit(repo, "feat: directory but no ledger")
    ensure_task_dir(repo, "issue-implement", 42)
    code, out, err = _run(_check_argv(base), capsys)
    assert (code, out) == (1, "")
    assert f"{_ledger(repo)} is missing" in err
    assert "the run must not continue" in err
    assert not _ledger(repo).exists()


def test_check_refuses_a_missing_ledger_even_for_an_empty_range(repo: Path, capsys: Cap) -> None:
    code, out, err = _run(_check_argv(_head(repo)), capsys)
    assert (code, out) == (1, "")
    assert "is missing" in err


def test_check_refuses_an_unaccounted_commit(repo: Path, capsys: Cap) -> None:
    base = _head(repo)
    recorded = _commit(repo, "feat: recorded")
    _run(_add(recorded), capsys)
    unrecorded = _commit(repo, "feat: driver wrote this")
    code, out, err = _run(_check_argv(base), capsys)
    assert (code, out) == (1, "")
    assert (
        f"{unrecorded} feat: driver wrote this: not in the ledger:"
        " the driver wrote it outside the writer"
    ) in err
    assert recorded not in err


def test_check_accepts_a_fixup_commit_with_its_own_line(repo: Path, capsys: Cap) -> None:
    base = _head(repo)
    feat = _commit(repo, "feat: x")
    fixup = _commit(repo, "fixup! feat: x")
    _run(_add(feat), capsys)
    _run(_add(fixup), capsys)
    code, _out, err = _run(_check_argv(base), capsys)
    assert (code, err) == (0, "")


def test_check_after_rebase_ignores_a_fixup_subject(repo: Path, capsys: Cap) -> None:
    base = _head(repo)
    feat = _commit(repo, "feat: y")
    fixup = _commit(repo, "fixup! feat: y")
    _run(_add(feat), capsys)
    _run(_add(fixup), capsys)
    code, out, err = _run(_check_argv(base, after_rebase=True), capsys)
    assert (code, err) == (0, "")
    assert out == (
        f"OK: 2 commit(s) in {base}..HEAD, every one in the ledger,"
        " and every ledger subject is in the range once (after the rebase)\n"
    )


def test_check_matches_by_subject_not_by_sha(repo: Path, capsys: Cap) -> None:
    base = _head(repo)
    _commit(repo, "feat: rewritten")
    _write_ledger(repo, f"writer\t{ZERO_SHA}\tfeat: rewritten\n")
    code, _out, err = _run(_check_argv(base), capsys)
    assert (code, err) == (0, "")


def test_check_with_an_empty_range_and_an_existing_ledger_passes(repo: Path, capsys: Cap) -> None:
    _run(_add(_head(repo)), capsys)
    code, out, err = _run(_check_argv(_head(repo)), capsys)
    assert (code, err) == (0, "")
    assert out.startswith("OK: 0 commit(s) in ")


def test_check_refuses_a_malformed_line_naming_its_number(repo: Path, capsys: Cap) -> None:
    base = _head(repo)
    _commit(repo, "feat: malformed")
    _write_ledger(repo, f"writer\t{ZERO_SHA}\tfine\nwriter\tonly-two-fields\n")
    code, out, err = _run(_check_argv(base), capsys)
    assert (code, out) == (1, "")
    assert "ledger line 2 is malformed: it has 2 tab-separated fields" in err


def test_check_refuses_an_unknown_kind_naming_its_line(repo: Path, capsys: Cap) -> None:
    base = _head(repo)
    _commit(repo, "feat: unknown kind")
    _write_ledger(repo, f"bogus\t{ZERO_SHA}\tfeat: unknown kind\n")
    code, out, err = _run(_check_argv(base), capsys)
    assert (code, out) == (1, "")
    assert "ledger line 1 has the unknown kind 'bogus'" in err


def test_check_after_rebase_refuses_a_missing_subject(repo: Path, capsys: Cap) -> None:
    sha = _commit(repo, "feat: gone after the rebase")
    _run(_add(sha), capsys)
    code, out, err = _run(_check_argv(_head(repo), after_rebase=True), capsys)
    assert (code, out) == (1, "")
    assert "ledger subject 'feat: gone after the rebase' is missing" in err


def test_check_after_rebase_refuses_a_duplicated_subject(repo: Path, capsys: Cap) -> None:
    base = _head(repo)
    first = _commit(repo, "feat: doubled")
    second = _commit(repo, "feat: doubled")
    _run(_add(first), capsys)
    _run(_add(second), capsys)
    plain_code, _out, plain_err = _run(_check_argv(base), capsys)
    assert (plain_code, plain_err) == (0, "")
    code, out, err = _run(_check_argv(base, after_rebase=True), capsys)
    assert (code, out) == (1, "")
    assert "ledger subject 'feat: doubled' appears 2 times" in err


def test_check_after_rebase_counts_a_ledger_subject_once(repo: Path, capsys: Cap) -> None:
    base = _head(repo)
    sha = _commit(repo, "feat: two lines one subject")
    _write_ledger(
        repo,
        f"writer\t{sha}\tfeat: two lines one subject\n"
        f"rebase\t{ZERO_SHA}\tfeat: two lines one subject\n",
    )
    code, _out, err = _run(_check_argv(base, after_rebase=True), capsys)
    assert (code, err) == (0, "")


def test_check_refuses_an_unknown_base(repo: Path, capsys: Cap) -> None:
    _write_ledger(repo, "")
    code, out, err = _run(_check_argv("no-such-ref"), capsys)
    assert (code, out) == (1, "")
    assert "not a commit git can resolve: 'no-such-ref'" in err


def test_check_refuses_a_symlinked_ledger(repo: Path, tmp_path: Path, capsys: Cap) -> None:
    base = _head(repo)
    _commit(repo, "feat: behind a link")
    target = tmp_path / "target.txt"
    target.write_text("", encoding="utf-8")
    ensure_task_dir(repo, "issue-implement", 42)
    _ledger(repo).symlink_to(target)
    code, out, err = _run(_check_argv(base), capsys)
    assert (code, out) == (1, "")
    assert "is a symlink" in err


def test_check_refuses_a_loose_state_directory(repo: Path, capsys: Cap) -> None:
    base = _head(repo)
    state = repo / "build" / ".vergil-state"
    state.mkdir(parents=True)
    state.chmod(0o755)
    code, out, err = _run(_check_argv(base), capsys)
    assert (code, out) == (1, "")
    assert "has mode 755, not 700" in err


def test_check_reads_the_main_clones_ledger_from_a_linked_worktree(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Cap
) -> None:
    base = _head(repo)
    sha = _commit(repo, "feat: seen from a worktree")
    _run(_add(sha), capsys)
    linked = tmp_path / "linked-check"
    _git(repo, "worktree", "add", "-q", "-b", "checker", str(linked), "develop")
    monkeypatch.chdir(linked)
    code, out, err = _run(_check_argv(base), capsys)
    assert (code, err) == (0, "")
    assert out.startswith("OK: 1 commit(s)")


def test_check_outside_a_git_clone_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Cap
) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    outside = (tmp_path / "not-a-repo").resolve()
    outside.mkdir()
    monkeypatch.chdir(outside)
    code, out, err = _run(_check_argv("HEAD"), capsys)
    assert (code, out) == (1, "")
    assert "ERROR: cannot read the push URL of the 'origin' remote" in err
