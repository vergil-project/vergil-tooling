"""Tests for vergil_tooling.bin.vrg_queue."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest

from vergil_tooling.bin.vrg_queue import main, parse_args
from vergil_tooling.lib import (
    epics,
    github,
    in_flight,
    live_branches,
    ops_queue,
    queue_view,
    trust,
    trusted_authors,
)
from vergil_tooling.lib.epic_size import SizeRecord
from vergil_tooling.lib.epics import IssueRef
from vergil_tooling.lib.queue_view import AdhocItem, QueueItem
from vergil_tooling.lib.repo_owner.model import RepoOwnerError, RunIdentity
from vergil_tooling.lib.repo_owner.status import RepoStatus

if TYPE_CHECKING:
    from collections.abc import Iterator

_MOD = "vergil_tooling.bin.vrg_queue"


@pytest.fixture(autouse=True)
def dotgithub_exists() -> Iterator[MagicMock | AsyncMock]:
    # The org-wide default probes <owner>/.github; it exists unless a test says not.
    with patch(f"{_MOD}.epics.github.repo_exists", return_value=True) as exists:
        yield exists


@pytest.fixture(autouse=True)
def no_owned_repos() -> Iterator[MagicMock | AsyncMock]:
    # The hoshin view's owned repos come from the fleet; no test reads it unless it says so.
    with patch(f"{_MOD}.queue_view.owned_repos", return_value=[]) as owned:
        yield owned


_ITEM = QueueItem(
    ref=IssueRef("org", ".github", 5),
    title="plan the thing",
    created_at="2026-10-01T00:00:00Z",
    state="ready-to-close",
    note="Tasks filed: yes",
    epic=IssueRef("org", ".github", 50),
)


def test_parse_args_queue_optional_but_known() -> None:
    assert parse_args([]).queue is None
    assert parse_args(["deferred"]).queue == "deferred"
    with pytest.raises(SystemExit):
        parse_args(["triage"])


_DEFERRED_ITEM = QueueItem(
    ref=IssueRef("org", "tool", 7),
    title="park the thing",
    created_at="2026-09-01T00:00:00Z",
    state="waiting",
    note="Deferred 2026-10-20: waits on X | Revisit when: X ships",
    epic=None,
)


def _missing(kind: str) -> object:
    def view(home: str, name: str, **_k: Any) -> list[QueueItem]:
        msg = f"no open 'Epic ({kind}): {name}' {kind} epic in {home}"
        raise queue_view.QueueNotFoundError(msg)

    return view


def test_vrg_queue_deferred_text_and_json(capsys: pytest.CaptureFixture[str]) -> None:
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch.dict(f"{_MOD}._VIEWS", {"deferred": lambda _h, _n, **_k: [_DEFERRED_ITEM]}),
    ):
        assert main(["deferred"]) == 0
        lines = capsys.readouterr().out.splitlines()
        assert main(["deferred", "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
    assert lines[0] == "deferred queue for org in org/.github: 1 open item(s)"
    assert lines[1].startswith("org/tool#7  ")
    assert lines[1].endswith(
        "d  waiting  park the thing  — Deferred 2026-10-20: waits on X | Revisit when: X ships"
    )
    assert len(lines) == 2
    assert data == [
        {
            "ref": {"owner": "org", "repo": "tool", "number": 7},
            "title": "park the thing",
            "created_at": "2026-09-01T00:00:00Z",
            "state": "waiting",
            "note": "Deferred 2026-10-20: waits on X | Revisit when: X ships",
            "epic": None,
        }
    ]


def test_vrg_queue_named_deferred_missing_fails_loud(capsys: pytest.CaptureFixture[str]) -> None:
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch.dict(f"{_MOD}._VIEWS", {"deferred": _missing("deferred")}),
    ):
        rc = main(["deferred"])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "vrg-queue: no open 'Epic (deferred): org' deferred epic" in captured.err


def test_vrg_queue_bare_lists_all_three_and_tolerates_missing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    views = {
        "intake": lambda _h, _n, **_k: [_ITEM],
        "planning": _missing("planning"),
        "deferred": lambda _h, _n, **_k: [_DEFERRED_ITEM],
    }
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch.dict(f"{_MOD}._VIEWS", views),
    ):
        assert main([]) == 0
        captured = capsys.readouterr()
        assert main(["--json"]) == 0
        data = json.loads(capsys.readouterr().out)
    assert captured.err == ""
    lines = captured.out.splitlines()
    assert lines[0] == "intake queue for org in org/.github: 1 open item(s)"
    assert lines[1].startswith("org/.github#5  ")
    assert lines[2] == ""
    assert lines[3] == "planning queue for org in org/.github: no queue yet"
    assert lines[4] == ""
    assert lines[5] == "deferred queue for org in org/.github: 1 open item(s)"
    assert lines[6].startswith("org/tool#7  ")
    assert len(lines) == 7
    # JSON: one key per queue, in order; a missing queue is null.
    assert list(data) == ["intake", "planning", "deferred"]
    assert data["intake"] == queue_view.to_json([_ITEM])
    assert data["planning"] is None
    assert data["deferred"] == queue_view.to_json([_DEFERRED_ITEM])


def _failing(exc: Exception) -> object:
    def view(_home: str, _name: str, **_k: Any) -> list[QueueItem]:
        raise exc

    return view


_BAD_LISTING = ValueError("advisory list row lacks a ghsa_id or state")


@pytest.mark.parametrize(
    ("exc", "reason"),
    [
        (github.GitHubAPIError(1, ["gh", "api"], "", "HTTP 403: Forbidden"), "HTTP 403"),
        (ValueError("advisory list row lacks a ghsa_id or state"), "lacks a ghsa_id"),
        (
            trust.TrustReadError("read_issue org/.github#5", "the comments is missing"),
            "cannot read who wrote the content (read_issue org/.github#5)",
        ),
    ],
)
def test_vrg_queue_named_queue_read_failure_is_reported(
    capsys: pytest.CaptureFixture[str], exc: Exception, reason: str
) -> None:
    # An advisory-lookup failure is one clear line and exit 1, never a traceback (#3826).
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch.dict(f"{_MOD}._VIEWS", {"planning": _failing(exc)}),
    ):
        rc = main(["planning"])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith(
        "vrg-queue: planning queue for org in org/.github could not be read: "
    )
    assert reason in captured.err


@pytest.mark.parametrize("argv", [["planning"], []])
def test_vrg_queue_missing_token_keeps_the_guided_message(
    capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    exc = github.MissingGitHubTokenError(1, ["gh", "api"], "", "no token")
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch.dict(f"{_MOD}._VIEWS", {"planning": _failing(exc)}, clear=True),
        pytest.raises(SystemExit) as excinfo,
    ):
        main(argv)
    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert err.startswith("vrg-queue: no GitHub token available.")
    assert "could not be read" not in err


def test_vrg_queue_bare_text_keeps_other_queues_when_one_fails(
    capsys: pytest.CaptureFixture[str],
) -> None:
    views = {
        "intake": lambda _h, _n, **_k: [_ITEM],
        "planning": _failing(_BAD_LISTING),
        "deferred": lambda _h, _n, **_k: [_DEFERRED_ITEM],
    }
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch.dict(f"{_MOD}._VIEWS", views),
    ):
        rc = main([])
    assert rc == 1
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert lines[0] == "intake queue for org in org/.github: 1 open item(s)"
    assert lines[1].startswith("org/.github#5  ")
    assert lines[3] == "planning queue for org in org/.github: not shown (failed; see stderr)"
    assert lines[5] == "deferred queue for org in org/.github: 1 open item(s)"
    assert lines[6].startswith("org/tool#7  ")
    assert len(lines) == 7
    assert captured.err == (
        f"vrg-queue: planning queue for org in org/.github could not be read: {_BAD_LISTING}\n"
    )


def test_vrg_queue_bare_json_prints_no_partial_object(
    capsys: pytest.CaptureFixture[str],
) -> None:
    views = {
        "intake": lambda _h, _n, **_k: [_ITEM],
        "planning": _failing(_BAD_LISTING),
        "deferred": _failing(ValueError("bad row")),
    }
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch.dict(f"{_MOD}._VIEWS", views),
    ):
        rc = main(["--json"])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.splitlines() == [
        f"vrg-queue: planning queue for org in org/.github could not be read: {_BAD_LISTING}",
        "vrg-queue: deferred queue for org in org/.github could not be read: bad row",
    ]


def test_vrg_queue_json_output(capsys: pytest.CaptureFixture[str]) -> None:
    seen: list[tuple[str, str]] = []

    def _planning(home: str, name: str, **_k: Any) -> list[QueueItem]:
        seen.append((home, name))
        return [_ITEM]

    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch.dict(f"{_MOD}._VIEWS", {"planning": _planning}),
    ):
        rc = main(["planning", "--json"])
    assert rc == 0
    # Default home: the current org's .github pair, not the cwd repo.
    assert seen == [("org/.github", "org")]
    assert json.loads(capsys.readouterr().out) == [
        {
            "ref": {"owner": "org", "repo": ".github", "number": 5},
            "title": "plan the thing",
            "created_at": "2026-10-01T00:00:00Z",
            "state": "ready-to-close",
            "note": "Tasks filed: yes",
            "epic": {"owner": "org", "repo": ".github", "number": 50},
        }
    ]


def test_vrg_queue_repo_flag_selects_its_org_dotgithub(
    capsys: pytest.CaptureFixture[str], dotgithub_exists: MagicMock
) -> None:
    seen: list[tuple[str, str, str | None]] = []

    def _intake(home: str, name: str, **_k: Any) -> list[QueueItem]:
        seen.append((home, name, github._target_org.get()))
        return []

    with (
        patch(f"{_MOD}.github.current_repo") as cur,
        patch.dict(f"{_MOD}._VIEWS", {"intake": _intake}),
    ):
        rc = main(["intake", "--repo", "other/tool"])
    assert rc == 0
    cur.assert_not_called()
    dotgithub_exists.assert_called_once_with("other", ".github")
    # The home is the --repo owner's .github, under that owner's token.
    assert seen == [("other/.github", "other", "other")]
    assert capsys.readouterr().out == "intake queue for other in other/.github: 0 open item(s)\n"


def test_vrg_queue_text_output(capsys: pytest.CaptureFixture[str]) -> None:
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch.dict(f"{_MOD}._VIEWS", {"planning": lambda h, n, **_k: [_ITEM]}),
    ):
        rc = main(["planning"])
    assert rc == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "planning queue for org in org/.github: 1 open item(s)"
    assert lines[1].startswith("org/.github#5  ")
    assert lines[1].endswith("d  ready-to-close  plan the thing  — Tasks filed: yes")


def test_vrg_queue_rejects_bare_repo(
    capsys: pytest.CaptureFixture[str], dotgithub_exists: MagicMock
) -> None:
    rc = main(["intake", "--repo", "tool"])
    assert rc == 1
    dotgithub_exists.assert_not_called()
    assert "--repo must be 'owner/repo'" in capsys.readouterr().err


def test_vrg_queue_missing_queue_epic_fails_loud(capsys: pytest.CaptureFixture[str]) -> None:
    def _missing(home: str, name: str, **_k: Any) -> list[QueueItem]:
        msg = f"no open 'Epic (intake): {name}' intake epic in {home}"
        raise queue_view.QueueNotFoundError(msg)

    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch.dict(f"{_MOD}._VIEWS", {"intake": _missing}),
    ):
        rc = main(["intake"])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "vrg-queue: no open 'Epic (intake): org' intake epic" in captured.err


def test_vrg_queue_org_wide_probes_dotgithub(dotgithub_exists: MagicMock) -> None:
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch.dict(f"{_MOD}._VIEWS", {"intake": lambda _h, _n, **_k: []}),
    ):
        assert main(["intake"]) == 0
    dotgithub_exists.assert_called_once_with("org", ".github")


def _unreachable(home: str, name: str, **_k: Any) -> list[QueueItem]:
    raise AssertionError(f"the view must not be read ({home}, {name})")


@pytest.mark.parametrize("argv", [["intake"], ["intake", "--repo", "owner/site"]])
def test_vrg_queue_without_dotgithub_fails_clearly(
    capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    # An owner with no .github has no queue home, with --repo or without: one
    # clear line, exit 1 (#3613).
    with (
        patch(f"{_MOD}.github.current_repo", return_value="owner/notes"),
        patch(f"{_MOD}.epics.github.repo_exists", return_value=False),
        patch.dict(f"{_MOD}._VIEWS", {"intake": _unreachable}),
        pytest.raises(SystemExit) as excinfo,
    ):
        main(argv)
    assert excinfo.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "vrg-queue: owner has no .github repository, so there is no org-wide "
        "queue or epic home; create the owner/.github repository to give it one\n"
    )


def test_views_wire_to_queue_view() -> None:
    from vergil_tooling.bin import vrg_queue

    assert vrg_queue._VIEWS["intake"] is queue_view.intake_items
    assert vrg_queue._VIEWS["planning"] is queue_view.planning_items
    assert vrg_queue._VIEWS["deferred"] is queue_view.deferred_items
    # Bare vrg-queue lists the queues in this order; adhoc is never among them.
    assert list(vrg_queue._VIEWS) == ["intake", "planning", "deferred"]


# -- vrg-queue adhoc --------------------------------------------------------------

_ADHOC_ITEM = AdhocItem(
    ref=IssueRef("org", "tool", 8),
    title="fix the thing",
    created_at="2026-09-01T00:00:00Z",
    kind="deployment",
    blocked_by=(IssueRef("org", "tool", 6),),
    state="blocked",
    marks=(),
    disposition=None,
)


def test_parse_args_accepts_adhoc() -> None:
    assert parse_args(["adhoc"]).queue == "adhoc"


def test_vrg_queue_adhoc_text_and_json(
    capsys: pytest.CaptureFixture[str], dotgithub_exists: MagicMock
) -> None:
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch(f"{_MOD}.queue_view.adhoc_items", return_value=[_ADHOC_ITEM]) as items,
    ):
        assert main(["adhoc"]) == 0
        lines = capsys.readouterr().out.splitlines()
        assert main(["adhoc", "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
    # Org-wide: the org's .github, checked to exist, and no narrowing.
    items.assert_called_with("org/.github", stops=ANY, repo=None, roots=None)
    dotgithub_exists.assert_called_with("org", ".github")
    assert lines[0] == "adhoc queue for org in org/.github: 1 open task(s)"
    assert lines[1].startswith("org/tool#8  ")
    assert lines[1].endswith("d  blocked  deployment  fix the thing  — blocked by org/tool#6")
    assert len(lines) == 2
    assert data == [
        {
            "ref": {"owner": "org", "repo": "tool", "number": 8},
            "title": "fix the thing",
            "created_at": "2026-09-01T00:00:00Z",
            "kind": "deployment",
            "blocked_by": [{"owner": "org", "repo": "tool", "number": 6}],
            "state": "blocked",
            "marks": [],
            "disposition": None,
        }
    ]


def test_vrg_queue_bare_does_not_list_adhoc_or_hoshin(capsys: pytest.CaptureFixture[str]) -> None:
    views = {
        "intake": lambda _h, _n, **_k: [],
        "planning": lambda _h, _n, **_k: [],
        "deferred": lambda _h, _n, **_k: [],
    }
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch.dict(f"{_MOD}._VIEWS", views),
        patch(f"{_MOD}.queue_view.adhoc_items") as items,
        patch(f"{_MOD}.queue_view.hoshin_items") as hoshin,
    ):
        assert main([]) == 0
        text = capsys.readouterr().out
        assert main(["--json"]) == 0
        data = json.loads(capsys.readouterr().out)
    items.assert_not_called()
    hoshin.assert_not_called()
    assert "adhoc" not in text
    assert "hoshin" not in text
    assert list(data) == ["intake", "planning", "deferred"]


def test_vrg_queue_adhoc_repo_narrows_to_its_epic(
    capsys: pytest.CaptureFixture[str], dotgithub_exists: MagicMock
) -> None:
    seen: list[str | None] = []

    def _items(
        home: str, *, stops: trust.BatchStops, repo: str | None = None, roots: Any = None
    ) -> list[AdhocItem]:
        seen.append(github._target_org.get())
        return []

    with (
        patch(f"{_MOD}.github.current_repo") as cur,
        patch(f"{_MOD}.queue_view.adhoc_items", side_effect=_items) as items,
    ):
        rc = main(["adhoc", "--repo", "org/no-adhoc-yet"])
    # No ad-hoc epic for the repo is an empty list and exit 0, not an error.
    assert rc == 0
    cur.assert_not_called()
    dotgithub_exists.assert_called_once_with("org", ".github")
    items.assert_called_once_with("org/.github", stops=ANY, repo="org/no-adhoc-yet", roots=None)
    assert seen == ["org"]
    assert capsys.readouterr().out == (
        "adhoc queue for no-adhoc-yet in org/.github: 0 open task(s)\n"
    )


@pytest.mark.parametrize(
    "exc",
    [
        github.GitHubAPIError(1, ["gh", "api", "graphql"], "", "HTTP 502"),
        ValueError("the open epic + ad-hoc issues of org/.github reached its 1000-row limit"),
        epics.NativeBlockersReadError("org/tool#3 has 2 native blockers but only 1 could be read"),
    ],
)
def test_vrg_queue_adhoc_read_failure_exits_1(
    capsys: pytest.CaptureFixture[str], exc: Exception
) -> None:
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch(f"{_MOD}.queue_view.adhoc_items", side_effect=exc),
    ):
        rc = main(["adhoc"])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"vrg-queue: adhoc queue for org in org/.github could not be read: {exc}\n"
    )


def test_vrg_queue_adhoc_missing_token_keeps_the_guided_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exc = github.MissingGitHubTokenError(1, ["gh", "api"], "", "no token")
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch(f"{_MOD}.queue_view.adhoc_items", side_effect=exc),
        pytest.raises(SystemExit) as excinfo,
    ):
        main(["adhoc"])
    assert excinfo.value.code == 1
    assert capsys.readouterr().err.startswith("vrg-queue: no GitHub token available.")


def test_vrg_queue_adhoc_passes_roots() -> None:
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch(f"{_MOD}.queue_view.adhoc_items", return_value=[]) as items,
    ):
        assert main(["adhoc", "--root", "/a", "--root", "/b"]) == 0
    items.assert_called_once_with(
        "org/.github", stops=ANY, repo=None, roots=[Path("/a"), Path("/b")]
    )


def test_vrg_queue_root_only_applies_to_adhoc(capsys: pytest.CaptureFixture[str]) -> None:
    with patch(f"{_MOD}.github.current_repo", return_value="org/tool"):
        assert main(["intake", "--root", "/a"]) == 1
    assert capsys.readouterr().err == "vrg-queue: --root applies only to adhoc and hoshin\n"


def test_vrg_queue_bare_root_reaches_current_repo_first() -> None:
    # A bare run with --root resolves the current repo before refusing --root (as before
    # operations was dispatched ahead of it): a failing current_repo() propagates.
    with (
        patch(f"{_MOD}.github.current_repo", side_effect=RuntimeError("no current repo")),
        pytest.raises(RuntimeError, match="no current repo"),
    ):
        main(["--root", "/a"])


def test_vrg_queue_adhoc_no_repo_roots_fails(capsys: pytest.CaptureFixture[str]) -> None:
    # No --root on a platform with no default: the RepoSetError message, exit 1.
    msg = "no default repo set on the physical host. Pass --root DIR for each projects directory."
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch(
            "vergil_tooling.lib.queue_view.adhoc_items",
            side_effect=live_branches.RepoSetError(msg),
        ),
    ):
        assert main(["adhoc"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert (
        captured.err == f"vrg-queue: adhoc queue for org in org/.github could not be read: {msg}\n"
    )


def test_vrg_queue_adhoc_repo_without_clone_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    exc = in_flight.InFlightError("org/tool has open ad-hoc tasks but no main clone under /r")
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch(f"{_MOD}.queue_view.adhoc_items", side_effect=exc),
    ):
        assert main(["adhoc", "--root", "/r"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "no main clone under /r" in captured.err


# -- vrg-queue hoshin -------------------------------------------------------------

_HOSHIN_ITEM = AdhocItem(
    ref=IssueRef("vergil-project", "docs", 7),
    title="Logbook: 2026-11-18",
    created_at="2026-11-18T00:00:00Z",
    kind="task",
    blocked_by=(),
    state="in-flight",
    marks=("worktree",),
    disposition="resume",
)


def test_parse_args_accepts_hoshin() -> None:
    assert parse_args(["hoshin"]).queue == "hoshin"


def test_vrg_queue_hoshin_json(
    capsys: pytest.CaptureFixture[str], dotgithub_exists: MagicMock
) -> None:
    seen: list[str | None] = []

    def _items(
        home: str, *, stops: trust.BatchStops, repo: str | None = None, roots: Any = None
    ) -> list[AdhocItem]:
        seen.append(github._target_org.get())
        return [_HOSHIN_ITEM]

    with (
        patch(f"{_MOD}.github.current_repo") as cur,
        patch(f"{_MOD}.queue_view.adhoc_items") as adhoc,
        patch(f"{_MOD}.queue_view.hoshin_items", side_effect=_items) as items,
    ):
        rc = main(
            ["hoshin", "--json", "--repo", "vergil-project/docs", "--root", "/r"],
        )
    assert rc == 0
    cur.assert_not_called()
    # The hoshin home is the org's .github.
    dotgithub_exists.assert_called_once_with("vergil-project", ".github")
    adhoc.assert_not_called()
    items.assert_called_once_with(
        "vergil-project/.github", stops=ANY, repo="vergil-project/docs", roots=[Path("/r")]
    )
    assert seen == ["vergil-project"]
    assert json.loads(capsys.readouterr().out) == {
        "tasks": queue_view.adhoc_to_json([_HOSHIN_ITEM]),
        "owned_repos": [],
    }


def test_vrg_queue_hoshin_text(
    capsys: pytest.CaptureFixture[str], dotgithub_exists: MagicMock
) -> None:
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch(f"{_MOD}.queue_view.hoshin_items", return_value=[_HOSHIN_ITEM]) as items,
    ):
        assert main(["hoshin"]) == 0
    items.assert_called_once_with("org/.github", stops=ANY, repo=None, roots=None)
    dotgithub_exists.assert_called_with("org", ".github")
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "hoshin queue for org in org/.github: 1 open task(s)"
    assert lines[1].startswith("vergil-project/docs#7  ")
    assert lines[1].endswith("in-flight  task  Logbook: 2026-11-18  — resume: worktree")
    assert len(lines) == 2


def test_vrg_queue_hoshin_no_epic_is_empty(capsys: pytest.CaptureFixture[str]) -> None:
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch(f"{_MOD}.queue_view.hoshin_items", return_value=[]),
    ):
        assert main(["hoshin"]) == 0
    assert capsys.readouterr().out == "hoshin queue for org in org/.github: 0 open task(s)\n"


def test_vrg_queue_hoshin_read_failure_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    exc = github.GitHubAPIError(1, ["gh", "api", "graphql"], "", "HTTP 502")
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch(f"{_MOD}.queue_view.hoshin_items", side_effect=exc),
    ):
        assert main(["hoshin"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"vrg-queue: hoshin queue for org in org/.github could not be read: {exc}\n"
    )


def _owned_row(**changes: Any) -> RepoStatus:
    """An owned repo's row as ``repo_owner.status`` gives it: held, readable, open, 3 days old."""
    row: dict[str, Any] = {
        "repo": "vergil-project/docs",
        "owned": True,
        "epic": "vergil-project/.github#1818",
        "task": "vergil-project/docs#7",
        "group": ("vergil-project/docs",),
        "run": RunIdentity(identity="human", host="mac.local", run_dir="/r", token="t"),
        "taken_at": "2026-11-26T00:00:00Z",
        "age_secs": 259200,
        "stale": False,
        "stale_reason": "task and epic open",
        "error": "",
    }
    row.update(changes)
    return RepoStatus(**row)


