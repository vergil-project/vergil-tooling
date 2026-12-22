"""Tests for vergil_tooling.lib.pr_workflow.reported: a task's report-ready relay and submitted PR.

Epic vergil-project/.github#1818, spec §5.4 and plan Task 8. The relay is a real
ref on a local bare origin, read through the ref-store transport with no clone;
GitHub's answers come from :mod:`reported_stubs`' router.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling import reported_stubs as stubs
from tests.vergil_tooling.repo_owner_stubs import make_origins
from vergil_tooling.lib import develop_clone, github, trust
from vergil_tooling.lib.pr_workflow import reported
from vergil_tooling.lib.ref_store import transport

if TYPE_CHECKING:
    from pathlib import Path

REPO = "org/tooling"
TASK = "org/tooling#10"
BRANCH = "feature/10-thing"


@pytest.fixture
def github_answers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> stubs.GitHubAnswers:
    """A bare origin for every repo the tests name, and GitHub's answers routed."""
    make_origins(tmp_path, monkeypatch, [REPO, "org/other"])
    return stubs.install_github(monkeypatch)


def test_reported_ready_returns_the_ready_relay_naming_the_task(
    github_answers: stubs.GitHubAnswers,
) -> None:
    stubs.write_relay(REPO, stubs.relay_ref(BRANCH), stubs.relay_state([TASK]))
    state = reported.reported_ready(REPO, TASK)
    assert state is not None
    assert state.status == "ready"
    assert state.issue == TASK


def test_reported_ready_names_a_batch_member(github_answers: stubs.GitHubAnswers) -> None:
    batch = [TASK, "org/tooling#11"]
    stubs.write_relay(REPO, stubs.relay_ref(BRANCH), stubs.relay_state(batch))
    assert reported.reported_ready(REPO, "org/tooling#11") is not None


def test_reported_ready_is_none_when_not_ready_or_not_named(
    github_answers: stubs.GitHubAnswers,
) -> None:
    stubs.write_relay(
        REPO, stubs.relay_ref(BRANCH), stubs.relay_state([TASK], status="implementing")
    )
    assert reported.reported_ready(REPO, TASK) is None
    stubs.write_relay(REPO, stubs.relay_ref("feature/20-x"), stubs.relay_state(["org/tooling#20"]))
    assert reported.reported_ready(REPO, "org/tooling#99") is None


def test_reported_ready_is_none_with_no_relay_refs(github_answers: stubs.GitHubAnswers) -> None:
    assert reported.reported_ready(REPO, TASK) is None


def test_reported_ready_never_reads_the_submitted_field(
    github_answers: stubs.GitHubAnswers,
) -> None:
    # A relay that records a submit is still a report-ready hand-off: submit is
    # recorded locally, and the audit reads a submit from GitHub.
    submitted = {"pr_url": f"https://github.com/{REPO}/pull/1", "pr_number": 1}
    stubs.write_relay(REPO, stubs.relay_ref(BRANCH), stubs.relay_state([TASK], submitted=submitted))
    state = reported.reported_ready(REPO, TASK)
    assert state is not None
    assert state.submitted == submitted


def test_reported_ready_untrusted_relay_raises(github_answers: stubs.GitHubAnswers) -> None:
    stubs.write_relay(REPO, stubs.relay_ref(BRANCH), stubs.relay_state([TASK]))
    github_answers.author = stubs.OUTSIDER
    with pytest.raises(trust.UntrustedContentError):
        reported.reported_ready(REPO, TASK)


def test_reported_ready_malformed_payload_raises(github_answers: stubs.GitHubAnswers) -> None:
    stubs.write_relay(REPO, stubs.relay_ref(BRANCH), "{not json")
    with pytest.raises(reported.ReportError, match="malformed payload"):
        reported.reported_ready(REPO, TASK)


def test_reported_ready_unparsable_named_issue_raises(github_answers: stubs.GitHubAnswers) -> None:
    stubs.write_relay(REPO, stubs.relay_ref(BRANCH), stubs.relay_state([TASK, "not a ref"]))
    with pytest.raises(reported.ReportError, match="unparsable issue"):
        reported.reported_ready(REPO, TASK)


def test_reported_ready_reads_every_relay_before_it_answers(
    github_answers: stubs.GitHubAnswers,
) -> None:
    # The task's own relay is trusted; another relay, which names no task, is not:
    # the read still fails closed, since a relay payload is judged before it is parsed.
    stubs.write_relay(REPO, stubs.relay_ref(BRANCH), stubs.relay_state([TASK]))
    other = stubs.relay_ref("feature/20-other")
    stubs.write_relay(REPO, other, stubs.relay_state(["org/tooling#20"]))
    with transport.scratch(REPO, RuntimeError, origin=develop_clone.clone_url(REPO)) as where:
        other_sha = transport.remote_sha(where, other, read_error=RuntimeError)
    assert other_sha is not None
    github_answers.by_oid[other_sha] = stubs.OUTSIDER
    with pytest.raises(trust.UntrustedContentError):
        reported.reported_ready(REPO, TASK)


