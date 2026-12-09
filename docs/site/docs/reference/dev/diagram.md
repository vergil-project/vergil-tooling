# vrg-diagram

**Installed as:** `vrg-diagram` (Python console script)

**Source:** `src/vergil_tooling/bin/vrg_diagram.py` (libraries:
`src/vergil_tooling/lib/diagram.py` for `render`,
`src/vergil_tooling/lib/delivery_table.py` for `task-graph`)

`vrg-diagram` has two subcommands: `render` turns D2 diagram sources into SVG,
and `task-graph` writes a plan's task graph into the plan from its delivery
table. The two are described in turn below.

## render

Renders D2 diagram sources to SVG. The D2 binary is pinned in the dev
container image (`vergil-containers`, `docker/pins`) at version `0.10.1`,
and every render uses the ELK layout engine (`--layout elk`), so every
machine produces the same picture from the same source. The layout and the
version are fixed by the fleet: a change to either changes every picture, so
it is made by a human bump of the pin, never by this command.

`vrg-diagram` is a thin wrapper. It runs D2 and checks nothing in the
source: D2's own output is trusted and not tested here. No `vrg-validate`
stage looks at diagrams, so an author runs this command on the documents
they publish.

### Usage

```text
vrg-container-run -- vrg-diagram render [PATH ...]
```

- With `PATH`, each named `.d2` file is rendered.
- With no `PATH`, every `*.d2` in the repository is rendered: each one git
  lists as tracked or untracked and does not ignore. A new source is found
  before its first commit.

Each SVG is written beside its source, under the source's name with a
`.svg` suffix. The render goes through a temporary file, so a failed render
never leaves a partial picture behind.

### Behaviour

- **Dev container only.** Outside the dev container the command refuses
  with exit 1 and a message naming `vrg-container-run`, as `vrg-validate`
  does. The pinned binary is not on the host.
- **Every source is attempted.** A problem with one source does not stop the
  others. Each problem is printed on its own stderr line, naming the file:
  a source that does not exist, a source D2 cannot parse (with D2's own
  message), or a failed git discovery.
- **No source is a problem.** When there is no `PATH` and the repository has
  no `.d2` source, the command exits 1 with a message saying so. It never
  exits 0 without rendering anything.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Every source rendered; the SVG path of each is printed on stdout |
| 1 | A problem: a source failed or is missing, discovery failed, no source to render, or the command ran outside the dev container |
| 2 | Usage error |

## task-graph

```text
vrg-diagram task-graph PLAN
```

Reads the `## Delivery` table of `PLAN` (a plan in markdown) and writes its
Mermaid task graph into the plan, in place, directly after the table. It is
text work only: it needs no dev container and runs anywhere.

The graph sits between two marker lines that `vrg-diagram` owns:

````text
<!-- vrg-diagram:task-graph -->
```mermaid
flowchart TD
...
```
<!-- /vrg-diagram:task-graph -->
````

The block is separated from the table by one blank line. The first run
inserts it; a later run replaces only the text between the markers, so the
command is idempotent. Prose elsewhere in the plan, including the bullets of
the Delivery section, is left as it is.

Each node is labelled with its task ID as written and its repo, with any
backticks stripped. An edge runs from each blocker to the task it blocks. A
blocker that is a full ref to a task outside the table is drawn as its own
node, labelled with the ref and styled apart from the plan's tasks.

### Delivery-table format

The format is fixed, so the tooling and the plugin read the same table:

- The section heading is exactly `## Delivery`.
- The first table under it has exactly this header row:
  `| Task | Repo | Kind | What | Group | Blocked by |`, then a separator row.
- A **Task** is a plan ID (`5`, `13a`, `D1`, `V1a`), `doc-review`,
  `retrospective`, or a full ref `<owner>/<repo>#<N>` for a proxy task.
- A **Repo** is `owner/repo`, bare or in backticks.
- **Blocked by** is `-` for none, or a comma-separated list. Each entry is a
  task ID from the same table or a full ref to a task outside it. Ranges such
  as `9a–9l` are refused: each entry is written out.
- No cell is empty, and task IDs are unique.

`task-graph` refuses any table that breaks one of these rules. The error
names the rule and the line, the plan is left unchanged, and no graph is
written, so a partial graph is never drawn. A plan written before the format
is unchanged unless `task-graph` is run on it.

### Behaviour

- **Refusal leaves the plan alone.** Any break of the format exits 1 on
  stderr as `ERROR: <PLAN>:<line>: <rule>`, and the plan is not written.
- **Unreadable or unwritable plan.** A missing, unreadable or unwritable
  plan exits 1 with a message naming it.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | The plan's task graph is written (or was already current) |
| 1 | A problem: the delivery table breaks the format, or the plan cannot be read or written |
| 2 | Usage error |
