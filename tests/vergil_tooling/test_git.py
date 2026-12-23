"""Tests for vergil_tooling.lib.git."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

from tests.vergil_tooling.forge_machine import GUEST_HEADER, ORIGIN, Machine
from vergil_tooling.lib import git, github, retry
from vergil_tooling.lib.forgejo.client import ForgeCredentialError

if TYPE_CHECKING:
    from collections.abc import Iterator


def _completed(returncode: int = 0, stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout)


def test_run_delegates_to_progress_run() -> None:
    with patch("vergil_tooling.lib.git.progress") as m_progress:
        git.run("status")
    _args, kwargs = m_progress.run.call_args
    assert _args[0] == ("git", "status")
    # Local commands carry no auth header but still disable the prompt (#1830).
    env = kwargs["env"]
    assert "GIT_CONFIG_KEY_0" not in env
    assert env["GIT_TERMINAL_PROMPT"] == "0"


def test_run_commit_no_env_var_gate() -> None:
    """Commit calls no longer set VRG_COMMIT_CONTEXT — the git hook
    has been replaced by a Claude Code PreToolUse hook (#1135).
    """
    with patch("vergil_tooling.lib.git.progress") as m_progress:
        git.run("commit", "-m", "msg")
    _args, kwargs = m_progress.run.call_args
    assert "GIT_CONFIG_KEY_0" not in kwargs["env"]


def test_run_raises_on_failure() -> None:
    err = subprocess.CalledProcessError(1, ("git", "status"), output="so", stderr="se")
    with (
        patch("vergil_tooling.lib.git.progress") as m_progress,
        pytest.raises(subprocess.CalledProcessError) as excinfo,
    ):
        m_progress.run.side_effect = err
        git.run("status")
    assert excinfo.value.output == "so"
    assert excinfo.value.stderr == "se"


def test_read_output_prints_stderr_on_error(capsys: pytest.CaptureFixture[str]) -> None:
    err = subprocess.CalledProcessError(1, "git log", stderr="fatal: not a repo\n")
    err.stdout = ""
    with (
        patch("vergil_tooling.lib.git.subprocess.run", side_effect=err),
        pytest.raises(subprocess.CalledProcessError),
    ):
        git.read_output("log")
    captured = capsys.readouterr()
    assert "not a repo" in captured.err


def test_read_output_error_no_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    err = subprocess.CalledProcessError(1, "git log")
    err.stderr = ""
    err.stdout = ""
    with (
        patch("vergil_tooling.lib.git.subprocess.run", side_effect=err),
        pytest.raises(subprocess.CalledProcessError),
    ):
        git.read_output("log")
    captured = capsys.readouterr()
    assert captured.err == ""


def test_read_output_returns_stripped_stdout() -> None:
    with patch("vergil_tooling.lib.git.subprocess.run") as mock_run:
        mock_run.return_value = _completed(stdout="  hello world  \n")
        assert git.read_output("log") == "hello world"
    _args, kwargs = mock_run.call_args
    assert _args[0] == ("git", "log")
    assert kwargs["check"] is True
    assert kwargs["text"] is True
    assert kwargs["capture_output"] is True
    assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
    assert "GIT_CONFIG_KEY_0" not in kwargs["env"]


def test_read_output_stdin_feeds_stdin_and_returns_stripped_stdout() -> None:
    with patch("vergil_tooling.lib.git.subprocess.run") as mock_run:
        mock_run.return_value = _completed(stdout="  blobsha  \n")
        result = git.read_output_stdin("payload", "hash-object", "-w", "--stdin")
    assert result == "blobsha"
    _args, kwargs = mock_run.call_args
    assert _args[0] == ("git", "hash-object", "-w", "--stdin")
    assert kwargs["input"] == "payload"
    assert kwargs["check"] is True
    assert kwargs["capture_output"] is True
    assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"


def test_read_output_stdin_prints_stderr_on_error(capsys: pytest.CaptureFixture[str]) -> None:
    err = subprocess.CalledProcessError(1, "git mktree", stderr="fatal: bad tree\n")
    err.stdout = ""
    with (
        patch("vergil_tooling.lib.git.subprocess.run", side_effect=err),
        pytest.raises(subprocess.CalledProcessError),
    ):
        git.read_output_stdin("spec", "mktree")
    assert "bad tree" in capsys.readouterr().err


def test_read_output_stdin_error_no_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    err = subprocess.CalledProcessError(1, "git mktree")
    err.stderr = ""
    err.stdout = ""
    with (
        patch("vergil_tooling.lib.git.subprocess.run", side_effect=err),
        pytest.raises(subprocess.CalledProcessError),
    ):
        git.read_output_stdin("spec", "mktree")
    assert capsys.readouterr().err == ""


def test_repo_root_returns_path() -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value="/var/repo"):  # noqa: S108
        result = git.repo_root()
    assert result == Path("/var/repo")


def test_worktree_git_dir_returns_absolute_path() -> None:
    with patch(
        "vergil_tooling.lib.git.read_output",
        return_value="/repo/.git/worktrees/issue-9-x",
    ) as read_output:
        result = git.worktree_git_dir("/repo/.worktrees/issue-9-x")
    assert result == Path("/repo/.git/worktrees/issue-9-x")
    read_output.assert_called_once_with(
        "-C", "/repo/.worktrees/issue-9-x", "rev-parse", "--absolute-git-dir"
    )


def test_current_branch_returns_name() -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value="feature/test"):
        result = git.current_branch()
    assert result == "feature/test"


def test_is_main_worktree_true() -> None:
    with patch(
        "vergil_tooling.lib.git.read_output",
        side_effect=["/repo/.git", "/repo/.git"],
    ):
        assert git.is_main_worktree() is True


def test_is_main_worktree_false() -> None:
    with patch(
        "vergil_tooling.lib.git.read_output",
        side_effect=["/repo/.git/worktrees/feature-x", "/repo/.git"],
    ):
        assert git.is_main_worktree() is False


def test_main_worktree_root_from_main() -> None:
    with patch(
        "vergil_tooling.lib.git.read_output",
        return_value="/repo/.git",
    ):
        assert git.main_worktree_root() == Path("/repo")


def test_main_worktree_root_from_secondary() -> None:
    with patch(
        "vergil_tooling.lib.git.read_output",
        return_value="/repo/.git",
    ):
        assert git.main_worktree_root() == Path("/repo")


def test_main_clone_root_asks_git_for_an_absolute_common_dir() -> None:
    with patch(
        "vergil_tooling.lib.git.read_output",
        return_value="/repo/.git",
    ) as read:
        assert git.main_clone_root() == Path("/repo")
    read.assert_called_once_with("rev-parse", "--path-format=absolute", "--git-common-dir")


def test_has_staged_changes_true() -> None:
    with patch("vergil_tooling.lib.git.subprocess.run") as mock_run:
        mock_run.return_value = _completed(returncode=1)
        assert git.has_staged_changes() is True
    # Even this local op disables the prompt so it can never hang (#1830).
    _, kwargs = mock_run.call_args
    assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"


def test_has_staged_changes_false() -> None:
    with patch("vergil_tooling.lib.git.subprocess.run") as mock_run:
        mock_run.return_value = _completed(returncode=0)
        assert git.has_staged_changes() is False


def test_has_staged_changes_raises_on_error() -> None:
    """An unreadable tree (exit 128) is an error, never a silent 'staged changes'."""
    with patch("vergil_tooling.lib.git.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=[], returncode=128, stdout="", stderr="fatal: unable to read tree abc123"
        )
        with pytest.raises(subprocess.CalledProcessError) as exc_info:
            git.has_staged_changes()
    assert exc_info.value.returncode == 128
    assert exc_info.value.cmd == ("git", "diff", "--cached", "--quiet")
    assert "unable to read tree" in exc_info.value.stderr


def test_ref_exists_true() -> None:
    with patch("vergil_tooling.lib.git.subprocess.run") as mock_run:
        mock_run.return_value = _completed(returncode=0)
        assert git.ref_exists("main") is True
    # Even this local op disables the prompt so it can never hang (#1830).
    _, kwargs = mock_run.call_args
    assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
    # `git rev-parse --verify` prints the resolved SHA to stdout on success;
    # both streams must be discarded so it never leaks to the terminal (#2658).
    assert kwargs["stdout"] == subprocess.DEVNULL
    assert kwargs["stderr"] == subprocess.DEVNULL


def test_ref_exists_false() -> None:
    with patch("vergil_tooling.lib.git.subprocess.run") as mock_run:
        mock_run.return_value = _completed(returncode=1)
        assert git.ref_exists("nonexistent") is False


def test_is_ancestor_true() -> None:
    with patch("vergil_tooling.lib.git.subprocess.run") as mock_run:
        mock_run.return_value = _completed(returncode=0)
        assert git.is_ancestor("a", "b") is True
    args, kwargs = mock_run.call_args
    assert args[0] == ("git", "merge-base", "--is-ancestor", "a", "b")
    assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"


def test_is_ancestor_false() -> None:
    with patch("vergil_tooling.lib.git.subprocess.run") as mock_run:
        mock_run.return_value = _completed(returncode=1)
        assert git.is_ancestor("a", "b") is False


def test_is_ancestor_raises_on_error() -> None:
    """An unknown commit (exit 128) is an error, never a silent 'not ancestor'."""
    with patch("vergil_tooling.lib.git.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=[], returncode=128, stdout="", stderr="fatal: Not a valid commit name zzz"
        )
        with pytest.raises(subprocess.CalledProcessError) as exc_info:
            git.is_ancestor("a", "zzz")
    assert exc_info.value.returncode == 128
    assert "Not a valid commit" in exc_info.value.stderr


def test_is_ignored_true() -> None:
    with patch("vergil_tooling.lib.git.subprocess.run") as mock_run:
        mock_run.return_value = _completed(returncode=0)
        assert git.is_ignored(Path("docs/site/docs/changelog.md")) is True
    args, kwargs = mock_run.call_args
    assert args[0] == ("git", "check-ignore", "-q", "docs/site/docs/changelog.md")
    assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"


def test_is_ignored_false() -> None:
    with patch("vergil_tooling.lib.git.subprocess.run") as mock_run:
        mock_run.return_value = _completed(returncode=1)
        assert git.is_ignored("tracked.md") is False


def test_is_ignored_raises_on_error() -> None:
    """A check-ignore failure (exit 128) is an error, never a silent 'not ignored'."""
    with patch("vergil_tooling.lib.git.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=[], returncode=128, stdout="", stderr="fatal: outside repository"
        )
        with pytest.raises(subprocess.CalledProcessError) as exc_info:
            git.is_ignored("/elsewhere/x")
    assert exc_info.value.returncode == 128
    assert "outside repository" in exc_info.value.stderr


def test_ignored_paths_returns_ignored_subset() -> None:
    with patch("vergil_tooling.lib.git.subprocess.run") as mock_run:
        mock_run.return_value = _completed(returncode=0, stdout="b.md\0")
        assert git.ignored_paths(["a.md", "b.md"], repo=Path("/repo")) == {"b.md"}
    args, kwargs = mock_run.call_args
    assert args[0] == ("git", "-C", "/repo", "check-ignore", "--stdin", "-z")
    assert kwargs["input"] == "a.md\0b.md\0"
    assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"


def test_ignored_paths_none_ignored() -> None:
    with patch("vergil_tooling.lib.git.subprocess.run") as mock_run:
        mock_run.return_value = _completed(returncode=1)
        assert git.ignored_paths(["a.md"]) == set()
    assert mock_run.call_args[0][0] == ("git", "check-ignore", "--stdin", "-z")


def test_ignored_paths_empty_skips_git() -> None:
    with patch("vergil_tooling.lib.git.subprocess.run") as mock_run:
        assert git.ignored_paths([]) == set()
    mock_run.assert_not_called()


def test_ignored_paths_raises_on_error() -> None:
    """A check-ignore failure (exit 128) is an error, never a silent 'none ignored'."""
    with patch("vergil_tooling.lib.git.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=[], returncode=128, stdout="", stderr="fatal: not a git repository"
        )
        with pytest.raises(subprocess.CalledProcessError) as exc_info:
            git.ignored_paths(["x.md"], repo=Path("/elsewhere"))
    assert exc_info.value.returncode == 128
    assert "not a git repository" in exc_info.value.stderr


def test_commit_sha_resolves_ref() -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value="abc123") as mock:
        assert git.commit_sha("develop") == "abc123"
    mock.assert_called_once_with("rev-parse", "develop")


def test_merged_branches_returns_list() -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value="feature/a\nfeature/b"):
        result = git.merged_branches("develop")
    assert result == ["feature/a", "feature/b"]


def test_merged_branches_empty() -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value=""):
        result = git.merged_branches("develop")
    assert result == []


def test_remote_branches_parses_heads() -> None:
    output = (
        "sha1\trefs/heads/develop\n"
        "sha2\trefs/heads/feature/12-x\n"
        "sha3\trefs/tags/v1.0"  # not a head — must be ignored
    )
    with patch("vergil_tooling.lib.git.read_output", return_value=output) as mock:
        result = git.remote_branches()
    assert result == {"develop", "feature/12-x"}
    mock.assert_called_once_with("ls-remote", "--heads", "origin")


def test_remote_branches_empty() -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value=""):
        assert git.remote_branches() == set()


def test_local_branches_returns_set() -> None:
    with patch(
        "vergil_tooling.lib.git.read_output",
        return_value="develop\nfeature/12-x\nfeature/13-y",
    ) as mock:
        result = git.local_branches()
    assert result == {"develop", "feature/12-x", "feature/13-y"}
    mock.assert_called_once_with("branch", "--format=%(refname:short)")


def test_local_branches_empty() -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value=""):
        assert git.local_branches() == set()


def test_working_tree_status_returns_porcelain_output() -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value="?? orphan.md") as mock:
        result = git.working_tree_status()
    assert result == "?? orphan.md"
    mock.assert_called_once_with("status", "--porcelain")


def test_working_tree_status_returns_empty_when_clean() -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value=""):
        assert git.working_tree_status() == ""


# -- remote credential injection -----------------------------------------------


class TestRunRemoteCredentialInjection:
    """git.run() injects credentials for remote-capable subcommands."""

    # "remote" is included (#1830): `git remote prune` ls-remotes the origin,
    # so it must be token-injected just like fetch/pull.
    @pytest.mark.parametrize("subcmd", ["push", "pull", "fetch", "ls-remote", "remote"])
    def test_injects_token_for_remote_commands(self, subcmd: str) -> None:
        with (
            patch(
                "vergil_tooling.lib.git.github.get_installation_token",
                return_value="ghs_test_token",
            ),
            patch("vergil_tooling.lib.git.progress") as mock_progress,
        ):
            git.run(subcmd, "origin", "main")
        _, kwargs = mock_progress.run.call_args
        env = kwargs.get("env")
        assert env is not None
        assert env["GIT_CONFIG_COUNT"] == "1"
        assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraHeader"
        assert "Authorization: Basic" in env["GIT_CONFIG_VALUE_0"]
        assert env["GIT_TERMINAL_PROMPT"] == "0"

    @pytest.mark.parametrize("subcmd", ["status", "log", "diff", "add", "branch", "commit"])
    def test_no_injection_for_local_commands(self, subcmd: str) -> None:
        with (
            patch(
                "vergil_tooling.lib.git.github.get_installation_token",
                return_value="ghs_test_token",
            ),
            patch("vergil_tooling.lib.git.progress") as mock_progress,
        ):
            git.run(subcmd)
        _, kwargs = mock_progress.run.call_args
        env = kwargs["env"]
        # No auth header for local commands, but the prompt is still disabled.
        assert "GIT_CONFIG_KEY_0" not in env
        assert env["GIT_TERMINAL_PROMPT"] == "0"

    def test_no_injection_when_no_token(self) -> None:
        with (
            patch(
                "vergil_tooling.lib.git.github.get_installation_token",
                return_value=None,
            ),
            patch("vergil_tooling.lib.git.progress") as mock_progress,
        ):
            git.run("push", "origin", "main")
        _, kwargs = mock_progress.run.call_args
        env = kwargs["env"]
        # Without a token the remote op carries no auth header — but the prompt
        # stays disabled so it fails fast instead of hanging (#1830).
        assert "GIT_CONFIG_KEY_0" not in env
        assert env["GIT_TERMINAL_PROMPT"] == "0"

    def test_token_encodes_as_basic_auth(self) -> None:
        import base64

        with (
            patch(
                "vergil_tooling.lib.git.github.get_installation_token",
                return_value="ghs_test_token",
            ),
            patch("vergil_tooling.lib.git.progress") as mock_progress,
        ):
            git.run("push", "origin", "main")
        _, kwargs = mock_progress.run.call_args
        header_value = kwargs["env"]["GIT_CONFIG_VALUE_0"]
        expected = base64.b64encode(b"x-access-token:ghs_test_token").decode()
        assert expected in header_value


class TestReadOutputRemoteCredentialInjection:
    """git.read_output() injects credentials for remote-capable subcommands."""

    @pytest.mark.parametrize("subcmd", ["ls-remote", "fetch"])
    def test_injects_token_for_remote_commands(self, subcmd: str) -> None:
        with (
            patch(
                "vergil_tooling.lib.git.github.get_installation_token",
                return_value="ghs_test_token",
            ),
            patch("vergil_tooling.lib.git.subprocess.run") as mock_run,
        ):
            mock_run.return_value = _completed(stdout="output\n")
            git.read_output(subcmd, "origin")
        _, kwargs = mock_run.call_args
        env = kwargs.get("env")
        assert env is not None
        assert "Authorization: Basic" in env["GIT_CONFIG_VALUE_0"]

    @pytest.mark.parametrize("subcmd", ["log", "rev-parse", "status"])
    def test_no_injection_for_local_commands(self, subcmd: str) -> None:
        with (
            patch(
                "vergil_tooling.lib.git.github.get_installation_token",
                return_value="ghs_test_token",
            ),
            patch("vergil_tooling.lib.git.subprocess.run") as mock_run,
        ):
            mock_run.return_value = _completed(stdout="output\n")
            git.read_output(subcmd)
        _, kwargs = mock_run.call_args
        env = kwargs["env"]
        assert "GIT_CONFIG_KEY_0" not in env
        assert env["GIT_TERMINAL_PROMPT"] == "0"


def test_commits_ahead_parses_rev_list_count() -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value="3") as ro:
        assert git.commits_ahead("develop", "feature/x") == 3
    ro.assert_called_once_with("rev-list", "--count", "develop..feature/x")


def test_committer_timestamp_returns_epoch_int() -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value="1700000000"):
        assert git.committer_timestamp("/repo/.worktrees/issue-1-x") == 1700000000


def test_committer_timestamp_invokes_log_with_dash_c() -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value="1700000000") as mock_ro:
        git.committer_timestamp("/wt")
    mock_ro.assert_called_once_with("-C", "/wt", "log", "-1", "--format=%ct", "HEAD")


class TestNetworkRetry:
    """Retry of transient GitHub failures on raw git network ops (#2835)."""

    _PUBLICKEY = "git@github.com: Permission denied (publickey)."
    _TRANSPORT = "fatal: Could not read from remote repository."

    def test_run_retries_transient_push_then_succeeds(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        err = subprocess.CalledProcessError(255, ("git", "push"), stderr=self._PUBLICKEY)
        with (
            patch("vergil_tooling.lib.git.github.get_installation_token", return_value=None),
            patch("vergil_tooling.lib.git.progress") as m_progress,
            patch("vergil_tooling.lib.git.time.sleep") as m_sleep,
        ):
            m_progress.run.side_effect = [err, err, 0]
            git.run("push", "--force-with-lease", "-u", "origin", "feature/x")
        assert m_progress.run.call_count == 3
        assert m_sleep.call_count == 2
        # "loudly": every retry is announced so a real auth failure surfaces.
        assert "retrying" in capsys.readouterr().err

    def test_run_does_not_retry_non_network_subcommand(self) -> None:
        # A retryable-looking stderr must NOT trigger retry for a local op.
        err = subprocess.CalledProcessError(1, ("git", "status"), stderr=self._PUBLICKEY)
        with (
            patch("vergil_tooling.lib.git.progress") as m_progress,
            patch("vergil_tooling.lib.git.time.sleep") as m_sleep,
            pytest.raises(subprocess.CalledProcessError),
        ):
            m_progress.run.side_effect = err
            git.run("status")
        assert m_progress.run.call_count == 1
        m_sleep.assert_not_called()

    def test_run_raises_after_max_retries_on_persistent_transient(self) -> None:
        err = subprocess.CalledProcessError(128, ("git", "fetch"), stderr=self._TRANSPORT)
        with (
            patch("vergil_tooling.lib.git.github.get_installation_token", return_value=None),
            patch("vergil_tooling.lib.git.progress") as m_progress,
            patch("vergil_tooling.lib.git.time.sleep") as m_sleep,
            pytest.raises(subprocess.CalledProcessError),
        ):
            m_progress.run.side_effect = err
            git.run("fetch", "origin", "develop")
        assert m_progress.run.call_count == retry.MAX_RETRIES + 1
        assert m_sleep.call_count == retry.MAX_RETRIES

    def test_run_raises_immediately_on_non_transient_network_error(self) -> None:
        err = subprocess.CalledProcessError(
            1, ("git", "push"), stderr="! [rejected] main -> main (non-fast-forward)"
        )
        with (
            patch("vergil_tooling.lib.git.github.get_installation_token", return_value=None),
            patch("vergil_tooling.lib.git.progress") as m_progress,
            patch("vergil_tooling.lib.git.time.sleep") as m_sleep,
            pytest.raises(subprocess.CalledProcessError),
        ):
            m_progress.run.side_effect = err
            git.run("push", "origin", "main")
        assert m_progress.run.call_count == 1
        m_sleep.assert_not_called()

    def test_read_output_retries_ls_remote_transient_then_succeeds(self) -> None:
        err = subprocess.CalledProcessError(128, ("git", "ls-remote"), stderr=self._TRANSPORT)
        err.stdout = ""
        ok = _completed(stdout="deadbeef\trefs/heads/main\n")
        with (
            patch("vergil_tooling.lib.git.github.get_installation_token", return_value=None),
            patch("vergil_tooling.lib.git.subprocess.run", side_effect=[err, ok]) as m_run,
            patch("vergil_tooling.lib.git.time.sleep") as m_sleep,
        ):
            out = git.read_output("ls-remote", "--heads", "origin")
        assert m_run.call_count == 2
        assert m_sleep.call_count == 1
        assert "refs/heads/main" in out

    def test_read_output_ls_remote_raises_after_max_and_prints_stderr(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        err = subprocess.CalledProcessError(128, ("git", "ls-remote"), stderr=self._TRANSPORT)
        err.stdout = ""
        with (
            patch("vergil_tooling.lib.git.github.get_installation_token", return_value=None),
            patch("vergil_tooling.lib.git.subprocess.run", side_effect=err) as m_run,
            patch("vergil_tooling.lib.git.time.sleep"),
            pytest.raises(subprocess.CalledProcessError),
        ):
            git.read_output("ls-remote", "--heads", "origin")
        assert m_run.call_count == retry.MAX_RETRIES + 1
        assert "Could not read from remote" in capsys.readouterr().err


class TestFetchRefLockRace:
    """Bounded retry of a fetch's ref-lock race, its own budget (#5431)."""

    _NEW = "008583f35026556afdb9f1468b7eda56d187e6f9"
    _OLD = "3111ea2754d0e73fba8aaee3ddd771f07a9f7b89"
    _LOCK = (
        f"error: cannot lock ref 'refs/remotes/origin/gh-pages': is at {_NEW} but expected {_OLD}\n"
        " ! 3111ea27..008583f3  gh-pages   -> origin/gh-pages  (unable to update local ref)\n"
    )
    _TRANSPORT = "fatal: Could not read from remote repository.\n"

    # -- the predicate --------------------------------------------------------

    def test_predicate_matches_the_real_message(self) -> None:
        assert git.is_fetch_ref_lock_race("fetch", 1, self._LOCK)

    def test_predicate_rejects_exit_status_other_than_one(self) -> None:
        assert not git.is_fetch_ref_lock_race("fetch", 2, self._LOCK)

    def test_predicate_rejects_other_subcommand(self) -> None:
        assert not git.is_fetch_ref_lock_race("push", 1, self._LOCK)

    def test_predicate_rejects_lock_race_plus_another_error_line(self) -> None:
        stderr = self._LOCK + "error: unable to write new index file\n"
        assert not git.is_fetch_ref_lock_race("fetch", 1, stderr)

    def test_predicate_rejects_lock_race_plus_a_fatal_line(self) -> None:
        stderr = self._LOCK + "fatal: the remote end hung up unexpectedly\n"
        assert not git.is_fetch_ref_lock_race("fetch", 1, stderr)

    def test_predicate_rejects_stderr_without_an_error_line(self) -> None:
        status = (
            " ! 3111ea27..008583f3  gh-pages   -> origin/gh-pages  (unable to update local ref)\n"
        )
        assert not git.is_fetch_ref_lock_race("fetch", 1, status)

    def test_predicate_rejects_none_stderr(self) -> None:
        assert not git.is_fetch_ref_lock_race("fetch", 1, None)

    def test_predicate_rejects_embedded_occurrence(self) -> None:
        lock = f"cannot lock ref 'refs/x': is at {self._NEW} but expected {self._OLD}"
        assert not git.is_fetch_ref_lock_race("fetch", 1, f"hint: error: {lock}\n")
        assert not git.is_fetch_ref_lock_race("fetch", 1, f"warning: x error: {lock}\n")

    # -- the run path ---------------------------------------------------------

    def test_lock_race_that_clears_on_retry_succeeds(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        err = subprocess.CalledProcessError(1, ("git", "fetch"), stderr=self._LOCK)
        with (
            patch("vergil_tooling.lib.git.github.get_installation_token", return_value=None),
            patch("vergil_tooling.lib.git.progress") as m_progress,
            patch("vergil_tooling.lib.git.time.sleep") as m_sleep,
        ):
            m_progress.run.side_effect = [err, 0]
            git.run("fetch", "--tags", "--force", "origin")
        assert m_progress.run.call_count == 2
        assert m_sleep.call_count == 1
        err_text = capsys.readouterr().err
        assert "ref-lock race" in err_text
        assert "attempt 1/" in err_text

    def test_lock_race_that_persists_raises_the_original_error(self) -> None:
        err = subprocess.CalledProcessError(1, ("git", "fetch"), stderr=self._LOCK)
        with (
            patch("vergil_tooling.lib.git.github.get_installation_token", return_value=None),
            patch("vergil_tooling.lib.git.progress") as m_progress,
            patch("vergil_tooling.lib.git.time.sleep") as m_sleep,
            pytest.raises(subprocess.CalledProcessError) as caught,
        ):
            m_progress.run.side_effect = err
            git.run("fetch", "--tags", "--force", "origin")
        assert caught.value is err
        assert m_progress.run.call_count == git.LOCK_RACE_RETRIES + 1
        assert m_sleep.call_count == git.LOCK_RACE_RETRIES

    def test_non_matching_fetch_failure_fails_after_one_attempt(self) -> None:
        err = subprocess.CalledProcessError(
            1, ("git", "fetch"), stderr="fatal: couldn't find remote ref nope\n"
        )
        with (
            patch("vergil_tooling.lib.git.github.get_installation_token", return_value=None),
            patch("vergil_tooling.lib.git.progress") as m_progress,
            patch("vergil_tooling.lib.git.time.sleep") as m_sleep,
            pytest.raises(subprocess.CalledProcessError),
        ):
            m_progress.run.side_effect = err
            git.run("fetch", "origin", "nope")
        assert m_progress.run.call_count == 1
        m_sleep.assert_not_called()

    def test_lock_race_budget_is_independent_of_network_budget(self) -> None:
        lock = subprocess.CalledProcessError(1, ("git", "fetch"), stderr=self._LOCK)
        transient = subprocess.CalledProcessError(128, ("git", "fetch"), stderr=self._TRANSPORT)
        with (
            patch("vergil_tooling.lib.git.github.get_installation_token", return_value=None),
            patch("vergil_tooling.lib.git.progress") as m_progress,
            patch("vergil_tooling.lib.git.time.sleep") as m_sleep,
        ):
            m_progress.run.side_effect = [lock, transient, 0]
            git.run("fetch", "origin", "develop")
        assert m_progress.run.call_count == 3
        assert m_sleep.call_count == 2

    def test_lock_race_env_pins_locale_for_fetch_only(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("LC_ALL", raising=False)
        with patch("vergil_tooling.lib.git.github.get_installation_token", return_value=None):
            assert git._git_env(("fetch", "origin"))["LC_ALL"] == "C"
            assert "LC_ALL" not in git._git_env(("status",))

    def test_lock_race_env_pins_locale_for_fetch_with_token(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("LC_ALL", raising=False)
        with patch("vergil_tooling.lib.git.github.get_installation_token", return_value="tok"):
            env = git._git_env(("fetch", "origin"))
        assert env["LC_ALL"] == "C"
        assert "GIT_CONFIG_VALUE_0" in env


def test_branch_upstreams_maps_remote_tracking_branches() -> None:
    output = (
        "develop\torigin\trefs/heads/develop\n"
        "feature/12-x\torigin\trefs/heads/feature/12-x\n"
        "feature/13-y\t\t\n"  # no upstream configured — omitted
        "feature/14-z\t.\trefs/heads/develop"  # local upstream — not a remote
    )
    with patch("vergil_tooling.lib.git.read_output", return_value=output) as mock:
        result = git.branch_upstreams()
    assert result == {
        "develop": ("origin", "develop"),
        "feature/12-x": ("origin", "feature/12-x"),
    }
    mock.assert_called_once_with(
        "for-each-ref",
        "--format=%(refname:short)%09%(upstream:remotename)%09%(upstream:remoteref)",
        "refs/heads",
    )


def test_branch_upstreams_empty() -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value=""):
        assert git.branch_upstreams() == {}


# -- another repository via -C (#3481) ----------------------------------------


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("-C", "/r", "ls-remote", "--heads"), ("/r", "ls-remote")),
        (("ls-remote", "--heads"), (None, "ls-remote")),
        (("-C", "/r"), ("/r", "")),
        ((), (None, "")),
    ],
)
def test_split_repo(args: tuple[str, ...], expected: tuple[str | None, str]) -> None:
    assert git._split_repo(args) == expected


@pytest.mark.parametrize(
    "args",
    [
        ("remote",),
        ("remote", "-v"),
        ("remote", "get-url", "origin"),
        ("-C", "/r", "remote"),
        ("-C", "/r", "remote", "get-url", "origin"),
    ],
)
def test_local_remote_actions_mint_no_token(args: tuple[str, ...]) -> None:
    # Listing remotes is purely local: asking for a token there aborted a
    # multi-repo sweep on a repo with no GitHub origin (#3624).
    with (
        patch("vergil_tooling.lib.git.github.get_installation_token") as m_token,
        patch("vergil_tooling.lib.git.github.repo_installation_token") as m_repo_token,
        patch("vergil_tooling.lib.git.subprocess.run") as mock_run,
    ):
        mock_run.return_value = _completed(stdout="origin")
        git.read_output(*args)
    m_token.assert_not_called()
    m_repo_token.assert_not_called()
    assert "GIT_CONFIG_KEY_0" not in mock_run.call_args.kwargs["env"]


@pytest.mark.parametrize(
    "args",
    [
        ("remote", "prune", "origin"),
        ("remote", "update"),
        ("remote", "show", "origin"),
        ("remote", "-v", "show", "origin"),
        ("remote", "add", "-f", "up", "https://github.com/o/r"),
        ("remote", "set-head", "origin", "-a"),
    ],
)
def test_networked_remote_actions_keep_the_token(args: tuple[str, ...]) -> None:
    with (
        patch(
            "vergil_tooling.lib.git.github.get_installation_token", return_value="ghs_t"
        ) as m_token,
        patch("vergil_tooling.lib.git.subprocess.run") as mock_run,
    ):
        mock_run.return_value = _completed(stdout="")
        git.read_output(*args)
    m_token.assert_called_once_with()
    assert "Authorization: Basic" in mock_run.call_args.kwargs["env"]["GIT_CONFIG_VALUE_0"]


def test_dash_c_networked_remote_action_uses_the_target_repos_token() -> None:
    with (
        patch(
            "vergil_tooling.lib.git.github.repo_installation_token", return_value="ghs_other"
        ) as m_repo_token,
        patch("vergil_tooling.lib.git.subprocess.run") as mock_run,
    ):
        mock_run.return_value = _completed(stdout="")
        git.read_output("-C", "/r", "remote", "prune", "origin")
    m_repo_token.assert_called_once_with("/r")
    assert "Authorization: Basic" in mock_run.call_args.kwargs["env"]["GIT_CONFIG_VALUE_0"]


def test_dash_c_repo_without_a_github_remote_runs_without_a_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # End to end through the real git remote lookup: in App mode, a repo whose
    # origin is on another host gets no token and does not borrow the CWD's org.
    monkeypatch.setenv("VRG_APP_ID", "12345")
    monkeypatch.setenv("VRG_PRIVATE_KEY_PATH", "/keys/app.pem")
    repo = tmp_path / "r"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://gitlab.com/o/r.git"], cwd=repo, check=True
    )
    with patch("vergil_tooling.lib.git.github.get_installation_token") as m_token:
        env = git._git_env(("-C", str(repo), "ls-remote", "--heads", "origin"))
    m_token.assert_not_called()
    assert "GIT_CONFIG_KEY_0" not in env
    assert env["GIT_TERMINAL_PROMPT"] == "0"


def test_remote_url(tmp_path: Path) -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value="git@x:o/r") as mock:
        assert git.remote_url("origin", tmp_path) == "git@x:o/r"
    mock.assert_called_once_with("-C", str(tmp_path), "remote", "get-url", "origin")


def test_dash_c_remote_command_uses_the_target_repos_org_token() -> None:
    with (
        patch("vergil_tooling.lib.git.github.detect_org", return_value="other-org") as m_org,
        patch(
            "vergil_tooling.lib.git.github.get_installation_token",
            return_value="ghs_other",
        ) as m_token,
        patch("vergil_tooling.lib.git.subprocess.run") as mock_run,
    ):
        mock_run.return_value = _completed(stdout="")
        git.read_output("-C", "/projects/other-org/repo", "ls-remote", "--heads", "origin")
    m_org.assert_called_once_with(cwd="/projects/other-org/repo")
    m_token.assert_called_once_with("other-org")
    assert "Authorization: Basic" in mock_run.call_args.kwargs["env"]["GIT_CONFIG_VALUE_0"]


def test_dash_c_local_command_mints_no_token() -> None:
    with (
        patch("vergil_tooling.lib.git.github.get_installation_token") as m_token,
        patch("vergil_tooling.lib.git.subprocess.run") as mock_run,
    ):
        mock_run.return_value = _completed(stdout="")
        git.read_output("-C", "/r", "branch")
    m_token.assert_not_called()


def test_dash_c_network_command_is_retried() -> None:
    err = subprocess.CalledProcessError(
        128, ("git", "ls-remote"), stderr="fatal: Could not read from remote repository."
    )
    with (
        patch("vergil_tooling.lib.git.github.repo_installation_token", return_value=None),
        patch("vergil_tooling.lib.git.subprocess.run") as mock_run,
        patch("vergil_tooling.lib.git.time.sleep"),
    ):
        mock_run.side_effect = [err, _completed(stdout="ok")]
        assert git.read_output("-C", "/r", "ls-remote", "origin") == "ok"
    assert mock_run.call_count == 2


def test_was_retried_marks_the_error_of_a_retried_call() -> None:
    err = subprocess.CalledProcessError(
        128, ("git", "push"), stderr="fatal: Could not read from remote repository."
    )
    with (
        patch("vergil_tooling.lib.git.github.repo_installation_token", return_value=None),
        patch("vergil_tooling.lib.git.subprocess.run") as mock_run,
        patch("vergil_tooling.lib.git.time.sleep"),
    ):
        mock_run.side_effect = [err, err, err, err, err, err, err, err]
        with pytest.raises(subprocess.CalledProcessError) as caught:
            git.read_output("-C", "/r", "ls-remote", "origin")
    assert git.was_retried(caught.value) is True


def test_was_retried_is_false_for_a_first_attempt_failure() -> None:
    err = subprocess.CalledProcessError(1, ("git", "push"), stderr="rejected (stale info)")
    with (
        patch("vergil_tooling.lib.git.github.repo_installation_token", return_value=None),
        patch("vergil_tooling.lib.git.subprocess.run", side_effect=err),
        pytest.raises(subprocess.CalledProcessError) as caught,
    ):
        git.read_output("-C", "/r", "push", "origin")
    assert git.was_retried(caught.value) is False


def test_was_retried_is_false_for_an_error_outside_the_retry_layer() -> None:
    assert git.was_retried(subprocess.CalledProcessError(1, ("git", "push"))) is False


def test_local_branches_in_another_repo(tmp_path: Path) -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value="develop") as mock:
        assert git.local_branches(tmp_path) == {"develop"}
    mock.assert_called_once_with("-C", str(tmp_path), "branch", "--format=%(refname:short)")


