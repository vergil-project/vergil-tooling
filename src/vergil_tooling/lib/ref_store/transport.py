"""The transport every ``refs/vergil/*`` store shares: scratch repositories, reads and writes.

Spec §5.2 and §5.10 of epic vergil-project/.github#1664, generalized by §5.1 of
epic vergil-project/.github#1818. A store's ref is a one-file commit, built
with :func:`build` (:func:`github_transport.one_file_commit`), on the repo's origin:

- **Taking it** is a create-only push, ``--force-with-lease=<ref>:``.
- **Updating or deleting it** is a compare-and-swap push,
  ``--force-with-lease=<ref>:<expected>``.
- **Reading it** takes the ref as written, with no trusted-author check: a ref
  records no pusher, and a commit's author is whatever its writer set.

Every operation runs in its own scratch bare repository whose ``origin`` is the
URL its caller names, so it needs no clone and never touches the caller's HEAD,
index, working tree or refs. The transport names no host: which repository a
store's refs live on is the store's decision, passed in as that URL.

The pushes go through ``lib.git``, which retries a transient failure; a push
whose first attempt landed but whose response was lost then comes back as a
lease rejection. So :func:`write_ref` reconciles
every failed push by re-reading the ref before it reports: the write's own
sha (or, for a delete, an absent ref) is a success, a value other than the
expected one is a mismatch, and a ref still at the expected value means the
push failed outright (the caller's write error), unless git refused the
push's lease (``(stale info)``): that is a lost race, reported as a mismatch.

Each function that can fail takes the failure class it raises, so a store
reports its own errors. This module defines none.
"""

from __future__ import annotations

import contextlib
import re
import subprocess
import tempfile
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING

from vergil_tooling.lib import git
from vergil_tooling.lib.pr_workflow.github_transport import one_file_commit
from vergil_tooling.lib.process_errors import error_text

if TYPE_CHECKING:
    from collections.abc import Generator

type _Failure = type[Exception]

#: Where a fetched ref lands in the scratch repository.
_FETCHED = "refs/vrg-fetched/ref"
#: The identity the scratch repository commits as; nothing reads it.
_IDENTITY = (("user.name", "vergil ref store"), ("user.email", "ref-store@vergil.invalid"))
_REPO = re.compile(r"[\w.-]+/[\w.-]+")
#: A full SHA-1 or SHA-256 object name that is not all zeros.
_SHA = re.compile(r"(?!0+$)(?:[0-9a-f]{40}|[0-9a-f]{64})")
#: git's line for a ref a ``--force-with-lease`` push refused because the ref was not as the lease
#: expected (``! [rejected]  <src> -> <dst> (stale info)``). Anchored to the whole line, which is
#: how git prints it on stderr; the leading space of git's ``!`` may be stripped from the text.
_LEASE_REJECTED = re.compile(r"^\s*! \[rejected\]\s.*\(stale info\)\s*$", re.MULTILINE)


@contextlib.contextmanager
def scratch(repo: str, error: _Failure, *, origin: str) -> Generator[Path]:
    """A throwaway bare repository whose ``origin`` is *origin*; *error* if it cannot be made.

    *repo* (``<owner>/<repo>``) is validated and named in the error message; *origin*
    is the URL the caller chose for the refs, given explicitly with no default.
    """
    if not _REPO.fullmatch(repo):
        msg = f"not an <owner>/<repo>: {repo!r}"
        raise ValueError(msg)
    with tempfile.TemporaryDirectory(prefix="vrg-ref-store-") as tmp:
        where = Path(tmp)
        try:
            git.read_output("init", "--quiet", "--bare", str(where))
            git.read_output("-C", tmp, "remote", "add", "origin", origin)
            for key, value in (*_IDENTITY, ("commit.gpgSign", "false")):
                git.read_output("-C", tmp, "config", key, value)
        except (subprocess.CalledProcessError, OSError) as exc:
            msg = f"could not make a scratch repository for {repo}'s refs: {error_text(exc)}"
            raise error(msg) from exc
        yield where


def list_remote(where: Path, pattern: str, *, read_error: _Failure) -> dict[str, str]:
    """Each ref on ``origin`` matching *pattern*, mapped to its sha.

    Raises *read_error* when the listing fails.
    """
    try:
        listing = git.read_output("-C", str(where), "ls-remote", "origin", pattern)
    except subprocess.CalledProcessError as exc:
        msg = f"reading {pattern} from origin failed: {error_text(exc)}"
        raise read_error(msg) from exc
    found: dict[str, str] = {}
    for line in listing.splitlines():
        sha, _tab, ref = line.partition("\t")
        found[ref] = sha
    return found


def remote_sha(where: Path, ref: str, *, read_error: _Failure) -> str | None:
    """The sha *ref* has on ``origin``, ``None`` when absent.

    ``ls-remote`` matches a pattern by its tail, so only the line whose ref is
    exactly *ref* is read.
    """
    return list_remote(where, ref, read_error=read_error).get(ref)


def fetch(where: Path, ref: str, *, read_error: _Failure) -> str:
    """Fetch *ref* (with its history) into the scratch repository and return the sha fetched."""
    try:
        git.read_output(
            "-C", str(where), "fetch", "--quiet", "--no-tags", "origin", f"+{ref}:{_FETCHED}"
        )
        return git.read_output("-C", str(where), "rev-parse", "--verify", _FETCHED)
    except subprocess.CalledProcessError as exc:
        msg = f"fetching {ref} from origin failed: {error_text(exc)}"
        raise read_error(msg) from exc


