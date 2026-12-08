"""Read per-repo configuration from ``vergil.toml``."""

from __future__ import annotations

import os
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, Any

import yaml

if TYPE_CHECKING:
    from pathlib import Path

from vergil_tooling.lib.container import VALID_PREFIXES
from vergil_tooling.lib.vm_spec import validate_instance_name

CONFIG_FILE = "vergil.toml"

# The default in-container validation entry point. Repos may override this in
# [validation].container-command (e.g. the self-repo, which activates its local
# dev version via "uv run vrg-validate"). vrg-container-run resolves the
# override from the target repo so cross-repo agents pick it up at execution
# time, independent of which CLAUDE.md their session loaded (issue #1433).
DEFAULT_VALIDATION_COMMAND = "vrg-validate"

_ENUMS: dict[str, set[str]] = {
    "repository-type": {"library", "application", "infrastructure", "tooling", "documentation"},
    "versioning-scheme": {"library", "semver", "application", "none"},
    "branching-model": {"library-release", "application-promotion", "docs-single-branch"},
    "release-model": {"artifact-publishing", "tagged-release", "environment-promotion", "none"},
    "primary-language": {"python", "go", "rust", "cpp", "typescript"},
}

# What each [project].repository-type means (epic vergil-project/.github#407,
# spec §6.3). Version resolution reads it: a ``library`` builds the whole
# version window, and every other type resolves as an app that builds one
# version. Each definition completes the sentence "a <type> is a repo that …".
REPOSITORY_TYPE_DEFINITIONS: dict[str, str] = {
    "library": (
        "provides code that runs in other repos' environments, whether imported "
        "there or installed there as a tool"
    ),
    "application": "ships a program or service that runs in its own deployed environment",
    "infrastructure": "provisions or operates environments, images or platform services",
    "tooling": "provides development tools that run only in its own or its developers' setup",
    "documentation": "publishes documentation and carries no product code",
}

# Languages vergil once supported and has since dropped, each with the reason
# shown to the user. A repo that still declares one is rejected outright: the
# generic unrecognized-language path only warns and treats the value as unset,
# which would silently validate the repo as a language-less project.
_RETIRED_PRIMARY_LANGUAGES: dict[str, str] = {
    "ruby": "Ruby support was removed in epic vergil-project/.github#407",
    "java": "Java support was removed in epic vergil-project/.github#952",
}

# The branch each branching model integrates feature work into. Every current
# model integrates on develop (develop is docs-single-branch's only eternal
# branch). The table keeps the mapping explicit, so a model that integrates
# elsewhere is one entry here rather than a guess in each caller (issue #3386).
INTEGRATION_BRANCH_BY_MODEL: dict[str, str] = {
    "library-release": "develop",
    "application-promotion": "develop",
    "docs-single-branch": "develop",
}

# The [cpp] block (epic vergil-project/.github#207 §3.3). The compiler family ×
# version axis rides [ci].versions (the ``clang-``/``gcc-`` tag prefix); the two
# cheap in-build axes are single-valued [cpp] keys. v1 pins std = c++20 and
# stdlib = libstdc++; the wider std set is accepted since it is a free build
# flag, while libc++ stays on the spec §9 deferral ledger (ledger #2) and is
# therefore rejected, not silently ignored.
DEFAULT_CPP_STD = "c++20"
DEFAULT_CPP_STDLIB = "libstdc++"
_CPP_STD_VALUES = frozenset({"c++17", "c++20", "c++23"})
_CPP_STDLIB_VALUES = frozenset({"libstdc++"})

# The [typescript] block (epic vergil-project/.github#284 §3.3), mirroring the
# [cpp] std/stdlib precedent. The Node major × version axis rides [ci].versions
# (the ``node-`` tag prefix); the two cheap in-config axes are single-valued
# [typescript] keys. v1 pins module = esm and target = es2022. cjs stays on the
# spec §9 deferral ledger and is therefore rejected, not silently ignored; the
# target set is likewise restricted to the pinned value in v1.
DEFAULT_TYPESCRIPT_MODULE = "esm"
DEFAULT_TYPESCRIPT_TARGET = "es2022"
_TYPESCRIPT_MODULE_VALUES = frozenset({"esm"})
_TYPESCRIPT_TARGET_VALUES = frozenset({"es2022"})

# The [test] block (epic vergil-project/.github#333, Phase 2). `parallel` is the
# per-repo opt-out for gate parallelism (pytest-xdist). It is on by default so no
# repo is ever left known-broken; a repo whose suite is order-dependent sets
# `parallel = false`. Task 6 consumes cfg.test.parallel to compute the Python
# TEST command; this task adds only the config knob.
DEFAULT_TEST_PARALLEL = True

# `workers` is the pytest-xdist worker count (`-n`) the gate passes when it runs
# in parallel: "auto" (one worker per reported CPU) or a positive int. `auto` can
# be far slower than a tuned count where the reported vCPUs exceed the real
# cores (a Lima VM on an over-provisioned Mac measured 136-162 s at auto vs 42 s
# at 12; issue #3322), so the count is tunable per *validation context*: a repo
# sets a `[test].workers` default and overrides it for one context in a
# `[test.<context>]` subtable. The context is where validation runs — `ci` (a
# GitHub Actions runner) or a `vrg-whoami --platform` token — and is resolved by
# vrg-container-run outside the container, which forwards it as
# VRG_TEST_CONTEXT. VRG_TEST_WORKERS overrides everything on one machine.
DEFAULT_TEST_WORKERS = "auto"
TEST_CONTEXTS = ("ci", "local-vm", "cloud-vm", "physical-host")
TEST_WORKERS_ENV = "VRG_TEST_WORKERS"
TEST_CONTEXT_ENV = "VRG_TEST_CONTEXT"

_REQUIRED_PROJECT_FIELDS = (
    "repository-type",
    "versioning-scheme",
    "branching-model",
    "release-model",
)

_PROJECT_FIELDS = (*_REQUIRED_PROJECT_FIELDS, "primary-language")

# [project] keys vergil once read and has since removed, each with the reason
# shown to the user. A repo that still sets one is rejected outright, like a
# retired primary language: the generic unrecognized-key path only warns.
_RETIRED_PROJECT_KEYS: dict[str, str] = {
    "ghas": "[project].ghas was removed in epic vergil-project/.github#1476: every repo is public",
}

_KNOWN_SECTIONS = frozenset(
    {
        "project",
        "dependencies",
        "markdownlint",
        "ci",
        "publish",
        "container",
        "validation",
        "actions",
        "cpp",
        "typescript",
        "test",
        "vm",
        "package",
        "dependency-update",
        "upstream-refresh",
        "merge-review",
    },
)

# [publish].install's deprecated name, read for one minor version.
_DEPRECATED_INSTALL_KEY = "consumer-refresh"

_KNOWN_KEYS: dict[str, frozenset[str]] = {
    "project": frozenset(_PROJECT_FIELDS),
    "dependencies": frozenset({"vergil"}),
    "markdownlint": frozenset({"ignore", "paths"}),
    "ci": frozenset({"versions", "integration-tests", "primary-version", "images"}),
    "publish": frozenset({"release", "docs", "install", _DEPRECATED_INSTALL_KEY, "reload-plugins"}),
    "container": frozenset(
        {"env-prefixes", "system-packages", "build-command", "build-cache-files", "prefix"}
    ),
    "validation": frozenset({"container-command"}),
    "actions": frozenset({"extra-allowed-patterns"}),
    "cpp": frozenset({"std", "stdlib"}),
    "typescript": frozenset({"module", "target"}),
    "test": frozenset({"parallel", "workers", *TEST_CONTEXTS}),
    "dependency-update": frozenset({"hook"}),
    "upstream-refresh": frozenset({"hook", "paths"}),
    "merge-review": frozenset({"docs-paths"}),
    "package": frozenset(
        {
            "builder",
            "vendor",
            "name",
            "version",
            "upstream-version",
            "summary",
            "smoke",
            "exclude",
            "targets",
            "native",
            "noarch",
            "python",
            "staged",
        }
    ),
}

# The [package] block (epic vergil-project/.github#356, spec §5.2/§5.4).
_PACKAGE_BUILDERS = ("python", "staged")
_PACKAGE_SUBTABLE_KEYS: dict[str, frozenset[str]] = {
    "python": frozenset({"runtime", "commands"}),
    "staged": frozenset({"build-command"}),
}
_RUNTIME_RE = re.compile(r"3\.\d+\.\d+")
_PACKAGE_VERSION_RE = re.compile(r"[0-9][0-9A-Za-z.+~]*")
PACKAGE_OVERLAY_PATH = "packaging/nfpm.overlay.yaml"
# Keys an overlay may set. Identity keys (name, version, arch, ...) belong to the
# tooling; the overlay only contributes files, scripts and relationships.
_OVERLAY_ALLOWED = frozenset(
    {
        "contents",
        "scripts",
        "overrides",
        "provides",
        "conflicts",
        "replaces",
        "recommends",
        "suggests",
    }
)