def test_remote_branches_in_another_repo(tmp_path: Path) -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value="s\trefs/heads/x") as mock:
        assert git.remote_branches("origin", tmp_path) == {"x"}
    mock.assert_called_once_with("-C", str(tmp_path), "ls-remote", "--heads", "origin")


def test_remote_names(tmp_path: Path) -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value="origin\nupstream") as mock:
        assert git.remote_names(tmp_path) == {"origin", "upstream"}
    mock.assert_called_once_with("-C", str(tmp_path), "remote")


def test_remote_names_none_configured() -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value="") as mock:
        assert git.remote_names() == set()
    mock.assert_called_once_with("remote")


def test_remote_tracking_branches_omits_head(tmp_path: Path) -> None:
    with patch(
        "vergil_tooling.lib.git.read_output",
        return_value="HEAD\ndevelop\nfeature/12-x",
    ) as mock:
        assert git.remote_tracking_branches("origin", tmp_path) == {"develop", "feature/12-x"}
    mock.assert_called_once_with(
        "-C", str(tmp_path), "for-each-ref", "--format=%(refname:lstrip=3)", "refs/remotes/origin"
    )


def test_remote_tracking_branches_empty() -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value=""):
        assert git.remote_tracking_branches() == set()


# --------------------------------------------------------------------------- token source
# A registered token source authenticates git's remote calls, and git's retry
# loop rebuilds the environment per attempt (#4496).


