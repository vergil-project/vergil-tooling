"""Approve design-source changes to open epics, as the human.

``vrg-design-approval --base <ref> [--head HEAD]`` is run by the human in the
clone of the epics' home (``owner/.github``) that holds the change. It takes
the design-source changes from the merge base of ``--base`` and ``--head``
(see :mod:`vergil_tooling.lib.design_guard`), keeps those that need an
approval, and posts one ``Design-source approval`` comment per epic on the
epic issue, **as the human**. The guard checks the branch against these
comments, so only the human's own approval counts.

It is a human-only command, run in the human's own shell, logged in as
themselves, the way ``vrg-scope-change`` is run; never through ``!`` in an
agent session, whose shell carries the agent's identity.

A clone whose ``origin`` is on the local forge (epic vergil-project/.github#5989)
is handled the same way, with three differences. The home is the one
``owner/repo`` that origin names (:func:`_forge_home`), not the GitHub current
repo. The login check reads the forge credential's login with ``GET /user`` (the
human's own forge token in a shell, so an agent guest is refused), and the
comment is posted through the forge client. The forge keeps no edit history, so
an approval read there is never ``edited``, and a comment cannot be found edited
on the forge: the edited refusal never fires there (spec section 7.11, risk 1).

In order, it:

1. refuses in an agent identity mode (after parsing, so ``--help`` prints the
   full usage to any identity);
2. refuses unless stdin and stdout are interactive terminals;
3. refuses unless the login its credentials post as is the one human login of
   the trusted-authors configuration (on a forge clone, the forge credential's
   login);
4. computes the design-source changes and keeps those that need an approval:
   on an open epic, not Evolution-only, and matched by no approval already
   posted (none to approve is a success, nothing posted);
5. groups them by epic and renders each epic's comment;
6. refuses, posting nothing, when an epic's exact comment the human posted has
   been edited (an edited comment is never taken as posted), and skips an epic
   whose exact comment the human posted unedited;
7. prints each comment exactly as it will be posted, with its byte length and
   SHA-256, and asks once for confirmation;
8. on yes, reads each epic again and refuses, posting nothing, if its trusted
   comments changed while the prompt waited;
9. posts each comment exactly as shown, once, and prints each new comment ID.

Exit codes: ``0`` every needed approval is posted (or none was needed), ``1``
any refusal or error (a declined prompt included), ``2`` a usage error.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from typing import TYPE_CHECKING

from vergil_tooling.lib import (
    confirm,
    design_approval,
    design_guard,
    forge_access,
    git,
    github,
    identity_mode,
    trust,
)
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.rulings import RulingError, comments, human_post
from vergil_tooling.lib.rulings.identity import human_login
from vergil_tooling.lib.rulings.post import (
    PostNotLanded,
    PostOutcomeUnknown,
    post_comment_once,
    post_forge_comment_once,
)
from vergil_tooling.lib.trusted_authors import (
    TrustedAuthors,
    TrustedAuthorsNotConfiguredError,
    load_trusted_authors,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from vergil_tooling.lib.design_guard import Change
    from vergil_tooling.lib.rulings.comments import IssueComment

_PROG = "vrg-design-approval"

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2

_NOUN = "the design-source approval"

_AGENT_REFUSAL = (
    f"{_PROG}: this is a human-only command and cannot run in an agent identity;"
    " the human runs it in their own shell, from the clone that holds the change."
)


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    # The identity gate runs after parsing, so --help prints the full usage to
    # any identity.
    if identity_mode.is_agent():
        print(_AGENT_REFUSAL, file=sys.stderr)
        return EXIT_ERROR
    try:
        if not _is_interactive():
            msg = (
                "refusing to run without an interactive terminal: each approval is shown"
                " and confirmed at a prompt before it is posted"
            )
            raise RulingError(msg)
        authors = load_trusted_authors()
        human = human_login(authors)
        if trust.on_forge():
            root = git.repo_root()
            home = _forge_home(root)
            return _approve(home, root, args.base, args.head, human, authors, forge=True)
        home = github.current_repo()
        with github.target_org(home.split("/", 1)[0]):
            return _approve(
                home, git.repo_root(), args.base, args.head, human, authors, forge=False
            )
    except (RulingError, TrustedAuthorsNotConfiguredError, trust.TrustReadError) as exc:
        print(f"{_PROG}: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except github.MissingGitHubTokenError:
        raise
    except (github.GitHubAPIError, RuntimeError, ValueError) as exc:
        # ValueError covers an invalid trusted-authors configuration and output
        # that is not JSON; RuntimeError covers the guard and GraphQL errors.
        print(f"{_PROG}: {exc}", file=sys.stderr)
        return EXIT_ERROR


# The terminal check, named here so the tests can stand in for a terminal.
_is_interactive = human_post.is_interactive


def _forge_home(root: Path) -> str:
    """The ``owner/repo`` a forge clone's ``origin`` names: the epics' home.

    The same reading as the design guard (:mod:`vergil_tooling.bin.vrg_design_guard`):
    the origin must be on the forge and name one repository, else a refusal.
    """
    try:
        origin = forge_access.forge_origin_for(root, strict=True)
        url = git.remote_url("origin", repo=root)
    except subprocess.CalledProcessError as exc:
        msg = f"cannot read this clone's origin, so the epics' home cannot be told: {exc}"
        raise RulingError(msg) from exc
    repo = None if origin is None else forge_access.forge_repo(url, origin)
    if repo is None:
        msg = (
            "this clone's forge origin names no single owner/repo, so the epics' home cannot"
            " be told; nothing was posted"
        )
        raise RulingError(msg)
    return repo


def _group(changes: Sequence[Change]) -> dict[int, list[Change]]:
    """The changes grouped by the number of their epic, in the order given."""
    groups: dict[int, list[Change]] = {}
    for change in changes:
        groups.setdefault(design_guard.epic_number(change), []).append(change)
    return groups


def _matching(stream: Sequence[IssueComment], human: str, body: str) -> list[IssueComment]:
    """The human's comments on the epic whose body is exactly *body*, oldest first."""
    return [comment for comment in stream if comment.author == human and comment.body == body]


