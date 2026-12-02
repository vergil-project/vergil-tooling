# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working in
this repository.

<!-- vergil:template:claude-md:begin -->
## Memory

Never write, edit or delete memory files without explicit human approval.
Propose the entry and where it belongs first, then wait for the decision.

## Worktrees

- Sessions always start at the project root, never inside `.worktrees/`.
- One worktree per issue, `.worktrees/issue-<N>-<slug>/` on `feature/<N>-<slug>`, or per batch,
  `.worktrees/issue-<N>-batch-<slug>/` on `feature/<N>-batch-<slug>` (`<N>` its first issue). Remove it once its branch lands.
- The main worktree is read-only, bar ignored `build/` scratch; every edit goes through a worktree.
- Read, Edit and Write use the worktree's absolute path. Bash commands `cd`
  into the worktree first or use absolute paths.
- The full convention: <https://github.com/vergil-project/vergil-tooling/blob/develop/docs/specs/worktree-convention.md>.
- Brief each parallel sub-agent with its [Agent prompt contract](https://github.com/vergil-project/vergil-tooling/blob/develop/docs/specs/worktree-convention.md#agent-prompt-contract).

## Git and GitHub

Use `vrg-git` and `vrg-gh` only; the hook guard blocks raw `git` and `gh`. If a
command is not available through the wrappers, explain why and ask the human to
run it. Hand every step the human runs as a plain copy-paste block for their own
terminal, kept apart from your narrative and never with the `!` prefix.

Read a security item's private advisories with `vrg-security-record show
<GHSA-id|owner/repo#N>`. Never conclude an advisory is unreadable without
running that command first.

## Validation

- Every linter, formatter and test runs through `vrg-container-run`, never directly on the host.
- Running one tool ad hoc while working is fine: one test file, or `vrg-container-run -- vrg-validate --markdown --fix <file>`, which lints markdown as the gate does (a bare `markdownlint` does not).
- Work is finished only when a full `vrg-container-run -- vrg-validate` passes; it is the gate before handoff.

## PR handoff

- After the merge review, record the PR with `vrg-pr-workflow report-ready --issue <N> --title --summary --notes`. It pushes the branch itself.
  Leave `--linkage` at its default (`Ref`): `vrg-submit-pr` upgrades it to `Closes` for a managed task (an issue under an epic), so the PR closes it on merge.
- Agents submit and finalize their own PRs into `develop` through the tools,
  never with `--release`: `vrg-submit-pr` runs the gates, opens the PR with
  auto-merge on and finalizes it; after a fix, rerun `vrg-finalize-pr`.
- Releases and promotion to `main` are human actions.
- From report-ready until the agent's own submit the branch is frozen: no new commits and no
  push that advances it; more work is a new follow-up issue. Re-running report-ready to fix the
  prose is allowed. Submitting with `vrg-submit-pr` lifts it, as does `vrg-pr-workflow unfreeze`.
- The report-ready title, summary and notes are public (the relay ref is
  world-readable): never put secrets in them.

## Local settings

`.claude/settings.local.json` must stay absent or exactly `{}`; the agent tools
refuse otherwise. See the [ownership model](https://github.com/vergil-project/vergil-tooling/blob/develop/docs/site/docs/guides/claude-config-ownership.md).

## Engineering principles

- Correctness over cost over speed. Never ship known-broken code with a follow-up fix; if something is wrong, fix it now.
- No silent failures: no swallowed exceptions, no `except: return ""`, no fallbacks that hide errors. A failure hidden in code becomes a hallucination at the AI layer.
- Prefer a tool's machine-readable output (`--json`, exact `--format` strings, NUL-separated `-z` records, HTTP status and exit codes) over parsing text meant for a person; where there is none, pin the locale, anchor the match and fail loudly on anything unexpected. This applies to new and touched code, not as a sweep.
  A switch is rarely just adding `--json`: one tool can report errors in several shapes, values can change case or format between interfaces, exit codes can carry meaning, and a stricter parse can change what callers rely on.
  Test each switch with the input the old parse misread, and check that ordinary input behaves as before.

## paad

paad usage policy and deviations:
<https://github.com/vergil-project/vergil-claude-plugin/blob/develop/docs/paad-policy.md>.
<!-- vergil:template:claude-md:end -->


## Validation in this repo

This repo validates its own unreleased code: the `[validation]` override in
`vergil.toml` (`container-command = "uv run vrg-validate"`) expands
`vrg-container-run -- vrg-validate` to `uv run vrg-validate` in the container.

Its `docs` stage builds the site docs with `mkdocs build --strict`, as
CI's `docs / docs` gate does, so a broken internal link or nav entry fails
validation. The repo has no custom validator.

## Identity

Agent sessions run as `user` or `audit`. Query the resolved role with
`vrg-whoami`; never infer identity from `VRG_IDENTITY_MODE` alone. It is only
the first of five fallback signals, and unset means "fall through", not "human".
Flags: [`vrg-whoami`](docs/site/docs/reference/cli-tools-overview.md#vrg-whoami).

## PR mechanics

The handoff and freeze rules are in the template region above. The full
mechanics are in [Git Workflow](docs/site/docs/guides/git-workflow.md) and the
[`vrg-pr-workflow` reference](docs/site/docs/reference/cli-tools-overview.md#vrg-pr-workflow).

## Project overview

vergil-tooling is the Python package behind the `vrg-*` CLI tools that every
managed repository uses for commits, PRs, releases, validation and agent VMs.

**Status**: Stable (v2.x)

## Development

### Environment setup

Host-side `vrg-*` tools come from `uv tool install` (see
[Deployment targets](docs/site/docs/guides/releasing.md#deployment-targets)).
To test unreleased code on the host, use the dev-tree override:

```bash
uv sync --python 3.15 --group dev
export PATH="$(pwd)/.venv/bin:$PATH"
```

The dev container masks the host `.venv` with an anonymous volume (#2486), so
one `.venv` is safe. Run everything else through `vrg-container-run`.

### Coverage on every Python version

Local validation tests one interpreter, but PR CI gates 100% branch coverage on
every version in the window, and coverage can differ between versions. Run
`vrg-container-run -- vrg-validate --all-versions` before pushing to catch that
(see [CI Architecture](docs/site/docs/guides/ci-architecture.md)).

### Correcting a commit message

Interactive rebase is blocked. Reword a branch-local commit with
[`vrg-reword`](docs/site/docs/reference/cli-tools-overview.md#vrg-reword),
only before report-ready (a reported-ready branch is frozen).

## Reference

- [CLI Tools Overview](docs/site/docs/reference/cli-tools-overview.md): every
  `vrg-*` command (`[project.scripts]` in `pyproject.toml` is the full list).
- [Package Architecture](docs/site/docs/reference/package-architecture.md):
  the `src/vergil_tooling/` layout and shared libraries.
- [CI Architecture](docs/site/docs/guides/ci-architecture.md) and the
  [Validation Matrix](docs/site/docs/guides/validation-matrix.md).
- [Releasing](docs/site/docs/guides/releasing.md): the release workflow and
  the deployment targets.
- [Claude config ownership](docs/site/docs/guides/claude-config-ownership.md):
  what belongs in this file.

## Key Constraints

- **Portability**: Scripts must work on both macOS and Linux
- **shellcheck clean**: All bash scripts must pass shellcheck
- **No repo-specific logic**: Scripts must work in any consuming repository
- **Release before consuming**: consumers pin a vergil-tooling release, so
  merge to `main` and release before updating a consuming repo to use a change
