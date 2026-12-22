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
from vergil_tooling.lib.forgejo.client import forge_client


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