class ConfigError(Exception):
    """Raised when vergil.toml has invalid content."""


@dataclass
class ProjectConfig:
    repository_type: str
    versioning_scheme: str
    branching_model: str
    release_model: str
    primary_language: str | None


@dataclass
class MarkdownlintConfig:
    ignore: list[str]
    # Extra repo-relative markdown the gate lints beyond its default scope: a
    # directory is searched recursively for ``*.md``, a file is linted as is.
    paths: list[str] = field(default_factory=list)


def _version_sort_key(version: str) -> tuple[int, ...]:
    """Return a numeric sort key for a ``[ci].versions`` entry.

    Extracts the runs of digits into an int tuple so ``"3.14"`` sorts above
    ``"3.13"`` and a family-prefixed entry like ``"node-24"`` sorts above
    ``"node-22"``. Prefixes (``clang-``/``gcc-``/``node-``) are ignored — a
    version's numeric components decide its order — so this handles the
    non-Python matrices as well as the Python ``3.x`` one. Not
    ``packaging.version.Version``: that rejects a prefixed string as invalid,
    which the compiler/Node matrices would trip over.
    """
    return tuple(int(n) for n in re.findall(r"\d+", version))


@dataclass
class CiConfig:
    # The [ci].versions pin, or None when the repo follows the version window
    # (epic vergil-project/.github#407). Resolution lives in lib.versions; read
    # the resolved versions from there, never from this raw field.
    versions: list[str] | None
    integration_tests: bool
    # The explicit [ci].primary-version override, or "" when unset. Without it
    # the resolver makes the newest resolved version the primary.
    primary_version: str = ""
    # [ci].images: the repo's ci.yml calls its repo-local ci-images.yml as job
    # `images` (vergil-containers' PR image builds), so `images / evidence` is a
    # required gate and the release harvests `ci-evidence-images`
    # (vergil-project/vergil-tooling#4132). Default false.
    images: bool = False


@dataclass
class PublishConfig:
    release: bool
    docs: bool
    # The install stage's command block, with <VERSION> and <MINOR>
    # placeholders; None when none is configured.
    install: str | None
    # Whether a finished release tells the human to run /reload-plugins (or
    # restart) in every running Claude Code session. Only a plugin repo sets
    # it; default false.
    reload_plugins: bool = False


@dataclass
class ContainerConfig:
    env_prefixes: list[str]
    # Debian package names a repo declares in [container].system-packages, baked
    # into the local cached dev image and installed on CI test jobs (epic
    # vergil-project/.github#272). Names only, from the base image's existing apt
    # sources; default [].
    system_packages: list[str]
    # A single shell command a repo declares in [container].build-command, run in
    # the container setup step after the vergil-tooling install and before warmup
    # (epic vergil-project/.github#291). Bakes non-apt deps into the image the way
    # system-packages bakes apt ones. Must install OUTSIDE /workspace (the runtime
    # bind-mount masks workspace paths). Default None ⇒ no build step.
    build_command: str | None = None
    # Repo-relative files the build-command reads (e.g. a lockfile), folded into
    # the image cache hash so a dependency bump rebuilds. Default [].
    build_cache_files: list[str] = field(default_factory=list)
    # The container image prefix a repo declares in [container].prefix: "dev" or
    # "prod". Default None means no repo setting, so the resolver falls back to
    # prod (``vergil_tooling.lib.container.resolve_prefix``). ``--prefix`` wins.
    prefix: str | None = None


@dataclass
class ValidationConfig:
    container_command: str


@dataclass
class DependencyUpdateConfig:
    # [dependency-update] (epic vergil-project/.github#381, spec §6.1): a
    # repo-owned command vrg-update-deps runs in the dev container after the
    # built-in updaters. None when the table is absent. Distinct from
    # [dependencies], which declares *what* the repo depends on.
    hook: str | None = None


@dataclass(frozen=True)
class PathRule:
    """One ``[upstream-refresh].paths`` entry (epic vergil-project/.github#1168, spec §6.2).

    ``glob`` names the files the hook may change (``*`` within one path
    segment, ``**`` across any number of them). ``lines``, when set, is a
    regex every removed and added line of such a file must match in full; a
    ``(?P<version>…)`` group in it marks a version the refresh may not lower
    (a second marked version in the same regex is ``(?P<version_<suffix>>…)``,
    since Python's ``re`` refuses a repeated group name). Versions are
    compared per key across the whole file, so a file that repeats a key in
    several blocks (one ``cpython`` per ``[[series]]``) marks the line that
    names each block with a ``(?P<anchor>…)`` group, such as its ``series``
    value; without one, a change to a repeated key is refused. A refresh
    never removes an existing anchored block: dropping a series is a human
    change. A ``(?P<hash>…)`` group (or ``(?P<hash_<suffix>>…)`` for a further
    one) marks a hash or digest line: an existing hash line may change only
    when a version of the same block (the same anchor, or the same file under
    a rule with no anchor group) changes in the same patch. A hash pinned for
    the first time is allowed. A rule with no hash group checks no hashes.
    """

    glob: str
    lines: str | None = None


@dataclass
class UpstreamRefreshConfig:
    # [upstream-refresh] (epic vergil-project/.github#472, spec §5.6): a
    # repo-owned command vrg-upstream-refresh runs to refresh upstream inputs.
    # Separate from [dependency-update]: neither command runs the other's hook.
    hook: str
    # The path fence's allowlist (epic vergil-project/.github#1168, spec §6.2):
    # the files the hook may change, in order (a path's first matching rule
    # decides its line rule). Empty refuses every patch.
    paths: tuple[PathRule, ...] = ()


@dataclass(frozen=True)
class MergeReviewConfig:
    # [merge-review] (epic vergil-project/.github#881, spec §4.3): the
    # repo's own documentation paths, added to the change classifier's
    # built-in allow-list. An entry ending in "/" covers everything below it;
    # any other entry is one file. Empty when the table or key is absent.
    docs_paths: tuple[str, ...] = ()


@dataclass
class CppConfig:
    # The two cheap in-build C++ axes (epic vergil-project/.github#207 §3.3):
    # ``std`` is the ``-std=`` flag, ``stdlib`` selects the standard library.
    # Both are single string values in v1; compiler family × version is carried
    # by [ci].versions, not here.
    std: str
    stdlib: str


@dataclass
class TypeScriptConfig:
    # The two cheap in-config TypeScript axes (epic vergil-project/.github#284
    # §3.3), mirroring [cpp]'s std/stdlib: ``module`` is the module system and
    # ``target`` is the compile target. Both are single string values in v1;
    # the Node major × version axis is carried by [ci].versions, not here.
    module: str
    target: str


@dataclass
class TestConfig:
    # The single in-config test axis (epic vergil-project/.github#333, Phase 2):
    # ``parallel`` is the per-repo opt-out for gate parallelism. Defaults to True
    # so parallelism is on-by-default fleet-wide; a repo with an order-dependent
    # suite opts out with ``parallel = false``. Task 6 reads cfg.test.parallel.
    #
    # ``workers`` is the repo default xdist worker count and ``context_workers``
    # maps a validation context (one of TEST_CONTEXTS) to its override, from the
    # ``[test.<context>]`` subtables (issue #3322).
    #
    # ``__test__ = False`` (an unannotated attribute, so not a dataclass field)
    # tells pytest this ``Test*``-named class is not a test collection target.
    __test__ = False
    parallel: bool = DEFAULT_TEST_PARALLEL
    workers: int | str = DEFAULT_TEST_WORKERS
    context_workers: dict[str, int | str] = field(default_factory=dict)

    def resolve_workers(self, context: str | None) -> tuple[int | str, str]:
        """Return the worker count for *context* and the key it came from.

        A ``[test.<context>].workers`` override wins over ``[test].workers``;
        an unknown (``None``) context, or one with no override, gets the default.
        """
        if context is not None and context in self.context_workers:
            return self.context_workers[context], f"[test.{context}].workers"
        return self.workers, "[test].workers"


@dataclass
class PackagePythonConfig:
    # Exact CPython patch the per-series vergil-python<x.y> must serve at build
    # time (the build fails otherwise), or None to derive the x.y runtime from
    # the resolved version (lib.versions). Either way the build installs and
    # depends on vergil-python<x.y> (vergil-tooling#3455).
    runtime: str | None = None
    # Optional subset of [project.scripts] to shim; None means all of them.
    commands: list[str] | None = None


@dataclass
class PackageStagedConfig:
    # Optional command that populates $VRG_STAGING_ROOT for $VRG_TARGET_ARCH.
    build_command: str | None = None


