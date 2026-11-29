"""Whether a held repo ownership is stale: its task or its epic is closed (spec §5.6).

Epic vergil-project/.github#1818. :func:`judge` applies the rule, in order:

1. An absent ownership is not stale (reason ``not owned``).
2. An ownership that is held but cannot be read or parsed is not stale (reason
   ``unreadable``): only the human breaks it.
3. An ownership whose coordinated release task is closed is stale (reason
   ``task closed``), and so is one whose epic is closed (``epic closed``). Ownership
   has no heartbeat, so nothing else makes it stale.

A failed issue read raises :class:`IssueReadError`; it never means stale.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

from vergil_tooling.lib import github
from vergil_tooling.lib.process_errors import error_text
from vergil_tooling.lib.repo_owner.model import RepoOwnerError

if TYPE_CHECKING:
    from vergil_tooling.lib.repo_owner.refs import OwnerState

_CLOSED = "CLOSED"

# Every way an issue read can fail: a gh failure (a CalledProcessError), a
# response that does not parse (ValueError), no App installation or token
# (AppAuthError, NoInstallationError), and gh not runnable (OSError).
_READ_ERRORS = (
    subprocess.CalledProcessError,
    ValueError,
    OSError,
    RuntimeError,
    github.AppAuthError,
    github.NoInstallationError,
)


class IssueReadError(RepoOwnerError):
    """An issue's state could not be read, so the ownership's staleness cannot be judged."""


@dataclass(frozen=True)
class Staleness:
    """The verdict on an ownership: whether it is stale, and why."""

    stale: bool
    reason: str


def _issue_state(ref: str) -> str:
    """``OPEN`` or ``CLOSED`` for issue *ref* (a record's validated ``<owner>/<repo>#<n>``)."""
    repo, _hash, number = ref.rpartition("#")
    try:
        with github.target_org(repo.split("/", 1)[0]):
            data = github.read_json("issue", "view", number, "--repo", repo, "--json", "state")
    except _READ_ERRORS as exc:
        msg = f"could not read the state of {ref}: {error_text(exc)}"
        raise IssueReadError(msg) from exc
    state = data.get("state") if isinstance(data, dict) else None
    if not isinstance(state, str) or state not in ("OPEN", _CLOSED):
        msg = f"reading {ref} gave no OPEN or CLOSED state: {data!r}"
        raise IssueReadError(msg)
    return state


def judge(state: OwnerState) -> Staleness:
    """The staleness of the ownership *state* (see the module docstring)."""
    if not state.held:
        return Staleness(stale=False, reason="not owned")
    record = state.record
    if record is None:
        return Staleness(stale=False, reason="unreadable")
    if _issue_state(record.task) == _CLOSED:
        return Staleness(stale=True, reason="task closed")
    if _issue_state(record.epic) == _CLOSED:
        return Staleness(stale=True, reason="epic closed")
    return Staleness(stale=False, reason="task and epic open")
