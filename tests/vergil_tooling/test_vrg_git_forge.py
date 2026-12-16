"""vrg-git against a forge remote (epic vergil-project/.github#2172, task 5).

These run real git in a clone whose ``origin`` is on the local forge. The network
command is recorded, never run, and open-PR lookups go to a served ForgeFake.
"""

from __future__ import annotations

import base64
import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.bin import vrg_git
from vergil_tooling.bin.vrg_git import main
from vergil_tooling.lib import forge_access, github
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoClient

if TYPE_CHECKING:
    from collections.abc import Iterator

_FORGE = "http://forge.home.arpa:3300/"
_ORIGIN_URL = f"{_FORGE}{OWNER}/{REPO}.git"
_HEADER_KEY = f"http.{_FORGE}.extraHeader"
_GUEST_TOKEN = "guest-token-value"  # noqa: S105
_AGENT_TOKEN = "agent-token-value"  # noqa: S105
_REAL_RUN = subprocess.run


def _git(repo: Path, *args: str) -> str:
    return _REAL_RUN(
        ("git", *args), cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


class _Net:
    """Every network command the wrapper ran, with its environment."""

    def __init__(self) -> None:
        self.runs: list[tuple[list[str], dict[str, str] | None]] = []

    def run(self, argv: list[str], env: dict[str, str] | None) -> subprocess.CompletedProcess[str]:
        self.runs.append((argv, env))
        return subprocess.CompletedProcess(args=argv, returncode=0, stdout="", stderr="")


class _Host:
    """The machine under test: a home, a forge clone and the recorded network."""

    def __init__(self, home: Path, repo: Path, net: _Net, gh_calls: list[str]) -> None:
        self.home = home
        self.repo = repo
        self.net = net
        self.gh_calls = gh_calls

    @property
    def config(self) -> Path:
        return self.home / ".config" / "vergil"

    def make_guest(self, monkeypatch: pytest.MonkeyPatch, *, token: bool = True) -> Path:
        marker = self.home / "vm-spec.fingerprint"
        marker.write_text("fp\n")
        monkeypatch.setattr(forge_access, "GUEST_MARKER", marker)
        path = self.config / "forge-token"
        if token:
            path.write_text(_GUEST_TOKEN + "\n")
            path.chmod(0o600)
        return path


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Host:
    """A forge clone on ``feature/1-a`` on the host (no guest marker), App credentials set."""
    (tmp_path / "gitconfig").write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    home = tmp_path / "home"
    (home / ".config" / "vergil").mkdir(parents=True)
    (home / ".config" / "vergil" / "services-forge-origin").write_text(_FORGE + "\n")
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(forge_access, "GUEST_MARKER", tmp_path / "no-such-marker")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "develop")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "remote", "add", "origin", _ORIGIN_URL)
    _git(repo, "commit", "-q", "--allow-empty", "-m", "init")
    _git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    _git(repo, "checkout", "-q", "-b", "feature/1-a")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "work")
    _git(repo, "update-ref", "refs/remotes/origin/feature/1-a", "HEAD")
    _git(repo, "branch", "-q", "--set-upstream-to=origin/feature/1-a")
    monkeypatch.chdir(repo)
    net = _Net()
    monkeypatch.setattr(vrg_git, "_run_network_with_retry", net.run)
    gh_calls: list[str] = []

    def _no_github(org: str | None = None) -> str:
        gh_calls.append(str(org))
        raise github.NoTargetOrgError("123", Path("/no/key.pem"))

    monkeypatch.setattr(vrg_git.github, "get_installation_token", _no_github)
    return _Host(home, repo, net, gh_calls)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[ForgeFake]:
    with ForgeFake() as f:
        monkeypatch.setattr(vrg_git, "forge_client", lambda: ForgejoClient(f.origin, "t"))
        yield f


def _basic(token: str) -> str:
    return "Authorization: Basic " + base64.b64encode(f"x-access-token:{token}".encode()).decode()


def _env_of(host: _Host) -> dict[str, str]:
    ((_argv, env),) = host.net.runs
    assert env is not None
    return env


