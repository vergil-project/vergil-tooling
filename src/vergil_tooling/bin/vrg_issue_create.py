"""Create a GitHub issue and link it under an epic in one atomic step.

Every issue must be born linked to an epic (a native sub-issue), so this is the
only sanctioned issue-creation path: ``vrg-gh`` denies raw ``gh issue create``
and redirects here. ``--epic`` is required — pass ``--epic adhoc`` to target the
target repo's ad-hoc epic, ``--epic intake`` / ``--epic planning`` for its intake
or planning queue epic, ``--epic hoshin`` for its org's hoshin epic (the hoshin
review's logbook tasks, always in ``<org>/.github``), ``--epic operations`` for
its org's operations epic (the ops issues of unattended jobs, also always in
``<org>/.github``), or an explicit ``owner/repo#N`` / ``#N`` epic ref.

The target repo is ``--repo`` (default: the current repo). The sentinels and a
bare ``#N`` are all read against it, never the cwd repo: ``#N`` is issue N in the
target repo's epic home, ``<org>/.github``. A fully qualified ``owner/repo#N`` is taken as
written (#3409, #3411).

A planning item is created in the planning epic's home repo, ``<org>/.github``,
not in ``--repo``, because the planning epic's docs PR can close only an item in
its own repo (#5543). A note on stderr names both repos when that happens.

If the issue is created but the link fails, the created issue's URL is reported
so it is never a silent orphan; recover with ``vrg-epic-move``. The link goes
through the chain layer (:mod:`~vergil_tooling.lib.epic_chain`), and its
capacity check runs before the issue is created: a closed epic and an epic
at GitHub's nesting limit are refused with
nothing created (epic vergil-project/.github#1609).
"""

from __future__ import annotations

import argparse
import re
import sys
from importlib import resources
from pathlib import Path

