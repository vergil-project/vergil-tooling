Approach settled (N0.1 option a): the two `_not_group_epic` copies differ in read-error handling, in how a primary-link failure is returned and in refusal wording, so one helper cannot serve both unchanged.

Make one shared helper in `record.py` that does the check and returns the problem it finds as structured data (or none), without raising and without choosing the wording. `rules.py` keeps its own `_read` wrapping (raising `GroupRuleReadError` on a read failure) and its own refusal wording, and builds its message from the helper's result. `record.py`'s own caller keeps its current behaviour and wording.

Behaviour stays unchanged on both paths: every existing test passes unmodified. Add tests for the helper itself.
