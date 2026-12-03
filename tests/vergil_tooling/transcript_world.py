"""A fake GitHub and a temporary transcript store, for the sweep and `vrg-transcripts` tests."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from vergil_tooling.lib import epics, github, session_store, trust
from vergil_tooling.lib.shared_paths import SharedPaths
from vergil_tooling.lib.trusted_authors import OrgConfig, TrustedAuthors

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

NOW = datetime(2026, 6, 10, 12, 0, tzinfo=UTC)
AUTHORS = TrustedAuthors(
    human=("human",),
    agents=("agent",),
    orgs={"org": OrgConfig(automation_app="org-app"), "other": OrgConfig(automation_app="o-app")},
)


def sid(n: int) -> str:
    return f"{n:08d}-0000-4000-8000-000000000000"


def stamp(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Item:
    """One issue of ``<org>/.github``: its state, its kind and its trusted comments."""

    state: str = "OPEN"
    reason: str | None = None
    kind: str = "planning"  # the kind of the epic the issue sits under (task_epic)
    epic: str = "development"  # the issue's own kind when read as an epic (epic_kind)
    comments: list[str] = field(default_factory=list)


class World:
    def __init__(self) -> None:
        self.items: dict[int, Item] = {}
        self.status_errors: dict[int, Exception] = {}
        self.kind_errors: dict[int, Exception] = {}
        self.status_reads: list[tuple[str, int]] = []
        self.authors_seen: list[object] = []

    def add(  # noqa: PLR0913
        self,
        number: int,
        *,
        state: str = "OPEN",
        reason: str | None = None,
        kind: str = "planning",
        epic: str = "development",
        comments: list[str] | None = None,
    ) -> Item:
        item = Item(state, reason, kind, epic, list(comments or []))
        self.items[number] = item
        return item

    def _item(self, number: int) -> Item:
        if number in self.kind_errors:
            raise self.kind_errors[number]
        return self.items[number]

    def run_tolerating(self, cmd, *, is_answer):  # noqa: ANN001, ANN201
        endpoint = cmd[-1]
        _, org, _, _, number_text = endpoint.split("/")
        number = int(number_text)
        self.status_reads.append((org, number))
        if number in self.status_errors:
            raise self.status_errors[number]
        item = self.items.get(number)
        if item is None:
            result = subprocess.CompletedProcess(cmd, 1, "HTTP/2.0 404 Not Found\n\n{}", "")
        else:
            body = json.dumps({"state_reason": item.reason})
            result = subprocess.CompletedProcess(
                cmd, 0, f"HTTP/2.0 200 OK\ncontent-type: application/json\n\n{body}", ""
            )
        if result.returncode != 0 and not is_answer(result):
            raise github.GitHubAPIError(result.returncode, cmd, result.stdout, result.stderr)
        return result

    def task_epic(self, ref: epics.IssueRef) -> epics.TaskEpic:
        item = self._item(ref.number)
        return epics.TaskEpic(task=ref, epic=None, kind=item.kind, container=None, state=item.state)

    def epic_kind(self, ref: epics.IssueRef) -> epics.EpicKind:
        item = self._item(ref.number)
        return epics.EpicKind(head=ref, kind=item.epic, state=item.state)

    def read_issue(self, repo: str, number: int, **kwargs: object) -> trust.IssueContent:
        self.authors_seen.append(kwargs.get("authors"))
        item = self.items[number]
        comments = tuple(
            trust.TrustedComment(
                id=str(index),
                body=body,
                role=trust.Role.HUMAN,
                at=f"2026-05-0{index + 1}T00:00:00Z",
            )
            for index, body in enumerate(item.comments)
        )
        return trust.IssueContent(
            body="",
            body_role=None,
            author_role=None,
            comments=comments,
            skipped=(),
            created_at="2026-11-01T09:30:00Z",
        )


def install(monkeypatch: pytest.MonkeyPatch) -> World:
    world = World()
    monkeypatch.setattr(github, "run_tolerating", world.run_tolerating)
    monkeypatch.setattr(epics, "task_epic", world.task_epic)
    monkeypatch.setattr(epics, "epic_kind", world.epic_kind)
    monkeypatch.setattr(trust, "read_issue", world.read_issue)
    return world


def make_paths(tmp_path: Path) -> SharedPaths:
    home = tmp_path / "home"
    projects = tmp_path / "projects"
    (home / ".claude" / "projects").mkdir(parents=True)
    projects.mkdir()
    return SharedPaths(shared_root=home, projects_dir=projects)


def workspace_slug(paths: SharedPaths, org: str = "org", repo: str = ".github") -> str:
    workspace = paths.projects_dir / org / repo
    workspace.mkdir(parents=True, exist_ok=True)
    return session_store.project_folder_name(workspace)


def make_session(
    paths: SharedPaths,
    n: int,
    name: str,
    hours_ago: float | None,
    *,
    slug: str | None = None,
    sub: dict[str, bytes] | None = None,
) -> Path:
    """One session ``sid(n)`` in the project folder ``slug`` (default: ``org/.github``)."""
    folder = paths.live_store / (slug if slug is not None else workspace_slug(paths))
    folder.mkdir(exist_ok=True)
    lines = [json.dumps({"type": "custom-title", "customTitle": name})]
    if hours_ago is not None:
        lines.append(json.dumps({"type": "user", "timestamp": stamp(hours_ago)}))
    (folder / f"{sid(n)}.jsonl").write_text("\n".join(lines) + "\n")
    for rel, data in (sub or {}).items():
        target = folder / sid(n) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return folder
