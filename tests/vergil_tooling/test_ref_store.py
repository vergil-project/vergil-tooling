"""The shared appended history of :mod:`vergil_tooling.lib.ref_store` (epic .github#1818).

Exercised against a local bare repository served as ``origin``; see
:mod:`tests.vergil_tooling.release_lock_stubs`.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from tests.vergil_tooling.release_lock_stubs import REPO, FlakyPush, make_origin
from vergil_tooling.lib import git, retry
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


def _history(origin: Origin, origin_url: str | None = None) -> AppendedHistory:
    """The test history, whose origin is *origin*'s bare repository (or *origin_url*, if given)."""
    url = str(origin.path) if origin_url is None else origin_url
    return AppendedHistory(
        REF,
        FILE,
        ("take", "give-up"),
        FIELDS,
        "vergil: test",
        read_error=_ReadError,
        write_error=_WriteError,
        origin_url=lambda _repo: url,
    )


def test_appended_history_refuses_unknown_action(origin: Origin) -> None:
    with pytest.raises(ValueError, match="action"):
        _history(origin).append(REPO, {"action": "break", "who": "human"})


def test_appended_history_refuses_a_field_set_other_than_its_own(origin: Origin) -> None:
    with pytest.raises(ValueError, match="fields"):
        _history(origin).append(REPO, {"action": "take", "who": "human", "extra": "x"})


def test_appended_history_round_trip(origin: Origin) -> None:
    hist = _history(origin)
    hist.append(REPO, {"action": "take", "who": "human"})
    hist.append(REPO, {"action": "give-up", "who": "agent"})
    assert hist.read(REPO) == [
        {"action": "take", "who": "human"},
        {"action": "give-up", "who": "agent"},
    ]


def test_appended_history_concurrent_both_kept(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    hist = _history(origin)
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
    origin: Origin, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(retry, "compute_delay", lambda attempt: 0.0)
    missing = str(tmp_path / "no-such-origin.git")
    with pytest.raises(_ReadError, match="reading"):
        _history(origin, origin_url=missing).read(REPO)


def test_scratch_origin_is_exactly_the_one_it_is_given(origin: Origin) -> None:
    given = str(origin.path)
    with transport.scratch(REPO, _WriteError, origin=given) as where:
        assert git.read_output("-C", str(where), "remote", "get-url", "origin") == given


def test_scratch_requires_an_origin() -> None:
    without_origin: Any = transport.scratch
    with pytest.raises(TypeError, match="origin"):
        without_origin(REPO, _WriteError)


class _UnknownError(_WriteError):
    """A test write whose outcome is unknown."""


def _fail_push_and_listing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every push and every ``ls-remote`` of the origin fail, as a dropped network does."""
    real = git.read_output

    def read_output(*args: str) -> str:
        for subcommand in ("push", "ls-remote"):
            if subcommand in args:
                stderr = f"{subcommand} broke"
                raise subprocess.CalledProcessError(1, ("git", *args), stderr=stderr)
        return real(*args)

    monkeypatch.setattr(git, "read_output", read_output)


_NEW = "1" * 40


def test_write_ref_outcome_failed_push_and_reread_raise_unknown(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fail_push_and_listing(monkeypatch)
    with transport.scratch(REPO, _WriteError, origin=str(origin.path)) as where:
        with pytest.raises(_UnknownError, match="push broke") as caught:
            transport.write_ref_outcome(
                where,
                REF,
                new=_NEW,
                expected=None,
                read_error=_ReadError,
                write_error=_WriteError,
                unknown_error=_UnknownError,
            )
        assert "ls-remote broke" in str(caught.value)
        assert isinstance(caught.value.__cause__, _ReadError)
        with pytest.raises(_UnknownError, match="push broke") as delete_caught:
            transport.write_ref(
                where,
                REF,
                new=None,
                expected=_NEW,
                read_error=_ReadError,
                write_error=_WriteError,
                unknown_error=_UnknownError,
            )
        assert "ls-remote broke" in str(delete_caught.value)


def test_write_ref_failed_push_and_reread_default_raise_write_error(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fail_push_and_listing(monkeypatch)
    with (
        transport.scratch(REPO, _WriteError, origin=str(origin.path)) as where,
        pytest.raises(_WriteError, match="push broke") as caught,
    ):
        transport.write_ref(
            where,
            REF,
            new=_NEW,
            expected=None,
            read_error=_ReadError,
            write_error=_WriteError,
        )
    assert type(caught.value) is _WriteError
    assert "ls-remote broke" in str(caught.value)
