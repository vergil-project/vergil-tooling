# vrg-design-sources

**Installed as:** `vrg-design-sources` (Python console script)

**Source:** `src/vergil_tooling/bin/vrg_design_sources.py` (library:
`src/vergil_tooling/lib/design_sources.py`)

Writes a task's **design sources** for a review: the spec and the plan of the
task's epic. An epic's design documents live in one directory of its home
repo (the org's `.github`): `epics/<N>-<slug>/`, with `spec.md`, `plan.md` and
`retrospective.md`, `<N>` the epic's own number. The directory is found in the
tree of the home's `develop` branch, never from the epic body's Documents
links, which are display only. A proxy task reads its primary's sources, from
the primary's home.

## Usage

```text
vrg-design-sources fetch --issue <owner>/<repo>#<N> --out <dir>
```

| Argument | Meaning |
|---|---|
| `--issue` | The task: `owner/repo#N`, or `#N` in the current repo |
| `--out` | The directory to write the sources into |

## What is written

Each source is written into `--out` as `design-<n>-<basename>`, `<n>` its
index from 0 in the list below:

| Kind | Written as | Content |
|---|---|---|
| `spec` | `design-0-spec.md` | The spec, exactly as committed |
| `plan` | `design-1-plan.md` | The plan without its Evolution log |

The Evolution log is the section under the exact heading
`## Evolution during execution`, up to the next level-2 heading or the end of
the file. It is a record of the run, so a review does not read it. A heading
inside a fenced code block is not the section's heading. A plan with that
heading twice is refused with exit 4, since its section is ambiguous.

The command prints a JSON list, one object per source written:

```json
[{"kind": "spec", "path": "epics/12-x/spec.md", "file": "/tmp/out/design-0-spec.md"}]
```

| Key | Value |
|---|---|
| `kind` | `spec` or `plan` |
| `path` | The source's repo-relative path in the epic's home |
| `file` | The file written |

The sources are fetched into `FETCH_HEAD` in the current repo, with
`git fetch --no-tags <home> develop`, and listed with `ls-tree`. The archive
(`epics/archive/`) is never read.

## Exit codes

| Exit | Meaning |
|---|---|
| 0 | The sources were written |
| 3 | No design source: an ad-hoc task, a task with no parent epic, a parent that is not an epic or an archived epic, or an epic whose directory has no spec or plan yet. The message names which |
| 4 | The sources cannot be determined, so nothing may be reviewed without them: a proxy task whose primary cannot be resolved (a link that drifted, or a body that cannot be read or is untrusted) or whose primary has no spec or plan, an epic with more than one directory, chain drift while resolving the task's epic (`chain drift:` on stderr), or a plan with the Evolution heading more than once (the stderr message names the path and the ambiguous Evolution log). The message names which |
| 1 | A bad ref, a failed read or fetch, a plan that cannot be read as UTF-8, or a failed write |
| 2 | Bad arguments |
