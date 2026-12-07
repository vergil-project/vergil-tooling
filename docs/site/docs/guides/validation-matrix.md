# Validation Matrix

This page maps every validation check to the tool that runs it and
where it runs. No git hooks are installed: every check runs inside a
`vrg-*` tool, in the Claude Code hook guard, or in PR CI.

## Check Summary

| Check | Run by | Local | PR CI |
| ----- | ------ | ----- | ----- |
| Raw `git` / `gh` blocked | Claude Code hook guard (`vrg-hook-guard`) | Agent sessions | -- |
| Branch name format at creation | `vrg-git` | Yes | -- |
| Worktree placement and naming | `vrg-git worktree add` | Yes | -- |
| Branch switch in the main worktree | `vrg-git checkout` / `switch` | Yes | -- |
| Branch and commit context | `vrg-commit` | Yes | -- |
| No auto-close keyword in the commit body | `vrg-commit` | Yes | -- |
| PR body issue linkage | `vrg-submit-pr` | Yes | -- |
| Repository profile | `vrg-validate` (repo-profile, common checks) | Yes | `quality / common` |
| Versions resolve against the window; toolchain selection; language floor | `vrg-validate` (config check, before any stage) | Yes | Every `vrg-validate` job |
| Markdown, shell, YAML, Dockerfile, workflow and Ansible lint | `vrg-validate` (common checks) | Yes | `quality / common` |
| Lint and typecheck | `vrg-validate` | Yes (primary version) | `quality / lint / <version>`, `quality / typecheck / <version>` |
| Release build | `vrg-validate` (build stage) | Yes (primary version), for a language that turns it on: Rust, TypeScript and Python | `quality / build / <version>` (once, primary version), for the same languages |
| Tests | `vrg-validate` | Yes (primary version; every version with `--all-versions`, Python only) | `test / unit / <version>` |
| Dependency audit | `vrg-validate` | Yes (primary version) | `audit / dependencies / <version>` |
| Custom validator | `vrg-validate` (custom stage) | Yes (primary version) | `quality / custom` (once, primary version) |
| Semgrep scan | `vrg-validate` (semgrep stage) | Yes | `security / semgrep` |
| Trivy scan | `vrg-validate` (trivy stage) | Yes | `security / trivy` |
| CodeQL scan | `ci-security.yml` | -- (CI-only) | `security / codeql` |
| GitHub code scanning results | GitHub, from the uploaded SARIF | -- (CI-only) | `Trivy`, `CodeQL` |
| Strict docs build | `vrg-validate` (docs stage) | Yes | `docs / docs` |
| Version bump | `ci-version-bump.yml` | -- (CI-only) | `version / version-bump` |
| Package build and install tests | `ci-package.yml` | -- (CI-only) | `package / evidence` |
| Image build and scan (vergil-containers) | vergil-containers CI | -- (CI-only) | `images / evidence` |

