# CI Evidence Convention

This guide is the **contract** for the CI evidence archival mechanism: the
naming convention, file schemas, and bundle format that any release-publishing
repo — or any future CI gate — conforms to. It is the authoritative reference
for the `ci-evidence-<gate>` artifact, the `evidence.json` fragment, the
evidence-producing gate set, and the `manifest.json` bundle index.

For the motivation, the determinism analysis, and the full architecture, see
epic vergil-project/.github#140. This page documents the wire format only.

## Table of Contents

- [Overview](#overview)
- [Producer side: the `ci-evidence-<gate>` artifact](#producer-side-the-ci-evidence-gate-artifact)
- [The `evidence.json` fragment schema](#the-evidencejson-fragment-schema)
- [The evidence-producing gate set](#the-evidence-producing-gate-set)
- [Producer prerequisite: real report files](#producer-prerequisite-real-report-files)
- [The bundle tree](#the-bundle-tree)
- [The `manifest.json` schema (v1.0)](#the-manifestjson-schema-v10)
- [Verification: how a downstream auditor checks the bundle](#verification-how-a-downstream-auditor-checks-the-bundle)
- [Deployment lifecycle](#deployment-lifecycle)

## Overview

CI evidence archival makes each release's gate output **durable, complete, and
machine-verifiable**. At publish time the release harvests every CI gate's full
report, bundles it into a compressed, self-describing archive, cryptographically
attests the archive to the pipeline and the exact released commit, and attaches
it to the GitHub Release — where it lives permanently, independent of Actions
retention.

The evidence step is an **enforcing gate**: a release does **not** publish
without complete, attested evidence for every required gate. Incomplete or
failed evidence hard-fails the release before anything is attached (see the
[deployment lifecycle](#deployment-lifecycle)).

The mechanism has **two sides coupled only by a naming convention** — no direct
calls — which is what keeps the harvester language-agnostic and the whole
mechanism fleet-wide:

- **Producer side** (CI gates in `vergil-actions`). Each gate reusable workflow
  uploads its full report(s) as a workflow-run artifact named
  `ci-evidence-<gate>`, alongside a small `evidence.json` fragment.
- **Consumer side** (publish-time harvest in `vergil-tooling`). A single
  language-agnostic command, `vrg-ci-evidence`, downloads every
  `ci-evidence-*` artifact, validates completeness, assembles the bundle tree
  plus a `manifest.json` index with a `sha256` for each gate file, and produces
  `v{version}-ci-evidence.tar.gz`.

The **only** cross-repo coupling is the `ci-evidence-*` artifact name and the
`evidence.json` shape. Everything else is derived. Adding a future gate requires
no harvester change: it emits the convention and is picked up automatically.

!!! note "Scope boundary"
    The evidence step lives inside `cd-release`, so it applies to — and only to
    — repos that publish releases through `cd-release`. Repos that do not cut
    package releases (`vergil-project/.github`, docs-only repos) never invoke
    it. "Fleet-wide" here means "every release-publishing repo," not literally
    every repository.

## Producer side: the `ci-evidence-<gate>` artifact

Each evidence-producing gate uploads exactly one workflow-run artifact:

- **Artifact name:** `ci-evidence-<gate>` — for example `ci-evidence-security`,
  `ci-evidence-test`, `ci-evidence-audit`, `ci-evidence-quality`,
  `ci-evidence-package`. A re-run overwrites a same-named artifact, so the gate
  also uploads a per-attempt copy, `ci-evidence-<gate>-attempt-<n>`, where `<n>`
  is the attempt that ran the gate's `<gate> / evidence` job; the harvest reads
  that copy first (see [the release's CI run](#why-the-provenance-anchor-is-the-release-pr-not-the-released-commit)).
- **Contents:** the gate's full report files (SARIF, coverage XML, JUnit
  XML, audit/license JSON, SBOM, …), plus an `evidence.json` fragment at the
  artifact root describing what the gate ran and found.

### One uniform evidence source — always artifacts

Every gate — **including the security scanners** — uploads its report(s) as a
`ci-evidence-<gate>` artifact **unconditionally**, decoupled from any
code-scanning upload. CodeQL, Trivy and Semgrep each drop their SARIF as an
artifact alongside their code-scanning upload.

The harvester therefore reads **artifacts only** and never touches the
code-scanning API — one code path, no GHAS branching, one fewer external
dependency that can fail. Severity metrics come from each gate's `evidence.json`
fragment (computed from its own SARIF at gate time), never from a server API.

## The `evidence.json` fragment schema

The `evidence.json` fragment sits at the root of each `ci-evidence-<gate>`
artifact. It is the gate's self-description:

```json
{
  "gate": "security",
  "tools": [{ "name": "codeql", "version": "..." }],
  "metrics": { "findings_by_severity": { "critical": 0, "high": 0 } },
  "files": ["python.sarif", "trivy-results.sarif", "semgrep-results.sarif"]
}
```

| Field     | Type              | Meaning                                                        |
| --------- | ----------------- | ------------------------------------------------------------- |
| `gate`    | string            | The gate name — matches the `<gate>` in the artifact name.    |
| `tools`   | array of objects  | Each tool that ran, with `name` and `version`.                |
| `metrics` | object            | Gate-specific summary (e.g. `findings_by_severity`, `coverage_pct`, `tests`). |
| `files`   | array of strings  | The report file names present in the artifact.                |

**Current limitations (shipped state).** The `tools` and `metrics` values above
show the **intended shape**, not what every bundle carries today:

- `metrics` currently ships **empty** (`{}`) for **every** gate; the
  `findings_by_severity` / `coverage_pct` / `tests` summaries are the target
  shape, not yet populated.
- The `test` and `audit` gates, and the `quality` gate's lint and typecheck
  legs, name their tools and hold their reports only for a language with an
  entry in vergil-actions' report table
  ([`ci/evidence/reports`](https://vergil-project.github.io/vergil-actions/latest/actions/ci-evidence-reports/)),
  today Python, Rust and TypeScript (the lint and typecheck entries since
  vergil-actions v2.1.78). For any other language (today go and cpp) those
  legs ship an empty `tools` array and no report, with a warning on each
  leg, so that language's `quality` gate carries only its common and custom
  transcripts.
- Since vergil-actions v2.1.75 the `security` gate names its scanners
  (`trivy` and `semgrep`, plus `codeql` when its job ran and passed), where
  it used to ship an empty `tools` array.

These are producer-side gaps, not schema changes: the fields exist and the
consumer reads them; they populate as producers are updated.

If the fragment is absent, the harvester still bundles the raw files and records
the gate's conclusion from the check-runs API — but for a required gate an
absent fragment or an absent artifact counts against completeness (see the
[deployment lifecycle](#deployment-lifecycle)).

Completeness requires the **report payload**, not merely the artifact or the
`evidence.json` envelope. A required gate whose artifact carries *only* an
`evidence.json` and no report file fails completeness — the **empty-payload
guard** ([#2812](https://github.com/vergil-project/vergil-tooling/issues/2812))
rejects an envelope with no attested report behind it. An empty report is not
evidence, so it does not satisfy the gate.

## The evidence-producing gate set

The set of gates that MUST emit evidence is **not a hand-maintained list.** It
is **derived from the same source of truth that drives branch protection**:
`lib/github_config.py:desired_ci_gates_rulesets()` computes a repo's required
status checks from its `VergilConfig` (language, resolved versions, and
whether a `[package]` section is present). The evidence
layer consumes that *same* computation, so the gates that are **enforced to
merge** and the gates that are **required to have evidence** are provably the
same set, with no drift.

This is the load-bearing invariant: management of the required gates and
collection of their auditing evidence come from **common configuration code**.

### Classification by check-name prefix

Required status checks are grouped into evidence gates by their check-name
prefix:

| Check name / prefix                                | Evidence gate | Evidence-producing? |
| -------------------------------------------------- | ------------- | ------------------- |
| `security / …`, plus GHAS `Trivy` / `Semgrep OSS` / `CodeQL` | `security`    | Yes                 |
| `test / …`                                         | `test`        | Yes                 |
| `audit / …`                                        | `audit`       | Yes                 |
| `quality / …` (common, custom, lint, typecheck, build) | `quality` | Yes                 |
| `package / …` (only with `[package]`)              | `package`     | Yes                 |
| `images / …` (only with `[ci].images`)             | `images`      | Yes                 |
| `version / …`                                      | —             | No (non-blocking)   |
| `docs`                                             | —             | No (low-signal)     |

The guiding principle: **any gate that can block the build is evidence worth
keeping.** Quality (common checks, custom validator, lint, typecheck and,
for a language that turns it on, the release build) sits alongside security, test, and audit as first-class evidence, and
every repo requires the `quality / evidence` gate, whatever its language.
A repo whose `vergil.toml` has a `[package]` section also requires the
`package / evidence` gate (the `ci-package.yml` aggregate over its whole
target matrix), so the harvest pulls `ci-evidence-package` for it; a repo
without `[package]` never calls `ci-package.yml` and is never asked for it.
A repo with `[ci].images = true` requires `images / evidence` (the `evidence`
job of its repo-local `ci-images.yml`, called as job `images`), so the harvest
pulls `ci-evidence-images`; that job must upload it with an `evidence.json`
and at least one report file, or the release fails completeness.
`version/` is a sanity check on version state, not substantive evidence, and
`docs` is low-signal; the absence of either does not fail the release.

### Per-repo correctness for free

Because the set is *derived*, a repo with a different real profile — a
language CodeQL does not analyze (CodeQL not required), a non-Python stack, or a
gate legitimately disabled —
demands evidence for exactly the gates it actually gates on. It cannot
spuriously fail for a gate it never ran. Adding a future required gate
automatically pulls it into the evidence set via the shared config; the
harvester never changes.

The config the set is derived from is always the **release repo's own**
`vergil.toml`, read at the release PR's validated head through the GitHub
contents API (Contents: read) — the same commit whose CI run is being
evidenced. `vrg-ci-evidence harvest` (and `bundle`) never read the
`vergil.toml` in the current directory, so the command gives the same result
from any directory and can never judge one repo's checks against another
repo's config. A `vergil.toml` that is absent or unparseable at that commit
fails the harvest with an actionable error; there is no fallback.

## Producer prerequisite: real report files

The evidence layer only has value if the gates emit **machine-readable report
files with real data.** A bundle whose `test` / `audit` / `quality` entries
carry only an `evidence.json` envelope and no report is an **empty report — and
there is no point publishing empty reports.**

Producers must therefore emit real report files at the workspace-root paths the
producer composite globs for:

The test and audit report files and the quality lint and typecheck reports
are emitted **once per resolved version** (`<ver>` is `3.15`, the one
version this repo resolves today). The quality transcripts and the
security SARIF are **not** per-version:

| Gate      | Required report file(s)                                             |
| --------- | ------------------------------------------------------------------- |
| `test`    | `coverage-<ver>.xml`, `junit-<ver>.xml`                             |
| `audit`   | `pip-audit-<ver>.json`, `licenses-<ver>.json`                       |
| `quality` | `quality-common.log`, `quality-custom.log`, `quality-build.log`, `quality-ruff-<ver>.json`, `quality-mypy-<ver>.xml` |
| `security`| `python.sarif`, `trivy-results.sarif`, `semgrep-results.sarif`      |

A Rust repository's gates write their reports at the workspace root under
these names, before `ci-quality.yml`, `ci-test.yml` and `ci-audit.yml` stage
them:

| Gate    | Report file at the workspace root | Written by                                                         |
| ------- | --------------------------------- | ------------------------------------------------------------------ |
| `quality` (lint) | `quality-rustfmt.log` (transcript) | vrg-validate, around the gating `cargo fmt --all -- --check` run (see [Transcripts](#transcripts-tools-that-write-no-report)) |
| `quality` (lint) | `quality-clippy.json` (JSON Lines) | the gating `cargo clippy --all-targets --locked --workspace --message-format=json -- -D warnings` run, its stdout |
| `quality` (typecheck) | `quality-cargo-check.json` (JSON Lines) | the gating `cargo check --locked --workspace --message-format=json` run, its stdout |
| `quality` (build) | `quality-build.log` (transcript) | vrg-validate, around the gating `cargo build --release --locked --workspace` run |
| `test`  | `coverage.xml` (Cobertura)        | the gating `cargo llvm-cov report --cobertura --output-path coverage.xml` run |
| `test`  | `junit.xml` (JUnit)               | the gating `cargo llvm-cov nextest` run, copied from `target/nextest/vergil/junit.xml` |
| `audit` | `cargo-deny.json` (JSON Lines)    | the gating `cargo deny --format json … --locked --workspace check --show-stats` run, its stderr |

The test gate runs the tests once with cargo-nextest under cargo-llvm-cov,
using the `vergil` nextest profile that vergil-tooling packages, which turns
on nextest's JUnit report. One coverage report from that run then gates on
100% line and region coverage. Both files are written whether the gate passes
or fails.
Rustdoc examples run in a separate `cargo test --doc` step, which writes no
report, because nextest does not run doctests.

The lint and typecheck gates each run cargo once. Its JSON messages go to the
report. When cargo exits, the readable diagnostics in them (each distinct
compiler message's `rendered` text, once, as cargo's own output shows it) are
printed to the gate's log, after cargo's status lines. Both reports are written whether the gate passes or fails, and the
gate exits with cargo's status.

`ci-quality.yml`, `ci-test.yml` and `ci-audit.yml` stage each leg's reports
with version-suffixed names, as for Python: `quality-clippy-<ver>.json`,
`quality-cargo-check-<ver>.json`, `coverage-<ver>.xml`, `junit-<ver>.xml` and
`cargo-deny-<ver>.json`. The names they stage come from a per-language table
in vergil-actions
([`ci/evidence/reports`](https://vergil-project.github.io/vergil-actions/latest/actions/ci-evidence-reports/)),
which must match the names these gates write. The Rust test entry requires
`junit.xml` from vergil-actions v2.1.76, so a Rust repository needs a
vergil-tooling release whose test gate writes it (2.1.314 or later).

A TypeScript repository's gates write their reports at the workspace root
under these names. Each report comes from the gate's own run, which exits with
the tool's status, so every report is written whether the gate passes or
fails:

| Gate    | Report file at the workspace root | Written by                                                         |
| ------- | --------------------------------- | ------------------------------------------------------------------ |
| `quality` (lint) | `quality-prettier.log` (transcript) | vrg-validate, around the gating `prettier --check .` run (see [Transcripts](#transcripts-tools-that-write-no-report)) |
| `quality` (lint) | `quality-eslint.json` (ESLint's JSON formatter) | the gating `node_modules/.bin/eslint . --format json --output-file quality-eslint.json` run |
| `quality` (typecheck) | `quality-tsc.txt` (text) | the gating `node_modules/.bin/tsc --noEmit --pretty false --diagnostics` run, its stdout |
| `quality` (build) | `quality-build.log` (transcript) | vrg-validate, around the gating `npm ci --ignore-scripts && npm run build` run |
| `test`  | `coverage.xml` (Cobertura)        | the gating `node_modules/.bin/vitest run --coverage …` run, copied from `coverage/cobertura-coverage.xml` |
| `test`  | `junit.xml` (JUnit)               | the same Vitest run, its JUnit reporter |
| `audit` | `npm-audit.json` (JSON)           | the gate's `npm audit --audit-level=high --json` run, its stdout, unfiltered (`vrg-npm-audit-gate` judges it) |
| `audit` | `licenses.json` (JSON)            | the gating `vrg-npm-license-gate --output licenses.json` run: one object per package in `package-lock.json`, with its license as recorded, its canonical form and its verdict |

The lint gate prints each ESLint finding from the report to the log, as
`path:line:column: severity message [rule]`. The typecheck report holds
`tsc`'s diagnostics, one per line, then the compiler's closing statistics,
so a clean typecheck still writes real data. The test gate keeps Vitest's
console output and coverage table; `--coverage.reportOnFailure` makes Vitest
write the coverage report when a test fails. The license gate writes
`licenses.json` whenever it can read the lockfile, so a failing run's
report records the failure. `TYPESCRIPT_REPORT_FILES` in
vergil-tooling's `languages.py` names all eight, and a TypeScript repository's
managed `.gitignore` ignores them (the two transcripts through its `*.log`
pattern), with Vitest's `coverage/` directory, so a second local
`vrg-validate` never lints the first run's reports.

`ci-quality.yml`, `ci-test.yml` and `ci-audit.yml` stage each leg's reports
with version-suffixed names, as for Python and Rust:
`quality-eslint-<ver>.json`, `quality-tsc-<ver>.txt`, `coverage-<ver>.xml`,
`junit-<ver>.xml`, `npm-audit-<ver>.json` and `licenses-<ver>.json`. The
TypeScript entries of vergil-actions' report table require these reports
from vergil-actions v2.1.78, and `licenses.json` from v2.1.84, so a
TypeScript repository needs a vergil-tooling release whose gates write them
(2.1.327 or later, the first release with `vrg-npm-license-gate`).

`quality-common.log` is the transcript of `vrg-validate --check common` and
`quality-custom.log` the transcript of `vrg-validate --check custom`, each
captured once per run by the `quality / common` and `quality / custom` jobs.
Every repository emits both, so even a language-less repository's quality
gate carries real reports. A repository with no custom validator still
ships `quality-custom.log`, holding the one "no custom validator" line.

### Transcripts: tools that write no report

Some gate tools write no report of their own, and some print nothing when
they pass, so they would leave nothing in the bundle to show they ran.
vrg-validate records a **transcript** for each of them, at the workspace
root, whether the gate passes or fails:

| Language   | Gate                   | Tool       | Transcript             |
| ---------- | ---------------------- | ---------- | ---------------------- |
| Python     | `quality` (typecheck)  | `ty`       | `quality-ty.log`       |
| Python     | `quality` (build)      | `uv`       | `quality-build.log`    |
| Rust       | `quality` (lint)       | `rustfmt`  | `quality-rustfmt.log`  |
| Rust       | `quality` (build)      | `cargo`    | `quality-build.log`    |
| TypeScript | `quality` (lint)       | `prettier` | `quality-prettier.log` |
| TypeScript | `quality` (build)      | `npm`      | `quality-build.log`    |

A transcript starts with a `# vrg-validate transcript: <tool>` line. Then
come the tool's version commands (for example `cargo fmt --version`, or
`node --version` and `npm --version` for the TypeScript build), each with
its output, then the gate command, every line it printed and its
`exit status: <n>`. So a clean `cargo fmt --check`, which prints nothing,
still writes real data. vrg-validate rewrites the transcript on every run.
A version command that cannot run or exits non-zero fails the gate command,
since the evidence would not name the tool's version. A transcript that
cannot be written fails it too. The build transcript records the release
build command unchanged, so the release job still runs the same command.
Every transcript is a `*.log`, which the managed `.gitignore`'s base
fragment ignores.

`TOOL_EVIDENCE` in vergil-tooling's `languages.py` names, for each language
with a report contract (Python, Rust and TypeScript) and each of its gates,
every tool the gate runs and that tool's evidence files. Its tests fail when
a tool has no evidence file, or when a file is neither a transcript of the
gate nor named by one of the gate's commands. They also fail when a
language's report files and its tools' evidence differ.

From vergil-tooling v2.1.349, vergil-actions' evidence actions
([`ci/evidence/reports`](https://vergil-project.github.io/vergil-actions/latest/actions/ci-evidence-reports/))
stage the transcripts into the bundle like any other report:
`quality-ty.log` for the Python typecheck gate, `quality-rustfmt.log` for
the Rust lint gate, `quality-prettier.log` for the TypeScript lint gate and
`quality-build.log` for the Python, Rust and TypeScript `build` gate. The expect
check requires each one. A run on an earlier vergil-tooling release, which
writes no transcripts, passes without them, with a notice naming each one
left out.

Producers emit these files today: the check registry runs `pytest --cov …
--cov-report=xml --junitxml=…`, `pip-audit` / license checks write `--output`
JSON, and ruff / mypy write their machine-readable reports — each per Python
version. The **empty-payload guard** enforces the prerequisite at harvest time:
**no bundle is attached until its reports carry real data**, so a gate that
emitted only an `evidence.json` envelope hard-fails rather than shipping an
empty report. (An earlier registry ran the checks pass/fail only — `pytest`
with no `--cov-report=xml` / `--junitxml`, `pip-audit` with no `--output` — and
persisted no report; that gap is closed.)

### Skip records: a gate skipped as not bootstrapped

A repository that is not bootstrapped yet (none of its language's manifests,
and no sources) has its language stages skipped by `vrg-validate`, so its
test, audit, lint and typecheck legs write no report. The
`vrg-validate` run record, `.vergil/vrg-validate-last.json`, gives each such
stage a `skip` object: the reason `not-bootstrapped`, the language and the
missing manifests. vergil-actions' report staging
([`ci/evidence/reports`](https://vergil-project.github.io/vergil-actions/latest/actions/ci-evidence-reports/),
vergil-actions#1294) proves the skip and stages a **skip record** in place
of the leg's reports: `<gate>-not-bootstrapped-<ver>.json`, or for a quality
leg `quality-<gate>-not-bootstrapped-<ver>.json`, holding

```json
{
  "gate": "test",
  "language": "python",
  "version": "3.15",
  "skipped": true,
  "reason": "not-bootstrapped",
  "head": "<the commit the leg checked out>",
  "missing_manifests": ["pyproject.toml", "uv.lock"]
}
```

The harvester reads every file so named in a gate directory as a skip
record. It refuses, with a one-line error, one it cannot read, one without
every field above, one that is not `skipped: true` with the reason
`not-bootstrapped`, one whose leg is not one of its gate's (`test` for the
test gate, `audit` for audit, `lint` and `typecheck` for quality, none for
any other) or whose name does not match its leg and version, and one whose
`head` is not the release PR's validated head. A skip record counts as the
gate's payload for the empty-payload guard, and the manifest lists the leg
under the gate's `skipped`. The gate's `tools` are the `evidence.json`
fragment's, as for any gate, so a skipped leg's tools are still listed
there.

## The bundle tree

The harvester assembles a single compressed archive,
`v{version}-ci-evidence.tar.gz`, designed to be consumed by a machine auditor —
self-describing and verifiable:

```text
v{version}-ci-evidence.tar.gz
└─ evidence/
   ├─ manifest.json          # top-level machine index (see below)
   ├─ checks.json            # raw check-runs snapshot (name, conclusion)
   ├─ gates/
   │   ├─ security/          # python.sarif, trivy-results.sarif, semgrep-results.sarif, evidence.json
   │   ├─ test/              # coverage-<ver>.xml, junit-<ver>.xml (per Python version), evidence.json
   │   ├─ audit/             # pip-audit-<ver>.json, licenses-<ver>.json (per Python version), evidence.json
   │   ├─ quality/           # quality-common.log, quality-custom.log, quality-ruff-<ver>.json, quality-mypy-<ver>.xml (per Python version), evidence.json
   │   └─ sbom/              # sbom.cdx.json (only when the release built a package SBOM)
   └─ README.md              # human orientation for the archive
```

- `manifest.json` is the curated, per-gate machine index (schema below).
- `checks.json` is the **raw** check-run snapshot — distinct from the manifest's
  curated view — capturing each counted check's name and conclusion. Only the
  check runs of the selected CI run's own check suite (created by GitHub
  Actions) and the `CodeQL`, `Semgrep OSS` and `Trivy` checks created by
  GitHub Advanced Security count; a check run of the same name from another
  App or workflow is left out.
- `gates/sbom/` is present only when the release built a package SBOM. The
  assemble step copies the SBOM already built during publish (also a
  standalone Release asset) into the bundle, so the archive stays fully
  self-contained. A release that builds no package has no `gates/sbom/`.
- `README.md` is a human orientation for the archive, generated from the
  entries assembled: it names each gate directory present and says whether
  the archive holds `gates/sbom/`.

A standalone copy of `manifest.json` is also attached as a small, separate
Release asset, so a tool can read the summary without downloading the full
tarball.

## The `manifest.json` schema (v1.0)

`manifest.json` is the top-level machine index. It records the release identity,
the provenance anchor, and a per-gate summary with per-file `sha256`:

```json
{
  "schema_version": "1.0",
  "repo": "vergil-project/vergil-tooling",
  "release": {
    "version": "2.1.129",
    "tag": "v2.1.129",
    "released_commit": "<main merge SHA>"
  },
  "provenance": {
    "release_pr": 2281,
    "validated_head_sha": "<PR head SHA>",
    "ci_run_urls": ["https://github.com/.../actions/runs/123"]
  },
  "generated_at": "<ISO-8601, injected by CD>",
  "gates": [
    {
      "name": "security",
      "conclusion": "success",
      "tools": [{ "name": "codeql", "version": "..." }],
      "metrics": { "findings_by_severity": { "critical": 0, "high": 0 } },
      "files": [{ "path": "gates/security/python.sarif", "sha256": "..." }],
      "skipped": []
    },
    {
      "name": "test",
      "conclusion": "success",
      "metrics": { "coverage_pct": 100, "tests": 1423 },
      "files": [{ "path": "gates/test/coverage-3.14.xml", "sha256": "..." }],
      "skipped": []
    }
  ],
  "missing_gates": []
}
```

| Field            | Meaning                                                                 |
| ---------------- | ----------------------------------------------------------------------- |
| `schema_version` | Manifest schema version. This document specifies `"1.0"`.               |
| `repo`           | `owner/name` of the release-publishing repo.                            |
| `release`        | The released `version`, git `tag`, and `released_commit` (the `main` merge SHA). |
| `provenance`     | The evidence anchor: the `release_pr`, its `validated_head_sha`, and the `ci_run_urls` the evidence was harvested from. |
| `generated_at`   | ISO-8601 timestamp, injected by the CD environment.                     |
| `gates`          | Per-gate record: `name`, `conclusion`, `tools`, `metrics`, `files` (each with `path` and `sha256`), and `skipped`: each leg a [skip record](#skip-records-a-gate-skipped-as-not-bootstrapped) shows skipped, with its `leg`, `language`, `version`, `reason`, `missing_manifests` and the record's `path` (empty when none was). |
| `missing_gates`  | Names of required gates that produced no evidence — recorded as data, never silently dropped. |

**Current limitations (shipped state).** As with the `evidence.json` fragment,
the `metrics` and `tools` values shown are the **intended shape**: the
manifest carries each gate's fragment as it is, with the gaps listed there,
so it ships `metrics: {}` for **every** gate. The fields are present and
read by auditors; they populate as producers are updated.

Two trust properties are load-bearing:

1. **Every gate file carries a `sha256`.** Each file under a gate directory
   has a `manifest.json` entry with its `sha256`, so an auditor can prove the
   gate evidence is intact and unmodified. The manifest hashes nothing else:
   `README.md`, `checks.json` and the SBOM under `gates/sbom/` have no
   manifest entry. They are covered by the build-provenance attestation over
   the whole bundle (and the SBOM also by its own Release asset), not by the
   manifest.
2. **`missing_gates` is explicit.** A required gate that produced no evidence is
   recorded as data, never silently dropped.

### Why the provenance anchor is the release PR, not the released commit

`develop → main` promotion uses a **merge commit**, and the security/audit/test
gates run on **pull requests**, not on pushes to `main`. The final `main`
merge-commit SHA therefore has no gate check-runs anchored to it. The gates *do*
run on the **release PR**, whose validated tree is identical to what lands on
`main`. Evidence is thus anchored to `provenance.validated_head_sha` (the release
PR head) and harvested at publish time while the PR's runs and artifacts are
still fresh. `released_commit` records what shipped; `validated_head_sha` records
what was validated — they name the same tree.

The release PR is the merge commit's one **merged same-repo PR with a trusted
author**, read through the trust layer: a fork PR, a PR by an author with no
role, and an unmerged PR never stand in for it, and with none (or several) the
harvest fails rather than take the first PR of the commit. The CI run is the
latest green `CI` run built from the repo itself; a fork's run of the same
commit is ignored.

A run is green when its latest attempt passed, or when an earlier attempt
passed and a later re-run did not. The second case happens when the release
PR's CI is re-run after the PR merged, because its version check then fails.
A failed, cancelled or in-progress attempt never counts. The harvest then
reads only what that earlier attempt produced:

- **Workflow checks:** the conclusions come from that attempt's own jobs, not
  the commit's latest check runs.
- **Scanner checks:** the `CodeQL`, `Semgrep OSS` and `Trivy` checks are the
  newest that started between the attempt's first job and the next attempt.
- **Artifacts:** each gate's evidence is its per-attempt copy,
  `ci-evidence-<gate>-attempt-<n>`, where `<n>` is the attempt that ran the
  gate's `<gate> / evidence` job (for a job carried over from an earlier
  attempt, that earlier attempt). A run from before the per-attempt upload has
  no such copy, and the harvest then reads the plain `ci-evidence-<gate>`
  artifact, using only one created in that same window.

If a required check or an evidence artifact cannot be tied to the attempt,
the harvest fails and names it. The manifest's CI run URL names the attempt.

## Verification: how a downstream auditor checks the bundle

An auditor who pulls a release months later verifies the bundle in two steps:

**1. Verify the attestation (chain of custody).** After the bundle is assembled,
the pipeline produces a **build-provenance attestation over the bundle's
digest** (`actions/attest-build-provenance`), binding the archive to this
repository's workflow and the released commit. Verify it with:

```bash
gh attestation verify v2.1.129-ci-evidence.tar.gz \
  --repo vergil-project/vergil-tooling
```

A successful verification turns "here is a tarball" into "here is a tarball
cryptographically proven to be the genuine output of this pipeline for this
commit." This is the chain-of-custody core of the mechanism.

**2. Verify every gate file's integrity.** Unpack the archive and confirm each
gate file's `sha256` matches its `manifest.json` entry:

```bash
tar -xzf v2.1.129-ci-evidence.tar.gz
cd evidence
# For each gate file listed in manifest.json:
sha256sum gates/security/python.sarif
# compare against manifest.json → gates[].files[].sha256
```

Every file listed in the manifest carries a `sha256`, so an automated auditor
can confirm the archive is intact, then read `gates[].conclusion` and
`gates[].metrics` to confirm what ran, with what result, against which commit —
and that `missing_gates` is empty.

## Deployment lifecycle

The evidence step is a **hard, enforcing gate today.** `evidence-enforce`
defaults to `true` (as of `vergil-actions` v2.1.27), so evidence-first ordering
is in force: the step harvests, validates completeness, bundles, attests, and
attaches — and **substantive incompleteness or any failure is terminal**.
Incomplete or failed evidence hard-fails the release **before publish**; nothing
is published without complete, attested evidence for every required gate.

The gate reached enforcing mode through a completed **warning → enforcing**
lifecycle, now behind us:

- **Warning mode (historical, initial rollout).** The step ran the full path —
  harvest → bundle → attest → attach — but on any failure it emitted a loud
  warning and let the release proceed with whatever evidence it had gathered. It
  was timeout-bounded and never aborted a release. This was always a temporary
  **deployment state of a hard gate — not a permanent soft gate.**
- **Enforcing mode (current state).** After baking ~4 weeks in warning mode and
  proving reliable, the gate was promoted by a single, global, human-gated flag
  flip (`evidence-enforce` → `true`). That promotion is complete: the gate now
  enforces on every release.

A permanent soft/report-only gate was never on the table and remains rejected.
For the full lifecycle history, the bake-in window, and the human-gated flip,
see epic vergil-project/.github#140 (§9.2, §14.1).

This safety property is load-bearing on the **all-hard-gates model**: bundling
everything onto a public Release asset is safe precisely because every gate is a
hard gate, so a bundle by definition reflects a passing scan with no
unremediated findings to expose. For why every check that matters is a hard,
asserting gate — and there are no report-only/warning gates — see the
all-hard-gates principle in the `vergil-actions` documentation.
