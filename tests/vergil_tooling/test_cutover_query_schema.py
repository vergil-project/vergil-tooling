"""Tests that Capture's GraphQL queries are valid for GitHub's schema (#6013).

GitHub refuses a whole query that selects a field its type does not have, or that
spreads a fragment on a type it cannot be spread inside (``Fragment on Bot can't be
spread inside User``). The fake GraphQL in ``cutover_fake`` answers any query, so
these tests check the query text itself.

``SCHEMA`` pins the slice of GitHub's public schema Capture's queries use: each
type's fields and each field's return type, as GitHub's public schema has them.
``POSSIBLE`` pins which types an interface or union can be spread as: ``Actor``
and ``Node`` lists the implementers the slice names. A name in neither ``SCHEMA``
nor ``SCALARS`` is not pinned, so a field returning it is a leaf.
"""

from __future__ import annotations

import re

import pytest

from vergil_tooling.lib.cutover import capture

SCALARS = frozenset({"Boolean", "ID", "Int", "IssueState", "String"})

# Every field a Capture query selects, with its return type; ``__typename`` is on every type.
SCHEMA: dict[str, dict[str, str]] = {
    "Query": {"organization": "Organization", "repository": "Repository", "node": "Node"},
    "RepositoryConnection": {"nodes": "Repository", "pageInfo": "PageInfo"},
    "PageInfo": {"hasNextPage": "Boolean", "endCursor": "String"},
    "Repository": {
        "name": "String",
        "owner": "RepositoryOwner",
        "issues": "IssueConnection",
        "pullRequests": "PullRequestConnection",
        "releases": "ReleaseConnection",
    },
    "RepositoryOwner": {"login": "String"},
    "IssueConnection": {"nodes": "Issue", "pageInfo": "PageInfo"},
    "Issue": {
        "id": "ID",
        "databaseId": "Int",
        "number": "Int",
        "state": "IssueState",
        "body": "String",
        "author": "Actor",
        "repository": "Repository",
        "labels": "LabelConnection",
        "parent": "Issue",
        "subIssues": "IssueConnection",
        "blockedBy": "IssueConnection",
        "comments": "IssueCommentConnection",
    },
    "LabelConnection": {"nodes": "Label", "pageInfo": "PageInfo"},
    "Label": {"name": "String"},
    "IssueCommentConnection": {"nodes": "IssueComment", "pageInfo": "PageInfo"},
    "IssueComment": {"databaseId": "Int", "author": "Actor", "body": "String"},
    "PullRequestConnection": {"nodes": "PullRequest", "pageInfo": "PageInfo"},
    "PullRequest": {
        "id": "ID",
        "databaseId": "Int",
        "number": "Int",
        "body": "String",
        "author": "Actor",
        "comments": "IssueCommentConnection",
        "reviews": "PullRequestReviewConnection",
    },
    "PullRequestReviewConnection": {"nodes": "PullRequestReview", "pageInfo": "PageInfo"},
    "PullRequestReview": {
        "id": "ID",
        "databaseId": "Int",
        "body": "String",
        "author": "Actor",
        "comments": "PullRequestReviewCommentConnection",
    },
    "PullRequestReviewCommentConnection": {
        "nodes": "PullRequestReviewComment",
        "pageInfo": "PageInfo",
    },
    "PullRequestReviewComment": {"databaseId": "Int", "author": "Actor", "body": "String"},
    "ReleaseConnection": {"nodes": "Release", "pageInfo": "PageInfo"},
    "Release": {
        "databaseId": "Int",
        "tagName": "String",
        "description": "String",
        "author": "User",
    },
    "Actor": {"login": "String"},
    "User": {"login": "String", "databaseId": "Int"},
    "Bot": {"login": "String", "databaseId": "Int"},
    "EnterpriseUserAccount": {"login": "String"},
    "Mannequin": {"login": "String"},
    "Organization": {"login": "String", "repositories": "RepositoryConnection"},
    "Node": {"id": "ID"},
}

POSSIBLE: dict[str, frozenset[str]] = {
    "Actor": frozenset({"Bot", "EnterpriseUserAccount", "Mannequin", "Organization", "User"}),
    "Node": frozenset({"Issue", "PullRequest", "PullRequestReview"}),
}

# The queries Capture is known to send; the module-level ``*_QUERY`` constants must include them.
KNOWN_QUERIES = frozenset(
    {
        "_REPOS_QUERY",
        "_ISSUES_QUERY",
        "_PULLS_QUERY",
        "_RELEASES_QUERY",
        "_MORE_COMMENTS_QUERY",
        "_MORE_REVIEWS_QUERY",
        "_MORE_REVIEW_COMMENTS_QUERY",
    }
)

# The releases query as it was before #6013: a ``... on Bot`` spread inside a User.
OLD_AUTHOR = "author { login __typename ... on User { databaseId } ... on Bot { databaseId } }"

_TOKEN = re.compile(r"\.\.\.|\$?\w+|[^\s,]")


class QueryError(Exception):
    """A query GitHub would refuse for the pinned schema."""


def _field_type(parent: str, name: str) -> str:
    if name == "__typename":
        return "String"
    fields = SCHEMA[parent]
    if name not in fields:
        raise QueryError(f"{name} is not a field of {parent}")
    return fields[name]


