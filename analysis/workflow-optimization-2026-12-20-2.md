<!-- workflow-log-analysis: window_start=2026-12-20T05:30:10Z window_end=2026-12-20T11:43:00Z run=50620357609 -->
## Executive Summary

- **Data gaps first.** `coverage.repositories_failed` and `coverage.repositories_truncated` are both empty, so all 8 repositories were analysed in full. The run-logs folder `/home/runner/work/_temp/workflow-log-output` does not exist inside this Claude sandbox, so `errors/`, `slow/` and `recent/` could not be read. This is the sixth report in a row without logs (12-20 R2 is the fifth). Four tele-funtoken log archives returned HTTP 404: 50606688827, 50601143659, 50595690438 and 50590917312. Every finding below comes from `analysis_context.json` rows, `log_summary` fields and the code on this ref.
- **R1: one env var would give the Claude log-analysis path its logs.** `claude_run_selected LOG_ANALYSIS …` (`.github/workflows/workflow-log-analysis.yml:2013`) gets no mount. The Codex path gets `--include "${RUN_LOGS_DIR}"` (`:1904`, `:1987`). `scripts/ai_engine.sh` already supports `AI_ENGINE_INCLUDE_PATHS` (`:161-164`, `:1146-1151`). Without the logs, all 7 failures in this window can only be diagnosed down to a step name. Impact: 7 of 7 failures become readable. Confidence: high.
- **S1 / R4: the CI heal step is the critical path and prints nothing until it ends.** 5 cancelled CI runs stopped inside `tests-heal-plan-and-validation` → `Workflow failure heal contract and driver tests`, after 5,381–7,469 s of wall time each (50591911224, 50596509924, 50592330945, 50592389925, 50589086175). The step buffers 4 pytest shards into `/tmp` files and prints them only after every shard exits (`ci.yml:1493-1520`). A cancelled or timed-out run therefore leaves no progress at all. Sister steps already emit `CI_SUBTEST_START/HEARTBEAT/END` (`ci.yml:3261`, `:3298`, `:3332`). The budget-watch comments at `ci.yml:1324-1357` say "step timings could not be read" four times. Impact: shard-level timings for the 18m53s step that dominates the job. Confidence: high.
- **R2: `AI TG Group Pool` fails both of its job runs with an error that cannot say which check failed.** tele-funtoken runs 50612478714 and 50618277538 each fail after 11 s at `Verify trusted Telegram group pool support`. That step folds three different checks into one message (`tg_group_pool.yml:143-148`). The family is 2 failures out of 6 runs, 33%, the highest failure rate of any family. Confidence: high on the gap; the root cause is unknown.
- **R3: the merge-train release scan throws away its own failure cause.** `_mt_list_open_prs` sends `gh_retry` stderr, including its `GH_API_RETRY outcome=… status=…` line, to `/dev/null` (`scripts/review_merge_train.sh:365-366`). Coding-workflows run 50619143585 logged only "could not list open PRs; fail-open (nothing released)". Confidence: high.
- **G1: one sweep step makes most of the sweep's GitHub API calls.** In run 50619384660, step `__run_6` made 88 of 131 calls (67%), up from 62 of 108 in the 12-20 window. By step order it is `Ensure the final CI run on reviewed PR heads` (inference). Naming the steps and breaking down the base-sync skips is already proposed as 12-20 G1, which has no verdict yet. Confidence: medium.
- **C1 (recurring): Semble fallback reasons are still dropped from run rows.** tele-funtoken implement 50599050388 logged 9 runtime `SEMBLE_FALLBACK`s and 0 queries, even though 12-11 C2 (applied) gated the implement path. `build_run_cost_telemetry` keeps only `RUN_COST_TELEMETRY_FIELDS` (`cost_audit.py:738-742`), so `semble_fallback_reasons` never reaches a run row. Confidence: high.

## Speed Optimizations

**S1: Per-shard progress lines in the CI heal step (critical path).**
- **Evidence.**
  - CI family: 60 runs, p50 815 s, p95 13,719.55 s. `wall_clock_p50_ms` is 6,656,000 and `wall_clock_p99_ms` is 17,817,480.
  - Runner slots: 416 jobs and 434,350 slot-seconds over 13 sampled runs, about 1,044 s per job.
  - Five cancelled coding-workflows CI runs have the same `failure_point`, `tests-heal-plan-and-validation` / `Workflow failure heal contract and driver tests`: 50591911224 (7,469 s, PR 11175), 50596509924 (6,656 s, PR 11392), 50592330945 (6,051 s, PR 11561), 50592389925 (5,768 s, PR 11329) and 50589086175 (5,381 s, PR 11566).
  - The job comment (`ci.yml:1352-1357`) records this step at 18m53s of a 27m03s job (run 47246302266) under a 30-minute timeout.
- **Root cause.**
  - The step starts 4 background shards (`ci.yml:1493-1505`), waits for all of them (`:1507-1509`), and only then prints their logs (`:1511-1520`). Nothing is printed while they run.
  - When the run is cancelled by a superseding run, or the job hits `timeout-minutes: 30` (`:1371`), the log shows nothing between the collect line and the cancel. From the conclusion alone the collector cannot tell a supersede from a timeout (inference).
  - Every budget-watch fix to this job so far has been an estimate, because "step timings could not be read" (`ci.yml:1324-1334`).
