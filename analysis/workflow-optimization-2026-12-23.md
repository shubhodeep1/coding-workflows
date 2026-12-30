<!-- workflow-log-analysis: window_start=2026-12-22T16:24:50Z window_end=2026-12-23T13:28:51Z run=51343258465 -->
# Workflow optimization report: 2026-12-22 19:38 to 2026-12-23 13:30 UTC (8 repositories, 3,766 runs)

## Executive Summary

- **Data gaps.**
  - Three repositories are truncated: the collector hit its page limit, so only part of their runs are listed. They are `shubhodeep1/tele-funtoken-msg-scoring` (1,000 runs), `shubhodeep1/binance-blessings` (1,000) and `shubhodeep1/coding-workflows` (999). No repository failed collection.
  - The full run-logs folder (`/home/runner/work/_temp/workflow-log-output`) was missing. Everything below comes from `analysis_context.json`: failure points, cost telemetry, and the `log_summary` fields.
  - `insufficient_data` is false.
- **The release freeze keeps a known fix away from consumers.** Impact: about 24 failed runs a day in tele-funtoken. Confidence: medium.
  - `AI TG Group Pool` in tele-funtoken-msg-scoring failed all 6 of its runs, each at "Verify trusted Telegram group pool support" (0 s step).
  - The fix, #11620, is still an unreleased fragment in `changelog.d/`. Consumers run stable `194b604` (v1.48.4).
  - The promote cycle reports `PROMOTE_CYCLE_PENDING_FIXES count=117` and `PROMOTE_CYCLE_PIN outcome=frozen` (run 51341679523). The follower reports `PROMOTE_CANDIDATE_FOLLOW outcome=frozen` with no age or reason (51342149641).
  - Action: Reliability R2 and Orchestrator Health O1.
- **Validate jobs are slow and we can't see why.** Confidence: high that the data is lost; medium on the time it would save.
  - 4 of 14 validate runs failed (28.6%). Each held a runner for 48 to 155 minutes (25,063 slot-seconds in total), yet each made under 140 s of Claude calls.
  - `scripts/validate_process.sh` already prints `VALIDATION_DURATION kind=phase|total`, but `scripts/collect_workflow_logs.py` never parses it.
  - Action: Speed S1.
- **AI-memory force-tick calls fail open on every validate run, with no reason recorded.** Confidence: high.
  - 24 fail-open events across 6 validate runs, exactly 2 `force-tick-get` and 2 `force-tick-put` per run, on passing runs too. That pattern looks like a path that is always broken, not an occasional transient.
  - Each call has up to 6 fail-open exits, and none says which one fired.
  - Action: Reliability R1.
- **One failed review run used every OpenRouter token in the window.** Confidence: high.
  - Run 51289456167 (tele-funtoken PR 6916, round 2) used 7,011,533 OpenRouter tokens, then ended as `reviewers_failed`. Both reviewers report `reason=consolidator_missing`, a reason that covers 6 different warnings.
  - Action: Cost C1.
- **Runner contention delays even small scheduled jobs.** Confidence: medium.
  - Scheduled housekeeping jobs waited 3 to 100 s for a runner: for example 54 of 69 s in 51342806284, 71 of 86 s in 51342488345, and 82 of 107 s in 51342498989.
  - CI's runner wait is p50 1,498 s and p95 6,481 s.
  - Smallest safe change: fold the hourly `security-hold-sweep` job into `provider-outage-resume` (Speed S2).

## Speed Optimizations

**S1. Parse `VALIDATION_DURATION` into the validate run row** (on the critical path: it attributes the 48 to 155 minute validate jobs)
- **Evidence.**
  - tele-funtoken `AI Validate` runs, all failing at `validate / validate` → "Enforce validation outcome" with `raw_status=needs_fixes`:

    | Run | Job duration | Claude time |
    |---|---|---|
    | 51284655051 | 9,276 s | 53 s |
    | 51289137173 | 8,889 s | 30 s |
    | 51328955794 | 4,007 s | 137 s |
    | 51303965689 | 2,891 s | 60 s |

  - Passing validate runs 51292445192 and 51292364197 also took 8,663 s and 8,344 s.
  - 2 of the 4 failures logged `VALIDATE:usage_limit:rate_limit_rejected` before succeeding.
