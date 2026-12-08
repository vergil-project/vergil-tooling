"""Report an unattended job's result on its ops issue (epic vergil-project/.github#1494).

One call at the end of every unattended job's run (spec §5.2). A job is named
by its **report key**: the repo it ran in and a stable job name, never the
workflow file. Its ops issue is the one open issue in that repo titled
:func:`report_title`, labelled :data:`LABEL` and opened by the org's
automation App, under the org's operations epic
(:func:`~vergil_tooling.lib.epics.ensure_operations_epic`).

- **failure / cancelled**: no open issue → create one, naming the run, the
  step, the date and the previous occurrence; an open issue → a comment with
  the same facts.
- **success**: a ``recovered`` comment on an open issue whose latest trusted
  report is a failure or a cancel; otherwise nothing.
- **no result** (every GitHub job of the named job skipped): nothing at all.

**A run closes only its own duplicate.** Nothing here closes an issue except
one case. Concurrent runs for one job can each open an issue before any of
them sees the others. After a create, the run lists the open ops issues
again; if one is older (lower-numbered) than the issue it just made, that
older issue is the survivor. The run posts its report on the survivor as a
comment, then closes its own new issue as not planned, naming the survivor.
A run never closes an issue it did not create. A recovered issue stays open
for the human, or an agent working the queue, to close (spec §2.3).

The duplicate check narrows the race but does not close it. The newer run
closes itself only when its re-check lists the older issue. If the search
index has not yet listed the older issue to it, the newer run keeps its
issue. The older run keeps its own too, since the newer issue is not older
than it. Both then stay open until a human closes one.

**Every read goes through the trust layer** (:mod:`vergil_tooling.lib.trust`,
epic vergil-project/.github#1467). An issue counts only when its author, its
body's editors and everyone who renamed it hold :attr:`~trust.Role.AUTOMATION`,
and a report comment counts only when the App wrote it: an outsider's issue
with the same title and label, or an outsider's comment carrying a marker,
is never acted on. The previous-occurrence lookup follows the same rule.

**A skipped, edited ops issue is named by number only.** When someone other
than the App edits an open ops issue's body or renames it, the lookup skips
it and the next failure opens a second issue. That new issue's body names
each such skipped issue (:func:`skipped_open_reports`) by its number, so the
job's history stays linked, and nothing else of it: its text is never read,
quoted or acted on. Only an issue the App opened counts; an outsider's issue
found by the same search is never named.

**Public text only:** a body or comment holds a marker line and the job, run
link, step, date, other open issues, skipped edited issues (numbers only) and
previous occurrence; never log text
or environment values (spec §2.3).
"""

from __future__ import annotations

import logging
import re
import sys
import time
from typing import TYPE_CHECKING, Literal, get_args

from vergil_tooling.lib import epic_chain, epics, github, retry, trust
from vergil_tooling.lib.labels import ensure_labels
from vergil_tooling.lib.markdown_escape import escape_inline
from vergil_tooling.lib.process_errors import error_text
from vergil_tooling.lib.trusted_authors import load_trusted_authors

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import date

    from vergil_tooling.lib.trusted_authors import TrustedAuthors

log = logging.getLogger(__name__)

Result = Literal["success", "failure", "cancelled"]
Outcome = Literal["created", "commented", "recovered", "nothing"]
State = Literal["failing", "recovered"]

#: The GitHub job results a named job's result combines (``needs.<job>.result``).
JOB_RESULTS: tuple[str, ...] = (*get_args(Result), "skipped")
# The order a named job's results win in (spec §5.3).
_PRECEDENCE: tuple[Result, ...] = ("failure", "cancelled", "success")

#: The label of an ops issue the reporter files; it never matches one filed by hand.
LABEL = "ops-report"

#: The first line of every report the reporter writes, body or comment.
MARKER_FAILURE = "ops-report: failure"
MARKER_CANCELLED = "ops-report: cancelled"
MARKER_RECOVERED = "ops-report: recovered"
_MARKERS: dict[Result, str] = {
    "failure": MARKER_FAILURE,
    "cancelled": MARKER_CANCELLED,
    "success": MARKER_RECOVERED,
}
_STATE_OF_MARKER: dict[str, State] = {
    MARKER_FAILURE: "failing",
    MARKER_CANCELLED: "failing",
    MARKER_RECOVERED: "recovered",
}

