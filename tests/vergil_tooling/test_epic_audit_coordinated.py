"""Tests for the coordinated release rules of vergil_tooling.lib.epic_audit.

Runnability, windows and drift.

Epic vergil-project/.github#1818, spec §5.4 and plan Task 8. A scenario is an
epic's children, each with its operational kind, its ``Coordinated release:``
line, its ``Blocked-by:`` refs and its state. The listing, the labels, the body
reads and the issue states are stubbed at GitHub's boundary; the coordinated
rules, the group finder, the relay and the ownership refs are the library's own,
read from a local origin per repo (see :mod:`repo_owner_stubs`), with GitHub's
answers from :mod:`reported_stubs`.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling import reported_stubs as stubs
from tests.vergil_tooling.repo_owner_stubs import make_origins, make_run, record
from vergil_tooling.bin import vrg_finalize_pr
from vergil_tooling.lib import develop_clone, epic_audit, epics, github, issue_body, proxies, trust
from vergil_tooling.lib.pr_workflow import reported, submission
from vergil_tooling.lib.pr_workflow.local_transport import LocalFileTransport
from vergil_tooling.lib.pr_workflow.state import WorkflowState
from vergil_tooling.lib.ref_store import transport
from vergil_tooling.lib.repo_owner import refs as owner_refs
from vergil_tooling.lib.repo_owner.model import OwnerReadError

if TYPE_CHECKING:
    from pathlib import Path

    from tests.vergil_tooling.release_lock_stubs import Origin

COORD_KIND = "coordinated-release"
EPIC = epics.IssueRef("org", ".github", 1000)
COORD = "org/.github#900"  # the coordinated release task, filed in the primary epic's home
OTHER_COORD = "org/.github#901"
A = "org/tooling#10"  # the members of COORD, in two repos
B = "org/other#20"
X = "org/tooling#30"  # a task in no group of COORD
TOOLING = "org/tooling"
OTHER = "org/other"


@dataclass
class _Task:
    """One child of the scenario epic."""

    kind: str | None = None  # the operational kind, if any
    line: str | None = None  # the task its ``Coordinated release:`` line names
    blockers: tuple[str, ...] = ()  # its ``Blocked-by:`` refs
    state: str = "OPEN"
    untrusted: bool = False  # its body is not trusted


@dataclass
class _Scenario:
    """The scenario's epic children, the origins its repos read from, and GitHub's answers."""

    tasks: dict[str, _Task] = field(default_factory=dict)
    origins: dict[str, Origin] = field(default_factory=dict)
    github: stubs.GitHubAnswers = field(default_factory=stubs.GitHubAnswers)


def _ref(slug: str) -> epics.IssueRef:
    return epics.parse_issue_ref(slug, default_repo="")


@pytest.fixture
def scenario(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Scenario:
    """Stub the epic's listing, labels, blockers, states and bodies from ``tasks``.

    A test fills ``tasks`` before it reads a status. Each repo of the scenario has a
    local origin, and GitHub's answers are routed.
    """
    found = _Scenario()
    found.origins = make_origins(tmp_path, monkeypatch, [TOOLING, OTHER])
    found.github = stubs.install_github(monkeypatch)
    monkeypatch.setattr(github, "target_org", lambda _org: contextlib.nullcontext())
    monkeypatch.setattr(proxies, "proxies_of", lambda _epic: ())

    def children() -> list[epics.ChildState]:
        return [
            epics.ChildState(_ref(slug), task.state, native_blockers=())
            for slug, task in found.tasks.items()
        ]

    def child_states_with_blockers(
        _epic: epics.IssueRef, *, wanted: object = None, checked: object = None
    ) -> list[epics.ChildState]:
        return children()

    def kind_of(ref: epics.IssueRef) -> str | None:
        task = found.tasks.get(ref.slug)
        return None if task is None else task.kind

    def blockers_of(ref: epics.IssueRef) -> list[epics.IssueRef]:
        task = found.tasks.get(ref.slug)
        return [] if task is None else [_ref(slug) for slug in task.blockers]

    def issue_state(ref: epics.IssueRef) -> str:
        task = found.tasks.get(ref.slug)
        return "OPEN" if task is None else task.state

    def read_body(owner: str, repo: str, number: int, *, authors: object = None) -> str:
        task = found.tasks.get(f"{owner}/{repo}#{number}")
        if task is None:
            return ""
        if task.untrusted:
            item = trust.Skipped(f"{owner}/{repo}", number, "issue", None, "", "body", "untrusted")
            raise trust.UntrustedContentError(item, "the body's author holds no role")
        return "" if task.line is None else f"Coordinated release: {task.line}\n"

    monkeypatch.setattr(epics, "child_states_with_blockers", child_states_with_blockers)
    monkeypatch.setattr(epics, "operational_kind", kind_of)
    monkeypatch.setattr(epics, "blockers_of", blockers_of)
    monkeypatch.setattr(epics, "_issue_state", issue_state)
    monkeypatch.setattr(epic_audit, "epic_children", lambda _epic: children())
    monkeypatch.setattr(issue_body, "read_body", read_body)
    return found


def _set_ready(*slugs: str) -> None:
    """Write a ready relay for each task of *slugs*, in its repo, on a branch of its own."""
    for slug in slugs:
        repo, number = slug.rsplit("#", 1)
        stubs.write_relay(repo, stubs.relay_ref(f"feature/{number}-x"), stubs.relay_state([slug]))


def _coord(*, blockers: tuple[str, ...] = ()) -> dict[str, _Task]:
    """The coordinated release task (blocked by *blockers*) and its members A and B, naming it."""
    coord = _Task(kind=COORD_KIND, blockers=blockers)
    return {COORD: coord, A: _Task(line=COORD), B: _Task(line=COORD)}


def _status() -> epic_audit.OperationalStatus:
    return epic_audit.operational_status(EPIC, stops=trust.BatchStops())


def _children_status() -> epic_audit.ChildStatus:
    return epic_audit.child_status(EPIC, stops=trust.BatchStops())


def test_coordinated_task_blocked_until_all_members_reported(scenario: _Scenario) -> None:
    scenario.tasks.update(_coord())
    _set_ready(A)  # B is not reported
    status = _status()
    assert status.blocked == (_ref(COORD),)
    assert status.runnable == ()
    assert status.by_kind == {_ref(COORD): COORD_KIND}


def test_coordinated_task_runnable_when_members_reported(scenario: _Scenario) -> None:
    scenario.tasks.update(_coord())
    _set_ready(A, B)
    status = _status()
    assert status.runnable == (_ref(COORD),)
    assert status.blocked == ()
    assert status.in_window == ()


def test_coordinated_task_waits_on_outside_blocker(scenario: _Scenario) -> None:
    scenario.tasks.update(_coord(blockers=(X,)))
    scenario.tasks[X] = _Task()
    _set_ready(A, B)
    assert _status().blocked == (_ref(COORD),)
    scenario.tasks[X] = _Task(state="CLOSED")
    assert _status().runnable == (_ref(COORD),)


def test_coordinated_task_with_no_members_runnable_on_outside_blockers(
    scenario: _Scenario,
) -> None:
    # No task names COORD, so its group has no members: only its outside blockers hold it.
    scenario.tasks[COORD] = _Task(kind=COORD_KIND, blockers=(X,))
    scenario.tasks[X] = _Task()
    status = _status()
    assert status.blocked == (_ref(COORD),)
    assert status.runnable == ()
    assert status.in_window == ()
    scenario.tasks[X] = _Task(state="CLOSED")
    status = _status()
    assert status.runnable == (_ref(COORD),)
    assert status.blocked == ()
    assert status.in_window == ()


def test_same_group_blocker_met_at_report_ready(scenario: _Scenario) -> None:
    # B is blocked by A, a member of the same group: A reported ready meets it.
    scenario.tasks.update(_coord())
    scenario.tasks[B] = _Task(line=COORD, blockers=(A,))
    _set_ready(A)
    assert _ref(B) in _children_status().runnable


def test_other_group_blocker_still_needs_close(scenario: _Scenario) -> None:
    # A is blocked by X, a task in no group of COORD: X reported ready is not enough.
    scenario.tasks.update(_coord())
    scenario.tasks[A] = _Task(line=COORD, blockers=(X,))
    scenario.tasks[X] = _Task(line=OTHER_COORD)
    _set_ready(X, B)
    assert _ref(A) in _children_status().blocked
    scenario.tasks[X] = _Task(line=OTHER_COORD, state="CLOSED")
    assert _ref(A) in _children_status().runnable


def test_self_block_reported_and_stopped(scenario: _Scenario) -> None:
    # The coordinated task is blocked by its own member A: a drift finding, never runnable.
    scenario.tasks.update(_coord(blockers=(A,)))
    _set_ready(A, B)
    status = _status()
    assert status.stopped == (_ref(COORD),)
    assert status.self_blocks == ((_ref(COORD), _ref(A)),)
    assert status.runnable == ()
    assert status.blocked == ()


def test_coordinated_task_not_blocked_after_member_submitted(scenario: _Scenario) -> None:
    # No relay for either member: each is submitted, an open PR closing it.
    scenario.tasks.update(_coord())
    scenario.github.prs[TOOLING] = [[stubs.open_pr(77, repo=TOOLING, closes=(10,))]]
    scenario.github.prs[OTHER] = [[stubs.open_pr(88, repo=OTHER, closes=(20,))]]
    assert _status().runnable == (_ref(COORD),)


def test_coordinated_task_in_window_while_owned(scenario: _Scenario, tmp_path: Path) -> None:
    # No member is reported, but the task owns the group's repos: in its window, runnable.
    scenario.tasks.update(_coord(blockers=(X,)))
    scenario.tasks[X] = _Task()
    group = (OTHER, TOOLING)
    owner = record(group, make_run(tmp_path, "t1"), task=COORD, epic="org/.github#1000")
    for repo in group:
        assert owner_refs.take_owner(repo, owner) is not None
    status = _status()
    assert status.runnable == (_ref(COORD),)
    assert status.in_window == (_ref(COORD),)
    assert status.blocked == ()


def test_coordinated_task_held_for_another_task_is_not_in_window(
    scenario: _Scenario, tmp_path: Path
) -> None:
    scenario.tasks.update(_coord())
    owner = record((OTHER, TOOLING), make_run(tmp_path, "t2"), task=OTHER_COORD)
    assert owner_refs.take_owner(TOOLING, owner) is not None
    status = _status()
    assert status.in_window == ()
    assert status.blocked == (_ref(COORD),)


def test_coordinated_task_unreadable_owner_raises(scenario: _Scenario) -> None:
    # An ownership ref that is present but unreadable is held: the window cannot be told,
    # so the task is never read as not owned.
    scenario.tasks.update(_coord())
    with transport.scratch(TOOLING, RuntimeError, origin=develop_clone.clone_url(TOOLING)) as where:
        sha = transport.build(
            where, "not json", owner_refs.OWNER_FILE, "vergil: repo owner", write_error=RuntimeError
        )
        transport.write_ref(
            where,
            owner_refs.OWNER_REF,
            new=sha,
            expected=None,
            read_error=RuntimeError,
            write_error=RuntimeError,
        )
    with pytest.raises(OwnerReadError, match="cannot be read"):
        _status()


def test_same_group_blocker_met_once_submitted(scenario: _Scenario) -> None:
    # B is blocked by A, which has no relay: A is submitted (an open PR closes it), so B is met.
    scenario.tasks.update(_coord())
    scenario.tasks[B] = _Task(line=COORD, blockers=(A,))
    scenario.github.prs[TOOLING] = [[stubs.open_pr(77, repo=TOOLING, closes=(10,))]]
    assert _ref(B) in _children_status().runnable


def test_member_met_after_relay_ref_deleted(
    scenario: _Scenario, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A member submitted through the real write paths is met after finalize deletes its relay.

    ``record_submission`` marks the local state submitted, and ``_delete_relay_ref``
    (what ``vrg-finalize-pr`` runs) deletes the relay ref. The open PR still closes
    the member, so it stays met with its relay gone.
    """
    scenario.tasks.update(_coord())
    _set_ready(A, B)
    branch = "feature/10-x"
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    LocalFileTransport(worktree, base="origin/develop").write(
        WorkflowState(
            issue=A,
            branch=branch,
            base="origin/develop",
            status="ready",
            created_at="2026-11-01T00:00:00Z",
            updated_at="2026-11-01T00:00:00Z",
            git={"head_sha": "b" * 40},
            pr_metadata={"title": "t", "summary": "s"},
        )
    )
    submission.record_submission(worktree, pr_url=f"https://github.com/{TOOLING}/pull/77")
    scenario.github.prs[TOOLING] = [[stubs.open_pr(77, repo=TOOLING, closes=(10,))]]
    # Finalize runs in a clone of the repo, whose origin is the repo's local origin.
    clone = tmp_path / "clone"
    subprocess.run(  # noqa: S603
        ("git", "clone", "--quiet", str(scenario.origins[TOOLING].path), str(clone)),  # noqa: S607
        check=True,
    )
    monkeypatch.chdir(clone)
    vrg_finalize_pr._delete_relay_ref(branch, dry_run=False)
    assert reported.reported_ready(TOOLING, A) is None
    assert _status().runnable == (_ref(COORD),)


