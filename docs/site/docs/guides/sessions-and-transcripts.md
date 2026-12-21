# Sessions and Transcripts

Every Claude session you run in a VM leaves a transcript in a store shared
with the host. This guide covers how to name a session, how to list and
resume sessions, how long transcripts are kept, and how
`vrg-transcripts` sweeps finished work into an archive.

## Naming a session

A session is named once, when it is created, with `vrg-vm session --label`.
Its name is `<label>:<workspace>[:<instance>]`. Start sessions with
`<org>/.github` as the workspace: epics, planning, hoshin and ad-hoc work
are org-level units of work that can span repos, so they are not tied to
one repo. A repo workspace is allowed but rare.

`--label` accepts only the labels in this table and refuses any other:

| Label | Class | Meaning |
| --- | --- | --- |
| `epic-create-<M>[-<slug>]` | archived | Planning issue `<M>`, once it has become an epic. |
| `epic-implement-<N>[-<slug>]` | archived | Epic `<N>`. |
| `adhoc-<slug>` | temporary | Scratch work with no epic. |
| `epic-implement-adhoc` | reused | Every ad-hoc run, whichever repo's ad-hoc epic it serves. |
| `epic-review-intake`, `epic-review-planning`, `epic-review-deferred`, `epic-review-operations` | reused | One standing session per queue review. |
| `hoshin-kanri` | reused | The hoshin review cadence. |

- `<M>` and `<N>` are issue numbers in the workspace org's `.github`. Only
  the number is used for matching; the slug is for you. A label that starts
  `epic-create-` or `epic-implement-` and is not followed by a number is
  refused, except `epic-implement-adhoc`.
- `--label epic-create-<M>` checks that `<M>` is an open issue in the
  planning queue. `--label epic-implement-<N>` checks that `<N>` is an open
  development epic, never a standing epic (a queue epic or an ad-hoc epic).
  Each check is one GitHub read, and a failed lookup refuses the label.
  When the org's `.github` is forge-hosted, or its home cannot be told, the
  check refuses the label rather than read GitHub.
- A label names a container for the work, not a skill: you decide which
  skill runs in it. One epic can have several `epic-implement-<N>-<slug>`
  sessions on different boxes under the same label, and all of them belong to
  the epic.
- `/rename` inside Claude cannot be blocked. The sweep reports every session
  name outside the table as off-convention.

### Which label a skill's session uses

| Work | Session label |
| --- | --- |
| `epic-create` on a planning issue | `epic-create-<M>` |
| `epic-implement` on an epic, and the epic's `epic-retrospective` | `epic-implement-<N>` |
| `epic-implement` on an ad-hoc task | `epic-implement-adhoc` |
| `epic-review` on a queue | `epic-review-intake`, `-planning`, `-deferred` or `-operations` |
| `hoshin` | `hoshin-kanri` |
| Filing a free-text idea as a planning issue | `adhoc-<slug>` |

The planning session and the implementation session are always separate. An
epic's `epic-retrospective` is its last step: run it in the epic's
`epic-implement-<N>` session, usually after a `/clear`, and it is archived
with it. For a free-text idea, the `adhoc-` session that files the planning
issue is never renamed. Start a fresh `epic-create-<M>` session instead, and
the `adhoc-` session ages out. An issue in the intake or deferred queue, or
under an ad-hoc epic, is first routed into planning with
`vrg-intake-route <ref> planning`, and the `epic-create-<M>` session is
launched after that.

## The two verbs

`vrg-vm session <workspace>` has two verbs:

- `--label <label>` creates a new session. It errors if a session of that
  name already exists.
- `--resume <name>` attaches to an existing session by name.

There is no third verb to start over under an existing name. Resume the
session, then run `/clear` inside it. Grouping by name (below) keeps the
earlier copies out of the way.

## The list

`vrg-vm session <workspace>` with no verb lists the workspace's sessions,
one row per name: the newest session, its age, a short session ID, and
`(+<k> earlier)` when older sessions share the name. The `active` state
marks a session open now; `idle` means not open. The list shows every name
however long it has been idle. `--all` shows every session, ungrouped, one
row each.

An archived session has been moved out of the live store, so the list never
shows it.

## Retention

The host's `~/.claude/settings.json` sets `cleanupPeriodDays` to 365. `vrg-vm`
copies that file into every VM, so one setting governs every cleanup over the
shared transcripts. The file is yours to edit, so setting it is a step you
run yourself.

A transcript that has not been written to for a year is lost, an open item's
included. That is an accepted limit. Anything you want to keep longer
belongs in the archive, which the sweep fills for finished work.

## The sweep

`vrg-transcripts sweep` makes one pass over the shared transcripts of each
Vergil org (every org the trusted authors list, unless you name them with
`--org`). It covers every repo workspace under `<projects_dir>/<org>/`,
`.github` included. `hoshin start` runs it daily. For an org whose `.github` is
forge-hosted, or whose home cannot be told, the sweep refuses before it reads or
changes anything, since the forge epic tools that would judge it are not built yet.

**Quiet first.** A session of the archived class is acted on only once it is
not open in this box's roster and has had no activity for 24 hours. Until
then it is left untouched, with no GitHub read. The 24 hours are also the
margin for sessions open on another box, which this box cannot see. A session
whose transcript has no timestamp is never quiet: it is left untouched and
reported.

