"""The delivery table of a plan, and the task graph drawn from it (spec 7.2, 7.2.1).

A plan's ``## Delivery`` section has a first table with one row per task.
:func:`parse` reads that table and refuses any break of the fixed format,
naming the rule broken and the 1-based line it is on. :func:`render_graph`
draws the rows as a Mermaid flowchart, and :func:`apply_graph` writes that
flowchart directly after the table, between the ``vrg-diagram:task-graph``
markers.

A table that breaks the format yields no graph at all, never a partial one.
Line 0 is the one error with no line: a plan with no ``## Delivery`` heading.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

HEADING = "## Delivery"
HEADER_LINE = "| Task | Repo | Kind | What | Group | Blocked by |"
START_MARKER = "<!-- vrg-diagram:task-graph -->"
END_MARKER = "<!-- /vrg-diagram:task-graph -->"
EXTERNAL_CLASS = "external"
EXTERNAL_STYLE = "fill:#f2f2f2,stroke:#666666,stroke-dasharray:4 2"

_PLAN_ID = re.compile(r"[A-Z]?[0-9]+[a-z]?")
_KEYWORD_IDS = frozenset({"doc-review", "retrospective"})
_FULL_REF = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+#[0-9]+")
_REPO = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
_RANGE = re.compile(r"[A-Z]?[0-9]+[a-z]?\s*[–-]\s*[A-Z]?[0-9]+[a-z]?")
_SEPARATOR_CELL = re.compile(r":?-+:?")
_SECTION_BREAK = re.compile(r"#{1,2}\s")
_UNSAFE_IN_NODE_ID = re.compile(r"[^A-Za-z0-9]")


@dataclass(frozen=True)
class Row:
    """One task of the delivery table. ``blocked_by`` is empty for ``-``."""

    task: str
    repo: str
    kind: str
    what: str
    group: str
    blocked_by: tuple[str, ...]


class DeliveryTableError(Exception):
    """A plan's delivery table breaks the format.

    ``rule`` says which rule was broken; ``line`` is the 1-based line it is on,
    or 0 for a plan with no ``## Delivery`` heading.
    """

    def __init__(self, rule: str, line: int) -> None:
        super().__init__(f"line {line}: {rule}")
        self.rule = rule
        self.line = line


@dataclass(frozen=True)
class _Plan:
    rows: list[Row]
    table_end: int  # 0-based index of the table's last line
    block: tuple[int, int] | None  # 0-based indices of the start and end markers


def parse(text: str) -> list[Row]:
    """Return the rows of the plan's delivery table, or raise on any format break."""
    return _scan(text).rows


def render_graph(rows: list[Row]) -> str:
    """Return the Mermaid ``flowchart TD`` of *rows*, fenced, without the markers.

    Each task is a node labelled with its ID as written and its repo. Each
    blocker outside the table is one node of its own, labelled with its full
    ref and given the ``external`` class. There is one edge per distinct
    blocker, from the blocker to the task it blocks.
    """
    taken: set[str] = set()
    node_ids: dict[str, str] = {}
    nodes: list[str] = []
    for row in rows:
        node_ids[row.task] = _mermaid_id(row.task, taken)
        nodes.append(f'    {node_ids[row.task]}["{row.task}<br/>{row.repo}"]')

    externals: list[str] = []
    for row in rows:
        for blocker in row.blocked_by:
            if blocker not in node_ids:
                node_ids[blocker] = _mermaid_id(blocker, taken)
                externals.append(blocker)
    nodes.extend(f'    {node_ids[ref]}["{ref}"]' for ref in externals)

    edges = dict.fromkeys(
        (node_ids[blocker], node_ids[row.task]) for row in rows for blocker in row.blocked_by
    )
    body = ["flowchart TD", *nodes, *(f"    {src} --> {dst}" for src, dst in edges)]
    if externals:
        ext_ids = ",".join(node_ids[ref] for ref in externals)
        body.append(f"    classDef {EXTERNAL_CLASS} {EXTERNAL_STYLE}")
        body.append(f"    class {ext_ids} {EXTERNAL_CLASS}")
    return "\n".join(["```mermaid", *body, "```"])


def apply_graph(text: str) -> str:
    """Return *text* with the task graph written directly after its delivery table.

    A plan without the markers gets the block inserted after the table, after
    one blank line. A plan with them has the block between them replaced. Any
    other text is kept, so running this twice gives the same result.
    """
    plan = _scan(text)
    lines = text.split("\n")
    block = [START_MARKER, *render_graph(plan.rows).split("\n"), END_MARKER]
    if plan.block is None:
        rest = lines[plan.table_end + 1 :]
        separator = [""] if rest and rest[0].strip() else []
        updated = [*lines[: plan.table_end + 1], "", *block, *separator, *rest]
    else:
        start, end = plan.block
        updated = [*lines[:start], *block, *lines[end + 1 :]]
    return "\n".join(updated)


def _scan(text: str) -> _Plan:
    lines = text.split("\n")
    heading = _heading_index(lines)
    header = _table_index(lines, heading)
    rows, table_end = _read_table(lines, header)
    return _Plan(rows, table_end, _find_block(lines, table_end))


def _heading_index(lines: list[str]) -> int:
    for index, line in enumerate(lines):
        if line == HEADING:
            return index
    msg = f"the plan has no '{HEADING}' heading"
    raise DeliveryTableError(msg, 0)


def _table_index(lines: list[str], heading: int) -> int:
    for index in range(heading + 1, len(lines)):
        if _SECTION_BREAK.match(lines[index]):
            break
        if lines[index].startswith("|"):
            return index
    msg = f"no table under '{HEADING}'"
    raise DeliveryTableError(msg, heading + 1)


