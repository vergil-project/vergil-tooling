"""Tests for ``lib/cutover/verify``."""

from __future__ import annotations

from dataclasses import replace

import pytest

from tests.vergil_tooling.cutover_graph import (
    ACCOUNTS,
    FORGE_ORG,
    MAPPED_ACCOUNTS,
    client,
    edge,
    graph,
)
from tests.vergil_tooling.forgejo_fake import ForgeFake
from vergil_tooling.lib.cutover.accounts import Accounts
from vergil_tooling.lib.cutover.graph import FleetItem, LinkGraph, OutsideItem
from vergil_tooling.lib.cutover.verify import Difference, VerifyReport, verify
from vergil_tooling.lib.forgejo.client import ForgejoError

NONE: frozenset[tuple[str, str]] = frozenset()
LATER = "2026-12-10T08:00:00Z"
EARLIER = "2026-11-20T08:00:00Z"
WPM, WPM_ID = "wphillipmoore", 3788880
BOT, BOT_ID = "wphillipmoore-vergil-user", 290013077
GHOST = "Ghost"


def _run(
    fake: ForgeFake,
    g: LinkGraph,
    kept: frozenset[tuple[str, str]] = NONE,
    *,
    after_capture: bool = False,
    repos: tuple[str, ...] = ("repo",),
    accounts: Accounts = ACCOUNTS,
) -> VerifyReport:
    return verify(
        client(fake.origin), g, FORGE_ORG, kept, accounts, repos=repos, after_capture=after_capture
    )


def _kinds(report: VerifyReport) -> list[tuple[str, str]]:
    return sorted((d.kind, d.ref) for d in report.differences)


def _forge(*numbers: int) -> ForgeFake:
    fake = ForgeFake()
    for n in numbers:
        fake.add_issue(n)
    return fake


def test_a_matching_forge_has_no_difference() -> None:
    g = graph(
        [edge("repo#1", "repo#2"), edge("repo#3", "repo#2", kind="membership")],
        continuations={"repo#4": "repo#3"},
    )
    with _forge(1, 2) as fake:
        fake.add_issue(3, labels=("epic",))
        fake.add_issue(4, state="closed")
        fake.deps = {1: [2], 3: [2]}
        report = _run(fake, g)
    assert report == VerifyReport(differences=[], listed_apart=[])


def test_verify_reports_missing_and_extra() -> None:
    g = graph([edge("repo#1", "repo#2"), edge("repo#1", "repo#5"), edge("repo#6", "repo#9")])
    with _forge(1, 2, 3, 5, 6) as fake:
        fake.deps = {1: [2, 3]}
        report = _run(fake, g)
    assert _kinds(report) == [
        ("extra-dependency", "repo#1"),
        ("missing-dependency", "repo#1"),
        ("missing-dependency", "repo#6"),
        ("missing-issue", "repo#9"),
    ]
    by_kind = {(d.kind, d.ref): d.detail for d in report.differences}
    assert by_kind[("extra-dependency", "repo#1")] == "repo#3"
    assert by_kind[("missing-dependency", "repo#1")] == "repo#5"


def test_an_undecided_outside_edge_is_not_expected_and_is_extra_if_present() -> None:
    g = graph(
        [edge("repo#1", "repo#2", outside=True)],
        outside=[OutsideItem("issue-body", "repo#1", 7, "mallory")],
    )
    with _forge(1, 2) as fake:
        assert _run(fake, g) == VerifyReport([], [])
        fake.deps = {1: [2]}
        assert _kinds(_run(fake, g)) == [("extra-dependency", "repo#1")]
        assert _run(fake, g, frozenset({("repo#1", "mallory")})).differences == []


def test_a_non_replay_edge_is_not_expected() -> None:
    g = graph([edge("repo#1", "other/repo#7", replay=False)])
    with _forge(1) as fake:
        assert _run(fake, g) == VerifyReport([], [])