@dataclass
class PackageConfig:
    # The [package] block (epic vergil-project/.github#356, spec §5.2). Exactly
    # one of ``python``/``staged`` is set, matching ``builder``. ``targets`` is
    # None when unset (the default target set applies); at most one of
    # ``exclude``/``targets`` is in effect.
    builder: str
    vendor: str
    summary: str
    smoke: str
    name: str | None = None
    # ``version`` is a full package-version override; ``upstream-version`` holds
    # the upstream inputs that :func:`naming.package_version` joins with the repo
    # version (epic vergil-project/.github#472, spec §5.5). At most one is set.
    version: str | None = None
    upstream_version: str | None = None
    exclude: list[str] = field(default_factory=list)
    targets: list[str] | None = None
    native: list[str] = field(default_factory=list)
    noarch: bool = False
    python: PackagePythonConfig | None = None
    staged: PackageStagedConfig | None = None


@dataclass
class ActionsConfig:
    # Extra allowed-action patterns unioned into the repo's GitHub Actions
    # allowed-actions policy, on top of the base + per-language defaults in
    # github_config.desired_actions_permissions. Least-privilege by convention:
    # name the specific action (``owner/repo@*``), not the whole org (``owner/*``).
    extra_allowed_patterns: list[str]


@dataclass
class VergilConfig:
    project: ProjectConfig
    dependencies: dict[str, str]
    markdownlint: MarkdownlintConfig
    ci: CiConfig
    publish: PublishConfig
    container: ContainerConfig
    validation: ValidationConfig
    actions: ActionsConfig = field(default_factory=lambda: ActionsConfig(extra_allowed_patterns=[]))
    cpp: CppConfig = field(
        default_factory=lambda: CppConfig(std=DEFAULT_CPP_STD, stdlib=DEFAULT_CPP_STDLIB)
    )
    typescript: TypeScriptConfig = field(
        default_factory=lambda: TypeScriptConfig(
            module=DEFAULT_TYPESCRIPT_MODULE, target=DEFAULT_TYPESCRIPT_TARGET
        )
    )
    test: TestConfig = field(default_factory=TestConfig)
    vm: VmStanza | None = None
    # Every [package] / [[package]] entry, in file order (epic
    # vergil-project/.github#472, spec §5.1). Empty when there is none; a single
    # [package] table is a one-element tuple.
    packages: tuple[PackageConfig, ...] = ()
    dependency_update: DependencyUpdateConfig = field(default_factory=DependencyUpdateConfig)
    upstream_refresh: UpstreamRefreshConfig | None = None
    merge_review: MergeReviewConfig = field(default_factory=MergeReviewConfig)

    @property
    def package(self) -> PackageConfig | None:
        """The sole package entry, or None when there is none.

        Raises ConfigError when the repo declares several ``[[package]]``
        entries: a caller that assumes one package must iterate ``packages``.
        """
        if len(self.packages) > 1:
            msg = (
                f"{CONFIG_FILE} declares {len(self.packages)} [[package]] entries; "
                "read cfg.packages"
            )
            raise ConfigError(msg)
        return self.packages[0] if self.packages else None


@dataclass
class RoleOverlay:
    packages: list[str]
    cpus: int | None
    memory: str | None
    disk: str | None
    stale_days: int | None
    apt_repos: list[dict[str, str]]
    vagrant_plugins: list[str]
    port_forwards: list[str]
    nested: bool | None = None
    # Off-platform (cloud) backend keys (vergil-vm #199 / #1706). Scalars, last-wins
    # through the [vm] ⊕ [vm.<identity>] cascade. They carry no driver behaviour at
    # this layer; backend = "off-platform" is what flips the downstream dispatcher
    # from Lima to OpenTofu. compose_vm_spec validates the required-key set.
    backend: str | None = None
    provider: str | None = None
    region: str | None = None
    instance: str | None = None
    volume: str | None = None
    # Ephemeral boot/root-disk size when off-platform (vergil-tooling #1907).
    # Optional even off-platform: unset -> the vergil-vm module's boot_disk_gib
    # default (unchanged behaviour). Format-checked (`<N>GiB`) at composition.
    boot_disk: str | None = None
    # Ephemeral boot/root-disk TYPE when off-platform (vergil-tooling #3056), e.g.
    # "pd-ssd" on GCP. Optional: unset -> the vergil-vm module's own default. Checked
    # against the provider's allowed set at composition.
    boot_disk_type: str | None = None
    zone: str | None = None
    # Named-instance overlays (vergil-tooling #1831). Each value is itself a
    # RoleOverlay parsed from [vm.<identity>.instances.<name>]; an instance overlay
    # never carries its own nested instances. Empty for the common (unnamed) case.
    instances: dict[str, RoleOverlay] = field(default_factory=dict)


@dataclass
class VmStanza:
    packages: list[str]
    cpus: int | None
    memory: str | None
    disk: str | None
    stale_days: int | None
    apt_repos: list[dict[str, str]]
    vagrant_plugins: list[str]
    port_forwards: list[str]
    roles: dict[str, RoleOverlay]
    nested: bool | None = None
    shared_from: tuple[str, str] | None = None
    # Off-platform (cloud) backend keys — see RoleOverlay.
    backend: str | None = None
    provider: str | None = None
    region: str | None = None
    instance: str | None = None
    volume: str | None = None
    boot_disk: str | None = None
    boot_disk_type: str | None = None
    zone: str | None = None


# Recognized keys in a [vm] / [vm.<role>] table. apt_repos is a list of tables
# (key + apt source line); vagrant_plugins is a list of plugin names. The
# vergil-vm template owns *how* these install — repos never supply a script.
# port_forwards is a list of "<port>|<host:port>" records the vergil-vm
# template relays via a per-forward socat service (vergil-vm #170; the relay
# proxy was switched from systemd-socket-proxyd to socat in vergil-vm #298).
# nested enables Lima nested virtualization for the profile (issue #1447);
# default off, requires macOS 15+ on M3-or-later Apple silicon at create time.
_VM_KEYS = frozenset(
    {
        "cpus",
        "memory",
        "disk",
        "stale_days",
        "packages",
        "apt_repos",
        "vagrant_plugins",
        "port_forwards",
        "nested",
        "backend",
        "provider",
        "region",
        "instance",
        "volume",
        "boot_disk",
        "boot_disk_type",
        "zone",
    }
)

# The off-platform string scalars. Type is checked at parse time (each must be a
# string when present); the *required-when-off-platform* contract and the value
# enums/formats are enforced at composition (compose_vm_spec), where the cascade
# is resolved to one effective value per key.
_VM_STR_SCALARS = (
    "backend",
    "provider",
    "region",
    "instance",
    "volume",
    "boot_disk",
    "boot_disk_type",
    "zone",
)


def _vm_str_scalar(raw: dict[str, Any], key: str, ctx: str, source: str) -> str | None:
    """Return a [vm]/[vm.<role>] string scalar, erroring if present but non-string."""
    if key not in raw:
        return None
    value = raw[key]
    if not isinstance(value, str):
        msg = f"{source}: {ctx} '{key}' must be a string (got {type(value).__name__})"
        raise ConfigError(msg)
    return value


_SHARED_FROM_KEY = "shared_from"
_ORG_REPO_PARTS = 2


def _parse_shared_from(value: Any, source: str) -> tuple[str, str]:
    """Validate a ``[vm].shared_from`` value and return ``(org, repo)``."""
    if not isinstance(value, str):
        msg = f"{source}: [vm].shared_from must be a string"
        raise ConfigError(msg)
    if any(c.isspace() for c in value):
        msg = f"{source}: [vm].shared_from must not contain whitespace (got {value!r})"
        raise ConfigError(msg)
    parts = value.split("/")
    if len(parts) != _ORG_REPO_PARTS or not all(parts):
        msg = f"{source}: [vm].shared_from must be 'org/repo' (got {value!r})"
        raise ConfigError(msg)
    checked: tuple[str, str] = (parts[0], parts[1])
    return checked


