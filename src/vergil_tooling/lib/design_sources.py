"""An epic's design sources: its spec and plan, found in the home's tree.

An epic's design documents live in one directory of its home repo (the org's
``.github``): ``epics/<N>-<slug>/`` holds ``spec.md``, ``plan.md`` and
``retrospective.md``, with ``<N>`` the epic's own number and ``<slug>``
matching ``[a-z0-9]+(-[a-z0-9]+)*``. The directory is found in the tree of the
home's ``develop`` (fetched), or, with ``--rev``, the tree of the local ref
read in the current clone, never from the epic body's Documents links, which
are display only (see ``vrg-epic-docs``).

A home on the local forge is read from the forge instead: the epic is found
through the forge's dependency links (:func:`_forge_task_epic`), ``develop`` is
fetched from the forge origin, and ``--rev`` accepts a clone whose origin is
that forge repo. A proxy or continuation epic does not exist on the forge, so
a task of one is undetermined there (exit 4). The GitHub path is unchanged.

The plan's Evolution log, the section under :data:`EVOLUTION_HEADING`, is a
record of the run and not part of the plan a review reads, so
:func:`strip_evolution` drops it. A proxy task's sources are its primary's,
read from the primary's home. The archive is never read.
"""

from __future__ import annotations

import re
import subprocess
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from vergil_tooling.lib import (
    epic_chain,
    epics,
    forge_access,
    git,
    github,
    in_flight,
    proxies,
    trust,
)
from vergil_tooling.lib.forgejo import issues as forge_issues
from vergil_tooling.lib.forgejo.client import forge_client

if TYPE_CHECKING:
    from vergil_tooling.lib.forgejo.client import ForgejoClient
    from vergil_tooling.lib.forgejo.issues import ForgeIssue

DOC_KINDS = ("spec", "plan", "retrospective")
"""The documents an epic's directory may hold, in the order the section lists them."""

SOURCE_KINDS = ("spec", "plan")
"""The documents a review reads: the spec and the plan."""

EVOLUTION_HEADING = "## Evolution during execution"
"""The exact heading of the plan's Evolution log."""

_NUMBER = r"[1-9][0-9]*"
_SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"
_DIR_NAME_RE = re.compile(rf"({_NUMBER})-({_SLUG})")
_DOC_PATH_RE = re.compile(rf"epics/({_NUMBER})-({_SLUG})/({'|'.join(DOC_KINDS)})\.md")
_FENCE_RE = re.compile(r" {0,3}(`{3,}|~{3,})")
_NO_SOURCE_REASON = {
    epics.NO_PARENT_KIND: "has no parent epic, so it has no design source",
    epics.NOT_EPIC_KIND: "has a parent that is not an epic, so it has no design source",
    epics.ARCHIVE_KIND: "is under an archived epic, which has no design source",
    epics.ADHOC.key: "is an ad-hoc task, which has no design source",
}
_NO_SOURCE_KINDS = frozenset({epics.ARCHIVE_KIND, epics.ADHOC.key})
_EPIC_OR_ARCHIVE = frozenset({"epic", "archive"})


@dataclass(frozen=True)
class DocPath:
    """A document at the fixed place: ``epics/<epic>-<slug>/<kind>.md``."""

    epic: int
    slug: str
    kind: str

    @property
    def path(self) -> str:
        """The repo-relative path of the document."""
        return f"epics/{self.epic}-{self.slug}/{self.kind}.md"


@dataclass(frozen=True)
class Source:
    """One source a review reads: its *kind* (``spec`` or ``plan``) and its repo-relative *path*."""

    kind: str
    path: str


@dataclass(frozen=True)
class Resolution:
    """The epic whose home holds the sources, and the sources in its one directory.

    *epic* is the task's epic, or its primary for a proxy task; its home is
    ``epic.owner``/``epic.repo``. *tree* is the tree-ish the sources are read
    from: ``FETCH_HEAD`` for the home's fetched ``develop``, or the commit a
    ``--rev`` names in this clone.
    """

    epic: epics.IssueRef
    sources: tuple[Source, ...]
    tree: str


