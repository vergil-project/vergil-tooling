"""Read the operations queue: the open ops issues of an org, as rows, flags and others.

The library behind ``vrg-queue operations`` (epic vergil-project/.github#1954).
An **ops issue** is one the org's automation App filed with
:func:`~vergil_tooling.lib.ops_report.report` (label
:data:`~vergil_tooling.lib.ops_report.LABEL`, title ``ops: <repo> / <job>
failing``). :func:`read_operations` reads every org it is given and returns one
:class:`OpsQueue`:

- a :class:`OpsRow` for each open ops issue, with its report counts, state,
  times, run link, latest triage record and the job's occurrences in the last 30
  days;
- an :class:`OtherItem` for each open child of the org's operations epic that
  the App did not file (a hand-filed item);
- an :class:`OpsFlag` for everything a human must look at: an edited, duplicate,
  unlinked, untrusted or unread issue, or an org with no single operations epic;
- an :class:`OrgStatus` for every org, so an org that could not be read is never
  taken for an empty one.

**Every read goes through the trust layer** (:mod:`vergil_tooling.lib.trust`,
epic vergil-project/.github#1467). An issue's state comes only from the App's
reports (:func:`~vergil_tooling.lib.ops_report.latest_state`); a triage record
or a weekly-check marker counts only from a trusted agent identity. An issue that
fails the trust check is flagged and skipped: nothing is read from it or
inferred from its title or body (an edited issue is named by its number only,
and no newer issue is guessed from it), and every skipped record is also printed
on stderr, metadata only, with :func:`~vergil_tooling.lib.trust.report_skipped`.

**A failed read is always visible.** Any error in :data:`READ_ERRORS` while an
org's own reads run (its epic search, App-filed search, epic children and
weekly-check marker) gives that org ``read=False`` with the error and a
``not read`` flag, and none of its partial results; the other orgs are
unaffected. An error reading one issue gives a ``not read`` flag naming it and
no row, and the org stays read. A missing GitHub token is re-raised.

Read-only: nothing is created or changed.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Literal, cast

from vergil_tooling.lib import (
    epic_chain,
    epics,
    github,
    ops_report,
    trust,
    trusted_authors,
)
from vergil_tooling.lib.epics import IssueRef
from vergil_tooling.lib.process_errors import error_text

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from vergil_tooling.lib.trusted_authors import TrustedAuthors

TriageOutcome = Literal["close", "watch", "work-it", "fix-task"]
FlagKind = Literal[
    "edited",
    "duplicate",
    "unlinked",
    "untrusted",
    "no operations epic",
    "more than one operations epic",
    "not read",
]

#: What one org's read can raise and still leave the other orgs readable.
#: ``github.MissingGitHubTokenError`` (a ``GitHubAPIError``) is not among the
#: errors handled: it is re-raised.
READ_ERRORS: tuple[type[Exception], ...] = (
    github.GitHubAPIError,
    trust.TrustReadError,
    trusted_authors.TrustedAuthorsNotConfiguredError,
    ValueError,
    github.NoInstallationError,
    github.AppAuthError,
    epics.EpicRefusalError,
)

#: How far back a job's occurrences are counted.
OCCURRENCE_WINDOW = timedelta(days=30)

# An item-level read failure: the item is flagged, the org stays read.
_ITEM_ERRORS = (github.GitHubAPIError, trust.TrustReadError, ValueError)

_AUTOMATION = frozenset({trust.Role.AUTOMATION})
_AGENTS = frozenset({trust.Role.AGENTS})
_REPORTERS = frozenset({trust.Role.AUTOMATION, trust.Role.AGENTS})

_JOB_TITLE_RE = re.compile(
    r"ops: (?P<repo>[A-Za-z0-9._-]+) / (?P<job>[A-Za-z0-9][A-Za-z0-9._-]*) failing"
)
_TRIAGE_FIRST_RE = re.compile(r"ops-triage: (\d{4}-\d{2}-\d{2})")
_OUTCOME_RE = re.compile(r"outcome: (close|watch|work-it|fix-task)")
_FIX_TASK_RE = re.compile(r"fix-task: ([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)#(\d+)")
_WEEKLY_RE = re.compile(r"ops-weekly-check: (\d{4}-\d{2}-\d{2})")
_RUN_RE = re.compile(r"^- run: (https://\S+)$", re.MULTILINE)
_RECOVERED_RE = re.compile(r"^Recovered on \d{4}-\d{2}-\d{2}, (https://\S+)\.$", re.MULTILINE)
_MARKERS = frozenset(
    {ops_report.MARKER_FAILURE, ops_report.MARKER_CANCELLED, ops_report.MARKER_RECOVERED}
)


@dataclass(frozen=True)
class Triage:
    """A triage record: *day* from its ``ops-triage:`` line, *at* the comment's own time."""

    day: date
    at: datetime
    outcome: TriageOutcome
    fix_task: IssueRef | None