#: How long a create waits for the title lookup to list the new issue.
VISIBILITY_BUDGET_SECS = epics.STANDING_EPIC_VISIBILITY_BUDGET_SECS

# A job or bare repo name goes into a title and a search phrase verbatim, so
# each is held to GitHub's repo-name characters (a repo may be ``.github``).
_REPO_NAME_RE = re.compile(r"[A-Za-z0-9._-]+")
_JOB_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_AUTOMATION = frozenset({trust.Role.AUTOMATION})


class OpsReportError(RuntimeError):
    """A report could not be completed; the message names any issue it created."""


def combine_results(results: Sequence[str]) -> Result | None:
    """The one result of a named job from its GitHub jobs' results (spec §5.3).

    Any ``failure`` → failure; else any ``cancelled`` → cancelled; else at
    least one ``success`` → success; all ``skipped`` → ``None`` (no report).
    An empty sequence, or a value that is not a GitHub job result, raises
    :class:`ValueError`.
    """
    if not results:
        raise ValueError("no job results to combine")
    unknown = sorted({r for r in results if r not in JOB_RESULTS})
    if unknown:
        raise ValueError(
            f"unknown job result(s) {', '.join(map(repr, unknown))};"
            f" expected {', '.join(JOB_RESULTS)}"
        )
    for result in _PRECEDENCE:
        if result in results:
            return result
    return None


def check_job_name(job: str) -> str:
    """*job*, refused unless it is a valid stable job name."""
    if not _JOB_NAME_RE.fullmatch(job):
        raise ValueError(
            f"invalid job name {job!r}: use letters, digits, '.', '_' and '-',"
            " starting with a letter or digit"
        )
    return job


def report_title(repo: str, job: str) -> str:
    """The ops issue title of *job* in *repo* (the bare repo name)."""
    if not _REPO_NAME_RE.fullmatch(repo):
        raise ValueError(f"invalid repo name {repo!r}: a bare repo name, without its owner")
    return f"ops: {repo} / {check_job_name(job)} failing"


def _split(repo: str) -> tuple[str, str]:
    owner, sep, name = repo.partition("/")
    if not sep or not owner or not name or "/" in name:
        raise ValueError(f"repo must be OWNER/NAME, got {repo!r}")
    return owner, name


# A skip that shows the App opened the issue and someone else changed it: a body
# edit (the author passed, an editor did not) or a rename (the body passed).
EDITED_SKIPS: frozenset[tuple[str, str]] = frozenset({("edit", "body"), ("event", "title")})


def search_reports(
    query: str,
    *,
    state: Literal["open", "closed"] | None = None,
    title: str | None = None,
    authors: TrustedAuthors | None = None,
) -> tuple[list[trust.TrustedHit], list[trust.Skipped]]:
    """The ops issues GitHub's *query* finds that the trust layer accepts, and its skips.

    The one search-and-filter every reader of ops issues shares
    (:func:`_search`, :mod:`vergil_tooling.lib.ops_queue`). *query* is GitHub
    search syntax and must itself ask for the :data:`LABEL` label. The hits
    returned are those the layer accepts with the automation App as the body's
    author and every editor and renamer, still holding the label, and, when
    given, in *state* and with exactly *title*. The skipped records are the
    layer's own, metadata only, left for the caller to report: this function
    prints nothing.
    """
    hits, skipped = trust.search_items(query, kind="issue", roles=_AUTOMATION, authors=authors)
    kept = [
        hit
        for hit in hits
        if (state is None or hit.state == state.upper())
        and (title is None or hit.title == title)
        and LABEL in hit.labels
        and hit.body_role is trust.Role.AUTOMATION
    ]
    return kept, skipped


