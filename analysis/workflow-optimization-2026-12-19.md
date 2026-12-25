<!-- workflow-log-analysis: window_start=2026-12-18T14:27:08Z window_end=2026-12-19T18:57:38Z run=50526650214 -->
## Executive Summary

- **Data gaps (read first).** Two repositories are **truncated**, so only part of their runs are listed: `shubhodeep1/tele-funtoken-msg-scoring` and `shubhodeep1/coding-workflows` (1,000 runs each, `page_limit_reached: true`). No repository failed. The run-logs folder `/home/runner/work/_temp/workflow-log-output` **does not exist in this sandbox** for the fourth window in a row, so no full log was readable. The collector also lost 6 tele-funtoken log archives to HTTP 404: 50522657643, 50516355188, 50510143077, 50503983784, 50497965818 and 50492175389. Every finding below comes from `analysis_context.json`, the `log_summary` fields and the current code. `insufficient_data` is false. Confidence: high.
- **Most failures are still unreadable (Reliability 1 and 3).** 20 of the 33 failures were `not_selected`. That includes all 3 validate failures (50454053918, 50442591969, 50488998595) and the review checkout failure 50441947523, whose step already prints `REVIEW_HEAD_CHECKOUT`. Meanwhile 6 log slots went to archives that returned 404. On top of that, the Claude analysis call still gets no logs folder (`workflow-log-analysis.yml:2012-2013`). Impact: about 6 more failures get logs per window, and every selected log becomes readable. Confidence: high.
- **Most CI failures already print a structured cause, but the collector ignores it (Reliability 4).** Four coding-workflows CI failures had parsed logs and still have no test identity:
  - 50476706971: `main`, `orchestrate-poll (4)`
  - 50466309325 and 50466376222: `tests-main-delta-shards (2)` on two different PRs
  - 50498301762: `Release CI gate tests`

  Three of the four steps already print a parseable line: the delta shards print `CI_MAIN_DELTA … outcome=fail reason=tests_failed|shard_timed_out`, and the orchestrate-poll step prints `::error::orchestrate-poll shard N failing tests: …` (`ci.yml:2578`). `scripts/collect_workflow_logs.py` parses none of them. The `Release CI gate tests` step prints no structured marker. Fixing the first three is collector-only. Impact: 3 of the 4 become attributable. Confidence: high.
- **Implement failures carry no failure class (Reliability 2).** Three implement runs failed at `Run Codex implementation`: 50490168426, 50497393667 and 50490328491. Their Claude telemetry shows 4–9 turns, $1.36 in total. The script picks one of seven reasons (`implement_step_run_codex_implementation.sh:1502-1517`), but only prints it as free text in `::error::` (`:1638`). Impact: implement failures can be classified across windows. Confidence: high.
- **Validate is still timing out on tele-funtoken (Reliability 5).** Six validate runs were cancelled at 11,103–11,104 s, which is the 180-minute job limit. They cover tracking issues 6790, 6797 and 6772, and all six are labelled `cancelled_before_first_step`. Inference: these timeouts are about 89% of the 74,897 sampled validate slot-seconds. Impact: each timeout names the step that was running. Confidence: medium.
- **The multi-user-ai-agent poller hung for 5.2 h (Orchestrator 1).** Run 50418774555 ran 18,582 s and failed after `Configure git auth for memory helper clones`. The poll job has no job-level `timeout-minutes`, so the default is 360 minutes. That repo also had 19 poller cancellations this window, against 0 on 12-18. Inference: those are ticks superseded while the stuck run held the concurrency group. Impact: a hung tick would release the runner and the concurrency group after 2 h instead of up to 6 h. Confidence: medium-low, because the log archive was empty.

## Speed Optimizations

No speed recommendation passes the findings check this window. The critical path, for context:

| Signal | Value |
|---|---|
| Runner wait p50 / p95 (s) | ci 13,622 / 23,525; security_dependency_audit 1,468 / 2,333; copilot 68 / 603; review_autofix 55 / 55; validate 1 / 2; orchestrate_poll 0 / 0 |
| Slot-seconds (sampled, 574,998 total) | ci 422,757 (73.5%, 586 jobs over 16 runs, about 36.6 jobs per run); validate 74,897 (13.0%); orchestrate_poll 69,356 (12.1%) |
| CI wall time | p50 1,097.5 s, p95 20,535.5 s; failed CI runs 16,021–28,779 s |

- **Hosted-runner queueing still dominates short control-plane jobs.** Examples from `log_summary`:

  | Run | Workflow | Queue time | Actual work |
  |---|---|---|---|
  | 50524715556 | Runner Scaler Health Probe | about 10.5 min | about 5 s |
  | 50524705285 | Conditional deploy monitor | about 7 min | 2 s |
  | 50525183180 | Runner Env Gap Check | 5 m 20 s (75% of the run) | — |
  | 50525772188 | Clarify | 4 m 23 s (80% of the run) | — |
  | 50525808140 | Runner Scaler Health Probe | 3 m 30 s | — |
  | 50525442782 | Heal recovery-candidates | about 3 min | 2.6 s scan |
  | 50524952920 | CI quick | about 3 min | — |
  | 50524511375 | Secret Scan | 2 m 52 s | — |
  | 50526491930 | Promote follower | about 2 min | 6 s |
  | 50525897720 | Unblock judge | 111 s | — |

  The do-runner pollers picked up jobs in about 0–3 s (for example 50525624474).
