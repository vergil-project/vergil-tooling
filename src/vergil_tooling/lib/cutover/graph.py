"""The link graph file: an org's links as Capture read them (spec 7.2, 7.3).

The file is sorted, indented JSON, so two captures of unchanged data are
byte-identical, and it is the permanent record of the org's relationships.
It holds refs, states, labels, links, and the authors (GitHub login and numeric
ID) of fleet items and of outside items, never any authored text.

Refs are ``<repo>#<N>`` for an issue of the captured org (the repo without the
org), ``<owner>/<repo>#<N>`` for one of another org, and ``<repo>@<tag>`` for a
release.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, cast

if TYPE_CHECKING:
    from pathlib import Path

#: The file format's version, written to and required of every graph file. Version 1
#: had no fleet items, so Verify could not check fleet authorship from it.
FORMAT_VERSION = 2

type EdgeKind = Literal["membership", "ordering"]
type EdgeSource = Literal["sub-issue", "blocked-by-line", "native-blocked-by"]

EDGE_KINDS = ("membership", "ordering")
EDGE_SOURCES = ("sub-issue", "blocked-by-line", "native-blocked-by")

#: The kinds of imported item that hold authored text, as :class:`OutsideItem` names them.
ITEM_KINDS = ("issue-body", "pr-body", "comment", "review", "review-comment", "release-note")


class GraphFileError(ValueError):
    """A link graph file that is unreadable or does not have the file format."""


@dataclass(frozen=True)
class IssueFacts:
    """What Verify needs of an issue: its state (``OPEN`` or ``CLOSED``) and labels."""

    state: str
    labels: tuple[str, ...]


@dataclass(frozen=True)
class Edge:
    """*dependent* depends on *blocker* on Forgejo.

    ``membership``: the epic (or archive) depends on each task. ``ordering``: the
    blocked task depends on its blocker. ``replay`` is false for a link that
    cannot be written on Forgejo (a cross-org link on a closed issue), and
    ``outside`` is true when the text the link was read from is outside content.
    """

    kind: EdgeKind
    dependent: str
    blocker: str
    source: EdgeSource
    replay: bool
    outside: bool


@dataclass(frozen=True)
class OutsideItem:
    """An imported item of authored text written by an account outside the fleet.

    ``item_id`` is GitHub's own id, used only to find the item on GitHub; nothing
    matches it on the forge.
    """

    kind: str
    ref: str
    item_id: int
    author: str


@dataclass(frozen=True)
class FleetItem:
    """An imported item of authored text written by a FLEET account.

    ``author`` is the account's bare, lower-cased login and ``author_id`` GitHub's
    numeric ID for it. ``item_id`` is GitHub's own id, used only to find the item
    on GitHub; nothing matches it on the forge.
    """

    kind: str
    ref: str
    item_id: int
    author: str
    author_id: int


@dataclass(frozen=True)
class LinkGraph:
    """An org's links, outside items and fleet items, captured at ``captured_at``."""

    org: str
    captured_at: str
    issues: dict[str, IssueFacts]
    edges: list[Edge]
    continuations: dict[str, str]
    outside_items: list[OutsideItem]
    fleet_items: list[FleetItem] = field(default_factory=list)


def _edge_key(edge: Edge) -> tuple[str, str, str, str]:
    return (edge.dependent, edge.blocker, edge.kind, edge.source)


def _item_key(item: OutsideItem) -> tuple[str, str, int, str]:
    return (item.kind, item.ref, item.item_id, item.author)


def _fleet_key(item: FleetItem) -> tuple[str, str, int, str, int]:
    return (item.kind, item.ref, item.item_id, item.author, item.author_id)


