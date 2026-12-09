"""Snapshot the rule names one ty release knows, from its ``ty.schema.json``.

The ty gate raises rules by name, and a rule a ty release renames or removes
is an unknown rule to that ty (vergil-project/.github#2084, plan "Renamed or
removed rules"). So the gate keeps a snapshot per ty version,
``data/ty/rules-<version>.txt``: one rule name per line under a header that
names the version, the astral-sh/ruff commit the schema came from and its
URL. :func:`render_snapshot` writes one from the schema text; the wrapper
``scripts/ty_rule_snapshot.py`` fetches the schema and calls it.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from pathlib import Path

# The schema ships in the astral-sh/ruff repository, which ty's ``ruff``
# submodule pins: ty releases carry no schema of their own.
_SCHEMA_URL = "https://raw.githubusercontent.com/astral-sh/ruff/{commit}/ty.schema.json"
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_FETCH_TIMEOUT_SECONDS = 60

# The rules the snapshot files live in, beside the gate's other data.
SNAPSHOT_DIR = Path(__file__).resolve().parent.parent / "data" / "ty"


class SnapshotError(ValueError):
    """A ty schema or snapshot request that cannot yield a rule list."""


def schema_url(commit: str) -> str:
    """The URL of ``ty.schema.json`` at the astral-sh/ruff *commit*."""
    if not _COMMIT_RE.fullmatch(commit):
        msg = f"ruff commit {commit!r} is not a full 40-character sha"
        raise SnapshotError(msg)
    return _SCHEMA_URL.format(commit=commit)


def rule_names(schema_text: str) -> list[str]:
    """The sorted rule names of ``definitions.Rules.properties``, without ``all``.

    Raises :class:`SnapshotError` on text that is not JSON, on a schema with no
    ``definitions.Rules`` object, and on one that names no rule.
    """
    try:
        schema = json.loads(schema_text)
    except json.JSONDecodeError as exc:
        msg = f"ty schema is not JSON: {exc}"
        raise SnapshotError(msg) from exc
    rules = _rules_object(schema)
    names = sorted(name for name in rules if name != "all")
    if not names:
        msg = "ty schema lists no rules under definitions.Rules.properties"
        raise SnapshotError(msg)
    return names


def _json_object(value: object) -> dict[str, object] | None:
    """*value* as a JSON object with string keys, or ``None`` when it is not one."""
    if not isinstance(value, dict):
        return None
    members: dict[str, object] = {}
    for key, member in value.items():
        if not isinstance(key, str):
            return None
        members[key] = member
    return members


def _rules_object(schema: object) -> dict[str, object]:
    """The ``properties`` object of ``definitions.Rules``, or a :class:`SnapshotError`."""
    root = _json_object(schema)
    definitions = _json_object(root.get("definitions")) if root is not None else None
    rules = _json_object(definitions.get("Rules")) if definitions is not None else None
    properties = _json_object(rules.get("properties")) if rules is not None else None
    if properties is None:
        msg = "ty schema has no definitions.Rules.properties object"
        raise SnapshotError(msg)
    return properties


def render_snapshot(*, version: str, commit: str, source_url: str, schema_text: str) -> str:
    """The snapshot file text for ty *version*, from the schema at *source_url*."""
    header = [
        f"# ty {version} rule names, from ty.schema.json at astral-sh/ruff {commit}",
        f"# source: {source_url}",
        "# Written by scripts/ty_rule_snapshot.py; do not edit by hand.",
    ]
    return "\n".join([*header, *rule_names(schema_text)]) + "\n"


def snapshot_path(version: str, directory: Path = SNAPSHOT_DIR) -> Path:
    """Where the snapshot for ty *version* lives."""
    return directory / f"rules-{version}.txt"


def fetch_schema(commit: str) -> str:
    """The ``ty.schema.json`` text at the astral-sh/ruff *commit*.

    Raises :class:`SnapshotError` on any HTTP or network failure, and on a
    response that is not a 200.
    """
    url = schema_url(commit)
    try:
        # The URL is a fixed https address built from a validated commit sha.
        with urllib.request.urlopen(url, timeout=_FETCH_TIMEOUT_SECONDS) as response:  # noqa: S310
            status = response.status
            body: bytes = response.read()
    except (urllib.error.URLError, OSError) as exc:
        msg = f"could not fetch {url}: {exc}"
        raise SnapshotError(msg) from exc
    if status != 200:
        msg = f"fetching {url} returned HTTP {status}"
        raise SnapshotError(msg)
    return body.decode("utf-8")


def write_snapshot(
    *, version: str, commit: str, schema_text: str, directory: Path = SNAPSHOT_DIR
) -> Path:
    """Write the snapshot for ty *version* from *schema_text*; return its path."""
    if not _VERSION_RE.fullmatch(version):
        msg = f"ty version {version!r} is not MAJOR.MINOR.PATCH"
        raise SnapshotError(msg)
    text = render_snapshot(
        version=version,
        commit=commit,
        source_url=schema_url(commit),
        schema_text=schema_text,
    )
    path = snapshot_path(version, directory)
    directory.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path
