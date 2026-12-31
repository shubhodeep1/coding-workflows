<!-- workflow-log-analysis: window_start=2026-12-31T03:02:26Z window_end=2026-12-31T05:35:35Z run=52909126356 -->
Analysis is done; writing the report now. Two new diagnostic gaps are confirmed in the code (Semble bootstrap failure stage, pre-push gate timing), one earlier finding recurs (zombie runs), and most other candidates were decided in earlier reports.

## Executive Summary

- **Data gaps, stated first.** No repository failed collection and none was truncated (`repositories_failed=[]`, `repositories_truncated=[]`). The full run-logs directory (`/home/runner/work/_temp/workflow-log-output`) was **not mounted**. This report therefore rests only on `analysis_context.json` and the `log_summary` rows; no raw step log was read. Successful runs are sampled at `success_sample_rate=0.07`. 409 of 836 runs ended as skipped or "other". Confidence: high.
- **Semble's lazy bootstrap failed every time it ran, and the logs don't say which stage broke (Reliability 1).**
  - All 5 bootstraps in the window ended `lazy-bootstrap-failed` for target `reviewer-context`, and none was used afterwards: 69,060 ms in total, 0 Semble queries, 0 query bytes.
  - Runs: coding-workflows 52896087008 and 52901234008; tele-funtoken 52893885800, 52899687413 and 52894045660.
  - A 100% failure rate points to a broken rollout hidden by fail-open, not occasional fail-open.
  - `scripts/semble_helpers.sh` (lines 316 and 320) logs the same failed line whether the failure was the install, the install timing out, the index build, an empty index or a missing wrapper.
  - Impact: medium (it decides whether Semble is worth keeping on review runs). Confidence: high on the telemetry, medium on the cause.
- **The pre-push gate takes 12–17 minutes of the review and implement critical path, and its final line has no timing or timeout field (Speed 1).**
  - Review runs on tele-funtoken PR 7297 spent 1,011s (52893885800, round 0) and 1,009s (52899687413, round 1) in "Pre-push affected-test gate".
  - Both are close to the 15-minute default (`PREPUSH_TEST_GATE_TIMEOUT_MINUTES`) plus about 110s of setup. That they hit the timeout is an inference.
  - In implement run 52892363943, `claude_cost_by_step` puts 903,944 ms of Claude time, 13 turns and $0.49 inside the gate. That is the repair editor.
  - Impact: makes up to about 34 minutes per PR (two rounds) diagnosable. Confidence: medium.
- **Two 562-hour zombie review runs are still queued (Reliability 3, recurring).**
  - Sweep run 52909017690 logged `AUTOFIX_SWEEP_STALE_QUEUED` and `ZOMBIE_RUN_IGNORED age_h=562` for runs 47900176961 and 47900652161.
  - The opt-in reaper is still off by default. Impact: low. Confidence: high.
- **Not recommended because they were decided earlier, listed so they stay visible:**
  - The fun-token-multi-chain "Security Dependency Audit" failed in 5/5 runs, a 100% failure rate for that family. It is consumer-owned.
  - Hosted-runner saturation: clarify waited up to about 6 minutes (52908515037), CI quick 5m06s (52907937745).
  - Clarify's Claude cache hit rate was 0.251.

## Speed Optimizations

**1. Add timing and timeout fields to the pre-push gate's final outcome line (critical path, review and implement)**

- **Evidence:**

  | Repo / run | Workflow | Gate step | Run total |
  |---|---|---|---|
  | tele-funtoken 52893885800 | AI Review, PR 7297, round 0 | 1,011s | 2,866s |
  | tele-funtoken 52899687413 | AI Review, PR 7297, round 1 | 1,009s | 2,653s |
  | coding-workflows 52896087008 | Review & Autofix, PR 12649 | 697s | 2,527s |
  | coding-workflows 52892678961 | Implement | 946s | 1,812s |
  | coding-workflows 52893079785 | Implement | 762s | 1,539s |

  In 52892363943 the implement gate's Claude repair turn took 903,944 ms, 13 turns and $0.494. The same consumer's own "repo-tests" job ran for 2,387s and 2,097s before it was cancelled (52893885106, 52899686829). So a 15-minute gate run on tele-funtoken very likely hits its timeout (inference).