class _Tokens:
    """A token source handing out *tokens* in order, one per call."""

    def __init__(self, *tokens: str) -> None:
        self._tokens = list(tokens)
        self.calls = 0

    def token(self) -> str:
        self.calls += 1
        return self._tokens.pop(0)


@pytest.fixture
def no_app_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("VRG_APP_ID", "VRG_PRIVATE_KEY_PATH"):
        monkeypatch.delenv(name, raising=False)

    def _fail(*_args: object, **_kwargs: object) -> None:
        pytest.fail("the App mode must not be consulted with a token source")

    monkeypatch.setattr("vergil_tooling.lib.git.github.get_installation_token", _fail)
    monkeypatch.setattr("vergil_tooling.lib.git.github.repo_installation_token", _fail)


def _header(token: str) -> str:
    return git._git_auth_env(token)["GIT_CONFIG_VALUE_0"]


@pytest.mark.usefixtures("no_app_mode")
def test_git_remote_call_uses_source_header() -> None:
    with (
        github.token_source(_Tokens("t1")),
        patch("vergil_tooling.lib.git.progress") as m_progress,
        patch("vergil_tooling.lib.git.subprocess.run") as m_run,
    ):
        m_progress.run.return_value = 0
        git.run("push", "origin", "refs/heads/b:refs/heads/b")
    (call,) = m_progress.run.call_args_list
    assert call.args[0] == ("git", "push", "origin", "refs/heads/b:refs/heads/b")
    env = call.kwargs["env"]
    assert env["GIT_CONFIG_COUNT"] == "1"
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraHeader"
    assert env["GIT_CONFIG_VALUE_0"] == _header("t1")
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    # The header lives only in the child's environment: no `git config` call.
    m_run.assert_not_called()


