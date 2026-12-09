"""Write the ty rule snapshot for one ty release.

Usage: ``uv run python scripts/ty_rule_snapshot.py <ty-version> <ruff-commit>``

``<ruff-commit>`` is the astral-sh/ruff commit that the ty release's ``ruff``
submodule pins. The schema is fetched from there and the logic lives in
:mod:`vergil_tooling.lib.ty_rule_snapshot`. Any failure to fetch or parse the
schema exits non-zero with the reason on stderr.
"""

from __future__ import annotations

import sys

from vergil_tooling.lib.ty_rule_snapshot import SnapshotError, fetch_schema, write_snapshot


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(
            "usage: ty_rule_snapshot.py <ty-version> <ruff-commit>",
            file=sys.stderr,
        )
        return 2
    version, commit = argv
    try:
        schema_text = fetch_schema(commit)
        path = write_snapshot(version=version, commit=commit, schema_text=schema_text)
    except SnapshotError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
