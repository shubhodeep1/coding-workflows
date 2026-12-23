<!-- workflow-log-analysis: window_start=2026-12-23T13:28:51Z window_end=2026-12-23T15:24:02Z run=51366896301 -->
## Executive Summary

- **Data gaps.** No repository is listed under `repositories_failed` or `repositories_truncated`. The full run-logs directory (`/home/runner/work/_temp/workflow-log-output`) was **not mounted**, so every claim below comes from `analysis_context.json` failure rows, cost telemetry and `log_summary` text. Most `log_summary` entries for poller, clarify and orchestrate runs had 350k–512k characters cut from the middle. `insufficient_data` is false. Run coverage: 854 runs across 8 repos; 293 success, 7 failure, 19 cancelled, 535 skipped/other.
- **One plan audit was 34% of the window's Claude spend, and nothing says how many plans it covered.** `plan_autopilot` in coding-workflows run 51357885481 cost **$40.53** over 502 turns and 3,241 s. The window's Claude total was $118.78. The audit is bounded only by a 75-minute timeout (`AUDIT_TIMEOUT_SECONDS`) and prints no size line. Fix: add a one-line audit size record. Impact: lets the team target about $1.23 per plan across 33 plans. Confidence: high on the cost, medium on how large the follow-up saving would be.
- **The conflict resolver spent $7.73 and 30 minutes, then a provenance gate it cannot name rejected the result.** Run 51358098736 (tele-funtoken, PR 6804) ended with `exit_class=provenance attempts=1 integration_sync=true rc=1`. Three different exit sites in `scripts/review_conflict_resolve.sh` share that class. Fix: add a `prov_reason=` token to `RESOLVER_TERMINAL`. Confidence: high.
- **AI-memory writes fail open 29 times in 6 runs, and no reason is ever recorded.** The breakdown is `force-tick-get` 8, `force-tick-put` 12 and `write_lessons_learned` 9. The force-tick emitters and the three `write_lessons_learned` fallback branches all emit the same reason-less JSON, so the collector's `fail_open_stderr_categories` map stays empty. Fix: put a bounded `stderr_category` on each emitter. Confidence: high.
- **Scheduled review jobs queue behind a saturated runner pool.** The `provider-outage-resume` and `security-hold-sweep` jobs did 1–2 s of work but waited 30–231 s for a runner. Examples: 51367382768 waited 231 s of a 250 s run, 51367688579 about 100 s, 51366999588 about 92 s. Fix: fold the two jobs into one (same as the pending 12-23 S2). Impact: one fewer runner slot per tick in each of 6 consumers. Confidence: medium.
- **The TG Group Pool workflow still fails on every run, and the promote follower is frozen.** tele-funtoken runs 51354338468 and 51366884362 failed at "Verify trusted Telegram group pool support". Follower run 51366933677 logged `PROMOTE_CANDIDATE_FOLLOW outcome=frozen`. The fix is on main but has not reached stable. Confidence: medium.

## Speed Optimizations

**1. Fold `provider-outage-resume` into the `security-hold-sweep` job in the consumer `ai-review.yml` template.** This mostly reduces runner contention (§26). On its own job it is a micro-optimization, but it frees slots on the critical path for CI and implement.
- **Evidence (log summaries):**

  | Run | Repo | Job | Queue wait / total | Actual work |
  |---|---|---|---|---|
  | 51367382768 | binance-blessings | provider-outage-resume | 231 s / 250 s | ~1.3 s sweep |
  | 51367688579 | fbc_shutdown | provider-outage-resume | ~100 s / 128 s | — |
  | 51366999588 | tele-funtoken | provider-outage-resume | ~92 s / 179 s | ~1 s |
  | 51367069098 | fun-token-multi-chain | provider-outage-resume | ~58 s / 76 s | 0.7 s |
  | 51367668278 | multi-user-ai-agent | provider-outage-resume | ~30 s / 48 s | ~2 s |
  | 51367386215 | mongo-explorer | security-hold-sweep | ~31 s / 91 s | ~1 s |
  | 51367760093 | bitsafe.io | security-hold-sweep | — | ~1.1 s |

  Every one of these runs printed "All GitHub-hosted runners with label [ubuntu-26.04] are busy". All seven sweeps ended idle (`PROVIDER_OUTAGE op=sweep outcome=idle`, `SECURITY_HOLD_SWEEP outcome=complete dispatched=0`).
- **Root cause:** two separate jobs (`workflow-templates/ai-review.yml:97` `security-hold-sweep:` and `:142` `provider-outage-resume:`) each take a runner slot per scheduled tick to run a script of a second or two.
- **Exact change:** as proposed in `analysis/workflow-optimization-2026-12-23.md` S2. Move the outage probe in as the first step of the sweep job, and gate the sweep steps with a step-level `if:` on the probe's `paused` output. A probe failure must leave `paused` empty so the sweep still runs (fail-open).
- **Estimated savings:** one runner slot per tick in each of 6 consumers. Inference: on a saturated pool this cuts tens of seconds from the queue wait of every other job, CI included.
- **Risk:** medium-low. The template reaches consumers through update-workflows, and test contracts pin the job id, so keep `security-hold-sweep` as the surviving id.
- Finding check: new — the processing report has no verdict yet on 12-23 S2 (its last processed doc is 12-22). Both jobs are still separate on this ref (`workflow-templates/ai-review.yml:97,142`).

