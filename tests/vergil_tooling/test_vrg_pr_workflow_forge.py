"""Tests for vrg-pr-workflow's forge branch (epic vergil-project/.github#2172, spec 7.11).

A forge clone is one whose ``origin`` is on the local forge. Its ``origin`` URL
is faked to a forge URL, while the git fetches and pushes still go to a local
bare repo. A forge PR is read from :class:`ForgeFake`, and the PR body comes
from the trust layer's read, which is faked. Every GitHub read is faked to
raise, so a forge clone that reaches GitHub fails the test.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.bin import vrg_pr_workflow
from vergil_tooling.lib import forge_access, forge_pr_flow, trust
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoClient

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

SLUG = f"{OWNER}/{REPO}"
ORIGIN = "http://forge.home.arpa:3300/"
FORGE_CLONE = f"{ORIGIN}{SLUG}.git"
FORGE_PR = f"{ORIGIN}{SLUG}/pulls/50"
_WF = "vergil_tooling.bin.vrg_pr_workflow"
_RULES = f"{_WF}.batch_rules.check_hard_rules"
_PR_BRANCH = "feature/10-batch-x"
_BATCH_BODY = "## Issue Linkage\n\nCloses #10\nCloses #11\n"
_NO_LIST = "the forge lists no closing references, so the body's Closes lines are the only source"


def _run(*args: str) -> int:
    return vrg_pr_workflow.main(["--base", "develop", *args])


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(("git", *args), cwd=repo, check=True, capture_output=True, text=True)
    return result.stdout.strip()


def _commit(repo: Path, name: str, subject: str) -> None:
    (repo / name).write_text(f"{name}\n")
    _git(repo, "add", name)
    _git(repo, "commit", "-m", subject)


def _origin_url(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    """The clone's ``origin`` URL, as ``git remote get-url`` reports it."""
    monkeypatch.setattr(vrg_pr_workflow.git, "remote_url", lambda *_args, **_kwargs: url)


@pytest.fixture(autouse=True)
def _no_github() -> Iterator[None]:
    """A forge clone never reads GitHub: each GitHub read here raises.

    The whole-group rule reads its group records from GitHub, so it is skipped
    here as in ``test_vrg_pr_workflow.py``; its own tests cover it.
    """
    refusal = AssertionError("a forge clone must not read GitHub")
    with (
        patch("vergil_tooling.lib.release_groups.pr_check.check_whole_groups", return_value=None),
        patch("vergil_tooling.lib.github.current_repo", side_effect=refusal),
        patch("vergil_tooling.lib.github.read_json", side_effect=refusal),
        patch("vergil_tooling.lib.github.pr_repo_and_number", side_effect=refusal),
        patch("vergil_tooling.lib.github.pr_closing_references", side_effect=refusal),
    ):
        yield


@pytest.fixture()
def clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A clone on develop, with the working directory in it."""
    repo = tmp_path / "tools"
    repo.mkdir()
    _git(repo, "init", "-b", "develop")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "Test")
    _commit(repo, "README.md", "base commit")
    _git(repo, "remote", "add", "origin", "https://github.com/acme/tools.git")
    monkeypatch.chdir(repo)
    return repo


@pytest.fixture()
def forge_clone(clone: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The clone on the forge: its origin is the forge's repo; this machine's forge is ORIGIN."""
    monkeypatch.setattr(forge_pr_flow, "on_forge", lambda: True)
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: ORIGIN)
    _origin_url(monkeypatch, FORGE_CLONE)
    return clone


@pytest.fixture()
def origin(clone: Path) -> Path:
    """A local bare origin holding develop; the clone fetches and pushes to it."""
    bare = clone.parent / "origin.git"
    _git(clone.parent, "init", "--bare", str(bare))
    _git(bare, "config", "uploadpack.allowAnySHA1InWant", "true")
    _git(clone, "remote", "set-url", "origin", str(bare))
    _git(clone, "push", "origin", "develop")
    return bare