- **Root cause.**
  - Per-phase durations are already emitted: `VALIDATION_DURATION kind=phase name= secs= attempt=` at `scripts/validate_process.sh:2986`, `kind=repo_check` at `:3056` and `kind=total elapsed_secs= deadline_secs= used_pct=` at `:3139` (issue #11628).
  - The collector reads only `VALIDATION_FAILURE_SUMMARY`: `_validation_summary_from_full_logs` at `scripts/collect_workflow_logs.py:2820-2859`. So the analysis cannot tell capacity waits from discovery, test execution or deadline pressure.
- **Exact change.** Collector and analyzer only; the workflow is untouched. Add a parser next to `VALIDATION_SUMMARY_LINE` and merge bounded fields into `validation_summary`. Also add the new keys to the pass-through key list at `scripts/analyze_workflow_logs.py:329`.

  ```python
  VALIDATION_DURATION_PHASE_LINE = re.compile(
      r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?VALIDATION_DURATION kind=phase "
      r"name=([a-z_]{1,32}) secs=([0-9]{1,6}) attempt=[0-9]{1,4}$"
  )
  VALIDATION_DURATION_TOTAL_LINE = re.compile(
      r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?VALIDATION_DURATION kind=total "
      r"elapsed_secs=([0-9]{1,6}) deadline_secs=([0-9]{1,6}) used_pct=([0-9]{1,3})$"
  )
  # validation_summary["phase_secs"] = {name: summed secs} (cap 16 keys);
  # validation_summary["total_secs"], ["deadline_used_pct"]; fail open on any error.
  ```

- **Estimated savings.** Nothing directly. It is what lets us target the roughly 2-hour validate tail (p95 9,028 s). If a single phase, such as a capacity wait, turns out to dominate, the follow-up fix could plausibly halve that tail (inference).
- **Risk.** Low: collector-only and fail-open, following the same pattern as the applied 12-11 R1 and 12-22 R4 changes.
- Finding check: new — the processing report has no verdict on `VALIDATION_DURATION` or #11628. The emitter is at `scripts/validate_process.sh:2986/3056/3139`, and `scripts/collect_workflow_logs.py` has no match for `VALIDATION_DURATION`.

**S2. Fold the hourly `security-hold-sweep` job into `provider-outage-resume`** (cuts runner queue pressure; a micro-optimization, not on the critical path)
- **Evidence.**
  - In `workflow-templates/ai-review.yml`, the hourly schedule (`cron: "17 * * * *"`) starts `provider-outage-resume` (lines 142-202). It then starts `security-hold-sweep` (lines 97-135) as a second job that `needs:` it.
  - The two jobs have identical `permissions:` (actions: write, contents: read, pull-requests: read, issues: write) and the same `runs-on` expression. Each checks out coding-workflows separately.
  - Observed runs:
    - `security-hold-sweep`: bitsafe.io 51342934339 took 39 s, with about 8 s of runner wait and a 4 s checkout. mongo-explorer 51342482446 took 75 s, with 13 s of runner wait.
    - `provider-outage-resume`: fbc_shutdown 51342806284 waited 54 of 69 s; binance-blessings 51342488345 waited 71 of 86 s.
- **Root cause.** Two runner slots per tick for two 0.5 to 2 s scripts. The split exists only so the sweep can skip while a provider pause is open (issue #7099), and that can be expressed as a step-level `if:`.
- **Exact change.**
  - Move the sweep's checkout and "Re-dispatch stale security holds" steps into `provider-outage-resume`, after the probe step. Gate them with `if: vars.SINGLE_ISSUE_SECURITY_PASS_ENABLED == 'true' && steps.provider_outage.outputs.paused != 'true'`, keeping the step-level `env:` and therefore the token split.
  - Widen the job-level `if:` to `vars.PROVIDER_OUTAGE_RESUME_ENABLED != 'false' || vars.SINGLE_ISSUE_SECURITY_PASS_ENABLED == 'true'`, and move the `PROVIDER_OUTAGE_RESUME_ENABLED` check onto the probe step. This keeps today's behaviour, where the sweep still runs when the probe job is disabled.
  - Update the job-id pins in `tests/test_review_security_hold_sweep.py`, `tests/test_review_autofix_provider_outage_contract.py`, `tests/test_pipeline_runs_on_switch.py`, `tests/test_runner_image_pin_contract.py` and `tests/test_update_workflows_guardrails.py`.
- **Estimated savings.**
  - At least 48 jobs a day: 24 per repo in at least the 2 repos where the sweep ran. That is roughly 30 to 40 runner-minutes a day, and less burst at minute :17.
  - Jobs per scheduled event go from 3 to 2 (plus `non-retryable-backfill`).
- **Risk.** Medium-low. It is a template change that reaches consumers through update-workflows, and test contracts pin the job id. A probe failure must still leave `paused` empty so the sweep runs, which keeps it fail-open.
- Finding check: new — the processing report has no verdict on `security-hold-sweep` or `provider-outage-resume` job folding. Both jobs are separate on this ref (`workflow-templates/ai-review.yml:97,142`).

## Cost Optimizations

**C1. Name the warning behind `consolidator_missing` in the reviewer findings row** (largest token sink: 7,011,533 OpenRouter tokens, 100% of the window's OpenRouter use)
- **Evidence.**
  - Run 51289456167 (tele-funtoken, `review / codex-agent` → "Run reviewer models", 728 s).
  - Usage: `or_prompt_tokens=577,298`, `or_cache_read_tokens=6,072,328`, `or_cache_write_tokens=329,977`, `cache_hit_rate=0.870`. Engine attempts were `reviewer ok:2`.
  - Result: `root_failure_class=reviewers_failed`, and both `z-ai/glm-5.3-flash` and `openai/gpt-6-luna` report `outcome=unavailable reason=consolidator_missing`.
- **Root cause.**
  - `scripts/review_findings_record.py:688-690` collapses any of the 6 `REVIEWER_FINDINGS_MISSING_WARNINGS` (`issues_file_missing|no_blocks|refused|oversized`, `consolidator_parse_failed`, `issues_truncated`; lines 124-131) into one reason.
  - The `REVIEW_FINDINGS_RECORD ... warnings=` line (`:841-843`) carries the detail, but the collector's `REVIEWER_FINDINGS_LINE` (`scripts/collect_workflow_logs.py:170-176`) does not. Without it, a run that wasted tokens can't be told apart from one where the consolidator truly failed.
- **Exact change.**
  - Append ` warnings=<sorted comma list of missing_warnings>` (fixed tokens only) to the unavailable `REVIEWER_FINDINGS` line.
  - Extend the collector regex with an optional `(?: warnings=([a-z_,]{1,200}))?` after the existing `issues/empty/unmatched` group, and store it as `reviewer_findings[].warnings`.
- **Estimated savings.** Nothing directly. It is what lets us target a failure mode that cost 7.0M tokens in one run (and about 31.7M across 8 runs in the 12-22-2 window).
- **Quality risk.** None. The change is diagnostic only.
- Finding check: new — the same proposal (C1 in `analysis/workflow-optimization-2026-12-22-2.md`) has no verdict yet; the processing report's last entry is the 12-22 doc. The collapse is still at `review_findings_record.py:688-690`, and the collector regex has no warnings field.

**C2. Log the verdict name when the unblock judge refuses an answer** (small: about $0.42 per refused answer)
- **Evidence.**
  - coding-workflows `Unblock judge #11798` (51341592963) logged `outcome=skip reason=invalid_verdict detail=verdict_field_'instructions'_must_not_be_empty`.
  - It used `claude-opus-5-5` at $0.4168, with 46,558 cache-creation tokens. The item stayed at `stop=needs-human`.
- **Root cause.**
  - `instructions` is required for 6 different verdicts (`scripts/unblock_ledger.py:2011,2120,2142`).
  - The skip line at `scripts/unblock_judge.sh:5627` prints only the error text, so we can't tell which verdict the model chose without `instructions`, or tune the prompt for it.
- **Exact change.** Add `verdict=<name>` to that line. Take the name from the model's raw verdict and pass it through `tr -c 'a-z_' '_' | cut -c1-32`.
- **Estimated savings.** About $0.42 per avoided refusal. It also cuts parks to needs-human (`INVALID_VERDICT_PARK_AFTER`).
- **Quality risk.** None.
- Finding check: new — the processing report has no verdict on `invalid_verdict` logging detail. `scripts/unblock_judge.sh:5627` prints no verdict name.

**Other cost signals (no new recommendation).**
- **Claude spend:** $12.23 over 19 calls.
  - validate $5.66. The 4 failed validate runs used $5.66 of it, and they are legitimate `needs_fixes` outcomes, each filing 1 fix issue.
  - clarify $2.97, security_audit $1.12, orchestrate_clarify_respond $0.97, unblock_judge $0.83, plan $0.67.
- **Clarify cache:** runs 51343266084 and 51343255724 had a 0.25 cache hit rate, $0.86 and $0.88, 2 turns each, and about 105.6k cache-write tokens each against 35,474 read. Prior prompt-cache instrumentation proposals were rejected (report line 2290), so this is dropped as previously decided.
- **Semble:** 5 queries, 61,571 bytes logged, 13 sources, `static_dup_bytes=0`.
  - Validate: 4 queries, 26,890 bytes, 5 to 9 KB each.
  - Review: 1 query, 34,681 bytes.
  - Semble adds context cheaply compared with 0.36 to 6.4M-token prompts. There is no sign of low-value noise.
  - Bootstrap costs about 60 s per run (303,619 ms over 5). The cache-restore fix for that was rejected as unsafe deserialization (report lines 2302 and 2332), so it is dropped.
- **Serena:** 8 fallbacks, all `reason=disabled`, and 0 queries. It is replacing no work and adding no response bytes.

## Reliability Improvements

**R1. Record which fail-open exit the force-tick memory calls take** (6 of 6 validate runs with memory telemetry are affected)
- **Evidence.**
  - `ai_memory.fail_open=4` with `fail_open_ops={force-tick-get:2, force-tick-put:2}` on all 6 validate runs that carry memory telemetry: failed runs 51284655051, 51289137173, 51328955794 and 51303965689, and passing runs 51292445192 and 51292364197.
  - `fail_open_stderr_categories` is absent on every one.
- **Root cause.**
  - `memory_force_tick_get` and `memory_force_tick_put` (`scripts/memory_helpers.sh:817-1060`) have 5 to 7 fail-open exits each: unknown argument, remote URL, clone, decode, ensure branch, stage, commit/push, and decode after push.
  - All of them emit the same `{"op":"force-tick-…","ok":false,"fail_open":true,"source":"shell"}` with no reason.
  - The identical 2+2 count on every run, passing runs included, suggests a deterministic broken path hidden by fail-open (inference). If so, force-tick dedupe never works, which risks duplicate poller ticks after `validation-finalized` (`.github/workflows/validate.yml:2092`).
- **Exact change.**
  - Add a fixed `"stderr_category":"<site>"` token to each of those telemetry calls: `unknown_arg`, `remote_url`, `clone`, `decode`, `ensure_branch`, `stage`, `push` or `post_push_decode`.
  - The collector already buckets `stderr_category` into `fail_open_stderr_categories` (`scripts/collect_workflow_logs.py:3013-3015`), so no collector change is needed.
- **Expected impact.** The next window shows the exact failing exit. The fix that follows should take the 24 fail-opens per 6 runs down to around zero.
- **Rollback / fail-open.** Behaviour is unchanged. Only a JSON field is added, and the call still returns 0 with `ok:false`.
- Finding check: new — the 12-14 M1 row (applied, PR 11619) added the `fail_open_stderr_categories` map, but the force-tick emitters never populate it (`scripts/memory_helpers.sh:858,873,888,913,969,984,991,1004,1023,1042,1059`).

**R2. AI TG Group Pool fails every hourly run until #11620 ships** (6 of 6 runs failed)
- **Evidence.**
  - tele-funtoken `model / analyze` → "Verify trusted Telegram group pool support" (0 s) failed in 51285553617, 51296312893, 51307922335, 51319130296, 51331335935 and 51342008296, between 08:21 and 13:18.
  - `changelog.d/11620-tg-group-pool-stable-tag-peel.md` says #11620 makes "the 'Verify trusted Telegram group pool support' step no longer fail every scheduled run". That fragment is still in `changelog.d/`, so it is unreleased.
  - The reason-token fragments are unreleased too (`changelog.d/11679-tg-group-pool-verify-reason.md`, `changelog.d/wfopt-2026-12-22-tg-pool-support-verify-reason.md`).
  - Consumers run `SCRIPT_REF 194b6045…` (v1.48.4), per the log summaries of 51343301284, 51342192614 and others.
- **Root cause.** Release latency, not missing code. The promote cycle is frozen with 117 pending fixes, and stable is 340 commits behind (51341679523).
- **Exact fix.**
  - Do not patch the consumer. Get #11620 released by unblocking the promote cycle; O1 makes the freeze cause visible.
  - After the next stable tag, expect `TG_GROUP_POOL_SUPPORT_VERIFY outcome=ok` in the hourly run.
- **Expected impact.** About 24 fewer failed runs a day in tele-funtoken, and fewer downstream heal and triage runs.
- **Rollback.** Nothing to roll back.
- Finding check: recurring — the 12-21 doc's "tg stable-tag peel #11620" was recorded already-implemented (report line 2464). This window still shows 6 of 6 failures because the fix has not reached stable.

**R3. binance-blessings Secret Scan failed 9 times at "Scan Git history"**
- **Evidence.** `gitleaks` → "Scan Git history" failed in 13 to 18 s in 51151355879, 51158407847, 51165123598, 51169601008, 51170615975, 51174191307, 51305012225, 51310268532 and 51315331438. That is 9 of 72 secret_scan runs (12.5%).
- **Root cause.** Unknown. The workflow is not in this repo's `workflow-templates/` or `.github/workflows/`, and no log text is available. Whether these are real findings or a configuration fault cannot be determined.
- **Exact fix.** The binance-blessings owner should read one failed run's gitleaks report. If the finding is real, rotate the secret. If it is a false positive, add an allowlist entry in the consumer's gitleaks config.
- **Expected impact.** Up to 9 fewer failures in the window.
- **Fail-open note.** Do not make the scan non-blocking.
- Finding check: unverified — the consumer workflow is outside this checkout and the processing report has no verdict on gitleaks.

**BREAK_GLASS / CONTEXT_BUDGET_WARN:** both 0 across the 130 runs with log telemetry. There is no rubric or prompt-size pressure signal.

**MCP fail-open:**
- Semble had 40 fallbacks, all `semble_contract_test_fallbacks` in CI (reason `unknown`, 4 per CI run), and 0 runtime fallbacks or failed bootstraps. That is healthy: these are synthetic contract-test events. A recommendation here was dropped as already fixed (the split is in `scripts/cost_audit.py`).
- Serena: 8 `disabled` fallbacks and no probe activity (0/0/0). That is configuration, not breakage.

## AI Memory Health

| Metric | Value |
|---|---|
| Runs with `ai_memory` | 7: 6 validate plus 1 review |
| `retrieve` ops | 1 (review run 51289456167) |
| Retrieve hit rate | 0% (0 of 1 with `records_selected > 0`) |
| `estimated_tokens` | 296 total (no budget field in the run rows) |
| `keyword_method` | llm 1, plain 0, none 0 |
| `fail_open` | 24, all force-tick (get 12, put 12) |
| `enabled:false` / `unavailable` | 0 / 0 |
| Push retries | `non_fast_forward` 16 in total; max 10 in one run (51328955794, 11 reasons) |

- The single retrieve returned 0 records. One sample is too few to judge retrieval quality (low confidence).
- `push_retries_max=10` on 51328955794 shows heavy contention on the memory branch while validate runs overlap (08:16 to 12:11). The pushes eventually landed: no `push` fail-open was reported beyond the force-tick pattern.
- The deterministic force-tick fail-open is the actionable item.

**M1. Same change as R1:** reason tokens on the force-tick fail-open telemetry.
- Finding check: new — same evidence as R1 (`scripts/memory_helpers.sh` force-tick emitters carry no `stderr_category`).

## GH API Call Audit

- **No 429s.** No HTTP 429, secondary-rate-limit or `GH_API_RETRY outcome=gave_up` signals appear in any `log_summary` or failure row.
- **Merge train:** `MERGE_TRAIN_RELEASE_SUMMARY` in coding-workflows (51343693628) reports `file_list_fetches=8 file_list_cache_hits=2 active_listing_calls=1 elapsed_ms=41201` for `examined=1 overlap=1`. That stays inside the `MERGE_TRAIN_MAX_OLDER_PRS=20` bound. The other 6 repos report 0 fetches.
- **Lease ticks:** about 0.8 to 1.3 s per base branch (51343301284 needed 18.6 s for many `orchestrator/project-*` bases). That is wall time, not a call-volume problem.

**G1. Auto-heal reconcile spends its whole budget re-reading items held for a person** (tele-funtoken)
- **Evidence.**
  - 51342498989 logged `AUTO_HEAL_RECONCILE outcome=summary listed=38 processed=20 … in_progress=20 skipped_budget=18`.
  - 18 of the 20 processed items had `reason=human_review`; nothing was closed or redispatched. Items were looked up one at a time, about 0.23 to 0.25 s each, and sources 6324 down to 6065 were starved by `AUTO_HEAL_RECONCILE_MAX_ITEMS: 20`.
  - The 11-27 window showed the same shape: `listed=40 processed=20 skipped_budget=20`.
- **Root cause (inference).** Items parked for human review are re-read every tick ahead of older, unvisited sources.
- **Change.** In the consumer's reconcile script:
  - Skip items whose last outcome was `human_review` and that are unchanged since then (by issue `updatedAt` from the existing listing call) before they count against `MAX_ITEMS`.
  - Or sort by last-checked time.
- **Estimated impact.** About 18 fewer per-item reads per tick, and the 18 starved sources get processed.
- **Rate-limit risk.** It goes down.
- Finding check: unverified — `AUTO_HEAL_RECONCILE` is not in this checkout (only in `analysis/` docs), and the processing report has no verdict on it.

## Prompt Cache & Memory System

- **OpenRouter:** `cache_hit_rate=0.870` with coverage 1.0, from 2 calls in a single review run (6,072,328 read, 329,977 write).
- **Claude:** `claude_cache_hit_rate=0.807` overall (5,312,763 read, 1,274,080 write).

| Family | Claude cache hit rate |
|---|---|
| validate | 0.868 |
| security_audit | 0.783 |
| plan | 0.783 |
| clarify | 0.678 |
| unblock_judge_dispatch | 0.635 |
| orchestrate_clarify_respond | 0.616 |

- **Fragmentation signal:** two clarify runs started 3 s apart (51343266084 for issue 11805, 51343255724 for issue 11804). Each read the same 35,474-token prefix but wrote about 105.6k tokens that were never re-read, giving a 0.25 hit rate and about $1.74 together. Compare clarify 51341767603 at 0.837.
  - Inference: the per-issue context sits inside the cacheable prefix on 2-turn runs, so it pays the cache-write premium for no reuse.
- **No `CONTEXT_BUDGET_WARN`** lines, so prompt growth is not eroding cache value in this window.
- **Memory retrieval:** 1 retrieve, 0 hits (see AI Memory Health).
- **No new recommendation.** Prompt-cache and memory instrumentation proposals were rejected as measurement-only (report line 2290). This window adds no defect that answers that reason, so the clarify cache item is counted as dropped (previously decided).

## Orchestrator Health

**O1. Say why the promote-candidate freeze is held**
- **Evidence.**
  - Follower 51342149641: `PROMOTE_CANDIDATE_FOLLOW outcome=frozen protected=true` and `PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=cycle_not_found source=follower candidate=9e390e82…`.
  - Cycle retry 51341679523:
    - `PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=bound_reached last_age_hours=36 window_hours=24`
    - `PROMOTE_CYCLE_PIN outcome=frozen`
    - `PROMOTE_CYCLE_PENDING_FIXES count=117`
    - `OPERATOR_STEP_RESOLVE … outcome=unverified count=23`
    - It started gate run 51341789738 with `gate_only=true`. The compare payload was truncated at 300 files and 340 commits.
- **Root cause.**
  - The plain `frozen` path (`scripts/promote_candidate_follow.sh:1083-1088`, "Lightweight, unparsable, fresh or future freeze") and the skip path (`:1040-1045`) both end in `follow_emit "${ACTION}"` (`:1121`) with no `age_secs=` or reason. Only `frozen_extended` carries age and tracking issue (`:1107-1109`).
  - Combined with `cycle_not_found`, an operator can't tell whether the freeze tag is fresh, lightweight (no cycle link) or unparsable. That is the state blocking 117 fixes, #11620 among them (R2).
- **Exact change.** Set `FOLLOW_FREEZE_STATE` on each plain-frozen branch to `fresh|lightweight|unparsable|future|skipped_<reason>`, and emit `freeze_state=… age_secs=…` (when known) on the `outcome=frozen` line. Document the fields in the header comment at `:111-114`.
- **Expected impact.** The release blocker becomes visible in one log line. Together with the existing `PROMOTE_CYCLE_FREEZE_AGE` alerts, it shortens time-to-unfreeze.
- **Risk.** Low. The fields are additive, and the outcome token and exit codes are unchanged.
- Finding check: new — the only follower-related verdict is the benign 404 warning (report line 2461). The plain-frozen exit carries no age or state on this ref.

**Other indicators to track (no further recommendation):**
- **Merge train:** `oldest_queued_age_secs=6415` with `overlap=1` in coding-workflows (51343693628).
- **Clarify loop:** `ORCHESTRATOR_MAX_CLARIFY_CYCLES=3`. Clarify-respond for issue 11802 ran 530 s (51342643980) after clarify 51341767603. The question asked whether to "build nothing", because #11674 already split the step.
- **Unblock judge holds:**
  - item 957: `hold=item_closed`, 51343280359
  - item 6157: `hold=placeholder_retired`, 51342182630
  - item 11798: `needs-human`, after the invalid verdict (C2)
- **Poller:** 582 runs, 59 cancelled (concurrency replacement), p95 1,119 s. `SEMBLE_AVAILABLE=false` under lazy mode is expected (previously decided).

## Pipeline Flow Bottlenecks

| Stage | Runs | p50 / p95 (s) | Dominant overhead | Evidence |
|---|---|---|---|---|
| clarify | 234 (200 skipped or other) | 1 / 259 | queue 30 to 41 s; compute about 4 min | 51343266084, 51343255724 |
| plan | 198 | 2 / 617 | queue about 34 s (approval job) | 51341692219 |
| implement | 196 | 2 / 1,599 | compute (up to 4,296 s) | 51329263441, 51285813447 |
| review/autofix | 398 | 294 / 3,247 | compute; Internal Review & Autofix up to 6,602 s | 51323382414, 51298023893 |
| CI | 85 | 434 / 8,483 | **queue**: runner wait p50 1,498 s, p95 6,481 s; 206,450 slot-seconds over 9 runs (about 38 jobs per run) | 51293630539 (11,216 s), 51293844811 |
| validate | 14 | 778 / 9,028 | compute or wait, unattributed; 28.6% failure | 51284655051, 51289137173 |
| merge | — | — | overlap hold, 6,415 s oldest queued | 51343693628 |
| skipped fan-out | 1,824 of 3,766 runs (48%) | about 1 | runner scheduling and API events | check_failure_triage 541 of 552; workflow_failure_heal 417 of 418 |

- **CI queueing** is the largest end-to-end cost. Its fixes (re-sharding, lane split, queue-time separation) were previously decided, so they are not re-raised.
- **Skipped fan-out** (an issue-comment router) was previously decided too.
- **Fixes in order of end-to-end impact:**
  1. **O1:** unblocks the release of 117 fixes.
     - Finding check: new — the plain-frozen line has no state or age (`scripts/promote_candidate_follow.sh:1083-1088,1121`).
  2. **S1:** attributes the 2-hour validate tail.
     - Finding check: new — `VALIDATION_DURATION` is emitted but not collected.
  3. **R1:** removes a hidden broken path in the validate-to-poller handoff.
     - Finding check: new — force-tick fail-open has no reason token.
  4. **S2:** less hourly runner burst.
     - Finding check: new — two separate jobs at `workflow-templates/ai-review.yml:97,142`.

## Per-Repo Breakdown

### shubhodeep1/tele-funtoken-msg-scoring (truncated: 1,000 runs listed)
- **Bottlenecks:** validate jobs of 48 to 155 minutes; a review run of 2,435 to 3,245 s (51332521573).
- **Failure modes:**
  - AI TG Group Pool: 6 of 6 failed.
  - Validate: 4 `needs_fixes`.
  - Review 51289456167: `reviewers_failed`.
- **Cost drivers:**
  - 7.01M OpenRouter tokens on the failed review.
  - $6.33 of Claude, mostly validate.
  - 18 auto-heal sources starved by the reconcile budget.
- **Actions:**
  1. Release #11620 (R2).
     - Finding check: recurring — #11620 was recorded already-implemented (report line 2464), yet 6 of 6 runs still fail on stable `194b604`.
  2. Collect `VALIDATION_DURATION` (S1).
     - Finding check: new — no collector parser.
  3. Carry `warnings=` on `consolidator_missing` (C1).
     - Finding check: new — the 12-22-2 C1 proposal has no verdict; collapse at `review_findings_record.py:688-690`.

### shubhodeep1/coding-workflows (truncated: 999 runs listed)
- **Bottlenecks:**
  - CI runner wait p50 1,498 s; CI wall time up to 11,216 s (51293630539).
  - Internal Review & Autofix up to 6,602 s.
- **Failure modes:**
  - System-Python test shards: `tests/test_codex_heartbeat.py` (51299067668), `tests/test_cw_do_overflow_contract.py` (51293960670), `tests/test_consumer_activation_gates.py` (51304383350).
  - The final-CI merge ref was stale (51321337979).
- **Cost drivers:** $5.90 of Claude; clarify runs with cold caches.
- **Actions:**
  1. O1, the promote follower freeze state.
     - Finding check: new — the plain-frozen line carries no state.
  2. C2, `verdict=` on the invalid-verdict line.
     - Finding check: new — `scripts/unblock_judge.sh:5627`.
  3. R1, force-tick reason tokens (the code lives here).
     - Finding check: new — `scripts/memory_helpers.sh` emitters.

### shubhodeep1/binance-blessings (truncated: 1,000 runs listed)
- **Bottlenecks:** AI Review runs of 1,872 to 2,120 s; runner wait 71 of 86 s on 51342488345.
- **Failure modes:** gitleaks failed 9 times.
- **Cost drivers:** no token telemetry.
- **Actions:**
  1. Triage the gitleaks findings (R3).
     - Finding check: unverified — the consumer workflow is not in this checkout.
  2. S2, fold the hourly jobs, where the sweep is enabled.
     - Finding check: new — `workflow-templates/ai-review.yml:97,142`.

### shubhodeep1/fbc_shutdown
- **Bottlenecks:** runner wait 54 of 69 s on `provider-outage-resume` (51342806284).
- **Failure modes:** 12 tier1 zero-second failures (consumer-local, previously decided; not raised).
- **Actions:**
  1. S2, if the sweep is enabled.
     - Finding check: new — two separate jobs in the template.

### shubhodeep1/mongo-explorer
- **Bottlenecks:** poller runner wait about 102 s (51342192614); sweep wait 13 s.
- **Failure modes:** 12 tier1 zero-second failures (previously decided).
- **Actions:**
  1. S2: the sweep runs here (51342482446).
     - Finding check: new — `workflow-templates/ai-review.yml:97,142`.

### shubhodeep1/bitsafe.io
- **Health:** 0 failures in 145 runs.
- **Actions:**
  1. S2: the sweep runs here (51342934339).
     - Finding check: new — same template evidence.

### shubhodeep1/fun-token-multi-chain
- **Failure modes:** 1 dependency-audit gate failure (previously decided, consumer-owned).
- **Actions:**
  1. S2, if the sweep is enabled.
     - Finding check: new — same template evidence.

### shubhodeep1/multi-user-ai-agent
- **Failure modes:** npm audit failed twice, and Finalize Project 26 failed once (previously decided, consumer-owned).
- **Bottlenecks:** cancel-on-close waited 100 of 114 s for a `do-runner` (51343490745).
- **Actions:**
  1. S2, if the sweep is enabled.
     - Finding check: new — same template evidence.

## Metrics Appendix

**Runs and durations**

| Repo | Runs | Success | Failure | Cancelled | Other | Fail rate | p50 / p95 (s) |
|---|---|---|---|---|---|---|---|
| tele-funtoken-msg-scoring | 1,000 | 319 | 11 | 18 | 652 | 1.1% | 8 / 1,151 |
| coding-workflows | 999 | 372 | 5 | 38 | 584 | 0.5% | 8 / 2,526 |
| binance-blessings | 1,000 | 422 | 9 | 21 | 548 | 0.9% | 10 / 1,185 |
| fbc_shutdown | 158 | 137 | 12 | 1 | 8 | 7.6% | 143 / 324 |
| mongo-explorer | 158 | 134 | 12 | 1 | 11 | 7.6% | 150 / 562 |
| fun-token-multi-chain | 159 | 149 | 1 | 1 | 8 | 0.6% | 434 / 968 |
| multi-user-ai-agent | 147 | 137 | 3 | 1 | 6 | 2.0% | 253 / 839 |
| bitsafe.io | 145 | 137 | 0 | 1 | 7 | 0.0% | 247 / 754 |
| **Total** | **3,766** | **1,807** | **53** | **82** | **1,824** | **1.4%** | **11 / 1,187** |

**Review telemetry:**
- `cache_hit_rate` 0.870 (coverage 1.0); `claude_cache_hit_rate` 0.807.
- `wall_clock_p50_ms` 13,000; `wall_clock_p99_ms` 9,267,080 (129 samples).
- `break_glass_count` 0; `context_budget_warn_count` 0.

**Tokens**

| Source | Calls | Input / prompt | Output | Cache write | Cache read | Cost |
|---|---|---|---|---|---|---|
| Claude | 19 | 144 | 48,543 | 1,274,080 | 5,312,763 | $12.23 |
| OpenRouter | 2 | 577,298 | 31,930 | 329,977 | 6,072,328 | total 7,011,533 tokens |
| Codex | 0 | — | — | — | — | — |

**Runner slots and runner wait (families with job data)**

| Family | Runs | Jobs | Slot-seconds | Runner wait p50 / p95 (s) |
|---|---|---|---|---|
| ci | 9 | 345 | 206,450 | 1,498 / 6,481 |
| validate | 4 | 8 | 25,063 | 1 / 1 |
| orchestrate_poll | 59 | 177 | 25,014 | 0 / 0 |
| cancel_on_pr_close | 7 | 7 | 2,205 | 30 / 155 |
| secret_scan | 9 | 9 | 1,737 | 198 / 804 |
| review_autofix | 3 | 30 | 962 | 1 / 92 |

**GH API:** 0 rate-limit events. Merge train `file_list_fetches` 8 and `cache_hits` 2 (coding-workflows), 0 elsewhere. Auto-heal reconcile made about 20 serial lookups per tick (tele-funtoken).

**Semble:**
- 5 queries, 61,571 bytes logged (about 12.3 KB each).
- 5 bootstraps totalling 303,619 ms (about 60.7 s each); 0 failed, 0 unused.
- 13 sources, `static_dup_bytes` 0.
- Fallbacks: 40, all contract-test (`unknown`); 0 runtime.
- By target: validate 4 queries, 26,890 bytes, 227,941 ms of bootstrap. Review/autofix 1 query, 34,681 bytes, 75,678 ms.

**Serena:** 0 queries, 0 response bytes, 0 tool calls. 8 fallbacks, all `disabled`.

**MCP availability by target**

| Server / target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| serena / validate | 0 | 0 | 0 |
| serena / review_autofix | 0 | 0 | 0 |
| semble (no probe lines; bootstrap only) | n/a | n/a | n/a |

Other MCP servers observed: none.

**AI memory:** 7 runs, 1 retrieve (0 hits, 296 tokens, llm keywords), 24 fail-opens (all force-tick), 16 `non_fast_forward` push retries, max 10 in one run.

**Findings check**

| Status | Count | Items |
|---|---|---|
| new | 6 | S1, S2, C1, C2, R1 (= M1), O1 |
| recurring | 1 | R2 (tg_group_pool, #11620 unreleased) |
| reopened | 0 | — |
| unverified | 2 | R3 (gitleaks, consumer workflow); G1 (auto-heal reconcile, consumer script) |
| dropped: already fixed on this ref | 2 | Semble contract-test/runtime fallback split (`scripts/cost_audit.py`); CI `failure_point.failing_test` (12-22 R4) |
| dropped: previously decided | 8 | tier1 zero-second (consumer-local); npm-audit, Finalize Project 26 and dependency audit (consumer-owned); CI re-sharding / lane split; CI queue-time separation; issue-comment router (skipped fan-out); poller `SEMBLE_AVAILABLE=false` under lazy mode; Semble index cache (60 s bootstraps); prompt-cache / memory instrumentation (clarify cold cache) |

**Data gaps:**
- The run-logs folder was absent, so no step logs could be read. Evidence comes from `failure_point`, `cost_telemetry`, `ai_memory`, `validation_summary` and the `log_summary` fields.
- Three repositories are truncated by the page limit (see Executive Summary).
- `sampled_success_runs` was 1 at a 0.07 success sample rate.
- The processing report was readable, but `analysis/workflow-optimization-2026-12-22-2.md` has no verdicts yet.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 1 of 398 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 1.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| No REVIEWER_FINDINGS lines in the window | - | - | - | - | - |
