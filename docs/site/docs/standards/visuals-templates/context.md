# Context diagram template

Use this D2 starter for a spec's context diagram: where a change sits in the fleet, with the repos, tools and skills it touches. Copy the source, replace the placeholder labels, and render it with `vrg-diagram render` (see [Visuals](../visuals.md)). The rendered SVG sits beside the source as `context.svg`.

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

host: Host {
  class: host
  user: Operator {shape: person}
  tool: Local tool {shape: hexagon}
}

vm: Sandbox VM {
  class: vm
  service: Service
  data: Project files {shape: cylinder}
}

forge: Forge {
  class: forge
  repo: Hosted repository
}

host.user -> host.tool: drives
host.tool -> vm.service: invokes
vm.service -> vm.data: reads and writes
host.tool -> forge.repo: pushes and reads
```

## Rendered

![Context diagram template](context.svg)
