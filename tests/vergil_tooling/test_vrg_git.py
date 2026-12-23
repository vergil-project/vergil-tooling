"""Tests for vergil_tooling.bin.vrg_git."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.vergil_tooling import trust_stubs
from vergil_tooling.bin import vrg_git
from vergil_tooling.bin.vrg_git import (
    _check_issue_is_open_task,
    _check_local_rewrite,
    _check_new_branch_name,
    _checkout_has_pathspec,
    _is_upstream_gone,
    _noninteractive_rebase_env,
    _org_from_clone_url,
    _parse_branch_create,
    _parse_branch_target,
    _parse_new_branch,
    _parse_worktree_add_path,
    _parse_worktree_add_start,
    _rebase_has_autosquash,
    _rebase_is_interactive,
    _rebase_names_branch,
    _rewrite_target_branch,
    _worktree_convention_active,
    main,
)
from vergil_tooling.lib import epics, github, retry, trust
from vergil_tooling.lib.forgejo import issues as forge_issues
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoError
from vergil_tooling.lib.pr_workflow import engine
from vergil_tooling.lib.pr_workflow.local_transport import LocalFileTransport
from vergil_tooling.lib.trusted_authors import (
    OrgConfig,
    TrustedAuthors,
    TrustedAuthorsNotConfiguredError,
)

# `gh issue view --json state,labels` for an open, ordinary task: what the
# branch-creation guard (#3592) must see before it lets an issue branch through.
_OPEN_TASK = {"state": "OPEN", "labels": [{"name": "enhancement"}]}

_REPO = "org/repo"


@pytest.fixture(autouse=True)
def layer(monkeypatch: pytest.MonkeyPatch) -> trust_stubs.FakeItems:
    """The trust layer's reads: every issue was opened by a trusted author unless a test says.

    The guard reads the current repo, then the issue through the real layer,
    answered by :class:`~tests.vergil_tooling.trust_stubs.FakeItems`.
    """
    monkeypatch.setattr(trust, "load_trusted_authors", lambda: trust_stubs.AUTHORS)
    monkeypatch.setattr(github, "current_repo", lambda: _REPO)
    fake = trust_stubs.FakeItems()
    monkeypatch.setattr(github, "graphql", fake)
    return fake


@pytest.fixture(autouse=True)
def _no_open_pr_lookup(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every push passes the open-PR check, unless the test asks for the real one.

    The check resolves the push's destination with git and looks the PR up
    on GitHub; the tests of other push rules mock ``subprocess.run`` whole,
    so they would only see it fail closed. A test of the check itself takes
    the ``open_prs`` fixture, which keeps the real one. The release-lock and
    refspec refusals are pure parsing and always run.
    """
    if "open_prs" not in request.fixturenames:
        monkeypatch.setattr(vrg_git, "_check_open_pr_push", lambda _spec: None)


@pytest.fixture(autouse=True)
def _no_forge_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    """No forge is configured, so the GitHub tests never read the machine's forge file.

    The forge tests (:class:`TestCheckForgeIssueIsOpenTask`) configure one.
    """
    monkeypatch.setattr(vrg_git.forge_access, "configured_forge_origin", lambda: None)


# -- no arguments -------------------------------------------------------------


def test_no_args_exits_nonzero(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) != 0
    assert "usage" in capsys.readouterr().err.lower()


def test_help_prints_wrapper_help(capsys: pytest.CaptureFixture[str]) -> None:
    for flag in ("-h", "--help"):
        assert main([flag]) == 0
        out = capsys.readouterr().out
        assert "safe git wrapper" in out.lower()
        assert "denied subcommands" in out.lower()


def test_none_argv_reads_sys_argv(capsys: pytest.CaptureFixture[str]) -> None:
    with patch("vergil_tooling.bin.vrg_git.sys.argv", ["vrg-git"]):
        assert main(None) != 0
    assert "usage" in capsys.readouterr().err.lower()


# -- allowed subcommands ------------------------------------------------------

_ALLOWED_SIMPLE = [
    "status",
    "log",
    "diff",
    "show",
    "branch",
    "ls-remote",
    "rev-parse",
    "annotate",
    "blame",
    "cat-file",
    "cherry",
    "count-objects",
    "describe",
    "diff-files",
    "diff-index",
    "diff-tree",
    "for-each-ref",
    "grep",
    "ls-files",
    "ls-tree",
    "merge-base",
    "name-rev",
    "rev-list",
    "shortlog",
    "show-branch",
    "show-ref",
    "var",
    "verify-commit",
    "verify-tag",
    "whatchanged",
    "add",
    "mv",
    "rm",
    "push",
    "fetch",
    "pull",
    "clone",
    "checkout",
    "switch",
    "stash",
    "merge",
    "cherry-pick",
    "rebase",
]


@pytest.mark.parametrize("subcmd", _ALLOWED_SIMPLE)
def test_allowed_subcommand_passes(subcmd: str) -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=["git", subcmd], returncode=0, stdout="", stderr=""
        )
        rc = main([subcmd])
    assert rc == 0
    args = mock_run.call_args[0][0]
    assert args[0] == "git"
    assert args[1] == subcmd


# -- compound subcommands (worktree) ------------------------------------------

_ALLOWED_WORKTREE = ["add", "list", "remove"]


@pytest.mark.parametrize("sub", _ALLOWED_WORKTREE)
def test_worktree_compound_passes(sub: str) -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value.returncode = 0
        rc = main(["worktree", sub])
    assert rc == 0
    args = mock_run.call_args[0][0]
    assert args[:3] == ["git", "worktree", sub]


def test_worktree_unrecognized_sub(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["worktree", "prune"]) != 0
    err = capsys.readouterr().err
    assert "prune" in err


def test_worktree_no_sub(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["worktree"]) != 0


def test_worktree_denied_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with patch("vergil_tooling.bin.vrg_git._FLAG_DENY", {"worktree": {"--force"}}):
        assert main(["worktree", "add", "--force"]) != 0
    assert "denied" in capsys.readouterr().err.lower()


def test_worktree_flag_not_on_deny_list_passes() -> None:
    with (
        patch("vergil_tooling.bin.vrg_git._FLAG_DENY", {"worktree": {"--force"}}),
        patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
    ):
        mock_run.return_value.returncode = 0
        assert main(["worktree", "list", "--porcelain"]) == 0
    assert mock_run.call_args[0][0] == ["git", "worktree", "list", "--porcelain"]


# -- unrecognized subcommands -------------------------------------------------


def test_unrecognized_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["bisect"]) != 0
    err = capsys.readouterr().err
    assert "bisect" in err


# -- denied subcommands -------------------------------------------------------

_DENIED = [
    "commit",
    "gc",
    "prune",
    "filter-branch",
    "replace",
]


@pytest.mark.parametrize("subcmd", _DENIED)
def test_denied_subcommand(subcmd: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([subcmd]) != 0
    err = capsys.readouterr().err
    assert subcmd in err
    assert "denied" in err.lower()


def test_commit_suggests_vrg_commit(capsys: pytest.CaptureFixture[str]) -> None:
    main(["commit"])
    err = capsys.readouterr().err
    assert "vrg-commit" in err


# -- remote, config and tag: read forms allowed, writes refused (#5001) ------


def _assert_forwarded(argv: list[str]) -> None:
    """*argv* runs as git, unchanged, and its exit status comes back."""
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value.returncode = 0
        rc = main(argv)
    assert rc == 0
    assert mock_run.call_args[0][0] == ["git", *argv]


def _assert_refused(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    """*argv* is refused before git runs, naming the subcommand."""
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        rc = main(argv)
    assert rc != 0
    mock_run.assert_not_called()
    err = capsys.readouterr().err
    assert argv[0] in err
    assert "denied" in err.lower()


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["-v"],
        ["--verbose"],
        ["get-url", "origin"],
        ["get-url", "--push", "origin"],
        ["get-url", "--all", "origin"],
        ["get-url", "--push", "--all", "origin"],
        ["show", "-n", "origin"],
        ["show", "-n"],
        ["show", "-n", "origin", "upstream"],
    ],
)
def test_remote_read_forms_are_allowed(args: list[str]) -> None:
    _assert_forwarded(["remote", *args])


@pytest.mark.parametrize(
    "args",
    [
        ["add", "evil", "https://example.com/evil.git"],
        ["-v", "add", "evil", "https://example.com/evil.git"],
        ["remove", "origin"],
        ["rm", "origin"],
        ["rename", "origin", "upstream"],
        ["set-url", "origin", "https://example.com/evil.git"],
        ["set-url", "--add", "origin", "https://example.com/evil.git"],
        ["set-head", "origin", "--auto"],
        ["set-branches", "origin", "main"],
        ["prune", "origin"],
        ["update"],
        ["show", "origin"],
        ["show", "-n", "--verbose", "origin"],
        ["get-url"],
        ["get-url", "origin", "upstream"],
        ["get-url", "--delete", "origin"],
    ],
)
def test_remote_write_forms_are_refused(
    args: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    _assert_refused(["remote", *args], capsys)


@pytest.mark.parametrize(
    "args",
    [
        ["--get", "user.email"],
        ["--get", "remote.origin.url"],
        ["--get-all", "remote.origin.fetch"],
        ["--get-regexp", "^remote\\."],
        ["--get-regexp", "^branch\\.", "develop"],
        ["--list"],
        ["-l"],
        ["--global", "--get", "user.name"],
        ["--local", "--list", "--show-origin"],
        ["--list", "--show-scope", "--name-only"],
        ["--null", "--list"],
        ["--type=bool", "--get", "core.bare"],
        ["--bool", "--get", "core.bare"],
        # Git 2.46's subcommand forms (#5018).
        ["get", "user.email"],
        ["get", "--global", "user.name"],
        ["get", "--all", "remote.origin.fetch"],
        ["get", "--regexp", "^remote\\."],
        ["get", "--all", "--show-names", "--regexp", "^branch\\."],
        ["get", "--value=^git@", "--fixed-value", "remote.origin.url"],
        ["get", "--url=https://github.com", "http.extraHeader"],
        ["get", "--default=main", "init.defaultBranch"],
        ["get", "--type=bool", "core.bare"],
        ["get", "--show-origin", "--show-scope", "-z", "user.name"],
        ["list"],
        ["list", "--local", "--show-origin"],
        ["list", "--name-only", "--null"],
        ["list", "--includes"],
    ],
)
def test_config_read_forms_are_allowed(args: list[str]) -> None:
    _assert_forwarded(["config", *args])


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["user.email"],
        ["user.email", "x@example.com"],
        ["--global", "user.email", "x@example.com"],
        ["--add", "remote.origin.fetch", "+refs/*:refs/*"],
        ["--unset", "user.email"],
        ["--unset-all", "remote.origin.fetch"],
        ["--replace-all", "user.email", "x@example.com"],
        ["--rename-section", "user", "who"],
        ["--remove-section", "user"],
        ["-e"],
        ["--edit"],
        ["--get", "user.email", "--add", "x"],
        ["--get", "user.email", "--unset"],
        ["--get", "--list"],
        ["--get"],
        ["--get", "a", "b", "c"],
        ["--list", "user.email"],
        ["--file", "/etc/gitconfig", "--list"],
        ["set", "user.email", "x@example.com"],
        ["unset", "user.email"],
        # Every writing subcommand, and malformed read subcommands (#5018).
        ["set", "--global", "user.email", "x@example.com"],
        ["set", "--append", "remote.origin.fetch", "+refs/*:refs/*"],
        ["unset", "--all", "remote.origin.fetch"],
        ["rename-section", "user", "who"],
        ["remove-section", "user"],
        ["edit"],
        ["edit", "--global"],
        ["get"],
        ["get", "user.email", "x@example.com"],
        ["get", "--value", "^git@", "remote.origin.url"],
        ["get", "--default", "main", "init.defaultBranch"],
        ["get", "--add", "user.email"],
        ["get", "--unset", "user.email"],
        ["get", "--get", "user.email"],
        ["get", "--file", "/etc/gitconfig", "user.email"],
        ["get", "--", "user.email"],
        ["list", "user.email"],
        ["list", "--list"],
        ["list", "--all"],
        ["list", "--file", "/etc/gitconfig"],
        ["--global", "get", "user.name"],
        ["--global", "list"],
        # A subcommand name as the first positional of an action-flag form.
        ["set", "--get", "user.email"],
        ["--global", "set", "--get", "user.email"],
        ["unset", "--get", "user.email"],
        ["rename-section", "--get", "user"],
        ["remove-section", "--get-all", "user"],
        ["edit", "--get-regexp", "user"],
        ["--get", "set", "user.email"],
        ["--local", "get", "--get", "user.email"],
        ["--global", "list", "--list"],
    ],
)
def test_config_write_forms_are_refused(
    args: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    _assert_refused(["config", *args], capsys)


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--list"],
        ["-l"],
        ["-l", "v2.*"],
        ["--list", "v2.*", "v3.*"],
        ["--contains"],
        ["--contains", "HEAD"],
        ["--contains=HEAD"],
        ["--no-contains", "HEAD"],
        ["--points-at", "HEAD"],
        ["--points-at=HEAD"],
        ["--merged", "origin/main"],
        ["--no-merged=origin/main"],
        ["-n"],
        ["-n3", "v2.*"],
        ["--sort=-v:refname"],
        ["-l", "--sort=-v:refname", "--format=%(refname:short)", "v*"],
        ["-l", "-i", "V*"],
    ],
)
def test_tag_list_forms_are_allowed(args: list[str]) -> None:
    _assert_forwarded(["tag", *args])


@pytest.mark.parametrize(
    "args",
    [
        ["v9.9.9"],
        ["v9.9.9", "HEAD"],
        ["-a", "v9.9.9", "-m", "release"],
        ["-s", "v9.9.9"],
        ["-u", "key", "v9.9.9"],
        ["-m", "msg", "v9.9.9"],
        ["-F", "notes.txt", "v9.9.9"],
        ["-f", "v1.0"],
        ["--force", "v1.0"],
        ["-d", "v1.0"],
        ["--delete", "v1.0"],
        ["-l", "-d", "v1.0"],
        ["--contains", "HEAD", "-d"],
        ["-v", "v1.0"],
        ["-e", "v1.0"],
        ["-ld", "v1.0"],
        ["--sort=refname", "v9.9.9"],
        ["-l", "--", "v1.0"],
    ],
)
def test_tag_write_forms_are_refused(args: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    _assert_refused(["tag", *args], capsys)


def test_read_forms_pass_through_git_exit_status() -> None:
    """A missing key makes `git config --get` exit 1; the wrapper must not mask it."""
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value.returncode = 1
        rc = main(["config", "--get", "no.such-key"])
    assert rc == 1


def test_help_lists_remote_config_and_tag_read_forms(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["--help"]) == 0
    out = capsys.readouterr().out
    assert "remote get-url" in out
    assert "--get-regexp" in out
    assert "config get <name>" in out
    assert "--points-at" in out


# -- reflog: read-only forms allowed, mutating sub-ops denied -----------------


def test_reflog_bare_allowed() -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value.returncode = 0
        rc = main(["reflog"])
    assert rc == 0
    args = mock_run.call_args[0][0]
    assert args == ["git", "reflog"]


@pytest.mark.parametrize("sub", ["show", "exists"])
def test_reflog_readonly_subcommand_allowed(sub: str) -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value.returncode = 0
        rc = main(["reflog", sub, "HEAD"])
    assert rc == 0
    args = mock_run.call_args[0][0]
    assert args[:3] == ["git", "reflog", sub]


@pytest.mark.parametrize("sub", ["expire", "delete"])
def test_reflog_mutating_subcommand_denied(sub: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["reflog", sub, "--all"]) != 0
    err = capsys.readouterr().err
    assert sub in err
    assert "denied" in err.lower()


def test_reflog_flag_before_subcommand_allowed() -> None:
    """A flag in the first position is read-only (e.g. `git reflog --all`)."""
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value.returncode = 0
        rc = main(["reflog", "--all"])
    assert rc == 0


# -- symbolic-ref: read form allowed, write/delete forms refused (#3722) -----


@pytest.mark.parametrize(
    "flags",
    [[], ["-q"], ["--quiet"], ["--short"], ["-q", "--short"]],
)
def test_symbolic_ref_read_is_allowed(flags: list[str]) -> None:
    argv = ["symbolic-ref", *flags, "refs/remotes/origin/HEAD"]
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value.returncode = 0
        rc = main(argv)
    assert rc == 0
    assert mock_run.call_args[0][0] == ["git", *argv]


def test_symbolic_ref_read_passes_through_git_exit_status() -> None:
    """A non-symbolic ref makes git exit non-zero; the wrapper must not mask it."""
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value.returncode = 1
        rc = main(["symbolic-ref", "-q", "refs/remotes/origin/HEAD"])
    assert rc == 1


@pytest.mark.parametrize(
    "args",
    [
        ["HEAD", "refs/heads/main"],
        ["-d", "refs/remotes/origin/HEAD"],
        ["--delete", "refs/remotes/origin/HEAD"],
        ["-m", "reason", "HEAD", "refs/heads/main"],
        ["-m", "reason", "HEAD"],
        ["-q", "HEAD", "refs/heads/main"],
        [],
        ["-q"],
        ["--recurse", "HEAD"],
    ],
)
def test_symbolic_ref_write_and_delete_are_refused(
    args: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        rc = main(["symbolic-ref", *args])
    assert rc != 0
    mock_run.assert_not_called()
    err = capsys.readouterr().err
    assert "symbolic-ref" in err
    assert "denied" in err.lower()


def test_help_lists_symbolic_ref_read_form(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--help"]) == 0
    assert "symbolic-ref" in capsys.readouterr().out


# -- helper: _is_protected_branch --------------------------------------------


def test_is_protected_branch_develop() -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="develop\n",
        )
        from vergil_tooling.bin.vrg_git import _is_protected_branch

        assert _is_protected_branch() is True


def test_is_protected_branch_main() -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="main\n",
        )
        from vergil_tooling.bin.vrg_git import _is_protected_branch

        assert _is_protected_branch() is True


def test_is_protected_branch_release() -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="release/2.0.22\n",
        )
        from vergil_tooling.bin.vrg_git import _is_protected_branch

        assert _is_protected_branch() is True