- **Exact change.** Reuse the existing heartbeat format from `ci.yml:3298` / `:3332`; this adds no new prefix (§10). Record each shard's start time when it is launched. Replace the bare `wait` loop with a 30 s poll that does two things:
  - prints `CI_SUBTEST_HEARTBEAT running=heal_shard_0,heal_shard_2 elapsed_ms=<n>` while shards are still running;
  - prints `CI_SUBTEST_END subtest=heal_shard_<n> elapsed_ms=<n> rc=<rc>` when each shard's `.rc` file appears.

  ```bash
  heal_step_start_ms="$(date +%s%3N)"
  heal_shard_done=()
  while :; do
    heal_running=()
    for shard in $(seq 0 "$((heal_shards - 1))"); do
      [ -s "/tmp/heal_shard_${shard}.txt" ] || continue
      if [ -s "/tmp/heal_shard_${shard}.rc" ]; then
        if [ -z "${heal_shard_done[$shard]:-}" ]; then
          heal_shard_done[$shard]=1
          echo "CI_SUBTEST_END subtest=heal_shard_${shard} elapsed_ms=$(( $(date +%s%3N) - heal_step_start_ms )) rc=$(cat "/tmp/heal_shard_${shard}.rc")"
        fi
      else
        heal_running+=("heal_shard_${shard}")
      fi
    done
    [ "${#heal_running[@]}" -eq 0 ] && break
    echo "CI_SUBTEST_HEARTBEAT running=$(IFS=,; echo "${heal_running[*]}") elapsed_ms=$(( $(date +%s%3N) - heal_step_start_ms ))"
    sleep 30
  done
  for shard_pid in "${heal_shard_pids[@]}"; do wait "${shard_pid}" || true; done
  ```

  Keep the existing reap-then-judge block unchanged. Check `wc -c .github/workflows/ci.yml` against the 480,000-byte guard (§24).
- **Estimated time savings.** None directly. The change makes the slowest shard visible, which is what the job comment says the next rebalance needs. As an inference, a 4-way split by function count with an uneven slowest shard could give back several minutes of the 18m53s once it is rebalanced, and that saving lands on every full CI run.
- **Implementation risk.** Low. The change only logs, pass/fail decisions are unchanged, and the sleep loop ends when the last `.rc` file appears.
- **Distinction.** This is a critical-path item. `CI_SUBTEST_*` lines are already emitted elsewhere, so the collector-side parsing proposed as 12-20 R3 would pick these up unchanged.

Finding check: new — no prior verdict covers the heal step's buffered output. The 11-28-2 S2 `CI_SUBTEST_SLOW` (applied) covers only `tests/test_security_audit_workflow_contract.py`. The heal step at `ci.yml:1411-1530` has no `CI_SUBTEST_` line on this ref.

*Micro-optimisations considered and not raised:* consumer `AI Review` sweep jobs waited 72–213 s on hosted `ubuntu-26.04` (50618494594, 50618555048, 50618362094, 50618628177). That is already fixed on this ref: `changelog.d/11508-review-sweeps-on-do-runner.md` routes them through `PIPELINE_RUNS_ON`, and the change reaches consumers at the next `@stable` sync. Counted as dropped (already fixed).

## Cost Optimizations

**C1: Carry Semble fallback reasons into run rows.**
- **Evidence.**
  - tele-funtoken implement 50599050388 (issue 6875, 2,958 s, $6.18): `semble_runtime_fallbacks` 9, `semble_query_calls` 0, `semble_fallbacks_excluding_disabled` 9.
  - Fleet-wide there are 25 Semble fallbacks: 16 contract-test fallbacks, all in `ci` and healthy, and 9 runtime fallbacks, all in this one implement run.
- **Root cause.** `parse_log` builds `semble_fallback_reasons` (`cost_audit.py:880`, `:1003`, `:1079`), and the workflow-level aggregate keeps it (`:1312`). The run-row builder (`build_run_cost_telemetry`, `:738-742`) copies only `RUN_COST_TELEMETRY_FIELDS`, which has no reasons map. A run row can show "9 runtime fallbacks" but not whether the cause was `binary-unavailable`, a timeout or an empty index.
- **Exact change.** In `build_run_cost_telemetry`, add `telemetry["semble_fallback_reasons"] = parsed["semble_fallback_reasons"]` and the same for `serena_fallback_reasons`. These are additive keys outside the order-pinned tuple, so `tests/` ordering pins are unaffected.
- **Estimated savings.** Indirect. It shows whether the 12-11 C2 gate missed a path, or whether implement runs here legitimately ran without an index. Without Semble, implement relies on wider file reads: 52 turns, 9.77M cache-read tokens.
- **Quality risk.** None.

Finding check: recurring — 12-11 C2 ("implement Semble fallback stream and its cause") is recorded `applied` at report line 2393, but run 50599050388 still shows 9 runtime fallbacks. 12-20 C1 proposes the same pass-through and has no verdict yet.

