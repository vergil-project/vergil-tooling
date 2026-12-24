"""Capture: read an org's links and outside-authored content from GitHub (spec 7.2, 7.3).

:func:`capture` reads every issue, pull request and release of an org through
GraphQL and returns the :class:`~.graph.LinkGraph` of its relationships with the
:class:`Problem` list of every shape the migration cannot map. Nothing is guessed:
a response that is not shaped as expected, or a list the query cannot read whole,
raises :class:`CaptureError`.

The links are the org's sub-issues (membership: the epic depends on each task),
its ``Blocked-by:`` body lines and its native blocked-by links (ordering: the
blocked task depends on its blocker). A continuation epic's tasks belong to the
chain's head. Every item the importer brings that holds authored text is listed
once: one written by an account that is not a fleet account as an
:class:`~.graph.OutsideItem`, and one written by a fleet account as a
:class:`~.graph.FleetItem`, which also carries the account's GitHub numeric ID. A
link read from an outside body is marked ``outside``. An item whose text is empty
holds no authored text and is not listed. A fleet item with no numeric ID, or whose
ID differs from the one the accounts file gives its login, is refused, never guessed.

GraphQL types ``Release.author`` as ``User``, so a release written by a bot reads
as a ``User`` there. A release's author keeps the login GraphQL gives, but its
account type comes from the REST release listing, which tells a bot from a user.
Every other item keeps GraphQL's author as it is.
"""

from __future__ import annotations

