"""Tests for the coordinated-release submit guard: a member's PR ships only while its task owns it.

The guard reads each closed issue's ``Coordinated release:`` line (stubbed here at
:func:`coordinated_release.line_of`, so the real line parse runs) and the repo's ownership
(stubbed at :func:`owner_refs.read_owner`, with real :class:`OwnerState` and :class:`OwnerRecord`
values).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest

from vergil_tooling.lib import coordinated_release, github, trust
from vergil_tooling.lib.coordinated_guard import OutsideWindowError, check
from vergil_tooling.lib.repo_owner import refs as owner_refs
from vergil_tooling.lib.repo_owner.model import OwnerReadError, OwnerRecord, RunIdentity
from vergil_tooling.lib.repo_owner.refs import OwnerState

if TYPE_CHECKING:
    from collections.abc import Iterator

REPO = "o/r"
TASK = "o/r#100"
OTHER_TASK = "o/r#200"
MEMBER = "o/r#1"
MEMBER_2 = "o/r#9"
STANDALONE = "o/r#5"
UNOWNED = OwnerState(sha=None, record=None, error="")


def _line(task: str) -> str:
    return f"Coordinated release: {task}"


def _held_by(task: str) -> OwnerState:
    """A repo held and readable, its record naming *task*."""
    record = OwnerRecord(
        epic="o/r#1818",
        task=task,
        group=("o/r",),
        run=RunIdentity(identity="human", host="host-a", run_dir="/runs/one", token="t1"),
        taken_at="2026-11-29T10:00:00Z",
    )
    return OwnerState(sha="a" * 40, record=record, error="")


@dataclass
class _Owner:
    """The repo's ownership as the guard reads it; every read is recorded."""

    state: OwnerState = UNOWNED
    error: Exception | None = None
    calls: list[str] = field(default_factory=list)

    def read_owner(self, repo: str) -> OwnerState:
        self.calls.append(repo)
        if self.error is not None:
            raise self.error
        return self.state


