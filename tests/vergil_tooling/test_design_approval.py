"""Tests for ``design_approval``: the approval comment, its record, and reading approvals back."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from vergil_tooling.lib import design_approval, machine_record, non_review_items, trust
from vergil_tooling.lib.design_approval import ApprovalError, ApprovedChange
from vergil_tooling.lib.machine_record import MachineRecordError
from vergil_tooling.lib.rulings import RulingError, comments
from vergil_tooling.lib.rulings.comments import IssueComment, Stream
from vergil_tooling.lib.trusted_authors import TrustedAuthors

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

HUMAN = "h"
AGENT = "h-vergil-user"
AUTHORS = TrustedAuthors(human=(HUMAN,), agents=(AGENT,))
BASE = "a" * 40
HEAD = "b" * 40
PLAN = "epics/12-a/plan.md"
SPEC = "epics/12-a/spec.md"
OLD = "epics/12-a/old.md"

MODIFY = ApprovedChange("modify", PLAN, None, BASE, HEAD)
RENAME = ApprovedChange("rename", SPEC, OLD, BASE, HEAD)
DELETE = ApprovedChange("delete", PLAN, None, BASE, None)
ADD = ApprovedChange("add", "epics/12-b/spec.md", None, None, HEAD)


def _human_approval(
    cid: int, changes: Sequence[ApprovedChange], *, edited: bool = False
) -> IssueComment:
    body = design_approval.render_approval(changes)
    return IssueComment(cid, HUMAN, body, edited, role=trust.Role.HUMAN)


@pytest.fixture
def stream(monkeypatch: pytest.MonkeyPatch) -> Callable[[list[IssueComment]], None]:
    """Stand in for the trust layer's read of ``o/.github#12``: the given trusted comments."""

    def set_comments(found: list[IssueComment]) -> None:
        def read(repo: str, issue: int, authors: object = None, **_kw: object) -> Stream:
            assert (repo, issue) == ("o/.github", 12)
            return Stream(comments=found, all_ids=frozenset(c.id for c in found))

        monkeypatch.setattr(comments, "read_stream", read)

    return set_comments


def test_render_shows_prose_then_the_record_last() -> None:
    body = design_approval.render_approval([MODIFY, RENAME, DELETE, ADD])
    lines = body.split("\n")
    assert lines[0] == "Design-source approval"
    assert lines[1] == ""
    assert lines[2:6] == [
        f"- modify {PLAN} (base {BASE} -> head {HEAD})",
        f"- rename {OLD} to {SPEC} (base {BASE} -> head {HEAD})",
        f"- delete {PLAN} (base {BASE})",
        f"- add epics/12-b/spec.md (head {HEAD})",
    ]
    assert lines[6] == ""
    assert lines[7].startswith("<!-- vergil-record {") and lines[7].endswith("} -->")
    assert len(lines) == 8
    assert body.isascii()


def test_render_is_one_record_that_reads_back() -> None:
    body = design_approval.render_approval([MODIFY, RENAME, DELETE, ADD])
    assert machine_record.is_carrier(body, design_approval.KIND)
    assert machine_record.read_record(body, design_approval.KIND) == {
        "kind": "design-source-approval",
        "v": 1,
        "changes": [
            {"op": "modify", "path": PLAN, "base_blob": BASE, "head_blob": HEAD},
            {"op": "rename", "path": SPEC, "old_path": OLD, "base_blob": BASE, "head_blob": HEAD},
            {"op": "delete", "path": PLAN, "base_blob": BASE},
            {"op": "add", "path": "epics/12-b/spec.md", "head_blob": HEAD},
        ],
    }


def test_render_refuses_no_change() -> None:
    with pytest.raises(MachineRecordError, match="non-empty"):
        design_approval.render_approval([])


def test_approvals_read_the_human_records(stream: Callable[[list[IssueComment]], None]) -> None:
    stream([_human_approval(1, [MODIFY]), _human_approval(2, [ADD, DELETE])])
    assert design_approval.approvals("o/.github#12", authors=AUTHORS) == [MODIFY, ADD, DELETE]


def test_approvals_refuse_a_bad_epic_ref(stream: Callable[[list[IssueComment]], None]) -> None:
    stream([])
    with pytest.raises(RulingError, match="owner/repo#N"):
        design_approval.approvals("not-a-ref", authors=AUTHORS)


def test_edited_approval_is_ignored(stream: Callable[[list[IssueComment]], None]) -> None:
    stream([_human_approval(1, [MODIFY], edited=True)])
    assert design_approval.approvals("o/.github#12", authors=AUTHORS) == []


def test_agent_approval_is_ignored(stream: Callable[[list[IssueComment]], None]) -> None:
    body = design_approval.render_approval([MODIFY])
    stream([IssueComment(1, AGENT, body, False, role=trust.Role.AGENTS)])
    assert design_approval.approvals("o/.github#12", authors=AUTHORS) == []