class EvolutionLogError(ValueError):
    """The plan's Evolution heading occurs more than once, so the section is ambiguous."""


class NoDesignSourceError(RuntimeError):
    """The task has no design source: an ad-hoc task, or an epic with no directory yet."""


class UndeterminedSourcesError(RuntimeError):
    """The sources cannot be determined, so nothing may be reviewed without them."""


def parse_doc_path(path: str) -> DocPath | None:
    """The :class:`DocPath` *path* names, or None for any other path (fixed form only)."""
    match = _DOC_PATH_RE.fullmatch(path)
    if match is None:
        return None
    return DocPath(int(match.group(1)), match.group(2), match.group(3))


def _text(line: str) -> str:
    return line.rstrip("\r\n")


def _is_level2(line: str) -> bool:
    text = _text(line)
    return text == "##" or text.startswith("## ")


def _code_flags(lines: list[str]) -> list[bool]:
    """For each line, whether it lies in a fenced code block (fence lines included)."""
    flags: list[bool] = []
    fence: str | None = None
    for line in lines:
        match = _FENCE_RE.match(line)
        if fence is None:
            flags.append(match is not None)
            if match is not None:
                fence = match.group(1)
            continue
        flags.append(True)
        stripped = line.strip()
        # A closing fence is the opener's character alone, at least as long.
        if match is not None and len(stripped) >= len(fence) and set(stripped) == {fence[0]}:
            fence = None
    return flags


def evolution_span(lines: list[str]) -> tuple[int, int] | None:
    """The half-open line range ``[start, end)`` of the Evolution section, or None.

    The section runs from its heading to the next level-2 heading, or to the
    end of the file. Headings inside fenced code do not count. Raises
    :class:`EvolutionLogError` when the heading occurs more than once.
    """
    code = _code_flags(lines)
    starts = [i for i, line in enumerate(lines) if not code[i] and _text(line) == EVOLUTION_HEADING]
    if not starts:
        return None
    if len(starts) > 1:
        raise EvolutionLogError(
            f"the heading {EVOLUTION_HEADING!r} occurs {len(starts)} times: "
            "the Evolution log must be one section"
        )
    start = starts[0]
    end = next(
        (i for i in range(start + 1, len(lines)) if not code[i] and _is_level2(lines[i])),
        len(lines),
    )
    return start, end


def strip_evolution(text: str) -> str:
    """*text* without its Evolution section; unchanged when there is none."""
    lines = text.splitlines(keepends=True)
    span = evolution_span(lines)
    if span is None:
        return text
    start, end = span
    return "".join(lines[:start] + lines[end:])


def epic_dirs(tree_paths: list[str], epic: int) -> list[str]:
    """The distinct ``epics/<N>-<slug>/`` directories of *epic* in *tree_paths*, sorted.

    Only paths inside a directory count; ``epics/archive`` and any directory
    whose name is not ``<N>-<slug>`` for *epic* are left out.
    """
    dirs: set[str] = set()
    for path in tree_paths:
        parts = path.split("/")
        if len(parts) < 3 or parts[0] != "epics":
            continue
        match = _DIR_NAME_RE.fullmatch(parts[1])
        if match is not None and int(match.group(1)) == epic:
            dirs.add(f"epics/{parts[1]}")
    return sorted(dirs)


