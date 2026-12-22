"""Tests for vrg-reword's push to an open PR's branch on a forge clone (vergil-tooling#5983).

A reworded branch whose open PR into develop is on the forge is pushed through the one PR
path (:func:`pr_path.push_to_open_pr`), as ``vrg-submit-pr --push`` pushes it. These tests
drive :func:`vrg_reword._maybe_push` for real through :func:`pr_path.open_develop_pr_url`
and :func:`pr_path.push_to_open_pr`, against the fake forge (:class:`ForgeFake`). Only git,
the agent gates, the GitHub-only steps and reword's own ref reads (its remote and local
heads) are replaced. Nothing is pushed for real.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal
from unittest.mock import MagicMock

import pytest

from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.bin import vrg_reword
from vergil_tooling.lib import (
    agent_gates,
    coordinated_guard,
    finalize_watch,
    forge_access,
    forge_pr_flow,
    git,
    identity_mode,
    open_pr_push,
    pr_path,
    pr_provenance,
    trusted_authors,
)
from vergil_tooling.lib.forgejo import pulls as forge_pulls
from vergil_tooling.lib.forgejo.client import ForgejoClient, ForgejoError
from vergil_tooling.lib.release_groups import pr_check
from vergil_tooling.lib.release_lock import status as lock_status
from vergil_tooling.lib.release_lock import submit_guard

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

SLUG = f"{OWNER}/{REPO}"
BRANCH = "feature/7-a"
HEAD = "a" * 40
LEASE = "c" * 40
DEVELOP = "d" * 40
CLONE = Path("/forge-clone-under-test")
AUTHORS = trusted_authors.TrustedAuthors(human=("human",), agents=("agent",))
PR_NUMBER = 7
GITHUB_PR_URL = "https://github.com/owner/repo/pull/7"


def _forbid(name: str) -> Callable[..., object]:
    """A stand-in that fails the test: a forge push must not reach *name*."""

    def _raise(*_args: object, **_kwargs: object) -> object:
        msg = f"{name} was called on a forge push; a forge push must not reach it"
        raise AssertionError(msg)

    return _raise


def _gate_result(*, ok: bool = True, reasons: tuple[str, ...] = ()) -> SimpleNamespace:
    return SimpleNamespace(ok=ok, reasons=list(reasons))


def _pr_url(fake: ForgeFake, number: int = PR_NUMBER) -> str:
    return f"{fake.origin}{SLUG}/pulls/{number}"


def _pull(fake: ForgeFake, number: int = PR_NUMBER, **overrides: Any) -> None:
    """Add open PR *number* on :data:`BRANCH`, by a human, linking task 7.

    *overrides* replace fields.
    """
    fields: dict[str, Any] = {"head": BRANCH, "body": "Closes #7", "author": "human"}
    fields.update(overrides)
    fake.add_pull(number, **fields)


@pytest.fixture
def pushes(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Every ``git`` push, recorded instead of run."""
    run = MagicMock()
    monkeypatch.setattr(git, "run", run)
    return run