def _parse_role_overlay(
    name: str, raw: dict[str, Any], source: str = CONFIG_FILE, *, allow_instances: bool = True
) -> RoleOverlay:
    if _SHARED_FROM_KEY in raw:
        msg = f"{source}: shared_from is not allowed in a role overlay [vm.{name}]"
        raise ConfigError(msg)
    for key in raw:
        if key == "instances" and allow_instances:
            continue
        if key == "instances" and not allow_instances:
            msg = f"{source}: [vm.{name}.instances.{name}] must not contain nested instances"
            raise ConfigError(msg)
        if key not in _VM_KEYS:
            print(f"{source}: unrecognized key '{key}' in [vm.{name}]", file=sys.stderr)
    scalars = {k: _vm_str_scalar(raw, k, f"[vm.{name}]", source) for k in _VM_STR_SCALARS}
    instances: dict[str, RoleOverlay] = {}
    if allow_instances:
        raw_instances = raw.get("instances", {})
        if not isinstance(raw_instances, dict):
            msg = f"{source}: [vm.{name}].instances must be a table"
            raise ConfigError(msg)
        for iname, itable in raw_instances.items():
            try:
                validate_instance_name(iname)
            except ValueError as exc:
                msg = f"{source}: [vm.{name}.instances.{iname}]: {exc}"
                raise ConfigError(msg) from exc
            if not isinstance(itable, dict):
                msg = f"{source}: [vm.{name}.instances.{iname}] must be a table"
                raise ConfigError(msg)
            instances[iname] = _parse_role_overlay(iname, itable, source, allow_instances=False)
    return RoleOverlay(
        packages=list(raw.get("packages", [])),
        cpus=raw.get("cpus"),
        memory=raw.get("memory"),
        disk=raw.get("disk"),
        stale_days=raw.get("stale_days"),
        apt_repos=list(raw.get("apt_repos", [])),
        vagrant_plugins=list(raw.get("vagrant_plugins", [])),
        port_forwards=list(raw.get("port_forwards", [])),
        nested=raw.get("nested"),
        instances=instances,
        **scalars,
    )


def parse_vm_stanza(raw: dict[str, Any], source: str = CONFIG_FILE) -> VmStanza | None:
    """Parse the repo ``[vm]`` cascade. Returns None when no ``[vm]`` section exists."""
    vm_raw = raw.get("vm")
    if vm_raw is None:
        return None
    roles: dict[str, RoleOverlay] = {}
    fields: dict[str, Any] = {}
    shared_from: tuple[str, str] | None = None
    for key, value in vm_raw.items():
        if key == _SHARED_FROM_KEY:
            shared_from = _parse_shared_from(value, source)
        elif isinstance(value, dict):
            if key == "instances":
                msg = (
                    f"{source}: no all-identity [vm.instances] tier — declare named "
                    f"instances under [vm.<identity>.instances.<name>]"
                )
                raise ConfigError(msg)
            roles[key] = _parse_role_overlay(key, value, source)
        elif key in _VM_KEYS:
            fields[key] = value
        else:
            print(f"{source}: unrecognized key '{key}' in [vm]", file=sys.stderr)

    if shared_from is not None and (fields or roles):
        offenders = sorted([*fields, *(f"[vm.{r}]" for r in roles)])
        msg = (
            f"{source}: [vm].shared_from cannot be combined with other [vm] keys "
            f"({', '.join(offenders)}); a repo either describes a VM or borrows one"
        )
        raise ConfigError(msg)

    scalars = {k: _vm_str_scalar(fields, k, "[vm]", source) for k in _VM_STR_SCALARS}
    return VmStanza(
        packages=list(fields.get("packages", [])),
        cpus=fields.get("cpus"),
        memory=fields.get("memory"),
        disk=fields.get("disk"),
        stale_days=fields.get("stale_days"),
        apt_repos=list(fields.get("apt_repos", [])),
        vagrant_plugins=list(fields.get("vagrant_plugins", [])),
        port_forwards=list(fields.get("port_forwards", [])),
        roles=roles,
        nested=fields.get("nested"),
        shared_from=shared_from,
        **scalars,
    )


def _parse_cpp_str_value(
    raw: dict[str, Any], key: str, allowed: frozenset[str], default: str, source: str
) -> str:
    """Return a validated single-string [cpp] value, or its default when absent.

    Raises ConfigError if present but non-string, or if it is not one of the
    ``allowed`` values (rejection, not a silent fallback — a bogus std/stdlib
    would otherwise be dropped into the build unnoticed).
    """
    if key not in raw:
        return default
    value = raw[key]
    if not isinstance(value, str):
        msg = f"{source}: [cpp].{key} must be a string (got {type(value).__name__})"
        raise ConfigError(msg)
    if value not in allowed:
        allowed_str = ", ".join(sorted(allowed))
        msg = f"{source}: invalid [cpp].{key} '{value}' (allowed: {allowed_str})"
        raise ConfigError(msg)
    return value


def _parse_cpp_config(raw: dict[str, Any], source: str = CONFIG_FILE) -> CppConfig:
    """Parse the ``[cpp]`` block, defaulting to the v1 pins when it is absent."""
    cpp_raw = raw.get("cpp", {})
    return CppConfig(
        std=_parse_cpp_str_value(cpp_raw, "std", _CPP_STD_VALUES, DEFAULT_CPP_STD, source),
        stdlib=_parse_cpp_str_value(
            cpp_raw, "stdlib", _CPP_STDLIB_VALUES, DEFAULT_CPP_STDLIB, source
        ),
    )


def _parse_typescript_str_value(
    raw: dict[str, Any], key: str, allowed: frozenset[str], default: str, source: str
) -> str:
    """Return a validated single-string [typescript] value, or its default when absent.

    Raises ConfigError if present but non-string, or if it is not one of the
    ``allowed`` values (rejection, not a silent fallback — a bogus module/target
    would otherwise be dropped into the build unnoticed), mirroring [cpp].
    """
    if key not in raw:
        return default
    value = raw[key]
    if not isinstance(value, str):
        msg = f"{source}: [typescript].{key} must be a string (got {type(value).__name__})"
        raise ConfigError(msg)
    if value not in allowed:
        allowed_str = ", ".join(sorted(allowed))
        msg = f"{source}: invalid [typescript].{key} '{value}' (allowed: {allowed_str})"
        raise ConfigError(msg)
    return value


def _parse_typescript_config(raw: dict[str, Any], source: str = CONFIG_FILE) -> TypeScriptConfig:
    """Parse the ``[typescript]`` block, defaulting to the v1 pins when it is absent."""
    ts_raw = raw.get("typescript", {})
    return TypeScriptConfig(
        module=_parse_typescript_str_value(
            ts_raw, "module", _TYPESCRIPT_MODULE_VALUES, DEFAULT_TYPESCRIPT_MODULE, source
        ),
        target=_parse_typescript_str_value(
            ts_raw, "target", _TYPESCRIPT_TARGET_VALUES, DEFAULT_TYPESCRIPT_TARGET, source
        ),
    )


def _parse_dependency_update(
    raw: dict[str, Any], source: str = CONFIG_FILE
) -> DependencyUpdateConfig:
    table = raw.get("dependency-update")
    if table is None:
        return DependencyUpdateConfig()
    if not isinstance(table, dict):
        msg = f"{source}: [dependency-update] must be a table"
        raise ConfigError(msg)
    if "hook" not in table:
        msg = f"{source}: [dependency-update] missing required field 'hook'"
        raise ConfigError(msg)
    hook = table["hook"]
    if not isinstance(hook, str) or not hook.strip():
        msg = f"{source}: [dependency-update].hook must be a non-empty string"
        raise ConfigError(msg)
    return DependencyUpdateConfig(hook=hook)


def _parse_upstream_refresh(
    raw: dict[str, Any], source: str = CONFIG_FILE
) -> UpstreamRefreshConfig | None:
    table = raw.get("upstream-refresh")
    if table is None:
        return None
    if not isinstance(table, dict):
        msg = f"{source}: [upstream-refresh] must be a table"
        raise ConfigError(msg)
    unknown = sorted(set(table) - _KNOWN_KEYS["upstream-refresh"])
    if unknown:
        msg = f"{source}: unknown key(s) in [upstream-refresh]: {', '.join(unknown)}"
        raise ConfigError(msg)
    hook = table.get("hook")
    if not isinstance(hook, str) or not hook.strip():
        msg = f"{source}: [upstream-refresh].hook is required and must be a non-empty string"
        raise ConfigError(msg)
    raw_paths = table.get("paths", [])
    if not isinstance(raw_paths, list):
        msg = f"{source}: [upstream-refresh].paths must be an array (got {raw_paths!r})"
        raise ConfigError(msg)
    paths = tuple(_parse_path_rule(entry, index, source) for index, entry in enumerate(raw_paths))
    return UpstreamRefreshConfig(hook=hook, paths=paths)


_PATH_RULE_KEYS = frozenset({"path", "lines"})


