"""Judge Vergil docs sites against the navigation standard (epic .github#1668).

Four modes, one per flag:

- ``--site-dir DIR``, the gate: judge one built site. Findings are ``WARNING:``
  lines and exit 0 in a report-only org (any org the lists do not mark
  enforcing, any org they do not know, and ``--report-only``), and ``ERROR:``
  lines and exit 1 in an enforcing one.
- ``--audit``, run inside one checkout through vrg-container-run: the checkout's
  strict build, its published site and its docs-link hits, each labelled by
  source. The org is judged as enforcing. An audit reports and never enforces.
  A checkout with no ``vergil.toml`` is one ``unjudged`` finding, and nothing
  else is judged.
- ``--coverage ORG``, run on the host where vrg-gh has its credentials: the
  repositories and docs sites of ORG that the lists miss.
- ``--merge JSON ...``: one report from audit and coverage reports written with
  ``--json``. Each finding is labelled with its repo (``org/repo``, the org
  alone for a coverage report, else the input file's path); ``--json`` prints
  the merged report as JSON.

Every audit, coverage and merge exits 1 on any finding and 0 otherwise. An
internal error exits 2 in every mode.
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast, get_args

from vergil_tooling.bin.validate_common import docs_link_findings
from vergil_tooling.bin.vrg_validate import ValidationError, build_site
from vergil_tooling.lib import doc_sites, docs_nav, git
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.config import read_config
from vergil_tooling.lib.docs_nav import Finding, Rule, Source
from vergil_tooling.lib.output import emit_error

if TYPE_CHECKING:
    from collections.abc import Sequence

#: The checkout's config, which the audit reads for its build language.
_CONFIG = "vergil.toml"
#: The checkout's docs site config, which vrg-validate's docs stage builds too.
_DOCS_CONFIG = "docs/site/mkdocs.yml"

_SOURCES: tuple[str, ...] = get_args(Source)
_RULES: tuple[str, ...] = get_args(Rule)


@cli_main
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="vrg-docs-nav-check",
        description="Judge Vergil docs sites against the navigation standard.",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--site-dir", type=Path, help="the built site directory to judge")
    mode.add_argument(
        "--audit",
        action="store_true",
        help="audit this checkout: its strict build, its published site and its docs links",
    )
    mode.add_argument(
        "--coverage",
        metavar="ORG",
        help="report the repositories and docs sites of ORG that the lists miss",
    )
    mode.add_argument(
        "--merge",
        metavar="JSON",
        nargs="+",
        type=Path,
        help="merge audit and coverage reports written with --json into one report",
    )
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="print findings as warnings even in an enforcing org (with --site-dir)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the audit, coverage or merged report as JSON",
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
    if args.report_only and args.site_dir is None:
        parser.error("--report-only applies to --site-dir")
    if args.json and not (args.audit or args.coverage is not None or args.merge is not None):
        parser.error("--json applies to --audit, --coverage and --merge")
    if (args.org is not None or args.repo is not None) and not (
        args.site_dir is not None or args.audit
    ):
        parser.error("--org and --repo apply to --site-dir and --audit")

    try:
        if args.merge is not None:
            return _merge(args.merge, as_json=args.json)
        if args.coverage is not None:
            return _coverage(args.coverage, as_json=args.json)
        if args.audit:
            return _audit(args.org, args.repo, as_json=args.json)
        return _judge(args.site_dir, args.org, args.repo, report_only=args.report_only)
    except Exception as exc:
        # The check's own failure is never a pass: print it and exit 2.
        traceback.print_exc()
        emit_error(f"docs-nav: internal error: {type(exc).__name__}: {exc}")
        return 2


def _identity(org: str | None, repo: str | None) -> tuple[str | None, str | None]:
    """Return the org and repo: the ones given, else the checkout's origin's."""
    if org is not None and repo is not None:
        return org, repo
    origin_org, origin_repo = docs_nav.checkout_identity(git.repo_root())
    return (
        org if org is not None else origin_org,
        repo if repo is not None else origin_repo,
    )


def _judge(site_dir: Path, org: str | None, repo: str | None, *, report_only: bool) -> int:
    if not site_dir.is_dir():
        emit_error(f"docs-nav: site directory not found: {site_dir}")
        return 2
    org, repo = _identity(org, repo)
    notice = docs_nav.org_notice(org)
    if notice is not None:
        print(notice)
    findings = docs_nav.check_site(site_dir, org=org, repo=repo)
    enforcing = not report_only and doc_sites.is_enforcing(org)
    return 1 if docs_nav.report(findings, enforcing=enforcing) else 0


def _audit(org: str | None, repo: str | None, *, as_json: bool) -> int:
    repo_root = git.repo_root()
    org, repo = _identity(org, repo)
    if not (repo_root / _CONFIG).is_file():
        # Without its config the checkout cannot be judged: no build, no fetch, no links pass.
        unjudged = Finding(
            rule="unjudged",
            path=_CONFIG,
            message="vergil.toml is missing: the checkout's config cannot be read",
            source="build",
        )
        return _report([unjudged], mode="audit", org=org, repo=repo, as_json=as_json)
    findings: list[Finding] = []
    if (repo_root / _DOCS_CONFIG).is_file():
        language = _primary_language(repo_root)
        findings += docs_nav.audit_build(
            lambda: _build(repo_root, language), org=org, repo=repo, where=_DOCS_CONFIG
        )
        findings += docs_nav.audit_published_site(org, repo, fetch=docs_nav.http_fetch)
    findings += docs_link_findings(repo_root, org=org)
    return _report(findings, mode="audit", org=org, repo=repo, as_json=as_json)


def _build(repo_root: Path, language: str | None) -> Path:
    """Build the checkout's site; a failed build is the audit's :class:`BuildError`."""
    try:
        return build_site(repo_root, language=language)
    except ValidationError as exc:
        raise docs_nav.BuildError(str(exc)) from exc


def _primary_language(repo_root: Path) -> str | None:
    """The language the docs stage builds with: the checkout's ``vergil.toml``
    primary language. A missing or invalid config is an error, never a default."""
    return read_config(repo_root).project.primary_language


def _coverage(org: str, *, as_json: bool) -> int:
    repos, sites = docs_nav.org_inventory(org)
    findings = docs_nav.coverage(org, repos, sites)
    return _report(findings, mode="coverage", org=org, repo=None, as_json=as_json)


def _merge(paths: Sequence[Path], *, as_json: bool) -> int:
    """Print the merged findings, each labelled with its repo; exit 1 on any finding."""
    labelled: list[tuple[str, Finding]] = []
    for path in paths:
        labelled += _read_report(path)
    if as_json:
        document = {
            "mode": "merge",
            "findings": [{"repo": label, **_finding_json(finding)} for label, finding in labelled],
        }
        print(json.dumps(document, indent=2))
    else:
        for label, finding in labelled:
            print(
                f"docs-nav: {label}: {finding.source}: {finding.rule}: {finding.path}: "
                f"{finding.message}"
            )
        if not labelled:
            print("docs-nav: no findings")
    return 1 if labelled else 0


def _read_report(path: Path) -> list[tuple[str, Finding]]:
    """Read the findings of one audit or coverage report written with ``--json``,
    each with its repo label.

    A file that is not such a report, or holds a finding it cannot read, is an
    error: a merged report never drops a finding it was given.
    """
    report = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(report, dict) or not isinstance(report.get("findings"), list):
        msg = f"{path} is not an audit or coverage report"
        raise ValueError(msg)
    label = _report_label(path, report)
    return [(label, _finding_from_json(path, row)) for row in report["findings"]]


def _report_label(path: Path, report: dict[str, Any]) -> str:
    """The repo a report's findings belong to: ``org/repo``, the org alone for a
    coverage report (no repo), else the input file's path. A report that lacks
    ``org`` or ``repo`` (an older or hand-made one) takes the path too; a value
    that is neither a non-empty string nor null is an error, so a merged label
    is never blank."""
    for key in ("org", "repo"):
        value = report.get(key)
        if value is not None and (not isinstance(value, str) or value == ""):
            msg = f"{path} has a malformed {key}: {value!r}"
            raise ValueError(msg)
    org, repo = report.get("org"), report.get("repo")
    if org is None:
        return str(path)
    if repo is None:
        return cast("str", org)
    return f"{org}/{repo}"


def _finding_from_json(path: Path, row: object) -> Finding:
    if not isinstance(row, dict):
        msg = f"{path} has a finding that is not an object: {row!r}"
        raise ValueError(msg)
    source, rule = row.get("source"), row.get("rule")
    where, message = row.get("path"), row.get("message")
    if (
        source not in _SOURCES
        or rule not in _RULES
        or not isinstance(where, str)
        or not isinstance(message, str)
    ):
        msg = f"{path} has a malformed finding: {row!r}"
        raise ValueError(msg)
    return Finding(
        rule=cast("Rule", rule),
        path=where,
        message=message,
        source=cast("Source", source),
    )


def _finding_json(finding: Finding) -> dict[str, str | None]:
    return {
        "source": finding.source,
        "rule": finding.rule,
        "path": finding.path,
        "message": finding.message,
    }


def _report(
    findings: list[Finding],
    *,
    mode: str,
    org: str | None,
    repo: str | None,
    as_json: bool,
) -> int:
    """Print a report and return its exit code: 1 on any finding, else 0."""
    if as_json:
        document = {
            "mode": mode,
            "org": org,
            "repo": repo,
            "findings": [_finding_json(finding) for finding in findings],
        }
        print(json.dumps(document, indent=2))
    else:
        for finding in findings:
            print(f"docs-nav: {finding.source}: {finding.rule}: {finding.path}: {finding.message}")
        if not findings:
            print("docs-nav: no findings")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
