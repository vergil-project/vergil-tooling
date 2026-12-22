"""Tests for ``vrg-design-guard``, the read-only design-source guard for the host and CI.

Each test builds a real git repository in ``tmp_path``. Its ``origin`` is the
repository the test names, and the guard runs for real on it. The epic's state,
the approvals' comment stream, the trusted authors and the GitHub target org are
faked.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.forgejo_fake import OWNER, ForgeFake
from vergil_tooling.bin import vrg_design_guard
from vergil_tooling.lib import (
    design_approval,
    design_guard,
    epics,
    forge_access,
    forge_epics,
    github,
    trust,
)
from vergil_tooling.lib.forgejo.client import ForgejoClient
from vergil_tooling.lib.rulings import comments
from vergil_tooling.lib.rulings.comments import IssueComment, Stream
from vergil_tooling.lib.trusted_authors import TrustedAuthors

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

HUMAN = "h"
AUTHORS = TrustedAuthors(human=(HUMAN,), agents=("h-vergil-user",))
HOME_URL = "https://github.com/o/.github.git"
PLAN = "epics/12-a/plan.md"
SPEC = "epics/12-a/spec.md"
BASE_PLAN = "# Plan\n\nBody\n"
EVOLUTION = "## Evolution during execution\n\n- a note\n"
NO_CHANGE = "design-guard: no design-source change needs the human's approval\n"
NOT_GUARDED = "design-guard: no epics tree; nothing to guard\n"
FORGE = "http://forge.home.arpa:3300/"
FORGE_HOME_URL = "http://forge.home.arpa:3300/o/.github.git"
FORGE_OWNER_HOME = f"{OWNER}/.github"


class Repo:
    """A repository on ``develop`` with epic 12's directory, and ``feature`` checked out."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.comments: list[IssueComment] = []
        self.read_error: Exception | None = None

    def git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", "-c", "commit.gpgsign=false", *args],
            cwd=self.root,
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip()

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def commit(self, message: str = "change") -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def blob(self, rev: str, path: str) -> str:
        return self.git("rev-parse", f"{rev}:{path}")

    def head(self) -> str:
        return self.git("rev-parse", "HEAD")

    def changes(self) -> list[design_guard.Change]:
        return design_guard.changes(self.root, "develop", "HEAD")

    def approve(self, changes: list[design_guard.Change]) -> None:
        body = design_approval.render_approval([c.as_approved() for c in changes])
        self.comments.append(IssueComment(100, HUMAN, body, False, role=trust.Role.HUMAN))


def _git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{var}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{var}_EMAIL", "test@example.com")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repo:
    _git_env(monkeypatch)
    fixture = Repo(tmp_path / "home")
    fixture.root.mkdir()
    fixture.git("init", "-q", "-b", "develop")
    fixture.git("remote", "add", "origin", HOME_URL)
    fixture.write(SPEC, "# Spec\n\nS\n")
    fixture.write(PLAN, BASE_PLAN)
    fixture.commit("base")
    fixture.git("checkout", "-q", "-b", "feature")
    monkeypatch.chdir(fixture.root)

    def read_stream(repo_name: str, issue: int, authors: object = None, **_kw: object) -> Stream:
        assert (repo_name, issue) == ("o/.github", 12)
        if fixture.read_error is not None:
            raise fixture.read_error
        return Stream(comments=list(fixture.comments), all_ids=frozenset())

    monkeypatch.setattr(epics, "issue_state", lambda ref: "OPEN" if ref.number == 12 else "")
    monkeypatch.setattr(comments, "read_stream", read_stream)
    monkeypatch.setattr(vrg_design_guard, "load_trusted_authors", lambda: AUTHORS)
    monkeypatch.setattr(github, "target_org", lambda _org: contextlib.nullcontext())
    return fixture


def _modify_plan(repo: Repo) -> None:
    repo.write(PLAN, "# Plan\n\nBody v2\n")
    repo.commit("plan")


