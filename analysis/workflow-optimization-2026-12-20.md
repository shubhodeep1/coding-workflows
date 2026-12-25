<!-- workflow-log-analysis: window_start=2026-12-19T18:57:38Z window_end=2026-12-20T05:30:10Z run=50585783595 -->
I have enough evidence; writing the report now.

## Executive Summary

- **Data gaps.** `shubhodeep1/coding-workflows` is **truncated**: only part of its runs are listed (`page_limit_reached`, 992 rows). No repository failed. The run-logs folder was **not mounted** for this Claude run, so `errors/`, `slow/` and `recent/` could not be read. Nine tele-funtoken log archives returned 404. All evidence below comes from `analysis_context.json` rows and `log_summary` fields. Confidence in the counts is high; in root causes that depend on logs, medium.
- **This analysis can't see logs on the Claude engine path (R2).** In `.github/workflows/workflow-log-analysis.yml`, the Codex command gets `--include "${RUN_LOGS_DIR}"` (`:1987`, `:1904`). The Claude call does not (`claude_run_selected LOG_ANALYSIS … "${PWD}"`, `:2013`). The prompt still says the folder is "Mounted read-only" (`:1953`). This is the fifth report in a row without logs. Impact: the full logs of every selected failure become readable (6 this window). Confidence: high.
- **Validate timeouts leave no trace (R1).** Two tele-funtoken validate runs for tracking issue 6797 (50544304322, 50563373773) ran 11,104–11,105 s, which is the `timeout-minutes: 180` job limit. Both have an empty log archive and `cancelled_before_first_step`, and together they held 22,200 runner slot-seconds. `Run validation process` (`validate.yml:1379`) has `continue-on-error: true` but no step timeout. A step timeout below the job limit turns these into classified failures with their logs kept. Confidence: medium.
- **The review sweep's API hotspot is still anonymous (G1).** In sweep 50586246127, `__run_6` made 62 of 108 calls (57%). By the order of id-less run steps this is "Ensure the final CI run on reviewed PR heads" (`scripts/review_final_ci_sweep.sh`); that mapping is an inference. Its base-sync pass costs about 4–6 reads per revisited red head, up to 10 heads per tick. The same step made 141, 128, 116, 95 and 70 calls in earlier windows. Impact: names the hotspot and shows which skip reasons burn the calls, as a basis for a memo of 40–50 calls per tick. Confidence: medium.
- **The 12-11 MCP fallback-reason fix never reaches the analysis (C1).** tele-funtoken implement runs 50540670546 and 50532969150 logged 8 runtime `SEMBLE_FALLBACK`s. `parse_log` counts them per reason, but `build_run_cost_telemetry` (`cost_audit.py:738-742`) keeps only `RUN_COST_TELEMETRY_FIELDS`, so the reasons are dropped. Confidence: high.
- **CI wall-clock is not compute (S1).** 11 sampled CI runs used 539 jobs and 394,506 slot-seconds, about 732 s per job. Yet the runs lasted 13,631–23,486 s, and the recorded `runner_wait` p50 is 12,600 s. Nothing records whether the self-hosted CI path (`ci.yml:210`, `CI_SELF_HOSTED_ENABLED`) engaged. Impact: decides whether the existing droplet path can remove hours of queueing. Confidence: medium-low, because the meaning of `created_at` for `needs:`-gated jobs is unverified.
- **AI memory: 8 of 30 ops failed open, and no row says which (M1).** Two tele-funtoken implement runs each had 4 of 12 ops fail open. Confidence: high.

## Speed Optimizations

**S1: Record the runner class and the median per-job wait for each run** (critical path; diagnostic)
- **Evidence.**
  - `summary.runner_wait_by_family.ci` is p50 12,600 s and p95 15,357 s over 11 runs. For other families: `orchestrate_poll` 0 / 0 (36 runs, `do-runner`), `validate` 1 / 1, `security_dependency_audit` 376 / 507.
  - `runner_slots_by_family.ci` is 539 jobs and 394,506 slot-seconds over 11 runs, against durations of 13,631–23,486 s (50564271058, 50548344213, 50539761551).
  - `log_summary` shows hosted-label queueing on coding-workflows control-plane runs:

    | Run | Job | Wait |
    |---|---|---|
    | 50584993811 | review gate | about 12.6 min, `ubuntu-latest` |
    | 50584993709 | CI quick | about 10.5 min |
    | 50585565046 | runner-scaler probe | about 9 min |
    | 50584989453 | sync-status | 8 m 42 s |
    | 50585206292 | promote follower | about 8 min |
    | 50584916547 | clarify | 6.5 min |

- **Root cause.** `_runner_wait_from_jobs` (`scripts/collect_workflow_logs.py:1080-1110`) keeps only the max and the sum of `started_at - created_at`, and `_runner_wait_family_stats` (`:1675-1697`) takes percentiles of that max. Two things are therefore unknown:
  - Whether the 12,600 s is hosted-capacity queueing or an artefact of how `created_at` is set for `needs:`-gated jobs. Vendor guidance disagrees on this.
  - Whether any CI job used the existing `do-runner-ci-<run_id>` path at `ci.yml:210`, which only fires for `workflow_dispatch` with `inputs.self_hosted == 'true'`.