- **A burst of runs started together.** Eight `CI [pr:N] [delta]` runs were created between 08:37:31 and 08:39:38 and each ran 16,181–26,074 s. Six `Internal: AI Review & Autofix` runs were created between 08:38:04 and 08:40:14 (see Pipeline Flow P1). Inference: one upstream event fanned out to every open PR. The trigger cannot be attributed today; P1 makes it attributable.
- **Dropped (previously decided):**
  - CI re-sharding (processing report line 2004)
  - lane split (line 2301)
  - queue-time separation (line 2287)
  - Semble index-cache restore (line 2329)

  This window brings no evidence that answers those reasons.
- **Not re-raised (no evidence this window):** cadence retuning. Processing report line 800 records it as valid but risky and deferred, which is not a decision against it. This window adds no new evidence about cadence, so it is not re-raised and is not counted as dropped.

## Cost Optimizations

No cost recommendation passes the findings check. Assessment:

- **Spend (sampled rows only).**
  - Claude: 7 calls, 67 turns, $6.925.
    - Tokens: input 122, output 69,496, cache read 4,728,870, cache write 573,630. `claude_cache_hit_rate` 0.892.
    - Largest call: binance plan 50525087206 (issue 949): $3.756, 42 turns, 58,338 output tokens, hit rate 0.939.
  - OpenRouter: 0 calls. Codex: 0 calls.
- **Spend on runs that failed.** All 3 implement Claude calls belong to failed runs:

  | Run | Cost | Turns | Hit rate |
  |---|---|---|---|
  | 50490168426 | $0.570 | 9 | 0.906 |
  | 50497393667 | $0.317 | 4 | 0.842 |
  | 50490328491 | $0.471 | 4 | 0.817 |

  Their total is $1.36. Reliability 2 is the prerequisite for knowing whether this spend is a deliberate `BLOCKED` exit or a waste of retries.
- **Clarify cache rate is low.** Clarify 50525772188 had 2 calls, $1.81, and a hit rate of 0.565: it wrote 209,512 cache tokens and read 271,846. Prompt-cache tuning was rejected as under-specified (processing report lines 1213 and 1263), so this is counted as dropped, previously decided.
- **Review cost is invisible.** The large coding-workflows `Internal: AI Review & Autofix` runs (3,512–10,321 s, for example 50486161913 and 50485678403) were all `not_selected`, so review cost is not measured this window. Reliability 1 widens selection for failures only, and these runs succeeded.
- **Semble.** 0 queries, 0 bytes, 0 bootstraps, so Semble added no context and no noise. Its 44 fallbacks are all `contract-test`, 4 in each of 11 CI runs, and 0 are runtime fallbacks.
- **Serena.** 0 calls (`SERENA_ENABLED: false`).
- **Budget signals.** `BREAK_GLASS` 0 and `CONTEXT_BUDGET_WARN` 0. `retries` is 0 on every row.

## Reliability Improvements

| Family | Failures / runs | Note |
|---|---|---|
| copilot_pull_request_reviewer | 9 / 12 (75%) | Not an owned workflow; dropped (processing report lines 550, 2339) |
| security_dependency_audit (fun-token) | 6 / 6 | Outside this repo; dropped (line 2335) |
| ci (all repos) | 8 failed + 14 cancelled / 136 | 5 failures are coding-workflows (R4 covers 3 of the 4 with logs); 3 are the fun-token Services CI failures in the next row |
| validate | 3 failed + 6 cancelled / 14 | tele-funtoken 6790 / 6797 / 6772; binance 846 |
| implement | 3 / 207 | All at `Run Codex implementation` (R2) |
| orchestrate_poll | 3 / 840 | 50418774555 (5.2 h hang), 50378464011, 50377483775 (setup steps) |
| ci (fun-token Services CI) | 3 | `Test session-server`: 50483844844, 50443223791, 50446255427. Consumer test code, no in-repo change |
| review_autofix | 1 / 472 | 50441947523 at `Checkout PR head branch`. `REVIEW_HEAD_CHECKOUT` already exists (line 2264); it needs R1 to be read |

**R1: Move short startup failures and archive misses to the end of failure-log selection** (largest coverage gain)
- **Evidence.**
  - `errors[]` holds 6 tele-funtoken `missing_log_archive` 404s, spaced about 1 h 43 m apart: 50492175389 … 50522657643. None of them is in `failing_runs`.
  - Inference: they match the 2-second `AI TG Group Pool` `startup_failure` runs seen on 12-18. `tg_group_pool` has 19 runs here, all `other`, with p50 1 s.
  - These 20 real failures were `not_selected`:
    - validate: 50454053918 (4,681 s), 50442591969 (2,873 s), 50488998595
    - CI: 50474045220
    - review: 50441947523
    - dependency audit: 50485951663, 50444337127
    - session-server: 50483844844, 50443223791, 50446255427
    - Copilot: ×8
    - pollers: 50378464011, 50377483775
- **Root cause.** `select_notable_runs_for_logs` (`scripts/collect_workflow_logs.py:1836-1842`) and `select_runs_for_log_export_categories` (`:1943-1949`) order failures only by `_sort_runs_by_created_desc` (`:1781`).
- **Exact change.** Apply a stable secondary sort that keeps recency order inside each class:
  ```python
  LOG_SELECTION_SHORT_FAILURE_MAX_SECONDS = 5  # new; name checked unused

  def _failure_log_priority(run: dict[str, Any]) -> int:
      conclusion = (run.get("conclusion") or "").lower()
      duration = _to_int(run.get("duration_seconds"), 0)
      # 0 also means unknown timestamps (build_run_row :1588-1590); keep those at normal priority
      short = 0 < duration <= LOG_SELECTION_SHORT_FAILURE_MAX_SECONDS
      return 1 if conclusion == "startup_failure" or short else 0

  failed_runs = sorted(_sort_runs_by_created_desc([...]), key=_failure_log_priority)
  # same wrap for error_runs (:1943)
  ```