- **Root cause (observability):**
  - The final line at `scripts/review_autofix_step_prepush_test_gate.sh:1688` prints `outcome=… initial=… repair=… selected=… ran=… not_run=…` with no elapsed, per-run or timeout field.
  - `rpg_run_wall=$(( rpg_timeout * 60 + 300 ))` (lines 1323 and 1642) is the only time bound, and nothing logs whether run 1 or run 2 reached it.
  - `scripts/implement_step_prepush_test_gate.sh` tracks `gate_started` (line 873) but doesn't print it either.
- **Exact change:** add keys to the end of the existing lines only. Wrap `review_prepush_test_gate_run_once` with `SECONDS` deltas, and the repair call the same way.
  ```bash
  rpg_t=${SECONDS}; review_prepush_test_gate_run_once "${run1}"; rpg_run1_secs=$(( SECONDS - rpg_t ))
  # same for the repair call (rpg_repair_secs) and run2 (rpg_run2_secs)
  review_prepush_test_gate_log "outcome=${final} ... not_run=${rpg_count_not_run} elapsed_secs=$(( SECONDS - rpg_started )) run1_secs=${rpg_run1_secs:-0} repair_secs=${rpg_repair_secs:-0} run2_secs=${rpg_run2_secs:-0} timeout_secs=$(( rpg_timeout * 60 ))"
  ```
  Mirror this in `implement_step_prepush_test_gate.sh`. Then parse `prepush_elapsed_secs`, `prepush_run1_secs` and `prepush_repair_secs` in `scripts/collect_workflow_logs.py`.
- **Estimated savings:** none directly. If `run1_secs` is at or above `timeout_secs` on tele-funtoken, setting a repo-level `PREPUSH_TEST_GATE_TIMEOUT_MINUTES` or using sharding saves about 15 minutes per review round on that repo.
- **Risk:** low. The keys are appended to an existing prefix, and readers match on `outcome=`.

Finding check: new — `analysis/recommendation-processing-report.md` has no verdict on gate timing. Its "pre-push gate timing" row (line 2704) was rejected only because that doc proposed no change. The same ask in the unprocessed `analysis/workflow-optimization-2026-12-31.md` (Speed 1) has no verdict yet. Line 1688 still has no time fields on this ref.

*Dropped (previously decided, not listed as recommendations):*
- Hosted-runner and CI queue waits. Examples: `runner_wait` for review_autofix p95 2,161s and implement p95 1,757s; clarify 52908515037 waited about 6 minutes on `ubuntu-latest`.
- CI shard length, e.g. "Orchestrate poll process unit tests" took 1,115s in 52891280839.

## Cost Optimizations

No new cost recommendation passed the findings check. Signals evaluated:

- **Spend:** $28.77 in Claude spend over 52 calls.
  - review_autofix: $19.69 (68%). implement: $6.39 (22%). clarify: $1.73. orchestrate: $0.95.
  - Top runs: 52899687413 at $7.42 (reviewers $2.26, editor $1.45) and 52892363943 at $6.08 ("Run Codex implementation" $2.45 over 4,302s and 34 turns).
  - 52901234008 spent $3.38 before it was cancelled because the PR closed (`root_failure_class=pr_closed`). The closed-PR exits are already on this ref (PR 12522, PR 12616), and cancel-on-close is the intended behaviour.
- **Prompt-cache fragmentation:**
  - Clarify's Claude cache hit rate is 0.251. Each run writes about 106k cache tokens and reads only about 35.5k, and costs about $0.86 for 2 calls (52908515037, 52908493233). Orchestrate is at 0.243 (52908479587).
  - Both fall under "clarify prompt-cache layout" (report line 2646) and are dropped.
