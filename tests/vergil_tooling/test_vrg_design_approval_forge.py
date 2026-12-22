"""``vrg-design-approval`` on a forge clone, end to end (epic vergil-project/.github#5989).

A real git repository holds the epics' home, its ``origin`` on the forge. The fake forge
(:class:`ForgeFake`) serves the epic and its comments over local HTTP, and the trust layer
reads them by login. The human's approval is posted through the forge client as the login
the fake holds, and the design guard then passes it. A comment from a login that is not the
human (an agent, an unlisted login, the Ghost account) is not counted, and the guard holds.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling import forge_epic_world
from tests.vergil_tooling.forgejo_fake import OWNER, ForgeFake
from vergil_tooling.bin import vrg_design_approval, vrg_design_guard
from vergil_tooling.lib import confirm, design_approval, design_guard, git, identity_mode
from vergil_tooling.lib.forgejo.client import ForgejoClient
from vergil_tooling.lib.rulings import human_post
from vergil_tooling.lib.rulings import post as rulings_post

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

AUTHORS = forge_epic_world.AUTHORS
ORIGIN = forge_epic_world.ORIGIN
HOME = f"{OWNER}/.github"
PLAN = "epics/12-a/plan.md"
SPEC = "epics/12-a/spec.md"
BASE_PLAN = "# Plan\n\nBody\n"
AT = forge_epic_world.AT


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _commit(root: Path, message: str) -> None:
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)


def _modify_plan(root: Path) -> None:
    (root / PLAN).write_text("# Plan\n\nBody v2\n")
    _commit(root, "plan")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The epics' home on ``develop``, with epic 12's files and a ``feature`` branch checked out."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{var}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{var}_EMAIL", "test@example.com")
    root = tmp_path / "home"
    root.mkdir()
    _git(root, "init", "-q", "-b", "develop")
    _git(root, "remote", "add", "origin", f"{ORIGIN}{HOME}.git")
    (root / "epics/12-a").mkdir(parents=True)
    (root / SPEC).write_text("# Spec\n\nS\n")
    (root / PLAN).write_text(BASE_PLAN)
    _commit(root, "base")
    _git(root, "checkout", "-q", "-b", "feature")
    monkeypatch.setattr(git, "repo_root", lambda: root)
    yield root


@pytest.fixture
def _wired(monkeypatch: pytest.MonkeyPatch) -> Iterator[ForgeFake]:
    yield from forge_epic_world.wired_forge(monkeypatch)


@pytest.fixture
def forge(_wired: ForgeFake, monkeypatch: pytest.MonkeyPatch) -> ForgeFake:
    """The fake forge as the epics' home: the clone's origin names it, in the human's shell.

    Set after :func:`forge_epic_world.wired_forge`, which points the remote at the epic repo
    ``org/repo``; this home is ``org/.github``, the repo the design guard watches.
    """
    monkeypatch.setattr(git, "remote_url", lambda *_a, **_k: f"{ORIGIN}{HOME}.git")
    for module in (vrg_design_approval, vrg_design_guard):
        monkeypatch.setattr(module, "load_trusted_authors", lambda: AUTHORS)
    monkeypatch.setattr(vrg_design_approval, "_is_interactive", lambda: True)
    monkeypatch.setattr(identity_mode, "is_agent", lambda: False)
    monkeypatch.setattr(confirm, "confirm", lambda *_a, **_k: True)
    return _wired


@pytest.fixture
def world(forge: ForgeFake, monkeypatch: pytest.MonkeyPatch) -> ForgeFake:
    """The forge with the human's credential: epic 12 is an open epic on the forge's ``.github``."""
    forge.add_issue(12, repo=".github", labels=("epic",), created_at=AT)
    forge.login = "human"
    client = ForgejoClient(forge.origin, "human-token")
    monkeypatch.setattr(human_post, "forge_client", lambda: client)
    monkeypatch.setattr(rulings_post, "forge_client", lambda: client)
    return forge


def _approve() -> int:
    return vrg_design_approval.main(["--base", "develop"])


def _guard() -> int:
    return vrg_design_guard.main(["--base", "develop"])


def _approval_body(root: Path) -> str:
    changes = design_guard.changes(root, "develop", "feature")
    return design_approval.render_approval([change.as_approved() for change in changes])


def _posts(forge: ForgeFake) -> list[str]:
    return [path for _, path, _, _ in forge.calls("POST") if path.endswith("/comments")]


def test_the_human_approves_a_held_change_and_the_guard_passes(
    home: Path, world: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    _modify_plan(home)
    head = _git(home, "rev-parse", "HEAD")
    assert _guard() == 3
    held = capsys.readouterr().out
    assert f"the human runs: vrg-design-approval --base develop --head {head}" in held
    assert "cannot be recorded on the forge" not in held

    assert _approve() == 0
    assert _posts(world) == [f"/api/v1/repos/{OWNER}/.github/issues/12/comments"]
    assert [a for _, _, a, _ in world.calls("POST")] == ["token human-token"]
    capsys.readouterr()

    assert _guard() == 0
    assert capsys.readouterr().out == (
        "design-guard: no design-source change needs the human's approval\n"
    )


def test_the_approval_is_posted_as_the_human_on_the_forge(
    home: Path, world: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    _modify_plan(home)
    world.login = "human"
    assert _approve() == 0
    comment = world.comments[12][0]
    assert comment["user"]["login"] == "human"
    assert comment["body"] == _approval_body(home)
    assert capsys.readouterr().out.endswith(f"{comment['id']}\n")


@pytest.mark.parametrize("author", ["vergil-user", "drive-by", "Ghost"])
def test_an_approval_from_a_login_that_is_not_the_human_is_not_counted(
    home: Path, world: ForgeFake, author: str
) -> None:
    _modify_plan(home)
    world.add_comment(12, _approval_body(home), author=author, created_at=AT)
    assert _guard() == 3


def test_a_credential_that_posts_as_another_login_refuses_with_nothing_posted(
    home: Path, world: ForgeFake
) -> None:
    _modify_plan(home)
    world.login = "vergil-user"
    assert _approve() == 1
    assert _posts(world) == []
    assert _guard() == 3


def test_a_closed_epic_on_the_forge_needs_no_approval(home: Path, world: ForgeFake) -> None:
    world.issues[12]["state"] = "closed"
    _modify_plan(home)
    assert _approve() == 0
    assert _posts(world) == []
    assert _guard() == 0
