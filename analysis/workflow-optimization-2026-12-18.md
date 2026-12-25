<!-- workflow-log-analysis: window_start=2026-12-17T13:13:29Z window_end=2026-12-18T14:27:08Z run=50311395026 -->
## Executive Summary

- **Data gaps (read first).** Two repositories are **truncated**, meaning only part of their runs are listed: `shubhodeep1/tele-funtoken-msg-scoring` and `shubhodeep1/coding-workflows` (1,000 runs each, `page_limit_reached: true`). No repository failed. The run-logs folder `/home/runner/work/_temp/workflow-log-output` **does not exist in this sandbox**, so no full log was readable. Every finding below comes from `analysis_context.json`, the `log_summary` fields and the current code. `insufficient_data` is false. Confidence: high.
- **Reliability 1: failure log slots still go to 2-second startup failures.** Eight error-log slots went to 2-second `tg_group_pool` `startup_failure` runs in tele-funtoken, and all eight returned HTTP 404 (50313831836 … 50247194464). Meanwhile 19 real failures got no log: 7 validate, 4 CI, 2 runner-image rebake, 3 dependency-audit, 1 lobby frontend and 2 Copilot. The cause is in `scripts/collect_workflow_logs.py:1836-1842` and `:1943-1949`, which order failures by recency only. Moving short startup failures to the end would give about 8 more failures a log per window and save 8 calls that return 404. Confidence: high.
- **Reliability 2: nine CI failures carry no test identity.** All nine failed in a test step:
  - `tests-system-python` legs 24 (×2), 25 (×3), 29 and 14, at "System-Python test shard".
  - `tests-main-delta-shards` legs 3 and 4.
  - Five of them, including the `main` run 50230094588, had log archives downloaded and parsed (`log_download_status=success`). Their run rows still say only "System-Python test shard".
  - Proposed fix, collector-only: parse pytest's `FAILED` lines and the existing `::error::System-Python shard N of M failed (pytest exit R)` line into the run row. This needs no change to `ci.yml`.
  - Impact: 5 of 9 CI failures become attributable even when the log folder is missing. Confidence: high.
- **Reliability 3: the Claude LOG_ANALYSIS call still gets no run-logs folder.** This report is again written without the folder. The Claude branch at `.github/workflows/workflow-log-analysis.yml:2012-2013` passes no `AI_ENGINE_INCLUDE_PATHS`; the codex branch does (`:1904`). Impact: every failure in the deep-dive set becomes readable. Confidence: high.
- **Reliability 4: four validate runs hit the 180-minute timeout and are labelled "cancelled before first step".**
  - tele-funtoken validate runs 50210133109, 50252629531, 50284209582 and 50226729445 ran 11,104–11,138 s. That is the `timeout-minutes: 180` (`.github/workflows/validate.yml:125`) plus overhead.
  - They are labelled `cancelled_before_first_step` because `_extract_cancelled_point` (`collect_workflow_logs.py:1460-1465`) uses that label for every cancelled job.
  - Fix: add terminal-step fields for cancelled jobs that ran steps. Confidence: medium; the jobs payload was not visible.
- **Runner saturation is worse and is not addressed here.** CI runner wait is p50 13,812 s / p95 18,039 s, against 5,321 s on 12-17. CI holds 1,016,888 of 1,113,603 sampled slot-seconds (91.3%), at about 47 jobs per run. Control-plane jobs wait 7–20 minutes for hosted runners. The available levers were decided earlier (see Speed), so no new CI change is proposed. Confidence: high on the measurement.

## Speed Optimizations

No speed recommendation passes the findings check this window.

**Critical path (context):**

| Signal | Value |
|---|---|
| Runner wait p50 / p95 (s) | ci 13,812 / 18,039; security_dependency_audit 674 / 681; runner_image_rebake 239 / 341; copilot 217 / 1,180; validate 2 / 70; orchestrate_poll 0 / 0 |
| Slot-seconds (sampled) | ci 1,016,888 (948 jobs / 20 runs); validate 52,320 (22 jobs / 11 runs); orchestrate_poll 34,925; runner_image_rebake 5,268; copilot 2,901; security_dependency_audit 1,301 |
| CI wall time | p50 1,119.5 s, p95 21,196 s; failed CI runs 14,698–26,876 s |

