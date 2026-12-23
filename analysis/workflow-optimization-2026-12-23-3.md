<!-- workflow-log-analysis: window_start=2026-12-23T15:24:02Z window_end=2026-12-23T19:27:28Z run=51418755425 -->
## Executive Summary

- **Stable promotion is frozen, so fixes already on `main` don't reach consumers. This is the top reliability issue.** Two runs in `coding-workflows` show it: the follower logged `PROMOTE_CANDIDATE_FOLLOW outcome=frozen protected=true` (51417023788, 51416979560), and the cycle-retry run 51415958192 logged `PROMOTE_CYCLE_PENDING_FIXES count=118`. The cycle-finish run 51390681935 failed in "Run the promote cycle" after 6s. All consumers run `coding-workflows@194b6045` (v1.48.4), and `changelog.d/` still holds 229 unreleased fragments. One of them, `11620-tg-group-pool-stable-tag-peel.md`, says the `tg_group_pool.yml` fix stops "Verify trusted Telegram group pool support" from failing every scheduled run. That step failed in all 4 of this window's tele-funtoken runs (`tg_group_pool` failure rate 100%). Impact: removes 4 of the 18 failures (22%) once v1.48.5+ ships. Confidence: high that the fix is unreleased; medium that #11620 causes these 4 failures, because the deep-dive logs were not mounted.
- **The heal-intake Claude call is the largest cost outlier.** One run, 51415629344 (Workflow Failure Heal Intake), cost **$15.45 for 2 calls and 6 turns**. That is 24.6% of the window's $62.74 Claude spend, with a cache hit of 0.509 and 1.87M cache-write tokens. Review costs about $2.04 per call and implement about $3.69. The `WORKFLOW_HEAL prompt_bytes=` line exists (12-22 C1), but no collector reads it, so the driver can't be attributed. Confidence: high on cost, low on cause.
- **Merge the two hourly consumer sweep jobs into one.** In `workflow-templates/ai-review.yml`, `security-hold-sweep` runs as a separate `needs:` job after `provider-outage-resume`, with identical permissions. Both jobs wait for a GitHub-hosted runner: 57–94s for the probe (51417684121, 51417504252, 51417722747) and then 38–79s for the sweep (51417455355, 51417923147). Each does about 1s of work. Merging them saves up to 168 job starts a day across 7 consumers and one queue wait per tick. Confidence: high.
- **Two telemetry defects hide real signals.**
  - Every observed tele-funtoken memory force-tick call failed open (16 events in 4 runs), and none carries the `stderr_category` the collector already reads (`scripts/memory_helpers.sh`).
  - 36 of the 45 Semble fallbacks counted as `semble_fallbacks_excluding_disabled` are synthetic CI contract-test events, bucketed as reason `unknown` (`scripts/cost_audit.py` lines 1077–1083).
  - Confidence: high (verified in code).
- **The merge-lease tick makes 2 REST calls per base,** and one of them repeats data the tick already holds in its `matching-refs` listing (`scripts/review_merge_train.sh` line 2709 → `scripts/pr_checks_lib.sh::_merge_lease_read` line 5670). In tele-funtoken the tick scanned 9 bases in 19s (51418290038). Impact: about 33% fewer lease-tick calls. Confidence: medium.
- **Data gaps:** `coverage.repositories_failed` and `coverage.repositories_truncated` are both empty. However, the run-logs directory (`/home/runner/work/_temp/workflow-log-output`) was **not mounted**. All evidence below comes from `analysis_context.json` (cost telemetry, `failure_point`, `log_summary`), not from step logs.

## Speed Optimizations

**S1 — Merge `security-hold-sweep` into the `provider-outage-resume` job (critical path for hourly consumer sweeps)**
- **Evidence:**
  - Consumer "AI Review" schedule runs spend most of their time waiting for a hosted runner:

    | Run | Repo | Job | Total | Queue wait |
    |---|---|---|---|---|
    | 51417684121 | fbc_shutdown | provider-outage-resume | 104s | ~57s |
    | 51417504252 | binance-blessings | provider-outage-resume | 108s | ~94s |
    | 51417722747 | multi-user-ai-agent | provider-outage-resume | 105s | ~91s |
    | 51417153944 | fun-token | provider-outage-resume | 227s | ~83s |
    | 51417056384 | tele-funtoken | provider-outage-resume | 275s | ~71s |
    | 51417923147 | bitsafe.io | security-hold-sweep | 163s | ~79s ("All GitHub-hosted runners with label [ubuntu-26.04] are busy") |
    | 51417455355 | mongo-explorer | security-hold-sweep | 232s | ~38s |

  - The real work is short: the sweep logs `SECURITY_HOLD_SWEEP outcome=complete dispatched=0` in about 1s, and the probe logs `PROVIDER_OUTAGE op=sweep outcome=idle` in 0.5–2s.
- **Root cause:**
  - `workflow-templates/ai-review.yml` lines 97–135 define `security-hold-sweep` with `needs: provider-outage-resume`. Both jobs have the same `permissions` (actions: write, contents: read, pull-requests: read, issues: write), the same `runs-on` expression and the same `ref: stable` checkout.
  - Two jobs in series means two runner acquisitions and two queue waits per tick.
  - The comment in the template already says the hourly burst "waited up to 20 min".
