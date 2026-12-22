"""Fetch a task's design sources, the spec and the plan of its epic, for a review.

``fetch --issue <ref> --out <dir>`` resolves the task's epic (a proxy task's
primary), reads its one design directory from the home's ``develop`` tree and
writes the sources into ``<dir>``: the spec as it is, the plan without its
Evolution log, each as ``design-<n>-<basename>`` with ``<n>`` the source's
index from 0. It prints a JSON list of ``{kind, path, file}``: the kind, the
repo-relative path in the home, and the file written. Sources are never read
from the epic body's Documents links.

With ``--rev <ref>`` the tree is the commit ``<ref>`` names in the current clone,
read with no fetch, and the clone's ``origin`` must be the epic's home. A
merge review of a rebase task uses it: the spec and plan of the branch under
review are the sources, not the ones on ``develop``.

The task is ``owner/repo#N``, or ``#N`` in the current repo.

Exits 0 with the sources written; 3 when there is no design source (an ad-hoc
task, or an epic with no spec or plan yet); 4 when the sources cannot be
determined (a proxy task whose primary cannot be resolved or has no spec or
plan, an epic with more than one directory, chain drift while resolving the
task's epic, or a plan with its Evolution heading more than once), so nothing
may be reviewed without them; 1 on a bad ref, a ``--rev`` that does not resolve
or whose clone's origin is not the home, a failed read or fetch, a forge epic
that cannot be read (a failed forge read, a task in more than one epic, or a
proxy or continuation epic on the forge), a plan that is not UTF-8, or a failed
write; 2 on bad arguments. Every refusal is named on stderr.

A home on the local forge (a clone whose ``origin`` is the forge) is read from
the forge: the epic comes from the forge's dependency links and ``develop`` is
fetched from the forge origin. ``--rev`` accepts a forge origin of the home.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from vergil_tooling.lib import design_sources, github, trust
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.forgejo.client import ForgejoError
from vergil_tooling.lib.trusted_authors import TrustedAuthorsNotConfiguredError

if TYPE_CHECKING:
    from vergil_tooling.lib.design_sources import Source

_PROG = "vrg-design-sources"


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        files = design_sources.read_sources(design_sources.resolve(args.issue, rev=args.rev))
    except design_sources.NoDesignSourceError as exc:
        print(f"{_PROG}: {exc}", file=sys.stderr)
        return 3
    except design_sources.UndeterminedSourcesError as exc:
        print(f"{_PROG}: {exc}", file=sys.stderr)
        return 4
    except github.MissingGitHubTokenError:
        raise
    except github.NoInstallationError as exc:
        print(f"{_PROG}: {github.no_installation_message(exc)}", file=sys.stderr)
        return 1
    except (
        # A failed read or fetch (GitHubAPIError is a CalledProcessError), a
        # forge epic the forge path cannot read (forge_epics.ForgeEpicError is a
        # RuntimeError, as is ForgeCredentialError), a trust read the layer
        # cannot complete, missing trusted authors, a bad ref or a plan that is
        # not readable as text. Chain drift and a repeated Evolution heading are
        # exit 4 above, as UndeterminedSourcesError.
        subprocess.CalledProcessError,
        ForgejoError,
        trust.TrustReadError,
        trust.UntrustedContentError,
        TrustedAuthorsNotConfiguredError,
        RuntimeError,
        ValueError,
    ) as exc:
        print(f"{_PROG}: {exc}", file=sys.stderr)
        return 1
    return _write(args.out, files)


def _write(out: str, files: list[tuple[Source, bytes]]) -> int:
    """Write each source into *out* and print the JSON listing; 1 when a write fails."""
    directory = Path(out)
    listing: list[dict[str, str]] = []
    try:
        directory.mkdir(parents=True, exist_ok=True)
        for index, (source, data) in enumerate(files):
            target = directory / f"design-{index}-{Path(source.path).name}"
            target.write_bytes(data)
            listing.append({"kind": source.kind, "path": source.path, "file": str(target)})
    except OSError as exc:
        print(f"{_PROG}: cannot write {out}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(listing))
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        prog=_PROG, description="Fetch a task's design sources (its epic's spec and plan)."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    fetch = sub.add_parser(
        "fetch",
        help="write a task's design sources into a directory",
        description="Write the spec and the plan of the task's epic (a proxy task's "
        "primary) into --out, the plan without its Evolution log, and print a JSON "
        "list of what was written.",
    )
    fetch.add_argument("--issue", required=True, help="the task: owner/repo#N, or #N here")
    fetch.add_argument("--out", required=True, metavar="DIR", help="the directory to write into")
    fetch.add_argument(
        "--rev",
        metavar="REF",
        default=None,
        help="read the sources from REF's tree in this clone, with no fetch "
        "(the clone's origin must be the epic's home)",
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(main())