**Model, cache and context assessment (no separate change):**
- **Claude:** $68.94 over 32 calls and 427 turns, `claude_cache_hit_rate` 0.8996.
  - review_autofix: $45.21 (66%), 26 calls, 0.916.
  - workflow_failure_heal_intake: $16.73 (24%) from one run, 50619328920. It made 2 calls with 1.92M cache-write against 2.21M cache-read tokens, a hit rate of 0.534.
  - implement: $6.18, 0.971.
  - clarify: $0.83, 0.844.
- **By repository:** coding-workflows' Claude hit rate is 0.554 (3.70M read / 2.98M write) against 0.960 for tele-funtoken. 12-17 recorded the same pattern (review 50057057891 at 0.576). The per-call split needed to find the cause is in the logs this run cannot read, so the action is R1 (counted once). Prompt-prefix and cache-status telemetry are previously decided (report lines 1263, 1716).
- **Semble:** 7 queries and 279,090 bytes (about 39.9 KB per query), 32 sources, 0 `static_dup_bytes`, 0 `echo_lines_dropped`.
  - 6 bootstraps took 302,543 ms in total (about 50.4 s each), with 0 failed and 0 unused. review_autofix had 5 queries (256,571 B) and 236,140 ms of bootstrap; the tele-funtoken poller 50609298513 had 2 queries (22,519 B) and 66,403 ms.
  - Semble adds context without duplication (0 static-dup bytes), but each query costs about 50 s of bootstrap. Restoring the index from cache is previously decided (unsafe deserialization, report line 2299).
- **Serena:** 0 queries, 0 probes, 0 fallbacks.
- **Budget signals:** `BREAK_GLASS` 0 and `CONTEXT_BUDGET_WARN` 0 everywhere, so there is no prompt-size pressure.
- **Reruns:** CI 50589144918 and 50597624911 ran on attempt 2, each taking more than 13,000 s.

## Reliability Improvements

**R1: Mount the run logs into the Claude LOG_ANALYSIS sandbox (largest diagnostic gap).**
- **Failure evidence.** This run is the evidence: `Glob` on `/home/runner/work/_temp/workflow-log-output` returned "Directory does not exist". As a result, none of the 7 failures in this window can be read past `failure_point`:
  - coding-workflows CI 50600888735 (`static-checks` / `Checkout repository`, after 3,008 s);
  - CI quick 50610037181 (`Inventory parity (quick)`);
  - review 50618616530 (`Collect PR metadata`, PR 11416);
  - review 50618832141 (`Evaluate review gate`, PR 11517);
  - tele-funtoken plan 50619177864 (`Skip when issue already has a PR`, issue 6882);
  - TG group pool 50612478714 and 50618277538.
- **Root cause category.** Configuration gap.
  - The bounded bundle is staged and validated, and `wla_run_logs_include_args` is built (`workflow-log-analysis.yml:1897-1904`), but only `wla_codex_analyze` passes it (`:1987`). The Claude call at `:2013` passes `"${PWD}"` only.
  - The prompt still prints "Mounted read-only in the sandbox at this path" (`:1953`).
  - `ai_engine.sh` already turns newline-separated `AI_ENGINE_INCLUDE_PATHS` into `--include` arguments (`:1146-1151`).
- **Exact fix.** Extend the existing mechanism; add no new flag.

  ```bash
  AI_ENGINE_MODEL_HINT="${WORKFLOW_EDITOR_MODEL}" AI_ENGINE_EFFORT_HINT="" \
    AI_ENGINE_INCLUDE_PATHS="${RUN_LOGS_DIR}" \
    claude_run_selected LOG_ANALYSIS "${CODEX_PROMPT_FILE}" "${REPORT_FILE}" "${PWD}" -- wla_codex_analyze
  ```

  Apply the same prefix to the API-redundancy pass at `:3896` if its prompt names the logs directory. `RUN_LOGS_DIR` is already path-validated (`:1891`, `:1901-1902`).
- **Expected impact.** Each failing step's real cause becomes readable, for example `GH_API_RETRY … status=` from the plan existing-PR check, or the stderr that `review_collect_pr_metadata.sh` tees (`review_autofix.yml:2845`). That covers 7 of 7 failures in this window.
- **Rollback / fail-open.** An empty `RUN_LOGS_DIR` gives an empty include list, which is today's behaviour. The container stays read-only and has no credentials (`:2005`).

Finding check: new — same as 12-20 R2, which has no verdict in the processing report. The gap is still present at `workflow-log-analysis.yml:2013`.

**R2: Give the TG group pool support check a reason for each failure.**
- **Failure evidence.** tele-funtoken `tg_group_pool`: 6 runs, 2 failures, 4 other. 50612478714 (10:18:33Z) and 50618277538 (11:18:33Z) were both hourly runs that failed after 11 s at `model / analyze` → `Verify trusted Telegram group pool support`. Earlier windows show 0 s startup failures (12-14: 16 runs; 12-19). The job now starts and fails at the verify step instead.
- **Root cause category.** Unattributable fail-closed check. `tg_group_pool.yml:143-148` prints one message for three different conditions:
  - `SUPPORT_SHA` has the wrong format;
  - the checkout HEAD differs from the SHA;
  - `scripts/tg_group_pool.sh` is missing.

  The script exists on this ref (`scripts/tg_group_pool.sh`), so a missing script would mean a stale pin (inference).
