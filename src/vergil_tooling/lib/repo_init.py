"""Interactive wizard for bootstrapping VERGIL-managed repositories."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from importlib import metadata, resources
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, cast

if TYPE_CHECKING:
    from collections.abc import Callable

    from vergil_tooling.lib.github_config import DesiredState
    from vergil_tooling.lib.versions.resolve import Resolution

from vergil_tooling.lib import dependabot, git, github, gitignore, lang_scaffold, repo_config
from vergil_tooling.lib.config import _ENUMS, CONFIG_FILE, ConfigError, _ci_bool, _publish_bool
from vergil_tooling.lib.labels import sync_labels
from vergil_tooling.lib.output import emit_error, emit_warning
from vergil_tooling.lib.secrets_inherit import ACTIONS_REPO

_CHECKPOINT_RE = re.compile(r"chore\(init\): step (\d+) -")


def default_vergil_series() -> str:
    """``vX.Y`` of the installed vergil-tooling: new repos pin the series that made them.

    Replaces the hard-coded ``v2.1`` pin (issue #3252) so generated
    ``uses:`` refs and the ``[dependencies] vergil`` default follow the
    tooling's own release line.
    """
    major, minor = metadata.version("vergil-tooling").split(".")[:2]
    return f"v{major}.{minor}"


def _uses_line(workflow: str, vergil_version: str) -> str:
    """A ``uses:`` line calling a vergil-actions reusable workflow at *vergil_version*."""
    return (
        "    uses: vergil-project/vergil-actions/.github/workflows/"
        f"{workflow}.yml@{vergil_version}\n"
    )


@dataclass
class RepoInitContext:
    """Mutable state carried through the wizard."""

    org: str
    name: str
    adopt: bool = False
    description: str = ""
    work_dir: Path | None = None
    # Where the clone's parent directory is. ``None`` means "use CWD" — the
    # historical default. An explicit ``--target-dir`` names the parent so the
    # clone target is a property of the caller's intent, not of wherever they
    # happened to be standing (#2717).
    target_dir: Path | None = None
    completed_steps: set[int] = field(default_factory=set)

    # vergil.toml fields (populated by step 3 prompts)
    repository_type: str = ""
    primary_language: str = ""
    branching_model: str = ""
    versioning_scheme: str = ""
    release_model: str = ""
    # The [ci].versions pin; empty means the repo follows the version window.
    ci_versions: list[str] = field(default_factory=list)
    integration_tests: bool = False
    publish_release: bool = False
    publish_docs: bool = True
    vergil_version: str = field(default_factory=default_vergil_series)
    license_type: str = "MIT"
    initial_version: str = "0.1.0"
    # True when vergil.toml declares ``[package]`` (epic
    # vergil-project/.github#356). Never prompted: it is read from an existing
    # vergil.toml on adopt, and drives the ``package`` CI job (issue #3144).
    package: bool = False
    # The resolver's answer for the vergil.toml step 3 writes (epic
    # vergil-project/.github#407). It names the generated release job's
    # container; None for a repo with no language.
    resolution: Resolution | None = None

    # Non-interactive mode (issue #2382): resolve every value from a flag and
    # never prompt. The wizard fails loud on a missing required value rather
    # than silently defaulting.
    non_interactive: bool = False

    # Flag overrides carried into the wizard. ``None`` means the flag was not
    # supplied on the CLI — distinct from a value that merely equals a default —
    # so a resolver can tell "not provided" from "provided as the default".
    opt_description: str | None = None
    opt_repository_type: str | None = None
    opt_primary_language: str | None = None
    opt_branching_model: str | None = None
    opt_versioning_scheme: str | None = None
    opt_release_model: str | None = None
    opt_ci_versions: str | None = None
    opt_integration_tests: bool | None = None
    # The answer to 'Integration tests?' when run_wizard asked it before step 1
    # (issue #4462); None when it was not asked there. Only False is ever
    # stored: a yes is refused on the spot.
    answered_integration_tests: bool | None = None
    opt_publish_release: bool | None = None
    opt_publish_docs: bool | None = None
    opt_vergil_version: str | None = None
    opt_license_type: str | None = None
    opt_initial_version: str | None = None

    @property
    def repo(self) -> str:
        return f"{self.org}/{self.name}"


def detect_completed_steps(log_output: str) -> set[int]:
    """Parse git log output for checkpoint markers."""
    steps: set[int] = set()
    for line in log_output.splitlines():
        m = _CHECKPOINT_RE.search(line)
        if m:
            steps.add(int(m.group(1)))
    return steps


def cwd_repo_slug() -> str | None:
    """Return the ``OWNER/REPO`` of the current directory's git remote, or None.

    Used to tell whether the caller is standing inside a git repository and, if
    so, which one — the fact that resolves both #2717 hazards: resume state must
    only be trusted when CWD *is* the target's clone, and a new-repo bootstrap
    must not run from inside an unrelated repo. Returns None when CWD is not a
    git repo, has no remote, or ``gh`` is unavailable — every "cannot tell"
    outcome maps to "not inside a known repo", which the callers treat as the
    safe, non-blocking default.
    """
    try:
        slug = github.current_repo()
    except subprocess.CalledProcessError, OSError:
        return None
    return slug or None


def foreign_repo_refusal(ctx: RepoInitContext) -> str | None:
    """Refusal message if a *new-repo* run would bootstrap from inside another repo.

    Bootstrapping a new repo derives its clone target from CWD and (historically)
    its resume state too. Running from inside an unrelated Vergil/git repo makes
    both wrong: the clone would nest inside that repo, and the resume scan would
    read that repo's `chore(init): step N -` commits (#2717). Refuse *before* any
    side effect — notably before step 1 creates the remote — unless ``--target-dir``
    names where the clone goes. Returns None when there is nothing to refuse: an
    adopt run (CWD is the target by design), an explicit ``--target-dir``, CWD not
    inside a repo, or CWD already inside the target's own clone.
    """
    if ctx.adopt or ctx.target_dir is not None:
        return None
    # If the clone's org-layout parent is derivable from CWD, the clone lands
    # correctly beside sibling repos (step_clone derives it) and resume state is
    # already CWD-guarded in run_wizard, so launching from a subdirectory — even
    # another repo's clone, like the org .github — is safe. Only refuse when the
    # layout is NOT derivable and CWD sits inside an unrelated repo (#2225, #2717).
    if derive_clone_parent(ctx.org) is not None:
        return None
    inside = cwd_repo_slug()
    if inside is None or inside.lower() == ctx.repo.lower():
        return None
    return (
        f"Refusing to bootstrap {ctx.repo} from inside {inside}: the current "
        "directory is a different repository, so the clone would nest inside it and "
        "resume state would be read from the wrong repo. Run from the parent "
        "directory where sibling repos live, or pass --target-dir <parent>."
    )


def prompt_choice(label: str, options: list[str], *, default: str = "") -> str:
    """Present a numbered list of options and return the chosen value."""
    print(f"\n{label}:")
    for i, opt in enumerate(options, 1):
        marker = " (default)" if opt == default else ""
        print(f"  {i}. {opt}{marker}")

    while True:
        hint = f" [{default}]" if default else ""
        raw = input(f"  Choice{hint}: ").strip()
        if not raw and default:
            return default
        try:
            idx = int(raw)
            if 1 <= idx <= len(options):
                return options[idx - 1]
        except ValueError:
            pass
        print(f"  Enter a number between 1 and {len(options)}.")


def prompt_multi_choice(label: str, options: list[str]) -> list[int]:
    """Present a numbered list; return the chosen 0-based indices.

    Accepts a comma- or space-separated list of numbers, or ``all`` for
    every option. Re-prompts on invalid or out-of-range input or an empty
    selection — the caller wants at least one.
    """
    print(f"\n{label}:")
    for i, opt in enumerate(options, 1):
        print(f"  {i}. {opt}")
    while True:
        raw = input("  Select (comma-separated numbers, or 'all'): ").strip().lower()
        if raw == "all":
            return list(range(len(options)))
        tokens = [t for t in raw.replace(",", " ").split() if t]
        try:
            chosen = sorted({int(t) for t in tokens})
        except ValueError:
            print(f"  Enter numbers between 1 and {len(options)}, or 'all'.")
            continue
        if chosen and all(1 <= n <= len(options) for n in chosen):
            return [n - 1 for n in chosen]
        print(f"  Enter numbers between 1 and {len(options)}, or 'all'.")


def prompt_language(*, default: str = "") -> str:
    """Prompt for the primary language, with an explicit no-language option.

    "No primary language" is the *absence* of a language, not a sixth language.
    It is presented as a separate "0. None of the above" choice, set apart from
    the real languages, and maps to an empty string so the caller omits the
    ``primary-language`` key entirely (see issue #1579). This is deliberately
    asymmetric with the other enums (e.g. ``versioning-scheme``), which encode
    their no-op as a literal ``none`` member.
    """
    languages = sorted(_ENUMS["primary-language"])
    print("\nPrimary language:")
    for i, lang in enumerate(languages, 1):
        marker = " (default)" if lang == default else ""
        print(f"  {i}. {lang}{marker}")
    print()
    none_marker = " (default)" if not default else ""
    print(f"  0. None of the above — this repo has no primary language{none_marker}")

    while True:
        hint = f" [{default}]" if default else " [none]"
        raw = input(f"  Choice{hint}: ").strip()
        if not raw:
            return default  # may be "" → no primary language
        if raw == "0":
            return ""
        try:
            idx = int(raw)
            if 1 <= idx <= len(languages):
                return languages[idx - 1]
        except ValueError:
            pass
        print(f"  Enter 0–{len(languages)}.")


def prompt_yes_no(label: str, *, default: bool | None = None) -> bool:
    """Prompt for a yes/no answer."""
    hint_map = {True: " [Y/n]", False: " [y/N]", None: " [y/n]"}
    hint = hint_map[default]
    while True:
        raw = input(f"{label}{hint}: ").strip().lower()
        if not raw and default is not None:
            return default
        if raw in ("y", "yes"):
            return True
        if raw in ("n", "no"):
            return False
        print("  Enter y or n.")


def prompt_free_text(
    label: str,
    *,
    default: str = "",
    required: bool = True,
) -> str:
    """Prompt for free-text input."""
    while True:
        hint = f" [{default}]" if default else ""
        raw = input(f"{label}{hint}: ").strip()
        if not raw and default:
            return default
        if raw:
            return raw
        if not required:
            return ""
        print("  This field is required.")


def _resolve[T](
    override: T | None,
    *,
    non_interactive: bool,
    default: T,
    prompt: Callable[[], T],
) -> T:
    """Resolve a wizard value: flag override, else default (non-interactive),
    else prompt.

    An explicit flag override always wins. With no override, a
    ``--non-interactive`` run takes the documented default (which mirrors the
    interactive default exactly), while an interactive run prompts. Required
    values that have no sensible default are validated up front — see
    ``parse_args`` and ``step_generate_config`` (issue #2382).
    """
    if override is not None:
        return override
    if non_interactive:
        return default
    return prompt()


def _load_data_file(filename: str) -> str:
    """Load a file from the vergil_tooling.data package."""
    ref = resources.files("vergil_tooling.data").joinpath(filename)
    return ref.read_text(encoding="utf-8")


def render_claude_settings() -> str:
    """Return the .claude/settings.json text: the packaged template.

    The audit requires the repo file to equal the template after JSON
    parsing. The marketplace definition lives only in the user settings, so
    nothing is seeded (epic vergil-project/.github#558).
    """
    return repo_config.render_claude_settings()


def _load_license(license_type: str) -> str:
    """Load a license template from vergil_tooling.data.licenses."""
    filename_map = {
        "GPL-3.0": "gpl-3.0.txt",
        "MIT": "mit.txt",
        "Apache-2.0": "apache-2.0.txt",
    }
    filename = filename_map[license_type]
    ref = resources.files("vergil_tooling.data").joinpath("licenses").joinpath(filename)
    return ref.read_text(encoding="utf-8")


def render_vergil_toml(ctx: RepoInitContext) -> str:
    """Render vergil.toml from wizard answers."""
    pin = ", ".join(f'"{v}"' for v in ctx.ci_versions)
    versions_line = f"versions = [{pin}]\n" if ctx.ci_versions else ""
    lang_line = f'primary-language = "{ctx.primary_language}"\n' if ctx.primary_language else ""
    return (
        "[project]\n"
        f'repository-type = "{ctx.repository_type}"\n'
        f'versioning-scheme = "{ctx.versioning_scheme}"\n'
        f'branching-model = "{ctx.branching_model}"\n'
        f'release-model = "{ctx.release_model}"\n'
        f"{lang_line}"
        "\n"
        "[ci]\n"
        f"{versions_line}"
        f"integration-tests = {'true' if ctx.integration_tests else 'false'}\n"
        "\n"
        "[publish]\n"
        f"release = {'true' if ctx.publish_release else 'false'}\n"
        f"docs = {'true' if ctx.publish_docs else 'false'}\n"
        "\n"
        "[dependencies]\n"
        f'vergil = "{ctx.vergil_version}"\n'
    )


# Top-level vergil.toml tables :func:`render_vergil_toml` owns. Every other
# table (``[package]``, ``[container]``, ``[validation]`` ...) is hand-authored
# and must survive an adopt re-run verbatim (issue #3144).
_MANAGED_TOML_TABLES = frozenset({"project", "ci", "publish", "dependencies"})

# A ``[table]`` / ``[[array-of-tables]]`` header line. The key class excludes
# commas and brackets so a nested-array value line (``  ["a", "b"],``) is never
# mistaken for a header.
_TOML_HEADER_RE = re.compile(r"^\s*\[\[?\s*([A-Za-z0-9_\-.\"' ]+?)\s*\]\]?\s*(?:#.*)?$")


def _unmanaged_toml_sections(text: str, parsed: dict[str, Any]) -> str:
    """Return the verbatim text of every table ``render_vergil_toml`` does not own.

    ``text`` is the existing vergil.toml and ``parsed`` its ``tomllib`` load. The
    extraction is line-based (header to next header), so it is verified: the
    result must re-parse to exactly the unmanaged tables of ``parsed``. Anything
    else (a table defined by a dotted key before the first header, a
    header-looking line inside a multi-line string) raises instead of silently
    dropping hand-authored config.
    """
    kept: list[str] = []
    keep = False
    for line in text.splitlines(keepends=True):
        m = _TOML_HEADER_RE.match(line)
        if m:
            top = m.group(1).split(".", 1)[0].strip().strip("\"'")
            keep = top not in _MANAGED_TOML_TABLES
        if keep:
            kept.append(line)
    out = "".join(kept).rstrip("\n")
    out = out + "\n" if out else ""

    expected = {k: v for k, v in parsed.items() if k not in _MANAGED_TOML_TABLES}
    msg = (
        "repo-init cannot preserve the hand-authored vergil.toml tables "
        f"{sorted(expected)} verbatim; move them to plain [table] sections "
        "(no dotted top-level keys, no header-like lines inside strings) and re-run."
    )
    import tomllib

    try:
        reparsed = tomllib.loads(out)
    except tomllib.TOMLDecodeError as exc:
        raise RuntimeError(msg) from exc
    if reparsed != expected:
        raise RuntimeError(msg)
    return out


def render_claude_md(ctx: RepoInitContext) -> str:
    """Render CLAUDE.md with project header + marker-delimited consumer template."""
    consumer = _load_data_file("claude_md_consumer.md")
    header = (
        "# CLAUDE.md\n"
        "\n"
        "This file provides guidance to Claude Code when working in this repository.\n"
        "\n"
        f"**Project name**: {ctx.name}\n"
        "\n"
    )
    return (
        header
        + repo_config.CLAUDE_MD_MARKER_BEGIN
        + "\n"
        + consumer
        + repo_config.CLAUDE_MD_MARKER_END
        + "\n"
    )


def render_readme(ctx: RepoInitContext) -> str:
    """Render README.md from wizard context."""
    lines = [
        f"# {ctx.name}\n",
        "\n",
        f"{ctx.description}\n",
        "\n",
        "## Table of Contents\n",
        "\n",
        "- [Status](#status)\n",
        "- [Overview](#overview)\n",
        "- [Getting Started](#getting-started)\n",
        "- [License](#license)\n",
        "\n",
        "## Status\n",
        "\n",
        "Early development\n",
        "\n",
        "## Overview\n",
        "\n",
        "TODO\n",
        "\n",
        "## Getting Started\n",
        "\n",
    ]
    if ctx.publish_docs:
        lines.append(f"See the [documentation](https://{ctx.org}.github.io/{ctx.name}/).\n")
    else:
        lines.append("See the documentation in the `docs/` directory.\n")
    lines.extend(
        [
            "\n",
            "## License\n",
            "\n",
        ]
    )
    if ctx.license_type != "none":
        lines.append(f"{ctx.license_type} — see [LICENSE](LICENSE).\n")
    else:
        lines.append("See [LICENSE](LICENSE).\n")
    return "".join(lines)


def render_gitignore(lang: str | None) -> str:
    """Render the composed base + language managed block for a scaffolded repo.

    Emits ``gitignore.render_block(lang)`` — the fenced ``base + <language>``
    managed block (base-only when ``lang`` contributes no fragment). Scaffolding
    and the audit check (`repo_config._check_gitignore`) both render through the
    same ``gitignore`` module, so a freshly scaffolded ``.gitignore`` is
    audit-clean by construction and the two can never diverge (epic
    vergil-project/.github#325).

    ``lang`` is the repo's resolved fragment language: the caller normalizes
    ``[project].primary-language`` to ``None`` for any language without a managed
    fragment, the same rule the audit uses (`repo_config._gitignore_language`).
    """
    return gitignore.render_block(lang)


def _container_suffix(resolution: Resolution | None) -> str:
    """The dev container image suffix of the resolved primary version.

    Read from the version window through the resolver: ``python``, or the
    family for a family-keyed language (``cpp-clang``, ``ts-node``). A repo
    with no language uses ``base``.
    """
    from vergil_tooling.lib.versions.resolve import NO_LANGUAGE_SUFFIX

    return resolution.primary_container_suffix if resolution else NO_LANGUAGE_SUFFIX


_SECRETS_INHERIT_LINES = (
    "    # `inherit` within vergil-project: it carries the App keys from the\n",
    "    # `automation` environment and any signing or registry secrets the\n",
    "    # callee declares. Allowed only for the App-key workflows (vrg-validate's\n",
    "    # secrets-inherit check).\n",
    "    secrets: inherit\n",
)
"""The ``secrets:`` of every generated job calling an App-key workflow.

The automation App keys, and every other secret that can write or act, live
only in the repo's ``automation`` environment (epic
vergil-project/.github#1384). Within vergil-project each generated caller of
an App-key workflow (``cd-docs``, ``cd-release``, ``ops-epic-rollup``,
``ops-github-config``) inherits, superseding the explicit App-key maps of
issue #4747 and epic vergil-project/.github#1494. ``inherit`` is the chosen
in-org shape: it also carries a ``[package]`` repo's signing secrets and the
rust publisher's ``CARGO_REGISTRY_TOKEN`` to ``cd-release``. Every such
workflow is on :data:`~vergil_tooling.lib.secrets_inherit.INHERIT_ALLOWED`.

``inherit`` reaches only a reusable workflow in the caller's own organization
or enterprise, so a repo outside the vergil-actions organization passes the
keys by name instead (:func:`_app_key_secrets_lines`, issue #5108). Keys
passed by name do reach a cross-org reusable workflow from the
``automation`` environment: the probe of 2026-11-24
(logical-minds-foundry/mq-gateway-replay-lab run 45390389192) showed it,
superseding the vergil-project/packages#6 note that environment secrets
reach a cross-repo callee only under ``inherit``.
"""

#: The organization that holds the vergil-actions reusable workflows.
_ACTIONS_ORG = ACTIONS_REPO.split("/", 1)[0]


def _app_key_secrets_lines(org: str, *, cargo_token: bool = False) -> list[str]:
    """The ``secrets:`` lines of a generated job that calls an App-key workflow.

    A repo in the vergil-actions organization (*org*, case-insensitive)
    inherits (:data:`_SECRETS_INHERIT_LINES`). GitHub passes ``secrets:
    inherit`` only to a reusable workflow in the same organization or
    enterprise, so for any other organization it would pass nothing and the
    call would fail for want of ``APP_CLIENT_ID`` (issue #5108). Those repos
    pass the App keys by name, and *cargo_token* adds the rust publisher's
    ``CARGO_REGISTRY_TOKEN``, which ``inherit`` carries in-org.
    """
    if org.lower() == _ACTIONS_ORG:
        return list(_SECRETS_INHERIT_LINES)
    names = ["APP_CLIENT_ID", "APP_PRIVATE_KEY"]
    if cargo_token:
        names.append("CARGO_REGISTRY_TOKEN")
    return [
        "    # By name, not inherit: GitHub passes `secrets: inherit` only to a\n",
        "    # reusable workflow in the caller's own organization or enterprise.\n",
        "    secrets:\n",
        *(f"      {name}: ${{{{ secrets.{name} }}}}\n" for name in names),
    ]


def render_ci_workflow(ctx: RepoInitContext) -> str:
    """Render .github/workflows/ci.yml."""
    from vergil_tooling.lib.github_config import CODEQL_LANGUAGES
    from vergil_tooling.lib.languages import CheckKind, language_commands

    lang_yaml = ctx.primary_language or ""
    # A no-primary-language repo must emit a bare `language:` — writing
    # `language: {empty}` leaves a trailing space that fails yamllint
    # trailing-spaces (issue #1993).
    lang_line = f"      language: {lang_yaml}\n" if lang_yaml else "      language:\n"
    # ci.yml is a thin caller: it passes only ``language:`` and
    # ``container-suffix:``. The reusable workflows resolve ``versions`` and the
    # container tag from ``vergil.toml`` themselves, so the caller no longer
    # emits ``versions:``/``container-tag:`` (epic vergil-project/.github#338).
    # Deprecated no-op inputs are not emitted either: ``container-suffix`` on
    # the security job, ``run-standards`` on ci-security.yml, and
    # ``run-release`` on ci-version-bump.yml, whose gate now follows
    # ``release-model`` in vergil.toml (issue #3387).
    suffix = _container_suffix(ctx.resolution)

    has_audit = len(language_commands(ctx.primary_language, CheckKind.AUDIT)) > 0
    has_test = (
        len(language_commands(ctx.primary_language, CheckKind.TEST)) > 0 or ctx.integration_tests
    )

    lines = [
        "name: CI\n",
        "\n",
        "on:\n",
        "  pull_request:\n",
        "  workflow_call:\n",
        "    inputs:\n",
        "      run-security:\n",
        "        type: boolean\n",
        "        default: true\n",
        "\n",
        "permissions:\n",
        "  contents: read\n",
        "\n",
        "concurrency:\n",
        "  group: ${{ github.workflow }}-${{ github.ref }}\n",
        "  cancel-in-progress: true\n",
        "\n",
        "jobs:\n",
    ]

    if has_audit:
        lines.extend(
            [
                "  audit:\n",
                _uses_line("ci-audit", ctx.vergil_version),
                "    with:\n",
                lang_line,
                f"      container-suffix: {suffix}\n",
                "\n",
            ]
        )

    lines.extend(
        [
            "  quality:\n",
            _uses_line("ci-quality", ctx.vergil_version),
            "    with:\n",
            lang_line,
            f"      container-suffix: {suffix}\n",
            "\n",
            "  security:\n",
            _uses_line("ci-security", ctx.vergil_version),
            "    permissions:\n",
            "      contents: read\n",
            "      security-events: write\n",
            "    with:\n",
            lang_line,
            "      run-security: ${{ inputs.run-security != 'false' }}\n",
        ]
    )

    # The same set decides whether the CI-gates ruleset requires CodeQL, so the
    # ruleset never waits on a check this ci.yml skips (issue #4381).
    if ctx.primary_language not in CODEQL_LANGUAGES:
        lines.append("      run-codeql: false\n")

    # Docs build gate — emitted on pull_request when the repo publishes docs, so
    # the ``docs / docs`` context the CI-gates ruleset requires actually reports
    # on a PR. Without it the ruleset waits on a context only the push-triggered
    # cd.yml produces, blocking every merge with green checks (issue #2720).
    # ci-docs.yml self-guards to a no-op pass when there is no mkdocs config.
    if ctx.publish_docs:
        lines.extend(
            [
                "\n",
                "  docs:\n",
                _uses_line("ci-docs", ctx.vergil_version),
            ]
        )

    if has_test:
        lines.extend(
            [
                "\n",
                "  test:\n",
                _uses_line("ci-test", ctx.vergil_version),
                "    with:\n",
                lang_line,
                f"      container-suffix: {suffix}\n",
            ]
        )

    if ctx.release_model != "none":
        lines.extend(
            [
                "\n",
                "  version:\n",
                _uses_line("ci-version-bump", ctx.vergil_version),
                "    with:\n",
                lang_line,
                f"      container-suffix: {suffix}\n",
            ]
        )

    # OS-package build + install-test (epic vergil-project/.github#356, spec
    # §8.1), only for a repo with [package] — ci-package.yml fails without one.
    # No inputs: package-tier stays "auto" (full matrix for release PRs and
    # non-PR events, reduced otherwise), as in vergil-tooling's own ci.yml. The
    # job key `package` yields the `package / evidence` gate the CI-gates
    # ruleset requires for [package] repos (issue #3144).
    if ctx.package:
        lines.extend(
            [
                "\n",
                "  # Build and install-test the .deb/.rpm on every default target\n",
                "  # (spec §8.1). Surfaces as the `package / evidence` gate.\n",
                "  package:\n",
                _uses_line("ci-package", ctx.vergil_version),
            ]
        )

    return "".join(lines)


# The `if:` of the generated cd.yml's release job: a push to `main`, except the
# push that creates the branch (issue #4580; see render_cd_workflow).
CD_RELEASE_CONDITION = "github.ref == 'refs/heads/main' && !github.event.created"


def render_cd_workflow(ctx: RepoInitContext) -> str:
    """Render .github/workflows/cd.yml."""
    permissions = ["  contents: write\n"]
    if ctx.publish_release:
        # The release job inherits these top-level permissions (it sets no block
        # of its own). cd-release.yml@v2.1 requests actions:read; GitHub validates
        # reusable-workflow permissions at parse time, so omitting it fails the
        # whole CD run with startup_failure on every push — even though the job is
        # if:main-gated (if is evaluated after parse). Keep actions:read here in
        # sync with whatever cd-release.yml requires (issue #2392).
        permissions = [
            "  actions: read\n",
            "  attestations: write\n",
            "  contents: write\n",
            "  id-token: write\n",
            "  pull-requests: write\n",
        ]

    lines = [
        "name: CD\n",
        "\n",
        "on:\n",
        "  push:\n",
        "    branches: [develop, main]\n",
        "  workflow_dispatch:\n",
        "\n",
        "permissions:\n",
        *permissions,
        "\n",
        "jobs:\n",
    ]

    if ctx.publish_docs:
        # cd-docs reports its failures with the automation App's token (epic
        # vergil-project/.github#1494, spec §5.6; issue #4965), read from the
        # automation environment, so an in-org call inherits and any other
        # passes the keys by name (issue #5108).
        lines.extend(
            [
                "  docs:\n",
                _uses_line("cd-docs", ctx.vergil_version),
                "    permissions:\n",
                "      contents: write\n",
                *_app_key_secrets_lines(ctx.org),
            ]
        )

    if ctx.publish_release:
        suffix = _container_suffix(ctx.resolution)
        # No ``container-tag:``: cd-release derives the release image tag from
        # the resolver's primary, exactly as ci.yml's thin caller does (issue
        # #3484, vergil-project/vergil-actions#1017).
        #
        # The push that creates `main` (the wizard's step 8) is not a release:
        # no release PR produced it, so cd-release's CI-evidence gate could
        # only fail on it ("cannot resolve release PR") and every new repo
        # would start with a red CD run (issue #4580). GitHub sets `created` on
        # the push event that creates a ref, so that one push skips the job. A
        # push to an existing `main` with no release PR still runs it, and
        # still fails the gate.
        lines.append("\n")
        lines.extend(
            [
                "  release:\n",
                "    # Skips the push that creates `main`, which no release PR produced.\n",
                f"    if: {CD_RELEASE_CONDITION}\n",
                _uses_line("cd-release", ctx.vergil_version),
                "    with:\n",
                f"      language: {suffix}\n",
            ]
        )
        # cd-release pushes the release tags with the automation App's token
        # (issue #4747), and a [package] repo's package-sign job reads its
        # `package-signing` environment (issue #3144): in-org, both reach it
        # under `secrets: inherit`, which also carries the publisher's token.
        # Outside the org the App keys, and a rust repo's publisher token, are
        # passed by name (issue #5108).
        cargo_token = ctx.primary_language == "rust"
        lines.extend(_app_key_secrets_lines(ctx.org, cargo_token=cargo_token))

    return "".join(lines)


def render_epic_rollup_workflow(vergil_version: str, *, org: str) -> str:
    """Render .github/workflows/epic-rollup.yml — the event-driven rollup caller.

    Thin caller (epic vergil-project/.github#75): on any issue close it hands off
    to the reusable ops-epic-rollup workflow, which closes the parent epic once
    all its sibling tasks are closed. Static across the repos of an org — the
    reusable workflow reads the event and resolves the epic repo (``.github``)
    within the caller's own org, so managed tasks auto-close on merge and their
    epics roll up with no per-command step. The inputs are *vergil_version*,
    the vergil-actions series tag the caller pins (issue #3252), and *org*,
    which decides how the App keys are passed (:func:`_app_key_secrets_lines`).
    """
    return (
        "name: Epic Rollup\n"
        "\n"
        "on:\n"
        "  issues:\n"
        "    types: [closed]\n"
        "\n"
        "permissions:\n"
        "  contents: read\n"
        "\n"
        "jobs:\n"
        "  epic-rollup:\n"
        f"{_uses_line('ops-epic-rollup', vergil_version)}"
        "    permissions:\n"
        "      contents: read\n"
        f"{''.join(_app_key_secrets_lines(org))}"
    )


def _ops_cron_minute(org: str, name: str) -> int:
    """Deterministic per-repo minute in [0,59] for the ops schedule.

    A stable hash of ``<org>/<name>`` spreads scheduled runs across the hour so
    the fleet does not stampede a single minute as it grows (spec §4, O3). Cron
    is static YAML, so "randomize" means "derive deterministically per repo."
    """
    digest = hashlib.sha256(f"{org}/{name}".encode()).digest()
    return digest[0] % 60


def render_ops_workflow(ctx: RepoInitContext) -> str:
    """Render .github/workflows/ops.yml — the daily config-audit caller.

    Scheduled minute is staggered per repo (`_ops_cron_minute`); the reusable
    workflow is pinned to the rolling ``ctx.vergil_version`` series tag (epic
    vergil-project/.github#311; derived from the installed tooling, issue #3252).
    """
    minute = _ops_cron_minute(ctx.org, ctx.name)
    return (
        "name: Ops\n"
        "\n"
        "on:\n"
        "  schedule:\n"
        f"    - cron: '{minute} 1 * * *'\n"
        "  workflow_dispatch:\n"
        "\n"
        "permissions:\n"
        "  contents: read\n"
        "  issues: write\n"
        "\n"
        "jobs:\n"
        "  github-config:\n"
        f"{_uses_line('ops-github-config', ctx.vergil_version)}"
        "    permissions:\n"
        "      contents: read\n"
        "      issues: write\n"
        f"{''.join(_app_key_secrets_lines(ctx.org))}"
    )


#: The superfences block that turns a ``mermaid`` fence into a diagram, shared by
#: every Vergil docs site (the epic-visuals plan's Global Constraints).
MERMAID_FENCE_CONFIG = (
    "  - pymdownx.superfences:\n"
    "      custom_fences:\n"
    "        - name: mermaid\n"
    "          class: mermaid\n"
    "          format: !!python/name:pymdownx.superfences.fence_code_format\n"
)

#: The Mermaid runtime every Vergil docs site loads: the UMD build at exactly
#: this version, from a URL that names the full version, with the Subresource
#: Integrity hash computed from the file served at that URL.
MERMAID_RUNTIME_URL = "https://unpkg.com/mermaid@11.17.2/dist/mermaid.min.js"
MERMAID_RUNTIME_INTEGRITY = (
    "sha384-EOXBFmc3gx5mb+vn0vPvvGqACToJD24hhacX5Yx+8NUUQrHIle/Qi5Bg9o3zKwW2"
)

#: Where the theme override lives, relative to ``docs/site`` (``theme.custom_dir``).
MERMAID_OVERRIDE_PATH = Path("overrides") / "main.html"


def render_mermaid_override() -> str:
    """Render docs/site/overrides/main.html, the theme override that pins Mermaid.

    MkDocs ``extra_javascript`` entries cannot carry an integrity hash or
    ``crossorigin``, so the pinned script tag goes in the theme's ``scripts``
    block instead. It comes before ``{{ super() }}`` so the global ``mermaid``
    is defined before Material looks for it; Material fetches its own
    unpinned default whenever it is not.
    """
    return (
        '{% extends "base.html" %}\n'
        "\n"
        "{% block scripts %}\n"
        f'  <script src="{MERMAID_RUNTIME_URL}"\n'
        f'          integrity="{MERMAID_RUNTIME_INTEGRITY}"\n'
        '          crossorigin="anonymous"></script>\n'
        "  {{ super() }}\n"
        "{% endblock %}\n"
    )


def render_mkdocs_yml(ctx: RepoInitContext) -> str:
    """Render docs/site/mkdocs.yml."""
    return (
        f'site_name: "{ctx.name}"\n'
        f"repo_url: https://github.com/{ctx.org}/{ctx.name}\n"
        "docs_dir: docs\n"
        "strict: true\n"
        'edit_uri: ""\n'
        "\n"
        "theme:\n"
        "  name: material\n"
        "  palette:\n"
        "    - scheme: default\n"
        "      primary: indigo\n"
        "      accent: indigo\n"
        "      toggle:\n"
        "        icon: material/brightness-7\n"
        "        name: Switch to dark mode\n"
        "    - scheme: slate\n"
        "      primary: indigo\n"
        "      accent: indigo\n"
        "      toggle:\n"
        "        icon: material/brightness-4\n"
        "        name: Switch to light mode\n"
        "  custom_dir: overrides\n"
        "  features:\n"
        "    - navigation.tabs\n"
        "    - navigation.sections\n"
        "    - navigation.indexes\n"
        "    - navigation.top\n"
        "    - content.code.copy\n"
        "    - search.highlight\n"
        "    - search.suggest\n"
        "\n"
        "plugins:\n"
        "  - search\n"
        "\n"
        "markdown_extensions:\n"
        "  - admonition\n"
        "  - pymdownx.details\n"
        "  - pymdownx.highlight\n"
        f"{MERMAID_FENCE_CONFIG}"
        "  - pymdownx.tabbed:\n"
        "      alternate_style: true\n"
        "  # Snippets resolve only from inside docs_dir, and a missing one fails the build.\n"
        "  - pymdownx.snippets:\n"
        "      base_path: !relative $docs_dir\n"
        "      restrict_base_path: true\n"
        "      check_paths: true\n"
        "      url_download: false\n"
        "  - tables\n"
        "  - toc:\n"
        "      permalink: true\n"
        "\n"
        f"{_render_nav()}"
    )


_HOME_PAGE = "index.md"

#: The top-level ``nav`` of a new repo's docs site, in order. A title maps to its
#: page; a section (a tuple) lists its pages, and patch_nav adds one entry per
#: release under Release Notes. render_mkdocs_yml writes this list and
#: render_docs_index links it, so the nav and the home page's map cannot drift.
_DOCS_NAV: tuple[tuple[str, str | tuple[str, ...]], ...] = (
    ("Home", _HOME_PAGE),
    ("Getting Started", "getting-started.md"),
    ("Changelog", "changelog.md"),
    ("Release Notes", ("releases/index.md",)),
)


def _nav_page(target: str | tuple[str, ...]) -> str:
    """The page a top-level nav entry opens: the entry's page, or a section's first page."""
    return target if isinstance(target, str) else target[0]


def _render_nav() -> str:
    """Render the ``nav:`` block of docs/site/mkdocs.yml from :data:`_DOCS_NAV`."""
    lines = ["nav:"]
    for title, target in _DOCS_NAV:
        if isinstance(target, str):
            lines.append(f"  - {title}: {target}")
        else:
            lines.append(f"  - {title}:")
            lines.extend(f"      - {page}" for page in target)
    return "\n".join(lines) + "\n"


def render_docs_index(ctx: RepoInitContext) -> str:
    """Render docs/site/docs/index.md: a welcome, and a map linking each top-level nav entry."""
    lines = [f"# {ctx.name}", "", f"Welcome to the {ctx.name} documentation.", "", "## Map", ""]
    lines += [
        f"- [{title}]({_nav_page(target)})"
        for title, target in _DOCS_NAV
        if _nav_page(target) != _HOME_PAGE
    ]
    return "\n".join(lines) + "\n"


def step_create_repo(ctx: RepoInitContext) -> None:
    """Step 1: Create the GitHub repo or verify it exists."""
    if ctx.adopt:
        print(f"Step 1: Verifying {ctx.repo} exists...")
        github.read_output("repo", "view", ctx.repo, "--json", "name")
        print(f"  {ctx.repo} exists.")
        return

    print(f"Step 1: Creating {ctx.repo}...")
    try:
        github.read_output("repo", "view", ctx.repo, "--json", "name")
        print(f"  {ctx.repo} already exists, skipping creation.")
        return
    except subprocess.CalledProcessError:
        pass

    cmd = [
        "repo",
        "create",
        ctx.repo,
        "--public",
        "--description",
        ctx.description,
    ]
    github.run(*cmd)
    print(f"  Created {ctx.repo}.")


def derive_clone_parent(org: str, start: Path | None = None) -> Path | None:
    """Return the org-layout parent directory for a fresh clone, or ``None``.

    Every managed repo lives at ``<projects>/<org>/<repo>``, so a new clone's
    parent is the ancestor directory named ``<org>``. Walk up from ``start``
    (CWD by default), inclusive, and return the first ancestor whose name is
    ``org`` — letting the operator launch from anywhere inside the org tree, not
    only the org root (#2225). Return ``None`` when no ancestor is named ``org``;
    callers turn that into a loud refusal rather than silently cloning into an
    arbitrary CWD.
    """
    base = (start if start is not None else Path.cwd()).resolve()
    for candidate in (base, *base.parents):
        if candidate.name == org:
            return candidate
    return None


def step_clone(ctx: RepoInitContext, *, parent_dir: Path | None = None) -> None:
    """Step 2: Clone the repo locally or verify an existing clone."""
    if ctx.adopt:
        ctx.work_dir = Path.cwd()
        print("Step 2: Using current directory as working directory.")
        return

    if parent_dir is None:
        if ctx.target_dir is not None:
            # An explicit --target-dir names the clone's parent (#2717).
            parent_dir = ctx.target_dir
        else:
            # No explicit target: derive the parent from the org layout so the
            # clone lands beside sibling repos regardless of which subdirectory
            # the operator launched from (#2225). Fail loud rather than silently
            # cloning into an arbitrary CWD when the layout is not derivable.
            parent_dir = derive_clone_parent(ctx.org)
            if parent_dir is None:
                cwd = Path.cwd()
                print(
                    f"Step 2: Cannot derive a clone location for {ctx.repo} from {cwd}: "
                    f"no ancestor directory is named {ctx.org!r}. Managed repos live at "
                    f"<projects>/{ctx.org}/{ctx.name}. Re-run from inside the {ctx.org!r} "
                    "directory (or any subdirectory of it), or pass --target-dir <parent>.",
                    file=sys.stderr,
                )
                raise SystemExit(1)

    target = parent_dir / ctx.name

    if (target / ".git").is_dir():
        ctx.work_dir = target
        os.chdir(ctx.work_dir)
        print(f"Step 2: {target} already cloned, skipping.")
        return

    resolved = target.resolve()

    # Refuse to clone into an occupied path rather than letting `git clone` raise
    # a cryptic CalledProcessError. In the wild this collided with a legitimate
    # `docs/` directory inside a `.github` repo — two unrelated things named the
    # same (#2717). Name the resolved path so the operator sees exactly what is in
    # the way. (An existing clone of this repo was already handled above.)
    if target.exists() and any(target.iterdir()):
        print(
            f"Step 2: Refusing to clone {ctx.repo} into {resolved}: the path already "
            "exists and is not empty. Pick an empty location with --target-dir, or "
            "remove what is there.",
            file=sys.stderr,
        )
        raise SystemExit(1)

    # Under --non-interactive/--yes the clone confirmation is auto-accepted.
    if not ctx.non_interactive and not prompt_yes_no(f"Step 2: Clone to {resolved}?", default=True):
        print("Aborted. Re-run from the directory where you want the clone.")
        raise SystemExit(1)

    print(f"Step 2: Cloning {ctx.repo}...")
    subprocess.run(  # noqa: S603
        ("git", "clone", f"git@github.com:{ctx.repo}.git", str(target)),  # noqa: S607
        check=True,
    )
    ctx.work_dir = target
    os.chdir(ctx.work_dir)
    print(f"  Cloned to {target}.")


def _load_existing_config(work_dir: Path) -> dict[str, Any] | None:
    """Load existing vergil.toml if present. Returns raw TOML dict."""
    toml_path = work_dir / "vergil.toml"
    if not toml_path.is_file():
        return None
    import tomllib

    with toml_path.open("rb") as f:
        return tomllib.load(f)


def _resolve_versions(vergil_toml: str) -> Resolution | None:
    """Resolve the rendered *vergil_toml* against the published version window.

    A pin outside the window, or a window that cannot be read, stops the wizard
    before anything is committed, rather than creating a repo whose CI fails.
    """
    import tomllib

    from vergil_tooling.lib.config import _parse_raw_config
    from vergil_tooling.lib.versions import VersionsError
    from vergil_tooling.lib.versions.resolve import resolve_config

    try:
        cfg = _parse_raw_config(tomllib.loads(vergil_toml))
    except (ConfigError, tomllib.TOMLDecodeError) as exc:
        emit_error(str(exc))
        raise SystemExit(1) from exc
    try:
        resolution = resolve_config(cfg, repo_root=None)
    except VersionsError as exc:
        emit_error(str(exc))
        raise SystemExit(1) from exc
    return resolution


def integration_tests_refusal(subject: str, source: str) -> str:
    """The message refusing ``[ci].integration-tests = true`` (issues #4448, #4462).

    ``subject`` names what is refused: "to initialize <org>/<name>",
    "to adopt <org>/<name>", or "to adopt this repo" (at argument parsing,
    before the adopted repo's slug is known). ``source`` names where the true
    came from: "--integration-tests", "the adopted vergil.toml", "the answer to
    'Integration tests?'" or "the committed <path to vergil.toml>".
    """
    from vergil_tooling.lib.github_config import INTEGRATION_TESTS_UNSUPPORTED

    return (
        f"Refusing {subject}: {source} sets integration tests on. {INTEGRATION_TESTS_UNSUPPORTED}"
    )


def refuse_integration_tests(ctx: RepoInitContext, source: str) -> NoReturn:
    """Stop the wizard on ``[ci].integration-tests = true``, before step 8 pushes.

    Step 8 makes the first push of the wizard, so a refusal before it leaves
    nothing pushed and no ruleset applied. ``ctx.completed_steps`` holds every
    step done so far, by this run or an earlier one, so the message says what
    is left behind: a new repo that step 1 has created (or found) is named, so
    it is never left silently (#4462). A resumed run whose step 8 already ran
    says so instead: it still stops before step 9.
    """
    if 8 in ctx.completed_steps:
        state = (
            " Step 8 had already pushed; this run stops before step 9 applies any GitHub settings."
        )
    elif ctx.adopt:
        state = " Nothing has been pushed and no GitHub settings were applied."
    elif 1 in ctx.completed_steps:
        state = (
            f" Nothing has been pushed and no GitHub settings were applied, but step 1 "
            f"has created {ctx.repo} on GitHub (or found it there) and it is left in "
            f"place: delete it, or re-run vrg-github-repo-init {ctx.repo} without "
            f"integration tests to finish initializing it."
        )
    else:
        state = " Nothing was changed."
    verb = "adopt" if ctx.adopt else "initialize"
    emit_error(integration_tests_refusal(f"to {verb} {ctx.repo}", source) + state)
    raise SystemExit(1)


def ask_integration_tests_before_creation(ctx: RepoInitContext) -> None:
    """Ask 'Integration tests?' before step 1 creates the repository (#4462).

    Every yes is refused, and for a new repo step 1 creates the GitHub
    repository before step 3 would ask, so an interactive new-repo run asks
    here instead and refuses a yes with nothing created. Step 3 then takes the
    answer rather than asking again. It is not asked here on an adopt run
    (step 1 creates nothing there, and step 3's default comes from the adopted
    vergil.toml), on a --non-interactive run or after --[no-]integration-tests
    (neither prompts), or when step 3 is already done (its answer is committed).
    """
    if (
        ctx.adopt
        or ctx.non_interactive
        or ctx.opt_integration_tests is not None
        or 3 in ctx.completed_steps
    ):
        return
    if prompt_yes_no("Integration tests?", default=False):
        refuse_integration_tests(ctx, "the answer to 'Integration tests?'")
    ctx.answered_integration_tests = False


def step_generate_config(ctx: RepoInitContext) -> None:
    """Step 3: Interactive vergil.toml generation."""
    print("Step 3: Generating vergil.toml...")

    existing = _load_existing_config(ctx.work_dir) if ctx.adopt and ctx.work_dir else None
    project = existing.get("project", {}) if existing else {}
    ci_raw = existing.get("ci", {}) if existing else {}
    pub_raw = existing.get("publish", {}) if existing else {}
    deps = existing.get("dependencies", {}) if existing else {}

    ni = ctx.non_interactive

    repo_type_default = project.get("repository-type", "")
    ctx.repository_type = _resolve(
        ctx.opt_repository_type,
        non_interactive=ni,
        default=repo_type_default,
        prompt=lambda: prompt_choice(
            "Repository type",
            sorted(_ENUMS["repository-type"]),
            default=repo_type_default,
        ),
    )

    # Primary language is prompted on its own — "no language" is the absence of
    # a language, presented as a separate "none of the above" choice, not a
    # sixth enum value (issue #1579). Its documented default is "no language",
    # so omitting --language under --non-interactive yields a language-less repo.
    lang_default = project.get("primary-language", "")
    ctx.primary_language = _resolve(
        ctx.opt_primary_language,
        non_interactive=ni,
        default=lang_default,
        prompt=lambda: prompt_language(default=lang_default),
    )

    branching_default = project.get("branching-model", "")
    ctx.branching_model = _resolve(
        ctx.opt_branching_model,
        non_interactive=ni,
        default=branching_default,
        prompt=lambda: prompt_choice(
            "Branching model", sorted(_ENUMS["branching-model"]), default=branching_default
        ),
    )

    versioning_default = project.get("versioning-scheme", "")
    ctx.versioning_scheme = _resolve(
        ctx.opt_versioning_scheme,
        non_interactive=ni,
        default=versioning_default,
        prompt=lambda: prompt_choice(
            "Versioning scheme", sorted(_ENUMS["versioning-scheme"]), default=versioning_default
        ),
    )

    release_model_default = project.get("release-model", "")
    ctx.release_model = _resolve(
        ctx.opt_release_model,
        non_interactive=ni,
        default=release_model_default,
        prompt=lambda: prompt_choice(
            "Release model", sorted(_ENUMS["release-model"]), default=release_model_default
        ),
    )

    # No silent failure (issue #2382): a --non-interactive run must resolve every
    # required enum to a real value. New-repo runs are gated up front in
    # parse_args; this catches the adopt path when an existing vergil.toml (or a
    # missing one) leaves a required field empty and no flag supplied it.
    if ni:
        missing = [
            flag
            for value, flag in (
                (ctx.repository_type, "--repository-type"),
                (ctx.branching_model, "--branching-model"),
                (ctx.versioning_scheme, "--versioning-scheme"),
                (ctx.release_model, "--release-model"),
            )
            if not value
        ]
        if missing:
            raise SystemExit(
                "error: --non-interactive is missing required values: " + ", ".join(missing)
            )

    # Strict reads of the adopted vergil.toml, as config.py reads it (#5474): a
    # non-bool [ci] or [publish] boolean stops the wizard here, before the
    # remaining prompts, rather than being taken as the default. With no adopted
    # toml the defaults apply.
    source = str(ctx.work_dir / CONFIG_FILE) if ctx.work_dir else CONFIG_FILE
    release_default = ctx.release_model != "none"
    try:
        it_default = _ci_bool(ci_raw, "integration-tests", False, source)
        pr_default = _publish_bool(pub_raw, "release", release_default, source)
        pd_default = _publish_bool(pub_raw, "docs", True, source)
    except ConfigError as exc:
        emit_error(str(exc))
        raise SystemExit(1) from exc

    # No pin by default: a new repo follows the published version window (epic
    # vergil-project/.github#407). An adopted repo keeps its existing pin.
    versions_default = ", ".join(ci_raw.get("versions", []))
    raw_versions = _resolve(
        ctx.opt_ci_versions,
        non_interactive=ni,
        default=versions_default,
        prompt=lambda: prompt_free_text(
            "CI versions pin (comma-separated; empty follows the version window)",
            default=versions_default,
            required=False,
        ),
    )
    ctx.ci_versions = [v.strip() for v in raw_versions.split(",") if v.strip()]

    ctx.integration_tests = _resolve(
        # An answer given before step 1 counts as the flag would (#4462).
        ctx.opt_integration_tests
        if ctx.opt_integration_tests is not None
        else ctx.answered_integration_tests,
        non_interactive=ni,
        default=it_default,
        prompt=lambda: prompt_yes_no("Integration tests?", default=it_default),
    )
    if ctx.integration_tests:
        # Refused here, as soon as the answer is resolved and before vergil.toml
        # is written or step 8 pushes anything, rather than at step 9 (#4448).
        # Name where the true came from, in _resolve's order.
        if ctx.opt_integration_tests:
            source = "--integration-tests"
        elif ni:
            source = "the adopted vergil.toml"
        else:
            source = "the answer to 'Integration tests?'"
        refuse_integration_tests(ctx, source)

    ctx.publish_release = _resolve(
        ctx.opt_publish_release,
        non_interactive=ni,
        default=pr_default,
        prompt=lambda: prompt_yes_no("Publish releases?", default=pr_default),
    )

    ctx.publish_docs = _resolve(
        ctx.opt_publish_docs,
        non_interactive=ni,
        default=pd_default,
        prompt=lambda: prompt_yes_no("Publish docs?", default=pd_default),
    )

    vv_default = deps.get("vergil", default_vergil_series())
    ctx.vergil_version = _resolve(
        ctx.opt_vergil_version,
        non_interactive=ni,
        default=vv_default,
        prompt=lambda: prompt_free_text("Vergil dependency version", default=vv_default),
    )

    license_options = ["MIT", "GPL-3.0", "Apache-2.0", "none"]
    ctx.license_type = _resolve(
        ctx.opt_license_type,
        non_interactive=ni,
        default="MIT",
        prompt=lambda: prompt_choice("License", license_options, default="MIT"),
    )

    ctx.initial_version = _resolve(
        ctx.opt_initial_version,
        non_interactive=ni,
        default="0.1.0",
        prompt=lambda: prompt_free_text("Initial version", default="0.1.0"),
    )

    content = render_vergil_toml(ctx)
    if ctx.work_dir is None:  # pragma: no cover
        raise RuntimeError("work_dir not set")
    if existing is not None:
        # Adopt re-renders the managed tables; carry every hand-authored table
        # ([package], [container], ...) across verbatim so re-running init on a
        # packaged repo keeps the [package] that drives its generated jobs and
        # its required `package / evidence` gate (issue #3144).
        ctx.package = "package" in existing
        extra = _unmanaged_toml_sections((ctx.work_dir / "vergil.toml").read_text(), existing)
        if extra:
            content += "\n" + extra
    # Resolve the whole file, carried tables included, before anything is written.
    ctx.resolution = _resolve_versions(content)
    (ctx.work_dir / "vergil.toml").write_text(content)

    git.run("add", "vergil.toml")
    git.run("commit", "-m", "chore(init): step 3 - vergil.toml")
    print("  vergil.toml committed.")


def _refuse_resume(msg: str) -> NoReturn:
    """Stop a resumed init whose step-3 state cannot be rebuilt (#3977)."""
    emit_error(f"cannot resume the init of this repo: {msg}")
    raise SystemExit(1)


def restore_generated_config(ctx: RepoInitContext) -> None:
    """Rebuild step 3's context from the committed vergil.toml on a resumed init.

    Step 3 is the only step that fills the vergil.toml-derived fields, and a
    resumed fresh init skips it once its checkpoint commit exists. Without this
    the later steps would render ci.yml, cd.yml, dependabot and the gitignore
    from the dataclass defaults (no language, a ``base`` container) though the
    committed vergil.toml names a language (#3977). The file is the saved
    state: every field step 3 wrote is read back from it and the versions are
    resolved again, which also stops cleanly if the window has moved since.

    Anything that cannot be rebuilt stops the run loudly instead: a missing or
    invalid vergil.toml, a flag that contradicts it, or (while step 4 is still
    to run) a license or initial version that vergil.toml does not record and
    a ``--non-interactive`` run was not given.
    """
    import tomllib

    from vergil_tooling.lib.config import ConfigError, _parse_raw_config

    print("Step 3: Restoring the wizard answers from the committed vergil.toml...")
    if ctx.work_dir is None:  # pragma: no cover
        raise RuntimeError("work_dir not set")
    toml_path = ctx.work_dir / "vergil.toml"
    if not toml_path.is_file():
        _refuse_resume(
            f"step 3 is checkpointed but {toml_path} is missing, so its answers cannot be "
            "restored. Restore vergil.toml from the step 3 commit and re-run."
        )
    text = toml_path.read_text()
    try:
        raw = tomllib.loads(text)
        cfg = _parse_raw_config(raw, source=str(toml_path))
    except (tomllib.TOMLDecodeError, ConfigError) as exc:
        _refuse_resume(f"{toml_path} is not a valid vergil.toml ({exc}).")

    restored: dict[str, Any] = {
        "repository_type": cfg.project.repository_type,
        "primary_language": cfg.project.primary_language or "",
        "branching_model": cfg.project.branching_model,
        "versioning_scheme": cfg.project.versioning_scheme,
        "release_model": cfg.project.release_model,
        "ci_versions": list(cfg.ci.versions or []),
        "integration_tests": cfg.ci.integration_tests,
        "publish_release": cfg.publish.release,
        "publish_docs": cfg.publish.docs,
        # The config parser refuses a vergil.toml without this pin.
        "vergil_version": cfg.dependencies["vergil"],
    }

    # A flag given on the resumed run must agree with what step 3 committed:
    # silently preferring either one would leave the repo half one, half the other.
    flags: dict[str, tuple[str, Any]] = {
        "repository_type": ("--repository-type", ctx.opt_repository_type),
        "primary_language": ("--language", ctx.opt_primary_language),
        "branching_model": ("--branching-model", ctx.opt_branching_model),
        "versioning_scheme": ("--versioning-scheme", ctx.opt_versioning_scheme),
        "release_model": ("--release-model", ctx.opt_release_model),
        "ci_versions": (
            "--versions",
            None
            if ctx.opt_ci_versions is None
            else [v.strip() for v in ctx.opt_ci_versions.split(",") if v.strip()],
        ),
        "integration_tests": ("--integration-tests", ctx.opt_integration_tests),
        "publish_release": ("--publish-release", ctx.opt_publish_release),
        "publish_docs": ("--publish-docs", ctx.opt_publish_docs),
        "vergil_version": ("--vergil-version", ctx.opt_vergil_version),
    }
    conflicts = [
        f"{flag} {given!r} (vergil.toml has {restored[key]!r})"
        for key, (flag, given) in flags.items()
        if given is not None and given != restored[key]
    ]
    if conflicts:
        _refuse_resume(
            "flags contradict the vergil.toml step 3 committed: "
            + "; ".join(conflicts)
            + ". Drop them, or edit vergil.toml and amend the step 3 commit."
        )

    # A step-3 commit from before #4448 may still carry the setting; refuse it
    # before the remaining steps run, rather than at step 9.
    if cfg.ci.integration_tests:
        refuse_integration_tests(ctx, f"the committed {toml_path}")

    for key, value in restored.items():
        setattr(ctx, key, value)
    ctx.package = "package" in raw
    ctx.resolution = _resolve_versions(text)

    # The license and initial version are step-3 answers that vergil.toml does
    # not record; only step 4 uses them (LICENSE, VERSION, README). Ask again
    # rather than take a default the interrupted run may not have chosen.
    if 4 not in ctx.completed_steps:
        if ctx.non_interactive:
            missing = [
                flag
                for given, flag in (
                    (ctx.opt_license_type, "--license"),
                    (ctx.opt_initial_version, "--initial-version"),
                )
                if given is None
            ]
            if missing:
                _refuse_resume(
                    "step 4 still has to run, and vergil.toml does not record the "
                    "license or initial version; pass " + " and ".join(missing) + "."
                )
        license_options = ["MIT", "GPL-3.0", "Apache-2.0", "none"]
        ctx.license_type = _resolve(
            ctx.opt_license_type,
            non_interactive=ctx.non_interactive,
            default="MIT",
            prompt=lambda: prompt_choice("License", license_options, default="MIT"),
        )
        ctx.initial_version = _resolve(
            ctx.opt_initial_version,
            non_interactive=ctx.non_interactive,
            default="0.1.0",
            prompt=lambda: prompt_free_text("Initial version", default="0.1.0"),
        )
    print("  vergil.toml answers restored.")


def render_package_json(ctx: RepoInitContext) -> str:
    """Render the minimal ``package.json`` repo-init writes for a TypeScript repo.

    Only ``name``, ``version`` (the ``VERSION`` repo-init writes) and
    ``private``: devDependencies and scripts are the repo's to add, and the
    ``typescript-tools`` stage names what is missing. Two-space JSON with a
    final newline, as npm writes it and as Prettier formats it.
    """
    manifest = {"name": ctx.name, "version": ctx.initial_version, "private": True}
    return json.dumps(manifest, indent=2) + "\n"


def write_initial_package_json(work_dir: Path, ctx: RepoInitContext) -> None:
    """Write :func:`render_package_json` to ``package.json``, never over an existing one.

    ``package.json`` is not a managed file: once written it is the repo's, so
    an adopted repo's own manifest is left as it is.
    """
    path = work_dir / "package.json"
    if path.exists():
        print("  package.json exists; left as it is.")
        return
    path.write_text(render_package_json(ctx), encoding="utf-8")


def step_scaffold_config_files(ctx: RepoInitContext) -> None:
    """Step 4: Scaffold local config files."""
    import datetime
    import stat

    print("Step 4: Scaffolding config files...")
    if ctx.work_dir is None:  # pragma: no cover
        raise RuntimeError("work_dir not set")
    wd = ctx.work_dir

    # VERSION (canonical version source)
    (wd / "VERSION").write_text(ctx.initial_version + "\n")

    # CLAUDE.md
    claude_md = render_claude_md(ctx)
    (wd / "CLAUDE.md").write_text(claude_md)

    # .claude/settings.json
    claude_dir = wd / ".claude"
    claude_dir.mkdir(exist_ok=True)
    # exactly the packaged template (epic vergil-project/.github#558)
    (claude_dir / "settings.json").write_text(render_claude_settings())

    # .claude/hooks/guard.sh
    hooks_dir = claude_dir / "hooks"
    hooks_dir.mkdir(exist_ok=True)
    shim_path = hooks_dir / "guard.sh"
    shim_path.write_bytes(repo_config.render_hook_guard_shim().encode("utf-8"))
    shim_path.chmod(shim_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    # README.md
    readme = render_readme(ctx)
    (wd / "README.md").write_text(readme)

    # .gitignore — composed base + language managed block. Normalize the repo's
    # primary language to a fragment (or None) with the same rule the audit uses.
    lang = ctx.primary_language if ctx.primary_language in gitignore.FRAGMENT_LANGS else None
    (wd / ".gitignore").write_text(render_gitignore(lang))

    # .github/dependabot.yml — canonical report-only file (alerts on, never a
    # Dependabot PR; epic vergil-project/.github#420).
    dependabot_path = wd / dependabot.DEPENDABOT_PATH
    dependabot_path.parent.mkdir(parents=True, exist_ok=True)
    dependabot_path.write_text(dependabot.render(ctx.primary_language or None))

    # The language's whole managed files (tsconfig.vergil.json and the rest for
    # TypeScript), each its packaged master byte for byte, from the same table
    # the audit uses, so the repo is born without drift (.github#1174).
    for entry in repo_config.language_managed_files(ctx.primary_language or None):
        managed_path = wd / entry.repo_path
        managed_path.parent.mkdir(parents=True, exist_ok=True)
        managed_path.write_bytes(repo_config.read_language_master(entry))

    # A TypeScript repo's version lives in package.json too, so write the
    # minimal one the version cross-check needs (vergil-tooling#4552). It is
    # not a managed file, so an existing one is the repo's and is kept.
    if ctx.primary_language == "typescript":
        write_initial_package_json(wd, ctx)

    # LICENSE
    if ctx.license_type != "none":
        year = datetime.datetime.now(tz=datetime.UTC).year
        license_text = _load_license(ctx.license_type)
        license_text = license_text.replace("{year}", str(year))
        license_text = license_text.replace("{copyright_holder}", ctx.org)
        (wd / "LICENSE").write_text(license_text)

    git.run("add", "-A")
    git.run("commit", "-m", "chore(init): step 4 - config files")
    print("  Config files committed.")


def step_scaffold_language(ctx: RepoInitContext) -> None:
    """Step 5: Render + resolve + verify the language skeleton (born-green).

    Delegates to :func:`lang_scaffold.scaffold_language`, which renders the
    per-language skeleton, stamps the missing files, and — for a lock-resolving
    language (cpp) — runs the lock command and one ``vrg-validate`` in the
    container. A no-op for a language with no skeleton and no lock command.

    Deliberately writes **no commit of its own**: it is sequenced right after
    the config-files step and before the CI/CD step, so its host-written
    skeleton and container-resolved lock ride into the next step's
    ``git add -A`` commit (epic vergil-project/.github#342).
    """
    print("Step 5: Scaffolding language skeleton...")
    lang_scaffold.scaffold_language(ctx)
    print("  Language skeleton scaffolded.")


def step_ci_cd_workflows(ctx: RepoInitContext) -> None:
    """Step 6: Generate CI and CD workflow files."""
    print("Step 6: Generating CI/CD workflows...")
    if ctx.work_dir is None:  # pragma: no cover
        raise RuntimeError("work_dir not set")
    wd = ctx.work_dir

    workflows_dir = wd / ".github" / "workflows"
    workflows_dir.mkdir(parents=True, exist_ok=True)

    ci_content = render_ci_workflow(ctx)
    (workflows_dir / "ci.yml").write_text(ci_content)

    # Event-driven epic rollup ships in every managed repo (epic
    # vergil-project/.github#75) so a merged task closes and its epic rolls up
    # with no per-command step.
    (workflows_dir / "epic-rollup.yml").write_text(
        render_epic_rollup_workflow(ctx.vergil_version, org=ctx.org)
    )

    # Daily config-audit caller so every managed repo is born self-policing
    # (epic vergil-project/.github#311). Staggered per-repo cron avoids a
    # fleet-wide thundering herd at a single minute.
    (workflows_dir / "ops.yml").write_text(render_ops_workflow(ctx))

    if ctx.publish_docs or ctx.publish_release:
        cd_content = render_cd_workflow(ctx)
        (workflows_dir / "cd.yml").write_text(cd_content)

    git.run("add", "-A")
    git.run("commit", "-m", "chore(init): step 6 - CI/CD workflows")
    print("  Workflows committed.")


def render_getting_started(ctx: RepoInitContext) -> str:
    """Render docs/site/docs/getting-started.md: a placeholder until the repo writes its guide."""
    return f"# Getting Started\n\nTODO: Add getting started guide for {ctx.name}.\n"


def step_docs_site(ctx: RepoInitContext) -> None:
    """Step 7: Scaffold the docs site."""
    if not ctx.publish_docs:
        print("Step 7: Docs disabled, skipping.")
        return

    print("Step 7: Scaffolding docs site...")
    if ctx.work_dir is None:  # pragma: no cover
        raise RuntimeError("work_dir not set")
    wd = ctx.work_dir

    docs_dir = wd / "docs" / "site" / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)

    mkdocs = render_mkdocs_yml(ctx)
    (wd / "docs" / "site" / "mkdocs.yml").write_text(mkdocs)

    override = wd / "docs" / "site" / MERMAID_OVERRIDE_PATH
    override.parent.mkdir(parents=True, exist_ok=True)
    override.write_text(render_mermaid_override())

    index = render_docs_index(ctx)
    (docs_dir / "index.md").write_text(index)

    (docs_dir / "getting-started.md").write_text(render_getting_started(ctx))

    git.run("add", "-A")
    git.run("commit", "-m", "chore(init): step 7 - docs site")
    print("  Docs site committed.")


def _remote_branch_exists(repo: str, branch: str) -> bool:
    """Check if a branch exists on the remote."""
    try:
        github.read_output(
            "api",
            f"repos/{repo}/branches/{branch}",
            "--jq",
            ".name",
        )
        return True
    except subprocess.CalledProcessError:
        return False


def step_branch_structure(ctx: RepoInitContext) -> None:
    """Step 8: Set up develop + main branches."""
    print("Step 8: Setting up branch structure...")

    develop_exists = _remote_branch_exists(ctx.repo, "develop")
    main_exists = _remote_branch_exists(ctx.repo, "main")

    if not develop_exists:
        try:
            git.run("branch", "-m", "main", "develop")
        except subprocess.CalledProcessError:
            git.run("checkout", "-b", "develop")
        git.run("push", "-u", "origin", "develop")
        print("  Pushed develop.")

    if not main_exists:
        git.run("branch", "main")
        git.run("push", "-u", "origin", "main")
        print("  Pushed main.")

    github.run("repo", "edit", ctx.repo, "--default-branch", "develop")
    print("  Default branch set to develop.")


_WORKFLOWS_DIR = ".github/workflows"
# How long the check waits for GitHub to register the workflows after the
# default-branch toggle: up to _REGISTRATION_POLLS reads, _REGISTRATION_POLL_SECS apart.
_REGISTRATION_POLLS = 12
_REGISTRATION_POLL_SECS = 5


def _default_branch(repo: str) -> str:
    """The repo's default branch as GitHub reports it."""
    data = github.read_json("api", f"repos/{repo}")
    branch = data.get("default_branch") if isinstance(data, dict) else None
    if not isinstance(branch, str) or not branch:
        msg = f"GET repos/{repo} returned no default_branch: {data!r}"
        raise TypeError(msg)
    return branch


def _workflow_files(repo: str, branch: str) -> set[str]:
    """Paths of the workflow files under ``.github/workflows/`` on *branch*.

    A branch with no ``.github/workflows/`` directory (HTTP 404) has none; any
    other failure raises.
    """
    endpoint = f"repos/{repo}/contents/{_WORKFLOWS_DIR}?ref={branch}"
    try:
        entries = github.read_json("api", endpoint)
    except github.GitHubAPIError as exc:
        if "(HTTP 404)" in (exc.stderr or ""):
            return set()
        raise
    if not isinstance(entries, list):
        msg = f"GET {endpoint} returned {entries!r}, not a directory listing"
        raise TypeError(msg)
    paths: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            msg = f"GET {endpoint} returned an entry with no path: {entry!r}"
            raise TypeError(msg)
        path = cast("str", entry["path"])
        if entry.get("type") == "file" and path.endswith((".yml", ".yaml")):
            paths.add(path)
    return paths


def _registered_workflows(repo: str) -> set[str]:
    """Paths of the workflows GitHub Actions has registered for *repo*."""
    endpoint = f"repos/{repo}/actions/workflows"
    paths: set[str] = set()
    for workflow in github.read_json_paginated(endpoint, "workflows"):
        if not isinstance(workflow, dict) or not isinstance(workflow.get("path"), str):
            msg = f"GET {endpoint} returned a workflow with no path: {workflow!r}"
            raise TypeError(msg)
        paths.add(cast("str", workflow["path"]))
    return paths


def _missing_workflows(repo: str, files: set[str]) -> list[str]:
    """The workflow files in *files* that GitHub has not registered, sorted."""
    return sorted(files - _registered_workflows(repo))


def _toggle_default_branch(repo: str, default: str) -> None:
    """Switch *repo*'s default branch away from *default* and back.

    WORKAROUND for an upstream GitHub bug: GitHub sometimes registers only some
    of a new repository's workflow files, and the missing ones exist on the
    default branch but never appear in the Actions workflow list (reported in
    tazama-lf/rule-studio-devtestops#15 and
    https://github.com/orgs/community/discussions/25219; seen here on
    vergil-fixture-python-lib, vergil-project/vergil-tooling#4376). Changing the
    default branch and changing it back makes GitHub register them. The
    workaround is kept on purpose, with no removal tracked: it stays until GitHub
    fixes the bug upstream or Vergil moves off GitHub.
    """
    other = "develop" if default == "main" else "main"
    github.run("repo", "edit", repo, "--default-branch", other)
    try:
        github.run("repo", "edit", repo, "--default-branch", default)
    except subprocess.CalledProcessError as exc:
        emit_error(
            f"setting the default branch of {repo} back to {default} failed, so it is "
            f"now {other}: {exc}\nSet it back with: gh repo edit {repo} "
            f"--default-branch {default}"
        )
        raise SystemExit(1) from exc


def check_workflows_registered(ctx: RepoInitContext) -> None:
    """Check GitHub registered every workflow file on the default branch (#4376).

    Runs after step 8 whether step 8 ran or was skipped, so a resumed run checks
    too. When some are missing it applies :func:`_toggle_default_branch`, then
    checks again for a bounded time. Any still missing stop the run, named.
    """
    print("Checking workflow registration...")
    default = _default_branch(ctx.repo)
    files = _workflow_files(ctx.repo, default)
    if not files:
        print(f"  No workflow files on {default}; nothing to check.")
        return
    print(f"  Workflow files on {default}: {', '.join(sorted(files))}")
    missing = _missing_workflows(ctx.repo, files)
    if not missing:
        print("  All workflows registered; no workaround needed.")
        return
    print(f"  Not registered: {', '.join(missing)}")
    print(f"  Applying the workaround: default branch away from {default} and back.")
    _toggle_default_branch(ctx.repo, default)
    for attempt in range(_REGISTRATION_POLLS):
        if attempt:
            time.sleep(_REGISTRATION_POLL_SECS)
        missing = _missing_workflows(ctx.repo, files)
        if not missing:
            print("  All workflows registered after the workaround.")
            return
    waited = (_REGISTRATION_POLLS - 1) * _REGISTRATION_POLL_SECS
    emit_error(
        f"GitHub has not registered these workflows of {ctx.repo}, {waited} seconds "
        f"after the default-branch workaround: {', '.join(missing)}. They are on "
        f"{default} but missing from GET repos/{ctx.repo}/actions/workflows."
    )
    raise SystemExit(1)


def _assert_ci_gates_producible(ctx: RepoInitContext, desired: DesiredState) -> None:
    """Fail loudly when a CI-gates ruleset requires a check ci.yml never emits.

    Cross-checks the required status-check contexts of every derived CI-gates
    ruleset (``CI gates (develop)`` and, with a ``main`` branch,
    ``CI gates (main)``) against the contexts the generated ``.github/workflows/ci.yml``
    actually produces on a ``pull_request``. A mismatch means the repository
    cannot merge any PR — every check that runs is green while the merge stays
    blocked on a context that never reports (issue #2720). The check itself is
    shared with the ``vrg-github-repo-config apply`` sync path (issue #2788).
    """
    from vergil_tooling.lib.github_config import assert_ci_gates_producible

    if ctx.work_dir is None:  # pragma: no cover
        raise RuntimeError("work_dir not set")
    ci_yaml = (ctx.work_dir / ".github" / "workflows" / "ci.yml").read_text()
    assert_ci_gates_producible(desired, ci_yaml, source="the generated .github/workflows/ci.yml")


def step_github_config(ctx: RepoInitContext) -> None:
    """Step 9: Apply GitHub config and labels."""
    from vergil_tooling.lib import config as config_module
    from vergil_tooling.lib.automation_identity import automation_app_id, automation_app_slug
    from vergil_tooling.lib.github_config import (
        apply_desired_state,
        compute_desired_state,
    )
    from vergil_tooling.lib.versions import VersionsError

    print("Step 9: Applying GitHub config...")

    if ctx.work_dir is None:  # pragma: no cover
        raise RuntimeError("work_dir not set")
    cfg = config_module.read_config(ctx.work_dir)
    # Repo-init always runs as the human, so bypass_actors are managed and the
    # automation-branch ruleset needs the org automation App's ID, read the way
    # a human run reads it (epic vergil-project/.github#1064).
    app_id = automation_app_id(automation_app_slug(ctx.repo.split("/", 1)[0]))
    # A resumed run skips step 3's version check, and the window may have moved
    # since; a pin outside it stops here as one line, like step 3 (#3670).
    try:
        desired = compute_desired_state(
            cfg,
            skip_bypass=False,
            automation_app_id=app_id,
        )
    except VersionsError as exc:
        emit_error(str(exc))
        raise SystemExit(1) from exc
    # Refuse to apply a CI-gates ruleset whose required status checks the
    # generated ci.yml never emits on a pull_request — the defect that ships a
    # repository which cannot merge its first PR with every check green (#2720).
    # Checked before the ruleset is written, so a mismatch fails at creation
    # rather than at the first merge.
    _assert_ci_gates_producible(ctx, desired)
    cleanup_reports = apply_desired_state(ctx.repo, desired)
    for report in cleanup_reports:
        print(f"  Classic protection on {report.branch}: {report.summary()}")
    print("  GitHub config applied.")

    # The same sync as ``vrg-ensure-label --sync``: create the registry labels
    # and delete the deprecated and retired ones (#3558).
    sync_labels(ctx.repo)
    print("  Labels synced.")


def step_audit_markers(ctx: RepoInitContext) -> None:
    """Step 10: Create the agent audit's marker branches at the tips of develop and main.

    The markers and their create helper are the agent audit's own
    (:func:`agent_audit.init_markers`, .github#1384 Task 12b): only a missing
    marker is created, and an existing one is left as it is, so an adopt run
    never moves an audit's progress. A repo with no ``main`` (one never
    released) gets no ``main`` marker, and the step says ``main`` is not
    audited. Repo init runs as the admin role, which the "Agent audit
    markers" ruleset lets create them. A failed read or create stops the run,
    as does a repo with no ``develop``.
    """
    from vergil_tooling.lib.agent_audit import AuditError, init_markers, not_audited

    print("Step 10: Creating the agent audit markers...")
    try:
        done = init_markers(ctx.repo)
    except AuditError as exc:
        emit_error(str(exc))
        raise SystemExit(1) from exc
    for item in done:
        if item.sha is None:
            print(f"  {not_audited(ctx.repo, item.branch)}.")
        elif item.created:
            print(f"  Created {item.marker} at {item.sha[:12]}.")
        else:
            print(f"  {item.marker} already at {item.sha[:12]}, left as it is.")


# The Pages source step 11 asks for: a legacy build from the root of gh-pages.
_PAGES_SOURCE: dict[str, str] = {"branch": "gh-pages", "path": "/"}


def _read_pages_site(repo: str) -> dict[str, Any] | None:
    """The repo's GitHub Pages site, or ``None`` when it has none (HTTP 404).

    Any other failure raises: only GitHub's own "no site" answer reads as absent.
    """
    try:
        site = github.read_json("api", f"repos/{repo}/pages")
    except github.GitHubAPIError as exc:
        if "(HTTP 404)" in (exc.stderr or ""):
            return None
        raise
    if not isinstance(site, dict):
        msg = f"GET repos/{repo}/pages returned {site!r}, not a JSON object"
        raise TypeError(msg)
    return site


def _require_pages_source(repo: str, site: dict[str, Any]) -> None:
    """Stop unless *site* publishes from :data:`_PAGES_SOURCE` with a legacy build."""
    source = site.get("source")
    build_type = site.get("build_type")
    matches = (
        isinstance(source, dict)
        and source.get("branch") == _PAGES_SOURCE["branch"]
        and source.get("path") == _PAGES_SOURCE["path"]
        and build_type in (None, "legacy")
    )
    if not matches:
        emit_error(
            f"{repo} already has a GitHub Pages site with source {source!r} "
            f"(build_type {build_type!r}), not the gh-pages branch at / with a legacy "
            "build. Change or remove it on GitHub, then re-run vrg-github-repo-init."
        )
        raise SystemExit(1)


def _create_pages_site(repo: str) -> None:
    """Create the Pages site, checking GitHub's state when the POST reports a failure.

    GitHub has answered a Pages create that landed with an error status and an
    empty JSON-typed body, which ``gh`` reports only as ``unexpected end of JSON
    input`` (#4371). So a failed POST is followed by a GET: a site with the
    requested source means the create landed, and the failure is shown as a
    warning; anything else stops with the POST's HTTP status and ``gh``'s error.
    A 409 "GitHub Pages is already enabled" from a site created since the first
    GET takes the same path.
    """
    endpoint = f"repos/{repo}/pages"
    result = github.post_json_with_status(endpoint, {"source": dict(_PAGES_SOURCE)})
    if result.returncode == 0:
        print("  Pages site created.")
        return
    status = github.http_status_line(result).strip() or "no HTTP status"
    detail = (result.stderr or "").strip() or "no error output"
    site = _read_pages_site(repo)
    if site is None:
        emit_error(f"creating the GitHub Pages site for {repo} failed: {status}: {detail}")
        raise SystemExit(1)
    _require_pages_source(repo, site)
    emit_warning(
        f"the POST to {endpoint} reported a failure ({status}: {detail}), but GitHub "
        "now has the Pages site with the gh-pages source, so the create landed."
    )
    print("  Pages site present (the create landed despite the reported failure).")


def step_github_pages(ctx: RepoInitContext) -> None:
    """Step 11: Configure GitHub Pages."""
    if not ctx.publish_docs:
        print("Step 11: Docs disabled, skipping Pages.")
        return

    print("Step 11: Configuring GitHub Pages...")

    if not _remote_branch_exists(ctx.repo, "gh-pages"):
        git.run("checkout", "--orphan", "gh-pages")
        git.run("reset", "--hard")
        git.run("commit", "--allow-empty", "-m", "chore: initialize gh-pages")
        git.run("push", "origin", "gh-pages")
        git.run("checkout", "develop")
        print("  Created gh-pages branch.")

    site = _read_pages_site(ctx.repo)
    if site is None:
        _create_pages_site(ctx.repo)
    else:
        _require_pages_source(ctx.repo, site)
        print("  Pages site already exists with the gh-pages source.")

    homepage = f"https://{ctx.org}.github.io/{ctx.name}/"
    github.write_json(
        "PATCH",
        f"repos/{ctx.repo}",
        {"homepage": homepage},
    )
    print(f"  Homepage set to {homepage}")


def _check_remote_steps(ctx: RepoInitContext) -> set[int]:
    """Check which remote-only steps are already complete."""
    completed: set[int] = set()

    try:
        github.read_output("repo", "view", ctx.repo, "--json", "name")
        completed.add(1)
    except subprocess.CalledProcessError:
        pass

    if _remote_branch_exists(ctx.repo, "develop") and _remote_branch_exists(ctx.repo, "main"):
        completed.add(8)

    return completed


def run_wizard(ctx: RepoInitContext) -> None:
    """Run all wizard steps, skipping completed ones."""
    # Resume state is a property of the TARGET, not of wherever the operator is
    # standing. Only trust the local checkpoint commits when CWD is the target's
    # own clone; an unrelated repo's `chore(init): step N -` commits would
    # otherwise be misread as this repo's progress and silently skip
    # vergil.toml / config / CI steps (#2717).
    #
    # Adopt is the exception: it is an idempotent "overwrite managed files to
    # canonical state" run, so every generation step must re-run regardless of
    # prior init history. The `chore(init): step N -` markers are permanent in
    # any previously-init'd repo and describe a PAST init, not current drift —
    # trusting them would skip regenerating managed files (notably ci.yml),
    # directly contradicting adopt's stated overwrite contract (#2795).
    # Checkpoint-based resume is meaningful only for an interrupted FRESH init.
    cwd_slug = cwd_repo_slug()
    if ctx.adopt:
        local_completed = set()
    elif cwd_slug is not None and cwd_slug.lower() == ctx.repo.lower():
        try:
            log_output = git.read_output("log", "--oneline")
        except subprocess.CalledProcessError:
            log_output = ""
        local_completed = detect_completed_steps(log_output)
    else:
        local_completed = set()

    remote_completed = _check_remote_steps(ctx)

    ctx.completed_steps = local_completed | remote_completed

    if ctx.completed_steps:
        print(f"Resuming — completed steps: {sorted(ctx.completed_steps)}")

    steps: list[tuple[int, str, Any]] = [
        (1, "Repo creation", lambda: step_create_repo(ctx)),
        (2, "Clone", lambda: step_clone(ctx)),
        (3, "vergil.toml", lambda: step_generate_config(ctx)),
        (4, "Config files", lambda: step_scaffold_config_files(ctx)),
        (5, "Language skeleton", lambda: step_scaffold_language(ctx)),
        (6, "CI/CD workflows", lambda: step_ci_cd_workflows(ctx)),
        (7, "Docs site", lambda: step_docs_site(ctx)),
        (8, "Branch structure", lambda: step_branch_structure(ctx)),
        (9, "GitHub config", lambda: step_github_config(ctx)),
        (10, "Agent audit markers", lambda: step_audit_markers(ctx)),
        (11, "GitHub Pages", lambda: step_github_pages(ctx)),
    ]

    # Refuse a yes to integration tests before step 1 creates anything (#4462).
    ask_integration_tests_before_creation(ctx)

    for step_num, desc, func in steps:
        if step_num in ctx.completed_steps:
            print(f"Step {step_num} ({desc}): already completed, skipping.")
            if step_num == 3:
                # The later steps render from step 3's answers: rebuild them
                # from the committed vergil.toml, or stop (#3977).
                restore_generated_config(ctx)
        else:
            func()
            # A later refusal names what this run has already done (#4462).
            ctx.completed_steps.add(step_num)
        if step_num == 8:
            # Every resumed run checks too: a run stopped by this check skips
            # step 8 when it is re-run (#4376).
            check_workflows_registered(ctx)

    print("\nRepository bootstrap complete!")
    print(f"  Repo: https://github.com/{ctx.repo}")
    if ctx.publish_docs:
        print(f"  Docs: https://{ctx.org}.github.io/{ctx.name}/")
    print("  Ready for PRs.")
