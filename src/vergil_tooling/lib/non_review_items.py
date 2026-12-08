"""Non-review items on a task issue: their ``N0.<i>`` IDs (doctrine §1.7) and their tiers.

A non-review item is a finding the run leaves for the human on the task issue
without a merge review ruling it. Each gets an ID ``N0.<i>``, numbered from the
highest ID already in the bodies of the issue's **trusted** comments, plus one
(``N0.1`` when there is none). The issue body is not counted, and neither is
an untrusted comment. A token counts only as a whole token: ``N0.S<i>``
(security) tokens never match and never count.

An item is a tiered finding (Tier A or B, settled in the run, or Tier C, awaiting
a ruling with a recommendation) or a **legacy** item (plain text, untiered,
awaiting a ruling). A comment holds either settled items or awaiting items, never
both. Each posted comment carries one ``non-review-items`` machine record on its
last line, the record :func:`posted_items` reads back; the prose above it is for
people and is never parsed.

:func:`post_items` assigns the IDs itself, from the trusted stream it reads, so
the caller never supplies one. It posts a single comment that holds every item,
and refuses while a ruling exchange is open, as doctrine §1.7 requires. A
security item is never posted here: a text with an ``N0.S<i>`` token is refused.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Literal

from vergil_tooling.lib import machine_record, repo_config
from vergil_tooling.lib.machine_record import MachineRecordError
from vergil_tooling.lib.rulings import RulingError
from vergil_tooling.lib.rulings.comments import read_stream
from vergil_tooling.lib.rulings.exchange import open_request
from vergil_tooling.lib.rulings.plain_text import check_plain_text
from vergil_tooling.lib.rulings.post import PostNotLanded, PostOutcomeUnknown, post_comment_once

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path

    from vergil_tooling.lib.rulings.comments import IssueComment
    from vergil_tooling.lib.trusted_authors import TrustedAuthors

Tier = Literal["A", "B", "C"]

#: The heading of the one comment that holds a run's awaiting items (Tier C and legacy).
HEADING = "Awaiting a ruling"

#: The heading of the one comment that holds a run's settled items (Tier A and B).
SETTLED_HEADING = "Settled in the run"

#: The closed set of ruling words a Tier C recommendation may use (doctrine §1.7).
RULING_WORDS = ("fix", "accept", "decline", "dismiss", "file")

#: The kind of the machine record a non-review comment carries.
KIND = "non-review-items"

#: The version of the ``non-review-items`` schema this module writes and reads.
_VERSION = 1

_TIERS = ("A", "B", "C")
_SOURCES = ("spec", "plan", "principle")
_SETTLED_TIERS = ("A", "B")
_AWAITING_TIERS = ("C", None)
_HEADINGS = ("settled", "awaiting")

#: A non-review ID as the count reads it: whole token only, ``N0.`` then digits, no leading zero.
ID_TOKEN = re.compile(r"(?<![A-Za-z0-9.])N0\.([1-9][0-9]*)(?![0-9A-Za-z])")

#: A security ID, ``N0.S`` then digits, anywhere in a text: never posted here.
SECURITY_TOKEN = re.compile(r"N0\.S[0-9]+")

#: The ID an item in a record carries: ``N0.`` then a positive integer with no leading zero.
_RECORD_ID = re.compile(r"N0\.[1-9][0-9]*")

#: The ID prefix an item may not start with: the tool assigns the ID.
_ID_PREFIX = "N0."

#: Line prefixes, once indentation is stripped, that item text may not carry.
_IMITATED_LINE_PREFIXES = ("Human ruling:", "Driver ruling:", "Recorded:", "- N0.")

_MIXED = "cannot post settled and awaiting items in one comment"


@dataclass(frozen=True)
class Cite:
    """What a Tier B item rests on: a ``spec`` or ``plan`` section, or a ``principle``."""

    source: str
    ref: str


@dataclass(frozen=True)
class Recommend:
    """A Tier C item's recommended ruling word and its direction."""

    word: str
    direction: str


@dataclass(frozen=True)
class Item:
    """One non-review item: its tier (None for legacy), text, citation and recommendation."""

    tier: Tier | None
    text: str
    cites: Cite | None
    recommend: Recommend | None