- **Semble:** 0 queries and 0 logged bytes. It added no prompt context and cost 69.1s of failed bootstraps. Bootstrap time and the index cache were decided earlier (report line 2706). The failure-attribution gap is in Reliability 1.
- **Serena:** 0 queries, fallbacks or probes. `SERENA_ENABLED: false` appears in review job env (52908490018). Nothing to evaluate.
- **Reviewer panel:** 4 reviewers raised 21 findings across 4 counted runs, all of them shared, with 0 lone findings. Only 5 of 75 review runs had findings lines, too few to justify changing the panel.
- **Budget signals:** `context_budget_warn_count=0` and `break_glass_count=0` everywhere.

## Reliability Improvements

**1. Record which stage failed on Semble lazy-bootstrap failures**

- **Evidence:** 5 bootstraps, 5 failed, 5 unused, 69,060 ms total, all `semble_fallback_targets={reviewer-context:1}`:

  | Run | Repo | Bootstrap time |
  |---|---|---|
  | 52893885800 | tele-funtoken | 16,681 ms |
  | 52899687413 | tele-funtoken | 15,051 ms |
  | 52894045660 | tele-funtoken | 14,773 ms |
  | 52896087008 | coding-workflows | 12,444 ms |
  | 52901234008 | coding-workflows | 10,111 ms |

  The 4 `contract-test` fallbacks (CI 52891280839) are healthy test noise. The 5 runtime fallbacks are a **100% runtime failure rate**: a broken rollout hidden by fail-open, not rare fail-open behaviour. The earlier 12-31 window had 1 success and 1 failure.
- **Root cause:** `semble_ensure_ready` in `scripts/semble_helpers.sh` has five distinct failure exits, and all of them emit the same `SEMBLE_BOOTSTRAP mode=lazy state=failed … reason=lazy-bootstrap-failed` line (lines 316 and 320):
  - `install_semble.sh` is missing.
  - The install timed out.
  - The install wrote `unavailable` (`install_semble.sh:152`).
  - The wrapper build returned non-zero.
  - The index is empty, or the wrapper isn't executable (line 307).
- **Exact change:** set a fixed token at each exit and add `stage=` to both failed lines and to the paired `SEMBLE_FALLBACK`. Then have `scripts/cost_audit.py` / `scripts/collect_workflow_logs.py` aggregate `semble_bootstrap_failed_stages`.
  ```bash
  # stage ∈ install_missing|install_timeout|install_unavailable|build_failed|index_empty|wrapper_missing|deadline
  _semble_log_event "SEMBLE_BOOTSTRAP" "mode=lazy" "state=failed" "install_ms=${install_ms}" "index_ms=${failed_index_ms}" "reason=lazy-bootstrap-failed" "stage=${fail_stage:-unknown}"
  ```
- **Expected impact:** one window of data would show whether the problem is pin or packaging (`install_unavailable`), a deadline, or indexing. That decides between fixing the bootstrap and setting `SEMBLE_ENABLED=false` for review, which would save about 14s per review run.
- **Rollback / fail-open:** log-only and additive. Every exit keeps returning 1 and writing `state=failed`, so behaviour is unchanged.

Finding check: new — no prior verdict covers failure-stage attribution. The rejected "Reliability 4 (Semble availability)" (report line 2224) was about `SEMBLE_AVAILABLE=false` before the first query under lazy mode. These five are real post-attempt failures, which answers that reason. The decided "Semble bootstrap and index cache" (line 2706) concerns bootstrap time, not failure cause.

**2. Observations with no in-repo action:**
- **fun-token-multi-chain "Security Dependency Audit":** 5/5 failed at "Enforce dependency audit gate" (52906384887, 52906308162, 52908009432, 52901985740, 52898847531). Consumer-owned and decided earlier (report line 2706), so dropped.
- **tele-funtoken "Lint – exception handling":** "Run the repo tests (#7265)" was cancelled after 2,387s and 2,097s (52893885106, 52899686829). This is consumer workflow scope. How these runs were cancelled is not visible without logs.
- **Validate warning:** 52908483265 logged a `Path Validation Error` cache warning ("no cache is being saved"). Which of the `actions/cache` steps in `.github/workflows/validate.yml` (lines 936 and 1024) caused it can't be identified without step logs. This is a collection gap.

