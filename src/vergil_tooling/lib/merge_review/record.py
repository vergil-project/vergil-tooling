"""The merge-review record: a machine-readable line in merge review's closing comment.

Merge review posts one closing comment on the task issue per run, from both
of its entry points (the review before the first submit, and the review of a
fix to an open PR). That comment, by the agent login, is the one
merge-review record (epic vergil-project/.github#1384, spec §4.6). Its record
line names the head the run judged, the change fingerprint
(:mod:`vergil_tooling.lib.change_fingerprint`) and the outcome::

    Merge review record: head=<sha> fingerprint=<hex> outcome=<eligible|not-eligible (<reason>)>

Submit, the watch and the audit read the records with :func:`records`, built
on the trust layer's comment stream: the human's and the agents' comments
are read, and only an agent-posted comment can be a record.

The closing comment's lines, in order, are the eligibility line, the
``Branch as reviewed:`` line (a fix to an open PR only), the record line, and
then the rest the skill writes (the closing state of every item). The branch
line's value is computed from the run's own state files
(:func:`branch_as_reviewed`), never taken from the comment's body.

The closing comment ends with its counts record, a
:mod:`~vergil_tooling.lib.machine_record` line of kind ``merge-review-counts``
that the tool writes, never the skill: the run's findings by kind, security
findings excluded, computed from the run's own result files
(:func:`run_counts`), or ``null`` for a run with no review result. Each result
counted there first passes its capture check, as ``vrg-merge-review-check``
checks it: a result edited after its capture is a refusal, not a count. An older
comment carries no counts record, so it reads with no counts
(:attr:`Record.kinds` is ``None``). Counts are read only from that last line
of a closing comment, never from prose.
:func:`parse_record` reads a record only in that place, under an eligibility
line with the same outcome, so a record line quoted anywhere else (in a step
comment's appended reviewer reply, say) is never a record.

The record covers:

- a single issue, or a fix to an open PR (single or batch): the change from
  the merge base with ``origin/develop`` to ``HEAD``
  (:func:`~vergil_tooling.lib.change_fingerprint.change_fingerprint`);
- one issue of a batch before handoff (it has a batch marker): that issue's
  own commit, wherever it sits in the batch, with its ``fixup!`` commits
  folded in, from that commit's parent. No other issue's commit is part of
  it, and the marker's ``base_sha`` is not used, so a clean rebase onto a
  moved ``origin/develop`` changes no issue's change. With no fixup, the
  fingerprint is the commit's
  :func:`~vergil_tooling.lib.change_fingerprint.commit_fingerprint`.

Every failure raises :class:`RecordError` (or the fingerprint's
:class:`~vergil_tooling.lib.change_fingerprint.FingerprintError`, or the trust
layer's :class:`~vergil_tooling.lib.trust.TrustReadError` on a read); nothing
yields a record, or an empty list of records, by default.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from vergil_tooling.lib import git, machine_record, trust
from vergil_tooling.lib.change_fingerprint import change_fingerprint, commit_fingerprint
from vergil_tooling.lib.merge_review import capture, result, schema, state
from vergil_tooling.lib.pr_workflow import batch_marker
from vergil_tooling.lib.rulings import comments

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from vergil_tooling.lib.rulings.comments import IssueComment
    from vergil_tooling.lib.trusted_authors import TrustedAuthors

RECORD_PREFIX = "Merge review record:"

#: The reasons a ``not-eligible`` outcome may give, fixed by the merge-review
#: skill's Eligibility section: never free text, since report-ready's notes
#: are public.
NOT_ELIGIBLE_REASONS = (
    "human-ruling",
    "too-many-blockers",
    "check-failed",
    "result-malformed",
    "fix-base-rebased",
)

#: The base a single issue, or a fix to an open PR, is reviewed against.
DEFAULT_BASE = "origin/develop"

_OUTCOME = r"eligible|not-eligible \((?:" + "|".join(map(re.escape, NOT_ELIGIBLE_REASONS)) + r")\)"
_OUTCOME_RE = re.compile(_OUTCOME)
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_FINGERPRINT_RE = re.compile(r"[0-9a-f]{64}")
_RECORD_RE = re.compile(
    re.escape(RECORD_PREFIX)
    + r" head=(?P<head>[0-9a-f]{40}) fingerprint=(?P<fingerprint>[0-9a-f]{64})"
    + r" outcome=(?P<outcome>"
    + _OUTCOME
    + r")"
)
#: The closing comment's first line, as the merge-review skill writes it.
_ELIGIBILITY_RE = re.compile(
    r"Merge review: done: (?P<outcome>" + _OUTCOME + r"); accepted-risk (?P<risk>0|[1-9][0-9]*)"
)
_BRANCH_RE = re.compile(r"Branch as reviewed: (?:yes|no)")

#: The merge-review dir's files the ``Branch as reviewed:`` value is computed from.
OPEN_PR_FILE = "open-pr.json"
STOP_REASON_FILE = "stop-reason.txt"
REVIEW_REQUEST_FILE = "request-review.json"
SCREEN_FILE = "screen-review.json"
#: The stop items that are not a Decide stop: a run that raised one is never unchanged.
_NON_DECIDE_STOP_IDS = frozenset({"M1", "D1", "D2", "B1"})

#: A batch commit's trailing issue ref, `` (#N)``.
_SUBJECT_REF_RE = re.compile(r" \(#([1-9][0-9]*)\)$")
FIXUP_PREFIX = "fixup! "

#: The largest comment body GitHub accepts.
MAX_BODY = 65536

#: The kind and version of the counts record the closing comment ends with.
COUNTS_KIND = "merge-review-counts"
COUNTS_VERSION = 1


class RecordError(Exception):
    """A record could not be rendered, a closing comment built, or a change found."""


@dataclass(frozen=True)
class Record:
    """One merge-review record: the head judged, its change fingerprint and the outcome.

    ``comment_id``, ``author`` and ``at`` (the comment's ``createdAt``, ISO 8601)
    are the closing comment's, set by :func:`records`; a record parsed from a
    bare body has ``0``, ``""`` and ``""``. The stored record line holds none of
    them: the time is the comment's, and the gate's chain reads it from there.

    ``kinds`` is the run's findings by kind (every kind of
    :data:`~vergil_tooling.lib.merge_review.schema.KINDS`, security findings
    excluded), read from the closing comment's counts record. ``None`` means
    the comment has no counts record (an older comment); ``{}`` means its
    record says ``"kinds": null``, a run with no review result.
    """

    head: str
    fingerprint: str
    outcome: str
    comment_id: int = 0
    author: str = ""
    at: str = ""
    kinds: dict[str, int] | None = None


def check_outcome(outcome: str) -> str:
    """*outcome* when it is a complete run's: ``eligible`` or ``not-eligible (<reason>)``.

    Stopped, waiting, fatal and error are not outcomes: such a run did not
    complete and has no record.
    """
    if _OUTCOME_RE.fullmatch(outcome) is None:
        reasons = ", ".join(NOT_ELIGIBLE_REASONS)
        msg = (
            f"the outcome must be eligible or not-eligible (<reason>), the reason one of"
            f" {reasons}; got {outcome!r}. A run that stopped, is waiting, or ended fatal"
            " or in error has no record"
        )
        raise RecordError(msg)
    return outcome


def render_record(head: str, fingerprint: str, outcome: str) -> str:
    """The record line for *head*, its change *fingerprint* and the run's *outcome*."""
    if _SHA_RE.fullmatch(head) is None:
        msg = f"the head must be a full 40-character commit SHA, got {head!r}"
        raise RecordError(msg)
    if _FINGERPRINT_RE.fullmatch(fingerprint) is None:
        msg = f"the fingerprint must be 64 lowercase hex characters, got {fingerprint!r}"
        raise RecordError(msg)
    check_outcome(outcome)
    return f"{RECORD_PREFIX} head={head} fingerprint={fingerprint} outcome={outcome}"


