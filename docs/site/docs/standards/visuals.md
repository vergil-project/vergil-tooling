# Visuals

This page is the convention for visuals in Vergil repositories: which tier to
use and where a visual lives, which visuals are required and how to waive
them, the delivery-table format that drives a plan's task graph, the shared D2
style, and how to render. Starter sources are in the
[visual templates](visuals-templates/context.md). The format of the
`vrg-diagram` command is in the [`vrg-diagram` reference](../reference/dev/diagram.md).

## Two tiers and placement

- **Mermaid** goes in a ` ```mermaid ` fenced block inside the markdown it
  explains. Use it for small diagrams: task graphs, flows, sequences and state
  machines. It renders with no build step on Forgejo, on GitHub and on the
  docs sites.
- **D2** is for architecture diagrams and any picture Mermaid draws poorly. A
  D2 diagram is two committed files side by side, `<name>.d2` and
  `<name>.svg`, and the markdown embeds the SVG as an image:

  ```markdown
  ![Context diagram](context.svg)
  ```

  Whoever commits or changes the source commits the render with it.
- **Placement.** A visual lives beside the document it explains. An epic's
  visuals live in `epics/<N>-<slug>/`, with its D2 files in the `diagrams/`
  subdirectory. A site page's visuals live in that site's docs tree. There is
  no central diagrams repository.

## Required visuals and the waiver

- **Spec.** Every spec carries a context diagram: where the change sits in the
  fleet, meaning the repos, tools and skills it touches. Use Mermaid or D2, as
  the richness of the picture needs. A problem and solution view or a flow is
  optional.
- **Plan.** Every plan carries the generated task graph beside its delivery
  table, made by `vrg-diagram task-graph`.
- **Waiver.** A human may waive a required diagram when it adds nothing, such
  as a three-task epic in one repository. The waiver is a line of prose where
  the diagram would be, so the absence is visible.

## Delivery-table format

A plan's delivery table is the source of its task graph, so the table follows
this format. The tooling and the plugin read the same table, and
`vrg-diagram task-graph` refuses any table that breaks it.

- The section heading is exactly `## Delivery`.
- The first table under it has exactly the header row
  `| Task | Repo | Kind | What | Group | Blocked by |`.
- A task ID is a plan ID (`^[A-Z]?[0-9]+[a-z]?$`, such as `5`, `13a`,
  `D1` or `V1a`, the grammar `epic-implement` reads), `doc-review`,
  `retrospective`, or a full ref (`<owner>/<repo>#<N>`) for a proxy task.
- `Blocked by` is a comma-separated list, each entry written out (no
  ranges such as `9a–9l`), or exactly `-` for none. An entry is a task ID
  from the same table, or a full ref (`<owner>/<repo>#<N>`) to a task
  outside the table, such as a task of another epic. A bare ID not in the
  table is an error.
- The generated graph sits directly after the table, between the lines
  `<!-- vrg-diagram:task-graph -->` and `<!-- /vrg-diagram:task-graph -->`.
- The `Repo` cell is `owner/repo`, bare or in backticks.
- A node shows the task ID as written and its repo, with any backticks
  stripped. The `What` cell stays in the table and is not drawn.
- A task outside the table named in `Blocked by` is drawn as its own node,
  labelled with its full ref and styled apart from the plan's tasks (a
  Mermaid `classDef`), with an edge to each task it blocks.

A waiver is a line of prose in the graph's place, with no marker. Plans
written before the format are left as they are.

## Keeping the task graph current

A skill step that edits a plan's delivery table reruns `vrg-diagram task-graph`
on that plan in the same commit, before any approval is asked for. This covers
the plan-pushback and alignment rounds of `epic-create` and the draft of a
rebased plan in `epic-rebase`.

The rerun happens only on a plan that carries the graph markers,
`<!-- vrg-diagram:task-graph -->` and `<!-- /vrg-diagram:task-graph -->`. A
plan without them (one written before the format, or one whose graph the human
waived) is left alone: no skill calls `task-graph` on it or converts its table,
and the skill says in its progress comment that the plan has no graph to
regenerate. The presence of the markers is the only signal. A skill never
judges from the prose whether a graph was waived.