def resolve(issue_ref: str, rev: str | None = None) -> Resolution:
    """Resolve *issue_ref*'s design sources, from the home's ``develop`` or from *rev*.

    Without *rev* the home's ``develop`` is fetched to ``FETCH_HEAD``. With
    *rev* nothing is fetched: the sources are read from *rev*'s commit in this
    clone, which must have the home as its ``origin``. A clone whose origin is
    another repo, or a *rev* that does not resolve, raises :class:`ValueError`.
    In a clone whose ``origin`` is on the local forge, the epic is read from the
    forge and the fetch is from the forge origin, and the home is the forge repo.

    Raises :class:`NoDesignSourceError` for an ad-hoc task, or an epic with no
    spec or plan yet, and :class:`UndeterminedSourcesError` for a proxy task
    whose primary cannot be resolved or has no spec or plan, an epic with
    more than one directory, or chain drift while resolving the task's epic.
    On the forge, a proxy or continuation epic and a task that is a member of
    more than one epic also raise :class:`UndeterminedSourcesError`, and a
    failed forge read raises :class:`ForgejoError`. Any other failed read or
    fetch raises its own error.
    """
    forge = forge_access.forge_origin_for(Path.cwd())
    on_forge = forge is not None
    default_repo = ""
    if issue_ref.strip().startswith("#"):
        default_repo = _origin_repo() if on_forge else github.current_repo()
    task = epics.parse_issue_ref(issue_ref, default_repo=default_repo)
    with _org_scope(task.owner, on_forge):
        if on_forge:
            found = _forge_task_epic(task, forge_client())
        else:
            try:
                found = epics.task_epic(task)
            except epic_chain.ChainDriftError as exc:
                raise UndeterminedSourcesError(
                    f"cannot determine the epic of {task.slug}: {exc}"
                ) from exc
        epic = found.epic
        if epic is None or found.kind in _NO_SOURCE_KINDS:
            reason = _NO_SOURCE_REASON.get(found.kind, "has no design source")
            raise NoDesignSourceError(f"{task.slug} {reason}")
        proxied = not on_forge and proxies.is_proxy_ref(epic)
        home = _primary(epic) if proxied else epic
    with _org_scope(home.owner, on_forge):
        if rev is None:
            git.run("fetch", "--no-tags", _fetch_url(home, forge), "develop")
            tree = "FETCH_HEAD"
        else:
            _check_origin(home, rev)
            tree = _rev_commit(rev)
        names = _tree_names(git.read_output("ls-tree", "-r", "-z", "--name-only", tree, "epics/"))
    dirs = epic_dirs(names, home.number)
    if len(dirs) > 1:
        raise UndeterminedSourcesError(
            f"{home.slug} has {len(dirs)} directories for epic {home.number} "
            f"({', '.join(dirs)}): settle which one holds the design sources"
        )
    sources = _sources_in(dirs[0], names) if len(dirs) == 1 else ()
    if sources:
        return Resolution(home, sources, tree)
    if proxied:
        raise UndeterminedSourcesError(
            f"proxy {epic.slug}'s primary {home.slug} has no design source "
            f"(no spec or plan in its epics/{home.number}-<slug>/ directory)"
        )
    raise NoDesignSourceError(
        f"{epic.slug} has no design source yet: no spec or plan in its "
        f"epics/{home.number}-<slug>/ directory"
    )


def _org_scope(org: str, on_forge: bool) -> AbstractContextManager[None]:
    """The App-token scope for a GitHub read of *org*; a forge read mints no token."""
    return nullcontext() if on_forge else github.target_org(org)


def _origin_repo() -> str:
    """The ``owner/repo`` this clone's ``origin`` names, for ``#N`` on the forge."""
    slug = in_flight.remote_slug(git.remote_url("origin"))
    if slug is None:
        raise ValueError(
            "this clone's origin names no repo, so #N has no repo here; use owner/repo#N"
        )
    return slug


def _fetch_url(home: epics.IssueRef, forge: str | None) -> str:
    """The URL *home*'s ``develop`` is fetched from: the forge origin's repo, or github.com's."""
    if forge is None:
        return f"https://github.com/{home.owner}/{home.repo}"
    return f"{forge.rstrip('/')}/{home.owner}/{home.repo}"