- **Exact change.** Collector only, using the jobs payload the collector already fetches (no new API call):
  ```python
  # _runner_wait_from_jobs: add alongside the existing keys
  "runner_wait_seconds_p50": _percentile(waits, 50),
  # new helper over the same jobs list
  def _runner_label_class(jobs):
      # "do-runner" if any job's labels/runner_name start with "do-runner",
      # "hosted" if all are ubuntu-*/windows-*/macos-*, else "mixed"/"unknown"
  ```
  Then emit `runner_wait_by_family[<family>].by_class = {class: {p50, p95, runs}}`.
- **Estimated savings.** None directly. If CI turns out to be hosted-only and queue-bound, routing dispatched final-CI runs through the existing self-hosted input targets most of the roughly 3.5 h median gap. Warm droplets start in a median of 1 s per `changelog.d/11508-review-sweeps-on-do-runner.md`.
- **Risk.** Additive fields. Cached rows without them stay valid, as with the existing `cached_wait` reuse at `:3282-3285`.
- Finding check: reopened — "queue-time separation" was rejected at report line 2287 as measurement-only "with no defect identified". This window shows a concrete latency defect: a 12,600 s CI wait p50 against roughly 732 s of compute per job, with self-hosted engagement unobservable. The cause is present at `collect_workflow_logs.py:1107-1110`.

Not raised:
- Consumer `provider-outage-resume` and `security-hold-sweep` jobs queued 3.7–10.5 min on `ubuntu-26.04` (50585427655, 50585538681, 50585545594, 50585243672, 50585286721). This is dropped as already fixed on this ref: `workflow-templates/ai-review.yml:105,145` now read `PIPELINE_RUNS_ON` (`changelog.d/11508-…`), and consumers pinned at `95bf286` / v1.48.1 will pick it up at the next `@stable` sync.
- CI re-sharding is previously decided (line 2004). The Semble index cache restore is previously decided (lines 2299, 2329).
- Micro-optimizations: the tele-funtoken cancel-on-close merge-train step took 14.2 s of a 27 s run (50585752347), about one lease tick per base per second. No change is proposed.

## Cost Optimizations

**C1: Carry the MCP fallback reasons into each run row**
- **Evidence.**
  - Runtime `SEMBLE_FALLBACK`s: 6 in 50540670546 and 2 in 50532969150, both tele-funtoken `AI Implement`. Both runs show `semble_fallbacks_excluding_disabled` equal to the fallback count and 0 bootstraps.
  - Those two runs cost $10.46 in Claude spend ($6.98 for 68 turns and $3.48 for 40 turns), and the implement work ran without Semble context.
  - The 44 contract-test fallbacks (4 in each of 11 CI runs) are healthy and stay separated.
- **Root cause.**
  - `parse_log` builds `semble_fallback_reasons` and `serena_fallback_reasons` (`cost_audit.py:880, 1003, 1079`).
  - `build_run_cost_telemetry` copies only `RUN_COST_TELEMETRY_FIELDS` (`:235-289`, `:740`), and that tuple has no reasons key.
  - The 12-11 C2 gate (`semble_should_query`) and its `cause=` field (`semble_helpers.sh:368,379`) are therefore invisible downstream. A binary-unavailable versus query-error split cannot be made, and inferring binary-unavailable from the zero bootstraps is only a guess.
- **Exact change.**
  ```python
  def build_run_cost_telemetry(log, *, fallback_wall_clock_ms=None, run_key=None):
      parsed = parse_log(log, fallback_wall_clock_ms=fallback_wall_clock_ms, run_key=run_key)
      telemetry = {field: parsed[field] for field in RUN_COST_TELEMETRY_FIELDS}
      for reasons_key in ("semble_fallback_reasons", "serena_fallback_reasons"):
          reasons = parsed.get(reasons_key)
          if isinstance(reasons, dict) and reasons:
              telemetry[reasons_key] = {str(k)[:64]: int(v) for k, v in list(reasons.items())[:16]}
      telemetry["log_parsed"] = True
      return telemetry
  ```
  - Do not append to the tuple: tests pin its tail order (`:270-271`).
  - Merge the dicts in `aggregate_run_cost_telemetry`.
  - `_normalized_run_view` already passes `cost_telemetry` through (`analyze_workflow_logs.py:253-255`).
- **Estimated savings.** Indirect. It identifies why 8 implement queries per window ran without Semble, which is the evidence a fix needs. No quality risk.
- Finding check: recurring — 12-11 R5 (reason counters, line 2398) and C2 (implement gate and `cause=`, line 2393) are `applied`, yet this window still shows 8 runtime fallbacks whose reasons are dropped at `cost_audit.py:740`.

**Spend and context assessment**
- **Claude.** $21.32 over 15 calls and 212 turns, cache hit 0.943. By repo:
  - tele-funtoken $16.08: implement $10.46, review 50537591241 $5.62.
  - binance-blessings $3.53: orchestrate 50585060281, 24 turns, 84,782 output tokens.
  - coding-workflows $1.72: clarify 50584916547 at 0.631 cache hit, orchestrate 50585261080 at 0.633.