@pytest.mark.usefixtures("no_app_mode")
def test_git_dash_c_remote_call_uses_source_header() -> None:
    with (
        github.token_source(_Tokens("t1")),
        patch("vergil_tooling.lib.git.progress") as m_progress,
    ):
        m_progress.run.return_value = 0
        git.run("-C", "/clone", "push", "origin", "b")
    assert m_progress.run.call_args.kwargs["env"]["GIT_CONFIG_VALUE_0"] == _header("t1")


@pytest.mark.usefixtures("no_app_mode")
def test_git_push_retry_rebuilds_env() -> None:
    err = subprocess.CalledProcessError(128, ("git", "push"), stderr="the remote end hung up")
    with (
        github.token_source(_Tokens("t1", "t2")),
        patch("vergil_tooling.lib.git.progress") as m_progress,
        patch("vergil_tooling.lib.git.time.sleep"),
    ):
        m_progress.run.side_effect = [err, 0]
        git.run("push", "origin", "b")
    headers = [c.kwargs["env"]["GIT_CONFIG_VALUE_0"] for c in m_progress.run.call_args_list]
    assert headers == [_header("t1"), _header("t2")]


@pytest.mark.usefixtures("no_app_mode")
def test_git_ls_remote_retry_rebuilds_env() -> None:
    err = subprocess.CalledProcessError(128, ("git", "ls-remote"), stderr="the remote end hung up")
    with (
        github.token_source(_Tokens("t1", "t2")),
        patch(
            "vergil_tooling.lib.git.subprocess.run", side_effect=[err, _completed(stdout="sha\n")]
        ) as m_run,
        patch("vergil_tooling.lib.git.time.sleep"),
    ):
        assert git.read_output("ls-remote", "origin", "develop") == "sha"
    headers = [c.kwargs["env"]["GIT_CONFIG_VALUE_0"] for c in m_run.call_args_list]
    assert headers == [_header("t1"), _header("t2")]