- **Impact.** About 6 more real failures get logs per window. Here that would be the 3 validate failures, whose `VALIDATE_ENFORCE` line feeds `validation_summary`, plus the review checkout failure. It also saves about 6 archive calls that return 404 (§14).
- **Risk and fail-open.** Low. Short failures are still selected when slots remain, and no API calls are added. A failure with missing timestamps (duration 0) keeps normal priority.
- Finding check: recurring — processing report line 1541 recorded the zero-second item as `already-implemented — in part` (404 classification and `startup_failure`). This window still loses 6 slots to 404 archives, and the recency-only sort is unchanged at `collect_workflow_logs.py:1836-1842`.

**R2: Emit a structured implement exit class and carry it into the run row** (new diagnostic logging)
- **Evidence.** These implement runs failed at `implement / implement › Run Codex implementation`, and all three had `log_download_status=success`:

  | Run | Repo / issue | Duration | Claude turns | Claude time | Notes |
  |---|---|---|---|---|---|
  | 50490168426 | fun-token, issue 1169 | 820 s | 9 | 38.8 s | |
  | 50497393667 | fun-token, issue 1172 | 802 s | 4 | 22.0 s | |
  | 50490328491 | tele-funtoken, issue 6847 | 484 s | 4 | 15.6 s | memory `push_retries_max` 2 |

  None of the rows says why the run failed. Inference: 4 short turns fits a deliberate bail (`BLOCKED` or `request_user_input`) better than 5 exhausted attempts.
- **Root cause.** The script computes seven failure reasons at `scripts/implement_step_run_codex_implementation.sh:1502-1517`:
  - attempts exhausted
  - `request_user_input`
  - `BLOCKED`
  - prompt too long, terminal (`:1509`: "retrying the same prompt cannot succeed")
  - context overflow in a resumed session, retryable (`:1511`: "a fresh re-run may succeed")
  - stuck in exploration
  - all accounts crashed

  It only posts that reason as an issue comment and prints `::error::${diag_reason}.` (`:1638`). There is no fixed-token line, and the collector has no implement parser.
- **Exact change.**
  1. Set one fixed token in each `diag_reason` branch and print it just before `:1638`. The names `IMPLEMENT_EXIT` and `implement_exit_class` are unused in the repo; `IMPLEMENT_FAILURE_TG_LEVEL` is a different identifier.
     ```bash
     implement_exit_class=attempts_exhausted   # set alongside each diag_reason branch:
     # request_user_input | blocked | prompt_too_long | prompt_too_long_resumed | stuck_exploration | all_accounts_crashed
     # prompt_too_long (:1509) is terminal; prompt_too_long_resumed (:1511) is retryable, so keep them apart
     echo "IMPLEMENT_EXIT class=${implement_exit_class} attempt=${attempt} max_attempts=${max_attempts} engine=$(printf '%s' "${implement_engine_name}" | tr 'A-Z' 'a-z')"
     ```
  2. Parse it in the collector, next to `_apply_validation_summary_from_full_logs` (`collect_workflow_logs.py:2447`), using an anchored allowlist regex that writes `run["implement_exit"] = {"class", "attempt", "max_attempts", "engine"}`.
  3. Pass it through `_normalized_run_view` (`scripts/analyze_workflow_logs.py:234`) with a fixed key allowlist, as `validation_summary` does.
  4. Register the prefix through an `agents.d/` fragment under "Stable log prefixes (contractual)" (§25).
- **Impact.** All 3 implement failures per window get a class. It also shows how much spend goes to deliberate `BLOCKED` exits versus exhausted retries.
- **Risk.** Additive only, and control flow is unchanged. A missing line leaves the field unset.
- Finding check: new — the processing report has no entry for an implement exit class (only `EDITOR_ATTEMPT_RESULT` / `REVIEWER_ATTEMPT_RESULT`, lines 1572 and 1953). The cause is present at `:1638`.

**R3: Pass the run-logs folder to the Claude LOG_ANALYSIS call**
- **Evidence.** This is the fourth report in a row (12-16, 12-17, 12-18 and this one) written without `/home/runner/work/_temp/workflow-log-output`. As a result, none of the 13 failures that did get logs could be read.
- **Root cause.**
  - The codex path builds `wla_run_logs_include_args` (`.github/workflows/workflow-log-analysis.yml:1904`) and passes it at `:1987`.
  - The Claude path at `:2012-2013` passes no `AI_ENGINE_INCLUDE_PATHS`, even though `scripts/ai_engine.sh:161` and `:492` honour it.
  - The API-redundancy call at `:3895-3896` is a separate step that never stages `RUN_LOGS_DIR` (only the main analysis step sets it, at `:1686` and `:1876-1917`), and its codex fallback passes no `--include` either. R3 does not cover it; the snippet below would pass an empty value there.
