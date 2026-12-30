<!-- workflow-log-analysis: window_start=2026-12-08T21:40:23Z window_end=2026-12-10T02:13:15Z run=48452026343 -->
## Executive Summary

- **The collector rate-limited itself and lost this window's evidence.** Between 02:17:42 and 02:20:42 UTC, `scripts/collect_workflow_logs.py` got 56 HTTP 403 "API rate limit exceeded for user ID 11442166" errors: 12 jobs fetches and 44 log-archive fetches. Every AI failure run and every slow CI run selected for a deep dive ended with `log_download_status=transient_failure`, so all token, cache, memory and Semble counters for 4,288 runs are 0. The cause is that `RETRY_MARKERS` (lines 83-89) treats the *primary* rate limit as retryable, and nothing stops fetching once the budget is gone. Four minutes earlier the sweep run 48453102439 logged `GH_PAT_BUDGET … remaining=563`. Fixing this restores deep-dive evidence and stops the collector from draining the PAT that the pipeline shares (inference: the error names a user, so this is the same `GH_PAT`). Confidence: high.
- **One implement issue failed 5 times in a row.** In fun-token-multi-chain, `AI Implement [issue:1080]` failed at "Run Codex implementation" in runs 48292807881, 48317272484, 48349653581, 48379053943 and 48406184392. That is 22,378 s (about 6.2 h) of runner time plus model spend. The failure-fingerprint breaker (`evaluate_failure_fingerprint_breaker`, `scripts/orchestrate_lib.py:4268`) only receives markers from `plan.yml` and `clarify.yml`. `implement.yml` emits no `AI_FAILURE_FINGERPRINT_V1`, so only `MAX_STALL_RECOVERIES_PER_ISSUE=5` stops the loop. Emitting the marker from implement would save about 3.9 h on loops like this one, if the failures share a fingerprint. Confidence: medium (logs could not be fetched).
- **Runner queueing, not compute, dominates latency.** Log summaries show these waits:
  - 24 min for 4 s of work (48451415828)
  - about 24 min (48451112929)
  - 21 min (48451112864)
  - 19 min for 10 s (48451108963)
  - 13 min for 4 s (48451109527)
  - 12 min (48453102439)

  Family runner wait: review_autofix p50 787 s / p95 2,310 s; security_dependency_audit p50 1,589 s; ci p95 10,981 s. The one safe in-repo cut found: `orchestrate_clarify_respond.yml` takes a runner just to apply a first-line marker check that can move into the job-level `if:`. That saves one runner slot and up to minutes of queueing for each non-marker comment. Confidence: medium.
- **The poller's runner-wait metric reads 0 when it should not.** `runner_wait_by_family.orchestrate_poll` reports p50=p95=0 over 114 runs. Log summaries for poll runs show 7–10 min waits (48452021818, 48451084499), and cancelled-before-start poll runs waited up to 1,306 s (48451021224). Excluding jobs that never got a runner in `_runner_wait_from_jobs` makes the metric trustworthy. Confidence: medium-low.
- **Two consumer security gates keep failing in fun-token-multi-chain.** "Enforce CodeQL severity gate" failed 7 of 29 runs, and "Enforce dependency audit gate" failed 11 of 22. Both workflows are owned by the consumer repository, so neither is actionable here (see Per-Repo Breakdown). Confidence: high on the counts.
- **Data gaps.** `coverage.repositories_truncated` lists shubhodeep1/tele-funtoken-msg-scoring, shubhodeep1/fun-token-multi-chain and shubhodeep1/coding-workflows: only part of each one's runs is listed (`page_limit_reached=true`). `repositories_failed` is empty. The full-log directory `/home/runner/work/_temp/workflow-log-output` was not mounted in this sandbox, so this report rests on `analysis_context.json` and the `log_summary` rows.

## Speed Optimizations