def _record_index(lines: list[str]) -> int:
    """Where the record line goes: after the eligibility line and any branch line."""
    return 2 if len(lines) > 1 and _BRANCH_RE.fullmatch(lines[1]) else 1


def parse_record(body: str) -> Record | None:
    """The record a closing comment's *body* carries, or ``None`` when it carries none.

    A record counts only in its place: the body's first line is an
    eligibility line, the record line follows it (or follows the
    ``Branch as reviewed:`` line right below it), its outcome is the
    eligibility line's, and no other line of the body starts with the
    record prefix. Anything else, a malformed record line included, is no
    record.
    """
    lines = body.split("\n")
    eligibility = _ELIGIBILITY_RE.fullmatch(lines[0])
    if eligibility is None:
        return None
    index = _record_index(lines)
    if index >= len(lines):
        return None
    match = _RECORD_RE.fullmatch(lines[index])
    if match is None or match["outcome"] != eligibility["outcome"]:
        return None
    if sum(line.startswith(RECORD_PREFIX) for line in lines) != 1:
        return None
    # The eligibility line already passed, so the body is a carrier; the check is the gate.
    kinds = _counts(body) if machine_record.is_carrier(body, COUNTS_KIND) else None
    return Record(
        head=match["head"], fingerprint=match["fingerprint"], outcome=match["outcome"], kinds=kinds
    )


