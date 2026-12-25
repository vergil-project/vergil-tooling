# CLI Tools Overview

Every CLI command provided by this package, organized by runtime
context. Each entry documents the tool's purpose, where it runs,
what it assumes, and how it fails when those assumptions are violated.

## Host tools

Host tools run on the developer's machine (outside any container).
They drive git, `gh`, SSH, and Docker operations. Installed via
`uv tool install` or the dev-tree override venv.

### vrg-commit

Construct standards-compliant conventional commits (no AI co-author
trailer; see #3200). Performs five branch/context checks before committing
(detached HEAD, protected branch, branch prefix, issue number,
worktree convention).
Local-settings guard: refuses an agent (warns a human) while a loadable
`.claude/settings.local.json` is not absent or `{}` (epic vergil-project/.github#558).
Freeze gate: refuses to add a commit on a branch that has been reported ready
(#1719); `vrg-pr-workflow unfreeze` is the way back (see the freeze in
[`vrg-pr-workflow`](#vrg-pr-workflow)).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_commit` |
| Args | `--type`, `--scope`, `--message` (all three required unless `--fixup`), `--body`, `--fixup COMMIT` (a `fixup!` commit of a branch-local commit; refused with the message flags), `--allow-empty` |
| Preconditions | Git repo, staged changes, not detached HEAD, not on protected branch, branch prefix matches branching model, issue number in branch name, not main worktree when `.worktrees/` present, branch not frozen (or unfrozen) |
| Failure mode | `SystemExit` with diagnostic on stderr for each check |
| Exit codes | 0 success, 1 rejection or error |
| Status | Active |

### vrg-reword

Reword a branch-local commit's message through a scripted, non-interactive
rebase, re-stamping the new message through the same standards path as
`vrg-commit`. It is the agent-safe way to correct a commit message on the
current branch: `vrg-git commit` is denied, `vrg-commit` only creates new
commits, and interactive rebase is allowed only as `rebase -i --autosquash`,
which cannot reword. It is bounded:

- **Branch-local only**: it refuses a commit already reachable from the
  base branch (`origin/develop`, or `origin/main` for a `release/*` branch)
  and refuses to run on `develop`, `main` or a `release/*` branch, so it
  never rewrites shared or merged history.
- **Named branch only**: it refuses a detached HEAD, which has no branch to
  push to, before anything is rewritten or pushed.
- **Own identity only**: it refuses a commit whose author email differs
  from the current git identity unless `--allow-foreign-author` is passed.
- **Force-with-lease**: when the branch is already on origin, the rewrite is
  pushed with `--force-with-lease`, never a bare `--force`. `--no-push`
  skips the push and prints the command to run.
- **Through the one PR path on an open PR's branch**: when the branch has an
  open PR into `develop`, the rewrite is pushed through the same path as
  `vrg-submit-pr --push`, with the same lease, so the rewritten head is
  judged before it is pushed and a head the path refuses is not pushed. If
  it cannot tell whether the branch has an open PR, it pushes nothing (epic
  vergil-project/.github#1664).

Rewording a mid-chain commit re-applies the commits after it, which changes
their committer (the author is kept), so the tool first prints a note on
stderr naming the affected commits. A body carrying a GitHub auto-close keyword is refused,
as in `vrg-commit`.

It also refuses a branch that has been reported ready, because that branch is
frozen; `vrg-pr-workflow unfreeze` is the way back (see the freeze in
[`vrg-pr-workflow`](#vrg-pr-workflow)).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_reword` |
| Args | `sha` (positional, required), `--type` (required), `--scope` (required), `--message` (required), `--body`, `--allow-foreign-author`, `--no-push` |
| Preconditions | Git repo on a feature branch, clean working tree, the base branch resolvable, `user.email` set (unless `--allow-foreign-author`) |
| Failure mode | Each refusal prints the reason and a hint on stderr; a rebase that does not complete says to run `git rebase --abort`; a refused lease push says to fetch and review before retrying |
| Exit codes | 0 success, 1 refusal or error; otherwise the rebase's exit code |
| Status | Active |

### vrg-git

A safe git wrapper for agent sessions. It forwards to `git` only after
enforcing policy: a subcommand allowlist, read-only forms of `reflog`,
`symbolic-ref`, `remote` (the list, `get-url` and `show -n`), `config`
(`--get`, `--get-all`, `--get-regexp`, `--list`, `config get` and
`config list`) and `tag` (its list
forms), denied subcommands (`commit`, `gc` and others; use
`vrg-commit` for commits), a flag deny-list (`push --force`, `branch -D`,
`rebase -i` without `--autosquash`), the worktree convention, the
`<type>/<N>-<slug>` branch form for an open, non-epic issue opened by a
trusted author, and the
report-ready freeze. A plain push to the branch of an open PR into
`develop` is refused, naming `vrg-submit-pr --push`, on every destination
the refspecs name (a bare push by its `@{push}` target, else its
upstream), and every push under `refs/vergil/release-lock` is refused;
both fail closed and have no bypass (see
[Push to an Open PR's Branch](../guides/permission-model.md#push-to-an-open-prs-branch)).
On GitHub, an open fork or untrusted-author PR into `develop` counts as an open PR
too, judged by its metadata alone.
It protects origin, not the local checkout: `reset`,
`clean`, a pathspec `checkout` and `rebase -i --autosquash` run only on a
branch that is neither protected nor frozen, and fail closed when the
PR-workflow state cannot be read. Remote operations run with the GitHub App installation
token for the resolved identity (see [`vrg-whoami`](#vrg-whoami)). In a
clone whose `origin` is on the local Forgejo forge (the origin recorded in
`~/.config/vergil/services-forge-origin`), no GitHub token is looked up and
the same push guards apply, with the open-PR lookup made on the forge: in an
agent VM git is given the agent's `~/.config/vergil/forge-token` as a per-call
`http.<forge origin>.extraHeader` (a missing token is an error naming its
path); on the host `vrg-git` adds no header and git uses the human's own
credential helper for the forge origin. It is not
a drop-in replacement for `git`; `vrg-git --help` lists the full policy.

The global `-C <path>` option (repeatable, as in git) changes directory
before any check runs, so every check, and the org of the identity token,
applies to the `-C` repo exactly as after a `cd`. No other global git option
is accepted.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_git` |
| Args | `[-C <path>]... <subcommand> [args...]`, forwarded to `git` |
| Preconditions | Git on PATH |
| Failure mode | A refused command prints the reason on stderr |
| Exit codes | 0 success; 1 refusal; 2 no subcommand or a `-C` with no path; 128 a `-C` path that cannot be entered; otherwise git's exit code |
| Status | Active |

### vrg-gh

A safe, identity-aware `gh` wrapper for agent sessions. It forwards to `gh`
only after enforcing a per-identity subcommand allowlist, injecting the GitHub
App installation token for the target owner, read from every form the command
names it in (`-R`/`--repo`, `--owner`, a positional repo, owner or URL, a
search qualifier, an `api` endpoint), and refusing a command that names more
than one owner (see
[Credential management](../guides/credential-management.md)). Raw `gh issue create`, `gh auth`,
`pr close`, `repo edit/create/delete` and `workflow run` are denied outright,
as are `issue edit`'s raw sub-issue flags (`--parent`, `--add-sub-issue`,
`--remove-sub-issue`), since an epic's
[chain](../standards/github-issues.md#chained-epics) owns its links: use
`vrg-epic-link` or `vrg-epic-move`;
`gh api` is full for a human, read-only `GET` for the audit identity, and
denied for the user identity. An agent's `issue close` of an operational
task as completed is refused until a trusted comment on it records
`Outcome: SUCCESS` (see
[Operational task close](../guides/permission-model.md#operational-task-close)).
An agent's `pr update-branch` (with or without `--rebase`) of a PR into
`develop` is refused, naming the one PR path: update the branch locally and
push it with `vrg-submit-pr --push`; the PR's base is read first, and a read
that fails refuses the update (see
[Server-side branch update](../guides/permission-model.md#server-side-branch-update)).
Its own `run job-log --repo <owner>/<repo> --job
<job-id>` prints one Actions job's log from the read-only per-job log endpoint,
for every identity, with terminal control sequences stripped (see
[`run job-log`](../guides/permission-model.md#run-job-log)). `vrg-gh --help`
lists the allowlist.

`vrg-gh` needs gh 2.97.0 or newer, the release that added `gh api
--allow-escape-sequences`, which `run job-log` uses
([gh v2.97.0](https://github.com/cli/cli/releases/tag/v2.97.0)). Before
running gh it checks the version and refuses an older or unreadable one,
naming the version required, rather than letting gh fail with its own
unknown-flag error. The version is read with `gh --version` once per gh
binary and cached in `$XDG_CACHE_HOME/vergil/gh-version.json` (default
`~/.cache`), keyed on the binary's path, size and modification time, so an
upgrade of gh is seen at once. `vrg-host status` reports a gh below the
minimum as an ERROR (see [Minimum versions](dev/host.md#minimum-versions)).
Every other `vrg-*` tool that runs gh makes the same check before its first
gh call, so an old gh is refused the same way there too.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_gh` |
| Args | `<subcommand> <action> [args...]`, forwarded to `gh` |
| Preconditions | `gh` 2.97.0 or newer on PATH; identity resolved via `vrg-whoami` |
| Failure mode | A refused command, or a gh that is missing, too old or of unreadable version, prints the reason on stderr |
| Exit codes | 0 success; 1 refusal; 2 no subcommand or bad `run job-log` arguments; otherwise gh's exit code |
| Status | Active |

### vrg-submit-pr

**On a forge clone** (`origin` on the local Forgejo forge): the gates run as
they do on GitHub, and the PR opens on the forge with no auto-merge, so the
human merges it. No release lock is read and `--release` is refused. Push
mode (`--push`, `--force-with-lease`) pushes a fix to the open forge PR's
branch, judged as on GitHub (the coordinated-release guard is GitHub-only), and
the PR keeps waiting for the human's merge. Branch arguments (the relay path)
are refused before anything is pushed or opened: push a new branch with
`vrg-git` and submit it from its worktree.

Create standards-compliant pull requests. Template mode pushes the
current branch and opens a PR from `.vergil/pr-workflow.json`. **Relay
branch mode** (positional `<branch> [<branch> …]`) opens PRs
**worktree-free** for branches already on origin — the Mac side of the
cloud→Mac handoff: each branch's ready-state comes from a local
worktree's `pr-workflow.json` when present, else the relay ref
`refs/vergil/pr-workflow/<branch>`, used only when the author GitHub links
to its commit is the trusted human; origin's tip is checked against the
recorded `head_sha` and the PR opens with `--head` **without pushing**.
Every mode driven by a ready-state opens the PR only at the `head_sha` the
latest `report-ready` recorded and refuses rather than pick another head
(#3815): a local worktree's HEAD must be that commit, a named branch reopened by `unfreeze` and not
re-reported is refused, a local ready-state and relay ref that disagree are
refused, and origin's tip is checked against the recorded head right before
`gh pr create`.
A ready-state that hands off a batch (several issues, epic
vergil-project/.github#1019) runs the per-issue refusals on every issue and
writes one `Closes` line per issue. It re-checks the batch hard rules and the
one-commit-per-issue invariant against a freshly fetched target, at the head
the PR opens at, before any push or `gh pr create`. CLI mode stays
single-issue.
A single-issue PR whose issue is an epic's documentation task also closes the
epic's planning issue, on a `- Planning issue: Closes <ref>` line of its own;
when it cannot, it says why (see
[the planning issue of a docs task](dev/submit-pr.md#the-planning-issue-of-a-docs-task)).
It refuses an issue whose native parent is an intake, planning, deferred or
operations epic (see [`vrg-pr-workflow`](#vrg-pr-workflow)). The user agent
may submit only in template mode (and its `--all`/`--select` batch), after
`vrg-pr-workflow report-ready`; the CLI mode, the relay branch mode and
`--release` are refused to every agent, and the audit agent is refused
outright (epic vergil-project/.github#1384).

**Coordinated release guard** (epic vergil-project/.github#1818, spec §5.5).
Before anything is pushed, a PR that closes a task whose `Coordinated release:`
line names a coordinated release task is refused unless the repo's ownership
record names that task. The refusal names the task and the repo's owner. A PR
that closes no such member is not read against ownership. Two members naming
different coordinated release tasks are refused. A line, or an ownership ref,
that cannot be read fails closed: the PR is refused, with nothing pushed and no
PR opened.

Every mode takes one path (epic vergil-project/.github#1218): one
table of the selection (no confirmation prompt and no PR-body preview),
then for each PR the push, `gh pr create`, the provenance check (a violation
always fails that PR's submit), and GitHub auto-merge turned on, pinned to
the pushed head (the one PR path works the method out from the PR: squash
for a single-issue PR, rebase for a batch PR, a merge commit for a back-merge
or a dependency-update PR; a PR that can already merge is merged directly).
PRs open against `develop` only, and submit never rebases a branch. After the
table the PRs open as a progress rollup, one stage per PR named after its
branch, like `vrg-release`'s: each ends on one ✓/✗ line with its outcome, and
the detail goes to `.vergil/vrg-submit-pr-<stamp>.log`. A PR whose arm GitHub
refuses because the base branch moved through every retry is not a failed
submit: it stays open with auto-merge off and the finalize watch re-arms it. A
PR whose submit fails is named in the summary and the others go on. Then one
`vrg-finalize-pr <pr>,<pr>,…` always watches every opened PR merge and settles
`develop` once. `--finalize`, `--no-finalize`, `--install`, `--no-install` and
`--yes` are removed and refused by name. See
[vrg-submit-pr](dev/submit-pr.md).

**While a release holds the repository's lock**, no mode pushes or opens a PR:
`vrg-submit-pr` exits 7, naming the lock's holder, version, stage and health,
and says to re-run with `--wait-for-release`, which waits for the lock to clear
(within `$VRG_FINALIZE_DEADLINE`) and exits 6 at the deadline with nothing pushed.
A push-mode wait rebases onto a moved `origin/develop` and pushes once. This
reverses the epic's stance that CI keeps running on PRs throughout a release,
for submit. See [The release lock](dev/submit-pr.md#the-release-lock).

When it is launched from a linked worktree and the run removes that worktree,
its last stderr line is `vrg-submit-pr: removed <dir>, the directory you
launched from; run: cd <main clone>`, telling you to move the shell back to
the main clone.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_submit_pr` |
| Args | positional `branches` (relay mode); or `--issue` (required), `--summary` (required), `--linkage` (default: Ref; `vrg-submit-pr` auto-selects `Closes` for a managed task — `Fixes`/`Resolves` are banned), `--notes`, `--title`; `--all`/`--select` (from the repo root), `--base` (`develop` only), `--release`, `--dry-run`, `--output-window`, `--output-format`. `--finalize`, `--no-finalize`, `--install`, `--no-install`, `--allow-provenance-violation` and `--yes` are removed and are an error |
| Preconditions | Git repo, `gh` CLI on PATH; relay mode: named branches on origin with a resolvable ready-state and matching `head_sha` |
| Failure mode | A PR whose push, `gh pr create`, provenance check or auto-merge fails is named in the summary and the rest go on; loud refusal, with nothing opened, on a missing ready-state, a state that is not ready, any head other than the recorded `head_sha`, a base other than `develop`, or a removed flag |
| Exit codes | finalize's: 0 full success, 3 not every PR merged (at least 3 when a submit failed, and 3 in place of a 6), 4 develop did not validate, 5 the release failed, 6 every PR that did not merge held by release, or with `--wait-for-release` the lock still held at the deadline (nothing pushed); 7 a release holds the repository's lock and the submit did not wait (nothing pushed); 1 a usage error, a refusal, or a tool error from finalize |
| Status | Active |

### vrg-pr-workflow

**On a forge clone** the handoff is the same, with the PR on the forge: the
PR's base, head and `Closes` references that `batch-check` reads come from
the forge, and the PR that `vrg-submit-pr` opens has no auto-merge, so the
human merges it. The release lock gate is skipped, since a forge has no
release lock and releases are the human's there.

Record and manage the PR handoff state in `.vergil/pr-workflow.json` —
the oracle `vrg-submit-pr` reads. `report-ready` writes the PR metadata
(`--issue/--title/--summary/--notes`, optional `--linkage`) and marks the
branch **ready**; it is idempotent — re-running overwrites the recorded
prose (correcting the title/summary/notes is always allowed).
`report-ready` **always** also mirrors the ready-state onto the reserved
relay ref `refs/vergil/pr-workflow/<branch>` (unconditional — no config,
no off-platform detection), so a cloud VM's report-ready reaches the Mac
that later runs `vrg-submit-pr <branch>` even though the two never share a
disk. The relay push is a pure ref write built with git plumbing; it never
advances the branch, so it stays **freeze-neutral**. A relay ref that
cannot be written fails `report-ready` (exit 1, no `ok`), naming the ref
that was not written, but never rolls back the durable local file: the
re-run it names writes the relay ref (#5035). Because the
ref is world-readable on a public repo, keep secrets out of
`--title/--summary/--notes`. Reaching **ready** *freezes* the branch:
`vrg-commit`, `vrg-reword` and the `vrg-git` push path then refuse further
commits, commit rewrites and pushes, and `vrg-git` refuses its local rewrites
(`reset`, `clean`, a pathspec `checkout`, `rebase -i --autosquash`), because a task is exactly one PR and more work is a new
follow-up issue (epic #146). The freeze lasts until `vrg-submit-pr` marks the
state submitted; from then on the open PR's branch takes fixes, rebases and
lease pushes again (the `pr-repair` skill). `report-ready` pushes the branch itself, to
`origin/<branch>` with upstream set, **before** recording anything (#3602),
so no separate push is needed; a branch already on origin at that commit is a
no-op push. Any push failure fails `report-ready` with no local state and no
relay ref written. A push GitHub refuses for `.github/workflows/**` changes is
such a failure, in `report-ready` and in `vrg-git push` alike: the App lacks
`workflows: write` in the repository's installation, and the human must accept
that permission on the installation (#5176). A branch
with no commits ahead of `--base` is refused before any push, with nothing
recorded and no freeze (#3870). A branch that already has an open PR into
`develop` is refused before any push too, with nothing recorded: a new head
for it goes through `vrg-submit-pr --push`. If `report-ready` cannot tell
whether the branch has one, it refuses the same way (epic
vergil-project/.github#1664). A re-run on
a frozen branch whose HEAD has drifted past the reported commit is refused
before any push. After a deliberate `unfreeze`, a re-run pushes with
`--force-with-lease=refs/heads/<branch>:<recorded head_sha>`, so a rebased
branch replaces the reported commit with no manual force-push, while an origin
branch that moved anywhere else is refused with nothing recorded (#3783); a
first report, a frozen re-run, or a branch not yet on origin keeps the plain
push. An explicit `vrg-git push [-u] origin <branch>` also stays
allowed while HEAD is exactly the reported commit — it publishes, not
advances, the branch (issue #3071). `unfreeze` is the only sanctioned way to
reopen a still-unsubmitted branch — it drops the state back to
`implementing` while keeping the metadata; an already-submitted branch
cannot be unfrozen. `unfreeze` first overwrites the relay ref with the
reopened state, so no `vrg-submit-pr` can still read the branch as ready at
its old head, and fails with nothing changed if that push fails (#3815).
`status` prints the current state. `report-ready` (like
`vrg-submit-pr`) refuses an issue whose native parent is an intake, planning
or deferred epic: a queue item is not buildable until it is routed with
`epic-review intake`, expanded with `epic-create`, or revived with
`epic-review deferred` (epics vergil-project/.github#176 and #508). Both
refuse an ops issue too, one whose native parent is the
[operations epic](../standards/github-issues.md#standing-epics): no PR closes
it, so a fix is filed as a follow-up task in its own repo and the ops issue
is closed by hand (epic vergil-project/.github#1494).
Local-settings guard: `report-ready` refuses an agent (warns a human), before
pushing or recording anything, while a loadable `.claude/settings.local.json`
is not absent or `{}` (epic vergil-project/.github#558).
A batch PR (epic vergil-project/.github#1019) repeats `--issue`, in commit
order. Every issue runs the per-issue refusals, then the batch hard rules and
the one-commit-per-issue check run before any push; either failing records
nothing. The state records the list as `issues` (its first entry is also
`issue`), in the local file and the relay ref alike, and a re-run must name the
same list in the same order. Once the state is recorded, the members' batch
markers are removed and `report-ready` prints
`{"ok": true, "status": "ready", "issues": […]}`. The printed `issues` are this
repo's `#N` refs, the form `batch-start` and `batch-show` print, whatever form
`--issue` took; the recorded `issues` keep each value as given (`N`, or
`owner/repo#N`), the form `vrg-submit-pr` reads. A single `--issue` records no
`issues` key, prints none, and behaves exactly as before.

When the single `--issue` is an epic's documentation task, the response also
previews what its PR does with the epic's planning issue, as `planning_close`:
`{"closes": "<ref>"}` when the PR will close it,
`{"planning": "<ref>", "skipped": "<why>"}` when it will not, or
`{"unknown": "<why>"}` when the check could not be read. `vrg-submit-pr` makes
the check again when it builds the body (see
[the planning issue of a docs task](dev/submit-pr.md#the-planning-issue-of-a-docs-task)).
Any other issue, and a batch, prints no `planning_close`.

The batch hard rules are: 2 to 20 issues, none listed twice, every one in
this repo, a task (not an epic, archive, queue item or ops issue), not operational, not
directly blocked by an open deployment task (through a `Blocked-by:` line or a
native GitHub blocked-by relationship) and opened by a trusted author,
and all with the same parent epic (a finite epic or the repo's ad-hoc epic).
The one-commit-per-issue check holds the branch, from its base, to exactly
one commit per issue in the listed order, each subject ending in a space and
its issue's `(#N)`, with no merge commit and no unfolded `fixup!` commit.
Both fail closed: a read that fails refuses.

The batch marker (`build/.vergil-state/issue-implement/<N>/batch` in the main
clone, one per member, holding the ordered list and the batch's fixed base,
`base_sha`) is managed by three subcommands, run from the main clone. Each
takes `--issue` as `N`, `#N` or `owner/repo#N` for this clone's repo:

- `batch-start --issue <N> --issue <M> …` runs the hard rules, then writes
  every member's marker with the `--base` commit as `base_sha`, printing
  `{"ok": true, "resumed": <bool>, "issues": […], "base_sha": "<sha>"}`. A
  refusal writes nothing. The same list over existing markers is a resume
  that changes nothing; any other existing marker is refused.
- `batch-show --issue <N>` prints the issue's batch as one JSON object,
  `{"issues": ["#10", "#11"], "base_sha": "<sha>"}`, and exits 0, exits 1 with nothing on stdout when the issue is in no batch, and
  exits 2 on any other failure.
- `batch-extract --issue <N> [--issue <M> …] [--check]` takes the set out of
  its batch in one rewrite: every other member's marker is rewritten without
  the set (the last one's is removed when fewer than two remain), and each
  issue's whole `issue-implement/<N>/` directory is removed, its
  `merge-review/` state and `writer-commits` ledger included. It refuses while a `security-*.md` details
  file is under any of those directories. It also refuses, naming the group,
  when the set would split a release group (a member leaving the batch while
  another member of the group stays in it); a group member outside the batch
  does not count as staying. The judgment runs before anything is changed.
  `--check` makes the same judgment without writing anything, printing
  `{"ok": <bool>, "split": [{"group", "leaving", "staying"}], "remaining": […]}`
  and exiting 0 when ok and 1 otherwise. A group that cannot be read refuses
  the extraction and fails `--check` too.

`batch-gates [--json]` judges a batch's merge-review gate before handoff, run in
the batch's worktree before `report-ready`. It reads the batch's issues from the
clone's batch markers, fetches `origin/develop`, and evaluates the submit gate's
merge-review rule commit by commit, as `vrg-submit-pr` would. It writes nothing:
no state, no marker, and no git write but that fetch. It prints one line per
commit (issue, short SHA, `covered` or `UNCOVERED`, and the reason), or with
`--json` the object `{"branch", "head", "commits": [{"issue", "sha", "covered",
"reason"}]}`. It exits 0 when every commit is covered, and 1 when one is not, or
on a read failure (the failure is on stderr). Report-ready removes the markers,
so after it the probe refuses with exit 1.

`batch-check --pr <url> [--head <sha>]` checks a submitted batch PR before a
push to it, from a clone of the PR's repo (pr-repair runs it on the head it is
about to push). It reads the PR's base and head, and its body only through the
trust layer: a body whose author or any editor is not a trusted author fails
the check, batch PR or not, with a one-line error naming that identity by
metadata only, since the body's `Closes` lines are what the check goes by. A
PR whose trusted body has one `Closes` line or none is not a batch PR and
passes. A batch PR's `Closes` refs
must be exactly the issues GitHub lists as its closing references, and its
branch must hold one commit per issue, in the body's order, from the base as
fetched now to `--head` (default: the PR's head, fetched by its SHA so the
branch's remote-tracking ref never moves). The hard rules are not run. It
writes nothing and makes no freeze check, so it runs on a frozen branch. It
exits 0 when the PR passes or is not a batch PR, and 1 with the rule's message
otherwise.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_pr_workflow` |
| Args | `report-ready` (`--issue`, repeatable for a batch, `--title`, `--summary`, `--notes` required; `--linkage` default Ref, which `vrg-submit-pr` upgrades to `Closes` for a managed task), `unfreeze`, `status`, `batch-start`, `batch-extract` (`--issue` repeatable, `--check`), `batch-show`, `batch-check` (`--pr` required, `--head`), `batch-gates` (`--json`); global `--base` (default: origin/develop) |
| Preconditions | Git repo; run from the worktree whose branch is being staged |
| Failure mode | `WorkflowError` on stderr (e.g. unfreeze after submit, nothing to unfreeze, or a relay ref unfreeze could not update) |
| Exit codes | 0 success, 1 error |
| Status | Active |

### vrg-pr-await

**On a forge clone**, or for a forge PR URL, it waits for the human to merge
the PR on the forge and reads no GitHub state and no release lock. The PR is a
forge URL or a number in this clone's repo. It polls every 15 seconds until the
PR merges, closes or the `$VRG_FINALIZE_DEADLINE` passes, and prints the same
JSON keys with `merge_state_status` null and the lists empty. Exit 0 is a
merge; exit 1 is `closed` or `timed_out` (the human has not merged it); exit 2
is a forge read, credential or configuration failure. Exit 6 is never used on
a forge.

Block until a pull request submitted with auto-merge on merges, or can no
longer merge as it stands, then print the outcome as JSON. Used by the
`pr-repair` skill. A PR that merged before the wait started counts as merged.
A new review or a new commit does not end the wait: a review after submit
never holds the merge, and auto-merge stays pinned to the head submit pushed.

It reads the release lock on every poll, as `vrg-finalize-pr`'s watch does
(see [Under the release lock](dev/finalize-pr.md#under-the-release-lock)):
a PR a release holds is reported as held on stderr, naming the release,
its version, its stage and its health, and the wait goes on, every five
minutes while the release is broken or the lock unreadable, reclaiming a
stale lock. With no lock held, an unarmed PR is re-armed through the one
PR path. A re-arm refused only because the base branch moved (another PR
merged into `develop` while the path tried) does not end the wait: it is
reported on stderr as `re-arm refused because the base branch moved; ...
(attempt k/5)` and the PR is re-armed on the next poll, as `vrg-finalize-pr`'s
watch does; five such refusals in a row stop the wait with an error. A PR
behind `develop` with no lock held is brought up to date
first when a release made it stale (its head does not contain the tag of
the latest completed release, the highest `v*` tag in `develop`), whether or not this run saw it held,
once per PR head (a PR already judged at its head is not judged again until
the head moves or a hold is seen). A PR behind `develop` only on ordinary
merges is left alone. A pushed rebase keeps the wait
going, and a conflicting one ends it with reason `conflict`.

On exit 0, 1 or 6 it prints one JSON object with `pr`, `outcome` (`merged`,
`cannot_merge` or `held_by_release`), `reason` (`null` when merged),
`detail`, `head_sha`, `merge_commit` (`null` unless merged),
`merge_state_status`, `failed_checks` and `orphaned_checks`. On exit 1 or 6
the reason is also printed on stderr. The reasons are:

- `check_failed`: a required check concluded in failure; `failed_checks`
  names it. A failed or cancelled check-run of a workflow run that a newer
  run of the same workflow superseded on the PR's head does not count.
- `check_cancelled`: a required check was cancelled, and no newer run of its
  workflow replaced the cancelled run within two minutes; `failed_checks`
  names it.
- `conflict`: the PR has a merge conflict with its base, reported at the
  same head for two minutes. After a push, GitHub takes a while to
  recompute whether the PR can merge, and meanwhile it may still report
  the conflict the push resolved, so the wait goes on first and says so on
  stderr. A new head starts the two minutes again, and any other merge
  state clears the conflict. It is the rule `vrg-finalize-pr` applies.
- `refused`: the PR was unarmed with no release lock held, and the one PR
  path refused to re-arm it; `detail` names the path's reason.
- `closed`: the PR was closed without merging.
- `orphaned_check`: every pending check is stuck after its workflow run
  completed, for longer than `$VRG_ORPHAN_GRACE` (default 300s);
  `orphaned_checks` names them.
- `timed_out`: the deadline passed with the PR still pending. The deadline is
  `$VRG_FINALIZE_DEADLINE` seconds, default 7200, as for `vrg-finalize-pr`.
- `held_by_release` (exit 6): the deadline passed while the release lock
  held the PR; `detail` names the release. Not a failure: run the same
  wait again.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_pr_await` |
| Args | `pr` (positional, URL or number). `--since-sha` and `--since-reviews` are removed and are an error |
| Preconditions | GitHub App credentials for the PR's org |
| Failure mode | Exit 1 only when the PR cannot merge. A malformed `$VRG_FINALIZE_DEADLINE` or `$VRG_ORPHAN_GRACE` (checked before any waiting), a GitHub API or permission failure, an unreadable PR, a release lock read, re-arm or reclaim that failed, or bad arguments exit 2 with a message on stderr and nothing on stdout |
| Exit codes | 0 merged, 1 cannot merge, 2 any other error, 6 held by release |
| Status | Active |

### vrg-pr-review-comments

List a pull request's inline (line-level) review comments. It reads
`GET repos/{owner}/{repo}/pulls/{n}/comments`, every page, through
`lib/github.py`'s paginated read helper, with the App token minted for the
`--repo` owner. `vrg-gh pr view --json reviews,comments` returns only review
bodies and conversation comments, and `vrg-gh` refuses `gh api` for the user
identity, so this is the user agent's way to read them. It is strictly
read-only and widens no `vrg-gh` allowlist. The plugin's
`epic-retrospective` sweep consumes it. Only trusted comments are
printed: the trust layer also reads the PR's review comments, and a
comment is kept only when its author and every editor hold a role, with
the body the layer read. Every other comment is left out and reported on
stderr, metadata only.

Without `--json` it prints one block per comment (`<path>:<line> by
<author> at <created_at> (comment <id>, review <id>, reply to <id>)`, the
comment URL, then the body indented; `:<line>` is left out when `line` is
`null`), or one line saying the PR has none.
`--json` prints a JSON array of objects with the keys `id`, `author`,
`path`, `line`, `review_id`, `in_reply_to_id`, `created_at`, `body` and
`url`, in API order. `line` is `null` for a comment not on a current line of
the diff (a file-level comment, or an outdated one on a line the PR no longer
has), `author` is `null` for a deleted account,
`review_id` is `null` when GitHub gives none, and `in_reply_to_id` is
`null` for a comment that starts a thread.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_pr_review_comments` |
| Args | `--repo <owner>/<repo>`, `--pr N`, `--json` |
| Preconditions | GitHub App credentials for the `--repo` owner; the trusted-authors configuration |
| Failure mode | A GitHub API failure, a response that is not a list of well-formed comments, or a trust-layer read that cannot complete prints `ERROR:` on stderr and exits 1; it never prints a partial or empty list in its place |
| Exit codes | 0 success, 1 GitHub API failure, malformed response or trust-layer read failure, 2 bad arguments |
| Status | Active |

### vrg-await

Block until a `.vergil/` channel file appears or changes, then print its
SHA-256. Without `--since` it waits for the file to exist; with `--since` it
waits until the file's digest differs from the given one. It blocks
indefinitely by design.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_await` |
| Args | `path` (positional), `--since SHA256` |
| Preconditions | None |
| Failure mode | None; it waits until the condition holds |
| Exit codes | 0 |
| Status | Active |

### vrg-audit-approve

Post the `vergil-audit/approved` check-run on a PR's head commit, the check
that branch protection requires before a merge. Run by the audit identity;
it refuses the user identity. A new push invalidates the check until it is
posted again.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_audit_approve` |
| Args | `pr` (positional, URL or number), `--conclusion {success,failure,action_required,neutral}` (default `success`), `--summary` |
| Preconditions | Run in the PR's repo as the audit identity, with the audit App's credentials |
| Failure mode | Refuses (exit 1) under the user identity |
| Exit codes | 0 posted, 1 refused or error |
| Status | Active |

### vrg-release

Run the full release workflow from `develop` to `main`: tracking issue,
changelog, release PR and merge, CD confirmation, back-merge and version
bump, rolling-tag promotion, the delivery of failed CD publish jobs
(`cd-publish`, which a `--resume` re-runs), the package-index wait,
cleanup, the `update-deps` stage, which runs the dependency update on the
new `develop` version, the install, which runs the `[publish].install`
commands once `promote` has moved `vX.Y` to the release, a `Released:`
record on every issue the release contains, and finally the
close of the tracking issue, which any failed stage or missing record holds back, so a
`--resume` can finish the release. When `[publish].reload-plugins` is `true`, a
finished release ends with the reload reminder for running Claude Code
sessions; see [the reload reminder](../guides/releasing.md#the-reload-reminder).
On a fresh start, preflight refuses while any
`release: X.Y.Z` tracking issue is open, naming its recovery (only
`--supersede X.Y.Z`, which starts a fresh release that absorbs open release
`X.Y.Z`'s issues and closes its tracking issue, passes over that release), and while an open PR
carries the `dependency-update` label, after first closing any whose fix
task completed (deleting its branch only for a same-repo PR with a
trusted author). A release or back-merge PR is adopted by its branch
only when it is a same-repo PR with a trusted author; a fork PR is
reported and never adopted. Preflight then prints the release's contents: the
pending-release table and the issues its `feature/` PRs close by a
trusted closing reference. The tracking issue's body carries those
contents and its state block. The issue is locked, and its state is
trusted only while every identity that authored, edited, closed or
reopened it holds the `human` role (a `human` login of
`vrg-trusted-authors` whose account is a GitHub user). Human-only. See the [vrg-release reference](dev/release.md)
and the [Releasing guide](../guides/releasing.md).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_release` |
| Args | `minor`/`major` (optional positional), `--without-deps`, `--allow-pending-deps`, `--epic OWNER/REPO#N` and `--task OWNER/REPO#N` (given together or not at all; the repo's ownership must name them, or be unowned with neither), `--resume [X.Y.Z]`, `--supersede X.Y.Z` (not with `--resume`), `--skip-audit`, `--output-window`, `--output-format`. `--no-promote`, `--no-install` and `--install` are removed and are an error |
| Preconditions | Human identity; `gh` authenticated and a reachable container runtime (docker or nerdctl) for `vrg-container-run`, which runs `git-cliff`. A fresh start also needs the root checkout on a clean `develop` that has not diverged from `origin/develop` (one that is only behind is fast-forwarded); a `--resume` runs only the host, auth and config checks |
| Failure mode | Fail-fast stages stop the run; deferred stages (including `update-deps`) record the failure, let later stages run except those the hold rule holds back, and are summarized at the end, with the tracking issue left open for `--resume` |
| Exit codes | 0 success, 1 any failure or refusal, 2 usage error (such as `--supersede` with `--resume`), 130 interrupted (Ctrl-C), 128 + the signal number when a stop signal ends the run (143 SIGTERM, 129 SIGHUP) |
| Status | Active |

### vrg-release-group

Read and change an epic's release groups: a batch of tasks of one development
epic (or a proxy of one) that ship together (epic vergil-project/.github#1672).
A group's membership is the latest `release-group <id> rev <n>` record in the
epic's comments, read only from the `human` and `agents` roles; a conflict,
an out-of-order revision, an edited record or a malformed one refuses that
group, and an outsider's edit of an epic comment refuses the whole epic.

In a forge clone (`origin` on the local Forgejo forge) it is refused: a
coordinated release group is GitHub-only, so run it from a GitHub clone.

- `list --epic <owner>/<repo>#<N>` prints one line per group,
  `G1 rev 3: <ref> <ref>` or `G2 rev 2: dissolved`; `--group <id>` narrows it
  and `--json` prints `{"epic", "groups"}`. Read-only.
- `set --epic <ref> --group <id> --member <ref> [--member <ref> ...] --reason <text> [--at-batch-stop]`
  posts the group's membership as its next revision (a new group is rev 1).
  A request the latest record already holds posts nothing and prints
  `G1 rev 3: already recorded`, so a retry is safe and needs no reason.
- `dissolve --epic <ref> --group <id> --reason <text> [--at-batch-stop]`
  posts the group dissolved. A dissolved ID is never reused.

Every posted record carries its `Reason:` line. Each incoming task must be
open and hold nothing (no open PR, no handed-off batch, no batch marker),
bar, with `--at-batch-stop`, the marker of the group's own batch. A group is
frozen while an open member has an open PR or a handed-off batch, and it
stops for the human once its batch has started, unless `--at-batch-stop` is
given. A group on a closed epic is never changed. Run the change from the
main clone of the members' repo, since batch markers are local. A refusal
exits 1 and names each problem; a conflict, an edited record or a skipped
edit names its comments, and the recovery is to read them in the web UI and
delete the bad one.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_release_group` (library: `vergil_tooling.lib.release_groups.record`) |
| Args | `list --epic <owner>/<repo>#<N>` (required), `--group <id>`, `--json` |
| Preconditions | GitHub App credentials for the epic's org |
| Failure mode | Refusals and read failures on stderr, nothing on stdout |
| Exit codes | 0 read, 1 refusal or read failure, 2 usage error |
| Status | Active |

### vrg-release-lock

Read the release lock of a repository: the ref
`refs/vergil/release-lock` on its origin, which a running `vrg-release`
holds so that nothing but the release's own PR merges into `develop`
(epic vergil-project/.github#1664). `status` prints the lock's holder,
version, tracking issue, stage, health, start, heartbeat and worktree,
whether it is stale and why, and the PRs it holds unarmed: the open,
non-draft PRs into `develop` with auto-merge off that the one PR path
accepts. Any identity may run it; it only reads. The lock is read as
written, with no trusted-author check, and a lock that cannot be read or
parsed is held, shown as `release lock: held, unreadable: <why>`.

A lock is **stale** by these rules, in order. A `running` lock with a
heartbeat under 900 seconds old is live, never stale, and no issue is
read. Otherwise a lock that names a tracking issue is stale exactly when
that issue is closed: an open one keeps it the human's, however old its
heartbeat. A lock that names none is not stale while an open release
tracking issue of its version with a trusted body exists (shown as its
tracking issue, `not in the lock`); failing that, it is stale once its
heartbeat is 900 seconds old. An unreadable lock is never stale.

```text
$ vrg-release-lock status
no release lock held
```

`--json` prints one object: the lock record's fields (`holder_identity`,
`holder_host`, `version`, `worktree`, `tracking_issue`, `stage`,
`health`, `broken_stage`, `started_at`, `heartbeat_at`, `token`; each
`null` with no readable record) plus `repo`, `held`, `sha` (the lock
ref's commit, `null` when absent), `error` (why a held lock is
unreadable, else `""`), `stale`, `live`, `reason`,
`judged_tracking_issue` (the issue the staleness verdict rests on, `""`
with none), `heartbeat_age_secs` (`null` with no readable record) and
`held_prs` (a list of `{"number", "url"}`). Every key is always present.
It is the machine-readable state a future auto-releaser reads.
`vrg-repo-status` shows the same text form in its Release lock section.

`break --reason "<why>"` is the human's escape hatch. It removes any held
lock, a live or an unreadable one included. It first records the reason
and the old lock's contents in `refs/vergil/release-lock-history` and, when
the lock names a tracking issue, as a comment there; then it deletes the
lock by compare-and-swap and runs the re-arm sweep over the PRs the lock
held. A live holder's heartbeat can rewrite the lock between the read and
the delete, so a lost delete is retried against a fresh read, up to three
attempts, while the lock is still the same holder's. A break that still
loses, finds the lock gone or taken by another holder, or fails once its
entry is written (the comment, the delete's push or the re-read), records
a `break-failed` entry and a comment, exits 1 and re-arms nothing. The one
exception is a delete whose push and the re-read that would confirm it both
fail: the lock may or may not have been removed, so the outcome is unknown.
Then no `break-failed` entry is written (the `break` entry stands), a comment
says the outcome is unknown and names both failures, the command exits 1,
prints that the outcome is unknown with both failures, tells the human to
check `vrg-release-lock status`, and re-arms nothing. It is
human only: refused under every agent identity and agent signal, as
`vrg-release` is. An agent never breaks a lock; it may only reclaim a
stale one. `--json` prints the result
as one object: `repo`, `action` (`break`), `old_sha`, `tracking_issue`,
`reason` and `rearm` (`armed`, `merged` and `held`, lists of PR URLs, and
`refused`, a list of `{"url", "reason"}`).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_release_lock` (`lib/release_lock/status.py`, `lib/release_lock/stale.py`, `lib/release_lock/reclaim.py`) |
| Args | `status` with `--json` (print one JSON object) and `--repo <owner>/<repo>` (default: the repository `origin` names); `break` with `--reason` (required, not blank), `--json` and `--repo` |
| Preconditions | `gh` authenticated, and `git` able to read the repository's origin over HTTPS; `break` also needs the human identity and write access to the repository |
| Failure mode | Any failed read (the lock ref, a tracking issue, the open-PR listing or a PR's admission check) or an `origin` that is not on github.com prints `ERROR:` on stderr with nothing on stdout; it is never shown as "no release lock held". A `break` with no lock held, a failed record (nothing is deleted), a delete that did not land, a delete whose outcome is unknown (its push and its re-read both failed, so the lock may or may not be gone), or a failed re-arm sweep after the delete prints `ERROR:` naming it |
| Exit codes | 0 the lock was read (held or not, stale or not) or broken and re-armed, 1 a failed read, a refusal or a failed break, 2 usage error |
| Status | Active |

### vrg-repo-owner

Take, give up, hand off, break and read the ownership of repos for a coordinated
release, and read a coordinated release task's group and set its members'
`Coordinated release:` lines (epic vergil-project/.github#1818). The ownership of each repo is the
ref `refs/vergil/repo-owner` on its origin, with its history in
`refs/vergil/repo-owner-history`; nothing else records it. `take` takes every
repo of a coordinated group for one release task, all or nothing, in sorted
order: a repo held by anything else gives back the repos this run took, and
every hold is reported at once, each with its epic, task and run. A take
resolves each repo's main clone under the roots first, so a missing clone
takes nothing. `--wait` retries every five minutes while the only holds are by
other tasks. `give-up` gives up what the run holds for the task, refusing any
record bound to another run or task. `handoff` records the run's hand-off of
the repos in `handoff.json`, bound to the run identity in `run.json`, and
`--check` verifies it. `break --repo <owner>/<repo> --reason "<why>"` is the
human's escape hatch: it refuses every agent identity and agent signal before
anything is read, resolves no clone, records the old ownership and the reason in
the history and on the owning task, then deletes the ref by compare-and-swap. A
delete that does not apply deletes nothing: a compare-and-swap mismatch, or a
ref already absent at the delete. It records a `break-not-applied` entry and a
follow-up comment, and exits 1.
`take` creates `run.json` in its `--run-dir` with a fresh
token when it is absent, and reads it when present; a run directory whose levels
fail the state checks is refused, never repaired. `give-up` and `handoff`
read the identity and fail when `run.json` is absent. `status` is a read-only listing that needs no run identity and takes no `--run-dir`. `status` prints each repo's owner, age and staleness:
with no `--repo` it covers the fleet's repos under the roots, and with
`--repo` it reads those alone, needing no clone. Every take and give-up is
recorded in the history with its actor.

`group --epic <ref> --task <ref> [--json]` is read-only. It prints a coordinated
release task's group as its members' `Coordinated release:` lines show it, checked
for one share per repo: each member with its line, then each repo with its
members. Exit 0, or 1 naming what refuses the group. `member --task <ref>
(--set <ref> | --clear) [--json]` sets, replaces or clears a task's one
`Coordinated release:` line. It is the only writer of that line. It refuses with
exit 3, naming the repo, when a repo of the group is owned by the group's task,
or when a repo's ownership ref cannot be read. When the task already carries the
line it exits 0 with no write.

**Reading the ownership history.** `status` shows only each repo's current owner,
and no command prints the history. The history is the ref
`refs/vergil/repo-owner-history` on the repo's origin, with one commit per entry,
each on the entry before it. Each commit holds one file, `repo-owner-history.json`,
with the keys `action` (`take`, `give-up`, `break` or `break-not-applied`),
`record`, `actor`, `at` and `reason`. To read it, fetch the ref, then list and
show its commits:

```bash
vrg-git fetch origin refs/vergil/repo-owner-history
vrg-git log FETCH_HEAD
vrg-git show <commit>:repo-owner-history.json
```

This reads the history with no trusted-author check.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_repo_owner` (`lib/repo_owner/`: `run.py`, `clones.py`, `take.py`, `stale.py`, `status.py`) |
| Args | `take --epic <ref> --task <ref> --run-dir <path> --repo <owner>/<repo>` (repeatable), with `--root DIR` (repeatable), `--wait` and `--json`; `give-up --task <ref> --run-dir <path>` with `--repo` (repeatable; default: the repos `taken.json` lists); `handoff --run-dir <path> --repo <owner>/<repo>` (repeatable), with `--check`; `status` with `--repo` (repeatable), or `--root` and `--json` with no `--repo`; `break --repo <owner>/<repo> --reason "<why>"` (human only); `group --epic <ref> --task <ref>` with `--json`; `member --task <ref>` with `--set <ref>` or `--clear`, and `--json` |
| Preconditions | `gh` authenticated and `git` able to read the origins over HTTPS; `take` and status without `--repo` also need the repos' main clones under the roots (default: the platform's repo roots) |
| Failure mode | A ref that cannot be read or parsed is held and reported, never read as free: `take` reports it as `unreadable` and `status` as an error for that repo. A failed give-back names each repo still held. A failed read prints `vrg-repo-owner:` on stderr |
| Exit codes | `take`: 0 taken, 3 held by another task only, 4 held by another run of this task (or by this task with another group), 5 a ref unreadable, 1 any other failure. `give-up` and `handoff`: 0, or 1 naming what is still held or differs. `status`: 0 on a complete read, 1 if any repo could not be read (the rest are still printed). `break`: 0 broken, 1 a refusal, a failed record or a delete that did not apply. `group`: 0, or 1 naming what refuses the group. `member`: 0 (set, replaced, cleared, or unchanged), 3 refused naming the repo, 1 a line or group that cannot be read. 2 usage error |
| Status | Active |

### vrg-release-record

Read a task's `Released:` record, which `vrg-release` posts, as release
evidence. `check` reads every comment on the task and uses the newest record
that counts (its comment's author and last editor hold the `human` role);
every other comment is reported on stderr, metadata only. It then checks that
the merge commit of each closing PR of the task whose closing reference
passes the release's trust rule, read from GitHub and never from the record,
is an ancestor of the record's tag, in a temporary bare fetch of the task's
repo. A record that ancestry does not confirm is a failed verdict, never a
pass. It prints one JSON object: `task`, `verdict` (`pass`, `fail` or
`none`), `record` (`version`, `tag` and the Release `url`, or `null`),
`ancestry` (`pass`, `fail` or `null`) and `warnings`. A deployment task
confirms a blocked-by task's release with it. See the
[vrg-release-record reference](dev/release-record.md).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_release_record` |
| Args | `check OWNER/REPO#N` |
| Preconditions | `gh` authenticated; the trusted-authors configuration; read access to the task's repo for `git ls-remote` and `git fetch` |
| Failure mode | A failed or incomplete GitHub or git read is an error on stderr, never "no record" |
| Exit codes | 0 `pass`, 3 `fail`, 4 `none` (no counting record), 1 an error, 2 a usage error |
| Status | Active |

### vrg-plugin-loaded

Check that the plugin release carrying the given tasks is loaded in every
running Claude Code session, read-only and deterministically. It runs the
[`vrg-release-record`](#vrg-release-record) check on each task (every task must
pass), then requires an install of the plugin (`--plugin`, default `vergil`) in
`~/.claude/plugins/installed_plugins.json` at that release version or later
whose `gitCommitSha` carries the release tag's commit, then reads each session
transcript under `~/.claude/projects/*/*.jsonl` active since that install that
uses the plugin and requires each to have started or reloaded
(`/reload-plugins`) after it. It prints JSON with `--json` and names every
failed check. See the [vrg-plugin-loaded reference](dev/plugin-loaded.md).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_plugin_loaded` |
| Args | `--task OWNER/REPO#N` (repeatable, one repo), `--plugin NAME`, `--claude-dir DIR`, `--json` |
| Preconditions | `gh` authenticated and the trusted-authors configuration (for the release check); read access to the task's repo for `git ls-remote` and `git fetch`; a Claude Code directory with `plugins/installed_plugins.json` |
| Failure mode | A failed read, or a missing or malformed `installed_plugins.json`, `projects` directory or transcript, is an error on stderr, never a pass |
| Exit codes | 0 all checks pass, 3 a check failed, 1 an error, 2 a usage error |
| Status | Active |

### vrg-promote

Move the rolling `vX.Y` tag to release `vX.Y.Z`. It is human-only: it
refuses any agent identity, failing closed on any agent signal
(`is_agent() or any_agent_signal()`), once its arguments are parsed and
before any other output or git call, so `--help` still prints the usage.
`vrg-release`'s promote stage uses the same library and the same refusal.
The refusal stops an agent from running it by mistake; it is not a security
boundary, because the identity signals come from the caller's environment.
The `Tag protection` ruleset on GitHub, which only the repository Admin
role and the org automation App bypass, is what enforces who can move the
tag.

The target must be an existing `vX.Y.Z` tag on origin whose commit is
merged work and that has a published (non-draft) GitHub Release; any other
target is refused. Merged work is a commit on origin's `main`, or that
release's freeze commit, the shape vergil-actions' CD tags: a commit with
exactly one parent, that parent on origin's `main`, the subject
`chore(release): freeze internal refs to vX.Y.Z`, and a change from the
parent in which every file is a regular file whose new content is exactly
what `vrg-freeze-refs` makes of the old one for origin's repo and that tag,
with no file added, deleted, renamed or re-moded. A refusal names the rule
that failed. origin's push URL must name the same GitHub repo as
its fetch URL. Every run, `--dry-run` included, first runs
`git fetch --tags --force origin +refs/heads/main:refs/remotes/origin/main`,
so the checks run against origin's current state. That fetch overwrites
local tags with origin's.

It prints the origin repo and the tag move, for example:

```text
origin: vergil-project/vergil-claude-plugin
v2.1 1a2b3c4d5e6f -> v2.1.50 fc17882a9b0c
```

`--dry-run` prints the same lines, after the same target check, and stops
(with `--yes` too). `--yes` prints them and moves the tag with no prompt, so
it needs no terminal and can run from a script. Otherwise it prints them to
stderr, asks `Move vX.Y on <repo>? [y/N]` there, and moves the tag only on
`y` or `yes`; the move and the prompt go to stderr so a redirected stdout
cannot hide them. It refuses to prompt unless both stdin and stderr are
terminals: with no terminal to confirm on, it refuses and names `--yes`.
Before it pushes it re-resolves the move and refuses if anything changed
since it was confirmed, and resolves the local release tag once and checks
that it is the confirmed commit. It then pushes that tag object, by its id,
to the rolling tag's ref
as a compare-and-swap (`--force-with-lease` on the rolling tag's value on
origin, empty when the tag is new), so it overwrites exactly the tag that
was shown, or is refused. The local rolling tag is updated only after origin
accepts the move. When the rolling tag already points at the release, it
prints only the "already promoted" line, asks nothing and pushes nothing.

When `vrg-release`'s promote stage calls it, the GitHub Release read retries
a 404 for a short budget, since that Release was just published. A version
given to `vrg-promote` is read once, so a missing Release is refused at once.
The read names `github.com/<owner>/<repo>`, the host origin was checked
against. A missing GitHub token, or GitHub App credentials that cannot give
an installation token, print the same guided message as other `vrg-*`
commands; any other failed GitHub or git call prints `Error: …`. If a push
fails, it reads origin's rolling tag back: when origin holds the release (an
earlier attempt landed before the connection dropped), the move is reported
as done.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_promote` |
| Args | `version` (positional, default: the `VERSION` file), `--dry-run`, `--yes` |
| Preconditions | Human identity; run in the repo's checkout; a terminal to confirm on, unless `--yes` is given; push access to origin |
| Failure mode | Exit 1 with a message on stderr. An agent identity, a run with no terminal and no `--yes`, a declined or unanswered confirmation, and a missing `VERSION` file each print their own `vrg-promote:` or plain message; a refused target, a move that changed since it was confirmed, an unreadable `VERSION` file, and a failed git or GitHub call print `Error: …`; a missing GitHub token or unusable GitHub App credentials print the guided `vrg-promote:` message |
| Exit codes | 0 success (including "already promoted" and `--dry-run`), 1 refusal or error |
| Status | Active |

To roll a release back with `vrg-promote`, follow the
[rollback runbook](../guides/releasing.md#rolling-back-a-release).

### vrg-version

Print or bump the repo's version. `show` prints the current version
(`--major-minor` for `X.Y` only, `--ref` to read it from a git ref); `bump`
increments `patch` (default), `minor` or `major` and prints the new version.
For a Python or Rust repo, `bump` then refreshes the lockfile (`uv lock`,
`cargo update --workspace`) in the dev container, through
`vrg-container-run`, so no host toolchain is needed. In a Rust repo, `bump`
first sets the bumped workspace crates' own entries in `Cargo.lock` to the
new version, so the lockfile already matches `Cargo.toml` when
`vrg-container-run` builds the dev image and its `cargo fetch --locked`
warmup finds nothing stale; `cargo update --workspace` then runs as before.
A bump is all or
nothing: when any step fails, the lockfile refresh included, `bump` puts
`VERSION`, the language manifest, the secondary version files and the
lockfile back as they were, says so on stderr and exits non-zero. Used by
the CD workflows to read the release version.

In a TypeScript repo the version is also kept in `package.json`. `show`
fails, naming the fix, when `package.json` is missing, cannot be read or
parsed (not UTF-8, not JSON), has no `version`, or holds another version
than `VERSION`; `vrg-validate`'s TypeScript pre-gate
makes the same check on the PR. `bump` rewrites only the top-level `version`
of `package.json` and the two root version fields of `package-lock.json`
(its top-level `version` and `packages[""].version`), keeping every other
byte. It runs no npm, so no script runs and no dependency moves. Before
writing any file, `bump` fails, naming the file and the fix, when either
file is missing, `package.json` does not hold the current version, or the
lockfile lacks a root version field; a file it cannot write fails the bump.

In a Rust repo the version is read from `[package].version` when it is a
string, and from `[workspace.package].version` in a virtual workspace or
when `[package]` inherits it (`version.workspace = true`). `bump` rewrites
the key in that table only, never a `[workspace.dependencies]` entry, and
members that inherit the version follow it. A `Cargo.toml` with neither
version fails, naming both tables. Before writing any file, `bump` also
fails, naming each entry, when the new version would not satisfy a
versioned path dependency on a bumped workspace member (for example `0.1.3`
to `0.2.0` under `^0.1.3`).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_version` |
| Args | `show [--major-minor] [--ref REF]`, `bump [{patch,minor,major}]` |
| Preconditions | Run from the repo root; `bump` in a Python or Rust repo needs a running container runtime (a TypeScript repo does not) |
| Failure mode | An expected failure (a missing `VERSION`, a missing or invalid `vergil.toml`, a language version file that disagrees with `VERSION`, a `Cargo.toml` with no version, a TypeScript repo's `package.json` or `package-lock.json` problem, a failed `git show` or lock command) is one line on stderr, `vrg-version: <message>`, and exit 1, not a traceback; for `package.json` or `package-lock.json`, the message names the fix. Any other error keeps its traceback |
| Exit codes | 0 success, 1 error |
| Status | Active |

### vrg-resolve-tracking-issue

Print the tracking issue number of the PR that produced a commit, from
the PR body's `Ref #N` linkage. The body is read through the trust layer:
a body an untrusted identity wrote or edited is a stop, reported by
metadata only. The PR is found from the commit
subject (the merge-commit `Merge pull request #N from …` pattern, then the
squash-merge `… (#N)` pattern), then from the GitHub API's
commit-to-pulls lookup, which takes only the commit's merged PR: with
none merged it is an error naming the PRs found, never the first of them.
`--pr` skips the lookup. No workflow calls it: vergil-actions' former
caller, the `version-bump-pr` composite action, has been removed, so it is
a manual tool.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_resolve_tracking_issue` (patterns: `lib/linkage.py`) |
| Args | `--commit` (default: HEAD), `--pr N` |
| Preconditions | Git repo; `gh` authenticated for the current repo; the trusted-authors configuration |
| Failure mode | `ERROR:` on stderr naming what was tried; a commit whose PRs include no merged one, or a PR with no body, an untrusted body or no `Ref #N` linkage, is an error |
| Exit codes | 0 success (issue number on stdout), 1 no merged PR found, an untrusted body or no linkage, 2 git, GitHub API or trust-layer read failure (a malformed response included) |
| Status | Active |

### vrg-update-deps

Update the repo's dependencies to the newest versions their declared
bounds allow, in a `deps/update-<version>` managed worktree: run the
applicable updaters (`python`, `cargo`, `npm`, `vergil`, `images`, then the repo
`hook`), validate once, open a `dependency-update`-labelled PR, and
merge it. A no-op run opens no PR. A validation or merge failure leaves
the PR open and files a fix task; an updater or hook failure opens no PR
but still files a fix task. Every run prints the held-back report.
`vrg-release` runs the same pipeline as its `update-deps` stage.
Human-only. See the [vrg-update-deps reference](dev/update-deps.md) and
the [dependency-update reference](dependency-update-config.md).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_update_deps` |
| Args | `--only NAME[,NAME]`, `--skip NAME[,NAME]`, `--vergil X.Y` (mutually exclusive), `--output-window`, `--output-format` |
| Preconditions | Human identity; on `develop`, clean working tree, local develop matches `origin/develop`; `gh` authenticated; no existing `deps/update-<version>` branch |
| Failure mode | Updater, validation and merge failures are recorded, the worktree is cleaned up, then the run exits non-zero |
| Exit codes | 0 success or no-op, 1 failure or refusal, 130 interrupted (Ctrl-C), 128 + the signal number when a stop signal ends the run (143 SIGTERM, 129 SIGHUP) |
| Status | Active |

### vrg-upstream-refresh

Run the repo's `[upstream-refresh].hook` in a fresh clone of
`develop`, check the patch against the repo's path fence
(`[upstream-refresh].paths`), and open an
`automation/upstream-refresh/<run-id>` PR that merges itself once CI
passes. It runs in two halves split by the key boundary: `prepare`
runs the hook with no credentials and writes a patch; `publish` holds
the automation App's key, applies the patch on the recorded `develop`
commit in its own clone, checks the fence, commits as the App's bot,
and waits until the PR merges, renewing and revoking its token as it
goes. A no-change run still closes an earlier run's open PR. With no
mode, both halves run in one process for a human's local run.
`--dry-run` runs prepare and the fence and pushes nothing. It never
touches the caller's checkout, and never runs dependency updaters,
validation or a release. See the
[upstream-refresh reference](upstream-refresh-config.md).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_upstream_refresh` |
| Args | `prepare --out DIR`, `publish --from DIR`, or no mode (prepare and publish in one process); `--repo OWNER/NAME` (default: `$GITHUB_REPOSITORY`, then origin); `--dry-run`, with `--rules-from PATH` to read the fence rules from a branch's `vergil.toml` |
| Preconditions | `[upstream-refresh]` in `vergil.toml` on `develop`. Agent identities may run `--dry-run` only. Under GitHub Actions: publish needs `VRG_AUTOMATION_APP`, `VRG_AUTOMATION_CLIENT_ID` and `VRG_AUTOMATION_PRIVATE_KEY`; prepare refuses them; the combined mode is refused |
| Failure mode | A hook failure, untracked files, a patch that does not apply, a recorded commit no longer on `develop`, or a fence violation stops the run before any push, naming the cause on stderr |
| Exit codes | 0 merged or nothing to change, 1 failure or refusal (usage errors included), 2 PR opened but not merged (PR and reason named), 130/143 interrupted |
| Status | Active |

### vrg-finalize-pr

**On a forge clone** the watch waits for the human to merge each listed PR
on the forge: there is no auto-merge and no release lock to read, and a PR
is never merged or re-armed by the tool. The settle phase closes the PR's
`Closes` issues that the forge left open itself, with a completion comment.
It skips the security advisory sync (security records are issues on a
forge, so there is nothing to sync) and the CD run check (a forge has no CD
workflow run), and `--release` is refused. A PR closed without a merge ends
`failed: closed`; one still open at the deadline ends `timed out`.

Watch a batch of auto-merging pull requests, then settle `develop` once
(epic vergil-project/.github#1218). It never merges a PR and never turns
auto-merge off: `vrg-submit-pr` turned auto-merge on, and GitHub
merges each PR once its required checks pass. The watch judges no head of
an open PR (the one PR path judges each before it is pushed), and follows
every listed PR until it has merged or failed (CI, cancelled, a conflict,
closed, refused, not a develop PR), or the
batch deadline (`$VRG_FINALIZE_DEADLINE`, default 7200s) passes (a PR the
release lock still holds then ends *held by release*). The watch reads the
release lock on every poll: a PR a release holds is reported as held, a
stale lock is reclaimed, and with no lock held an unarmed PR is re-armed
through the one PR path, the one way it turns auto-merge on (see
[Under the release lock](dev/finalize-pr.md#under-the-release-lock)). If any PR
merged, the settle phase closes any issue GitHub left open and syncs the
security advisories that the closed `security` issues name (a broken pair or
a failed sync exits 1; see
[vrg-finalize-pr](dev/finalize-pr.md#sync-the-advisories-of-the-closed-issues)),
then, under the checkout lock, switches to the target branch, fast-forwards it, deletes the
merged PRs' branches and worktrees and other merged local branches, deletes
each merged branch's PR-workflow relay ref
(`refs/vergil/pr-workflow/<branch>`) and sweeps any orphaned relay ref
whose branch is gone (issue #2369), prunes remotes, provisions the dev
image and runs one validate. It then reports the synced head's CD run
without waiting (`--wait-cd` waits), lists every PR as merged or not
merged with the next step, and, with `--release`, chains into
`vrg-release` on full success. `--cleanup-only` runs the settle phase with
no PRs. It also removes each merged branch's
cached dev images and sweeps cached images whose branch is live in no
repo of the platform repo set, as `vrg-container-cache prune` decides it
(skipped on the physical host, which has no default repo set); a failed
image removal is reported as a warning, never a failed finalize
(issue #3566). A
merged/closed worktree the sweep cannot remove — a dirty tree, or a
reused branch name with unmerged commits (issue #1719) — is surfaced
**prominently after the pipeline** rather than buried in the stage log;
`--clean-dirty` opt-in clears one whose only dirt is untracked
build/validation output, after showing the paths and confirming
(issue #2348).
A worktree's branch matches only a same-repo PR with a trusted author
(`vrg-trusted-authors`): a fork PR on the same branch name is reported on
stderr, metadata only, and never watched or taken as merge evidence, and
several open PRs on one branch are an error naming them.
A batch PR (more than one `Closes` line, one commit per issue, epic
vergil-project/.github#1019) is watched like any other: `vrg-submit-pr`
turned its auto-merge on with the rebase method, so `develop` gets one
commit and one changelog entry per issue. See
[vrg-finalize-pr](dev/finalize-pr.md).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_finalize_pr` |
| Args | `PR` (a number or URL, or a comma list of them; optional), `--all`, `--cleanup-only`, `--target-branch` (default: develop), `--wait-cd`, `--release`, `--clean-dirty`, `--dry-run`, `--yes`. `--strategy`, `--no-wait-cd`, `--skip-post-checks`, `--install`, `--no-install` and `--allow-provenance-violation` are removed and are an error |
| Preconditions | Must run from the main worktree, `vrg-container-run` on PATH |
| Failure mode | An unmerged PR exits 3 and a develop that did not validate exits 4; a watch that cannot read a PR, a failed or ambiguous branch PR lookup, a failed close of an issue, a failed sync or cleanup, or a dirty working tree exits 1 |
| Exit codes | 0 full success, 1 a tool or usage error, 3 develop healthy but not every PR merged (or one merged with a provenance violation), 4 develop did not validate (with `--wait-cd`, or CD did not succeed), 5 the chained release failed, 6 develop healthy and every PR that did not merge held by release (run it again) |
| Status | Active |

### vrg-branch-sweep

Report, or with `--apply` delete, a repo's finished remote branches: the
newest PR is merged or closed, none is open, and the branch tip still equals
that PR's head. The safety net behind the delete-on-merge repo setting and
the delete-on-close rule (issue #3332). Never deletes the default branch,
`develop`, `main`, `gh-pages`, a protected branch (branch protection or any
ruleset rule), a branch with no PR, or a branch whose name was reused
(issue #1719). Only a same-repo PR with a trusted author counts, read through
the trust layer; any other is reported on stderr by metadata only. See [vrg-branch-sweep](dev/branch-sweep.md).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_branch_sweep` |
| Args | `--repo OWNER/NAME` (default: the current repo), `--apply` (default: dry run) |
| Preconditions | `gh` authenticated with read access (delete access for `--apply`) to the target repo; the trusted-authors configuration |
| Failure mode | A per-branch `gh` or trust-layer read error is reported on that branch's line, the rest are processed, then exit 1 |
| Exit codes | 0 success, 1 any branch error, listing failure or auth failure, 2 bad arguments |
| Status | Active |

### vrg-ops-report

Report an unattended job's result on its ops issue (epic
vergil-project/.github#1494), once at the end of the job's run. The report
key is the repo and a stable job name, never the workflow file: the ops
issue is the open issue in `--repo` titled `ops: <repo> / <job> failing`,
labelled `ops-report` and opened by the org's automation App. `--results`
combines the GitHub job results of every job that makes up the named job:
any `failure` wins, then `cancelled`, then `success`; all `skipped` reports
nothing. A failure or cancel opens the issue in `--repo`, linked as a
sub-issue under the org's operations epic (`Epic (operations): <org>`, in
`<org>/.github`), naming the job, run,
step, date and the most recent closed ops issue with the same title
(`previous occurrence: #N`), or comments on the open one. A success
comments `ops-report: recovered` only on the first green run after a
failure or cancel, and otherwise does nothing. Two open ops issues for one
key get the report on the oldest, naming the others. The capacity of the operations epic's
[chain](../standards/github-issues.md#chained-epics) is checked
before an issue is created, so a refusal (a closed epic, the nesting limit)
creates nothing. An issue found or
created that is not linked in the operations epic's chain is linked. After a
create it waits until the lookup lists the new issue, so the next run finds
it. It then looks again: when a concurrent run opened an older open ops issue
for the same key first, the report is posted as a comment on that older issue
and the run's own new issue is closed as not planned, naming the older one
(`Duplicate of #N`). This is the one case in which it closes an issue, and it
never closes one it did not create. The check narrows a race between runs
without closing it: a re-check that does not yet list the older issue leaves
both open for a human to close. Every read goes through the trust layer:
only issues, and report comments, written by the automation App count, so
an outsider's issue with the same title or an outsider's
`ops-report: recovered` comment is ignored. An open ops issue the App
opened whose body someone else edited, or that someone else renamed, is
skipped too, so the next failure opens a new issue; the new issue names
each skipped one by number only
(`skipped (edited by someone other than the App): #N`), never quoting it,
and leaves it open with no comment. An outsider-opened issue with the same
title is never named. Issue text carries the run link,
job, step, date and issue numbers only, never log text.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_ops_report` (library: `lib/ops_report.py`) |
| Args | `--repo OWNER/NAME`, `--job NAME`, `--results R[,R…]` (each `success`, `failure`, `cancelled` or `skipped`), `--run-url URL`, `--step NAME` (optional) |
| Preconditions | The automation identity: `VRG_AUTOMATION_APP` set and the token verified as that App's (every other identity is refused before any read); the trusted-authors configuration (`VRG_TRUSTED_AUTHORS` under Actions) |
| Failure mode | A refused identity, a trust-layer read failure, a failed create, comment, label or link, or a created issue never listed exits 1 with the error on stderr, naming any issue it created |
| Exit codes | 0 on every outcome (`created`, `commented`, `recovered`, `nothing`), 1 any read, write or identity error, 2 bad arguments (a missing flag, or an invalid `--repo`, `--job`, `--results`, `--run-url` or `--step` value), before any identity check or read |
| Status | Active |

### vrg-issue-create

Create an issue and link it under an epic (a native sub-issue) in one step.
It is the sanctioned issue-creation path: `vrg-gh` denies raw
`gh issue create`. `--epic` takes `adhoc`, `intake`, `planning`, `hoshin`
(the org's hoshin epic, always in `<org>/.github`), `operations` (the org's
operations epic, `Epic (operations): <org>`, also always in `<org>/.github`
and created on first use), `#N` (read against the target repo's epic home) or
`owner/repo#N`. A `planning` item is created in the planning epic's home, `<org>/.github`, even when `--repo` names a member repo, because the planning epic's docs PR can close only an item in its own repo; a stderr note says so. `--kind` stamps an
operational (`validation`, `deployment` or `coordinated-release`) or
`retrospective` label and body scaffold, and `--blocked-by` stamps a
`Blocked-by:` reference. With `--kind validation`, `--kind deployment` or
`--kind coordinated-release`, `--body-file` fills the scaffold from a file's
`## Intro`, `## Preconditions`, `## Procedure` and `## Acceptance` sections (all
required) and, for deployment only, an optional `## Human-run steps`, or, for
coordinated-release only, an optional `## Release order`; the scaffold keeps its
frame, and an omitted optional section is dropped. For validation and deployment,
`## Time limit` (how long the task may run before it stops as for a failed check)
and `## Backout` (how the whole task is undone, back to the working state from
before its first change) are optional and render between the procedure and
`## Acceptance criteria`, Time limit then Backout. A deployment whose `## Intro`
has a line exactly `Mode: live-change` (surrounding whitespace ignored) is a
live-change task and must have `## Backout`; a file without one is refused,
naming it. Coordinated-release refuses both sections. `--kind retrospective`
refuses `--body-file`. A `--kind coordinated-release` task submits a coordinated
release group (epic vergil-project/.github#1818): its procedure runs the
`issue-coordinated-release` skill, which reads the group with
`vrg-repo-owner group`. With `--kind coordinated-release`, `--blocked-by`
refuses a ref that carries a `Coordinated release:` line, because such a ref is
a member of a coordinated group and the members' lines are that link. The issue is linked into the epic's
[chain](../standards/github-issues.md#chained-epics), and the chain's capacity
is checked before the issue is created: a closed epic (never reopened) and an
epic at GitHub's nesting limit are refused by name with nothing created. If the link fails after creation, the
created issue's URL is reported for recovery with `vrg-epic-move`, or, when
the chain refused the link, with a note that `vrg-epic-move` would be refused
the same way.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_issue_create` |
| Args | `--epic` (required), `--title` (required), `--body` / `--body-file`, `--label` (repeatable), `--assignee` (repeatable), `--repo OWNER/NAME`, `--kind {task,coordinated-release,deployment,validation,retrospective}`, `--blocked-by REF` (repeatable) |
| Preconditions | GitHub App credentials for the target org |
| Failure mode | Refusals (a closed epic among them, before anything is created) and a failed link are reported on stderr; a failed link names the created issue |
| Exit codes | 0 created and linked, 1 error |
| Status | Active |

### vrg-issue-read

The trusted read command for skills: it prints only the content the trust
layer (`lib/trust.py`) trusts, so skills use it instead of raw `vrg-gh` body,
comment, review, search and list reads. Every untrusted item is reported on
stderr as metadata only (repo, number, kind, login, time and field), never
its text.

**One item:** `vrg-issue-read OWNER/REPO#N`. It prints the trusted body, then
each trusted comment and, with `--pr`, each trusted review and inline review
comment, each under a header naming its ID, its author's role and its time.
`--json` prints `{"repo", "number", "issue", "reviews"}`, with the layer's
`IssueContent` and `PRReviewContent` (`null` without `--pr`). A body is
trusted when its author and every editor hold a trusted role; when it is not
(an outsider-opened item, or a body an untrusted identity edited), the
command prints the stop error and exits 3 before printing anything.
`--allow-untrusted-body` is only for listing or display reads: the body is
then left out and reported.

**A search or a list:** `vrg-issue-read --repo OWNER/REPO` or
`--owner ORG`, with `--search QUERY` (GitHub search syntax, for example
`"Fixture run" in:title`). It prints only the results whose body and title
are trusted: the body by the rule above, and the title when everyone who
renamed the item holds a trusted role. Each other result is reported, never
dropped. A `--repo` read without `--search` lists the repository's issues
(or, with `--pr`, its pull requests) newest first, read from the repository
itself; with `--search` or `--owner` it runs GitHub's search, scoped by the
flag, and a query may not add its own `repo:`, `org:`, `user:` or `owner:`
qualifier. `--state` is `open` (the default), `closed` (for pull requests,
merged ones included, in both modes), `merged` (pull
requests only) or `all`. Text output is one line per result,
`<repo>#<n> [<state>] <title> (<labels>) <url>`, with a count of trusted and
skipped results on stderr. `--json` prints an array of `{"repo", "number",
"kind", "title", "url", "state", "labels", "author_role"}`; a pull request
also carries `linked_issues`, the issues its trusted body links by a `Ref`
or `Closes` line (`{"repo", "number", "keyword"}`).

`--roles human,agents,automation` narrows the roles trusted, in both modes.
An item from a trusted role left out this way is reported on stderr as
`ignored content from a trusted role this reader does not accept: …
(not-accepted)`, never as untrusted content; under GitHub Actions it is
counted on a line of its own.

**On a forge origin:** when the clone's `origin` is on the local forge, one
item is read from the forge, not from GitHub. Each author is judged by the
forge account's login alone, compared exactly against the `human` and
`agents` lists: there is no account-type check, no `[bot]` or `app/` is
stripped, and there is no automation role. `Ghost`, and a migrated item with
no recorded original author, are untrusted; the original GitHub author a
migration recorded never grants trust. The forge keeps no edit history, so no
edit is judged and no comment is reported as edited. A comment count the
forge does not confirm is a read failure (exit 1), never a partial read.
`--pr` and a search or list are not supported on a forge origin yet: each
exits 1 with an `ERROR:` line and reads nothing. The relay-ref read the PR
workflow makes is refused there too, naming the origin, because the forge
carries no GitHub author link to judge by.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_issue_read` |
| Args | `OWNER/REPO#N`, or `--repo OWNER/REPO` / `--owner ORG` with `--search QUERY` and `--state {open,closed,merged,all}`; `--pr`, `--allow-untrusted-body` (one item only), `--roles`, `--json` |
| Preconditions | GitHub App credentials for the target org; the trusted-authors configuration (`vrg-trusted-authors`) |
| Failure mode | A read failure (an API error, a missing field, a page not read in full, or a search matching more than the 1,000 results GitHub's search returns) prints `ERROR:` on stderr and nothing on stdout |
| Exit codes | 0 success, 1 read failure or no trusted-authors configuration, 2 bad arguments, 3 untrusted body |
| Status | Active |

### vrg-epic-create

Create a top-level epic (labelled `epic`, no parent) in its home repo, the
target's `<org>/.github`.
The sanctioned path for creating epics, used by the `epic-create` skill.

The epic also gets its **category label**, derived from its other labels:
`epic-management` for an intake, planning, deferred, hoshin or operations
epic (`--label intake` and so on), `epic-development` for a plain epic, and nothing more for
an ad-hoc epic, whose `ad-hoc` label is its category label. Every label is
created in the home from the label registry before the epic is. It refuses,
creating nothing, a `--label epic-development` or `--label epic-management`
(the category label is never given by the caller) and labels that mark two
categories at once (for example `--label ad-hoc --label proxy`). The category
labels are for display only: no tool reads them to decide behaviour.

`--proxy-for OWNER/REPO#N --repo OWNER/NAME` instead ensures the **proxy
epic** for a development epic in another org (its primary): an epic in the
target's `<owner>/.github`, titled `Epic (proxy): OWNER/REPO#N — <primary
title without "Epic: ">` and labelled `epic` + `proxy`, whose body carries the
line `Primary: OWNER/REPO#N`. It then posts a comment on the primary carrying
`Proxy: <owner>/.github#<N>`, alone on its line. An open proxy for the primary
is reused. When the primary's only proxy is closed, the command refuses before
any write, naming the proxy: the tooling never reopens a closed epic. A person
may reopen it by hand, and a re-run then reuses it. A reused proxy whose title
differs from the derived one is retitled, so a re-run brings an older proxy up
to date; a proxy is found by its `Primary:` line and labels,
never its title. The comment is posted only when no trusted comment on the
primary already names the proxy, so a re-run on an up-to-date proxy writes
nothing. The `Primary:` lines and `Proxy:` comments are read through the
trust layer: a comment it does not trust is left out and reported on stderr,
and a proxy body it does not trust stops the command. It refuses, before any
write, a primary in the
target's own org and a primary that is not an open development epic (a standing
epic, a proxy, an archive or a closed epic), and a body or comment list the
trust layer does not trust or cannot read in full. It reads and writes each org
under that org's App token. The title and body are derived, so it takes no
`--title`, `--body`, `--body-file`, `--label` or `--assignee`.

`--standing KIND --org ORG` instead ensures ORG's standing epic of that kind
in `ORG/.github`, where `KIND` is `intake`, `planning`, `deferred`, `hoshin` or
`operations`: it creates the epic if absent (titled `Epic (<kind>): ORG`,
labelled `epic`, the kind and `epic-management`) and reuses it otherwise, then
prints `<Kind> epic: ORG/.github#N`. It creates no task. It takes the same path
as `vrg-issue-create --epic KIND` on first use, under ORG's App token. The
title, body, labels and home are derived, so it takes no `--title`, `--body`,
`--body-file`, `--label`, `--assignee` or `--repo`, and it is refused with
`--proxy-for`. The ad-hoc epic is per repo: `vrg-adhoc-epic ensure` provisions
it.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_epic_create` |
| Args | `--title` (required unless `--proxy-for` or `--standing`), `--body` / `--body-file`, `--repo OWNER/NAME`, `--label` (repeatable), `--assignee` (repeatable), `--proxy-for OWNER/REPO#N` (needs `--repo`), `--standing {intake,planning,deferred,hoshin,operations}` (needs `--org`), `--org ORG` (`--standing` only) |
| Preconditions | GitHub App credentials for the target org (with `--proxy-for`, for both orgs) |
| Failure mode | Error on stderr; a refused label set writes nothing, a failed label create creates no epic, a `--proxy-for` refusal or link error writes nothing, and a `--standing` refusal (a flag it derives, no `--org`, or an org with no `.github`) writes nothing; two open standing epics with the same title, or a new one that is not listed in time, is an error naming them |
| Exit codes | 0 created (or, with `--proxy-for` or `--standing`, ensured), 1 error or refusal |
| Status | Active |

### vrg-epic-docs

Write an epic's **Documents** section, the marked block at the top of its body
that links the epic's spec, plan and retrospective or notes why one does not
exist (see
[The Documents section](../standards/github-issues.md#the-documents-section)
for the format and the entry rules). It has two subcommands.

`set --epic OWNER/REPO#N` adds the section, or updates it in place;
an entry not named keeps its value, and a new section starts all `pending`.
The issue must carry the `epic` label. Each of `--spec`, `--plan` and
`--retrospective` takes only the fixed design path
`epics/<N>-<slug>/<kind>.md`, with `<N>` the epic's own number and the kind
matching the option; a `<repo>:<path>` value is refused, and the message
names the fixed form. The link is always to the epic's home repo and is
display only: the design sources are read from the home's tree (see
[vrg-design-sources](#vrg-design-sources)), never from the links. The file's
existence is not checked. Hand-written document lines elsewhere in the body
are removed, and a body that is already correct is not edited. The skills run
it when an epic is created and at each docs PR handoff.

In a clone whose `origin` is on the local forge, both subcommands refuse by
name and exit 1 before any read or write: the Documents section is an epic-body
feature of GitHub, and it has no forge path yet. `--help` and a usage error are
answered as usual.

`backfill --org ORG` writes the section on every epic of the org's
`.github`, open and closed. It skips the standing
epics (ad hoc, intake, planning, deferred, hoshin, operations, the retired `standing`
label, and titles starting `Epic (standing):`), proxy epics and `[archived]`
epics. For each epic it
looks for the documents, in order:

1. the directory `epics/<N>-*/` in the home repo's default branch;
2. otherwise, an `epics/<dir>/` the body mentions that exists;
3. otherwise, `docs/specs/`, `docs/plans/`, `docs/superpowers/specs/` or
   `docs/superpowers/plans/` paths the body mentions, in the home repo or
   another repo of the same org (`<repo>/docs/…` or `<owner>/<repo>/docs/…`),
   that exist. A file under a `plans/` directory is the plan, any other the
   spec.

In a directory, `spec.md`, `plan.md` and `retrospective.md` are the
documents; the `epics/archive/` directory is never read. A link already in
the section is kept, so only entries that are still notes are decided, by
the entry rules. Two candidate directories that each hold a document still
to be decided, or two candidate specs or plans, make the epic **need a
decision**: it is named and left unchanged, for a human to settle with
`set`. Hand-written `Documents:`, `Spec:`, `Plan:` and `Retrospective:`
lines (and a bracketed note line after one) are removed. Without `--apply`
it is a dry run: per epic it prints whether it would add, change or leave
the section, the section itself and each line it would remove, then a
summary count. With `--apply` each body is read again before its documents
are looked for, so an edit made since the listing is kept; an edit made
while that epic is being worked on is not. A failed epic is named and the
run carries on.

Every body the command writes back (`set`, and `backfill --apply` just
before each write) is read through the trust layer, and counts only when
its author and every editor are trusted. An untrusted body is never parsed
or written: it is a stop, named by its metadata only (`stopped before any
write: the issue body is untrusted: <ref> <issue|edit> <login> at <time> on
body (<cause>). The human decides next.`). The dry run previews the
listing's bodies and writes nothing.

Both subcommands run every read and write under the epic owner's App token.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_epic_docs` (format, parser and discovery: `lib/epic_docs.py`) |
| Args | `set`: `--epic` (required), `--spec PATH`, `--plan PATH`, `--retrospective PATH` (each the fixed `epics/<N>-<slug>/<kind>.md`); `backfill`: `--org ORG` (required), `--apply` |
| Preconditions | GitHub App credentials for the epic's org; trusted authors configured (`set`, and `backfill --apply`) |
| Failure mode | Error on stderr; for `set`, an issue that is not an epic, a bad `PATH` (a `<repo>:<path>` value, or a path naming another epic or kind), a malformed section (half a section, a bad entry), an untrusted body, a body the trust layer cannot read in full, or trusted authors not configured is refused with nothing edited. For `backfill`, a failed listing or (with `--apply`) trusted authors not configured edits nothing; an epic that needs a decision or fails, an untrusted or unreadable body included, is named and left unchanged while the rest run |
| Exit codes | 0 written or already correct, or (`backfill`) no epic needs a decision or failed, including a dry run with changes still to make; 1 error, or any epic that needs a decision or failed; 2 bad arguments |
| Status | Active |

### vrg-checkpoint

Keep a workflow's **stage checklist** in a tracking issue's body, so a fresh
session can find the stage a multi-session workflow stopped at. Each
workflow's stage list is defined once in the tool, and the block is
generated from it. `epic-create` is the first workflow; its stages, in
order, are `bootstrap`, `brainstorm`, `spec-pushback`, `spec-review`,
`plan`, `plan-pushback`, `alignment`, `file-tasks` and `docs-pr`.

The block is a GitHub task list between two markers, one block per
workflow:

```markdown
<!-- vrg-checkpoint:epic-create -->
- [x] bootstrap
- [ ] brainstorm
...
<!-- /vrg-checkpoint:epic-create -->
```

The parse is strict. Every line between the markers must be exactly
`- [ ] <stage>` or `- [x] <stage>` (a box ticked in the web UI, which may
write `[X]`, counts as done). A blank line, prose, any text after a stage
name, a second block for the same workflow, or a marker without its partner
makes the block **malformed**. Per-stage detail belongs in progress
comments, not in the block.

`--workflow NAME` is required on every subcommand, so one body can carry the
blocks of several workflows, each rewritten only by its own operations. The
issue is a fully qualified `OWNER/REPO#N`.

- `init REF --workflow NAME [--tick STAGE]…` appends the block for the
  workflow's current stage list after a blank line, all unticked, or with the
  stages named by `--tick` ticked. The ticked stages must be the first stages
  of the list, in any order. It refuses a body that already holds a block, and
  exits 6 if that block is malformed.
- `status REF --workflow NAME [--json]` prints the stages, their ticks and the
  **next stage**, the first unticked one. On skew it prints how the block
  differs from the current list (added and removed stages, and whether the
  common stages are reordered); `reconcile` resolves it.
- `tick REF --workflow NAME STAGE` ticks one stage. It refuses a stage that is
  not in the block, a stage with an earlier one unticked (stages are linear),
  and a block with skew. A stage already ticked succeeds and writes nothing,
  so a re-entry can repeat a tick safely.
- `reset REF --workflow NAME` removes every closed block of the workflow,
  from its begin marker to its end marker (a malformed or duplicate block
  included), and the blank line before each, leaving the rest of the body as
  it was. With no block it succeeds and writes nothing. A begin marker with no
  end marker (or an end marker with no begin) is refused with exit 6, since
  where that block starts or ends is unknown.
- `reconcile REF --workflow NAME [--tick STAGE]…` rewrites a block with
  **skew** (one a tooling release changed the stage list under) to the
  workflow's current stage list. A stage whose name matches keeps its tick
  (a stage recorded more than once counts as ticked only when every copy
  is); a removed stage is dropped; a new stage is unticked unless `--tick`
  names it, because the human says it is done. `--tick` takes new stages
  only. It refuses a block with no skew (exit 1), and exits 4 or 6 for a
  missing or malformed block, with nothing written.

`reconcile` prints one line per change, then the next stage:

```text
OWNER/REPO#N: reconciled the epic-create block:
- kept ticked: bootstrap
- new, unticked: alignment
- dropped: old-stage (was ticked)
- reordered: the stages now follow the current list
next: brainstorm
```

A matching unticked stage is no change and gets no line. After the write it
posts the same lines in a comment on the issue, whose first line is
`vrg-checkpoint: reconciled <workflow>`, so the issue's log records every
change made to the cursor. The comment is posted once and never retried. If
it fails, the block stays written and the command exits 1, printing the
comment's text to post by hand. If the write itself fails, it prints the
same text, to post once `status` shows the block reconciled.

A write rewrites only the block: every other byte of the body is kept, and
the block takes the line ending the body already uses (GitHub's web editor
saves `\r\n`). A write that would not change the body is skipped.

In a forge clone, whose `origin` is on the local Forgejo forge, the write and
the reconcile comment go to the forge, not GitHub: an edit of the issue body,
and a comment on the issue. The read is still the trust layer's. A forge error on the write is reported as the GitHub
one is, with the same "the edit may not have been applied" message and exit 1.
A forge credential refused before any request exits 1 with its path and
"nothing was written". A forge call is never retried.

Every operation reads the body through the trust layer, and counts it only
when its author and every editor are trusted. A box a trusted human ticks in
the web UI is a trusted edit; a body an outsider edited (a ticked box
included) is never parsed or written: it is a stop, named by its metadata
only (`stopped before any write: the issue body is untrusted: <ref>
<issue|edit> <login> at <time> on body (<cause>). The human decides
next.`), with exit 3. Every read and write runs under the issue owner's App
token.

`status --json` prints:

```json
{
  "issue": "OWNER/REPO#N",
  "workflow": "epic-create",
  "state": "ok",
  "stages": [{"name": "bootstrap", "done": true}],
  "next": "brainstorm",
  "skew": null
}
```

`state` is `ok`, `missing`, `skew` or `malformed`, and the command exits with
that state's code. `stages` is the block's stages in block order, and `[]`
for `missing` and `malformed`. `next` is the first unticked stage, and
`null` when every stage is ticked or the state is not `ok`. `skew` is `null`
unless the state is `skew`, when it is `{"recorded": [...], "current":
[...], "added": [...], "removed": [...], "reordered": bool}`: `added` in
the current list's order, `removed` in the block's.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_checkpoint` (stage lists, format and parser: `lib/checkpoint.py`) |
| Args | `init`, `status`, `tick`, `reset`, `reconcile`, each with `REF` and `--workflow NAME` (required); `init`: `--tick STAGE` (repeatable); `status`: `--json`; `tick`: `STAGE`; `reconcile`: `--tick STAGE` (repeatable, new stages only) |
| Preconditions | GitHub App credentials for the issue's org; trusted authors configured |
| Failure mode | Error on stderr, nothing written; a failed write says the edit may not have been applied, and to re-run `status` to confirm; a `reconcile` whose comment failed says the block was written and prints the comment to post by hand |
| Exit codes | 0 success (including a tick already made and a reset with no block); 1 failure or refusal (a read or write error, an existing block on `init`, a `--tick` that is not the first stages, a refused tick, a `reconcile` with no skew or a `--tick` of a stage that is not new, a failed `reconcile` comment); 2 bad arguments (an unknown workflow included); 3 untrusted body; 4 block missing; 5 skew; 6 malformed block |
| Status | Active |

### vrg-epic-link

Link a task under an epic as a native GitHub sub-issue, into the first
container of the epic's [chain](../standards/github-issues.md#chained-epics)
with a free slot. A closed epic is refused by name and never reopened, as is
an epic at GitHub's nesting limit. Used when creating a task under an epic
and to backfill reflink-only children. A bare `#N` epic ref resolves to the
task's epic home. An `--epic` without the `epic` label is refused, and a
[continuation](../standards/github-issues.md#chained-epics)'s ref resolves to
its chain's head, with a line saying so.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_epic_link` |
| Args | `--epic` (required), `--task` (required) |
| Preconditions | GitHub App credentials for the target org |
| Failure mode | Refusals (a closed epic among them) and API errors on stderr |
| Exit codes | 0 linked, 1 error |
| Status | Active |

### vrg-cutover

The cutover tools for the move of an org from GitHub to the local Forgejo
(epic vergil-project/.github#2172). `vrg-cutover capture` reads the org's
sub-issue graph, its `Blocked-by:` lines and its native blocked-by links, and
every imported item of authored text (issue and PR bodies, comments, reviews,
review comments and release notes) written by an account outside the fleet's
accounts. It lists every shape the migration cannot map (a body-only `Parent:`,
a blocked-by edge on an epic or archive, a sub-issue under a plain issue, a
cross-org link on an open issue, a `Blocked-by:` naming a PR, two issues that
block each other) and every outside item by kind and author, never by text.
With `--check` it writes nothing; without it, it writes the link graph file to
`--out` once no problem remains. The fleet's accounts and their GitHub account
types come from the `--accounts` TOML file, never from code. An account may also
give its `forge_login` and GitHub numeric `github_id`, both or neither. The graph
records each fleet item's author login and numeric ID, and Capture refuses a fleet
item with no ID or with an ID that differs from the accounts file's. The org is a
flag with no default.

A read keeps its progress in a state file, `--state` (default: `--out` with
`.state` appended), saved after each page it reads. A read cut short, by the
GraphQL rate limit say, resumes when the same command is run again with the
same arguments, and a finished read removes the state file; `--check` does the
same. A state file written for another org, accounts file or tool version is
refused, not reused: delete it, or name another with `--state`. The GraphQL
rate-limit budget of each page is logged at info level on stderr.

`vrg-cutover fold-advisories` writes every GitHub security advisory of the org,
in every state, onto the Forgejo issues it tracks: one comment whose first line
is `<!-- advisory: <GHSA-id> -->` followed by the advisory's summary and
description, and the `security` label. An issue that already carries that comment
posted by the authenticated forge account (the poster's login compared without
case) is left alone, so the command is safe to run again. A marker comment by
any other account, a migrated `Ghost` comment say, does not count: the command
writes its own. The details are held in a
private file outside git and deleted once written. A moved original is skipped;
an open advisory that tracks nothing, or an issue outside the org, is refused
and written nowhere; a closed one in that state is listed apart and its in-org
issues are still written. It prints counts and lists advisory IDs, never text.
With `--close` each open advisory whose every issue now carries its details is
closed on GitHub.

`vrg-cutover replay` writes the graph's links onto the forge as issue
dependencies and closes each continuation epic with a pointer to its head. It
first checks that every issue the links and continuations name exists on the
forge, and refuses, writing nothing, naming each one that does not. A 404 on an
issue is "no such issue" only when the token can see its repo: when it cannot,
replay refuses naming the repo, and writes nothing. Owners and repos compare
without case. Run again,
it leaves a link already there alone, so a run that stopped partway is finished
by running it again. It writes no link read from outside content unless the
human has kept the item in the `--decisions` file
(`keep = [{ ref = "<repo>#<N>", author = "<login>" }]`). `vrg-cutover verify`
compares the forge with the graph and prints each difference (a missing issue,
a repo the token cannot see (`repo-not-visible`, once per repo, whose issues are
then not checked and not counted as missing), a missing or extra dependency
(owners and repos compared without case), an edge whose kind does not match the
dependent's labels, a continuation not closed, an issue or PR body or comment
whose original author is outside the fleet and not kept, a fleet account's
issue and PR bodies and comments that the forge does not show as posted by its
`forge_login`, counted per account and kind (`lost-authorship`, so a `Ghost`
poster on a fleet item is one; an account with no `forge_login`, a bot say, is
not checked), and a fleet item whose GitHub ID differs from the accounts file's
(`account-id-mismatch`)), never any text, and exits 1 if there is one. The author check walks every issue and PR,
with their comments, of each repo named by `--repo` (one for each repo of the
fixed set; nothing lists the org's repos), whether or not the graph names it, so
an outside item on an issue with no link is reported. A failed page read ends
the run naming the repo and never reads as clean. A name that matches a fleet account is still
outside when the graph lists an outside item of that ref and author, as when a
GitHub User is named like a fleet App. `--after-capture`, for the trial only,
lists an outside item dated after the capture apart instead of counting it.
`--forge-org` names the forge org that holds the graph's repos, which differs
from the graph's org in the trial.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_cutover` |
| Args | `capture` with `--org` (required), `--accounts` (required), `--out` (required), `--check`; `replay` and `verify` with `--graph`, `--forge-org`, `--accounts` (all required) and `--decisions`; `verify` also `--repo` (required, repeated) and `--after-capture`; `fold-advisories` with `--org` (required), `--forge-org` (required), `--close` |
| Preconditions | `capture`: GitHub App credentials for the org; `replay`, `verify` and `fold-advisories`: the machine's forge credential |
| Failure mode | A bad accounts, graph or decisions file, a missing forge credential, a read or write that GitHub or the forge cannot answer whole, or a graph issue missing on the forge, on stderr |
| Exit codes | 0 no problem remains (`verify`: no difference; `fold-advisories`: no advisory refused), 1 a problem, difference or refused advisory remains or the run failed, 2 a usage error |
| Status | Active |

### vrg-epic-parent

Print a task's epic and the epic's kind, read through the epic's
[chain](../standards/github-issues.md#chained-epics): a task linked in a
continuation is reported under the chain's head, with the head's kind. One
line, `<epic ref> <kind>`; `--json` adds the native parent as `container`.
A task with no native parent prints `none`, a plain-issue parent
`<parent ref> not-epic`, and an archive `<archive ref> archive`. Read-only.
On a forge clone, a bare `#N` is in the forge repository `origin` names, and
the epic is the one epic or archive that depends on the task.
See [vrg-epic-parent](dev/epic-parent.md).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_epic_parent` |
| Args | `<owner>/<repo>#<N>` or `#<N>` (required), `--json` |
| Preconditions | GitHub App credentials for the task's org |
| Failure mode | A bad ref, a failed read or chain drift on stderr |
| Exit codes | 0 answered, 1 error |
| Status | Active |

### vrg-design-approval

Approves a change to an open epic's design, as the human. The design is the
epic's `spec.md` and `plan.md` in its one directory in the epics' home
(`owner/.github`); a modify, rename or delete of either, and a new directory
for an epic that has one, needs the human's approval before the branch
passes the design guard. The command computes those changes from
`--base` to `--head` (default `HEAD`), keeps those of open epics that no
approval yet matches, and shows, confirms and posts one
`Design-source approval` comment per epic, with a `design-source-approval`
record that names each change by its exact blobs. An Evolution-only plan
change, a change to a closed epic and a retrospective need no approval. It
refuses in an agent identity mode, without an interactive terminal, and
unless `gh api user` reports the one human login of the trusted-authors
configuration. It re-reads each epic before posting and refuses if its
trusted comments changed while the prompt waited. In a clone whose `origin` is
on the local forge the home is the one `owner/repo` the origin names, and the
approval is posted on the forge as the login the human's forge token holds,
checked against the human login the same way. See the
[vrg-design-approval reference](dev/design-approval.md).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_design_approval` (library: `lib/design_approval.py`, `lib/design_guard.py`) |
| Args | `--base <ref> [--head HEAD]` |
| Preconditions | The human's own shell (not an agent identity), an interactive terminal, `gh` (or, on a forge clone, the human's forge token) logged in as the human login; trusted authors list exactly one human login; run in the clone of the epics' home that holds the change |
| Failure mode | A refusal, a declined prompt or an error prints the reason on stderr and exits 1. Nothing is posted for an epic whose comment did not land; a failed post is never retried, and the error says whether it landed, did not land (re-running is safe) or cannot be told |
| Exit codes | 0 every needed approval posted, or none needed; 1 refused, declined or error; 2 bad arguments |
| Status | Active |

### vrg-design-guard

Checks a branch's design-source changes against the human's approvals, for the
host and for CI. It takes the changes from the merge base of `--base` and
`--head` (default `HEAD`) and lists those of open epics that no approval yet
matches. It is read-only: it posts nothing, needs no identity, and is not a
`vrg-validate` stage. It guards only an org's `.github` (the epics' home) with an
`epics/` tree; anywhere else it prints `design-guard: no epics tree; nothing to
guard` and exits 0. CI passes `--base origin/$GITHUB_BASE_REF`. The same check
refuses a submit, an arm and a tooling push that the guard holds. On a clone
whose `origin` is on the local forge, the epic's state and its approvals are
read from the forge, so a forge-hosted `.github` is guarded too, and a held
change names the same `vrg-design-approval` command there. See the
[vrg-design-guard reference](dev/design-guard.md).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_design_guard` (library: `lib/design_guard.py`, `lib/pr_path.py`) |
| Args | `--base <ref> [--head HEAD] [--json]` |
| Preconditions | Read-only, in any identity mode; when the repository is guarded, the epic and its approvals readable: on GitHub with a GitHub token (`gh`), on a forge clone with the forge's token |
| Failure mode | A failure is named on stderr and exits 1, and never passes: a base with no merge base with the head, an epic or approvals that cannot be read, a forge origin that names no single repo, or any other error |
| Exit codes | 0 no change needs an approval, or nothing guarded; 3 changes need an approval, each listed with the `vrg-design-approval` command; 1 failure; 2 bad arguments |
| Status | Active |

### vrg-design-sources

Fetch a task's **design sources** for a review: the spec and the plan of its
epic, read from the epic's one directory `epics/<N>-<slug>/` in the home
repo's `develop` tree. A proxy task reads its primary's sources. The
directory is found in the tree, never from the epic body's Documents links,
which are display only. `fetch --issue <ref> --out <dir>` writes the spec as
it is, and the plan without its Evolution log (the section under
`## Evolution during execution`), as `design-<n>-<basename>` in `<dir>`, and
prints a JSON list of `{kind, path, file}`. See
[vrg-design-sources](dev/design-sources.md).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_design_sources` (resolution: `lib/design_sources.py`) |
| Args | `fetch`: `--issue <ref>` (required: `owner/repo#N`, or `#N` in the current repo), `--out DIR` (required) |
| Preconditions | GitHub App credentials for the task's org and the epic's home; trusted authors configured |
| Failure mode | Refusals on stderr that name the cause: no design source, sources that cannot be determined (including chain drift while resolving the task's epic, and a plan with the Evolution heading more than once), a bad ref, a failed read, fetch or write |
| Exit codes | 0 sources written; 3 no design source (an ad-hoc task, or an epic with no spec or plan yet); 4 sources cannot be determined (a proxy task whose primary cannot be resolved or has no spec or plan, an epic with more than one directory, chain drift while resolving the task's epic (`chain drift:` on stderr), or a plan with the Evolution heading more than once (the stderr message names the path and the ambiguous Evolution log)); 1 error; 2 bad arguments |
| Status | Active |

### vrg-epic-move

Move a task under a different epic in one atomic re-parent, so a failed
move leaves the task under its old epic; a task with no epic is linked.
`--epic` accepts `adhoc`, `intake`, `planning`, `hoshin`, `operations`,
`#N` or `owner/repo#N`, read against the task's repo. A closed target epic
is refused by name, since the tooling never reopens a closed epic, as is a
target at GitHub's nesting limit. The
task lands in the first container of the target's
[chain](../standards/github-issues.md#chained-epics) with a free slot. Moving
a task already linked anywhere in an open target's chain is a no-op. The deferred queue is
entered and left only through `vrg-intake-route`, so this refuses it.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_epic_move` |
| Args | `--task` (required), `--epic` (required) |
| Preconditions | GitHub App credentials for the target org |
| Failure mode | Every refusal (a closed target epic among them) runs before any write and is reported on stderr; a failed move is reported in one line and leaves the task where it was; a failed `gh` call made before the write (resolving the repo or the epic, reading the task's parent) is reported on stderr as `vrg-epic-move: a gh call failed:` with the failed command and its stderr, not a traceback |
| Exit codes | 0 moved or already there, 1 error (a refusal, a failed move, or a failed `gh` call) |
| Status | Active |

### vrg-epic-rollup

Close a just-closed task's parent epic when the epic is finite and all its
tasks are closed. A no-op for any other issue (a standing epic such as
`ad-hoc` never auto-closes, and a
[proxy epic](../standards/github-issues.md#proxy-epics) stays open until its
primary closes), so it is safe on every issue close. It acts on a close only
when its actor is trusted: an untrusted close of the task, or of a task the
epic's close relies on, is a stop before any write. It reads through the
epic's [chain](../standards/github-issues.md#chained-epics): the epic is the
head of the chain the task is linked in, it closes only when every item
across the chain is closed, and it then closes the head first, then each
continuation, printing one line per container it closes as it closes it:
`closed epic <slug>` for the head, then one
`closed continuation <slug> of epic <head slug>` for each continuation.
Before judging it adopts each orphaned continuation of the head, and it
refuses to close the epic while one it cannot adopt exists. A continuation
closing rolls nothing up. A closed child of a standing epic
moves into its close-quarter archive, unless its repo is archived: a
read-only child is left where it is and reported, and the run succeeds. Any
other failure to move it is an error. Run by the `epic-rollup` workflow on
`issues.closed`.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_epic_rollup` |
| Args | `--task` (required) |
| Preconditions | GitHub App credentials for the target org |
| Failure mode | Error on stderr; an untrusted close is a stop, printed metadata only (under GitHub Actions, counted by cause) |
| Exit codes | 0 success or no-op, 1 error or stop |
| Status | Active |

### vrg-adhoc-epic

Manage a repo's ad-hoc epic, `Epic (ad hoc): <repo>`. `ensure` creates it if
missing (idempotent). `archive` drains closed children into per-quarter
`Archive (ad hoc): <repo> — YYYY-Qn` issues, and `normalize` converts legacy
quarter-named epics to that form; both are dry runs unless `--apply`.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_adhoc_epic` |
| Args | `ensure [--repo]`; `archive --repo` or `archive --all-in ORG`, each with optional `--apply`; `normalize --all-in ORG [--apply]` |
| Preconditions | GitHub App credentials for the target org |
| Failure mode | Error on stderr |
| Exit codes | 0 success, 1 error |
| Status | Active |

### vrg-intake-create

Capture an uncurated item — a bug, an idea, an investigation, a one-line
"don't forget X" — into the intake queue (epic vergil-project/.github#176).
The issue is filed in the current repo's queue home, `<org>/.github`, and linked under
that home's `Epic (intake): <name>` as it is created, so there is no unlinked
path. It carries no kind label. The intake epic is resolved (created if
absent) and its [chain](../standards/github-issues.md#chained-epics)'s
capacity checked *before* the issue is created, so a refusal (a closed queue,
the nesting limit) creates nothing; a full queue rolls over with the review
nudge. If linking the
created issue fails, the tool exits 1 naming its URL and the `vrg-epic-move`
command that links it, or, when the chain refused the link, a note that
`vrg-epic-move` would be refused the same way. Used
by the `intake-capture` skill. See
[Intake, planning and deferred queues](../standards/github-issues.md#intake-planning-and-deferred-queues).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_intake_create` |
| Args | `--title` (required), `--body` / `--body-file`, `--label` (repeatable), `--assignee` (repeatable), `--repo OWNER/NAME` (default: the current repo's queue home) |
| Preconditions | Run inside a repo in the target org, or pass `--repo`; GitHub App credentials for that org |
| Failure mode | An extra `--label` missing from the registry is refused before anything is created; a failed link after creation exits 1 naming the created issue |
| Exit codes | 0 created and linked, 1 error |
| Status | Active |

### vrg-intake-route

Route one item between the container epics — intake, planning, ad hoc and
deferred — applying one queue-review decision. Owns the routing mechanics —
transfer-or-recreate, reparent, re-link, close with a pointer, record a
deferral or an estimated epic size — so no review skill hand-rolls them. Routes:

- `drop --reason TEXT` — comment the reason, naming the queue it was dropped
  from (`Dropped in <queue> review: …`), and close (not planned).
- `defer --reason TEXT --revisit-when TEXT [--date YYYY-MM-DD]` — move the
  item into its queue home's deferred epic and post the deferral record:

  ```text
  Deferred <YYYY-MM-DD>: <reason>
  Revisit when: <conditions>
  Deferred from: <owner>/<repo>#<N>
  ```

  `--date` stamps an original deferral date instead of today. The item is
  linked before the record is posted, and a planning item's `in-progress`
  label is removed. On an item already deferred, `defer` is a **refresh**: a
  new record and no move. The record carries forward the `Deferred from:`
  line of the item's latest trusted deferral record that has one; when none
  has, the record has no such line and the route says so on stderr. If the
  record fails after the move, the command fails loudly and prints the full
  intended comment to post by hand.
- `intake` — reparent a deferred item back onto its home's intake epic.
- `one-off --repo OWNER/REPO [--epic REF]` — move the item into the target
  repo (transfer, or recreate with a link back when GitHub refuses the
  transfer) and link it under that repo's ad-hoc epic (default `adhoc`) or the
  named epic. It refuses the hoshin epic: `--epic hoshin` before anything
  resolves (so nothing is created), and a ref that names a hoshin epic. It
  accepts `--epic operations`, the org's operations epic, so an operational
  problem captured by hand reaches the operations queue. A planning item's `in-progress` label is removed from the moved
  issue once the move has settled; a recreated issue never carries it. A
  one-off also ends the item's estimated size, from intake, planning or
  deferred alike: a recreated issue never carries an `epic-size:*` label, and
  a transferred or same-repo issue has every one removed once the move has
  settled. When the item carried a size (an `epic-size:*` label, or any
  `Sized …` comment), the transferred or same-repo issue then gets the
  marker `Size cleared <YYYY-MM-DD>: moved out of planning as a one-off.`,
  so the sizing comments it carries no longer count. This needs no trusted
  authors configured. If a step fails after the move, the command fails
  loudly, naming the moved item and the by-hand fix for each step not done.
- `planning` — reparent the item onto the planning epic of the same queue
  home. From an ad-hoc epic it takes a task found too big for one PR straight
  to planning, with no stop in the deferred queue; like `defer`, it is
  refused while an open PR would close the item. From the planning epic
  itself, a member-repo item is moved into `.github` and stays under the
  planning epic, keeping its comments and `epic-size:*` label (a transfer; a
  sized item whose transfer GitHub refuses is refused, not recreated); the same
  open-PR refusal applies. An item already in `.github`'s planning epic is
  refused. It also takes a **follow-on brainstorm** out of a development epic: a
  task titled `Follow-on brainstorm: …` whose native parent is a development
  epic. A brainstorm never gates its epic's work, so moving it suspends
  nothing. The parent is replaced in one step, then the hand-off is recorded
  with a comment on the epic, for the retrospective's §5, and one on the item:

  ```text
  Follow-on brainstorm handed to planning: <item-ref> (now under <planning-epic-ref>)
  Handed to planning from: <epic-ref>
  ```

  If a record fails after the move, the command fails loudly and prints every
  comment still to post by hand.

  `planning [--tasks N [--confidence high|med|low] --reason TEXT]` also sizes
  the item once it is in planning, as `size` does, and prints the `Sized`
  line after the `Routed` one. `--tasks` and `--reason` are given together
  or not at all, and `--confidence` needs `--tasks`; a bad sizing is refused
  before the move. A sizing that fails after the move fails loudly, naming the
  item (now in planning) and the `size` command that finishes it. Without a
  sizing the item keeps any size it already carries.
- `split --into REF [--into REF …] --reason TEXT` — comment links to the
  replacement tasks (already created with `vrg-issue-create`) and close.
- `size --tasks N [--confidence high|med|low] --reason TEXT` — record a
  planning or deferred item's estimated epic size. The size is derived from
  the task count (S 1–9, M 10–19, L 20–39, XL 40+); `--confidence` defaults
  to `med` and `--reason` is one line. It posts the dated sizing comment
  first, as the record:

  ```text
  Sized <YYYY-MM-DD>: epic-size <X>, about <N> tasks.
  Epic-size: <X>
  Estimated-tasks: <N>
  Confidence: <high|med|low>
  Reason: <one line>
  ```

  then, in one edit, adds the `epic-size:<X>` label and removes any other
  `epic-size:*` label. It neither moves nor closes the item, and prints
  `Sized <ref>: epic-size X, about N tasks.`. If the label cannot be set
  after the comment posted, it fails loudly with the command that finishes
  it; re-running the same `size` is safe.

Which routes an item allows depends on the container epic it is in:

| Item is in | Allowed routes |
|---|---|
| intake | `drop`, `defer`, `one-off`, `planning`, `split` |
| planning | `defer`, `drop`, `one-off` — each refused while any development epic of the item is open; `size` |
| ad hoc | `defer`, `planning` — each refused while an open PR would close the item |
| deferred | `defer` (refresh), `intake`, `planning`, `one-off`, `drop`, `split`, `size` |
| no parent | `planning` (the `epic-create` free-text path) |
| a development epic | `planning` for a follow-on brainstorm only; any other task is refused, naming the parent |
| the hoshin epic | none — its logbook tasks are never routed |
| the operations epic | none — an ops issue is closed by hand once dealt with, never routed |
| anything else | none — refused, naming the parent |

A planning item's development epics are those an `Epic:` marker in a
**trusted comment** names (its author and every editor trusted, judged by the
trust layer), plus every `epic` issue whose **trusted body** carries a
`Planning:` line for it (each search hit is read again through the trust
layer). A comment or epic body that is not trusted names no epic: it is
reported on stderr, metadata only (`skipped untrusted content:
<owner>/<repo>#<N> <comment|edit> <login> at <time> on comment <id>
(<cause>)`, or the same line for the body), and the route carries on.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_intake_route` (mechanics and route table: `lib/intake_route.py`) |
| Args | `<issue-ref>` (`owner/repo#N`, or `#N` in the current repo), then a route: `drop`, `defer`, `intake`, `one-off`, `planning`, `split`, `size` |
| Preconditions | The item is a child of a container epic that allows the route (`planning` also accepts an unparented issue and a follow-on brainstorm under a development epic); GitHub App credentials for the item's org |
| Failure mode | A refused route — not allowed from the item's container, a development-epic task other than a follow-on brainstorm sent to planning, a planning item while any of its development epics is open, an ad-hoc item with an open closing PR, or a cross-org target — exits 1 with the reason on stderr, as does a bad sizing (a task count below 1, an empty or multi-line reason, `--tasks` or `--reason` alone on `planning`). A planning item's comments that the trust layer cannot read in full, or trusted authors that are not configured, exit 1 before any write, as does an item whose body the trust layer does not trust when a `split` or a `one-off` into another repo reads its `Security advisory:` lines (a recreate copies only that trusted body). A route half-applied by a failure raises with the state it left and how to fix it |
| Exit codes | 0 routed, 1 refused or error, 2 bad arguments (including a missing `--revisit-when`, a malformed `--date`, a non-integer `--tasks` or an unknown `--confidence`) |
| Status | Active |

A `security` item keeps its advisory links. Every retarget moves the
advisory from the item and keeps every other issue it tracks. A recreate
retargets every advisory the item names before the original closes, and a
transfer retargets every one after the move; on a failure, either names
every advisory still not retargeted, with a `retarget --from` command for
each. A split retargets an item's one advisory
before the original closes. A split of an item naming several advisories
is refused before any change, because which advisory goes to which task
can't be inferred:

```text
vrg-intake-route: <owner>/<repo>#<N> names several advisories (<GHSA-id>, <GHSA-id>); retarget each by hand to the tasks that fix it, keeping every other issue it tracks (vrg-security-record retarget <GHSA-id> --from '<owner>/<repo>#<N>' --to <task> [--to …], then vrg-security-record retarget <GHSA-id> --from '<owner>/<repo>#<N>' --to <task> [--to …]), then split
```

See [Security Records](../guides/security-records.md#when-the-issue-moves).

### vrg-security-record

In a forge clone (`origin` on the local Forgejo forge) it is refused: record the
finding there as an ordinary issue labelled `security`, with its details in the
issue (`vrg-forge-issue create --label security`, spec section 7.3).

Record a security finding as a private draft advisory in `<org>/.github`
paired with a neutral `security`-labelled intake issue (epic
vergil-project/.github#517). `create` makes the pair (or attaches an
advisory to an existing issue, or resumes an unfinished pair), `list` and
`show` read records, `retarget` moves an advisory's tracking from an issue
it tracks (`--from`) to new issues, refusing to stop tracking an open
issue unless `--drop` names it, and moves the advisory to another org's
`.github` when every `--to` is there (a copy with a `Moved from:` line;
the original closed with `Moved to:`), `sync` sets each paired advisory's state from its issues and
reports broken pairs (`--dry-run` previews it), and `close` closes a draft
advisory whose tracked issues are all closed, posting the GHSA ID and a required
`--reason` on each of them first, and `note` appends a dated private note
from a file to an advisory's description (append-only). Advisory text is printed only by `show` and `list --details`. A write reads only the issues it knows: `close` reads only the issues the advisory tracks, and `retarget` those plus `--from` and the `--to` set, with no scan of the org's `security` issues (only a `retarget` re-run after its rewrite landed lists them); finding broken pairs is `sync`'s job, which reads each `security` issue's body in batches, bodies only. An issue's `Security advisory:` lines are read only from a body the trust layer trusts: an untrusted body stops a mark or retarget before any write, and `sync` reports it, metadata only, leaves the advisories tracking it unchanged and exits 1. See
[vrg-security-record](dev/security-record.md) and
[Security Records](../guides/security-records.md).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_security_record` (library: `lib/security_records.py`) |
| Args | `create --repo --title --body-file --details-file --severity [--summary] [--issue] [--resume]`; `list [--repo] [--state draft\|closed\|all] [--details]`; `show GHSA-ID\|OWNER/REPO#N`; `retarget GHSA-ID --from REF --to REF [--to REF …] [--drop REF …]`; `sync [--dry-run]`; `close GHSA-ID --reason TEXT`; `note GHSA-ID --file FILE` |
| Preconditions | The org's `.github` is public; Repository security advisories: Read and write on the identity's App (or a human `gh` login with access), in both orgs for a cross-org `retarget` |
| Failure mode | A partial pair exits 1 naming what exists and the exact `--resume` command that finishes it; a duplicate draft is refused, and `--details` is refused under GitHub Actions; `retarget` refuses, before any write, a `--from` the advisory does not track and dropping an open tracked issue, printing the command that would succeed, and `--to` refs spanning orgs, naming the two ways out; a cross-org `retarget` that fails partway is finished by the identical command; `create` refuses an advisory that already tracks another issue, and `create` and `note` refuse caller text holding a `Moved from:` or `Moved to:` line; `sync` exits 1 on a broken pair after syncing the rest |
| Exit codes | 0 success, 1 refused or error, 2 bad arguments |
| Status | Active |

### vrg-queue

Read-only view of a standing queue. `vrg-queue intake` lists the open items
under the intake epic, oldest first. `vrg-queue planning` lists the open items
under the planning epic with their state: **waiting** (no `in-progress`
label), **in-progress** (labelled, with its latest progress note), or
**ready-to-close** (labelled, the `Epic:` / `Docs task:` / `Tasks filed: yes`
markers present, and the docs task closed). A planning item that any security
advisory still tracks, named in its body or not, or whose body names (with
the `security` label on) an advisory that cannot be read, is held at
**in-progress** until every such
advisory is retargeted to the task or tasks that fix it, with a note that
counts them and names them by GHSA ID only (`held: <k> advisory still tracks
this planning issue (<GHSA-id>) — …` for one, `held: <k> advisories still
track this planning issue (<GHSA-id>, …) — …` for more, and
`… cannot be read …` for an unreadable one; see
[Security Records](../guides/security-records.md#security-items-in-planning)).
`vrg-queue deferred` lists the
open items under the deferred epic, all **waiting**, least recently deferred
first; each item's note is its latest deferral
(`Deferred <day>: <reason> | Revisit when: <conditions>`), and an item with no
deferral comment sorts first with an empty note. The planning markers, the
deferral notes and the latest notes come only from **trusted comments** (the
author and every editor trusted, judged by the trust layer); each comment
that is not is left out and reported on stderr, metadata only
(`skipped untrusted content: <owner>/<repo>#<N> <comment|edit> <login> at
<time> on comment <id> (<cause>)`; under GitHub Actions, a count by cause),
and the view carries on. The planning hold reads an item's `Security
advisory:` lines only from a body the trust layer trusts, in the same read as
its comments. An item whose comments the trust layer cannot read in full, or
a planning item whose body it does not trust, is stopped and left out, and the
view carries on with the rest; see the failure mode below. A bare `vrg-queue` lists all
three queues in that order (intake, planning, deferred). Used by the
collect step of `epic-review` and by `epic-create`'s no-argument summary.

Each planning and deferred line shows the item's **epic size** after its age:
`M/14` (the size and the estimated task count), `?` when unsized, or `!` when
its sizing is in error: its `epic-size:*` label and its latest trusted sizing
comment disagree, one is missing, it has several size labels, or the comment
is malformed. Only comments the trust layer trusts count (the comments the
item's notes come from). For an item in error, a
held or deferral note is kept with `| size: <error>` appended; otherwise
`size: <error>` replaces its latest-comment note. `--json` adds `epic_size`,
`estimated_tasks`, `confidence` and `size_error` (each `null` when unset) to
every planning and deferred item; intake items are unchanged. For the
planning view only, `--sort age|size|tasks` orders the queue (`age`, oldest
first, is the default; `size` is S, M, L, XL, then unsized, then items in
error, oldest first within each; `tasks` is by estimated task count, then
unsized, then in error), and `--size S,M` filters it to those sizes
(`unsized` selects the unsized). An item in error is always listed, whatever
the filter, and a filtered header reads `planning queue for <name> in <home>:
<N> open item(s), <M> shown`.

`vrg-queue adhoc` lists the open tasks under every live ad-hoc epic
(`Epic (ad hoc): <repo>`, labelled `epic` + `ad-hoc`) in the home, grouped by
repo and oldest first within each. Each line is
`<ref>  <age>  <state>  <kind>  <title>`, followed by an em dash and
`<disposition>: <marks>` when the task is in flight, and by an em dash and
`blocked by <refs>` when a blocker is open. The kind is `validation` or
`deployment` from the task's label, else `task`. The state is **in-flight**
when any in-flight mark holds (it outranks blocked), else **blocked** while any
blocker is open, else **ready**; only the open blockers are listed. A task's
blockers are its body `Blocked-by:` lines and its native GitHub blocked-by
relationships, a blocker in another repo or org included: the native ones are
read with the sub-issue listing, in the same query. A native list that cannot
be read, or gives fewer blockers than GitHub counts (one the token cannot see,
or more than 100), fails the run with exit 1, never shows the task ready.

A task's **marks**, in this order, are: `open-pr` (an open PR closes it, or has
a `feature/<N>-` head branch; only a same-repo PR with a trusted author counts,
and it closes the task only by a closing line of a trusted body or a hand link
by trusted actors, so a fork's or an outsider's PR marks nothing and is
reported on stderr as skipped untrusted content, metadata only); `report-ready` (a relay ref
`refs/vergil/pr-workflow/<branch>` whose payload has status `ready` and names
it; a batch's payload names every member); `branch` (a `feature/<N>-` branch on
the remote); `worktree` (a `feature/<N>-` branch or worktree in the repo's main
clone); `merge-review` (`build/.vergil-state/issue-implement/<N>/merge-review`
in the main clone); and `batch` (the batch marker
`build/.vergil-state/issue-implement/<N>/batch` in the main clone, which marks a
batch member with no branch of its own). A branch matches only by the exact
prefix `feature/<N>-`. The **disposition** is **handed-off** when there is an
open PR or a ready record, whatever local marks remain; otherwise **resume**
when there is a worktree, a merge-review directory or a batch marker; otherwise
**handed-off** when only the remote branch remains. The relay payloads are read
by SHA through the GitHub Git Data API, with no fetch. The local marks come from
each repo's main clone, found under the repo roots by its `origin`: `--root
DIR` (repeatable), or the platform default (`/vergil/projects` on a cloud VM,
the projects mount on a Lima VM, none on a physical host). Every repo with open
ad-hoc tasks must have exactly one clone there: a missing clone is fatal, never
skipped or assumed clean. The epics come from one label search; an archive carrying the same
labels (`Archive (ad hoc): …`, or the legacy `Epic (ad hoc): <repo> — <quarter>`
form) is skipped. With `--repo`, the list narrows to that repo's own
ad-hoc epic in the org's `.github`, and a repo with none gives an empty list. It is
not a review queue, so a bare `vrg-queue` never shows it. It is the collect
step of `epic-implement adhoc`, as the other queues are of `epic-review`.

`vrg-queue hoshin` lists the open tasks under the org's hoshin epic
(`Epic (hoshin): <org>`, labelled `epic` + `hoshin`), the `Logbook:` tasks
`/vergil:hoshin` files, with the same lines, kinds, states, marks,
dispositions, order and `--root` as `vrg-queue adhoc` (the two share one
body; its `--json` output is an object, see below). Its home is the org's `.github`, and the epic is looked
up, never created: an org with none gives
an empty list. With `--repo`, only the epic's tasks in that repo are listed.
It is not a review queue, so a bare `vrg-queue` never shows it. It is the
listing for `/vergil:hoshin`'s stale-task check.

It also lists its `owned_repos`: each fleet repo under the roots (or the
`--repo` repo alone) whose repo-ownership ref is held or cannot be read, with
its epic, task, age and staleness. Each is read by
`vergil_tooling.lib.repo_owner.status` with no clone resolved, and a row for
an unowned repo is left out. A text run prints `owned repos: <N>` and one line
per owned repo after the tasks, `!` before a stale, unknown-stale or
unreadable one; there is no such line when none is owned. With `--json`,
hoshin prints the object `{"tasks": [...], "owned_repos": [...]}`, each owned
repo `{repo, epic, task, age_secs, stale, stale_reason, error}`, while
`adhoc` still prints a bare list. A failed fleet discovery or ownership read
is reported as a failed task read and exits 1.

In both task views a task's `Blocked-by:` lines count only from a body the
trust layer trusts. A task whose body is untrusted (an outsider opened or
edited it) or cannot be read in full is **stopped**, not the view: a text run
lists the rest, the header reads `<N> open task(s), <K> stopped` (`<N>`
counting the stopped tasks), and each stopped task follows the listed ones as
`<ref>  stopped: its body is untrusted (see stderr)` or
`<ref>  stopped: its body could not be read (see stderr)`. Each stop is then
named on stderr, metadata only, and the run exits 1. Under GitHub Actions a
task stopped on untrusted content is counted and never named, on stdout or
stderr. A `--json` run with a stopped task prints nothing on stdout, names
the stops on stderr with the same `no JSON is printed` line as the queues, and
exits 1.

`vrg-queue operations` shows the operations queue
(`vergil_tooling.lib.ops_queue.read_operations`, epic
vergil-project/.github#1954) of every Vergil org (the trusted-authors
configuration's `vergil_orgs`), or with `--repo OWNER/REPO` that repo's owner
alone. It needs no current repo, so it runs outside a checkout. A text run
prints the flags first, one line each, then the open ops issues as one table in
review order (failing first, newest report first), then the hand-filed items,
then each org with no open items (`<org>: no open items`) or not read
(`<org>: not read: <error>`). Its `--json` object has `orgs`, `flags`, `rows`
and `others`, with datetimes as ISO 8601 UTC (`Z`) and dates as `YYYY-MM-DD`.
It is printed on every exit once the scope is resolved, exit 1 included, since
each org's `status` says whether it was read; this is the one view whose JSON is
not withheld on a failure. Exit codes: **0** every org read and nothing
flagged; **2** every org read and one or more flags; **1** an org or item not
read (a `not read` flag counts), or a usage or trusted-authors configuration
error, which prints no JSON. 1 wins over 2. A bare `vrg-queue` never shows it,
and `--sort`, `--size` and `--root` are refused with it.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_queue` (views: `lib/queue_view.py`) |
| Args | `{intake,planning,deferred,adhoc,hoshin,operations}` (optional; default: intake, planning and deferred); `--repo OWNER/NAME` (that repo's org's `.github` queues, for `adhoc` the repo's own ad-hoc epic, for `hoshin` the org's hoshin epic narrowed to the repo's tasks, and for `operations` that repo's owner alone, needing no current repo; default: the current org's `.github` queues); `--root DIR` (`adhoc` and `hoshin` only, repeatable: where to find each repo's main clone; default: the platform's repo roots); `--sort age\|size\|tasks` and `--size LIST` (`planning` only; refused with any other queue or with none); `--json` (a list of items; with no queue named, an object keyed by queue, `null` for a missing one; `hoshin` an object `{tasks, owned_repos}`; `operations` an object `{orgs, flags, rows, others}`, printed even on exit 1 with each org's read status) |
| Preconditions | GitHub App credentials for the target org. The intake, planning and deferred views read the configured trusted authors (the VM's `trusted-authors.toml`, else the host's `identities.toml` stanza). The planning view also reads the org's advisories when its `.github` exists, or when a planning item has an advisory line: the identity needs Repository security advisories access |
| Failure mode | A named queue whose home has no live queue epic exits 1 naming the missing epic; with no queue named, a missing queue prints `<queue> queue for <name> in <home>: no queue yet` and the run exits 0. A queue that cannot be read (a failed GitHub call, including the advisory read; an advisory line naming another org; a malformed response; trusted authors not configured or invalid) is named on stderr as `vrg-queue: <queue> queue for <name> in <home> could not be read: <reason>` and the run exits 1; with no queue named, a text run still lists the other queues and prints `<queue> queue for <name> in <home>: not shown (failed; see stderr)` in its place, and a `--json` run prints nothing on stdout. An item whose comments the trust layer cannot read in full is **stopped**, not its queue (a batch run stops the item, not the run): a text run lists the rest, the header reads `<N> open item(s), <K> stopped` (`<N>` counting the stopped items; a filtered planning header then adds `, <M> shown`), each stopped item follows the listed ones as `<ref>  stopped: its comments could not be read (see stderr)`, and after every listing each stop is named on stderr as `stopped on a read failure: <ref> on comments: <reason>` (under GitHub Actions, `stopped <K> item(s) (read-failure: <K>)` and `stopped on a read failure: <ref>`); the run exits 1. A planning item whose body the trust layer does not trust is stopped the same way, shown as `<ref>  stopped: its body is untrusted (see stderr)` and named on stderr as `stopped: <ref> <kind> <login> at <time> on body (<cause>)` (`<kind>` is `issue`, or `edit` for an untrusted editor); under GitHub Actions it is counted (`stopped <K> item(s) (untrusted: <K>)`) and never named, on stdout or stderr. A `--json` run with any stopped item, named queue or bare, prints nothing on stdout, names every stop on stderr, adds `vrg-queue: <queue> queue for <name> in <home>: <K> item(s) stopped, so no JSON is printed (a list without them is not the whole queue)`, and exits 1. For `adhoc` and `hoshin`, a task whose body is untrusted or cannot be read in full is **stopped**, as above, never the view. For `adhoc`, a failed read of the epics, a task's sub-issues, a task or a blocker's state, an epic search that reaches its listing limit, two live ad-hoc epics for one repo, a failed read of any in-flight source (the open PRs, the remote refs, a relay payload, a clone's branches or remotes), a malformed relay payload, repo roots that cannot be determined (no `--root` on a physical host) or do not exist, or a repo with open ad-hoc tasks and no clone, or two, under the repo roots is reported the same way (`adhoc queue for <name> in <home> could not be read`) and exits 1; no ad-hoc epic is an empty list and exit 0. For `hoshin`, the same task, blocker and in-flight failures, a hoshin epic search that reaches its listing limit, or two live hoshin epics, are reported as `hoshin queue for <name> in <home> could not be read`; no hoshin epic is an empty list and exit 0. When every queue was read but an item's sizing is in error, the full listing is printed (`--json` included), each such item is named on stderr as `vrg-queue: <ref>: <error>`, and the run exits 2. `--sort` or `--size` with a queue other than `planning`, or with none, and an unknown `--size` token exit 1. Nothing is created |
| Exit codes | 0 success; 2 every queue read in full, one or more items' sizing in error; 1 a queue could not be read, an item or task was stopped, or bad arguments (every usage error exits 1, never 2). 1 wins over 2, so 2 always means a complete listing |
| Status | Active |

### vrg-roadmap

Print the generated project roadmap: the epics in an org's `.github`, apart
from the standing, proxy and archived epics and the
[continuations](../standards/github-issues.md#chained-epics), whose tasks
their chain's head counts, in three sections. **In flight**
lists the open epics with at least one closed task, **Planned** the open epics
with none closed yet, and **Completed** the epics closed as completed, most
recently closed first, each with its close date, task count, repos and links
to its spec, plan and retrospective from its Documents section. An epic closed
as not planned is not listed. The docs-refresh workflow publishes the same
rendering.

The completed epics are read through the trust layer's search, each one's
latest close judged too: an epic an untrusted identity opened, edited,
retitled or closed is left out and reported on stderr, metadata only (counts
by cause under GitHub Actions).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_roadmap` |
| Args | `--org ORG` (default: the current repo's owner) |
| Preconditions | GitHub App credentials for the target org. Reads the configured trusted authors (the VM's `trusted-authors.toml`, else the host's `identities.toml` stanza) |
| Failure mode | Error on stderr, and nothing printed on stdout, when a read fails, including a completed epic's trust read and a completed epic whose Documents section is malformed |
| Exit codes | 0 success, 1 error |
| Status | Active |

### vrg-activity-log

Print the project activity log: issues closed across the org in the last 30
days. `--repo` narrows it to one repo; `--out-dir` instead writes the
multi-page form for a docs site (`index.md`, `days/<date>.md`,
`repos/<name>.md`). The docs-refresh workflow publishes it.

It reads the issues through the trust layer's batched search, which judges
each issue's author, editors, renames and latest close in the same paged
calls. An issue opened or last closed by an identity outside the trusted
roles is left out and reported on stderr, metadata only (counts by cause
under GitHub Actions). A window with more closures than GitHub's search
returns is split by date and read in full.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_activity_log` |
| Args | `--org ORG`, then `--repo REPO` or `--out-dir DIR` |
| Preconditions | GitHub App credentials for the target org |
| Failure mode | Exits 1 when no App installation covers the org, or on a trust-layer read failure (including a single day with more closures than the search returns); nothing is written |
| Exit codes | 0 success, 1 error |
| Status | Active |

### vrg-transcripts

Sweep, archive and list the Claude Code session transcripts of the Vergil
orgs, which every VM shares through the host's `~/.claude/projects`. `sweep`
makes one pass per org (every org the trusted authors list, or each `--org`
named): it moves the quiet sessions of closed epics, and of the planning
issues that became them, into the transcript archive
(`<projects_dir>/.vergil-transcripts/<org>/`), deletes temporary (`adhoc-`)
sessions and older copies of reused labels once idle past their periods, and
deletes the sessions of abandoned planning; it reports off-convention names,
skipped entries and per-item failures. A session open on this box, or active
in the last 24 hours, is never moved or deleted as an archived-class session.
`archive <ref>` moves, by hand, the quiet sessions of one closed epic or one
closed planning issue that became an epic. `list` prints what the archive
holds, per item, from its manifests. The command acts only on regular files
inside a session's tree and never follows a symbolic link. It runs only on the
Mac, on the host or in a Lima VM, and refuses on a cloud box; it does not
check the identity mode, so an agent may run it (its GitHub reads use the
running identity).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_transcripts` |
| Args | `sweep [--org ORG]... [--json]`, `archive <owner>/.github#<N>`, `list [--org ORG]... [--json]` |
| Preconditions | `shared_root` and `projects_dir` configured (`~/.config/vergil/shared-paths.toml` in a VM, else the host's `identities.toml`); the trusted authors configured; a live transcript store that is a real directory; GitHub access for the swept orgs |
| Failure mode | A refusal (cloud box, missing configuration, absent live store, an item `archive` will not move) on stderr; a failure on one item is listed in the report and the pass goes on; an authentication failure stops the command with the report so far |
| Exit codes | 0 done with no failure, 1 refusal, item failure or authentication stop |
| Status | Active |

### vrg-trusted-authors

The one accessor for the trusted-authors configuration: the GitHub identities
whose issues and comments automation may trust, and the Vergil orgs with their
automation Apps. It reads `~/.config/vergil/trusted-authors.toml` (delivered
into agent VMs by `vrg-vm`) if it exists, else the `[trusted_authors]` and
`[orgs.<org>]` stanzas of `~/.config/vergil/identities.toml`, else, in a
GitHub Actions job with neither file, `$VRG_TRUSTED_AUTHORS`. It prints
`human: <login>` and `agent: <login>`, one per line, then
`org: <org> automation: <slug>` for each Vergil org. Skills and doctrine name
this command, never the logins. See
[Trusted authors](../guides/account-setup.md#trusted-authors).

Four subcommands handle the GitHub Actions copies, the org variables
`VRG_TRUSTED_AUTHORS` (the `--json` value) and `VRG_AUTOMATION_APP` (the
org's own `automation_app`). Each takes `--org ORG`, or without it acts on
every listed org:

- `publish` writes both variables from the configuration, visibility `all`.
  It runs only as the human (a setup step, at org setup and whenever the
  file changes), and refuses an org where a repository-level variable of
  either name would shadow the org copy.
- `check` reads them back and prints a `FINDING:` line for each variable
  that is missing, invalid or not visible to every repo, for a
  `VRG_AUTOMATION_APP` that differs from the org's slug in
  `VRG_TRUSTED_AUTHORS`, and for each repository-level variable of either
  name. It runs as the org's automation App (in the daily config audit) or
  the human, and refuses the agent modes. `--values-out PATH` writes the
  current values as `{"<org>": {"<name>": "<value>"}}`, even with findings.
  With `--org` it needs no configuration.
- `render` prints the values the configuration implies, in that same shape,
  with no GitHub call, for comparison with the audit's values.
- `drift` compares the `trusted-authors-values` artifact of each org's latest
  Ops run on `develop` with `render`, the morning review's check. It fetches
  the artifact through `gh run download`, from a run of the org's own
  `.github/workflows/ops.yml` on `develop` by a `schedule` or
  `workflow_dispatch` event, and prints that run, then `<org>: no drift`, or
  a `DRIFT:` line and a unified diff per variable that differs (a value that
  is JSON is pretty-printed; a difference only in formatting says so). It
  reads the artifact only and runs in every identity mode, the agent modes
  included, so agents can run it; it never refuses an agent mode.

`app-secrets` checks that the automation App's Actions secrets,
`APP_CLIENT_ID` and `APP_PRIVATE_KEY`, reach each repo that runs an
unattended job of epic vergil-project/.github#1494. With `--org ORG`, or
without it for every listed org, it checks each repo of the org that is not
archived and has a `.github/workflows/` file named `cd.yml`,
`epic-rollup.yml`, `epic-sweep.yml` or `ops.yml`. Each `--repo OWNER/NAME`
(repeatable, not with `--org`) is checked whatever its workflows.

The App secrets live only in each repo's `automation` environment, never as
repository or organization secrets (epic vergil-project/.github#1384; see
[GitHub checks — the automation environment](config-audit.md#github-checks-the-automation-environment)).
So the check reads the `automation` environment's secrets and prints
`<owner>/<repo>: APP_CLIENT_ID=<source> APP_PRIVATE_KEY=<source>` per repo,
the source being `environment` or `MISSING`, with `(no automation
environment)` after it when the repo has none, which misses both. Then it
prints a `FINDING:` line for each missing secret, and one for each
repository or organization secret named `APP_CLIENT_ID` or
`APP_PRIVATE_KEY` that the repo can see, since the layout forbids those
copies. A copy never counts as the secret being present. It reads secret
names only, never a value: the secrets APIs return none, and each read
keeps only the `name` field. Like `check`, it runs as the org's automation
App or the human, and refuses the agent modes.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_trusted_authors` (config: `lib/trusted_authors.py`; Actions copies: `lib/trust_publish.py`; App secrets: `lib/app_secrets.py`) |
| Args | `--json` (prints `{"human": [...], "agents": [...], "orgs": {"<org>": {"automation_app": "<slug>"}}}`); `publish [--org ORG]`; `check [--org ORG] [--values-out PATH]`; `render [--org ORG]`; `drift [--org ORG]`; `app-secrets [--org ORG \| --repo OWNER/NAME ...]` |
| Preconditions | The VM file or the host stanzas exist, or, under GitHub Actions only, `$VRG_TRUSTED_AUTHORS` is set (not needed by `check --org`, `app-secrets --org` or `app-secrets --repo`). `publish`: an org admin's `gh` credential. `check`: read-only Variables permission at organization and repository level. `drift`: read-only Actions permission on `<org>/.github` (to list and download the artifact and read its run), in any identity mode. `app-secrets`: read-only Secrets, Environments and Actions permission on each repo, and Metadata to list the org's repos |
| Failure mode | Nothing configured, or an invalid configuration, prints the error on stderr and exits 1; it never prints a default. A GitHub API error stops `publish`, `check`, `drift` and `app-secrets` with the failing call named; `app-secrets` never reports a failed read as present or missing. `drift` never reads a missing source as no drift: no unexpired artifact from a `develop` run, a run that is not the org's `ops.yml` on `develop` by a schedule or dispatch, an artifact without `trusted-authors-values.json`, or a file that is not the `{"<org>": {"<name>": "<value>"}}` shape stops it with exit 2. Its one read of absence is an HTTP 404 on the `automation` environment's secrets, read only after the repo's own secrets list has succeeded: the repo has no `automation` environment |
| Exit codes | 0 success, or `drift` with no drift in any org; 1 not configured or invalid, `publish` refused or failed, `check` findings, `drift` finding a difference in at least one org, or `app-secrets` findings (a secret missing from the `automation` environment, or a forbidden repository or organization copy); 2 bad arguments, or `check`, `drift` or `app-secrets` could not run (refused identity, API error, no configuration, no usable artifact) |
| Status | Active |

### vrg-ruling

The agent's side of an authenticated ruling on a task issue (epic
vergil-project/.github#889): one round is the agent's request, the human's
reply and the agent's response, each a comment posted exactly once.
`request` posts a request from an items file and prints its comment ID,
refusing while the issue has an open exchange and naming that request.
`read` runs every turn check on the reply to a request and prints the reply
on stdout, with its comment ID on stderr; with `--json` a valid reply prints
`{"request": <ID>, "reply": <ID>, "body": "<text>"}` instead, and every other
outcome leaves stdout empty, so the exit code is the signal. `draft` builds the human's reply
from a reply items file, pushes it with git plumbing to the reserved ref
`refs/vergil/ruling-draft/<issue>/<request ID>` on the issue's repo, and
prints the human's `vrg-ruling-reply` command; it runs only in a clone
whose `origin` is the issue's repo, refuses once the request has a reply,
and posts nothing. `respond` re-runs `read`'s checks and posts the
response, which records the request and reply comment IDs; a re-run that
finds its own response already landed reports it and posts nothing. Either
way `respond` then deletes any leftover draft ref. `draft-scope` pushes a
scope change drafted for the human, the text alone, to
`refs/vergil/scope-draft/<issue>` and prints the human's `vrg-scope-change`
command; like `draft`, it runs only in a clone whose `origin` is the
issue's repo and posts nothing. A security item carries
only its ID: the fixed text `security finding, details given privately` in
a request, a decision
(`fix`, `file`, `defer` or `wont-fix`) in a draft, and an outcome
(`fixed`, `filed`, `deferred` or `wont-fix`) in a response. All text is
printable ASCII plus newline. See the
[vrg-ruling reference](dev/ruling.md) and the
[Human Replies guide](../guides/human-replies.md).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_ruling` (library: `lib/rulings/`) |
| Args | `request --issue 'OWNER/REPO#N' --items FILE`; `read --issue 'OWNER/REPO#N' --request ID [--json]`; `draft --issue 'OWNER/REPO#N' --request ID --items FILE`; `respond --issue 'OWNER/REPO#N' --request ID --reply ID --items FILE`; `draft-scope --issue 'OWNER/REPO#N' --text-file FILE` |
| Preconditions | The `user` identity mode; trusted authors list exactly one human login, and `<human>-vergil-user` is on the `agents` list; for `draft` and `draft-scope`, a clone whose `origin` is the issue's repo |
| Failure mode | A refusal or error prints the reason on stderr and exits 1; a fatal turn check names the check and the comment and exits 4. A failed post is never retried: the issue is re-read, and the tool reports the landed comment, says it did not land, or says it cannot tell |
| Exit codes | 0 success (or a valid reply), 1 refused or error, 2 bad arguments, 3 no reply yet, 4 fatal check |
| Status | Active |

### vrg-ruling-reply

The human's side of an authenticated ruling: it posts the human's reply to
the agent's request, as the human. It is a human-only command, run in the
human's own shell on the host, logged in to `gh` as themselves, the way
`vrg-submit-pr` is run; never through `!` in an agent session, whose shell
carries the agent's identity. It refuses in an agent identity mode, without
an interactive terminal, and unless `gh api user` reports the one human
login of the trusted-authors configuration. It refuses unless the request is
the issue's open request and has no reply yet. It reads the reply once, from
the agent's draft (the request's draft ref, pushed by `vrg-ruling draft`) or
from `--response-text`, refuses anything but printable ASCII plus newline,
and prints the reply exactly as it will be posted with its byte length and
SHA-256. On confirmation it reads the issue again, refuses if its trusted
comments changed while the prompt waited, posts exactly the bytes it showed,
once, and deletes the request's draft ref. A draft pushed again while the
prompt waits is never what is posted. Declining exits 1 and keeps the draft.
See the [vrg-ruling-reply reference](dev/ruling-reply.md) and the
[Human Replies guide](../guides/human-replies.md).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_ruling_reply` (library: `lib/rulings/`) |
| Args | `--issue 'OWNER/REPO#N' --request ID [--response-text TEXT]` |
| Preconditions | The human's own shell (not an agent identity), an interactive terminal, `gh` logged in as the human login; trusted authors list exactly one human login, and `<human>-vergil-user` is on the `agents` list |
| Failure mode | A refusal, a declined prompt or an error prints the reason on stderr and exits 1, posting nothing; a fatal turn check names the check and the comment and exits 4. A failed post is never retried: the issue is re-read, and the tool reports the landed comment, says it did not land, or says it cannot tell |
| Exit codes | 0 posted, 1 refused, declined or error, 2 bad arguments, 4 fatal check |
| Status | Active |

### vrg-scope-change

Posts a scope change on a task issue (an addition to the task's scope, a
narrowing of it, or a ruling on an item awaiting one) as the human, so merge
review can count it as the human's. It is a human-only command, run in the
human's own shell on the host, like `vrg-ruling-reply`, and refuses in an
agent identity mode, without an interactive terminal, and unless `gh api
user` reports the one human login of the trusted-authors configuration. It
refuses while the issue has an open ruling exchange. It reads the text once,
from the agent's draft (`refs/vergil/scope-draft/<issue>`, pushed by
`vrg-ruling draft-scope`) or from `--text`, refuses anything but printable
ASCII plus newline, and renders the comment as the header line
`Scope change`, a blank line and the text. That header is how a scope
change is recognised, together with the human login as its author. If the
human has already posted exactly that comment, it prints its ID and posts
nothing. Otherwise it prints the comment with its byte length and SHA-256,
and on confirmation re-reads the issue, refuses if its trusted comments
changed while the prompt waited, posts exactly the bytes it showed, once,
prints the comment ID and deletes the draft ref. See the
[vrg-scope-change reference](dev/scope-change.md) and the
[Human Replies guide](../guides/human-replies.md#scope-changes).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_scope_change` (library: `lib/rulings/`) |
| Args | `--issue 'OWNER/REPO#N' [--text TEXT]` |
| Preconditions | The human's own shell (not an agent identity), an interactive terminal, `gh` logged in as the human login; trusted authors list exactly one human login, and `<human>-vergil-user` is on the `agents` list; no open ruling exchange on the issue |
| Failure mode | A refusal, a declined prompt or an error prints the reason on stderr and exits 1, posting nothing. A failed post is never retried: the issue is re-read, and the tool reports the landed comment, says it did not land, or says it cannot tell; a re-run finds a landed comment and posts nothing |
| Exit codes | 0 posted or already posted, 1 refused, declined or error, 2 bad arguments |
| Status | Active |

### vrg-merge-review-check

The merge-review result check (epic vergil-project/.github#881): it checks
a reviewer's stored reply against the request it answers, by the rules of
the [merge-review protocol](https://github.com/vergil-project/vergil-tooling/blob/develop/docs/specs/merge-review-protocol.md).
It first reads the capture record the plugin's capture hook wrote beside the
result, `capture-<step>.json` in the result's directory (`<step>` from the
request), and refuses a result with no record, a malformed record, one for
another step or request, or one whose `result_sha256` is not the SHA-256 of
the result file's bytes, so a result edited after the capture is refused.
The reply must open, after optional whitespace, with exactly one
`merge-review-result` fenced block holding one JSON object, with no second
such block anywhere. The block must carry exactly the schema's fields at
every level, copy the request's `step` and `request_id`, use only the
defined questions, kinds and statuses, give each finding an ID with its
step's prefix, keep every summary and location to one line of printable
ASCII (a summary at most 300 characters, none on a security finding), raise
no `production-safety` finding on a `docs-only` change, and, in a check,
raise no `pre-existing` finding and give exactly one `fix_status` per ID the
request listed. A summary or location that carries the vrg-ruling marker
prefix is refused too, so it can go into a `vrg-ruling` item unchanged. On
success it prints `{"step", "counts", "security", "fix_status"}` as JSON on
stdout, plus `count_normalised` when a coverage count was normalised. A refusal names the rule, the finding by ID (or by position when
the ID is bad) and, for a bad character, its code point and offset; it
never repeats the refused value. It reads the two files and the capture
record, and writes nothing.

Rule 11 (coverage) checks that the reply's last non-empty line reads
`Diff read: through line <n>`, where `<n>` is the last line number `Read`
showed the reviewer, and in a check that the line before it reads
`Fix diff read: through line <n>` the same way, for the fix diff. The count
`N` is the request's `diff_lines` (`fix_diff_lines` for the fix diff). `<n>`
must equal `N`, or equal `N+1` only when the patch file (`diff-<step>.patch`,
or `fix-<step>.patch`, beside the result) ends in a newline, since `Read`
shows one phantom line past such a patch. A short read, `N+1` on a patch
without a final newline, `N+2` or more, or a missing or malformed line is
refused. The old form, `Diff read: <read> of <total> lines`, is no longer
accepted: a reply in it (or its `Fix diff read:` form) fails rule 11.
A count accepted as `N+1` is listed in the summary's `count_normalised` key
(`"Diff read"`, `"Fix diff read"` or `"both"`), which is absent otherwise.
The request's line counts and any `diff_parts` or `fix_diff_parts` manifest
are checked as well: a manifest must sum to its count, and is present exactly
when the count is over 2000 lines.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_merge_review_check` (library: `lib/merge_review/`) |
| Args | `--request FILE --result FILE` |
| Preconditions | The capture record `capture-<step>.json` beside the result; no identity mode, network or git access |
| Failure mode | `ERROR: <rule>` on stderr and exit 1, with nothing on stdout |
| Exit codes | 0 the result passed, 1 it failed or a file could not be read, 2 bad arguments |
| Status | Active |

### vrg-merge-review-close

Posts merge review's closing comment on the task issue, as the agent, with
its machine-readable record line (epic vergil-project/.github#1384):
`Merge review record: head=<sha> fingerprint=<hex> outcome=<outcome>`.
`--body-file` holds the closing comment as the merge-review skill writes
it: the eligibility line for `--outcome` first, then the closing state of
every item. Every line is kept, and the record line goes right below the
eligibility line. On a fix to an open PR (the run's merge-review directory
holds `open-pr.json`) the command also sets the `Branch as reviewed:` line
right below the eligibility line, its value computed from the run's own
state files: `yes` only when the run stopped for a human ruling, reached no
other stop, ran no fix step, kept its branch at the reviewed head and raised
no security item; otherwise `no`. A body line that disagrees is refused, and
a body with no line gets the computed one. A state file that cannot be read
counts as not met, and is named on stderr. A run before report-ready has no
such line, and a body line there is refused. The comment ends with its `merge-review-counts` machine record: the run's findings by kind, security findings excluded, summed over the run's result files, or `null` for a run with no review result. Each result counted must pass its capture check (`capture-<step>.json`, rule 10) first, as `vrg-merge-review-check` checks it. A body line that starts with the machine-record prefix is refused, since that record is computed. A result file that cannot be read, checked or capture-checked is named on stderr and nothing is posted. The command computes the head and the
[change fingerprint](https://github.com/vergil-project/vergil-tooling/blob/develop/src/vergil_tooling/lib/change_fingerprint.py)
itself; it takes neither as an argument. For an issue of a batch before
handoff (it has a batch marker), the change is that issue's own, from the
issue's own commit, the one non-fixup commit of `origin/develop..HEAD` whose
subject ends in `(#N)`, with the `fixup!` commits directly after it folded in,
from that commit's parent (the marker's `base_sha` is not used); later
commits are excluded, and a `fixup!` of it after another commit is refused,
since it must be folded first. Folded, its fingerprint is the commit's. Otherwise, a fix to an open PR included, it is the change since
the merge base with `origin/develop`. Submit, the watch and the audit read
the records back from the trust layer's comment stream, human and agent
comments alike as `vrg-issue-read` reads them; only an agent-posted comment,
skipping an edited one, can be a record. A re-run that finds the same comment already
posted by the agent prints its ID and posts nothing.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_merge_review_close` (library: `lib/merge_review/record.py`) |
| Args | `--issue 'OWNER/REPO#N' --outcome OUTCOME --body-file FILE` |
| Preconditions | The `user` identity mode, as `<human>-vergil-user`; a clean worktree whose clone's `origin` is the issue's repository; `--outcome` `eligible` or `not-eligible (<reason>)` (stopped, waiting, fatal and error are refused); a body whose first line is the eligibility line for that outcome and which has no record line of its own |
| Failure mode | `vrg-merge-review-close: <reason>` on stderr and exit 1, posting nothing. A failed post is never retried: the issue is re-read, and the tool reports the landed comment, says it did not land, or says it cannot tell |
| Exit codes | 0 posted or already posted (the comment ID on stdout), 1 refused or error, 2 bad arguments |
| Status | Active |

### vrg-engineering-principles

Prints the engineering principles that CLAUDE.md's template region carries
at a revision: the `## Engineering principles` section, from its heading to
the next level-2 heading or the region's end marker. `--rev` names the
revision, such as `origin/develop`, and it is read with
`git show <rev>:CLAUDE.md`, never from the working tree, so an edit not yet
committed plays no part. The merge-review request builder reads the same
section at the review's base, as `engineering_principles`.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_engineering_principles` (library: `lib/repo_config.py`, `engineering_principles_at`) |
| Args | `--rev REV [--repo-root PATH]` (`--repo-root` defaults to the current directory) |
| Preconditions | The repository has a `CLAUDE.md` at `REV`, with exactly one template region (between the `vergil:template:claude-md` markers) holding exactly one `## Engineering principles` section with text |
| Failure mode | `ERROR: <message>` on stderr and exit 1, naming a missing or broken region, a missing, repeated or empty section, an unknown revision, or no `CLAUDE.md` at `REV` |
| Exit codes | 0 the section was printed, 1 error, 2 bad arguments |
| Status | Active |

### vrg-repo-steering

Prints the repo's own steering: its CLAUDE.md at a revision, with the managed
template region and the standard header above it cut out. `--rev` names the
revision, such as `origin/develop`, and the text is read with
`git show <rev>:CLAUDE.md`, never from the working tree, so an edit not yet
committed plays no part. A repo with nothing outside the template prints
nothing and exits 0. The reader is `own_steering_at`, shared by the commands
that need a repo's own text.

The dispatch mode, `--task-repo <owner>/<repo> --project-dir <path>`, is for the
hook that appends a repo's steering to a task run's or a writer's prompt.
`--project-dir` is the session's launch directory. The projects root is the
grandparent of that repo's main clone, as a physical path with symlinks resolved,
so it holds on the host, local VMs and cloud VMs. The task repo's main clone is
found there by its origin, and the repo must be a fleet repo: `vergil.toml` at
its `origin/develop`, and its org's `.github` clone under the root, checked with
no network call. The command prints the repo's own steering at `origin/develop`
(reviewed, merged text only, never a worktree's copy), framed to append to the
prompt. A task repo that is the session's own prints nothing. `<owner>` and
`<repo>` must each be one plain path component. `--deadline-seconds` (default 20)
bounds the whole run with `signal.alarm`, so a slow lookup fails closed with
exit 5 rather than running past the hook's own timeout.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_repo_steering` (library: `lib/repo_steering.py`, `own_steering_at`) |
| Args | `--rev REV [--repo-root PATH]` (`--repo-root` defaults to the current directory), or `--task-repo OWNER/REPO --project-dir PATH [--deadline-seconds N]`; the two modes are mutually exclusive |
| Preconditions | The repository is a git repository, and `REV` names a commit. An empty or option-like `REV` is refused. In the dispatch mode the task repo's main clone is under the projects root, and it is a fleet repo |
| Failure mode | `vrg-repo-steering: <repo or path>: <cause>` on stderr, one line per failure, naming a git failure or an unknown revision (exit 1), a refused `REV` (exit 2), no `CLAUDE.md` at `REV` (exit 3), a missing or broken template region (exit 4), or, in the dispatch mode, a root, clone or fleet check that cannot be resolved, or a passed deadline (exit 5). Exit 4's message names the fix: the template sync or the config audit's fix, then a fetch of the repo's main clone |
| Exit codes | 0 the steering was printed (nothing when the repo has none outside the template, or in the dispatch mode when the task repo is the session's own), 1 a read failure, 2 bad arguments or a refused `REV`, 3 no `CLAUDE.md` at `REV` (`origin/develop` in the dispatch mode), 4 a missing or broken template region, 5 unresolved (dispatch mode only: no root, clone or fleet repo, two clones, or the deadline passed) |
| Status | Active |

### vrg-change-class

The merge-review change classifier (epic vergil-project/.github#881): it
prints `docs-only` or `code` for the files a branch changed since its merge
base with `--base` (`git diff --name-status -M <base>...<head>`), so commits
added to the base after the branch was cut never count. A change is
`docs-only` only when every changed file is an addition or an edit of a
path on the documentation allow-list; any deletion, rename or type change,
any change to `vergil.toml`, and an empty change are `code`. The allow-list
is `README.md` and `CHANGELOG.md`, plus the repository's own paths from
`vergil.toml` as committed at the merge base (never the working tree's
copy):

```toml
[merge-review]
docs-paths = ["docs/guides/", "NOTICE.md"]
```

An entry ending in `/` covers everything below it; any other entry is that
one file. Markdown is not documentation by its extension: list only paths
that hold nothing that controls behaviour. The command is for humans and
debugging; the merge-review skill gets the class through the request
builder, which runs the same classifier. It reads the repository and writes
nothing. See the [Merge Review guide](../guides/merge-review.md) for how the
class and the three merge-review commands fit together.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_change_class` (library: `lib/merge_review/change_class.py`) |
| Args | `--base REF [--head REF]` (`--head` defaults to `HEAD`) |
| Preconditions | Run inside the repository, whose merge base has a valid `vergil.toml` |
| Failure mode | `ERROR: <message>` on stderr and exit 1 (an unknown ref, no merge base, a merge base with no `vergil.toml` or an invalid one) |
| Exit codes | 0 the class was printed, 1 error, 2 bad arguments |
| Status | Active |

### vrg-merge-review-request

The merge-review request builder (epic vergil-project/.github#881): it
writes a review or check request, by the
[merge-review protocol](https://github.com/vergil-project/vergil-tooling/blob/develop/docs/specs/merge-review-protocol.md),
into the task's private directory,
`build/.vergil-state/issue-implement/<N>/merge-review/` in the main clone,
and prints the request's path. It writes `request-<step>.json`,
`diff-<step>.patch` (`git diff <base_sha> <head_sha>`, where `base_sha` is
the merge base of `--base` and `HEAD`) and, for a check,
`fix-<step>.patch` (`git diff <fix_base_sha> <head_sha>`). A diff over 2000
lines is also written in numbered parts, `diff-<step>.part-<NN>.patch` (and
`fix-<step>.part-<NN>.patch` for a fix), listed in the request as
`diff_parts` (`fix_diff_parts`), with each part's line count; the request
carries `diff_lines` (and `fix_diff_lines`) for the reviewer's coverage line.
Before it reads
or writes anything, with or without `--ensure-dir`, it refuses unless the
current clone's `origin` is the `--issue` repository (every push URL names
it on github.com, or on the forge when this machine has a forge configured),
naming both repositories. It refuses,
naming the reason, unless the worktree is clean and the last `vrg-validate`
run (its record, `.vergil/vrg-validate-last.json`) was a full run that
started clean at `HEAD`, exited 0 and passed every stage; the passed stages
become `validate_stages`. The change class is
[`vrg-change-class`](#vrg-change-class)'s, with the allow-list committed at
the merge base.

It reads the body of the `--issue` itself, as `issue_body`, through the
trust layer, and refuses when the layer does not trust it (metadata only,
never the body's text); it derives
`epic_open_tasks` from the issue's native parent, read through the chain
layer (a [continuation](../standards/github-issues.md#chained-epics) means
its chain's head): when the parent carries `epic` and not `ad-hoc`, the
open native children of the epic's whole chain, as `{"ref", "title"}`,
without the issue itself; otherwise `[]`. When the
parent is a proxy epic (it also carries `proxy`), the open tasks are
instead those of the proxy's primary, its own and every proxy's, as
[`vrg-epic-audit --epic`](#vrg-epic-audit) lists them in its `children`,
again without the issue itself. It refuses when the issue, its parent's
labels or the children cannot be read, on chain drift, and, for a proxy, when its
`Primary:` line cannot be resolved, the primary has no trusted `Proxy:`
comment naming it back, or any of the primary's proxy links is broken.

It reads the comments of the `--issue` itself through the trust layer,
every page, and keeps only those posted by the one human login of the
trusted-authors configuration (see
[`vrg-trusted-authors`](#vrg-trusted-authors)), a GitHub user account, and
edited by no one else, oldest first, as
`issue_comments`, each `{"author", "created_at", "body"}`. Agent and
third-party comments are dropped. A human comment that has been edited is
left out and counted in `issue_comments_excluded_edited`. It refuses when
the configuration lists no human login or several, when the comments
cannot be read, and when a kept comment's `created_at` is not an ISO 8601
timestamp with a time zone, naming the comment by ID and never echoing a
value.

It also carries `engineering_principles`: the `## Engineering principles`
section of the template region of CLAUDE.md as committed at `base_sha`, read
with [`vrg-engineering-principles`](#vrg-engineering-principles) and never
the worktree's copy. It refuses when that CLAUDE.md has no template region,
a broken one, no such section, a repeated one, or one with no text, naming
CLAUDE.md at the base; the field is never empty.

A check takes `--fix-base` (the `HEAD` the previous step judged, refused
unless it is the `head_sha` of that step's stored request), one
`--earlier-result` per earlier step in step order, each checked against
that step's stored request and its capture record (so a result edited
after its own step's check is refused), `--fix-id` for each earlier ID asked to change
(it becomes `earlier_finding_ids`) and `--ruled-id` for each earlier defect
the human excused (not sent to the reviewer). It refuses an ID no earlier
result raised, an ID given to both, a check with no `--fix-id`, and an
earlier defect named by neither unless a later result marks it `fixed`.
Each `--earlier-result` also reads that result's patch file to judge a coverage count that reads N+1.

For a fix to an open PR, `--pr` names the PR by number or URL. The PR must
be in the `--issue` repository, open, and a same-repo PR with a trusted
author headed by the current branch, and its body must be one the trust
layer trusts: a linkage line an outsider wrote or edited in never names an
issue. When its body has more than one `Closes` line it is a batch PR: the
`--issue` must be one of them, and every step's request adds
`batch_issues` (each other issue's ref, body and human comments, read as
for the `--issue`), `batch_commits` (every commit under review as
`{"sha", "subject", "issue"}`, its issue the one its subject's trailing
`(#N)` names) and `batch_commits_path` (`commits-<step>.patch`, each
commit with its own patch), and leaves the batch's issues out of
`epic_open_tasks`. It refuses a merge commit, a commit naming no issue of the
PR, an issue with no commit, and a check whose batch issues differ from its
previous step's. Every `--pr` request, single-issue or batch, also adds
`pr_head_sha` (the PR's head commit as GitHub reports it) and `fix_commits`
(the commits after it, `{"sha", "subject"}`, oldest first; a merge commit in
that range is refused; `null` when that head is no longer an ancestor of
`HEAD`, the branch having been rebased, and is the explicit "could not tell"
value, never an empty list, with how the reviewer handles it defined in
[vergil-project/vergil-claude-plugin#1509](https://github.com/vergil-project/vergil-claude-plugin/issues/1509)),
so the reviewer judges each as the fix it was meant to make. A single-issue PR
must link the `--issue`, and apart from those fields its request is the one
built without `--pr`. See the protocol's
[A batch PR](https://github.com/vergil-project/vergil-tooling/blob/develop/docs/specs/merge-review-protocol.md#a-batch-pr).

Before writing, and on its own with `--ensure-dir`, it checks the private
directory level by level: `build` must be a real directory (it is created
when absent), and each level from `.vergil-state` down to `merge-review`
must be a real directory, not a symlink, with mode 700; an absent level is
created mode 700. The caller runs `--ensure-dir` before every write it
makes there, and writes only to the path it prints.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_merge_review_request` (library: `lib/merge_review/request.py`, `lib/merge_review/open_pr.py`, `lib/merge_review/state.py`, `lib/build_dir.py`, `lib/validate_record.py`, `lib/rulings/comments.py`, `lib/rulings/identity.py`) |
| Args | `--issue OWNER/NAME#N --base REF --step {review,check,check-<k>} [--design-source FILE]... [--pr N\|URL] [--fix-base SHA --earlier-result FILE... --fix-id ID... [--ruled-id ID]...]`, or `--issue OWNER/NAME#N --ensure-dir` |
| Preconditions | Run inside the task's worktree after `vrg-container-run -- vrg-validate` passed at `HEAD`; trusted authors are configured with exactly one human login, and GitHub is reachable to read the issue, its comments and its epic's sub-issues (and, with `--pr`, the PR and each of its issues) |
| Failure mode | `ERROR: <reason>` on stderr, nothing on stdout |
| Exit codes | 0 the path was printed, 1 a refusal or error, 2 bad arguments, 3 a check's `--fix-base` is not an ancestor of `HEAD` (the branch was rebased) |
| Status | Active |

### vrg-state-dir

Create and check a skill's private state directory under `build/.vergil-state/`
in the main clone, as
[doctrine §1.5](https://github.com/vergil-project/vergil-claude-plugin/blob/develop/docs/paad-review-doctrine.md#15-state-directories)
requires, and print its absolute path. `--kind` is one of:

- `operational` (the security items of `issue-validate` and `issue-deploy`),
  `issue-implement` or `upstream-report`, each with `--issue OWNER/NAME#N`,
  checking `build/.vergil-state/<kind>/<N>/`.
- `design-review`, with `--issue OWNER/NAME#M` (the planning issue) and an
  optional `--round ID`, a `S`, `P` or `A` then digits (`S1`, `P12`, `A3`).
  Without `--round` it checks and prints the planning issue's directory alone,
  `build/.vergil-state/design-review/<M>/`, before any round exists (the
  design-review seal step uses it there, as `vrg-state-dir --kind
  design-review --issue <owner/name#M> --ensure`). With `--round ID` it checks
  `build/.vergil-state/design-review/<M>/<ID>/`. The tool is idempotent: an
  existing directory is accepted and its contents are left untouched. Whether
  a round may pre-exist is the caller's decision under doctrine §1.5, not the
  tool's.
- `hoshin`, with `--repo OWNER/NAME`, `--date YYYY-MM-DD` (a real calendar
  date) and `--mode start` or `--mode end`, checking
  `build/.vergil-state/hoshin/<date>-<mode>/`. There is no issue, so `--issue`
  does not apply to it.

An option the kind does not take, a required one left out (`--round` is
optional for `design-review` only), or a malformed `--round`, `--date`,
`--repo` or `--mode` is a usage error (exit 2, nothing on stdout, nothing
created).

`build` must be a real directory (it is created when absent), and each level
from `.vergil-state` down to the kind's last level must be a real directory,
not a symlink, with mode exactly 700; an absent level is created mode 700. A
level that fails stops the command before anything is created below it. These
are the checks
[`vrg-merge-review-request --ensure-dir`](#vrg-merge-review-request) makes,
through the same code. Before it creates or checks anything, it refuses
unless the current clone's `origin` is the `--issue` repository, or the
`--repo` repository for `hoshin`, naming both repositories. For
`design-review` the repository is the docs repo, `<owner>/.github`, not the
planning issue's own repository (which may be a member repo), and the refusal
names the docs repo. The caller runs it
before every write it makes there, and writes only to the path it prints.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_state_dir` (library: `lib/merge_review/state.py`, `lib/build_dir.py`) |
| Args | `--kind {operational,issue-implement,upstream-report,design-review,hoshin} --ensure`, with `--issue OWNER/NAME#N` (every kind but `hoshin`), `--round ID` (`design-review`, optional: without it the check is `design-review/<M>/` alone), or `--repo OWNER/NAME --date YYYY-MM-DD --mode {start,end}` (`hoshin`) |
| Preconditions | Run in a clone (or worktree) of the `--issue` repository, or of the `--repo` repository for `hoshin`; for `design-review`, of the `--issue` owner's `.github` docs repo |
| Failure mode | `ERROR: <reason>` on stderr, nothing on stdout |
| Exit codes | 0 the path was printed, 1 a refusal or error, 2 bad arguments |
| Status | Active |

### vrg-non-review-item

Assign and post the `N0.<i>` IDs of non-review items on a task issue, as
doctrine §1.7 requires. A non-review item is a finding the run leaves for the
human on the issue, not a security item. Four subcommands:

- `next-id --issue OWNER/NAME#N` prints the ID the next item would get: one
  more than the highest `N0.<i>` token in the bodies of the issue's trusted
  comments, or `N0.1` when there is none. A token counts only as a whole
  token. The issue body and an untrusted comment are not counted, and an
  `N0.S<i>` security token never counts. It is read-only.
- `post --issue OWNER/NAME#N --item-file FILE [--item-file FILE ...] [--base SHA]`
  posts one comment holding every file's item, IDs running on from the next ID
  in file order. The posted comment's ID goes to stdout and the assigned IDs to
  stderr. Each item is shown as `- N0.<i> [<tier>]: <first line>`, its
  continuation lines indented by two spaces, and a legacy item as
  `- N0.<i>: <first line>`.
- `status --issue OWNER/NAME#N [--json]` prints each non-review item and whether
  it is settled. It exits 0 when every item is settled and 3 when any is not,
  listing the pending items on stderr. See **Status** below.
- `tally --issue OWNER/NAME#N [--json] [--post]` prints the task's tally line,
  or with `--json` its fields as a JSON object. `--post` posts the line once, as
  the agent, and prints it. See **Tally** below.

**Item files.** Each `--item-file` is one item, in one of two forms:

- A JSON object, a **tiered** item:
  `{"tier": "A" | "B" | "C", "text": <str>, "cites": {...}, "recommend": {...}}`.
  `text` is a non-empty string, and no ID goes in it. `cites` is
  `{"source": "spec" | "plan" | "principle", "ref": <str>}`, required for Tier B
  and refused for any other tier. `recommend` is
  `{"word": <ruling word>, "direction": <str>}`, required for Tier C and refused
  for any other tier. The ruling word is one of `fix`, `accept`, `decline`,
  `dismiss` or `file`. An unknown field is refused.
- Any other content, a **legacy** item: its whole text is the item, untiered.

A `ref` or `direction` is one line of plain text. A `principle` citation's `ref`
must equal, verbatim, the leading sentence of one bullet of the `## Engineering
principles` section as `--base` commits it: the bullet's text up to and
including its first `.`. Without `--base`, a principle citation is refused.

**Settled and awaiting.** Tier A and B items are **settled in the run**: they
post under `Settled in the run`. Tier C and legacy items **await a ruling**:
they post under `Awaiting a ruling`. A `post` never mixes the two. A list of
both kinds is refused, naming the files of each kind, and posts nothing.

**The record.** The comment's last line is a `non-review-items` machine record
(see [Machine records](dev/machine-records.md)) that holds each item's ID, tier,
citation and recommendation. A legacy item's record has `tier: null`. The prose
above it is for people; `posted_items` reads the record only.

A `post` is refused, with nothing posted, when an item file is unreadable or
empty, when it is not valid for its form (a missing or unknown field, a tier
outside `A`, `B` and `C`, a citation or recommendation the tier does not allow,
a ruling word outside the closed set, a principle citation that is not a leading
sentence at `--base`), when an item starts with an `N0.` ID (the tool assigns
the ID), when any item holds an `N0.S<i>` security token (security items are
never posted here; their details stay in the terminal and only a count is
posted), when a text is not plain text, when a text has a line that imitates a
ruling or a machine record (a line starting `Human ruling:`, `Driver ruling:`,
`Recorded:` or `- N0.`, once indentation is stripped, or a text containing
`<!--` or `vergil-record`), when settled and awaiting items are mixed, and when
the issue has an open ruling exchange (the open request is named). The refusal
names the file it is about. At least one `--item-file` is required, so an item
is never posted without an ID. `post` runs only in the `user` identity mode, as
the derived agent login, and posts exactly once. `next-id` needs neither.

**Status.** `status` settles each item from the machine records and from the
doctrine's ruling lines, never from prose. Only comments the agent posted, with
no edit by anyone, count. An item is settled:

- by its Tier A or B entry in a `settled` record (`tier-a` for A, `driver` for B);
- else by a `Human ruling: <ID> <word>: <direction>. <time>` line on its ID
  (`human`), where `<word>` is one of the five item words `fix`, `accept`,
  `decline`, `dismiss` or `file`;
- else by a `Recorded: <ID>` line (`recorded`), where `<ID>` is an `N0.<i>` ID.
  A `Recorded: N0.S<i>` line for a security item (`S` then a positive integer,
  no leading zero) is recognised and settles no non-review item.

A `Human ruling:` line on an ID that no record names settles nothing. When an ID
has more than one item-word ruling line, the command is refused, naming the ID
and both comments: neither the first nor a later one is kept. An ID that appears
in more than one non-review-items record is refused in the same way, naming the
ID and both comments, and is counted nowhere. `status` and `tally` both refuse.

The parser knows every ruling form doctrine section 1.7 defines. The other forms are
recognised and counted nowhere: `Human ruling: N0.S<i> record|reject: ...` for a
security item, `Human ruling: N0.<i> extract|continue|handoff|unbatch: ...` for a
batch stop, and the security counts line
`Human ruling: security: <k> findings: <k> fix, <k> record, <k> reject. <time>`.
A line that starts `Human ruling:` and matches no form is **malformed**: it is
reported on stderr with its comment's ID, counted nowhere, and both `status` and
`tally` exit 1. A line that starts `Recorded:` and does not match `Recorded: <ID>` (an `N0.<i>` or
`N0.S<i>` ID) is malformed in the same way, and is never ignored.

**Legacy comments.** A comment posted before this release has an `Awaiting a
ruling` first line and no `non-review-items` record. Neither command reads its
prose. `status` exits 1, naming the comment's ID as a legacy-format comment; the
remedy is to delete the legacy comment and run the task again, which posts any
open item again in the new format. `tally` counts it in `legacy` (it adds no item
count), names its ID on stderr and goes on.

**Tally.** The line has this form, byte for byte (the bracketed parts appear only
when non-zero):

```text
Triage: A <a>, B <b>, C <c>[, untiered <u>][, <l> legacy comments]; review: <o> out-of-scope, <d> defect (<r> records[, <k> without counts]); human: <n> accept, <n> fix, <n> decline, <n> dismiss, <n> file; matched recommendation <m>/<t>
```

- `A`, `B`, `C`: the items recorded in each tier across the trusted
  `non-review-items` records. `untiered` counts the legacy items (`tier: null`)
  in those records.
- `review`: the merge review's `out-of-scope` and `defect` findings, summed over
  every merge-review record on the issue. The counts come from each closing
  comment's counts record. `<r> records` counts every merge-review record; a record
  with no counts (an older closing comment) adds nothing and is shown as
  `<k> without counts`.
- `human`: the item-word ruling line on each ID, counted by word; an ID with
  more than one is refused, not counted. A ruling on an unknown ID or on an
  untiered, Tier A or Tier B item counts here too.
- `matched recommendation <m>/<t>`: `<t>` is the rulings on a Tier C item with a
  recommendation; `<m>` is how many of those use the recommendation's word.

`--json` prints the tally's fields as a JSON object, with `human` as an object.
`--post` posts the line once as the agent and prints it; with `--json` it posts
the line and prints the JSON. `--post` runs only in the `user` identity mode, and
is refused, with nothing posted, while a ruling or `Recorded:` line is malformed,
since the tally would be incomplete. A refusal of an item ID in several records or
of several item-word rulings on an ID also posts nothing.

`tally` reads the issue's trusted comments once per run, whatever its flags: the
items, the rulings and the review records all come from that one read, and a
successful `--post` reads nothing more: its check for a landed post uses the IDs
from that read. Only a post that fails reads the issue again, to tell whether it
landed.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_non_review_item` (library: `lib/non_review_items.py`, `lib/triage_tally.py`, `lib/merge_review/record.py`, `lib/machine_record.py`, `lib/rulings/`) |
| Args | `next-id --issue OWNER/NAME#N`, or `post --issue OWNER/NAME#N --item-file FILE [--item-file FILE ...] [--base SHA]`, or `status --issue OWNER/NAME#N [--json]`, or `tally --issue OWNER/NAME#N [--json] [--post]` |
| Preconditions | Trusted authors are configured with exactly one human login; `post` and `tally --post` run in the `user` identity mode, with the derived agent login on the trusted authors' `agents` list; GitHub is reachable to read the issue's comments |
| Failure mode | `vrg-non-review-item: <reason>` on stderr; a refusal posts nothing |
| Exit codes | 0 success; 1 a refusal or error (`status`: a legacy comment, a malformed ruling or `Recorded:` line, an item ID in more than one record, more than one item-word ruling on an ID, or a malformed record; `tally`: a malformed ruling or `Recorded:` line, an item ID in more than one record, more than one item-word ruling on an ID, a malformed record or a read failure); 2 bad arguments (including no `--item-file`); 3 `status` only: an item is not settled |
| Status | Active |

### vrg-writer-ledger

Record the writer's commits in the `issue-implement` ledger, and check that
every commit of a run is on it, so that a run cannot go on without the
writer's record. The ledger is `build/.vergil-state/issue-implement/<N>/writer-commits`
in the main clone. Each line is one commit, tab separated: its kind, its full
SHA and its subject. The kind is `writer`, `security-fix` or `rebase`. Lines are
only ever appended. Two subcommands:

- `add --issue OWNER/NAME#N --kind {writer,security-fix,rebase} --commit SHA
  [--commit SHA ...]` appends one line per commit. Each commit must resolve and
  be an ancestor of `HEAD`, and its subject is read from git, never typed by
  the caller. Every commit is checked before any line is written, so a bad one
  writes nothing. A line already on the ledger is skipped with a note on
  stderr, so a re-run is safe. Each line written is printed on stdout.
- `check --issue OWNER/NAME#N [--issue OWNER/NAME#N ...] --base REF [--after-rebase]`
  is the run's gate. Each named issue's ledger must exist: a missing ledger is
  refused, and the message names that ledger and says the run must not continue.
  Every commit of `REF..HEAD` must have its subject on the union of the named
  ledgers, which is how a batch PR is checked in one call. Commits match by
  subject, never by SHA, because a rebase keeps subjects and changes SHAs. A
  commit with no matching line is listed, with its SHA and subject, as not in
  the ledger. With `--after-rebase`, every subject of the union that is not a
  `fixup!` subject must also appear exactly once in the range, and a missing or
  duplicated subject is refused; a subject on two ledgers counts once. A repeated
  `--issue` for the same issue is ignored. `check` creates nothing, and on
  success it prints one line: how many commits it checked, and whether they were
  checked against one ledger or the ledgers of several issues.

A subject that is empty, or holds a tab, CR or newline, cannot be recorded,
because a ledger line has exactly three fields. Both subcommands run in a clone
or worktree of the issue's repository, as `vrg-state-dir` does. Each `--issue`
reference's owner/repo must match the clone's `origin` repo, on github.com or on
the forge when this machine has one: a clone of another repository is refused,
naming both repositories, and so is an `origin` that is neither or none. Each
checks the directory level by level, refusing a symlink, a non-directory or a mode
other than 700, and refuses a ledger file that is a symlink or not a regular
file. The ledger is created mode 600.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_writer_ledger` (library: `lib/writer_ledger.py`, `lib/merge_review/state.py`) |
| Args | `add --issue OWNER/NAME#N --kind {writer,security-fix,rebase} --commit SHA [--commit SHA ...]`, or `check --issue OWNER/NAME#N [--issue OWNER/NAME#N ...] --base REF [--after-rebase]` |
| Preconditions | Run in a clone (or worktree) of the issue's repository; every `--commit` is an ancestor of `HEAD` |
| Failure mode | `ERROR: <reason>` on stderr, nothing on stdout |
| Exit codes | 0 success, 1 a refusal or error, 2 bad arguments |
| Status | Active |

### vrg-design-round

Guard the design-review round record of `epic-create`. A round's findings are
kept in a scratch copy, `build/.vergil-state/design-review/<M>/<ID>/` in the docs
repository's main clone, where `<M>` is the planning issue and `<ID>` the round:
`S` (spec pushback), `P` (plan pushback) or `A` (alignment), then digits. The
round is committed to the docs branch and its comment is posted on the planning
issue. A **round comment** is a trusted comment whose first line starts
`Design review: <stage> round <n>` and then `:`, so round 1 never matches round 10.
Two subcommands:

- `clear --issue OWNER/NAME#M --round ID` removes the round's scratch copy, and
  only when a trusted round comment for `ID` is on the planning issue and none of
  the matching comments says `scratch copy kept`. With no matching comment it
  refuses, exit 3, and says the round comment must be posted and confirmed first:
  the copy is the only copy of the round's findings, so nothing is deleted. A
  matching comment that says `scratch copy kept` keeps the copy until the human
  rules, also exit 3. When the round's directory is absent there is nothing to
  clear: a note on stderr, exit 0. Only the round's own directory is removed; the
  `<M>/` seal and the other rounds are never touched. Each level down to the round
  must be a real directory, not a symlink or a file, or the command refuses, exit 1.
- `orphans --issue OWNER/NAME#M --epic N --worktree PATH [--base REF]` lists the
  commits of `REF..HEAD` in the docs worktree whose subject starts `docs(epic-N)`
  that no trusted round comment names, and that were committed after the latest
  round comment. A round comment names a commit by a hex token of 7 to 40
  characters that is a prefix of the commit's full SHA, so a full or short SHA
  both count. A commit committed before the latest round comment is not flagged,
  so the spec and plan commits that come before the first round pass. Each orphan
  is one line on stdout, its SHA, its commit time and its subject, tab separated,
  and the command exits 3 with a message to stop: show the human each commit, and do
  not reconstruct the round's findings from memory. `--base` defaults to
  `origin/develop`. With no round comment on the planning issue there are no
  orphans, since no round is recorded to check a commit against; the check cannot
  see a round commit that was made before any round comment was posted.

`clear` reads the planning issue's comments through the trust layer, so only
trusted comments count, and it checks the docs repository's clone as the design
review does. `orphans` reads the same comments and the worktree's commits with
`git log -z`, so a git or comment read failure is an error, exit 1, never a
silent pass. The `epic-create` skill that calls these subcommands lives in another
repository and is not changed by this tool.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_design_round` (library: `lib/design_round.py`, `lib/git.py` `commit_records`, `lib/merge_review/state.py`) |
| Args | `clear --issue OWNER/NAME#M --round ID`, or `orphans --issue OWNER/NAME#M --epic N --worktree PATH [--base REF]` |
| Preconditions | `clear` runs in a clone of the docs repository (`<owner>/.github`); `orphans` runs where the planning issue's trusted comments can be read, with a worktree whose `REF..HEAD` holds the epic's commits |
| Failure mode | `vrg-design-round: <reason>` on stderr; for `orphans`, the orphan lines on stdout before the stop message |
| Exit codes | 0 success (or nothing to clear, or no orphan), 1 a refusal or error, 2 bad arguments, 3 the check found a problem: the copy was kept, or an orphan was found |
| Status | Active |

### vrg-epic-audit

On a forge clone (`origin` on the forge), `--epic` lists the epic's members
from its dependency links, as the same JSON with `containers` 1 and no proxy,
chain or release-group reads; the drift audit still reads GitHub.

Report epic/task drift and invariant violations for an org, as Markdown on
stdout. It is read-only by default. **Drift** is a task still open although
a merged PR that links it landed within the last `--window-days` days (a
body's one linkage line, or every `Closes` line of a body with several, so
each issue of a batch PR is checked; a queue item, an operational task and
an ops issue under the operations epic never are), and
an open finite epic whose children are all closed (a standing or
[proxy epic](../standards/github-issues.md#proxy-epics) never is). The **invariant** checks
are the [compliance invariants](../standards/github-issues.md#compliance-invariants):
epics outside `.github`, stray `.github` issues, a closed epic with an open
child, orphans, retired kind labels, body-only `Parent:` links, and a
misplaced archive (one with a parent, one without its `archive` label, or one
labelled `archive` whose title is not a stamped archive title). It also
lists open epics with operational tasks still pending (an operational task is
runnable or blocked by the `Blocked-by:` lines of its body and its native
GitHub blocked-by relationships, a blocker in another repo or org included;
a native list that cannot be read in full fails the audit, never reads as
runnable. The `Blocked-by:` lines count only
from a body the trust layer trusts; a task whose body is untrusted or cannot
be read in full is **stopped**, not the audit: its epic's line ends
`stopped: <K> (see stderr)`, a count only, each stop is named on stderr,
metadata only, and the run exits 1; under GitHub Actions a stop on untrusted
content is counted, never named), and closed
operational tasks with no `Outcome: SUCCESS` in a trusted comment (its author
and every editor trusted, judged by the trust layer); any other comment is
reported on stderr, metadata only, and never counts as the outcome.

**Trusted content.** With or without `--close`, the audit acts only on
content the trust layer trusts, judged with the Vergil configuration it loads
once (the scheduled sweep reads the copy delivered to its job):

- a merged PR's linkage lines count only from a PR body whose author and
  every editor hold the human or agents role, so a body an outsider edited
  after the merge links nothing; the search's copy of the body only picks the
  candidates, and each is read again through the layer;
- a child's close counts toward an epic's drift only when its actor is
  trusted, and a child is open for the closed-epic-with-open-child check only
  when it was not reopened by an untrusted actor;
- a body-only `Parent:` line counts only from a trusted body, and a proxy's
  `Primary:` line and its primary's close the same way.

Untrusted content a check merely skips is reported on stderr, metadata only,
and the run carries on. An untrusted close or reopen the audit would act on,
an untrusted proxy body, or a read the layer cannot complete **stops that
item alone**: the item is left out, every other item and pass still runs,
each stop is named on stderr at the end (metadata only; under GitHub Actions
a stop on untrusted content is counted, and only read failures are named),
and the run exits 1. An org with no `[orgs.<org>]` stanza in the
configuration is not a Vergil org: the audit says so on stderr and exits 0
without sweeping it.

**Release groups.** The audit also checks the live release groups of every open
development epic and every open proxy epic of the org's home; a closed epic is
never checked. It prints a `Release groups` section, one line per finding, when
there is any: a `split` (the closed members of a group were closed by different
merged PRs, both named), a `closed unmerged` member (no merged PR closes it), a
`rule` break by an open member (the group rules, the dependency-path rule above
all, read from the current `Blocked-by:` lines), an `edited` record or comment
skipped for an outsider's edit, and an `unreadable` log or group (a read that
cannot be completed, or a conflict). A group that still has an open member and
whose closing PR merged with the others is drift for the drift-close pass, not a
finding. A closed member that shipped is never reported as a rule break. The
audit repairs nothing, and any finding makes the run exit 1, with or without
`--close`.

The security-records preview is the exception to the carry-on rule for
skipped content: a `security` issue whose body is untrusted is reported on
stderr (metadata only) and on the preview's `- untrusted:` line, each
advisory tracking it is left unchanged, and the report exits 1 after the
rest of it has run (vergil-tooling#4990). `--close` never runs the
preview.

A **Proxy link drift** section lists each open proxy epic in the home whose
`Primary:` line is broken or whose primary carries no matching trusted
`Proxy:` comment. It is report-only, and runs with `--close` too, in the
closed report's report-only section.

An **Ad-hoc tasks that look misplaced** section lists each open task under a
live ad-hoc epic whose title starts `Logbook:` (it belongs under the hoshin
epic), or whose body names an `epic`-labelled issue in another org (it belongs
under that org's proxy), each with its reason. A cross-org issue the body
names that cannot be read (deleted, or in an org the App cannot reach) is
listed as a reason of its own. A task drops out of the report once
a comment the trust layer trusts carries the line `Standalone-confirmed`, alone
on its line, recording the human's ruling that it is standalone. The report
never refuses, moves, closes or labels anything, does not change the exit
status, and, like the proxy link drift section, runs with `--close` too.

An **Epic documents** section checks the
[Documents section](../standards/github-issues.md#the-documents-section) of
every epic in the home, open and closed, apart from the standing, proxy and
`[archived]` epics and the
[continuations](../standards/github-issues.md#chained-epics) of a chained
epic. Each epic needs the section, well formed, with its three
entries. On a closed epic, no entry may read `pending` and every link must
name a file on its repo's default branch (a link to a directory, another
branch, another org or a missing repo is reported too). An open epic's links
are not checked. The findings are report-only: they do not change the exit
status, and `vrg-epic-docs` settles them. The check runs only without
`--close`, so the scheduled sweep does not report it. The audit lists the
home's epics once, under the home owner's App token, for this check and the
closed-epic-with-open-child check.

A **Chain drift** section lists each epic of the home whose
[chain](../standards/github-issues.md#chained-epics) is not whole, naming its
containers: a container that breaks a chain rule (with the rule), a container
holding two continuations, a closed epic with an open continuation, an
orphaned continuation (open, and not reached from the head its `Continues:`
line names), and a last container holding 100
sub-issues and no continuation. A **Chain notes** section names each
continuation closed by hand in an open chain, which is not drift: its items
are still read, and nothing is linked into it. Both are report-only and do
not change the exit status. An issue linked in a continuation reads as under
the chain's head in every check, so a continuation is never reported as an
epic missing its Documents section, a closed epic with an open child, or a
proxy.

The report previews, without
writing, the proxies whose primary has closed (the ones `--close` would close
and the ones it would leave open), the ad-hoc and queue-epic drains that
`--close` would run, and the
security-records pass of `vrg-security-record sync` (`--close` does not run
it).

The org comes from the current repo's `origin` remote (`--org` applies to
`--untrusted` only), and the home audited is that org's `.github`.

Every read and write runs under the audited org's token, wherever the
command is run from.

`--epic REF` is a separate read-only mode: it prints one epic's children as
JSON (`{"epic": <slug>, "containers": <n>, "children": [{repo, number,
title, state, open_blockers, blocked, coordinated_release, in_window}, …], "groups": [{group, rev, members,
runnable, blocked_by}, …]}`) and skips the drift audit. A
bare `#N` resolves against the current repo's epic home, and a
continuation's ref resolves to its chain's head. `containers` counts the
containers of the epic's chain, the epic included: 1 for an epic with no
continuation. A chain that breaks a chain rule exits 1, naming the epic, the
container and the rule on stderr, with no JSON; a continuation closed by hand
in an open chain is counted, and noted on stderr. `open_blockers` lists, as
`owner/repo#N` refs sorted, every issue not closed that an open child is
blocked by: its native GitHub blocked-by relationships, a blocker in another
repo or org included, and the `Blocked-by:` lines of its body, which count
only from a body the trust layer trusts. `blocked` is true iff that list is
not empty. A closed child's blockers are not read: its list is always `[]`
and `blocked` is false. A native list that cannot be read in full, or an open
child's body that the trust layer does not trust or cannot read in full,
exits 1 with the reason on stderr (metadata only) and no JSON, never reads as
unblocked. The children include the tasks of every
[proxy epic](../standards/github-issues.md#proxy-epics) the epic's trusted
`Proxy:` comments name, each with its repo, beside the epic's own. On a proxy
the JSON gains a `"primary": <slug>` key naming its primary; on any other epic
the key is absent. `groups` lists the epic's live release groups in ID order
(dissolved ones are left out; `[]` when there are none): each one's `group`
ID, its record's `rev`, its `members` as `owner/repo#N` refs, and `runnable`,
true iff every blocker of its members that lies outside the group is closed.
`blocked_by` lists those open outside blockers as sorted `owner/repo#N` refs,
empty exactly when `runnable` is true; a blocker between two members never
counts. A group that cannot be read exits 1 with the reason on stderr and no
JSON. `--epic` also checks the links: on a primary, every proxy
it names must exist, be a proxy and carry a `Primary:` line naming it; on a
proxy, its primary must carry the matching `Proxy:` comment. A link that
disagrees, cannot be parsed or cannot be read exits 1, with the problems on
stderr and no JSON, so the retrospective gate stops on it.

Each child also carries `coordinated_release` and `in_window`
(epic vergil-project/.github#1818, spec §5.4). `coordinated_release` is the ref
the child's `Coordinated release:` line names, or `null` when it has none.
`in_window` is true while a coordinated release task owns a repo of the child's
group. A child whose line is untrusted, unreadable or malformed fails the
listing with exit 1 and no JSON, and an ownership ref that is held but unreadable
fails it the same way. A failed read is never reported as `null`.

`--untrusted --since ISO [--org ORG]` is the **outsider report**, another
separate read-only mode, which `hoshin start` runs. Across the repos of every
org listed in the Vergil configuration (an `[orgs.<org>]` stanza), or of
`--org` alone, it lists what untrusted accounts did at or after `--since`:
issues and PRs they opened, their comments, reviews and inline review
comments, their edits to trusted bodies, comments, reviews and inline review
comments (every edit, not only the latest), their renames of
trusted items, and their closes and reopens. Edits, renames and closes come
first, under **Possible tampering**, then the rest, each newest first, one
line per item:

```text
- <time> <kind> <owner>/<repo>#<n> by <login> (<cause>) <url>
```

The cause is the trust layer's: `untrusted`, `deleted`, or `wrong-type` (a
login that matches a role on an account of the wrong type, so it looks
trusted but is not). Each line carries metadata and a link only, never the
untrusted text. Every trust decision is the trust layer's. The items read
are the org's issues and PRs that GitHub's search finds updated since
`--since`, issues and PRs searched separately; each one's comments, reviews
and close events are then read in full, a few GraphQL calls per item. `--since` is an
ISO 8601 date (midnight UTC) or a time with a zone. A read failure, or a
window in which one search would match more than the 1,000 results GitHub
returns, exits 1 with nothing on stdout: narrow `--since`. Under GitHub
Actions it prints counts by kind only. It writes nothing on GitHub, and each
org is read under its own App token.

`--close` applies the fixes, in order:

1. Close the drifted tasks and rolled-up epics. Then close each open proxy
   epic in the home whose primary has closed and which has no open task; a
   proxy that still has an open task is reported and left open, never closed
   silently. Each close carries an explanatory comment, and each epic closes
   with its whole [chain](../standards/github-issues.md#chained-epics), head
   first. An epic closed while a child is still open is reported for a human
   and never reopened.
2. Heal the chain drift of the home's epics (see
   [The chain heals](../standards/github-issues.md#the-chain-heals)): a full
   last container with no continuation, two continuations under one
   container, a closed epic's open continuations, and each orphaned
   continuation of an open epic, adopted and then rolled up again. Each heal
   is listed under **Chains healed**; drift it cannot heal is listed under
   **Needs a human**, named on stderr, and the run exits 1 at the end. Each
   open development or proxy epic with a continuation is listed under
   **Chained epics**, every run, as a prompt to consider splitting it.
3. Drain the closed children of the ad-hoc, intake, planning, deferred, hoshin
   and operations epics into per-quarter archives, and close past archives (see
   [Ad-hoc epic archiving](../standards/github-issues.md#ad-hoc-epic-archiving)).
4. Run the [orphan pass](../standards/github-issues.md#the-orphan-pass-auto-heal):
   nativize body-only `Parent:` links, strip the retired kind labels, and
   attach every orphan to its home's intake epic (never one an outsider
   opened, which is reported). Every link goes into the epic's chain by first
   fit, so a full intake epic rolls over rather than stopping the pass; an
   intake queue holding 95 open items or more once the pass is done prints
   `intake queue <head> holds <n> open items; run epic-review intake`, a
   report line, not a failure. An item whose epic refuses it (a `Parent:`
   line naming a closed epic, a home whose only intake epic is closed, or
   GitHub's nesting limit) is named on stderr with that epic and left
   unlinked; the pass goes on and the run exits 1 at the end.

`--close` makes no security-advisory call: it neither syncs advisory states
nor checks advisory/issue pairs. That is `vrg-security-record sync`, run by
the human or the user agent (see
[Security Records](../guides/security-records.md#managing-a-record-through-its-issue)).

`--close` is allowed only as the verified automation identity (the scheduled
`ops-epic-sweep` workflow runs as it), or as a human outside GitHub Actions
with no agent indicated. An agent is refused, and so is a human under GitHub
Actions, which is why a workflow job passes the gate only as the verified
automation identity. Other invariant violations stay report-only.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_epic_audit` (checks and passes: `lib/epic_audit.py`; security pass: `lib/security_records.py`; outsider report: `lib/outsider_report.py`) |
| Args | `--window-days N` (positive; default 30), `--epic REF`, `--close`, `--untrusted --since ISO [--org ORG]` |
| Preconditions | Run inside a repo in the target org; GitHub App credentials for that org; the Vergil configuration (under GitHub Actions, the delivered copy), with or without `--close`. `--close` needs either the verified automation identity (`VRG_AUTOMATION_APP` set to the org's automation App, with its token) or a human identity outside GitHub Actions with no agent indicated. The read-only report's security-records preview needs Repository security advisories: Read; `--close` needs no advisories access. `--untrusted` runs anywhere: it needs the Vergil configuration and App credentials for each listed org it reads |
| Failure mode | `--close` is refused before any network work beyond the identity check, for an agent and for a human under GitHub Actions; an empty `VRG_AUTOMATION_APP`, or a token that fails verification or contradicts an agent signal, exits 1 with the identity error on stderr, never a refusal or a traceback (verification makes a network call when `VRG_AUTOMATION_APP` is set); an org that cannot be detected, an org with no `.github` home, or a configuration that is missing or invalid exits 1, and an org with no stanza in it is reported and exits 0 unswept. An item stopped on untrusted content or a read failure leaves every other item and pass whole and exits 1 at the end, its stops on stderr, with or without `--close`. A full intake epic never stops the orphan pass: it rolls over into a continuation. An item the orphan pass cannot link because its epic is closed or at GitHub's nesting limit is named on stderr, the pass goes on, and the run exits 1. With `--close`, chain drift the sweep cannot heal is named on stderr, every other pass still runs, and the run exits 1. A failed security-records preview exits 1 after the rest of the report. A proxy whose `Primary:` link cannot be parsed or read is named on stderr and in the report, every other pass still runs, and the run then exits 1, with or without `--close`. Without `--close`, an operational task stopped on an untrusted or unreadable body leaves the rest of the report whole and exits 1 after it, its stops on stderr. With `--epic`, a ref that is not an epic, proxy link drift, a native blocked-by list that cannot be read in full, or an open child's body that is untrusted or unreadable exits 1. With `--untrusted`, an `--org` with no stanza, a configuration that is missing or invalid, a read failure, or a search past GitHub's 1,000-result cap exits 1 with nothing on stdout |
| Exit codes | 0 success (the read-only report exits 0 even when it finds drift), 1 refused, an identity error on `--close` (an empty `VRG_AUTOMATION_APP`, a failed verification, or contradictory signals; printed as `vrg-epic-audit: <message>`), a pass failed, an untrusted `security` issue body found by the security-records preview, or error, 2 bad arguments |
| Status | Active |

### vrg-repo-status

Show every worktree git knows about in the current repo, grouped by
kind, so nothing with code on disk goes unseen (issue #3386), then the
open PRs on `origin` that no worktree shows (issue #4581), then the
release lock, then the repo's ownership, then what the integration branch
holds that `main` does not. Read-only — it never fetches into the clone or writes a ref (the
release lock is read through a scratch repository), cleanup stays
`vrg-finalize-pr`'s job, and
finalize and sweep still act only on development worktrees. Local
branches with no worktree are not shown. The sections, in order:

1. **Main checkout** — always shown. Its STATUS is `ok`, or `PROBLEM:`
   followed by each issue found: not on the integration branch, dirty,
   or mid-rebase. The integration branch comes from the
   `branching-model` in `vergil.toml` (every current model integrates on
   `develop`); without a `vergil.toml` it defaults to `develop` and a
   note says so. A malformed `vergil.toml` is an error (exit 1).
2. **Development** — issue-branch worktrees under `.worktrees/`: a
   `feature/`, `bugfix/`, `hotfix/` or `chore/` branch carrying an issue
   number (`<type>/<N>-<slug>`), including the `chore/<N>-dep-update-*`
   fix branch `vrg-update-deps` asks for. An issue prefix without an
   issue number, or an unknown prefix, goes to Other / unknown.
   A mid-rebase worktree is placed by the branch recovered from the
   paused rebase or its `issue-<N>-<slug>` directory name.
3. **Release and dependency machinery** — `release/*`, `release/post-*`
   and `deps/update-*` worktrees. These are meant to be single-run, so
   each row shows age, PR state and dirty state and a leftover stands out.
4. **Other / unknown** — any other branch, a detached HEAD, or a
   worktree outside `.worktrees/` (shown by its full path).
5. **Open PRs on origin with no local worktree** — every open PR whose
   head branch no linked worktree holds, described below. Always shown.
6. **Release lock** — whether a release holds `develop`'s release lock,
   described below. Always shown.
7. **Ownership** — whether an epic's coordinated release owns the repo,
   described below. Always shown.
8. **Pending release** — every change on the integration branch that is
   not yet on `main`, described below. Shown only in a repo that
   publishes.

Empty worktree sections are omitted; the summary line counts every
worktree section, including the empty ones. A branch that was deleted on its remote is
still listed, with `(branch gone)` after its name. That check queries
each remote once; if it fails, a note gives the reason.

The worktree sections share one table. PR state is queried from GitHub
per worktree, and only a same-repo PR with a trusted author counts: a
fork PR on the branch name is reported on stderr, metadata only. A failed
lookup, or several open PRs on one branch, shows as `unknown` with the
reason rather than being silently downgraded. The development summary counts fall
into disjoint buckets — **active**, **needs-attention**, **stalled
(no-pr)**, and **cruft (removable)**. A finished-but-stuck worktree
(merged/closed but not removable: dirty, or a reused branch name whose
merged verdict was withheld, issue #1719) is counted under
**needs-attention** with an actionable note, never miscounted as active
behind a "0 cruft" message (issue #2347). A merged release or deps
worktree shows as `merged` in its own section but is not counted as
`vrg-finalize-pr` cruft.

LAST COMMIT is the age of the worktree's HEAD commit. In the worktree
sections, a worktree whose branch has no commits beyond the target branch
(AHEAD 0) shows `-` there instead: its HEAD is still the commit it was
cut from, whose age says nothing about the work on it (issue #3828).
LAST MODIFIED is still shown. A detached worktree whose branch cannot be
recovered also shows AHEAD 0, because there is no branch to count, and
keeps its LAST COMMIT.

```text
Main checkout (integration branch: develop)
CHECKOUT               BRANCH   DIRTY  LAST COMMIT  STATUS
mq-gateway-replay-lab  develop  -      23d ago      ok

Development
WORKTREE                      BRANCH                          PR  STATE  WORKFLOW  AHEAD  DIRTY  LAST COMMIT  LAST MODIFIED
issue-315-deps-security-bump  feature/315-deps-security-bump  -   no-pr  ready     1      -      1h ago       1h ago

Other / unknown
WORKTREE         BRANCH      PR  STATE     WORKFLOW  AHEAD  DIRTY  LAST COMMIT  LAST MODIFIED
tmp-wheel-build  (detached)  -   detached  -         0      -      82d ago      82d ago
  note: tmp-wheel-build (detached): detached HEAD — no branch checked out; check out a branch to resume work

3 worktrees: main checkout (ok), 1 development, 0 release and dependency machinery, 1 other / unknown.
Development: 0 active, 0 needs-attention, 1 stalled (no-pr), 0 cruft (removable). 1 PR prepared.
```

**Open PRs on origin with no local worktree.** The section follows the
worktree sections. Many PRs never touch the local checkout: those that
automation jobs open (lifecycle, repo-config sync, dependency updates) and
those prepared on another machine, such as a cloud VM. They are read from
GitHub in one query per 100 open PRs. A PR is left out when a linked
worktree already shows it: its PR number is in a worktree row, or its
head branch is a linked worktree's branch. A PR from a fork is never
matched by branch name, since a fork's branch can share a local name; its
BRANCH shows as `<owner>:<branch>`. A VM that shares the file system
already shows its PRs through its worktrees.

```text
Open PRs on origin with no local worktree
PR    BRANCH                    BASE     TYPE       AUTHOR                     CI       OPENED  TITLE
#935  lifecycle/rust-add-1.100  develop  lifecycle  vergil-project-automation  success  6h ago  feat(versions): add rust 1.100
#936  lifecycle/rust-drop-1.98  develop  lifecycle  vergil-project-automation  pending  6h ago  feat(versions): drop rust 1.98 (EOL 2026-10-01)
2 open PRs with no local worktree: 0 automation PRs, 2 lifecycle PRs, 0 dependency updates, 0 release PRs, 0 other PRs.
```

- **Rows** come in PR-number order. TYPE is as in Pending release
  below. AUTHOR is the PR author's
  login (`ghost` for a deleted account). CI is the head commit's
  combined check state (`success`, `failure`, `pending`, `error`,
  `expected`), or `none` when it has no checks. OPENED is the PR's age.
  A draft's TITLE starts with `[draft]`; a TITLE over 72 characters is
  cut, ending in `…`.
- **The summary line** counts the rows: automation PRs, lifecycle PRs,
  dependency updates, release PRs and other PRs, every bucket listed.
- **None left** prints `None: <n> open PRs on origin, each with a local
  worktree.`, or `None: origin has no open PRs.`, in place of the table.
- **A lookup that fails or is incomplete** (an API error, a missing
  token, a non-GitHub `origin`, a list that changed between pages, a
  truncated label list) is an error, never "no open PRs" and never a
  partial list: the section prints its heading and
  `ERROR: open PRs: <reason>` alone. The rest of the output still
  prints, then the command exits 1. The reason never carries URL
  credentials.

**Release lock.** The section follows the open-PR section. It is the
text form of [`vrg-release-lock status`](#vrg-release-lock), read the
same way: `no release lock held`, or one line per field of the lock
`refs/vergil/release-lock` holds on `origin` (its holder, version,
tracking issue, stage, health, start, heartbeat and age, and worktree),
then whether it is stale and why, and the PRs it holds unarmed. A
release, a reclaim or a break can be watched here as it happens.

```text
Release lock
release lock: held
holder: human on mac.local
version: 2.1.400
tracking issue: vergil-project/vergil-tooling#5300
stage: cut
health: running
started: 2026-11-27T11:00:00Z
heartbeat: 2026-11-27T11:59:00Z (60s ago)
worktree: /Users/me/dev/vergil-tooling/.worktrees/release-2.1.400
stale: no (running with a fresh heartbeat)
held PRs: #5310, #5312
```

A read that fails (the lock ref, the tracking issue, the PR listing), or
an `origin` that is not on github.com, is an error, never "no release
lock held": the section prints its heading and
`ERROR: release lock: <reason>` alone. The rest of the output still
prints, then the command exits 1.

**Ownership.** The section follows the Release lock section. It reads the
repo's ownership ref (`refs/vergil/repo-owner`) on `origin`: the record an
epic's coordinated release takes to hold the repo (epic
vergil-project/.github#1818). An unowned repo prints `<repo>: unowned`. An
owned one prints its epic, task, group, run, when it was taken, and whether it
is stale and why. The read is through the ref alone, with no clone.

```text
Ownership
vergil-project/vergil-tooling: owned by vergil-project/.github#1818 for vergil-project/vergil-tooling#5361 (group vergil-project/vergil-tooling), run human on mac.local, taken 2026-11-27T11:00:00Z (3600s ago), stale: no (task and epic open)
```

A ref that cannot be read, a held ownership whose record cannot be read, or
one whose task's or epic's state cannot be read, is an error: the section
prints its `ERROR: ownership: <reason>` line (after the row, where there is
one) and the command exits 1 after the rest of the output.

**Pending release.** The section follows the Release lock section and
comes before the summary lines. It is shown only when `vergil.toml` sets
`[publish].release = true`; with the flag false or absent, nothing is
printed for it, and without a `vergil.toml` a note says it was skipped.
In a publishing repo it is always shown, even when nothing is pending.
It lists every change on the integration branch that is not on `main`,
read from the remote without fetching: the current refs and tags, the
first-parent commits from the GitHub compare API, and each commit's
merged PR into the integration branch, by commit SHA (so a batch PR
rebase-merged as several commits is one row).

```text
Pending release (develop → main): latest release v2.1.303, main moved 4h ago; rolling tag v2.1 → v2.1.303
PR     BRANCH                      TYPE     MERGED  TITLE
#4251  release/post-2.1.303        release  4h ago  chore(release): back-merge 2.1.303 and bump to 2.1.304
#4258  deps/update-2.1.304         deps     4h ago  chore(deps): dependency update for 2.1.304
#4252  feature/4249-refuse-ubuntu  feat     1h ago  feat(validate): refuse ubuntu-latest runner labels
3 changes pending release: 1 dependency update, 1 release back-merge, 0 automation PRs, 0 lifecycle PRs, 1 other PR.
```

- **Release line.** It follows the section heading on the same line,
  after a colon. The latest release is the highest `vX.Y.Z` tag on
  the remote (`no release yet` without one), with how long ago `main`
  last moved. The rolling tag is the highest `vX.Y` tag, shown with the
  `vX.Y.Z` tag on the same commit, or its short SHA when that commit has
  none, or `no rolling tag`. A rolling tag behind the latest release is
  shown as `(lags vX.Y.Z)`: information, not a problem, since it can be
  held back deliberately. Rolling major `vX` tags and `develop-v*` tags
  are ignored.
- **Rows** come in merge order, oldest first. TYPE is the PR title's
  conventional-commit type (`-` when it has none), except that a
  language lifecycle PR (a `lifecycle/*` head branch, a language
  version added or dropped) shows `lifecycle`, a
  release back-merge (a `release/post-*` head branch) shows `release`,
  an automation PR (an `automation/*` head branch, such as
  `automation/repo-config-sync/<run-id>`) shows `automation`, and a
  dependency update (a `deps/update-*` head branch or a
  `dependency-update` label) shows `deps`. The head branch decides
  before the label, so an automation or lifecycle PR is never counted
  as a dependency update or a development PR. MERGED is the PR's
  merge time. A TITLE over 72 characters is cut, ending in `…`.
- **A commit with no PR** shows `PROBLEM` in the PR column and `-` for
  BRANCH and TYPE, with its commit date and subject, and a
  `PROBLEM: <sha> reached develop without a PR` note after the table.
- **A PR the trust layer does not accept** (a fork's, or one whose
  author holds no role in `vrg-trusted-authors`) never classifies its
  row: its title, head branch and labels are not read. It shows its
  number, `-` for BRANCH, `untrusted` for TYPE, its merge time and its
  commit's subject, and a `PROBLEM: #<n> is not a same-repo PR with a
  trusted author; its title, branch and labels are not read` note after
  the table. The skipped PR is reported on stderr, metadata only (counts
  by cause under GitHub Actions).
- **Nothing pending** prints `Nothing pending release: develop and main
  are level.` in place of the table.
- **The summary line** counts the changes: dependency updates, release
  back-merges, automation PRs, lifecycle PRs and other PRs, every bucket
  listed, plus
  `<n> PROBLEM: commits with no PR` and `<n> PROBLEM: not a same-repo
  PR with a trusted author`, each only when there are some.
- **A lookup that fails or is incomplete** (an API error, a missing
  branch, a truncated answer, the trusted authors failing to load, or a
  PR whose author or head repository cannot be read) is an error, never
  a partial list: the
  section prints its heading, with no release line, and
  `ERROR: pending release: <reason>`
  alone. The rest of the output still prints, then the command exits 1.
  The reason never carries URL credentials.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_repo_status` (open PRs: `lib/open_prs.py`; release lock: `lib/release_lock/status.py`; ownership: `lib/repo_owner/status.py`; pending release: `lib/pending_release.py`) |
| Args | `--target-branch` (default: develop) — the branch AHEAD is measured against |
| Preconditions | Git repo; `gh` CLI on PATH for PR state; for the open-PR, Release lock, Ownership and Pending release sections, a github.com `origin` and GitHub credentials |
| Failure mode | None for classification — a failed PR lookup is reported as an `unknown` row and a failed branch-gone check as a note, never a crash. A malformed `vergil.toml` exits 1 with the reason. A failed or incomplete open-PR, release-lock, ownership or pending-release lookup prints `ERROR:` in its section and exits 1 after the rest of the output |
| Exit codes | 0 success, 1 malformed `vergil.toml`, or an open-PR, release-lock, ownership or pending-release lookup error |
| Status | Active |

### vrg-whoami

Print the resolved Vergil identity role, from the authoritative resolver
in `lib/identity_mode.py`. Ask `vrg-whoami`; never infer identity from
`VRG_IDENTITY_MODE` alone. That variable is only the first of five
fallback signals (environment variable, mode file, App key, App ID, then
the `human` default), and an unset value means "fall through", not
"human". See [Account setup](../guides/account-setup.md).

The `automation` role is checked before those signals, and only when
`VRG_AUTOMATION_APP` is set. That variable names the org automation App,
and the token must then verify as that App's installation token (GraphQL
`viewer` login `<slug>[bot]`). A different login, a failed lookup, an empty
variable, or an agent signal alongside it is an error. No
`VRG_IDENTITY_MODE` value or mode file selects `automation`. Without the
variable, resolution is unchanged and makes no network request.

- `vrg-whoami` / `--mode`: the role as one token (`human`, `user`,
  `audit` or `automation`), for scripting, for example
  `export VRG_IDENTITY_MODE="$(vrg-whoami --mode)"`.
- `--platform`: the platform as one token (`physical-host`, `local-vm` or
  `cloud-vm`), a second axis independent of the role, resolved from
  empirical signals in `lib/platform_env.py`. It fails closed: an
  unconfirmed VM resolves to `cloud-vm`, never `physical-host`.
- `--explain`: the role, the signal it resolved from and every signal's
  state, then the platform and its signals. It warns on stderr when the
  identity signals disagree, and when the platform and the identity
  correlate poorly (expected: host with human, VM with an agent).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_whoami` |
| Args | `--mode`, `--platform`, `--explain` (mutually exclusive) |
| Preconditions | None (with `VRG_AUTOMATION_APP` set, a GitHub token) |
| Failure mode | Disagreement is a warning on stderr, never an error; a failed automation verification exits 1 with the reason |
| Exit codes | 0 success, 1 automation verification failed |
| Status | Active |

### vrg-hook-guard

The Claude Code `PreToolUse` hook that blocks raw `git` and `gh` in agent
sessions and points the agent at `vrg-git` and `vrg-gh`. It reads the hook
JSON on stdin and prints a deny decision when a command invokes `git` or
`gh` at command position. Quoted spans are stripped before matching, and
the quoted argument of `bash -c` / `sh -c` is checked too. It is a no-op
outside a repo with a `vergil.toml`.

In an agent identity it also refuses the raw `vrg-gh` reads of issue and
PR content and names [`vrg-issue-read`](#vrg-issue-read), the trusted read
command, in their place: `--comments` on an `issue` or `pr` command, a
`--json` that selects `body`, `comments`, `reviews`, `latestReviews` or
`closingIssuesReferences`, an `issue view` or `pr view` with no `--json`,
an `api` path with a `comments` or `reviews` segment, and an issue or PR
list or search whose query matches text. A list or search made only of
qualifiers that requests no content field, and other metadata reads such
as `issue view --json labels,parent,state`, stay allowed. This blocklist
guards against accidents; it is not a security boundary. Human mode is
unchanged. See
[Raw content reads](hooks/pre-commit.md#raw-content-reads).

Two layers call it: each repo's `.claude/settings.json` wires
`.claude/hooks/guard.sh`, a shim that runs `vrg-hook-guard` when
vergil-tooling is installed and otherwise falls back to a `jq`-based hard
deny; and the vergil-claude-plugin provides the same guard through its
own hooks. See [Claude Code Hook Guard](hooks/pre-commit.md).

Inside a managed repository it fails closed: a call whose hook input it cannot
parse or check is refused (see
[Malformed input fails closed](hooks/pre-commit.md#malformed-input-fails-closed)).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_hook_guard` |
| Args | None (hook JSON on stdin) |
| Preconditions | Run by Claude Code as a `PreToolUse` hook |
| Failure mode | A deny decision as JSON on stdout for raw `git`/`gh`, and, in an agent identity, for a raw `vrg-gh` content read; in a managed repository, malformed input is refused with a message on stderr; anything else allows the command |
| Exit codes | 0 allow or deny decision, 2 malformed input refused (fails closed) |
| Status | Active |

### vrg-ensure-label

Ensure GitHub labels exist. Three modes: single-label (create/update
one label), sync (provision all labels from the canonical registry,
and delete the registry's `delete` list and the retired `triage`,
`idea` and `research` labels where present), and project
(discover repos via a GitHub Project and sync each). The
registry is `src/vergil_tooling/data/labels.json`; the labels it
defines are listed in
[GitHub Issue Standards](../standards/github-issues.md#labels).

In single-label mode, `vrg-ensure-label --repo <owner>/<repo> --label
<name>` with neither `--color` nor `--description` creates or updates
that one label from its registry definition, and touches no other
label. A name not in the registry fails, naming it, and creates
nothing. Passing `--color` or `--description` creates the label from
the flags given instead, without reading the registry.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_ensure_label` |
| Args | `--repo`, `--label`, `--color`, `--description`, `--sync`, `--owner`, `--project` |
| Preconditions | `gh` CLI on PATH |
| Failure mode | argparse validation for incompatible flag combinations; an unregistered `--label` with neither `--color` nor `--description` is refused on stderr; subprocess error from `gh` |
| Exit codes | 0 success, 1 unregistered label or no App installation for the owner, 2 invalid flag combination |
| Status | Active |

### vrg-github-repo-config

Audit a managed repo against the canonical Vergil configuration. In
`update` mode it also reconciles the GitHub half and proposes the
managed-file fixes as one sync PR, watched until it merges; `apply`, which
reconciles only the GitHub half, is deprecated. Combines managed-file
checks, run in a fresh shallow clone of the repo's `develop` (`vergil.toml`,
`CLAUDE.md`, `.claude/settings.json`, hook-guard
shim, workflow pins, `.gitignore` managed fence, canonical
`dependabot.yml`, `ops.yml` wiring)
with GitHub-API checks (repo settings, rulesets, required-check set).
`update` runs nightly, as the org automation App, from each repo's
`ops.yml` via the reusable `ops-github-config.yml` workflow; drift it
cannot fix turns the run red. `update` refuses the agent identity modes.
See the [GitHub Config Audit reference](config-audit.md).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_github_repo_config` |
| Args | `audit` \| `diff` \| `update` \| `apply` (deprecated); `--repo OWNER/REPO`, `--config PATH`; `--in-tree-templates` (`audit` only, vergil-tooling only) |
| Preconditions | Local checks clone the repo's `develop` over HTTPS (git's credential helper must reach it); GitHub checks require `gh` credentials; `update` needs the `human` or `automation` identity mode, and a human `update` needs `gh` logged in so its login can be read |
| Failure mode | `DiffItem` list on drift; clean diagnostic on unreachable GitHub state |
| Exit codes | 0 compliant (for `diff`: whether or not it finds drift; for `update`: converged and in sync, or the sync PR opened this run merged or is held for a running release), 1 non-compliant (drift; for `update`, drift it could not fix), 2 could not complete, including a setting not checked (for `update`, also an agent identity, a human login unreadable, or a sync PR that did not merge) |
| Status | Active |

### vrg-agent-audit

The daily audit of agent merges
([epic vergil-project/.github#1384](https://github.com/vergil-project/.github/issues/1384),
spec §4.8). It checks every merge into `develop` and `main` since the
audit's markers, the `vergil/agent-audit/develop` and
`vergil/agent-audit/main` branches. For every PR, whoever merged it or
turned auto-merge on must be the human, or the user agent or the
automation App on its own PR or on any same-repo PR whose branch has a
trusted author, the PRs the one PR path accepts (into `main`, the human
only), and its provenance must be clean. Turning auto-merge on or off,
and on such a PR its merge, are not involvement. A PR is agent-involved
when an agent authored it, acted on it, or pushed, created or
force-pushed its head branch (on a same-repo PR, read from the
repository activity). For an agent-involved
PR merged into `develop`,
its change must be covered by a merge-review record or an approved
merge-review exemption. It then moves each
marker to where its audit reached; a read failure stops there, so the next
run checks the rest again. A missing marker is a finding, never
re-created. A repo that is never released has no `main`: a branch the
repo has neither of nor its marker is skipped, by the audit and by
`--init`, each printing `<repo>: no <branch> branch; not audited`, and is
not a finding. An absent branch whose marker is set is refused by
`--init` and is a `missing-branch` finding, so deleting a branch never
escapes the audit; a repo with no `develop` is always both.

For every PR merged into `develop`, agent-involved or not, the audit also
checks the design sources. Each change to an epic's design (its `spec.md`
or `plan.md` under `epics/<N>-<slug>/`, or a new directory for an epic that
already has one) is an `unapproved-design-change` finding when the epic was
open at the merge time and no design-source approval on the epic issue
matches the change. An Evolution-only plan change passes. The audit judges
the range the design guard judges: from the merge base of the branch tip
before the landing and the PR's head (`refs/pull/<n>/head`), to that head,
never the landing commit's own diff. A read failure is a `read-failure`
finding. Approvals are given with [vrg-design-approval](#vrg-design-approval).

It then runs the release lock's backstop
([epic vergil-project/.github#1664](https://github.com/vergil-project/.github/issues/1664),
spec §5.9) on the repo as it stands. An open PR into `develop` that the
one PR path accepts, with auto-merge off while no release lock is held,
is an `invariant-breach`; while a lock is held the audit is quiet on it.
A lock free at the first read is read again once the PRs are listed, so
a release that takes the lock in between raises no breach. Every open draft PR into `develop` is a `draft-pr`, a stale lock a
`stale-lock` and a lock that cannot be read or parsed an
`unreadable-lock`, naming its read error; the audit never deletes it. The repo's
own ownership (epic vergil-project/.github#1818) is checked the same way and
report-only: a `stale-ownership` when its epic or task is closed (only a human
breaks it, with `vrg-repo-owner break --repo <owner>/<repo> --reason "<why>"`;
the audit never does) and an `unreadable-ownership` naming its read error. These read the
ownership ref and the issues its record names, with no `status` and no clone,
so the audit runs in CI, and it never takes, gives up or breaks an ownership. An
open PR the path does not accept (a fork's or an outsider's) is reported
on an `outsider-pr:` line of its own, never a finding, and does not
change the exit status. The output ends with
`<repo> backstop: <n> finding(s); <m> outsider PR(s)`. The backstop is
report-only: it never arms a PR. An accepted PR left unarmed with no lock
held is an `invariant-breach` that names the command a human runs to re-arm
it by hand (`cd <main clone> && vrg-finalize-pr <PR URL>`). The audit is a
security-signal job: it files no issue and posts nothing.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_agent_audit` |
| Args | `--repo OWNER/REPO` (required); `--init` creates each missing marker at its branch's tip and audits nothing (repo init and the one-time go-live only) |
| Preconditions | Run in a full-history clone whose `origin` is the repo; the trusted-authors configuration, naming one human; a token that can move the markers (the admin role or the org automation App); not in a clone whose `origin` is on the local forge, where both forms refuse by name before any GitHub call (the audit reads GitHub, which has no forge path yet) |
| Failure mode | One finding per line on stdout; one `vrg-agent-audit:` diagnostic on stderr when it cannot start |
| Exit codes | 0 clean, 1 any finding or read failure, 2 usage error |
| Status | Active |

### vrg-dependabot-audit

Fail on any open Dependabot alert, at any severity: the gate for the
fleet's report-only Dependabot posture. Every repo gets counts by
severity and the Security-tab link only, never per-alert detail. See the
[Dependabot Alert Audit reference](dependabot-audit.md).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_dependabot_audit` |
| Args | `--repo OWNER/REPO` (required) |
| Preconditions | A token with "Dependabot alerts: Read" on the repo; alerts enabled on the repo |
| Failure mode | One `vrg-dependabot-audit:` diagnostic on stderr when the alerts cannot be read |
| Exit codes | 0 no open alerts, 1 at least one open alert, 2 could not check |
| Status | Active |

### vrg-github-repo-init

Interactive (or `--non-interactive`) wizard that bootstraps a new
managed repository: creates and clones the repo, generates
`vergil.toml`, scaffolds config files (`CLAUDE.md`, hook-guard shim,
the managed `.gitignore` fence, the canonical report-only
`.github/dependabot.yml`), scaffolds the language skeleton
(born-green — see below), generates
CI/CD/epic-rollup/`ops.yml` workflows, the docs site, branch structure,
GitHub config, the agent audit markers, and Pages. The scaffolded `base + <language>`
`.gitignore` fence, canonical `dependabot.yml` and staggered-cron
`ops.yml` make a new repo pass the config audit's checks for those
files from day one.

For a TypeScript repo, the config-files step also writes the language's
managed files (`tsconfig.vergil.json`, `eslint.vergil.config.mjs`,
`.prettierrc.json`) and a minimal `package.json` holding only `name`
(the repo name), `version` (the `VERSION` it writes) and
`"private": true`, so the new repo passes the `package.json` version
cross-check from its first commit. It never overwrites an existing
`package.json`, which is the repo's, not a managed file (see
[A new repository's `package.json`](../standards/development/typescript/overview.md#a-new-repositorys-packagejson)).

The vergil series a new repo uses comes from the installed
vergil-tooling: `[dependencies].vergil` defaults to its `vX.Y`, and the
generated workflows pin the vergil-actions reusable workflows to that
series. A new repo therefore starts on the series that created it.

**Born-green language skeleton.** A dedicated scaffolding step (step 5,
`lib/lang_scaffold.py`) renders the language's packaged skeleton
templates (`src/vergil_tooling/data/skeletons/<lang>/`) into the fresh
checkout, stamping only files that are missing so it never clobbers
existing content. For a language that resolves a committed lockfile
(cpp), it then runs that language's lock command
(`conan lock create . -s build_type=Debug`) and one full `vrg-validate`
inside the dev container, so the new repo is *born green* — it passes
validation from its first commit. The container is a fail-fast
precondition for a lock-resolving language: if no runtime is available
the step refuses **before writing anything**, so such a repo is born
green or not born at all, never half-created. The step writes no commit
of its own; its host-rendered skeleton and container-resolved lock ride
into the next step's commit. Because the container warmup for cpp
requires a `conan.lock` and one does not yet exist during this window,
the warmup deliberately **skips** until the scaffold's
`conan lock create` produces the lock — the skeleton resolves in an
unwarmed-but-usable container, and the warmup runs normally on every
later build once the lock is committed
([epic vergil-project/.github#342](https://github.com/vergil-project/.github/issues/342)).

**Integration tests are refused.** `[ci].integration-tests = true` would
make the CI-gates rulesets require `test / integration / <version>`,
which no vergil-actions CI job produces yet
([#2721](https://github.com/vergil-project/vergil-tooling/issues/2721)),
so the repo could never merge a PR. The wizard refuses the setting as
early as it can name it: `--integration-tests` fails at argument
parsing, before step 1 creates the repository, and a "yes" to the
prompt (or an adopted `vergil.toml` that sets it) stops the run in
step 3, before `vergil.toml` is written and before step 8 makes the
first push. A resumed run whose committed `vergil.toml` sets it stops
before the remaining steps. The config loader still accepts the key,
so other tools keep working in a repo that sets it.
`--no-integration-tests` turns off an adopted repo's setting.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_github_repo_init` |
| Args | `org/name` positional; `--adopt`, `--non-interactive`, `--target-dir`, and per-field overrides (`--language`, `--repository-type`, …) |
| Preconditions | `gh` and `git` on PATH; run from the org-layout parent (or pass `--target-dir`) |
| Failure mode | Loud refusal on a foreign-repo CWD, an occupied clone path, missing required non-interactive values, or `[ci].integration-tests = true` |
| Exit codes | 0 success, 1 error, 2 a refused argument (including `--integration-tests`) |
| Status | Active |

### vrg-container-run

Run arbitrary commands inside a dev container. Auto-detects the
project language to select the Docker image; falls back to
`dev-base:latest`. Uses `execvp` to replace the process.
Local-settings guard: on the host, before any container starts, it refuses an
agent (warns a human) while a loadable `.claude/settings.local.json` is not
absent or `{}` (epic vergil-project/.github#558).
The container mounts and runs in the root of the repo `git` resolves from the
current directory, not the current directory itself. When the two differ (a
subdirectory, or a copied tree with no `.git` of its own inside another repo),
it prints a warning on stderr naming both paths and carries on (issue #4594).
Every launch bind-mounts the per-user `~/.cache/vergil/trivy` directory
(under `$XDG_CACHE_HOME` when set), creating it if missing, where
`vrg-validate`'s trivy stage caches the vulnerability database (see
[Container Config](container-config.md#variables-vrg-container-run-always-sets)).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_container_run` |
| Args | `[--prefix <dev\|prod>] [--] <command> [args...]` (manual parsing, `--` separator; `--prefix` defaults to the repo's `[container].prefix`, else `prod`) |
| Preconditions | Git repo, `GH_TOKEN` set, Docker daemon running |
| Failure mode | Explicit error message for missing `GH_TOKEN`; `assert_docker_available()` exits with message for Docker; `git.repo_root()` raises on non-git directory; in a cpp repo, an unreadable or malformed ConanCenter audit token source exits 1 naming the file (see [Container Config](container-config.md#variables-vrg-container-run-always-sets)) |
| Exit codes | 0 (help), 1 error; command exit code after `execvp` |
| Status | Active |

### vrg-container-docs

Preview or build MkDocs documentation inside a dev container.
Supports `serve` (live-reload) and `build` subcommands. The image is the
`dev` or `prod` base image: `--prefix` picks it, else the repo's
`[container].prefix` applies, else `prod` (see
[Container Config](container-config.md#prefix)). For Python
repos, wraps with `uv sync --group docs` and sets
`UV_PYTHON_PREFERENCE=only-system`, so uv uses the docs image's own Python
(as CI does) whatever the repo's `python-preference`, and fails loudly if
that Python does not satisfy `requires-python`. Always sets
`NO_MKDOCS_2_WARNING=1` in the container, so local builds suppress the
mkdocs-material MkDocs 2.0 warning banner the same way CI does.

Before mkdocs runs, it stages the docs sources on the host the same way
CI's docs job does (`actions/shared/docs/stage` in vergil-actions), so a
local strict build passes or fails where CI's does:

1. `vrg-docs-stage` copies `CHANGELOG.md` to `<config dir>/docs/changelog.md`
   and `releases/*.md` to `<config dir>/docs/releases/`, and writes the
   release index. A repo with no `CHANGELOG.md` yet (before its first
   release) gets a placeholder `<config dir>/docs/changelog.md` in its
   place, a heading and a line saying there are no releases yet, so the
   nav's Changelog entry still builds under `mkdocs build --strict`.
   In the hub of an org that has one (the `docs` repo of vergil-project,
   for example), it also writes `<config dir>/docs/repositories.md`,
   the Repositories page: one row per repo of the org, linking each repo's
   docs site or, where it has none, its GitHub page. The org's list of
   repos is `vergil_tooling.lib.doc_sites`, so the page is as current as
   the vergil-tooling release that staged it. Any other repo, or a `docs`
   repo of an org with no entry in that list, gets no page (a notice
   names the unlisted org).
2. `vrg-docs-patch-nav` patches the release versions into the nav of a
   copy of the config, `mkdocs.staged.yml`, written next to `mkdocs.yml`.
   The tracked `mkdocs.yml` is never modified. mkdocs runs with
   `-f <config dir>/mkdocs.staged.yml`.
3. On a member site of an org with a hub, both steps also stage the header
   link to the hub. `vrg-docs-stage` writes the overrides directory
   `<config dir>/overrides.staged/`, and `vrg-docs-patch-nav` points the
   staged config at it and adds the hub's URL and label under `extra`. A site
   that overrides its own header gets no link; the navigation check reports it.

The repo's owner and name come from the checkout's `origin` remote on
github.com, so the local gate fails when there is none rather than
guessing the org. CI's `vrg-docs-stage` gets them from `--repo`.

Staging needs authenticated `gh` (or an App token in agent sessions)
whenever the repo has release notes, because each release page links to
its CI-evidence bundle. Without auth the command fails; it never skips
staging.

Staging must not dirty the working tree, so every generated path has to
be gitignored. The managed base gitignore covers the default layout
(`docs/site/docs/changelog.md`, `docs/site/docs/releases/`,
`docs/site/docs/repositories.md`, `mkdocs.staged.yml`, `docs/site/overrides.staged/`). A repo
that is not a hub never writes `repositories.md`, so its gitignore need not list it.
If a generated path is not ignored, including a
staged copy that the repo has committed, the command refuses before
writing anything and lists the paths. To fix it, stop tracking any
committed copies (`vrg-git rm --cached <path>`). The managed
`.gitignore` fence itself is fixed on `develop`, not in your checkout:
[`vrg-github-repo-config update`](config-audit.md#the-update-command),
run by the human or by the nightly ops job, corrects it through a sync
PR. Once that PR has merged, bring your branch up to date with
`develop`.

`serve` stages once, at startup. Edits to the docs pages reload as usual,
but edits to `mkdocs.yml`, `CHANGELOG.md` or `releases/` take effect only
after a restart.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_container_docs` |
| Args | `[--prefix <dev\|prod>] <serve\|build> [mkdocs args...]` (manual parsing; `--prefix` defaults to the repo's `[container].prefix`, else `prod`) |
| Preconditions | Git repo, Docker daemon, mkdocs config at `MKDOCS_CONFIG` (default `docs/site/mkdocs.yml`), generated docs paths gitignored, `gh` auth when the repo has release notes |
| Failure mode | Usage message on missing/unknown subcommand; explicit error for a missing config, un-ignored generated paths, or a staging failure (including missing `gh` auth) |
| Exit codes | 0 (help), 1 error; command exit code after `execvp` |
| Status | Active |

### vrg-container-build-command

Print a repo's declared `[container].build-command`, for CI
consumption. The CI test jobs call `--script` to obtain the exact
provisioning command to run per job — the same command the local cache
build bakes into the per-branch image — so the two paths run one
declaration. Prints nothing when the repo declares no `build-command`.
See [Container Config Reference → `build-command`](container-config.md#build-command).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_container_build_command` |
| Args | `--script` (the step CI runs: the command after `export DEBIAN_FRONTEND=noninteractive TZ=Etc/UTC`), `--repo-root` (default: CWD) |
| Preconditions | A readable `vergil.toml` at the repo root (absent/empty key prints nothing) |
| Failure mode | argparse error on unknown flags; no failure for an unset key |
| Exit codes | 0 always |
| Status | Active |

### vrg-container-system-packages

Print a repo's declared `[container].system-packages`, for CI
consumption. Default mode prints the package names one per line;
`--install-script` prints the exact apt install snippet — the single
speller shared with the local cache build — which the CI test jobs run.
See [Container Config Reference → `system-packages`](container-config.md#system-packages).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_container_system_packages` |
| Args | `--install-script` (apt snippet instead of the name list), `--repo-root` (default: CWD) |
| Preconditions | A readable `vergil.toml` at the repo root (absent/empty key prints nothing) |
| Failure mode | argparse error on unknown flags; no failure for an unset key |
| Exit codes | 0 always |
| Status | Active |

### vrg-container-prefix

Print the container image prefix (`dev` or `prod`) this repo resolves to,
on one line, for CI consumption. The order is `--prefix` when given; else the
repo's `[container].prefix` in `vergil.toml`; else `prod`. See
[Container Config → `prefix`](container-config.md#prefix). It runs from any
directory in the repo.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_container_prefix` |
| Args | `--prefix {dev,prod}` (override, optional), `-h`/`--help` |
| Preconditions | Inside a git repo (any directory in it) |
| Failure mode | argparse error on an invalid `--prefix` value; an invalid `[container].prefix` in `vergil.toml` prints `error:` naming the value on stderr |
| Exit codes | 0 with the prefix printed; 1 for an invalid configured value; 2 for an invalid `--prefix` value |
| Status | Active |

### vrg-container-cache

Manage the per-branch cached container image (base image plus
vergil-tooling, `system-packages`, and the `build-command` artifact) that
`vrg-container-run` builds over. Subcommands: `build` (build/refresh the
cached image for the current branch), `clean` (remove it), `status` (show
cache state and the expected tag), `clean-all` (remove every cached image
Vergil built, in either format; a dry run unless `--apply`), and `prune`
(remove the cached images of finished branches).

A cached image is named
`<base image>:<base tag>--<branch>--<repository>.<hash>`, for example
`ghcr.io/vergil-project/prod-base:latest--develop--vergil-tooling.2fb5421a`.
The branch is sanitized (`/` becomes `-`). The repository is the directory
name of the repository's clone, the same from each of its worktrees. The hash
is the cache key: the cache-sensitive files, the base image's digest, the
build environment and the vergil-tooling release the image installs. Naming
the repository gives each repository its own cached image, so two
repositories on the same base image and branch no longer replace each
other's. `build`, `clean`, `status` and `vrg-container-run` only ever find
or remove the current repository's image, and so does `vrg-finalize-pr` when
it cleans a branch's images (issue #4162).

#### How the cache tracks vergil-tooling releases

The base images carry no vergil-tooling: the cache build installs the
release that `vergil.toml`'s `[dependencies].vergil` pin names (or
`VRG_DOCKER_INSTALL_TAG`, when set). A line pin such as `v2.1` floats with
its rolling tag, so every `build`, `status` and `vrg-container-run` resolves
it to the release that tag names before it looks at the cache. It resolves
the line once, with one `git ls-remote` of the vergil-tooling repository,
reading the tag `v2.1` itself, peeled to its commit, and taking the one
`vX.Y.Z` tag on that commit and its SHA; it never simply takes the newest
`vX.Y.Z`, and it reads no package index. A line whose rolling tag is
missing, or whose commit carries no `vX.Y.Z` tag, is an error.
That release, such as `v2.1.320`, and its SHA are both part of the cache
key, the build installs exactly that commit, constrained by the commit's own
`uv.lock`, and the image records the release. So when `promote` moves the
line to a release, or `vrg-promote` demotes it to an older one, the next
run rebuilds each branch's cache with it, and `status`
reports the old cache `stale`, naming the release it holds and the one the
pin installs now (issue #4550).

An exact pin (`v2.1.320`) is its own release and needs no lookup: its cache
key is the tag alone, which tag protection keeps immutable, and the build
resolves its SHA. So an exact pin finds its cached image with no network
call. A dev ref (`develop`, a branch) is installed from git and is not
resolved: a cache built from a dev ref is not rebuilt when that ref moves.

A line pin is resolved on every run, never cached, like the base image pull
and the version window. When it cannot be resolved (offline, or GitHub
cannot be reached), or the line has no release tag, `build`, `status` and
`vrg-container-run` fail with the cause and exit 1. They never fall back to
the release the cached image holds. To work without the network, pin an
exact release with `VRG_DOCKER_INSTALL_TAG`: its cache needs one build with
the network, and is then found offline. An image built under the line pin
is not reused, since the line pin's key also holds the commit. The error
names the release this branch's cached image holds, so you can pin it once
the network is back.
`VRG_ALLOW_STALE_BASE`, which lets a run use the local base image when its
pull fails, does not cover this lookup.

Images from earlier vergil-tooling releases are named
`<base image>:<base tag>--<branch>--<hash>`, with no repository. No command
uses them any more: each repository builds a new image the first time it
runs, and the old ones are left for `prune` to remove (see below).
`clean-all` removes both kinds, and no other image: a foreign image is never
a candidate, whatever its tag. It is a **dry run by default**: it lists the
cached images and removes nothing; `clean-all --apply` removes them.

`prune` covers every cached per-branch image in the local image store,
whichever repo built it. It is a **dry run by default**: it prints the repo
set and a keep or remove verdict, with the reason, for each image, and
removes nothing until re-run with `--apply` (issue #3481). An image in the
old format, with no repository, is removed whatever its branch, unless a
container uses it. For the rest, the tag names the repository only by its
directory name and the branch only in sanitized form, so the rule leans
toward keeping. An image is kept when:

- its branch is protected (`develop`, `main`, `release`);
- a container, running or stopped, uses it;
- its branch matches a live branch in **any** repo of the repo set. A
  branch is live when it is a local branch (which covers every worktree)
  or exists on the repo's `origin`.

Only an image that matches none of these is removed. A protected-branch
image whose repository is the directory name of no repo in the repo set is
**unplaced**: its repository may be gone, or may live outside the roots,
and the tag cannot tell which. Prune always keeps it and, unless a
container uses it, lists it after the verdicts with the
`<runtime> rmi <ref>` command to remove it by hand once you know its
repository is gone (issue #5000). To place a repository that lives
elsewhere, re-run with its directory **added** to the current roots, as
the list's hint spells out: `--root` replaces the roots, so naming that
directory alone would shrink the repo set and let `--apply` remove other
repos' live images. Origin is read with
`git ls-remote`, so a branch deleted on GitHub (or on the forge, for a forge origin) counts as gone. When a
repo's origin cannot be read (a network error, or an origin repo that no
longer exists), that repo's local `refs/remotes/origin/*` stand in, with a
warning naming the repo; stale tracking refs can only keep extra images,
never remove live ones. Any other failure to read the repo set, the images,
the containers or a repo's branches stops the run before anything is
removed. A failed image removal is reported with the runtime's error, the
remaining removals still run, and the command exits 1.

The repo set comes from `--root DIR` (repeatable; a projects directory, a
directory of repos, or a single repo, searched down to `<org>/<repo>`),
which replaces the platform default: `/vergil/projects` on a cloud VM, and
on a Lima VM the projects mount, found two levels above the current repo's
main worktree and accepted only if it is a mount point. The physical host
has no default, so `--root` is required there. A root that does not exist,
or roots that hold no repositories, are an error.

`vrg-finalize-pr` runs the same sweep (in effect `prune --apply` against
the platform's default repo set) after removing the merged branch's own
cached images. It runs on agent VMs and is skipped on the physical Mac
host, which has no default repo set; there finalize prints the
`vrg-container-cache prune --root DIR` command to run by hand. A failed
sweep or removal is a finalize warning, never a failure (issue #3566).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_container_cache` |
| Args | `build` \| `clean` \| `status` \| `clean-all [--apply]` \| `prune [--apply] [--root DIR]...` |
| Preconditions | A container runtime (`nerdctl` or `docker`) on PATH for every subcommand; a git repo for `build`/`clean`/`status`; for `prune`, a repo set (`--root DIR` on the physical host) |
| Failure mode | Runtime-unavailable error; propagates the runtime's build failures; every failed image removal is reported with the runtime's error while the rest still run. `prune` refuses, before removing anything, a missing or empty repo set, or images, containers or branches it cannot read |
| Exit codes | 0 success (including a `prune` or `clean-all` dry run); 1 no subcommand, no runtime, a failed removal, a `clean-all` listing that fails, or a `prune` refusal; non-zero on build failure |
| Status | Active |

### vrg-scorecard

Run OpenSSF Scorecard inside a dev container with a GitHub App token
injected as `GH_TOKEN`. Every argument except `--prefix` is passed through
to `scorecard`.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_scorecard` |
| Args | `--prefix {dev,prod}` (default: the repo's `[container].prefix`, else `prod`), then `scorecard` arguments |
| Preconditions | Git repo; a container runtime; GitHub App credentials |
| Failure mode | Error on stderr for a bad `--prefix` or missing credentials |
| Exit codes | 1 on those errors; otherwise `scorecard`'s exit code |
| Status | Active |

### vrg-vm

Create, start, stop, update, rebuild and enter the identity agent VMs,
Lima on the Mac or off-platform (cloud). Subcommands: `create`, `start`,
`stop`, `restart`, `update`, `grow-disk`, `destroy`, `destroy-volume`,
`rebuild`, `list`, `volumes`, `session` (launch a Claude session in the
VM, with exactly two verbs: `--label` creates a named session and `--resume`
attaches to an existing one by its exact name) and `cp` (copy files between
the host and a VM). `vrg-vm restart` stops the VM, then runs the same start pipeline as
`vrg-vm start`, with the same arguments, stage summary and exit status.
`vrg-vm grow-disk`
grows a Lima VM's disk in place to its configured size and refuses a
shrink (see [VM Spec](vm-spec.md#growing-a-lima-disk-in-place)).
`vrg-vm update` reinstalls
vergil-tooling, copies the host's `~/.claude` config in and refreshes and
verifies the plugins in a running VM in place; `--all` updates every
configured identity's boxes, and one box's failure does not stop the rest.
`vrg-vm` is a human tool: it runs the VMs the agents work inside, so every
subcommand refuses an agent identity before doing anything (`--help` still
works). VMs install vergil-tooling with uv, one resolved release commit
constrained by its `uv.lock`, and `vrg-vm update` removes any vergil
package an older VM still carries;
`vrg-vm update --tag <ref>` with a non-release ref installs a dev copy
instead and flags it with a `DEV tooling` banner, and a plain
`vrg-vm update` returns the VM to its release. See
[VM Spec](vm-spec.md#vergil-tooling-inside-the-vm).

`create`, `rebuild` and `update` take `--from-forge <ref>`: the VM's vergil-tooling
dev install is that ref of the forge's vergil-tooling, run inside the guest with the
guest's forge token and origin file, and `create` and `rebuild` also read vergil-vm's
Lima template (and, for an off-platform box, its module archive) from the forge's API
at the same ref, with the human's forge credential. Without it the source is GitHub at
the release tag. On `update` it replaces `--tag`, is refused with `--all`, and an
off-platform box cannot take it, since a box cannot reach the forge. See
[From the forge](../getting-started.md#from-the-forge).

For an identity that works on the local forge, `vrg-vm` also gives its Lima
VMs the shared `user-v2` network, the services host's hosts lines, and the
forge token, git credential helper and `fj` credential, set by
`forge_token_path` and `forge_username`; an identity without them has any
earlier forge access removed. Every Lima VM, forge account or not, forwards
only its repository's `port_forwards` and never the forge's port. Every Lima
VM must be rebuilt once after the release that added this, and after a later
change of `FORGE_PORT`. See
[Account Setup](../guides/account-setup.md#the-local-forge-forge_token_path-and-forge_username)
and [The forge token](../guides/credential-management.md#the-forge-token).

`vrg-vm list` is human-only and the VM holds no `identities.toml`, so an agent
inside a VM has no way to tell which VM is the audit identity's.

`vrg-vm list --sessions` lists the named Claude sessions across the identity
VMs, one row per name: the name's newest session (a live one first, then the
most recently active), its `STATE` (`active` is a session open now), its
idle age, the first 8 characters of its session ID, and `(+<k> earlier)` when
`k` older sessions share the name. A legend under the table explains `active`.
There is no recency window, so a name idle for months is still listed.
`--all` lists every session on its own row, ungrouped; `--active` and `--idle`
filter by state before grouping.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_vm` |
| Args | Global `--identity` (default: the configured default identity), `--config` (path to `identities.toml`); then a subcommand with its own flags (`vrg-vm <subcommand> --help`) |
| Preconditions | Run by the human (any agent identity is refused, exit 1); host with Lima (local VMs) or the off-platform backend configured; `identities.toml`; a valid host `~/.claude/settings.json` for `start`, `rebuild`, `session`, `update` and an off-platform `create` |
| Failure mode | Error on stderr; an agent identity is refused before any work; a missing or invalid host `~/.claude/settings.json` is refused, naming the file, before any VM is touched; `update --all` attempts every box and reports each failure |
| Exit codes | 0 success, non-zero on failure |
| Status | Active |

### vrg-vm-resolve-session

The in-VM half of `vrg-vm session`. It runs inside the identity VM, reads
the VM-local session roster and transcripts, resolves the `--label` or
`--resume` name for a workspace path to one session, and execs Claude Code.
Vergil never renames a session or writes into its transcript. With no verb it
lists the workspace's sessions one row per name (the newest, its idle age, the
first 8 characters of its ID, and `(+<k> earlier)`), with a `*` legend for a
session open now. With `--list-json` it prints every named session's state for
`vrg-vm list --sessions`. Not run by hand.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_vm_resolve_session` |
| Args | `--path`, `--resume-name`, `--label`, `--instance`, `--list-json`, then extra arguments |
| Preconditions | Inside an identity VM with vergil-tooling installed |
| Failure mode | Error on stderr |
| Exit codes | 1 on error; otherwise it execs Claude Code |
| Status | Active |

### vrg-host

Observe and manage the Vergil-critical macOS host dependencies (`uv`,
`gh`, `git`, `bash`, `gcloud`, Lima, Docker Desktop, OpenTofu,
vergil-tooling, Claude Code, macOS, the Xcode Command Line Tools) declared in
the packaged, tooling-owned manifest
`src/vergil_tooling/data/host_dependencies.toml` (never
repo-overridable). `status` (the default) reports installed-vs-latest
drift, auxiliary-check health and pins; `status --fix` first runs the
remediations of unsatisfied checks. `upgrade` upgrades only `auto`
dependencies and holds actively pinned ones unless `--force`. `pin` /
`unpin` record holds in the user's `~/.config/vergil/host-pins.toml`
under the epic #155 pin-as-tech-debt doctrine. `plugins` refreshes the
host's Claude Code plugins from `~/.claude/settings.json` and verifies that
each declared marketplace is registered at its declared repo and ref (the
same refresh `vrg-vm update` runs in each VM); it refuses an agent identity.
Runs unprivileged and refuses `sudo`/`doas`/`su`/`pkexec`. See the
[vrg-host reference](dev/host.md).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_host` |
| Args | `status [--fix]` (default); `upgrade <dep>…` or `upgrade --all`, each with optional `--force`; `pin <dep> --constraint --inducing-release --reason [--tracking-issue] [--deterministic]`; `unpin <dep>`; `plugins` |
| Preconditions | macOS host with each dependency installed by its documented method (Homebrew for the `brew-formula` and `brew-cask` entries, including `uv`); `plugins` also needs the `claude` CLI and a valid `~/.claude/settings.json` |
| Failure mode | Per-dependency `probe-error` rows (never fatal to the report); loud error on an unreadable manifest or pins file; refused pins and upgrades print the reason; `plugins` names each failed step and each marketplace that is not at its declared repo and ref, and a missing, unreadable or invalid `~/.claude/settings.json` is a failure |
| Exit codes | `status`: 0 OK, 1 warnings, 2 errors; `upgrade`: 0 done, 1 a named dependency refused, 2 failure; `pin`/`unpin`: 0 success, 1 refused; `plugins`: 0 refreshed and verified, 1 refused (agent identity), 2 failure |
| Status | Active |

### vrg-tooling-install

Install a vergil-tooling release on this host with uv, locked to that
release's `uv.lock`. It takes an exact release `vX.Y.Z` or a line `vX.Y`. A
line is first resolved, with one `git ls-remote`, through its rolling tag
`vX.Y` to the one `vX.Y.Z` tag on the commit that tag names (the resolver
the dev-container cache and `vrg-vm` use), and that exact release is what it
installs and reports. In a temporary directory it shallow-fetches the tag over
git, reads the commit the tag names, exports that commit's `uv.lock` as
constraints (refusing an empty export or one naming a non-registry package),
and runs `uv tool install --force --no-config --python 3.15 --managed-python`
of that commit under them, with `UV_PYTHON`, `UV_PYTHON_PREFERENCE` and
`UV_NO_MANAGED_PYTHON` cleared. vergil-tooling's release runs it on the Mac
through its `[publish].install`; any other host runs it to upgrade. A
fresh host, or one whose installed copy fails, installs by hand (see
[Getting Started](../getting-started.md)).

It also takes any other git ref of vergil-tooling, for a hand install of a
specific commit: a branch such as `develop` (to work around a tooling bug),
another tag, or a full 40-character commit SHA. A branch or tag is resolved
with one `git ls-remote` among the vergil-tooling remote's branches and tags
only (a name that is both is refused: name `refs/heads/<name>` or
`refs/tags/<name>`), and a SHA names itself, once a fetch of the commit
history of the remote's branches and tags shows one of them reaches it (any
other SHA is refused). The commit it resolves to is
fetched by its SHA and installed the same way, locked to that commit's own
`uv.lock`, and reported with the ref as given. The argument is a ref name
only: anything starting with `-`, a URL, a refspec or anything else git's
ref-name rules refuse is rejected before any network call, and the remote is
always vergil-tooling's. A ref that does not resolve fails at the
resolution. The workflows and scripts that call it keep passing release
tags, so the next normal install replaces a hand install.

With `--from-forge` the ref is resolved and fetched from the forge's
vergil-tooling (`<forge origin>vergil-project/vergil-tooling.git`, the origin in
`~/.config/vergil/services-forge-origin`) instead of GitHub, and installed the
same way. The success line names the source: `... from GitHub` by default, `... from the
forge` with `--from-forge`. Every git and uv command runs with the machine's forge credential: on
the Mac nothing is added, so the human's own git credential helper answers; in
an agent VM the guest token (`~/.config/vergil/forge-token`) is passed as an
`http.<origin>.extraHeader` in the command's environment. A missing guest token
is an error naming its path, never a fallback to the Mac's credential. See
[From the forge](../getting-started.md#from-the-forge).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_tooling_install` |
| Args | `ref`: `vX.Y` (a release line), `vX.Y.Z` (an exact release tag), or any other branch, tag or full commit SHA of vergil-tooling; `--from-forge` reads it from the forge |
| Preconditions | `git` and `uv` on PATH; network access to github.com (or, with `--from-forge`, to the forge) |
| Failure mode | Names the failed step (ref check, resolution, fetch, checkout, lock export, constraints check or install) and its error output on stderr; the temporary directory is removed either way |
| Exit codes | 0 installed; 1 a step failed, the ref did not resolve, or the argument is not a ref name; 2 usage error |
| Status | Active |

### vrg-generate-commands

Generate MQSC command methods for all language ports (Python,
Go, Rust) from `mapping-data.json`. Updates target files
between `BEGIN/END GENERATED MQSC METHODS` markers.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_generate_commands` |
| Args | `--language` (required), `--mapping-data` (required), `--target`, `--mapping-pages-dir`, `--check` |
| Preconditions | `mapping-data.json` file exists at the given path |
| Failure mode | Explicit error for missing mapping data file |
| Exit codes | 0 success, 1 error or `--check` mismatch |
| Status | Active |

## Container tools

Container tools run inside dev containers launched by `vrg-container-run`.
They assume language toolchain dependencies (ruff, ty, shellcheck,
markdownlint, yamllint) are available on PATH.

### vrg-validate

The unified validation driver. It reads `[project].primary-language`
from `vergil.toml` and runs the stages in order: common checks, the
language's install, lint, typecheck, build, test and audit commands
(build only for a language that turns it on: Rust, TypeScript and Python), the
semgrep scan of PR CI's `security / semgrep` gate, the Trivy
vulnerability scan of its `security / trivy` gate, the strict mkdocs
build of its `docs / docs` gate and the [docs navigation
check](#vrg-docs-nav-check) of the site that build produced (a notice and
a pass when there is no `docs/site/mkdocs.yml`), and last the repository's custom validator (`scripts/bin/validate-custom` or
`vrg-validate-custom` on `PATH`) when it has one. `--check` runs one
stage. `--check custom` runs the install stage (when the language has
one) and then the custom stage; with no custom validator it prints one
"no custom validator" line and exits 0, and a validator that is present
but not an executable regular file fails. `--check build` for a
language with no build check prints one "nothing to run" line and exits
0. A `--check` of a language stage in a repo with no language declared
also exits 0, with a line naming the repo root it resolved, since PR CI
runs `--check lint` and `--check typecheck` in such repos too.
PR CI runs each stage through
the `vergil-actions` reusable workflows, the custom stage as
`quality / custom`. See the [Validation Matrix](../guides/validation-matrix.md)
for every check and where it runs. Every pipeline run, pass or fail,
writes `.vergil/vrg-validate-last.json`: the commit at the start, the exit
code, whether the run was full (no `--check`) and the tree clean at the
start, and each stage's status. A stage skipped because the repository
is not bootstrapped yet also carries a `skip` object: the reason
`not-bootstrapped`, the language and the missing manifests. A run that
skips no stage records none. `vrg-merge-review-request` reads it; a
release from before `skip` existed refuses a record that carries one.

`--markdown FILE...` is the ad-hoc markdown lint: it runs no stage and
writes no run record, and markdownlints only the given files exactly as
the common stage would, against the bundled config. A file the common
stage does not lint (outside its scope, including the repo's
`[markdownlint].paths` extras, under a `[markdownlint].ignore` path, or
gitignored) is named and skipped, so the result never disagrees with the
gate. Once the release carrying `[markdownlint].paths` is published, a
file under a listed path is linted here too. `--fix` lets markdownlint fix what it can. A bare
`markdownlint <file>` uses markdownlint's defaults instead, line length
included, so it flags lines the gate passes.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_validate` |
| Args | `--check {common,lint,typecheck,build,test,audit,semgrep,trivy,docs,custom}`, `--all-versions` (Python only; alone or with `--check test`), `--markdown [--fix] FILE...` (alone) |
| Preconditions | Inside a dev container (run it as `vrg-container-run -- vrg-validate`) |
| Failure mode | Runs every stage after install and reports all failures in one run; install fails fast |
| Exit codes | 0 all passed, 1 a stage failed or the config is invalid, 2 usage error (for example `--check custom --all-versions`); with `--markdown`, 1 for a FILE that does not exist or an invalid config, 0 when every FILE is skipped, otherwise markdownlint's own exit code |
| Status | Active |

### validate_common (internal)

Not a command on `PATH`: the module `vrg-validate` runs as its common
stage. Shared validation checks for all repos: the
[repo-profile](lint/repo-profile.md) check (`vergil.toml` and the
`README.md` structure), markdownlint on published markdown
(`docs/site/**/*.md`, `docs/security/**/*.md`, `docs/specs/**/*.md`, `README.md` and `epics/**/*.md`, plus
the repo's `[markdownlint].paths` extras) using the bundled canonical config,
the docs-links guard (over the default markdown less `epics/archive/`; the
`[markdownlint].paths` extras are not in its scope, a link
to a mike-versioned Vergil docs site must carry a `latest`, `dev` or
version-number segment after the site name, and a link to a site the org
does not publish fails), shellcheck on
`scripts/` and every `*.sh` file in the repository, yamllint on `.github/`
and `docs/` YAML files, the
dependabot-limit guard (when `.github/dependabot.yml` exists, every
`updates` entry must carry `open-pull-requests-limit: 0`, so Dependabot
can never open a PR), hadolint
on `Dockerfile*`, actionlint on `.github/workflows/`, the runner-labels
guard (no workflow value may be `ubuntu-latest`; pin runners to
`ubuntu-24.04`), the secrets-inherit guard (`secrets: inherit` only to the
vergil-actions workflows that read the `automation` environment), and
ansible-lint (using the bundled canonical config) when the repo
carries Ansible content.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.validate_common` |
| Args | None |
| Preconditions | Git repo, `shellcheck` and `yamllint` on PATH |
| Failure mode | Propagates exit codes from each tool |
| Exit codes | 0 all passed, non-zero on first failure |
| Status | Active (called internally by `vrg-validate`) |

### vrg-diagram

Renders D2 diagram sources to SVG with the fleet's pinned D2 binary and its
ELK layout engine (`--layout elk`). It writes each SVG beside its `.d2`
source, as `<name>.svg`. With no `PATH`, it renders every `*.d2` the
repository has, tracked or not yet committed, that git does not ignore. It
is a thin wrapper: it checks nothing in the source. Its `task-graph`
subcommand writes a plan's Mermaid task graph from its delivery table, in
place, between the task-graph markers; it refuses a table that breaks the
format, naming the rule and the line, and leaves the plan unchanged. The
full page is [`vrg-diagram`](dev/diagram.md).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_diagram` |
| Args | `render [PATH ...]`, or `task-graph PLAN` |
| Preconditions | `render`: inside a dev container (run it as `vrg-container-run -- vrg-diagram render`). `task-graph`: none, it is text work |
| Failure mode | `render` renders every source it can and reports each failure on its own stderr line, naming the file. `task-graph` writes nothing and reports `ERROR: <PLAN>:<line>: <rule>` on a bad table |
| Exit codes | 0 success, 1 a problem (for `render`: a missing source, a source D2 cannot parse, a failed discovery, or no source to render; for `task-graph`: a table that breaks the format, or an unreadable or unwritable plan), 2 usage error |
| Status | Active |

### vrg-ci-resolve

Resolve the repo's CI versions from the published version window, with
the same resolver `vrg-validate` and the dev container use. The CI
setup step of the `vergil-actions` reusable workflows runs it to build
the version matrix and pick the primary-version container. The window
is read at the repo's `[dependencies].vergil` ref; set
`VRG_VERSION_WINDOW=<path>` to resolve against a local `window.json`.
A repo with no language resolves to `latest`. See
[Version resolution](../guides/ci-architecture.md#version-resolution).

- `--format json` (default) — one JSON object with `versions`,
  `primary-version`, `primary-container-tag`, `container-tags`,
  `container-suffixes` and `build-enabled`.
- `--format github-output` — `versions`, `primary-version`,
  `primary-container-tag` and `build-enabled` as `key=value` lines for
  `$GITHUB_OUTPUT`.
- `build-enabled` is `"true"` when the repo's language has a build
  check (`vrg-validate --check build` has a command to run), else
  `"false"`. CI reads it to decide whether to run its build job.
- `--repo-root PATH` — the directory holding `vergil.toml` (default:
  the current directory).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_ci_resolve` |
| Args | `--format {json,github-output}`, `--repo-root PATH` |
| Preconditions | `vergil.toml` in the repo root; network access to the published window, or `VRG_VERSION_WINDOW` |
| Failure mode | `vrg-ci-resolve: error:` on stderr for a missing or invalid `vergil.toml`, an unreadable or malformed window, or a resolution error (a pin outside the window, an app pin of more than one version, a C++ repo, whose window has more than one family, with no pin) |
| Exit codes | 0 success, 1 error |
| Status | Active |

### vrg-package

Build, install-test and index binary OS packages (`.deb`/`.rpm`) from
the `[package]` section of `vergil.toml` in the current directory. Run
by the `ci-package`, `cd-release` and `publish-index` reusable
workflows; `matrix` is also useful locally. See the
[package config reference](package-config.md).

- `matrix` — resolve `[package]` into build and test cells and print
  them as JSON (read-only). `--tier {full,reduced}` (default `full`),
  `--github-output` (append `enabled`/`build`/`test`/`tier` to
  `$GITHUB_OUTPUT`), `--manifest PATH` (also write the release artifact
  manifest). A repo without `[package]` reports `enabled: false`. Each
  `python` package resolves its runtime here, once, and records it as
  `runtime` on every build cell of that package and in the manifest's
  `runtimes` map. With several `[[package]]` entries, every cell id is
  qualified as `<name>--<id>`.
- `build` — build every format of one build cell: `--cell` (required),
  `--version` (required), `--out` (default `dist/packages`),
  `--staging` (default `.vergil/package-staging`, wiped first),
  `--runtime` (the cell's recorded runtime; when empty or absent, the
  build resolves the runtime itself). Prints the runtime it chose.
  Needs `nfpm` on `PATH`.
- `check-runtime` — refuse (exit 1) when any `.deb`/`.rpm` of a
  `python` package in `--artifacts DIR` does not depend on exactly the
  runtime that `--manifest PATH` records for that package. Read-only.
  See [one runtime per package](package-config.md#one-runtime-per-package).
- `check-unpublished` — refuse (exit 1) when a release at `--version`
  (required) would publish a package with the same name, full version,
  architecture and format as one an earlier stable release of `--repo`
  (default `$GITHUB_REPOSITORY`) already published. Read-only; needs
  `gh`. This is the CD backstop for the same check `vrg-release` runs in
  preflight. See
  [the re-publish check](package-config.md#the-re-publish-check).
- `install-test` — in a clean container, install one test cell's
  artifact, verify shipped systemd units, run the smoke command and
  shim checks under a sanitized environment, remove the package and
  check for residue: `--cell`, `--artifacts DIR`, `--report PATH` (all
  required).
- `index` — build the signed apt/dnf repository site: `--config`
  (`packages.toml`), `--keys DIR`, `--out DIR` (all required), `--work`
  (default `.vergil/index-work`), `--base-url`. Needs
  `PACKAGE_SIGNING_KEY` and `PACKAGE_SIGNING_PASSPHRASE`.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_package` |
| Args | Subcommand (`matrix`, `build`, `check-runtime`, `check-unpublished`, `install-test`, `index`) with the flags above |
| Preconditions | `vergil.toml` in the current directory (`index`: a `packages.toml`) |
| Failure mode | `ERROR:` diagnostic on stderr for config, package, or missing-file errors |
| Exit codes | 0 success, 1 error |
| Status | Active |

### vrg-npm-audit-gate

Give the TypeScript audit gate's verdict on an `npm audit --json` report:
drop the advisories a live entry of the repository's
`.npm-audit-exceptions` covers, list them, and fail on any other advisory
at high or critical. The TypeScript AUDIT check runs it after `npm audit`.
See
[TypeScript audit exceptions](../guides/validation-matrix.md#typescript-audit-exceptions).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_npm_audit_gate` |
| Args | `REPORT` (positional), `--npm-exit STATUS` (required: the status of the `npm audit --audit-level=high` run), `--exceptions PATH` (default `.npm-audit-exceptions`) |
| Preconditions | `REPORT` is an `npm audit --json` report (version 2); a missing exceptions file means none |
| Failure mode | Error on stderr for each advisory at high or critical with no live exception, each expired or malformed exception, an unreadable or error report, or an npm status that disagrees with the report; a warning for each exception that matches no advisory |
| Exit codes | 0 pass, 1 gate failure or error |
| Status | Active |

### vrg-npm-license-gate

Gate the licenses of every package in a TypeScript repository's
`package-lock.json`, dev dependencies included, against the TypeScript
license allowlist, honoring the live entries of the repository's
`.npm-license-exceptions`, and write the `licenses.json` evidence. The
TypeScript AUDIT check runs it after the npm audit, as
`vrg-npm-license-gate --output licenses.json`. See
[TypeScript license exceptions](../guides/validation-matrix.md#typescript-license-exceptions).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_npm_license_gate` |
| Args | `--lockfile PATH` (default `package-lock.json`), `--output PATH` (default `licenses.json`) |
| Preconditions | The lockfile is an npm v2 or v3 lockfile; `.npm-license-exceptions` is read from the lockfile's directory, and a missing one means none |
| Failure mode | Error on stderr for each package whose license is disallowed, unparseable or missing with no live exception, naming its version and license value; for each expired or malformed exception; and for a missing, unreadable or pre-v2 lockfile or an entry with no `version`, naming the file and `npm install --package-lock-only`. A warning for each exception that covers no failing package. The report is written whenever the lockfile is read, judged against no exceptions when the exceptions file is bad |
| Exit codes | 0 pass, 1 gate failure or error |
| Status | Active |

### vrg-sarif-filter

Write a copy of a SARIF file with every accepted-suppressed result
removed. The CI security composites upload the filtered copy to GitHub
code scanning, while the CI-evidence bundle keeps the unfiltered
original. See
[Suppressing a reviewed finding in source](../guides/ci-architecture.md#suppressing-a-reviewed-finding-in-source).

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_sarif_filter` |
| Args | `INPUT` `OUTPUT` (positional; may be the same path) |
| Preconditions | `INPUT` is a readable SARIF file |
| Failure mode | Error on stderr when the input cannot be read or the output cannot be written |
| Exit codes | 0 success, 1 error |
| Status | Active |

### vrg-semgrep-scan

Run a semgrep scan with rulesets resolved for the language (plus Dockerfile
and workflow rulesets on request), write SARIF, and report findings. Used by
the CI security workflow.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_semgrep_scan` |
| Args | `--language` (required), `--target-dir`, `--output`, `--extra-config`, `--exclude-rule` (repeatable), `--has-dockerfiles`, `--has-workflows` |
| Preconditions | `semgrep` on PATH |
| Failure mode | Exit 2 when semgrep itself fails, after printing semgrep's captured stdout and stderr; the error names the last non-empty stderr line (or stdout line) |
| Exit codes | 0 no findings, 1 findings, 2 scan failed |
| Status | Active |

### vrg-ecosystem-resolve

Resolve a language's package build command, publish command and credential
secret name. In CI it writes them as step outputs; otherwise it prints them.
Used by the registry-publish action.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_ecosystem_resolve` |
| Args | `language` (positional) |
| Preconditions | None |
| Failure mode | Exit 1 for an unsupported language, naming the supported ones |
| Exit codes | 0 success, 1 error |
| Status | Active |

### vrg-release-validate-inputs

Validate release workflow inputs: the language is supported,
`--registry-publish` is compatible with it, and `--container-tag` has an
image tag's shape. Used by the release validate-inputs action.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_release_validate_inputs` |
| Args | `--language`, `--container-tag`, `--registry-publish` |
| Preconditions | None |
| Failure mode | Each invalid input is reported as an error |
| Exit codes | 0 valid, 1 invalid |
| Status | Active |

### vrg-version-divergence

Compare the head branch's version with the main branch's and fail when it
was not bumped. Writes `status`, `head_version` and `main_version` outputs.
Omit the main version for a first release.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_version_divergence` |
| Args | `head_version` (positional), `main_version` (positional, optional) |
| Preconditions | None |
| Failure mode | Exit 1 when the versions are equal, 2 when the head version is empty |
| Exit codes | 0 bumped, 1 not bumped, 2 empty head version |
| Status | Active |

### vrg-forge-issue

Read and write issues on the local Forgejo forge (epic
vergil-project/.github#2172): `read <owner>/<repo>#<N> [--json]` prints the
body and comments, each under its author with `original author: <name>`
whenever a migration recorded one (content attributed to the migration account
`migrator` is migrated history of unknown authorship, never fleet-authored);
`create --repo … --title … --body-file … [--label …]… [--epic <ref>]
[--blocked-by <ref>]…`; `comment`; `label add|remove`; `close`; `reopen`;
`edit <ref> --body-file <file|->`, which replaces the body; `list --repo …
[--state open|closed|all] [--label …]… [--search …] [--kind issues|pulls]
[--json]`, one line per item (`<owner/repo#N>`, state, title) or one JSON list;
`ensure-label --repo … [--color …] [--description …] <name>…`, which prints
`created <name>` or `exists <name>` for each name; and `dep add|remove|list`.
`list` reads every page; `--label` keeps the items that carry every label
named, and `--search` matches the title or the body case-insensitively. Its
`--json` objects carry the `migrated` flag `read` does. Links are Forgejo
issue dependencies: `--epic` makes the epic depend on the new issue
(membership) and `--blocked-by` makes the new issue depend on its blocker
(ordering). The forge refuses a close while a
blocker is open, and the command exits 1 naming the blockers. The credential is
the machine's own: in an agent VM the agent's injected
`~/.config/vergil/forge-token`, on the host the human's
`~/.config/vergil/forge-human-token` (mode 0600). A missing token is an error
naming its path; a guest never falls back to the host's credential.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_forge_issue` |
| Args | `read`, `create`, `comment`, `label`, `close`, `reopen`, `edit`, `list`, `ensure-label`, `dep` subcommands |
| Preconditions | The forge origin file (`~/.config/vergil/services-forge-origin`) and a forge token for this machine |
| Failure mode | The forge's error (status, method and path) or a credential error on stderr |
| Exit codes | 0 success, 1 error |
| Status | Active |

### vrg-forge-pr

Open and follow pull requests on the local Forgejo forge (epic
vergil-project/.github#2172):

- `create --repo <owner>/<repo> --head <branch> [--base develop] --title …
  --body-file <file|->` prints the new PR's URL.
- `status --repo <owner>/<repo> --number <N>` prints one PR as a JSON object:
  its number, URL, title, head branch and head commit, base, the forge's
  `state`, `merged`, `merge_sha`, author, `created_at` and `same_repo` (false
  for a fork), plus a `status` of `merged`, `closed` or `open`. It exits 0.
- `await --repo <owner>/<repo> --number <N> [--timeout SECONDS] [--interval
  SECONDS]` waits until the PR is no longer open, polling every `--interval`
  (default 30) until `--timeout` (default 7200), and prints the same JSON
  once it has stopped. It waits for the human's merge or close; it never merges.

Nothing enables auto-merge and there is no flag for it: until the forge has a
required check the human merges each PR by hand. The forge has no required
check yet, so a PR's merge state is the only gate `await` reads. The credential
is the machine's own, as for `vrg-forge-issue`: in an agent VM the agent's
injected `~/.config/vergil/forge-token`, on the host the human's
`~/.config/vergil/forge-human-token` (mode 0600). A missing token is an error
naming its path; a guest never falls back to the host's credential.

A PR is found by its head branch only while that branch exists: once the branch
is deleted the forge reports the PR's head as `refs/pull/<N>/head`, so a
branch-name lookup cannot find it.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_forge_pr` |
| Args | `create`: `--repo`, `--head`, `--base`, `--title`, `--body-file`; `status`: `--repo`, `--number`; `await`: `--repo`, `--number`, `--timeout`, `--interval` (positive numbers of seconds) |
| Preconditions | The forge origin file (`~/.config/vergil/services-forge-origin`) and a forge token for this machine |
| Failure mode | The forge's error (status, method and path) or a credential error on stderr |
| Exit codes | `create` and `status`: 0 success, 1 error. `await`: 0 merged, 3 closed without a merge, 6 deadline reached with the PR still open, 1 error |
| Status | Active |

### vrg-freeze-refs

Rewrite internal action references in workflow YAML to a release tag, then
fail on any reference left unfrozen. Run at release time to pin internal
references to the release tag.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_freeze_refs` |
| Args | `--owner-repo` (required), `--tag` (required), `--scan-dirs DIR...` (default `.github/workflows actions`) |
| Preconditions | None |
| Failure mode | Each unfrozen reference is reported as an error |
| Exit codes | 0 success, 1 unfrozen references remain |
| Status | Active |

### vrg-ci-evidence

Harvest and bundle a release's CI evidence. `harvest` finds the CI run for
the release merge commit, downloads and validates its evidence into a
staging directory. The release PR must be the commit's one merged same-repo
PR with a trusted author, with no first-PR fallback; the CI run must be built
from the repo itself, and only its own check suite's check runs and GitHub
Advanced Security's scanner checks count. When the run's latest attempt
did not pass but an earlier one did, that attempt's own jobs, scanner
checks and artifacts are harvested, or the harvest fails naming what it
cannot tie to the attempt; `assemble` builds the manifest and tarball from that
staging directory with no network access; `bundle` does both. Used by the
release workflow.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_ci_evidence` |
| Args | `harvest --repo --merge-sha --out-dir [--run-grace-secs]`; `assemble --staging --version --generated-at --out-dir [--sbom-file]`; `bundle --repo --version --merge-sha --out-dir [--sbom-file]` |
| Preconditions | GitHub App credentials for the target org and the trusted-authors configuration (`harvest`, `bundle`) |
| Failure mode | A single-line error on stderr, never a traceback |
| Exit codes | 0 success, 1 error |
| Status | Active |

### vrg-docs-stage

Stage the changelog and release notes into the docs build directory,
linking each release page to its CI-evidence bundle. When the repo has no
`CHANGELOG.md` yet, it writes a placeholder changelog page (`changelog.md`)
in its place, so a brand-new repo's nav still builds. In the hub of an org
that has one, it also writes the Repositories page (`repositories.md`),
generated from the org's docs inventory. Used by the docs-stage action.

On a member site of an org with a hub, it also stages the header link to the
hub: the overrides directory `overrides.staged/` beside the site's
`mkdocs.yml`, whose partial renders the link inside the header.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_docs_stage` |
| Args | `--docs-dir` (required), `--releases-dir`, `--changelog`, `--repo OWNER/NAME` (the repo; its owner selects the org, and the repo's name `docs` in an org with a hub selects the hub) |
| Preconditions | The docs directory exists; GitHub credentials for evidence linking; a member site has its `mkdocs.yml` beside the docs directory |
| Failure mode | Exit 1 when the docs directory is missing, `gh` is not authenticated, a member site has no `mkdocs.yml` to stage the hub link beside, or a forge-hosted repo's owner has no GitHub App installation (the release evidence cannot be read from GitHub for that owner; nothing is staged) |
| Exit codes | 0 success, 1 error |
| Status | Active |

### vrg-docs-nav-check

Judge one built docs site against the
[navigation standard](https://vergil-project.github.io/docs/management/navigation-standard/).
The check reads the site's HTML and judges four rules: every page is
reachable from the home page (orphans); the home page's own content links
to every top-level section (the home-page map); the tab row has at most 7
top-level entries, Home included (the tab cap); and every page of a member
site carries the header link to its org's hub (the hub link). It needs no
network. A site it cannot judge, one that cannot be read or has no home
page, is an `unjudged` finding, never a pass.

The pages that `vrg-docs-stage` generates are not content a repo authors, so the
check exempts them. The changelog page and the releases pages (the releases index
and each release's page) are never orphans, and a top-level section that leads to
them needs no link from the home page. The hub link needs no exemption: the
staged header carries it on every page.

`vrg-validate`'s docs stage runs the check on the site its strict build
produced. The command judges the site directory it is given. The org and
repo come from the checkout's GitHub origin unless `--org` and `--repo`
name them. The mode is the org's, from the lists in `lib/doc_sites.py`:
findings in a report-only org print `WARNING: docs-nav: <rule>: <path>: <message>`
lines and exit 0, and in an enforcing org they print `ERROR:` lines and
exit 1. `vergil-project`, `logical-minds-foundry` and `mnemosys-project` are
enforcing, so a navigation finding fails the docs stage, the PR CI docs job
and the docs deploy in those orgs. The same flag makes any docs-link finding
of the org's own repositories fail those gates. `mq-rest-admin-project` is
report-only, and so is an org the lists do not know, which gets a notice
saying so. A checkout with no origin on github.com or the local forge has no
identified org or repo (nothing is taken from its directory name), so it is
report-only too, with a notice saying its org and repo could not be identified. `--report-only` forces
report-only.

To recover from an enforcing finding that blocks an org's gates, ship a patch
release of vergil-tooling that sets the affected org's `enforcing` back to
`False` in `lib/doc_sites.py`. Consumers pick it up when they update their
pinned release, so this is a release action, not a local override.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_docs_nav_check` |
| Args | One mode: `--site-dir DIR`, `--audit`, `--coverage ORG`, or `--merge JSON [JSON ...]`. Also `--report-only` (with `--site-dir`), `--json` (with `--audit`, `--coverage` or `--merge`), and `--org OWNER`, `--repo NAME` (with `--site-dir` and `--audit`; both default to the checkout's GitHub origin) |
| Preconditions | `DIR` is the built site directory; `--audit` runs inside one checkout through `vrg-container-run`; `--coverage` runs on the host, where `vrg-gh` has its credentials |
| Failure mode | An internal error (a traceback, an unreadable or missing `DIR`, or a missing or unreadable `--merge` input) exits 2 in every mode, so the docs stage fails; it is never a pass |
| Exit codes | `--site-dir`: 0 no findings, or findings in a report-only org; 1 findings in an enforcing org. `--audit`, `--coverage`, `--merge`: 1 on any finding, 0 otherwise. 2 internal error or unusable argument, in every mode |
| Status | Active |

In vergil-tooling's own checkout, the command is not on the self-repo image's
PATH, so `vrg-container-run -- vrg-docs-nav-check ...` fails there. Run it as
`vrg-container-run -- uv run vrg-docs-nav-check ...` instead.

The audit modes judge more than the docs stage's one site. They never enforce:
they print every finding, labelled by its source, and exit 1 when there is any.

- `--audit` runs inside one checkout, through `vrg-container-run`, which mounts
  only that checkout. It judges the checkout's strict build (source `build`),
  its published site (source `published`), and the docs-link check over its
  markdown (source `links`), with the checkout's org judged as enforcing. A
  checkout with no `vergil.toml` is one `unjudged` finding (source `build`)
  that its config is missing, and nothing else is judged. A checkout with no
  `docs/site/mkdocs.yml` gets only `links` findings. A
  versioned repository's published site is its `dev` version; any other site
  is crawled from its root. The crawl is plain HTTPS with no credentials, and it
  never leaves that site's URL prefix, so a link into `/latest/` or another
  version is not followed. A failed build, a page that cannot be fetched, and a
  crawl that reaches 5000 pages are each an `unjudged` finding, and the audit
  goes on to the next part.
- `--coverage ORG` reports the org's non-archived repositories that the
  [docs lists](#vrg-docs-nav-check) do not name, and each repository whose
  `develop` branch has `docs/site/mkdocs.yml` that the lists do not mark
  `docs_site`. Both are rule `coverage`. The org's `docs-coverage` ops job
  runs this check daily, from vergil-actions' `ops-docs-coverage.yml`. It fails
  on any finding or internal error, and reports to the org's operations queue.
- `--merge JSON [JSON ...]` combines the reports that `--audit --json` and
  `--coverage ORG --json` wrote into one report. Each finding's line starts
  with the repo it came from, as `docs-nav: <repo label>: <source>: <rule>:
  <path>: <message>`. The label is `ORG/REPO` for an audit report, `ORG` alone
  for a coverage report (which has no repo), and the input file's path when
  the report has no `org` key or a null one, whatever its repo. A report
  whose `org` or `repo` is neither a string nor null, or is an empty string, is
  an internal error (exit 2). A merged report with no findings prints `docs-nav: no findings`.
  `--merge --json` prints the merged report as a JSON object with `mode`
  (`merge`) and a `findings` list, each entry carrying `repo` (the label), `source`,
  `rule`, `path` and `message`. The exit code is 1 on any finding, else 0.

Text output of the other modes prints one line per finding, as
`docs-nav: <source>: <rule>: <path>: <message>`. `--json` with `--audit` or
`--coverage` prints the report as a JSON object with `mode`, `org`, `repo` and
a `findings` list of `source`, `rule`, `path` and `message`.

### vrg-docs-patch-nav

Add the release version pages to the `mkdocs.yml` nav. Used by the
docs-stage action. On a member site of an org with a hub, it also merges the
hub link into the config's `extra` and `theme` mappings, text by text, and
keeps the rest of the config as it is. `--repo` names the repo that decides
whether the site is a member; without it, the checkout's GitHub origin does.

| Attribute | Value |
|---|---|
| Source | `vergil_tooling.bin.vrg_docs_patch_nav` |
| Args | `--mkdocs-yml` (required), `--releases-dir` (required), `--repo OWNER/NAME` |
| Preconditions | `mkdocs.yml` and the releases directory exist |
| Failure mode | Exit 1 when either path is missing, or a member site's config cannot take the hub link (no block `theme:` mapping, or `extra.vergil_hub` already set) |
| Exit codes | 0 success, 1 error |
| Status | Active |

## Removed in this audit

### st-list-project-repos (removed)

Entry point declared in `pyproject.toml` but the source module
`vergil_tooling.bin.list_project_repos` did not exist. Would crash
on import with `ModuleNotFoundError`. The underlying function
(`list_project_repos`) lives in `vergil_tooling.lib.github` and is
consumed by `vrg-ensure-label --owner/--project` mode.

### st-set-project-field (removed)

Entry point declared in `pyproject.toml` but the source module
`vergil_tooling.bin.set_project_field` did not exist. Would crash
on import with `ModuleNotFoundError`.

## Audit notes

### Precondition consistency

Most tools check preconditions explicitly and fail with clear
messages. Notable gaps:

- `vrg-submit-pr` does not validate that `gh` is on PATH before
  attempting `git push` and `gh pr create`. Failure surfaces as a
  subprocess error rather than a clear precondition message.

### Args style

Most tools use `argparse`. Two exceptions:

- `vrg-container-run` parses `sys.argv` manually with a `--` separator.
- `vrg-container-docs` parses `sys.argv` manually with subcommands.

Both are intentional: `vrg-container-run` passes everything after `--`
through to `docker run`, and `vrg-container-docs` has a simpler
interface than argparse would provide. No alignment needed.

### Exit code contract

- 0: success
- 1: check failure, validation error, or precondition violation
- 2: infrastructure error (used by the `vrg-validate` repo-profile
  check when `vergil.toml` is missing)

The 1-vs-2 distinction is not universal. Tools added before the
convention was established use 1 for all errors.
