<!-- changelog: fixed -->
- `ci.yml`: the `tests-system-python` header comment and the comments above "Promote cycle unit tests (moved part 1)" and "(moved part 3)" no longer say leg 5's main-branch time was not read; they name `budget-watch` as the per-leg check for legs 28 and 5 (an `ai:ci-budget` issue at 22m30s triggers a rebalance). No step placement changed.
- `scripts/ci_budget_watch.py`: the `CI_BUDGET_ISSUE ... action=cooldown_bypass` log line now encodes a `"` in its `job="..."` value as `%22`, so a job name cannot end the field early.

Refs #11144
