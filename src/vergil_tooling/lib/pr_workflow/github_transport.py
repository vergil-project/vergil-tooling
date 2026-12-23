"""The GitHub-ref transport: relay pr-workflow.json over a reserved git ref.

Carries the workflow state across filesystems (a cloud VM and the Mac never
share a disk) via the reserved ref ``refs/vergil/pr-workflow/<branch>``. Nested
slashes are valid, so ``feature/123-x`` maps to
``refs/vergil/pr-workflow/feature/123-x``; the namespace is invisible to the
branch/PR UI and to default fetch refspecs, so it never pollutes history.

The ref points at a **single-file commit** holding ``pr-workflow.json`` — GitHub
rejects a ref that does not resolve to a commit. ``write`` builds that commit
entirely **out-of-band** with git plumbing (``hash-object`` -> ``mktree`` ->
``commit-tree``) and force-pushes the resulting SHA straight to the ref. It
never runs ``git commit`` and never touches HEAD, the index, or the working
tree, so the push is a pure ref write. That freeze-neutrality is load-bearing:
``report-ready`` arms the post-report freeze (epic #146), and a normal commit
would advance the feature branch out from under it (design
2026-06-24-cloud-pr-handoff, Deliverable B).

``read`` acts on the payload only when its commit's author is the trusted
human (epic vergil-project/.github#1467): the trust layer judges the author
GitHub links to the fetched commit (:func:`trust.require_trusted_commit`), and
an untrusted one is a stop, never a ready-state.
"""

from __future__ import annotations

import contextlib
import sys
from typing import TYPE_CHECKING

from vergil_tooling.lib import git, github, trust
from vergil_tooling.lib.pr_workflow.state import WorkflowState
from vergil_tooling.lib.pr_workflow.transport import Transport

if TYPE_CHECKING:
    from pathlib import Path

_FILE = "pr-workflow.json"
_REF_PREFIX = "refs/vergil/pr-workflow"
_COMMIT_MESSAGE = "vergil: pr-workflow relay"
# The regular-file mode git uses for a blob entry in a tree.
_BLOB_MODE = "100644"


def one_file_commit(
    text: str,
    filename: str,
    message: str,
    *,
    parent: str | None = None,
    repo: Path | None = None,
) -> str:
    """Build a commit whose tree holds only *filename* with *text*, and return its sha.

    Pure plumbing (``hash-object`` -> ``mktree`` -> ``commit-tree``): it never
    runs ``git commit`` and never touches HEAD, the index or the working tree,
    so pushing the result is a pure ref write. *parent*, when given, is the
    commit's one parent (an appended history entry); with none it is a root
    commit. *repo* builds it in that repository instead of the CWD's. Shared by
    the relay and the release-lock refs (epic vergil-project/.github#1664).
    """
    where = ("-C", str(repo)) if repo is not None else ()
    blob = git.read_output_stdin(text, *where, "hash-object", "-w", "--stdin")
    tree = git.read_output_stdin(f"{_BLOB_MODE} blob {blob}\t{filename}\n", *where, "mktree")
    parents = ("-p", parent) if parent is not None else ()
    return git.read_output(*where, "commit-tree", tree, *parents, "-m", message)


def list_relay_branches(remote: str = "origin") -> list[str]:
    """Return every branch that has a relay ref on *remote*.

    Lists ``refs/vergil/pr-workflow/*`` off *remote* and strips the namespace
    prefix, yielding the branch names whose pr-workflow payload is currently
    parked on the relay. The ``*`` glob spans slashes, so a nested branch name
    (``feature/123-x``) is matched in full. Used by the finalize sweep to find
    relay refs whose branch no longer exists so they can be pruned (#2369).
    """
    prefix = f"{_REF_PREFIX}/"
    branches: list[str] = []
    for line in git.read_output("ls-remote", remote, f"{prefix}*").splitlines():
        _sha, _tab, ref = line.partition("\t")
        if ref.startswith(prefix):
            branches.append(ref[len(prefix) :])
    return branches


class GitHubTransport(Transport):
    """Relay the workflow state over ``refs/vergil/pr-workflow/<branch>``."""

    def __init__(
        self, branch: str, *, base: str = "origin/develop", remote: str = "origin"
    ) -> None:
        self.branch = branch
        self.base = base
        self.remote = remote

    @property
    def ref(self) -> str:
        """The reserved ref carrying this branch's workflow payload."""
        return f"{_REF_PREFIX}/{self.branch}"

    def _remote_ref_exists(self) -> bool:
        """Return True when the relay ref is present on the remote."""
        return bool(git.read_output("ls-remote", self.remote, self.ref))

    def read(self) -> WorkflowState | None:
        """Fetch the relay ref and parse its payload; None if the ref is absent.

        The payload is parsed only once the fetched commit's author is judged
        trusted, in the repo of the current directory's ``origin``: an
        untrusted author raises :class:`trust.UntrustedContentError` and an
        unreadable one :class:`trust.TrustReadError`, both metadata only.

        On a forge origin it raises :class:`trust.TrustReadError` naming the
        forge origin before anything is fetched: a relay-ref read is not
        supported there yet.
        """
        trust.refuse_on_forge(f"read the relay ref {self.ref}")
        if not self._remote_ref_exists():
            return None
        # Fetch into FETCH_HEAD only — a read that never writes a local ref and
        # never touches HEAD/index/worktree. The commit is pinned at once, so
        # the payload parsed is the one whose author was judged.
        git.read_output("fetch", self.remote, self.ref)
        commit = git.read_output("rev-parse", "FETCH_HEAD^{commit}")
        trust.require_trusted_commit(
            github.current_repo(), commit, field=f"the relay ref {self.ref}"
        )
        return WorkflowState.from_json(git.read_output("show", f"{commit}:{_FILE}"))

    def write(self, state: WorkflowState) -> None:
        """Build the single-file commit out-of-band and force-push it to the ref.

        INVARIANT: never runs ``git commit``; never mutates HEAD, the index, or
        the working tree. The blob/tree/commit are built with plumbing and the
        push targets only the reserved ref, keeping the write freeze-neutral.

        Quiet-by-design (#2793): ``git.run`` streams the push's plumbing chatter
        through ``progress.emit``, which prints to **stdout** outside a progress
        pipeline. That would corrupt the stdout contract of any caller that emits
        structured output (``report-ready`` speaks JSON-on-stdout). The push
        chatter belongs on stderr regardless of caller, so it is redirected here
        at the transport boundary — no caller needs the workaround. The redirect
        is torn down only after ``git.run`` joins its output-pump threads, so
        every emitted line lands on stderr before ``write`` returns.
        """
        commit = one_file_commit(state.to_json(), _FILE, _COMMIT_MESSAGE)
        with contextlib.redirect_stdout(sys.stderr):
            git.run("push", "--force", self.remote, f"{commit}:{self.ref}")

    def delete(self) -> None:
        """Remove the relay ref from the remote; a no-op when it is absent."""
        if not self._remote_ref_exists():
            return
        git.run("push", self.remote, f":{self.ref}")

    def head_sha(self) -> str:
        """Return the current HEAD commit SHA."""
        return git.commit_sha("HEAD")

    def merge_base(self) -> str:
        """Return the merge-base SHA of the base ref and HEAD."""
        return git.read_output("merge-base", self.base, "HEAD")
