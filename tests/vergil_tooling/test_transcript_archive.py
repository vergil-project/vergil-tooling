from __future__ import annotations

import hashlib
import io
import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from vergil_tooling.lib import transcript_archive as ta
from vergil_tooling.lib.real_dirs import RealDirError
from vergil_tooling.lib.session_store import SessionTree, session_trees
from vergil_tooling.lib.shared_paths import SharedPaths
from vergil_tooling.lib.transcript_archive import (
    ArchiveConflictError,
    ArchiveManifestError,
    SourceChangedError,
    list_archive,
    move_session,
)

SID = "11111111-1111-4111-8111-111111111111"
SID2 = "22222222-2222-4222-8222-222222222222"
SLUG = "-Users-me-dev-projects-org-repo"
TARGET = ("epic-5", "implement")


def _line(**fields: object) -> str:
    return json.dumps(fields) + "\n"


def _transcript(name: str = "org:repo", ts: str = "2026-05-02T00:00:00Z") -> bytes:
    return (
        _line(type="custom-title", customTitle=name, timestamp="2026-05-01T00:00:00Z")
        + _line(type="user", timestamp=ts)
    ).encode()


@pytest.fixture()
def paths(tmp_path: Path) -> SharedPaths:
    home = tmp_path / "home"
    projects = tmp_path / "projects"
    (home / ".claude" / "projects").mkdir(parents=True)
    projects.mkdir()
    return SharedPaths(shared_root=home, projects_dir=projects)


def _make(
    paths: SharedPaths,
    sid: str = SID,
    *,
    transcript: bytes | None = None,
    sub: dict[str, bytes] | None = None,
) -> SessionTree:
    project = paths.live_store / SLUG
    project.mkdir(exist_ok=True)
    (project / f"{sid}.jsonl").write_bytes(_transcript() if transcript is None else transcript)
    for rel, data in (sub or {}).items():
        target = project / sid / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return _tree(paths, sid)


def _tree(paths: SharedPaths, sid: str = SID) -> SessionTree:
    trees, skips = session_trees(paths.live_store)
    assert not skips
    return next(t for t in trees if t.session_id == sid)


def _dest(paths: SharedPaths, *parts: str) -> Path:
    return paths.archive_root / "org" / "epic-5" / Path(*parts)


def test_first_move_creates_archive_root(paths: SharedPaths) -> None:
    tree = _make(paths)
    assert not paths.archive_root.exists()
    move_session(paths, "org", TARGET, tree)
    assert paths.archive_root.is_dir()
    assert not paths.archive_root.is_symlink()
    assert paths.archive_root.stat().st_mode & 0o777 == 0o700
    assert (_dest(paths, "implement", SLUG, f"{SID}.jsonl")).is_file()


def test_symlinked_archive_root_refused(paths: SharedPaths, tmp_path: Path) -> None:
    tree = _make(paths)
    outside = tmp_path / "outside"
    outside.mkdir()
    paths.archive_root.symlink_to(outside)
    with pytest.raises(RealDirError):
        move_session(paths, "org", TARGET, tree)
    assert list(outside.iterdir()) == []
    assert (paths.live_store / SLUG / f"{SID}.jsonl").exists()


@pytest.mark.parametrize("which", ["item", "part", "org", "project"])
def test_symlinked_archive_folders_refused(paths: SharedPaths, tmp_path: Path, which: str) -> None:
    tree = _make(paths)
    outside = tmp_path / "outside"
    outside.mkdir()
    base = paths.archive_root / "org"
    base.mkdir(parents=True)
    if which == "org":
        base.rmdir()
        base.symlink_to(outside)
    elif which == "item":
        (base / "epic-5").symlink_to(outside)
    elif which == "part":
        (base / "epic-5").mkdir()
        (base / "epic-5" / "implement").symlink_to(outside)
    else:
        (base / "epic-5" / "implement").mkdir(parents=True)
        (base / "epic-5" / "implement" / SLUG).symlink_to(outside)
    with pytest.raises(RealDirError):
        move_session(paths, "org", TARGET, tree)
    assert list(outside.iterdir()) == []
    assert (paths.live_store / SLUG / f"{SID}.jsonl").exists()