def test_verify_reports_wrong_kind() -> None:
    g = graph(
        [
            edge("repo#1", "repo#2", kind="ordering"),  # the dependent is an epic
            edge("repo#3", "repo#2", kind="membership"),  # the dependent is a plain issue
            edge("repo#4", "repo#2", kind="membership"),  # an archive: membership is right
            edge("repo#5", "repo#2", kind="ordering"),  # a plain issue: ordering is right
        ]
    )
    with _forge(2, 3, 5) as fake:
        fake.add_issue(1, labels=("epic",))
        fake.add_issue(4, labels=("archive",))
        fake.deps = {1: [2], 3: [2], 4: [2], 5: [2]}
        report = _run(fake, g)
    assert _kinds(report) == [("wrong-kind", "repo#1"), ("wrong-kind", "repo#3")]


def test_an_open_continuation_is_a_difference() -> None:
    g = graph(continuations={"repo#2": "repo#1", "repo#3": "repo#1"})
    with _forge(1, 2) as fake:
        fake.add_issue(3, state="closed")
        report = _run(fake, g)
    assert _kinds(report) == [("continuation-open", "repo#2")]


def test_a_missing_ref_is_reported_once() -> None:
    g = graph(
        [edge("repo#1", "repo#9"), edge("repo#2", "repo#9")],
        continuations={"repo#9": "repo#1"},
    )
    with _forge(1, 2) as fake:
        report = _run(fake, g)
    assert [d for d in report.differences if d.kind == "missing-issue"] == [
        Difference("missing-issue", "repo#9", "no such issue on the forge")
    ]


def test_verify_outside_author_case_insensitive() -> None:
    g = graph(outside=[OutsideItem("comment", "repo#1", 5, "mallory")])
    with _forge(1) as fake:
        fake.add_comment(1, "text", author="migrator", original_author="MALLORY")
        report = _run(fake, g)
    assert report.differences == [Difference("outside-author", "repo#1", "comment by mallory")]


def test_verify_outside_item_with_no_kept_pair_is_difference() -> None:
    g = graph(
        outside=[
            OutsideItem("comment", "repo#1", 1, "mallory"),
            OutsideItem("issue-body", "repo#2", 2, "mallory"),
        ]
    )
    with _forge(1) as fake:
        fake.add_issue(2, body="text", author="migrator", original_author="Mallory")
        fake.add_comment(1, "text", author="migrator", original_author="mallory")
        report = _run(fake, g)
        kept = _run(fake, g, frozenset({("repo#1", "mallory"), ("repo#2", "mallory")}))
        wrong_ref = _run(fake, g, frozenset({("repo#7", "mallory")}))
    assert _kinds(report) == [("outside-author", "repo#1"), ("outside-author", "repo#2")]
    assert kept.differences == []
    assert wrong_ref.differences == report.differences


def test_verify_kept_pair_covers_every_item_by_that_author_on_that_ref() -> None:
    g = graph(outside=[OutsideItem("comment", "repo#1", 5, "mallory")])
    with _forge(1) as fake:
        fake.add_comment(1, "a", author="migrator", original_author="mallory")
        fake.add_comment(1, "b", author="migrator", original_author="Mallory")
        fake.add_comment(1, "c", author="migrator", original_author="trudy")
        report = _run(fake, g, frozenset({("repo#1", "mallory")}))
    assert report.differences == [Difference("outside-author", "repo#1", "comment by trudy")]


def test_verify_outside_user_with_fleet_app_name_is_difference() -> None:
    fleet_app = "wphillipmoore-vergil-user"
    g = graph(outside=[OutsideItem("comment", "repo#1", 5, fleet_app)])
    with _forge(1, 2) as fake:
        fake.add_comment(1, "from a User", author="migrator", original_author=fleet_app)
        fake.add_comment(2, "from the App", author="migrator", original_author=fleet_app)
        report = _run(fake, g)
    assert report.differences == [Difference("outside-author", "repo#1", f"comment by {fleet_app}")]


