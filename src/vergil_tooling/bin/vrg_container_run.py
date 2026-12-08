"""Run an arbitrary command inside a dev container.

Auto-detects the project language to select a default container image.
When the repo has no language (none declared in ``vergil.toml`` and none
detected) and DOCKER_DEV_IMAGE is not set, the image is
``<prefix>-base:latest``: ``prod-base:latest`` by default, or the repo's
``[container].prefix`` when set; ``--prefix`` overrides both.  The command to run is taken
from CLI arguments after ``--``.
"""

from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from vergil_tooling.lib import conan_token, git, local_settings, platform_env, trivy_scan
from vergil_tooling.lib.cache_space import CacheSpaceError
from vergil_tooling.lib.cli import cli_main
from vergil_tooling.lib.config import (
    DEFAULT_VALIDATION_COMMAND,
    TEST_CONTEXT_ENV,
    TEST_WORKERS_ENV,
    ConfigError,
    container_env_prefixes,
    validation_container_command,
)
from vergil_tooling.lib.container import (
    VALID_PREFIXES,
    PackageJsonError,
    assert_runtime_available,
    build_container_args,
    default_image,
    detect_runtime,
    repo_resolution,
    report_package_json_error,
    resolve_language,
    resolve_prefix,
    version_window_override,
)
from vergil_tooling.lib.container_cache import ensure_cached_image
from vergil_tooling.lib.process import exec_replace
from vergil_tooling.lib.tooling_release import ToolingResolveError
from vergil_tooling.lib.versions import VersionsError
from vergil_tooling.lib.versions.extensions import container_env

if TYPE_CHECKING:
    from vergil_tooling.lib.versions.resolve import Resolution

# When the in-container command is the validation entry point, rewrite it using
# the target repo's [validation].container-command override (issue #1433). This
# lets the fleet-wide `vrg-container-run -- vrg-validate` keep working in repos
# that need a different activation (e.g. the self-repo's "uv run vrg-validate"),
# regardless of which repo the invoking agent's session started in.
_VALIDATION_ENTRY = DEFAULT_VALIDATION_COMMAND

_USAGE = """\
usage: vrg-container-run [--prefix <dev|prod>] [--] <command> [args...]

Run a command inside the project's dev container.

The project language is auto-detected to select the right container image.
A repo with no language uses <prefix>-base:latest: prod-base:latest by
default, or dev-base:latest with --prefix dev.

options:
  -h, --help              show this help message and exit
  --prefix <dev|prod>     image prefix (default: the repo's [container].prefix
                          in vergil.toml, else prod)

environment variables:
  DOCKER_DEV_IMAGE        override the auto-detected container image
  DOCKER_NETWORK          join a Docker network (e.g. for integration tests)
  VRG_DOCKER_INSTALL_TAG   override the vergil-tooling version tag from vergil.toml
                          (an exact vX.Y.Z needs no network lookup)
  PYTHONPYCACHEPREFIX     container bytecode cache root (default: /tmp/pycache,
                          keeping __pycache__ off the bind-mounted repo)
  CONAN_AUDIT_PROVIDER_TOKEN_CONANCENTER
                          cpp repos only: the ConanCenter audit token. When
                          unset, it is read from ~/.config/vergil/conan.env,
                          then from conan_audit_token_path in
                          ~/.config/vergil/identities.toml, and forwarded
  VRG_VERSION_WINDOW      a local window.json to resolve versions from instead of
                          the published window; checked on the host, mounted
                          read-only and pointed at inside the container
  VRG_TEST_WORKERS        override the test worker count ("auto" or N) on this
                          machine; forwarded into the container
  VRG_TEST_CONTEXT        override the validation context that selects a
                          [test.<context>] worker count (default: ci on GitHub
                          Actions, else the vrg-whoami --platform token)

mounts:
  $XDG_CACHE_HOME/vergil/trivy (default ~/.cache/vergil/trivy)
                          created if missing and bind-mounted at
                          /var/cache/vergil/trivy (VRG_TRIVY_CACHE_DIR): the
                          vulnerability database vrg-validate's trivy stage
                          caches between runs, outside the working tree

examples:
  vrg-container-run -- uv run vrg-validate
  vrg-container-run --prefix dev -- vrg-validate
  vrg-container-run -- uv run pytest tests/
  DOCKER_DEV_IMAGE=custom:img vrg-container-run -- make build
"""