def test_move_session_plain_tree(paths: SharedPaths) -> None:
    sub = {"subagents/agent-a.jsonl": b'{"x": 1}\n', "note.txt": b"n"}
    tree = _make(paths, sub=sub)
    original = (paths.live_store / SLUG / f"{SID}.jsonl").read_bytes()
    result = move_session(paths, "org", TARGET, tree)
    assert result.files == 3
    assert result.bytes == len(original) + sum(len(v) for v in sub.values())
    base = _dest(paths, "implement", SLUG)
    assert (base / f"{SID}.jsonl").read_bytes() == original
    assert (base / SID / "subagents" / "agent-a.jsonl").read_bytes() == sub[
        "subagents/agent-a.jsonl"
    ]
    assert (base / SID / "note.txt").read_bytes() == b"n"
    assert not (paths.live_store / SLUG / f"{SID}.jsonl").exists()
    assert not (paths.live_store / SLUG / SID).exists()


def test_manifest_records_session(paths: SharedPaths) -> None:
    tree = _make(paths, sub={"a.txt": b"abc"})
    move_session(paths, "org", TARGET, tree)
    manifest = json.loads(_dest(paths, "manifests", f"{SID}.json").read_text())
    assert manifest["id"] == SID
    assert manifest["name"] == "org:repo"
    assert manifest["part"] == "implement"
    assert manifest["first_ts"] == tree.first_ts
    assert manifest["last_ts"] == tree.last_ts
    assert "other boxes" in manifest["coverage"]
    files = {f["path"]: f for f in manifest["files"]}
    assert files[f"{SLUG}/{SID}/a.txt"]["size"] == 3
    assert files[f"{SLUG}/{SID}/a.txt"]["sha256"] == hashlib.sha256(b"abc").hexdigest()
    assert set(files) == {f"{SLUG}/{SID}.jsonl", f"{SLUG}/{SID}/a.txt"}


def test_second_session_into_existing_item(paths: SharedPaths) -> None:
    move_session(paths, "org", TARGET, _make(paths, SID))
    first = _dest(paths, "manifests", f"{SID}.json").read_bytes()
    move_session(paths, "org", ("epic-5", "create"), _make(paths, SID2, sub={"b": b"bb"}))
    assert _dest(paths, "manifests", f"{SID}.json").read_bytes() == first
    items = list_archive(paths, "org")
    assert [(i.item, i.sessions) for i in items] == [("epic-5", 2)]
    assert items[0].bytes > 0