class _Walker:
    """A walk over one query's selection sets, checking each field and fragment as it goes."""

    def __init__(self, text: str) -> None:
        self.tokens: list[str] = _TOKEN.findall(text)
        self.pos = 0

    def _peek(self) -> str:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else ""

    def _next(self) -> str:
        if self.pos >= len(self.tokens):
            raise QueryError("the query ends early")
        self.pos += 1
        return self.tokens[self.pos - 1]

    def _expect(self, token: str) -> None:
        got = self._next()
        if got != token:
            raise QueryError(f"expected {token!r}, found {got!r}")

    def selection_set(self, parent: str) -> None:
        self._expect("{")
        while self._peek() != "}":
            if self._peek() == "...":
                self._fragment(parent)
            else:
                self._field(parent)
        self._expect("}")

    def _fragment(self, parent: str) -> None:
        self._expect("...")
        self._expect("on")
        on = self._next()
        if on != parent and on not in POSSIBLE.get(parent, frozenset()):
            raise QueryError(f"Fragment on {on} can't be spread inside {parent}")
        self.selection_set(on)

    def _field(self, parent: str) -> None:
        name = self._next()
        child = _field_type(parent, name)
        if self._peek() == "(":
            self._skip_arguments()
        if child in SCHEMA:
            if self._peek() != "{":
                raise QueryError(f"{name} of {parent} needs subfields")
            self.selection_set(child)
        elif self._peek() == "{":
            raise QueryError(f"{name} of {parent} is a leaf and selects no subfields")

    def _skip_arguments(self) -> None:
        depth = 0
        while True:
            token = self._next()
            depth += {"(": 1, ")": -1}.get(token, 0)
            if depth == 0:
                return


def check(query: str) -> None:
    """Raise :class:`QueryError` if GitHub would refuse *query* for the pinned schema."""
    walker = _Walker(query[query.index("{") :])  # the operation header holds only variables
    walker.selection_set("Query")
    if walker.pos != len(walker.tokens):
        raise QueryError(f"text after the query: {walker.tokens[walker.pos]!r}")


def _capture_queries() -> dict[str, str]:
    return {name: text for name, text in vars(capture).items() if name.endswith("_QUERY")}


QUERIES = _capture_queries()


def test_the_known_capture_queries_are_all_found() -> None:
    assert set(QUERIES) >= KNOWN_QUERIES


@pytest.mark.parametrize("name", sorted(QUERIES))
def test_every_capture_query_is_valid_for_the_schema(name: str) -> None:
    check(QUERIES[name])


def test_the_pinned_schema_names_only_types_it_pins() -> None:
    named = {t for fields in SCHEMA.values() for t in fields.values()}
    named |= {t for members in POSSIBLE.values() for t in members}
    assert named <= set(SCHEMA) | SCALARS


def test_the_old_releases_query_is_refused_for_a_bot_spread_inside_user() -> None:
    old = capture._RELEASES_QUERY.replace(capture._RELEASE_AUTHOR, OLD_AUTHOR)
    assert OLD_AUTHOR in old
    with pytest.raises(QueryError, match="Fragment on Bot can't be spread inside User"):
        check(old)


def test_a_field_not_on_its_type_is_refused() -> None:
    with pytest.raises(QueryError, match="nope is not a field of Release"):
        check("{ repository(owner: $o, name: $r) { releases(first: 1) { nodes { nope } } } }")


def test_a_database_id_on_the_actor_interface_is_refused() -> None:
    # GitHub gives the numeric id on User and Bot, not on Actor itself.
    with pytest.raises(QueryError, match="databaseId is not a field of Actor"):
        check("{ node(id: $i) { ... on Issue { author { databaseId } } } }")


def test_a_spread_on_a_possible_type_is_accepted() -> None:
    check("{ node(id: $i) { ... on Issue { number } } }")
    check("{ node(id: $i) { ... on Issue { author { ... on Mannequin { login } } } } }")
    check("{ organization(login: $o) { repositories { nodes { ... on Repository { name } } } } }")


def test_a_spread_on_a_type_that_is_not_possible_is_refused() -> None:
    with pytest.raises(QueryError, match="Fragment on Issue can't be spread inside Repository"):
        check("{ organization(login: $o) { repositories { nodes { ... on Issue { number } } } } }")


def test_a_composite_field_without_subfields_is_refused() -> None:
    with pytest.raises(QueryError, match="repositories of Organization needs subfields"):
        check("{ organization(login: $o) { repositories } }")


def test_a_leaf_field_with_subfields_is_refused() -> None:
    query = "{ organization(login: $o) { repositories { nodes { name { id } } } } }"
    with pytest.raises(QueryError, match="name of Repository is a leaf"):
        check(query)


def test_text_after_the_query_is_refused() -> None:
    with pytest.raises(QueryError, match="text after the query"):
        check("{ organization(login: $o) { repositories { nodes { name } } } } stray")


def test_a_query_that_ends_early_is_refused() -> None:
    with pytest.raises(QueryError, match="ends early"):
        check("{ organization(login: $o) { repositories { nodes { name }")


def test_a_fragment_selection_without_its_braces_is_refused() -> None:
    with pytest.raises(QueryError, match=r"expected '\{', found 'number'"):
        check("{ node(id: $i) { ... on Issue number } }")


def test_a_fragment_without_on_is_refused() -> None:
    with pytest.raises(QueryError, match="expected 'on', found 'Issue'"):
        check("{ node(id: $i) { ... Issue { number } } }")
