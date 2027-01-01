<!-- agents: section="Workflow architecture" -->
Heal linked-run scope (P1 of `docs/plans/heal-scope-linked-runs-script-closure-plan.md`, Refs #12667): this is a qualified exception to the #8248 rule that linked data feeds the `ai:workflow-heal-scope:v1` marker only for a release or promotion source. For a self-repo heal (any source kind), a linked run joins the frozen scope only when all six rules hold:
1. a failed parent job's own log names its id;
2. its `repository.full_name` equals the source repository (case-insensitive);
3. its conclusion is `failure`, `cancelled` or `timed_out`;
4. its `created_at` lies inside that parent job's `[started_at, completed_at]` window;
5. its `triggering_actor.login` equals the parent run's (case-insensitive; missing on either side fails);
6. the heal is self-repo.

`linked-runs --summaries-json` adds per-entry `parents: [{run_id, job_id}]` by scanning each failed job's log separately (selection, order and cap unchanged); `_heal_fetch_linked_runs` saves them as `${RUNTIME_DIR}/linked_runs/parent_log_map.json`. Before the freeze, `_heal_scope_linked_run_scope` runs `heal-scope linked-scope` on the cached files only (`linked_runs/run-<id>.json`, `-jobs.json`, and the run loop's `${LOG_DIR}/run-<id>-info.json` / `-jobs.json`). With the switch on and at least one qualifying run, it writes `${RUNTIME_DIR}/linked_scope.json` (schema `heal_linked_scope.v1`, mode 0444; any stale copy is removed first). Each entry has `ref`, `run_id`, `parent_run_id`, `event`, `head_branch`, `head_repository`, `workflow_paths` (from `verify_run`, so foreign `referenced_workflows` entries are dropped) and `step`. `step` is chosen with the shared rule: the first failed, cancelled or timed-out job; in it the first `failure` step, else the first `cancelled` step, else the longest step (`selection=failed|cancelled|longest`). The frozen snapshot gains `linked_workflows` and `linked_runs`, written only when non-empty, so with the switch off or nothing linked it is byte-identical. Only the self-repo render input appends them to `workflow_paths` and `runs`. `runs=` holds at most 3 refs, parent runs first (`--max-runs`, repeated in the freeze). Each qualifying linked run with a step seeds the shipped P2 closure in the same `heal-scope step-scripts` call (`--linked-scope-json`, `--linked-dir`); a seed binds its recorded step in the recorded job (`step.job_id`), so a cancelled step binds too; `--closure-known-json` (the #8360 linked paths) moves those paths behind the other closure entries before the closure cap, so a duplicate never takes a slot from a script the scope lacks. `linked_workflows` take only the marker room left after the step scripts and the #8360 linked paths, so the subject reserve holds. A seed is skipped `parent_skipped` when its parent run did not pass the closure trust check, and `pr_scope`, `branch_untrusted` or `run_info_unavailable` when its own run fails that check.

Switch: `WORKFLOW_HEAL_LINKED_RUN_SCOPE_ENABLED`. Unset, empty or `true` is on; `false` is off; any other value is off with `::warning::WORKFLOW_HEAL linked_run_scope outcome=skip reason=invalid_switch`.

Log lines:
- `WORKFLOW_HEAL linked_run_scope run=<id> outcome=added|rejected reason=none|conclusion|outside_window|actor_mismatch|actor_missing|consumer_heal|switch_off|run_cap|malformed paths=<n>`, one per linked run;
- `WORKFLOW_HEAL scope_closure_seed_skipped run=<id> reason=<token>`.

API use is unchanged: at most 3 REST calls per linked run, and no call is added for the scope.