**3. Enable the opt-in zombie-run reaper (recurring)**

- **Evidence:** sweep run 52909017690 logged `AUTOFIX_SWEEP_STALE_QUEUED` for internal-review.yml runs 47900176961 (`queued_age_minutes=33730`) and 47900652161 (33723), plus `ZOMBIE_RUN_IGNORED age_h=562`.
- **Root cause:** the guard stops the runs from suppressing dispatch, but `ZOMBIE_RUN_REAPER_ENABLED` defaults to `false` (`scripts/review_autofix_sweep_reaper.sh`), so nothing cancels them.
- **Exact change:** set the repository variable `ZOMBIE_RUN_REAPER_ENABLED=true` on coding-workflows. It is bounded by `REVIEW_AUTOFIX_SWEEP_REAPER_MAX_PER_SWEEP`.
- **Impact:** removes two permanent warnings from every sweep. Rollback: unset the variable.

Finding check: recurring — the prior verdict was already-implemented ("zombie queued-run guard", report line 2705). The runs are still queued in this window. The same item is pending in the unprocessed `analysis/workflow-optimization-2026-12-31.md` (Reliability 3).

## AI Memory Health

- **Retrieve:** 8 operations, all in slow-run rows.
  - Hit rate: 5/8 = 62.5%.
  - Estimated tokens: 7,942 in total, 993 on average. `token_budget` is not carried by the collector, so a budget comparison isn't possible.
  - `keyword_method`: llm 6, plain 2 (implement runs 52892363943 and 52892678961), none 0.
- **Zero-record retrieves:** all three were tele-funtoken review runs (52893885800, 52899687413, 52894045660), each at 195 tokens. `retrieve_unavailable=0`, so these are empty selections rather than outages (inference: `no_eligible_records`).
- **Latency:** `retrieve_duration_ms_max` ranges from 19,268 to 41,534 ms, median about 35.0s. `select_duration_ms` is 547–6,110 ms, so the branch read is about 16–38s per retrieve and sits on the review and implement critical path. The read-clone timeout (PR 12518, report line 2640) already bounds it.
- **Fail-open:** 0 fail-open, 0 `enabled:false` and 0 `unavailable` events.
- **Push retries:** `push_retries_max=4` in 52894045660 (`non_fast_forward:5`). That is contention, which was decided earlier ("memory push batching and contention", report line 2646).
- **Poller:** rows (52909279187, 52909116578) show `ops=2` and no retrieves, as expected.
- **No new recommendation:** the telemetry is present and the remaining gaps were decided earlier.

## GH API Call Audit

| Repo / run | Workflow / job | calls_in_job | Top steps | Remaining |
|---|---|---|---|---|
| coding-workflows 52908192222 | orchestrate_poll / poll | 76 (8 paginated, 33 pages) | process_tracking:51, merge_train_release:6 | 3,065 |
| fun-token 52909279187 | orchestrate_poll / poll | 62 | process_tracking:44 | **2,568** |
| tele-funtoken 52909105079 | orchestrate_poll / poll | 56 | process_tracking:39 | 3,933 |
| fbc_shutdown 52909116578 | orchestrate_poll / poll | 43 | standalone_stall_recovery:16, unblock_scan:8 | 2,630 |
| mongo-explorer 52907658789 | orchestrate_poll / poll | 21 | unblock_scan:5 | 3,704 |
| coding-workflows 52909017690 | review sweep | 31 (13 paginated) | sweep_enumerate:16, sweep_ci_cancelled_rerun:5 | 3,034 |
| fun-token 52909618794 | workflow_failure_heal / report | 5 | `__run_8`:5 | 3,926 |
| binance 52908969208 | post-merge validate dispatch | 1 | — | 4,053 |