@dataclass(frozen=True)
class OpsRow:
    """One open App-filed ops issue and the facts the review needs about it."""

    org: str
    ref: IssueRef
    job: str
    state: Literal["failing", "recovered"]
    failures: int
    cancels: int
    recoveries: int
    first_report: datetime
    latest_report: datetime
    run_url: str
    triage: Triage | None
    occurrences: int
    occurrences_skipped: int


@dataclass(frozen=True)
class OtherItem:
    """An open child of the operations epic that is not an App-filed ops issue."""

    org: str
    ref: IssueRef
    title: str
    created_at: datetime


@dataclass(frozen=True)
class OpsFlag:
    """Something a human must look at; *related* is the receiver of a ``duplicate``."""

    kind: FlagKind
    org: str
    ref: IssueRef | None
    related: IssueRef | None
    error: str | None


@dataclass(frozen=True)
class OrgStatus:
    """Whether an org was read, and what it held: *open_count* counts the items seen."""

    org: str
    read: bool
    error: str | None
    open_count: int
    epic: IssueRef | None
    weekly_check: date | None


@dataclass(frozen=True)
class OpsQueue:
    """The operations queue of every org asked for."""

    rows: tuple[OpsRow, ...]
    others: tuple[OtherItem, ...]
    flags: tuple[OpsFlag, ...]
    orgs: tuple[OrgStatus, ...]


# --- parsing -------------------------------------------------------------------


def _parse_time(text: str) -> datetime:
    """An ISO 8601 time as a timezone-aware ``datetime``; anything else is a ``ValueError``."""
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError(f"time {text!r} has no timezone")
    return moment


def _lines(body: str) -> list[str]:
    return [line.rstrip() for line in body.strip().splitlines()]


def _triage_of(comment: trust.TrustedComment) -> Triage | None:
    """*comment* as a triage record, or ``None`` when it is not a well-formed one."""
    lines = _lines(comment.body)
    first = _TRIAGE_FIRST_RE.fullmatch(lines[0]) if lines else None
    if first is None:
        return None
    outcomes = [m.group(1) for line in lines if (m := _OUTCOME_RE.fullmatch(line))]
    if len(outcomes) != 1:
        return None
    outcome = cast("TriageOutcome", outcomes[0])
    fix_lines = [line for line in lines if line.startswith("fix-task:")]
    fix_task: IssueRef | None = None
    if outcome == "fix-task":
        found = _FIX_TASK_RE.fullmatch(fix_lines[0]) if len(fix_lines) == 1 else None
        if found is None:
            return None
        fix_task = IssueRef(found.group(1), found.group(2), int(found.group(3)))
    elif fix_lines:
        return None
    try:
        day = date.fromisoformat(first.group(1))
        at = _parse_time(comment.at)
    except ValueError:
        return None
    return Triage(day, at, outcome, fix_task)


def parse_latest_triage(comments: Sequence[trust.TrustedComment]) -> Triage | None:
    """The latest valid triage record among the ``AGENTS`` comments, else ``None``.

    A comment is a triage record only when its author holds
    :attr:`~vergil_tooling.lib.trust.Role.AGENTS`, its first line is
    ``ops-triage: <YYYY-MM-DD>``, exactly one line is ``outcome: <close|watch|
    work-it|fix-task>``, and a ``fix-task`` outcome has exactly one well-formed
    ``fix-task: <owner>/<repo>#<N>`` line while no other outcome has one. One
    that fails is passed over for the next-latest valid one.
    """
    for comment in reversed(comments):
        if comment.role is not trust.Role.AGENTS:
            continue
        triage = _triage_of(comment)
        if triage is not None:
            return triage
    return None


def job_of(title: str) -> tuple[str, str] | None:
    """``(repo name, job)`` of an ops issue *title*, else ``None``.

    A title is ``ops: <repo> / <job> failing``.
    """
    found = _JOB_TITLE_RE.fullmatch(title)
    checked: tuple[str, str] | None = (
        None if found is None else (found.group("repo"), found.group("job"))
    )
    return checked


def occurrence_query(repo: str, title: str, *, since: date) -> str:
    """The search for *title*'s occurrences in *repo* (``owner/name``) created from *since*.

    A duplicate a concurrent run closed as not planned is left out.
    """
    return (
        f'repo:{repo} label:{ops_report.LABEL} in:title "{title}"'
        f' created:>={since.isoformat()} -reason:"not planned"'
    )