def _forge_task_epic(task: epics.IssueRef, client: ForgejoClient) -> epics.TaskEpic:
    """*task*'s epic read from the forge, by the forge's dependency links.

    The epic (or archive) depends on each of its member tasks, so the epic is
    the one issue that depends on *task* and carries the ``epic`` or ``archive``
    label. Other dependents are ordering links and are ignored. A proxy or a
    continuation epic does not exist on the forge, so it is undetermined here.
    """
    state = forge_issues.get_issue(client, task).state.upper()
    members: list[ForgeIssue] = []
    for ref in forge_issues.blocks(client, task):
        issue = forge_issues.get_issue(client, ref)
        if issue.labels & _EPIC_OR_ARCHIVE:
            members.append(issue)
    if not members:
        return epics.TaskEpic(task, None, epics.NO_PARENT_KIND, None, state)
    if len(members) > 1:
        names = ", ".join(issue.ref.slug for issue in members)
        raise UndeterminedSourcesError(
            f"{task.slug} is a member of {len(members)} epics ({names}): "
            "a task has exactly one epic"
        )
    [parent] = members
    labels = parent.labels
    if "archive" in labels:
        kind = epics.ARCHIVE_KIND
    elif epics.is_proxy(labels) or epics.is_continuation(labels):
        raise UndeterminedSourcesError(
            f"{task.slug}'s epic {parent.ref.slug} is a proxy or continuation epic, "
            "which the forge does not hold: its design sources cannot be determined here"
        )
    elif epics.ADHOC.key in labels:
        kind = epics.ADHOC.key
    else:
        kind = epics.DEVELOPMENT_KIND
    return epics.TaskEpic(task, parent.ref, kind, parent.ref, state)


def _check_origin(home: epics.IssueRef, rev: str) -> None:
    """Raise :class:`ValueError` unless this clone's ``origin`` is *home*'s repo.

    The origin may be a github.com or a forge repo. The URL itself is never
    echoed, since it can carry credentials.
    """
    home_repo = f"{home.owner}/{home.repo}"
    origin = in_flight.remote_slug(git.remote_url("origin"))
    if origin is None:
        raise ValueError(
            f"--rev {rev!r} reads this clone, whose origin is not a github.com or forge remote, "
            f"so it is not {home_repo}, the epic's home"
        )
    if origin.lower() != home_repo.lower():
        raise ValueError(
            f"--rev {rev!r} reads this clone, whose origin is {origin}, not {home_repo}, "
            "the epic's home"
        )


def _rev_commit(rev: str) -> str:
    """The commit *rev* names in this clone; a *rev* that does not resolve raises ValueError."""
    try:
        return git.read_output("rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"{rev!r} does not resolve to a commit in this clone") from exc


def _primary(proxy: epics.IssueRef) -> epics.IssueRef:
    """The primary of *proxy*; an unresolvable link is an undetermined source, not a stop."""
    try:
        return proxies.primary_of(proxy)
    except (proxies.ProxyLinkError, trust.TrustReadError, trust.UntrustedContentError) as exc:
        raise UndeterminedSourcesError(
            f"cannot resolve the primary of proxy {proxy.slug}: {exc}"
        ) from exc


def _tree_names(listing: str) -> list[str]:
    """The NUL-separated ``ls-tree`` names, without the archive."""
    return [name for name in listing.split("\0") if name and not name.startswith("epics/archive/")]


def _sources_in(directory: str, names: list[str]) -> tuple[Source, ...]:
    present = set(names)
    return tuple(
        Source(kind, f"{directory}/{kind}.md")
        for kind in SOURCE_KINDS
        if f"{directory}/{kind}.md" in present
    )


def read_sources(resolution: Resolution) -> list[tuple[Source, bytes]]:
    """Each source's bytes at the resolution's tree: the spec as it is, the plan without Evolution.

    The bytes come from the object store unstripped (``rev-parse`` then
    ``cat-file``), so a source is exactly the committed file. A plan whose
    Evolution heading occurs twice raises :class:`UndeterminedSourcesError`,
    since its section is ambiguous; a plan that is not UTF-8 raises ``ValueError``.
    """
    written: list[tuple[Source, bytes]] = []
    for source in resolution.sources:
        sha = git.read_output("rev-parse", "--verify", f"{resolution.tree}:{source.path}")
        data = git.blob_bytes(sha)
        if source.kind == "plan":
            try:
                data = strip_evolution(data.decode("utf-8")).encode("utf-8")
            except EvolutionLogError as exc:
                raise UndeterminedSourcesError(
                    f"{source.path} has an ambiguous plan: {exc}"
                ) from exc
        written.append((source, data))
    return written