@pytest.mark.usefixtures("no_app_mode")
def test_git_local_call_does_not_consult_the_source() -> None:
    source = _Tokens()
    with (
        github.token_source(source),
        patch("vergil_tooling.lib.git.progress") as m_progress,
    ):
        m_progress.run.return_value = 0
        git.run("commit", "-m", "msg")
    env = m_progress.run.call_args.kwargs["env"]
    assert "GIT_CONFIG_KEY_0" not in env
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert source.calls == 0


@pytest.mark.parametrize("name", ["VRG_APP_ID", "VRG_PRIVATE_KEY_PATH"])
@pytest.mark.usefixtures("no_app_mode")
def test_git_source_and_app_mode_configured_refuses(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    source = _Tokens("t1")
    with github.token_source(source):
        monkeypatch.setenv(name, "x")
        with (
            patch("vergil_tooling.lib.git.progress") as m_progress,
            pytest.raises(github.TokenSourceConflictError, match=name),
        ):
            git.run("fetch", "origin")
    m_progress.run.assert_not_called()
    assert source.calls == 0


def test_no_source_git_env_built_once_for_all_attempts() -> None:
    # With no source, the retry loop reuses one environment, as it always has.
    err = subprocess.CalledProcessError(128, ("git", "push"), stderr="the remote end hung up")
    with (
        patch(
            "vergil_tooling.lib.git.github.get_installation_token", return_value="ghs_t"
        ) as m_token,
        patch("vergil_tooling.lib.git.progress") as m_progress,
        patch("vergil_tooling.lib.git.time.sleep"),
    ):
        m_progress.run.side_effect = [err, 0]
        git.run("push", "origin", "b")
    m_token.assert_called_once_with()
    envs = [c.kwargs["env"] for c in m_progress.run.call_args_list]
    assert envs == [git._git_auth_env("ghs_t")] * 2


def test_remote_branch_tip_reads_the_exact_ref() -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value="abc123\trefs/heads/b") as mock:
        assert git.remote_branch_tip("b") == "abc123"
    mock.assert_called_once_with("ls-remote", "origin", "refs/heads/b")


