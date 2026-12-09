"""Tests for the delivery table and its task graph (``lib/delivery_table.py``)."""

from __future__ import annotations

import re

import pytest

from vergil_tooling.lib import delivery_table
from vergil_tooling.lib.delivery_table import DeliveryTableError, Row

REPO = "vergil-project/vergil-tooling"
HEADER = "| Task | Repo | Kind | What | Group | Blocked by |"
SEPARATOR = "|---|---|---|---|---|---|"
START = "<!-- vrg-diagram:task-graph -->"
END = "<!-- /vrg-diagram:task-graph -->"

# A Mermaid node line (``    id["label"]``) and an edge line (``    a --> b``).
NODE = re.compile(r'^\s*([^\s\["]+)\["([^"]*)"\]$', re.MULTILINE)
EDGE = re.compile(r"^\s*(\S+) --> (\S+)$", re.MULTILINE)

# The epic plan's delivery table (plan.md, ## Delivery), copied whole as test data.
REAL_TABLE = """\
| Task | Repo | Kind | What | Group | Blocked by |
|---|---|---|---|---|---|
| 1 | `vergil-project/.github` | task | Spec and plan (vergil-project/.github#2054) | - | - |
| 2 | `vergil-project/vergil-containers` | task | Add the pinned D2 binary to the base image | - | - |
| 3 | `vergil-project/vergil-containers` | deployment | Release vergil-containers; the dev image carries D2 | - | 2 |
| 4 | `vergil-project/.github` | task | Delete the sample diagram once it is published | - | 15 |
| 5 | `vergil-project/vergil-tooling` | task | `vrg-diagram render` | - | 3 |
| 6 | `vergil-project/vergil-tooling` | task | The delivery-table format and `vrg-diagram task-graph` | - | 5 |
| 7 | `vergil-project/vergil-tooling` | task | Mermaid fence in the repo-init template and the tooling site | - | - |
| 8 | `vergil-project/vergil-tooling` | task | Visuals convention, style snippet and templates on the tooling site | - | 1, 6, 7 |
| 9 | `vergil-project/vergil-tooling` | deployment | Release vergil-tooling | - | 5, 6, 7, 8 |
| 11a | `vergil-project/docs` | task | Mermaid fence in the `docs` site | - | - |
| 11b | `vergil-project/vergil-vm` | task | Mermaid fence in the vergil-vm site | - | - |
| 11c | `vergil-project/vergil-containers` | task | Mermaid fence in the vergil-containers site | - | - |
| 11d | `vergil-project/vergil-actions` | task | Mermaid fence in the vergil-actions site | - | - |
| 11e | `vergil-project/vergil-claude-plugin` | task | Mermaid fence in the vergil-claude-plugin site | - | - |
| 12 | `vergil-project/vergil-claude-plugin` | task | `epic-create` produces and keeps visuals by default | - | 8 |
| 13 | `vergil-project/vergil-claude-plugin` | task | `epic-rebase` regenerates the task graph in its draft | - | 8 |
| 14 | `vergil-project/vergil-claude-plugin` | deployment | Release vergil-claude-plugin | - | 9, 11e, 12, 13 |
| 15 | `vergil-project/docs` | task | Publish the Vergil architecture diagram | - | 1, 9, 11a |
| 16 | `vergil-project/.github` | task | Record the Mermaid size requirement in epic #1996 (Evolution entry, scope change on vergil-services#3) | - | - |
| doc-review | `vergil-project/vergil-tooling` | task | Documentation review: epic-visuals | - | 4, 11b, 11c, 11d, 14, 16 |
| retrospective | `vergil-project/.github` | retrospective | Retrospective: epic-visuals | - | doc-review |
"""


def _row(
    task: str,
    blocked: str = "-",
    repo: str = f"`{REPO}`",
    kind: str = "task",
    what: str = "Do it",
    group: str = "-",
) -> str:
    return f"| {task} | {repo} | {kind} | {what} | {group} | {blocked} |"


def _plan(*rows: str) -> str:
    lines = ["# Plan", "", "## Delivery", "", "- A prose bullet.", "", HEADER, SEPARATOR, *rows]
    return "\n".join(lines) + "\n"


def _doc(*lines: str) -> str:
    return "\n".join(lines) + "\n"