def test_a_fleet_name_with_no_outside_item_in_the_graph_is_fleet() -> None:
    with _forge(1) as fake:
        fake.add_comment(1, "x", author="migrator", original_author="WPhillipMoore")
        fake.add_issue(1, body="y", original_author="Dependabot[bot]")
        report = _run(fake, graph(outside=[OutsideItem("comment", "repo#9", 1, "mallory")]))
    # repo#9 holds outside text that did not migrate: no difference
    assert report.differences == []


def test_an_item_with_no_original_author_is_not_checked() -> None:
    with _forge(1) as fake:
        fake.add_comment(1, "x", author="somebody")
        fake.add_issue(1, body="y", author="somebody")
        assert _run(fake, graph(outside=[])).differences == []


def test_verify_empty_outside_item_not_counted() -> None:
    with _forge(1) as fake:
        fake.add_issue(1, body="  \n", original_author="mallory")
        fake.add_comment(1, "", author="migrator", original_author="mallory")
        fake.add_comment(1, "\t", author="migrator", original_author="mallory")
        report = _run(fake, graph(outside=[OutsideItem("comment", "repo#1", 1, "mallory")]))
    assert report.differences == []


def test_an_outside_issue_body_and_pr_body_are_named_by_kind() -> None:
    g = graph(
        outside=[
            OutsideItem("issue-body", "repo#1", 1, "mallory"),
            OutsideItem("pr-body", "repo#2", 2, "mallory"),
        ]
    )
    with ForgeFake() as fake:
        fake.add_issue(1, body="x", original_author="mallory")
        fake.add_issue(2, body="y", original_author="mallory", pull=True)
        report = _run(fake, g)
    assert sorted(d.detail for d in report.differences) == [
        "issue-body by mallory",
        "pr-body by mallory",
    ]


def test_every_comment_page_is_read() -> None:
    g = graph(outside=[OutsideItem("comment", "repo#1", 1, "mallory")])
    with _forge(1) as fake:
        for _ in range(51):
            fake.add_comment(1, "x", author="migrator", original_author="trudy")
        report = _run(fake, g)
    assert len(report.differences) == 51


def test_an_outside_item_of_a_review_kind_is_not_read_on_the_forge() -> None:
    g = graph(outside=[OutsideItem("review", "repo#5", 1, "mallory")])
    with _forge(1) as fake:
        report = _run(fake, g)
        assert not [r for r in fake.requests if "/issues/5" in r[1]]
    assert report.differences == []


def test_after_capture_lists_later_outside_item_apart() -> None:
    with _forge(1) as fake:
        fake.add_comment(1, "late", author="migrator", original_author="mallory", created_at=LATER)
        fake.add_comment(1, "early", author="migrator", original_author="trudy", created_at=EARLIER)
        fake.add_comment(1, "undated", author="migrator", original_author="eve")
        flagged = _run(fake, graph(), after_capture=True)
        plain = _run(fake, graph())
    assert flagged.listed_apart == [Difference("outside-author", "repo#1", "comment by mallory")]
    assert sorted(d.detail for d in flagged.differences) == ["comment by eve", "comment by trudy"]
    assert plain.listed_apart == []
    assert sorted(d.detail for d in plain.differences) == [
        "comment by eve",
        "comment by mallory",
        "comment by trudy",
    ]


def test_after_capture_reads_an_offset_timestamp_and_an_issue_body() -> None:
    with _forge(1) as fake:
        fake.add_issue(
            1, body="late", original_author="mallory", created_at="2026-12-10T09:00:00+01:00"
        )
        report = _run(fake, graph(), after_capture=True)
    assert report.differences == []
    assert report.listed_apart == [Difference("outside-author", "repo#1", "issue-body by mallory")]