from vergil_tooling.lib import coordinated_release, epic_chain, epics, github
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.labels import ensure_labels_or_report
from vergil_tooling.lib.process_errors import error_text


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    repo = args.repo or github.current_repo()
    owner = repo.split("/", 1)[0]
    # The deferred queue is entered only through vrg-intake-route, which records
    # the deferral (#3673). Refused before resolving: resolving the sentinel
    # would create the epic.
    if args.epic == epics.DEFERRED.sentinel:
        print(
            f"vrg-issue-create: refusing --epic {args.epic}: {epics.DEFERRED_ROUTE_ONLY}",
            file=sys.stderr,
        )
        return 1
    # Pre-network cross-org guard: the issue and its epic must share an owner so
    # one App-installation token reaches both (#2070). The standing sentinels
    # (adhoc/intake/planning/hoshin/operations) and a bare '#N' all resolve within *repo*'s epic
    # or queue home (in *repo*'s org), so only a qualified epic ref can diverge
    # (#3514).
    if args.epic not in epics.EPIC_SENTINELS:
        try:
            epic_owner = epics.parse_issue_ref(args.epic, default_repo=repo).owner
        except ValueError as exc:
            print(f"vrg-issue-create: {exc}", file=sys.stderr)
            return 1
        # GitHub owner names are case-insensitive: compare them without case (#5632).
        if epic_owner.lower() != owner.lower():
            print(
                "vrg-issue-create: cross-org operation is out of scope: issue owner "
                f"{owner!r} != epic owner {epic_owner!r}",
                file=sys.stderr,
            )
            return 1

    # Build the issue body/labels. A scaffolded kind stamps its label + template
    # body; an operational kind also renders its Blocked-by reflinks, while
    # retrospective is a plain PR-workable task that
    # merely carries a scaffold. A plain task passes the caller's body/labels
    # through unchanged.
    labels = list(args.label)
    body = args.body
    body_file = args.body_file
    deps: list[epics.IssueRef] = []
    if args.kind == "task" and args.blocked_by:
        # A plain task carries its dependencies as the same portable Blocked-by:
        # reflinks the operational scaffolds use, appended to the caller's body
        # (#2269). The dependency machinery (epics.blockers_of) is already
        # generic; this is purely unlocking the creation edge for plain tasks.
        try:
            deps = [epics.parse_issue_ref(ref, default_repo=repo) for ref in args.blocked_by]
        except ValueError as exc:
            print(f"vrg-issue-create: invalid --blocked-by ref: {exc}", file=sys.stderr)
            return 1
        if body_file is not None:
            try:
                base = Path(body_file).read_text(encoding="utf-8")
            except OSError as exc:
                print(f"vrg-issue-create: cannot read --body-file: {exc}", file=sys.stderr)
                return 1
        else:
            base = body
        body = _append_blocked_by(base, deps)
        body_file = None
    elif args.kind != "task":
        sections: dict[str, str] | None = None
        if args.body_file and args.kind not in _OPERATIONAL_KINDS:
            print(
                f"vrg-issue-create: --body-file is not compatible with --kind {args.kind} "
                f"(the {args.kind} scaffold defines the body)",
                file=sys.stderr,
            )
            return 1
        if args.body_file:
            # An operational body file fills the scaffold's sections; the
            # scaffold keeps its frame (#4348).
            if args.body:
                print(
                    f"vrg-issue-create: --body is not compatible with --body-file for "
                    f"--kind {args.kind} (the file's '## Intro' section is the intro)",
                    file=sys.stderr,
                )
                return 1
            try:
                text = Path(args.body_file).read_text(encoding="utf-8")
            except OSError as exc:
                print(f"vrg-issue-create: cannot read --body-file: {exc}", file=sys.stderr)
                return 1
            try:
                sections = _parse_operational_sections(text, kind=args.kind)
            except ValueError as exc:
                print(f"vrg-issue-create: --body-file {args.body_file}: {exc}", file=sys.stderr)
                return 1
        if args.kind in _OPERATIONAL_KINDS:
            try:
                deps = [epics.parse_issue_ref(ref, default_repo=repo) for ref in args.blocked_by]
            except ValueError as exc:
                print(f"vrg-issue-create: invalid --blocked-by ref: {exc}", file=sys.stderr)
                return 1
        elif args.blocked_by:
            # --blocked-by encodes an operational merge-first dependency; a
            # retrospective is an ordinary PR-workable task and takes none.
            print(
                f"vrg-issue-create: --blocked-by is only valid for an operational kind "
                f"({_OPERATIONAL_KINDS_TEXT}), not --kind {args.kind}",
                file=sys.stderr,
            )
            return 1
        labels.append(args.kind)
        body = _render_scaffold_body(kind=args.kind, intro=args.body, deps=deps, sections=sections)
        body_file = None

    # Scope every App-token call below to the issue's owner, not the cwd org.
    try:
        with github.target_org(owner):
            try:
                epic = epics.resolve_epic_ref(args.epic, repo=repo)
            except (ValueError, epics.StandingEpicNotVisibleError) as exc:
                # A standing epic created but not confirmed names the new epic.
                print(f"vrg-issue-create: {exc}", file=sys.stderr)
                return 1
            epic_kind = epics.queue_kind(epic)
            if epic_kind == epics.DEFERRED.key:
                print(
                    f"vrg-issue-create: refusing to create an issue under deferred epic "
                    f"{epic.slug}: {epics.DEFERRED_ROUTE_ONLY}",
                    file=sys.stderr,
                )
                return 1
            # The chain layer's capacity check (.github#1609, spec §4.5): a
            # closed epic (closed is closed) and the depth limit are both
            # refused before the issue is created, so a refused link never
            # orphans a new issue.
            try:
                epic_chain.check_capacity(epic)
            except epics.EpicRefusalError as exc:
                print(f"vrg-issue-create: {exc}", file=sys.stderr)
                return 1

            # Dependency guard (#2842): a Blocked-by ref names the task this one
            # waits on, never an epic or a standing epic's archive. Checked
            # before the issue is created; a failed label read propagates.
            for dep in deps:
                dep_kind = epics.non_task_kind(dep)
                if dep_kind is not None:
                    message = epics.non_task_refusal_message("--blocked-by", dep.slug, dep_kind)
                    print(f"vrg-issue-create: {message}", file=sys.stderr)
                    return 1

            # A coordinated release task is never blocked by a member of its group:
            # the members' Coordinated release: lines are that link (epic
            # vergil-project/.github#1818, spec §5.4). Checked before the create.
            if args.kind == "coordinated-release":
                for dep in deps:
                    try:
                        line = coordinated_release.line_of(dep.slug)
                    except coordinated_release.GroupError as exc:
                        print(f"vrg-issue-create: --blocked-by {dep.slug}: {exc}", file=sys.stderr)
                        return 1
                    if line is not None:
                        print(
                            f"vrg-issue-create: refusing --blocked-by {dep.slug}: it carries "
                            f"'{line}', so it is a member of a coordinated group; a coordinated "
                            "release task is not blocked by its own group's tasks",
                            file=sys.stderr,
                        )
                        return 1

            # A planning item is born in the planning epic's home repo, the one
            # its docs PR can close, never in a member repo (#5543). Every step
            # below then uses that home.
            home = f"{epic.owner}/{epic.repo}"
            if epic_kind == epics.PLANNING.key and home.lower() != repo.lower():
                print(
                    f"vrg-issue-create: creating the issue in {home} instead of {repo}: "
                    "a planning item lives in the planning epic's repo",
                    file=sys.stderr,
                )
                repo = home
                owner = epic.owner

            # Ensure every applied label exists in the target repo first: gh
            # refuses a label the repo lacks ('validation' not found) (#3373).
            if not ensure_labels_or_report("vrg-issue-create", repo, labels):
                return 1

            url = github.create_issue(
                repo=repo,
                title=args.title,
                body=body,
                body_file=body_file,
                labels=labels,
                assignees=args.assignee,
            )
            # The task ref comes from the URL GitHub reports, so its casing is the
            # repo's own, not whatever --repo was typed as (#5557).
            task = _issue_ref_from_url(url)

            try:
                container = epic_chain.link_into(epic, task)
            except Exception as exc:  # noqa: BLE001 - orphan-safe: never lose the created issue
                print(
                    f"vrg-issue-create: created {url} but failed to link it under epic "
                    f"{epic.slug}: {error_text(exc)}. "
                    f"{epic_chain.unlinked_hint(task, epic, exc)}",
                    file=sys.stderr,
                )
                return 1
    except github.NoInstallationError as exc:
        print(f"vrg-issue-create: {github.no_installation_message(exc)}", file=sys.stderr)
        return 1

    print(
        f"Created {url}, linked under epic {epic.slug}{epic_chain.container_note(epic, container)}."
    )
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Create an issue linked under an epic (native sub-issue)."
    )
    parser.add_argument(
        "--epic",
        required=True,
        help="Epic ref: 'adhoc' (the target repo's ad-hoc epic), 'intake' or "
        "'planning' (the target repo's intake or planning queue epic; a planning item is "
        "created in <org>/.github, its queue home), 'hoshin' or "
        "'operations' (the target org's hoshin or operations epic, in <org>/.github), "
        "#N (issue N in the "
        "target repo's epic home, <org>/.github), or owner/repo#N (taken as written)",
    )
    parser.add_argument("--title", required=True, help="Issue title")
    parser.add_argument("--body", default="", help="Issue body text")
    parser.add_argument(
        "--body-file",
        help="Read the issue body from a file; for --kind "
        f"{_OPERATIONAL_KINDS_TEXT} the file holds the scaffold's '## Intro', "
        "'## Preconditions', '## Procedure' and '## Acceptance' sections (and, for "
        "validation and deployment, optional '## Time limit' and '## Backout'; for "
        "deployment, an optional '## Human-run steps' too; for coordinated-release, an "
        "optional '## Release order'). A deployment whose '## Intro' has a line "
        "'Mode: live-change' must also have '## Backout'",
    )
    parser.add_argument("--label", action="append", default=[], help="Label (repeatable)")
    parser.add_argument("--assignee", action="append", default=[], help="Assignee (repeatable)")
    parser.add_argument("--repo", help="Target repo owner/name (defaults to the current repo)")
    parser.add_argument(
        "--kind",
        choices=("task", *_OPERATIONAL_KINDS, "retrospective"),
        default="task",
        help=f"Issue kind; {_OPERATIONAL_KINDS_TEXT} stamp an operational "
        "(not-PR-workable) label + scaffold, retrospective stamps a PR-workable "
        "epic-retrospective label + scaffold",
    )
    parser.add_argument(
        "--blocked-by",
        action="append",
        default=[],
        metavar="REF",
        help="Dependency ref this task is blocked by; stamps a portable "
        "Blocked-by: reflink (repeatable; not valid for --kind retrospective)",
    )
    return parser.parse_args(argv)