def test_approval_by_human_login_without_human_role_is_ignored(
    stream: Callable[[list[IssueComment]], None],
) -> None:
    body = design_approval.render_approval([MODIFY])
    stream([IssueComment(1, HUMAN, body, False, role=trust.Role.AGENTS)])
    assert design_approval.approvals("o/.github#12", authors=AUTHORS) == []


def test_approval_prose_without_record_is_ignored(
    stream: Callable[[list[IssueComment]], None],
) -> None:
    # A human comment with the heading but no record on its last line, and one
    # with a record but another first line: neither is an approval.
    heading_only = f"Design-source approval\n\n- modify {PLAN} (base {BASE} -> head {HEAD})"
    other_heading = design_approval.render_approval([MODIFY]).replace(
        "Design-source approval", "A note", 1
    )
    stream(
        [
            IssueComment(1, HUMAN, heading_only, False, role=trust.Role.HUMAN),
            IssueComment(2, HUMAN, other_heading, False, role=trust.Role.HUMAN),
        ]
    )
    assert design_approval.approvals("o/.github#12", authors=AUTHORS) == []


def test_carrier_with_a_record_of_another_kind_is_ignored(
    stream: Callable[[list[IssueComment]], None],
) -> None:
    other = machine_record.render_record(
        non_review_items.KIND,
        {
            "heading": "awaiting",
            "items": [{"id": "N0.1", "tier": None, "cites": None, "recommend": None}],
        },
    )
    body = f"Design-source approval\n\nprose\n\n{other}"
    stream([IssueComment(1, HUMAN, body, False, role=trust.Role.HUMAN)])
    assert design_approval.approvals("o/.github#12", authors=AUTHORS) == []


def test_carrier_with_a_bad_record_is_an_error(
    stream: Callable[[list[IssueComment]], None],
) -> None:
    bad = design_approval.render_approval([MODIFY]).replace(
        f'"path":"{PLAN}"', '"path":"docs/x.md"'
    )
    stream([IssueComment(7, HUMAN, bad, False, role=trust.Role.HUMAN)])
    with pytest.raises(ApprovalError, match="comment 7 carries an invalid design-source-approval"):
        design_approval.approvals("o/.github#12", authors=AUTHORS)


_GOOD = {"op": "modify", "path": PLAN, "base_blob": BASE, "head_blob": HEAD}


def _payload(*changes: object) -> dict[str, Any]:
    return {"kind": design_approval.KIND, "v": 1, "changes": list(changes)}


@pytest.mark.parametrize(
    "change",
    [
        {"op": "modify", "path": PLAN, "base_blob": BASE, "head_blob": HEAD},
        {"op": "rename", "path": SPEC, "old_path": OLD, "base_blob": BASE, "head_blob": HEAD},
        {"op": "delete", "path": PLAN, "base_blob": BASE},
        {"op": "add", "path": "epics/12-b/plan.md", "head_blob": "c" * 64},
    ],
)
def test_schema_accepts_each_op_with_its_keys(change: dict[str, object]) -> None:
    machine_record.validate_payload(_payload(change))


@pytest.mark.parametrize(
    "change",
    [
        "not an object",
        {"op": "copy", "path": PLAN, "base_blob": BASE},
        {"op": 3, "path": PLAN},
        {"path": PLAN, "base_blob": BASE, "head_blob": HEAD},
        {"op": "modify", "path": PLAN, "base_blob": BASE},
        {**_GOOD, "old_path": OLD},
        {"op": "delete", "path": PLAN, "base_blob": BASE, "head_blob": HEAD},
        {"op": "add", "path": PLAN, "head_blob": HEAD, "base_blob": BASE},
        {**_GOOD, "base_blob": "A" * 40},
        {**_GOOD, "head_blob": "b" * 39},
        {**_GOOD, "head_blob": None},
        {**_GOOD, "path": "docs/plan.md"},
        {**_GOOD, "path": "epics/12-a/my plan.md"},
        {**_GOOD, "path": 12},
        {**_GOOD, "path": ""},
    ],
)
def test_schema_refuses_a_bad_change(change: object) -> None:
    with pytest.raises(MachineRecordError):
        machine_record.validate_payload(_payload(change))


@pytest.mark.parametrize("changes", [[], "modify", None])
def test_schema_refuses_no_changes(changes: object) -> None:
    with pytest.raises(MachineRecordError, match="non-empty list"):
        machine_record.validate_payload({"kind": design_approval.KIND, "v": 1, "changes": changes})


def test_schema_refuses_unknown_top_level_key() -> None:
    payload = {**_payload(_GOOD), "extra": 1}
    with pytest.raises(MachineRecordError, match="unknown keys"):
        machine_record.validate_payload(payload)