@pytest.mark.parametrize("stamp", ["not a time", "2026-12-10T08:00:00"])
def test_after_capture_an_unreadable_or_zoneless_time_is_a_difference(stamp: str) -> None:
    with _forge(1) as fake:
        fake.add_comment(1, "x", author="migrator", original_author="mallory", created_at=stamp)
        report = _run(fake, graph(), after_capture=True)
    assert report.listed_apart == []
    assert len(report.differences) == 1


def test_after_capture_a_kept_pair_is_neither_listed_nor_a_difference() -> None:
    with _forge(1) as fake:
        fake.add_comment(1, "late", author="migrator", original_author="mallory", created_at=LATER)
        report = _run(fake, graph(), frozenset({("repo#1", "mallory")}), after_capture=True)
    assert report == VerifyReport([], [])


def test_an_edge_whose_dependent_is_missing_is_only_a_missing_issue() -> None:
    g = graph([edge("repo#6", "repo#1")])
    with _forge(1) as fake:
        report = _run(fake, g)
    assert _kinds(report) == [("missing-issue", "repo#6")]


def test_forge_org_remaps_refs() -> None:
    g = graph([edge("repo#1", "repo#2")], org="github-org")
    with _forge(1, 2) as fake:
        fake.deps = {1: [2]}
        report = _run(fake, g)
        assert report.differences == []
        assert all(r[1].startswith("/api/v1/repos/org/repo/") for r in fake.requests)


def test_an_outside_comment_on_an_issue_with_no_links_is_a_difference() -> None:
    with _forge(1) as fake:
        fake.add_issue(7)  # the graph names no ref of it
        fake.add_comment(7, "x", author="migrator", original_author="mallory")
        report = _run(fake, graph())
    assert report.differences == [Difference("outside-author", "repo#7", "comment by mallory")]


def test_a_closed_issue_and_a_pull_request_with_no_links_are_walked() -> None:
    with _forge(1) as fake:
        fake.add_issue(7, state="closed", body="x", original_author="mallory")
        fake.add_issue(8, pull=True, body="y", original_author="trudy")
        fake.add_issue(9, pull=True, state="closed")
        fake.add_comment(9, "z", author="migrator", original_author="eve")
        report = _run(fake, graph())
    assert [(d.ref, d.detail) for d in report.differences] == [
        ("repo#7", "issue-body by mallory"),
        ("repo#8", "pr-body by trudy"),
        ("repo#9", "comment by eve"),
    ]


def test_a_kept_pair_covers_an_outside_item_on_an_issue_with_no_links() -> None:
    with _forge(1) as fake:
        fake.add_issue(7)
        fake.add_comment(7, "x", author="migrator", original_author="mallory")
        kept = frozenset({("repo#7", "mallory")})
        report = _run(fake, graph(), kept)
        assert _run(fake, graph(), frozenset({("repo#8", "mallory")})).differences
    assert report == VerifyReport([], [])


def test_an_item_with_no_original_author_on_an_unlinked_issue_is_skipped() -> None:
    with _forge(1) as fake:
        fake.add_issue(7, body="x", author="somebody")
        fake.add_comment(7, "y", author="somebody")
        assert _run(fake, graph()) == VerifyReport([], [])


def test_every_repo_of_the_set_is_walked_and_no_other() -> None:
    with _forge(1) as fake:
        fake.add_issue(2, repo="other")
        fake.add_comment(2, "x", author="migrator", original_author="mallory")
        fake.add_issue(3, repo="elsewhere", body="y", original_author="trudy")
        both = _run(fake, graph(), repos=("repo", "other"))
        only = _run(fake, graph(), repos=("repo",))
        assert not [r for r in fake.requests if "/repos/org/elsewhere" in r[1]]
    assert both.differences == [Difference("outside-author", "other#2", "comment by mallory")]
    assert only.differences == []


def test_every_page_of_issues_is_read() -> None:
    with ForgeFake() as fake:
        for n in range(1, 53):
            fake.add_issue(n, body="x", original_author="mallory")
        report = _run(fake, graph())
    assert len(report.differences) == 52


