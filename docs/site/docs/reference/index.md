# Script Reference

Vergil-tooling provides Python CLI tools installed as `vrg-*` console
scripts, plus git hooks. For the full audit of every tool's runtime
preconditions, host-vs-container classification, and failure modes,
see the [CLI Tools Overview](cli-tools-overview.md). For how the
package itself is laid out, see [Package Architecture](package-architecture.md).

## Host tools

Run on the developer's machine. Installed via `uv tool install` or
the dev-tree override venv.

| Tool | Purpose |
| ---- | ------- |
| [vrg-commit](dev/commit.md) | Standards-compliant commit wrapper |
| [vrg-reword](cli-tools-overview.md#vrg-reword) | Reword a branch-local commit message (agent-safe) |
| [vrg-git](cli-tools-overview.md#vrg-git) | Policy-enforcing `git` wrapper for agent sessions |
| [vrg-gh](cli-tools-overview.md#vrg-gh) | Identity-aware `gh` wrapper with a per-identity allowlist |
| [vrg-whoami](cli-tools-overview.md#vrg-whoami) | Print the resolved identity role or platform |
| [vrg-hook-guard](cli-tools-overview.md#vrg-hook-guard) | Claude Code hook that blocks raw `git` and `gh`, and agents' raw content reads |
| [vrg-trusted-authors](cli-tools-overview.md#vrg-trusted-authors) | Print the GitHub identities whose issues and comments automation may trust, and the Vergil orgs |
| [vrg-resolve-tracking-issue](cli-tools-overview.md#vrg-resolve-tracking-issue) | Print a merge commit's tracking issue |
| [vrg-vm](cli-tools-overview.md#vrg-vm) | Manage the identity agent VMs |
| [vrg-vm-resolve-session](cli-tools-overview.md#vrg-vm-resolve-session) | Pick and start a Claude Code session inside an identity VM (run by `vrg-vm session`) |
| [vrg-submit-pr](dev/submit-pr.md) | Open standards-compliant PRs with auto-merge on, then finalize them |
| [vrg-pr-workflow](cli-tools-overview.md#vrg-pr-workflow) | Record and manage the PR handoff state that `vrg-submit-pr` reads |
| [vrg-pr-await](cli-tools-overview.md#vrg-pr-await) | Block until a PR merges (exit 0) or cannot merge (exit 1, naming why) |
| [vrg-pr-review-comments](cli-tools-overview.md#vrg-pr-review-comments) | List a PR's inline review comments, read-only |
| [vrg-await](cli-tools-overview.md#vrg-await) | Block until a `.vergil/` channel file appears or changes |
| [vrg-audit-approve](cli-tools-overview.md#vrg-audit-approve) | Post the `vergil-audit/approved` check-run on a PR's head commit |
| [vrg-release](dev/release.md) | Run the full release workflow, ending with the dependency update |
| [vrg-release-group](cli-tools-overview.md#vrg-release-group) | List an epic's release groups; set or dissolve one |
| [vrg-release-lock](cli-tools-overview.md#vrg-release-lock) | Print the release lock, whether it is stale, and the PRs it holds unarmed; break it (human only) |
| [vrg-release-record](dev/release-record.md) | Check a task's `Released:` record against git and print a verdict |
| [vrg-repo-owner](cli-tools-overview.md#vrg-repo-owner) | Take, give up, hand off, break and read repo ownership, and read the group and member line, for a coordinated release |
| [vrg-promote](cli-tools-overview.md#vrg-promote) | Move the rolling `vX.Y` tag to a release (human-only) |
| [vrg-version](cli-tools-overview.md#vrg-version) | Print or bump the repo's version |
| [vrg-update-deps](dev/update-deps.md) | Update dependencies within their declared bounds and merge the result |
| [vrg-finalize-pr](dev/finalize-pr.md) | Watch a batch of auto-merging PRs, then settle develop once |
| [vrg-ruling](dev/ruling.md) | The agent's side of an authenticated ruling: post a request, draft the reply, read it, post the response; also draft a scope change |
| [vrg-ruling-reply](dev/ruling-reply.md) | Post the human's reply to a ruling request, as the human (human-only) |
| [vrg-scope-change](dev/scope-change.md) | Post a scope change on a task issue, as the human (human-only) |
| [vrg-design-approval](dev/design-approval.md) | Approve a change to an open epic's spec or plan, as the human, so the design guard passes it (human-only) |
| [vrg-design-guard](dev/design-guard.md) | Check a branch's design-source changes against the human's approvals, read-only, for the host and CI |
| [vrg-merge-review-request](cli-tools-overview.md#vrg-merge-review-request) | Build a merge-review request from a clean, fully validated branch |
| [vrg-merge-review-check](cli-tools-overview.md#vrg-merge-review-check) | Check a stored merge-review result against the request it answers |
| [vrg-merge-review-close](cli-tools-overview.md#vrg-merge-review-close) | Post merge review's closing comment with its record line: the head, the change fingerprint and the outcome |
| [vrg-change-class](cli-tools-overview.md#vrg-change-class) | Print a branch's merge-review change class: `docs-only` or `code` |
| [vrg-engineering-principles](cli-tools-overview.md#vrg-engineering-principles) | Print CLAUDE.md's engineering principles section as a revision commits it |
| [vrg-repo-steering](cli-tools-overview.md#vrg-repo-steering) | Print a repo's own CLAUDE.md steering as a revision commits it, outside the template region, or framed for a dispatch prompt from a task repo's `origin/develop` |
| [vrg-state-dir](cli-tools-overview.md#vrg-state-dir) | Create and check a skill's private state directory and print its path |
| [vrg-writer-ledger](cli-tools-overview.md#vrg-writer-ledger) | Record the writer's commits in the `issue-implement` ledger, and check that every commit of a run is on it |
| [vrg-design-round](cli-tools-overview.md#vrg-design-round) | Clear a design-review round's scratch copy only after its round comment is posted, and list the docs-branch round commits no round comment names |
| [vrg-non-review-item](cli-tools-overview.md#vrg-non-review-item) | Assign the next `N0.<i>` ID, post non-review items, settled or awaiting a ruling, each with its ID and a machine record, report which items are settled, and print the task's triage tally |
| [vrg-ensure-label](cli-tools-overview.md#vrg-ensure-label) | Ensure GitHub labels exist |
| [vrg-github-repo-config](config-audit.md) | Audit/reconcile a repo against canonical config |
| [vrg-dependabot-audit](dependabot-audit.md) | Fail on any open Dependabot alert |
| [vrg-github-repo-init](cli-tools-overview.md#vrg-github-repo-init) | Bootstrap a new managed repository |
| [vrg-upstream-refresh](cli-tools-overview.md#vrg-upstream-refresh) | Run the repo's upstream-refresh hook, check its path fence, and open a PR that merges itself |
| [vrg-branch-sweep](dev/branch-sweep.md) | Report, or with `--apply` delete, a repo's finished remote branches |
| [vrg-repo-status](cli-tools-overview.md#vrg-repo-status) | Show every worktree in the current repo, grouped by kind, the open PRs no worktree shows, the release lock, and what is pending release |
| [vrg-container-run](cli-tools-overview.md#vrg-container-run) | Run commands inside a dev container |
| [vrg-container-docs](cli-tools-overview.md#vrg-container-docs) | Preview/build MkDocs in a dev container |
| [vrg-container-build-command](cli-tools-overview.md#vrg-container-build-command) | Print the declared `[container].build-command` (CI consumption) |
| [vrg-container-system-packages](cli-tools-overview.md#vrg-container-system-packages) | Print the declared `[container].system-packages` (CI consumption) |
| [vrg-container-prefix](cli-tools-overview.md#vrg-container-prefix) | Print the `dev` or `prod` image prefix this repo resolves to (CI consumption) |
| [vrg-container-cache](cli-tools-overview.md#vrg-container-cache) | Manage the per-branch cached dev image |
| [vrg-scorecard](cli-tools-overview.md#vrg-scorecard) | Run OpenSSF Scorecard in a dev container with a GitHub App token |
| [vrg-generate-commands](cli-tools-overview.md#vrg-generate-commands) | Generate MQSC command methods |
| [vrg-host](dev/host.md) | Report, upgrade and pin the macOS host dependencies |
| [vrg-tooling-install](cli-tools-overview.md#vrg-tooling-install) | Install a vergil-tooling release, or any branch, tag or commit of it, on the host, locked to its commit's `uv.lock` |
| [vrg-issue-create](cli-tools-overview.md#vrg-issue-create) | Create an issue and link it under an epic in one step |
| [vrg-issue-read](cli-tools-overview.md#vrg-issue-read) | Print an issue's or PR's trusted content, or the trusted results of a search or list |
| [vrg-epic-create](cli-tools-overview.md#vrg-epic-create) | Create a top-level epic in its home repo |
| [vrg-epic-docs](cli-tools-overview.md#vrg-epic-docs) | Write an epic's Documents section |
| [vrg-checkpoint](cli-tools-overview.md#vrg-checkpoint) | Keep a workflow's stage checklist in a tracking issue's body |
| [vrg-epic-link](cli-tools-overview.md#vrg-epic-link) | Link a task under an epic as a native sub-issue |
| [vrg-epic-parent](dev/epic-parent.md) | Print a task's epic (its chain's head) and the epic's kind |
| [vrg-forge-issue](cli-tools-overview.md#vrg-forge-issue) | Read and write issues on the local Forgejo forge |
| [vrg-forge-pr](cli-tools-overview.md#vrg-forge-pr) | Open, show and await pull requests on the local Forgejo forge |
| [vrg-design-sources](dev/design-sources.md) | Write a task's design sources (its epic's spec and plan, without the plan's Evolution log) for a review |
| [vrg-epic-move](cli-tools-overview.md#vrg-epic-move) | Move a task under a different epic |
| [vrg-epic-rollup](cli-tools-overview.md#vrg-epic-rollup) | Close a finite epic once all its tasks are closed |
| [vrg-adhoc-epic](cli-tools-overview.md#vrg-adhoc-epic) | Ensure, archive or normalize a repo's ad-hoc epic |
| [vrg-epic-audit](cli-tools-overview.md#vrg-epic-audit) | Report epic/task drift and invariant violations for an org |
| [vrg-intake-create](cli-tools-overview.md#vrg-intake-create) | Capture an uncurated item into the intake queue |
| [vrg-intake-route](cli-tools-overview.md#vrg-intake-route) | Route an item between the intake, planning, ad-hoc and deferred epics |
| [vrg-security-record](dev/security-record.md) | Record a security finding as a private draft advisory with a neutral intake issue |
| [vrg-queue](cli-tools-overview.md#vrg-queue) | Read-only view of a standing queue |
| [vrg-roadmap](cli-tools-overview.md#vrg-roadmap) | Print the generated project roadmap |
| [vrg-activity-log](cli-tools-overview.md#vrg-activity-log) | Print the project activity log of recently closed issues |

## Container tools

Run inside dev containers launched by `vrg-container-run`.

| Tool | Purpose |
| ---- | ------- |
| [vrg-validate](cli-tools-overview.md#vrg-validate) | Unified validation driver (common + language-specific checks) |
| [repo-profile](lint/repo-profile.md) | Repository profile attribute validation (a `vrg-validate` common check, not a command) |
| [vrg-package](cli-tools-overview.md#vrg-package) | Build, install-test and index binary OS packages from `[package]` |
| [vrg-diagram](cli-tools-overview.md#vrg-diagram) | Render D2 diagram sources to SVG with the pinned D2 and layout; write a plan's task graph from its delivery table |
| [vrg-ci-resolve](cli-tools-overview.md#vrg-ci-resolve) | Resolve the repo's CI versions from the published version window |
| [vrg-npm-audit-gate](cli-tools-overview.md#vrg-npm-audit-gate) | Gate an `npm audit` report, honoring the repo's `.npm-audit-exceptions` |
| [vrg-npm-license-gate](cli-tools-overview.md#vrg-npm-license-gate) | Gate the licenses in `package-lock.json`, honoring the repo's `.npm-license-exceptions` |
| [vrg-sarif-filter](cli-tools-overview.md#vrg-sarif-filter) | Drop accepted-suppressed results from a SARIF file before upload |
| [vrg-semgrep-scan](cli-tools-overview.md#vrg-semgrep-scan) | Run a semgrep scan with language-resolved rulesets and write SARIF |
| [vrg-ecosystem-resolve](cli-tools-overview.md#vrg-ecosystem-resolve) | Resolve a language's package build and publish commands |
| [vrg-release-validate-inputs](cli-tools-overview.md#vrg-release-validate-inputs) | Validate release workflow inputs |
| [vrg-version-divergence](cli-tools-overview.md#vrg-version-divergence) | Fail when the head branch's version was not bumped |
| [vrg-freeze-refs](cli-tools-overview.md#vrg-freeze-refs) | Pin internal action references in workflow YAML to a release tag |
| [vrg-ci-evidence](cli-tools-overview.md#vrg-ci-evidence) | Harvest and bundle a release's CI evidence |
| [vrg-docs-stage](cli-tools-overview.md#vrg-docs-stage) | Stage the changelog, release notes, the hub's Repositories page and the member sites' hub header link into the docs build |
| [vrg-docs-patch-nav](cli-tools-overview.md#vrg-docs-patch-nav) | Add the release version pages to the `mkdocs.yml` nav |
| [vrg-docs-nav-check](cli-tools-overview.md#vrg-docs-nav-check) | Judge a built docs site's navigation against the org's navigation standard, with audit, coverage and merge modes for reports across a checkout or an org |
| [Markdown validation](lint/markdown-standards.md) | Markdownlint with bundled canonical config |

## Claude Code Hooks

| Hook | Purpose |
| ---- | ------- |
| [Claude Code Hook Guard](hooks/pre-commit.md) | `PreToolUse` guard that blocks raw `git` and `gh`, and agents' raw issue and PR content reads; also documents the `vrg-commit` branch checks |