- No HTTP 429 or secondary rate limit appeared anywhere. Every poller stayed above `POLL_OPTIONAL_PAT_FLOOR=1500`.
- One permanent 404 per follower run (`tags/promote-cycle-frozen`, 52907600975 and 52907571243) is the expected no-tag path, which was decided earlier (report line 2469).
- The `process_tracking` hot spot (39–51 calls per tick) was decided earlier (report line 2706), so it is dropped. No new batching recommendation passed the check.

## Prompt Cache & Memory System

- **Overall:** `cache_hit_rate=0.840` (usage-available, coverage 1.0). The Claude hit rate is 0.874, from 21.16M cache read against 3.05M cache write.
- **By family:** implement 0.961, review_autofix 0.828 (Claude) / 0.840 (combined), clarify **0.251**, orchestrate **0.243**.
- **Fragmentation hot spots:**
  - Clarify and orchestrate runs make 1–2 calls, each writing about 106–110k tokens against a stable read of about 35.5k. That pattern fits a shared static prefix followed by per-issue content that is cached but never re-read (inference).
  - Short review runs: coding-workflows 52901234008 had an OpenRouter hit rate of 0.396, and 52896087008 had 0.530.
- **Context pressure:** `context_budget_warn_count=0`. Prompt growth is not eroding cache value.
- **No new recommendation:** prompt-cache layout and instrumentation was decided earlier (report lines 2646 and 2706), and this window doesn't answer the recorded reason.

## Orchestrator Health

- **Poller:** 82 of 84 runs succeeded. Two runs were cancelled before their first step (52907979628 after 107s, 52902546536 after 422s), which looks like a newer run replacing one still queued.
- **Skipped fan-out:** clarify-respond 42/43, plan 35/43 and implement 36/43 runs were skipped. This falls under the decided "skipped-run fan-out" item.
- **Promote:**
  - The follower advanced `68173534→73d3b40b` (52907571243), so the earlier freeze moved on.
  - The cycle re-pinned candidate `73d3b40b` with `PROMOTE_CYCLE_PENDING_FIXES count=16` (52907839694).
  - Internal runs now report `SUPPORT_REF sha=73d3b40b`.
- **Escalations:**
  - binance unblock judge #940: `op=escalate outcome=skip reason=operator_escalated` (52909646073). It is waiting on a human.
  - tele-funtoken auto-heal reconcile: 20/20 processed items were `in_progress reason=human_review` and 22 were `skipped_budget` (52907866025). This was decided earlier (report line 2663).
- **Merge controller:** shadow mode on coding-workflows, with `decisions=0` (52908651387).
- **Indicators to track:** pending fixes on the pinned candidate, the count of `ZOMBIE_RUN_IGNORED` lines, the poller `remaining=` minimum, and once Reliability 1 lands, the `SEMBLE_BOOTSTRAP state=failed stage=` distribution.

## Pipeline Flow Bottlenecks

1. **Implement compute.** Issue 12640 went from plan (52890849247, 720s) to implement (52892363943, 7,883s). The time went to "Run Codex implementation" (4,412s) plus an IMPLEMENT_REPAIR pass, and about 904s of gate repair. This is the largest single compute block.
2. **Review rounds × pre-push gate.** tele-funtoken PR 7297 needed two rounds of about 2,650–2,870s each, with about 1,010s of gate time in each. That is about 34 minutes of gate time per PR. Fix: Speed 1, which provides the diagnosis.
3. **Queueing.** The account-wide hosted-runner limit adds 37s to 6 minutes to clarify, orchestrate, validate and CI quick runs. Examples: 52908515037, 52909061142, 52907937745. Decided earlier, so no action.
4. **Semble bootstrap.** About 14s per review run spent on a bootstrap that always fails. Fix: Reliability 1.
5. **Merge and conflict overhead:** none observed. The merge train was idle (`MERGE_TRAIN_IDLE_PROBE outcome=skip reason=all_released` across cancel-on-close runs).

