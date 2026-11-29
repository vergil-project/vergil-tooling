"""The repo ownership record's model (epic vergil-project/.github#1818, spec §5.1)."""

from __future__ import annotations

import json

import pytest

from vergil_tooling.lib.repo_owner.model import (
    OWNERSHIP_RETRY_SECS,
    OwnerParseError,
    OwnerRecord,
    RunIdentity,
    from_json,
    to_json,
)

_RUN = {"identity": "agent", "host": "mac.local", "run_dir": "/state/run", "token": "r1"}


def _record(**changes: object) -> OwnerRecord:
    fields: dict[str, object] = {
        "epic": "org/repo#1818",
        "task": "org/.github#5300",
        "group": ("org/other", "org/repo"),
        "run": RunIdentity(identity="agent", host="mac.local", run_dir="/state/run", token="r1"),
        "taken_at": "2026-11-29T10:00:00Z",
    }
    fields.update(changes)
    return OwnerRecord(**fields)  # type: ignore[arg-type]


def test_model_round_trip() -> None:
    rec = _record()
    text = to_json(rec)
    assert text.endswith("\n")
    assert from_json(text) == rec


def test_model_rejects_unsorted_group() -> None:
    with pytest.raises(ValueError, match="sorted"):
        _record(group=("org/repo", "org/other"))


def test_model_rejects_unqualified_refs() -> None:
    with pytest.raises(ValueError, match="epic"):
        _record(epic="repo#1818")
    with pytest.raises(ValueError, match="task"):
        _record(task="org/.github")
    with pytest.raises(ValueError, match="group"):
        _record(group=("repo",))


def test_model_rejects_an_empty_run_field() -> None:
    with pytest.raises(ValueError, match="identity"):
        RunIdentity(identity="", host="mac.local", run_dir="/state/run", token="r1")


def test_model_rejects_a_naive_timestamp() -> None:
    with pytest.raises(ValueError, match="UTC"):
        _record(taken_at="2026-11-29T10:00:00")


def test_model_rejects_a_timestamp_that_is_not_iso() -> None:
    with pytest.raises(ValueError, match="ISO 8601"):
        _record(taken_at="yesterday")


def test_model_rejects_an_empty_group() -> None:
    with pytest.raises(ValueError, match="group is empty"):
        _record(group=())


@pytest.mark.parametrize(
    "text",
    [
        "{not json",
        "[]",
        json.dumps({"epic": "org/repo#1818"}),
        json.dumps({**json.loads(to_json(_record())), "extra": 1}),
        json.dumps({**json.loads(to_json(_record())), "group": "org/repo"}),
        json.dumps({**json.loads(to_json(_record())), "run": {"identity": "agent"}}),
        json.dumps({**json.loads(to_json(_record())), "group": ["org/z", "org/a"]}),
        json.dumps({**json.loads(to_json(_record())), "epic": 5}),
        json.dumps({**json.loads(to_json(_record())), "run": {**_RUN, "host": 5}}),
    ],
)
def test_from_json_rejects_a_malformed_record(text: str) -> None:
    with pytest.raises(OwnerParseError):
        from_json(text)


def test_retry_interval_is_five_minutes() -> None:
    assert OWNERSHIP_RETRY_SECS == 300
