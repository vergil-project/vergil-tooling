"""Tests for ``lib/cutover/replay``."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.cutover_graph import FORGE_ORG, client, edge, graph, ref
from tests.vergil_tooling.forgejo_fake import ForgeFake
from vergil_tooling.lib.cutover.graph import OutsideItem
from vergil_tooling.lib.cutover.replay import (
    DecisionsError,
    MissingRefsError,
    ReplayError,
    ReplaySummary,
    RepoNotVisibleError,
    forge_ref,
    graph_name,
    read_decisions,
    replay,
)
from vergil_tooling.lib.epics import IssueRef
from vergil_tooling.lib.forgejo import issues
from vergil_tooling.lib.forgejo.client import ForgejoError

if TYPE_CHECKING:
    from pathlib import Path

NONE: frozenset[tuple[str, str]] = frozenset()


def _forge(*numbers: int) -> ForgeFake:
    fake = ForgeFake()
    for n in numbers:
        fake.add_issue(n)
    return fake


def _posts(fake: ForgeFake, tail: str) -> list[str]:
    return [r[1] for r in fake.calls("POST") if r[1].endswith(tail)]


def test_missing_issue_refuses_before_any_write() -> None:
    g = graph([edge("repo#1", "repo#2"), edge("repo#3", "repo#9"), edge("repo#3", "repo#8")])
    with _forge(1, 2, 3) as fake:
        with pytest.raises(MissingRefsError) as exc:
            replay(client(fake.origin), g, FORGE_ORG, NONE)
        assert not fake.calls("POST")
        assert not fake.calls("PATCH")
    assert exc.value.refs == ("repo#8", "repo#9")
    assert "repo#8" in str(exc.value)
    assert "repo#9" in str(exc.value)


def test_a_missing_continuation_or_head_refuses() -> None:
    g = graph(continuations={"repo#2": "repo#1"})
    with _forge(1) as fake, pytest.raises(MissingRefsError) as exc:
        replay(client(fake.origin), g, FORGE_ORG, NONE)
    assert exc.value.refs == ("repo#2",)


def test_a_non_replay_edge_is_neither_checked_nor_written() -> None:
    g = graph([edge("repo#1", "other/repo#7", replay=False), edge("repo#1", "repo#2")])
    with _forge(1, 2) as fake:
        summary = replay(client(fake.origin), g, FORGE_ORG, NONE)
        assert fake.deps == {1: [2]}
    assert summary == ReplaySummary(written=1, present=0, skipped_outside=0, closed_continuations=0)


REPO_PATH = "/api/v1/repos/org/repo"


def test_a_missing_ref_in_a_repo_the_token_cannot_see_is_not_visible() -> None:
    g = graph([edge("repo#1", "repo#2"), edge("repo#3", "repo#9")])
    with _forge(1, 2, 3) as fake:
        fake.force("GET", REPO_PATH, 404, {"message": "not found"})
        with pytest.raises(RepoNotVisibleError, match="org/repo") as exc:
            replay(client(fake.origin), g, FORGE_ORG, NONE)
        assert not fake.calls("POST")
    assert exc.value.repo == "org/repo"
    assert "nothing was written" in str(exc.value)


def test_a_repo_read_failure_other_than_not_found_is_raised() -> None:
    g = graph([edge("repo#1", "repo#9")])
    with _forge(1) as fake:
        fake.force("GET", REPO_PATH, 500, {"message": "down"})
        with pytest.raises(ForgejoError) as exc:
            replay(client(fake.origin), g, FORGE_ORG, NONE)
    assert exc.value.status == 500


def test_a_visible_repo_is_read_once_per_run_for_all_its_missing_refs() -> None:
    g = graph([edge("repo#1", "repo#8"), edge("repo#3", "repo#9")])
    with _forge(1, 3) as fake:
        with pytest.raises(MissingRefsError):
            replay(client(fake.origin), g, FORGE_ORG, NONE)
        repo_reads = [r for r in fake.calls("GET") if r[1] == REPO_PATH]
    assert len(repo_reads) == 1


def test_a_server_error_reading_a_ref_is_not_a_missing_ref() -> None:
    g = graph([edge("repo#1", "repo#2")])
    with _forge(1, 2) as fake:
        fake.force("GET", "/api/v1/repos/org/repo/issues/2", 500, {"message": "down"})
        with pytest.raises(ForgejoError):
            replay(client(fake.origin), g, FORGE_ORG, NONE)


def test_replay_twice_writes_nothing_second_time() -> None:
    g = graph([edge("repo#1", "repo#2"), edge("repo#3", "repo#2", kind="membership")])
    with _forge(1, 2, 3) as fake:
        first = replay(client(fake.origin), g, FORGE_ORG, NONE)
        writes = len(fake.calls("POST"))
        second = replay(client(fake.origin), g, FORGE_ORG, NONE)
        assert len(fake.calls("POST")) == writes
        assert not fake.calls("DELETE")
    assert first == ReplaySummary(written=2, present=0, skipped_outside=0, closed_continuations=0)
    assert second == ReplaySummary(written=0, present=2, skipped_outside=0, closed_continuations=0)


def test_a_pair_named_by_two_edges_is_written_once() -> None:
    g = graph([edge("repo#1", "repo#2"), edge("repo#1", "repo#2", kind="membership")])
    with _forge(1, 2) as fake:
        summary = replay(client(fake.origin), g, FORGE_ORG, NONE)
        assert fake.deps == {1: [2]}
    assert summary.written == 1
    assert summary.present == 0


def test_replay_resumes_after_partial_failure() -> None:
    g = graph([edge("repo#1", "repo#2"), edge("repo#3", "repo#4")])
    with _forge(1, 2, 3, 4) as fake:
        fake.force("POST", "/api/v1/repos/org/repo/issues/3/dependencies", 500, {"message": "x"})
        with pytest.raises(ForgejoError):
            replay(client(fake.origin), g, FORGE_ORG, NONE)
        assert fake.deps == {1: [2]}
        fake.forced.clear()
        summary = replay(client(fake.origin), g, FORGE_ORG, NONE)
        assert fake.deps == {1: [2], 3: [4]}
    assert summary == ReplaySummary(written=1, present=1, skipped_outside=0, closed_continuations=0)


def test_outside_edge_skipped_unless_decided() -> None:
    g = graph(
        [edge("repo#1", "repo#2", outside=True)],
        outside=[OutsideItem("issue-body", "repo#1", 10, "mallory")],
    )
    with _forge(1, 2) as fake:
        skipped = replay(client(fake.origin), g, FORGE_ORG, NONE)
        assert fake.deps == {}
        wrong_author = replay(client(fake.origin), g, FORGE_ORG, frozenset({("repo#1", "bob")}))
        assert fake.deps == {}
        wrong_ref = replay(client(fake.origin), g, FORGE_ORG, frozenset({("repo#2", "mallory")}))
        assert fake.deps == {}
        kept = replay(client(fake.origin), g, FORGE_ORG, frozenset({("repo#1", "mallory")}))
        assert fake.deps == {1: [2]}
    for summary in (skipped, wrong_author, wrong_ref):
        assert summary == ReplaySummary(0, 0, 1, 0)
    assert kept == ReplaySummary(written=1, present=0, skipped_outside=0, closed_continuations=0)


@pytest.mark.parametrize("kept_ref", ["repo#1", "Repo#1"])
def test_outside_edge_is_decided_by_a_kept_pair_whose_ref_differs_in_case(kept_ref: str) -> None:
    g = graph(
        [edge("repo#1", "repo#2", outside=True)],
        outside=[OutsideItem("issue-body", "Repo#1", 10, "mallory")],
    )
    with _forge(1, 2) as fake:
        kept = replay(client(fake.origin), g, FORGE_ORG, frozenset({(kept_ref, "mallory")}))
        assert fake.deps == {1: [2]}
    assert kept == ReplaySummary(written=1, present=0, skipped_outside=0, closed_continuations=0)


def test_outside_edge_with_no_outside_item_in_the_graph_is_skipped() -> None:
    g = graph([edge("repo#1", "repo#2", outside=True)])
    with _forge(1, 2) as fake:
        summary = replay(client(fake.origin), g, FORGE_ORG, frozenset({("repo#1", "mallory")}))
        assert fake.deps == {}
    assert summary.skipped_outside == 1


def test_continuation_closed_with_pointer() -> None:
    g = graph(continuations={"repo#2": "repo#1", "repo#3": "repo#1"})
    with _forge(1, 2, 3) as fake:
        fake.add_issue(4, state="closed")
        first = replay(client(fake.origin), g, FORGE_ORG, NONE)
        assert fake.issues[2]["state"] == "closed"
        assert fake.issues[3]["state"] == "closed"
        assert fake.issues[1]["state"] == "open"
        pointer = "Continuation of repo#1; its tasks are on repo#1."
        for number in (2, 3):
            assert [c["body"] for c in fake.comments[number]] == [pointer]
        calls = len(fake.requests)
        second = replay(client(fake.origin), g, FORGE_ORG, NONE)
        assert [c["body"] for c in fake.comments[2]] == [pointer]
        assert not [r for r in fake.requests[calls:] if r[0] in ("POST", "PATCH")]
    assert first.closed_continuations == 2
    assert second.closed_continuations == 0


def test_a_continuation_commented_but_not_closed_is_closed_without_a_second_comment() -> None:
    g = graph(continuations={"repo#2": "repo#1"})
    with _forge(1, 2) as fake:
        fake.add_comment(2, "Continuation of repo#1; its tasks are on repo#1.", author="agent")
        summary = replay(client(fake.origin), g, FORGE_ORG, NONE)
        assert len(fake.comments[2]) == 1
        assert fake.issues[2]["state"] == "closed"
    assert summary.closed_continuations == 1


def test_forge_org_remaps_refs() -> None:
    g = graph(
        [edge("repo#1", "repo#2"), edge("repo#1", "elsewhere/lib#5")],
        continuations={"repo#3": "repo#1"},
        org="github-org",
    )
    with _forge(1, 2, 3) as fake:
        # a cross-org ref keeps its own owner, which this fake does not serve
        with pytest.raises(MissingRefsError) as exc:
            replay(client(fake.origin), g, FORGE_ORG, NONE)
        assert exc.value.refs == ("elsewhere/lib#5",)
        paths = {r[1] for r in fake.requests}
        assert "/api/v1/repos/org/repo/issues/1" in paths
        assert not any("github-org" in p for p in paths)


def test_forge_org_names_the_org_every_request_goes_to() -> None:
    g = graph([edge("repo#1", "repo#2")], org="github-org")
    with _forge(1, 2) as fake:
        replay(client(fake.origin), g, FORGE_ORG, NONE)
        assert all(r[1].startswith("/api/v1/repos/org/repo/") for r in fake.requests)
        assert issues.dependencies(client(fake.origin), ref(1)) == [ref(2)]


def test_a_dependency_in_another_case_than_the_forge_org_is_present() -> None:
    g = graph([edge("repo#1", "repo#2")])
    with _forge(1, 2) as fake:
        fake.deps = {1: [2]}
        summary = replay(client(fake.origin), g, "ORG", NONE)
        assert not fake.calls("POST")
    assert summary == ReplaySummary(written=0, present=1, skipped_outside=0, closed_continuations=0)


def test_a_missing_dependency_in_another_case_is_still_written() -> None:
    g = graph([edge("repo#1", "repo#2")])
    with _forge(1, 2) as fake:
        summary = replay(client(fake.origin), g, "ORG", NONE)
        assert fake.deps == {1: [2]}
    assert summary == ReplaySummary(written=1, present=0, skipped_outside=0, closed_continuations=0)


def test_read_decisions_absent_means_none() -> None:
    assert read_decisions(None) == NONE


def test_read_decisions_reads_kept_pairs_lower_cased(tmp_path: Path) -> None:
    path = tmp_path / "decisions.toml"
    path.write_text(
        'keep = [{ ref = "repo#4", author = "Mallory" }, { ref = "lib#9", author = "app/Bot" }]\n'
    )
    assert read_decisions(path) == frozenset({("repo#4", "mallory"), ("lib#9", "bot")})


def test_read_decisions_with_no_keep_is_empty(tmp_path: Path) -> None:
    path = tmp_path / "decisions.toml"
    path.write_text("# nothing kept\n")
    assert read_decisions(path) == NONE


@pytest.mark.parametrize(
    "text",
    [
        "keep = [",
        'keep = "repo#1"',
        "keep = [1]",
        'keep = [{ ref = "repo#1" }]',
        'keep = [{ author = "x" }]',
        'keep = [{ ref = "repo#1", author = "" }]',
        'keep = [{ ref = "", author = "x" }]',
        'keep = [{ ref = 1, author = "x" }]',
    ],
)
def test_read_decisions_refuses_a_malformed_file(tmp_path: Path, text: str) -> None:
    path = tmp_path / "decisions.toml"
    path.write_text(text)
    with pytest.raises(DecisionsError):
        read_decisions(path)


def test_forge_ref_and_graph_name_round_trip() -> None:
    assert forge_ref("repo#4", FORGE_ORG) == ref(4)
    assert forge_ref("elsewhere/lib#5", FORGE_ORG) == IssueRef("elsewhere", "lib", 5)
    assert graph_name(ref(4), FORGE_ORG) == "repo#4"
    assert graph_name(IssueRef("elsewhere", "lib", 5), FORGE_ORG) == "elsewhere/lib#5"
    assert graph_name(IssueRef("ORG", "repo", 4), FORGE_ORG) == "repo#4"


@pytest.mark.parametrize("name", ["repo", "repo#", "repo#x", "#4x"])
def test_a_malformed_graph_ref_is_refused(name: str) -> None:
    with pytest.raises(ReplayError, match="not a <repo>#<N>"):
        forge_ref(name, FORGE_ORG)


def test_read_decisions_refuses_an_unreadable_file(tmp_path: Path) -> None:
    with pytest.raises(DecisionsError, match="nope.toml"):
        read_decisions(tmp_path / "nope.toml")