## Cost Optimizations

**1. Add a PLAN_AUDIT size line so the $40.53 audit can be priced per plan.**
- **Evidence:** coding-workflows run 51357885481 (`Internal: AI Orchestrate Poller`, `engine_attempts.claude.PLAN_AUDIT:success:result_success=1`):

  | Metric | Value |
  |---|---|
  | `claude_cost_usd` | 40.525 |
  | `claude_num_turns` | 502 |
  | `claude_cache_read_tokens` | 134,202,384 |
  | `claude_output_tokens` | 294,558 |
  | `claude_duration_ms` | 3,240,802 |

  That is 34.1% of the window's $118.78 Claude spend, from one call. `docs/plans/` has 33 plans on this ref, so roughly $1.23 and 15 turns per plan (inference: it assumes the audit read every plan, which `finish_audit` → `missing_plans` enforces).
- **Root cause:** `scripts/plan_autopilot.py` audits every plan in one session. The only bound is `AUDIT_TIMEOUT_SECONDS = 75 * 60` (line 129). The success path of `finish_audit` (lines 1216–1219) prints nothing about how many plans were classified, archived or edited, so a cost per plan cannot be computed or tracked across runs.
- **Exact change:** in the success branch of `finish_audit`, print one line before `save_state`:
  ```python
  print(f"PLAN_AUTOPILOT_AUDIT_SIZE plans={len(plans or [])} classified={len(result.get('classification') or [])} archived={len(result.get('archived') or [])}")
  ```
  Use a new prefix instead of a new `PLAN_AUTOPILOT outcome=` value, so existing outcome parsers are untouched. Register the prefix in an `agents.d/` fragment (§25).
- **Estimated savings:** none directly. Once the cost per plan is visible, an incremental audit that only re-audits plans changed since the last marker could plausibly remove most of this $40 per audit (inference; the change rate per plan is unknown).
- **Quality risk:** none; the change is log-only.
- Finding check: new — the processing report has no verdict mentioning plan audit or plan_autopilot. `scripts/plan_autopilot.py` has no size or turn line on this ref.

**Semble, Serena and other cost signals (assessment, no new recommendation):**
- **Semble:** 10 `SEMBLE_QUERY` calls logged 298,374 bytes from 44 sources, with `static_dup_bytes_total=0`. Duplicate context is not inflating prompts. Bootstraps averaged ~55 s (387,131 ms over 7). In tele-funtoken they averaged ~79 s (315,177 ms over 4), and one bootstrap in failed resolver run 51358098736 took 72 s for one 22,080-byte query. The only bootstrap-time fix, an index cache, was rejected earlier (dropped as previously decided).
- **Serena:** no queries, fallbacks or probes. It is neither replacing nor adding work.
- **Context budget:** no `BREAK_GLASS` or `CONTEXT_BUDGET_WARN` lines in any run.
- **Clarify cache cost:** clarify runs 51366685524 and 51366582416 each had a 0.25 cache hit rate, about 106k cache-write tokens, and cost ~$0.87 for 2 turns. This is dropped as previously decided (report line 2290); see Prompt Cache.

## Reliability Improvements

**1. Add `prov_reason=` to `RESOLVER_TERMINAL`.** This is the top item by rerun and cost impact.
- **Evidence:** tele-funtoken run 51358098736 (`AI Review [pr:6804]`) failed at `review / codex-agent` → "Run Codex resolver, validate, stage, commit" (1,785 s step). `resolver_terminal` was `exit_class=provenance attempts=1 rc=1 integration_sync=true markers=0 fp_violations=0`. `root_failure_class=conflict_resolver_failed`. The Claude `CONFLICT_RESOLVER` call itself succeeded: $7.73, 98 turns.
- **Root cause (category: diagnostic gap):** three exits set `RESOLVER_TERMINAL_EXIT_CLASS="provenance"`:
  - `scripts/review_conflict_resolve.sh:4315`: combined-gate `prepush_unverified`, which is retryable.
  - `:4329`: `combined_${_cg_reason}`, which parks the PR.
  - `:6113`: foreign hunks after the retry budget runs out.

  The printf at line 577 has no field telling them apart. Inference: with `attempts=1`, `RESOLVER_PROVENANCE_RETRY_MAX=1` and `INTEGRATION_SYNC_RESOLVER_MAX_ATTEMPTS=3` (line 626), the `:6113` path cannot fire, so this was one of the two combined-gate exits. One is transient and one parks the PR, and they need different follow-ups.
