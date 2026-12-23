"""Read and write issues on the local forge (epic vergil-project/.github#2172).

The Forgejo counterpart of the issue commands agents use on GitHub, kept
minimal: no continuation epics, proxy epics, trust layer or retry. The forge
credential is the machine's own (the agent's guest token in an agent VM, the
human's token on the host); see ``lib/forgejo/client.py``.

``read`` shows the body and every comment, each under its author, with
``original author: <name>`` whenever a migration recorded one. Content posted by
``Ghost`` (the forge's deleted user) or the migration account (``migrator``) with
no original author is shown as unknown authorship, with ``migrated``, in text and
``--json``; it is never named as an author.

``list`` prints one line per issue or pull request, ``<owner/repo#N>`` then
its state and title, filtered by ``--state``, ``--label`` (every label named
must be carried), ``--search`` (text in the title or body) and ``--kind``;
``--json`` prints one list of objects, each with the ``migrated`` flag of
``read``. ``edit REF --body-file`` replaces an issue's body, ``reopen REF``
reopens a closed issue, and ``ensure-label --repo`` creates each named label
that does not exist yet, printing ``created NAME`` or ``exists NAME``.

Links are issue dependencies (spec 7.2): ``create --epic`` makes the epic
depend on the new issue (membership) and ``--blocked-by`` makes the new issue
depend on its blocker (ordering). A close the forge refuses for an open
blocker exits 1 naming the blockers.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from vergil_tooling.lib import epics
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.forgejo import issues
from vergil_tooling.lib.forgejo.client import (
    BlockedCloseError,
    ForgeCredentialError,
    ForgejoClient,
    ForgejoError,
    forge_client,
)


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        return int(args.run(forge_client(), args))
    except BlockedCloseError as exc:
        blockers = ", ".join(b.slug for b in exc.blockers) or "(none listed)"
        print(f"vrg-forge-issue: {exc.path} is blocked by open issues: {blockers}", file=sys.stderr)
        return 1
    except (ForgejoError, ForgeCredentialError, ValueError, OSError) as exc:
        print(f"vrg-forge-issue: {exc}", file=sys.stderr)
        return 1


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description="Read and write issues on the local forge.")
    sub = parser.add_subparsers(dest="command", required=True)

    read = sub.add_parser("read", help="Print an issue's body and comments, each under its author")
    read.add_argument("ref", help="owner/repo#N")
    read.add_argument("--json", action="store_true", help="Print one JSON object")
    read.set_defaults(run=_read)

    create = sub.add_parser("create", help="Create an issue")
    create.add_argument("--repo", required=True, help="owner/repo")
    create.add_argument("--title", required=True)
    create.add_argument("--body-file", required=True, help="Body file, or - for stdin")
    create.add_argument("--label", action="append", default=[], help="A label (repeatable)")
    create.add_argument("--epic", help="An epic ref: the epic comes to depend on the new issue")
    create.add_argument(
        "--blocked-by",
        action="append",
        default=[],
        help="A blocker ref (repeatable): the new issue depends on it",
    )
    create.set_defaults(run=_create)

    comment = sub.add_parser("comment", help="Post a comment; prints its id")
    comment.add_argument("ref", help="owner/repo#N")
    comment.add_argument("--body-file", required=True, help="Body file, or - for stdin")
    comment.set_defaults(run=_comment)

    label = sub.add_parser("label", help="Add or remove labels")
    label.add_argument("action", choices=("add", "remove"))
    label.add_argument("ref", help="owner/repo#N")
    label.add_argument("labels", nargs="+", metavar="label")
    label.set_defaults(run=_label)

    lst = sub.add_parser("list", help="List a repo's issues and pull requests")
    lst.add_argument("--repo", required=True, help="owner/repo")
    lst.add_argument("--state", choices=("open", "closed", "all"), default="all")
    lst.add_argument(
        "--label", action="append", default=[], help="A label the item must carry (repeatable)"
    )
    lst.add_argument("--search", help="Text the title or body contains (case-insensitive)")
    lst.add_argument("--kind", choices=("issues", "pulls"), help="Only issues, or only pulls")
    lst.add_argument("--json", action="store_true", help="Print one JSON list")
    lst.set_defaults(run=_list)

    edit = sub.add_parser("edit", help="Replace an issue's body")
    edit.add_argument("ref", help="owner/repo#N")
    edit.add_argument("--body-file", required=True, help="Body file, or - for stdin")
    edit.set_defaults(run=_edit)

    reopen = sub.add_parser("reopen", help="Reopen a closed issue")
    reopen.add_argument("ref", help="owner/repo#N")
    reopen.set_defaults(run=_reopen)

    ensure = sub.add_parser("ensure-label", help="Create each named label that does not exist")
    ensure.add_argument("--repo", required=True, help="owner/repo")
    ensure.add_argument("--color", default="#ededed")
    ensure.add_argument("--description", default="")
    ensure.add_argument("names", nargs="+", metavar="NAME")
    ensure.set_defaults(run=_ensure_label)

    close = sub.add_parser("close", help="Close an issue (refused while a blocker is open)")
    close.add_argument("ref", help="owner/repo#N")
    close.set_defaults(run=_close)

    dep = sub.add_parser("dep", help="Add, remove or list dependencies")
    dep.add_argument("action", choices=("add", "remove", "list"))
    dep.add_argument("ref", help="The dependent issue, owner/repo#N")
    dep.add_argument("blocker", nargs="?", help="What it depends on (add and remove)")
    dep.set_defaults(run=_dep)

    args = parser.parse_args(argv)
    if args.command == "dep" and (args.action == "list") == (args.blocker is not None):
        parser.error("dep add and remove take a blocker; dep list takes none")
    return args


def _ref(text: str) -> epics.IssueRef:
    return epics.parse_issue_ref(text, default_repo="")


def _read_body(path: str) -> str:
    return str(sys.stdin.read() if path == "-" else Path(path).read_text())


def _author(name: str, original: str | None) -> str:
    return name if original is None else f"{name} (original author: {original})"


def _by(name: str, original: str | None) -> str:
    """Who an item is by, for the text read: never a named author for unknown authorship."""
    if issues.is_unknown_author(name, original):
        return f"unknown author (migrated; posted as {name})"
    return _author(name, original)


def _read(c: ForgejoClient, args: argparse.Namespace) -> int:
    ref = _ref(args.ref)
    issue = issues.get_issue(c, ref)
    comments = issues.list_comments(c, ref)
    if args.json:
        print(
            json.dumps(
                {
                    "ref": ref.slug,
                    "title": issue.title,
                    "body": issue.body,
                    "state": issue.state,
                    "labels": sorted(issue.labels),
                    "author": issue.author,
                    "original_author": issue.original_author,
                    "migrated": issues.is_unknown_author(issue.author, issue.original_author),
                    "is_pull": issue.is_pull,
                    "comments": [
                        {
                            "id": cm.id,
                            "body": cm.body,
                            "author": cm.author,
                            "original_author": cm.original_author,
                            "migrated": issues.is_unknown_author(cm.author, cm.original_author),
                        }
                        for cm in comments
                    ],
                }
            )
        )
        return 0
    kind = "pull request" if issue.is_pull else "issue"
    print(f"== {ref.slug} {kind} {issue.state}: {issue.title}")
    print(f"labels: {', '.join(sorted(issue.labels)) or '(none)'}")
    print(f"-- body by {_by(issue.author, issue.original_author)}")
    print(issue.body)
    for cm in comments:
        print(f"-- comment {cm.id} by {_by(cm.author, cm.original_author)}")
        print(cm.body)
    return 0


def _create(c: ForgejoClient, args: argparse.Namespace) -> int:
    epic = _ref(args.epic) if args.epic else None
    blockers = [_ref(b) for b in args.blocked_by]
    body = _read_body(args.body_file)
    # A failed label names the created issue (create_issue's message), so it is not made twice.
    ref = issues.create_issue(c, args.repo, args.title, body, args.label)
    # The issue exists from here on: a later failure names it, so it is not made twice.
    try:
        if epic is not None:
            issues.add_dependency(c, epic, ref)
        for blocker in blockers:
            issues.add_dependency(c, ref, blocker)
    except ForgejoError as exc:
        raise ForgejoError(
            exc.status, exc.method, exc.path, f"{exc.message} (created {ref.slug}, not finished)"
        ) from exc
    print(ref.slug)
    return 0


def _comment(c: ForgejoClient, args: argparse.Namespace) -> int:
    print(issues.comment(c, _ref(args.ref), _read_body(args.body_file)))
    return 0


def _label(c: ForgejoClient, args: argparse.Namespace) -> int:
    ref = _ref(args.ref)
    if args.action == "add":
        issues.add_labels(c, ref, args.labels)
    else:
        for name in args.labels:
            issues.remove_label(c, ref, name)
    return 0


def _list(c: ForgejoClient, args: argparse.Namespace) -> int:
    rows = issues.list_issues(
        c,
        args.repo,
        state=args.state,
        labels=tuple(args.label),
        query=args.search,
        kind=args.kind,
    )
    if args.json:
        listed = [
            {
                "ref": issue.ref.slug,
                "title": issue.title,
                "state": issue.state,
                "labels": sorted(issue.labels),
                "author": issue.author,
                "original_author": issue.original_author,
                "migrated": issues.is_unknown_author(issue.author, issue.original_author),
                "is_pull": issue.is_pull,
            }
            for issue in rows
        ]
        print(json.dumps(listed))
        return 0
    for issue in rows:
        print(f"{issue.ref.slug}\t{issue.state}\t{issue.title}")
    return 0


def _edit(c: ForgejoClient, args: argparse.Namespace) -> int:
    issues.edit_body(c, _ref(args.ref), _read_body(args.body_file))
    return 0


def _reopen(c: ForgejoClient, args: argparse.Namespace) -> int:
    issues.reopen(c, _ref(args.ref))
    return 0


def _ensure_label(c: ForgejoClient, args: argparse.Namespace) -> int:
    for name in args.names:
        created = issues.ensure_label(
            c, args.repo, name, color=args.color, description=args.description
        )
        print(f"{'created' if created else 'exists'} {name}")
    return 0


def _close(c: ForgejoClient, args: argparse.Namespace) -> int:
    issues.close(c, _ref(args.ref))
    return 0


def _dep(c: ForgejoClient, args: argparse.Namespace) -> int:
    ref = _ref(args.ref)
    if args.action == "list":
        print("depends on:")
        for dep in issues.dependencies(c, ref):
            print(f"  {dep.slug}")
        print("blocks:")
        for blocked in issues.blocks(c, ref):
            print(f"  {blocked.slug}")
        return 0
    blocker = _ref(args.blocker)
    if args.action == "add":
        issues.add_dependency(c, ref, blocker)
    else:
        issues.remove_dependency(c, ref, blocker)
    return 0


if __name__ == "__main__":
    sys.exit(main())
