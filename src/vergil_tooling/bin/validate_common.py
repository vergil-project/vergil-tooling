"""Common validation checks.

Runs inside the dev container via ``vrg-container-run``:
  1. Repository profile validation (includes README structural checks)
  2. markdownlint on docs/site/, docs/security/, docs/specs/, README.md and
     epics/, plus the extra ``[markdownlint].paths`` the repo lists (issue #5448), in one
     pass against the bundled config, which disables MD013 line-length (issue #4103);
     :func:`lint_markdown` lints given files the same way, for
     ``vrg-validate --markdown`` (issue #4589)
  3. docs-links: links to a mike-versioned Vergil docs site carry a version
     segment (``latest``, ``dev`` or a version number), over the default
     markdown scope less ``epics/archive/`` (issue #3831); the extra
     ``[markdownlint].paths`` are not in that scope (issue #5448)
  4. shellcheck on all shell scripts under ``scripts/`` and every ``*.sh``
     file elsewhere in the repository (issue #3830)
  5. yamllint on YAML files under ``.github/`` and ``docs/`` using
     the bundled canonical config (issue #302, #590)
  6. dependabot-limit: every ``.github/dependabot.yml`` ``updates`` entry
     must carry ``open-pull-requests-limit: 0`` (epic .github#420)
  7. hadolint on Dockerfile* files at the repo root
  8. actionlint on ``.github/workflows/``
  9. runner-labels: no workflow value may be ``ubuntu-latest``; runners are
     pinned to ``ubuntu-24.04`` (epic .github#649)
  10. secrets-inherit: a job passes ``secrets: inherit`` only to an
     allow-listed vergil-actions workflow (epic .github#1384)
  11. ansible-lint when the repo carries Ansible content, using the
     bundled canonical config as the rule baseline while honoring the
     repo's local ``skip_list`` / ``exclude_paths`` (issues #1667, #1952)

Every discovered file list drops the paths the repo's ``.gitignore`` excludes,
so local build output inside a linted scope is never linted (issue #3594).
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from vergil_tooling.bin import repo_profile
from vergil_tooling.lib import dependabot, doc_links, doc_sites, git, secrets_inherit
from vergil_tooling.lib.config import ConfigError, read_config
from vergil_tooling.lib.docs_nav import Finding

if TYPE_CHECKING:
    from collections.abc import Sequence


def main(argv: list[str] | None = None) -> int:  # noqa: ARG001
    repo_root = git.repo_root()

    print("Running: repo-profile")
    rc = repo_profile.main([])
    if rc != 0:
        return rc

    try:
        cfg = read_config(repo_root)
        markdown_files = _drop_gitignored(
            repo_root,
            _find_markdown_files(
                repo_root, ignore=cfg.markdownlint.ignore, paths=cfg.markdownlint.paths
            ),
        )
    except (FileNotFoundError, ConfigError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    # The "(N files ...)" counts below name their fixed discovery scope on
    # purpose: each check lints a scoped slice of the working tree (published
    # docs, scripts/, etc.), NOT the branch diff. Agents kept reading a bare
    # "(N files)" as "N markdown files I changed" and reporting a phantom
    # off-by-one when a changed file fell outside the scope (issue #2601).
    if markdown_files:
        scope = _markdown_scope(cfg.markdownlint.paths)
        print(f"Running: markdownlint ({len(markdown_files)} files in {scope})")
        rc = _run_markdownlint(markdown_files)
        if rc != 0:
            return rc

    org = doc_sites.repo_org(repo_root)
    own_site = _own_docs_site(repo_root, publishes_docs=cfg.publish.docs)
    rc = _check_docs_links(repo_root, org=org, own_site=own_site)
    if rc != 0:
        return rc

    shell_files = _drop_gitignored(repo_root, _find_shell_files(repo_root))
    if shell_files:
        print(f"Running: shellcheck ({len(shell_files)} files in scripts/, *.sh repo-wide)")
        result = subprocess.run(  # noqa: S603
            ["shellcheck", *shell_files],  # noqa: S607
            check=False,
        )
        if result.returncode != 0:
            return result.returncode

    yaml_files = _drop_gitignored(repo_root, _find_yaml_files(repo_root))
    if yaml_files:
        print(
            f"Running: yamllint ({len(yaml_files)} files in "
            ".github/, repo root, docs/site/mkdocs.yml)"
        )
        yaml_config = files("vergil_tooling.configs") / "yamllint.yaml"
        result = subprocess.run(  # noqa: S603
            ["yamllint", "--config-file", str(yaml_config), *yaml_files],  # noqa: S607
            check=False,
        )
        if result.returncode != 0:
            return result.returncode

    rc = _check_dependabot_limit(repo_root)
    if rc != 0:
        return rc

    dockerfile_files = _drop_gitignored(repo_root, _find_dockerfiles(repo_root))
    if dockerfile_files:
        print(f"Running: hadolint ({len(dockerfile_files)} Dockerfile* in repo root)")
        result = subprocess.run(  # noqa: S603
            ["hadolint", *dockerfile_files],  # noqa: S607
            check=False,
        )
        if result.returncode != 0:
            return result.returncode

    workflows_dir = repo_root / ".github" / "workflows"
    if workflows_dir.is_dir():
        print("Running: actionlint")
        result = subprocess.run(  # noqa: S603
            ["actionlint"],  # noqa: S607
            check=False,
        )
        if result.returncode != 0:
            return result.returncode

    rc = _check_runner_labels(repo_root)
    if rc != 0:
        return rc

    rc = _check_secrets_inherit(repo_root)
    if rc != 0:
        return rc

    if _has_ansible_content(repo_root):
        print("Running: ansible-lint")
        ansible_config = files("vergil_tooling.configs") / "ansible-lint.yaml"
        overrides: list[str] = []
        local_config = _find_ansible_lint_config(repo_root)
        if local_config is not None:
            try:
                overrides = _ansible_lint_overrides(local_config)
            except yaml.YAMLError as exc:
                print(
                    f"error: failed to parse {local_config}: {exc}",
                    file=sys.stderr,
                )
                return 1
        result = subprocess.run(  # noqa: S603
            ["ansible-lint", "-c", str(ansible_config), *overrides],  # noqa: S607
            check=False,
        )
        if result.returncode != 0:
            return result.returncode

    return 0


def _drop_gitignored(repo_root: Path, paths: list[str]) -> list[str]:
    """Drop the paths the repository's gitignore rules exclude (issue #3594).

    The file-list checks walk the working tree, so build output that lands
    inside a linted scope (e.g. the release notes and changelog that
    ``vrg-container-docs build`` copies into ``docs/site/docs/``) would
    otherwise be linted although it is never committed. Filtering against the
    repo's own ``.gitignore`` keeps each scope to source without every repo
    repeating its ignore list in ``vergil.toml``. Tracked files are always
    kept, and a ``git check-ignore`` failure raises rather than linting less.
    """
    ignored = git.ignored_paths(paths, repo=repo_root)
    return [path for path in paths if path not in ignored]


def _check_dependabot_limit(repo_root: Path) -> int:
    """Reject any ``dependabot.yml`` entry that could open a PR (epic .github#420).

    Runs only when ``.github/dependabot.yml`` exists — the file is never
    required here. It checks **only** that every ``updates`` entry carries
    ``open-pull-requests-limit: 0`` (a missing key means Dependabot's default
    of 5); exact match against the canonical render is the config audit's job.
    """
    path = repo_root / dependabot.DEPENDABOT_PATH
    if not path.is_file():
        return 0
    print(f"Running: dependabot-limit ({dependabot.DEPENDABOT_PATH.as_posix()})")
    violations = dependabot.limit_violations(path.read_text(encoding="utf-8"))
    for reason in violations:
        print(f"dependabot.yml: {reason}", file=sys.stderr)
    return 1 if violations else 0


def _own_docs_site(repo_root: Path, *, publishes_docs: bool) -> str | None:
    """Return the checking repository's own site on the org's Pages host, or
    ``None`` when it has none (issue #4612).

    The site is the repository's name when ``[publish].docs`` is true and
    ``origin`` is a repository of an org that :mod:`vergil_tooling.lib.doc_sites`
    lists, on github.com or the local forge. A repository that publishes no
    docs, has no ``origin``, lives elsewhere or lives in an org the inventory does not list
    has no site there. A git failure raises rather than checking less.
    """
    if not publishes_docs:
        return None
    origin = doc_sites.repo_origin(repo_root)
    if origin is None:
        return None
    owner, name = origin
    return name if doc_sites.org_docs(owner) is not None else None


def _check_docs_links(
    repo_root: Path, *, org: str | None = None, own_site: str | None = None
) -> int:
    """Refuse links to a mike-versioned Vergil docs site that lack a version
    segment (issue #3831), and links to a site on an org's Pages host that is
    not published at all (issue #4599).

    A deep link such as ``https://vergil-project.github.io/<site>/guides/x/``
    returns 404 on a mike-versioned site; it needs ``latest/``, ``dev/`` or a
    version number after the site name. A bare site root is allowed. A link to
    a site that the org does not publish returns 404 whatever its path, so it
    is refused too. The scope is markdownlint's (``docs/site/**/*.md``,
    ``docs/security/**/*.md``, ``docs/specs/**/*.md``, ``README.md``,
    ``epics/**/*.md``) less
    ``epics/archive/``, and independent of ``[markdownlint].ignore``: a file
    left out of the lint still publishes its links. The sites are the lists in
    :mod:`vergil_tooling.lib.doc_sites`, so no network is used.

    Links to vergil-project's Pages host are judged and enforced from every
    org. *org* is the org of the checked repository (lower-case, or ``None``
    when it has no GitHub ``origin``). When it is another org the inventory
    lists, its own Pages host is judged too, and its hits are warnings until
    that org is enforcing; an org the inventory does not list gets only the
    vergil-project check. *own_site*, the repository's own site on *org*'s host
    (:func:`_own_docs_site`), is published there. Each hit is named by path and
    line, in line order.
    """
    scan = scan_docs_links(repo_root, org=org, own_site=own_site)
    if not scan.files:
        return 0
    print(
        f"Running: docs-links ({len(scan.files)} files in docs/site/, docs/security/, "
        "docs/specs/, README.md, "
        "epics/ less epics/archive/)"
    )
    for hit in scan.hits:
        if hit.enforced:
            print(f"{hit.path}:{hit.line}: {hit.message}", file=sys.stderr)
        else:
            print(f"{hit.path}:{hit.line}: warning: {hit.message}", file=sys.stderr)
    return 1 if any(hit.enforced for hit in scan.hits) else 0


@dataclass(frozen=True)
class DocsLinkHit:
    """One link the docs-link check refuses or warns about.

    *path* is the markdown file's path relative to the repository, *line* its
    1-based line, *message* the text the check prints, and *enforced* whether the
    hit fails the check rather than warning.
    """

    path: str
    line: int
    message: str
    enforced: bool


@dataclass(frozen=True)
class DocsLinkScan:
    """What the docs-link check read and found: the markdown *files* it scanned,
    and its *hits* in file order, then line order."""

    files: list[str]
    hits: list[DocsLinkHit]


def scan_docs_links(
    repo_root: Path,
    *,
    org: str | None = None,
    own_site: str | None = None,
    enforce_org: bool = False,
) -> DocsLinkScan:
    """Collect the docs-link check's hits over the checkout, as data; print nothing.

    This is the one scan of :func:`_check_docs_links`, which prints it, and of
    the audit (:func:`docs_link_findings`). *enforce_org* judges the checkout's
    own org as enforcing, whatever the lists say: the audit's rule, under which
    every hit is a finding. Without it an org is enforced once the lists say so.
    """
    owners = [doc_sites.VERGIL_PROJECT_ORG]
    if (
        org is not None
        and org != doc_sites.VERGIL_PROJECT_ORG
        and doc_sites.org_docs(org) is not None
    ):
        owners.append(org)
    if own_site is not None and org not in owners:
        msg = f"own site {own_site} given for {org!r}, which the docs check does not judge"
        raise ValueError(msg)
    archive = repo_root / "epics" / "archive"
    markdown_files = [
        path
        for path in _drop_gitignored(repo_root, _find_markdown_files(repo_root))
        if not Path(path).is_relative_to(archive)
    ]
    hits: list[DocsLinkHit] = []
    for markdown in markdown_files:
        path = Path(markdown)
        rel = path.relative_to(repo_root).as_posix()
        text = path.read_text(encoding="utf-8")
        found: list[tuple[int, str, bool]] = []
        for owner in owners:
            host_own_site = own_site if owner == org else None
            # vergil-project's host is enforced from every org; another listed
            # org's host is enforced only once that org is, or always when the
            # caller judges the checkout's own org as enforcing.
            enforced = (
                owner == doc_sites.VERGIL_PROJECT_ORG
                or doc_sites.is_enforcing(owner)
                or (enforce_org and owner == org)
            )
            found += [
                (
                    line,
                    f"{url} has no version segment and returns 404; "
                    f"use {doc_links.versioned_form(url, owner)}",
                    enforced,
                )
                for line, url in doc_links.unversioned_links(
                    text, owner=owner, own_site=host_own_site
                )
            ]
            found += [
                (line, f"{url} links to {site}, which is not {_published_label(owner)}", enforced)
                for line, site, url in doc_links.unpublished_links(
                    text, owner=owner, own_site=host_own_site
                )
            ]
        # Stable sort: two hits on one line keep each kind's text order.
        hits += [
            DocsLinkHit(path=rel, line=line, message=message, enforced=enforced)
            for line, message, enforced in sorted(found, key=lambda hit: hit[0])
        ]
    return DocsLinkScan(files=markdown_files, hits=hits)


def docs_link_findings(repo_root: Path, *, org: str | None) -> list[Finding]:
    """Return the docs-link check's hits over the checkout as audit findings.

    The audit judges the checkout's own org as enforcing, so every hit is a
    finding, and the findings are labelled with the ``links`` source. The
    checkout's own site is judged as :func:`_check_docs_links` judges it. A
    checkout with no ``vergil.toml`` is not judged here: the missing file
    raises :class:`FileNotFoundError` from :func:`read_config`, and the audit
    reports such a checkout as unjudged before it calls this.
    """
    publishes = _read_publishes_docs(repo_root)
    own_site = _own_docs_site(repo_root, publishes_docs=publishes)
    scan = scan_docs_links(repo_root, org=org, own_site=own_site, enforce_org=True)
    return [
        Finding(
            rule="docs-link",
            path=f"{hit.path}:{hit.line}",
            message=hit.message,
            source="links",
        )
        for hit in scan.hits
    ]


def _read_publishes_docs(repo_root: Path) -> bool:
    """Return whether the checkout's ``vergil.toml`` says it publishes docs.

    A missing ``vergil.toml`` raises :class:`FileNotFoundError` (issue #5690):
    it is not a checkout that publishes no docs.
    """
    return read_config(repo_root).publish.docs


def _published_label(owner: str) -> str:
    """Name the sites *owner* publishes, for a message about an unpublished one."""
    if owner == doc_sites.VERGIL_PROJECT_ORG:
        return "a published Vergil docs site"
    return f"a published docs site of {owner}"


_FLOATING_RUNNER_LABEL = "ubuntu-latest"
_PINNED_RUNNER_LABEL = "ubuntu-24.04"


def _check_runner_labels(repo_root: Path) -> int:
    """Refuse the floating ``ubuntu-latest`` runner label (epic .github#649).

    Every GitHub-hosted runner is pinned to Ubuntu 24.04, so a workflow value
    that is exactly ``ubuntu-latest`` (a ``runs-on`` value or list item, a
    ``strategy.matrix`` value, a ``with:`` input, or any other scalar) is
    named by path and line. Each workflow is composed, not grepped, so
    comments and longer strings that merely contain the label are ignored,
    and an aliased value is named once, at its anchor. A workflow that is not
    YAML fails the check rather than passing unread. No workflows returns 0.
    """
    workflow_files = _find_workflow_files(repo_root)
    if not workflow_files:
        return 0
    print(f"Running: runner-labels ({len(workflow_files)} files in .github/workflows/)")
    failed = False
    for workflow in workflow_files:
        path = Path(workflow)
        rel = path.relative_to(repo_root).as_posix()
        text = path.read_text(encoding="utf-8")
        try:
            documents = list(yaml.compose_all(text, Loader=yaml.SafeLoader))
        except yaml.YAMLError as exc:
            print(f"{rel}: unparseable: {exc}", file=sys.stderr)
            failed = True
            continue
        for line in _floating_label_lines(documents):
            print(
                f"{rel}:{line}: {_FLOATING_RUNNER_LABEL} is not allowed; "
                f"use {_PINNED_RUNNER_LABEL}",
                file=sys.stderr,
            )
            failed = True
    return 1 if failed else 0


def _check_secrets_inherit(repo_root: Path) -> int:
    """Refuse ``secrets: inherit`` outside the allow-list (epic .github#1384).

    A job may pass ``secrets: inherit`` only to a vergil-actions workflow in
    :data:`~vergil_tooling.lib.secrets_inherit.INHERIT_ALLOWED`, the ones
    that read the automation environment's secrets; every other caller
    passes an explicit secrets map. Each refused ``inherit`` is named by path
    and line with its job and ``uses:``. A workflow that is not YAML fails
    the check rather than passing unread. No workflows returns 0.
    """
    workflow_files = _find_workflow_files(repo_root)
    if not workflow_files:
        return 0
    print(f"Running: secrets-inherit ({len(workflow_files)} files in .github/workflows/)")
    failed = False
    for workflow in workflow_files:
        path = Path(workflow)
        rel = path.relative_to(repo_root).as_posix()
        try:
            violations = secrets_inherit.inherit_violations(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            print(f"{rel}: unparseable: {exc}", file=sys.stderr)
            failed = True
            continue
        for violation in violations:
            target = violation.uses if violation.uses is not None else "no reusable workflow"
            print(
                f"{rel}:{violation.line}: job {violation.job} passes secrets: inherit to "
                f"{target}; inherit is allowed only for the vergil-actions workflows "
                f"{', '.join(secrets_inherit.INHERIT_ALLOWED)}. Pass an explicit secrets map",
                file=sys.stderr,
            )
            failed = True
    return 1 if failed else 0


def _floating_label_lines(documents: list[yaml.Node]) -> list[int]:
    """Return the 1-based line of every scalar value that is exactly
    ``ubuntu-latest`` in the composed *documents*, in document order.

    Mapping keys are not values and are skipped. A node reached twice through
    an alias is visited once.
    """
    lines: list[int] = []
    seen: set[int] = set()
    stack: list[yaml.Node] = list(reversed(documents))
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, yaml.ScalarNode):
            if node.value == _FLOATING_RUNNER_LABEL:
                lines.append(node.start_mark.line + 1)
        elif isinstance(node, yaml.SequenceNode):
            stack.extend(reversed(node.value))
        else:
            # A composed node is a scalar, a sequence or a mapping.
            stack.extend(value for _key, value in reversed(node.value))
    return lines


def _find_workflow_files(repo_root: Path) -> list[str]:
    """Return the workflows GitHub reads, ``.github/workflows/*.yml`` and
    ``*.yaml`` at the top level, tracked or untracked, leaving out what
    ``.gitignore`` excludes.

    ``git ls-files`` lists them the way :func:`_find_repo_sh_files` lists shell
    files; a tracked file deleted from the working tree is dropped. A git
    failure raises rather than checking less.
    """
    output = git.read_output(
        "-C",
        str(repo_root),
        "ls-files",
        "-z",
        "--cached",
        "--others",
        "--exclude-standard",
        "--",
        ".github/workflows/*.yml",
        ".github/workflows/*.yaml",
    )
    workflows_dir = repo_root / ".github" / "workflows"
    found: set[str] = set()
    for rel in output.split("\0"):
        if not rel:
            continue
        path = repo_root / rel
        if path.parent == workflows_dir and path.is_file():
            found.add(str(path))
    return sorted(found)


def _find_shell_files(repo_root: Path) -> list[str]:
    """Discover shell files: everything under scripts/ that looks like a
    script, plus every ``*.sh`` file anywhere in the repository.

    Under ``scripts/``, extensionless executables in ``bin/`` and
    ``git-hooks/`` count as shell too. Outside it only the ``.sh`` suffix
    marks a shell file, found by :func:`_find_repo_sh_files`, so scripts
    kept elsewhere (a plugin's ``hooks/``, an action's step scripts, a
    repo's ``tests/``) are linted as well (issue #3830).
    """
    found: set[str] = set(_find_repo_sh_files(repo_root))
    scripts_dir = repo_root / "scripts"
    if scripts_dir.is_dir():
        for path in scripts_dir.rglob("*"):
            if not path.is_file():
                continue
            if path.suffix == ".sh" or "git-hooks" in path.parts or "bin" in path.parts:
                found.add(str(path))
    return sorted(found)


def _find_repo_sh_files(repo_root: Path) -> list[str]:
    """Return every ``*.sh`` file in the repository, tracked or untracked,
    leaving out what ``.gitignore`` excludes (issue #3830).

    ``git ls-files`` lists them without walking ignored trees such as
    ``.worktrees/``, ``.venv/`` or ``node_modules/``. A tracked file deleted
    from the working tree is dropped, since there is nothing to lint. A git
    failure raises rather than linting less.
    """
    output = git.read_output(
        "-C",
        str(repo_root),
        "ls-files",
        "-z",
        "--cached",
        "--others",
        "--exclude-standard",
        "--",
        "*.sh",
    )
    found: list[str] = []
    for rel in output.split("\0"):
        if not rel:
            continue
        path = repo_root / rel
        if path.is_file():
            found.append(str(path))
    return found


_MARKDOWN_SCOPE = "docs/site/, docs/security/, docs/specs/, README.md, epics/"


def _markdown_scope(extra_paths: Sequence[str]) -> str:
    """Return the markdownlint scope as text: the fixed scope, plus the repo's
    ``[markdownlint].paths`` when it lists any (issue #5448)."""
    if not extra_paths:
        return _MARKDOWN_SCOPE
    return f"{_MARKDOWN_SCOPE}, {', '.join(extra_paths)}"


def _run_markdownlint(markdown_files: Sequence[str], *, fix: bool = False) -> int:
    """Run markdownlint over *markdown_files* against the bundled config, the
    one config every file in the gate's scope is linted with (issue #4103)."""
    markdownlint_config = files("vergil_tooling.configs") / "markdownlint.yaml"
    fix_args = ["--fix"] if fix else []
    result = subprocess.run(  # noqa: S603
        ["markdownlint", "--config", str(markdownlint_config), *fix_args, *markdown_files],  # noqa: S607
        check=False,
    )
    return result.returncode


def lint_markdown(paths: Sequence[str], *, fix: bool = False) -> int:
    """Lint the given markdown files exactly as the gate's markdownlint step
    does (issue #4589): ``vrg-validate --markdown <file>...``.

    A bare ``markdownlint <file>`` uses markdownlint's defaults, MD013 on, so
    it flags lines the gate passes. Here a path is linted against the bundled
    config only when the gate lints it: it is in the gate's scope
    (:func:`_find_markdown_files`, less the ``[markdownlint].ignore`` paths)
    and not gitignored. A path the gate does not lint is named and skipped,
    so the ad-hoc result never disagrees with the gate. A path that is not a
    file is an error. *fix* passes ``--fix`` to markdownlint.
    """
    missing = [path for path in paths if not Path(path).is_file()]
    if missing:
        for path in missing:
            print(f"ERROR: {path}: no such file", file=sys.stderr)
        return 1
    repo_root = git.repo_root()
    try:
        cfg = read_config(repo_root)
        default_files = _find_markdown_files(
            repo_root, ignore=cfg.markdownlint.ignore, paths=cfg.markdownlint.paths
        )
    except (FileNotFoundError, ConfigError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    scope_text = _markdown_scope(cfg.markdownlint.paths)
    scope = {Path(path).resolve() for path in _drop_gitignored(repo_root, default_files)}
    linted: list[str] = []
    for path in paths:
        if Path(path).resolve() in scope:
            linted.append(path)
        else:
            print(
                f"markdownlint: {path} is not linted by vrg-validate "
                f"(outside {scope_text}, ignored or gitignored); skipped"
            )
    if not linted:
        return 0
    print(f"Running: markdownlint ({len(linted)} of {len(paths)} files given)")
    return _run_markdownlint(linted, fix=fix)


def _find_markdown_files(
    repo_root: Path, ignore: list[str] | None = None, paths: list[str] | None = None
) -> list[str]:
    """Discover the markdown markdownlint checks: ``docs/site/**/*.md``,
    ``docs/security/**/*.md``, ``docs/specs/**/*.md``, ``README.md`` and
    ``epics/**/*.md``, plus the repo's extra ``[markdownlint].paths`` (issue #5448).

    All of it is linted in one pass against the bundled config (issue #4103).
    ``docs/security/`` holds published security records such as the
    Scorecard snapshots (issue #5012); ``docs/specs/`` holds the design specs
    (issue #6023). The rest of ``docs/`` stays out. The
    ``[markdownlint].ignore`` paths drop files under ``docs/site/``,
    ``docs/security/``, ``docs/specs/``, ``epics/`` and the extra paths;
    ``README.md`` is always linted.

    Each extra path is repo-relative: a directory is searched recursively for
    ``*.md``, a file is taken as it is. A listed path that does not exist, or
    a listed file that is not ``.md``, raises :class:`ConfigError` rather than
    being skipped. The result is deduplicated and sorted. Paths are not
    gitignore-filtered here; the callers do that.
    """
    found: set[str] = set()
    ignore_paths = [repo_root / p for p in (ignore or [])]

    def _keep(path: Path) -> bool:
        return not any(path.is_relative_to(ip) for ip in ignore_paths)

    for tree in (
        repo_root / "docs" / "site",
        repo_root / "docs" / "security",
        repo_root / "docs" / "specs",
        repo_root / "epics",
    ):
        if tree.is_dir():
            found.update(str(path) for path in tree.rglob("*.md") if _keep(path))

    readme = repo_root / "README.md"
    if readme.is_file():
        found.add(str(readme))

    for entry in paths or []:
        target = repo_root / entry
        if not target.exists():
            msg = f"[markdownlint].paths entry '{entry}' does not exist"
            raise ConfigError(msg)
        if target.is_dir():
            found.update(
                str(path) for path in target.rglob("*.md") if path.is_file() and _keep(path)
            )
        elif target.suffix != ".md":
            msg = f"[markdownlint].paths entry '{entry}' is not a .md file"
            raise ConfigError(msg)
        elif _keep(target):
            found.add(str(target))

    return sorted(found)


def _find_dockerfiles(repo_root: Path) -> list[str]:
    """Discover Dockerfile* files at the repo root."""
    found: list[str] = []
    for path in repo_root.iterdir():
        if path.is_file() and path.name.startswith("Dockerfile"):
            found.append(str(path))
    return sorted(found)


_YAML_EXTS = frozenset({".yml", ".yaml"})


def _find_yaml_files(repo_root: Path) -> list[str]:
    """Discover YAML files we care about: repo-root config
    (.markdownlint.yaml etc.), `.github/` tree (workflows, issue
    templates), and `docs/site/mkdocs.yml`.

    Vendored paths (`.worktrees`, `.venv`,
    `node_modules`) are excluded by construction — discovery only
    walks the listed locations, never venv/worktree subtrees.
    """
    found: list[str] = []

    # Repo-root level YAML config files (e.g., .markdownlint.yaml).
    for path in repo_root.iterdir():
        if path.is_file() and path.suffix in _YAML_EXTS:
            found.append(str(path))

    # .github/ tree (workflows, issue templates, etc.).
    github_dir = repo_root / ".github"
    if github_dir.is_dir():
        for path in github_dir.rglob("*"):
            if path.is_file() and path.suffix in _YAML_EXTS:
                found.append(str(path))

    # docs/site/mkdocs.yml.
    mkdocs = repo_root / "docs" / "site" / "mkdocs.yml"
    if mkdocs.is_file():
        found.append(str(mkdocs))

    return sorted(set(found))


# Explicit signal files/directories that mark a repo as carrying Ansible
# content. Ansible playbooks are plain YAML with no unique extension, so
# detection is heuristic — we gate on concrete, deterministic signals
# rather than deferring to ansible-lint's own auto-detection (issue #1667).
_ANSIBLE_FILE_SIGNALS = (
    "ansible.cfg",
    ".ansible-lint",
    ".ansible-lint.yml",
    ".ansible-lint.yaml",
    "galaxy.yml",
)
# ``ansible`` is listed first: a top-level ``ansible/`` directory is the most
# common convention for standardizing Ansible layout (playbooks + a nested
# ``ansible/roles`` tree), more common than bare root-level
# ``playbooks/``/``roles/``. Detecting it also covers the nested
# ``ansible/roles`` and ``ansible/playbooks`` layouts, since those imply a
# top-level ``ansible/`` directory (issue #1906).
_ANSIBLE_DIR_SIGNALS = ("ansible", "playbooks", "roles")


def _has_ansible_content(repo_root: Path) -> bool:
    """Return True when the repo carries Ansible content.

    Detection is signal-based: a recognized config/manifest file at the
    repo root (``ansible.cfg``, ``.ansible-lint*``, ``galaxy.yml``), a
    role/collection metadata file (``meta/main.yml``), or an ``ansible/``,
    ``playbooks/``, or ``roles/`` directory. Mirrors the conditional-skip
    behavior of the other common checks — no Ansible content means the
    check is skipped.
    """
    if any((repo_root / name).is_file() for name in _ANSIBLE_FILE_SIGNALS):
        return True
    if (repo_root / "meta" / "main.yml").is_file():
        return True
    return any((repo_root / name).is_dir() for name in _ANSIBLE_DIR_SIGNALS)


# Repo-local ansible-lint config filenames, in ansible-lint's own discovery
# order. We pass the bundled config via ``-c``, which suppresses ansible-lint's
# config discovery entirely, so we read these ourselves to recover the two
# repo-side levers the gate must still honor (issue #1952).
_ANSIBLE_LINT_CONFIG_NAMES = (
    ".ansible-lint",
    ".ansible-lint.yml",
    ".ansible-lint.yaml",
)


def _find_ansible_lint_config(repo_root: Path) -> Path | None:
    """Return the repo's local ansible-lint config file, if any."""
    for name in _ANSIBLE_LINT_CONFIG_NAMES:
        candidate = repo_root / name
        if candidate.is_file():
            return candidate
    return None


def _ansible_lint_overrides(config_path: Path) -> list[str]:
    """Translate a repo's local ansible-lint ``skip_list`` / ``exclude_paths``
    into CLI flags layered on top of the bundled ``-c`` baseline.

    Passing ``-c <bundled>`` makes ansible-lint ignore the repo's own config
    discovery, so a consuming repo otherwise cannot defer rules (``skip_list``)
    or scope out non-Ansible YAML (``exclude_paths``). We read those two keys
    ourselves and re-express them as ``-x rule1,rule2`` and ``--exclude <path>``
    flags, which apply on top of the bundled rule baseline (issue #1952).

    Raises ``yaml.YAMLError`` if the config is not valid YAML; the caller
    surfaces that as a hard failure rather than silently dropping the repo's
    intended skips.
    """
    raw = yaml.safe_load(config_path.read_text())
    if not isinstance(raw, dict):
        return []

    overrides: list[str] = []

    skip_list = raw.get("skip_list")
    if isinstance(skip_list, list) and skip_list:
        overrides += ["-x", ",".join(str(rule) for rule in skip_list)]

    exclude_paths = raw.get("exclude_paths")
    if isinstance(exclude_paths, list):
        for entry in exclude_paths:
            overrides += ["--exclude", str(entry)]

    return overrides


if __name__ == "__main__":
    sys.exit(main())