- **Exact change:**
  - Keep the `provider-outage-resume` job id, its `paused` output and its concurrency group.
  - Widen its `if` to `github.event_name == 'schedule' && (vars.PROVIDER_OUTAGE_RESUME_ENABLED != 'false' || vars.SINGLE_ISSUE_SECURITY_PASS_ENABLED == 'true')`.
  - Put the existing `if` gate on the probe step.
  - Add the sweep as a final step that reuses the one checkout:
  ```yaml
      - name: Provider outage probe and resume
        id: provider_outage
        if: ${{ vars.PROVIDER_OUTAGE_RESUME_ENABLED != 'false' }}
        # ... unchanged ...
      # Folded from the former security-hold-sweep job (§26): same permissions,
      # same runner, one queue wait. A failed/skipped probe leaves `paused`
      # empty, so the sweep still runs (fail-open, as before).
      - name: Re-dispatch stale security holds
        if: ${{ !cancelled() && vars.SINGLE_ISSUE_SECURITY_PASS_ENABLED == 'true' && steps.provider_outage.outputs.paused != 'true' }}
        env:
          GH_TOKEN: ${{ github.token }}
          SECURITY_HOLD_FINDING_AUTHOR_TOKEN: ${{ secrets.GH_PAT }}
          SECURITY_HOLD_SWEEP_TOKEN_MODE: actions_token
          REPOSITORY: ${{ github.repository }}
          SINGLE_ISSUE_SECURITY_PASS_ENABLED: ${{ vars.SINGLE_ISSUE_SECURITY_PASS_ENABLED || 'false' }}
          SECURITY_PASS_FOLLOWUP_STALE_HOURS: ${{ vars.SECURITY_PASS_FOLLOWUP_STALE_HOURS || '24' }}
          SECURITY_HOLD_REVIEW_WORKFLOW: ai-review.yml
        run: PYTHONDONTWRITEBYTECODE=1 python3 .provider-outage-support/scripts/review_security_hold_sweep.py
  ```
  - Update `tests/test_review_security_hold_sweep.py`, `tests/test_review_autofix_provider_outage_contract.py` and `tests/test_pipeline_runs_on_switch.py` in the same PR. A search found no log parser or heal rule that cites the `security-hold-sweep` job id, only tests and docs.
  - Jobs per scheduled tick go from 3 to 2 (backfill plus the merged job).
- **Estimated savings:** one runner slot and one queue wait (38–79s observed) per consumer per hour. That is up to 7 × 24 = 168 fewer job starts a day for consumers with `SINGLE_ISSUE_SECURITY_PASS_ENABLED=true`, and less hourly burst pressure on the shared pool (§26).
- **Risk:** low.
  - The sweep now shares the probe job's `cancel-in-progress: false` concurrency group, which serializes it hourly. That is acceptable for a state-writing job.
  - Rollback is a revert of the template.
- **Finding check:** new — no row in `analysis/recommendation-processing-report.md` covers merging the sweep jobs. The closest is the 12-12 "Observations (runner saturation…)" row (line 2426), rejected because that doc proposed no in-repo change; this item does. The cause is present at `workflow-templates/ai-review.yml:97-106`.

**S2 — Add a per-stage timing line to validate (diagnostic; validate is the slowest AI family)**
- **Evidence:**
  - `validate` runs average 3,050s (p95 3,321s).
  - In tele-funtoken run 51393089831 (AI Validate [tracking:6790]), job `validate / validate` ran 2,822s, but Claude ran only 52s (`claude_duration_ms=52259`, 11 turns) and the Semble bootstrap 56s. About 45 minutes are unaccounted for.
  - Run 51388987128 ran 3,361s with zero model calls.
  - Run 51370987674 ran 2,964s; its log was not selected.
- **Root cause (inference):** most of the wall time is outside the model, probably in consumer test or harness stages. A search of `scripts/validate_driver.sh` found no structured per-stage elapsed line, so analysts can't attribute the time.
- **Exact change:** in `scripts/validate_driver.sh`, emit `VALIDATE_STAGE stage=<setup|tests|model|report> elapsed_s=<n> outcome=<ok|fail|skip>` once per stage. Use fixed tokens only and log nothing else. Optionally, let `scripts/collect_workflow_logs.py` pass a bounded `validate_stages` map through to the run row.
- **Estimated savings:** none directly. It makes the ~45 minutes of non-model time in each validate run attributable, so a targeted fix can follow. Under §26 it adds no jobs.
- **Risk:** very low (log line only).
- **Finding check:** new — no processing-report row covers validate stage timing (searched for "validate.*timing"). The cause, no stage line, was confirmed by searching `scripts/validate_driver.sh`.

## Cost Optimizations

