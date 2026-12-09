# Python Type Hints

## Rule

All public functions and methods must have complete type hints. ty, the sole
static type checker, enforces this at the strict level the vrg-validate gate
sets (see the [overview](overview.md#tooling-expectations)). Annotations are
required in `src/` and `tests/`, enforced by ruff.

A `# type: ignore` comment does not suppress anything at the gate. A genuine
false positive is suppressed with `# ty: ignore[<rule>]` naming the rule, with
its reason, on the one line it applies to. Fix the code first.

## Rationale

Type hints are documentation, enable static analysis, and catch bugs during
development.

## What the gate enforces

The typecheck stage runs this command:

```text
ty check --error-on-warning --config analysis.respect-type-ignore-comments=false --error <rule> ... src tests
```

It passes one `--error <rule>` for each raised rule listed below, then
`src tests`.

- `--error-on-warning` makes every warn-level rule fail the gate, as well as
  every error-level rule. The warn-level rules that fail are `deprecated`,
  `redundant-cast`, `unused-ignore-comment`, `unused-type-ignore-comment`,
  `possibly-missing-submodule`, `redundant-condition` and `unused-awaitable`.
- `analysis.respect-type-ignore-comments=false` makes ty ignore
  `# type: ignore` comments, so they cannot hide a finding.
- Each `--error <rule>` raises one rule that ty 1.3.0 ignores by default to
  error level. Those rules are listed below.

### Raised rules

| Rule | Why the gate raises it |
| --- | --- |
| `blanket-ignore-comment` | A suppression must name its rule. |
| `disjoint-cast` | A cast between unrelated types is a bug. |
| `division-by-zero` | A literal division by zero is a bug. |
| `dynamic-function-decorator-return` | An untyped decorator hides a typed function's signature. Closest to mypy's `disallow_untyped_decorators`. |
| `invalid-legacy-positional-parameter` | Correctness of legacy positional parameters. |
| `mismatched-enum-name` | Correctness of enum definitions. |
| `mismatched-namedtuple-name` | Correctness of named tuple definitions. |
| `mismatched-sentinel-name` | Correctness of sentinel definitions. |
| `missing-type-argument` | A bare generic hides its type. Replaces mypy's `disallow_any_generics`. |
| `possibly-missing-attribute` | Strictness on unions: an attribute may be absent on some members. |
| `possibly-missing-import` | Strictness on conditional imports. |
| `possibly-unresolved-reference` | Strictness on conditional definitions. |
| `unsound-return` | A return that may be unsound. Replaces mypy's `warn_return_any`. |
| `unsound-yield` | The same check for generators. |
| `unsupported-dynamic-base` | A class ty cannot resolve hides errors. |

Every rule ty already reports as an error stays an error.

### Minimum ty version

The minimum is ty 1.3.0. Before it runs, the gate probes `ty --version`. It
fails, naming the found and the minimum versions, for a ty below 1.3.0 or for
output it cannot parse.

### Renamed rules

The gate passes each raised rule under the name the installed ty knows. The
gate keeps a rename table listing the version, the old name and the new name;
a removed rule is dropped from that version. The table is empty at 1.3.0.
Adding a rename does not move the minimum version.

A repository on a ty newer than any version vergil-tooling has seen, which
renames a raised rule, fails the gate until a vergil-tooling release adds the
rename.

### Upgrading ty

Because of `--error-on-warning`, a dependency update that takes a ty adding
new warn-level rules fails the gate until those warnings are fixed. Fix them in
the same pull request, before the update merges. This is intended.

### Suppressions that still work

- Ruff: a `per-file-ignores` entry or a `# noqa: <code>` comment with a reason
  still suppresses an ANN rule. A global `[tool.ruff.lint] ignore` of an ANN
  code does not: the gate's command-line ruff selection overrides the
  configuration, so the global ignore has no effect (checked under ruff 0.15.4,
  the oldest locked, and 0.17.6).
- ty: only `# ty: ignore[<rule>]` with its reason, as described above.

### Configuration that weakens the gate

These settings weaken the gate. Each is an exception, and review is what
catches them until exception management lands (spec 5.5):

- a `[tool.ty.rules]` entry that sets a warn-level rule to `ignore`;
- `[[tool.ty.overrides]]`;
- an exclude under `[tool.ty.src]`, which removes paths from `src`.

The ruff suppressions above are exceptions too, under the same review.

### Accepted gaps against strict mypy

Each row is a strict mypy check with no ty 1.3.0 rule that replaces it, or with
a partial replacement.

| Strict mypy check | Replacement in the gate |
| --- | --- |
| `disallow_untyped_defs`, `disallow_incomplete_defs` | Ruff ANN001-003 and ANN201-206 |
| `check_untyped_defs` | ty checks unannotated bodies by default, and the ANN rules leave no unannotated function |
| `disallow_any_generics` | `missing-type-argument` |
| `warn_return_any` | `unsound-return` |
| `warn_redundant_casts` | `redundant-cast` (warn, so an error) |
| `warn_unused_ignores` | `unused-ignore-comment` (warn, so an error) |
| `disallow_untyped_decorators` | `dynamic-function-decorator-return`; confirmed on ty 1.3.0 to flag an untyped decorator on a typed function |
| `disallow_untyped_calls` | Partial: the ANN rules leave no unannotated function in the repo; calls into untyped third-party code are an accepted gap |
| `warn_unused_configs` | ty 1.3.0 rejects an unknown `[tool.ty]` key outright, so it is covered |

Accepted gaps with no ty 1.3.0 rule:

- `disallow_subclassing_any`, `no_implicit_reexport`, `strict_equality` and
  `extra_checks`.
- `var-annotated` (an error code): ty infers a type instead of requiring an
  annotation.
- `warn_unreachable` (beyond strict; used by one repo): ty 1.3.0 has no rule
  that reports unreachable code.

### Rules left off on purpose

- `missing-override-decorator`
- `redundant-condition-strict`
- `truthiness-test-of-none-union`
- `unsound-assignment`. Whether explicit `Any` is allowed is deferred to
  [vergil-project/.github#2088](https://github.com/vergil-project/.github/issues/2088).
- `missing-direct-dependency`
- ANN401 (explicit `Any`), for the same deferred question.

## When ty fails

1. Fix the code. ty reports a real problem, and the fix is the correction.
2. For a genuine false positive, suppress the one line with
   `# ty: ignore[<rule>]` and a reason, and nothing broader.
3. Record each genuine false positive in a GitHub issue, naming the rule, the
   file and the reason, so the suppression can be revisited.

The typecheck evidence is `quality-ty.log`, from ty alone. There is no report
file.

## Examples

```python
# Correct
def create_instrument(name: str, string_count: int) -> Instrument:
    ...

# Wrong
def create_instrument(name, string_count):
    ...
```
