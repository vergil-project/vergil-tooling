"""The lock ref, ``refs/vergil/release-lock``, over the shared ref transport.

Spec §5.2 and §5.10 of epic vergil-project/.github#1664. The lock is a
one-file commit on the repo's origin, read, written and deleted through
:mod:`vergil_tooling.lib.ref_store.transport`:

- **Taking it** is a create-only push, ``--force-with-lease=<ref>:``.
- **Updating or deleting it** is a compare-and-swap push,
  ``--force-with-lease=<ref>:<expected>``.
- **Reading it** takes the lock as written, with no trusted-author check. A
  lock that is present but cannot be read or parsed is **held**, never absent.

The transport functions are re-exported here with this package's error classes
(:class:`RefReadError`, :class:`RefWriteError`), so every release-lock caller
catches what it caught before the transport moved. Callers go through this
module, never through :mod:`vergil_tooling.lib.ref_store` directly.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from vergil_tooling.lib.ref_store import transport
from vergil_tooling.lib.release_lock.model import (
    LockParseError,
    LockRecord,
    RefReadError,
    RefWriteError,
    RefWriteUnknownError,
    from_json,
    to_json,
)

if TYPE_CHECKING:
    from contextlib import AbstractContextManager
    from pathlib import Path

LOCK_REF = "refs/vergil/release-lock"
HISTORY_REF = "refs/vergil/release-lock-history"
ARMING_PREFIX = "refs/vergil/release-lock-arming/"
LOCK_FILE = "release-lock.json"
_LOCK_MESSAGE = "vergil: release lock"


def github_origin_url(repo: str) -> str:
    """The GitHub clone URL the release lock's refs are read from and written to.

    The release lock and its history and arming refs live on GitHub for as long
    as releases do (spec §7.7 and §7.11), whatever the clone's own origin is, so
    this names GitHub directly and never follows the clone's origin or a forge.
    They move only when releases move.
    """
    return f"https://github.com/{repo}.git"


def scratch(repo: str, error: type[Exception]) -> AbstractContextManager[Path]:
    """A scratch repository whose origin is the release lock's GitHub URL for *repo*."""
    return transport.scratch(repo, error, origin=github_origin_url(repo))


def list_remote(where: Path, pattern: str) -> dict[str, str]:
    """Each ref on ``origin`` matching *pattern*, mapped to its sha.

    Raises :class:`RefReadError` when the listing fails.
    """
    return transport.list_remote(where, pattern, read_error=RefReadError)


def remote_sha(where: Path, ref: str) -> str | None:
    """The sha *ref* has on ``origin``, ``None`` when absent; :class:`RefReadError` on failure."""
    return transport.remote_sha(where, ref, read_error=RefReadError)


def fetch(where: Path, ref: str) -> str:
    """Fetch *ref* (with its history) into the scratch repository and return the sha fetched."""
    return transport.fetch(where, ref, read_error=RefReadError)


def read_file(where: Path, sha: str, filename: str) -> str:
    """The text of *filename* in commit *sha*; :class:`RefReadError` when it cannot be read."""
    return transport.read_file(where, sha, filename, read_error=RefReadError)


def build(where: Path, text: str, filename: str, message: str, *, parent: str | None = None) -> str:
    """Build the one-file commit a write pushes; :class:`RefWriteError` when it cannot."""
    return transport.build(where, text, filename, message, write_error=RefWriteError, parent=parent)


def write_ref(where: Path, ref: str, *, new: str | None, expected: str | None) -> bool:
    """Set *ref* on ``origin`` to *new* (``None`` deletes it) if it is at *expected*.

    *expected* ``None`` is a create-only write: the ref must be absent. True
    when the ref ends at *new*; False on a lease mismatch or a lost race (git
    refused the lease and the ref still holds *expected*). A push that failed
    otherwise with the ref unchanged raises :class:`RefWriteError`; a push that
    failed with its re-read failing too has an unknown outcome and raises
    :class:`RefWriteUnknownError`, a :class:`RefWriteError`.
    """
    return transport.write_ref(
        where,
        ref,
        new=new,
        expected=expected,
        read_error=RefReadError,
        write_error=RefWriteError,
        unknown_error=RefWriteUnknownError,
    )


@dataclass(frozen=True)
class LockState:
    """The lock as read: absent, held and readable, or held and unreadable."""

    sha: str | None  # None when the ref is absent
    record: LockRecord | None  # None when absent or unreadable
    error: str  # non-empty when present but unreadable
    #: The lock file's text as read, parsed or not; ``""`` when absent or not readable.
    text: str = ""

    @property
    def held(self) -> bool:
        """Whether the lock is held: present, readable or not."""
        return self.sha is not None


def read_lock(repo: str) -> LockState:
    """Read *repo*'s lock, with no trusted-author check.

    A lock that is present but cannot be fetched, read or parsed is held:
    ``sha`` set, ``record`` ``None`` and ``error`` naming why. ``text`` is
    the file's text whenever it could be read, parsed or not, so a break can
    record an unparseable lock as it was. When whether the lock is present
    cannot be told, :class:`RefReadError` is raised.
    """
    with scratch(repo, RefReadError) as where:
        sha = remote_sha(where, LOCK_REF)
        if sha is None:
            return LockState(sha=None, record=None, error="")
        text = ""
        try:
            sha = fetch(where, LOCK_REF)
            text = read_file(where, sha, LOCK_FILE)
            return LockState(sha=sha, record=from_json(text), error="", text=text)
        except (RefReadError, LockParseError) as exc:
            return LockState(
                sha=sha, record=None, error=f"{LOCK_REF} is unreadable: {exc}", text=text
            )


def build_lock(where: Path, rec: LockRecord) -> str:
    """Build the lock commit for *rec* in the scratch repository *where*; its sha.

    A writer that must know its write's sha before pushing it (the lock
    owner, which tells its own writes by sha) builds with this and pushes
    with :func:`write_ref`.
    """
    return build(where, to_json(rec), LOCK_FILE, _LOCK_MESSAGE)


def _write_lock(repo: str, rec: LockRecord, expected: str | None) -> str | None:
    with scratch(repo, RefWriteError) as where:
        sha = build_lock(where, rec)
        return sha if write_ref(where, LOCK_REF, new=sha, expected=expected) else None


def take_lock(repo: str, rec: LockRecord) -> str | None:
    """Take *repo*'s lock with a create-only push: the new sha, or ``None`` if it is held."""
    return _write_lock(repo, rec, None)


def update_lock(repo: str, rec: LockRecord, *, expected: str) -> str | None:
    """Replace the lock at *expected* with *rec*: the new sha, or ``None`` on a mismatch."""
    return _write_lock(repo, rec, expected)


def delete_lock(repo: str, *, expected: str) -> bool:
    """Delete the lock if it is at *expected*: True once it is gone, False on a mismatch."""
    with scratch(repo, RefWriteError) as where:
        return write_ref(where, LOCK_REF, new=None, expected=expected)
