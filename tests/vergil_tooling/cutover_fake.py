"""A fake GitHub for the cutover tests: an org's repos answered as GraphQL responses.

``FakeOrg`` is a ``GraphQL`` callable. It renders the issues, pull requests and
releases added to it in the shape the Capture queries ask for, a few nodes a page
so that every cursor loop is walked. ``overflow`` names connections to report as
longer than one read takes.
"""

from __future__ import annotations

from typing import Any

FLEET = ("wphillipmoore", "User")
OUTSIDER = ("mallory", "User")

type Actor = tuple[str, str] | None


def ref_node(ref: str, org: str) -> dict[str, Any]:
    """The ``{number repository}`` node of ``repo#N`` or ``owner/repo#N``."""
    repo_part, _, number = ref.partition("#")
    owner, _, repo = repo_part.rpartition("/")
    return {
        "number": int(number),
        "repository": {"name": repo, "owner": {"login": owner or org}},
    }


def author(actor: Actor) -> dict[str, Any] | None:
    return None if actor is None else {"login": actor[0], "__typename": actor[1]}


class FakeOrg:
    def __init__(self, org: str = "org", *, page_size: int = 2) -> None:
        self.org = org
        self.page_size = page_size
        self.repos: dict[str, dict[str, list[dict[str, Any]]]] = {}
        self.overflow: set[str] = set()
        self.calls: list[str] = []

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
                        "databaseId": 600_000 + number * 1000 + i,
                        "author": author(a),
                        "body": text,
                        "comments": self._comments(inline, 700_000 + number * 1000 + i * 10),
                    }
                    for i, (a, text, inline) in enumerate(reviews or [])
                ],
            }
        )

    def release(self, repo: str, tag: str, *, by: Actor = FLEET, note: str = "") -> None:
        self._repo(repo)["releases"].append(
            {
                "databaseId": 900_000 + sum(map(ord, tag)),
                "tagName": tag,
                "author": author(by),
                "description": note,
            }
        )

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

    def _pull_node(self, pull: dict[str, Any]) -> dict[str, Any]:
        reviews = [
            {**r, "comments": self._whole(r["comments"], "reviewComments")} for r in pull["reviews"]
        ]
        return {
            **{k: pull[k] for k in ("id", "databaseId", "number", "body", "author")},
            "comments": self._comment_conn(pull["comments"], None),
            "reviews": self._whole(reviews, "reviews"),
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