GOOD = _plan(_row("1"), _row("2", blocked="1"))


def _refused(text: str) -> DeliveryTableError:
    with pytest.raises(DeliveryTableError) as info:
        delivery_table.apply_graph(text)
    return info.value


def _graph(text: str) -> str:
    return delivery_table.render_graph(delivery_table.parse(text))


def _node_ids(graph: str) -> dict[str, str]:
    """Map each node's label to its Mermaid ID."""
    return {label: node for node, label in NODE.findall(graph)}


def _edges(graph: str) -> set[tuple[str, str]]:
    return set(EDGE.findall(graph))


def _line_of(text: str, marker: str) -> int:
    return text.split("\n").index(marker) + 1


def test_parse_reads_ids_refs_and_blockers() -> None:
    text = _plan(
        _row("5", repo=REPO),
        _row("13a", blocked="5, vergil-project/.github#2054"),
        _row("D1", blocked="13a", repo=REPO),
        _row("V1a", blocked="D1"),
        _row("doc-review", blocked="13a, D1"),
        _row("vergil-project/docs#12", repo="`vergil-project/docs`"),
        _row("retrospective", kind="retrospective", blocked="doc-review, vergil-project/docs#12"),
    )

    rows = delivery_table.parse(text)

    assert [row.task for row in rows] == [
        "5",
        "13a",
        "D1",
        "V1a",
        "doc-review",
        "vergil-project/docs#12",
        "retrospective",
    ]
    assert rows[0] == Row(task="5", repo=REPO, kind="task", what="Do it", group="-", blocked_by=())
    assert rows[1].blocked_by == ("5", "vergil-project/.github#2054")
    assert rows[2].repo == REPO
    assert rows[5].repo == "vergil-project/docs"
    assert rows[6].blocked_by == ("doc-review", "vergil-project/docs#12")


def test_parse_reads_the_epic_plan_delivery_table() -> None:
    rows = delivery_table.parse("## Delivery\n\n" + REAL_TABLE + "\nTrailing prose.\n")

    assert len(rows) == 21
    by_task = {row.task: row for row in rows}
    assert by_task["doc-review"].blocked_by == ("4", "11b", "11c", "11d", "14", "16")
    assert by_task["15"].blocked_by == ("1", "9", "11a")
    assert by_task["11a"].repo == "vergil-project/docs"
    assert by_task["retrospective"].kind == "retrospective"


def test_task_graph_draws_external_blocker() -> None:
    text = _plan(
        _row("5"),
        _row("13a", blocked="5, vergil-project/.github#2054"),
        _row("D1", blocked="vergil-project/.github#2054"),
    )

    graph = _graph(text)
    nodes = _node_ids(graph)
    external = nodes["vergil-project/.github#2054"]

    assert graph.count('["vergil-project/.github#2054"]') == 1
    assert "classDef external " in graph
    assert f"class {external} external" in graph
    assert (external, nodes[f"13a<br/>{REPO}"]) in _edges(graph)
    assert (external, nodes[f"D1<br/>{REPO}"]) in _edges(graph)


def test_task_graph_refuses_unknown_blocker() -> None:
    err = _refused(_plan(_row("5"), _row("13a", blocked="5, 99")))

    assert err.line == 10
    assert "'99'" in err.rule


@pytest.mark.parametrize("blocked", ["9a–9l", "9a-9l"], ids=["en-dash", "hyphen"])
def test_task_graph_refuses_range(blocked: str) -> None:
    err = _refused(_plan(_row("9a"), _row("9b"), _row("10", blocked=blocked)))

    assert err.line == 11
    assert "range" in err.rule


def test_task_graph_refuses_empty_cell() -> None:
    err = _refused(_plan(_row("5"), "| 13a | `vergil-project/vergil-tooling` | task |  | - | - |"))

    assert err.line == 10
    assert "empty" in err.rule


def test_task_graph_refuses_duplicate_id() -> None:
    err = _refused(_plan(_row("5"), _row("5")))

    assert err.line == 10
    assert "duplicate" in err.rule


