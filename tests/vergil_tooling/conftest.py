"""Shared fixtures for the vergil_tooling tests.

**Hermetic identity.** The identity-mode resolver (``lib/identity_mode``)
consults, in order: the ``VRG_IDENTITY_MODE`` env var, the
``~/.config/vergil/identity-mode`` file, and ``~/.config/vergil/app.pem``. On an
*agent-provisioned* box those files exist and resolve to ``USER``, so a test
that does not explicitly choose a mode inherits the host's agent identity and
trips the human-maintainer guards in vrg-submit-pr / vrg-gh / release / audit —
even though it is green on CI and human dev boxes, where no such files exist.
Tests that *do* choose a mode neutralize only the env var (``delenv``), not the
file fallbacks, so they too break on agent boxes.

This autouse fixture points the two file signals at nonexistent paths and clears
the identity env vars, so resolution depends solely on what a test sets via
``VRG_IDENTITY_MODE`` (default: ``HUMAN``). It runs *before* any per-class
identity fixture, so a test that sets an agent/audit mode still wins. It does
**not** touch ``HOME``, so tests that assert on home-relative paths
(``test_vrg_vm``) are unaffected. The modules that exercise the resolver itself
(``test_identity_mode``, ``test_vrg_whoami``) manage their own signals, so they
opt out (see ``_RESOLVER_TEST_MODULES``).
"""

from __future__ import annotations

import fnmatch
import hashlib
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest

from tests.vergil_tooling.batch_repo import batch_repo as batch_repo
from vergil_tooling.bin import vrg_vm
from vergil_tooling.lib import (
    automation_identity,
    conan_token,
    forge_access,
    github,
    host_pins,
    identity_mode,
    local_settings,
    pr_path,
    progress,
    tooling_release,
    trusted_authors,
)
from vergil_tooling.lib.release_groups import record
from vergil_tooling.lib.release_lock import refs, status
from vergil_tooling.lib.versions import window
from vergil_tooling.lib.versions.resolve import Resolution

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

# Modules that test identity resolution directly and set the signals themselves.
_RESOLVER_TEST_MODULES = frozenset({"test_identity_mode", "test_vrg_whoami"})

# Modules whose callables a test must not leave replaced (see ``_github_leak_guard``).
_GUARDED_MODULES = (github, refs, status, pr_path, record, vrg_vm)


@pytest.fixture(autouse=True)
def _github_leak_guard() -> Iterator[None]:
    """Fail a test that leaves a callable replaced on a guarded module (#5299, #5465).

    The guarded modules are ``vergil_tooling.lib.github``, ``lib.release_lock.refs``,
    ``lib.release_lock.status``, ``lib.pr_path``, ``lib.release_groups.record`` and
    ``bin.vrg_vm``. A context-manager patch or mock in a fixture can exit in
    the wrong order relative to a test's own ``monkeypatch`` of the same name: the
    test's undo then restores the fixture's mock, and the replacement outlives the
    test on that pytest-xdist worker (#5465 was this, on ``refs.read_lock`` and
    ``pr_path.arm``). Use ``monkeypatch`` in fixtures instead. This guard must be
    set up before any fixture that requests ``monkeypatch``, so its teardown runs
    after every monkeypatch undo. Pytest sets up same-module autouse fixtures in
    alphabetical order, so the name sorts before ``_hermetic_identity``. Each leaked
    name is restored so it cannot cascade into later tests, then the test fails
    naming the module and the names.
    """
    before = {
        module: {name: value for name, value in vars(module).items() if callable(value)}
        for module in _GUARDED_MODULES
    }
    yield
    leaked: dict[str, list[str]] = {}
    for module, names in before.items():
        replaced = sorted(
            name for name, value in names.items() if vars(module).get(name) is not value
        )
        for name in replaced:
            setattr(module, name, names[name])
        if replaced:
            leaked[module.__name__] = replaced
    if leaked:
        pytest.fail(
            "the test left callables replaced on a guarded module (see _GUARDED_MODULES in "
            f"tests/vergil_tooling/conftest.py), as {{module: names}}: {leaked} (#5299, #5465)"
        )