def _counts(body: str) -> dict[str, int] | None:
    """The counts the closing comment *body*'s counts record gives, or ``None`` when it has none.

    Only the last line can be the record. ``{}`` is the record's ``"kinds":
    null``, a run with no review result. A last line that is a malformed
    record of this kind raises :class:`RecordError`.
    """
    try:
        payload = machine_record.read_record(body, COUNTS_KIND)
    except machine_record.MachineRecordError as exc:
        msg = f"the closing comment's {COUNTS_KIND} record is malformed: {exc}"
        raise RecordError(msg) from exc
    if payload is None:
        return None
    kinds: dict[str, int] | None = payload["kinds"]
    return {} if kinds is None else kinds


def records(issue_ref: str, *, authors: TrustedAuthors) -> list[Record]:
    """Every merge-review record on *issue_ref*, oldest first.

    Read from the trust layer's comment stream with the human and agent
    roles, so the human's ``vrg-scope-change`` comment is read as
    ``vrg-issue-read`` reads it, never reported as not-accepted (#5387). Only
    a comment the agent login posted, with no edit by anyone, can be a record:
    a comment of any other role, the human's included, is read and is never a
    record. A read failure raises
    (:class:`~vergil_tooling.lib.trust.TrustReadError`); it never returns
    ``[]``.
    """
    repo, issue = comments.parse_issue_ref(issue_ref)
    return records_in_stream(comments.read_stream(repo, issue, authors).comments)


def records_in_stream(stream_comments: Sequence[IssueComment]) -> list[Record]:
    """The merge-review records among *stream_comments*, a trusted stream read once, oldest first.

    The same rules as :func:`records`, for a caller that has already read the
    stream and must not read it again.
    """
    found: list[Record] = []
    for comment in stream_comments:
        if comment.role is not trust.Role.AGENTS or comment.edited:
            continue
        record = parse_record(comment.body)
        if record is not None:
            found.append(
                Record(
                    head=record.head,
                    fingerprint=record.fingerprint,
                    outcome=record.outcome,
                    comment_id=comment.id,
                    author=comment.author,
                    at=comment.created_at,
                    kinds=record.kinds,
                )
            )
    return found