**C1 — Attribute the heal-intake cost outlier by passing the heal prompt-size line through the collector**
- **Evidence:**
  - coding-workflows run 51415629344 (Workflow Failure Heal Intake): `claude_calls=2`, `num_turns=6`, `claude_cost_usd=15.45`, `cache_write=1,871,580`, `cache_read=1,940,510`, `claude_cache_hit_rate=0.509`, `output_tokens=4,632`.
  - That one run is 24.6% of all Claude spend in the window ($62.74).
  - About 140k characters of that step's log were truncated in the summary, so the existing `WORKFLOW_HEAL prompt_bytes=… logs_bytes=… runs=… kind=…` line (`scripts/workflow_failure_heal_intake.sh:5372`) was not visible.
- **Root cause (inference):** about 935k cache-write tokens per call over only 3 turns per call means each turn carries a very large context. The per-run log cap (`WORKFLOW_HEAL_MAX_RUN_LOG_BYTES` default 60,000) doesn't explain it on its own. The cause is either the number of runs included, linked-run logs, or large file reads by tools. `scripts/collect_workflow_logs.py` has no reader for `prompt_bytes` (search returned no matches), so this can't be told apart across runs.
- **Exact change:** in `scripts/collect_workflow_logs.py`, parse the `WORKFLOW_HEAL prompt_bytes=<n|unknown> logs_bytes=<n|unknown> runs=<n> kind=<token>` line into a bounded `heal_prompt` run-row object, using an allowlist of keys. Pass it through `scripts/analyze_workflow_logs.py` the same way as `implement_commit` (PR 11624). If the next window shows `prompt_bytes` above 400 KB, a follow-up can lower `WORKFLOW_HEAL_MAX_RUN_LOG_BYTES` or the runs included. That follow-up is not part of this item.
- **Estimated savings:** indirect. If the prompt turns out to drive the cost, halving the heal context would save about $7 per heal run; the share of runs that need it is unknown.
- **Quality risk:** none (collector-only).
- **Finding check:** new — the 12-22 C1 row (report line 2474) applied the emitter `WORKFLOW_HEAL prompt_bytes=` (PR 11749). The reader in the collector was never added (no match in `scripts/collect_workflow_logs.py`), and this window has a $15.45 run that it would explain.

**Semble / Serena effectiveness (no separate item)**
- Semble ran 8 queries returning 282,702 bytes (about 35.3 KB per query, 49 sources, `static_dup_bytes=0`).
  - All 8 bootstraps were used (`semble_bootstraps_unused=0`), so Semble adds no duplicate context.
  - Bootstrap time is high: 484s in total. tele-funtoken averages 75s per bootstrap (451,384 ms / 6) and coding-workflows 16s (32,741 ms / 2).
  - A Semble index cache was previously rejected (see dropped findings).
- Serena is disabled. There were 0 queries and 2 `disabled` fallbacks (validate run 51393089831), so it adds no cost.
- There were 0 `CONTEXT_BUDGET_WARN` and 0 `BREAK_GLASS` events.

## Reliability Improvements

**R1 — The `tg_group_pool` failures (4 of 4) are a known, already-fixed bug held back by the frozen stable promotion**
- **Failure evidence:**
  - tele-funtoken "AI TG Group Pool" failed 4 times (51380017687, 51392493976, 51405415622, 51417054375). Each run lasted 12–14s and failed in job `model / analyze`, step "Verify trusted Telegram group pool support" (0s).
  - Consumers are pinned to `194b6045` ("chore: assemble changelog fragments for v1.48.4"), per the log summaries of 51418917066, 51418725006 and others.
  - These fragments are still unreleased in `changelog.d/`:
    - `11620-tg-group-pool-stable-tag-peel.md`: "now peels the annotated `stable` tag … so the 'Verify trusted Telegram group pool support' step no longer fails every scheduled run".
    - `11679-tg-group-pool-verify-reason.md`.
    - `wfopt-2026-12-22-tg-pool-support-verify-reason.md`.
  - Promotion is stuck. The follower logged `PROMOTE_CANDIDATE_FOLLOW outcome=frozen protected=true` (51417023788, 51416979560), cycle-retry 51415958192 logged `PROMOTE_CYCLE_PENDING_FIXES count=118`, and cycle-finish 51390681935 (`[gate:51365281377]`) failed in "Run the promote cycle".
- **Root cause category:** release pipeline. Fixes are merged but not promoted.
- **Inference:** an un-peeled annotated tag object SHA does not equal the checked-out commit's `HEAD`, which is the `head_mismatch` branch of the verify step (`.github/workflows/tg_group_pool.yml:196`). The reason token that would confirm this is itself unreleased.
- **Exact fix:**
  1. Unblock the promote cycle. Next collection step: read the `PROMOTE_CYCLE_FINISH outcome=` line of run 51390681935 (`scripts/promote_main_cycle.sh:3080-3164` emits one on every path).
  2. Add the freeze age to the plain `frozen` follower line. Today `scripts/promote_candidate_follow.sh:1084-1088` sets `ACTION=frozen` and emits no `age_secs`; only `frozen_extended` carries it, via `EXTEND_OUT` at line 1109. Additive change:
  ```bash
  # in the else-branch at line 1086 (fresh/unparsable freeze)
  ACTION=frozen
  FOLLOW_FROZEN_AGE_OUT="age_secs=${FREEZE_AGE:-unknown}"
  ...
  # line 1108-1109
  EXTEND_OUT=""
  [ "${ACTION}" != "frozen_extended" ] || EXTEND_OUT="${FOLLOW_EXTEND_FIELDS}"
  [ "${ACTION}" != "frozen" ] || EXTEND_OUT="${FOLLOW_FROZEN_AGE_OUT:-}"
  ```
  `age_secs=` is already documented as an optional field at line 114, so the line format is unchanged. `FOLLOW_FROZEN_AGE_OUT` is a new, unique identifier (searched `scripts/`).
