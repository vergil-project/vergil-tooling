# Git Worktree Convention for Parallel AI Agent Development

**Status:** Reviewed — `paad:pushback` complete; ready for `paad:alignment` and implementation planning
**Issue:** [#258](https://github.com/wphillipmoore/standard-tooling/issues/258)
**Related:** [#129](https://github.com/wphillipmoore/ai-research-methodology/issues/129) (PAAD integration), ai-research-methodology #135 (first PAAD pilot)
**Author:** wphillipmoore
**Last updated:** 2026-04-22
**Pushback review:** [`paad/pushback-reviews/2026-04-22-worktree-convention-pushback.md`](../../paad/pushback-reviews/2026-04-22-worktree-convention-pushback.md)

## Purpose

Define a repository-agnostic convention for running multiple AI coding
agents against the same project in parallel, without their working
trees colliding and without losing Claude Code's shared project memory.

The convention should be adopted by every actively developed repository
in the fleet (standard-tooling, ai-research-methodology,
the-infrastructure-mindset, mq-rest-admin-*, standards-and-conventions,
etc.). Adoption is per-repo — each repo gets its own CLAUDE.md entry
and `.gitignore` line. There is no automatic inheritance mechanism;
the canonical write-up in `standards-and-conventions` is a
human-readable reference, not a dependency.

## Problem statement

Claude Code derives the on-disk memory path from the working directory
at session start (path with separators replaced, used as a slug). Two
consequences follow:

- **Identical CWD across sessions → shared memory.** Every agent sees
  the same CLAUDE.md, the same feedback memories, the same project
  memories.
- **Different CWD → different memory silos.** An agent started in
  `~/dev/github/foo-2/` has no access to what an agent in
  `~/dev/github/foo/` has learned, and vice versa.

Running two agents in a single working tree produces the failure we
hit on 2026-04-22: one agent's uncommitted file moves broke a test the
other agent was validating. The collision is structural, not a
coordination lapse — nothing prevents two processes from editing the
same file at the same time.

The naive alternatives each break one of the two goals:

| Approach | Isolation | Shared memory | Verdict |
|----------|-----------|---------------|---------|
| Sibling clones (`foo/`, `foo-2/`) | Yes | No (different CWDs) | Loses shared memory |
| Devcontainers / containers | Yes | Yes (mount-dependent) | Heavyweight for docs/methodology work |
| Single tree, coordinate by hand | No | Yes | Original failure mode |
| **Git worktrees under project root** | **Yes** | **Yes** | **Proposed** |

## Proposed design

Use git worktrees rooted under the project's own checkout, and require
that every Claude Code session start at the project root regardless of
which worktree it will operate in.

### Structure

```text
~/dev/github/<project>/            ← sessions ALWAYS start here
  .git/                            ← main repo .git
  CLAUDE.md, src/, docs/, …        ← main worktree (usually `develop`)
  .worktrees/                      ← container for parallel worktrees
    issue-258-worktrees/           ← worktree on feature/258-worktrees
    issue-93-rerun/                ← worktree on feature/93-rerun
    …
```

- `.worktrees/` sits inside the project root. This is deliberate —
  placing it anywhere else would change the CWD slug for parallel
  sessions and break memory sharing.
- Each child of `.worktrees/` is a git worktree on its own branch.
  The directory name encodes the issue number and a short slug so
  humans and agents can disambiguate at a glance.
- `.worktrees/` is gitignored. It is a local working convention, never
  committed.

### Rules

1. **Sessions always start at the project root.** `cd
   ~/dev/github/<project> && claude` — never `cd
   ~/dev/github/<project>/.worktrees/<name> && claude`. This keeps
   the memory-path slug stable and shared.
2. **Each parallel agent is assigned exactly one worktree path.** The
   session prompt tells the agent which worktree it owns (see
   [Agent prompt contract](#agent-prompt-contract) below). Two
   sub-rules govern path usage inside the agent's session:
   - **For Read / Edit / Write tools:** always use the worktree's
     absolute path. This is already required by those tools, but the
     value must be the worktree path, not the main tree's path.
   - **For Bash commands that touch files** (`grep`, `cat`, `pytest
     tests/foo.py`, etc.): keep the shell in the main clone and reach
     the worktree only through a subshell `(cd <worktree> && ...)`,
     `vrg-git -C <worktree> ...`, or absolute paths. A bare relative
     path resolves against the shell's CWD, the project root, not the
     worktree.
3. **The main worktree is read-only.** All edits flow through a
   worktree on a feature branch. This is the logical endpoint of the
   standing "no direct commits to develop" policy — if direct commits
   to develop were already forbidden, then by extension edits at the
   main worktree root have no legitimate destination. The same git
   hook that refuses direct pushes to develop is the natural place
   to refuse commits originating outside `.worktrees/*` (see
   [Enforcement and follow-up work](#enforcement-and-follow-up-work)).

   **The `build/` exception.** Read-only means read-only for source.
   Ignored scratch in the main clone's `build/` is allowed: it is not a
   source edit, and every repo with a `vergil.toml` ignores `build/`
   through the managed `.gitignore`, so nothing written there is ever
   committed. The MQ lab already keeps its shared live-lab state there.
   `build/.vergil-state/` is the namespace for agent state that must
   survive a session or a VM rebuild.

   Everything under `build/tmp/` is scratch: a file there can be
   deleted once nothing is using it.
4. **One worktree per issue, or per batch.** Do not stack multiple
   in-flight issues in one worktree. When a worktree branch lands,
   remove the worktree before starting the next. The one exception is
   a **batch**: 2 to 20 issues of one epic in one repo,
   implemented in order on a single branch, one commit per issue, and
   handed off as one PR. A batch gets exactly one worktree and one
   branch for all of its issues (see [Batches](#batches) below).
5. **Worktree naming: `issue-<N>-<short-slug>`.** `<N>` is the GitHub
   issue number; `<short-slug>` is 2–4 kebab-case tokens describing
   the work. Shared format lets both humans and scripts match worktree
   to issue. A batch is named for its first issue, with `batch-` at
   the start of its slug: `.worktrees/issue-<N>-batch-<slug>/` on
   `feature/<N>-batch-<slug>`.

### Batches

A batch is one worktree and one branch, named for its first issue:
`.worktrees/issue-<N>-batch-<slug>/` on `feature/<N>-batch-<slug>`,
where `<N>` is the first issue in the batch's order. The other issues
get no worktree and no branch of their own while they are in the
batch.

The batch's issues and their order live in the batch marker, never in
the branch name. `vrg-pr-workflow batch-start --issue <N> --issue <M>
…` checks the batch's hard rules and writes the marker to
`build/.vergil-state/issue-implement/<issue>/batch` in the main clone
for every member, holding the ordered issue list and the batch's fixed
base, `base_sha` (the `origin/develop` commit when the batch starts).
It refuses, writing nothing, when a rule fails. Running it again with
exactly the same list is a resume and changes nothing; a different
list over an existing marker is refused.
`vrg-pr-workflow batch-show --issue <N>` prints the list and
`base_sha`.

The batch worktree starts at `base_sha`, not at a moving
`origin/develop` (see
[Onboarding a new worktree](#onboarding-a-new-worktree)), and the
branch is not rebased onto `develop` before handoff, so finished
issues are never rewritten. A batch branch keeps its name when the
issue it is named for is later taken out of the batch: the tooling
reads the batch's issues from the marker and the workflow state, never
from the branch name.

### Agent prompt contract

The convention depends on each parallel agent being told, up front,
which worktree it owns and how to behave inside it. A prompt that
omits any of the fields below leaves the agent's behavior undefined;
in the worst case, the agent defaults to the project root and
reproduces the original collision.

**Canonical prompt template** (fill in the placeholders when launching
a parallel-agent session):

```text
You are working on issue #<N>: <issue title>.

Your worktree is: <absolute-path-to-project-root>/.worktrees/issue-<N>-<slug>/
Your branch is:   feature/<N>-<slug>
Your scratch is:  <absolute-path-to-this-agent's-scratch-directory>/

Rules for this session:
- Keep your shell's working directory in the main clone,
  <absolute-path-to-project-root>. Reach the worktree only through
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

All fields are required. The scratch directory belongs to one agent:
no two agents running at the same time are given the same one, so
one agent cannot overwrite another's helper scripts or intermediate
files. A per-issue subdirectory of a location the convention already
allows for scratch keeps them apart, for example
`<absolute-path-to-project-root>/build/tmp/agents/<N>/` under rule 3's
`build/tmp/`. The template is intended as a copy-paste
starting point; an operator launching multiple parallel agents fills
in the placeholders for each one. A future `vrg-worktree-prompt` helper
could emit this text given `<issue-number>` and `<slug>` — see
[Enforcement and follow-up work](#enforcement-and-follow-up-work).

**Batch form.** An agent given a [batch](#batches) gets the same
template with every issue named in the batch's order, and the batch
marker named. The first issue names the worktree, the branch and the
scratch directory:

```text
You are working on a batch of issues, in this order:
  1. #<N>: <issue title>
  2. #<M>: <issue title>
  …
Work them in this order, one commit per issue.

The batch marker: vrg-pr-workflow batch-start --issue <N> --issue <M> …
(build/.vergil-state/issue-implement/<issue>/batch in the main clone,
for every issue; vrg-pr-workflow batch-show --issue <N> prints it)

Your worktree is: <absolute-path-to-project-root>/.worktrees/issue-<N>-batch-<slug>/
Your branch is:   feature/<N>-batch-<slug>
Your scratch is:  <absolute-path-to-this-agent's-scratch-directory>/

Rules for this session:
<the rules of the canonical template above, unchanged>
```

All fields are required, as in the single-issue form. The list and its
order must match the marker exactly: `batch-start` accepts a second
run only with the identical list, so a prompt whose list differs from
an existing marker is refused, never merged. A batch has one agent and
so one scratch directory, named for its first issue, for example
`<absolute-path-to-project-root>/build/tmp/agents/<N>/`.

### Onboarding a new worktree

When starting work on issue `N`:

```bash
cd ~/dev/github/<project>                      # always from root
git fetch origin
git worktree add .worktrees/issue-N-<slug> -b feature/N-<slug> origin/develop
```

Then launch a Claude Code session from the project root and give the
agent the prompt described in
[Agent prompt contract](#agent-prompt-contract).

**Stacked worktrees (exception).** For the occasional case where work
must stack on an unmerged parent branch, substitute the parent for
`origin/develop` in the worktree-add command (e.g., `git worktree add
.worktrees/issue-B-<slug> -b feature/B-<slug> feature/A-<parent>`).
The author owns rebasing as the parent evolves. Stacking is
discouraged as a habit — prefer to defer dependent work or integrate
it into the parent issue; the mechanism exists only for the rare case
where neither is viable.

**Batch worktrees.** A [batch](#batches)'s worktree is created once
the marker exists, at the marker's `base_sha`, and is named for the
first issue:

```bash
cd ~/dev/github/<project>                      # always from root
git fetch origin
vrg-pr-workflow batch-start --issue N --issue M
vrg-pr-workflow batch-show --issue N           # prints the list and base_sha
git worktree add .worktrees/issue-N-batch-<slug> -b feature/N-batch-<slug> <base_sha>
```

### Cleanup

Post-merge cleanup in this fleet runs through `vrg-finalize-pr`, which
is worktree-aware — the canonical flow is:

```bash
cd ~/dev/github/<project>
vrg-finalize-pr                                # handles branch delete,
                                               # remote prune, and
                                               # worktree removal for
                                               # the finalized branch
```

`vrg-finalize-pr` removes the worktree for each merged branch when that
worktree lives under the canonical `.worktrees/` directory (skipping any
with uncommitted changes). A merged worktree it cannot remove — dirty, or
a reused branch name with unmerged commits — is not dropped silently: it
is surfaced prominently after the pipeline and counted under
`needs-attention` by `vrg-repo-status`, and `--clean-dirty` can clear
one dirtied only by untracked build output (issues #2347, #2348). If you
need to remove one by hand, the raw git procedure is:

```bash
cd ~/dev/github/<project>
git worktree remove .worktrees/issue-N-<slug>
git branch -D feature/N-<slug>           # local branch, already merged upstream
git fetch --prune                        # drop deleted remote tracking refs
```

If the worktree directory lingers after a crash or force-removed
branch, `git worktree prune` cleans up stale metadata. A separate
`vrg-worktree-prune` for abandoned branches that never merged is not
part of this spec — add it only if the abandoned-branch case proves
to need tooling in practice.

### Failure modes

| Failure | Trigger | Mitigation |
|---------|---------|------------|
| Agent runs git at the project root, not in its worktree | Agent runs git without `vrg-git -C <worktree>` or a worktree path; commits land on main tree's current branch | Prompt contract + CLAUDE.md convention; git hook that refuses commits from outside `.worktrees/*` (shared backstop with rule 3) |
| Edit at the main tree root | Rule 3 ignored, or a human edit slipped in | Standing "no direct commits to develop" policy forbids this at the commit level; same git hook catches it |
| Memory silo from starting session in the wrong directory | Session started inside `.worktrees/<name>/` instead of the root | Documentation + muscle memory; a `claude` wrapper script could refuse to launch unless CWD is a project root |
| Agent writes to a sibling worktree or the main tree (intentional or mis-prompted) | Prompt contract ignored or misread | Git hook (same backstop) catches any such write that actually gets committed; see [Trust model](#trust-model) for the limits of isolation |
| Stale worktrees accumulate after branch land | Author forgets the cleanup step | `vrg-finalize-pr` removes the worktree as part of its post-merge flow |
| Worktree branch falls behind or conflicts with `develop` | Shared history diverges during a long-lived worktree | A single-issue branch that conflicts with an updated `develop` is rebased onto it while it is still being implemented. A [batch](#batches) branch is never rebased before handoff; a conflict with a moved `develop` is resolved at submit or after the PR opens. A branch reported ready is frozen and is not rebased until it is submitted or deliberately unfrozen |

### Trust model

What the convention buys, and what it does not:

- **Git-level isolation (structural).** Each worktree has its own
  HEAD and index. A commit in one worktree cannot touch another
  worktree's branch state. This is the guarantee that prevents the
  2026-04-22 collision.
- **Accidental-path-resolution isolation (structural, via rule 2).**
  Agents using absolute worktree paths, `vrg-git -C`, or subshell
  `cd`s cannot accidentally write to the wrong tree.
- **Filesystem sandbox (not provided).** Nothing prevents an agent
  from writing outside its worktree if its prompt is misread or
  ignored. The `Write` tool does not check that its target is within
  the assigned worktree.

The backstop for the filesystem-sandbox gap is the enforcement
tooling described in
[Enforcement and follow-up work](#enforcement-and-follow-up-work). A
git hook that refuses commits from outside `.worktrees/*` catches any
out-of-worktree write that actually gets committed. Uncommitted
out-of-worktree edits remain a residual risk, caught (if at all) by
human review.

A true filesystem sandbox — devcontainers that mount only the
assigned worktree read-write with everything else read-only — would
close this gap but would also interact with the "sessions start at
the root" memory-path requirement and is a larger scope expansion.
Not proposed here.

### Memory-path implications

This is the load-bearing constraint for the whole design.

Claude Code's memory path for a session is derived from the session's
starting CWD. For `~/dev/github/foo/`, the slug is
`-Users-pmoore-dev-github-foo` (or similar, platform-dependent). Two
sessions share memory if and only if their derivation produces the
same slug.

- Starting a session at `~/dev/github/foo/` and then `cd`-ing to
  `~/dev/github/foo/.worktrees/issue-258/` **does not** change the
  slug. The session already registered its memory path; subsequent
  `cd` calls are cosmetic for that session.
- Starting a session directly at
  `~/dev/github/foo/.worktrees/issue-258/` **does** produce a
  different slug and therefore a separate memory silo. This is the
  failure mode rule #1 prevents.
- Sibling clones (`~/dev/github/foo-2/`) produce a different slug
  even though the repo content is identical — this is why sibling
  clones cannot share memory.

The convention only works because git worktrees live *inside* the
project root directory. Any future change that moves `.worktrees/`
outside the root (e.g., a global `~/.worktrees/<project>/<branch>`
layout) would re-introduce the memory split.

### Rollout plan

The convention is a development methodology, not a feature of any
single repo. Rollout sequencing (tooling-first, then pilot, then
cascade, then canonicalize):

1. **standard-tooling** (this repo) — `.gitignore` entry for
   `.worktrees/`; CLAUDE.md section describing the convention and
   the Agent prompt contract. This lands first so the tooling repo
   itself carries the canonical text before cascading.
2. **Pilot in an active-parallel repo** — `the-infrastructure-mindset`
   or `ai-research-methodology`, whichever has imminent parallel
   work. Apply the convention end-to-end (launch parallel agents,
   observe behavior, iterate on the prompt template or rules if the
   pilot surfaces gaps). Pilot output feeds back into the spec.
3. **Fleet cascade** — apply the `.gitignore` + CLAUDE.md change to
   the remaining active consuming repos in order of likelihood of
   needing parallel agents: other of the two active-parallel repos,
   `mq-rest-admin-python` (most-active Python repo), then the rest
   of `mq-rest-admin-*`, `standard-actions`, `standard-tooling-docker`,
   `standard-tooling-plugin`, `mempalace`.
4. **Canonicalize in `standards-and-conventions`** — add the
   generalized write-up to the standards repo so future repos have a
   reference. This lands **last**, reflecting what the pilot + cascade
   actually validated. No automatic inheritance is implied — each
   repo adopts by adding its own CLAUDE.md entry.
5. **Agent-facing feedback memory (per-repo, where the repo permits
   it)** — capture the rule "when told to work on issue N, your
   worktree is `.worktrees/issue-N-<slug>/`; do git ops there, use
   absolute paths, `vrg-git -C`, or a subshell `cd` for Bash" as a
   feedback memory, so agents onboard without re-reading CLAUDE.md
   each session. See
   [Adjacent work surfaced during pushback](#adjacent-work-surfaced-during-pushback)
   — this depends on lifting the MEMORY.md ban in repos where it
   still exists.

Each repo's rollout is a small PR (`.gitignore` line +
CLAUDE.md paragraph); the cascade is wide but shallow.

### Enforcement and follow-up work

Enforcement is a safety net, not the primary mechanism. The primary
mechanism is telling the agent correctly up front via the Agent prompt
contract. Enforcement backstops prompt drift, prompt omission, or
agent mis-reads.

Candidate enforcement mechanisms (to be designed as follow-up work,
tracked separately):

- **Git hook.** A pre-commit (or pre-push) hook that:
  - Refuses direct commits to `develop` (already a standing policy —
    this spec piggybacks rather than adding).
  - Refuses commits originating from the project root when
    `.worktrees/*` is non-empty (or, more simply, refuses all commits
    from the project root, since rule 3 says the main tree is
    read-only for source).
- **`vrg-finalize-pr` worktree removal** (implemented). Removes the
  worktree when finalizing the branch for that worktree, covering the
  cleanup failure mode structurally.
- **`vrg-git` creation-time naming guard** (implemented, issue #2550).
  When an issue-family branch is created — `worktree add -b`,
  `checkout -b`, `switch -c` — the branch must take the
  `<type>/<N>-<slug>` form, and `worktree add` additionally requires the
  directory to be the matching `issue-<N>-<slug>`. This enforces the
  issue-number rule at branch creation rather than only later at
  `vrg-commit`, and keeps the worktree directory, branch name, and issue
  number in lockstep from the start (the divergence was the directory
  being chosen at `worktree add` time and never re-checked). The shared
  format lives in `lib/branch_names.py` so the creation guard and the
  commit guard cannot drift.
- **`vrg-worktree-prompt` helper.** Emits the canonical prompt
  template given an issue number and slug, so operators don't
  hand-author the prompt each time.
- **Claude Code plugin.** Hooks at session start (or on work-item
  assignment) that detect the intent to work on issue N and produce
  the worktree + prompt automatically. Open-ended — may or may not be
  worth building; depends on how often parallel-agent launches are
  manual.

**Design principle for all of these:** the convention works without
them. They raise the floor on consistency; they do not gate adoption.

## Out of scope

- **Automated worktree provisioning for the initial adoption** (e.g.,
  `vrg-worktree-add <issue-number>`). Tracked as follow-up.
- **Devcontainer integration.** Worktrees and devcontainers are
  orthogonal; a worktree can run inside or outside a devcontainer.
  This spec does not prescribe.
- **Multi-repo worktrees.** Worktrees that span repositories
  (e.g., a coordinated change across standard-tooling and
  ai-research-methodology) are not addressed here; each repo's
  worktree is independent.
- **Concurrent editing of the same file across worktrees.** Two
  worktrees editing the same file on different branches is a
  merge-conflict problem, not an isolation problem, and is already
  handled by git's normal flow.
- **Filesystem sandboxing** (devcontainer-based worktree isolation).
  See [Trust model](#trust-model). Larger scope; not proposed here.

## Adjacent work surfaced during pushback

These are not part of this spec's implementation, but the pushback
review surfaced them as coupled items that should be addressed
separately:

- **Remove the MEMORY.md ban in this repo's CLAUDE.md.** The ban was
  added to solve a polyglot-convergence problem (getting consistent
  agent behavior across five per-language repos via memory). The
  author has since found feedback memory to be high-value in active
  repositories (notably `the-infrastructure-mindset`). The ban is an
  anachronism and should be removed here and anywhere else it lives.
  It blocks rollout step 5 above.
- **Deprecate the "include this doc and remember it" pattern
  fleet-wide.** The include/reference mechanism referenced by older
  specs (e.g., "new repos pick it up via standards-and-conventions")
  did not work in practice — context overload. Replace with explicit
  per-repo CLAUDE.md entries. This is the model this spec already
  assumes.

## Acceptance criteria (from #258)

- [x] Design spec authored covering structure, rules, onboarding,
  cleanup, failure modes, memory-path implications, cross-repo
  propagation
- [x] `paad:pushback` run on the spec; findings addressed (this
  revision) or explicitly deferred to follow-up
- [ ] `paad:alignment` run between spec and implementation plan
- [ ] This repo: `.gitignore` + CLAUDE.md updated
- [ ] Pilot in `the-infrastructure-mindset` or `ai-research-methodology`
- [ ] Fleet cascade: other active-parallel repo, then
  `mq-rest-admin-*`, `standard-actions`, `standard-tooling-docker`,
  `standard-tooling-plugin`, `mempalace`
- [ ] `standards-and-conventions`: canonical convention doc (lands
  last, post-pilot)
- [ ] Agent-facing feedback memory captured per-repo (blocked until
  the MEMORY.md ban is lifted where it still exists)
- [ ] Retrospective notes added to ai-research-methodology #129