def read_file(where: Path, sha: str, filename: str, *, read_error: _Failure) -> str:
    """The text of *filename* in commit *sha*; *read_error* when it cannot be read."""
    try:
        return git.read_output("-C", str(where), "cat-file", "blob", f"{sha}:{filename}")
    except subprocess.CalledProcessError as exc:
        msg = f"{sha} has no readable {filename}: {error_text(exc)}"
        raise read_error(msg) from exc
    except UnicodeDecodeError:
        msg = f"{filename} in {sha} is not UTF-8 text"
        raise read_error(msg) from None


def build(
    where: Path,
    text: str,
    filename: str,
    message: str,
    *,
    write_error: _Failure,
    parent: str | None = None,
) -> str:
    """Build the one-file commit a write pushes; *write_error* when it cannot."""
    try:
        return one_file_commit(text, filename, message, parent=parent, repo=where)
    except subprocess.CalledProcessError as exc:
        msg = f"building the {filename} commit failed: {error_text(exc)}"
        raise write_error(msg) from exc


class WriteOutcome(Enum):
    """What :func:`write_ref_outcome` found. Only ``MISMATCH`` did not land."""

    #: The ref ends at *new*. For a delete, the ref is absent and this write removed it.
    WRITTEN = "written"
    #: A delete (*new* ``None``) whose first push attempt git refused as stale
    #: (``(stale info)``), with the ref absent on re-read: the lease saw an absent ref, so this
    #: write removed nothing. A refusal after a retry is ``WRITTEN``: an earlier attempt may have
    #: landed the delete.
    ABSENT = "absent"
    #: The ref is not at *new* and this write did not land: a lease mismatch or a lost race.
    MISMATCH = "mismatch"


def write_ref_outcome(
    where: Path,
    ref: str,
    *,
    new: str | None,
    expected: str | None,
    read_error: _Failure,
    write_error: _Failure,
    unknown_error: _Failure | None = None,
) -> WriteOutcome:
    """Set *ref* on ``origin`` to *new* (``None`` deletes it) if it is at *expected*.

    *expected* ``None`` is a create-only write: the ref must be absent. Returns
    the :class:`WriteOutcome`: ``WRITTEN`` when the ref ends at *new*, ``ABSENT``
    for a delete that git's lease found the ref absent for, and ``MISMATCH``
    on a lease mismatch or a lost race (a lease rejection, ``(stale info)``,
    whose re-read still finds the ref at *expected*). A failed push is
    reconciled by re-reading the ref (see the module docstring); a push that
    failed otherwise with the ref unchanged raises *write_error*. A re-read
    that fails after a failed push raises *unknown_error*, the write's outcome
    being unknown, naming both failures; when *unknown_error* is ``None`` it
    raises *write_error* instead.
    """
    if expected is not None and not _SHA.fullmatch(expected):
        # git reads an all-zero lease as "must be absent", so it is never let through.
        msg = f"the expected value of {ref} is not a commit sha: {expected!r}"
        raise ValueError(msg)
    lease = f"--force-with-lease={ref}:{expected or ''}"
    refspec = f"{new}:{ref}" if new is not None else f":{ref}"
    try:
        git.read_output("-C", str(where), "push", "--no-verify", lease, "origin", refspec)
    except subprocess.CalledProcessError as exc:
        failure = error_text(exc)
        lease_refused = _lease_rejected(exc)
        first_attempt = not git.was_retried(exc)
    else:
        return WriteOutcome.WRITTEN
    try:
        now = remote_sha(where, ref, read_error=read_error)
    except read_error as exc:
        msg = f"pushing {ref} failed ({failure}), and re-reading it to reconcile failed: {exc}"
        raise (unknown_error or write_error)(msg) from exc
    if now == new:
        if new is None and lease_refused and first_attempt:
            # git refused the delete's lease on its first attempt and the ref is absent: the
            # lease saw it absent. After a retry, an earlier attempt may have removed it.
            return WriteOutcome.ABSENT
        return WriteOutcome.WRITTEN
    if now == expected:
        if lease_refused:
            # A lost race: git refused the lease, and the ref it compared against is still there.
            return WriteOutcome.MISMATCH
        msg = f"pushing {ref} failed: {failure}"
        raise write_error(msg)
    return WriteOutcome.MISMATCH


def write_ref(
    where: Path,
    ref: str,
    *,
    new: str | None,
    expected: str | None,
    read_error: _Failure,
    write_error: _Failure,
    unknown_error: _Failure | None = None,
) -> bool:
    """Set *ref* on ``origin`` to *new* (``None`` deletes it) if it is at *expected*.

    The bool form of :func:`write_ref_outcome` for callers that do not need the
    absent signal: True unless the write did not land (``MISMATCH``). A delete
    that found the ref absent under its lease is True, as it always was. A
    write whose outcome is unknown raises *unknown_error*, or *write_error*
    when *unknown_error* is ``None`` (see :func:`write_ref_outcome`).
    """
    outcome = write_ref_outcome(
        where,
        ref,
        new=new,
        expected=expected,
        read_error=read_error,
        write_error=write_error,
        unknown_error=unknown_error,
    )
    return outcome is not WriteOutcome.MISMATCH


def _lease_rejected(exc: subprocess.CalledProcessError) -> bool:
    """Whether git refused *exc*'s push because its lease was stale (``(stale info)``).

    Only git's own rejection line counts. Any other failure, such as a 502, an
    auth error or a network error, is not a lease rejection, and a stderr that
    is not text is never taken for one.
    """
    stderr = exc.stderr
    return isinstance(stderr, str) and _LEASE_REJECTED.search(stderr) is not None
