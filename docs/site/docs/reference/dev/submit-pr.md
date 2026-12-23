# vrg-submit-pr

**Installed as:** `vrg-submit-pr` (Python console script)

**Source:** `src/vergil_tooling/bin/vrg_submit_pr.py`

Opens standards-compliant pull requests against `develop` with GitHub
auto-merge on, then always runs one
[`vrg-finalize-pr`](finalize-pr.md) over them, which watches them merge
and settles `develop` once (epic vergil-project/.github#1218). Submitting
a PR is the decision to merge it: GitHub merges it once its
required checks pass. Has three modes:

- **Template mode** (no arguments): the normal path. Reads
  `.vergil/pr-workflow.json` (the oracle state file the agent records
  with `vrg-pr-workflow report-ready`), lists the PR in the selection
  table, pushes the branch and opens the PR. From the repo root,
  `--all` and `--select` submit several ready worktrees at once.
- **Relay branch mode** (positional `<branch> [<branch> …]`): the Mac
  side of the cloud→Mac relay handoff (issue #2368). Opens PRs for
  branches that are **already on origin, worktree-free**: each branch's
  ready-state is resolved from a local worktree's `pr-workflow.json` when
  one exists, else fetched from the relay ref
  `refs/vergil/pr-workflow/<branch>` that `report-ready` always pushes.
- **CLI mode** (`--issue/--summary/--title`): direct invocation for
  human emergency use. It stays single-issue.

It also has a [push mode](#push-mode-a-new-head-for-an-open-pr)
(`--push`), which opens no PR: it pushes a new head to the branch of an
open PR, judged before it is pushed.

!!! warning "Who may submit"
    The user agent may submit in template mode (with `--all`/`--select`
    from the repo root), after it records the PR metadata with
    `vrg-pr-workflow report-ready` (epic vergil-project/.github#1384),
    and may push a new head to its open PR with `--push`.
    The CLI mode, the relay branch mode and `--release` are refused to
    every agent identity, and the audit agent is refused outright.
    Releases and promotion stay with the human.

## Prerequisites

When running inside a dev container, `GH_TOKEN` must be set so `gh` can
authenticate. The
[Getting Started prerequisites](../../getting-started.md#prerequisites)
cover `gh auth login` and how `GH_TOKEN` flows through to the
container.

## Usage

```bash
# Template mode (normal): from the repo root or inside the worktree
vrg-submit-pr [--all | --select TOKENS] [options]

# Relay branch mode (cloud handoff): worktree-free, from the main worktree
vrg-submit-pr <branch> [<branch> …] [options]

# CLI mode (emergency): from inside the worktree
vrg-submit-pr --issue NUMBER --summary TEXT --title TEXT [options]

# Push mode: from the worktree of an open PR's branch
vrg-submit-pr --push [--force-with-lease]
```

## The one submit path

Every mode gates its PRs and prints **one** table of the whole
selection, then opens each PR in turn. There is no confirmation prompt
and no PR-body preview (vergil-tooling#4744): the arguments already
chose the selection, and each body is on its opened PR:

1. Run the **merge-review gate**: fetch `origin/develop` and check that
   the change from it to the head is covered by a merge-review record or
   a merge-review exemption the human approved, matched by the change's
   fingerprint, on its task issue (on a batch, on each issue for its own
   commit, or on any issue for the whole change). It runs on every
   submission, the human's included, and nothing skips it. A change it
   does not cover fails that PR's submit with the reasons, with nothing
   pushed and no PR opened. For a batch PR, then re-check its rules (see
   [Batch PRs](#batch-prs-one-pr-closing-several-issues)).
2. Push the branch, in the modes that push.
3. Hold origin's tip to the head the PR must open at, then open the PR
   with `gh pr create` and record the submission. `gh pr create` is
   never retried blindly, since GitHub can open the PR and still return
   an error. After a failed attempt submit looks for an open PR from the
   branch into the base. It adopts one only when it has the same head
   branch (in this repository), base, title and head commit, and carries
   on as for a PR it just opened. Any other open PR fails the submit,
   naming the PR. With none open, a transient error is retried with
   backoff and any other error fails the submit.
4. Run the **provenance check**. A violation always fails that PR's
   submit and leaves its auto-merge off; there is no override. A check
   that cannot run is a failed submit too.
5. Turn **auto-merge** on, pinned to that head (`expectedHeadOid`): the
   method the one PR path works out from the PR: **squash** for a
   single-issue PR, **rebase** for a batch PR, **merge** for a back-merge
   or a dependency-update PR.
   When GitHub refuses because the PR can already merge, submit merges
   it directly with the same method and head, and says so. When either
   write returns an error, submit reads the PR back first: auto-merge on
   with that method, or the PR merged at that head, means the write
   landed (a retry after a lost response), and counts as done.

   When the base branch moved through every retry of the one PR path
   (another PR merged into `develop` while it tried), GitHub refuses the
   arm and nothing lands. That is not a failed submit: the PR stays open
   with auto-merge off, submit counts it as opened and prints
   `<PR URL>: the base branch moved and GitHub refused the arm after its
   retries (...); the finalize watch will re-arm it`, and the chained
   finalize watch re-arms it (see
   [Under the release lock](finalize-pr.md#under-the-release-lock)). A
   base that keeps moving makes the watch fail loudly, after five such
   refusals in a row.

Submit **never rebases a branch**: rebasing before handoff is the
agent's job, and `develop` does not require a branch to be up to date,
so ready PRs merge in parallel. A PR whose submit fails is named, with
its reason, in a summary printed at the end, and the other PRs go on:
nothing is fail-fast, since one PR no longer waits on another.

### Output

The selection table, any refusal and `--dry-run` print plainly. The
table has one row per PR, with its issues and their linkage, its branch
and its title:

```text
Submitting 2 PRs to develop:
  ISSUES           BRANCH                         TITLE
  Closes #4709     feature/4709-submit-pr-rollup  feat(submit): run the submits as a rollup
  Closes #20, #21  feature/20-batch-docs          docs: batch of fixes
```

A dry run prints the table and what would follow, and opens nothing.
Then the steps above run as a
progress rollup, as in [`vrg-release`](release.md) (issue #4709): **one
stage per PR**, named after its branch. On a terminal the active stage
shows a spinner and a rolling window of its output, then collapses to
one line with its mark, its duration and what it did; piped, each stage
prints in full (`--output-format` and `--output-window` choose, as for
the other progress commands, and are passed on to the chained
`vrg-finalize-pr` when given). Every step's output goes to
`.vergil/vrg-submit-pr-<stamp>.log` in the main worktree. The run's first line of output, and the log's first
line, name the installed vergil-tooling version
(`vrg-submit-pr: vergil-tooling <version>`), so a run can be tied to the
release that made it. The summary points at the log:

```text
✓ feature/4709-submit-pr-rollup  1.8s — PR #123 auto-merge on (squash, pinned to 9f8e7d6c5b4a)
✓ feature/4710-other  1.2s — PR #124 merged directly (squash)
✗ feature/4711-batch  0.9s — no PR opened: pushing 'feature/4711-batch' to origin failed.
─────────────────────────────────────────────
✗  failures:
   feature/4711-batch — no PR opened: pushing 'feature/4711-batch' to origin failed.

vrg-submit-pr completed with errors  (total: 00:03)
PipelineError: 1 stage failed (feature/4711-batch)
   full log → /path/to/repo/.vergil/vrg-submit-pr-20261118-194502.log
```

A PR that fails after it opened says so (`PR #123 opened, submit
failed: …`). An unexpected error (a bug rather than a failed PR) stops
the rollup: the PRs after it are marked not attempted, and the error is
raised once the summary is printed. The chained `vrg-finalize-pr` then
prints its own rollup, and the failed submits are named again after its
report.

PRs are opened against **`develop` only**. A `--base`, or a base
recorded by `report-ready`, naming any other branch is refused, since
releases go through `vrg-release`.

Every mode driven by a `report-ready` state (template, batch and relay)
opens the PR only at the `head_sha` the latest `report-ready` recorded,
and refuses rather than pick another head (issue #3815): a local
worktree's checked-out HEAD must be that commit, a branch reopened by
`vrg-pr-workflow unfreeze` and not re-reported is refused, a local state
and relay ref that disagree are refused, and origin's tip is checked
against the recorded head again right before `gh pr create`. Auto-merge
is pinned to that same head.

## Submit always finishes

Once every PR in the selection has been tried, submit runs **one**
`vrg-finalize-pr <pr>,<pr>,…` over the PRs whose submit succeeded, from
the main worktree. It watches them merge, then syncs, cleans up and
validates `develop` once (see [vrg-finalize-pr](finalize-pr.md)). A PR
whose submit failed is left out of that list and named after finalize's
report. A PR that opened but failed a later step (recording the
submission, the provenance check or turning auto-merge on) is named by
its URL, with the head it opened at and the step that failed, so the
caller knows it is open without auto-merge. Finalize is not run at all
only when no PR's submit succeeded (none reached finalize's list); the
summary then names any PR that opened but failed a later step and was left
open without auto-merge, or says no PR was opened. A PR that merged at once
has no auto-merge on, yet it is still finalized.
`$VRG_FINALIZE_DEADLINE` is checked before any PR opens, so a malformed
value refuses the run with nothing done.

Submit returns only once each PR has merged or cannot merge; there is
no way to open the PRs and return without watching them.

- **`--release`** is passed to finalize, which chains into `vrg-release`
  only on full success. It is dropped when any PR failed to submit, and
  the summary says the release was skipped. Install is part of every
  release. `--release` is refused on a repo that is not released, before
  any push, PR or merge.

A finalize that exits with a tool error leaves the PRs open with
auto-merge on, and submit prints the command to re-run the finalize
alone.

## Running from the repo root

In template mode, `vrg-submit-pr` may be run from the repo root. It
resolves the target worktree itself:

- **One submittable worktree** (contains `.vergil/pr-workflow.json`):
  entered automatically and listed in the selection table.
- **Several submittable worktrees:** a numbered menu shows each
  worktree with its issue number and title; pick one.
- **None:** an error lists each worktree and why it was skipped.

Run from inside a worktree, it submits that worktree. The tool is
interactive by design: it is a human touch point of the workflow and
requires a terminal; root launches fail fast when stdin is not a TTY.

A worktree whose PR is already submitted is not submitted again: submit
says so and points at `vrg-finalize-pr`. Submit also asks GitHub whether
a ready worktree's branch already has a PR, since one opened by hand
leaves the worktree's state ready: an open PR holds it back as in flight,
and a PR merged at the reported head holds it back as cleanup
(`vrg-finalize-pr --cleanup-only`). A PR closed without merging at the
reported head is cleanup too, as `vrg-repo-status` and the finalize sweep
count it: submit never opens a new PR at that head, and names the closed
PR with two ways on, reopening it on GitHub or running
`vrg-finalize-pr --cleanup-only`. From the repo root each one held back
is named on stderr when others go ahead. Run from inside the worktree, an
open PR is reported with nothing to do, and a merged or closed one refuses
the run. A merged or closed PR at another head is a reused branch name,
and the worktree is still submitted.

A push refused because origin deleted the branch after its PR merged says
so, and names the merged PR, instead of reporting that the remote moved.

### Several worktrees (`--all` / `--select`)

From the repo root, `--all` selects every ready worktree, and
`--select <tokens>` a comma-separated subset matched by issue number or
worktree directory name (for example `--select 1673,1681`); an unmatched
or ambiguous token is a hard error that names it. They are separate PRs,
unrelated to a [batch PR](#batch-prs-one-pr-closing-several-issues). All
of them go through the one submit path above, listed in one table,
and one finalize run watches them all.

## Relay branch mode (cloud-to-Mac handoff)

Passing one or more branch names opens PRs **worktree-free** for work an
off-platform (cloud x86) agent implemented and pushed. It is the Mac side
of the GitHub relay: the cloud VM and the Mac never share a disk, so the
agent's `report-ready` mirrors its ready-state onto the reserved ref
`refs/vergil/pr-workflow/<branch>` in addition to the local
`.vergil/pr-workflow.json`. Run from the **main worktree**:

```bash
vrg-submit-pr feature/123-x feature/124-y
```

For each branch, the tool:

1. resolves the ready-state from a local worktree's `pr-workflow.json`
   when one exists, else fetches it from the relay ref. The relay payload
   is used only when the author GitHub links to its commit is the trusted
   human; any other author (an agent or bot email included) stops the
   run with nothing opened, naming the login only;
2. verifies the tip of `origin/<branch>` matches the recorded `head_sha`
   (a mismatch fails loudly: the metadata is for a different commit);
3. opens the PR with `--head <branch>` and **does not push**, since the
   branch is already on origin.

When a branch has a local worktree ready-state **and** origin lacks the
branch, it is pushed with the human's credentials and opened locally
instead (issue #2794).

The PRs then follow the one submit path and the same finalize as
any other mode: finalizing, releasing and installing act on the PRs and
the remote, so the branches need no local checkout. A branch that
already carries a submitted PR is refused, naming the
`vrg-finalize-pr <url>` command to watch it instead.

!!! warning "The relay ref is world-readable"
    On a public repo, anyone can read `refs/vergil/pr-workflow/<branch>`.
    Keep secrets out of the `report-ready` `--title`, `--summary`, and
    `--notes`: they are public the moment they are recorded.

The relay ref is cleaned up by [`vrg-finalize-pr`](finalize-pr.md), which
deletes it alongside the branch once the PR merges and sweeps any
orphaned relay ref whose branch no longer exists.

## Push mode: a new head for an open PR

Once a PR is open with auto-merge on, GitHub merges any head pushed to
its branch as soon as that head's checks pass. So every push the tooling
makes to the branch of an open PR into `develop` (a fix after review, a
rebase onto a newer `develop`) goes through the one PR path, which judges
the new head **before** it is pushed (epic vergil-project/.github#1664).
Run it from the branch's worktree, with the new head checked out:

```bash
vrg-submit-pr --push                     # a fix on top of the PR's head
vrg-submit-pr --push --force-with-lease  # a rebased head
```

It finds the branch's one open PR into `develop` and, at the checked-out
`HEAD`, checks that the one PR path accepts the PR (an open, non-draft,
same-repo PR with a trusted author), runs the provenance check, and runs
the merge-review gates on `origin/develop...HEAD`. The gates apply to an
agent-involved PR, and a push by an agent identity makes the PR
agent-involved, so a head an agent pushes is always gated. Only a head
that passes is pushed. Push mode never changes the PR's auto-merge: it is left as it was, which is off while a release holds the PR, and the state the push reports is the one read from GitHub after it.
`vrg-finalize-pr` judges no head of an open PR: the path is where every
new head is judged.

On a forge clone (`origin` is on the local Forgejo forge, see
[On a forge clone](../../guides/git-workflow.md#on-a-forge-clone)) push mode
runs the same path against the forge's PR, and the forge's PR is never
armed. It reads the PR from the forge and refuses unless the PR is open, into
`develop`, from this repo (not a fork), with its head ref equal to the
branch and a trusted forge account as its author. The whole-group rule runs
over the task issues the PR body links. The merge-review gates run when an
agent pushes or an agent wrote the PR, judging `origin/develop...HEAD` with
`origin/develop` the only thing fetched, and the design-source guard runs as
on GitHub. The coordinated-release guard is GitHub-only and is not run. There
is no auto-merge and no release lock on a forge: the PR keeps waiting for the
human's merge, and the state the push reports says so. A relay branch
argument, and `--release`, are still refused on a forge.

The path's gates, here and when it arms a PR, judge a head this way:

- **They refuse another repo's clone.** The gates are judged on local git
  objects, so a clone whose `origin` is not the PR's repository is
  refused before anything is read.
- **They ask whether the PR is agent-involved.** It is when an agent login
  opened it, reviewed it, or is the actor of any event on it, or when its
  ready state, on the relay ref `refs/vergil/pr-workflow/<branch>`, says
  so. Turning auto-merge on or off is not involvement, and nor, on a PR
  the one PR path accepts, is its merge and the closing GitHub records
  with it. GitHub does not record who pushed a commit, so a ready state
  counts as agent-involved unless its commit's author is trusted and its
  `recorded_by` names an identity that is not an agent; a ready state with
  no `recorded_by`, or a value the gates do not recognise, counts. The
  value is written by whoever ran `report-ready`, so it only ever adds
  involvement: `human` never makes a PR an agent acted on count as
  human-only. A PR that is not agent-involved skips the gates.
- **They fetch, then evaluate.** They fetch `develop` (and, for a head
  already on origin, that head), moving no feature branch's
  remote-tracking ref, and check the change from the fetched
  `origin/develop` to the head: it needs a merge-review record or an
  approved merge-review exemption with its fingerprint. The task issues
  are the linkage lines of the PR's trusted body, or, when it has none,
  its trusted ready state's.

A read or fetch the gates cannot complete refuses the head, never passes
it. A clean rebase keeps the change's fingerprint, so it passes.

`--force-with-lease` pushes with a lease on the branch's remote-tracking
ref (`refs/remotes/origin/<branch>`), the head this clone last saw on
origin, so a head pushed elsewhere since the last fetch is never
overwritten. A branch frozen by `report-ready` is refused, as `vrg-git`
refuses its push.

Push mode takes no other mode's arguments. It exits 0 once the head is
pushed, and 1 when it is refused (no open PR into `develop` on the
branch, a PR the path does not accept, a provenance violation, a head the
gates refuse, a frozen branch) or a step cannot be completed, naming why.
Nothing is pushed on a refusal. A held release lock refuses it before any
of these checks, with exit 7 or, with `--wait-for-release`, exit 6 at the
deadline (see [The release lock](#the-release-lock)).

## The release lock

While a release holds the repository's lock (`refs/vergil/release-lock`),
`vrg-submit-pr` pushes nothing and opens no PR, in every mode, push mode
included. This reverses the epic's stance that CI keeps running on PRs
throughout a release, for submit only: a head pushed while the lock is held
cannot merge until the release is done, so CI runs on it for nothing. A
push that lands after the release tags its version and before the back-merge
bumps `develop` also fails `version / version-bump`, and then needs a rebase
and a second CI run. The release's own PRs (its back-merge and the rest) are
opened and pushed by the release under its lock token, never through
`vrg-submit-pr`, so this guard does not stand in their way.

The guard runs once, before any mode pushes or opens anything, and not for
`--dry-run`, which pushes nothing. It reads the lock once, so a release that
takes the lock after that read is not seen until the next submit.

- **Fail fast (the default).** A lock held by a release exits 7, a status
  of its own and distinct from 6 (the wait's deadline). Nothing is pushed
  and no PR is opened. The message says plainly that the repository is
  locked by another process, most likely a release, and may stay locked
  for a long time. It names what the lock records: the holder and its host,
  the version, the tracking issue, the stage and health, and when the lock
  was taken. It says to re-run with `--wait-for-release` to wait.
- **Wait on request (`--wait-for-release`).** The submit polls the lock
  every 15 seconds (every 300 seconds while the release is broken or the lock
  is unreadable, as the merge watch polls). It prints the release's version,
  stage and health when the wait starts and each time they change. Once the
  lock clears, a push mode run rebases its head onto `origin/develop` if the
  back-merge moved `develop` meanwhile, then pushes once through the one PR
  path, with the lease a rebased head needs, and CI runs once. A rebase that
  conflicts is aborted: nothing is pushed and the message names the conflict.
  Template, batch and CLI submits go on as usual once the lock clears. They
  do not rebase, since their head is pinned to the one the merge review
  record reported. A conflict with `develop` then falls to the merge watch
  after the submit.
- **The deadline.** The wait ends at the merge watch's deadline,
  `$VRG_FINALIZE_DEADLINE` seconds (7200 by default). At the deadline it
  exits 6 with nothing pushed, and the message names the release it waited
  on. Re-run the command to wait again.
- **A stale lock** is reclaimed by the same rule the merge watch uses (see
  [`vrg-release-lock`](../../reference/cli-tools-overview.md#vrg-release-lock)),
  and then the submit goes on, with or without the flag. A wait that finds
  the lock reclaimed ends, as the lock is free.
- **A lock that cannot be read** is held, and the message names the read
  error. A lock read that itself fails exits 1 with nothing pushed: it is
  never taken as free.

## Arguments

| Argument | Required (CLI mode) | Description |
| -------- | ------------------- | ----------- |
| `branches` | No | Relay branch mode: one or more branches to open PRs for. Cannot be combined with `--all`/`--select` or the CLI-mode flags |
| `--issue` | Yes | Issue number or cross-repo ref |
| `--summary` | Yes | One-line PR summary |
| `--title` | Yes | PR title |
| `--linkage` | No | Linkage keyword (default: `Ref`) |
| `--notes` | No | Additional notes for the PR |
| `--base` | No | Target branch. Only `develop`, the default, is accepted; any other branch is refused |
| `--all` | No | From the repo root: select every ready worktree |
| `--select` | No | From the repo root: a comma-separated list of ready worktrees, by issue number or worktree directory name |
| `--release` | No | Pass `--release` to `vrg-finalize-pr`, which chains into `vrg-release` (install is part of every release) on full success |
| `--dry-run` | No | Print what would be done without executing |
| `--push` | No | [Push mode](#push-mode-a-new-head-for-an-open-pr): push `HEAD` to the open PR's branch, judged first. Takes no other mode's arguments |
| `--force-with-lease` | No | With `--push`, for a rebased head: push with a lease on the branch's remote-tracking ref |
| `--wait-for-release` | No | When a release holds the repository's lock, wait for it to clear (within `$VRG_FINALIZE_DEADLINE`) instead of exiting 7. With `--push`, rebase onto a moved `origin/develop` and push once after the wait. See [The release lock](#the-release-lock) |
| `--output-window N` | No | Rolling output window for the terminal renderer of the submit rollup (`0` streams everything); passed on to the chained `vrg-finalize-pr` |
| `--output-format` | No | Force the submit rollup's renderer: `rich`, `gha` or `plain`; passed on to the chained `vrg-finalize-pr` |

### Removed flags

Each removed flag is refused by name before any side effect, exits 1 and
says why it is gone:

| Flag | Why it is gone |
| ---- | -------------- |
| `--finalize` | `vrg-submit-pr` always finalizes |
| `--no-finalize` | `vrg-submit-pr` returns once each PR has merged or cannot merge |
| `--install`, `--no-install` | Install is part of every release |
| `--allow-provenance-violation` | A provenance violation always fails: fix its cause, or fix the classifier if the violation is a false one |
| `--yes` / `-y` | There is no confirmation left to answer: drop the flag |
| `--override-merge-review` | The merge-review gate is met only by a merge-review record or an approved merge-review exemption (`vrg-ruling request --kind merge-review-exemption`) |
| `--human-only` | The merge-review gate runs on every submission; nothing skips it |

### Linkage Keywords

`Ref`, or `Closes`, which submit auto-selects for a managed task (an
issue with an `epic`-labelled parent) so it closes on merge. The parent is
the native one, else the `Parent:` line of the issue's body when the trust
layer trusts that body; an untrusted body is reported on stderr and gives
no parent. `Fixes` and `Resolves` are rejected.

A trust-layer failure before any PR opens (an untrusted relay payload, a
read the layer cannot complete, or no trusted-authors configuration) ends
the run with a one-line error and nothing opened.

## Examples

```bash
# Normal flow: resolve the worktree, list it, open with auto-merge
# on, then watch it merge and settle develop
vrg-submit-pr

# Every ready worktree, one table, one finalize
vrg-submit-pr --all

# Merge, then release (install is part of every release)
vrg-submit-pr --release

# Relay branch mode: open PRs for cloud-implemented branches, worktree-free
vrg-submit-pr feature/123-x feature/124-y

# List the selection without submitting
vrg-submit-pr --dry-run

# Emergency CLI mode
vrg-submit-pr \
  --issue 42 \
  --summary "Add new lint check for X" \
  --title "feat(lint): add new check for X"
```

## Batch PRs (one PR closing several issues)

A `report-ready` state can hand off a **batch**: 2 to 20 issues of one epic,
implemented on one branch with exactly one commit per issue, in order (epic
vergil-project/.github#1019). Every mode driven by a ready-state (template,
relay branch and `--all`/`--select`) submits it as one PR:

- the per-issue refusals (cross-repo, non-task, operational, queue item) run
  on every issue, and the first refusal stops the submit;
- the PR body carries one `Closes` line per issue, in the batch's order;
- in the submit rollup, before any push or `gh pr create`, it fetches
  `develop` and re-checks the batch hard rules and the
  one-commit-per-issue invariant at the head the PR opens at. A failure
  opens nothing for that PR and is named in the summary;
- auto-merge uses the **rebase** method, pinned to that head, so
  `develop` gets one commit and one changelog entry per issue.

The checks are the ones `vrg-pr-workflow report-ready` ran (see the
[CLI Tools Overview](../cli-tools-overview.md#vrg-pr-workflow)). CLI mode
stays single-issue: a batch is handed off only through `report-ready`.

## The planning issue of a docs task

An epic's planning is done when its documentation task's PR, the spec and the
plan, merges. So that PR also closes the epic's **planning issue**
(vergil-project/.github#950). When the PR closes one issue, `vrg-submit-pr`
checks whether that issue is an epic's documentation task:

1. Its parent epic's body names the planning issue on a
   `Planning: <owner>/<repo>#<M>` line. The line counts only from a body
   the trust layer trusts: an untrusted epic body stops the submission.
2. That planning issue's latest `Docs task:` marker names the PR's issue.
   Only comments the trust layer trusts count, and an untrusted planning
   issue body closes nothing (the reason is printed).

If both hold, the body gets one more line under its issue linkage:

```markdown
## Issue Linkage

- Closes #20
- Planning issue: Closes #7
```

It adds the line only when the planning issue is in the PR's own repo, is
open, sits under the planning epic, and has no security advisory still
tracking it. When any of these fails, it prints the reason, adds no line, and
the planning issue stays open for the human or `epic-review planning` to deal
with. A failed GitHub read aborts the submit, as the other per-issue checks
do. Any other issue gets no extra line and no message, and a batch PR is never
checked.

The line does not begin with the keyword, so the tools that read a body's
task linkage (batch detection, `batch-check`, merge review, the drift audit)
see only the task, and the PR stays an ordinary squash-merged PR. GitHub
closes the planning issue on merge, and
[`vrg-finalize-pr`](finalize-pr.md) closes any closing reference GitHub left
open. `vrg-pr-workflow report-ready` previews the result in its response as
`planning_close`.

## The coordinated-release guard

A task that carries a `Coordinated release:` line is a member of a
coordinated release task's group (epic vergil-project/.github#1818, spec §5.5).
Its PR ships only while that task owns the repo. Before anything is pushed,
`vrg-submit-pr` reads every issue the PR closes through the trust layer, and:

- an issue with no line is not a member and is not read against ownership;
- a member is refused unless its repo's ownership record names the task the
  line names; the refusal names that task and the repo's owner (or says the
  repo is unowned, or that its ownership cannot be read);
- two members naming different coordinated release tasks are refused;
- a line or an ownership ref that cannot be read fails closed, so the submit
  is refused rather than passed.

A refusal pushes nothing and opens no PR. The guard runs first in the gates
step, before the fetch and before any push.

## Exit Codes

Submit returns finalize's exit status, with two adjustments: when any PR
failed to submit it returns at least 3 (3 in place of finalize's 6, since a
failed submit is not held by a release), and a tool error from finalize
(1, or any code finalize does not define) always wins.

| Code | Meaning |
| ---- | ------- |
| 0 | Every PR opened and finalize reached full success. Also a worktree whose PR is already submitted, and a head push mode pushed |
| 1 | A usage error or a refusal before anything opened (a removed flag, a push mode refusal, the audit agent, the user agent in the CLI or relay branch mode or with `--release`, no submittable worktree, a malformed `$VRG_FINALIZE_DEADLINE`, `--release` on a repo that is not released), a release lock that cannot be read or whose origin is not a GitHub repository, a rebase onto `origin/develop` that conflicts while waiting, or a tool error from finalize |
| 3 | Not every PR merged: a submit failed, or finalize reported a PR not merged. When no PR opened, a failed submit exits 3 |
| 4 | Develop did not validate after the merges (finalize's 4) |
| 5 | Every PR merged and develop validated, but the chained release failed |
| 6 | Every PR finalize watched that did not merge is held by release (finalize's 6): the release lock still held it at the deadline. Not a failure: run `vrg-finalize-pr` on the PRs again. Also `--wait-for-release`'s deadline: the lock still held when the wait ran out, nothing pushed, so re-run the submit |
| 7 | A release holds the repository's lock and the submit did not wait (no `--wait-for-release`): nothing pushed, no PR opened. Distinct from 6. Re-run with `--wait-for-release` to wait for the lock to clear |
