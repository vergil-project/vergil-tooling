# vrg-diagram

**Installed as:** `vrg-diagram` (Python console script)

**Source:** `src/vergil_tooling/bin/vrg_diagram.py` (library:
`src/vergil_tooling/lib/diagram.py`)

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

## Usage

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

## Behaviour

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

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Every source rendered; the SVG path of each is printed on stdout |
| 1 | A problem: a source failed or is missing, discovery failed, no source to render, or the command ran outside the dev container |
| 2 | Usage error |
