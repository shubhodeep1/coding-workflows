<!-- workflow-log-analysis: window_start=2026-12-30T03:43:58Z window_end=2026-12-31T03:02:26Z run=52890524821 -->
## Executive Summary

- **Data gaps (stated first).** `shubhodeep1/coding-workflows` is **truncated**: `coverage.page_limit_reached=true`, and only 1,000 of its runs are listed. No repository failed collection. The full run-logs directory (`/home/runner/work/_temp/workflow-log-output`) was **not mounted**, so this report rests only on `analysis_context.json` fields and the `log_summary` rows. No raw step log was read. Success runs are sampled at `success_sample_rate=0.07`. Confidence: high.
- **The frozen promote candidate cannot say why its state is unreadable (Reliability 1).** Both follower runs in this window, 52887554346 and 52889499342, logged `PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=state_unavailable` for tracking issue 12588 / candidate `68173534…`. The freeze age was about 23.2–23.6h. Internal runs resolve their scripts from that candidate (`SUPPORT_REF source=promote_candidate sha=68173534…`), so fixes merged to main do not reach the internal pipeline. `scripts/promote_candidate_follow.sh::follow_crash_cycle_state` folds four different failures into that one token. Adding a `detail=` key is a small, additive fix. Impact: high (shortens triage of a release-blocking freeze). Confidence: medium.
- **The 38-minute pre-push gate has no timing breakdown (Speed 1).** In run 52734895072, "Pre-push affected-test gate" took 2,294s, about 42% of the 5,428s review run. The gate's final outcome line (`scripts/review_autofix_step_prepush_test_gate.sh:1688`) prints no `elapsed_secs`, although the resolver's version does. Impact: enables targeting the largest single step on the review critical path. Confidence: medium.
- **16 AI-memory force-tick fail-opens with no root cause (AI Memory Health / Reliability 2).** Four tele-funtoken validate runs each logged `fail_open=4` with `clone_failed`. The shell already emits `clone_detail` (PR 12534), but the collector drops that field. Impact: turns 16 opaque fail-opens per window into classified ones. Confidence: high that the collector drops it; low on whether these consumer runs emitted it.
- **Shared PAT fell below the poller's optional-work floor (GH API 1, unverified).** Run 52889197803 ended at `remaining=1385`, below `POLL_OPTIONAL_PAT_FLOOR=1500`. Its `process_tracking` step made 41–85 calls per tick, but those calls cannot be attributed to individual tracking issues. Confidence: low, because `scripts/orchestrate_poll_process.sh` is not in this checkout.
- **Consumer Solana OFT CI fails 20 minutes too late (Speed 2).** Three runs (52719862290, 52725547622, 52730133587) failed at a 4–6s "Run solana/ config tests" step only after a 526–706s `anchor build -v`. That is about 64 runner-minutes of job time spent before a deterministic failure. Impact: medium (fail fast in the consumer). Confidence: high.

## Speed Optimizations

**1. Add elapsed and phase timing to the review pre-push gate's final line (critical path)**
- **Evidence:** coding-workflows run 52734895072 ("Internal: AI Review & Autofix", job `review / codex-agent`). Its slowest step is "Pre-push affected-test gate" at 2,294s out of a 5,428s run. Other review runs in the window took 2,262–4,002s (52850252583, 52819217886, 52760422437), but their step logs were not collected, so how much of that time the gate takes is unknown.
- **Root cause (observability):** the gate keeps internal budgets (`rpg_step_budget=3300` and `rpg_editor_reserve=900` at line 1552, `step_budget=6900` at line 1778). However, its final `outcome=${final} initial=… repair=… selected=… ran=… not_run=…` line (line 1688) has no time fields. The resolver's `PREPUSH_TEST_GATE phase=resolver_detail … elapsed_secs=` line (`scripts/review_conflict_resolve.sh:2082`) does. Without them, nobody can tell whether the 2,294s went to the test run, the repair editor, or a second run.
- **Exact change:** append additive keys to the line at 1688, using the `SECONDS` baseline already held in the same function (verify `rpg_started` is in scope there). Then have `scripts/collect_workflow_logs.py` parse `prepush_elapsed_secs` and `prepush_repair_secs` into the run row.
  ```bash
  review_prepush_test_gate_log "outcome=${final} initial=${initial} ... not_run=${rpg_count_not_run} elapsed_secs=$(( SECONDS - rpg_started )) repair_secs=${rpg_repair_secs:-0}"
  ```
