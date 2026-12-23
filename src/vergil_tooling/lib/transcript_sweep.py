"""The transcript sweep: archive the sessions of closed epics, delete the disposable ones.

One org's pass (:func:`sweep`) reads the live transcript store
(``<shared root>/.claude/projects``) through the seam
(:func:`vergil_tooling.lib.session_store.session_trees`) and, for the sessions
started in the org's workspaces (epic vergil-project/.github#1976, spec 7.3):

1. leaves a session of the archived class alone until it is not open on this box
   and has been idle for :data:`ARCHIVE_IDLE`, with no GitHub read;
2. classifies each quiet archived session by its label, with one read per issue
   number: a closed epic's sessions, and those of a closed planning issue that
   became an epic, are moved to the transcript archive
   (:func:`vergil_tooling.lib.transcript_archive.move_session`); an abandoned
   planning issue's are deleted; a name the table does not explain is reported as
   off-convention and left alone;
3. deletes the sessions of a temporary (``adhoc-``) label, and the older copies
   of a reused label, once idle past their period.

A failure on one item never stops the pass; it is listed in the report. An
authentication failure stops it where it happens (:class:`SweepStopped`), with
the report so far. Every step is idempotent, so the next sweep goes on from there.

The sweep acts only on regular files strictly below one session's tree, whose id
has the UUID form, and never follows a symbolic link: the live side is walked
and deleted through directory descriptors (spec 7.3, "Staying inside the session
tree"). :func:`archive_item` is the hand-run form for one closed epic or one
closed planning issue.
"""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal

from vergil_tooling.lib import (
    epics,
    github,
    planning_home,
    session,
    session_store,
    transcript_archive,
    trust,
    trusted_authors,
)
from vergil_tooling.lib.gh_version import GhVersionError
from vergil_tooling.lib.real_dirs import RealDirError, open_real_dir
from vergil_tooling.lib.session_store import Skip

if TYPE_CHECKING:
    from datetime import datetime

    from vergil_tooling.lib.shared_paths import SharedPaths
    from vergil_tooling.lib.transcript_archive import ArchiveTarget

ARCHIVE_IDLE = timedelta(hours=24)
ADHOC_OLDER_IDLE = timedelta(hours=24)
ADHOC_NEWEST_IDLE = timedelta(days=7)
REUSED_OLDER_IDLE = timedelta(days=7)

_GITHUB_REPO = ".github"
_PLANNED_AS = re.compile(
    r"^\W*Planned as\s+`?(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+)#(?P<number>[0-9]+)",
    re.MULTILINE,
)
_SETTLED_ASIDE = frozenset({epics.DEFERRED.key, epics.INTAKE.key, epics.ADHOC.key})


class SweepReadError(Exception):
    """A GitHub read answered, but not with something the sweep can use."""


class ArchiveRefusedError(Exception):
    """``archive`` refuses an item that is not a closed epic or a closed, planned issue."""


@dataclass(frozen=True)
class SweepReport:
    """What one org's pass did.

    ``archived`` maps an item (``epic-<N>``) to its session count and bytes;
    ``deleted`` counts deleted sessions; ``off_convention`` and ``skipped`` are
    what was left alone and why; ``failures`` are the items that failed. ``stopped``
    is the authentication error that ended the pass, else ``None``.
    """

    archived: dict[str, tuple[int, int]]
    deleted: int
    off_convention: list[str]
    skipped: list[Skip]
    failures: list[str]
    stopped: str | None = None


class SweepStopped(Exception):  # noqa: N818 - a stop, not an error: it carries the report so far
    """An authentication failure ended the pass; ``report`` is what it had done."""

    def __init__(self, report: SweepReport) -> None:
        super().__init__(report.stopped or "the sweep stopped")
        self.report = report


#: A failed authentication is never one item's failure: it stops the command.
AUTH_ERRORS = (
    github.MissingGitHubTokenError,
    github.AppAuthError,
    github.NoInstallationError,
    GhVersionError,
)
#: The reads' failures that belong to one item (the sweep goes on without it).
READ_ERRORS = (
    github.GitHubAPIError,
    trust.TrustReadError,
    epics.EpicRefusalError,
    epics.AmbiguousEpicCategoryError,
    RuntimeError,
    SweepReadError,
)
#: The transcript failures that belong to one session.
FILE_ERRORS = (OSError, transcript_archive.ArchiveManifestError)


