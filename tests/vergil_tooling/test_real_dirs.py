from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path, PurePosixPath

import pytest

from vergil_tooling.lib import real_dirs
from vergil_tooling.lib.real_dirs import (
    RealDirError,
    open_dir_at,
    open_file_at,
    open_real_dir,
    open_root,
    write_file_atomic,
)


def test_refuses_symlinked_components(tmp_path: Path) -> None:
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "org").mkdir()
    (root / "org" / "item").symlink_to(outside)
    (root / "link-org").symlink_to(outside)
    (root / "org" / "real").mkdir()
    (root / "org" / "real" / "part").symlink_to(outside)

    for relative in ("org/item", "link-org", "org/real/part", "org/item/part"):
        with pytest.raises(RealDirError):
            open_real_dir(root, PurePosixPath(relative), create=True)
    assert list(outside.iterdir()) == []

    link_root = tmp_path / "link-root"
    link_root.symlink_to(root)
    with pytest.raises(RealDirError):
        open_real_dir(link_root, PurePosixPath("org"), create=True)
    with pytest.raises(RealDirError):
        open_root(link_root)


def test_refuses_file_where_directory_expected(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("x")
    with pytest.raises(RealDirError):
        open_real_dir(tmp_path, PurePosixPath("file"), create=True)


@pytest.mark.parametrize("relative", ["../x", "a/../b", "/abs", "."])
def test_refuses_dot_dot_and_absolute(tmp_path: Path, relative: str) -> None:
    with pytest.raises(RealDirError):
        open_real_dir(tmp_path, PurePosixPath(relative), create=True)


def test_refuses_empty_relative(tmp_path: Path) -> None:
    with pytest.raises(RealDirError):
        open_real_dir(tmp_path, PurePosixPath(), create=True)


def test_missing_directory_without_create(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        open_real_dir(tmp_path, PurePosixPath("absent"), create=False)
    assert not (tmp_path / "absent").exists()


def test_creates_missing_dirs_and_writes_atomically(tmp_path: Path) -> None:
    fd = open_real_dir(tmp_path, PurePosixPath("a/b/c"), create=True)
    try:
        digest = write_file_atomic(fd, "out.bin", io.BytesIO(b"hello"))
        assert digest == hashlib.sha256(b"hello").hexdigest()
        write_file_atomic(fd, "out.bin", io.BytesIO(b"replaced"))
    finally:
        os.close(fd)
    assert (tmp_path / "a" / "b" / "c" / "out.bin").read_bytes() == b"replaced"
    assert sorted(p.name for p in (tmp_path / "a" / "b" / "c").iterdir()) == ["out.bin"]
    for rel in ("a", "a/b", "a/b/c"):
        assert (tmp_path / rel).stat().st_mode & 0o777 == 0o700


def test_write_failure_leaves_no_temporary(tmp_path: Path) -> None:
    class Broken(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            msg = "boom"
            raise OSError(msg)

    fd = open_real_dir(tmp_path, PurePosixPath("d"), create=True)
    try:
        with pytest.raises(OSError, match="boom"):
            write_file_atomic(fd, "x", Broken())
    finally:
        os.close(fd)
    assert list((tmp_path / "d").iterdir()) == []


def test_write_replaces_a_symlink_without_following_it(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("keep")
    d = tmp_path / "d"
    d.mkdir()
    (d / "x").symlink_to(outside)
    fd = open_real_dir(tmp_path, PurePosixPath("d"), create=False)
    try:
        write_file_atomic(fd, "x", io.BytesIO(b"new"))
    finally:
        os.close(fd)
    assert outside.read_text() == "keep"
    assert not (d / "x").is_symlink()
    assert (d / "x").read_bytes() == b"new"


@pytest.mark.parametrize("name", ["", ".", "..", "a/b"])
def test_write_refuses_unsafe_names(tmp_path: Path, name: str) -> None:
    fd = open_real_dir(tmp_path, PurePosixPath("d"), create=True)
    try:
        with pytest.raises(RealDirError):
            write_file_atomic(fd, name, io.BytesIO(b"x"))
    finally:
        os.close(fd)


def test_open_dir_at_creates_a_race_lost_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    real_mkdir = os.mkdir

    def racing_mkdir(name: str, mode: int = 0o777, *, dir_fd: int | None = None) -> None:
        real_mkdir(name, mode, dir_fd=dir_fd)
        real_mkdir(name, mode, dir_fd=dir_fd)

    monkeypatch.setattr(real_dirs.os, "mkdir", racing_mkdir)
    try:
        child = open_dir_at(fd, "new", create=True)
        os.close(child)
    finally:
        os.close(fd)
    assert (tmp_path / "new").is_dir()


def test_open_file_at_refuses_symlink_and_fifo(tmp_path: Path) -> None:
    (tmp_path / "real").write_text("x")
    (tmp_path / "link").symlink_to(tmp_path / "real")
    os.mkfifo(tmp_path / "fifo")
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.close(open_file_at(fd, "real"))
        with pytest.raises(RealDirError):
            open_file_at(fd, "link")
        with pytest.raises(RealDirError):
            open_file_at(fd, "fifo")
        with pytest.raises(FileNotFoundError):
            open_file_at(fd, "absent")
    finally:
        os.close(fd)


def test_open_root_other_errors_propagate(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        open_root(tmp_path / "absent")


def test_open_dir_at_other_errors_propagate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)

    def denied(*_a: object, **_k: object) -> int:
        raise PermissionError(13, "denied")

    monkeypatch.setattr(real_dirs.os, "open", denied)
    try:
        with pytest.raises(PermissionError):
            open_dir_at(fd, "x")
    finally:
        monkeypatch.undo()
        os.close(fd)


def test_open_file_at_other_errors_propagate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)

    def denied(*_a: object, **_k: object) -> int:
        raise PermissionError(13, "denied")

    monkeypatch.setattr(real_dirs.os, "open", denied)
    try:
        with pytest.raises(PermissionError):
            open_file_at(fd, "x")
    finally:
        monkeypatch.undo()
        os.close(fd)


def test_open_root_refuses_non_directory_and_list_dir_sorts(tmp_path: Path) -> None:
    (tmp_path / "f").write_text("x")
    with pytest.raises(RealDirError):
        open_root(tmp_path / "f")
    (tmp_path / "b").mkdir()
    (tmp_path / "a").mkdir()
    fd = open_root(tmp_path)
    try:
        assert real_dirs.list_dir(fd) == ["a", "b", "f"]
    finally:
        os.close(fd)