- **Exact fix.** Keep the check fail-closed and add one line:

  ```bash
  verify_reason=""
  if [[ ! "${SUPPORT_SHA}" =~ ^[0-9a-f]{40}$ ]]; then
    verify_reason="sha_format"
  elif ! verify_head="$(git -C .codex-workflow-src rev-parse HEAD 2>/dev/null)"; then
    verify_reason="checkout_unreadable"
  elif [ "${verify_head}" != "${SUPPORT_SHA}" ]; then
    verify_reason="head_mismatch"
  elif [ ! -f .codex-workflow-src/scripts/tg_group_pool.sh ]; then
    verify_reason="script_missing"
  fi
  if [ -n "${verify_reason}" ]; then
    echo "TG_GROUP_POOL_SUPPORT_VERIFY outcome=fail reason=${verify_reason}"
    echo "::error::Telegram group pool support checkout is not the approved commit."
    exit 1
  fi
  ```

  `TG_GROUP_POOL_SUPPORT_VERIFY` is a new stable prefix. It needs an `agents.d/<issue>-tg-group-pool-verify-reason.md` fragment under "Stable log prefixes (contractual)" (§25). `verify_reason` and `verify_head` do not clash with any name in that step.
- **Expected impact.** Both hourly failures in this window, and every later one, become attributable. The heal intake fingerprint reads the step log, so it gets a stable reason token.
- **Rollback / fail-open.** The error text, exit code and security posture are unchanged.

Finding check: new — no prior verdict. 12-14 dropped only the 0 s caller-side startup failures as consumer-owned. This failure is inside this repository's reusable workflow.

**R3: Keep the `GH_API_RETRY` cause when the merge-train listing fails.**
- **Failure evidence.** Coding-workflows `Internal: Cancel on PR Close` 50619143585, step `Release merge-queued PRs (merge train)`, logged "merge-train release: could not list open PRs; fail-open (nothing released)" after about 16 s, with no status or 429 shown. All merge-queued PRs stayed queued for that tick.
- **Root cause category.** Suppressed diagnostics. `_mt_list_open_prs` runs `gh_retry gh api --paginate … 2>/dev/null` (`review_merge_train.sh:365-366`). `gh_retry` reports its outcome on stderr (`gh_helpers.sh:3299`, `:3474+`), so the redirect discards the only cause line. The warning at `:4405` has no `rc`.
- **Exact fix.**
  - In `_mt_list_open_prs`, replace `2>/dev/null` with `2> >(grep -a '^GH_API_RETRY ' >&2 || true)`. Stdout capture is unchanged.
  - At `:4404`, capture the rc: `prs_json="$(_mt_list_open_prs "")" || release_list_rc=$?`. Then log `MERGE_TRAIN_RELEASE_SUMMARY examined=0 released=0 outcome=listing_failed rc=${release_list_rc}`, reusing the existing summary prefix, before the `return 0`.
  - Declare `release_list_rc` alongside the existing `release_*` locals at `:4384-4391`; it is unique in that function.
- **Expected impact.** Each fail-open tick says whether the cause was a rate limit, a 5xx or a permission error. Per-base callers of `_mt_list_open_prs` get the same benefit.
- **Rollback / fail-open.** Release behaviour is unchanged: it still fails open with nothing released.

Finding check: new — no prior verdict mentions `_mt_list_open_prs` stderr. The redirect is still present at `review_merge_train.sh:366`.

**R4: CI heal step progress lines.** Same as S1, counted once.

Finding check: new — same as S1 (counted once).

**R5: Validate 180-minute overrun.**
- **Evidence.** tele-funtoken `AI Validate [tracking:6772]` 50597268541 was cancelled after 11,104 s at `validate / validate` (`cancelled_before_first_step`, empty log archive). That is about 185 min against `timeout-minutes: 180` (`validate.yml:125`).
- **Exact fix.** Adopt 12-20 R1 as written: an inner step deadline that emits `VALIDATE_ENFORCE` before the job is killed.
- **Impact.** 1 run and about 11,100 slot-seconds in this window become a classified validation failure instead of an unexplained cancel.

Finding check: new — same as 12-20 R1, which has no verdict in the processing report. `validate.yml:125` is still 180 minutes.

*Not raised:*
- `Inventory parity (quick)` failure 50610037181 is the gate doing its job on a PR. Its placement is already decided (report lines 751, 1635).
- The `promote-cycle-frozen` 404 in 50619268471 and 50618262135 is an expected permanent 404 that was correctly not retried.

## AI Memory Health

- **Telemetry present:** 7 runs, 30 ops. Rows: 50618616530 (2), 50619177864 (1), 50586499679 (5), 50610683993 (6), 50599050388 (8), 50609298513 (2), 50588055692 (6).
- **Retrieves:** 4, with a hit rate of 2 of 4 (50%).
  - 50586499679: `llm`, records selected, 1,380 tokens.
  - 50599050388: `plain`, hit, 357 tokens.
  - 50610683993: `llm`, 0 records, 277 tokens.
  - 50588055692: `llm`, 0 records, 298 tokens.
  - The average is about 578 estimated tokens. The budget is not carried on the row, so the ratio to budget is unknown.
  - Keyword methods: `llm` 3, `plain` 1, `none` 0. Both 0-record retrieves used `llm` keywords.