"Local" for `vrg-validate` means `vrg-container-run -- vrg-validate`,
which runs one container on the resolved primary version. PR CI
runs the same commands through the `vergil-actions` reusable workflows
on every resolved version (see
[Version resolution](ci-architecture.md#version-resolution)). See
[CI Architecture](ci-architecture.md) for the jobs and the required
checks.

The config check runs on every `vrg-validate` invocation, whatever
`--check` selects. It fails when the repo's versions do not resolve
against the published window (a pin outside the window, an app pin of
more than one version, an unreadable window) or when a file selects the
toolchain behind Vergil's back (for Python, `.python-version`; for
Rust, `rust-toolchain.toml` or the legacy `rust-toolchain`; for
TypeScript, `.nvmrc`, `.node-version`, or a root `package.json` field
that names a Node or package-manager version: `packageManager`,
`volta`, an `npm`, `pnpm` or `yarn` key under `engines`, or a
`devEngines` `runtime` or `packageManager` entry). A
declared floor that falls below the window's oldest version, or an
upper bound that excludes its newest (for Python, `requires-python`;
for Go, the `go.mod` `go` directive; for Rust, the root `Cargo.toml`'s
`rust-version`; for TypeScript, the root `package.json`'s `engines.node`
range), is printed as a warning and does not fail. An `engines.node`
that is not an npm semver range, or a range that admits no Node release,
fails. See
[Python version management](../standards/development/python/version-management.md#toolchain-selection-in-the-repo),
the Rust standards'
[Toolchain Selection](../standards/development/rust/overview.md#toolchain-selection),
and the TypeScript standards'
[Toolchain Selection](../standards/development/typescript/toolchain-and-strictness.md#toolchain-selection).

## PR CI Gates Not Run Locally

Each required PR CI check (see [CI gates](ci-architecture.md#ci-gates))
was compared with what `vrg-container-run -- vrg-validate` runs, in
vergil-tooling#4003. Every gap has a decision: it runs locally, it is
planned to run locally in a follow-up, or it stays CI-only for the
reason given. A gap that stays CI-only is a failure an agent cannot see
before the PR is opened.

Already run locally: `quality / common`, `quality / custom`,
`security / semgrep` (the [Semgrep scan](#semgrep-scan) stage),
`security / trivy` (the [Trivy scan](#trivy-scan) stage, #4445),
`docs / docs` (the [Docs build](#docs-build) stage, #4446), and
lint, typecheck, tests and audit on the primary version. The
repo-specific gates run locally too: vergil-containers'
`quality / hadolint` (vergil-containers#761) and vergil-actions' action
shell suites (vergil-actions#1108).

| PR CI check | Decision | Reason |
| ----------- | -------- | ------ |
| `security / codeql` | CI-only | It needs GitHub code scanning, its CLI is not in the dev images, and building its database is heavy. |
| `Trivy`, `CodeQL` | CI-only | GitHub computes them from the uploaded SARIF for the changed lines, so they cannot run locally. The local semgrep and trivy stages cover the findings behind them. Semgrep's own result is gated by `security / semgrep`; its GHAS `Semgrep OSS` check is not required (vergil-project/vergil-tooling#5227). |
| `version / version-bump` | CI-only | It compares the branch's version with `main`'s, so its result depends on where the release cycle stands, not on the change. |
| `package / evidence` | CI-only | It builds the `.deb` and `.rpm` packages and install-tests them across the distro matrix, which needs nested containers and a long run. |
| `images / evidence` | CI-only | It builds and scans the changed images on each architecture's own runner. |
| Non-primary versions of lint, typecheck, tests and audit | CI-only | Locally only the primary version runs, plus every version's tests with `--all-versions` (Python only). Lint and typecheck rarely differ between versions. |

Two follow-ups came out of the same review and change no gate's
decision. The `p/c` and `p/typescript` rulesets were defined both in
the semgrep stage and in `ci-security.yml`; since #4447
`vrg-semgrep-scan` is the one source of that mapping, and
`ci-security.yml`'s copy is redundant until vergil-actions drops it.
The CI gates require
`test / integration / <version>` when `[ci].integration-tests` is on,
but no reusable workflow runs an integration job yet, so such a repo
could not merge. The job stays deferred (#2721); since #4448
`vrg-github-repo-init` refuses the setting before it pushes anything,
and the CI-gates guard names it as the cause. No fleet repo turns it on
today.

## Agent and Git Wrappers

### Claude Code hook guard

**Trigger:** every `Bash` tool call in a Claude Code session, in a
repository that has a `vergil.toml`.

`.claude/hooks/guard.sh`, wired in `.claude/settings.json`, calls
`vrg-hook-guard`. It blocks raw `git` and `gh` commands and lets
`vrg-git`, `vrg-gh` and the other `vrg-*` tools through, but refuses an
agent's raw `vrg-gh` read of issue or PR content, naming `vrg-issue-read`.
See the
[Claude Code Hook Guard reference](../reference/hooks/pre-commit.md).

### vrg-git

**Trigger:** every `vrg-git` command.

- `vrg-git worktree add` must create the worktree as a direct child of
  `<project-root>/.worktrees/`. When `-b` creates a `feature/`,
  `bugfix/`, `hotfix/` or `chore/` branch, the branch must be
  `<type>/<N>-<slug>` and the directory must be `issue-<N>-<slug>`.
- `vrg-git checkout -b` and `vrg-git switch -c` apply the same branch
  name format.
- On all three creation paths, issue `<N>` must be open and must not be
  labelled `epic` or `archive`. A failed issue read refuses the branch.
- When `.worktrees/` exists, switching branches in the main worktree is
  blocked, except to a protected branch.

### vrg-commit

**Trigger:** every `vrg-commit`.

| Check | Error message | Fix |
| ----- | ------------- | --- |
| Detached HEAD | `detached HEAD is not allowed for commits` | Create a branch |
| Protected branch (`develop`, `release`, `main`) | `direct commits to protected branches are forbidden` | Create a feature branch |
| Prefix not allowed by `[project].branching-model` | `branch name must use ...` | Rename the branch |
| Missing issue number | `branch name must include a repo issue number` | Rename to `<type>/<N>-<slug>` |
| Work-branch commit from the main worktree when `.worktrees/` exists | `feature-branch commits from the main worktree are forbidden` | Commit from the worktree |
| Auto-close keyword in `--body` | `commit body contains a GitHub auto-close keyword` | Remove it; linkage goes on the PR |

`vrg-commit` also refuses a commit on a branch frozen by
`vrg-pr-workflow report-ready`, and a commit with nothing staged unless
`--allow-empty` is given. The [Git Workflow](git-workflow.md) guide
covers the branching models and the per-change cycle.

### vrg-submit-pr

**Trigger:** PR creation.

PR body issue linkage is checked when `vrg-submit-pr` builds the body.
`Ref #N` and `Closes #N` are accepted; `Fixes` and `Resolves` are
banned. There is no separate CI check for it.

## vrg-validate Checks

**Trigger:** `vrg-container-run -- vrg-validate` locally, and the
reusable CI workflows on every pull request.

Docker is the only host prerequisite, and a local run uses exactly one
container. The outer layer, `vrg-container-run`, launches the dev
container once and runs `vrg-validate` inside it. The inner layer,
`vrg-validate`, reads `[project].primary-language` from `vergil.toml` and
runs the common checks, then the language's checks from the built-in
command registry, then the semgrep scan, then the Trivy scan, then
the strict docs build,
then the repository's custom validator, as below. The
dev images come from
[vergil-containers](https://github.com/vergil-project/vergil-containers)
(see [Dev container images](ci-architecture.md#dev-container-images)).

### Common checks

`vrg-validate --check common` runs, in order:

1. repo-profile: `vergil.toml` is present and valid, and
   `README.md` follows the structural conventions. See the
   [repo-profile reference](../reference/lint/repo-profile.md).
2. markdownlint on `docs/site/**/*.md`, `docs/security/**/*.md`,
   `README.md` and `epics/`, in one pass with the canonical config bundled
   in vergil-tooling. A repo may add more files or folders with
   `[markdownlint].paths` in `vergil.toml`; see the
   [Extra paths](../reference/lint/markdown-standards.md#extra-paths)
   section. See the [Markdown Validation](../reference/lint/markdown-standards.md)
   reference.
3. docs-links: a link to a mike-versioned Vergil docs site must carry a
   version segment after the site name (`latest`, `dev` or a version
   number such as `2.1`), since a deep link without one returns 404. A
   bare site root is allowed, as mike redirects it. A link to a site
   name the org does not publish (anything but the versioned sites and
   the unversioned `docs` and `packages`) fails too. The check reads the
   same markdown as markdownlint, less `epics/archive/`, against the
   fixed inventory of each org's sites in vergil-tooling (no network)
   plus the checked repository's own site when it publishes docs, and
   names each hit by path and line, with its `/latest/` form or its site
   name. Links to vergil-project's host are enforced from every org; a
   repository in another listed org also has its own org's host judged,
   and those hits are warnings until that org is enforcing. See
   [Links to other Vergil docs sites](../reference/lint/markdown-standards.md#links-to-other-vergil-docs-sites).
4. shellcheck on shell scripts under `scripts/` and on every `*.sh`
   file elsewhere in the repository.
5. yamllint on YAML under `.github/` and `docs/`, with the bundled
   config.
6. dependabot-limit: when `.github/dependabot.yml` exists, every
   `updates` entry must carry `open-pull-requests-limit: 0` (a missing
   key means Dependabot's default of 5), so Dependabot never opens a PR
   (epic vergil-project/.github#420).
7. hadolint on `Dockerfile*` at the repository root.
8. actionlint on `.github/workflows/`.
9. runner-labels: no value in a `.github/workflows/*.yml` or `*.yaml`
   file (a `runs-on`, a matrix value, a `with:` input) may be
   `ubuntu-latest`. Pin GitHub-hosted runners to `ubuntu-24.04`; the
   check names each hit by path and line.
10. secrets-inherit: a job in a `.github/workflows/*.yml` or `*.yaml`
    file may pass `secrets: inherit` only to a vergil-actions workflow that
    reads the `automation` environment's secrets (`cd-release.yml`,
    `cd-docs.yml`, `cd-docs-refresh.yml`, `publish-index.yml`,
    `ops-github-config.yml`, `ops-upstream-refresh.yml`,
    `ops-epic-rollup.yml`, `ops-epic-sweep.yml`, `ops-agent-audit.yml`,
    `ops-docs-coverage.yml`).
    Every other caller passes an explicit secrets map; the check names each
    refused `inherit` by path and line. See
    [CD and ops: reusable-workflow secrets](ci-architecture.md#cd-and-ops-reusable-workflow-secrets).
11. ansible-lint, when the repository has Ansible content.

The first failing check stops the run. In CI the common checks run once,
as `quality / common`.

### Language checks

`vrg-validate` then runs the lint, typecheck, build, test and audit
commands for `[project].primary-language`. Pass `--check lint`,
`typecheck`, `build`, `test` or `audit` to run one stage.

The build stage runs the language's release build command, the same
command the release job runs, so a build that would fail at release
fails on the PR instead. It runs once, on the primary version, and only
for a language that turns it on. Rust does, with
`cargo build --release --locked --workspace` (epic
vergil-project/.github#1165), TypeScript does, with
`npm ci --ignore-scripts && npm run build` (epic
vergil-project/.github#1174), and Python does, with `uv build` (epic
vergil-project/.github#1914), the command its release job runs. A TypeScript repository must define a
`build` script in `package.json`; the `typescript-tools` stage checks
for it before any gate runs. In CI the build stage runs as
`quality / build / <version>`, once on the primary version, for the same
languages. For a language with no build check,
`--check build` prints `build: no build check for <language> — nothing
to run` and exits 0. `vrg-ci-resolve` reports the same answer as its
`build-enabled` field, the one CI reads.

A repository with none of its language's manifests is not bootstrapped
yet, such as a Rust repository that `vrg-github-repo-init` created with
no `Cargo.toml`. The manifests are the ones the dev image's warmup needs:

| Language | Manifests |
|---|---|
| Python | `pyproject.toml`, `uv.lock` |
| Rust | `Cargo.toml`, `Cargo.lock` |
| Go | `go.mod` |
| C++ | `conanfile.txt` or `conanfile.py`, `CMakeLists.txt`, `conan.lock` |
| TypeScript | `package.json`, `package-lock.json` |

For such a repository the install, lint, typecheck, build, test and
audit stages do not run. Each is recorded as a warning (⚠) whose reason names
the missing manifests, for example `skipped: no Cargo.toml, Cargo.lock (rust repo
not bootstrapped yet)`, on its row and in the run summary. The common
checks and the custom validator still run. A warning counts as passed,
so the run can reach merge review. The run record,
`.vergil/vrg-validate-last.json`, gives each skipped stage a `skip`
object with the reason `not-bootstrapped`, the language and the missing
manifests, so CI's evidence staging can tell this skip from any other
warning ([skip records](ci-evidence-convention.md#skip-records-a-gate-skipped-as-not-bootstrapped)). The skip applies only when every
manifest is missing: a repository with some of them, such as a
`pyproject.toml` with no `uv.lock`, runs the stages and fails on the
gap, as does a `Cargo.toml` with no `Cargo.lock`, or one that
`cargo fetch --locked` cannot resolve.

TypeScript has one exception. A `package.json` that declares no
dependencies, with no `package-lock.json`, is not bootstrapped either:
that is the minimal `package.json` `vrg-github-repo-init --language
typescript` writes (`name`, `version` and `private` only). A
`package.json` declares no dependencies when it has no `dependencies`,
`devDependencies`, `optionalDependencies` or `peerDependencies`, or each
is empty. Such a repository skips the install, `typescript-tools` and
language stages with the reason `skipped: no package-lock.json
(typescript repo not bootstrapped yet)`. A `package.json` that declares
any dependency but has no `package-lock.json` runs the stages, and its
install fails.

The skip also needs the repository to hold no source files of its
language (`.rs` for Rust, `.py` for Python, and so on), tracked or
untracked, ignored files left out. A repository with sources but none of
its manifests, such as a branch that deletes `Cargo.toml` from an
existing crate or adds Rust sources without one, has lost its manifest
rather than never had one: its install stage fails, naming the missing
manifests and the first sources found, and no language stage runs.

### TypeScript audit exceptions

The TypeScript audit stage runs `npm audit --audit-level=high --json`,
keeps its report as the `npm-audit.json` evidence, and passes it to
[`vrg-npm-audit-gate`](../reference/cli-tools-overview.md#vrg-npm-audit-gate)
for the verdict. npm has no ignore list, so the gate reads the
repository's `.npm-audit-exceptions`, the npm counterpart of
`.trivyignore`. Each line is one reviewed, time-boxed exception:

```text
# picomatch ReDoS: no patched release yet. Dev-only, through vitest, vite,
# tinyglobby and typescript-eslint. Remove once picomatch ships a fix.
GHSA-fc5q-39xc-vjpf exp:2026-12-31 owner/repo#123 ReDoS in picomatch <=4.0.7 with no patched release; dev-only
```

The fields, separated by spaces, are:

1. The advisory's GHSA ID, as in its `github.com/advisories` URL. npm's
   report names advisories only by GHSA ID, so a CVE ID is refused.
2. The expiry, `exp:YYYY-MM-DD`. The entry is live through that day
   (UTC), and the expiry may be at most 90 days after the day the gate
   runs.
3. The tracking issue: `#N`, `owner/repo#N` or a GitHub issue URL.
4. The reason: the rest of the line.

Lines starting with `#` and blank lines are ignored, so the longer
justification and the removal condition go in a comment above the entry,
as in `.trivyignore`. A repository with no file has no exceptions.

The gate drops every advisory a live entry names, at any severity, and
fails on any other advisory at high or critical. It prints each
exception it applied, with its expiry, tracking issue and reason, so an
acknowledged risk stays in the log. These fail the stage, each named by
its line:

- an expired entry;
- a malformed entry: a missing field, an expiry that is not a real
  `exp:YYYY-MM-DD` date, a bad tracking issue, or an ID that is not a
  GHSA ID;
- an expiry more than 90 days ahead;
- a second entry for the same advisory.

An entry that matches no advisory in the report is reported as a
warning, so a stale one gets removed. A report the gate cannot read,
an npm error report, and an npm exit status that disagrees with the
report also fail the stage. When an exception is allowed, and for how
long, is in the TypeScript standards'
[Audit exceptions](../standards/development/typescript/overview.md#audit-exceptions).

### TypeScript license exceptions

After the npm audit, the TypeScript audit stage runs
[`vrg-npm-license-gate`](../reference/cli-tools-overview.md#vrg-npm-license-gate),
whatever the audit's result. It reads every package in the committed
`package-lock.json`, dev dependencies included, and judges the `license`
field npm records for each as an SPDX license expression against the
TypeScript allowlist (`_TYPESCRIPT_LICENSES_ALLOWLIST` in
`lib/languages.py`):

- `OR` is allowed when any branch is, and `AND` only when every branch
  is. `AND` binds tighter than `OR`.
- IDs match without regard to case. The operators `AND`, `OR` and `WITH`
  are upper case only, so `mit or Apache-2.0` does not parse.
- A `WITH` term is allowed only when the allowlist names the whole term,
  and an ID with `+` only when an entry is spelled with `+`.
- The parse checks syntax only. A well-formed ID the allowlist does not
  name, such as `UNLICENSED`, is disallowed. A string that is not an
  expression, such as `SEE LICENSE IN LICENSE`, and a legacy object or
  array value are unparseable.

A package passes when its expression is allowed. One whose license is
disallowed, unparseable or missing fails, unless a live entry of the
repository's `.npm-license-exceptions` covers it:

```text
# The vendor SDK ships under its own terms, reviewed in owner/repo#45.
vendor-sdk "SEE LICENSE IN LICENSE" exp:2027-06-30 owner/repo#45 vendor terms reviewed; no SPDX ID
legacy-pkg "{\"type\":\"MIT\"}" exp:2027-06-30 owner/repo#46 MIT, in the legacy object form
bare-pkg - exp:2027-06-30 owner/repo#47 MIT per its README; package.json records no license
```

The fields, separated by spaces, are:

1. The package name, as npm locks it (`@scope/name` for a scoped one).
2. The license value: the lockfile's `license` string exactly as
   recorded, as a JSON string literal. A non-string value is its compact
   JSON with sorted keys, also quoted. A bare `-` stands for a package
   with no `license` field, so it never matches a package that records
   the string `"-"`.
3. The expiry, `exp:YYYY-MM-DD`. The entry is live through that day
   (UTC), and the expiry may be at most 365 days after the day the gate
   runs.
4. The tracking issue: `#N`, `owner/repo#N` or a GitHub issue URL.
5. The reason: the rest of the line.

Lines starting with `#` and blank lines are ignored. An entry covers a
locked package only when the name matches and the recorded value equals
the entry's value exactly. It covers every locked version whose license
is unchanged, so a version move alone needs no new review; a version
whose license differs is not covered and fails. A package may have one
entry per excused value.

The gate writes `licenses.json` whenever it can read the lockfile, with
one object per package: `name`, `version`, `license` (the value an
exception matches, `null` when absent), `license_canonical` (the parsed
expression with each ID in the allowlist's spelling, `null` when it does
not parse), `dev`, `verdict` (`allowed`, `excepted` or `failing`) and,
when excepted, `exception` (`tracking` and `expires`). It prints each
exception it applied. These fail the stage:

- a package that fails with no live exception, named with its version,
  its license value and why, followed by the two fixes:
  `.npm-license-exceptions` and the allowlist;
- an expired entry, a malformed one (a missing field, a value that is not
  a JSON string literal or `-`, an expiry that is not a real date, a bad
  tracking issue), an expiry more than 365 days ahead, or a second entry
  for the same package and value, each named by its line. The report is
  still written, judged against no exceptions, so it shows each
  package's real standing;
- a missing, unreadable or pre-v2 lockfile, or an entry with no
  `version`, naming the file and the fix (`npm install
  --package-lock-only` with a current npm). No report is written.

An entry that matches no package, or only packages that pass without it,
is reported as a warning, so a stale one gets removed. When an exception
is allowed is in the TypeScript standards'
[License gate](../standards/development/typescript/overview.md#license-gate).

### Semgrep scan

After the language checks, `vrg-validate` runs the scan of PR CI's
`security / semgrep` gate, so a finding fails locally before the PR
is opened. `--check semgrep` runs only this stage. It resolves the
rulesets the CI job does: the language's registry ruleset (see
[Shared security workflow](ci-architecture.md#shared-security-workflow)), `p/dockerfile`
when the repository has a `Dockerfile*` anywhere, and `p/github-actions`
when `.github/workflows/` holds a `*.yml` or `*.yaml`. The files it looks at are the tracked and
untracked ones that `.gitignore` does not exclude. The
fleet-excluded rules stay excluded, and a finding with an in-source
`nosemgrep` suppression is listed but does not fail the stage, as in
CI.

Semgrep downloads the rulesets from its registry, so the stage
needs network access, like the audit stage. Its usage metrics are
off (`--metrics off`). The SARIF goes to a temporary directory, never
the working tree. A scan that errors or writes no SARIF fails the
stage. A repository with no ruleset to run (no language ruleset, no
Dockerfile and no workflow) records the stage as a warning (⚠). For
this repository the scan takes about 15 seconds.

### Trivy scan

After the semgrep scan, `vrg-validate` runs the vulnerability scan of
PR CI's `security / trivy` gate, so a CRITICAL or HIGH vulnerability
in a dependency fails locally before the PR is opened. `--check trivy`
runs only this stage. It runs the commands of vergil-actions'
`actions/shared/security/trivy/scan.sh` with the gate's inputs:
`trivy fs --scanners vuln --severity CRITICAL,HIGH` writes the JSON
report (skipping pip's vendored `bom.cdx.json`), `trivy convert`
prints the findings table, and `trivy convert --exit-code 1` writes
the SARIF report and fails on a finding. As in CI, Trivy reads the
repository's `.trivyignore` and `trivy.yaml` from the directory it
scans. The scan runs on a temporary copy of the tracked and untracked
files that `.gitignore` does not exclude, which stands in for CI's
fresh checkout: an ignored `.venv`, `node_modules`, `target` or
`build` directory cannot add a finding CI would not report. The
reports go to the same temporary directory, never the working tree.

The stage needs network access to download Trivy's vulnerability
database. The database is cached between runs, never in the working
tree: `vrg-container-run` bind-mounts the per-user
`~/.cache/vergil/trivy` directory for it (see
[Container Config](../reference/container-config.md#variables-vrg-container-run-always-sets)).
`vrg-container-run` points `VRG_TRIVY_CACHE_DIR` at the mount; in
a container started without it, the cache is `vergil/trivy` under
`$XDG_CACHE_HOME` or `~/.cache`, which lasts only as long as the
container. A cache directory inside the working tree fails the stage. Runs that share the cache take turns, so parallel validations
never download into it at once. A scan that writes no report, such as
one whose database download failed, is retried twice, after 15 and 30
seconds, as in CI, and then fails the stage as a scan error, never as
a pass. With the database cached, the scan of this repository takes
about a second.

### Docs build

After the Trivy scan, `vrg-validate` runs the strict mkdocs build of
PR CI's `docs / docs` gate (`ci-docs.yml`), so a broken internal link
or a nav entry for a missing page fails locally before the PR is
opened. `--check docs` runs only this stage. A repository with no
`docs/site/mkdocs.yml` has no docs build: the stage prints a notice and
passes, as the CI job does.

The stage first stages the sources as CI's docs job does: it copies
`CHANGELOG.md` and the release notes under `releases/` into
`docs/site/docs/`, and patches the release versions into the nav. The
nav patch goes to `docs/site/mkdocs.staged.yml`, a copy of the config,
never the tracked `mkdocs.yml`, as `vrg-container-docs` does. Every
path it writes must be gitignored (the managed `.gitignore` covers
them); if one is not, the stage fails before writing anything.
Staging is offline: CI also adds a CI-evidence download link to each
release page, an external link a strict build does not check, so the
stage leaves it out and needs no `gh` authentication.

It then runs `mkdocs build --strict` on the staged config, with
`NO_MKDOCS_2_WARNING=1` as in CI. A Python repository runs it as
`uv run --frozen mkdocs`, as CI runs `uv run mkdocs`, so a `mkdocs`
in the project's environment is used when there is one; `--frozen`
keeps `uv.lock` unchanged. Any other repository, and a Python one
with no `mkdocs` in its environment, uses the dev image's
mkdocs-material. The site is built in a temporary directory, never the
working tree.

After a successful build, the stage runs the
[docs navigation check](../reference/cli-tools-overview.md#vrg-docs-nav-check)
on the site that build produced, while the temporary directory still
exists. It judges four rules of the
[navigation standard](https://vergil-project.github.io/docs/management/navigation-standard/):
every page is reachable from the home page, the home page links to every
top-level section, the tab row has at most 7 entries, and a member site
links to its org's hub in the header. The check needs no network. Its
findings are warnings, and the stage still passes, in an org the lists
do not mark enforcing, which includes any org they do not list; in an
enforcing org any finding fails the stage. A failed build skips the
check, since the build already failed the stage. A check that cannot run
fails the stage in either mode.

### Custom validator

Last, `vrg-validate` runs the repository's custom validator, when it has
one: `scripts/bin/validate-custom` or a `vrg-validate-custom` on `PATH`.
`--check custom` runs only that stage, after the language's install
stage so the validator sees the dev dependencies. With no custom
validator it prints `custom: no custom validator (scripts/bin/validate-custom
or vrg-validate-custom) — nothing to run` and exits 0. A validator that
is present but not an executable regular file fails the stage.
`--check custom --all-versions` is a usage error.

PR CI runs the same stage once per run, as `quality / custom`, on the
primary-version image that `quality / common` uses. Its transcript is
`quality-custom.log` in the `ci-evidence-quality` artifact, and the
`quality / evidence` gate needs the job, so a failed or skipped custom
stage fails that gate. `quality / custom` is not a required check of its
own, but every repository requires `quality / evidence` (see
[CI gates](ci-architecture.md#ci-gates)), so a failing custom validator
blocks the merge whatever the repository's language. A repository's
custom validator therefore runs both locally and in PR CI.

### All versions (Python)

`vrg-validate --all-versions` adds one `test (python X.Y)` stage per
resolved CI version after the test stage, so the
`--cov-branch --cov-fail-under=100` gate runs on every interpreter PR-CI
tests, not only the dev container's. Combine it with `--check test` to
run only the tests. Each stage has `uv` install the version as a managed
interpreter and sync the `dev` group into its own environment under the
container's temp directory, so the project `.venv` is untouched. The
container interpreter's own version is skipped: the plain test stage
already covers it. Its coverage and JUnit reports go beside that
environment, so the workspace's `coverage.xml` and `junit.xml` stay the
container interpreter's.

It needs network access to download the interpreters, and it costs one
extra suite run per extra version: on a Lima VM a full
`vrg-container-run -- vrg-validate --all-versions` for this repo's four
versions takes about 1.5 minutes, against about 20 seconds without it.
The default `vrg-validate` is unchanged. Other languages are refused: their
toolchains are not uv-managed, and their PR-CI matrix stays CI-only.

## Exit Codes

Every tool above exits 0 on success and non-zero when a check fails.
The repo-profile check distinguishes the two failure cases:

| Code | Meaning |
| ---- | ------- |
| 0 | `vergil.toml` and `README.md` are valid |
| 1 | `vergil.toml` is invalid, or `README.md` breaks the structural conventions |
| 2 | `vergil.toml` not found |