- **Exact change.**
  ```bash
  AI_ENGINE_INCLUDE_PATHS="${RUN_LOGS_DIR:-}" \
  AI_ENGINE_MODEL_HINT="${WORKFLOW_EDITOR_MODEL}" AI_ENGINE_EFFORT_HINT="" \
    claude_run_selected LOG_ANALYSIS "${CODEX_PROMPT_FILE}" "${REPORT_FILE}" "${PWD}" -- wla_codex_analyze
  ```
- **Impact.** Every selected failure (13 this window) becomes readable.
- **Fail-open.** An empty `RUN_LOGS_DIR` keeps today's behaviour.
- Finding check: new — raised in the 12-16, 12-17 and 12-18 reports, and the processing report has no verdict for them. This is a code gap, unlike the archive-missing item rejected at line 2288. The cause is present at `:2012-2013`.

**R4: Parse the CI result lines CI already prints into a `ci_test_failures` run field** (makes CI failures attributable)
- **Evidence.** These four coding-workflows CI failures have `log_download_status=success` and `log_parsed=true`, but their rows carry only a step name:

  | Run | Ref | Failed job › step | Duration |
  |---|---|---|---|
  | 50476706971 | main `CI` | `orchestrate-poll (4)` › `Orchestrate poll process unit tests` | 28,779 s |
  | 50466309325 | PR 11475 | `tests-main-delta-shards (2)` › `Run the delta test shard` | 26,074 s |
  | 50466376222 | PR 11329 | `tests-main-delta-shards (2)` › `Run the delta test shard` | 20,533 s |
  | 50498301762 | PR 11329 | `tests-hooks-and-orchestrator` › `Release CI gate tests` | 16,021 s |

  A red `main` and the same delta shard failing on two PRs a minute apart may share a cause. That is an inference that only test identity can settle.
- **Root cause.**
  - Three of the four failing steps already print structured results:
    - the delta shards (50466309325, 50466376222): `CI_MAIN_DELTA mode=run_tests outcome=fail reason=tests_failed|shard_timed_out …` (`scripts/ci_main_delta.sh:820` and `:825`; `ci_main_delta_log` at `:274-278` appends ` base=… head=… changed=… tests=…` after `reason=`), plus pytest `FAILED` / `ERROR` summary lines (`:802`)
    - `Orchestrate poll process unit tests` (50476706971, `ci.yml:2401`): a custom runner, not pytest. It prints `::error::orchestrate-poll shard N failing tests: <names>` (`ci.yml:2578`, same shape at `:3552`)
  - `CI_SUBTEST_END` is echoed only at `ci.yml:3325` and `:4799`, outside all four failing steps, so it attributes none of them.
  - `Release CI gate tests (stubbed gh; both release workflows)` (50498301762, `ci.yml:1120`) prints no structured marker.
  - `collect_workflow_logs.py`, `analyze_workflow_logs.py` and `cost_audit.py` contain no `CI_SUBTEST`, `CI_MAIN_DELTA` or `ci_test_failures` match.
- **Exact change.** Collector-only, with no edit to `ci.yml`.
  - Use regexes anchored at the line start only (the real lines carry trailing `key=value` fields, so never use an end anchor or `fullmatch`):
    - `^CI_MAIN_DELTA mode=run_tests outcome=fail reason=(tests_failed|shard_timed_out)(?: \S+)*$`
    - `^::error::orchestrate-poll shard (\d{1,3}) failing tests: ([A-Za-z0-9_ ]{1,2000})$`
    - `^CI_SUBTEST_END subtest=(\S{1,200}) elapsed_ms=(-?\d{1,10}) rc=([1-9]\d{0,2})(?: \S+)*$`, for the steps that do print it
    - the pytest node-ID regex from the 12-18 report
  - Write `run["ci_test_failures"] = {"subtests": [...], "delta_reason": str, "failed": [...], "truncated": bool}`, capped at 20 entries. Orchestrate-poll test names go into `failed`.
  - Pass it through `_normalized_run_view`.
- **Impact.** 3 of the 4 CI failures here become attributable: the two delta shards and the red `main` orchestrate-poll run. It also tells a shard timeout apart from a test failure. 50498301762 (`Release CI gate tests`) stays unattributed; covering it needs a new emission in `ci.yml`, which the line-2285 rejection still applies to, so it is not proposed.
- **Risk.** Additive. The field is bounded and only accepts a fixed character set.
- Finding check: reopened — "CI first-failing-test logging" was rejected at line 2285 because "the data gap was the absent log archive, not missing emission" and because it "would edit the hot `ci.yml`". The archives were present for all 4 failures, emission already exists for 3 of them, and this change touches only the collector.

**R5: Record the terminal step of cancelled jobs that ran steps** (validate timeouts)
- **Evidence.** These tele-funtoken validate runs were cancelled at 11,103–11,104 s, which matches `timeout-minutes: 180` plus overhead:

  | Run | Tracking issue |
  |---|---|
  | 50504477113 | 6790 |
  | 50467217508 | 6790 |
  | 50485138254 | 6797 |
  | 50442496547 | 6797 |
  | 50461603656 | 6797 |
  | 50442726171 | 6772 |

  All six are labelled `validate / validate › cancelled_before_first_step`. Validate runner wait was p50 1 s / p95 2 s, so these jobs almost certainly started (inference).