- **Expected impact:** once promoted, `tg_group_pool` should go from 100% failure to 0%, removing 4 of the 18 failures (22%) and the heal or alert churn they trigger. The age field shows how close a freeze is to `PROMOTE_CYCLE_FREEZE_MAX_SECS`/`IDLE_SECS` without a deep log read.
- **Rollback / fail-open:** the log change is additive. Promotion keeps its existing gates.
- **Finding check:** recurring — the report marks 12-21 R1 (verify reason tokens, PR 11694) and 12-22 R3 (PR 11777) `applied`, and lists "tg stable-tag peel #11620" as `already-implemented` (line 2464). Yet this window still shows 4 of 4 failures at the same step, because the fixes are not on the consumers' stable pin.

**R2 — Add `stderr_category` to every force-tick fail-open telemetry line**
- **Failure evidence:** every deep-dived tele-funtoken run that used force-tick memory failed open on both get and put:
  - validate 51393089831: `fail_open_ops {force-tick-get:2, force-tick-put:2}`
  - validate 51388987128: same
  - review/conflict-resolver 51378404262: same
  - implement 51395134854: same
  - That is 16 fail-opens. coding-workflows runs (51369138618, 51382417017) had none for force-tick.
  - No run row has `fail_open_stderr_categories`.
- **Root cause category:** masked fail-open; observability gap.
  - `scripts/memory_helpers.sh` emits the same `{"op":"force-tick-get","ok":false,"fail_open":true,"source":"shell"}` on 4 different paths in get (lines 858, 873, 888, 913: unknown arg, remote URL, clone, decode) and at least 4 in put (lines 969, 984, 991, 1004).
  - The collector already counts `payload["stderr_category"]` (`scripts/collect_workflow_logs.py:3013-3015`), but these emitters never set it.
  - Inference: both get and put fail, and only in the consumer, so `_memory_force_tick_remote_url` or the clone step is the likely failure (token or remote access in tele-funtoken).
- **Exact fix:** add a fixed token to each fail-open payload, for example `{"op":"force-tick-get","ok":false,"fail_open":true,"source":"shell","stderr_category":"clone_failed"}`. Use one of `unknown_arg|remote_url|ensure_branch|clone_failed|decode_failed|push_failed`, with no path or SHA. Fail-open behaviour stays the same.
- **Expected impact:** the next window can tell which force-tick path fails in tele-funtoken. Until it is fixed, force-tick cooldown and dedup are inactive there (inference), so duplicate orchestrator ticks are possible.
- **Rollback:** revert the payload keys. The collector already tolerates their absence.
- **Finding check:** new — the report's force-tick rows (lines 388, 697, 1255) cover dispatch and duplicate suppression, not fail-open reasons. The 2026-09 "AI Memory Health retry fields" rejection (line 1318) was for telemetry with no reader; here the reader exists (`fail_open_stderr_categories`, 12-14 M1 `applied`, line 2441) but gets no input.

**R3 — Stop counting contract-test Semble fallbacks as runtime signal**
- **Failure evidence:**
  - Summary: `semble_fallbacks=45`, `semble_contract_test_fallbacks=36`, `semble_runtime_fallbacks=9`, `semble_fallbacks_excluding_disabled=45`, `semble_fallback_reasons {unknown:36, binary-unavailable:9}`.
  - All 36 contract-test events come from `ci` runs: 4 each in 51383968924, 51375529785, 51396133813, 51368267753, 51382191046 and others.
- **Root cause category:** telemetry classification bug. In `scripts/cost_audit.py:1067-1083`, the contract-test and runtime split covers only the first two counters. `_bump_fallback_reason` and `semble_fallbacks_excluding_disabled` run for every fallback, so 80% of the "excluding disabled" count, the field meant to show real outages, is synthetic CI noise.
- **Exact fix:** in `scripts/cost_audit.py`, move the reason bump and the excluding-disabled increment into the runtime `else:` branch (line 1074), or bump `contract-test` as the reason class for contract-test lines. Mirror the change in the per-run aggregate. Update `tests/test_cost_audit_semble_metrics.py`.
- **Expected impact:** `semble_fallbacks_excluding_disabled` drops from 45 to 9 here and becomes a true runtime-health number. Reports and heal triggers stop reading CI contract tests as outages.
- **Rollback:** revert. The fields are additive and no names change.
- **Finding check:** new — the report marks the basic contract-test and runtime counter split `already-implemented` (for example lines 1843 and 2480), and 12-14 R3 (reason maps) `applied` (line 2438). This defect is in the later `semble_fallbacks_excluding_disabled` and reason-map code, which still mixes the two streams (verified at `scripts/cost_audit.py:1077-1083`).