@dataclass(frozen=True)
class PostedItem:
    """One item as the ``non-review-items`` record of a posted comment holds it."""

    id: str
    tier: Tier | None
    cites: Cite | None
    recommend: Recommend | None


def highest_id(bodies: Iterable[str]) -> int:
    """The highest non-review ID (``N0.<i>``) in any of *bodies*, or 0 when there is none."""
    highest = 0
    for body in bodies:
        for match in ID_TOKEN.finditer(body):
            highest = max(highest, int(match.group(1)))
    return highest


def next_id(comments: Sequence[IssueComment]) -> int:
    """The next non-review item's number: the highest ID on the trusted *comments*, plus one."""
    return highest_id(comment.body for comment in comments) + 1


# --- the non-review-items schema and its carrier ------------------------------------


def _fields(
    obj: dict[str, Any], what: str, *, required: tuple[str, ...], optional: tuple[str, ...] = ()
) -> None:
    """Refuse *obj* when a key is missing or unknown; ``kind`` and ``v`` belong to payloads only."""
    machine_record.check_keys(obj, required=required, optional=optional)
    stray = sorted({"kind", "v"} & obj.keys())
    if stray:
        raise MachineRecordError(f"{what} has keys {stray} that only a payload holds")


def _text_value(value: object, what: str) -> str:
    """*value* as a non-empty, one-line string."""
    if not isinstance(value, str) or not value.strip() or "\n" in value:
        raise MachineRecordError(f"{what} must be a non-empty one-line string")
    return value


def _cites(obj: object) -> Cite | None:
    """The citation of an item, or None when *obj* is None."""
    if obj is None:
        return None
    if not isinstance(obj, dict):
        raise MachineRecordError("cites must be an object")
    _fields(obj, "cites", required=("source", "ref"))
    source = obj["source"]
    if source not in _SOURCES:
        raise MachineRecordError(
            f"cites.source must be one of {', '.join(_SOURCES)}, not {source!r}"
        )
    return Cite(source=source, ref=_text_value(obj["ref"], "cites.ref"))


def _recommend(obj: object) -> Recommend | None:
    """The recommendation of an item, or None when *obj* is None."""
    if obj is None:
        return None
    if not isinstance(obj, dict):
        raise MachineRecordError("recommend must be an object")
    _fields(obj, "recommend", required=("word", "direction"))
    word = obj["word"]
    if word not in RULING_WORDS:
        raise MachineRecordError(
            f"recommend.word must be one of {', '.join(RULING_WORDS)}, not {word!r}"
        )
    return Recommend(word=word, direction=_text_value(obj["direction"], "recommend.direction"))


def _check_tier_fields(tier: object, cites: Cite | None, recommend: Recommend | None) -> None:
    """A Tier B item cites and a Tier C item recommends; no other item does."""
    if tier == "B" and cites is None:
        raise MachineRecordError("a Tier B item needs cites")
    if tier == "C" and recommend is None:
        raise MachineRecordError("a Tier C item needs recommend")
    if cites is not None and tier != "B":
        raise MachineRecordError("cites are for Tier B only")
    if recommend is not None and tier != "C":
        raise MachineRecordError("recommend is for Tier C only")


def _check_record_item(item: object, *, settled: bool) -> None:
    """Refuse one item of a record: its keys, its ID, its tier against the heading, its fields."""
    if not isinstance(item, dict):
        raise MachineRecordError("each item must be an object")
    _fields(item, "an item", required=("id", "tier", "cites", "recommend"))
    item_id = item["id"]
    if not isinstance(item_id, str) or _RECORD_ID.fullmatch(item_id) is None:
        raise MachineRecordError(f"item id must be N0.<i> with a positive i, not {item_id!r}")
    tier = item["tier"]
    if tier not in (*_TIERS, None):
        raise MachineRecordError(f'tier must be "A", "B", "C" or null, not {tier!r}')
    _check_tier_fields(tier, _cites(item["cites"]), _recommend(item["recommend"]))
    if settled and tier not in _SETTLED_TIERS:
        raise MachineRecordError("a settled list holds Tier A or B items only")
    if not settled and tier not in _AWAITING_TIERS:
        raise MachineRecordError("an awaiting list holds Tier C or legacy items only")


