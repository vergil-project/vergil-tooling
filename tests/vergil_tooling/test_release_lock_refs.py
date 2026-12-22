"""The lock ref and the lock history ref (epic vergil-project/.github#1664, Task 17).

Exercised against a local bare repository served as ``origin``; see
:mod:`tests.vergil_tooling.release_lock_stubs`.
"""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import patch

import pytest

from tests.vergil_tooling.release_lock_stubs import REPO, FlakyPush, Origin, make_origin
from vergil_tooling.lib import forge_access, git, retry, trust
from vergil_tooling.lib.ref_store import transport
from vergil_tooling.lib.release_lock import RefReadError, RefWriteError, history, refs
from vergil_tooling.lib.release_lock.model import (
    LockRecord,
    RefWriteUnknownError,
    ReleaseLockError,
    to_json,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

#: The real ``github_origin_url``, kept before the fixture points it at the bare origin.
_REAL_GITHUB_ORIGIN_URL = refs.github_origin_url


def _git(where: Path, *args: str) -> str:
    """Run git in *where*, returning its stdout stripped."""
    result = subprocess.run(
        ("git", "-C", str(where), *args), check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


def _fail_git(monkeypatch: pytest.MonkeyPatch, subcommand: str) -> None:
    """Make every ``lib.git`` read of *subcommand* fail."""
    real = git.read_output

    def read_output(*args: str) -> str:
        if subcommand in args:
            raise subprocess.CalledProcessError(1, ("git", *args), stderr=f"{subcommand} broke")
        return real(*args)

    monkeypatch.setattr(git, "read_output", read_output)


_IDENT = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}


@pytest.fixture
def origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Origin:
    return make_origin(tmp_path, monkeypatch)


def _record(stage: str = "pre-check", token: str = "t1") -> LockRecord:  # noqa: S107
    return LockRecord(
        holder_identity="human",
        holder_host="mac.local",
        version="2.1.400",
        worktree="",
        tracking_issue="",
        stage=stage,
        health="running",
        broken_stage="",
        started_at="2026-11-27T10:00:00Z",
        heartbeat_at="2026-11-27T10:01:00Z",
        token=token,
    )


def _entry(action: str = "reclaim", actor: str = "user-agent") -> history.HistoryEntry:
    return history.HistoryEntry(
        action=cast("history.Action", action),
        old=to_json(_record()),
        actor=actor,
        at="2026-11-27T11:00:00Z",
        reason="stale",
        rearmed=(),
    )


# --- the lock ref -----------------------------------------------------------------


def test_absent_lock_reads_as_free(origin: Origin) -> None:
    del origin
    state = refs.read_lock(REPO)
    assert state == refs.LockState(sha=None, record=None, error="")
    assert not state.held


def test_take_lock_create_only_second_take_returns_none(origin: Origin) -> None:
    sha = refs.take_lock(REPO, _record())
    assert sha is not None
    assert origin.sha(refs.LOCK_REF) == sha
    assert refs.take_lock(REPO, _record(token="t2")) is None
    state = refs.read_lock(REPO)
    assert state.held
    assert state.sha == sha
    assert state.record == _record()
    assert state.error == ""
    assert state.text == origin.file(refs.LOCK_REF, refs.LOCK_FILE)
    assert json.loads(origin.file(refs.LOCK_REF, refs.LOCK_FILE))["token"] == "t1"


def test_update_lock_cas_mismatch_returns_none(origin: Origin) -> None:
    first = refs.take_lock(REPO, _record())
    assert first is not None
    second = refs.update_lock(REPO, _record(stage="cut"), expected=first)
    assert second is not None
    assert second != first
    assert refs.update_lock(REPO, _record(stage="tag"), expected=first) is None
    assert origin.sha(refs.LOCK_REF) == second
    assert refs.read_lock(REPO).record == _record(stage="cut")


def test_update_absent_lock_is_a_mismatch(origin: Origin) -> None:
    del origin
    assert refs.update_lock(REPO, _record(), expected="1" * 40) is None


def test_delete_lock_cas_mismatch_returns_false_and_keeps_ref(origin: Origin) -> None:
    first = refs.take_lock(REPO, _record())
    assert first is not None
    second = refs.update_lock(REPO, _record(stage="cut"), expected=first)
    assert refs.delete_lock(REPO, expected=first) is False
    assert origin.sha(refs.LOCK_REF) == second
    assert second is not None
    assert refs.delete_lock(REPO, expected=second) is True
    assert origin.sha(refs.LOCK_REF) is None
    assert not refs.read_lock(REPO).held


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("{not json", "not valid JSON"),
        (json.dumps({"health": "running"}), "missing"),
        (None, "UTF-8"),
    ],
)
def test_unparseable_lock_reads_as_held(origin: Origin, text: str | None, match: str) -> None:
    if text is None:
        blob = _non_utf8_blob(origin)
        tree = origin.git("mktree", stdin=f"100644 blob {blob}\t{refs.LOCK_FILE}\n")
        sha = origin.git("commit-tree", tree, "-m", "bad", env=_IDENT)
    else:
        sha = origin.commit(refs.LOCK_FILE, text)
    origin.set_ref(refs.LOCK_REF, sha)
    state = refs.read_lock(REPO)
    assert state.held
    assert state.sha == sha
    assert state.record is None
    assert match in state.error
    # The text is kept as read, so a break can record it; an unreadable file has none.
    assert state.text == (text or "")
    # Nothing takes or overwrites it.
    assert refs.take_lock(REPO, _record()) is None
    assert origin.sha(refs.LOCK_REF) == sha