**What it archives.** Each quiet session of the archived class is classified
by its label, with one GitHub read per number:

| Session | Item state | Result |
| --- | --- | --- |
| `epic-create-<M>` | Closed, with a trusted `Planned as <ref>` comment naming a development epic in the same org's `.github` | Archived under that epic |
| `epic-implement-<N>` | Closed development epic | Archived |
| `epic-implement-<N>` | Open | Kept |
| `epic-create-<M>` | Open, in the planning queue | Kept: planning is in progress |

**What it deletes.** Deletion needs a positive signal:

| Session | Condition | Result |
| --- | --- | --- |
| `epic-create-<M>` | Closed as not planned, with no `Planned as` line | Deleted: abandoned planning |
| `epic-create-<M>` | Open in the deferred or intake queue, or under an ad-hoc epic | Deleted: planning that returns starts over in a fresh `epic-create-<M>` session |
| `adhoc-<slug>` | Older copy of the name, quiet for 24 hours | Deleted |
| `adhoc-<slug>` | Newest copy of the name, quiet for 7 days | Deleted |
| A reused label | Older copy of the name, quiet for 7 days | Deleted |

The newest copy of a reused name is never deleted. The newest `adhoc-` copy
gets the longer period because standalone work can wait at a human gate for
days. A session open in this box's roster is never moved or deleted.

**Off-convention names.** A session whose number is not found, whose
`epic-implement` number is not a development epic, whose closed planning
issue has no `Planned as` line without having been closed as not planned,
or whose name is outside the label table is left untouched and reported.
Nothing is deleted on a guess.

**The report.** The sweep prints, per org, the sessions archived (per item,
with count and size), the number deleted, every off-convention name, every
skipped entry and every failure. `--json` prints the same report as JSON.
Exit code 0 means the pass did its work with no failure. Exit code 1 means
a refusal, a failure on some item or an authentication stop, with the report
always printed.

The sweep is safe to repeat or interrupt. A failure on one item never stops
it: that item's sessions stay untouched and go on the report's failure list,
and a failed GitHub read never leads to a delete. An authentication failure
stops the command where it happens, with the report of what it had done.

**Staying inside the session tree.** The sweep accepts a session only when
its ID, from the transcript's file name, has the session-ID (UUID) form.
It acts only on regular files inside the session's own `<id>.jsonl` and
`<id>/` folder, never follows a symbolic link, and skips and reports any
other entry. Claude Code's `memory/` folder is not a session and is ignored.
A missing live store refuses the command rather than reading as empty.

Two further subcommands:

- `vrg-transcripts archive <owner>/.github#<N>` archives, by hand, the quiet
  sessions of one closed epic, or of one closed planning issue that became
  an epic.
- `vrg-transcripts list` shows what the archive holds, per item: session
  count and size (`--org` narrows it, `--json` prints JSON).

## The archive

Archiving moves a session out of the live store at
`<shared root>/.claude/projects/`, so the list no longer shows it. The
archive root is built from `projects_dir` (see
[Account Setup](account-setup.md#shared-paths-shared_root-and-projects_dir)):

```text
<projects_dir>/.vergil-transcripts/<org>/
  epic-<N>/create/        the sessions of the planning issue that became the epic
  epic-<N>/implement/     the epic's own sessions
  epic-<N>/manifests/     one manifest per archived session
```

A move is a copy, a check and a delete, since the live store and the
projects mount are separate mounts in a VM. Each file keeps its relative path
and is copied plain, and the copy is checked against the source's checksum.
Only when every copy is checked and the manifest is written are the sources
deleted, each only if it has not changed since it was copied. A move that
stops partway leaves the session in the live store, and the next sweep
finishes it. No tool removes anything from the archive. Every directory the
archive writes to is a real directory, never a symbolic link, and an
archive root that is itself a symbolic link refuses.

Each archived session has its own manifest, `manifests/<session id>.json`,
written once by its own move. It records the session's ID, name, first and
last timestamps and files, and carries a coverage statement: the archive
covers only the host's shared transcript store, and sessions that ran on
other boxes, such as a cloud box, are not in it.

### Reading and resuming an archived session

An archived transcript is a plain `.jsonl` and can be read as it is. To
resume one, copy its tree back into the live store, then resume it by ID:

1. Copy the session's files from
   `<projects_dir>/.vergil-transcripts/<org>/epic-<N>/<create|implement>/`
   back into `<shared root>/.claude/projects/<slug>/`, keeping their
   relative paths. `<slug>` is Claude Code's folder for the workspace. The
   manifest lists the files and their paths.
2. Resume the session by its ID, not its name.

Resuming puts the session back in the live store, so a later sweep sees it
again and archives it once it is quiet.

## Where it runs

- `vrg-transcripts` runs only on the Mac, in a Lima VM or on the host. On a
  cloud box it refuses before it reads anything.
- It is a tool an agent may run, unlike `vrg-vm`, so `hoshin start` runs it
  from a VM. Its GitHub reads use the identity of whoever runs it: the user
  agent under hoshin, you on the host.
- It covers every Vergil org, not only the one you are working in.
- Cloud sessions use the same labels but are not swept or archived yet.
  Their transcripts stay where they are, and the archive's coverage
  statement says so.
