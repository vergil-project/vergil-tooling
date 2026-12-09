"""Shared container logic for vrg-container-* commands."""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from vergil_tooling.lib.versions.resolve import Resolution

_GHCR = "ghcr.io/vergil-project"

VALID_PREFIXES: tuple[str, ...] = ("dev", "prod")

_DEFAULT_PREFIX = "prod"

# npm's global prefix on the vergil base images is ``/usr``, so ``npm root -g``
# is ``/usr/lib/node_modules``. A library baked there by a
# ``[container].build-command`` global install (``npm install -g <lib>``) is
# **not** on Node's default module-resolution path — a global install puts
# *executables* on ``PATH`` but does not put *libraries* on the ``require``
# search path — so ``require()`` / ``require.resolve()`` returns
# ``MODULE_NOT_FOUND`` unless ``NODE_PATH`` points at the global root. We expose
# it on the run path (below) so a baked library resolves out of the box. Two
# caveats worth knowing: ``NODE_PATH`` is honoured by CommonJS ``require`` only —
# ESM ``import`` ignores it — and a consumer can override the location by setting
# ``NODE_PATH`` in the host environment. (issue #2781, epic
# vergil-project/.github#291)
_NPM_GLOBAL_ROOT = "/usr/lib/node_modules"

# Container-local bytecode cache root, exported as ``PYTHONPYCACHEPREFIX`` on
# every container run so CPython (and pytest's assertion rewriter) never writes
# ``__pycache__`` into the bind-mounted ``/workspace``. Concurrent pytest-xdist
# writes over the macOS<->container mount left truncated ``.pyc`` files that a
# later run trusted (``EOFError: marshal data too short``, issue #3111). A prefix
# is preferred over ``PYTHONDONTWRITEBYTECODE``: workers in one run still share
# compiled bytecode, and any stale or corrupt ``.pyc`` already on the mount is
# ignored rather than read. ``/tmp`` lives in the container's own filesystem and
# is discarded with the ``--rm`` container.
PYCACHE_PREFIX = "/tmp/pycache"  # noqa: S108


def detect_runtime() -> str:
    """Return 'nerdctl' if available, else 'docker'."""
    if shutil.which("nerdctl"):
        return "nerdctl"
    if shutil.which("docker"):
        return "docker"
    print("ERROR: no container runtime found (need docker or nerdctl)", file=sys.stderr)
    raise SystemExit(1)


def in_dev_container() -> bool:
    """Return True when this process runs inside a dev container.

    The container marks itself with ``/.dockerenv``, or its root is an
    overlay mount in ``/proc/1/mountinfo``. A host without either returns
    False, and so does a host where ``/proc`` cannot be read.
    """
    if Path("/.dockerenv").exists():
        return True
    try:
        with Path("/proc/1/mountinfo").open() as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 5 and parts[4] == "/" and "overlay" in parts:
                    return True
    except OSError:
        pass
    return False


def _fallback_image(prefix: str) -> str:
    return f"{_GHCR}/{prefix}-base:latest"


def resolve_prefix(repo_root: Path, override: str | None = None) -> str:
    """Return the container image prefix (``dev`` or ``prod``) for *repo_root*.

    Every caller that picks a prefix goes through here, in this order: the
    *override* (the ``--prefix`` flag) when given; else ``[container].prefix``
    from the repo's ``vergil.toml``; else ``prod``. A repo with no ``vergil.toml``
    has no setting. An invalid *override* or configured value raises
    :class:`~vergil_tooling.lib.config.ConfigError` naming the value; a malformed
    ``vergil.toml`` raises from the config reader.
    """
    from vergil_tooling.lib.config import ConfigError, container_prefix

    if override is not None:
        if override not in VALID_PREFIXES:
            allowed = ", ".join(VALID_PREFIXES)
            msg = f"invalid prefix '{override}' (allowed: {allowed})"
            raise ConfigError(msg)
        return override
    return container_prefix(repo_root) or _DEFAULT_PREFIX


_MACHINE_TO_PLATFORM: dict[str, str] = {
    "arm64": "linux/arm64",
    "aarch64": "linux/arm64",
    "x86_64": "linux/amd64",
    "AMD64": "linux/amd64",
}


