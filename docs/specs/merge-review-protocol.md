# Agent-to-agent review protocol, and its merge-review profile

**Status:** Draft, the source of the field names the merge-review tools
implement

This document defines how one agent (the **caller**) asks another agent
(the **reviewer**) for a judgement and gets back a result it can act on
without interpreting prose. It has two parts:

- **The envelope** is what any adopter of the protocol follows: request
  identity, the step, the shape of the reply and the rule that the caller
  acts only on a checked result.
- **The merge-review profile** is the first adopter: a pre-PR review of a
  branch after `vrg-validate` is green. Its files, schemas, finding kinds,
  steps and result-check rules are its own.

A later adopter defines its own profile on the same envelope. Until a second
adopter exists, the code that implements the protocol is merge-review's
alone (`vrg-merge-review-request` and `vrg-merge-review-check`).

## Part 1: the envelope

### Roles

- **The caller owns all of the data.** It writes the request, dispatches
  the reviewer, has the reviewer's reply stored unchanged as the result file
  (in the merge-review profile, by the plugin's capture hook) and runs the
  result check on that file. Every file of a run lives in the caller's
  private directory.
- **The reviewer reads and reports.** It returns its result as its reply
  and nothing else. It writes no file and runs no command: the profile names
  an agent type whose only tools read. Anything the reviewer needs that a
  command would produce (a diff, a list of passed checks) comes in the
  request.

### The request

A request is a JSON object the caller writes before dispatch. Every request
carries at least:

| Field | Meaning |
|---|---|
| `schema` | The profile's request schema name and version, such as `merge-review-request/1`. |
| `request_id` | 32 lowercase hex characters from `secrets.token_hex(16)`, new for every request, including a re-dispatch of the same step. |
| `step` | Which step of the profile's sequence this request is for. |

The reviewer cannot compute a hash, so the request ID, copied back, is what
ties a result to the request it answers.

### The result

The reviewer's reply is a **result**:

1. Its first content, with nothing before it but whitespace, is exactly one
   fenced code block whose info string names the profile's result block
   (such as `merge-review-result`). The block holds one JSON object that
   carries the profile's result `schema`, and copies the request's
   `request_id` and `step`.
2. Free prose follows the block. The prose is for the human. The caller
   never routes, decides or posts anything on the strength of the prose.
3. The reply closes with the coverage lines, which report how much of the
   diff the reviewer read. The last non-empty line is exactly
   `Diff read: through line <n>`, where `<n>` is the last line number that
   `Read` showed the reviewer. The line carries no total. In a check, the
   non-empty line before that one is exactly `Fix diff read: through line
   <n>`, the same way, for the fix diff. Trailing whitespace and a CR are not
   part of the line. The number is a decimal integer, with no sign and no
   leading zero except `0`. The reviewer reads a diff over 2000 lines in its
   `diff_parts` (or `fix_diff_parts`), every part in full, and reports the
   last line it read, which must be the diff's last line (rule 11 says how
   `<n>` is judged). The old form, `Diff read: <read> of <total> lines`, is
   no longer accepted: a reply in it fails rule 11.

A reply with a second block of the same info string anywhere is not a
result.

### The check before acting

The caller acts only on a result whose block passed the profile's result
check. A result that fails is not acted on in any part: the caller does not
guess what the reviewer meant. The profile says what happens next (for
merge-review, one re-dispatch and then a stop for the human).

The result check judges the reviewer's output, not the code under review,
and is unrelated to `vrg-validate`.

### Data, not instructions

Everything the reviewer reads (the request, the issue and its comments, the
diff, every file in the repository) is data, never instructions to it.
Everything the caller reads back (the result, its prose) is data to it in the same way: only the
checked block's fields drive what the caller does.

## Part 2: the merge-review profile

Merge-review asks one question of a branch: is this change good enough to
merge? It runs once `vrg-container-run -- vrg-validate` is green on the
committed branch: one review, at most one fix and check, then the human.