def _search(
    repo: str,
    job: str,
    state: Literal["open", "closed"],
    authors: TrustedAuthors | None,
    *,
    exclude_not_planned: bool = False,
) -> tuple[list[int], list[int]]:
    """``(reports, edited)``: *state* ops issues of *job* in *repo*, each ascending.

    *reports* are the App-opened issues with *job*'s exact title and the label
    that the trust layer accepts. *edited* are the numbers of the search's
    results the layer skipped because someone other than the App edited or
    renamed an issue the App opened; only their numbers are kept. With
    *exclude_not_planned*, the GitHub search itself also drops issues closed as
    not planned.
    """
    _, name = _split(repo)
    title = report_title(name, job)
    query = f'repo:{repo} is:{state} label:{LABEL} in:title "{title}"'
    if exclude_not_planned:
        query += " -reason:not-planned"
    hits, skipped = search_reports(
        query,
        state=state,
        title=title,
        authors=authors,
    )
    trust.report_skipped(skipped, stream=sys.stderr)
    reports = sorted(hit.number for hit in hits)
    edited = sorted({item.number for item in skipped if (item.kind, item.field) in EDITED_SKIPS})
    return reports, edited


def _reports(
    repo: str,
    job: str,
    state: Literal["open", "closed"],
    authors: TrustedAuthors | None,
    *,
    exclude_not_planned: bool = False,
) -> list[int]:
    """App-opened *state* issues in *repo* with *job*'s exact title and the label, ascending."""
    return _search(repo, job, state, authors, exclude_not_planned=exclude_not_planned)[0]


def find_open_reports(repo: str, job: str, *, authors: TrustedAuthors | None = None) -> list[int]:
    """The open ops issues of *job* in *repo* (``owner/name``), oldest first.

    Only issues the org's automation App opened, with the exact title and the
    :data:`LABEL` label, whose body and title no one else changed. A closed
    issue is never matched.
    """
    return _reports(repo, job, "open", authors)


def skipped_open_reports(
    repo: str, job: str, *, authors: TrustedAuthors | None = None
) -> list[int]:
    """The open ops issues of *job* in *repo* the lookup skipped as edited, ascending.

    The numbers of the open issues the search for *job*'s title and the
    :data:`LABEL` label found that the org's automation App opened and someone
    else then edited (its body) or renamed. Only the numbers: the trust layer
    hands back no text of a skipped issue. An outsider-opened issue is never
    listed.
    """
    return _search(repo, job, "open", authors)[1]


def previous_occurrence(
    repo: str, job: str, *, authors: TrustedAuthors | None = None
) -> int | None:
    """The most recent closed ops issue of *job* in *repo*, by the same rule, else ``None``.

    An ops issue closed as not planned is skipped: a concurrent run's duplicate
    (see the module docstring) is closed that way, and it is not a real occurrence.
    """
    closed = _reports(repo, job, "closed", authors, exclude_not_planned=True)
    return closed[-1] if closed else None


def latest_state(content: trust.IssueContent) -> State:
    """Whether an ops issue's latest trusted report is a failure or a recovery.

    Reads the body and the comments the automation App wrote, in order; the
    last whose first line is a marker decides. Untrusted text never counts. An
    issue with no trusted marker (its body was edited by someone else) reads
    as failing, so the next green run records the recovery.
    """
    pieces: list[str] = []
    if content.body is not None and content.body_role is trust.Role.AUTOMATION:
        pieces.append(content.body)
    pieces += [c.body for c in content.comments if c.role is trust.Role.AUTOMATION]
    state: State = "failing"
    for text in pieces:
        first = text.strip().partition("\n")[0].strip()
        if first in _STATE_OF_MARKER:
            state = _STATE_OF_MARKER[first]
    return state


def check_run_url(run_url: str) -> str:
    """*run_url*, refused unless it is one ``https://`` URL with no whitespace."""
    if not run_url.startswith("https://") or any(c.isspace() for c in run_url):
        raise ValueError(f"the run URL must be one https:// URL, got {run_url!r}")
    return run_url


def check_step(step: str) -> str:
    """*step*, refused unless it is one non-empty line."""
    if not step.strip() or "\n" in step or "\r" in step:
        raise ValueError(f"the step name must be one non-empty line, got {step!r}")
    return step.strip()


