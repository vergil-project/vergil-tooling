"""The fleet's view of repo ownership: each repo's owner, its staleness and any read error.

Spec §5.2 and §5.6 of epic vergil-project/.github#1818. :func:`gather` reads each repo's
ownership ref through the transport (no clone) and judges its staleness. A repo
whose ref cannot be read is an error row for that repo, and the rest are still
gathered; a failed issue read is an error row too. :func:`to_dict` is the JSON
row, :func:`text_line` the text one.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from vergil_tooling.lib.repo_owner import refs, stale
from vergil_tooling.lib.repo_owner.model import OwnerReadError, RunIdentity

if TYPE_CHECKING:
    from collections.abc import Sequence


@dataclass(frozen=True)
class RepoStatus:
    """One repo's ownership as read: ``owned`` is None when unread, ``error`` "" when clean."""

    repo: str
    owned: bool | None
    epic: str
    task: str
    group: tuple[str, ...]
    run: RunIdentity | None
    taken_at: str
    age_secs: int | None
    stale: bool | None
    stale_reason: str
    error: str


def _failed(repo: str, error: str) -> RepoStatus:
    return RepoStatus(
        repo=repo,
        owned=None,
        epic="",
        task="",
        group=(),
        run=None,
        taken_at="",
        age_secs=None,
        stale=None,
        stale_reason="",
        error=error,
    )


def _one(repo: str, now: datetime) -> RepoStatus:
    try:
        state = refs.read_owner(repo)
    except OwnerReadError as exc:
        return _failed(repo, str(exc))
    record = state.record
    if record is None:
        verdict = stale.judge(state)
        error = state.error if state.held else ""
        return RepoStatus(
            repo=repo,
            owned=state.held,
            epic="",
            task="",
            group=(),
            run=None,
            taken_at="",
            age_secs=None,
            stale=verdict.stale,
            stale_reason=verdict.reason,
            error=error,
        )
    taken = datetime.fromisoformat(record.taken_at)
    try:
        verdict = stale.judge(state)
        judged: bool | None = verdict.stale
        reason = verdict.reason
        error = ""
    except stale.IssueReadError as exc:
        judged, reason, error = None, "", str(exc)
    return RepoStatus(
        repo=repo,
        owned=True,
        epic=record.epic,
        task=record.task,
        group=record.group,
        run=record.run,
        taken_at=record.taken_at,
        age_secs=int((now - taken).total_seconds()),
        stale=judged,
        stale_reason=reason,
        error=error,
    )


def gather(repos: Sequence[str], *, now: datetime) -> list[RepoStatus]:
    """The status of each of *repos*, in the order given; *now* must be timezone-aware."""
    if now.utcoffset() is None:
        msg = "now must be a timezone-aware datetime"
        raise ValueError(msg)
    return [_one(repo, now) for repo in repos]


def to_dict(row: RepoStatus) -> dict[str, object]:
    """The JSON object of *row*: exactly the fields the command documents."""
    run = None
    if row.run is not None:
        run = {
            "identity": row.run.identity,
            "host": row.run.host,
            "run_dir": row.run.run_dir,
            "token": row.run.token,
        }
    return {
        "repo": row.repo,
        "owned": row.owned,
        "epic": row.epic,
        "task": row.task,
        "group": list(row.group),
        "run": run,
        "taken_at": row.taken_at,
        "age_secs": row.age_secs,
        "stale": row.stale,
        "stale_reason": row.stale_reason,
        "error": row.error,
    }


def text_line(row: RepoStatus) -> str:
    """One line of text for *row*: the owner, its age and staleness, or the error."""
    if row.error and row.owned is None:
        return f"{row.repo}: error: {row.error}"
    if not row.owned:
        return f"{row.repo}: unowned"
    if row.run is None:
        return f"{row.repo}: held, error: {row.error}"
    if row.stale is None:
        verdict = f"stale: unknown ({row.error})"
    else:
        verdict = f"stale: {'yes' if row.stale else 'no'} ({row.stale_reason})"
    return (
        f"{row.repo}: owned by {row.epic} for {row.task} "
        f"(group {', '.join(row.group)}), run {row.run.identity} on {row.run.host}, "
        f"taken {row.taken_at} ({row.age_secs}s ago), {verdict}"
    )