@dataclass
class _Progress:
    archived: dict[str, tuple[int, int]] = field(default_factory=dict)
    deleted: int = 0
    off_convention: list[str] = field(default_factory=list)
    skipped: list[Skip] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)

    def report(self, stopped: str | None = None) -> SweepReport:
        return SweepReport(
            archived=dict(self.archived),
            deleted=self.deleted,
            off_convention=list(self.off_convention),
            skipped=list(self.skipped),
            failures=list(self.failures),
            stopped=stopped,
        )


@dataclass(frozen=True)
class _Decision:
    action: Literal["move", "delete", "keep", "off"]
    reason: str
    target: ArchiveTarget | None = None


@dataclass(frozen=True)
class _Only:
    """The one issue ``archive`` works on: its label kind and number, and its ref."""

    kind: str
    number: int
    ref: epics.IssueRef


@dataclass(frozen=True)
class _Status:
    found: bool
    state_reason: str | None


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _label(tree: session_store.SessionTree) -> str:
    return f"{tree.name or '(unnamed)'} ({tree.session_id})"


# --- GitHub reads ---


def _read_status(org: str, number: int) -> _Status:
    """``gh api -i`` on the issue: a 404 is a definite not-found, any other error a failure."""
    cmd = ("gh", "api", "-i", f"repos/{org}/{_GITHUB_REPO}/issues/{number}")
    result = github.run_tolerating(cmd, is_answer=github.is_http_404)
    status = github.http_status_line(result)
    if github.is_http_404(result):
        return _Status(found=False, state_reason=None)
    if " 200" not in status:
        msg = f"unexpected status {status!r} reading {org}/{_GITHUB_REPO}#{number}"
        raise SweepReadError(msg)
    _, separator, body = result.stdout.replace("\r\n", "\n").partition("\n\n")
    if not separator:
        msg = f"no body in the response for {org}/{_GITHUB_REPO}#{number}"
        raise SweepReadError(msg)
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        msg = f"the response for {org}/{_GITHUB_REPO}#{number} is not JSON: {exc}"
        raise SweepReadError(msg) from exc
    if not isinstance(data, dict):
        msg = f"the response for {org}/{_GITHUB_REPO}#{number} is not an object"
        raise SweepReadError(msg)
    reason = data.get("state_reason")
    return _Status(found=True, state_reason=reason if isinstance(reason, str) else None)


def _planned_as(
    ref: epics.IssueRef, authors: trusted_authors.TrustedAuthors
) -> tuple[str, str, int] | None:
    """The epic named by the latest trusted ``Planned as <owner>/<repo>#<N>`` line, if any."""
    content = trust.read_issue(f"{ref.owner}/{ref.repo}", ref.number, authors=authors)
    for comment in sorted(content.comments, key=lambda c: c.at, reverse=True):
        matches = list(_PLANNED_AS.finditer(comment.body))
        if matches:
            last = matches[-1]
            owner: str = last["owner"]
            repo: str = last["repo"]
            return owner, repo, int(last["number"])
    return None


