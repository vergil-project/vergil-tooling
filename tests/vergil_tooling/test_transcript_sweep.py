from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.planning_home_world import (
    configure_forge,
    forge_hosted_home,
    no_forge_configured,
)
from tests.vergil_tooling.transcript_world import (
    AUTHORS,
    NOW,
    World,
    install,
    make_paths,
    make_session,
    sid,
    workspace_slug,
)
from vergil_tooling.lib import epics, github, planning_home, session_store, trust, trusted_authors
from vergil_tooling.lib import transcript_sweep as ts
from vergil_tooling.lib.gh_version import GhVersionError
from vergil_tooling.lib.shared_paths import SharedPaths, SharedPathsError
from vergil_tooling.lib.trusted_authors import TrustedAuthorsNotConfiguredError

if TYPE_CHECKING:
    from vergil_tooling.lib.transcript_sweep import SweepReport

ORG = "org"


@pytest.fixture(autouse=True)
def _no_forge(monkeypatch: pytest.MonkeyPatch) -> None:
    """No forge is configured here, so the sweep reads GitHub as it always has."""
    no_forge_configured(monkeypatch)


@pytest.fixture()
def paths(tmp_path: Path) -> SharedPaths:
    return make_paths(tmp_path)


@pytest.fixture()
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    return install(monkeypatch)


def run(paths: SharedPaths, *, open_ids: set[str] | None = None, org: str = ORG) -> SweepReport:
    return ts.sweep(paths, org, now=NOW, open_ids=open_ids or set(), authors=AUTHORS)


def live(paths: SharedPaths, n: int) -> bool:
    return (paths.live_store / workspace_slug(paths) / f"{sid(n)}.jsonl").exists()


def archived_file(paths: SharedPaths, item: str, part: str, n: int) -> Path:
    return paths.archive_root / ORG / item / part / workspace_slug(paths) / f"{sid(n)}.jsonl"


def test_constants() -> None:
    assert ts.ARCHIVE_IDLE.total_seconds() == 24 * 3600
    assert ts.ADHOC_OLDER_IDLE.total_seconds() == 24 * 3600
    assert ts.ADHOC_NEWEST_IDLE.total_seconds() == 7 * 24 * 3600
    assert ts.REUSED_OLDER_IDLE.total_seconds() == 7 * 24 * 3600


def test_open_or_recent_session_untouched(paths: SharedPaths, world: World) -> None:
    world.add(7, state="CLOSED")
    make_session(paths, 1, "epic-implement-7:org/.github", 100)
    make_session(paths, 2, "epic-implement-7:org/.github", 23)
    report = run(paths, open_ids={sid(1)})
    assert live(paths, 1)
    assert live(paths, 2)
    assert world.status_reads == []
    assert report.archived == {}
    assert report.deleted == 0

    make_session(paths, 3, "epic-implement-7:org/.github", 25)
    report = run(paths, open_ids={sid(1)})
    assert not live(paths, 3)
    assert archived_file(paths, "epic-7", "implement", 3).is_file()
    assert live(paths, 1)
    assert live(paths, 2)
    assert list(report.archived) == ["epic-7"]
    assert report.archived["epic-7"][0] == 1


def test_closed_planning_issue_moved_under_epic(paths: SharedPaths, world: World) -> None:
    world.add(3, state="CLOSED", reason="completed", comments=["Planned as org/.github#9"])
    world.add(9, state="OPEN")
    make_session(paths, 1, "epic-create-3:org/.github", 30, sub={"subagents/a.jsonl": b"x\n"})
    report = run(paths)
    assert not live(paths, 1)
    assert archived_file(paths, "epic-9", "create", 1).is_file()
    assert report.archived["epic-9"][0] == 1
    assert report.failures == []
    assert world.authors_seen == [AUTHORS]


def test_latest_planned_as_line_wins(paths: SharedPaths, world: World) -> None:
    world.add(
        3,
        state="CLOSED",
        reason="completed",
        comments=["Planned as org/.github#8", "Planned as org/.github#9\nthanks"],
    )
    world.add(8)
    world.add(9)
    make_session(paths, 1, "epic-create-3:org/.github", 30)
    run(paths)
    assert archived_file(paths, "epic-9", "create", 1).is_file()


