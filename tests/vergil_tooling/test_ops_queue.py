"""Tests for the operations queue reader (``lib/ops_queue.py``, epic vergil-project/.github#1954).

``trust.search_items``, ``trust.read_issue`` and ``epic_chain.chain_child_states``
are patched at their module boundary by :class:`World`, an in-memory org that
answers the three searches (the operations epic, the App-filed ops issues and a
job's occurrences) and the reads of each issue.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from vergil_tooling.lib import epic_chain, epics, github, ops_queue, ops_report, trust
from vergil_tooling.lib.epics import ChildState, IssueRef
from vergil_tooling.lib.ops_queue import (
    OpsRow,
    OrgStatus,
    Triage,
    job_of,
    occurrence_query,
    parse_latest_triage,
    read_operations,
    sort_rows,
)
from vergil_tooling.lib.trust import Role, Skipped, TrustedComment, TrustedHit
from vergil_tooling.lib.trusted_authors import (
    OrgConfig,
    TrustedAuthors,
    TrustedAuthorsNotConfiguredError,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

ORG = "vergil-project"
OTHER_ORG = "acme"
TOOLING = f"{ORG}/vergil-tooling"
TITLE = "ops: vergil-tooling / nightly failing"
NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
CREATED = "2026-11-28T06:00:00Z"
RUN = "https://github.com/vergil-project/vergil-tooling/actions/runs/7"
RUN2 = "https://github.com/vergil-project/vergil-tooling/actions/runs/9"
EPIC = IssueRef(ORG, ".github", 1541)
AUTHORS = TrustedAuthors(
    human=("human",),
    agents=("vergil-user",),
    orgs={ORG: OrgConfig("vergil-automation"), OTHER_ORG: OrgConfig("acme-automation")},
)

FAILURE_BODY = f"ops-report: failure\n\n- job: `nightly`\n- run: {RUN}\n- step: build\n"
CANCEL_COMMENT = f"ops-report: cancelled\n\n- job: `nightly`\n- run: {RUN2}\n"
RECOVERED_COMMENT = (
    f"ops-report: recovered\n\nRecovered on 2026-11-30, {RUN2}.\n\n- job: `nightly`\n"
)


def ref(number: int, repo: str = "vergil-tooling", owner: str = ORG) -> IssueRef:
    return IssueRef(owner, repo, number)


def hit(
    number: int,
    *,
    title: str = TITLE,
    repo: str = TOOLING,
    state: str = "OPEN",
    labels: tuple[str, ...] = (ops_report.LABEL,),
    role: Role = Role.AUTOMATION,
) -> TrustedHit:
    return TrustedHit(
        repo, number, "issue", title, f"https://github.com/{repo}/issues/{number}", state,
        labels, "body", role,
    )  # fmt: skip


def comment(body: str, role: Role, at: str, ident: str = "1") -> TrustedComment:
    return TrustedComment(ident, body, role, at)


def content(
    body: str | None = FAILURE_BODY,
    comments: Sequence[TrustedComment] = (),
    *,
    created_at: str = CREATED,
    skipped: Sequence[Skipped] = (),
    role: Role | None = Role.AUTOMATION,
) -> trust.IssueContent:
    return trust.IssueContent(
        body=body,
        body_role=None if body is None else role,
        author_role=role,
        comments=tuple(comments),
        skipped=tuple(skipped),
        created_at=created_at,
    )


def skip(
    number: int,
    kind: str,
    field: str,
    cause: str = trust.UNTRUSTED,
    repo: str = TOOLING,
) -> Skipped:
    return Skipped(repo, number, kind, "drive-by", CREATED, field, cause)


EDITED_BODY = ("edit", "body")


class World:
    """An in-memory org behind the three trust-layer boundaries, per org."""

    def __init__(self) -> None:
        self.epics: dict[str, list[TrustedHit]] = {ORG: [epic_hit(1541)]}
        self.app_hits: dict[str, list[TrustedHit]] = {ORG: []}
        self.app_skipped: dict[str, list[Skipped]] = {ORG: []}
        self.children: dict[str, list[ChildState]] = {ORG: []}
        self.issues: dict[tuple[str, int], trust.IssueContent | Exception] = {}
        self.epic_content: dict[str, trust.IssueContent | Exception] = {}
        self.occurrence_hits: dict[str, list[TrustedHit]] = {}
        self.occurrence_skipped: dict[str, list[Skipped]] = {}
        self.occurrence_error: dict[str, Exception] = {}
        self.search_errors: dict[str, Exception] = {}
        self.queries: list[str] = []
        self.reads: list[tuple[str, int, dict[str, Any]]] = []

    def search_items(self, query: str, *, kind: str, **kwargs: Any) -> Any:
        self.queries.append(query)
        assert kind == "issue"
        for needle, error in self.search_errors.items():
            if needle in query:
                raise error
        if "label:epic" in query:
            org = query.split("repo:")[1].split("/")[0]
            return list(self.epics.get(org, [])), []
        if query.startswith("org:"):
            org = query.split()[0].removeprefix("org:")
            assert kwargs["roles"] == frozenset({Role.AUTOMATION})
            return list(self.app_hits.get(org, [])), list(self.app_skipped.get(org, []))
        assert query.startswith("repo:")
        title = query.split('"')[1]
        if title in self.occurrence_error:
            raise self.occurrence_error[title]
        found = [h for h in self.occurrence_hits.get(title, []) if h.repo in query]
        return found, list(self.occurrence_skipped.get(title, []))

    def read_issue(self, repo: str, number: int, **kwargs: Any) -> trust.IssueContent:
        self.reads.append((repo, number, kwargs))
        found = (
            self.epic_content.get(repo, content(None))
            if repo.endswith("/.github")
            else self.issues[repo, number]
        )
        if isinstance(found, Exception):
            raise found
        return found

    def chain_child_states(self, head: IssueRef) -> list[ChildState]:
        return list(self.children.get(head.owner, []))


def epic_hit(number: int, org: str = ORG) -> TrustedHit:
    return TrustedHit(
        f"{org}/.github", number, "issue", f"Epic (operations): {org}",
        "https://example.invalid", "OPEN", ("epic", "operations"), "body", Role.AGENTS,
    )  # fmt: skip


def child(number: int, *, state: str = "OPEN", title: str = "a task") -> ChildState:
    return ChildState(ref(number), state, title)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    layer = World()
    monkeypatch.setattr(trust, "search_items", layer.search_items)
    monkeypatch.setattr(trust, "read_issue", layer.read_issue)
    monkeypatch.setattr(epic_chain, "chain_child_states", layer.chain_child_states)
    return layer


def add_job(
    world: World,
    number: int,
    *,
    title: str = TITLE,
    linked: bool = True,
    issue: trust.IssueContent | Exception | None = None,
    org: str = ORG,
) -> None:
    world.app_hits.setdefault(org, []).append(hit(number, title=title))
    world.issues[TOOLING, number] = issue if issue is not None else content()
    if linked:
        world.children.setdefault(org, []).append(child(number, title=title))


def read(world: World, orgs: Sequence[str] = (ORG,)) -> ops_queue.OpsQueue:
    return read_operations(orgs, now=NOW, authors=AUTHORS)


# --- parsing -------------------------------------------------------------------


def triage_comment(
    body: str, at: str = "2026-12-01T09:00:00Z", role: Role = Role.AGENTS
) -> TrustedComment:
    return comment(body, role, at)


def test_parse_latest_triage_reads_outcome_and_fix_task() -> None:
    body = (
        "ops-triage: 2026-12-01\nA cause.\noutcome: fix-task\n"
        "fix-task: vergil-project/vergil-tooling#42"
    )
    assert parse_latest_triage([triage_comment(body)]) == Triage(
        date(2026, 12, 1),
        datetime(2026, 12, 1, 9, tzinfo=UTC),
        "fix-task",
        IssueRef("vergil-project", "vergil-tooling", 42),
    )


def test_parse_latest_triage_keeps_comment_time() -> None:
    triage = parse_latest_triage(
        [triage_comment("ops-triage: 2026-12-01\ncause\noutcome: watch", "2026-12-01T09:00:00Z")]
    )
    assert triage is not None
    assert datetime(2026, 12, 1, 15, tzinfo=UTC) > triage.at
    assert not datetime(2026, 12, 1, 6, tzinfo=UTC) > triage.at
    assert triage.day == date(2026, 12, 1)


def test_parse_latest_triage_ignores_malformed() -> None:
    valid = triage_comment("ops-triage: 2026-11-30\ncause\noutcome: close", "2026-11-30T09:00:00Z")
    bad = [
        "ops-triage: 2026-12-01\ncause",
        "ops-triage: 2026-12-01\noutcome: close\noutcome: watch",
        "ops-triage: 2026-12-01\noutcome: watch\nfix-task: a/b#1",
        "ops-triage: 2026-12-01\noutcome: fix-task",
        "ops-triage: 2026-12-01\noutcome: fix-task\nfix-task: a/b#1\nfix-task: a/b#2",
        "ops-triage: 2026-12-01\noutcome: fix-task\nfix-task: not a ref",
        "ops-triage: 2026-13-45\noutcome: close",
        "cause\nops-triage: 2026-12-01\noutcome: close",
        "ops-triage: 2026-12-01\noutcome: bogus",
    ]
    comments = [valid, *(triage_comment(text, "2026-12-01T09:00:00Z") for text in bad)]
    found = parse_latest_triage(comments)
    assert found is not None
    assert (found.day, found.outcome) == (date(2026, 11, 30), "close")
    assert parse_latest_triage(comments[1:]) is None


def test_parse_latest_triage_needs_an_agent() -> None:
    forged = triage_comment("ops-triage: 2026-12-01\noutcome: close", role=Role.HUMAN)
    assert parse_latest_triage([forged]) is None
    assert parse_latest_triage([triage_comment("x", role=Role.AUTOMATION)]) is None


def test_job_of_parses_report_title() -> None:
    assert job_of("ops: vergil-tooling / nightly failing") == ("vergil-tooling", "nightly")
    assert job_of("ops: .github / docs-refresh failing") == (".github", "docs-refresh")
    assert job_of("something else") is None
    assert job_of("ops: a / b failing and more") is None


def test_occurrence_query_excludes_not_planned() -> None:
    query = occurrence_query(
        "vergil-project/vergil-tooling",
        "ops: vergil-tooling / nightly failing",
        since=date(2026, 11, 1),
    )
    assert query == (
        "repo:vergil-project/vergil-tooling label:ops-report in:title"
        ' "ops: vergil-tooling / nightly failing" created:>=2026-11-01 -reason:"not planned"'
    )


def test_sort_rows_order() -> None:
    def row(number: int, state: Any, first: int, latest: int) -> OpsRow:
        return OpsRow(
            ORG, ref(number), "j", state, 1, 0, 0,
            datetime(2026, 11, first, tzinfo=UTC), datetime(2026, 11, latest, tzinfo=UTC),
            RUN, None, 1, 0,
        )  # fmt: skip

    rows = [
        row(1, "recovered", 1, 29),
        row(2, "failing", 5, 20),
        row(3, "failing", 4, 25),
        row(4, "failing", 2, 25),
    ]
    assert [r.ref.number for r in sort_rows(rows)] == [4, 3, 2, 1]


# --- flags ---------------------------------------------------------------------


def flags_of(queue: ops_queue.OpsQueue, kind: str) -> list[ops_queue.OpsFlag]:
    return [flag for flag in queue.flags if flag.kind == kind]


def test_duplicate_names_oldest_trusted(world: World) -> None:
    add_job(world, 5)
    add_job(world, 9)
    queue = read(world)
    (flag,) = flags_of(queue, "duplicate")
    assert (flag.ref, flag.related) == (ref(9), ref(5))
    assert [r.ref.number for r in queue.rows] == [5, 9]


def test_edited_issue_not_in_duplicate_set(world: World) -> None:
    add_job(world, 9)
    world.app_skipped[ORG] = [skip(5, *EDITED_BODY)]
    world.children[ORG].append(child(5))
    queue = read(world)
    (flag,) = flags_of(queue, "edited")
    assert (flag.ref, flag.related, flag.error) == (ref(5), None, None)
    assert not flags_of(queue, "duplicate")
    assert not any(number == 5 for _, number, _ in world.reads)
    assert [other.ref.number for other in queue.others] == []


def test_edited_title_skip_is_edited(world: World) -> None:
    world.app_skipped[ORG] = [skip(5, "event", "title")]
    (flag,) = flags_of(read(world), "edited")
    assert flag.ref == ref(5)


def test_other_items_and_unlinked(world: World) -> None:
    add_job(world, 5)
    add_job(world, 6, title="ops: vergil-tooling / other failing", linked=False)
    world.issues[TOOLING, 6] = content()
    world.children[ORG] += [
        child(20, title="a hand-filed item"),
        child(21, state="CLOSED"),
        child(22, title="untrusted one"),
    ]
    world.app_skipped[ORG] = [skip(22, "issue", "body")]
    world.issues[TOOLING, 20] = content("body", role=Role.HUMAN, created_at="2026-11-20T10:00:00Z")
    queue = read(world)
    (other,) = queue.others
    assert (other.ref, other.title) == (ref(20), "a hand-filed item")
    assert other.created_at == datetime(2026, 11, 20, 10, tzinfo=UTC)
    assert not any(number in (21, 22) for _, number, _ in world.reads)
    (unlinked,) = flags_of(queue, "unlinked")
    assert unlinked.ref == ref(6)
    (untrusted,) = flags_of(queue, "untrusted")
    assert (untrusted.ref, untrusted.error) == (ref(22), "issue: untrusted")
    assert not flags_of(queue, "edited")


def test_other_items_oldest_first(world: World) -> None:
    world.children[ORG] += [child(30), child(20)]
    world.issues[TOOLING, 30] = content("b", created_at="2026-11-02T00:00:00Z", role=Role.HUMAN)
    world.issues[TOOLING, 20] = content("b", created_at="2026-11-05T00:00:00Z", role=Role.HUMAN)
    queue = read(world)
    assert [other.ref.number for other in queue.others] == [30, 20]
    assert not queue.flags


def test_other_item_untrusted_body(world: World) -> None:
    world.children[ORG].append(child(20))
    world.issues[TOOLING, 20] = content(None, role=None, skipped=[skip(20, "issue", "body")])
    queue = read(world)
    assert not queue.others
    (flag,) = flags_of(queue, "untrusted")
    assert (flag.ref, flag.error) == (ref(20), "issue: untrusted")
    assert queue.orgs[0].open_count == 1


def test_other_item_read_failure_is_not_read(world: World) -> None:
    world.children[ORG].append(child(20))
    world.issues[TOOLING, 20] = trust.TrustReadError("read_issue", "short page")
    queue = read(world)
    assert not queue.others
    (flag,) = flags_of(queue, "not read")
    assert flag.ref == ref(20)
    assert queue.orgs[0].read


def test_unparsed_app_title_is_not_read(world: World) -> None:
    world.app_hits[ORG] = [hit(30, title="free text"), hit(31, title="more free text")]
    world.children[ORG].append(child(30, title="free text"))
    queue = read(world)
    assert sorted(f.ref.number for f in flags_of(queue, "not read") if f.ref) == [30, 31]
    assert {f.error for f in flags_of(queue, "not read")} == {"title does not parse"}
    assert not queue.rows
    assert not queue.others
    assert not flags_of(queue, "unlinked")
    assert queue.orgs[0].open_count == 2


def test_occurrence_skips_reported(
    world: World, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    add_job(world, 5)
    world.occurrence_hits[TITLE] = [hit(5), hit(4), hit(3, title="other title")]
    world.occurrence_skipped[TITLE] = [skip(2, *EDITED_BODY)]
    (row,) = read(world).rows
    assert (row.occurrences, row.occurrences_skipped) == (2, 1)
    err = capsys.readouterr().err
    assert f"{TOOLING}#2 edit drive-by" in err
    assert "body" in err


def test_other_skips_are_untrusted(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    world.app_skipped[ORG] = [
        skip(7, "issue", "body"),
        skip(8, "edit", "body"),
        skip(9, "issue", "body", trust.NOT_ACCEPTED),
    ]
    world.children[ORG].append(child(7))
    queue = read(world)
    untrusted = {f.ref.number: f.error for f in flags_of(queue, "untrusted") if f.ref}
    assert untrusted == {7: "issue: untrusted", 9: "issue: not-accepted"}
    assert [f.ref.number for f in flags_of(queue, "edited") if f.ref] == [8]
    assert not queue.rows
    assert not queue.others
    assert not world.reads or all(r[0].endswith("/.github") for r in world.reads)
    err = capsys.readouterr().err
    assert f"{TOOLING}#7" in err
    assert f"{TOOLING}#8" in err


def test_weekly_check_marker(world: World) -> None:
    world.epic_content[f"{ORG}/.github"] = content(
        None,
        [
            comment("ops-weekly-check: 2026-11-16", Role.AGENTS, "2026-11-16T09:00:00Z", "1"),
            comment("ops-weekly-check: 2026-11-30", Role.AGENTS, "2026-11-30T09:00:00Z", "2"),
            comment("ops-weekly-check: 2026-12-02\nmore", Role.AGENTS, "2026-12-02T09:00:00Z", "3"),
            comment("ops-weekly-check: 2026-13-02", Role.AGENTS, "2026-12-02T09:00:00Z", "4"),
            comment("hello", Role.AGENTS, "2026-12-02T09:00:00Z", "5"),
        ],
    )
    (status,) = read(world).orgs
    assert status.weekly_check == date(2026, 11, 30)
    assert world.reads[0][2]["roles"] == frozenset({Role.AGENTS})
    world.epic_content[f"{ORG}/.github"] = content(None)
    assert read(world).orgs[0].weekly_check is None


def test_epic_count_flags(world: World) -> None:
    add_job(world, 5, linked=False)
    world.epics[ORG] = []
    queue = read(world)
    assert [f.kind for f in queue.flags] == ["no operations epic"]
    assert queue.orgs[0].epic is None
    assert queue.orgs[0].weekly_check is None
    assert [r.ref.number for r in queue.rows] == [5]

    world.epics[ORG] = [epic_hit(1), epic_hit(2)]
    queue = read(world)
    assert [f.kind for f in queue.flags] == ["more than one operations epic"]
    assert queue.orgs[0].epic is None

    world.epics[ORG] = [epic_hit(1541)]
    world.children[ORG] = [child(5)]
    queue = read(world)
    assert not queue.flags
    assert queue.orgs[0].epic == EPIC


def test_epic_search_ignores_lookalikes(world: World) -> None:
    lookalike = TrustedHit(
        f"{ORG}/.github", 8, "issue", "Not an epic", "u", "OPEN", ("epic", "operations"), "b",
        Role.AGENTS,
    )  # fmt: skip
    closed = dataclasses.replace(epic_hit(9), state="CLOSED")
    world.epics[ORG] = [lookalike, closed, epic_hit(1541)]
    assert read(world).orgs[0].epic == EPIC


# --- rows ----------------------------------------------------------------------


def test_row_counts_and_state(world: World) -> None:
    add_job(
        world,
        5,
        issue=content(
            comments=[
                comment(CANCEL_COMMENT, Role.AUTOMATION, "2026-11-29T06:00:00Z", "1"),
                comment(RECOVERED_COMMENT, Role.AUTOMATION, "2026-11-30T06:00:00Z", "2"),
            ]
        ),
    )
    (row,) = read(world).rows
    assert (row.failures, row.cancels, row.recoveries, row.state) == (1, 1, 1, "recovered")
    assert row.run_url == RUN2
    assert row.first_report == datetime(2026, 11, 28, 6, tzinfo=UTC)
    assert row.latest_report == datetime(2026, 11, 30, 6, tzinfo=UTC)
    assert (row.org, row.ref, row.job) == (ORG, ref(5), "nightly")

    add_job(
        world,
        6,
        issue=content(comments=[comment(CANCEL_COMMENT, Role.AUTOMATION, "2026-11-29T06:00:00Z")]),
    )
    failing = next(r for r in read(world).rows if r.ref.number == 6)
    assert failing.state == "failing"
    assert failing.run_url == RUN2


def test_row_failing_run_url_from_body(world: World) -> None:
    add_job(world, 5)
    (row,) = read(world).rows
    assert (row.state, row.run_url, row.failures) == ("failing", RUN, 1)
    assert row.latest_report == row.first_report
    assert world.reads[-1][2]["roles"] == frozenset({Role.AUTOMATION, Role.AGENTS})


def test_row_without_a_run_link_is_not_read(world: World) -> None:
    add_job(world, 5, issue=content("ops-report: failure\n\n- job: `nightly`\n"))
    add_job(
        world,
        6,
        issue=content(
            comments=[
                comment("ops-report: recovered\n\nno link", Role.AUTOMATION, "2026-11-30T06:00:00Z")
            ]
        ),
    )
    queue = read(world)
    assert not queue.rows
    assert sorted(f.ref.number for f in flags_of(queue, "not read") if f.ref) == [5, 6]
    assert queue.orgs[0].read


def test_row_triage_from_agents_only(world: World) -> None:
    triage = "ops-triage: 2026-12-01\ncause\noutcome: close"
    add_job(
        world,
        5,
        issue=content(
            comments=[
                comment(triage, Role.AGENTS, "2026-12-01T09:00:00Z", "1"),
                comment(
                    "ops-triage: 2026-12-02\noutcome: watch",
                    Role.HUMAN,
                    "2026-12-02T09:00:00Z",
                    "2",
                ),
            ]
        ),
    )
    (row,) = read(world).rows
    assert row.triage == Triage(
        date(2026, 12, 1), datetime(2026, 12, 1, 9, tzinfo=UTC), "close", None
    )


def test_row_body_no_longer_trusted_is_untrusted(world: World) -> None:
    add_job(world, 5, issue=content(None, role=None, skipped=[skip(5, "edit", "body")]))
    queue = read(world)
    assert not queue.rows
    (flag,) = flags_of(queue, "untrusted")
    assert (flag.ref, flag.error) == (ref(5), "edit: untrusted")


def test_occurrences_searched_once_per_job(world: World) -> None:
    add_job(world, 5)
    add_job(world, 9)
    world.occurrence_hits[TITLE] = [hit(5), hit(9)]
    rows = read(world).rows
    assert [r.occurrences for r in rows] == [2, 2]
    assert sum("created:>=2026-11-03" in q for q in world.queries) == 1


def test_occurrence_failure_is_not_read_for_the_item(world: World) -> None:
    add_job(world, 5)
    world.occurrence_error[TITLE] = trust.TrustReadError("search_items", "too many")
    queue = read(world)
    assert not queue.rows
    (flag,) = flags_of(queue, "not read")
    assert flag.ref == ref(5)
    assert queue.orgs[0].read


# --- failures ------------------------------------------------------------------

_ERRORS: list[Callable[[], Exception]] = [
    lambda: github.GitHubAPIError(1, ["gh", "api"]),
    lambda: trust.TrustReadError("search_items issue", "bad page"),
    lambda: TrustedAuthorsNotConfiguredError("no trusted authors"),
    lambda: ValueError("malformed"),
    lambda: github.NoInstallationError("acme", ["vergil-project"]),
    lambda: github.AppAuthError("acme", "1", Path("/key.pem"), "the key was rejected"),
    lambda: epic_chain.ChainDriftError(EPIC, "not-native-child", "detail"),
]


def test_read_errors_names_every_class() -> None:
    for make in _ERRORS:
        assert isinstance(make(), ops_queue.READ_ERRORS)
    assert isinstance(epics.EpicRefusalError("x"), ops_queue.READ_ERRORS)


@pytest.mark.parametrize("make", _ERRORS)
def test_read_operations_org_failure_is_not_read(
    world: World, make: Callable[[], Exception]
) -> None:
    add_job(world, 5)
    world.epics[OTHER_ORG] = [epic_hit(7, OTHER_ORG)]
    world.search_errors[f"org:{OTHER_ORG} "] = make()
    queue = read(world, [ORG, OTHER_ORG])
    assert [r.ref.number for r in queue.rows] == [5]
    good, bad = queue.orgs
    assert good.read
    assert (bad.org, bad.read, bad.open_count, bad.epic) == (OTHER_ORG, False, 0, None)
    assert bad.error
    (flag,) = flags_of(queue, "not read")
    assert (flag.org, flag.ref, flag.error) == (OTHER_ORG, None, bad.error)


def test_missing_token_is_re_raised(world: World) -> None:
    world.search_errors["repo:"] = github.MissingGitHubTokenError(1, ["gh"])
    with pytest.raises(github.MissingGitHubTokenError):
        read(world)


def test_item_read_failure_keeps_org_read(world: World) -> None:
    for number in (5, 6, 7):
        add_job(world, number)
    world.issues[TOOLING, 6] = trust.TrustReadError("read_issue", "short")
    queue = read(world)
    (flag,) = flags_of(queue, "not read")
    assert flag.ref == ref(6)
    assert sorted(r.ref.number for r in queue.rows) == [5, 7]
    assert queue.orgs[0] == OrgStatus(ORG, True, None, 3, EPIC, None)


def test_open_count_sets(world: World) -> None:
    add_job(world, 5)
    add_job(world, 6, title="ops: vergil-tooling / other failing")
    add_job(world, 7, issue=trust.TrustReadError("read_issue", "x"))
    world.app_skipped[ORG] = [skip(8, *EDITED_BODY), skip(9, "issue", "body")]
    world.children[ORG].append(child(20))
    world.issues[TOOLING, 20] = content("b", role=Role.HUMAN)
    queue = read(world)
    assert queue.orgs[0].open_count == 6


def test_weekly_marker_read_failure_is_not_read(world: World) -> None:
    add_job(world, 5)
    world.epic_content[f"{ORG}/.github"] = trust.TrustReadError("read_issue", "short page")
    queue = read(world)
    (status,) = queue.orgs
    assert (status.read, status.weekly_check) == (False, None)
    assert status.error
    assert not queue.rows
    (flag,) = flags_of(queue, "not read")
    assert flag.ref is None


def test_epic_children_failure_is_not_read(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_head: IssueRef) -> list[ChildState]:
        raise ValueError("bad children")

    monkeypatch.setattr(epic_chain, "chain_child_states", fail)
    (status,) = read(world).orgs
    assert (status.read, status.error) == (False, "bad children")


def test_now_must_be_timezone_aware(world: World) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        read_operations([ORG], now=datetime(2026, 12, 3), authors=AUTHORS)  # noqa: DTZ001


def test_authors_default_to_the_loaded_configuration(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ops_queue.trusted_authors, "load_trusted_authors", lambda: AUTHORS)
    assert read_operations([ORG], now=NOW).orgs[0].read


def test_each_org_is_read_with_its_own_installation(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str | None] = []

    def spy(org: str | None) -> Any:
        import contextlib  # noqa: PLC0415

        @contextlib.contextmanager
        def manager() -> Any:
            seen.append(org)
            yield

        return manager()

    monkeypatch.setattr(github, "target_org", spy)
    world.epics[OTHER_ORG] = []
    read(world, [ORG, OTHER_ORG])
    assert seen == [ORG, OTHER_ORG]


def test_row_with_no_app_report_is_not_read(world: World) -> None:
    add_job(world, 5, issue=content("an App body with no marker"))
    queue = read(world)
    assert not queue.rows
    (flag,) = flags_of(queue, "not read")
    assert (flag.ref, flag.error) == (ref(5), "no report of the App was found")


def test_automation_comment_without_a_marker_is_not_a_report(world: World) -> None:
    add_job(
        world,
        5,
        issue=content(comments=[comment("just a note", Role.AUTOMATION, "2026-11-30T06:00:00Z")]),
    )
    (row,) = read(world).rows
    assert (row.failures, row.latest_report) == (1, row.first_report)


def test_a_time_without_a_timezone_is_not_read(world: World) -> None:
    add_job(world, 5, issue=content(created_at="2026-11-28T06:00:00"))
    queue = read(world)
    assert not queue.rows
    (flag,) = flags_of(queue, "not read")
    assert flag.ref == ref(5)
    assert "no timezone" in (flag.error or "")


@pytest.mark.parametrize("where", ["other", "occurrences", "row"])
def test_missing_token_is_re_raised_from_an_item_read(world: World, where: str) -> None:
    error = github.MissingGitHubTokenError(1, ["gh"])
    if where == "other":
        world.children[ORG].append(child(20))
        world.issues[TOOLING, 20] = error
    elif where == "occurrences":
        add_job(world, 5)
        world.occurrence_error[TITLE] = error
    else:
        add_job(world, 5, issue=error)
    with pytest.raises(github.MissingGitHubTokenError):
        read(world)
