# GitHub Issue Standards

## Purpose

Define a consistent, enforced workflow for GitHub issues so all changes are
tracked, reviewable, and auditable.

## Scope

Applies to all repositories that use GitHub issues and pull requests.

## Definitions

- Issue: The unit of tracked work in GitHub.
- Primary issue: The single issue a pull request is intended to close.
- Sub-issue: A scoped unit of work that contributes to a parent issue but does
  not complete it.
- Operational task: A not-PR-workable task whose acceptance is proven by
  *running* something and recording the result as a comment — not by merging a
  pull request. Three kinds: **validation** (verify), **deployment** (make
  merged work usable) and **coordinated release** (submit a coordinated release
  group). See [Operational tasks](#operational-tasks).
- Intake item: An uncurated capture — a bug, an idea, an investigation, a
  one-line "don't forget X" — linked under its home's **intake epic** until
  intake review routes it. It carries no kind label: its parent *is* its state.
  See [Intake, planning and deferred queues](#intake-planning-and-deferred-queues).
- Planning item: A reviewed item judged to need a full epic, linked under its
  home's **planning epic** while it waits for (or undergoes) `epic-create`.
- Deferred item: An evaluated item that is not ready yet, parked under its
  home's **deferred epic** with a dated record of why it waits and what to check
  before it comes back. See [The deferred queue](#the-deferred-queue).

## The invariant: every issue belongs to an epic

In any repo with a `vergil.toml`, **every issue is either a legitimate top-level
kind or has an epic parent.** The legitimate top-level kinds are:

- **epics** (`epic` label), including the standing ad-hoc, intake, planning,
  deferred, hoshin and operations epics, and the [proxy epics](#proxy-epics);
- **archives** (`archive` label) — the per-quarter buckets of closed standing-epic
  children;
- **release tracking issues** (`release: X.Y.Z`), which `vrg-release` creates
  top-level for the length of a release. The title or progress marker counts
  only when the issue's body is trusted; a look-alike from an untrusted
  author is reported and treated as an ordinary issue.

There is no opt-out and no "unlinked" state. An issue's parent tells you where
it stands:

| State | Parent | Buildable? |
|---|---|---|
| **Intake** — captured, not reviewed | the intake epic | no |
| **Planning** — needs a full epic | the planning epic | no |
| **Deferred** — evaluated, waiting on a revival condition | the deferred epic | no |
| **Ready** — a one-off, or part of a planned initiative | a repo's ad-hoc epic, or a finite epic | yes |

The sanctioned tools create every issue already linked (`vrg-issue-create`
requires `--epic`; `vrg-intake-create` links under intake). Issues born outside
the tools — the web UI, a script, a direct API call — are **healed, not
rejected**: the daily sweep attaches every orphan to its home's intake epic
(see [Compliance invariants](#compliance-invariants)).

## Core rules

- Every pull request must have a primary GitHub issue. No exceptions.
- Work must not begin until the issue exists.
- One primary issue per pull request. If a PR must close multiple issues,
  document why in the PR description. A batch PR (2 to 20 issues of
  one epic, one commit per issue; see
  [Git Workflow](../guides/git-workflow.md)) is the tooled form of this: it
  closes each of its issues with its own `Closes` line. Batches are the
  unit of release, and a [release group](#release-groups) (tasks that must
  ship in one PR) is always held whole within its batch.

## Acceptance criteria

Every issue must specify acceptance criteria if they are not intuitively
obvious. If acceptance criteria are ambiguous, get explicit human confirmation
before proceeding.

Examples:

- Docs-only issues: satisfied when documentation changes are merged.
- Bug reports: may require reporter confirmation or verified reproduction and
  resolution steps.

## Issue templates

Repositories must use GitHub Issue Forms and disable blank issues so all issues
capture the required structure.

Minimum required fields:

- Summary
- Problem or goal
- Acceptance criteria
  - include an explicit "criteria are obvious" option
  - require explicit criteria when not obvious
- Validation or evidence

Required configuration:

- `.github/ISSUE_TEMPLATE/issue.yml` (or equivalent form name)
- `.github/ISSUE_TEMPLATE/config.yml` with `blank_issues_enabled: false`

## Issue creation and linking

- If a human already specified an issue, use it as the primary issue.
- If no issue exists, create one before creating a branch or changing files.
- If no issue exists, create it immediately using best-effort assumptions and
  explicitly note those assumptions in the issue body. Do not delay work by
  asking for an issue number unless acceptance criteria are materially
  ambiguous.
- The PR description must link to the primary issue.
- If an issue has no special acceptance criteria, include a closing keyword in
  the PR description so the issue auto-closes on merge.
- If acceptance criteria are specified, use a non-closing reference in the PR
  description and close the issue only when the criteria are satisfied.

## Sub-issues

Create a sub-issue when:

- the PR will not fully resolve the parent issue
- the work can be reviewed and merged independently

A task too big for a single PR does not get sub-issues of its own: it is split
into lettered sibling tasks (`13a`, `13b`, …) under the same epic, each its own
issue and PR, with their dependencies in the plan's delivery table. The
[`epic-create` skill](https://github.com/vergil-project/vergil-claude-plugin/blob/develop/skills/epic-create/SKILL.md#task-sizing--split-a-task-too-big-for-one-pr)
owns that rule.

Sub-issue rules:

- Link each sub-issue to its parent with the sanctioned tooling (see below).
- The PR should close the sub-issue, not the parent, unless the PR completes
  the parent's full scope.

### Linking a sub-issue

Raw `gh api` is blocked for agents, so sub-issue links are created through the
sanctioned tools. Both establish the same native GitHub sub-issue relationship
(with a portable `Parent:` body reflink as the cross-forge fallback) that the
rollup reads — never hand-roll the link.

- **A new task under its parent** — create it already linked:

  ```bash
  vrg-issue-create --epic <owner>/<repo>#<parent> --repo <owner>/<repo> \
    --title "<what>"
  ```

- **An existing task** — link it (or backfill a reflink-only child):

  ```bash
  vrg-epic-link --epic <owner>/<repo>#<parent> --task <owner>/<repo>#<child>
  ```

## Epics

An **epic** is an umbrella issue — carrying the `epic` label — over the *task*
issues that deliver it. Tasks may live in other repos in the same org; the link
is a native GitHub sub-issue, with a portable `Parent:` body reflink as the
cross-forge fallback.

### Finite vs perpetual epics

- **Finite epic** — a bounded initiative with a definite end. It **rolls up**:
  once every child task is closed, the event-driven rollup (`vrg-epic-rollup`)
  closes the epic. A *managed
  task* (an issue with an `epic`-labelled parent) links its PR with `Closes`, so
  the task auto-closes on merge and the final close rolls its epic up.
- **Perpetual (ad-hoc) epic** — a standing umbrella for standalone,
  single-issue work in one repo: each task can be picked up, merged and
  released on its own. A task owned by any epic or skill never goes there.
  Titled `Epic (ad hoc): <repo>`, labelled `epic` + `ad-hoc`, one per repo,
  and it **never auto-closes**. Target it with `vrg-issue-create --epic adhoc`.
  (The older `standing` alias is **retired** — only `ad-hoc` remains.)
  `vrg-adhoc-epic ensure --repo <owner>/<repo>` creates a repo's ad-hoc epic
  on demand (idempotent). Its *closed* children are continuously drained into
  per-quarter **archives** so the live umbrella shows only in-flight work — see
  [Ad-hoc epic archiving](#ad-hoc-epic-archiving).
  Its ready tasks are worked with `epic-implement adhoc`, which collects them
  with [`vrg-queue adhoc`](#viewing-the-queues-vrg-queue).

### Standing epics

The ad-hoc epic is one of six kinds of **standing epic** — perpetual
umbrellas that are created and reused idempotently, never auto-close, and never
gate rollup:

| Kind | Title | Labels | Where | Holds |
|---|---|---|---|---|
| Ad hoc | `Epic (ad hoc): <repo>` | `epic` + `ad-hoc` | one per repo, in the repo's epic home | ready one-off work |
| Intake | `Epic (intake): <name>` | `epic` + `intake` | one per queue home | captured, unreviewed items and every orphan the sweep finds |
| Planning | `Epic (planning): <name>` | `epic` + `planning` | one per queue home | items waiting for or undergoing `epic-create` |
| Deferred | `Epic (deferred): <name>` | `epic` + `deferred` | one per queue home | evaluated items parked until their revival conditions are met |
| Hoshin | `Epic (hoshin): <org>` | `epic` + `hoshin` | one per org, always in `<org>/.github` | the `Logbook:` tasks `/vergil:hoshin` files and works |
| Operations | `Epic (operations): <org>` | `epic` + `operations` | one per org, always in `<org>/.github` | the ops issues of the org's unattended jobs, each in its job's own repo |

An intake, planning, deferred, hoshin or operations epic also gets the display-only
`epic-management` [category label](#epic-categories) when it is created; the
tools find and test standing epics by the labels in the table alone.

Intake, planning and deferred are the three **queue epics**. Their **queue
home** follows the [epic-home rule](#epic-home-the-orggithub-rule): every
repo shares the org's set in `<org>/.github` (`<name>` is the org).
`vrg-issue-create --epic`
accepts `adhoc`, `intake`, `planning`, `hoshin` and `operations` as sentinels that resolve
(creating if absent) the target repo's standing epic of that kind. It refuses
`deferred`, as does `vrg-epic-move`: an item enters and leaves the deferred
queue only through `vrg-intake-route`, which records the deferral (see
[The deferred queue](#the-deferred-queue)).

The **hoshin epic** is not a queue: its tasks are PR-workable, but only
`/vergil:hoshin` files and works them, so no queue processor picks them up.
It is homed in `<org>/.github`, like the queues, and named for the org. Only `vrg-issue-create` (hoshin's filing) and
`vrg-epic-move` accept the `hoshin` sentinel; `vrg-intake-route` refuses a
one-off into the hoshin epic, by sentinel or by ref. Its closed children
drain into per-quarter `Archive (hoshin): <org>` archives like the other
standing kinds.

The **operations epic** is not a queue either: it holds one open ops issue
per failing unattended job and repo, and an ops issue is closed by hand once
the problem is dealt with. The epic is homed in `<org>/.github` and named for
the org, like the hoshin epic, but each ops issue lives in the repo its job
ran in, linked under the org's epic as a sub-issue: a failing `branch-sweep`
run in `<org>/widget` is filed in `<org>/widget` as
`ops: widget / branch-sweep failing`.
`vrg-issue-create` and `vrg-epic-move` accept the `operations` sentinel, and
`vrg-epic-create --standing operations --org <org>` ensures the epic without
filing a task. Its closed children drain into per-quarter
`Archive (operations): <org>` archives like the other standing kinds.
An ops issue is not PR-workable: `vrg-pr-workflow report-ready` and
`vrg-submit-pr` refuse it as they refuse a queue item, and a code fix found
while working one is filed as a follow-up task in its own repo. The daily
sweep's drift close (`vrg-epic-audit --close`) never closes an ops issue that
a merged PR names, and `vrg-intake-route` never routes one out of the
operations epic. An intake item may be routed *into* it as a one-off
(`--epic operations`), so an operational problem captured by hand reaches the
queue through intake review.

### Proxy epics

A **proxy epic** is a same-org umbrella for the tasks that a development epic
in another org (its **primary**) has in this org. It is titled
`Epic (proxy): <owner>/<repo>#<N> — <primary title without "Epic: ">`, the
primary's ref first, so the title names the epic it stands in for. It is
labelled `epic` + `proxy` and homes in the public `<owner>/.github`: proxies exist only between public
repos. The link runs both ways, each side on a line alone on its line:

- the proxy's body carries exactly one `Primary: <owner>/<repo>#<N>` line,
  which counts only from a body the trust layer trusts (its author and every
  editor trusted): an untrusted body gives no link, and every tool that reads
  it stops on that proxy;
- the primary records each proxy in a comment, never its body, carrying
  `Proxy: <owner>/.github#<N>`. Only comments the trust layer trusts count
  (an author and every editor that hold a role of the right account type),
  so a forged or outsider-edited comment on the public primary counts for
  nothing. A proxy is never removed
  from the list: one created by mistake is closed and stays listed.

`vrg-epic-create --proxy-for` reuses an open proxy. When the primary's only
proxy is closed it refuses before any write, naming the proxy, and never
reopens it: a person may reopen it by hand, and a re-run then reuses it.

A missing, duplicated or malformed `Primary:` line, one naming an issue that
is not an epic, or a malformed trusted `Proxy:` line is an error in every tool
that reads them, never a skipped item. `vrg-epic-audit --epic` lists a
primary's proxy tasks beside its own and exits 1 when the two sides disagree,
and the org-level `vrg-epic-audit` reports every open proxy whose link is
broken.

A proxy is **not a development epic**. It lives as long as its primary, so
the event-driven rollup (`vrg-epic-rollup`) and the daily sweep's drift close
(`vrg-epic-audit --close`) never close it, the
[Documents section](#the-documents-section) audit skips it (its primary
carries the spec and plan), and the roadmap does not list it. It needs no
bookends, because the primary carries them.

A proxy's own org closes it: the daily sweep of its home
(`vrg-epic-audit --close`) closes a proxy whose primary is closed and which
has no open task. The primary's close counts only when its actor is trusted
in the primary's org (that org's own automation App included); an untrusted
close is a stop on that proxy alone, which is never closed. One that still
has an open task after its primary closed is reported and left open. The primary's rollup never closes its proxies, since
it runs in the primary's org.

Another org's epic tasks belong under that org's proxy, and hoshin's logbook
tasks under the hoshin epic, never under an ad-hoc epic. No marker or
filing-time guard enforces this; `vrg-epic-audit` reports an open ad-hoc task
that looks misplaced (a `Logbook:` title, or a body naming an epic in another
org) for a human to rule on. A task ruled standalone gets a trusted comment
with the line `Standalone-confirmed`, and the audit stops reporting it.

### Release groups

A **release group** is a set of tasks of one development epic (or of one
[proxy epic](#proxy-epics)) that must ship in one PR. The rules for batching
them are in [Git Workflow](../guides/git-workflow.md). A task in no group is
standalone. A group is recorded on the epic, and nothing about it is ever
written into a task body, so the record is the only source of membership:

- The record is a trusted comment on the epic, posted only by
  [`vrg-release-group`](../reference/cli-tools-overview.md#vrg-release-group).
  Its first line is `release-group G1 rev 3: <ref> <ref> <ref>`: a full
  snapshot of the members in build order, where the latest, highest
  revision wins. A mandatory `Reason:` line follows it.
- A group on a proxy epic is recorded on the proxy.
- Group IDs are per epic and are never reused, a dissolved group's included.
- A record edited after posting, two records at one revision, or an
  out-of-order revision is refused (the tools fail closed). The human deletes
  the bad comment in the web UI.

Every change goes through `vrg-release-group` (`list`, `set` and `dissolve`),
and every change needs a reason but no approval. Membership is open until the
group's batch starts. After that, a change stops for the human, and at a batch
stop it is made with `--at-batch-stop`. The group is frozen from `report-ready`
until its PR merges or is closed. A group ends only by a recorded dissolve.

Moving a grouped task is restricted. `vrg-epic-move` and `vrg-intake-route`
refuse to move a member of a group, and `vrg-gh issue transfer` refuses to
transfer one, naming the group, until a recorded change has removed it from
the group. A split of a grouped task (say, 13 into 13a and 13b) is one
recorded change: the sub-tasks are added and the original is removed, with its
reason. The sub-tasks of a grouped task ship in the one batch.

Detection is reported, never repaired. `vrg-epic-audit` reports a
`Release groups` section (split, closed unmerged, rule, edited, unreadable)
and exits 1 on any finding. The daily sweep (`vrg-epic-audit --close`) checks
the groups of every open development and proxy epic. `vrg-release` runs no
group check of its own.

### Epic categories

Every epic falls in one of four **categories**, and carries that category's
label, so one label filter in the GitHub UI shows each category:

| Category | Epics | Category label |
|---|---|---|
| Management | the intake, planning, deferred, hoshin and operations epics | `epic-management` |
| Ad hoc | each repo's ad-hoc epic | `ad-hoc` |
| Proxy | each [proxy epic](#proxy-epics) | `proxy` |
| Development | every other epic: planned with `epic-create`, closed by rollup | `epic-development` |

The category is derived from the labels and title the epic already has,
exactly as the tools tell the kinds apart; an archive is not an epic and has
no category. `ad-hoc` and `proxy` are both the marker the tools read and the
category label. `epic-development` and `epic-management` are **for display
only**: no tool reads them to decide behaviour or to find an epic, so a
missing or stray one changes nothing.

The tools apply the category label when they create an epic.
[`vrg-epic-create`](../reference/cli-tools-overview.md#vrg-epic-create)
derives it from the epic's other labels, adding `epic-development` to a plain
epic and `epic-management` to an intake, planning, deferred, hoshin or
operations one. It
refuses, creating nothing, a caller-given `--label epic-development` or
`--label epic-management` and labels that mark two categories at once (for
example `ad-hoc` and `proxy`). Every tool that creates a standing epic on
demand (for example through the `--epic` sentinels of `vrg-issue-create`)
adds `epic-management` when the new epic is an intake, planning, deferred,
hoshin or operations one, and nothing more to a new ad-hoc epic. An
existing standing epic is still found by its kind's own labels, so one without
`epic-management` is reused, never duplicated. A proxy keeps `epic` + `proxy`.

Epics created before the category labels existed are labelled once, by a
one-off deployment that also creates the two labels in every epic home with
`vrg-ensure-label --repo <home> --label <name>`, the form that creates one
registered label from the registry. Nothing checks the labels after that: an epic created
outside the tools, or whose label is removed by hand, stays unlabelled until
someone fixes it, which changes no behaviour.

### Chained epics

GitHub allows at most 100 sub-issues under one parent. An epic of any kind
grows past that as a **chain**: its **head** (the epic as created, the ref
everything names) followed by zero or more **continuations**, in order. Each
continuation is a native sub-issue of the container before it, in that
container's last slot, so a container holds at most 99 items and, when it is
not the last, exactly one continuation.

A continuation is an issue in the head's repo, labelled `epic` and
`continuation` and none of the head's kind labels, titled
`<head title> (continuation <k>)` with `k` from 2 (the head is container 1).
Its body says it holds the head's overflow and is managed by the tooling, and
carries two lines, each alone on its line:

```text
Continues: <owner>/<repo>#<head>
Container: <k>
```

The `Container:` line and the title's number are for display only: a
container's position is the native chain's, and nothing checks the number. A
continuation's kind is always its head's, and it is never a standing,
proxy or development epic in its own right: no lookup of a canonical epic by
label or title finds one.

**A continuation's ref means its head.** GitHub's UI shows a continuation as a
task's parent, so its ref gets copied into commands. Every command that takes
an epic ref (`vrg-epic-link --epic`, `vrg-epic-audit --epic`,
`vrg-epic-docs set --epic`, `vrg-epic-create --proxy-for`, `vrg-issue-create
--epic`, `vrg-epic-move --epic`, `vrg-intake-route`'s targets) resolves it to
the head and prints a line saying so:

```text
<continuation> is a continuation of <head>; using <head>
```

Every kind check then runs against the head.

**The readers answer for the whole chain.** An epic's children are its
chain's items, in container order, the continuations themselves left out; a
task's epic is the head of the chain it is linked in, whichever container
holds it. The rollup closes a development epic only when every item across
its chain is closed, and then closes the head first, then each
continuation; a continuation closing rolls nothing up on its own. A closed
item of a standing epic drains to its archive from any container, judged by
the head's title and kind.

**Trust.** A continuation is followed only when it carries the label, its body
passes the trust layer, its `Continues:` line names the head being walked,
and it is a native sub-issue of the container before it. Anything else is
**chain drift**: the reader stops with an error naming the container and the
rule it broke (`label`, `untrusted-body`, `continues-mismatch`,
`not-native-child` or `two-continuations`), and never guesses past it. A
continuation closed by hand in an open chain is not drift: its items are
still read. `vrg-epic-audit` reports every chain's drift in its **Chain
drift** section, and each closed continuation of an open chain as a note,
and `vrg-epic-audit --epic` counts an epic's containers in its `containers`
key.

**Orphaned continuations.** A continuation that is open but not reachable
from the head its `Continues:` line names (left by a writer that stopped
partway) is an orphan. A reader resolves an item in one to the head its
trusted `Continues:` line names and reports the drift, writing nothing.
Before the rollup judges an epic it adopts each orphan of the head that passes
the trust rules, linking it into the chain's last slot, and it refuses to
close the epic while an orphan it cannot adopt exists. The daily sweep adopts
the orphans of open heads the same way (see
[The chain heals](#the-chain-heals)). An orphan of a closed head is reported,
never adopted.

**First fit and rollover.** A link goes into the first open container, in
chain order, with fewer than 99 items, so a slot a drain or a move frees is
reused before the chain grows. Only when every container is full does the
writer roll over: it finds or creates the next continuation, links it into
the last container's last slot, then links the item. A development or proxy
epic's rollover prints, and comments on the head:

```text
epic <head> rolled over into continuation <continuation> at 99 children; consider splitting it
```

A queue's rollover prints `queue <head> rolled over into continuation
<continuation>; run epic-review <kind>`, and any other standing epic's a plain
`epic <head> rolled over into continuation <continuation>`.

**The depth limit.** Each continuation sits one level deeper than the
container before it, and GitHub nests sub-issues at most eight levels deep.
A link that would need a container past that limit is refused before
anything is created or linked:

```text
epic <head> cannot grow: <n> items in <k> containers, at GitHub's nesting limit of 8; split the epic
```

**Every writer goes through the chain.** `vrg-epic-link`, `vrg-epic-move`,
`vrg-issue-create`, `vrg-intake-create`, `vrg-security-record` and the ops
reports of unattended jobs link and move only by first fit across the chain,
so an item may land in a continuation. The closing line of the first four
then names it, as `under epic <head> (in continuation <continuation>)`. `vrg-epic-move` treats a
task linked anywhere in the target's chain as already there. The commands
that create an issue and then link it (`vrg-issue-create`,
`vrg-intake-create`, `vrg-security-record` and the ops reports) check the
chain's capacity first: a closed epic and the depth limit are refused before
anything is created, so no issue is left unlinked. If a link still fails
after the create, the command names the created issue; when the chain
refused it, the message says the issue is left unlinked and that
`vrg-epic-move` would be refused the same way, instead of suggesting it.

### Ad-hoc epic archiving

A live ad-hoc epic accumulates closed children forever, so its "what's in
flight" signal drowns in finished work. To keep the umbrella honest, closed
children are **continuously drained into per-quarter archives** — a live
ad-hoc epic ends up holding only its still-open children.

- **Archives** are titled `Archive (ad hoc): <repo> — <YYYY>-Q<n>` (the
  separator is a space, an em-dash `—`, and a space). They live in the same
  home as the live epic, `<org>/.github`, and carry the `archive` +
  `ad-hoc` labels. The `archive` label replaced the `epic` label these buckets used to carry (`ad-hoc`
  is kept), so terminal per-quarter buckets no longer clutter `label:epic`
  views; only the live `Epic (ad hoc): <repo>` epic keeps `epic` + `ad-hoc`.
- **Bucketing is by close quarter.** Each closed child is re-parented into the
  archive for the quarter of its `closedAt` timestamp (UTC), so the `YYYY-Qn`
  archive holds the ad-hoc work that *finished* in that quarter — not the work
  filed in it.
- **The live epic is never renamed, recreated, or closed.** It only loses its
  closed children to the archives; it stays the one perpetual umbrella per repo.
- **Only canonical per-repo ad-hoc epics are archived.** Both the batch drain and
  the on-close event path key on the repo named in the `Epic (ad hoc): <repo>`
  title, so a closed child always lands in *its own repo's* quarter archive, even
  though every ad-hoc epic is homed centrally in `.github`. A
  special-purpose `ad-hoc`-labelled epic whose title bare-name is a description
  rather than a real repo (e.g. a standing reliability collection) is **left
  untouched** — it is not treated as a drainable ad-hoc epic.
- **Past-quarter archives are closed; the current-quarter archive stays open.**
  A closed archive is a stable historical record; the current one keeps
  receiving this quarter's closures. A late straggler whose close-quarter
  archive was already closed is re-parented into it regardless.
- **Idempotent and dry-run by default.** Every step is check-before-act
  (archives are create-if-missing by exact title, an already-parented child is
  skipped, an already-closed past archive is skipped), so a run that dies
  partway is repaired by the next one. Empty quarters get no archive. A single
  drain creates **at most one archive per quarter** however many same-quarter
  children it moves, and if a duplicate archive ever exists the **oldest is
  reused** rather than the run failing on the ambiguity — so the drain is safe
  to re-run and self-heals.
- **The queue epics drain the same way.** Closed intake, planning and deferred
  items (dropped, split, planned) move into
  `Archive (intake): <name> — <YYYY>-Q<n>`,
  `Archive (planning): <name> — <YYYY>-Q<n>` and
  `Archive (deferred): <name> — <YYYY>-Q<n>` buckets (labels `archive` +
  `intake` / `planning` / `deferred`), so a queue's
  [chain](#chained-epics) holds only its open items and the slots its closed
  items free are reused before it grows. An archive bucket holds at most 95
  children; a full one rolls over to a new segment. Archives are not chained:
  a segment is a new top-level archive of its own, not a continuation, and no
  reader reads a quarter's segments as one list.

#### Running the drain

```bash
# Dry-run: report which closed children move to which quarter archive,
# which archives would be created, and which past archives would close.
vrg-adhoc-epic archive --repo <owner>/<repo>

# Apply the moves and closes.
vrg-adhoc-epic archive --repo <owner>/<repo> --apply

# Sweep across every repo in an org.
vrg-adhoc-epic archive --all-in <ORG> --apply
```

`--repo` targets a single repo; `--all-in <ORG>` sweeps every repo in the org,
each repo's ad-hoc epic in `<org>/.github`. Without `--apply` the command
mutates nothing.

#### Normalizing legacy archives

Archives created before the `archive`-label rename carry the old
`Epic (ad hoc): <repo> — <YYYY>-Qn` title and the `epic` label. `vrg-adhoc-epic
normalize` converts them in place to the current form — retitling to
`Archive (ad hoc): …`, adding `archive`, and removing `epic` (keeping `ad-hoc`):

```bash
# Dry-run: list every legacy-form archive that would be converted.
vrg-adhoc-epic normalize --all-in <ORG>

# Apply the conversions.
vrg-adhoc-epic normalize --all-in <ORG> --apply
```

It scans `<org>/.github`, the home of every repo's archives, and it converts
both open and closed archives. It is **idempotent** — an
already-converted archive is new-form and is skipped — so it is safe to re-run
and doubles as a straggler net. The creation path is also self-healing: the next
time the drain touches a quarter whose archive is still in legacy form, it heals
that archive in place rather than minting a duplicate, so there is no ordering
hazard between the code landing and this sweep running.

#### Automation (no new schedule)

Two existing call sites keep archives current with no dedicated cron:

- **Steady state — on close.** When a child of a *live* ad-hoc epic closes, the
  `issues.closed` rollup path (`vrg-epic-rollup`) archives just that child into
  its close-quarter archive. A child whose repo is archived is read-only, so
  the rollup leaves it where it is, says so, and succeeds.
- **Backstop + backfill.** The daily `vrg-epic-audit --close` sweep runs the
  org-wide drain for every standing kind (ad-hoc, intake, planning,
  deferred, hoshin, operations): it
  distributes any backlog the steady-state path missed and closes past-quarter
  archives. This is the same trusted sweep that closes other
  provably-complete drift, so it is allowed to mutate under the scheduled
  automation signal.

### Creating an epic (the `epic-create` workflow)

Non-trivial work starts with the `epic-create` workflow — the **default entry
point**, since a solution worth designing is worth tracking rather than
brainstorming and walking away. Every run is tracked in a **planning item** (see
[Planning](#planning)): `epic-create <issue>` starts or resumes a planning item
(an intake item is first routed to planning), a free-text idea first becomes a
new planning item, and a bare `epic-create` summarizes the planning queue and
asks which one to work on. `epic-create` is the **outer** orchestrator: it
runs the whole design pipeline as nine checkpointed **stages**. It creates the
epic's opening bookend (below) before the design, and its closing bookends with
the plan's tasks:

1. `bootstrap` — before any design work, create the epic's skeleton in its
   [home](#epic-home-the-orggithub-rule): the epic, its docs-first
   documentation task, and its [Documents section](#the-documents-section)
   (`vrg-epic-docs set --epic <ref>`, all three entries `pending`).
2. `brainstorm` — `superpowers:brainstorming` explores intent, one question at
   a time (**interactive**); then `spec.md` is committed and the epic body is
   written from it.
3. `spec-pushback` — **spec pushback rounds**: `paad:pushback` on the spec.
4. `spec-review` — human review of the spec.
5. `plan` — `superpowers:writing-plans` → `plan.md` (**automated**: one pass,
   no gating).
6. `plan-pushback` — **plan pushback rounds**: `paad:pushback` on the plan,
   with the spec as context.
7. `alignment` — **alignment rounds**: `paad:alignment` on the spec and the
   plan, which may change either.
8. `file-tasks` — file the plan's tasks, linked under the epic, with the
   closing bookends: the documentation-review sweep and the terminal
   **retrospective** (see the bookend convention below). Each task carries a
   `Plan task: <id>` key line (`doc-review` and `retrospective` for the
   bookends).
9. `docs-pr` — one docs PR (spec + plan) that closes the docs-first task. At
   its handoff, `vrg-epic-docs set --epic <ref> --spec epics/<N>-<slug>/spec.md
   --plan epics/<N>-<slug>/plan.md` turns the spec and plan entries into links.

**The run is checkpointed and resumable.** The stage checklist is a block in
the planning item's body, written only by
[`vrg-checkpoint`](../reference/cli-tools-overview.md#vrg-checkpoint). Each
stage makes its work durable, posts its progress comment and ticks its box as
its last write, then pauses with the `/clear` and `epic-create <planning item>`
commands ready to paste. A fresh session resumes at the first unticked stage
with no decision lost and nothing created twice; the `Plan task:` keys let a
re-entry into `file-tasks` file only the tasks still missing. A checklist that
a tooling release changed under a run (**skew**) is shown to the human and
rewritten with `vrg-checkpoint reconcile`, never remapped silently. A run
**already in flight** when the checklist was introduced is adopted: the stages
its evidence shows done are proposed, and the human confirms the ticks. An
early exit from `brainstorm`, and `epic-review planning`'s defer or drop of an
item whose skeleton exists, first **abandons the skeleton**: the epic and its
documentation task are closed as not planned, the unused docs worktree is
removed and the checklist is reset, so a revived item starts afresh. The
[`epic-create` skill](https://github.com/vergil-project/vergil-claude-plugin/blob/develop/skills/epic-create/SKILL.md#stages)
holds each stage's evidence and re-entry rules.

The **interaction doctrine** governs the pipeline: `brainstorming` is
interactive, `writing-plans` is automated, and design review (the
`spec-pushback`, `plan-pushback` and `alignment` stages) runs in **human-gated
rounds**. Each round is a fresh, review-only subagent
that reviews the whole document. The main session walks the human through the
round's findings one at a time, records the round as a comment on the planning
item, and the human decides every finding and whether to run another round.
Brainstorming gates **only** on judgment calls that materially affect the
outcome; minor, obvious corrections are batched into a single end-of-stage
"correct me if I'm wrong" review rather than gating each one. The goal is to
front-load analysis so implementation runs near-automated. If the design
collapses to a single-PR change, the skeleton is abandoned and the work is
filed as one task under an existing finite epic or the target repo's ad-hoc
epic. The full doctrine lives in the `epic-create`
skill (`vergil-claude-plugin`), and the rules for the design-review rounds are
mode 1 of the
[paad review doctrine](https://github.com/vergil-project/vergil-claude-plugin/blob/develop/docs/paad-review-doctrine.md#2-mode-1-human-gated-design-review).
How the workflow uses paad, and
every place it deviates from the paad authors' recommendations, is recorded in
the [paad usage policy](https://github.com/vergil-project/vergil-claude-plugin/blob/develop/docs/paad-policy.md).

Each implementation task then runs through the `issue-implement` skill, which
implements the issue, validates it green and hands the PR off with
`report-ready`. The design-review rounds need paad's unattended
runner, `paad:paad-delegate`, which comes with the installed paad plugin
([paad-policy §10](https://github.com/vergil-project/vergil-claude-plugin/blob/develop/docs/paad-policy.md#10-paad-from-the-fork)).

A plan is edited freely until its first task ships; from then on it evolves
append-only, each change logged as a dated what/why entry in an `## Evolution
during execution` section at the bottom of `plan.md`, while the epic's
sub-issues stay the live task list. The
[`epic-implement` skill](https://github.com/vergil-project/vergil-claude-plugin/blob/develop/skills/epic-implement/SKILL.md#1-reconstruct-state-from-github-starting-at-the-epic-issue)
owns that rule.

### The bookend convention

**An epic is never closed until you have decided what comes next AND confirmed
the docs reflect what changed.** Almost no real problem is fully resolved by one
epic — you deliver a completed subset and acknowledge the follow-on. Epic work
runs through a **three-skill lifecycle**, each with a distinct cardinality:
`epic-create` (**once** — open the epic) → `epic-implement` (**N times** — drive
the tasks, pausing and resuming as blockers allow) → `epic-retrospective`
(**once** — the terminal finishing gate). So every epic carries fixed bookends:

- **Opening bookend — documentation.** A docs-first task carrying the epic's
  spec and plan, born from planning; it lands before the implementation tasks.
- **Closing bookends — ordered:**
  1. **Documentation-review sweep** (runs first) — verify the shipped work is
     fully reflected in the human-facing docs across every repo the epic touched;
     it spawns per-repo doc tasks where other repos' docs need work.
  2. **Retrospective (terminal — the final gate)** — a mandatory, **single**,
     backward-looking record that partners the spec and plan
     (`epics/<N>-<slug>/retrospective.md`), so a later reader follows
     **spec → plan → retrospective**. Authored with `epic-retrospective`, whose
     preflight refuses to run until every other child of the epic is closed; its
     docs PR **closes the epic**.
- **Follow-on brainstorm — semi-optional.** Reviewing what shipped and
  brainstorming the follow-on epic(s) is a **forward-looking** concern that **no
  longer defines the end of an epic**: plan it as a task, filed in
  `file-tasks` with the plan's other tasks, only when a known enabling chain
  already exists when the epic is planned; otherwise accrue it during
  implementation or skip it. Its outcomes are recorded in the retrospective. A brainstorm that
  is ready before its epic finishes moves to the planning queue with
  `vrg-intake-route <ref> planning`, which records the hand-off on the epic.

The bookends need no new closing mechanism — they ride the existing rollup. A
finite epic rolls up only when every child is closed, and the retrospective is
the last to close, so it **naturally gates closure** as the final bookend. The
convention is mechanized as prose in the `epic-create` / `epic-retrospective`
skills (`vergil-claude-plugin`), not in rigid tooling, because the retrospective
and any follow-on are inherently agentic judgment.

### The Documents section

Every epic body opens with a **Documents** section that links the epic's spec,
plan and retrospective, or says why one does not exist. Hidden markers wrap it
so tools can find and replace it:

```markdown
<!-- vrg-epic-docs -->
**Documents**

- Spec: [`epics/819-epic-docs-links/spec.md`](https://github.com/vergil-project/.github/blob/develop/epics/819-epic-docs-links/spec.md)
- Plan: [`epics/819-epic-docs-links/plan.md`](https://github.com/vergil-project/.github/blob/develop/epics/819-epic-docs-links/plan.md)
- Retrospective: pending
<!-- /vrg-epic-docs -->
```

- **Position:** the section is the first thing in the body; the rest of the
  body follows it unchanged.
- **Three entries,** always in the order Spec, Plan, Retrospective, each a
  link or a note.
- **Links:** the link text is the document's repo-relative path, or
  `<repo>/<path>` for a document in another repo of the same org. The target is
  a `blob` URL on that repo's default branch, queried from GitHub. Nothing is
  linked across orgs. The links are for display only: `vrg-epic-docs set` takes
  only the fixed `epics/<N>-<slug>/<kind>.md` path of the epic's own number, in
  its home repo, and the design sources are read from the home's tree (by
  [`vrg-design-sources`](../reference/cli-tools-overview.md#vrg-design-sources)),
  never from these links.
- **One writer:** only [`vrg-epic-docs`](../reference/cli-tools-overview.md#vrg-epic-docs)
  writes the section, never a hand edit, so its format lives in one place.
- **Scope:** every epic except the standing epics (ad hoc, intake, planning,
  deferred, hoshin, operations, and the retired `standing` label or `Epic (standing):` title),
  [proxy epics](#proxy-epics) (their primary carries the documents) and
  `[archived]` epics. Task issues have no section.

**Entry rules.** An entry is a link when the document exists. Otherwise its
note comes from the epic's state, reading the rows top to bottom; the first
that matches decides:

| Epic state | Document missing | Entry |
| --- | --- | --- |
| open | any | `pending` |
| closed as not planned | any | `not written (closed as not planned)` |
| closed, created before 2026-07-12 | spec or plan | `not written (predates the spec and plan convention)` |
| closed, created before 2026-07-27 | retrospective | `not written (predates the retrospective convention)` |
| closed, otherwise | any | `not written` |

The two dates mark when the spec-and-plan convention and the retrospective
bookend began, fleet-wide. Both compare the epic's **creation** date, so an old
epic that stayed open past a cutoff still predates it. An open epic says
`pending` even for a document it may never get; the entry is settled when the
epic closes. A missing document is never written after the fact: the note is
the record.

**When it is written.** The skills write the section at PR handoff, not after
merge, so a new link returns 404 until its PR merges:

| Moment | Who | Change |
| --- | --- | --- |
| Epic created | `epic-create` | Section added, all three `pending` |
| Docs PR handed off | `epic-create` | Spec and plan become links |
| Retrospective PR handed off | `epic-retrospective` | Retrospective becomes a link |

An epic closed without a retrospective keeps a `pending` entry, which the
[audit](#compliance-invariants) reports; `vrg-epic-docs backfill` settles it by
the entry rules. The backfill also brings existing epics into line: it finds
each epic's documents, keeps every link already written, and removes
hand-written `Documents:`, `Spec:`, `Plan:` and `Retrospective:` lines.

### Epic home (the `<org>/.github` rule)

Every repo homes its epics and queues centrally in the org's `.github`. An
owner with **no** `.github` at all (typically a personal account) has no
home: the tools refuse up front, naming the `<org>/.github` repository to
create. Only GitHub's "repository does not exist" answer counts as no
`.github`; any other failure to check for it is an error.

Ad-hoc epics follow the same rule — `Epic (ad hoc): <repo>` lives in the
org's `.github`.

### Compliance invariants

`vrg-epic-audit` reports (read-only) any drift from the model:

- **Epics live in `.github`.** An open `epic`-labelled issue outside `.github`
  is a violation.
- **No stray `.github` issues.** The epic home holds only epics, the
  `archive`-labelled per-quarter buckets, and issues linked under an epic —
  managed tasks and intake/planning/deferred items alike; any other open issue
  there is a
  stray.
- **An epic is never closed while a child is open.** A closed finite epic with an
  open child is a violation (perpetual standing epics are exempt — they never
  roll up; their closed children are drained into per-quarter archives
  instead, see [Ad-hoc epic archiving](#ad-hoc-epic-archiving)). It is
  reported for a human; neither the audit nor the sweep reopens the epic.
- **Closed is closed.** No tool reopens a closed epic. Linking a task under a
  closed epic (`vrg-epic-link`, `vrg-issue-create`, `vrg-intake-route` and the
  orphan pass alike) is refused, naming the epic; `vrg-issue-create` refuses
  before it creates the issue. A missing standing epic is created on demand,
  but when the only one with its title is closed the command refuses, naming
  it, and never reopens or replaces it. A person may reopen a closed epic by
  hand.
- **Every issue has an epic parent** (the
  [invariant](#the-invariant-every-issue-belongs-to-an-epic)). The audit lists
  each **orphan** — an open issue in a managed repo (non-archived, with a
  `vergil.toml`) that is not a legitimate top-level kind and has no epic parent —
  together with the intake epic it would be attached to. It also lists issues
  still carrying the retired `triage` / `idea` / `research` labels, and issues
  parented only by a body `Parent:` line.
- **An archive stands top-level, labelled `archive`.** An open archive (an
  `archive` label, or a stamped `Archive (<kind>): <name> — <YYYY>-Qn` title)
  with a native parent, one whose stamped title lacks the `archive` label, or
  one labelled `archive` whose title is not stamped, is reported for a human
  to unlink, relabel or retitle. An archive under a queue epic is counted
  there as a queue item, and one without the label or the stamped title is
  out of the drain's reach. The orphan pass recognises an archive by its title too, so it
  never attaches one that has lost its label.
- **Every epic links its documents.** Every epic in the home, open or closed,
  except the standing and `[archived]` epics, has a well-formed
  [Documents section](#the-documents-section): both markers, the heading, and
  exactly the three entries, each a link or a note. On a **closed** epic no
  entry reads `pending`, and every link names a file that exists on its repo's
  default branch. An open epic's links are not checked, since a link written at
  handoff resolves only once its PR merges. `vrg-epic-docs` settles each
  finding; the audit never edits a body.

#### The orphan pass (auto-heal)

`vrg-epic-audit --close` — run daily by the scheduled `ops-epic-sweep` workflow
as the verified automation identity, or by a human outside GitHub Actions —
follows its drift closes and drains
with an org-wide **orphan pass**, in order:

1. **Nativize** body-only `Parent:` links into native sub-issue links, so every
   consumer reads the same parent. A `Parent:` line counts only from a body
   the trust layer trusts: one in an untrusted body is reported on stderr,
   metadata only, and never nativized, so its issue is an orphan.
2. **Strip** the retired `triage` / `idea` / `research` labels from every open
   issue (its parent is left alone).
3. **Attach** every orphan to its home's intake epic (creating it if absent).
   Placement is intake review's job, not the sweep's. An orphan an outsider
   opened is reported and never attached.

An issue whose body the trust layer cannot read in full is a stop on that
issue alone: it is neither nativized nor attached, the rest of the pass runs,
and the run exits 1. So is an issue whose epic is closed (a `Parent:` line
naming a closed epic, or a home whose only intake epic is closed): it is named
on stderr with that epic and left unlinked, the epic is never reopened, the
rest of the pass runs, and the run exits 1.

The pass is idempotent and never closes an item. Every link goes into the
epic's chain by first fit (see [Chained epics](#chained-epics)), so a full
queue epic never stops the pass. The cap of 95 open items is the signal to run
intake review: an intake queue that holds 95 open items or more once the pass
is done is a report line, not a failure:

```text
intake queue <head> holds <n> open items; run epic-review intake
```

A link into a closed queue epic is refused: the item is named on stderr with
the refusal, the rest of the pass runs, and the run exits 1. The same pass,
dispatched once by hand through `ops-epic-sweep`'s `workflow_dispatch`, is the
one-time migration of an org's existing backlog.

#### The chain heals

Before its drains and the orphan pass, `vrg-epic-audit --close` closes each
rolled-up epic and each finished proxy with its whole chain, head first, then
heals the chain drift of the home's epics:

- **A full tail with no continuation** (two writers took its last slot): one
  item moves into a new continuation, which is linked into the freed slot.
- **Two continuations under one container**: the lower-numbered is kept, the
  other's items move into it, and the other is unlinked and closed as not
  planned.
- **A closed epic with an open continuation** (a close stopped partway, or a
  close by hand): the open continuations are closed. Closing is not a reopen.
- **An orphaned continuation of an open epic**: it is adopted into the
  chain's last slot, then the rollup runs again for the epic, since an item
  that closed inside the orphan fired no rollup the epic could see.

Each heal is listed under **Chains healed**. An orphan of a closed epic is
never adopted, and a broken chain rule is never guessed past: each is listed
under **Needs a human**, named on stderr, and the run exits 1 once every pass
has run. So is a heal that fails. A closed continuation in an open
chain is listed under **Chain notes**. Each open development or proxy epic with
a continuation is listed under **Chained epics**, every run, as a prompt to
consider splitting it; it is not a failure.

#### The security-records pass

The scheduled sweep does not run the security-records pass:
`vrg-epic-audit --close` makes no security-advisory call, so the sweep's org
ops App needs no Repository security advisories access (see
[Identity architecture](../guides/identity-architecture.md)). The pass is
`vrg-security-record sync`, which the human or the user agent runs over the
draft advisories in the org's `.github`, under an identity that holds
Repository security advisories: Read and write (see
[Security Records](../guides/security-records.md#managing-a-record-through-its-issue)).
`vrg-finalize-pr` also syncs, by the same rules, the advisories of the
`security` issues a merged PR closes.

- **State sync.** Each paired advisory follows its `security` issues: closed
  once every issue it tracks is closed as completed and none is a queue item,
  a draft while any is open. The pass only moves an advisory between `draft`
  and `closed`, and never touches an unpaired external report.
- **Close guard.** An advisory whose tracked issues are all closed stays
  `draft` while any of them is a queue item (live or archived) or was closed
  with a reason other than completed. Each one is reported on a `held:` line,
  counted apart from broken pairs; a hold waits on a human step and does not
  fail the pass (see
  [Security Records](../guides/security-records.md#managing-a-record-through-its-issue)).
- **Consistency check.** It reports broken pairs (a `security` issue with a
  missing or wrong advisory reference, or an advisory whose tracking lines are
  missing or do not point back) and does not repair them. Any broken pair, or
  an issue parent the guard could not read, makes `sync` exit 1, after it has
  synced the rest.

Its output names only GHSA IDs, issue refs, labels and states, never advisory
text. `vrg-security-record sync --dry-run` and the read-only `vrg-epic-audit`
preview the same pass without changing any state. Nothing runs it on a
schedule, so advisory states lag their issues until someone runs it.

## Intake, planning and deferred queues

Not every capture is ready to be built. Work flows through **standing queues**
before it is ready — **intake → planning → ready** — and an evaluated item that
is not ready yet waits in a third queue, **deferred**, until its revival
conditions are met. The queue an item sits in is simply its parent epic (see
[Standing epics](#standing-epics)). There are no kind labels and no other
states.

| Queue | Holds | Reviewed by | Leaves by |
|---|---|---|---|
| **Intake** | captured, unreviewed items and every orphan the sweep finds | `epic-review intake` | drop, defer, one-off, split, or to planning |
| **Planning** | items that need a full epic | `epic-review planning` prunes it; the human picks an item and expands it with `epic-create` | planned (closed as "planned as #N"), defer, drop, or one-off |
| **Deferred** | evaluated items parked until their `Revisit when:` conditions are met | `epic-review deferred` | revive (to intake, to planning, or one-off), drop, or split; a refresh re-defers in place |

Except for a planned item, which `epic-create` closes, every move out of a
queue is applied with [`vrg-intake-route`](#routing-vrg-intake-route); the
`epic-review` skill
(`vergil-claude-plugin`) presents items in small batches with a recommended
route and takes one human confirmation per batch.

### Capture: `vrg-intake-create`

Capture has near-zero friction: a one-line "don't forget X" is a valid intake
item, with no category to choose. Create one with the sanctioned tool (the
`intake-capture` skill drives it):

```bash
vrg-intake-create --title "<what>" [--body TEXT | --body-file PATH]
```

The issue is filed in the current repo's queue home, `<org>/.github` (override
with `--repo`), and is linked under that home's intake epic as it is created; there is no unlinked
path.

### Viewing the queues: `vrg-queue`

```bash
vrg-queue intake    # open intake items, oldest first
vrg-queue planning  # open planning items: waiting / in-progress / ready-to-close
vrg-queue deferred  # open deferred items, least recently deferred first
vrg-queue           # all three queues, in that order
vrg-queue adhoc     # open tasks under every live ad-hoc epic, by repo
vrg-queue hoshin    # open tasks under the org's hoshin epic
vrg-queue operations # open ops issues of every Vergil org, failing first
```

It defaults to the current org's `.github` queues; `--repo <owner>/<repo>`
selects that repo's org's queues (and narrows `adhoc` and `hoshin` to the
repo), and `--json` emits machine-readable output. It is read-only.

Planning and deferred items show their [epic size](#epic-size) (`M/14`, `?` unsized, `!` in
error). `vrg-queue planning --sort size` (or `tasks`) puts the small end of the
planning queue first, and `--size S,unsized` filters it; an item in error is
always listed. The run exits 2 when every queue was read but an item's sizing
is in error, naming each on stderr, and 1 when a queue could not be read or
the command line is invalid. The
[CLI reference](../reference/cli-tools-overview.md#vrg-queue) gives the
details.

`vrg-queue adhoc` lists the open tasks under every live ad-hoc epic, grouped by
repo, each with a state: **ready**, **blocked** (an open `Blocked-by:`
dependency or native blocked-by relationship) or **in-flight** (an open PR, a ready record, a branch, a
worktree, a merge review or a batch marker already exists for it). It is not a
review queue, so a bare `vrg-queue` never shows it; it appears only when
named. Its in-flight marks are read from each repo's main clone, found under
the repo roots: `--root DIR` (repeatable) names them, and the platform's roots
are the default. `--repo` narrows the list to that repo's own ad-hoc epic. The [CLI reference](../reference/cli-tools-overview.md#vrg-queue)
gives the line format, the marks and the dispositions.

`vrg-queue hoshin` lists the open tasks under the org's
[hoshin epic](#standing-epics), the `Logbook:` tasks `/vergil:hoshin` files,
with the same lines, states and marks as `vrg-queue adhoc`. Its home is always
the org's `.github`, and the epic is looked up, never created: an org with
none gives an empty list. With `--repo`, only the epic's tasks in that repo
are listed. Like `adhoc`, it appears only when named. It is the listing for
`/vergil:hoshin`'s stale-task check. With `--json` it prints an object,
`{"tasks": [...], "owned_repos": [...]}`: the tasks, and the repos the fleet
owns through a coordinated release, each with its staleness. The
[CLI reference](../reference/cli-tools-overview.md#vrg-queue) gives the fields.

`vrg-queue operations` lists the open ops issues under each Vergil org's
operations epic (failing first, newest report first), the hand-filed items
under it, and the flags a human must look at (an edited, duplicate, unlinked,
untrusted or unread issue, or an org with no single operations epic), for
every org of the trusted-authors configuration or, with `--repo`, that repo's
owner alone. It needs no current repo, is not a review queue so a bare
`vrg-queue` never shows it, and is the listing `epic-review operations`
reviews. Its `--json` object is printed even on exit 1. The
[CLI reference](../reference/cli-tools-overview.md#vrg-queue) gives the fields.

### Routing: `vrg-intake-route`

Intake is reviewed oldest first, in small batches (`epic-review intake`).
For each item the reviewer checks its current state and recommends a route; the
human confirms the batch; the route is applied with `vrg-intake-route`, which
owns the mechanics so nothing is hand-rolled. The same tool applies the
planning and deferred reviews' decisions. From intake:

| Route | Command | Effect |
|---|---|---|
| Drop | `vrg-intake-route <ref> drop --reason TEXT` | Comment the reason and close (not planned). Closed is archived and stays searchable. |
| Defer | `vrg-intake-route <ref> defer --reason TEXT --revisit-when TEXT [--date YYYY-MM-DD]` | Move the item into the deferred queue with a dated record of why it waits, when to look again, and where it came from. |
| One-off | `vrg-intake-route <ref> one-off --repo OWNER/REPO [--epic REF]` | Move the item into its target repo and link it under that repo's ad-hoc epic (default) or a named epic. |
| Split | `vrg-intake-route <ref> split --into REF [--into REF …] --reason TEXT` | Comment links to the replacement tasks (already created with `vrg-issue-create`), then close. |
| To planning | `vrg-intake-route <ref> planning [--tasks N [--confidence high\|med\|low] --reason TEXT]` | Reparent from the intake epic to the planning epic of the same queue home, and with `--tasks` and `--reason` record its [epic size](#epic-size) in the same step. An item in a member repo is first moved into the org's `.github` repo, where the planning epic lives, so the docs PR can close it (the move is a transfer, or a recreate when GitHub refuses it; an item carrying an `epic-size:*` label is refused instead, since a recreate copies no comments and would lose its sizing record). A member-repo item already in the planning epic is moved the same way and stays under it; an item already in `.github`'s planning epic is refused. |

A move **transfers** the issue, keeping its history; if GitHub refuses the
transfer, the item is recreated in the target repo with a link back and the
original closed with a pointer. Either way the resulting issue is re-linked under
its new parent. The item is unlinked from its queue epic before the transfer,
so the transfer has no old link to carry back. The route confirms the new link
from the target epic's sub-issue list as well as the issue's parent field. If
the target epic does not list a moved item, or a queue epic still does,
re-running the same one-off on the moved issue, with its own repo as `--repo`,
links it under the target epic first and only then removes the stale queue
listing. The re-run looks only at the queue epics of the moved issue's queue
home and of its org's `.github`; for a stale listing anywhere else, the
failure names the epic to remove it from in the GitHub UI.

An ad-hoc task can also leave its ad-hoc epic. One found too big for one PR
goes straight to planning with `vrg-intake-route <ref> planning`, which takes
the same optional sizing as from intake; one that cannot move yet is
deferred. Either route is refused while an open PR would close the item, since
that PR could no longer be submitted.

A route is refused when the item's container epic does not allow
it (see [`vrg-intake-route`](../reference/cli-tools-overview.md#vrg-intake-route)
for the route table), and for a cross-org target.

A `security` item keeps its advisory links through every move. On a recreate,
every advisory the item names is retargeted to the copy **before** the
original closes (a failure stops the route and leaves the original open); on a
transfer, every advisory is retargeted after the move. A split retargets an
item's one advisory to the new tasks **before** the original closes; a split
of an item naming several advisories is refused before any change, since which
advisory goes to which task can't be inferred (see
[Security Records](../guides/security-records.md#when-the-issue-moves)).

### The deferred queue

Deferring parks an item that was evaluated but cannot move yet — it waits on
an upstream release, another issue, a date, or capacity. It is a queue of its
own, apart from intake and planning, so neither queue fills up with items
nobody can act on, and so every parked item says what would bring it back.

**Only container-epic items can be deferred.** An item under an intake,
planning or ad-hoc epic can be deferred (an already-deferred item can be
refreshed). A task in a development (finite) epic cannot: deferring one task
would in effect suspend its whole epic, so the tool refuses it, naming the
parent. A planning item is refused while any of its development epics is open:
one an `Epic:` marker in its comments names, or one whose body carries a
`Planning:` line for it. Once every such epic is closed, nothing is left to
orphan and the item can be deferred. An ad-hoc item is refused while an open
PR would close it by a reference the trust layer counts: a closing line in a
trusted body, or a hand link by a trusted account, in the item's own repo. A
reference an untrusted body or link made is reported and does not hold the
route.

**Every deferral records why, and what to check.** `--reason` and
`--revisit-when` are both required:

```bash
vrg-intake-route <ref> defer --reason "<why now is not the time>" \
  --revisit-when "<what to check to know it can come back>"
```

The tool moves the item under its queue home's deferred epic (removing a
planning item's `in-progress` label) and posts the record:

```text
Deferred <YYYY-MM-DD>: <reason>
Revisit when: <conditions>
Deferred from: <owner>/<repo>#<N>
```

`Deferred from:` names the container epic the item left. `Revisit when:` is free
prose — a date, an event ("`<owner>/<repo>#<N>` merges", "Zensical 1.0
ships"), or both — written so a later review can actually check it. `--date
YYYY-MM-DD` stamps an original deferral date instead of today. Running `defer`
on an item already in the deferred queue is a **refresh**: a new dated record
and no move, carrying forward the `Deferred from:` line of the latest record
that has one (or saying it has none to carry).

**Bringing it back.** `epic-review deferred` lists the queue with
`vrg-queue deferred` (least recently deferred first), checks each item's
conditions against their real sources, and recommends one outcome:

| Outcome | Command |
|---|---|
| Keep | none — the conditions are not met yet |
| Refresh | `vrg-intake-route <ref> defer --reason TEXT --revisit-when TEXT` |
| Revive to intake | `vrg-intake-route <ref> intake` |
| Revive to planning | `vrg-intake-route <ref> planning [--tasks N [--confidence high\|med\|low] --reason TEXT]` (or `epic-create <ref>`, which does this first); a sized item keeps its [epic size](#epic-size), and `--tasks` re-sizes it |
| Revive as a one-off | `vrg-intake-route <ref> one-off --repo OWNER/REPO [--epic REF]` |
| Drop | `vrg-intake-route <ref> drop --reason TEXT` |

A deferred item can also be split (`split --into REF … --reason TEXT`). An
item enters and leaves the deferred queue **only** through `vrg-intake-route`:
`vrg-issue-create` and `vrg-epic-move` refuse the deferred epic, so no item is
deferred without its record and none is revived silently.

### Planning

A planning item records its own epic-creation process: `epic-create` always
works through one, and posts progress comments (what is done, what is blocked,
where to resume) so a session can pause and pick up days later. Three states,
nothing more:

| State | Representation |
|---|---|
| Waiting | Open under the planning epic, no `in-progress` label |
| In progress | Open under the planning epic, `in-progress` label; detail in the latest progress comment |
| Completed | Closed — "planned as #N", or with the reason it is not worth doing |

Progress comments carry machine-readable marker lines — `Epic: <ref>`,
`Docs task: <ref>`, and `Tasks filed: yes` (the latest of each wins) — and the
epic body gains a `Planning: <ref>` line. `vrg-queue planning` reports an item
**ready to close** once it is `in-progress`, all three markers are present, and
the docs task is closed (its spec + plan PR merged). One hold rule, which
fails closed, keeps a planning item **held** at in-progress, with a `held:`
note in place of `ready-to-close`:

- while any security advisory still tracks it, until `epic-create` retargets
  each such advisory to the task or tasks that fix it; or
- while it carries the `security` label and its body names an advisory that
  cannot be read (the advisory listing does not return it): a missing advisory
  is never read as "not tracking".

A `Security advisory:` line on an item without the `security` label, with no
advisory tracking it, is a broken pair: the note reports it and the item is
not held. Never close a held item by hand. Its advisories do not close with
it: `vrg-security-record sync`'s close guard keeps each one `draft` while an
issue it tracks is a queue item, and reports it on a `held:` line. But they
are left tracking a closed planning item instead of the work that fixes them
(see
[Security items in planning](../guides/security-records.md#security-items-in-planning)).

**The docs PR closes the planning item.** When `vrg-submit-pr` opens the PR of
an epic's documentation task, it adds a `- Planning issue: Closes <ref>` line
for the planning item to the PR body, so merging the spec and plan also closes
the planning item. Nothing has to come back to close it later. The tool finds
the item from the epic body's `Planning:` line, and treats the PR's issue as
the docs task only when the item's latest trusted `Docs task:` marker names
it. Routing an item to planning moves a member-repo item into `.github` first,
so the item is in the docs PR's repo. An item routed before that change still
sits in its member repo, and the PR cannot close it; it is closed by hand. The
tool adds the line only when the item is in the PR's own repo, is open, is
under the planning epic, and is not held under the planning view's hold rule
above (an advisory that tracks it, or one it names that cannot be read).
Otherwise it prints
the reason and leaves the item open. A batch PR never closes a planning item.
The line does not begin with the keyword, so the PR is not read as a batch PR
(see the
[`vrg-submit-pr` reference](../reference/dev/submit-pr.md#the-planning-issue-of-a-docs-task)).

`epic-review planning` only prunes the planning queue; it never picks what to
plan next. It checks that each item is still valid and still needs a full epic,
and leaves it in the queue, defers it, drops it, or routes it as a one-off when
it is small enough for a repo's ad-hoc epic. Items that `epic-create` is
expanding are only shown, never resumed. A `ready-to-close` item that nothing
closed (one from before the docs PR closed its planning item, or one whose docs
PR did not carry the close) is closed as completed with the comment
`Planned as <epic ref>`, and its `in-progress` label is removed. The review
refuses to close one whose epic was closed as not planned (abandoned): that
item is not planned, whatever its markers say, and needs planning again. Which
item to expand next is the human's choice, made by running `epic-create` on it;
pick only what will be implemented soon, since a plan left sitting goes stale.

#### Epic size

Every planning and deferred item can carry an **estimated epic size**: how big
its epic would be once `epic-create` expands it, counted in tasks (bookends and
operational tasks included). It is a reading aid for choosing what to plan
next, so the small end of the queue can be found and planned in a sitting. The
task count is the estimate, and the size is derived from it:

| Label | Estimated tasks |
|---|---|
| `epic-size:S` | 1–9 |
| `epic-size:M` | 10–19 |
| `epic-size:L` | 20–39 |
| `epic-size:XL` | 40+ |

The size is recorded twice, by one command: the `epic-size:<X>` label, which
issue lists and filters read, and a dated sizing comment with the task count,
a confidence and a one-line reason. The latest sizing comment is the current
estimate and the earlier ones are its history.

```bash
vrg-intake-route <ref> size --tasks N [--confidence high|med|low] --reason TEXT
```

`size` is allowed from planning and deferred only, and neither moves nor
closes the item; the planning route takes the same options to size an item on
its way in. Only sizing comments the trust layer trusts, by
[trusted authors](../guides/account-setup.md#trusted-authors) with the right
account type and edited only by trusted authors, count. When the
label and the latest sizing comment disagree, one is missing, the item has
several size labels, its label names an unknown size (such as
`epic-size:XXL`), or the comment is malformed, the item's sizing is in
error: `vrg-queue` shows it as `!` and names the problem, and re-running `size`
with the right estimate repairs it. A one-off ends the estimate: the route
removes the size labels and posts a `Size cleared <YYYY-MM-DD>: …` marker,
after which earlier sizing comments no longer count. `epic-review` sizes the
items it routes to planning and the unsized ones it reviews there; see
[`vrg-intake-route`](../reference/cli-tools-overview.md#vrg-intake-route) for
the comment format and the failure handling.

### Queue items are not buildable

An item parented under an intake, planning or deferred epic is not
PR-workable: `vrg-pr-workflow report-ready` and `vrg-submit-pr` (and, upstream,
the `issue-implement` skill) refuse it, naming the step to take first — route
it with `epic-review intake`, expand it with `epic-create`, or revive it with
`epic-review deferred`. Routing it out of the queue
is the only way to lift the refusal. The check reads the issue's native parent,
not a label.

### Epics and archives are not tasks

An `epic`- or `archive`-labelled issue is an umbrella, never a task, so the
tooling refuses one wherever a task is expected: `vrg-pr-workflow report-ready
--issue` and `vrg-submit-pr` (a PR closes exactly one task, and an epic is
closed only by rollup), `vrg-epic-link --task`, and `vrg-issue-create
--blocked-by`. Create the task under the epic first and use its number. This
check reads the issue's labels; a failed read refuses rather than passing,
except at `report-ready`, which defers to `vrg-submit-pr`'s check.

## Labels

Every managed repo carries the same label set. The canonical registry is
`src/vergil_tooling/data/labels.json` in vergil-tooling.
`vrg-github-repo-init` provisions it into a new repo, and
`vrg-ensure-label --sync --repo <owner>/<repo>` brings an existing repo
up to date (see
[`vrg-ensure-label`](../reference/cli-tools-overview.md#vrg-ensure-label)).

| Label | Meaning |
|---|---|
| `bug` | Defect or incorrect behavior to fix |
| `feature` | New feature or capability |
| `docs` | Documentation-only change |
| `style` | Formatting, whitespace, no code change |
| `refactor` | Code restructuring, no behavior change |
| `test` | Adding or updating tests |
| `chore` | Maintenance, tooling, configuration |
| `ci` | CI/CD pipeline changes |
| `build` | Build system or dependencies |
| `rtfm` | Resolved by reading existing docs |
| `observability` | Monitoring, reporting, health checks |
| `dependency-update` | Mechanized dependency update; an open one gates the next release (see [Dependency updates](../guides/releasing.md#dependency-updates)) |
| `epic` | Umbrella issue; finite epics close when all sub-issues close |
| `ad-hoc` | Perpetual umbrella for ad-hoc work; never auto-closes |
| `intake` | Marks the standing intake epic (with `epic`) and its archives (with `archive`); never auto-closes |
| `planning` | Marks the standing planning epic (with `epic`) and its archives (with `archive`); never auto-closes |
| `deferred` | Marks the standing deferred epic (with `epic`) and its archives (with `archive`); never auto-closes |
| `hoshin` | Marks the standing hoshin epic (with `epic`) and its archives (with `archive`); never auto-closes |
| `operations` | Marks the standing operations epic (with `epic`) and its archives (with `archive`); never auto-closes |
| `ops-report` | Ops issue filed for an unattended job, under the operations epic; never auto-closes |
| `proxy` | Marks a [proxy epic](#proxy-epics) (with `epic`): a same-org umbrella for another org's epic tasks; open until its primary closes |
| `continuation` | Marks a [continuation](#chained-epics) (with `epic`): an overflow container of an epic past GitHub's 100-sub-issue limit, managed by the tooling; its kind is its head's |
| `epic-development` | Development epic: planned with epic-create, closes when its tasks close (a display-only [category label](#epic-categories)) |
| `epic-management` | Management epic: the intake, planning, deferred, hoshin or operations epic; never auto-closes (a display-only [category label](#epic-categories)) |
| `in-progress` | Planning item whose `epic-create` session is underway |
| `epic-size:S`, `epic-size:M`, `epic-size:L`, `epic-size:XL` | Planning or deferred item's estimated epic size: 1–9, 10–19, 20–39 or 40+ tasks (see [Epic size](#epic-size)) |
| `archive` | Terminal per-quarter archive of closed standing-epic work (ad-hoc, intake, planning, deferred, hoshin, operations); historical record |
| `hotfix` | Emergency fix that skipped formal planning; flagged for retroactive review |
| `validation` | Post-merge validation: run the checklist, record PASS/FAIL as a comment; never auto-closed |
| `deployment` | Deployment task: install/sync merged changes so they are usable; never auto-closed |
| `retrospective` | Epic retrospective bookend; PR-workable, its docs PR publishes `retrospective.md` |
| `security` | Has a private security record in the org's `.github` advisories (see [Security Records](../guides/security-records.md)) |
| `security-disclosed` | Past issue that disclosed a security problem publicly; fixed, no private record |

The parent epic carries an issue's state, so no label restates it. `intake`,
`planning`, `deferred`, `hoshin` and `operations` label only the standing epics (and their
archives), the way `ad-hoc`
does. The per-item queue labels are `in-progress`, used only on planning
items, and the `epic-size:*` family, used only on planning and deferred items
and written only through `vrg-intake-route`. The former intake kind labels `triage`, `idea`, and `research` are
**retired**: no tool or skill applies them, and the daily orphan pass strips
them from every open issue. They are no longer in the registry, and a label
sync (`vrg-ensure-label --sync`) deletes them from any repo that still has
them, which also strips them from any issue still carrying them.

`security` goes only on an issue paired with a private draft advisory:
`vrg-security-record` applies it when it creates or attaches a record, and
removes it when the last advisory an issue names stops tracking it. The
consistency check of `vrg-security-record sync` applies only to `security`; `security-disclosed` marks a past public
disclosure and is ignored by the check (see
[Security Records](../guides/security-records.md#the-labels)).

`dependency-update` goes on PRs, not issues: `vrg-update-deps` and the
`vrg-release` `update-deps` stage put it on every dependency-update PR
they open, and create the label first if the repo does not have it.

Every command that applies a label works the same way: label presence is
ensured **at the point of use**, not by a periodic sync. `vrg-intake-create`,
`vrg-issue-create`, and the epic and ad-hoc commands create each label they
are about to apply (idempotently, with the registry's colour and description)
before they apply it, so a repo that was never label-synced still works. A
label that is not in the registry is refused with an error rather than created
or dropped, and no issue is created.

## Closing behavior

- Default: auto-close issues via PR closing keywords.
- If acceptance criteria are specified, do not auto-close. The agent
  finalizing the PR is responsible for determining closure once the criteria
  are met.
- If auto-closing is disabled or the PR targets a non-default branch, close
  the issue manually after merge only when acceptance criteria are satisfied.
- A closed issue must reflect completed work. If work is deferred, keep the
  issue open or create a follow-up issue and link it explicitly.

## Operational tasks

Some work is proven not by merging a PR but by *running* something after merge
and recording the result as a comment. These are **operational tasks** — a
family of not-PR-workable task types. Three kinds:

- **Validation** — *verify* prior work is correct (a cold rebuild, a
  live-environment check, a deploy smoke test). Run with the `issue-validate`
  skill.
- **Deployment** — *make merged work usable*: install/sync/deploy it into the
  environment so the next step can run against it. Run with the `issue-deploy`
  skill.
- **Coordinated release** — *submit a coordinated release group*: the PRs of the
  member tasks that name it in their `Coordinated release:` lines, one per repo,
  inside an ownership window in which the task owns each repo of the group (epic
  vergil-project/.github#1818). Run with the `issue-coordinated-release` skill,
  which reads the group with `vrg-repo-owner group`. Its members are linked to it
  by those lines, which only `vrg-repo-owner member` writes;
  `vrg-issue-create --kind coordinated-release` refuses a `--blocked-by` ref that
  carries one.

They share one mechanism; each kind supplies its own label, scaffold, and run
skill.

**Merged vs deployed.** An implementation task closes when its PR merges. But the
next step sometimes needs the change not just *merged* but *deployed and usable*.
A deployment task makes that explicit, and its closure **is** the "deployed"
signal — so the common shape of an epic's tail is **implement → deploy →
validate**, each `Blocked-by` the last.

Shared rules (all kinds):

- **Acceptance is a recorded result, not a merge.** The task is proven by running
  its procedure and posting `Outcome: SUCCESS` (or `Outcome: FAILURE`) as a
  comment.
- **Not PR-workable.** It has no code PR and never auto-closes; the PR tooling
  (`vrg-submit-pr`, `vrg-pr-workflow report-ready`) refuses it.
- **Closes only on SUCCESS.** On failure it stays open — like a pull request that
  cannot merge — and the parent epic stays open too. (Validation files a fix
  issue; deployment retries first, then files a fix issue only for a genuine
  defect.)
- **Gates epic closure** by staying open — an open operational child holds the
  epic until it succeeds, so rollup is honest.
- **Records dependencies as `Blocked-by:` reflinks.** `vrg-epic-audit` reads them,
  and the task's native GitHub blocked-by relationships, to report each as
  *runnable* (dependencies closed) or *blocked*, tagged by kind. The same `Blocked-by:` reflink works on a **plain task** too — pass
  `--blocked-by` to `vrg-issue-create --kind task` and it is appended to the task
  body — so an epic driver's plain-task frontier (which open tasks have every
  dependency closed) is machine-derivable, not inferred from plan prose.

Create one with the sanctioned path — never hand-roll the body:

```bash
vrg-issue-create --epic <org>/.github#N --repo <org>/<repo> \
  --kind {validation|deployment|coordinated-release} --title "<what>" --blocked-by <org>/<repo>#<TASK>
```

This stamps the kind's label and an executable scaffold: an author-defined
**precondition self-check** (a machine probe or a human-attested statement — no
mechanism is prescribed; if a precondition is unmet, record `blocked` and stop,
never fabricating), the procedure, the acceptance criteria, and a
**SUCCESS/FAILURE results template**.

To fill the scaffold instead of leaving its placeholders, pass `--body-file`
with a Markdown file of level-2 sections: `## Intro`, `## Preconditions`,
`## Procedure` and `## Acceptance`, all required, plus `## Human-run steps`,
optional and for `--kind deployment` only, and `## Release order`, optional and
for `--kind coordinated-release` only. Each section fills its scaffold
section (`## Procedure` fills "Commands to run" for validation and "Deploy
steps" for deployment); a deployment file without `## Human-run steps` drops
that scaffold section. The tool keeps the frame: the self-check rule, the
`Blocked-by:` lines and the results template. A missing, unknown, duplicate or
empty section is refused, naming it, and a heading line inside a fenced code
block is content, not a section. `--body` and `--body-file` together are
refused, since `## Intro` is the intro.

For `--kind validation` and `--kind deployment`, two more sections are optional:
`## Time limit`, how long the task may run before it stops as for a failed
check, and `## Backout`, how the whole task is undone, back to the working state
from before its first change. Both render between the procedure and
`## Acceptance criteria`, Time limit then Backout, after any Human-run steps; a
file without them drops them. `--kind coordinated-release` refuses both as
unknown sections. A deployment whose `## Intro` has a line that is exactly
`Mode: live-change` (surrounding whitespace ignored; any other text on the line
means the line does not count) is a live-change task and must carry
`## Backout`: a file without one is refused, naming `## Backout`. A live-change
validation does not need one. An empty `## Time limit` or `## Backout` is
refused as empty, like any other section.

Add a **validation** task when acceptance needs a check the pipeline's own tests
cannot do (a cold rebuild, a live check, a deploy smoke test); provisioning and
infrastructure work carry a cold-rebuild validation by default. Add a
**deployment** task when the next step needs the change deployed and usable, not
merely merged.

**Deployment autonomy boundary.** A deployment task owns only the **agent-safe**
deploy steps (install/sync/restart). Where deploying needs a **release**
(bump/tag/publish), that release is a **human-gated precondition** — attested,
never performed by the agent — the same policy that keeps PR submission and merge
in human hands. A deploy step that needs a **human identity** (for example
`vrg-github-repo-config update`, which refuses the agent identity modes) goes
under the scaffold's **Human-run steps** section, not the agent-safe deploy steps:
the agent checks its preconditions, gives the human the paste-ready command, then
records the step's check. For repo config, the check is the human's
`vrg-github-repo-config update` exiting 0 (in sync, or its sync PR merged):
`update` refuses, exiting 2 and writing nothing, when it cannot read every
setting first. A `vrg-github-repo-config diff` the agent runs afterwards is
informational only. Under the agent identity `diff` exits 2, because the
admin-scoped settings are not checked; that is expected and is not a failure of
the update. Never treat `diff`'s exit code as the verdict on an update.

### Fixture runs

Vergil keeps four **fixture repos**, small managed repos with no users whose
only job is to be driven through Vergil's full cycle after a change:
`vergil-fixture-python-lib`, `vergil-fixture-python-app`,
`vergil-fixture-rust-lib` and `vergil-fixture-rust-app`. A **fixture run** is
one pass through that cycle on one fixture, as three linked tasks in the
fixture repo:

1. a **change task**, an ordinary task implemented with `issue-implement`;
2. a **release task** (`--kind deployment`, blocked by the change task), whose
   precondition is the human's `vrg-release` of the fixture;
3. a **validation task** (`--kind validation`, blocked by the release task),
   run with `issue-validate`, which checks the CI gates, the ops run, the
   release and its evidence bundle, the dependency update, the docs site and
   that nothing reached a package registry.

The `fixture-run` skill (`vergil-claude-plugin`) files a run's three tasks
and holds the list of fixtures. It files tasks only and never runs them.

**When an epic seeds a fixture run.** When an epic changes language support,
container images, shared CI workflows or release tooling, its plan seeds a
fixture run for each fixture whose language or shape the change affects. A
change that affects every language seeds all four.

- **Blocked by the release, never only by the code task.** The run's change
  task is blocked by the deployment or release task that ships the change to
  the fixtures (a vergil-tooling release, a vergil-actions tag, a container
  image publish), passed to `fixture-run` as `--after`. A fixture consumes
  only released Vergil, so a run after the merge alone would test the
  previous release.
- **Approval.** The plan's seeding is the approval `fixture-run` files under.
  Name each run in the plan, with its fixtures, what it validates and its
  `--after` tasks, and file it once those tasks exist.

The rule says *which fixtures* and *when*. It does not replace the epic's
other validation. Design: epic
[vergil-project/.github#1091](https://github.com/vergil-project/.github/issues/1091),
[spec §6.5](https://github.com/vergil-project/.github/blob/develop/epics/1091-language-fixture-repos/spec.md#65-epic-workflow-guidance).
