"""The ty rule snapshot writer: rule names from ``ty.schema.json``, one per line.

The snapshot is the list of rule names a ty release knows, taken from the
``ty.schema.json`` the astral-sh/ruff commit that ty's ``ruff`` submodule pins
ships. The gate's :mod:`vergil_tooling.lib.ty_gate` tests check its raised
rules against these files.
"""

from __future__ import annotations

import json
import urllib.error
from typing import TYPE_CHECKING

import pytest

from vergil_tooling.lib import ty_rule_snapshot
from vergil_tooling.lib.ty_rule_snapshot import (
    SnapshotError,
    fetch_schema,
    render_snapshot,
    rule_names,
    schema_url,
    write_snapshot,
)

if TYPE_CHECKING:
    from pathlib import Path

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


@pytest.mark.parametrize(
    "text",
    ["[1]", '{"definitions": 1}', '{"definitions": {"Rules": []}}'],
)
def test_rule_names_raise_when_a_level_is_not_an_object(text: str) -> None:
    with pytest.raises(SnapshotError, match="definitions.Rules.properties"):
        rule_names(text)


_COMMIT = "56e6969d5eb893c8056deea953274a6464874eda"


def test_schema_url_pins_the_commit() -> None:
    assert schema_url(_COMMIT) == (
        f"https://raw.githubusercontent.com/astral-sh/ruff/{_COMMIT}/ty.schema.json"
    )


@pytest.mark.parametrize("commit", ["", "main", "56e6969", _COMMIT.upper()])
def test_schema_url_rejects_a_commit_that_is_not_a_full_sha(commit: str) -> None:
    with pytest.raises(SnapshotError, match="40-character sha"):
        schema_url(commit)


def test_write_snapshot_writes_the_version_file(tmp_path: Path) -> None:
    path = write_snapshot(version="1.3.0", commit=_COMMIT, schema_text=_SCHEMA, directory=tmp_path)
    assert path == tmp_path / "rules-1.3.0.txt"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# ty 1.3.0 rule names")
    assert "unsound-yield\n" in text


def test_write_snapshot_rejects_a_version_that_is_not_three_numbers(tmp_path: Path) -> None:
    with pytest.raises(SnapshotError, match="MAJOR.MINOR.PATCH"):
        write_snapshot(version="1.3", commit=_COMMIT, schema_text=_SCHEMA, directory=tmp_path)
    assert list(tmp_path.iterdir()) == []


class _FakeResponse:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body


def test_fetch_schema_returns_the_body(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        ty_rule_snapshot.urllib.request,
        "urlopen",
        lambda _url, timeout: _FakeResponse(200, _SCHEMA.encode("utf-8")),
    )
    assert fetch_schema(_COMMIT) == _SCHEMA


def test_fetch_schema_raises_on_a_network_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_url: str, timeout: float) -> _FakeResponse:
        raise urllib.error.URLError("refused")

    monkeypatch.setattr(ty_rule_snapshot.urllib.request, "urlopen", refuse)
    with pytest.raises(SnapshotError, match="could not fetch"):
        fetch_schema(_COMMIT)


def test_fetch_schema_raises_on_a_non_200_status(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        ty_rule_snapshot.urllib.request,
        "urlopen",
        lambda _url, timeout: _FakeResponse(404, b"Not Found"),
    )
    with pytest.raises(SnapshotError, match="HTTP 404"):
        fetch_schema(_COMMIT)
