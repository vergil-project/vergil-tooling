# Problem and solution template

Use this D2 starter for a problem and solution view: the current state on one side and the proposed state on the other. It is optional in a spec (see [Visuals](../visuals.md)). Copy the source, replace the placeholder labels, and render it with `vrg-diagram render`. The rendered SVG sits beside the source as `problem-solution.svg`.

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

direction: right

problem: Today {
  class: host
  manual: Manual step
  lost: Context lost
  manual -> lost: causes
}

solution: Proposed {
  class: vm
  automated: Automated step
  record: Shared record
  automated -> record: writes
}

problem -> solution: replaced by
```

## Rendered

![Problem and solution template](problem-solution.svg)
