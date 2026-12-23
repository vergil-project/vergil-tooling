"""The lock history, ``refs/vergil/release-lock-history``.

Spec §5.2 of epic vergil-project/.github#1664.

One commit per break, reclaim, reclaim re-arm, supersede takeover or retake,
each a one-file commit whose parent is the entry before it. A break is
recorded before its delete, so a break whose delete never landed gets a
second entry, ``break-failed``, for the same old lock. The appending and the
reading are :class:`vergil_tooling.lib.ref_store.history.AppendedHistory`'s;
this module defines the release lock's entry and its actions.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, cast, get_args

from vergil_tooling.lib.ref_store.history import AppendedHistory
from vergil_tooling.lib.release_lock import refs
from vergil_tooling.lib.release_lock.model import RefReadError, RefWriteError

if TYPE_CHECKING:
    from collections.abc import Mapping

HISTORY_FILE = "release-lock-history.json"

Action = Literal["break", "break-failed", "reclaim", "reclaim-rearm", "takeover", "retake"]
_ACTIONS: tuple[str, ...] = get_args(Action)
_TEXT_FIELDS = ("action", "old", "actor", "at", "reason")
_FIELDS = (*_TEXT_FIELDS, "rearmed")


def _origin(repo: str) -> str:
    """The URL the lock history is read from and written to: the release lock's GitHub origin."""
    return refs.github_origin_url(repo)


# The ref primitives come from this package's refs module, so a test that patches
# refs.write_ref or refs.remote_sha sees the history's writes and reads too.
_HISTORY = AppendedHistory(
    refs.HISTORY_REF,
    HISTORY_FILE,
    _ACTIONS,
    _FIELDS,
    "vergil: release-lock",
    read_error=RefReadError,
    write_error=RefWriteError,
    origin_url=_origin,
    ops=refs,
)


@dataclass(frozen=True)
class HistoryEntry:
    """One override of the lock: what was done to which lock, by whom, when and why.

    *old* is the old lock's file text as read, even when it did not parse. A
    ``reclaim-rearm`` entry's *rearmed* lists the PRs its sweep armed, and its
    *reason* names a failed sweep's error (empty when the sweep succeeded).
    """

    action: Action
    old: str
    actor: str
    at: str
    reason: str
    rearmed: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.action not in _ACTIONS:
            msg = f"action is {self.action!r}, not one of {', '.join(_ACTIONS)}"
            raise ValueError(msg)


def _fields(entry: HistoryEntry) -> dict[str, str | list[str]]:
    """The entry's file fields, as the history file holds them."""
    data: dict[str, str | list[str]] = {name: getattr(entry, name) for name in _TEXT_FIELDS}
    data["rearmed"] = list(entry.rearmed)
    return data


def entry_json(entry: HistoryEntry) -> str:
    """The history file's text for *entry*."""
    return json.dumps(_fields(entry), indent=2, sort_keys=True) + "\n"


def _text_of(value: str | list[str]) -> str:
    if not isinstance(value, str):
        msg = f"{refs.HISTORY_REF} has an entry with a field of the wrong type"
        raise RefReadError(msg)
    return value


def _entry(data: Mapping[str, str | list[str]]) -> HistoryEntry:
    rearmed = data["rearmed"]
    if not isinstance(rearmed, list) or not all(isinstance(item, str) for item in rearmed):
        msg = f"{refs.HISTORY_REF} has an entry with a field of the wrong type"
        raise RefReadError(msg)
    # The action was checked against the actions by the history's read, so the entry is valid.
    return HistoryEntry(
        action=cast("Action", _text_of(data["action"])),
        old=_text_of(data["old"]),
        actor=_text_of(data["actor"]),
        at=_text_of(data["at"]),
        reason=_text_of(data["reason"]),
        rearmed=tuple(rearmed),
    )


def read_history(repo: str) -> list[HistoryEntry]:
    """Every entry in *repo*'s lock history, oldest first; :class:`RefReadError` on any failure."""
    return [_entry(data) for data in _HISTORY.read(repo)]


def append(repo: str, entry: HistoryEntry) -> None:
    """Append *entry* to *repo*'s lock history by compare-and-swap.

    Rebuilt on the new tip when another append won, up to a bound past which
    it raises :class:`RefWriteError`. A failed push whose entry landed (alone
    or under entries appended since) is a success, never a second copy.
    """
    _HISTORY.append(repo, _fields(entry))