def test_task_graph_node_ids_are_safe_and_distinct() -> None:
    text = _plan(
        _row("13a", blocked="doc-review, vergil-project/docs#12, owner-x/repo#1, owner/x_repo#1"),
        _row("doc-review"),
        _row("vergil-project/docs#12", repo="`vergil-project/docs`"),
    )

    graph = _graph(text)
    nodes = _node_ids(graph)

    # Every node in the graph has a distinct ID that Mermaid accepts.
    ids = list(nodes.values())
    assert len(set(ids)) == len(ids)
    for node_id in ids:
        assert re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", node_id), node_id
    # The labels show the ID as written, with the repo for a plan task.
    assert nodes[f"13a<br/>{REPO}"]
    assert nodes[f"doc-review<br/>{REPO}"]
    assert nodes["vergil-project/docs#12<br/>vergil-project/docs"]
    assert nodes["owner-x/repo#1"]
    assert nodes["owner/x_repo#1"]


def test_render_graph_draws_one_edge_per_blocker() -> None:
    text = _plan(
        _row("5"),
        _row("13a", blocked="5, vergil-project/.github#2054"),
        _row("D1", blocked="5, 13a"),
    )

    graph = _graph(text)
    nodes = _node_ids(graph)
    n5 = nodes[f"5<br/>{REPO}"]
    n13a = nodes[f"13a<br/>{REPO}"]
    nd1 = nodes[f"D1<br/>{REPO}"]
    external = nodes["vergil-project/.github#2054"]

    assert _edges(graph) == {(n5, n13a), (external, n13a), (n5, nd1), (n13a, nd1)}
    assert len(EDGE.findall(graph)) == 4


def test_render_graph_draws_a_repeated_blocker_once() -> None:
    graph = _graph(_plan(_row("5"), _row("13a", blocked="5, 5")))

    assert len(EDGE.findall(graph)) == 1


def test_apply_graph_is_idempotent() -> None:
    once = delivery_table.apply_graph(GOOD)

    assert delivery_table.apply_graph(once) == once
    assert once.count(START) == 1
    assert once.count(END) == 1


def test_apply_graph_replaces_stale_block() -> None:
    stale = "\n".join(
        [
            GOOD.rstrip("\n"),
            "",
            START,
            "```mermaid",
            "flowchart TD",
            "    stale --> old",
            "```",
            END,
            "",
            "After prose.",
            "",
        ]
    )

    replaced = delivery_table.apply_graph(stale)

    assert "stale --> old" not in replaced
    assert replaced == delivery_table.apply_graph(GOOD) + "\nAfter prose.\n"


def test_apply_graph_inserts_block_after_table_and_keeps_prose() -> None:
    row2 = _row("2", blocked="1")
    blank_then_prose = GOOD + "\nAfter prose.\n"
    prose_at_once = GOOD + "After prose.\n"
    graph = _graph(GOOD)

    updated = delivery_table.apply_graph(blank_then_prose)

    assert f"{row2}\n\n{START}\n{graph}\n{END}\n\nAfter prose.\n" == updated[updated.index(row2) :]
    assert "- A prose bullet." in updated
    assert delivery_table.apply_graph(prose_at_once).endswith(f"{END}\n\nAfter prose.\n")


@pytest.mark.parametrize(
    ("text", "rule", "marker"),
    [
        pytest.param(GOOD + "\n" + START + "\n", "has no end marker", START, id="start-without-end"),
        pytest.param(GOOD + "\n" + END + "\n", "has no start marker", END, id="end-without-start"),
    ],
)
def test_parse_refuses_marker_without_partner(text: str, rule: str, marker: str) -> None:
    err = _refused(text)

    assert rule in err.rule
    assert err.line == _line_of(text, marker)


def test_parse_refuses_a_second_marker_pair() -> None:
    text = GOOD + "\n" + START + "\n" + END + "\n\n" + START + "\n" + END + "\n"
    markers = [i for i, line in enumerate(text.split("\n")) if line in (START, END)]

    err = _refused(text)

    assert "more than one" in err.rule
    assert err.line == markers[1] + 1


def test_parse_refuses_end_marker_before_start_marker() -> None:
    text = GOOD + "\n" + END + "\n" + START + "\n"

    err = _refused(text)

    assert "before its start marker" in err.rule
    assert err.line == _line_of(text, END)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(GOOD + START + "\n" + END + "\n", id="no-blank-line"),
        pytest.param(GOOD + "\nProse.\n" + START + "\n" + END + "\n", id="prose-before-markers"),
        pytest.param(GOOD + "Prose.\n" + START + "\n" + END + "\n", id="prose-straight-after-table"),
    ],
)
def test_parse_refuses_markers_not_directly_after_table(text: str) -> None:
    err = _refused(text)

    assert "directly after the table" in err.rule
    assert err.line == _line_of(text, START)


