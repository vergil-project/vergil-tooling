"""The ownership ref, ``refs/vergil/repo-owner``, over the shared ref transport.

Spec §5.1 of epic vergil-project/.github#1818. The ownership record is a one-file
commit on the repo's origin, read, taken and given up through
:mod:`vergil_tooling.lib.ref_store.transport`:

- **Taking it** is a create-only push: a ref already present means the repo is
  held, and :func:`take_owner` returns ``None``.
- **Giving it up** (or breaking it) is a compare-and-swap delete against the
  value read, so it never removes a record it did not read.
- **Reading it** takes the record as written, with no trusted-author check. A
  ref that is present but cannot be read or parsed is **held**, never absent.

Failures raise this package's own errors (:class:`OwnerReadError`,
:class:`OwnerWriteError`), never a release-lock error.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from vergil_tooling.lib.ref_store import transport
from vergil_tooling.lib.repo_owner.model import (
    OwnerParseError,
    OwnerReadError,
    OwnerRecord,
    OwnerWriteError,
    from_json,
    to_json,
)

if TYPE_CHECKING:
    from pathlib import Path

OWNER_REF = "refs/vergil/repo-owner"
HISTORY_REF = "refs/vergil/repo-owner-history"
OWNER_FILE = "repo-owner.json"
_OWNER_MESSAGE = "vergil: repo owner"


@dataclass(frozen=True)
class OwnerState:
    """The ownership as read: absent, held and readable, or held and unreadable."""

    sha: str | None  # None when the ref is absent
    record: OwnerRecord | None  # None when absent or unreadable
    error: str  # non-empty when present but unreadable
    #: The ownership file's text as read, parsed or not; ``""`` when absent or not readable.
    text: str = ""

    @property
    def held(self) -> bool:
        """Whether the repo is held: the ref is present, readable or not."""
        return self.sha is not None


def read_owner(repo: str) -> OwnerState:
    """Read *repo*'s ownership, with no trusted-author check.

    A ref that is present but cannot be fetched, read or parsed is held:
    ``sha`` set, ``record`` ``None`` and ``error`` naming why. ``text`` is the
    file's text whenever it could be read, parsed or not, so a break can record
    an unparseable ownership as it was. When whether the ref is present cannot
    be told, :class:`OwnerReadError` is raised.
    """
    with transport.scratch(repo, OwnerReadError) as where:
        sha = transport.remote_sha(where, OWNER_REF, read_error=OwnerReadError)
        if sha is None:
            return OwnerState(sha=None, record=None, error="")
        text = ""
        try:
            sha = transport.fetch(where, OWNER_REF, read_error=OwnerReadError)
            text = transport.read_file(where, sha, OWNER_FILE, read_error=OwnerReadError)
            return OwnerState(sha=sha, record=from_json(text), error="", text=text)
        except (OwnerReadError, OwnerParseError) as exc:
            return OwnerState(
                sha=sha, record=None, error=f"{OWNER_REF} is unreadable: {exc}", text=text
            )


def _build(where: Path, rec: OwnerRecord) -> str:
    return transport.build(
        where, to_json(rec), OWNER_FILE, _OWNER_MESSAGE, write_error=OwnerWriteError
    )


def take_owner(repo: str, rec: OwnerRecord) -> str | None:
    """Take *repo*'s ownership with a create-only push: the new sha, or ``None`` if it is held."""
    with transport.scratch(repo, OwnerWriteError) as where:
        sha = _build(where, rec)
        written = transport.write_ref(
            where,
            OWNER_REF,
            new=sha,
            expected=None,
            read_error=OwnerReadError,
            write_error=OwnerWriteError,
        )
        return sha if written else None


def delete_owner(repo: str, *, expected: str) -> bool:
    """Give up *repo*'s ownership if it is at *expected*: True once gone, False on a mismatch."""
    with transport.scratch(repo, OwnerWriteError) as where:
        return transport.write_ref(
            where,
            OWNER_REF,
            new=None,
            expected=expected,
            read_error=OwnerReadError,
            write_error=OwnerWriteError,
        )