class _Classifier:
    """Classifies the number a label names; the pass calls it once per kind and number."""

    def __init__(self, org: str, authors: trusted_authors.TrustedAuthors) -> None:
        self._org = org
        self._authors = authors

    def decide(self, kind: str, number: int) -> _Decision:
        with github.target_org(self._org):
            status = _read_status(self._org, number)
            if not status.found:
                return _Decision("off", f"{self._org}/{_GITHUB_REPO}#{number} was not found")
            if kind == "epic-create":
                return self._decide_create(number, status)
            return self._decide_implement(number)

    def _decide_create(self, number: int, status: _Status) -> _Decision:
        ref = epics.IssueRef(self._org, _GITHUB_REPO, number)
        found = epics.task_epic(ref)
        if found.state == "OPEN":
            if found.kind == epics.PLANNING.key:
                return _Decision("keep", f"{ref.slug} is open: planning is in progress")
            if found.kind in _SETTLED_ASIDE:
                return _Decision("delete", f"{ref.slug} is open under a {found.kind} parent")
            return _Decision("off", f"{ref.slug} is open under a {found.kind} parent")
        planned = _planned_as(ref, self._authors)
        if planned is None:
            if status.state_reason == "not_planned":
                return _Decision(
                    "delete", f"{ref.slug} was closed as not planned, with no Planned as line"
                )
            return _Decision(
                "off",
                f"{ref.slug} is closed with no trusted Planned as line "
                f"(closed as {status.state_reason or 'unknown'})",
            )
        owner, repo, epic_number = planned
        if owner.casefold() != self._org.casefold() or repo != _GITHUB_REPO:
            return _Decision(
                "off",
                f"{ref.slug}: its Planned as line names {owner}/{repo}#{epic_number}, "
                f"not an epic of {self._org}/{_GITHUB_REPO}",
            )
        epic = epics.IssueRef(self._org, _GITHUB_REPO, epic_number)
        named = epics.epic_kind(epic)
        if named.kind != epics.DEVELOPMENT_KIND or named.head != epic:
            return _Decision(
                "off", f"{ref.slug}: {epic.slug} is not a development epic (it is {named.kind})"
            )
        return _Decision(
            "move", f"{ref.slug} became {epic.slug}", (f"epic-{epic_number}", "create")
        )

    def _decide_implement(self, number: int) -> _Decision:
        ref = epics.IssueRef(self._org, _GITHUB_REPO, number)
        named = epics.epic_kind(ref)
        if named.kind != epics.DEVELOPMENT_KIND or named.head != ref:
            return _Decision("off", f"{ref.slug} is not a development epic (it is {named.kind})")
        if named.state == "OPEN":
            return _Decision("keep", f"{ref.slug} is open: the epic is in progress")
        return _Decision("move", f"{ref.slug} is closed", (f"epic-{number}", "implement"))


# --- the live side: delete through directory descriptors ---


def _unlink(name: str, *, dir_fd: int) -> None:
    os.unlink(name, dir_fd=dir_fd)


def _rmdir(name: str, *, dir_fd: int) -> None:
    os.rmdir(name, dir_fd=dir_fd)


def _remove_file(project_fd: int, rel: Path) -> None:
    try:
        with transcript_archive.source_dir(project_fd, rel.parts[:-1]) as dir_fd:
            try:
                st = os.stat(rel.name, dir_fd=dir_fd, follow_symlinks=False)
            except FileNotFoundError:
                return
            if not stat.S_ISREG(st.st_mode):
                msg = f"{rel} is no longer a regular file"
                raise RealDirError(msg)
            _unlink(rel.name, dir_fd=dir_fd)
    except FileNotFoundError:
        return


def _remove_dir(project_fd: int, rel: Path) -> None:
    try:
        with transcript_archive.source_dir(project_fd, rel.parts[:-1]) as parent_fd:
            _rmdir(rel.name, dir_fd=parent_fd)
    except FileNotFoundError:
        return


def delete_session(paths: SharedPaths, tree: session_store.SessionTree) -> None:
    """Delete one session's tree: its files, then its folders bottom-up, ``<id>.jsonl`` last.

    Every unlink and ``rmdir`` goes through its parent's directory descriptor, so a
    folder swapped for a symlink after the tree was listed raises
    :class:`~vergil_tooling.lib.real_dirs.RealDirError` and nothing outside the tree
    is touched. A delete stopped partway leaves a tree the next sweep still finds.
    """
    transcript_archive.check_tree(tree)
    if tree.project_dir.parent != paths.live_store:
        msg = f"{tree.project_dir} is not a project folder of the live store {paths.live_store}"
        raise ValueError(msg)
    transcript = Path(tree.session_id + ".jsonl")
    project_fd = open_real_dir(paths.live_store, PurePosixPath(tree.project_dir.name), create=False)
    try:
        for rel in sorted((r for r in tree.files if r != transcript), key=lambda r: -len(r.parts)):
            _remove_file(project_fd, rel)
        for rel in sorted(tree.dirs, key=lambda r: -len(r.parts)):
            _remove_dir(project_fd, rel)
        _remove_file(project_fd, transcript)
    finally:
        os.close(project_fd)


# --- the pass ---