- **Single-turn cache misses.** The low cache rate on one-turn clarify and orchestrate calls is dropped as previously decided (lines 1213, 1263).
- **Semble.** 1 query of 34,764 bytes with 7 sources and 0 `static_dup_bytes`, behind a 61,994 ms bootstrap (review 50537591241). That one query is not noisy, but the bootstrap is about 62 s of wall time for about 35 KB of context. Restoring the index from cache is previously decided (unsafe deserialization). The pollers report `SEMBLE_AVAILABLE=false` under lazy mode, which is also previously decided (line 2213).
- **Serena.** 0 calls (`SERENA_ENABLED: false`).
- **Budget signals.** `BREAK_GLASS` 0, `CONTEXT_BUDGET_WARN` 0, `retries` 0 on every row except CI 50577795810 (attempt 2).
- **Reviewer value (one run only, low confidence).** In 50537591241, `anthropic/claude-opus-5.5` raised 10 findings (2 lone, 1 lone rejected). `z-ai/glm-5.3-flash` raised 8 and `openai/gpt-6-luna` raised 6, all shared. One sample is too small for a reviewer-mix change.

## Reliability Improvements

**R1: Give `Run validation process` a step timeout below the job limit** (largest unclassified slot loss)
- **Evidence.**

  | Run | Duration | Archive | Failure point |
  |---|---|---|---|
  | 50544304322 (`AI Validate [tracking:6797]`) | 11,105 s | `empty_archive` | `validate / validate › cancelled_before_first_step` |
  | 50563373773 (same issue) | 11,104 s | `empty_archive` | same |

  - `runner_slots_by_family.validate` is 22,200 slot-seconds over 2 runs, with a runner wait of 1 s, so this is not queueing.
  - The 12-19 report saw 6 such timeouts on issues 6790, 6797 and 6772. Issue 6797 is not converging.
- **Root cause category.** Hang or overrun with no diagnostic path.
  - `validate.yml:125` sets `timeout-minutes: 180` on the job.
  - The step at `:1379-1428` runs `scripts/validate_process.sh` with `continue-on-error: true` and no `timeout-minutes`.
  - When the step outlives the job, GitHub cancels the whole job. The `always()` steps (`Collect validation status` `:1472`, `Enforce validation outcome` `:1883`, the heal report `:2071`) never run, and the archive comes back empty.
- **Exact change.**
  ```yaml
        - name: Run validation process
          id: validate_run
          if: always() && …            # unchanged
          continue-on-error: true      # unchanged
          # Below the job's 180-minute limit, so a hung or overrunning validation
          # fails this step (logs kept) and the always() status/enforce/heal steps
          # still run, instead of the whole job being cancelled with an empty archive.
          timeout-minutes: 165
  ```
  Use a literal value, not `fromJSON(vars…)`, for the reason given in 12-19 O1. Before merging, check that the steps after `:1430` fit in about 15 min; on the visible step list they are status, artifact and labelling steps.
- **Expected impact.** Each validate timeout becomes a `VALIDATE_ENFORCE` result that `runs[].validation_summary` can read (12-11 R1). That is 2 runs this window and 6 last window. Each one also frees its slot about 15 min earlier.
- **Rollback / fail-open.** Delete the one line. A legitimately longer validation was already being killed at 180 min.
- Finding check: new — no verdict covers a step timeout on validate. 12-19 R5 (collector-side `running_step`) has no verdict, and it would not help here because these jobs have no step data. The cause is present at `validate.yml:1379-1382`.

**R2: Give the Claude LOG_ANALYSIS call the run-logs folder, or stop claiming it**
- **Evidence.** In this run the prompt declares `/home/runner/work/_temp/workflow-log-output` "Mounted read-only", but the directory does not exist inside the Claude sandbox. That is the fifth consecutive report with this gap (12-16 to 12-19 and this one). The 6 failures this window with `log_download_status=success` could not be read: 50550329752, 50564271058, 50546992184, 50544050685, 50544051460 and 50544051367.
- **Root cause.** `wla_codex_analyze` passes `wla_run_logs_include_args` (`workflow-log-analysis.yml:1987`). The Claude path calls `claude_run_selected LOG_ANALYSIS "${CODEX_PROMPT_FILE}" "${REPORT_FILE}" "${PWD}" -- wla_codex_analyze` (`:2013`) and passes no extra mount. The prompt text at `:1949-1958` is written before the engine is known.
- **Exact change.**
  1. If `claude_run_selected` accepts extra read-only mounts, forward `${wla_run_logs_include_args[@]}`. If it does not, add an optional `AI_ENGINE_EXTRA_RO_MOUNT` env, defaulting to empty, that `ai_engine.sh` mounts read-only.
  2. Otherwise, when `wla_engine_ready` holds and no mount is possible, replace the "Mounted read-only" lines with `Run-logs directory: not available to this engine` and log `WORKFLOW_LOG_ANALYSIS_COVERAGE logs=engine_unmounted`.
- **Expected impact.** Failures stop being diagnosed from 1-line `failure_point` rows. At minimum, the report stops being told logs exist.
- **Fail-open.** An empty `RUN_LOGS_DIR` keeps today's behaviour, and the bounded bundle (`stage_workflow_log_bundle.py`, 200 MiB) is unchanged.
- Finding check: new — the 12-16 to 12-19 items have no verdict. Line 2288 rejected restoring a *missing artifact*. Here the artifact path exists for the Codex path, and the gap is the Claude branch at `:2013`.