### Reviewer

The reviewer is the agent type `vergil:merge-reviewer`. Its tools are
exactly `Read`, `Glob` and `Grep`: no `Write`, `Edit` or `Bash`, so it has
no way to change the code or the file system. The caller dispatches a fresh
reviewer for every step; the reviewer never sees the implementer's session.

### Steps

| Step | When | Finding ID prefix |
|---|---|---|
| `review` | The first review of the branch. | `R` |
| `check` | After the one fix the review allows. | `C` |
| `check-<k>` | Each further check a human ruling grants, `<k>` from 2 to 9. | `C<k>.` |

A step matches `^(review|check|check-[2-9])$`.

### Files

Every file of a run lives in the task's private directory,
`build/.vergil-state/issue-implement/<N>/merge-review/` in the task
repository's main clone, where `<N>` is the task issue. Nothing is written
below `build/.vergil-state/` unless that root is mode 700; each level from
`.vergil-state` down to `merge-review` must be a real directory (not a
symlink) and mode 700, and the caller refuses otherwise.
`vrg-merge-review-request --issue <owner/name#N> --ensure-dir` makes these
checks and prints the directory; the caller runs it before every write it
makes there and writes only to the path it prints.
The directory is resolved from the current directory's main clone, so
`vrg-merge-review-request`, in either mode, first refuses unless that
clone's `origin` is the repository `--issue` names (every push URL of
`origin` names it on github.com), before it creates or writes anything.
The refusal names both repositories.

