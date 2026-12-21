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

When the home is on the local forge (the clone's `origin` is the forge), the
sources are read from the forge instead: the epic is found through the forge's
dependency links, and `develop` is fetched from the forge origin. The forge has
no proxy or continuation epics, so a task of one is undetermined there (exit 4).

## Usage

```text
vrg-design-sources fetch --issue <owner>/<repo>#<N> --out <dir> [--rev <ref>]
```

| Argument | Meaning |
|---|---|
| `--issue` | The task: `owner/repo#N`, or `#N` in the current repo |
| `--out` | The directory to write the sources into |
| `--rev` | Read the sources from `<ref>`'s tree in the current clone, with no fetch, instead of the home's `develop`. The clone's `origin` must be the epic's home, on github.com or on the local forge |

`--rev` is for a rebase task's merge review, where the design sources are the
spec and plan of the branch under review, which the task's own diff replaces on
`develop`. Without `--rev` the command is unchanged.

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
(`epics/archive/`) is never read. On the forge, `<home>` is the forge origin's
URL for the home repo (`<forge>/<owner>/<repo>`), and the epic is read from the
forge: the one issue that depends on the task and carries the `epic` or
`archive` label. Other dependents are ordering links and are ignored. A task
with two such dependents is undetermined (exit 4).

With `--rev <ref>` nothing is fetched. `<ref>` is resolved in the current clone
(`git rev-parse --verify --quiet <ref>^{commit}`), and the sources are listed and
read from that commit instead of `FETCH_HEAD`. The clone's `origin` must be the
epic's home, so the sources are read from the home's own tree. The origin may be
a github.com remote or a forge remote for the home. Everything else, the paths,
the names, the JSON listing and the Evolution log, is the same as without
`--rev`.

With `#N` the task's repo is the current clone's `origin` on the forge, and
`owner/repo#N` names it outright.

## Exit codes

| Exit | Meaning |
|---|---|
| 0 | The sources were written |
| 3 | No design source: an ad-hoc task, a task with no parent epic, a parent that is not an epic or an archived epic, or an epic whose directory has no spec or plan yet. The message names which |
| 4 | The sources cannot be determined, so nothing may be reviewed without them: a proxy task whose primary cannot be resolved (a link that drifted, or a body that cannot be read or is untrusted) or whose primary has no spec or plan, a task of a proxy or continuation epic on the forge (the forge holds neither), a forge task with more than one epic, an epic with more than one directory, chain drift while resolving the task's epic (`chain drift:` on stderr), or a plan with the Evolution heading more than once (the stderr message names the path and the ambiguous Evolution log). The message names which |
| 1 | A bad ref, a failed read or fetch (a failed forge read included), a plan that cannot be read as UTF-8, or a failed write. With `--rev`: a `<ref>` that does not resolve to a commit, or a clone whose `origin` is not the epic's home (the message names both the origin repo and the home; an origin on neither github.com nor the forge is named as such, without its URL) |
| 2 | Bad arguments |
