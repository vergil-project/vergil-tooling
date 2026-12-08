"""Edge cases of the transcript sweep: odd GitHub answers and a tree that changes under it."""

from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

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
from vergil_tooling.lib import github, session_store
from vergil_tooling.lib import transcript_sweep as ts
from vergil_tooling.lib.real_dirs import RealDirError

if TYPE_CHECKING:
    from collections.abc import Callable

    from vergil_tooling.lib.shared_paths import SharedPaths

ORG = "org"


@pytest.fixture()
def paths(tmp_path: Path) -> SharedPaths:
    return make_paths(tmp_path)


@pytest.fixture()
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    return install(monkeypatch)


def _run(paths: SharedPaths) -> ts.SweepReport:
    return ts.sweep(paths, ORG, now=NOW, open_ids=set(), authors=AUTHORS)


def _answer(stdout: str, returncode: int = 0) -> Callable[..., subprocess.CompletedProcess[str]]:
    def run_tolerating(
        cmd: tuple[str, ...], *, is_answer: object
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, returncode, stdout, "")

    return run_tolerating


@pytest.mark.parametrize(
    "stdout",
    [
        "HTTP/2.0 301 Moved Permanently\n\n{}",
        "HTTP/2.0 200 OK\ncontent-type: application/json",
        "HTTP/2.0 200 OK\n\nnot json",
        'HTTP/2.0 200 OK\n\n["a list"]',
    ],
    ids=["status", "no-body", "not-json", "not-object"],
)
def test_an_unusable_status_read_is_an_item_failure(
    paths: SharedPaths, world: World, monkeypatch: pytest.MonkeyPatch, stdout: str
) -> None:
    world.add(7, state="CLOSED")
    make_session(paths, 1, "epic-implement-7:org/.github", 30)
    monkeypatch.setattr(github, "run_tolerating", _answer(stdout))
    report = _run(paths)
    assert len(report.failures) == 1
    assert "epic-implement-7" in report.failures[0]
    assert (paths.live_store / workspace_slug(paths) / f"{sid(1)}.jsonl").exists()