- **Failure flags:** `fail_open` 0, `enabled: false` 0, `unavailable` 0.
- **Push retries:** `push_retries_max` is 4 in review 50586499679 and 2 in failed review 50618616530. That points to contention on the memory branch during concurrent coding-workflows reviews (inference).
- **Recommendation:** none this window. Four retrieves are too few to tie the `llm`-keyword misses to a cause. The 12-20 M1 premise (fail-open ops) is not supported here, because `fail_open` is 0. Track the push-retry max per window as an indicator.

## GH API Call Audit

**G1: Name the sweep's run steps and break down the final-CI base-sync reads.**
- **Evidence.**
  - Sweep 50619384660: `GH_PAT_BUDGET phase=end remaining=4243 used_in_job=128 calls_in_job=131 paginated_in_job=32 calls_by_token=pat:121,github_token:10`.
  - `GH_PAT_STEP_CALLS top=__run_6:88,__run_3:24,__run_5:10,__run_4:6,__run_7:2`.
  - Counting the `run:` steps without `id:` in `review_autofix_sweep.yml`:
    - `__run_3` is `Enumerate open PRs and dispatch internal-review.yml` (`:250`);
    - `__run_6` is `Ensure the final CI run on reviewed PR heads` (`:1303-1356`).

    This mapping is inferred from step order. The `provider_outage` step at `:192` is the only one with an id.
  - That step accounts for 67% of calls, up from 57% (62 of 108) in the 12-20 window.
- **Root cause.** Unnamed step ids make the hotspot ambiguous. `REVIEW_FINAL_CI_SWEEP_BASE_SYNC` carries no per-reason skip counts, so reads spent on terminal heads cannot be separated from useful ones. This is the 12-20 G1 analysis.
- **Exact change.** As 12-20 G1 proposes:
  - add ids `enumerate_dispatch`, `rerun_cancelled_ci`, `ensure_final_ci` and `redispatch_security_holds` after a collision check;
  - add `skipped_by_reason` counts to the base-sync summary line.
- **Estimated reduction.** 0 calls from the naming. Skipping reads for terminal heads would save, at most, a large share of the 88 calls per tick (inference).
- **Rate-limit risk reduction.** Low to medium. The sweep is the largest PAT consumer seen in this window.

Finding check: new — same as 12-20 G1, which has no verdict in the processing report. This window confirms it, with the share rising from 62/108 to 88/131.

**Other volumes (no further change):**
- **binance-blessings review 50617928008:** `remaining=4172 used_in_job=613 calls_in_job=56`. The job itself made only 56 calls, so about 557 points went to other jobs sharing the PAT during its 1,530 s (inference). `GH_PR_READ_CACHE hits=1 misses=4`. That is a low hit rate, but with 5 reads total there is no meaningful saving.
- **Merge-train scans** in 5 consumer `cancel_on_pr_close` runs showed `active_listing_calls=0 file_list_fetches=0`. tele-funtoken 50618828321 spent `elapsed_ms=11599` walking bases with `examined=0`.
- **Plan existing-PR check** (`plan.yml:1316-1331`): one timeline call plus one paginated open-PR inventory, already batched per §14.
- **Rate limits:** no 429 or secondary rate limit anywhere. The lowest `remaining` observed was 4,172.
- **Merge-train listing:** R3 (counted once) restores the cause line for failed listings.

## Prompt Cache & Memory System

- **OpenRouter:** `cache_hit_rate` 0.827355, coverage 1.0, 23 calls. 20,819,790 cache-read against 2,562,927 cache-write tokens, and 1,781,565 prompt tokens.
  - binance-blessings: 0.7537 (15 calls).
  - coding-workflows: 0.7829 (4 calls, review 50586499679).
  - tele-funtoken: 0.8865 (4 calls, review 50610683993).
- **Claude:** `claude_cache_hit_rate` 0.899627, with 57,164,759 read and 6,377,365 written.
- **Fragmentation signal:** coding-workflows Claude calls write nearly as much as they read.
  - heal intake 50619328920: 0.534, $16.73;
  - review 50586499679: 0.585, $7.25;
  - repository total: 0.554.
  - By contrast, tele-funtoken reviews reach 0.959 (50610683993) and implement reaches 0.971 (50599050388). Both are multi-turn sessions over the same prefix.

  Inference: coding-workflows runs make short sessions over large, run-specific prompts, so the prefix written to cache is barely re-read. A fix needs the per-call prompt composition, which is in the unreadable logs. The action is R1 (counted once). Prefix-hash and cache-status telemetry are previously decided (report lines 1263, 1716).
- **`CONTEXT_BUDGET_WARN`:** 0, so prompt growth is not yet eroding cache value.
- **Memory retrieval:** see AI Memory Health. It injects about 578 tokens on average, which is negligible next to the 1–2M-token cache prefixes.
- **Fail-open:** no `fail_open`, `unavailable` or `usage_unavailable` rows (`or_usage_unavailable_calls` 0).