def test_guard_cli_passes_outside_github_repo(
    repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    """Any repository but an org's ``.github`` is not guarded, even with a plan change."""
    _modify_plan(repo)
    repo.git("remote", "set-url", "origin", "https://github.com/o/other.git")
    assert vrg_design_guard.main(["--base", "develop"]) == 0
    assert capsys.readouterr().out == NOT_GUARDED


@pytest.mark.parametrize("url", [None, "/srv/git/other.git"])
def test_guard_cli_passes_with_no_github_origin(
    repo: Repo, capsys: pytest.CaptureFixture[str], url: str | None
) -> None:
    """A repository with no origin, or one that is not on GitHub, is not guarded."""
    _modify_plan(repo)
    if url is None:
        repo.git("remote", "remove", "origin")
    else:
        repo.git("remote", "set-url", "origin", url)
    assert vrg_design_guard.main(["--base", "develop"]) == 0
    assert capsys.readouterr().out == NOT_GUARDED


def test_guard_cli_passes_outside_github_repo_as_json(
    repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    _modify_plan(repo)
    repo.git("remote", "set-url", "origin", "https://github.com/o/other.git")
    assert vrg_design_guard.main(["--base", "develop", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "guarded": False,
        "violations": [],
        "command": None,
    }


def test_guard_cli_exit_3_on_violation(repo: Repo, capsys: pytest.CaptureFixture[str]) -> None:
    """A change to an open epic's plan that no approval matches exits 3, with the command."""
    _modify_plan(repo)
    assert vrg_design_guard.main(["--base", "develop"]) == 3
    out = capsys.readouterr().out
    assert f"modify {PLAN}" in out
    assert f"vrg-design-approval --base develop --head {repo.head()}" in out


def test_guard_cli_passes_an_approved_change(
    repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    _modify_plan(repo)
    repo.approve(repo.changes())
    assert vrg_design_guard.main(["--base", "develop"]) == 0
    assert capsys.readouterr().out == NO_CHANGE


def test_guard_cli_passes_an_evolution_only_plan(
    repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.write(PLAN, BASE_PLAN + "\n" + EVOLUTION)
    repo.commit("evolution")
    assert vrg_design_guard.main(["--base", "develop"]) == 0
    assert capsys.readouterr().out == NO_CHANGE


def test_guard_cli_fails_without_token(repo: Repo, capsys: pytest.CaptureFixture[str]) -> None:
    """The approvals cannot be read without a token, so the guard fails rather than passes."""
    _modify_plan(repo)
    repo.read_error = github.MissingGitHubTokenError(1, ("gh",), "", "no token")
    assert vrg_design_guard.main(["--base", "develop"]) == 1
    assert capsys.readouterr().err.startswith("design-guard: ")


def test_guard_cli_fails_on_unreadable_approvals(
    repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    _modify_plan(repo)
    repo.read_error = RuntimeError("GraphQL: the epic's comments could not be read")
    assert vrg_design_guard.main(["--base", "develop"]) == 1
    err = capsys.readouterr().err
    assert "the epic's comments could not be read" in err
    assert err.startswith("design-guard: ")


def test_guard_cli_fails_on_missing_base(repo: Repo, capsys: pytest.CaptureFixture[str]) -> None:
    """A base with no merge base with the head fails, naming the ref."""
    assert vrg_design_guard.main(["--base", "origin/nope"]) == 1
    assert "design-guard: cannot find the merge base of origin/nope and " in capsys.readouterr().err


def test_guard_cli_base_moved_on_same_plan(repo: Repo, capsys: pytest.CaptureFixture[str]) -> None:
    """The base gains an Evolution append after the merge base; the approved blobs still match."""
    _modify_plan(repo)
    repo.approve(repo.changes())
    repo.git("checkout", "-q", "develop")
    repo.write(PLAN, BASE_PLAN + "\n" + EVOLUTION)
    repo.commit("evolution on develop")
    repo.git("checkout", "-q", "feature")
    assert vrg_design_guard.main(["--base", "develop"]) == 0
    assert capsys.readouterr().out == NO_CHANGE


def test_guard_cli_json(repo: Repo, capsys: pytest.CaptureFixture[str]) -> None:
    _modify_plan(repo)
    assert vrg_design_guard.main(["--base", "develop", "--json"]) == 3
    assert json.loads(capsys.readouterr().out) == {
        "guarded": True,
        "violations": [
            {
                "op": "modify",
                "path": PLAN,
                "old_path": None,
                "base_blob": repo.blob("develop", PLAN),
                "head_blob": repo.blob("HEAD", PLAN),
            }
        ],
        "command": f"vrg-design-approval --base develop --head {repo.head()}",
    }


def test_guard_cli_json_approved_change(repo: Repo, capsys: pytest.CaptureFixture[str]) -> None:
    _modify_plan(repo)
    repo.approve(repo.changes())
    assert vrg_design_guard.main(["--base", "develop", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "guarded": True,
        "violations": [],
        "command": None,
    }


def test_guard_cli_passes_home_without_epics_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An org's ``.github`` with no ``epics/`` tree is not guarded."""
    _git_env(monkeypatch)
    root = tmp_path / "home"
    root.mkdir()
    plain = Repo(root)
    plain.git("init", "-q", "-b", "develop")
    plain.git("remote", "add", "origin", HOME_URL)
    plain.write("README.md", "readme\n")
    plain.commit("base")
    plain.git("checkout", "-q", "-b", "feature")
    plain.write("docs/guide.md", "guide\n")
    plain.commit("docs")
    monkeypatch.chdir(root)
    assert vrg_design_guard.main(["--base", "develop"]) == 0
    assert capsys.readouterr().out == NOT_GUARDED


def _on_forge(repo: Repo, monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    """Point *repo*'s origin at *url* on a configured forge."""
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: FORGE)
    repo.git("remote", "set-url", "origin", url)


@pytest.fixture
def forge_home(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> Iterator[ForgeFake]:
    """The fixture's ``.github`` as a forge clone: its origin on the fake forge, epic 12 open there.

    The clone's ``forge_remote`` is true, as on a forge machine. The epic is read from the
    fake forge; GitHub's state read is replaced by a failure, so a GitHub read would show.
    """
    with ForgeFake() as forge:
        monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: forge.origin)
        monkeypatch.setattr(forge_access, "forge_remote", lambda *_a, **_k: True)
        monkeypatch.setattr(forge_epics, "forge_client", lambda: ForgejoClient(forge.origin, "t"))
        monkeypatch.setattr(epics, "issue_state", _no_github_read)

        def read_stream(
            repo_name: str, issue: int, authors: object = None, **_kw: object
        ) -> Stream:
            assert (repo_name, issue) == (FORGE_OWNER_HOME, 12)
            return Stream(comments=list(repo.comments), all_ids=frozenset())

        monkeypatch.setattr(comments, "read_stream", read_stream)
        forge.add_issue(12, repo=".github", labels=("epic",))
        repo.git("remote", "set-url", "origin", f"{forge.origin}{FORGE_OWNER_HOME}.git")
        yield forge


def _no_github_read(*_args: object, **_kwargs: object) -> object:
    raise AssertionError("a forge clone must not read the epic from GitHub")


def test_guard_cli_judges_a_forge_home_on_the_forge(
    repo: Repo, forge_home: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    """A change to an open epic on a forge-hosted ``.github`` is judged there, and held."""
    _modify_plan(repo)
    assert vrg_design_guard.main(["--base", "develop"]) == 3
    out = capsys.readouterr().out
    assert f"modify {PLAN}" in out
    assert "the design-source approval cannot be recorded on the forge yet" in out
    assert "vrg-design-approval" not in out


def test_guard_cli_passes_an_approved_change_on_a_forge_home(
    repo: Repo, forge_home: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    _modify_plan(repo)
    repo.approve(repo.changes())
    assert vrg_design_guard.main(["--base", "develop"]) == 0
    assert capsys.readouterr().out == NO_CHANGE


def test_guard_cli_passes_a_closed_epic_on_a_forge_home(
    repo: Repo, forge_home: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    forge_home.issues[12]["state"] = "closed"
    _modify_plan(repo)
    assert vrg_design_guard.main(["--base", "develop"]) == 0
    assert capsys.readouterr().out == NO_CHANGE


def test_guard_cli_fails_on_a_forge_state_read_failure(
    repo: Repo, forge_home: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    """An epic the forge cannot be asked about fails the guard, never passes it."""
    _modify_plan(repo)
    forge_home.force("GET", f"/api/v1/repos/{FORGE_OWNER_HOME}/issues/12", 500, {"message": "x"})
    assert vrg_design_guard.main(["--base", "develop"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("design-guard: ")
    assert "the forge read of org/.github#12 failed" in captured.err


def test_guard_cli_json_on_a_forge_home_lists_the_violation(
    repo: Repo, forge_home: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    _modify_plan(repo)
    assert vrg_design_guard.main(["--base", "develop", "--json"]) == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload["guarded"] is True
    assert [v["path"] for v in payload["violations"]] == [PLAN]


def test_guard_cli_json_on_a_forge_home_has_no_approval_command(
    repo: Repo, forge_home: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    """On a forge the JSON carries no approval command, and the note gives the forge wording."""
    _modify_plan(repo)
    assert vrg_design_guard.main(["--base", "develop", "--json"]) == 3
    out = capsys.readouterr().out
    assert "vrg-design-approval" not in out
    payload = json.loads(out)
    assert payload["command"] is None
    assert payload["note"] == "the design-source approval cannot be recorded on the forge yet"
    assert payload["guarded"] is True
    assert [v["path"] for v in payload["violations"]] == [PLAN]


def test_guard_cli_json_on_a_forge_home_without_violations_has_no_note(
    repo: Repo, forge_home: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    """A guarded forge clone with no violation has no ``note``, as its text prints no forge step."""
    _modify_plan(repo)
    repo.approve(repo.changes())
    assert vrg_design_guard.main(["--base", "develop", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "guarded": True,
        "violations": [],
        "command": None,
    }


def test_guard_cli_passes_forge_home_without_epics_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A forge-hosted ``.github`` with no ``epics/`` tree is not guarded."""
    _git_env(monkeypatch)
    monkeypatch.setattr(forge_access, "configured_forge_origin", lambda: FORGE)
    root = tmp_path / "home"
    root.mkdir()
    plain = Repo(root)
    plain.git("init", "-q", "-b", "develop")
    plain.git("remote", "add", "origin", FORGE_HOME_URL)
    plain.write("README.md", "readme\n")
    plain.commit("base")
    plain.git("checkout", "-q", "-b", "feature")
    plain.write("docs/guide.md", "guide\n")
    plain.commit("docs")
    monkeypatch.chdir(root)
    assert vrg_design_guard.main(["--base", "develop"]) == 0
    assert capsys.readouterr().out == NOT_GUARDED


def test_guard_cli_passes_forge_repo_that_is_not_home(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A forge clone of a repository other than a ``.github`` is not guarded."""
    _on_forge(repo, monkeypatch, "http://forge.home.arpa:3300/o/other.git")
    _modify_plan(repo)
    assert vrg_design_guard.main(["--base", "develop"]) == 0
    assert capsys.readouterr().out == NOT_GUARDED


@pytest.mark.parametrize(
    "url", ["http://forge.home.arpa:3300/o/a/b.git", "http://forge.home.arpa:3300/o.git"]
)
def test_guard_cli_fails_closed_on_unidentified_forge_origin(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], url: str
) -> None:
    """A forge origin naming no single repo is refused, never reported as not guarded."""
    _on_forge(repo, monkeypatch, url)
    _modify_plan(repo)
    assert vrg_design_guard.main(["--base", "develop"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "the forge origin names no single owner/repo" in captured.err


def test_guard_cli_usage_error_exits_2() -> None:
    with pytest.raises(SystemExit) as exc:
        vrg_design_guard.main([])
    assert exc.value.code == 2
