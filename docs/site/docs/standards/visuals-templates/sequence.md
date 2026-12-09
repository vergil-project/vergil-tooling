# Sequence template

Use this Mermaid starter for a sequence: which party sends which message, and
in what order. Keep it to a few participants and the messages that matter.
Mermaid blocks sit inline in the markdown they explain (see
[Visuals](../visuals.md)).

## Template

```mermaid
sequenceDiagram
  participant A as Caller
  participant B as Service
  A->>B: request
  B-->>A: response
```
