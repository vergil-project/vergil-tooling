"""Replay: write the link graph's links onto the matching Forgejo issues (spec 7.2, 7.3).

Replay reads a :class:`~.graph.LinkGraph` and writes each link as a Forgejo
issue dependency: the epic (or archive) *depends on* each task, the blocked task
*depends on* its blocker. It is safe to run again, since a link already there is
left alone, so a run that stopped partway is finished by running it again.

Before it writes anything it checks that every issue the graph's links and
continuations name exists on the forge, and refuses, naming each one that does
not. A 404 on an issue is not "no such issue" when the token cannot see its
repo, so Replay refuses on that repo instead. Owners and repos compare without
case, as the forge keeps the case it stored.

It never writes a link read from outside content (an issue body written by
an account outside the fleet) unless the human has decided it: a *kept pair*,
the item's ref and its author, in the decisions file. Last, it closes each
continuation epic with a pointer to its chain's head.

Graph refs are ``<repo>#<N>`` for an issue of the captured org and
``<owner>/<repo>#<N>`` for another org's. ``forge_org`` says which org on the
forge holds the captured org's repos, so a trial run into another org remaps
every ``<repo>#<N>`` and nothing else.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from vergil_tooling.lib.cutover.accounts import bare_login
from vergil_tooling.lib.epics import IssueRef
from vergil_tooling.lib.forgejo import issues
from vergil_tooling.lib.forgejo.client import ForgejoError

if TYPE_CHECKING:
    from pathlib import Path

    from vergil_tooling.lib.cutover.graph import Edge, LinkGraph
    from vergil_tooling.lib.forgejo.client import ForgejoClient

#: A kept pair: an item's ref (``<repo>#<N>``) and its author, lower-cased.
type KeptPairs = frozenset[tuple[str, str]]


class DecisionsError(ValueError):
    """The decisions file is unreadable or is not shaped as :func:`read_decisions` reads."""


class ReplayError(RuntimeError):
    """Replay refused to write."""


class MissingRefsError(ReplayError):
    """Issues the graph names that the forge does not have; ``refs`` lists each one."""

    def __init__(self, refs: tuple[str, ...]) -> None:
        super().__init__(
            "the forge has no issue for "
            + ", ".join(refs)
            + "; nothing was written. Each was deleted or transferred on GitHub, or not migrated."
        )
        self.refs = refs


class RepoNotVisibleError(ReplayError):
    """A repo the graph names that the token cannot see, so an absent issue there is unknown."""

    def __init__(self, repo: str) -> None:
        super().__init__(f"the token cannot see {repo}, or it does not exist; nothing was written.")
        self.repo = repo


@dataclass(frozen=True)
class ReplaySummary:
    """What a Replay run did: links written, links already there, outside links not
    written for want of a decision, and continuations closed."""

    written: int
    present: int
    skipped_outside: int
    closed_continuations: int


#: The characters an owner or repo name may carry in a forge request path.
_NAME = re.compile(r"[A-Za-z0-9._-]+")


def check_name(name: str, what: str) -> None:
    """Refuse an owner, org or repo *name* a forge request path cannot carry.

    *what* says where the name came from, for the message.

    Raises:
        ReplayError: *name* is empty, holds a character outside letters, digits,
            ``.``, ``_`` and ``-``, or is ``.`` or ``..``; the message names it.
    """
    if _NAME.fullmatch(name) is None or name in {".", ".."}:
        raise ReplayError(
            f"{what} names {name!r}, which is not a valid name: use only letters, digits,"
            " '.', '_' and '-', and not '.' or '..'"
        )


def forge_ref(ref: str, forge_org: str) -> IssueRef:
    """The forge issue a graph ref names, in *forge_org* when the ref has no owner."""
    repo_part, sep, number = ref.partition("#")
    if not sep or not number.isdigit():
        raise ReplayError(
            f"the graph names {ref!r}, which is not a <repo>#<N> or <owner>/<repo>#<N> ref"
        )
    owner, slash, repo = repo_part.rpartition("/")
    if not slash:
        owner, repo = forge_org, repo_part
    check_name(owner, f"the graph ref {ref!r}'s owner")
    check_name(repo, f"the graph ref {ref!r}'s repo")
    return IssueRef(owner, repo, int(number))


def graph_name(ref: IssueRef, forge_org: str) -> str:
    """The graph's name for a forge issue: ``<repo>#<N>`` in *forge_org*, else the full slug.

    The owner is compared without case, since the forge keeps the case it stored.
    """
    if ref.owner.lower() == forge_org.lower():
        return f"{ref.repo}#{ref.number}"
    return ref.slug


def issue_key(ref: IssueRef) -> tuple[str, str, int]:
    """The key two refs name one issue by: owner and repo lower-cased, the number as is."""
    return (ref.owner.lower(), ref.repo.lower(), ref.number)


def repo_key(owner: str, repo: str) -> str:
    """The key a repo is known by: its slug, lower-cased."""
    return f"{owner}/{repo}".lower()


def repo_visible(c: ForgejoClient, owner: str, repo: str, cache: dict[str, bool]) -> bool:
    """Whether the token can see *owner*/*repo*: one ``GET`` of the repo, cached for the run.

    A 404 on the repo read means the token cannot see it (or it does not exist);
    any other failure is raised as the client raises it.
    """
    key = repo_key(owner, repo)
    if key not in cache:
        try:
            c.request("GET", f"/repos/{owner}/{repo}")
        except ForgejoError as exc:
            if exc.status != 404:  # noqa: PLR2004
                raise
            cache[key] = False
        else:
            cache[key] = True
    return cache[key]


def read_decisions(path: Path | None) -> KeptPairs:
    """The kept pairs in the decisions file at *path*; no file (``None``) keeps none.

    The file holds ``keep = [{ ref = "<repo>#<N>", author = "<login>" }, ...]``.
    An author is read as the trust layer reads a login, ``app/`` and ``[bot]``
    stripped and lower-cased, which is how Capture names it.

    Raises:
        DecisionsError: the file cannot be read or parsed, or ``keep`` is not a
            list of tables each with a ``ref`` and an ``author`` string.
    """
    if path is None:
        return frozenset()
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise DecisionsError(f"cannot read the decisions file {path}: {exc}") from None
    entries = document.get("keep", [])
    if not isinstance(entries, list):
        raise DecisionsError(f"{path}: keep must be a list of {{ ref, author }} tables")
    return frozenset(_pair(entry, path) for entry in cast("list[object]", entries))


def _pair(entry: object, path: Path) -> tuple[str, str]:
    if not isinstance(entry, dict):
        raise DecisionsError(f"{path}: a keep entry is not a {{ ref, author }} table")
    fields = cast("dict[str, object]", entry)
    ref, author = fields.get("ref"), fields.get("author")
    if not isinstance(ref, str) or not ref.strip():
        raise DecisionsError(f"{path}: a keep entry has no ref")
    if not isinstance(author, str) or not author.strip():
        raise DecisionsError(f"{path}: the keep entry for {ref!r} has no author")
    return ref.strip(), bare_login(author.strip())


def decided_edges(g: LinkGraph, kept: KeptPairs) -> tuple[list[Edge], int]:
    """The edges Replay writes, and the count of outside edges it does not.

    Only an edge marked ``replay`` is written. One read from outside content
    (``outside``) is written only when the item it came from, the dependent's
    issue body, is a kept pair; an outside edge with no such item in the graph
    is never decided.
    """
    permitted: list[Edge] = []
    skipped = 0
    for edge in g.edges:
        if not edge.replay:
            continue
        if edge.outside and not _is_kept_source(g, edge, kept):
            skipped += 1
            continue
        permitted.append(edge)
    return permitted, skipped


def is_kept(kept: KeptPairs, ref: str, author: str) -> bool:
    """Whether *ref* and *author* are a kept pair; the ref compares without case.

    *author* is a bare login, lower-cased, as :func:`bare_login` gives it.
    """
    key = ref.lower()
    return any(kept_ref.lower() == key and kept_author == author for kept_ref, kept_author in kept)


def _is_kept_source(g: LinkGraph, edge: Edge, kept: KeptPairs) -> bool:
    return any(
        item.kind == "issue-body"
        and item.ref.lower() == edge.dependent.lower()
        and is_kept(kept, item.ref, bare_login(item.author))
        for item in g.outside_items
    )


def pairs(edges: list[Edge]) -> list[tuple[str, str]]:
    """The distinct (dependent, blocker) pairs of *edges*, in a fixed order."""
    return sorted({(e.dependent, e.blocker) for e in edges})


def replay(c: ForgejoClient, g: LinkGraph, forge_org: str, kept: KeptPairs) -> ReplaySummary:
    """Write the graph's links onto the forge, then close its continuations.

    Raises:
        MissingRefsError: an issue the graph's links or continuations name is not
            on the forge. Nothing has been written.
        RepoNotVisibleError: a repo the graph names is not visible to the token,
            so its issues cannot be checked. Nothing has been written.
        ForgejoError: the forge refused a read or a write; a run again carries on.
    """
    _require_issues(c, g, forge_org)
    edges, skipped = decided_edges(g, kept)
    written = present = 0
    for dependent, blocker in pairs(edges):
        dep, block = forge_ref(dependent, forge_org), forge_ref(blocker, forge_org)
        if issue_key(block) in {issue_key(b) for b in issues.dependencies(c, dep)}:
            present += 1
        else:
            issues.add_dependency(c, dep, block)
            written += 1
    closed = sum(
        _close_continuation(c, forge_ref(continuation, forge_org), head)
        for continuation, head in sorted(g.continuations.items())
    )
    return ReplaySummary(written, present, skipped, closed)


def _require_issues(c: ForgejoClient, g: LinkGraph, forge_org: str) -> None:
    names = {e.dependent for e in g.edges if e.replay}
    names |= {e.blocker for e in g.edges if e.replay}
    names |= set(g.continuations) | set(g.continuations.values())
    visible: dict[str, bool] = {}
    missing = tuple(sorted(n for n in names if not _exists(c, forge_ref(n, forge_org), visible)))
    if missing:
        raise MissingRefsError(missing)


def _exists(c: ForgejoClient, ref: IssueRef, visible: dict[str, bool]) -> bool:
    """Whether the issue is on the forge; a 404 on it is absent only when its repo is visible."""
    try:
        issues.get_issue(c, ref)
    except ForgejoError as exc:
        if exc.status != 404:  # noqa: PLR2004
            raise
        if repo_visible(c, ref.owner, ref.repo, visible):
            return False
        raise RepoNotVisibleError(f"{ref.owner}/{ref.repo}") from None
    return True


def _close_continuation(c: ForgejoClient, ref: IssueRef, head: str) -> bool:
    """Close a continuation with a pointer to its head; False when it was already closed."""
    if issues.get_issue(c, ref).state == "closed":
        return False
    pointer = f"Continuation of {head}; its tasks are on {head}."
    if all(comment.body != pointer for comment in issues.list_comments(c, ref)):
        issues.comment(c, ref, pointer)
    issues.close(c, ref)
    return True