def test_audit_json_coordinated_release_field(scenario: _Scenario) -> None:
    scenario.tasks.update(_coord())
    scenario.tasks[X] = _Task()
    listed = epic_audit.epic_children_with_blockers(EPIC)
    payload = json.loads(epic_audit.render_epic_children(EPIC, listed, containers=1))
    lines = {f"{c['repo']}#{c['number']}": c["coordinated_release"] for c in payload["children"]}
    assert lines == {
        "org/.github#900": None,
        "org/other#20": COORD,
        "org/tooling#10": COORD,
        "org/tooling#30": None,
    }


def test_audit_json_untrusted_line_is_error_not_null(scenario: _Scenario) -> None:
    scenario.tasks.update(_coord())
    scenario.tasks[A] = _Task(line=COORD, untrusted=True)
    with pytest.raises(trust.UntrustedContentError):
        epic_audit.epic_children_with_blockers(EPIC)


def test_render_operational_names_the_window_and_the_self_block() -> None:
    status = epic_audit.OperationalStatus(
        epic=EPIC,
        runnable=(_ref(COORD),),
        blocked=(),
        by_kind={_ref(COORD): COORD_KIND},
        stopped=(_ref(OTHER_COORD),),
        in_window=(_ref(COORD),),
        self_blocks=((_ref(OTHER_COORD), _ref(A)),),
    )
    text = "\n".join(epic_audit.render_pending_operational([status]))
    assert f"{COORD} ({COORD_KIND}, in-window)" in text
    assert f"coordinated-self-block: {OTHER_COORD} is blocked by its group's {A}" in text
