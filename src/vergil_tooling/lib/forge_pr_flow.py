"""The forge branch of the PR tools (epic vergil-project/.github#2172, spec 7.11).

A clone whose ``origin`` is on the local forge is a forge clone (:func:`on_forge`).
``vrg-pr-workflow`` and the other PR tools ask here for the repository a clone
is, and for a forge PR. The GitHub reads stay where they are: :func:`current_repo`
falls back to :func:`github.current_repo` on a GitHub clone.
"""

from __future__ import annotations

import re

from vergil_tooling.lib import forge_access, git, github, trust
from vergil_tooling.lib.forgejo import pulls
from vergil_tooling.lib.forgejo.client import ForgejoClient, ForgejoError, forge_client


class ForgeFlowError(Exception):
    """A forge PR step that cannot go on; the message names why."""


_PULL_PATH = re.compile(r"([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)/pulls/([0-9]+)")
_NUMBER = re.compile(r"[0-9]+")


def on_forge() -> bool:
    """Whether this clone's ``origin`` is on the local forge (:func:`trust.on_forge`)."""
    return trust.on_forge()


def current_repo() -> str:
    """This clone's ``owner/repo``: from its forge ``origin`` on a forge clone.

    A forge origin that names no repository is :class:`ForgeFlowError`. On a
    GitHub clone this is :func:`github.current_repo`.
    """
    if not on_forge():
        return github.current_repo()
    repo = forge_access.origin_repo(git.remote_url("origin"))
    if repo is None:
        raise ForgeFlowError(
            "cannot tell which repo this clone is: its origin is not a forge repository"
        )
    return repo


def parse_pr_url(url: str) -> tuple[str, int] | None:
    """``(owner/repo, number)`` for a PR URL on the configured forge, else ``None``.

    The URL must be ``<configured forge origin><owner>/<repo>/pulls/<N>`` with
    nothing after the number. A GitHub URL, a URL on another host, a URL with
    trailing text and a machine with no forge configured are all ``None``.
    """
    origin = forge_access.configured_forge_origin()
    if origin is None or not url.startswith(origin):
        return None
    match = _PULL_PATH.fullmatch(url[len(origin) :])
    if match is None:
        return None
    owner, name, number = match.group(1), match.group(2), int(match.group(3))
    repo = forge_access.forge_repo(f"{origin}{owner}/{name}", origin)
    if repo is None:
        return None
    return repo, number


def read_pull(pr: str) -> tuple[str, pulls.Pull]:
    """The repo and state of PR *pr*: a forge PR URL, or a bare number in this clone's repo.

    Reads it with the machine's forge client. A PR that is neither is
    :class:`ForgeFlowError`; a forge read that fails propagates as
    :class:`~vergil_tooling.lib.forgejo.client.ForgejoError`.
    """
    if _NUMBER.fullmatch(pr) is not None:
        repo, number = current_repo(), int(pr)
    else:
        parsed = parse_pr_url(pr)
        if parsed is None:
            raise ForgeFlowError(f"{pr!r} is neither a PR number nor a PR URL on this forge")
        repo, number = parsed
    return repo, pulls.get_pull(forge_client(), repo, number)


def open_pull(repo: str, head: str, base: str, title: str, body: str, head_sha: str) -> str:  # noqa: PLR0913
    """Open the PR of *head* into *base* on *repo* and return its URL.

    One create request, never retried. When it fails, the open PR of *head* into
    *base* is adopted only if it is this submit's PR: its head commit is *head_sha*,
    its title is *title*, and its head is in *repo*, not a fork. Any other open PR,
    or none at all, is a :class:`ForgeFlowError` naming what failed.
    """
    c = forge_client()
    try:
        number = pulls.create_pull(c, repo, head, base, title, body)
    except ForgejoError as exc:
        return _adopt(c, repo, head, base, title, head_sha, exc)
    return pulls.pull_url(c, repo, number)


def _adopt(  # noqa: PLR0913
    c: ForgejoClient,
    repo: str,
    head: str,
    base: str,
    title: str,
    head_sha: str,
    cause: ForgejoError,
) -> str:
    """The URL of the open PR of *head* into *base* that a failed create left, when it is ours."""
    open_prs = [
        pull for pull in pulls.pulls_for_branch(c, repo, head, state="open") if pull.base == base
    ]
    what = f"could not open a PR of {head} into {base} on {repo}: {cause}"
    if not open_prs:
        raise ForgeFlowError(what) from cause
    if len(open_prs) == 1 and _is_this_submit(open_prs[0], head_sha, title):
        return open_prs[0].url
    named = "; ".join(
        f"PR #{pull.number} ({pull.url}) at {pull.head_sha[:12]}, titled {pull.title!r}"
        for pull in open_prs
    )
    raise ForgeFlowError(
        f"{what}; an open PR of that branch is not this submit's PR (it is at "
        f"{head_sha[:12]} titled {title!r}), so it is not adopted: {named}"
    ) from cause


def _is_this_submit(pull: pulls.Pull, head_sha: str, title: str) -> bool:
    """Whether *pull* is the PR a submit opens: at its head commit, titled as it, from this repo."""
    return pull.head_sha == head_sha and pull.title == title and pull.same_repo
