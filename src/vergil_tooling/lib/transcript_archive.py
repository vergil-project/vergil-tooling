"""The transcript archive: move a session out of the live store, with a manifest.

Archiving moves one session's tree out of the live transcript store
(``<shared root>/.claude/projects``) into
``<projects_dir>/.vergil-transcripts/<org>/<item>/<part>/<project-dir-name>/``,
keeping each file's relative path, and writes one manifest per session at
``<item>/manifests/<id>.json`` (epic vergil-project/.github#1976, spec 7.4).

The two stores are separate mounts in a VM, so a move is a copy, a check and a
delete, never a rename. Every archive write goes through
:mod:`vergil_tooling.lib.real_dirs`, and the live side is read and deleted through
directory descriptors the same way, so no read, write or delete passes through a
symbolic link another box planted. No function here removes anything from the
archive; an archived file is replaced only by a live file of which it is an exact
prefix (the same transcript, grown since).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, BinaryIO, cast

from vergil_tooling.lib.real_dirs import (
    RealDirError,
    list_dir,
    open_dir_at,
    open_file_at,
    open_real_dir,
    write_file_atomic,
)

if TYPE_CHECKING:
    from collections.abc import Generator

    from vergil_tooling.lib.session_store import SessionTree
    from vergil_tooling.lib.shared_paths import SharedPaths

MANIFESTS_DIR = "manifests"
COVERAGE = (
    "Covers only the host's shared transcript store; sessions that ran on other "
    "boxes (such as a cloud box) are not in this archive."
)
PARTS = ("create", "implement")

ArchiveTarget = tuple[str, str]
"""The item directory and the part: ``("epic-<N>", "create")`` or ``("epic-<N>", "implement")``."""

_ITEM = re.compile(r"epic-[0-9]+")
_CHUNK = 1024 * 1024


class SourceChangedError(OSError):
    """A live source changed after its copy; it stays in the live store."""


class ArchiveConflictError(OSError):
    """An archived file is not a prefix of its live source; both are kept."""


class ArchiveVerifyError(OSError):
    """A written copy does not match the bytes that were read from its source."""


class ArchiveManifestError(ValueError):
    """A session manifest is unreadable or malformed."""


@dataclass(frozen=True)
class MoveResult:
    files: int
    bytes: int


@dataclass(frozen=True)
class ArchivedItem:
    item: str
    sessions: int
    bytes: int


@dataclass(frozen=True)
class _Source:
    """One live file as it was when its copy began."""

    rel: Path
    size: int
    mtime_ns: int
    sha256: str


class _BoundedReader:
    """Reads exactly ``size`` bytes of a source; a short source is a changed source."""

    def __init__(self, source: BinaryIO, size: int, name: str) -> None:
        self._source = source
        self._left = size
        self._name = name

    def read(self, size: int = -1) -> bytes:
        if self._left <= 0:
            return b""
        want = self._left if size < 0 else min(size, self._left)
        data = self._source.read(want)
        if not data:
            msg = f"{self._name} became shorter while it was being copied"
            raise SourceChangedError(msg)
        self._left -= len(data)
        return data


def _safe_component(value: str, what: str) -> str:
    if not value or value in {".", ".."} or "/" in value or "\x00" in value:
        msg = f"unsafe {what}: {value!r}"
        raise ValueError(msg)
    return value


def _check_target(org: str, target: ArchiveTarget) -> tuple[str, str]:
    item, part = target
    _safe_component(org, "org")
    if not _ITEM.fullmatch(item):
        msg = f"archive item must look like epic-<N>: {item!r}"
        raise ValueError(msg)
    if part not in PARTS:
        msg = f"archive part must be one of {PARTS}: {part!r}"
        raise ValueError(msg)
    return item, part


def _check_tree(tree: SessionTree) -> None:
    """Every file and directory of the tree lies strictly below the session's own names."""
    transcript = tree.session_id + ".jsonl"
    for rel in tree.files:
        parts = rel.parts
        for part in parts:
            _safe_component(part, "path component")
        if rel.is_absolute() or not (
            parts == (transcript,) or (parts[0] == tree.session_id and len(parts) >= 2)  # noqa: PLR2004
        ):
            msg = f"{rel} does not lie below the tree of session {tree.session_id}"
            raise RealDirError(msg)
    for rel in tree.dirs:
        for part in rel.parts:
            _safe_component(part, "path component")
        if rel.is_absolute() or rel.parts[0] != tree.session_id:
            msg = f"{rel} does not lie below the tree of session {tree.session_id}"
            raise RealDirError(msg)


@contextmanager
def _source_dir(project_fd: int, parts: tuple[str, ...]) -> Generator[int]:
    """The directory ``parts`` below the project folder, opened one component at a time."""
    opened: list[int] = []
    fd = project_fd
    try:
        for part in parts:
            fd = open_dir_at(fd, part)
            opened.append(fd)
        yield fd
    finally:
        for each in reversed(opened):
            os.close(each)


