"""Tests for the forge branch of vrg-submit-pr (spec 7.11 G5, vergil-tooling#5951).

A forge clone opens its PR on the fake forge (:class:`ForgeFake`), runs the same
gates and provenance check, and turns no auto-merge on. Every GitHub read or
GitHub-only step is replaced by a function that fails the test if a forge clone
calls it: the release lock, ``gh``, ``pr_path.arm``, the GitHub provenance check
and the coordinated-release guard.
"""

from __future__ import annotations

import subprocess
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest

from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.bin import vrg_submit_pr as submit
from vergil_tooling.bin.vrg_submit_pr import (
    EXIT_NOT_ALL_MERGED,
    SubmitSummary,
    _check_coordinated,
    _check_provenance,
    _closed_unmerged_ways_on,
    _create_or_adopt,
    _finish,
    _held_back,
    _push_state,
    _reject_if_cross_repo,
    _run,
    _run_push_mode,
    _Submission,
    _SubmitFailedError,
    _SubmitRun,
    parse_args,
)
from vergil_tooling.lib import (
    coordinated_guard,
    forge_access,
    forge_epics,
    forge_pr_flow,
    git,
    github,
    open_pr_push,
    pr_path,
    pr_provenance,
    progress,
    trust,
    trusted_authors,
)
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoClient, ForgejoError
from vergil_tooling.lib.pr_workflow import freeze
from vergil_tooling.lib.release_lock import status as lock_status
from vergil_tooling.lib.release_lock import submit_guard

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

SLUG = f"{OWNER}/{REPO}"
BRANCH = "feature/7-a"
SHA = "a" * 40
CREATE_PATH = f"/api/v1/repos/{SLUG}/pulls"
CONFLICT = {"message": "pull request already exists"}
HUMAN = "human"
AGENT = "agent"


def _forbid(name: str) -> Callable[..., object]:
    """A stand-in that fails the test: a forge clone must not reach *name*."""

    def _raise(*_args: object, **_kwargs: object) -> object:
        msg = f"{name} was called on a forge clone; a forge clone must not reach it"
        raise AssertionError(msg)

    return _raise


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[ForgeFake]:
    """This clone is a forge clone on the fake forge, whose origin is the fake's own URL.

    Every GitHub read or GitHub-only step is forbidden; a test that needs one re-patches it.
    The trusted authors are a fixed set, so no test reads the machine's configuration.
    """
    with ForgeFake() as forge:
        origin = forge.origin
        monkeypatch.setattr(forge_pr_flow, "forge_client", lambda: ForgejoClient(origin, "t"))
        monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: origin)
        monkeypatch.setattr(forge_pr_flow, "on_forge", lambda: True)
        monkeypatch.setattr(git, "remote_url", lambda remote="origin": f"{origin}{SLUG}.git")
        monkeypatch.setattr(
            submit, "load_trusted_authors", lambda: _authors(human=(HUMAN,), agents=(AGENT,))
        )
        monkeypatch.setattr(submit, "_run_gates", MagicMock())
        monkeypatch.setattr(submit, "_require_origin_head", MagicMock())
        monkeypatch.setattr(submit, "_recheck_batch", MagicMock())
        for name in ("_lock_gate", "_run_push_mode", "_run_relay", "_run_cli_mode"):
            monkeypatch.setattr(submit, name, _forbid(name))
        for name in ("_run_template_mode", "_chain_finalize", "_arm"):
            monkeypatch.setattr(submit, name, _forbid(name))
        monkeypatch.setattr(github, "current_repo", _forbid("github.current_repo"))
        monkeypatch.setattr(github, "create_pr", _forbid("github.create_pr"))
        monkeypatch.setattr(pr_path, "arm", _forbid("pr_path.arm"))
        monkeypatch.setattr(pr_path, "describe_state", _forbid("pr_path.describe_state"))
        monkeypatch.setattr(pr_provenance, "check_pr", _forbid("pr_provenance.check_pr"))
        monkeypatch.setattr(coordinated_guard, "check", _forbid("coordinated_guard.check"))
        monkeypatch.setattr(lock_status, "origin_repo", _forbid("lock_status.origin_repo"))
        monkeypatch.setattr(submit_guard, "clear", _forbid("submit_guard.clear"))
        yield forge