**R3: Parse the CI lines CI already prints, to give failed CI runs a test identity**
- **Evidence.** Both coding-workflows CI failures have downloaded logs (`log_parsed=true`) but only a step name:
  - 50550329752 `tests-system-python (22)` › `Orchestrate poll process offloaded unit tests`, after 18,140 s.
  - 50564271058 `tests-main-delta-shards (0)` › `Run the delta test shard`, after 13,631 s.
- **Root cause.** `ci.yml` already prints `CI_SUBTEST_START` / `CI_SUBTEST_HEARTBEAT` / `CI_SUBTEST_END` (report line 1744) and `TEST_CASE_EVENT` (line 942). `collect_workflow_logs.py` has 0 matches for either prefix.
- **Exact change.** Collector only; no `ci.yml` edit. Parse those lines from logs already downloaded into a bounded `ci_test_failures` list of at most 10 entries, each `{test, shard, status}` with a fixed character set. Pass it through `_normalized_run_view`. Take the field layout from the emitter in `ci.yml` before writing the regex.
- **Expected impact.** 2 of 2 parsed CI failures become attributable, and a shard timeout can be told apart from a test failure.
- Finding check: reopened — line 2285 rejected "CI first-failing-test logging" because "the data gap was the absent log archive, not missing emission" and because it would edit `ci.yml`. Here the archives are present, the emission exists, and only the collector changes.

**R4: Put `startup_failure` runs last in failure-log selection**
- **Evidence.**
  - 9 tele-funtoken archive downloads returned 404 (`errors[]`: 50585221871, 50580075770, 50576990418, 50574985682, 50569814901, 50564151639, 50560047906, 50552857240, 50546923093). The one with a row, 50585221871, is a 2-second `startup_failure` of `AI TG Group Pool`. That the other eight are the same is an inference: the family has 12 runs, all `other`.
  - Meanwhile 3 real failures went `not_selected`:
    - CI 50540696150 (`static-checks` › `Checkout repository`, 1,132 s)
    - npm audit 50543846886
    - triage 50543993107 (`check_failure_triage.yml:93`, 20 s)
- **Root cause.** `DIAGNOSTIC_FAILURE_CONCLUSIONS = {"failure", "startup_failure"}` (`:106`). Both selectors (`select_notable_runs_for_logs` `:1836-1842`, `select_runs_for_log_export_categories` `:1943-1949`) order by recency only.
- **Exact change.** Use a stable secondary key that keeps recency inside each class:
  ```python
  failures = sorted(failures, key=lambda r: (r.get("conclusion") or "").lower() == "startup_failure")
  ```
  Apply it after `_sort_runs_by_created_desc`; Python's sort is stable.
- **Expected impact.** About 3 more real failures get logs per window, and about 9 fewer 404 archive calls are made (§14).
- **Fail-open.** `startup_failure` runs are still selected when slots remain.
- Finding check: recurring — line 1541 records the zero-second item as `already-implemented — in part`. This window still spends 9 archive calls on runs with no archive, with the recency-only order unchanged at `:1836-1842`.

No `BREAK_GLASS` or `CONTEXT_BUDGET_WARN` lines were seen, and no `SERENA_PROBE` or `SERENA_FALLBACK` lines. The Semble fallbacks are covered in C1: 44 contract-test fallbacks are healthy fail-open behaviour, and 8 runtime fallbacks are unclassified.

## AI Memory Health

| Run | Ops | `retrieve` (hits) | Tokens | `keyword_method` | `fail_open` | `push_retries_max` |
|---|---|---|---|---|---|---|
| tele-funtoken implement 50540670546 | 12 | 1 (1) | 305 | plain | 4 | 0 |
| tele-funtoken implement 50532969150 | 12 | 1 (1) | 305 | plain | 4 | 0 |
| tele-funtoken review 50537591241 | 6 | 1 (0) | 277 | llm | 0 | 1 |

- **Retrieve.** Hit rate 2 of 3 (67%), averaging about 296 estimated tokens, well under budget. Keyword methods: `plain` 2, `llm` 1, `none` 0. The one 0-record retrieve was the review's LLM-keyword retrieve.
- **Writes.** 8 of 30 ops (27%) failed open. There were 0 `enabled: false` and 0 `unavailable` entries, and `push_retries_max` is 1, which is low.

**M1: Keep the op name of fail-open memory entries in the run summary**
- **Evidence.** 4 of 12 ops failed open in each implement run, and the row cannot say whether they were `record-candidate`, `record-run-event`, `finalize-task` or `promote`.
- **Root cause.** `_ai_memory_from_full_logs` only increments `summary["fail_open"]` (`collect_workflow_logs.py:2572-2573`), although `payload["op"]` is already validated upstream (`:2486` validates the boolean fields of the same payload).
- **Exact change.** Add `summary["fail_open_ops"][op] += 1`, with `op` limited to the validated op set and at most 8 keys. Pass the summary through `_copy_ai_memory` unchanged.
- **Impact.** Every fail-open becomes attributable, so the 33% fail-open rate on implement can be traced to one op or spread.
- **Risk.** Additive.
- Finding check: new — the 12-19 M1 has no verdict. Line 1745 lists the telemetry fields but not keeping the op per fail-open. The cause is present at `:2572-2573`.