Finding check: new — this ordering restates Speed 1 and Reliability 1, each checked above.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Top bottlenecks:** implement 7,883s (52892363943); CI 5,296s (52891280839); clarify queued about 6 minutes.
- **Failure modes:** 0 failures. 6 cancellations, including 52901234008 (`pr_closed`).
- **Cost drivers:** $15.05 in Claude spend.
- **Actions:**
  1. Semble bootstrap `stage=` (Reliability 1).
     Finding check: new — see Reliability 1.
  2. Pre-push gate timing fields (Speed 1).
     Finding check: new — see Speed 1.
  3. Enable the zombie reaper (Reliability 3).
     Finding check: recurring — see Reliability 3.

### shubhodeep1/tele-funtoken-msg-scoring
- **Top bottlenecks:** review runs of 2,866s and 2,653s, each with about 1,010s of pre-push gate; lint repo-tests cancelled at about 2,100–2,400s.
- **Cost drivers:** $13.72 in Claude spend; 22.2M OpenRouter tokens.
- **Memory:** 0/3 retrieve hits.
- **Actions:**
  1. Use Speed 1's `run1_secs` to confirm the 15-minute gate timeout.
     Finding check: new — see Speed 1.
  2. Semble `stage=` (3 of the 5 failed bootstraps are here).
     Finding check: new — see Reliability 1.

### shubhodeep1/fun-token-multi-chain
- **Failure modes:** dependency audit gate failed 5/5. Consumer-owned and decided earlier, so dropped.
- **Observation:** `CONTRACT_SIZE contract=FunGameEngine deployed=24188` is 388 bytes under the EIP-170 limit (52908009507). This is consumer code with no in-repo action.
- **Actions:** no action passed the findings check.

### shubhodeep1/binance-blessings
- 82 runs, 0 failures. Queue waits of 33–111s on DO runners (52908489944).
- Unblock #940 has been escalated to an operator.
- No action passed the check.

### shubhodeep1/bitsafe.io
- 35 runs, 0 failures. Provider-outage sweep idle (52908173511).
- No action passed the check.

### shubhodeep1/fbc_shutdown
- 36 runs, 0 failures. The poller waited 97s for a runner (52909116578).
- No action passed the check.

### shubhodeep1/mongo-explorer
- 34 runs, 0 failures. Poller at 21 calls (52907658789).
- No action passed the check.

### shubhodeep1/multi-user-ai-agent
- 36 runs, 0 failures. No queue delay observed (52908575227).
- No action passed the check.

## Metrics Appendix

**Runs by repo**

| Repo | Runs | Success | Fail | Cancelled | Other | p50 s | p95 s | wall p50 ms | wall p99 ms |
|---|---|---|---|---|---|---|---|---|---|
| coding-workflows | 285 | 109 | 0 | 6 | 170 | 7 | 738 | 13,500 | 6,460,150 |
| tele-funtoken | 198 | 75 | 0 | 2 | 121 | 9 | 464 | 855,500 | 2,864,110 |
| fun-token-multi-chain | 130 | 66 | 5 (3.8%) | 0 | 59 | 14 | 465 | 12,500 | 599,000 |
| binance-blessings | 82 | 52 | 0 | 0 | 30 | 82 | 527 | 14,000 | 251,560 |
| bitsafe.io | 35 | 28 | 0 | 0 | 7 | 134 | 289 | 90,000 | 133,120 |
| fbc_shutdown | 36 | 28 | 0 | 0 | 8 | 127 | 311 | 190,000 | 246,840 |
| mongo-explorer | 34 | 27 | 0 | 0 | 7 | 128 | 273 | 20,000 | 124,860 |
| multi-user-ai-agent | 36 | 29 | 0 | 0 | 7 | 127 | 260 | 18,000 | 23,880 |
| **Total** | **836** | **414** | **5** | **8** | **409** | **12** | **540** | **23,000** | **4,877,810** |