**R4 — Implement still emits a stream of Semble `binary-unavailable` fallbacks: bucket the `cause=` field**
- **Failure evidence:** tele-funtoken implement 51395134854 (AI Implement [issue:7002], 3,407s) logged 9 runtime `binary-unavailable` fallbacks, with `semble_bootstraps=0` and `semble_query_calls=0`.
- **Root cause category:** partly fixed rollout.
  - `scripts/semble_helpers.sh:368/379` adds `cause=<…>` to the line, but `cost_audit._fallback_reason_class` (line 445) reads only `reason=`, so the cause never reaches the report.
  - Since `excluding_disabled` counted all 9, the cause was not `disabled`.
- **Exact fix:** in `scripts/cost_audit.py`, when `reason=binary-unavailable`, bucket `binary-unavailable:<cause>` under the existing `FALLBACK_REASON_KEY_CAP` and length bounds (or keep a parallel bounded `semble_fallback_causes` map). Pass it through the bounded run-row map from 12-21 C2.
- **Expected impact:** shows which implement call sites still query Semble when it isn't installed, so the `semble_should_query` gate can be extended to them. A gated query would save 9 fallback lines and their per-call probes per implement run.
- **Rollback:** revert the collector change.
- **Finding check:** recurring — the 12-11 C2 row (report line 2396, `applied`, PR 11173) added the `semble_should_query` gate and the `cause=` field. This window still shows 9 runtime `binary-unavailable` fallbacks in one implement run.

**R5 — Attribute reviewer `memory_limit` kills to a model in the collector**
- **Failure evidence:**
  - tele-funtoken "AI Review" 51382915419 failed in step "Run reviewer models" after 708s, with `root_failure_class=reviewers_failed` and `engine_attempts.reviewer.memory_limit=2`.
  - Before the panel died, the run had already paid for 161,674 OpenRouter cache-write tokens (`cache_hit_rate_usage_available=0.0`).
- **Root cause category:** runtime resource limit. The cap is enforced by `scripts/review_run_reviewers.sh:4766-4775`, with `REVIEWER_MAX_RSS_MB` default 6000. `REVIEWER_ATTEMPT_RESULT` (line 4406) carries `model=`, but `engine_attempts` keeps only the failure class, so the model that hit the cap can't be named.
- **Exact fix:** in `scripts/collect_workflow_logs.py`, for `failure_class=memory_limit`, record a bounded `{model: count}` under `engine_attempts.reviewer_memory_limit_models`, with a key cap like the existing maps.
- **Expected impact:** low volume (1 run), but it decides between swapping a model slot and raising the RSS cap.
- **Rollback:** collector-only.
- **Finding check:** new — 12-14 R2 (`engine_attempts`, line 2437) is `applied` but keeps no model, and no row covers model attribution for `memory_limit`.

## AI Memory Health

- **Coverage:** 10 deep-dived runs carried `AI_MEMORY_TELEMETRY` summaries.
- **Retrieve:** 8 retrieves, 3 hits (37.5%): 51369138618 (coding-workflows PR 11799, 1,398 tokens), 51382417017 (coding-workflows PR 11582, 1,400 tokens) and 51395134854 (tele implement, 351 tokens).
  - The 5 zero-record retrieves were all tele-funtoken review runs (51378404262, 51382915419, 51372347595, 51374376872, 51369014626). Each cost 323 tokens.
  - `estimated_tokens` sum is 4,764, about 596 per retrieve. The retrieve budget was not in the telemetry (data gap).
  - `keyword_method`: llm 7, plain 1, none 0.
- **Fail-open:** 17 in total. 16 are force-tick (get 8, put 8) in 4 tele-funtoken runs, see R2. 1 is `write_lessons_learned` in 51382417017.
- **Disabled and unavailable:** none (`disabled=0`, `unavailable=0`).
- **Push retries:** `non_fast_forward` happened 19 times. The maximum per run was 3 (51393089831) and 2 in several others (51369138618, 51395134854, 51388987128, 51382417017). This is expected contention on a shared branch; no run failed because of it.
- **Recommendations:** R2 is the only one.

## GH API Call Audit

- **Volume:** no HTTP 429 or secondary rate-limit events appear in any `log_summary`.
  - `GH_PAT_BUDGET` readings were healthy: `remaining=4826` (51416978125), 4845 (51416908035) and 3475 (51415545713, `calls_in_job=5`).
  - The merge-train scans logged `file_list_fetches` of 0–2 and `active_listing_calls=0`.
  - The unblock judge reused its own-PR lookup from cache (51415789984: `op=own_prs … reason=reused`).