- **Estimated savings:** none directly. It identifies where up to about 38 minutes of the review critical path goes. If the repair loop dominates, the existing budgets can be tuned in a later change.
- **Risk:** low. It only adds keys to an existing log prefix, and existing readers match on the `outcome=` prefix.

Finding check: new — no prior verdict on gate duration or timing in `analysis/recommendation-processing-report.md`; the line at 1688 still has no elapsed field on this ref.

**2. Run the Solana config tests before the verifiable build (consumer fun-token-multi-chain; critical path for failing PRs)**
- **Evidence:**

  | Run | Total | Job time | `anchor build -v` | Failing step |
  |---|---|---|---|---|
  | 52719862290 | 1,476s | 1,456s | 706s | "Run solana/ config tests", 6s |
  | 52725547622 | 1,423s | 1,286s | 650s | "Run solana/ config tests", 5s |
  | 52730133587 | 1,148s | 1,122s | 526s | "Run solana/ config tests", 4s |

- **Root cause:** a seconds-long config test is ordered after the 9–12 minute build inside the "Solana OFT Build/Test" job.
- **Exact change:** in the consumer's "Solana OFT CI" workflow, move "Run solana/ config tests" ahead of "Verifiable build of the OFT program (anchor build -v)". This applies only if the tests do not read build artifacts, which needs checking in the consumer. The workflow is consumer-owned and not in this repo's `workflow-templates/`.
- **Estimated savings:** about 18–24 minutes per failing run, roughly 60 runner-minutes across the three failures in this window.
- **Risk:** low if the tests have no dependency on build output.

Finding check: new — no prior verdict on Solana OFT CI. Consumer-owned items such as the dependency audit gate were rejected earlier (report line 2470) because they live outside this repo; this one also lives in the consumer.

## Cost Optimizations

No new cost recommendation passed the findings check. Signals evaluated:
- **Spend concentration:** `review_autofix` is $32.74 of $36.91 Claude spend (88.7%). Two runs dominate:
  - 52734895072: $20.25, 97 turns, Claude cache hit 0.923, 2.14M cache writes.
  - tele-funtoken 52695061078: $12.49, Claude cache hit **0.472**, with 1.87M cache writes exceeding 1.67M cache reads.
  The low hit rate on the second run falls under "prompt-cache layout and instrumentation", decided earlier (report lines 874 and 2287), so it is dropped.
- **Semble:** one query (52695061078, `semble_query_bytes=34531`, `sources=11`, `static_dup_bytes=0`), so the context it added was not duplicate static content. It came after a **75,875 ms** bootstrap, about 76s spent to serve one 34.5 KB query. The other bootstrap (52734895072) failed after 10,062 ms and went unused (`lazy-bootstrap-failed`, target `reviewer-context`). Both fall under "Semble bootstrap/index cache", decided earlier (report line 2608), so they are dropped.
- **Serena:** zero queries, fallbacks and probes. `SERENA_ENABLED: false` appears in review job env (run 52887552861 summary). Nothing to evaluate.
- **Other:** `context_budget_warn_count=0` and `break_glass_count=0` everywhere. Security audit on generated-chore PR 12639 fell back from a delta audit to a full one (`SINGLE_ISSUE_SECURITY_PASS … outcome=full reason=no_clean_ancestor checked=0`, run 52886483471), but the whole run cost only $0.33, so no change is worth it.
- **Reviewer panel overlap:** across 2 runs, 0 lone findings were accepted, and the one lone finding (sonnet) was rejected. Only 2 of 365 review runs had reviewer-findings lines, too few to justify changing the panel.

## Reliability Improvements

