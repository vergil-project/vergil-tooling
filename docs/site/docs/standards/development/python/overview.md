# Python Coding Standards Overview

## Purpose

Define consistent Python standards that emphasize readability, maintainability,
and long-term survivability across repositories.

## Core Principles

- PEP compliance is the default and highest priority.
- Readability overrides cleverness or brevity.
- Exceptions must be explicit, documented, and justified.

## Tooling Expectations

- Default linting: ruff.
- Default type checking: ty at its strictest. The vrg-validate gate runs
  `ty check` with every warn rule an error, the ignore-by-default rules the
  gate raises, and `# type: ignore` not honoured. Its ruff selection adds the
  annotation-presence rules (ANN001–003, ANN201–206). mypy is no longer run.
- If a repository uses different tools, document the reason and equivalents.
- Invoke Python as `python3` and use a project-specific environment for all
  Python commands. See `docs/development/environment-and-tooling.md`.
- Release build: `vrg-validate` runs `uv build` in its build stage, after the
  typecheck and before the tests, the command the release job runs, so a
  packaging fault (the build backend, the packaging metadata, the files that
  reach the sdist and wheel) fails on the PR rather than at release. A failing
  build fails `vrg-validate`, as every other stage does. Run it alone with
  `vrg-validate --check build`.

## Tool Ownership

Where each tool lives follows the
[Tool Ownership Guideline](../tool-ownership.md). For Python:

- The repository declares pytest, pytest-cov and any pytest plugins, because
  its tests import them.
- The image owns ruff, mypy, pip-audit and pip-licenses. This migration is
  pending
  ([vergil-project/.github#1210](https://github.com/vergil-project/.github/issues/1210)):
  repositories still declare these tools until it lands.

## CI Gates

See [Source Control Guidelines](../../source-control-guidelines.md#ci-gates)
for the hard-gates-only standard: every CI check is a hard gate, and every
version a repo resolves from the version window is a hard CI leg (see the
[Runtime Version Support Policy](../runtime-version-support-policy.md)).

Required checks for Python repositories are maintained in the
[vergil-actions CI gates documentation](https://vergil-project.github.io/vergil-actions/latest/ci-gates/required-checks/).

## Document Map

- Naming conventions: [naming-conventions.md](naming-conventions.md)
- CLI entry points: [cli-entry-points.md](cli-entry-points.md)
- Import-time side effects: [import-time-side-effects.md](import-time-side-effects.md)
- Type hints: [type-hints.md](type-hints.md)
- Testing and coverage: [testing-and-coverage.md](testing-and-coverage.md)
- Dependency management: [dependency-management.md](dependency-management.md)
- Python version management: [version-management.md](version-management.md)
- Ty migration plan: [ty-migration-plan.md](ty-migration-plan.md)