**G1 — Reuse the tick's `matching-refs` listing in the merge-lease per-base read**
- **Evidence:**
  - tele-funtoken 51418290038: `MERGE_TRAIN_RELEASE_SUMMARY … elapsed_ms=19035` across 9 bases (`main` plus 8 `orchestrator/project-*`). Each tick took about 1.0–1.9s per base and every one ended `outcome=no_waiter reason=lease_free waiters=0`.
  - coding-workflows 51418890093 took `elapsed_ms=17345`.
- **Root cause:**
  - `scripts/review_merge_train.sh:2709` fetches `repos/<repo>/git/matching-refs/<prefix>`, which already returns every lease ref's `object.sha`.
  - For each base, `_merge_lease_read` (`scripts/pr_checks_lib.sh:5670`) re-fetches `matching-refs/<lease_ref>` for that one base, then `git/commits/<sha>` (line 5677).
  - That is 1 + 2N calls per tick, where N calls are redundant.
- **Exact change:** add an optional seeded SHA to `_merge_lease_read`. When the tick loop passes the SHA from `tick_refs_json` (for example through `_MT_LEASE_TICK_SHA`, after checking the name is unused), skip the line-5670 fetch. Other callers keep the current path. Commit-message reads stay per base; batching those through aliased GraphQL `object(oid:)` is a possible follow-up.
- **Estimated reduction:** 9 of the 19 REST calls per tele-funtoken tick (about 47%), across every cancel-on-close, merge-train and poll tick in all 8 repos. Latency improves by about 0.4s per base (inference).
- **Rate-limit risk reduction:** low to moderate. There is no current 429 pressure.
- **Finding check:** new — no report row mentions `_merge_lease_read` or per-base `matching-refs`. The closest, AUD-001 (line 2415, lease scan rotation), is unrelated. The cause is present at `scripts/pr_checks_lib.sh:5670`.

## Prompt Cache & Memory System

- **Cache hit rates:**
  - `cache_hit_rate` (combined) is null. OpenRouter `cache_hit_rate_usage_available` is **0.844** with coverage 0.895 (17 of 19 calls reported usage), and Claude `claude_cache_hit_rate` is **0.906**.
  - By family: review_autofix 0.914 (Claude) and 0.844 (OpenRouter); implement 0.982; validate 0.844; **workflow_failure_heal_intake 0.509**, the outlier (see C1).
- **Cache fragmentation signals:**
  - Run 51382915419 wrote 161,674 tokens to cache and got no read before the panel failed (`usage_available` hit 0.0), see R5.
  - Run 51374376872 had the lowest review hit rate in the window: 0.725 overall and 0.798 for Claude, with 999,160 Claude cache-write tokens over 27 turns. Inference: a round-1 re-review with new context. No separate action is proposed.
  - `CONTEXT_BUDGET_WARN` count is 0, so prompt growth is not yet eroding cache value.
- **Memory retrieval:** see AI Memory Health. The tele-funtoken review-role retrieves returned 0 records 5 times out of 5 (about 1,615 tokens in empty headers). That cost is negligible.
- **Recommendations:** C1, R5 and R2 cover this section; nothing new is proposed.

## Orchestrator Health