@cli_main
def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]

    # Split on -- separator
    if "--" in args:
        idx = args.index("--")
        pre_separator = args[:idx]
        command = args[idx + 1 :]
    else:
        pre_separator = args
        command = args

    if {"-h", "--help"} & set(pre_separator):
        print(_USAGE, end="")
        return 0

    flag_prefix: str | None = None
    if "--prefix" in pre_separator:
        pi = pre_separator.index("--prefix")
        if pi + 1 >= len(pre_separator):
            print("error: --prefix requires a value (dev or prod)", file=sys.stderr)
            return 1
        flag_prefix = pre_separator[pi + 1]
        if flag_prefix not in VALID_PREFIXES:
            allowed = ", ".join(sorted(VALID_PREFIXES))
            print(f"error: invalid prefix '{flag_prefix}' (allowed: {allowed})", file=sys.stderr)
            return 1

    if not command:
        print("error: no command specified", file=sys.stderr)
        return 1

    # Local-settings guard (epic vergil-project/.github#558), on the host before
    # any container starts: inside one, the main checkout's working tree and the
    # identity signals are invisible, so this covers every containerised run.
    if local_settings.enforce(Path.cwd()) != 0:
        return 1

    runtime = detect_runtime()
    repo_root = git.repo_root()
    _warn_if_not_repo_root(Path.cwd(), repo_root)
    try:
        prefix = resolve_prefix(repo_root, flag_prefix)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    try:
        lang = resolve_language(repo_root)
    except PackageJsonError as exc:
        report_package_json_error(exc)
    command = _apply_validation_override(command, repo_root)

    # Check the explicit window override before any image work: it must reach
    # the container or stop the run, never be silently dropped (#3392).
    try:
        version_window = version_window_override()
    except VersionsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    # Resolve before any image work, so a broken token file fails fast.
    try:
        conan_status, token_names = _inject_conan_audit_token(lang)
    except conan_token.ConanTokenError as exc:
        print(f"error: Conan audit token: {exc}", file=sys.stderr)
        return 1

    env_image = os.environ.get("DOCKER_DEV_IMAGE")
    resolution: Resolution | None = None
    if env_image:
        image = env_image
        image_source = "env"
    else:
        # The container version is the resolver's primary version, read from the
        # published window at the repo's Vergil ref — the same resolution CI
        # uses. There is no tooling-side default to fall back to (epic
        # vergil-project/.github#407): a window or pin failure stops here.
        try:
            resolution = repo_resolution(repo_root, lang)
        except VersionsError as exc:
            print(f"error: {exc}", file=sys.stderr)
            print("(set DOCKER_DEV_IMAGE to choose the image explicitly)", file=sys.stderr)
            return 1
        base = default_image(resolution, fallback=True, prefix=prefix)
        # The cache build's warmup runs with the same env as the run below, and
        # the env is part of the cache key (#3421).
        try:
            image = ensure_cached_image(
                repo_root, lang, base, runtime=runtime, build_env=container_env(resolution)
            )
        except (CacheSpaceError, ToolingResolveError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        image_source = "cached" if image != base else "default"

    print(f"Language: {lang or '<none>'}")
    if image_source == "cached":
        print(f"Image:    {image} (cached)")
    else:
        print(f"Image:    {image}")
    print(f"Command:  {' '.join(command)}")
    if conan_status:
        print(f"Conan:    {conan_status}")
    if version_window is not None:
        print(f"Window:   {version_window} (VRG_VERSION_WINDOW)")
    network = os.environ.get("DOCKER_NETWORK", "")
    if network:
        print(f"Network:  {network}")
    print("---")

    assert_runtime_available(runtime)

    try:
        trivy_cache_mount = _trivy_cache_mount()
    except OSError as exc:
        print(f"error: cannot create the Trivy cache directory: {exc}", file=sys.stderr)
        return 1

    env_prefixes = container_env_prefixes(repo_root)
    pull_policy = "never" if image_source == "cached" else "always"
    container_args = build_container_args(
        repo_root,
        image,
        command,
        runtime=runtime,
        pull_policy=pull_policy,
        env_prefixes=env_prefixes,
        env_names=token_names,
        # The resolved version reaches the language's own tooling (for Python,
        # UV_PYTHON plus UV_PYTHON_PREFERENCE=only-system), so it cannot pick
        # another interpreter (spec §6.5).
        extra_env={**_test_tuning_env(), **container_env(resolution), **_trivy_cache_env()},
        version_window=version_window,
        volumes=(trivy_cache_mount,),
    )
    if runtime == "nerdctl":
        exec_replace("nerdctl", container_args)
    else:
        exec_replace("docker", container_args)
    return 0  # pragma: no cover


def _warn_if_not_repo_root(cwd: Path, repo_root: Path) -> None:
    """Warn on stderr when *cwd* is not the root of the repo the run resolved.

    The container mounts the resolved repo root and runs there, whatever the
    current directory. Run from a directory with no ``.git`` of its own (a
    copied fixture, say), the command checks the enclosing repo instead, and
    its result can read as a pass for the wrong tree (issue #4594). This warns
    and carries on: a run from a subdirectory of the intended repo is fine.
    """
    if cwd.resolve() == repo_root.resolve():
        return
    print(
        "WARNING: the current directory is not the root of the repo this run resolved.\n"
        f"  current directory: {cwd}\n"
        f"  repo root:         {repo_root}\n"
        "  The container mounts and runs in the repo root, so the command runs\n"
        "  against that repo, not the current directory. If that is not the repo\n"
        "  you meant, run from the intended repo's root.",
        file=sys.stderr,
    )


def _trivy_cache_mount() -> str:
    """Create the host's Trivy cache directory if missing; return its ``-v`` spec.

    vrg-validate's trivy stage caches the vulnerability database in a per-user
    host directory, so it outlives each --rm container and never lands in the
    bind-mounted working tree (issue #4445). It is a bind mount, not a named
    volume: nerdctl warns on every run that mounts an existing named volume
    (issue #4469). Raises :class:`OSError` when the directory cannot be created.
    """
    host = trivy_scan.default_cache_dir(os.environ)
    host.mkdir(parents=True, exist_ok=True)
    return f"{host}:{trivy_scan.CONTAINER_CACHE_DIR}"


def _trivy_cache_env() -> dict[str, str]:
    return {trivy_scan.CACHE_ENV: trivy_scan.CONTAINER_CACHE_DIR}


def _inject_conan_audit_token(lang: str) -> tuple[str, list[str]]:
    """Resolve the ConanCenter audit token for a cpp repo and stage it for the run.

    Returns a printable status line (``""`` for non-cpp repos, which never
    consume the token and so never read its files) and the env names to forward.
    The token is resolved from its canonical file rather than trusted to the
    ambient environment, which a zsh or non-interactive shell never populated
    (#2902); see ``lib/conan_token`` for the precedence. The value is placed in
    this process's environment, which ``execvp`` hands to the container runtime,
    and forwarded by name only, so it never appears in the runtime's argv.
    Raises :class:`conan_token.ConanTokenError` for a broken token source.
    """
    if lang != "cpp":
        return "", []
    resolved = conan_token.resolve_conan_audit_token(os.environ)
    if resolved is None:
        return "no audit token found (vrg-validate will fail `conan audit scan`)", []
    os.environ[conan_token.CONAN_AUDIT_TOKEN_ENV] = resolved.value
    return (
        f"audit token from {resolved.source}",
        [conan_token.CONAN_AUDIT_TOKEN_ENV],
    )


def _test_context() -> str:
    """Resolve the validation context the test worker count is tuned for.

    An explicit ``VRG_TEST_CONTEXT`` passes through untouched (vrg-validate
    validates it). Otherwise a GitHub Actions runner is ``ci`` and anything else
    is the ``vrg-whoami --platform`` token. This runs outside the container,
    where the platform is observable; inside it the signals are not.
    """
    explicit = os.environ.get(TEST_CONTEXT_ENV, "").strip()
    if explicit:
        return explicit
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return "ci"
    return platform_env.current_platform().value


def _test_tuning_env() -> dict[str, str]:
    """Env that tells in-container vrg-validate how to size the test run (#3322)."""
    env = {TEST_CONTEXT_ENV: _test_context()}
    workers = os.environ.get(TEST_WORKERS_ENV, "").strip()
    if workers:
        env[TEST_WORKERS_ENV] = workers
    return env


def _apply_validation_override(command: list[str], repo_root: Path) -> list[str]:
    """Rewrite a ``vrg-validate`` invocation per the repo's override.

    Only the validation entry point is rewritten; any other command passes
    through unchanged. Trailing arguments (e.g. ``--check common``) are
    preserved. The default override is ``vrg-validate`` itself, so repos
    without a ``[validation]`` section are left untouched.
    """
    if not command or command[0] != _VALIDATION_ENTRY:
        return command
    override = validation_container_command(repo_root)
    return shlex.split(override) + command[1:]


if __name__ == "__main__":
    sys.exit(main())