## Brainstorm companion

Early in every brainstorm, the agent draws the change's context diagram and
shows it in the visual companion, where the human iterates on it. The agreed
source is the one that goes into the spec, so the scratch screen and the
committed diagram share one source.

- **Mermaid:** the companion screen loads mermaid.js pinned to 11.17.2 and
  draws the source.
- **D2:** the agent runs `vrg-diagram render` on the source and shows the
  resulting SVG in a screen.

## Forgejo-first design goal

Every visual is designed to render on Forgejo first and on GitHub second, from
the same committed files. This is a design goal that guides the choice of
formats. It is not a check, and nothing verifies rendering on Forgejo.

Data:

- Forgejo renders ` ```mermaid ` fenced blocks in markdown.
- Forgejo refuses to render a Mermaid source over
  `[markup] MERMAID_MAX_SOURCE_CHARACTERS`, which defaults to 5000. The admin
  sets it, and `-1` disables the check
  ([Forgejo configuration cheat sheet](https://forgejo.org/docs/latest/admin/config-cheat-sheet/)).
- The fleet's Forgejo sets `MERMAID_MAX_SOURCE_CHARACTERS` to 100000, but the
  Mermaid library has its own text-size limit (`maxTextSize`), so the page
  renders only up to about 50000 characters whatever the setting says (observed
  on the fleet's Forgejo, vergil-project/vergil-services#8).
- Forgejo renders SVG files as images, embeddable in markdown
  (`[ui.svg] ENABLE_RENDER`, default true, on the same page).
- Forgejo's v17 branch bundles Mermaid 11.17.2.

Judgement: the fleet raises Forgejo's setting, but the library's own limit of
about 50000 characters still applies, so it is a constraint. If a large task
graph nears it, split the picture or draw it in D2.

## Shared D2 style

Each D2 source copies this block in, one fill colour per layer of the fleet:
host, VM, containers and forge. The colours are those of the
[architecture diagram](https://vergil-project.github.io/docs/platform/architecture/)
on the Vergil docs site, so every Vergil picture reads the same way. Nothing
imports this block across repositories, and nothing enforces it. Keep the
colours and class names as they are.

```d2
# Shared Vergil style: one fill colour per layer of the fleet.
# Copy this block into each .d2 source; nothing imports or enforces it.
classes: {
  host: {
    style.fill: "#f4f1ea"
  }
  vm: {
    style.fill: "#e6eef8"
  }
  containers: {
    style.fill: "#eaf5ea"
  }
  forge: {
    style.fill: "#fbeaea"
  }
}
```

## Rendering and re-rendering

- Render D2 sources with the dev container's `vrg-diagram render`, which runs
  the pinned D2 `0.10.1` with the ELK layout engine. The render needs the dev
  container, so run it through `vrg-container-run`:

  ```text
  vrg-container-run -- vrg-diagram render <path>
  ```

  Each SVG is written beside its source.
- Re-render before publishing. Whenever a `.d2` source changes, render it again
  and commit the SVG with the source. No `vrg-validate` stage checks diagrams,
  so the author runs the render.
- Mermaid needs no render step, and the markdown is the source. Keep a Mermaid
  source small. A source nearing about 50000 characters (the fleet's practical
  limit, see Forgejo-first design goal) is a sign to split the picture or draw
  it in D2 instead. This is judgement, not a check.

## Templates

The [visual templates](visuals-templates/context.md) are starter sources to
copy:

- D2: [context](visuals-templates/context.md),
  [architecture](visuals-templates/architecture.md) and
  [problem and solution](visuals-templates/problem-solution.md).
- Mermaid: [flow](visuals-templates/flow.md),
  [sequence](visuals-templates/sequence.md) and
  [state](visuals-templates/state.md).

The task graph has no template, since `vrg-diagram task-graph` generates it.