def _non_utf8_blob(origin: Origin) -> str:
    path = origin.path / "bad.bin"
    path.write_bytes(b"\xff\xfe{")
    return origin.git("hash-object", "-w", str(path))


def test_lock_commit_without_its_file_reads_as_held(origin: Origin) -> None:
    sha = origin.commit("other.json", "{}")
    origin.set_ref(refs.LOCK_REF, sha)
    state = refs.read_lock(REPO)
    assert state.held
    assert state.record is None
    assert refs.LOCK_FILE in state.error


def test_lock_ref_at_a_non_commit_reads_as_held(origin: Origin) -> None:
    blob = origin.git("hash-object", "-w", "--stdin", stdin="{}")
    origin.set_ref(refs.LOCK_REF, blob)
    state = refs.read_lock(REPO)
    assert state.held
    assert state.sha == blob
    assert state.record is None
    assert state.error


def test_lock_read_has_no_trusted_author_check(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_trust(*args: object, **kwargs: object) -> None:
        raise AssertionError("the lock is read with no trusted-author check")

    monkeypatch.setattr(trust, "require_trusted_commit", no_trust)
    monkeypatch.setattr(trust, "load_trusted_authors", no_trust)
    sha = origin.commit(
        refs.LOCK_FILE, to_json(_record()), author="Outsider", email="outsider@example.com"
    )
    origin.set_ref(refs.LOCK_REF, sha)
    assert origin.git("log", "-1", "--format=%an", sha) == "Outsider"
    state = refs.read_lock(REPO)
    assert state.record == _record()
    assert state.sha == sha


def test_transport_failure_raises_not_returns_none(
    origin: Origin, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del origin
    missing = str(tmp_path / "no-such-origin.git")
    monkeypatch.setattr(refs, "github_origin_url", lambda repo: missing)
    monkeypatch.setattr(retry, "compute_delay", lambda attempt: 0.0)
    with pytest.raises(RefWriteError, match="refs/vergil/release-lock"):
        refs.take_lock(REPO, _record())
    with pytest.raises(RefWriteError):
        refs.update_lock(REPO, _record(), expected="1" * 40)
    with pytest.raises(RefWriteError):
        refs.delete_lock(REPO, expected="1" * 40)
    with pytest.raises(RefReadError, match="refs/vergil/release-lock"):
        refs.read_lock(REPO)
    with pytest.raises(RefWriteError):
        history.append(REPO, _entry())


def test_a_refused_push_with_the_ref_unchanged_raises(origin: Origin) -> None:
    taken = refs.take_lock(REPO, _record())
    assert taken is not None
    origin.reject_pushes()
    with pytest.raises(RefWriteError, match="refused by the test hook"):
        refs.update_lock(REPO, _record(stage="cut"), expected=taken)
    with pytest.raises(RefWriteError, match="refused by the test hook"):
        refs.delete_lock(REPO, expected=taken)
    assert origin.sha(refs.LOCK_REF) == taken


def test_a_refused_create_raises(origin: Origin) -> None:
    origin.reject_pushes()
    with pytest.raises(RefWriteError, match="refused by the test hook"):
        refs.take_lock(REPO, _record())


def test_applied_then_failed_push_reconciled_as_success(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    flaky = FlakyPush(monkeypatch)
    taken = refs.take_lock(REPO, _record())
    assert flaky.pushes == 2  # the landed push, then the retry's rejection
    assert taken is not None
    assert origin.sha(refs.LOCK_REF) == taken

    flaky = FlakyPush(monkeypatch)
    updated = refs.update_lock(REPO, _record(stage="cut"), expected=taken)
    assert flaky.pushes == 2
    assert updated is not None
    assert origin.sha(refs.LOCK_REF) == updated

    flaky = FlakyPush(monkeypatch)
    assert refs.delete_lock(REPO, expected=updated) is True
    assert flaky.pushes == 2
    assert origin.sha(refs.LOCK_REF) is None


def test_rejection_with_foreign_value_is_mismatch(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken = refs.take_lock(REPO, _record())
    assert taken is not None
    foreign = origin.commit(refs.LOCK_FILE, to_json(_record(token="other")))

    FlakyPush(monkeypatch, apply=False, meanwhile=lambda: origin.set_ref(refs.LOCK_REF, foreign))
    assert refs.update_lock(REPO, _record(stage="cut"), expected=taken) is None
    assert origin.sha(refs.LOCK_REF) == foreign

    FlakyPush(monkeypatch, apply=False, meanwhile=lambda: None)
    assert refs.delete_lock(REPO, expected=taken) is False
    assert origin.sha(refs.LOCK_REF) == foreign

    origin.git("update-ref", "-d", refs.LOCK_REF)
    FlakyPush(monkeypatch, apply=False, meanwhile=lambda: origin.set_ref(refs.LOCK_REF, foreign))
    assert refs.take_lock(REPO, _record()) is None
    assert origin.sha(refs.LOCK_REF) == foreign


#: git's stderr for a push a ``--force-with-lease`` refused because the ref was not as leased.
_STALE_INFO = (
    " ! [rejected]        refs/vergil/release-lock -> refs/vergil/release-lock (stale info)\n"
    "error: failed to push some refs to 'origin'\n"
)


def test_a_lost_create_race_that_clears_before_the_reread_returns_false(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Another holder has the lock when our create-only push is refused as stale; it releases
    # the lock before write_ref re-reads, so the re-read finds the ref absent.
    holder = origin.commit(refs.LOCK_FILE, to_json(_record(token="other")))
    origin.set_ref(refs.LOCK_REF, holder)
    flaky = FlakyPush(
        monkeypatch,
        apply=False,
        meanwhile=lambda: origin.git("update-ref", "-d", refs.LOCK_REF),
        stderr=_STALE_INFO,
    )
    assert refs.take_lock(REPO, _record()) is None
    assert flaky.pushes == 1  # not transient, so not retried
    assert origin.sha(refs.LOCK_REF) is None


def test_a_lost_update_race_with_the_ref_still_at_expected_returns_false(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken = refs.take_lock(REPO, _record())
    assert taken is not None
    flaky = FlakyPush(monkeypatch, apply=False, stderr=_STALE_INFO)
    assert refs.update_lock(REPO, _record(stage="cut"), expected=taken) is None
    assert flaky.pushes == 1
    assert origin.sha(refs.LOCK_REF) == taken


def test_a_ref_someone_else_still_holds_returns_false(origin: Origin) -> None:
    holder = origin.commit(refs.LOCK_FILE, to_json(_record(token="other")))
    origin.set_ref(refs.LOCK_REF, holder)
    assert refs.take_lock(REPO, _record()) is None
    assert origin.sha(refs.LOCK_REF) == holder


def test_a_non_lease_push_failure_with_the_ref_unchanged_raises(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A 502 is retried until the budget is spent, then reconciled: the ref is absent, so it raises.
    FlakyPush(monkeypatch, apply=False, failures=retry.MAX_RETRIES + 1)
    with pytest.raises(RefWriteError, match="502 Bad Gateway"):
        refs.take_lock(REPO, _record())
    assert origin.sha(refs.LOCK_REF) is None


@pytest.mark.parametrize(
    ("stderr", "lease_refused"),
    [
        (_STALE_INFO, True),
        ("! [rejected]        main -> main (stale info)", True),
        (" ! [rejected]        main -> main (non-fast-forward)\n", False),
        ("remote: 502 Bad Gateway\n", False),
        ("error: (stale info) mentioned in prose\n", False),
        ("", False),
        (None, False),
    ],
)
def test_only_git_lease_rejection_counts_as_lease_refused(
    stderr: str | None, lease_refused: bool
) -> None:
    exc = subprocess.CalledProcessError(1, ["git", "push"], stderr=stderr)
    assert transport._lease_rejected(exc) is lease_refused


def test_writes_keep_stdout_clean(origin: Origin, capsys: pytest.CaptureFixture[str]) -> None:
    del origin
    taken = refs.take_lock(REPO, _record())
    assert taken is not None
    refs.read_lock(REPO)
    refs.delete_lock(REPO, expected=taken)
    history.append(REPO, _entry())
    assert capsys.readouterr().out == ""


def test_lock_commit_is_one_file_with_no_parent(origin: Origin) -> None:
    taken = refs.take_lock(REPO, _record())
    assert taken is not None
    assert origin.git("ls-tree", "--name-only", taken) == refs.LOCK_FILE
    assert origin.git("rev-list", "--count", taken) == "1"


def test_a_malformed_repo_is_refused(origin: Origin) -> None:
    del origin
    with pytest.raises(ValueError, match="not an <owner>"):
        refs.read_lock("https://example.com/x")


# --- the history ref --------------------------------------------------------------


def test_history_append_creates_then_chains(origin: Origin) -> None:
    assert history.read_history(REPO) == []
    history.append(REPO, _entry("break", "human"))
    history.append(REPO, _entry("reclaim-rearm"))
    assert [e.action for e in history.read_history(REPO)] == ["break", "reclaim-rearm"]
    tip = origin.sha(refs.HISTORY_REF)
    assert tip is not None
    assert origin.git("rev-list", "--count", tip) == "2"
    assert history.read_history(REPO)[0] == _entry("break", "human")


def test_history_append_concurrent_both_kept(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    history.append(REPO, _entry("break", "human"))

    def other_writer() -> None:
        tip = origin.sha(refs.HISTORY_REF)
        text = history.entry_json(_entry("takeover", "other"))
        origin.set_ref(refs.HISTORY_REF, origin.commit(history.HISTORY_FILE, text, parent=tip))

    flaky = FlakyPush(monkeypatch, apply=False, meanwhile=other_writer)
    history.append(REPO, _entry("reclaim", "agent"))
    assert flaky.pushes == 3  # the failure, the retry's rejection, the rebuilt append
    assert [(e.action, e.actor) for e in history.read_history(REPO)] == [
        ("break", "human"),
        ("takeover", "other"),
        ("reclaim", "agent"),
    ]


def test_history_applied_then_failed_is_not_duplicated(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    del origin
    FlakyPush(monkeypatch)
    history.append(REPO, _entry())
    assert len(history.read_history(REPO)) == 1


def test_history_applied_then_buried_by_another_append_is_success(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    def other_writer() -> None:
        tip = origin.sha(refs.HISTORY_REF)
        text = history.entry_json(_entry("takeover", "other"))
        origin.set_ref(refs.HISTORY_REF, origin.commit(history.HISTORY_FILE, text, parent=tip))

    FlakyPush(monkeypatch, meanwhile=other_writer)
    history.append(REPO, _entry("reclaim", "agent"))
    assert [e.action for e in history.read_history(REPO)] == ["reclaim", "takeover"]


def test_history_append_gives_up_after_bounded_contention(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    history.append(REPO, _entry("break", "human"))
    real_write = refs.write_ref

    def always_beaten(where: Path, ref: str, *, new: str | None, expected: str | None) -> bool:
        tip = origin.sha(refs.HISTORY_REF)
        text = history.entry_json(_entry("takeover", "other"))
        origin.set_ref(refs.HISTORY_REF, origin.commit(history.HISTORY_FILE, text, parent=tip))
        return real_write(where, ref, new=new, expected=expected)

    monkeypatch.setattr(refs, "write_ref", always_beaten)
    with pytest.raises(RefWriteError, match="concurrent"):
        history.append(REPO, _entry("reclaim", "agent"))


def test_history_entry_rejects_unknown_action() -> None:
    with pytest.raises(ValueError, match="action"):
        _entry("done")


def test_unparseable_history_entry_raises(origin: Origin) -> None:
    origin.set_ref(refs.HISTORY_REF, origin.commit(history.HISTORY_FILE, "{bad"))
    with pytest.raises(RefReadError, match="history"):
        history.read_history(REPO)


@pytest.mark.parametrize(
    "data",
    [
        [],
        {"action": "break"},
        {
            "action": "break",
            "old": "",
            "actor": "h",
            "at": "x",
            "reason": "r",
            "rearmed": "not-a-list",
        },
        {"action": "break", "old": "", "actor": 1, "at": "x", "reason": "r", "rearmed": []},
    ],
)
def test_malformed_history_entries_raise(origin: Origin, data: object) -> None:
    origin.set_ref(refs.HISTORY_REF, origin.commit(history.HISTORY_FILE, json.dumps(data)))
    with pytest.raises(RefReadError, match="history"):
        history.read_history(REPO)


def test_history_entry_with_an_unknown_action_raises(origin: Origin) -> None:
    text = history.entry_json(_entry()).replace('"reclaim"', '"done"')
    origin.set_ref(refs.HISTORY_REF, origin.commit(history.HISTORY_FILE, text))
    with pytest.raises(RefReadError, match="not valid: action"):
        history.read_history(REPO)


def test_history_listing_failure_raises(origin: Origin, monkeypatch: pytest.MonkeyPatch) -> None:
    del origin
    history.append(REPO, _entry())
    _fail_git(monkeypatch, "rev-list")
    with pytest.raises(RefReadError, match="rev-list broke"):
        history.read_history(REPO)


def test_history_deleted_under_an_append_is_recreated(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    history.append(REPO, _entry("break", "human"))
    FlakyPush(
        monkeypatch, apply=False, meanwhile=lambda: origin.git("update-ref", "-d", refs.HISTORY_REF)
    )
    history.append(REPO, _entry("reclaim", "agent"))
    assert [e.action for e in history.read_history(REPO)] == ["reclaim"]


def test_history_ancestry_check_failure_raises(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    history.append(REPO, _entry("break", "human"))

    def other_writer() -> None:
        tip = origin.sha(refs.HISTORY_REF)
        text = history.entry_json(_entry("takeover", "other"))
        origin.set_ref(refs.HISTORY_REF, origin.commit(history.HISTORY_FILE, text, parent=tip))

    def broken(*args: Any, **kwargs: Any) -> bool:
        raise subprocess.CalledProcessError(128, ("git", "merge-base"), stderr="merge-base broke")

    FlakyPush(monkeypatch, apply=False, meanwhile=other_writer)
    monkeypatch.setattr(git, "is_ancestor", broken)
    with pytest.raises(RefWriteError, match="merge-base broke"):
        history.append(REPO, _entry("reclaim", "agent"))


# --- the shared transport ---------------------------------------------------------


def test_github_origin_url_is_the_github_clone_url() -> None:
    assert _REAL_GITHUB_ORIGIN_URL("org/repo") == "https://github.com/org/repo.git"


def test_release_lock_origin_is_github_in_a_github_clone(
    origin: Origin, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del origin
    clone = tmp_path / "github-clone"
    _git(tmp_path, "init", "-q", str(clone))
    _git(clone, "remote", "add", "origin", "https://github.com/org/repo.git")
    monkeypatch.chdir(clone)
    monkeypatch.setattr(refs, "github_origin_url", _REAL_GITHUB_ORIGIN_URL)
    with refs.scratch(REPO, RefReadError) as where:
        assert _git(where, "remote", "get-url", "origin") == "https://github.com/org/repo.git"


def test_release_lock_origin_is_github_in_a_forge_clone(
    origin: Origin, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A forge clone's origin is on the forge, yet the release lock still names GitHub:
    # its refs are not the clone's to move (spec 7.7 and 7.11).
    del origin
    forge = "http://forge.home.arpa:3300/"
    clone = tmp_path / "forge-clone"
    _git(tmp_path, "init", "-q", str(clone))
    _git(clone, "remote", "add", "origin", f"{forge}org/repo.git")
    monkeypatch.chdir(clone)
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: forge)
    monkeypatch.setattr(refs, "github_origin_url", _REAL_GITHUB_ORIGIN_URL)
    with refs.scratch(REPO, RefReadError) as where:
        scratch_origin = _git(where, "remote", "get-url", "origin")
    assert scratch_origin == "https://github.com/org/repo.git"
    assert not scratch_origin.startswith(forge)


def test_scratch_failure_raises_the_callers_error(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    del origin
    _fail_git(monkeypatch, "init")
    with pytest.raises(RefReadError, match="scratch repository"):
        refs.read_lock(REPO)
    with pytest.raises(RefWriteError, match="scratch repository"):
        refs.take_lock(REPO, _record())


def test_present_lock_that_cannot_be_fetched_reads_as_held(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken = refs.take_lock(REPO, _record())
    _fail_git(monkeypatch, "fetch")
    state = refs.read_lock(REPO)
    assert state.held
    assert state.sha == taken
    assert state.record is None
    assert "fetch broke" in state.error
    assert origin.sha(refs.LOCK_REF) == taken


def test_build_failure_raises(origin: Origin, monkeypatch: pytest.MonkeyPatch) -> None:
    _fail_git(monkeypatch, "commit-tree")
    with pytest.raises(RefWriteError, match="commit-tree broke"):
        refs.take_lock(REPO, _record())
    assert origin.sha(refs.LOCK_REF) is None


@pytest.mark.parametrize("expected", ["0" * 40, "abc", "G" * 40, ""])
def test_a_malformed_expected_value_is_refused(origin: Origin, expected: str) -> None:
    del origin
    with pytest.raises(ValueError, match="not a commit sha"):
        refs.update_lock(REPO, _record(), expected=expected)
    with pytest.raises(ValueError, match="not a commit sha"):
        refs.delete_lock(REPO, expected=expected)


# -- the release path's fetch and its ref-lock race (#5457) -------------------

_RACE_NEW = "008583f35026556afdb9f1468b7eda56d187e6f9"
_RACE_OLD = "3111ea2754d0e73fba8aaee3ddd771f07a9f7b89"
_RACE_LINE = (
    "error: cannot lock ref 'refs/remotes/origin/main': "
    f"is at {_RACE_NEW} but expected {_RACE_OLD}\n"
)
_FETCH_SHA = "a" * 40


def _fetch_fake(
    fetches: list[subprocess.CompletedProcess[str]],
) -> tuple[Any, list[tuple[str, ...]]]:
    """A ``subprocess.run`` stand-in: each ``fetch`` pops the next result; rev-parse gives a sha."""
    pending = list(fetches)
    calls: list[tuple[str, ...]] = []

    def run(argv: tuple[str, ...], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(tuple(argv))
        if "fetch" in argv:
            result = pending.pop(0)
            if kwargs.get("check") and result.returncode:
                raise subprocess.CalledProcessError(
                    result.returncode, argv, output=result.stdout, stderr=result.stderr
                )
            return result
        return subprocess.CompletedProcess(argv, 0, stdout=f"{_FETCH_SHA}\n", stderr="")

    return run, calls


def test_release_fetch_lock_race_is_retried_and_clears(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake, calls = _fetch_fake(
        [subprocess.CompletedProcess((), 1, stdout="", stderr=_RACE_LINE), _ok()]
    )
    with (
        patch("vergil_tooling.lib.git.github.get_installation_token", return_value=None),
        patch("vergil_tooling.lib.git.subprocess.run", side_effect=fake),
        patch("vergil_tooling.lib.git.time.sleep") as m_sleep,
    ):
        assert refs.fetch(tmp_path, "refs/heads/main") == _FETCH_SHA
    assert sum("fetch" in call for call in calls) == 2
    assert m_sleep.call_count == 1
    assert "ref-lock race" in capsys.readouterr().err


def test_release_fetch_lock_race_that_persists_raises_ref_read_error(tmp_path: Path) -> None:
    race = subprocess.CompletedProcess((), 1, stdout="", stderr=_RACE_LINE)
    fake, calls = _fetch_fake([race] * (git.LOCK_RACE_RETRIES + 1))
    with (
        patch("vergil_tooling.lib.git.github.get_installation_token", return_value=None),
        patch("vergil_tooling.lib.git.subprocess.run", side_effect=fake),
        patch("vergil_tooling.lib.git.time.sleep") as m_sleep,
        pytest.raises(RefReadError, match="fetching refs/heads/main from origin failed"),
    ):
        refs.fetch(tmp_path, "refs/heads/main")
    assert sum("fetch" in call for call in calls) == git.LOCK_RACE_RETRIES + 1
    assert m_sleep.call_count == git.LOCK_RACE_RETRIES


def _ok() -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess((), 0, stdout="", stderr="")


def test_unreadable_lock_still_held_after_move(
    origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin.set_ref(refs.LOCK_REF, origin.commit(refs.LOCK_FILE, to_json(_record())))
    _fail_git(monkeypatch, "fetch")
    state = refs.read_lock(REPO)
    assert state.held
    assert state.record is None
    assert "fetching refs/vergil/release-lock from origin failed" in state.error


def test_release_lock_error_names_catch_moved_errors(
    origin: Origin, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del origin
    missing = str(tmp_path / "no-such-origin.git")
    monkeypatch.setattr(refs, "github_origin_url", lambda repo: missing)
    monkeypatch.setattr(retry, "compute_delay", lambda attempt: 0.0)
    bogus = "1" * 40
    with refs.scratch(REPO, RefReadError) as where:
        failures: list[tuple[type[ReleaseLockError], Callable[[], object]]] = [
            (RefReadError, lambda: refs.list_remote(where, "refs/*")),
            (RefReadError, lambda: refs.remote_sha(where, refs.LOCK_REF)),
            (RefReadError, lambda: refs.fetch(where, refs.LOCK_REF)),
            (RefReadError, lambda: refs.read_file(where, bogus, refs.LOCK_FILE)),
            (RefWriteError, lambda: refs.build(where, "x", "f.json", "m", parent=bogus)),
            # The push and its re-read both fail here, so the outcome is unknown.
            (
                RefWriteUnknownError,
                lambda: refs.write_ref(where, refs.LOCK_REF, new=None, expected=bogus),
            ),
            (RefWriteUnknownError, lambda: refs.delete_lock(REPO, expected=bogus)),
        ]
        for error, call in failures:
            with pytest.raises(ReleaseLockError) as caught:
                call()
            assert type(caught.value) is error
    _fail_git(monkeypatch, "init")
    with pytest.raises(ReleaseLockError) as scratch_failure, refs.scratch(REPO, RefWriteError):
        pass
    assert type(scratch_failure.value) is RefWriteError


@pytest.mark.parametrize("field", ["reason", "rearmed"])
def test_history_entry_with_a_wrong_typed_field_raises(origin: Origin, field: str) -> None:
    data = json.loads(history.entry_json(_entry()))
    data[field] = "not a list" if field == "rearmed" else ["not", "text"]
    origin.set_ref(refs.HISTORY_REF, origin.commit(history.HISTORY_FILE, json.dumps(data)))
    with pytest.raises(RefReadError, match="wrong type"):
        history.read_history(REPO)
