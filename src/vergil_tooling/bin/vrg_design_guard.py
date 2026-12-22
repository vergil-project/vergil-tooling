"""Check a branch's design-source changes against their approvals: the design guard.

``vrg-design-guard --base <ref> [--head HEAD] [--json]`` takes the design-source
changes from the merge base of ``--base`` and ``--head`` (see
:mod:`vergil_tooling.lib.design_guard`) and reports those that need the human's
approval: a change to a spec or plan of an open epic, or a new directory for an
epic that already has one, that no ``Design-source approval`` on the epic
matches. It is read-only. It posts nothing, and it is not a ``vrg-validate``
stage: CI runs it with ``--base origin/$GITHUB_BASE_REF``, and a human runs it on
the host.

It guards only an org's ``.github``, the epics' home, with an ``epics/`` tree.
Anywhere else it prints ``design-guard: no epics tree; nothing to guard`` and
exits 0. Its comparison is with the merge base of ``--base`` and ``--head``, so
a base that has moved on does not change the result.

A clone whose ``origin`` is on the local forge is judged on the forge: the
epic's state is read from the forge, and its approvals through the trust layer,
so a forge-hosted ``.github`` with an ``epics/`` tree is guarded as a GitHub one
is. A forge origin that names no single ``owner/repo`` exits 1, since the guard
cannot tell which repo it is. Any other forge clone is not guarded and exits 0.
A forge approval cannot be recorded yet (``vrg-design-approval`` refuses on the
forge), so a violation there says so instead of naming that command. GitHub
origins are judged as before.

Exit codes: ``0`` no violation (or nothing to guard), ``3`` violations, listed
with the ``vrg-design-approval`` command for the human to run, ``1`` any failure,
which is named (a failed read never passes), ``2`` a usage error. ``--json``
prints the result as one JSON object on stdout, for CI. On a forge clone with
violations its ``command`` is ``null`` and a ``note`` gives the forge wording
instead; a forge clone with no violations has no ``note``.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from typing import TYPE_CHECKING

from vergil_tooling.lib import design_guard, forge_access, git, github, pr_path, trust
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.trusted_authors import (
    TrustedAuthorsNotConfiguredError,
    load_trusted_authors,
)

if TYPE_CHECKING:
    from pathlib import Path

_PROG = "vrg-design-guard"

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_VIOLATION = 3

_NOT_GUARDED = "design-guard: no epics tree; nothing to guard"
_NO_CHANGE = "design-guard: no design-source change needs the human's approval"


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        result = _judge(args.base, args.head)
    except (
        design_guard.DesignGuardError,
        TrustedAuthorsNotConfiguredError,
        github.GitHubAPIError,
        subprocess.CalledProcessError,
        OSError,
        RuntimeError,
        ValueError,
    ) as exc:
        print(f"design-guard: {exc}", file=sys.stderr)
        return EXIT_ERROR
    return _report(result, as_json=args.json)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog=_PROG,
        description="Check the design-source changes of a branch against their approvals.",
    )
    parser.add_argument(
        "--base",
        required=True,
        help="the ref the change is judged from; its merge base with --head is compared "
        "(CI passes origin/$GITHUB_BASE_REF)",
    )
    parser.add_argument("--head", default="HEAD", help="the ref of the change (default HEAD)")
    parser.add_argument("--json", action="store_true", help="print the result as JSON")
    return parser.parse_args(argv)


def _origin_repo(root: Path) -> str | None:
    """``OWNER/REPO`` of *root*'s ``origin``, or ``None`` when it has none or is not on GitHub."""
    if "origin" not in git.remote_names(root):
        return None
    return github.github_remote_repo(git.remote_url("origin", repo=root))


def _head(root: Path, rev: str) -> str:
    return git.read_output("-C", str(root), "rev-parse", "--verify", f"{rev}^{{commit}}")


def _judge(base: str, rev: str) -> design_guard.GuardResult | None:
    """The guard's judgment of *base* to *rev* here, or ``None`` when it is not guarded.

    A forge origin is never reported as not guarded when it might be a design home:
    an origin that names no single repo fails the guard. A forge-hosted ``.github``
    is judged on the forge, with no GitHub target org (the forge mints no token).
    """
    root = git.repo_root()
    forge = forge_access.forge_origin_for(root, strict=True)
    if forge is not None:
        url = git.remote_url("origin", repo=root)
        repo = forge_access.forge_repo(url, forge)
        if repo is None:
            msg = (
                "the forge origin names no single owner/repo, so the guard cannot identify "
                "the repo; it does not report the repo as not guarded"
            )
            raise design_guard.DesignGuardError(msg)
        if not pr_path.is_design_home(repo):
            return None
        head = _head(root, rev)
        if not pr_path.design_guard_applies(root, base, head):
            return None
        return design_guard.check(repo, root, base, head, authors=load_trusted_authors())
    home = _origin_repo(root)
    if home is None or not pr_path.is_design_home(home):
        return None
    head = _head(root, rev)
    if not pr_path.design_guard_applies(root, base, head):
        return None
    authors = load_trusted_authors()
    with github.target_org(home.split("/", 1)[0]):
        return design_guard.check(home, root, base, head, authors=authors)


def _payload(result: design_guard.GuardResult | None) -> dict[str, object]:
    """The ``--json`` result: whether the guard ran, each violation and the approval command.

    On a forge clone with violations the command is ``None``, since no approval can be recorded
    there, and a ``note`` carries the forge wording the text output gives instead. A forge clone
    with no violations has no ``note``, as the text output prints no forge step then. On GitHub
    the shape is the same without the ``note``. An unguarded result is the same everywhere.
    """
    if result is None:
        return {"guarded": False, "violations": [], "command": None}
    violations = [
        {
            "op": change.op,
            "path": change.path,
            "old_path": change.old_path,
            "base_blob": change.base_blob,
            "head_blob": change.head_blob,
        }
        for change in result.violations
    ]
    payload: dict[str, object] = {
        "guarded": True,
        "violations": violations,
        "command": result.command,
    }
    if violations and trust.on_forge():
        payload["command"] = None
        payload["note"] = pr_path.FORGE_APPROVAL_UNAVAILABLE
    return payload


def _report(result: design_guard.GuardResult | None, *, as_json: bool) -> int:
    """Print *result* and return its exit code: violations exit 3, otherwise 0."""
    violations = [] if result is None else result.violations
    if as_json:
        print(json.dumps(_payload(result)))
    elif result is None:
        print(_NOT_GUARDED)
    elif violations:
        lines = [
            f"design-guard: {len(violations)} design-source change(s) need the human's approval:",
            *(f"  {change.op} {change.path}" for change in violations),
            pr_path.design_approval_step(result.command),
        ]
        print("\n".join(lines))
    else:
        print(_NO_CHANGE)
    return EXIT_VIOLATION if violations else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
