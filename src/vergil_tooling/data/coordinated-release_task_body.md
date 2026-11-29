{intro}

This is a **coordinated release task**: it submits the cross-repo group that its
member tasks name in their `Coordinated release:` lines, one PR per repo, inside
an ownership window in which this task owns the group's repos. It is not
PR-workable and never auto-closes. Close it only on SUCCESS; on FAILURE, leave it
(and its epic) open.

## Preconditions (self-check - run first, do not fabricate)

Declare this task's preconditions here and check them before anything else. The
group's batches must all be recorded report-ready, and every repo of the group
must be free to take.

{preconditions}

If any precondition is unmet: comment "blocked: preconditions not met - \<which\>"
and stop. Never fabricate a result.

{blocked_by}## Procedure

{procedure}

{release_order}## Acceptance criteria

{acceptance}

## Results

Post the outcome as a comment on this issue, then close only on SUCCESS.

- Outcome: SUCCESS / FAILURE
- Evidence: \<command output / observations\>
- On FAILURE: leave this task and the epic open.
