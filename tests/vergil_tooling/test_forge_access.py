from __future__ import annotations

import ast
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from vergil_tooling.lib import forge_access, github, github_remote

if TYPE_CHECKING:
    from types import ModuleType


def test_paths_are_under_the_vergil_config_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert forge_access.services_hosts_path() == tmp_path / ".config/vergil/services-hosts"
    assert (
        forge_access.services_forge_origin_path()
        == tmp_path / ".config/vergil/services-forge-origin"
    )


def test_origin_read(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    origin.write_text("http://forge.home.arpa:3300/\n")
    assert forge_access.read_forge_origin(origin) == "http://forge.home.arpa:3300/"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "http://forge.home.arpa/\n",
        "http://forge.home.arpa:3300\n",
        "https://forge.home.arpa:3300/\n",
        "http://forge.home.arpa:3300/\nhttp://forge.home.arpa:3300/\n",
    ],
)
def test_origin_refused_naming_the_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    origin = tmp_path / "origin"
    origin.write_text(text)
    with pytest.raises(SystemExit) as exc:
        forge_access.read_forge_origin(origin)
    assert exc.value.code == 1
    assert str(origin) in capsys.readouterr().err


def test_unreadable_origin_refused_naming_the_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "missing"
    with pytest.raises(SystemExit) as exc:
        forge_access.read_forge_origin(missing)
    assert exc.value.code == 1
    assert str(missing) in capsys.readouterr().err


def test_port_defaults_when_no_origin_is_recorded(tmp_path: Path) -> None:
    assert forge_access.forge_port(tmp_path / "absent") == 3300