- **Exact fix:**
  - Add `RESOLVER_TERMINAL_PROV_REASON="none"` next to line 452.
  - Set it at each exit: `combined_prepush_unverified` at 4315, `combined_${_cg_reason}` (sanitised to `[a-z_]{1,48}`) at 4329, and `foreign_hunks` at 6113.
  - Append ` prov_reason=%s` after `base=%s` on line 577.
  - In `scripts/collect_workflow_logs.py`, add `"prov_reason"` to `RESOLVER_TERMINAL_TAIL_KEYS` (line 198) with a token allowlist in `_resolver_terminal_tail_value_ok`.
- **Expected impact:** every provenance exit becomes classifiable. That separates ~$7–8 resolver runs worth retrying from ones that should park immediately.
- **Rollback / fail-open:** the field is additive and goes at the end of the line. Older collectors ignore unknown tail keys, and `exit_class` is unchanged.
- Finding check: new — the 12-21 R2 row (applied, PR 11698) added only `head=`/`base=`; no verdict covers a provenance sub-reason. The emitter at line 577 has no such field on this ref.

**2. Give every AI-memory fail-open a bounded `stderr_category`, covering the force-tick paths and the `write_lessons_learned` fallbacks.**
- **Evidence:** 29 fail-open events in 6 runs:

  | Run | Repo / family | Fail-open ops |
  |---|---|---|
  | 51358098736 | tele-funtoken review | force-tick-get 4, force-tick-put 4 |
  | 51345928422 | tele-funtoken validate | force-tick-get 2, force-tick-put 2 |
  | 51359114622 | binance-blessings implement | force-tick-get 2, force-tick-put 2 |
  | 51350523793 | tele-funtoken poller | force-tick-put 2 |
  | 51358956724 | tele-funtoken poller | force-tick-put 2, write_lessons_learned 3 |
  | 51347638693 | coding-workflows CI (cancelled) | write_lessons_learned 6 |

  Inference: the CI rows are probably test fixtures from the review-script tests.
- **Root cause:**
  - The force-tick emitters in `scripts/memory_helpers.sh` (lines 858, 873, 888, 913, 969, 984, 991, 1004, 1023 and on) all print `{"op":"force-tick-…","ok":false,"fail_open":true,"source":"shell"}` with no stage.
  - The `write_lessons_learned` fallbacks capture the Python stderr and then throw it away. Examples: `scripts/review_consolidate.sh:260-262`, `scripts/review_apply_fixes.sh:534` and `scripts/review_rb_judge.sh:730`.
  - The collector already reads `stderr_category` (`collect_workflow_logs.py:2923`), but nothing sends it.
- **Exact fix:**
  - Force-tick: add a literal `"stderr_category":"<stage>"` per site, from `unknown_arg|remote_url|ensure_branch|clone|decode|stage|push`.
  - `write_lessons_learned`: derive the category from the last exception class name in the captured output, lower-cased, kept to `[a-z_]{1,32}`, defaulting to `python_failed`. Pass it in the same JSON.
  - This extends the pending 12-23 R1 to the three review emitters.
- **Expected impact:** the next window names the failing stage, so the fix can target an apparently always-on force-tick fault.
- **Rollback / fail-open:** behaviour is unchanged; only a JSON field is added and the return code stays 0.
- Finding check: new — 12-23 R1 (force-tick only) has no verdict yet. The 12-14 M1 row (applied, PR 11619) added the collector map, but on this ref no emitter in `scripts/memory_helpers.sh` or in the three review scripts sets `stderr_category`.

