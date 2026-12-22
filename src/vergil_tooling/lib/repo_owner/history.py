"""The ownership history, ``refs/vergil/repo-owner-history``.

Spec §5.1 and §5.2 of epic vergil-project/.github#1818. One commit per take,
give-up and break, each carrying the ownership record as it was read (its file
text, even unparsed), who acted, when, and for a break its reason. A break whose
delete lost its compare-and-swap is recorded as ``break-not-applied``. The
appending and the reading are those of
:class:`vergil_tooling.lib.ref_store.history.AppendedHistory`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, cast, get_args

from vergil_tooling.lib import develop_clone
from vergil_tooling.lib.ref_store.history import AppendedHistory
from vergil_tooling.lib.repo_owner import refs
from vergil_tooling.lib.repo_owner.model import OwnerReadError, OwnerWriteError

HISTORY_FILE = "repo-owner-history.json"

Action = Literal["take", "give-up", "break", "break-not-applied"]
_ACTIONS: tuple[str, ...] = get_args(Action)
_FIELDS = ("action", "record", "actor", "at", "reason")


def _origin(repo: str) -> str:
    """The URL *repo*'s ownership history is read from and written to: its GitHub clone URL."""
    return develop_clone.clone_url(repo)


_HISTORY = AppendedHistory(
    refs.HISTORY_REF,
    HISTORY_FILE,
    _ACTIONS,
    _FIELDS,
    "vergil: repo-owner",
    read_error=OwnerReadError,
    write_error=OwnerWriteError,
    origin_url=_origin,
)


@dataclass(frozen=True)
class HistoryEntry:
    """One act on a repo's ownership: what was done, to which record, by whom, when and why."""

    action: Action
    record: str  # the ownership file's text as read, parsed or not
    actor: str
    at: str  # ISO 8601 UTC
    reason: str  # empty unless the act is a break


def _text(value: str | list[str]) -> str:
    if not isinstance(value, str):
        msg = f"{refs.HISTORY_REF} has an entry with a field of the wrong type"
        raise OwnerReadError(msg)
    return value


def read_history(repo: str) -> list[HistoryEntry]:
    """Every entry in *repo*'s ownership history, oldest first; raises OwnerReadError on failure."""
    return [
        HistoryEntry(
            action=cast("Action", data["action"]),
            record=_text(data["record"]),
            actor=_text(data["actor"]),
            at=_text(data["at"]),
            reason=_text(data["reason"]),
        )
        for data in _HISTORY.read(repo)
    ]


def append(
    repo: str,
    *,
    action: Action,
    record: str,
    actor: str,
    at: str,
    reason: str,
) -> None:
    """Append one act to *repo*'s ownership history by compare-and-swap.

    *record* is the ownership file's text as read, even when it does not parse.
    """
    _HISTORY.append(
        repo,
        {"action": action, "record": record, "actor": actor, "at": at, "reason": reason},
    )
