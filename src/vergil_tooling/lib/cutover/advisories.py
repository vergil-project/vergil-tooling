"""Fold GitHub security advisories onto the Forgejo issues they track (spec 7.3, 7.5 step 6).

The sealed forge has no advisories, so each advisory's details move onto the
Forgejo issues it tracks: one comment per issue whose first line is
``<!-- advisory: <GHSA-id> -->``, followed by the advisory's summary and
description, and the ``security`` label on the issue. A comment with that first
line, posted by the folding account (the authenticated forge user, read once per
fold), means the issue is present, so the fold is safe to rerun. A marker comment
by anyone else, such as a migrated ``Ghost`` comment or an outside account, does
not count: the fold writes its own, and a rerun then sees that one. The poster
is compared without case.

The details are advisory text. They are held outside git, in a private file
that is deleted once written (also when the write fails), and never reach the
link graph file, a GitHub issue or any message this module raises.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, cast

from vergil_tooling.lib import security_records
from vergil_tooling.lib.epics import IssueRef
from vergil_tooling.lib.forgejo import issues
from vergil_tooling.lib.forgejo.client import ForgejoError

if TYPE_CHECKING:
    from collections.abc import Generator

    from vergil_tooling.lib.forgejo.client import ForgejoClient

#: The label a folded issue carries.
SECURITY_LABEL = "security"

#: The advisory states in which it is still open on GitHub.
OPEN_STATES = frozenset({"triage", "draft"})


@dataclass(frozen=True)
class FoldSummary:
    """What a fold did, by count and by advisory ID (never by text)."""

    written: int
    present: int
    refused: list[str] = field(default_factory=list)
    listed_apart: list[str] = field(default_factory=list)
    skipped_moved: list[str] = field(default_factory=list)
    closed: int = 0


def marker(ghsa_id: str) -> str:
    """The first line of a folded comment."""
    return f"<!-- advisory: {ghsa_id} -->"


def _missing(advisory: security_records.Advisory, org: str) -> list[str]:
    """What keeps *advisory* from tracking only issues in *org*."""
    if not advisory.tracking:
        return [f"{advisory.ghsa_id}: tracks no issue"]
    return [
        f"{advisory.ghsa_id}: tracks {ref.slug}, outside {org}"
        for ref in advisory.tracking
        if ref.owner != org
    ]


@contextlib.contextmanager
def _details_file(text: str) -> Generator[Path]:
    """A private file (mode 0600) holding *text*, deleted on exit, also on an exception."""
    fd, name = tempfile.mkstemp(prefix="advisory-", suffix=".md")
    path = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        yield path
    finally:
        path.unlink(missing_ok=True)


def _post(c: ForgejoClient, ref: IssueRef, path: Path) -> None:
    issues.comment(c, ref, path.read_text(encoding="utf-8"))


@dataclass
class _Counts:
    written: int = 0
    present: int = 0


def _folding_account(c: ForgejoClient) -> str:
    """The login of the authenticated forge user, the account a fold posts as.

    Raises:
        ForgejoError: the user read did not return an object with a login.
    """
    value = c.request("GET", "/user")
    login = cast("dict[str, object]", value).get("login") if isinstance(value, dict) else None
    if not isinstance(login, str) or not login:
        raise ForgejoError(200, "GET", "/user", "the user read did not name a login")
    return login


def _is_marker(comment: issues.ForgeComment, first_line: str, account: str) -> bool:
    """Whether *comment* opens with *first_line* and was posted by *account*, without case."""
    return (
        comment.body.split("\n", 1)[0] == first_line and comment.author.lower() == account.lower()
    )


def _fold_one(  # noqa: PLR0913
    c: ForgejoClient,
    home: str,
    advisory: security_records.Advisory,
    refs: list[IssueRef],
    counts: _Counts,
    account: str,
) -> None:
    """Write *advisory*'s details onto each of *refs* that lacks them, posted by *account*."""
    first_line = marker(advisory.ghsa_id)
    text: str | None = None
    for ref in refs:
        found = any(
            _is_marker(comment, first_line, account) for comment in issues.list_comments(c, ref)
        )
        if found:
            counts.present += 1
            continue
        if text is None:
            summary, description = security_records.read_text(home, advisory.ghsa_id)
            text = f"{first_line}\n{summary}\n\n{description}"
        # Label first: a comment implies the label, so a rerun after a failure repairs both.
        issues.add_labels(c, ref, [SECURITY_LABEL])
        with _details_file(text) as path:
            _post(c, ref, path)
        counts.written += 1


def fold(c: ForgejoClient, org: str, forge_org: str, *, close: bool) -> FoldSummary:
    """Fold every advisory of *org*, in every state, onto the *forge_org* issues it tracks.

    A moved original is skipped. An open advisory that tracks nothing, or an
    issue outside *org*, is refused and nothing is written for it. A closed one
    in that state is listed apart, and its in-org issues are still written. With
    *close*, each open advisory whose every tracked issue now carries its details
    is closed on GitHub; an advisory already closed is left alone.

    Raises:
        ForgejoError: the forge refused a read or a write, or the user read did
            not name a login.
    """
    account = _folding_account(c)
    home = security_records.advisory_home(org)
    counts = _Counts()
    refused: list[str] = []
    listed_apart: list[str] = []
    skipped_moved: list[str] = []
    closed = 0
    for advisory in security_records.list_advisories(home):
        if advisory.moved_to:
            skipped_moved.append(advisory.ghsa_id)
            continue
        is_open = advisory.state in OPEN_STATES
        missing = _missing(advisory, org)
        if missing and is_open:
            refused.append(advisory.ghsa_id)
            continue
        listed_apart.extend(missing)
        refs = [IssueRef(forge_org, r.repo, r.number) for r in advisory.tracking if r.owner == org]
        _fold_one(c, home, advisory, refs, counts, account)
        if close and is_open:
            security_records.set_state(home, advisory.ghsa_id, "closed")
            closed += 1
    return FoldSummary(
        written=counts.written,
        present=counts.present,
        refused=refused,
        listed_apart=listed_apart,
        skipped_moved=skipped_moved,
        closed=closed,
    )
