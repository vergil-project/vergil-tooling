"""Non-review items on a task issue: their ``N0.<i>`` IDs (doctrine §1.7).

A non-review item is a finding the run leaves for the human on the task issue
without a merge review ruling it. Each gets an ID ``N0.<i>``, numbered from the
highest ID already in the bodies of the issue's **trusted** comments, plus one
(``N0.1`` when there is none). The issue body is not counted, and neither is
an untrusted comment. A token counts only as a whole token: ``N0.S<i>``
(security) tokens never match and never count.

:func:`post_items` assigns the IDs itself, from the trusted stream it reads, so
the caller never supplies one. It posts a single comment that holds every item,
and refuses while a ruling exchange is open, as doctrine §1.7 requires. A
security item is never posted here: a text with an ``N0.S<i>`` token is refused.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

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

#: The heading of the one comment that holds a run's non-review items.
HEADING = "Awaiting a ruling"

#: A non-review ID as the count reads it: whole token only, ``N0.`` then digits, no leading zero.
ID_TOKEN = re.compile(r"(?<![A-Za-z0-9.])N0\.([1-9][0-9]*)(?![0-9A-Za-z])")

#: A security ID, ``N0.S`` then digits, anywhere in a text: never posted here.
SECURITY_TOKEN = re.compile(r"N0\.S[0-9]+")

#: The ID prefix an item may not start with: the tool assigns the ID.
_ID_PREFIX = "N0."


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


def load_items(paths: Sequence[Path]) -> list[str]:
    """The texts of the item files *paths*, in order; refuse any file that cannot be an item."""
    return [_load_item(path) for path in paths]


def _load_item(path: Path) -> str:
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        msg = f"cannot read the item file {path}: {exc}"
        raise RulingError(msg) from exc
    text = raw.strip()
    if text == "":
        msg = f"the item file {path} is empty or whitespace only"
        raise RulingError(msg)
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
    check_plain_text(text, what=f"the item in {path}")
    return text


def render(texts: Sequence[str], first_id: int) -> str:
    """The comment for *texts*: the heading, a blank line, then each item as ``- N0.<i>: ...``.

    Item *k* gets ID ``N0.<first_id + k>``. Continuation lines are indented by
    two spaces.
    """
    lines = [HEADING, ""]
    for offset, text in enumerate(texts):
        head, *rest = text.split("\n")
        lines.append(f"- N0.{first_id + offset}: {head}")
        lines.extend(f"  {line}" for line in rest)
    return "\n".join(lines)


def post_items(
    repo: str,
    issue: int,
    texts: Sequence[str],
    *,
    agent: str,
    authors: TrustedAuthors,
) -> tuple[int, list[str]]:
    """Post *texts* as one non-review comment; return its ID and the IDs assigned.

    The trusted stream is read first. A ruling exchange still open refuses the
    post, naming its request. Refuses a rendered comment that is not plain
    text. The post goes through :func:`post_comment_once`, which runs at most
    once.
    """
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
    body = render(texts, first)
    check_plain_text(body, what="the rendered non-review items")
    try:
        comment_id = post_comment_once(repo, issue, body, author=agent, authors=authors)
    except PostNotLanded as exc:
        msg = f"{exc}. Re-running the post is safe"
        raise RulingError(msg) from exc
    except PostOutcomeUnknown as exc:
        msg = (
            f"{exc}. Do not re-run the post to settle it: a re-run posts the items again"
            f" under new IDs. Check {repo}#{issue} for an '{HEADING}' comment first"
        )
        raise RulingError(msg) from exc
    return comment_id, [f"N0.{first + offset}" for offset in range(len(texts))]


def next_item_id(repo: str, issue: int, authors: TrustedAuthors) -> str:
    """The ID the next non-review item would get, ``N0.<i>``, from the trusted stream."""
    return f"N0.{next_id(read_stream(repo, issue, authors).comments)}"
