"""Tests for ``lib/cutover/checkpoint``: the progress a resumable Capture keeps."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, Any

import pytest

from vergil_tooling.lib.cutover.checkpoint import FORMAT_VERSION, Checkpoint, CheckpointError

if TYPE_CHECKING:
    from pathlib import Path

IDENTITY = {"org": "org", "accounts": "abc", "tool": "2.1.0"}


def write(path: Path, data: Any) -> None:
    path.write_text(data if isinstance(data, str) else json.dumps(data))


def good(**sections: Any) -> dict[str, Any]:
    return {"format": FORMAT_VERSION, "identity": IDENTITY, "sections": sections}


def test_a_new_checkpoint_has_no_file_and_is_not_resumed(tmp_path: Path) -> None:
    cp = Checkpoint(tmp_path / "s.json", IDENTITY)
    assert not cp.resumed
    assert cp.section("repos") is None
    assert not (tmp_path / "s.json").exists()


def test_record_saves_and_a_new_checkpoint_resumes_it(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    Checkpoint(path, IDENTITY).record("repos", ["a", "b"], "2", done=False)
    assert json.loads(path.read_text()) == {
        "format": FORMAT_VERSION,
        "identity": IDENTITY,
        "sections": {"repos": {"items": ["a", "b"], "after": "2", "done": False}},
    }
    resumed = Checkpoint(path, IDENTITY)
    assert resumed.resumed
    assert resumed.section("repos") == {"items": ["a", "b"], "after": "2", "done": False}


def test_record_appends_items_and_sets_the_cursor_and_done(tmp_path: Path) -> None:
    cp = Checkpoint(tmp_path / "s.json", IDENTITY)
    cp.record("repos", ["a"], "1", done=False)
    cp.record("repos", ["b"], None, done=True)
    assert cp.section("repos") == {"items": ["a", "b"], "after": None, "done": True}


def test_save_leaves_no_partial_file(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    Checkpoint(path, IDENTITY).record("repos", [], None, done=True)
    assert path.exists()
    assert not (tmp_path / "s.json.partial").exists()


def test_discard_removes_the_file_and_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    cp = Checkpoint(path, IDENTITY)
    cp.record("repos", ["a"], None, done=True)
    cp.discard()
    assert not path.exists()
    cp.discard()
    assert not path.exists()


def test_a_checkpoint_for_another_org_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    Checkpoint(path, IDENTITY).record("repos", ["a"], None, done=True)
    with pytest.raises(CheckpointError) as exc:
        Checkpoint(path, {**IDENTITY, "org": "other"})
    assert str(exc.value) == (
        f"{path} was written for a different org; delete it to start again,"
        " or name another with --state"
    )


@pytest.mark.parametrize(
    ("changed", "named"),
    [
        ({"accounts": "xyz"}, "accounts"),
        ({"tool": "9.9.9"}, "tool"),
        ({"accounts": "xyz", "tool": "9.9.9"}, "accounts, tool"),
    ],
)
def test_a_checkpoint_for_another_accounts_or_tool_names_each_difference(
    tmp_path: Path, changed: dict[str, str], named: str
) -> None:
    path = tmp_path / "s.json"
    Checkpoint(path, IDENTITY).record("repos", [], None, done=True)
    with pytest.raises(CheckpointError, match=f"different {named};"):
        Checkpoint(path, {**IDENTITY, **changed})


def test_an_identity_key_missing_on_one_side_is_named(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    write(path, good())
    with pytest.raises(CheckpointError, match="different tool, version"):
        Checkpoint(path, {**IDENTITY, "tool": "2", "version": "1"})


@pytest.mark.parametrize(
    ("data", "why"),
    [
        ("{not json", "cannot be read"),
        ("[]", "not a JSON object"),
        ({"identity": IDENTITY, "sections": {}}, "not format 2"),
        ({"format": 1, "identity": IDENTITY, "sections": {}}, "not format 2"),
        ({"format": True, "identity": IDENTITY, "sections": {}}, "not format 2"),
        ({"format": 2, "sections": {}}, "no identity object"),
        ({"format": 2, "identity": "org", "sections": {}}, "no identity object"),
        ({"format": 2, "identity": IDENTITY}, "no sections object"),
        ({"format": 2, "identity": IDENTITY, "sections": []}, "no sections object"),
        (
            {"format": 2, "identity": IDENTITY, "sections": {"repos": 5}},
            "section 'repos' is malformed",
        ),
        (
            {
                "format": 2,
                "identity": IDENTITY,
                "sections": {"repos": {"done": True, "after": None}},
            },
            "section 'repos' is malformed",
        ),
        (
            {"format": 2, "identity": IDENTITY, "sections": {"repos": {"items": 1, "done": True}}},
            "section 'repos' is malformed",
        ),
        (
            {"format": 2, "identity": IDENTITY, "sections": {"repos": {"items": [], "done": 1}}},
            "section 'repos' is malformed",
        ),
        (
            {
                "format": 2,
                "identity": IDENTITY,
                "sections": {"repos": {"items": [], "done": True, "after": 3}},
            },
            "section 'repos' is malformed",
        ),
        (
            {
                "format": 2,
                "identity": IDENTITY,
                "sections": {"repos": {"items": [], "done": False, "after": None}},
            },
            "section 'repos' is malformed",
        ),
    ],
)
def test_an_unusable_file_is_refused(tmp_path: Path, data: Any, why: str) -> None:
    path = tmp_path / "s.json"
    write(path, data)
    with pytest.raises(CheckpointError, match=f"not a usable checkpoint \\({why}") as exc:
        Checkpoint(path, IDENTITY)
    assert str(exc.value).endswith("; delete it to start again")


def test_a_checkpoint_that_is_a_directory_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    path.mkdir()
    with pytest.raises(CheckpointError, match="cannot be read"):
        Checkpoint(path, IDENTITY)


def test_a_valid_section_of_a_pending_read_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    write(path, good(repos={"items": ["a"], "after": "1", "done": False}))
    assert Checkpoint(path, IDENTITY).section("repos") == {
        "items": ["a"],
        "after": "1",
        "done": False,
    }


def mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


def test_a_new_checkpoint_file_is_owner_only_under_a_permissive_umask(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    old = os.umask(0o002)
    try:
        Checkpoint(path, IDENTITY).record("repos", ["a"], "1", done=False)
    finally:
        os.umask(old)
    assert mode(path) == 0o600


def test_a_saved_file_left_wider_ends_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    Checkpoint(path, IDENTITY).record("repos", ["a"], "1", done=False)
    path.chmod(0o664)
    Checkpoint(path, IDENTITY).record("repos", ["b"], "2", done=False)
    assert mode(path) == 0o600


def test_a_stale_partial_file_left_wider_is_owner_only_when_written(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    partial = tmp_path / "s.json.partial"
    partial.write_text("stale")
    partial.chmod(0o664)
    Checkpoint(path, IDENTITY).record("repos", ["a"], "1", done=False)
    assert mode(path) == 0o600
    assert not partial.exists()
