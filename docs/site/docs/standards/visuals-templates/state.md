# State template

Use this Mermaid starter for a state machine: the states something can be in
and the events that move it between them. Keep it to the states a reader must
tell apart. Mermaid blocks sit inline in the markdown they explain (see
[Visuals](../visuals.md)).

## Template

```mermaid
stateDiagram-v2
  [*] --> Idle
  Idle --> Running: start
  Running --> Idle: finish
  Running --> [*]: stop
```