def _eligibility(body: str) -> re.Match[str]:
    """The match of *body*'s first line as the eligibility line, or a refusal."""
    eligibility = _ELIGIBILITY_RE.fullmatch(body.split("\n", 1)[0])
    if eligibility is None:
        msg = (
            "the body's first line must be the eligibility line,"
            " 'Merge review: done: <outcome>; accepted-risk <w>'"
        )
        raise RecordError(msg)
    return eligibility


def accepted_risk(body: str) -> int:
    """The ``accepted-risk <w>`` count on the eligibility line of the closing comment *body*."""
    return int(_eligibility(body)["risk"])


def _branch_text(branch: str) -> str:
    return f"Branch as reviewed: {branch}"


def closing_body(
    body: str,
    outcome: str,
    record_line: str,
    branch: str | None,
    *,
    counts_line: str | None = None,
) -> str:
    """The closing comment *body* with *record_line* in its place and its branch line set.

    *body* is the closing comment as the merge-review skill writes it: the
    eligibility line for *outcome* first, then the rest. *branch* is the
    ``Branch as reviewed:`` value :func:`branch_as_reviewed` computed from the
    run's files, ``yes`` or ``no``, or ``None`` when the run is not a fix to an
    open PR and so has no such line. The line is written from *branch*, never
    taken from the body: a body line that says otherwise, or any body line
    where there is none, is refused, and a body with no line gets it inserted.
    The record line goes right below the eligibility line (below the branch
    line, when there is one). Every other line is kept. A body with no such
    eligibility line, an outcome other than *outcome*, or a record line of its
    own is refused too.

    *counts_line*, when given, is the counts record (:func:`counts_line`). It
    becomes the last line, after the trailing blank lines of the body are
    dropped, so it is the last non-empty line. A body line that starts with the
    machine-record prefix is refused, since the counts record is computed.
    """
    check_outcome(outcome)
    lines = body.split("\n")
    eligibility = _eligibility(body)
    if eligibility["outcome"] != outcome:
        msg = (
            f"the body's eligibility line gives the outcome {eligibility['outcome']!r},"
            f" not --outcome {outcome!r}"
        )
        raise RecordError(msg)
    if any(line.startswith(RECORD_PREFIX) for line in lines):
        msg = f"the body already has a line starting {RECORD_PREFIX!r}; the record line is computed"
        raise RecordError(msg)
    rest = lines[1:]
    body_branch = rest[0] if rest and _BRANCH_RE.fullmatch(rest[0]) is not None else None
    if body_branch is not None:
        rest = rest[1:]
        if branch is None:
            msg = (
                "the body has a 'Branch as reviewed:' line, but the run is not a fix to an"
                " open PR, so the closing comment has none: drop the line"
            )
            raise RecordError(msg)
        if body_branch != _branch_text(branch):
            msg = (
                f"the body's {body_branch!r} disagrees with the run's files, which give"
                f" {_branch_text(branch)!r}: the line is computed from the run, so make the"
                " body's line match it or drop it"
            )
            raise RecordError(msg)
    branch_lines = [] if branch is None else [_branch_text(branch)]
    kept = [lines[0], *branch_lines, record_line]
    if counts_line is not None:
        if any(line.startswith(machine_record.RECORD_PREFIX) for line in lines):
            msg = (
                f"the body already has a line starting {machine_record.RECORD_PREFIX!r};"
                " the counts record is computed"
            )
            raise RecordError(msg)
        while rest and not rest[-1].strip():
            rest.pop()
    kept.extend(rest)
    if counts_line is not None:
        kept.append(counts_line)
    text = "\n".join(kept)
    if len(text.encode("utf-8")) > MAX_BODY:
        msg = f"the closing comment is over {MAX_BODY} bytes; nothing was posted"
        raise RecordError(msg)
    return text


