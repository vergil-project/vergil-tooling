"""Repo ownership for coordinated releases: take, give-up, handoff, break, status, group and member.

Epic vergil-project/.github#1818, spec §5.2.

``vrg-repo-owner take --epic <ref> --task <ref> --run-dir <path> --repo <owner>/<repo> [--repo ...]
[--root DIR ...] [--wait] [--json]`` takes every repo of a coordinated group for the task, all or
nothing (:mod:`vergil_tooling.lib.repo_owner.take`). Its exit codes: 0 taken; 3 held by another task
only; 4 held by another run of this task, or by this task with another group; 5 a ref unreadable;
1 any other failure; 2 usage. ``--json`` lists every hold with ``held_by`` ``task``, ``run`` or
``unreadable``. ``--wait`` retries while the only holds are by other tasks, every
``OWNERSHIP_RETRY_SECS``.
Each repo's main clone must exist under the roots first, or nothing is taken.

``vrg-repo-owner give-up --task <ref> --run-dir <path> [--repo ...]`` gives up what this run holds
for the task (the repos its ``taken.json`` lists when no repo is named). Exit 0, or 1 naming what is
still held.

``vrg-repo-owner handoff --run-dir <path> --repo <owner>/<repo> [--repo ...] [--check]`` records the
run's hand-off of the repos, bound to the run identity in ``run.json``, or with ``--check`` verifies
it. Exit 0, or 1 naming what differs.

``vrg-repo-owner break --repo <owner>/<repo> --reason "<why>"`` is the human's escape hatch: it
records the old ownership and the reason in the history and on the owning task, then deletes the
ownership ref (:mod:`vergil_tooling.lib.repo_owner.breaking`). It is human only: refused, before
anything is read, under every agent identity and agent signal. It resolves no clone. Exit 0 once
broken; 1 on any failure, including a delete that did not apply (nothing is deleted then, and the
attempt is recorded).

``vrg-repo-owner status [--repo ...] [--root DIR ...] [--json]`` prints each repo's owner, age and
staleness. With no ``--repo`` it covers the fleet's repos under the roots; with ``--repo`` it reads
those alone without a clone, and ``--root`` is refused. Exit 0 on a complete read, 1 if any repo
could not be read (the rest are still printed).

``take`` creates the run's identity in ``--run-dir`` when its ``run.json`` is absent, with a fresh
token, and reads it when present; the run directory must be ``<main clone>/build/.vergil-state/
operational/<N>``, and a level of it that fails the state checks is refused, never repaired.
``give-up`` and ``handoff`` read the identity that a take recorded and fail when no ``run.json``
is there, creating nothing. ``status`` is a read-only listing that needs no run identity and takes
no ``--run-dir``. No clone is resolved except by ``take``. Any identity may run ``status``.

``vrg-repo-owner group --epic <ref> --task <ref> [--json]`` prints a coordinated release task's
group as its members' ``Coordinated release:`` lines show it, checked for one share per repo; it
is read-only. Exit 0, or 1 naming what refuses it. ``vrg-repo-owner member --task <ref> (--set
<ref> | --clear) [--json]`` sets, replaces or clears a task's one such line, the only writer of it.
It exits 3, naming the repo, when a repo of the group is owned by the group's task or has an
unreadable ownership ref, and 0 with no write when the task already carries the line.
"""

from __future__ import annotations

import argparse
import json
import re
import socket
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from vergil_tooling.lib import (
    coordinated_release,
    epics,
    github,
    identity_mode,
    in_flight,
    issue_body,
    live_branches,
)
from vergil_tooling.lib.build_dir import BuildDirError
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.merge_review.state import StateDirError
from vergil_tooling.lib.repo_owner import breaking, clones, refs, run, stale, status, take
from vergil_tooling.lib.repo_owner.model import OwnerReadError, RepoOwnerError

if TYPE_CHECKING:
    from collections.abc import Callable

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_REFUSED = 3  # the member command refuses: the group is taken, or a repo's owner is unreadable

_REPO = re.compile(r"[\w.-]+/[\w.-]+")
_ISSUE = re.compile(r"[\w.-]+/[\w.-]+#[1-9][0-9]*")
_LABEL = {"task": "held by another task", "run": "held by another run of this task"}