@pytest.fixture(autouse=True)
def _hermetic_identity(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if request.module.__name__.rsplit(".", 1)[-1] in _RESOLVER_TEST_MODULES:
        return
    absent = tmp_path / "absent"
    monkeypatch.setattr(identity_mode, "_MODE_FILE", str(absent / "identity-mode"))
    monkeypatch.setattr(identity_mode, "_APP_KEY_FILE", str(absent / "app.pem"))
    monkeypatch.delenv("VRG_IDENTITY_MODE", raising=False)
    monkeypatch.delenv("VRG_APP_ID", raising=False)


_REPO_VERGIL = Path(__file__).resolve().parents[2] / ".vergil"


def _resolves_to_repo_vergil(repo_root: Path) -> bool:
    """Whether a run log rooted at *repo_root* would land in the repository's own ``.vergil/``."""
    return (repo_root / ".vergil").resolve() == _REPO_VERGIL.resolve()


@pytest.fixture(autouse=True)
def _run_log_write_guard(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[list[str]]:
    """Fail a test whose run log would be written under the repo's own ``.vergil/``.

    The directory holds the genuine run logs (release, finalize, submit) that
    release checks read as evidence, so a test must root its run logs at
    ``tmp_path``, never at the clone it runs in. The guard wraps
    ``progress.RunLog.__init__``, the write site, and refuses before anything is
    written. It does not snapshot the directory: other processes (vrg-finalize-pr,
    vrg-validate) write there legitimately while the suite runs.

    A refusal raises ``AssertionError`` and is also recorded, so a caller that
    swallows the error still fails the test at teardown.
    """
    offenders: list[str] = []
    original = progress.RunLog.__init__

    def guarded(
        self: progress.RunLog, command: str, repo_root: Path, *, header: str | None = None
    ) -> None:
        if _resolves_to_repo_vergil(Path(repo_root)):
            path = (Path(repo_root) / ".vergil").resolve()
            message = (
                f"{request.node.nodeid}: the test wrote a run log for {command!r} under the "
                f"repository's .vergil/ ({path}); point its run log at tmp_path"
            )
            offenders.append(message)
            raise AssertionError(message)
        original(self, command, repo_root, header=header)

    monkeypatch.setattr(progress.RunLog, "__init__", guarded)
    yield offenders
    assert not offenders, "; ".join(offenders)


# Cleared for every test: the CI job's GitHub Actions environment, and the
# trusted-authors variables an Actions job (or an automation ops job) carries.
_ACTIONS_ENV_VARS = (
    trusted_authors.GITHUB_ACTIONS_ENV,
    trusted_authors.ACTIONS_ENV,
    automation_identity.AUTOMATION_ENV,
)


@pytest.fixture(autouse=True)
def _hermetic_actions_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run every test outside GitHub Actions unless it sets the variables itself.

    Under ``GITHUB_ACTIONS=true`` the trust layer reports skipped items as
    counts, not per-item lines, and reads the trusted authors from
    ``$VRG_TRUSTED_AUTHORS``; with ``$VRG_AUTOMATION_APP`` set, every identity
    resolution calls GitHub (#5087). The CI job sets ``GITHUB_ACTIONS``, so a
    test that inherited it would pass on a developer box and fail in CI. A test
    of the Actions behaviour sets the variables it needs with
    ``monkeypatch.setenv``.
    """
    for name in _ACTIONS_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _hermetic_host_pins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the host-local vrg-host pins file at a per-test path.

    ``host_pins.default_pins_path()`` resolves under the real ``~/.config``;
    no test may read or write a developer's actual pins. Tests that exercise
    the real resolver import it before this fixture patches the module.
    """
    monkeypatch.setattr(
        host_pins, "default_pins_path", lambda: tmp_path / "vergil-config" / "host-pins.toml"
    )


@pytest.fixture(autouse=True)
def _hermetic_conan_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the Conan audit token file sources at absent per-test paths.

    ``vrg-container-run`` resolves the token from ``~/.config/vergil/conan.env``
    and ``identities.toml`` (#2902); no test may read a developer's or agent
    VM's real token. ``test_conan_token`` captures the real locators at import,
    before this fixture patches the module.
    """
    absent = tmp_path / "absent-conan"
    monkeypatch.setattr(conan_token, "conan_env_path", lambda: absent / "conan.env")
    monkeypatch.setattr(conan_token, "identities_path", lambda: absent / "identities.toml")
    monkeypatch.delenv(conan_token.CONAN_AUDIT_TOKEN_ENV, raising=False)


@pytest.fixture(autouse=True)
def _hermetic_gh_version(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip the host's gh version check in every library gh call.

    :func:`github.require_gh` reads the gh on PATH and a cache under
    ``~/.cache`` (#5046); no test may depend on the host's gh or write a
    developer's cache. Tests mock the gh calls themselves. ``test_github_gh_version``
    captures the real check at import, before this fixture patches the module.
    """
    monkeypatch.setattr(github, "require_gh", lambda: None)


# Modules whose tests need the real ``forge_access.forge_remote``: they fake a
# forge clone themselves, or test the forge rule (see ``_no_forge_clone``).
_REAL_FORGE_REMOTE_MODULES = frozenset(
    {
        "test_forge_access",
        "test_github_forge_refusal",
        "test_vrg_git_forge",
        "test_vrg_hook_guard",
    }
)


@pytest.fixture(autouse=True)
def _no_forge_clone(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every test's cwd a GitHub clone, whatever machine runs the suite (epic #2172).

    :func:`github.refuse_in_forge_clone` asks :func:`forge_access.forge_remote`
    whether the cwd's ``origin`` is on the local forge. A developer machine, or a
    post-cutover forge clone, would otherwise make the existing suite refuse
    GitHub calls. This patches ``forge_remote`` to ``False`` for every test except
    the modules in ``_REAL_FORGE_REMOTE_MODULES``, which set up a real forge clone.
    """
    if request.module.__name__.rsplit(".", 1)[-1] in _REAL_FORGE_REMOTE_MODULES:
        return
    monkeypatch.setattr(forge_access, "forge_remote", lambda *_args, **_kwargs: False)


FIXTURE_WINDOW = Path(__file__).parent / "fixtures" / "versions" / "window.json"


@pytest.fixture(autouse=True)
def _hermetic_version_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve CI versions against a fixture window, never the network.

    The resolver reads the published window over HTTP unless
    ``VRG_VERSION_WINDOW`` names a file (epic vergil-project/.github#407). The
    fixture is a copy of the schema-1 window vergil-containers publishes at
    v2.1. Tests of the fetch path pass their own ``env`` and ``fetch``.
    """
    monkeypatch.setenv(window.WINDOW_ENV, str(FIXTURE_WINDOW))


# The release tags the hermetic vergil-tooling repository lists.
FIXTURE_TOOLING_RELEASES = ("v2.0.6", "v2.0.7", "v2.1.9")


def fixture_tooling_sha(tag: str) -> str:
    """The commit SHA the fixture listing gives release *tag* (stable, per tag)."""
    return hashlib.sha1(f"commit {tag}".encode()).hexdigest()  # noqa: S324 - a fixture id


def _newest_on_each_line(releases: tuple[str, ...]) -> dict[str, str]:
    """Each ``vX.Y`` line of *releases* mapped to its newest ``vX.Y.Z`` (as promoted)."""
    newest: dict[str, str] = {}
    for tag in releases:
        line, patch = tag.rsplit(".", 1)
        if line not in newest or int(patch) > int(newest[line].rsplit(".", 1)[1]):
            newest[line] = tag
    return newest


def fixture_ls_remote(
    releases: tuple[str, ...] = FIXTURE_TOOLING_RELEASES,
    lines: Mapping[str, str] | None = None,
) -> Callable[[str, str], str]:
    """A ``git ls-remote --tags`` stand-in listing *releases* as annotated tags.

    Each tag lists twice, as ``git ls-remote`` lists an annotated tag: its tag
    object, then the peeled ``^{}`` line with the commit
    (:func:`fixture_tooling_sha`). Each rolling line tag in *lines* (``vX.Y``
    to the release it names; by default each line's newest release, as
    ``vrg-promote`` leaves it) lists as that release's tag object and commit,
    as a promote pushes it. Only the tags matching the pattern are listed.
    """
    rolling = _newest_on_each_line(releases) if lines is None else dict(lines)

    def ls_remote(_url: str, pattern: str) -> str:
        listed = []
        for name, release in [*((t, t) for t in releases), *rolling.items()]:
            ref = f"refs/tags/{name}"
            if fnmatch.fnmatchcase(ref, pattern):
                tag_object = hashlib.sha1(f"tag {release}".encode()).hexdigest()  # noqa: S324
                listed += [f"{tag_object}\t{ref}", f"{fixture_tooling_sha(release)}\t{ref}^{{}}"]
        return "".join(f"{line}\n" for line in listed)

    return ls_remote


@pytest.fixture(autouse=True)
def _hermetic_tooling_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve a vergil-tooling line pin against a fixture listing, never the network.

    A cache key names the release a line pin resolves to, and its commit, read
    with ``git ls-remote`` (#4550, epic vergil-project/.github#1350). Here the
    listing holds :data:`FIXTURE_TOOLING_RELEASES`, so ``v2.0`` resolves to
    ``v2.0.7``. Tests of the listing itself pass their own ``ls_remote``.
    """
    monkeypatch.setattr(tooling_release, "_ls_remote", fixture_ls_remote())


@pytest.fixture(autouse=True)
def _hermetic_local_settings(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep the local-settings guard off the developer's real checkout.

    ``vrg-commit``, ``report-ready`` and ``vrg-container-run`` call
    ``local_settings.enforce(Path.cwd())`` (epic vergil-project/.github#558).
    Under pytest the CWD is this repo, so a stray ``.claude/settings.local.json``
    in the developer's checkout would change unrelated tests' outcomes. Treat
    every repo as out of scope; ``test_local_settings`` tests the real check,
    and each caller's guard test opts back in with
    :func:`local_settings_violation`.
    """
    if request.module.__name__.rsplit(".", 1)[-1] == "test_local_settings":
        return
    monkeypatch.setattr(local_settings, "in_scope", lambda _cwd: False)


def local_settings_violation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make the guard see one non-empty local-settings copy; return its path."""
    path = tmp_path / "main-checkout" / ".claude" / "settings.local.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"permissions": {"allow": ["Bash(rm *)"]}}\n')
    monkeypatch.setattr(local_settings, "in_scope", lambda _cwd: True)
    monkeypatch.setattr(local_settings, "local_settings_paths", lambda _cwd: ([path], []))
    return path


def window_default_resolution(_repo_root: Path, lang: str) -> Resolution | None:
    """A stand-in for ``container.repo_resolution`` that needs no ``vergil.toml``.

    It resolves *lang* as an unpinned app would, to the newest version of the
    language's first fixture-window family (``python`` -> ``3.14``, ``cpp`` ->
    ``clang-20``), so container tests that only drop a language marker still get
    a real image. Tests of resolution itself use the real function.
    """
    if not lang:
        return None
    family = window.load_window("v2.1", env={window.WINDOW_ENV: str(FIXTURE_WINDOW)}).languages[
        lang
    ][0]
    newest = family.versions[0]
    token = family.token(newest)
    return Resolution(
        language=lang,
        kind="app",
        versions=(token,),
        primary=token,
        container_tags={token: newest.version},
        container_suffixes={token: family.key},
    )


@dataclass
class FakeApp:
    """A configured GitHub App with fake installations, for token-scoping tests.

    ``installations`` maps owner -> installation ID; ``cwd_org`` is what the
    cwd git remote resolves to (``None`` = outside any GitHub checkout). Every
    minted token is ``ghs_fake_<owner>``, so :meth:`token_owner` reports which
    installation the current context's ``gh`` calls would run under.
    ``clone_orgs`` maps a checkout path -> owner for ``detect_org(cwd=...)``;
    an unlisted path resolves to ``None`` (no GitHub remote).
    """

    installations: dict[str, str] = field(
        default_factory=lambda: {"target-org": "101", "cwd-org": "202"}
    )
    cwd_org: str | None = None
    clone_orgs: dict[str, str] = field(default_factory=dict)

    @staticmethod
    def token_owner() -> str:
        """Owner whose installation minted the token ``_gh_env`` hands to ``gh`` now."""
        env = github._gh_env()
        assert env is not None
        return env["GH_TOKEN"].removeprefix("ghs_fake_")


@pytest.fixture
def forge_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point ``Path.home()`` at a fake home whose ``services-forge-origin`` names the forge.

    The forge origin is ``http://forge.home.arpa:3300/``. Returns the fake home, so a
    test never reads or depends on the developer's real ``~/.config``.
    """
    home = tmp_path / "forge-home"
    config = home / ".config" / "vergil"
    config.mkdir(parents=True)
    (config / "services-forge-origin").write_text("http://forge.home.arpa:3300/\n")
    monkeypatch.setattr(Path, "home", lambda: home)
    return home


@pytest.fixture
def fake_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeApp:
    """Put ``lib.github`` in App mode against :class:`FakeApp` installations.

    Only the network edges are faked (JWT signing, the installations listing,
    the token exchange, and cwd org detection); the real token selection in
    ``get_installation_token`` / ``_gh_env`` / ``target_org`` runs unchanged.
    """
    app = FakeApp()

    def _jwt_api_request(endpoint: str, _jwt: str, *, method: str = "GET") -> dict[str, str]:
        assert method == "POST"
        installation_id = endpoint.split("/")[3]  # /app/installations/<id>/access_tokens
        owner = {iid: org for org, iid in app.installations.items()}[installation_id]
        return {"token": f"ghs_fake_{owner}"}

    monkeypatch.setattr(github, "_load_app_config", lambda: ("12345", tmp_path / "app.pem"))
    monkeypatch.setattr(github, "_generate_jwt", lambda _app_id, _key: "fake-jwt")
    monkeypatch.setattr(github, "_resolve_installations", lambda _jwt: dict(app.installations))
    monkeypatch.setattr(github, "_jwt_api_request", _jwt_api_request)
    monkeypatch.setattr(
        github,
        "detect_org",
        lambda *, cwd=None: app.cwd_org if cwd is None else app.clone_orgs.get(str(cwd)),
    )
    monkeypatch.setattr(github, "_token_cache", {})
    monkeypatch.setattr(github, "_warned_no_installation", set())
    return app


def shell_transport(home: Path, fake_bin: Path | None = None) -> MagicMock:
    """A Transport double that runs the guest commands in a real local bash.

    ``~`` and ``$HOME`` are *home*; *fake_bin*, when given, is first on ``PATH``
    so a test can shadow a guest command with one that fails (see
    :func:`failing_command`).
    """
    path = "/usr/bin:/bin" if fake_bin is None else f"{fake_bin}:/usr/bin:/bin"
    env = {"HOME": str(home), "PATH": path}

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(list(args), capture_output=True, text=True, check=True, env=env)  # noqa: S603

    def pipe(cmd: str, input_data: str) -> None:
        subprocess.run(  # noqa: S603
            ["bash", "-c", cmd],  # noqa: S607
            input=input_data,
            capture_output=True,
            text=True,
            check=True,
            env=env,
        )

    t = MagicMock()
    t.run.side_effect = run
    t.pipe.side_effect = pipe
    return t


def failing_command(fake_bin: Path, name: str) -> None:
    """Put a *name* in *fake_bin* that writes a fragment to stdout, then fails.

    Shadowing ``cat``, ``chmod`` or ``mv`` with it breaks an atomic write part-way.
    """
    fake_bin.mkdir(exist_ok=True)
    fake = fake_bin / name
    fake.write_text("#!/bin/sh\nprintf partial\nexit 1\n")
    fake.chmod(0o755)