def _parse_path_rule(entry: object, index: int, source: str) -> PathRule:
    """Parse one ``[upstream-refresh].paths`` entry: a glob, or ``{ path, lines }``."""
    where = f"{source}: [upstream-refresh].paths[{index}]"
    if isinstance(entry, str):
        return PathRule(glob=_check_path_glob(entry, where))
    if not isinstance(entry, dict):
        msg = f"{where} must be a glob string or a {{ path, lines }} table (got {entry!r})"
        raise ConfigError(msg)
    unknown = sorted(set(entry) - _PATH_RULE_KEYS)
    if unknown:
        msg = f"{where}: unknown key(s): {', '.join(unknown)}"
        raise ConfigError(msg)
    glob = entry.get("path")
    if not isinstance(glob, str):
        msg = f"{where}.path is required and must be a glob string"
        raise ConfigError(msg)
    lines = entry.get("lines")
    if lines is not None:
        if not isinstance(lines, str) or not lines:
            msg = f"{where}.lines must be a non-empty regex string (got {lines!r})"
            raise ConfigError(msg)
        try:
            re.compile(lines)
        except re.error as exc:
            msg = f"{where}.lines is not a valid regex ({exc}): {lines!r}"
            raise ConfigError(msg) from exc
    return PathRule(glob=_check_path_glob(glob, where), lines=lines)


def _check_path_glob(glob: str, where: str) -> str:
    """Return *glob*, refusing one that could never name a repo-relative path."""
    segments = glob.split("/")
    if glob.startswith("/") or any(seg in ("", ".", "..") for seg in segments):
        msg = (
            f"{where}: {glob!r} must be a repo-relative glob "
            "(no leading /, and no empty, . or .. segment)"
        )
        raise ConfigError(msg)
    return glob


def _parse_merge_review(raw: dict[str, Any], source: str = CONFIG_FILE) -> MergeReviewConfig:
    table = raw.get("merge-review")
    if table is None:
        return MergeReviewConfig()
    if not isinstance(table, dict):
        msg = f"{source}: [merge-review] must be a table"
        raise ConfigError(msg)
    paths = table.get("docs-paths", [])
    if not isinstance(paths, list):
        msg = f"{source}: [merge-review].docs-paths must be a list of strings"
        raise ConfigError(msg)
    for index, entry in enumerate(paths):
        if not isinstance(entry, str) or not entry:
            msg = f"{source}: [merge-review].docs-paths[{index}] must be a non-empty string"
            raise ConfigError(msg)
        if entry.startswith("/"):
            # A changed file's path is repo-relative, so this could never match.
            msg = f"{source}: [merge-review].docs-paths[{index}] must be a repo-relative path"
            raise ConfigError(msg)
    return MergeReviewConfig(docs_paths=tuple(paths))


def parse_merge_review_toml(text: str, source: str) -> MergeReviewConfig:
    """Parse the ``[merge-review]`` table of ``vergil.toml`` text read from git.

    The change classifier reads the allow-list as committed at a merge base,
    not from the working tree, and needs only this table: the rest of that
    commit's file is not judged by today's rules. *source* labels errors.
    Raises :class:`ConfigError` for invalid TOML or an invalid table.
    """
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        msg = f"{source} is not valid TOML: {exc}"
        raise ConfigError(msg) from exc
    return _parse_merge_review(raw, source)


def parse_upstream_refresh_toml(text: str, source: str) -> UpstreamRefreshConfig | None:
    """Parse the ``[upstream-refresh]`` table of ``vergil.toml`` text; ``None`` when absent.

    ``vrg-upstream-refresh --dry-run --rules-from`` reads its path-fence rules
    from a branch's ``vergil.toml`` this way, needing only this table (epic
    vergil-project/.github#1168). *source* labels errors. Raises
    :class:`ConfigError` for invalid TOML or an invalid table.
    """
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        msg = f"{source} is not valid TOML: {exc}"
        raise ConfigError(msg) from exc
    return _parse_upstream_refresh(raw, source)


def parse_test_workers(value: Any, where: str) -> int | str:
    """Validate a worker count: ``"auto"`` or a positive int.

    Shared by the ``[test]`` parser and the ``VRG_TEST_WORKERS`` override so
    both reject the same values. A bool is rejected even though it is an int
    subclass, and a string of digits (the env-var form) is accepted as its int.
    """
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if value == DEFAULT_TEST_WORKERS:
        return DEFAULT_TEST_WORKERS
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value
    msg = f'{where} must be "auto" or a positive integer (got {value!r})'
    raise ConfigError(msg)


def _parse_test_config(raw: dict[str, Any], source: str = CONFIG_FILE) -> TestConfig:
    """Parse the ``[test]`` block, defaulting ``parallel`` on when it is absent.

    ``parallel`` must be a boolean; a non-bool value is rejected rather than
    silently coerced, so a mistyped opt-out (e.g. ``parallel = "no"``) surfaces
    loudly instead of quietly leaving parallelism on. ``workers`` and each
    ``[test.<context>].workers`` must be ``"auto"`` or a positive int.
    """
    test_raw = raw.get("test", {})
    parallel = test_raw.get("parallel", DEFAULT_TEST_PARALLEL)
    if not isinstance(parallel, bool):
        msg = f"{source}: [test].parallel must be a boolean (got {parallel!r})"
        raise ConfigError(msg)
    workers = parse_test_workers(
        test_raw.get("workers", DEFAULT_TEST_WORKERS), f"{source}: [test].workers"
    )
    context_workers: dict[str, int | str] = {}
    for context in TEST_CONTEXTS:
        table = test_raw.get(context)
        if table is None:
            continue
        if not isinstance(table, dict):
            msg = f"{source}: [test.{context}] must be a table"
            raise ConfigError(msg)
        for key in table:
            if key != "workers":
                print(f"{source}: unrecognized key '{key}' in [test.{context}]", file=sys.stderr)
        if "workers" not in table:
            msg = f"{source}: [test.{context}] missing required field 'workers'"
            raise ConfigError(msg)
        context_workers[context] = parse_test_workers(
            table["workers"], f"{source}: [test.{context}].workers"
        )
    return TestConfig(parallel=parallel, workers=workers, context_workers=context_workers)


def _pkg_str_list(value: Any, where: str, source: str) -> list[str]:
    """Return ``value`` as a list of strings, or raise naming ``where``."""
    items = value if isinstance(value, list) else [value]
    strings = [v for v in items if isinstance(v, str)]
    if not isinstance(value, list) or len(strings) != len(items):
        msg = f"{source}: {where} must be a list of strings (got {value!r})"
        raise ConfigError(msg)
    checked: list[str] = strings
    return checked


