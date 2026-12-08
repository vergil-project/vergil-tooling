"""The triage tally of a task issue: settled non-review items and the tally line (spec 5.3, 5.7).

Everything is read from the task issue's trusted comments, through the trust
layer's stream (:func:`~vergil_tooling.lib.rulings.comments.read_stream`): only
a comment the agent posted, with no edit by anyone, counts. The human's and
outsiders' comments are never read here.

From those comments:

- the ``non-review-items`` records (:func:`~vergil_tooling.lib.non_review_items.posted_items`)
  give the items, each with its tier and recommendation;
- the ``Human ruling:`` and ``Recorded:`` lines settle an item, read line by
  line with anchored patterns, one per form doctrine section 1.7 defines. Only the five
  item words on an ``N0.<i>`` ID settle an item or count in the tally; the batch
  stop words, the security rulings and the security counts line are recognised
  and counted nowhere. A line that starts with ``Human ruling:`` or ``Recorded:``
  and matches no form is malformed: it is reported, counted nowhere, and fails
  the command. A corrected item-word ruling is a line of the form
  ``Human ruling: <ID> <word>: <direction>. Supersedes: <comment-id>. <time>``
  that names an earlier item-word ruling on the same ID; the newest ruling in
  such a chain counts. Two item-word rulings on an ID with no supersedes link
  between them (or two in one comment, or two superseding the same ruling) are
  refused, naming the ID, and no ruling on it is kept. A supersedes that names a
  comment which holds no earlier item-word ruling on that ID is refused too;
- the merge review's records (:func:`~vergil_tooling.lib.merge_review.record.records_in_stream`)
  give the review's ``out-of-scope`` and ``defect`` findings.

The non-review item ID in more than one record is refused, naming the ID; it is
never counted twice. A refusal is raised by both :func:`status` and :func:`tally`,
and nothing is counted or posted.

The trusted comments are read once per call: :func:`tally_report` reads the stream
once, takes the review records from that read, and hands its comment IDs on, so a
post made with :func:`post_tally` reads nothing again.

A comment whose first line is the ``Awaiting a ruling`` heading, with or without a
leading markdown heading marker (``## Awaiting a ruling``), and which carries no
``non-review-items`` record was posted before the record existed: a **legacy**
comment. Its prose is never read. :func:`status` refuses it; :func:`tally` counts
it as legacy and goes on. Nothing in prose settles anything.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from vergil_tooling.lib import trust
from vergil_tooling.lib.merge_review.record import records_in_stream
from vergil_tooling.lib.non_review_items import HEADING, SETTLED_HEADING, heading_of, posted_items
from vergil_tooling.lib.rulings import RulingError, comments
from vergil_tooling.lib.rulings.post import PostNotLanded, PostOutcomeUnknown, post_comment_after

if TYPE_CHECKING:
    from collections.abc import Sequence

    from vergil_tooling.lib.merge_review.record import Record
    from vergil_tooling.lib.non_review_items import PostedItem, Tier
    from vergil_tooling.lib.trusted_authors import TrustedAuthors

By = Literal["tier-a", "driver", "human", "recorded"]

#: The five item words: the only ruling words that settle an item or count in the tally.
ITEM_WORDS = ("fix", "accept", "decline", "dismiss", "file")

#: The order the tally line lists the human rulings in.
_HUMAN_ORDER = ("accept", "fix", "decline", "dismiss", "file")

# The doctrine's ruling forms (section 1.7), each anchored to a whole line. A form's tail
# is ``: <direction>. <time>``.
_ITEM_FORM = re.compile(
    r"Human ruling: (?P<id>N0\.[1-9][0-9]*)"
    r" (?P<word>fix|accept|decline|dismiss|file|extract|continue|handoff|unbatch)"
    r": (?P<direction>.+?)(?:\. Supersedes: (?P<supersedes>[1-9][0-9]*))?\. \S.*"
)
#: The text that marks a supersedes link; a line that has it but no valid link is malformed.
_SUPERSEDES_MARK = ". Supersedes:"
_SECURITY_FORM = re.compile(r"Human ruling: N0\.S[1-9][0-9]* (record|reject): .+\. \S.*")
_COUNTS_FORM = re.compile(
    r"Human ruling: security: [0-9]+ findings: [0-9]+ fix, [0-9]+ record, [0-9]+ reject\. \S.*"
)
_RECORDED = re.compile(r"Recorded: (?P<id>N0\.[1-9][0-9]*)")

_RULING_PREFIX = "Human ruling:"
_RECORDED_PREFIX = "Recorded:"


class TriageError(Exception):
    """The task's triage cannot be read: a legacy comment, a malformed ruling line, or a refusal.

    ``problems`` holds one line per problem, each naming its comment's ID.
    """

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = tuple(problems)
        super().__init__("\n".join(self.problems))


@dataclass(frozen=True)
class ItemState:
    """One non-review item's settled state: the tier, whether it is settled, and by what."""

    id: str
    tier: Tier | None
    settled: bool
    by: By | None