def _document(g: LinkGraph) -> dict[str, object]:
    return {
        "version": FORMAT_VERSION,
        "org": g.org,
        "captured_at": g.captured_at,
        "issues": {
            ref: {"state": facts.state, "labels": sorted(facts.labels)}
            for ref, facts in g.issues.items()
        },
        "edges": [
            {
                "kind": e.kind,
                "dependent": e.dependent,
                "blocker": e.blocker,
                "source": e.source,
                "replay": e.replay,
                "outside": e.outside,
            }
            for e in sorted(g.edges, key=_edge_key)
        ],
        "continuations": g.continuations,
        "outside_items": [
            {"kind": i.kind, "ref": i.ref, "item_id": i.item_id, "author": i.author}
            for i in sorted(g.outside_items, key=_item_key)
        ],
        "fleet_items": [
            {
                "kind": i.kind,
                "ref": i.ref,
                "item_id": i.item_id,
                "author": i.author,
                "author_id": i.author_id,
            }
            for i in sorted(g.fleet_items, key=_fleet_key)
        ],
    }


def write_graph(path: Path, g: LinkGraph) -> None:
    """Write *g* to *path* as sorted, indented JSON."""
    text = json.dumps(_document(g), indent=2, sort_keys=True, ensure_ascii=False)
    path.write_text(text + "\n", encoding="utf-8")


def read_graph(path: Path) -> LinkGraph:
    """The graph in the file at *path*.

    Raises:
        GraphFileError: the file cannot be read, is not JSON, or is not shaped as
            :func:`write_graph` writes it.
    """
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GraphFileError(f"cannot read the link graph file {path}: {exc}") from None
    try:
        return _parse(document)
    except (KeyError, TypeError, ValueError) as exc:
        raise GraphFileError(f"{path} is not a link graph file: {exc!r}") from None


def _parse(document: object) -> LinkGraph:
    doc = _dict(document)
    if doc["version"] != FORMAT_VERSION:
        raise ValueError(f"version {doc['version']!r}, not {FORMAT_VERSION}")
    issues = {}
    for ref, facts in _dict(doc["issues"]).items():
        fact = _dict(facts)
        issues[ref] = IssueFacts(
            state=_str(fact["state"]),
            labels=tuple(_str(label) for label in _list(fact["labels"])),
        )
    edges = [_edge(item) for item in _list(doc["edges"])]
    continuations = {k: _str(v) for k, v in _dict(doc["continuations"]).items()}
    items = []
    for raw in _list(doc["outside_items"]):
        item = _dict(raw)
        items.append(
            OutsideItem(
                kind=_one_of(item["kind"], ITEM_KINDS),
                ref=_str(item["ref"]),
                item_id=_int(item["item_id"]),
                author=_str(item["author"]),
            )
        )
    fleet = [
        FleetItem(
            kind=_one_of(raw["kind"], ITEM_KINDS),
            ref=_str(raw["ref"]),
            item_id=_int(raw["item_id"]),
            author=_str(raw["author"]),
            author_id=_int(raw["author_id"]),
        )
        for raw in (_dict(r) for r in _list(doc["fleet_items"]))
    ]
    return LinkGraph(
        org=_str(doc["org"]),
        captured_at=_str(doc["captured_at"]),
        issues=issues,
        edges=edges,
        continuations=continuations,
        outside_items=items,
        fleet_items=fleet,
    )


def _edge(item: object) -> Edge:
    e = _dict(item)
    replay, outside = e["replay"], e["outside"]
    if not isinstance(replay, bool) or not isinstance(outside, bool):
        raise TypeError("an edge's replay and outside are not booleans")
    return Edge(
        kind=cast("EdgeKind", _one_of(e["kind"], EDGE_KINDS)),
        dependent=_str(e["dependent"]),
        blocker=_str(e["blocker"]),
        source=cast("EdgeSource", _one_of(e["source"], EDGE_SOURCES)),
        replay=replay,
        outside=outside,
    )


def _dict(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise TypeError(f"{value!r} is not an object")
    return cast("dict[str, object]", value)


def _list(value: object) -> list[object]:
    if not isinstance(value, list):
        raise TypeError(f"{value!r} is not a list")
    return cast("list[object]", value)


def _str(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{value!r} is not a string")
    return value


def _int(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"{value!r} is not an integer")
    return value


def _one_of(value: object, allowed: tuple[str, ...]) -> str:
    text = _str(value)
    if text not in allowed:
        raise ValueError(f"{text!r} is not one of {allowed}")
    return text