@pytest.mark.parametrize(
    ("text", "rule", "line"),
    [
        pytest.param(_doc("# Plan", "", "Nothing here."), "has no '## Delivery' heading", 0, id="no-heading"),
        pytest.param(_doc("## Delivery ", "", HEADER, SEPARATOR, _row("1")), "has no '## Delivery' heading", 0, id="heading-trailing-space"),
        pytest.param(_doc("## Delivery", "", "Just prose."), "no table under", 1, id="no-table"),
        pytest.param(
            _doc("## Delivery", "", "Prose.", "", "## Other", "", HEADER, SEPARATOR, _row("1")),
            "no table under",
            1,
            id="table-in-next-section",
        ),
        pytest.param(
            _doc("## Delivery", "", "| Task | Repo | Kind | What | Blocked by |", SEPARATOR, _row("1")),
            "header row",
            3,
            id="wrong-header",
        ),
        pytest.param("## Delivery\n\n" + HEADER, "separator row", 4, id="header-at-end-of-plan"),
        pytest.param(_doc("## Delivery", "", HEADER, _row("1")), "separator row", 4, id="no-separator"),
        pytest.param(_doc("## Delivery", "", HEADER, "|a|b|c|d|e|f|", _row("1")), "separator row", 4, id="bad-separator"),
        pytest.param(_doc("## Delivery", "", HEADER, SEPARATOR), "no task rows", 3, id="no-rows"),
        pytest.param(
            _doc("## Delivery", "", HEADER, SEPARATOR, "| 1 | `a/b` | task | x | - | -"),
            "start and end with",
            5,
            id="no-trailing-pipe",
        ),
        pytest.param(
            _doc("## Delivery", "", HEADER, SEPARATOR, "| 1 | `a/b` | task | x | - |"),
            "6 cells",
            5,
            id="five-cells",
        ),
        pytest.param(_doc("## Delivery", "", HEADER, SEPARATOR, _row("13A")), "task ID", 5, id="bad-task-id"),
        pytest.param(_doc("## Delivery", "", HEADER, SEPARATOR, _row("owner/repo#x")), "task ID", 5, id="bad-full-ref"),
        pytest.param(_doc("## Delivery", "", HEADER, SEPARATOR, _row("1", repo="not-a-repo")), "Repo", 5, id="bare-repo"),
        pytest.param(
            _doc("## Delivery", "", HEADER, SEPARATOR, "| 1 | `a/b | task | x | - | - |"),
            "Repo",
            5,
            id="unclosed-backtick-repo",
        ),
        pytest.param(
            _doc("## Delivery", "", HEADER, SEPARATOR, _row("1"), _row("2", blocked="1, ")),
            "empty entry",
            6,
            id="empty-entry",
        ),
        pytest.param(
            _doc("## Delivery", "", HEADER, SEPARATOR, _row("1"), _row("2", blocked="Five")),
            "neither a task ID nor a full ref",
            6,
            id="word-entry",
        ),
        pytest.param(
            _doc("## Delivery", "", HEADER, SEPARATOR, _row("1"), _row("2", blocked="1, -")),
            "neither a task ID nor a full ref",
            6,
            id="dash-in-list",
        ),
        pytest.param(
            _doc("## Delivery", "", HEADER, SEPARATOR, _row("1"), _row("2", blocked="owner/repo#x")),
            "neither a task ID nor a full ref",
            6,
            id="bad-full-ref-entry",
        ),
    ],
)
def test_parse_refuses_each_format_break(text: str, rule: str, line: int) -> None:
    err = _refused(text)

    assert rule in err.rule
    assert err.line == line


def test_parse_ignores_prose_outside_the_table() -> None:
    text = "# Plan\n\nIntro with | a pipe.\n\n## Delivery\n\n- A bullet.\n\n" + REAL_TABLE + "\n## Notes\n\n| not | the table |\n"

    assert len(delivery_table.parse(text)) == 21
