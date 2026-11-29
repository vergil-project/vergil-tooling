"""The shared appended history of :mod:`vergil_tooling.lib.ref_store` (epic vergil-project/.github#1818).

Exercised against a local bare repository served as ``origin``; see
:mod:`tests.vergil_tooling.release_lock_stubs`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.release_lock_stubs import REPO, FlakyPush, make_origin
from vergil_tooling.lib import retry
from vergil_tooling.lib.ref_store import transport
from vergil_tooling.lib.ref_store.history import AppendedHistory

if TYPE_CHECKING:
    from pathlib import Path

    from tests.vergil_tooling.release_lock_stubs import Origin

REF = "refs/vergil/test-history"
FILE = "test-history.json"
FIELDS = ("action", "who")


class _ReadError(Exception):
    """A test read failure."""


class _WriteError(Exception):
    """A test write failure."""


@pytest.fixture
def origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Origin:
    return make_origin(tmp_path, monkeypatch)


def _history() -> AppendedHistory:
    return AppendedHistory(
        REF,
        FILE,
        ("take", "give-up"),
        FIELDS,
        "vergil: test",
        read_error=_ReadError,
        write_error=_WriteError,
    )


def test_appended_history_refuses_unknown_action(origin: Origin) -> None:
    del origin
    with pytest.raises(ValueError, match="action"):
        _history().append(REPO, {"action": "break", "who": "human"})


def test_appended_history_refuses_a_field_set_other_than_its_own(origin: Origin) -> None:
    del origin
    with pytest.raises(ValueError, match="fields"):
        _history().append(REPO, {"action": "take", "who": "human", "extra": "x"})


def test_appended_history_round_trip(origin: Origin) -> None:
    del origin
    hist = _history()
    hist.append(REPO, {"action": "take", "who": "human"})
    hist.append(REPO, {"action": "give-up", "who": "agent"})
    assert hist.read(REPO) == [
        {"action": "take", "who": "human"},
        {"action": "give-up", "who": "agent"},
    ]


def test_appended_history_concurrent_both_kept(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    del origin
    hist = _history()
    # Another writer's append lands in the gap of the first push, so this
    # append's lease is stale: it is rebuilt on the new tip, and both entries stay.
    FlakyPush(
        monkeypatch,
        apply=False,
        meanwhile=lambda: hist.append(REPO, {"action": "take", "who": "other"}),
    )
    hist.append(REPO, {"action": "give-up", "who": "mine"})
    assert hist.read(REPO) == [
        {"action": "take", "who": "other"},
        {"action": "give-up", "who": "mine"},
    ]


def test_appended_history_read_failure_raises_the_read_class(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_origin(tmp_path, monkeypatch)
    monkeypatch.setattr(retry, "compute_delay", lambda attempt: 0.0)
    missing = str(tmp_path / "no-such-origin.git")
    monkeypatch.setattr(transport, "origin_url", lambda repo: missing)
    with pytest.raises(_ReadError, match="reading"):
        _history().read(REPO)
