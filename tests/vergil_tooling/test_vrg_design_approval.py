"""Tests for ``vrg-design-approval``, with GitHub and the forge faked."""

from __future__ import annotations

import contextlib
import subprocess
from typing import TYPE_CHECKING

import pytest

from vergil_tooling.bin import vrg_design_approval
from vergil_tooling.lib import (
    confirm,
    design_approval,
    design_guard,
    forge_access,
    git,
    github,
    identity_mode,
    trust,
)
from vergil_tooling.lib.design_guard import Change, DesignGuardError
from vergil_tooling.lib.rulings import RulingError, comments, human_post
from vergil_tooling.lib.rulings.comments import IssueComment, Stream
from vergil_tooling.lib.rulings.post import PostNotLanded, PostOutcomeUnknown
from vergil_tooling.lib.trusted_authors import TrustedAuthors

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from pathlib import Path

HUMAN = "h"
AGENT = "h-vergil-user"
AUTHORS = TrustedAuthors(human=(HUMAN,), agents=(AGENT,))
HOME = "o/.github"
FORGE_ORIGIN = "http://forge.home.arpa:3300/"
BASE = "a" * 40
HEAD = "b" * 40
PLAN_12 = Change("modify", "epics/12-a/plan.md", None, BASE, HEAD, False)
SPEC_12 = Change("modify", "epics/12-a/spec.md", None, BASE, "c" * 40, False)
SPEC_13 = Change("add", "epics/13-b/spec.md", None, None, HEAD, False)
ARGS = ("--base", "develop", "--head", "feature")


class Fake:
    """The GitHub calls the tool makes, faked: the home's comment streams and its POSTs."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.found: list[Change] = [PLAN_12, SPEC_13]
        self.streams: dict[int, list[IssueComment]] = {12: [], 13: []}
        self.reads: list[int] = []
        self.posted: list[tuple[str, int, str]] = []
        self.post_error: Exception | None = None
        self.answer = "y"
        self.prompts: list[str] = []
        self.then: Callable[[Fake], None] | None = None
        self.login = HUMAN
        self.changes_error: Exception | None = None
        self.forge_checks: list[str] = []

    def require_forge_login(self, human: str, prog: str) -> None:
        """The forge's login check, faked: the credentials post as :attr:`login`."""
        self.forge_checks.append(prog)
        if self.login != human:
            msg = f"these credentials post as a login other than the human login {human}"
            raise RulingError(msg)

    def read_stream(self, repo: str, issue: int, authors: object = None, **_kw: object) -> Stream:
        assert repo == HOME
        self.reads.append(issue)
        return Stream(comments=list(self.streams.get(issue, [])), all_ids=frozenset())

    def post(self, repo: str, issue: int, body: str, *, author: str, authors: object) -> int:
        assert author == HUMAN
        if self.post_error is not None:
            raise self.post_error
        self.posted.append((repo, issue, body))
        return 900 + issue

    def changes(self, root: Path, base: str, head: str) -> list[Change]:
        assert (root, base, head) == (self.root, "develop", "feature")
        if self.changes_error is not None:
            raise self.changes_error
        return list(self.found)

    def confirm(self, prompt: str, *, assume_yes: bool, default: bool = False) -> bool:
        assert assume_yes is False
        assert default is False
        self.prompts.append(prompt)
        if self.then is not None:
            self.then(self)
        return self.answer == "y"


class Cli:
    """Runs the tool's ``main`` and captures its streams and exit code."""

    def __init__(self, capsys: pytest.CaptureFixture[str]) -> None:
        self._capsys = capsys
        self.stdout = ""
        self.stderr = ""

    def __call__(self, *argv: str) -> int:
        try:
            code = vrg_design_approval.main(list(argv))
        except SystemExit as exc:
            code = int(exc.code or 0)
        captured = self._capsys.readouterr()
        self.stdout, self.stderr = captured.out, captured.err
        return code