@dataclass(frozen=True)
class Tally:
    """The counts the tally line gives: items by tier, review findings, human rulings, matches."""

    a: int
    b: int
    c: int
    untiered: int
    legacy: int
    out_of_scope: int
    defect: int
    records: int
    records_without_counts: int
    human: dict[str, int]
    matched: int
    matched_of: int


@dataclass(frozen=True)
class TallyReport:
    """A :class:`Tally` with what the command reports beside it.

    ``legacy`` holds the ID of each legacy comment counted; ``malformed`` holds
    the comment ID and the line of each malformed ``Human ruling:`` or ``Recorded:``
    line, counted nowhere. ``before`` holds every comment ID on the issue as the
    one trusted read saw it, for :func:`post_tally` to tell a landed post by.
    """

    tally: Tally
    legacy: tuple[int, ...]
    malformed: tuple[tuple[int, str], ...]
    before: frozenset[int]


@dataclass(frozen=True)
class _Ruling:
    """A recognised ruling line; ``id``, ``word`` and ``supersedes`` are set only for an item word.

    ``supersedes`` is the comment ID the line replaces, or None when it names none.
    """

    id: str | None
    word: str | None
    supersedes: int | None = None


@dataclass(frozen=True)
class _Placed:
    """An item-word ruling line as read, in comment order, before the chains are resolved."""

    id: str
    word: str
    comment: int
    supersedes: int | None


@dataclass
class _Scan:
    """What one read of the trusted comments holds, before any counting.

    ``placed`` holds every item-word ruling line in read order. :func:`_resolve` turns
    it into ``human``, the settled word of each ID (the newest ruling in its supersedes
    chain), and ``human_at``, the comment that ruling came from, so a refusal can name
    comments; ``recorded`` holds the IDs with a ``Recorded:`` line, and ``item_at`` the
    comment each item came from. ``refused`` holds the problems that refuse the command
    outright.
    """

    items: list[PostedItem]
    item_at: dict[str, int]
    placed: list[_Placed]
    human: dict[str, str]
    human_at: dict[str, int]
    recorded: set[str]
    legacy: list[int]
    malformed: list[tuple[int, str]]
    refused: list[str]
    before: frozenset[int]


def _classify(line: str) -> _Ruling | None:
    """The ruling a ``Human ruling:`` *line* is, or None when it matches no form."""
    match = _ITEM_FORM.fullmatch(line)
    if match is not None:
        if _SUPERSEDES_MARK in line and match["supersedes"] is None:
            return None
        word = match["word"]
        if word in ITEM_WORDS:
            supersedes = match["supersedes"]
            return _Ruling(
                id=match["id"],
                word=word,
                supersedes=None if supersedes is None else int(supersedes),
            )
        return _Ruling(id=None, word=None)
    if _SECURITY_FORM.fullmatch(line) is not None or _COUNTS_FORM.fullmatch(line) is not None:
        return _Ruling(id=None, word=None)
    return None


def _read_lines(comment: comments.IssueComment, scan: _Scan) -> None:
    """Read the ``Recorded:`` and ``Human ruling:`` lines at column 0 of one trusted comment."""
    for raw in comment.body.split("\n"):
        line = raw.rstrip()
        if line.startswith(_RECORDED_PREFIX):
            recorded = _RECORDED.fullmatch(line)
            if recorded is None:
                scan.malformed.append((comment.id, line))
            else:
                scan.recorded.add(recorded["id"])
        elif line.startswith(_RULING_PREFIX):
            ruling = _classify(line)
            if ruling is None:
                scan.malformed.append((comment.id, line))
            elif ruling.id is not None and ruling.word is not None:
                scan.placed.append(
                    _Placed(
                        id=ruling.id,
                        word=ruling.word,
                        comment=comment.id,
                        supersedes=ruling.supersedes,
                    )
                )


def _repeated(item_id: str, first: int, second: int) -> str:
    """The refusal for two item-word rulings on one ID that do not form a supersedes chain."""
    return (
        f"non-review item {item_id} has more than one item-word ruling:"
        f" comment {first} and comment {second}; the ID is refused, and no ruling on it is kept"
    )