_ISSUE_URL = re.compile(r"https://[^/]+/(?P<owner>[^/]+)/(?P<repo>[^/]+)/issues/(?P<number>[0-9]+)")


def _issue_ref_from_url(url: str) -> epics.IssueRef:
    """The issue a ``https://<host>/<owner>/<repo>/issues/<N>`` URL names.

    The owner and repo keep the casing GitHub reports in the URL. Any other
    shape is an error, never a guess.
    """
    match = _ISSUE_URL.fullmatch(url.rstrip("/"))
    if match is None:
        raise ValueError(f"unexpected issue URL shape: {url!r}")
    return epics.IssueRef(owner=match["owner"], repo=match["repo"], number=int(match["number"]))


# The operational kinds — a not-PR-workable task run to completion and recorded
# as a comment. Read from ``epics.operational_labels()``, so it cannot drift from
# the label set. ``retrospective`` is deliberately NOT here: it is an ordinary
# PR-workable task whose docs PR publishes ``retrospective.md``, so PR tooling
# must accept it.
_OPERATIONAL_KINDS = tuple(sorted(epics.operational_labels()))
_OPERATIONAL_KINDS_TEXT = "/".join(_OPERATIONAL_KINDS)

_SCAFFOLD_INTRO = {
    "validation": "Post-merge validation task.",
    "deployment": "Deployment task.",
    "coordinated-release": "Coordinated release task.",
    "retrospective": "Epic retrospective task.",
}


