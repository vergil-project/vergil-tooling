"""Tests for the forge branch of the one PR path's push mode (vergil-tooling#5977).

On a forge clone :func:`pr_path.push_to_open_pr` reads the open PR from the fake forge
(:class:`ForgeFake`) and judges it there: the forge's acceptance rule, the whole-group
rule over the body's task refs, the agent gates at the new head when an agent is
involved, and the design-source guard. Then it pushes, as on GitHub. Every GitHub read
or GitHub-only step is replaced by a function that fails the test when a forge push
reaches it, and ``git`` is replaced so no test pushes anything.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest

from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.lib import (
    agent_gates,
    coordinated_guard,
    design_guard,
    finalize_watch,
    forge_access,
    forge_pr_flow,
    git,
    identity_mode,
    pr_path,
    pr_provenance,
    trust,
    trusted_authors,
)
from vergil_tooling.lib.forgejo.client import ForgejoClient
from vergil_tooling.lib.pr_workflow import batch_rules
from vergil_tooling.lib.release_groups import pr_check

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


def _forbid(name: str) -> Callable[..., object]:
    """A stand-in that fails the test: a forge push must not reach *name*."""

    def _raise(*_args: object, **_kwargs: object) -> object:
        msg = f"{name} was called on a forge push; a forge push must not reach it"
        raise AssertionError(msg)

    return _raise


def _gate_result(*, ok: bool = True, reasons: tuple[str, ...] = ()) -> SimpleNamespace:
    return SimpleNamespace(ok=ok, reasons=list(reasons))


def _found(fake: ForgeFake) -> trust.PRRef:
    """The branch's one open PR into develop, as the branch lookup reports it."""
    return trust.PRRef(
        number=PR_NUMBER,
        url=_pr_url(fake),
        title="T",
        head=BRANCH,
        head_oid=HEAD,
        base="develop",
        author_role=trust.Role.HUMAN,
        state="OPEN",
    )


def _pr_url(fake: ForgeFake, number: int = PR_NUMBER) -> str:
    return f"{fake.origin}{SLUG}/pulls/{number}"


def _pull(fake: ForgeFake, **overrides: Any) -> None:
    """Add open PR 7 of :data:`BRANCH`, by a human, linking task 7; *overrides* replace fields."""
    fields: dict[str, Any] = {"head": BRANCH, "body": "Closes #7", "author": "human"}
    fields.update(overrides)
    fake.add_pull(PR_NUMBER, **fields)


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
def reads(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """Every ``git`` read the forge push makes, recorded; ``rev-parse`` answers develop's SHA."""
    calls: list[tuple[Any, ...]] = []

    def read_output(*args: str, **_kwargs: object) -> str:
        calls.append(args)
        return DEVELOP if "rev-parse" in args else ""

    monkeypatch.setattr(git, "read_output", read_output)
    return calls


@pytest.fixture
def forge(
    monkeypatch: pytest.MonkeyPatch, pushes: MagicMock, gates: MagicMock, reads: list[Any]
) -> Iterator[ForgeFake]:
    """This clone is a forge clone on the fake forge, pushing PR 7's branch.

    The trusted authors are fixed, no agent signal is set, the open PR is the one
    :func:`_found` names, and the whole-group rule passes. Every GitHub step is forbidden.
    """
    del pushes, gates, reads  # the fixtures patch git and the gates; the tests read them
    with ForgeFake() as fake:
        origin = fake.origin
        monkeypatch.setattr(forge_pr_flow, "forge_client", lambda: ForgejoClient(origin, "t"))
        monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: origin)
        monkeypatch.setattr(forge_pr_flow, "on_forge", lambda: True)
        monkeypatch.setattr(pr_path, "_here", lambda: (CLONE, SLUG))
        monkeypatch.setattr(pr_path, "load_trusted_authors", lambda: AUTHORS)
        monkeypatch.setattr(identity_mode, "any_agent_signal", lambda: False)
        monkeypatch.setattr(pr_path, "_open_develop_pr", lambda _repo, _branch: _found(fake))
        monkeypatch.setattr(pr_path, "_fetch_develop", MagicMock())
        monkeypatch.setattr(pr_check, "check_whole_groups", MagicMock())
        for name in ("_read", "_violations", "_whole_group_refusal", "_coordinated_refusal"):
            monkeypatch.setattr(pr_path, name, _forbid(f"pr_path.{name}"))
        monkeypatch.setattr(pr_path, "describe_state", _forbid("pr_path.describe_state"))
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


def test_a_human_pushes_a_fix_to_a_human_pr_plainly_and_skips_the_gates(
    forge: ForgeFake, pushes: MagicMock, gates: MagicMock
) -> None:
    _pull(forge)
    result = pr_path.push_to_open_pr(BRANCH, head=HEAD, lease=None)
    assert result == pr_path.PushResult(
        pushed=True, pr_url=_pr_url(forge), detail=f"pushed {HEAD[:12]} to {BRANCH}"
    )
    pushes.assert_called_once_with("push", "origin", f"{HEAD}:refs/heads/{BRANCH}")
    gates.assert_not_called()