class _NoTarget:
    @contextlib.contextmanager
    def __call__(self, org: str | None) -> Generator[None]:
        yield


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fake:
    world = Fake(tmp_path)
    monkeypatch.setattr(vrg_design_approval, "load_trusted_authors", lambda: AUTHORS)
    monkeypatch.setattr(vrg_design_approval, "_is_interactive", lambda: True)
    monkeypatch.setattr(github, "current_repo", lambda **_kw: HOME)
    monkeypatch.setattr(git, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(github, "target_org", _NoTarget())
    monkeypatch.setattr(github, "read_output", lambda *_args: world.login)
    monkeypatch.setattr(identity_mode, "is_agent", lambda: False)
    monkeypatch.setattr(design_guard, "changes", world.changes)
    monkeypatch.setattr(design_guard, "unapproved", lambda _repo, found, **_kw: list(found))
    monkeypatch.setattr(comments, "read_stream", world.read_stream)
    monkeypatch.setattr(vrg_design_approval, "post_comment_once", world.post)
    monkeypatch.setattr(confirm, "confirm", world.confirm)
    return world


@pytest.fixture
def cli(capsys: pytest.CaptureFixture[str]) -> Cli:
    return Cli(capsys)


def _body(*changes: Change) -> str:
    return design_approval.render_approval([c.as_approved() for c in changes])


def test_posts_once_per_epic(fake: Fake, cli: Cli) -> None:
    assert cli(*ARGS) == 0
    assert [(repo, issue) for repo, issue, _ in fake.posted] == [(HOME, 12), (HOME, 13)]
    assert fake.posted[0][2] == _body(PLAN_12)
    assert fake.posted[1][2] == _body(SPEC_13)
    assert len(fake.prompts) == 1
    assert cli.stdout.endswith("912\n913\n")


def test_groups_several_changes_of_one_epic_in_one_comment(fake: Fake, cli: Cli) -> None:
    fake.found = [PLAN_12, SPEC_12]
    assert cli(*ARGS) == 0
    assert [(issue, body) for _, issue, body in fake.posted] == [(12, _body(PLAN_12, SPEC_12))]


def test_shows_the_text_it_posts(fake: Fake, cli: Cli) -> None:
    assert cli(*ARGS) == 0
    assert "----- the design-source approval, exactly as it will be posted -----" in cli.stdout
    assert _body(PLAN_12) in cli.stdout


def test_nothing_to_approve_exits_0_without_posting(fake: Fake, cli: Cli) -> None:
    fake.found = []
    assert cli(*ARGS) == 0
    assert fake.posted == []
    assert fake.prompts == []
    assert "needs an approval; nothing was posted" in cli.stderr


def test_declined_posts_nothing(fake: Fake, cli: Cli) -> None:
    fake.answer = "n"
    assert cli(*ARGS) == 1
    assert fake.posted == []
    assert "declined" in cli.stderr


def test_already_posted_epic_is_skipped(fake: Fake, cli: Cli) -> None:
    # An unedited comment with the exact text is already posted, so it is not posted twice.
    fake.streams[12] = [IssueComment(40, HUMAN, _body(PLAN_12), False, role=trust.Role.HUMAN)]
    fake.streams[13] = [IssueComment(42, HUMAN, "an unrelated note", False, role=trust.Role.HUMAN)]
    assert cli(*ARGS) == 0
    assert [issue for _, issue, _ in fake.posted] == [13]
    assert "already posted as comment 40" in cli.stderr


def test_edited_approval_comment_refuses(fake: Fake, cli: Cli) -> None:
    # An edited comment with the exact approval body is not an approval, and is never
    # taken as posted: the run refuses, names the comment, and posts nothing.
    fake.streams[12] = [IssueComment(40, HUMAN, _body(PLAN_12), True, role=trust.Role.HUMAN)]
    assert cli(*ARGS) == 1
    assert fake.posted == []
    assert fake.prompts == []
    assert "comment 40" in cli.stderr
    assert "Delete that comment on the epic" in cli.stderr
    assert f"run {vrg_design_approval._PROG} again" in cli.stderr


def test_edited_approval_refuses_even_when_another_epic_needs_posting(fake: Fake, cli: Cli) -> None:
    # Epic 13 is checked first and needs a new approval; epic 12's edited one still
    # refuses, and nothing is posted for either epic.
    fake.found = [SPEC_13, PLAN_12]
    fake.streams[12] = [IssueComment(40, HUMAN, _body(PLAN_12), True, role=trust.Role.HUMAN)]
    assert cli(*ARGS) == 1
    assert fake.posted == []
    assert fake.prompts == []
    assert f"{HOME}#12" in cli.stderr


def test_edited_approval_refuses_even_beside_an_unedited_one(fake: Fake, cli: Cli) -> None:
    fake.streams[12] = [
        IssueComment(40, HUMAN, _body(PLAN_12), False, role=trust.Role.HUMAN),
        IssueComment(41, HUMAN, _body(PLAN_12), True, role=trust.Role.HUMAN),
    ]
    assert cli(*ARGS) == 1
    assert fake.posted == []
    assert "comment 41" in cli.stderr


def test_every_epic_already_posted_exits_0(fake: Fake, cli: Cli) -> None:
    fake.streams[12] = [IssueComment(40, HUMAN, _body(PLAN_12), False, role=trust.Role.HUMAN)]
    fake.streams[13] = [IssueComment(41, HUMAN, _body(SPEC_13), False, role=trust.Role.HUMAN)]
    assert cli(*ARGS) == 0
    assert fake.posted == []
    assert fake.prompts == []


def test_stream_changed_while_prompt_waits_refuses(fake: Fake, cli: Cli) -> None:
    def add_comment(world: Fake) -> None:
        world.streams[13] = [IssueComment(41, AGENT, "a new comment", False)]

    fake.then = add_comment
    assert cli(*ARGS) == 1
    assert fake.posted == []
    assert "changed while the prompt waited" in cli.stderr


def test_post_not_landed_is_a_refusal(fake: Fake, cli: Cli) -> None:
    fake.post_error = PostNotLanded("the post did not land")
    assert cli(*ARGS) == 1
    assert "Re-running" in cli.stderr


def test_post_outcome_unknown_is_a_refusal(fake: Fake, cli: Cli) -> None:
    fake.post_error = PostOutcomeUnknown("the post may have landed", [])
    assert cli(*ARGS) == 1
    assert "Re-run" in cli.stderr


def test_refuses_in_agent_mode(fake: Fake, cli: Cli, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(identity_mode, "is_agent", lambda: True)
    assert cli(*ARGS) == 1
    assert "human-only command" in cli.stderr
    assert fake.posted == []


def test_help_works_in_agent_mode(cli: Cli, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(identity_mode, "is_agent", lambda: True)
    assert cli("--help") == 0
    assert "--base" in cli.stdout


def _no_github(*_args: object, **_kwargs: object) -> object:
    raise AssertionError("a forge clone must not read GitHub")


@pytest.fixture
def forge(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> Fake:
    """The same world on a forge clone: its origin names ``o/.github`` on the forge.

    The login check and the post are the forge's, and GitHub's current repo is never read.
    """
    monkeypatch.setattr(trust, "on_forge", lambda: True)
    monkeypatch.setattr(forge_access, "forge_origin_for", lambda _root, **_kw: FORGE_ORIGIN)
    monkeypatch.setattr(git, "remote_url", lambda *_a, **_kw: f"{FORGE_ORIGIN}{HOME}.git")
    monkeypatch.setattr(github, "current_repo", _no_github)
    monkeypatch.setattr(human_post, "require_forge_login", fake.require_forge_login)
    monkeypatch.setattr(vrg_design_approval, "post_forge_comment_once", fake.post)
    return fake


def test_forge_posts_once_per_epic_as_the_forge_login(forge: Fake, cli: Cli) -> None:
    assert cli(*ARGS) == 0
    assert [(repo, issue) for repo, issue, _ in forge.posted] == [(HOME, 12), (HOME, 13)]
    assert forge.posted[0][2] == _body(PLAN_12)
    assert forge.forge_checks == [vrg_design_approval._PROG]
    assert cli.stdout.endswith("912\n913\n")


def test_forge_login_mismatch_refuses_with_nothing_posted(forge: Fake, cli: Cli) -> None:
    forge.login = AGENT
    assert cli(*ARGS) == 1
    assert "login other than the human login" in cli.stderr
    assert forge.posted == []
    assert forge.prompts == []


def test_forge_post_not_landed_is_a_refusal(forge: Fake, cli: Cli) -> None:
    forge.post_error = PostNotLanded("the post did not land")
    assert cli(*ARGS) == 1
    assert "Re-running" in cli.stderr


def test_forge_origin_naming_no_repo_refuses_before_any_read(
    forge: Fake, cli: Cli, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An origin that names no single owner/repo refuses before the design sources are read."""
    monkeypatch.setattr(git, "remote_url", lambda *_a, **_kw: f"{FORGE_ORIGIN}o/.github/x.git")

    def no_read(*_args: object) -> list[Change]:
        raise AssertionError("a forge origin naming no repo must refuse before any read")

    monkeypatch.setattr(design_guard, "changes", no_read)
    assert cli(*ARGS) == 1
    assert "names no single owner/repo" in cli.stderr
    assert forge.posted == []


def test_forge_origin_that_cannot_be_read_refuses(
    forge: Fake, cli: Cli, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> str:
        raise subprocess.CalledProcessError(128, ["git", "remote", "get-url", "origin"])

    monkeypatch.setattr(forge_access, "forge_origin_for", broken)
    assert cli(*ARGS) == 1
    assert "cannot read this clone's origin" in cli.stderr
    assert forge.posted == []


def test_help_works_in_a_forge_clone(cli: Cli, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trust, "on_forge", lambda: True)
    assert cli("--help") == 0
    assert "--base" in cli.stdout


def test_usage_error_in_a_forge_clone_is_2(cli: Cli, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trust, "on_forge", lambda: True)
    assert cli("--head", "feature") == 2


def test_requires_interactive(fake: Fake, cli: Cli, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vrg_design_approval, "_is_interactive", lambda: False)
    assert cli(*ARGS) == 1
    assert "interactive terminal" in cli.stderr
    assert fake.posted == []


def test_requires_human_login(fake: Fake, cli: Cli) -> None:
    fake.login = "someone-else"
    assert cli(*ARGS) == 1
    assert "login other than the human login" in cli.stderr
    assert fake.posted == []


def test_refuses_when_the_home_is_unreadable(fake: Fake, cli: Cli) -> None:
    fake.changes_error = DesignGuardError("cannot list the design-source changes: git failed")
    assert cli(*ARGS) == 1
    assert "cannot list" in cli.stderr


def test_ruling_error_is_a_refusal(fake: Fake, cli: Cli, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object) -> object:
        raise RulingError("no human login")

    monkeypatch.setattr(vrg_design_approval, "human_login", refuse)
    assert cli(*ARGS) == 1


def test_github_error_is_a_refusal(fake: Fake, cli: Cli) -> None:
    fake.changes_error = github.GitHubAPIError(1, ("gh", "api"), "", "boom")
    assert cli(*ARGS) == 1
    assert cli.stderr.startswith("vrg-design-approval: ")


def test_missing_token_is_the_auth_boundary_message(
    fake: Fake, cli: Cli, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_token(**_kw: object) -> str:
        raise github.MissingGitHubTokenError(1, ("gh",), "", "no token")

    monkeypatch.setattr(github, "current_repo", no_token)
    assert cli(*ARGS) == 1
    assert "no GitHub token available" in cli.stderr


def test_usage_error_is_2(fake: Fake, cli: Cli) -> None:
    assert cli("--head", "feature") == 2


def test_head_defaults_to_head(fake: Fake, cli: Cli, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def changes(root: Path, base: str, head: str) -> list[Change]:
        seen.append(head)
        return []

    monkeypatch.setattr(design_guard, "changes", changes)
    assert cli("--base", "develop") == 0
    assert seen == ["HEAD"]


def test_parse_args_requires_base() -> None:
    with pytest.raises(SystemExit):
        vrg_design_approval.parse_args([])
