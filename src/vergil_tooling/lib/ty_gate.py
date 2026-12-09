"""The strict ty gate: its command, its rules, its minimum version and its ruff selection.

ty is the Python type checker of vergil-tooling's gate (vergil-project/.github#2084).
The gate runs ``ty check`` at its strictest: every ``warn`` rule fails it
(``--error-on-warning``), each ``ignore``-by-default rule the plan raises is
passed with ``--error``, and ``# type: ignore`` comments are not honoured. The
ruff selection adds the eight annotation-presence rules to the LINT gate.

A rule a ty release renames or removes is unknown to that ty, so the command
is built for the installed version: :func:`ty_check_argv` applies each
:data:`TY_RULE_RENAMES` entry at or below that version. The rule names are the
ones :file:`data/ty/rules-<version>.txt` lists (see :mod:`ty_rule_snapshot`).
"""

from __future__ import annotations

import re

# The lowest ty the gate accepts: the latest release at planning time and the
# version vergil-tooling already locks.
TY_MINIMUM_VERSION: tuple[int, int, int] = (1, 3, 0)

# The rules the gate raises with ``--error``, in the order the command passes
# them, under their names in :data:`TY_MINIMUM_VERSION`'s snapshot.
TY_RAISED_RULES: tuple[str, ...] = (
    "blanket-ignore-comment",
    "disjoint-cast",
    "division-by-zero",
    "dynamic-function-decorator-return",
    "invalid-legacy-positional-parameter",
    "mismatched-enum-name",
    "mismatched-namedtuple-name",
    "mismatched-sentinel-name",
    "missing-type-argument",
    "possibly-missing-attribute",
    "possibly-missing-import",
    "possibly-unresolved-reference",
    "unsound-return",
    "unsound-yield",
    "unsupported-dynamic-base",
)

# ``(version, old name, new name)``: from *version* on, the gate passes the new
# name in place of the old, and drops a rule whose new name is ``None``. Empty
# at the minimum version; a rename a later ty release makes is added here with
# its snapshot (plan, "Renamed or removed rules").
TY_RULE_RENAMES: tuple[tuple[tuple[int, int, int], str, str | None], ...] = ()

# The ruff annotation-presence rules both LINT ``ruff check`` runs add with
# ``--extend-select``. ANN401 (``Any``) is deliberately not among them.
ANN_RULES: tuple[str, ...] = (
    "ANN001",
    "ANN002",
    "ANN003",
    "ANN201",
    "ANN202",
    "ANN204",
    "ANN205",
    "ANN206",
)

# The fixed part of the command and the paths it checks.
_TY_BASE_ARGV: tuple[str, ...] = (
    "ty",
    "check",
    "--error-on-warning",
    "--config",
    "analysis.respect-type-ignore-comments=false",
)
_TY_TARGETS: tuple[str, ...] = ("src", "tests")

# ``ty --version`` prints ``ty X.Y.Z (<commit> <date>)`` or ``ty X.Y.Z``; the
# version is the first line's leading numbers.
_VERSION_RE = re.compile(r"^ty (\d+)\.(\d+)\.(\d+)(?:[ +].*)?$")


class TyVersionError(ValueError):
    """The output of ``ty --version`` does not name a ty version."""


def parse_ty_version(text: str) -> tuple[int, int, int]:
    """The ``(major, minor, patch)`` that ``ty --version`` output names.

    Only the first line is read. Any other text raises :class:`TyVersionError`.
    """
    lines = text.splitlines()
    first = lines[0] if lines else ""
    match = _VERSION_RE.fullmatch(first)
    if match is None:
        msg = f"not a ty version line: {first!r}"
        raise TyVersionError(msg)
    major, minor, patch = match.groups()
    return (int(major), int(minor), int(patch))


def _rule_names_at(version: tuple[int, int, int]) -> list[str]:
    """The raised rules under their names in ty *version*, renames applied in order."""
    names: list[str] = list(TY_RAISED_RULES)
    for renamed_at, old, new in sorted(TY_RULE_RENAMES, key=lambda entry: entry[0]):
        if renamed_at > version:
            continue
        if new is None:
            names = [name for name in names if name != old]
        else:
            names = [new if name == old else name for name in names]
    return names


def ty_check_argv(version: tuple[int, int, int]) -> list[str]:
    """The exact ``ty check`` command of the gate, for the installed ty *version*."""
    argv = list(_TY_BASE_ARGV)
    for rule in _rule_names_at(version):
        argv.extend(["--error", rule])
    argv.extend(_TY_TARGETS)
    return argv