@cli_main
def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == "break" and (identity_mode.is_agent() or identity_mode.any_agent_signal()):
        # Fail closed, as vrg-release-lock break does: any agent signal refuses, whatever else.
        print(
            "vrg-repo-owner break: breaking a repo's ownership is a human maintainer action."
            " Agents cannot run it.",
            file=sys.stderr,
        )
        return EXIT_ERROR
    if args.command == "status" and args.repo and args.root:
        parser.error("--root is not used with --repo: the named repos are read without a clone")
    handlers: dict[str, Callable[[argparse.Namespace], int]] = {
        "take": _take,
        "give-up": _give_up,
        "handoff": _handoff,
        "status": _status,
        "break": _break,
        "group": _group,
        "member": _member,
    }
    try:
        return handlers[args.command](args)
    except (
        RepoOwnerError,
        in_flight.InFlightError,
        live_branches.RepoSetError,
        StateDirError,
        BuildDirError,
    ) as exc:
        print(f"vrg-repo-owner: {exc}", file=sys.stderr)
        return EXIT_ERROR


def _repo_arg(value: str) -> str:
    if not _REPO.fullmatch(value):
        msg = f"not an <owner>/<repo>: {value!r}"
        raise argparse.ArgumentTypeError(msg)
    return value


def _ref_arg(value: str) -> str:
    if not _ISSUE.fullmatch(value):
        msg = f"not an <owner>/<repo>#<n>: {value!r}"
        raise argparse.ArgumentTypeError(msg)
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="vrg-repo-owner", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)

    take_cmd = commands.add_parser(
        "take", help="take every repo of a group for a task, all or nothing"
    )
    take_cmd.add_argument("--epic", type=_ref_arg, required=True, help="the primary epic")
    take_cmd.add_argument(
        "--task", type=_ref_arg, required=True, help="the coordinated release task"
    )
    take_cmd.add_argument(
        "--run-dir", type=Path, required=True, help="the run directory (run.json)"
    )
    take_cmd.add_argument(
        "--repo", type=_repo_arg, action="append", required=True, help="a repo of the group"
    )
    take_cmd.add_argument(
        "--root", type=Path, action="append", help="a projects root to find clones under"
    )
    take_cmd.add_argument("--wait", action="store_true", help="retry while held by other tasks")
    take_cmd.add_argument("--json", action="store_true", help="print the result as one JSON object")

    give_up_cmd = commands.add_parser("give-up", help="give up what this run holds for a task")
    give_up_cmd.add_argument(
        "--task", type=_ref_arg, required=True, help="the coordinated release task"
    )
    give_up_cmd.add_argument(
        "--run-dir", type=Path, required=True, help="the run directory (run.json)"
    )
    give_up_cmd.add_argument(
        "--repo", type=_repo_arg, action="append", help="a repo (default: taken.json's)"
    )

    handoff_cmd = commands.add_parser("handoff", help="record or check the run's hand-off")
    handoff_cmd.add_argument(
        "--run-dir", type=Path, required=True, help="the run directory (run.json)"
    )
    handoff_cmd.add_argument(
        "--repo", type=_repo_arg, action="append", required=True, help="a repo handed off"
    )
    handoff_cmd.add_argument(
        "--check", action="store_true", help="verify the hand-off; write nothing"
    )

    break_cmd = commands.add_parser(
        "break", help="break a repo's ownership (human only): record why, delete it"
    )
    break_cmd.add_argument(
        "--repo", type=_repo_arg, required=True, help="the repo whose ownership is broken"
    )
    break_cmd.add_argument("--reason", required=True, help="why the ownership is broken")

    status_cmd = commands.add_parser("status", help="print each repo's owner and staleness")
    status_cmd.add_argument(
        "--repo", type=_repo_arg, action="append", help="a repo to read without a clone"
    )
    status_cmd.add_argument(
        "--root", type=Path, action="append", help="a projects root (no --repo)"
    )
    status_cmd.add_argument("--json", action="store_true", help="print one JSON list of rows")

    group_cmd = commands.add_parser("group", help="print a coordinated release group, read-only")
    group_cmd.add_argument("--epic", type=_ref_arg, required=True, help="the primary epic")
    group_cmd.add_argument(
        "--task", type=_ref_arg, required=True, help="the coordinated release task"
    )
    group_cmd.add_argument("--json", action="store_true", help="print the group as one object")

    member_cmd = commands.add_parser(
        "member", help="set or clear a task's Coordinated release: line"
    )
    member_cmd.add_argument("--task", type=_ref_arg, required=True, help="the member task")
    line_mode = member_cmd.add_mutually_exclusive_group(required=True)
    line_mode.add_argument(
        "--set",
        dest="coordinated",
        type=_ref_arg,
        metavar="REF",
        help="the coordinated release task the line names",
    )
    line_mode.add_argument("--clear", action="store_true", help="remove the line")
    member_cmd.add_argument("--json", action="store_true", help="print the action as one object")
    return parser