- Hosted-runner starvation now reaches every family. Examples from `log_summary`:
  - `pr-body-lint` 50312057773 queued 13m22s for about 8 s of work.
  - Runner Env Gap Check 50307403148: about 20 min.
  - Runner Scaler Health Probe 50308531756: about 15 min.
  - Heal intake 50308000888: about 15 min.
  - app-games deploy 50307555561: 14m10s.
  - Internal Orchestrate 50312173511: 10.5 min.
  - Clarify 50312808440: 7.5 min, and 50310095197: about 9 min.
  - Review sweep 50310527864: about 600 s of 709 s.
  - Unblock judge 50310987791: about 12 min.
- The do-runner pollers wait 82–110 s (for example 50311816900, 50314941422, 50313532789).
- Inference: validate's 52,320 slot-seconds are mostly the four 180-minute timeouts, about 43,000 s, which held runners and produced no verdict (Reliability 4).
- CI legs keep `fail-fast: false` (`ci.yml:2775`) with `max-parallel` 16 (`:2791`, #10580). The CI runs cancelled after 4.4–6.5 h at `final-ci-failed` (50237776572 at 23,358 s; 50247599850; 50226347607; 50218753424; 50248037859; 50253511141) are slot use with no result. No change is proposed without logs that show what held them.
- **Dropped (previously decided):** CI re-sharding (processing report line 2004), lane split (line 2301), queue-time separation (line 2287) and the Semble index-cache restore (lines 2299, 2329). This window brings no evidence that answers those reasons.

## Cost Optimizations

No cost recommendation passes the findings check. Assessment:

- **Spend (sampled rows only).** Claude: $6.75 over 7 calls and 62 turns. That is 7 calls with 122 input, 63,664 output, 9,909,051 cache-read and 436,873 cache-write tokens. OpenRouter: 0 calls. Codex: 0 calls.
- **Why spend looks low.** The spend is low because the large reviews were not selected for logs, not because work fell. The coding-workflows `Internal: AI Review & Autofix` runs of 4,400–9,698 s (for example 50243858423 and 50244282021) were all `not_selected`. The 6 review_autofix rows with telemetry are gate or outage-probe runs.
- **implement 50293898885 (tele-funtoken, issue 6827).** $4.84, 57 turns, `claude_cache_hit_rate` 0.979. This is healthy caching.
- **Short one-turn calls show a low hit rate.**
  - clarify: 3 calls, $1.09, hit 0.284, 134,025 write / 53,211 read tokens, 353 output tokens.
  - orchestrate 50312173511: 2 calls, $0.82, hit 0.274.
  - clarify 50310095197: 1 call, $0.364, 44,725 cache-write tokens for 131 output tokens.
  - Inference: about 45k tokens of each one-turn prompt are written to cache and never read again in that run.
  - Prompt-cache tuning proposals were rejected as under-specified (processing report lines 1213 and 1263). This is counted as dropped, previously decided.
- **Semble.** 4 queries and 54,628 bytes (about 13.7 KB per query), from 8 sources. `static_dup_bytes` is 0 and `echo_lines_dropped` is 0. All of it is in fun-token orchestrate_poll 50311086307. Semble adds small, non-duplicated context, so it is not noise. The 2 bootstraps took 159,232 ms (about 79.6 s each) on the poller's critical path.
- **Serena.** No calls (`SERENA_ENABLED: false`).
- **Budget signals.** `BREAK_GLASS` 0 and `CONTEXT_BUDGET_WARN` 0. `retries` is 0 on every row.

## Reliability Improvements

| Family | Failures / runs | Note |
|---|---|---|
| copilot_pull_request_reviewer | 9 / 11 (82%) | Not an owned workflow; dropped (processing report lines 550, 2339) |
| validate (tele-funtoken) | 7 failed + 4 cancelled / 11 | 0 successes; tracking 6797 ×7, 6772 ×3, 6790 ×1 |
| ci (coding-workflows) | 10 / 88 (9 in failing_runs) | All at a test step |
| security_dependency_audit (fun-token) | 3 / 3 | Outside this repo; dropped (line 2335) |
| runner_image_rebake | 2 / 3 | 50215684524, 50223685008; `rebake.sh` already logs `REBAKE outcome=failed reason=` |
| ci (fun-token, Lobby Frontend) | 1 | 50174605694, `Test lobby-frontend` |

**R1 — Move short startup failures to the end of failure-log selection** (largest coverage gain)
- **Evidence.**
  - `errors[]` holds 8 `missing_archive` 404s. All are tele-funtoken `AI TG Group Pool` runs of 2 s that ended in `startup_failure`: 50313831836, 50303469570, 50294353570, 50284288857, 50274674413, 50265057942, 50255953604 and 50247194464.
  - These real failures were `not_selected`:
    - validate 50212478372 (2,803 s), 50198763780 (2,737 s), 50185016905, 50178366851, 50192389185, 50192604112, 50198582962
    - CI 50236793657, 50222343776, 50237079713, 50224908443
    - rebake 50215684524 and 50223685008
    - dependency audit 50192054401, 50191930294 and 50222245778
    - lobby frontend 50174605694
    - Copilot 50233159280, 50223764163, 50217673767, 50216847006
- **Root cause (selection logic).** `select_notable_runs_for_logs` (`scripts/collect_workflow_logs.py:1836-1842`) and `select_runs_for_log_export_categories` (`:1943-1949`) sort failures only by `created_at` descending (`_sort_runs_by_created_desc`, `:1781-1790`). A burst of fresh 2-second startup failures therefore outranks every earlier failure that actually ran.
- **Exact fix.** Apply a stable secondary sort, so recency order is kept within each class:
  ```python
  LOG_SELECTION_SHORT_FAILURE_MAX_SECONDS = 5  # new constant; name checked unused

  def _failure_log_priority(run: dict[str, Any]) -> int:
      conclusion = (run.get("conclusion") or "").lower()
      short = _to_int(run.get("duration_seconds"), 0) <= LOG_SELECTION_SHORT_FAILURE_MAX_SECONDS
      return 1 if conclusion == "startup_failure" or short else 0

  failed_runs = sorted(_sort_runs_by_created_desc([...existing filter...]), key=_failure_log_priority)
  # same wrap for error_runs in select_runs_for_log_export_categories
  ```
- **Expected impact.** About 8 more real failures get logs per window: here the 7 validate runs plus the next CI failure. It also saves about 8 archive calls that return 404 (§14).
- **Rollback / fail-open.** Short failures are still selected when slots remain. No new API calls are added.
- Finding check: recurring — processing report line 1541 recorded the zero-second item as `already-implemented in part` (404 classification and `startup_failure`). This window still loses 8 of the error slots to 2-second 404 runs. The recency-only sort is still at `collect_workflow_logs.py:1836-1842`. The 12-08 and 12-14 reports raised the same issue and have no verdict yet.

**R2 — Put the failing test IDs and the pytest exit code of each CI failure into the run row** (makes CI failures attributable)
- **Evidence.** These 9 CI failures in coding-workflows ran 14,698–26,876 s:

  | Run | PR / ref | Failed job |
  |---|---|---|
  | 50230094588 | main `CI` | `tests-system-python (24)` |
  | 50253570710 | PR 11469 | `tests-system-python (25)` |
  | 50221292845 | PR 11467 | `tests-system-python (29)` |
  | 50242000715 | PR 11468 | `tests-main-delta-shards (4)` |
  | 50221776258 | PR 11472 | `tests-main-delta-shards (3)` |
  | 50236793657 | PR 11175 | `tests-system-python (24)` |
  | 50222343776 | PR 11329 | `tests-system-python (25)` |
  | 50237079713 | PR 11395 | `tests-system-python (14)` |
  | 50224908443 | PR 11393 | `tests-system-python (25)` |

  The first five have `log_download_status=success` and `log_parsed=true`, but their rows hold no test identity. A failure on `main` (50230094588) points to a red base or a flaky test that would also fail unrelated PRs. That is an inference: shard membership is `NR % 32` (`ci.yml:2960`), so the same leg number in different PRs need not mean the same test.
- **Root cause (collector gap).** The shard step already prints `::error::System-Python shard N of M failed (pytest exit R)` (`ci.yml:2976`). It runs pytest with `-o faulthandler_timeout=300` (`:2972`), and pytest prints `FAILED <nodeid>` short-summary lines by default. `scripts/collect_workflow_logs.py` parses none of these (no match for `pytest exit` or `FAILED tests`).
- **Exact fix.** Add a collector parser alongside `_apply_validation_summary_from_full_logs` (`:2447`). Apply it to trusted-origin runs only, and pass the field through `_normalized_run_view` in `scripts/analyze_workflow_logs.py`:
  ```python
  CI_SHARD_RESULT_LINE = re.compile(r"System-Python shard ([0-9]{1,3}) of ([0-9]{1,3}) failed \(pytest exit ([0-9]{1,3})\)")
  PYTEST_FAILED_LINE = re.compile(r"(?:^|\s)(FAILED|ERROR) (tests/[A-Za-z0-9_./-]{1,200}\.py(?:::[A-Za-z0-9_]{1,200}){0,3})")
  FAULTHANDLER_TIMEOUT_MARKER = "Timeout (0:05:00)!"
  CI_TEST_FAILURES_MAX_PER_RUN = 20
  # run["ci_test_failures"] = {"shards": [{"index": 24, "total": 32, "pytest_exit": 1}],
  #                            "failed": [...nodeids, capped], "truncated": bool,
  #                            "faulthandler_timeouts": int}
  ```
  The parser also tells a job with no `pytest exit` line apart (a timeout or a lost runner) from a test failure.
- **Expected impact.** 5 of the 9 CI failures in this window get named tests in `analysis_context.json`, even when the log folder is missing. Failures on `main` that recur across PRs become visible.
- **Rollback / fail-open.** The field is additive. A missing line leaves the field unset. Node IDs are bounded to a fixed character set.
- Finding check: reopened — "CI first-failing-test logging" was rejected at processing report line 2285 because "the data gap was the absent log archive, not missing emission" and because the change "would edit the hot `ci.yml`". Both reasons are answered: here the archives were present and parsed for 5 failures, and this change touches only the collector, not `ci.yml`.

**R3 — Pass the run-logs folder to the Claude LOG_ANALYSIS call**
- **Evidence.** This run is the third report in a row written without `/home/runner/work/_temp/workflow-log-output` (after 12-16 and 12-17). As a result, none of the 31 failures could be read in full.
- **Root cause (config).**
  - The codex path builds `wla_run_logs_include_args=(--include "${RUN_LOGS_DIR}")` (`.github/workflows/workflow-log-analysis.yml:1904`) and uses it at `:1987`.
  - The Claude path calls `claude_run_selected LOG_ANALYSIS …` at `:2012-2013` with no `AI_ENGINE_INCLUDE_PATHS`. The API-redundancy call at `:3895-3896` has the same gap.
- **Exact fix.**
  ```bash
  AI_ENGINE_INCLUDE_PATHS="${RUN_LOGS_DIR:-}" \
  AI_ENGINE_MODEL_HINT="${WORKFLOW_EDITOR_MODEL}" AI_ENGINE_EFFORT_HINT="" \
    claude_run_selected LOG_ANALYSIS "${CODEX_PROMPT_FILE}" "${REPORT_FILE}" "${PWD}" -- wla_codex_analyze
  ```
  Also emit `WLA_RUN_LOGS engine=claude included=<true|false>`.
- **Expected impact.** Every selected failure (about 8–16 per window) becomes readable.
- **Fail-open.** An empty `RUN_LOGS_DIR` gives today's behaviour.
- Finding check: new — the 12-16 and 12-17 reports raised this (12-17 Reliability 1), and the processing report has no verdict yet. The cause is present at `workflow-log-analysis.yml:2012-2013`.

**R4 — Record the terminal step for cancelled jobs that ran steps** (validate timeouts)
- **Evidence.**
  - tele-funtoken validate runs were cancelled at 11,138 s (50210133109, tracking 6772), 11,130 s (50252629531, 6797), 11,105 s (50284209582, 6797) and 11,104 s (50226729445, 6797).
  - That matches `timeout-minutes: 180` at `validate.yml:125`, so the cancel came from the job limit.
  - All four are labelled `validate / validate › cancelled_before_first_step`, and all four have `empty_archive`.
  - Validate runner wait was p50 2 s / p95 70 s across 11 runs, so these jobs most likely started. That is an inference.
- **Root cause (collector).** `_extract_cancelled_point` (`collect_workflow_logs.py:1460-1465`) labels every cancelled job without a `cancelled` step as `cancelled_before_first_step`. It never checks `_job_never_ran_a_step` (`:1374`) and never calls `_terminal_step_of_job` (`:1386`), which the failure path already uses (`:1437-1443`).
- **Exact fix.** Additive only; `step_name` keeps its value (§10):
  ```python
  point = {"job_name": job.get("name"), "step_name": "cancelled_before_first_step"}
  if not _job_never_ran_a_step(job):
      terminal_step, terminal_conclusion = _terminal_step_of_job(job)
      point.update({"steps_ran": True, "terminal_step": terminal_step,
                    "terminal_step_conclusion": terminal_conclusion})
  return point
  ```
- **Expected impact.** The 4 validate timeouts, and CI cancellations such as 50247001493, name the step that was running when the 180-minute limit hit. That separates a validator stuck in a model call from a lost runner.
- Finding check: new — terminal-step attribution was applied only to `extract_failure_point` (processing report line 2334). The cancelled path at `:1460-1465` has no verdict.

**R5 — Put Semble fallback reasons into the run row**
- **Evidence.** tele-funtoken implement 50293898885 logged 30 runtime `SEMBLE_FALLBACK` lines and 0 queries. The run row shows counts only.
- **Root cause.** `build_run_cost_telemetry` (`scripts/cost_audit.py:738-742`) copies only `RUN_COST_TELEMETRY_FIELDS` (`:235`). That tuple does not include `semble_fallback_reasons` (computed at `:880`, `:1003`, `:1079`).
- **Exact fix.** After `:740`, add:
  ```python
  telemetry["semble_fallback_reasons"] = dict(parsed.get("semble_fallback_reasons") or {})
  telemetry["serena_fallback_reasons"] = dict(parsed.get("serena_fallback_reasons") or {})
  ```
  This is safe because `aggregate_run_cost_telemetry` sums only `AGGREGATABLE_COST_FIELDS` (`:757-769`).
- **Expected impact.** It confirms whether these 30 fallbacks are the `binary-unavailable` path that PR 11173 gates. That PR is still an unreleased fragment (`changelog.d/wfopt-2026-12-11-semble-implement-gate.md`), and consumers run v1.48.0 `c4b4d6c6`.
- **Fail-open.** The field is additive. Verify that the collector's cached-row reuse keeps the key.
- Finding check: recurring — R5 of the 12-11 report was recorded as applied (processing report line 2398), but the reasons still do not reach run rows in this window. The 12-14 report raised the same gap (no verdict).

**Observations (no new change):** `BREAK_GLASS` 0, `CONTEXT_BUDGET_WARN` 0 and `SERENA_PROBE` 0 across 111 wall-clock samples.
- The 40 Semble `contract-test` fallbacks (4 per CI run, 10 runs) are healthy fail-open behaviour, already split from runtime fallbacks. Dropped: already fixed (line 2249).
- The rebake failures already have `REBAKE outcome=failed reason=` lines (`tools/runner_scaler/bootstrap/rebake.sh:117-282`); R1 is what gets them read. Dropped: already fixed.

## AI Memory Health

Telemetry is present in 1 run row: tele-funtoken implement 50293898885.

| Metric | Value |
|---|---|
| ops / `retrieve` | 8 / 1 |
| Hit rate (`records_selected > 0`) | 1 / 1 (100%) |
| `estimated_tokens` | 446; budget not visible without logs |
| `keyword_method` | plain 1, llm 0, none 0 |
| `fail_open` / `disabled` / `unavailable` | 0 / 0 / 0 |
| `push_retries_max` | 0 |

- The `log_summary` texts for poll, review gate, clarify and orchestrate runs report no visible `AI_MEMORY_TELEMETRY` lines, but those logs were truncated by 35K–744K characters. The low coverage is therefore a selection and truncation gap, not missing emission.
- Next collection step: R1 and R3 above. No separate memory change is proposed this window.

## GH API Call Audit

| Run | Signal |
|---|---|
| Review autofix sweep 50310527864 (coding-workflows) | `GH_PAT_BUDGET phase=end remaining=4634 used_in_job=34 calls_in_job=111 paginated_in_job=29 paginated_pages=32`; `calls_by_token=pat:98,github_token:13`; `GH_PAT_STEP_CALLS top=__run_6:70,__run_3:19,__run_5:13,__run_4:6,__run_7:2` |
| Runner Env Gap Check 50307403148 | `ENV_GAP_CHECK … api_calls=93` across 7 repos |
| cancel_on_pr_close (all 7 consumers) | `file_list_fetches=0 active_listing_calls=0` |
| Promote follower 50313317029 | `GH_API_RETRY outcome=permanent … status=404 … git/ref/tags/promote-cycle-frozen` plus a `##[warning]` stderr line; absence of the tag is the normal state |
| workflow_integrity 50313692636 | 1 `statuses` POST |

No HTTP 429 or secondary rate limit appears in any visible log. The lowest `remaining` value is 4,634.

1. **Give the sweep's anonymous run steps an `id:` so `GH_PAT_STEP_CALLS` names them.**
   - **Evidence:** `__run_6` made 70 of 111 calls (63%). Earlier windows showed 128 of 158 on 12-14 and 95 of 130 on 12-17.
   - **Root cause:** in `.github/workflows/review_autofix_sweep.yml`, only `Provider outage probe and resume` has an id (`:192`). The other run steps fall back to GitHub's `__run_N` names, which cannot be mapped reliably to step names. These include `Enumerate open PRs and dispatch internal-review.yml` (`:250`), `Re-run cancelled CI failed jobs once` (`:1275`), `Ensure the final CI run on reviewed PR heads` (`:1298`) and `Re-dispatch stale security holds` (`:1353`).
   - **Change:** add unique ids, for example `enumerate_dispatch`, `rerun_cancelled_ci`, `ensure_final_ci` and `redispatch_security_holds`, after checking that no `steps.<id>` references collide. Then decide whether the per-candidate reads can move into one aliased GraphQL batch, as `_fetch_linked_pr_status_graphql` does.
   - **Estimated reduction:** none directly. If the hot step is batched, about 50–90 calls per sweep tick. Rate-limit risk is low today.
   - Finding check: new — the 12-14 and 12-17 GH API items raised this, and the processing report has no verdict. Only `provider_outage` has an id on this ref.

## Prompt Cache & Memory System

| Scope | `cache_hit_rate` (OpenRouter) | `claude_cache_hit_rate` | Claude read / write tokens |
|---|---|---|---|
| All | null (0 OpenRouter calls in sampled rows) | 0.957762 | 9,909,051 / 436,873 |
| implement | null | 0.979163 | 9,820,366 / 208,866 |
| clarify | null | 0.284183 | 53,211 / 134,025 |
| orchestrate | null | 0.274015 | 35,474 / 93,982 |

- **Multi-turn implement work caches well (0.979).** The 0.27–0.28 rate on one-turn clarify and orchestrate calls is structural: about 45k tokens are written per call and never re-read within the run. That is an inference from per-call numbers; for example 50310095197 wrote 44,725 tokens and read 17,737. Changing prompt-cache tuning was rejected earlier (lines 1213, 1263), so no change is proposed.
- **No `CONTEXT_BUDGET_WARN` pressure.** The count is 0.
- **Memory retrieval** is in AI Memory Health above. The single retrieve hit cost 446 tokens.

## Orchestrator Health

- **Validate is not converging on tele-funtoken tracking 6797.**
  - 4 failures at `Enforce validation outcome`: 50185016905, 50192389185, 50198582962 and 50212478372.
  - 3 timeouts at 180 minutes: 50226729445, 50252629531 and 50284209582.
  - These span 2026-12-17T23:38Z to 2026-12-18T11:18Z with no success. Tracking 6772 adds 2 failures and 1 timeout. Validate succeeded 0 times in 11 runs.
  - Smallest mitigation: R1 (the 7 failures get logs and their existing `VALIDATE_ENFORCE` line reaches `validation_summary`) and R4 (the timeouts name their step). A re-dispatch cap was not verified on this ref; this is a missing-context note.
- **Unblock judge.**
  - Item 11239 is held (`stop=needs-human op=hold hold=pr_on_branch ref=11240@main`, 50310987791).
  - fun-token item 945 is `operator_escalated` (50313095677).
  - Heal reports dispatched issues 1152 and 1153 with `label=ai:needs-human runs=0` (50312906825, 50313010753).
- **Claude pool.** `CLAUDE_POOL probe account=TEAM1 five_hour=0.94 … status=allowed_warning`, above the 0.85 standard gate. 12 of 13 accounts remain selectable (50313095677, 50310987791).
- **Merge lease and merge train.** Idle everywhere: `outcome=no_waiter reason=lease_free waiters=0` and `examined=0 released=0`. The tele-funtoken scan took `elapsed_ms=16736` with no work (50314959343).
- **Provider outage.** `outcome=idle` (50313956175, 50313902807).
- **Poller.** orchestrate_poll had 59 cancelled out of 743 runs (7.9%). For example, 50312421902 was cancelled before its first step after 670 s, which is consistent with a superseded queued tick (inference).
- **Indicators to track:** validate success count per tracking issue per day, `validation_summary.status` once logs are selected, `REBAKE outcome=`, `CLAUDE_POOL … allowed_warning` count, and `MERGE_LEASE_QUEUE waiters`.

## Pipeline Flow Bottlenecks

| Stage | Runs | Outcome | p50 / p95 (s) | Dominant overhead |
|---|---|---|---|---|
| clarify | 168 | 11 success, 157 skipped/other | 1 / 133.7 | Hosted queue of 7–9 min on real runs (50312808440, 50310095197) |
| plan | 153 | 12 success, 141 other | 2 / 487.8 | Mostly skipped triggers |
| implement | 155 | 12 success, 143 other | 1 / 881.8 | Compute (50293898885: 4,197 s, 57 turns) |
| review_autofix | 442 | 442 success | 278.5 / 5,258.7 | Compute in coding-workflows reviews (4,400–9,698 s); the sweep queued about 600 s |
| ci | 88 | 61 success, 10 failed, 17 cancelled | 1,119.5 / 21,196 | **Queueing**: runner wait p50 13,812 s |
| validate | 11 | 0 success, 7 failed, 4 cancelled | 2,737 / 11,134 | Timeouts (180 min) and repeated failures |
| orchestrate_poll | 743 | 684 success, 59 cancelled | 388 / 1,415 | `poll` compute (3–17 min); do-runner pickup 82–110 s |

By end-to-end impact:
1. CI queueing: no new lever passes; see Speed.
2. Validate non-convergence: R1 and R4 make it diagnosable.
3. Unattributed CI failures: R2.
4. Analysis blind spot: R3.

Merge and conflict overhead is negligible: merge leases have no waiters, and `RESOLVER_TERMINAL` is not visible in this window.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Runs.** 1,000 runs (truncated): 441 success, 17 failed (1.7%), 55 cancelled, 487 other. p50 72 s, p95 5,153.6 s.
- **Failures.** CI ×9 at test steps, Copilot ×6 (not owned), rebake ×2.
- **Cost.** Claude $1.91 over 5 calls, hit 0.28. 40 contract-test Semble fallbacks.
- **Actions:**
  1. R2: test IDs in CI rows. Finding check: reopened — same as R2 (counted once).
  2. R1: log-selection priority. Finding check: recurring — same as R1 (counted once).
  3. GH API 1: sweep step ids. Finding check: new — same as GH API 1 (counted once).

### shubhodeep1/tele-funtoken-msg-scoring
- **Runs.** 1,000 runs (truncated): 433 success, 10 failed (1.0%), 36 cancelled, 521 other. p50 10 s, p95 1,376 s.
- **Failures.** Validate ×7 plus 4 timeouts (tracking 6797, 6772, 6790); Copilot ×3. 8 log archives returned 404 on `tg_group_pool` startup failures.
- **Cost.** Claude $4.84 (implement 50293898885).
- **Actions:**
  1. R1. Finding check: recurring — same as R1 (counted once).
  2. R4: name the step running at the validate timeout. Finding check: new — same as R4 (counted once).
  3. R5: Semble fallback reasons (30 runtime fallbacks). Finding check: recurring — same as R5 (counted once).

### shubhodeep1/fun-token-multi-chain
- **Runs.** 383 runs: 269 success, 4 failed (1.0%), 1 cancelled, 109 other. p50 173 s, p95 859.9 s.
- **Failures.** Dependency audit ×3 (outside this repo; decided earlier) and lobby frontend test ×1 (50174605694, no log).
- **Semble.** The only Semble queries in the window: 4 queries, 79.6 s bootstrap each.
- **Actions:**
  1. R1, so 50174605694-type failures get logs. Finding check: recurring — same as R1 (counted once).

### shubhodeep1/binance-blessings
- 177 runs, 0 failed. p50 515 s, p95 930 s. Poll runs are 8–9 minutes of compute (50310764416, 50308180194).
- **Actions:**
  1. R3, the shared fix. Finding check: new — same as R3 (counted once).

### shubhodeep1/bitsafe.io
- 232 runs, 0 failed, 80 other. p50 201.5 s, p95 542.3 s. Poller runner pickup 93–97 s (50310972840, 50313532789).
- **Actions:**
  1. R3, the shared fix. Finding check: new — same as R3 (counted once).

### shubhodeep1/fbc_shutdown
- 152 runs, 0 failed. p50 157 s, p95 568.9 s. Poller pickup 105–110 s (50310706341, 50314941422).
- **Actions:**
  1. R3, the shared fix. Finding check: new — same as R3 (counted once).

### shubhodeep1/mongo-explorer
- 152 runs, 0 failed. p50 222.5 s, p95 789.3 s. Poller pickup 82 s (50311816900).
- **Actions:**
  1. R3, the shared fix. Finding check: new — same as R3 (counted once).

### shubhodeep1/multi-user-ai-agent
- 152 runs, 0 failed. p50 296 s, p95 631.35 s. Poller pickup 105 s (50311230524).
- **Actions:**
  1. R3, the shared fix. Finding check: new — same as R3 (counted once).

## Metrics Appendix

**Runs**

| Repo | Runs | Success | Fail (rate) | Cancelled | Other | p50 / p95 (s) |
|---|---|---|---|---|---|---|
| coding-workflows (truncated) | 1,000 | 441 | 17 (1.7%) | 55 | 487 | 72 / 5,153.6 |
| tele-funtoken-msg-scoring (truncated) | 1,000 | 433 | 10 (1.0%) | 36 | 521 | 10 / 1,376 |
| fun-token-multi-chain | 383 | 269 | 4 (1.0%) | 1 | 109 | 173 / 859.9 |
| bitsafe.io | 232 | 152 | 0 | 0 | 80 | 201.5 / 542.3 |
| binance-blessings | 177 | 167 | 0 | 0 | 10 | 515 / 930 |
| fbc_shutdown | 152 | 152 | 0 | 0 | 0 | 157 / 568.9 |
| mongo-explorer | 152 | 152 | 0 | 0 | 0 | 222.5 / 789.3 |
| multi-user-ai-agent | 152 | 152 | 0 | 0 | 0 | 296 / 631.35 |
| **Total** | 3,248 | 1,918 | 31 (0.95%; 1.5% excluding other) | 92 | 1,207 | 124 / 1,984 |

**Failures by family:** copilot 9/11; validate 7/11 (plus 4 cancelled); ci 10/88; security_dependency_audit 3/3; runner_image_rebake 2/3.

**Tokens, cache and telemetry**

| Metric | Value |
|---|---|
| `or_calls` (usage available / unavailable) | 0 (0 / 0) |
| OpenRouter prompt / completion / total | 0 / 0 / 0 |
| `cache_hit_rate` / coverage | null / null |
| Claude calls / turns / cost | 7 / 62 / $6.750562 |
| Claude input / output / cache read / cache write | 122 / 63,664 / 9,909,051 / 436,873 |
| `claude_cache_hit_rate` | 0.957762 |
| `codex_calls` / `codex_tokens_used` | 0 / 0 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (all, 111 samples) | 101,000 / 23,693,700 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (ci, 10 samples) | 21,185,500 / 26,592,950 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (review_autofix, 6 samples) | 265,500 / 695,150 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Reviewer findings | 442 review runs; 0 with lines; 0 unavailable |

**GH API:** lowest `remaining` was 4,634 (50310527864). Sweep: 111 calls, of which `__run_6` made 70. No 429s.

**Semble, Serena and MCP**

| Metric | Value |
|---|---|
| `semble_query_calls` / `semble_query_bytes` | 4 / 54,628 (about 13.7 KB per query); all in fun-token 50311086307 |
| `semble_sources_total` / `static_dup_bytes` / `echo_lines_dropped` | 8 / 0 / 0 |
| `semble_bootstraps` / failed / unused / total ms | 2 / 0 / 0 / 159,232 (about 79.6 s each) |
| `semble_fallbacks` (contract-test / runtime) | 70 (40 / 30): CI ×10 runs × 4 contract-test; implement 50293898885 × 30 runtime |
| Serena query / fallback / response bytes / tool calls / ms | 0 / 0 / 0 / 0 / 0 |

| MCP target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| Serena (all targets) | 0 | 0 | 0 |

Other MCP servers observed: none.

**Findings check**

| Status | Count | Items |
|---|---|---|
| new | 3 | R3 (Claude include path), R4 (cancelled terminal step), GH API 1 (sweep step ids) |
| recurring | 2 | R1 (log-selection priority), R5 (Semble fallback reasons in rows) |
| reopened | 1 | R2 (CI test IDs, collector-only) |
| unverified | 0 | — |
| dropped: already fixed on this ref | 2 | Semble contract-test/runtime split; rebake `REBAKE outcome=` lines |
| dropped: previously decided | 5 | Copilot reviewer (lines 550, 2339); fun-token dependency audit (2335); CI re-shard/lane split/queue separation (2004, 2301, 2287); Semble index cache (2299, 2329); prompt-cache tuning for one-turn calls (1213, 1263) |

**Data gaps**
- The run-logs folder is absent, so no full-log evidence was available (R3).
- The two repositories above are truncated.
- 19 failures were `not_selected` (R1).
- Large reviews had no token telemetry because they were not selected for logs.
- The jobs payloads for the validate timeouts were not visible, so the R4 root cause is an inference.
- `analysis/recommendation-processing-report.md` was readable. The 12-14 to 12-17 reports have no verdicts yet.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 0 of 442 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| No REVIEWER_FINDINGS lines in the window | - | - | - | - | - |