def test_is_protected_branch_feature() -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="feature/827-force-push\n",
        )
        from vergil_tooling.bin.vrg_git import _is_protected_branch

        assert _is_protected_branch() is False


# -- helper: _is_upstream_gone ------------------------------------------------
#
# These run real git: the guard reads git's own tracking state, so a mocked
# output would only test the parse, not what git really reports.


@pytest.fixture
def upstream_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repo on ``develop`` whose ``origin`` remote is a local bare repo."""
    (tmp_path / "gitconfig").write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "develop", str(origin))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "develop")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "commit", "-q", "--allow-empty", "-m", "init")
    _git(repo, "push", "-q", "-u", "origin", "develop")
    monkeypatch.chdir(repo)
    return repo


def _pushed_branch(repo: Path, name: str, subject: str = "work") -> None:
    _git(repo, "checkout", "-q", "-b", name)
    _git(repo, "commit", "-q", "--allow-empty", "-m", subject)
    _git(repo, "push", "-q", "-u", "origin", name)
    _git(repo, "checkout", "-q", "develop")


def _delete_on_origin(repo: Path, name: str) -> None:
    _git(repo, "push", "-q", "origin", "--delete", name)


def test_is_upstream_gone_true(upstream_repo: Path) -> None:
    _pushed_branch(upstream_repo, "feature/123-foo")
    _delete_on_origin(upstream_repo, "feature/123-foo")

    assert _is_upstream_gone("feature/123-foo") is True


def test_is_upstream_gone_active_upstream(upstream_repo: Path) -> None:
    _pushed_branch(upstream_repo, "feature/123-foo")

    assert _is_upstream_gone("feature/123-foo") is False


def test_is_upstream_gone_no_upstream(upstream_repo: Path) -> None:
    _git(upstream_repo, "branch", "feature/123-foo")

    assert _is_upstream_gone("feature/123-foo") is False


def test_is_upstream_gone_branch_not_found(upstream_repo: Path) -> None:
    assert _is_upstream_gone("feature/nonexistent") is False


def test_is_upstream_gone_fails_closed_and_says_why(capsys: pytest.CaptureFixture[str]) -> None:
    failed = subprocess.CompletedProcess(args=[], returncode=128, stdout="", stderr="fatal: boom\n")
    with patch("vergil_tooling.bin.vrg_git.subprocess.run", return_value=failed):
        assert _is_upstream_gone("feature/123-foo") is False
    assert "could not read the upstream state of feature/123-foo: fatal: boom" in (
        capsys.readouterr().err
    )


def test_is_upstream_gone_ignores_a_crafted_commit_subject(upstream_repo: Path) -> None:
    """GHSA-rp4r-x254-p53h: a subject holding ``: gone]`` is not a gone upstream."""
    _pushed_branch(upstream_repo, "feature/123-foo", subject="fix [origin/x: gone] marker")

    assert _is_upstream_gone("feature/123-foo") is False


def test_is_upstream_gone_matches_the_ref_exactly(upstream_repo: Path) -> None:
    """A ref pattern also matches below it: a gone ``feature/123/x`` is not ``feature/123``."""
    _pushed_branch(upstream_repo, "feature/123/x")
    _delete_on_origin(upstream_repo, "feature/123/x")

    assert _is_upstream_gone("feature/123") is False
    assert _is_upstream_gone("feature/123/x") is True


def test_is_upstream_gone_sees_a_branch_checked_out_in_a_worktree(
    upstream_repo: Path, tmp_path: Path
) -> None:
    """``git branch -vv`` marks such a branch with ``+``; the ref read does not."""
    _pushed_branch(upstream_repo, "feature/123-foo")
    _git(upstream_repo, "worktree", "add", "-q", str(tmp_path / "wt"), "feature/123-foo")
    _delete_on_origin(upstream_repo, "feature/123-foo")

    assert _is_upstream_gone("feature/123-foo") is True


# -- helper: _upstream_is_integration_branch ----------------------------------


def _mock_upstream(upstream: str | None) -> subprocess.CompletedProcess[str]:
    if upstream is None:
        return subprocess.CompletedProcess(args=[], returncode=128, stdout="", stderr="fatal")
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=f"{upstream}\n")


def test_upstream_is_integration_branch_develop() -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value = _mock_upstream("origin/develop")
        from vergil_tooling.bin.vrg_git import _upstream_is_integration_branch

        assert _upstream_is_integration_branch("chore/417-bump-2.0.17") is True


def test_upstream_is_integration_branch_main() -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value = _mock_upstream("origin/main")
        from vergil_tooling.bin.vrg_git import _upstream_is_integration_branch

        assert _upstream_is_integration_branch("feature/123-foo") is True


def test_upstream_is_integration_branch_release() -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value = _mock_upstream("origin/release/2.1")
        from vergil_tooling.bin.vrg_git import _upstream_is_integration_branch

        assert _upstream_is_integration_branch("feature/123-foo") is True


def test_upstream_is_integration_branch_feature_upstream() -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value = _mock_upstream("origin/feature/123-foo")
        from vergil_tooling.bin.vrg_git import _upstream_is_integration_branch

        assert _upstream_is_integration_branch("feature/123-foo") is False


def test_upstream_is_integration_branch_no_upstream() -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value = _mock_upstream(None)
        from vergil_tooling.bin.vrg_git import _upstream_is_integration_branch

        assert _upstream_is_integration_branch("feature/123-foo") is False


# -- flag deny lists ----------------------------------------------------------


def test_branch_force_delete_allowed_when_upstream_gone(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        patch(
            "vergil_tooling.bin.vrg_git._is_upstream_gone",
            return_value=True,
        ),
    ):
        mock_run.return_value.returncode = 0
        rc = main(["branch", "-D", "feature/123-foo"])
    assert rc == 0


def test_branch_force_delete_denied_when_upstream_active(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        patch(
            "vergil_tooling.bin.vrg_git._is_upstream_gone",
            return_value=False,
        ),
        patch(
            "vergil_tooling.bin.vrg_git._upstream_is_integration_branch",
            return_value=False,
        ),
    ):
        rc = main(["branch", "-D", "feature/123-foo"])
    assert rc != 0
    assert "denied" in capsys.readouterr().err.lower()


def test_branch_force_delete_allowed_when_tracking_integration_branch(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        patch(
            "vergil_tooling.bin.vrg_git._is_upstream_gone",
            return_value=False,
        ),
        patch(
            "vergil_tooling.bin.vrg_git._upstream_is_integration_branch",
            return_value=True,
        ),
    ):
        mock_run.return_value.returncode = 0
        rc = main(["branch", "-D", "chore/417-bump-2.0.17"])
    assert rc == 0


def test_branch_force_delete_denied_for_protected_branch(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        patch(
            "vergil_tooling.bin.vrg_git._is_upstream_gone",
            return_value=True,
        ),
        patch(
            "vergil_tooling.bin.vrg_git._upstream_is_integration_branch",
            return_value=True,
        ),
    ):
        rc = main(["branch", "-D", "develop"])
    assert rc != 0
    assert "protected" in capsys.readouterr().err.lower()


def test_branch_force_delete_denied_for_release_branch(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        patch(
            "vergil_tooling.bin.vrg_git._is_upstream_gone",
            return_value=True,
        ),
        patch(
            "vergil_tooling.bin.vrg_git._upstream_is_integration_branch",
            return_value=True,
        ),
    ):
        rc = main(["branch", "-D", "release/2.1"])
    assert rc != 0
    assert "protected" in capsys.readouterr().err.lower()


def test_branch_force_delete_denied_no_branch_name(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = main(["branch", "-D"])
    assert rc != 0
    assert "denied" in capsys.readouterr().err.lower()


def test_branch_force_flag_denied(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["branch", "--force"]) != 0


def test_branch_safe_delete_allowed() -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value.returncode = 0
        rc = main(["branch", "-d", "some-branch"])
    assert rc == 0


def test_push_force_denied(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["push", "--force"]) != 0


def test_push_force_short_denied(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["push", "-f"]) != 0


def test_push_force_with_lease_allowed_on_feature_branch(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        patch(
            "vergil_tooling.bin.vrg_git._is_protected_branch",
            return_value=False,
        ),
    ):
        mock_run.return_value = subprocess.CompletedProcess(
            args=["git", "push"], returncode=0, stdout="", stderr=""
        )
        rc = main(["push", "--force-with-lease"])
    assert rc == 0


def test_push_force_with_lease_denied_on_develop(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with patch(
        "vergil_tooling.bin.vrg_git._is_protected_branch",
        return_value=True,
    ):
        rc = main(["push", "--force-with-lease"])
    assert rc != 0
    assert "protected branch" in capsys.readouterr().err.lower()


def test_push_force_with_lease_denied_on_release(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with patch(
        "vergil_tooling.bin.vrg_git._is_protected_branch",
        return_value=True,
    ):
        rc = main(["push", "--force-with-lease"])
    assert rc != 0
    assert "protected branch" in capsys.readouterr().err.lower()


def test_push_normal_allowed() -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=["git", "push"], returncode=0, stdout="", stderr=""
        )
        rc = main(["push", "origin", "feature/foo"])
    assert rc == 0


def test_push_refused_when_frozen(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    # A branch reported ready is frozen; an agent push is refused before any
    # git push runs (#2346).
    from vergil_tooling.lib.pr_workflow.freeze import FreezeCheck

    with (
        patch("vergil_tooling.bin.vrg_git._current_worktree_root", return_value=tmp_path),
        patch(
            "vergil_tooling.bin.vrg_git.freeze.check_worktree",
            return_value=FreezeCheck(frozen=True, message="branch FROZEN; unfreeze first"),
        ),
        patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
    ):
        rc = main(["push", "origin", "feature/42-x"])
    assert rc == 1
    assert "FROZEN" in capsys.readouterr().err
    mock_run.assert_not_called()


def test_push_warns_but_proceeds_on_freeze_read_error(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # A corrupt PR-workflow state must not hard-block a push; it warns and
    # proceeds rather than silently swallowing the read error (#2346).
    from vergil_tooling.lib.pr_workflow.freeze import FreezeCheck

    with (
        patch("vergil_tooling.bin.vrg_git._current_worktree_root", return_value=tmp_path),
        patch(
            "vergil_tooling.bin.vrg_git.freeze.check_worktree",
            return_value=FreezeCheck(frozen=False, read_error="bad json"),
        ),
        patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
    ):
        mock_run.return_value = subprocess.CompletedProcess(
            args=["git", "push"], returncode=0, stdout="", stderr=""
        )
        rc = main(["push", "origin", "feature/42-x"])
    assert rc == 0
    assert "could not read PR-workflow state" in capsys.readouterr().err


def test_push_allowed_when_not_frozen(tmp_path: Path) -> None:
    from vergil_tooling.lib.pr_workflow.freeze import FreezeCheck

    with (
        patch("vergil_tooling.bin.vrg_git._current_worktree_root", return_value=tmp_path),
        patch(
            "vergil_tooling.bin.vrg_git.freeze.check_worktree",
            return_value=FreezeCheck(frozen=False),
        ),
        patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
    ):
        mock_run.return_value = subprocess.CompletedProcess(
            args=["git", "push"], returncode=0, stdout="", stderr=""
        )
        rc = main(["push", "origin", "feature/42-x"])
    assert rc == 0


# -- frozen push of exactly the reported commit (#3071) ----------------------


def _run_frozen_push(
    tmp_path: Path, argv: list[str], *, publishable_branch: str | None
) -> tuple[int, MagicMock | AsyncMock]:
    from vergil_tooling.lib.pr_workflow.freeze import FreezeCheck

    check = FreezeCheck(
        frozen=True,
        message="branch FROZEN; unfreeze first",
        publishable_branch=publishable_branch,
    )
    with (
        patch("vergil_tooling.bin.vrg_git._current_worktree_root", return_value=tmp_path),
        patch("vergil_tooling.bin.vrg_git.freeze.check_worktree", return_value=check),
        patch("vergil_tooling.bin.vrg_git.github.get_installation_token", return_value=None),
        patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
    ):
        mock_run.return_value = subprocess.CompletedProcess(
            args=["git", "push"], returncode=0, stdout="", stderr=""
        )
        rc = main(argv)
    return rc, mock_run


@pytest.mark.parametrize(
    "argv",
    [
        ["push", "-u", "origin", "feature/42-x"],
        ["push", "--set-upstream", "origin", "feature/42-x"],
        ["push", "origin", "HEAD"],
        ["push", "-q", "origin", "HEAD:feature/42-x"],
        ["push", "origin", "refs/heads/feature/42-x:refs/heads/feature/42-x"],
    ],
)
def test_frozen_push_at_reported_commit_allowed(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, argv: list[str]
) -> None:
    rc, mock_run = _run_frozen_push(tmp_path, argv, publishable_branch="feature/42-x")
    assert rc == 0
    mock_run.assert_called_once()
    assert mock_run.call_args.args[0] == ["git", *argv]
    assert "allowing this push" in capsys.readouterr().err


def test_frozen_push_refused_when_drifted_or_head_sha_missing(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # check_worktree withholds publishable_branch on drift and on a missing
    # head_sha / unresolvable HEAD; the push guard must then refuse outright.
    rc, mock_run = _run_frozen_push(
        tmp_path, ["push", "-u", "origin", "feature/42-x"], publishable_branch=None
    )
    assert rc == 1
    err = capsys.readouterr().err
    assert "FROZEN" in err
    assert "publishing it is allowed" not in err
    mock_run.assert_not_called()


@pytest.mark.parametrize(
    "argv",
    [
        ["push"],  # what it publishes depends on push.default
        ["push", "origin"],
        ["push", "origin", "feature/other"],
        ["push", "origin", "+feature/42-x"],
        ["push", "origin", "deadbeef:feature/42-x"],
        ["push", "origin", "HEAD:feature/other"],
        ["push", "origin", ":feature/42-x"],
        ["push", "origin", "feature/42-x", "feature/other"],
        ["push", "--all", "origin"],
        ["push", "--tags", "origin", "feature/42-x"],
        ["push", "--no-verify", "origin", "feature/42-x"],
        ["push", "-o", "ci.skip", "origin", "feature/42-x"],
    ],
)
def test_frozen_push_at_reported_commit_refuses_other_refspecs(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, argv: list[str]
) -> None:
    rc, mock_run = _run_frozen_push(tmp_path, argv, publishable_branch="feature/42-x")
    assert rc == 1
    err = capsys.readouterr().err
    assert "FROZEN" in err
    assert "vrg-git push -u origin feature/42-x" in err
    mock_run.assert_not_called()


# -- a plain push to an open develop PR's branch, and the lock refs ----------
#
# Spec §5.4 of epic vergil-project/.github#1664 (plan Task 14). These run real
# git in a clone whose origin is a GitHub URL that is never contacted: the
# network push is recorded, and the PR lookup is the real
# ``pr_path.open_develop_pr_url`` over a stubbed ``trust.prs_for_branch``.

_ORIGIN_URL = "https://github.com/org/repo.git"
_PR_URL = "https://github.com/org/repo/pull/{}"


class _OpenPRs:
    """The PRs GitHub holds, by head branch, and every lookup and push the guard made."""

    def __init__(self) -> None:
        self.prs: dict[str, tuple[str, str]] = {}  # branch -> (state, base)
        self.skipped: dict[str, trust.Skipped] = {}  # branch -> an untrusted or fork open PR
        self.skipped_answer: dict[str, object] = {"baseRefName": "develop", "state": "OPEN"}
        self.error: Exception | None = None
        self.lookups: list[str] = []
        self.pushed: list[list[str]] = []

    def prs_for_branch(
        self, repo: str, branch: str, *, state: str
    ) -> tuple[list[trust.PRRef], list[trust.Skipped]]:
        assert repo == _REPO
        assert state == "open"
        self.lookups.append(branch)
        if self.error is not None:
            raise self.error
        skips = [self.skipped[branch]] if branch in self.skipped else []
        if branch not in self.prs:
            return [], skips
        pr_state, base = self.prs[branch]
        ref = trust.PRRef(
            number=7,
            url=_PR_URL.format(7),
            title="t",
            head=branch,
            head_oid="a" * 40,
            base=base,
            author_role=trust.Role.AGENTS,
            state=pr_state,
        )
        return [ref], skips

    def read_json(self, *args: str) -> object:
        """The base and state of a skipped PR, the only metadata the lookup reads."""
        assert args[:2] == ("pr", "view")
        return self.skipped_answer

    def run(self, argv: list[str], _env: dict[str, str] | None) -> subprocess.CompletedProcess[str]:
        self.pushed.append(argv)
        return subprocess.CompletedProcess(args=argv, returncode=0, stdout="", stderr="")


@pytest.fixture
def open_prs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _OpenPRs:
    """A clone on ``feature/1-a``, tracking ``origin/feature/1-a``, with a GitHub origin."""
    (tmp_path / "gitconfig").write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "develop")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "remote", "add", "origin", _ORIGIN_URL)
    _git(repo, "commit", "-q", "--allow-empty", "-m", "init")
    _git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    _git(repo, "checkout", "-q", "-b", "feature/1-a")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "work")
    _git(repo, "update-ref", "refs/remotes/origin/feature/1-a", "HEAD")
    _git(repo, "branch", "-q", "--set-upstream-to=origin/feature/1-a")
    monkeypatch.chdir(repo)
    state = _OpenPRs()
    monkeypatch.setattr(vrg_git.pr_path.trust, "prs_for_branch", state.prs_for_branch)
    monkeypatch.setattr(vrg_git.pr_path.github, "read_json", state.read_json)
    monkeypatch.setattr(vrg_git, "_run_network_with_retry", state.run)
    monkeypatch.setattr(vrg_git.github, "get_installation_token", lambda _org=None: None)
    return state


def _refused(argv: list[str], state: _OpenPRs, capsys: pytest.CaptureFixture[str]) -> str:
    """Run *argv*, check it was refused with nothing pushed, and return its stderr."""
    rc = main(argv)
    err = capsys.readouterr().err
    assert rc == 1, err
    assert state.pushed == []
    return err


def test_push_to_open_develop_pr_branch_refused(
    open_prs: _OpenPRs, capsys: pytest.CaptureFixture[str]
) -> None:
    open_prs.prs["feature/1-a"] = ("OPEN", "develop")

    for argv in (
        ["push", "origin", "feature/1-a"],
        ["push", "-u", "origin", "HEAD"],
        ["push", "--force-with-lease", "origin", "HEAD:refs/heads/feature/1-a"],
    ):
        err = _refused(argv, open_prs, capsys)
        assert "vrg-submit-pr --push" in err
        assert _PR_URL.format(7) in err


@pytest.mark.parametrize(
    "argv",
    [
        ["push", "origin", "HEAD:feature/2-b"],
        ["push", "origin", "+HEAD:refs/heads/feature/2-b"],
        ["push", "origin", "feature/1-a", "HEAD:feature/2-b"],
        ["push", "origin", "feature/2-b"],
        ["push", "origin", ":feature/2-b"],
        ["push", "--delete", "origin", "feature/2-b"],
        ["push", "origin", "HEAD:heads/feature/2-b"],
    ],
)
def test_push_refspec_naming_other_open_pr_branch_refused(
    open_prs: _OpenPRs, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    # The current branch, feature/1-a, has no PR; the refspec names another
    # branch's, which this worktree does not hold.
    open_prs.prs["feature/2-b"] = ("OPEN", "develop")

    err = _refused(argv, open_prs, capsys)
    assert "feature/2-b" in err
    assert "vrg-submit-pr --push" in err


@pytest.mark.parametrize(
    "argv",
    [
        ["push", "origin", "refs/heads/*:refs/heads/*"],
        ["push", "origin", ":"],
        ["push", "origin", "a:b:c"],
        ["push", "origin", "HEAD:"],
        ["push", "origin", "^refs/heads/x"],
        ["push", "origin", "+"],
        ["push", "origin", "tag"],
        ["push", "--delete", "origin", "a:b"],
        ["push", "--all", "origin"],
        ["push", "--mirror", "origin"],
        ["push", "--prune", "origin", "feature/1-a"],
        ["push", "--recurse-submodules=on-demand", "origin", "feature/1-a"],
        ["push", "--no-such-option", "origin", "feature/1-a"],
        ["push", "-o"],
    ],
)
def test_unparseable_refspec_refused(
    open_prs: _OpenPRs, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    err = _refused(argv, open_prs, capsys)
    assert "judge" in err or "needs a" in err
    assert open_prs.lookups == []


@pytest.mark.parametrize(
    "argv",
    [
        ["push", "origin", "feature/1-a"],
        ["push", "-u", "origin", "HEAD"],
        ["push", "-uq", "origin", "@"],
        ["push", "-o", "ci.skip", "origin", "HEAD:feature/1-a"],
        ["push", "-oci.skip", "--signed=if-asked", "origin", "feature/1-a"],
        ["push", "-u", "--", "origin", "feature/1-a"],
        ["push", "--push-option=x", "--repo=origin", "origin", "refs/heads/feature/1-a"],
    ],
)
def test_push_of_branch_with_no_pr_allowed(open_prs: _OpenPRs, argv: list[str]) -> None:
    open_prs.prs["feature/1-a"] = ("OPEN", "main")  # a PR into another base is no bar

    assert main(argv) == 0
    assert open_prs.pushed == [argv]
    assert open_prs.lookups == ["feature/1-a"]


def test_push_to_branch_with_closed_pr_allowed(open_prs: _OpenPRs) -> None:
    open_prs.prs["feature/1-a"] = ("CLOSED", "develop")

    assert main(["push", "origin", "feature/1-a"]) == 0
    assert open_prs.pushed == [["push", "origin", "feature/1-a"]]


@pytest.mark.parametrize(
    ("skip", "reason"),
    [
        (
            trust.Skipped("o/r", 9, "pr", "someone", "2026-12-01T10:00:00Z", "head", "cross-repo"),
            "fork",
        ),
        (
            trust.Skipped("o/r", 9, "pr", "someone", "2026-12-01T10:00:00Z", "author", "untrusted"),
            "untrusted-author",
        ),
    ],
    ids=["fork", "untrusted-author"],
)
def test_push_to_branch_with_open_untrusted_pr_refused(
    open_prs: _OpenPRs, capsys: pytest.CaptureFixture[str], skip: trust.Skipped, reason: str
) -> None:
    # Judged by metadata alone: the PR's base and state, never its body.
    open_prs.skipped["feature/1-a"] = skip
    for argv in (["push", "origin", "feature/1-a"], ["push", "-u", "origin", "HEAD"]):
        err = _refused(argv, open_prs, capsys)
        assert "open untrusted-author or fork PR into develop" in err, reason
        assert "PR #9 on org/repo is open into develop on feature/1-a" in err
        assert "Nothing was pushed" in err
    assert open_prs.lookups == ["feature/1-a", "feature/1-a"]


def test_push_to_branch_with_open_untrusted_pr_into_other_base_allowed(
    open_prs: _OpenPRs,
) -> None:
    # An untrusted PR into another base is no bar: only one into develop is.
    open_prs.skipped["feature/1-a"] = trust.Skipped(
        "o/r", 9, "pr", "someone", "2026-12-01T10:00:00Z", "author", "untrusted"
    )
    open_prs.skipped_answer = {"baseRefName": "main", "state": "OPEN"}
    argv = ["push", "origin", "feature/1-a"]
    assert vrg_git.main(argv) == 0
    assert open_prs.pushed == [argv]


def test_push_of_a_tag_makes_no_lookup(open_prs: _OpenPRs) -> None:
    assert main(["push", "origin", "tag", "v1.0.0"]) == 0
    assert main(["push", "origin", "refs/tags/v1.0.0"]) == 0
    assert open_prs.lookups == []


def test_pr_lookup_failure_refuses(open_prs: _OpenPRs, capsys: pytest.CaptureFixture[str]) -> None:
    open_prs.error = trust.TrustReadError("prs_for_branch org/repo feature/1-a", "HTTP 502")

    err = _refused(["push", "origin", "feature/1-a"], open_prs, capsys)
    assert "cannot be told whether feature/1-a" in err
    assert "HTTP 502" in err


@pytest.mark.parametrize(
    "target",
    [
        _ORIGIN_URL,  # even origin's own URL: only a configured remote is judged
        "https://github.com/org/other.git",
        "git@github.com:org/repo.git",
        "gh:org/repo",
        ".",
    ],
)
def test_push_to_a_url_or_path_refused(
    open_prs: _OpenPRs, capsys: pytest.CaptureFixture[str], target: str
) -> None:
    # A directory named after the URL, as pathlib reads it, changes nothing.
    Path(target.replace("//", "/")).mkdir(parents=True, exist_ok=True)

    err = _refused(["push", target, "HEAD:feature/9-z"], open_prs, capsys)
    assert "name a configured remote" in err
    assert open_prs.lookups == []


@pytest.mark.parametrize(
    "config",
    [
        [("remote.fork.url", "https://github.com/org/other.git")],
        [("remote.fork.url", "/srv/git/repo.git")],
        # A first push URL that is origin's, then another: git pushes to both.
        [
            ("remote.fork.url", _ORIGIN_URL),
            ("remote.fork.pushurl", _ORIGIN_URL),
            ("remote.fork.pushurl", "/srv/git/repo.git"),
        ],
    ],
)
def test_push_to_a_remote_not_only_origins_repository_refused(
    open_prs: _OpenPRs, capsys: pytest.CaptureFixture[str], config: list[tuple[str, str]]
) -> None:
    for key, value in config:
        _git(Path.cwd(), "config", "--add", key, value)

    err = _refused(["push", "fork", "HEAD:feature/9-z"], open_prs, capsys)
    assert "does not push only to origin's GitHub repository" in err
    assert open_prs.lookups == []


def test_push_rewritten_to_origin_by_environment_config_is_judged(
    open_prs: _OpenPRs, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A remote that names a path but that git, through config from the
    # environment, pushes to origin's repository is judged where git pushes.
    _git(Path.cwd(), "remote", "add", "mirror", "/srv/git/repo.git")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{_ORIGIN_URL}.pushInsteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "/srv/git/repo.git")
    open_prs.prs["feature/1-a"] = ("OPEN", "develop")

    err = _refused(["push", "mirror", "feature/1-a"], open_prs, capsys)
    assert "vrg-submit-pr --push" in err
    assert open_prs.lookups == ["feature/1-a"]


def test_push_to_another_remote_of_origins_repository_is_judged(open_prs: _OpenPRs) -> None:
    _git(Path.cwd(), "remote", "add", "upstream", "git@github.com:org/repo.git")

    assert main(["push", "upstream", "HEAD:feature/1-a"]) == 0
    assert open_prs.lookups == ["feature/1-a"]


def test_push_with_origin_off_github_refused(
    open_prs: _OpenPRs, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(Path.cwd(), "remote", "set-url", "origin", "/srv/git/repo.git")

    err = _refused(["push", "origin", "HEAD:feature/1-a"], open_prs, capsys)
    assert "does not push only to origin's GitHub repository" in err


def test_push_with_no_origin_refused(
    open_prs: _OpenPRs, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(Path.cwd(), "remote", "rename", "origin", "github")

    err = _refused(["push", "github", "HEAD:feature/1-a"], open_prs, capsys)
    assert "its destination could not be read" in err


@pytest.mark.parametrize(
    "env",
    [
        "VRG_ALLOW_PUSH",
        "VRG_SKIP_PUSH_GUARD",
        "VRG_GIT_BYPASS",
        "VRG_NO_VERIFY",
        "VERGIL_BYPASS",
        "VRG_RELEASE_LOCK_HOLDER",
    ],
)
def test_no_env_or_flag_bypass(
    open_prs: _OpenPRs,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    env: str,
) -> None:
    open_prs.prs["feature/1-a"] = ("OPEN", "develop")
    monkeypatch.setenv(env, "1")

    for argv in (
        ["push", "origin", "feature/1-a"],
        ["push", "--no-verify", "origin", "feature/1-a"],
        ["push", "-o", "bypass", "origin", "feature/1-a"],
        ["push", "--force-with-lease", "--force-if-includes", "origin", "feature/1-a"],
        ["push", "--atomic", "--porcelain", "origin", "feature/1-a"],
        ["push", "origin", "HEAD:refs/vergil/release-lock"],
    ):
        _refused(argv, open_prs, capsys)


def test_path_push_does_not_use_wrapper() -> None:
    # The path's own push (vrg-submit-pr --push) goes through lib.git, so
    # this refusal never stands in its way; it must never shell out to
    # vrg-git or import the wrapper.
    import ast
    import inspect

    from vergil_tooling.lib import pr_path

    source = inspect.getsource(pr_path)
    tree = ast.parse(source)
    imported = {
        node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    } | {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert not any("vrg_git" in name or name.startswith("vergil_tooling.bin") for name in imported)
    strings = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    assert not any("vrg-git" in s for s in strings[1:])  # the module docstring may name it
    func = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "push_to_open_pr"
    )
    pushes = [
        node
        for node in ast.walk(func)
        if isinstance(node, ast.Call)
        and ast.unparse(node.func) == "git.run"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "push"
    ]
    assert len(pushes) == 1


@pytest.mark.parametrize(
    "argv",
    [["push"], ["push", "--force-with-lease"], ["push", "origin"], ["push", "-u", "-q"]],
)
def test_bare_push_of_branch_with_no_pr_allowed(open_prs: _OpenPRs, argv: list[str]) -> None:
    assert main(argv) == 0
    assert open_prs.pushed == [argv]
    assert open_prs.lookups == ["feature/1-a"]


def test_bare_push_to_open_pr_branch_refused(
    open_prs: _OpenPRs, capsys: pytest.CaptureFixture[str]
) -> None:
    open_prs.prs["feature/1-a"] = ("OPEN", "develop")

    for argv in (["push"], ["push", "--force-with-lease"], ["push", "origin"]):
        err = _refused(argv, open_prs, capsys)
        assert "vrg-submit-pr --push" in err


def test_bare_push_resolves_to_its_upstream(open_prs: _OpenPRs) -> None:
    # A branch tracking another name (push.default=upstream) is judged by
    # the branch it pushes to.
    _git(Path.cwd(), "config", "push.default", "upstream")
    _git(Path.cwd(), "branch", "-q", "--set-upstream-to=origin/develop")

    assert main(["push"]) == 0
    assert open_prs.lookups == ["develop"]


@pytest.mark.parametrize(
    ("setup", "argv", "expected"),
    [
        (("checkout", "-q", "--detach"), ["push"], "detached HEAD"),
        (("checkout", "-q", "--detach"), ["push", "origin", "HEAD"], "detached HEAD"),
        (("branch", "-q", "--unset-upstream"), ["push"], "no push target or upstream"),
        (("config", "remote.origin.push", "refs/heads/*:refs/heads/x/*"), ["push"], "push is set"),
        (
            ("config", "remote.origin.push", "refs/heads/a:refs/heads/b"),
            ["push", "origin", "feature/1-a"],
            "push is set",
        ),
        (("config", "push.default", "matching"), ["push"], "matching"),
        (("remote", "add", "fork", "https://github.com/org/repo.git"), ["push", "fork"], "fork"),
    ],
)
def test_bare_push_unresolvable_destination_refused(
    open_prs: _OpenPRs,
    capsys: pytest.CaptureFixture[str],
    setup: tuple[str, ...],
    argv: list[str],
    expected: str,
) -> None:
    open_prs.pushed.clear()
    _git(Path.cwd(), *setup)

    err = _refused(argv, open_prs, capsys)
    assert expected in err
    assert open_prs.lookups == []


@pytest.mark.parametrize(
    "argv",
    [
        ["push", "origin", ":refs/vergil/release-lock"],
        ["push", "origin", "+:refs/vergil/release-lock"],
        ["push", "--delete", "origin", "refs/vergil/release-lock"],
        ["push", "-d", "origin", "vergil/release-lock"],
        ["push", "origin", ":vergil/release-lock-history"],
    ],
)
def test_lock_ref_delete_refused(
    open_prs: _OpenPRs, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    err = _refused(argv, open_prs, capsys)
    assert "refs/vergil/release-lock" in err
    assert "no bypass" in err


@pytest.mark.parametrize(
    "argv",
    [
        [
            "push",
            "--force-with-lease=refs/vergil/release-lock:",
            "origin",
            "HEAD:refs/vergil/release-lock",
        ],
        ["push", "--force-with-lease=refs/vergil/release-lock:", "origin", "feature/1-a"],
        ["push", "--force-with-lease=vergil/release-lock", "origin", "feature/1-a"],
    ],
)
def test_lock_ref_lease_create_refused(
    open_prs: _OpenPRs, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    err = _refused(argv, open_prs, capsys)
    assert "refs/vergil/release-lock" in err
    assert open_prs.lookups == []


@pytest.mark.parametrize(
    "argv",
    [
        ["push", "origin", "HEAD:refs/vergil/release-lock-arming/12"],
        ["push", "origin", "refs/vergil/release-lock-arming/12"],
        ["push", "origin", "HEAD:refs/vergil/release-lock-history"],
        ["push", "origin", "HEAD:refs/vergil/release-lock"],
        ["push", "origin", "feature/1-a", "HEAD:vergil/release-lock-arming/3"],
    ],
)
def test_arming_ref_write_refused(
    open_prs: _OpenPRs, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    err = _refused(argv, open_prs, capsys)
    assert "only by the tooling" in err
    assert open_prs.lookups == []


@pytest.mark.parametrize(
    "argv",
    [
        ["push", "origin", ":refs/vergil/repo-owner"],
        ["push", "origin", "+:refs/vergil/repo-owner"],
        ["push", "--delete", "origin", "refs/vergil/repo-owner"],
        ["push", "origin", ":refs/vergil/repo-owner-history"],
        ["push", "origin", "HEAD:refs/vergil/repo-owner"],
        ["push", "origin", "HEAD:refs/vergil/repo-owner-history"],
        ["push", "--force-with-lease=refs/vergil/repo-owner:", "origin", "feature/1-a"],
    ],
)
def test_repo_owner_ref_push_refused(
    open_prs: _OpenPRs, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    err = _refused(argv, open_prs, capsys)
    assert "refs/vergil/repo-owner" in err
    assert "only by the tooling" in err
    assert open_prs.lookups == []


@pytest.mark.parametrize(
    "argv",
    [
        ["push", "origin", ":refs/vergil/*"],
        ["push", "origin", ":refs/vergil/repo-owner*"],
    ],
)
def test_repo_owner_wildcard_push_refused(
    open_prs: _OpenPRs, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    # The refspec parser refuses a wildcard it cannot judge, so the push is refused.
    err = _refused(argv, open_prs, capsys)
    assert "is refused" in err
    assert open_prs.lookups == []


@pytest.mark.parametrize(
    ("name", "refused"),
    [
        ("refs/vergil/repo-owner", True),
        ("refs/vergil/repo-owner-history", True),
        ("refs/vergil/repo-owner*", True),
        ("refs/vergil/*", True),
        ("refs/*", True),
        ("*", True),
        ("refs/vergil/release-lock*", False),
        ("refs/heads/*", False),
        ("feature/1-a", False),
    ],
)
def test_owner_refusal_judges_a_glob_by_its_head(name: str, refused: bool) -> None:
    assert (vrg_git._owner_refusal([name]) is not None) is refused


def test_lock_ref_refused_to_a_local_target_too(
    open_prs: _OpenPRs, capsys: pytest.CaptureFixture[str]
) -> None:
    _refused(["push", ".", "HEAD:refs/vergil/release-lock"], open_prs, capsys)


def test_bare_push_resolving_to_a_lock_ref_refused(
    open_prs: _OpenPRs, capsys: pytest.CaptureFixture[str]
) -> None:
    # A branch whose upstream is a lock ref, fetched under a custom refspec:
    # the push goes to the upstream's own ref, and is refused.
    here = Path.cwd()
    _git(here, "config", "--add", "remote.origin.fetch", "+refs/vergil/*:refs/remotes/origin/v/*")
    _git(here, "update-ref", "refs/remotes/origin/v/release-lock", "HEAD")
    _git(here, "config", "push.default", "upstream")
    _git(here, "config", "branch.feature/1-a.merge", "refs/vergil/release-lock")

    err = _refused(["push"], open_prs, capsys)
    assert "only by the tooling" in err
    assert open_prs.lookups == []


def test_bare_push_resolving_to_an_owner_ref_refused(
    open_prs: _OpenPRs, capsys: pytest.CaptureFixture[str]
) -> None:
    # A branch whose upstream is an ownership ref: the push goes to that ref, and is refused.
    here = Path.cwd()
    _git(here, "config", "--add", "remote.origin.fetch", "+refs/vergil/*:refs/remotes/origin/v/*")
    _git(here, "update-ref", "refs/remotes/origin/v/repo-owner", "HEAD")
    _git(here, "config", "push.default", "upstream")
    _git(here, "config", "branch.feature/1-a.merge", "refs/vergil/repo-owner")

    err = _refused(["push"], open_prs, capsys)
    assert "refs/vergil/repo-owner" in err
    assert "only by the tooling" in err
    assert open_prs.lookups == []


def test_bare_push_falls_back_to_its_upstream(open_prs: _OpenPRs) -> None:
    # push.default=simple cannot resolve a push to an upstream of another
    # name, so the push is judged by the upstream.
    _git(Path.cwd(), "branch", "-q", "--set-upstream-to=origin/develop")

    assert main(["push"]) == 0
    assert open_prs.lookups == ["develop"]


def test_bare_push_of_an_unborn_branch_refused(
    open_prs: _OpenPRs, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(Path.cwd(), "checkout", "-q", "--orphan", "feature/3-c")

    err = _refused(["push"], open_prs, capsys)
    assert "push target of feature/3-c cannot be read" in err


def test_rebase_normal_allowed() -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value.returncode = 0
        rc = main(["rebase", "main"])
    assert rc == 0


# -- local rewrites on unfrozen feature branches (#4217) ----------------------
#
# vrg-git protects origin, not the local checkout: reset, clean, a pathspec
# checkout and rebase -i --autosquash run on a feature branch that is neither
# protected nor frozen, and are refused (failing closed) everywhere else. These
# tests run real git in a throwaway repo, so each allowed case proves git really
# ran and each refused case proves the work is still there.

_REAL_RUN = subprocess.run


def _git(repo: Path, *args: str) -> str:
    return _REAL_RUN(
        ("git", *args), cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def rewrite_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repo on ``feature/1-x``: ``develop`` plus two feature commits.

    ``develop`` has two commits too, so a reset on it would visibly move it.
    The working tree carries a modified ``README.md`` and an untracked file.
    """
    (tmp_path / "gitconfig").write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "develop")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "Test")
    for name in ("README.md", "second.txt"):
        (repo / name).write_text(f"{name}\n")
        _git(repo, "add", name)
        _git(repo, "commit", "-q", "-m", f"develop: {name}")
    _git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    _git(repo, "checkout", "-q", "-b", "feature/1-x")
    for name in ("a.txt", "b.txt"):
        (repo / name).write_text(f"{name}\n")
        _git(repo, "add", name)
        _git(repo, "commit", "-q", "-m", f"feat: {name}")
    (repo / "README.md").write_text("local edit\n")
    (repo / "untracked.txt").write_text("untracked\n")
    # The state file is local bookkeeping, never part of the tree.
    (repo / ".git" / "info" / "exclude").write_text(".vergil/\n")
    monkeypatch.chdir(repo)
    return repo