# An operational body file's level-2 sections, each mapped to the scaffold slot
# it fills (#4348). The single mapping both parsing and rendering use: a kind
# accepts a section only when its scaffold has the slot (_SLOT_PLACEHOLDERS),
# and every accepted section is required except the _OPTIONAL_SECTIONS.
_SECTION_SLOTS = {
    "Intro": "intro",
    "Preconditions": "preconditions",
    "Procedure": "procedure",
    "Acceptance": "acceptance",
    "Human-run steps": "human_steps",
    "Time limit": "time_limit",
    "Backout": "backout",
    "Release order": "release_order",
}
_OPTIONAL_SECTIONS = frozenset({"Human-run steps", "Time limit", "Backout", "Release order"})

# The line an operational deployment's ``## Intro`` carries to mark a live-change
# task (a person's hands on a live environment). Such a task must have a
# ``## Backout``. Matched on the whole line, after surrounding whitespace.
_LIVE_CHANGE_LINE = "Mode: live-change"

# Each operational slot's placeholder, rendered when no body file fills it, so
# a scaffold built without --body-file is unchanged. ``intro`` falls back to
# _SCAFFOLD_INTRO instead.
_SLOT_PLACEHOLDERS = {
    "validation": {
        "preconditions": r"- \<precondition — probe or human-attested\>",
        "procedure": r"- \<concrete validation command(s)\>",
        # Optional: empty when no body file gives it, so the section is dropped.
        "time_limit": "",
        "backout": "",
        "acceptance": r"- \<explicit pass/fail condition(s)\>",
    },
    "deployment": {
        "preconditions": (
            r'- \<precondition — e.g. "release vX.Y.Z is published"; target reachable\>'
        ),
        "procedure": r"- \<install / sync / restart command(s) the agent identity can run\>",
        "human_steps": (
            r"- \<command the human runs\> — check: \<what shows it succeeded, e.g. the"
            "\n"
            r"  human's command exits 0\>"
        ),
        # Optional: empty when no body file gives it, so the section is dropped.
        "time_limit": "",
        "backout": "",
        "acceptance": r"- \<how you know the change is deployed and usable\>",
    },
    "coordinated-release": {
        "preconditions": r"- \<precondition - what must hold before the window opens\>",
        "procedure": (
            r"- Run the `issue-coordinated-release` skill on this task; it reads the group"
            r" with `vrg-repo-owner group`."
        ),
        "acceptance": r"- \<explicit pass/fail condition(s)\>",
        # Optional: empty when no body file gives it, so the section is dropped.
        "release_order": "",
    },
}

# An optional slot is a whole scaffold section, framed by its own template
# with a ``{steps}`` field; a body file without the section drops it entirely.
_OPTIONAL_SLOT_FRAMES = {
    "human_steps": "deployment_human_steps.md",
    "time_limit": "operational_time_limit.md",
    "backout": "operational_backout.md",
    "release_order": "coordinated-release_release_order.md",
}