@dataclass(frozen=True)
class BranchAsReviewed:
    """The ``Branch as reviewed:`` value a run's files give, and the files that could not be read.

    ``value`` is ``None`` when the run is not a fix to an open PR (no line), and
    ``yes`` or ``no`` otherwise. ``unreadable`` names each file that exists but
    cannot be read: its fact then counts as not met, so the value is ``no``.
    """

    value: str | None
    unreadable: tuple[str, ...] = ()


def _present(path: Path) -> bool:
    """Whether *path* exists, a symlink to nothing included."""
    return path.is_symlink() or path.exists()


def _read_file(path: Path, unreadable: list[str]) -> str | None:
    """The text of *path*, or ``None`` when it is absent or cannot be read (then noted)."""
    if not _present(path):
        return None
    try:
        return path.read_text(encoding="utf-8")
    except OSError, ValueError:  # ValueError: not UTF-8
        unreadable.append(path.name)
        return None


def _read_json(path: Path, unreadable: list[str]) -> object | None:
    """The JSON value of *path*, or ``None`` when it is absent or cannot be read (then noted)."""
    text = _read_file(path, unreadable)
    if text is None:
        return None
    try:
        value: object = json.loads(text)
    except ValueError:  # JSONDecodeError
        unreadable.append(path.name)
        return None
    return value


def _decide_stops_only(items: object) -> bool:
    """Whether a ruling file's *items* are a list that holds no non-Decide stop item."""
    if not isinstance(items, list):
        return False
    return all(
        isinstance(item, dict) and item.get("id") not in _NON_DECIDE_STOP_IDS for item in items
    )


def branch_as_reviewed(
    main_root: Path, issue_number: int, head: str, risk: int
) -> BranchAsReviewed:
    """The ``Branch as reviewed:`` value of a run on task *issue_number* closing at *head*.

    Read from the run's merge-review dir in the main clone, *main_root*. There
    is no line, ``None``, unless the dir holds ``open-pr.json``: the run is a
    fix to an open PR. Then the value is ``yes`` only when every fact the
    files can answer holds, the merge-review skill's "Branch as reviewed"
    rule read mechanically:

    - ``stop-reason.txt`` is ``human-ruling``;
    - no ruling file holds a stop item other than a Decide stop (``M1``,
      ``D1``, ``D2`` or ``B1``), so the run reached no other stop;
    - there is no ``request-check*.json`` (the run ran no fix step) and *head*
      is the ``head_sha`` of ``request-review.json``;
    - ``screen-review.json``'s ``security_ids`` is empty and *risk*, the
      eligibility line's accepted-risk count, is 0.

    A fact whose file cannot be read is not met, so the value is ``no``, and
    the file is named in ``unreadable``. Whether every item was closed by a
    ruling that changes nothing, carried out, is in the run's responses, not
    its files, and is not computed here. A run's state that cannot be checked
    (the private dir fails its level checks) raises :class:`RecordError`.
    """
    try:
        path = state.existing_merge_review_dir(main_root, issue_number)
    except state.StateDirError as exc:
        raise RecordError(str(exc)) from exc
    if path is None or not _present(path / OPEN_PR_FILE):
        return BranchAsReviewed(value=None)
    unreadable: list[str] = []
    stop_reason = _read_file(path / STOP_REASON_FILE, unreadable)
    review = _read_json(path / REVIEW_REQUEST_FILE, unreadable)
    screen = _read_json(path / SCREEN_FILE, unreadable)
    rulings = [_read_json(ruling, unreadable) for ruling in sorted(path.glob("ruling-*.json"))]
    facts = [
        stop_reason is not None and stop_reason.strip() == "human-ruling",
        all(_decide_stops_only(items) for items in rulings),
        not any(path.glob("request-check*.json")),
        isinstance(review, dict) and review.get("head_sha") == head,
        isinstance(screen, dict) and screen.get("security_ids") == [],
        risk == 0,
    ]
    value = "yes" if all(facts) else "no"
    return BranchAsReviewed(value=value, unreadable=tuple(unreadable))