def _validate_record(payload: dict[str, Any]) -> None:
    """The ``non-review-items`` v1 schema: a heading and a non-empty list of items."""
    machine_record.check_keys(payload, required=("heading", "items"))
    heading = payload["heading"]
    if heading not in _HEADINGS:
        raise MachineRecordError(f"heading must be 'settled' or 'awaiting', not {heading!r}")
    items = payload["items"]
    if not isinstance(items, list) or not items:
        raise MachineRecordError("items must be a non-empty list")
    for item in items:
        _check_record_item(item, settled=heading == "settled")


def heading_of(body: str) -> str:
    """The first line of *body* as heading text, without leading ``#`` markers or spaces."""
    return body.split("\n", 1)[0].lstrip("#").strip()


def _is_carrier(body: str) -> bool:
    """Whether a comment's first line is one of the two headings that carry non-review items."""
    return body.split("\n", 1)[0] in (SETTLED_HEADING, HEADING)


machine_record.register(KIND, _VERSION, _validate_record, _is_carrier)


def posted_items(body: str) -> list[PostedItem] | None:
    """The items a posted non-review comment's record holds, or None when it holds none.

    Reads the record only, never the prose. Call it only on a trusted comment: a
    body that is not a carrier, or that has no record on its last line, gives None.
    """
    if not machine_record.is_carrier(body, KIND):
        return None
    payload = machine_record.read_record(body, KIND)
    if payload is None:
        return None
    return [
        PostedItem(
            id=item["id"],
            tier=item["tier"],
            cites=_cites(item["cites"]),
            recommend=_recommend(item["recommend"]),
        )
        for item in payload["items"]
    ]


# --- item files ----------------------------------------------------------------------


def load_items(paths: Sequence[Path], *, repo_root: Path | None, base: str | None) -> list[Item]:
    """The items of the files *paths*, in order; refuse any file that cannot be an item.

    The settled (Tier A or B) and awaiting (Tier C or legacy) files are not mixed:
    the refusal names both sets before anything is read from GitHub. A principle
    citation is checked against the engineering principles at *base*, read from
    *repo_root*.
    """
    parsed = [(path, _parse_file(path)) for path in paths]
    _refuse_mixed(parsed)
    for path, item in parsed:
        if item.cites is not None and item.cites.source == "principle":
            _check_principle(path, item.cites.ref, repo_root=repo_root, base=base)
    return [item for _path, item in parsed]


def _refuse_mixed(parsed: Sequence[tuple[Path, Item]]) -> None:
    settled = [str(path) for path, item in parsed if _is_settled(item)]
    awaiting = [str(path) for path, item in parsed if not _is_settled(item)]
    if settled and awaiting:
        raise RulingError(
            f"{_MIXED}: settled (Tier A or B) in {', '.join(settled)};"
            f" awaiting (Tier C or legacy) in {', '.join(awaiting)}"
        )


def _parse_file(path: Path) -> Item:
    raw = _read(path)
    try:
        parsed: object = json.loads(raw)
    except ValueError:
        # Not JSON: the file is a legacy item, plain text with no tier.
        parsed = None
    try:
        if isinstance(parsed, dict):
            return _json_item(parsed, path)
        return _legacy_item(raw, path)
    except MachineRecordError as exc:
        raise RulingError(f"the item in {path}: {exc}") from exc


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        msg = f"cannot read the item file {path}: {exc}"
        raise RulingError(msg) from exc


