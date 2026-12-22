"""A task's report-ready hand-off and its submitted PR, as the epic audit reads them.

Epic vergil-project/.github#1818, spec §5.4 and Task 8 of its plan. A
coordinated release task's group is runnable once every member is met, and a
member is met when it is reported ready (:func:`reported_ready`), submitted
(:func:`submitted`) or closed. Neither read needs a clone, so the CI audit runs
them too.

:func:`reported_ready` reads the relay refs ``refs/vergil/pr-workflow/*`` of a
repo through a scratch repository (:mod:`~vergil_tooling.lib.ref_store.transport`),
and applies the relay's trusted-author rule as
:meth:`~vergil_tooling.lib.pr_workflow.github_transport.GitHubTransport.read`
does: a payload is parsed only once the trust layer judges its commit's author
trusted. It never reads the state's ``submitted`` field: submission is recorded
in the local file, and ``vrg-finalize-pr`` deletes the relay ref, so the relay
is no evidence of a submit.

:func:`submitted` reads the open PRs of a repo from GitHub, never from the relay,
and counts a PR whose trusted closing references name the task. Each PR is
judged as :mod:`~vergil_tooling.lib.in_flight` judges its open PRs: a same-repo
head, a trusted author, and a closing line the trust layer trusts.

A read that fails raises :class:`ReportError`; an untrusted relay commit or
body raises the trust layer's own error.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

from vergil_tooling.lib import develop_clone, epics, github, pending_release, pr_body, trust
from vergil_tooling.lib.pr_workflow.errors import WorkflowError
from vergil_tooling.lib.pr_workflow.state import WorkflowState
from vergil_tooling.lib.ref_store import transport
from vergil_tooling.lib.trusted_authors import (
    TrustedAuthorsNotConfiguredError,
    load_trusted_authors,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from vergil_tooling.lib.trusted_authors import TrustedAuthors

#: The relay refs of a repo: ``refs/vergil/pr-workflow/<branch>``, one per branch.
RELAY_PREFIX = "refs/vergil/pr-workflow/"
#: The file a relay ref's commit carries: the workflow state as JSON.
RELAY_FILE = "pr-workflow.json"
#: The relay status of a report-ready hand-off (the state's ``status``).
READY = "ready"

# The open PRs, page by page. The page is small because each PR carries its
# body's edit history and its connected events.
_OPEN_PR_PAGE = 50
_OPEN_PRS_QUERY = f"""
query($owner: String!, $name: String!, $after: String) {{
  repository(owner: $owner, name: $name) {{
    pullRequests(states: [OPEN], first: {_OPEN_PR_PAGE}, after: $after) {{
      pageInfo {{ hasNextPage endCursor }}
      nodes {{ number url {trust.SAME_REPO_FIELDS} {pending_release.CLOSING_FIELDS} }}
    }}
  }}
}}
"""


class ReportError(Exception):
    """A task's relay or open PRs cannot be read, so whether it is met is not known."""


def _task(repo: str, issue: str) -> epics.IssueRef:
    """The task *issue* names, relative to *repo*; a ref that does not parse raises."""
    return epics.parse_issue_ref(issue, default_repo=repo)


def reported_ready(repo: str, issue: str) -> WorkflowState | None:
    """The relay state of *repo* that is report-ready and names *issue*, or ``None``.

    Every relay ref of *repo* is read, and each one's commit judged trusted, before
    the answer is given: a relay that cannot be read or judged raises. The first
    ready relay that names the task is returned. Its ``submitted`` field is never
    read (see the module docstring).
    """
    task = _task(repo, issue)
    with transport.scratch(repo, ReportError, origin=develop_clone.clone_url(repo)) as where:
        listing = transport.list_remote(where, f"{RELAY_PREFIX}*", read_error=ReportError)
        found: WorkflowState | None = None
        for ref in sorted(listing):
            if not ref.startswith(RELAY_PREFIX):
                continue
            state = _read_relay(repo, where, ref)
            names = state.status == READY and _names(state, task, repo)
            if names and found is None:
                found = state
    return found


