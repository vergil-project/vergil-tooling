"""The ty rule snapshot writer: rule names from ``ty.schema.json``, one per line.

The snapshot is the list of rule names a ty release knows, taken from the
``ty.schema.json`` the astral-sh/ruff commit that ty's ``ruff`` submodule pins
ships. The gate's :mod:`vergil_tooling.lib.ty_gate` tests check its raised
rules against these files.
"""

from __future__ import annotations

import json

import pytest

from vergil_tooling.lib.ty_rule_snapshot import (
    SnapshotError,
    render_snapshot,
    rule_names,
)

_SCHEMA = json.dumps(
    {
        "definitions": {
            "Rules": {
                "properties": {
                    "unsound-yield": {},
                    "all": {},
                    "blanket-ignore-comment": {},
                    "disjoint-cast": {},
                }
            }
        }
    }
)


def test_rule_names_are_sorted_and_drop_all() -> None:
    assert rule_names(_SCHEMA) == ["blanket-ignore-comment", "disjoint-cast", "unsound-yield"]


def test_render_names_version_commit_and_source_then_one_rule_per_line() -> None:
    text = render_snapshot(
        version="1.3.0",
        commit="56e6969d5eb893c8056deea953274a6464874eda",
        source_url="https://example.invalid/ty.schema.json",
        schema_text=_SCHEMA,
    )
    lines = text.splitlines()
    header = [line for line in lines if line.startswith("#")]
    assert any("1.3.0" in line for line in header)
    assert any("56e6969d5eb893c8056deea953274a6464874eda" in line for line in header)
    assert any("https://example.invalid/ty.schema.json" in line for line in header)
    assert [line for line in lines if not line.startswith("#")] == [
        "blanket-ignore-comment",
        "disjoint-cast",
        "unsound-yield",
    ]


def test_rule_names_raise_on_missing_rules_definition() -> None:
    with pytest.raises(SnapshotError):
        rule_names(json.dumps({"definitions": {}}))


def test_rule_names_raise_on_empty_rule_list() -> None:
    with pytest.raises(SnapshotError):
        rule_names(json.dumps({"definitions": {"Rules": {"properties": {"all": {}}}}}))


def test_rule_names_raise_on_text_that_is_not_json() -> None:
    with pytest.raises(SnapshotError):
        rule_names("404: Not Found")
