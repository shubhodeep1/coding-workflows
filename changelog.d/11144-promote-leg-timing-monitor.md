<!-- changelog: fixed -->
- `ci.yml`: the `tests-system-python` header comment and the comments above "Promote cycle unit tests (moved part 1)" and "(moved part 3)" no longer say leg 5's main-branch time was not read; they name `budget-watch` as the check for legs 28 and 5 on the main runs where the job is not skipped (its 22m30s warning or `ai:ci-budget` issue triggers a rebalance; the issue is held back while any `tests-system-python` issue is open or in the same leg's re-file cooldown). No step placement changed.
- `scripts/ci_budget_watch.py`: the `CI_BUDGET_ISSUE ... action=cooldown_bypass` log line now encodes a `"` in its `job="..."` value as `%22`, so a job name cannot end the field early.
- `scripts/ci_budget_watch.py`: the `subject=` value of every `CI_BUDGET_ISSUE` log line is now escaped like the `::warning::CI_BUDGET` line (`%`, CR, LF), so a job name cannot split the line.
- `scripts/ci_budget_watch.py`: the `::warning::` line logged when opening an `ai:ci-budget` issue fails now escapes its subject and the error text the same way, so a line break in either cannot split the annotation.
- `scripts/ci_budget_watch.py`: the other five fail-open `::warning::ci_budget_watch:` lines in `main()` (reading this run's jobs, reading `ci.yml` job timeouts, listing open and closed `ai:ci-budget` issues, and ensuring the label) now escape the error text the same way.

Refs #11144
