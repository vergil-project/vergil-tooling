"""Shared fakes for a task's report-ready relay and open PRs, for the reported and audit tests.

The relay is a real ref on a local bare origin (see :func:`repo_owner_stubs.make_origins`),
written through the ref-store transport. GitHub's answers are one GraphQL router,
installed by :func:`install_github`: the commit-author query the trust layer reads,
answered from :class:`GitHubAnswers` by commit sha, and the open-PR query, answered
per repo as a list of pages. The trusted authors are the test set of
:mod:`trust_stubs`.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from tests.vergil_tooling import trust_stubs
from vergil_tooling.lib import develop_clone, github, trust
from vergil_tooling.lib.pr_workflow import reported
from vergil_tooling.lib.ref_store import transport

if TYPE_CHECKING:
    import pytest

HUMAN = trust_stubs.HUMAN
OUTSIDER = trust_stubs.OUTSIDER
AUTHORS = trust_stubs.AUTHORS
#: The relay's payload file, and the message its commit carries.
PAYLOAD = "pr-workflow.json"
_MESSAGE = "vergil: pr-workflow relay"


class GitHubAnswers:
    """What the router answers.

    ``author`` is the commit author of every commit whose sha is not in ``by_oid``.
    ``prs`` maps ``owner/repo`` to its open PRs, a list of pages (each a list of PR
    nodes; a page that is not a list is passed through as it is). ``error``, when
    set, is raised by every open-PR read. ``no_cursor`` drops the cursor of a page
    that has a next page.
    """

    def __init__(self) -> None:
        self.author: dict[str, str] = HUMAN
        self.by_oid: dict[str, dict[str, str]] = {}
        self.prs: dict[str, list[Any]] = {}
        self.error: BaseException | None = None
        self.no_cursor = False


def install_github(monkeypatch: pytest.MonkeyPatch) -> GitHubAnswers:
    """Route GitHub's GraphQL to the answers, and the trusted authors to :data:`AUTHORS`."""
    answers = GitHubAnswers()

    def graphql(query: str, **variables: object) -> dict[str, Any]:
        if "pullRequests" in query:
            if answers.error is not None:
                raise answers.error
            return _pull_requests(answers, f"{variables['owner']}/{variables['name']}", variables)
        author = answers.by_oid.get(str(variables["oid"]), answers.author)
        return trust_stubs.commit_author(author)

    monkeypatch.setattr(github, "graphql", graphql)
    monkeypatch.setattr(trust, "load_trusted_authors", lambda: AUTHORS)
    monkeypatch.setattr(reported, "load_trusted_authors", lambda: AUTHORS)
    return answers


def _pull_requests(
    answers: GitHubAnswers, repo: str, variables: dict[str, object]
) -> dict[str, Any]:
    """The page of *repo*'s open PRs the query's ``after`` cursor asks for."""
    pages = answers.prs.get(repo, [[]])
    index = int(str(variables.get("after") or 0))
    has_next = index + 1 < len(pages)
    cursor = None if not has_next or answers.no_cursor else str(index + 1)
    page = {
        "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
        "nodes": pages[index],
    }
    return {"repository": {"pullRequests": page}}


def relay_ref(branch: str) -> str:
    """The relay ref of *branch*: ``refs/vergil/pr-workflow/<branch>``."""
    return f"{reported.RELAY_PREFIX}{branch}"


def relay_state(
    issues: list[str], *, status: str = "ready", submitted: dict[str, Any] | None = None
) -> str:
    """A relay payload: the workflow state of one issue, or of a batch of *issues*."""
    data: dict[str, Any] = {
        "schema_version": 2,
        "issue": issues[0],
        "branch": "feature/x",
        "base": "origin/develop",
        "status": status,
        "created_at": "2026-11-01T00:00:00Z",
        "updated_at": "2026-11-01T00:00:00Z",
        "git": {"base_sha": "a" * 40, "head_sha": "b" * 40},
        "pr_metadata": None,
        "submitted": submitted,
    }
    if len(issues) > 1:
        data["issues"] = issues
    return json.dumps(data, indent=2)


def write_relay(repo: str, ref: str, text: str) -> None:
    """Push relay payload *text* as *ref* on *repo*'s origin, as the relay writes it."""
    with transport.scratch(repo, RuntimeError, origin=develop_clone.clone_url(repo)) as where:
        sha = transport.build(where, text, PAYLOAD, _MESSAGE, write_error=RuntimeError)
        transport.write_ref(
            where, ref, new=sha, expected=None, read_error=RuntimeError, write_error=RuntimeError
        )


def open_pr(
    number: int,
    *,
    repo: str,
    closes: tuple[int, ...] = (),
    author: dict[str, str] = HUMAN,
    fork: bool = False,
) -> dict[str, Any]:
    """An open PR node of *repo* whose body closes each of *closes*, as the trust layer reads it.

    The node has the fields :func:`pending_release.trusted_closing_refs` and the trust
    layer read, as the open-PR query asks for them.
    """
    refs = [{"number": c, "repository": {"nameWithOwner": repo}} for c in closes]
    return {
        "number": number,
        "url": f"https://github.com/{repo}/pull/{number}",
        "isCrossRepository": fork,
        "headRepositoryOwner": {"login": "someone" if fork else "org"},
        "headRepository": {"name": repo.partition("/")[2]},
        "repository": {"nameWithOwner": repo},
        "author": author,
        "editor": None,
        "body": "\n".join(f"Closes #{c}" for c in closes),
        "createdAt": "2026-11-01T09:30:00Z",
        "lastEditedAt": None,
        "userContentEdits": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []},
        "closingIssuesReferences": {"totalCount": len(refs), "nodes": refs},
        "timelineItems": {"filteredCount": 0, "nodes": []},
    }