def test_a_failed_page_read_fails_verify_naming_the_repo() -> None:
    with _forge(1) as fake:
        fake.add_issue(2, repo="other")
        fake.force("GET", "/api/v1/repos/org/other/issues", 500, {"message": "down"})
        with pytest.raises(ForgejoError, match="repos/org/other/issues"):
            _run(fake, graph(), repos=("repo", "other"))


def test_a_failed_comment_read_fails_verify_naming_the_issue() -> None:
    with _forge(1) as fake:
        fake.force("GET", "/api/v1/repos/org/repo/issues/1/comments", 500, {"message": "down"})
        with pytest.raises(ForgejoError, match="repo/issues/1/comments"):
            _run(fake, graph())


def test_fleet_items_posted_as_ghost_are_lost_authorship_by_kind_and_count() -> None:
    g = graph(
        fleet=[
            FleetItem("issue-body", "repo#1", 11, WPM, WPM_ID),
            FleetItem("pr-body", "repo#2", 12, WPM, WPM_ID),
            FleetItem("comment", "repo#1", 13, WPM, WPM_ID),
            FleetItem("comment", "repo#1", 14, WPM, WPM_ID),
            FleetItem("comment", "repo#2", 15, WPM, WPM_ID),
            FleetItem("comment", "repo#1", 16, BOT, BOT_ID),
        ]
    )
    with ForgeFake() as fake:
        fake.add_issue(1, body="issue text", author=GHOST)
        fake.add_issue(2, body="pr text", author=GHOST, pull=True)
        fake.add_comment(1, "one", author=GHOST)
        fake.add_comment(1, "two", author=GHOST)
        fake.add_comment(2, "three", author=GHOST)
        report = _run(fake, g, accounts=MAPPED_ACCOUNTS)
    assert report.differences == [
        Difference(
            "lost-authorship",
            WPM,
            "1 issue-body(s) not authored by forge account wphillipmoore; first repo#1",
        ),
        Difference(
            "lost-authorship",
            WPM,
            "1 pr-body(s) not authored by forge account wphillipmoore; first repo#2",
        ),
        Difference(
            "lost-authorship",
            WPM,
            "3 comment(s) not authored by forge account wphillipmoore; first repo#1",
        ),
        Difference(
            "lost-authorship",
            BOT,
            "1 comment(s) not authored by forge account wphillipmoore-vergil-user; first repo#1",
        ),
    ]


def test_fleet_items_posted_by_their_forge_login_are_no_difference() -> None:
    g = graph(
        fleet=[
            FleetItem("issue-body", "repo#1", 11, WPM, WPM_ID),
            FleetItem("pr-body", "repo#2", 12, WPM, WPM_ID),
            FleetItem("comment", "repo#1", 13, WPM, WPM_ID),
            FleetItem("comment", "repo#1", 16, BOT, BOT_ID),
        ]
    )
    with ForgeFake() as fake:
        fake.add_issue(1, body="issue text", author=WPM)
        fake.add_issue(2, body="pr text", author=WPM, pull=True)
        fake.add_comment(1, "one", author=WPM)
        fake.add_comment(1, "two", author=BOT)
        report = _run(fake, g, accounts=MAPPED_ACCOUNTS)
    assert report == VerifyReport([], [])


def test_an_unmapped_fleet_account_posted_as_ghost_is_no_difference() -> None:
    g = graph(fleet=[FleetItem("comment", "repo#1", 21, "dependabot", 1)])
    with _forge(1) as fake:
        fake.add_comment(1, "bump", author=GHOST)
        report = _run(fake, g, accounts=MAPPED_ACCOUNTS)
    assert report == VerifyReport([], [])