## Orchestrator Health

- **Pollers:** 220 runs, 192 succeeded, 28 cancelled (12.7%), 0 failed. p50 388 s, p95 1,710.6 s.
  - Coding-workflows tick 50618441307 was cancelled before its first step after 537 s. Concurrency replacement is a normal cancel and is previously decided (report line 1289).
  - Consumer poll logs are truncated by about 475–557k characters, so the dominant poll sub-step cannot be seen. That is a summarizer limit; R1 gives access to the full logs.
- **Issue 6882 (tele-funtoken):**
  - clarify 50618841391 succeeded at 11:24 ($0.83, 14 turns);
  - plan 50619177864 failed at 11:28 at `Skip when issue already has a PR` (`plan.yml:1282-1383`, `set -euo pipefail` around two `gh_retry` reads);
  - at 11:43, clarify, plan, implement and clarify-respond for the issue were all `skipped` (50620660279/298/318/381).

  The issue may be stalled after a plan-gate API failure (inference). The cause is a `GH_API_RETRY` line in the unreadable log. Action: R1 (counted once).
- **Review sweep 50619384660:** `candidates=31 dispatched=4 skipped_active=5 skipped_merge_lease_wait=18 skipped_verdict_wait=2 skipped_approved_final_ci_failed=2`.
  - 58% of candidates waited on the merge lease, with `MERGE_LEASE_MAX_HOLDERS=2`.
  - `PRIORITY_LANE outcome=released reason=max_defer` fired for PRs 11567, 11565 and 11392.
  - `AUTOFIX_SWEEP_FINAL_CI_REPAIR_RETRY` was logged for #11395 (`repair_finished used=0`) and #11297 (`failed_ci_outside_window`).
  - Lease rotation and green un-park are applied (12-12 AUD-001). The remaining limit is final-CI duration (see Pipeline Flow).
- **Validate:** one timeout on tracking 6772 (R5).
- **Consumer auto-heal reconcile (tele-funtoken 50618448431):** `listed=41 processed=20 skipped_budget=21`, and 19 of the 20 processed are `reason=human_review`. This is consumer code; dropped as previously decided (outside-repository precedent, report line 2308).
- **Indicators to track:**
  - `TG_GROUP_POOL_SUPPORT_VERIFY reason=` counts (after R2);
  - `MERGE_TRAIN_RELEASE_SUMMARY outcome=listing_failed` per day (after R3);
  - `skipped_merge_lease_wait / candidates` per sweep, 58% now;
  - `CI_SUBTEST_END subtest=heal_shard_*` maximum `elapsed_ms` (after S1);
  - poller cancel rate, 12.7% now.

## Pipeline Flow Bottlenecks

1. **CI queueing and compute, which bounds review → merge.**
   - CI `runner_wait` p50 is 1,533 s and p95 13,110 s across 13 runs; review_autofix is 131 / 284 s.
   - The slowest CI runs took 18,003 s (50587320337), 16,457 s (50589144918, attempt 2) and 16,257 s (50594760928).
   - With 2 lease holders and multi-hour final CI, 18 of 31 sweep candidates waited.
   - The per-job queue split is proposed as 12-20 S1 and is awaiting a verdict; it is not re-raised here.
   - Smallest compute-side step: S1, which exposes the 18m53s heal step's slowest shard.
2. **Control-plane queueing on hosted labels (from `log_summary`):**
   - runner-scaler probe 50618427850: about 660 s of 675 s queued;
   - heal intake 50619328920: about 561 s of 822 s;
   - pr_checks 50619416651: about 543 s of 558 s;
   - promote follower 50618262135: about 355 s of 370 s.

   Heal and triage are kept on hosted runners on purpose (`changelog.d/11508…`), and consumer review sweeps are already rerouted. No new change.
3. **Retry and cancel overhead.**
   - 53 cancelled runs: 41 in coding-workflows, 17 of them CI; 5 of those stopped in the heal step.
   - 2 CI reruns (attempt 2) each took more than 13,000 s.
   - Action: S1 / R4 to separate supersedes from timeouts.
4. **Skipped-wrapper volume.** 710 of 1,521 runs (47%) are `other`. The largest families:

   | Family | `other` runs |
   |---|---|
   | check_failure_triage | 157 |
   | workflow_failure_heal | 140 |
   | clarify | 87 |
   | orchestrate_clarify_respond | 83 |
   | implement | 75 |
   | plan | 72 |

   These cost queue entries but not runner slots (§26). Attribution by trigger is 12-20 P1, pending.
5. **Implement / plan.**
   - Implement p95 is 1,120 s.
   - Plan failed once at the existing-PR gate.
   - Diagnosis for both depends on R1.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Volume:** 691 runs, 291 success, 4 failures (0.58%), 41 cancelled, 355 other. p50 11 s, p95 4,524 s.