def _record_ready(repo: Path) -> None:
    """Write a reported-ready (frozen) PR-workflow state for ``feature/1-x``."""
    head = _git(repo, "rev-parse", "HEAD")
    state = engine.init_state(
        issues=["1"],
        branch="feature/1-x",
        base="origin/develop",
        head_sha=head,
        base_sha=_git(repo, "rev-parse", "develop"),
        now="2026-11-11T00:00:00Z",
    )
    state = engine.apply_report_ready(
        state,
        title="t",
        summary="s",
        notes="n",
        linkage="Ref",
        head_sha=head,
        now="2026-11-11T01:00:00Z",
    )
    LocalFileTransport(repo).write(state)


def _snapshot(repo: Path) -> tuple[str, str, str, bool]:
    """HEAD, its branch, README.md's content and whether the untracked file exists."""
    return (
        _git(repo, "rev-parse", "HEAD"),
        _git(repo, "rev-parse", "--abbrev-ref", "HEAD"),
        (repo / "README.md").read_text(),
        (repo / "untracked.txt").exists(),
    )


# Each local rewrite, with a check that it really ran.
_REWRITES = [
    pytest.param(
        ["reset", "--hard", "develop"],
        lambda repo: _git(repo, "rev-parse", "HEAD") == _git(repo, "rev-parse", "develop"),
        id="reset",
    ),
    pytest.param(
        ["clean", "-fd"],
        lambda repo: not (repo / "untracked.txt").exists(),
        id="clean",
    ),
    pytest.param(
        ["checkout", "--", "."],
        lambda repo: (repo / "README.md").read_text() == "README.md\n",
        id="checkout-dashdash-dot",
    ),
    pytest.param(
        ["checkout", "."],
        lambda repo: (repo / "README.md").read_text() == "README.md\n",
        id="checkout-dot",
    ),
]


