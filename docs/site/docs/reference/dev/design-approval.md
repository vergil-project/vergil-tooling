# vrg-design-approval

**Installed as:** `vrg-design-approval` (Python console script)

**Source:** `src/vergil_tooling/bin/vrg_design_approval.py` (library:
`src/vergil_tooling/lib/design_approval.py` and
`src/vergil_tooling/lib/design_guard.py`)

Approves a change to an open epic's design, **as the human**. An epic's
design is its `spec.md` and `plan.md` in its one directory in the epics'
home repository (`owner/.github`). Once published, a change to either file
of an open epic, and a new directory for an epic that already has one, may
not merge until the human has approved that exact change on the epic issue.
The approval is a comment the human posts with this command. The guard
that checks the branch reads only the human's own unedited comments, so an
agent cannot approve its own design change.

The rule is narrow:

- Only a modify, rename or delete of a spec or plan is guarded, and the
  files added to a new directory of an epic that already has one. A new
  `notes.md` or `retrospective.md` in an existing directory is never
  guarded, and a retrospective is never guarded in any case.
- A rename between the spec and plan paths is a rename. A spec or plan
  renamed to any other path is a `delete` of the old path, with its base blob,
  so an approval covers it in the same form as any other delete.
- A plan change that only appends to its Evolution log is passed without an
  approval. It must add lines and remove none, leave the plan's other text
  byte for byte unchanged once its Evolution section is dropped, and leave
  exactly one Evolution section in the head. The blank lines directly before
  a newly created `## Evolution during execution` heading are padding, since
  markdownlint needs a blank line before a heading, so a section created after
  one or more blank lines still passes. Any other line added above the section,
  or anywhere else in the plan, makes the change an ordinary one.
- A closed epic is not guarded.
- There is no exemption by task, label or pull request.

The guard runs at submit, when a PR is armed, on every tooling push to an open
PR, and in CI through `vrg-design-guard`. When a change needs an approval, the
check prints the command to hand the human:

```text
vrg-design-approval --base <base> --head <head>
```

It is a human-only command, like [`vrg-scope-change`](scope-change.md). The
human runs it in their own shell, in the clone of the epics' home that holds
the change, logged in to `gh` as themselves; never through `!` in an agent
session, whose shell carries the agent's identity.

On a forge clone, where the epics' home is on the local forge, the command
works the same way with three differences. The home is the one `owner/repo`
the clone's `origin` names, and the command refuses when that origin names no
single repository. The login its credentials post as is read with
`GET /user` on the human's own forge token (not `gh`), and must be the human
login; an agent guest's token, whose login is the agent's, is refused. Each
approval is posted through the forge. The forge keeps no edit history, so an
approval read there is never edited: the edited-comment refusal below never
fires on the forge.

## Usage

```text
vrg-design-approval --base <ref> [--head HEAD]
```

| Flag | Meaning |
|---|---|
| `--base` | The base ref. The changes are those from its merge base with the head |
| `--head` | The head ref (default `HEAD`) |

The changes are computed by the same diff the guard uses, so the command
shows what the guard would refuse. Changes that need no approval (an
Evolution-only plan change, a change to a closed epic, a change already
approved) are left out.

## The comment

The command posts one comment per epic that has changes to approve. Each
comment is a fixed first line, a blank line, one prose line per change for
people, a blank line, and the approval's machine record as its last line.
The prose is never read. For a change to `epics/12-a/plan.md` with its
blobs, the comment is:

```text
Design-source approval

- modify epics/12-a/plan.md (base aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa -> head bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb)

<!-- vergil-record {"changes":[{"base_blob":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","head_blob":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","op":"modify","path":"epics/12-a/plan.md"}],"kind":"design-source-approval","v":1} -->
```

The record is the `design-source-approval` kind, version 1, from the machine
records described in [Machine records](machine-records.md). Its `changes` list
has one entry per change, and each entry carries exactly the fields its op
needs:

| Op | Fields |
|---|---|
| `modify` | `op`, `path`, `base_blob`, `head_blob` |
| `rename` | `op`, `path` (the new path), `old_path`, `base_blob`, `head_blob` |
| `delete` | `op`, `path`, `base_blob` |
| `add` | `op`, `path`, `head_blob` |

A blob is the git object SHA of the file at the merge base (`base_blob`) or
at the head (`head_blob`). An approval matches a change only when the op,
the paths and both blobs are equal, so a further edit of the file, on the
same branch or after a rebase onto a changed base, needs a fresh approval.
A blob that is the same after a rebase still matches.

## What it does

In order, it:

1. refuses in an agent identity mode, after parsing arguments (so `-h` or
   `--help` prints the full usage to any identity, and exits 0);
2. refuses unless stdin and stdout are both interactive terminals;
3. refuses unless the trusted-authors configuration lists exactly one human
   login and the login its credentials post as (`gh api user`, or on a forge
   clone `GET /user` on the forge token) is that login;
4. computes the design-source changes from the merge base of `--base` and
   `--head`, and keeps those that need an approval: on an open epic, not
   Evolution-only, and matched by no approval the human has already posted.
   If none needs one, it says so and exits 0, posting nothing;
5. groups the changes by epic and renders each epic's comment;
6. refuses, posting nothing for any epic, when an epic's exact approval
   comment by the human has been edited. An edited comment is not an approval,
   and is never taken as already posted, so the message names the comment and
   says to delete it on the epic and run the command again. It skips an epic
   whose unedited exact comment the human has already posted, and says which
   comment it is;
7. prints each comment exactly as it will be posted, between delimiter
   lines, with its byte length and SHA-256, and asks once,
   `Post <n> design-source approval(s) as <login>?`;
8. on yes, reads each epic's comments again and refuses, posting nothing, if
   any of them changed while the prompt waited;
9. posts each comment exactly as it showed, once per epic, and prints each
   new comment's ID on stdout.

On no, it exits 1 and posts nothing, so the command can be run again.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Every needed approval is posted, or none was needed |
| 1 | A refusal, a declined prompt or an error; nothing was posted for any epic that the message does not say was posted |
| 2 | A usage error |

## Failures after a post

Each epic's comment is posted at most once, and a failed post is never
retried. If a post fails, the error says whether the comment did not land
(re-running is safe) or that its outcome cannot be told. Re-running settles
the last case: an approval that landed is read back by the guard, so the
re-run finds nothing left to approve, or skips it as already posted.

## See also

- [Human Replies guide: Design-source approvals](../../guides/human-replies.md#design-source-approvals)
- [vrg-scope-change reference](scope-change.md)
- [Machine records](machine-records.md)