import dataclasses
import functools
import logging
import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from vergil_tooling.lib import epic_chain, github
from vergil_tooling.lib.cutover.accounts import Accounts, bare_login, is_fleet
from vergil_tooling.lib.cutover.checkpoint import Checkpoint, CheckpointError
from vergil_tooling.lib.cutover.graph import (
    Edge,
    EdgeKind,
    EdgeSource,
    FleetItem,
    IssueFacts,
    LinkGraph,
    OutsideItem,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

log = logging.getLogger(__name__)

type GraphQL = Callable[..., dict[str, object]]
#: A repo's REST release listing, each release as ``{"id": int, "author": {...} | None}``.
type RestReleases = Callable[[str, str], list[dict[str, Any]]]

#: Every kind of problem Capture refuses to write a graph for.
PROBLEM_KINDS = (
    "blocked-by-names-pr",
    "blocked-by-on-epic",
    "body-only-parent",
    "cross-org-open",
    "reverse-edge",
    "sub-issue-under-non-epic",
)

_EPIC_LABELS = frozenset({"epic", "archive"})
_CONTINUATION_LABEL = "continuation"
_GHOST = "ghost"

# The body lines the tooling reads (lib/epics.py), as they are read there.
_PARENT_RE = re.compile(
    r"^\s*Parent:\s*([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)#(\d+)\s*$", re.MULTILINE
)
_BLOCKED_BY_RE = re.compile(
    r"^\s*Blocked-by:\s*([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)#(\d+)\s*$", re.MULTILINE
)

# An author's login, type and, for a User or a Bot, its numeric database id. GraphQL
# types an Actor's author this way; the spreads are valid only on an Actor.
_AUTHOR = "author { login __typename ... on User { databaseId } ... on Bot { databaseId } }"
# A release's author: its login and type only. GraphQL types a release's author as a
# User, so a ``... on Bot`` spread there is refused. A release's numeric id and account
# type come from the REST listing (_REST_RELEASES_JQ), as #5902 has it.
_RELEASE_AUTHOR = "author { login __typename }"
_ISSUE_REF = "number repository { name owner { login } }"
_PAGE_INFO = "pageInfo { hasNextPage endCursor }"
_COMMENTS = f"comments(first: 100) {{ nodes {{ databaseId {_AUTHOR} body }} {_PAGE_INFO} }}"

_REPOS_QUERY = f"""
query CutoverRepos($org: String!, $after: String) {{
  organization(login: $org) {{
    repositories(first: 100, after: $after) {{ nodes {{ name }} {_PAGE_INFO} }}
  }}
}}
"""

_ISSUES_QUERY = f"""
query CutoverIssues($org: String!, $repo: String!, $after: String) {{
  repository(owner: $org, name: $repo) {{
    issues(first: 25, after: $after) {{
      nodes {{
        id databaseId number state body {_AUTHOR}
        labels(first: 100) {{ nodes {{ name }} {_PAGE_INFO} }}
        parent {{ {_ISSUE_REF} }}
        subIssues(first: 100) {{ nodes {{ {_ISSUE_REF} }} {_PAGE_INFO} }}
        blockedBy(first: 100) {{ nodes {{ {_ISSUE_REF} }} {_PAGE_INFO} }}
        {_COMMENTS}
      }}
      {_PAGE_INFO}
    }}
  }}
}}
"""

_PULLS_QUERY = f"""
query CutoverPulls($org: String!, $repo: String!, $after: String) {{
  repository(owner: $org, name: $repo) {{
    pullRequests(first: 10, after: $after) {{
      nodes {{
        id databaseId number body {_AUTHOR}
        {_COMMENTS}
        reviews(first: 10) {{
          nodes {{
            id databaseId body {_AUTHOR}
            comments(first: 10) {{ nodes {{ databaseId body {_AUTHOR} }} {_PAGE_INFO} }}
          }}
          {_PAGE_INFO}
        }}
      }}
      {_PAGE_INFO}
    }}
  }}
}}
"""

_RELEASES_QUERY = f"""
query CutoverReleases($org: String!, $repo: String!, $after: String) {{
  repository(owner: $org, name: $repo) {{
    releases(first: 50, after: $after) {{
      nodes {{ databaseId tagName description {_RELEASE_AUTHOR} }}
      {_PAGE_INFO}
    }}
  }}
}}
"""

# The REST release listing, projected to the fields Capture reads: each release's id
# (the GraphQL databaseId) and its author's login, account type and numeric id.
_REST_RELEASES_JQ = (
    "[.[] | {id, author: (if .author == null then null"
    " else {login: .author.login, type: .author.type, id: .author.id} end)}]"
)

_MORE_COMMENTS_QUERY = f"""
query CutoverMoreComments($id: ID!, $after: String) {{
  node(id: $id) {{
    ... on Issue {{
      comments(first: 100, after: $after) {{ nodes {{ databaseId {_AUTHOR} body }} {_PAGE_INFO} }}
    }}
    ... on PullRequest {{
      comments(first: 100, after: $after) {{ nodes {{ databaseId {_AUTHOR} body }} {_PAGE_INFO} }}
    }}
  }}
}}
"""

# A PR's reviews past the first page, each with its first page of comments.
_MORE_REVIEWS_QUERY = f"""
query CutoverMoreReviews($id: ID!, $after: String) {{
  node(id: $id) {{
    ... on PullRequest {{
      reviews(first: 10, after: $after) {{
        nodes {{
          id databaseId body {_AUTHOR}
          comments(first: 10) {{ nodes {{ databaseId body {_AUTHOR} }} {_PAGE_INFO} }}
        }}
        {_PAGE_INFO}
      }}
    }}
  }}
}}
"""

# A review's comments past its first page.
_MORE_REVIEW_COMMENTS_QUERY = f"""
query CutoverMoreReviewComments($id: ID!, $after: String) {{
  node(id: $id) {{
    ... on PullRequestReview {{
      comments(first: 100, after: $after) {{ nodes {{ databaseId {_AUTHOR} body }} {_PAGE_INFO} }}
    }}
  }}
}}
"""


class CaptureError(RuntimeError):
    """GitHub's answer could not be read whole, or an issue's chain cannot be resolved."""


@dataclass(frozen=True)
class Problem:
    """A shape the migration cannot map: its ``kind`` (one of :data:`PROBLEM_KINDS`) and refs."""

    kind: str
    refs: tuple[str, ...]


@dataclass(frozen=True)
class CaptureResult:
    """The graph Capture read, and every problem found in it."""

    graph: LinkGraph
    problems: list[Problem]


@dataclass(frozen=True)
class _Author:
    login: str | None
    typename: str | None
    author_id: int | None = None


@dataclass(frozen=True)
class _Text:
    item_id: int
    author: _Author
    text: str


@dataclass(frozen=True)
class _Ref:
    owner: str
    repo: str
    number: int


@dataclass(frozen=True)
class _Issue:
    repo: str
    number: int
    state: str
    labels: tuple[str, ...]
    body: _Text
    parent: _Ref | None
    subs: tuple[_Ref, ...]
    blockers: tuple[_Ref, ...]
    comments: tuple[_Text, ...]


@dataclass(frozen=True)
class _Pull:
    repo: str
    number: int
    body: _Text
    comments: tuple[_Text, ...]
    reviews: tuple[_Text, ...]
    review_comments: tuple[_Text, ...]


@dataclass(frozen=True)
class _Release:
    repo: str
    tag: str
    note: _Text


# --- reading GitHub ----------------------------------------------------------


def _obj(value: object, what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise CaptureError(f"{what} is missing or not an object")
    return value


def _str(node: dict[str, Any], key: str, what: str) -> str:
    value = node.get(key)
    if not isinstance(value, str):
        raise CaptureError(f"{what} has no usable {key}")
    return value


def _int(node: dict[str, Any], key: str, what: str) -> int:
    value = node.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise CaptureError(f"{what} has no usable {key}")
    return value


def _path(data: object, what: str, *keys: str) -> dict[str, Any]:
    node = _obj(data, what)
    for key in keys:
        node = _obj(node.get(key), f"{what}: {key}")
    return node


def _page(conn: dict[str, Any], what: str) -> tuple[list[dict[str, Any]], str | None]:
    """A connection's nodes, and the cursor of its next page (``None`` on the last)."""
    nodes = conn.get("nodes")
    if not isinstance(nodes, list):
        raise CaptureError(f"{what} is not shaped as a connection")
    info = _obj(conn.get("pageInfo"), f"{what}: pageInfo")
    has_next = info.get("hasNextPage")
    if not isinstance(has_next, bool):
        raise CaptureError(f"{what} has no usable hasNextPage")
    entries = [_obj(n, f"{what}: a node") for n in nodes]
    return entries, (_str(info, "endCursor", what) if has_next else None)


def _whole(node: dict[str, Any], key: str, what: str) -> list[dict[str, Any]]:
    """The nodes of *node*'s *key* connection; a list longer than one read takes is refused."""
    entries, more = _page(_obj(node.get(key), f"{what}: {key}"), f"{what}: {key}")
    if more is not None:
        raise CaptureError(f"{what} has more {key} than one read takes; it is not read in part")
    return entries


def _read_all[T](
    cp: Checkpoint | None,
    key: str,
    gql: GraphQL,
    query: str,
    connection: Callable[[object], dict[str, Any]],
    what: str,
    parse: Callable[[dict[str, Any]], T],
    encode: Callable[[T], Any],
    decode: Callable[[Any], T],
    **variables: str,
) -> list[T]:
    """Every item of one paged connection, resumed from *cp*'s section *key* if it has one.

    Each page is parsed as it is read, and its items and the next cursor are recorded
    in *cp* before the next page is asked for, so a cut-short read resumes at the
    first page it did not finish. A section saved as done is returned without a read.
    """
    found: list[T] = []
    after: str | None = None
    saved = None if cp is None else cp.section(key)
    if cp is not None and saved is not None:
        try:
            found = [decode(item) for item in saved["items"]]
        except (KeyError, TypeError, ValueError) as exc:
            msg = f"{cp.path} holds an unreadable {key}; delete it to start again"
            raise CheckpointError(msg) from exc
        if saved["done"]:
            return found
        after = saved["after"]
    while True:
        args = dict(variables)
        if after is not None:
            args["after"] = after
        entries, after = _page(connection(gql(query, **args)), what)
        page = [parse(entry) for entry in entries]
        found += page
        if cp is not None:
            cp.record(key, [encode(item) for item in page], after, done=after is None)
        if after is None:
            return found


def _want[V](value: object, kind: type[V]) -> V:
    """*value*, checked to be a *kind*; a bool is not an int here."""
    if isinstance(value, bool) or not isinstance(value, kind):
        msg = f"{value!r} is not a {kind.__name__}"
        raise TypeError(msg)
    return value


def _items(value: object) -> list[Any]:
    if not isinstance(value, list):
        msg = f"{value!r} is not a list"
        raise TypeError(msg)
    return value


def _author_from(raw: Any) -> _Author:
    if "author_id" not in raw:
        msg = "a checkpoint's author has no author_id; delete the checkpoint to start again"
        raise CheckpointError(msg)
    login, typename, author_id = raw["login"], raw["typename"], raw["author_id"]
    return _Author(
        None if login is None else _want(login, str),
        None if typename is None else _want(typename, str),
        None if author_id is None else _want(author_id, int),
    )


def _text_from(raw: Any) -> _Text:
    return _Text(_want(raw["item_id"], int), _author_from(raw["author"]), _want(raw["text"], str))


def _ref_from(raw: Any) -> _Ref:
    return _Ref(_want(raw["owner"], str), _want(raw["repo"], str), _want(raw["number"], int))


def _issue_from(raw: Any) -> _Issue:
    parent = raw["parent"]
    return _Issue(
        repo=_want(raw["repo"], str),
        number=_want(raw["number"], int),
        state=_want(raw["state"], str),
        labels=tuple(_want(n, str) for n in _items(raw["labels"])),
        body=_text_from(raw["body"]),
        parent=None if parent is None else _ref_from(parent),
        subs=tuple(_ref_from(r) for r in _items(raw["subs"])),
        blockers=tuple(_ref_from(r) for r in _items(raw["blockers"])),
        comments=tuple(_text_from(t) for t in _items(raw["comments"])),
    )


def _pull_from(raw: Any) -> _Pull:
    return _Pull(
        repo=_want(raw["repo"], str),
        number=_want(raw["number"], int),
        body=_text_from(raw["body"]),
        comments=tuple(_text_from(t) for t in _items(raw["comments"])),
        reviews=tuple(_text_from(t) for t in _items(raw["reviews"])),
        review_comments=tuple(_text_from(t) for t in _items(raw["review_comments"])),
    )


def _release_from(raw: Any) -> _Release:
    return _Release(_want(raw["repo"], str), _want(raw["tag"], str), _text_from(raw["note"]))


def _name_from(raw: Any) -> str:
    return _want(raw, str)


def _identity[V](value: V) -> V:
    return value


def _author(node: dict[str, Any], what: str) -> _Author:
    if "author" not in node:
        raise CaptureError(f"{what} has no author")
    actor = node["author"]
    if actor is None:
        return _Author(None, None, None)
    fields = _obj(actor, f"{what}'s author")
    author_id = None
    if "databaseId" in fields:
        author_id = _int(fields, "databaseId", f"{what}'s author")
    return _Author(_str(fields, "login", what), _str(fields, "__typename", what), author_id)


def _text(node: dict[str, Any], key: str, what: str) -> _Text:
    """The authored text *key* of *node*, with its GitHub id and author."""
    body = node.get(key)
    if body is not None and not isinstance(body, str):
        raise CaptureError(f"{what} has no usable {key}")
    return _Text(_int(node, "databaseId", what), _author(node, what), body or "")


def _ref(node: dict[str, Any], what: str) -> _Ref:
    repo = _obj(node.get("repository"), f"{what}: repository")
    owner = _obj(repo.get("owner"), f"{what}: owner")
    return _Ref(_str(owner, "login", what), _str(repo, "name", what), _int(node, "number", what))


def _rest_of(
    gql: GraphQL, node: dict[str, Any], key: str, what: str, query: str
) -> list[dict[str, Any]]:
    """The nodes of *node*'s *key* connection: its first page, then each further page.

    A further page is asked for with *query*, by the node's GitHub id, which is read
    only when a further page is needed.
    """
    entries, after = _page(_obj(node.get(key), f"{what}: {key}"), f"{what}: {key}")
    while after is not None:
        more = _path(gql(query, id=_str(node, "id", what), after=after), what, "node", key)
        page, after = _page(more, f"{what}: {key}")
        entries += page
    return entries


def _comments(gql: GraphQL, node: dict[str, Any], what: str) -> tuple[_Text, ...]:
    return tuple(
        _text(entry, "body", f"{what}'s comment")
        for entry in _rest_of(gql, node, "comments", what, _MORE_COMMENTS_QUERY)
    )


def _read_issue(gql: GraphQL, repo: str, node: dict[str, Any]) -> _Issue:
    number = _int(node, "number", f"an issue of {repo}")
    what = f"{repo}#{number}"
    state = _str(node, "state", what)
    parent = node.get("parent")
    return _Issue(
        repo=repo,
        number=number,
        state=state,
        labels=tuple(_str(n, "name", what) for n in _whole(node, "labels", what)),
        body=_text(node, "body", what),
        parent=None if parent is None else _ref(_obj(parent, f"{what}'s parent"), what),
        subs=tuple(_ref(n, what) for n in _whole(node, "subIssues", what)),
        blockers=tuple(_ref(n, what) for n in _whole(node, "blockedBy", what)),
        comments=_comments(gql, node, what),
    )


def _read_pull(gql: GraphQL, repo: str, node: dict[str, Any]) -> _Pull:
    number = _int(node, "number", f"a pull request of {repo}")
    what = f"{repo}#{number}"
    reviews = _rest_of(gql, node, "reviews", what, _MORE_REVIEWS_QUERY)
    review_comments: list[_Text] = []
    for review in reviews:
        review_comments += [
            _text(c, "body", f"{what}'s review comment")
            for c in _rest_of(gql, review, "comments", what, _MORE_REVIEW_COMMENTS_QUERY)
        ]
    return _Pull(
        repo=repo,
        number=number,
        body=_text(node, "body", what),
        comments=_comments(gql, node, what),
        reviews=tuple(_text(r, "body", f"{what}'s review") for r in reviews),
        review_comments=tuple(review_comments),
    )


def _rest_releases_by_id(repo: str, releases: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """The REST releases of *repo*, keyed by their ids (the GraphQL ``databaseId``)."""
    by_id: dict[int, dict[str, Any]] = {}
    for release in releases:
        by_id[_int(release, "id", f"a REST release of {repo}")] = release
    return by_id


def _release_author(
    graphql: _Author, item_id: int, rest: Callable[[], dict[int, dict[str, Any]]], what: str
) -> _Author:
    """A release's author: GraphQL's login with the account type and numeric id REST records.

    GraphQL does not give a release author's numeric id (its author selection is
    login and type only), so the id comes from REST. A release whose author GraphQL
    reports as null keeps that ghost author, and the REST listing is read only for a
    release with an author. Any disagreement between the two reads, or a REST type
    or id that is not usable, is refused.
    """
    if graphql.login is None:
        return graphql
    release = rest().get(item_id)
    if release is None:
        raise CaptureError(f"{what} has no REST release with id {item_id}")
    actor = release.get("author")
    if not isinstance(actor, dict):
        raise CaptureError(
            f"{what}'s REST release has no author, but GraphQL names {graphql.login!r}"
        )
    rest_login = actor.get("login")
    if not isinstance(rest_login, str) or bare_login(rest_login) != bare_login(graphql.login):
        raise CaptureError(
            f"{what}: REST names {rest_login!r} as the author, GraphQL names {graphql.login!r}"
        )
    rest_type = actor.get("type")
    if not isinstance(rest_type, str):
        raise CaptureError(f"{what}'s REST author {graphql.login!r} has no usable type")
    rest_id = _int(actor, "id", f"{what}'s REST author {graphql.login!r}")
    return _Author(graphql.login, rest_type, rest_id)


def _read_release(
    repo: str, node: dict[str, Any], rest: Callable[[], dict[int, dict[str, Any]]]
) -> _Release:
    tag = _str(node, "tagName", f"a release of {repo}")
    what = f"{repo}@{tag}"
    note = _text(node, "description", what)
    author = _release_author(note.author, note.item_id, rest, what)
    return _Release(repo, tag, replace(note, author=author))


def _read_repo(
    gql: GraphQL,
    rest_releases: RestReleases,
    org: str,
    repo: str,
    cp: Checkpoint | None,
) -> tuple[list[_Issue], list[_Pull], list[_Release]]:
    def under(key: str) -> Callable[[object], dict[str, Any]]:
        return lambda data: _path(data, f"{repo}", "repository", key)

    # The REST listing is read the first time a release with an author needs it, then kept.
    @functools.cache
    def rest() -> dict[int, dict[str, Any]]:
        return _rest_releases_by_id(repo, rest_releases(org, repo))

    issues = _read_all(
        cp,
        f"{repo}/issues",
        gql,
        _ISSUES_QUERY,
        under("issues"),
        f"{repo}'s issues",
        lambda node: _read_issue(gql, repo, node),
        dataclasses.asdict,
        _issue_from,
        org=org,
        repo=repo,
    )
    pulls = _read_all(
        cp,
        f"{repo}/pulls",
        gql,
        _PULLS_QUERY,
        under("pullRequests"),
        f"{repo}'s pull requests",
        lambda node: _read_pull(gql, repo, node),
        dataclasses.asdict,
        _pull_from,
        org=org,
        repo=repo,
    )
    releases = _read_all(
        cp,
        f"{repo}/releases",
        gql,
        _RELEASES_QUERY,
        under("releases"),
        f"{repo}'s releases",
        lambda node: _read_release(repo, node, rest),
        dataclasses.asdict,
        _release_from,
        org=org,
        repo=repo,
    )
    return issues, pulls, releases


def _repos(gql: GraphQL, org: str, cp: Checkpoint | None) -> list[str]:
    names = _read_all(
        cp,
        "repos",
        gql,
        _REPOS_QUERY,
        lambda data: _path(data, f"the org {org}", "organization", "repositories"),
        f"the repos of {org}",
        lambda node: _str(node, "name", f"a repo of {org}"),
        _identity,
        _name_from,
        org=org,
    )
    return sorted(names)


# --- building the graph ------------------------------------------------------


def _name(org: str, ref: _Ref) -> str:
    local = ref.owner.lower() == org.lower()
    return f"{ref.repo}#{ref.number}" if local else f"{ref.owner}/{ref.repo}#{ref.number}"


def _local(ref: str) -> bool:
    return "/" not in ref


def _is_outside(author: _Author, accounts: Accounts) -> bool:
    if author.login is None:
        return True
    return not is_fleet(author.login, author.typename, accounts)


def _author_name(author: _Author) -> str:
    return _GHOST if author.login is None else bare_login(author.login)


def _authored(
    issues: list[_Issue], pulls: list[_Pull], releases: list[_Release]
) -> Iterator[tuple[str, str, _Text]]:
    """Every item of authored text the importer brings, as its kind, its ref and the text."""
    for issue in issues:
        ref = f"{issue.repo}#{issue.number}"
        yield "issue-body", ref, issue.body
        for comment in issue.comments:
            yield "comment", ref, comment
    for pull in pulls:
        ref = f"{pull.repo}#{pull.number}"
        yield "pr-body", ref, pull.body
        for kind, texts in (
            ("comment", pull.comments),
            ("review", pull.reviews),
            ("review-comment", pull.review_comments),
        ):
            for text in texts:
                yield kind, ref, text
    for release in releases:
        yield "release-note", f"{release.repo}@{release.tag}", release.note


def _outside_items(
    accounts: Accounts,
    issues: list[_Issue],
    pulls: list[_Pull],
    releases: list[_Release],
) -> list[OutsideItem]:
    found = [
        OutsideItem(kind, ref, item.item_id, _author_name(item.author))
        for kind, ref, item in _authored(issues, pulls, releases)
        if item.text.strip() and _is_outside(item.author, accounts)
    ]
    return sorted(set(found), key=lambda i: (i.kind, i.ref, i.item_id, i.author))


def _fleet_item(accounts: Accounts, kind: str, ref: str, item: _Text) -> FleetItem:
    """The fleet item for *item*, a fleet account's text: its login and GitHub numeric ID."""
    login = _author_name(item.author)
    author_id = item.author.author_id
    where = f"{ref}'s {kind} {item.item_id}"
    if author_id is None:
        raise CaptureError(f"{where} is by the fleet account {login!r}, which has no GitHub id")
    expected = accounts.github_ids.get(login)
    if expected is not None and expected != author_id:
        raise CaptureError(
            f"the accounts file gives {login!r} GitHub id {expected}, "
            f"but {where} is by id {author_id}"
        )
    return FleetItem(kind, ref, item.item_id, login, author_id)


def _fleet_items(
    accounts: Accounts,
    issues: list[_Issue],
    pulls: list[_Pull],
    releases: list[_Release],
) -> list[FleetItem]:
    found = [
        _fleet_item(accounts, kind, ref, item)
        for kind, ref, item in _authored(issues, pulls, releases)
        if item.text.strip() and not _is_outside(item.author, accounts)
    ]
    return sorted(
        set(found),
        key=lambda i: (i.kind, i.ref, i.item_id, i.author, i.author_id),
    )


def _heads(org: str, by_ref: dict[str, _Issue]) -> dict[str, str]:
    """Each continuation's chain head: up the native parents, else its ``Continues:`` line."""
    continuations = {r for r, i in by_ref.items() if _CONTINUATION_LABEL in i.labels}
    heads: dict[str, str] = {}
    for start in sorted(continuations):
        seen = [start]
        current = start
        while current in continuations:
            issue = by_ref[current]
            if issue.parent is not None:
                current = _name(org, issue.parent)
            else:
                named = epic_chain.parse_continues(issue.body.text)
                if named is None:
                    raise CaptureError(
                        f"{current} is a continuation with no native parent and no Continues: line"
                    )
                current = _name(org, _Ref(named.owner, named.repo, named.number))
            if current in seen:
                raise CaptureError(f"the chain of {start} loops through {current}")
            seen.append(current)
        if current not in by_ref:
            raise CaptureError(f"the chain of {start} ends at {current}, which is not an issue")
        heads[start] = current
    return heads


def _lines(pattern: re.Pattern[str], body: str, org: str) -> list[str]:
    return [
        _name(org, _Ref(m.group(1), m.group(2), int(m.group(3)))) for m in pattern.finditer(body)
    ]


class _Builder:
    def __init__(
        self, org: str, accounts: Accounts, issues: list[_Issue], pulls: list[_Pull]
    ) -> None:
        self.org = org
        self.accounts = accounts
        self.by_ref = {f"{i.repo}#{i.number}": i for i in issues}
        self.pull_refs = {f"{p.repo}#{p.number}" for p in pulls}
        self.heads = _heads(org, self.by_ref)
        self.edges: dict[tuple[str, str, str, str], Edge] = {}
        self.problems: set[Problem] = set()

    def problem(self, kind: str, *refs: str) -> None:
        self.problems.add(Problem(kind, tuple(sorted(set(refs)))))

    def add(
        self,
        kind: EdgeKind,
        dependent: str,
        blocker: str,
        source: EdgeSource,
        *,
        outside: bool = False,
    ) -> None:
        replay = _local(dependent) and _local(blocker)
        if not replay:
            for end in (dependent, blocker):
                if _local(end) and self.by_ref[end].state == "OPEN":
                    self.problem("cross-org-open", dependent, blocker)
        self.edges[(dependent, blocker, kind, source)] = Edge(
            kind, dependent, blocker, source, replay=replay, outside=outside
        )

    def labels(self, ref: str) -> frozenset[str]:
        return frozenset(self.by_ref[ref].labels)

    def read(self) -> None:
        for ref, issue in sorted(self.by_ref.items()):
            self.sub_issues(ref, issue)
            self.native_parent(ref, issue)
            self.body_links(ref, issue)
            for blocker in issue.blockers:
                self.ordering(ref, _name(self.org, blocker), "native-blocked-by")

    def sub_issues(self, ref: str, issue: _Issue) -> None:
        under_epic = bool(_EPIC_LABELS & set(issue.labels))
        for sub in issue.subs:
            child = _name(self.org, sub)
            if child in self.heads:
                continue  # a continuation is recorded in continuations, not as a task
            if not under_epic:
                self.problem("sub-issue-under-non-epic", ref, child)
            self.add("membership", self.heads.get(ref, ref), child, "sub-issue")

    def native_parent(self, ref: str, issue: _Issue) -> None:
        """A parent in another org lists this issue only on its own side, so it is read here."""
        if issue.parent is None or ref in self.heads:
            return
        parent = _name(self.org, issue.parent)
        if not _local(parent):
            self.add("membership", parent, ref, "sub-issue")

    def body_links(self, ref: str, issue: _Issue) -> None:
        body = issue.body.text
        outside = _is_outside(issue.body.author, self.accounts)
        for blocker in _lines(_BLOCKED_BY_RE, body, self.org):
            if blocker in self.pull_refs:
                self.problem("blocked-by-names-pr", ref, blocker)
            self.ordering(ref, blocker, "blocked-by-line", outside=outside)
        parents = _lines(_PARENT_RE, body, self.org)
        native = None if issue.parent is None else _name(self.org, issue.parent)
        accepted = {native, self.heads.get(native or "", native)}
        for parent in parents:
            if parent not in accepted:
                self.problem("body-only-parent", ref, parent)

    def ordering(
        self, dependent: str, blocker: str, source: EdgeSource, *, outside: bool = False
    ) -> None:
        if self.labels(dependent) & _EPIC_LABELS:
            self.problem("blocked-by-on-epic", dependent, blocker)
        self.add("ordering", dependent, blocker, source, outside=outside)

    def reversed_pairs(self) -> None:
        pairs = {(e.dependent, e.blocker) for e in self.edges.values() if e.replay}
        for dependent, blocker in pairs:
            if dependent == blocker or (blocker, dependent) in pairs:
                self.problem("reverse-edge", dependent, blocker)

    def facts(self) -> dict[str, IssueFacts]:
        wanted: set[str] = set()
        for edge in self.edges.values():
            wanted |= {edge.dependent, edge.blocker}
        for continuation, head in self.heads.items():
            wanted |= {continuation, head}
        return {
            ref: IssueFacts(self.by_ref[ref].state, tuple(sorted(self.by_ref[ref].labels)))
            for ref in sorted(wanted)
            if ref in self.by_ref
        }


def _build(
    org: str,
    accounts: Accounts,
    issues: list[_Issue],
    pulls: list[_Pull],
    releases: list[_Release],
    captured_at: str,
) -> CaptureResult:
    builder = _Builder(org, accounts, issues, pulls)
    builder.read()
    builder.reversed_pairs()
    graph = LinkGraph(
        org=org,
        captured_at=captured_at,
        issues=builder.facts(),
        edges=sorted(
            builder.edges.values(), key=lambda e: (e.dependent, e.blocker, e.kind, e.source)
        ),
        continuations=dict(sorted(builder.heads.items())),
        outside_items=_outside_items(accounts, issues, pulls, releases),
        fleet_items=_fleet_items(accounts, issues, pulls, releases),
    )
    problems = sorted(builder.problems, key=lambda p: (p.kind, p.refs))
    return CaptureResult(graph, problems)


def _rest_releases(org: str, repo: str) -> list[dict[str, Any]]:
    """The REST release listing of *org*/*repo*: each release's id and author's login, type and id."""
    return github.json_objects(
        github.read_json_paginated(f"repos/{org}/{repo}/releases", jq=_REST_RELEASES_JQ)
    )


def capture(
    org: str,
    accounts: Accounts,
    *,
    graphql: GraphQL | None = None,
    rest_releases: RestReleases | None = None,
    captured_at: str | None = None,
    checkpoint: Checkpoint | None = None,
) -> CaptureResult:
    """Read *org* from GitHub: its link graph, and every problem that blocks writing it.

    *graphql* defaults to the GitHub client's; *rest_releases*, which reads a repo's
    REST release listing for the account types of release authors, to the GitHub
    client's; *captured_at* to now, in UTC. With a *checkpoint* the read is resumed
    from what it saved and saves each page as it is read; once the read is finished
    the checkpoint is discarded.

    Raises:
        CaptureError: GitHub's answer is not shaped as expected, holds a list
            longer than one read takes, or its GraphQL and REST reads of a release
            disagree.
        CheckpointError: the checkpoint holds an item this version cannot read.
    """
    gql: GraphQL = graphql or github.graphql
    read_rest: RestReleases = rest_releases or _rest_releases
    if checkpoint is not None and checkpoint.resumed:
        log.info("resuming from %s", checkpoint.path)
    issues: list[_Issue] = []
    pulls: list[_Pull] = []
    releases: list[_Release] = []
    for repo in _repos(gql, org, checkpoint):
        found = _read_repo(gql, read_rest, org, repo, checkpoint)
        issues += found[0]
        pulls += found[1]
        releases += found[2]
    stamp = captured_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    if checkpoint is not None:
        checkpoint.discard()
    return _build(org, accounts, issues, pulls, releases, stamp)