- **Bottlenecks:** CI runner wait and the heal step; 18 of 31 sweep candidates in lease wait.
- **Failures:** CI checkout (50600888735), CI quick inventory parity (50610037181), review metadata (50618616530) and review gate (50618832141).
- **Cost:** $23.98 of Claude spend at a 0.554 hit rate; heal intake 50619328920 alone cost $16.73.
- **Actions:**
  1. R1: mount run logs for the Claude LOG_ANALYSIS path. Finding check: new — same as R1 (counted once).
  2. S1 / R4: heal-step shard progress lines. Finding check: new — same as S1 (counted once).
  3. R3: keep the `GH_API_RETRY` cause in the merge-train listing. Finding check: new — same as R3 (counted once).

### shubhodeep1/tele-funtoken-msg-scoring
- **Volume:** 386 runs, 156 success, 3 failures (0.78%), 7 cancelled, 220 other. p50 8 s, p95 1,470.25 s.
- **Failures:** `tg_group_pool` verify ×2, plan existing-PR gate ×1 (issue 6882), validate timeout on tracking 6772.
- **Cost:** $30.02 of Claude spend at 0.960; review 50610683993 cost $23.01.
- **Other:** 9 runtime Semble fallbacks in implement 50599050388.
- **Actions:**
  1. R2: TG group pool verify reasons. Finding check: new — same as R2 (counted once).
  2. C1: Semble fallback reasons in run rows. Finding check: recurring — same as C1 (counted once).
  3. R5: validate inner deadline. Finding check: new — same as R5 (counted once).

### shubhodeep1/binance-blessings
- **Volume:** 251 runs, 111 success, 0 failures, 5 cancelled, 135 other. p50 10 s, p95 989 s.
- **Cost:** $14.95 of Claude spend at 0.830.
- **Semble:** 3 queries, 166,478 B, 137,691 ms of bootstrap.
- **GH API:** review 50617928008 had `used_in_job=613` against 56 calls of its own.
- **Actions:**
  1. R1: run-logs mount, which is needed to read the 1.89M truncated characters of the review log. Finding check: new — same as R1 (counted once).

### shubhodeep1/fun-token-multi-chain
- **Volume:** 40 runs, 40 success. p50 395 s, p95 548 s.
- **Notable:** sweep job 50618362094 queued about 213 s. That is already fixed on this ref and awaits the `@stable` sync.
- **Actions:**
  1. R1: run-logs mount. The poller logs here (50619586118) lost about 539k characters, which hides the dominant step. Finding check: new — same as R1 (counted once).

### shubhodeep1/bitsafe.io
- **Volume:** 38 runs, 38 success. p50 236 s, p95 588.35 s.
- **Signals:** no failures and no AI spend in the sampled rows.
- **Actions:**
  1. R1: run-logs mount, for the poller step timings hidden by truncation (50619533553). Finding check: new — same as R1 (counted once).

### shubhodeep1/fbc_shutdown
- **Volume:** 38 runs, 38 success. p50 145 s, p95 392.9 s.
- **Notable:** a hosted queue of about 162 s on the sweep (50618555048), already fixed on this ref. `TG_CHAT_ID` is empty in that job's env (consumer configuration).
- **Actions:**
  1. R1: run-logs mount. Finding check: new — same as R1 (counted once).

### shubhodeep1/mongo-explorer
- **Volume:** 39 runs, 39 success. p50 153 s, p95 347.5 s.
- **Notable:** poller 50618293200 waited about 95 s for a `do-runner`.
- **Actions:**
  1. R1: run-logs mount. Finding check: new — same as R1 (counted once).

### shubhodeep1/multi-user-ai-agent
- **Volume:** 38 runs, 38 success. p50 244 s, p95 443.25 s.
- **Notable:** poller 50618175274 waited about 92 s for a `do-runner`.
- **Actions:**
  1. R1: run-logs mount. Finding check: new — same as R1 (counted once).

## Metrics Appendix

**Runs**

| Repo | Runs | Success | Fail (rate) | Cancelled | Other | p50 / p95 (s) |
|---|---|---|---|---|---|---|
| coding-workflows | 691 | 291 | 4 (0.58%) | 41 | 355 | 11 / 4,524 |
| tele-funtoken-msg-scoring | 386 | 156 | 3 (0.78%) | 7 | 220 | 8 / 1,470.25 |
| binance-blessings | 251 | 111 | 0 | 5 | 135 | 10 / 989 |
| fun-token-multi-chain | 40 | 40 | 0 | 0 | 0 | 395 / 548 |
| mongo-explorer | 39 | 39 | 0 | 0 | 0 | 153 / 347.5 |
| bitsafe.io | 38 | 38 | 0 | 0 | 0 | 236 / 588.35 |
| fbc_shutdown | 38 | 38 | 0 | 0 | 0 | 145 / 392.9 |
| multi-user-ai-agent | 38 | 38 | 0 | 0 | 0 | 244 / 443.25 |
| **Total** | 1,521 | 751 | 7 (0.46%; 0.86% excluding "other") | 53 | 710 | 16 / 2,168 |

**Failing families:** `tg_group_pool` 2 of 6 (33%), `ci` 2 of 60 (3.3%), `plan` 1 of 85 (1.2%), `review_autofix` 2 of 171 (1.2%).

**Tokens, cache and telemetry**