def _scope_folders(paths: SharedPaths, org: str) -> set[str]:
    """The project-folder names of the workspaces under ``<projects_dir>/<org>/``."""
    try:
        entries = sorted((paths.projects_dir / org).iterdir())
    except FileNotFoundError:
        return set()
    return {
        session_store.project_folder_name(entry)
        for entry in entries
        if entry.is_dir() and not entry.is_symlink()
    }


@dataclass(frozen=True)
class _Candidate:
    tree: session_store.SessionTree
    spec: session.LabelSpec
    last_ts: float


class _Pass:
    def __init__(
        self,
        paths: SharedPaths,
        org: str,
        *,
        now: datetime,
        open_ids: set[str],
        authors: trusted_authors.TrustedAuthors,
        only: _Only | None,
    ) -> None:
        self._paths = paths
        self._org = org
        self._now = now.timestamp()
        self._open = open_ids
        self._only = only
        self._classifier = _Classifier(org, authors)
        self.progress = _Progress()

    def run(self) -> SweepReport:
        trees, skips = session_store.session_trees(self._paths.live_store)
        scope = _scope_folders(self._paths, self._org)
        self.progress.skipped.extend(
            skip
            for skip in skips
            if skip.path.relative_to(self._paths.live_store).parts[0] in scope
        )
        candidates = self._candidates([t for t in trees if t.project_dir.name in scope])
        if self._only is None:
            self._delete_disposable(candidates)
        self._archived_class(candidates)
        return self.progress.report()

    def _stop(self, exc: Exception) -> SweepStopped:
        return SweepStopped(self.progress.report(f"{type(exc).__name__}: {_one_line(str(exc))}"))

    def _candidates(self, trees: list[session_store.SessionTree]) -> list[_Candidate]:
        out: list[_Candidate] = []
        for tree in trees:
            parsed = session.parse_session_name(tree.name)
            spec = session.classify_label(parsed[0]) if parsed is not None else None
            if self._only is not None and (
                spec is None or (spec.kind, spec.number) != (self._only.kind, self._only.number)
            ):
                continue
            if tree.last_ts is None:
                self.progress.skipped.append(
                    Skip(
                        tree.project_dir / f"{tree.session_id}.jsonl",
                        "the transcript has no timestamp, so the session is never quiet",
                    )
                )
                continue
            if spec is None:
                reason = (
                    "the name does not parse as label:workspace"
                    if parsed is None
                    else f"the label {parsed[0]!r} is not in the session label table"
                )
                self.progress.off_convention.append(f"{_label(tree)}: {reason}")
                continue
            out.append(_Candidate(tree, spec, tree.last_ts))
        return sorted(out, key=lambda c: (c.tree.name, c.tree.session_id))

    def _idle(self, candidate: _Candidate) -> float:
        return self._now - candidate.last_ts

    def _delete_disposable(self, candidates: list[_Candidate]) -> None:
        groups: dict[str, list[_Candidate]] = {}
        for candidate in candidates:
            if candidate.spec.cls in {"temporary", "reused"}:
                groups.setdefault(candidate.tree.name, []).append(candidate)
        for group in groups.values():
            newest = max(group, key=lambda c: (c.last_ts, c.tree.session_id))
            for candidate in group:
                if candidate.tree.session_id in self._open:
                    continue
                is_newest = candidate is newest
                if candidate.spec.cls == "reused":
                    period = None if is_newest else REUSED_OLDER_IDLE
                else:
                    period = ADHOC_NEWEST_IDLE if is_newest else ADHOC_OLDER_IDLE
                if period is not None and self._idle(candidate) >= period.total_seconds():
                    self._delete(candidate.tree)

    def _archived_class(self, candidates: list[_Candidate]) -> None:
        keys: dict[tuple[str, int], list[_Candidate]] = {}
        for candidate in candidates:
            spec = candidate.spec
            if spec.cls != "archived" or spec.number is None:
                continue
            quiet = (
                candidate.tree.session_id not in self._open
                and self._idle(candidate) >= ARCHIVE_IDLE.total_seconds()
            )
            if quiet:
                keys.setdefault((spec.kind, spec.number), []).append(candidate)
        if self._only is not None:
            keys.setdefault((self._only.kind, self._only.number), [])
        for (kind, number), group in sorted(keys.items()):
            try:
                decision = self._classifier.decide(kind, number)
            except AUTH_ERRORS as exc:
                raise self._stop(exc) from exc
            except READ_ERRORS as exc:
                self.progress.failures.append(
                    f"{kind}-{number}: {type(exc).__name__}: {_one_line(str(exc))}"
                )
                continue
            if self._only is not None and decision.action != "move":
                msg = f"{self._only.ref.slug}: {decision.reason}"
                raise ArchiveRefusedError(msg)
            for candidate in group:
                self._apply(decision, candidate)

    def _apply(self, decision: _Decision, candidate: _Candidate) -> None:
        tree = candidate.tree
        if decision.action == "move" and decision.target is not None:
            self._move(decision.target, tree)
        elif decision.action == "delete":
            self._delete(tree)
        elif decision.action == "off":
            self.progress.off_convention.append(f"{_label(tree)}: {decision.reason}")

    def _move(self, target: ArchiveTarget, tree: session_store.SessionTree) -> None:
        try:
            moved = transcript_archive.move_session(self._paths, self._org, target, tree)
        except FILE_ERRORS as exc:
            self.progress.failures.append(
                f"{_label(tree)}: {type(exc).__name__}: {_one_line(str(exc))}"
            )
            return
        count, size = self.progress.archived.get(target[0], (0, 0))
        self.progress.archived[target[0]] = (count + 1, size + moved.bytes)

    def _delete(self, tree: session_store.SessionTree) -> None:
        try:
            delete_session(self._paths, tree)
        except FILE_ERRORS as exc:
            self.progress.failures.append(
                f"{_label(tree)}: {type(exc).__name__}: {_one_line(str(exc))}"
            )
            return
        self.progress.deleted += 1


