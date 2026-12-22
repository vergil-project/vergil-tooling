"""Tests for the forge PR lookups of :mod:`vergil_tooling.lib.worktrees` (vergil-tooling#5951).

A worktree's PR is found by its branch name, which a forge loses once the head
branch is deleted (the forge then reports ``refs/pull/<N>/head``). The PR its
``.vergil/pr-workflow.json`` records as submitted is read by number instead.
The forge is :class:`ForgeFake`; every name lookup is faked, since it reads GitHub
or the trust layer's own reads.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.lib import forge_pr_flow, trust, trusted_authors, worktrees
from vergil_tooling.lib.forgejo.client import ForgejoClient
from vergil_tooling.lib.pr_workflow.local_transport import LocalFileTransport
from vergil_tooling.lib.pr_workflow.state import WorkflowState

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

SLUG = f"{OWNER}/{REPO}"
BRANCH = "feature/7-a"
HEAD_SHA = "a" * 40
AUTHORS = trusted_authors.TrustedAuthors(human=("human",), agents=("agent",))


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[ForgeFake]:
    """The fake forge, read through the machine's client, on a forge clone of :data:`SLUG`.

    The branch lookup finds no PR (the head branch is gone), and the trusted authors are fixed.
    """
    with ForgeFake() as forge:
        monkeypatch.setattr(forge_pr_flow, "forge_client", lambda: ForgejoClient(forge.origin, "t"))
        monkeypatch.setattr(trust, "on_forge", lambda: True)
        monkeypatch.setattr(worktrees, "_forge_slug", lambda: SLUG)
        monkeypatch.setattr(worktrees, "load_trusted_authors", lambda: AUTHORS)
        monkeypatch.setattr(worktrees, "branch_prs", lambda _branch, *, state: [])
        yield forge


def _record(path: Path, submitted: dict[str, object] | None) -> None:
    """Write *path*'s PR record, as submit does (*submitted* is its ``submitted`` block)."""
    path.mkdir(parents=True, exist_ok=True)
    state = WorkflowState(
        issue="7",
        branch=BRANCH,
        base="develop",
        status="ready",
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
        git={},
        submitted=submitted,
    )
    LocalFileTransport(path).write(state)


# -- recorded_pr_number ---------------------------------------------------------


def test_recorded_pr_number_of_a_worktree_with_no_record_is_none(tmp_path: Path) -> None:
    tmp_path.mkdir(exist_ok=True)
    assert worktrees.recorded_pr_number(tmp_path) is None


def test_recorded_pr_number_of_a_record_not_yet_submitted_is_none(tmp_path: Path) -> None:
    _record(tmp_path, submitted=None)
    assert worktrees.recorded_pr_number(tmp_path) is None


def test_recorded_pr_number_of_a_submitted_record_without_a_number_is_none(tmp_path: Path) -> None:
    _record(tmp_path, submitted={"pr_url": "http://forge/x/pulls/7"})
    assert worktrees.recorded_pr_number(tmp_path) is None


def test_recorded_pr_number_is_the_submitted_number(tmp_path: Path) -> None:
    _record(tmp_path, submitted={"pr_number": 7, "pr_url": "http://forge/x/pulls/7"})
    assert worktrees.recorded_pr_number(tmp_path) == 7


@pytest.mark.parametrize("number", ["7", True, 7.0], ids=["text", "bool", "float"])
def test_recorded_pr_number_refuses_a_number_that_is_not_one(
    tmp_path: Path, number: object
) -> None:
    _record(tmp_path, submitted={"pr_number": number})
    with pytest.raises(worktrees.BranchPRError, match="names no PR number"):
        worktrees.recorded_pr_number(tmp_path)


def test_recorded_pr_number_refuses_an_unreadable_record(tmp_path: Path) -> None:
    (tmp_path / ".vergil").mkdir()
    (tmp_path / ".vergil" / "pr-workflow.json").write_text("{not json")
    with pytest.raises(worktrees.BranchPRError, match="could not read the PR record") as exc:
        worktrees.recorded_pr_number(tmp_path)
    assert str(tmp_path) in str(exc.value)


# -- worktree_of_pr_number ------------------------------------------------------


def _list(monkeypatch: pytest.MonkeyPatch, *worktrees_: worktrees.Worktree) -> None:
    monkeypatch.setattr(worktrees, "list_worktrees", lambda _root: list(worktrees_))


def test_worktree_of_pr_number_is_the_worktree_that_recorded_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine, other = tmp_path / "a", tmp_path / "b"
    _record(mine, submitted={"pr_number": 7})
    _record(other, submitted={"pr_number": 8})
    _list(
        monkeypatch,
        worktrees.Worktree(path=other, branch="feature/8-b"),
        worktrees.Worktree(path=mine, branch=BRANCH),
    )
    found = worktrees.worktree_of_pr_number(7, tmp_path)
    assert found == worktrees.Worktree(path=mine, branch=BRANCH)


def test_worktree_of_pr_number_with_no_record_is_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record(tmp_path / "a", submitted=None)
    _list(monkeypatch, worktrees.Worktree(path=tmp_path / "a", branch=BRANCH))
    assert worktrees.worktree_of_pr_number(7, tmp_path) is None


