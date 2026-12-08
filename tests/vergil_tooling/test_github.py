"""Tests for vergil_tooling.lib.github."""

from __future__ import annotations

import http.client
import io
import json
import logging
import socket
import ssl
import subprocess
import time
import urllib.error
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock, patch

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from tests.vergil_tooling.test_app_token import REPO, SLUG, Clock, FakeGitHub, _pem
from vergil_tooling.lib import epics, github
from vergil_tooling.lib.app_token import (
    UPSTREAM_REFRESH_PERMISSIONS,
    AppCredentials,
    AppTokenSource,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from tests.vergil_tooling.conftest import FakeApp

_real_gh_env = github._gh_env


@pytest.fixture(autouse=True)
def _no_credential_injection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("vergil_tooling.lib.github._gh_env", lambda: None)
    github._token_cache.clear()
    github._installation_cache = None
    github._warned_stale_links.clear()
    github._warned_no_installation.clear()
    monkeypatch.delenv(github.CHECKS_TIMEOUT_ENV, raising=False)
    monkeypatch.delenv(github.ORPHAN_GRACE_ENV, raising=False)


def _completed(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def test_run_delegates_to_subprocess() -> None:
    with patch("vergil_tooling.lib.retry.subprocess.run") as mock_run:
        mock_run.return_value = _completed()
        github.run("pr", "list")
    mock_run.assert_called_once_with(
        ("gh", "pr", "list"), check=True, capture_output=True, text=True
    )


def test_run_prints_captured_output(capsys: pytest.CaptureFixture[str]) -> None:
    with patch("vergil_tooling.lib.retry.subprocess.run") as mock_run:
        mock_run.return_value = _completed(stdout="PR merged\n", stderr="warning\n")
        github.run("pr", "merge")
    captured = capsys.readouterr()
    assert "PR merged" in captured.out
    assert "warning" in captured.err


def test_run_without_echo_drops_stdout_keeps_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    with patch("vergil_tooling.lib.retry.subprocess.run") as mock_run:
        mock_run.return_value = _completed(stdout="https://x/issues/1\n", stderr="warning\n")
        github.run("issue", "edit", echo=False)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "warning" in captured.err


def test_read_output_returns_stripped_stdout() -> None:
    with patch("vergil_tooling.lib.retry.subprocess.run") as mock_run:
        mock_run.return_value = _completed(stdout="  result\n")
        assert github.read_output("pr", "view") == "result"
    mock_run.assert_called_once_with(
        ("gh", "pr", "view"), check=True, text=True, capture_output=True
    )


def test_missing_token_error_raised_on_gh_token_signature() -> None:
    err = subprocess.CalledProcessError(
        4,
        ("gh", "repo", "view"),
        output="",
        stderr=(
            "gh: To use GitHub CLI in a GitHub Actions workflow, set the "
            "GH_TOKEN environment variable.\n"
        ),
    )
    with (
        patch("vergil_tooling.lib.retry.subprocess.run", side_effect=err),
        pytest.raises(github.MissingGitHubTokenError),
    ):
        github.read_output("repo", "view")


def test_generic_gh_error_is_not_a_missing_token_error() -> None:
    err = subprocess.CalledProcessError(
        1, ("gh", "repo", "view"), output="", stderr="HTTP 404: Not Found\n"
    )
    with (
        patch("vergil_tooling.lib.retry.subprocess.run", side_effect=err),
        pytest.raises(github.GitHubAPIError) as excinfo,
    ):
        github.read_output("repo", "view")
    assert not isinstance(excinfo.value, github.MissingGitHubTokenError)


def test_missing_token_message_is_actionable() -> None:
    msg = github.missing_token_message("vrg-roadmap")
    assert "vrg-roadmap" in msg
    assert "GH_TOKEN" in msg
    assert "github.token" in msg


def test_current_org_returns_remote_owner() -> None:
    with patch("vergil_tooling.lib.github.current_repo", return_value="logical-minds-foundry/docs"):
        assert github.current_org() == "logical-minds-foundry"


def test_current_repo_reads_the_cwd_remote_by_default() -> None:
    with patch("vergil_tooling.lib.github.read_output", return_value="o/r") as mock_read:
        assert github.current_repo() == "o/r"
    assert mock_read.call_args.args[:2] == ("repo", "view")


def test_current_repo_resolves_an_explicit_checkout() -> None:
    """``cwd`` resolves another checkout's repo without changing directory."""
    with (
        patch("vergil_tooling.lib.github.detect_org", return_value="logical-minds-foundry"),
        patch("vergil_tooling.lib.github._run_with_retry") as mock_run,
    ):
        mock_run.return_value = subprocess.CompletedProcess(
            args=["gh"], returncode=0, stdout="logical-minds-foundry/docs\n", stderr=""
        )
        assert github.current_repo(cwd="/clones/docs") == "logical-minds-foundry/docs"
    assert mock_run.call_args.args[0][:3] == ("gh", "repo", "view")
    assert mock_run.call_args.kwargs["cwd"] == "/clones/docs"
    assert mock_run.call_args.kwargs["check"] is True


def test_current_repo_mints_the_token_for_the_clones_org(
    fake_app: FakeApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clone in another org gets that org's token, not the process cwd's (#3463).

    The process sits in a ``cwd-org`` checkout; the clone is in ``target-org``.
    A ``cwd-org`` token cannot see a private ``target-org`` repo, so the
    ``gh repo view`` must run under the clone's installation.
    """
    monkeypatch.setattr(github, "_gh_env", _real_gh_env)
    fake_app.cwd_org = "cwd-org"
    fake_app.clone_orgs = {"/clones/private": "target-org"}
    owners: list[str] = []

    def _run(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        owners.append(fake_app.token_owner())
        return _completed(stdout="target-org/private\n")

    with patch("vergil_tooling.lib.github._run_with_retry", side_effect=_run):
        assert github.current_repo(cwd="/clones/private") == "target-org/private"
    assert owners == ["target-org"]
    # The scope ends with the call: the process cwd's org is the default again.
    assert fake_app.token_owner() == "cwd-org"


def test_current_repo_fails_loudly_when_the_clones_org_is_undetectable(
    fake_app: FakeApp,
) -> None:
    """No GitHub remote in the clone raises; it never uses the process cwd's org."""
    fake_app.cwd_org = "cwd-org"
    with (
        patch("vergil_tooling.lib.github._run_with_retry") as mock_run,
        pytest.raises(ValueError, match="cannot determine the GitHub owner of /clones/bare"),
    ):
        github.current_repo(cwd="/clones/bare")
    mock_run.assert_not_called()


def test_current_repo_fails_loudly_when_the_clones_org_has_no_installation(
    fake_app: FakeApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clone whose org the App is not installed on raises, never falls back."""
    monkeypatch.setattr(github, "_gh_env", _real_gh_env)
    fake_app.cwd_org = "cwd-org"
    fake_app.clone_orgs = {"/clones/foreign": "foreign-org"}

    def _run(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        github._gh_env()
        return _completed(stdout="foreign-org/repo\n")

    with (
        patch("vergil_tooling.lib.github._run_with_retry", side_effect=_run),
        pytest.raises(github.NoInstallationError),
    ):
        github.current_repo(cwd="/clones/foreign")


def test_create_pr_returns_url() -> None:
    with patch(
        "vergil_tooling.lib.github.read_output", return_value="https://github.com/pr/1"
    ) as mock_read:
        url = github.create_pr(base="main", title="title", body_file="body.md")
    assert url == "https://github.com/pr/1"
    assert "--head" not in mock_read.call_args.args


def test_create_pr_passes_head_when_given() -> None:
    """The relay path opens a PR from outside the branch's worktree, so it must
    pass --head to name the source branch explicitly."""
    with patch(
        "vergil_tooling.lib.github.read_output", return_value="https://github.com/pr/2"
    ) as mock_read:
        url = github.create_pr(base="main", title="title", body_file="body.md", head="feature/x")
    assert url == "https://github.com/pr/2"
    args = mock_read.call_args.args
    assert "--head" in args
    assert args[args.index("--head") + 1] == "feature/x"


def test_create_pr_passes_labels() -> None:
    """Labels are applied at creation so the PR is never visible unlabelled."""
    with patch(
        "vergil_tooling.lib.github.read_output", return_value="https://github.com/pr/3"
    ) as mock_read:
        github.create_pr(
            base="develop", title="t", body_file="/b", labels=["dependency-update", "x"]
        )
    assert mock_read.call_args.args[-4:] == ("--label", "dependency-update", "--label", "x")


def test_create_pr_passes_repo_when_given() -> None:
    """A caller outside any checkout of the repo names it with --repo."""
    with patch(
        "vergil_tooling.lib.github.read_output", return_value="https://github.com/o/r/pull/4"
    ) as mock_read:
        github.create_pr(repo="o/r", base="develop", title="t", body_file="/b", head="h")
    args = mock_read.call_args.args
    assert args[args.index("--repo") + 1] == "o/r"


def test_create_pr_omits_repo_by_default() -> None:
    with patch("vergil_tooling.lib.github.read_output", return_value="u") as mock_read:
        github.create_pr(base="main", title="t", body_file="/b")
    assert "--repo" not in mock_read.call_args.args


def test_create_pr_without_retry_runs_once() -> None:
    """``retry=False`` runs gh pr create once, even on a transient error (#4696)."""
    failed = subprocess.CompletedProcess(("gh",), 1, stdout="", stderr="HTTP 502: Bad Gateway")
    with (
        patch("vergil_tooling.lib.github.read_output") as mock_read,
        patch("vergil_tooling.lib.github.subprocess.run", return_value=failed) as mock_run,
        pytest.raises(github.GitHubAPIError, match="Bad Gateway"),
    ):
        github.create_pr(base="develop", title="t", body_file="/b", head="h", retry=False)
    mock_read.assert_not_called()
    mock_run.assert_called_once()
    cmd = mock_run.call_args.args[0]
    assert cmd[:3] == ("gh", "pr", "create")
    assert cmd[cmd.index("--head") + 1] == "h"


def test_create_pr_without_retry_returns_url() -> None:
    done = subprocess.CompletedProcess(("gh",), 0, stdout="https://github.com/o/r/pull/5\n")
    with patch("vergil_tooling.lib.github.subprocess.run", return_value=done):
        url = github.create_pr(base="develop", title="t", body_file="/b", retry=False)
    assert url == "https://github.com/o/r/pull/5"


def test_create_pr_without_retry_passes_the_token_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("vergil_tooling.lib.github._gh_env", lambda: {"GH_TOKEN": "x"})
    done = subprocess.CompletedProcess(("gh",), 0, stdout="u")
    with patch("vergil_tooling.lib.github.subprocess.run", return_value=done) as mock_run:
        github.create_pr(base="develop", title="t", body_file="/b", retry=False)
    assert mock_run.call_args.kwargs["env"] == {"GH_TOKEN": "x"}


def test_create_pr_without_retry_missing_token() -> None:
    failed = subprocess.CompletedProcess(
        ("gh",), 4, stdout="", stderr="set the GH_TOKEN environment variable"
    )
    with (
        patch("vergil_tooling.lib.github.subprocess.run", return_value=failed),
        pytest.raises(github.MissingGitHubTokenError),
    ):
        github.create_pr(base="develop", title="t", body_file="/b", retry=False)


def test_create_issue_returns_url_and_builds_command() -> None:
    with patch(
        "vergil_tooling.lib.github.read_output",
        return_value="https://github.com/org/repo/issues/123",
    ) as mock_read:
        url = github.create_issue(
            repo="org/repo", title="T", body_file="body.md", labels=["bug", "epic"]
        )
    assert url == "https://github.com/org/repo/issues/123"
    args = mock_read.call_args.args
    assert args[:2] == ("issue", "create")
    assert "--repo" in args and "org/repo" in args
    assert "--title" in args and "T" in args
    assert "--body-file" in args and "body.md" in args
    assert args.count("--label") == 2


def test_create_issue_uses_inline_body_when_no_file() -> None:
    with patch("vergil_tooling.lib.github.read_output", return_value="url") as mock_read:
        github.create_issue(repo="org/repo", title="T", body="hello")
    args = mock_read.call_args.args
    assert "--body" in args and "hello" in args
    assert "--body-file" not in args


def test_create_issue_includes_assignees() -> None:
    with patch("vergil_tooling.lib.github.read_output", return_value="url") as mock_read:
        github.create_issue(repo="org/repo", title="T", assignees=["alice", "bob"])
    args = mock_read.call_args.args
    assert args.count("--assignee") == 2
    assert "alice" in args and "bob" in args


def test_edit_pr_body_passes_body_via_file() -> None:
    """edit_pr_body writes the body to a temp file and passes it to gh."""
    captured: dict[str, str] = {}

    def fake_run(*args: str) -> None:
        assert args[:3] == ("pr", "edit", "https://github.com/pr/1")
        assert args[3] == "--body-file"
        captured["body"] = Path(args[4]).read_text()

    with patch("vergil_tooling.lib.github.run", side_effect=fake_run):
        github.edit_pr_body("https://github.com/pr/1", body="# Pull Request\n\nnew body\n")
    assert captured["body"] == "# Pull Request\n\nnew body\n"


def test_edit_pr_body_cleans_up_temp_file() -> None:
    paths: list[Path] = []

    def fake_run(*args: str) -> None:
        paths.append(Path(args[4]))

    with patch("vergil_tooling.lib.github.run", side_effect=fake_run):
        github.edit_pr_body("123", body="# Pull Request\n\nno linkage\n")
    assert paths and not paths[0].exists()


@pytest.mark.parametrize("line", ["Closes #1", "Ref owner/repo#2", "Fixes #3"])
def test_edit_pr_body_refuses_a_body_with_closing_lines(line: str) -> None:
    with (
        patch("vergil_tooling.lib.github.run") as run,
        patch("vergil_tooling.lib.github.read_json") as read,
        pytest.raises(github.ClosingLineError, match="carries closing lines") as excinfo,
    ):
        github.edit_pr_body("123", body=f"# Pull Request\n\n{line}\n")
    assert line in str(excinfo.value)
    assert "vrg-submit-pr" in str(excinfo.value)
    run.assert_not_called()
    read.assert_not_called()


def test_run_completed_true_when_status_completed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        github, "read_json", lambda *a, **k: {"status": "completed", "conclusion": "success"}
    )
    assert github.run_completed("o/r", "31101639453") is True


def test_run_completed_false_when_in_progress(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github, "read_json", lambda *a, **k: {"status": "in_progress"})
    assert github.run_completed("o/r", "31101639453") is False


@pytest.mark.parametrize("payload", [None, ["completed"], {}, {"status": None}, {"status": ""}])
def test_run_completed_rejects_a_response_with_no_status(
    monkeypatch: pytest.MonkeyPatch, payload: object
) -> None:
    # Never "not completed" for a response with no run status (#4058).
    monkeypatch.setattr(github, "read_json", lambda *a, **k: payload)
    with pytest.raises(github.GitHubAPIError, match="no run status"):
        github.run_completed("o/r", "31101639453")


def test_run_completed_queries_run_status_in_the_given_repo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The run is looked up in its own repo, never the cwd's (#3829)."""
    calls: list[tuple[str, ...]] = []

    def fake_read_json(*args: str) -> dict[str, object]:
        calls.append(args)
        return {"status": "completed"}

    monkeypatch.setattr(github, "read_json", fake_read_json)
    github.run_completed("vergil-project/vergil-tooling", "999")
    assert calls == [
        ("run", "view", "999", "--repo", "vergil-project/vergil-tooling", "--json", "status")
    ]


def test_head_workflow_runs_reads_every_run_on_the_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The runs of the #1324 head: the cancelled run and the newer run that replaced it (#4692)."""
    calls: list[tuple[str, str | None, str | None]] = []

    def fake_paginated(endpoint: str, key: str | None = None, *, jq: str | None = None) -> list:
        calls.append((endpoint, key, jq))
        return [
            {
                "id": 44336022050,
                "workflow_id": 276918787,
                "event": "pull_request",
                "status": "queued",
                "conclusion": "",
            },
            {
                "id": 44335987154,
                "workflow_id": 276918787,
                "event": "pull_request",
                "status": "completed",
                "conclusion": "cancelled",
            },
        ]

    monkeypatch.setattr(github, "read_json_paginated", fake_paginated)
    runs = github.head_workflow_runs("vergil-project/.github", "5b32ced")

    assert runs == {
        44336022050: github.WorkflowRun(44336022050, 276918787, "pull_request", "queued", ""),
        44335987154: github.WorkflowRun(
            44335987154, 276918787, "pull_request", "completed", "cancelled"
        ),
    }
    [(endpoint, key, jq)] = calls
    assert endpoint == "repos/vergil-project/.github/actions/runs?head_sha=5b32ced"
    assert key == "workflow_runs"
    assert jq is not None
    assert "workflow_id" in jq


@pytest.mark.parametrize(
    "item",
    [
        None,
        {"id": "1", "workflow_id": 2, "event": "push", "status": "queued", "conclusion": ""},
        {"id": 1, "workflow_id": None, "event": "push", "status": "queued", "conclusion": ""},
        {"id": 1, "workflow_id": 2, "event": "push", "status": None, "conclusion": ""},
        {"id": 1, "workflow_id": 2, "event": "push", "status": "queued"},
    ],
)
def test_head_workflow_runs_rejects_a_malformed_run(
    monkeypatch: pytest.MonkeyPatch, item: object
) -> None:
    # Never skipped as if the run were not there (#4058).
    monkeypatch.setattr(github, "read_json_paginated", lambda *a, **k: [item])
    with pytest.raises(github.GitHubAPIError, match="a workflow run is"):
        github.head_workflow_runs("o/r", "abc")


def test_actions_run_of_reads_repo_and_run_id() -> None:
    link = "https://github.com/vergil-project/vergil-tooling/actions/runs/40694126522/job/7"
    assert github.actions_run_of(link) == ("vergil-project/vergil-tooling", "40694126522")


def test_actions_run_of_none_for_a_non_actions_link() -> None:
    assert github.actions_run_of("https://github.com/o/r/runs/5") is None
    assert github.actions_run_of("") is None


def test_actions_run_of_rejects_an_actions_link_without_a_repo() -> None:
    with pytest.raises(ValueError, match="cannot read the repository"):
        github.actions_run_of("/actions/runs/999/job/1")


def test_actions_run_of_rejects_an_actions_link_on_another_host() -> None:
    """A run on a host other than github.com is never looked up on github.com."""
    with pytest.raises(ValueError, match="cannot read the repository"):
        github.actions_run_of("https://ghe.example.com/o/r/actions/runs/999/job/1")


def test_orphaned_check_names_probes_the_run_in_the_links_repo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A PR in another repo has its runs probed there, not in the cwd's repo (#3829)."""
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        github,
        "pr_checks",
        lambda pr: [
            {
                "name": "docs / docs",
                "bucket": "pending",
                "state": "IN_PROGRESS",
                "link": "https://github.com/vergil-project/vergil-tooling/actions/runs/40694126522/job/7",
            },
        ],
    )

    def fake_read_json(*args: str) -> dict[str, object]:
        calls.append(args)
        return {"status": "completed"}

    monkeypatch.setattr(github, "read_json", fake_read_json)
    assert github.orphaned_check_names(
        "https://github.com/vergil-project/vergil-tooling/pull/3782"
    ) == ["docs / docs"]
    assert calls == [
        (
            "run",
            "view",
            "40694126522",
            "--repo",
            "vergil-project/vergil-tooling",
            "--json",
            "status",
        )
    ]


def test_running_check_runs_names_only_checks_whose_job_is_in_progress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Slow, not stuck (#4200): only a check whose own job is in progress is listed.

    The run is not consulted: run 1 is uncompleted for all three of its jobs,
    but a queued job, and a completed one, are not running checks.
    """
    reads: list[tuple[str, str]] = []
    statuses = {"10": "in_progress", "11": "queued", "12": "completed", "20": "waiting"}

    def fake_job_status(repo: str, job_id: str) -> str:
        reads.append((repo, job_id))
        return statuses[job_id]

    monkeypatch.setattr(github, "job_status", fake_job_status)
    monkeypatch.setattr(github, "run_completed", lambda r, i: pytest.fail("the run is not read"))
    pending = [
        ("images / build (amd64)", "https://github.com/o/r/actions/runs/1/job/10"),
        ("images / build (arm64)", "https://github.com/o/r/actions/runs/1/job/11"),
        ("quality / matrix", "https://github.com/o/r/actions/runs/1/job/12"),
        ("deploy", "https://github.com/o/r/actions/runs/2/job/20"),
        ("bad job id", "https://github.com/o/r/actions/runs/3/job/not-a-number"),
        ("CodeQL", "https://github.com/o/r/runs/5"),
        ("no link", ""),
    ]
    assert github.running_check_runs(pending) == [
        ("images / build (amd64)", "https://github.com/o/r/actions/runs/1"),
    ]
    # Every Actions job is read; app-posted, link-less and unparseable ones never.
    assert reads == [("o/r", "10"), ("o/r", "11"), ("o/r", "12"), ("o/r", "20")]


def test_running_check_runs_propagates_a_read_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(repo: str, job_id: str) -> str:
        raise github.GitHubAPIError(1, ("gh", "api", job_id), stderr="HTTP 500")

    monkeypatch.setattr(github, "job_status", broken)
    with pytest.raises(github.GitHubAPIError, match="HTTP 500"):
        github.running_check_runs([("test / unit", "https://github.com/o/r/actions/runs/1/job/2")])


def test_job_status_reads_the_jobs_api(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []

    def fake_read_json(*args: str) -> dict[str, object]:
        calls.append(args)
        return {"status": "in_progress", "conclusion": None}

    monkeypatch.setattr(github, "read_json", fake_read_json)
    assert github.job_status("o/r", "77") == "in_progress"
    assert calls == [("api", "repos/o/r/actions/jobs/77")]


@pytest.mark.parametrize("payload", [{}, {"status": ""}, {"status": 3}, ["not", "an", "object"]])
def test_job_status_rejects_a_response_without_a_status(
    monkeypatch: pytest.MonkeyPatch, payload: object
) -> None:
    monkeypatch.setattr(github, "read_json", lambda *a: payload)
    with pytest.raises(github.GitHubAPIError):
        github.job_status("o/r", "77")


def test_orphaned_check_names_flags_completed_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        github,
        "pr_checks",
        lambda pr: [
            {
                "name": "docs / docs",
                "bucket": "pending",
                "state": "IN_PROGRESS",
                "link": "https://github.com/o/r/actions/runs/999/job/1",
            },
            {
                "name": "quality / common",
                "bucket": "pass",
                "state": "SUCCESS",
                "link": "https://github.com/o/r/actions/runs/999/job/2",
            },
        ],
    )
    monkeypatch.setattr(github, "run_completed", lambda repo, rid: True)
    assert github.orphaned_check_names("934") == ["docs / docs"]


def test_orphaned_check_names_ignores_running_and_app_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        github,
        "pr_checks",
        lambda pr: [
            {
                "name": "docs / docs",
                "bucket": "pending",
                "state": "IN_PROGRESS",
                "link": "https://github.com/o/r/actions/runs/999/job/1",
            },
            {
                "name": "CodeQL",
                "bucket": "pending",
                "state": "IN_PROGRESS",
                "link": "https://github.com/o/r/runs/5",  # app-posted: no /actions/runs
            },
        ],
    )
    monkeypatch.setattr(github, "run_completed", lambda repo, rid: False)
    assert github.orphaned_check_names("934") == []


def test_orphaned_check_names_parses_run_id_from_link(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(
        github,
        "pr_checks",
        lambda pr: [
            {
                "name": "docs / docs",
                "bucket": "pending",
                "state": "IN_PROGRESS",
                "link": "https://github.com/o/r/actions/runs/31101639453/job/77",
            },
        ],
    )
    monkeypatch.setattr(github, "run_completed", lambda repo, rid: bool(seen.append(rid)) or True)
    github.orphaned_check_names("934")
    assert seen == ["31101639453"]


def test_all_checks_terminal_true_when_no_pending(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        github,
        "pr_checks",
        lambda pr: [
            {"name": "a", "bucket": "pass", "state": "SUCCESS", "link": ""},
            {"name": "b", "bucket": "fail", "state": "FAILURE", "link": ""},
        ],
    )
    assert github.all_checks_terminal("934") is True


def test_all_checks_terminal_false_when_pending(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        github,
        "pr_checks",
        lambda pr: [
            {"name": "a", "bucket": "pending", "state": "IN_PROGRESS", "link": ""},
        ],
    )
    assert github.all_checks_terminal("934") is False


def test_all_checks_terminal_false_when_no_checks_registered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Zero registered checks (freshly-created PR) must NOT read as terminal — the
    # vacuous all([]) short-circuit was the finalize registration-race bug (#2623).
    monkeypatch.setattr(github, "pr_checks", lambda pr: [])
    assert github.all_checks_terminal("934") is False


def test_wait_for_checks_does_not_return_early_on_zero_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Regression (#2623): with no checks registered yet, the waiter must keep
    # polling until checks appear, then return once they are terminal — not
    # return immediately on the empty set.
    check_batches = iter([[], [], [{"name": "a", "bucket": "pass", "state": "S", "link": ""}]])
    monkeypatch.setattr(github, "pr_checks", lambda pr: next(check_batches))
    sleeps: list[int] = []
    monkeypatch.setattr(github.time, "sleep", lambda s: sleeps.append(s))
    github.wait_for_checks("934", poll_interval=5, poll_timeout=1000, required=())
    assert sleeps == [5, 5]  # waited through the two zero-check polls


def _stub_checks(monkeypatch: pytest.MonkeyPatch, terminal: Callable[[], bool]) -> None:
    """Drive wait_for_checks' terminal verdict directly; no required checks."""
    monkeypatch.setattr(github, "pr_checks", lambda pr: [])
    monkeypatch.setattr(github, "_checks_terminal", lambda checks, required: terminal())


def test_wait_for_checks_returns_when_all_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_checks(monkeypatch, lambda: True)
    # must not consult orphan logic or raise when everything is terminal
    monkeypatch.setattr(
        github,
        "orphaned_check_names",
        lambda pr: pytest.fail("orphan check must not run when all terminal"),
    )
    assert github.wait_for_checks("934", poll_timeout=0, poll_interval=0, required=()) is None


def test_wait_for_checks_raises_on_orphan(monkeypatch: pytest.MonkeyPatch) -> None:
    # checks never all-terminal; timeout elapses; orphan detected
    _stub_checks(monkeypatch, lambda: False)
    monkeypatch.setattr(github, "orphaned_check_names", lambda pr: ["docs / docs"])
    with pytest.raises(github.OrphanedCheckError, match="docs / docs"):
        github.wait_for_checks("934", poll_timeout=0, poll_interval=0, required=())


def test_wait_for_checks_timeout_without_orphan_raises_api_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # pending but nothing orphaned (e.g. app-posted status still running)
    _stub_checks(monkeypatch, lambda: False)
    monkeypatch.setattr(github, "orphaned_check_names", lambda pr: [])
    with pytest.raises(github.GitHubAPIError, match="still pending"):
        github.wait_for_checks("934", poll_timeout=0, poll_interval=0, required=())


def test_wait_for_checks_polls_until_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    terminal_states = iter([False, False, True])
    sleeps: list[int] = []
    _stub_checks(monkeypatch, lambda: next(terminal_states))
    monkeypatch.setattr(github.time, "sleep", lambda s: sleeps.append(s))
    github.wait_for_checks("934", poll_interval=7, poll_timeout=1000, required=())
    assert sleeps == [7, 7]


def test_wait_for_checks_default_ceiling_is_4500_and_polls_past_1800(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Regressions: the default pending-checks ceiling was 180s — shorter than
    # normal CI — so merely-running checks hard-failed the finalize merge
    # (#2809); then 1800s, shorter than a vergil-containers full image-tree
    # build (36.5 min, #4200). With the ceiling now 4500s, the waiter must keep
    # polling past both old ceilings and raise the *plain* timeout only at the
    # 4500s deadline (checks never terminal, nothing orphaned — e.g. an
    # app-posted status still running).
    assert github._POLL_TIMEOUT_SECS == 4500
    _stub_checks(monkeypatch, lambda: False)
    monkeypatch.setattr(github, "orphaned_check_names", lambda pr: [])
    # Fake monotonic clock, no real sleeping: deadline = 0 + 4500. The polls at
    # t=200 and t=2200 are *past the old 180s and 1800s ceilings* yet must NOT
    # raise; the deadline is only reached at t=4500.
    clock = iter([0.0, 200.0, 2200.0, 4500.0])
    monkeypatch.setattr(github.time, "monotonic", lambda: next(clock))
    sleeps: list[int] = []
    monkeypatch.setattr(github.time, "sleep", lambda s: sleeps.append(s))
    with pytest.raises(github.GitHubAPIError, match="still pending after 4500s"):
        github.wait_for_checks("934", required=())
    # Exactly two polls happened before the 4500s deadline — either old ceiling
    # would have raised at one of them instead.
    assert sleeps == [github._POLL_INTERVAL_SECS, github._POLL_INTERVAL_SECS]


def _rollup_node(name: str, run_id: int | None, workflow: str = "CI") -> dict[str, str]:
    """A statusCheckRollup CheckRun node with an Actions run link (or none)."""
    details = (
        f"https://github.com/o/r/actions/runs/{run_id}/job/{run_id}"
        if run_id is not None
        else "https://github.com/o/r/actions/runs/"  # no /job/ → unresolvable run id
    )
    return {
        "__typename": "CheckRun",
        "name": name,
        "workflowName": workflow,
        "detailsUrl": details,
    }


def test_failed_check_names_returns_failing_checks() -> None:
    payload = json.dumps(
        [
            {"name": "security / codeql", "bucket": "fail"},
            {"name": "build", "bucket": "pass"},
            {"name": "security / semgrep", "bucket": "fail"},
            {"name": "optional-lint", "bucket": "skipping"},
        ]
    )
    # Both failing checks are on the sole (latest) run, so nothing is superseded.
    rollup = json.dumps(
        [_rollup_node("security / codeql", 10), _rollup_node("security / semgrep", 10)]
    )
    with patch("vergil_tooling.lib.retry.subprocess.run") as mock_run:
        mock_run.side_effect = [
            _completed(returncode=8, stdout=payload),
            _completed(returncode=0, stdout=rollup),
        ]
        result = github.failed_check_names("https://github.com/pr/1")
    assert result == ["security / codeql", "security / semgrep"]
    assert mock_run.call_args_list[0].args[0] == (
        "gh",
        "pr",
        "checks",
        "https://github.com/pr/1",
        "--json",
        "name,bucket,link",
    )


def test_failed_check_names_skips_rollup_when_nothing_failing() -> None:
    # When no check is in a failed bucket, the second (statusCheckRollup) call is
    # not made — the happy path stays a single gh invocation.
    payload = json.dumps([{"name": "build", "bucket": "pass"}])
    with patch("vergil_tooling.lib.retry.subprocess.run") as mock_run:
        mock_run.return_value = _completed(returncode=0, stdout=payload)
        assert github.failed_check_names("https://github.com/pr/1") == []
    assert mock_run.call_count == 1


def test_failed_check_names_empty_when_all_pass() -> None:
    payload = json.dumps(
        [
            {"name": "build", "bucket": "pass"},
            {"name": "optional-lint", "bucket": "skipping"},
        ]
    )
    with patch("vergil_tooling.lib.retry.subprocess.run") as mock_run:
        mock_run.return_value = _completed(returncode=0, stdout=payload)
        assert github.failed_check_names("https://github.com/pr/1") == []


def test_failed_check_names_blocks_latest_run_cancel() -> None:
    # A cancel on the latest (only) run of its workflow is a real failure.
    payload = json.dumps([{"name": "deploy", "bucket": "cancel"}])
    rollup = json.dumps([_rollup_node("deploy", 500, workflow="CD")])
    with patch("vergil_tooling.lib.retry.subprocess.run") as mock_run:
        mock_run.side_effect = [
            _completed(returncode=8, stdout=payload),
            _completed(returncode=0, stdout=rollup),
        ]
        assert github.failed_check_names("https://github.com/pr/1") == ["deploy"]


def test_failed_check_names_ignores_superseded_cancelled_check() -> None:
    # Regression (#2897): a commit carrying a green latest run plus a cancelled
    # check-run from a *superseded* earlier run (the unexpanded-matrix name that
    # never appears on the latest run) must not block the merge. GitHub reports
    # such a PR MERGEABLE/CLEAN; the gate must agree.
    payload = json.dumps(
        [
            {"name": "test / unit / 3.12", "bucket": "pass"},
            {"name": "test / unit / ${{ matrix.version }}", "bucket": "cancel"},
        ]
    )
    rollup = json.dumps(
        [
            _rollup_node("test / unit / 3.12", 200),  # latest run
            _rollup_node("test / unit / ${{ matrix.version }}", 100),  # superseded
        ]
    )
    with patch("vergil_tooling.lib.retry.subprocess.run") as mock_run:
        mock_run.side_effect = [
            _completed(returncode=8, stdout=payload),
            _completed(returncode=0, stdout=rollup),
        ]
        assert github.failed_check_names("https://github.com/pr/1") == []


def test_failed_check_names_superseded_filter_covers_edge_nodes() -> None:
    # Exercises the superseded-name resolver's branches: a non-CheckRun status
    # context is skipped; a check-run with no resolvable run id is treated as
    # live (kept); a name present only on an older run is superseded (dropped);
    # a name on the latest run is kept.
    payload = json.dumps(
        [
            {"name": "orphan", "bucket": "cancel"},  # no run id → live, still blocks
            {"name": "stale", "bucket": "cancel"},  # only on older run → dropped
            {"name": "live-pass", "bucket": "pass"},
        ]
    )
    rollup = json.dumps(
        [
            {"__typename": "StatusContext", "context": "external"},  # skipped
            _rollup_node("orphan", None),  # unresolvable run id → live
            _rollup_node("stale", 1),  # superseded by run 2
            _rollup_node("live-pass", 2),  # latest run
        ]
    )
    with patch("vergil_tooling.lib.retry.subprocess.run") as mock_run:
        mock_run.side_effect = [
            _completed(returncode=8, stdout=payload),
            _completed(returncode=0, stdout=rollup),
        ]
        assert github.failed_check_names("https://github.com/pr/1") == ["orphan"]


def test_superseded_check_names_handles_null_rollup() -> None:
    # gh exports an absent statusCheckRollup as null: nothing is superseded.
    with patch("vergil_tooling.lib.github.read_json", return_value=None):
        assert github._superseded_check_names("https://github.com/pr/1") == set()


@pytest.mark.parametrize("rollup", [{"nodes": []}, "text", [None], ["node"]])
def test_superseded_check_names_rejects_a_malformed_rollup(rollup: object) -> None:
    # Any other shape raises rather than read as "nothing superseded" (#4058).
    with (
        patch("vergil_tooling.lib.github.read_json", return_value=rollup),
        pytest.raises(github.GitHubAPIError, match="unexpected response shape"),
    ):
        github._superseded_check_names("https://github.com/pr/1")


def test_failed_check_names_raises_on_empty_output() -> None:
    with (
        patch("vergil_tooling.lib.retry.subprocess.run") as mock_run,
        pytest.raises(github.GitHubAPIError),
    ):
        mock_run.return_value = _completed(returncode=1, stdout="", stderr="boom")
        github.failed_check_names("https://github.com/pr/1")


def test_failed_check_names_tolerates_no_checks_reported() -> None:
    # Regression (#2623): empty output with gh's "no checks reported" stderr is a
    # freshly-created-PR / head-moved race, not a failure. It must yield no failing
    # checks rather than raising and crashing the finalize merge gate.
    with patch("vergil_tooling.lib.retry.subprocess.run") as mock_run:
        mock_run.return_value = _completed(
            returncode=1,
            stdout="",
            stderr="no checks reported on the 'feature/x' branch",
        )
        assert github.failed_check_names("https://github.com/pr/1") == []


def test_pr_checks_returns_parsed_checks() -> None:
    payload = json.dumps(
        [
            {"name": "build", "bucket": "pass", "state": "SUCCESS", "link": "https://x/1"},
            {"name": "deploy", "bucket": "pending", "state": "IN_PROGRESS", "link": "https://x/2"},
        ]
    )
    with (
        patch("vergil_tooling.lib.retry.subprocess.run") as mock_run,
        # The pending check consults statusCheckRollup (#3170); nothing concluded.
        patch.object(github, "_rollup_check_runs", return_value={}),
    ):
        mock_run.return_value = _completed(returncode=8, stdout=payload)
        result = github.pr_checks("https://github.com/pr/1")
    assert result == [
        {"name": "build", "bucket": "pass", "state": "SUCCESS", "link": "https://x/1"},
        {"name": "deploy", "bucket": "pending", "state": "IN_PROGRESS", "link": "https://x/2"},
    ]
    mock_run.assert_called_once_with(
        ("gh", "pr", "checks", "https://github.com/pr/1", "--json", "name,bucket,state,link"),
        check=False,
        text=True,
        capture_output=True,
    )


def test_pr_checks_empty_when_no_checks_reported() -> None:
    with patch("vergil_tooling.lib.retry.subprocess.run") as mock_run:
        mock_run.return_value = _completed(
            returncode=1, stdout="", stderr="no checks reported on the 'feature/x' branch"
        )
        assert github.pr_checks("https://github.com/pr/1") == []


def test_pr_checks_raises_on_empty_output_without_no_checks_message() -> None:
    with (
        patch("vergil_tooling.lib.retry.subprocess.run") as mock_run,
        pytest.raises(github.GitHubAPIError),
    ):
        mock_run.return_value = _completed(returncode=1, stdout="", stderr="boom")
        github.pr_checks("https://github.com/pr/1")


# --- Transient retry for gh pr checks (#3151) ---
#
# ``gh pr checks`` exits non-zero for failing/pending checks (check state, not an
# error), so these helpers run it with check=False. A transient GitHub blip (no
# JSON, transient stderr) must still be retried; a check-state exit never is.

_BLIP = "HTTP 502 Bad Gateway"
_CHECKS_JSON = json.dumps(
    [{"name": "build", "bucket": "pass", "state": "SUCCESS", "link": "https://x/1"}]
)


@pytest.mark.parametrize(
    ("helper", "expected"),
    [(github.pr_checks, json.loads(_CHECKS_JSON)), (github.failed_check_names, [])],
)
def test_pr_check_helpers_retry_transient_blip_then_succeed(
    helper: Callable[[str], object], expected: object
) -> None:
    with (
        patch(
            "vergil_tooling.lib.github.subprocess.run",
            side_effect=[
                _completed(returncode=1, stderr=_BLIP),
                _completed(returncode=1, stderr="gh: unexpected EOF"),
                _completed(returncode=0, stdout=_CHECKS_JSON),
            ],
        ) as mock_run,
        patch("vergil_tooling.lib.github.time.sleep") as mock_sleep,
        patch("vergil_tooling.lib.retry.random.random", return_value=0.5),
    ):
        result = helper("https://github.com/pr/1")
    assert result == expected  # the third attempt's answer, not an error
    assert mock_run.call_count == 3
    assert mock_sleep.call_count == 2


@pytest.mark.parametrize("helper", [github.pr_checks, github.failed_check_names])
def test_pr_check_helpers_fail_loudly_after_retry_budget(
    helper: Callable[[str], object],
) -> None:
    with (
        patch(
            "vergil_tooling.lib.github.subprocess.run",
            return_value=_completed(returncode=1, stderr=_BLIP),
        ) as mock_run,
        patch("vergil_tooling.lib.github.time.sleep") as mock_sleep,
        patch("vergil_tooling.lib.retry.random.random", return_value=0.5),
        pytest.raises(github.GitHubAPIError, match="502 Bad Gateway"),
    ):
        helper("https://github.com/pr/1")
    assert mock_run.call_count == github.retry.MAX_RETRIES + 1
    assert mock_sleep.call_count == github.retry.MAX_RETRIES


@pytest.mark.parametrize("helper", [github.pr_checks, github.failed_check_names])
@pytest.mark.parametrize("returncode", [1, 8])
def test_pr_check_helpers_never_retry_check_state_exit(
    helper: Callable[[str], object], returncode: int
) -> None:
    # Failing (1) / pending (8) checks exit non-zero but carry JSON. Even when
    # stderr happens to contain a transient-looking phrase, the JSON is the answer.
    payload = json.dumps(
        [{"name": "build", "bucket": "pending", "state": "IN_PROGRESS", "link": "https://x/1"}]
    )
    with (
        patch(
            "vergil_tooling.lib.github.subprocess.run",
            return_value=_completed(returncode=returncode, stdout=payload, stderr="timeout"),
        ) as mock_run,
        patch("vergil_tooling.lib.github.time.sleep") as mock_sleep,
        # A pending check consults statusCheckRollup (#3170); nothing concluded here.
        patch("vergil_tooling.lib.github._rollup_check_runs", return_value={}),
    ):
        helper("https://github.com/pr/1")
    assert mock_run.call_count == 1
    mock_sleep.assert_not_called()


@pytest.mark.parametrize("helper", [github.pr_checks, github.failed_check_names])
def test_pr_check_helpers_never_retry_no_checks_reported(
    helper: Callable[[str], object],
) -> None:
    with (
        patch(
            "vergil_tooling.lib.github.subprocess.run",
            return_value=_completed(returncode=1, stderr="no checks reported on 'x'"),
        ) as mock_run,
        patch("vergil_tooling.lib.github.time.sleep") as mock_sleep,
    ):
        assert helper("https://github.com/pr/1") == []
    assert mock_run.call_count == 1
    mock_sleep.assert_not_called()


@pytest.mark.parametrize("helper", [github.pr_checks, github.failed_check_names])
def test_pr_check_helpers_never_retry_non_transient_error(
    helper: Callable[[str], object],
) -> None:
    with (
        patch(
            "vergil_tooling.lib.github.subprocess.run",
            return_value=_completed(returncode=1, stderr="HTTP 404 Not Found"),
        ) as mock_run,
        patch("vergil_tooling.lib.github.time.sleep") as mock_sleep,
        pytest.raises(github.GitHubAPIError, match="404 Not Found"),
    ):
        helper("https://github.com/pr/1")
    assert mock_run.call_count == 1
    mock_sleep.assert_not_called()


def test_pr_checks_surfaces_missing_token_error() -> None:
    stderr = (
        "gh: To use GitHub CLI in a GitHub Actions workflow, set the GH_TOKEN environment variable."
    )
    with (
        patch(
            "vergil_tooling.lib.github.subprocess.run",
            return_value=_completed(returncode=4, stderr=stderr),
        ),
        pytest.raises(github.MissingGitHubTokenError),
    ):
        github.pr_checks("https://github.com/pr/1")


@pytest.mark.parametrize("helper", [github.pr_checks, github.failed_check_names])
def test_pr_check_helpers_raise_on_empty_output_with_zero_exit(
    helper: Callable[[str], object],
) -> None:
    with (
        patch("vergil_tooling.lib.github.subprocess.run", return_value=_completed()),
        pytest.raises(github.GitHubAPIError),
    ):
        helper("https://github.com/pr/1")


def test_run_tolerating_injects_gh_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("vergil_tooling.lib.github._gh_env", lambda: {"GH_TOKEN": "t"})
    with patch(
        "vergil_tooling.lib.github.subprocess.run",
        return_value=_completed(returncode=0, stdout=_CHECKS_JSON),
    ) as mock_run:
        github.pr_checks("https://github.com/pr/1")
    assert mock_run.call_args.kwargs["env"] == {"GH_TOKEN": "t"}


def _http_ok(body: str) -> str:
    """The stdout of ``gh api graphql -i`` for a 200 answer: status, headers, blank line, *body*."""
    return f"HTTP/2.0 200 OK\r\nContent-Type: application/json\r\n\r\n{body}"


def test_graphql_returns_the_data_object() -> None:
    payload = _http_ok(json.dumps({"data": {"node": {"id": "N"}}}))
    with patch("vergil_tooling.lib.github.read_output", return_value=payload) as mock_read:
        assert github.graphql("query", id="N", n=3) == {"node": {"id": "N"}}
    args = mock_read.call_args.args
    assert args[:5] == ("api", "graphql", "-i", "-f", "query=query")
    assert args[5:] == ("-f", "id=N", "-F", "n=3")


def test_graphql_raises_on_errors() -> None:
    payload = _http_ok(json.dumps({"data": None, "errors": [{"message": "boom"}]}))
    with (
        patch("vergil_tooling.lib.github.read_output", return_value=payload),
        pytest.raises(RuntimeError, match="GraphQL errors"),
    ):
        github.graphql("query")


@pytest.mark.parametrize("payload", [{}, {"data": None}, {"data": []}, [], None])
def test_graphql_rejects_a_response_with_no_data_object(payload: object) -> None:
    # Never {} for a response with no data: that reads as "nothing found" (#4058).
    with (
        patch(
            "vergil_tooling.lib.github.read_output",
            return_value=_http_ok(json.dumps(payload)),
        ),
        pytest.raises(RuntimeError, match="no data object"),
    ):
        github.graphql("query")


def test_graphql_rejects_a_response_with_no_http_headers() -> None:
    # A body with no status line and header block cannot be split, so it fails loudly (#5541).
    with (
        patch(
            "vergil_tooling.lib.github.read_output",
            return_value=json.dumps({"data": {"ok": 1}}),
        ) as mock_read,
        pytest.raises(RuntimeError, match="gh api -i"),
    ):
        github.graphql("query")
    assert mock_read.call_count == 1  # not retried, not read as an answer


_RATE_LIMITED = (
    "GraphQL: API rate limit exceeded for installation ID 1. (https://api.github.com/graphql)"
)
_RESET_EPOCH = 1060  # 1970-01-01T00:17:40Z, 60s after the clock below
_NOW = 1000.0


def _rate_limit_error() -> github.GitHubAPIError:
    return github.GitHubAPIError(1, ["gh", "api", "graphql"], stderr=_RATE_LIMITED)


def _gql_outcomes(outcomes: list[Any], reset: str = str(_RESET_EPOCH)) -> Callable[..., str]:
    """A ``read_output`` fake: the reset read gives *reset*; GraphQL calls take *outcomes*."""
    remaining = iter(outcomes)

    def read(*args: str) -> str:
        if args[:2] == ("api", "rate_limit"):
            return reset
        outcome = next(remaining)
        if isinstance(outcome, BaseException):
            raise outcome
        assert isinstance(outcome, str)
        return _http_ok(outcome)  # a GraphQL answer's body, as gh api graphql -i prints it

    return read


@pytest.fixture
def rate_clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Fake the clock and record every wait the rate-limit path makes, instead of sleeping."""
    pauses: list[float] = []
    monkeypatch.setattr(github, "_epoch_now", lambda: _NOW)
    monkeypatch.setattr(github.retry, "pause", pauses.append)
    monkeypatch.delenv(github.RATE_LIMIT_ENV, raising=False)
    return pauses


def test_graphql_waits_for_the_reported_reset_then_succeeds(rate_clock: list[float]) -> None:
    read = _gql_outcomes([_rate_limit_error(), json.dumps({"data": {"ok": 1}})])
    with patch("vergil_tooling.lib.github.read_output", side_effect=read) as mock_read:
        assert github.graphql("query") == {"ok": 1}
    # 60s to the reset plus the margin, then one retry.
    assert rate_clock == [60 + github._RATE_LIMIT_MARGIN_SECS]
    assert mock_read.call_args_list[1].args == (
        "api",
        "rate_limit",
        "--jq",
        ".resources.graphql.reset",
    )


def test_graphql_reset_beyond_the_bound_fails_loudly_with_the_reset_time(
    rate_clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(github.RATE_LIMIT_ENV, "30")
    with (
        patch(
            "vergil_tooling.lib.github.read_output",
            side_effect=_gql_outcomes([_rate_limit_error()]),
        ),
        pytest.raises(github.GraphQLRateLimitError, match=r"1970-01-01T00:17:40Z.*30s bound"),
    ):
        github.graphql("query")
    assert rate_clock == []  # raised at once, without sleeping


def test_graphql_total_wait_is_bounded_across_retries(
    rate_clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The first wait (65s) fits the 100s bound; the second would total 130s.
    monkeypatch.setenv(github.RATE_LIMIT_ENV, "100")
    outcomes = [_rate_limit_error(), _rate_limit_error()]
    with (
        patch("vergil_tooling.lib.github.read_output", side_effect=_gql_outcomes(outcomes)),
        pytest.raises(github.GraphQLRateLimitError, match="100s bound"),
    ):
        github.graphql("query")
    assert rate_clock == [65.0]


@pytest.mark.parametrize("reset", ["", "null", "soon"])
def test_graphql_unreadable_reset_falls_back_to_backoff(
    rate_clock: list[float], monkeypatch: pytest.MonkeyPatch, reset: str
) -> None:
    monkeypatch.setattr(github.retry, "compute_delay", lambda attempt: 2.0 + attempt)
    read = _gql_outcomes([_rate_limit_error(), json.dumps({"data": {"ok": 1}})], reset=reset)
    with patch("vergil_tooling.lib.github.read_output", side_effect=read):
        assert github.graphql("query") == {"ok": 1}
    assert rate_clock == [2.0]


def test_graphql_failed_reset_read_falls_back_to_backoff(
    rate_clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(github.retry, "compute_delay", lambda attempt: 3.0)
    outcomes: list[object] = [_rate_limit_error(), json.dumps({"data": {"ok": 1}})]
    gql = _gql_outcomes(outcomes)

    def read(*args: str) -> str:
        if args[:2] == ("api", "rate_limit"):
            raise github.GitHubAPIError(1, list(args), stderr="HTTP 500: boom")
        return gql(*args)

    with patch("vergil_tooling.lib.github.read_output", side_effect=read):
        assert github.graphql("query") == {"ok": 1}
    assert rate_clock == [3.0]


def test_graphql_missing_token_on_the_reset_read_propagates(rate_clock: list[float]) -> None:
    missing = github.MissingGitHubTokenError(1, ["gh"], stderr="gh_token environment variable")
    gql = _gql_outcomes([_rate_limit_error()])

    def read(*args: str) -> str:
        if args[:2] == ("api", "rate_limit"):
            raise missing
        return gql(*args)

    with (
        patch("vergil_tooling.lib.github.read_output", side_effect=read),
        pytest.raises(github.MissingGitHubTokenError),
    ):
        github.graphql("query")
    assert rate_clock == []


_SECONDARY_LIMITED = (
    "GraphQL: You have exceeded a secondary rate limit. Please wait a few minutes before "
    "you try again. (https://api.github.com/graphql)"
)


def _secondary_error(retry_after: str = "30") -> github.GitHubAPIError:
    stderr = f"Retry-After: {retry_after}\n{_SECONDARY_LIMITED}"
    return github.GitHubAPIError(1, ["gh", "api", "graphql"], stderr=stderr)


def _reset_reads(mock_read: Any) -> list[object]:
    return [c for c in mock_read.call_args_list if c.args[:2] == ("api", "rate_limit")]


def test_graphql_secondary_limit_waits_the_retry_after_interval(rate_clock: list[float]) -> None:
    read = _gql_outcomes([_secondary_error("30"), json.dumps({"data": {"ok": 1}})])
    with patch("vergil_tooling.lib.github.read_output", side_effect=read) as mock_read:
        assert github.graphql("query") == {"ok": 1}
    # The reported interval, exactly, then one retry; the primary reset is not read.
    assert rate_clock == [30.0]
    assert _reset_reads(mock_read) == []


def _secondary_refusal_on_stdout(headers: str) -> github.GitHubAPIError:
    """A refusal as ``gh api graphql -i`` leaves it: the headers on stdout, gh's message on stderr.

    gh prints no response headers on stderr, so the ``Retry-After`` is only in *stdout* (#5541).
    """
    stdout = f"HTTP/2.0 403 Forbidden\r\n{headers}Content-Type: application/json\r\n\r\n"
    stdout += json.dumps({"message": _SECONDARY_LIMITED})
    return github.GitHubAPIError(
        1, ["gh", "api", "graphql"], output=stdout, stderr=_SECONDARY_LIMITED
    )


def test_graphql_secondary_limit_reads_retry_after_from_the_stdout_headers(
    rate_clock: list[float],
) -> None:
    refusal = _secondary_refusal_on_stdout("Retry-After: 45\r\n")
    read = _gql_outcomes([refusal, json.dumps({"data": {"ok": 1}})])
    with patch("vergil_tooling.lib.github.read_output", side_effect=read) as mock_read:
        assert github.graphql("query") == {"ok": 1}
    # The header's interval, exactly, then one retry; the primary reset is not read.
    assert rate_clock == [45.0]
    assert _reset_reads(mock_read) == []
    assert "-i" in mock_read.call_args_list[0].args


def test_graphql_secondary_limit_with_headers_but_no_retry_after_falls_back_to_backoff(
    rate_clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(github.retry, "compute_delay", lambda attempt: 4.0 + attempt)
    refusal = _secondary_refusal_on_stdout("X-Ratelimit-Remaining: 0\r\n")
    read = _gql_outcomes([refusal, json.dumps({"data": {"ok": 1}})])
    with patch("vergil_tooling.lib.github.read_output", side_effect=read) as mock_read:
        assert github.graphql("query") == {"ok": 1}
    assert rate_clock == [4.0]
    assert _reset_reads(mock_read) == []


def test_graphql_secondary_interval_beyond_the_bound_fails_loudly(
    rate_clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(github.RATE_LIMIT_ENV, "20")
    with (
        patch(
            "vergil_tooling.lib.github.read_output",
            side_effect=_gql_outcomes([_secondary_error("30")]),
        ),
        pytest.raises(
            github.GraphQLRateLimitError,
            match=r"secondary rate limit with Retry-After of 30s.*20s bound",
        ),
    ):
        github.graphql("query")
    assert rate_clock == []  # raised at once, without sleeping


def test_graphql_secondary_total_wait_is_bounded_across_retries(
    rate_clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The first wait (60s) fits the 100s bound; the second would total 120s.
    monkeypatch.setenv(github.RATE_LIMIT_ENV, "100")
    outcomes = [_secondary_error("60"), _secondary_error("60")]
    with (
        patch("vergil_tooling.lib.github.read_output", side_effect=_gql_outcomes(outcomes)),
        pytest.raises(github.GraphQLRateLimitError, match="Retry-After of 60s.*100s bound"),
    ):
        github.graphql("query")
    assert rate_clock == [60.0]


def test_graphql_secondary_limit_without_retry_after_falls_back_to_backoff(
    rate_clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(github.retry, "compute_delay", lambda attempt: 2.0 + attempt)
    no_header = github.GitHubAPIError(1, ["gh", "api", "graphql"], stderr=_SECONDARY_LIMITED)
    read = _gql_outcomes([no_header, json.dumps({"data": {"ok": 1}})])
    with patch("vergil_tooling.lib.github.read_output", side_effect=read) as mock_read:
        assert github.graphql("query") == {"ok": 1}
    assert rate_clock == [2.0]
    assert _reset_reads(mock_read) == []


def test_graphql_secondary_limit_still_limited_after_the_retries_fails_loudly(
    rate_clock: list[float],
) -> None:
    outcomes: list[object] = [_secondary_error("1") for _ in range(github.retry.MAX_RETRIES + 1)]
    with (
        patch("vergil_tooling.lib.github.read_output", side_effect=_gql_outcomes(outcomes)),
        pytest.raises(github.GraphQLRateLimitError, match="still exceeded after 4 retries"),
    ):
        github.graphql("query")
    assert rate_clock == [1.0] * github.retry.MAX_RETRIES


def test_epoch_now_is_the_wall_clock() -> None:
    assert abs(github._epoch_now() - time.time()) < 60


def test_graphql_still_limited_after_the_retries_fails_loudly(
    rate_clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(github.retry, "compute_delay", lambda attempt: 1.0)
    outcomes: list[object] = [_rate_limit_error() for _ in range(github.retry.MAX_RETRIES + 1)]
    with (
        patch(
            "vergil_tooling.lib.github.read_output",
            side_effect=_gql_outcomes(outcomes, reset="null"),
        ),
        pytest.raises(github.GraphQLRateLimitError, match="still exceeded after 4 retries"),
    ):
        github.graphql("query")
    assert rate_clock == [1.0] * github.retry.MAX_RETRIES


def test_graphql_rate_limit_error_is_still_a_github_api_error() -> None:
    # verify_token_is_app and the epic-home probes catch GitHubAPIError; the error keeps that type.
    assert issubclass(github.GraphQLRateLimitError, github.GitHubAPIError)


def test_graphql_bad_wait_bound_fails_loudly(
    rate_clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(github.RATE_LIMIT_ENV, "soon")
    with (
        patch(
            "vergil_tooling.lib.github.read_output",
            side_effect=_gql_outcomes([_rate_limit_error()]),
        ),
        pytest.raises(ValueError, match="VRG_RATE_LIMIT_MAX_WAIT_SECS must be a positive"),
    ):
        github.graphql("query")
    assert rate_clock == []


@pytest.mark.parametrize(
    ("stdout", "body"),
    [
        ('HTTP/2.0 200 OK\r\nContent-Type: application/json\r\n\r\n{"data": {}}', '{"data": {}}'),
        ("HTTP/1.1 200 OK\nX-Ratelimit-Remaining: 9\n\n[1, 2]", "[1, 2]"),
        ("HTTP/2.0 200 OK\r\n\r\n", ""),
        ("HTTP/2.0 200 OK\n\r\nbody", "body"),
    ],
)
def test_graphql_body_is_what_follows_the_headers(stdout: str, body: str) -> None:
    assert github._graphql_body(stdout) == body


@pytest.mark.parametrize(
    "stdout",
    [
        '{"data": {"ok": 1}}',  # no -i: the body alone, no status line
        "",
        "HTTP/2.0 200 OK\r\nContent-Type: application/json",  # headers, no blank line
        'HTTP/2.0 200 OK\nContent-Type: application/json\n{"data": {}}',  # no blank line
        'Content-Type: application/json\r\n\r\n{"data": {}}',  # no status line first
        'garbage\r\n\r\n{"data": {}}',
    ],
)
def test_graphql_body_rejects_a_response_it_cannot_split(stdout: str) -> None:
    with pytest.raises(RuntimeError, match="gh api -i"):
        github._graphql_body(stdout)


def test_graphql_other_errors_are_unchanged(rate_clock: list[float]) -> None:
    original = github.GitHubAPIError(1, ["gh"], stderr="HTTP 404: Not Found")
    with (
        patch("vergil_tooling.lib.github.read_output", side_effect=original) as mock_read,
        pytest.raises(github.GitHubAPIError) as caught,
    ):
        github.graphql("query")
    assert caught.value is original
    assert mock_read.call_count == 1  # no reset read, no retry
    assert rate_clock == []


def test_post_check_run_posts_completed_check() -> None:
    with patch("vergil_tooling.lib.github.write_json") as mock_write:
        github.post_check_run(
            "owner/repo",
            name="vergil-audit/approved",
            head_sha="abc123",
            conclusion="success",
            title="Approved",
            summary="Looks good.",
        )
    mock_write.assert_called_once_with(
        "POST",
        "repos/owner/repo/check-runs",
        {
            "name": "vergil-audit/approved",
            "head_sha": "abc123",
            "status": "completed",
            "conclusion": "success",
            "output": {"title": "Approved", "summary": "Looks good."},
        },
    )


def test_mergeable_returns_conflicting() -> None:
    with patch("vergil_tooling.lib.github.read_output", return_value="CONFLICTING"):
        assert github.mergeable("https://github.com/pr/1") == "CONFLICTING"


def test_merge_state_status_returns_clean() -> None:
    with patch("vergil_tooling.lib.github.read_output", return_value="CLEAN"):
        assert github.merge_state_status("https://github.com/pr/1") == "CLEAN"


def test_merge_state_status_returns_behind() -> None:
    with patch("vergil_tooling.lib.github.read_output", return_value="BEHIND"):
        assert github.merge_state_status("https://github.com/pr/1") == "BEHIND"


def test_merge_status_returns_both_fields() -> None:
    with patch(
        "vergil_tooling.lib.github.read_json",
        return_value={"mergeStateStatus": "BLOCKED", "reviewDecision": "REVIEW_REQUIRED"},
    ):
        result = github.merge_status("https://github.com/pr/1")
    assert result == {"mergeStateStatus": "BLOCKED", "reviewDecision": "REVIEW_REQUIRED"}


def test_merge_status_with_empty_review_decision() -> None:
    with patch(
        "vergil_tooling.lib.github.read_json",
        return_value={"mergeStateStatus": "BLOCKED", "reviewDecision": ""},
    ):
        result = github.merge_status("https://github.com/pr/1")
    assert result == {"mergeStateStatus": "BLOCKED", "reviewDecision": ""}


def test_merge_status_raises_on_non_dict_response() -> None:
    with (
        patch("vergil_tooling.lib.github.read_json", return_value=[]),
        pytest.raises(github.GitHubAPIError),
    ):
        github.merge_status("https://github.com/pr/1")


def _gh_update_branch(pr_view: object) -> tuple[list[tuple[str, ...]], Callable[..., str]]:
    """A fake ``read_output`` answering ``gh pr view`` with *pr_view* and recording calls.

    ``gh repo view`` (the cwd's repo) answers a different repo from the PR's,
    so a lookup that consults the cwd instead of the PR is caught (#3976).
    """
    calls: list[tuple[str, ...]] = []

    def fake(*args: str) -> str:
        calls.append(args)
        if args[:2] == ("pr", "view"):
            return json.dumps(pr_view)
        if args[:2] == ("repo", "view"):
            return "cwd-org/cwd-repo"
        return ""

    return calls, fake


def test_update_branch_uses_the_prs_repo_not_the_cwds() -> None:
    pr = "https://github.com/acme/repo/pull/42"
    calls, fake = _gh_update_branch({"number": 42, "url": pr})
    with patch("vergil_tooling.lib.github.read_output", side_effect=fake):
        github.update_branch(pr)
    assert calls == [
        ("pr", "view", pr, "--json", "number,url"),
        ("api", "repos/acme/repo/pulls/42/update-branch", "-X", "PUT"),
    ]


def test_update_branch_bare_number_takes_the_repo_gh_resolved() -> None:
    calls, fake = _gh_update_branch(
        {"number": 7, "url": "https://github.com/cwd-org/cwd-repo/pull/7"}
    )
    with patch("vergil_tooling.lib.github.read_output", side_effect=fake):
        github.update_branch("7")
    assert calls == [
        ("pr", "view", "7", "--json", "number,url"),
        ("api", "repos/cwd-org/cwd-repo/pulls/7/update-branch", "-X", "PUT"),
    ]


def _gh_update_rebase(
    node_id: str, response: object
) -> tuple[list[tuple[str, ...]], Callable[..., str]]:
    """A fake ``read_output`` for update_branch_rebase: the node ID, then the mutation."""
    calls: list[tuple[str, ...]] = []

    def fake(*args: str) -> str:
        calls.append(args)
        if args[:2] == ("pr", "view"):
            return node_id
        return _http_ok(json.dumps(response))

    return calls, fake


def test_update_branch_rebase_calls_the_rebase_mutation_with_the_expected_head() -> None:
    response = {"data": {"updatePullRequestBranch": {"pullRequest": {"headRefOid": "new"}}}}
    calls, fake = _gh_update_rebase("PR_node1", response)
    pr = "https://github.com/acme/repo/pull/42"
    with patch("vergil_tooling.lib.github.read_output", side_effect=fake):
        github.update_branch_rebase(pr, expected_head="abc123")
    assert calls[0] == ("pr", "view", pr, "--json", "id", "--jq", ".id")
    mutation = calls[1]
    assert mutation[:2] == ("api", "graphql")
    assert "updateMethod: REBASE" in mutation[4]
    assert "expectedHeadOid: $head" in mutation[4]
    assert mutation[5:] == ("-f", "id=PR_node1", "-f", "head=abc123")


def test_update_branch_rebase_refuses_without_a_node_id() -> None:
    calls, fake = _gh_update_rebase("", {})
    with (
        patch("vergil_tooling.lib.github.read_output", side_effect=fake),
        pytest.raises(github.GitHubAPIError, match="node ID"),
    ):
        github.update_branch_rebase("42", expected_head="abc123")
    assert len(calls) == 1


def test_update_branch_rebase_graphql_errors_raise_api_error() -> None:
    _calls, fake = _gh_update_rebase("PR_node1", {"data": None, "errors": [{"message": "boom"}]})
    with (
        patch("vergil_tooling.lib.github.read_output", side_effect=fake),
        pytest.raises(github.GitHubAPIError, match="update-branch by rebase failed.*boom"),
    ):
        github.update_branch_rebase("42", expected_head="abc123")


@pytest.mark.parametrize(
    "data",
    [{}, {"updatePullRequestBranch": None}, {"updatePullRequestBranch": {"pullRequest": {}}}],
)
def test_update_branch_rebase_refuses_a_response_with_no_updated_pr(data: object) -> None:
    _calls, fake = _gh_update_rebase("PR_node1", {"data": data})
    with (
        patch("vergil_tooling.lib.github.read_output", side_effect=fake),
        pytest.raises(github.GitHubAPIError, match="no updated pull request"),
    ):
        github.update_branch_rebase("42", expected_head="abc123")


def test_merge_without_match_head_is_unchanged() -> None:
    with patch("vergil_tooling.lib.github.run") as run:
        github.merge("42", strategy="squash")
    run.assert_called_once_with("pr", "merge", "--squash", "42")


def test_merge_with_match_head_pins_the_head_commit() -> None:
    with patch("vergil_tooling.lib.github.run") as run:
        github.merge("42", strategy="rebase", match_head="abc123")
    run.assert_called_once_with("pr", "merge", "--rebase", "--match-head-commit", "abc123", "42")


def test_admin_merge_passes_admin_with_the_pinned_head() -> None:
    with patch("vergil_tooling.lib.github.run") as run:
        github.merge("42", strategy="merge", match_head="abc123", admin=True)
    run.assert_called_once_with(
        "pr", "merge", "--merge", "--admin", "--match-head-commit", "abc123", "42"
    )


def test_admin_merge_without_a_pinned_head_is_refused() -> None:
    with (
        patch("vergil_tooling.lib.github.run") as run,
        pytest.raises(ValueError, match="pinned"),
    ):
        github.merge("42", strategy="merge", admin=True)
    run.assert_not_called()


@pytest.mark.parametrize(
    "pr_view",
    [
        [],
        {"number": 42},
        {"number": 42, "url": "https://example.com/acme/repo/pull/42"},
        {"url": "https://github.com/acme/repo/pull/42"},
    ],
)
def test_update_branch_fails_loud_without_the_prs_repo_and_number(pr_view: object) -> None:
    calls, fake = _gh_update_branch(pr_view)
    with (
        patch("vergil_tooling.lib.github.read_output", side_effect=fake),
        pytest.raises(github.GitHubAPIError, match="update-branch"),
    ):
        github.update_branch("https://github.com/acme/repo/pull/42")
    assert [call[:2] for call in calls] == [("pr", "view")]


def test_head_sha_returns_commit_sha() -> None:
    with patch(
        "vergil_tooling.lib.github.read_output",
        return_value="abc123def456",
    ) as mock_read:
        result = github.head_sha("https://github.com/pr/1")
    assert result == "abc123def456"
    mock_read.assert_called_once_with(
        "pr",
        "view",
        "https://github.com/pr/1",
        "--json",
        "headRefOid",
        "--jq",
        ".headRefOid",
    )


def test_pr_state_returns_state() -> None:
    with patch(
        "vergil_tooling.lib.github.read_output",
        return_value="MERGED",
    ) as mock_read:
        result = github.pr_state("https://github.com/pr/1")
    assert result == "MERGED"
    mock_read.assert_called_once_with(
        "pr",
        "view",
        "https://github.com/pr/1",
        "--json",
        "state",
        "--jq",
        ".state",
    )


def test_merge_delegates_to_gh() -> None:
    with patch("vergil_tooling.lib.github.run") as mock_run:
        github.merge("https://github.com/pr/1", strategy="merge")
    mock_run.assert_called_once_with("pr", "merge", "--merge", "https://github.com/pr/1")


def test_merge_squash_strategy() -> None:
    with patch("vergil_tooling.lib.github.run") as mock_run:
        github.merge("https://github.com/pr/1", strategy="squash")
    mock_run.assert_called_once_with("pr", "merge", "--squash", "https://github.com/pr/1")


def test_list_org_repos() -> None:
    with patch(
        "vergil_tooling.lib.github.read_json",
        return_value=[{"name": "tooling"}, {"name": ".github"}, {"name": "vm"}],
    ):
        assert github.list_org_repos("org") == ["tooling", ".github", "vm"]


@pytest.mark.parametrize("row", ["nope", {"id": 1}, {"name": ""}, {"name": 7}])
def test_list_org_repos_refuses_a_row_with_no_name(row: object) -> None:
    # A dropped row would read as a smaller fleet (#4058).
    with (
        patch("vergil_tooling.lib.github.read_json", return_value=[row, {"name": "keep"}]),
        pytest.raises(TypeError, match="row with no repo name"),
    ):
        github.list_org_repos("org")


@pytest.mark.parametrize("payload", [{"unexpected": True}, None, "text"])
def test_list_org_repos_rejects_a_non_list(payload: object) -> None:
    # Never [] for a response that is not a list: that reads as "no repos" (#4058).
    with (
        patch("vergil_tooling.lib.github.read_json", return_value=payload),
        pytest.raises(TypeError, match="expected a list"),
    ):
        github.list_org_repos("org")


def test_list_org_repos_passes_the_listing_limit() -> None:
    with patch("vergil_tooling.lib.github.read_json", return_value=[]) as mock_read:
        github.list_org_repos("org")
    args = mock_read.call_args.args
    assert args[args.index("--limit") + 1] == str(epics.LISTING_LIMIT)


def test_list_org_repos_below_the_limit_is_returned() -> None:
    rows = [{"name": f"r{i}"} for i in range(epics.LISTING_LIMIT - 1)]
    with patch("vergil_tooling.lib.github.read_json", return_value=rows):
        assert len(github.list_org_repos("org")) == epics.LISTING_LIMIT - 1


def test_list_org_repos_refuses_a_listing_at_the_limit() -> None:
    rows = [{"name": f"r{i}"} for i in range(epics.LISTING_LIMIT)]
    with (
        patch("vergil_tooling.lib.github.read_json", return_value=rows),
        pytest.raises(epics.EpicListTruncatedError, match="repo list of org"),
    ):
        github.list_org_repos("org")


def _project_row(name: str, *numbers: int) -> dict[str, object]:
    return {
        "nameWithOwner": name,
        "projectsV2": {"Nodes": [{"number": n} for n in numbers]},
    }


def test_list_project_repos() -> None:
    rows = [
        _project_row("acme/repo-b", 5),
        _project_row("acme/repo-a", 3, 5),
        _project_row("acme/other", 3),
        _project_row("acme/none"),
        {"nameWithOwner": "acme/no-projects"},
        "not-a-row",
    ]
    with patch("vergil_tooling.lib.github.read_json", return_value=rows) as mock_read:
        repos = github.list_project_repos("acme", "5")
    assert repos == ["acme/repo-a", "acme/repo-b"]
    args = mock_read.call_args.args
    assert args[:3] == ("repo", "list", "acme")
    assert args[args.index("--limit") + 1] == str(epics.LISTING_LIMIT)
    assert "--jq" not in args


def test_list_project_repos_empty() -> None:
    with patch("vergil_tooling.lib.github.read_json", return_value=[]):
        assert github.list_project_repos("acme", "5") == []


def test_list_project_repos_below_the_limit_is_returned() -> None:
    rows = [_project_row(f"acme/r{i}", 5) for i in range(epics.LISTING_LIMIT - 1)]
    with patch("vergil_tooling.lib.github.read_json", return_value=rows):
        assert len(github.list_project_repos("acme", "5")) == epics.LISTING_LIMIT - 1


def test_list_project_repos_refuses_a_listing_at_the_limit() -> None:
    rows = [_project_row(f"acme/r{i}") for i in range(epics.LISTING_LIMIT)]
    with (
        patch("vergil_tooling.lib.github.read_json", return_value=rows),
        pytest.raises(epics.EpicListTruncatedError, match="repo list of acme"),
    ):
        github.list_project_repos("acme", "5")


def test_list_project_repos_rejects_a_non_list() -> None:
    with (
        patch("vergil_tooling.lib.github.read_json", return_value={"unexpected": True}),
        pytest.raises(TypeError, match="expected a list"),
    ):
        github.list_project_repos("acme", "5")


def test_list_project_repos_rejects_a_non_numeric_project() -> None:
    with (
        patch("vergil_tooling.lib.github.read_json") as mock_read,
        pytest.raises(ValueError, match="GitHub Project number"),
    ):
        github.list_project_repos("acme", "5) or (true")
    mock_read.assert_not_called()


def test_read_json_returns_parsed_dict() -> None:
    payload = {"name": "test", "value": 42}
    cp = _completed(stdout=json.dumps(payload) + "\n")
    with patch("vergil_tooling.lib.retry.subprocess.run", return_value=cp):
        result = github.read_json("api", "repos/o/r")
    assert result == payload


def test_read_json_returns_parsed_list() -> None:
    payload = [{"id": 1}, {"id": 2}]
    cp = _completed(stdout=json.dumps(payload) + "\n")
    with patch("vergil_tooling.lib.retry.subprocess.run", return_value=cp):
        result = github.read_json("api", "repos/o/r/rulesets")
    assert result == payload


class TestReadJsonPaginated:
    """``read_json_paginated`` flattens every ``gh api --paginate`` page (#3160)."""

    def test_requests_every_page_at_100_per_page_as_a_get(self) -> None:
        cp = _completed(stdout=json.dumps({"artifacts": []}) + "\n")
        with patch("vergil_tooling.lib.retry.subprocess.run", return_value=cp) as mock_run:
            github.read_json_paginated("repos/o/r/actions/runs/1/artifacts", "artifacts")
        argv = mock_run.call_args.args[0]
        assert argv == (
            "gh",
            "api",
            "--paginate",
            "repos/o/r/actions/runs/1/artifacts?per_page=100",
        )
        # No -f/-F field: gh api would switch the GET to a POST (issue #2335).
        assert not {"-f", "-F", "--field", "--raw-field"} & set(argv)

    def test_appends_page_size_to_an_existing_query_string(self) -> None:
        cp = _completed(stdout=json.dumps({"workflow_runs": []}))
        with patch("vergil_tooling.lib.retry.subprocess.run", return_value=cp) as mock_run:
            github.read_json_paginated("repos/o/r/actions/runs?head_sha=abc", "workflow_runs")
        assert mock_run.call_args.args[0][-1] == (
            "repos/o/r/actions/runs?head_sha=abc&per_page=100"
        )

    def test_flattens_keyed_list_across_concatenated_pages(self) -> None:
        page1 = {"total_count": 3, "artifacts": [{"name": "a"}, {"name": "b"}]}
        page2 = {"total_count": 3, "artifacts": [{"name": "c"}]}
        # gh writes pages back to back, pretty-printed or compact.
        stdout = json.dumps(page1, indent=2) + json.dumps(page2) + "\n"
        with patch(
            "vergil_tooling.lib.retry.subprocess.run", return_value=_completed(stdout=stdout)
        ):
            result = github.read_json_paginated("repos/o/r/x", "artifacts")
        assert result == [{"name": "a"}, {"name": "b"}, {"name": "c"}]

    def test_flattens_bare_array_pages_without_a_key(self) -> None:
        stdout = json.dumps([{"id": 1}]) + "\n" + json.dumps([{"id": 2}, {"id": 3}])
        with patch(
            "vergil_tooling.lib.retry.subprocess.run", return_value=_completed(stdout=stdout)
        ):
            result = github.read_json_paginated("repos/o/r/releases")
        assert result == [{"id": 1}, {"id": 2}, {"id": 3}]

    def test_empty_output_is_an_empty_list(self) -> None:
        with patch("vergil_tooling.lib.retry.subprocess.run", return_value=_completed()):
            assert github.read_json_paginated("repos/o/r/releases") == []

    def test_page_missing_the_key_raises(self) -> None:
        stdout = json.dumps({"message": "weird"})
        with (
            patch(
                "vergil_tooling.lib.retry.subprocess.run",
                return_value=_completed(stdout=stdout),
            ),
            pytest.raises(ValueError, match="no 'artifacts' list"),
        ):
            github.read_json_paginated("repos/o/r/x", "artifacts")

    def test_keyed_page_that_is_not_an_object_raises(self) -> None:
        with (
            patch(
                "vergil_tooling.lib.retry.subprocess.run",
                return_value=_completed(stdout="[1, 2]"),
            ),
            pytest.raises(ValueError, match="no 'artifacts' list"),
        ):
            github.read_json_paginated("repos/o/r/x", "artifacts")

    def test_non_list_page_raises(self) -> None:
        with (
            patch(
                "vergil_tooling.lib.retry.subprocess.run",
                return_value=_completed(stdout=json.dumps({"artifacts": {"name": "a"}})),
            ),
            pytest.raises(ValueError, match="is not a list: dict"),
        ):
            github.read_json_paginated("repos/o/r/x", "artifacts")

    def test_retries_transient_errors(self) -> None:
        err = subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 502 Bad Gateway")
        ok = _completed(stdout=json.dumps({"artifacts": [{"name": "a"}]}))
        with (
            patch("vergil_tooling.lib.retry.subprocess.run", side_effect=[err, ok]) as mock_run,
            patch("vergil_tooling.lib.retry.time.sleep"),
            patch("vergil_tooling.lib.retry.random.random", return_value=0.5),
        ):
            assert github.read_json_paginated("repos/o/r/x", "artifacts") == [{"name": "a"}]
        assert mock_run.call_count == 2

    def test_jq_filter_is_passed_and_applied_per_page(self) -> None:
        stdout = json.dumps([{"id": 1}]) + "\n" + json.dumps([{"id": 2}])
        with patch(
            "vergil_tooling.lib.retry.subprocess.run", return_value=_completed(stdout=stdout)
        ) as mock_run:
            result = github.read_json_paginated("repos/o/r/x", jq="[.[] | {id}]")
        assert mock_run.call_args.args[0] == (
            "gh",
            "api",
            "--paginate",
            "repos/o/r/x?per_page=100",
            "--jq",
            "[.[] | {id}]",
        )
        assert result == [{"id": 1}, {"id": 2}]


class TestPostJsonOnce:
    """``post_json_once`` sends one POST and never retries (epic .github#517)."""

    def test_posts_body_via_stdin_and_returns_the_object(self) -> None:
        cp = _completed(stdout=json.dumps({"ghsa_id": "GHSA-aaaa-bbbb-cccc"}))
        with patch("vergil_tooling.lib.github.subprocess.run", return_value=cp) as mock_run:
            result = github.post_json_once("repos/o/r/x", {"k": "v"})
        assert result == {"ghsa_id": "GHSA-aaaa-bbbb-cccc"}
        mock_run.assert_called_once_with(
            ("gh", "api", "repos/o/r/x", "-X", "POST", "--input", "-"),
            input='{"k": "v"}',
            check=False,
            text=True,
            capture_output=True,
        )

    def test_passes_the_app_token_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(github, "_gh_env", lambda: {"GH_TOKEN": "t"})
        cp = _completed(stdout="{}")
        with patch("vergil_tooling.lib.github.subprocess.run", return_value=cp) as mock_run:
            github.post_json_once("repos/o/r/x", {})
        assert mock_run.call_args.kwargs["env"] == {"GH_TOKEN": "t"}

    def test_transient_failure_is_not_retried(self) -> None:
        cp = _completed(returncode=1, stderr="HTTP 502 Bad Gateway")
        with (
            # github and retry share subprocess.run, so a retry would be a 2nd call.
            patch("vergil_tooling.lib.github.subprocess.run", return_value=cp) as mock_run,
            patch("vergil_tooling.lib.retry.time.sleep"),
            pytest.raises(github.GitHubAPIError) as excinfo,
        ):
            github.post_json_once("repos/o/r/x", {})
        assert mock_run.call_count == 1
        assert excinfo.value.returncode == 1

    def test_missing_token_raises_the_distinct_error(self) -> None:
        cp = _completed(returncode=4, stderr="set the GH_TOKEN environment variable")
        with (
            patch("vergil_tooling.lib.github.subprocess.run", return_value=cp),
            pytest.raises(github.MissingGitHubTokenError),
        ):
            github.post_json_once("repos/o/r/x", {})

    def test_non_object_response_raises(self) -> None:
        cp = _completed(stdout="[1]")
        with (
            patch("vergil_tooling.lib.github.subprocess.run", return_value=cp),
            pytest.raises(github.GitHubAPIError, match="not a JSON object"),
        ):
            github.post_json_once("repos/o/r/x", {})

    def test_timeout_is_passed_to_the_call(self) -> None:
        cp = _completed(stdout="{}")
        with patch("vergil_tooling.lib.github.subprocess.run", return_value=cp) as mock_run:
            github.post_json_once("repos/o/r/x", {}, timeout=30)
        assert mock_run.call_args.kwargs["timeout"] == 30

    def test_timeout_expired_raises_api_error_once(self) -> None:
        expired = subprocess.TimeoutExpired(cmd="gh", timeout=30)
        with (
            patch("vergil_tooling.lib.github.subprocess.run", side_effect=expired) as mock_run,
            patch("vergil_tooling.lib.retry.time.sleep"),
            pytest.raises(github.GitHubAPIError, match="timed out after 30 seconds"),
        ):
            github.post_json_once("repos/o/r/x", {}, timeout=30)
        assert mock_run.call_count == 1


class TestPostJsonWithStatus:
    """``post_json_with_status`` POSTs once with ``-i`` and returns the result (#4371)."""

    def test_posts_body_with_include_and_returns_the_result(self) -> None:
        cp = _completed(stdout="HTTP/2.0 201 Created\r\n\r\n{}")
        with patch("vergil_tooling.lib.github.subprocess.run", return_value=cp) as mock_run:
            result = github.post_json_with_status("repos/o/r/pages", {"k": "v"})
        assert result is cp
        mock_run.assert_called_once_with(
            ("gh", "api", "repos/o/r/pages", "-X", "POST", "-i", "--input", "-"),
            input='{"k": "v"}',
            check=False,
            text=True,
            capture_output=True,
        )

    def test_passes_the_app_token_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(github, "_gh_env", lambda: {"GH_TOKEN": "t"})
        with patch(
            "vergil_tooling.lib.github.subprocess.run", return_value=_completed()
        ) as mock_run:
            github.post_json_with_status("repos/o/r/pages", {})
        assert mock_run.call_args.kwargs["env"] == {"GH_TOKEN": "t"}

    def test_failure_is_returned_not_raised_or_retried(self) -> None:
        # gh's report of an error status with an empty JSON body: the status
        # line is on stdout only because of -i.
        cp = _completed(
            returncode=1,
            stdout="HTTP/2.0 500 Internal Server Error\nContent-Length: 0\r\n\r\n",
            stderr="unexpected end of JSON input",
        )
        with (
            patch("vergil_tooling.lib.github.subprocess.run", return_value=cp) as mock_run,
            patch("vergil_tooling.lib.retry.time.sleep"),
        ):
            result = github.post_json_with_status("repos/o/r/pages", {})
        assert mock_run.call_count == 1
        assert result.returncode == 1
        assert github.http_status_line(result) == "HTTP/2.0 500 Internal Server Error"

    def test_missing_token_raises_the_distinct_error(self) -> None:
        cp = _completed(returncode=4, stderr="set the GH_TOKEN environment variable")
        with (
            patch("vergil_tooling.lib.github.subprocess.run", return_value=cp),
            pytest.raises(github.MissingGitHubTokenError),
        ):
            github.post_json_with_status("repos/o/r/pages", {})


def test_write_json_sends_body_via_stdin() -> None:
    with patch("vergil_tooling.lib.retry.subprocess.run") as mock_run:
        mock_run.return_value = _completed()
        github.write_json("PATCH", "repos/o/r", {"key": "value"})
    mock_run.assert_called_once_with(
        ("gh", "api", "repos/o/r", "-X", "PATCH", "--input", "-"),
        input='{"key": "value"}',
        check=True,
        text=True,
        capture_output=True,
    )


def test_write_json_put_method() -> None:
    with patch("vergil_tooling.lib.retry.subprocess.run") as mock_run:
        mock_run.return_value = _completed()
        github.write_json("PUT", "repos/o/r/actions/permissions", {"allowed_actions": "all"})
    call_args = mock_run.call_args
    expected_cmd = ("gh", "api", "repos/o/r/actions/permissions", "-X", "PUT", "--input", "-")
    assert call_args[0][0] == expected_cmd
    assert json.loads(call_args[1]["input"]) == {"allowed_actions": "all"}


def test_delete_calls_gh_api() -> None:
    with patch("vergil_tooling.lib.retry.subprocess.run") as mock_run:
        mock_run.return_value = _completed()
        github.delete("repos/o/r/vulnerability-alerts")
    mock_run.assert_called_once_with(
        ("gh", "api", "repos/o/r/vulnerability-alerts", "-X", "DELETE"),
        check=True,
        text=True,
        capture_output=True,
    )


def test_delete_if_exists_returns_true_on_success() -> None:
    cp = _completed(stdout="HTTP/2.0 204 No Content\n")
    with patch("vergil_tooling.lib.github.subprocess.run", return_value=cp):
        assert github.delete_if_exists("repos/o/r/branches/main/protection") is True


def test_delete_if_exists_returns_false_on_404() -> None:
    cp = _completed(returncode=1, stdout="HTTP/2.0 404 Not Found\n")
    with patch("vergil_tooling.lib.github.subprocess.run", return_value=cp):
        assert github.delete_if_exists("repos/o/r/branches/main/protection") is False


def test_delete_if_exists_returns_true_on_empty_stdout() -> None:
    cp = _completed(stdout="")
    with patch("vergil_tooling.lib.github.subprocess.run", return_value=cp):
        assert github.delete_if_exists("repos/o/r/branches/main/protection") is True


def test_delete_if_exists_retries_transient_error() -> None:
    blip = _completed(returncode=1, stdout="HTTP/2.0 502 Bad Gateway\n", stderr="HTTP 502")
    ok = _completed(stdout="HTTP/2.0 204 No Content\n")
    with (
        patch("vergil_tooling.lib.github.subprocess.run", side_effect=[blip, ok]) as mock_run,
        patch("vergil_tooling.lib.github.time.sleep"),
    ):
        assert github.delete_if_exists("repos/o/r/branches/main/protection") is True
    assert mock_run.call_count == 2


def test_delete_if_exists_raises_on_non_404_failure() -> None:
    # A failure that is neither success nor 404 used to read as "deleted".
    cp = _completed(returncode=1, stdout="HTTP/2.0 403 Forbidden\n", stderr="HTTP 403")
    with (
        patch("vergil_tooling.lib.github.subprocess.run", return_value=cp),
        pytest.raises(github.GitHubAPIError, match="403"),
    ):
        github.delete_if_exists("repos/o/r/branches/main/protection")


# --- GitHubAPIError ---


class TestGitHubAPIError:
    def test_is_subclass_of_called_process_error(self) -> None:
        assert issubclass(github.GitHubAPIError, subprocess.CalledProcessError)

    def test_str_includes_stderr(self) -> None:
        exc = github.GitHubAPIError(1, ["gh"], stderr="Validation Failed")
        assert "Validation Failed" in str(exc)

    def test_str_includes_stdout(self) -> None:
        exc = github.GitHubAPIError(1, ["gh"], output='{"message": "Not Found"}')
        assert "Not Found" in str(exc)

    def test_str_includes_both(self) -> None:
        exc = github.GitHubAPIError(1, ["gh"], output='{"message": "Bad"}', stderr="HTTP 422")
        assert str(exc) == (
            "Command 'gh' returned non-zero exit status 1.\n"
            'stderr: HTTP 422\nstdout: {"message": "Bad"}'
        )

    def test_str_falls_back_to_the_failure_message_when_no_output(self) -> None:
        exc = github.GitHubAPIError(1, ["gh", "api"])
        assert str(exc) == "Command 'gh api' returned non-zero exit status 1."


# --- Retry logic ---


def _api_error(
    returncode: int = 1, stderr: str = "", stdout: str = ""
) -> subprocess.CalledProcessError:
    exc = subprocess.CalledProcessError(returncode=returncode, cmd=["gh"])
    exc.stderr = stderr
    exc.stdout = stdout
    return exc


class TestRunWithRetry:
    def test_succeeds_on_first_attempt(self) -> None:
        with patch("vergil_tooling.lib.retry.subprocess.run") as mock_run:
            mock_run.return_value = _completed(stdout="ok")
            result = github._run_with_retry(("gh", "pr", "view"), check=True)
        assert result.stdout == "ok"
        assert mock_run.call_count == 1

    def test_retries_on_504_then_succeeds(self) -> None:
        err = _api_error(stderr="HTTP 504 Gateway Timeout")
        with (
            patch(
                "vergil_tooling.lib.retry.subprocess.run",
                side_effect=[err, err, _completed(stdout="ok")],
            ) as mock_run,
            patch("vergil_tooling.lib.retry.time.sleep") as mock_sleep,
            patch("vergil_tooling.lib.retry.random.random", return_value=0.5),
        ):
            result = github._run_with_retry(("gh", "pr", "view"), check=True)
        assert result.stdout == "ok"
        assert mock_run.call_count == 3
        assert mock_sleep.call_count == 2

    def test_raises_after_max_retries(self) -> None:
        err = _api_error(stderr="HTTP 504 Gateway Timeout")
        with (
            patch("vergil_tooling.lib.retry.subprocess.run", side_effect=err),
            patch("vergil_tooling.lib.retry.time.sleep"),
            patch("vergil_tooling.lib.retry.random.random", return_value=0.5),
            pytest.raises(github.GitHubAPIError, match="Gateway Timeout"),
        ):
            github._run_with_retry(("gh", "pr", "view"), check=True)

    def test_raises_immediately_on_non_retryable_error(self) -> None:
        err = _api_error(stderr="HTTP 404 Not Found")
        with (
            patch("vergil_tooling.lib.retry.subprocess.run", side_effect=err),
            patch("vergil_tooling.lib.retry.time.sleep") as mock_sleep,
            pytest.raises(github.GitHubAPIError, match="404 Not Found"),
        ):
            github._run_with_retry(("gh", "pr", "view"), check=True)
        mock_sleep.assert_not_called()

    def test_raises_plain_error_when_no_captured_output(self) -> None:
        err = subprocess.CalledProcessError(returncode=1, cmd=["gh"])
        err.stderr = ""
        err.stdout = ""
        with (
            patch("vergil_tooling.lib.retry.subprocess.run", side_effect=err),
            pytest.raises(subprocess.CalledProcessError) as exc_info,
        ):
            github._run_with_retry(("gh", "pr", "view"), check=True)
        assert type(exc_info.value) is subprocess.CalledProcessError

    def test_backoff_delay_increases(self) -> None:
        err = _api_error(stderr="HTTP 504 Gateway Timeout")
        with (
            patch(
                "vergil_tooling.lib.retry.subprocess.run",
                side_effect=[err, err, err, _completed()],
            ),
            patch("vergil_tooling.lib.retry.time.sleep") as mock_sleep,
            patch("vergil_tooling.lib.retry.random.random", return_value=0.5),
        ):
            github._run_with_retry(("gh", "pr", "view"), check=True)
        delays = [c.args[0] for c in mock_sleep.call_args_list]
        assert delays[0] < delays[1] < delays[2]


class TestRetryIntegration:
    def test_run_retries_on_504(self) -> None:
        err = _api_error(stderr="HTTP 504 Gateway Timeout")
        with (
            patch(
                "vergil_tooling.lib.retry.subprocess.run",
                side_effect=[err, _completed()],
            ) as mock_run,
            patch("vergil_tooling.lib.retry.time.sleep"),
            patch("vergil_tooling.lib.retry.random.random", return_value=0.5),
        ):
            github.run("pr", "list")
        assert mock_run.call_count == 2

    def test_read_output_retries_on_502(self) -> None:
        err = _api_error(stderr="HTTP 502 Bad Gateway")
        with (
            patch(
                "vergil_tooling.lib.retry.subprocess.run",
                side_effect=[err, _completed(stdout="result\n")],
            ) as mock_run,
            patch("vergil_tooling.lib.retry.time.sleep"),
            patch("vergil_tooling.lib.retry.random.random", return_value=0.5),
        ):
            assert github.read_output("pr", "view") == "result"
        assert mock_run.call_count == 2

    def test_write_json_retries_on_503(self) -> None:
        err = _api_error(stderr="HTTP 503 Service Unavailable")
        with (
            patch(
                "vergil_tooling.lib.retry.subprocess.run",
                side_effect=[err, _completed()],
            ) as mock_run,
            patch("vergil_tooling.lib.retry.time.sleep"),
            patch("vergil_tooling.lib.retry.random.random", return_value=0.5),
        ):
            github.write_json("PATCH", "repos/o/r", {"key": "val"})
        assert mock_run.call_count == 2

    def test_delete_retries_on_429(self) -> None:
        err = _api_error(stderr="HTTP 429 rate limit exceeded")
        with (
            patch(
                "vergil_tooling.lib.retry.subprocess.run",
                side_effect=[err, _completed()],
            ) as mock_run,
            patch("vergil_tooling.lib.retry.time.sleep"),
            patch("vergil_tooling.lib.retry.random.random", return_value=0.5),
        ):
            github.delete("repos/o/r/vulnerability-alerts")
        assert mock_run.call_count == 2


# --- Credential injection ---


class TestCredentialInjection:
    def test_run_with_retry_injects_env(self) -> None:
        fake_env = {"GH_TOKEN": "test-token", "PATH": "/usr/bin"}
        with (
            patch("vergil_tooling.lib.github._gh_env", return_value=fake_env),
            patch("vergil_tooling.lib.retry.subprocess.run") as mock_run,
        ):
            mock_run.return_value = _completed()
            github._run_with_retry(("gh", "pr", "list"), check=True)
        _, kwargs = mock_run.call_args
        assert kwargs["env"] is fake_env

    def test_run_with_retry_skips_env_when_none(self) -> None:
        with patch("vergil_tooling.lib.retry.subprocess.run") as mock_run:
            mock_run.return_value = _completed()
            github._run_with_retry(("gh", "pr", "list"), check=True)
        _, kwargs = mock_run.call_args
        assert "env" not in kwargs

    def test_run_with_retry_preserves_caller_env(self) -> None:
        caller_env = {"GH_TOKEN": "caller-token"}
        with (
            patch("vergil_tooling.lib.github._gh_env", return_value={"GH_TOKEN": "other"}),
            patch("vergil_tooling.lib.retry.subprocess.run") as mock_run,
        ):
            mock_run.return_value = _completed()
            github._run_with_retry(("gh", "pr", "list"), check=True, env=caller_env)
        _, kwargs = mock_run.call_args
        assert kwargs["env"] is caller_env


# --- _gh_env ---


class TestGhEnvNew:
    def test_returns_env_with_app_token(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("vergil_tooling.lib.github._gh_env", _real_gh_env)
        with patch(
            "vergil_tooling.lib.github.get_installation_token",
            return_value="ghs_app_token",
        ):
            env = github._gh_env()
        assert env is not None
        assert env["GH_TOKEN"] == "ghs_app_token"  # noqa: S105

    def test_returns_none_when_no_app_token(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("vergil_tooling.lib.github._gh_env", _real_gh_env)
        with patch(
            "vergil_tooling.lib.github.get_installation_token",
            return_value=None,
        ):
            assert github._gh_env() is None

    def test_propagates_no_target_org_in_app_mode(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # No ambient fallback (None) when App mode has no org to mint for (#3217).
        monkeypatch.setattr("vergil_tooling.lib.github._gh_env", _real_gh_env)
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("VRG_APP_ID", "12345")
        monkeypatch.setenv("VRG_PRIVATE_KEY_PATH", "/keys/app.pem")
        with (
            patch("vergil_tooling.lib.github.detect_org", return_value=None),
            pytest.raises(github.NoTargetOrgError),
        ):
            github._gh_env()


# --- target_org token scoping (issue #2070) ---


class TestTargetOrgScoping:
    def test_gh_env_mints_for_target_org_ignoring_cwd(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Inside target_org, the token is minted for the named owner, and
        the cwd git remote (detect_org) is never consulted — the acceptance
        criterion "minting for an explicit target owner ignores the cwd org"."""
        monkeypatch.setattr("vergil_tooling.lib.github._gh_env", _real_gh_env)
        detect = MagicMock(return_value="cwd-org")
        with (
            patch("vergil_tooling.lib.github.detect_org", detect),
            patch(
                "vergil_tooling.lib.github.get_installation_token",
                return_value="ghs_token",
            ) as mint,
            github.target_org("target-org"),
        ):
            env = github._gh_env()
        assert env is not None
        assert env["GH_TOKEN"] == "ghs_token"  # noqa: S105
        mint.assert_called_once_with(org="target-org", require_installation=True)
        detect.assert_not_called()

    def test_gh_env_falls_back_to_cwd_when_no_target(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Outside any target_org, behavior is unchanged: no explicit org and
        no required installation, so cwd detection still drives minting."""
        monkeypatch.setattr("vergil_tooling.lib.github._gh_env", _real_gh_env)
        with patch(
            "vergil_tooling.lib.github.get_installation_token",
            return_value="ghs_token",
        ) as mint:
            github._gh_env()
        mint.assert_called_once_with(org=None, require_installation=False)

    def test_gh_env_propagates_no_installation_error(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A targeted owner with no App installation fails loudly rather than
        silently falling back to a cwd-scoped (wrong) token."""
        monkeypatch.setattr("vergil_tooling.lib.github._gh_env", _real_gh_env)
        with (
            patch(
                "vergil_tooling.lib.github.get_installation_token",
                side_effect=github.NoInstallationError("target-org", ["cwd-org"]),
            ),
            pytest.raises(github.NoInstallationError),
            github.target_org("target-org"),
        ):
            github._gh_env()

    def test_target_org_none_is_a_noop(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Passing None (an unset owner) is a no-op: callers can pass a
        possibly-unset owner uniformly and get the cwd-detection default."""
        monkeypatch.setattr("vergil_tooling.lib.github._gh_env", _real_gh_env)
        with (
            patch(
                "vergil_tooling.lib.github.get_installation_token",
                return_value="ghs_token",
            ) as mint,
            github.target_org(None),
        ):
            github._gh_env()
        mint.assert_called_once_with(org=None, require_installation=False)

    def test_target_org_restores_previous_on_exit(self) -> None:
        """The context is scoped: nesting restores the outer target on exit."""
        assert github._target_org.get() is None
        with github.target_org("outer"):
            assert github._target_org.get() == "outer"
            with github.target_org("inner"):
                assert github._target_org.get() == "inner"
            assert github._target_org.get() == "outer"
        assert github._target_org.get() is None

    def test_no_installation_message_lists_known(self) -> None:
        exc = github.NoInstallationError("target-org", ["a-org", "b-org"])
        msg = github.no_installation_message(exc)
        assert "target-org" in msg
        assert "a-org, b-org" in msg

    def test_no_installation_message_handles_empty(self) -> None:
        exc = github.NoInstallationError("target-org", [])
        assert "none" in github.no_installation_message(exc)


# --- App token exchange ---


class TestLoadAppConfig:
    def test_returns_none_when_no_config_files(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.delenv("VRG_APP_ID", raising=False)
        monkeypatch.delenv("VRG_PRIVATE_KEY_PATH", raising=False)
        assert github._load_app_config() is None

    def test_returns_config_from_files(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.delenv("VRG_APP_ID", raising=False)
        monkeypatch.delenv("VRG_PRIVATE_KEY_PATH", raising=False)
        config_dir = tmp_path / ".config" / "vergil"
        config_dir.mkdir(parents=True)
        (config_dir / "app.env").write_text("APP_ID=12345\n")
        (config_dir / "app.pem").write_text("fake-key\n")
        result = github._load_app_config()
        assert result is not None
        app_id, key_path = result
        assert app_id == "12345"
        assert key_path == config_dir / "app.pem"

    def test_returns_none_when_missing_app_id(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.delenv("VRG_APP_ID", raising=False)
        monkeypatch.delenv("VRG_PRIVATE_KEY_PATH", raising=False)
        config_dir = tmp_path / ".config" / "vergil"
        config_dir.mkdir(parents=True)
        (config_dir / "app.env").write_text("# no app id\n")
        (config_dir / "app.pem").write_text("fake-key\n")
        assert github._load_app_config() is None

    def test_env_vars_override_files(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        key_file = tmp_path / "override.pem"
        key_file.write_text("override-key\n")
        monkeypatch.setenv("VRG_APP_ID", "99999")
        monkeypatch.setenv("VRG_PRIVATE_KEY_PATH", str(key_file))
        result = github._load_app_config()
        assert result is not None
        app_id, key_path = result
        assert app_id == "99999"
        assert key_path == key_file

    def test_ignores_comments_in_env_file(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.delenv("VRG_APP_ID", raising=False)
        monkeypatch.delenv("VRG_PRIVATE_KEY_PATH", raising=False)
        config_dir = tmp_path / ".config" / "vergil"
        config_dir.mkdir(parents=True)
        (config_dir / "app.env").write_text("# GitHub App credentials\nAPP_ID=12345\n")
        (config_dir / "app.pem").write_text("fake-key\n")
        result = github._load_app_config()
        assert result is not None
        assert result[0] == "12345"


class TestIsAppMode:
    """``is_app_mode`` must detect App credentials minted either by tooling
    (``_load_app_config``) or upstream and passed in as an ambient
    installation token (``ghs_`` prefix).
    """

    def _clear_app_config(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        # Point HOME at an empty dir and drop env creds so _load_app_config
        # returns None, isolating the ambient-token detection path.
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.delenv("VRG_APP_ID", raising=False)
        monkeypatch.delenv("VRG_PRIVATE_KEY_PATH", raising=False)

    def test_true_for_ambient_installation_token(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The CI regression: a ghs_ token from actions/create-github-app-token
        # passed via GH_TOKEN, with no VRG_APP_* config of our own.
        self._clear_app_config(tmp_path, monkeypatch)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.setenv("GH_TOKEN", "ghs_installation_token_abc")
        assert github.is_app_mode() is True

    def test_true_for_installation_token_in_github_token(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._clear_app_config(tmp_path, monkeypatch)
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.setenv("GITHUB_TOKEN", "ghs_installation_token_abc")
        assert github.is_app_mode() is True

    def test_false_for_personal_access_token(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._clear_app_config(tmp_path, monkeypatch)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.setenv("GH_TOKEN", "ghp_classic_personal_token")
        assert github.is_app_mode() is False

    def test_false_when_no_token_present(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._clear_app_config(tmp_path, monkeypatch)
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        assert github.is_app_mode() is False

    def test_gh_token_takes_precedence_over_github_token(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # gh prefers GH_TOKEN; a non-App GH_TOKEN must win even if a stray
        # ghs_ value sits in GITHUB_TOKEN.
        self._clear_app_config(tmp_path, monkeypatch)
        monkeypatch.setenv("GH_TOKEN", "ghp_personal_token")
        monkeypatch.setenv("GITHUB_TOKEN", "ghs_installation_token_abc")
        assert github.is_app_mode() is False

    def test_true_when_tooling_holds_app_config(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The self-minting path: env-provided App key, regardless of token.
        key_file = tmp_path / "app.pem"
        key_file.write_text("fake-key\n")
        monkeypatch.setenv("VRG_APP_ID", "12345")
        monkeypatch.setenv("VRG_PRIVATE_KEY_PATH", str(key_file))
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        assert github.is_app_mode() is True


class TestGenerateJwt:
    def test_produces_three_part_token(self, tmp_path: Path) -> None:
        key_path = tmp_path / "test.pem"
        key_path.write_text("fake-key\n")
        with patch("vergil_tooling.lib.github.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout=b"\x00" * 256
            )
            jwt_str = github._generate_jwt("12345", key_path)
        parts = jwt_str.split(".")
        assert len(parts) == 3

    def test_calls_openssl_with_key_path(self, tmp_path: Path) -> None:
        key_path = tmp_path / "test.pem"
        key_path.write_text("fake-key\n")
        with patch("vergil_tooling.lib.github.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout=b"\x00" * 256
            )
            github._generate_jwt("12345", key_path)
        args = mock_run.call_args[0][0]
        assert args[0] == "openssl"
        assert str(key_path) in args

    def test_header_contains_rs256(self, tmp_path: Path) -> None:
        import base64

        key_path = tmp_path / "test.pem"
        key_path.write_text("fake-key\n")
        with patch("vergil_tooling.lib.github.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout=b"\x00" * 256
            )
            jwt_str = github._generate_jwt("12345", key_path)
        header_b64 = jwt_str.split(".")[0]
        padding = 4 - len(header_b64) % 4
        header = json.loads(base64.urlsafe_b64decode(header_b64 + "=" * padding))
        assert header == {"alg": "RS256", "typ": "JWT"}

    def test_payload_contains_app_id_as_iss(self, tmp_path: Path) -> None:
        import base64

        key_path = tmp_path / "test.pem"
        key_path.write_text("fake-key\n")
        with patch("vergil_tooling.lib.github.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout=b"\x00" * 256
            )
            jwt_str = github._generate_jwt("12345", key_path)
        payload_b64 = jwt_str.split(".")[1]
        padding = 4 - len(payload_b64) % 4
        payload = json.loads(base64.urlsafe_b64decode(payload_b64 + "=" * padding))
        assert payload["iss"] == 12345
        assert "iat" in payload
        assert "exp" in payload

    def test_claims_allow_clock_skew_both_ways(self, tmp_path: Path) -> None:
        # #3825: an exp of exactly now + 600 failed with a bare 401 whenever
        # the local clock ran even slightly ahead of GitHub's.
        import base64

        key_path = tmp_path / "test.pem"
        key_path.write_text("fake-key\n")
        with (
            patch("vergil_tooling.lib.github.subprocess.run") as mock_run,
            patch("vergil_tooling.lib.github.time.time", return_value=1_000_000.9),
        ):
            mock_run.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout=b"\x00" * 256
            )
            jwt_str = github._generate_jwt("12345", key_path)
        payload_b64 = jwt_str.split(".")[1]
        padding = 4 - len(payload_b64) % 4
        payload = json.loads(base64.urlsafe_b64decode(payload_b64 + "=" * padding))
        assert payload["iat"] == 1_000_000 - 60
        # A local clock up to 60 s fast still keeps exp within GitHub's
        # 10-minute ceiling; one up to 60 s slow still keeps iat in the past.
        assert payload["exp"] == 1_000_000 + 540


class TestDetectOrg:
    def test_parses_ssh_remote(self) -> None:
        with patch("vergil_tooling.lib.github.subprocess.run") as mock_run:
            mock_run.return_value = _completed(
                stdout="git@github.com:vergil-project/vergil-tooling.git\n"
            )
            assert github.detect_org() == "vergil-project"

    def test_parses_https_remote(self) -> None:
        with patch("vergil_tooling.lib.github.subprocess.run") as mock_run:
            mock_run.return_value = _completed(
                stdout="https://github.com/vergil-project/vergil-tooling.git\n"
            )
            assert github.detect_org() == "vergil-project"

    def test_parses_ssh_url_remote(self) -> None:
        with patch("vergil_tooling.lib.github.subprocess.run") as mock_run:
            mock_run.return_value = _completed(
                stdout="ssh://git@github.com/vergil-project/vergil-tooling.git\n"
            )
            assert github.detect_org() == "vergil-project"

    def test_reads_the_remote_of_the_process_cwd_by_default(self) -> None:
        with patch("vergil_tooling.lib.github.subprocess.run") as mock_run:
            mock_run.return_value = _completed(stdout="git@github.com:vergil-project/x.git\n")
            github.detect_org()
        assert mock_run.call_args.kwargs["cwd"] is None

    def test_reads_the_remote_of_an_explicit_checkout(self) -> None:
        """``cwd`` reads another clone's remote, not the process cwd's (#3463)."""
        with patch("vergil_tooling.lib.github.subprocess.run") as mock_run:
            mock_run.return_value = _completed(
                stdout="git@github.com:logical-minds-foundry/mq-protocol-gateway.git\n"
            )
            assert github.detect_org(cwd="/clones/mq") == "logical-minds-foundry"
        assert mock_run.call_args.kwargs["cwd"] == "/clones/mq"

    def test_returns_none_on_git_failure(self) -> None:
        with patch("vergil_tooling.lib.github.subprocess.run") as mock_run:
            mock_run.side_effect = subprocess.CalledProcessError(1, "git")
            assert github.detect_org() is None

    def test_returns_none_for_unrecognized_url(self) -> None:
        with patch("vergil_tooling.lib.github.subprocess.run") as mock_run:
            mock_run.return_value = _completed(stdout="https://gitlab.com/org/repo.git\n")
            assert github.detect_org() is None

    def test_returns_none_for_empty_org(self) -> None:
        with patch("vergil_tooling.lib.github.subprocess.run") as mock_run:
            mock_run.return_value = _completed(stdout="git@github.com:/repo.git\n")
            assert github.detect_org() is None

    @pytest.mark.parametrize(
        "url",
        [
            "https://x-access-token:t0ken@github.com/vergil-project/r.git",
            "https://GitHub.com/vergil-project/r",
            "org-123@github.com:vergil-project/r.git",
            "ssh://git@github.com:22/vergil-project/r.git",
        ],
    )
    def test_reads_every_form_the_shared_parser_accepts(self, url: str) -> None:
        """#3984: detect_org reads origin through github_remote_repo."""
        with patch("vergil_tooling.lib.github.subprocess.run") as mock_run:
            mock_run.return_value = _completed(stdout=f"{url}\n")
            assert github.detect_org() == "vergil-project"

    @pytest.mark.parametrize(
        "url",
        ["https://github.com/vergil-project", "https://github.com/vergil-project/r/extra"],
    )
    def test_returns_none_when_origin_names_no_single_repo(self, url: str) -> None:
        """#3984: an origin path that is not ``owner/repo`` reads as no org."""
        with patch("vergil_tooling.lib.github.subprocess.run") as mock_run:
            mock_run.return_value = _completed(stdout=f"{url}\n")
            assert github.detect_org() is None


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/org/repo.git", True),
        ("https://user@github.com/org/repo", True),
        ("git@github.com:org/repo.git", True),
        ("ssh://git@github.com:22/org/repo.git", True),
        ("HTTPS://GitHub.com/org/repo", True),
        ("  git@github.com:org/repo.git\n", True),
        ("https://gitlab.com/org/repo.git", False),
        ("git@gitlab.com:org/repo.git", False),
        ("https://github.com.evil.example/org/repo", False),
        ("https://notgithub.com/org/repo", False),
        ("/srv/git/repo.git", False),
        ("", False),
        # A remote on github.com whose path names no single repo still counts,
        # so has_github_remote fails closed on it (#3217).
        ("https://github.com/org", True),
        ("https://github.com", True),
        ("https://github.com/org/repo/extra", True),
        ("git@github.com:/org/repo.git", True),
        ("github.com:org/repo.git", True),
        ("git://github.com/org/repo.git", True),
        # #3984: the host is the host a URL parser sees, and only git's schemes.
        ("https://evil.example#@github.com/org/repo", False),
        ("https://evil.example?@github.com/org/repo", False),
        ("ssh://evil.example#@github.com/org/repo", False),
        ("evil.example?x@github.com:org/repo", False),
        ("ftp://github.com/org/repo", False),
        ("github.com/org/repo", False),  # a local path to git
        ("github.com", False),
    ],
)
def test_is_github_url(url: str, expected: bool) -> None:
    assert github.is_github_url(url) is expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/org/repo.git", "org/repo"),
        ("https://github.com/org/repo", "org/repo"),
        ("https://github.com/org/repo/", "org/repo"),
        ("https://github.com/org/repo.git/", "org/repo"),
        ("https://x-access-token:secret@github.com/org/repo.git", "org/repo"),
        ("https://github.com:443/org/repo.git", "org/repo"),
        ("http://github.com/org/repo.git", "org/repo"),
        ("HTTPS://GitHub.COM/Org/Repo.GIT", "Org/Repo"),
        ("git@github.com:org/repo.git", "org/repo"),
        ("git@github.com:/org/repo.git", "org/repo"),
        ("org-123@github.com:org/repo.git", "org/repo"),
        ("github.com:org/repo.git", "org/repo"),
        ("ssh://git@github.com/org/repo.git", "org/repo"),
        ("ssh://git@github.com:22/org/repo.git", "org/repo"),
        ("ssh://github.com/org/repo", "org/repo"),
        ("git+ssh://git@github.com/org/repo.git", "org/repo"),
        ("ssh+git://git@github.com/org/repo.git", "org/repo"),
        ("git://github.com/org/repo.git", "org/repo"),
        ("  git@github.com:org/my.repo.git\n", "org/my.repo"),
        ("https://github.com/org", None),
        ("https://github.com/org/", None),
        ("https://github.com/org/repo/extra", None),
        ("https://github.com//org/repo", None),
        ("git@github.com:/repo.git", None),
        ("ssh://git@github.com:22org/repo", None),
        ("https://gitlab.com/org/repo.git", None),
        ("https://github.com.evil.example/org/repo", None),
        ("https://evil.example#@github.com/org/repo", None),
        ("https://evil.example?@github.com/org/repo", None),
        ("https://evil.example\\@github.com/org/repo", None),
        ("evil.example?x@github.com:org/repo", None),
        ("https://user:pa/ss@github.com/org/repo", None),
        ("https://user:p@ss@github.com/org/repo", None),
        ("ftp://github.com/org/repo", None),
        ("github.com/org/repo", None),
        ("", None),
    ],
)
def test_github_remote_repo(url: str, expected: str | None) -> None:
    assert github.github_remote_repo(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/org/repo.git",
        "git@github.com:org/repo.git",
        "ssh://git@github.com:22/org/repo.git",
        "github.com:org/repo",
    ],
)
def test_every_parsed_remote_is_a_github_url(url: str) -> None:
    """The two share one host grammar: a parsed remote is always on github.com."""
    assert github.github_remote_repo(url) == "org/repo"
    assert github.is_github_url(url) is True


def _checkout(path: Path, *remotes: tuple[str, str]) -> Path:
    """Create a git checkout at *path* with the given ``(name, url)`` remotes."""
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=path, check=True, capture_output=True)
    for name, url in remotes:
        subprocess.run(
            ["git", "remote", "add", name, url], cwd=path, check=True, capture_output=True
        )
    return path


class TestRepoInstallationToken:
    """The token for ``git -C <repo>``: the repo's own org, or none off GitHub (#3624)."""

    @pytest.fixture(autouse=True)
    def _app_mode(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.setenv("VRG_APP_ID", "12345")
        monkeypatch.setenv("VRG_PRIVATE_KEY_PATH", "/keys/app.pem")

    def test_github_origin_mints_its_own_orgs_token(self, tmp_path: Path) -> None:
        repo = _checkout(tmp_path / "r", ("origin", "git@github.com:other-org/r.git"))
        with patch(
            "vergil_tooling.lib.github.get_installation_token", return_value="ghs_other"
        ) as m_token:
            assert github.repo_installation_token(repo) == "ghs_other"
        m_token.assert_called_once_with("other-org")

    def test_repo_without_remotes_mints_nothing(self, tmp_path: Path) -> None:
        repo = _checkout(tmp_path / "r")
        with patch("vergil_tooling.lib.github.get_installation_token") as m_token:
            assert github.repo_installation_token(repo) is None
        m_token.assert_not_called()

    def test_origin_on_another_host_mints_nothing(self, tmp_path: Path) -> None:
        # Never the CWD's org: the CWD here is this repo's own GitHub checkout.
        repo = _checkout(tmp_path / "r", ("origin", "https://gitlab.com/someone/r.git"))
        with patch("vergil_tooling.lib.github.get_installation_token") as m_token:
            assert github.repo_installation_token(repo) is None
        m_token.assert_not_called()

    def test_github_remote_without_a_readable_origin_org_refuses(self, tmp_path: Path) -> None:
        # A GitHub remote must never run on ambient auth in App mode (#3217).
        repo = _checkout(
            tmp_path / "r",
            ("origin", "https://gitlab.com/someone/r.git"),
            ("upstream", "https://github.com/org/r.git"),
        )
        with (
            patch("vergil_tooling.lib.github.get_installation_token") as m_token,
            pytest.raises(github.NoTargetOrgError) as excinfo,
        ):
            github.repo_installation_token(repo)
        m_token.assert_not_called()
        msg = github.app_auth_message(excinfo.value)
        assert f"{repo} has a remote on GitHub" in msg
        assert "Refusing to fall back to ambient gh auth" in msg

    def test_github_origin_naming_no_single_repo_refuses(self, tmp_path: Path) -> None:
        # #3984: detect_org reads no org from it, but it is still on GitHub.
        repo = _checkout(tmp_path / "r", ("origin", "https://github.com/org"))
        with (
            patch("vergil_tooling.lib.github.get_installation_token") as m_token,
            pytest.raises(github.NoTargetOrgError),
        ):
            github.repo_installation_token(repo)
        m_token.assert_not_called()

    def test_github_remote_without_app_mode_is_ambient(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("VRG_APP_ID")
        monkeypatch.delenv("VRG_PRIVATE_KEY_PATH")
        repo = _checkout(tmp_path / "r", ("upstream", "https://github.com/org/r.git"))
        assert github.repo_installation_token(repo) is None

    def test_insteadof_rewrite_onto_github_counts(self, tmp_path: Path) -> None:
        repo = _checkout(tmp_path / "r", ("mirror", "https://gitlab.com/org/r.git"))
        subprocess.run(
            ["git", "config", "url.https://github.com/.insteadOf", "https://gitlab.com/"],
            cwd=repo,
            check=True,
        )
        assert github.has_github_remote(cwd=repo) is True

    def test_unreadable_checkout_raises(self, tmp_path: Path) -> None:
        with pytest.raises(subprocess.CalledProcessError):
            github.has_github_remote(cwd=tmp_path)


_URLOPEN = "vergil_tooling.lib.github.urllib.request.urlopen"


def _mock_http_response(body: bytes) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = body
    resp.__enter__ = MagicMock(return_value=resp)
    resp.__exit__ = MagicMock(return_value=False)
    return resp


class TestJwtApiRequest:
    def test_sends_bearer_auth_header(self) -> None:
        resp = _mock_http_response(b'[{"id": 1}]')
        with patch(_URLOPEN, return_value=resp) as mock_open:
            github._jwt_api_request("/app/installations", "test-jwt")
        req = mock_open.call_args[0][0]
        assert req.get_header("Authorization") == "Bearer test-jwt"
        assert req.get_header("Accept") == "application/vnd.github+json"

    def test_get_does_not_send_body(self) -> None:
        resp = _mock_http_response(b"[]")
        with patch(_URLOPEN, return_value=resp) as mock_open:
            github._jwt_api_request("/app/installations", "jwt")
        req = mock_open.call_args[0][0]
        assert req.data is None
        assert req.get_method() == "GET"

    def test_post_sends_empty_body(self) -> None:
        resp = _mock_http_response(b'{"token": "ghs_abc"}')
        with patch(_URLOPEN, return_value=resp) as mock_open:
            github._jwt_api_request(
                "/app/installations/123/access_tokens",
                "jwt",
                method="POST",
            )
        req = mock_open.call_args[0][0]
        assert req.data == b""
        assert req.get_method() == "POST"

    def test_returns_parsed_json(self) -> None:
        resp = _mock_http_response(b'{"token": "ghs_abc"}')
        with patch(_URLOPEN, return_value=resp):
            result = github._jwt_api_request("/endpoint", "jwt")
        assert result == {"token": "ghs_abc"}

    @pytest.mark.parametrize("status", [401, 429, 500, 502, 503, 504])
    def test_retries_transient_status_then_succeeds(
        self, status: int, caplog: pytest.LogCaptureFixture
    ) -> None:
        err = _jwt_http_error(status, request_id="ABCD:1234")
        resp = _mock_http_response(b'{"token": "ghs_abc"}')
        with (
            patch(_URLOPEN, side_effect=[err, resp]) as mock_open,
            patch("vergil_tooling.lib.github.time.sleep") as mock_sleep,
            caplog.at_level(logging.WARNING, logger="vergil_tooling.lib.github"),
        ):
            result = github._jwt_api_request("/app/installations/1/access_tokens", "secret-jwt")
        assert result == {"token": "ghs_abc"}
        assert mock_open.call_count == 2
        mock_sleep.assert_called_once()
        assert "(request ID ABCD:1234)" in caplog.text
        assert "attempt 1/5" in caplog.text
        assert "secret-jwt" not in caplog.text

    def test_persistent_401_fails_after_retries_run_out(self) -> None:
        errors = [_jwt_http_error(401) for _ in range(github.retry.MAX_RETRIES + 1)]
        with (
            patch(_URLOPEN, side_effect=errors) as mock_open,
            patch("vergil_tooling.lib.github.time.sleep") as mock_sleep,
            pytest.raises(urllib.error.HTTPError) as excinfo,
        ):
            github._jwt_api_request("/app/installations", "jwt")
        assert excinfo.value is errors[-1]
        assert mock_open.call_count == github.retry.MAX_RETRIES + 1
        assert mock_sleep.call_count == github.retry.MAX_RETRIES

    @pytest.mark.parametrize("status", [400, 403, 404, 422])
    def test_non_transient_status_fails_at_once(self, status: int) -> None:
        err = _jwt_http_error(status)
        with (
            patch(_URLOPEN, side_effect=err) as mock_open,
            patch("vergil_tooling.lib.github.time.sleep") as mock_sleep,
            pytest.raises(urllib.error.HTTPError) as excinfo,
        ):
            github._jwt_api_request("/app/installations", "jwt")
        assert excinfo.value is err
        mock_open.assert_called_once()
        mock_sleep.assert_not_called()

    @pytest.mark.parametrize(
        "make_error",
        [
            lambda: urllib.error.URLError(TimeoutError("timed out")),
            lambda: urllib.error.URLError(ConnectionRefusedError(111, "Connection refused")),
            lambda: urllib.error.URLError(ConnectionResetError(104, "Connection reset by peer")),
            lambda: urllib.error.URLError(socket.gaierror(-3, "Temporary name resolution failure")),
            lambda: urllib.error.URLError(ssl.SSLEOFError(8, "EOF in violation of protocol")),
            lambda: TimeoutError("The read operation timed out"),
            lambda: ConnectionResetError(104, "Connection reset by peer"),
            lambda: http.client.RemoteDisconnected("Remote end closed connection without response"),
        ],
    )
    def test_retries_transient_network_error_then_succeeds(
        self, make_error: Callable[[], OSError], caplog: pytest.LogCaptureFixture
    ) -> None:
        resp = _mock_http_response(b'{"token": "ghs_abc"}')
        with (
            patch(_URLOPEN, side_effect=[make_error(), resp]) as mock_open,
            patch("vergil_tooling.lib.github.time.sleep") as mock_sleep,
            caplog.at_level(logging.WARNING, logger="vergil_tooling.lib.github"),
        ):
            result = github._jwt_api_request("/app/installations/1/access_tokens", "secret-jwt")
        assert result == {"token": "ghs_abc"}
        assert mock_open.call_count == 2
        mock_sleep.assert_called_once()
        assert "on /app/installations/1/access_tokens" in caplog.text
        assert "attempt 1/5" in caplog.text
        assert "secret-jwt" not in caplog.text

    def test_persistent_network_error_fails_after_retries_run_out(self) -> None:
        errors = [
            urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))
            for _ in range(github.retry.MAX_RETRIES + 1)
        ]
        with (
            patch(_URLOPEN, side_effect=errors) as mock_open,
            patch("vergil_tooling.lib.github.time.sleep") as mock_sleep,
            pytest.raises(urllib.error.URLError) as excinfo,
        ):
            github._jwt_api_request("/app/installations", "jwt")
        assert excinfo.value is errors[-1]
        assert mock_open.call_count == github.retry.MAX_RETRIES + 1
        assert mock_sleep.call_count == github.retry.MAX_RETRIES

    @pytest.mark.parametrize(
        "make_error",
        [
            lambda: urllib.error.URLError("unknown url type: ftp"),
            lambda: urllib.error.URLError(ssl.SSLCertVerificationError(1, "verify failed")),
            lambda: PermissionError(13, "Permission denied"),
        ],
    )
    def test_non_transient_network_error_is_not_retried(
        self, make_error: Callable[[], OSError]
    ) -> None:
        err = make_error()
        with (
            patch(_URLOPEN, side_effect=err) as mock_open,
            patch("vergil_tooling.lib.github.time.sleep") as mock_sleep,
            pytest.raises(OSError) as excinfo,
        ):
            github._jwt_api_request("/app/installations", "jwt")
        assert excinfo.value is err
        mock_open.assert_called_once()
        mock_sleep.assert_not_called()

    def test_persistent_network_error_fails_minting_loudly(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Once the retries run out the mint raises AppAuthError, never None (#3214).
        errors = [
            urllib.error.URLError(TimeoutError("timed out"))
            for _ in range(github.retry.MAX_RETRIES + 1)
        ]
        monkeypatch.setattr(github, "_generate_jwt", lambda _app, _key: "jwt")
        monkeypatch.setattr(github, "_resolve_installations", lambda _jwt: {"org": "1"})
        monkeypatch.setattr(github, "_load_app_config", lambda: ("123", Path("/k.pem")))
        monkeypatch.setattr(github, "_token_cache", {})
        with (
            patch(_URLOPEN, side_effect=errors),
            patch("vergil_tooling.lib.github.time.sleep"),
            pytest.raises(github.AppAuthError, match="timed out"),
        ):
            github.get_installation_token("org")


def _jwt_http_error(
    status: int, *, request_id: str | None = None, body: bytes = b""
) -> urllib.error.HTTPError:
    headers = http.client.HTTPMessage()
    if request_id is not None:
        headers["X-GitHub-Request-Id"] = request_id
    return urllib.error.HTTPError(
        "https://api.github.com/app/installations",
        status,
        http.client.responses.get(status, "Error"),
        headers,
        io.BytesIO(body),
    )


class TestResolveInstallations:
    def test_returns_org_to_id_mapping(self) -> None:
        api_response = [
            {"account": {"login": "vergil-project"}, "id": 111},
            {"account": {"login": "wphillipmoore"}, "id": 222},
        ]
        with patch("vergil_tooling.lib.github._jwt_api_request", return_value=api_response):
            result = github._resolve_installations("fake-jwt")
        assert result == {"vergil-project": "111", "wphillipmoore": "222"}

    def test_caches_result(self) -> None:
        api_response = [{"account": {"login": "org1"}, "id": 100}]
        with patch(
            "vergil_tooling.lib.github._jwt_api_request", return_value=api_response
        ) as mock_req:
            first = github._resolve_installations("jwt1")
            second = github._resolve_installations("jwt2")
        assert first is second
        assert mock_req.call_count == 1

    def test_skips_incomplete_entries(self) -> None:
        api_response = [
            {"account": {"login": "good-org"}, "id": 100},
            {"account": {}, "id": 200},
            {"account": {"login": "no-id"}},
        ]
        with patch("vergil_tooling.lib.github._jwt_api_request", return_value=api_response):
            result = github._resolve_installations("jwt")
        assert result == {"good-org": "100"}


def _configure_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Configure file-based App credentials under a temp HOME; return the key path."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("VRG_APP_ID", raising=False)
    monkeypatch.delenv("VRG_PRIVATE_KEY_PATH", raising=False)
    config_dir = tmp_path / ".config" / "vergil"
    config_dir.mkdir(parents=True)
    (config_dir / "app.env").write_text("APP_ID=12345\n")
    key_path = config_dir / "app.pem"
    key_path.write_text("fake-key\n")
    return key_path


def _app_auth_error() -> github.AppAuthError:
    return github.AppAuthError("test-org", "12345", Path("/keys/app.pem"), "HTTP Error 401")


class TestAppAuthError:
    def test_is_not_a_gh_failure(self) -> None:
        # gh-failure handlers (retry, "not found" probes) must not swallow it.
        assert not issubclass(github.AppAuthError, subprocess.CalledProcessError)

    def test_repo_exists_does_not_swallow_it(self) -> None:
        github._repo_probe.cache_clear()
        with (
            patch("vergil_tooling.lib.github.read_json", side_effect=_app_auth_error()),
            pytest.raises(github.AppAuthError),
        ):
            github.repo_exists("test-org", "repo")

    def test_message_is_actionable(self) -> None:
        msg = github.app_auth_message(_app_auth_error())
        assert "owner 'test-org'" in msg
        assert "App ID 12345" in msg
        assert "/keys/app.pem" in msg
        assert "HTTP Error 401" in msg
        assert "Refusing to fall back to ambient gh auth" in msg

    def test_no_target_org_is_an_app_auth_error(self) -> None:
        # Existing AppAuthError handlers (vrg-gh, CLI boundary) must cover it.
        assert issubclass(github.NoTargetOrgError, github.AppAuthError)

    def test_no_target_org_message_is_actionable(self) -> None:
        msg = github.app_auth_message(github.NoTargetOrgError("12345", Path("/keys/app.pem")))
        assert msg.startswith("GitHub App mode is configured (App ID 12345")
        assert "/keys/app.pem" in msg
        assert "no target org could be determined" in msg
        assert "Refusing to fall back to ambient gh auth" in msg
        assert "-R owner/repo" in msg


class TestGetInstallationToken:
    def test_returns_none_when_no_app_config(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.delenv("VRG_APP_ID", raising=False)
        monkeypatch.delenv("VRG_PRIVATE_KEY_PATH", raising=False)
        assert github.get_installation_token(org="some-org") is None

    def test_returns_none_when_no_org_detected(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.delenv("VRG_APP_ID", raising=False)
        monkeypatch.delenv("VRG_PRIVATE_KEY_PATH", raising=False)
        with patch("vergil_tooling.lib.github.detect_org", return_value=None):
            assert github.get_installation_token() is None

    def test_raises_when_app_configured_and_no_org_detected(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # App mode with no target org must not silently fall back to ambient auth (#3217).
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("VRG_APP_ID", "12345")
        monkeypatch.setenv("VRG_PRIVATE_KEY_PATH", "/keys/app.pem")
        with (
            patch("vergil_tooling.lib.github.detect_org", return_value=None),
            patch("vergil_tooling.lib.github._generate_jwt") as mock_jwt,
            pytest.raises(github.NoTargetOrgError) as excinfo,
        ):
            github.get_installation_token()
        mock_jwt.assert_not_called()
        assert excinfo.value.app_id == "12345"
        assert excinfo.value.key_path == Path("/keys/app.pem")

    def test_explicit_org_bypasses_detection_in_app_mode(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("VRG_APP_ID", "12345")
        monkeypatch.setenv("VRG_PRIVATE_KEY_PATH", "/keys/app.pem")
        monkeypatch.setitem(github._token_cache, "explicit-org", ("ghs_cached", 2**40))
        with patch("vergil_tooling.lib.github.detect_org") as mock_detect:
            assert github.get_installation_token(org="explicit-org") == "ghs_cached"
        mock_detect.assert_not_called()

    def test_exchanges_jwt_for_installation_token(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.delenv("VRG_APP_ID", raising=False)
        monkeypatch.delenv("VRG_PRIVATE_KEY_PATH", raising=False)
        config_dir = tmp_path / ".config" / "vergil"
        config_dir.mkdir(parents=True)
        (config_dir / "app.env").write_text("APP_ID=12345\n")
        (config_dir / "app.pem").write_text("fake-key\n")
        with (
            patch("vergil_tooling.lib.github._generate_jwt", return_value="fake-jwt"),
            patch(
                "vergil_tooling.lib.github._resolve_installations",
                return_value={"test-org": "67890"},
            ),
            patch("vergil_tooling.lib.github._jwt_api_request") as mock_req,
        ):
            mock_req.return_value = {"token": "ghs_install_token_abc"}
            token = github.get_installation_token(org="test-org")
        assert token == "ghs_install_token_abc"  # noqa: S105
        mock_req.assert_called_once_with(
            "/app/installations/67890/access_tokens",
            "fake-jwt",
            method="POST",
        )

    def test_finds_the_installation_for_a_differently_cased_org(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # GitHub owner logins are case-insensitive (#5053).
        _configure_app(tmp_path, monkeypatch)
        with (
            patch("vergil_tooling.lib.github._generate_jwt", return_value="fake-jwt"),
            patch(
                "vergil_tooling.lib.github._resolve_installations",
                return_value={"other-org": "111", "Test-Org": "67890"},
            ),
            patch("vergil_tooling.lib.github._jwt_api_request") as mock_req,
        ):
            mock_req.return_value = {"token": "ghs_install_token_abc"}
            token = github.get_installation_token(org="tEST-oRG", require_installation=True)
        assert token == "ghs_install_token_abc"  # noqa: S105
        mock_req.assert_called_once_with(
            "/app/installations/67890/access_tokens",
            "fake-jwt",
            method="POST",
        )

    def test_returns_none_and_warns_once_when_org_not_in_installations(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        # Cwd-scoped callers (require_installation=False) keep the ambient
        # fallback for an owner the App is not installed on (#2070, #3214),
        # but the identity switch is announced, once per owner.
        import logging

        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.delenv("VRG_APP_ID", raising=False)
        monkeypatch.delenv("VRG_PRIVATE_KEY_PATH", raising=False)
        config_dir = tmp_path / ".config" / "vergil"
        config_dir.mkdir(parents=True)
        (config_dir / "app.env").write_text("APP_ID=12345\n")
        (config_dir / "app.pem").write_text("fake-key\n")
        with (
            patch("vergil_tooling.lib.github._generate_jwt", return_value="jwt"),
            patch(
                "vergil_tooling.lib.github._resolve_installations",
                return_value={"other-org": "111"},
            ),
            caplog.at_level(logging.WARNING, logger="vergil_tooling.lib.github"),
        ):
            assert github.get_installation_token(org="missing-org") is None
            assert github.get_installation_token(org="missing-org") is None
        warnings = [r for r in caplog.records if "no installation" in r.getMessage()]
        assert len(warnings) == 1
        assert "'missing-org'" in warnings[0].getMessage()
        assert "other-org" in warnings[0].getMessage()
        assert "ambient" in warnings[0].getMessage()

    def test_no_installation_warning_lists_none_when_app_has_no_installations(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        import logging

        _configure_app(tmp_path, monkeypatch)
        with (
            patch("vergil_tooling.lib.github._generate_jwt", return_value="jwt"),
            patch("vergil_tooling.lib.github._resolve_installations", return_value={}),
            caplog.at_level(logging.WARNING, logger="vergil_tooling.lib.github"),
        ):
            assert github.get_installation_token(org="missing-org") is None
        assert "known: none" in caplog.text

    def test_raises_when_required_and_org_has_no_installation(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.delenv("VRG_APP_ID", raising=False)
        monkeypatch.delenv("VRG_PRIVATE_KEY_PATH", raising=False)
        config_dir = tmp_path / ".config" / "vergil"
        config_dir.mkdir(parents=True)
        (config_dir / "app.env").write_text("APP_ID=12345\n")
        (config_dir / "app.pem").write_text("fake-key\n")
        with (
            patch("vergil_tooling.lib.github._generate_jwt", return_value="jwt"),
            patch(
                "vergil_tooling.lib.github._resolve_installations",
                return_value={"org-b": "222", "org-a": "111"},
            ),
            pytest.raises(github.NoInstallationError) as excinfo,
        ):
            github.get_installation_token(org="missing-org", require_installation=True)
        assert excinfo.value.org == "missing-org"
        assert excinfo.value.known == ["org-a", "org-b"]

    def test_require_installation_returns_none_without_app_config(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # No App credentials -> ambient gh auth applies, which is not
        # installation-scoped; requiring an installation must not raise.
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.delenv("VRG_APP_ID", raising=False)
        monkeypatch.delenv("VRG_PRIVATE_KEY_PATH", raising=False)
        assert github.get_installation_token(org="some-org", require_installation=True) is None

    def test_caches_token_per_org(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.delenv("VRG_APP_ID", raising=False)
        monkeypatch.delenv("VRG_PRIVATE_KEY_PATH", raising=False)
        config_dir = tmp_path / ".config" / "vergil"
        config_dir.mkdir(parents=True)
        (config_dir / "app.env").write_text("APP_ID=12345\n")
        (config_dir / "app.pem").write_text("fake-key\n")
        with (
            patch("vergil_tooling.lib.github._generate_jwt", return_value="jwt"),
            patch(
                "vergil_tooling.lib.github._resolve_installations",
                return_value={"test-org": "67890"},
            ),
            patch("vergil_tooling.lib.github._jwt_api_request") as mock_req,
        ):
            mock_req.return_value = {"token": "ghs_token"}
            first = github.get_installation_token(org="test-org")
            second = github.get_installation_token(org="test-org")
        assert first == second == "ghs_token"
        assert mock_req.call_count == 1

    def test_raises_app_auth_error_when_jwt_signing_fails(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # openssl runs without text=True, so its stderr arrives as bytes.
        key_path = _configure_app(tmp_path, monkeypatch)
        err = subprocess.CalledProcessError(
            1, "openssl", output=b"\x00sig", stderr=b"unable to load key\n"
        )
        with (
            patch("vergil_tooling.lib.github._generate_jwt", side_effect=err),
            pytest.raises(github.AppAuthError) as excinfo,
        ):
            github.get_installation_token(org="test-org")
        assert excinfo.value.org == "test-org"
        assert excinfo.value.app_id == "12345"
        assert excinfo.value.key_path == key_path
        assert excinfo.value.detail == "unable to load key"
        assert excinfo.value.__cause__ is err
        assert "test-org" in str(excinfo.value)
        assert github._token_cache == {}

    def test_app_auth_error_detail_falls_back_to_exception_text(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _configure_app(tmp_path, monkeypatch)
        err = subprocess.CalledProcessError(1, "openssl")
        with (
            patch("vergil_tooling.lib.github._generate_jwt", side_effect=err),
            pytest.raises(github.AppAuthError) as excinfo,
        ):
            github.get_installation_token(org="test-org")
        assert excinfo.value.detail == str(err)

    def test_raises_app_auth_error_when_resolve_installations_fails(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _configure_app(tmp_path, monkeypatch)
        err = subprocess.CalledProcessError(1, "gh", output="", stderr="HTTP 401 Unauthorized")
        with (
            patch("vergil_tooling.lib.github._generate_jwt", return_value="fake-jwt"),
            patch("vergil_tooling.lib.github._resolve_installations", side_effect=err),
            pytest.raises(github.AppAuthError, match="HTTP 401 Unauthorized"),
        ):
            github.get_installation_token(org="test-org")

    def test_raises_app_auth_error_when_token_exchange_fails(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # urllib's HTTPError is an OSError: the rejected-key case.
        _configure_app(tmp_path, monkeypatch)
        err = urllib.error.HTTPError(
            "https://api.github.com/app/installations/67890/access_tokens",
            401,
            "Unauthorized",
            http.client.HTTPMessage(),
            None,
        )
        with (
            patch("vergil_tooling.lib.github._generate_jwt", return_value="fake-jwt"),
            patch(
                "vergil_tooling.lib.github._resolve_installations",
                return_value={"test-org": "67890"},
            ),
            patch("vergil_tooling.lib.github._jwt_api_request", side_effect=err),
            pytest.raises(github.AppAuthError) as excinfo,
        ):
            github.get_installation_token(org="test-org")
        assert "401" in excinfo.value.detail

    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            (
                b"{\"message\": \"'Expiration time' claim ('exp') is too far in the future\"}",
                "HTTP Error 401: Unauthorized on /app/installations/67890/access_tokens: "
                "GitHub said: 'Expiration time' claim ('exp') is too far in the future",
            ),
            (
                b"<html>oops</html>",
                "on /app/installations/67890/access_tokens (response body was not JSON)",
            ),
            (b'{"documentation_url": "x"}', "on /app/installations/67890/access_tokens"),
            (b"", "on /app/installations/67890/access_tokens"),
        ],
    )
    def test_token_exchange_401_detail_names_endpoint_and_github_message(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        body: bytes,
        expected: str,
    ) -> None:
        _configure_app(tmp_path, monkeypatch)
        err = urllib.error.HTTPError(
            "https://api.github.com/app/installations/67890/access_tokens",
            401,
            "Unauthorized",
            http.client.HTTPMessage(),
            io.BytesIO(body),
        )
        with (
            patch("vergil_tooling.lib.github._generate_jwt", return_value="fake-jwt"),
            patch(
                "vergil_tooling.lib.github._resolve_installations",
                return_value={"test-org": "67890"},
            ),
            patch("vergil_tooling.lib.github._jwt_api_request", side_effect=err),
            pytest.raises(github.AppAuthError) as excinfo,
        ):
            github.get_installation_token(org="test-org")
        assert expected in excinfo.value.detail
        assert "fake-jwt" not in excinfo.value.detail
        assert github._token_cache == {}

    def test_token_exchange_401_unreadable_body_is_reported(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _configure_app(tmp_path, monkeypatch)
        err = urllib.error.HTTPError(
            "https://api.github.com/app/installations",
            401,
            "Unauthorized",
            http.client.HTTPMessage(),
            None,
        )
        with (
            patch("vergil_tooling.lib.github._generate_jwt", return_value="fake-jwt"),
            patch("vergil_tooling.lib.github._resolve_installations", side_effect=err),
            patch.object(err, "read", side_effect=OSError("connection reset")),
            pytest.raises(github.AppAuthError) as excinfo,
        ):
            github.get_installation_token(org="test-org")
        assert excinfo.value.detail == (
            "HTTP Error 401: Unauthorized on /app/installations "
            "(response body unreadable: connection reset)"
        )

    def test_jwt_http_error_detail_reports_truncated_body(self) -> None:
        err = urllib.error.HTTPError(
            "https://api.github.com/app/installations",
            401,
            "Unauthorized",
            http.client.HTTPMessage(),
            None,
        )
        with patch.object(err, "read", side_effect=http.client.IncompleteRead(b"{", 10)):
            detail = github._jwt_http_error_detail(err)
        assert detail.startswith(
            "HTTP Error 401: Unauthorized on /app/installations (response body unreadable: "
        )

    def test_jwt_http_error_detail_truncates_long_message(self) -> None:
        long = "x" * 1000
        err = urllib.error.HTTPError(
            "https://api.github.com/app/installations",
            401,
            "Unauthorized",
            http.client.HTTPMessage(),
            io.BytesIO(json.dumps({"message": long}).encode()),
        )
        detail = github._jwt_http_error_detail(err)
        assert detail.endswith("GitHub said: " + "x" * 300)

    def test_jwt_http_error_detail_records_request_id(self) -> None:
        err = _jwt_http_error(
            401,
            request_id="C0DE:5EED:1:2:3",
            body=b'{"message": "A JSON web token could not be decoded"}',
        )
        detail = github._jwt_http_error_detail(err)
        assert detail == (
            "HTTP Error 401: Unauthorized on /app/installations (request ID C0DE:5EED:1:2:3): "
            "GitHub said: A JSON web token could not be decoded"
        )

    def test_persistent_401_raises_app_auth_error_with_request_id(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The real request path end to end: every attempt is rejected, so the
        # mint fails loudly after the retries with the last response's detail.
        _configure_app(tmp_path, monkeypatch)
        attempts = github.retry.MAX_RETRIES + 1
        errors = [
            _jwt_http_error(401, request_id=f"ID-{i}", body=b'{"message": "Bad credentials"}')
            for i in range(attempts)
        ]
        with (
            patch("vergil_tooling.lib.github._generate_jwt", return_value="fake-jwt"),
            patch(_URLOPEN, side_effect=errors) as mock_open,
            patch("vergil_tooling.lib.github.time.sleep"),
            pytest.raises(github.AppAuthError) as excinfo,
        ):
            github.get_installation_token(org="test-org")
        assert mock_open.call_count == attempts
        assert excinfo.value.detail == (
            f"HTTP Error 401: Unauthorized on /app/installations (request ID ID-{attempts - 1}): "
            "GitHub said: Bad credentials"
        )

    def test_raises_app_auth_error_when_openssl_not_found(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _configure_app(tmp_path, monkeypatch)
        with (
            patch(
                "vergil_tooling.lib.github._generate_jwt",
                side_effect=FileNotFoundError("openssl"),
            ),
            pytest.raises(github.AppAuthError, match="openssl"),
        ):
            github.get_installation_token(org="test-org")

    def test_raises_app_auth_error_when_key_file_unreadable(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Env-var configuration pointing at a key that is not there.
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("VRG_APP_ID", "777")
        monkeypatch.setenv("VRG_PRIVATE_KEY_PATH", str(tmp_path / "gone.pem"))
        with (
            patch(
                "vergil_tooling.lib.github._generate_jwt",
                side_effect=PermissionError("gone.pem"),
            ),
            pytest.raises(github.AppAuthError) as excinfo,
        ):
            github.get_installation_token(org="test-org")
        assert excinfo.value.app_id == "777"
        assert excinfo.value.key_path == tmp_path / "gone.pem"

    def test_raises_app_auth_error_on_malformed_api_response(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _configure_app(tmp_path, monkeypatch)
        with (
            patch("vergil_tooling.lib.github._generate_jwt", return_value="fake-jwt"),
            patch(
                "vergil_tooling.lib.github._resolve_installations",
                side_effect=json.JSONDecodeError("Expecting value", "<html>", 0),
            ),
            pytest.raises(github.AppAuthError, match="Expecting value"),
        ):
            github.get_installation_token(org="test-org")

    @pytest.mark.parametrize("response", [{}, {"token": ""}, {"token": 5}, ["ghs_x"]])
    def test_raises_app_auth_error_when_response_has_no_token(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        response: object,
    ) -> None:
        # An empty GH_TOKEN makes gh use its stored login: never hand one out.
        _configure_app(tmp_path, monkeypatch)
        with (
            patch("vergil_tooling.lib.github._generate_jwt", return_value="fake-jwt"),
            patch(
                "vergil_tooling.lib.github._resolve_installations",
                return_value={"test-org": "67890"},
            ),
            patch("vergil_tooling.lib.github._jwt_api_request", return_value=response),
            pytest.raises(github.AppAuthError, match="no installation token"),
        ):
            github.get_installation_token(org="test-org")
        assert github._token_cache == {}

    def test_gh_env_propagates_app_auth_error(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The lib path: no ambient-auth env (None) may come back from a mint failure.
        monkeypatch.setattr("vergil_tooling.lib.github._gh_env", _real_gh_env)
        _configure_app(tmp_path, monkeypatch)
        with (
            patch("vergil_tooling.lib.github.detect_org", return_value="test-org"),
            patch(
                "vergil_tooling.lib.github._generate_jwt",
                side_effect=FileNotFoundError("openssl"),
            ),
            pytest.raises(github.AppAuthError),
        ):
            github._gh_env()

    def test_refreshes_expired_cache(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.delenv("VRG_APP_ID", raising=False)
        monkeypatch.delenv("VRG_PRIVATE_KEY_PATH", raising=False)
        config_dir = tmp_path / ".config" / "vergil"
        config_dir.mkdir(parents=True)
        (config_dir / "app.env").write_text("APP_ID=12345\n")
        (config_dir / "app.pem").write_text("fake-key\n")
        github._token_cache["test-org"] = ("old_token", 0.0)
        with (
            patch("vergil_tooling.lib.github._generate_jwt", return_value="jwt"),
            patch(
                "vergil_tooling.lib.github._resolve_installations",
                return_value={"test-org": "67890"},
            ),
            patch("vergil_tooling.lib.github._jwt_api_request") as mock_req,
        ):
            mock_req.return_value = {"token": "new_token"}
            token = github.get_installation_token(org="test-org")
        assert token == "new_token"  # noqa: S105


# -- is_draft / head_ref (issue #1423) ----------------------------------------


def test_github_has_no_login_free_branch_lookup() -> None:
    """A PR is found by its branch only through the trust layer (GHSA-r4j2-cwcp-xg56)."""
    for name in ("pr_for_branch", "closed_pr_for_branch", "_first_pr_for_branch"):
        assert not hasattr(github, name)


def test_is_draft_true() -> None:
    with patch("vergil_tooling.lib.github.read_output", return_value="true"):
        assert github.is_draft("1423") is True


def test_is_draft_false() -> None:
    with patch("vergil_tooling.lib.github.read_output", return_value="false"):
        assert github.is_draft("1423") is False


def test_head_ref() -> None:
    with patch("vergil_tooling.lib.github.read_output", return_value="feature/1423-x"):
        assert github.head_ref("1423") == "feature/1423-x"


def test_base_ref() -> None:
    with patch("vergil_tooling.lib.github.read_output", return_value="develop") as mock_read:
        assert github.base_ref("3555") == "develop"
    assert "baseRefName" in mock_read.call_args.args


def test_merge_commit_sha_reads_merge_commit_oid() -> None:
    with patch("vergil_tooling.lib.github.read_output", return_value="cafef00dbabe") as mock_read:
        assert github.merge_commit_sha("1423") == "cafef00dbabe"
    args = mock_read.call_args.args
    assert "mergeCommit" in args
    # The jq default keeps an unmerged PR from yielding "null".
    assert any("mergeCommit.oid" in a for a in args)


# -- pr_closing_references / close_issue (issue #4002) -------------------------

_GH = "vergil_tooling.lib.github"


def _closing_payload(
    nodes: list[object], *, total: int | None = None, state: str = "MERGED"
) -> dict[str, object]:
    return {
        "repository": {
            "pullRequest": {
                "state": state,
                "mergedAt": "2026-11-08T12:00:00Z",
                "closingIssuesReferences": {
                    "totalCount": len(nodes) if total is None else total,
                    "nodes": nodes,
                },
            }
        }
    }


def _node(number: int, state: str, repo: str = "o/r") -> dict[str, object]:
    return {"number": number, "state": state, "repository": {"nameWithOwner": repo}}


def test_pr_closing_references_reads_githubs_own_list() -> None:
    payload = _closing_payload([_node(7, "OPEN"), _node(8, "CLOSED", repo="o/other")])
    with (
        patch(f"{_GH}.pr_repo_and_number", return_value=("o/r", 123)),
        patch(f"{_GH}.graphql", return_value=payload) as gql,
    ):
        refs = github.pr_closing_references("123")
    assert gql.call_args.kwargs == {"owner": "o", "name": "r", "number": 123}
    assert "closingIssuesReferences" in gql.call_args.args[0]
    assert refs.ref == "o/r#123"
    assert refs.state == "MERGED"
    assert refs.merged_at == "2026-11-08T12:00:00Z"
    assert refs.issues == (
        github.ClosingIssue(repo="o/r", number=7, state="OPEN"),
        github.ClosingIssue(repo="o/other", number=8, state="CLOSED"),
    )
    assert refs.issues[1].ref == "o/other#8"


def test_pr_closing_references_refuses_truncated_list() -> None:
    payload = _closing_payload([_node(7, "OPEN")], total=101)
    with (
        patch(f"{_GH}.pr_repo_and_number", return_value=("o/r", 123)),
        patch(f"{_GH}.graphql", return_value=payload),
        pytest.raises(github.GitHubAPIError) as excinfo,
    ):
        github.pr_closing_references("123")
    assert "lists 101 closing references but returned 1" in (excinfo.value.stderr or "")


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"repository": {"pullRequest": {"state": "MERGED", "mergedAt": None}}},
        _closing_payload([_node(7, "OPEN")], state="WEIRD"),
        _closing_payload([{"number": 7, "state": "OPEN"}]),
        _closing_payload([_node(7, "UNKNOWN")]),
        _closing_payload([_node(0, "OPEN")]),
        _closing_payload(
            [{"number": True, "state": "OPEN", "repository": {"nameWithOwner": "o/r"}}]
        ),
    ],
)
def test_pr_closing_references_refuses_malformed_response(payload: dict[str, object]) -> None:
    with (
        patch(f"{_GH}.pr_repo_and_number", return_value=("o/r", 123)),
        patch(f"{_GH}.graphql", return_value=payload),
        pytest.raises(github.GitHubAPIError, match="closing issue references"),
    ):
        github.pr_closing_references("123")


def test_pr_closing_references_refuses_non_string_merged_at() -> None:
    payload = {"repository": {"pullRequest": {"state": "MERGED", "mergedAt": 5}}}
    with (
        patch(f"{_GH}.pr_repo_and_number", return_value=("o/r", 123)),
        patch(f"{_GH}.graphql", return_value=payload),
        pytest.raises(github.GitHubAPIError, match="mergedAt"),
    ):
        github.pr_closing_references("123")


def test_close_issue_closes_as_completed_with_comment() -> None:
    with patch(f"{_GH}.run") as run:
        github.close_issue("o/r", 7, comment="Completed by PR o/r#123.")
    run.assert_called_once_with(
        "issue",
        "close",
        "7",
        "--repo",
        "o/r",
        "--reason",
        "completed",
        "--comment",
        "Completed by PR o/r#123.",
    )


def test_close_issue_closes_as_not_planned_when_asked() -> None:
    with patch(f"{_GH}.run") as run:
        github.close_issue(
            "o/r",
            7,
            comment="Duplicate of #3: a concurrent run opened it first.",
            reason="not planned",
        )
    run.assert_called_once_with(
        "issue",
        "close",
        "7",
        "--repo",
        "o/r",
        "--reason",
        "not planned",
        "--comment",
        "Duplicate of #3: a concurrent run opened it first.",
    )


# -- repo_exists (issues #2709, #4907) ---------------------------------------
def test_repo_exists_does_not_read_visibility() -> None:
    # The probe asks GitHub for the repo's name only, never its visibility.
    # A missing repo returns False; any other API error raises.
    github._repo_probe.cache_clear()
    with patch(
        "vergil_tooling.lib.github.read_json", return_value={"nameWithOwner": "org/repo"}
    ) as rj:
        assert github.repo_exists("org", "repo") is True
    rj.assert_called_once_with("repo", "view", "org/repo", "--json", "nameWithOwner")
    assert not any("visibility" in str(arg).lower() for arg in rj.call_args.args)

    github._repo_probe.cache_clear()
    not_found = github.GitHubAPIError(
        1, ["gh", "repo", "view"], stderr="GraphQL: Could not resolve to a Repository"
    )
    with patch("vergil_tooling.lib.github.read_json", side_effect=not_found):
        assert github.repo_exists("org", "ghost-repo") is False

    github._repo_probe.cache_clear()
    other = github.GitHubAPIError(1, ["gh", "repo", "view"], stderr="HTTP 401: Bad credentials")
    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=other),
        pytest.raises(github.GitHubAPIError, match="Bad credentials"),
    ):
        github.repo_exists("org", "repo")


def test_repo_exists_raises_on_not_found_text_that_is_not_a_404() -> None:
    # #5646: a failure whose text contains "not found" is not a definite "absent".
    github._repo_probe.cache_clear()
    other = github.GitHubAPIError(1, ["gh", "repo", "view"], stderr="gh: keyring entry not found")
    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=other),
        pytest.raises(github.GitHubAPIError, match="keyring entry not found"),
    ):
        github.repo_exists("org", "repo")


def test_repo_exists_memoizes_one_probe_per_repo() -> None:
    github._repo_probe.cache_clear()
    with patch(
        "vergil_tooling.lib.github.read_json", return_value={"nameWithOwner": "org/repo"}
    ) as rj:
        assert github.repo_exists("org", "repo") is True
        assert github.repo_exists("org", "repo") is True
    assert rj.call_count == 1


def test_repo_exists_does_not_memoize_a_missing_repo() -> None:
    # Only a found repo is remembered: a repo created later in the same
    # process is seen on the next probe.
    github._repo_probe.cache_clear()
    not_found = github.GitHubAPIError(
        1, ["gh", "repo", "view"], stderr="GraphQL: Could not resolve to a Repository"
    )
    with patch(
        "vergil_tooling.lib.github.read_json",
        side_effect=[not_found, {"nameWithOwner": "org/new"}],
    ):
        assert github.repo_exists("org", "new") is False
        assert github.repo_exists("org", "new") is True


# -- repo_is_archived / is_archived_repo_refusal (issue #5212) ---------------
@pytest.mark.parametrize("archived", [True, False])
def test_repo_is_archived_reads_the_repo_state_on_every_call(archived: bool) -> None:
    with patch("vergil_tooling.lib.github.read_json", return_value={"isArchived": archived}) as rj:
        assert github.repo_is_archived("org", "repo") is archived
        assert github.repo_is_archived("org", "repo") is archived
    rj.assert_called_with("repo", "view", "org/repo", "--json", "isArchived")
    assert rj.call_count == 2  # never memoized: a retire archives the repo mid-run


@pytest.mark.parametrize("data", [{}, {"isArchived": None}, {"isArchived": "false"}, [True]])
def test_repo_is_archived_fails_loud_on_a_missing_answer(data: object) -> None:
    with (
        patch("vergil_tooling.lib.github.read_json", return_value=data),
        pytest.raises(github.GitHubAPIError, match="missing or non-boolean isArchived"),
    ):
        github.repo_is_archived("org", "repo")


def test_repo_is_archived_propagates_a_read_failure() -> None:
    failure = github.GitHubAPIError(1, ["gh", "repo", "view"], stderr="HTTP 401: Bad credentials")
    with (
        patch("vergil_tooling.lib.github.read_json", side_effect=failure),
        pytest.raises(github.GitHubAPIError, match="Bad credentials"),
    ):
        github.repo_is_archived("org", "repo")


@pytest.mark.parametrize(
    ("stderr", "stdout", "expected"),
    [
        ("gh: Repository was archived so is read-only", "", True),
        ("", '{"errors":[{"message":"Repository was archived so is read-only"}]}', True),
        ("gh: Sub issue may only have one parent", "", False),
        ("HTTP 403: Resource not accessible by integration", "", False),
        ("", "", False),
    ],
)
def test_is_archived_repo_refusal_matches_only_that_refusal(
    stderr: str, stdout: str, expected: bool
) -> None:
    exc = github.GitHubAPIError(1, ["gh", "api", "graphql"], output=stdout, stderr=stderr)
    assert github.is_archived_repo_refusal(exc) is expected


@pytest.mark.parametrize("data", [{}, {"nameWithOwner": ""}, ["org/repo"]])
def test_repo_exists_fails_loud_on_empty(data: object) -> None:
    github._repo_probe.cache_clear()
    with (
        patch("vergil_tooling.lib.github.read_json", return_value=data),
        pytest.raises(github.GitHubAPIError, match="empty or missing nameWithOwner"),
    ):
        github.repo_exists("org", "repo")


@pytest.mark.parametrize(
    ("detail", "expected"),
    [
        ("GraphQL: Could not resolve to a Repository with the name 'o/r'.", True),
        ("HTTP 404: Not Found", True),
        ("HTTP 401: Bad credentials", False),
        # "not found" alone is not a 404: an unrelated error must not read as absent.
        ("gh: token not found in keyring", False),
        ("error: config file not found", False),
        ("HTTP 4040: Not Found", False),
    ],
)
def test_is_repo_not_found(detail: str, *, expected: bool) -> None:
    exc = github.GitHubAPIError(1, ["gh", "repo", "view"], "", detail)
    assert github.is_repo_not_found(exc) is expected


# --- #3170: stale check-runs and the bounded, visible check wait ---

_STALE_LINK = "https://github.com/o/r/actions/runs/37969487090/job/113954201447"


def _stale_rollup_node(
    link: str = _STALE_LINK, status: str = "IN_PROGRESS", conclusion: str = "SUCCESS"
) -> dict[str, str]:
    """A statusCheckRollup CheckRun node GitHub left non-COMPLETED with a conclusion."""
    return {
        "__typename": "CheckRun",
        "name": "quality / matrix",
        "status": status,
        "conclusion": conclusion,
        "detailsUrl": link,
        "completedAt": "2026-10-09T17:59:11Z",
    }


@pytest.mark.parametrize(
    ("status", "conclusion", "bucket"),
    [
        ("IN_PROGRESS", "SUCCESS", "pass"),  # the #3170 stale check-run
        ("QUEUED", "FAILURE", "fail"),
        ("IN_PROGRESS", "cancelled", "cancel"),  # case-insensitive
        ("IN_PROGRESS", "NEUTRAL", "skipping"),
        ("COMPLETED", "SKIPPED", "skipping"),
        ("COMPLETED", "TIMED_OUT", "fail"),
        ("COMPLETED", "STARTUP_FAILURE", "fail"),
        ("IN_PROGRESS", "", "pending"),  # genuinely running: no conclusion yet
        ("IN_PROGRESS", None, "pending"),
        ("COMPLETED", "STALE", "pending"),  # gh itself reads STALE as pending
    ],
)
def test_check_run_bucket_is_decided_by_conclusion(
    status: str, conclusion: str | None, bucket: str
) -> None:
    assert github.check_run_bucket(status, conclusion) == bucket


def test_pr_checks_treats_stale_in_progress_success_as_passed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The #3170 incident: gh pr checks reports the check IN_PROGRESS/pending
    # (it derives state from status unless status is COMPLETED), while the
    # rollup carries conclusion=SUCCESS and completedAt. It must read as passed.
    payload = json.dumps(
        [
            {
                "name": "quality / matrix",
                "bucket": "pending",
                "state": "IN_PROGRESS",
                "link": _STALE_LINK,
            },
            {"name": "build", "bucket": "pass", "state": "SUCCESS", "link": "https://x/1"},
        ]
    )
    rollup = json.dumps([_stale_rollup_node(), {"__typename": "StatusContext", "context": "x"}])
    with patch("vergil_tooling.lib.retry.subprocess.run") as mock_run:
        mock_run.side_effect = [
            _completed(returncode=8, stdout=payload),
            _completed(returncode=0, stdout=rollup),
        ]
        checks = github.pr_checks("https://github.com/pr/1")
    assert checks[0]["bucket"] == "pass"
    assert checks[0]["state"] == "SUCCESS"
    assert checks[1] == {
        "name": "build",
        "bucket": "pass",
        "state": "SUCCESS",
        "link": "https://x/1",
    }
    rollup_cmd = mock_run.call_args_list[1].args[0]
    assert rollup_cmd[:4] == ("gh", "pr", "view", "https://github.com/pr/1")
    assert "statusCheckRollup" in rollup_cmd
    err = capsys.readouterr().err
    assert (
        "Warning: GitHub still shows check 'quality / matrix' as IN_PROGRESS, "
        "but it already finished with SUCCESS. Treating it as passed "
        "(known GitHub glitch, #3170). Job: " + _STALE_LINK
    ) in err


def test_pr_checks_keeps_genuinely_running_check_pending() -> None:
    payload = [{"name": "deploy", "bucket": "pending", "state": "IN_PROGRESS", "link": "u"}]
    runs = {"u": ("IN_PROGRESS", ""), "other": ("IN_PROGRESS", "SUCCESS")}
    with patch.object(github, "_rollup_check_runs", return_value=runs):
        assert github._reconcile_stale_checks("1", payload)[0]["bucket"] == "pending"


def test_reconcile_skips_rollup_when_nothing_pending() -> None:
    checks = [{"name": "a", "bucket": "pass", "state": "SUCCESS", "link": "u"}]
    with patch.object(github, "_rollup_check_runs") as rollup:
        assert github._reconcile_stale_checks("1", checks) == checks
    rollup.assert_not_called()


def test_reconcile_warns_once_per_stale_check_run(capsys: pytest.CaptureFixture[str]) -> None:
    runs = {_STALE_LINK: ("IN_PROGRESS", "SUCCESS")}
    with patch.object(github, "_rollup_check_runs", return_value=runs):
        for _ in range(3):
            github._reconcile_stale_checks(
                "1",
                [{"name": "m", "bucket": "pending", "state": "IN_PROGRESS", "link": _STALE_LINK}],
            )
    assert capsys.readouterr().err.count("GitHub still shows check 'm'") == 1


def test_reconcile_check_completed_between_calls_is_reclassified_silently(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # #3182: gh pr checks saw the check pending, but it finished before the
    # rollup call. COMPLETED/SUCCESS is normal, not stale: no warning.
    runs = {_STALE_LINK: ("COMPLETED", "SUCCESS")}
    with patch.object(github, "_rollup_check_runs", return_value=runs):
        checks = github._reconcile_stale_checks(
            "1",
            [{"name": "m", "bucket": "pending", "state": "IN_PROGRESS", "link": _STALE_LINK}],
        )
    assert checks[0]["bucket"] == "pass"
    assert checks[0]["state"] == "SUCCESS"
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    ("conclusion", "bucket", "word"),
    [
        ("FAILURE", "fail", "failed"),
        ("CANCELLED", "cancel", "cancelled"),
        ("SKIPPED", "skipping", "skipped"),
    ],
)
def test_reconcile_stale_warning_names_outcome_in_plain_words(
    capsys: pytest.CaptureFixture[str], conclusion: str, bucket: str, word: str
) -> None:
    runs = {_STALE_LINK: ("IN_PROGRESS", conclusion)}
    with patch.object(github, "_rollup_check_runs", return_value=runs):
        checks = github._reconcile_stale_checks(
            "1",
            [{"name": "m", "bucket": "pending", "state": "IN_PROGRESS", "link": _STALE_LINK}],
        )
    assert checks[0]["bucket"] == bucket
    err = capsys.readouterr().err
    assert f"already finished with {conclusion}. Treating it as {word} " in err


@pytest.mark.parametrize("rollup", [{"nodes": []}, "text", [None]])
def test_rollup_check_runs_rejects_a_malformed_rollup(rollup: object) -> None:
    # Never "no runs" for a rollup that is not a list of nodes (#4058).
    with (
        patch.object(github, "read_json", return_value=rollup),
        pytest.raises(github.GitHubAPIError, match="unexpected response shape"),
    ):
        github._rollup_check_runs("1")


def test_rollup_check_runs_maps_details_url_and_tolerates_null() -> None:
    nodes = [
        {"__typename": "StatusContext", "context": "ext", "state": "SUCCESS"},
        {"__typename": "CheckRun", "name": "no-url", "status": "QUEUED"},
        _stale_rollup_node(),
        {"__typename": "CheckRun", "detailsUrl": "u2"},  # missing status/conclusion
    ]
    with patch.object(github, "read_json", return_value=nodes):
        assert github._rollup_check_runs("1") == {
            _STALE_LINK: ("IN_PROGRESS", "SUCCESS"),
            "u2": ("", ""),
        }
    with patch.object(github, "read_json", return_value=None):
        assert github._rollup_check_runs("1") == {}


def test_failed_check_names_reports_stale_check_that_concluded_in_failure() -> None:
    payload = json.dumps([{"name": "quality / matrix", "bucket": "pending", "link": _STALE_LINK}])
    with (
        patch.object(
            github, "_rollup_check_runs", return_value={_STALE_LINK: ("IN_PROGRESS", "FAILURE")}
        ),
        patch.object(github, "_superseded_check_names", return_value=set()),
        patch(
            "vergil_tooling.lib.retry.subprocess.run",
            return_value=_completed(returncode=8, stdout=payload),
        ),
    ):
        assert github.failed_check_names("https://github.com/pr/1") == ["quality / matrix"]


def test_wait_for_checks_returns_on_stale_check_without_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # End to end through pr_checks: the stale check is terminal on the first poll.
    payload = json.dumps(
        [
            {
                "name": "quality / matrix",
                "bucket": "pending",
                "state": "IN_PROGRESS",
                "link": _STALE_LINK,
            }
        ]
    )
    monkeypatch.setattr(
        github, "_rollup_check_runs", lambda pr: {_STALE_LINK: ("IN_PROGRESS", "SUCCESS")}
    )
    monkeypatch.setattr(github.time, "sleep", lambda s: pytest.fail("must not wait"))
    with patch(
        "vergil_tooling.lib.retry.subprocess.run",
        return_value=_completed(returncode=8, stdout=payload),
    ):
        github.wait_for_checks("934", required=())


def test_wait_for_checks_deadline_names_pending_checks_and_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        github,
        "pr_checks",
        lambda pr: [
            {
                "name": "test / unit",
                "bucket": "pending",
                "state": "IN_PROGRESS",
                "link": _STALE_LINK,
            },
            {"name": "CodeQL", "bucket": "pending", "state": "QUEUED", "link": ""},
            {"name": "lint", "bucket": "pass", "state": "SUCCESS", "link": "https://x/2"},
        ],
    )
    monkeypatch.setattr(github, "orphaned_check_names", lambda pr: [])
    monkeypatch.setattr(github, "job_status", lambda repo, job_id: "in_progress")
    clock = iter([0.0, 5000.0])
    monkeypatch.setattr(github.time, "monotonic", lambda: next(clock))
    with pytest.raises(github.ChecksTimeoutError) as excinfo:
        github.wait_for_checks("934", poll_timeout=3600, required=())
    message = str(excinfo.value)
    assert "checks still pending after 3600s" in message
    assert f"test / unit ({_STALE_LINK})" in message
    assert "CodeQL (no link)" in message
    assert "lint" not in message
    assert excinfo.value.pending == [("test / unit", _STALE_LINK), ("CodeQL", "")]
    # The check whose job is in progress is slow, not stuck (#4200); CodeQL has no job.
    assert excinfo.value.running == [
        ("test / unit", "https://github.com/o/r/actions/runs/37969487090")
    ]
    assert isinstance(excinfo.value, github.GitHubAPIError)  # existing handlers still catch it


def test_wait_for_checks_deadline_with_no_checks_registered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(github, "pr_checks", lambda pr: [])
    monkeypatch.setattr(github, "orphaned_check_names", lambda pr: [])
    with pytest.raises(github.ChecksTimeoutError, match="no checks registered") as excinfo:
        github.wait_for_checks("934", poll_timeout=0, required=())
    assert excinfo.value.pending == []
    assert excinfo.value.running == []


def test_wait_for_checks_deadline_comes_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(github.CHECKS_TIMEOUT_ENV, "90")
    _stub_checks(monkeypatch, lambda: False)
    monkeypatch.setattr(github, "orphaned_check_names", lambda pr: [])
    clock = iter([0.0, 89.0, 90.0])
    monkeypatch.setattr(github.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(github.time, "sleep", lambda s: None)
    with pytest.raises(github.ChecksTimeoutError, match="after 90s"):
        github.wait_for_checks("934", required=())


def test_wait_for_checks_reports_pending_durations(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    running = {"name": "test / unit", "bucket": "pending", "state": "IN_PROGRESS", "link": "a"}
    queued = {"name": "package", "bucket": "pending", "state": "QUEUED", "link": "b"}
    done = {"name": "test / unit", "bucket": "pass", "state": "SUCCESS", "link": "a"}
    batches = iter(
        [
            [running],  # t=0: first report
            [running],  # t=30: unchanged, under the interval -> silent
            [running],  # t=65: unchanged but interval elapsed -> re-report
            [running, queued],  # t=70: set changed -> report
            [done, {**queued, "bucket": "pass"}],  # terminal
        ]
    )
    monkeypatch.setattr(github, "pr_checks", lambda pr: next(batches))
    clock = iter([0.0, 0.0, 30.0, 65.0, 3725.0])
    monkeypatch.setattr(github.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(github.time, "sleep", lambda s: None)
    github.wait_for_checks("934", poll_timeout=100000, required=())
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("Pending")]
    assert lines == [
        "Pending checks: test / unit (0s)",
        "Pending checks: test / unit (1m05s)",
        "Pending checks: test / unit (1h02m), package (0s)",
    ]


def test_checks_timeout_secs_default_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    assert github.checks_timeout_secs() == 4500
    monkeypatch.setenv(github.CHECKS_TIMEOUT_ENV, " 5400 ")
    assert github.checks_timeout_secs() == 5400
    monkeypatch.setenv(github.CHECKS_TIMEOUT_ENV, "")
    assert github.checks_timeout_secs() == 4500


@pytest.mark.parametrize("raw", ["soon", "0", "-5", "1.5"])
def test_checks_timeout_secs_rejects_bad_override(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    # The deadline is what stops a stale check hanging a merge forever, so a bad
    # value fails loudly instead of silently falling back or disabling it.
    monkeypatch.setenv(github.CHECKS_TIMEOUT_ENV, raw)
    with pytest.raises(ValueError, match="VRG_CHECKS_TIMEOUT must be a positive"):
        github.checks_timeout_secs()


def test_orphan_grace_secs_default_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    assert github.orphan_grace_secs() == 300
    monkeypatch.setenv(github.ORPHAN_GRACE_ENV, " 600 ")
    assert github.orphan_grace_secs() == 600
    monkeypatch.setenv(github.ORPHAN_GRACE_ENV, "")
    assert github.orphan_grace_secs() == 300


@pytest.mark.parametrize("raw", ["soon", "0", "-5", "1.5"])
def test_orphan_grace_secs_rejects_bad_override(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv(github.ORPHAN_GRACE_ENV, raw)
    with pytest.raises(ValueError, match="VRG_ORPHAN_GRACE must be a positive"):
        github.orphan_grace_secs()


# --- download_api_binary (#3171) ---


def _writing_run(
    outcomes: list[tuple[bytes, int, str]],
) -> tuple[Callable[..., subprocess.CompletedProcess[str]], list[dict[str, object]]]:
    """A fake ``subprocess.run`` that writes each outcome's bytes to ``stdout``."""
    calls: list[dict[str, object]] = []
    queue = list(outcomes)

    def fake_run(cmd: tuple[str, ...], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append({"cmd": cmd, **kwargs})
        body, returncode, stderr = queue.pop(0)
        fh = kwargs["stdout"]
        assert isinstance(fh, io.BufferedWriter)
        fh.write(body)
        if returncode:
            raise subprocess.CalledProcessError(returncode, cmd, None, stderr)
        return subprocess.CompletedProcess(cmd, 0, None, stderr)

    return fake_run, calls


class TestDownloadApiBinary:
    def test_streams_binary_body_to_dest(self, tmp_path: Path) -> None:
        body = b"PK\x03\x04\xff\x00binary"
        fake_run, calls = _writing_run([(body, 0, "")])
        dest = tmp_path / "a.zip"
        with patch("vergil_tooling.lib.github.subprocess.run", side_effect=fake_run):
            github.download_api_binary("repos/o/r/actions/artifacts/7/zip", dest)
        assert dest.read_bytes() == body
        assert calls[0]["cmd"] == ("gh", "api", "repos/o/r/actions/artifacts/7/zip")
        assert calls[0]["check"] is True
        assert "env" not in calls[0]

    def test_retry_truncates_the_partial_body(self, tmp_path: Path) -> None:
        fake_run, calls = _writing_run(
            [(b"partial-garbage", 1, "HTTP 502 Bad Gateway"), (b"full", 0, "")]
        )
        dest = tmp_path / "a.zip"
        with (
            patch("vergil_tooling.lib.github.subprocess.run", side_effect=fake_run),
            patch("vergil_tooling.lib.retry.time.sleep"),
            patch("vergil_tooling.lib.retry.random.random", return_value=0.5),
        ):
            github.download_api_binary("repos/o/r/actions/artifacts/7/zip", dest)
        assert dest.read_bytes() == b"full"
        assert len(calls) == 2

    def test_non_transient_failure_raises_api_error(self, tmp_path: Path) -> None:
        fake_run, calls = _writing_run([(b"", 1, "HTTP 410: Gone")])
        with (
            patch("vergil_tooling.lib.github.subprocess.run", side_effect=fake_run),
            pytest.raises(github.GitHubAPIError, match="410: Gone") as excinfo,
        ):
            github.download_api_binary("repos/o/r/actions/artifacts/7/zip", tmp_path / "a.zip")
        assert not isinstance(excinfo.value, github.MissingGitHubTokenError)
        assert len(calls) == 1

    def test_missing_token_raises_missing_token_error(self, tmp_path: Path) -> None:
        stderr = "gh: set the GH_TOKEN environment variable."
        fake_run, _ = _writing_run([(b"", 4, stderr)])
        with (
            patch("vergil_tooling.lib.github.subprocess.run", side_effect=fake_run),
            pytest.raises(github.MissingGitHubTokenError),
        ):
            github.download_api_binary("repos/o/r/actions/artifacts/7/zip", tmp_path / "a.zip")

    def test_injects_gh_env(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr("vergil_tooling.lib.github._gh_env", lambda: {"GH_TOKEN": "t"})
        fake_run, calls = _writing_run([(b"x", 0, "")])
        with patch("vergil_tooling.lib.github.subprocess.run", side_effect=fake_run):
            github.download_api_binary("repos/o/r/actions/artifacts/7/zip", tmp_path / "a.zip")
        assert calls[0]["env"] == {"GH_TOKEN": "t"}


# --------------------------------------------------------------------------- token source
# A registered token source reaches every gh call, and every retrying caller
# rebuilds its environment per attempt (#4496, epic vergil-project/.github#1168).

_BAD_CREDENTIALS = "HTTP 401: Bad credentials (https://api.github.com/graphql)"


class _Tokens:
    """A token source handing out *tokens* in order, one per call."""

    def __init__(self, *tokens: str) -> None:
        self._tokens = list(tokens)
        self.calls = 0

    def token(self) -> str:
        self.calls += 1
        return self._tokens.pop(0)


@pytest.fixture
def real_gh_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Undo the module's autouse ``_gh_env`` stub, with no App mode configured."""
    monkeypatch.setattr("vergil_tooling.lib.github._gh_env", _real_gh_env)
    for name in ("VRG_APP_ID", "VRG_PRIVATE_KEY_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        github,
        "get_installation_token",
        lambda **_kw: pytest.fail("the App mode must not be consulted with a token source"),
    )


def _gh_token_of(call: Any) -> str:
    return str(call.kwargs["env"]["GH_TOKEN"])


@pytest.mark.usefixtures("real_gh_env")
def test_gh_env_uses_registered_source_per_call() -> None:
    with (
        github.token_source(_Tokens("t1", "t2")),
        patch("vergil_tooling.lib.retry.subprocess.run", return_value=_completed()) as mock_run,
    ):
        github.run("pr", "list")
        github.run("pr", "list")
    assert [_gh_token_of(c) for c in mock_run.call_args_list] == ["t1", "t2"]


@pytest.mark.usefixtures("real_gh_env")
def test_gh_retry_after_401_rebuilds_env() -> None:
    err = subprocess.CalledProcessError(1, ("gh", "pr", "view"), "", _BAD_CREDENTIALS)
    with (
        github.token_source(_Tokens("t1", "t2")),
        patch(
            "vergil_tooling.lib.retry.subprocess.run", side_effect=[err, _completed(stdout="ok")]
        ) as mock_run,
        patch("vergil_tooling.lib.retry.time.sleep"),
    ):
        assert github.read_output("pr", "view") == "ok"
    assert [_gh_token_of(c) for c in mock_run.call_args_list] == ["t1", "t2"]


@pytest.mark.usefixtures("real_gh_env")
def test_run_tolerating_retry_rebuilds_env() -> None:
    # The gh pr checks call behind every wait_for_checks poll.
    with (
        github.token_source(_Tokens("t1", "t2")),
        patch(
            "vergil_tooling.lib.github.subprocess.run",
            side_effect=[
                _completed(returncode=1, stderr=_BAD_CREDENTIALS),
                _completed(returncode=0, stdout=_CHECKS_JSON),
            ],
        ) as mock_run,
        patch("vergil_tooling.lib.github.time.sleep"),
    ):
        assert github.pr_checks("https://github.com/o/r/pull/1")[0]["name"] == "build"
    assert [_gh_token_of(c) for c in mock_run.call_args_list] == ["t1", "t2"]


@pytest.mark.usefixtures("real_gh_env")
def test_post_json_once_takes_the_current_token_and_never_retries() -> None:
    # Sent exactly once by contract (a retry could duplicate a landed create),
    # so it has no retry to rebuild: each call takes the token current then.
    with (
        github.token_source(_Tokens("t1", "t2")),
        patch(
            "vergil_tooling.lib.github.subprocess.run",
            side_effect=[
                _completed(stdout='{"id": 1}'),
                _completed(returncode=1, stderr=_BAD_CREDENTIALS),
            ],
        ) as mock_run,
    ):
        assert github.post_json_once("repos/o/r/x", {}) == {"id": 1}
        with pytest.raises(github.GitHubAPIError, match="Bad credentials"):
            github.post_json_once("repos/o/r/x", {})
    assert [_gh_token_of(c) for c in mock_run.call_args_list] == ["t1", "t2"]


@pytest.mark.usefixtures("real_gh_env")
def test_post_json_with_status_takes_the_current_token_and_never_retries() -> None:
    with (
        github.token_source(_Tokens("t1", "t2")),
        patch(
            "vergil_tooling.lib.github.subprocess.run",
            side_effect=[
                _completed(stdout="HTTP/2.0 201 Created\n"),
                _completed(returncode=1, stdout="HTTP/2.0 401 Unauthorized\n"),
            ],
        ) as mock_run,
    ):
        assert github.post_json_with_status("repos/o/r/pages", {}).returncode == 0
        assert github.post_json_with_status("repos/o/r/pages", {}).returncode == 1
    assert [_gh_token_of(c) for c in mock_run.call_args_list] == ["t1", "t2"]


@pytest.mark.usefixtures("real_gh_env")
def test_download_api_binary_retry_rebuilds_env(tmp_path: Path) -> None:
    fake_run, calls = _writing_run([(b"", 1, _BAD_CREDENTIALS), (b"PK", 0, "")])
    dest = tmp_path / "a.zip"
    with (
        github.token_source(_Tokens("t1", "t2")),
        patch("vergil_tooling.lib.github.subprocess.run", side_effect=fake_run),
        patch("vergil_tooling.lib.retry.time.sleep"),
    ):
        github.download_api_binary("repos/o/r/actions/artifacts/7/zip", dest)
    assert dest.read_bytes() == b"PK"
    tokens = [cast("dict[str, str]", call["env"])["GH_TOKEN"] for call in calls]
    assert tokens == ["t1", "t2"]


@pytest.mark.usefixtures("real_gh_env")
def test_wait_for_checks_poll_picks_up_renewal(monkeypatch: pytest.MonkeyPatch) -> None:
    # Review focus 1: a renewal falls due between two polls of one wait. The
    # second poll's gh call carries the renewed token, and the replaced token
    # is revoked. The source is the real App token source (Task 1), with its
    # endpoints faked at the urllib boundary.
    fake = FakeGitHub()
    monkeypatch.setattr("urllib.request.urlopen", fake.urlopen)
    clock = Clock()
    key = _pem(rsa.generate_private_key(public_exponent=65537, key_size=2048))
    creds = AppCredentials(client_id="Iv23liClientId", private_key=key)
    pending = json.dumps([{"name": "build", "bucket": "pending", "state": "QUEUED", "link": ""}])
    monkeypatch.setattr(github, "_reconcile_stale_checks", lambda _pr, checks: checks)

    def _sleep(_secs: float) -> None:
        clock.now += 1801.0  # the poll interval that carries the token past renewal

    monkeypatch.setattr(github.time, "sleep", _sleep)
    source = AppTokenSource(
        creds, REPO, UPSTREAM_REFRESH_PERMISSIONS, expected_slug=SLUG, clock=clock
    )
    with (
        source,
        github.token_source(source),
        patch(
            "vergil_tooling.lib.github.subprocess.run",
            side_effect=[
                _completed(returncode=8, stdout=pending),
                _completed(returncode=0, stdout=_CHECKS_JSON),
            ],
        ) as mock_run,
    ):
        github.wait_for_checks("https://github.com/o/r/pull/1", poll_timeout=7200, required=())
        assert [_gh_token_of(c) for c in mock_run.call_args_list] == fake.minted
        assert fake.minted == ["ghs_token1", "ghs_token2"]
        assert fake.revoked == ["ghs_token1"]


@pytest.mark.parametrize("name", ["VRG_APP_ID", "VRG_PRIVATE_KEY_PATH"])
@pytest.mark.usefixtures("real_gh_env")
def test_source_and_app_mode_configured_refuses(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv(name, "x")
    source = _Tokens("t1")
    with pytest.raises(github.TokenSourceConflictError, match=name):
        github.set_token_source(source)
    assert not github.has_token_source()
    with pytest.raises(github.TokenSourceConflictError, match=name), github.token_source(source):
        pytest.fail("the block must not run")
    assert source.calls == 0


@pytest.mark.parametrize("name", ["VRG_APP_ID", "VRG_PRIVATE_KEY_PATH"])
@pytest.mark.usefixtures("real_gh_env")
def test_app_mode_set_after_registration_refuses_the_call(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    source = _Tokens("t1")
    with github.token_source(source):
        monkeypatch.setenv(name, "x")
        with pytest.raises(github.TokenSourceConflictError, match=name):
            github._gh_env()
    assert source.calls == 0


@pytest.mark.usefixtures("real_gh_env")
def test_token_source_context_restores_the_previous_source() -> None:
    outer, inner = _Tokens("o1", "o2"), _Tokens("i1")
    with github.token_source(outer):
        assert github.registered_token() == "o1"
        with github.token_source(inner):
            assert github.registered_token() == "i1"
        assert github.registered_token() == "o2"
        with github.token_source(None):
            assert not github.has_token_source()
        assert github.has_token_source()
    assert not github.has_token_source()
    assert github.registered_token() is None


def test_set_token_source_registers_and_clears(monkeypatch: pytest.MonkeyPatch) -> None:
    # Registration is context-local; restore the unset value for later tests.
    monkeypatch.setattr(github, "_token_source", github.contextvars.ContextVar("t", default=None))
    github.set_token_source(_Tokens("t1"))
    assert github.registered_token() == "t1"
    github.set_token_source(None)
    assert github.registered_token() is None


@pytest.mark.parametrize("minted", ["ghs_app", None])
def test_no_source_env_unchanged(monkeypatch: pytest.MonkeyPatch, minted: str | None) -> None:
    # With no source, _gh_env is the App mode's answer exactly, and a retrying
    # caller builds its environment once for all attempts, as it always has.
    monkeypatch.setattr("vergil_tooling.lib.github._gh_env", _real_gh_env)
    mints: list[object] = []

    def _mint(**kwargs: object) -> str | None:
        mints.append(kwargs)
        return minted

    monkeypatch.setattr(github, "get_installation_token", _mint)
    expected = None if minted is None else {**github.os.environ, "GH_TOKEN": minted}
    assert github._gh_env() == expected
    mints.clear()
    err = subprocess.CalledProcessError(1, ("gh", "pr", "view"), "", _BAD_CREDENTIALS)
    with (
        patch(
            "vergil_tooling.lib.retry.subprocess.run", side_effect=[err, _completed(stdout="ok")]
        ) as mock_run,
        patch("vergil_tooling.lib.retry.time.sleep"),
    ):
        assert github.read_output("pr", "view") == "ok"
    assert len(mints) == 1
    for call in mock_run.call_args_list:
        assert call.kwargs.get("env") == expected