@dataclass(frozen=True)
class Covered:
    """The change a record covers: the head judged and its fingerprint."""

    head: str
    fingerprint: str


def branch_commits(repo: Path, base: str, head: str) -> list[tuple[str, str]]:
    """``(sha, subject)`` of each commit of ``base..head``, oldest first; refuse a merge."""
    try:
        raw = git.read_output(
            "-C",
            str(repo),
            "rev-list",
            "--reverse",
            "--no-commit-header",
            "--format=%H%x1f%P%x1f%s",
            f"{base}..{head}",
            "--",
        )
    except (subprocess.CalledProcessError, OSError) as exc:
        msg = f"cannot read the commits {base[:12]}..{head[:12]}: {exc}"
        raise RecordError(msg) from exc
    found: list[tuple[str, str]] = []
    for line in raw.splitlines():
        fields = line.split("\x1f", 2)
        if len(fields) != 3:  # noqa: PLR2004 - sha, parents, subject
            msg = f"cannot parse the git rev-list line {line!r}"
            raise RecordError(msg)
        sha, parents, subject = fields
        if len(parents.split()) > 1:
            msg = f"commit {sha[:12]} is a merge commit: a batch branch is linear"
            raise RecordError(msg)
        found.append((sha, subject))
    return found


def subject_issue(subject: str) -> int | None:
    """The issue number a commit *subject* ends in (`` (#N)``), or ``None`` when it ends in none."""
    match = _SUBJECT_REF_RE.search(subject)
    return None if match is None else int(match.group(1))


def subject_names(subject: str, number: int) -> bool:
    """Whether a batch commit *subject* ends in the issue ref `` (#<number>)``."""
    return subject_issue(subject) == number


def _parent(repo: Path, sha: str) -> str:
    """The first parent of commit *sha*: the fold base of the issue whose commit it is."""
    try:
        return git.read_output("-C", str(repo), "rev-parse", "--verify", f"{sha}^")
    except (subprocess.CalledProcessError, OSError) as exc:
        msg = f"cannot read the parent of commit {sha[:12]}: {exc}"
        raise RecordError(msg) from exc


@dataclass(frozen=True)
class BatchSpan:
    """A batch member's own change, as commits: the fold base and the commits it spans.

    ``parent`` is the first parent of the member's own commit, the fold
    base; ``own`` is that commit and ``last`` the last commit of its run of
    ``fixup!`` commits, equal to ``own`` when there is none. The change is
    ``parent..last``.
    """

    parent: str
    own: str
    last: str


def batch_member_span(repo: Path, marker: batch_marker.Marker, issue: str, head: str) -> BatchSpan:
    """The span of batch issue *issue* (``#N``) at *head*: its own commit and its fixups.

    The own commit is the one non-fixup commit of ``origin/develop..head``
    whose subject ends in `` (#N)``; its ``fixup!`` commits are the run
    immediately after it. Its parent is the fold base, so the span holds no
    other issue's commit, whichever side of it that issue sits on, and the
    marker's ``base_sha`` is not used. Commits after the run that are not its
    fixups are excluded. A fixup of the commit that comes after another
    commit is refused, since it must be folded first.
    """
    if issue not in marker.issues:
        msg = f"{issue} is not in the batch {', '.join(marker.issues)}"
        raise RecordError(msg)
    number = int(issue.removeprefix("#"))
    commits = branch_commits(repo, DEFAULT_BASE, head)
    owners = [
        index
        for index, (_sha, subject) in enumerate(commits)
        if subject_names(subject, number) and not subject.startswith(FIXUP_PREFIX)
    ]
    if len(owners) != 1:
        msg = (
            f"the batch branch since {DEFAULT_BASE} must hold exactly one commit for {issue}"
            f" (subject ending ' ({issue})'); it holds {len(owners)}"
        )
        raise RecordError(msg)
    index = owners[0]
    own, subject = commits[index]
    fixup = f"{FIXUP_PREFIX}{subject}"
    end = index + 1
    while end < len(commits) and commits[end][1] == fixup:
        end += 1
    for sha, later in commits[end:]:
        if later == fixup:
            msg = (
                f"commit {sha[:12]} ({later}) is a fixup of {issue}'s commit {own[:12]},"
                " but another commit comes between them; fold it into its commit first"
            )
            raise RecordError(msg)
    return BatchSpan(parent=_parent(repo, own), own=own, last=commits[end - 1][0])