def test_remote_branch_tip_skips_a_tail_matching_ref() -> None:
    """GHSA-f4j7-x3f8-59gv: ``ls-remote`` lists ``refs/heads/a/refs/heads/b`` first."""
    listing = "decoy111\trefs/heads/a/refs/heads/b\nreal2222\trefs/heads/b"
    with patch("vergil_tooling.lib.git.read_output", return_value=listing):
        assert git.remote_branch_tip("b") == "real2222"


def test_remote_branch_tip_none_when_only_a_tail_match_exists() -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value="decoy111\trefs/heads/x/b"):
        assert git.remote_branch_tip("b") is None


def test_remote_branch_tip_none_when_absent() -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value=""):
        assert git.remote_branch_tip("b") is None


def _real_git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def tag_shadow_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    """A repo whose branch ``release/2.1`` has a same-named tag on another commit.

    Returns ``(branch_sha, tag_sha)``.
    """
    (tmp_path / "gitconfig").write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    repo = tmp_path / "repo"
    repo.mkdir()
    _real_git(repo, "init", "-q", "-b", "develop")
    _real_git(repo, "config", "user.email", "t@example.com")
    _real_git(repo, "config", "user.name", "Test")
    _real_git(repo, "commit", "-q", "--allow-empty", "-m", "tagged")
    tag_sha = _real_git(repo, "rev-parse", "HEAD")
    _real_git(repo, "tag", "release/2.1")
    _real_git(repo, "commit", "-q", "--allow-empty", "-m", "branch tip")
    branch_sha = _real_git(repo, "rev-parse", "HEAD")
    _real_git(repo, "branch", "release/2.1")
    monkeypatch.chdir(repo)
    return branch_sha, tag_sha


