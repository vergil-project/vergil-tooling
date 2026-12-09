"""Shared derivation of vergil-ecosystem version references.

The source of truth is ``[dependencies].vergil`` in ``vergil.toml``. The
reusable-workflow pins must equal the version computed from it. Repos pin no
Claude plugin marketplace ref: the marketplace lives only in the user settings
(epic vergil-project/.github#558).

This module holds the pure derivation and read helpers shared by the
update_deps writer (``vergil_eco``) and the repo_config auditor, so the two can
never disagree about what a ref should be. It imports only the lightweight
``UpdateDepsError`` type for back-compatible error semantics.
"""

from __future__ import annotations

import re
import tomllib
from typing import TYPE_CHECKING

from vergil_tooling.lib.update_deps.context import UpdateDepsError

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

#: A vergil-internal reusable-workflow ref: owner starts with ``vergil-``,
#: pinned to a ``vX.Y`` tag. Group 1 is the prefix through ``@``; group 2 is the
#: version. Third-party actions (actions/..., docker/...) do not match.
_REF_RE = re.compile(r"(uses:\s*vergil-[\w.-]+/[^@\s]+@)(v\d+\.\d+)")

#: The ``vergil = "..."`` line in vergil.toml's [dependencies] table.
_SOURCE_RE = re.compile(r'(?m)^(vergil\s*=\s*)"[^"]*"')

_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)$")

#: The version part of a pin, exactly as ``_REF_RE`` group 2 matches it.
_PIN_VERSION_RE = re.compile(r"v\d+\.\d+")


def format_version(raw: str) -> str:
    """Normalize a user-supplied version (``2.2`` or ``v2.2``) to ``vX.Y``."""
    match = _VERSION_RE.match(raw.strip())
    if match is None:
        raise UpdateDepsError(
            phase="vergil",
            command="format_version",
            message=f"invalid vergil version '{raw}' (expected X.Y, e.g. 2.2).",
        )
    return f"v{match.group(1)}.{match.group(2)}"


def read_source_version(base: Path) -> str:
    """Return ``[dependencies].vergil`` (the source of truth) from vergil.toml."""
    with (base / "vergil.toml").open("rb") as handle:
        raw = tomllib.load(handle)
    try:
        value: str = raw["dependencies"]["vergil"]
    except KeyError as exc:
        raise UpdateDepsError(
            phase="vergil",
            command="read_source_version",
            message="vergil.toml [dependencies].vergil not found.",
        ) from exc
    return value


def is_pin_version(value: object) -> bool:
    """Whether ``value`` is a version a workflow pin can carry: a ``vX.Y`` string.

    A pin rewritten to anything else would no longer be recognized as a pin,
    so the drift would vanish from the audit while the workflow broke.
    """
    return isinstance(value, str) and _PIN_VERSION_RE.fullmatch(value) is not None


def rewrite_workflow_refs(text: str, version: str) -> str:
    """Return ``text`` with every vergil-* reusable-workflow pin set to ``version``.

    Only the ``vX.Y`` after ``@`` changes; every other byte, line ends
    included, is kept. ``version`` must pass :func:`is_pin_version`.
    """
    if not is_pin_version(version):
        msg = f"not a vX.Y pin version: {version!r}"
        raise ValueError(msg)
    return _REF_RE.sub(lambda m: m.group(1) + version, text)


def iter_workflow_refs(base: Path) -> Iterator[tuple[Path, str]]:
    """Yield ``(workflow_file, ref_version)`` for each vergil-* reusable-workflow
    pin under ``.github/workflows``."""
    workflows = base / ".github" / "workflows"
    if not workflows.is_dir():
        return
    for path in sorted([*workflows.glob("*.yml"), *workflows.glob("*.yaml")]):
        text = path.read_text(encoding="utf-8")
        for match in _REF_RE.finditer(text):
            ref_path: str = match.group(2)
            yield path, ref_path