def _loaded(authors: trusted_authors.TrustedAuthors | None) -> trusted_authors.TrustedAuthors:
    return authors if authors is not None else trusted_authors.load_trusted_authors()


def sweep(
    paths: SharedPaths,
    org: str,
    *,
    now: datetime,
    open_ids: set[str],
    authors: trusted_authors.TrustedAuthors | None = None,
) -> SweepReport:
    """One org's pass over the live transcript store; see the module docstring.

    The org's planning home is checked first, before any read or change: a forge-hosted
    ``<org>/.github`` (or one whose home cannot be told) raises
    :class:`~vergil_tooling.lib.planning_home.PlanningHomeError` and nothing is touched.
    The trusted authors are loaded once, here, before any change, unless the caller
    passes them. An absent or symlinked live store raises
    :class:`~vergil_tooling.lib.shared_paths.SharedPathsError` before any change.
    """
    planning_home.require_github_home(org)
    return _Pass(paths, org, now=now, open_ids=open_ids, authors=_loaded(authors), only=None).run()


def archive_item(
    paths: SharedPaths,
    ref: epics.IssueRef,
    *,
    now: datetime,
    open_ids: set[str],
    authors: trusted_authors.TrustedAuthors | None = None,
) -> SweepReport:
    """Move the quiet sessions of one closed epic, or of one closed planning issue that became one.

    The moves are the sweep's. An item that is open, not in ``<org>/.github``, not a
    development epic or a planning issue, or a closed planning issue with no trusted
    ``Planned as`` line, raises :class:`ArchiveRefusedError`; nothing is ever deleted.
    """
    if ref.repo != _GITHUB_REPO:
        msg = f"{ref.slug}: sessions are labelled by issues of {ref.owner}/{_GITHUB_REPO}"
        raise ArchiveRefusedError(msg)
    planning_home.require_github_home(ref.owner)
    loaded = _loaded(authors)
    with github.target_org(ref.owner):
        named = epics.epic_kind(ref)
    if named.kind == epics.DEVELOPMENT_KIND:
        kind = "epic-implement"
    elif named.kind == epics.NOT_EPIC_KIND:
        kind = "epic-create"
    else:
        msg = (
            f"{ref.slug} is a {named.kind} issue: only a closed development epic or a closed "
            "planning issue is archived"
        )
        raise ArchiveRefusedError(msg)
    return _Pass(
        paths,
        ref.owner,
        now=now,
        open_ids=open_ids,
        authors=loaded,
        only=_Only(kind, ref.number, ref),
    ).run()
