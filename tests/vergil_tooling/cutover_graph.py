"""Builders for the link graphs the Replay and Verify tests run on."""

from __future__ import annotations

from vergil_tooling.lib.cutover.accounts import Accounts
from vergil_tooling.lib.cutover.graph import (
    Edge,
    EdgeKind,
    FleetItem,
    IssueFacts,
    LinkGraph,
    OutsideItem,
)
from vergil_tooling.lib.epics import IssueRef
from vergil_tooling.lib.forgejo.client import ForgejoClient

FORGE_ORG = "org"
CAPTURED_AT = "2026-12-01T00:00:00Z"

ACCOUNTS = Accounts(
    types={"wphillipmoore": "User", "wphillipmoore-vergil-user": "Bot", "dependabot": "Bot"}
)

#: The fleet's accounts as the remap maps them: dependabot is unmapped, so its items stay Ghost.
MAPPED_ACCOUNTS = Accounts(
    types={"wphillipmoore": "User", "wphillipmoore-vergil-user": "Bot", "dependabot": "Bot"},
    forge_logins={
        "wphillipmoore": "wphillipmoore",
        "wphillipmoore-vergil-user": "wphillipmoore-vergil-user",
    },
    github_ids={"wphillipmoore": 3788880, "wphillipmoore-vergil-user": 290013077},
)


def ref(number: int, repo: str = "repo") -> IssueRef:
    return IssueRef(FORGE_ORG, repo, number)


def client(origin: str) -> ForgejoClient:
    return ForgejoClient(origin, "tok")


def edge(
    dependent: str,
    blocker: str,
    *,
    kind: EdgeKind = "ordering",
    replay: bool = True,
    outside: bool = False,
) -> Edge:
    return Edge(
        kind=kind,
        dependent=dependent,
        blocker=blocker,
        source="blocked-by-line",
        replay=replay,
        outside=outside,
    )


def graph(
    edges: list[Edge] | None = None,
    *,
    continuations: dict[str, str] | None = None,
    outside: list[OutsideItem] | None = None,
    fleet: list[FleetItem] | None = None,
    org: str = "github-org",
) -> LinkGraph:
    return LinkGraph(
        org=org,
        captured_at=CAPTURED_AT,
        issues={"repo#1": IssueFacts("OPEN", ())},
        edges=edges or [],
        continuations=continuations or {},
        outside_items=outside or [],
        fleet_items=fleet or [],
    )