- **Stall indicator:** the promote freeze (R1). Indicators to track: `PROMOTE_CYCLE_PENDING_FIXES count` (118 now), `PROMOTE_CANDIDATE_FOLLOW outcome=frozen` with `age_secs` (once R1 lands), and the number of `changelog.d/*.md` fragments (229).
- **Unblock judge:** 51415789984 (binance-blessings #940) escalated correctly: `outcome=skip reason=operator_escalated`, `ref=SOLANA_OFT_RECORDED_TRANSFER_UNSET_OPERATOR_STEP`. All 13 Claude pool accounts were `allowed`, with peak `five_hour=0.52`.
- **Conflict resolver:** tele PR 6983 (51378404262) ended `exit_class=provenance rc=1` after 1,478s and a successful Claude call (55 turns, $1.23). There was one occurrence in the window, and 12-21 R2 `head=/base=` tokens already ship (PR 11698), so no new action.
- **Validate loop:** tracking:6790 failed twice (51370987674, 51393089831), with `cycle=3 raw_status=needs_fixes fix_issues=1 self_heal_attempt=0/2`. Tracking:6772 passed (51388987128). See S2 for the wall time.
- **Poll cancellations:** `orchestrate_poll` had 23 of 141 runs cancelled, consistent with concurrency coalescing. Tele 51416498861 shows `cancelled_before_first_step` after 753s.
- **Recommendations:** none new beyond R1 and R2.

## Pipeline Flow Bottlenecks

| Stage | Dominant overhead | Evidence |
|---|---|---|
| CI (coding-workflows) | Queueing | `runner_wait` p50 **1,714s** and p95 5,324s (n=8). 334 jobs and 222,191 slot-seconds in 8 runs. Run durations 4,968–6,760s (51368267753, 51382191046, 51383968924). |
| review/autofix | Compute and queueing | p50 235s, p95 3,280s. `runner_wait` p50 24s, p95 275s. `post-merge-validate-dispatch` waited about 4m20s for a no-op (51416908035). |
| validate | Non-model compute | 2,822–3,361s per run with ≤52s of model time (S2). |
| Hourly consumer sweeps | Queueing (2 waits per tick) | S1. |
| Release (promote) | Blocked | R1. |
| Retry/merge | Low | 0 HTTP 429s; merge lease `no_waiter` on every base. |

- **CI failures** (coding-workflows):
  - Real test failures: `tests/test_update_workflows_resend_branch.py` (51375529785, shard 25, 1,471s), `tests/test_orchestrate_poll_process.py` (51396133813) and "Orchestrate poll process unit tests" (51383968924, 718s).
  - Stale-ref guards: "Verify the final-CI merge ref is current" in 51368596094 and 51412989732. This guard is intended to fail closed and already logs `CI_FINAL_MERGE_REF outcome=`.
  - One checkout flake (51387619010, 42s).
- **Order by end-to-end impact:**
  1. R1: unblocks consumer fixes.
  2. S1: hourly queue pressure across 7 repos.
  3. S2: validate wall time.
  4. G1.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Runs:** 944 (293 success, 8 failure, 39 cancelled); p95 1,649s.
- **Top bottleneck:** CI queueing (`runner_wait` p50 1,714s).
- **Failures:** CI 6 of the 8 (above), runner env gap 51384871907 ("Scan do-runner job logs", 618s) and promote cycle-finish 51390681935.
- **Cost:** $24.16 Claude, of which $15.45 is the heal intake (C1); 6.6M OpenRouter tokens at a 0.892 hit rate.
- **Prioritized actions:**
  1. Unblock promotion and add `age_secs` on plain `frozen` (R1). Finding check: recurring — see R1 (report lines 2457, 2464, 2476).
  2. Collector passthrough of `WORKFLOW_HEAL prompt_bytes=` (C1). Finding check: new — see C1 (line 2474 covers the emitter only).
  3. Separate contract-test fallbacks in `cost_audit` (R3). Finding check: new — see R3.

### shubhodeep1/tele-funtoken-msg-scoring
- **Runs:** 689 (216 success, 10 failure, 14 cancelled); p95 1,287s.
- **Failures:**
  - `tg_group_pool` 4 of 4 (R1).
  - validate tracking:6790 ×2.
  - Resolver provenance (51378404262).
  - Reviewer `memory_limit` (51382915419).
  - 2 consumer-owned lint failures ("Run the app-parse guard on pull requests (#6990)", 51409984840 and 51413705950).
- **Cost:** $38.58 Claude (16 calls), 35.2M OpenRouter tokens at a 0.835 hit rate; Semble bootstrap averages 75s.
- **Prioritized actions:**
  1. Get #11620 to stable (R1). Finding check: recurring — see R1.
  2. Add `stderr_category` to the force-tick fail-opens (R2). Finding check: new — see R2.
  3. Model attribution for `memory_limit` (R5). Finding check: new — see R5.

### shubhodeep1/binance-blessings
- **Runs:** 140 (69 success, 0 failure, 3 cancelled); p95 1,138s.
- **Bottleneck:** hosted-runner queueing for the hourly probe (51417504252, about 94s).
- **Cost:** no model telemetry in sampled runs.
- **Actions** (only S1 applies):
  1. S1. Finding check: new — see S1.

### shubhodeep1/bitsafe.io
- **Runs:** 25 (25 success); p95 747s.
- **Bottleneck:** sweep queue wait of about 79s (51417923147).
- **Actions** (only S1 applies):
  1. S1. Finding check: new — see S1.

### shubhodeep1/fbc_shutdown
- **Runs:** 25 (25 success); p95 639s.
- **Bottleneck:** probe queue wait of about 57s (51417684121).
- **Actions** (only S1 applies):
  1. S1. Finding check: new — see S1.

### shubhodeep1/fun-token-multi-chain
- **Runs:** 26 (26 success); p95 636s.
- **Bottleneck:** probe queue wait of about 83s (51417153944).
- **Actions** (only S1 applies):
  1. S1. Finding check: new — see S1.

### shubhodeep1/mongo-explorer
- **Runs:** 25 (25 success); p95 647s.
- **Bottleneck:** sweep queue wait of about 38s (51417455355).
- **Actions** (only S1 applies):
  1. S1. Finding check: new — see S1.

### shubhodeep1/multi-user-ai-agent
- **Runs:** 25 (25 success); p95 778s.
- **Bottleneck:** probe queue wait of about 91s (51417722747).
- **Actions** (only S1 applies):
  1. S1. Finding check: new — see S1.

## Metrics Appendix

**Run counts and durations**

| Scope | Runs | Success | Failure | Cancelled | Other/skipped | Failure rate | p50 (s) | p95 (s) |
|---|---|---|---|---|---|---|---|---|
| All | 1,899 | 704 | 18 | 56 | 1,121 | 0.95% (2.5% of success+failure) | 8 | 1,359 |
| ci | 53 | 42 | 6 | 5 | 0 | 11.3% | 478 | 6,175 |
| review_autofix | 190 | 161 | 2 | 25 | 2 | 1.1% | 235 | 3,280 |
| validate | 3 | 1 | 2 | 0 | 0 | 66.7% | 2,964 | 3,321 |
| tg_group_pool | 4 | 0 | 4 | 0 | 0 | 100% | 12.5 | 13.9 |
| lint_exception_handling | 30 | 28 | 2 | 0 | 0 | 6.7% | 106.5 | 232.7 |
| orchestrate_poll | 141 | 118 | 0 | 23 | 0 | 0% | 466 | 1,814 |

**Runner wait by family** (`runner_wait` p50/p95 s): ci 1,714 / 5,324; review_autofix 24 / 275; runner_env_gap_check 271; workflow_failure_heal_intake 172; memory_maintenance 95; promote_main_to_stable 83; orchestrate_poll 0 / 0.

**Review telemetry metrics**

| Metric | Value |
|---|---|
| `cache_hit_rate` | null (OpenRouter usage-available 0.844, coverage 0.895; Claude 0.906) |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` | 15,500 / 6,452,980 (n=128) |
| `break_glass_count` | 0 |
| `context_budget_warn_count` | 0 |

**Tokens and cost**

| Engine | Calls | Prompt/Input | Completion/Output | Cache read | Cache write | Total | Cost |
|---|---|---|---|---|---|---|---|
| Claude | 24 (418 turns) | 608 | 289,024 | 56,397,016 | 5,848,543 | — | $62.74 |
| OpenRouter | 19 (17 usage-available, 2 unavailable) | 3,505,734 | 244,037 | 35,082,954 | 2,964,356 | 41,797,081 | n/a |
| Codex | 0 | — | — | — | — | 0 | — |

Claude cost by family: review_autofix $38.75 (19 calls), heal intake $15.45 (2), implement $7.37 (2), validate $1.17 (1).

**GH API:** 0 HTTP 429 or secondary-rate-limit events. `GH_PAT_BUDGET` remaining was 4,826, 4,845 and 3,475. Merge-train `file_list_fetches` were 0–2 and `active_listing_calls` 0. The lease tick makes 1 + 2N calls (G1).

**Semble**

| Metric | Total | tele-funtoken | coding-workflows |
|---|---|---|---|
| Queries | 8 | 6 | 2 |
| Logged bytes | 282,702 (about 35.3 KB per query) | 161,629 | 121,073 |
| Sources / `static_dup_bytes` | 49 / 0 | 36 / 0 | 13 / 0 |
| Bootstraps (failed / unused) | 8 (0 / 0) | 6 | 2 |
| Bootstrap ms | 484,125 | 451,384 | 32,741 |
| Fallbacks: contract-test / runtime | 36 / 9 | 0 / 9 (binary-unavailable, implement) | 36 / 0 (reason `unknown`, ci) |
| `semble_fallbacks_excluding_disabled` | 45 (should be 9, see R3) | 9 | 36 |

**Serena:** queries 0, `response_bytes` 0, tool calls 0, fallbacks 2 (`disabled`, validate 51393089831).

**MCP availability per target**

| Target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| Serena (all targets) | 0 | 0 | 0 |

**Other MCP servers observed:** none.

**AI memory:** 8 retrieves, 3 hits (37.5%), 4,764 estimated tokens (budget not logged), keyword llm 7 / plain 1 / none 0, 17 fail-opens (force-tick 16, `write_lessons_learned` 1), 19 `non_fast_forward` push retries (max 3 per run).

**Findings check**

| Status | Count |
|---|---|
| new | 7 (S1, S2, C1, R2, R3, R5, G1) |
| recurring | 2 (R1, R4) |
| reopened | 0 |
| unverified | 0 |
| dropped: already fixed on this ref | 3 (`heal-pr-reconcile` clone cost, 12-21 S1 PR 11693; basic Semble contract/runtime counter split; final-CI merge-ref stale reason logging, already `CI_FINAL_MERGE_REF outcome=`) |
| dropped: previously decided | 6 (CI re-sharding or queue separation for the 1,714s p50 wait, lines 2460/2481; Semble index cache or bootstrap time, 2445/2481; poller `SEMBLE_AVAILABLE=false` under lazy mode, 2445/2481; consumer auto-heal reconcile starvation `skipped_budget=18` in 51417421362, consumer-owned, 2308; consumer app-parse lint failures, consumer-owned, 2463; generic memory/prompt-cache instrumentation for zero-hit retrieves, 2287/2481) |

**Data gaps**
- The run-logs directory was not mounted (`/home/runner/work/_temp/workflow-log-output` does not exist). No step logs could be read, so:
  - The reason tokens for tg verify, force-tick, promote cycle-finish and resolver provenance come from code reading plus run metadata.
  - The `log_summary` fields were truncated in several runs (51415629344, 51416754308, 51416634696).
- `insufficient_data=false`, and no repositories failed or were truncated.
- `analysis/recommendation-processing-report.md` was readable.
- The AI-memory retrieve budget is not in the telemetry.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 4 of 190 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 4 | 20 | 0 | 0 | 0 |
| `anthropic/claude-sonnet-5.5` | 1 | 4 | 0 | 0 | 0 |
| `openai/gpt-6-luna` | 4 | 14 | 0 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 4 | 21 | 2 | 0 | 0 |