def test_closed_not_planned_without_planned_as_deleted(paths: SharedPaths, world: World) -> None:
    world.add(3, state="CLOSED", reason="not_planned", comments=["unrelated comment"])
    make_session(paths, 1, "epic-create-3:org/.github", 30, sub={"x/y.jsonl": b"y\n"})
    report = run(paths)
    assert not live(paths, 1)
    assert not (paths.live_store / workspace_slug(paths) / sid(1)).exists()
    assert report.deleted == 1
    assert report.archived == {}
    assert not paths.archive_root.exists()


def test_closed_completed_without_planned_as_off_convention(
    paths: SharedPaths, world: World
) -> None:
    world.add(3, state="CLOSED", reason="completed")
    make_session(paths, 1, "epic-create-3:org/.github", 30)
    report = run(paths)
    assert live(paths, 1)
    assert len(report.off_convention) == 1
    assert sid(1) in report.off_convention[0]
    assert report.deleted == 0


def test_planned_as_other_org_off_convention(paths: SharedPaths, world: World) -> None:
    world.add(3, state="CLOSED", reason="completed", comments=["Planned as other/.github#9"])
    world.add(9)
    make_session(paths, 1, "epic-create-3:org/.github", 30)
    report = run(paths)
    assert live(paths, 1)
    assert len(report.off_convention) == 1
    assert report.archived == {}


def test_planned_as_other_repo_off_convention(paths: SharedPaths, world: World) -> None:
    world.add(3, state="CLOSED", reason="completed", comments=["Planned as org/tool#9"])
    make_session(paths, 1, "epic-create-3:org/.github", 30)
    report = run(paths)
    assert live(paths, 1)
    assert len(report.off_convention) == 1


@pytest.mark.parametrize("kind", ["not-epic", "planning", "ad-hoc", "none"])
def test_planned_as_non_epic_off_convention(paths: SharedPaths, world: World, kind: str) -> None:
    world.add(3, state="CLOSED", reason="completed", comments=["Planned as org/.github#9"])
    world.add(9, epic=kind)
    make_session(paths, 1, "epic-create-3:org/.github", 30)
    report = run(paths)
    assert live(paths, 1)
    assert report.archived == {}
    assert len(report.off_convention) == 1
    assert not paths.archive_root.exists()


def test_open_planning_issue_kept(paths: SharedPaths, world: World) -> None:
    world.add(3, state="OPEN", kind="planning")
    make_session(paths, 1, "epic-create-3:org/.github", 30)
    report = run(paths)
    assert live(paths, 1)
    assert report.off_convention == []
    assert report.deleted == 0
    assert report.failures == []


@pytest.mark.parametrize("kind", ["deferred", "intake", "ad-hoc"])
def test_open_issue_outside_planning_deleted(paths: SharedPaths, world: World, kind: str) -> None:
    world.add(3, state="OPEN", kind=kind)
    make_session(paths, 1, "epic-create-3:org/.github", 30)
    report = run(paths)
    assert not live(paths, 1)
    assert report.deleted == 1


@pytest.mark.parametrize(
    "kind",
    ["none", "not-epic", "archive", "development", "proxy", "hoshin", "operations"],
)
def test_open_issue_other_kind_off_convention(paths: SharedPaths, world: World, kind: str) -> None:
    world.add(3, state="OPEN", kind=kind)
    make_session(paths, 1, "epic-create-3:org/.github", 30)
    report = run(paths)
    assert live(paths, 1)
    assert len(report.off_convention) == 1
    assert report.deleted == 0


def test_closed_epic_moved_to_implement(paths: SharedPaths, world: World) -> None:
    world.add(7, state="CLOSED")
    world.add(8, state="OPEN")
    make_session(paths, 1, "epic-implement-7:org/.github", 30)
    make_session(paths, 2, "epic-implement-8:org/.github", 30)
    report = run(paths)
    assert archived_file(paths, "epic-7", "implement", 1).is_file()
    assert live(paths, 2)
    assert list(report.archived) == ["epic-7"]


def test_non_development_epic_is_off_convention(paths: SharedPaths, world: World) -> None:
    world.add(7, state="CLOSED", epic="ad-hoc")
    make_session(paths, 1, "epic-implement-7:org/.github", 30)
    report = run(paths)
    assert live(paths, 1)
    assert len(report.off_convention) == 1


def test_unknown_number_is_off_convention(paths: SharedPaths, world: World) -> None:
    make_session(paths, 1, "epic-implement-77:org/.github", 30)
    make_session(paths, 2, "epic-create-78:org/.github", 30)
    report = run(paths)
    assert live(paths, 1)
    assert live(paths, 2)
    assert len(report.off_convention) == 2
    assert report.failures == []