def test_branch_commit_is_not_shadowed_by_a_same_named_tag(
    tag_shadow_repo: tuple[str, str],
) -> None:
    """GHSA-j7c6-37h8-hjvg: a tag named like the branch does not win."""
    branch_sha, tag_sha = tag_shadow_repo
    assert git.commit_sha("release/2.1") == tag_sha  # the bare name resolves the tag
    assert git.branch_commit("release/2.1") == branch_sha


def test_branch_commit_fails_for_a_missing_branch(tag_shadow_repo: tuple[str, str]) -> None:
    with pytest.raises(subprocess.CalledProcessError):
        git.branch_commit("release/9.9")


def test_branch_commit_reads_the_full_ref() -> None:
    with patch("vergil_tooling.lib.git.read_output", return_value="abc123") as mock:
        assert git.branch_commit("develop") == "abc123"
    mock.assert_called_once_with(
        "rev-parse", "--verify", "--end-of-options", "refs/heads/develop^{commit}"
    )


# -- a failed git.run always raises (#5430) --------------------------------


def test_run_passes_check_true_to_progress_run() -> None:
    """A nonzero exit must raise, so ``run`` pins ``check=True`` explicitly."""
    with patch("vergil_tooling.lib.git.progress") as m_progress:
        git.run("worktree", "remove", "/somewhere")
    _args, kwargs = m_progress.run.call_args
    assert kwargs["check"] is True