| Metric | Value |
|---|---|
| `or_calls` (usage available / unavailable) | 23 (23 / 0) |
| OpenRouter prompt / completion / total | 1,781,565 / 231,995 / 25,396,277 |
| OpenRouter cache read / write | 20,819,790 / 2,562,927 |
| `cache_hit_rate` / coverage | 0.827355 / 1.0 |
| Claude calls / turns / cost | 32 / 427 / $68.943861 |
| Claude input / output / cache read / cache write | 644 / 373,426 / 57,164,759 / 6,377,365 |
| `claude_cache_hit_rate` (all / coding-workflows / tele-funtoken / binance) | 0.899627 / 0.553738 / 0.960423 / 0.830271 |
| `codex_calls` / `codex_tokens_used` | 0 / 0 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (all, 122 samples) | 92,000 / 16,415,000 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (review_autofix, 18 samples) | 346,000 / 7,549,320 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (ci, 13 samples) | 6,656,000 / 17,817,480 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Runner slots, ci / orchestrate_poll / validate / review_autofix | 434,350 s, 416 jobs / 14,591 s, 84 jobs / 11,101 s, 2 jobs / 1,798 s, 24 jobs |
| Runner wait p50 / p95, ci / review_autofix | 1,533 / 13,110 s; 131 / 284 s |
| Reviewer findings | 171 review runs, 3 with lines, 0 unavailable. Opus 14 raised (1 lone, rejected); gpt-6-luna 15 (3 lone, 2 rejected); glm-5.3-flash 14 (all shared); sonnet 0 |
| AI memory | 30 ops; 4 retrieves, 2 hits (50%); about 578 average tokens; `llm` 3 / `plain` 1 / `none` 0; `fail_open` 0; `push_retries_max` 4 |

**GH API**

| Run | Remaining | Used in job | Calls in job | Hotspot |
|---|---|---|---|---|
| Sweep 50619384660 | 4,243 | 128 | 131 (pat 121, github_token 10; 32 paginated) | `__run_6` 88 (67%) |
| binance review 50617928008 | 4,172 (lowest) | 613 | 56 | `GH_PR_READ_CACHE hits=1 misses=4` |

No 429s or secondary rate limits.

**Semble and Serena**

| Metric | Value |
|---|---|
| `semble_query_calls` / `semble_query_bytes` | 7 / 279,090 (about 39.9 KB per query): binance 3 / 166,478; tele-funtoken 3 / 75,157; coding-workflows 1 / 37,455 |
| By family | review_autofix 5 / 256,571; orchestrate_poll 2 / 22,519 |
| `semble_sources_total` / `static_dup_bytes` / `echo_lines_dropped` | 32 / 0 / 0 |
| `semble_bootstraps` / failed / unused / total ms | 6 / 0 / 0 / 302,543 (about 50.4 s each) |
| `semble_fallbacks` (contract-test / runtime) | 25 (16 in ci / 9 in tele-funtoken implement 50599050388) |
| `serena_query_calls` / response bytes / tool calls / ms | 0 / 0 / 0 / 0 |
| Serena per-tool breakdown | none observed |
| `serena_fallbacks` | 0 |

**MCP availability per target**

| Target | `probe_ok` | `probe_failed` | `probe_skipped` |
|---|---|---|---|
| serena (all repos) | 0 | 0 | 0 |

Other MCP servers observed: none.

**Findings check**

| Status | Count | Items |
|---|---|---|
| new | 6 | R1, R2, R3, S1 (= R4), R5, G1 |
| recurring | 1 | C1 |
| reopened | 0 | — |
| unverified | 0 | — |
| dropped: already fixed on this ref | 1 | Consumer `AI Review` sweep jobs on hosted runners (`changelog.d/11508-review-sweeps-on-do-runner.md`) |
| dropped: previously decided | 5 | Semble index cache restore (line 2299); poller `SEMBLE_AVAILABLE=false` under lazy mode (line 2213); prompt-prefix / cache-status telemetry (lines 1263, 1716); poller cancelled-before-first-step diagnostics (line 1289); consumer auto-heal reconcile budget, outside this repository (line 2308) |

**Data gaps:**
- The run-logs directory is absent from the Claude sandbox (R1).
- 4 tele-funtoken log archives returned 404 (50606688827, 50601143659, 50595690438, 50590917312).
- The validate run 50597268541 has an empty log archive.
- The success sample rate is 0.07.
- Consumer poller and review `log_summary` text is truncated by 0.39–1.89M characters.
- `analysis/recommendation-processing-report.md` was readable (latest processed doc: `issue-pr-audit-2026-12-12`). Optimization docs from 12-14 to 12-20 have no verdicts yet, so overlapping items are marked `new` with the pending doc cited.

**Next collection steps:**
- Land R1, then re-read the 7 failure folders listed above.
- After S1, take `CI_SUBTEST_END subtest=heal_shard_*` timings from the next full CI run.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 3 of 171 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 3 | 14 | 1 | 1 | 0 |
| `anthropic/claude-sonnet-5.5` | 1 | 0 | 0 | 0 | 0 |
| `openai/gpt-6-luna` | 3 | 15 | 3 | 2 | 0 |
| `z-ai/glm-5.3-flash` | 3 | 14 | 0 | 0 | 0 |