def test_one_read_per_number(paths: SharedPaths, world: World) -> None:
    world.add(7, state="CLOSED")
    make_session(paths, 1, "epic-implement-7:org/.github", 30)
    make_session(paths, 2, "epic-implement-7-second:org/.github", 30)
    run(paths)
    assert world.status_reads == [(ORG, 7)]


def test_adhoc_idle_periods(paths: SharedPaths, world: World) -> None:
    make_session(paths, 1, "adhoc-a:org/.github", 1)  # newest copy of adhoc-a
    make_session(paths, 2, "adhoc-a:org/.github", 25)  # older, past 24 hours
    make_session(paths, 3, "adhoc-a:org/.github", 23)  # older, within 24 hours
    make_session(paths, 4, "adhoc-b:org/.github", 6 * 24)  # newest copy, 6 days
    make_session(paths, 5, "adhoc-c:org/.github", 8 * 24)  # newest copy, 8 days
    report = run(paths)
    assert live(paths, 1)
    assert not live(paths, 2)
    assert live(paths, 3)
    assert live(paths, 4)
    assert not live(paths, 5)
    assert report.deleted == 2


def test_reused_newest_never_deleted(paths: SharedPaths, world: World) -> None:
    make_session(paths, 1, "hoshin-kanri:org/.github", 400 * 24)
    report = run(paths)
    assert live(paths, 1)
    assert report.deleted == 0


def test_reused_older_idle_7_days(paths: SharedPaths, world: World) -> None:
    make_session(paths, 1, "epic-review-intake:org/.github", 1)
    make_session(paths, 2, "epic-review-intake:org/.github", 6 * 24)
    make_session(paths, 3, "epic-review-intake:org/.github", 8 * 24)
    report = run(paths)
    assert live(paths, 1)
    assert live(paths, 2)
    assert not live(paths, 3)
    assert report.deleted == 1


def test_open_session_not_deleted(paths: SharedPaths, world: World) -> None:
    make_session(paths, 1, "adhoc-a:org/.github", 1)
    make_session(paths, 2, "adhoc-a:org/.github", 100)
    report = run(paths, open_ids={sid(2)})
    assert live(paths, 2)
    assert report.deleted == 0


