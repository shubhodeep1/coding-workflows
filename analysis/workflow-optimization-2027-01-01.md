<!-- workflow-log-analysis: window_start=2026-12-31T05:35:35Z window_end=2027-01-01T02:55:48Z run=53078545266 -->
Checkpoint: code checks done. Files read:
- `scripts/pr_checks_lib.sh`: the timeout lines at 2879 and 2963 carry no `reason=`; the default `AUTO_MERGE_CHECKS_WAIT_MINUTES=45` is at line 2667; a timed-out wait hands the merge to the poll tick.
- `scripts/semble_helpers.sh`: `stage=` is present.
- `scripts/memory_helpers.sh`: `_memory_clone_detail_category` regex set.
- `scripts/collect_workflow_logs.py`: no PAT-reserve floor; `rate limit` is in `RETRY_MARKERS`.
- `implement.yml`: the gate (line 3956) runs before the commit guard (3979).
- `review_autofix.yml`: merge detect (3852) runs after the reviewers (3177).

Writing the report now.

## Executive Summary

- **Reviews hold a runner for 45 minutes when CI never binds** (reopened, medium confidence). Run 53033397604 (coding-workflows, `Internal: AI Review & Autofix`, PR 12746) spent 2,751s in `Enable auto-merge on PR`. It recorded `auto_merge_wait={outcome: timeout, ci_state: absent, waited_s: 2700}`. A timed-out wait already hands the merge to the poll tick (`_pr_final_ci_merge_pending_mark`), so the last 30 minutes of that wait bought nothing. Seven more sampled coding-workflows review runs cluster at 3,601–4,052s (inference: same pattern; their logs weren't selected). Handing off early when CI is absent would save about 30 runner-minutes per occurrence.
- **Semble lazy bootstrap failed in every run that tried it** (recurring, high confidence). 4 of 4 bootstraps failed (`reason=lazy-bootstrap-failed`) across runs 52913090310, 53068773835, 53033397604 and 52944890652. That cost 59.3s of bootstrap time and produced 0 `SEMBLE_QUERY` calls and 0 bytes. This is a broken rollout hidden by fail-open, not healthy rare fallback. The `stage=` field landed in PR 12720, but none of the four rows carries `semble_bootstrap_failed_stages`, so the cause is still unknown.
- **AI-memory force-tick clones fail in every implement run, and the classifier can't say why** (recurring, high confidence). There were 16 of 16 force-tick-get/put fail-opens across 4 runs (52934574250, 53028268860, 52969801643, 53068773835), all with `clone_detail=other`. The classifier added in PR 12632 doesn't match the real stderr. A three-pattern extension would make the cause visible.
- **The log collector used up the shared PAT's core rate limit** (new, medium confidence). It got HTTP 403 `API rate limit exceeded for user ID 11442166` at 03:02 UTC and lost jobs data for runs 52936440764 and 53061316332. The same identity is inferred to serve the orchestrator. A reserve floor in `scripts/collect_workflow_logs.py` would protect orchestration at the cost of some sampled telemetry.
- **Smaller waste:** run 52967114046 ran the 411s pre-push gate before the `remediation_no_code` commit guard refused the change (new). Run 52913090310 spent $5.58 on reviewer models before failing at `Detect merge conflicts` (new, low confidence).
- **Data gaps:**
  - `coverage.repositories_truncated` lists **shubhodeep1/tele-funtoken-msg-scoring** and **shubhodeep1/coding-workflows**. Only part of their runs are listed (1,000-run page cap, `page_limit_reached=true`). No repository failed collection.
  - The run-logs directory `/home/runner/work/_temp/workflow-log-output` was not mounted, so every claim rests on `analysis_context.json` rows and `log_summary` fields.

## Speed Optimizations

**1. Hand the auto-merge wait to the poll tick early when CI is absent (critical path, runner-slot win)**
- **Evidence:** run 53033397604, job `review / codex-agent`, step `Enable auto-merge on PR` took 2,751s with `auto_merge_wait` outcome=timeout, ci_state=absent, waited_s=2700. The CI run for that PR, 53036747569 (`CI [pr:12746] [delta]`), took 4,356s. Reason-less ~3,600s review runs: 53059130540 (3,605s), 53064232659 (3,601s), 53062379285 (3,705s), 53049062048 (3,730s), 53033422127 (3,679s), 53003716880 (3,768s), 53000894215 (4,052s). Treating those as the same pattern is an inference.
- **Root cause:** `_pr_wait_for_required_checks` in `scripts/pr_checks_lib.sh` polls until `AUTO_MERGE_CHECKS_WAIT_MINUTES` runs out (default 45, line 2667), even when no CI run is bound to the head. The timeout path calls `_pr_final_ci_merge_pending_mark`, and `_mt_final_ci_merge_resume` in the merge train then enables head-bound auto-merge on a later tick. The wait therefore adds no merge capability, only runner time. It also competes with the CI it waits for, whose p50 runner wait is 3,050s (inference: self-inflicted contention).
- **Exact change:**
  1. Diagnostic: add `reason=budget_exhausted_state` to the timeout line at `pr_checks_lib.sh:2879` and `reason=budget_exhausted` at `:2963`. The collector regex already accepts an optional `reason=`, so no parser change is needed.
  2. Behaviour: add `AUTO_MERGE_CHECKS_ABSENT_HANDOFF_MINUTES` (default `15`; `0` turns it off). When `PR_CHECKS_LAST_CI_STATE=absent` and `PR_CHECKS_LAST_PENDING=0` have held for that long, set `PR_CHECKS_WAIT_OUTCOME=timeout`. Then print the line with `reason=ci_absent_handoff`, call the existing `_pr_final_ci_merge_pending_mark`, and `return 1`.
- **Estimated savings:** about 30 runner-minutes per occurrence. If the ~3,600s cluster is the same pattern, several runner-hours per day in coding-workflows (inference).
- **Implementation risk:** low to medium. The merge still happens through the existing SHA-bound status plus poll-tick resume. Restricting the hand-off to absent CI with `pending=0` keeps queued CI runs on the current path.

Finding check: reopened — the prior verdict (2026-12-30, "S1 step 2 (bound or stop the auto-merge wait early)") was `rejected` because "the doc itself gates it on step-1 data, which does not exist yet". Step-1 data (`auto_merge_wait`, PR 12629) now shows outcome=timeout ci_state=absent waited_s=2700 in run 53033397604.

**2. Skip the pre-push gate when the remediation no-code guard will refuse the commit (micro to medium)**
- **Evidence:** run 52967114046 (tele-funtoken-msg-scoring, `AI Implement [issue:7325]`). The slowest step was `Pre-push affected-test gate` at 411s, with 270s unattributed. The run then failed at `Commit changes` with `implement_commit={guard: remediation_no_code, outcome: refused, exit_code: 1}`, after $0.65 of Claude and 1,178s of wall time.
- **Root cause:** in `.github/workflows/implement.yml` the gate (line 3956) runs before `Commit changes` (line 3979). The guard lives in `scripts/implement_commit_changes.sh:941` and calls `files_touched_scope_guard.py` `evaluate_remediation_no_code`. That check is pure Python with no API call, but it only runs after the gate.
- **Exact change:** at the top of `scripts/implement_step_prepush_test_gate.sh`, run `files_touched_scope_guard.py --remediation-no-code-check` on the same staged path list and issue body. On `outcome=block`, log `PREPUSH_TEST_GATE phase=implement outcome=skipped reason=remediation_no_code_pending` and exit 0. The commit-step guard stays authoritative.
- **Estimated savings:** about 7 minutes per refused remediation run.
- **Implementation risk:** low. To stay conservative, skip only when the gate selects no affected tests, so a repair that might add code is never skipped.

Finding check: new — no prior verdict for `remediation_no_code` ordering. The gate-before-guard order is present on this ref (`implement.yml` lines 3956/3979).

*Observation without a new recommendation:* the implement gate is the largest step in tele-funtoken: 2,581s (52934574250), 2,297s (53028268860), 2,328s (52969801643). Every successful implement run also shows `IMPLEMENT_REPAIR:success`, which suggests run1 fails, repair runs, then run2 (inference). The `prepush_run1_secs/repair_secs/run2_secs` fields (PRs 12723/12732) aren't on these rows, likely because the runs predate the release. Check them next window; see the Metrics Appendix dropped count.

## Cost Optimizations

**1. Stop spending reviewer tokens on a head whose merge detection errors (low confidence)**
- **Evidence:** run 52913090310 (fun-token-multi-chain, `AI Review`, PR 1237):
  - `Run reviewer models` took 727s and cost `review codex-agent` $5.58 over 50 turns (OR prompt 212,712 tokens, cache read 1,112,498).
  - The run then failed at `Detect merge conflicts` (1s) with `root_failure_class=merge_detect_error` and no `merge_detect_result`.
- **Root cause (inference):** `Detect merge conflicts` (`review_autofix.yml` line 3852) runs after `Run reviewer models` (3177) and the pre-push gate (3553). A base-ref fetch error therefore surfaces only after the spend. The row has no `MERGE_DETECT_RESULT` line (the emitter landed in PR 12629), so the failing line is unknown.
- **Exact change:** diagnostic first. In the next window read `merge_detect_result.line/rc`. If the failing line is the base fetch loop in `scripts/review_autofix_step_detect_merge_conflicts.sh` (around line 109), add a base-branch `git fetch` preflight, with no conflict evaluation, before `Run reviewer models`. On failure it emits the same `MERGE_DETECT_RESULT outcome=error` line. Conflict detection stays where it is.
- **Estimated savings:** about $5.60 and 12 minutes per occurrence. One occurrence in this window.
- **Quality risk:** none for review content. The preflight only fails earlier on an unreachable base.

Finding check: new — no prior verdict on merge-detect ordering. The ordering is present on this ref (lines 3177/3852).

**2. Semble adds runner time and no context** (cost side of Reliability #2)
- **Evidence:** `semble_query_calls=0`, `semble_query_bytes=0`, `semble_sources_total=0`, `semble_static_dup_bytes_total=0` across all 137 telemetry runs. Bootstrap time was 59,280ms total over 4 failed and unused bootstraps. Semble is not reducing prompt expansion this window; it contributes only about 15s of bootstrap per AI review or validate run.
- **Serena:** disabled (`serena_fallbacks=2`, `reason=disabled`, 0 queries, 0 response bytes). That is the expected state, not noise.
- **Exact change:** none beyond Reliability #2. Fixing the failing stage is what makes Semble pay for itself.
- **Quality risk:** none.

Finding check: recurring — `stage=` diagnostics were recorded `applied` (2026-12-31-2, PR 12720). This window still shows 4/4 failed bootstraps with 0 queries.

Other cost signals, with no new recommendation:
- Claude spend is $51.64: implement $33.28 (64%), review $15.96, clarify $1.26, validate $1.14. The top run is 52969801643 at $14.06 with 1,234,092 cache-write tokens.
- The tele-funtoken review run 52944890652 used 18.3M OpenRouter tokens over 5 calls, against 1.55M for fun-token run 52913090310 and 2.82M for coding-workflows run 53033397604.
- Prompt growth and cache-layout changes were decided earlier; see the Metrics Appendix dropped counts.

## Reliability Improvements

**1. Early hand-off for the absent-CI auto-merge wait** (see Speed #1)
- **Failure class:** timeout-as-wait, not a failed run.
- **Expected impact:** fewer 45-minute runner holds and less queue pressure.
- **Rollback:** set `AUTO_MERGE_CHECKS_ABSENT_HANDOFF_MINUTES=0`.

Finding check: reopened — same evidence and prior verdict as Speed #1 (2026-12-30 S1 step 2, rejected for missing step-1 data; the data now exists in run 53033397604).

**2. Semble lazy bootstrap: 4/4 failures (masked broken rollout)**
- **Failure evidence:**

| Run | Repo | Target | Bootstrap time |
|---|---|---|---|
| 52913090310 | fun-token-multi-chain | `reviewer-context` | 17,719ms |
| 53068773835 | fun-token-multi-chain | `validate-diagnose-context` | 16,923ms |
| 53033397604 | coding-workflows | `reviewer-context` | 10,972ms |
| 52944890652 | tele-funtoken-msg-scoring | `reviewer-context` | 13,666ms |

  Every row shows `semble_bootstraps_failed=1`. The failure rate is 100%.
- **Contract-test fallbacks are noise:** the 36 `reason=contract-test` fallbacks, all in the CI family, are healthy test events, correctly excluded.
- **Root cause category:** tooling/bootstrap, exact stage unknown. `semble_ensure_ready` in `scripts/semble_helpers.sh` now appends `stage=<install_timeout|install_failed|build_failed|index_empty|deadline|…>`, but no row carries `semble_bootstrap_failed_stages`. Either these runs predate the pinned release (likely for the consumer runs before the v1.53.0 wrapper updates at about 02:45–02:50 on 1 January; inference), or the emit-to-collector path drops it.
- **Exact fix:**
  1. Next window, group `semble_bootstrap_failed_stages` by stage. If rows from runs on v1.53.0 or later still lack the map while `semble_bootstraps_failed>0`, the emitter-to-collector path is broken: test `cost_audit.py` against a real `SEMBLE_BOOTSTRAP ... stage=` line.
  2. If the map is present, fix the dominant stage, for example the install timeout budget for `install_timeout`.
- **Expected impact:** turns about 60s per window of dead bootstrap into usable context, or gives evidence to stop bootstrapping.
- **Fail-open:** unchanged. Semble stays optional.

Finding check: recurring — the 2026-12-31-2 Reliability 1 `stage=` and `semble_bootstrap_failed_stages` rows are `applied` (PR 12720), and this window still shows a 100% bootstrap failure rate. The separate "Semble bootstrap/index cache" verdict (rejected) concerns bootstrap time, not this failure rate.

**3. Make force-tick clone failures classifiable**
- **Failure evidence:** `ai_memory.fail_open=4` in each of runs 52934574250, 53028268860 and 52969801643 (tele-funtoken implement) and 53068773835 (fun-token validate), so 16 events in total. Every event has `fail_open_ops={force-tick-get:2, force-tick-put:2}`, `stderr_category=clone_failed` and `fail_open_clone_details={other: 4}`.
- **Root cause category:** unknown remote or clone failure. `_memory_clone_detail_category` in `scripts/memory_helpers.sh` (lines 98–126) recognises auth only via `Authentication failed|…40[13]|could not read Username`. It misses common git messages such as `could not read Password`, `terminal prompts disabled`, `not our ref`, `couldn't find remote ref` and `Permission denied`.
- **Exact fix:**
  - In the classifier, add `could not read Password|terminal prompts disabled` to the `auth` pattern.
  - Add `not our ref|couldn't find remote ref|invalid refspec` as a new `ref` token.
  - Add `Permission denied|could not create work tree|already exists and is not an empty directory` as a new `local_fs` token.
  - Add `ref|local_fs` to the three allowlist `case` blocks (lines 159–165, 1102–1108, 1226–1232). The collector accepts any `AI_MEMORY_TELEMETRY_TOKEN_RE` token, so it needs no change.
- **Expected impact:** the first window after release names the cause of a 100% force-tick clone failure in these phases. Inference: force-tick dedup and claim state is currently unavailable there.
- **Fail-open:** unchanged. Stderr is still never logged, only classified.

Finding check: recurring — the force-tick `stderr_category` (PR 11909) and `clone_detail` (PR 12632) verdicts are `applied`/`already-implemented` (2026-12-23 R1/M1, 2026-12-30 R3). This window shows 16/16 events landing in `other`.

**4. Reserve PAT budget in the log collector** (see the GH API Call Audit, item 1). It stops the collector from causing rate-limit failures in other workflows.

Finding check: new — see GH API item 1.

*No `BREAK_GLASS` or `CONTEXT_BUDGET_WARN` lines appeared* (both counts 0 in every family), so there is no sign of rubric or prompt-size pressure. No `SERENA_PROBE` lines appeared (ok/failed/skipped all 0).

## AI Memory Health

- **Retrieves:** 8 across the telemetry rows. 6 returned records (75%).
  - `keyword_method`: llm 3 with 1 hit (33%; 0 hits in 52913090310 and 52944890652, a hit in 53033397604); plain 5 with 5 hits (100%); none 0.
  - Average `estimated_tokens` is about 476 (3,810 over 8). The budget isn't in the rows. Five plain retrieves returned the same 339 or 367 tokens, so they likely selected the same records (inference).
- **Latency:** `retrieve_duration_ms_max` ranged from 8,133 to 36,305ms, with 53033397604 the slowest. `retrieve_select_duration_ms_max` was at most 3,588ms. Inference: over 80% of retrieve time is clone or fetch, not selection.
- **Fail-open:** 16 events, all force-tick clone failures with `clone_detail=other`; see Reliability #3. `enabled:false` appeared 0 times and `unavailable` 0 times.
- **Push retries:** `push_retries_max=1` with reason `non_fast_forward` in 52967114046, 52934574250 (2 reasons), 52944890652 and 52936440764. That is benign contention. Memory push contention was decided earlier.
- **Recommendation:** the classifier extension in Reliability #3.

Finding check: recurring — as Reliability #3 (PR 12632 applied; 16/16 `other` this window).

## GH API Call Audit

**1. Collector: stop optional fetches below a PAT reserve**
- **Evidence:**
  - Collector errors at 03:02:02 and 03:02:05 UTC: `API rate limit exceeded for user ID 11442166 (HTTP 403)` on `actions/runs/{52936440764,53061316332}/jobs`. Both rows have `jobs_fetch_status=failure`.
  - Earlier consumer `GH_PAT_BUDGET` lines showed `remaining=3433` (tele 53078298454, 02:50), `3451` (mongo 53078268503), `3481` (fun-token 53078243277) and `3499` (bitsafe 53078210994).
  - Inference: the budget fell from about 3.4k to 0 within about 12 minutes, mostly from the collector walking 5,053 runs across 8 repos.
- **Root cause:** `scripts/collect_workflow_logs.py` has no remaining-budget check. It classifies `rate limit` as a retry marker (line 109), but a primary-limit 403 can't succeed before reset.
- **Exact change:**
  - Before the per-run jobs/log phase, and every 100 runs during it, read `gh api rate_limit`. Per GitHub's docs that endpoint doesn't count against the core limit.
  - When `resources.core.remaining < COLLECTOR_GH_RESERVE_CALLS` (new env var, default `1000`), skip optional fetches (sampled-success jobs, not-selected logs) and record `jobs_fetch_status=skipped_budget_reserve`.
  - Don't retry a 403 whose body says `API rate limit exceeded`.
  - This fails open: if `rate_limit` can't be read, keep the current behaviour.
- **Estimated impact:** protects about 1,000 calls per analysis run for the orchestrator and pollers, and removes futile retries. The cost is a few sampled rows when the budget is low.
- **Repo hygiene (§14):** this is a reuse/guard, not a new data call. `rate_limit` is free.

Finding check: new — the processing report has no collector budget-floor verdict. The code has no floor on this ref (`grep` found only `RETRY_MARKERS` and `rate_limit_audit_fallback`).

**Observations (no change):**
- The merge-train release scans are lean: every `MERGE_TRAIN_RELEASE_SUMMARY` has `active_listing_calls=0 file_list_fetches=0` (runs 53078298459, 53078268242, 53078243228, 53078210941, 53078131961; `elapsed_ms` 750–1,555).
- In post-merge-validate-dispatch, `used_in_job` (4–8) was greater than `calls_in_job=1`. That reflects concurrent draws on the same PAT during the v1.53.0 fan-out, not this job's usage.
- No HTTP 429s or secondary limits appear in any `log_summary`.

## Prompt Cache & Memory System

- **Cache hit rates:** `cache_hit_rate` (OpenRouter, usage coverage 1.0) is 0.880 overall, 0.902 for tele-funtoken, 0.724 for fun-token and 0.821 for coding-workflows. `claude_cache_hit_rate` is 0.927 overall.
  - Implement runs: 0.90–0.97.
  - Review codex-agent runs: 0.806 (52913090310), 0.711 (53033397604), 0.940 (52944890652).
  - Clarify: 0.596 (147,328 write against 217,128 read over 2 calls).
- **Budget pressure:** no `CONTEXT_BUDGET_WARN`, so prompt growth isn't eroding cache value in a way the budget guard sees.
- **No new recommendation:** the clarify and orchestrate prompt-cache layout and prompt-prefix instrumentation were decided earlier (see the Metrics Appendix dropped counts). Memory retrieval effectiveness is covered under AI Memory Health.

## Orchestrator Health

- **Poller:** `orchestrate_poll` had 747 runs: 703 success, 44 cancelled (5.9%, for example 53078217750 `cancelled_before_first_step`, a superseded tick), 0 failures. Duration p50 235s, p95 720s. `orchestrate` had 6 of 6 successes.
- **Release:** coding-workflows v1.53.0 reached the consumers between 02:45 and 02:50 (wrapper PRs #7338, #125, #1253, #652, #1142). Every `WORKFLOW_INTEGRITY` check passed with `checked=19 problems=0`. The one integrity failure, 53053376716 (`Read consumer workflow trees (data only)`, 122s), had no logs to diagnose.
- **Promote cycle:** run 53078289584 logged `PROMOTE_CYCLE_PIN outcome=frozen` and `PROMOTE_CYCLE_PENDING_FIXES count=16`. Promote/stable lag was decided earlier.
- **Pain points and mitigations:**
  - Reliability #3: force-tick state is unavailable (100% clone fail-open) in tele-funtoken implement and fun-token validate. Poll ticks still recover.
  - Speed #1: absent-CI merge waits can simply defer to the tick's `ai:final-ci-merge-pending` resume path.

Finding check: recurring — force-tick classification as in Reliability #3 (PR 12632 applied; 16/16 `other`).

Finding check: reopened — auto-merge hand-off as in Speed #1 (2026-12-30 S1 step 2 rejected; step-1 data now present).

- **Indicators to track:**
  - `fail_open_clone_details` distribution, which should leave `other`.
  - The count of `AUTOFIX_AUTO_MERGE_CHECKS … reason=ci_absent_handoff`.
  - The count of `FINAL_CI_MERGE_PENDING outcome=marked`.
  - Poll cancel share, currently 5.9%.
- **Unexplained:** validate 53068773835 (`tracking:1249`) ended `raw_status=harness_error` with `self_heal_attempt=0/2`, even though the self_heal phase logged 16s. There isn't enough evidence without step logs.

## Pipeline Flow Bottlenecks

| Stage | Dominant cost (window) | Type |
|---|---|---|
| clarify/plan | Most runs are skipped fan-out (clarify 230/274, plan 172/217 "other"). A real clarify run (53078514518) took 275s with a 26s hosted-runner wait. | queueing (decided) |
| implement | Pre-push gate 2,297–2,581s per tele run; the repair loop appears in every success | compute and retry |
| review/autofix | `Enable auto-merge on PR` at 2,751s (53033397604); reviewer models at 727s (52913090310); gate at 2,204s (52944890652) | merge wait, compute |
| CI (coding-workflows) | Runner wait p50 3,050s, p95 3,420s. 914,380 slot-seconds is 93% of tracked slots. | queueing (decided) |
| validate | Harness 495s plus diagnose 241s out of 843s (5% of the 14,100s deadline) | compute |

Recommended order by end-to-end impact:
1. Speed #1 (absent-CI hand-off). It frees review runners that are waiting on CI that is itself queued for runners.
2. Reliability #2 (Semble stage).
3. Speed #2 (remediation precheck).
4. Cost #1 (merge-detect preflight, after diagnostics).

Finding check: reopened — Speed #1 as cited (2026-12-30 S1 step 2; run 53033397604).

## Per-Repo Breakdown

### shubhodeep1/tele-funtoken-msg-scoring (truncated)
- **Numbers:** 1,000 runs listed, 11 failures (1.1%), p95 1,927s. Claude spend $39.49 (76% of the total), driven by implement runs 52969801643 ($14.06), 53028268860 ($7.63), 52936440764 ($5.49) and 52934574250 ($5.45).
- **Failures:**
  - 5 Copilot reviews (GitHub-hosted; decided, not actionable).
  - 3 consumer lint `repo-tests` runs (decided).
  - 1 remediation refusal (52967114046).
  - 1 auto-heal dispatch (52943142170, `Validate provenance and synchronize remediation lifecycle`).
  - 1 integrity run (53053376716).
- **Bottleneck:** the pre-push gate, 2.3k–2.6k seconds per implement run.
- **Actions:**
  1. Classify force-tick clone failures (Reliability #3).
     Finding check: recurring — PR 12632 applied; 12 of the 16 `other` events are in this repo's implement runs (52934574250, 53028268860, 52969801643).
  2. Remediation no-code precheck before the gate (Speed #2).
     Finding check: new — run 52967114046, gate at 411s then `remediation_no_code` refused; ordering present at `implement.yml:3956/3979`.
  3. Semble stage follow-up for review run 52944890652 (Reliability #2).
     Finding check: recurring — PR 12720 applied; bootstrap failed (13,666ms) with no stage map.

### shubhodeep1/fun-token-multi-chain
- **Numbers:** 667 runs, 8 failures (1.2%).
- **Failures:** 6 `Enforce dependency audit gate` (decided, consumer-owned), plus review 52913090310 (`merge_detect_error`) and validate 53068773835 (`harness_error`).
- **Cost:** $6.72 Claude.
- **Actions:**
  1. Merge-detect diagnostics, then a base-fetch preflight (Cost #1).
     Finding check: new — run 52913090310, $5.58 spent before `Detect merge conflicts` failed; ordering at `review_autofix.yml:3177/3852`.
  2. Semble stage follow-up (Reliability #2).
     Finding check: recurring — PR 12720 applied; 2 of 2 bootstraps failed here (52913090310, 53068773835).
  3. Force-tick classification for validate (Reliability #3).
     Finding check: recurring — PR 12632 applied; 4 `other` events in 53068773835.

### shubhodeep1/coding-workflows (truncated)
- **Numbers:** 1,000 runs listed, 7 failures, all Copilot code review (decided, not actionable), plus 50 cancelled.
- **Bottleneck:** the CI queue (decided) and ~3,600s review runs.
- **Cost:** $5.43 Claude.
- **Actions:**
  1. Absent-CI auto-merge hand-off (Speed #1).
     Finding check: reopened — 2026-12-30 S1 step 2 rejected for missing data; run 53033397604 shows timeout/absent/2700s.
  2. Collector PAT reserve floor (GH API #1).
     Finding check: new — 403 rate-limit errors at 03:02 UTC; no floor in `scripts/collect_workflow_logs.py`.
  3. Semble stage follow-up (Reliability #2).
     Finding check: recurring — PR 12720 applied; bootstrap failed in 53033397604 (10,972ms).

### shubhodeep1/binance-blessings
- **Numbers:** 900 runs, 2 failures, both Copilot code review (53077859942, 53061043617; decided). No AI spend recorded.
- **Actions:** none specific. The cross-repo collector floor also protects this repo's shared-PAT calls.
  Finding check: new — collector 403s as in GH API #1; no floor on this ref.

### shubhodeep1/bitsafe.io
- **Numbers:** 211 runs, 2 failures: `CI / validate / Run test` in 53078210976 and 53078023585. These are consumer application tests, with no pipeline-owned fix in this repository.
- **Actions:** none specific. This repo only benefits from the collector floor.
  Finding check: new — as GH API #1.

### shubhodeep1/mongo-explorer
- **Numbers:** 141 runs, 0 failures, p95 266s. Integrity passed (53078268544).
- **Actions:** none warranted this window.

### shubhodeep1/multi-user-ai-agent
- **Numbers:** 988 runs, 0 failures, 2 cancelled. One sampled review took 2,060s (53073485045, no logs).
- **Actions:** none warranted this window.

### shubhodeep1/fbc_shutdown
- **Numbers:** 146 runs, 0 failures, p95 344s.
- **Actions:** none warranted this window.

## Metrics Appendix

**Runs**

| Repo | Runs | Success | Failure | Fail rate | Cancelled | p50 s | p95 s |
|---|---|---|---|---|---|---|---|
| tele-funtoken-msg-scoring* | 1000 | 434 | 11 | 1.10% | 15 | 9 | 1927 |
| coding-workflows* | 1000 | 493 | 7 | 0.70% | 50 | 12 | 1769 |
| binance-blessings | 900 | 430 | 2 | 0.22% | 0 | 10 | 673 |
| multi-user-ai-agent | 988 | 417 | 0 | 0% | 2 | 8 | 612 |
| fun-token-multi-chain | 667 | 351 | 8 | 1.20% | 0 | 13 | 498 |
| bitsafe.io | 211 | 157 | 2 | 0.95% | 0 | 124 | 306 |
| fbc_shutdown | 146 | 138 | 0 | 0% | 0 | 139 | 344 |
| mongo-explorer | 141 | 134 | 0 | 0% | 0 | 141 | 266 |
| **Total** | 5053 | 2554 | 30 | 0.59% | 67 | 11 | 904 |

\* truncated

**Failures by family:** copilot_pull_request_reviewer 14 (14 of 21 runs, 66.7%), security_dependency_audit 6 (of 16), lint_exception_handling 3 (of 41), ci 2, review_autofix 1 (of 524), implement 1, validate 1 (of 14), workflow_integrity 1, auto_heal_dispatch 1.

**Wall clock (ms)**

| Scope | p50 | p99 |
|---|---|---|
| all | 11,000 | 4,641,150 |
| review_autofix | 136,000 | 4,298,320 |
| implement | 10,000 | 4,702,480 |
| ci | 4,326,000 | 4,682,190 |
| lint_exception_handling | 2,792,000 | 2,988,980 |
| validate | 997,000 | 997,000 |

**Runner wait p50/p95 (s):** ci 3050/3420, security_dependency_audit 126/519, review_autofix 105/126, workflow_integrity 96/96, auto_heal_dispatch 45/45, lint 16/375, validate 11/11, copilot 3/62, implement 1/2, orchestrate_poll 0/0.

**Tokens and cost**

| Metric | Value |
|---|---|
| Claude calls / cost | 34 / $51.64 |
| Claude input / output | 778 / 285,402 |
| Claude cache read / write | 59,219,543 / 4,628,594 |
| claude_cache_hit_rate | 0.927 |
| OpenRouter calls (usage-available) | 13 (13) |
| OR prompt / completion / total | 1,577,508 / 200,653 / 22,677,172 |
| OR cache read / write | 19,776,381 / 1,122,724 |
| cache_hit_rate (coverage) | 0.880 (1.0) |
| Codex tokens | 0 |
| break_glass_count / context_budget_warn_count | 0 / 0 |

**MCP telemetry**

| Item | Value |
|---|---|
| Semble queries / bytes / sources / static_dup_bytes | 0 / 0 / 0 / 0 |
| Semble bootstraps (failed / unused) / total ms | 4 (4 / 4) / 59,280 |
| Semble fallbacks: runtime lazy-bootstrap-failed / contract-test | 4 / 36 |
| Semble fallback targets | reviewer-context 3, validate-diagnose-context 1 |
| Serena queries / response bytes / tool calls | 0 / 0 / 0 |
| Serena fallbacks | 2 (`disabled`) |
| Serena probes ok / failed / skipped | 0 / 0 / 0 |
| Other MCP servers observed | none |

**GH API**

| Source | Signal |
|---|---|
| Collector | 2× HTTP 403 primary rate limit (03:02 UTC) |
| `GH_PAT_BUDGET` (post-merge-validate-dispatch) | remaining 3433 / 3451 / 3481 / 3499; calls_in_job=1 each |
| Merge train | active_listing_calls=0, file_list_fetches=0 (5 runs) |
| 429 / secondary-limit events | 0 observed |

**AI memory:** 8 retrieves; hit rate 75% (llm 1 of 3, plain 5 of 5); average 476 tokens; max retrieve 36,305ms; 16 fail-opens (force-tick clone `other`); max push retries 1 (`non_fast_forward`).

**Reviewer findings:** 3 runs with lines. openai/gpt-6-luna raised 4 findings (1 lone, rejected). The other three reviewers raised 2 each, all shared.

**Findings check**

| Status | Count |
|---|---|
| new | 3 (collector PAT reserve, remediation precheck, merge-detect preflight) |
| recurring | 2 (Semble bootstrap failure, force-tick clone classification) |
| reopened | 1 (absent-CI auto-merge hand-off) |
| unverified | 0 |
| dropped: already fixed on this ref | 4 (Semble contract-test/runtime split; pre-push gate timing fields, PRs 12723/12732; collector `merge_detect_result`, PR 12629; parallel `orchestrate-poll` CI job) |
| dropped: previously decided | 10 (CI runner queue and re-sharding; skipped-run fan-out in check_failure_triage, workflow_failure_heal and clarify/plan/implement/clarify-respond; fun-token dependency audit gate; consumer lint repo-tests; hosted-runner queue at release fan-out; Copilot code-review failures, not actionable; clarify prompt-cache layout; promote/stable lag; memory push contention; reviewer prompt-growth trimming) |

**Data gaps**
- Run-logs directory not mounted: no step logs, so validate `harness_error`, the integrity and auto-heal failures, and the ~3,600s review cluster are unexplained.
- tele-funtoken-msg-scoring and coding-workflows are truncated at 1,000 runs.
- Two rows have no jobs data (collector 403).
- `prepush_*`, `semble_bootstrap_failed_stages` and `merge_detect_result` are absent from every row, likely because the runs predate the releases that added them.
- `analysis/recommendation-processing-report.md` was readable.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 3 of 524 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 3 | 2 | 0 | 0 | 0 |
| `anthropic/claude-sonnet-5.5` | 3 | 2 | 0 | 0 | 0 |
| `openai/gpt-6-luna` | 3 | 4 | 1 | 1 | 0 |
| `z-ai/glm-5.3-flash` | 3 | 2 | 0 | 0 | 0 |
