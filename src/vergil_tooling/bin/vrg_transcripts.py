"""Sweep, archive and list the Claude Code session transcripts of the Vergil orgs.

``vrg-transcripts sweep [--org <org>]... [--json]`` makes one pass over the shared
transcript store for each org: it moves the quiet sessions of closed epics, and of
the planning issues that became them, into the archive, deletes temporary and
abandoned-planning sessions past their idle periods, and reports off-convention
names, skipped entries and per-item failures. ``archive <ref>`` does the move by
hand for one closed epic or one closed planning issue. ``list [--org <org>]...
[--json]`` shows what the archive holds (epic vergil-project/.github#1976, spec 7.3
and 7.4).

It runs only on the Mac, on the host or in a Lima VM, and refuses on a cloud box
before it reads anything. Unlike ``vrg-vm`` it never checks the identity mode: an
agent may run it, and its GitHub reads use the running identity.

Exit 0 when the command did its work with no failure; 1 on a refusal, a failure on
any item or an authentication stop, with the report always printed.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from vergil_tooling.lib import (
    epics,
    planning_home,
    platform_env,
    session_store,
    shared_paths,
    transcript_archive,
    transcript_sweep,
    trusted_authors,
)
from vergil_tooling.lib.cli import cli_main

if TYPE_CHECKING:
    from vergil_tooling.lib.transcript_sweep import SweepReport

_CLOUD_REFUSAL = (
    "vrg-transcripts runs only on the Mac, on the host or in a Lima VM; "
    "cloud transcripts are not swept or archived yet"
)


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if platform_env.is_cloud():
        return _error(_CLOUD_REFUSAL)
    try:
        paths = shared_paths.load_shared_paths()
        authors = trusted_authors.load_trusted_authors()
    except (shared_paths.SharedPathsError, trusted_authors.TrustedAuthorsNotConfiguredError) as exc:
        return _error(str(exc))
    except ValueError as exc:  # an invalid trusted-authors configuration, named by its message
        return _error(str(exc))
    if args.command == "archive":
        return _run_archive(args, paths, authors)
    orgs = list(dict.fromkeys(args.org or [])) or list(trusted_authors.vergil_orgs(authors))
    if args.command == "sweep":
        return _run_sweep(args, paths, authors, orgs)
    return _run_list(args, paths, orgs)


def _now() -> datetime:
    return datetime.now(UTC)


def _error(message: str) -> int:
    print(f"vrg-transcripts: {message}", file=sys.stderr)
    return 1


def _report_json(report: SweepReport) -> dict[str, object]:
    return {
        "archived": {
            item: {"sessions": count, "bytes": size}
            for item, (count, size) in report.archived.items()
        },
        "deleted": report.deleted,
        "off_convention": report.off_convention,
        "skipped": [{"path": str(skip.path), "reason": skip.reason} for skip in report.skipped],
        "failures": report.failures,
        "stopped": report.stopped,
    }


def _report_text(org: str, report: SweepReport) -> str:
    lines = [f"== {org} =="]
    if report.archived:
        lines.append("archived:")
        lines.extend(
            f"  {item}: {count} session(s), {size} bytes"
            for item, (count, size) in sorted(report.archived.items())
        )
    else:
        lines.append("archived: none")
    lines.append(f"deleted: {report.deleted}")
    for title, entries in (
        ("off-convention", report.off_convention),
        ("skipped", [f"{skip.path}: {skip.reason}" for skip in report.skipped]),
        ("failures", report.failures),
    ):
        if entries:
            lines.append(f"{title} ({len(entries)}):")
            lines.extend(f"  {entry}" for entry in entries)
    if report.stopped is not None:
        lines.append(f"stopped: {report.stopped}")
    return "\n".join(lines)


def _failed(report: SweepReport) -> bool:
    return bool(report.failures) or report.stopped is not None


def _run_sweep(
    args: argparse.Namespace,
    paths: shared_paths.SharedPaths,
    authors: trusted_authors.TrustedAuthors,
    orgs: list[str],
) -> int:
    open_ids = session_store.open_session_ids(Path.home() / ".claude")
    now = _now()
    try:
        for org in orgs:
            planning_home.require_github_home(org)
    except planning_home.PlanningHomeError as exc:
        return _error(str(exc))
    reports: dict[str, SweepReport] = {}
    for org in orgs:
        try:
            reports[org] = transcript_sweep.sweep(
                paths, org, now=now, open_ids=open_ids, authors=authors
            )
        except transcript_sweep.SweepStopped as stop:
            reports[org] = stop.report
            break
        except (shared_paths.SharedPathsError, planning_home.PlanningHomeError) as exc:
            return _error(str(exc))
    stopped = next((r.stopped for r in reports.values() if r.stopped is not None), None)
    if args.json:
        print(
            json.dumps(
                {"orgs": {org: _report_json(r) for org, r in reports.items()}, "stopped": stopped}
            )
        )
    else:
        print("\n\n".join(_report_text(org, r) for org, r in reports.items()))
    return 1 if any(_failed(r) for r in reports.values()) else 0


def _run_archive(
    args: argparse.Namespace,
    paths: shared_paths.SharedPaths,
    authors: trusted_authors.TrustedAuthors,
) -> int:
    try:
        ref = epics.parse_issue_ref(args.ref, default_repo="")
    except ValueError as exc:
        return _error(str(exc))
    open_ids = session_store.open_session_ids(Path.home() / ".claude")
    try:
        report = transcript_sweep.archive_item(
            paths, ref, now=_now(), open_ids=open_ids, authors=authors
        )
    except transcript_sweep.SweepStopped as stop:
        report = stop.report
    except (
        transcript_sweep.ArchiveRefusedError,
        shared_paths.SharedPathsError,
        planning_home.PlanningHomeError,
    ) as exc:
        return _error(str(exc))
    except transcript_sweep.AUTH_ERRORS:
        raise
    except transcript_sweep.READ_ERRORS as exc:
        return _error(f"cannot read {ref.slug}: {exc}")
    print(_report_text(ref.owner, report))
    return 1 if _failed(report) else 0


def _run_list(args: argparse.Namespace, paths: shared_paths.SharedPaths, orgs: list[str]) -> int:
    listing: dict[str, list[dict[str, object]]] = {}
    for org in orgs:
        try:
            items = transcript_archive.list_archive(paths, org)
        except (OSError, transcript_archive.ArchiveManifestError, ValueError) as exc:
            return _error(f"cannot list the archive of {org}: {exc}")
        listing[org] = [
            {"item": item.item, "sessions": item.sessions, "bytes": item.bytes} for item in items
        ]
    if args.json:
        print(json.dumps(listing))
        return 0
    for org, rows in listing.items():
        print(f"== {org} ==")
        if not rows:
            print("  (nothing archived)")
        for row in rows:
            print(f"  {row['item']}: {row['sessions']} session(s), {row['bytes']} bytes")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        prog="vrg-transcripts",
        description="Sweep, archive and list the Claude Code session transcripts.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    sweep = commands.add_parser(
        "sweep", help="archive the quiet sessions of closed epics and delete disposable ones"
    )
    sweep.add_argument("--org", action="append", help="an org to sweep (repeatable); default: all")
    sweep.add_argument("--json", action="store_true", help="print the report as JSON")

    archive = commands.add_parser(
        "archive", help="archive the quiet sessions of one closed epic or planning issue"
    )
    archive.add_argument("ref", help="<owner>/.github#<N> of a closed epic or planning issue")

    listing = commands.add_parser("list", help="show what the archive holds")
    listing.add_argument("--org", action="append", help="an org to list (repeatable); default: all")
    listing.add_argument("--json", action="store_true", help="print the listing as JSON")
    return parser.parse_args(argv)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
