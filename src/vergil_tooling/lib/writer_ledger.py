"""The writer-commits ledger: which commits the writer made, checked before a run goes on.

``issue-implement`` records the commits a green writer result made, the
security fixes beside them and the rebases the run made, in
``build/.vergil-state/issue-implement/<N>/writer-commits`` in the task
repository's main clone. The directory is private under doctrine §1.5, and
:func:`vergil_tooling.lib.merge_review.state.ensure_task_dir` makes its checks
before any write. Each line is ``<kind>\\t<sha>\\t<subject>``: the kind is
``writer``, ``security-fix`` or ``rebase``, the SHA is the full commit, and the
subject is the commit's subject as git prints it. Lines are only ever
appended.

The subject is read from git by :func:`commit_entry`, never typed by the
caller, and a subject that cannot sit in a tab-separated line (empty, or with
a tab, CR or newline) is refused, so a line always has exactly three fields.

:func:`check` is the run's gate. Each named issue's ledger file must exist: a
missing ledger means the writer's commit was never recorded, and the run must
not go on. Every commit of ``<base>..HEAD`` must have its subject on the union
of those ledgers (a batch PR names several issues). Commits are matched by
subject, never by SHA, since a rebase rewrites SHAs but keeps subjects. With
``after_rebase``, every union subject that is not a ``fixup!`` subject must
also appear exactly once in the range.
"""

from __future__ import annotations

import os
import stat
import subprocess
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

from vergil_tooling.lib import git
from vergil_tooling.lib.build_dir import BUILD_DIR
from vergil_tooling.lib.merge_review.state import ensure_task_dir, existing_issue_dir
from vergil_tooling.lib.rulings import RulingError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

#: The ledger's file name, in the task's ``issue-implement/<N>`` directory.
LEDGER_NAME = "writer-commits"

#: The state directory kind the ledger lives in.
TASK_KIND = "issue-implement"

#: The kinds of ledger line: the writer's commit, a security fix or a rebase.
KINDS = ("writer", "security-fix", "rebase")

#: The subject prefix of a fixup commit, which a fold removes after a rebase.
FIXUP_PREFIX = "fixup!"

#: The characters a subject may not hold: each would break the tab-separated line.
_UNSAFE_SUBJECT_CHARS = ("\t", "\r", "\n")


class LedgerError(RulingError):
    """A refusal or error: the tool stops with a non-zero exit and this message."""


@dataclass(frozen=True)
class Entry:
    """One ledger line: what kind of commit, its full SHA and its subject."""

    kind: str
    sha: str
    subject: str

    def line(self) -> str:
        """The line as it is written, without its newline."""
        return f"{self.kind}\t{self.sha}\t{self.subject}"


def ledger_location(main_root: Path, issue: int) -> Path:
    """The ledger's path, ``build/.vergil-state/issue-implement/<N>/writer-commits``."""
    return main_root / BUILD_DIR / ".vergil-state" / TASK_KIND / str(issue) / LEDGER_NAME


def resolve_commit(rev: str) -> str:
    """The full SHA of the commit *rev* names; refuse any revision git cannot resolve to one."""
    if not rev or rev.startswith("-"):
        msg = f"not a commit: {rev!r}"
        raise LedgerError(msg)
    try:
        return git.read_output("rev-parse", "--verify", f"{rev}^{{commit}}")
    except subprocess.CalledProcessError as exc:
        msg = f"not a commit git can resolve: {rev!r}"
        raise LedgerError(msg) from exc


def _subject(sha: str) -> str:
    """The subject of commit *sha*, exactly as git prints it, without the newline git adds.

    git prints a subject in UTF-8; bytes that are not UTF-8 raise
    ``UnicodeDecodeError``, which the CLI reports as an error.
    """
    result = subprocess.run(  # noqa: S603
        ("git", "log", "-1", "--no-show-signature", "--format=%s", sha),  # noqa: S607
        check=True,
        capture_output=True,
    )
    return result.stdout.decode("utf-8").removesuffix("\n")


def _is_ancestor_of_head(sha: str) -> bool:
    try:
        return git.is_ancestor(sha, "HEAD")
    except subprocess.CalledProcessError as exc:
        msg = (
            f"cannot check whether {sha} is an ancestor of HEAD: git failed (exit {exc.returncode})"
        )
        raise LedgerError(msg) from exc


def commit_entry(kind: str, rev: str) -> Entry:
    """The ledger entry for commit *rev*, which must be an ancestor of ``HEAD``.

    The subject comes from git. Refuses an unknown revision, a commit that is
    not on the branch, and a subject the ledger cannot hold.
    """
    sha = resolve_commit(rev)
    if not _is_ancestor_of_head(sha):
        msg = (
            f"{rev} ({sha}) is not an ancestor of HEAD: it is not on this branch,"
            " so it cannot be the writer's commit here"
        )
        raise LedgerError(msg)
    subject = _subject(sha)
    if subject == "" or any(char in subject for char in _UNSAFE_SUBJECT_CHARS):
        msg = (
            f"the subject of {sha} is empty or holds a tab, CR or newline, which a"
            " ledger line cannot hold"
        )
        raise LedgerError(msg)
    return Entry(kind, sha, subject)


def _check_ledger_file(path: Path) -> bool:
    """Whether the ledger exists as a regular file; refuse a symlink or any other kind.

    A missing file answers ``False``. The link itself is read, so a symlink is
    refused even when it points at a regular file.
    """
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(info.st_mode):
        msg = f"{path} is a symlink: the writer-commits ledger must be a regular file"
        raise LedgerError(msg)
    if not stat.S_ISREG(info.st_mode):
        msg = f"{path} is not a regular file: the writer-commits ledger must be one"
        raise LedgerError(msg)
    return True