**1. Add `detail=` to the promote follower's `state_unavailable` skip**
- **Evidence:** coding-workflows "Promote candidate follower":
  - Run 52887554346 logged `PROMOTE_CANDIDATE_FOLLOW outcome=frozen age_secs=83558` and `PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=state_unavailable source=follower tracking_issue=12588 candidate=68173534…`.
  - Run 52889499342 logged the same with `age_secs=84841`.
  - In both runs, "Restore the crash-scan progress" missed on the exact key **and** on the `promote-follow-crash-` restore-key prefix.
- **Root cause:**
  - In `follow_infra_crash_check`, a `follow_crash_cycle_state` failure at line 715 returns before `follow_crash_save_progress` (line 822). So no follower run in this freeze has ever saved progress, which matches the prefix-wide cache miss. This is an inference from the code path.
  - `follow_crash_cycle_state` (lines 280–291) returns 1 for four different causes, all with stderr discarded: the jq author filter fails, `orchestrate_state_v2.py extract` fails, the state is empty or over 8 MiB, or the schema check fails.
  - The same check drives the freeze-liveness fallback (line 531, `FOLLOW_LIVENESS_REASON=state_unavailable`). The infra-crash escape and the liveness signal are therefore both blind while candidate `68173534` stays pinned as the internal `SUPPORT_REF`.
- **Exact change:** set a fixed token inside `follow_crash_cycle_state`, then print it as additive keys on the two skip lines (716 and 874). Leave the `FOLLOW_LIVENESS_REASON` token unchanged; it is a contract value.
  ```bash
  FOLLOW_STATE_DETAIL=""; FOLLOW_STATE_BYTES=0
  jq ... > "${state}.comments" 2>/dev/null || { FOLLOW_STATE_DETAIL=comments_filter; return 1; }
  python3 ... extract ... > "${state}" 2>/dev/null || { FOLLOW_STATE_DETAIL="extract_failed"; return 1; }
  # empty -> detail=empty ; > 8 MiB -> detail=oversize (FOLLOW_STATE_BYTES=<n>) ; jq -e fails -> detail=schema_invalid
  follow_crash_skip state_unavailable "tracking_issue=${tracking}" "candidate=${candidate}" "detail=${FOLLOW_STATE_DETAIL:-unknown}" "state_bytes=${FOLLOW_STATE_BYTES}"
  ```
- **Expected impact:** a freeze stuck on unreadable state becomes classifiable from one log line, where today it needs a manual state dump. If `detail=oversize` shows up, the 8 MiB cap is the cause.
- **Rollback / fail-open:** additive and log-only. Every path still returns 1 and keeps the freeze (fails closed), exactly as today.

Finding check: new — no prior verdict on `PIN_RELEASE_SKIPPED`, `state_unavailable` or the crash-scan cache. The previously decided "promote-candidate unfreeze" (report line 2608) is a different, behaviour-changing ask and is not raised here.

**2. Carry force-tick `clone_detail` through the collector**
- **Evidence:** every tele-funtoken "AI Validate [tracking:7234]" run in the slow set had `fail_open=4` (`force-tick-get:2`, `force-tick-put:2`, `stderr_category clone_failed:4`): 52695067112, 52682184715, 52708257418 and 52720253543. That is 16 fail-opens in the window.
- **Root cause (collector gap):**
  - `scripts/memory_helpers.sh` (lines 1110 and 1234) emits `"clone_detail":"<auth|not_found|network|disk|shallow|other|unavailable|none>"`.
  - `scripts/collect_workflow_logs.py::_ai_memory_telemetry_payload` (around lines 3953–4002) copies only `stderr_category`, and the rollup (lines 4099–4104 and 4139–4145) has no `clone_detail` map. The field PR 12534 added therefore never reaches analysis.
- **Exact change:**
  1. In `_ai_memory_telemetry_payload`, keep `clone_detail` when it matches `AI_MEMORY_TELEMETRY_TOKEN_RE`.
  2. Add `fail_open_clone_details` to the rollup through `_ai_memory_bump_capped`.
  3. Append it to `AI_MEMORY_SUMMARY_MAP_KEYS` so `scripts/analyze_workflow_logs.py` passes it through.
- **Expected impact:** separates auth, network and not-found causes behind the 16 fail-opens, which decides whether a credential or network fix is needed.
- **Rollback:** additive, and the key is omitted when empty, the same pattern as `fail_open_stderr_categories`.

