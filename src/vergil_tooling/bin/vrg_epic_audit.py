"""Print the epic/task drift audit (read-only safety net).

See :mod:`vergil_tooling.lib.epic_audit`. Surfaces work that slipped through
auto-close so a human can close it.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from vergil_tooling.lib import (
    coordinated_release,
    epic_audit,
    epic_chain,
    epics,
    forge_epics,
    github,
    identity_mode,
    outsider_report,
    proxies,
    security_records,
    trust,
)
from vergil_tooling.lib.automation_identity import AutomationIdentityError
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.pr_workflow import reported
from vergil_tooling.lib.release_groups import audit as group_audit
from vergil_tooling.lib.release_groups import record as group_record
from vergil_tooling.lib.repo_owner.model import OwnerReadError
from vergil_tooling.lib.trusted_authors import (
    GITHUB_ACTIONS_ENV,
    TrustedAuthorsNotConfiguredError,
    load_trusted_authors,
    org_config,
    vergil_orgs,
)

if TYPE_CHECKING:
    from vergil_tooling.lib import epic_docs, roadmap
    from vergil_tooling.lib.trusted_authors import TrustedAuthors

_DEFAULT_WINDOW_DAYS = 30


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    # The outsider report (epic vergil-project/.github#1467, spec §6.5) is a
    # separate read-only mode across the listed orgs, not the cwd's org.
    if args.untrusted:
        return _outsider_report(args)
    # Epic-scoped enumeration is a distinct, read-only mode: resolve the epic ref
    # and emit its children (with states) as machine-readable JSON, bypassing the
    # drift-audit path entirely (issue #2538). Resolved with no sentinel, so the
    # 'adhoc' sentinel (which *creates* an epic) is not reachable from an
    # enumeration; a continuation's ref resolves to its chain's head. With no
    # task to anchor on, a bare '#N' reads against the current repo's epic home
    # (#3415), and the existence check behind it runs under the current repo
    # owner's App token.
    if args.epic is not None:
        if forge_epics.on_forge():
            return _forge_epic_listing(args.epic)
        repo = github.current_repo()
        try:
            with github.target_org(repo.split("/", 1)[0]):
                epic = epics.resolve_epic_ref(args.epic, repo=repo, sentinels=False)
        except ValueError as exc:
            print(f"vrg-epic-audit: {exc}", file=sys.stderr)
            return 1
        return _epic_listing(epic)
    # Gate the write path before any network work beyond the identity check, so a
    # refused run is cheap and unambiguous. An identity error is reported, not raised.
    if args.close:
        try:
            allowed = _close_allowed()
        except AutomationIdentityError as exc:
            print(f"vrg-epic-audit: {exc}", file=sys.stderr)
            return 1
        if not allowed:
            print(
                "vrg-epic-audit: --close is allowed only as the verified automation "
                "identity (the scheduled sweep) or as a human outside GitHub Actions; "
                "this session is refused. Run without --close to preview the drift.",
                file=sys.stderr,
            )
            return 1
    org = github.detect_org()
    if org is None:
        print(
            "vrg-epic-audit: could not determine the GitHub org from this "
            "repo's 'origin' remote; run it from inside a repo in the org you "
            "want to audit.",
            file=sys.stderr,
        )
        return 1
    # Every read and write runs under the audited org's token, never the cwd
    # repo's: --close writes to the audited org's issues, which only that org's
    # installation can do (#3513).
    with github.target_org(org):
        return _audit(args, org)


def _close_allowed() -> bool:
    """Return True when this run may ``--close``: the verified automation identity, or a human.

    ``is_automation()`` is checked first. A human may close only outside GitHub
    Actions and with no agent indicated. Raises
    :class:`AutomationIdentityError` when ``VRG_AUTOMATION_APP`` is set and the
    identity cannot be verified or contradicts an agent signal.
    """
    if identity_mode.is_automation():
        return True
    return (
        identity_mode.is_human()
        and not identity_mode.agent_indicated()
        and os.environ.get(GITHUB_ACTIONS_ENV) != "true"
    )


def _outsider_report(args: argparse.Namespace) -> int:
    """List the untrusted activity of ``--org``, or of every listed org, since ``--since``.

    Metadata and links only; under GitHub Actions, counts by kind only. A
    read failure (a search GitHub would cut short included) prints nothing on
    stdout and exits 1.
    """
    try:
        authors = load_trusted_authors()
        listed = vergil_orgs(authors)
        if args.org is None:
            orgs = list(listed)
        else:
            match = next((o for o in listed if o.casefold() == args.org.casefold()), None)
            if match is None:
                print(
                    f"vrg-epic-audit: {args.org} is not a Vergil org: the configuration"
                    f" has no [orgs.{args.org}] stanza",
                    file=sys.stderr,
                )
                return 1
            orgs = [match]
        items: list[outsider_report.OutsiderItem] = []
        for org in orgs:
            with github.target_org(org):
                items += outsider_report.outsider_activity(org, since=args.since, authors=authors)
    except github.MissingGitHubTokenError:
        raise  # cli_main prints the auth message
    except (trust.TrustReadError, TrustedAuthorsNotConfiguredError, ValueError) as exc:
        print(f"vrg-epic-audit: {exc}", file=sys.stderr)
        return 1
    under_actions = os.environ.get(GITHUB_ACTIONS_ENV) == "true"
    render = outsider_report.render_counts if under_actions else outsider_report.render
    print(render(items, orgs=orgs, since=args.since))
    return 0


def _forge_epic_listing(ref: str) -> int:
    """Print a forge epic's children as JSON; exit 1 on a read or refusal (spec §7.11).

    The forge's dependency links give the members and their open blockers. The
    proxy, chain, release-group and GitHub reads of :func:`_epic_listing` do not
    apply on the forge, so ``containers`` is 1 and no ``primary`` or ``groups``
    is printed. Nothing here reads GitHub.
    """
    try:
        epic = forge_epics.resolve_epic_ref(ref, repo=forge_epics.current_repo())
        children = forge_epics.children(epic)
    except (
        forge_epics.ForgeEpicError,
        ValueError,
        trust.UntrustedContentError,
        trust.TrustReadError,
        coordinated_release.GroupError,
    ) as exc:
        print(f"vrg-epic-audit: {exc}", file=sys.stderr)
        return 1
    print(epic_audit.render_epic_children(epic, children, containers=1))
    return 0


def _epic_listing(epic: epics.IssueRef) -> int:
    """Print *epic*'s children, its proxies' included, as JSON; exit 1 on link drift.

    A ``Primary:``/``Proxy:`` disagreement fails the listing, never only reports
    it, so the retrospective gate stops on it (epic vergil-project/.github#1417):
    the problems go to stderr and no JSON is printed. On a proxy the JSON names
    its primary. A proxy body the trust layer does not trust, or cannot read in
    full, gives no link (spec §5.2 of epic vergil-project/.github#1467): the
    stop goes to stderr, metadata only, and no JSON is printed.

    The JSON's ``groups`` key lists the epic's live release groups, each with
    whether it is runnable and its open outside blockers (epic
    vergil-project/.github#1672, spec §5.3). A group that cannot be read fails
    the listing with exit 1: the error goes to stderr and no JSON is printed.

    Each open child carries its open blockers and a ``blocked`` flag (#5124).
    An open child's body that is not trusted or cannot be read in full, or a
    native blocked-by list that cannot be read in full, fails the listing the
    same way: never "no blockers".

    Each child carries ``coordinated_release``, the ref its ``Coordinated
    release:`` line names (or null), and ``in_window``, true while a coordinated
    release task owns a repo of its group (spec §5.4). A child whose line is
    untrusted, unreadable or malformed fails the listing the same way: never null.
    A group or report that cannot be read, or an ownership ref that is held
    but unreadable, fails it too.

    The JSON's ``containers`` key counts *epic*'s chain of containers, the
    head included (epic vergil-project/.github#1609). A chain that breaks a
    rule of spec §4.1 fails the listing: the drift (the epic, the container
    and the rule) goes to stderr and no JSON is printed. A closed
    continuation in an open chain is no drift: it is counted, and noted on
    stderr.
    """
    try:
        problems = epic_audit.proxy_link_problems(epic)
        if problems:
            for problem in problems:
                print(f"vrg-epic-audit: proxy link drift: {problem}", file=sys.stderr)
            return 1
        with github.target_org(epic.owner):
            chain = epic_chain.containers(epic)
        for container in chain[1:]:
            if container.state == "CLOSED" and chain[0].state != "CLOSED":
                print(
                    f"vrg-epic-audit: note: continuation {container.ref.slug} of epic"
                    f" {epic.slug} is closed; its items are still listed",
                    file=sys.stderr,
                )
        children = epic_audit.epic_children_with_blockers(epic)
        with github.target_org(epic.owner):
            primary = proxies.primary_of(epic) if proxies.is_proxy_ref(epic) else None
        groups = group_audit.group_status(epic)
    except proxies.ProxyLinkError as exc:
        print(f"vrg-epic-audit: proxy link drift: {exc}", file=sys.stderr)
        return 1
    except epic_chain.ChainDriftError as exc:
        print(f"vrg-epic-audit: epic {epic.slug}: {exc}", file=sys.stderr)
        return 1
    except (
        trust.UntrustedContentError,
        trust.TrustReadError,
        epics.NativeBlockersReadError,
        group_record.GroupRecordError,
        coordinated_release.GroupError,
        reported.ReportError,
        OwnerReadError,
    ) as exc:
        print(f"vrg-epic-audit: {exc}", file=sys.stderr)
        return 1
    print(
        epic_audit.render_epic_children(
            epic, children, containers=len(chain), primary=primary, groups=groups
        )
    )
    return 0


def _audit(args: argparse.Namespace, org: str) -> int:
    """The drift audit (and, with ``--close``, its passes) of *org*, under its token.

    Every pass acts only on trusted content (epic vergil-project/.github#1467,
    spec §5.2 and §5.3), with or without ``--close``: the trusted authors are
    loaded once, and an org with no ``[orgs.<org>]`` stanza is not a Vergil
    org, so it is reported and never swept. A batch run stops the item, not
    the run: each stop is added to one :class:`trust.BatchStops`, named on
    stderr at the end (counted under GitHub Actions), and exits 1.
    """
    try:
        authors = load_trusted_authors()
    except (TrustedAuthorsNotConfiguredError, ValueError) as exc:
        print(f"vrg-epic-audit: {exc}", file=sys.stderr)
        return 1
    if org_config(authors, org) is None:
        print(
            f"vrg-epic-audit: {org} is not a Vergil org (the configuration has no"
            f" [orgs.{org}] stanza); it is not swept",
            file=sys.stderr,
        )
        return 0
    # An owner with no .github has no home to audit (#3613).
    home = epics.require_org_home(org)
    stops = trust.BatchStops()
    since = (datetime.now(UTC) - timedelta(days=args.window_days)).date().isoformat()
    tasks = epic_audit.task_drift(since, org=org, stops=stops, authors=authors)
    epics_drift = epic_audit.epic_drift(org, stops=stops, authors=authors)
    # One listing of the home's epics feeds both per-epic checks (epic .github#819).
    # The home is always in the audited org, so the org's token reads it.
    home_epics = epic_audit.list_home_epics(home)
    closed_epic_open_children = epic_audit.closed_epic_open_child(
        org, stops=stops, authors=authors, home=home, listing=home_epics
    )
    # The proxy close pass (epic .github#1417): an open proxy whose primary has
    # closed. A proxy whose link fails is collected, never raised mid-run, so
    # every other pass still runs; the exit status reflects it at the end.
    proxy_plan, proxy_errors = epic_audit.proxy_closures(
        home, stops=stops, authors=authors, listing=home_epics
    )
    for error in proxy_errors:
        print(f"vrg-epic-audit: proxy link error: {error}", file=sys.stderr)
    if args.close:
        return _close(
            args,
            org,
            home,
            home_epics,
            stops,
            authors,
            tasks=tasks,
            epics_drift=epics_drift,
            closed_epic_open_children=closed_epic_open_children,
            proxy_plan=proxy_plan,
            proxy_errors=proxy_errors,
        )
    epics_outside = epic_audit.epic_outside_dotgithub(org)
    stray = epic_audit.stray_dotgithub_issue(org)
    # An operational child whose body is untrusted is counted in the report,
    # named on stderr, and exits 1 (#4971).
    # An epic whose status cannot be read is named on stderr and exits 1; the rest are audited.
    pending_failures: list[str] = []
    pending_operational = epic_audit.operational_pending(
        org, stops=stops, failures=pending_failures
    )
    for failure in pending_failures:
        print(f"vrg-epic-audit: operational status cannot be read: {failure}", file=sys.stderr)
    closed_operational_no_success = epic_audit.closed_operational_without_success(org)
    # Read-only preview of the ad-hoc drain the --close sweep would perform (epic
    # #238): apply=False mutates nothing. It reads under the org's token, as
    # every read here does (#3513).
    now = datetime.now(UTC)
    preview = epics.drain_adhoc_org(org, apply=False, now=now)
    pmoved = sum(len(p.moves) for p in preview)
    print(f"Ad-hoc drain (preview): {pmoved} child(ren) would be archived.")
    queue_preview = epics.drain_standing_org(org, apply=False, now=now)
    qpmoved = sum(len(p.moves) for p in queue_preview)
    print(f"Intake/planning drain (preview): {qpmoved} child(ren) would be archived.")
    # Read-only preview of the orphan pass: one shared enumeration, no writes
    # (an absent intake epic is named, not created).
    issues = epic_audit.open_issues(org)
    parents = epic_audit.body_only_parents(org, stops=stops, authors=authors, issues=issues)
    # Read-only preview of the security-records pass (the reads of
    # vrg-security-record sync, no state writes). --close never runs it. An open
    # issue with a Security advisory: line but no security label is reported
    # with its broken pairs, by ref alone (spec 6.3 of .github#1331; #4996).
    unlabelled = epic_audit.unlabelled_advisory_lines(
        org, stops=stops, authors=authors, issues=issues
    )
    security_rc = security_records.records_pass(
        org, apply=False, prog="vrg-epic-audit", unlabelled=unlabelled
    )
    # The release-group audit reads the shared listing and trusted authors; it repairs nothing.
    group_problems = group_audit.group_findings(org, home=home, listing=home_epics, authors=authors)
    print(
        epic_audit.render(
            tasks,
            epics_drift,
            org=org,
            window_days=args.window_days,
            epics_outside=epics_outside,
            stray=stray,
            pending_operational=pending_operational,
            closed_operational_no_success=closed_operational_no_success,
            closed_epic_open_children=closed_epic_open_children,
            orphans=epic_audit.orphan_drift(org, parents=parents, issues=issues),
            retired_labels=epic_audit.retired_label_drift(org, issues=issues),
            body_only=list(parents.pairs),
            misplaced=epic_audit.misplaced_archives(org, issues=issues),
            epic_docs_findings=epic_audit.epic_documents(org, home=home, listing=home_epics),
            proxy_link_drift=epic_audit.proxy_link_drift(home, stops=stops, listing=home_epics),
            proxy_closures=proxy_plan,
            proxy_errors=proxy_errors,
            misplaced_adhoc=epic_audit.misplaced_adhoc(org, issues=issues),
            chain_drift=epic_audit.chain_drift(home, listing=home_epics),
        )
    )
    if group_problems:
        print(group_audit.render_findings(group_problems))
    stops.print_summary(sys.stderr)
    # A preview with a broken proxy link, a stopped item, an unreadable epic or a release-group
    # finding never exits clean.
    if proxy_errors or stops.stopped or pending_failures or group_problems:
        return 1
    return security_rc


def _close(  # noqa: PLR0913 - the passes' shared reads, made once by _audit
    args: argparse.Namespace,
    org: str,
    home: str,
    home_epics: list[epic_docs.EpicRecord],
    stops: trust.BatchStops,
    authors: TrustedAuthors,
    *,
    tasks: list[epic_audit.TaskDrift],
    epics_drift: list[roadmap.EpicSummary],
    closed_epic_open_children: list[epic_audit.EpicOpenChildViolation],
    proxy_plan: list[epic_audit.ProxyClosure],
    proxy_errors: list[str],
) -> int:
    """Apply the ``--close`` passes of *org*, from the reads :func:`_audit` made."""
    closed = epic_audit.close_drift(tasks, epics_drift, org=org)
    proxy_drift = epic_audit.close_proxies(proxy_plan)
    proxies_closed = [c.proxy.slug for c in proxy_plan if not c.open_tasks]
    # The chain heals (epic vergil-project/.github#1609, spec §4.7), before the
    # drains, so an adopted orphan's closed items drain with the rest: heal a
    # full tail or duplicate continuations, close the open continuations of a
    # closed head, and adopt each orphan of an open head, rolling it up again.
    heals = epic_audit.heal_chains(epic_audit.chain_drift(home, listing=home_epics))
    chained = epic_audit.chained_epics(home, listing=home_epics)
    # Backstop ad-hoc drain (epic #238): drain closed children of every live
    # ad-hoc epic into per-quarter archives and close past archives, under the
    # org's token that main() scopes the whole audit to (spec §7), matching
    # vrg-adhoc-epic and vrg-epic-move. The intake, planning and deferred
    # queue epics (epic vergil-project/.github#176) and the hoshin epic
    # (epic vergil-project/.github#1417) drain the same way.
    now = datetime.now(UTC)
    drained = epics.drain_adhoc_org(org, apply=True, now=now)
    queue_drained = epics.drain_standing_org(org, apply=True, now=now)
    # One org-wide enumeration feeds every orphan-pass check.
    issues = epic_audit.open_issues(org)
    moved = sum(len(p.moves) for p in drained)
    closed_archives = sum(len(p.close) for p in drained)
    print(f"Ad-hoc drain: {moved} child(ren) archived, {closed_archives} past archive(s) closed.")
    qmoved = sum(len(p.moves) for p in queue_drained)
    qclosed = sum(len(p.close) for p in queue_drained)
    print(f"Intake/planning drain: {qmoved} child(ren) archived, {qclosed} past archive(s) closed.")
    # The trusted-comment checks run here too: the sweep reads the delivered
    # configuration (spec §5.1a of epic vergil-project/.github#1467).
    print(
        epic_audit.render_closed(
            closed,
            org=org,
            window_days=args.window_days,
            # Closed is closed (.github#1609): reported for a human, never reopened.
            closed_epic_open_children=closed_epic_open_children,
            misplaced=epic_audit.misplaced_archives(org, issues=issues),
            proxies_closed=proxies_closed,
            proxy_drift=proxy_drift,
            proxy_errors=proxy_errors,
            proxy_link_drift=epic_audit.proxy_link_drift(home, stops=stops, listing=home_epics),
            misplaced_adhoc=epic_audit.misplaced_adhoc(org, issues=issues),
            chain_heals=heals,
            chained=chained,
        )
    )
    for line in heals.unhealed:
        print(f"vrg-epic-audit: chain drift not healed: {line}", file=sys.stderr)
    # No security-records pass here: it lists and writes security advisories,
    # which the sweep's scoped token cannot do (vergil-tooling#4313). The
    # human or the user agent runs it with vrg-security-record sync.
    orphan_rc = _apply_orphan_pass(org, issues, stops=stops, authors=authors)
    # The release-group check runs after the drift-close pass and the other passes, so it reads
    # the groups as they now stand (epic vergil-project/.github#1672, spec §5.6). It repairs
    # nothing: each broken group is reported, and the sweep exits 1.
    group_problems = group_audit.group_findings(org, home=home, listing=home_epics, authors=authors)
    if group_problems:
        print(group_audit.render_findings(group_problems))
    stops.print_summary(sys.stderr)
    return 1 if proxy_errors or stops.stopped or heals.unhealed or group_problems else orphan_rc


def _apply_orphan_pass(
    org: str,
    issues: list[epic_audit.OpenIssue],
    *,
    stops: trust.BatchStops,
    authors: TrustedAuthors,
) -> int:
    """Apply the orphan pass (epic .github#176) after the existing ``--close`` passes.

    Order: nativize body-only ``Parent:`` links -> strip retired kind labels ->
    attach orphans to intake. Every write runs under the org's token that
    main() scopes the whole audit to. Every link goes through the epic's chain
    (epic vergil-project/.github#1609): an intake queue at or past the cap of
    95 open items is a nudge line on stdout to run intake review, never a
    stop. An item whose epic refuses it (closed, or at the depth limit) is
    not linked and the epic is not reopened: it is named on stderr
    with the epic, the pass goes on, and it exits 1 at the end (closed is
    closed). An issue the trust layer cannot read is a stop on that issue
    alone, added to *stops*.
    """
    parents = epic_audit.body_only_parents(org, stops=stops, authors=authors, issues=issues)
    nativized = epic_audit.nativize_parents(list(parents.pairs))
    _print_refused(nativized)
    print(f"Body-only Parent: links nativized: {nativized.linked}.")
    stripped = epic_audit.strip_retired_labels(epic_audit.retired_label_drift(org, issues=issues))
    print(f"Retired kind labels stripped: {stripped} issue(s).")
    orphans = epic_audit.orphan_drift(org, parents=parents, issues=issues)
    attached = epic_audit.attach_orphans(orphans, stops=stops, authors=authors)
    _print_refused(attached)
    print(f"Orphans attached to intake: {attached.linked}.")
    for nudge in attached.nudges:
        print(nudge)
    return 1 if nativized.refused or attached.refused else 0


def _print_refused(result: epic_audit.LinkPass) -> None:
    """Name on stderr each item a link pass left unlinked because its epic refused it."""
    for line in result.refused:
        print(f"vrg-epic-audit: {line}", file=sys.stderr)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="vrg-epic-audit",
        description=(
            "Report epic/task drift and invariant violations for the current "
            "repo's GitHub org: merged PRs whose Ref'd task is still open, open "
            "non-perpetual epics whose children are all closed, and issues in "
            "the wrong place (epics outside .github; stray .github issues; "
            "orphans with no epic parent), and each epic's Documents section "
            "(present and well formed; on a closed epic, nothing pending and "
            "every link naming a file; checked only without --close), and the "
            "release groups of each open development or proxy epic that are "
            "broken (a split, a closed member no merged PR closes, a rule break, "
            "an edited record, or an unreadable log; a 'Release groups' section, "
            "and exit 1). Read-only by default; pass --close (as a human outside GitHub "
            "Actions, or as the verified automation identity) to close "
            "the drift it finds (invariant violations are report-only)."
        ),
        epilog=(
            "Scope: the org is auto-detected from this repo's 'origin' remote, "
            "so run it from inside a repo in the org you want to audit (--org "
            "applies to --untrusted only). Output is Markdown on stdout. Every "
            "read and write runs under the audited org's token."
        ),
    )
    parser.add_argument(
        "--window-days",
        type=_positive_int,
        default=_DEFAULT_WINDOW_DAYS,
        metavar="N",
        help=(f"How many days back to scan for merged PRs (default: {_DEFAULT_WINDOW_DAYS})."),
    )
    parser.add_argument(
        "--epic",
        metavar="REF",
        help=(
            "Enumerate a single epic's child tasks as machine-readable JSON "
            "instead of running the drift audit. REF is an epic ref "
            "('owner/repo#N', used as written, or a bare '#N' resolved against "
            "the current repo's epic home, '<org>/.github'). "
            'Emits {"epic": <slug>, "containers": <n>, "children": [{repo, number, title, '
            "state, open_blockers, blocked, coordinated_release, in_window}, ...]} — a stable "
            "array of objects "
            "(native sub-issues, with the portable Parent: reflink fallback), so "
            "'.children[] | select(.state==\"OPEN\")' lists the open children "
            "without brittle jq against GitHub's raw subIssues shape. "
            "open_blockers lists, as owner/repo#N refs, the issues not closed "
            "that an open child is blocked by (native blocked-by links and "
            "trusted Blocked-by: body lines; always [] on a closed child), and "
            "blocked is true iff it is not empty. A blocker list that cannot be "
            "read in full, or an open child's body that is not trusted, exits 1 "
            "with no JSON. containers counts the epic's chain of containers, "
            "the epic included (1 for an epic with no continuation); a chain "
            "that breaks a chain rule exits 1 with the drift on stderr and no "
            "JSON. The children "
            "of every proxy epic the epic's trusted 'Proxy:' comments name are "
            "listed beside its own, and on a proxy the JSON gains a "
            '"primary": <slug> key. A Primary:/Proxy: link that is broken or '
            "disagrees exits 1 with the problems on stderr and no JSON. coordinated_release "
            "is the ref a child's 'Coordinated release:' line names (or null), and in_window "
            "is true while a coordinated release task owns a repo of the child's group. A "
            "child whose line is untrusted, unreadable or malformed, or an ownership ref held "
            "but unreadable, exits 1 with no JSON; it is never reported as null. Read-only; "
            "ignores the drift-audit flags."
        ),
    )
    parser.add_argument(
        "--close",
        action="store_true",
        help=(
            "Close the drifted task issues and rolled-up epics instead of only "
            "reporting them, each epic with its whole chain of continuations; "
            "an epic closed while a child is still open is "
            "reported for a human and never reopened. Close "
            "each proxy epic whose primary has closed and which has no open task "
            "(one with an open task is reported and left open). Heal each chained "
            "epic's drift (a full tail, duplicate continuations, the open "
            "continuations of a closed epic, and orphaned continuations, adopted "
            "and rolled up again); drift it cannot heal is reported and exits 1, "
            "and each open development or proxy epic with a continuation is "
            "reported. Then "
            "run the org-wide orphan pass: link body-only Parent: lines natively, "
            "remove the retired triage/idea/research labels, and attach every "
            "orphan to its intake epic through its chain (an intake queue at 95 "
            "open items or more is a line to run intake review; exit 1, after the "
            "rest of the pass, naming each item whose epic refuses it, as a closed "
            "epic does). --close makes "
            "no security-advisory call: it does "
            "not sync advisory states or check advisory/issue pairs; run "
            "'vrg-security-record sync' for that. Last, report each broken "
            "release group (a 'Release groups' section; it repairs nothing, and "
            "exits 1). A "
            "allowed only as the verified automation identity (the scheduled "
            "reconciliation sweep) or as a human outside GitHub Actions; refused "
            "for any agent. Default: read-only."
        ),
    )
    parser.add_argument(
        "--untrusted",
        action="store_true",
        help=(
            "Print the outsider report instead of the drift audit: across the "
            "repos of every org listed in the Vergil configuration (or of --org), "
            "the issues and PRs opened by untrusted accounts, untrusted comments, "
            "reviews and inline review comments, untrusted edits and renames of "
            "trusted content, and untrusted closes and reopens, done since "
            "--since. Possible tampering (edits, renames, closes) is listed "
            "first, then the rest, each newest first. Metadata and links only, "
            "never the untrusted text; under GitHub Actions, counts only. "
            "Read-only. Needs --since; ignores the drift-audit flags."
        ),
    )
    parser.add_argument(
        "--since",
        type=_since,
        metavar="ISO",
        help=(
            "With --untrusted: list what was done at or after this ISO 8601 "
            "date (midnight UTC) or time with a zone (e.g. 2026-11-21T08:00:00Z)."
        ),
    )
    parser.add_argument(
        "--org",
        metavar="ORG",
        help="With --untrusted: report on this listed org only.",
    )
    args = parser.parse_args(argv)
    if args.untrusted:
        if args.since is None:
            parser.error("--untrusted needs --since")
        if args.epic is not None or args.close:
            parser.error("--untrusted cannot be combined with --epic or --close")
    elif args.since is not None or args.org is not None:
        parser.error("--since and --org need --untrusted")
    return args


def _since(raw: str) -> str:
    try:
        outsider_report.parse_since(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None
    return raw


def _positive_int(raw: str) -> int:
    value = int(raw)
    if value < 1:
        msg = "must be a positive integer"
        raise argparse.ArgumentTypeError(msg)
    return value


if __name__ == "__main__":
    sys.exit(main())