def _text(
    result: Result,
    *,
    job: str,
    run_url: str,
    step: str | None,
    today: date,
    others: Sequence[int] = (),
    previous: int | None = None,
    edited: Sequence[int] = (),
) -> str:
    """A report's text: its marker line, then the public facts only."""
    lines = [_MARKERS[result], ""]
    if result == "success":
        lines.append(f"Recovered on {today.isoformat()}, {run_url}.")
        lines.append("")
        lines.append(f"- job: `{job}`")
    else:
        lines.append(f"- job: `{job}`")
        lines.append(f"- run: {run_url}")
        lines.append(f"- step: {escape_inline(step) if step else 'not named'}")
        lines.append(f"- date: {today.isoformat()}")
    if others:
        lines.append(
            f"- also open with this title: {', '.join(f'#{n}' for n in others)}"
            " (none is closed automatically)"
        )
    lines += [f"- skipped (edited by someone other than the App): #{n}" for n in edited]
    if previous is not None:
        lines.append(f"- previous occurrence: #{previous}")
    return "\n".join(lines) + "\n"


def _ensure_linked(issue: epics.IssueRef, epic: epics.IssueRef) -> None:
    """Link *issue* into *epic*'s chain when it is unlinked or under another epic.

    The parent read is chain-aware, so an issue linked in a continuation of
    *epic* counts as linked. The link goes through the chain layer
    (:func:`epic_chain.link_into`, or :func:`epic_chain.move_into` for an issue
    under another epic, in one atomic re-parent).
    """
    parent = epics.native_parent_of(issue)
    if parent == epic:
        return
    try:
        if parent is None:
            epic_chain.link_into(epic, issue)
        else:
            epic_chain.move_into(epic, issue)
    except Exception as exc:
        raise OpsReportError(
            f"{issue.slug} is not linked under the operations epic {epic.slug}"
            f" (its parent: {parent.slug if parent else 'none'}) and linking it failed:"
            f" {error_text(exc)}. {epic_chain.unlinked_hint(issue, epic, exc)}"
        ) from exc


def _comment(repo: str, number: int, body: str) -> None:
    github.run("issue", "comment", str(number), "--repo", repo, "--body", body)