- **Root cause.** `_extract_cancelled_point` (`collect_workflow_logs.py:1451-1470`) labels a job `cancelled_before_first_step` from its second loop (`:1460-1465`), which runs only when no step has a `cancelled` conclusion. So in these six jobs the hung step has no conclusion at all. The function never looks at the steps that did run. `_terminal_step_of_job` (`:1386`) cannot be reused as-is: it skips steps with an empty conclusion (`:1403-1405`) and returns the last concluded step, which is the step before the hung one.
- **Exact change.** Additive only; `step_name` keeps its value (§10). Every new value is `str | None`, so the `dict[str, str | None]` return annotation (`:1451`) stays valid.
  ```python
  point: dict[str, str | None] = {"job_name": job.get("name"), "step_name": "cancelled_before_first_step"}
  if not _job_never_ran_a_step(job):
      last_step, last_conclusion = _terminal_step_of_job(job)  # last concluded step
      # The hung step is the first step with no conclusion yet.
      running_step = next((st.get("name") for st in job.get("steps") or []
                           if isinstance(st, dict) and not st.get("conclusion")
                           and isinstance(st.get("name"), str)), None)
      point.update({"last_concluded_step": last_step,
                    "last_concluded_step_conclusion": last_conclusion,
                    "running_step": running_step})
  return point
  ```
  Also bump `WORKFLOW_LOG_CACHE_CANCELLED_FAILURE_POINT_VERSION` from 1 to 2 (`:96`). Without the bump, `_cached_row_needs_cancelled_failure_point_backfill` (`:1473-1493`) keeps every cached cancelled row that already has a failure point, so the six rows named here would never be re-extracted.
- **Impact.** The 6 validate timeouts name the step that was running (`running_step`), which tells a validator stuck in a model call apart from a lost runner. Inference: those timeouts hold about 66,600 runner slot-seconds.
- Finding check: new — terminal-step attribution was applied only to `extract_failure_point` (line 2334). The 12-18 R4 for the cancelled path has no verdict, and the cause is present at `:1460-1465`.

**Not re-raised (no evidence this window):**
- Semble fallback reasons in run rows (12-18 R5): this window has 0 runtime fallbacks.
- `ci_shallow_fetch_base.sh` for 50474045220: it already retries 3 times and prints a distinct `::error::` per cause (`:70`, `:80`, `:109`, `:126`, `:131`). Dropped: already fixed on this ref; R1 is what gets the log read.

## AI Memory Health

| Metric | Value |
|---|---|
| Rows with telemetry | 4 (3 implement failures, 1 issue_pr_status) |
| `retrieve` ops / hits | 3 / 3 (100% with `records_selected > 0`) |
| `estimated_tokens` | 400, 400, 333 (average 378); budget not visible without logs |
| `keyword_method` | plain 3, llm 0, none 0 |
| `fail_open` | 1: coding-workflows Issue-PR Status Sync 50526490407 (`ops 1`, `fail_open 1`) |
| `disabled` / `unavailable` | 0 / 0 |
| `push_retries_max` | 2 (tele-funtoken implement 50490328491); 0 elsewhere |