def _json_item(obj: dict[str, Any], path: Path) -> Item:
    """A tiered item: a JSON object with its tier, text, and the citation or recommendation."""
    _fields(obj, "the item", required=("tier", "text"), optional=("cites", "recommend"))
    tier = obj["tier"]
    if tier not in _TIERS:
        raise MachineRecordError('tier must be "A", "B" or "C"')
    text = obj["text"]
    if not isinstance(text, str) or not text.strip():
        raise MachineRecordError("text must be a non-empty string")
    cites = _cites(obj.get("cites"))
    recommend = _recommend(obj.get("recommend"))
    _check_tier_fields(tier, cites, recommend)
    text = text.strip()
    _check_item_text(text, path)
    if cites is not None:
        _check_data(cites.ref, path, "the cites ref")
    if recommend is not None:
        _check_data(recommend.direction, path, "the recommend direction")
    return Item(tier=tier, text=text, cites=cites, recommend=recommend)


def _legacy_item(raw: str, path: Path) -> Item:
    """A legacy item: its whole content is the text, untiered."""
    text = raw.strip()
    if text == "":
        msg = f"the item file {path} is empty or whitespace only"
        raise RulingError(msg)
    _check_item_text(text, path)
    return Item(tier=None, text=text, cites=None, recommend=None)


def _check_item_text(text: str, path: Path) -> None:
    """The item's text rules: no security token, no ``N0.`` prefix, plain text, no imitation."""
    if SECURITY_TOKEN.search(text) is not None:
        msg = (
            f"the item in {path} holds an N0.S token: security items are never posted here;"
            " their details stay in the terminal and only a count is posted"
        )
        raise RulingError(msg)
    if text.startswith(_ID_PREFIX):
        msg = (
            f"the item in {path} starts with an N0. ID: the tool assigns the ID,"
            " so the item must not carry one"
        )
        raise RulingError(msg)
    _check_plain_and_imitation(text, path, "the item")


def _check_data(value: str, path: Path, what: str) -> None:
    """A citation's ref or a recommendation's direction: the same text rules, and no ID prefix."""
    if SECURITY_TOKEN.search(value) is not None:
        msg = (
            f"{what} in {path} holds an N0.S token: security items are never posted here;"
            " their details stay in the terminal and only a count is posted"
        )
        raise RulingError(msg)
    _check_plain_and_imitation(value, path, what)


def _check_plain_and_imitation(text: str, path: Path, what: str) -> None:
    check_plain_text(text, what=f"{what} in {path}")
    for line in text.split("\n"):
        if line.lstrip(" ").startswith(_IMITATED_LINE_PREFIXES):
            msg = (
                f"{what} in {path} imitates a ruling or a machine record:"
                " a line starts with a ruling or record prefix"
            )
            raise RulingError(msg)
    if "<!--" in text or "vergil-record" in text.lower():
        msg = (
            f"{what} in {path} imitates a ruling or a machine record:"
            " it holds a comment or record marker"
        )
        raise RulingError(msg)


def _check_principle(path: Path, ref: str, *, repo_root: Path | None, base: str | None) -> None:
    """Refuse a principle citation unless its ref is a leading sentence at *base*."""
    if base is None or repo_root is None:
        msg = (
            f"the item in {path} cites a principle, which is checked at a revision:"
            " pass --base <sha>"
        )
        raise RulingError(msg)
    try:
        section = repo_config.engineering_principles_at(repo_root, base)
    except (
        subprocess.CalledProcessError,
        repo_config.ClaudeMdMarkerError,
        repo_config.EngineeringPrinciplesError,
        ValueError,
    ) as exc:
        msg = f"cannot read the engineering principles at {base} for the item in {path}: {exc}"
        raise RulingError(msg) from exc
    if ref not in _leading_sentences(section):
        msg = (
            f"the item in {path} cites a principle whose ref is not the leading sentence of a"
            f" bullet in the engineering principles at {base}: {ref!r}"
        )
        raise RulingError(msg)


def _leading_sentences(section: str) -> set[str]:
    """The leading sentence of each bullet of an engineering-principles *section*.

    A bullet starts with ``- `` and may continue on the indented lines after it;
    its lines are joined with single spaces. The leading sentence is the text up to
    and including the first ``.`` (the whole text when there is none).
    """
    bullets: list[list[str]] = []
    continuing = False
    for line in section.splitlines():
        if line.startswith("- "):
            bullets.append([line[2:].strip()])
            continuing = True
        elif continuing and line.startswith(" ") and line.strip():
            bullets[-1].append(line.strip())
        else:
            continuing = False
    sentences: set[str] = set()
    for parts in bullets:
        text = " ".join(parts)
        end = text.find(".")
        sentences.add(text if end == -1 else text[: end + 1])
    return sentences


