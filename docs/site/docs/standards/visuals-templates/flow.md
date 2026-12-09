# Flow template

Use this Mermaid starter for a flow: steps and decisions in order. Keep it
small. A flow that grows past a screen of nodes is a sign it should be split
into two diagrams. Mermaid blocks sit inline in the markdown they explain (see
[Visuals](../visuals.md)).

## Template

```mermaid
flowchart TD
  start([Start]) --> check{Condition met?}
  check -->|yes| act[Do the step]
  check -->|no| stop([Stop])
  act --> stop
```