def _read_bytes(path: Path) -> bytes:
    """The ledger's bytes, opened without following a link."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as handle:
        return handle.read()


def _lines(data: bytes, path: Path) -> list[str]:
    """The ledger's lines without their newlines; refuse bytes that are not UTF-8 text."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        msg = f"{path} is not UTF-8 text"
        raise LedgerError(msg) from exc
    if text and not text.endswith("\n"):
        msg = f"{path}: its last line is not newline-ended, so a line cannot be appended safely"
        raise LedgerError(msg)
    return text.split("\n")[:-1]


def parse_entries(lines: Sequence[str]) -> list[Entry]:
    """The entries of *lines*; refuse a line that is not exactly three fields of a known kind."""
    entries: list[Entry] = []
    for number, line in enumerate(lines, start=1):
        fields = line.split("\t")
        if len(fields) != 3:
            msg = (
                f"ledger line {number} is malformed: it has {len(fields)} tab-separated"
                " fields, not the 3 of kind, SHA and subject"
            )
            raise LedgerError(msg)
        kind, sha, subject = fields
        if kind not in KINDS:
            msg = (
                f"ledger line {number} has the unknown kind {kind!r}: expected one of"
                f" {', '.join(KINDS)}"
            )
            raise LedgerError(msg)
        entries.append(Entry(kind, sha, subject))
    return entries


def append(main_root: Path, issue: int, entries: Sequence[Entry]) -> tuple[list[str], list[str]]:
    """Append *entries* to the task's ledger; return the ``(written, skipped)`` lines.

    The task's directory is checked and created first (mode 700, no symlinks).
    A line identical to one already on the ledger, or to an earlier entry of
    this call, is skipped, so a re-run adds nothing. A new ledger is created
    mode 600, and nothing is written when any check refuses.
    """
    directory = ensure_task_dir(main_root, TASK_KIND, issue)
    path = directory / LEDGER_NAME
    exists = _check_ledger_file(path)
    existing = set(_lines(_read_bytes(path), path)) if exists else set()
    written: list[str] = []
    skipped: list[str] = []
    for entry in entries:
        line = entry.line()
        if line in existing:
            skipped.append(line)
        else:
            existing.add(line)
            written.append(line)
    if written:
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write("".join(f"{line}\n" for line in written).encode("utf-8"))
    return written, skipped


def range_commits(base: str) -> list[tuple[str, str]]:
    """Each ``(sha, subject)`` of ``base..HEAD``, the subjects read from git."""
    base_sha = resolve_commit(base)
    shas = git.read_output("rev-list", f"{base_sha}..HEAD").split()
    return [(sha, _subject(sha)) for sha in shas]


def _read_entries(main_root: Path, issue: int) -> list[Entry]:
    """The entries of *issue*'s ledger; refuse when that ledger is missing."""
    path = ledger_location(main_root, issue)
    if existing_issue_dir(main_root, issue) is None or not _check_ledger_file(path):
        msg = (
            f"the writer-commits ledger {path} is missing: the writer's commits are not"
            " recorded, so the run must not continue"
        )
        raise LedgerError(msg)
    return parse_entries(_lines(_read_bytes(path), path))


def check(main_root: Path, issues: Sequence[int], base: str, *, after_rebase: bool) -> str:
    """The run's gate: refuse unless every commit of ``base..HEAD`` is on the ledgers.

    *issues* names one or more tasks. The commits are checked against the
    union of their ledgers, and a missing ledger for any named issue is a
    refusal. Each subject counts once in the union, however many ledgers hold
    it. Nothing is created: a task directory that does not exist, or a ledger
    file that is absent, is the missing-ledger refusal. Returns the one-line OK
    summary; raises :class:`LedgerError` naming every failure.
    """
    unique = list(dict.fromkeys(issues))
    if not unique:
        msg = "check needs at least one issue"
        raise LedgerError(msg)
    entries: list[Entry] = []
    for issue in unique:
        entries.extend(_read_entries(main_root, issue))
    subjects = list(dict.fromkeys(entry.subject for entry in entries))
    commits = range_commits(base)

    known = set(subjects)
    unaccounted = [
        f"{sha} {subject}: not in the ledger: the driver wrote it outside the writer"
        for sha, subject in commits
        if subject not in known
    ]
    if unaccounted:
        raise LedgerError("\n".join(unaccounted))

    if after_rebase:
        counts = Counter(subject for _sha, subject in commits)
        problems: list[str] = []
        for subject in subjects:
            if subject.startswith(FIXUP_PREFIX):
                continue
            count = counts[subject]
            if count == 0:
                problems.append(
                    f"ledger subject {subject!r} is missing from {base}..HEAD after the rebase"
                )
            elif count > 1:
                problems.append(
                    f"ledger subject {subject!r} appears {count} times in {base}..HEAD"
                    " after the rebase: it must appear once"
                )
        if problems:
            raise LedgerError("\n".join(problems))

    where = "the ledger" if len(unique) == 1 else f"the ledgers of {len(unique)} issues"
    suffix = (
        ", and every ledger subject is in the range once (after the rebase)" if after_rebase else ""
    )
    return f"OK: {len(commits)} commit(s) in {base}..HEAD, every one in {where}{suffix}"
