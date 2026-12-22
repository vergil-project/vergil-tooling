# vrg-design-guard

**Installed as:** `vrg-design-guard` (Python console script)

**Source:** `src/vergil_tooling/bin/vrg_design_guard.py` (library:
`src/vergil_tooling/lib/design_guard.py`, and the refusals in
`src/vergil_tooling/lib/pr_path.py` and `src/vergil_tooling/bin/vrg_submit_pr.py`)

Checks a branch's design-source changes against the human's approvals, for the
host and for CI. The rule itself is set out in the
[vrg-design-approval reference](design-approval.md): a change to an open epic's
spec or plan, and a new directory for an epic that already has one, needs the
human's approval of that exact change before it can merge.

`vrg-design-guard` only reads. It posts nothing, it needs no identity, and it
is not a `vrg-validate` stage. The same check runs in three places:

- `vrg-design-guard`, run by a human on the host or by CI;
- `vrg-submit-pr`, before anything is pushed or a PR is opened;
- the one PR path, when it arms a PR and when a tooling push goes to an open PR.

A refusal names the change and the approval command for the human to run
(`vrg-design-approval`). An agent cannot run that command, so the change waits
for the human. In a clone whose `origin` is on the local forge, the epic is
read from the forge, and the refusal says the approval cannot be recorded on
the forge yet instead of naming the command, because `vrg-design-approval`
refuses there. A judgement of an epic as it stood at a merge time (the audit's)
is refused on the forge, which keeps no close time.

## Where it guards

Only in a clone whose `origin` is an org's `.github` (the epics' home) and that
has an `epics/` tree, at the merge base or at the head. In any other repository,
it prints the line below and exits 0:

```text
design-guard: no epics tree; nothing to guard
```

## Usage

```text
vrg-design-guard --base <ref> [--head HEAD] [--json]
```

| Flag | Meaning |
|---|---|
| `--base` | The ref the change is judged from, required. The comparison is with its merge base with `--head`, so a base that has moved on does not change the result. CI passes `origin/$GITHUB_BASE_REF` |
| `--head` | The ref of the change (default `HEAD`) |
| `--json` | Print the result as one JSON object instead of text |

The base must have a merge base with the head. If it has none, the command
fails and names the ref.

## Output

On a change that needs an approval, the text lists each change and the command
for the human:

```text
design-guard: 1 design-source change(s) need the human's approval:
  modify epics/12-a/plan.md
the human runs: vrg-design-approval --base origin/develop --head <sha>
```

With `--json`, the result is one object:

```json
{
  "guarded": true,
  "violations": [
    {
      "op": "modify",
      "path": "epics/12-a/plan.md",
      "old_path": null,
      "base_blob": "<sha>",
      "head_blob": "<sha>"
    }
  ],
  "command": "vrg-design-approval --base origin/develop --head <sha>"
}
```

On a clone whose `origin` is on the local forge with violations, `command` is
`null` instead, since no approval can be recorded there yet, and a `note` key
holds the same wording the text gives in its place: `the design-source approval
cannot be recorded on the forge yet`. No `vrg-design-approval` command appears in
that output. A forge clone with no violations has no `note`, as its text output
prints no forge step.

`guarded` is `false`, with an empty `violations` list and a `null` command, when
the repository is not guarded. A failure is never printed as a result: it goes
to stderr, prefixed `design-guard:`, and the exit code is 1.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | No change needs an approval, or the repository is not guarded |
| 3 | Changes need an approval; each is listed with the `vrg-design-approval` command |
| 1 | A failure, named: a base with no merge base, an epic or approvals that cannot be read (including a missing token), or any other error. The guard never passes on a failed read |
| 2 | A usage error |

## What a refusal says

A submit, an arm or a tooling push that the guard holds fails with a message of
this form, and nothing is pushed or opened:

```text
the design-source guard refuses it: modify epics/12-a/plan.md needs the human's
approval first; the human runs: vrg-design-approval --base origin/develop --head <sha>
```

A failure to judge (the epic, its approvals or the git diff cannot be read) is
refused the same way, with the reason. It is never taken as a pass.

## See also

- [vrg-design-approval](design-approval.md): the rule, and the command that
  gives the approval.
- [CLI tools overview](../cli-tools-overview.md#vrg-design-guard).
