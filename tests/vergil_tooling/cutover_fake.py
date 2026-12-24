"""A fake GitHub for the cutover tests: an org's repos answered as GraphQL responses.

``FakeOrg`` is a ``GraphQL`` callable. It renders the issues, pull requests and
releases added to it in the shape the Capture queries ask for, a few nodes a page
so that every cursor loop is walked. ``overflow`` names connections to report as
longer than one read takes. ``rest_releases`` answers the REST release listing
of a repo, shaped as the default reader returns it; a release's REST author type
is its GraphQL typename unless the test gives a ``rest_type``, and its REST author
id is :func:`stable_id` of its login.

An actor is ``(login, typename)``, ``(login, typename, id)`` or ``None`` for a
deleted account. A User or a Bot answers its ``databaseId``: the given id, or
:func:`stable_id` of its login when none is given. An id of ``None`` leaves the
``databaseId`` out, as GitHub does for a fleet author with no numeric id. A
release's author is answered with its login and typename only, as the releases
query asks for it; its numeric id comes from the REST listing.
"""

from __future__ import annotations

from typing import Any

FLEET = ("wphillipmoore", "User")
OUTSIDER = ("mallory", "User")

type Actor = tuple[str, str] | tuple[str, str, int | None] | None


def stable_id(login: str) -> int:
    """A numeric GitHub id for *login*, the same on every run and for every test."""
    return 1000 + sum((i + 1) * ord(c) for i, c in enumerate(login))


def ref_node(ref: str, org: str) -> dict[str, Any]:
    """The ``{number repository}`` node of ``repo#N`` or ``owner/repo#N``."""
    repo_part, _, number = ref.partition("#")
    owner, _, repo = repo_part.rpartition("/")
    return {
        "number": int(number),
        "repository": {"name": repo, "owner": {"login": owner or org}},
    }


def author(actor: Actor) -> dict[str, Any] | None:
    if actor is None:
        return None
    login, typename, *given = actor
    node: dict[str, Any] = {"login": login, "__typename": typename}
    if typename in ("User", "Bot"):
        database_id = given[0] if given else stable_id(login)
        if database_id is not None:
            node["databaseId"] = database_id
    return node


def release_author(actor: Actor) -> dict[str, Any] | None:
    """A release's author as the releases query asks for it: its login and typename only."""
    node = author(actor)
    return None if node is None else {"login": node["login"], "__typename": node["__typename"]}