def batch_member_change(repo: Path, marker: batch_marker.Marker, issue: str, head: str) -> Covered:
    """What a record covers for batch issue *issue* (``#N``) at *head*, before handoff.

    The change is the member's :func:`batch_member_span`: its own commit
    with its fixups folded in, from its parent. With no fixup the
    fingerprint is the commit's ``commit_fingerprint``; otherwise it is the
    change from the parent to the run's last commit.
    """
    span = batch_member_span(repo, marker, issue, head)
    if span.last == span.own:
        return Covered(head=span.own, fingerprint=commit_fingerprint(repo, span.own))
    return Covered(head=span.last, fingerprint=change_fingerprint(repo, span.parent, span.last))


def covered_change(repo: Path, issue_number: int, *, main_root: Path) -> Covered:
    """What a record posted now from the worktree *repo* covers, for task *issue_number*.

    A batch member (its batch marker, under *main_root*, exists) gets
    :func:`batch_member_change`: its own commit, wherever it sits in the
    batch. Any other task, or a fix to an open PR (report-ready has removed
    the markers), gets the change from the merge base with ``origin/develop``
    to ``HEAD``.
    """
    try:
        head = git.read_output("-C", str(repo), "rev-parse", "--verify", "HEAD^{commit}")
    except subprocess.CalledProcessError as exc:
        msg = f"cannot read HEAD in {repo}"
        raise RecordError(msg) from exc
    issue = f"#{issue_number}"
    try:
        marker = batch_marker.read_marker(main_root, issue)
    except batch_marker.BatchMarkerError as exc:
        raise RecordError(str(exc)) from exc
    if marker is not None:
        return batch_member_change(repo, marker, issue, head)
    return Covered(head=head, fingerprint=change_fingerprint(repo, DEFAULT_BASE, head))


# --- the counts record ---------------------------------------------------------


def _validate_counts(payload: dict[str, Any]) -> None:
    """The ``merge-review-counts`` v1 schema: ``kinds`` is ``null``, or one count per kind."""
    machine_record.check_keys(payload, required=("kinds",))
    kinds = payload["kinds"]
    if kinds is None:
        return
    if not isinstance(kinds, dict):
        msg = "kinds must be null or an object of counts"
        raise machine_record.MachineRecordError(msg)
    if set(kinds) != set(schema.KINDS):
        msg = f"kinds must hold exactly {', '.join(schema.KINDS)}; got {sorted(kinds)}"
        raise machine_record.MachineRecordError(msg)
    for kind, count in kinds.items():
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            msg = f"the count of {kind!r} must be a non-negative integer, got {count!r}"
            raise machine_record.MachineRecordError(msg)


def _is_carrier(body: str) -> bool:
    """Whether the body's first line is the eligibility line, as a closing comment's is."""
    return _ELIGIBILITY_RE.fullmatch(body.split("\n", 1)[0]) is not None


machine_record.register(COUNTS_KIND, COUNTS_VERSION, _validate_counts, _is_carrier)


def counts_line(kinds: dict[str, int] | None) -> str:
    """The counts record line for *kinds*, one count per kind; ``None`` is no review result."""
    try:
        return machine_record.render_record(COUNTS_KIND, {"kinds": kinds})
    except machine_record.MachineRecordError as exc:
        raise RecordError(str(exc)) from exc


