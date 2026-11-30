"""The design-source approval: the human's record that a change to an open epic's design is approved.

A change to a published spec or plan of an open epic (see
:mod:`vergil_tooling.lib.design_guard`) needs an approval on the epic issue
before it can merge. The approval is a comment the human posts as themselves
with ``vrg-design-approval``: a first line ``Design-source approval``, one
prose line per change for people, and a ``design-source-approval`` machine
record on its last line that names each change by its exact blobs.

Only the human login's unedited comments whose first line is that heading
count. Prose is never read. A record of that carrier that fails its schema is
an :class:`ApprovalError`, never an approval.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from vergil_tooling.lib import machine_record, trust
from vergil_tooling.lib.machine_record import MachineRecordError
from vergil_tooling.lib.rulings import comments, identity

if TYPE_CHECKING:
    from collections.abc import Sequence

    from vergil_tooling.lib.trusted_authors import TrustedAuthors

Op = Literal["modify", "rename", "delete", "add"]

#: The first line of the comment that carries an approval.
HEADING = "Design-source approval"

#: The kind of the machine record an approval comment carries.
KIND = "design-source-approval"

_VERSION = 1

#: The fields each op carries, beside ``op``, and no others.
_FIELDS: dict[str, tuple[str, ...]] = {
    "modify": ("path", "base_blob", "head_blob"),
    "rename": ("path", "old_path", "base_blob", "head_blob"),
    "delete": ("path", "base_blob"),
    "add": ("path", "head_blob"),
}

_PATH_RE = re.compile(r"epics/[!-~]+")
_BLOB_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_BLOB_FIELDS = ("base_blob", "head_blob")


class ApprovalError(RuntimeError):
    """An approval comment's record is malformed, so it cannot be read as an approval."""


@dataclass(frozen=True)
class ApprovedChange:
    """One change an approval covers, by its exact blobs.

    ``old_path`` is None unless the op is a rename; ``base_blob`` is None for an
    add and ``head_blob`` for a delete. A guard change matches an approval when
    the five fields are equal.
    """

    op: Op
    path: str
    old_path: str | None
    base_blob: str | None
    head_blob: str | None


def _check_change(change: object) -> None:
    """Refuse a change that is not one op with exactly its fields, each well formed."""
    if not isinstance(change, dict):
        raise MachineRecordError("each design-source change must be a JSON object")
    op = change.get("op")
    if not isinstance(op, str) or op not in _FIELDS:
        raise MachineRecordError(f"unknown design-source change op {op!r}")
    fields = _FIELDS[op]
    expected = {"op", *fields}
    if set(change) != expected:
        raise MachineRecordError(
            f"a {op} change has keys {sorted(change)}; it must have {sorted(expected)}"
        )
    for name in fields:
        value = change[name]
        pattern = _BLOB_RE if name in _BLOB_FIELDS else _PATH_RE
        if not isinstance(value, str) or pattern.fullmatch(value) is None:
            raise MachineRecordError(f"{op} change {name} {value!r} is not a valid {name}")


def _validate_record(payload: dict[str, Any]) -> None:
    """The ``design-source-approval`` v1 schema: a non-empty list of well-formed changes."""
    machine_record.check_keys(payload, required=("changes",))
    changes = payload["changes"]
    if not isinstance(changes, list) or not changes:
        raise MachineRecordError("changes must be a non-empty list")
    for change in changes:
        _check_change(change)


def _is_carrier(body: str) -> bool:
    """Whether a comment's first line is the approval heading."""
    return body.split("\n", 1)[0] == HEADING


machine_record.register(KIND, _VERSION, _validate_record, _is_carrier)


def _prose(change: ApprovedChange) -> str:
    """The one line a change gets in the comment, for people."""
    if change.op == "rename":
        return (
            f"- rename {change.old_path} to {change.path}"
            f" (base {change.base_blob} -> head {change.head_blob})"
        )
    if change.op == "delete":
        return f"- delete {change.path} (base {change.base_blob})"
    if change.op == "add":
        return f"- add {change.path} (head {change.head_blob})"
    return f"- modify {change.path} (base {change.base_blob} -> head {change.head_blob})"


def _payload(change: ApprovedChange) -> dict[str, str]:
    """A change as its record entry: its op and exactly the fields the op carries."""
    return {"op": change.op, **{name: getattr(change, name) for name in _FIELDS[change.op]}}


def render_approval(changes: Sequence[ApprovedChange]) -> str:
    """The approval comment for *changes*: the heading, one prose line each, then the record last.

    Raises :class:`MachineRecordError` when *changes* is empty or a change is malformed.
    """
    record = machine_record.render_record(KIND, {"changes": [_payload(c) for c in changes]})
    lines = [HEADING, "", *(_prose(change) for change in changes), "", record]
    return "\n".join(lines)


def _counts(comment: comments.IssueComment, human: str) -> bool:
    """Whether a trusted comment may carry an approval: the human's, unedited, with the heading."""
    return (
        comment.author == human
        and comment.role is trust.Role.HUMAN
        and not comment.edited
        and machine_record.is_carrier(comment.body, KIND)
    )


def approvals(epic_ref: str, *, authors: TrustedAuthors) -> list[ApprovedChange]:
    """Every change the human approved on the epic *epic_ref* (``owner/repo#N``).

    Reads the trusted comments only, through the trust layer. Only the one human
    login's unedited approval comments count, and only their last-line record.
    Raises :class:`ApprovalError` for a carrier whose record fails its schema, and
    the trust layer's errors when the comments cannot be read in full.
    """
    repo, number = comments.parse_issue_ref(epic_ref)
    human = identity.human_login(authors)
    found: list[ApprovedChange] = []
    for comment in comments.read_stream(repo, number, authors).comments:
        if not _counts(comment, human):
            continue
        try:
            payload = machine_record.read_record(comment.body, KIND)
        except MachineRecordError as exc:
            msg = f"{epic_ref} comment {comment.id} carries an invalid {KIND} record: {exc}"
            raise ApprovalError(msg) from exc
        if payload is None:
            continue
        found.extend(
            ApprovedChange(
                op=change["op"],
                path=change["path"],
                old_path=change.get("old_path"),
                base_blob=change.get("base_blob"),
                head_blob=change.get("head_blob"),
            )
            for change in payload["changes"]
        )
    return found