def _config_pairs(env: dict[str, str]) -> list[tuple[str, str]]:
    count = int(env.get("GIT_CONFIG_COUNT", "0"))
    return [(env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"]) for i in range(count)]


# -- the credential git is given ----------------------------------------------


def test_forge_origin_sends_no_github_token(host: _Host) -> None:
    assert main(["fetch", "origin"]) == 0
    assert host.gh_calls == []
    env = _env_of(host)
    assert not any("github.com" in key for key, _ in _config_pairs(env))
    assert env["GIT_TERMINAL_PROMPT"] == "0"


def test_forge_origin_in_guest_uses_guest_token(
    host: _Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No git credential helper is configured anywhere (the global config is empty).
    host.make_guest(monkeypatch)
    assert main(["fetch", "origin"]) == 0
    env = _env_of(host)
    assert _config_pairs(env) == [(_HEADER_KEY, _basic(_GUEST_TOKEN))]
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert host.gh_calls == []
    # The token is in no git config file either.
    assert _GUEST_TOKEN not in (Path(os.environ["GIT_CONFIG_GLOBAL"]).read_text())
    assert _GUEST_TOKEN not in (host.repo / ".git" / "config").read_text()


def test_forge_header_appends_to_a_config_the_caller_already_set(
    host: _Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.make_guest(monkeypatch)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.abbrev")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "9")
    assert main(["fetch", "origin"]) == 0
    assert _config_pairs(_env_of(host)) == [
        ("core.abbrev", "9"),
        (_HEADER_KEY, _basic(_GUEST_TOKEN)),
    ]


def test_forge_origin_on_host_adds_no_header_and_reads_no_agent_token(
    host: _Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A host-shaped home whose agent identities have token files: none may be used.
    agent = host.config / "agent-forge-token"
    agent.write_text(_AGENT_TOKEN + "\n")
    agent.chmod(0)
    (host.config / "identities.toml").write_text(f'[identities.a]\nforge_token_path = "{agent}"\n')
    opened: list[str] = []
    real_open = Path.open

    def _spy(self: Path, *args: Any, **kwargs: Any) -> Any:
        opened.append(str(self))
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", _spy)
    assert main(["fetch", "origin"]) == 0
    env = _env_of(host)
    assert _config_pairs(env) == []
    assert all(_AGENT_TOKEN not in value for value in env.values())
    assert str(agent) not in opened
    assert "GIT_CONFIG_COUNT" not in env


def test_forge_origin_in_guest_without_token_fails_naming_path(
    host: _Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = host.make_guest(monkeypatch, token=False)
    # The human's credential exists on this machine; a guest must never fall back to it.
    human = host.config / "forge-human-token"
    human.write_text("human\n")
    human.chmod(0o600)
    assert main(["fetch", "origin"]) == 1
    err = capsys.readouterr().err
    assert str(path) in err
    assert host.net.runs == []


def test_guest_token_with_loose_mode_is_refused(
    host: _Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = host.make_guest(monkeypatch)
    path.chmod(0o644)
    assert main(["pull"]) == 1
    assert str(path) in capsys.readouterr().err
    assert host.net.runs == []


def test_github_origin_still_uses_the_github_token(
    host: _Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git(host.repo, "remote", "set-url", "origin", "https://github.com/org/repo.git")
    monkeypatch.setattr(vrg_git.github, "get_installation_token", lambda _org=None: "ghs_x")
    assert main(["fetch", "origin"]) == 0
    assert _config_pairs(_env_of(host)) == [
        ("http.https://github.com/.extraHeader", _basic("ghs_x"))
    ]


def test_forge_push_skips_github_installation_token(host: _Host, fake: ForgeFake) -> None:
    # App credentials are configured (the lookup would raise NoTargetOrgError).
    assert main(["push", "origin", "feature/1-a"]) == 0
    assert host.gh_calls == []
    assert len(host.net.runs) == 1


def test_clone_of_a_forge_url_in_guest_carries_the_guest_token(
    host: _Host, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    host.make_guest(monkeypatch)
    monkeypatch.chdir(tmp_path)
    assert main(["clone", f"{_FORGE}org/repo.git", "dest"]) == 0
    assert _config_pairs(_env_of(host)) == [(_HEADER_KEY, _basic(_GUEST_TOKEN))]
    assert host.gh_calls == []


def test_clone_of_a_github_url_is_not_a_forge_clone(
    host: _Host, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit):  # the stubbed GitHub lookup refuses, as App mode would
        main(["clone", "https://github.com/org/repo.git", "dest"])
    assert host.gh_calls == ["org"]


def test_clone_with_no_forge_origin_file_is_not_a_forge_clone(
    host: _Host, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (host.config / "services-forge-origin").unlink()
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit):  # no forge is configured, so the GitHub lookup is made
        main(["clone", f"{_FORGE}org/repo.git", "dest"])
    assert host.gh_calls == ["None"]


def test_worktree_start_fetch_in_a_forge_clone_uses_the_forge_credential(
    host: _Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.make_guest(monkeypatch)
    rc = vrg_git._fetch_worktree_start(["-b", "feature/2-b", "wt", "origin/develop"])
    assert rc == 0
    assert host.net.runs[0][0] == ["fetch", "origin", "develop"]
    assert _config_pairs(_env_of(host)) == [(_HEADER_KEY, _basic(_GUEST_TOKEN))]


def test_worktree_start_fetch_without_guest_token_is_refused(
    host: _Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = host.make_guest(monkeypatch, token=False)
    rc = vrg_git._fetch_worktree_start(["-b", "feature/2-b", "wt", "origin/develop"])
    assert rc == 1
    assert str(path) in capsys.readouterr().err
    assert host.net.runs == []


def test_git_auth_env_refuses_a_forge_call_that_carries_a_github_token() -> None:
    from vergil_tooling.lib.git import _git_auth_env

    with pytest.raises(ValueError, match="no GitHub token"):
        _git_auth_env("ghs_x", forge=True)
    with pytest.raises(ValueError, match="needs a token"):
        _git_auth_env(None)


# -- the push guards, unchanged on a forge ------------------------------------


@pytest.mark.parametrize("flag", ["--force-with-lease", "--force", "-f"])
def test_push_to_main_refused_on_forge(
    host: _Host, capsys: pytest.CaptureFixture[str], flag: str
) -> None:
    _git(host.repo, "checkout", "-q", "-b", "main")
    assert main(["push", flag, "origin", "main"]) == 1
    assert "denied" in capsys.readouterr().err
    assert host.net.runs == []


def test_forge_push_on_a_frozen_branch_refused(
    host: _Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from vergil_tooling.lib.pr_workflow import freeze

    frozen = freeze.FreezeCheck(frozen=True, message="FROZEN: reported ready")
    monkeypatch.setattr(freeze, "check_worktree", lambda *_a, **_k: frozen)
    assert main(["push", "origin", "feature/1-a"]) == 1
    assert "FROZEN" in capsys.readouterr().err
    assert host.net.runs == []


@pytest.mark.parametrize("guest", [False, True])
def test_feature_push_to_forge_origin_through_main(
    host: _Host, fake: ForgeFake, monkeypatch: pytest.MonkeyPatch, guest: bool
) -> None:
    if guest:
        host.make_guest(monkeypatch)
    fake.add_pull(9, head="feature/other")  # another branch's PR is irrelevant
    assert main(["push", "-u", "origin", "feature/1-a"]) == 0
    ((argv, _env),) = host.net.runs
    assert argv == ["push", "-u", "origin", "feature/1-a"]
    # The lookup was a read of the open PRs into develop through the forge client.
    assert [m for m, *_ in fake.requests] == ["GET"]
    assert "state=open" in fake.requests[0][1]


def test_bare_push_to_forge_origin_judges_the_resolved_branch(host: _Host, fake: ForgeFake) -> None:
    assert main(["push"]) == 0
    assert len(fake.requests) == 1


def test_forge_push_to_branch_with_open_pr_refused(
    host: _Host, fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_pull(7, head="feature/1-a")
    assert main(["push", "origin", "feature/1-a"]) == 1
    err = capsys.readouterr().err
    assert "open PR into develop" in err
    assert f"{fake.origin}{OWNER}/{REPO}/pulls/7" in err
    assert host.net.runs == []


def test_forge_push_naming_another_open_pr_branch_refused(
    host: _Host, fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_pull(7, head="feature/2-b")
    assert main(["push", "origin", "HEAD:feature/2-b"]) == 1
    assert "feature/2-b" in capsys.readouterr().err
    assert host.net.runs == []


def test_forge_pr_into_another_base_does_not_block_a_push(host: _Host, fake: ForgeFake) -> None:
    fake.add_pull(7, head="feature/1-a", base="main")
    assert main(["push", "origin", "feature/1-a"]) == 0


def test_forge_two_open_prs_on_a_branch_refuse_the_push(
    host: _Host, fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_pull(7, head="feature/1-a")
    fake.add_pull(8, head="feature/1-a")
    assert main(["push", "origin", "feature/1-a"]) == 1
    assert "2 open PRs" in capsys.readouterr().err
    assert host.net.runs == []


def test_forge_open_pr_lookup_failure_refuses_push(
    host: _Host, fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.force("GET", f"/api/v1/repos/{OWNER}/{REPO}/pulls", 500, {"message": "boom"})
    assert main(["push", "origin", "feature/1-a"]) == 1
    err = capsys.readouterr().err
    assert "refused" in err
    assert "boom" in err
    assert host.net.runs == []


def test_forge_open_pr_lookup_without_credential_refuses_push(
    host: _Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def _no_token() -> ForgejoClient:
        raise ForgeCredentialError("the human forge token /h/forge-human-token is unreadable")

    monkeypatch.setattr(vrg_git, "forge_client", _no_token)
    assert main(["push", "origin", "feature/1-a"]) == 1
    assert "/h/forge-human-token" in capsys.readouterr().err
    assert host.net.runs == []


def test_forge_push_to_url_or_other_remote_refused(
    host: _Host, fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(host.repo, "remote", "add", "other", f"{_FORGE}{OWNER}/other.git")
    _git(host.repo, "remote", "add", "github", "https://github.com/org/repo.git")
    for target in (f"{_FORGE}{OWNER}/{REPO}.git", "../elsewhere", "other", "github"):
        assert main(["push", target, "feature/1-a"]) == 1, target
        err = capsys.readouterr().err
        assert "refused" in err, target
    assert host.net.runs == []
    assert fake.requests == []


def test_forge_push_url_that_differs_from_origin_refused(
    host: _Host, fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(host.repo, "remote", "set-url", "--push", "origin", f"{_FORGE}{OWNER}/other.git")
    assert main(["push", "origin", "feature/1-a"]) == 1
    assert "forge repository" in capsys.readouterr().err
    assert host.net.runs == []


def test_forge_push_url_on_github_refused(
    host: _Host, fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(host.repo, "remote", "set-url", "--push", "origin", "https://github.com/org/repo.git")
    assert main(["push", "origin", "feature/1-a"]) == 1
    assert "forge repository" in capsys.readouterr().err
    assert host.net.runs == []


def test_forge_origin_that_names_no_repository_refuses_a_push(
    host: _Host, fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(host.repo, "remote", "set-url", "origin", f"{_FORGE}just-an-org")
    assert main(["push", "origin", "feature/1-a"]) == 1
    assert "forge repository" in capsys.readouterr().err
    assert host.net.runs == []


# -- _forge_target asks the shared forge rule (issue #5889) -------------------


@pytest.mark.parametrize("answer", [True, False])
def test_forge_target_returns_the_shared_rule_for_the_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: bool
) -> None:
    calls: list[Path] = []

    def remote(repo_root: Path, **_kwargs: object) -> bool:
        calls.append(repo_root)
        return answer

    monkeypatch.setattr(forge_access, "forge_remote", remote)
    monkeypatch.chdir(tmp_path)
    assert vrg_git._forge_target("push", []) is answer
    assert calls == [Path.cwd()]
