"""Verify: compare the forge with the link graph and list outside authors (spec 7.2, 7.3).

Verify reads the forge and reports every difference from what the graph says
Replay writes, never an item's text:

- an issue the graph names that the forge does not have;
- a repo the token cannot see (``repo-not-visible``, once per repo): a 404 on an
  issue or a listing is "no such issue" only when the repo itself reads, so the
  repo's issues are then not checked and none is a missing issue;
- an edge Replay writes that is not a dependency on the forge, and a dependency
  on the forge that no edge explains (owners and repos compared without case);
- an edge whose kind does not match the dependent's labels (``epic`` or
  ``archive`` is membership, anything else ordering);
- a continuation epic that is not closed;
- an issue or PR body or comment whose ``original_author`` is not a fleet
  account, unless its ref and author are a kept pair;
- a fleet account with a forge login whose issue or PR bodies and comments the
  forge does not show as posted by that login: each shortfall against the
  graph's fleet items is counted per account and item kind (``lost-authorship``),
  so a ``Ghost`` poster on a fleet item is a difference;
- a fleet item whose GitHub numeric ID differs from the accounts file's, once per
  login (``account-id-mismatch``).

An account with no forge login (a bot, say) stays posted by ``Ghost`` on the
forge, which is expected and is not a difference. A fleet item on a ref the walk
did not find is not counted here: a ref the forge lacks is a ``missing-issue``.

Forgejo's ``original_author`` holds only a name, never the GitHub account type,
so a name that matches a fleet account is not enough: an item whose ref and
author match an outside item the graph lists is outside even then, as when a
GitHub User is named like a fleet App. Items are matched by ref and author only,
never by id, since the migration gives items new ids. An item whose text is
empty or only whitespace is not counted.

Only issue and PR bodies and comments are checked here, the kinds whose original
author the API gives; reviews, review comments and release notes rest on the
cleanup before the freeze, which Capture's list confirms. The author check walks
every issue and pull request of every repo in the fixed repo set, with their
comments, whether or not the graph names them, so an outside item on an issue
with no link is seen; a failed page read raises, naming the repo, and never
reads as clean. The link checks read only the issues the graph names.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from vergil_tooling.lib.cutover.accounts import bare_login
from vergil_tooling.lib.cutover.replay import (
    decided_edges,
    forge_ref,
    graph_name,
    is_kept,
    issue_key,
    pairs,
    repo_key,
    repo_visible,
)
from vergil_tooling.lib.forgejo import issues
from vergil_tooling.lib.forgejo.client import ForgejoError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from vergil_tooling.lib.cutover.accounts import Accounts
    from vergil_tooling.lib.cutover.graph import Edge, LinkGraph
    from vergil_tooling.lib.cutover.replay import KeptPairs
    from vergil_tooling.lib.forgejo.client import ForgejoClient

_MEMBERSHIP_LABELS = frozenset({"epic", "archive"})

_NOT_VISIBLE = "the token cannot see this repo; its issues were not checked"

#: The item kinds whose poster the author check tallies (other fleet kinds are not checked).
_POSTED_KINDS = frozenset({"issue-body", "pr-body", "comment"})


@dataclass(frozen=True)
class Difference:
    """One thing that differs: its ``kind``, the issue ``ref`` and a ``detail``, never text."""

    kind: str
    ref: str
    detail: str


@dataclass(frozen=True)
class VerifyReport:
    """The differences, and (``after_capture``) the outside items listed apart."""

    differences: list[Difference]
    listed_apart: list[Difference]


class _Forge:
    """The forge's issues, each read once; ``None`` for one that does not exist.

    A 404 on an issue whose repo the token cannot see is not "no such issue": the
    repo is recorded in ``hidden`` (its slug, keyed by the lower-cased slug), its
    issues are not checked, and ``None`` is returned for them.
    """

    def __init__(self, c: ForgejoClient, forge_org: str) -> None:
        self.c = c
        self.org = forge_org
        self.hidden: dict[str, str] = {}
        self._visible: dict[str, bool] = {}
        self._seen: dict[str, issues.ForgeIssue | None] = {}

    def issue(self, name: str) -> issues.ForgeIssue | None:
        if name not in self._seen:
            self._seen[name] = self._read(name)
        return self._seen[name]

    def _read(self, name: str) -> issues.ForgeIssue | None:
        ref = forge_ref(name, self.org)
        try:
            return issues.get_issue(self.c, ref)
        except ForgejoError as exc:
            if exc.status != 404:  # noqa: PLR2004
                raise
        self.hide_if_unseen(ref.owner, ref.repo)
        return None

    def hide_if_unseen(self, owner: str, repo: str) -> bool:
        """Record *owner*/*repo* as hidden when the token cannot see it; whether it is hidden."""
        if repo_visible(self.c, owner, repo, self._visible):
            return False
        self.hidden[repo_key(owner, repo)] = f"{owner}/{repo}"
        return True

    def is_hidden(self, name: str) -> bool:
        ref = forge_ref(name, self.org)
        return repo_key(ref.owner, ref.repo) in self.hidden


def verify(  # noqa: PLR0913
    c: ForgejoClient,
    g: LinkGraph,
    forge_org: str,
    kept: KeptPairs,
    accounts: Accounts,
    *,
    repos: Sequence[str],
    after_capture: bool = False,
) -> VerifyReport:
    """Every difference between the forge and *g*, sorted.

    The author check walks every issue and pull request, with their comments, of
    each repo in *repos* (names in *forge_org*: the fixed repo set, since nothing
    lists the org's repos), whether or not the graph names them. It tallies the
    non-empty bodies and comments each forge login posts on each walked ref, and
    a fleet account with a forge login whose graph items the tally does not cover
    is ``lost-authorship``. A fleet item on a ref the walk did not find is not
    counted: the ref's absence is already a ``missing-issue``.

    With *after_capture* (the trial only, when GitHub is not frozen), an outside
    item the forge dates after ``g.captured_at`` is listed apart, not counted.

    Raises:
        ForgejoError: the forge answered a read with anything but the issue's
            absence, or failed a page of a repo's listing (its path names the repo).
    """
    forge = _Forge(c, forge_org)
    edges, _ = decided_edges(g, kept)
    differences = _missing_issues(forge, _named(g, edges))
    differences += _link_differences(forge, g, edges)
    differences += _continuation_differences(forge, g)
    judge = _Judge(g, kept, accounts, after_capture=after_capture)
    apart: list[Difference] = []
    walked: set[str] = set()
    posted: Counter[tuple[str, str, str]] = Counter()
    for repo in repos:
        for found in _walk_repo(c, forge, repo):
            name = graph_name(found.ref, forge_org)
            key = name.lower()
            walked.add(key)
            for kind, poster in _judge_issue(c, judge, name, found, differences, apart):
                posted[(key, kind, poster)] += 1
    differences += _lost_authorship(g, accounts, posted, walked)
    differences += _id_differences(g, accounts)
    differences += [
        Difference("repo-not-visible", slug, _NOT_VISIBLE) for slug in forge.hidden.values()
    ]
    return VerifyReport(sorted(differences, key=_order), sorted(apart, key=_order))


def _walk_repo(c: ForgejoClient, forge: _Forge, repo: str) -> list[issues.ForgeIssue]:
    """Every issue and pull request of *repo*; none when the token cannot see the repo.

    A 404 on the listing of a repo the token can see is raised as the client raises it.
    """
    try:
        return issues.list_issues(c, f"{forge.org}/{repo}")
    except ForgejoError as exc:
        if exc.status != 404 or not forge.hide_if_unseen(forge.org, repo):  # noqa: PLR2004
            raise
    return []


def _order(d: Difference) -> tuple[str, str, str]:
    return (d.kind, d.ref, d.detail)


def _named(g: LinkGraph, edges: list[Edge]) -> set[str]:
    """The issues whose absence is a difference: every one the graph's links name."""
    names = {e.dependent for e in g.edges if e.replay} | {e.blocker for e in g.edges if e.replay}
    names |= set(g.continuations) | set(g.continuations.values()) | set(g.issues)
    return names | {e.dependent for e in edges}


def _missing_issues(forge: _Forge, names: set[str]) -> list[Difference]:
    return [
        Difference("missing-issue", name, "no such issue on the forge")
        for name in sorted(names)
        if forge.issue(name) is None and not forge.is_hidden(name)
    ]


def _link_differences(forge: _Forge, g: LinkGraph, edges: list[Edge]) -> list[Difference]:
    """Missing and extra dependencies, compared without the case of an owner or repo.

    A wanted name is missing when no actual dependency has its key; an actual one
    is extra when no wanted name has its key. Each is reported as it came in.
    """
    expected: dict[str, set[str]] = {}
    for dependent, blocker in pairs(edges):
        expected.setdefault(dependent, set()).add(blocker)
    found: list[Difference] = []
    for name in sorted(set(expected) | set(g.issues)):
        if forge.issue(name) is None:
            continue
        actual = issues.dependencies(forge.c, forge_ref(name, forge.org))
        wanted = {b: issue_key(forge_ref(b, forge.org)) for b in expected.get(name, set())}
        have = {issue_key(ref) for ref in actual}
        found += [
            Difference("missing-dependency", name, b)
            for b, key in sorted(wanted.items())
            if key not in have
        ]
        want = set(wanted.values())
        extra = {graph_name(ref, forge.org) for ref in actual if issue_key(ref) not in want}
        found += [Difference("extra-dependency", name, b) for b in sorted(extra)]
    return found + _kind_differences(forge, edges)


def _kind_differences(forge: _Forge, edges: list[Edge]) -> list[Difference]:
    found: list[Difference] = []
    for edge in edges:
        dependent = forge.issue(edge.dependent)
        if dependent is None:
            continue
        told = "membership" if dependent.labels & _MEMBERSHIP_LABELS else "ordering"
        if edge.kind != told:
            found.append(
                Difference(
                    "wrong-kind",
                    edge.dependent,
                    f"the {edge.kind} edge to {edge.blocker} reads as {told} by the labels",
                )
            )
    return found


def _continuation_differences(forge: _Forge, g: LinkGraph) -> list[Difference]:
    found: list[Difference] = []
    for name in sorted(g.continuations):
        continuation = forge.issue(name)
        if continuation is not None and continuation.state != "closed":
            found.append(
                Difference("continuation-open", name, f"not closed; head {g.continuations[name]}")
            )
    return found


@dataclass(frozen=True)
class _Judge:
    """Decides whether an authored item is outside content."""

    g: LinkGraph
    kept: KeptPairs
    accounts: Accounts
    after_capture: bool

    def verdict(self, name: str, author: str, created_at: str) -> str | None:
        """``"difference"``, ``"apart"`` (after-capture, listed not counted), or ``None``."""
        who = bare_login(author)
        if is_kept(self.kept, name, who):
            return None
        listed = any(
            item.ref.lower() == name.lower() and bare_login(item.author) == who
            for item in self.g.outside_items
        )
        if who in self.accounts.types and not listed:
            return None
        if self.after_capture and _later(created_at, self.g.captured_at):
            return "apart"
        return "difference"


def _lost_authorship(
    g: LinkGraph,
    accounts: Accounts,
    posted: Counter[tuple[str, str, str]],
    walked: set[str],
) -> list[Difference]:
    """One difference per fleet account and item kind the forge posts short of the graph.

    *posted* counts the non-empty items each lower-cased forge login posted, by
    ``(ref, kind, login)`` with the ref lower-cased, as *walked* is. Only accounts
    with a forge login, and refs the walk found, are expected; a shortfall is the
    graph's count less the forge login's. A row names its ref as the graph spells it.
    """
    expected: Counter[tuple[str, str, str]] = Counter()
    spelled: dict[str, str] = {}
    for item in g.fleet_items:
        if item.kind not in _POSTED_KINDS or item.author not in accounts.forge_logins:
            continue
        key = item.ref.lower()
        if key in walked:
            expected[(key, item.kind, item.author)] += 1
            spelled[key] = min(spelled.get(key, item.ref), item.ref)
    short: dict[tuple[str, str], list[tuple[str, int]]] = {}
    for (ref, kind, login), wanted in sorted(expected.items()):
        forge_login = accounts.forge_logins[login]
        lost = wanted - posted[(ref, kind, forge_login.lower())]
        if lost > 0:
            short.setdefault((login, kind), []).append((ref, lost))
    found: list[Difference] = []
    for (login, kind), rows in sorted(short.items()):
        forge_login = accounts.forge_logins[login]
        total = sum(lost for _, lost in rows)
        first = min(spelled[ref] for ref, _ in rows)
        detail = f"{total} {kind}(s) not authored by forge account {forge_login}; first {first}"
        found.append(Difference("lost-authorship", login, detail))
    return found


def _id_differences(g: LinkGraph, accounts: Accounts) -> list[Difference]:
    """One difference per login whose fleet items carry a GitHub ID the accounts file does not."""
    graph_ids: dict[str, set[int]] = {}
    for item in g.fleet_items:
        known = accounts.github_ids.get(item.author)
        if known is not None and item.author_id != known:
            graph_ids.setdefault(item.author, set()).add(item.author_id)
    found: list[Difference] = []
    for login, ids in sorted(graph_ids.items()):
        shown = ", ".join(str(i) for i in sorted(ids))
        detail = f"graph has GitHub id {shown}, accounts file has {accounts.github_ids[login]}"
        found.append(Difference("account-id-mismatch", login, detail))
    return found


def _judge_issue(  # noqa: PLR0913
    c: ForgejoClient,
    judge: _Judge,
    name: str,
    found: issues.ForgeIssue,
    differences: list[Difference],
    apart: list[Difference],
) -> list[tuple[str, str]]:
    """Judge the non-empty items of *found*; return each ``(kind, poster)``, lower-cased."""
    body_kind = "pr-body" if found.is_pull else "issue-body"
    items = [(body_kind, found.body, found.author, found.original_author, found.created_at)]
    items += [
        ("comment", comment.body, comment.author, comment.original_author, comment.created_at)
        for comment in issues.list_comments(c, found.ref)
    ]
    posted: list[tuple[str, str]] = []
    for kind, text, poster, author, created_at in items:
        if not text.strip():
            continue
        posted.append((kind, poster.lower()))
        if author is None:
            continue
        verdict = judge.verdict(name, author, created_at)
        if verdict is not None:
            row = Difference("outside-author", name, f"{kind} by {bare_login(author)}")
            (apart if verdict == "apart" else differences).append(row)
    return posted


def _later(created_at: str, captured_at: str) -> bool:
    """Whether *created_at* is after *captured_at*; False if either is not a zoned time."""
    try:
        created, captured = datetime.fromisoformat(created_at), datetime.fromisoformat(captured_at)
    except ValueError:
        return False
    if created.tzinfo is None or captured.tzinfo is None:
        return False
    return created > captured
