# Git Workflow

This is the single entry point for how we do git across every managed
repository. It covers the overall shape of the workflow, the two
enforcement layers that back it up, and the per-change cycle you walk
through from branching to finalization.

For per-tool detail, each `vrg-*` command has its own reference page.
For the rationale behind the worktree convention,
see [the worktree convention spec][worktree-spec].

## At a glance

```text
new issue  →  branch  →  commit  →  PR (auto-merge on)  →  merge on green  →  finalize
                  │         │        │                                             │
                  ▼         ▼        ▼                                             ▼
            feature/<N>  vrg-commit  vrg-submit-pr                           vrg-finalize-pr
```

- One issue per branch. Branch name encodes the issue number.
- `vrg-commit` builds standards-compliant commit messages. **Raw
  `git commit` is blocked.**
- `vrg-submit-pr` creates the PR with issue linkage. **Raw
  `gh pr create` is blocked.**
- Submitting is the decision to merge. `vrg-submit-pr` opens
  each PR against `develop` with GitHub auto-merge on, and GitHub
  merges it once its required checks pass (epic
  vergil-project/.github#1218). `develop` does not require a branch to
  be up to date, so ready PRs merge in parallel; `main` still does.
  Every repo allows auto-merge (`allow_auto_merge`), which the
  mechanized PRs on `automation/` branches use too (epics
  vergil-project/.github#1064 and #1168).
- The user agent submits and finalizes its own PRs into `develop`
  (epic vergil-project/.github#1384): after its merge review and
  `vrg-pr-workflow report-ready`, it runs `vrg-submit-pr` itself. That
  is its only way to open a PR or turn auto-merge on: raw
  `gh pr create` and `gh pr merge` stay denied. Releases and promotion
  stay with the human: `--release` is refused to every agent.
- `vrg-submit-pr` then always runs `vrg-finalize-pr`, which watches
  the PRs merge, then syncs `develop`, deletes the merged branches and
  their worktrees, prunes remote refs and validates `develop` once.

For parallel work on multiple issues, use the worktree convention
(below) — every session starts at the project root, each concurrent
agent gets its own worktree under `.worktrees/`.

## Branching model

Every repository's branching model is declared in `vergil.toml`
as `[project].branching-model`. Three models are supported:

| Model | Prefixes allowed | Typical use |
|---|---|---|
| `library-release` | `feature/*`, `bugfix/*`, `hotfix/*`, `chore/*`, `release/*` | Libraries / packages that cut versioned releases |
| `application-promotion` | `feature/*`, `bugfix/*`, `hotfix/*`, `chore/*`, `promotion/*` | Apps that promote through environments |
| `docs-single-branch` | `feature/*`, `bugfix/*`, `chore/*` | Docs-only repos |

Protected branches — `main`, `develop`, and (for `library-release`)
`release` — do **not** accept direct commits. All changes go
through PRs against the appropriate integration branch (typically
`develop`).

Work branches must include the issue number in the name:

```text
feature/42-add-caching
bugfix/101-fix-null-pointer
chore/256-bump-dependency-versions
```

Pattern: `^(feature|bugfix|hotfix|chore)/[0-9]+-[a-z0-9][a-z0-9.-]*$`.
`vrg-git` applies it when the branch is created (`worktree add -b`,
`checkout -b`, `switch -c`, `branch <name>`, and a `branch -c`/`-m` copy
or rename to an issue-branch name) and `vrg-commit` applies it again at
commit time. Listing, deleting and upstream forms of `vrg-git branch` are
not checked.

At creation, `vrg-git` also reads issue `<N>` from the current repo. It
refuses the branch when the issue is closed, or is an epic or archive
(an umbrella is never closed by a PR), or was not opened by a trusted
author (the trust layer's check; the refusal names the author's login
and when the issue was opened, never its text). It also refuses when the
issue or its author cannot be read, or no trusted-authors configuration
is present, so check `vrg-gh issue view <N>` works and retry.

The `release/*` and `promotion/*` prefixes are created by automated
workflows and are exempt from the issue-number rule.

### Scratch branches

A validation procedure that commits a change per step in a scratch worktree
of a repo other than the task's own uses a scratch branch:
`scratch/<owner>/<repo>/<N>-<slug>`. It names the task's full ref, with the
owner and repo of the repo the task lives in and `<N>` its issue number. The
owner and repo follow GitHub's rules, `<N>` is digits, and `<slug>` follows
the issue-branch slug rule.

A repo name that starts with `.` (such as `vergil-project/.github`) cannot
appear as is, because git forbids a ref component that starts with `.`. Its
leading dot is written as `%2E` instead, so the branch for task 1919 in
`vergil-project/.github` is `scratch/vergil-project/%2Egithub/1919-<slug>`.
The encoded form is accepted only as an upper-case `%2E` followed by the
normal repo characters; a raw leading dot is malformed. Ordinary repo names
keep the plain form. A repo or slug that git would refuse in a ref, one
containing `..` or ending in `.lock` or `.`, is malformed too, and the check
applies to the decoded repo name as well as the encoded branch text.

Scratch branches are for local, never-pushed scratch commits only. `vrg-commit`
accepts a well-formed scratch branch under any branching model, and refuses a
malformed one with the expected format. No issue is looked up for a scratch
branch, and it is not subject to the issue-branch checks. `vrg-git` refuses a
malformed `scratch/` name when a branch is created.

`deps/update-<version>` is the branch `vrg-update-deps` (and the
`vrg-release` `update-deps` stage) creates for a dependency update. It
is not one of the branching-model prefixes, so `vrg-commit` refuses to
commit on it. That is deliberate: only the driver commits there, and it
runs `git commit` itself rather than going through `vrg-commit`. Any
manual change goes on a fix branch, described next.

When a dependency update fails, its fix task's branch follows the
issue-number rule but starts from the failed update:
`chore/<fix-issue>-dep-update-<version>`, cut from
`origin/deps/update-<version>`. See
[When the dependency update fails](releasing.md#when-the-dependency-update-fails).

## Two enforcement layers

The branching, commit, and PR rules are enforced by two distinct
mechanisms. Both exist; they complement each other.

| Layer | Where it runs | Catches |
|---|---|---|
| **Claude Code hook guard** | `.claude/hooks/guard.sh` checked into each repo; wired via `.claude/settings.json` as a `PreToolUse` hook on the `Bash` matcher. Delegates to `vrg-hook-guard` (regex-based detection of raw `git`/`gh` commands, and of agents' raw `vrg-gh` content reads). The five branch/context checks live in `vrg-commit` itself. | Raw `git` commands blocked • raw `gh` commands blocked • agents' raw `vrg-gh` reads of issue and PR content blocked, naming `vrg-issue-read` • `vrg-commit` additionally checks: detached HEAD, protected branches, branch prefix, issue number |
| **Plugin PreToolUse hooks** | Delivered by the [`vergil-claude-plugin`](https://github.com/vergil-project/vergil-claude-plugin). Fires on Claude Code's `Bash`/`Write`/`Edit` tool invocations. | Raw `git commit` (forces `vrg-commit`) • Raw `gh pr create` (forces `vrg-submit-pr`) • commits originating from outside `.worktrees/*` on repos that have adopted the worktree convention • heredoc syntax in CLI args • associative-array bashisms |

**Why both?** The hook guard catches all raw `git`/`gh` commands
at the Claude Code tool level. The plugin catches additional
patterns (heredocs, worktree convention enforcement) that the
hook guard does not cover. Together they close the loop.

**Raw `git` is decided from its target.** The hook guard refuses raw `git`
aimed at a Vergil-managed repository and allows it aimed at a directory
with no `vergil.toml` above it, such as a forge checkout. It reads the
target from two plain forms: `git -C <path> ...` (the first `-C`), and a
single leading `cd <path> &&` before the `git` command. A leading `~` is
expanded, a relative path is resolved against the session's working
directory (or the `cd` target), and symlinks are resolved before the
`vergil.toml` walk. Any other form, or a path that does not exist, is
decided from the session's working directory, so it stays refused in a
Vergil repository. Raw `gh` is refused wherever the session's working
directory is Vergil-managed, whatever precedes it. The guard is accident
protection, not a security boundary; branch protection, required checks, the
merge model and token scope are the boundary. See
[Security Boundaries](security-boundaries.md#the-hook-guard-is-accident-protection).

**A forge clone refuses GitHub item operations.** When a clone's `origin` is on
the local forge, the GitHub copy of its repositories is not the live one. The
refusal is at the first GitHub call, in `_gh_env` in `lib/github.py`, which
every `gh` wrapper reaches. The two callers that run `gh` without `_gh_env`,
`vrg-gh` (its `_run_gh`) and the package index collector, run the same check
first, so they refuse too. Entering a `target_org` context alone makes no
GitHub call and is not refused, so a forge-aware path runs through the forge:
`vrg-issue-read` and `vrg-checkpoint` read and write the forge there. A tool
with no forge path yet (`vrg-epic-*`, `vrg-issue-create`, `vrg-intake-*`,
`vrg-queue`, `vrg-ruling*`, `vrg-scope-change`, `vrg-design-round` and the rest)
is refused when it calls GitHub. The error names `vrg-forge-issue` for issues
and `vrg-forge-pr` for pull requests. `vrg-epic-docs` and `vrg-agent-audit` refuse by name before any GitHub call
instead, and `vrg-design-approval` posts its approval on the forge through the
forge client, as the human's forge login;
`vrg-design-guard` judges a forge-hosted `.github` on the forge. Only `origin` counts, so a `github`
remote beside a forge `origin` is still refused. The release-time tools read
GitHub on purpose and stay allowed: `vrg-release` and every `vrg-release-*`
tool except `vrg-release-group`, `vrg-ci-evidence` and `vrg-docs-stage`
(`forge_clone_allows` in `lib/github.py` is the allow-list). `vrg-release-group`
is refused, since a coordinated release group is GitHub-only (spec section 7.11,
G13), and `vrg-security-record` is refused with a message that names the forge
record instead: an ordinary issue labelled `security`, created with
`vrg-forge-issue create --label security` (spec section 7.3).

For the hook guard detail, see the
[Claude Code Hook Guard reference](../reference/hooks/pre-commit.md).
For every check and where it runs, see the
[Validation Matrix](validation-matrix.md).
For the plugin hook detail, see
[vergil-claude-plugin/docs → Hooks](https://github.com/vergil-project/vergil-claude-plugin/blob/develop/docs/site/docs/hooks/index.md).

## Developing a change

Every change follows this path, whether or not other work is running
in parallel.

### 1. Create a worktree on a new branch

From the project root:

```bash
vrg-git fetch origin
vrg-git worktree add -b feature/42-add-caching \
  .worktrees/issue-42-add-caching origin/develop
cd .worktrees/issue-42-add-caching
```

`vrg-git` checks the branch name and the worktree directory when it
creates them, so name both correctly now. The directory must be
`.worktrees/issue-<N>-<slug>`, matching the branch
`<type>/<N>-<slug>`. See [Parallel work with worktrees](#parallel-work-with-worktrees)
for why every change gets its own worktree.

### 2. Commit with `vrg-commit`

```bash
vrg-commit \
  --type feat \
  --scope cache \
  --message "cache computed results" \
  --body "Adds an LRU cache to the computation pipeline..."
```

`vrg-commit`:

- Validates the commit type against conventional-commit standards
  (`feat`, `fix`, `docs`, `style`, `refactor`, `test`, `chore`, `ci`,
  `build`).
- Adds no AI `Co-Authored-By` trailer: AI co-author attribution is
  not used, and Claude Code's own attribution is turned off in
  `.claude/settings.json` (#3200).
- Invokes `git commit` under the hood after all checks pass.

**Multi-line bodies go in a file**, not a heredoc. The plugin blocks
heredocs in CLI args because they cause escaping bugs:

```bash
vrg-commit --type feat --scope cache --message "…" --body "$(cat /tmp/body.txt)"
```

See the [vrg-commit reference](../reference/dev/commit.md) for the
full flag list.

### 3. Submit the PR with `vrg-submit-pr`

```bash
vrg-pr-workflow report-ready --issue 42 \
  --title "feat(cache): add LRU cache to pipeline" \
  --summary "Add an LRU cache to the pipeline" \
  --notes "$(cat /tmp/pr-notes.txt)"
vrg-submit-pr
```

`report-ready` records the PR metadata, and `vrg-submit-pr`, run from
the worktree with no arguments, submits what it recorded. Its
`--issue`/`--summary`/`--title` mode is the human's emergency path,
refused to agents.

`vrg-submit-pr`:

- Runs the merge-review gate (see the
  [reference](../reference/dev/submit-pr.md#the-one-submit-path)), then
  pushes the current branch to `origin`.
- Constructs a standards-compliant PR body with issue linkage,
  auto-selecting `Closes #42` for a managed task (so it closes on
  merge) or `Ref #42` for a legacy issue. `Fixes`/`Resolves` are
  not accepted. An epic's documentation-task PR also closes the
  epic's planning issue (see
  [the planning issue of a docs task](../reference/dev/submit-pr.md#the-planning-issue-of-a-docs-task)).
- Creates the PR via `gh pr create` under the hood, against `develop`
  only.
- Runs the provenance check, then turns GitHub auto-merge on, pinned to
  the pushed head. The one PR path works the method out from the PR:
  squash for a single-issue PR, rebase for a batch PR, a merge commit for
  a back-merge or a dependency-update PR.
- Always runs `vrg-finalize-pr` on the PR (see step 5), so it returns
  only once the PR has merged or cannot merge.
- Refuses while a release holds the repository's lock: it pushes nothing, opens no PR and exits 7, naming the release (its holder, version, stage and health). `--wait-for-release` waits for the lock to clear instead, within `$VRG_FINALIZE_DEADLINE`, then goes on; a wait that outlasts the deadline exits 6. See [The release lock](../reference/dev/submit-pr.md#the-release-lock).

See the [vrg-submit-pr reference](../reference/dev/submit-pr.md).

A PR already open when a release takes the lock is left unarmed, and the merge watch (`vrg-finalize-pr`, `vrg-pr-await`) shows it as held by the release and keeps waiting. At its deadline the watch exits 6, `held by release`, which is not a failure: re-run `vrg-finalize-pr <PR URL>` from the main clone. The release re-arms the PR when it unlocks. Every push to an open PR's branch, a fix or a rebase, goes through `vrg-submit-pr --push` (`--force-with-lease` for a rebased head), which judges the new head before it pushes; it exits 7 too while a release holds the lock. See [Agents during a release](releasing.md#agents-during-a-release).

!!! note "Agent handoff and the post-report-ready freeze"
    In an agent session, the agent submits its own PR. Once the
    committed branch is green, the agent first runs the
    [merge review](merge-review.md), the pre-PR judgement check, and
    carries its eligibility line into the PR notes. The agent then
    runs `vrg-pr-workflow report-ready`, which pushes the branch to origin
    (setting upstream) and then records the PR metadata in
    `.vergil/pr-workflow.json`, and then runs `vrg-submit-pr` itself.
    No separate push is needed. Any push failure fails `report-ready`
    with nothing recorded, as does a branch with no commits ahead of its
    base. That includes GitHub refusing the push for `.github/workflows/**`
    changes: the App lacks `workflows: write` in the repository's
    installation, and the human must accept that permission on the
    installation before the push can succeed. Recording ready **freezes the branch**: `vrg-commit`
    and the `vrg-git` push path refuse further commits/pushes on it,
    because a task is exactly one PR and more work is a new follow-up
    issue. One push stays allowed: an explicit push of the branch while
    HEAD is still exactly the reported commit, which publishes it without
    advancing it. Correcting the PR prose (re-running `report-ready`) is still
    allowed — its push is a no-op while the branch is on origin at the
    reported commit, and it refuses a HEAD that has drifted past that
    commit; deliberately reopening the branch needs
    `vrg-pr-workflow unfreeze`. `vrg-git`'s local rewrites (`reset`,
    `clean`, a pathspec `checkout`, `rebase -i --autosquash`) are refused
    on a frozen branch too. The freeze lifts when the agent's own
    `vrg-submit-pr` opens the PR, so its `pr-repair` can then push
    fixes and rebase the open PR, each new head through
    `vrg-submit-pr --push` (`vrg-git` refuses a plain push to an open
    PR's branch). See the tool's entry in the
    [CLI Tools Overview](../reference/cli-tools-overview.md#vrg-pr-workflow).

!!! note "Batch PRs: several issues, one PR"
    A batch is the unit of release. An agent may implement 2 to 20 issues
    of one epic on one branch and hand them off as one PR (epic
    vergil-project/.github#1019). Work that must ship together is batched
    for correctness: tasks that must ship together but are submitted apart
    let a release carry partial work. Over-batching is only a throughput
    cost, since a batch is built serially on one branch and gets one CI run.
    So batching is not an optional saving, and the batch's size is not a
    correctness concern: there are no PR size guidelines. The one size limit
    is the hard ceiling of 20 issues, which refuses a runaway list.

!!! note "Batch PRs: building and handing off a batch"
    `vrg-pr-workflow batch-start` checks the batch's hard rules and records
    the ordered list and a fixed base. Each issue gets one commit, its
    subject ending in `(#N)`; later changes to it are made with
    `vrg-commit --fixup` and folded in with `vrg-git rebase -i --autosquash`.
    `report-ready` names every issue in order (`--issue` repeated),
    `vrg-submit-pr` writes one `Closes` line per issue and turns the PR's
    auto-merge on with the rebase method, so `develop` gets one commit and
    one changelog entry per issue. Each stage re-checks one commit per
    issue. The
    [worktree convention](https://github.com/vergil-project/vergil-tooling/blob/develop/docs/specs/worktree-convention.md#batches)
    names the batch's worktree and branch, and the
    [`vrg-pr-workflow` entry](../reference/cli-tools-overview.md#vrg-pr-workflow)
    lists the rules.

!!! note "Release groups: the minimum that must ship together"
    A **release group** is a set of tasks of one development epic (or of
    one proxy epic) that must ship in one PR. Planning in `epic-create`
    names each group (an ID such as `G1`), its members in build order, and
    a dependency chain listed bottom up. A task in no group is standalone.
    Every member is a code task in one repo, is open, and has no
    dependency path to another member through a task outside the group,
    and a group sits wholly between deployments. Groups are refused in
    ad-hoc, management and queue epics (intake, planning and deferred). A
    group has at least 1 and at most 20 members; a one-member group takes
    the single-issue PR path. The tooling enforces only this minimum. Anything above it, such as
    other tasks or groups in the same batch, is a throughput judgment left
    to `epic-implement`. The whole-group rule: a PR that holds any member
    of a group holds every member. It is enforced at `batch-start`,
    `report-ready`, `batch-check`, and on every path of the one PR path
    into `develop` (every mode of `vrg-submit-pr`, every re-arm, and every
    push to an open PR). A single-issue PR of a grouped task is refused,
    naming the group and the missing members. The coordinated-release guard
    applies on the same paths: a PR that closes a task whose `Coordinated
    release:` line names a coordinated release task is refused, naming that
    task and the repo's owner, unless the repo's ownership record names that
    task. Members appear in the batch
    in the group's build order, and a batch may also hold other whole
    groups and standalone tasks. `vrg-gh pr edit` refuses any body change
    that adds, removes or changes a `Closes` or `Ref` line of a PR into
    `develop`, so the PR's closing lines stay as checked.

!!! note "Release groups: changing membership"
    Membership is changed with
    [`vrg-release-group`](../reference/cli-tools-overview.md#vrg-release-group)
    and is open from planning until `batch-start`. After the batch has
    started, a change stops for the human: use `--at-batch-stop` at a batch
    stop. From `report-ready` of the batch that holds the group until its
    PR merges or is closed, the group is frozen. To change it then, take the
    PR back first with `vrg-pr-workflow unfreeze`, and close the PR after.
    Closing a member without a merge is a break, repaired by a recorded
    change that removes it. Membership is recorded on the epic, as
    described in [Epics](../standards/github-issues.md#release-groups).

!!! note "Release groups: batch stops"
    A batch stop extracts a set with
    `vrg-pr-workflow batch-extract --issue N [--issue M ...]`. It refuses,
    naming the group, when the set would split a release group. `--check`
    makes the same judgment and writes nothing: it prints
    `{"ok","split","remaining"}` and exits 0 when the set is ok, 1 otherwise.
    Moving whole groups (by extract, handoff, or unbatch of whole groups and
    standalone tasks) is allowed and is not a group change.

!!! note "Release groups: one driver per epic"
    "Started" means a batch marker, kept locally in the driver's main clone,
    exists for a member. So `vrg-release-group` must run from the main clone
    of the members' repo. The "Started" check relies on **one `epic-implement`
    driver per epic**, run in one place (a local host or a cloud session) and
    kept so by the human. No tooling locks this. If two drivers ran one epic,
    the whole-group rule would still refuse a batch that is not its whole
    group.

!!! note "Review after a rewrite"
    Any change to a batch commit makes that commit, and every later commit,
    due for a fresh [merge review](merge-review.md) before handoff, and
    before `pr-repair` pushes a fix after submit. That covers a fold into the
    commit and a rebase that changes its patch. A batch commit's
    merge-review record covers that commit alone, with its `fixup!` commits
    folded in, from the commit's parent; no other issue's commit is in it.
    The gate still walks the batch's commits as a chain, so a change to one
    commit leaves every later one due for review. A clean rebase changes no commit's own diff and voids
    nothing. Before `report-ready`, run `vrg-pr-workflow batch-gates
    [--json]` in the batch worktree. It reports each commit as covered or
    UNCOVERED, writes nothing, and exits 0 only when every commit is covered.

!!! note "Cloud (off-platform) agents: same handoff, over GitHub"
    A cloud x86 VM shares no disk with the Mac, so `report-ready`
    **always** also mirrors the ready-state onto the reserved relay ref
    `refs/vergil/pr-workflow/<branch>`. A cloud agent therefore does
    PR-development end-to-end — implement, push the branch, `report-ready`
    — exactly like a Lima agent, but stops there: a cloud session does
    not submit (the relay path refuses agents), and the human submits
    from the Mac worktree-free with `vrg-submit-pr <branch> [<branch> …]` (see the
    [reference](../reference/dev/submit-pr.md#relay-branch-mode-cloud-to-mac-handoff)).
    The relay ref is world-readable on a public repo, so keep secrets out
    of the `report-ready` title/summary/notes.

### 4. The PR merges on green

Review happens before submit, in the agent's [merge review](merge-review.md),
and `vrg-submit-pr`'s gate refuses a change no merge-review record (or
merge-review exemption the human approved) covers. Once the PR's required
checks pass, GitHub merges it, with no human step. A review comment
after submit does not hold the merge; the agent's `pr-repair` handles it,
and fixes a failing check or a conflict while the PR is open. To stop a
merge, turn the PR's auto-merge off.

### 5. Finalize with `vrg-finalize-pr`

`vrg-submit-pr` always runs this for you. Run it by hand after a fix to
a PR that did not merge, or to settle `develop` after something merged
on GitHub:

```bash
vrg-finalize-pr <PR>[,<PR>…]   # watch the PRs merge, then settle develop
vrg-finalize-pr --cleanup-only # settle develop with no PRs
```

Once at least one PR has merged, this:

- Switches back to the integration branch (`develop`) and
  fast-forwards it, under a checkout lock that keeps two runs from
  cleaning up the same checkout at once.
- Deletes each merged local feature branch and removes its worktree,
  along with the branch's PR-workflow relay ref
  (`refs/vergil/pr-workflow/<branch>`).
- Prunes stale remote-tracking refs and sweeps any orphaned relay ref
  whose branch is gone.
- Runs one validation via `vrg-container-run` to catch any regression
  the merges introduced.
- Reports the CD run of the synced head, without waiting on it
  (`--wait-cd` waits).

A Stop hook in the plugin will remind you if you try to end the
session with an unsubmitted or unfinalized PR still dangling.

A merged worktree the sweep cannot remove (a dirty tree, or a reused
branch name with unmerged commits) is not deleted silently —
`vrg-finalize-pr` surfaces it **prominently after the pipeline** so it
is impossible to miss, and `vrg-repo-status` counts it under
**needs-attention** rather than hiding it as active. When the only dirt
is un-gitignored build/validation output, `--clean-dirty` clears it
after confirmation; better still, gitignore that output so the worktree
sweeps automatically.

See the [vrg-finalize-pr reference](../reference/dev/finalize-pr.md).

### On a forge clone

When `origin` is on the local Forgejo forge, the same steps run against the
forge, and the human merges the PR there:

- **Submit:** `vrg-submit-pr` runs the gates and opens the PR on the forge
  with no auto-merge. `--release` and the branch arguments are refused. A new
  branch is pushed with `vrg-git`, then submitted from its worktree. A fix to
  an open PR's branch goes through `vrg-submit-pr --push` from its worktree,
  judged the same way as on GitHub, except that the coordinated-release guard
  is GitHub-only (see [Push mode](../reference/dev/submit-pr.md#push-mode-a-new-head-for-an-open-pr)).
- **Merge:** nothing merges by itself. The human merges the PR on the forge,
  or closes it to stop it.
- **Finalize:** `vrg-finalize-pr` waits for the human's merge, closes the
  PR's `Closes` issues that the forge left open, and settles `develop` as
  above. It skips the security advisory sync, since security records are
  issues on a forge, and the CD run check, since a forge has no CD workflow run.
- **Await:** `vrg-pr-await <PR>` waits the same way. Exit 0 is a merge, exit
  1 is a closed PR or one still open at the deadline, and exit 2 is any
  error, such as a forge read that failed.

## Parallel work with worktrees

The main worktree at the project root stays on `develop` and is
read-only for source; ignored scratch anywhere in the main clone's
`build/` is allowed, with `build/.vergil-state/` the namespace for
agent state that must survive a session and `build/tmp/` for scratch
that can be deleted once nothing is using it (rule 3 of
[the worktree convention][worktree-spec]). Every
change happens in its own worktree under `.worktrees/`, on its own
branch. This lets several agents work in the
same repository at once, and lets you start a second issue before the
first is merged.

For the full spec (rationale, trust model, failure modes, memory-path
implications), see
[the worktree convention][worktree-spec].
This section is the user-level "how to."

### What enforces it

Once `.worktrees/` exists in the project root:

- `vrg-git checkout` and `vrg-git switch` refuse to move the main
  worktree onto a work branch.
- `vrg-commit` refuses a work-branch commit made from the main
  worktree.
- `vrg-git worktree add` refuses a worktree outside `.worktrees/`, or
  one whose directory name does not match its branch.

`vrg-github-repo-init` adds `.worktrees/` to the managed `.gitignore`
block, so worktrees never show up as untracked files.

### Creating a worktree for an issue

From the project root:

```bash
vrg-git fetch origin
vrg-git worktree add -b feature/42-add-caching \
  .worktrees/issue-42-add-caching origin/develop
```

Directory layout:

```text
<project-root>/                           ← session starts here
  .git/
  CLAUDE.md, src/, docs/, …               ← main worktree (develop)
  .worktrees/                             ← gitignored, local-only
    issue-42-add-caching/                 ← your worktree, on feature/42-…
    issue-101-fix-npe/                    ← another agent's worktree
```

### Launching a session with a worktree assignment

**Always start the Claude Code session at the project root**, not
inside the worktree. The session's initial CWD determines the memory
slug; starting inside a worktree creates a separate memory silo and
loses shared project context.

Then give the agent the canonical prompt. The template is the
[Agent prompt contract](https://github.com/vergil-project/vergil-tooling/blob/develop/docs/specs/worktree-convention.md#agent-prompt-contract)
in the worktree convention, which each repo's CLAUDE.md links to;
filled in, it reads:

```text
You are working on issue #42: Add LRU cache to pipeline.

Your worktree is: <project-root>/.worktrees/issue-42-add-caching/
Your branch is:   feature/42-add-caching
Your scratch is:  <project-root>/build/tmp/agents/42/

Rules for this session:
- Keep your shell's working directory in the main clone,
  <project-root>. Reach the worktree only through
  `vrg-git -C <worktree> <command>`, subshells `(cd <worktree> && ...)`,
  or absolute paths.
- For Read / Edit / Write tools, use the absolute worktree path.
- Do not edit files at the project root. The main worktree is
  read-only for source — all changes flow through your worktree on
  your feature branch. Ignored scratch in the main clone's build/
  is allowed (rule 3 of the worktree convention).
- Run validation in a subshell:
  `(cd <worktree> && vrg-container-run -- vrg-validate)`.
- Use only your scratch directory for temporary files; other agents
  run in parallel.
```

The shell stays in the main clone so that finalize removing the
worktree never leaves the shell in a deleted directory; see
[Keep the shell in the main clone](https://github.com/vergil-project/vergil-claude-plugin/blob/develop/skills/issue-implement/SKILL.md#keep-the-shell-in-the-main-clone).

### Cleanup after merge

`vrg-finalize-pr` removes the finalized branch's worktree when it lives
under the canonical `.worktrees/` directory, so cleanup is normally
automatic. To remove one by hand, from the project root:

```bash
vrg-git worktree remove .worktrees/issue-42-add-caching
vrg-git branch -D feature/42-add-caching   # usually already deleted
vrg-git fetch --prune                      # usually already pruned
```

`vrg-git branch -D` deletes a branch only when its upstream is gone or
is an integration branch, and never deletes a protected branch.

## Releasing

Release flow is covered in its own guide:
[Releasing](releasing.md).

High-level summary:

1. Accumulate feature PRs on `develop`.
2. Run `vrg-release` from the root checkout. It creates the tracking
   issue and the `release/<version>` branch, generates the changelog,
   merges the release PR to `main`, waits for CD to tag and publish,
   merges the version bump back to `develop`, moves the rolling `vX.Y`
   tag, and cleans up.
3. It then runs the dependency update on the new `develop` version,
   opening a `dependency-update` PR when anything changed, and the
   repo's install. If the update's validation or merge fails, the PR
   stays open with a fix task, and the next release refuses to start
   until it is dealt with.
4. Last, it posts a `Released:` record on every issue the release
   closes and closes the tracking issue. Any failed stage leaves the
   issue open, and `vrg-release --resume` finishes the release.

## Adoption for a new repo

`vrg-github-repo-init` creates a new managed repository, or adopts
an existing one with `--adopt`, and writes every managed file in its
canonical form: `vergil.toml`, `CLAUDE.md` (the packaged template
region, including its "Worktrees" section), `.claude/settings.json`,
`.claude/hooks/guard.sh`, the managed `.gitignore` block (including
`.worktrees/`) and the GitHub workflows. Two guides cover it:

- **[Getting Started](../getting-started.md)** — the quickstart.
- **[Consuming Repo Setup](consuming-repo-setup.md)** — full
  walkthrough with rationale, CI configuration, plugin details,
  and troubleshooting.

## Troubleshooting

### A hook blocked me. Which one, and why?

The hook that fired will print a reason. Common signals:

| Message fragment | Source | What to do |
|---|---|---|
| `"Raw git commit is blocked. Use vrg-commit"` | plugin | Use `vrg-commit` with the appropriate flags |
| `"Raw gh pr create is blocked. Use vrg-submit-pr"` | plugin | Use `vrg-submit-pr` |
| `"Heredoc syntax (<<EOF) is blocked"` | plugin | Write your multi-line content to a `/tmp/…` file, pass it via `$(cat <file>)` or `--body-file` |
| `"Commits must originate from inside .worktrees/<name>/"` | plugin (on repos that have adopted the worktree convention) | Create a worktree for your work and `cd` into it |
| `"Commits on protected branch \"develop\" are blocked"` | plugin or vrg-commit | Create a feature branch with the issue number in its name |
| `"direct commits to protected branches are forbidden"` | vrg-commit | Same — you're on `develop`/`release`/`main` directly |
| `"branch name must use {prefixes}"` | vrg-commit | Rename the branch to `feature/42-<slug>` or similar |
| `"branch name must include a repo issue number"` | vrg-commit | Add the issue number to the branch name |
| `"detached HEAD is not allowed for commits"` | vrg-commit | Create a named branch before committing |

### My plugin cache is stale

If you're running an old version of a hook, refresh and verify the plugin
on the host and every agent VM with `vrg-host plugins` and
`vrg-vm update --all`, in a human shell, then restart Claude Code (see
[Switching an existing machine](consuming-repo-setup.md#switching-an-existing-machine)
and
[Pick the move up on each machine](releasing.md#pick-the-move-up-on-each-machine)).
They verify only the marketplace repo and ref, which is `v2.1` before and
after a release, so confirm the installed version on each machine with
`claude plugin list --json`. The plugin README's
[Update section](https://github.com/vergil-project/vergil-claude-plugin#update)
describes the same pick-up of a release or a rollback, and its
[Verify the update](https://github.com/vergil-project/vergil-claude-plugin#verify-the-update)
subsection gives that check. Do not use the in-session
`/plugin marketplace update` and `/reload-plugins` pair instead: it does not
switch a changed `ref` and checks nothing.

## Related

- [Validation Matrix](validation-matrix.md)
  — every check and where it runs
- [Claude Code Hook Guard](../reference/hooks/pre-commit.md)
  — hook guard and `vrg-commit` check reference
- [Worktree convention spec][worktree-spec]
  — rationale, failure modes, trust model
- [Releasing](releasing.md) — release workflow detail
- [vergil-claude-plugin — Hooks][plugin-hooks]
  — plugin hook reference

[worktree-spec]: https://github.com/vergil-project/vergil-tooling/blob/develop/docs/specs/worktree-convention.md
[plugin-hooks]: https://github.com/vergil-project/vergil-claude-plugin/blob/develop/docs/site/docs/hooks/index.md