def container_platform() -> str:
    """Return the container ``--platform`` value for the host architecture."""
    return _MACHINE_TO_PLATFORM.get(platform.machine(), "linux/amd64")


# Keep backward-compatible alias
docker_platform = container_platform


class PackageJsonError(ValueError):
    """A ``package.json`` cannot be read, is not JSON, or is not a JSON object."""


def _package_json_error(path: Path, reason: str) -> PackageJsonError:
    return PackageJsonError(
        f"package.json at {path} cannot be parsed: {reason}. Fix: correct the JSON"
    )


def read_package_json(path: Path) -> dict[str, object]:
    """Return the parsed ``package.json`` at *path* as a JSON object.

    The one parser of ``package.json``. Raises :class:`PackageJsonError` naming
    the file and the failure when it is missing, cannot be read, is not JSON,
    or is not a JSON object (epic vergil-project/.github#1174, spec §6.7): a broken
    manifest is an error to fix, never "not TypeScript".
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        msg = f"package.json not found at {path}. Fix: create it"
        raise PackageJsonError(msg) from exc
    except OSError as exc:
        raise _package_json_error(path, exc.strerror or str(exc)) from exc
    except UnicodeDecodeError as exc:
        raise _package_json_error(path, f"not UTF-8 ({exc.reason})") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise _package_json_error(path, str(exc)) from exc
    if not isinstance(data, dict):
        reason = f"the top level is a JSON {type(data).__name__}, not an object"
        raise _package_json_error(path, reason)
    checked: dict[str, object] = data
    return checked


def report_package_json_error(exc: PackageJsonError) -> NoReturn:
    """Print ``ERROR: <message>`` for *exc* to stderr and exit 1.

    The one way a user-facing command reports a broken ``package.json``: the
    message names the file and the fix, and no traceback reaches the user.
    """
    print(f"ERROR: {exc}", file=sys.stderr)
    sys.exit(1)


def _package_json_has_typescript_dep(package_json: Path) -> bool:
    """Return True when *package_json* declares ``typescript`` as a devDependency.

    A plain ``package.json`` (any Node project) is not a TypeScript marker on its
    own — only the presence of the ``typescript`` devDependency is. A manifest
    that cannot be parsed raises :class:`PackageJsonError`.
    """
    dev_deps = read_package_json(package_json).get("devDependencies")
    return isinstance(dev_deps, dict) and "typescript" in dev_deps


def detect_language(repo_root: Path) -> str:
    """Detect the project language from repo contents.

    Raises :class:`PackageJsonError` when a ``package.json`` is present but
    cannot be parsed.
    """
    if (repo_root / "pyproject.toml").is_file():
        return "python"
    if (repo_root / "go.mod").is_file():
        return "go"
    if (repo_root / "Cargo.toml").is_file():
        return "rust"
    # C++ is identified by the pair: a CMakeLists.txt AND a Conan manifest
    # (spec vergil-project/.github#207 §3.3). Either marker alone is
    # insufficient — CMake is used far beyond Conan-managed C++ projects.
    if (repo_root / "CMakeLists.txt").is_file() and (
        (repo_root / "conanfile.py").is_file() or (repo_root / "conanfile.txt").is_file()
    ):
        return "cpp"
    # TypeScript is identified by a tsconfig.json, or a package.json that carries
    # a `typescript` devDependency (epic vergil-project/.github#284 §3.3). A plain
    # package.json alone (a JS-only Node project) must NOT misdetect as TypeScript.
    # The package.json is read first, whenever it exists, so a tsconfig.json
    # cannot hide one that does not parse (epic vergil-project/.github#1174
    # §6.7): that raises PackageJsonError.
    package_json = repo_root / "package.json"
    has_ts_dep = package_json.is_file() and _package_json_has_typescript_dep(package_json)
    if has_ts_dep or (repo_root / "tsconfig.json").is_file():
        return "typescript"
    return ""


def resolve_language(repo_root: Path) -> str:
    """Return the repo's language, preferring the *asserted* primary-language.

    The asserted ``[project].primary-language`` in ``vergil.toml`` wins over
    filesystem-marker detection so container/image selection matches the language
    ``vrg-validate`` runs its pipeline for. Falls back to :func:`detect_language`
    only when the repo asserts nothing (no ``vergil.toml`` or no
    ``primary-language``).

    This closes the bootstrap trap of issue #2858: a new C++ repo declares
    ``cpp`` but has none of its ``CMakeLists.txt``/``conanfile`` markers yet, so
    marker-only detection returned ``""`` and handed the repo the base image —
    which then failed the C++ validate pipeline with a missing toolchain
    (``FileNotFoundError: conan``). Selecting off the asserted language keeps the
    image and the validate pipeline agreed on one source of truth.

    Detection raises :class:`PackageJsonError` for a ``package.json`` that
    cannot be parsed; a declared language never reads it.
    """
    from vergil_tooling.lib.config import declared_primary_language

    return declared_primary_language(repo_root) or detect_language(repo_root)


def default_image(
    resolution: Resolution | None,
    *,
    fallback: bool = False,
    prefix: str = _DEFAULT_PREFIX,
) -> str:
    """Return the dev container image for a resolved repo.

    The image is ``<prefix>-<suffix>:<tag>`` for the resolution's primary
    version, both read from the published version window (epic
    vergil-project/.github#407): ``3.14`` is ``prod-python:3.14`` and
    ``clang-20`` is ``prod-cpp-clang:20``. There is no built-in default
    version; :func:`repo_resolution` produces the resolution.

    With no resolution (a repo with no language), the base image is returned
    when *fallback* is True, else ``""``.
    """
    if resolution is None:
        return _fallback_image(prefix) if fallback else ""
    suffix = resolution.primary_container_suffix
    return f"{_GHCR}/{prefix}-{suffix}:{resolution.primary_container_tag}"


def repo_resolution(repo_root: Path, lang: str) -> Resolution | None:
    """Resolve *repo_root*'s versions for the container language *lang*.

    *lang* is :func:`resolve_language`'s answer, so a language detected from
    the repo's files stands in when ``vergil.toml`` declares none. Raises
    :class:`~vergil_tooling.lib.versions.VersionsError` when the window cannot
    be loaded or the repo's pin is outside it; there is no fallback version.
    """
    from vergil_tooling.lib.versions.resolve import resolve_repo

    return resolve_repo(repo_root, language=lang or None)


def worktree_parent_gitdir(repo_root: Path) -> Path | None:
    """Return the parent repo's ``.git`` directory if *repo_root* is a worktree.

    A git worktree's ``.git`` is a one-line file pointing at the parent
    repo's ``<.git>/worktrees/<name>`` directory; the parent's ``.git``
    must be visible inside the container at the same absolute path for
    the pointer to resolve. The main worktree's ``.git`` is a directory,
    so this returns ``None`` for it.

    Returns ``None`` when the layout is unrecognized rather than raising
    — the caller falls back to the existing single-mount behavior so
    container launches do not regress on edge cases (issue #293).
    """
    marker = repo_root / ".git"
    if not marker.is_file():
        return None
    try:
        content = marker.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not content.startswith("gitdir:"):
        return None
    gitdir = Path(content.removeprefix("gitdir:").strip())
    if gitdir.parent.name != "worktrees":
        return None
    return gitdir.parent.parent


def workspace_mount_args(repo_root: Path) -> list[str]:
    """Return the workspace bind-mount + working dir, plus a fresh anonymous
    volume masking the venv for Python repos so in-container uv never rewrites
    the bind-mounted host .venv (#2473/#2495). Used by BOTH the run path and
    the cache-build path — one source of truth so a new mount site can't
    silently reintroduce the corruption."""
    args = ["-v", f"{repo_root}:/workspace", "-w", "/workspace"]
    if resolve_language(repo_root) == "python":
        args += ["-v", "/workspace/.venv"]
    return args


# Where a host ``VRG_VERSION_WINDOW`` file is bind-mounted in the container. The
# in-container resolver is pointed at this path, never at the host path, which
# the container cannot see (issue #3392).
VERSION_WINDOW_MOUNT = "/run/vergil/version-window.json"

# Host variables the env-prefixes passthrough never forwards, whatever the
# repo's ``[container].env-prefixes``. ``VRG_VERSION_WINDOW`` names a host path
# the container cannot see (it is rewritten to the mount instead). rustup's
# ``RUSTUP_TOOLCHAIN`` and ``RUSTUP_AUTO_INSTALL`` would override the image's
# toolchain pin, since a forwarded ``-e NAME`` beats the image's ``ENV``
# (epic vergil-project/.github#1095, spec §6.4). ``NODE_OPTIONS`` changes how
# Node runs, for example by preloading code (epic vergil-project/.github#1281,
# spec §6.3). The names are literal so this module keeps importing
# ``versions.window`` lazily.
NEVER_FORWARDED: frozenset[str] = frozenset(
    {"VRG_VERSION_WINDOW", "RUSTUP_TOOLCHAIN", "RUSTUP_AUTO_INSTALL", "NODE_OPTIONS"}
)

# Name prefixes the env-prefixes passthrough never forwards, each matched
# without regard to case: npm reads its ``npm_config_*`` environment
# configuration case-insensitively (``NPM_CONFIG_*`` too), and Corepack and
# Volta settings would pick another package manager or Node than the image's
# (epic vergil-project/.github#1281, spec §6.3). ``NODE_PATH`` and the other
# ``NODE_*`` names stay forwardable.
NEVER_FORWARDED_PREFIXES: tuple[str, ...] = ("npm_config_", "COREPACK_", "VOLTA_")

_RUST_TOOLCHAIN_REASON = "it would override the image's Rust toolchain"
_HOST_PATH_REASON = "it names a host path the container cannot see"
_NODE_REASON = "it would change how Node or npm behaves inside the container"

_WITHHELD_NAME_REASONS: dict[str, str] = {
    "VRG_VERSION_WINDOW": _HOST_PATH_REASON,
    "RUSTUP_TOOLCHAIN": _RUST_TOOLCHAIN_REASON,
    "RUSTUP_AUTO_INSTALL": _RUST_TOOLCHAIN_REASON,
    "NODE_OPTIONS": _NODE_REASON,
}


def withheld_reason(name: str) -> str | None:
    """Return why the env-prefixes passthrough withholds *name*, or ``None``.

    ``None`` means the passthrough may forward it. A name in
    :data:`NEVER_FORWARDED` is matched exactly; a prefix in
    :data:`NEVER_FORWARDED_PREFIXES` is matched without regard to case.
    """
    if name in NEVER_FORWARDED:
        return _WITHHELD_NAME_REASONS[name]
    folded = name.casefold()
    if folded.startswith(tuple(p.casefold() for p in NEVER_FORWARDED_PREFIXES)):
        return _NODE_REASON
    return None


def version_window_override(environ: Mapping[str, str] | None = None) -> Path | None:
    """Return the absolute host file named by ``VRG_VERSION_WINDOW``, or ``None``.

    The override is the one sanctioned replacement for the published window
    (epic vergil-project/.github#407, spec §6.2/§8.3), so a broken one fails
    loudly on the host rather than being dropped: an empty value, a path that
    is not an existing file, or a path the ``-v`` bind syntax cannot carry
    raises :class:`WindowError` naming the path. Unset returns ``None`` and the
    container fetches the published window as before.
    """
    from vergil_tooling.lib.versions.window import WINDOW_ENV, WindowError

    env = os.environ if environ is None else environ
    raw = env.get(WINDOW_ENV)
    if raw is None:
        return None
    if not raw:
        msg = f"{WINDOW_ENV} is set but empty. Fix: set it to a window.json path, or unset it"
        raise WindowError(msg)
    path = Path(raw).resolve()
    if not path.is_file():
        msg = (
            f"{WINDOW_ENV} names {path}, which is not an existing file. "
            f"Fix: point it at a window.json, or unset it to use the published window"
        )
        raise WindowError(msg)
    if ":" in str(path):
        msg = (
            f"{WINDOW_ENV} names {path}, whose ':' cannot be bind-mounted into the "
            f"container. Fix: copy the window.json to a path without ':'"
        )
        raise WindowError(msg)
    return path


def build_container_args(
    repo_root: Path,
    image: str,
    command: list[str],
    *,
    runtime: str = "docker",
    pull_policy: str = "always",
    env_prefixes: Sequence[str] = (),
    env_names: Sequence[str] = (),
    extra_env: Mapping[str, str] | None = None,
    version_window: Path | None = None,
    volumes: Sequence[str] = (),
) -> list[str]:
    """Build the container ``run`` argument list.

    *volumes* are extra ``-v`` specs (such as a bind mount
    ``/host/path:/container/path``), mounted after ``DOCKER_EXTRA_VOLUMES``.

    *env_names* are forwarded as bare ``-e NAME``: the runtime copies each value
    from its own environment, so a secret the caller placed there never appears
    in the argv (or in ``ps`` output). *extra_env* is set in the container as
    ``-e NAME=value`` after the env-prefixes passthrough, so it wins over a
    passed-through variable of the same name.

    *version_window* is a host ``window.json`` (see :func:`version_window_override`):
    it is bind-mounted read-only at :data:`VERSION_WINDOW_MOUNT` and
    ``VRG_VERSION_WINDOW`` is set to that mount.

    The env-prefixes passthrough never forwards a name in
    :data:`NEVER_FORWARDED`: ``VRG_VERSION_WINDOW``, so a host path cannot leak
    in; rustup's ``RUSTUP_TOOLCHAIN`` and ``RUSTUP_AUTO_INSTALL``, so the host
    cannot override the image's toolchain pin; and ``NODE_OPTIONS``. Nor does
    it forward a name starting with a prefix in
    :data:`NEVER_FORWARDED_PREFIXES` (``npm_config_``, ``COREPACK_``,
    ``VOLTA_``, without regard to case), so the host cannot change how Node or
    npm behaves inside the container. Each withheld name the repo's prefixes
    match prints one ``vrg-container-run: not forwarding <NAME> from the host:
    <reason>`` notice on stderr (see :func:`withheld_reason`). *env_names* and
    *extra_env* are not filtered.
    """
    from vergil_tooling.lib.versions.window import WINDOW_ENV

    network = os.environ.get("DOCKER_NETWORK", "")

    container_args = [runtime, "run", "--rm", f"--platform={container_platform()}"]
    if pull_policy != "never":
        container_args.append("--pull=always")

    # The workspace bind-mount, working dir, and the Python-gated `.venv` mask
    # come from one shared helper so the run path and the cache-build path
    # (container_cache.py) can never drift on venv protection (#2486/#2495).
    container_args.extend(workspace_mount_args(repo_root))

    # When repo_root is a git worktree, the worktree's `.git` is a file
    # pointing at <parent>/.git/worktrees/<name>. Mount the parent .git
    # at the same absolute path so the pointer resolves in-container.
    # Without this, every git command in the container fails (#293).
    parent_gitdir = worktree_parent_gitdir(repo_root)
    if parent_gitdir is not None:
        container_args.extend(["-v", f"{parent_gitdir}:{parent_gitdir}"])

    if network:
        container_args.extend(["--network", network])

    extra_volumes = os.environ.get("DOCKER_EXTRA_VOLUMES", "")
    if extra_volumes:
        for vol in extra_volumes.split(";"):
            vol = vol.strip()
            if vol:
                container_args.extend(["-v", vol])

    for vol in volumes:
        container_args.extend(["-v", vol])

    if env_prefixes:
        prefixes = tuple(env_prefixes)
        for name in os.environ:
            if not name.startswith(prefixes):
                continue
            reason = withheld_reason(name)
            if reason is None:
                container_args.extend(["-e", name])
            else:
                print(
                    f"vrg-container-run: not forwarding {name} from the host: {reason}",
                    file=sys.stderr,
                )

    if version_window is not None:
        container_args.extend(["-v", f"{version_window}:{VERSION_WINDOW_MOUNT}:ro"])
        container_args.extend(["-e", f"{WINDOW_ENV}={VERSION_WINDOW_MOUNT}"])

    for name in env_names:
        container_args.extend(["-e", name])

    for name, value in (extra_env or {}).items():
        container_args.extend(["-e", f"{name}={value}"])

    # uv's cache (`/root/.cache/uv`, container overlay fs) and the venv target
    # (`/workspace/.venv`, the bind-mounted repo) live on different filesystems,
    # so uv cannot hardlink and falls back to a full copy, printing a warning on
    # every install in every run. Pin the link mode to copy to suppress that
    # noise — uv already copies here, so this changes no behaviour. An explicit
    # host UV_LINK_MODE wins, so an operator can still override it. (#2461)
    uv_link_mode = os.environ.get("UV_LINK_MODE", "copy")
    container_args.extend(["-e", f"UV_LINK_MODE={uv_link_mode}"])

    # Keep Python bytecode off the bind mount (see PYCACHE_PREFIX, #3111). An
    # explicit non-empty host PYTHONPYCACHEPREFIX wins; an empty one would
    # disable the prefix and put bytecode back on the mount, so it falls back to
    # the default. This `-e NAME=value` is emitted after the env-prefixes
    # passthrough above, and the runtime applies the last `-e` for a name, so a
    # passthrough of the same variable cannot override the resolved value.
    pycache_prefix = os.environ.get("PYTHONPYCACHEPREFIX") or PYCACHE_PREFIX
    container_args.extend(["-e", f"PYTHONPYCACHEPREFIX={pycache_prefix}"])

    # Expose the npm global root on NODE_PATH so a library baked out-of-workspace
    # by a [container].build-command global install resolves via CommonJS
    # `require` at runtime (see _NPM_GLOBAL_ROOT). Gated on a declared
    # build-command so every repo that declares none is byte-for-byte unchanged.
    # An explicit host NODE_PATH wins, letting a consumer override the location.
    # This lives on the run path rather than being baked into the cached image
    # because nerdctl's `commit --change` supports only CMD/ENTRYPOINT, not ENV
    # (verified: `unknown change directive "ENV"`), so a commit-time ENV would not
    # be portable across the docker/nerdctl runtimes. (issue #2781)
    from vergil_tooling.lib.config import container_build_command

    if container_build_command(repo_root) is not None:
        node_path = os.environ.get("NODE_PATH", _NPM_GLOBAL_ROOT)
        container_args.extend(["-e", f"NODE_PATH={node_path}"])

    # Mount host git config so git identity is available in the container.
    gitconfig = Path.home() / ".gitconfig"
    if gitconfig.exists():
        container_args.extend(["-v", f"{gitconfig}:/root/.gitconfig:ro"])

    # Mount host SSH directory so git can authenticate for remote operations.
    ssh_dir = Path.home() / ".ssh"
    if ssh_dir.is_dir():
        container_args.extend(["-v", f"{ssh_dir}:/root/.ssh:ro"])

    container_args.append(image)
    container_args.extend(command)

    return container_args


# Keep backward-compatible alias for existing callers
def build_docker_args(
    repo_root: Path,
    image: str,
    command: list[str],
    *,
    pull_policy: str = "always",
    env_prefixes: Sequence[str] = (),
) -> list[str]:
    """Build the container ``run`` argument list (legacy alias)."""
    return build_container_args(
        repo_root,
        image,
        command,
        runtime="docker",
        pull_policy=pull_policy,
        env_prefixes=env_prefixes,
    )


def assert_runtime_available(runtime: str) -> None:
    """Exit with an error if the container runtime is not reachable."""
    try:
        result = subprocess.run(  # noqa: S603
            [runtime, "version"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
        if result.returncode != 0:
            _runtime_unavailable(runtime)
    except FileNotFoundError, subprocess.TimeoutExpired:
        _runtime_unavailable(runtime)


# Keep backward-compatible alias
def assert_docker_available() -> None:
    """Exit with an error if the Docker daemon is not reachable."""
    assert_runtime_available("docker")


def _runtime_unavailable(runtime: str) -> None:
    print(
        f"ERROR: {runtime} is not available. Ensure the container runtime is running.",
        file=sys.stderr,
    )
    sys.exit(1)