def _edited_refusal(home: str, number: int, edited: list[int]) -> str:
    """The refusal for an epic whose exact approval comment the human has edited."""
    ids = ", ".join(str(comment_id) for comment_id in edited)
    return (
        f"the design-source approval on {home}#{number} has been edited (comment {ids});"
        " an edited comment is not an approval, so nothing was posted. Delete that comment"
        f" on the epic, then run {_PROG} again"
    )


def _post_one(
    home: str, number: int, body: str, human: str, authors: TrustedAuthors, *, forge: bool
) -> int:
    """Post *body* on the epic *number* of *home* once; print and return its comment ID."""
    post = post_forge_comment_once if forge else post_comment_once
    try:
        comment_id = post(home, number, body, author=human, authors=authors)
    except PostNotLanded as exc:
        msg = f"{exc}. Re-running {_PROG} is safe"
        raise RulingError(msg) from exc
    except PostOutcomeUnknown as exc:
        msg = (
            f"{exc}. Re-run {_PROG} to settle it: if the approval landed, the re-run finds it"
            " and posts nothing"
        )
        raise RulingError(msg) from exc
    print(
        f"{_PROG}: posted the design-source approval {comment_id} on {home}#{number}",
        file=sys.stderr,
    )
    print(comment_id)
    return comment_id


def _approve(  # noqa: PLR0913
    home: str,
    repo_root: Path,
    base: str,
    head: str,
    human: str,
    authors: TrustedAuthors,
    *,
    forge: bool,
) -> int:
    if forge:
        human_post.require_forge_login(human, _PROG)
    else:
        human_post.require_login(human, _PROG)
    found = design_guard.changes(repo_root, base, head)
    needing = design_guard.unapproved(home, found, authors=authors)
    if not needing:
        print(
            f"{_PROG}: no design-source change between {base} and {head} needs an approval;"
            " nothing was posted",
            file=sys.stderr,
        )
        return EXIT_OK

    groups = _group(needing)
    shown = {number: comments.read_stream(home, number, authors).comments for number in groups}
    bodies: dict[int, str] = {}
    for number, changes in groups.items():
        body = design_approval.render_approval([change.as_approved() for change in changes])
        matches = _matching(shown[number], human, body)
        edited = [comment.id for comment in matches if comment.edited]
        if edited:
            # An edited comment is never taken as posted, and never posted over: the
            # human deletes it, and the run starts again.
            raise RulingError(_edited_refusal(home, number, edited))
        if matches:
            print(
                f"{_PROG}: the design-source approval for {home}#{number} is already posted as"
                f" comment {matches[0].id}; nothing was posted for it",
                file=sys.stderr,
            )
            continue
        bodies[number] = body
    if not bodies:
        return EXIT_OK

    for body in bodies.values():
        human_post.show(body, _NOUN)
    if not confirm.confirm(
        f"Post {len(bodies)} design-source approval(s) as {human}?", assume_yes=False
    ):
        print(f"{_PROG}: declined; nothing was posted", file=sys.stderr)
        return EXIT_ERROR

    # The issues may have moved while the prompt waited: any change to an epic's
    # trusted comments refuses, so the human re-runs and sees it.
    for number in bodies:
        if comments.read_stream(home, number, authors).comments != shown[number]:
            msg = (
                f"the trusted comments on {home}#{number} changed while the prompt waited;"
                f" nothing was posted. Re-run {_PROG} to see the epic's state"
            )
            raise RulingError(msg)

    for number, body in bodies.items():
        _post_one(home, number, body, human, authors, forge=forge)
    return EXIT_OK


# --- arguments --------------------------------------------------------------


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        prog=_PROG,
        description=(
            "Approve the design-source changes of a branch to open epics, as the human. "
            "A human-only command: run it in your own shell, never through '!' in an agent "
            "session. It shows each epic's approval comment, asks for confirmation, "
            "re-checks the epics and posts exactly what it showed, once per epic."
        ),
        epilog=(
            "Exit codes: 0 every needed approval posted (or none needed), 1 refused, "
            "declined or error, 2 usage."
        ),
    )
    parser.add_argument(
        "--base",
        required=True,
        help="The base ref: the changes are those from its merge base with the head",
    )
    parser.add_argument("--head", default="HEAD", help="The head ref (default HEAD)")
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(main())