@contextmanager
def _dest_dir(paths: SharedPaths, relative: PurePosixPath) -> Generator[int]:
    fd = open_real_dir(paths.projects_dir, relative, create=True)
    try:
        yield fd
    finally:
        os.close(fd)


def _hash_prefix(source: BinaryIO, length: int, name: str) -> str:
    source.seek(0)
    digest = hashlib.sha256()
    reader = _BoundedReader(source, length, name)
    while chunk := reader.read(_CHUNK):
        digest.update(chunk)
    return digest.hexdigest()


def _hash_fd_file(dir_fd: int, name: str) -> tuple[str, int] | None:
    """The sha256 and length of ``name`` in ``dir_fd``, or ``None`` when it is absent."""
    try:
        fd = open_file_at(dir_fd, name)
    except FileNotFoundError:
        return None
    digest = hashlib.sha256()
    length = 0
    with os.fdopen(fd, "rb") as fh:
        while chunk := fh.read(_CHUNK):
            digest.update(chunk)
            length += len(chunk)
    return digest.hexdigest(), length


def _copy_file(source_dir_fd: int, dest_dir_fd: int, rel: Path) -> _Source:
    """Copy one live file into the archive and check the copy; return what was copied."""
    name = rel.name
    src_fd = open_file_at(source_dir_fd, name)
    with os.fdopen(src_fd, "rb") as src:
        st = os.fstat(src.fileno())
        size = st.st_size
        existing = _hash_fd_file(dest_dir_fd, name)
        if existing is not None:
            existing_sha, existing_len = existing
            if existing_len > size or existing_sha != _hash_prefix(src, existing_len, str(rel)):
                msg = f"the archived {rel} is not a prefix of its live source; both are kept"
                raise ArchiveConflictError(msg)
            if existing_len == size:
                return _Source(rel, size, st.st_mtime_ns, existing_sha)
        src.seek(0)
        bounded = cast("BinaryIO", _BoundedReader(src, size, str(rel)))
        written = write_file_atomic(dest_dir_fd, name, bounded)
    checked = _hash_fd_file(dest_dir_fd, name)
    if checked is None or checked != (written, size):
        msg = f"the copy of {rel} does not match the bytes read from its source"
        raise ArchiveVerifyError(msg)
    return _Source(rel, size, st.st_mtime_ns, written)


def _read_manifest(dir_fd: int, name: str) -> dict[str, Any] | None:
    """A manifest in ``dir_fd``, ``None`` when absent; a malformed one raises."""
    try:
        fd = open_file_at(dir_fd, name)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as fh:
        raw = fh.read()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        msg = f"manifest {name} is not valid JSON: {exc}"
        raise ArchiveManifestError(msg) from exc
    if not isinstance(data, dict) or not isinstance(data.get("files"), list):
        msg = f"manifest {name} has no file list"
        raise ArchiveManifestError(msg)
    return data


def _write_manifest(
    paths: SharedPaths,
    item_rel: PurePosixPath,
    tree: SessionTree,
    part: str,
    entries: dict[str, dict[str, Any]],
) -> None:
    name = f"{tree.session_id}.json"
    with _dest_dir(paths, item_rel / MANIFESTS_DIR) as dir_fd:
        earlier = _read_manifest(dir_fd, name)
        if earlier is not None:
            if earlier.get("part") != part:
                msg = f"session {tree.session_id} is already archived under another part"
                raise ArchiveConflictError(msg)
            # An interrupted move already deleted some sources: keep their entries.
            for entry in earlier["files"]:
                if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                    entries.setdefault(entry["path"], entry)
        manifest = {
            "coverage": COVERAGE,
            "id": tree.session_id,
            "name": tree.name,
            "part": part,
            "first_ts": tree.first_ts,
            "last_ts": tree.last_ts,
            "files": [entries[path] for path in sorted(entries)],
        }
        body = json.dumps(manifest, indent=2, sort_keys=True).encode() + b"\n"
        write_file_atomic(dir_fd, name, io.BytesIO(body))


def _delete_file(project_fd: int, rel: Path, source: _Source) -> None:
    with _source_dir(project_fd, rel.parts[:-1]) as dir_fd:
        try:
            st = os.stat(rel.name, dir_fd=dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_size != source.size
            or st.st_mtime_ns != source.mtime_ns
        ):
            msg = f"{rel} changed after it was copied; it stays in the live store"
            raise SourceChangedError(msg)
        os.unlink(rel.name, dir_fd=dir_fd)