def _authors(*, human: tuple[str, ...], agents: tuple[str, ...]) -> trusted_authors.TrustedAuthors:
    return trusted_authors.TrustedAuthors(human=human, agents=agents)


def _pr_url(fake: ForgeFake, number: int) -> str:
    return f"{fake.origin}{SLUG}/pulls/{number}"


def _submission(**overrides: Any) -> _Submission:
    fields: dict[str, Any] = {
        "branch": BRANCH,
        "base": "develop",
        "title": "T",
        "pr_body": "the body",
        "issue_refs": ["#7"],
        "links": [("Closes", "#7")],
        "expected_head": SHA,
        "push": False,
        "record_in": None,
    }
    fields.update(overrides)
    return _Submission(**fields)


# -- _run: the refusals and the lock gate ---------------------------------------


@pytest.mark.parametrize(
    ("argv", "reason"),
    [
        (["--release"], "releases are the human's on a forge"),
        (["feature/7-a"], "a relay ref is not supported on a forge origin yet"),
        (["--push", "feature/7-a"], "a relay ref is not supported on a forge origin yet"),
    ],
    ids=["release", "branch-argument", "push-with-branch-argument"],
)
def test_forge_refuses_release_and_relay_before_anything(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str], argv: list[str], reason: str
) -> None:
    assert _run(parse_args(argv)) == 1
    err = capsys.readouterr().err
    assert reason in err
    assert "Nothing was pushed or opened" in err
    assert fake.calls() == []