def _pkg_req_str(raw: dict[str, Any], key: str, source: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value:
        msg = f"{source}: [package].{key} is required and must be a non-empty string"
        raise ConfigError(msg)
    return value


def _pkg_subtable(raw: dict[str, Any], key: str, source: str) -> dict[str, Any] | None:
    """Return the ``[package.<key>]`` subtable (None when absent), warning on unknown keys."""
    if key not in raw:
        return None
    table = raw[key]
    if not isinstance(table, dict):
        msg = f"{source}: [package.{key}] must be a table (got {table!r})"
        raise ConfigError(msg)
    for sub_key in table:
        if sub_key not in _PACKAGE_SUBTABLE_KEYS[key]:
            print(f"{source}: unrecognized key '{sub_key}' in [package.{key}]", file=sys.stderr)
    return table


def _parse_package_python(py: dict[str, Any] | None, source: str) -> PackagePythonConfig:
    py = py or {}
    # Absent, the runtime follows the resolved version (epic
    # vergil-project/.github#407, spec §7); an explicit value is an exact-patch
    # pin, whose x.y the resolver checks against the window and whose patch the
    # package build checks against the installed vergil-python<x.y>.
    runtime = py.get("runtime")
    if runtime is not None and (not isinstance(runtime, str) or not _RUNTIME_RE.fullmatch(runtime)):
        msg = (
            f"{source}: [package.python].runtime must be an exact CPython patch "
            f"like 3.14.4 (got {runtime!r})"
        )
        raise ConfigError(msg)
    commands = py.get("commands")
    return PackagePythonConfig(
        runtime=runtime,
        commands=(
            _pkg_str_list(commands, "[package.python].commands", source)
            if commands is not None
            else None
        ),
    )


def _parse_package_staged(st: dict[str, Any] | None, source: str) -> PackageStagedConfig:
    cmd = (st or {}).get("build-command")
    if cmd is not None and not isinstance(cmd, str):
        msg = f"{source}: [package.staged].build-command must be a string (got {cmd!r})"
        raise ConfigError(msg)
    return PackageStagedConfig(build_command=cmd)


def _parse_packages(raw: dict[str, Any], source: str = CONFIG_FILE) -> tuple[PackageConfig, ...]:
    """Parse ``[package]`` or ``[[package]]`` into a tuple of entries (spec §5.1).

    A single table is a one-element tuple; absent is empty. Each entry goes
    through :func:`_parse_package_config`. With more than one entry, every
    entry must set a unique ``name`` and all must share one ``vendor``.
    """
    p = raw.get("package")
    if p is None:
        return ()
    if not isinstance(p, list):
        return (_parse_package_config(p, source),)
    if not p:
        msg = f"{source}: [[package]] must have at least one entry"
        raise ConfigError(msg)
    if not all(isinstance(entry, dict) for entry in p):
        msg = f"{source}: every [[package]] entry must be a table (got {p!r})"
        raise ConfigError(msg)
    pkgs = tuple(_parse_package_config(entry, source) for entry in p)
    if len(pkgs) == 1:
        return pkgs
    seen: set[str] = set()
    for pkg in pkgs:
        if pkg.name is None:
            msg = (
                f"{source}: every [[package]] entry must set name when there are "
                f"several (the pyproject.toml name applies only to a single [package])"
            )
            raise ConfigError(msg)
        if pkg.name in seen:
            msg = f"{source}: duplicate [[package]] name {pkg.name!r}"
            raise ConfigError(msg)
        seen.add(pkg.name)
    vendors = sorted({pkg.vendor for pkg in pkgs})
    if len(vendors) > 1:
        msg = f"{source}: all [[package]] entries must share one vendor (got {', '.join(vendors)})"
        raise ConfigError(msg)
    return pkgs


def single_vendor(cfg: VergilConfig) -> str | None:
    """The vendor every package entry shares, or None with no packages.

    The parser guarantees all entries share one vendor (spec §5.1), so the
    release wait and tracking issue resolve one ``<org>/packages`` repo from it.
    """
    return cfg.packages[0].vendor if cfg.packages else None


def _pkg_version(p: dict[str, Any], key: str, source: str) -> str | None:
    """An optional ``[package]`` version key, checked against the package version pattern."""
    value = p.get(key)
    if value is not None and (
        not isinstance(value, str) or not _PACKAGE_VERSION_RE.fullmatch(value)
    ):
        msg = f"{source}: [package].{key} must match {_PACKAGE_VERSION_RE.pattern} (got {value!r})"
        raise ConfigError(msg)
    return value


def _parse_package_config(p: Any, source: str = CONFIG_FILE) -> PackageConfig:
    """Parse and validate one ``[package]`` entry (spec §5.4).

    Every §5.4 condition that can be decided from ``vergil.toml`` alone is a
    hard ``ConfigError`` here, including a target selection that resolves to
    zero targets. The overlay file's shape is checked by
    :func:`_check_package_overlay`, which needs the repo root.
    """
    if not isinstance(p, dict):
        msg = f"{source}: [package] must be a table (got {p!r})"
        raise ConfigError(msg)
    builder = p.get("builder")
    if builder not in _PACKAGE_BUILDERS:
        msg = (
            f"{source}: [package].builder must be one of {', '.join(_PACKAGE_BUILDERS)} "
            f"(got {builder!r})"
        )
        raise ConfigError(msg)
    name = p.get("name")
    if name is not None and (not isinstance(name, str) or not name):
        msg = f"{source}: [package].name must be a non-empty string (got {name!r})"
        raise ConfigError(msg)
    version = _pkg_version(p, "version", source)
    upstream_version = _pkg_version(p, "upstream-version", source)
    if version is not None and upstream_version is not None:
        msg = (
            f"{source}: [package] sets both version and upstream-version "
            "(version is the full package version; upstream-version is joined with "
            "the repo version; set one)"
        )
        raise ConfigError(msg)
    noarch = p.get("noarch", False)
    if not isinstance(noarch, bool):
        msg = f"{source}: [package].noarch must be a boolean (got {noarch!r})"
        raise ConfigError(msg)
    pkg = PackageConfig(
        builder=builder,
        vendor=_pkg_req_str(p, "vendor", source),
        summary=_pkg_req_str(p, "summary", source),
        smoke=_pkg_req_str(p, "smoke", source),
        name=name,
        version=version,
        upstream_version=upstream_version,
        exclude=_pkg_str_list(p.get("exclude", []), "[package].exclude", source),
        targets=(
            _pkg_str_list(p["targets"], "[package].targets", source) if "targets" in p else None
        ),
        native=_pkg_str_list(p.get("native", []), "[package].native", source),
        noarch=noarch,
    )
    if pkg.noarch and pkg.native:
        msg = (
            f"{source}: [package].native cannot be combined with noarch = true "
            "(an architecture-independent package is built once, never per-OS)"
        )
        raise ConfigError(msg)
    python_raw = _pkg_subtable(p, "python", source)
    staged_raw = _pkg_subtable(p, "staged", source)
    if python_raw is not None and builder != "python":
        msg = f'{source}: [package.python] is only valid with builder = "python"'
        raise ConfigError(msg)
    if staged_raw is not None and builder != "staged":
        msg = f'{source}: [package.staged] is only valid with builder = "staged"'
        raise ConfigError(msg)
    if builder == "python":
        pkg.python = _parse_package_python(python_raw, source)
    else:
        if pkg.name is None:
            msg = f'{source}: [package].name is required for builder = "staged"'
            raise ConfigError(msg)
        pkg.staged = _parse_package_staged(staged_raw, source)
    # Late import: lib.package.matrix imports this module (ConfigError,
    # PackageConfig), so a module-level import here would be circular.
    from vergil_tooling.lib.package import matrix

    matrix.select_targets(pkg, source=source)  # raises ConfigError
    return pkg


def _check_package_overlay(repo_root: Path, pkg: PackageConfig, source: str) -> None:
    """Check the optional nFPM overlay's *shape* (spec §5.4).

    nFPM is not in the dev container, so this checks only that the overlay is a
    YAML mapping restricted to the non-identity keys; nFPM's own config check
    runs at build time. A ``staged`` package must get files from somewhere:
    either its build-command or the overlay's ``contents``.
    """
    path = repo_root / PACKAGE_OVERLAY_PATH
    overlay: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            msg = f"{source}: {PACKAGE_OVERLAY_PATH} is not valid YAML: {exc}"
            raise ConfigError(msg) from exc
        if loaded is None:
            loaded = {}
        if not isinstance(loaded, dict):
            msg = f"{source}: {PACKAGE_OVERLAY_PATH} must be a YAML mapping"
            raise ConfigError(msg)
        for key in loaded:
            if key not in _OVERLAY_ALLOWED:
                msg = (
                    f"{source}: {PACKAGE_OVERLAY_PATH}: overlay may not set {key!r} "
                    f"(allowed: {', '.join(sorted(_OVERLAY_ALLOWED))})"
                )
                raise ConfigError(msg)
        overlay = loaded
    if pkg.staged is not None and pkg.staged.build_command is None and not overlay.get("contents"):
        msg = (
            f'{source}: builder = "staged" needs [package.staged].build-command '
            f"or overlay contents in {PACKAGE_OVERLAY_PATH}"
        )
        raise ConfigError(msg)


def _check_package_python_lock(repo_root: Path, pkg: PackageConfig, source: str) -> None:
    """The Python builder installs from ``uv.lock`` only, so it must exist (spec §5.4)."""
    if pkg.builder == "python" and not (repo_root / "uv.lock").is_file():
        msg = f'{source}: builder = "python" requires a uv.lock next to {CONFIG_FILE}'
        raise ConfigError(msg)


def _warn_unrecognized_keys(raw: dict[str, Any], source: str = CONFIG_FILE) -> None:
    for section in raw:
        if section not in _KNOWN_SECTIONS:
            print(f"{source}: unrecognized section [{section}]", file=sys.stderr)
            continue
        value = raw[section]
        # [[package]] is an array of tables: check each entry's keys (spec §5.1).
        if section == "package" and isinstance(value, list):
            tables = [entry for entry in value if isinstance(entry, dict)]
        elif isinstance(value, dict):
            tables = [value]
        else:
            continue
        if section == "vm":
            continue  # [vm] keys (incl. [vm.<role>] subtables) are validated in parse_vm_stanza
        known = _KNOWN_KEYS.get(section, frozenset())
        for table in tables:
            for key in table:
                if key not in known:
                    print(
                        f"{source}: unrecognized key '{key}' in [{section}]",
                        file=sys.stderr,
                    )


def _publish_install(publish_raw: dict[str, Any], source: str) -> str | None:
    """``[publish].install``, or the deprecated ``consumer-refresh`` with a warning.

    The key was renamed with its stage (vergil-project/vergil-tooling#4590;
    spec §4.6 of epic vergil-project/.github#1440). The old name is read for
    one minor version when ``install`` is absent, warning on stderr that it is
    deprecated; both present is an error, never a silent choice between them.
    """
    if _DEPRECATED_INSTALL_KEY in publish_raw:
        if "install" in publish_raw:
            msg = (
                f"{source}: [publish] sets both install and the deprecated "
                f"{_DEPRECATED_INSTALL_KEY}; keep only install"
            )
            raise ConfigError(msg)
        print(
            f"warning: {source}: [publish].{_DEPRECATED_INSTALL_KEY} is deprecated; "
            "rename it to [publish].install",
            file=sys.stderr,
        )
        value = publish_raw[_DEPRECATED_INSTALL_KEY]
        key = _DEPRECATED_INSTALL_KEY
    else:
        value = publish_raw.get("install")
        key = "install"
    if value is not None and not isinstance(value, str):
        msg = f"{source}: [publish].{key} must be a string (got {type(value).__name__})"
        raise ConfigError(msg)
    return value


def _publish_bool(publish_raw: dict[str, Any], key: str, default: bool, source: str) -> bool:
    """``[publish].<key>`` as a bool, falling back to ``default`` when unset.

    Strictly boolean, so a mistyped value (e.g. ``release = "false"``)
    surfaces loudly rather than being coerced.
    """
    value = publish_raw.get(key, default)
    if not isinstance(value, bool):
        msg = f"{source}: [publish].{key} must be a boolean (got {value!r})"
        raise ConfigError(msg)
    return value


def _ci_bool(ci_raw: dict[str, Any], key: str, default: bool, source: str) -> bool:
    """``[ci].<key>`` as a bool, falling back to ``default`` when unset.

    Strictly boolean, so a mistyped value (e.g. ``integration-tests = "false"``)
    surfaces loudly rather than being coerced.
    """
    value = ci_raw.get(key, default)
    if not isinstance(value, bool):
        msg = f"{source}: [ci].{key} must be a boolean (got {value!r})"
        raise ConfigError(msg)
    return value


def _publish_reload_plugins(publish_raw: dict[str, Any], source: str) -> bool:
    """``[publish].reload-plugins``, default false; a non-bool value is an error."""
    return _publish_bool(publish_raw, "reload-plugins", False, source)


def _parse_raw_config(raw: dict[str, Any], source: str = CONFIG_FILE) -> VergilConfig:
    """Parse and validate a raw TOML dict into VergilConfig.

    ``source`` labels warnings and errors with the config's origin
    (e.g. a resolved file path) so multi-repo scans stay diagnosable.
    """
    project_raw = raw.get("project", {})
    for key, reason in _RETIRED_PROJECT_KEYS.items():
        if key in project_raw:
            msg = f"{source}: {reason}"
            raise ConfigError(msg)
    _warn_unrecognized_keys(raw, source)

    for required_field in _REQUIRED_PROJECT_FIELDS:
        if required_field not in project_raw or not project_raw[required_field]:
            msg = f"{source}: missing or empty required field '{required_field}'"
            raise ConfigError(msg)

    for required_field in _REQUIRED_PROJECT_FIELDS:
        value = project_raw[required_field]
        if value not in _ENUMS[required_field]:
            allowed = ", ".join(sorted(_ENUMS[required_field]))
            msg = f"{source}: invalid {required_field} '{value}' (allowed: {allowed})"
            raise ConfigError(msg)

    raw_lang = project_raw.get("primary-language", "")
    if raw_lang in _RETIRED_PRIMARY_LANGUAGES:
        msg = (
            f"{source}: primary-language '{raw_lang}' is no longer supported"
            f" ({_RETIRED_PRIMARY_LANGUAGES[raw_lang]})"
        )
        raise ConfigError(msg)
    if raw_lang and raw_lang not in _ENUMS["primary-language"]:
        allowed = ", ".join(sorted(_ENUMS["primary-language"]))
        print(
            f"warning: {source}: unrecognized primary-language '{raw_lang}'"
            f" (known: {allowed}); treating as unset",
            file=sys.stderr,
        )
        raw_lang = ""

    deps = raw.get("dependencies", {})
    if "vergil" not in deps:
        msg = f"{source}: [dependencies] must contain 'vergil'"
        raise ConfigError(msg)

    ml_raw = raw.get("markdownlint", {})
    ml_ignore = ml_raw.get("ignore", [])
    if not isinstance(ml_ignore, list) or not all(isinstance(p, str) for p in ml_ignore):
        msg = f"{source}: [markdownlint].ignore must be a list of strings"
        raise ConfigError(msg)
    ml_paths = ml_raw.get("paths", [])
    if not isinstance(ml_paths, list) or not all(isinstance(p, str) for p in ml_paths):
        msg = f"{source}: [markdownlint].paths must be a list of strings"
        raise ConfigError(msg)
    for entry in ml_paths:
        if not entry:
            msg = f"{source}: [markdownlint].paths entry '' must name a file or directory"
            raise ConfigError(msg)
        if PurePosixPath(entry) == PurePosixPath("."):
            msg = (
                f"{source}: [markdownlint].paths entry '{entry}' must name a file or directory, "
                "not the repo root"
            )
            raise ConfigError(msg)
        if PurePosixPath(entry).is_absolute() or PureWindowsPath(entry).is_absolute():
            msg = (
                f"{source}: [markdownlint].paths entry '{entry}' must be repo-relative, "
                "not absolute"
            )
            raise ConfigError(msg)
        if ".." in re.split(r"[/\\]", entry):
            msg = f"{source}: [markdownlint].paths entry '{entry}' must not contain '..'"
            raise ConfigError(msg)
    markdownlint = MarkdownlintConfig(ignore=ml_ignore, paths=ml_paths)

    ci_raw = raw.get("ci")
    if ci_raw is None:
        msg = f"{source}: missing required section [ci]"
        raise ConfigError(msg)
    # Optional: without a pin the repo follows the published version window.
    versions = ci_raw.get("versions")
    if versions is not None and (not isinstance(versions, list) or not versions):
        msg = f"{source}: [ci].versions must be a list with at least one entry"
        raise ConfigError(msg)
    if versions is not None and not all(isinstance(v, str) for v in versions):
        msg = f"{source}: [ci].versions entries must be strings"
        raise ConfigError(msg)
    primary_version = ci_raw.get("primary-version")
    if primary_version is not None and not isinstance(primary_version, str):
        got = type(primary_version).__name__
        msg = f"{source}: [ci].primary-version must be a string (got {got})"
        raise ConfigError(msg)
    # Strictly boolean: a coerced "false" would read as true and require a gate
    # the repo never runs, blocking every merge.
    images = _ci_bool(ci_raw, "images", False, source)
    integration_tests = _ci_bool(ci_raw, "integration-tests", False, source)
    ci = CiConfig(
        versions=versions,
        integration_tests=integration_tests,
        primary_version=primary_version or "",
        images=images,
    )

    publish_raw = raw.get("publish", {})
    publish = PublishConfig(
        release=_publish_bool(publish_raw, "release", False, source),
        docs=_publish_bool(publish_raw, "docs", True, source),
        install=_publish_install(publish_raw, source),
        reload_plugins=_publish_reload_plugins(publish_raw, source),
    )

    container_raw = raw.get("container")
    if container_raw is not None:
        env_prefixes = container_raw.get("env-prefixes")
        if env_prefixes is None:
            msg = f"{source}: [container] missing required field 'env-prefixes'"
            raise ConfigError(msg)
        if not isinstance(env_prefixes, list) or not all(isinstance(p, str) for p in env_prefixes):
            msg = f"{source}: [container].env-prefixes must be a list of strings"
            raise ConfigError(msg)
        system_packages = container_raw.get("system-packages", [])
        if not isinstance(system_packages, list) or not all(
            isinstance(p, str) for p in system_packages
        ):
            msg = f"{source}: [container].system-packages must be a list of strings"
            raise ConfigError(msg)
        build_command = container_raw.get("build-command")
        if build_command is not None and not isinstance(build_command, str):
            msg = f"{source}: [container].build-command must be a string"
            raise ConfigError(msg)
        build_cache_files = container_raw.get("build-cache-files", [])
        if not isinstance(build_cache_files, list) or not all(
            isinstance(p, str) for p in build_cache_files
        ):
            msg = f"{source}: [container].build-cache-files must be a list of strings"
            raise ConfigError(msg)
        prefix = container_raw.get("prefix")
        if prefix is not None and (not isinstance(prefix, str) or prefix not in VALID_PREFIXES):
            msg = f'{source}: [container].prefix must be "dev" or "prod", got {prefix!r}'
            raise ConfigError(msg)
        container = ContainerConfig(
            env_prefixes=env_prefixes,
            system_packages=system_packages,
            build_command=build_command,
            build_cache_files=build_cache_files,
            prefix=prefix,
        )
    else:
        container = ContainerConfig(env_prefixes=[], system_packages=[])

    validation_raw = raw.get("validation")
    if validation_raw is not None:
        container_command = validation_raw.get("container-command")
        if container_command is None:
            msg = f"{source}: [validation] missing required field 'container-command'"
            raise ConfigError(msg)
        if not isinstance(container_command, str) or not container_command.strip():
            msg = f"{source}: [validation].container-command must be a non-empty string"
            raise ConfigError(msg)
        validation = ValidationConfig(container_command=container_command)
    else:
        validation = ValidationConfig(container_command=DEFAULT_VALIDATION_COMMAND)

    actions_raw = raw.get("actions")
    if actions_raw is not None:
        extra_patterns = actions_raw.get("extra-allowed-patterns", [])
        if not isinstance(extra_patterns, list) or not all(
            isinstance(p, str) for p in extra_patterns
        ):
            msg = f"{source}: [actions].extra-allowed-patterns must be a list of strings"
            raise ConfigError(msg)
        actions = ActionsConfig(extra_allowed_patterns=extra_patterns)
    else:
        actions = ActionsConfig(extra_allowed_patterns=[])

    project = ProjectConfig(
        repository_type=project_raw["repository-type"],
        versioning_scheme=project_raw["versioning-scheme"],
        branching_model=project_raw["branching-model"],
        release_model=project_raw["release-model"],
        primary_language=raw_lang or None,
    )
    return VergilConfig(
        project=project,
        dependencies=dict(deps),
        markdownlint=markdownlint,
        ci=ci,
        publish=publish,
        container=container,
        validation=validation,
        actions=actions,
        cpp=_parse_cpp_config(raw, source),
        typescript=_parse_typescript_config(raw, source),
        test=_parse_test_config(raw, source),
        vm=parse_vm_stanza(raw, source),
        packages=_parse_packages(raw, source),
        dependency_update=_parse_dependency_update(raw, source),
        upstream_refresh=_parse_upstream_refresh(raw, source),
        merge_review=_parse_merge_review(raw, source),
    )


def read_config(repo_root: Path) -> VergilConfig:
    """Parse, validate, and return ``vergil.toml``."""
    config_path = repo_root / CONFIG_FILE
    if not config_path.is_file():
        msg = f"{CONFIG_FILE} not found at {repo_root}"
        raise FileNotFoundError(msg)

    try:
        with config_path.open("rb") as f:
            raw = tomllib.load(f)
    except tomllib.TOMLDecodeError as exc:
        msg = f"{config_path} is not valid TOML: {exc}"
        raise ConfigError(msg) from exc

    cfg = _parse_raw_config(raw, source=str(config_path))
    source = str(config_path)
    if len(cfg.packages) > 1 and (repo_root / PACKAGE_OVERLAY_PATH).is_file():
        # A shared overlay would be applied to every package (spec §5.1).
        msg = (
            f"{source}: {PACKAGE_OVERLAY_PATH} applies only to a single [package]; "
            f"this repo declares {len(cfg.packages)} [[package]] entries"
        )
        raise ConfigError(msg)
    for pkg in cfg.packages:
        _check_package_overlay(repo_root, pkg, source)
        _check_package_python_lock(repo_root, pkg, source)
    return cfg


def vrg_install_tag(repo_root: Path) -> str:
    """Return the ``[dependencies].vergil`` value for runtime install.

    Checks ``VRG_DOCKER_INSTALL_TAG`` env var first (override).
    """
    override = os.environ.get("VRG_DOCKER_INSTALL_TAG")
    if override:
        return override
    cfg = read_config(repo_root)
    return cfg.dependencies["vergil"]


def integration_branch(repo_root: Path) -> str:
    """Return the branch feature work integrates into, per the branching model.

    A missing ``vergil.toml`` raises ``FileNotFoundError``, and so does a
    malformed one (``ConfigError``): no default is substituted, so the caller
    never integrates into a guessed branch. The parser already rejects an
    unknown ``branching-model``, so the lookup always succeeds.
    """
    cfg = read_config(repo_root)
    return INTEGRATION_BRANCH_BY_MODEL[cfg.project.branching_model]


def declared_primary_language(repo_root: Path) -> str | None:
    """Return the repo's asserted ``[project].primary-language``, or ``None``.

    This is the *asserted* language from ``vergil.toml`` — authoritative for
    container/image selection, exactly as ``vrg-validate`` already trusts it to
    pick its check pipeline. Asserting the language lets a repo be bootstrapped
    before any filesystem language markers exist (issue #2858): a freshly created
    C++ repo declares ``primary-language = "cpp"`` and gets the C++ image
    immediately, even though it has no ``CMakeLists.txt``/``conanfile`` yet.

    Returns ``None`` — the caller falls back to filesystem detection — when the
    repo has no ``vergil.toml`` or declares no ``primary-language``. A
    ``ConfigError`` from a malformed config propagates; a silent default is
    exactly how the run and validate paths drifted apart in the first place.

    Kept: the missing-file default is deliberate. ``vrg-container-run`` image
    selection, the gitignore and language-file audits, and the dependabot
    ecosystem list all run on repos that may have no ``vergil.toml`` (a repo
    being bootstrapped, or a non-managed repo), and each is documented to fall
    back to filesystem detection or a base-only result there. A ``vergil.toml``
    that exists but is malformed still raises.
    """
    try:
        cfg = read_config(repo_root)
    except FileNotFoundError:
        return None
    return cfg.project.primary_language


def container_env_prefixes(repo_root: Path) -> list[str]:
    """Return ``[container].env-prefixes`` from vergil.toml, or ``[]``.

    Kept: ``vrg-container-run`` (and ``vrg-container-docs``) run in repos with no
    ``vergil.toml`` and pass no env prefixes there. A malformed config still raises.
    """
    try:
        cfg = read_config(repo_root)
    except FileNotFoundError:
        return []
    return cfg.container.env_prefixes


def container_prefix(repo_root: Path) -> str | None:
    """Return ``[container].prefix`` from vergil.toml, or ``None`` when unset.

    The parser has already limited the value to ``"dev"`` or ``"prod"``. A repo
    with no ``vergil.toml`` has no setting (``None``). The shared resolver,
    ``vergil_tooling.lib.container.resolve_prefix``, applies the flag and the
    default around it. A malformed config still raises.
    """
    try:
        cfg = read_config(repo_root)
    except FileNotFoundError:
        return None
    return cfg.container.prefix


def container_system_packages(repo_root: Path) -> list[str]:
    """Return ``[container].system-packages`` from vergil.toml, or ``[]``.

    The single reader of the key; the local cache build and the CI setup step
    both resolve packages through this. Debian ``apt`` package names.

    Kept: the cached-image build reached from ``vrg-container-run`` resolves this
    on repos with no ``vergil.toml``, where no system packages are declared. A
    malformed config still raises.
    """
    try:
        cfg = read_config(repo_root)
    except FileNotFoundError:
        return []
    return cfg.container.system_packages


def container_build_command(repo_root: Path) -> str | None:
    """Return ``[container].build-command`` from vergil.toml, or ``None``.

    The single reader of the key; the local cache build and the CI setup step
    both resolve the command through this. Must install outside ``/workspace``
    (the runtime bind-mount masks workspace paths). Epic vergil-project/.github#291.

    Kept: ``vrg-container-run`` consults this on repos with no ``vergil.toml``,
    where no build-command is declared. A malformed config still raises.
    """
    try:
        cfg = read_config(repo_root)
    except FileNotFoundError:
        return None
    return cfg.container.build_command


def container_build_cache_files(repo_root: Path) -> list[str]:
    """Return ``[container].build-cache-files`` from vergil.toml, or ``[]``.

    Repo-relative files the build-command reads; folded into the image cache
    hash so a dependency bump rebuilds. Epic vergil-project/.github#291.

    Kept: the image-cache hash reached from ``vrg-container-run`` runs on repos
    with no ``vergil.toml``, where no extra cache files are declared. A malformed
    config still raises.
    """
    try:
        cfg = read_config(repo_root)
    except FileNotFoundError:
        return []
    return cfg.container.build_cache_files


def dependency_update_hook(repo_root: Path) -> str | None:
    """Return ``[dependency-update].hook`` from vergil.toml, or None when unset.

    ``FileNotFoundError`` and ``ConfigError`` propagate: callers check for
    vergil.toml first, and a malformed table must fail loud.
    """
    return read_config(repo_root).dependency_update.hook


def validation_container_command(repo_root: Path) -> str:
    """Return ``[validation].container-command`` from vergil.toml.

    Falls back to :data:`DEFAULT_VALIDATION_COMMAND` (``"vrg-validate"``) when
    the repo declares no override or has no ``vergil.toml``. ``ConfigError``
    from a malformed config propagates, matching :func:`container_env_prefixes`.

    Kept: ``vrg-container-run`` must run its command on a repo with no
    ``vergil.toml`` (see its ``test_validate_default_no_override_passthrough``),
    and the default is exactly the unrewritten ``vrg-validate`` entry point.
    """
    try:
        cfg = read_config(repo_root)
    except FileNotFoundError:
        return DEFAULT_VALIDATION_COMMAND
    return cfg.validation.container_command