def _resolve(scan: _Scan) -> None:
    """Settle each ID's ruling from its placed lines, refusing what does not chain.

    Walking an ID's lines in order: a second line in the same comment is refused; a
    line that supersedes a comment with no earlier ruling on that ID is refused; a
    superseded comment is recorded as replaced. Once the walk is done, the rulings no
    later one replaces are the heads of the chains: more than one head is refused, and a
    single head settles the ID.
    """
    seen: dict[str, list[_Placed]] = {}
    replaced: dict[str, set[int]] = {}
    refused_ids: set[str] = set()
    for placed in scan.placed:
        earlier = seen.setdefault(placed.id, [])
        if any(entry.comment == placed.comment for entry in earlier):
            scan.refused.append(_repeated(placed.id, placed.comment, placed.comment))
            refused_ids.add(placed.id)
        elif placed.supersedes is not None:
            if any(entry.comment == placed.supersedes for entry in earlier):
                replaced.setdefault(placed.id, set()).add(placed.supersedes)
            else:
                scan.refused.append(
                    f"non-review item {placed.id}: the ruling in comment {placed.comment}"
                    f" supersedes comment {placed.supersedes}, which is not an earlier"
                    f" item-word ruling on {placed.id}; the ID is refused, and no ruling on it"
                    " is kept"
                )
                refused_ids.add(placed.id)
        earlier.append(placed)
    for item_id, entries in seen.items():
        if item_id in refused_ids:
            continue
        superseded = replaced.get(item_id, set())
        heads = [entry for entry in entries if entry.comment not in superseded]
        for other in heads[1:]:
            scan.refused.append(_repeated(item_id, heads[0].comment, other.comment))
            refused_ids.add(item_id)
        if item_id not in refused_ids:
            scan.human[item_id] = heads[0].word
            scan.human_at[item_id] = heads[0].comment


def _scan(stream: comments.Stream) -> _Scan:
    """Read the trusted comments of one stream: the items, the rulings and the legacy comments."""
    scan = _Scan(
        items=[],
        item_at={},
        placed=[],
        human={},
        human_at={},
        recorded=set(),
        legacy=[],
        malformed=[],
        refused=[],
        before=stream.all_ids,
    )
    for comment in stream.comments:
        if comment.role is not trust.Role.AGENTS or comment.edited:
            continue
        posted = posted_items(comment.body)
        if posted is None:
            heading = heading_of(comment.body)
            if heading == HEADING:
                scan.legacy.append(comment.id)
                continue
            if heading == SETTLED_HEADING:
                msg = (
                    f"comment {comment.id} has the '{SETTLED_HEADING}' heading but no"
                    " non-review-items record; it is refused"
                )
                raise TriageError([msg])
        else:
            for item in posted:
                if item.id in scan.item_at:
                    scan.refused.append(
                        f"non-review item {item.id} is in more than one non-review-items record:"
                        f" comment {scan.item_at[item.id]} and comment {comment.id}; the ID is"
                        " refused, and it is counted nowhere"
                    )
                else:
                    scan.item_at[item.id] = comment.id
                    scan.items.append(item)
        _read_lines(comment, scan)
    _resolve(scan)
    return scan


def _legacy_problem(comment_id: int) -> str:
    return (
        f"comment {comment_id} is a legacy-format comment: an '{HEADING}' comment with no"
        " non-review-items record, posted before this release; its prose is never read."
        " Remedy: delete the legacy comment and run the task again, which posts any open"
        " item again in the new format"
    )


def malformed_problem(comment_id: int, line: str) -> str:
    """The problem a malformed ``Human ruling:`` or ``Recorded:`` line is reported as."""
    kind = "Recorded line" if line.startswith(_RECORDED_PREFIX) else "ruling line"
    return f"comment {comment_id}: malformed {kind}, counted nowhere: {line}"


def _states(scan: _Scan) -> list[ItemState]:
    """Each item's state: a tier A or B entry settles it, else a human ruling, else Recorded."""
    states: list[ItemState] = []
    for item in scan.items:
        by: By | None
        if item.tier == "A":
            by = "tier-a"
        elif item.tier == "B":
            by = "driver"
        elif item.id in scan.human:
            by = "human"
        elif item.id in scan.recorded:
            by = "recorded"
        else:
            by = None
        states.append(ItemState(id=item.id, tier=item.tier, settled=by is not None, by=by))
    return states


def status(repo: str, issue: int, *, authors: TrustedAuthors) -> list[ItemState]:
    """Each non-review item of *repo*#*issue*, settled or not, in record order.

    Raises :class:`TriageError` when the issue holds a legacy comment, a
    malformed ruling or ``Recorded:`` line, or a refusal (an item ID in more than
    one record, more than one item-word ruling on an ID with no supersedes link
    between them, or a supersedes that names no earlier ruling on its ID), naming
    each. A
    malformed record raises :class:`~vergil_tooling.lib.machine_record.MachineRecordError`;
    a failed read raises :class:`~vergil_tooling.lib.trust.TrustReadError`.
    """
    scan = _scan(comments.read_stream(repo, issue, authors))
    problems = [_legacy_problem(comment_id) for comment_id in scan.legacy]
    problems += [malformed_problem(comment_id, line) for comment_id, line in scan.malformed]
    problems += scan.refused
    if problems:
        raise TriageError(problems)
    return _states(scan)


