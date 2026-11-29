"""Tests for the shared gate evaluator (``lib.agent_gates``, epic .github#1384 Task 8)."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from tests.vergil_tooling import trust_stubs
from tests.vergil_tooling.review_thread import AGENT, AUTHORS, HUMAN, Thread
from vergil_tooling.lib import agent_gates, github, trust
from vergil_tooling.lib.agent_gates import GateError, agent_involved, evaluate
from vergil_tooling.lib.change_fingerprint import change_fingerprint, commit_fingerprint
from vergil_tooling.lib.identity_mode import IdentityMode
from vergil_tooling.lib.merge_review.record import render_record
from vergil_tooling.lib.rulings.approvals import render_exemption_request

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

IMPOSTOR: dict[str, str] = {"__typename": "User", "login": "human-vergil-user"}
REFUSE = "Decision: refuse"
REF = "o/r#7"
WORKFLOW = ".github/workflows/ci.yml"


# --- a repository -----------------------------------------------------------------


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _commit(repo: Path, files: Mapping[str, str | None], message: str) -> str:
    for name, text in files.items():
        path = repo / name
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repo on ``feature``, forked from ``develop`` with a workflow and two files."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{var}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{var}_EMAIL", "test@example.com")
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "develop")
    _commit(
        path,
        {
            "a.txt": "one\ntwo\nthree\n",
            "b.txt": "uno\ndos\n",
            WORKFLOW: "on: push\n",
            "vergil.toml": "[project]\n",
        },
        "base",
    )
    _git(path, "checkout", "-q", "-b", "feature")
    return path


# --- the comment stream -------------------------------------------------------------


@pytest.fixture
def items(monkeypatch: pytest.MonkeyPatch) -> trust_stubs.FakeItems:
    fake = trust_stubs.FakeItems(strict=True)
    monkeypatch.setattr(github, "graphql", fake)
    return fake


@pytest.fixture
def thread(items: trust_stubs.FakeItems) -> Thread:
    return Thread(items)


def _evaluate(repo: Path, refs: list[str] | None = None) -> agent_gates.GateResult:
    return evaluate(repo, base="develop", head="HEAD", issue_refs=refs or [REF], authors=AUTHORS)


def _fp(repo: Path) -> str:
    return change_fingerprint(repo, "develop", "HEAD")


# --- the merge-review rule ------------------------------------------------------------


@pytest.mark.parametrize("outcome", ["eligible", "not-eligible (human-ruling)"])
def test_not_eligible_record_passes(repo: Path, thread: Thread, outcome: str) -> None:
    head = _commit(repo, {"a.txt": "one\nTWO\nthree\n"}, "change")
    thread.record(REF, head, _fp(repo), outcome)
    assert _evaluate(repo) == agent_gates.GateResult(ok=True, reasons=())


def test_missing_or_stale_record_fails(repo: Path, thread: Thread) -> None:
    head = _commit(repo, {"a.txt": "one\nTWO\nthree\n"}, "change")
    thread.empty(REF)
    result = _evaluate(repo)
    assert not result.ok
    assert len(result.reasons) == 1
    assert "no merge-review record" in result.reasons[0]
    assert not result.read_failure
    thread.record(REF, head, _fp(repo))
    _commit(repo, {"b.txt": "uno\nDOS\n"}, "a later push")
    result = _evaluate(repo)
    assert not result.ok
    assert _fp(repo) in result.reasons[0]


def test_record_survives_a_clean_rebase(repo: Path, thread: Thread) -> None:
    head = _commit(repo, {"a.txt": "one\nTWO\nthree\n"}, "change")
    thread.record(REF, head, _fp(repo))
    _git(repo, "checkout", "-q", "develop")
    _commit(repo, {"b.txt": "uno\ndos\ntres\n"}, "develop moves on")
    _git(repo, "checkout", "-q", "feature")
    _git(repo, "rebase", "-q", "develop")
    assert _git(repo, "rev-parse", "HEAD") != head
    assert _evaluate(repo).ok


def test_records_by_others_do_not_cover(repo: Path, thread: Thread) -> None:
    head = _commit(repo, {"a.txt": "one\nTWO\nthree\n"}, "change")
    body = (
        "Merge review: done: eligible; accepted-risk 0\n"
        f"{render_record(head, _fp(repo), 'eligible')}\n"
    )
    thread.add(REF, body, HUMAN)
    thread.add(REF, body, IMPOSTOR)
    thread.add(REF, body, AGENT, editor=AGENT)
    assert not _evaluate(repo).ok


def test_exemption_stands_in_for_record(repo: Path, thread: Thread) -> None:
    _commit(repo, {"a.txt": "one\nTWO\nthree\n"}, "change")
    thread.exempt(REF, _fp(repo))
    assert _evaluate(repo).ok

    # An exemption covers its fingerprint only: a later push is uncovered.
    _commit(repo, {"b.txt": "uno\nDOS\n"}, "a later push")
    result = _evaluate(repo)
    assert not result.ok
    assert result.reasons == (
        f"merge review: no merge-review record or approved exemption on {REF} covers the"
        f" change (fingerprint {_fp(repo)}); run merge review",
    )


def test_workflow_change_needs_only_merge_review(repo: Path, thread: Thread) -> None:
    head = _commit(repo, {WORKFLOW: "on: pull_request\n"}, "edit the workflow")
    thread.empty(REF)
    result = _evaluate(repo)
    assert not result.ok
    assert len(result.reasons) == 1
    assert result.reasons[0].startswith("merge review:")
    thread.record(REF, head, _fp(repo))
    assert _evaluate(repo) == agent_gates.GateResult(ok=True, reasons=())


def test_refused_exemption_does_not_cover(repo: Path, thread: Thread) -> None:
    _commit(repo, {"a.txt": "one\nTWO\nthree\n"}, "change")
    thread.add(REF, render_exemption_request("a typo fix", _fp(repo)), AGENT)
    thread.add(REF, REFUSE, HUMAN)
    assert not _evaluate(repo).ok


def test_human_comment_in_the_old_override_form_does_not_cover(repo: Path, thread: Thread) -> None:
    _commit(repo, {"a.txt": "one\nTWO\nthree\n"}, "change")
    thread.add(
        REF, f"Merge review override: fingerprint={_fp(repo)} reason=no agent session", HUMAN
    )
    result = _evaluate(repo)
    assert not result.ok
    assert "no merge-review record or approved exemption" in result.reasons[0]


def test_lookup_failure_fails_closed(
    repo: Path, items: trust_stubs.FakeItems, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit(repo, {"a.txt": "one\nTWO\nthree\n"}, "change")

    def boom(_query: str, **_variables: Any) -> Any:
        raise github.GitHubAPIError(1, ("gh", "api"), None, "HTTP 502")

    monkeypatch.setattr(github, "graphql", boom)
    result = _evaluate(repo)
    assert not result.ok
    assert "merge review: lookup failed" in result.reasons[0]
    assert "HTTP 502" in result.reasons[0]
    assert result.read_failure


def test_unreadable_ref_fails_closed(repo: Path, thread: Thread) -> None:
    _commit(repo, {"a.txt": "one\nTWO\nthree\n"}, "change")
    result = evaluate(repo, base="no-such-ref", head="HEAD", issue_refs=[REF], authors=AUTHORS)
    assert not result.ok
    assert len(result.reasons) == 1
    assert result.reasons[0].startswith("merge review: lookup failed for no-such-ref...HEAD")
    assert result.read_failure


@pytest.mark.parametrize("refs", [[], ["not-a-ref"], ["o/r#7", "o/other#8"]])
def test_unresolvable_task_issue_refuses(
    repo: Path, items: trust_stubs.FakeItems, refs: list[str]
) -> None:
    _commit(repo, {"a.txt": "one\nTWO\nthree\n"}, "change")
    result = evaluate(repo, base="develop", head="HEAD", issue_refs=refs, authors=AUTHORS)
    assert not result.ok
    assert result.reasons[0].startswith("task issue:")
    assert not result.read_failure
    assert items.reads == []


def test_a_repeated_task_issue_is_read_once(repo: Path, thread: Thread) -> None:
    head = _commit(repo, {"a.txt": "one\nTWO\nthree\n"}, "change")
    thread.record(REF, head, _fp(repo))
    assert _evaluate(repo, [REF, REF]).ok
    assert thread.items.reads == [("o/r", 7)]


# --- batches ------------------------------------------------------------------------

ONE = "o/r#7"
TWO = "o/r#8"


def _batch(repo: Path) -> tuple[str, str]:
    first = _commit(repo, {"a.txt": "one\nTWO\nthree\n"}, "first change (#7)")
    second = _commit(repo, {"b.txt": "uno\nDOS\n"}, "second change (#8)")
    return first, second


def test_batch_needs_each_issues_own_commit_record(repo: Path, thread: Thread) -> None:
    first, second = _batch(repo)
    thread.record(ONE, first, commit_fingerprint(repo, first))
    thread.empty(TWO)
    result = _evaluate(repo, [ONE, TWO])
    assert not result.ok
    assert len(result.reasons) == 1
    assert f"on {TWO} covers its commit {second[:12]}" in result.reasons[0]

    # A record of the second commit posted on the wrong issue covers nothing.
    thread.record(ONE, second, commit_fingerprint(repo, second))
    assert not _evaluate(repo, [ONE, TWO]).ok

    thread.record(TWO, second, commit_fingerprint(repo, second))
    assert _evaluate(repo, [ONE, TWO]).ok


def test_whole_change_record_covers_a_fix_to_an_open_batch(repo: Path, thread: Thread) -> None:
    first, second = _batch(repo)
    thread.record(ONE, first, commit_fingerprint(repo, first))
    thread.record(TWO, second, commit_fingerprint(repo, second))
    head = _commit(repo, {"a.txt": "one\nTWO\nTHREE\n"}, "fix: CI")
    result = _evaluate(repo, [ONE, TWO])
    assert not result.ok
    assert result.reasons == (
        f"merge review: commit {head[:12]} (fix: CI) is no issue's own commit, so only a"
        f" record or exemption covering the whole change ({_fp(repo)}) covers it",
    )
    thread.record(TWO, head, _fp(repo))
    assert _evaluate(repo, [ONE, TWO]).ok


def test_batch_commit_must_be_unique(repo: Path, thread: Thread) -> None:
    first, _second = _batch(repo)
    _commit(repo, {"a.txt": "one\nTWO\nthree\nfour\n"}, "more for the first (#7)")
    thread.record(ONE, first, commit_fingerprint(repo, first))
    thread.empty(TWO)
    result = _evaluate(repo, [ONE, TWO])
    assert not result.ok
    assert "holds 2 commits for o/r#7" in result.reasons[0]


def test_unfolded_fixup_is_not_covered_by_the_first_commit(repo: Path, thread: Thread) -> None:
    first, second = _batch(repo)
    fixup = _commit(repo, {"a.txt": "one\nTWO\nthree\nfour\n"}, "fixup! first change (#7)")
    thread.record(ONE, first, commit_fingerprint(repo, first))
    thread.record(TWO, second, commit_fingerprint(repo, second))
    result = _evaluate(repo, [ONE, TWO])
    assert not result.ok
    assert f"commit {fixup[:12]}" in result.reasons[0]


def test_batch_exemption_of_the_whole_change_on_any_issue_covers(
    repo: Path, thread: Thread
) -> None:
    _batch(repo)
    thread.empty(ONE)
    thread.exempt(TWO, _fp(repo))
    assert _evaluate(repo, [ONE, TWO]).ok


def test_batch_exemption_of_an_issues_own_commit_covers_it(repo: Path, thread: Thread) -> None:
    first, second = _batch(repo)
    thread.record(ONE, first, commit_fingerprint(repo, first))
    thread.exempt(TWO, commit_fingerprint(repo, second))
    assert _evaluate(repo, [ONE, TWO]).ok


# --- the chain of a batch ---------------------------------------------------------

THREE = "o/r#9"
REFS3 = [ONE, TWO, THREE]
FIRST_FILES: dict[str, str | None] = {"a.txt": "one\nTWO\nthree\n"}
SECOND_FILES: dict[str, str | None] = {"b.txt": "uno\nDOS\n"}
SECOND_FOLDED: dict[str, str | None] = {"b.txt": "uno\nDOS\nfolded\n"}
THIRD_FILES: dict[str, str | None] = {"c.txt": "tres\n"}
THIRD_FIXED: dict[str, str | None] = {"c.txt": "tres\nfixed\n"}


def _batch3(repo: Path) -> tuple[str, str, str]:
    first = _commit(repo, FIRST_FILES, "first change (#7)")
    second = _commit(repo, SECOND_FILES, "second change (#8)")
    third = _commit(repo, THIRD_FILES, "third change (#9)")
    return first, second, third


def _rebuild(repo: Path, steps: list[tuple[Mapping[str, str | None], str]]) -> tuple[str, str, str]:
    """Replace the feature branch with three commits built afresh on develop."""
    _git(repo, "reset", "-q", "--hard", "develop")
    first, second, third = (_commit(repo, files, message) for files, message in steps)
    return first, second, third


def _fold_into_second(repo: Path) -> tuple[str, str, str]:
    """The batch as a fold into commit 2 leaves it: commit 2 changes, commits 1 and 3 do not."""
    return _rebuild(
        repo,
        [
            (FIRST_FILES, "first change (#7)"),
            (SECOND_FOLDED, "second change (#8)"),
            (THIRD_FILES, "third change (#9)"),
        ],
    )


def _records_in_order(repo: Path, thread: Thread) -> tuple[str, str, str]:
    first, second, third = _batch3(repo)
    thread.record(ONE, first, commit_fingerprint(repo, first))
    thread.record(TWO, second, commit_fingerprint(repo, second))
    thread.record(THREE, third, commit_fingerprint(repo, third))
    return first, second, third


def test_chain_fold_into_middle_voids_later_records(repo: Path, thread: Thread) -> None:
    _records_in_order(repo, thread)
    assert _evaluate(repo, REFS3).ok

    _first, second, third = _fold_into_second(repo)
    thread.record(TWO, second, commit_fingerprint(repo, second))
    result = _evaluate(repo, REFS3)
    assert not result.ok
    assert len(result.reasons) == 1
    reason = result.reasons[0]
    assert f"commit {third[:12]} (third change (#9))" in reason
    assert f"its record on {THREE}" in reason
    assert (
        f"the review chain is broken after commit {second[:12]}, the last reviewed commit" in reason
    )


def test_chain_rereview_of_later_commits_restores(repo: Path, thread: Thread) -> None:
    _records_in_order(repo, thread)
    _first, second, third = _fold_into_second(repo)
    thread.record(TWO, second, commit_fingerprint(repo, second))
    assert not _evaluate(repo, REFS3).ok

    thread.record(THREE, third, commit_fingerprint(repo, third))
    assert _evaluate(repo, REFS3).ok


def test_chain_clean_rebase_voids_nothing(repo: Path, thread: Thread) -> None:
    _, _, third = _records_in_order(repo, thread)
    _git(repo, "checkout", "-q", "develop")
    _commit(repo, {"d.txt": "moved\n"}, "develop moves on")
    _git(repo, "checkout", "-q", "feature")
    _git(repo, "rebase", "-q", "develop")
    assert _git(repo, "rev-parse", "HEAD") != third
    assert _evaluate(repo, REFS3).ok


def test_chain_fix_to_last_commit_needs_only_last(repo: Path, thread: Thread) -> None:
    _records_in_order(repo, thread)
    _first, _second, third = _rebuild(
        repo,
        [
            (FIRST_FILES, "first change (#7)"),
            (SECOND_FILES, "second change (#8)"),
            (THIRD_FIXED, "third change (#9)"),
        ],
    )
    result = _evaluate(repo, REFS3)
    assert not result.ok
    assert len(result.reasons) == 1
    assert f"commit {third[:12]}" in result.reasons[0]

    thread.record(THREE, third, commit_fingerprint(repo, third))
    assert _evaluate(repo, REFS3).ok


@pytest.mark.parametrize("posted", ["not a time", "2026-11-03T08:00:00"])
def test_chain_fails_closed_on_a_time_it_cannot_read(
    repo: Path, thread: Thread, posted: str
) -> None:
    first, second, _third = _batch3(repo)
    thread.record(ONE, first, commit_fingerprint(repo, first))
    thread.record(TWO, second, commit_fingerprint(repo, second), created=posted)
    thread.empty(THREE)
    result = _evaluate(repo, REFS3)
    assert not result.ok
    assert result.read_failure
    assert result.reasons[0].startswith("merge review: lookup failed for")
    assert posted in result.reasons[0]


def test_chain_records_in_build_order_pass(repo: Path, thread: Thread) -> None:
    _records_in_order(repo, thread)
    assert _evaluate(repo, REFS3) == agent_gates.GateResult(ok=True, reasons=())


def test_chain_exemption_counts_at_its_approval_time(repo: Path, thread: Thread) -> None:
    first, second, third = _batch3(repo)
    thread.record(ONE, first, commit_fingerprint(repo, first))
    thread.record(TWO, second, commit_fingerprint(repo, second))
    third_fingerprint = commit_fingerprint(repo, third)
    thread.request(THREE, third_fingerprint)

    _first, second2, third2 = _fold_into_second(repo)
    assert commit_fingerprint(repo, third2) == third_fingerprint
    thread.record(TWO, second2, commit_fingerprint(repo, second2))
    thread.approve(THREE)
    assert _evaluate(repo, REFS3).ok


def test_chain_exemption_approved_before_the_rereview_does_not_count(
    repo: Path, thread: Thread
) -> None:
    first, second, third = _batch3(repo)
    thread.record(ONE, first, commit_fingerprint(repo, first))
    thread.record(TWO, second, commit_fingerprint(repo, second))
    third_fingerprint = commit_fingerprint(repo, third)
    thread.request(THREE, third_fingerprint)
    thread.approve(THREE)

    _first, second2, third2 = _fold_into_second(repo)
    thread.record(TWO, second2, commit_fingerprint(repo, second2))
    result = _evaluate(repo, REFS3)
    assert not result.ok
    assert len(result.reasons) == 1
    assert f"commit {third2[:12]}" in result.reasons[0]
    assert (
        f"the review chain is broken after commit {second2[:12]}, the last reviewed commit"
        in result.reasons[0]
    )


def test_chain_rewritten_break_with_later_record_names_the_break(
    repo: Path, thread: Thread
) -> None:
    _records_in_order(repo, thread)
    _first, second, third = _fold_into_second(repo)
    thread.record(TWO, second, commit_fingerprint(repo, second))
    result = _evaluate(repo, REFS3)
    assert not result.ok
    assert len(result.reasons) == 1
    reason = result.reasons[0]
    assert f"commit {third[:12]} (third change (#9))" in reason
    assert f"its record on {THREE}" in reason
    assert (
        f"no longer counts, as the review chain is broken after commit {second[:12]},"
        " the last reviewed commit; it must be reviewed again" in reason
    )


def test_chain_rewritten_break_without_later_record_names_the_break(
    repo: Path, thread: Thread
) -> None:
    first, second, _third = _batch3(repo)
    thread.record(ONE, first, commit_fingerprint(repo, first))
    thread.record(TWO, second, commit_fingerprint(repo, second))
    _first, second2, third2 = _fold_into_second(repo)
    thread.record(TWO, second2, commit_fingerprint(repo, second2))
    thread.empty(THREE)
    result = _evaluate(repo, REFS3)
    assert not result.ok
    assert len(result.reasons) == 1
    reason = result.reasons[0]
    assert f"covers its commit {third2[:12]}" in reason
    assert f"covers its commit {third2[:12]}" in reason
    assert (
        f"as the review chain is broken after commit {second2[:12]}, the last reviewed commit"
        in reason
    )


def test_chain_unreviewed_break_with_later_record_names_the_break(
    repo: Path, thread: Thread
) -> None:
    first, second, third = _batch3(repo)
    thread.record(ONE, first, commit_fingerprint(repo, first))
    thread.empty(TWO)
    thread.record(THREE, third, commit_fingerprint(repo, third))
    result = _evaluate(repo, REFS3)
    assert not result.ok
    assert len(result.reasons) == 2
    assert f"covers its commit {second[:12]}" in result.reasons[0]
    assert "no merge-review record" in result.reasons[0]
    assert (
        f"as the review chain is broken after commit {first[:12]}, the last reviewed commit"
        in result.reasons[0]
    )
    assert f"commit {third[:12]} (third change (#9))" in result.reasons[1]
    assert f"its record on {THREE}" in result.reasons[1]
    assert (
        f"as the review chain is broken after commit {first[:12]}, the last reviewed commit"
        in result.reasons[1]
    )
    assert "no longer counts" in result.reasons[1]


def test_chain_unreviewed_break_without_later_record_names_the_break(
    repo: Path, thread: Thread
) -> None:
    first, second, third = _batch3(repo)
    thread.record(ONE, first, commit_fingerprint(repo, first))
    thread.empty(TWO)
    thread.empty(THREE)
    result = _evaluate(repo, REFS3)
    assert not result.ok
    assert len(result.reasons) == 2
    assert f"covers its commit {second[:12]}" in result.reasons[0]
    assert f"covers its commit {third[:12]}" in result.reasons[1]
    assert f"covers its commit {third[:12]}" in result.reasons[1]
    assert (
        f"as the review chain is broken after commit {first[:12]}, the last reviewed commit"
        in result.reasons[1]
    )
    assert f"commit {third[:12]}" not in result.reasons[0]


def test_chain_unreviewed_break_at_first_commit_names_no_break(repo: Path, thread: Thread) -> None:
    first, second, third = _batch3(repo)
    thread.empty(ONE)
    thread.empty(TWO)
    thread.record(THREE, third, commit_fingerprint(repo, third))
    result = _evaluate(repo, REFS3)
    assert not result.ok
    assert len(result.reasons) == 3
    no_record = "merge review: no merge-review record or approved exemption on"
    assert result.reasons[0].startswith(f"{no_record} {ONE} covers its commit {first[:12]}")
    assert result.reasons[1].startswith(f"{no_record} {TWO} covers its commit {second[:12]}")
    assert result.reasons[2].startswith(f"{no_record} {THREE} covers its commit {third[:12]}")
    assert "and none on the batch covers the whole change" in result.reasons[2]
    for reason in result.reasons:
        assert "review chain is broken" not in reason


def test_whole_change_record_still_covers_every_commit(repo: Path, thread: Thread) -> None:
    _records_in_order(repo, thread)
    _first, _second, third = _fold_into_second(repo)
    assert not _evaluate(repo, REFS3).ok

    thread.record(THREE, third, _fp(repo))
    assert _evaluate(repo, REFS3).ok


# --- agent involvement ------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (IdentityMode.USER, True),
        (IdentityMode.AUDIT, True),
        (IdentityMode.HUMAN, False),
        (IdentityMode.AUTOMATION, False),
    ],
)
def test_agent_involved_at_submit_reads_the_recording_identity(
    mode: IdentityMode, *, expected: bool
) -> None:
    assert agent_involved(authors=AUTHORS, recorded_by=mode) is expected


@pytest.mark.parametrize(
    ("actors", "expected"),
    [
        ([trust.Identity("human", "User")], False),
        ([trust.Identity("human", "User"), trust.Identity("o-automation[bot]", "Bot")], False),
        ([trust.Identity("human", "User"), trust.Identity("human-vergil-user[bot]", "Bot")], True),
        ([trust.Identity("app/human-vergil-user", "Bot")], True),
        ([trust.Identity("human-vergil-user", "User")], True),
        ([trust.Identity(None, None)], True),
        ([trust.Identity("ghost", "User")], True),
        ([], False),
    ],
)
def test_agent_involved_for_a_pr_reads_every_actor(
    actors: list[trust.Identity], *, expected: bool
) -> None:
    assert agent_involved(authors=AUTHORS, actors=actors) is expected


def test_agent_involved_takes_exactly_one_kind_of_evidence() -> None:
    with pytest.raises(GateError):
        agent_involved(authors=AUTHORS)
    with pytest.raises(GateError):
        agent_involved(authors=AUTHORS, recorded_by=IdentityMode.HUMAN, actors=[])
