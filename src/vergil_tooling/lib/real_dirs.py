"""Directory walks and file writes that never pass a symbolic link.

A root another party can write to (the live transcript store and the transcript
archive, both on mounts every Lima VM can write) may hold a symbolic link where a
directory is expected. A path-based read, write or delete would follow it out of
the root, so a tool working there opens every directory relative to its parent's
descriptor with ``O_DIRECTORY | O_NOFOLLOW`` and acts on files through that
descriptor, never through a whole path (epic vergil-project/.github#1976, spec
7.3 and 7.4).

Anything that is a symbolic link, or not a directory, where a directory is
expected raises :class:`RealDirError`. A directory that is merely absent raises
the ordinary :class:`FileNotFoundError`, or is created where the caller asked for
that.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import stat
import uuid
from typing import TYPE_CHECKING, BinaryIO

if TYPE_CHECKING:
    from pathlib import Path, PurePosixPath

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_NOT_A_REAL_DIR = (errno.ELOOP, errno.ENOTDIR)
_DIR_MODE = 0o700
_FILE_MODE = 0o600
_CHUNK = 1024 * 1024


class RealDirError(OSError):
    """A symbolic link or other non-directory sits where a real directory must be."""


def _check_component(name: str) -> None:
    if not name or name in {".", ".."} or "/" in name or "\x00" in name:
        msg = f"unsafe path component: {name!r}"
        raise RealDirError(msg)


def open_dir_at(parent_fd: int, name: str, *, create: bool = False) -> int:
    """Open the directory ``name`` directly below ``parent_fd``; never through a symlink.

    A missing directory is created (mode 700) when ``create`` is set, else raises
    :class:`FileNotFoundError`. A symlink or non-directory raises
    :class:`RealDirError`.
    """
    _check_component(name)
    try:
        return os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
    except FileNotFoundError:
        if not create:
            raise
    except OSError as exc:
        if exc.errno in _NOT_A_REAL_DIR:
            msg = f"{name!r} is a symbolic link or not a directory"
            raise RealDirError(msg) from exc
        raise
    # A directory created by a concurrent run is fine: the open below checks what it is.
    with contextlib.suppress(FileExistsError):
        os.mkdir(name, _DIR_MODE, dir_fd=parent_fd)
    return open_dir_at(parent_fd, name, create=False)


def open_root(root: Path) -> int:
    """Open ``root`` itself as a directory; a symlink or non-directory raises ``RealDirError``."""
    try:
        return os.open(root, _DIR_FLAGS)
    except OSError as exc:
        if exc.errno in _NOT_A_REAL_DIR:
            msg = f"{root} is a symbolic link or not a directory"
            raise RealDirError(msg) from exc
        raise


def open_real_dir(root: Path, relative: PurePosixPath, *, create: bool) -> int:
    """Open ``root``/``relative`` as a directory descriptor, passing no symlink.

    ``root`` is opened with ``O_DIRECTORY | O_NOFOLLOW`` (a root that is a symlink
    refuses), then each component of ``relative`` is opened relative to its
    parent's descriptor the same way, a missing one created first when ``create``
    is set. ``relative`` may hold no ``..``, absolute part or empty component.
    The caller closes the returned descriptor.
    """
    parts = relative.parts
    if relative.is_absolute() or not parts:
        msg = f"relative path must be non-empty and relative: {relative!s}"
        raise RealDirError(msg)
    for part in parts:
        _check_component(part)
    fd = open_root(root)
    try:
        for part in parts:
            child = open_dir_at(fd, part, create=create)
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def list_dir(dir_fd: int) -> list[str]:
    """The sorted entry names of the directory ``dir_fd``, read through the descriptor."""
    return sorted(os.listdir(dir_fd))  # noqa: PTH208 - a descriptor, which Path cannot take


def open_file_at(dir_fd: int, name: str) -> int:
    """Open the regular file ``name`` of ``dir_fd`` read-only; never through a symlink.

    The descriptor is checked to be a regular file, so a FIFO or device raises
    :class:`RealDirError` without being read.
    """
    _check_component(name)
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            msg = f"{name!r} is a symbolic link"
            raise RealDirError(msg) from exc
        raise
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        msg = f"{name!r} is not a regular file"
        raise RealDirError(msg)
    return fd


def write_file_atomic(dir_fd: int, name: str, data_source: BinaryIO) -> str:
    """Write ``data_source`` as ``name`` in ``dir_fd``, atomically; return its sha256.

    The bytes go to a temporary name created in ``dir_fd`` with
    ``O_CREAT | O_EXCL | O_NOFOLLOW``, are fsynced, and the temporary is renamed
    over ``name`` within the same directory descriptor. A failure leaves no
    temporary behind. The returned digest is of the bytes written.
    """
    _check_component(name)
    temp = f".{name}.{uuid.uuid4().hex}.tmp"
    fd = os.open(
        temp,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        _FILE_MODE,
        dir_fd=dir_fd,
    )
    digest = hashlib.sha256()
    try:
        with os.fdopen(fd, "wb") as out:
            while chunk := data_source.read(_CHUNK):
                digest.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        os.rename(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp, dir_fd=dir_fd)
        raise
    return digest.hexdigest()