def _remove_dir(project_fd: int, rel: Path) -> None:
    with _source_dir(project_fd, rel.parts[:-1]) as parent_fd:
        try:
            os.rmdir(rel.name, dir_fd=parent_fd)
        except FileNotFoundError:
            return
        except OSError as exc:
            msg = f"{rel} is not empty after its files were deleted: {exc}"
            raise SourceChangedError(msg) from exc


def move_session(
    paths: SharedPaths, org: str, target: ArchiveTarget, tree: SessionTree
) -> MoveResult:
    """Move one session out of the live store into the archive.

    Order: copy and check every file, write the session's manifest, then delete
    the sources: the files under ``<id>/``, then its folders bottom-up, and
    ``<id>.jsonl`` last. A source is deleted only if its size and mtime are what
    they were when it was copied, else the move stops with
    :class:`SourceChangedError`. A move that stops partway leaves ``<id>.jsonl`` in
    the live store, so the next sweep finishes it. A destination that already
    holds the file is left as it is when identical, replaced when it is an exact
    prefix of the source, and otherwise raises :class:`ArchiveConflictError`.
    """
    item, part = _check_target(org, target)
    _check_tree(tree)
    live_store = paths.live_store
    if tree.project_dir.parent != live_store:
        msg = f"{tree.project_dir} is not a project folder of the live store {live_store}"
        raise ValueError(msg)
    project_name = _safe_component(tree.project_dir.name, "project folder")
    item_rel = PurePosixPath(paths.archive_root.relative_to(paths.projects_dir)) / org / item
    part_rel = item_rel / part / project_name

    project_fd = open_real_dir(live_store, PurePosixPath(project_name), create=False)
    try:
        sources: dict[Path, _Source] = {}
        for rel in tree.files:
            with (
                _source_dir(project_fd, rel.parts[:-1]) as source_fd,
                _dest_dir(paths, part_rel.joinpath(*rel.parts[:-1])) as dest_fd,
            ):
                sources[rel] = _copy_file(source_fd, dest_fd, rel)
        entries: dict[str, dict[str, Any]] = {
            f"{project_name}/{rel.as_posix()}": {
                "path": f"{project_name}/{rel.as_posix()}",
                "size": source.size,
                "sha256": source.sha256,
            }
            for rel, source in sources.items()
        }
        _write_manifest(paths, item_rel, tree, part, entries)

        transcript = Path(tree.session_id + ".jsonl")
        for rel in sorted((r for r in tree.files if r != transcript), key=lambda r: -len(r.parts)):
            _delete_file(project_fd, rel, sources[rel])
        for rel in sorted(tree.dirs, key=lambda r: -len(r.parts)):
            _remove_dir(project_fd, rel)
        _delete_file(project_fd, transcript, sources[transcript])
    finally:
        os.close(project_fd)
    return MoveResult(files=len(sources), bytes=sum(s.size for s in sources.values()))


def _manifest_size(data: dict[str, Any], name: str) -> int:
    total = 0
    for entry in data["files"]:
        size = entry.get("size") if isinstance(entry, dict) else None
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            msg = f"manifest {name} has a file with no valid size"
            raise ArchiveManifestError(msg)
        total += size
    return total


def list_archive(paths: SharedPaths, org: str) -> list[ArchivedItem]:
    """Every archived item of ``org`` with its session count and bytes, from the manifests.

    An absent archive or org directory gives an empty list. A symlinked directory
    on the way raises :class:`RealDirError`; an unreadable or malformed manifest
    raises.
    """
    _safe_component(org, "org")
    org_rel = PurePosixPath(paths.archive_root.relative_to(paths.projects_dir)) / org
    try:
        org_fd = open_real_dir(paths.projects_dir, org_rel, create=False)
    except FileNotFoundError:
        return []
    items: list[ArchivedItem] = []
    try:
        for item in list_dir(org_fd):
            st = os.stat(item, dir_fd=org_fd, follow_symlinks=False)
            if stat.S_ISLNK(st.st_mode):
                msg = f"{item!r} in the archive is a symbolic link"
                raise RealDirError(msg)
            if not stat.S_ISDIR(st.st_mode):
                continue
            counted = _count_item(org_fd, item)
            if counted is not None:
                items.append(counted)
    finally:
        os.close(org_fd)
    return items


def _count_item(org_fd: int, item: str) -> ArchivedItem | None:
    item_fd = open_dir_at(org_fd, item)
    try:
        try:
            manifests_fd = open_dir_at(item_fd, MANIFESTS_DIR)
        except FileNotFoundError:
            return None
        try:
            sessions = 0
            total = 0
            for name in list_dir(manifests_fd):
                if not name.endswith(".json"):
                    continue
                data = _read_manifest(manifests_fd, name)
                if data is None:
                    continue
                total += _manifest_size(data, name)
                sessions += 1
        finally:
            os.close(manifests_fd)
    finally:
        os.close(item_fd)
    return ArchivedItem(item=item, sessions=sessions, bytes=total) if sessions else None