_REWRITE_ARGVS = [pytest.param(p.values[0], id=p.id) for p in _REWRITES]


# Plan Task 1a: test_reset_allowed_on_feature_branch and its clean / checkout
# siblings.
@pytest.mark.parametrize(("argv", "ran"), _REWRITES)
def test_rewrite_allowed_on_feature_branch(rewrite_repo: Path, argv: list[str], ran: Any) -> None:
    assert main(argv) == 0
    assert ran(rewrite_repo)


# Plan Task 1a: test_reset_refused_on_protected_branch and its siblings.
@pytest.mark.parametrize("argv", _REWRITE_ARGVS)
@pytest.mark.parametrize("branch", ["develop", "main", "release/1.2"])
def test_rewrite_refused_on_protected_branch(
    rewrite_repo: Path, capsys: pytest.CaptureFixture[str], branch: str, argv: list[str]
) -> None:
    if branch != "develop":
        _git(rewrite_repo, "branch", branch, "feature/1-x")
    _git(rewrite_repo, "checkout", "-q", branch)
    before = _snapshot(rewrite_repo)
    assert main(argv) == 1
    err = capsys.readouterr().err
    assert f"refused on protected branch {branch}" in err
    assert _snapshot(rewrite_repo) == before


# Plan Task 1a: test_reset_refused_on_frozen_branch and its siblings.
@pytest.mark.parametrize("argv", _REWRITE_ARGVS)
def test_rewrite_refused_on_frozen_branch(
    rewrite_repo: Path, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    _record_ready(rewrite_repo)
    before = _snapshot(rewrite_repo)
    assert main(argv) == 1
    err = capsys.readouterr().err
    # freeze.check_worktree's own message, as vrg-commit and the push path give it.
    assert "vrg: refusing to rewrite this branch" in err
    assert "FROZEN" in err
    assert "vrg-pr-workflow unfreeze" in err
    assert _snapshot(rewrite_repo) == before


def test_rewrite_allowed_after_unfreeze(rewrite_repo: Path) -> None:
    # A state that is not ready (implementing) does not freeze the branch.
    _record_ready(rewrite_repo)
    transport = LocalFileTransport(rewrite_repo)
    state = transport.read()
    assert state is not None
    transport.write(engine.apply_unfreeze(state, now="2026-11-11T02:00:00Z"))
    assert main(["reset", "--hard", "develop"]) == 0


@pytest.mark.parametrize(
    "argv",
    [
        ["reset", "--hard", "develop"],
        ["clean", "-fd"],
        ["checkout", "--", "."],
        ["rebase", "-i", "--autosquash", "develop"],
    ],
)
def test_reset_refused_on_unreadable_state(
    rewrite_repo: Path, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    state_file = rewrite_repo / ".vergil" / "pr-workflow.json"
    state_file.parent.mkdir()
    state_file.write_text("{not json")
    before = _snapshot(rewrite_repo)
    assert main(argv) == 1
    err = capsys.readouterr().err
    assert "could not read PR-workflow state (" in err
    assert "fails closed" in err
    assert str(state_file) in err
    assert "vrg-pr-workflow report-ready" in err
    assert _snapshot(rewrite_repo) == before


def test_rewrite_refused_on_detached_head(
    rewrite_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(rewrite_repo, "checkout", "-q", "--detach")
    before = _snapshot(rewrite_repo)
    assert main(["reset", "--hard", "develop"]) == 1
    assert "HEAD is not on a branch" in capsys.readouterr().err
    assert _snapshot(rewrite_repo) == before


def _start_conflicting_rebase(repo: Path, branch: str) -> None:
    """Leave *branch* mid-rebase onto a branch that conflicts with it on README.md."""
    _git(repo, "checkout", "-q", "--", "README.md")
    _git(repo, "checkout", "-q", "-b", "conflict/0-c", "develop")
    (repo / "README.md").write_text("theirs\n")
    _git(repo, "commit", "-q", "-am", "theirs")
    _git(repo, "checkout", "-q", *branch.split())
    (repo / "README.md").write_text("ours\n")
    _git(repo, "commit", "-q", "-am", "ours")
    rebase = _REAL_RUN(
        ("git", "rebase", "conflict/0-c"), cwd=repo, capture_output=True, text=True, check=False
    )
    assert rebase.returncode != 0  # stopped on the conflict, HEAD detached
    assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"


def test_rewrite_mid_rebase_of_detached_head_refused(
    rewrite_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A rebase started on a detached HEAD updates no branch: still refused.
    _start_conflicting_rebase(rewrite_repo, "--detach develop")
    assert main(["checkout", "--", "README.md"]) == 1
    assert "HEAD is not on a branch" in capsys.readouterr().err


def _fake_git(results: dict[tuple[str, ...], subprocess.CompletedProcess[str]]) -> Any:
    """A ``subprocess.run`` stand-in answering by the git argv prefix."""

    def _run(cmd: Any, *_args: Any, **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        for prefix, result in results.items():
            if tuple(cmd[: len(prefix)]) == prefix:
                return result
        raise AssertionError(f"unexpected command {cmd}")

    return _run


def _done(returncode: int, stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


def test_rewrite_target_branch_unresolvable_git_path_is_none() -> None:
    fake = _fake_git(
        {
            ("git", "symbolic-ref"): _done(1),
            ("git", "rev-parse", "--git-path"): _done(128),
        }
    )
    with patch("vergil_tooling.bin.vrg_git.subprocess.run", fake):
        assert _rewrite_target_branch() is None


def test_rewrite_target_branch_unreadable_head_name_is_none(tmp_path: Path) -> None:
    # A head-name that exists but cannot be read is an unknown, never a pass.
    unreadable = tmp_path / "head-name"
    unreadable.mkdir()
    fake = _fake_git(
        {
            ("git", "symbolic-ref"): _done(1),
            ("git", "rev-parse", "--git-path"): _done(0, f"{unreadable}\n"),
        }
    )
    with patch("vergil_tooling.bin.vrg_git.subprocess.run", fake):
        assert _rewrite_target_branch() is None


def test_rewrite_refused_when_worktree_root_unresolvable(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        patch("vergil_tooling.bin.vrg_git._rewrite_target_branch", return_value="feature/1-x"),
        patch("vergil_tooling.bin.vrg_git._current_worktree_root", return_value=None),
        patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
    ):
        assert main(["reset", "--hard"]) == 1
    assert "freeze cannot be checked" in capsys.readouterr().err
    mock_run.assert_not_called()


def test_single_checkout_argument_without_remote_refs_is_a_path() -> None:
    # When the remote-tracking refs cannot be listed, a name that is not a
    # commit is read as a path: the local-rewrite check then applies.
    fake = _fake_git(
        {
            ("git", "rev-parse", "--verify"): _done(1),
            ("git", "for-each-ref"): _done(128),
        }
    )
    with patch("vergil_tooling.bin.vrg_git.subprocess.run", fake):
        assert _checkout_has_pathspec(["feature/9-x"]) is True


def test_rewrite_mid_rebase_of_protected_branch_refused(
    rewrite_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # HEAD is detached while develop is rebased; the rebase updates develop when
    # it finishes, so a rewrite here is a rewrite of develop.
    _start_conflicting_rebase(rewrite_repo, "develop")
    assert main(["checkout", "--", "README.md"]) == 1
    assert "refused on protected branch develop" in capsys.readouterr().err


def test_rewrite_mid_rebase_of_feature_branch_allowed(rewrite_repo: Path) -> None:
    _start_conflicting_rebase(rewrite_repo, "feature/1-x")
    assert main(["checkout", "--theirs", "--", "README.md"]) == 0
    assert (rewrite_repo / "README.md").read_text() == "ours\n"


def test_branch_switch_is_not_a_rewrite_on_frozen_branch(rewrite_repo: Path) -> None:
    # Switching branches carries local changes over and discards nothing.
    _record_ready(rewrite_repo)
    _git(rewrite_repo, "checkout", "-q", "--", "README.md")
    assert main(["checkout", "develop"]) == 0
    assert _git(rewrite_repo, "rev-parse", "--abbrev-ref", "HEAD") == "develop"


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["."], True),
        (["*"], True),
        (["src/"], True),
        (["README.md"], True),
        (["--", "README.md"], True),
        (["--"], True),
        (["develop", "README.md"], True),
        (["develop", "--", "README.md"], True),
        (["-p"], True),
        (["--patch"], True),
        (["-fp"], True),
        (["--pathspec-from-file=list.txt"], True),
        (["--pathspec-from-file", "list.txt"], True),
        (["develop"], False),
        (["HEAD~1"], False),
        (["feature/9-remote-only"], False),
        (["-"], False),
        (["-f", "develop"], False),
        ([], False),
        (["-b", "feature/2-y"], False),
        (["-b", "feature/2-y", "develop"], False),
        (["-qb", "feature/2-y", "develop"], False),
        (["-bfeature/2-y", "develop"], False),
        (["--orphan", "feature/2-y"], False),
        (["--conflict", "merge", "develop"], False),
    ],
)
def test_checkout_has_pathspec(rewrite_repo: Path, args: list[str], expected: bool) -> None:
    # A branch that exists only on the remote: `checkout <name>` creates it.
    _git(rewrite_repo, "update-ref", "refs/remotes/origin/feature/9-remote-only", "develop")
    assert _checkout_has_pathspec(args) is expected


# -- rebase -i only with --autosquash (#4217) ---------------------------------


def _fixup_branch(repo: Path) -> str:
    """Add a ``fixup!`` commit for a.txt's commit; return that commit's subject."""
    (repo / "a.txt").write_text("a.txt fixed\n")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "--fixup", "HEAD~1")
    _git(repo, "checkout", "-q", "--", "README.md")
    return "feat: a.txt"


class _ForwardSpy:
    """Record the env git is run with for the forwarded command; run everything."""

    def __init__(self, forwarded: list[str]) -> None:
        self.forwarded = forwarded
        self.env: dict[str, str] | None = None

    def __call__(self, cmd: Any, *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        if list(cmd) == self.forwarded:
            self.env = kwargs.get("env")
        return _REAL_RUN(cmd, *args, **kwargs)


def test_rebase_interactive_allowed_only_with_autosquash(
    rewrite_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _fixup_branch(rewrite_repo)
    before = _git(rewrite_repo, "rev-parse", "HEAD")

    # Without --autosquash: refused before git runs.
    assert main(["rebase", "-i", "origin/develop"]) == 1
    assert "--autosquash" in capsys.readouterr().err
    assert _git(rewrite_repo, "rev-parse", "HEAD") == before

    argv = ["rebase", "-i", "--autosquash", "origin/develop"]
    spy = _ForwardSpy(["git", *argv])
    with patch("vergil_tooling.bin.vrg_git.subprocess.run", spy):
        assert main(argv) == 0
    assert spy.env is not None
    assert spy.env["GIT_SEQUENCE_EDITOR"] == "true"
    assert spy.env["GIT_EDITOR"] == "true"
    # The fixup folded into its target: two commits on develop, no fixup!.
    subjects = _git(rewrite_repo, "log", "--format=%s", "develop..HEAD").splitlines()
    assert subjects == ["feat: b.txt", "feat: a.txt"]
    assert (rewrite_repo / "a.txt").read_text() == "a.txt fixed\n"


@pytest.mark.parametrize(
    "args",
    [
        ["-i"],
        ["--interactive"],
        ["--interact"],
        ["--inter=x"],
        ["-ri"],
        ["-ir", "develop"],
        ["-i", "--autosquash", "--no-autosquash"],
        ["-i", "--autosquash", "--no-autosq"],
        ["-i", "--autosq"],
        ["-i", "--onto", "--autosquash", "develop"],
    ],
)
def test_rebase_interactive_without_autosquash_refused(
    args: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        assert main(["rebase", *args]) == 1
    assert "denied without --autosquash" in capsys.readouterr().err
    mock_run.assert_not_called()


@pytest.mark.parametrize(
    ("args", "interactive", "autosquash"),
    [
        (["develop"], False, False),
        (["--autosquash", "develop"], False, True),
        (["-i", "--autosquash", "develop"], True, True),
        (["--interactive", "--autosquash", "develop"], True, True),
        (["--no-autosquash", "--autosquash", "-i"], True, True),
        (["-x", "-i", "develop"], False, False),
        (["--exec", "-i", "develop"], False, False),
        (["-xmake", "develop"], False, False),
        (["-Si", "develop"], False, False),
        (["-r", "develop"], False, False),
        (["--root"], False, False),
        (["-i", "--autosquash", "--", "develop"], True, True),
    ],
)
def test_rebase_flag_parsing(args: list[str], interactive: bool, autosquash: bool) -> None:
    # An option's value is never read as a flag, and short clusters split.
    assert _rebase_is_interactive(args) is interactive
    assert _rebase_has_autosquash(args) is autosquash


def test_rebase_autosquash_refused_on_frozen_branch(
    rewrite_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _fixup_branch(rewrite_repo)
    _record_ready(rewrite_repo)
    before = _git(rewrite_repo, "rev-parse", "HEAD")
    assert main(["rebase", "-i", "--autosquash", "origin/develop"]) == 1
    err = capsys.readouterr().err
    assert "vrg: refusing to rewrite this branch" in err
    assert "FROZEN" in err
    assert _git(rewrite_repo, "rev-parse", "HEAD") == before


@pytest.mark.parametrize(
    "argv",
    [
        ["rebase", "-i", "--autosquash", "origin/develop", "develop"],
        ["rebase", "-i", "--autosquash", "--onto", "develop", "origin/develop", "develop"],
        ["rebase", "-i", "--autosquash", "--root", "develop"],
        ["rebase", "-i", "--autosquash", "--onto", "feature/1-x", "--root", "develop"],
        ["rebase", "-i", "--autosquash", "--ro", "develop"],
    ],
)
def test_rebase_autosquash_of_another_branch_refused(
    rewrite_repo: Path, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    # Naming a <branch> would rewrite it (here protected develop) while the
    # checks look only at the current, unprotected feature branch.
    _git(rewrite_repo, "checkout", "-q", "--", "README.md")
    develop_before = _git(rewrite_repo, "rev-parse", "develop")
    assert main(argv) == 1
    assert "takes only <base>" in capsys.readouterr().err
    assert _git(rewrite_repo, "rev-parse", "develop") == develop_before
    assert _git(rewrite_repo, "rev-parse", "--abbrev-ref", "HEAD") == "feature/1-x"


@pytest.mark.parametrize(
    ("args", "names_branch"),
    [
        (["-i", "--autosquash", "origin/develop"], False),
        (["-i", "--autosquash", "--root"], False),
        (["-i", "--autosquash", "--onto", "x", "origin/develop"], False),
        (["-i", "--autosquash", "origin/develop", "develop"], True),
        (["-i", "--autosquash", "--root", "develop"], True),
        (["-i", "--autosquash", "--roo", "develop"], True),
        (["-i", "--autosquash", "--reapply-cherry-picks", "origin/develop"], False),
    ],
)
def test_rebase_names_branch(args: list[str], names_branch: bool) -> None:
    assert _rebase_names_branch(args) is names_branch


def test_plain_rebase_is_not_a_local_rewrite(rewrite_repo: Path) -> None:
    # A non-interactive rebase keeps its existing policy (no freeze check here).
    with patch("vergil_tooling.bin.vrg_git.freeze.check_worktree") as check:
        assert _check_local_rewrite("rebase", ["origin/develop"]) is None
    check.assert_not_called()


def test_help_says_vrg_git_protects_origin(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--help"]) == 0
    out = capsys.readouterr().out
    assert "protects origin, not the local checkout" in out
    assert "rebase -i\n    only with --autosquash" in out


# -- subprocess passthrough ----------------------------------------------------


def test_subprocess_uses_shell_false() -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value.returncode = 0
        main(["status"])
    _, kwargs = mock_run.call_args
    assert kwargs.get("shell") is not True


def test_returns_subprocess_exit_code() -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value.returncode = 128
        rc = main(["status"])
    assert rc == 128


# -- remote token injection ---------------------------------------------------


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["https://github.com/myorg/myrepo.git", "/dest"], "myorg"),
        (["https://github.com/myorg/myrepo"], "myorg"),
        (["git@github.com:myorg/myrepo.git"], "myorg"),
        (["--depth", "1", "https://github.com/myorg/myrepo.git"], "myorg"),
        (["/local/path", "/dest"], None),
        (["https://gitlab.com/myorg/myrepo.git"], None),
        # #4088: the forms the shared github_remote_repo parser adds.
        (["http://github.com/myorg/myrepo.git"], "myorg"),
        (["https://x-access-token:secret@github.com/myorg/myrepo.git"], "myorg"),
        (["HTTPS://GitHub.COM/MyOrg/MyRepo"], "MyOrg"),
        (["ssh://git@github.com/myorg/myrepo.git"], "myorg"),
        (["ssh://git@github.com:22/myorg/myrepo.git"], "myorg"),
        (["git+ssh://git@github.com/myorg/myrepo.git"], "myorg"),
        (["git://github.com/myorg/myrepo.git"], "myorg"),
        (["github.com:myorg/myrepo.git"], "myorg"),
        (["deploy@github.com:myorg/myrepo.git"], "myorg"),
        (["git@github.com:/myorg/myrepo.git"], "myorg"),
        # #4088: the forms it refuses, including two the old prefix regex took.
        (["https://github.com/myorg/myrepo/tree/main"], None),
        (["https://github.com/myorg/"], None),
        (["https://github.com/myorg"], None),
        (["https://github.com.evil.example/myorg/myrepo.git"], None),
        (["https://evil.example#@github.com/myorg/myrepo.git"], None),
        (["ftp://github.com/myorg/myrepo.git"], None),
        # The first arg naming a github.com repo wins; a refused one is skipped.
        (["https://github.com/myorg/myrepo/tree/main", "git@github.com:other/r.git"], "other"),
    ],
)
def test_org_from_clone_url(args: list[str], expected: str | None) -> None:
    assert _org_from_clone_url(args) == expected


class TestRemoteTokenInjection:
    @pytest.mark.parametrize("subcmd", ["push", "pull", "fetch", "ls-remote", "clone"])
    def test_injects_token_for_remote_commands(self, subcmd: str) -> None:
        with (
            patch(
                "vergil_tooling.bin.vrg_git.github.get_installation_token",
                return_value="ghs_token_123",
            ),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(
                args=["git", subcmd], returncode=0, stdout="", stderr=""
            )
            rc = main([subcmd, "origin", "main"])
        assert rc == 0
        _, kwargs = mock_run.call_args
        env = kwargs["env"]
        assert env["GIT_CONFIG_COUNT"] == "1"
        assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraHeader"
        assert "Authorization: Basic" in env["GIT_CONFIG_VALUE_0"]

    def test_clone_derives_org_from_url_for_token(self) -> None:
        # clone runs outside any repo, so the org must come from the URL, not a remote.
        with (
            patch(
                "vergil_tooling.bin.vrg_git.github.get_installation_token",
                return_value="ghs_token_123",
            ) as mock_token,
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(
                args=["git", "clone"], returncode=0, stdout="", stderr=""
            )
            main(["clone", "https://github.com/myorg/myrepo.git", "/dest"])
        mock_token.assert_called_once_with("myorg")

    @pytest.mark.parametrize("subcmd", ["status", "log", "diff", "add", "branch"])
    def test_no_injection_for_local_commands(self, subcmd: str) -> None:
        with (
            patch(
                "vergil_tooling.bin.vrg_git.github.get_installation_token",
                return_value="ghs_token_123",
            ),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            mock_run.return_value.returncode = 0
            main([subcmd])
        _, kwargs = mock_run.call_args
        assert "env" not in kwargs or kwargs.get("env") is None

    def test_no_injection_when_no_app_token(self) -> None:
        with (
            patch(
                "vergil_tooling.bin.vrg_git.github.get_installation_token",
                return_value=None,
            ),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(
                args=["git", "push"], returncode=0, stdout="", stderr=""
            )
            main(["push", "origin", "main"])
        _, kwargs = mock_run.call_args
        assert "env" not in kwargs or kwargs.get("env") is None

    def test_token_encodes_as_basic_auth(self) -> None:
        import base64

        with (
            patch(
                "vergil_tooling.bin.vrg_git.github.get_installation_token",
                return_value="ghs_test_token",
            ),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(
                args=["git", "push"], returncode=0, stdout="", stderr=""
            )
            main(["push", "origin", "main"])
        _, kwargs = mock_run.call_args
        header_value = kwargs["env"]["GIT_CONFIG_VALUE_0"]
        expected = base64.b64encode(b"x-access-token:ghs_test_token").decode()
        assert expected in header_value


# -- push workflow error detection --------------------------------------------


class TestPushWorkflowErrorDetection:
    """vrg-git push fails loudly on a workflow-permission refusal (#5176).

    Every in-scope installation grants the user App ``workflows: write``
    (vergil-project/.github#1415), so a refusal means an installation has not
    accepted that permission: a failure to fix, never an expected hand-off.
    """

    _WORKFLOW_ERR = (
        "refusing to allow a GitHub App to create or update workflow "
        "`.github/workflows/ci.yml` without `workflows` permission"
    )

    def _refused_push(self, *argv: str, returncode: int = 1) -> int:
        with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(
                args=["git", "push"],
                returncode=returncode,
                stdout="",
                stderr=self._WORKFLOW_ERR,
            )
            return main(["push", *argv])

    def test_workflow_refusal_fails_naming_the_missing_grant(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        rc = self._refused_push("origin", "feature/x")
        assert rc == 1
        err = capsys.readouterr().err
        assert "vrg-git: error:" in err
        assert "`workflows: write`" in err
        assert "installation" in err
        assert "the human must accept" in err
        assert "not an expected hand-off" in err
        # The old "expected, proceed to report-ready" framing is gone.
        assert "EXPECTED" not in err
        assert "warning" not in err.lower()
        assert "PROCEED" not in err
        assert "report-ready" not in err

    def test_workflow_refusal_gives_no_stale_branch_diagnosis(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # The stale-branch diagnosis only made sense while a refusal could be
        # expected; it is gone with that path (#5176).
        rc = self._refused_push("-u", "origin", "HEAD")
        assert rc == 1
        err = capsys.readouterr().err
        assert "STALE" not in err
        assert "rebase" not in err
        assert "could not check the branch's own diff" not in err

    def test_workflow_refusal_shows_original_stderr(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        self._refused_push("origin", "feature/x")
        assert "refusing to allow" in capsys.readouterr().err

    def test_workflow_refusal_keeps_its_returncode(self) -> None:
        assert self._refused_push("origin", "feature/x", returncode=128) == 128

    def test_non_workflow_push_error_passes_through(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # A push failure that is NOT a workflow-permission refusal keeps its
        # original non-zero returncode and adds no workflow message.
        with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(
                args=["git", "push"],
                returncode=1,
                stdout="",
                stderr="fatal: remote rejected\n",
            )
            rc = main(["push", "origin", "feature/x"])
        assert rc == 1
        err = capsys.readouterr().err
        assert "fatal: remote rejected" in err
        assert "warning" not in err.lower()
        assert "workflows: write" not in err

    def test_successful_push_unchanged(self) -> None:
        with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(
                args=["git", "push"],
                returncode=0,
                stdout="Everything up-to-date\n",
                stderr="",
            )
            rc = main(["push", "origin", "feature/x"])
        assert rc == 0


# -- transient network retry (#2835) ------------------------------------------


class TestNetworkRetry:
    """vrg-git retries transient GitHub failures on network ops (#2835)."""

    _PUBLICKEY = "git@github.com: Permission denied (publickey).\n"
    _TRANSPORT = "fatal: Could not read from remote repository.\n"

    @staticmethod
    def _fail(stderr: str) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=["git"], returncode=128, stdout="", stderr=stderr)

    @staticmethod
    def _ok() -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=["git"], returncode=0, stdout="", stderr="")

    def test_fetch_retries_transient_then_succeeds(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with (
            patch("vergil_tooling.bin.vrg_git.github.get_installation_token", return_value=None),
            patch(
                "vergil_tooling.bin.vrg_git.subprocess.run",
                side_effect=[self._fail(self._TRANSPORT), self._ok()],
            ) as mock_run,
            patch("vergil_tooling.bin.vrg_git.time.sleep") as mock_sleep,
        ):
            rc = main(["fetch", "origin", "develop"])
        assert rc == 0
        assert mock_run.call_count == 2
        assert mock_sleep.call_count == 1
        assert "retrying" in capsys.readouterr().err

    def test_push_retries_transient_then_succeeds(self, capsys: pytest.CaptureFixture[str]) -> None:
        with (
            patch("vergil_tooling.bin.vrg_git.github.get_installation_token", return_value=None),
            # Skip the pre-push freeze lookup so it does not consume a side_effect.
            patch("vergil_tooling.bin.vrg_git._current_worktree_root", return_value=None),
            patch(
                "vergil_tooling.bin.vrg_git.subprocess.run",
                side_effect=[self._fail(self._PUBLICKEY), self._fail(self._PUBLICKEY), self._ok()],
            ) as mock_run,
            patch("vergil_tooling.bin.vrg_git.time.sleep") as mock_sleep,
        ):
            rc = main(["push", "origin", "feature/x"])
        assert rc == 0
        assert mock_run.call_count == 3
        assert mock_sleep.call_count == 2

    def test_persistent_transient_fails_after_max_and_surfaces_stderr(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with (
            patch("vergil_tooling.bin.vrg_git.github.get_installation_token", return_value=None),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
            patch("vergil_tooling.bin.vrg_git.time.sleep") as mock_sleep,
        ):
            mock_run.return_value = self._fail(self._TRANSPORT)
            rc = main(["fetch", "origin", "develop"])
        assert rc == 128
        assert mock_run.call_count == retry.MAX_RETRIES + 1
        assert mock_sleep.call_count == retry.MAX_RETRIES
        # The real error still surfaces after the loud retries — no masking.
        assert "Could not read from remote" in capsys.readouterr().err

    def test_publickey_retried_loudly_then_hard_fails(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with (
            patch("vergil_tooling.bin.vrg_git.github.get_installation_token", return_value=None),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
            patch("vergil_tooling.bin.vrg_git.time.sleep"),
        ):
            mock_run.return_value = self._fail(self._PUBLICKEY)
            rc = main(["push", "origin", "feature/x"])
        assert rc == 128
        err = capsys.readouterr().err
        # Announced on every retry (loud), and the real error is never hidden.
        assert err.lower().count("retrying") == retry.MAX_RETRIES
        assert "Permission denied (publickey)" in err

    def test_non_transient_network_error_not_retried(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with (
            patch("vergil_tooling.bin.vrg_git.github.get_installation_token", return_value=None),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
            patch("vergil_tooling.bin.vrg_git.time.sleep") as mock_sleep,
        ):
            mock_run.return_value = self._fail("fatal: repository not found\n")
            rc = main(["fetch", "origin", "develop"])
        assert rc == 128
        assert mock_run.call_count == 1
        mock_sleep.assert_not_called()


class TestFetchRefLockRaceRaw:
    """vrg-git's raw fetch retries a ref-lock race under its own budget (#5431)."""

    _NEW = "008583f35026556afdb9f1468b7eda56d187e6f9"
    _OLD = "3111ea2754d0e73fba8aaee3ddd771f07a9f7b89"
    _LOCK = (
        f"error: cannot lock ref 'refs/remotes/origin/gh-pages': is at {_NEW} but expected {_OLD}\n"
        " ! 3111ea27..008583f3  gh-pages   -> origin/gh-pages  (unable to update local ref)\n"
    )
    _TRANSPORT = "fatal: Could not read from remote repository.\n"

    @staticmethod
    def _lock_fail() -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=["git"], returncode=1, stdout="", stderr=TestFetchRefLockRaceRaw._LOCK
        )

    @staticmethod
    def _ok() -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=["git"], returncode=0, stdout="", stderr="")

    def test_lock_race_that_clears_on_retry_succeeds(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with (
            patch("vergil_tooling.bin.vrg_git.github.get_installation_token", return_value=None),
            patch(
                "vergil_tooling.bin.vrg_git.subprocess.run",
                side_effect=[self._lock_fail(), self._ok()],
            ) as mock_run,
            patch("vergil_tooling.bin.vrg_git.time.sleep") as mock_sleep,
        ):
            rc = main(["fetch", "--tags", "--force", "origin"])
        assert rc == 0
        assert mock_run.call_count == 2
        assert mock_sleep.call_count == 1
        err = capsys.readouterr().err
        assert "ref-lock race" in err
        assert "attempt 1/" in err

    def test_lock_race_that_persists_returns_the_last_failing_result(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with (
            patch("vergil_tooling.bin.vrg_git.github.get_installation_token", return_value=None),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
            patch("vergil_tooling.bin.vrg_git.time.sleep") as mock_sleep,
        ):
            mock_run.return_value = self._lock_fail()
            rc = main(["fetch", "--tags", "--force", "origin"])
        assert rc == 1
        assert mock_run.call_count == vrg_git.LOCK_RACE_RETRIES + 1
        assert mock_sleep.call_count == vrg_git.LOCK_RACE_RETRIES
        # The real error still surfaces after the loud retries, never hidden.
        assert "cannot lock ref" in capsys.readouterr().err

    def test_non_matching_fetch_failure_returns_first_result(self) -> None:
        failure = subprocess.CompletedProcess(
            args=["git"], returncode=1, stdout="", stderr="fatal: couldn't find remote ref nope\n"
        )
        with (
            patch("vergil_tooling.bin.vrg_git.github.get_installation_token", return_value=None),
            patch("vergil_tooling.bin.vrg_git.subprocess.run", return_value=failure) as mock_run,
            patch("vergil_tooling.bin.vrg_git.time.sleep") as mock_sleep,
        ):
            rc = main(["fetch", "origin", "nope"])
        assert rc == 1
        assert mock_run.call_count == 1
        mock_sleep.assert_not_called()

    def test_lock_race_budget_is_independent_of_network_budget(self) -> None:
        transient = subprocess.CompletedProcess(
            args=["git"], returncode=128, stdout="", stderr=self._TRANSPORT
        )
        with (
            patch("vergil_tooling.bin.vrg_git.github.get_installation_token", return_value=None),
            patch(
                "vergil_tooling.bin.vrg_git.subprocess.run",
                side_effect=[self._lock_fail(), transient, self._ok()],
            ) as mock_run,
            patch("vergil_tooling.bin.vrg_git.time.sleep") as mock_sleep,
        ):
            rc = main(["fetch", "origin", "develop"])
        assert rc == 0
        assert mock_run.call_count == 3
        assert mock_sleep.call_count == 2

    def test_fetch_env_pins_locale(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("LC_ALL", raising=False)
        with (
            patch("vergil_tooling.bin.vrg_git.github.get_installation_token", return_value=None),
            patch("vergil_tooling.bin.vrg_git.subprocess.run", return_value=self._ok()) as mock_run,
        ):
            main(["fetch", "origin", "develop"])
        assert mock_run.call_args.kwargs["env"]["LC_ALL"] == "C"


# -- worktree convention -------------------------------------------------------


class TestParseBranchTarget:
    def test_checkout_with_flag_skips_flag(self) -> None:
        assert _parse_branch_target("checkout", ["-b", "feature/x"]) == "feature/x"

    def test_checkout_no_args(self) -> None:
        assert _parse_branch_target("checkout", []) is None

    def test_switch_with_flag_skips_flag(self) -> None:
        assert _parse_branch_target("switch", ["--detach", "main"]) == "main"

    def test_switch_no_args(self) -> None:
        assert _parse_branch_target("switch", []) is None

    def test_unknown_subcmd_returns_none(self) -> None:
        assert _parse_branch_target("merge", ["feature/x"]) is None


def test_worktree_convention_active_without_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert _worktree_convention_active() is False


def test_worktree_convention_active_with_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".worktrees").mkdir()
    monkeypatch.chdir(tmp_path)
    assert _worktree_convention_active() is True


class TestWorktreeConvention:
    """Branch switches in the main worktree are blocked when .worktrees/ exists."""

    def test_checkout_feature_denied_in_main_worktree(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with (
            patch("vergil_tooling.bin.vrg_git._is_main_worktree", return_value=True),
            patch(
                "vergil_tooling.bin.vrg_git._worktree_convention_active",
                return_value=True,
            ),
        ):
            rc = main(["checkout", "feature/123-foo"])
        assert rc != 0
        assert "worktree" in capsys.readouterr().err.lower()

    def test_checkout_feature_denied_in_main_worktree_on_detached_head(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # CI checks out a detached HEAD; the convention refusal still wins.
        with (
            patch("vergil_tooling.bin.vrg_git._is_main_worktree", return_value=True),
            patch(
                "vergil_tooling.bin.vrg_git._worktree_convention_active",
                return_value=True,
            ),
            patch(
                "vergil_tooling.bin.vrg_git._rewrite_target_branch",
                return_value=None,
            ),
        ):
            rc = main(["checkout", "feature/123-foo"])
        assert rc != 0
        assert "worktree" in capsys.readouterr().err.lower()

    def test_checkout_develop_allowed_in_main_worktree(self) -> None:
        with (
            patch("vergil_tooling.bin.vrg_git._is_main_worktree", return_value=True),
            patch(
                "vergil_tooling.bin.vrg_git._worktree_convention_active",
                return_value=True,
            ),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            mock_run.return_value.returncode = 0
            rc = main(["checkout", "develop"])
        assert rc == 0

    def test_checkout_main_allowed_in_main_worktree(self) -> None:
        with (
            patch("vergil_tooling.bin.vrg_git._is_main_worktree", return_value=True),
            patch(
                "vergil_tooling.bin.vrg_git._worktree_convention_active",
                return_value=True,
            ),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            mock_run.return_value.returncode = 0
            rc = main(["checkout", "main"])
        assert rc == 0

    def test_checkout_file_allowed_in_main_worktree(self) -> None:
        # Only the worktree convention is under test; a pathspec checkout's
        # local-rewrite check is covered by the real-repo tests above.
        with (
            patch("vergil_tooling.bin.vrg_git._is_main_worktree", return_value=True),
            patch(
                "vergil_tooling.bin.vrg_git._worktree_convention_active",
                return_value=True,
            ),
            patch("vergil_tooling.bin.vrg_git._check_local_rewrite", return_value=None),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            mock_run.return_value.returncode = 0
            rc = main(["checkout", "--", "src/file.py"])
        assert rc == 0

    def test_checkout_feature_allowed_in_secondary_worktree(self) -> None:
        with (
            patch("vergil_tooling.bin.vrg_git._is_main_worktree", return_value=False),
            patch(
                "vergil_tooling.bin.vrg_git._worktree_convention_active",
                return_value=True,
            ),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            mock_run.return_value.returncode = 0
            rc = main(["checkout", "feature/123-foo"])
        assert rc == 0

    def test_checkout_feature_allowed_without_worktrees_dir(self) -> None:
        with (
            patch("vergil_tooling.bin.vrg_git._is_main_worktree", return_value=True),
            patch(
                "vergil_tooling.bin.vrg_git._worktree_convention_active",
                return_value=False,
            ),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            mock_run.return_value.returncode = 0
            rc = main(["checkout", "feature/123-foo"])
        assert rc == 0

    def test_switch_feature_denied_in_main_worktree(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with (
            patch("vergil_tooling.bin.vrg_git._is_main_worktree", return_value=True),
            patch(
                "vergil_tooling.bin.vrg_git._worktree_convention_active",
                return_value=True,
            ),
        ):
            rc = main(["switch", "feature/123-foo"])
        assert rc != 0
        assert "worktree" in capsys.readouterr().err.lower()

    def test_switch_create_denied_in_main_worktree(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with (
            patch("vergil_tooling.bin.vrg_git._is_main_worktree", return_value=True),
            patch(
                "vergil_tooling.bin.vrg_git._worktree_convention_active",
                return_value=True,
            ),
        ):
            rc = main(["switch", "-c", "feature/456-bar"])
        assert rc != 0
        assert "worktree" in capsys.readouterr().err.lower()

    def test_switch_develop_allowed_in_main_worktree(self) -> None:
        with (
            patch("vergil_tooling.bin.vrg_git._is_main_worktree", return_value=True),
            patch(
                "vergil_tooling.bin.vrg_git._worktree_convention_active",
                return_value=True,
            ),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            mock_run.return_value.returncode = 0
            rc = main(["switch", "develop"])
        assert rc == 0

    def test_switch_feature_allowed_in_secondary_worktree(self) -> None:
        with (
            patch("vergil_tooling.bin.vrg_git._is_main_worktree", return_value=False),
            patch(
                "vergil_tooling.bin.vrg_git._worktree_convention_active",
                return_value=True,
            ),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            mock_run.return_value.returncode = 0
            rc = main(["switch", "feature/123-foo"])
        assert rc == 0

    def test_switch_feature_allowed_without_worktrees_dir(self) -> None:
        with (
            patch("vergil_tooling.bin.vrg_git._is_main_worktree", return_value=True),
            patch(
                "vergil_tooling.bin.vrg_git._worktree_convention_active",
                return_value=False,
            ),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            mock_run.return_value.returncode = 0
            rc = main(["switch", "feature/123-foo"])
        assert rc == 0


# -- worktree add anchoring (#1922) -------------------------------------------


class TestParseWorktreeAddPath:
    """Extract the <path> positional from `worktree add` args (after "add")."""

    def test_simple_path(self) -> None:
        assert _parse_worktree_add_path([".worktrees/x", "origin/develop"]) == ".worktrees/x"

    def test_new_branch_flag_value_skipped(self) -> None:
        assert (
            _parse_worktree_add_path(["-b", "feature/x", ".worktrees/x", "origin/develop"])
            == ".worktrees/x"
        )

    def test_boolean_flag_skipped(self) -> None:
        assert _parse_worktree_add_path(["--force", ".worktrees/x"]) == ".worktrees/x"

    def test_reason_value_skipped(self) -> None:
        assert (
            _parse_worktree_add_path(["--lock", "--reason", "busy", ".worktrees/x"])
            == ".worktrees/x"
        )

    def test_no_path_returns_none(self) -> None:
        assert _parse_worktree_add_path([]) is None

    def test_only_flags_returns_none(self) -> None:
        assert _parse_worktree_add_path(["--force"]) is None


class TestWorktreeAddAnchoring:
    """`worktree add` targets must be direct children of <root>/.worktrees/."""

    @staticmethod
    def _make_root(tmp_path: Path) -> Path:
        root = tmp_path / "repo"
        (root / ".worktrees").mkdir(parents=True)
        return root

    def test_canonical_path_from_root_allowed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = self._make_root(tmp_path)
        monkeypatch.chdir(root)
        with (
            patch("vergil_tooling.bin.vrg_git.main_worktree_root", return_value=root),
            patch("vergil_tooling.bin.vrg_git.github.read_json", return_value=_OPEN_TASK),
            patch("vergil_tooling.bin.vrg_git.github.get_installation_token", return_value=None),
            patch(
                "vergil_tooling.bin.vrg_git._run_network_with_retry",
                return_value=subprocess.CompletedProcess([], 0, "", ""),
            ),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            mock_run.return_value.returncode = 0
            rc = main(
                ["worktree", "add", "-b", "feature/1-x", ".worktrees/issue-1-x", "origin/develop"]
            )
        assert rc == 0
        assert mock_run.call_args[0][0][:3] == ["git", "worktree", "add"]

    def test_nested_path_from_inside_worktree_denied(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        root = self._make_root(tmp_path)
        inner = root / ".worktrees" / "issue-389-x"
        (inner / ".worktrees").mkdir(parents=True)
        monkeypatch.chdir(inner)
        with (
            patch("vergil_tooling.bin.vrg_git.main_worktree_root", return_value=root),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            rc = main(["worktree", "add", ".worktrees/issue-390-y", "origin/develop"])
        assert rc != 0
        mock_run.assert_not_called()
        assert ".worktrees" in capsys.readouterr().err

    def test_absolute_escape_path_denied(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = self._make_root(tmp_path)
        monkeypatch.chdir(root)
        outside = tmp_path / "elsewhere" / "wt"
        with (
            patch("vergil_tooling.bin.vrg_git.main_worktree_root", return_value=root),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            rc = main(["worktree", "add", str(outside), "origin/develop"])
        assert rc != 0
        mock_run.assert_not_called()

    def test_not_in_repo_skips_guard(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(tmp_path)
        with (
            patch(
                "vergil_tooling.bin.vrg_git.main_worktree_root",
                side_effect=subprocess.CalledProcessError(128, ["git"]),
            ),
            patch("vergil_tooling.bin.vrg_git.github.get_installation_token", return_value=None),
            patch(
                "vergil_tooling.bin.vrg_git._run_network_with_retry",
                return_value=subprocess.CompletedProcess([], 0, "", ""),
            ),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            mock_run.return_value.returncode = 0
            rc = main(["worktree", "add", "anything", "origin/develop"])
        assert rc == 0
        # The fetch goes through _run_network_with_retry (stubbed); only the add runs here.
        mock_run.assert_called_once()
        assert mock_run.call_args[0][0][:3] == ["git", "worktree", "add"]


class TestWorktreeAddFetch:
    """`worktree add` fetches a remote-tracking start point first (#5552)."""

    @staticmethod
    def _run(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        argv: list[str],
        fetch: subprocess.CompletedProcess[str] | None = None,
    ) -> tuple[int, list[str], MagicMock | AsyncMock]:
        """Run *argv* as a worktree add from the root; return (rc, call order, git mock)."""
        root = tmp_path / "repo"
        (root / ".worktrees").mkdir(parents=True)
        monkeypatch.chdir(root)
        order: list[str] = []
        fetch_result = fetch or subprocess.CompletedProcess([], 0, "", "")

        def fake_fetch(git_argv: list[str], env: object) -> subprocess.CompletedProcess[str]:
            order.append("fetch:" + " ".join(git_argv))
            return fetch_result

        def fake_run(git_argv: list[str], **_kwargs: object) -> MagicMock:
            # git_argv is ["git", "worktree", "add", ...]; record the subcommand pair.
            order.append("git:" + " ".join(git_argv[1:3]))
            result = MagicMock()
            result.returncode = 0
            return result

        with (
            patch("vergil_tooling.bin.vrg_git.main_worktree_root", return_value=root),
            patch("vergil_tooling.bin.vrg_git.github.read_json", return_value=_OPEN_TASK),
            patch("vergil_tooling.bin.vrg_git.github.get_installation_token", return_value=None),
            patch("vergil_tooling.bin.vrg_git._run_network_with_retry", side_effect=fake_fetch),
            patch("vergil_tooling.bin.vrg_git.subprocess.run", side_effect=fake_run) as mock_run,
        ):
            rc = main(argv)
        return rc, order, mock_run

    def test_origin_start_fetches_before_add(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        argv = ["worktree", "add", "-b", "feature/1-x", ".worktrees/issue-1-x", "origin/develop"]
        rc, order, _ = self._run(tmp_path, monkeypatch, argv)
        assert rc == 0
        assert order == ["fetch:fetch origin develop", "git:worktree add"]

    def test_origin_start_with_slash_branch_fetches_that_branch(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        argv = ["worktree", "add", ".worktrees/issue-1-x", "origin/feature/1-x"]
        rc, order, _ = self._run(tmp_path, monkeypatch, argv)
        assert rc == 0
        assert order == ["fetch:fetch origin feature/1-x", "git:worktree add"]

    def test_failed_fetch_refuses_add_and_creates_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        failed = subprocess.CompletedProcess([], 128, "", "fatal: unable to access remote\n")
        argv = ["worktree", "add", "-b", "feature/1-x", ".worktrees/issue-1-x", "origin/develop"]
        rc, order, mock_run = self._run(tmp_path, monkeypatch, argv, fetch=failed)
        assert rc == 128
        # Only the fetch ran: no worktree add, so no worktree or branch was created.
        assert order == ["fetch:fetch origin develop"]
        mock_run.assert_not_called()
        err = capsys.readouterr().err
        assert "fatal: unable to access remote" in err
        assert "git fetch origin develop failed" in err
        assert "no worktree was created" in err

    @pytest.mark.parametrize(
        ("stdout", "stderr"),
        [("fetch out\n", ""), ("", "fatal: could not read from remote\n")],
    )
    def test_failed_fetch_shows_whatever_output_it_gave(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        stdout: str,
        stderr: str,
    ) -> None:
        failed = subprocess.CompletedProcess([], 1, stdout, stderr)
        argv = ["worktree", "add", ".worktrees/issue-1-x", "origin/develop"]
        rc, order, _ = self._run(tmp_path, monkeypatch, argv, fetch=failed)
        assert rc == 1
        assert order == ["fetch:fetch origin develop"]
        captured = capsys.readouterr()
        assert captured.out == stdout
        assert stderr in captured.err

    def test_fetch_uses_the_installation_token(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / "repo"
        (root / ".worktrees").mkdir(parents=True)
        monkeypatch.chdir(root)
        seen: list[object] = []

        def fake_fetch(git_argv: list[str], env: object) -> subprocess.CompletedProcess[str]:
            seen.append(env)
            return subprocess.CompletedProcess([], 0, "", "")

        with (
            patch("vergil_tooling.bin.vrg_git.main_worktree_root", return_value=root),
            patch("vergil_tooling.bin.vrg_git.github.get_installation_token", return_value="tok"),
            patch("vergil_tooling.bin.vrg_git._run_network_with_retry", side_effect=fake_fetch),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            mock_run.return_value.returncode = 0
            rc = main(["worktree", "add", ".worktrees/issue-1-x", "origin/develop"])
        assert rc == 0
        assert seen == [vrg_git._git_auth_env("tok")]

    def test_sha_start_does_not_fetch(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sha = "a" * 40
        argv = ["worktree", "add", "-b", "feature/1-x", ".worktrees/issue-1-x", sha]
        rc, order, _ = self._run(tmp_path, monkeypatch, argv)
        assert rc == 0
        assert order == ["git:worktree add"]

    def test_local_branch_start_does_not_fetch(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        argv = ["worktree", "add", ".worktrees/issue-1-x", "feature/1-x"]
        rc, order, _ = self._run(tmp_path, monkeypatch, argv)
        assert rc == 0
        assert order == ["git:worktree add"]

    def test_no_start_point_does_not_fetch(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        argv = ["worktree", "add", ".worktrees/issue-1-x"]
        rc, order, _ = self._run(tmp_path, monkeypatch, argv)
        assert rc == 0
        assert order == ["git:worktree add"]

    def test_refused_add_never_fetches(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Wrong directory for the branch: refused by the lockstep check before any fetch.
        argv = ["worktree", "add", "-b", "feature/1-x", ".worktrees/other", "origin/develop"]
        rc, order, mock_run = self._run(tmp_path, monkeypatch, argv)
        assert rc == 1
        assert order == []
        mock_run.assert_not_called()


class TestParseWorktreeAddStart:
    """Extract the <commit-ish> start point from `worktree add` args."""

    def test_start_after_path(self) -> None:
        args = ["-b", "feature/1-x", ".worktrees/issue-1-x", "origin/develop"]
        assert _parse_worktree_add_start(args) == "origin/develop"

    def test_sha_start(self) -> None:
        assert _parse_worktree_add_start([".worktrees/x", "abc123"]) == "abc123"

    def test_no_start_returns_none(self) -> None:
        assert _parse_worktree_add_start(["-b", "feature/1-x", ".worktrees/x"]) is None

    def test_no_path_returns_none(self) -> None:
        assert _parse_worktree_add_start(["--force"]) is None

    def test_extra_positional_ignored(self) -> None:
        assert _parse_worktree_add_start([".worktrees/x", "origin/develop", "extra"]) == (
            "origin/develop"
        )


# -- work-unit identifier: branch/dir lockstep at creation (#2550) ------------


class TestParseNewBranch:
    """Extract the branch a -b/-B/-c/-C flag creates."""

    def test_worktree_add_b(self) -> None:
        assert (
            _parse_new_branch(("-b", "-B"), ["-b", "feature/1-x", ".worktrees/issue-1-x"])
            == "feature/1-x"
        )

    def test_switch_c(self) -> None:
        assert _parse_new_branch(("-c", "-C"), ["-c", "feature/2-y"]) == "feature/2-y"

    def test_no_create_flag_returns_none(self) -> None:
        assert _parse_new_branch(("-b", "-B"), [".worktrees/issue-1-x", "develop"]) is None

    def test_flag_without_value_returns_none(self) -> None:
        assert _parse_new_branch(("-b", "-B"), ["-b"]) is None


class TestWorktreeAddBranchDirLockstep:
    """`worktree add -b` enforces branch format and issue-<N>-<slug> directory."""

    @staticmethod
    def _make_root(tmp_path: Path) -> Path:
        root = tmp_path / "repo"
        (root / ".worktrees").mkdir(parents=True)
        return root

    def _run(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        argv: list[str],
        issue: object = None,
    ) -> tuple[int, MagicMock | AsyncMock]:
        root = self._make_root(tmp_path)
        monkeypatch.chdir(root)
        with (
            patch("vergil_tooling.bin.vrg_git.main_worktree_root", return_value=root),
            patch(
                "vergil_tooling.bin.vrg_git.github.read_json",
                return_value=_OPEN_TASK if issue is None else issue,
            ),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            mock_run.return_value.returncode = 0
            rc = main(argv)
        return rc, mock_run

    @pytest.mark.parametrize(
        ("issue", "expected"),
        [
            ({"state": "OPEN", "labels": [{"name": "epic"}]}, "is an epic, not a task"),
            ({"state": "CLOSED", "labels": [{"name": "archive"}]}, "is an archive, not a task"),
            ({"state": "CLOSED", "labels": []}, "is not an open issue"),
        ],
    )
    def test_non_task_issue_denied(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        issue: dict[str, object],
        expected: str,
    ) -> None:
        # The branch/dir lockstep holds, but <N> is not an open task (#3592):
        # git is never run, so no worktree or branch is created.
        argv = ["worktree", "add", "-b", "feature/9-authz", ".worktrees/issue-9-authz"]
        rc, mock_run = self._run(tmp_path, monkeypatch, argv, issue)
        assert rc == 1
        mock_run.assert_not_called()
        err = capsys.readouterr().err
        assert err.startswith("vrg-git: feature/9-authz (#9) ")
        assert expected in err

    def test_matching_branch_and_dir_allowed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        argv = ["worktree", "add", "-b", "feature/9-authz", ".worktrees/issue-9-authz"]
        rc, mock_run = self._run(tmp_path, monkeypatch, argv)
        assert rc == 0
        mock_run.assert_called_once()

    def test_branch_missing_issue_number_denied(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        argv = ["worktree", "add", "-b", "feature/no-number", ".worktrees/issue-1-x"]
        rc, mock_run = self._run(tmp_path, monkeypatch, argv)
        assert rc == 1
        mock_run.assert_not_called()
        assert "repo issue number" in capsys.readouterr().err

    def test_dir_not_matching_branch_denied(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        argv = ["worktree", "add", "-b", "feature/9-authz", ".worktrees/authz"]
        rc, mock_run = self._run(tmp_path, monkeypatch, argv)
        assert rc == 1
        mock_run.assert_not_called()
        err = capsys.readouterr().err
        assert "lockstep" in err
        assert "issue-9-authz" in err

    def test_release_branch_exempt(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        # A release branch carries no issue number; neither the format nor the
        # directory rule applies.
        argv = ["worktree", "add", "-b", "release/2.1.180", ".worktrees/rel"]
        rc, mock_run = self._run(tmp_path, monkeypatch, argv)
        assert rc == 0
        mock_run.assert_called_once()

    def test_adopt_existing_branch_exempt(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # No -b: adopting an existing branch into a worktree is not a creation,
        # so the branch/dir lockstep rule does not apply (only anchoring does).
        argv = ["worktree", "add", ".worktrees/whatever", "feature/9-authz"]
        rc, mock_run = self._run(tmp_path, monkeypatch, argv)
        assert rc == 0
        mock_run.assert_called_once()

    def test_well_formed_scratch_branch_allowed_any_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A scratch branch has no issue lookup and no directory lockstep; only
        # the anchoring check applies, and the directory name is free.
        argv = ["worktree", "add", "-b", "scratch/o/r/9-x", ".worktrees/anything"]
        rc, mock_run = self._run(tmp_path, monkeypatch, argv)
        assert rc == 0
        mock_run.assert_called_once()

    def test_malformed_scratch_branch_denied(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        argv = ["worktree", "add", "-b", "scratch/no-number", ".worktrees/x"]
        rc, mock_run = self._run(tmp_path, monkeypatch, argv)
        assert rc == 1
        mock_run.assert_not_called()
        err = capsys.readouterr().err
        assert "scratch branch name is not well formed (scratch/no-number)" in err
        assert "Expected format: scratch/{owner}/{repo}/{issue}-{description}" in err

    def test_scratch_branch_still_anchored(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # Anchoring is unchanged for scratch: a path outside .worktrees/ is refused.
        argv = ["worktree", "add", "-b", "scratch/o/r/9-x", "elsewhere"]
        rc, mock_run = self._run(tmp_path, monkeypatch, argv)
        assert rc == 1
        mock_run.assert_not_called()
        assert "must be a direct child" in capsys.readouterr().err


class TestCheckNewBranchName:
    """`checkout -b` / `switch -c` enforce the issue-number rule at creation."""

    def test_checkout_b_malformed_rejected(self) -> None:
        msg = _check_new_branch_name("checkout", ["-b", "feature/no-number"])
        assert msg is not None
        assert "repo issue number" in msg

    def test_switch_c_malformed_rejected(self) -> None:
        assert _check_new_branch_name("switch", ["-c", "bugfix/nope"]) is not None

    def test_checkout_b_valid_allowed(self) -> None:
        with patch("vergil_tooling.bin.vrg_git.github.read_json", return_value=_OPEN_TASK):
            assert _check_new_branch_name("checkout", ["-b", "feature/12-ok"]) is None

    def test_switch_c_epic_rejected(self) -> None:
        epic = {"state": "OPEN", "labels": [{"name": "epic"}]}
        with patch("vergil_tooling.bin.vrg_git.github.read_json", return_value=epic):
            msg = _check_new_branch_name("switch", ["-c", "feature/12-ok"])
        assert msg is not None
        assert "is an epic, not a task" in msg

    def test_release_branch_allowed(self) -> None:
        assert _check_new_branch_name("checkout", ["-b", "release/2.1.180"]) is None

    def test_well_formed_scratch_allowed_without_lookup(self) -> None:
        scratch = "scratch/vergil-project/vergil-tooling/5582-design-guard-scratch"
        with patch("vergil_tooling.bin.vrg_git.github.read_json") as mock_read:
            assert _check_new_branch_name("checkout", ["-b", scratch]) is None
            assert _check_new_branch_name("switch", ["-c", scratch]) is None
        mock_read.assert_not_called()

    def test_encoded_dot_scratch_allowed_without_lookup(self) -> None:
        scratch = "scratch/vergil-project/%2Egithub/1919-design-guard"
        with patch("vergil_tooling.bin.vrg_git.github.read_json") as mock_read:
            assert _check_new_branch_name("checkout", ["-b", scratch]) is None
            assert _check_new_branch_name("switch", ["-c", scratch]) is None
        mock_read.assert_not_called()

    @pytest.mark.parametrize(
        "name",
        ["scratch/no-number", "scratch/o/r/x-1", "scratch/o/r/", "scratch/o/.github/1919-x"],
    )
    def test_malformed_scratch_refused(self, name: str) -> None:
        msg = _check_new_branch_name("checkout", ["-b", name])
        assert msg is not None
        assert f"scratch branch name is not well formed ({name})" in msg
        assert "Expected format: scratch/{owner}/{repo}/{issue}-{description}" in msg

    def test_plain_checkout_allowed(self) -> None:
        assert _check_new_branch_name("checkout", ["develop"]) is None

    def test_other_subcommand_ignored(self) -> None:
        # `merge` is not a creation path this guard handles.
        assert _check_new_branch_name("merge", ["-b", "feature/no-number"]) is None

    def test_checkout_b_malformed_denied_via_main(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # Run outside a main worktree / convention dir so the convention guard
        # is inert and this branch-name guard is what fires.
        monkeypatch.chdir(tmp_path)
        with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
            rc = main(["checkout", "-b", "feature/no-number"])
        assert rc == 1
        mock_run.assert_not_called()
        assert "repo issue number" in capsys.readouterr().err


# -- issue branch names an open task (#3592) -----------------------------------


class TestCheckIssueIsOpenTask:
    """An issue branch's <N> must be an open issue that is not an epic/archive."""

    @staticmethod
    def _check(
        branch: str, return_value: object = None, side_effect: object = None
    ) -> tuple[str | None, MagicMock | AsyncMock]:
        with patch(
            "vergil_tooling.bin.vrg_git.github.read_json",
            return_value=return_value,
            side_effect=side_effect,
        ) as mock_read:
            return _check_issue_is_open_task(branch), mock_read

    def test_open_task_allowed_with_one_read(self) -> None:
        msg, mock_read = self._check("feature/12-ok", return_value=_OPEN_TASK)
        assert msg is None
        mock_read.assert_called_once_with("issue", "view", "12", "--json", "state,labels")

    @pytest.mark.parametrize("kind", ["epic", "archive"])
    def test_non_task_refused_with_shared_message(self, kind: str) -> None:
        issue = {"state": "OPEN", "labels": [{"name": kind}, {"name": "adhoc"}]}
        msg, _ = self._check("bugfix/40-umbrella", return_value=issue)
        assert msg == epics.non_task_refusal_message("bugfix/40-umbrella", "#40", kind)

    def test_closed_issue_refused(self) -> None:
        msg, _ = self._check("feature/12-ok", return_value={"state": "CLOSED", "labels": []})
        assert msg is not None
        assert "feature/12-ok (#12) is not an open issue (state: CLOSED)" in msg

    @pytest.mark.parametrize(
        "error",
        [
            subprocess.CalledProcessError(1, ["gh"]),
            OSError("gh: not found"),
            ValueError("Expecting value"),
            github.NoInstallationError("org", []),
            github.AppAuthError("org", "1", Path("app.pem"), "bad key"),
        ],
    )
    def test_failed_read_refuses(self, error: Exception) -> None:
        # Fail closed: an unreadable issue is never taken as "a task".
        msg, _ = self._check("feature/12-ok", side_effect=error)
        assert msg is not None
        assert msg.startswith("cannot create feature/12-ok: could not read issue #12")
        assert "vrg-gh issue view 12" in msg

    def test_malformed_response_refuses(self) -> None:
        msg, _ = self._check("feature/12-ok", return_value=[])
        assert msg is not None
        assert "could not read issue #12" in msg
        assert "unexpected response []" in msg

    def test_malformed_labels_read_as_none(self) -> None:
        # A labels field that is not a list of objects carries no epic/archive mark.
        issue = {"state": "OPEN", "labels": ["epic", None]}
        assert self._check("feature/12-ok", return_value=issue)[0] is None
        assert self._check("feature/12-ok", return_value={"state": "OPEN"})[0] is None

    def test_open_task_reads_its_author_through_the_layer(
        self, layer: trust_stubs.FakeItems
    ) -> None:
        msg, _ = self._check("feature/12-ok", return_value=_OPEN_TASK)
        assert msg is None
        assert layer.reads == [(_REPO, 12)]

    def test_open_task_with_untrusted_comment_allowed(self, layer: trust_stubs.FakeItems) -> None:
        # Only the author decides it: an outsider's comment never blocks a task.
        layer.items[(_REPO, 12)] = trust_stubs.item(
            nodes=[trust_stubs.comment(9, trust_stubs.SPAM_TEXT, trust_stubs.OUTSIDER)]
        )
        assert self._check("feature/12-ok", return_value=_OPEN_TASK)[0] is None

    @pytest.mark.parametrize(
        ("author", "login", "cause"),
        [
            (trust_stubs.OUTSIDER, "drive-by", "untrusted"),
            (trust_stubs.IMPOSTOR, "vergil-user", "wrong-type"),
        ],
    )
    def test_open_task_check_refuses_outsider_issue(
        self, layer: trust_stubs.FakeItems, author: dict[str, str], login: str, cause: str
    ) -> None:
        layer.items[(_REPO, 12)] = trust_stubs.item(body=trust_stubs.SPAM_TEXT, author=author)
        msg, _ = self._check("feature/12-ok", return_value=_OPEN_TASK)
        assert msg == (
            "cannot create feature/12-ok: stopped before any write: the issue was "
            f"opened by an untrusted author: {_REPO}#12 issue {login} at "
            f"{trust_stubs.CREATED} on body ({cause}). The human decides next."
        )
        assert "SPAM-MARKER-TEXT" not in msg

    def test_open_task_check_refuses_deleted_author(self, layer: trust_stubs.FakeItems) -> None:
        layer.items[(_REPO, 12)] = trust_stubs.item(author=None)
        msg, _ = self._check("feature/12-ok", return_value=_OPEN_TASK)
        assert msg is not None
        assert "issue a deleted account" in msg
        assert "(deleted)" in msg

    def test_closed_or_epic_issue_skips_author_read(self, layer: trust_stubs.FakeItems) -> None:
        self._check("feature/12-ok", return_value={"state": "CLOSED", "labels": []})
        self._check("feature/12-ok", return_value={"state": "OPEN", "labels": [{"name": "epic"}]})
        assert layer.reads == []

    def test_author_read_failure_refuses(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Fail closed: an author the layer cannot read is never taken as trusted.
        def fail(_query: str, **_variables: object) -> object:
            raise github.GitHubAPIError(1, "gh api graphql", stderr="HTTP 502: Bad Gateway")

        monkeypatch.setattr(github, "graphql", fail)
        msg, _ = self._check("feature/12-ok", return_value=_OPEN_TASK)
        assert msg is not None
        assert msg.startswith("cannot create feature/12-ok: could not confirm who opened issue #12")
        assert "HTTP 502: Bad Gateway" in msg

    def test_no_trusted_authors_configuration_refuses(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def missing() -> object:
            raise TrustedAuthorsNotConfiguredError("no trusted-authors configuration")

        monkeypatch.setattr(trust, "load_trusted_authors", missing)
        msg, _ = self._check("feature/12-ok", return_value=_OPEN_TASK)
        assert msg is not None
        assert "could not confirm who opened issue #12" in msg
        assert "no trusted-authors configuration" in msg

    def test_current_repo_failure_refuses(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fail() -> str:
            raise subprocess.CalledProcessError(1, ["gh"])

        monkeypatch.setattr(github, "current_repo", fail)
        msg, _ = self._check("feature/12-ok", return_value=_OPEN_TASK)
        assert msg is not None
        assert msg.startswith("cannot create feature/12-ok: could not read issue #12")

    def test_outsider_issue_denies_worktree_add_via_main(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        layer: trust_stubs.FakeItems,
    ) -> None:
        root = tmp_path / "repo"
        (root / ".worktrees").mkdir(parents=True)
        monkeypatch.chdir(root)
        layer.items[(_REPO, 9)] = trust_stubs.item(
            body=trust_stubs.SPAM_TEXT, author=trust_stubs.OUTSIDER
        )
        with (
            patch("vergil_tooling.bin.vrg_git.main_worktree_root", return_value=root),
            patch("vergil_tooling.bin.vrg_git.github.read_json", return_value=_OPEN_TASK),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            rc = main(["worktree", "add", "-b", "feature/9-x", ".worktrees/issue-9-x"])
        assert rc == 1
        mock_run.assert_not_called()
        err = capsys.readouterr().err
        assert "opened by an untrusted author" in err
        assert "SPAM-MARKER-TEXT" not in err

    def test_non_issue_branch_skips_lookup(self) -> None:
        msg, mock_read = self._check("release/2.1.180")
        assert msg is None
        mock_read.assert_not_called()

    def test_failed_read_denies_worktree_add_via_main(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        root = tmp_path / "repo"
        (root / ".worktrees").mkdir(parents=True)
        monkeypatch.chdir(root)
        with (
            patch("vergil_tooling.bin.vrg_git.main_worktree_root", return_value=root),
            patch(
                "vergil_tooling.bin.vrg_git.github.read_json",
                side_effect=subprocess.CalledProcessError(1, ["gh"]),
            ),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            rc = main(["worktree", "add", "-b", "feature/9-x", ".worktrees/issue-9-x"])
        assert rc == 1
        mock_run.assert_not_called()
        assert "could not read issue #9" in capsys.readouterr().err

    def test_epic_denies_checkout_b_via_main(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # Outside a main worktree, so the convention guard is inert.
        monkeypatch.chdir(tmp_path)
        epic = {"state": "OPEN", "labels": [{"name": "epic"}]}
        with (
            patch("vergil_tooling.bin.vrg_git.github.read_json", return_value=epic),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            rc = main(["checkout", "-b", "feature/40-umbrella"])
        assert rc == 1
        mock_run.assert_not_called()
        assert "is an epic, not a task" in capsys.readouterr().err


# -- the forge read in a forge clone (#5925) -----------------------------------

_FORGE = "http://forge.home.arpa:3000/"
_FORGE_ORIGIN = f"{_FORGE}org/repo.git"
_FORGE_REF = epics.IssueRef("org", "repo", 12)


def _forge_issue(**fields: Any) -> forge_issues.ForgeIssue:
    """An open, ordinary task opened by the trusted human, unless *fields* say otherwise."""
    base: dict[str, Any] = {
        "ref": _FORGE_REF,
        "title": "a task",
        "body": "a body",
        "state": "open",
        "labels": frozenset(),
        "author": "human",
        "original_author": None,
        "is_pull": False,
    }
    return forge_issues.ForgeIssue(**{**base, **fields})


class _ForgeFake:
    """The forge a forge clone's tests read: one issue, or one error to raise."""

    def __init__(self) -> None:
        self.issue = _forge_issue()
        self.error: Exception | None = None
        self.refs: list[epics.IssueRef] = []

    def get_issue(self, _client: object, ref: epics.IssueRef) -> forge_issues.ForgeIssue:
        self.refs.append(ref)
        if self.error is not None:
            raise self.error
        return self.issue


@pytest.fixture
def forge(monkeypatch: pytest.MonkeyPatch) -> _ForgeFake:
    """A clone whose ``origin`` is the forge's ``org/repo``; the forge answers from the fake."""
    monkeypatch.setattr(vrg_git.forge_access, "configured_forge_origin", lambda: _FORGE)
    monkeypatch.setattr(vrg_git.forge_access, "forge_origin_for", lambda _root, **_kw: _FORGE)
    monkeypatch.setattr(vrg_git, "_git_read", lambda *_args, **_kw: _FORGE_ORIGIN)
    monkeypatch.setattr(vrg_git, "forge_client", lambda: object())
    fake = _ForgeFake()
    monkeypatch.setattr(vrg_git.forge_issues, "get_issue", fake.get_issue)
    return fake


class TestCheckForgeIssueIsOpenTask:
    """In a forge clone the task issue is read from the forge, with the same refusals."""

    @staticmethod
    def _check(branch: str = "feature/12-ok") -> tuple[str | None, MagicMock | AsyncMock]:
        with patch("vergil_tooling.bin.vrg_git.github.read_json") as mock_read:
            return _check_issue_is_open_task(branch), mock_read

    def test_open_task_allowed_without_github(self, forge: _ForgeFake) -> None:
        msg, mock_read = self._check()
        assert msg is None
        assert forge.refs == [_FORGE_REF]
        mock_read.assert_not_called()

    def test_forge_repo_is_the_origin_repo(self, forge: _ForgeFake) -> None:
        assert vrg_git._forge_issue_repo() == "org/repo"

    def test_no_forge_configured_has_no_forge_repo(
        self, forge: _ForgeFake, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(vrg_git.forge_access, "configured_forge_origin", lambda: None)
        assert vrg_git._forge_issue_repo() is None

    def test_origin_elsewhere_reads_github(
        self, forge: _ForgeFake, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A forge configured on this machine but an origin on GitHub: the GitHub path.
        monkeypatch.setattr(vrg_git.forge_access, "forge_origin_for", lambda _root, **_kw: None)
        assert vrg_git._forge_issue_repo() is None
        with patch(
            "vergil_tooling.bin.vrg_git.github.read_json", return_value=_OPEN_TASK
        ) as mock_read:
            assert _check_issue_is_open_task("feature/12-ok") is None
        mock_read.assert_called_once_with("issue", "view", "12", "--json", "state,labels")
        assert forge.refs == []

    def test_origin_naming_no_one_repo_refuses(
        self, forge: _ForgeFake, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            vrg_git, "_git_read", lambda *_args, **_kw: f"{_FORGE}org/repo/extra.git"
        )
        msg, mock_read = self._check()
        assert msg is not None
        assert msg.startswith("cannot create feature/12-ok: could not read issue #12")
        assert "names no one repository on the forge" in msg
        mock_read.assert_not_called()
        assert forge.refs == []

    @pytest.mark.parametrize("kind", ["epic", "archive"])
    def test_non_task_refused_with_shared_message(self, forge: _ForgeFake, kind: str) -> None:
        forge.issue = _forge_issue(labels=frozenset({kind, "adhoc"}))
        msg, _ = self._check("bugfix/40-umbrella")
        assert msg == epics.non_task_refusal_message("bugfix/40-umbrella", "org/repo#40", kind)

    def test_closed_issue_refused(self, forge: _ForgeFake) -> None:
        forge.issue = _forge_issue(state="closed")
        msg, _ = self._check()
        assert msg is not None
        assert "feature/12-ok (org/repo#12) is not an open issue (state: closed)" in msg

    def test_pull_request_refused(self, forge: _ForgeFake) -> None:
        forge.issue = _forge_issue(is_pull=True)
        msg, _ = self._check()
        assert msg is not None
        assert "org/repo#12 is a pull request, not an issue" in msg

    def test_untrusted_opener_refused(self, forge: _ForgeFake) -> None:
        forge.issue = _forge_issue(author="drive-by")
        msg, _ = self._check()
        assert msg is not None
        assert msg.startswith("cannot create feature/12-ok: stopped before any write")
        assert "opened by an untrusted author (drive-by)" in msg

    def test_original_author_never_grants_trust(self, forge: _ForgeFake) -> None:
        # The migration account holds the item and the recorded GitHub author is trusted:
        # the forge rule judges the account that holds the text, so this is refused.
        forge.issue = _forge_issue(author="migrator", original_author="human")
        msg, _ = self._check()
        assert msg is not None
        assert "opened by an untrusted author (migrator)" in msg

    def test_trusted_login_is_not_refused_by_its_original_author(self, forge: _ForgeFake) -> None:
        forge.issue = _forge_issue(author="human", original_author="drive-by")
        assert self._check()[0] is None

    def test_migrated_item_with_untrusted_original_author_refused(self, forge: _ForgeFake) -> None:
        forge.issue = _forge_issue(author="migrator", original_author="drive-by")
        msg, _ = self._check()
        assert msg is not None
        assert "opened by an untrusted author (migrator)" in msg

    def test_unattributed_migrated_item_refused(self, forge: _ForgeFake) -> None:
        # Held by the migration account with no recorded author: unknown authorship.
        forge.issue = _forge_issue(author="migrator", original_author=None)
        msg, _ = self._check()
        assert msg is not None
        assert "opened by an untrusted author (migrator)" in msg

    def test_ghost_opener_refused(self, forge: _ForgeFake) -> None:
        forge.issue = _forge_issue(author="Ghost")
        msg, _ = self._check()
        assert msg is not None
        assert "opened by an untrusted author (Ghost)" in msg

    @pytest.mark.parametrize(
        "error",
        [
            ForgejoError(500, "GET", "/x", "boom"),
            ForgeCredentialError("no forge token"),
            KeyError("title"),
        ],
    )
    def test_failed_forge_read_refuses(self, forge: _ForgeFake, error: Exception) -> None:
        # Fail closed: an issue the forge cannot be asked about is never taken as "a task".
        forge.error = error
        msg, mock_read = self._check()
        assert msg is not None
        assert msg.startswith("cannot create feature/12-ok: could not read forge issue org/repo#12")
        assert str(error) in msg
        mock_read.assert_not_called()

    @pytest.mark.parametrize(
        "error",
        [
            TrustedAuthorsNotConfiguredError("no trusted-authors configuration"),
            ValueError("bad trusted-authors file"),
        ],
    )
    def test_no_trusted_authors_to_judge_by_refuses(
        self, forge: _ForgeFake, monkeypatch: pytest.MonkeyPatch, error: Exception
    ) -> None:
        def unavailable() -> object:
            raise error

        monkeypatch.setattr(trust, "load_trusted_authors", unavailable)
        msg, _ = self._check()
        assert msg is not None
        assert "could not confirm who opened forge issue org/repo#12" in msg
        assert str(error) in msg

    @staticmethod
    def _with_automation_app(monkeypatch: pytest.MonkeyPatch) -> None:
        # The org "org" runs the automation App "vergil-bot"; no other App is named.
        authors = TrustedAuthors(
            human=("human",),
            agents=("vergil-user",),
            orgs={"org": OrgConfig(automation_app="vergil-bot")},
        )
        monkeypatch.setattr(trust, "load_trusted_authors", lambda: authors)

    def test_automation_app_opener_refused_on_forge(
        self, forge: _ForgeFake, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The forge has no automation role: the org's App login is an untrusted login there.
        self._with_automation_app(monkeypatch)
        forge.issue = _forge_issue(author="vergil-bot")
        msg, _ = self._check()
        assert msg is not None
        assert "opened by an untrusted author (vergil-bot)" in msg

    def test_app_login_with_bot_suffix_refused_on_forge(
        self, forge: _ForgeFake, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The forge login is compared exactly: a [bot] suffix is not stripped.
        self._with_automation_app(monkeypatch)
        monkeypatch.setattr(vrg_git, "_git_read", lambda *_args, **_kw: f"{_FORGE}other/repo.git")
        forge.issue = _forge_issue(author="vergil-bot[bot]")
        msg, _ = self._check()
        assert msg is not None
        assert "opened by an untrusted author (vergil-bot[bot])" in msg
        assert forge.refs == [epics.IssueRef("other", "repo", 12)]

    def test_other_app_opener_refused(
        self, forge: _ForgeFake, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A bot login that is not the stanza's App is refused in the org that has one.
        self._with_automation_app(monkeypatch)
        forge.issue = _forge_issue(author="other-bot[bot]")
        msg, _ = self._check()
        assert msg is not None
        assert "opened by an untrusted author (other-bot[bot])" in msg

    def test_switch_create_in_forge_clone_allowed(self, forge: _ForgeFake) -> None:
        with patch("vergil_tooling.bin.vrg_git.github.read_json") as mock_read:
            assert _check_new_branch_name("switch", ["-c", "feature/12-ok"]) is None
        mock_read.assert_not_called()
        assert forge.refs == [_FORGE_REF]


# -- `branch <name>` is a creation path too (#3606) ----------------------------


class TestParseBranchCreate:
    """Only the forms of `git branch` that name a new branch return it."""

    @pytest.mark.parametrize(
        ("args", "expected"),
        [
            (["feature/12-ok"], "feature/12-ok"),
            (["feature/12-ok", "origin/develop"], "feature/12-ok"),
            (["-f", "feature/12-ok", "HEAD~1"], "feature/12-ok"),
            (["--no-track", "feature/12-ok", "origin/develop"], "feature/12-ok"),
            (["-q", "--track=direct", "feature/12-ok", "origin/develop"], "feature/12-ok"),
            (["-tdirect", "feature/12-ok"], "feature/12-ok"),
            (["--sort", "refname", "feature/12-ok"], "feature/12-ok"),
            (["--", "feature/12-ok"], "feature/12-ok"),
            (["-m", "feature/12-ok"], "feature/12-ok"),
            (["-M", "scratch", "feature/12-ok"], "feature/12-ok"),
            (["--move", "scratch", "feature/12-ok"], "feature/12-ok"),
            (["-c", "feature/12-ok"], "feature/12-ok"),
            (["-C", "scratch", "feature/12-ok"], "feature/12-ok"),
            (["--copy", "scratch", "feature/12-ok"], "feature/12-ok"),
            (["-fm", "scratch", "feature/12-ok"], "feature/12-ok"),
        ],
    )
    def test_creating_forms(self, args: list[str], expected: str) -> None:
        assert _parse_branch_create(args) == expected

    @pytest.mark.parametrize(
        "args",
        [
            [],
            ["-m"],
            ["--list"],
            ["-l", "feature/*"],
            ["--list", "feature/12-ok"],
            ["-a"],
            ["-r", "feature/12-ok"],
            ["--all"],
            ["--remotes"],
            ["-v"],
            ["-vv"],
            ["-av"],
            ["--verbose"],
            ["--show-current"],
            ["--contains", "abc123"],
            ["--contains=abc123"],
            ["--no-contains", "abc123"],
            ["--merged", "origin/develop"],
            ["--no-merged", "origin/develop"],
            ["--points-at", "HEAD"],
            ["--format=%(refname:short)"],
            ["-d", "feature/12-ok"],
            ["-D", "feature/12-ok"],
            ["--delete", "feature/12-ok"],
            ["-dr", "origin/feature/12-ok"],
            ["-u", "origin/feature/12-ok"],
            ["-uorigin/feature/12-ok", "feature/12-ok"],
            ["--set-upstream-to", "origin/develop", "feature/12-ok"],
            ["--set-upstream-to=origin/develop"],
            ["--unset-upstream", "feature/12-ok"],
            ["--edit-description", "feature/12-ok"],
        ],
    )
    def test_non_creating_forms(self, args: list[str]) -> None:
        assert _parse_branch_create(args) is None


class TestBranchCreateGuard:
    """`vrg-git branch` applies the name-format rule and the open-task guard."""

    def test_malformed_name_rejected(self) -> None:
        msg = _check_new_branch_name("branch", ["feature/no-number"])
        assert msg is not None
        assert "repo issue number" in msg

    def test_open_task_allowed(self) -> None:
        with patch(
            "vergil_tooling.bin.vrg_git.github.read_json", return_value=_OPEN_TASK
        ) as mock_read:
            assert _check_new_branch_name("branch", ["feature/12-ok", "origin/develop"]) is None
        mock_read.assert_called_once_with("issue", "view", "12", "--json", "state,labels")

    @pytest.mark.parametrize("kind", ["epic", "archive"])
    def test_non_task_rejected(self, kind: str) -> None:
        issue = {"state": "OPEN", "labels": [{"name": kind}]}
        with patch("vergil_tooling.bin.vrg_git.github.read_json", return_value=issue):
            msg = _check_new_branch_name("branch", ["feature/40-umbrella"])
        assert msg == epics.non_task_refusal_message("feature/40-umbrella", "#40", kind)

    def test_closed_issue_rejected(self) -> None:
        closed = {"state": "CLOSED", "labels": []}
        with patch("vergil_tooling.bin.vrg_git.github.read_json", return_value=closed):
            msg = _check_new_branch_name("branch", ["feature/12-ok"])
        assert msg is not None
        assert "is not an open issue (state: CLOSED)" in msg

    def test_failed_read_rejected(self) -> None:
        with patch(
            "vergil_tooling.bin.vrg_git.github.read_json",
            side_effect=subprocess.CalledProcessError(1, ["gh"]),
        ):
            msg = _check_new_branch_name("branch", ["feature/12-ok"])
        assert msg is not None
        assert "could not read issue #12" in msg

    def test_malformed_scratch_branch_rejected(self) -> None:
        msg = _check_new_branch_name("branch", ["scratch/no-number"])
        assert msg is not None
        assert "scratch branch name is not well formed" in msg

    def test_well_formed_scratch_branch_allowed_without_lookup(self) -> None:
        with patch("vergil_tooling.bin.vrg_git.github.read_json") as mock_read:
            assert _check_new_branch_name("branch", ["scratch/o/r/9-x", "origin/develop"]) is None
        mock_read.assert_not_called()

    def test_rename_to_malformed_issue_name_rejected(self) -> None:
        assert _check_new_branch_name("branch", ["-m", "feature/no-number"]) is not None

    def test_copy_to_epic_rejected(self) -> None:
        epic = {"state": "OPEN", "labels": [{"name": "epic"}]}
        with patch("vergil_tooling.bin.vrg_git.github.read_json", return_value=epic):
            msg = _check_new_branch_name("branch", ["-c", "scratch", "feature/40-umbrella"])
        assert msg is not None
        assert "is an epic, not a task" in msg

    def test_non_issue_names_skip_lookup(self) -> None:
        with patch("vergil_tooling.bin.vrg_git.github.read_json") as mock_read:
            assert _check_new_branch_name("branch", ["release/2.1.180"]) is None
            assert _check_new_branch_name("branch", ["scratch"]) is None
            assert _check_new_branch_name("branch", ["-m", "feature/12-ok", "scratch"]) is None
        mock_read.assert_not_called()

    def test_malformed_create_denied_via_main(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.chdir(tmp_path)
        with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
            rc = main(["branch", "feature/no-number"])
        assert rc == 1
        mock_run.assert_not_called()
        assert "repo issue number" in capsys.readouterr().err

    def test_epic_create_denied_via_main(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.chdir(tmp_path)
        epic = {"state": "OPEN", "labels": [{"name": "epic"}]}
        with (
            patch("vergil_tooling.bin.vrg_git.github.read_json", return_value=epic),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            rc = main(["branch", "feature/40-umbrella", "origin/develop"])
        assert rc == 1
        mock_run.assert_not_called()
        assert "is an epic, not a task" in capsys.readouterr().err

    def test_open_task_create_runs_git(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        with (
            patch("vergil_tooling.bin.vrg_git.github.read_json", return_value=_OPEN_TASK),
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            mock_run.return_value.returncode = 0
            rc = main(["branch", "feature/12-ok", "origin/develop"])
        assert rc == 0
        mock_run.assert_called_once()
        assert mock_run.call_args.args[0] == ["git", "branch", "feature/12-ok", "origin/develop"]

    @pytest.mark.parametrize(
        "args",
        [
            ["--list"],
            ["-a"],
            ["-r"],
            ["-vv"],
            ["--show-current"],
            ["--contains", "HEAD"],
            ["--merged", "origin/develop"],
            ["-d", "feature/no-number"],
            ["--set-upstream-to=origin/develop"],
            ["-u", "origin/feature/no-number"],
        ],
    )
    def test_non_creating_forms_pass_through_via_main(
        self, args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        with (
            patch("vergil_tooling.bin.vrg_git.github.read_json") as mock_read,
            patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run,
        ):
            mock_run.return_value.returncode = 0
            rc = main(["branch", *args])
        assert rc == 0
        mock_read.assert_not_called()
        assert mock_run.call_args.args[0] == ["git", "branch", *args]


# -- non-interactive rebase (#1742) -------------------------------------------


def test_noninteractive_rebase_env_from_none_uses_os_environ() -> None:
    with patch.dict("vergil_tooling.bin.vrg_git.os.environ", {"FOO": "bar"}, clear=True):
        env = _noninteractive_rebase_env(None)
    assert env["FOO"] == "bar"
    assert env["GIT_SEQUENCE_EDITOR"] == "true"
    assert env["GIT_EDITOR"] == "true"


def test_noninteractive_rebase_env_preserves_base_env() -> None:
    base = {"GIT_CONFIG_COUNT": "1", "FOO": "bar"}
    env = _noninteractive_rebase_env(base)
    assert env["GIT_CONFIG_COUNT"] == "1"
    assert env["FOO"] == "bar"
    assert env["GIT_SEQUENCE_EDITOR"] == "true"
    assert env["GIT_EDITOR"] == "true"
    # The caller's dict must not be mutated.
    assert "GIT_SEQUENCE_EDITOR" not in base


def test_rebase_forces_noninteractive_editors() -> None:
    with patch("vergil_tooling.bin.vrg_git.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=["git", "rebase"], returncode=0, stdout="", stderr=""
        )
        rc = main(["rebase", "origin/develop"])
    assert rc == 0
    env = mock_run.call_args.kwargs["env"]
    assert env["GIT_SEQUENCE_EDITOR"] == "true"
    assert env["GIT_EDITOR"] == "true"


def test_rebase_interactive_flag_still_denied(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["rebase", "-i", "origin/develop"]) != 0
    assert "denied" in capsys.readouterr().err.lower()
