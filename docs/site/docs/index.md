# Vergil Tooling

Vergil-tooling is a Python package and script collection providing shared
development tooling for all managed repositories. It delivers CLI tools for
commits, PRs, releases, and validation alongside bash validators and git hooks
-- all consumed via PATH.

## Components

**Python CLI tools** (`src/vergil_tooling/`):
`vrg-commit`, `vrg-submit-pr`, `vrg-release`, `vrg-update-deps`,
`vrg-finalize-pr`, `vrg-validate`

**Validation checks** (run by `vrg-validate`):
the [repo-profile](reference/lint/repo-profile.md) check, linters and
the language validation drivers

**Claude Code hook guard** (`.claude/hooks/`):
PreToolUse hook that blocks raw `git` and `gh`, routing through `vrg-*` wrappers, and refuses agents' raw issue and PR content reads in favour of `vrg-issue-read`

## Design Principles

- **Portability** -- scripts run on both macOS and Linux
- **shellcheck clean** -- all shell scripts pass shellcheck
- **No repo-specific logic** -- every script works in any consuming
  repository
- **Host-level install** -- `uv tool install` puts `vrg-*` on PATH;
  no sibling checkout required

## How It Works

1. `vergil-tooling` is installed on the developer's host via
   `uv tool install`, placing `vrg-*` scripts in `~/.local/bin/`.
2. `vrg-container-run` bridges host commands into dev container images
   where language runtimes and validators live.
3. Inside the container, `vrg-container-run` uses a per-branch cached
   image with `vergil-tooling` installed at the release line pinned in
   `vergil.toml` (`[dependencies].vergil`), so `vrg-*` tools run there
   by bare name too.
4. Each repo ships a `.claude/hooks/guard.sh` shim wired via
   `.claude/settings.json`, blocking raw `git`/`gh` in agent sessions.
5. Consuming repos call tools by bare name -- no file copying or
   syncing.
6. Lima and cloud agent VMs install vergil-tooling with `uv` too:
   `vrg-vm` installs the identity's release from git, constrained by
   that release's `uv.lock` (see
   [vergil-tooling inside the VM](reference/vm-spec.md#vergil-tooling-inside-the-vm)).
   No Vergil install path reads the package repository. The signed
   `vergil-tooling` package is still published for other consumers;
   its apt/dnf install guide is the
   [`vergil-project/packages` README](https://github.com/vergil-project/packages#readme)
   (pinned primary key fingerprint
   `B3A1D804DC03AB036566A4E367861822166ECABE`).

## Quick Links

- [Getting Started](getting-started.md) -- set up a consuming repository
- [Script Reference](reference/index.md) -- documentation for each tool
- [Validation Matrix](guides/validation-matrix.md) -- which checks run where
- [Standards](standards/markdown-authoring.md) -- the conventions the fleet's docs and code follow
- [Identity & Permissions](guides/identity-architecture.md) -- how human and agent identities are separated
- [Guides](guides/git-workflow.md) -- how-to guides for the day-to-day workflow