**3. TG Group Pool support verification fails 2 of 2 runs.**
- **Evidence:** tele-funtoken run 51354338468 (13 s) and run 51366884362 (12 s) both failed at `model / analyze` → "Verify trusted Telegram group pool support" (0–1 s step). `tg_group_pool` failure rate is 1.0.
- **Root cause (category: release latency):** the stable-tag peel fix (#11620) and the reason tokens are on main (`.github/workflows/tg_group_pool.yml:192-206` emit `TG_GROUP_POOL_SUPPORT_VERIFY outcome=fail reason=sha_format|head_mismatch|script_missing`). The consumer runs from stable, and the promote follower is frozen (see Orchestrator Health).
- **Exact fix:** no new code. Read the `TG_GROUP_POOL_SUPPORT_VERIFY` reason in 51366884362. If it says `head_mismatch`, the fix is waiting on the stable release, and unfreezing the promote cycle is the remedy.
- **Expected impact:** about 2 failed runs per 2-hour window removed, plus the heal and triage runs they trigger.
- **Rollback:** nothing to roll back.
- Finding check: recurring — "tg stable-tag peel #11620" is recorded already-implemented (report line 2464), and the 12-21 R1 / 12-22 R3 reason tokens are applied (lines 2457, 2476), yet this window still shows 2 of 2 failures.

**4. Record Semble `cause=` in the collector so `binary-unavailable` fallbacks can be explained.**
- **Evidence:** binance-blessings implement run 51359114622 (`AI Implement [issue:1041]`) had `semble_runtime_fallbacks=6`, all `binary-unavailable`, with `semble_fallbacks_excluding_disabled=6`. That means the cause was not `disabled`. The run had no Semble queries and no bootstraps.
- **Root cause:** `scripts/semble_helpers.sh:368,379` emits `cause=eager_not_ready|prior_bootstrap_failed|unknown` (via `_semble_fallback_cause`, lines 223–253). However, `scripts/cost_audit.py:1080-1082` reads `cause` only to exclude `disabled`. The cause is never counted, so this run's six fallbacks are unexplained, although the 12-11 C2 gate is present at `implement_step_post_codex_syntax_repair.sh:516` and `implement_diagnose_post_codex_failure.sh:582`.
- **Exact fix:**
  - Add a bounded `semble_fallback_causes` map keyed `<reason>/<cause>`, built like `semble_fallback_reasons`.
  - Insert it next to `semble_fallback_reasons` in `RUN_COST_TELEMETRY_FIELDS`, before the order-pinned tail.
  - Merge it with `_merge_fallback_reason_map`, and pass it through in `scripts/analyze_workflow_logs.py`.
- **Expected impact:** shows whether these are eager-mode noise (needs a gate) or a failed bootstrap (a real outage).
- **Rollback / fail-open:** collector-only and additive.
- Finding check: recurring — 12-11 C2 is recorded applied (report line 2396, PR 11173), but this window still shows 6 runtime `binary-unavailable` fallbacks in one implement run.

**5. Attribute reviewer `memory_limit` and `timeout` failures to a model.**
- **Evidence:** tele-funtoken review run 51346442616 had `engine_attempts.reviewer={ok:3, memory_limit:1, timeout:1}` and `or_usage_unavailable_calls=1`. Inference: the timed-out reviewer is probably the call without usage data. `scripts/ci_cancelled_rerun.py:3060` already treats `failure_class=memory_limit` as an infra crash.
- **Root cause:** `REVIEWER_ATTEMPT_RESULT_LINE` (`collect_workflow_logs.py:306-313`) matches `model=` but captures only `failure_class`. The comment at line 298 says so.
- **Exact fix:**
  - Capture the model group.
  - Add an `engine_attempts.reviewer_by_model` map keyed `<model>:<failure_class>`, capped by `ENGINE_ATTEMPTS_MAX_KEYS`.
  - Pass it through the analyzer.
- **Expected impact:** shows whether one reviewer model (or its sandbox memory limit) is behind most reviewer losses.
- **Rollback:** collector-only.
- Finding check: new — 12-14 R2 (applied, PR 11479) built `engine_attempts` without models. No verdict covers attribution by model, and the regex on this ref captures only `failure_class`.

**6. Name the implement approval-comment failure mode.**
- **Evidence:** coding-workflows run 51346213521 (`Internal: AI Implement`) failed at `implement / implement` → "Fetch issue comments" after 33 s. Inference: that matches the full 5-attempt loop with sleeps of 2+4+6+8+10 s.
- **Root cause:** `.github/workflows/implement.yml:2636-2656` prints `::error::Unable to read issue comments` only when every read failed. Otherwise it prints a generic "Unable to fetch triggering approval comment". It never logs the approval comment id it looked for or how many comments it read, so "comment deleted or edited" cannot be told apart from "lag after the comment was posted".
- **Exact fix:** before `exit 1`, print `IMPLEMENT_APPROVAL_COMMENT outcome=read_failed|not_found approval_id=${APPROVAL_COMMENT_ID:-none} comments=$(jq length "${ISSUE_COMMENTS_FILE}" 2>/dev/null || echo 0) attempts=5`. This uses no new API call. Register the prefix in an `agents.d/` fragment (§25).
- **Expected impact:** makes this failure class actionable. It is 1 of 71 implement runs in this window.
- **Rollback:** log-only.
- Finding check: new — the processing report has no verdict on approval-comment logging, and the step on this ref has no such line.

## AI Memory Health

| Run | Family | Retrieve | Records selected | Est. tokens | Keyword method |
|---|---|---|---|---|---|
| 51344163288 | review_autofix | 1 | hit | 1,377 | llm |
| 51351828340 | review_autofix | 1 | hit | 1,400 | llm |
| 51359114622 | implement | 1 | hit | 349 | plain |
| 51355157939 | review_autofix | 1 | 0 | 296 | llm |
| 51346442616 | review_autofix | 1 | 0 | 296 | llm |
| 51358098736 | review_autofix | 1 | 0 | 323 | llm |

- **Retrieve hit rate:** 3 of 6 (50%). Average estimated tokens are 674. Hits average 1,042 tokens; misses about 305, which is likely just the empty-result envelope (inference). The budget value is not in the telemetry. Keyword method: `llm` 5, `plain` 1, `none` 0.
- **Fail-open:** 29 events across 6 runs. By op: `force-tick-put` 12, `write_lessons_learned` 9, `force-tick-get` 8. No events carry a reason; see Reliability #2.
- **Disabled / unavailable:** `enabled:false` 0; `unavailable` 0; `retrieve_unavailable` 0.
- **Push retries:** run 51344163288 reached `push_retries_max=5` with 6 `non_fast_forward` retries. Run 51358956724 reached 2 and run 51355157939 reached 1, all `non_fast_forward`. That is contention on the memory branch. It resolved within budget, so no action this window.
- Recommendation: Reliability #2 covers the actionable gap.
- Finding check: new — same evidence and emitters as Reliability #2.

## GH API Call Audit

- **No 429s.** No HTTP 429, secondary-rate-limit or `GH_API_RETRY outcome=gave_up` signals appear in any failure row or `log_summary`.
- **Already efficient:**
  - Merge train in fbc_shutdown 51368092530: `MERGE_TRAIN_RELEASE_SUMMARY examined=0 … file_list_fetches=0 active_listing_calls=0 elapsed_ms=872`.
  - Unblock judge in tele-funtoken 51365982004: `op=own_prs outcome=ok count=0 reason=reused`, a cached lookup.
  - Workflow integrity runs 51366540888, 51365944327 and 51366397205: one status POST each.

**1. AUTO_HEAL_RECONCILE re-reads parked items every tick and starves older sources.**
- **Evidence:** tele-funtoken run 51367398233 logged `AUTO_HEAL_RECONCILE outcome=summary listed=39 processed=20 … in_progress=20 skipped_budget=19 error=0`. Of the 20 in-progress items, 19 had `reason=human_review`. Each item took about 0.23–0.25 s (≥1 API read). Sources 6593 and 6589 down to 6285 were skipped for budget.
- **Root cause (inference):** with `AUTO_HEAL_RECONCILE_MAX_ITEMS=20`, items parked for human review are visited ahead of unvisited sources on every tick.
- **Change:** in the consumer reconcile script (`scripts/auto_heal_issue_dispatch.py`), visit sources that are unvisited or older than N ticks before items parked for human review, or rotate the start offset per tick.
- **Estimated impact:** about 19 fewer redundant reads per tick, and the 19 starved sources finally get processed. Rate-limit risk goes down.
- Finding check: unverified — `scripts/auto_heal_issue_dispatch.py` is not in this checkout, and the processing report has no verdict on it. The 12-23 doc raised the same item, also unverified.

## Prompt Cache & Memory System

- **OpenRouter:** `cache_hit_rate_usage_available=0.866` with coverage 0.941 (16 of 17 calls carried usage; the one without is in tele-funtoken 51346442616). Cache read 23,965,010 tokens, cache write 1,946,421. Top-level `cache_hit_rate` is null in the summary because coverage is below 1.0. The coding-workflows repo row shows 0.839 at coverage 1.0.
- **Claude:** `claude_cache_hit_rate=0.967` overall (224.9M read, 7.67M write). By family:

  | Family | Claude cache hit rate |
  |---|---|
  | orchestrate_poll | 0.993 |
  | implement | 0.981 |
  | review_autofix | 0.895 |
  | clarify | 0.705 |
  | orchestrate | 0.620 |

- **Fragmentation signal:** clarify runs 51366685524 (issue 11823) and 51366582416 (issue 11822) started 29 s apart. Each read the same 35,474-token prefix and wrote about 106k tokens that were never re-read, giving a 0.25 hit rate and $0.86–0.87 for 2 turns with 242–1,088 output tokens. Compare clarify 51366438186 at 0.869. Inference: the per-issue body sits ahead of the stable instructions, or the Claude pool picked different accounts (the collector does not capture the `CLAUDE_POOL run account=` field).
- **Context budget:** no `CONTEXT_BUDGET_WARN` lines, so prompt growth is not eroding cache value.
- **No new recommendation.** Prompt-cache instrumentation was rejected as measurement-only (report line 2290). This window shows the same pattern as 12-23 and no new defect class, so it counts as dropped (previously decided). Memory retrieval: see AI Memory Health.

## Orchestrator Health

**1. Promote follower frozen; stable not advancing.** This is the same proposal as 12-23 O1 (`freeze_state`).
- **Evidence:**
  - Follower run 51366933677: `PROMOTE_CANDIDATE_FOLLOW outcome=frozen protected=true` and `PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=cycle_not_found source=follower candidate=5bfa53ac…`. Its crash-scan cache restore missed (non-fatal).
  - Promote cycle run 51355818938 (`Promote main to stable [cycle-finish] [gate:51341789738]`) failed at `cycle` → "Run the promote cycle" (10 s step). `promote_main_to_stable` failure rate is 1 of 2.
  - Downstream, consumers still run v1.48.4 (`SCRIPT_REF 194b6045`), which keeps the TG pool fix off them (Reliability #3).
- **Root cause:** a frozen cycle whose freeze state is not logged. The follower's `outcome=frozen` line does not say whether the freeze is fresh, stale or unparsable.
- **Exact change:** per `analysis/workflow-optimization-2026-12-23.md` O1, put `freeze_state=fresh|lightweight|unparsable|future|skipped_<reason>` and `age_secs=` on the `outcome=frozen` line in `scripts/promote_candidate_follow.sh`.
- **Indicators to track:** count of `PROMOTE_CANDIDATE_FOLLOW outcome=frozen` lines per day; `PROMOTE_CYCLE_PENDING_FIXES count=` (applied in PR 11760).
- Finding check: new — 12-23 O1 has no verdict yet. Report line 2461 rejected only the benign 404 warning, not freeze-state logging.

**2. tele-funtoken poll ticks run longer than two cron intervals.**
- **Evidence:**
  - Active ticks: 51350523793 took 2,469 s, 51358956724 took 2,116 s, 51347474438 took 1,708 s, against `cron: '*/15 * * * *'` (`workflow-templates/ai-orchestrate-poll.yml:6`).
  - Six pending ticks were cancelled before their first step after waiting in the concurrency group: 51359923770 (920 s), 51363139931 (860 s), 51353821928 (855 s), 51356807644 (619 s), 51344472792 (565 s) and 51366250813 (59 s).
  - That coalescing is the intended `cancel-in-progress: false` behaviour (`.github/workflows/orchestrate_poll.yml:134-139`). Still, wave progression in this repo advances once every 30–40 minutes.
  - By contrast, coding-workflows poll run 51357885481 (2,865 s) is long because of the separate `plan_autopilot` job (`needs: poll`, line 3466), which does not hold the poll concurrency group.
- **Root cause:** unknown. The poll step's middle is truncated in every summary.
- **Exact change:** one `POLL_TICK_SUMMARY elapsed_ms= longest_phase= longest_ms=` line at the end of the poll step, rather than the per-phase timer set rejected before.
- Finding check: unverified — `scripts/orchestrate_poll_process.sh` is not in this checkout. Poller per-phase timing was rejected as "no defect / no consumer" (report lines 1433, 1641). This window's 6 superseded ticks are a concrete latency symptom that could answer that reason, but the code could not be checked.

- **Other indicators (healthy):**
  - The unblock judge held item 6726 correctly (`op=hold hold=placeholder_retired outcome=holding`, 51365982004). The Claude pool had 12 of 13 accounts selectable; TEAM6 was at `five_hour=0.98`.
  - No clarify loops visible.
  - The validate run 51345928422 succeeded in 3,395 s.

## Pipeline Flow Bottlenecks

| Stage | Signal | Overhead type |
|---|---|---|
| CI | runner wait p50 1,553 s, p95 2,235 s (3 runs); 115 jobs / 162,268 slot-s across 3 runs (~38 jobs, ~15 runner-hours per run); 51344743218 took 5,350 s | Queueing (dominant) |
| implement | runner wait 492 s (1 run); 51359114622 took 2,155 s with $20.88, 160 turns, 268k output tokens | Queueing plus compute |
| review/autofix | p50 221 s, p95 2,901 s; 5 Claude-logged runs cost $53.51; one resolver failure ($7.73) | Compute plus merge/conflict |
| validate | avg 2,030 s; 51345928422 took 3,395 s | Compute |
| plan / plan_autopilot | PLAN_AUDIT 3,241 s, $40.53 (separate job) | Compute |
| orchestrate_poll (tele) | 28–41 min ticks; 6 superseded pending runs | Compute plus coalescing |
| Scheduled housekeeping | 30–231 s waits for 1–2 s of work | Queueing |

**Fixes ordered by end-to-end impact:**
1. Free runner slots by folding the scheduled review jobs (Speed #1). This helps the CI and implement queue directly.
2. Diagnose the resolver failure class (Reliability #1); conflict retries are the costliest merge overhead.
3. Diagnose the poll tick duration (Orchestrator #2).
4. Size the plan audit (Cost #1).

**Not recommended:**
- CI re-sharding and queue-time separation were decided earlier (report lines 2460 and 2290).
- The skip-noise from issue-event workflows was also decided earlier (report line 2393, issue-comment router). In this window: `workflow_failure_heal` 115 of 115 runs skipped, `check_failure_triage` 91 of 91, clarify 84 of 95, implement 67 of 71, plan 64 of 72.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Volume:** 463 runs; 117 success, 3 failure, 10 cancelled, 333 skipped/other. p50 2 s, p95 774 s.
- **Top bottlenecks:** CI runner wait (p50 1,553 s); the PLAN_AUDIT job (3,241 s).
- **Failures:**
  - CI [pr:11791] 51348855600 failed at "Judge Semble prefetch contract test". This looks PR-specific; review run 51355244098 on PR 11791 later succeeded.
  - Implement 51346213521 failed at "Fetch issue comments".
  - Promote cycle 51355818938 failed.
- **Cost drivers:** Claude $69.13. PLAN_AUDIT $40.53; review runs 51351828340 ($14.49) and 51344163288 ($10.25). OpenRouter 6.40M tokens; OpenRouter `cache_hit_rate` 0.839.
- **Top 3 actions:**
  1. PLAN_AUDIT size line (Cost #1). Finding check: new — no plan-audit verdict; `scripts/plan_autopilot.py` has no size line.
  2. `freeze_state` on the follower's frozen line (Orchestrator #1). Finding check: new — 12-23 O1 has no verdict yet.
  3. Approval-comment failure line (Reliability #6). Finding check: new — no verdict; `implement.yml:2650-2656` has no such line.

### shubhodeep1/tele-funtoken-msg-scoring
- **Volume:** 225 runs; 74 success, 4 failure, 7 cancelled. p50 8 s, p95 1,138 s.
- **Top bottlenecks:** 28–41 min poll ticks with 6 superseded pending runs; review runs up to 3,203 s (51355157939).
- **Failures:**
  - Resolver provenance failure 51358098736 (PR 6804).
  - TG Group Pool 51354338468 and 51366884362.
  - Consumer-owned lint step "Run changed tests on main (#6970)" in 51356887555 (not in this repo).
- **Cost drivers:** Claude $28.77; OpenRouter 21.41M tokens (`cache_hit_rate_usage_available` 0.874).
- **Top 3 actions:**
  1. `prov_reason=` on `RESOLVER_TERMINAL` (Reliability #1). Finding check: new — no verdict; line 577 has no sub-reason.
  2. Force-tick / `write_lessons_learned` `stderr_category` (Reliability #2). Finding check: new — 12-23 R1 has no verdict; the emitters lack the field.
  3. Confirm the TG pool verify reason and unblock the stable release (Reliability #3). Finding check: recurring — report line 2464 says already-implemented, yet 2 of 2 runs still fail.

### shubhodeep1/binance-blessings
- **Volume:** 111 runs; 47 success, 0 failure, 2 cancelled. p50 10 s, p95 821 s.
- **Top bottleneck:** implement 51359114622 took 2,155 s. The provider-outage job waited 231 s (51367382768).
- **Top failure mode:** none in this window.
- **Cost drivers:** implement $20.88 (160 turns, cache hit 0.981).
- **Top 3 actions:**
  1. Semble `cause` map (Reliability #4). Finding check: recurring — 12-11 C2 is applied (line 2396), yet 6 runtime fallbacks remain.
  2. Fold the scheduled review jobs (Speed #1). Finding check: new — 12-23 S2 has no verdict yet; jobs remain at `ai-review.yml:97,142`.
  3. Force-tick `stderr_category` (Reliability #2). Finding check: new — same emitters, no verdict.

### shubhodeep1/bitsafe.io
- **Volume:** 11 runs, all success. p50 254 s, p95 546.5 s.
- **Bottlenecks:** poll run 51366519735 spent ~4 m 23 s of work. Semble is enabled but not installed (`SEMBLE_AVAILABLE=false`, decided earlier).
- **Failures / cost:** no failures, no AI cost.
- **Top action:** fold the scheduled review jobs (Speed #1; security-hold-sweep 51367760093). Finding check: new — 12-23 S2 has no verdict yet.

### shubhodeep1/fbc_shutdown
- **Volume:** 12 runs, all success. p50 152 s, p95 484 s.
- **Bottleneck:** provider-outage-resume waited ~100 s (51367688579).
- **Failures / cost:** no failures, no AI cost.
- **Top action:** Speed #1. Finding check: new — 12-23 S2 has no verdict yet.

### shubhodeep1/fun-token-multi-chain
- **Volume:** 10 runs, all success. p50 448 s, p95 783 s.
- **Bottleneck:** poll ticks of 422–1,012 s; provider-outage-resume waited 58 s (51367069098).
- **Failures / cost:** no failures, no AI cost.
- **Top action:** Speed #1. Finding check: new — 12-23 S2 has no verdict yet.

### shubhodeep1/mongo-explorer
- **Volume:** 11 runs, all success. p50 151 s, p95 494.5 s.
- **Bottleneck:** security-hold-sweep waited 31 s (51367386215).
- **Failures / cost:** no failures, no AI cost.
- **Top action:** Speed #1. Finding check: new — 12-23 S2 has no verdict yet.

### shubhodeep1/multi-user-ai-agent
- **Volume:** 11 runs, all success. p50 268 s, p95 613 s.
- **Bottleneck:** poll 51366723984 took 295 s; provider-outage-resume waited 30 s (51367668278).
- **Failures / cost:** no failures, no AI cost.
- **Top action:** Speed #1. Finding check: new — 12-23 S2 has no verdict yet.

## Metrics Appendix

**Data gaps:**
- The full-log directory was not mounted, so all evidence is from `analysis_context.json`. The success sample rate was 0.07.
- Many `log_summary` entries are truncated (350k–512k characters).
- `scripts/orchestrate_poll_process.sh` and the consumer `scripts/auto_heal_issue_dispatch.py` are absent from this checkout.
- The processing report was readable; its last processed doc is 12-22. The 12-23 doc is still pending.

**Runs and outcomes**

| Scope | Runs | Success | Failure | Cancelled | Skipped/other | Failure rate | p50 s | p95 s |
|---|---|---|---|---|---|---|---|---|
| All | 854 | 293 | 7 | 19 | 535 | 0.82% | 7 | 920 |
| coding-workflows | 463 | 117 | 3 | 10 | 333 | 0.65% | 2 | 774 |
| tele-funtoken | 225 | 74 | 4 | 7 | 140 | 1.78% | 8 | 1,138 |
| binance-blessings | 111 | 47 | 0 | 2 | 62 | 0% | 10 | 821 |
| bitsafe.io / fbc / fun-token / mongo / multi-user | 11 / 12 / 10 / 11 / 11 | all | 0 | 0 | 0 | 0% | 254 / 152 / 448 / 151 / 268 | 547 / 484 / 783 / 495 / 613 |

**Failures by family:**

| Family | Failures / runs |
|---|---|
| tg_group_pool | 2 / 2 |
| promote_main_to_stable | 1 / 2 |
| lint_exception_handling | 1 / 10 |
| ci | 1 / 20 |
| implement | 1 / 71 |
| review_autofix | 1 / 70 |

**Cost, tokens and review telemetry**

| Metric | Value |
|---|---|
| Claude calls / turns / cost | 54 / 1,113 / $118.78 |
| Claude input / output tokens | 1,946 / 870,253 |
| Claude cache read / write | 224,945,616 / 7,673,665 |
| `claude_cache_hit_rate` | 0.967 |
| OpenRouter calls (usage available / unavailable) | 17 (16 / 1) |
| OpenRouter prompt / completion / total | 1,768,127 / 130,908 / 27,810,466 |
| OpenRouter cache read / write | 23,965,010 / 1,946,421 |
| `cache_hit_rate` (summary) | null (coverage 0.941); usage-available 0.866 |
| Codex tokens | 0 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` | 8,000 / 3,807,490 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Claude cost by family | review_autofix $53.51; orchestrate_poll $40.53; implement $20.88; clarify $2.87; orchestrate $1.00 |

**Runner pressure (`runner_wait_by_family`, `runner_slots_by_family`)**

| Family | p50 wait s | p95 wait s | Jobs (sum) | Slot-s (sum) |
|---|---|---|---|---|
| ci | 1,553 | 2,235 | 115 | 162,268 |
| implement | 492 | 492 | 2 | 690 |
| workflow_failure_heal_intake | 229 | 229 | 4 | 315 |
| review_autofix | 1 | 94 | 27 | 2,596 |
| orchestrate_poll | 0 | 0 | 30 | 6,206 |

**GH API summary:** 0 HTTP 429 or secondary-rate-limit events. Merge-train file-list fetches: 0 (51368092530). `AUTO_HEAL_RECONCILE`: listed 39, processed 20, `skipped_budget` 19 (51367398233). Unblock judge own-PR lookup came from cache (51365982004).

**Semble**

| Metric | Value |
|---|---|
| Query calls / logged bytes / sources | 10 / 298,374 / 44 |
| `static_dup_bytes_total` / echo lines dropped | 0 / 0 |
| Bootstraps / failed / unused / total ms | 7 / 0 / 0 / 387,131 |
| Fallbacks (runtime / contract-test) | 14 (6 `binary-unavailable` in implement 51359114622 / 8 `unknown` in CI 51344743218, 51348855600) |
| By family (queries / bytes) | review_autofix 6 / 190,711; orchestrate_poll 4 / 107,663 |

**Serena and MCP availability**

| Target | probe_ok | probe_failed | probe_skipped | queries | response bytes | fallbacks |
|---|---|---|---|---|---|---|
| Serena (all targets) | 0 | 0 | 0 | 0 | 0 | 0 |
| Semble (all targets) | n/a | n/a | n/a | 10 | 298,374 | 14 |

- Per-tool Serena breakdown: none.
- Other MCP servers observed: none.

**AI memory:** retrieves 6, hits 3 (50%), average estimated tokens 674; keyword methods `llm` 5 / `plain` 1 / `none` 0; fail-open 29 (`force-tick-put` 12, `write_lessons_learned` 9, `force-tick-get` 8); disabled 0; maximum push retries 5 (`non_fast_forward`).

**Reviewer findings:** 70 review runs, 4 with lines. Raised / shared / lone: opus-5.5 9/9/0, glm-5.3-flash 9/9/0, gpt-6-luna 7/7/0, sonnet-5.5 3/3/0.

**Findings check**

| Status | Count |
|---|---|
| new | 7 |
| recurring | 2 |
| reopened | 0 |
| unverified | 2 |
| dropped: already fixed on this ref | 1 (Semble contract-test/runtime split, report line 2480) |
| dropped: previously decided | 6 (CI re-sharding / runner queue separation, 2460/2290; clarify prompt-cache instrumentation, 2290; Semble index cache for bootstrap time, 2481; issue-event skip noise / comment router, 2393; poller `SEMBLE_AVAILABLE=false`, 2481; consumer-owned lint step failure, 2463) |

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 4 of 70 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 4 | 9 | 0 | 0 | 0 |
| `anthropic/claude-sonnet-5.5` | 2 | 3 | 0 | 0 | 0 |
| `openai/gpt-6-luna` | 4 | 7 | 0 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 4 | 9 | 0 | 0 | 0 |
