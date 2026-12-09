# Architecture diagram template

Use this D2 starter for an architecture diagram, with the host, the sandbox VM, the container runtimes and the forge as layers. The source is a generic shape of the fleet's sample. Copy it, replace the placeholder labels, and render it with `vrg-diagram render`. The rendered SVG sits beside the source as `architecture.svg`.

## Source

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

direction: down

host: Host {
  class: host
  user: Engineer {shape: person}
  terminal: Terminal
  vm: Sandbox VM {
    class: vm
    agent: Agent {shape: hexagon}
    tooling: Tooling
    files: Project files {shape: cylinder}
    runtime: Runtimes {
      class: containers
      grid-columns: 2
      py: Runtime A
      ts: Runtime B
    }
    agent -> tooling: calls
    tooling -> files: reads and writes
    tooling -> runtime.py: runs checks
    runtime -> files: mounted {style.stroke-dash: 3}
  }
  user -> terminal
  terminal -> vm.agent: drives session
}

forge: Forge {
  class: forge
  hosted: Hosted repository
  ci: Pipeline
}

host.vm.tooling -> forge.hosted: pushes and reads
forge.hosted -> forge.ci: on change
```

## Rendered

![Architecture diagram template](architecture.svg)
