<!-- workflow-log-analysis: window_start=2026-12-22T00:27:01Z window_end=2026-12-22T16:24:50Z run=51108450250 -->
I have enough evidence. Main findings: all 17 failed reviews were in tele-funtoken and used 94.5% of the window's OpenRouter tokens. The tg-pool and validate fixes are merged but unreleased while the promote cycle stays frozen on `cycle_ambiguous`. Several failure paths lack structured reason tokens. Writing the report.

## Executive Summary

- **Data gaps (read first).**
  - `coverage.repositories_truncated` lists **shubhodeep1/coding-workflows**: `page_limit_reached=true`, so only 1,000 of its runs are listed. No repository failed.
  - The run-logs directory `/home/runner/actions-runner/_work/_temp/workflow-log-output` does not exist in this sandbox. All step evidence below comes from `analysis_context` rows, their `log_summary` fields, and the current code on this ref.
  - The processing report is readable, but its newest verdicts cover `workflow-optimization-2026-12-11` and `issue-pr-audit-2026-12-12`. The 12-20, 12-21 and 12-22 docs have no verdicts yet.
  - Confidence: high.
- **C1: every failed AI Review this window was in tele-funtoken, and those runs used 94.5% of all OpenRouter tokens.**
  - 17 of 17 failures were at `review / codex-agent` › `Run reviewer models`. They took 17,712 s in total.
  - The 8 runs with logs used 31,707,557 OpenRouter tokens, which is exactly tele-funtoken's whole total. Every one of them reports `reason=consolidator_missing`, a token that stands for any of 6 different warnings.
  - PR 6930 failed twice and PR 6932 failed three times.
  - The fix: log which warning fired. Estimated impact: about 32M tokens per window stop going to review runs that fail for an unknown reason, once the cause is known. Confidence: high on the waste, low on the root cause.
