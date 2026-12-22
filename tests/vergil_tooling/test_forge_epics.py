"""Tests for the forge epic reads (spec §7.11): membership and parentage from dependency links.

The fake forge serves the reads (:mod:`tests.vergil_tooling.forge_epic_world`).
A forge clone never asks GitHub, and a GitHub clone never asks the forge.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling import forge_epic_world
from tests.vergil_tooling.forge_epic_world import REPO_SLUG, add_task
from tests.vergil_tooling.forgejo_fake import OWNER, REPO
from tests.vergil_tooling.subissue_fake import FakeSubIssueGraph
from vergil_tooling.lib import epic_audit, epics, forge_epics, git, trust
from vergil_tooling.lib.forge_epics import ForgeEpicError
from vergil_tooling.lib.issue_ref import IssueRef
from vergil_tooling.lib.trust import TrustReadError, UntrustedContentError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from tests.vergil_tooling.forgejo_fake import ForgeFake

EPIC = IssueRef(OWNER, REPO, 1)
TASK = IssueRef(OWNER, REPO, 2)
LINE_BODY = "Coordinated release: org/repo#9\n"


@pytest.fixture
def forge(monkeypatch: pytest.MonkeyPatch) -> Iterator[ForgeFake]:
    yield from forge_epic_world.wired_forge(monkeypatch)


def ref(number: int) -> IssueRef:
    return IssueRef(OWNER, REPO, number)


def _no_forge(*_args: object, **_kwargs: object) -> object:
    raise AssertionError("a GitHub clone must not ask the forge")


# --- children ------------------------------------------------------------------------


def test_children_list_each_member_with_state_and_open_blockers(forge: ForgeFake) -> None:
    add_task(forge, 1, labels=("epic",))
    add_task(forge, 2, title="a")
    add_task(forge, 3, state="closed", title="b")
    add_task(forge, 4, title="c")
    add_task(forge, 6)
    add_task(forge, 7, state="closed")
    add_task(forge, 9)
    forge.deps[1] = [2, 3, 4]
    forge.deps[4] = [9, 7, 6]  # blockers listed out of order, one closed

    listed = forge_epics.children(EPIC)

    assert [(e.child.ref.number, e.child.state, e.child.title) for e in listed] == [
        (2, "OPEN", "a"),
        (3, "CLOSED", "b"),
        (4, "OPEN", "c"),
    ]
    assert [e.open_blockers for e in listed] == [(), (), (ref(6), ref(9))]
    assert all(isinstance(e, epic_audit.ListedChild) for e in listed)


def test_epic_and_archive_members_list_no_blockers(forge: ForgeFake) -> None:
    add_task(forge, 1, labels=("epic",))
    add_task(forge, 5, labels=("epic",))
    add_task(forge, 8, labels=("archive",))
    add_task(forge, 6)
    forge.deps[1] = [5, 8]
    forge.deps[5] = [6]  # a member's own members, not an ordering
    forge.deps[8] = [6]

    listed = forge_epics.children(EPIC)

    assert [e.open_blockers for e in listed] == [(), ()]


def test_closed_member_lists_no_blockers(forge: ForgeFake) -> None:
    add_task(forge, 1, labels=("epic",))
    add_task(forge, 3, state="closed")
    add_task(forge, 6)
    forge.deps[1] = [3]
    forge.deps[3] = [6]

    listed = forge_epics.children(EPIC)

    assert [e.open_blockers for e in listed] == [()]


def test_open_member_with_coordinated_release_line_is_refused(forge: ForgeFake) -> None:
    add_task(forge, 1, labels=("epic",))
    add_task(forge, 2, body=LINE_BODY)
    forge.deps[1] = [2]

    with pytest.raises(ForgeEpicError, match="Coordinated release"):
        forge_epics.children(EPIC)


def test_closed_member_coordinated_release_line_is_not_read(forge: ForgeFake) -> None:
    add_task(forge, 1, labels=("epic",))
    add_task(forge, 2, state="closed", body=LINE_BODY)
    forge.deps[1] = [2]

    assert [e.child.state for e in forge_epics.children(EPIC)] == ["CLOSED"]


def test_untrusted_member_body_propagates(forge: ForgeFake) -> None:
    add_task(forge, 1, labels=("epic",))
    add_task(forge, 2, author="drive-by", body="words")
    forge.deps[1] = [2]

    with pytest.raises(UntrustedContentError):
        forge_epics.children(EPIC)


def test_unreadable_body_propagates_as_a_trust_read_error(
    forge: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_task(forge, 1, labels=("epic",))
    add_task(forge, 2)
    forge.deps[1] = [2]

    def unreadable(*_args: object, **_kwargs: object) -> object:
        raise TrustReadError("issue", "the forge read failed")

    monkeypatch.setattr(trust, "read_issue", unreadable)
    with pytest.raises(TrustReadError):
        forge_epics.children(EPIC)


def test_a_forge_read_failure_of_a_member_names_it(forge: ForgeFake) -> None:
    add_task(forge, 1, labels=("epic",))
    forge.deps[1] = [2]
    forge.force("GET", "/api/v1/repos/org/repo/issues/2", 500, {"message": "boom"})

    with pytest.raises(ForgeEpicError, match=r"org/repo#1 failed"):
        forge_epics.children(EPIC)


def test_an_unknown_member_state_is_refused(forge: ForgeFake) -> None:
    add_task(forge, 1, labels=("epic",))
    add_task(forge, 2, state="merged")
    forge.deps[1] = [2]

    with pytest.raises(ForgeEpicError, match="'merged'"):
        forge_epics.children(EPIC)


def test_an_epic_with_no_members_lists_none(forge: ForgeFake) -> None:
    add_task(forge, 1, labels=("epic",))

    assert forge_epics.children(EPIC) == []


# --- task_epic -----------------------------------------------------------------------


def test_a_task_with_no_parent_has_none(forge: ForgeFake) -> None:
    add_task(forge, 2)

    assert forge_epics.task_epic(TASK) == epics.TaskEpic(
        task=TASK, epic=None, kind=epics.NO_PARENT_KIND, container=None, state="OPEN"
    )


@pytest.mark.parametrize(
    ("labels", "kind"),
    [(("epic",), "development"), (("epic", "ad-hoc"), "ad-hoc")],
)
def test_an_epic_parent_gives_its_kind(
    forge: ForgeFake, labels: tuple[str, ...], kind: str
) -> None:
    add_task(forge, 1, labels=labels)
    add_task(forge, 2)
    forge.deps[1] = [2]

    assert forge_epics.task_epic(TASK) == epics.TaskEpic(
        task=TASK, epic=EPIC, kind=kind, container=EPIC, state="OPEN"
    )


def test_an_archive_parent_is_the_archive(forge: ForgeFake) -> None:
    add_task(forge, 1, labels=("archive",))
    add_task(forge, 2, state="closed")
    forge.deps[1] = [2]

    assert forge_epics.task_epic(TASK) == epics.TaskEpic(
        task=TASK, epic=EPIC, kind=epics.ARCHIVE_KIND, container=EPIC, state="CLOSED"
    )


def test_two_parents_are_refused(forge: ForgeFake) -> None:
    add_task(forge, 1, labels=("epic",))
    add_task(forge, 10, labels=("epic",))
    add_task(forge, 2)
    forge.deps[1] = [2]
    forge.deps[10] = [2]

    with pytest.raises(ForgeEpicError, match="more than one epic or archive"):
        forge_epics.task_epic(TASK)


@pytest.mark.parametrize("label", [epics.CONTINUATION_LABEL, epics.PROXY_LABEL])
def test_a_continuation_or_proxy_parent_is_refused(forge: ForgeFake, label: str) -> None:
    add_task(forge, 1, labels=("epic", label))
    add_task(forge, 2)
    forge.deps[1] = [2]

    with pytest.raises(ForgeEpicError, match="no continuation or proxy"):
        forge_epics.task_epic(TASK)


def test_a_head_of_more_than_one_kind_is_refused(forge: ForgeFake) -> None:
    add_task(forge, 1, labels=("epic", "ad-hoc", "intake"))
    add_task(forge, 2)
    forge.deps[1] = [2]

    with pytest.raises(ForgeEpicError, match="more than one kind marker"):
        forge_epics.task_epic(TASK)


def test_a_task_that_merely_blocks_a_plain_task_has_no_parent(forge: ForgeFake) -> None:
    add_task(forge, 2)
    add_task(forge, 3)
    forge.deps[3] = [2]  # 3 is blocked by 2: a plain ordering, not a membership

    assert forge_epics.task_epic(TASK).kind == epics.NO_PARENT_KIND


def test_a_forge_read_failure_of_the_task_is_forge_epic_error(forge: ForgeFake) -> None:
    with pytest.raises(ForgeEpicError, match=r"org/repo#2 failed"):
        forge_epics.task_epic(TASK)


def test_an_unknown_task_state_is_refused(forge: ForgeFake) -> None:
    add_task(forge, 2, state="merged")

    with pytest.raises(ForgeEpicError, match="'merged'"):
        forge_epics.task_epic(TASK)


# --- issue_state ---------------------------------------------------------------------


def test_issue_state_is_open_or_closed_as_github_spells_it(forge: ForgeFake) -> None:
    add_task(forge, 2)
    add_task(forge, 3, state="closed")

    assert forge_epics.issue_state(TASK) == "OPEN"
    assert forge_epics.issue_state(ref(3)) == "CLOSED"


def test_issue_state_read_failure_is_forge_epic_error(forge: ForgeFake) -> None:
    add_task(forge, 2)
    forge.force("GET", "/api/v1/repos/org/repo/issues/2", 500, {"message": "boom"})

    with pytest.raises(ForgeEpicError, match=r"org/repo#2 failed"):
        forge_epics.issue_state(TASK)


def test_issue_state_unknown_state_is_refused(forge: ForgeFake) -> None:
    add_task(forge, 2, state="merged")

    with pytest.raises(ForgeEpicError, match="'merged'"):
        forge_epics.issue_state(TASK)


# --- resolve_epic_ref ----------------------------------------------------------------


def test_a_bare_or_qualified_ref_resolves_to_an_epic(forge: ForgeFake) -> None:
    add_task(forge, 1, labels=("epic",))

    assert forge_epics.resolve_epic_ref("#1", repo=REPO_SLUG) == EPIC
    assert forge_epics.resolve_epic_ref(f"{REPO_SLUG}#1", repo=REPO_SLUG) == EPIC


def test_a_ref_that_is_not_an_epic_is_refused(forge: ForgeFake) -> None:
    add_task(forge, 1)

    with pytest.raises(ValueError, match="is not an epic"):
        forge_epics.resolve_epic_ref("#1", repo=REPO_SLUG)


@pytest.mark.parametrize("label", [epics.CONTINUATION_LABEL, epics.PROXY_LABEL])
def test_a_continuation_or_proxy_epic_is_refused(forge: ForgeFake, label: str) -> None:
    add_task(forge, 1, labels=("epic", label))

    with pytest.raises(ForgeEpicError, match="no continuation or proxy"):
        forge_epics.resolve_epic_ref("#1", repo=REPO_SLUG)


def test_a_missing_epic_is_a_forge_epic_error(forge: ForgeFake) -> None:
    with pytest.raises(ForgeEpicError, match=r"org/repo#7 failed"):
        forge_epics.resolve_epic_ref("#7", repo=REPO_SLUG)


# --- current_repo --------------------------------------------------------------------


def test_current_repo_is_the_origin_repository(forge: ForgeFake) -> None:
    assert forge_epics.current_repo() == REPO_SLUG


def test_current_repo_with_no_forge_is_refused(
    forge: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(forge_epics.forge_access, "configured_forge_origin", lambda: None)

    with pytest.raises(ForgeEpicError, match="names no single repository"):
        forge_epics.current_repo()


def test_current_repo_of_an_unparseable_origin_is_refused(
    forge: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(git, "remote_url", lambda *_a, **_k: "https://elsewhere.example/x")

    with pytest.raises(ForgeEpicError, match="names no single repository"):
        forge_epics.current_repo()


def test_current_repo_with_no_origin_is_refused(
    forge: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_origin(*_a: object, **_k: object) -> str:
        raise subprocess.CalledProcessError(2, ["git", "remote", "get-url", "origin"])

    monkeypatch.setattr(git, "remote_url", no_origin)

    with pytest.raises(ForgeEpicError, match="names no single repository"):
        forge_epics.current_repo()


def test_on_forge_is_the_trust_layers_answer(forge: ForgeFake) -> None:
    assert forge_epics.on_forge() is True


# --- the dispatch from epics.task_epic -----------------------------------------------


def test_epics_task_epic_reads_the_forge_on_a_forge_clone(forge: ForgeFake) -> None:
    add_task(forge, 1, labels=("epic",))
    add_task(forge, 2)
    forge.deps[1] = [2]

    assert epics.task_epic(TASK) == epics.TaskEpic(
        task=TASK, epic=EPIC, kind="development", container=EPIC, state="OPEN"
    )


def test_epics_task_epic_does_not_ask_the_forge_on_a_github_clone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(trust, "on_forge", lambda: False)
    monkeypatch.setattr(forge_epics, "task_epic", _no_forge)
    graph = FakeSubIssueGraph().install(monkeypatch)
    head = IssueRef("org", ".github", 40)
    graph.add_issue(head, title="Epic: big", labels=["epic", "epic-development"])
    graph.add_issue(TASK, title="a task")
    graph.link(head, TASK)

    assert epics.task_epic(TASK).epic == head