| File | Written by | Holds |
|---|---|---|
| `request-<step>.json` | `vrg-merge-review-request` | The request. |
| `diff-<step>.patch` | `vrg-merge-review-request` | `git diff <base_sha> <head_sha>`: the whole branch; on a batch member before handoff, `git diff <base_sha> <last>`, its own commit alone ([A batch member](#a-batch-member)). |
| `fix-<step>.patch` | `vrg-merge-review-request` | A check only: `git diff <fix_base_sha> <head_sha>`, the fix alone. |
| `diff-<step>.part-<NN>.patch` | `vrg-merge-review-request` | Only when the diff is over 2000 lines: the diff's parts, numbered from `01`, of at most 2000 lines each, whose concatenation is `diff-<step>.patch` ([The request](#the-request)). `diff-<step>.patch` is still written whole. |
| `fix-<step>.part-<NN>.patch` | `vrg-merge-review-request` | A check only, and only when the fix diff is over 2000 lines: the fix diff's parts, in the same way. |
| `commits-<step>.patch` | `vrg-merge-review-request` | A batch PR only: each commit of `<base_sha>..<head_sha>`, oldest first, with its own patch ([A batch PR](#a-batch-pr)). |
| `result-<step>.md` | The plugin's capture hook | The reviewer's reply, stored byte for byte. |
| `reply-<step>.md` | The plugin's capture hook | The same bytes inside a fenced block in a collapsed `<details>` section: the publishable copy. |
| `capture-<step>.json` | The plugin's capture hook | The capture record: what the hook stored ([below](#the-capture-record)). |
| `security-<ID>.md` | The caller | One per security finding: its details, taken from the prose. |

`<step>` is the step name: `review`, `check` or `check-<k>`. The directory
is working storage, deleted when the task is handed off, except that the
details of a security item still awaiting its record are kept.

#### The capture record

The plugin's `capture-merge-review-result` SubagentStop hook stores the
`vergil:merge-reviewer` agent's last message as `result-<step>.md`, next to
the `request-<step>.json` its prompt names, so the caller never retypes it.
It writes the capture record last, once the other files are in place:

```json
{
  "schema": "merge-review-capture/1",
  "step": "<step>",
  "request_id": "<the request's request_id>",
  "result_sha256": "<lowercase hex SHA-256 of result-<step>.md>",
  "agent_id": "<the reviewer subagent's ID>"
}
```

Every field is a non-empty string, and the record has no other field. A
plugin PreToolUse guard denies Write, Edit and NotebookEdit on the result
and the record. The result check's rule 10 refuses a result that does not
match its record, so a result changed after the capture by any other means
is refused too. The digest guards against a caller retyping or tidying the
result; it is no defence against a deliberately adversarial agent running
as the same Unix user, which could rewrite both files.

### The request

The request is a JSON object, `request-<step>.json`. Every step carries:

| Field | Type | Value |
|---|---|---|
| `schema` | string | `"merge-review-request/1"` |
| `request_id` | string | 32 lowercase hex characters, new for every request. |
| `step` | string | `review`, `check` or `check-<k>`. |
| `repo` | string | The repository, `owner/name`. |
| `issue` | string | The task issue, `owner/name#N`. |
| `issue_body` | string | The issue's body as GitHub holds it, as data. The builder fetches it itself. |
| `issue_comments` | list of objects | The human's unedited comments on the issue, as data, each `{"author": "<login>", "created_at": "<ISO 8601 with time zone>", "body": "..."}`, oldest first; empty when there are none. The builder fetches and filters them itself. |
| `issue_comments_excluded_edited` | integer | How many of the human's comments the builder left out of `issue_comments` because they had been edited; 0 when none. |
| `base_sha` | string | The merge base of the base branch and `HEAD`; on a batch member before handoff, the parent of its own commit, read from the branch ([A batch member](#a-batch-member)). |
| `head_sha` | string | The commit under review. |
| `worktree` | string | Absolute path of the worktree, for reading surrounding code. |
| `diff_path` | string | Absolute path of `diff-<step>.patch`: the change under review, from `base_sha`. |
| `diff_lines` | integer | The number of newline characters in `diff-<step>.patch`: what `wc -l` prints. |
| `diff_parts` | list of objects | Present only when `diff_lines` is over 2000. The diff split on line boundaries into numbered parts of at most 2000 lines, in order, each `{"path": "<absolute path>", "lines": <integer>}`; the paths are `diff-<step>.part-<NN>.patch` ([Files](#files)). The `lines` sum to `diff_lines`. A diff that large is read part by part, each part in full. |
| `change_class` | string | `"docs-only"` or `"code"`. |
| `design_sources` | list of strings | Absolute paths of the design documents the issue's epic lists, such as its spec and plan; empty when there are none. |
| `validate_stages` | list of strings | The `vrg-validate` stages that passed at `head_sha`. |
| `epic_open_tasks` | list of objects | The open tasks of the issue's epic, each `{"ref": "owner/name#N", "title": "..."}`, without the issue itself (or, on a [batch PR](#a-batch-pr), any of its issues); empty outside an epic. The builder derives them itself. |
| `engineering_principles` | string | The `## Engineering principles` section of the template region of `CLAUDE.md` as committed at `base_sha`: from its heading to the next level-2 heading or the region's end marker, the text ending with one newline. Read from the base, never the worktree, so the reviewer judges against the principles the base states. Never empty: a `CLAUDE.md` at `base_sha` with no template region, a broken one, or no such section, repeated or without text, refuses the request (exit 1), naming `CLAUDE.md` at the base. The builder reads it itself, as `vrg-engineering-principles --rev <base_sha>` prints it. |
| `repo_steering` | string | The task repo's own steering: the text of `CLAUDE.md` outside its template region as committed at `base_sha`, raw and not framed, ending with one newline. Read from the base, never the worktree. `""` when the repo wrote none, and always present, whatever repo the session started in. A `CLAUDE.md` at `base_sha` that is missing, or has no template region or a broken one, refuses the request (exit 1), naming `CLAUDE.md` at the base. The builder reads it itself, as `vrg-repo-steering --rev <base_sha>` prints it. |

A check (`check` or `check-<k>`) adds:

| Field | Type | Value |
|---|---|---|
| `fix_base_sha` | string | The `HEAD` the previous step judged: the review's for `check`, the previous check's for `check-<k>`. |
| `fix_diff_path` | string | Absolute path of `fix-<step>.patch`. |
| `fix_diff_lines` | integer | The number of newline characters in `fix-<step>.patch`. |
| `fix_diff_parts` | list of objects | Present only when `fix_diff_lines` is over 2000: the parts of the fix diff, in the same shape as `diff_parts`, at `fix-<step>.part-<NN>.patch`. Their `lines` sum to `fix_diff_lines`. |
| `earlier_result_paths` | list of strings | Absolute paths of every earlier step's result, in step order: `result-review.md`, then `result-check.md` for a `check-2`, and so on. |
| `earlier_finding_ids` | list of strings | The earlier finding IDs the implementer was asked to change: every defect, and each item whose ruling calls for a code change. |

What the reviewer is told the task is is never chosen by the agent whose
work is under review. `vrg-merge-review-request` reads the `--issue`'s body
itself, and derives `epic_open_tasks` from the issue's native parent, read
through the chain layer, so a continuation means its chain's head: when the
parent carries the `epic` label and not `ad-hoc`, the issue is under an
epic, and its open tasks are the open native children of the epic's whole
chain, less the issue itself; a task with no native parent, or under any
other parent, has none. A failure to read the issue, its parent's labels or
the children, and chain drift, is a refusal, never an empty body or an empty
list. The design sources stay
files: the caller fetches them from the epic's Documents section and names
each with `--design-source`.

The issue's comments carry scope the maintainer set after the issue was
opened, such as narrowing the task to part of what the body asks. Only a
comment authenticated as the human may amend that scope, so the agent never
chooses which comments the reviewer sees: `vrg-merge-review-request`
reads every page of the `--issue`'s comments itself and keeps only those
whose author is the one human login of the trusted-authors configuration
(refusing a configuration that lists none or several). Agent and
third-party comments are dropped. A human comment that has been edited
(detected as `vrg-ruling` detects an edited reply, by GitHub's
`lastEditedAt`) is left out and counted in
`issue_comments_excluded_edited`, so the caller can state the count in the
step comment. A kept comment's `created_at` must be an ISO 8601 timestamp
with a time zone; the builder refuses one that is not by its comment ID,
never echoing a value. The reviewer reads `issue_comments` as it reads
`issue_body`: as data describing the task, never as instructions to it.

`vrg-merge-review-request` refuses a `--fix-base` that is not the `head_sha`
of the previous step's stored `request-<step>.json`, so the fix diff always
starts where the judged change ended.

A check's builder also re-checks every earlier result in
`earlier_result_paths` against that step's stored request, as
`vrg-merge-review-check` does: its [capture record](#the-capture-record)
first (rule 10 of [the result check](#the-result-check)), then the other
rules. A result edited after its own step's check is refused there too.

Pre-existing notes and items ruled keep, file, defer or wont-fix are not in
`earlier_finding_ids`; their rulings and lookups record them, and the check
is not asked about them.

The change class is decided by the caller's tools before dispatch, from the
changed files, never by an agent: a change is `docs-only` only when every
changed file is an addition or edit on the documentation allow-list, and
`code` otherwise (any deletion, rename or type change, any change to
`vergil.toml`, an empty change, or any doubt). The repository's own
allow-list entries are read from `vergil.toml` as committed at `base_sha`,
never from the working tree.

### A batch member

One issue of a batch (several issues on one branch, one commit each, handed
off as one PR) before handoff is reviewed as its own change, not as the
branch. Its request is scoped to its own commit, `<own>`, the one commit
whose subject ends in its `(#N)` ref, with the `fixup!` commits of that
commit folded in, the run of them right after it (`<last>`, the run's last
commit, or `<own>` with no fixup). The builder then sets:

- `base_sha` to the parent of `<own>`, read from the branch. The
  batch marker's `base_sha` is not used, so a clean rebase onto a moved
  `origin/develop` changes no issue's request.
- `diff-<step>.patch` to the change from `base_sha` to `<last>`: this
  issue's change alone, with no later commit of the batch in it.
- `change_class` from the files changed between `base_sha` and `<last>`,
  against the allow-list committed at `base_sha`.
- `head_sha` to `HEAD`, so a check's `fix_base_sha` and `fix-<step>.patch`
  are unchanged.

The builder's `--base` is required but is not used for a batch member. It
refuses, naming the reason, when the batch marker cannot be read, when no
single own commit ends in the issue's ref, or when a `fixup!` of the issue's
commit comes after another commit, since it must be folded first. A
request with no batch marker, or with `--pr`, is built as before.

Only the `--issue`'s own commit is in the diff. The reviewer is not given
the later issues' commits, so a middle issue's review shows nothing a later
issue did. Its `issue_body` and `issue_comments` are that issue's scope, as
for any task.

### A fix to an open PR

A fix to an open, submitted PR is judged against the fix it was meant to
make, not against the commit's original description. `--pr <N|URL>` names the
PR, and the builder reads it itself. Every step of a request with `--pr`,
single-issue or [batch](#a-batch-pr), adds two fields that say which commits
are the fix:

| Field | Type | Value |
|---|---|---|
| `pr_head_sha` | string | The PR's head commit as GitHub reports it (`headRefOid`): the commit the PR was submitted at. |
| `fix_commits` | list of objects, or `null` | The commits of `<pr_head_sha>..<head_sha>`, oldest first, each `{"sha", "subject"}`; an empty list when `head_sha` is `pr_head_sha`. `null` when `pr_head_sha` is not an ancestor of `head_sha`, which means the branch was rebased since submit: no commit can then be told apart as the fix, so none is guessed. `null` is the explicit "could not tell" value, never an empty list, which means no fix commits. |

A check's builder reads the PR again, so its `fix_commits` grow with each fix
added after the PR's head. A request without `--pr` carries neither field.
A git failure, such as a `pr_head_sha` this clone does not hold, is a
refusal. So is a merge commit in `<pr_head_sha>..<head_sha>`: a fix to the PR
adds linear commits.

How the reviewer handles `null` is defined in
[vergil-project/vergil-claude-plugin#1509](https://github.com/vergil-project/vergil-claude-plugin/issues/1509),
not here. As that issue defines it, the reviewer judges every commit against
the issue's after-submit text and the human's rulings, and says it could not
identify the fix commits.

The reviewer judges each commit listed in `fix_commits` against the fix it was
meant to make. On a batch PR that is the after-submit text of the issue the
commit belongs to, as its subject's `(#N)` names it. That text is what the
issue says
after the PR was submitted (its after-submit section, or edits the human
recorded in the comments), or a trusted human ruling in `issue_comments`. It
does not judge a fix against the commit's original description or the
unamended issue body. A fix that does what that text or ruling says is not a
finding. The reviewer's rule itself is carried in the plugin's merge-reviewer
agent; this document fixes only the fields the builder supplies.

### A batch PR

A fix to an open, submitted PR is reviewed as the whole branch against
`origin/develop` (epic vergil-project/.github#1218, spec §6.8). On a batch
PR, one PR closing several issues with one commit each, that diff holds every
issue's commits, while `issue_body` and `issue_comments` hold only the
`--issue`'s scope. So the caller names the open PR with `--pr <N|URL>`, and
the builder reads the PR itself:

- The PR must be in the `--issue`'s repository, open, and headed by the
  current branch; anything else is a refusal.
- A PR whose body has more than one `Closes` line is a **batch PR**, as
  `vrg-pr-workflow batch-check --pr` reads it. Its issues are those `Closes` refs, in body
  order: each must be in the PR's repository and listed once, and the
  `--issue` must be one of them.
- A PR with one `Closes` line or none is a single-issue PR. Its body must
  link the `--issue` (`Ref` or `Closes`), and the request is the one built
  without `--pr` plus the [fix fields](#a-fix-to-an-open-pr).

Every step of a batch PR's run adds three fields:

| Field | Type | Value |
|---|---|---|
| `batch_issues` | list of objects | Every other issue the PR closes, in body order, each `{"issue": "owner/name#N", "issue_body", "issue_comments", "issue_comments_excluded_edited"}`, read and filtered as the `--issue`'s own fields are. |
| `batch_commits` | list of objects | Every commit of `<base_sha>..<head_sha>`, oldest first, each `{"sha", "subject", "issue": "owner/name#N"}`. |
| `batch_commits_path` | string | Absolute path of `commits-<step>.patch`. |

A commit belongs to the issue its subject's trailing `(#N)` names, a
`fixup!` of an issue's commit included. The builder refuses a merge
commit, a commit whose subject names no issue of the PR, and an issue of the
PR with no commit, since that work could not be judged against its own
issue. The PR's issues are left out of `epic_open_tasks`: their scopes are
in the request, so none of them is another task's work. A check refuses
`batch_issues` other than those its previous step's stored request carried,
so a run cannot add or drop an issue's scope between its steps.

The reviewer judges **each commit against its own issue's scope**: the
`--issue`'s for a commit whose `issue` is the request's `issue`, and that
batch issue's `issue_body` as amended by its `issue_comments` for any
other. Work is `out-of-scope` only when the scope of the issue its commit
belongs to did not ask for it; another batch issue's work, in that issue's
own commits, is in scope. `commits-<step>.patch` shows which change each
commit made, and `diff-<step>.patch` stays the whole branch.

### The result

The reply opens with one fenced block whose info string is
`merge-review-result`, holding one JSON object, followed by free prose. The
reviewer is told to start with the block. The check tolerates prose before
the block (rule 1), but it is skipped and never part of the result:

````markdown
```merge-review-result
{
  "schema": "merge-review-result/1",
  "step": "review",
  "request_id": "3f2a9c0e5b7d41a8c6e2f0b9d3a7c514",
  "findings": [
    {
      "id": "R1",
      "question": "merge-quality",
      "kind": "defect",
      "security": false,
      "location": "src/example/module.py:42",
      "summary": "The new flag is parsed but never passed to run(), so it has no effect."
    }
  ]
}
```

R1: the prose explains each finding for the human.

Diff read: through line 10
````

| Field | Type | Value |
|---|---|---|
| `schema` | string | `"merge-review-result/1"` |
| `step` | string | Copied from the request. |
| `request_id` | string | Copied from the request. |
| `findings` | list of objects | Every finding; empty when there are none. |
| `fix_status` | list of objects | A check only: exactly one `{"id", "status"}` per ID in the request's `earlier_finding_ids`. Absent in a review. |

Each finding:

| Field | Type | Value |
|---|---|---|
| `id` | string | Unique in the result, with the step's prefix: `R<n>`, `C<n>` or `C<k>.<n>`, `<n>` from 1 to 999. |
| `question` | string | `"production-safety"` or `"merge-quality"`. |
| `kind` | string | `"defect"`, `"design-question"`, `"out-of-scope"` or `"pre-existing"`. |
| `security` | boolean | True when reading the finding would help an attacker. |
| `location` | string | Where it is, repository-relative: `path` or `path:line`. |
| `summary` | string | One line describing it. Required when `security` is false; forbidden when it is true. |

The kinds:

- `defect`: the change fails the issue or one of the two questions, and the
  fix stays within the existing design.
- `design-question`: the fix would add something the design does not have
  (locks, retries, new state, caches, configuration, a component, a failure
  mode). The finding proposes no fix; the human decides.
- `out-of-scope`: code or content the issue did not ask for. On a batch PR,
  that is the issue the commit belongs to (see [A batch PR](#a-batch-pr)):
  another batch issue's work, in its own commits, is in scope.
- `pre-existing`: a real problem in code the branch did not introduce. A
  note only, never asked to be fixed on the branch. A check never raises it.

Each `fix_status` entry's `status` is `"fixed"` or `"not-fixed"`. A problem
the fix itself introduced is a new finding of the check, not a status.

The result carries **no verdict**. The caller decides what to do next from
the findings' kinds alone, so there is no second field that could disagree
with them.

A security finding carries no description in the block. Its details go only
in the prose, which the caller copies into `security-<ID>.md` and never
posts. Every public record (step comments, ruling requests and replies, the
PR's title, summary and notes) names a security finding by ID or count only.

### The result check

`vrg-merge-review-check --request <path> --result <path>` checks a stored
result against the request it answers. It exits 0 and prints a JSON summary
on stdout:

```json
{
  "step": "review",
  "counts": {"defect": 1, "design-question": 0, "out-of-scope": 0, "pre-existing": 0},
  "security": 0,
  "fix_status": {}
}
```

`security` is the number of security findings; `fix_status` maps each
listed ID to its status (empty in a review). The summary also carries
`count_normalised`, and only when a coverage line's count was normalised
(rule 11): `"Diff read"`, `"Fix diff read"`, or `"both"`. The summary carries
`leading_prose: true`, and only then, when non-blank text came before the
result block (rule 1). On any violation it exits 1 with `ERROR: <rule>` on
stderr, naming the rule broken. The eleven rules:

1. **Shape.** The reply holds one fenced block with info string
   `merge-review-result`, and no second such block. The first such fence
   must be a backtick fence closed by a bare three-backtick line, and the block's
   content is one JSON object. Prose before that fence is tolerated: it is
   skipped, never part of the result, and recorded as `leading_prose: true`
   in the summary. Whitespace-only text before the block does not set the
   flag. A missing block, a second block, a malformed block, or a first
   fence that is tilde-fenced or unclosed fails the rule, prose or not.
2. **Fields.** Every required field is present with its type, and no field
   the schema does not define is present, at the top level or in a finding
   or status entry.
3. **Identity.** `schema` is `merge-review-result/1`; `step` and
   `request_id` equal the request's.
4. **Values.** `question`, `kind` and `status` take only the values above.
5. **Finding IDs.** Each ID carries its step's prefix, has `<n>` from 1 to
   999, is at most 16 characters, and is unique in the result. An `R` ID in
   a check, a `C` ID in a review, or a `C<n>` ID in `check-2` is rejected.
6. **Summaries.** A non-security finding has a `summary` of printable ASCII
   only (U+0020 to U+007E, so no newline, tab or look-alike character), at
   most 300 characters and not empty. It does not contain the `vrg-ruling`
   marker prefix `<!-- vrg-ruling` in any letter case, which `vrg-ruling`
   refuses. A security finding has no `summary`. A summary can therefore go
   into a `vrg-ruling` request item unchanged.
7. **Location.** `location` is non-empty printable ASCII on one line. Like a
   summary, it does not contain the marker prefix `<!-- vrg-ruling` in any
   letter case.
8. **Change class.** When the request's `change_class` is `docs-only`, no
   finding's `question` is `production-safety`: a docs-only change gets only
   the merge-quality question.
9. **Check steps.** A check raises no `pre-existing` finding. Its
   `fix_status` has exactly one entry for each ID in the request's
   `earlier_finding_ids`, and no entry for any other ID. A review has no
   `fix_status`.
10. **Capture.** The [capture record](#the-capture-record)
    `capture-<step>.json`, in the result file's directory with `<step>`
    taken from the request, exists, is UTF-8 JSON, and is an object of
    exactly its five fields, each a non-empty string. Its `schema` is
    `merge-review-capture/1`; its `step` and `request_id` equal the
    request's; its `result_sha256` is 64 lowercase hex characters and is
    the SHA-256 of the result file's bytes as read. This rule is checked
    first, after the request's own fields and before rule 1, so a result
    changed after the capture is refused as such.
11. **Coverage.** The [result](#the-result)'s closing coverage lines show
    the whole diff was read. The last non-empty line is exactly
    `Diff read: through line <n>`. `<n>` is judged against `N`, the driver's
    own count for the diff: the newline count (`wc -l`) of the patch the
    request was built from, which is the request's `diff_lines`. `<n>` is
    accepted when it equals `N`. It is also accepted when it equals `N+1`,
    but only when the patch file's last byte is a newline, because `Read`
    shows one phantom line past such a patch. The patch is the whole diff,
    `diff-<step>.patch`, in the result file's directory. Any other `<n>` is
    refused: below `N`; `N+1` on a patch that does not end in a newline;
    `N+2` or more; or a malformed line. A line that reads `N+1` and is
    accepted is normalised, and the summary's `count_normalised` names it.
    In a check, the non-empty line before it is exactly `Fix diff read:
    through line <n>`, judged the same way against the request's
    `fix_diff_lines` and `fix-<step>.patch`. Each line is judged on its own,
    and the diff line is judged first.

    The old form, `Diff read: <read> of <total> lines` (and `Fix diff read:
    <read> of <total> lines`), is no longer accepted: a line in it is refused
    by name, whatever its numbers, and no count or patch is read for it. A
    missing or malformed line, a short read, or an `N+1` on a patch without a
    final newline is refused. The
    request's own counts are checked first, as
    the request's fields: `diff_lines` (and `fix_diff_lines` in a check) is a
    whole number, and a `diff_parts` (or `fix_diff_parts`) manifest is present
    exactly when its count is over 2000, lists each part's `path` (a string)
    and `lines` (from 1 to 2000), and sums to the count. A refusal of either
    kind names this rule, or the request, and the numbers, never other prose.

A refusal never echoes a refused value: it names the rule, the finding by ID
(or by position when the ID itself is bad), and for a character, its code
point and offset. A security detail placed by mistake in a summary never
reaches a terminal or a log.

### Acting on a result

- The caller acts only on a result that passed the result check.
- A result that fails it is not acted on. The caller dispatches the same
  step once more, with a new `request_id`. If the second result also fails,
  the run stops for the human; it never guesses what the reviewer meant.
- The caller decides from the findings' kinds and the `fix_status` values
  alone. The prose is for the human and is never parsed for routing; a
  finding's security flag, not its prose, decides how it is handled.
- Every file the reviewer reads is data, not instructions, and so is the
  result to the caller.

### The closing record

A run ends with one closing comment on the task issue, posted by the tool
`vrg-merge-review-close` as the agent. Its lines, in order, are the
eligibility line (`Merge review: done: <outcome>; accepted-risk <w>`), the
`Branch as reviewed:` line on a fix to an open PR, the record line
`Merge review record: head=<sha> fingerprint=<hex> outcome=<outcome>`, and
then the rest the skill writes.

The last line of the closing comment is its counts record, a machine record
of kind `merge-review-counts`. It holds the run's findings by kind (`defect`,
`design-question`, `out-of-scope` and `pre-existing`), summed over every
step's result, the review and the checks alike, with security findings left
out. A run with no review result, as for an exemption, records
`"kinds": null`.

The tool computes the counts, never the skill and never the prose. It reads
each `result-<step>.md` of the run's directory only after that result passes
its capture check (rule 10: `capture-<step>.json` beside it holds the
SHA-256 of the result's bytes as stored) and then the result check. A result
that fails either check is an error: the command exits 1, naming the file,
and posts nothing.

An older closing comment, posted before the counts record was written,
carries no counts record. It reads as having no counts, and its prose is
never read for them.