def _read_run_bytes(path: Path) -> bytes:
    """The bytes of a run file *path*; an unreadable file is refused by name."""
    try:
        return path.read_bytes()
    except OSError as exc:
        msg = f"cannot read {path.name}: {exc.strerror}"
        raise RecordError(msg) from exc


def _decode_run(raw: bytes, path: Path) -> str:
    """The UTF-8 text of a run file *path*'s bytes; a non-UTF-8 file is refused by name."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        # The offending bytes are not shown: they could carry a detail.
        msg = f"{path.name} is not UTF-8 at byte offset {exc.start}"
        raise RecordError(msg) from exc


def _read_run_text(path: Path) -> str:
    """The UTF-8 text of a run file *path*; an unreadable or non-UTF-8 file is refused by name."""
    return _decode_run(_read_run_bytes(path), path)


def _read_run_request(path: Path) -> dict[str, object]:
    """The JSON object of a run's request file *path*; anything else is refused by name."""
    try:
        data = json.loads(_read_run_text(path))
    except ValueError as exc:  # JSONDecodeError
        msg = f"{path.name} is not valid JSON: {exc}"
        raise RecordError(msg) from exc
    if not isinstance(data, dict):
        msg = f"{path.name} must hold a JSON object"
        raise RecordError(msg)
    checked: dict[str, object] = data
    return checked


def _step_findings(path: Path, step: str) -> tuple[result.Finding, ...]:
    """The checked findings of *step*'s result in the run dir *path*, against its request.

    The result is checked as ``vrg-merge-review-check`` checks it: its request
    first, then its capture record (rule 10, :func:`capture.check_capture`),
    which holds the SHA-256 of the result's bytes as captured, then the result
    itself (:func:`result.parse_result`). A result edited after its capture, or
    with no capture record, is refused by name.
    """
    result_path = path / f"result-{step}.md"
    request_path = path / f"request-{step}.json"
    request = _read_run_request(request_path)
    try:
        checked_request = result.check_request(request)
        result_bytes = _read_run_bytes(result_path)
        capture.check_capture(
            capture.capture_path(result_path, checked_request.step),
            result_bytes,
            step=checked_request.step,
            request_id=checked_request.request_id,
        )
        checked = result.parse_result(
            _decode_run(result_bytes, result_path),
            request,
            patch_ends_with_newline=schema.patch_checker(path, step, result.ResultError),
        )
    except result.ResultError as exc:
        msg = f"cannot count {result_path.name} against {request_path.name}: {exc}"
        raise RecordError(msg) from exc
    return checked.findings


def run_counts(main_root: Path, issue_number: int) -> dict[str, int] | None:
    """The run's findings by kind on task *issue_number*, security findings excluded.

    Read from the run's merge-review dir in the main clone, *main_root*: each
    ``result-<step>.md`` there is checked against its ``request-<step>.json``
    and passes its capture check (``capture-<step>.json``, rule 10) before its
    findings are read, as ``vrg-merge-review-check`` checks it. The findings
    are summed over every step. Every kind of
    :data:`~vergil_tooling.lib.merge_review.schema.KINDS` is in the result,
    zeros included. ``None`` is a run with no review result: the dir is absent
    or holds no result file. A file that cannot be read or checked, or a
    result with no capture record or one that fails its capture check, raises
    :class:`RecordError` naming it.
    """
    try:
        path = state.existing_merge_review_dir(main_root, issue_number)
    except state.StateDirError as exc:
        raise RecordError(str(exc)) from exc
    if path is None:
        return None
    steps = sorted(
        step
        for step in (
            name.removeprefix("result-").removesuffix(".md")
            for name in (p.name for p in path.glob("result-*.md"))
        )
        if schema.STEP_RE.fullmatch(step)
    )
    if not steps:
        return None
    counts = dict.fromkeys(schema.KINDS, 0)
    for step in steps:
        for finding in _step_findings(path, step):
            if not finding.security:
                counts[finding.kind] += 1
    return counts