def test_hoshin_json_owned_repos(capsys: pytest.CaptureFixture[str]) -> None:
    owned = [_owned_row(stale=True, stale_reason="task closed", age_secs=7200)]
    with (
        patch(f"{_MOD}.queue_view.hoshin_items", return_value=[_HOSHIN_ITEM]),
        patch(f"{_MOD}.queue_view.owned_repos", return_value=owned) as found,
    ):
        rc = main(["hoshin", "--json", "--repo", "vergil-project/docs", "--root", "/r"])
    assert rc == 0
    found.assert_called_once_with("vergil-project/docs", [Path("/r")], now=ANY)
    assert json.loads(capsys.readouterr().out) == {
        "tasks": queue_view.adhoc_to_json([_HOSHIN_ITEM]),
        "owned_repos": [
            {
                "repo": "vergil-project/docs",
                "epic": "vergil-project/.github#1818",
                "task": "vergil-project/docs#7",
                "age_secs": 7200,
                "stale": True,
                "stale_reason": "task closed",
                "error": "",
            }
        ],
    }


def test_hoshin_flags_stale(capsys: pytest.CaptureFixture[str]) -> None:
    owned = [
        _owned_row(stale=True, stale_reason="task closed", age_secs=7200),
        _owned_row(repo="org/fresh"),
        _owned_row(repo="org/unknown", stale=None, stale_reason="", error="no state"),
        _owned_row(
            repo="org/held",
            epic="",
            task="",
            group=(),
            run=None,
            age_secs=None,
            stale=False,
            stale_reason="unreadable",
            error="not JSON",
        ),
        _owned_row(
            repo="org/broken",
            owned=None,
            epic="",
            task="",
            group=(),
            run=None,
            age_secs=None,
            stale=None,
            stale_reason="",
            error="HTTP 502",
        ),
    ]
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch(f"{_MOD}.queue_view.hoshin_items", return_value=[_HOSHIN_ITEM]),
        patch(f"{_MOD}.queue_view.owned_repos", return_value=owned),
    ):
        assert main(["hoshin"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[2:] == [
        "owned repos: 5",
        "! vergil-project/docs: owned by vergil-project/.github#1818 for vergil-project/docs#7, "
        "age 2h, stale: yes (task closed)",
        "  org/fresh: owned by vergil-project/.github#1818 for vergil-project/docs#7, "
        "age 3d, stale: no (task and epic open)",
        "! org/unknown: owned by vergil-project/.github#1818 for vergil-project/docs#7, "
        "age 3d, stale: unknown (no state)",
        "! org/held: held, unreadable: not JSON",
        "! org/broken: error: HTTP 502",
    ]


def test_vrg_queue_hoshin_owned_failure_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    exc = RepoOwnerError("cannot check for org/.github, the org's home: HTTP 500")
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch(f"{_MOD}.queue_view.hoshin_items", return_value=[_HOSHIN_ITEM]),
        patch(f"{_MOD}.queue_view.owned_repos", side_effect=exc),
    ):
        assert main(["hoshin", "--json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"vrg-queue: hoshin queue for org in org/.github could not be read: {exc}\n"
    )


# -- task views: per-task stops on an untrusted body (#4971) ------------------------

_UNTRUSTED_TASK = trust.Skipped(
    "org/tool", 3, "edit", "drive-by", "2026-11-01T00:00:00Z", "body", trust.UNTRUSTED
)
_UNREADABLE_TASK = trust.Skipped("org/tool", 4, "issue", None, "", "body", trust.READ_FAILURE)
_TASK_DETAIL = "cannot read who wrote the content (read_issue org/tool#4): the body is missing"


def _stopping_tasks(*items: AdhocItem) -> Any:
    """A task view listing *items* that stops org/tool#3 (untrusted) and #4 (unreadable)."""

    def view(
        _home: str, *, stops: trust.BatchStops, repo: str | None = None, roots: Any = None
    ) -> list[AdhocItem]:
        stops.add(_UNTRUSTED_TASK, trust.UNTRUSTED)
        stops.add(_UNREADABLE_TASK, trust.READ_FAILURE, detail=_TASK_DETAIL)
        return list(items)

    return view


def _run_tasks(
    capsys: pytest.CaptureFixture[str], argv: list[str], view: Any
) -> tuple[int, str, str]:
    target = "hoshin_items" if argv[0] == "hoshin" else "adhoc_items"
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch(f"{_MOD}.queue_view.{target}", side_effect=view),
    ):
        rc = main(argv)
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


@pytest.mark.parametrize("view", ["adhoc", "hoshin"])
def test_task_view_text_lists_the_rest_and_the_stops(
    capsys: pytest.CaptureFixture[str], view: str
) -> None:
    rc, out, err = _run_tasks(capsys, [view], _stopping_tasks(_ADHOC_ITEM))
    assert rc == 1
    lines = out.splitlines()
    assert lines[0] == f"{view} queue for org in org/.github: 3 open task(s), 2 stopped"
    assert lines[1].startswith("org/tool#8  ")
    assert lines[2:] == [
        "org/tool#3  stopped: its body is untrusted (see stderr)",
        "org/tool#4  stopped: its body could not be read (see stderr)",
    ]
    assert err.splitlines() == [
        "stopped: org/tool#3 edit drive-by at 2026-11-01T00:00:00Z on body (untrusted)",
        f"stopped on a read failure: org/tool#4 on body: {_TASK_DETAIL}",
    ]


@pytest.mark.parametrize("view", ["adhoc", "hoshin"])
def test_task_view_json_with_a_stop_prints_nothing(
    capsys: pytest.CaptureFixture[str], view: str
) -> None:
    rc, out, err = _run_tasks(capsys, [view, "--json"], _stopping_tasks(_ADHOC_ITEM))
    assert rc == 1
    assert out == ""
    assert err.splitlines()[-1] == (
        f"vrg-queue: {view} queue for org in org/.github: 2 item(s) stopped, so no JSON "
        "is printed (a list without them is not the whole queue)"
    )


def test_task_view_under_actions_never_names_an_untrusted_stop(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    rc, out, err = _run_tasks(capsys, ["adhoc"], _stopping_tasks())
    assert rc == 1
    assert out.splitlines() == [
        "adhoc queue for org in org/.github: 2 open task(s), 2 stopped",
        "org/tool#4  stopped: its body could not be read (see stderr)",
    ]
    assert err.splitlines() == [
        "stopped 2 item(s) (read-failure: 1, untrusted: 1)",
        "stopped on a read failure: org/tool#4",
    ]
    assert "org/tool#3" not in out + err
    assert "drive-by" not in out + err


def test_task_view_without_stops_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = _run_tasks(capsys, ["hoshin"], lambda _h, **_k: [_HOSHIN_ITEM])
    assert rc == 0
    assert out.splitlines()[0] == "hoshin queue for org in org/.github: 1 open task(s)"
    assert err == ""


# -- epic size: exit 2, --sort, --size --------------------------------------------


def _planning_item(number: int, created_at: str, size: SizeRecord, note: str = "") -> QueueItem:
    return QueueItem(
        ref=IssueRef("org", ".github", number),
        title=f"plan {number}",
        created_at=created_at,
        state="waiting",
        note=note,
        epic=None,
        size=size,
    )


_S3 = _planning_item(1, "2026-09-01T00:00:00Z", SizeRecord("S", 3, "high", None))
_M14 = _planning_item(2, "2026-01-01T00:00:00Z", SizeRecord("M", 14, "med", None))
_UNSIZED = _planning_item(3, "2026-05-01T00:00:00Z", SizeRecord(None, None, None, None))
_ERROR = "label epic-size:M without a sizing comment"
_IN_ERROR = _planning_item(
    4, "2026-03-01T00:00:00Z", SizeRecord(None, None, None, _ERROR), f"size: {_ERROR}"
)


def _run(
    capsys: pytest.CaptureFixture[str], argv: list[str], views: dict[str, Any]
) -> tuple[int, str, str]:
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch.dict(f"{_MOD}._VIEWS", views),
    ):
        rc = main(argv)
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def _planning_view(*items: QueueItem) -> dict[str, Any]:
    return {"planning": lambda _h, _n, **_k: list(items)}


def test_exit_2_on_size_error(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = _run(capsys, ["planning"], _planning_view(_S3, _IN_ERROR))
    assert rc == 2
    lines = out.splitlines()
    assert lines[0] == "planning queue for org in org/.github: 2 open item(s)"
    assert "  !  waiting  plan 4  — size: " in lines[1]
    assert "  S/3  waiting  plan 1" in lines[2]
    assert err == f"vrg-queue: org/.github#4: {_ERROR}\n"
    rc, out, err = _run(capsys, ["planning", "--json"], _planning_view(_S3, _IN_ERROR))
    assert rc == 2
    data = json.loads(out)
    assert [row["ref"]["number"] for row in data] == [4, 1]
    assert data[0]["size_error"] == _ERROR
    assert data[1]["epic_size"] == "S"
    assert err == f"vrg-queue: org/.github#4: {_ERROR}\n"


def test_exit_2_on_deferred_size_error(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = _run(capsys, ["deferred"], {"deferred": lambda _h, _n, **_k: [_IN_ERROR]})
    assert rc == 2
    assert "  !  waiting  plan 4" in out
    assert err == f"vrg-queue: org/.github#4: {_ERROR}\n"


def test_exit_0_when_clean(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = _run(capsys, ["planning"], _planning_view(_S3, _UNSIZED))
    assert rc == 0
    assert err == ""
    assert "  ?  waiting  plan 3" in out


def test_bare_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    views = {
        "intake": lambda _h, _n, **_k: [_ITEM],
        "planning": lambda _h, _n, **_k: [_IN_ERROR, _S3],
        "deferred": lambda _h, _n, **_k: [],
    }
    rc, out, err = _run(capsys, [], views)
    assert rc == 2
    assert "plan 4" in out
    assert err == f"vrg-queue: org/.github#4: {_ERROR}\n"
    rc, out, err = _run(capsys, ["--json"], views)
    assert rc == 2
    assert json.loads(out)["planning"][0]["size_error"] == _ERROR
    assert err == f"vrg-queue: org/.github#4: {_ERROR}\n"


def test_bare_text_failure_beats_size_error(capsys: pytest.CaptureFixture[str]) -> None:
    views = {
        "intake": lambda _h, _n, **_k: [],
        "planning": lambda _h, _n, **_k: [_IN_ERROR],
        "deferred": _failing(ValueError("bad row")),
    }
    rc, out, err = _run(capsys, [], views)
    assert rc == 1
    assert "plan 4" in out
    assert f"vrg-queue: org/.github#4: {_ERROR}" in err
    assert "deferred queue for org in org/.github could not be read: bad row" in err


def test_bare_json_failure_beats_size_error(capsys: pytest.CaptureFixture[str]) -> None:
    views = {
        "intake": lambda _h, _n, **_k: [],
        "planning": lambda _h, _n, **_k: [_IN_ERROR],
        "deferred": _failing(ValueError("bad row")),
    }
    rc, out, err = _run(capsys, ["--json"], views)
    assert rc == 1
    assert out == ""
    assert err == "vrg-queue: deferred queue for org in org/.github could not be read: bad row\n"


def test_sort_size_and_tasks(capsys: pytest.CaptureFixture[str]) -> None:
    items = (_S3, _M14, _UNSIZED, _IN_ERROR)
    rc, out, _err = _run(capsys, ["planning", "--sort", "size", "--json"], _planning_view(*items))
    assert rc == 2
    assert [row["ref"]["number"] for row in json.loads(out)] == [1, 2, 3, 4]
    rc, out, _err = _run(capsys, ["planning", "--json"], _planning_view(*items))
    # The default is age, oldest first.
    assert [row["ref"]["number"] for row in json.loads(out)] == [2, 4, 3, 1]
    rc, out, _err = _run(capsys, ["planning", "--sort", "tasks", "--json"], _planning_view(*items))
    assert [row["ref"]["number"] for row in json.loads(out)] == [1, 2, 3, 4]


@pytest.mark.parametrize(
    "argv",
    [
        ["deferred", "--sort", "size"],
        ["intake", "--size", "S"],
        ["adhoc", "--sort", "age"],
        ["--size", "S"],
        ["--sort", "tasks"],
    ],
)
def test_sort_and_size_only_with_planning(
    capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    with patch(f"{_MOD}.github.current_repo") as cur:
        rc = main(argv)
    captured = capsys.readouterr()
    out, err = captured.out, captured.err
    assert rc == 1
    assert out == ""
    flag = "--sort" if "--sort" in argv else "--size"
    assert err == f"vrg-queue: {flag} applies only to planning\n"
    cur.assert_not_called()


def test_unknown_size_token(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["planning", "--size", "S,medium"])
    captured = capsys.readouterr()
    out, err = captured.out, captured.err
    assert rc == 1
    assert out == ""
    assert err.startswith("vrg-queue: --size: unknown size 'medium'")


@pytest.mark.parametrize(
    "argv", [["planning", "--sort", "bogus"], ["planning", "--bogus"], ["triage"]]
)
def test_usage_errors_exit_1(capsys: pytest.CaptureFixture[str], argv: list[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(argv)
    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert "usage: vrg-queue" in err
    assert "vrg-queue: error:" in err


def test_filtered_header(capsys: pytest.CaptureFixture[str]) -> None:
    items = (_S3, _M14, _UNSIZED, _IN_ERROR)
    rc, out, err = _run(capsys, ["planning", "--size", "S"], _planning_view(*items))
    assert rc == 2
    lines = out.splitlines()
    assert lines[0] == "planning queue for org in org/.github: 4 open item(s), 2 shown"
    assert len(lines) == 3
    assert "plan 4" in lines[1]
    assert "plan 1" in lines[2]
    assert err == f"vrg-queue: org/.github#4: {_ERROR}\n"
    rc, out, _err = _run(
        capsys, ["planning", "--size", "S,unsized", "--json"], _planning_view(*items)
    )
    assert [row["ref"]["number"] for row in json.loads(out)] == [4, 3, 1]


def test_unfiltered_header_has_no_shown_count(capsys: pytest.CaptureFixture[str]) -> None:
    _rc, out, _err = _run(capsys, ["planning"], _planning_view(_S3))
    assert out.splitlines()[0] == "planning queue for org in org/.github: 1 open item(s)"


@pytest.mark.parametrize("argv", [["planning"], ["deferred"]])
def test_trusted_authors_missing_fails(capsys: pytest.CaptureFixture[str], argv: list[str]) -> None:
    msg = "trusted authors are not configured: no /x and no [trusted_authors] stanza in /y"
    exc = trusted_authors.TrustedAuthorsNotConfiguredError(msg)
    rc, out, err = _run(capsys, argv, {argv[0]: _failing(exc)})
    assert rc == 1
    assert out == ""
    assert err == f"vrg-queue: {argv[0]} queue for org in org/.github could not be read: {msg}\n"


def test_trusted_authors_missing_fails_through_the_real_view(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exc = trusted_authors.TrustedAuthorsNotConfiguredError("trusted authors are not configured")
    with (
        patch(f"{_MOD}.github.current_repo", return_value="org/tool"),
        patch("vergil_tooling.lib.queue_view.load_trusted_authors", side_effect=exc),
    ):
        rc = main(["planning"])
    captured = capsys.readouterr()
    out, err = captured.out, captured.err
    assert rc == 1
    assert out == ""
    assert err == (
        "vrg-queue: planning queue for org in org/.github could not be read: "
        "trusted authors are not configured\n"
    )


# -- per-item stops (spec §5.3 of epic vergil-project/.github#1467; #4966) ---------

_DETAIL = "cannot read who wrote the content (read_issue org/.github#9): the comments is missing"
_STOP_LINE = f"stopped on a read failure: org/.github#9 on comments: {_DETAIL}"
_STOPPED_OUT = "org/.github#9  stopped: its comments could not be read (see stderr)"


def _stopping(*items: QueueItem) -> Any:
    """A view listing *items* that stops org/.github#9 on a read failure."""

    def view(_home: str, _name: str, *, stops: trust.BatchStops) -> list[QueueItem]:
        stop = trust.Skipped("org/.github", 9, "issue", None, "", "comments", trust.READ_FAILURE)
        stops.add(stop, trust.READ_FAILURE, detail=_DETAIL)
        return list(items)

    return view


def _no_json_line(queue: str) -> str:
    return (
        f"vrg-queue: {queue} queue for org in org/.github: 1 item(s) stopped, so no JSON "
        "is printed (a list without them is not the whole queue)"
    )


def test_named_text_lists_the_rest_and_the_stop(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = _run(capsys, ["planning"], {"planning": _stopping(_S3)})
    assert rc == 1
    lines = out.splitlines()
    assert lines[0] == "planning queue for org in org/.github: 2 open item(s), 1 stopped"
    assert "  S/3  waiting  plan 1" in lines[1]
    assert lines[2] == _STOPPED_OUT
    assert len(lines) == 3
    assert err == f"{_STOP_LINE}\n"


def test_named_json_with_a_stop_prints_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = _run(capsys, ["intake", "--json"], {"intake": _stopping(_ITEM)})
    assert rc == 1
    assert out == ""
    assert err.splitlines() == [_STOP_LINE, _no_json_line("intake")]


def test_stop_beats_size_error(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = _run(capsys, ["deferred"], {"deferred": _stopping(_IN_ERROR)})
    assert rc == 1
    assert "  !  waiting  plan 4" in out
    assert err.splitlines() == [_STOP_LINE, f"vrg-queue: org/.github#4: {_ERROR}"]


def test_filtered_header_counts_stops_before_shown(capsys: pytest.CaptureFixture[str]) -> None:
    views = {"planning": _stopping(_S3, _M14)}
    rc, out, _err = _run(capsys, ["planning", "--size", "M"], views)
    assert rc == 1
    lines = out.splitlines()
    assert lines[0] == "planning queue for org in org/.github: 3 open item(s), 1 stopped, 1 shown"
    assert "  M/14  waiting  plan 2" in lines[1]
    assert lines[2] == _STOPPED_OUT


def test_bare_text_lists_every_queue_with_its_stop(capsys: pytest.CaptureFixture[str]) -> None:
    views = {
        "intake": lambda _h, _n, **_k: [_ITEM],
        "planning": _stopping(),
        "deferred": lambda _h, _n, **_k: [_DEFERRED_ITEM],
    }
    rc, out, err = _run(capsys, [], views)
    assert rc == 1
    lines = out.splitlines()
    assert lines[0] == "intake queue for org in org/.github: 1 open item(s)"
    assert lines[3] == "planning queue for org in org/.github: 1 open item(s), 1 stopped"
    assert lines[4] == _STOPPED_OUT
    assert lines[6] == "deferred queue for org in org/.github: 1 open item(s)"
    assert err == f"{_STOP_LINE}\n"


def test_bare_json_with_a_stop_prints_no_partial_object(
    capsys: pytest.CaptureFixture[str],
) -> None:
    views = {
        "intake": lambda _h, _n, **_k: [_ITEM],
        "planning": _failing(ValueError("bad row")),
        "deferred": _stopping(_DEFERRED_ITEM),
    }
    rc, out, err = _run(capsys, ["--json"], views)
    assert rc == 1
    assert out == ""
    assert err.splitlines() == [
        "vrg-queue: planning queue for org in org/.github could not be read: bad row",
        _STOP_LINE,
        _no_json_line("deferred"),
    ]


_UNTRUSTED_PLAN = trust.Skipped(
    "org/.github", 7, "issue", "drive-by", "2026-11-01T00:00:00Z", "body", trust.UNTRUSTED
)


def _untrusted_body(*items: QueueItem) -> Any:
    """A planning view listing *items* that stops org/.github#7 on its untrusted body."""

    def view(_home: str, _name: str, *, stops: trust.BatchStops) -> list[QueueItem]:
        stops.add(_UNTRUSTED_PLAN, trust.UNTRUSTED)
        return list(items)

    return view


def test_planning_untrusted_body_text_and_json(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = _run(capsys, ["planning"], {"planning": _untrusted_body(_S3)})
    assert rc == 1
    lines = out.splitlines()
    assert lines[0] == "planning queue for org in org/.github: 2 open item(s), 1 stopped"
    assert lines[-1] == "org/.github#7  stopped: its body is untrusted (see stderr)"
    stop = "stopped: org/.github#7 issue drive-by at 2026-11-01T00:00:00Z on body (untrusted)"
    assert err == f"{stop}\n"
    rc, out, err = _run(capsys, ["planning", "--json"], {"planning": _untrusted_body(_S3)})
    assert rc == 1
    assert out == ""
    assert err.splitlines() == [stop, _no_json_line("planning")]


def test_planning_untrusted_body_under_actions_is_counted_only(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    rc, out, err = _run(capsys, ["planning"], {"planning": _untrusted_body(_S3)})
    assert rc == 1
    assert out.splitlines()[0] == "planning queue for org in org/.github: 2 open item(s), 1 stopped"
    assert err.splitlines() == ["stopped 1 item(s) (untrusted: 1)"]
    assert "org/.github#7" not in out + err
    assert "drive-by" not in out + err


def test_stops_under_actions_count_and_list_refs(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    rc, out, err = _run(capsys, ["planning"], {"planning": _stopping(_S3)})
    assert rc == 1
    assert _STOPPED_OUT in out.splitlines()
    assert err.splitlines() == [
        "stopped 1 item(s) (read-failure: 1)",
        "stopped on a read failure: org/.github#9",
    ]


# --- vrg-queue operations -----------------------------------------------------

_OPS_ORG = "vergil-project"
_OPS_NOW = datetime(2026, 11, 30, 6, 0, tzinfo=UTC)
_OPS_FIRST = datetime(2026, 11, 28, 6, 0, tzinfo=UTC)
_OPS_AUTHORS = trusted_authors.TrustedAuthors(
    human=(), agents=(), orgs={_OPS_ORG: trusted_authors.OrgConfig("vergil-app")}
)
_OPS_EPIC = IssueRef(_OPS_ORG, ".github", 1541)
_OPS_FIX = IssueRef(_OPS_ORG, "docs", 42)
_OPS_TRIAGE = ops_queue.Triage(
    date(2026, 11, 29), datetime(2026, 11, 29, 9, 12, tzinfo=UTC), "fix-task", _OPS_FIX
)
_OPS_ROW = ops_queue.OpsRow(
    org=_OPS_ORG,
    ref=IssueRef(_OPS_ORG, "docs", 9),
    job="nightly",
    state="failing",
    failures=2,
    cancels=0,
    recoveries=1,
    first_report=_OPS_FIRST,
    latest_report=_OPS_NOW,
    run_url="https://github.com/vergil-project/docs/actions/runs/1",
    triage=_OPS_TRIAGE,
    occurrences=2,
    occurrences_skipped=0,
)
_OPS_OTHER = ops_queue.OtherItem(
    _OPS_ORG,
    IssueRef(_OPS_ORG, ".github", 1600),
    "hand-filed",
    datetime(2026, 11, 20, 10, 0, tzinfo=UTC),
)
_OPS_STATUS = ops_queue.OrgStatus(_OPS_ORG, True, None, 2, _OPS_EPIC, date(2026, 11, 30))
_OPS_UNREAD = ops_queue.OrgStatus(_OPS_ORG, False, "GitHub API error", 0, None, None)
_OPS_DUPLICATE = ops_queue.OpsFlag(
    "duplicate",
    _OPS_ORG,
    IssueRef(_OPS_ORG, "docs", 10),
    IssueRef(_OPS_ORG, "docs", 9),
    None,
)
_OPS_NOT_READ_ITEM = ops_queue.OpsFlag(
    "not read",
    _OPS_ORG,
    IssueRef(_OPS_ORG, "docs", 11),
    None,
    "the report could not be read",
)


def _ops_queue(
    *,
    rows: tuple[ops_queue.OpsRow, ...] = (),
    others: tuple[ops_queue.OtherItem, ...] = (),
    flags: tuple[ops_queue.OpsFlag, ...] = (),
    orgs: tuple[ops_queue.OrgStatus, ...] = (_OPS_STATUS,),
) -> ops_queue.OpsQueue:
    return ops_queue.OpsQueue(rows, others, flags, orgs)


def _ops(
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    *,
    queue: ops_queue.OpsQueue | None = None,
    authors: trusted_authors.TrustedAuthors = _OPS_AUTHORS,
    load_error: Exception | None = None,
) -> tuple[int, str, str, MagicMock | AsyncMock]:
    """Run ``vrg-queue`` with *argv*; the read is patched to return *queue*, the clock is fixed."""
    with (
        patch(f"{_MOD}.datetime") as clock,
        patch.object(
            trusted_authors,
            "load_trusted_authors",
            return_value=authors,
            side_effect=load_error,
        ),
        patch.object(ops_queue, "read_operations", return_value=queue) as read,
        patch(f"{_MOD}.github.current_repo", side_effect=AssertionError("no current repo")),
    ):
        clock.now.return_value = _OPS_NOW
        rc = main(argv)
    captured = capsys.readouterr()
    return rc, captured.out, captured.err, read


def test_operations_json_row_fields(capsys: pytest.CaptureFixture[str]) -> None:
    queue = _ops_queue(rows=(_OPS_ROW,), others=(_OPS_OTHER,), flags=(_OPS_DUPLICATE,))
    rc, out, err, read = _ops(capsys, ["operations", "--json"], queue=queue)
    assert rc == 2
    assert err == ""
    read.assert_called_once_with([_OPS_ORG], now=_OPS_NOW, authors=_OPS_AUTHORS)
    assert json.loads(out) == {
        "orgs": [
            {
                "org": _OPS_ORG,
                "status": "read",
                "error": None,
                "open": 2,
                "epic": {"owner": _OPS_ORG, "repo": ".github", "number": 1541},
                "weekly_check": "2026-11-30",
            }
        ],
        "flags": [
            {
                "kind": "duplicate",
                "org": _OPS_ORG,
                "ref": {"owner": _OPS_ORG, "repo": "docs", "number": 10},
                "related": {"owner": _OPS_ORG, "repo": "docs", "number": 9},
                "error": None,
            }
        ],
        "rows": [
            {
                "org": _OPS_ORG,
                "ref": {"owner": _OPS_ORG, "repo": "docs", "number": 9},
                "job": "nightly",
                "state": "failing",
                "failures": 2,
                "cancels": 0,
                "recoveries": 1,
                "first_report": "2026-11-28T06:00:00Z",
                "latest_report": "2026-11-30T06:00:00Z",
                "age_days": 2,
                "run_url": "https://github.com/vergil-project/docs/actions/runs/1",
                "triage": {
                    "date": "2026-11-29",
                    "at": "2026-11-29T09:12:00Z",
                    "outcome": "fix-task",
                    "fix_task": {"owner": _OPS_ORG, "repo": "docs", "number": 42},
                },
                "occurrences": 2,
                "occurrences_skipped": 0,
            }
        ],
        "others": [
            {
                "org": _OPS_ORG,
                "ref": {"owner": _OPS_ORG, "repo": ".github", "number": 1600},
                "title": "hand-filed",
                "created_at": "2026-11-20T10:00:00Z",
            }
        ],
    }


def test_operations_age_days(capsys: pytest.CaptureFixture[str]) -> None:
    # 2 days and 23 hours before now is still 2 whole days old.
    row = replace(_OPS_ROW, first_report=datetime(2026, 11, 27, 7, 0, tzinfo=UTC))
    rc, out, _err, _read = _ops(capsys, ["operations", "--json"], queue=_ops_queue(rows=(row,)))
    assert rc == 0
    assert json.loads(out)["rows"][0]["age_days"] == 2


def test_operations_exit_0_clean(capsys: pytest.CaptureFixture[str]) -> None:
    clean = ops_queue.OrgStatus(_OPS_ORG, True, None, 0, _OPS_EPIC, None)
    rc, out, err, _read = _ops(capsys, ["operations"], queue=_ops_queue(orgs=(clean,)))
    assert rc == 0
    assert out == "vergil-project: no open items\n"
    assert err == ""


def test_operations_exit_2_flags(capsys: pytest.CaptureFixture[str]) -> None:
    queue = _ops_queue(flags=(_OPS_DUPLICATE,))
    rc, _out, _err, _read = _ops(capsys, ["operations"], queue=queue)
    assert rc == 2


@pytest.mark.parametrize(
    "queue",
    [
        pytest.param(_ops_queue(orgs=(_OPS_UNREAD,)), id="org-not-read"),
        pytest.param(_ops_queue(orgs=(_OPS_UNREAD,), flags=(_OPS_DUPLICATE,)), id="with-flags"),
        pytest.param(_ops_queue(flags=(_OPS_NOT_READ_ITEM,)), id="item-not-read-in-read-org"),
        pytest.param(
            _ops_queue(flags=(_OPS_DUPLICATE, _OPS_NOT_READ_ITEM)),
            id="item-not-read-beside-flags",
        ),
    ],
)
def test_operations_exit_1_not_read(capsys: pytest.CaptureFixture[str], queue: Any) -> None:
    rc, _out, _err, _read = _ops(capsys, ["operations"], queue=queue)
    assert rc == 1


def test_operations_json_printed_on_exit_1(capsys: pytest.CaptureFixture[str]) -> None:
    other_unread = ops_queue.OrgStatus("other-org", False, "GitHub API error", 0, None, None)
    no_triage = replace(_OPS_ROW, ref=IssueRef(_OPS_ORG, "docs", 12), triage=None)
    queue = _ops_queue(
        rows=(_OPS_ROW, no_triage),
        orgs=(_OPS_STATUS, other_unread),
        flags=(ops_queue.OpsFlag("not read", "other-org", None, None, "GitHub API error"),),
    )
    rc, out, err, _read = _ops(capsys, ["operations", "--json"], queue=queue)
    assert rc == 1
    assert err == ""
    data = json.loads(out)
    assert [row["ref"]["number"] for row in data["rows"]] == [9, 12]
    assert data["rows"][1]["triage"] is None
    assert data["orgs"][0]["status"] == "read"
    assert data["orgs"][1] == {
        "org": "other-org",
        "status": "not read",
        "error": "GitHub API error",
        "open": 0,
        "epic": None,
        "weekly_check": None,
    }


@pytest.mark.parametrize(
    "argv",
    [
        ["operations"],
        ["operations", "--json"],
        ["operations", "--repo", "vergil-project/docs"],
        ["operations", "--repo", "vergil-project/docs", "--json"],
    ],
)
def test_operations_no_json_before_scope(
    capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    exc = trusted_authors.TrustedAuthorsNotConfiguredError("trusted authors are not configured")
    rc, out, err, read = _ops(capsys, argv, load_error=exc)
    assert rc == 1
    assert out == ""
    assert err == ("vrg-queue: operations could not be read: trusted authors are not configured\n")
    read.assert_not_called()


def test_operations_invalid_trusted_authors_fails(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err, read = _ops(
        capsys, ["operations", "--json"], load_error=ValueError("orgs.x has no app")
    )
    assert rc == 1
    assert out == ""
    assert err == "vrg-queue: operations could not be read: orgs.x has no app\n"
    read.assert_not_called()


def test_operations_repo_narrows_to_owner(capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["operations", "--repo", "vergil-project/docs", "--json"]
    rc, _out, _err, read = _ops(capsys, argv, queue=_ops_queue())
    assert rc == 0
    read.assert_called_once_with([_OPS_ORG], now=_OPS_NOW, authors=_OPS_AUTHORS)


def test_operations_default_scope_is_vergil_orgs(capsys: pytest.CaptureFixture[str]) -> None:
    authors = trusted_authors.TrustedAuthors(
        human=(),
        agents=(),
        orgs={
            _OPS_ORG: trusted_authors.OrgConfig("vergil-app"),
            "other-org": trusted_authors.OrgConfig("other-app"),
        },
    )
    _rc, _out, _err, read = _ops(capsys, ["operations"], queue=_ops_queue(), authors=authors)
    read.assert_called_once_with([_OPS_ORG, "other-org"], now=_OPS_NOW, authors=authors)


def test_operations_needs_no_current_repo(capsys: pytest.CaptureFixture[str]) -> None:
    # _ops makes github.current_repo raise: the view must not reach it.
    rc, out, _err, read = _ops(capsys, ["operations", "--json"], queue=_ops_queue())
    assert rc == 0
    assert json.loads(out)["orgs"][0]["org"] == _OPS_ORG
    read.assert_called_once_with([_OPS_ORG], now=_OPS_NOW, authors=_OPS_AUTHORS)


@pytest.mark.parametrize(
    ("argv", "flag"),
    [
        (["operations", "--sort", "age"], "--sort"),
        (["operations", "--size", "S"], "--size"),
        (["operations", "--root", "/x"], "--root"),
    ],
)
def test_operations_refuses_sort_size_root(
    capsys: pytest.CaptureFixture[str], argv: list[str], flag: str
) -> None:
    rc, out, err, read = _ops(capsys, argv, queue=_ops_queue())
    assert rc == 1
    assert out == ""
    assert flag in err
    read.assert_not_called()


def test_operations_rejects_bare_repo(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err, read = _ops(capsys, ["operations", "--repo", "tool"], queue=_ops_queue())
    assert rc == 1
    assert out == ""
    assert err == "vrg-queue: --repo must be 'owner/repo' (got 'tool')\n"
    read.assert_not_called()


def test_operations_text_lists_flags_rows_others_and_orgs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Two failing rows (the newer report first, one with a watch triage and skipped
    # occurrences) and a recovered row with no triage.
    watched = replace(
        _OPS_ROW,
        ref=IssueRef(_OPS_ORG, "docs", 12),
        latest_report=datetime(2026, 11, 29, 6, 0, tzinfo=UTC),
        triage=ops_queue.Triage(
            date(2026, 11, 28), datetime(2026, 11, 28, 8, 0, tzinfo=UTC), "watch", None
        ),
        occurrences=3,
        occurrences_skipped=1,
    )
    recovered = replace(
        _OPS_ROW, ref=IssueRef(_OPS_ORG, "docs", 13), state="recovered", triage=None
    )
    quiet = ops_queue.OrgStatus("quiet-org", True, None, 0, None, None)
    dark = ops_queue.OrgStatus("dark-org", False, "GitHub API error", 0, None, None)
    no_epic = ops_queue.OpsFlag("no operations epic", _OPS_ORG, None, None, None)
    queue = _ops_queue(
        rows=(recovered, watched, _OPS_ROW),
        others=(_OPS_OTHER,),
        flags=(_OPS_DUPLICATE, _OPS_NOT_READ_ITEM, no_epic),
        orgs=(_OPS_STATUS, quiet, dark),
    )
    rc, out, err, _read = _ops(capsys, ["operations"], queue=queue)
    assert rc == 1
    assert err == ""
    lines = out.splitlines()
    assert lines[:3] == [
        "flag duplicate: vergil-project/docs#10 (duplicate of vergil-project/docs#9)",
        "flag not read: vergil-project/docs#11: the report could not be read",
        "flag no operations epic: vergil-project",
    ]
    # The table pads its columns, so each row is checked by its cells.
    assert lines[3].split()[:4] == ["issue", "job", "state", "failures"]
    assert lines[4].split()[:7] == [
        "vergil-project/docs#9",
        "nightly",
        "failing",
        "2",
        "0",
        "1",
        "2d",
    ]
    assert "2026-11-29 fix-task vergil-project/docs#42" in lines[4]
    assert lines[5].split()[:3] == ["vergil-project/docs#12", "nightly", "failing"]
    assert "3 (+1 skipped)" in lines[5]
    assert "2026-11-28 watch" in lines[5]
    assert lines[6].split()[:3] == ["vergil-project/docs#13", "nightly", "recovered"]
    assert lines[6].split()[-2:] == ["-", "https://github.com/vergil-project/docs/actions/runs/1"]
    assert lines[7] == "other: vergil-project/.github#1600  created 2026-11-20  hand-filed"
    assert lines[8:] == ["quiet-org: no open items", "dark-org: not read: GitHub API error"]


def test_bare_run_omits_operations(capsys: pytest.CaptureFixture[str]) -> None:
    views = {
        "intake": lambda _h, _n, **_k: [],
        "planning": lambda _h, _n, **_k: [],
        "deferred": lambda _h, _n, **_k: [],
    }
    with patch.object(ops_queue, "read_operations") as read:
        rc, out, _err = _run(capsys, [], views)
    assert rc == 0
    read.assert_not_called()
    assert "operations" not in out
    assert parse_args(["operations"]).queue == "operations"
