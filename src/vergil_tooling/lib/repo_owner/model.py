"""The repo ownership record, its errors and its timing constant.

Spec §5.1 and §5.2 of epic vergil-project/.github#1818: the ownership ref
``refs/vergil/repo-owner`` points at a one-file commit whose file is the JSON
form of an :class:`OwnerRecord`. The record names the epic that owns the repo,
the coordinated release task it is held for, the group of repos the task takes,
the run that took it and when.

The error classes are this package's own. :class:`RepoOwnerError` is the base;
a failure here is never a :class:`ReleaseLockError`, so a release-lock handler
never catches an ownership failure.
"""

from __future__ import annotations

import dataclasses
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

#: How long a take that finds the repos held waits before it tries again, in
#: seconds. The wait holds nothing between attempts (spec §5.5, step 2).
OWNERSHIP_RETRY_SECS = 300

#: ``<owner>/<repo>``, the full name of a repo.
_REPO = re.compile(r"[\w.-]+/[\w.-]+")
#: ``<owner>/<repo>#<n>``, the full ref of an epic or a task.
_ISSUE_REF = re.compile(r"[\w.-]+/[\w.-]+#[1-9][0-9]*")


class RepoOwnerError(Exception):
    """A repo-ownership ref could not be read or written."""


class OwnerReadError(RepoOwnerError):
    """A repo-ownership ref could not be read: whether it is present cannot be told."""


class OwnerWriteError(RepoOwnerError):
    """A repo-ownership ref write failed for any reason but a lease mismatch."""


class OwnerParseError(ValueError):
    """An ownership record's JSON text is not a valid :class:`OwnerRecord`."""


def _require_utc(name: str, value: str) -> None:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        msg = f"{name} is not an ISO 8601 timestamp: {value!r}"
        raise ValueError(msg) from None
    if parsed.utcoffset() != timedelta(0):
        msg = f"{name} is not in UTC: {value!r}"
        raise ValueError(msg)


@dataclass(frozen=True)
class RunIdentity:
    """The run that took an ownership: who runs it, where, from which state directory."""

    identity: str
    host: str
    run_dir: str
    token: str

    def __post_init__(self) -> None:
        for name in ("identity", "host", "run_dir", "token"):
            if not getattr(self, name):
                msg = f"{name} is empty"
                raise ValueError(msg)


@dataclass(frozen=True)
class OwnerRecord:
    """A repo's ownership: the epic and task that hold it, for which group, taken by which run."""

    epic: str  # "<owner>/<repo>#<n>", the primary epic
    task: str  # "<owner>/<repo>#<n>", the coordinated release task
    group: tuple[str, ...]  # full repo names, in take order (sorted)
    run: RunIdentity
    taken_at: str  # ISO 8601 UTC

    def __post_init__(self) -> None:
        for name in ("epic", "task"):
            if not _ISSUE_REF.fullmatch(getattr(self, name)):
                msg = f"{name} is not <owner>/<repo>#<n>: {getattr(self, name)!r}"
                raise ValueError(msg)
        if not self.group:
            msg = "group is empty"
            raise ValueError(msg)
        for repo in self.group:
            if not _REPO.fullmatch(repo):
                msg = f"group names {repo!r}, not an <owner>/<repo>"
                raise ValueError(msg)
        if any(earlier >= later for earlier, later in zip(self.group, self.group[1:], strict=False)):
            msg = f"group is not sorted, with no repo twice: {list(self.group)!r}"
            raise ValueError(msg)
        _require_utc("taken_at", self.taken_at)


def to_json(rec: OwnerRecord) -> str:
    """The ownership file's text for *rec*."""
    data = {
        "epic": rec.epic,
        "task": rec.task,
        "group": list(rec.group),
        "run": dataclasses.asdict(rec.run),
        "taken_at": rec.taken_at,
    }
    return json.dumps(data, indent=2, sort_keys=True) + "\n"


_FIELDS = frozenset({"epic", "task", "group", "run", "taken_at"})
_RUN_FIELDS = frozenset(f.name for f in dataclasses.fields(RunIdentity))


def from_json(text: str) -> OwnerRecord:
    """Parse an ownership file's text, raising :class:`OwnerParseError` naming what is wrong."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        msg = f"the ownership record is not valid JSON: {exc}"
        raise OwnerParseError(msg) from None
    if not isinstance(data, dict):
        msg = "the ownership record is not a JSON object"
        raise OwnerParseError(msg)
    if set(data) != _FIELDS:
        msg = (
            f"the ownership record has fields {sorted(data)}, not {sorted(_FIELDS)}"
        )
        raise OwnerParseError(msg)
    run = data["run"]
    group = data["group"]
    if not isinstance(run, dict) or set(run) != _RUN_FIELDS:
        msg = "the ownership record's run is not a run identity"
        raise OwnerParseError(msg)
    if not isinstance(group, list) or not all(isinstance(repo, str) for repo in group):
        msg = "the ownership record's group is not a list of repo names"
        raise OwnerParseError(msg)
    try:
        return OwnerRecord(
            epic=_text(data, "epic"),
            task=_text(data, "task"),
            group=tuple(group),
            run=RunIdentity(**{name: _text(run, name) for name in _RUN_FIELDS}),
            taken_at=_text(data, "taken_at"),
        )
    except ValueError as exc:
        msg = f"the ownership record is not valid: {exc}"
        raise OwnerParseError(msg) from None


def _text(data: dict[str, object], name: str) -> str:
    value = data[name]
    if not isinstance(value, str):
        msg = f"the ownership record's {name} is not a string"
        raise OwnerParseError(msg)
    return value