@pytest.fixture()
def forge(monkeypatch: pytest.MonkeyPatch) -> Iterator[ForgeFake]:
    """The fake forge, read through the machine's client."""
    with ForgeFake() as fake:
        monkeypatch.setattr(forge_pr_flow, "forge_client", lambda: ForgejoClient(fake.origin, "t"))
        yield fake


@pytest.fixture()
def read_issue() -> Iterator[MagicMock | AsyncMock]:
    """The trust layer's read of a PR's body (a forge issue), faked."""
    with patch("vergil_tooling.lib.trust.read_issue") as fake:
        yield fake


def _push_pr_branch(origin: Path, *subjects: str) -> str:
    """Push a PR branch off develop from another clone; return its head SHA.

    The commits are never in the checking clone, so batch-check must fetch them.
    """
    author = origin.parent / "author"
    _git(origin.parent, "clone", "-q", "-b", "develop", str(origin), str(author))
    _git(author, "config", "user.email", "t@example.com")
    _git(author, "config", "user.name", "Test")
    _git(author, "checkout", "-q", "-B", _PR_BRANCH)
    for index, subject in enumerate(subjects):
        _commit(author, f"pr{index}.txt", subject)
    _git(author, "push", "-q", "-f", "origin", _PR_BRANCH)
    return _git(author, "rev-parse", "HEAD")


def _body(text: str) -> trust.IssueContent:
    return trust.IssueContent(
        body=text,
        body_role=trust.Role.AGENTS,
        author_role=trust.Role.AGENTS,
        comments=(),
        skipped=(),
        created_at="2026-11-01T09:30:00Z",
    )


def _pr_is(
    forge: ForgeFake,
    read_issue: MagicMock,
    head: str,
    body: str = _BATCH_BODY,
) -> None:
    """The forge's PR 50 into develop at *head*, with *body* as its trusted body."""
    forge.add_pull(50, head=_PR_BRANCH, head_sha=head)
    read_issue.return_value = _body(body)


# -- the clone's repo --------------------------------------------------------------


def test_clone_repo_on_a_forge_clone_is_its_forge_repo(forge_clone: Path) -> None:
    assert vrg_pr_workflow._clone_repo() == SLUG