def test_reported_ready_skips_a_ref_that_only_its_tail_matches(
    github_answers: stubs.GitHubAnswers,
) -> None:
    # ls-remote matches a pattern by the tail of a ref: a branch named like a relay is not a relay,
    # so its (untrusted) payload is never read.
    stray = "refs/heads/refs/vergil/pr-workflow/feature/10-stray"
    stubs.write_relay(REPO, stray, stubs.relay_state([TASK]))
    github_answers.author = stubs.OUTSIDER
    assert reported.reported_ready(REPO, TASK) is None


def test_reported_ready_parses_every_issue_of_a_later_relay(
    github_answers: stubs.GitHubAnswers,
) -> None:
    # A later relay that names the task is still read whole: an unparsable issue
    # after the match is refused, not skipped.
    stubs.write_relay(REPO, stubs.relay_ref(BRANCH), stubs.relay_state([TASK]))
    stubs.write_relay(REPO, stubs.relay_ref("feature/20-x"), stubs.relay_state([TASK, "bad ref"]))
    with pytest.raises(reported.ReportError, match="unparsable issue"):
        reported.reported_ready(REPO, TASK)


def test_submitted_reads_open_pr_closing_task(github_answers: stubs.GitHubAnswers) -> None:
    github_answers.prs[REPO] = [
        [stubs.open_pr(77, repo=REPO, closes=(10,)), stubs.open_pr(78, repo=REPO, closes=(11,))]
    ]
    assert reported.submitted(REPO, TASK) == f"https://github.com/{REPO}/pull/77"
    assert reported.submitted(REPO, "org/tooling#11") == f"https://github.com/{REPO}/pull/78"
    assert reported.submitted(REPO, "org/tooling#99") is None


def test_submitted_ignores_untrusted_closing_reference(
    github_answers: stubs.GitHubAnswers, capsys: pytest.CaptureFixture[str]
) -> None:
    # An outsider's PR closes the task, but its author holds no role: it does not count.
    github_answers.prs[REPO] = [[stubs.open_pr(77, repo=REPO, closes=(10,), author=stubs.OUTSIDER)]]
    assert reported.submitted(REPO, TASK) is None
    assert "77" in capsys.readouterr().err


def test_submitted_ignores_a_fork_pr_and_a_pr_that_closes_nothing(
    github_answers: stubs.GitHubAnswers,
) -> None:
    fork = stubs.open_pr(80, repo=REPO, closes=(10,), fork=True)
    github_answers.prs[REPO] = [[fork, stubs.open_pr(81, repo=REPO)]]
    assert reported.submitted(REPO, TASK) is None


def test_submitted_reads_every_page_of_open_prs(github_answers: stubs.GitHubAnswers) -> None:
    github_answers.prs[REPO] = [
        [stubs.open_pr(81, repo=REPO)],
        [stubs.open_pr(82, repo=REPO, closes=(10,))],
    ]
    assert reported.submitted(REPO, TASK) == f"https://github.com/{REPO}/pull/82"


def test_submitted_page_without_a_cursor_raises(github_answers: stubs.GitHubAnswers) -> None:
    github_answers.prs[REPO] = [[stubs.open_pr(81, repo=REPO)], [stubs.open_pr(82, repo=REPO)]]
    github_answers.no_cursor = True
    with pytest.raises(reported.ReportError, match="cannot read its open PRs"):
        reported.submitted(REPO, TASK)


def test_submitted_malformed_page_raises(github_answers: stubs.GitHubAnswers) -> None:
    github_answers.prs[REPO] = [{"not": "a list"}]
    with pytest.raises(reported.ReportError, match="cannot read its open PRs"):
        reported.submitted(REPO, TASK)


def test_submitted_read_failure_raises(github_answers: stubs.GitHubAnswers) -> None:
    github_answers.error = github.GitHubAPIError(1, ["gh"], "", "HTTP 502: Bad Gateway")
    with pytest.raises(reported.ReportError, match="cannot read its open PRs"):
        reported.submitted(REPO, TASK)


def test_submitted_missing_token_propagates(github_answers: stubs.GitHubAnswers) -> None:
    github_answers.error = github.MissingGitHubTokenError(
        4, ["gh", "api", "graphql"], "", "To get started with GitHub CLI, please run: gh auth login"
    )
    with pytest.raises(github.MissingGitHubTokenError):
        reported.submitted(REPO, TASK)