@pytest.mark.parametrize(
    "argv", [["--push"], ["--push", "--force-with-lease"]], ids=["push", "lease"]
)
def test_forge_push_mode_is_not_refused_and_skips_the_release_lock(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    push_mode = MagicMock(return_value=0)
    monkeypatch.setattr(submit, "_run_push_mode", push_mode)
    args = parse_args(argv)
    assert _run(args) == 0
    push_mode.assert_called_once_with(args, waited=False)


def _run_forge_push(
    monkeypatch: pytest.MonkeyPatch, *, detail: str, pr_url: str, pushed: bool = True
) -> None:
    """Run the real push mode on a forge clone whose one PR path call returns *pushed*/*detail*."""
    monkeypatch.setattr(submit, "_run_push_mode", _run_push_mode)
    monkeypatch.setattr(git, "read_output", lambda *args, **_kw: _rev_parse(args))
    monkeypatch.setattr(git, "current_branch", lambda: BRANCH)
    monkeypatch.setattr(
        freeze,
        "check_worktree",
        lambda _root, *, action: SimpleNamespace(read_error=None, frozen=False, message=""),
    )
    result = pr_path.PushResult(pushed=pushed, pr_url=pr_url, detail=detail)
    monkeypatch.setattr(pr_path, "push_to_open_pr", MagicMock(return_value=result))


def _rev_parse(args: tuple[str, ...]) -> str:
    if args == ("rev-parse", "--show-toplevel"):
        return "/forge-worktree"
    return SHA


def test_forge_push_reports_the_pr_waits_for_the_human_merge(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.add_pull(7, head=BRANCH)
    url = _pr_url(fake, 7)
    _run_forge_push(monkeypatch, detail=f"pushed {SHA[:12]} to {BRANCH}", pr_url=url)
    assert _run(parse_args(["--push"])) == 0
    out = capsys.readouterr().out
    assert f"pushed {SHA[:12]} to {BRANCH} ({url}); the PR is now open; " in out
    assert "there is no auto-merge on the forge, so it waits for the human's merge." in out
    assert fake.calls("POST") == []


def test_forge_push_refusal_exits_1_and_names_the_forge_pr(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    url = _pr_url(fake, 7)
    _run_forge_push(
        monkeypatch,
        detail="the one PR path does not accept it: it is closed, not open",
        pr_url=url,
        pushed=False,
    )
    assert _run(parse_args(["--push"])) == 1
    assert f"refused ({url}): the one PR path does not accept it" in capsys.readouterr().err


# -- _push_state on a forge -------------------------------------------------------


def test_push_state_reads_the_forge_and_names_the_human_merge(fake: ForgeFake) -> None:
    fake.add_pull(7, head=BRANCH)
    assert _push_state(_pr_url(fake, 7)) == (
        "open; there is no auto-merge on the forge, so it waits for the human's merge"
    )


def test_push_state_names_a_forge_read_that_fails_on_stderr(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_pull(7, head=BRANCH)
    fake.force("GET", f"{CREATE_PATH}/7", 500, {"message": "SECRET ISSUE TEXT"})
    url = _pr_url(fake, 7)
    state = _push_state(url)
    err = capsys.readouterr().err
    unread = f"the state of {url} could not be read from the forge after the push"
    assert err == (
        f"vrg-submit-pr --push: {unread}: ForgejoError: GET /repos/{SLUG}/pulls/7 (HTTP 500); "
        "the forge's message is not shown, as it can carry response content\n"
    )
    assert state == (
        "not read (see the error above); there is no auto-merge on the forge, so it waits "
        "for the human's merge"
    )
    assert "unknown" not in state
    assert "SECRET ISSUE TEXT" not in err


def test_push_state_failure_shows_no_response_body_or_token(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "TOKEN-SENTINEL-4f9e"
    origin = fake.origin
    monkeypatch.setattr(forge_pr_flow, "forge_client", lambda: ForgejoClient(origin, token))
    fake.add_pull(7, head=BRANCH)
    fake.force("GET", f"{CREATE_PATH}/7", 502, b"<html>comment text with a secret</html>")
    _push_state(_pr_url(fake, 7))
    err = capsys.readouterr().err
    assert "ForgejoError: GET /repos/" in err
    assert "HTTP 502" in err
    assert "comment text" not in err
    assert "<html>" not in err
    assert token not in err


@pytest.mark.parametrize(
    ("exc", "shown"),
    [
        (
            ForgejoError(0, "GET", f"/repos/{SLUG}/pulls/7", "request failed: refused"),
            f"ForgejoError: GET /repos/{SLUG}/pulls/7 (no HTTP response); the forge's message "
            "is not shown, as it can carry response content",
        ),
        (
            ForgejoError(404, "GET", f"/repos/{SLUG}/pulls/7", "pull request does not exist"),
            f"ForgejoError: GET /repos/{SLUG}/pulls/7 (HTTP 404); the forge's message is not "
            "shown, as it can carry response content",
        ),
        (
            forge_pr_flow.ForgeFlowError(f"{SLUG}/pulls/7 is neither"),
            f"ForgeFlowError: {SLUG}/pulls/7 is neither",
        ),
        (
            ForgeCredentialError("the forge token /home/u/.token is unreadable: denied"),
            "ForgeCredentialError: the forge token /home/u/.token is unreadable: denied",
        ),
    ],
    ids=["no-response", "http-status", "flow", "credential"],
)
def test_forge_read_failure_shows_only_its_safe_parts(exc: Exception, shown: str) -> None:
    assert open_pr_push.forge_read_failure(exc) == shown


def test_forge_push_names_a_state_read_that_fails_and_exits_0(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "TOKEN-SENTINEL-4f9e"
    origin = fake.origin
    monkeypatch.setattr(forge_pr_flow, "forge_client", lambda: ForgejoClient(origin, token))
    fake.add_pull(7, head=BRANCH)
    fake.force("GET", f"{CREATE_PATH}/7", 500, {"message": "SECRET ISSUE TEXT"})
    url = _pr_url(fake, 7)
    _run_forge_push(monkeypatch, detail=f"pushed {SHA[:12]} to {BRANCH}", pr_url=url)
    assert _run(parse_args(["--push"])) == 0
    captured = capsys.readouterr()
    unread = f"the state of {url} could not be read from the forge after the push"
    assert captured.err.startswith(f"vrg-submit-pr --push: {unread}: ForgejoError: GET /repos/")
    assert f"pushed {SHA[:12]} to {BRANCH} ({url}); " in captured.out
    assert "the PR is now not read (see the error above); " in captured.out
    assert "there is no auto-merge on the forge, so it waits for the human's merge." in captured.out
    assert "unknown" not in captured.out
    for leaked in (token, "SECRET ISSUE TEXT"):
        assert leaked not in captured.out
        assert leaked not in captured.err
    assert fake.calls("POST") == []


def test_forge_run_skips_the_release_lock_gate(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli_mode = MagicMock(return_value=0)
    monkeypatch.setattr(submit, "_run_cli_mode", cli_mode)
    args = parse_args(["--issue", "#7", "--summary", "s", "--title", "t"])
    assert _run(args) == 0
    cli_mode.assert_called_once_with(args)


# -- _check_coordinated ---------------------------------------------------------


def test_coordinated_guard_is_skipped_on_a_forge(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    _check_coordinated(_submission())
    assert (
        "Coordinated release groups are GitHub-only and are not checked on a forge."
        in capsys.readouterr().out
    )


# -- _create_or_adopt -----------------------------------------------------------


def test_create_opens_one_pr_on_the_forge_and_returns_its_url(fake: ForgeFake) -> None:
    url = _create_or_adopt(_submission())
    assert url == _pr_url(fake, 100)
    [(_method, path, _auth, payload)] = fake.calls("POST")
    assert path == CREATE_PATH
    assert payload == {"head": BRANCH, "base": "develop", "title": "T", "body": "the body"}
    assert [path for _method, path, _auth, _payload in fake.calls()] == [CREATE_PATH]


def test_create_adopts_the_pr_a_failed_create_left(fake: ForgeFake) -> None:
    fake.force("POST", CREATE_PATH, 409, CONFLICT)
    fake.add_pull(7, head=BRANCH, title="T", head_sha=SHA)
    assert _create_or_adopt(_submission()) == _pr_url(fake, 7)


def test_create_refuses_another_open_pr_of_the_branch(fake: ForgeFake) -> None:
    fake.force("POST", CREATE_PATH, 409, CONFLICT)
    fake.add_pull(7, head=BRANCH, title="T", head_sha="b" * 40)
    with pytest.raises(forge_pr_flow.ForgeFlowError, match="not this submit's PR"):
        _create_or_adopt(_submission())


# -- _check_provenance ----------------------------------------------------------


@pytest.mark.parametrize("author", [HUMAN, AGENT])
def test_provenance_passes_a_same_repo_pr_by_a_trusted_account(
    fake: ForgeFake, author: str
) -> None:
    fake.add_pull(7, head=BRANCH, author=author)
    _check_provenance(_pr_url(fake, 7))


@pytest.mark.parametrize(
    ("pull", "reason"),
    [
        ({"author": "stranger"}, "untrusted"),
        ({"author": "Ghost"}, "deleted"),
        ({"author": HUMAN, "same_repo": False}, "a fork"),
    ],
    ids=["untrusted", "deleted", "fork"],
)
def test_provenance_fails_an_untrusted_deleted_or_forked_pr(
    fake: ForgeFake, pull: dict[str, Any], reason: str
) -> None:
    fake.add_pull(7, head=BRANCH, **pull)
    with pytest.raises(_SubmitFailedError, match=reason):
        _check_provenance(_pr_url(fake, 7))


def test_provenance_names_a_forge_read_that_fails(fake: ForgeFake) -> None:
    fake.add_pull(7, head=BRANCH, author=HUMAN)
    fake.force("GET", f"/api/v1/repos/{SLUG}/pulls/7", 500, {"message": "forge down"})
    with pytest.raises(_SubmitFailedError, match="could not read") as exc:
        _check_provenance(_pr_url(fake, 7))
    assert isinstance(exc.value.__cause__, ForgejoError)


def test_provenance_refuses_a_url_that_is_not_on_the_forge(fake: ForgeFake) -> None:
    with pytest.raises(_SubmitFailedError, match="could not read") as exc:
        _check_provenance("https://github.com/org/repo/pull/7")
    assert isinstance(exc.value.__cause__, forge_pr_flow.ForgeFlowError)


# -- _SubmitRun: the forge submit -----------------------------------------------


def test_forge_submit_opens_the_pr_and_turns_no_auto_merge_on(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    note = MagicMock()
    monkeypatch.setattr(progress, "note", note)
    run = _SubmitRun()
    run.submit(_submission())
    url = _pr_url(fake, 100)
    assert run.opened == [url]
    assert run.failed == []
    assert run.left_open == []
    outcome = "opened; there is no auto-merge on the forge, the human merges it"
    assert f"{url}: {outcome}." in capsys.readouterr().out
    note.assert_called_once_with(f"PR #100 {outcome}")
    # One create, then the provenance read of the PR it opened; no arm, merge or auto-merge.
    requests = [(method, path) for method, path, _auth, _payload in fake.calls()]
    assert requests == [("POST", CREATE_PATH), ("GET", f"{CREATE_PATH}/100")]


def test_forge_refused_open_pr_fails_the_pr_before_it_opens(fake: ForgeFake) -> None:
    fake.force("POST", CREATE_PATH, 409, CONFLICT)
    fake.add_pull(7, head=BRANCH, title="T", head_sha="b" * 40)
    run = _SubmitRun()
    with pytest.raises(progress.StageFailedError):
        run.submit(_submission())
    [(branch, reason)] = run.failed
    assert branch == BRANCH
    assert "not this submit's PR" in reason
    assert run.opened == []
    assert run.left_open == []


def test_forge_provenance_failure_leaves_the_pr_open_and_names_the_step(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(submit, "load_trusted_authors", lambda: _authors(human=(HUMAN,), agents=()))
    run = _SubmitRun()
    with pytest.raises(progress.StageFailedError):
        run.submit(_submission())
    url = _pr_url(fake, 100)
    assert run.left_open == [url]
    [(failed_url, reason)] = run.failed
    assert failed_url == url
    assert reason.startswith(f"opened at {SHA[:12]}; the provenance check failed: ")
    assert run.opened == []


def test_forge_unexpected_error_names_the_open_pr_and_its_forge_status(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(submit, "_check_provenance", MagicMock(side_effect=RuntimeError("boom")))
    run = _SubmitRun()
    with pytest.raises(RuntimeError, match="boom") as exc:
        run.submit(_submission())
    url = _pr_url(fake, 100)
    assert exc.value.__notes__ == [
        f"{url} was opened at {SHA[:12]}; the provenance check failed; the PR is now open."
    ]


def test_forge_state_read_failure_does_not_mask_the_error(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(submit, "_check_provenance", MagicMock(side_effect=RuntimeError("boom")))
    fake.force("GET", f"/api/v1/repos/{SLUG}/pulls/100", 500, {"message": "forge down"})
    run = _SubmitRun()
    with pytest.raises(RuntimeError, match="boom") as exc:
        run.submit(_submission())
    [note] = exc.value.__notes__
    assert "the PR is now unknown (its state could not be read: ForgejoError" in note


def test_forge_finish_reads_a_left_open_pr_from_the_forge(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_pull(7, head=BRANCH)
    summary = SubmitSummary(opened=[], failed=[("b", "x")], left_open=[_pr_url(fake, 7)])
    assert _finish(summary, parse_args([])) == EXIT_NOT_ALL_MERGED
    assert f"  {_pr_url(fake, 7)}: open" in capsys.readouterr().err


# -- forge-neutral wording and forge repo ---------------------------------------


def _closed_pr(fake: ForgeFake) -> trust.PRRef:
    return trust.PRRef(
        number=21,
        url=_pr_url(fake, 21),
        title="T",
        head=BRANCH,
        head_oid="h0",
        base="develop",
        author_role=trust.Role.AGENTS,
        state="CLOSED",
    )


def test_closed_pr_names_the_forge_on_a_forge_clone(fake: ForgeFake) -> None:
    with pytest.raises(SystemExit, match="reopen PR #21 on the forge"):
        _held_back(_closed_pr(fake))
    assert "reopen PR #21 on the forge" in _closed_unmerged_ways_on(_closed_pr(fake))


def test_closed_pr_names_github_on_a_github_clone(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(forge_pr_flow, "on_forge", lambda: False)
    assert "reopen PR #21 on GitHub" in _closed_unmerged_ways_on(_closed_pr(fake))


def test_cross_repo_gate_compares_with_the_forge_repo(fake: ForgeFake) -> None:
    _reject_if_cross_repo(f"{SLUG}#5")
    with pytest.raises(SystemExit, match="different repo"):
        _reject_if_cross_repo("other/repo#5")


# --- the design-source guard at submit, on the forge -----------------------------------

HOME_SLUG = f"{OWNER}/.github"


def _forge_home(root: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A real epics home: ``develop`` with epic 12's plan, and a feature commit that changes it.

    ``origin/develop`` is ``develop``, the ref the guard judges against. The head is returned.
    """
    for var in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{var}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{var}_EMAIL", "test@example.com")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    def run(*args: str) -> str:
        result = subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "-C", str(root), *args],
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip()

    root.mkdir()
    run("init", "-q", "-b", "develop")
    (root / "epics/12-a").mkdir(parents=True)
    (root / "epics/12-a/plan.md").write_text("# Plan\n\nBody\n")
    run("add", "-A")
    run("commit", "-q", "-m", "base")
    run("update-ref", "refs/remotes/origin/develop", "develop")
    run("checkout", "-q", "-b", "feature")
    (root / "epics/12-a/plan.md").write_text("# Plan\n\nv2\n")
    run("add", "-A")
    run("commit", "-q", "-m", "plan")
    return run("rev-parse", "HEAD")


def test_design_guard_at_submit_holds_an_unapproved_change_on_the_forge(
    fake: ForgeFake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard reads the open epic from the forge, and holds the change before any push."""
    _wire_forge_home(fake, monkeypatch)
    fake.add_issue(12, repo=".github", labels=("epic",))
    head = _forge_home(tmp_path / "home", monkeypatch)
    with pytest.raises(_SubmitFailedError) as exc:
        submit._check_design_guard(
            tmp_path / "home", "origin/develop", head, _authors(human=(HUMAN,), agents=(AGENT,))
        )
    message = str(exc.value)
    assert "modify epics/12-a/plan.md" in message
    assert f"the human runs: vrg-design-approval --base origin/develop --head {head}" in message
    assert "Nothing was pushed and no PR was opened" in message


def test_design_guard_at_submit_passes_a_closed_epic_on_the_forge(
    fake: ForgeFake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _wire_forge_home(fake, monkeypatch)
    fake.add_issue(12, repo=".github", labels=("epic",), state="closed")
    head = _forge_home(tmp_path / "home", monkeypatch)
    submit._check_design_guard(
        tmp_path / "home", "origin/develop", head, _authors(human=(HUMAN,), agents=(AGENT,))
    )


def _wire_forge_home(fake: ForgeFake, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make this forge clone the org's ``.github``: its current repo and its forge reads."""
    origin = fake.origin
    monkeypatch.setattr(trust, "on_forge", lambda: True)
    monkeypatch.setattr(forge_pr_flow, "current_repo", lambda: HOME_SLUG)
    monkeypatch.setattr(forge_epics, "forge_client", lambda: ForgejoClient(origin, "t"))
    monkeypatch.setattr(trust, "forge_client", lambda: ForgejoClient(origin, "t"))