1. **Move the clarify-respond marker check into the job `if:` (critical path for standalone clarify answers; small per event).**
   - **Evidence:** In tele-funtoken-msg-scoring, run 48451162288 (`AI Orchestrate Clarify Respond [issue:6282]`, job `respond`) waited about 3 min for a runner (01:46:41 → 01:49:50). It then skipped with `AI_PHASE_GATE_V1 … gate=standalone reason=not_clarify_questions outcome=skip issue=6282`. The triggering comment was a plan containing "Clarification required" but not the `<!-- ai:clarification-questions -->` first line.
   - **Root cause:** In `.github/workflows/orchestrate_clarify_respond.yml`, the job `if:` (lines 58-74) only checks `contains(github.event.comment.body, 'Clarification required')`. The first-line marker check, which both the orchestrator branch (line 189) and the standalone branch (line 208) require, runs inside a step after a runner is assigned.
   - **Exact change:** add the condition below. GitHub's `startsWith` is case-insensitive and does not need the marker to end the line, so it accepts everything the step check accepts. The step check stays as the exact gate, so behaviour is unchanged.

     ```yaml
           contains(github.event.comment.body, 'Clarification required') &&
           startsWith(github.event.comment.body, '<!-- ai:clarification-questions -->')
     ```

   - **Not covered:** the `issue_closed` skip in 48451415828 (24 min queue). That issue may have closed during the queue wait, so filtering on event-time state would be unsafe.
   - **Estimated savings:** one runner slot and about 3–20 min of queue occupancy per non-marker "Clarification required" comment. About 4 s of compute per run.
   - **Risk:** low. The new filter is a superset of the existing step check, and a false job `if:` takes no runner (§26).
   - Finding check: new — the prior `queue-noop-fanout-reduction` item (processing report line 736) was a deferral of broader queue/control-plane changes, not a decision against this; the job `if:` on this ref still lacks the marker condition (`orchestrate_clarify_respond.yml:58-74`).

2. **Stop implement retry loops early.** This is the same change as Reliability #2 and the largest latency win for blocked issues: about 1.3 h per avoided attempt on issue #1080. See Reliability #2.
   - Finding check: new — see Reliability #2.

Micro-optimizations: none recommended. Step-level timing for the slow coding-workflows CI runs (for example 48351316945 at 24,326 s and 48371334646 at 17,487 s) is unavailable because their logs were rate-limited.

## Cost Optimizations

1. **Break repeated identical implement failures (largest measurable avoidable spend).**
   - **Evidence:** fun-token-multi-chain `AI Implement [issue:1080]` failed 5 times at job `implement / implement`, step "Run Codex implementation": 4,018 s, 4,334 s, 4,824 s, 4,103 s and 5,099 s (runs 48292807881, 48317272484, 48349653581, 48379053943, 48406184392). The runs were created at about 2.3 h intervals (11:34 → 21:11 UTC).
   - **Root cause:** the poller's failure-signature breaker is fed only by `plan.yml` (line 4547) and `clarify.yml`. Implement failures post no `AI_FAILURE_FINGERPRINT_V1` marker, so only `MAX_STALL_RECOVERIES_PER_ISSUE` (default `5`, `orchestrate_poll.yml:1932`) bounds the loop. That 5 matches the observed 5 failures (inference).
   - **Exact change:** see Reliability #2.
   - **Estimated savings:** with `STALL_FINGERPRINT_REPEAT_MAX=2`, attempts 3–5 (14,026 s ≈ 3.9 h of runner time and three Codex implementation sessions) are skipped when the fingerprints match.
   - **Quality risk:** low. The breaker hands the issue to `ai:needs-human` (the `FAILURE_FINGERPRINT_DEFAULT_LABEL`) instead of retrying, and it fails open to the existing ladder on any error.
   - Finding check: new — no prior verdict on an implement-phase fingerprint (report grep for `fingerprint` only finds the review-autofix caps and plan/clarify); `AI_FAILURE_FINGERPRINT_V1` appears only in `plan.yml`, `clarify.yml`, `orchestrate_lib.py` and `workflow_failure_heal.py` on this ref.

Token, model and cache assessment: impossible this window. `codex_calls`, `claude_calls` and `or_calls` are 0 across all 100 runs with log telemetry because the AI runs' logs failed to download (Reliability #1).
- **Semble:** 0 queries, 0 fallbacks, 0 bootstraps. The two poller summaries (48452021818, 48451084499) show `SEMBLE_ENABLED: true`, `SEMBLE_BOOTSTRAP_MODE: lazy`, `SEMBLE_AVAILABLE: false`, which is the expected lazy state for a poll job that runs no query. No evidence that Semble adds or removes prompt bytes.
- **Serena:** no `SERENA_*` lines observed.
- **Break-glass and context budget:** no `BREAK_GLASS` or `CONTEXT_BUDGET_WARN` lines (both counts 0). With the logs missing, that is a coverage artefact, not a health signal.