def _tally(scan: _Scan, reviews: Sequence[Record]) -> Tally:
    tiers = Counter(item.tier for item in scan.items)
    recommend = {item.id: item.recommend.word for item in scan.items if item.recommend is not None}
    human = dict.fromkeys(_HUMAN_ORDER, 0)
    matched = matched_of = 0
    for item_id, word in scan.human.items():
        human[word] += 1
        if item_id in recommend:
            matched_of += 1
            matched += recommend[item_id] == word
    out_of_scope = defect = without_counts = 0
    for review in reviews:
        if review.kinds is None:
            without_counts += 1
        else:
            out_of_scope += review.kinds.get("out-of-scope", 0)
            defect += review.kinds.get("defect", 0)
    return Tally(
        a=tiers["A"],
        b=tiers["B"],
        c=tiers["C"],
        untiered=tiers[None],
        legacy=len(scan.legacy),
        out_of_scope=out_of_scope,
        defect=defect,
        records=len(reviews),
        records_without_counts=without_counts,
        human=human,
        matched=matched,
        matched_of=matched_of,
    )


def tally_report(repo: str, issue: int, *, authors: TrustedAuthors) -> TallyReport:
    """The tally of *repo*#*issue*, with its legacy comments and malformed lines.

    Unlike :func:`status`, a legacy comment or a malformed ruling or ``Recorded:``
    line does not raise: each is reported in the result and the count goes on. A
    refusal (an item ID in more than one record, an unlinked duplicate item-word
    ruling on an ID, or a supersedes that names no earlier ruling on its ID), a
    malformed record or a failed read still raises. The trusted
    comments are read once, here, and the review records come from that read.
    """
    stream = comments.read_stream(repo, issue, authors)
    scan = _scan(stream)
    if scan.refused:
        raise TriageError(scan.refused)
    reviews = records_in_stream(stream.comments)
    return TallyReport(
        tally=_tally(scan, reviews),
        legacy=tuple(scan.legacy),
        malformed=tuple(scan.malformed),
        before=scan.before,
    )


def tally(repo: str, issue: int, *, authors: TrustedAuthors) -> Tally:
    """The tally of *repo*#*issue*; see :func:`tally_report` for what it reports beside it."""
    return tally_report(repo, issue, authors=authors).tally


def render_line(t: Tally) -> str:
    """The tally line, byte for byte, from *t*.

    The bracketed parts (untiered, legacy, without counts) appear only when non-zero.
    """
    tiers = f"A {t.a}, B {t.b}, C {t.c}"
    if t.untiered:
        tiers += f", untiered {t.untiered}"
    if t.legacy:
        tiers += f", {t.legacy} legacy comments"
    review = f"{t.out_of_scope} out-of-scope, {t.defect} defect ({t.records} records"
    if t.records_without_counts:
        review += f", {t.records_without_counts} without counts"
    review += ")"
    human = ", ".join(f"{t.human[word]} {word}" for word in _HUMAN_ORDER)
    return (
        f"Triage: {tiers}; review: {review}; human: {human};"
        f" matched recommendation {t.matched}/{t.matched_of}"
    )


def post_tally(
    repo: str,
    issue: int,
    line: str,
    *,
    author: str,
    before: frozenset[int],
    authors: TrustedAuthors,
) -> int:
    """Post the tally *line* on *repo*#*issue* exactly once; return the new comment's ID.

    *before* is :attr:`TallyReport.before`, the comment IDs the tally's own read
    saw, so the post reads the stream no more than the tally did.

    A failed post is refused as :func:`~vergil_tooling.lib.non_review_items.post_items`
    refuses one: a post that did not land can be re-run, and one whose outcome is
    unknown must not be re-run until the issue is checked.
    """
    try:
        return post_comment_after(repo, issue, line, author=author, before=before, authors=authors)
    except PostNotLanded as exc:
        msg = f"{exc}. Re-running the post is safe"
        raise RulingError(msg) from exc
    except PostOutcomeUnknown as exc:
        msg = (
            f"{exc}. Do not re-run the post to settle it: a re-run posts the tally again;"
            f" check {repo}#{issue} for a 'Triage:' comment first"
        )
        raise RulingError(msg) from exc