def sort_rows(rows: Iterable[OpsRow]) -> list[OpsRow]:
    """*rows* in review order: failing first, then newest report first, then oldest issue first."""
    return sorted(
        rows,
        key=lambda row: (
            row.state != "failing",
            -row.latest_report.timestamp(),
            row.first_report.timestamp(),
        ),
    )


# --- one org -------------------------------------------------------------------


def _ref_of(repo: str, number: int) -> IssueRef:
    owner, _, name = repo.partition("/")
    return IssueRef(owner, name, number)


def _key(ref: IssueRef) -> tuple[str, str, int]:
    """A ref's identity as GitHub compares it: owner and repo names are case-insensitive."""
    return (ref.owner.casefold(), ref.repo.casefold(), ref.number)


def _report(skipped: Sequence[trust.Skipped]) -> None:
    if skipped:
        trust.report_skipped(skipped, stream=sys.stderr)


def _operations_epics(org: str, authors: TrustedAuthors) -> list[IssueRef]:
    """The org's open operations epics in its ``.github``, by a trusted search, ascending."""
    prefix = epics.OPERATIONS.title_prefix
    labels = " ".join(f"label:{label}" for label in epics.OPERATIONS.labels)
    hits, skipped = trust.search_items(
        f'repo:{org}/.github is:open {labels} in:title "{prefix.strip()}"',
        kind="issue",
        authors=authors,
    )
    _report(skipped)
    found = {
        hit.number
        for hit in hits
        if hit.state == "OPEN"
        and hit.title.startswith(prefix)
        and all(label in hit.labels for label in epics.OPERATIONS.labels)
    }
    return [IssueRef(org, ".github", number) for number in sorted(found)]


def _weekly_check(epic: IssueRef, authors: TrustedAuthors) -> date | None:
    """The date of the latest ``ops-weekly-check:`` marker an agent left on *epic*."""
    content = trust.read_issue(
        f"{epic.owner}/{epic.repo}", epic.number, roles=_AGENTS, authors=authors
    )
    _report(content.skipped)
    for comment in reversed(content.comments):
        found = _WEEKLY_RE.fullmatch(comment.body.strip())
        if comment.role is not trust.Role.AGENTS or found is None:
            continue
        try:
            return date.fromisoformat(found.group(1))
        except ValueError:
            continue
    return None


@dataclass(frozen=True)
class _Occurrences:
    count: int
    skipped: int


