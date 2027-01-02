<!-- agents: section="Pre-push affected-test gate" -->
- **Scoped review run2 after a timed-out run1 (issue #12947).** In
  `scripts/review_autofix_step_prepush_test_gate.sh`, with the repair loop off,
  the run after a kept repair no longer repeats the full selection when run1
  hit its timeout: run1's `gate_counts` gives a numeric `not_run` above 0, or
  `run1_secs >= timeout_secs`. run2 then runs only run1's PR-caused failing
  files plus every `unverified[]` item (timed out or never started, and head
  failures whose verdict never finished: `baseline_*`, `head_rerun_pass`), so
  nothing run1 left unresolved drops out of the result that replaces it,
  built by the embedded helper's `rerun_list` subcommand into
  `${RUNTIME_DIR}/prepush_gate/run2_tests.txt` and passed through the existing
  `rpg_acceptance_tests` / `rpg_donecheck_only` path (wrapper `--tests-only`).
  Fail safe: `not_run=unknown`, a failure or unverified item that is not a
  whole test file by the hook's `is_test_file` rule (lint, registry or command
  units such as `ruff` or `prepush_test_command`, a `tool_unavailable`
  static tool, checks such as `plan_units`), a malformed `failures` or
  `unverified` field, a bad path, an empty list or one over 500 entries /
  256 KiB, or a run1 that finished in time keep the full run2. An
  `assertion_diff` `hard_end_reached` item is skipped, since the scoped run2
  (same `--base` and baseline tree) runs `assertion_diff` again. After a scoped
  run2 the summary's "Repair turn:" line adds `; re-run scoped to the first
  run's failed and unfinished tests (<n> listed)`; the final line's `repair=`
  field is unchanged.
  One line is logged before the final line:
  `PREPUSH_TEST_GATE phase=review outcome=rerun_scope rerun_scope=full|failed_and_not_run listed=<n>`.
  The final `outcome=... timeout_secs=` line is unchanged (the collector's
  timing regex is anchored on it), and the persist loop, the named-first
  integration flow (#12882) and the done-check-only path are untouched. A
  repair that breaks a test run1 passed is caught by final CI.
