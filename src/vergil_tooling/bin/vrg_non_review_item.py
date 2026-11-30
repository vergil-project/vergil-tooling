"""Non-review items on a task issue: the ``N0.<i>`` IDs of doctrine §1.7, assigned by the tool.

A non-review item is a finding left for the human on the task issue. Its ID
is assigned here, from the highest ``N0.<i>`` in the bodies of the issue's
trusted comments, plus one (``N0.1`` when there is none). The subcommands:

- ``next-id --issue owner/name#N`` prints the ID the next item would get.
  It is read-only.
- ``post --issue owner/name#N --item-file FILE [--item-file FILE ...] [--base SHA]``
  posts one comment with the items in file order, IDs running on from the
  next ID. Each file is either a JSON object, a tiered item
  ``{"tier": "A" | "B" | "C", "text": ..., "cites": ..., "recommend": ...}``,
  or a **legacy** item: any other content, its whole text an untiered item.
  Tier A and B items are settled, and the comment is headed
  ``Settled in the run``; Tier C and legacy items await a ruling, and the
  comment is headed ``Awaiting a ruling``. The comment carries a
  ``non-review-items`` machine record on its last line. ``--base`` names the
  revision whose ``CLAUDE.md`` a principle citation is checked against; it is
  needed when an item cites a principle. At least one ``--item-file`` is
  required, so an item is never posted without an ID.

A ``post`` is refused, with nothing posted, when an item file is unreadable or
empty, when an item starts with an ``N0.`` ID (the tool assigns the ID), when any
item holds an ``N0.S<i>`` security token (security items are never posted here;
their details stay in the terminal and only a count is posted), when a text is
not plain text, when a text has a line that imitates a ruling or a machine record,
when settled and awaiting items are mixed, and when the issue has an open ruling
exchange (the open request is named).

``post`` runs only in the ``user`` identity mode, as the derived agent login,
and posts exactly once. Every GitHub call is scoped to the issue's owner.

Exit codes: ``0`` success, ``1`` a refusal or error (the reason on stderr,
nothing posted), ``2`` a usage error.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from vergil_tooling.lib import git, github, identity_mode, trust
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.non_review_items import load_items, next_item_id, post_items
from vergil_tooling.lib.rulings import RulingError, comments
from vergil_tooling.lib.rulings.identity import agent_login
from vergil_tooling.lib.trusted_authors import (
    TrustedAuthorsNotConfiguredError,
    load_trusted_authors,
)

EXIT_OK = 0
EXIT_ERROR = 1

_PROG = "vrg-non-review-item"


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        authors = load_trusted_authors()
        repo, issue = comments.parse_issue_ref(args.issue)
        with github.target_org(repo.split("/", 1)[0]):
            if args.command == "next-id":
                print(next_item_id(repo, issue, authors))
                return EXIT_OK
            agent = agent_login(authors, identity_mode.current_mode())
            repo_root: Path | None = None
            if args.base is not None:
                try:
                    repo_root = git.repo_root()
                except subprocess.CalledProcessError:
                    # git exits non-zero outside a repository; that is the one failure caught here.
                    print(
                        f"{_PROG}: --base needs a git repository; run it inside one",
                        file=sys.stderr,
                    )
                    return EXIT_ERROR
            items = load_items(
                [Path(path) for path in args.item_file], repo_root=repo_root, base=args.base
            )
            comment_id, ids = post_items(repo, issue, items, agent=agent, authors=authors)
            print(comment_id)
            print(
                f"{_PROG}: posted {len(ids)} non-review item(s) on {repo}#{issue}:", file=sys.stderr
            )
            for item_id in ids:
                print(f"  {item_id}", file=sys.stderr)
            return EXIT_OK
    except (RulingError, TrustedAuthorsNotConfiguredError, trust.TrustReadError) as exc:
        print(f"{_PROG}: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except github.MissingGitHubTokenError:
        raise
    except (github.GitHubAPIError, RuntimeError, ValueError) as exc:
        # ValueError covers an invalid trusted-authors configuration and output
        # that is not JSON; RuntimeError covers GraphQL errors.
        print(f"{_PROG}: {exc}", file=sys.stderr)
        return EXIT_ERROR


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments; a missing ``--item-file`` is a usage error."""
    parser = argparse.ArgumentParser(
        prog=_PROG,
        description=(
            "Assign the next N0.<i> ID to a non-review item on a task issue, and post"
            " the items, each with its ID, in one comment."
        ),
        epilog="Exit codes: 0 success, 1 a refusal or error, 2 a usage error.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    next_cmd = sub.add_parser("next-id", help="Print the ID the next non-review item would get")
    next_cmd.add_argument("--issue", required=True, help="The task issue, owner/repo#N")

    post_cmd = sub.add_parser("post", help="Post non-review items, each with its assigned ID")
    post_cmd.add_argument("--issue", required=True, help="The task issue, owner/repo#N")
    post_cmd.add_argument(
        "--item-file",
        required=True,
        action="append",
        metavar="FILE",
        help="A file holding one item, with no ID in it (repeat for each item)",
    )
    post_cmd.add_argument(
        "--base",
        metavar="SHA",
        help=(
            "The revision whose CLAUDE.md's engineering principles a principle citation is"
            " checked against; needed when an item cites a principle"
        ),
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(main())
