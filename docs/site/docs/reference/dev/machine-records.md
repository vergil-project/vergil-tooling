# Machine records

**Source:** `src/vergil_tooling/lib/machine_record.py` (the one writer and
reader of machine records). Each kind registers its schema and its carrier test
from the module that owns it; the first is in `lib/non_review_items.py`.

A machine record is a small typed JSON payload that a tool leaves in a GitHub
comment, for a later run to read back. This page is the fleet-wide reference.
The module has two layers, and this page has a section for each: the **payload
layer**, which knows nothing about comments, and the **comment-record
envelope**, which puts a payload on a line of a comment and reads it back. The
registered kinds follow.

Nothing else reads or writes a record. `machine_record.py` holds no
kind-specific code: the module that owns a kind registers it.

## The payload layer

A payload is a JSON object with a string `kind`, an integer `v` (the schema
version, not a bool) and the keys its kind's schema names.

The registry maps a `(kind, v)` pair to a schema and a carrier test.

- `register(kind, v, schema, carrier)` adds a pair at import, from the module
  that owns the kind. A duplicate `(kind, v)` is refused.
- `validate_payload(payload)` checks a payload's `kind` and `v`, looks the pair
  up and runs its schema. A `(kind, v)` that is not registered is refused, and
  the error names the kind and the version. A schema refuses a missing or an
  unknown key, a value of the wrong type, and a value outside its set.
- `encode_payload(payload)` validates, then returns one line of canonical JSON:
  sorted keys and no insignificant whitespace.
- `decode_payload(text)` parses the JSON and validates it. Bad JSON is refused.

A record of a known kind at a version the registry does not know is refused,
naming the kind and the version.

## The comment-record envelope

The envelope carries one payload in a comment as one line:

```text
<!-- vergil-record <json> -->
```

- **The record line.** It is the last non-empty line of the comment. It starts
  at column 0 with the exact prefix `<!--`, then `vergil-record`, each followed
  by one space. It ends with one space and then `-->`. Its JSON is on that one
  line.
- **Escaping.** Every `<`, `>` and `&` in the JSON is written as the JSON escape
  `<`, `>` or `&`. A payload value can therefore never close the
  HTML comment it sits in.
- **The last-line rule.** Only the last non-empty line can be a record. A
  record-looking line anywhere else in a comment, quoted above other text or
  inside a fenced block, is plain text. It is never a record and never an error.
- **Reading.** `read_record(body, kind)` is called only on a carrier comment of
  `kind`. It returns `None` when the last line is not a record line, or when that
  record is a valid record of another kind. It raises for a last-line record
  with bad JSON, an unregistered kind, or a payload its schema refuses.
- **Writing.** `render_record(kind, payload)` adds `kind` and `v` (the highest
  registered version of `kind`) and returns the record line.
- **Carriers.** Each kind is read only from the comments that carry it: a
  trusted author's comment whose first line is the kind's carrier heading. The
  carrier test, `is_carrier(body, kind)`, is that first-line test. Any other
  comment is never read for a record, so a record quoted in, say, a merge-review
  step comment is never a record.
- **Prose.** The prose above a record is for people and is never parsed. A
  reader takes what it needs from the record.

## Registered kinds

Each kind has a schema, a carrier and the module that owns it. Kinds are listed
here as their modules register them.

### `non-review-items` v1

Owned by `lib/non_review_items.py`, written by
[`vrg-non-review-item post`](../cli-tools-overview.md#vrg-non-review-item).

Schema:

```text
{"kind": "non-review-items", "v": 1,
 "heading": "settled" | "awaiting",
 "items": [{"id": "N0.<i>",
            "tier": "A" | "B" | "C" | null,
            "cites": {"source": "spec" | "plan" | "principle", "ref": <str>} | null,
            "recommend": {"word": <ruling word>, "direction": <str>} | null}]}
```

- `id` is `N0.` then a positive integer with no leading zero.
- `cites` is required for, and only for, Tier B.
- `recommend` is required for, and only for, Tier C. Its `word` is one of `fix`,
  `accept`, `decline`, `dismiss` or `file`.
- `tier: null` is a legacy item, with both `cites` and `recommend` null.
- A `settled` list holds Tier A and B items. An `awaiting` list holds Tier C and
  legacy items. `items` is never empty.

Carrier: a comment whose first line is exactly `Settled in the run` or
`Awaiting a ruling`. The record is the last line of the comment, and the
comment's prose shows each item as `- N0.<i> [<tier>]: <text>`, with a Tier B
item's citation and a Tier C item's recommendation beneath it. The prose is for
people only.

### `merge-review-counts` v1

Owned by `lib/merge_review/record.py`, written by
[`vrg-merge-review-close`](../cli-tools-overview.md#vrg-merge-review-close)
as the last line of the closing comment.

Schema:

```text
{"kind": "merge-review-counts", "v": 1,
 "kinds": null | {"defect": <n>, "design-question": <n>,
                  "out-of-scope": <n>, "pre-existing": <n>}}
```

- `kinds` is `null` for a run with no review result: its merge-review dir holds
  no `result-<step>.md`, as for an exemption.
- Otherwise `kinds` holds exactly the kinds of the merge-review schema, each a
  non-negative integer (a bool is refused). Each count sums that kind's findings
  over every step's result, the review and the checks alike, and each result
  must first pass its capture check (`capture-<step>.json`, rule 10), as
  `vrg-merge-review-check` requires; one that does not fails the close. Security
  findings are excluded.

Carrier: a comment whose first line is the merge-review eligibility line,
`Merge review: done: <outcome>; accepted-risk <w>`, so only a closing comment
carries it. The record is the comment's last line. A counts-looking line
anywhere else is prose and is never read. A comment with no such last line, an
older closing comment for one, has no counts. A malformed record on a closing
comment's last line is refused.

### `design-source-approval` v1

Owned by `lib/design_approval.py`, written by
[`vrg-design-approval`](../cli-tools-overview.md#vrg-design-approval).

Schema:

```text
{"kind": "design-source-approval", "v": 1,
 "changes": [{"op": "modify" | "rename" | "delete" | "add", ...}]}
```

- `changes` is a non-empty list. Each entry carries its `op` and exactly the
  fields the op needs, and no others: `modify` has `path`, `base_blob` and
  `head_blob`; `rename` has `path` (the new path), `old_path`, `base_blob` and
  `head_blob`; `delete` has `path` and `base_blob`; `add` has `path` and
  `head_blob`.
- `path` and `old_path` are printable ASCII with no whitespace, under `epics/`.
  A blob is a 40- or 64-character lowercase hex git object SHA.

Carrier: a comment whose first line is exactly `Design-source approval`, and
only when its author is the human login and the comment is unedited. The
record is the last line of the comment. The prose, one line per change, is for
people only.
