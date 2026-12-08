# CI Architecture

This guide explains the continuous integration model used by every
Vergil-managed repository, and how a repository gets it.

## Table of Contents

- [Overview](#overview)
- [Tier 1: Local pre-commit](#tier-1-local-pre-commit)
- [Tier 2: PR CI](#tier-2-pr-ci)
- [Architecture](#architecture)
- [Implementation guide](#implementation-guide)
- [CI gates](#ci-gates)
- [Dev container images](#dev-container-images)

## Overview

Testing is split into two tiers with increasing scope, cost, and feedback
latency:

| Tier | Trigger | Time | Security |
| ---- | ------- | ---- | -------- |
| 1 | Manual (before commit) | Seconds to minutes | No |
| 2 | Pull request | Minutes | Yes |

- **Tier 1**: Single version, full local validation, dockerized
- **Tier 2**: Full version matrix, all checks, security uploads

The goal is fast local feedback for the developer and comprehensive gated
checks on the PR itself. Tier 1 is a discipline, not a gate: `vrg-commit`
checks the branch and commit context but does not run validation, so run
Tier 1 yourself before each commit. If you do, the PR should already be
green when it opens.

!!! note "Historical: three-tier CI"
    Earlier versions of this guide documented a third tier — push-CI — as
    a thin `workflow_call` wrapper that ran a subset of checks on every
    push to a feature branch. That tier was removed once `vrg-validate`
    matched the checks push-CI ran; the push-CI workflow added no coverage
    that PR-CI didn't already provide and created a concurrency-group
    deadlock with `ci.yml`. Integration-test coverage at push-time was
    deliberately dropped and is tracked separately as future work on local
    integration testing. See vergil-project/vergil-actions#176 for the
    parity audit and removal rationale. Since epic
    [vergil-project/.github#488](https://github.com/vergil-project/.github/issues/488)
    the repository's custom validator also runs in PR CI (as
    `quality / custom`), so every Tier 1 stage now has a PR-CI job. The
    "parity with PR-CI" framing is
    precise only for the single-interpreter checks Tier 1 runs — see the
    coverage-parity caveat under [Tier 2: PR CI](#tier-2-pr-ci) below for
    the one deliberate gap.

## Tier 1: Local pre-commit

Run in a dev container on the developer's machine. Docker is the only
host prerequisite.

```bash
vrg-container-run -- vrg-validate
```

This is the single Tier 1 command. `vrg-container-run` starts one
container and runs `vrg-validate` inside it, with the repository
bind-mounted. The image is
`ghcr.io/vergil-project/<prefix>-<language>:<version>`: the prefix is
`prod` unless you pass `--prefix dev`, the language comes from
`[project].primary-language`, and the version is the resolver's
primary version: `[ci].primary-version` when it is set, otherwise the
newest resolved version (see [Version resolution](#version-resolution)).
C++ and TypeScript carry a family in the image
name instead (see [Dev container images](#dev-container-images)), and a
repository with no language uses the base image. On top of that image,
`vrg-container-run` builds a per-branch cached image with
vergil-tooling installed. Set `DOCKER_DEV_IMAGE` to use a different
image.

Every ref is `uv tool install` from git on the image's uv-managed
Python 3.15, the one the base image publishes in `VERGIL_CORE_PYTHON_DIR`,
with interpreter downloads off. For a release version, the cached image
installs that release's commit, constrained by the commit's own `uv.lock`,
and a `vX.Y` line resolves first to the release its rolling tag names, so a
release promoted to the line rebuilds the cached image (see
[How the cache tracks vergil-tooling releases](../reference/cli-tools-overview.md#how-the-cache-tracks-vergil-tooling-releases)).
A branch or other dev ref installs from git unconstrained. The `vrg-*`
entry points land in `/usr/local/bin`, and the build checks that
`vrg-whoami` resolves there and runs. The build log names the release
tag and commit it installed (for a dev ref, the ref).

`vrg-validate` first runs the common checks: the
[repo-profile](../reference/lint/repo-profile.md) check, markdownlint,
shellcheck, yamllint, hadolint, actionlint, and ansible-lint when the
repository has Ansible content. It then runs the language's lint,
typecheck, build, test and audit commands, the semgrep scan of the
`security / semgrep` gate, the Trivy vulnerability scan of the
`security / trivy` gate, the strict mkdocs build of the
`docs / docs` gate when the repository has `docs/site/mkdocs.yml`,
and last the repository's custom validator when it has one. The build
stage runs the language's release build command, for a language that
turns it on (Rust, TypeScript and Python); `vrg-ci-resolve`'s `build-enabled` field says
whether it does. To run one stage, pass `--check common`, `lint`,
`typecheck`, `build`, `test`, `audit`, `semgrep`, `trivy`, `docs` or
`custom`. The
[Validation Matrix](validation-matrix.md) lists every check and where
it runs.

A repository can change the in-container command with
`[validation].container-command` in `vergil.toml`. vergil-tooling
uses this to run its own unreleased code (`uv run vrg-validate`).

!!! note "Python tests run in parallel by default"
    For Python repos the validation gate's test stage runs in parallel via
    pytest-xdist's work-stealing scheduler — the shared command appends
    `-n <workers> --dist worksteal` to the coverage-gate argv when
    pytest-xdist is installed in the project's test environment. This is
    the fleet-wide default and materially cuts test-stage wall-clock —
    roughly 3.2× on this repo's own suite (epic
    [vergil-project/.github#333](https://github.com/vergil-project/.github/issues/333)).
    The worker count defaults to `auto` and is tunable per validation
    context (`ci`, `local-vm`, …) with `[test].workers` and
    `[test.<context>]`. A repo with an order-dependent suite opts out with
    `[test].parallel = false` in its `vergil.toml`; see
    [Test Config (`[test]`)](../reference/test-config.md) for the knobs and
    how the flag is computed. Parallelism changes only *how fast* the suite
    runs — the `--cov-branch --cov-fail-under=100` gate is present in every
    computed command, serial or parallel, and measures the identical set.

Two adjacent levers were evaluated for this epic and **dropped**: the
`sys.monitoring` coverage backend (`COVERAGE_CORE=sysmon`) is inert under
`--cov-branch` — coverage.py silently falls back to the C tracer — and
`--import-mode=importlib` gave no measured speedup and was not fleet-safe.
Neither ships; parallelism is the one universal win. See
[`epics/333-python-test-perf/evidence/baseline.md`](https://github.com/vergil-project/vergil-tooling/blob/develop/epics/333-python-test-perf/evidence/baseline.md)
for the measured evidence.

## Tier 2: PR CI

Triggers on `pull_request` events. Runs the full validation suite.

**What runs** (each item is one job in `ci.yml`, calling one
`vergil-actions` reusable workflow):

- `audit` (`ci-audit.yml`): dependency audit across the full version
  matrix, for languages that have an audit command
- `quality` (`ci-quality.yml`): the common checks once (`vrg-validate
  --check common`), the repository's custom validator once
  (`vrg-validate --check custom`, as `quality / custom`), then lint and
  typecheck across the full version matrix, and, for a language that turns
  it on (Rust, TypeScript and Python), the release build once on the primary
  version (`vrg-validate --check build`, as `quality / build / <version>`).
  The custom job's transcript is `quality-custom.log`, and
  `quality / evidence` needs the job, so a failing custom validator fails
  that gate
- `security` (`ci-security.yml`): CodeQL, Trivy and Semgrep
- `test` (`ci-test.yml`): the language's test command across the full
  version matrix
- `version` (`ci-version-bump.yml`): fails when the PR's version equals
  the version on `main`. It is a no-op before the first release, and it
  passes when `[project].release-model` is `none`
- `docs` (`ci-docs.yml`): builds the docs site, only in repos with
  `[publish].docs` enabled
- `package`: binary package build and install-test (`ci-package.yml`, only in repos
  whose `vergil.toml` has `[package]`). Feature PRs run the **reduced**
  tier: every build cell, but one install-test cell per format (the oldest
  selected release, amd64 first). Release PRs (`release/*` into `main`)
  and non-PR events run the **full** matrix. See
  [Tiers: full and reduced](../reference/package-config.md#tiers-full-and-reduced).

The workflow file is `.github/workflows/ci.yml`. It runs on
`pull_request` and is also exposed through `workflow_call` (see
[Thin-caller pattern](#thin-caller-pattern)).

!!! warning "Local validate is not full coverage parity"
    Tier 1 runs one dev container on a single Python interpreter (currently
    3.15, the newest window version), so its `--cov-fail-under=100` gate proves 100% coverage on that
    one interpreter only. PR-CI re-runs the test-and-coverage gate
    **independently in a separate container per resolved matrix version**
    (a `library` tests the whole version window; this repo is a `tooling`
    repo with no `[ci].versions` pin, so it resolves as an app and tests
    only 3.15 today). Because
    branch coverage (`--cov-branch`) can
    legitimately differ across CPython versions — a branch reachable on one
    version may be dead on another, or a version-guarded code path may only
    execute on some interpreters — code that measures 100% locally can still
    fall below 100% on another version's leg and fail CI. The default
    local validate covers a single interpreter, trading the matrix away for
    speed. For Python, `vrg-container-run -- vrg-validate --all-versions`
    closes the gap on demand: inside the same one container it runs the
    gate on every resolved version, each on a uv-managed interpreter (see
    [All versions](validation-matrix.md#all-versions-python)). For other
    languages the multi-version matrix stays a **PR-CI-only** gate.

## Architecture

### Thin-caller pattern

A consuming repo's `ci.yml` is a **thin caller**: each job simply `uses:` a
`vergil-actions` reusable workflow (`ci-audit`, `ci-quality`, `ci-security`,
`ci-test`, `ci-version-bump`, `ci-docs`, `ci-package`) pinned to the repo's
vergil series tag (for example `@v2.1`; `vrg-github-repo-init` uses the
`vX.Y` series of the installed vergil-tooling). Apart from the scope
inputs below, it passes only `language:` and `container-suffix:`, and
`ci-docs` and `ci-package` take no inputs. It does **not** pass a version matrix
or a container tag — the reusable workflows run `vrg-ci-resolve` against the
repo's `vergil.toml` at run time and take both the matrix and the
primary-version container from it (epics
[vergil-project/.github#338](https://github.com/vergil-project/.github/issues/338)
and [vergil-project/.github#407](https://github.com/vergil-project/.github/issues/407)).
A window change or a `[ci].versions` change therefore takes effect with no
edit to `ci.yml`.

`ci.yml` also declares `workflow_call` with one boolean input,
`run-security`, defaulting to `true`. On a `pull_request` run the input
is empty, so the generated `ci.yml` compares it with `!= 'false'` and it
stays on. `run-security` is forwarded to `ci-security.yml`. The security
job passes no `container-suffix:`, because `ci-security.yml` ignores it.
The generated `ci.yml` no longer declares or forwards `run-release`: the
version gate in `ci-version-bump.yml` follows `[project].release-model`
instead.

### Shared security workflow

The security scanners live in the reusable workflow
`vergil-project/vergil-actions/.github/workflows/ci-security.yml`. It
runs three scanner jobs and one aggregate. Because the caller's job is
named `security`, the checks report as:

- `security / codeql`
- `security / trivy`
- `security / semgrep`
- `security / evidence`

vergil-tooling's own `ci.yml` calls it like this:

```yaml
security:
  uses: vergil-project/vergil-actions/.github/workflows/ci-security.yml@v2.1
  permissions:
    contents: read
    security-events: write
  with:
    language: python
    run-security: ${{ inputs.run-security != 'false' }}
    container-suffix: python
```

CodeQL is skipped when `run-codeql` is `false` (set for languages
CodeQL does not support; `vrg-github-repo-init` reads the same language
set as the [CI gates](#ci-gates) ruleset, so a repo is never required to
report a CodeQL check its CI skips).
`container-suffix` is a deprecated no-op here, and the old
standards-compliance job is gone: PR issue linkage is now checked by
`vrg-submit-pr` when it builds the PR body.

!!! tip "Semgrep rulesets"
    `vrg-semgrep-scan` maps the language to a registry ruleset:
    `python`, `rust` and `typescript` map to `p/<language>`, `go`
    maps to `p/golang`, and `cpp` maps to `p/c`. It adds `p/dockerfile`
    when the repository has Dockerfiles and `p/github-actions` when it
    has workflows. This mapping in `vrg-semgrep-scan` is the only one:
    CI's semgrep job and the local `vrg-validate` semgrep stage both use
    it. A ruleset passed again through `--extra-config` is scanned once.
    `p/c` covers `.c` files only: the community registry has no C++
    rules, so C++ static analysis comes from the quality stage.

#### Fleet-excluded semgrep rules

The semgrep scanner (`vrg-semgrep-scan`, backed by
`src/vergil_tooling/lib/semgrep.py`) always excludes a small set of
fleet-default rules — `DEFAULT_EXCLUDED_RULES` — via semgrep's
`--exclude-rule`. Callers can add further exclusions with the repeatable
`--exclude-rule <RULE_ID>` flag; those are added **on top of** the fleet
defaults, never in place of them.

The one fleet default today is
`github-actions-mutable-action-tag`, which flags every `uses: …@vN`
action reference. It is exempted fleet-wide pending backlog
[vergil-project/.github#194](https://github.com/vergil-project/.github/issues/194)
(pin third-party action SHAs once pin-advancement tooling exists). Our
own `vergil-project/vergil-actions@v2.1` references are a **permanent**
exception — they are our release line, not a mutable third-party tag.
Every other semgrep rule stays enforced.

#### Suppressing a reviewed finding in source

The SARIF gate (`vrg-validate`'s use of `evaluate_findings`, and the
`vrg-semgrep-scan` wrapper, both backed by `src/vergil_tooling/lib/sarif.py`)
honors SARIF result **suppressions**. A result does **not** fail the gate
when its `suppressions` array holds an entry with:

- `kind` of `inSource` (an in-code comment) or `external` (an out-of-band
  record), **and**
- `status` absent or `accepted`.

Every other case fails closed and still counts against the gate: a
`status` of `underReview` or `rejected`, an unknown or missing `kind`, or an
empty or malformed `suppressions` array.

Suppressed findings are **reported, not hidden**. They are listed in a
separate "suppressed finding(s)" table in the job summary (rule, level,
file, line, suppression kind, and justification). The scan wrappers also
emit a `suppressed_count` step output next to `finding_count`.

GitHub code scanning does not apply the same rule: it raises an alert for
every SARIF result, suppressed or not. So the SARIF that is **uploaded to
code scanning** omits accepted-suppressed results, while the **CI-evidence
bundle keeps the full, unfiltered SARIF**. The filtered copy comes from
`vrg-sarif-filter`:

```bash
vrg-sarif-filter INPUT OUTPUT
```

It drops every result whose suppression is in effect by exactly the rule
above (the same `effective_suppression()` logic as the gate), from every run
and at any severity. Everything else is kept: the tool, rules, invocations,
and every unsuppressed or fail-closed result. It prints
`vrg-sarif-filter: removed N suppressed result(s) from INPUT -> OUTPUT`.
`INPUT` and `OUTPUT` may be the same path, because the output is written
atomically. Unreadable or invalid SARIF (bad JSON, or no `runs` list) is a
hard error with exit code 1.

For semgrep, write the suppression as a `nosemgrep` comment that names the
**exact rule ID**, and put the justification and a tracking reference in the
same comment, after the rule ID:

```python
subprocess.call(CMD, shell=True)  # nosemgrep: python.lang.security.audit.subprocess-shell-true.subprocess-shell-true -- fixed command string, no user input; see #456
```

Semgrep also accepts the comment on the line **above** the finding:

```python
# nosemgrep: python.lang.security.audit.subprocess-shell-true.subprocess-shell-true -- fixed command string, no user input; see #456
subprocess.call(CMD, shell=True)
```

Semgrep emits both forms in SARIF as `"suppressions": [{"kind": "inSource"}]`.
It does **not** carry the comment text into SARIF, so the summary's
justification column stays empty for semgrep. The justification lives in the
code, where review sees it. Rules for writing a suppression:

- **Always name the rule ID.** A bare `# nosemgrep` silences every rule on
  the line, including ones nobody reviewed.
- **Always give a reason and a tracking issue.** An unexplained suppression
  is not a reviewed exception.
- **Treat suppressions as reviewable code.** A suppression is visible in the
  diff and in the scan summary, so reviewers can challenge it like any other
  change.

Other analyzers are honored as long as their SARIF carries a `suppressions`
entry. Trivy's `.trivyignore` works differently: it drops the finding before
SARIF is written, so ignored findings never appear in the summary at all.
The TypeScript audit's `.npm-audit-exceptions` follows the same rules for
an npm advisory with no fix: each entry names the advisory, an expiry, a
tracking issue and a reason, and the audit log lists every exception it
applied (see
[TypeScript audit exceptions](validation-matrix.md#typescript-audit-exceptions)).

### CD and ops: reusable-workflow secrets

Every secret a workflow reads that can write or act, the org automation
App's `APP_CLIENT_ID` and `APP_PRIVATE_KEY` first, lives only in each
repo's `automation` environment
([epic vergil-project/.github#1384](https://github.com/vergil-project/.github/issues/1384);
see [the automation environment](../reference/config-audit.md#github-checks-the-automation-environment)).
The probe in
[vergil-project/packages#6](https://github.com/vergil-project/packages/issues/6)
found that an explicit secrets map left a cross-repo callee an empty
value for an environment secret. A later probe supersedes it: on
2026-11-24, run 45390389192 of `logical-minds-foundry/mq-gateway-replay-lab`
was green with the org-level App keys hidden from that repo, so App keys
passed by name do reach a reusable workflow in another organization from
the caller's `automation` environment. In a `vergil-project` repo the
callers of the vergil-actions workflows that read those secrets pass
`secrets: inherit`; in a repo of any other organization they pass the
keys by name (below). Every other caller passes an explicit,
least-privilege secrets map. This narrows the least-privilege rule of
epic [vergil-project/.github#189](https://github.com/vergil-project/.github/issues/189)
on purpose, and only for these callers: the over-sharing is small once
no org- or repo-level secret can write or act.

The allowed workflows are `INHERIT_ALLOWED` in
`src/vergil_tooling/lib/secrets_inherit.py`:

| Workflow | Reads |
| -------- | ----- |
| `cd-release.yml` | The App keys (release tags, package-index dispatch), the publisher's token (`CARGO_REGISTRY_TOKEN`), and a `[package]` repo's `package-signing` environment |
| `cd-docs.yml`, `cd-docs-refresh.yml` | The App keys, to report a docs failure |
| `publish-index.yml` | The App keys and the `index-signing` environment |
| `ops-github-config.yml`, `ops-upstream-refresh.yml` | The App keys |
| `ops-epic-rollup.yml`, `ops-epic-sweep.yml` | The App keys |
| `ops-agent-audit.yml` | The App keys |
| `ops-docs-coverage.yml` | The App keys |

Each must be called from `vergil-project/vergil-actions` (at any ref), or
as a local `./.github/workflows/` path, the way vergil-actions calls its
own; a workflow of the same name in any other repository is refused.
`vrg-validate`'s common `secrets-inherit` check refuses `secrets: inherit`
on any other `uses:` (see
[the common checks](validation-matrix.md#common-checks)). It replaces
semgrep's registry `secrets-inherit` rule, which is excluded fleet-wide
(`DEFAULT_EXCLUDED_RULES` in `src/vergil_tooling/lib/semgrep.py`), so
there is one definition of the rule and an allowed caller needs no
`nosemgrep`.

The workflows `vrg-github-repo-init` generates follow it. In a
`vergil-project` repo, the `cd.yml` `docs` and `release` jobs, the
`ops.yml` `github-config` job and the `epic-rollup.yml` caller all pass
`secrets: inherit`, whatever the language and whether or not the repo
has `[package]`. GitHub passes `inherit` only to a reusable workflow in
the caller's own organization or enterprise
([Reuse workflows](https://docs.github.com/en/actions/how-tos/reuse-automations/reuse-workflows)),
so in a repo of any other organization the same jobs pass the App keys
by name instead, as `APP_CLIENT_ID: ${{ secrets.APP_CLIENT_ID }}` and
`APP_PRIVATE_KEY: ${{ secrets.APP_PRIVATE_KEY }}`, and a rust repo's
`release` job adds `CARGO_REGISTRY_TOKEN` the same way
([vergil-project/vergil-tooling#5108](https://github.com/vergil-project/vergil-tooling/issues/5108)).
Those jobs pass no other secret, so outside `vergil-project` the
`release` job does not carry a `[package]` repo's `package-signing`
secrets. The `vergil-project` callers supersede the explicit App-key maps of
[vergil-project/vergil-tooling#4747](https://github.com/vergil-project/vergil-tooling/issues/4747)
and epic
[vergil-project/.github#1494](https://github.com/vergil-project/.github/issues/1494).
See the [CD section of the package config reference](../reference/package-config.md#cd)
for a `[package]` repo's caller.

### Version resolution

The matrix is **not** embedded in the workflow or passed as an input. The
supported versions of each language live in one place: the version manifest in
[vergil-containers](https://github.com/vergil-project/vergil-containers), which
publishes them as `docker/versions/window.json` at every Vergil ref (the
*version window*). The lifecycle job in vergil-containers adds versions to the
window and drops them from it as they enter and leave support (it is turned off
until [vergil-project/.github#1128](https://github.com/vergil-project/.github/issues/1128)
restores it; see
[The lifecycle job](../standards/development/runtime-version-support-policy.md#the-lifecycle-job));
consuming repos do not edit anything when the window moves.

One resolver (`src/vergil_tooling/lib/versions/resolve.py`) turns a repo's
`vergil.toml` and the window into the versions it builds. It reads the window at
the repo's `[dependencies].vergil` ref (for example `v2.1`), so a window change
reaches the repo without a tooling release. The dev container, `vrg-validate`,
the required-check computation and the CI setup step (through
[`vrg-ci-resolve`](../reference/cli-tools-overview.md)) all call it. The rules:

- `[project].repository-type = "library"` resolves as a **library** and builds
  every window version. Every other type resolves as an **app** and builds one
  version, the newest in the window.
- `[ci].versions` is an optional pin. Every pinned version must be in the
  window, and an app pin must name exactly one version; either violation is an
  error. A pin is an exception: only a language whose window has more than one
  family must pin, since there is no single default. Today that is C++, whose
  versions carry a compiler family (`clang-20`, `gcc-14`). A family prefix alone
  does not need a pin, so an unpinned TypeScript repo follows the window
  (`node-26`, `node-24`, `node-22`) as Python and Rust do.
- The **primary version** is `[ci].primary-version` when it is set (it must name
  a resolved version), otherwise the newest resolved version.

Each matrixed reusable workflow (`ci-audit`, `ci-quality`, `ci-test`) fans out
over the resolved versions. Single-container jobs (`ci-security`,
`ci-version-bump`, `ci-docs`) run on the primary version. Nothing is
hand-maintained in `ci.yml`, so the matrix cannot drift from the window.
Set `VRG_VERSION_WINDOW=<path>` to resolve against a local `window.json` for
deliberate offline work; a window that cannot be fetched is an error, never a
silent default.

## Implementation guide

A repository does not write its CI by hand. `vrg-github-repo-init`
generates it, for a new repository or for an existing one with
`--adopt`:

- **`ci.yml`** is rendered as the thin caller described above. Its jobs
  follow the language: `audit` only when the language has an audit
  command, `test` only when it has a test command or
  `[ci].integration-tests` is on, `docs` only when `[publish].docs` is
  on, `version` only when `[project].release-model` is not `none`, and
  `package` only when `vergil.toml` has `[package]`.
- **The CI-gates rulesets**, `CI gates (develop)` and `CI gates (main)`,
  are applied to `develop` and `main` with the required checks listed in
  [CI gates](#ci-gates). Only `main`'s requires a branch to be up to
  date before it merges. A `docs-single-branch` repo gets `develop`'s
  only. Before they are applied, the tool checks that the generated
  `ci.yml` produces every required check and fails if it does not.
  `vrg-github-repo-config` runs the same check against the committed
  `ci.yml` before it writes the rulesets. `[ci].integration-tests = true` always fails it, since no
  reusable workflow runs an integration job yet
  ([#2721](https://github.com/vergil-project/vergil-tooling/issues/2721)):
  the error names the setting as the cause, and `vrg-github-repo-init`
  refuses the setting earlier, before it pushes anything.

After that, `vrg-github-repo-config` keeps the repository in line:
`audit` reports drift, `diff` shows the GitHub side's, and `update`,
run nightly by `ops.yml`, reconciles the GitHub side, including the
ruleset, and fixes the managed files through one sync PR (`apply`, which
reconciles only the GitHub side, is deprecated). `vrg-container-run -- vrg-validate`
is the local command. Nothing else needs to be added to the repository.

## CI gates

The CI-gates rulesets, `CI gates (develop)` and `CI gates (main)`, both
require these checks. The list is computed from
`vergil.toml`:

| Check | Required when |
| ----- | ------------- |
| `quality / evidence` | Always |
| `security / trivy`, `security / semgrep` | Always |
| `docs / docs` | `[publish].docs` is on |
| `audit / evidence` | The language has an audit command |
| `test / evidence` | The language has a unit test command |
| `version / version-bump` | `[project].release-model` is not `none` |
| `package / evidence` | `vergil.toml` has `[package]` |
| `images / evidence` | `[ci].images` is on |
| `security / codeql`, `CodeQL` | CodeQL supports the language (`python`, `go`, `rust`, `cpp` or `typescript`) |
| `Trivy` | Always |
| `test / integration / <version>` | `[ci].integration-tests` is on (one per resolved version). No CI job produces it yet, so the setting is refused (#2721) |

The bare `CodeQL` and `Trivy` checks come from GitHub
code scanning (GitHub Advanced Security), not from a workflow job. Every
repository is public, so code scanning is always available and those
checks are always required. The bare `Semgrep OSS` check is not required:
Semgrep's result is gated by `security / semgrep`, and its SARIF is still
uploaded to code scanning (vergil-project/vergil-tooling#5227), because the
GHAS check can stay pending long after the scan passes.

### Every check that runs is a gate

There is no tier of checks that runs on a PR but does not block it. The
required set above is pinned by a test so it cannot drift silently.

For the matrixed kinds — audit, quality, and unit tests —
the required check is the **stable, version-agnostic `<kind> / evidence`
aggregate** each reusable workflow emits (`audit / evidence`,
`quality / evidence`, `test / evidence`), **not** the per-version legs
(`audit / dependencies / 3.12`, `quality / lint / 3.13`, …). Each `evidence`
job `needs` the whole version matrix, so a single required context covers every
version. Because the required-check *names* no longer carry a version, a matrix
change — including a *reduction* — merges through the same gate. This closes the
old deadlock, where branch protection required a per-version leg that a reduced
matrix could never produce, leaving the PR "expected, never reported" and
permanently blocked with no `--admin` escape (epic
[vergil-project/.github#338](https://github.com/vergil-project/.github/issues/338)).
`quality / evidence` also aggregates the non-matrixed `quality / common` and
`quality / custom` jobs: it needs `common`, `custom`, `lint` and `typecheck` and
fails if any of them did not succeed. That holds in every repo, whatever its
language, so `quality / evidence` is required everywhere and `quality / common`,
which still runs, is not required on its own. A failing custom validator
therefore blocks the merge even in a repo with no primary language.
`quality / evidence` also needs the `build` job, which runs only when
`vrg-ci-resolve` reports `build-enabled` (Rust, TypeScript and Python), and checks
its result against that flag: a build skipped with the flag off passes, and
a failed build, or one skipped with the flag on, fails the gate. The other
non-matrixed checks (the security scanners, the version-bump gate,
`docs / docs`) keep their fixed, version-free names. A repo whose
`vergil.toml` has a `[package]` section also requires `package / evidence`, the
one stable gate `ci-package.yml` emits over its whole target matrix; repos
without `[package]` neither call `ci-package.yml` nor require the gate.
`[ci].images = true` (default `false`) does the same for `images / evidence`.
It is set only by a repo whose `ci.yml` calls its repo-local `ci-images.yml`
as a job named `images`, which vergil-containers does to build and scan the
images a PR changes. That workflow's `evidence` job is the single aggregating
gate, and a release of such a repo harvests its `ci-evidence-images` artifact.

`vrg-github-repo-config audit` **hard-fails on required-set drift**: if a
repo's configured required checks diverge from the desired set, the audit
fails rather than reporting a warning. `vrg-release` gates on that audit,
so a repo whose required-check set has drifted cannot release until the
set is reconciled.

## Dev container images

Published to `ghcr.io/vergil-project/<prefix>-<language>:<version>` from
the [vergil-containers](https://github.com/vergil-project/vergil-containers)
repository. The `dev-` images are built from its `develop` branch and
the `prod-` images from `main`. `vrg-container-run` and the CI
workflows use `prod-` by default.

### Available images

This page does not repeat the published versions of each image. The
generated version table in the `vergil-containers`
[README](https://github.com/vergil-project/vergil-containers/blob/develop/README.md#available-images)
is the single source of truth.

Every language image is built on the vergil-containers `base` image, which
is Ubuntu 24.04. The
[OS-usage table](https://vergil-project.github.io/vergil-containers/latest/operations/os-usage/)
in the vergil-containers docs lists every place an operating system is
chosen, and why.

**`dev-python`**
:   Base: `base` (Ubuntu 24.04), with the series' pinned
    python-build-standalone build at `/opt/python/<version>` as `python3`.
    Includes git, curl, uv.

**`dev-go`**
:   Base: `base` (Ubuntu 24.04), with the series' pinned go.dev release
    at `/usr/local/go`. Includes golangci-lint,
    govulncheck, go-licenses, gocyclo.

**`dev-rust`**
:   Base: `base` (Ubuntu 24.04), with the series' pinned Rust release
    installed by a pinned `rustup-init`, and `gcc`/`libc6-dev` from Ubuntu
    as the C linker. The image pins rustup to that release
    (`RUSTUP_TOOLCHAIN`, with auto-install off), so a repo's
    `rust-toolchain.toml` cannot select or download another toolchain.
    Includes rustfmt, clippy and llvm-tools from the toolchain, and the
    validation tools cargo-nextest, cargo-deny and cargo-llvm-cov, each
    pinned to a version the daily upstream refresh moves. cargo-nextest
    and cargo-deny come from their prebuilt releases, verified against a
    per-architecture SHA-256 pinned in source; cargo-llvm-cov is built from
    crates.io with `--locked`.

**`dev-cpp-clang`**
:   Base: `base` (Ubuntu 24.04), with Clang from apt.llvm.org's noble
    packages (`llvm-toolchain-noble-<major>`). Includes clang,
    clang-tidy, clang-format, lld, llvm (`llvm-cov`), the sanitizer
    runtime, CMake, Conan 2, cppcheck, and gcovr.

**`dev-cpp-gcc`**
:   Base: `base` (Ubuntu 24.04), with `g++-<major>` from Ubuntu 24.04.
    Includes g++, gcov, CMake, Conan 2, cppcheck, and gcovr.

**`dev-ts-node`**
:   Base: `base` (Ubuntu 24.04), with the major's pinned nodejs.org
    prebuilt tarball at `/opt/node/<major>` (never built from
    source). Includes Node.js, npm and Prettier.
    TypeScript, ESLint, typescript-eslint, `@eslint/js`, Vitest and
    `@vitest/coverage-v8` are not in the image: each repository declares
    them as devDependencies, and the gates run them from its
    `node_modules/.bin` (see the
    [Tool Ownership Guideline](../standards/development/tool-ownership.md)).
    The runtime family rides the `ts-node` image
    suffix and the Node major is the tag (`node-26` → `prod-ts-node:26`);
    the newest major, `node-26`, is the primary, then `node-24` and
    `node-22` (epic
    [vergil-project/.github#284](https://github.com/vergil-project/.github/issues/284)).

C++ is the one language with a compiler-family axis: it ships **two**
image families (`dev-cpp-clang` / `dev-cpp-gcc`, and matching `prod-`
images) so TYPECHECK and TEST run per compiler and per version. The
family rides the `[ci].versions` tag prefix (`clang-20`, `gcc-14`), and
with two families there is no single default, so a C++ repo must pin
`[ci].versions`. Only a `library` can pin more than one
entry; an app builds exactly one.

### Building locally

```bash
cd ../vergil-containers
docker/build.sh
```

This builds all images. A language image needs its parent image and the
pinned toolchain build args from `docker/versions/matrix.json`, so build an
individual image family through the same entry point:

```bash
docker/build.sh python                 # builds base and its parents first
docker/build.sh --pull-parents python  # pulls the parents from GHCR instead
```

### Publishing

Images are published automatically on push to `develop` (`dev-`) or
`main` (`prod-`) in the `vergil-containers` repository: its `cd.yml`
calls the reusable `.github/workflows/cd-docker-publish.yml` workflow.

### Design principles

- **Thin images** — language runtime + package manager + git/curl
- **Project-managed dependencies** — tools come from lockfiles at
  container startup (e.g., `uv sync`, `go install`)
- **No host requirements** — Docker is the only prerequisite for
  local development

### Repo-specific system packages

The shared base images stay language-generic on purpose — a system dependency is
treated as a property of the **language**, not the repo, which is what keeps the
image cache sound. A repo that genuinely needs an Ubuntu package its language image
does not carry (for example a repo whose render/e2e tests shell out to LilyPond)
declares it once in `vergil.toml`, **without** touching the shared base image:

```toml
[container]
system-packages = ["lilypond"]
```

The full key reference — trust model, the names-only surface, cache-key
behaviour, and the fail-closed error — lives in
[Container Config Reference → `system-packages`](../reference/container-config.md#system-packages).
Two things matter for the CI/container model here:

- **Two paths, one declaration.** Locally the packages are **baked** into the
  per-branch cached dev image, so they are present for every check in that one
  image. In CI they are **installed per run** by a composite setup step
  (vergil-actions#807) on the base-image container, before the tests. The two
  paths agree on *what* is installed (the same names, from the same Ubuntu
  sources) even though they differ on *when* — baked once locally vs installed
  per run in CI.
- **Test-runtime contract.** In CI the install runs **only on the jobs that
  execute the repo's tests**, never on lint or typecheck — these binaries are
  needed at test time only. Locally the single cached image carries them for
  every check as a convenience of the one-image model, but that does **not**
  license depending on a system package during lint or typecheck. If a package
  has no install candidate for the build architecture, the build (local) and the
  CI step both **fail closed**, naming the package and the architecture — no
  silent skip.

### Repo-specific build steps

For a dependency that is **not** an apt package — a JS library a test driver
consumes at runtime, say — a repo declares a `build-command` (with optional
`build-cache-files`) instead of `system-packages`:

```toml
[container]
build-command = "npm install -g @coderline/alphatab"
build-cache-files = ["package-lock.json"]
```

The full key reference — the out-of-workspace contract, the `NODE_PATH` handling
for baked npm libraries, the trust model, and the cache-key behaviour — lives in
[Container Config Reference → `build-command`](../reference/container-config.md#build-command).
It follows the **same two-paths, one-declaration** shape as `system-packages`:

- **Two paths, one declaration.** Locally the command is **baked** into the
  per-branch cached dev image, so its artifact is present for every check in that
  one image. In CI the command is **run per job** on the test jobs — the job
  obtains it with `vrg-container-build-command --script` and runs it against the
  base-image container before the tests. The two paths agree on *what* is
  provisioned (the same command string) even though they differ on *when* — baked
  once locally vs run per test job in CI.
- **Noninteractive.** Both paths run the command after
  `export DEBIAN_FRONTEND=noninteractive TZ=Etc/UTC`, as the `system-packages` apt
  step is run, so an `apt-get install` in it cannot hang on a debconf prompt.
- **Fail-closed.** A non-zero exit from the command **fails the build** (local)
  and the CI step, rather than producing an image whose missing dependency only
  surfaces mysteriously inside a test.