@pytest.fixture
def lines(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Each issue's ``Coordinated release:`` line; an issue with no entry has no line."""
    table: dict[str, str] = {}

    def line_of(ref: str) -> str | None:
        return table.get(ref)

    monkeypatch.setattr(coordinated_release, "line_of", line_of)
    return table


@pytest.fixture
def owner(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Owner]:
    fake = _Owner()
    monkeypatch.setattr(owner_refs, "read_owner", fake.read_owner)
    yield fake


def test_single_coordinated_task_refused_unowned(lines: dict[str, str], owner: _Owner) -> None:
    lines[MEMBER] = _line(TASK)
    owner.state = UNOWNED

    with pytest.raises(OutsideWindowError) as info:
        check(REPO, [MEMBER])

    msg = str(info.value)
    assert f"{MEMBER} (coordinated release task {TASK})" in msg
    assert "it is unowned" in msg
    assert owner.calls == [REPO]


def test_batch_with_one_coordinated_member_refused_unowned(
    lines: dict[str, str], owner: _Owner
) -> None:
    lines[MEMBER] = _line(TASK)
    owner.state = UNOWNED

    with pytest.raises(OutsideWindowError) as info:
        check(REPO, [STANDALONE, MEMBER, "o/r#7"])

    msg = str(info.value)
    assert f"{MEMBER} (coordinated release task {TASK})" in msg
    assert STANDALONE not in msg
    assert "it is unowned" in msg


def test_submit_allowed_when_owned_by_named_task(lines: dict[str, str], owner: _Owner) -> None:
    lines[MEMBER] = _line(TASK)
    owner.state = _held_by(TASK)

    check(REPO, [MEMBER])

    assert owner.calls == [REPO]


def test_owner_task_is_compared_casefolded(lines: dict[str, str], owner: _Owner) -> None:
    # Two members naming the one task in two spellings are one task; the owner matches it.
    lines[MEMBER] = _line("o/r#100")
    lines[MEMBER_2] = _line("O/R#100")
    owner.state = _held_by("O/R#100")

    check(REPO, [MEMBER, MEMBER_2])

    assert owner.calls == [REPO]


def test_owned_by_other_task_refused(lines: dict[str, str], owner: _Owner) -> None:
    lines[MEMBER] = _line(TASK)
    owner.state = _held_by(OTHER_TASK)

    with pytest.raises(OutsideWindowError) as info:
        check(REPO, [MEMBER])

    msg = str(info.value)
    assert f"{MEMBER} (coordinated release task {TASK})" in msg
    assert f"it is owned by {OTHER_TASK}" in msg


def test_guard_refuses_on_unreadable_owner(lines: dict[str, str], owner: _Owner) -> None:
    lines[MEMBER] = _line(TASK)
    owner.state = OwnerState(
        sha="b" * 40,
        record=None,
        error="refs/vergil/repo-owner is unreadable: bad json",
    )

    with pytest.raises(OutsideWindowError) as info:
        check(REPO, [MEMBER])

    assert "its ownership is unreadable (refs/vergil/repo-owner is unreadable: bad json)" in str(
        info.value
    )


def test_owner_read_error_refused(lines: dict[str, str], owner: _Owner) -> None:
    lines[MEMBER] = _line(TASK)
    read_error = OwnerReadError("the ownership ref could not be fetched")
    owner.error = read_error

    with pytest.raises(OutsideWindowError) as info:
        check(REPO, [MEMBER])

    assert "its ownership cannot be read (the ownership ref could not be fetched)" in str(
        info.value
    )
    assert info.value.__cause__ is read_error


def test_members_naming_two_tasks_refused(lines: dict[str, str], owner: _Owner) -> None:
    lines[MEMBER] = _line(TASK)
    lines[MEMBER_2] = _line(OTHER_TASK)
    owner.state = UNOWNED

    with pytest.raises(OutsideWindowError) as info:
        check(REPO, [MEMBER, MEMBER_2])

    msg = str(info.value)
    for text in (MEMBER, TASK, MEMBER_2, OTHER_TASK, "different tasks", "it is unowned"):
        assert text in msg
    assert owner.calls == [REPO]


def test_two_tasks_refusal_names_owner_held_by_a_member_task(
    lines: dict[str, str], owner: _Owner
) -> None:
    lines[MEMBER] = _line(TASK)
    lines[MEMBER_2] = _line(OTHER_TASK)
    owner.state = _held_by(TASK)

    with pytest.raises(OutsideWindowError) as info:
        check(REPO, [MEMBER, MEMBER_2])

    msg = str(info.value)
    assert "different tasks" in msg
    assert f"it is owned by {TASK}" in msg
    assert owner.calls == [REPO]


def test_two_tasks_refusal_names_unreadable_owner_read_error(
    lines: dict[str, str], owner: _Owner
) -> None:
    lines[MEMBER] = _line(TASK)
    lines[MEMBER_2] = _line(OTHER_TASK)
    read_error = OwnerReadError("the ownership ref could not be fetched")
    owner.error = read_error

    with pytest.raises(OutsideWindowError) as info:
        check(REPO, [MEMBER, MEMBER_2])

    msg = str(info.value)
    assert "different tasks" in msg
    assert "its ownership cannot be read (the ownership ref could not be fetched)" in msg
    assert info.value.__cause__ is read_error


def test_no_coordinated_member_unchanged(lines: dict[str, str], owner: _Owner) -> None:
    # An ordinary PR: no issue carries a line, so ownership is never read.
    check(REPO, [STANDALONE, "o/r#7"])
    check(REPO, [])

    assert owner.calls == []


def _skipped() -> trust.Skipped:
    return trust.Skipped(
        repo="o/r",
        number=1,
        kind="issue",
        login="someone",
        at="",
        field="body",
        cause=trust.UNTRUSTED,
    )


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(
            trust.TrustReadError("issue_body.read_body o/r#1", "the body is not text"),
            id="trust-read",
        ),
        pytest.param(
            trust.UntrustedContentError(_skipped(), "the body's author holds no role"),
            id="untrusted",
        ),
        pytest.param(
            coordinated_release.GroupError("o/r#1 has 2 'Coordinated release:' lines"),
            id="malformed-line",
        ),
        pytest.param(
            github.GitHubAPIError(1, ["gh", "api"], "", "HTTP 502: Bad Gateway"),
            id="api",
        ),
    ],
)
def test_line_read_failure_propagates_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch, owner: _Owner, failure: Exception
) -> None:
    def line_of(ref: str) -> str | None:
        raise failure

    monkeypatch.setattr(coordinated_release, "line_of", line_of)

    with pytest.raises(type(failure)) as info:
        check(REPO, [MEMBER])

    assert info.value is failure
    assert owner.calls == []