def _hold_dict(hold: take.Held) -> tuple[dict[str, object], str]:
    """One hold as a JSON object and a text line, staleness judged from the ref as it stands."""
    if hold.run is None:
        data: dict[str, object] = {
            "repo": hold.repo,
            "held_by": hold.kind,
            "epic": hold.epic,
            "task": hold.task,
            "run": None,
            "stale": None,
            "stale_reason": "",
            "detail": hold.detail,
        }
        return data, f"{hold.repo}: unreadable: {hold.detail}"
    judged = stale.judge(refs.read_owner(hold.repo))
    data = {
        "repo": hold.repo,
        "held_by": hold.kind,
        "epic": hold.epic,
        "task": hold.task,
        "run": {
            "identity": hold.run.identity,
            "host": hold.run.host,
            "run_dir": hold.run.run_dir,
            "token": hold.run.token,
        },
        "stale": judged.stale,
        "stale_reason": judged.reason,
        "detail": hold.detail,
    }
    stale_part = f"; stale ({judged.reason})" if judged.stale else ""
    line = (
        f"{hold.repo}: {_LABEL[hold.kind]}: epic {hold.epic}, task {hold.task}, "
        f"run {hold.run.identity} on {hold.run.host}{stale_part}"
    )
    return data, line


def _take(args: argparse.Namespace) -> int:
    run_ = run.load_or_create_in(args.run_dir)
    repos = sorted(set(args.repo), key=str.casefold)
    for repo in repos:
        clones.main_clone(repo, args.root)

    def on_hold(result: take.TakeResult) -> None:
        if not args.json:
            lines = [_hold_dict(hold)[1] for hold in result.held]
            print("waiting: " + "; ".join(lines), flush=True)

    if args.wait:
        result = take.take_waiting(
            epic=args.epic,
            task=args.task,
            repos=repos,
            run=run_,
            sleep=time.sleep,
            on_hold=on_hold,
        )
    else:
        result = take.take(epic=args.epic, task=args.task, repos=repos, run=run_)
    described = [_hold_dict(hold) for hold in result.held]
    if args.json:
        out = {
            "taken": list(result.taken),
            "held": [data for data, _line in described],
            "given_back": list(result.given_back),
        }
        print(json.dumps(out, indent=2))
    elif result.held:
        for _data, line in described:
            print(line)
    else:
        print("taken: " + ", ".join(result.taken))
    return take.take_exit_code(result)


def _give_up(args: argparse.Namespace) -> int:
    run_ = run.current(args.run_dir)
    given = take.give_up(task=args.task, repos=args.repo, run=run_)
    print("given up: " + (", ".join(given) if given else "none"))
    return EXIT_OK


def _handoff(args: argparse.Namespace) -> int:
    run_ = run.current(args.run_dir)
    if args.check:
        at = run.check_handoff(run_, args.repo)
        print(f"hand-off verified for {', '.join(sorted(set(args.repo)))} (recorded {at})")
        return EXIT_OK
    path = run.write_handoff(run_, args.repo, at=run.utc_now())
    print(f"hand-off recorded: {path}")
    return EXIT_OK


def _break(args: argparse.Namespace) -> int:
    actor = f"{identity_mode.current_mode().value} on {socket.gethostname()}"
    breaking.break_owner(args.repo, reason=args.reason, actor=actor)
    print(f"broke {args.repo}'s ownership")
    return EXIT_OK


def _status(args: argparse.Namespace) -> int:
    if args.repo:
        repos = sorted(set(args.repo), key=str.casefold)
    else:
        roots = args.root if args.root else live_branches.default_repo_roots()
        repos = clones.fleet_repos(roots)
    rows = status.gather(repos, now=datetime.now(UTC))
    if args.json:
        print(json.dumps([status.to_dict(row) for row in rows], indent=2))
    else:
        for row in rows:
            print(status.text_line(row))
    return EXIT_OK if all(not row.error for row in rows) else EXIT_ERROR


def _member_lines(group: coordinated_release.Group) -> dict[str, str]:
    """Each member's line as read now; a member that no longer names the group is a stop."""
    lines: dict[str, str] = {}
    for member in group.members:
        line = coordinated_release.line_of(member)
        if line is None or coordinated_release.target_of(line).casefold() != group.task.casefold():
            msg = f"{member} no longer names {group.task} in its 'Coordinated release:' line"
            raise coordinated_release.GroupError(msg)
        lines[member] = line
    return lines