def test_a_shortfall_is_the_graph_count_less_the_forge_login_count() -> None:
    g = graph(fleet=[FleetItem("comment", "repo#1", n, WPM, WPM_ID) for n in (31, 32, 33)])
    with _forge(1) as fake:
        fake.add_comment(1, "a", author=WPM)
        fake.add_comment(1, "b", author=WPM)
        fake.add_comment(1, "c", author=GHOST)
        report = _run(fake, g, accounts=MAPPED_ACCOUNTS)
    assert report.differences == [
        Difference(
            "lost-authorship",
            WPM,
            "1 comment(s) not authored by forge account wphillipmoore; first repo#1",
        )
    ]


def test_a_forge_login_matches_the_poster_whatever_its_case() -> None:
    accounts = Accounts(
        types=MAPPED_ACCOUNTS.types,
        forge_logins={WPM: "WPhillipMoore"},
        github_ids={WPM: WPM_ID},
    )
    g = graph(fleet=[FleetItem("comment", "repo#1", 41, WPM, WPM_ID)])
    with _forge(1) as fake:
        fake.add_comment(1, "a", author="WPHILLIPMOORE")
        report = _run(fake, g, accounts=accounts)
    assert report == VerifyReport([], [])


def test_surplus_posted_items_are_not_a_difference() -> None:
    g = graph(fleet=[FleetItem("comment", "repo#1", 51, WPM, WPM_ID)])
    with _forge(1) as fake:
        fake.add_comment(1, "a", author=WPM)
        fake.add_comment(1, "b", author=WPM)
        fake.add_comment(1, "late", author=WPM, created_at=LATER)
        report = _run(fake, g, accounts=MAPPED_ACCOUNTS, after_capture=True)
    assert report == VerifyReport([], [])


def test_a_fleet_item_with_another_github_id_is_reported_once_per_login() -> None:
    g = graph(
        fleet=[
            FleetItem("issue-body", "repo#1", 61, WPM, 999),
            FleetItem("comment", "repo#1", 62, WPM, 999),
            FleetItem("comment", "repo#1", 63, WPM, WPM_ID),
            FleetItem("comment", "repo#1", 64, "dependabot", 1),
        ]
    )
    with _forge(1) as fake:
        fake.add_issue(1, body="x", author=WPM)
        fake.add_comment(1, "a", author=WPM)
        fake.add_comment(1, "b", author=WPM)
        report = _run(fake, g, accounts=MAPPED_ACCOUNTS)
    assert report.differences == [
        Difference(
            "account-id-mismatch", WPM, f"graph has GitHub id 999, accounts file has {WPM_ID}"
        ),
    ]


def test_outside_items_keep_their_handling_beside_fleet_items() -> None:
    g = graph(
        outside=[OutsideItem("comment", "repo#1", 5, "mallory")],
        fleet=[FleetItem("comment", "repo#1", 6, WPM, WPM_ID)],
    )
    with _forge(1) as fake:
        fake.add_comment(1, "mine", author=WPM)
        fake.add_comment(1, "theirs", author="migrator", original_author="mallory")
        fake.add_comment(1, "late", author="migrator", original_author="trudy", created_at=LATER)
        report = _run(fake, g, accounts=MAPPED_ACCOUNTS)
        kept = _run(fake, g, frozenset({("repo#1", "mallory")}), accounts=MAPPED_ACCOUNTS)
        apart = _run(fake, g, accounts=MAPPED_ACCOUNTS, after_capture=True)
    assert report.differences == [
        Difference("outside-author", "repo#1", "comment by mallory"),
        Difference("outside-author", "repo#1", "comment by trudy"),
    ]
    assert kept.differences == [Difference("outside-author", "repo#1", "comment by trudy")]
    assert apart.differences == [Difference("outside-author", "repo#1", "comment by mallory")]
    assert apart.listed_apart == [Difference("outside-author", "repo#1", "comment by trudy")]


def test_a_fleet_ref_the_forge_lacks_is_only_a_missing_issue() -> None:
    g = graph(
        continuations={"repo#9": "repo#1"},
        fleet=[FleetItem("comment", "repo#9", 71, WPM, WPM_ID)],
    )
    with _forge(1) as fake:
        report = _run(fake, g, accounts=MAPPED_ACCOUNTS)
    assert report.differences == [
        Difference("missing-issue", "repo#9", "no such issue on the forge")
    ]


