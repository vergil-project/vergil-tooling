"""Judge a built docs site against the navigation standard (epic .github#1668).

The gate form runs the rules on one built site. Findings are ``WARNING:`` lines
and exit 0 in a report-only org (any org the lists do not mark enforcing, any
org they do not know, and ``--report-only``), and ``ERROR:`` lines and exit 1
in an enforcing one. An internal error exits 2 in either mode.
"""

from __future__ import annotations

import argparse
import sys
import traceback
from pathlib import Path

from vergil_tooling.lib import doc_sites, docs_nav, git
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.output import emit_error


@cli_main
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="vrg-docs-nav-check",
        description="Judge a built docs site against the navigation standard.",
    )
    parser.add_argument(
        "--site-dir",
        type=Path,
        required=True,
        help="the built site directory to judge",
    )
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="print findings as warnings even in an enforcing org",
    )
    parser.add_argument(
        "--org",
        default=None,
        help="the site's GitHub owner (default: from the checkout's origin)",
    )
    parser.add_argument(
        "--repo",
        default=None,
        help="the site's repository name (default: from the checkout's origin)",
    )
    args = parser.parse_args(argv)

    try:
        return _judge(args.site_dir, args.org, args.repo, report_only=args.report_only)
    except Exception as exc:
        # The check's own failure is never a pass: print it and exit 2.
        traceback.print_exc()
        emit_error(f"docs-nav: internal error: {type(exc).__name__}: {exc}")
        return 2


def _judge(site_dir: Path, org: str | None, repo: str | None, *, report_only: bool) -> int:
    if not site_dir.is_dir():
        emit_error(f"docs-nav: site directory not found: {site_dir}")
        return 2
    if org is None or repo is None:
        origin_org, origin_repo = docs_nav.checkout_identity(git.repo_root())
        org = org if org is not None else origin_org
        repo = repo if repo is not None else origin_repo
    notice = docs_nav.org_notice(org)
    if notice is not None:
        print(notice)
    findings = docs_nav.check_site(site_dir, org=org, repo=repo)
    enforcing = not report_only and doc_sites.is_enforcing(org)
    return 1 if docs_nav.report(findings, enforcing=enforcing) else 0


if __name__ == "__main__":
    sys.exit(main())