## GH API Call Audit

| Run | Workflow / step | Signal |
|---|---|---|
| 50586246127 coding-workflows | review_autofix_sweep / sweep | `GH_PAT_BUDGET phase=end remaining=3936 used_in_job=181 calls_in_job=108 paginated_in_job=29`, `pat:96,github_token:12`, `GH_PAT_STEP_CALLS top=__run_6:62,__run_3:25,__run_5:12,__run_4:6,__run_7:2` |
| 50586026921 binance | AI Review post-merge dispatch | `remaining=4146 calls_in_job=1` |
| Merge-train ticks (cancel-on-close; binance, mongo, bitsafe, fbc, multi-user, fun-token, tele-funtoken) | `MERGE_TRAIN_RELEASE_SUMMARY` | `file_list_fetches=0 active_listing_calls=0`, no hot spot |
| 50585206292 promote follower | follow | `GH_API_RETRY outcome=permanent status=404 … tags/promote-cycle-frozen` (expected absence) plus `##[warning]` stderr |
| 50585409452 tele-funtoken auto-heal reconcile | reconcile | about 1 lookup per source × 20; `skipped_budget=21`. This is consumer code (`scripts/auto_heal_issue_dispatch.py` is not in this repo) |

No HTTP 429 or secondary rate limit was seen. The lowest `remaining` was 3,936.

**G1: Name the sweep's run steps and break down the final-CI base-sync calls**
- **Evidence.**
  - `__run_6` made 62 of 108 calls (57%).
  - Earlier windows: 141 of 170 (12-15), 128 of 158 (12-14), 116 of 147 (12-16), 95 of 130 (12-17), 70 of 111 (12-18).
  - This tick dispatched 3 of 30 candidates, with 15 `merge_lease_wait` skips and 3 `approved_head_final_ci_failed`.
- **Root cause.**
  - In `.github/workflows/review_autofix_sweep.yml` only `provider_outage` has an `id:` (`:192`). The 6th id-less `run:` step is `Ensure the final CI run on reviewed PR heads` (`:1303-1356`), an inference from GitHub's `__run_N` naming.
  - Its base-sync pass (`review_final_ci_sweep.sh:703-715`) revisits up to `max=10` long-red heads per tick, oldest first. Each revisit does:
    - a comment read (`_pr_base_sync_count`, `:359`)
    - a statuses read (`:393`)
    - a freshness read (`_pr_base_freshness`, `:410`)
    - sometimes a base-runs read (`:245`)
  - The summary line `REVIEW_FINAL_CI_SWEEP_BASE_SYNC outcome=done …` (`:724`) has no skip-reason breakdown, so nobody can tell whether the reads go to heads that are terminal on that SHA, such as `max_syncs` or `gate_failure`.
- **Exact change.**
  1. Add ids such as `enumerate_dispatch`, `rerun_cancelled_ci`, `ensure_final_ci` and `redispatch_security_holds`, after checking that no `steps.<id>` collides.
  2. Append `skipped_by_reason=<reason:n,…>` (at most 8 keys) to the `:724` line, counted from the existing `review_final_ci_sweep_base_sync_log` reasons. No API call.
  3. If `max_syncs` dominates, a follow-up can skip a head whose `(pr, head_sha)` was `max_syncs` last tick. The sync count on a fixed head only grows. Use the existing `pr-head-desync-idle` cache pattern (`:242`, `:1241`).
- **Estimated reduction.** 0 calls for steps 1–2. Step 3 would save up to about 40–50 calls per tick, which is an inference from 4–6 reads × 10 heads.
- **Rate-limit risk.** Low today; the sweep is the largest PAT consumer.
- Finding check: new — the 12-14 to 12-18 items have no verdict. Line 1703 kept the *enumerate* batching ("review-sweep batching: already-implemented and kept"), which is a different step. Only `provider_outage` has an id on this ref.

§14 cross-reference: the batched helpers (`_fetch_candidate_issue_details_graphql`, `_fetch_linked_pr_status_graphql`) are not involved. The verdict-wait alert already caches the lease holder per base (`review_sweep_head_gate.sh:735-741`).

## Prompt Cache & Memory System

| Scope | `cache_hit_rate` (OpenRouter) | Usage-available rate / coverage | `claude_cache_hit_rate` | Claude read / write |
|---|---|---|---|---|
| All | null (1 of 5 calls has no usage) | 0.912514 / 0.8 | 0.942866 | 23,281,191 / 1,410,398 |
| implement | null | — | 0.964299 | 16,397,140 / 606,859 |
| review_autofix | null | 0.912514 / 0.8 | 0.924616 | 5,538,787 / 451,491 |
| orchestrate | null | — | 0.822124 | 1,180,092 / 255,286 |
| clarify | null | — | 0.630567 | 165,172 / 96,762 |