def test_delete_jsonl_last(
    paths: SharedPaths, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_session(paths, 1, "adhoc-a:org/.github", 1)
    make_session(paths, 2, "adhoc-a:org/.github", 30, sub={"sub/a.jsonl": b"a\n"})

    def fail(name: str, *, dir_fd: int) -> None:
        if name == "a.jsonl":
            msg = "unlink refused"
            raise OSError(msg)
        raise AssertionError(name)

    monkeypatch.setattr(ts, "_unlink", fail)
    report = run(paths)
    assert live(paths, 2)
    assert report.deleted == 0
    assert len(report.failures) == 1
    assert sid(2) in report.failures[0]


def test_delete_swapped_dir_not_followed(
    paths: SharedPaths, world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    make_session(paths, 1, "adhoc-a:org/.github", 1)
    folder = make_session(paths, 2, "adhoc-a:org/.github", 30, sub={"sub/a.jsonl": b"a\n"})
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.jsonl").write_text("keep\n")
    real = session_store.session_trees

    def swapping(live_store: Path) -> object:
        listed = real(live_store)
        (folder / sid(2) / "sub" / "a.jsonl").unlink()
        (folder / sid(2) / "sub").rmdir()
        (folder / sid(2) / "sub").symlink_to(outside)
        return listed

    monkeypatch.setattr(session_store, "session_trees", swapping)
    report = run(paths)
    assert (outside / "a.jsonl").read_text() == "keep\n"
    assert live(paths, 2)
    assert len(report.failures) == 1
    assert sid(2) in report.failures[0]


def test_sweep_skips_symlink_and_non_uuid(paths: SharedPaths, world: World, tmp_path: Path) -> None:
    folder = make_session(paths, 1, "adhoc-a:org/.github", 100)
    outside = tmp_path / "secret.jsonl"
    outside.write_text("secret\n")
    (folder / sid(2)).with_suffix(".jsonl").symlink_to(outside)
    (folder / "notes.jsonl").write_text("{}\n")
    report = run(paths)
    assert outside.read_text() == "secret\n"
    assert (folder / "notes.jsonl").exists()
    skipped = {skip.path.name for skip in report.skipped}
    assert skipped == {f"{sid(2)}.jsonl", "notes.jsonl"}
    assert not paths.archive_root.exists()


def test_name_without_workspace_in_scope(paths: SharedPaths, world: World) -> None:
    make_session(paths, 1, "foo", 1)
    make_session(paths, 2, "adhoc-x:org/.github", 100, slug=workspace_slug(paths) + "-extra")
    make_session(paths, 3, "", 1)
    report = run(paths)
    assert live(paths, 1)
    assert len(report.off_convention) == 2
    assert any("foo" in line and sid(1) in line for line in report.off_convention)
    assert any(sid(3) in line for line in report.off_convention)
    stray = paths.live_store / (workspace_slug(paths) + "-extra") / f"{sid(2)}.jsonl"
    assert stray.exists()


def test_label_outside_table_is_off_convention(paths: SharedPaths, world: World) -> None:
    make_session(paths, 1, "epic-create-x:org/.github", 100)
    report = run(paths)
    assert live(paths, 1)
    assert len(report.off_convention) == 1


def test_scope_covers_every_workspace_of_the_org(paths: SharedPaths, world: World) -> None:
    other = workspace_slug(paths, ORG, "tool")
    make_session(paths, 1, "adhoc-a:org/tool", 8 * 24, slug=other)
    run(paths)
    assert not (paths.live_store / other / f"{sid(1)}.jsonl").exists()


def test_trusted_authors_load_failure_stops_before_change(
    paths: SharedPaths, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_session(paths, 1, "adhoc-a:org/.github", 100)

    def refuse() -> None:
        msg = "no trusted authors"
        raise TrustedAuthorsNotConfiguredError(msg)

    monkeypatch.setattr(trusted_authors, "load_trusted_authors", refuse)
    with pytest.raises(TrustedAuthorsNotConfiguredError):
        ts.sweep(paths, ORG, now=NOW, open_ids=set())
    assert live(paths, 1)


def test_failed_read_leaves_item_untouched(paths: SharedPaths, world: World) -> None:
    world.add(7, state="CLOSED")
    world.add(8, state="CLOSED")
    world.status_errors[7] = github.GitHubAPIError(1, ("gh",), "", "HTTP 502")
    make_session(paths, 1, "epic-implement-7:org/.github", 30)
    make_session(paths, 2, "epic-implement-8:org/.github", 30)
    report = run(paths)
    assert live(paths, 1)
    assert not live(paths, 2)
    assert len(report.failures) == 1
    assert "epic-implement-7" in report.failures[0]
    assert list(report.archived) == ["epic-8"]


def test_chain_drift_is_item_failure(paths: SharedPaths, world: World) -> None:
    world.add(7, state="CLOSED")
    world.add(8, state="CLOSED")
    world.add(9, state="CLOSED")
    world.kind_errors[7] = RuntimeError("the chain head lacks the 'epic' label")
    world.kind_errors[8] = epics.AmbiguousEpicCategoryError("more than one kind marker")
    make_session(paths, 1, "epic-implement-7:org/.github", 30)
    make_session(paths, 2, "epic-create-8:org/.github", 30)
    make_session(paths, 3, "epic-implement-9:org/.github", 30)
    report = run(paths)
    assert live(paths, 1)
    assert live(paths, 2)
    assert not live(paths, 3)
    assert len(report.failures) == 2


def test_trust_read_failure_is_item_failure(
    paths: SharedPaths, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from vergil_tooling.lib import trust

    world.add(3, state="CLOSED", reason="not_planned")
    make_session(paths, 1, "epic-create-3:org/.github", 30)

    def broken(*_args: object, **_kwargs: object) -> None:
        raise trust.TrustReadError("read_issue", "the GraphQL call failed")

    monkeypatch.setattr(trust, "read_issue", broken)
    report = run(paths)
    assert live(paths, 1)
    assert len(report.failures) == 1


def _auth_errors() -> list[Exception]:
    return [
        github.MissingGitHubTokenError(1, ("gh",), "", "gh_token environment variable"),
        github.AppAuthError("org", "1", Path("/key.pem"), "rejected"),
        github.NoInstallationError("org", ["x"]),
        github.NoTargetOrgError("1", Path("/key.pem")),
        GhVersionError("gh is too old"),
    ]


@pytest.mark.parametrize("error", _auth_errors(), ids=lambda e: type(e).__name__)
def test_auth_failure_stops_with_report(paths: SharedPaths, world: World, error: Exception) -> None:
    world.add(7, state="CLOSED")
    world.status_errors[7] = error
    make_session(paths, 1, "adhoc-a:org/.github", 1)
    make_session(paths, 2, "adhoc-a:org/.github", 30)
    make_session(paths, 3, "epic-implement-7:org/.github", 30)
    with pytest.raises(ts.SweepStopped) as caught:
        run(paths)
    report = caught.value.report
    assert report.deleted == 1
    assert report.stopped is not None
    assert type(error).__name__ in report.stopped
    assert report.failures == []
    assert live(paths, 3)


def test_not_found_vs_other_failure(paths: SharedPaths, world: World) -> None:
    for number in (3, 4, 5, 6):
        world.add(number, state="CLOSED", reason="not_planned")
    cmd = ("gh", "api")
    world.status_errors[4] = github.GitHubAPIError(1, cmd, "HTTP/2.0 403 Forbidden\n", "forbidden")
    world.status_errors[5] = github.GitHubAPIError(1, cmd, "HTTP/2.0 500 Error\n", "server")
    world.status_errors[6] = github.GitHubAPIError(1, cmd, "", "could not resolve host")
    del world.items[3]  # a 404
    for n, number in enumerate((3, 4, 5, 6), start=1):
        make_session(paths, n, f"epic-create-{number}:org/.github", 30)
    report = run(paths)
    assert all(live(paths, n) for n in (1, 2, 3, 4))
    assert len(report.off_convention) == 1
    assert len(report.failures) == 3
    assert report.deleted == 0


def test_sweep_idempotent(paths: SharedPaths, world: World) -> None:
    world.add(7, state="CLOSED")
    make_session(paths, 1, "epic-implement-7:org/.github", 30)
    make_session(paths, 2, "adhoc-a:org/.github", 1)
    make_session(paths, 3, "adhoc-a:org/.github", 30)
    first = run(paths)
    assert first.deleted == 1
    assert list(first.archived) == ["epic-7"]
    second = run(paths)
    assert second.deleted == 0
    assert second.archived == {}
    assert second.failures == []


def test_session_without_timestamp_untouched(paths: SharedPaths, world: World) -> None:
    world.add(7, state="CLOSED")
    make_session(paths, 1, "adhoc-a:org/.github", None)
    make_session(paths, 2, "epic-implement-7:org/.github", None)
    report = run(paths)
    assert live(paths, 1)
    assert live(paths, 2)
    assert world.status_reads == []
    assert len(report.skipped) == 2
    assert all("timestamp" in skip.reason for skip in report.skipped)


def test_absent_live_store_refuses(tmp_path: Path, world: World) -> None:
    home = tmp_path / "home"
    home.mkdir()
    projects = tmp_path / "projects"
    projects.mkdir()
    paths = SharedPaths(shared_root=home, projects_dir=projects)
    with pytest.raises(SharedPathsError):
        run(paths)


def test_a_session_outside_every_workspace_is_ignored(paths: SharedPaths, world: World) -> None:
    make_session(paths, 1, "adhoc-a:org/.github", 100, slug="-somewhere-else")
    report = run(paths)
    assert (paths.live_store / "-somewhere-else" / f"{sid(1)}.jsonl").exists()
    assert report.skipped == []


def test_archive_item_moves_closed_epic(paths: SharedPaths, world: World) -> None:
    world.add(7, state="CLOSED")
    make_session(paths, 1, "epic-implement-7:org/.github", 30)
    make_session(paths, 2, "epic-implement-7:org/.github", 23)
    make_session(paths, 3, "epic-implement-7:org/.github", 100)
    make_session(paths, 4, "adhoc-a:org/.github", 100)
    report = ts.archive_item(
        paths,
        epics.IssueRef(ORG, ".github", 7),
        now=NOW,
        open_ids={sid(3)},
        authors=AUTHORS,
    )
    assert archived_file(paths, "epic-7", "implement", 1).is_file()
    assert live(paths, 2)
    assert live(paths, 3)
    assert live(paths, 4)
    assert report.archived["epic-7"][0] == 1


def test_archive_item_refuses_open_epic(paths: SharedPaths, world: World) -> None:
    world.add(7, state="OPEN")
    make_session(paths, 1, "epic-implement-7:org/.github", 30)
    with pytest.raises(ts.ArchiveRefusedError, match="open"):
        ts.archive_item(
            paths, epics.IssueRef(ORG, ".github", 7), now=NOW, open_ids=set(), authors=AUTHORS
        )
    assert live(paths, 1)


def test_archive_item_moves_planning_under_epic(paths: SharedPaths, world: World) -> None:
    world.add(
        3,
        state="CLOSED",
        reason="completed",
        comments=["Planned as org/.github#9"],
        epic="not-epic",
    )
    world.add(9)
    make_session(paths, 1, "epic-create-3:org/.github", 30)
    make_session(paths, 2, "epic-create-3:org/.github", 2)
    ts.archive_item(
        paths, epics.IssueRef(ORG, ".github", 3), now=NOW, open_ids=set(), authors=AUTHORS
    )
    assert archived_file(paths, "epic-9", "create", 1).is_file()
    assert live(paths, 2)


def test_archive_item_refuses_planning_without_planned_as(paths: SharedPaths, world: World) -> None:
    world.add(3, state="CLOSED", reason="not_planned", epic="not-epic")
    make_session(paths, 1, "epic-create-3:org/.github", 30)
    with pytest.raises(ts.ArchiveRefusedError):
        ts.archive_item(
            paths, epics.IssueRef(ORG, ".github", 3), now=NOW, open_ids=set(), authors=AUTHORS
        )
    assert live(paths, 1)


def test_archive_item_refuses_other_repo_and_kind(paths: SharedPaths, world: World) -> None:
    world.add(3, state="CLOSED", epic="ad-hoc")
    with pytest.raises(ts.ArchiveRefusedError):
        ts.archive_item(
            paths, epics.IssueRef(ORG, "tool", 3), now=NOW, open_ids=set(), authors=AUTHORS
        )
    with pytest.raises(ts.ArchiveRefusedError):
        ts.archive_item(
            paths, epics.IssueRef(ORG, ".github", 3), now=NOW, open_ids=set(), authors=AUTHORS
        )


def test_archive_item_read_failure_raises(paths: SharedPaths, world: World) -> None:
    world.add(7, state="CLOSED")
    world.status_errors[7] = github.GitHubAPIError(1, ("gh",), "", "HTTP 502")
    make_session(paths, 1, "epic-implement-7:org/.github", 30)
    report = ts.archive_item(
        paths, epics.IssueRef(ORG, ".github", 7), now=NOW, open_ids=set(), authors=AUTHORS
    )
    assert live(paths, 1)
    assert len(report.failures) == 1


def _no_github_read(*_args: object, **_kwargs: object) -> None:
    msg = "a planning home that is forge-hosted or unknown must be refused before any read"
    raise AssertionError(msg)


@pytest.fixture()
def no_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github, "run_tolerating", _no_github_read)
    monkeypatch.setattr(epics, "epic_kind", _no_github_read)
    monkeypatch.setattr(epics, "task_epic", _no_github_read)
    monkeypatch.setattr(trust, "read_issue", _no_github_read)


def test_sweep_refuses_a_forge_hosted_home_before_any_change(
    paths: SharedPaths,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    no_reads: None,
) -> None:
    forge_hosted_home(monkeypatch, tmp_path / "roots", ORG)
    make_session(paths, 1, "adhoc-spike:org/.github", 500)
    with pytest.raises(planning_home.PlanningHomeError, match="forge-hosted"):
        run(paths)
    assert live(paths, 1)


def test_archive_item_refuses_a_forge_hosted_home_before_any_read(
    paths: SharedPaths,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    no_reads: None,
) -> None:
    forge_hosted_home(monkeypatch, tmp_path / "roots", ORG)
    make_session(paths, 1, "epic-implement-7:org/.github", 100)
    with pytest.raises(planning_home.PlanningHomeError, match="forge-hosted"):
        ts.archive_item(
            paths, epics.IssueRef(ORG, ".github", 7), now=NOW, open_ids=set(), authors=AUTHORS
        )
    assert live(paths, 1)
    assert not archived_file(paths, "epic-7", "implement", 1).exists()


def test_sweep_refuses_an_undeterminable_home(
    paths: SharedPaths,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    no_reads: None,
) -> None:
    configure_forge(monkeypatch, [tmp_path / "no-clone-here"])
    make_session(paths, 1, "adhoc-spike:org/.github", 500)
    with pytest.raises(planning_home.PlanningHomeError, match="cannot tell"):
        run(paths)
    assert live(paths, 1)