## Reliability Improvements

1. **Collector: stop on primary rate-limit exhaustion and keep a PAT reserve (removes about 100% of this window's evidence loss).**
   - **Failure evidence:** 56 `errors[]` rows from shubhodeep1/coding-workflows, tele-funtoken-msg-scoring, fun-token-multi-chain and binance-blessings, about 3.2 s apart, from 02:17:42 to 02:20:42 UTC. Examples: `jobs` for 48377774303, and `logs` for 48440586101 and 48454115843. All return `gh: API rate limit exceeded for user ID 11442166 … (HTTP 403)`.
   - **Blast radius:** every selected AI failure run lost its log: implement 48406184392 / 48349653581 / 48317272484 / 48379053943 / 48292807881 / 48403393905, and review 48440586101 / 48408909635 / 48329022520 / 48358482804 / 48401584840 / 48421870581 / 48301255823.
   - **Root cause category:** retry classification.
     - `RETRY_MARKERS` (lines 83-89) contains `"rate limit"`, so `_fetch_run_log_archive` (line 1241, `LOG_ARCHIVE_FETCH_RETRIES=3`, backoff 1 s/2 s) and `gh_api_json` retry a primary-limit 403 at once. The primary limit does not reset for up to an hour.
     - No shared flag stops later fetches, so the collector spent about 168 requests (56 × 3) against an exhausted budget.
     - `workflow-log-analysis.yml:231` runs the collector with `secrets.GH_PAT` on non-daily runs, the same pool the review sweep reported at `remaining=563` (48453102439). Inference: the pipeline's own PAT calls also failed until the limit reset.
   - **Exact fix (additive):**
     - Treat stderr that contains `api rate limit exceeded` and not `secondary` as **non-retryable**.
     - Set a module-level `_PRIMARY_RATE_LIMIT_EXHAUSTED` flag. Skip every later jobs or log fetch, giving those runs a new `log_download_status="skipped_rate_limited"`. Add the value to the status sets at lines 1059, 1454 and 3011.
     - Emit one line: `WORKFLOW_LOG_COLLECT_RATE_LIMITED scope=<jobs|logs> skipped_runs=<n> first_at=<iso> reset_at=<iso|unknown>`. Read `reset_at` from `GET /rate_limit`, which does not count against the limit.
     - Before the deep-dive phase, and every 10 fetches, read `GET /rate_limit` and stop deep-dive downloads when `resources.core.remaining < WLA_PAT_RESERVE`. The new env var defaults to `1000` (§8).
     - Register the new log prefix through an `agents.d/` fragment (§25).
   - **Expected impact:** this window would have kept about 1,000 calls of PAT headroom for the pipeline. It would also have produced one clear coverage signal instead of 56 misleading "transient" rows.
   - **Fail-open / rollback:** a skipped fetch is already a supported outcome (`not_selected`/`transient_failure`). Setting `WLA_PAT_RESERVE=0` turns the reserve off, and the secondary-limit retry path is untouched.
   - Finding check: new — no prior verdict on primary-limit handling in the collector (the 2026-10-08 "Restoring the full-log archive" rejection concerns a missing artifact, not request classification); `scripts/collect_workflow_logs.py` lines 83-89, 712-715 and 1249-1255 on this ref still retry it.

2. **Emit a failure fingerprint from `implement.yml` so the existing breaker can trip.**
   - **Failure evidence:** Cost #1 (issue #1080, 5 failures, 6.2 h).
   - **Root cause category:** missing circuit-breaker input. The P3a/P3b breaker (`orchestrate_lib.py:4242-4364`) is phase-generic: the regex accepts `phase=implement`, and unknown phases map to `ai:needs-human`. Only plan and clarify feed it.
   - **Exact fix:**
     - In `implement.yml`'s failure-comment step, reuse the `plan.yml:4546-4600` block verbatim with `--phase implement` (`workflow_failure_heal.py phase-failure-fingerprint`). It makes 2 REST calls on failed runs only, gated by `STALL_FINGERPRINT_BREAKER_ENABLED`, and fails open.
     - Confirm the poller's breaker call site evaluates issues stalled in implement, not only issues in `ai:clarification`/plan states.
     - Check `wc -c .github/workflows/implement.yml` against the 480,000-byte guard (§24). If the block pushes it close, move it into a `scripts/` step helper.
   - **Expected impact:** at most 2 identical implement failures per issue instead of 5.
   - **Rollback:** `STALL_FINGERPRINT_BREAKER_ENABLED=false`.
   - Finding check: new — no prior verdict; `.github/workflows/implement.yml` has no `AI_FAILURE_FINGERPRINT_V1` on this ref (only `plan.yml`, `clarify.yml`).

3. **Collector `runner_wait` reports 0 for jobs that never got a runner.**
   - **Failure evidence:** `summary.runner_wait_by_family.orchestrate_poll` has `p50=0, p95=0, runs=114`. The poll family has 124 cancelled runs, many with `failure_point.step_name=cancelled_before_first_step`, such as 48451021224 (1,306 s) and 48452034856 (569 s). Independent log summaries show 10 min (48452021818) and 7 min (48451084499) runner waits for poll runs.
   - **Root cause (inference):** `_runner_wait_from_jobs` (line 1020) clamps `started_at - created_at` at 0 for jobs cancelled before pickup instead of skipping them. That biases the poller's family statistics to 0.
   - **Exact fix:** skip jobs whose `runner_id` is null or whose steps are all null/skipped. The collector already has `_job_never_ran_a_step` (line 1279).
   - **Impact:** a correct queue-wait baseline for the most frequent family (804 runs). No API cost.
   - **Rollback:** revert the filter.
   - Finding check: new — F1 (2026-11-28-2, applied) introduced the metric; this is a defect in its job selection, visible for the first time in this window's poll rows.

Unattributed failure clusters (no recommendation until logs are available): "Run reviewer models" failed 9 times, in tele-funtoken-msg-scoring (48440586101, 48408909635, 48329022520, 48358482804), binance-blessings (48228766538, 48247570114, 48301255823) and fun-token-multi-chain (48211919215, 48213418650). "Run Codex resolver, validate, stage, commit" failed twice on coding-workflows PR #10808 (48401584840, 48421870581). `REVIEWER_HEALTH:` and `RESOLVER_TERMINAL` already exist to diagnose these once Reliability #1 lands.

## AI Memory Health

No `AI_MEMORY_TELEMETRY:` lines were observed in this window. The log summaries for 48452021818, 48451084499 and 48451162288 say none were visible in the retained portion. Retrieve hit rate, `estimated_tokens` against budget, `keyword_method` mix, `fail_open` and push-retry counts all cannot be computed. The cause is the log-download failure (Reliability #1), not proof that emission is missing; prior verdicts confirm `AI_MEMORY_TELEMETRY` is emitted and that `runs[].ai_memory` is parsed (2026-11-28-2 M1). After Reliability #1 lands, verify that the next window's `runs[].ai_memory` rows are populated for implement and review runs.

## GH API Call Audit

| Hotspot | Workflow / job / step | Volume | Assessment |
|---|---|---|---|
| Collector deep-dive fetches | `workflow-log-analysis.yml` → `scripts/collect_workflow_logs.py` | 56 failed fetches × 3 attempts ≈ 168 requests in 3 min after exhaustion | Unbatched per-run calls with no circuit breaker. See Reliability #1. Estimated reduction: about 168 wasted requests per exhausted run, plus a reserve that protects about 1,000 calls for the pipeline. |
| Review autofix sweep | coding-workflows 48453102439, job `sweep` | `GH_PAT_BUDGET … remaining=563 used_in_job=306 calls_in_job=127 paginated_in_job=32`; `GH_PAT_STEP_CALLS top=__run_6:95`; `dispatched=0` | 95 of 127 calls in one unnamed step for zero dispatches. The step cannot be mapped to a code block from this evidence, and the prior API-002 per-status snapshot item is labelled VALID-BUT-RISKY (report line 628). No change is recommended until the `__run_6` step is identified. |
| Workflow integrity | fun-token-multi-chain 48451109527 | 1 status POST | Healthy. |

Cross-reference with §14: the collector is the only path in this window that spent a large number of calls after the budget was exhausted. Its recommendation adds no new GitHub call except `GET /rate_limit`, which does not count against the limit.

## Prompt Cache & Memory System

- **Cache hit rate:** `cache_hit_rate` is null for every repo and family, and `cache_hit_rate_coverage` is null, because no usage lines were parsed.
- **Context budget:** `context_budget_warn_count` = 0, `break_glass_count` = 0.
- **Cache fragmentation:** prefix variance cannot be assessed without prompt telemetry.
- **Non-model caches:** the sweep's `pr-head-desync-idle-v1` actions cache restored only through a restore key (`…-48449594361-1`, 306 B). That is expected for a per-run key and is small.
- **Recommendation:** none beyond Reliability #1, which restores the inputs this section needs. Previously rejected cache asks (prefix fingerprints, the Semble pickle-index cache) are not raised again: no new evidence answers their recorded reasons.

## Orchestrator Health

- **Poll coalescing works.** orchestrate_poll ran 804 times: 680 succeeded and 124 were cancelled, most with `cancelled_before_first_step`. The cancelled ones are superseded pending runs replaced through `concurrency:`, which §26 intends (inference).
- **Stall-ladder exhaustion instead of a fingerprint trip.** fun-token-multi-chain #1080 used 5 recoveries (Reliability #2). Indicator to track: the count of `AI_FAILURE_FINGERPRINT_BREAKER_V1` trip comments with `phase=implement` against issues that reach `MAX_STALL_RECOVERIES_PER_ISSUE`.
- **Escalation works.** binance-blessings unblock judge 48451623479 logged `UNBLOCK_JUDGE item=903 … op=escalate escalated=operator_step ref=SOLANA_OFT_RECORDED_TRANSFER_UNSET_OPERATOR_STEP outcome=escalated`, a correct hand-off to an operator step. unblock_judge_dispatch went 32 of 32 successful.
- **Clarify-respond gate skips are correct but wasteful.** Speed #1 covers it.
- **Merge-lease waiting.** The sweep 48453102439 skipped most candidates with `reason=merge_lease_wait` (#10991, #10989, #10986), skipped 7 with `active_run`, and logged `VERDICT_WAIT_SKIP … pr=10885 reason=final_ci_merge_pending`. Merge throughput is gated by the coding-workflows CI wall time (Pipeline #1).
- **Clarify loops:** none seen. `ORCHESTRATOR_MAX_CLARIFY_CYCLES: 3` is in effect.

## Pipeline Flow Bottlenecks

1. **Queueing on the shared runner pool (largest end-to-end cost).**
   - Observed waits: 24 min (48451415828), 24 min (48451112929), 21 min (48451112864), 19 min (48451108963), 13 min (48451109527), 12 min (48453102439), 10 min (48452021818).
   - Family runner wait p50/p95: review_autofix 787/2,310 s, security_dependency_audit 1,589/2,590 s, ci 420/10,981 s, security_codeql 470/671 s, implement 178/1,069 s.
   - coding-workflows CI run walls of 13,634–24,326 s (48351316945, 48371334646, 48348478742, 48332320970) far exceed CI's p50 of 978 s, so most of that time is queue (inference).
   - In-repo, safe action: Speed #1. Broader queue reshaping (CI sharding, poll cadence) was decided earlier and is not reopened.
2. **Compute in review/autofix.** review_autofix p50 1,390 s / p95 5,229 s, with coding-workflows `Internal: AI Review & Autofix` runs of 4,400–10,883 s (48362873427, 48424076291). Step attribution is unavailable (logs not selected or rate-limited).
3. **Retry overhead in implement.** Issue #1080 spent 6.2 h in 5 failed attempts (Reliability #2).
4. **Merge/conflict overhead.** `merge_lease_wait` is the dominant sweep skip reason (48453102439), and the resolver failed twice on PR #10808. This is downstream of #1.

Recommended order by end-to-end impact:
1. Reliability #1, which unblocks every other diagnosis.
2. Reliability #2.
3. Speed #1.
4. Reliability #3.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Bottlenecks:** CI run wall up to 24,326 s (48351316945); review_autofix runs up to 10,883 s (48362873427). Truncated listing (999 runs).
- **Failure modes:** CI 48384072256 failed at `tests-system-python (26)` / "Fetch base commits for the shallow checkout (system Python)"; resolver failures on PR #10808 (48401584840, 48421870581).
- **Cost drivers:** review_autofix compute and the collector's PAT drain.
- **Actions:**
  1. Collector rate-limit circuit breaker and PAT reserve (Reliability #1).
     Finding check: new — `RETRY_MARKERS` lines 83-89 still retry the primary limit; no prior verdict.
  2. Implement failure fingerprint (Reliability #2).
     Finding check: new — no `AI_FAILURE_FINGERPRINT_V1` in `implement.yml`; no prior verdict.
  3. Clarify-respond job-level marker filter (Speed #1).
     Finding check: new — `orchestrate_clarify_respond.yml:58-74` lacks it; the prior `queue-noop-fanout-reduction` was a deferral.

### shubhodeep1/fun-token-multi-chain
- **Bottlenecks:** security_dependency_audit runner wait p50 1,589 s; Frontend CI waited 24 min (48451112929).
- **Failure modes:** 27 failures (2.7%):
  - Dependency Audit Gate: 11
  - CodeQL severity gate: 7 (48267261110, 48267552507, 48268165450, 48273511212, 48228563518, 48261883128, 48219531827)
  - implement #1080: 5
  - Solana lockfile check: 2 (48273511377, 48288861687)
  - AI Review: 2
- **Cost drivers:** implement #1080 (6.2 h).
- **Actions:**
  1. Implement failure fingerprint (Reliability #2).
     Finding check: new — see Reliability #2.
  2. Triage the CodeQL severity-gate failures in the consumer repository.
     Finding check: unverified — "Security CodeQL JS-TS" has no template in `workflow-templates/` on this ref, so its code could not be read.

### shubhodeep1/tele-funtoken-msg-scoring
- **Bottlenecks:** 634 of 1,000 runs are skipped fan-out (`issue_comment` → clarify/plan/implement/respond/heal, for example #6281 at 02:11–02:12). Truncated listing.
- **Failure modes:** "Run reviewer models" failed 4 times (logs rate-limited); implement 48403393905 failed.
- **Actions:**
  1. Collector fix (Reliability #1), required to diagnose the reviewer failures.
     Finding check: new — as above.
  2. Clarify-respond marker filter; 48451162288 waited about 3 min to skip.
     Finding check: new — as above.

### shubhodeep1/binance-blessings
- **Failure modes:** "Run reviewer models" failed 3 times (48228766538, 48247570114, 48301255823).
- **Healthy:** the unblock judge escalated #903 correctly.
- **Actions:**
  1. Collector fix, to get reviewer-step evidence.
     Finding check: new — as above.

### shubhodeep1/mongo-explorer
- **Failure modes:** 25 failures (11.6%): 24 zero-second `tier1-*` startup failures, plus security audit 48229350055 at "Resolve audit target" (logs not selected).
- **Actions:** none in-repo. The tier1 consumer workflows were previously rejected as outside this repository (2026-11-28-2 R3), and no new evidence answers that.

### shubhodeep1/fbc_shutdown
- **Failure modes:** 12 zero-second `tier1-*` startup failures. The poller waited about 10 min for a runner (48452021818).
- **Actions:** none in-repo (tier1 previously decided, as above).

### shubhodeep1/multi-user-ai-agent
- **Failure modes:** npm Audit Gate failed twice (48227032560, 48228537157); Finalize Project 26 failed at "Verify Phase 3 parity" (48228537252). Both are consumer-owned.
- **Actions:**
  1. Runner-wait metric fix (Reliability #3); the poller 48451084499 waited about 7 min while the family metric reads 0.
     Finding check: new — `_runner_wait_from_jobs` line 1020 clamps instead of skipping.

### shubhodeep1/bitsafe.io
- **Failure modes:** 0 failures in 177 runs. AI Review 48198337155 took 4,595 s (no logs).
- **Actions:** no repo-specific action; it benefits from the shared changes above.

## Metrics Appendix

**Run outcomes**

| Repo | Runs | Success | Failure (rate) | Cancelled | Other/skipped | p50 s | p95 s |
|---|---|---|---|---|---|---|---|
| tele-funtoken-msg-scoring (truncated) | 1000 | 344 | 5 (0.5%) | 17 | 634 | 7 | 1,839 |
| fun-token-multi-chain (truncated) | 999 | 457 | 27 (2.7%) | 26 | 489 | 46 | 2,067 |
| coding-workflows (truncated) | 999 | 468 | 4 (0.4%) | 41 | 486 | 122 | 5,004 |
| binance-blessings | 527 | 277 | 3 (0.6%) | 21 | 226 | 142 | 1,865 |
| mongo-explorer | 216 | 165 | 25 (11.6%) | 8 | 18 | 326 | 2,273 |
| fbc_shutdown | 192 | 165 | 12 (6.3%) | 8 | 7 | 302 | 1,929 |
| multi-user-ai-agent | 178 | 162 | 3 (1.7%) | 8 | 5 | 435 | 2,100 |
| bitsafe.io | 177 | 163 | 0 | 8 | 6 | 417 | 2,532 |
| **Total** | **4,288** | **2,201** | **79 (1.8%)** | **137** | **1,871** | **159** | **2,672** |

**Key families**

| Family | Runs | Fail | p50 s | p95 s | Runner wait p50/p95 s |
|---|---|---|---|---|---|
| review_autofix | 510 | 11 | 1,390 | 5,229 | 787 / 2,310 (n=11) |
| ci | 147 | 4 | 978 | 15,022 | 420 / 10,981 (n=4) |
| implement | 219 | 6 | 2 | 1,866 | 178 / 1,069 (n=6) |
| orchestrate_poll | 804 | 0 (124 cancelled) | 590 | 2,322 | 0 / 0 (n=114, suspect: Reliability #3) |
| security_dependency_audit | 22 | 11 | 1,770 | 4,022 | 1,589 / 2,590 (n=11) |
| security_codeql | 29 | 7 | 807 | 1,946 | 470 / 671 (n=7) |
| tier1_* (6 families) | 36 | 36 | 0 | 0 | n/a |

**Cost and telemetry (all repos)**

| Metric | Value |
|---|---|
| codex_calls / codex_tokens_used | 0 / 0 |
| claude_calls / input / output / cost | 0 / 0 / 0 / $0.00 |
| or_calls / or_total_tokens | 0 / 0 |
| cache_hit_rate / coverage | null / null |
| wall_clock_p50_ms / wall_clock_p99_ms | 1,000 / 1,477,120 (n=97) |
| break_glass_count | 0 |
| context_budget_warn_count | 0 |
| runs_with_log_telemetry | 100 |

**GH API**

| Metric | Value |
|---|---|
| Collector 403 primary rate-limit errors | 56 (jobs 12, logs 44), 02:17:42–02:20:42 UTC |
| Sweep 48453102439 `GH_PAT_BUDGET` | remaining=563, used_in_job=306, calls_in_job=127, paginated=32, top step `__run_6`=95 |
| 429 / secondary-limit events observed | 0 |

**Semble / Serena / MCP**

| Metric | Value |
|---|---|
| SEMBLE_QUERY calls / bytes | 0 / 0 |
| SEMBLE_FALLBACK (runtime / contract-test) | 0 / 0 |
| SEMBLE_BOOTSTRAP (total / failed / unused / ms) | 0 / 0 / 0 / 0 |
| SERENA_QUERY calls / tool calls / response bytes | 0 / 0 / 0 |
| SERENA_FALLBACK | 0 |
| MCP availability (all targets) | probe_ok 0 / probe_failed 0 / probe_skipped 0 |
| Other MCP servers observed | none |

**Findings check**

| Status | Count |
|---|---|
| new | 4 (Speed #1, Reliability #1, #2, #3; Cost #1 is the same change as Reliability #2) |
| recurring | 0 |
| reopened | 0 |
| unverified | 1 (fun-token CodeQL gate: consumer-owned code not in checkout) |
| dropped: already fixed on this ref | 2 (collector `tier1-*` family normalization; `cancelled_before_first_step` attribution) |
| dropped: previously decided | 4 (fun-token dependency-audit gate and tier1 consumer workflows, both rejected as outside this repository; Semble index actions/cache, rejected as unsafe deserialization; runner-queue/queue-timestamp logging, rejected as measurement-only) |

**Data gaps**
- `repositories_truncated`: tele-funtoken-msg-scoring, fun-token-multi-chain, coding-workflows. `page_limit_reached=true`.
- The full-log directory `/home/runner/work/_temp/workflow-log-output` was not mounted, so there was no `summary.json`, `errors/`, `slow/` or `recent/` access. The `analysis_context.json` rows and `log_summary` fields were used instead.
- All AI-run logs were lost to the collector's rate limit, so token, cache, memory and Semble metrics are structurally zero.
- `analysis/recommendation-processing-report.md` was readable and was used for the findings check.

**Next collection step:** after Reliability #1 lands, rerun the analysis with `since_last_report=true` outside the poller's busy hour. Pull the logs for 48406184392 (implement #1080), 48440586101 (reviewer models) and 48401584840 (resolver) to attribute the remaining clusters.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 0 of 510 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| No REVIEWER_FINDINGS lines in the window | - | - | - | - | - |