def _read_table(lines: list[str], header: int) -> tuple[list[Row], int]:
    if lines[header] != HEADER_LINE:
        msg = f"the first table under '{HEADING}' must have the header row '{HEADER_LINE}'"
        raise DeliveryTableError(msg, header + 1)
    separator = header + 1
    if separator >= len(lines) or not _is_separator(lines[separator]):
        msg = "the table's second line must be the separator row '|---|---|---|---|---|---|'"
        raise DeliveryTableError(msg, separator + 1)

    numbered: list[tuple[int, Row]] = []
    taken: set[str] = set()
    index = separator + 1
    while index < len(lines) and lines[index].startswith("|"):
        numbered.append((index + 1, _row(lines[index], index + 1, taken)))
        index += 1
    if not numbered:
        msg = "the table has no task rows"
        raise DeliveryTableError(msg, header + 1)

    ids = {row.task for _, row in numbered}
    for number, row in numbered:
        for blocker in row.blocked_by:
            if not _FULL_REF.fullmatch(blocker) and blocker not in ids:
                msg = (
                    f"Blocked by entry '{blocker}' is not a task in this table "
                    "(write a full ref for a task outside it)"
                )
                raise DeliveryTableError(msg, number)
    return [row for _, row in numbered], index - 1


def _row(line: str, number: int, taken: set[str]) -> Row:
    cells = _cells(line)
    if cells is None:
        msg = "a table row must start and end with '|'"
        raise DeliveryTableError(msg, number)
    if len(cells) != 6:
        msg = f"a table row must have 6 cells, not {len(cells)}"
        raise DeliveryTableError(msg, number)
    if "" in cells:
        msg = "a table cell must not be empty (write - for no blockers)"
        raise DeliveryTableError(msg, number)

    task, repo, kind, what, group, blocked = cells
    if not _is_task_id(task):
        msg = (
            f"task ID '{task}' must be a plan ID (such as 5, 13a or D1), "
            "doc-review, retrospective or a full ref"
        )
        raise DeliveryTableError(msg, number)
    if task in taken:
        msg = f"duplicate task ID '{task}'"
        raise DeliveryTableError(msg, number)
    taken.add(task)
    return Row(
        task=task,
        repo=_repo(repo, number),
        kind=kind,
        what=what,
        group=group,
        blocked_by=_entries(blocked, number),
    )


def _repo(cell: str, number: int) -> str:
    name = cell[1:-1] if len(cell) >= 2 and cell.startswith("`") and cell.endswith("`") else cell
    if not _REPO.fullmatch(name):
        msg = f"Repo '{cell}' must be owner/repo, bare or in backticks"
        raise DeliveryTableError(msg, number)
    return name


def _entries(cell: str, number: int) -> tuple[str, ...]:
    if cell == "-":
        return ()
    entries = tuple(part.strip() for part in cell.split(","))
    for entry in entries:
        if not entry:
            msg = "Blocked by has an empty entry (write - for no blockers)"
            raise DeliveryTableError(msg, number)
        if _RANGE.fullmatch(entry):
            msg = f"Blocked by entry '{entry}' is a range; write each entry out"
            raise DeliveryTableError(msg, number)
        if not (_FULL_REF.fullmatch(entry) or _is_plan_id(entry)):
            msg = f"Blocked by entry '{entry}' is neither a task ID nor a full ref"
            raise DeliveryTableError(msg, number)
    return entries


def _find_block(lines: list[str], table_end: int) -> tuple[int, int] | None:
    starts = [index for index, line in enumerate(lines) if line.strip() == START_MARKER]
    ends = [index for index, line in enumerate(lines) if line.strip() == END_MARKER]
    if not starts and not ends:
        return None
    if len(starts) > 1 or len(ends) > 1:
        msg = "more than one task-graph marker pair"
        raise DeliveryTableError(msg, sorted(starts + ends)[1] + 1)
    if not ends:
        msg = "the task-graph start marker has no end marker"
        raise DeliveryTableError(msg, starts[0] + 1)
    if not starts:
        msg = "the task-graph end marker has no start marker"
        raise DeliveryTableError(msg, ends[0] + 1)
    start, end = starts[0], ends[0]
    if end < start:
        msg = "the task-graph end marker comes before its start marker"
        raise DeliveryTableError(msg, end + 1)
    if start != table_end + 2 or lines[table_end + 1].strip():
        msg = "the task-graph markers must sit directly after the table, after one blank line"
        raise DeliveryTableError(msg, start + 1)
    return start, end


def _cells(line: str) -> list[str] | None:
    stripped = line.strip()
    if not (stripped.startswith("|") and stripped.endswith("|")):
        return None
    return [cell.strip() for cell in stripped[1:-1].split("|")]


def _is_separator(line: str) -> bool:
    cells = _cells(line)
    return (
        cells is not None
        and len(cells) == 6
        and all(_SEPARATOR_CELL.fullmatch(cell) for cell in cells)
    )


def _is_plan_id(value: str) -> bool:
    return bool(_PLAN_ID.fullmatch(value) or value in _KEYWORD_IDS)


def _is_task_id(value: str) -> bool:
    return _is_plan_id(value) or bool(_FULL_REF.fullmatch(value))


def _mermaid_id(key: str, taken: set[str]) -> str:
    """A distinct Mermaid node ID for *key*: a safe, prefixed form, suffixed on collision."""
    base = "n" + _UNSAFE_IN_NODE_ID.sub("_", key)
    candidate = base
    suffix = 2
    while candidate in taken:
        candidate = f"{base}_{suffix}"
        suffix += 1
    taken.add(candidate)
    return candidate