**Tokens, cost and cache**

| Metric | Value |
|---|---|
| Claude calls / turns / cost | 52 / 342 / $28.77 |
| Claude input / output tokens | 536 / 192,646 |
| Claude cache read / write | 21,155,963 / 3,051,136 (hit 0.874) |
| OpenRouter calls / prompt / completion / total | 19 / 1,999,036 / 135,785 / 23,061,443 |
| OpenRouter cache read / write | 19,256,044 / 1,671,326 |
| `cache_hit_rate` (coverage) | 0.840 (1.0); coding-workflows 0.483, tele-funtoken 0.854 |
| Codex calls / tokens | 0 / 0 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |

**Runner wait by family (s)**

| Family | p50 | p95 |
|---|---|---|
| ci | 83 | 4,090 |
| review_autofix | 105 | 2,161 |
| implement | 112 | 1,757 |
| security_dependency_audit | 194 | 400 |
| orchestrate_poll | 21 | 371 |

**GH API:** poller `calls_in_job` ranged 21–76; review sweep 31; minimum `remaining` 2,568; 0 rate-limit events.

**Semble, Serena and MCP**

| Metric | Value |
|---|---|
| Semble queries / bytes / sources / static_dup_bytes | 0 / 0 / 0 / 0 |
| Semble bootstraps / failed / unused / ms | 5 / 5 / 5 / 69,060 (avg 13,812) |
| Semble fallbacks | 9 (runtime `lazy-bootstrap-failed` 5; `contract-test` 4) |
| Serena queries / response bytes / tool calls | 0 / 0 / 0 |
| Serena fallbacks | 0 |
| MCP availability, Serena | probe_ok 0 / probe_failed 0 / probe_skipped 0 |
| Other MCP servers observed | none |

**AI memory:** 8 retrieves, 62.5% hit rate, 993 average tokens, llm 6 / plain 2 / none 0, fail-open 0, `push_retries_max` 4.

**Reviewer findings:** 75 review runs, 5 with findings lines, 1 unavailable run (3 lines, `consolidator_missing`). Each reviewer took part in 4 counted runs:

| Reviewer | Raised | Shared | Lone |
|---|---|---|---|
| anthropic/claude-opus-5.5 | 6 | 6 | 0 |
| anthropic/claude-sonnet-5.5 | 6 | 6 | 0 |
| z-ai/glm-5.3-flash | 5 | 5 | 0 |
| openai/gpt-6-luna | 4 | 4 | 0 |

**Findings check**

| Status | Count |
|---|---|
| new | 2 |
| recurring | 1 |
| reopened | 0 |
| unverified | 0 |
| dropped: already fixed on this ref | 2 (closed-PR review exit, PR 12522; Semble contract-test/runtime split) |
| dropped: previously decided | 10 (dependency audit gate; CI/hosted-runner queue and re-sharding; Semble bootstrap time and index cache; clarify/orchestrate prompt-cache layout; `process_tracking`; skipped-run fan-out; memory push contention; `promote-cycle-frozen` 404; auto-heal reconcile starvation; promote/stable lag) |

**Data gaps**
- The run-logs directory was not mounted, so no raw step logs were read.
- `success_sample_rate=0.07`.
- Many `log_summary` rows report 50k–650k characters truncated, so `BREAK_GLASS` / `AI_MEMORY_TELEMETRY` lines may be hidden there.
- `analysis/recommendation-processing-report.md` was readable. Its latest entry is the 12-30 doc; the earlier 2026-12-31 doc is not yet processed.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 5 of 75 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 1.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 4 | 6 | 0 | 0 | 0 |
| `anthropic/claude-sonnet-5.5` | 4 | 6 | 0 | 0 | 0 |
| `openai/gpt-6-luna` | 4 | 4 | 0 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 4 | 5 | 0 | 0 | 0 |