- **O1 / R2: fixes already merged on main are not reaching consumers, because the promote cycle is frozen on `cycle_ambiguous`.**
  - `AI TG Group Pool` failed 18 of 18 runs at `Verify trusted Telegram group pool support`.
  - The stable-tag peel fix (#11620) and the validate step deadline (#11536) are still unfolded in `changelog.d/`.
  - The promote follower froze twice: 51103451385 and 51107789942, both `PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=cycle_ambiguous`. That line does not name the competing tracking issues, so nobody can resolve the ambiguity.
  - The fixes: name the matching issues (O1), and give each tg verify check its own reason token (R2). Confidence: high on the streak, medium that release lag is the whole cause.
- **R1 / R3: issue 6919's implement took 29,067 s (about 8.1 h) over 3 runs.**
  - The two failed runs (50989835192 at 10,845 s and 51017257622 at 12,146 s) logged zero engine usage, and their only failure reason is free-text `::error::` prose.
  - All 3 runs logged 290 runtime `SEMBLE_FALLBACK` lines each, 870 in total. That is despite the applied 12-11 C2 gate.
  - The fixes: a structured `IMPLEMENT_TERMINAL` line (R1), and carrying `semble_fallback_reasons` into run rows (R3). Confidence: high.
- **C2: one heal-intake run was 50.5% of all Claude spend.**
  - Run 51104573774 cost $16.15 of the window's $31.98.
  - Its `claude_cache_hit_rate` was 0.035, with 1,930,852 cache-write tokens.
  - This is the second window in a row with this pattern (12-22 C1, no verdict yet). The heal prompt still has no size line. Confidence: medium.
- **M1 / G1: two telemetry gaps block diagnosis.**
  - AI-memory retrieves hit 3 of 11 times (27%), with 0 of 8 on review runs, but the run rows drop `miss_reason` and `records_considered`. Confidence: medium.
  - The review sweep's top GH API spender appears only as `__run_6` (37 of 71 calls). Confidence: high.

## Speed Optimizations

No speed recommendation passes the findings check this window.

**Where the time goes:**
- **CI holds 87.5% of sampled runner slot-seconds** (759,048 of 867,273): 15 runs and 763 jobs, about 51 jobs per run.
  - Runner wait was p50 2,291 s and p95 14,823 s. The slowest CI runs were 51035004744 (17,840 s, cancelled) and 51018580043 (17,546 s).
  - Many `log_summary` rows show queueing far longer than the work: "All GitHub-hosted runners with label [ubuntu-26.04] are busy".
    - Runner probe 51102783458 queued about 6 m 30 s for 3 s of work.
    - PR checks 51101877610 queued about 7 m 54 s for 8 s of work.
    - Clarify 51105880899 queued about 8.6 min, about 70% of its 752 s.
  - A report entry on this ref records runner saturation as an observation with no in-repo change proposed (processing report line 2423).
- **Validate** used 30,263 slot-seconds over 5 runs.
  - 50962725394 was cancelled before its first step at 11,104 s, the same 185-minute pattern as the 12-22 window.
  - The 150-minute step deadline (#11536) is merged but not released, so this is handled under O1.
- **Implement** (issue 6919, 29,067 s) is handled under R1, because the cause cannot be seen yet.
- **Dropped:** Semble index cache restore was previously decided (rejected as unsafe deserialization, report lines 2299 and 2329). The validate deadline is already fixed on this ref (#11536).

## Cost Optimizations

**C1. Name the warning behind `consolidator_missing` on review runs that fail** (largest token sink: about 31.7M OpenRouter tokens)

- **Evidence.**
  - tele-funtoken `review_autofix` failed 17 of its runs, all at `review / codex-agent` › `Run reviewer models`. That is every review failure in the window, out of 339 review runs in all repos.
  - The 8 runs with logs (51045296952, 51045340191, 51100683127, 51105300295, 51068535121, 51074470871, 51056795429, 51073113507) used 31,707,557 OpenRouter tokens. That is 100% of tele-funtoken's total and 94.5% of the window's 33,545,983.
  - Per-run totals ranged from 340,028 to 9,831,075 tokens. The cache hit rate was between 0.488 and 0.911.
  - In 7 of the 8, both `z-ai/glm-5.3-flash` and `openai/gpt-6-luna` report `outcome=unavailable reason=consolidator_missing`. The eighth, 51056795429, reports `consolidator_disabled`.
  - Repeats: PR 6930 failed twice (51068535121, 51100683127), and PR 6932 failed three times (51073113507, 51105300295, and an earlier run).
  - Run 51073113507 had `or_usage_unavailable_calls=1`.
- **Root cause (not attributable yet).** `compute_reviewer_findings` sets `consolidator_missing` when any of 6 warnings fires (`scripts/review_findings_record.py:124-131`, `:688-690`): `issues_file_missing`, `issues_file_no_blocks`, `issues_file_refused`, `issues_file_oversized`, `consolidator_parse_failed` or `issues_truncated`. `emit_reviewer_findings_lines` (`:793-800`) prints only the reason. A consolidator timeout, a parse failure and an output cap therefore all look identical. (Inference: the 300 s consolidator timeout recorded in a binance log summary is a candidate cause, but there is no evidence for it.)
- **Exact change.** This is log-only.
  - In `compute_reviewer_findings`, record which warnings fired. All values come from the fixed allowlist, so no free text reaches the log.
    ```python
    	if missing_warnings and not clean_round:
    		result["reason"] = "consolidator_missing"
    		# Refs wfopt-2026-12-22-2 C1: which allowlisted missing-findings warning(s) fired.
    		result["missing_warnings"] = sorted(missing_warnings)
    		return result
    ```
  - In `emit_reviewer_findings_lines`, after the `flagged_by_missing` tail:
    ```python
    			missing_warning_codes = findings.get("missing_warnings")
    			if findings["reason"] == "consolidator_missing" and missing_warning_codes:
    				tail += " warnings=" + "+".join(missing_warning_codes)
    ```
  - In the same PR, extend `REVIEWER_FINDINGS_LINE` (`scripts/collect_workflow_logs.py:155-161`) with an optional `(?: warnings=([a-z_+]{1,200}))?` after `reason=`. The match is a `fullmatch`, so without this the new tail would stop the line from being parsed.
- **Estimated savings.** None directly. It decides whether the fix is a longer consolidator timeout, a parse fix or an output-cap raise. Each of those would recover a review result worth about 1–10M tokens per run instead of discarding it.
- **Quality risk.** None. The change is log-only and adds no API calls.

Finding check: new — the processing report has no verdict on `consolidator_missing` detail. The six-warning collapse is still at `review_findings_record.py:688-690`, and the emitter at `:793-800` prints no warning code.

**C2. Log the heal-intake prompt size** (second-largest cost: $16.15, 50.5% of Claude spend)

- **Evidence.**
  - Run 51104573774, coding-workflows `Workflow Failure Heal Intake` (414 s, triggered by `repository_dispatch`, heal queue issue 7964).
  - It made 2 Claude calls over 10 turns, for $16.146395.
  - Tokens: 1,930,852 cache-write and 70,948 cache-read, so `claude_cache_hit_rate` was 0.035. That is about 200k prompt tokens per turn, almost all written fresh.
  - By contrast, implement ran at 0.984 and the binance review at 0.508.
  - This window's 0.035 is worse than the 0.801 that the 12-22 report recorded for heal run 50932704111. The fresh cache writes suggest the prompt prefix changes between calls (inference).
- **Root cause.** `scripts/workflow_failure_heal_intake.sh` builds `PROMPT_FILE` but logs no size. `prompt_bytes` returns no match in that file.
- **Exact change.** Apply the single `WORKFLOW_HEAL prompt_bytes=… logs_bytes=… runs=… kind=…` line from 12-22 C1, placed after `} > "${PROMPT_FILE}"`. It reuses the existing `log()` prefix and makes zero API calls.
- **Estimated savings.** Indirect. Bringing heal calls down to implement-level cache reuse would save about $10–15 per heal intake (inference).
- **Quality risk.** None; the change is log-only.

Finding check: new — no processing-report verdict on heal-intake prompt size (the 12-22 C1 entry is not yet processed). `prompt_bytes` is still absent from `scripts/workflow_failure_heal_intake.sh`.

**Semble / Serena assessment (no separate change):**
- **Semble on review is clean but expensive to start.**
  - 14 queries returned 418,641 bytes (about 29.9 KB per query) from 88 sources, with `static_dup_bytes_total=0` and `echo_lines_dropped=0`. So Semble is not adding duplicate context.
  - Bootstrap took 1,017,305 ms over 14 bootstraps, about 72.7 s each, with 0 failed and 0 unused. That is about 7% of a 1,000 s review.
  - Its value cannot be judged, because 8 of the 14 queries fed review runs that failed under C1.
- **Implement: 870 runtime fallbacks and 0 queries** (see R3).
- **CI: 40 `contract-test` fallbacks** (10 runs × 4). These are expected noise and already separated in the counters.
- **Serena:** 0 queries and 0 probes. The 2 fallbacks (validate 51041713429) are all `disabled`, so `serena_fallbacks_excluding_disabled=0`. It is inactive.

## Reliability Improvements

**R1. Emit one structured terminal line when implement fails** (2 of 2 implement failures, 22,991 s, no classifiable cause)

- **Failure evidence.**
  - tele-funtoken `AI Implement [issue:6919]` 50989835192 failed after 10,845 s and 51017257622 after 12,146 s, both at `implement / implement` › `Run Codex implementation`.
  - Both report `claude_calls=0`, `codex_calls=0` and `claude_cost_usd=0`. The third attempt, 51049390575, succeeded in 6,076 s for $7.10 (79 turns).
  - Both failed runs ran well past `EDITOR_MAX_WALL=7800` (`implement.yml:3406`). A wall-clock kill before the usage line was printed is plausible (inference).
- **Root cause category.** Missing diagnostics. `scripts/implement_step_run_codex_implementation.sh:1501-1517` picks one of 6 causes but stores it only in the prose `diag_reason`. It reaches the log only as `::error::${diag_reason}.` (`:1638`) and an issue comment. The collector has no token to classify.
- **Exact fix.** Log-only, placed before `:1638`. `IMPLEMENT_TERMINAL` has no matches in the repo, so the name is unique. Register the new prefix with an `agents.d/<pr>-implement-terminal.md` fragment under `<!-- agents: section="Stable log prefixes (contractual)" -->` (§25).
  ```bash
  # Refs wfopt-2026-12-22-2 R1: one greppable terminal reason per failed implement run.
  implement_terminal_reason=max_attempts
  if [ -f "${RUNTIME_DIR}/codex_request_user_input.flag" ]; then implement_terminal_reason=request_user_input
  elif [ -f "${RUNTIME_DIR}/codex_blocked.flag" ]; then implement_terminal_reason=blocked
  elif [ -f "${implement_prompt_too_long_flag:-}" ]; then
    implement_terminal_reason=prompt_too_long
    [ "${implement_prompt_too_long_resumed:-false}" = true ] && implement_terminal_reason=resumed_overflow
  elif [ -f "${RUNTIME_DIR}/codex_stuck_in_exploration.flag" ]; then implement_terminal_reason=stuck_exploration
  elif [ "${last_attempt_all_accounts_crashed}" = "true" ]; then implement_terminal_reason=all_accounts_crashed
  fi
  echo "IMPLEMENT_TERMINAL outcome=failed reason=${implement_terminal_reason} attempts=${attempt} max_attempts=${max_attempts} engine=$(printf '%s' "${implement_engine_name}" | tr -cd 'A-Za-z0-9_-') step_secs=${SECONDS}"
  ```
- **Expected reliability impact.** Every implement failure can be classified from the run row. It separates a wall-clock exit (raise or split the budget) from a stuck exploration loop (the plan is the problem). Fewer blind reruns like the three for #6919 should follow.
- **Rollback / fail-open.** It is one `echo` and changes no exit code. Reverting it is safe.

Finding check: new — no processing-report verdict on an implement terminal token. `implement_step_run_codex_implementation.sh:1501-1638` still emits only prose.

**R2. Give each check in `Verify trusted Telegram group pool support` its own reason token** (18 of 18 failures, 100%)

- **Failure evidence.**
  - tele-funtoken `AI TG Group Pool` failed every hourly run from 00:34 to 16:20Z at `model / analyze` › `Verify trusted Telegram group pool support`, mostly in 11–16 s.
  - Examples: 51107881090, 51093974194, 51080443102, 51067631966, 51056438179 (101 s) and 50998861903 (80 s).
  - Prior windows showed 31 of 31 failures (12-21) and 5 of 5 (12-22).
- **Root cause category.** Release lag plus a check that folds three conditions into one message.
  - The verify step (`.github/workflows/tg_group_pool.yml:183-193`) merges three checks into one `::error::`: SHA format, `HEAD != SUPPORT_SHA`, and missing `tg_group_pool.sh`.
  - The annotated-tag peel at `:130-166` (#11620) fixes the probable cause, a tag-object SHA against a commit checkout. But `changelog.d/11620-tg-group-pool-stable-tag-peel.md` is still unfolded, and the consumers run `c4f9904`.
- **Exact fix.** Replace the body of the verify step. The identifiers are step-local and new. The SHAs are public commit IDs.
  ```bash
          set -euo pipefail
          # Refs wfopt-2026-12-22-2 R2: one reason token per failed check.
          tg_verify_head="$(git -C .codex-workflow-src rev-parse HEAD 2>/dev/null || true)"
          tg_verify_reason=""
          if [[ ! "${SUPPORT_SHA}" =~ ^[0-9a-f]{40}$ ]]; then tg_verify_reason=support_sha_invalid
          elif [ "${tg_verify_head}" != "${SUPPORT_SHA}" ]; then tg_verify_reason=head_mismatch
          elif [ ! -f .codex-workflow-src/scripts/tg_group_pool.sh ]; then tg_verify_reason=helper_missing
          fi
          if [ -n "${tg_verify_reason}" ]; then
            echo "TG_GROUP_POOL_VERIFY outcome=fail reason=${tg_verify_reason} head=${tg_verify_head:-none} expected=${SUPPORT_SHA:-none}"
            echo "::error::Telegram group pool support checkout is not the approved commit (reason=${tg_verify_reason})."
            exit 1
          fi
  ```
  Register `TG_GROUP_POOL_VERIFY` with an `agents.d/` fragment (§25).
- **Expected reliability impact.** It confirms, on the first run after release, whether #11620 removed `head_mismatch`. If the streak continues, it names the check that still fails.
- **Rollback / fail-open.** The step still fails closed in the same three cases, so the security posture is unchanged.

Finding check: new — no verdict yet (12-21 R1 and 12-22 R3 are unprocessed). The single combined check is still at `tg_group_pool.yml:188-193`.

**R3. Carry `semble_fallback_reasons` into each run's `cost_telemetry`** (870 runtime fallbacks, all in implement)

- **Failure evidence.**
  - tele-funtoken implement runs 50989835192, 51017257622 and 51049390575 each logged `semble_runtime_fallbacks=290`, with `semble_query_calls=0` and `semble_bootstraps=0`.
  - That is 870 of the window's 870 runtime fallbacks, and 100% of `semble_fallbacks_excluding_disabled` outside CI.
  - This is a masked rollout problem rather than rare, healthy fail-open: 290 fallbacks per run with zero bootstraps.
- **Root cause category.** Telemetry plumbing.
  - `cost_audit.py` classifies reasons per run (`:1003`, `:1079`, and the per-run output at `:1312`).
  - But `build_run_cost_telemetry` (`:738-742`) copies only the scalar `RUN_COST_TELEMETRY_FIELDS`, so the collector's run rows (`collect_workflow_logs.py:2193-2207`) never see the reason or the 12-11 `cause=` field. It is not possible to tell whether the fallbacks come from the gated repair and diagnose callers or from an ungated one.
- **Exact fix.**
  ```python
      telemetry = {field: parsed[field] for field in RUN_COST_TELEMETRY_FIELDS}
      # Refs wfopt-2026-12-22-2 R3: per-run Semble fallback reason classes (bounded dict
      # from _bump_fallback_reason); kept outside the order-pinned tuple.
      telemetry["semble_fallback_reasons"] = dict(parsed.get("semble_fallback_reasons") or {})
  ```
  `aggregate_run_cost_telemetry` iterates only `AGGREGATABLE_COST_FIELDS`, so a dict key does not affect the aggregates.
- **Expected reliability impact.** In one window it shows which caller bypasses `semble_should_query`. That decides whether to extend the C2 gate or accept the fallbacks as fail-open noise.
- **Rollback / fail-open.** The key is additive. Consumers ignore unknown keys.

Finding check: recurring — 12-11 C2 ("implement Semble fallback stream and its cause") is recorded as applied (PR 11173, report line 2393), but this window still shows 3 × 290 runtime fallbacks. `build_run_cost_telemetry` at `cost_audit.py:740` still drops the reasons.

**Other reliability signals (no separate change):**
- **CI `Verify the final-CI merge ref is current`** failed 3 times in coding-workflows: 51016189762 (1,607 s), 51041011959 (633 s) and 51028137832 (566 s). The guard is working as designed: refs go stale during a 2,291 s p50 runner wait.
- **fbc_shutdown `tier1-*`** had 6 zero-second runs with no job at 00:36Z. All were `not_selected`, so they cost no log slots this window.
- **Single failures:** clarify `Resolve integration ref` (binance 50972156737) and `Security Audit (PR #11712)` (51020469207). There is not enough evidence to act on either.
- **Budget signals:** `BREAK_GLASS` = 0 and `CONTEXT_BUDGET_WARN` = 0 in every family, so there is no rubric or prompt-size pressure.

## AI Memory Health

**M1. Keep `miss_reason` and `records_considered` in the run-row `ai_memory` summary** (0 of 8 review retrieves hit)

- **Evidence.** `AI_MEMORY_TELEMETRY` appears on 12 deep-dive rows, with 11 retrieves in all.
  - **Implement** (50989835192, 51017257622, 51049390575): 3 of 3 retrieves hit, all `keyword_method=plain`, 269 tokens each, `push_retries_max=1`.
  - **Review** (the 8 runs under C1): 0 of 8 hit, all `keyword_method=llm`, 213 tokens each.
  - **Overall:** hit rate 27% (3 of 11) and 228 tokens on average. The budget is not shown in the run rows.
  - `fail_open: true` appears 16 times across 4 runs: validate 51041713429, and reviews 51045340191, 51105300295 and 51056795429, 4 each.
  - `disabled` and `unavailable` are 0 everywhere.
  - The llm-versus-plain split matches the review-versus-implement split, so the role and the keyword method cannot be told apart (inference).
- **Root cause.** `scripts/ai_memory.py:344-356` already emits `records_considered` and `miss_reason`. The collector's summary (`collect_workflow_logs.py:2567-2571`) keeps only selected-records counts and tokens, so a role with an empty store looks the same as a keyword mismatch.
- **Exact change.** In the retrieve branch, add two integer keys to `AI_MEMORY_SUMMARY_INT_KEYS` (`:242`), and add `records_considered` to the integer-validated keys at `:2490`:
  ```python
                  if payload["op"].startswith("retrieve"):
                      ...
                      # Refs wfopt-2026-12-22-2 M1: separate "nothing stored" from "nothing matched".
                      summary["retrieve_records_considered_sum"] += payload.get("records_considered", 0)
                      if payload.get("enabled") is not False and payload.get("miss_reason") == "no_eligible_records":
                          summary["retrieve_miss_no_eligible"] += 1
  ```
- **Expected impact.** It decides whether review memory needs seeding (`records_considered=0`) or keyword tuning (considered > 0 and selected = 0). Either way it is about 213 tokens per review spent with nothing returned.
- **Fail-open.** The keys are additive integers; a missing field counts as 0.

Finding check: new — `records_considered` emission was applied (report line 1951), but its aggregation into run rows has no verdict. `collect_workflow_logs.py:2567-2571` still drops both fields.

## GH API Call Audit

**G1. Give the review sweep's run steps an `id:` so `GH_PAT_STEP_CALLS` names them** (the hot spot is anonymous)

- **Evidence.**
  - Sweep 51103321012 logged `GH_PAT_BUDGET … calls_in_job=71 paginated_in_job=20 paginated_pages=22 calls_by_token=pat:64,github_token:7` and `GH_PAT_STEP_CALLS job=sweep top=__run_6:37,__run_3:19,__run_5:7,__run_4:5,__run_7:2`.
  - `__run_5:7` equals the 7 calls made with the job token. That matches "Re-run cancelled CI failed jobs once", the only step that uses `github.token` (`review_autofix_sweep.yml:1277-1279`).
  - So `__run_6` is very probably "Ensure the final CI run on reviewed PR heads" (`:1303-1356`), with 37 of 71 calls (52%). That attribution is an inference.
  - Only `provider_outage` has an `id:` (`:192`).
- **Root cause.** The counter keys by `GITHUB_ACTION` (`scripts/gh_helpers.sh:1111-1159`), which is `__run_N` for run steps without an `id`.
- **Exact change.** Add `id:` lines. They are new and unique, and the counter regex `[A-Za-z0-9_-]+` accepts them.
  - `enumerate_dispatch` (`:250`)
  - `heal_backfill` (`:1256`)
  - `ci_cancelled_rerun` (`:1275`)
  - `final_ci_sweep` (`:1303`)
  - `security_hold_sweep` (`:1358`)

  Step names, `if:` conditions and the job count do not change (§26).
- **Estimated reduction.** No calls are cut directly. It turns the 37-call hot spot into a named target. Batching `review_final_ci_sweep.sh`'s per-PR reads against the existing `FINAL_CI_SWEEP_PR_SNAPSHOT` is the likely next step (inference).

Finding check: new — no processing-report verdict on step ids for the sweep counter. Only `provider_outage` has an `id:` on this ref.

**Other API signals (no change):**
- **PAT headroom held:** `remaining` stayed between 3,776 and 4,827. No HTTP 429 or secondary rate limit appeared in any summary.
- **Judge jobs:** 51105234383 made 35 calls (`GH_PR_READ_CACHE hits=1 misses=3`), and 51105206808 made 33 (hits 1, misses 3). The PR read cache earlier got a "no change proposed" verdict (report line 2315). With 3 misses per job there is little to gain.
- **Merge train:** `file_list_fetches=0`, `active_listing_calls=0`. Healthy.
- **Auto-heal reconcile:** 51108235394 shows `listed=40 processed=20 skipped_budget=20`, about 0.35 s per item. `AUTO_HEAL_RECONCILE` has no source in this repo, so per-item batching could not be verified (data gap).

## Prompt Cache & Memory System

- **OpenRouter:** `cache_hit_rate_usage_available` 0.8146 with 0.9565 coverage; 27,159,087 tokens read from cache and 2,445,824 written. One call was usage-unavailable (51073113507).
  - Reviews with 2 calls ranged from 0.488 (51105300295) to 0.905 (51068535121). The low end shows cache fragmentation between reviewer models on the same PR (inference). It recurs on PR 6932, at 0.490 and then 0.488.
- **Claude:** `claude_cache_hit_rate` 0.8505 overall. By workflow:
  - implement 0.984
  - validate 0.853
  - binance review 0.508
  - clarify 0.274
  - heal intake 0.035
  - The heal intake is the outlier and the most expensive run; see C2.
- **Budget pressure:** `CONTEXT_BUDGET_WARN` = 0, so prompt growth is not yet eroding cache value.
- **Memory retrieval:** covered under M1 (27% hits; reviews 0 of 8).
- There is no separate recommendation here beyond C2 and M1.

## Orchestrator Health

**O1. Name the tracking issues behind `cycle_ambiguous` when the promote follower freezes** (it blocks every pending fix from releasing)

- **Evidence.**
  - Follower 51103451385 (16:01Z) and 51107789942 (16:19Z) both logged `PROMOTE_CANDIDATE_FOLLOW outcome=frozen protected=true` and `PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=cycle_ambiguous source=follower candidate=01e548482b55992cafb9126ea523c5625bdacc38`.
  - Meanwhile the consumers still run `c4f9904`, so the merged fixes #11620 (tg pool) and #11536 (validate deadline) stay unreleased. Their downstream symptoms this window:
    - tg pool: 18 of 18 failures (R2)
    - validate: 50962725394 cancelled at 11,104 s
  - The freeze's hard ceiling is `PROMOTE_CYCLE_FREEZE_HARD_MAX_SECS=345600` (4 days).
- **Root cause.**
  - `follow_find_cycle` (`scripts/promote_candidate_follow.sh:396-430`) counts the open labelled issues whose trusted, pinned marker names the candidate. When more than one matches, it returns `cycle_ambiguous`.
  - The skip line at `:700-701` then logs only `candidate=`. There is no hint of which tracking issues collide, which is unlike `comments_unavailable` (`tracking_issue=`) and `issues_truncated` (`labelled_issues=`).
- **Exact change.** Log-only, with zero extra API calls. `FOLLOW_CYCLE_MATCHED_ISSUES` has no matches in the repo, so the name is unique. Inside the loop, next to `tracking="${issue}"` (`:416`):
  ```bash
  			matches=$((matches + 1))
  			tracking="${issue}"
  			# Refs wfopt-2026-12-22-2 O1: remember every matching cycle for the ambiguity line.
  			FOLLOW_CYCLE_MATCHED_ISSUES="${FOLLOW_CYCLE_MATCHED_ISSUES:+${FOLLOW_CYCLE_MATCHED_ISSUES},}${issue}"
  ```
  - Reset `FOLLOW_CYCLE_MATCHED_ISSUES=""` at the `local issue_list …` line (`:388`).
  - Split `cycle_ambiguous` out of the case at `:700` into its own branch:
    ```bash
  		cycle_ambiguous)
  			follow_crash_skip cycle_ambiguous "candidate=${candidate}" "tracking_issues=${FOLLOW_CYCLE_MATCHED_ISSUES}"
  			return 0
  			;;
    ```
- **Observable indicators.**
  - Count of `reason=cycle_ambiguous` per day.
  - Age of the frozen candidate.
  - Number of unfolded `changelog.d/` fragments, which is the queue of unreleased fixes.
- **Fail-open.** The freeze decision does not change; only the log line grows.

Finding check: new — no processing-report verdict on `cycle_ambiguous` detail. `promote_candidate_follow.sh:700-701` still logs only `candidate=`.

**Other indicators (no separate change):**
- **Pollers:** `orchestrate_poll` completed 450 of 500 runs, with 50 cancelled (10%). p50 was 411 s and p95 1,750 s. Run 51104412539 was cancelled before its first step after 418 s.
- **Unblock judge:** item #6137 escalated to an operator (`stop=scope-blocked … reason=operator_escalated`, 51105389603).
- **Auto-heal reconcile:** 20 items are `in_progress`, 18 of them with `reason=human_review`, and 20 more were skipped for budget (51108235394). This is a human-review backlog.
- **Validate:** 51041713429 ended `needs_fixes` (cycle 1, 1 fix issue, self-heal 0/2) after 8,660 s.

## Pipeline Flow Bottlenecks

1. **Merge and release (largest end-to-end impact).** The promote freeze (O1) keeps fixes on main away from consumers. That turns already-fixed defects into repeated failures: tg pool 18 of 18, and validate cancellations at about 185 minutes.
2. **Queueing.** CI runner wait was p50 2,291 s and p95 14,823 s, and CI holds 87.5% of slot-seconds.
   - Review wait was p50 80 s and p95 1,181 s; implement wait p95 was 1,270 s.
   - Queueing dominates many short jobs: 6.5 min for a 3 s probe, 7.9 min for an 8 s lint.
   - A stale merge ref then fails CI 3 times at the freshness guard.
3. **Compute and retry inside review.** 17 tele-funtoken reviews failed after 528–1,951 s each, 17,712 s in total. PRs 6930 and 6932 re-entered review 2–3 times with no visible cause (C1).
4. **Implement.** Issue 6919 needed 3 runs and about 8.1 h. Two runs failed after more than 3 h each with no reason token or usage (R1, R3).
5. **Run-volume noise (observation).** 1,429 of 3,055 runs (47%) concluded `other` (mostly skipped). The largest families:
   - `check_failure_triage`: 315 of 315
   - `workflow_failure_heal`: 271 of 277
   - clarify: 196
   - `orchestrate_clarify_respond`: 188
   - implement: 168
   - plan: 167

   They take almost no runner time, but §26 notes that skipped runs still flood the queue and the API. Next step: compare the trigger filters of these families with their `if:` gates before proposing a change. No code was checked for this here.

The fixes, ordered by end-to-end impact: O1, C1, R1, R2, R3.

## Per-Repo Breakdown

### shubhodeep1/tele-funtoken-msg-scoring
- **Volume:** 828 runs, 40 failures (4.83%), 37 cancelled. p50 duration 10 s, p95 1,457 s.
- **Failures:** 18 tg pool verify, 17 `Run reviewer models`, 3 validate enforce, 2 implement.
- **Costs:** 31.7M OpenRouter tokens (all in failed reviews); Claude $8.16 ($7.10 of it the 6919 implement).
- **Top actions:**
  1. C1: add the `warnings=` detail to `consolidator_missing`.
     Finding check: new — `review_findings_record.py:688-690`/`:793-800` unchanged, no verdict.
  2. R2: add `TG_GROUP_POOL_VERIFY` reason tokens (with O1 to unblock the #11620 release).
     Finding check: new — `tg_group_pool.yml:188-193` still a combined check; 12-21/12-22 entries unprocessed.
  3. R1: add the `IMPLEMENT_TERMINAL` line.
     Finding check: new — `implement_step_run_codex_implementation.sh:1638` still prose-only.

### shubhodeep1/coding-workflows (truncated: 1,000 runs listed)
- **Volume:** 1,000 listed runs, 4 failures (3 CI merge-ref, 1 security audit), 34 cancelled. p95 duration 2,962 s.
- **Bottlenecks:** CI holds most of the runner slot-seconds and waits; review sweep top step `__run_6` (37 calls).
- **Costs:** Claude $16.94, of which $16.15 was heal intake 51104573774.
- **Top actions:**
  1. O1: name the `cycle_ambiguous` tracking issues.
     Finding check: new — `promote_candidate_follow.sh:700-701` logs only `candidate=`.
  2. C2: log the heal prompt size.
     Finding check: new — `prompt_bytes` absent from `workflow_failure_heal_intake.sh`; 12-22 C1 unprocessed.
  3. G1: add sweep step ids.
     Finding check: new — only `provider_outage` has an `id:` in `review_autofix_sweep.yml`.

### shubhodeep1/binance-blessings
- **Volume:** 710 runs, 1 failure (clarify `Resolve integration ref`, 50972156737). p95 duration 1,012 s.
- **Costs:** review 51104372486 cost $6.88 (Claude cache hit 0.508) plus 1.84M OpenRouter tokens (0.597).
- **Top action:**
  1. M1: carry the memory miss reasons, so review memory value can be judged across consumers.
     Finding check: new — `collect_workflow_logs.py:2567-2571` drops `miss_reason`/`records_considered`.

### shubhodeep1/fbc_shutdown
- 118 runs, with 6 zero-second `tier1-*` failures at 00:36Z (5.08%). Pollers complete in about 142–176 s.
- No new action this window. The selection of job-less runs for logs is under 12-22 R1 (unprocessed).

### shubhodeep1/fun-token-multi-chain
- 106 runs, 0 failures. Pollers take 473–509 s; Semble is lazy and unbootstrapped in the poller, which was previously decided (line 2213).
- No action.

### shubhodeep1/mongo-explorer
- 97 runs, 0 failures; security-hold sweep `dispatched=0`.
- No action.

### shubhodeep1/multi-user-ai-agent
- 98 runs, 0 failures. Run 51104274079 shows a possible runner reassignment (two runner names in one run).
- No action.

### shubhodeep1/bitsafe.io
- 98 runs, 0 failures, p50 240.5 s.
- No action.

## Metrics Appendix

**Runs and outcomes**

| Scope | Runs | Success | Failure | Cancelled | Other | Failure rate | p50 s | p95 s |
|---|---|---|---|---|---|---|---|---|
| All | 3,055 | 1,489 | 51 | 86 | 1,429 | 1.67% | 14 | 1,463 |
| tele-funtoken | 828 | 306 | 40 | 37 | 445 | 4.83% | 10 | 1,457 |
| coding-workflows (truncated) | 1,000 | 405 | 4 | 34 | 557 | 0.40% | 10 | 2,962 |
| binance-blessings | 710 | 287 | 1 | 7 | 415 | 0.14% | 9 | 1,012 |
| fbc_shutdown | 118 | 102 | 6 | 2 | 8 | 5.08% | 144 | 250 |
| fun-token-multi-chain | 106 | 100 | 0 | 2 | 4 | 0% | 428 | 528 |
| mongo-explorer | 97 | 96 | 0 | 1 | 0 | 0% | 153 | 665 |
| multi-user-ai-agent | 98 | 97 | 0 | 1 | 0 | 0% | 249 | 767 |
| bitsafe.io | 98 | 96 | 0 | 2 | 0 | 0% | 240.5 | 581 |

**Families with the most failures**

| Family | Runs | Failures | Rate | Step |
|---|---|---|---|---|
| tg_group_pool | 18 | 18 | 100% | Verify trusted Telegram group pool support |
| review_autofix | 339 | 17 | 5.0% | Run reviewer models |
| validate | 5 | 3 | 60% | Enforce validation outcome |
| ci | 73 | 3 | 4.1% | Verify the final-CI merge ref is current |
| implement | 195 | 2 | 1.0% | Run Codex implementation |
| tier1_* (6 families) | 6 | 6 | 100% | none (0 s, no job) |

**Runner slot-seconds and wait (sampled)**

| Family | Slot-seconds | Jobs | Wait p50 s | Wait p95 s |
|---|---|---|---|---|
| ci | 759,048 | 763 | 2,291 | 14,823 |
| orchestrate_poll | 34,173 | 150 | 0 | 0 |
| validate | 30,263 | 10 | 1 | 1 |
| implement | 21,568 | 6 | 47 | 1,270 |
| review_autofix | 15,307 | 170 | 80 | 1,181 |

**Cost and cache telemetry**

| Metric | Value |
|---|---|
| Claude cost / calls / turns | $31.98 / 15 / 118 |
| Claude cache read / write | 18,244,126 / 3,206,648 |
| `claude_cache_hit_rate` | 0.8505 |
| OpenRouter total / prompt / completion | 33,545,983 / 3,734,076 / 206,996 |
| OpenRouter cache read / write | 27,159,087 / 2,445,824 |
| `cache_hit_rate` | null (by design under partial usage) |
| `cache_hit_rate_usage_available` / coverage | 0.8146 / 0.9565 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` | 101,500 / 17,316,230 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Heal intake 51104573774 | $16.15, Claude cache hit 0.035 |
| tele-funtoken failed-review OpenRouter tokens | 31,707,557 (94.5% of all) |

**Semble / Serena / MCP**

| Metric | Value |
|---|---|
| Semble queries / bytes / sources | 15 / 424,780 (~28.3 KB per query) / 89 |
| Semble static dup bytes / echo lines dropped | 0 / 0 |
| Semble bootstraps / failed / unused / total ms | 15 / 0 / 0 / 1,075,746 (~71.7 s each) |
| Semble fallbacks: runtime / contract-test / excluding disabled | 870 (implement only) / 40 (CI) / 910 |
| Serena queries / response bytes / tool calls / ms | 0 / 0 / 0 / 0 |
| Serena fallbacks / excluding disabled | 2 (validate 51041713429) / 0 |
| Serena probes (per target) | probe_ok 0 / probe_failed 0 / probe_skipped 0 (no targets observed) |
| Other MCP servers observed | none |

**AI memory (deep-dive rows)**

| Metric | Value |
|---|---|
| Retrieves / hits / hit rate | 11 / 3 / 27% |
| Avg estimated tokens | 228 (implement 269, review 213) |
| keyword_method llm / plain / none | 8 / 3 / 0 |
| fail_open entries | 16 (4 runs × 4) |
| disabled / unavailable | 0 / 0 |
| push_retries_max | 1 |

**GH API**

| Run | Calls | Notes |
|---|---|---|
| Sweep 51103321012 | 71 (pat 64, github_token 7) | `__run_6:37` (final-CI sweep, inferred) |
| Judge 51105234383 / 51105206808 | 35 / 33 | PR read cache 1 hit, 3 misses |
| Review 51104372486 | 32 | PR read cache 2 hits, 3 misses; remaining 4,729 |
| HTTP 429 / secondary rate limit | 0 seen | |

**Findings check**

| Status | Count |
|---|---|
| new | 7 (C1, C2, R1, R2, M1, G1, O1) |
| recurring | 1 (R3, against 12-11 C2, report line 2393) |
| reopened | 0 |
| unverified | 0 |
| dropped: already fixed on this ref | 2 (tg stable-tag peel #11620; validate 150-minute step deadline #11536; both await release, see O1) |
| dropped: previously decided | 2 (Semble index cache restore, lines 2299/2329; poller `SEMBLE_AVAILABLE=false` under lazy mode, line 2213) |

**Data gaps**
- The run-logs directory is not mounted, so no deep-dive step logs could be read.
- coding-workflows is truncated at 1,000 runs.
- `analysis/recommendation-processing-report.md` was readable, but has no verdicts for the 12-20, 12-21 and 12-22 docs.
- The `AUTO_HEAL_RECONCILE` source is not in this repo.
- `__run_6` is mapped to its step by inference only.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 8 of 339 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 8.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| No REVIEWER_FINDINGS lines in the window | - | - | - | - | - |