def _read_relay(repo: str, where: Path, ref: str) -> WorkflowState:
    """The workflow state of relay *ref*, parsed once its commit's author is judged trusted."""
    sha = transport.fetch(where, ref, read_error=ReportError)
    with github.target_org(repo.partition("/")[0]):
        trust.require_trusted_commit(repo, sha, field=f"the relay ref {ref}")
    text = transport.read_file(where, sha, RELAY_FILE, read_error=ReportError)
    try:
        return WorkflowState.from_json(text)
    except WorkflowError as exc:
        msg = f"{repo}: the relay ref {ref} has a malformed payload: {exc}"
        raise ReportError(msg) from exc


def _names(state: WorkflowState, task: epics.IssueRef, repo: str) -> bool:
    """Whether *state* hands off *task*; each issue it lists is parsed, and a bad one raises."""
    named = False
    for entry in state.all_issues:
        try:
            ref = epics.parse_issue_ref(pr_body.normalize_issue_ref(entry), default_repo=repo)
        except ValueError as exc:
            msg = f"{repo}: a relay names an unparsable issue {entry!r}"
            raise ReportError(msg) from exc
        named = named or ref.slug.casefold() == task.slug.casefold()
    return named


def submitted(repo: str, issue: str) -> str | None:
    """The URL of an open PR of *repo* whose trusted closing references name *issue*, or ``None``.

    A merged PR closes the task, which the audit reads as closed, so only open
    PRs are read. A PR counts only when its head is in *repo*, its author holds a
    role, and its body's closing line is trusted (see the module docstring); each
    one that does not count is reported on stderr, metadata only. A read that
    fails raises :class:`ReportError`; a missing token propagates.
    """
    task = _task(repo, issue)
    try:
        authors = load_trusted_authors()
        nodes = _open_prs(repo)
    except github.MissingGitHubTokenError:
        raise
    except (
        trust.TrustReadError,
        TrustedAuthorsNotConfiguredError,
        github.GitHubAPIError,
        pending_release.PendingReleaseError,
        KeyError,
        TypeError,
        ValueError,
        RuntimeError,
    ) as exc:
        msg = f"{repo}: cannot read its open PRs: {' '.join(str(exc).split())}"
        raise ReportError(msg) from exc
    for node in nodes:
        if _closes(repo, task, node, authors):
            return str(node["url"])
    return None


def _closes(
    repo: str, task: epics.IssueRef, node: Mapping[str, Any], authors: TrustedAuthors
) -> bool:
    """Whether open PR *node* of *repo* counts as closing *task*; a PR that does not is reported."""
    number = int(node["number"])
    org = repo.partition("/")[0]
    author = trust.identity(
        node["author"], call=f"open PRs of {repo}", what=f"the author of PR {number}"
    )
    login = None if author.login is None else trust.normalise_login(author.login)
    at = str(node["createdAt"])
    if not trust.is_same_repo(repo, node):
        skipped = trust.Skipped(repo, number, "pr", login, at, "head", trust.CROSS_REPOSITORY)
        trust.report_skipped([skipped], stream=sys.stderr)
        return False
    judgement = trust.judge_identity(author, org=org, authors=authors)
    if judgement.role is None:
        skipped = trust.Skipped(repo, number, "pr", login, at, "author", str(judgement.cause))
        trust.report_skipped([skipped], stream=sys.stderr)
        return False
    closing, skipped_refs = pending_release.trusted_closing_refs(
        node, repo=repo, roles=trust.ALL_ROLES, authors=authors
    )
    trust.report_skipped(skipped_refs, stream=sys.stderr)
    return task.number in closing and f"{task.owner}/{task.repo}".casefold() == repo.casefold()


def _open_prs(repo: str) -> list[dict[str, Any]]:
    """Every open PR node of *repo*, every page, with the fields :func:`_closes` reads."""
    owner, _, name = repo.partition("/")
    nodes: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        variables: dict[str, object] = {"owner": owner, "name": name}
        if cursor is not None:
            variables["after"] = cursor
        data: Any = github.graphql(_OPEN_PRS_QUERY, **variables)
        connection = data["repository"]["pullRequests"]
        page = connection["nodes"]
        if not isinstance(page, list):
            msg = f"unexpected pullRequests nodes: {page!r}"
            raise TypeError(msg)
        nodes += page
        info = connection["pageInfo"]
        if not info["hasNextPage"]:
            return nodes
        cursor = info["endCursor"]
        if not isinstance(cursor, str) or not cursor:
            msg = "the open PRs have a next page but no cursor"
            raise ValueError(msg)