REPO_PATH = "/api/v1/repos/org/repo"
NOT_VISIBLE = "the token cannot see this repo; its issues were not checked"


def test_a_repo_the_token_cannot_see_is_one_difference_and_no_missing_issue() -> None:
    g = graph([edge("repo#1", "repo#2")], continuations={"repo#3": "repo#1"})
    with ForgeFake() as fake:
        fake.force("GET", REPO_PATH, 404, {"message": "not found"})
        report = _run(fake, g)
    assert report.differences == [Difference("repo-not-visible", "org/repo", NOT_VISIBLE)]


def test_a_hidden_repo_is_read_once_for_all_its_issues() -> None:
    g = graph([edge("repo#1", "repo#2"), edge("repo#3", "repo#4")])
    with ForgeFake() as fake:
        fake.force("GET", REPO_PATH, 404, {"message": "not found"})
        report = _run(fake, g)
        repo_reads = [r for r in fake.calls("GET") if r[1] == REPO_PATH]
    assert len(repo_reads) == 1
    assert report.differences == [Difference("repo-not-visible", "org/repo", NOT_VISIBLE)]


def test_a_repo_hidden_only_by_its_listing_is_reported_and_the_walk_goes_on() -> None:
    with _forge(1) as fake:
        fake.force("GET", "/api/v1/repos/org/other/issues", 404, {"message": "not found"})
        fake.force("GET", "/api/v1/repos/org/other", 404, {"message": "not found"})
        report = _run(fake, graph(), repos=("repo", "other"))
    assert report.differences == [Difference("repo-not-visible", "org/other", NOT_VISIBLE)]


def test_a_listing_404_of_a_repo_the_token_can_see_is_raised() -> None:
    with _forge(1) as fake:
        fake.force("GET", "/api/v1/repos/org/other/issues", 404, {"message": "gone"})
        with pytest.raises(ForgejoError, match="repos/org/other/issues"):
            _run(fake, graph(), repos=("repo", "other"))


def test_a_forge_org_in_another_case_gives_no_missing_or_extra_dependency() -> None:
    g = graph([edge("repo#1", "repo#2")])
    with _forge(1, 2) as fake:
        fake.deps = {1: [2]}
        report = verify(client(fake.origin), g, "ORG", NONE, ACCOUNTS, repos=("repo",))
    assert report.differences == []


def test_a_missing_dependency_in_another_case_is_still_reported() -> None:
    g = graph([edge("repo#1", "repo#2")])
    with _forge(1, 2) as fake:
        report = verify(client(fake.origin), g, "ORG", NONE, ACCOUNTS, repos=("repo",))
    assert report.differences == [Difference("missing-dependency", "repo#1", "repo#2")]


def test_an_extra_dependency_in_another_case_is_reported_as_the_forge_names_it() -> None:
    g = graph([edge("repo#1", "repo#2")])
    with _forge(1, 2, 3) as fake:
        fake.deps = {1: [2, 3]}
        report = verify(client(fake.origin), g, "ORG", NONE, ACCOUNTS, repos=("repo",))
    assert report.differences == [Difference("extra-dependency", "repo#1", "repo#3")]


CASE_PAIRS = [("Repo", "repo#1"), ("repo", "Repo#1")]


def _unnamed(g: LinkGraph) -> LinkGraph:
    """*g* with no issue named: the fake reads a repo's issues by exact name, so no direct read."""
    return replace(g, issues={})


@pytest.mark.parametrize(("forge_repo", "graph_ref"), CASE_PAIRS)
def test_a_posted_fleet_item_on_a_repo_in_another_case_is_no_difference(
    forge_repo: str, graph_ref: str
) -> None:
    g = _unnamed(graph(fleet=[FleetItem("comment", graph_ref, 81, WPM, WPM_ID)]))
    with ForgeFake() as fake:
        fake.add_issue(1, repo=forge_repo)
        fake.add_comment(1, "a", author=WPM)
        report = _run(fake, g, accounts=MAPPED_ACCOUNTS, repos=(forge_repo,))
    assert report == VerifyReport([], [])


