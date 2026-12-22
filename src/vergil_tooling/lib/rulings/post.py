"""Posting a comment exactly once, and finding out whether a failed post landed.

A retried POST that had already landed would post a duplicate, and a
duplicate request or reply is a fatal turn violation. So the POST goes through
:func:`vergil_tooling.lib.github.post_json_once`, bounded by a timeout, and is
never repeated. On a forge clone the POST goes through the forge client
(:func:`post_forge_comment_once`), with the same rule. After any failure the
issue is re-read, up to three times two seconds apart:

- a new comment by the posting login whose body is exactly the posted body is
  the post that landed, and its ID is returned;
- a re-read that succeeds without it raises :class:`PostNotLanded`;
- when every re-read fails, :class:`PostOutcomeUnknown` says the outcome
  cannot be told, rather than claiming either.

Each command adds what a re-run of it shows (spec section 10).
"""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING, Any

from vergil_tooling.lib import github, trust
from vergil_tooling.lib.forgejo import issues as forge_issues
from vergil_tooling.lib.forgejo.client import ForgejoError, forge_client
from vergil_tooling.lib.issue_ref import IssueRef
from vergil_tooling.lib.rulings import RulingError, comments

if TYPE_CHECKING:
    from vergil_tooling.lib.trusted_authors import TrustedAuthors

POST_TIMEOUT = 30
REREADS = 3
REREAD_DELAY = 2.0

# What a failed re-read can raise: a gh failure, GraphQL errors, a read the
# trust layer could not complete, a comment ID that is not usable, or output
# that is not JSON. Each is carried in the PostOutcomeUnknown message, never
# dropped.
_READ_ERRORS = (github.GitHubAPIError, RuntimeError, trust.TrustReadError, RulingError, ValueError)


class PostNotLanded(RulingError):  # noqa: N818 - the name is the plan's interface
    """The post failed and a re-read shows it did not land; nothing more was posted."""


class PostOutcomeUnknown(RulingError):  # noqa: N818 - the name is the plan's interface
    """The post failed and no re-read succeeded, so whether it landed is unknown."""

    def __init__(self, message: str, errors: list[Exception]) -> None:
        self.errors = errors
        super().__init__(message)


def _landed_id(payload: dict[str, Any]) -> int | None:
    comment_id = payload.get("id")
    if isinstance(comment_id, int) and not isinstance(comment_id, bool) and comment_id > 0:
        return comment_id
    return None


def _one_line(exc: Exception) -> str:
    return " ".join(str(exc).split())


def post_comment_once(
    repo: str, issue: int, body: str, *, author: str, authors: TrustedAuthors | None = None
) -> int:
    """Post ``body`` on ``repo#issue`` exactly once and return the new comment's ID.

    ``author`` is the login the post is made as, used to recognise the landed
    comment after a failure, among the comments the trust layer trusts
    (:func:`comments.read_stream`, by *authors*, the loaded configuration by
    default). Raises :class:`PostNotLanded` or
    :class:`PostOutcomeUnknown` after a failed post; a missing token
    (:class:`github.MissingGitHubTokenError`) means nothing was sent and is
    raised as it is.
    """
    before = comments.read_stream(repo, issue, authors).all_ids
    return post_comment_after(repo, issue, body, author=author, before=before, authors=authors)


def post_comment_after(
    repo: str,
    issue: int,
    body: str,
    *,
    author: str,
    before: frozenset[int],
    authors: TrustedAuthors | None = None,
) -> int:
    """Post ``body`` as :func:`post_comment_once` does, with *before* taken from an earlier read.

    *before* is the ``all_ids`` of a trusted stream read before this call, so
    a caller that has just read the stream does not read it again to post.
    The re-reads after a failed post are unchanged.
    """
    where = f"{repo}#{issue}"
    failure: Exception
    try:
        payload = github.post_json_once(
            f"repos/{repo}/issues/{issue}/comments", {"body": body}, timeout=POST_TIMEOUT
        )
    except github.MissingGitHubTokenError:
        raise
    except (github.GitHubAPIError, json.JSONDecodeError) as exc:
        failure = exc
    else:
        landed = _landed_id(payload)
        if landed is not None:
            return landed
        failure = RulingError(f"the POST to {where} answered with no comment id")
    return _settle(
        repo, issue, body, author=author, before=before, authors=authors, failure=failure
    )


def post_forge_comment_once(
    repo: str, issue: int, body: str, *, author: str, authors: TrustedAuthors | None = None
) -> int:
    """Post ``body`` on the forge's ``repo#issue`` exactly once and return the new comment's ID.

    The forge's counterpart of :func:`post_comment_once`, with the same semantics: the stream is
    read before the POST (its ``all_ids`` are the comments already there), the POST goes through
    :func:`forge_client` once and is never retried, and after a failed POST the forge stream is
    re-read as :func:`post_comment_once` re-reads GitHub. The POST is made as the login the forge
    credential holds, so the caller checks that login first. Raises :class:`PostNotLanded` or
    :class:`PostOutcomeUnknown` after a failed POST; a missing or unreadable forge credential
    (:class:`~vergil_tooling.lib.forgejo.client.ForgeCredentialError`) means nothing was sent and
    is raised as it is.
    """
    owner, name = _split_repo(repo)
    before = comments.read_stream(repo, issue, authors).all_ids
    client = forge_client()
    try:
        comment_id = forge_issues.comment(client, IssueRef(owner, name, issue), body)
    except ForgejoError as exc:
        failure: Exception = exc
    else:
        return comment_id
    return _settle(
        repo, issue, body, author=author, before=before, authors=authors, failure=failure
    )


def _split_repo(repo: str) -> tuple[str, str]:
    owner, sep, name = repo.partition("/")
    if not sep or not owner or not name or "/" in name:
        msg = f"repo {repo!r} must be <owner>/<repo>"
        raise ValueError(msg)
    return owner, name


def _settle(
    repo: str,
    issue: int,
    body: str,
    *,
    author: str,
    before: frozenset[int],
    authors: TrustedAuthors | None,
    failure: Exception,
) -> int:
    """After a failed POST, re-read the stream: the landed comment's ID, or the refusal to raise.

    The re-reads are the same for both posts: up to :data:`REREADS`, :data:`REREAD_DELAY`
    apart, and a comment is the landed one when it is new (not in *before*), by *author*, with
    exactly *body*. *failure* is the POST's failure, named in whichever error is raised.
    """
    where = f"{repo}#{issue}"
    errors: list[Exception] = []
    read_ok = False
    for _attempt in range(REREADS):
        time.sleep(REREAD_DELAY)
        try:
            after = comments.read_stream(repo, issue, authors).comments
        except _READ_ERRORS as exc:
            errors.append(exc)
            continue
        read_ok = True
        for comment in after:
            if comment.id not in before and comment.author == author and comment.body == body:
                return comment.id
    if read_ok:
        msg = (
            f"comment did not land on {where}; nothing more was posted"
            f" (the post failed: {_one_line(failure)})"
        )
        raise PostNotLanded(msg)
    reasons = "; ".join(_one_line(exc) for exc in errors)
    msg = (
        f"could not tell whether the comment landed on {where}; nothing more was posted"
        f" (the post failed: {_one_line(failure)}; every re-read failed: {reasons})"
    )
    raise PostOutcomeUnknown(msg, errors)