_HEADING = re.compile(r"^##[ \t]+(.+?)[ \t]*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def _kind_sections(kind: str) -> list[str]:
    """The body-file sections *kind* accepts, in scaffold order."""
    slots = _SLOT_PLACEHOLDERS[kind]
    return [name for name, slot in _SECTION_SLOTS.items() if slot == "intro" or slot in slots]


def _parse_operational_sections(text: str, *, kind: str) -> dict[str, str]:
    """Split an operational body file into its ``## <Section>`` texts.

    A ``## `` line inside a fenced code block is content, not a heading.
    Raises ``ValueError`` naming the section on text before the first
    section, an unknown, duplicate or empty section, or a missing required
    one.
    """
    allowed = _kind_sections(kind)
    expected = ", ".join(f"## {name}" for name in allowed)
    preamble: list[str] = []
    found: dict[str, list[str]] = {}
    current: list[str] = preamble
    fence: str | None = None
    for line in text.splitlines():
        heading = _HEADING.match(line) if fence is None else None
        if heading is not None:
            name = heading.group(1)
            if name not in allowed:
                msg = f"unknown section '## {name}' for --kind {kind} (expected: {expected})"
                raise ValueError(msg)
            if name in found:
                msg = f"duplicate section '## {name}'"
                raise ValueError(msg)
            current = found[name] = []
            continue
        marker = _FENCE.match(line)
        if marker is not None:
            run = marker.group(1)
            if fence is None:
                fence = run
            elif run[0] == fence[0] and len(run) >= len(fence) and line.strip() == run:
                fence = None
        current.append(line)
    if any(line.strip() for line in preamble):
        msg = f"text before the first section (expected: {expected})"
        raise ValueError(msg)
    missing = [n for n in allowed if n not in found and n not in _OPTIONAL_SECTIONS]
    if missing:
        names = ", ".join(f"## {name}" for name in missing)
        msg = f"missing required section(s): {names}"
        raise ValueError(msg)
    # A live-change deployment (its Intro's own line) must say how it is undone.
    # Intro is required above, so found["Intro"] exists. An empty Backout is
    # refused as empty below, so this only checks presence.
    if (
        kind == "deployment"
        and "Backout" not in found
        and any(line.strip() == _LIVE_CHANGE_LINE for line in found["Intro"])
    ):
        msg = (
            "missing required section(s): ## Backout "
            f"(required for a '{_LIVE_CHANGE_LINE}' deployment)"
        )
        raise ValueError(msg)
    sections: dict[str, str] = {}
    for name, lines in found.items():
        content = "\n".join(lines).strip("\n").rstrip()
        if not content.strip():
            msg = f"section '## {name}' is empty"
            raise ValueError(msg)
        sections[name] = content
    return sections


def _read_template(name: str) -> str:
    return resources.files("vergil_tooling.data").joinpath(name).read_text(encoding="utf-8")


def _render_scaffold_body(
    *,
    kind: str,
    intro: str,
    deps: list[epics.IssueRef],
    sections: dict[str, str] | None = None,
) -> str:
    """Build a scaffolded issue body from the *kind*'s template.

    Each scaffolded kind has its own ``<kind>_task_body.md`` template. The
    operational kinds (validation, deployment, coordinated-release) render a
    precondition self-check, the procedure, acceptance criteria, and a SUCCESS/FAILURE
    results template;
    ``retrospective`` renders the backward-looking epic-retrospective outline.
    *deps* (operational only) are rendered as machine-parseable ``Blocked-by:``
    reflinks under a Dependencies heading (or omitted entirely when there are
    none); a template without a ``{blocked_by}`` field simply ignores them.

    *sections* (operational only) are a parsed body file's section texts
    (``_parse_operational_sections``); each fills its slot, and with *sections*
    given an optional section the file lacks is dropped. Without *sections*,
    every slot renders its placeholder.
    """
    template = _read_template(f"{kind}_task_body.md")
    blocked_by = ""
    if deps:
        blocked_by = "## Dependencies (merge-first)\n\n" + epics.render_blocked_by(deps) + "\n"
    filled = {_SECTION_SLOTS[name]: text for name, text in (sections or {}).items()}
    slots = {
        "intro": filled.get("intro") or intro or _SCAFFOLD_INTRO[kind],
        "blocked_by": blocked_by,
    }
    for slot, placeholder in _SLOT_PLACEHOLDERS.get(kind, {}).items():
        text = placeholder if sections is None else filled.get(slot)
        frame = _OPTIONAL_SLOT_FRAMES.get(slot)
        if text is None and frame is None:
            # _parse_operational_sections guarantees every required section.
            msg = f"no text for required scaffold slot {slot!r} (--kind {kind})"
            raise ValueError(msg)
        if not text:
            # An optional section the body file lacks, or one with no placeholder.
            slots[slot] = ""
        elif frame is None:
            slots[slot] = text
        else:
            slots[slot] = _read_template(frame).format(steps=text).rstrip("\n") + "\n\n"
    return template.format(**slots)


def _append_blocked_by(base: str, deps: list[epics.IssueRef]) -> str:
    """Append a machine-parseable ``Blocked-by:`` reflink section to *base*.

    A plain task has no scaffold template, so its dependencies are stamped by
    appending the same portable ``Blocked-by: owner/repo#N`` reflinks the
    operational scaffolds use (``epics.render_blocked_by``) under a Dependencies
    heading. The reflink is what ``epics.blockers_of`` parses, so a plain task's
    dependency becomes as machine-readable as an operational one (#2269).
    """
    section = "## Dependencies\n\n" + epics.render_blocked_by(deps)
    return f"{base.rstrip()}\n\n{section}" if base.strip() else section


if __name__ == "__main__":
    sys.exit(main())
