## Executive Summary

- **Data gaps (read first).** `coverage.repositories_truncated` lists **shubhodeep1/coding-workflows** (`page_limit_reached: true`), so only part of its runs are listed. The full run-logs directory (`/home/runner/work/_temp/workflow-log-output`) does not exist in this sandbox. All evidence below therefore comes from `analysis_context.json` and the `log_summary` fields. Review-run logs were truncated by 1.3–1.8M characters each. `insufficient_data` is false.
- **Merge-conflict resolver loop: 13 of 13 `review_autofix` failures, 72% of all 18 failures.**
  - All 13 failed at `review / codex-agent` (or `judge / codex-agent`) → `Run Codex resolver, validate, stage, commit`.
  - They cluster on two PRs: #10066 (7 runs) and #9442 (4 runs), plus 2 Review-Blocked Judge Dispatch runs. Together that is about 52,967 s (~14.7 h) of wall clock in about 8 h.
  - Wall clock includes runner queue time (exact queue share unknown without the logs). This share of the pipeline's ~16% runner time is the largest piece that could be recovered.
  - The existing same-head identical-failure cap (`FINGERPRINT_CAP_MAX`, default 3) should have stopped #10066 after 3 failures and did not. Fix: find which cap branch let these runs through, then close it.
  - Impact: up to ~10 h/day of runner time freed. Confidence: medium (root cause inside the resolver is not visible).