def test_a_rebased_head_is_pushed_under_the_lease(
    forge: ForgeFake, pushes: MagicMock, gates: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pull(forge)
    monkeypatch.setattr(identity_mode, "any_agent_signal", lambda: True)
    result = pr_path.push_to_open_pr(BRANCH, head=HEAD, lease=LEASE)
    assert result.pushed
    pushes.assert_called_once_with(
        "push", f"--force-with-lease={BRANCH}:{LEASE}", "origin", f"{HEAD}:refs/heads/{BRANCH}"
    )


def test_an_agent_push_is_gated_at_the_new_head_with_develop_fetched(
    forge: ForgeFake, pushes: MagicMock, gates: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pull(forge)
    monkeypatch.setattr(identity_mode, "any_agent_signal", lambda: True)
    assert pr_path.push_to_open_pr(BRANCH, head=HEAD, lease=None).pushed
    gates.assert_called_once_with(
        CLONE,
        base=DEVELOP,
        head=HEAD,
        issue_refs=[f"{SLUG}#7"],
        authors=AUTHORS,
    )
    pushes.assert_called_once()


def test_a_fix_to_an_agent_pr_is_gated_even_when_a_human_pushes(
    forge: ForgeFake, pushes: MagicMock, gates: MagicMock
) -> None:
    _pull(forge, author="agent")
    assert pr_path.push_to_open_pr(BRANCH, head=HEAD, lease=None).pushed
    gates.assert_called_once()
    pushes.assert_called_once()


def test_the_gates_fetch_only_develop_and_read_the_head_locally(
    forge: ForgeFake, pushes: MagicMock, gates: MagicMock, reads: list[Any]
) -> None:
    _pull(forge, author="agent")
    assert pr_path.push_to_open_pr(BRANCH, head=HEAD, lease=None).pushed
    assert reads == [
        (
            "-C",
            str(CLONE),
            "fetch",
            "--no-write-fetch-head",
            "origin",
            "+refs/heads/develop:refs/remotes/origin/develop",
        ),
        ("-C", str(CLONE), "cat-file", "-e", f"{HEAD}^{{commit}}"),
        ("-C", str(CLONE), "rev-parse", "--verify", "refs/remotes/origin/develop^{commit}"),
    ]


def test_a_failed_develop_fetch_refuses_nothing_and_raises_naming_the_pr(
    forge: ForgeFake,
    pushes: MagicMock,
    gates: MagicMock,
    reads: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _pull(forge, author="agent")

    def failing(*args: str, **_kwargs: object) -> str:
        if "fetch" in args:
            raise subprocess.CalledProcessError(1, "git fetch")
        return DEVELOP

    monkeypatch.setattr(git, "read_output", failing)
    with pytest.raises(pr_path.PRPathError, match="the gates could not be checked") as exc:
        pr_path.push_to_open_pr(BRANCH, head=HEAD, lease=None)
    assert _pr_url(forge) in str(exc.value)
    assert isinstance(exc.value.__cause__, subprocess.CalledProcessError)
    pushes.assert_not_called()


# -- refusals ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"state": "closed"}, "it is closed, not open"),
        ({"base": "main"}, "its base is main, not develop"),
        ({"same_repo": False}, "it is from a fork, not this repo"),
        (
            {"head": "refs/pull/7/head"},
            f"its head branch is refs/pull/7/head, not {BRANCH}",
        ),
        ({"author": "stranger"}, "has no trusted forge role (untrusted)"),
        ({"author": "Ghost"}, "has no trusted forge role (deleted)"),
    ],
    ids=["closed", "base", "fork", "head-ref", "untrusted", "deleted"],
)
def test_a_pr_the_forge_path_does_not_accept_is_refused_and_nothing_pushed(
    forge: ForgeFake,
    pushes: MagicMock,
    gates: MagicMock,
    overrides: dict[str, Any],
    reason: str,
) -> None:
    _pull(forge, **overrides)
    result = pr_path.push_to_open_pr(BRANCH, head=HEAD, lease=None)
    assert not result.pushed
    assert result.pr_url == _pr_url(forge)
    assert reason in result.detail
    assert result.detail.startswith("the one PR path does not accept it: ")
    pushes.assert_not_called()
    gates.assert_not_called()


def test_a_pr_the_forge_cannot_be_read_raises_naming_it(
    forge: ForgeFake, pushes: MagicMock
) -> None:
    _pull(forge)
    forge.force("GET", f"/api/v1/repos/{SLUG}/pulls/{PR_NUMBER}", 500, {"message": "forge down"})
    with pytest.raises(pr_path.PRPathError, match="reading the PR failed") as exc:
        pr_path.push_to_open_pr(BRANCH, head=HEAD, lease=None)
    assert _pr_url(forge) in str(exc.value)
    pushes.assert_not_called()


def test_a_whole_group_breach_refuses_the_push(
    forge: ForgeFake, pushes: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pull(forge)
    monkeypatch.setattr(
        pr_check,
        "check_whole_groups",
        MagicMock(side_effect=batch_rules.BatchRuleError("whole-group", "epic E misses #8")),
    )
    result = pr_path.push_to_open_pr(BRANCH, head=HEAD, lease=None)
    assert not result.pushed
    assert result.detail == ("the whole-group rule refuses it: epic E misses #8; it was not pushed")
    pushes.assert_not_called()


def test_a_whole_group_rule_that_cannot_read_raises(
    forge: ForgeFake, pushes: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pull(forge)
    monkeypatch.setattr(
        pr_check,
        "check_whole_groups",
        MagicMock(side_effect=trust.TrustReadError("check", "group records are malformed")),
    )
    with pytest.raises(pr_path.PRPathError, match="the whole-group rule cannot judge it") as exc:
        pr_path.push_to_open_pr(BRANCH, head=HEAD, lease=None)
    assert _pr_url(forge) in str(exc.value)
    pushes.assert_not_called()


def test_task_refs_that_cannot_be_parsed_raise_naming_the_pr(
    forge: ForgeFake, pushes: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pull(forge)
    monkeypatch.setattr(
        forge_pr_flow, "push_task_refs", MagicMock(side_effect=ValueError("bad ref"))
    )
    with pytest.raises(pr_path.PRPathError, match="its task references cannot be read"):
        pr_path.push_to_open_pr(BRANCH, head=HEAD, lease=None)
    pushes.assert_not_called()


def test_a_gate_refusal_refuses_the_head(
    forge: ForgeFake, pushes: MagicMock, gates: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pull(forge)
    monkeypatch.setattr(identity_mode, "any_agent_signal", lambda: True)
    gates.return_value = _gate_result(ok=False, reasons=("no merge-review record",))
    result = pr_path.push_to_open_pr(BRANCH, head=HEAD, lease=None)
    assert not result.pushed
    assert result.detail == (
        f"the gates refused the head {HEAD[:12]}: no merge-review record; it was not pushed"
    )
    pushes.assert_not_called()


def test_a_gate_that_cannot_judge_raises_naming_the_pr(
    forge: ForgeFake, pushes: MagicMock, gates: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pull(forge)
    monkeypatch.setattr(identity_mode, "any_agent_signal", lambda: True)
    gates.side_effect = subprocess.CalledProcessError(128, "git log")
    with pytest.raises(pr_path.PRPathError, match="the gates could not be checked") as exc:
        pr_path.push_to_open_pr(BRANCH, head=HEAD, lease=None)
    assert _pr_url(forge) in str(exc.value)
    pushes.assert_not_called()


def test_a_design_source_refusal_refuses_the_head(
    forge: ForgeFake, pushes: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pull(forge, body="Closes #7")
    monkeypatch.setattr(pr_path, "is_design_home", lambda _repo: True)
    monkeypatch.setattr(pr_path, "design_guard_applies", lambda *_args: True)
    change = design_guard.Change(
        op="modify",
        path="epics/x.md",
        old_path=None,
        base_blob="b" * 40,
        head_blob="c" * 40,
        evolution_only=False,
    )
    result_of_check = design_guard.GuardResult(
        violations=[change], command="vrg-design-approval --base o --head h"
    )
    monkeypatch.setattr(design_guard, "check", lambda *_args, **_kwargs: result_of_check)
    result = pr_path.push_to_open_pr(BRANCH, head=HEAD, lease=None)
    assert not result.pushed
    assert "the design-source guard refuses it: modify epics/x.md" in result.detail
    assert result.detail.endswith("; it was not pushed")
    pushes.assert_not_called()


def test_a_failed_push_raises_naming_the_pr(forge: ForgeFake, pushes: MagicMock) -> None:
    _pull(forge)
    pushes.side_effect = subprocess.CalledProcessError(1, "git push")
    with pytest.raises(pr_path.PRPathError, match="pushing aaaaaaaaaaaa to feature/7-a failed"):
        pr_path.push_to_open_pr(BRANCH, head=HEAD, lease=None)


# -- the forge's own read of the fetch -----------------------------------------


def test_gates_required_follows_the_pusher_and_the_author(forge: ForgeFake) -> None:
    _pull(forge)
    human_pull = forge_pr_flow.read_pull(_pr_url(forge))[1]
    assert not forge_pr_flow.gates_required(human_pull, pusher_is_agent=False, authors=AUTHORS)
    assert forge_pr_flow.gates_required(human_pull, pusher_is_agent=True, authors=AUTHORS)
    _pull(forge, author="agent")
    agent_pull = forge_pr_flow.read_pull(_pr_url(forge))[1]
    assert forge_pr_flow.gates_required(agent_pull, pusher_is_agent=False, authors=AUTHORS)