class _OrgReader:
    """One org's read: collects its rows, others and flags as it goes."""

    def __init__(self, org: str, now: datetime, authors: TrustedAuthors) -> None:
        self.org = org
        self.now = now
        self.authors = authors
        self.rows: list[OpsRow] = []
        self.others: list[OtherItem] = []
        self.flags: list[OpsFlag] = []
        # The refs of items flagged ``not read``, ``edited`` or ``untrusted`` (rows
        # and others are counted from their own lists).
        self.flagged: dict[tuple[str, str, int], IssueRef] = {}
        self._occurrences: dict[tuple[str, str], _Occurrences | Exception] = {}

    def flag(
        self,
        kind: FlagKind,
        ref: IssueRef | None,
        *,
        related: IssueRef | None = None,
        error: str | None = None,
    ) -> None:
        self.flags.append(OpsFlag(kind, self.org, ref, related, error))
        if ref is not None and kind in ("not read", "edited", "untrusted"):
            self.flagged[_key(ref)] = ref

    def read(self) -> OrgStatus:
        """Read the org; raises the errors in :data:`READ_ERRORS` for its own reads."""
        found = _operations_epics(self.org, self.authors)
        epic: IssueRef | None = None
        if not found:
            self.flag("no operations epic", None)
        elif len(found) > 1:
            self.flag("more than one operations epic", None)
        else:
            epic = found[0]

        hits, skipped = ops_report.search_reports(
            f"org:{self.org} is:open label:{ops_report.LABEL}",
            state="open",
            authors=self.authors,
        )
        _report(skipped)
        children = epic_chain.chain_child_states(epic) if epic is not None else []
        weekly = _weekly_check(epic, self.authors) if epic is not None else None

        # What the App-filed search holds, by ref.
        trusted: list[tuple[trust.TrustedHit, str]] = []
        seen: set[tuple[str, str, int]] = set()
        for hit in hits:
            ref = _ref_of(hit.repo, hit.number)
            seen.add(_key(ref))
            parsed = job_of(hit.title)
            if parsed is None:
                self.flag("not read", ref, error="title does not parse")
            else:
                trusted.append((hit, parsed[1]))
        for ref in self._flag_skipped(skipped):
            seen.add(_key(ref))

        self._flag_duplicates([hit for hit, _ in trusted])
        if epic is not None:
            self._flag_unlinked([hit for hit, _ in trusted], children)
            self._read_others(children, seen)
        for hit, job in sorted(trusted, key=lambda pair: pair[0].number):
            self._read_row(hit, job)

        counted = {_key(row.ref) for row in self.rows}
        counted |= {_key(item.ref) for item in self.others}
        counted |= set(self.flagged)
        return OrgStatus(self.org, True, None, len(counted), epic, weekly)

    def _flag_skipped(self, skipped: Sequence[trust.Skipped]) -> list[IssueRef]:
        """Flag each skipped record of the App-filed search: ``edited`` or ``untrusted``."""
        refs: dict[tuple[str, str, int], IssueRef] = {}
        causes: dict[tuple[str, str, int], list[str]] = {}
        edited: set[tuple[str, str, int]] = set()
        for item in skipped:
            ref = _ref_of(item.repo, item.number)
            key = _key(ref)
            refs[key] = ref
            if (item.kind, item.field) in ops_report.EDITED_SKIPS:
                edited.add(key)
            else:
                causes.setdefault(key, []).append(f"{item.kind}: {item.cause}")
        for key, ref in sorted(refs.items(), key=lambda pair: pair[1].number):
            if key in edited:
                self.flag("edited", ref)
            else:
                self.flag("untrusted", ref, error="; ".join(dict.fromkeys(causes[key])))
        return list(refs.values())

    def _flag_duplicates(self, hits: Sequence[trust.TrustedHit]) -> None:
        """Flag each trusted issue but the oldest of those sharing one ``(repo, title)``."""
        groups: dict[tuple[str, str], list[trust.TrustedHit]] = {}
        for hit in hits:
            groups.setdefault((hit.repo.casefold(), hit.title), []).append(hit)
        for group in groups.values():
            ordered = sorted(group, key=lambda hit: hit.number)
            oldest = _ref_of(ordered[0].repo, ordered[0].number)
            for hit in ordered[1:]:
                self.flag("duplicate", _ref_of(hit.repo, hit.number), related=oldest)

    def _flag_unlinked(
        self, hits: Sequence[trust.TrustedHit], children: Sequence[epics.ChildState]
    ) -> None:
        linked = {_key(child.ref) for child in children}
        for hit in sorted(hits, key=lambda hit: hit.number):
            ref = _ref_of(hit.repo, hit.number)
            if _key(ref) not in linked:
                self.flag("unlinked", ref)

    def _read_others(
        self, children: Sequence[epics.ChildState], app_filed: set[tuple[str, str, int]]
    ) -> None:
        """The open epic children the App-filed search did not hold, each read for its body."""
        for child in children:
            if child.state != "OPEN" or _key(child.ref) in app_filed:
                continue
            repo = f"{child.ref.owner}/{child.ref.repo}"
            try:
                content = trust.read_issue(repo, child.ref.number, authors=self.authors)
                created = _parse_time(content.created_at)
            except github.MissingGitHubTokenError:
                raise
            except _ITEM_ERRORS as exc:
                self.flag("not read", child.ref, error=error_text(exc, output=False))
                continue
            _report(content.skipped)
            if content.body is None:
                body = [s for s in content.skipped if s.field == "body"]
                why = f"{body[0].kind}: {body[0].cause}" if body else "the body is not trusted"
                self.flag("untrusted", child.ref, error=why)
                continue
            self.others.append(OtherItem(self.org, child.ref, child.title, created))
        self.others.sort(key=lambda item: (item.created_at, item.ref.number))

    def _count_occurrences(self, ref: IssueRef, title: str) -> _Occurrences:
        """The job's occurrences in the window (one search per ``(repo, title)``)."""
        key = (f"{ref.owner}/{ref.repo}".casefold(), title)
        if key not in self._occurrences:
            since = (self.now - OCCURRENCE_WINDOW).date()
            query = occurrence_query(f"{ref.owner}/{ref.repo}", title, since=since)
            try:
                hits, skipped = ops_report.search_reports(query, title=title, authors=self.authors)
            except github.MissingGitHubTokenError:
                raise
            except _ITEM_ERRORS as exc:
                self._occurrences[key] = exc
            else:
                _report(skipped)
                self._occurrences[key] = _Occurrences(len(hits), len(skipped))
        found = self._occurrences[key]
        if isinstance(found, Exception):
            raise found
        return found

    def _read_row(self, hit: trust.TrustedHit, job: str) -> None:
        ref = _ref_of(hit.repo, hit.number)
        try:
            row = self._row(ref, hit.title, job)
        except github.MissingGitHubTokenError:
            raise
        except _ITEM_ERRORS as exc:
            self.flag("not read", ref, error=error_text(exc, output=False))
            return
        if isinstance(row, str):
            self.flag("not read", ref, error=row)
        elif isinstance(row, OpsFlag):
            self.flag(row.kind, ref, error=row.error)
        else:
            self.rows.append(row)

    def _row(self, ref: IssueRef, title: str, job: str) -> OpsRow | OpsFlag | str:
        """The row of *ref*, an ``untrusted`` flag when its body no longer holds, or why not."""
        content = trust.read_issue(
            f"{ref.owner}/{ref.repo}", ref.number, roles=_REPORTERS, authors=self.authors
        )
        _report(content.skipped)
        if content.body is None or content.body_role is not trust.Role.AUTOMATION:
            body = [s for s in content.skipped if s.field == "body"]
            why = f"{body[0].kind}: {body[0].cause}" if body else "the body is not trusted"
            return OpsFlag("untrusted", self.org, ref, None, why)
        reports = _reports(content.body, content)
        if not reports:
            return "no report of the App was found"
        latest = max(enumerate(reports), key=lambda pair: (pair[1].at, pair[0]))[1]
        run_url = _run_url(latest)
        if run_url is None:
            return "the latest report has no run link"
        counts = [report.marker for report in reports]
        occurrences = self._count_occurrences(ref, title)
        return OpsRow(
            org=self.org,
            ref=ref,
            job=job,
            state=ops_report.latest_state(content),
            failures=counts.count(ops_report.MARKER_FAILURE),
            cancels=counts.count(ops_report.MARKER_CANCELLED),
            recoveries=counts.count(ops_report.MARKER_RECOVERED),
            first_report=_parse_time(content.created_at),
            latest_report=latest.at,
            run_url=run_url,
            triage=parse_latest_triage(content.comments),
            occurrences=occurrences.count,
            occurrences_skipped=occurrences.skipped,
        )