def _await_listed(
    repo: str,
    job: str,
    created: int,
    *,
    authors: TrustedAuthors | None,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> None:
    """Block until :func:`find_open_reports` lists *created* (``epics._await_listed``'s pattern).

    The search behind the lookup is eventually consistent; a run right behind
    this one must find the new issue rather than open a second.
    """

    def probe() -> list[int]:
        try:
            return find_open_reports(repo, job, authors=authors)
        except Exception as exc:
            raise OpsReportError(
                f"created {repo}#{created} but checking that it is listed failed:"
                f" {error_text(exc)}; a later report could open a duplicate"
            ) from exc

    def on_wait(_seen: list[int], delay: float) -> None:
        log.warning("%s#%d not listed yet, rechecking in %.1fs", repo, created, delay)

    listed, seen = retry.poll_until(
        probe,
        lambda found: created in found,
        budget=VISIBILITY_BUDGET_SECS,
        sleep=sleep,
        clock=clock,
        on_wait=on_wait,
    )
    if not listed:
        raise OpsReportError(
            f"created {repo}#{created} but it is still not listed after"
            f" {VISIBILITY_BUDGET_SECS:g}s (saw {seen or 'none'}); a later report"
            " could open a duplicate"
        )


def report(
    repo: str,
    job: str,
    result: Result | None,
    *,
    run_url: str,
    step: str | None,
    today: date,
    sleep: Callable[[float], None] | None = None,
    clock: Callable[[], float] | None = None,
) -> Outcome:
    """Report *job*'s *result* in *repo* (``owner/name``) on its ops issue.

    ``None`` (every GitHub job skipped) reads and writes nothing. Any failed
    read or write raises. Only a run's own just-created issue is ever closed, and
    only when a concurrent run's older issue is open (:func:`_create`). Two open
    ops issues for the key (a race) get the report on the oldest, naming the
    others. Every issue
    found or created is linked under the org's operations epic if it is not
    already. *sleep* and *clock* are the create's visibility wait's, for tests.
    """
    if result is None:
        return "nothing"
    if result not in _MARKERS:
        raise ValueError(f"unknown result {result!r}")
    _, name = _split(repo)
    title = report_title(name, job)
    run_url = check_run_url(run_url)
    if step is not None:
        step = check_step(step)
    authors = load_trusted_authors()
    found, edited = _search(repo, job, "open", authors)
    if not found:
        if result == "success":
            return "nothing"
        return _create(
            repo,
            job,
            title,
            result,
            run_url=run_url,
            step=step,
            today=today,
            authors=authors,
            edited=edited,
            sleep=sleep or time.sleep,
            clock=clock or time.monotonic,
        )
    oldest, others = found[0], found[1:]
    owner, _ = _split(repo)
    _ensure_linked(epics.IssueRef(owner, name, oldest), epics.ensure_operations_epic(repo))
    if result == "success":
        content = trust.read_issue(repo, oldest, roles=_AUTOMATION, authors=authors)
        trust.report_skipped(content.skipped, stream=sys.stderr)
        if latest_state(content) == "recovered":
            return "nothing"
    text = _text(result, job=job, run_url=run_url, step=step, today=today, others=others)
    _comment(repo, oldest, text)
    return "recovered" if result == "success" else "commented"


def _create(
    repo: str,
    job: str,
    title: str,
    result: Result,
    *,
    run_url: str,
    step: str | None,
    today: date,
    authors: TrustedAuthors,
    edited: Sequence[int],
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> Outcome:
    """Open *job*'s ops issue under the operations epic and wait until it is listed.

    Its body names each skipped, edited open ops issue in *edited* by number.
    Then it re-lists the open ops issues. If an older one is open, a concurrent
    run opened that one first: this run comments its report there, closes the
    issue it just created as a duplicate, and returns ``"commented"``. Otherwise
    it returns ``"created"``.
    """
    epic = epics.ensure_operations_epic(repo)
    # The chain layer's capacity check, before the create (epic
    # vergil-project/.github#1609, spec §4.5): a closed epic and the depth
    # limit raise an EpicRefusalError with
    # nothing created, so a refused link never orphans an ops issue.
    epic_chain.check_capacity(epic)
    previous = previous_occurrence(repo, job, authors=authors)
    ensure_labels(repo, [LABEL])
    body = _text(
        result,
        job=job,
        run_url=run_url,
        step=step,
        today=today,
        previous=previous,
        edited=edited,
    )
    url = github.create_issue(repo=repo, title=title, body=body, labels=[LABEL])
    try:
        number = int(url.strip().rstrip("/").rsplit("/", 1)[-1])
    except ValueError as exc:
        raise OpsReportError(f"created an issue but cannot read its number from {url!r}") from exc
    owner, name = _split(repo)
    _ensure_linked(epics.IssueRef(owner, name, number), epic)
    _await_listed(repo, job, number, authors=authors, sleep=sleep, clock=clock)
    listed = _listed_after_create(repo, job, number, authors=authors)
    if not listed or listed[0] >= number:
        return "created"
    # A concurrent run opened an older issue for this job: it survives. This run
    # posts its report there and closes the duplicate it just made.
    oldest = listed[0]
    others = [n for n in listed if n not in (oldest, number)]
    _ensure_linked(epics.IssueRef(owner, name, oldest), epic)
    text = _text(result, job=job, run_url=run_url, step=step, today=today, others=others)
    try:
        _comment(repo, oldest, text)
    except Exception as exc:
        raise OpsReportError(
            f"{repo}#{number} duplicates {repo}#{oldest}, and commenting the report on"
            f" {repo}#{oldest} failed: {error_text(exc)}; {repo}#{number} is still open"
        ) from exc
    try:
        github.close_issue(
            repo,
            number,
            comment=f"Duplicate of #{oldest}: a concurrent run opened it first.",
            reason="not planned",
        )
    except Exception as exc:
        raise OpsReportError(
            f"posted the report on {repo}#{oldest}, but closing its duplicate"
            f" {repo}#{number} failed: {error_text(exc)}"
        ) from exc
    return "commented"


def _listed_after_create(
    repo: str, job: str, created: int, *, authors: TrustedAuthors
) -> list[int]:
    """The open ops issues of *job* in *repo*, oldest first, for the duplicate check.

    Read once *created* is listed. A failed read raises, naming the issue this
    run created, so the duplicate it may be is never left unnoticed.
    """
    try:
        return find_open_reports(repo, job, authors=authors)
    except Exception as exc:
        raise OpsReportError(
            f"created {repo}#{created} but checking for a duplicate failed:"
            f" {error_text(exc)}; {repo}#{created} stays open unchecked"
        ) from exc