- Multi-turn implement and review runs cache well. One-turn clarify and orchestrate calls write about 97k tokens that are not re-read in the same run, which is structural. Tuning is previously decided (lines 1213, 1263), so no change is proposed.
- `cache_hit_rate` is null because one review OpenRouter call (50537591241) reported no usage. The usage-available rate (0.9125 at 0.8 coverage) is the reliable figure, as intended by the 11-28-2 P1 fix.
- There is no prompt-size pressure: `CONTEXT_BUDGET_WARN` 0, and `CONTEXT_BUDGET_WARN_RATIO: 0.7` appears only as configuration (50585060949, 50584993811).
- For memory retrieval, see AI Memory Health. Retrieves cost about 300 tokens and do not threaten cache prefixes.

## Orchestrator Health

**O1: Name the waiter's own blocker when a verdict waits behind a free lease**
- **Evidence.** In sweep 50586246127:
  - `VERDICT_WAIT_ALERT pr=11175 waited_hours=6 threshold_hours=6 blocker=merge lease queue (no holder) outcome=sent`.
  - 15 PRs were skipped with `merge_lease_wait`.
  - 3 approved heads were skipped as `approved_head_final_ci_failed` (#11395 at 0 of 2, #11329 at 1 of 2, #11297 at 0 of 2), and `review_round_cap` was hit for #11230 (10 of 10).
  - The lease is free, yet a verdicted head has waited 6 h, so the alert names no actionable cause.
- **Root cause.** When the lease is not held (`review_sweep_head_gate.sh:744-745`, `:761-762`), the alert line (`:832`) prints only the generic text. It does not print the waiter's own final-CI or gate state, which would show whether it is parked on a red final CI (the 12-12 AUD-001 un-park path) or starved.
- **Exact change.** On the no-holder branch, append `waiter_ci_final=<state>` from the row the function already receives. The sweep's PR snapshot rows carry `ci_final_state` (read at `review_final_ci_sweep.sh:548`); that this is the same row shape is an inference. Print `unknown` when the field is absent. No API call.
- **Impact.** Every no-holder alert says whether the PR is parked or starved, which is the input the merge-lease work needs.
- **Risk.** An additive log key; the Telegram text is unchanged.
- Finding check: new — issue #11342 introduced the no-holder text, and no verdict covers waiter state on that line. The cause is present at `:832`.

**Other indicators**
- **Poller.** 348 runs, 0 failed, 36 cancelled (10.3%), p95 1,750 s. One coding-workflows tick (50585444867) was cancelled before its first step after 460 s. No poll hang was seen this window, so the 12-19 O1 (job timeout, `orchestrate_poll.yml:127-130`, still unset) is not re-raised here.
- **Validate on tele-funtoken #6797.** 2 more timeouts (R1).
- **Consumer auto-heal (tele-funtoken 50585409452).** 19 of 20 processed sources sit at `reason=human_review` while 21 are `skipped_budget`. This is consumer code outside this repository.
- **Merge train.** Free on every consumer base (`waiters=0`).
- **Indicators to track:** `VERDICT_WAIT_ALERT … waiter_ci_final=` counts (after O1), validate timeouts per tracking issue (after R1), `ai_memory.fail_open_ops` (after M1), and `REVIEW_FINAL_CI_SWEEP_BASE_SYNC skipped_by_reason` (after G1).

## Pipeline Flow Bottlenecks

**P1: Pass the triggering `event` through to the analysis view**
- **Evidence.** 997 of 2,329 runs (43%) are `other`, mostly skipped wrappers:

  | Family | Skipped of total |
  |---|---|
  | `check_failure_triage` | 276 of 280 |
  | `workflow_failure_heal` | 174 of 183 |
  | `clarify` | 118 of 130 |
  | `orchestrate_clarify_respond` | 109 of 113 |
  | `implement` | 103 of 112 |
  | `plan` | 102 of 111 |

  Under §26, skipped runs still flood the queue and the API. Without the trigger, nobody can tell which event type (`workflow_run`, `issue_comment`, `issues`) produces the volume, or whether a trigger filter exists for it.
- **Root cause.** The collector stores `row["event"]` (`collect_workflow_logs.py:1255`, `:1642`), but `_normalized_run_view` (`analyze_workflow_logs.py:234-246`) drops it.
- **Exact change.**
  ```python
  event = run.get("event")
  if isinstance(event, str) and re.fullmatch(r"[a-z_]{1,40}", event):
      view["event"] = event
  ```
- **Impact.** Skipped-run volume and fan-out bursts become attributable by trigger with no API calls.
- **Risk.** Additive.
- Finding check: new — the 12-19 P1 has no verdict. The cause is present at `analyze_workflow_logs.py:235-246`.

**Bottleneck map, ordered by end-to-end impact**
1. **Queueing.** CI waits hours before running (12,600 s p50 recorded runner wait against about 732 s of compute per job), and control-plane jobs wait 4–13 min on hosted labels. Next step: S1 to diagnose; the consumer sweep jobs are already fixed on this ref.
2. **Validate retries and timeouts.** 22,200 slot-seconds were lost to 2 cancelled runs with no diagnosis (R1).
3. **Review and merge.** 15 lease-wait skips, 3 approved heads with red final CI, and a 6 h verdict wait (O1, G1). Review/autofix p95 is 3,640 s and wall-clock p99 is 2,535,240 ms.
4. **Implement.** p95 1,267 s, with Semble missing in 8 queries (C1).
5. **Clarify and plan.** Mostly skipped runs (P1). The clarify that did run (50584916547) spent 6.5 of its 10.7 min in the runner queue.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows (truncated)
- **Runs.** 992 runs: 429 success, 3 failed (0.30%), 32 cancelled, 528 other. p50 10 s, p95 2,780 s.
- **Bottlenecks.** CI holds 539 jobs and 394,506 slot-seconds over 11 sampled runs, running 13,631–23,486 s each. Hosted queueing hits the review gate, CI quick and clarify.
- **Failures.**
  - CI 50550329752 (`Orchestrate poll process offloaded unit tests`)
  - CI 50564271058 (delta shard 0)
  - CI 50540696150 (`Checkout repository` after 1,132 s; not selected)
- **Cost.** Claude $1.72.
- **Actions:**
  1. R2: Claude LOG_ANALYSIS run-logs mount. Finding check: new — same as R2 (counted once).
  2. R3: CI test identity from existing lines. Finding check: reopened — same as R3 (counted once).
  3. G1: sweep step ids and base-sync reason counts. Finding check: new — same as G1 (counted once).

### shubhodeep1/tele-funtoken-msg-scoring
- **Runs.** 452 runs: 230 success, 0 failed, 15 cancelled, 207 other. p50 23 s, p95 1,517 s.
- **Failure modes.** 2 validate timeouts on #6797, and 9 log archives returned 404.
- **Cost.** Claude $16.08 (75% of the total). OpenRouter 13,008,861 total tokens.
- **Actions:**
  1. R1: validate step timeout. Finding check: new — same as R1 (counted once).
  2. C1: MCP fallback reasons in run rows. Finding check: recurring — same as C1 (counted once).
  3. M1: fail-open op names. Finding check: new — same as M1 (counted once).

### shubhodeep1/binance-blessings
- **Runs.** 387 runs: 192 success, 0 failed, 9 cancelled, 186 other. p50 11 s, p95 934 s.
- **Bottlenecks.** `provider-outage-resume` queued 10.5 min (50585427655); this is already fixed on this ref and awaits the `@stable` sync. Clarify 50586046168 waited about 85 s for `do-runner`.
- **Cost.** Orchestrate 50585060281, $3.53.
- No prioritized actions beyond the shared fixes.

### shubhodeep1/fun-token-multi-chain
- **Runs.** 111 runs: 93 success, 2 failed (1.80%). p50 190 s, p95 763 s.
- **Failures.** `Security Dependency Audit` gate (relayer 50546992184, session-server 50544050685). This is dropped as previously decided (line 2335, outside this repository).
- No prioritized actions.

### shubhodeep1/fbc_shutdown
- **Runs.** 100 runs: 76 success, 12 failed (12.0%). p50 128 s, p95 249 s.
- **Failures.** All 12 are 0-second `tier1-*.yml` runs in two bursts (21:47:34–37 and 21:47:57–48:00). These are consumer workflow files and are dropped as previously decided (lines 2307–2308).
- No prioritized actions.

### shubhodeep1/mongo-explorer
- **Runs.** 97 runs: 74 success, 12 failed (12.4%). p50 144 s, p95 614 s.
- **Failures.** All 12 are 0-second `tier1-*.yml` runs (21:45:55–59 and 21:47:53–56). Dropped as previously decided (line 2308).
- No prioritized actions.

### shubhodeep1/multi-user-ai-agent
- **Runs.** 96 runs: 74 success, 4 failed (4.17%). p50 199 s, p95 375 s.
- **Failures.**
  - `npm Audit Gate` ×2 (50544051367, 50543846886), a consumer workflow.
  - `Finalize Project 26` › `Verify Phase 3 parity` (50544051460), a consumer workflow.
  - `AI Check Failure Triage` 50543993107 at `check_failure_triage.yml:93`. Every exit in that step prints a distinct `::error::`, but the run was not selected, so its cause is unknown.
- **Actions:**
  1. R4: `startup_failure` last in log selection, so short real failures like 50543993107 get logs. Finding check: recurring — same as R4 (counted once).

### shubhodeep1/bitsafe.io
- **Runs.** 94 runs: 75 success, 0 failed. p50 213 s, p95 427 s.
- No prioritized actions.

## Metrics Appendix

**Data gaps**
- `coding-workflows` is truncated (`page_limit_reached`).
- The run-logs folder was not mounted for the Claude engine (R2).
- 9 tele-funtoken archives returned 404.
- `log_summary` fields are truncated (11k–573k characters).
- `success_sample_rate` is 0.07.
- `analysis/recommendation-processing-report.md` was readable. The 12-13 to 12-19 optimization reports have no verdicts yet.

**Runs**

| Repo | Runs | Success | Fail (rate) | Cancelled | Other | p50 / p95 (s) |
|---|---|---|---|---|---|---|
| coding-workflows (truncated) | 992 | 429 | 3 (0.30%) | 32 | 528 | 10 / 2,780.45 |
| tele-funtoken-msg-scoring | 452 | 230 | 0 | 15 | 207 | 23 / 1,516.5 |
| binance-blessings | 387 | 192 | 0 | 9 | 186 | 11 / 933.7 |
| fun-token-multi-chain | 111 | 93 | 2 (1.80%) | 0 | 16 | 190 / 763 |
| fbc_shutdown | 100 | 76 | 12 (12.0%) | 0 | 12 | 127.5 / 249 |
| mongo-explorer | 97 | 74 | 12 (12.37%) | 0 | 11 | 144 / 613.6 |
| multi-user-ai-agent | 96 | 74 | 4 (4.17%) | 0 | 18 | 198.5 / 374.5 |
| bitsafe.io | 94 | 75 | 0 | 0 | 19 | 212.5 / 427.05 |
| **Total** | 2,329 | 1,243 | 33 (1.42%; 2.48% excluding other) | 56 | 997 | 34 / 1,640 |

**Failures by family:** `tier1_*` 24/24 (6 families × 4); `ci` 3/68 (plus 11 cancelled); `security_dependency_audit` 2/2; `npm_audit_gate` 2/2; `finalize_project_26` 1/1; `check_failure_triage` 1/280.

**Runner slots and wait** (sampled runs with a jobs payload)

| Family | Runs | Jobs | Slot-seconds | Wait p50 / p95 (s) |
|---|---|---|---|---|
| ci | 11 | 539 | 394,506 | 12,600 / 15,357 |
| nightly_validation_selftest | 1 | 6 | 24,715 | 1,030 / 1,030 |
| validate | 2 | 4 | 22,200 | 1 / 1 |
| orchestrate_poll | 36 | 108 | 18,445 | 0 / 0 |
| security_dependency_audit | 2 | 18 | 890 | 376 / 507 |

**Tokens, cache and telemetry**

| Metric | Value |
|---|---|
| `or_calls` (usage available / unavailable) | 5 (4 / 1) |
| OpenRouter prompt / completion / total | 557,951 / 59,612 / 13,008,861 |
| OpenRouter cache read / write | 11,816,367 / 574,931 |
| `cache_hit_rate` / usage-available rate / coverage | null / 0.912514 / 0.8 |
| Claude calls / turns / cost | 15 / 212 / $21.323858 |
| Claude input / output / cache read / cache write | 340 / 251,169 / 23,281,191 / 1,410,398 |
| `claude_cache_hit_rate` | 0.942866 |
| `codex_calls` / `codex_tokens_used` | 0 / 0 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (all, 116 samples) | 12,500 / 21,107,500 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (review_autofix, 13 samples) | 429,000 / 2,535,240 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (ci, 12 samples) | 16,607,500 / 23,276,010 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| AI memory: ops / `fail_open` / retrieve hits / avg tokens | 30 / 8 / 2 of 3 / about 296 |
| Reviewer findings | 270 review runs; 1 with lines; 0 unavailable |

**GH API:** the lowest `remaining` was 3,936 (sweep 50586246127, 108 calls, `__run_6` 62). No 429s, and 1 expected permanent 404 (`promote-cycle-frozen`).

**Semble, Serena and MCP**

| Metric | Value |
|---|---|
| `semble_query_calls` / `semble_query_bytes` | 1 / 34,764 (review 50537591241) |
| `semble_sources_total` / `static_dup_bytes` / `echo_lines_dropped` | 7 / 0 / 0 |
| `semble_bootstraps` / failed / unused / total ms | 1 / 0 / 0 / 61,994 |
| `semble_fallbacks` (contract-test / runtime; excluding disabled) | 52 (44 / 8; 52) — contract-test 4 in each of 11 CI runs; runtime 6 in 50540670546 and 2 in 50532969150 |
| Serena query / fallback / response bytes / tool calls / ms | 0 / 0 / 0 / 0 / 0 |

| MCP target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| Serena (all targets) | 0 | 0 | 0 |

Other MCP servers observed: none.

**Findings check**

| Status | Count | Items |
|---|---|---|
| new | 6 | R1, R2, M1, G1, O1, P1 |
| recurring | 2 | C1, R4 |
| reopened | 2 | S1, R3 |
| unverified | 0 | — |
| dropped: already fixed on this ref | 1 | consumer `provider-outage-resume` / `security-hold-sweep` on hosted runners (`workflow-templates/ai-review.yml:105,145`, `changelog.d/11508-…`) |
| dropped: previously decided | 7 | tier1 consumer workflows (2308); fun-token dependency audit (2335); Semble index cache restore (2299, 2329); single-turn prompt-cache tuning (1213, 1263); CI re-sharding (2004); poller `SEMBLE_AVAILABLE=false` under lazy mode (2213); issue-comment router for skipped-run volume (2390) |

Sources (on job `created_at` and queue time for `needs:`-gated jobs):
- [BuildPulse: self-hosted vs GitHub-hosted runners, queue time](https://buildpulse.io/blog/self-hosted-vs-github-hosted-runners-queue-time)
- [StarSling: high CI queue time in GitHub Actions](https://starsling.dev/github-actions/problems/high-queue-time)
- [WarpBuild: GitHub Actions queue times](https://www.warpbuild.com/guides/github-actions-queue-times)

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 1 of 270 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 1 | 10 | 2 | 1 | 0 |
| `openai/gpt-6-luna` | 1 | 6 | 0 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 1 | 8 | 0 | 0 | 0 |
