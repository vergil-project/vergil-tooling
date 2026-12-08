{intro}

This is a **deployment task**: run the deploy steps below so the merged change
is usable, then record the result as a comment. The agent runs the agent-safe
steps itself and hands each human-run step to the human. It is not
PR-workable and never auto-closes. Close it only on SUCCESS; on FAILURE, retry
(the deploy is idempotent), and file a fix task only if it cannot succeed without
a code change — leaving this task (and its epic) open.

## Preconditions (self-check — run first, do not fabricate)

Declare this task's preconditions and check them before anything else. If
deploying requires a **release** (bump / tag / publish), that release is a
**human-gated precondition** — attest it here; `issue-deploy` never cuts a
release. Also confirm the target is reachable.

Where this deployment depends on a blocked-by development task having been
released, confirm that release with
`vrg-release-record check <owner>/<repo>#<N>`: exit 0 (`pass`) confirms it,
and exit 3 (`fail`) is an unmet precondition. Exit 4 (`none`) means the task
carries no release record, so confirm its release as before. Exit 1 is a read
error, never a pass: retry the check, or stop and report the error. Every
other precondition is checked as before.

{preconditions}

If any precondition is unmet: comment "blocked: preconditions not met —
\<which\>" and stop. Do not run the deploy. Never fabricate a result.

{blocked_by}## Deploy steps (agent-safe; idempotent)

{procedure}

{human_steps}{time_limit}{backout}## Acceptance criteria

{acceptance}

## Results

Post the outcome as a comment on this issue, then close only on SUCCESS.

- Outcome: SUCCESS / FAILURE
- Evidence: \<command output / observations\>
- On FAILURE: retry (idempotent); file a fix task only for a genuine defect;
  leave this task and the epic open.