@pytest.fixture
def worktree_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A main clone on ``develop`` with one commit, and a linked worktree at ``tmp_path/wt``."""
    (tmp_path / "gitconfig").write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    repo = tmp_path / "repo"
    repo.mkdir()
    _real_git(repo, "init", "-q", "-b", "develop")
    _real_git(
        repo,
        "-c",
        "user.name=test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "base",
    )
    _real_git(repo, "worktree", "add", "-q", str(tmp_path / "wt"), "-b", "feature/1-x")
    monkeypatch.chdir(repo)
    return repo


def test_run_worktree_remove_of_a_clean_worktree_removes_it(
    worktree_repo: Path, tmp_path: Path
) -> None:
    wt = tmp_path / "wt"
    assert wt.is_dir()
    git.run("worktree", "remove", str(wt))
    assert not wt.exists()


def test_run_worktree_remove_of_a_dirty_worktree_raises_and_keeps_it(
    worktree_repo: Path, tmp_path: Path
) -> None:
    wt = tmp_path / "wt"
    (wt / "scratch.txt").write_text("untracked\n")
    with pytest.raises(subprocess.CalledProcessError) as excinfo:
        git.run("worktree", "remove", str(wt))
    assert excinfo.value.returncode == 128
    assert wt.is_dir()


# -- the forge credential in a forge clone (#5932) -----------------------------

_FORGE_ORIGIN = "vergil_tooling.lib.git.forge_access.forge_origin_for"


@pytest.fixture
def github_lookups() -> Iterator[dict[str, MagicMock]]:
    """Patch every GitHub token lookup; a forge clone must reach none of them."""
    with (
        patch("vergil_tooling.lib.git.github.get_installation_token") as installation,
        patch("vergil_tooling.lib.git.github.repo_installation_token") as repo,
        patch("vergil_tooling.lib.git.github.registered_token", return_value=None) as registered,
    ):
        yield {"installation": installation, "repo": repo, "registered": registered}


def _assert_no_github_lookup(lookups: dict[str, MagicMock]) -> None:
    for mock in lookups.values():
        mock.assert_not_called()


def test_forge_clone_fetch_pins_the_locale_and_never_looks_up_a_github_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, github_lookups: dict[str, MagicMock]
) -> None:
    monkeypatch.delenv("LC_ALL", raising=False)
    Machine(tmp_path, monkeypatch, guest=False)
    with patch(_FORGE_ORIGIN, return_value=ORIGIN):
        env = git._git_env(("fetch", "origin"))
    _assert_no_github_lookup(github_lookups)
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["LC_ALL"] == "C"
    assert "GIT_CONFIG_KEY_0" not in env


def test_forge_clone_push_is_not_given_a_github_header(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, github_lookups: dict[str, MagicMock]
) -> None:
    monkeypatch.delenv("LC_ALL", raising=False)
    Machine(tmp_path, monkeypatch, guest=False)
    with patch(_FORGE_ORIGIN, return_value=ORIGIN):
        env = git._git_env(("push", "origin", "main"))
    _assert_no_github_lookup(github_lookups)
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert "LC_ALL" not in env
    assert "GIT_CONFIG_KEY_0" not in env


def test_forge_clone_dash_c_form_checks_the_named_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, github_lookups: dict[str, MagicMock]
) -> None:
    Machine(tmp_path, monkeypatch, guest=False)
    with patch(_FORGE_ORIGIN, return_value=ORIGIN) as m_origin:
        env = git._git_env(("-C", "/some/clone", "ls-remote", "--heads", "origin"))
    m_origin.assert_called_once_with(Path("/some/clone"))
    _assert_no_github_lookup(github_lookups)
    assert env["GIT_TERMINAL_PROMPT"] == "0"


def test_forge_clone_without_dash_c_checks_the_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, github_lookups: dict[str, MagicMock]
) -> None:
    Machine(tmp_path, monkeypatch, guest=False)
    monkeypatch.chdir(tmp_path)
    with patch(_FORGE_ORIGIN, return_value=ORIGIN) as m_origin:
        git._git_env(("fetch", "origin"))
    m_origin.assert_called_once_with(Path.cwd())
    _assert_no_github_lookup(github_lookups)


def test_guest_forge_clone_gets_the_guest_token_as_an_extra_header(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, github_lookups: dict[str, MagicMock]
) -> None:
    Machine(tmp_path, monkeypatch, guest=True)
    with patch(_FORGE_ORIGIN, return_value=ORIGIN):
        env = git._git_env(("fetch", "origin"))
    _assert_no_github_lookup(github_lookups)
    assert env["GIT_CONFIG_KEY_0"] == f"http.{ORIGIN}.extraHeader"
    assert env["GIT_CONFIG_VALUE_0"] == GUEST_HEADER
    assert env["LC_ALL"] == "C"


def test_guest_forge_push_run_passes_the_forge_env_to_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, github_lookups: dict[str, MagicMock]
) -> None:
    Machine(tmp_path, monkeypatch, guest=True)
    with (
        patch(_FORGE_ORIGIN, return_value=ORIGIN),
        patch("vergil_tooling.lib.git.progress") as m_progress,
    ):
        git.run("push", "origin", "main")
    _assert_no_github_lookup(github_lookups)
    env = m_progress.run.call_args.kwargs["env"]
    assert env["GIT_CONFIG_VALUE_0"] == GUEST_HEADER
    assert env["GIT_TERMINAL_PROMPT"] == "0"


def test_guest_forge_ls_remote_read_output_passes_the_forge_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, github_lookups: dict[str, MagicMock]
) -> None:
    Machine(tmp_path, monkeypatch, guest=True)
    with (
        patch(_FORGE_ORIGIN, return_value=ORIGIN),
        patch("vergil_tooling.lib.git.subprocess.run") as mock_run,
    ):
        mock_run.return_value = _completed(stdout="")
        git.read_output("ls-remote", "--heads", "origin")
    _assert_no_github_lookup(github_lookups)
    env = mock_run.call_args.kwargs["env"]
    assert env["GIT_CONFIG_VALUE_0"] == GUEST_HEADER


def test_github_clone_still_takes_the_github_token_path(
    github_lookups: dict[str, MagicMock],
) -> None:
    github_lookups["installation"].return_value = "ghs_github"
    with (
        patch(_FORGE_ORIGIN, return_value=None),
        patch("vergil_tooling.lib.git.forge_git.auth_env") as m_forge_env,
    ):
        env = git._git_env(("fetch", "origin"))
    m_forge_env.assert_not_called()
    github_lookups["installation"].assert_called_once_with()
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraHeader"
    assert "Authorization: Basic" in env["GIT_CONFIG_VALUE_0"]


def test_github_clone_dash_c_still_takes_the_repos_github_token(
    github_lookups: dict[str, MagicMock],
) -> None:
    github_lookups["repo"].return_value = "ghs_other"
    with patch(_FORGE_ORIGIN, return_value=None) as m_origin:
        env = git._git_env(("-C", "/gh/clone", "push", "origin", "main"))
    m_origin.assert_called_once_with(Path("/gh/clone"))
    github_lookups["repo"].assert_called_once_with("/gh/clone")
    assert "Authorization: Basic" in env["GIT_CONFIG_VALUE_0"]


def test_unusable_guest_forge_token_fails_naming_its_path_and_never_looks_up_github(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, github_lookups: dict[str, MagicMock]
) -> None:
    machine = Machine(tmp_path, monkeypatch, guest=True, token=False)
    with (
        patch(_FORGE_ORIGIN, return_value=ORIGIN),
        patch("vergil_tooling.lib.git.progress") as m_progress,
        pytest.raises(ForgeCredentialError) as exc,
    ):
        git.run("push", "origin", "main")
    assert str(machine.guest_token_path) in str(exc.value)
    m_progress.run.assert_not_called()
    _assert_no_github_lookup(github_lookups)
    assert machine.human_token_path not in machine.read


@pytest.mark.parametrize(
    "args",
    [("status",), ("remote", "get-url", "origin"), ("-C", "/r", "log", "-1")],
)
def test_local_commands_never_check_for_a_forge_origin(
    args: tuple[str, ...], github_lookups: dict[str, MagicMock]
) -> None:
    with patch(_FORGE_ORIGIN) as m_origin:
        git._git_env(args)
    m_origin.assert_not_called()
    _assert_no_github_lookup(github_lookups)