# --- rendering and posting -------------------------------------------------------------


def _is_settled(item: Item) -> bool:
    return item.tier in _SETTLED_TIERS


def _item_prose(item_id: str, item: Item) -> list[str]:
    """The display lines of one item; a legacy item renders as it always has."""
    head, *rest = item.text.split("\n")
    label = item_id if item.tier is None else f"{item_id} [{item.tier}]"
    lines = [f"- {label}: {head}", *(f"  {line}" for line in rest)]
    if item.cites is not None:
        lines.append(f"  Cites: {item.cites.source} {item.cites.ref}")
    if item.recommend is not None:
        lines.append(f"  Recommend: {item.recommend.word}: {item.recommend.direction}")
    return lines


def render(items: Sequence[Item], first_id: int) -> str:
    """The comment for *items*: the prose, a blank line, then the ``non-review-items`` record.

    Item *k* gets ID ``N0.<first_id + k>``. The prose is for people; the record is
    the last line and the only part :func:`posted_items` reads.
    """
    settled = all(_is_settled(item) for item in items)
    lines = [SETTLED_HEADING if settled else HEADING, ""]
    record_items: list[dict[str, Any]] = []
    for offset, item in enumerate(items):
        item_id = f"N0.{first_id + offset}"
        lines.extend(_item_prose(item_id, item))
        record_items.append(
            {
                "id": item_id,
                "tier": item.tier,
                "cites": None if item.cites is None else asdict(item.cites),
                "recommend": None if item.recommend is None else asdict(item.recommend),
            }
        )
    prose = "\n".join(lines)
    check_plain_text(prose, what="the rendered non-review items")
    record = machine_record.render_record(
        KIND, {"heading": "settled" if settled else "awaiting", "items": record_items}
    )
    return f"{prose}\n\n{record}"


def post_items(
    repo: str,
    issue: int,
    items: Sequence[Item],
    *,
    agent: str,
    authors: TrustedAuthors,
) -> tuple[int, list[str]]:
    """Post *items* as one non-review comment; return its ID and the IDs assigned.

    Refuses an empty list and a mix of settled and awaiting items before the
    trusted stream is read. The trusted stream is then read. A ruling exchange
    still open refuses the post, naming its request. The post goes through
    :func:`post_comment_once`, which runs at most once.
    """
    if not items:
        msg = "no non-review item to post"
        raise RulingError(msg)
    if any(_is_settled(item) for item in items) and not all(_is_settled(item) for item in items):
        msg = f"{_MIXED}: a settled item is Tier A or B, an awaiting item is Tier C or legacy"
        raise RulingError(msg)
    stream = read_stream(repo, issue, authors).comments
    pending = open_request(stream, agent)
    if pending is not None:
        msg = (
            f"{repo}#{issue} has open request {pending}: non-review items are posted only"
            " when no ruling exchange is open; read the request with vrg-ruling read"
            f" --issue {repo}#{issue} --request {pending}"
        )
        raise RulingError(msg)
    first = next_id(stream)
    body = render(items, first)
    try:
        comment_id = post_comment_once(repo, issue, body, author=agent, authors=authors)
    except PostNotLanded as exc:
        msg = f"{exc}. Re-running the post is safe"
        raise RulingError(msg) from exc
    except PostOutcomeUnknown as exc:
        msg = (
            f"{exc}. Do not re-run the post to settle it: a re-run posts the items again"
            f" under new IDs. Check {repo}#{issue} for an '{HEADING}' or"
            f" '{SETTLED_HEADING}' comment first"
        )
        raise RulingError(msg) from exc
    return comment_id, [f"N0.{first + offset}" for offset in range(len(items))]


def next_item_id(repo: str, issue: int, authors: TrustedAuthors) -> str:
    """The ID the next non-review item would get, ``N0.<i>``, from the trusted stream."""
    return f"N0.{next_id(read_stream(repo, issue, authors).comments)}"