@pytest.fixture
def gates(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """The agent gates, passing unless a test sets otherwise."""
    evaluate = MagicMock(return_value=_gate_result())
    monkeypatch.setattr(agent_gates, "evaluate", evaluate)
    return evaluate


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Every ``git`` read the push makes, answered with develop's SHA for ``rev-parse``."""
    read = MagicMock(side_effect=lambda *args, **_kwargs: DEVELOP if "rev-parse" in args else "")
    monkeypatch.setattr(git, "read_output", read)
    return read


@pytest.fixture
def heads(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reword's own ref reads: origin's head (the lease) and the reworded local head."""
    refs = {f"refs/remotes/origin/{BRANCH}": LEASE, f"refs/heads/{BRANCH}": HEAD}
    monkeypatch.setattr(vrg_reword, "_rev_parse", lambda ref: refs.get(ref))


@pytest.fixture
def forge(
    monkeypatch: pytest.MonkeyPatch,
    pushes: MagicMock,
    gates: MagicMock,
    reads: MagicMock,
    heads: None,
) -> Iterator[ForgeFake]:
    """This clone is a forge clone on the fake forge, reworking PR 7's branch.

    The open PR is read from the forge by the real branch lookup. The trusted authors are
    fixed, no agent signal is set, and the whole-group rule passes. Every GitHub step is
    forbidden.
    """
    del pushes, gates, reads, heads  # the fixtures patch git, the gates and reword's reads
    with ForgeFake() as fake:
        origin = fake.origin
        monkeypatch.setattr(forge_pr_flow, "forge_client", lambda: ForgejoClient(origin, "t"))
        monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: origin)
        monkeypatch.setattr(forge_pr_flow, "on_forge", lambda: True)
        monkeypatch.setattr(pr_path, "_here", lambda: (CLONE, SLUG))
        monkeypatch.setattr(pr_path, "load_trusted_authors", lambda: AUTHORS)
        monkeypatch.setattr(identity_mode, "any_agent_signal", lambda: False)
        monkeypatch.setattr(pr_path, "_fetch_develop", MagicMock())
        monkeypatch.setattr(pr_check, "check_whole_groups", MagicMock())
        for name in ("_read", "_violations", "_whole_group_refusal", "_coordinated_refusal"):
            monkeypatch.setattr(pr_path, name, _forbid(f"pr_path.{name}"))
        monkeypatch.setattr(pr_path, "describe_state", _forbid("pr_path.describe_state"))
        # A forge has no release lock: the GitHub lock check is never made on a forge push.
        monkeypatch.setattr(
            open_pr_push, "check_release_lock", _forbid("open_pr_push.check_release_lock")
        )
        monkeypatch.setattr(lock_status, "origin_repo", _forbid("lock_status.origin_repo"))
        monkeypatch.setattr(submit_guard, "clear", _forbid("submit_guard.clear"))
        monkeypatch.setattr(
            finalize_watch, "gates_before_push", _forbid("finalize_watch.gates_before_push")
        )
        monkeypatch.setattr(pr_provenance, "check_pr", _forbid("pr_provenance.check_pr"))
        monkeypatch.setattr(coordinated_guard, "check", _forbid("coordinated_guard.check"))
        monkeypatch.setattr(
            pr_check, "check_pr_whole_groups", _forbid("pr_check.check_pr_whole_groups")
        )
        yield fake


# -- the push ------------------------------------------------------------------


def test_a_reword_pushes_to_an_open_forge_pr_with_the_lease_and_the_forge_wording(
    forge: ForgeFake, pushes: MagicMock, gates: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    _pull(forge)
    assert vrg_reword._maybe_push(BRANCH, no_push=False) == 0
    pushes.assert_called_once_with(
        "push", f"--force-with-lease={BRANCH}:{LEASE}", "origin", f"{HEAD}:refs/heads/{BRANCH}"
    )
    gates.assert_not_called()
    out = capsys.readouterr().out
    assert out.endswith(
        f"pushed {HEAD[:12]} to {BRANCH} ({_pr_url(forge)}); the PR is now open; there is no "
        "auto-merge on the forge, so it waits for the human's merge.\n"
    )
    assert "auto-merge stays on" not in out


def test_an_agent_reword_is_gated_at_the_new_head_before_it_is_pushed(
    forge: ForgeFake,
    pushes: MagicMock,
    gates: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _pull(forge)
    monkeypatch.setattr(identity_mode, "any_agent_signal", lambda: True)
    assert vrg_reword._maybe_push(BRANCH, no_push=False) == 0
    gates.assert_called_once_with(
        CLONE,
        base=DEVELOP,
        head=HEAD,
        issue_refs=[f"{SLUG}#7"],
        authors=AUTHORS,
    )
    pushes.assert_called_once_with(
        "push", f"--force-with-lease={BRANCH}:{LEASE}", "origin", f"{HEAD}:refs/heads/{BRANCH}"
    )


def test_a_reword_of_an_agent_pr_is_gated_even_when_a_human_reworks_it(
    forge: ForgeFake, pushes: MagicMock, gates: MagicMock
) -> None:
    _pull(forge, author="agent")
    assert vrg_reword._maybe_push(BRANCH, no_push=False) == 0
    gates.assert_called_once()
    pushes.assert_called_once()


# -- refusals ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"author": "stranger"}, "has no trusted forge role (untrusted)"),
        ({"author": "Ghost"}, "has no trusted forge role (deleted)"),
        ({"same_repo": False}, "it is from a fork, not this repo"),
    ],
    ids=["untrusted", "deleted", "fork"],
)
def test_a_reword_to_a_pr_the_forge_path_does_not_accept_is_refused_and_nothing_pushed(
    forge: ForgeFake,
    pushes: MagicMock,
    gates: MagicMock,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, Any],
    reason: str,
) -> None:
    _pull(forge, **overrides)
    assert vrg_reword._maybe_push(BRANCH, no_push=False) == 1
    err = capsys.readouterr().err
    assert f"{BRANCH} was not pushed: the one PR path refused it ({_pr_url(forge)})" in err
    assert "the one PR path does not accept it: " in err
    assert reason in err
    assert "origin is unchanged" in err
    pushes.assert_not_called()
    gates.assert_not_called()


def test_a_gate_refusal_refuses_the_reworded_head_and_nothing_is_pushed(
    forge: ForgeFake,
    pushes: MagicMock,
    gates: MagicMock,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _pull(forge)
    monkeypatch.setattr(identity_mode, "any_agent_signal", lambda: True)
    gates.return_value = _gate_result(ok=False, reasons=("no merge-review record",))
    assert vrg_reword._maybe_push(BRANCH, no_push=False) == 1
    err = capsys.readouterr().err
    assert (
        f"the gates refused the head {HEAD[:12]}: no merge-review record; it was not pushed"
    ) in err
    assert f"{BRANCH} was not pushed" in err
    pushes.assert_not_called()


@pytest.mark.parametrize(
    ("overrides", "status"),
    [
        ({"state": "closed"}, "closed"),
        ({"state": "closed", "merged": True, "merge_sha": "f" * 40}, "merged"),
    ],
    ids=["closed", "merged"],
)
def test_a_reword_to_a_forge_pr_that_is_not_open_is_refused_and_nothing_pushed(
    forge: ForgeFake,
    pushes: MagicMock,
    gates: MagicMock,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, Any],
    status: str,
) -> None:
    """A PR that is closed or merged is judged by its state, as ``vrg-submit-pr --push`` judges it.

    The reword is refused, not plain-pushed: the branch's PR into develop is still on the forge.
    """
    _pull(forge, **overrides)
    assert vrg_reword._maybe_push(BRANCH, no_push=False) == 1
    err = capsys.readouterr().err
    assert f"{BRANCH} was not pushed: the one PR path refused it ({_pr_url(forge)})" in err
    assert f"the one PR path does not accept it: it is {status}, not open" in err
    assert "origin is unchanged" in err
    pushes.assert_not_called()
    gates.assert_not_called()


def test_a_closed_forge_pr_with_an_open_pr_beside_it_pushes_through_the_open_one(
    forge: ForgeFake,
    pushes: MagicMock,
    gates: MagicMock,
) -> None:
    """A branch with a closed PR and an open PR into develop is judged by the open PR."""
    _pull(forge, number=6, state="closed")
    _pull(forge)
    assert vrg_reword._maybe_push(BRANCH, no_push=False) == 0
    pushes.assert_called_once_with(
        "push", f"--force-with-lease={BRANCH}:{LEASE}", "origin", f"{HEAD}:refs/heads/{BRANCH}"
    )
    gates.assert_not_called()


def test_two_open_forge_prs_on_the_branch_refuse_the_push_and_nothing_is_pushed(
    forge: ForgeFake,
    pushes: MagicMock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _pull(forge)
    _pull(forge, number=8)
    assert vrg_reword._maybe_push(BRANCH, no_push=False) == 1
    err = capsys.readouterr().err
    assert "whether it has an open PR into develop could not be told" in err
    assert f"{BRANCH} has 2 open PRs into develop (#7, #8)" in err
    assert f"{BRANCH} was not pushed" in err
    pushes.assert_not_called()


def test_a_failed_read_of_the_closed_prs_refuses_the_push_and_nothing_is_pushed(
    forge: ForgeFake,
    pushes: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """With no open PR, the closed PRs are read too; a failed read fails closed, nothing pushed."""
    _pull(forge, state="closed")
    real_pulls_for_branch = forge_pulls.pulls_for_branch

    def read(
        client: ForgejoClient, repo: str, branch: str, *, state: Literal["open", "all"]
    ) -> list[forge_pulls.Pull]:
        if state == "all":
            raise ForgejoError(500, "GET", f"/repos/{repo}/pulls", "forge down")
        return real_pulls_for_branch(client, repo, branch, state=state)

    monkeypatch.setattr(forge_pulls, "pulls_for_branch", read)
    assert vrg_reword._maybe_push(BRANCH, no_push=False) == 1
    err = capsys.readouterr().err
    assert "whether it has an open PR into develop could not be told" in err
    assert "reading the PRs on feature/7-a failed" in err
    assert f"{BRANCH} was not pushed" in err
    pushes.assert_not_called()


def test_a_forge_read_that_fails_refuses_the_push_and_nothing_is_pushed(
    forge: ForgeFake,
    pushes: MagicMock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _pull(forge)
    forge.force("GET", f"/api/v1/repos/{SLUG}/pulls", 500, {"message": "forge down"})
    assert vrg_reword._maybe_push(BRANCH, no_push=False) == 1
    err = capsys.readouterr().err
    assert "whether it has an open PR into develop could not be told" in err
    assert "reading the open PRs on feature/7-a failed" in err
    assert f"{BRANCH} was not pushed" in err
    pushes.assert_not_called()


# -- a GitHub clone is checked for its release lock and reports the PR it reads --


def test_a_github_clone_success_reads_the_pr_state_after_the_push(
    heads: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(forge_pr_flow, "on_forge", lambda: False)
    monkeypatch.setattr(pr_path, "open_develop_pr_url", lambda _branch, **_kwargs: GITHUB_PR_URL)
    monkeypatch.setattr(lock_status, "origin_repo", lambda: "owner/repo")
    monkeypatch.setattr(submit_guard, "clear", MagicMock(return_value=False))
    monkeypatch.setattr(pr_path, "describe_state", lambda _url: "open, auto-merge on (SQUASH)")
    monkeypatch.setattr(
        pr_path,
        "push_to_open_pr",
        lambda _branch, *, head, lease: pr_path.PushResult(
            pushed=True, pr_url=GITHUB_PR_URL, detail=f"pushed {head[:12]} to {BRANCH}"
        ),
    )
    assert vrg_reword._maybe_push(BRANCH, no_push=False) == 0
    assert capsys.readouterr().out == (
        f"Updating origin/{BRANCH} ({GITHUB_PR_URL}) through the one PR path, with its lease...\n"
        f"pushed {HEAD[:12]} to {BRANCH} ({GITHUB_PR_URL}); the PR is now open, auto-merge on "
        "(SQUASH).\n"
    )