@pytest.mark.parametrize(("forge_repo", "graph_ref"), CASE_PAIRS)
def test_a_shortfall_on_a_repo_in_another_case_is_named_as_the_graph_names_it(
    forge_repo: str, graph_ref: str
) -> None:
    g = _unnamed(graph(fleet=[FleetItem("comment", graph_ref, n, WPM, WPM_ID) for n in (91, 92)]))
    with ForgeFake() as fake:
        fake.add_issue(1, repo=forge_repo)
        fake.add_comment(1, "a", author=WPM)
        fake.add_comment(1, "b", author=GHOST)
        report = _run(fake, g, accounts=MAPPED_ACCOUNTS, repos=(forge_repo,))
    assert report.differences == [
        Difference(
            "lost-authorship",
            WPM,
            f"1 comment(s) not authored by forge account wphillipmoore; first {graph_ref}",
        )
    ]


def test_a_ghost_poster_on_a_fleet_item_whose_graph_ref_case_differs_is_a_difference() -> None:
    g = _unnamed(graph(fleet=[FleetItem("issue-body", "Repo#1", 93, WPM, WPM_ID)]))
    with ForgeFake() as fake:
        fake.add_issue(1, body="x", author=GHOST)
        report = _run(fake, g, accounts=MAPPED_ACCOUNTS)
    assert report.differences == [
        Difference(
            "lost-authorship",
            WPM,
            "1 issue-body(s) not authored by forge account wphillipmoore; first Repo#1",
        )
    ]


@pytest.mark.parametrize("kept_ref", ["repo#1", "Repo#1"])
def test_a_kept_pair_whose_graph_ref_differs_in_case_is_no_difference(kept_ref: str) -> None:
    g = graph(outside=[OutsideItem("comment", "Repo#1", 5, "mallory")])
    with _forge(1) as fake:
        fake.add_comment(1, "text", author="migrator", original_author="mallory")
        report = _run(fake, g, frozenset({(kept_ref, "mallory")}))
    assert report == VerifyReport([], [])


def test_a_listed_fleet_item_whose_graph_ref_differs_in_case_is_a_difference() -> None:
    g = graph(outside=[OutsideItem("comment", "Repo#1", 5, WPM)])
    with _forge(1) as fake:
        fake.add_comment(1, "text", author="migrator", original_author=WPM)
        report = _run(fake, g)
    assert report.differences == [
        Difference("outside-author", "repo#1", "comment by wphillipmoore")
    ]


def test_a_later_listed_fleet_item_whose_graph_ref_differs_in_case_is_listed_apart() -> None:
    g = graph(outside=[OutsideItem("comment", "Repo#1", 5, WPM)])
    with _forge(1) as fake:
        fake.add_comment(1, "late", author="migrator", original_author=WPM, created_at=LATER)
        report = _run(fake, g, after_capture=True)
    assert report.differences == []
    assert report.listed_apart == [
        Difference("outside-author", "repo#1", "comment by wphillipmoore")
    ]


@pytest.mark.parametrize(
    "kept", [frozenset({("Repo#1", "trudy")}), frozenset({("Repo#2", "mallory")})]
)
def test_an_unkept_outside_author_on_a_ref_in_another_case_is_a_difference(
    kept: frozenset[tuple[str, str]],
) -> None:
    g = graph(outside=[OutsideItem("comment", "Repo#1", 5, "mallory")])
    with _forge(1) as fake:
        fake.add_comment(1, "text", author="migrator", original_author="mallory")
        report = _run(fake, g, kept)
    assert report.differences == [Difference("outside-author", "repo#1", "comment by mallory")]
