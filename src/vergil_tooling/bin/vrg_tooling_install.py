"""Install a vergil-tooling ref on this host, locked to its commit's ``uv.lock``.

``vrg-tooling-install vX.Y.Z`` fetches the release tag over git, exports that
commit's ``uv.lock`` as constraints, and runs ``uv tool install --force`` of the
commit under them on uv's managed Python 3.15, with no uv config file and no
``UV_PYTHON*`` variable able to change the interpreter
(:func:`vergil_tooling.lib.tooling_install.install_ref`).
``vrg-tooling-install vX.Y`` first resolves the line through its rolling tag
``vX.Y`` to the one ``vX.Y.Z`` release on that tag's commit, then installs and
reports that exact release.

Any other git ref of vergil-tooling (vergil-tooling#4841) installs the same
way: a branch such as ``develop``, another tag, or a full commit SHA. It is
resolved against the fixed vergil-tooling remote to one commit (a SHA must be
reachable from one of its branches or tags), which is
installed under that commit's own ``uv.lock`` and reported with the ref. The
argument is a ref name only, never a URL or another repository, and anything
starting with ``-`` is refused. It is a convenience for a hand install: every
workflow and script keeps passing a release, so the next normal install
replaces it.

``--from-forge`` (epic vergil-project/.github#2172, task 7) resolves and fetches
the ref from the forge's vergil-tooling,
``<forge origin>vergil-project/vergil-tooling.git``, with the machine's forge
credential (the human's own credential helper on the Mac, the guest token in an
agent VM), and installs it the same way. GitHub holds only released states after
the cutover, so this is how a change that exists only on the forge is installed
by hand.

vergil-tooling's own release runs it on the Mac, through ``vergil.toml``'s
``[publish].install``, with the just-released version, and any other
host runs it to move to a new release. It is the installed vergil-tooling
installing the new one: if the installed copy is broken, install by hand
(docs/site/docs/getting-started.md) while the bug is fixed.
"""

from __future__ import annotations

import argparse
import sys

from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.forgejo.client import ForgeCredentialError
from vergil_tooling.lib.tooling_install import (
    GITHUB,
    ToolingInstallError,
    forge_source,
    install_ref,
)


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        source = forge_source() if args.from_forge else GITHUB
        installed = install_ref(args.ref, source=source)
    except (ToolingInstallError, ForgeCredentialError) as exc:
        print(f"vrg-tooling-install: {exc}", file=sys.stderr)
        return 1
    origin = "the forge" if args.from_forge else "GitHub"
    print(
        f"vrg-tooling-install: installed {installed.ref} (commit {installed.sha}) from {origin}"
    )
    return 0


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="vrg-tooling-install",
        description=(
            "Install a vergil-tooling ref on this host with uv, locked to the "
            "uv.lock of the commit it names, on uv's managed Python 3.15. A "
            "line vX.Y installs the release its rolling tag vX.Y names; any "
            "other ref (a branch, a tag or a full commit SHA) installs the "
            "commit it names on the vergil-tooling remote."
        ),
    )
    parser.add_argument(
        "--from-forge",
        action="store_true",
        help=(
            "resolve and fetch the ref from the forge's vergil-tooling "
            "(<forge origin>vergil-project/vergil-tooling.git, the origin in "
            "~/.config/vergil/services-forge-origin) instead of GitHub, with the "
            "machine's forge credential: the human's own on the Mac (its git "
            "credential helper), the guest token in an agent VM. Installs as today"
        ),
    )
    parser.add_argument(
        "ref",
        metavar="ref",
        help=(
            "a release line, e.g. v2.1, an exact release tag, e.g. v2.1.330, "
            "or any other branch, tag or full commit SHA of vergil-tooling, "
            "e.g. develop (a ref name only, never a URL)"
        ),
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(main())