**M1: Keep the op name of fail-open memory entries in the run summary**
- **Evidence.** The only memory op in 50526490407 (PR #11499 status sync) failed open, and the row cannot say which op it was. The run's `log_summary` saw no `AI_MEMORY_TELEMETRY` line because about 62K characters were truncated.
- **Root cause.** `_ai_memory_from_full_logs` (`collect_workflow_logs.py:2572-2573`) only increments `summary["fail_open"]`. The validated `payload["op"]` (`:2482-2485`, `AI_MEMORY_TELEMETRY_OP_RE`) is discarded.
- **Exact change.**
  - Add a bounded `fail_open_ops: dict[str, int]` (at most 8 keys; op names already match `[a-z][a-z0-9_-]{0,63}`).
  - Copy and re-validate it in `_copy_ai_memory` and the cleaner (`:520-548`), as `keyword_method` is handled.
- **Impact.** Every fail-open memory op becomes attributable. Fail-open semantics are unchanged.
- **Risk.** Additive field; cached rows without the key stay valid.
- Finding check: new — line 1745 lists the fields `AI_MEMORY_TELEMETRY` carries, but no verdict covers keeping the op name in the run-row summary. The cause is present at `:2572-2573`.

The remaining runs show no memory lines in their visible `log_summary`, but those logs were truncated by 33K–1.37M characters. The low coverage is therefore a selection and truncation gap, not missing emission.

## GH API Call Audit

| Run | Signal |
|---|---|
| binance AI Review [pr:947] codex-agent 50524775770 | `GH_PAT_BUDGET phase=end remaining=3930 used_in_job=138 calls_in_job=7 paginated_in_job=4`; `GH_PR_READ_CACHE hits=1 misses=3`. Inference: `used_in_job` counts other users of the same PAT in that interval |
| Runner Env Gap Check 50525183180 | `ENV_GAP_CHECK … jobs=24 api_calls=162` (93 on 12-18), across 7 repos. Per-job log reads cannot be batched through GraphQL |
| binance post-merge validate dispatch 50524507778 | `used_in_job=6 calls_in_job=2` |
| binance cancel_on_pr_close 50524507819 | `file_list_fetches=0 … active_listing_calls=0` |
| Promote follower 50526491930 | One non-retried 404, `GH_API_RETRY outcome=permanent … git/ref/tags/promote-cycle-frozen`; the tag's absence is the normal state |
| workflow_integrity 50524772024 / 50524510013 | One `statuses` POST each |
| Collector | 6 log-archive GETs returned 404 (R1 removes them from the front of the queue) |

No HTTP 429 or secondary rate limit appears in any visible log, and the lowest `remaining` value was 3,930. No GH API recommendation passes this window. The 12-18 item to give the sweep's steps an `id:` is not re-raised, because no review-sweep run was summarised in this window.

## Prompt Cache & Memory System

| Scope | `cache_hit_rate` (OpenRouter) | `claude_cache_hit_rate` | Claude read / write tokens |
|---|---|---|---|
| All | null (0 OpenRouter calls) | 0.892 | 4,728,870 / 573,630 |
| plan (binance 50525087206) | null | 0.939 | 3,593,380 / 233,804 |
| implement (3 failed runs) | null | 0.869 | 863,644 / 130,314 |
| clarify (50525772188) | null | 0.565 | 271,846 / 209,512 |

- **Multi-turn runs cache well.** Plan reached 0.939 over 42 turns.
- **Short calls cache poorly.** Clarify reached 0.565 over 8 turns across 2 calls. This fits the 12-18 finding that one-turn prompts write cache tokens that are never read again. Tuning was rejected earlier (lines 1213 and 1263), so no change is proposed.
- **No prompt-size pressure.** `CONTEXT_BUDGET_WARN` 0 and `BREAK_GLASS` 0. The review gate runs show `CONTEXT_BUDGET_WARN_RATIO: 0.7` as configuration only.
- **Memory retrieval** cost 333–400 tokens per hit at 100% hit rate; see AI Memory Health.

## Orchestrator Health

**O1: Give the poll job a job-level timeout taken from a repo variable**
- **Evidence.**
  - multi-user-ai-agent poller 50418774555 failed after 18,582 s.
  - Its terminal step is `Configure git auth for memory helper clones`, which concluded success, and the archive is empty.
  - The step after it is `Setup Node.js` (`orchestrate_poll.yml:707`), and no later step concluded.
  - Normal poll ticks take p50 381 s / p95 1,291 s.
  - The same repository had 19 cancelled poller runs out of 182 this window, against 0 out of 152 on 12-18. Inference: queued ticks were superseded while this run held `ai-orchestrate-poll-${{ github.repository }}` (`:133`, `cancel-in-progress: false`).
- **Root cause.** The `poll` job (`:127-128`) sets no `timeout-minutes`. Only steps (`:475`, `:1759`) and the other jobs (`:3276`, `:3377`) have one, so a hung tick can hold the runner and the concurrency group for up to 360 minutes.
- **Exact change.** Use a literal value. A `fromJSON(vars.<NAME> || '120')` form was considered and rejected: `||` only covers an unset or empty variable, a non-numeric value makes `fromJSON` fail, and then the poll job would not start at all. No workflow here uses that form; every existing `timeout-minutes` is a literal.
  ```yaml
    poll:
      runs-on: ${{ vars.PIPELINE_RUNS_ON == 'do-runner' && 'do-runner' || 'ubuntu-latest' }}
      # A hung tick holds ai-orchestrate-poll-<repo> (cancel-in-progress: false) and its
      # runner; 50418774555 ran 18,582 s against a 1,291 s p95.
      timeout-minutes: 120
  ```
- **Impact.** A hung tick frees the runner and the concurrency group after 2 h instead of up to 6 h, which stops about 3 h of superseded ticks per incident.
- **Risk and rollback.** Revert the one line to roll back. 120 minutes is about 5.6 times the poll p95. A timeout does not by itself name the hung step: the six validate timeouts in R5 show no step with a `cancelled` conclusion, so attributing the hang depends on R5's `running_step`. Confidence is medium-low because the empty archive hides the hung step.
- Finding check: new — the processing report has no verdict on a poll job-level timeout. Line 1712 covers CI job timeouts only. The cause is present at `orchestrate_poll.yml:127-134`.

Other indicators (observations only):
- **Validate is not converging on tele-funtoken.**
  - Tracking 6790: 2 failures (50454053918, 50442591969) and 2 timeouts.
  - Tracking 6797: 3 timeouts, continuing from 12-18.
  - Tracking 6772: 1 timeout.
  - binance tracking 846: 1 failure (50488998595).
  - Validate overall: 5 successes in 14 runs. R1 and R5 are the smallest diagnostic steps.
- **Unblock judge.** Item 11003 is holding (`stop=needs-human op=hold hold=pr_on_branch ref=11008@main`, 50525897720).
- **Claude pool.** `TEAM1 five_hour=0.38 seven_day=0.79 status=allowed_warning`; 13 accounts are selectable.
- **Merge train.** `MERGE_TRAIN_RELEASE_SUMMARY examined=0 released=0` (50524507819).
- **Semble on pollers.** `SEMBLE_AVAILABLE=false` under lazy mode (50525789512, 50525584664 and others). Dropped: previously decided (line 2403).
- **Indicators to track:** validate successes per tracking issue per day; `validation_summary.status`; `IMPLEMENT_EXIT class=` counts (after R2); the poller cancellation rate per repo; and `ai_memory.fail_open_ops` (after M1).

## Pipeline Flow Bottlenecks

| Stage | Runs | Outcome | p50 / p95 (s) | Dominant overhead |
|---|---|---|---|---|
| clarify | 246 | 34 success, 212 other | 1 / 187 | Hosted-runner queue on real runs (50525772188: 80% of its time) |
| plan | 209 | 31 success, 178 other | 1 / 917.8 | Compute (50525087206: 496 s, 42 turns) |
| implement | 207 | 25 success, 3 failed, 179 other | 1 / 1,506.4 | Unclassified failures (R2) |
| review_autofix | 472 | 471 success, 1 failed | 698 / 5,480.65 | Compute in coding-workflows reviews (3,512–10,321 s) |
| ci | 136 | 114 success, 8 failed, 14 cancelled | 1,097.5 / 20,535.5 | **Queueing**: runner wait p50 13,622 s, plus the 08:37 burst |
| validate | 14 | 5 success, 3 failed, 6 cancelled | 3,777 / 11,104 | 180-minute timeouts (R5) |
| orchestrate_poll | 840 | 765 success, 3 failed, 72 cancelled | 381 / 1,291.1 | One 5.2 h hang (O1) |

**P1: Pass the triggering `event` through to the analysis view**
- **Evidence.** The burst described under Speed cannot be attributed to a trigger: 8 delta CI runs (50466210995 … 50466394182, 08:37:31–08:39:38) and 6 review runs (50466258144 … 50466450290). The trigger could be a `pull_request synchronize`, a final-CI `workflow_dispatch` or a schedule.
- **Root cause.** The collector already stores the trigger (`row["event"]`, `collect_workflow_logs.py:1255` and `:1642`) and its cache logic expects it (`:3068-3079`). `_normalized_run_view` (`analyze_workflow_logs.py:235-246`) drops it.
- **Exact change.** In `_normalized_run_view`:
  ```python
  run_event = run.get("event")
  if isinstance(run_event, str) and re.fullmatch(r"[a-z_]{1,40}", run_event):
  	view["event"] = run_event
  ```
- **Impact.** Fan-out bursts and their runner cost (§26) become attributable without any new API calls.
- **Risk.** Additive and bounded.
- Finding check: new — the processing report has no entry for an `event` pass-through. The cause is present at `analyze_workflow_logs.py:235-246`.

Order by end-to-end impact:
1. CI queueing: no new lever passes; P1 makes the bursts diagnosable.
2. Validate non-convergence: R1 and R5.
3. Unattributed CI failures: R4.
4. The analysis blind spot: R1 and R3.
5. Poller hangs: O1.

Merge and conflict overhead is negligible: no merge-lease waiters, and no `RESOLVER_TERMINAL` line is visible.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Runs.** 1,000 runs (truncated): 426 success, 5 failed (0.5%), 63 cancelled. p50 11 s, p95 5,324 s.
- **Bottlenecks and failures.** CI dominates slot use and queueing. The 5 CI failures include a red `main` (50476706971), and 6 CI runs were cancelled at `final-ci-failed` after 16,181–25,248 s.
- **Cost.** Clarify 50525772188, $1.81.
- **Actions:**
  1. R4: parse the CI result lines. Finding check: reopened — same as R4 (counted once).
  2. R3: Claude LOG_ANALYSIS logs folder. Finding check: new — same as R3 (counted once).
  3. P1: `event` in run rows. Finding check: new — same as P1 (counted once).

### shubhodeep1/tele-funtoken-msg-scoring
- **Runs.** 1,000 runs (truncated): 415 success, 12 failed (1.2%), 29 cancelled. p50 9 s, p95 1,507 s.
- **Failures (12).**
  - 2 validate failures (50454053918, 50442591969).
  - 8 Copilot failures (not owned).
  - implement 50490328491.
  - review_autofix 50441947523 at `Checkout PR head branch`. Inference: this repository, because the other repositories' failures already account for their appendix totals.
- **Cancelled, not failed.** 6 validate timeouts (R5), counted in the 29 cancelled runs.
- **Data gaps.** 6 log archives returned 404.
- **Actions:**
  1. R1: selection priority. Finding check: recurring — same as R1 (counted once).
  2. R5: terminal step for cancelled jobs. Finding check: new — same as R5 (counted once).
  3. R2: implement exit class. Finding check: new — same as R2 (counted once).

### shubhodeep1/fun-token-multi-chain
- **Runs.** 829 runs: 440 success, 12 failed (1.45%). p50 17 s, p95 1,239 s.
- **Failures.**
  - Dependency audit 6/6 (outside this repo).
  - session-server tests ×3 (consumer code).
  - Copilot 50495298156 (`pre_runner_failure`).
  - Implements 50490168426 and 50497393667, $0.89 of Claude spend.
- **Actions:**
  1. R2. Finding check: new — same as R2 (counted once).
  2. R1, so the session-server failures get logs. Finding check: recurring — same as R1 (counted once).

### shubhodeep1/binance-blessings
- **Runs.** 743 runs: 359 success, 2 failed (0.27%). p50 10 s, p95 1,125 s.
- **Activity.** Plan 50525087206 is the largest Claude spend ($3.76). Validate 50488998595 failed and was not selected. Poller 50377483775 failed at `Checkout repository`.
- **Actions:**
  1. R1. Finding check: recurring — same as R1 (counted once).

### shubhodeep1/bitsafe.io
- **Runs.** 194 runs, 0 failed. p50 245 s, p95 927 s.
- **Actions:**
  1. R3, the shared fix. Finding check: new — same as R3 (counted once).

### shubhodeep1/fbc_shutdown
- **Runs.** 170 runs, 0 failed. p50 151.5 s, p95 619 s.
- **Actions:**
  1. R3, the shared fix. Finding check: new — same as R3 (counted once).

### shubhodeep1/mongo-explorer
- **Runs.** 170 runs: 1 failed (50378464011, at `Ensure workflow support source checkout for gh retry`, not selected). p50 157 s, p95 1,044 s.
- **Actions:**
  1. R1. Finding check: recurring — same as R1 (counted once).

### shubhodeep1/multi-user-ai-agent
- **Runs.** 182 runs: 1 failed (50418774555, a 5.2 h poll hang), 19 cancelled. p50 259.5 s, p95 931 s.
- **Actions:**
  1. O1: poll job timeout. Finding check: new — same as O1 (counted once).
  2. R5, which also covers cancelled poll ticks. Finding check: new — same as R5 (counted once).

## Metrics Appendix

**Runs**

| Repo | Runs | Success | Fail (rate) | Cancelled | Other | p50 / p95 (s) |
|---|---|---|---|---|---|---|
| coding-workflows (truncated) | 1,000 | 426 | 5 (0.5%) | 63 | 506 | 11 / 5,324.45 |
| tele-funtoken-msg-scoring (truncated) | 1,000 | 415 | 12 (1.2%) | 29 | 544 | 9 / 1,507.3 |
| fun-token-multi-chain | 829 | 440 | 12 (1.45%) | 3 | 374 | 17 / 1,239.2 |
| binance-blessings | 743 | 359 | 2 (0.27%) | 4 | 378 | 10 / 1,125.4 |
| bitsafe.io | 194 | 170 | 0 | 0 | 24 | 245 / 927.1 |
| multi-user-ai-agent | 182 | 150 | 1 (0.55%) | 19 | 12 | 259.5 / 930.9 |
| fbc_shutdown | 170 | 170 | 0 | 0 | 0 | 151.5 / 619.4 |
| mongo-explorer | 170 | 169 | 1 (0.59%) | 0 | 0 | 157 / 1,043.75 |
| **Total** | 4,288 | 2,299 | 33 (0.77%; 1.35% excluding other) | 118 | 1,838 | 59 / 1,884 |

**Failures by family:** copilot 9/12; security_dependency_audit 6/6; ci 8/136 (plus 14 cancelled); validate 3/14 (plus 6 cancelled); implement 3/207; orchestrate_poll 3/840 (plus 72 cancelled); review_autofix 1/472.

**Tokens, cache and telemetry**

| Metric | Value |
|---|---|
| `or_calls` (usage available / unavailable) | 0 (0 / 0) |
| OpenRouter prompt / completion / total | 0 / 0 / 0 |
| `cache_hit_rate` / coverage | null / null |
| Claude calls / turns / cost | 7 / 67 / $6.925222 |
| Claude input / output / cache read / cache write | 122 / 69,496 / 4,728,870 / 573,630 |
| `claude_cache_hit_rate` | 0.891798 |
| `codex_calls` / `codex_tokens_used` | 0 / 0 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (all, 113 samples) | 11,000 / 25,974,880 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (ci, 13 samples) | 20,543,000 / 28,454,400 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (implement, 11 samples) | 1,000 / 818,200 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (review_autofix, 4 samples) | 122,000 / 314,450 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Reviewer findings | 472 review runs; 0 with lines; 0 unavailable |

**Runner slots (sampled):** ci 422,757 s over 586 jobs in 16 runs; validate 74,897 s; orchestrate_poll 69,356 s; security_dependency_audit 2,713 s; implement 2,100 s; copilot 1,627 s; lint_exception_handling 1,303 s; review_autofix 237 s; workflow_integrity 8 s.

**GH API:** lowest `remaining` 3,930 (50524775770). Env gap check: 162 calls. Collector: 6 archive 404s. No 429s.

**Semble, Serena and MCP**

| Metric | Value |
|---|---|
| `semble_query_calls` / `semble_query_bytes` | 0 / 0 |
| `semble_sources_total` / `static_dup_bytes` / `echo_lines_dropped` | 0 / 0 / 0 |
| `semble_bootstraps` / failed / unused / total ms | 0 / 0 / 0 / 0 |
| `semble_fallbacks` (contract-test / runtime) | 44 (44 / 0): 4 in each of 11 coding-workflows CI runs (for example 50476706971 and 50466309325) |
| Serena query / fallback / response bytes / tool calls / ms | 0 / 0 / 0 / 0 / 0 |

| MCP target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| Serena (all targets) | 0 | 0 | 0 |

Other MCP servers observed: none.

**Findings check**

| Status | Count | Items |
|---|---|---|
| new | 6 | R2, R3, R5, M1, O1, P1 |
| recurring | 1 | R1 |
| reopened | 1 | R4 |
| unverified | 0 | — |
| dropped: already fixed on this ref | 3 | Semble contract-test/runtime split (line 2249); `REVIEW_HEAD_CHECKOUT` diagnostics (line 2264); `ci_shallow_fetch_base.sh` retries and per-cause errors |
| dropped: previously decided | 6 | Copilot (lines 550, 2339); fun-token dependency audit (line 2335); prompt-cache tuning (lines 1213, 1263); CI re-shard, lane split and queue-time (lines 2004, 2301, 2287); Semble index cache (line 2329); poller `SEMBLE_AVAILABLE` under lazy mode (line 2403) |

Not counted above: three items were not re-raised because this window has no evidence for them: two 12-18 items (sweep step ids; Semble fallback reasons) and cadence retuning, whose prior verdict is deferred (line 800), not a decision against it.

**Data gaps:**
- The run-logs folder is absent.
- 6 log archives returned 404.
- Two repositories are truncated.
- The processing report has no verdict sections for the 12-14 through 12-18 optimization reports, so items those reports raised are marked `new` above.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 0 of 472 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| No REVIEWER_FINDINGS lines in the window | - | - | - | - | - |
