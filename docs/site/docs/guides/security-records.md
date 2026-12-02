# Security records

A security finding never goes into a public issue. Each finding gets a
**security record**: a private draft advisory that holds the details,
paired with a neutral issue that drives the work. This guide covers the
policy and how to work with a record. The command is
[`vrg-security-record`](../reference/dev/security-record.md). The design
is epic
[vergil-project/.github#517](https://github.com/vergil-project/.github/issues/517),
extended to several advisories per issue by epic
[vergil-project/.github#573](https://github.com/vergil-project/.github/issues/573).

## The policy

- **Every security finding gets one record**, except a security
  follow-up that `issue-implement` finds and the human does not rule
  `record` (it is fixed on the branch, or rejected), and a merge-review
  security finding the human rules `fix` or `wont-fix` (see
  [Recording findings from a review](#recording-findings-from-a-review)).
  A record is one pair (an issue may name several advisories, one per
  finding; see [The two reference lines](#the-two-reference-lines)):
  - a **draft repository security advisory** in `<org>/.github`, which
    holds the details;
  - a neutral **`security`-labelled issue** in the intake queue, which
    holds only a title, a body that says nothing about the problem, and a
    pointer to the advisory.
- **The same rule for every repo.** Issues are always neutral, and the
  details always live in the advisory.
- **Fix it within about a day.** Security is a top priority. A record is
  meant to be short-lived: once it is captured, fixing it comes first,
  with a target of about a day. This target is policy. The tooling does
  not enforce it.
- **Advisories are secure notes, not a disclosure process.** A record is
  never published and no CVE is requested. Nothing in the tooling stops a
  human from publishing one later, but that is a separate, deliberate
  decision.

Advisories **complement** issues. They don't replace them: the issue is
what intake review routes, what a task's PR closes, and what
`vrg-security-record sync` follows.

### What counts as a security finding

The definition is paad's, used by every paad review skill:

> a finding is security-related if reading it would help an attacker —
> any OWASP Top 10:2025 category, and anything in a payment,
> tenant-isolation, or secret-handling path; on the edge, treat it as
> security.

A paad skill run by hand writes such findings only to its gitignored
`paad/security/` folder. In the review rounds of `epic-create`, paad
runs unattended and writes nothing: it returns
its security findings in a delimited section of its result, which the
caller keeps in a main clone's ignored `build/.vergil-state/` (the
[paad review doctrine §1.5 and §1.9](https://github.com/vergil-project/vergil-claude-plugin/blob/develop/docs/paad-review-doctrine.md#15-state-directories)).
Both are local scratch: they live on one machine and are lost to
`git clean -fdx`, a deleted worktree or a deleted state directory. A
security record is the durable, private home for them.

### Where a record lives

- **The advisory** is always in **`<org>/.github`**, whichever repo the
  finding is about. The affected repo is recorded as the advisory's
  package name (ecosystem `other`), so it stays queryable. When its fix
  lands in another org, the advisory moves to that org's `.github` (see
  [Moving a record to another org](#moving-a-record-to-another-org)).
- **The issue** is created in the affected repo's **queue home**,
  `<org>/.github`, the same place `vrg-intake-create` files an item, and
  linked under its intake epic. It is never created in a code repo itself.

Repos owned by a user account rather than an org are not supported.

### The two reference lines

Each half of a pair names the other with an exact line, alone on its
line:

- the issue body has one line per advisory it names:
  `Security advisory: <org>/.github <GHSA-id>`;
- the advisory description has one line per issue it tracks:
  `Tracking issue: <owner>/<repo>#<N>`.

So the link is many-to-many. One advisory can track several issues (a
finding fixed by more than one task), and one issue can name several
advisories (one task that fixes more than one finding, or a planning issue
that collected several). An issue keeps the `security` label while **any**
of its advisory lines remains; the label goes only with the last one.

The GHSA ID reveals only that a record exists. Don't edit these lines by
hand; `vrg-security-record` writes and moves them. The same holds for the
two lines a move to another org writes, `Moved from: <GHSA-id>` on the
copy and `Moved to: <org>/.github <GHSA-id>` on the original (see
[Moving a record to another org](#moving-a-record-to-another-org)):
`create` and `note` refuse text holding either line.

An issue's `Security advisory:` lines count only in a body the trust
layer trusts: its author and every editor are trusted authors. A body
anyone else wrote or edited is never acted on. `create --issue` and
`retarget` stop before any write when a body they rely on is untrusted,
and `sync` reports it, metadata only, leaves each advisory tracking it
unchanged, and exits 1 for the human to decide. `close` relies on no
body: the advisory's own `Tracking issue:` lines pick its issues.

A write reads only the issues it knows (`close` the tracked issues,
`retarget` those and its `--from` and `--to`), with no scan of every
`security` issue in the org. Finding an issue that names an advisory
which does not track it, a broken pair, is `sync`'s job.

### The labels

| Label | Meaning |
|---|---|
| `security` | Has a private security record in the org's `.github` advisories. `vrg-security-record sync` checks every issue with this label. |
| `security-disclosed` | Past issue that disclosed a security problem publicly; fixed, no private record. `vrg-security-record sync` ignores it. |

## Writing a neutral issue

The tool cannot judge whether text is neutral. **That is the caller's
duty**, whether the caller is a human or an agent. The issue title and
body go to `--title` and `--body-file`; the details go to
`--details-file`, which is sent only to the advisory.

A neutral issue:

- names the **affected area** (a command, a module, a workflow) so that
  intake review can route it, and nothing more;
- does not describe the weakness, how to trigger it, what an attacker
  gains, or which input, path, endpoint or secret is involved;
- has no severity in its title or body (the severity is on the
  advisory);
- carries no excerpts of code, logs, payloads or tool output that show
  the problem.

The same rule covers everything public that the work produces: comments,
commit messages, PR titles and bodies, `report-ready` notes and the relay
ref, and Actions logs. Say "fix the security record for `<area>`", or
name the GHSA ID; never restate the finding.

The examples on this page use placeholder text, never a real finding. A
neutral title is `Test record: security-records API check`, and a neutral
body is `Tracked privately; see the security advisory named below.` The
details file holds everything else, and its first line becomes the
advisory summary unless `--summary` is given:

```text
PROBE: security-records API check (no real finding)

Probe for epic #517. Not a vulnerability.
```

## Severity

An advisory's severity uses GitHub's terms: `critical`, `high`, `medium`
or `low`. Map a paad severity to it with the table in the
[paad review doctrine §1.3](https://github.com/vergil-project/vergil-claude-plugin/blob/develop/docs/paad-review-doctrine.md#13-severity),
which covers every paad review skill. That table is the only copy, so
this guide links to it rather than repeating it.

A finding with no paad severity (one an agent or a human found directly)
is given a severity by whoever records it.

## Recording a finding

```bash
vrg-security-record create --repo vergil-project/vergil-tooling \
  --title "Test record: security-records API check" \
  --body-file neutral-body.md \
  --details-file details.md \
  --severity low
```

`create` runs the steps in a fixed order: a capacity check of the intake
epic, a duplicate check, the advisory,
the issue, the link into the intake epic's chain, then the advisory's
`Tracking issue:` line. If a step fails after the advisory exists, it
prints the exact command that finishes the pair and exits 1. Drafts can't
be deleted, so never re-run the original command; run the printed one.
See the [CLI reference](../reference/dev/security-record.md#create) for
attach mode (`--issue`) and resume (`--resume`).

## Managing a record through its issue

**The issue drives the record.** Work the issue like any other: route it,
build the fix, close it with the PR. Never change an advisory's state by
hand: use `sync`, or `close` with a reason (see
[Closing a record with a reason](#closing-a-record-with-a-reason)).

`vrg-security-record sync` keeps each advisory's state in step with the
issues it tracks. The human runs it, or the user agent, under an identity
that holds Repository security advisories: Read and write (see
[Permissions](#permissions)); `--dry-run` previews it and changes nothing.
The scheduled sweep (`vrg-epic-audit --close`) does not run it: the sweep
makes no security-advisory call, so its token needs no advisories access.
`vrg-finalize-pr` syncs the advisories of the issues a merged PR closes, by
the same rules, once the merge has closed them (see
[vrg-finalize-pr](../reference/dev/finalize-pr.md#sync-the-advisories-of-the-closed-issues)),
so a fix task's record usually closes at its merge. Run `sync` for
everything else: a reopened issue, an issue closed another way, and the
broken-pair check across the org.
On each run of `sync`:

- the advisory is **closed** when **every** issue it tracks is closed as
  completed and none of them is a queue item;
- it is a **draft** while **any** of them is open, so reopening an issue
  reopens its advisory.

**The close guard.** Closing an issue does not always mean the fix
exists, so `sync` keeps a draft advisory `draft`, even with every issue
it tracks closed, while **any** of those issues:

- is a **queue item**: its native parent is a live intake, planning or
  deferred epic, or a per-quarter archive of one (by its `archive` label
  or its stamped title alone), so an item already drained into its
  archive still counts; or
- was closed with any reason other than **completed** (not planned,
  duplicate, no reason recorded, or any reason GitHub adds).

Each advisory the guard holds is reported on its own line, by GHSA ID and
the issue refs that fired it, with what a human does next:

```text
- held: GHSA-xxxx-xxxx-xxxx (org/repo#12): retarget it to a fix task, or close it with vrg-security-record close
```

Retarget it to the task that fixes it, or, when the work is dropped,
close it with `vrg-security-record close` and a reason (see
[Closing a record with a reason](#closing-a-record-with-a-reason)). Held
advisories are counted apart from broken pairs, and a hold does not fail
`sync`: it waits on a human step and is not a fault. The guard only stops
a move to `closed`: an advisory a human already closed with `close` is
left alone and is not reported as held. When an issue's parent cannot be
read, that advisory is reported on an `- error:` line and left as it is,
never closed; the rest are still synced, and `sync` exits 1.

A manual state change to a draft or closed advisory is overwritten on the
next run. `sync` only moves an advisory between `draft` and `closed`.
It never touches an advisory in any other state (published, withdrawn, or
`triage`), and never touches an unpaired external report.

Each run also checks every pair and reports the broken ones, by GHSA ID
and issue ref only. A pair is broken when:

- a `security` issue has no `Security advisory:` line, or any of its
  lines names an advisory that does not exist or does not track it;
- an advisory has no `Tracking issue:` lines, or tracks an issue that is
  not a `security`-labelled issue, or one that does not point back;
- an advisory is not named by any `security` issue and is not an
  external report;
- a moved advisory's copy is missing, does not name it in a `Moved from:`
  line, or tracks no issue, or an advisory has more than one `Moved to:`
  line (see
  [Moving a record to another org](#moving-a-record-to-another-org)).

`sync` reports a broken pair and does not repair it; a human decides
what to do. Broken pairs make `sync` exit 1, after it has synced the
rest; `--dry-run` reports them and exits 0.

Nothing runs `sync` on a schedule, so an advisory's state lags its issues
until someone runs it, and no nightly job checks the pairs. Run it after
closing or reopening a `security` issue, and regularly in any case.

**External reports.** `.github` accepts private vulnerability reports from
outside (see its `SECURITY.md`). GitHub marks such a report with the
`triage` state or a submission. When no `security` issue names one, the
`sync` lists it as an *unpaired external report*, never treats it as
broken, and never changes it. To work on one, attach it to an issue with
`vrg-security-record create --issue`.

The output of `sync` can end up in a shared log or a public comment, so
it names only GHSA IDs, issue refs, labels and states, never advisory text.

### Closing a record with a reason

An agent, or a human, may close a record directly, as long as the close
is visible and explained:

```bash
vrg-security-record close GHSA-xxxx-xxxx-xxxx \
  --reason "the work it tracked was dropped with its epic"
```

It posts `Security record <GHSA-id> closed: <reason>` on every issue the
record tracks, and only those, then sets the advisory to `closed`. Use it when the work a
record tracks is dropped and `sync` would not close the record, for
example when its pair is broken or the close guard holds it, or to put
on record why a record was closed. The issue still drives the record: `close` refuses while any of
its issues is open, since the next `sync` would set the advisory back to
draft. Close the issue first (as not planned, for dropped work), or
retarget the record to the work that replaces it.

The reason is **public**. Write it like a neutral issue title: say why
the record is closed (the work was dropped, a duplicate, fixed
elsewhere), never what the finding is. `close` refuses a published,
withdrawn or `triage` advisory and an external report, which stay a
human's decision. See the
[CLI reference](../reference/dev/security-record.md#close).

### Adding a note to a record

An advisory's text goes stale as designs change: a resolution is
superseded, the work is retargeted, a fix lands elsewhere. Keep it
accurate with `note`, which appends a dated note and never rewrites what
is there:

```bash
vrg-security-record note GHSA-xxxx-xxxx-xxxx --file note.md
```

The note goes under a `Note (<YYYY-MM-DD>):` header at the end of the
description, before the `Tracking issue:` lines, which stay last. The
note is private, like the rest of the advisory: write it to a scratch
file outside the repo, never in a commit, an issue or a PR, and delete
the file once `note` reports `Noted <GHSA-id> in <org>/.github.` To move
a record's tracking, use `retarget`, not a note: `note` refuses a note
with a `Tracking issue:` line, and a note with a `Moved from:` or
`Moved to:` line, which only a move to another org writes (`create`
refuses those two lines in its body file, details file and summary). See
the
[CLI reference](../reference/dev/security-record.md#note).

### When the issue moves

A record's link moves only through `vrg-security-record retarget`, and
`vrg-intake-route` calls it for you. Each call moves the advisory from the
routed item and keeps every other issue the advisory tracks, so a route
never stops tracking another issue:

- **transfer** (`one-off` into another repo): after the move, **every**
  advisory the issue names is retargeted, in body order, so each tracking
  line is rewritten to the issue's new number. If one fails, the move
  stands and the error names every advisory still not retargeted, with
  one `retarget` command for each, to run in order. Each command names
  the issue's old number as `--from`, since the tracking line still
  names it. If the tracked issues can't be read before the move, the
  route stops with nothing moved;
- **recreate** (when GitHub refuses the transfer): **every** advisory the
  issue names is retargeted to the copy, in body order, **before** the
  original closes. If one fails, the original stays open, the copy stays
  unlinked, and the error names every advisory still not retargeted and
  how to finish;
- **split**: an item naming **one** advisory has it retargeted to every
  task in `--into` **before** the original closes. If that fails, the
  route stops and the original stays open. The advisory then closes only
  once every task is closed.

  An item naming **several** advisories is refused before anything
  changes, because which advisory goes to which task can't be inferred:

  ```text
  vrg-intake-route: <owner>/<repo>#<N> names several advisories (<GHSA-id>, <GHSA-id>); retarget each by hand to the tasks that fix it, keeping every other issue it tracks (vrg-security-record retarget <GHSA-id> --from '<owner>/<repo>#<N>' --to <task> [--to …], then vrg-security-record retarget <GHSA-id> --from '<owner>/<repo>#<N>' --to <task> [--to …]), then split
  ```

  Retarget each advisory to the task or tasks that fix it, one at a time,
  with `--from` the item and a `--to` for every other issue it still
  tracks as well as for each task.
  The last retarget leaves the item with no advisory line and no
  `security` label, so the split that follows is an ordinary one.

An issue an advisory stops tracking loses that advisory's line, and gets
the neutral comment `Security record moved to <refs>`. It loses its
`security` label only when that was its last advisory line; while it
still names another advisory, the label and the other lines stay.

### Retargeting by hand

```bash
vrg-security-record retarget GHSA-xxxx-xxxx-xxxx \
  --from 'vergil-project/.github#500' \
  --to 'vergil-project/vergil-tooling#101' \
  --to 'vergil-project/vergil-tooling#102'
```

`--from` is required and names the issue the advisory moves from, which
it must track now. `--to` names the **complete** set it tracks
afterwards. Two checks run before anything is written; each refusal
names the issues the advisory tracks and the command that would succeed:

- **The source check.** A `--from` that no `Tracking issue:` line names
  is refused: the advisory is not that issue's to hand on. Take the GHSA
  IDs from `vrg-security-record list` (the advisories whose `tracks:`
  names the issue), never from an issue body's lines alone.
- **The open-issue check.** An open issue the advisory tracks, other than
  `--from`, that the `--to` set leaves out is refused, so a retarget
  never silently stops tracking work still in flight. The refusal's
  command keeps every such issue as a `--to`. To add a fix task later,
  retarget `--from` one of the current tasks with every task, old and
  new, as `--to`. `--drop <ref>` (repeatable) names an open issue the
  advisory is **deliberately** left to stop tracking: that is the human's
  decision, and no tool ever suggests it.

A retarget that fails partway (a step error, not a refusal) is finished
by running the identical command again: the source check still accepts
the `--from` once the tracking lines are rewritten, while that issue
still names the advisory or carries the `Security record moved to`
comment for the same `--to` set. A re-run after a full success writes
nothing. `--from` is unmarked last, after every other dropped issue.

`create` makes an advisory's **first** pairing on its own path: it refuses,
before it creates, marks or links any issue, an advisory that already
tracks another issue. Move a paired advisory with `retarget`.

### Moving a record to another org

Advisories are homed and synced per org. When a finding's fix tasks land
in another org (a task filed under a proxy epic there), `retarget` moves
the advisory itself to that org's `.github`. The command is the same
retarget, with `--to` naming the fix tasks in the other org:

```bash
vrg-security-record retarget GHSA-xxxx-xxxx-xxxx \
  --from 'vergil-project/.github#500' \
  --to 'other-org/some-repo#12'
```

Run it from a repo in the advisory's org, with a token for both orgs.
GitHub cannot move an advisory, so a move is, in order:

1. look in the fix org's `.github` for the copy an earlier run of the
   same move made, by its `Moved from: <original GHSA-id>` line, and reuse
   it;
2. otherwise create the copy there, with the original's summary, details
   and severity plus that `Moved from:` line (its affected repo is the
   first fix task's repo), then mark the fix tasks with
   it and give it their tracking lines;
3. write `Moved to: <org>/.github <new GHSA-id>` on the original, unmark
   `--from` (and every issue `--drop` names), remove the original's
   tracking lines and close it.

It prints `Moved <GHSA-id> to <org>/.github as <new GHSA-id>, tracked by
<refs>; <GHSA-id> is closed as moved.`

Every check runs before the first write:

- **All of an advisory's fixes are in one org.** A `--to` set spanning
  orgs is refused. The refusal names the two ways out: duplicate the
  advisory into each org, each copy tracking that org's own fix tasks, or
  break the finding up into separate advisories.
- **The retarget rules hold.** The source check and the open-issue check
  run as for any retarget. A move closes the original, so it can never
  keep tracking an open issue in its own org: the refusal says so and
  prints the same command, to re-run once that work is closed or
  retargeted. Leaving it untracked with `--drop` is the human's decision.
- **Only the move's own copy is reused.** A copy is reused only when it
  is a draft, is not an external report, and carries the `Moved from:`
  line naming exactly this advisory, alone on its line. A private
  vulnerability report's text is its submitter's, so a line there proves
  nothing: a matching report, a copy in any other state, or more than one
  match refuses the move and names each one, and nothing is created.
- **A copy never moves again.** An advisory carrying a `Moved from:`
  line is refused: moving it on would leave its original's `Moved to:`
  line naming an advisory that tracks nothing, which `sync` would report
  as broken with no way to clear it. The refusal names the way out: keep
  one copy of the finding per org, the copy tracking its own org's fix
  tasks and a separate advisory in the new org tracking the work there.
- Only a draft advisory moves. It also refuses a copy that already tracks
  other issues, an original whose `Moved to:` line names an advisory that
  is not its copy, and an original with no `critical`, `high`, `medium` or
  `low` severity for the copy to take.

A move that fails partway is finished by running the identical command
again: the `Moved from:` line, written when the copy is created, lets the
re-run find it instead of creating a second copy. A re-run after a full
success writes nothing.

**Moved is a terminal state.** `sync` recognises an advisory carrying a
`Moved to:` line as moved: it is never synced and never reported as
broken for tracking nothing. Instead `sync` checks that the copy it names
exists, carries a `Moved from:` line naming it, and tracks at least one
issue, and reports the pair as broken if not. That check reads the other
org's `.github`, so `sync` needs advisories read access there too. The
copy itself is an ordinary record in its own org, synced there.

## Security items in planning

A security item can go through planning like any other. Planning
discusses the problem in general terms; the details stay in the advisory.
A planning issue may name several advisories, and it keeps tracking each
of them until the plan exists.

- **Hand each advisory to its fix.** When `epic-create` files the tasks
  (its step 8), retarget **each** advisory the planning issue names from
  the planning issue to the task or tasks that fix it. Run one
  `retarget` per advisory, **one after another, never in parallel**: each
  retarget rewrites the planning issue's body, so two at once can write
  back a line the other removed. Post `Tasks filed: yes` only after every
  retarget has succeeded:

  ```bash
  vrg-security-record retarget GHSA-xxxx-xxxx-xxxx \
    --from 'vergil-project/.github#500' \
    --to 'vergil-project/vergil-tooling#101' \
    --to 'vergil-project/vergil-tooling#102'
  vrg-security-record retarget GHSA-yyyy-yyyy-yyyy \
    --from 'vergil-project/.github#500' \
    --to 'vergil-project/vergil-tooling#103'
  ```

  From then on, each advisory follows its fix tasks: once every one of
  them has closed as completed, the next `vrg-security-record sync`
  closes it (see
  [Managing a record through its issue](#managing-a-record-through-its-issue)).
  When an advisory's fix tasks are all in another org, the same retarget
  moves it there; when they span orgs it is refused (see
  [Moving a record to another org](#moving-a-record-to-another-org)).
- **A finding the design itself resolves.** A finding that the revised
  design resolves on its own, with no task implementing it (for example,
  the spec now removes the mechanism it was about), is retargeted to the
  epic's **documentation task**, whose PR publishes the revised spec. Do
  this **only** when the weakness exists only in the design and no
  shipped code has it. A finding about shipped behaviour always goes to a
  fix task that changes the code.
- **The guard.** One hold rule decides whether a planning issue may
  close, and it fails closed. It trusts the `security` label and the
  advisories' own `Tracking issue:` lines, never a `Security advisory:`
  body line alone:
  - **Any advisory that tracks it** holds it, whether or not its body
    names that advisory.
  - **An advisory that cannot be read** holds it too: an advisory a
    `security`-labelled planning issue names on a `Security advisory:`
    line, which the advisory listing does not return. A missing
    advisory is never read as "not tracking". The note says the listing
    does not return the named advisory, and sends you to check its GHSA
    ID on the `Security advisory:` line and to have the human check the
    advisory.
  - **A `Security advisory:` line on an issue without the `security`
    label**, with no advisory tracking the issue, is a broken pair. The
    queue reports it in the item's note (`broken pair: …`, saying to
    have the human check the pair) and does not hold the item. The
    read-only `vrg-epic-audit` reports it too, on a `- broken:` line
    naming the open issue alone.
  - **`Security advisory:` lines count only from a trusted body**: one
    whose author and every editor the trust layer trusts. `vrg-queue
    planning` stops an item whose body it does not trust and leaves it
    out of the listing, and the docs PR's close leaves such a planning
    issue open for the human to check.

  `vrg-queue planning` never shows a held planning issue as
  `ready-to-close`. It shows it as `in-progress` with a note that names
  the advisories by GHSA ID only, and ends with the command that hands
  each one on:

  ```text
  held: 1 advisory still tracks this planning issue (GHSA-xxxx-xxxx-xxxx) — retarget each to the task or tasks that fix it with vrg-security-record retarget <GHSA> --from 'vergil-project/.github#500' --to <task>
  held: 2 advisories still track this planning issue (GHSA-xxxx-xxxx-xxxx, GHSA-yyyy-yyyy-yyyy) — retarget each to the task or tasks that fix it with vrg-security-record retarget <GHSA> --from 'vergil-project/.github#500' --to <task>
  held: 1 advisory this planning issue names cannot be read (GHSA-zzzz-zzzz-zzzz): the advisory listing does not return it; check the GHSA ID on the Security advisory: line, and have the human check the advisory — retarget each to the task or tasks that fix it with vrg-security-record retarget <GHSA> --from 'vergil-project/.github#500' --to <task>
  ```

  When an advisory both tracks the planning issue and another one cannot
  be read, the note gives both, joined by a semicolon.

  After one of two retargets, the planning issue stays held by the other.
  Don't close the planning issue by hand before every retarget: the
  remaining advisories would be left tracking a closed planning item,
  with the fix unwritten. `sync`'s close guard keeps them `draft` and
  reports them as held, but only a retarget hands them on. The same
  rule holds the epic's docs PR, which normally also closes the planning
  issue: while the planning issue is held, `vrg-submit-pr` leaves the
  `Planning issue: Closes` line out of the body and gives the same
  reason.

## Recording findings from a review

Security findings can surface while the work is still being designed or
built. Three recipes cover the findings raised inside the epic/task
framework: design review during `epic-create`, the security
follow-ups `issue-implement` finds, and the security findings of a
task's merge review. All use `create`; design review
also uses `retarget`, through `epic-create`'s step 8. As everywhere on
this page, the refs and GHSA IDs are placeholders, not a real finding.

**Design review, during `epic-create`.** The review runs in rounds
against the spec and the plan while a planning issue tracks the work.
Each finding is recorded once the human has decided it. Only a finding
that is new, or that repairs an earlier round's change, is recorded: one
an earlier round already decided has its record. How it is recorded
depends on the decision:

- an **accepted** finding (the spec or plan now states the requirement)
  is recorded on the planning issue with attach mode,
  `vrg-security-record create --issue <planning issue> …`. Step 8 then
  hands it off to its fix like any other advisory the planning issue
  names (see [Security items in planning](#security-items-in-planning));
- a **rejected** finding (the human decided it is not a problem) is
  recorded with plain `create`, and the intake issue it creates is then
  closed as "not planned", and the advisory is then closed with
  `vrg-security-record close` and a neutral reason, since `sync`'s close
  guard holds an advisory whose issue was closed as not planned. The
  human's reason goes into the advisory's details, never into a public
  record;
- a **dropped** finding is recorded with plain `create`, and its intake
  issue stays open, so intake review decides what becomes of it.

The round's comment on the planning issue gives only the count of
security findings, how many were accepted, and the GHSA IDs the round
created. The rules are in the
[paad review doctrine §2.7](https://github.com/vergil-project/vergil-claude-plugin/blob/develop/docs/paad-review-doctrine.md#27-security-findings).

**Security follow-ups, during `issue-implement`.** A security follow-up
that `issue-implement` finds while it implements a task (a gap it hits,
or a concern a sub-agent reports) stays private until the human rules on
it. The task's public records give it only as a count; its details stay
in the conversation, or, when `epic-implement` carries out the human's
rulings, in the task's private directory,
`build/.vergil-state/issue-implement/<N>/` in the main clone of the
task's repo. Only a `record` ruling creates a record:

- **`fix`**: the finding is fixed on the branch and not recorded. The
  weakness never reached `develop`, so it needs no advisory, and the
  task's records give it only as a count;
- **`record`**: the finding is recorded with plain `create`, which gives
  it its own intake issue. A finding the task's records already show as
  recorded is not recorded again;
- **`reject`**: no fix and no record, and no public record gives a
  reason.

A follow-up is never attached to the task, which is why it is recorded
with plain `create` and no `--issue`: a record on the task would mark the
task publicly, pointing from the shipped diff to the open record. The
rules are in the
[paad review doctrine §1.7](https://github.com/vergil-project/vergil-claude-plugin/blob/develop/docs/paad-review-doctrine.md#17-creating-issues).

**Security findings, during a merge review.** A security finding the
[merge review](merge-review.md#security-findings) raises keeps its
details in the task's private directory,
`build/.vergil-state/issue-implement/<N>/merge-review/security-<ID>.md`,
and every public record names it by ID or count only. The human rules on
it through `vrg-ruling` (see [Human Replies](human-replies.md#security-items)):

- **`fix`**: fixed on the branch and not recorded, as for a follow-up;
- **`file`** or **`defer`**: recorded with plain `create` and no
  `--issue`, before the ruling's response is posted, so the response's
  `filed` or `deferred` outcome is real. The merge review does not hand
  off while any such finding is still unrecorded;
- **`wont-fix`**: an accepted risk, with no record. The task's closing
  comment and the PR notes give only the count, as `accepted-risk`.

## Checking existing records after the several-advisories change

An issue naming one advisory is a valid case of the several-advisories
form, so existing records need no converting and there is no migration
code. To confirm an org's live records are consistent, check them by
hand:

- `vrg-security-record list` shows every advisory and the issues it
  tracks;
- `vrg-security-record sync --dry-run` (or the read-only
  `vrg-epic-audit`, which prints the same preview) reports what would sync
  and every broken pair and held advisory. `vrg-epic-audit` also reports
  each open issue with a `Security advisory:` line but no `security`
  label, which `sync` does not look for.

`sync` reports a broken pair and never repairs it, so a human repairs
each one it reports, by hand.

## Accepted trade-offs

- **Advisory states lag their issues.** No scheduled job syncs them:
  an advisory stays a draft after its issues close, or closed after one
  reopens, until someone runs `vrg-security-record sync`, and no nightly
  job checks the pairs. This keeps advisories access off the scheduled
  sweep's token.
- **Advisories are not next to their code.** Every record is in
  `<org>/.github`, so every admin and security manager of `.github` can
  see every draft. Today those are the same people. The package-name field keeps the
  affected repo queryable.
- **A public issue shows that a problem exists.** Every issue is
  public. Its `security` label and advisory line, together with
  a title that names the affected area, tell anyone that an unfixed
  security problem exists in that area. The issue never says what the
  problem is, and the record is meant to live about a day. This small,
  deliberate disclosure is accepted in exchange for a visible, queryable
  label.
- **Agents may manage advisories.** Records are notes: the user agent
  creates, edits and retargets them, and `vrg-security-record sync`,
  which the user agent may run, closes and reopens them. The user agent
  may also close one with `vrg-security-record close`, which always
  leaves its reason in a comment on the record's issues. There is no
  strong protection against an agent editing or closing one.

## Permissions

`vrg-security-record` calls the advisories API directly, with the
identity's App token or, in human mode, the human's own `gh` login. It
does not go through `vrg-gh api`, which stays denied to the user agent.

Every user App (`<username>-vergil-user`) needs **Repository security
advisories: Read and write**, for `vrg-security-record` (`sync`, `close` and
`note` included), the hooks in `vrg-intake-route` and `vrg-queue`, and the
advisory sync in `vrg-finalize-pr` when a merged PR closes a `security`
issue. A human running `vrg-security-record` or `vrg-finalize-pr` in human
mode needs the same access through their own `gh` login. `sync --dry-run` needs only Read. A move to another
org (`retarget` with every `--to` there) needs Read and write in both
orgs' `.github`, and `sync` of an org with a moved advisory also needs Read
in the org it moved to.

The scheduled sweep (`vrg-epic-audit --close`, run by each org's
automation App, `<org>-automation`) makes no security-advisory call, so
it needs no advisories access. The audit App does not get it either; see
[Account Setup](account-setup.md#step-11-register-the-app).

## Related

- [vrg-security-record](../reference/dev/security-record.md): the CLI
  reference
- [Account Setup](account-setup.md): App permissions
- [Identity Architecture](identity-architecture.md#the-org-automation-apps):
  the org automation Apps
- [GitHub Issues](../standards/github-issues.md#intake-planning-and-deferred-queues):
  the intake, planning and deferred queues