- **Sweep CI re-run step is broken again: 20 of 20 PRs skipped with `reason=invalid_listing`** (run 46234246755).
  - `ci.yml:29-30` added a `schedule` trigger (#10156).
  - `scripts/ci_cancelled_rerun.py:396` rejects the whole listing when any run's event is outside `pull_request`, `push` and `workflow_dispatch`. `tests/test_ci_cancelled_rerun.py:1165` encodes exactly that.
  - This regresses the #9656 fix ("58 of 58 `invalid_listing`").
  - Fix: allow `schedule`-event runs; they are never PR-associated. Impact: brings back the automatic one-time re-run for final-CI failures with an infrastructure cause. Confidence: high.
- **Runner queueing dominates wall clock.** Observed waits run from 5 to 46 minutes. Jobs with ≤10 s of work waited 13–23 minutes (46232644540, 46233507794), and CI shard 9 waited ~46 minutes (46229761790). Fixing the resolver loop is the largest in-repo way to free runner slots. The broader runner-capacity work is a non-goal of `docs/plans/reduce-actions-run-volume-plan.md`. Confidence: high on the observation.
- **Check-failure triage leaves a spurious `##[error]` at job end** (run 46230733787). `check_failure_triage.yml:660` deletes the `install-claude` action, whose `actions/cache@v5` post step then cannot resolve. Fix: keep that directory too. Impact: low, but it removes a false error line that heal and triage read. Confidence: high.
- **Semble is healthy but bootstrap-heavy.**
  - 20 queries, 196,451 bytes (~9.8 KB per query), 0 runtime fallbacks.
  - Bootstrap averages ~52.4 s for a single query each.
  - 57% of bootstrap time (597.5 s of 1,047.9 s) went to runs that then failed at the resolver and returned byte-identical context.
  - Impact: ~0.9 s/min of review critical path. Confidence: medium.

## Speed Optimizations

1. **Stop the same-PR resolver-failure loop (critical path; largest saving).**
   - **Evidence.** All in shubhodeep1/coding-workflows, step `Run Codex resolver, validate, stage, commit`:
     - PR #10066: 46191832420 (3,568 s), 46201373784 (4,651 s), 46207835119 (4,838 s), 46215196829 (3,858 s), 46220985434 (2,487 s), 46221002010 (5,239 s), 46227750680 (3,924 s).
     - PR #9442: 46201376404 (6,019 s), 46211644110 (5,058 s), 46218966771 (3,486 s), 46229148131 (4,902 s).
     - Judge dispatch: 46207738977 (1,722 s), 46218005116 (3,215 s).
     - 46220985434 and 46221002010 were created 12 s apart for the same PR #10066.
   - **Root cause (inference).** The gate has a same-head identical-failure cap: `scripts/review_autofix_step_evaluate_gate.sh:987-1109`, `FINGERPRINT_CAP_MAX` default 3, trip at line 1102. #10066 still failed 7 times. Within one head the cap therefore never tripped, for one of these reasons:
     - the resolver failure path does not write the marker that `workflow_failure_heal.py autofix-identical-failure-count` counts (`cap=not_tripped` with count < 3);
     - support-SHA churn rearmed it (`AUTOFIX_FINGERPRINT_CAP_REARMED`);
     - the head changed between runs, so the count resets;
     - `pr_base_retargeted=true` bypassed it.

     The only conflict-specific skip is the narrow #6743 host-only refusal (lines 1013-1058). Conflicted PRs are deliberately kept on `codex-agent` (`review_autofix.yml:4614-4620`).
   - **Exact change.**
     - (a) Read the `AUTOFIX_FINGERPRINT*` gate line for the 9 runs that have logs. These lines are logged today but hidden by truncation.
     - (b) If it shows `cap=not_tripped`, write the identical-failure marker on the resolver failure exit in `scripts/review_conflict_resolve.sh`, with a stable reason such as `conflict_resolver_failed`.
     - (c) If it shows rearm or head churn, key the count for resolver failures on (PR, base SHA, fingerprint) instead of the head only.
     - Keep the existing kill switch `REVIEW_FAILURE_FINGERPRINT_CAP_ENABLED`.
   - **Estimated saving.** After a 3-failure cap, 8 of these 13 runs would not have started: about 30,000 s of wall clock and ~8 Semble bootstraps in this window.
   - **Risk.** Medium. A real transient resolver failure would stop at 3, but a new base or head commit restarts it.
   - Finding check: new — the processing report (latest entry `workflow-optimization-2026-10-08.md`) has no resolver-loop verdict. The cause is present on this ref (gate lines 987-1109; no resolver-failure skip beyond #6743).

2. **Reuse the Semble bootstrap across same-input runs (micro-optimization on the review critical path).**
   - **Evidence.**
     - `review_autofix`: 17 bootstraps, 909,365 ms in total (~53.5 s each), one query per bootstrap (`semble_query_calls` 17).
     - #10066 and judge runs returned `semble_query_bytes` 10,288 with `sources` 2 on all 7 runs that have telemetry.
     - #9442 returned 11,427 bytes with `sources` 6 on all 4 runs.
     - `orchestrate_poll`: 3 bootstraps, 138,520 ms.
   - **Root cause.** `SEMBLE_BOOTSTRAP_MODE=lazy` builds the index once per job (`scripts/semble_helpers.sh:13`, a per-run state file), and nothing is reused between runs.
   - **Exact change.** Skip the lazy bootstrap when the gate has already decided the run goes straight to the resolver. Otherwise, build the index keyed by base SHA once per tick inside the existing job.
   - **Estimated saving.** ~50 s per review run, about 15 minutes over the window.
   - **Risk.** Low to medium; Semble already fails open.
   - Finding check: new — prior entry `orchestrate-poll-setup-tax-reduction` is listed as "Intentionally deferred" ("the broader Semble/bootstrap reuse work has not [landed]", report line 359). The cause is still present.

## Cost Optimizations

1. **Resolver-loop runner spend.**
   - **Evidence.** The same 13 runs as Speed 1 total ~52,967 s of wall clock (~12% of `review_autofix` wall time: 162 runs × 2,686.8 s average). Every one has `or_calls` 0, so the spend is runner time, not tokens. These runs held 11 of 20 Semble queries and 597.5 s of 1,047.9 s of bootstrap time.
   - **Root cause.** As in Speed 1.
   - **Exact change.** As in Speed 1.
   - **Estimated saving.** ~8 runs a night, ~30k runner-seconds. The token effect cannot be measured, because these runs record no OpenRouter usage.
   - **Quality risk.** Low. A capped PR still reaches the existing `fingerprint-cap-block` path, which routes it to the needs-human/judge handling.
   - Finding check: new — same evidence as Speed 1.

2. **Semble bootstrap cost per query.**
   - **Evidence.** 20 bootstraps for 20 queries (ratio 1.0). Each query is small: 9,823 B per query, ~4 sources, `semble_static_dup_bytes_total` 0, `semble_echo_lines_dropped` 0.
   - **Assessment.** Semble adds compact, non-duplicated context rather than noise. The cost is the bootstrap, not the bytes.
   - **Exact change.** As in Speed 2.
   - **Estimated saving.** Roughly 50 s of runner time per review run.
   - **Quality risk.** None to the context itself.
   - Finding check: new — the prior "Intentionally deferred" entry is at report line 359.

Model, cache and context notes (no new recommendation):
- `cache_hit_rate` is 0.787375 overall: 6,436,331 cache-read tokens against 1,244,718 uncached prompt tokens and 493,370 cache writes.
  - 46231352284 hit 0.828798 over 16 calls.
  - 46196002935 hit 0.653577 over 8 calls, with ~65K uncached prompt tokens per call against ~45K.
- `context_budget_warn_count` is 0 and `break_glass_count` is 0 (`REVIEW_BREAK_GLASS_ENABLED: false`).
- Serena is disabled (`SERENA_ENABLED: false`): 0 queries, 0 probes, 0 response bytes. Nothing to assess.
- Per-call cache-fragmentation telemetry is not proposed; the precedent at report line 2282 rejected it as measurement-only.

## Reliability Improvements

1. **Resolver loop on #10066 and #9442.**
   - **Failure evidence.** As in Speed 1: 13 of 18 window failures.
   - **Root-cause category.** Retry and circuit-breaker gap.
   - **Exact fix.** First the diagnostic, then the fix it points to (both in Speed 1). For the diagnostic, add an additive and bounded parser for the gate lines `AUTOFIX_FINGERPRINT_CAP_TRIPPED`, `AUTOFIX_FINGERPRINT cap=not_tripped`, `AUTOFIX_FINGERPRINT_CAP_REARMED` and `AUTOFIX_FINGERPRINT_CAP_QUERY_FAILED` to `scripts/collect_workflow_logs.py`, using the same pattern as the `REVIEWER_FINDINGS` parser (lines 139-148, 1797-1836). This puts the cap's decision on every run row even when 1.3–1.8M characters are truncated.
   - **Expected impact.** Review-autofix failure rate falls from 8.0% (13 of 162) to about 3% (≤5 of 162).
   - **Rollback / fail-open.** The parser yields `[]` on any error. The cap keeps its kill switch.
   - Finding check: new — a defect is established (7 failures against a cap of 3), which answers the report's usual "instrumentation only, no defect" rejection (line 2245). No prior entry covers this cap.

2. **Restore the sweep's CI cancelled-run re-run.**
   - **Failure evidence.** 46234246755 (Internal: AI Review Autofix Sweep): "all 20 PRs logged `CI_CANCELLED_RERUN ... action=skip reason=invalid_listing` with run=none".
   - **Root-cause category.** Contract drift.
   - **How it fails.**
     - `ci.yml:29-30` added `schedule: cron "30 4,10,16,22 * * *"` (#10156, `changelog.d/10156-main-push-delta-ci.md`).
     - `list_runs()` raises `invalid_listing` for any run whose event is not in `("pull_request", "push", "workflow_dispatch")` (`scripts/ci_cancelled_rerun.py:396`).
     - The completed listing (`per_page=100`, line 816) nearly always includes a scheduled run, and the exception at line 825 then skips every eligible PR.
   - **Exact fix.** The helpers that match runs to PRs only consider the PR events (`associated()` needs `pull_request`; `final_ci_associated()` and `dispatch_on_head()` need `workflow_dispatch`), so a scheduled run can never match a PR:

     ```python
     # scripts/ci_cancelled_rerun.py, list_runs()
     -    or run.get("status") != status or run.get("event") not in ("pull_request", "push", "workflow_dispatch") \
     +    or run.get("status") != status or run.get("event") not in ("pull_request", "push", "workflow_dispatch", "schedule") \
     ```

     In `tests/test_ci_cancelled_rerun.py:1165`, switch the rejected-event fixture to an event that is still not allowed (for example `repository_dispatch`). Add a case where a valid `schedule` run is accepted.
   - **Expected impact.** The re-run decision rate goes from 0% to its designed rate. A final-CI failure with an infrastructure cause can then fix itself on the next tick, as in #9656, instead of waiting.
   - **Rollback / fail-open.** Structural validation is unchanged, and any other unexpected event still fails closed.
   - Finding check: new — the processing report has no verdict. The #9656 fragment (`changelog.d/9656-final-ci-infra-rerun.md`) fixed the earlier cause, and the cause is present again on this ref (line 396 plus `ci.yml:29`).

3. **Keep the `install-claude` action through the triage cleanup.**
   - **Failure evidence.** 46230733787 (Internal: AI Check Failure Triage): "`##[error]` in Post job cleanup: Can't find 'action.yml' ... under .../.codex-workflow-src/.github/actions/install-claude". The run still succeeded.
   - **Root-cause category.** Action lifecycle.
   - **How it fails.** `install-claude` runs on the Claude engine path (`check_failure_triage.yml:476-479`) and contains `actions/cache@v5` (`.github/actions/install-claude/action.yml:32`), which has a post step. The Claude branch of the cleanup keeps only `claude-pool-token` (line 660).
   - **Exact fix.**

     ```bash
     find .codex-workflow-src/.github/actions -mindepth 1 -maxdepth 1 ! -name claude-pool-token ! -name install-claude -exec rm -rf {} +
     ```

     Also update the comment at lines 653-655 to say both actions are kept.
   - **Expected impact.** Removes one false `##[error]` per Claude-engine triage run, so log-based heal and triage never read it as a failure signal.
   - **Rollback / fail-open.** Trivial. The sandbox snapshot never includes `.codex-workflow-src` (comment at line 655).
   - Finding check: new — no prior verdict. The cause is present at `check_failure_triage.yml:656-660`.

Fallback, probe and CI notes:
- `SEMBLE_FALLBACK`: 52, all contract-test fallbacks (`semble_contract_test_fallbacks` 52, `semble_runtime_fallbacks` 0), spread over 16 CI runs. That is 4 per run, and 8 in 46229761790. This is healthy fail-open test noise, not a masked rollout. Bootstrap failures and unused bootstraps are both 0.
- No `SERENA_PROBE` or `SERENA_FALLBACK` lines appear.
- The 5 CI failures are 46192104778 (`Live .claude/ copies match their templates`, #10252), 46203041542 (`Retarget after a merged base tests (port P6)`, #10190), 46208275002 (shard 24, #10246), 46211671480 (shard 5, #10252) and 46226122029 (`orchestrate-poll (2)` validation, #10167). Each is a different step, so no systemic pattern is evident. A first-failing-test logging proposal was dropped, per the precedent at report line 2280.

## AI Memory Health

- No `AI_MEMORY_TELEMETRY:` line appears in any `log_summary` in this window. Several summaries state it explicitly ("No ... `AI_MEMORY_TELEMETRY` ... lines"; 46234380664, 46232644674, 46229983379, 46230733672).
- None of the deep-dive logs exist in this sandbox.
- Retrieve hit rate, `estimated_tokens` against budget, `keyword_method` mix, `fail_open` / `enabled: false` entries and push retries therefore all cannot be computed.
- Emission exists in code (`scripts/ai_memory_lib.py`, `scripts/review_consolidate.sh`, `scripts/review_rb_judge.sh`, `scripts/review_apply_fixes.sh`, `scripts/memory_helpers.sh`). `scripts/cost_audit.py` aggregates none of these fields, so memory health depends entirely on deep-dive logs. Those were absent and, for review runs, truncated by 1.3–1.8M characters.
- A collector-aggregation recommendation was dropped as previously decided (report line 2282: "`AI_MEMORY_TELEMETRY` and `CONTEXT_BUDGET_WARN` are already emitted"; measurement-only rejected).

## GH API Call Audit

1. **The sweep's CI re-run listing call is wasted on every tick.**
   - **Evidence.** In 46234246755 each tick makes the completed `actions/workflows/ci.yml/runs` listing (`ci_cancelled_rerun.py:816`) and then discards it. The same job's `GH_PAT_BUDGET` shows `calls_in_job=36 paginated_in_job=14`, alongside 20 PRs with `invalid_listing`.
   - **Exact change.** Reliability 2. It adds no calls; it makes the existing bounded reads productive: 1 completed listing, one listing per entry in `ACTIVE_STATUSES`, and 1 paginated `/pulls` read per tick (line 824).
   - **Estimated effect.** 0 extra calls. Each tick's listing becomes useful instead of wasted.
   - **Rate-limit risk.** Unchanged.
   - Finding check: new — same evidence as Reliability 2.

Observations, cross-checked against §14 (no further recommendation):
- Calls per job are small: heal intake 6–30, sweep 36–38, `codex-agent` 23–39. `GH_LOOP_CALL_LINT warnings=0` appears in 46232644540 and 46233894777. No 429s or secondary rate limits appear anywhere. 46233507794's 404 on `git/ref/tags/promote-cycle-frozen` was correctly classified as permanent and not retried.
- The lowest PAT headroom was `remaining=1305 used_in_job=995 calls_in_job=39` (46229962794). Inference: about 956 points were drawn by jobs running alongside it, not by its own calls.
- `GH_PR_READ_CACHE hits=1 misses=3–4` appears in 46229962794, 46231352284 and 46232323497.
- Instrumentation proposals for these were dropped as previously decided (report line 2245: "GH API Call Audit ... rejected | Instrumentation or diagnostic only").

## Prompt Cache & Memory System

- `cache_hit_rate` is 0.787375 (whole window and `review_autofix`, 24 calls; usage available for 24 of 24, unavailable for 0).
- Per run:
  - 46231352284: 0.828798; 722,532 uncached prompt tokens, 5,173,300 cache-read, 346,098 cache-write, 16 calls.
  - 46196002935: 0.653577; 522,186 uncached prompt tokens, 1,263,031 cache-read, 147,272 cache-write, 8 calls.
- Inference: with fewer calls, the written prefix is reused less, so the hit rate drops. No unstable-prefix evidence is visible, because the logs are truncated.
- `context_budget_warn_count` is 0, so there is no prompt-size pressure.
- Coverage is the binding gap. Only 2 of 162 review runs report OpenRouter usage, and only 1 of 162 has `REVIEWER_FINDINGS` lines. That one run (46196002935, PR #10296) has all 4 reviewers `unavailable reason=flagged_by_missing`: one consolidated issue without attribution voids every count for the run (`scripts/review_findings_record.py:744-746`).
- No recommendation in this section. Cache-telemetry proposals were dropped as previously decided (report line 2282).

## Orchestrator Health

1. **Conflict re-dispatch loop (#10066, #9442).**
   - **Evidence.** As in Speed 1. #10066 failed at roughly 1–2 h intervals from 21:29 to 05:07 UTC, including a concurrent pair (46220985434 / 46221002010). Inference: the two judge-dispatch failures at the same resolver step (46207738977, 46218005116) are for #10066, because their Semble result is byte-identical (10,288 B, 2 sources).
   - **Smallest safe mitigation.** Speed 1 (a)–(c).
   - **Indicators to track.**
     - `AUTOFIX_FINGERPRINT_CAP_TRIPPED` count per PR.
     - Failures per PR at `Run Codex resolver, validate, stage, commit` per 24 h (target ≤ 3).
     - Concurrent review runs per PR (target 1).
   - Finding check: new — same evidence as Speed 1.

Indicators only (no recommendation this window):
- **Release gate.** `RELEASE_BLOCKER_REPORTED reason=stable_release_stale age=703554` (~8.1 days) and `AUTO_RELEASE_RUNNER_WAIT_CHECK outcome=bound_reached last_age_hours=95` (46234394279), which dispatched 46234788999. Next collection step: that run's conclusion.
- **Operator-step tracker #10041.** Still `outcome=open reason=unticked`, with 4 `unblock-fixup-*` keys `outcome=unrecognised` and 12 keys `not_ancestor` (46231600808). By design (`scripts/operator_step_issue.py:97-100`), these entries are steps only a person can close.
- **Poller.** 43 of 68 runs were cancelled, many with `cancelled_before_first_step`: pending runs replaced by newer ones, which is coalescing working as designed. 25 succeeded. The poll step ran ~13–14 minutes in 46229983379 and 46230837905, and truncation hides the `ORCH_POLL_CYCLE_SUMMARY` split.
- **Merge lease and merge train.** Every lease tick reports `outcome=no_waiter`. `FINAL_CI_MERGE_RESUME pr=10315 outcome=waiting reason=required_checks_timeout` (46234201367).
- **Old unlinked runs.** 3 active runs without PR linkage (34748435167, 34748435180, 32215723558) date from Aug–Sep 2026. Ghost-run cleanup is a stated non-goal of `docs/plans/reduce-actions-run-volume-plan.md`.
- **Skipped runs.** 496 of 998 runs (49.7%) were skipped, down from the plan's 68–80% baseline. The `issue_comment` router that would cut the 4-workflow fan-out (e.g. 46235088720/751/786/726 at 06:47:45) is a plan non-goal (D19).

## Pipeline Flow Bottlenecks

- **Queueing (dominant).**

  | Run | Job | Queue wait | Work |
  |---|---|---|---|
  | 46229761790 | CI shard 9 | ~46 min | 8m08s |
  | 46232433576 | clarify | ~31 min | ~5m40s |
  | 46232512975 | review gate | ~30 min | — |
  | 46232644674 | CI quick | ~26.5 min | ~7.6 min |
  | 46231401185 | gate, then `deterministic-skip-merge` | 10 min, then 26 min | ~30 s |
  | 46232323497 | judge | ~25 min | — |
  | 46232644540 | `pr-body-lint` | ~23 min | 6 s |
  | 46233507794 | promote follower | 13m22s | ~10 s |

  Review runs queue twice, once for `gate` and once for `codex-agent`: 16.5 + 10 min (46229962794), 9m20s + 8m24s (46231352284). That is an observation only. `gate` feeds 7 downstream jobs (`review_autofix.yml:342-2178`), so folding it in is not a small change.
- **Compute.**
  - Full CI p50 is 1,878 s and p95 7,791.6 s. The 32-shard `tests-system-python` matrix runs 8–10 minutes per shard (46229761790).
  - `review_autofix` p50 is 2,451.5 s and p95 6,123 s.
  - About 52 s of Semble bootstrap is added per review run.
- **Retry overhead.** The resolver loop costs ~14.7 h of wall clock across 13 runs (Speed 1).
- **Merge and conflict overhead.** The resolver loop, #10315 waiting on required checks, and the dead sweep re-run path (Reliability 2), which leaves infra-cancelled final CI unrecovered.
- **Fixes in order of end-to-end impact.**
  1. Resolver-loop cap (Speed 1). Finding check: new — gate cap at `review_autofix_step_evaluate_gate.sh:1102` did not stop 7 failures on #10066.
  2. Sweep CI re-run restoration (Reliability 2). Finding check: new — `ci_cancelled_rerun.py:396` against `ci.yml:29`; run 46234246755 shows 20 of 20 skips.
  3. Semble bootstrap reuse (Speed 2). Finding check: new — prior "Intentionally deferred" entry at report line 359.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows

- **Top bottlenecks.** Runner queue waits of 5–46 minutes across every family, and the review-run double queue (`gate`, then `codex-agent`).
- **Top failure modes.**
  - Merge-conflict resolver failures: 13 runs, PRs #10066 and #9442.
  - Varied CI test failures: 5.
  - The silent sweep CI re-run outage (`invalid_listing` for 20 of 20 PRs).
- **Highest-cost drivers.**
  - Runner time in failed resolver runs (~52,967 s).
  - Review runs averaging 2,686.8 s.
  - Full CI p95 of 7,791.6 s.
  - Tokens: 8,382,361 OpenRouter tokens across 24 calls, from only 2 runs with usage visible.
- **Top 3 prioritized actions.**
  1. Find which cap branch lets the resolver loop through and close it (Speed 1). Finding check: new — 7 failures on #10066 against `FINGERPRINT_CAP_MAX`=3; no prior verdict.
  2. Accept `schedule`-event runs in `list_runs()` and update `tests/test_ci_cancelled_rerun.py:1165` (Reliability 2). Finding check: new — regression of the #9656 fix via #10156; no processing-report verdict.
  3. Keep `install-claude` through the triage cleanup (Reliability 3). Finding check: new — `check_failure_triage.yml:660`; run 46230733787.

## Metrics Appendix

**Runs (window, truncated listing)**

| Scope | Runs | Success | Failure | Cancelled | Skipped/other | Failure rate | p50 s | p95 s |
|---|---|---|---|---|---|---|---|---|
| All (shubhodeep1/coding-workflows) | 998 | 431 | 18 | 53 | 496 | 1.8% (3.6% of non-skipped) | 17 | 4,838 |
| review_autofix | 162 | 146 | 13 | 3 | 0 | 8.0% | 2,451.5 | 6,123.05 |
| ci | 77 | 66 | 5 | 6 | 0 | 6.5% | 1,878 | 7,791.6 |
| orchestrate_poll | 68 | 25 | 0 | 43 | 0 | 0% | 699 | 1,787.8 |
| workflow_failure_heal | 126 | 1 | 0 | 0 | 125 | 0% | 1 | 10 |
| clarify / plan / implement | 82 / 69 / 70 | 13 / 9 / 10 | 0 | 0 | 69 / 60 / 60 | 0% | 1 / 1 / 1 | 650.5 / 856.2 / 3,246.65 |
| workflow_failure_heal_intake | 73 | 30 | 0 | 0 | 43 | 0% | 9 | 1,403.8 |
| check_failure_triage | 43 | 5 | 0 | 0 | 38 | 0% | 6 | 550.5 |

**Review telemetry**

| Metric | Value |
|---|---|
| `cache_hit_rate` | 0.787375 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (all, 121 samples) | 275,000 / 11,668,600 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (`review_autofix`, 25 samples) | 2,550,000 / 8,197,200 |
| `break_glass_count` | 0 |
| `context_budget_warn_count` | 0 |
| `or_calls` (usage available / unavailable) | 24 (24 / 0) |
| Prompt / completion / cache-read / cache-write / total tokens | 1,244,718 / 208,760 / 6,436,331 / 493,370 / 8,382,361 |
| `codex_calls` / `codex_tokens_used` | 0 / 0 |
| `runs_with_log_telemetry` | 126 |

**Resolver-loop runs**

| PR | Runs | Wall s | Semble bytes per run (sources) |
|---|---|---|---|
| #10066 | 7 | 28,565 | 10,288 (2) |
| #9442 | 4 | 19,465 | 11,427 (6) |
| Judge dispatch (inferred #10066) | 2 | 4,937 | 10,288 (2) |

**GH API (from `GH_PAT_BUDGET` in `log_summary`)**

| Run | Job | calls_in_job | paginated | remaining |
|---|---|---|---|---|
| 46229962794 | codex-agent | 39 | 5 | 1,305 (used_in_job 995) |
| 46231569722 | sweep | 38 | 14 | 2,303 |
| 46234246755 | sweep | 36 | 14 | 4,774 |
| 46232323497 | judge codex-agent | 26 | 6 | 3,290 |
| 46235100523 | heal intake | 30 | 9 | 4,932 |
| 46230733672 | heal intake | 6 | 1 | 4,991 |

No HTTP 429s or secondary rate limits were seen.

**Semble / Serena**

| Metric | Value |
|---|---|
| `semble_query_calls` / `semble_query_bytes` | 20 / 196,451 (9,823 B per query); `review_autofix` 17 / 181,699; `orchestrate_poll` 3 / 14,752 |
| `semble_sources_total` / `semble_static_dup_bytes_total` / `semble_echo_lines_dropped` | 81 / 0 / 0 |
| `semble_bootstraps` / failed / unused / total ms | 20 / 0 / 0 / 1,047,885 (~52.4 s each) |
| `semble_fallbacks` (contract-test / runtime) | 52 (52 / 0), CI only, 16 runs |
| Serena query / fallback / response bytes / tool calls / ms | 0 / 0 / 0 / 0 / 0 |

**MCP availability per target**

| Target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| Serena (all targets) | 0 | 0 | 0 |

Other MCP servers observed: none.

**Findings check**

| Status | Count |
|---|---|
| new | 4 |
| recurring | 0 |
| reopened | 0 |
| unverified | 0 |
| dropped: already fixed on this ref | 2 |
| dropped: previously decided | 4 |

The 4 `new` findings are the resolver-loop cap, the `schedule`-event listing, the `install-claude` cleanup and Semble bootstrap reuse. The two already-fixed drops: separating Semble contract-test from runtime fallbacks (report line 2244), and classifying `cancelled_before_first_step` (line 870). The four previously-decided drops:
- AI-memory and prompt-cache telemetry aggregation (line 2282);
- GH API, PR-read-cache and PAT instrumentation (line 2245);
- restoring the full-log archive (line 2283);
- CI first-failing-test logging (line 2280).

**Data gaps**
- `repositories_truncated`: shubhodeep1/coding-workflows (`page_limit_reached`).
- The run-logs directory is absent, so no `errors/`, `slow/` or `recent/` deep dives could be read. The resolver failure reasons for the 13 runs are therefore unknown.
- Review logs are truncated by 1.3–1.8M characters, which hides `AUTOFIX_FINGERPRINT*`, `ORCH_POLL_CYCLE_SUMMARY` and token lines.
- OpenRouter usage is visible for only 2 of 162 review runs, and `REVIEWER_FINDINGS` for only 1 of 162.
- The processing report was readable; its last processed source doc is `workflow-optimization-2026-10-08.md`, so later docs (e.g. 2026-11-25) have no verdicts.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 1 of 162 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 1.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| No REVIEWER_FINDINGS lines in the window | - | - | - | - | - |