def test_move_replaces_prefix_only(paths: SharedPaths) -> None:
    short = _transcript(ts="2026-05-02T00:00:00Z")
    tree = _make(paths, transcript=short)
    # An earlier, shorter archived copy of the same transcript.
    archived = _dest(paths, "implement", SLUG, f"{SID}.jsonl")
    archived.parent.mkdir(parents=True)
    archived.write_bytes(short[: len(short) // 2])
    grown = short + _line(type="user", timestamp="2026-05-03T00:00:00Z").encode()
    (paths.live_store / SLUG / f"{SID}.jsonl").write_bytes(grown)
    tree = _tree(paths)
    move_session(paths, "org", TARGET, tree)
    assert archived.read_bytes() == grown

    # A longer archived copy is not a prefix of a shorter source: conflict, both kept.
    other = _make(paths, SID2, transcript=b"abc\n")
    longer = _dest(paths, "implement", SLUG, f"{SID2}.jsonl")
    longer.write_bytes(b"abcdef\n")
    with pytest.raises(ArchiveConflictError):
        move_session(paths, "org", TARGET, other)
    assert longer.read_bytes() == b"abcdef\n"
    assert (paths.live_store / SLUG / f"{SID2}.jsonl").read_bytes() == b"abc\n"


def test_move_refuses_differing_archived_file(paths: SharedPaths) -> None:
    tree = _make(paths, transcript=b"abcdef\n")
    archived = _dest(paths, "implement", SLUG, f"{SID}.jsonl")
    archived.parent.mkdir(parents=True)
    archived.write_bytes(b"xyz")
    with pytest.raises(ArchiveConflictError):
        move_session(paths, "org", TARGET, tree)
    assert archived.read_bytes() == b"xyz"
    assert (paths.live_store / SLUG / f"{SID}.jsonl").exists()


def test_jsonl_deleted_last(paths: SharedPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = _make(paths, sub={"a.txt": b"a"})
    real_unlink = os.unlink

    def failing(name: str, *, dir_fd: int | None = None) -> None:
        if name == "a.txt":
            msg = "disk"
            raise OSError(msg)
        real_unlink(name, dir_fd=dir_fd)

    monkeypatch.setattr(ta.os, "unlink", failing)
    with pytest.raises(OSError, match="disk"):
        move_session(paths, "org", TARGET, tree)
    assert (paths.live_store / SLUG / f"{SID}.jsonl").exists()


def test_move_finishes_after_interrupt(paths: SharedPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = _make(paths, sub={"a.txt": b"a", "b.txt": b"b"})
    real_unlink = os.unlink

    def failing(name: str, *, dir_fd: int | None = None) -> None:
        if name == "b.txt":
            msg = "interrupted"
            raise OSError(msg)
        real_unlink(name, dir_fd=dir_fd)

    monkeypatch.setattr(ta.os, "unlink", failing)
    with pytest.raises(OSError, match="interrupted"):
        move_session(paths, "org", TARGET, tree)
    monkeypatch.undo()

    # Every file is copied and some sources are gone; the transcript is still live.
    again = _tree(paths)
    result = move_session(paths, "org", TARGET, again)
    assert result.files == len(again.files)
    assert not (paths.live_store / SLUG / f"{SID}.jsonl").exists()
    assert not (paths.live_store / SLUG / SID).exists()
    manifest = json.loads(_dest(paths, "manifests", f"{SID}.json").read_text())
    assert {f["path"].rsplit("/", 1)[-1] for f in manifest["files"]} == {
        f"{SID}.jsonl",
        "a.txt",
        "b.txt",
    }


def test_move_with_everything_already_copied(paths: SharedPaths) -> None:
    tree = _make(paths, sub={"a.txt": b"a"})
    base = _dest(paths, "implement", SLUG)
    (base / SID).mkdir(parents=True)
    (base / f"{SID}.jsonl").write_bytes((paths.live_store / SLUG / f"{SID}.jsonl").read_bytes())
    (base / SID / "a.txt").write_bytes(b"a")
    move_session(paths, "org", TARGET, tree)
    assert not (paths.live_store / SLUG / f"{SID}.jsonl").exists()
    assert (base / SID / "a.txt").read_bytes() == b"a"


def test_source_changed_after_copy_kept(
    paths: SharedPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _make(paths, sub={"a.txt": b"a"})
    live = paths.live_store / SLUG / SID / "a.txt"
    real_write = ta.write_file_atomic

    def growing(dir_fd: int, name: str, source: Any) -> str:
        digest = real_write(dir_fd, name, source)
        if name == "a.txt":
            with live.open("ab") as fh:
                fh.write(b"more")
        return digest

    monkeypatch.setattr(ta, "write_file_atomic", growing)
    with pytest.raises(SourceChangedError):
        move_session(paths, "org", TARGET, tree)
    assert live.read_bytes() == b"amore"
    assert (paths.live_store / SLUG / f"{SID}.jsonl").exists()
    monkeypatch.undo()

    move_session(paths, "org", TARGET, _tree(paths))
    assert _dest(paths, "implement", SLUG, SID, "a.txt").read_bytes() == b"amore"
    assert not live.exists()


def test_move_copies_the_size_at_copy_time(paths: SharedPaths) -> None:
    tree = _make(paths, sub={"a.txt": b"abcdef"})
    live = paths.live_store / SLUG / SID / "a.txt"
    live.write_bytes(b"ab")
    # The tree still says the file was listed; sizes are read at copy time, so it copies fine.
    move_session(paths, "org", TARGET, tree)
    assert _dest(paths, "implement", SLUG, SID, "a.txt").read_bytes() == b"ab"


def test_copy_mismatch_is_refused(paths: SharedPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = _make(paths)
    monkeypatch.setattr(ta, "write_file_atomic", lambda *_a, **_k: "0" * 64)
    with pytest.raises(ta.ArchiveVerifyError):
        move_session(paths, "org", TARGET, tree)
    assert (paths.live_store / SLUG / f"{SID}.jsonl").exists()


def test_archive_never_removes(paths: SharedPaths) -> None:
    move_session(paths, "org", TARGET, _make(paths, SID, sub={"a": b"a"}))
    before = sorted(p for p in paths.archive_root.rglob("*") if p.is_file())
    move_session(paths, "org", TARGET, _make(paths, SID2))
    after = set(paths.archive_root.rglob("*"))
    assert set(before) <= after


def test_move_swapped_dir_not_followed(paths: SharedPaths, tmp_path: Path) -> None:
    tree = _make(paths, sub={"sub/a.txt": b"a"})
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.txt").write_text("secret")
    folder = paths.live_store / SLUG / SID / "sub"
    (folder / "a.txt").unlink()
    folder.rmdir()
    folder.symlink_to(outside)
    with pytest.raises(RealDirError):
        move_session(paths, "org", TARGET, tree)
    assert (outside / "a.txt").read_text() == "secret"
    assert not list(paths.archive_root.rglob("a.txt"))
    assert (paths.live_store / SLUG / f"{SID}.jsonl").exists()


def test_delete_swapped_dir_not_followed(
    paths: SharedPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _make(paths, sub={"sub/a.txt": b"a"})
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.txt").write_text("secret")
    real_manifest = ta._write_manifest

    def swap_after_copy(*args: Any, **kwargs: Any) -> None:
        real_manifest(*args, **kwargs)
        folder = paths.live_store / SLUG / SID / "sub"
        (folder / "a.txt").unlink()
        folder.rmdir()
        folder.symlink_to(outside)

    monkeypatch.setattr(ta, "_write_manifest", swap_after_copy)
    with pytest.raises(RealDirError):
        move_session(paths, "org", TARGET, tree)
    assert (outside / "a.txt").read_text() == "secret"
    assert (paths.live_store / SLUG / f"{SID}.jsonl").exists()


def test_move_refuses_foreign_tree(paths: SharedPaths, tmp_path: Path) -> None:
    tree = _make(paths)
    foreign = replace(tree, project_dir=tmp_path / "elsewhere" / SLUG)
    with pytest.raises(ValueError, match="not a project folder"):
        move_session(paths, "org", TARGET, foreign)
    escaping = replace(tree, files=(Path("../../etc/passwd"),))
    with pytest.raises(ValueError, match="unsafe"):
        move_session(paths, "org", TARGET, escaping)
    other = replace(tree, files=(Path("other.jsonl"),))
    with pytest.raises(RealDirError):
        move_session(paths, "org", TARGET, other)
    bad_dirs = replace(tree, dirs=(Path("other"),))
    with pytest.raises(RealDirError):
        move_session(paths, "org", TARGET, bad_dirs)


@pytest.mark.parametrize(
    ("org", "target"),
    [
        ("..", TARGET),
        ("org", ("epic-x", "implement")),
        ("org", ("epic-5", "other")),
        ("org", ("../epic-5", "implement")),
    ],
)
def test_move_refuses_bad_names(paths: SharedPaths, org: str, target: tuple[str, str]) -> None:
    tree = _make(paths)
    with pytest.raises(ValueError, match="archive|unsafe"):
        move_session(paths, org, target, tree)


def test_directory_that_gained_an_entry_is_kept(
    paths: SharedPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _make(paths, sub={"a.txt": b"a"})
    real_delete = ta._delete_file

    def add_stray(project_fd: int, rel: Path, source: Any) -> None:
        real_delete(project_fd, rel, source)
        if rel.name == "a.txt":
            (paths.live_store / SLUG / SID / "stray").write_text("new")

    monkeypatch.setattr(ta, "_delete_file", add_stray)
    with pytest.raises(SourceChangedError):
        move_session(paths, "org", TARGET, tree)
    assert (paths.live_store / SLUG / f"{SID}.jsonl").exists()


def test_manifest_of_another_part_conflicts(paths: SharedPaths) -> None:
    move_session(paths, "org", TARGET, _make(paths))
    again = _make(paths)
    with pytest.raises(ArchiveConflictError):
        move_session(paths, "org", ("epic-5", "create"), again)


def test_list_archive(paths: SharedPaths) -> None:
    move_session(paths, "org", ("epic-5", "implement"), _make(paths, SID, sub={"a": b"aaaa"}))
    move_session(paths, "org", ("epic-5", "create"), _make(paths, SID2))
    move_session(
        paths,
        "org",
        ("epic-9", "implement"),
        _make(paths, "33333333-3333-4333-8333-333333333333"),
    )
    items = list_archive(paths, "org")
    assert [(i.item, i.sessions) for i in items] == [("epic-5", 2), ("epic-9", 1)]
    sizes = {i.item: i.bytes for i in items}
    assert sizes["epic-5"] == 2 * len(_transcript()) + 4
    assert sizes["epic-9"] == len(_transcript())


def test_list_archive_empty_when_absent(paths: SharedPaths) -> None:
    assert list_archive(paths, "org") == []
    paths.archive_root.mkdir()
    assert list_archive(paths, "org") == []


def test_list_archive_skips_stray_files_and_empty_items(paths: SharedPaths) -> None:
    org = paths.archive_root / "org"
    (org / "epic-1").mkdir(parents=True)
    (org / "note.txt").write_text("x")
    assert list_archive(paths, "org") == []


def test_list_archive_malformed_manifest_raises(paths: SharedPaths) -> None:
    move_session(paths, "org", TARGET, _make(paths))
    manifest = _dest(paths, "manifests", f"{SID}.json")
    for body in ("{not json", json.dumps({"files": "no"}), json.dumps({"files": [{"size": -1}]})):
        manifest.write_text(body)
        with pytest.raises(ArchiveManifestError):
            list_archive(paths, "org")


def test_list_archive_refuses_symlinks(paths: SharedPaths, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    org = paths.archive_root / "org"
    org.mkdir(parents=True)
    (org / "epic-3").symlink_to(outside)
    with pytest.raises(RealDirError):
        list_archive(paths, "org")
    (org / "epic-3").unlink()
    paths.archive_root.rename(tmp_path / "moved")
    paths.archive_root.symlink_to(tmp_path / "moved")
    with pytest.raises(RealDirError):
        list_archive(paths, "org")


def test_bounded_reader_reads_exactly_its_size() -> None:
    reader = ta._BoundedReader(io.BytesIO(b"abcdef"), 4, "f")
    assert reader.read() == b"abcd"
    assert reader.read(10) == b""
    short = ta._BoundedReader(io.BytesIO(b"ab"), 4, "f")
    assert short.read(1) == b"a"
    assert short.read(5) == b"b"
    with pytest.raises(SourceChangedError):
        short.read(1)


def test_manifest_keeps_entries_of_an_interrupted_move(paths: SharedPaths) -> None:
    tree = _make(paths, sub={"a.txt": b"a"})
    move_session(paths, "org", TARGET, tree)
    manifest = _dest(paths, "manifests", f"{SID}.json")
    data = json.loads(manifest.read_text())
    data["files"] += ["junk", {"size": 1}]
    manifest.write_text(json.dumps(data))
    move_session(paths, "org", TARGET, _make(paths, sub={"b.txt": b"b"}))
    kept = {f["path"].rsplit("/", 1)[-1] for f in json.loads(manifest.read_text())["files"]}
    assert kept == {f"{SID}.jsonl", "a.txt", "b.txt"}


def test_sources_that_vanish_before_deletion_are_fine(
    paths: SharedPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _make(paths, sub={"a.txt": b"a"})
    real_manifest = ta._write_manifest

    def vanish(*args: Any, **kwargs: Any) -> None:
        real_manifest(*args, **kwargs)
        (paths.live_store / SLUG / SID / "a.txt").unlink()
        (paths.live_store / SLUG / SID).rmdir()

    monkeypatch.setattr(ta, "_write_manifest", vanish)
    with pytest.raises(FileNotFoundError):
        move_session(paths, "org", TARGET, tree)
    assert (paths.live_store / SLUG / f"{SID}.jsonl").exists()


def test_a_listed_file_and_folder_already_gone(
    paths: SharedPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _make(paths, sub={"a.txt": b"a"})
    real_manifest = ta._write_manifest

    def vanish(*args: Any, **kwargs: Any) -> None:
        real_manifest(*args, **kwargs)
        (paths.live_store / SLUG / SID / "a.txt").unlink()

    monkeypatch.setattr(ta, "_write_manifest", vanish)
    with_gone = replace(tree, dirs=(*tree.dirs, Path(SID) / "gone"))
    move_session(paths, "org", TARGET, with_gone)
    assert not (paths.live_store / SLUG / f"{SID}.jsonl").exists()


def test_list_archive_ignores_vanished_and_foreign_manifest_names(
    paths: SharedPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    move_session(paths, "org", TARGET, _make(paths))
    manifests = _dest(paths, "manifests")
    (manifests / "README.txt").write_text("x")
    real_list = ta.list_dir

    def with_ghost(fd: int) -> list[str]:
        names = real_list(fd)
        return [*names, "ghost.json"] if any(n.endswith(".json") for n in names) else names

    monkeypatch.setattr(ta, "list_dir", with_ghost)
    assert [(i.item, i.sessions) for i in list_archive(paths, "org")] == [("epic-5", 1)]