class FakeOrg:
    def __init__(self, org: str = "org", *, page_size: int = 2) -> None:
        self.org = org
        self.page_size = page_size
        self.repos: dict[str, dict[str, list[dict[str, Any]]]] = {}
        self.overflow: set[str] = set()
        self.calls: list[str] = []
        self.rest_types: dict[int, str] = {}

    def _repo(self, repo: str) -> dict[str, list[dict[str, Any]]]:
        return self.repos.setdefault(repo, {"issues": [], "pulls": [], "releases": []})

    @staticmethod
    def _comments(comments: list[tuple[Actor, str]], base: int) -> list[dict[str, Any]]:
        """Comments with ids derived from *base*, so ids do not depend on insertion order."""
        return [
            {"databaseId": base + i, "author": author(a), "body": text}
            for i, (a, text) in enumerate(comments)
        ]

    def issue(
        self,
        repo: str,
        number: int,
        *,
        state: str = "OPEN",
        labels: tuple[str, ...] = (),
        by: Actor = FLEET,
        body: str = "",
        parent: str | None = None,
        subs: tuple[str, ...] = (),
        blockers: tuple[str, ...] = (),
        comments: list[tuple[Actor, str]] | None = None,
    ) -> None:
        self._repo(repo)["issues"].append(
            {
                "id": f"I_{repo}_{number}",
                "databaseId": number * 1000,
                "number": number,
                "state": state,
                "body": body,
                "author": author(by),
                "labels": [{"name": n} for n in labels],
                "parent": None if parent is None else ref_node(parent, self.org),
                "subs": [ref_node(s, self.org) for s in subs],
                "blockers": [ref_node(b, self.org) for b in blockers],
                "comments": self._comments(comments or [], number * 1000 + 1),
            }
        )

    def pull(
        self,
        repo: str,
        number: int,
        *,
        by: Actor = FLEET,
        body: str = "",
        comments: list[tuple[Actor, str]] | None = None,
        reviews: list[tuple[Actor, str, list[tuple[Actor, str]]]] | None = None,
    ) -> None:
        self._repo(repo)["pulls"].append(
            {
                "id": f"PR_{repo}_{number}",
                "databaseId": 500_000 + number * 1000,
                "number": number,
                "body": body,
                "author": author(by),
                "comments": self._comments(comments or [], 500_001 + number * 1000),
                "reviews": [
                    {
                        "id": f"RV_{repo}_{number}_{i}",
                        "databaseId": 600_000 + number * 1000 + i,
                        "author": author(a),
                        "body": text,
                        "comments": self._comments(inline, 700_000 + number * 1000 + i * 10),
                    }
                    for i, (a, text, inline) in enumerate(reviews or [])
                ],
            }
        )

    def release(
        self,
        repo: str,
        tag: str,
        *,
        by: Actor = FLEET,
        note: str = "",
        rest_type: str | None = None,
    ) -> None:
        """A release; *rest_type*, when given, is the account type the REST listing reports.

        GraphQL types a release's author as ``User`` even for a bot, so a test of a
        bot's release gives ``by=(login, "User")`` and ``rest_type="Bot"``.
        """
        database_id = 900_000 + sum(map(ord, tag))
        self._repo(repo)["releases"].append(
            {
                "databaseId": database_id,
                "tagName": tag,
                "author": release_author(by),
                "description": note,
            }
        )
        if rest_type is not None:
            self.rest_types[database_id] = rest_type

    def rest_releases(self, org: str, repo: str) -> list[dict[str, Any]]:
        """The REST release listing of *repo*, shaped as the default reader returns it."""
        return [
            {"id": r["databaseId"], "author": self._rest_author(r)}
            for r in self._repo(repo)["releases"]
        ]

    def _rest_author(self, release: dict[str, Any]) -> dict[str, str] | None:
        actor = release["author"]
        if actor is None:
            return None
        found = self.rest_types.get(release["databaseId"], actor["__typename"])
        return {"login": actor["login"], "type": found, "id": stable_id(actor["login"])}

    # --- the GraphQL answers -------------------------------------------------

    def _conn(self, nodes: list[Any], after: str | None) -> dict[str, Any]:
        start = int(after) if after is not None else 0
        end = start + self.page_size
        more = end < len(nodes)
        return {
            "nodes": nodes[start:end],
            "pageInfo": {"hasNextPage": more, "endCursor": str(end) if more else None},
        }

    def _whole(self, nodes: list[Any], name: str) -> dict[str, Any]:
        more = name in self.overflow
        return {
            "nodes": nodes,
            "pageInfo": {"hasNextPage": more, "endCursor": "x" if more else None},
        }

    def _comment_conn(self, comments: list[dict[str, Any]], after: str | None) -> dict[str, Any]:
        return self._conn(comments, after)

    def _issue_node(self, issue: dict[str, Any]) -> dict[str, Any]:
        return {
            **{k: issue[k] for k in ("id", "databaseId", "number", "state", "body", "author")},
            "labels": self._whole(issue["labels"], "labels"),
            "parent": issue["parent"],
            "subIssues": self._whole(issue["subs"], "subIssues"),
            "blockedBy": self._whole(issue["blockers"], "blockedBy"),
            "comments": self._comment_conn(issue["comments"], None),
        }

    def _review_node(self, review: dict[str, Any]) -> dict[str, Any]:
        """A review with its first page of comments, as the pull request query reads it."""
        return {**review, "comments": self._conn(review["comments"], None)}

    def _pull_node(self, pull: dict[str, Any]) -> dict[str, Any]:
        reviews = [self._review_node(r) for r in pull["reviews"]]
        return {
            **{k: pull[k] for k in ("id", "databaseId", "number", "body", "author")},
            "comments": self._comment_conn(pull["comments"], None),
            "reviews": self._conn(reviews, None),
        }

    def __call__(self, query: str, **variables: Any) -> dict[str, object]:
        name = query.split("(")[0].split()[-1]
        self.calls.append(name)
        after = variables.get("after")
        if name == "CutoverRepos":
            repos = [{"name": n} for n in sorted(self.repos)]
            return {"organization": {"repositories": self._conn(repos, after)}}
        if name == "CutoverMoreComments":
            return self._more_comments(variables["id"], after)
        if name == "CutoverMoreReviews":
            return self._more_reviews(variables["id"], after)
        if name == "CutoverMoreReviewComments":
            return self._more_review_comments(variables["id"], after)
        repo = self.repos[variables["repo"]]
        if name == "CutoverIssues":
            nodes = [self._issue_node(i) for i in repo["issues"]]
            return {"repository": {"issues": self._conn(nodes, after)}}
        if name == "CutoverPulls":
            nodes = [self._pull_node(p) for p in repo["pulls"]]
            return {"repository": {"pullRequests": self._conn(nodes, after)}}
        assert name == "CutoverReleases", name
        return {"repository": {"releases": self._conn(repo["releases"], after)}}

    def _more_comments(self, node_id: str, after: str | None) -> dict[str, object]:
        for repo in self.repos.values():
            for node in repo["issues"] + repo["pulls"]:
                if node["id"] == node_id:
                    return {"node": {"comments": self._conn(node["comments"], after)}}
        return {"node": None}

    def _pulls(self) -> list[dict[str, Any]]:
        return [pull for repo in self.repos.values() for pull in repo["pulls"]]

    def _more_reviews(self, node_id: str, after: str | None) -> dict[str, object]:
        for pull in self._pulls():
            if pull["id"] == node_id:
                reviews = [self._review_node(r) for r in pull["reviews"]]
                return {"node": {"reviews": self._conn(reviews, after)}}
        return {"node": None}

    def _more_review_comments(self, node_id: str, after: str | None) -> dict[str, object]:
        for pull in self._pulls():
            for review in pull["reviews"]:
                if review["id"] == node_id:
                    return {"node": {"comments": self._conn(review["comments"], after)}}
        return {"node": None}