def test_a_crlf_response_is_read(
    paths: SharedPaths, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.add(3, state="CLOSED", reason="not_planned")
    make_session(paths, 1, "epic-create-3:org/.github", 30)
    response = 'HTTP/2.0 200 OK\r\nx-a: b\r\n\r\n{"state_reason": "not_planned"}'
    monkeypatch.setattr(github, "run_tolerating", _answer(response))
    report = _run(paths)
    assert report.deleted == 1


def test_a_state_reason_that_is_not_text_is_no_reason(
    paths: SharedPaths, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.add(3, state="CLOSED", reason="not_planned")
    make_session(paths, 1, "epic-create-3:org/.github", 30)
    monkeypatch.setattr(github, "run_tolerating", _answer('HTTP/2.0 200 OK\n\n{"state_reason": 5}'))
    report = _run(paths)
    assert report.deleted == 0
    assert len(report.off_convention) == 1


def test_a_comment_without_planned_as_is_passed_over(paths: SharedPaths, world: World) -> None:
    world.add(
        3, state="CLOSED", reason="completed", comments=["Planned as org/.github#9", "thanks"]
    )
    world.add(9)
    make_session(paths, 1, "epic-create-3:org/.github", 30)
    report = _run(paths)
    assert list(report.archived) == ["epic-9"]


def _swap_after_listing(monkeypatch: pytest.MonkeyPatch, change: Callable[[], None]) -> None:
    real = session_store.session_trees

    def listing(live_store: Path) -> object:
        listed = real(live_store)
        change()
        return listed

    monkeypatch.setattr(session_store, "session_trees", listing)


def test_a_file_that_vanished_after_listing_is_no_failure(
    paths: SharedPaths, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_session(paths, 1, "adhoc-a:org/.github", 1)
    folder = make_session(
        paths, 2, "adhoc-a:org/.github", 30, sub={"sub/a.jsonl": b"a\n", "sub/b.jsonl": b"b\n"}
    )
    _swap_after_listing(monkeypatch, lambda: (folder / sid(2) / "sub" / "a.jsonl").unlink())
    report = _run(paths)
    assert report.failures == []
    assert report.deleted == 1
    assert not (folder / sid(2)).exists()


def test_a_folder_that_vanished_after_listing_is_no_failure(
    paths: SharedPaths, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_session(paths, 1, "adhoc-a:org/.github", 1)
    folder = make_session(paths, 2, "adhoc-a:org/.github", 30, sub={"sub/a.jsonl": b"a\n"})

    def remove() -> None:
        (folder / sid(2) / "sub" / "a.jsonl").unlink()
        (folder / sid(2) / "sub").rmdir()
        (folder / sid(2)).rmdir()

    _swap_after_listing(monkeypatch, remove)
    report = _run(paths)
    assert report.failures == []
    assert report.deleted == 1
    assert not (folder / f"{sid(2)}.jsonl").exists()


def test_a_file_swapped_for_a_symlink_is_not_followed(
    paths: SharedPaths, world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    make_session(paths, 1, "adhoc-a:org/.github", 1)
    folder = make_session(paths, 2, "adhoc-a:org/.github", 30, sub={"a.jsonl": b"a\n"})
    secret = tmp_path / "secret"
    secret.write_text("keep\n")

    def swap() -> None:
        (folder / sid(2) / "a.jsonl").unlink()
        (folder / sid(2) / "a.jsonl").symlink_to(secret)

    _swap_after_listing(monkeypatch, swap)
    report = _run(paths)
    assert secret.read_text() == "keep\n"
    assert (folder / f"{sid(2)}.jsonl").exists()
    assert len(report.failures) == 1
    assert "no longer a regular file" in report.failures[0]


def test_a_folder_that_gained_a_file_is_not_removed(
    paths: SharedPaths, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_session(paths, 1, "adhoc-a:org/.github", 1)
    folder = make_session(paths, 2, "adhoc-a:org/.github", 30, sub={"sub/a.jsonl": b"a\n"})

    def add_file() -> None:
        (folder / sid(2) / "sub" / "new.jsonl").write_text("n")

    _swap_after_listing(monkeypatch, add_file)
    report = _run(paths)
    assert len(report.failures) == 1
    assert (folder / sid(2) / "sub" / "new.jsonl").exists()
    assert (folder / f"{sid(2)}.jsonl").exists()


def test_a_missing_org_directory_has_no_workspaces(paths: SharedPaths, world: World) -> None:
    make_session(paths, 1, "adhoc-a:org/.github", 100)
    report = ts.sweep(paths, "nobody", now=NOW, open_ids=set(), authors=AUTHORS)
    assert report.deleted == 0
    assert report.skipped == []


def test_a_failed_move_is_an_item_failure(
    paths: SharedPaths, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.add(7, state="CLOSED")
    make_session(paths, 1, "epic-implement-7:org/.github", 30)

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(ts.transcript_archive, "move_session", refuse)
    report = _run(paths)
    assert len(report.failures) == 1
    assert "disk full" in report.failures[0]
    assert report.archived == {}


def test_archive_item_refuses_a_ref_of_the_wrong_kind(paths: SharedPaths, world: World) -> None:
    world.add(3, state="CLOSED", epic="hoshin")
    from vergil_tooling.lib import epics

    with pytest.raises(ts.ArchiveRefusedError, match="hoshin"):
        ts.archive_item(
            paths, epics.IssueRef(ORG, ".github", 3), now=NOW, open_ids=set(), authors=AUTHORS
        )


def test_the_authors_are_loaded_when_the_caller_gives_none(
    paths: SharedPaths, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from vergil_tooling.lib import trusted_authors

    loaded: list[int] = []

    def load() -> object:
        loaded.append(1)
        return AUTHORS

    monkeypatch.setattr(trusted_authors, "load_trusted_authors", load)
    ts.sweep(paths, ORG, now=NOW, open_ids=set())
    assert loaded == [1]


def test_delete_session_refuses_a_tree_of_another_store(paths: SharedPaths, tmp_path: Path) -> None:
    folder = make_session(paths, 1, "adhoc-a:org/.github", 30)
    tree = session_store.session_trees(paths.live_store)[0][0]
    foreign = replace(tree, project_dir=tmp_path / "elsewhere" / folder.name)
    with pytest.raises(ValueError, match="not a project folder of the live store"):
        ts.delete_session(paths, foreign)
    assert (folder / f"{sid(1)}.jsonl").exists()


def test_delete_session_refuses_a_path_outside_the_tree(paths: SharedPaths) -> None:
    folder = make_session(paths, 1, "adhoc-a:org/.github", 30)
    tree = session_store.session_trees(paths.live_store)[0][0]
    stray = replace(tree, files=(*tree.files, Path("other.jsonl")))
    with pytest.raises(RealDirError):
        ts.delete_session(paths, stray)
    assert (folder / f"{sid(1)}.jsonl").exists()