@dataclass(frozen=True)
class _Report:
    marker: str
    at: datetime
    text: str


def _reports(body: str, content: trust.IssueContent) -> list[_Report]:
    """The App's reports on an issue, in order: its *body*, then each ``AUTOMATION`` comment.

    *body* is the issue's trusted body, written by the App; *content* holds the comments.
    """
    pieces = [(body, content.created_at)]
    pieces += [(c.body, c.at) for c in content.comments if c.role is trust.Role.AUTOMATION]
    reports = []
    for text, at in pieces:
        first = text.strip().partition("\n")[0].strip()
        if first in _MARKERS:
            reports.append(_Report(first, _parse_time(at), text))
    return reports


def _run_url(report: _Report) -> str | None:
    """The run link in a report's own line form, else ``None``."""
    pattern = _RECOVERED_RE if report.marker == ops_report.MARKER_RECOVERED else _RUN_RE
    found = pattern.search(report.text)
    checked: str | None = None if found is None else found.group(1)
    return checked


# --- every org -----------------------------------------------------------------


def read_operations(
    orgs: Sequence[str], *, now: datetime, authors: TrustedAuthors | None = None
) -> OpsQueue:
    """Read the operations queue of every org in *orgs*, each as its own org.

    *now* must be timezone-aware. Each org is read with its own App
    installation (:func:`~vergil_tooling.lib.github.target_org`). An error in
    :data:`READ_ERRORS` from an org's own reads gives that org
    ``OrgStatus(read=False, error=...)`` and a ``not read`` flag, and none of its
    other results; the others are read regardless. *authors* defaults to the
    loaded trusted-authors configuration. A missing GitHub token is re-raised.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if authors is None:
        authors = trusted_authors.load_trusted_authors()
    rows: list[OpsRow] = []
    others: list[OtherItem] = []
    flags: list[OpsFlag] = []
    statuses: list[OrgStatus] = []
    for org in orgs:
        reader = _OrgReader(org, now, authors)
        try:
            with github.target_org(org):
                status = reader.read()
        except github.MissingGitHubTokenError:
            raise
        except READ_ERRORS as exc:
            message = error_text(exc, output=False)
            statuses.append(OrgStatus(org, False, message, 0, None, None))
            flags.append(OpsFlag("not read", org, None, None, message))
            continue
        statuses.append(status)
        rows += reader.rows
        others += reader.others
        flags += reader.flags
    return OpsQueue(tuple(rows), tuple(others), tuple(flags), tuple(statuses))