def test_port_read_from_the_origin(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    origin.write_text("http://forge.home.arpa:3443/\n")
    assert forge_access.forge_port(origin) == 3443


def test_port_of_a_malformed_origin_is_refused(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    origin.write_text("nonsense\n")
    with pytest.raises(SystemExit):
        forge_access.forge_port(origin)


def test_in_guest_true_only_with_fingerprint_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "vm-spec.fingerprint"
    monkeypatch.setattr(forge_access, "GUEST_MARKER", marker)
    assert forge_access.in_guest() is False
    marker.write_text("abc\n")
    assert forge_access.in_guest() is True


@pytest.mark.parametrize(
    ("url", "origin"),
    [
        ("http://forge.home.arpa:3300/vergil-project/x.git", "http://forge.home.arpa:3300/"),
        ("http://forge.home.arpa:3443/", "http://forge.home.arpa:3443/"),
        ("https://forge.home.arpa:3300/x.git", None),
        ("http://forge.home.arpa/x.git", None),
        ("https://github.com/o/r.git", None),
        ("", None),
    ],
)
def test_origin_of_a_url_is_its_forge_origin_or_none(url: str, origin: str | None) -> None:
    assert forge_access.origin_of(url) == origin


def test_guest_marker_is_the_file_vrg_vm_stamps() -> None:
    assert Path("/etc/vergil/vm-spec.fingerprint") == forge_access.GUEST_MARKER


def test_token_paths_are_under_the_vergil_config_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert forge_access.guest_token_path() == tmp_path / ".config/vergil/forge-token"
    assert forge_access.human_token_path() == tmp_path / ".config/vergil/forge-human-token"


# -- forge_origin_for / forge_remote / forge_repo (epic #2172, task 5) ---------

_FORGE = "http://forge.home.arpa:3300/"


def _repo(path: Path, **remotes: str) -> Path:
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    for name, url in remotes.items():
        subprocess.run(["git", "-C", str(path), "remote", "add", name, url], check=True)
    return path


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "gitconfig").write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    home = tmp_path / "home"
    (home / ".config" / "vergil").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    return home


def _write_origin(home: Path, text: str = _FORGE + "\n") -> None:
    (home / ".config" / "vergil" / "services-forge-origin").write_text(text)


def test_forge_remote_true_for_a_forge_origin(home: Path, tmp_path: Path) -> None:
    _write_origin(home)
    repo = _repo(tmp_path / "r", origin=f"{_FORGE}org/repo.git")
    assert forge_access.forge_remote(repo) is True
    assert forge_access.forge_origin_for(repo) == _FORGE


def test_forge_remote_false_for_a_github_origin(home: Path, tmp_path: Path) -> None:
    _write_origin(home)
    repo = _repo(tmp_path / "r", origin="https://github.com/org/repo.git")
    assert forge_access.forge_remote(repo) is False
    assert forge_access.forge_origin_for(repo) is None


def test_github_remote_named_github_is_ignored(home: Path, tmp_path: Path) -> None:
    _write_origin(home)
    repo = _repo(
        tmp_path / "r", origin=f"{_FORGE}org/repo.git", github="https://github.com/org/repo.git"
    )
    assert forge_access.forge_remote(repo) is True


def test_only_origin_counts(home: Path, tmp_path: Path) -> None:
    _write_origin(home)
    repo = _repo(
        tmp_path / "r", origin="https://github.com/org/repo.git", forge=f"{_FORGE}org/repo.git"
    )
    assert forge_access.forge_remote(repo) is False


def test_missing_origin_file_is_not_forge_remote(home: Path, tmp_path: Path) -> None:
    repo = _repo(tmp_path / "r", origin=f"{_FORGE}org/repo.git")
    assert forge_access.forge_remote(repo) is False
    assert forge_access.configured_forge_origin() is None


def test_malformed_origin_file_still_exits_one(
    home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_origin(home, "nonsense\n")
    repo = _repo(tmp_path / "r", origin=f"{_FORGE}org/repo.git")
    with pytest.raises(SystemExit) as exc:
        forge_access.forge_remote(repo)
    assert exc.value.code == 1
    assert "services-forge-origin" in capsys.readouterr().err


def test_repo_without_origin_is_not_forge_remote(home: Path, tmp_path: Path) -> None:
    _write_origin(home)
    assert forge_access.forge_remote(_repo(tmp_path / "r")) is False


def test_directory_outside_any_repo_is_not_forge_remote(home: Path, tmp_path: Path) -> None:
    _write_origin(home)
    plain = tmp_path / "plain"
    plain.mkdir()
    assert forge_access.forge_remote(plain) is False


def test_other_git_failure_is_raised(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_origin(home)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **_k: subprocess.CompletedProcess(a, 1, stdout="", stderr="boom"),
    )
    with pytest.raises(subprocess.CalledProcessError):
        forge_access.forge_remote(tmp_path)


@pytest.mark.parametrize(
    ("url", "repo"),
    [
        (f"{_FORGE}org/repo.git", "org/repo"),
        (f"{_FORGE}org/repo", "org/repo"),
        (f"{_FORGE}org/repo/", "org/repo"),
        (f"{_FORGE}org/re.po-x_1.git", "org/re.po-x_1"),
        (f"{_FORGE}org", None),
        (f"{_FORGE}org/repo/extra", None),
        (f"{_FORGE}org/../repo", None),
        (f"{_FORGE}org/repo?x=1", None),
        (f"{_FORGE}.git", None),
        ("http://forge.home.arpa:33001/org/repo", None),
        ("https://github.com/org/repo.git", None),
        ("/some/path/org/repo", None),
    ],
)
def test_forge_repo_names_the_owner_and_repo_or_none(url: str, repo: str | None) -> None:
    assert forge_access.forge_repo(url, _FORGE) == repo


# -- forge_remote(strict=True): a git failure is not "no origin" (issue #5889) --


def test_strict_directory_outside_any_repo_raises(home: Path, tmp_path: Path) -> None:
    _write_origin(home)
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(subprocess.CalledProcessError) as exc:
        forge_access.forge_remote(plain, strict=True)
    assert exc.value.returncode == 128


def test_strict_broken_gitdir_raises(home: Path, tmp_path: Path) -> None:
    _write_origin(home)
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / ".git").write_text("gitdir: " + str(tmp_path / "no-such-gitdir") + "\n")
    with pytest.raises(subprocess.CalledProcessError):
        forge_access.forge_remote(broken, strict=True)


def test_strict_repo_without_origin_is_not_forge_remote(home: Path, tmp_path: Path) -> None:
    _write_origin(home)
    assert forge_access.forge_remote(_repo(tmp_path / "r"), strict=True) is False


def test_strict_forge_origin_is_forge_remote(home: Path, tmp_path: Path) -> None:
    _write_origin(home)
    repo = _repo(tmp_path / "r", origin=f"{_FORGE}org/repo.git")
    assert forge_access.forge_remote(repo, strict=True) is True


# -- origin_repo ----------------------------------------------------------------


def test_origin_repo_names_a_github_remote_with_no_forge_configured(home: Path) -> None:
    assert forge_access.origin_repo("https://github.com/org/repo.git") == "org/repo"
    assert forge_access.origin_repo("git@github.com:Org/Plugin.git") == "Org/Plugin"
    assert forge_access.origin_repo("http://elsewhere.example/org/repo") is None


def test_origin_repo_forge_url_with_no_forge_configured_is_none(home: Path) -> None:
    assert forge_access.origin_repo(f"{_FORGE}org/repo.git") is None


def test_origin_repo_names_a_forge_remote_once_a_forge_is_configured(home: Path) -> None:
    _write_origin(home)
    assert forge_access.origin_repo(f"{_FORGE}org/repo.git") == "org/repo"
    assert forge_access.origin_repo(f"{_FORGE}org/repo.git\n") == "org/repo"
    assert forge_access.origin_repo(f" {_FORGE}org/repo \n") == "org/repo"


@pytest.mark.parametrize(
    "url",
    [
        "http://elsewhere.example/org/repo",
        "https://gitlab.com/org/repo.git",
        "http://forge.home.arpa:3301/org/repo.git",  # a different port is another host
        f"{_FORGE}org",  # one segment names no repository
        f"{_FORGE}org/repo/extra",
    ],
)
def test_origin_repo_is_none_for_a_url_that_names_no_forge_repo(home: Path, url: str) -> None:
    _write_origin(home)
    assert forge_access.origin_repo(url) is None


# -- import graph (#5979) -------------------------------------------------------


def _module_level_imports(module: ModuleType) -> set[str]:
    """The modules *module* imports at load time: each ``import`` and ``from`` target.

    Only top-level statements are read, so an import inside a function is not
    counted. A ``from pkg import name`` contributes both ``pkg`` and ``pkg.name``,
    since ``name`` may be a submodule.
    """
    tree = ast.parse(Path(str(module.__file__)).read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def test_forge_access_and_github_do_not_import_each_other() -> None:
    assert "vergil_tooling.lib.github" not in _module_level_imports(forge_access)
    assert "vergil_tooling.lib.forge_access" in _module_level_imports(github)


def test_github_remote_is_a_leaf_of_the_import_graph() -> None:
    imports = _module_level_imports(github_remote)
    assert not any(name.split(".")[0] == "vergil_tooling" for name in imports)


def test_github_reexports_the_remote_parser() -> None:
    assert github.github_remote_repo is github_remote.github_remote_repo
    assert github.is_github_url is github_remote.is_github_url