def test_worktree_of_pr_number_refuses_two_worktrees_that_record_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record(tmp_path / "a", submitted={"pr_number": 7})
    _record(tmp_path / "b", submitted={"pr_number": 7})
    _list(
        monkeypatch,
        worktrees.Worktree(path=tmp_path / "a", branch=BRANCH),
        worktrees.Worktree(path=tmp_path / "b", branch="feature/7-other"),
    )
    with pytest.raises(worktrees.BranchPRError, match="more than one worktree records PR #7"):
        worktrees.worktree_of_pr_number(7, tmp_path)


# -- _resolve_pr_state on a forge -----------------------------------------------


def test_a_forge_pr_found_by_number_is_merged(fake: ForgeFake, tmp_path: Path) -> None:
    fake.add_pull(7, head="refs/pull/7/head", head_sha=HEAD_SHA, state="closed", merged=True)
    _record(tmp_path, submitted={"pr_number": 7})
    assert worktrees._resolve_pr_state(BRANCH, tmp_path) == (7, "MERGED", HEAD_SHA)


def test_a_forge_pr_found_by_number_closed_without_a_merge_is_closed(
    fake: ForgeFake, tmp_path: Path
) -> None:
    fake.add_pull(7, head="refs/pull/7/head", head_sha=HEAD_SHA, state="closed")
    _record(tmp_path, submitted={"pr_number": 7})
    assert worktrees._resolve_pr_state(BRANCH, tmp_path) == (7, "CLOSED", HEAD_SHA)


def test_a_forge_pr_found_by_number_that_is_open_has_no_head_sha(
    fake: ForgeFake, tmp_path: Path
) -> None:
    fake.add_pull(7, head=BRANCH, head_sha=HEAD_SHA)
    _record(tmp_path, submitted={"pr_number": 7})
    assert worktrees._resolve_pr_state(BRANCH, tmp_path) == (7, "OPEN", None)


def test_a_forge_pr_by_number_from_a_fork_is_not_counted(
    fake: ForgeFake, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_pull(7, head=BRANCH, head_sha=HEAD_SHA, same_repo=False, state="closed", merged=True)
    _record(tmp_path, submitted={"pr_number": 7})
    assert worktrees._resolve_pr_state(BRANCH, tmp_path) == (None, None, None)
    assert "not a same-repo PR with a trusted author; it is not counted" in capsys.readouterr().err


def test_a_forge_pr_by_number_from_an_untrusted_author_is_not_counted(
    fake: ForgeFake, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_pull(7, head=BRANCH, head_sha=HEAD_SHA, author="stranger", state="closed", merged=True)
    _record(tmp_path, submitted={"pr_number": 7})
    assert worktrees._resolve_pr_state(BRANCH, tmp_path) == (None, None, None)
    assert "is not a same-repo PR with a trusted author" in capsys.readouterr().err


def test_a_forge_pr_by_number_that_cannot_be_read_names_it(fake: ForgeFake, tmp_path: Path) -> None:
    _record(tmp_path, submitted={"pr_number": 99})
    with pytest.raises(worktrees.BranchPRError, match="could not read PR #99") as exc:
        worktrees._resolve_pr_state(BRANCH, tmp_path)
    assert str(tmp_path) in str(exc.value)
    assert isinstance(exc.value.__cause__, Exception)


def test_a_worktree_with_no_record_reads_no_forge_pr(fake: ForgeFake, tmp_path: Path) -> None:
    assert worktrees._resolve_pr_state(BRANCH, tmp_path) == (None, None, None)
    assert fake.calls() == []


def test_without_a_worktree_a_forge_branch_with_no_pr_reads_none(fake: ForgeFake) -> None:
    assert worktrees._resolve_pr_state(BRANCH) == (None, None, None)
    assert fake.calls() == []


def test_off_the_forge_a_worktree_record_is_never_read(
    fake: ForgeFake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(trust, "on_forge", lambda: False)
    _record(tmp_path, submitted={"pr_number": 7})
    assert worktrees._resolve_pr_state(BRANCH, tmp_path) == (None, None, None)
    assert fake.calls() == []


def test_a_name_that_finds_a_forge_pr_is_not_read_by_number(
    fake: ForgeFake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.add_pull(8, head=BRANCH, head_sha=HEAD_SHA, state="closed", merged=True)
    monkeypatch.setattr(worktrees, "branch_prs", lambda _branch, *, state: [_named_pr()])
    _record(tmp_path, submitted={"pr_number": 7})
    assert worktrees._resolve_pr_state(BRANCH, tmp_path) == (8, "OPEN", None)
    assert fake.calls() == []


def _named_pr() -> trust.PRRef:
    return trust.PRRef(
        number=8,
        url="http://forge/x/pulls/8",
        title="T",
        head=BRANCH,
        head_oid=HEAD_SHA,
        base="develop",
        state="OPEN",
        author_role=trust.Role.HUMAN,
        merge_oid=None,
    )