def test_clone_repo_refuses_a_forge_origin_that_names_no_repo(
    forge_clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _origin_url(monkeypatch, f"{ORIGIN}only-owner")
    with pytest.raises(vrg_pr_workflow.WrongCloneError, match="not a forge repository"):
        vrg_pr_workflow._clone_repo()


def test_batch_start_on_a_forge_clone_checks_the_forge_repo(
    forge_clone: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with patch(_RULES) as rules:
        assert _run("batch-start", "--issue", f"{SLUG}#10", "--issue", "11") == 0
    rules.assert_called_once_with(["#10", "#11"], repo=SLUG)
    assert '"ok": true' in capsys.readouterr().out


# -- batch-check on a forge ------------------------------------------------------------


def test_batch_check_on_a_forge_passes_a_batch_at_its_head(
    forge_clone: Path,
    origin: Path,
    forge: ForgeFake,
    read_issue: MagicMock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    head = _push_pr_branch(origin, "fix: a (#10)", "feat: b (#11)")
    _pr_is(forge, read_issue, head)
    assert _run("batch-check", "--pr", FORGE_PR) == 0
    captured = capsys.readouterr()
    assert f"Batch check passed for PR {FORGE_PR} at {head}" in captured.out
    assert f"batch-check: PR {FORGE_PR}: {_NO_LIST}" in captured.err
    read_issue.assert_called_once_with(SLUG, 50, require_body=True)


def test_batch_check_on_a_forge_reads_a_bare_number_in_this_repo(
    forge_clone: Path,
    origin: Path,
    forge: ForgeFake,
    read_issue: MagicMock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    head = _push_pr_branch(origin, "fix: a (#10)", "feat: b (#11)")
    _pr_is(forge, read_issue, head)
    assert _run("batch-check", "--pr", "50") == 0
    assert f"Batch check passed for PR 50 at {head}" in capsys.readouterr().out
    read_issue.assert_called_once_with(SLUG, 50, require_body=True)


def test_batch_check_on_a_forge_refuses_a_closes_in_another_repo(
    forge_clone: Path,
    origin: Path,
    forge: ForgeFake,
    read_issue: MagicMock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    head = _push_pr_branch(origin, "fix: a (#10)", "feat: b (#11)")
    _pr_is(forge, read_issue, head, body="## Issue Linkage\n\nCloses acme/other#10\nCloses #11\n")
    assert _run("batch-check", "--pr", FORGE_PR) == 1
    err = capsys.readouterr().err
    assert f"batch-check: PR {FORGE_PR}: " in err
    assert "an issue in another repo" in err


def test_batch_check_on_a_forge_refuses_a_pr_row_with_no_base(
    forge_clone: Path,
    origin: Path,
    forge: ForgeFake,
    read_issue: MagicMock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    head = _push_pr_branch(origin, "fix: a (#10)", "feat: b (#11)")
    _pr_is(forge, read_issue, head)
    forge.pulls[50]["base"]["ref"] = ""
    assert _run("batch-check", "--pr", FORGE_PR) == 1
    assert "no base in the forge's PR row" in capsys.readouterr().err


def test_batch_check_on_a_forge_refuses_a_pr_row_with_no_head_commit(
    forge_clone: Path,
    origin: Path,
    forge: ForgeFake,
    read_issue: MagicMock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _push_pr_branch(origin, "fix: a (#10)", "feat: b (#11)")
    forge.add_pull(50, head=_PR_BRANCH, head_sha="not-a-sha")
    assert _run("batch-check", "--pr", FORGE_PR) == 1
    assert "no head commit in the forge's PR row" in capsys.readouterr().err


def test_batch_check_on_a_forge_refuses_a_pr_the_forge_does_not_have(
    forge_clone: Path, forge: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run("batch-check", "--pr", FORGE_PR) == 1
    assert f"batch-check: cannot read PR {FORGE_PR}:" in capsys.readouterr().err


def test_batch_check_on_a_forge_refuses_a_github_pr_url(
    forge_clone: Path, forge: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run("batch-check", "--pr", "https://github.com/acme/tools/pull/50") == 1
    assert "neither a PR number nor a PR URL on this forge" in capsys.readouterr().err


def test_batch_check_on_a_forge_refuses_a_missing_forge_credential(
    forge_clone: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_credential() -> ForgejoClient:
        raise ForgeCredentialError("no forge token")

    monkeypatch.setattr(forge_pr_flow, "forge_client", no_credential)
    assert _run("batch-check", "--pr", FORGE_PR) == 1
    err = capsys.readouterr().err
    assert f"batch-check: cannot read PR {FORGE_PR}:" in err
    assert "no forge token" in err


def test_batch_check_on_a_forge_refuses_a_clone_whose_origin_names_no_repo(
    forge_clone: Path,
    origin: Path,
    forge: ForgeFake,
    read_issue: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    head = _push_pr_branch(origin, "fix: a (#10)", "feat: b (#11)")
    _pr_is(forge, read_issue, head)
    _origin_url(monkeypatch, f"{ORIGIN}only-owner")
    assert _run("batch-check", "--pr", FORGE_PR) == 1
    assert "its origin remote is not a forge repository" in capsys.readouterr().err


def test_batch_check_on_a_forge_refuses_another_repos_clone(
    forge_clone: Path,
    origin: Path,
    forge: ForgeFake,
    read_issue: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    head = _push_pr_branch(origin, "fix: a (#10)", "feat: b (#11)")
    _pr_is(forge, read_issue, head)
    _origin_url(monkeypatch, f"{ORIGIN}{OWNER}/other.git")
    assert _run("batch-check", "--pr", FORGE_PR) == 1
    assert f"PR {FORGE_PR} is in {SLUG}, but this is a clone of {OWNER}/other" in (
        capsys.readouterr().err
    )


# -- report-ready on a forge -----------------------------------------------------------


def test_report_ready_on_a_forge_clone_pushes_through_git_read_output(
    forge_clone: Path,
    origin: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _git(forge_clone, "checkout", "-b", _PR_BRANCH)
    _commit(forge_clone, "f0.txt", "feat: one thing")
    pushes: list[tuple[str, ...]] = []
    real = vrg_pr_workflow.git.read_output

    def spy(*args: str) -> str:
        if args[:1] == ("push",):
            pushes.append(args)
        return real(*args)

    monkeypatch.setattr(vrg_pr_workflow.git, "read_output", spy)
    with (
        patch(_RULES),
        patch(f"{_WF}.GitHubTransport"),
        patch(f"{_WF}.pr_path.open_develop_pr_url", return_value=None),
        patch(f"{_WF}.planning_close.find", return_value=None),
        patch(f"{_WF}.epics.non_task_ref_kind", return_value=None),
        patch(f"{_WF}.epics.is_operational_task", return_value=False),
        patch(f"{_WF}.epics.unbuildable_parent_kind", return_value=None),
    ):
        assert (
            _run("report-ready", "--issue", "10", "--title", "t", "--summary", "s", "--notes", "n")
            == 0
        )
    assert pushes == [("push", "-u", "origin", f"refs/heads/{_PR_BRANCH}:refs/heads/{_PR_BRANCH}")]
    assert _git(origin, "rev-parse", "--verify", f"refs/heads/{_PR_BRANCH}")


# -- the best-effort guards on a forge ---------------------------------------------------


def _forge_repo_unknown(*_args: object) -> str:
    raise forge_pr_flow.ForgeFlowError("cannot tell which repo this clone is: no forge repo")


def test_guards_defer_when_the_forge_repo_cannot_be_told(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(forge_pr_flow, "current_repo", _forge_repo_unknown)
    assert vrg_pr_workflow._reject_cross_repo_issue("#10") is None
    assert vrg_pr_workflow._reject_non_task_issue("#10") is None
    assert vrg_pr_workflow._reject_operational_issue("#10") is None
    assert vrg_pr_workflow._reject_queue_issue("#10") is None
    assert "could not check whether --issue (#10) is a queue item" in capsys.readouterr().err
    preview = vrg_pr_workflow._planning_close_preview("#10")
    assert preview is not None
    assert "could not check whether #10 is an epic's documentation task" in preview["unknown"]


def test_cross_repo_guard_compares_with_the_forge_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(forge_pr_flow, "current_repo", lambda: SLUG)
    vrg_pr_workflow._reject_cross_repo_issue("#10")
    with pytest.raises(vrg_pr_workflow.WorkflowError, match="is in a different repo than this PR"):
        vrg_pr_workflow._reject_cross_repo_issue("acme/other#10")


def test_guards_read_the_epics_readers_with_the_forge_repo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(forge_pr_flow, "current_repo", lambda: SLUG)
    with (
        patch(f"{_WF}.epics.non_task_ref_kind", return_value=None) as non_task,
        patch(f"{_WF}.epics.is_operational_task", return_value=False) as operational,
        patch(f"{_WF}.epics.unbuildable_parent_kind", return_value=None) as queue,
        patch(f"{_WF}.planning_close.find", return_value=None),
    ):
        vrg_pr_workflow._reject_non_task_issue("#10")
        vrg_pr_workflow._reject_operational_issue("#10")
        vrg_pr_workflow._reject_queue_issue("#10")
        assert vrg_pr_workflow._planning_close_preview("#10") is None
    for reader in (non_task, operational, queue):
        reader.assert_called_once_with("#10", default_repo=SLUG)
