"""Deterministic Claude Code session naming and label validation.

Pure logic: a session is named by what it is for (its label) and where it runs
(its workspace, and optionally a named instance). No I/O lives here, so every
rule is unit-testable.

Naming scheme::

    <label>:<workspace-relative-path>[:<instance>]

The colon delimiter is unambiguous: colons appear in neither labels nor workspace
paths, even though dashes and slashes are common inside both fields.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Iterable

    from vergil_tooling.lib.session_store import SessionInfo


def make_label_name(label: str, workspace: str, instance: str | None = None) -> str:
    """Compose a purpose-named session name ``<label>:<workspace>[:<instance>]``.

    The name drops identity entirely — a session is named by *what it is for*
    (its ``label``) scoped to *where it runs* (its ``workspace`` path), joined by
    an unambiguous colon delimiter. ``label`` is a
    clean slug (validated by :func:`validate_label`); ``workspace`` is the
    workspace-relative path, e.g. ``vergil-project/vergil-tooling``.

    ``instance`` is the named VM instance (``vrg-vm session --name``), appended as
    a third field so a session's title says *which* instance it runs on (e.g.
    ``…:cloud`` vs ``…:local``). The default (unnamed) instance adds no field, so
    its names are unchanged (#3066).
    """
    if instance is None:
        return f"{label}:{workspace}"
    return f"{label}:{workspace}:{instance}"


def validate_instance(instance: str) -> None:
    """Validate a named-instance session-name field, raising :class:`ValueError`.

    The instance becomes the third ``:``-delimited field of a session name, so a
    ``:`` would break the delimiter and whitespace or an empty value is never a
    valid name. Both fail loud — the name cannot be formed.
    """
    if not instance or not instance.strip():
        msg = "instance must not be empty"
        raise ValueError(msg)
    if ":" in instance:
        msg = "instance must not contain ':' (the session-name delimiter)"
        raise ValueError(msg)
    if any(ch.isspace() for ch in instance):
        msg = "instance must not contain whitespace"
        raise ValueError(msg)


#: The retention class of a session label: ``archived`` labels name an epic
#: issue and are checked against GitHub before launch; ``temporary`` labels are
#: disposable scratch sessions; ``reused`` labels name standing sessions that
#: are kept and reattached.
LabelClass = Literal["archived", "temporary", "reused"]


@dataclass(frozen=True)
class LabelSpec:
    """One session label in the closed table: its retention class, its kind and its issue.

    ``number`` is the epic issue an ``archived`` label names (``epic-create-<M>``
    or ``epic-implement-<N>``); it is ``None`` for every other label.
    """

    label: str
    cls: LabelClass
    kind: Literal["epic-create", "epic-implement", "adhoc", "reused"]
    number: int | None


_EPIC_CREATE_RE = re.compile(r"epic-create-([0-9]+)(-[a-z0-9-]+)?")
_EPIC_IMPLEMENT_RE = re.compile(r"epic-implement-([0-9]+)(-[a-z0-9-]+)?")
_ADHOC_RE = re.compile(r"adhoc-[a-z0-9-]+")
_REUSED_LABELS = frozenset(
    {
        "epic-review-intake",
        "epic-review-planning",
        "epic-review-deferred",
        "epic-review-operations",
        "hoshin-kanri",
    }
)


def classify_label(label: str) -> LabelSpec | None:
    """The table row *label* names, or ``None`` when it is outside the table.

    Matched in order: ``epic-implement-adhoc`` is reused (it is not an archived
    ``epic-implement-<N>``); ``epic-create-<M>[-slug]`` and ``epic-implement-<N>[-slug]``
    are archived and carry their issue number; ``adhoc-<slug>`` is temporary; and
    the five standing labels are reused. Every other label, including
    ``epic-create-x`` and ``epic-implement-x``, is ``None``.
    """
    if label == "epic-implement-adhoc":
        return LabelSpec(label, "reused", "reused", None)
    match = _EPIC_CREATE_RE.fullmatch(label)
    if match is not None:
        return LabelSpec(label, "archived", "epic-create", int(match.group(1)))
    match = _EPIC_IMPLEMENT_RE.fullmatch(label)
    if match is not None:
        return LabelSpec(label, "archived", "epic-implement", int(match.group(1)))
    if _ADHOC_RE.fullmatch(label) is not None:
        return LabelSpec(label, "temporary", "adhoc", None)
    if label in _REUSED_LABELS:
        return LabelSpec(label, "reused", "reused", None)
    return None


def validate_label(label: str) -> LabelSpec:
    """Validate a session ``label`` against the closed table, returning its :class:`LabelSpec`.

    The label must be a clean slug first: a ``:`` would break the
    ``label:workspace`` delimiter, and whitespace or an empty/blank label is never
    a valid name. Then it must be a row of the session label table (see
    :func:`classify_label`). Every refusal raises :class:`ValueError`, so the
    caller fails loud before anything is read or launched.
    """
    if not label or not label.strip():
        msg = "label must not be empty"
        raise ValueError(msg)
    if ":" in label:
        msg = "label must not contain ':' (the label:workspace delimiter)"
        raise ValueError(msg)
    if any(ch.isspace() for ch in label):
        msg = "label must not contain whitespace"
        raise ValueError(msg)
    spec = classify_label(label)
    if spec is None:
        msg = (
            f"label {label!r} is not in the session label table: use epic-create-<M>, "
            "epic-implement-<N>, epic-implement-adhoc, adhoc-<slug>, epic-review-intake, "
            "epic-review-planning, epic-review-deferred, epic-review-operations or hoshin-kanri"
        )
        raise ValueError(msg)
    return spec


def parse_session_name(name: str) -> tuple[str, str, str | None] | None:
    """Split a ``label:workspace[:instance]`` session name into ``(label, workspace, instance)``.

    Returns ``None`` for a name with other than two or three fields, or with an
    empty field. This only splits the name; whether the label is in the table is
    decided by :func:`classify_label`.
    """
    fields = name.split(":")
    if len(fields) not in (2, 3) or not all(fields):
        return None
    instance = fields[2] if len(fields) == 3 else None  # noqa: PLR2004
    return fields[0], fields[1], instance


@dataclass(frozen=True)
class Create:
    """Create a new named session."""

    name: str


@dataclass(frozen=True)
class NameGroup:
    """The sessions one list row stands for: the newest of a name and how many older copies.

    ``name`` is ``""`` for an unnamed live-or-idle session, which is listed on its
    own row with ``earlier`` 0.
    """

    name: str
    newest: SessionInfo
    earlier: int


def _recency_key(row: SessionInfo) -> tuple[bool, bool, float]:
    """Sort key for "newest": a live session first, then the latest ``last_active``.

    An unknown age sorts oldest among sessions of the same liveness.
    """
    return (row.active, row.last_active is not None, row.last_active or 0.0)


def group_by_name(rows: Iterable[SessionInfo]) -> list[NameGroup]:
    """Collapse ``rows`` to one :class:`NameGroup` per name, most recent group first.

    Each name's newest session is the live one if any, else the latest by
    ``last_active``. ``earlier`` counts the other sessions that share the name.
    A session with no name is never grouped: it is one group of its own.
    """
    by_name: dict[str, list[SessionInfo]] = {}
    groups: list[NameGroup] = []
    for row in rows:
        if row.name is None:
            groups.append(NameGroup("", row, 0))
        else:
            by_name.setdefault(row.name, []).append(row)
    for name, members in by_name.items():
        groups.append(NameGroup(name, max(members, key=_recency_key), len(members) - 1))
    groups.sort(key=lambda group: (_recency_key(group.newest), group.name), reverse=True)
    return groups


def format_age(last_active: float | None, now: float) -> str:
    """A session's idle age for a list: ``unknown``, ``<n>h`` under a day, else ``<n>d``."""
    if last_active is None:
        return "unknown"
    days = (now - last_active) / 86400.0
    if days < 1:
        return f"{int(days * 24)}h"
    return f"{int(days)}d"