def _group(args: argparse.Namespace) -> int:
    """Print a coordinated release group as found and checked; read-only (spec §5.4)."""
    try:
        group = coordinated_release.find_group(args.epic, args.task)
        coordinated_release.check_group(group)
        lines = _member_lines(group)
    except coordinated_release.GroupError as exc:
        print(f"vrg-repo-owner: {exc}", file=sys.stderr)
        return EXIT_ERROR
    if args.json:
        out = {
            "task": group.task,
            "members": [{"ref": member, "line": lines[member]} for member in group.members],
            "repos": list(group.repos),
            "by_repo": {repo: list(group.by_repo[repo]) for repo in group.repos},
        }
        print(json.dumps(out, indent=2))
        return EXIT_OK
    print(f"group {group.task}")
    for member in group.members:
        print(f"member {member}: {lines[member]}")
    for repo in group.repos:
        print(f"repo {repo}: {', '.join(group.by_repo[repo])}")
    return EXIT_OK


def _owned_refusal(task: str, member: epics.IssueRef) -> str | None:
    """Why *member*'s line cannot change for coordinated release task *task*, or ``None``.

    Refused when a repo of the task's group, or the member's own repo, is owned by *task*
    or has an ownership ref that cannot be read (exit 3, spec §5.4).
    """
    ref = epics.parse_issue_ref(task, default_repo="")
    with github.target_org(ref.owner):
        epic = epics.task_epic(ref).epic
    if epic is None:
        msg = f"{task} is not filed under an epic"
        raise coordinated_release.GroupError(msg)
    group = coordinated_release.find_group(epic.slug, task)
    for repo in sorted({*group.repos, f"{member.owner}/{member.repo}"}):
        try:
            state = refs.read_owner(repo)
        except OwnerReadError as exc:
            return f"{repo}: its ownership cannot be read, so {task} may hold it ({exc})"
        if state.record is None:
            if state.held:
                return f"{repo}: its ownership ref is unreadable ({state.error})"
            continue
        if state.record.task.casefold() == task.casefold():
            return f"{repo} is owned by {state.record.task}, the group's coordinated release task"
    return None


def _with_line(body: str, line: str | None) -> str:
    """*body* with its one ``Coordinated release:`` line replaced, added or removed.

    A replaced line keeps its own ending; an added one is set after a blank line; a
    removed one leaves the body's text with one line ending at its end.
    """
    eol = issue_body.line_ending(body)
    parts = issue_body.split_lines(body)
    found = [
        index
        for index, part in enumerate(parts)
        if issue_body.line_content(part).startswith(coordinated_release.PREFIX)
    ]
    if line is None:
        text = "".join(part for index, part in enumerate(parts) if index not in found)
        text = text.rstrip("\r\n")
        return text + eol if text else ""
    if found:
        index = found[0]
        ending = parts[index][len(issue_body.line_content(parts[index])) :]
        return "".join(parts[:index]) + line + ending + "".join(parts[index + 1 :])
    text = body.rstrip("\r\n")
    if text:
        text += eol + eol
    return text + line + eol


def _member(args: argparse.Namespace) -> int:
    """Set, replace or clear a task's ``Coordinated release:`` line: the only writer (§5.4)."""
    member = epics.parse_issue_ref(args.task, default_repo="")
    wanted = None if args.clear else f"{coordinated_release.PREFIX} {args.coordinated}"
    try:
        with github.target_org(member.owner):
            body = issue_body.read_body(member.owner, member.repo, member.number)
            current = coordinated_release.line_in(body, member.slug)
            if current == wanted:
                action = "unchanged"
            else:
                tasks = {coordinated_release.target_of(line) for line in (current, wanted) if line}
                for task in sorted(tasks):
                    refusal = _owned_refusal(task, member)
                    if refusal is not None:
                        print(f"vrg-repo-owner: refused: {refusal}", file=sys.stderr)
                        return EXIT_REFUSED
                new_body = _with_line(body, wanted)
                try:
                    issue_body.write_body(member.owner, member.repo, member.number, new_body)
                except issue_body.FORGE_WRITE_ERRORS as exc:
                    print(
                        f"vrg-repo-owner: {member.slug}: the line may not have been written"
                        f" ({exc}); re-read the issue to confirm",
                        file=sys.stderr,
                    )
                    return EXIT_ERROR
                action = "cleared" if wanted is None else ("replaced" if current else "set")
    except coordinated_release.GroupError as exc:
        print(f"vrg-repo-owner: {exc}", file=sys.stderr)
        return EXIT_ERROR
    if args.json:
        print(json.dumps({"task": member.slug, "action": action, "line": wanted}, indent=2))
    else:
        print(f"{member.slug}: {action}" + (f": {wanted}" if wanted else ""))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