Finding check: recurring — the prior verdict "R2 (force-tick `clone_detail`) | applied … PR 12534" (report line 2622) covered only the shell side. This window still shows 16 `clone_failed` fail-opens, and the collector drops the field on this ref. (Whether these consumer runs already ran PR 12534's shell code is unverifiable without the logs.)

**3. Turn on the wedged-run reaper for the two 559-hour zombie review runs**
- **Evidence:**
  - Review sweep runs 52886874493 and 52890515881 both logged `AUTOFIX_SWEEP_STALE_QUEUED` and `ZOMBIE_RUN_IGNORED age_h=559` for internal-review.yml runs 47900176961 and 47900652161, queued 33,543–33,580 minutes.
  - Cancel-on-PR-close run 52886782107 logged `MERGE_TRAIN_RUNS_LISTING outcome=retry reason=listing_shifted … attempt=2/2`, then `outcome=ignored reason=stale_unattributed_run ids=47900176961,47900652161`.
- **Root cause:** the stale guard works, since dispatch is no longer suppressed. But `scripts/review_autofix_sweep_reaper.sh:59` defaults `ZOMBIE_RUN_REAPER_ENABLED` to `false` (dry-run), so the runs are never cancelled. That they cause the listing retry is an inference.
- **Exact change:** set the repository variable `ZOMBIE_RUN_REAPER_ENABLED=true` on coding-workflows. The reaper is bounded by `REVIEW_AUTOFIX_SWEEP_REAPER_MAX_PER_SWEEP` (default 10) and only targets runs older than `ZOMBIE_RUN_MAX_QUEUED_HOURS`. It tries cancel first, then force-cancel on HTTP 409.
- **Expected impact:** removes two permanent warnings from every sweep and two stale entries from every merge-train listing. Small reliability gain.
- **Rollback:** unset the variable.

Finding check: recurring — the prior verdicts were already-implemented ("wedged-run guard and opt-in reaper", report lines 2528, 2590 and 2607), but both runs are still queued in this window, 23 days on.

**Other window signals (no action):**
- The CI [pr:12612] failure in run 52756629008 at "Judge Semble prefetch contract test" was a PR-branch failure. Later CI [pr:12612] [delta] runs passed (52782730325) and the review of PR 12612 succeeded, so it is not systemic.
- The 40 `SEMBLE_FALLBACK` events all have `reason=contract-test`, from 10 CI runs × 4. They are healthy test noise, not a broken rollout.
- The single runtime fallback (`lazy-bootstrap-failed`, `reviewer-context`, run 52734895072) is rare fail-open behaviour.
- `SERENA_FALLBACK` and `SERENA_PROBE` lines: none.
- Reviewer `memory_limit` fired once (z-ai/glm-5.3-flash, run 52695061078). It is already attributed by PR 11945.

## AI Memory Health

- **Retrieve:** 2 operations in the window.
  - Run 52734895072 (coding-workflows review): `records_selected>0`, 1,399 estimated tokens, `keyword_method=llm`, `retrieve_duration_ms_max=34017`, `select_duration_ms=2870`.
  - Run 52695061078 (tele-funtoken review): **0 records**, 210 tokens, `llm`, 19,290 ms total, 2,309 ms select.
  - Hit rate is 50% (1/2), with an average of 805 estimated tokens. The token budget is not visible in the telemetry, so a budget comparison is not possible.
  - Keyword method: llm 2, plain 0, none 0.
  - Branch-read time, inferred as `duration_ms - select_duration_ms`, was about 31s and about 17s. That is on the review critical path, but there are only two samples. The read-clone timeout (PR 12518) already bounds it.
- **Fail-open:** 16 events, all `force-tick-get` / `force-tick-put` with `clone_failed`, across the 4 tele-funtoken validate runs listed in Reliability 2. No `enabled:false` and no `unavailable` events.
- **Push retries:** `push_retries_max=1`, with `non_fast_forward` reasons of 1, 1, 2 and 0 across those runs. This is mild contention. "Memory push batching and contention" was decided earlier (report line 2645).
- **Gaps:** all other families show no AI-memory telemetry in sampled rows. Several log summaries note the middle of the log was truncated (for example clarify run 52890246494, with about 440k characters cut), so whether those runs emitted telemetry can't be confirmed.
- **Recommendation:** see Reliability 2.

Finding check: recurring — see Reliability 2 (prior applied PR 12534; this window has 16 unclassified fail-opens).

## GH API Call Audit

| Repo / run | Workflow / job | calls_in_job | Top steps | Remaining |
|---|---|---|---|---|
| coding-workflows 52887599864 | orchestrate_poll / poll | 126 (10 paginated, 35 pages) | process_tracking:85, merge_train_release:23 | 2,384 |
| coding-workflows 52889197803 | orchestrate_poll / poll | 83 | process_tracking:41, merge_train_release:22 | **1,385** (< `POLL_OPTIONAL_PAT_FLOOR` 1,500) |
| coding-workflows 52886874493 / 52890515881 | review sweep | 33 / 33 (13 paginated) | sweep_enumerate:18 | 3,388 → **1,106** |
| coding-workflows 52888313858 | runner_env_gap_check | 116 api_calls (7 repos, 27 jobs) | "Scan do-runner job logs" | n/a |
| tele-funtoken 52888771755 / 52886970986 | orchestrate_poll | 57 / 55 | process_tracking:40 / 38 | 4,976 / 4,841 |
| 5 quiet consumers (e.g. binance 52887026190, fbc 52886992025) | orchestrate_poll | 42–48 | standalone_stall_recovery:16–17, unblock_scan:7–10 | 4,745–4,999 |

No HTTP 429 or secondary rate limit appeared in any visible summary. The coding-workflows PAT dropped about 2,280 calls between 02:31 and 03:00, which points to many concurrent jobs sharing one PAT (inference).

**1. Attribute `process_tracking` calls to individual tracking issues**
- **Evidence:** the rows above. `process_tracking` is the step id `.github/workflows/orchestrate_poll.yml:2143` ("Process each tracking issue"). The gh shim's `step=` field (`scripts/gh_helpers.sh` around lines 1166–1198) cannot attribute calls more finely than that step, so 41–85 calls per tick have no owner.
- **Root cause:** no attribution of calls below the step level, so it is unclear which tracking issue or phase drives the volume, or where to batch per §14.
- **Exact change:** in `scripts/orchestrate_poll_process.sh`, around each tracking-issue iteration, count new lines in `${GH_CALL_COUNTER_LOG}` before and after. This makes no API calls. Emit `POLL_TRACKING_GH_CALLS issue=<n> calls=<delta> status=<state.status>`. A new log prefix needs an `agents.d/` fragment (§25).
- **Estimated reduction:** none directly. It enables targeted batching of the largest consumer of the shared PAT, which fell below the optional-work floor in run 52889197803.
- **Risk:** low and log-only.

Finding check: unverified — `scripts/orchestrate_poll_process.sh` is not present in this read-only checkout, so whether per-issue attribution already exists cannot be confirmed. The prior "GH API audit poller note on `process_tracking`" was rejected only because that doc proposed no change (report line 2628).

## Prompt Cache & Memory System

- **Coverage:** the combined `cache_hit_rate` field is null. The usage-available hit rate is **0.878**, with coverage 0.875. The Claude cache hit rate is 0.874 (30.31M cache read vs 4.37M write). OpenRouter read 19.98M and wrote 1.79M; 1 of 8 OpenRouter calls had no usage data.
- **Per repo:** coding-workflows 0.922 (coverage 1.0). tele-funtoken 0.665 usage-available, Claude 0.676, coverage 0.75.
- **Fragmentation hotspot:** run 52695061078 (tele-funtoken "AI Review", 6 Claude calls, 18 turns) at a 0.472 Claude hit rate, with cache writes exceeding cache reads. Plan run 52889582853 was at 0.939 and clarify runs ranged 0.737–0.913.
- **Context pressure:** `context_budget_warn_count=0`. Prompt growth is not eroding cache value in this window.
- **Memory retrieval:** see AI Memory Health. A 50% hit rate on two samples.
- **No new recommendation:** prompt-cache layout and instrumentation was decided earlier (report lines 874 and 2287), and this window brings no new evidence against the recorded reason.

## Orchestrator Health

- **Promote cycle:** frozen about 23.6h for tracking issue 12588 (`age_secs=84841`, under `PROMOTE_CYCLE_FREEZE_MAX_SECS` 259200 as logged). Fix: see Reliability 1.
  - Meanwhile `promote_main_to_stable` run 52888412195 fast-forwarded `stable` to v1.52.0, and forward-merge run 52889423480 verified propagation.
  - Project 12588's PR 12619 is ready: `MERGE_CONTROLLER pr=12619 … mode=shadow decision=merge reason=ready final_ci=passed` (run 52886782107). Shadow mode means no merge happens automatically.

  Finding check: new — see Reliability 1.

- **Tele-funtoken issue 7295: plan auto-approval skipped.** Run 52889582853 logged `PLAN_AUTO_APPROVAL outcome=skip reason=credentials_unset missing=AI_PIPELINE_APPROVAL_SECRET`, while `AI_PIPELINE_APPROVER_LOGIN` was set. The job waited about 84s for a runner and then did nothing, so the plan waits for a human.
  - **Smallest safe mitigation:** add the `AI_PIPELINE_APPROVAL_SECRET` secret in tele-funtoken. This is consumer configuration; the template (`workflow-templates/ai-plan.yml`, lines 168–183) already names the missing secret as a `::warning::`.
  - **Indicator to track:** count of `PLAN_AUTO_APPROVAL outcome=skip reason=credentials_unset` per consumer per week.

  Finding check: new — no prior verdict on `PLAN_AUTO_APPROVAL` in the processing report.

- **Fan-out noise:** `orchestrate_clarify_respond` had 97 runs, 96 of them in "other" (skipped). Similar skipped bursts came from clarify, plan and implement for issues 12639, 12640 and 7295. "Skipped-run fan-out / comment router" was decided earlier, so this is dropped.
- **Indicators to track:**
  - `PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=` distribution
  - follower crash-scan cache hit vs miss
  - `GH_CORE_BUDGET_READ remaining` versus 1,500
  - `AUTOFIX_SWEEP_STALE_QUEUED` count per sweep
  - `PLAN_AUTO_APPROVAL outcome=skip`

## Pipeline Flow Bottlenecks

| Stage | Dominant cost | Evidence |
|---|---|---|
| Queueing (hosted) | Runners busy, per "All GitHub-hosted runners … are busy" | Follower 52889499342 waited about 5m37s (of 364s); sweep 52890515881 about 70s; plan sign job 52889582853 about 84s; clarify 52890246494 about 25s; CI quick 52886406001 about 81s |
| Queueing (do-runner) | Scheduled cancel-on-PR-close fired in five consumers within about 3 minutes, each waiting 93–107s | 52886558951, 52886666019, 52886735419, 52886410793, 52886749408 (all idle: `examined=0`) |
| Compute: CI | 886,006 slot-seconds over 25 sampled runs (about 9.8 runner-hours per run, 95.8% of sampled slot time); slowest shards 1,096–1,297s; "Orchestrate poll process unit tests" 1,057–1,680s | 52770068584, 52736667301, 52756629008 |
| Compute: review | Pre-push gate 2,294s | 52734895072 (Speed 1) |
| Compute: validate | Harness 4,169–4,265s, about 97% of total; deadline used 24–31% | 52695067112, 52682184715, 52708257418 |
| Retry | Negligible: `retries=0` on every row; one merge-train listing retry | 52886782107 |
| Merge / conflict | Merge controller in `shadow` mode; frozen promote candidate | Orchestrator Health |

Ordered by end-to-end impact:
1. The promote freeze diagnostic (Reliability 1): it gates delivery of every merged fix to internal runs.
2. Pre-push gate timing (Speed 1).
3. The consumer Solana fail-fast (Speed 2).

CI queueing and re-sharding are dropped as previously decided. The recorded reason was "shard imbalance unverified", and per-run slowest-step data does not answer it.

Finding check: new — the ordering restates Reliability 1, Speed 1 and Speed 2, each checked above.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Data:** truncated (1,000 runs). 1 failure (0.1%), 45 cancelled, p50 17s, p95 2,247s, $21.68 Claude spend.
- **Bottlenecks:** CI slot time and queueing; review pre-push gate; promote freeze.
- **Failure modes:** PR-branch contract test failure (52756629008); zombie queued runs.
- **Prioritized actions:**
  1. Add `detail=` to the follower's `state_unavailable` skip (Reliability 1).
     Finding check: new — no prior verdict; the skip lines at 716 and 874 still have no sub-reason.
  2. Add `elapsed_secs` to the pre-push gate's final line (Speed 1).
     Finding check: new — line 1688 has no timing on this ref.
  3. Set `ZOMBIE_RUN_REAPER_ENABLED=true` (Reliability 3).
     Finding check: recurring — prior already-implemented (report line 2607); runs 47900176961 and 47900652161 are still queued.

### shubhodeep1/tele-funtoken-msg-scoring
- **Data:** 795 runs, 1 failure, 6 cancelled, p95 1,260s, $15.23.
- **Bottlenecks:** validate harness (about 70 minutes per run); review prompt-cache hit 0.47 (run 52695061078).
- **Failure modes:** consumer lint repo tests (dropped as previously decided); 16 force-tick fail-opens.
- **Prioritized actions:**
  1. Collector `fail_open_clone_details` (Reliability 2).
     Finding check: recurring — PR 12534 applied the shell side only; 16 `clone_failed` events this window.
  2. Add the `AI_PIPELINE_APPROVAL_SECRET` secret so plan auto-approval runs (Orchestrator Health).
     Finding check: new — no prior verdict; run 52889582853 skipped approval.
  3. No third action qualifies.

### shubhodeep1/fun-token-multi-chain
- **Data:** 429 runs, 5 failures (1.17%): 3 Solana OFT CI, 2 dependency audit gate.
- **Prioritized actions:**
  1. Move the Solana config tests ahead of `anchor build -v` (Speed 2).
     Finding check: new — no prior verdict on Solana OFT CI.
  2. No other action qualifies; the dependency audit gate was decided earlier.

### shubhodeep1/binance-blessings
- **Data:** 426 runs, 0 failures, p95 414.5s.
- **Observations:** poller's top step is `standalone_stall_recovery` (17 calls, run 52887026190); 102s do-runner wait on an idle cancel job (52886749408).
- **Prioritized actions:** none qualify this window.

### shubhodeep1/bitsafe.io
- **Data:** 139 runs, 0 failures, p95 229s.
- **Observations:** poller makes 42 calls with headroom of 4,745–4,848 remaining; 93s do-runner wait (52886558951).
- **Prioritized actions:** none qualify.

### shubhodeep1/fbc_shutdown
- **Data:** 139 runs, 0 failures, p95 256s.
- **Observations:** 96s do-runner wait (52886410793).
- **Prioritized actions:** none qualify.

### shubhodeep1/mongo-explorer
- **Data:** 138 runs, 0 failures, p95 268s.
- **Observations:** poller makes 21–43 calls; 102s do-runner wait (52886735419).
- **Prioritized actions:** none qualify.

### shubhodeep1/multi-user-ai-agent
- **Data:** 139 runs, 0 failures, p95 249s.
- **Observations:** 107s do-runner wait (52886666019).
- **Prioritized actions:** none qualify.

## Metrics Appendix

**Runs and outcomes**

| Scope | Runs | Success | Failure | Cancelled | Other | Failure rate | p50 | p95 |
|---|---|---|---|---|---|---|---|---|
| All | 3,205 | 2,038 | 7 | 53 | 1,107 | 0.22% | 35s | 899s |
| coding-workflows | 1,000 (truncated) | 552 | 1 | 45 | 402 | 0.1% | 17s | 2,246.6s |
| tele-funtoken-msg-scoring | 795 | 414 | 1 | 6 | 374 | 0.13% | 12s | 1,260.4s |
| fun-token-multi-chain | 429 | 272 | 5 | 1 | 151 | 1.17% | 84s | 533.8s |
| binance-blessings | 426 | 245 | 0 | 1 | 180 | 0% | 18s | 414.5s |
| bitsafe.io / fbc_shutdown / multi-user-ai-agent / mongo-explorer | 139 / 139 / 139 / 138 | all | 0 | 0 | 0 | 0% | 140–165s | 229–268s |

**Selected families**

| Family | Runs | Failures | p50 | p95 |
|---|---|---|---|---|
| ci | 107 | 4 | 524s | 4,965s |
| review_autofix | 365 | 0 | 66s | 2,681s |
| orchestrate_poll | 759 | 0 | 196s | 643s |
| validate | 10 | 0 | 704s | 4,584s |
| lint_exception_handling | 32 | 1 | 661s | 2,842s |
| security_dependency_audit | 8 | 2 (25%) | 263s | 574s |

**Tokens and cost**

| Metric | Value |
|---|---|
| Claude calls / turns | 20 / 179 |
| Claude input / output | 278 / 132,851 |
| Claude cache read / write | 30,310,224 / 4,370,011 |
| Claude cost | $36.91 (review $32.74, plan $1.98, clarify $1.86, security audit $0.33) |
| OpenRouter calls (usage available) | 8 (7) |
| OpenRouter prompt / completion / total | 979,997 / 75,087 / 22,821,888 |
| OpenRouter cache read / write | 19,979,271 / 1,787,533 |
| Codex | 0 calls |

**Review telemetry**

| Metric | Value |
|---|---|
| cache_hit_rate | null (usage-available 0.878, coverage 0.875); coding-workflows 0.922; tele-funtoken null (usage-available 0.665) |
| wall_clock_p50_ms / p99_ms | 35,000 / 6,605,130 (n=124) |
| break_glass_count | 0 |
| context_budget_warn_count | 0 |

**Runner slots (sampled):** ci 886,006s over 25 runs; validate 13,561s over 3; lint_exception_handling 11,101s over 6; orchestrate_poll 8,613s over 37; review_autofix 4,451s over 2. Runner wait p50/p95: ci 3,159s / 3,774s (likely summed across about 46 jobs per run, an inference); review p95 866s.

**MCP**

| System | Queries | Bytes | Sources / static dup | Bootstraps (failed / unused) | Bootstrap ms | Fallbacks (contract-test / runtime) |
|---|---|---|---|---|---|---|
| Semble | 1 | 34,531 | 11 / 0 | 2 (1 / 1) | 85,937 | 41 (40 / 1, `lazy-bootstrap-failed` on `reviewer-context`) |
| Serena | 0 | 0 response bytes | n/a | n/a | n/a | 0; no per-tool data |

| Per-target MCP availability | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| serena (all targets) | 0 | 0 | 0 |

Other MCP servers observed: none.

**GH API:** see the GH API Call Audit table. No 429s seen. Minimum PAT remaining was 1,106 (sweep 52890515881).

**Findings check**

| Status | Count |
|---|---|
| new | 4 |
| recurring | 2 |
| reopened | 0 |
| unverified | 1 |
| dropped: already fixed on this ref | 3 (Semble contract-test/runtime split; parallel `orchestrate-poll` CI job; reviewer `memory_limit` attribution, PR 11945) |
| dropped: previously decided | 8 (CI queue and re-sharding; Semble bootstrap/index cache; poller `SEMBLE_AVAILABLE=false`; prompt-cache layout; fun-token dependency audit gate; consumer lint repo-tests step; skipped-run fan-out; promote-candidate unfreeze) |

The 4 new items are Reliability 1, Speed 1, Speed 2 and the tele-funtoken approval secret. The 2 recurring items are Reliability 2 and Reliability 3. The 1 unverified item is GH API 1.

**Data gaps**
- The run-logs directory was not mounted, so no raw step log was read; evidence is limited to `log_summary` rows and metric fields.
- coding-workflows is truncated.
- `scripts/orchestrate_poll_process.sh` is missing from the checkout.
- Reviewer-findings lines appear in only 2 of 365 review runs.
- Success runs are sampled at 7%.
- The processing report was readable.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 2 of 365 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 2 | 4 | 0 | 0 | 0 |
| `anthropic/claude-sonnet-5.5` | 2 | 5 | 1 | 1 | 0 |
| `openai/gpt-6-luna` | 2 | 3 | 0 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 1 | 3 | 0 | 0 | 0 |
