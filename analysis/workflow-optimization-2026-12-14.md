<!-- workflow-log-analysis: window_start=2026-12-11T20:53:25Z window_end=2026-12-14T00:20:47Z run=49184038213 -->
## Executive Summary

- **Data gaps (read first).** Three repositories hit the 1,000-run page limit, so only part of their runs are listed: shubhodeep1/tele-funtoken-msg-scoring, shubhodeep1/fun-token-multi-chain and shubhodeep1/coding-workflows. No repository failed. The run-logs directory (`/home/runner/work/_temp/workflow-log-output`) does not exist in this sandbox, so I could read no deep-dive log. Every finding comes from the `analysis_context.json` run rows, the `log_summary` texts and the current repository code. `insufficient_data` is false.
- **Reliability 1: log slots still go to zero-second failures.** 16 of the 34 failures (47%) are 0-second `tg_group_pool` runs in tele-funtoken-msg-scoring. Eight of them took log slots and all eight returned HTTP 404 (49178053091 … 49133628361). Nine real failures got no log at all: 49123321027 (4,779 s), 49131684908 (4,580 s), 49088681775 (3,246 s), 48927293910, 48944697003, 48944757394, 49106753644, 49093279851 and 49128517986. Failures are still ordered by recency only (`scripts/collect_workflow_logs.py:1826-1832`, `:1933-1939`). Moving 0-second failures to the end of the queue would have given logs to 8 of those 9 runs. Confidence: high.
- **Reliability 2: engine and reviewer attempt outcomes are logged but never collected.** Issue 11234 failed three times at `implement / implement` › `Run Codex implementation` (49128517986, 49138493720, 49146650559). Each run made 2 Claude calls with 0 tokens and 0.6–0.7 s of Claude time, so Claude failed instantly. `scripts/ai_engine.sh:1185` logs `CLAUDE_POOL run … outcome= reason=` and `scripts/review_run_reviewers.sh:4406` logs `REVIEWER_ATTEMPT_RESULT … failure_class=`, but the collector parses neither. Parsing them would classify 8 of the 18 failures that actually ran (44%). Confidence: high.
- **Reliability 3: the Semble fallback reasons never reach the analysis.** The implement family logged 37 runtime `SEMBLE_FALLBACK`s and 0 queries. `parse_log` computes `semble_fallback_reasons` (12-11 R5, marked applied), but the field is missing from `RUN_COST_TELEMETRY_FIELDS` (`scripts/cost_audit.py:235-289`), so it is dropped before it reaches run rows. Confidence: high.
- **Reliability 4 / AI Memory: repeated failures with no recorded class.** Issue 6574 failed twice at `Commit changes` (49138430431, 49151787409; $1.53 of Claude spend). `scripts/implement_commit_changes.sh` has about 15 `exit 1` refusal paths but no terminal result line. Every tele-funtoken implement/validate run in the window logged exactly `fail_open=4` (5 of 5 runs), but the run row does not say which memory operation failed. Confidence: medium.
- **GH API: one step makes 81% of the sweep's calls and can't be identified.** In sweep 49182242307, `GH_PAT_STEP_CALLS top=__run_6:128` accounts for 128 of 158 calls (51 paginated). The step has no `id:`, so the counter only reports GitHub's internal name. There are no 429s, and `remaining` was 4,041. Confidence: high.
- **No speed or cost recommendation passes the findings check.** CI runner wait (p50 3,316 s) and the CI slot usage are real costs, but the matching fixes were decided earlier (see Speed Optimizations). Claude spend was $54.63 across 45 calls, with a Claude cache hit rate of 0.9505.

## Speed Optimizations

No speed recommendation passes the findings check this window.

- **Critical path (context).** Queueing dominates, not compute.
  - `runner_wait_by_family.ci` has p50 3,316 s and p95 3,361 s over 6 runs.
  - CI uses 209,135 of the 232,611 measured runner slot-seconds (89.9%). That is 306 jobs in 6 runs, about 51 jobs per run.
  - Failed CI runs 49118223395 (9,438 s) and 49118218994 (4,860 s) are far longer than the 30-minute per-leg `timeout-minutes` (`.github/workflows/ci.yml:2762`, `:3221`).
  - Fan-out is already capped: `max-parallel` is 3 for `orchestrate-poll` (`ci.yml:2759`) and `CI_SYSTEM_PYTHON_MAX_PARALLEL` defaults to 16 (`:3239`).
  - The `log_summary` texts show the account-wide queue spreading to every family:
    - `pr-body-lint` 49181152452 waited about 125 s of its 135 s run.
    - Internal poller 49181083226 waited about 13 minutes.
    - Plan 49181119744 waited 2 min 17 s.
- **Dropped candidates.**
  - Queue-time separation was rejected as measurement-only (processing report line 2287).
  - The CI lane split and the matrix/check-name sharding were rejected (lines 2301, 946).
  - The Semble index cache restore was rejected as unsafe deserialization (lines 2299, 2329).
  - This window brings no evidence that answers those reasons.
- **Micro-level note (inference).** Review `codex-agent` steps ran 25–29 minutes (49180527576, 49180497340, 49180486043) after about 2 minutes of queueing. That is model compute, inside `REVIEW_SOFT_DEADLINE_MINUTES: 210`.

## Cost Optimizations

No standalone cost recommendation passes the findings check. Assessment:

- **Spend.** Claude cost $54.63 across 45 calls:

  | Family | Cost | Calls |
  |---|---|---|
  | implement | $30.55 | 17 |
  | review_autofix | $15.22 | 18 |
  | plan | $3.53 | 2 |
  | security_audit | $2.04 | 2 |
  | clarify | $1.99 | 4 |
  | unblock_judge_dispatch | $1.30 | 2 |

  - Claude tokens: 1,068 input, 604,666 output, 69,736,843 cache read, 3,630,701 cache write.
  - OpenRouter: 8 calls, all in review 49182659614. 362,702 prompt, 34,068 completion and 1,496,878 cache-read tokens.
- **Largest runs.**
  - tele-funtoken AI Implement 49174876755: $12.36 (4 calls, 188,404 output tokens, 5,254 s).
  - 49088648455: $7.02.
  - 49138898767: $6.44.
  - coding-workflows review 49182659614: $8.07 (8 Claude calls plus 8 OpenRouter calls).
- **Avoidable reruns.** `retries` is 0 on every row, but issues are re-dispatched and fail the same way:
  - Issue 6574: two `Commit changes` failures, $0.71 + $0.82.
  - Issue 11234: three zero-token `Run Codex implementation` failures, $0.
  - Review 49180339746 spent $2.35 before its resolver provenance abort, which is a designed fail-closed park.
  - Classifying these failures is covered by R2 and R4 below.
- **Model and reasoning.** Configs show `MODEL_EDITOR: openai/gpt-6-sol` at `high` reasoning, and Claude `claude-opus-5-5` for judges. No per-model cost split exists for a downgrade case, so there is no recommendation.
- **Semble.** It is useful in review and absent in implement.
  - review_autofix: 17 queries, 511,058 bytes (about 30.1 KB per query, roughly 7.5k tokens at 4 bytes per token, an inference). 88 sources (about 5.2 per query) and `static_dup_bytes` 0, so it adds new, non-duplicated context.
  - Bootstraps: 15, totalling 238,765 ms (about 15.9 s each, down from 70.2 s on 12-02). 0 failed and 0 unused.
  - implement: 0 queries against 37 runtime fallbacks, so Semble adds nothing there. R3 is needed to tell whether that is expected lazy unavailability or a masked broken rollout.
- **Serena.** No `SERENA_*` lines and no probes, so there is no cost signal.
- **Budget signals.** `BREAK_GLASS` 0 and `CONTEXT_BUDGET_WARN` 0. There is no prompt-size pressure.

## Reliability Improvements

**R1: Move zero-second failures to the end of log selection** (largest coverage gain)
- **Failure evidence.**
  - 16 of 34 failures are `tg_group_pool` runs in tele-funtoken-msg-scoring: 0 s, no job, hourly from 08:26Z to 23:20Z on 2026-12-13.
  - Eight were selected and returned `missing_archive` (HTTP 404): 49178053091, 49171772338, 49165337987, 49159141234, 49152437204, 49146618620, 49139731131, 49133628361.
  - Nine failures that actually ran stayed `not_selected`:
    - CI 49123321027 (poll-group 0) and 49131684908 (`tests-system-python (5)`)
    - AI Review 49088681775 and 49093279851
    - Dependency Audit 48927293910
    - AI Implement 48944697003, 48944757394, 49106753644 and 49128517986
- **Root cause (selection logic).** `select_notable_runs_for_logs` and `select_runs_for_log_export_categories` sort failures only by `created_at` descending (`scripts/collect_workflow_logs.py:1826-1832`, `:1933-1939`). The newest hourly 0-second runs therefore outrank every older failure that actually ran.
- **Exact fix.** Add a stable secondary sort, so recency order is kept within each class:
  ```python
  def _failure_log_rank(run: dict[str, Any]) -> int:
      # Zero-second failures (startup failures, usually 404 archives) go last;
      # sorted() is stable, so recency order is kept within each class.
      return 1 if _to_int(run.get("duration_seconds"), 0) <= 0 else 0

  failed_runs = sorted(failed_runs, key=_failure_log_rank)   # after :1832
  error_runs = sorted(error_runs, key=_failure_log_rank)     # after :1939
  ```
- **Expected impact.** About 8 more readable failure deep-dives per window, and 8 fewer 404 log calls.
- **Rollback / fail-open.** This only reorders runs; no run is excluded. If logs are wanted for 0-second runs again, remove the extra sort.
- Finding check: new — the 12-08 R1 recommendation has no verdict yet (`analysis/workflow-optimization-2026-12-08.md` is not processed). Processing report line 1541 marks 0-second handling "already-implemented — in part", but that part is the 404/`startup_failure` classification only. The ordering is unchanged at `:1826-1832`.

**R2: Collect engine and reviewer attempt outcomes into run rows**
- **Failure evidence.**
  - Issue 11234 failed three times at `Run Codex implementation` in coding-workflows: 49128517986 (501 s), 49138493720 (702 s) and 49146650559 (468 s). The two rows with telemetry show `claude_calls` 2, `claude_cost_usd` 0, 0 tokens and `claude_duration_ms` 703 and 604.
  - The same failure step appears in fun-token 48944697003 and 48944757394, and in tele-funtoken 49106753644.
  - AI Review failed at `review / codex-agent` › `Run reviewer models` in 49088681775 (3,246 s) and 49093279851 (538 s).
- **Root cause (observability gap).**
  - `scripts/ai_engine.sh:1185` already logs `CLAUDE_POOL run role= account= outcome= reason= exit_code=`, using the `classify` verdicts in `scripts/claude_engine.py:869-906`: `auth_failed`, `usage_limit`, `crashed` with reasons `no_transcript`, `no_result` or `result_<subtype>`.
  - The `crashed` outcome exits 1 with no codex fallback (`ai_engine.sh:1202-1206`). That would explain a fast hard failure, but this is an inference.
  - `REVIEWER_ATTEMPT_RESULT … failure_class=` is logged at `scripts/review_run_reviewers.sh:4406`.
  - Neither prefix has a parser in `collect_workflow_logs.py` (the line regexes at `:120-215` don't include them).
- **Exact fix.** Add an additive `runs[].engine_attempts` summary built from the full logs the collector already downloads. Store counts only, drop the account name, and cap each map at 16 keys:
  ```python
  CLAUDE_POOL_RUN_LINE = re.compile(
      r"CLAUDE_POOL run role=(?P<role>[A-Z_]+) account=\S+ outcome=(?P<outcome>[a-z_]+) "
      r"reason=(?P<reason>[a-z0-9_]*)(?: exit_code=(?P<exit_code>-?\d+))?")
  REVIEWER_ATTEMPT_RESULT_LINE = re.compile(
      r"REVIEWER_ATTEMPT_RESULT pass=\S+ slot=\S+ attempt=\d+ model=\S+ "
      r"exit_code=(?P<exit_code>-?\d+) .*?\bfailure_class=(?P<failure_class>[a-z_]+)")
  # row: {"claude": {"<role>:<outcome>:<reason>": n}, "reviewer": {"<failure_class>": n}}
  ```
  Pass the field through `_normalized_run_view` (`scripts/analyze_workflow_logs.py`) the same way `resolver_terminal` is. `exit_code` is optional because `scripts/clarify_isolated_run.sh:447` omits it.
- **Expected impact.** Classifies 8 of the 18 failures that ran. Every later engine failure gets a cause class at no extra API cost.
- **Rollback / fail-open.** Unparsable lines are skipped and the field is left out of the row.
- Finding check: new — no verdict mentions `CLAUDE_POOL run`. The reviewer half repeats 12-08 R2, which has no verdict yet (report unprocessed). Current code: neither regex exists in `scripts/collect_workflow_logs.py`.

**R3: Carry Semble/Serena fallback reasons into run-row telemetry**
- **Failure evidence.**
  - The implement family has `semble_runtime_fallbacks` 37 and `semble_query_calls` 0.
  - tele-funtoken accounts for 33: 49088648455 ×11, 49138898767 ×8, 49174876755 ×6, 49101799877 ×6, 49151787409 ×1, 49138430431 ×1.
  - coding-workflows accounts for 4: 49138493720 ×2, 49146650559 ×2.
  - No row says why, so a healthy rare fail-open can't be told apart from a masked broken rollout.
- **Root cause (telemetry plumbing).**
  - `parse_log` builds `semble_fallback_reasons` and `serena_fallback_reasons` (`scripts/cost_audit.py:880`, `:892`, `:1079-1080`).
  - `build_run_cost_telemetry` copies only `RUN_COST_TELEMETRY_FIELDS` (`:740`), and that tuple lacks both keys (`:235-289`).
- **Exact fix.** Insert both keys before `wall_clock_p99_ms`. The tuple comment allows insertion there, and `claude_num_turns` was added the same way:
  ```python
      "claude_num_turns",
      "claude_duration_ms",
      "semble_fallback_reasons",
      "serena_fallback_reasons",
      "cache_hit_rate",
  ```
  In `aggregate_run_cost_telemetry`, sum the dicts key by key. A missing key or a non-dict value is treated as `{}`.
- **Expected impact.** All 37 implement fallbacks become attributable (for example `binary-unavailable cause=prior_bootstrap_failed` versus `disabled`). This tells us whether the 12-11 C2 gate (PR 11173) has reached consumers. Inference: consumers ran `SCRIPT_REF be4bc906…`, which may predate PR 11173.
- **Rollback / fail-open.** The fields are additive. Readers that ignore unknown keys are unaffected.
- Finding check: recurring — processing report line 2398 marks R5 (fallbacks counted by reason) "applied", but this window's run rows and aggregates still carry no reason counts. The cause is at `cost_audit.py:235-289`.

**R4: One terminal result line for implement `Commit changes` refusals**
- **Failure evidence.** AI Implement for issue 6574 failed twice at `implement / implement` › `Commit changes`: 49138430431 (938 s, $0.82) at 17:07Z and 49151787409 (995 s, $0.71) at 19:13Z. Both logs downloaded, but the run row records only the step name.
- **Root cause (observability gap).**
  - `scripts/implement_commit_changes.sh` has about 15 separate `exit 1` refusal paths, at lines 13, 133, 188, 196, 212, 315, 561, 658, 687, 739, 815, 821, 891 and 1024. Examples: files_touched scope, bulk delete, automation path, staged-support rebase and remediation no-code.
  - The `on_step_exit` trap (`:74-87`) writes the failed command only to `post_codex_validation_errors.txt`. It prints no parseable class line.
- **Exact fix.**
  ```bash
  IMPLEMENT_COMMIT_GUARD="none"          # near :70
  # before each existing `exit 1`, e.g.  IMPLEMENT_COMMIT_GUARD=files_touched_scope
  on_step_exit() {
    local exit_code="$?"
    trap - DEBUG ERR EXIT
    set +e
    echo "IMPLEMENT_COMMIT_RESULT outcome=$([ "${exit_code}" -eq 0 ] && echo ok || echo refused) exit_code=${exit_code} guard=${IMPLEMENT_COMMIT_GUARD:-unknown}"
    ...
  ```
  - Keep every existing `::error::` text unchanged.
  - Add an `IMPLEMENT_COMMIT_RESULT` regex to the collector, storing `runs[].implement_commit` as `{outcome, guard}`.
  - Register the new log prefix in an `agents.d/` fragment.
- **Expected impact.** Every `Commit changes` failure gets a guard class. Repeated refusals on the same issue (6574) become visible to the orchestrator heal and judge paths.
- **Rollback / fail-open.** The line only adds output. The exit status is unchanged.
- Finding check: new — no verdict covers a commit-refusal class. Lines 583/639 cover only the extraction of the step into the script. Current code has no terminal result line.

**R5: Record the failing step's duration in `failure_point`**
- **Failure evidence.** Five CI runs failed at `Orchestrate poll process unit tests`:

  | Run | Job | Run duration |
  |---|---|---|
  | 49118223395 | `orchestrate-poll (1)` | 9,438 s |
  | 49118218994 | `orchestrate-poll (1)` | 4,860 s |
  | 49123321027 | `orchestrate-poll (0)` | 4,779 s |
  | 49134869785 | `orchestrate-poll (0)` | 4,253 s |
  | 49143911790 | `orchestrate-poll (3)` | 4,522 s |

  - One more failed at `tests-system-python (5)` › `System-Python test shard` (49131684908).
  - The failures cluster between 13:55Z and 17:59Z on 2026-12-13, and the CI runs from 18:41Z onward succeed (49148404691, 49158675051). Inference: this was a red window that was later fixed.
  - Run duration is mostly runner wait, so the row can't show whether the step failed fast (an assertion) or near the leg's 30-minute timeout (the budget-watch pattern documented at `ci.yml:2668-2746`).
- **Root cause (observability gap).** `extract_failure_point` (`scripts/collect_workflow_logs.py:1408-1415`) returns only the job and step names. The jobs payload it already holds has each step's `started_at` and `completed_at`.
- **Exact fix.** Additive keys, taken from the jobs payload already fetched, with no new API call:
  ```python
  return {
      "job_name": job.get("name"),
      "step_name": step.get("name"),
      "step_duration_seconds": _step_duration_seconds(step),   # None when timestamps missing
      "job_duration_seconds": _step_duration_seconds(job),
  }
  ```
- **Expected impact.** All 6 CI failures, and every future step failure, can be sorted into timeout-adjacent or fast failures without the log archive. This settles the "slice took 22–28 min of 30" question per run.
- **Rollback / fail-open.** Missing timestamps give `None`, and existing readers ignore the new keys.
- Finding check: new — the earlier "CI first-failing-test logging" (processing report line 2285) was rejected because it edited the hot `ci.yml` while the real gap was the missing archive. This proposal changes only the collector, and the archive is missing again this window.

**BREAK_GLASS / CONTEXT_BUDGET_WARN.** 0 and 0 in every run. The `CONTEXT_BUDGET_WARN_RATIO: 0.7` text seen in review logs is environment configuration, not a warning.

**MCP fallbacks.**
- Semble fallbacks total 85:
  - 48 contract-test fallbacks, from CI (4 in each of 12 runs, for example 49118223395 and 49106062570). That is expected synthetic noise.
  - 37 runtime fallbacks, all in implement (see R3).
- Serena: 0 fallbacks and 0 probes.
- The orchestrate pollers in all 7 consumer repos show `SEMBLE_AVAILABLE: false` under `SEMBLE_BOOTSTRAP_MODE: lazy`. That is expected (processing report line 2213).

## AI Memory Health

`AI_MEMORY_TELEMETRY` was summarised into `ai_memory` on 11 unique run rows:

- **Retrieves.** 9 retrieves, all with `records_selected > 0`, so the hit rate is 100%.
- **Tokens.** `estimated_tokens` sum to 6,944, about 772 per retrieve:
  - 1,398 (49180339746)
  - 411 ×2 (49151787409, 49138430431)
  - 1,592 (49138493720)
  - 1,600 (49146650559)
  - 383 ×4 (tele-funtoken implement)

  The retrieve budget is not carried in the run rows, so I can't compare against it.
- **`keyword_method`.** `plain` 8, `llm` 1 (49180339746), `none` 0.
- **Flags.** `disabled` 0, `unavailable` 0, `retrieve_unavailable` 0. No zero-record retrieves.
- **`fail_open`.** 20 events, exactly 4 in each of five tele-funtoken runs: implement 49138898767, 49174876755, 49088648455 and 49101799877, and validate 49120001303.
- **Push retries.** `push_retries_max` reached 12 on review 49180339746, against the `AI_MEMORY_PUSH_RETRIES` default of 16 (`collect_workflow_logs.py:2945`).

**M1: Name the operation behind memory fail-opens and push retries**
- **Evidence.** The identical `fail_open=4` count across 5 of 5 tele-funtoken implement/validate runs points to one or more memory operations failing deterministically on that repo. A single rare fail-open would not repeat exactly like this (inference). About 18 memory ops in `scripts/memory_helpers.sh` emit `fail_open:true` (`:148` through `:969`), and the run row keeps only the total.
- **Root cause.**
  - The collector's summary loop counts `fail_open` but drops `op` and `stderr_category` (`scripts/collect_workflow_logs.py:2562-2563`).
  - It keeps only the maximum of `push_attempts - 1` and drops the bounded `push_retry_reasons` that `scripts/ai_memory_lib.py:4057` already emits (`:2587-2590`).
- **Exact change.** Inside the same loop, add bounded maps of at most 8 keys each: `fail_open_ops` (`op` → count), `fail_open_stderr_categories` (category → count) and `push_retry_reasons` (reason → count). Copy them through `_copy_ai_memory` (`:510`). This needs no new emission and no API call.
- **Expected impact.** Pins the 20 fail-opens to specific operations in one window. It also shows whether the 12-retry push was contention (a conflict) or an outage.
- **Fail-open.** Fields are additive. A malformed payload is skipped, as today.
- Finding check: reopened — fail-open aggregation was rejected as "under-specified" (processing report lines 1150, 1210) and as having "no consumer" (line 1502). The consumer now exists: `ai_memory` is passed through `_normalized_run_view` (line 2395, PR 11169). The pattern is also now specific and systematic: 4 per run in 5 of 5 runs.

## GH API Call Audit

- **Volume.** One `GH_PAT_BUDGET` sample: `review_autofix_sweep` 49182242307 had `remaining=4041`, `used_in_job=157` and `calls_in_job=158`. 51 calls were paginated. By token: `pat` 153, `github_token` 5. No HTTP 429, secondary rate limit or retry appears in any `log_summary`.
- **Hotspot.** `GH_PAT_STEP_CALLS top=__run_6:128,__run_3:14,__run_4:7,__run_5:5,__run_7:3`. One step made 81% of the job's calls. In the same tick, 41 of 43 candidates were skipped with `reason=merge_lease_wait` and 0 were dispatched.
- **§14 cross-reference.** The lease-wait alert caches the lease holder per base (`REVIEW_SWEEP_VERDICT_WAIT_LEASE_HOLDER`, `scripts/review_sweep_head_gate.sh:731-741`), so it is not an unbatched per-PR loop. I can't tell which step `__run_6` is without a name.

**G1: Give the sweep's run steps stable `id:`s so the call counter names them**
- **Evidence.** The counter keys on `GITHUB_ACTION` (`scripts/gh_helpers.sh:1058`). For a step with no `id:`, that value is GitHub's positional `__run_N`. In `.github/workflows/review_autofix_sweep.yml`, only `provider_outage` has an id. The other run steps have none, so `__run_6` is ambiguous between the enumerate, backfill, CI-rerun and final-CI sweep steps (`:146`, `:160`, `:250`, `:1256`, `:1275`, `:1298`, `:1353`, `:1366`).
- **Exact change.** Add ids that are unique within the job and don't rename any `name:`:
  - `id: sweep_budget_start` (`:146`)
  - `sweep_call_counter` (`:160`)
  - `sweep_enumerate` (`:250`)
  - `sweep_nonretryable_backfill` (`:1256`)
  - `sweep_ci_cancelled_rerun` (`:1275`)
  - `sweep_final_ci` (`:1298`)
  - `sweep_security_holds` (`:1353`)
  - `sweep_budget_end` (`:1366`)

  The workflow grows by about 300 bytes, far under the §24 guard.
- **Estimated reduction.** No calls are removed directly. It names the step that makes 128 of 158 calls, which is the prerequisite for any batching. Rate-limit risk is unchanged.
- Finding check: new — no prior verdict mentions `GH_PAT_STEP_CALLS` or step ids. The current workflow still lacks the ids.

## Prompt Cache & Memory System

- **`cache_hit_rate`.** 0.670694 for OpenRouter only (8 calls, one run, 49182659614, coverage 1.0). `claude_cache_hit_rate` is 0.9505 fleet-wide. By family:

  | Family | Claude cache hit rate |
  |---|---|
  | implement | 0.9696 |
  | plan | 0.9338 |
  | security_audit | 0.9224 |
  | review_autofix | 0.9111 |
  | clarify | 0.7793 |
  | unblock_judge_dispatch | 0.5934 |

- **Fragmentation.**
  - The low unblock-judge rate reflects short 2-turn calls that pay a full cache write each time. 49180431060 shows `cacheCreationInputTokens` 75,495 against `cacheReadInputTokens` 110,199 for `num_turns` 2. That is structural, not a variable prompt prefix (inference).
  - Clarify run 49182451002 (0.62) shows the same short-call pattern.
- **Context budget.** `CONTEXT_BUDGET_WARN` is 0, so prompt growth is not eroding cache value. `wall_clock_p50_ms` is 127,500 and `wall_clock_p99_ms` is 7,868,810 (120 samples). For review_autofix they are 1,751,000 and 2,054,560 (9 samples).
- **Memory retrieval.** 100% hit rate at about 772 tokens per retrieve (see AI Memory Health).
- **No new recommendation.** The cache-ordering asks were already implemented (processing report line 1316). The remaining low-rate families are short-call by design. M1 covers the memory side.

## Orchestrator Health

No new orchestrator recommendation passes the findings check. Indicators teams can track:

- **Merge-lease backlog.** `AUTOFIX_SWEEP_END … candidates=43 skipped_merge_lease_wait=41 dispatched=0` (49182242307). 95% of open candidate PRs were waiting for the lease at 00:01Z on 2026-12-14. Track `MERGE_LEASE_QUEUE_STARVED` and `skipped_merge_lease_wait` per tick. Lease-scan rotation and green-head un-park landed on 2026-12-12 (PRs 11219 and 11228).
- **Unblock judge outcomes.**
  - `hold=pr_on_branch` for items 10996 (49183623899), 10975 (49182186484) and 10944 (49180431060).
  - `operator_escalated` skip for item 6367 (49183141653).
  - `hold=placeholder_retired` for item 6498 (49181563016).
  - The judges hold rather than loop. All 13 Claude pool accounts returned `status=allowed`, and the highest `seven_day` usage was 0.51.
- **Resolver terminal.** One `exit_class=provenance` (PR 11204, 49180339746, `fp_tier=strict`, `fp_violations=0`, `attempts=1`). This is the designed non-retryable park (`scripts/review_conflict_resolve.sh:740-746`). It is healthy fail-closed behaviour, and a single sample does not justify the same-head breaker that was deferred earlier (line 2305).
- **Clarification and plan loops.** Clarify ran for 11242 (49180786085) and then 11243 (49182451002), and plan for 11242 succeeded in 818 s (49181119744). Per-issue `skipped` sibling runs (clarify/plan/implement/clarify-respond, 1 s each) are trigger fan-out, not loops.

## Pipeline Flow Bottlenecks

| Stage | Dominant overhead | Evidence |
|---|---|---|
| Clarify / plan | Queueing, then compute | Plan 49181119744: 2 min 17 s queue, 11 min 15 s plan step. Clarify 49182451002: about 1 s queue, about 4 min compute |
| Implement | Compute plus failed re-dispatches | 6 runs on 3 issues failed at `Run Codex implementation` (zero-token Claude on 11234). Issue 6574 refused twice at `Commit changes`. Successful tele-funtoken implements take 3,406–5,827 s |
| Review / autofix | Compute | `codex-agent` 25–29 min per run, after about 2 min queue (49180552850, 49180527576, 49180497340, 49180486043) |
| CI / final CI | Queueing (account runner pool) | `runner_wait` ci p50 3,316 s. About 51 jobs per run. 89.9% of measured slot-seconds |
| Merge | Lease serialisation | 41 of 43 sweep candidates in `merge_lease_wait` |
| Retries | None | `retries` 0 on every row |

Data-quality note (inference): `runner_wait_by_family.orchestrate_poll` reports p50 and p95 of 0 over 32 runs. The `log_summary` texts show poller waits of 100–780 s (49181083226, 49180845803, 49181038807). The 32 sampled runs are probably not those runs, since they were `jobs_fetch_status: not_required`, so don't read the 0 as "no poller queueing."

Fixes in order of end-to-end impact. These are diagnostics that unblock the next fix; none shortens the queue by itself:
1. Classify the implement and review failures. Finding check: new — same as R2: no `CLAUDE_POOL run` / `REVIEWER_ATTEMPT_RESULT` parser in `scripts/collect_workflow_logs.py`.
2. Get logs for failures that actually ran. Finding check: new — same as R1: recency-only ordering at `collect_workflow_logs.py:1826-1832`.
3. Tell timeout-adjacent CI failures from fast ones. Finding check: new — same as R5: `extract_failure_point` (`:1408-1415`) has no step duration.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Runs.** 1,000 (truncated): 439 succeeded, 10 failed (1.0%), 28 cancelled, 523 other. p50 10 s, p95 1,819 s.
- **Bottlenecks.** CI runner wait (p50 3,316 s, about 51 jobs per run). Review `codex-agent` 25–29 min.
- **Failure modes.**
  - 5 failures at `Orchestrate poll process unit tests`: 49118223395, 49118218994, 49123321027, 49134869785, 49143911790.
  - 1 at `System-Python test shard` (49131684908).
  - 3 zero-token implement failures for issue 11234.
  - 1 resolver provenance park (49180339746).
- **Cost drivers.** $24.08 Claude across 32 calls: review_autofix $15.22, plan $3.53, security_audit $2.04, clarify $1.99, unblock judge $1.30. OpenRouter: 8 calls, 2,265,904 tokens.
- **Top actions.**
  1. Collect engine and reviewer attempt outcomes (R2).
     - Finding check: new — no parser in `scripts/collect_workflow_logs.py`. 12-08 R2 has no verdict.
  2. Record the failing step's duration (R5).
     - Finding check: new — `extract_failure_point` at `:1408-1415`. The line 2285 rejection covered `ci.yml` emission only.
  3. Name the sweep steps for the call counter (G1).
     - Finding check: new — `__run_6:128` in 49182242307. No prior verdict.

### shubhodeep1/tele-funtoken-msg-scoring
- **Runs.** 1,000 (truncated): 408 succeeded, 21 failed (2.1%), 13 cancelled, 558 other. p50 8 s, p95 767.5 s.
- **Failure modes.**
  - 16 failures from `.github/workflows/ai-tg-group-pool.yml`: hourly, 0 s, no job. Eight log archives returned 404. The caller is repo-owned (the `tg_group_pool.yml` header, lines 9-13), so its fix is outside this repository and is not raised (precedent: processing report line 2308).
  - 2 AI Review failures at `Run reviewer models` (49088681775, 49093279851).
  - 2 `Commit changes` refusals on issue 6574.
  - 1 `Run Codex implementation` failure (49106753644).
- **Cost drivers.** $30.55 Claude, all from implement. The largest was 49174876755 at $12.36. Semble: 33 runtime fallbacks, 0 queries. Memory: `fail_open=4` in every implement/validate run.
- **Top actions.**
  1. Move zero-second failures to the end of log selection (R1).
     - Finding check: new — `:1826-1832` / `:1933-1939`. 12-08 R1 has no verdict; line 1541 covers classification only.
  2. Add an implement commit result line (R4).
     - Finding check: new — about 15 `exit 1` paths in `scripts/implement_commit_changes.sh` and no terminal line.
  3. Name the operations behind the memory fail-opens (M1).
     - Finding check: reopened — lines 1150, 1210 and 1502 are answered by the PR 11169 consumer and the 5-of-5 pattern.

### shubhodeep1/fun-token-multi-chain
- **Runs.** 1,000 (truncated): 526 succeeded, 3 failed (0.3%), 0 cancelled, 471 other. p50 16 s, p95 561 s.
- **Failure modes.**
  - Implement for issues 1101 and 1102 failed at `Run Codex implementation` one minute apart (48944697003, 48944757394), both `not_selected`.
  - `Dependency Audit Gate (solana)` 48927293910 failed. This is a consumer issue, previously decided (line 2335).
- **Cost drivers.** No AI telemetry on these rows.
- **Top actions.**
  1. Move zero-second failures to the end of log selection so these failures get logs (R1).
     - Finding check: new — same code and verdict status as above.
  2. Collect engine attempt outcomes (R2).
     - Finding check: new — no `CLAUDE_POOL run` parser.

### shubhodeep1/binance-blessings
- **Runs.** 464 runs, 368 succeeded, 0 failed, p50 184 s, p95 539.2 s. The poller 49182786226 waited about 33 s. No prioritized actions.

### shubhodeep1/bitsafe.io
- **Runs.** 304 runs, all succeeded. p50 192 s, p95 378.7 s. The poller 49180845803 waited about 180 s for a runner, which is account queue pressure. No prioritized actions.

### shubhodeep1/fbc_shutdown
- **Runs.** 305 runs, all succeeded. p50 121 s, p95 293.2 s. No Tier 1 failures this window, unlike earlier windows. No prioritized actions.

### shubhodeep1/mongo-explorer
- **Runs.** 294 runs, all succeeded. p50 124 s, p95 242.4 s. The poller 49181038807 waited about 134 s. No prioritized actions.

### shubhodeep1/multi-user-ai-agent
- **Runs.** 304 runs, all succeeded. p50 196 s, p95 360.1 s. The pollers 49183645713 and 49180896152 waited 100–108 s. No prioritized actions.

## Metrics Appendix

**Data gaps**
- Truncated (`page_limit_reached`): tele-funtoken-msg-scoring, fun-token-multi-chain, coding-workflows. No repository failed.
- The run-logs directory `/home/runner/work/_temp/workflow-log-output` does not exist, so no deep-dive log was readable.
- 8 log archives returned 404 (tele-funtoken `tg_group_pool`).
- `log_summary` texts are truncated (28k–1.9M chars cut).
- `analysis/recommendation-processing-report.md` was readable. The 12-02 through 12-10-3 and 12-11-2 optimization reports have no verdicts yet.

**Run counts and durations**

| Scope | Runs | Success | Failure | Fail rate | Cancelled | Other | p50 s | p95 s |
|---|---|---|---|---|---|---|---|---|
| All | 4,671 | 2,948 | 34 | 0.73% (1.12% excl. other) | 41 | 1,648 | 44 | 682 |
| coding-workflows* | 1,000 | 439 | 10 | 1.0% | 28 | 523 | 10 | 1,819.05 |
| tele-funtoken-msg-scoring* | 1,000 | 408 | 21 | 2.1% | 13 | 558 | 8 | 767.5 |
| fun-token-multi-chain* | 1,000 | 526 | 3 | 0.3% | 0 | 471 | 16 | 561.05 |
| binance-blessings | 464 | 368 | 0 | 0% | 0 | 96 | 184 | 539.2 |
| bitsafe.io | 304 | 304 | 0 | 0% | 0 | 0 | 192 | 378.7 |
| fbc_shutdown | 305 | 305 | 0 | 0% | 0 | 0 | 121 | 293.2 |
| mongo-explorer | 294 | 294 | 0 | 0% | 0 | 0 | 124 | 242.35 |
| multi-user-ai-agent | 304 | 304 | 0 | 0% | 0 | 0 | 196 | 360.1 |

\* truncated

**Failing families:** `tg_group_pool` 16/16 (100%, all 0 s), implement 8/207 (3.9%), ci 6/89 (6.7%), review_autofix 3/563 (0.53%), security_dependency_audit 1/22 (4.5%).

**Runner slots and wait**

| Family | Runs sampled | Jobs | Slot-seconds | Wait p50 / p95 s |
|---|---|---|---|---|
| ci | 6 | 306 | 209,135 | 3,316 / 3,361 |
| orchestrate_poll | 32 | 96 | 12,155 | 0 / 0 |
| review_autofix | 6 | 57 | 5,439 | 0 / 187 |
| implement | 8 | 21 | 5,384 | 2 / 107 |
| security_dependency_audit | 1 | 9 | 402 | 913 / 913 |
| workflow_integrity | 3 | 3 | 96 | 2 / 2 |

**Tokens, cost and review telemetry**

| Metric | Value |
|---|---|
| Claude calls / cost | 45 / $54.63 (implement $30.55, review_autofix $15.22, plan $3.53, security_audit $2.04, clarify $1.99, unblock judge $1.30) |
| Claude input / output / cache write / cache read | 1,068 / 604,666 / 3,630,701 / 69,736,843 |
| `claude_cache_hit_rate` | 0.9505 (implement 0.9696, review_autofix 0.9111, plan 0.9338, clarify 0.7793, unblock judge 0.5934) |
| `or_calls` (usage available / unavailable) | 8 (8 / 0) |
| OpenRouter prompt / completion / cache read / cache write / total | 362,702 / 34,068 / 1,496,878 / 372,256 / 2,265,904 |
| `cache_hit_rate` / `_usage_available` / `_coverage` | 0.670694 / 0.670694 / 1.0 |
| `codex_calls` / `codex_tokens_used` | 0 / 0 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (all, 120 samples) | 127,500 / 7,868,810 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (review_autofix, 9 samples) | 1,751,000 / 2,054,560 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| AI memory (11 rows) | 9 retrieves, 100% hit, about 772 tokens average; `keyword_method` llm 1 / plain 8 / none 0; `fail_open` 20; `push_retries_max` 12 |

**GH API**

| Signal | Value |
|---|---|
| `GH_PAT_BUDGET` sweep 49182242307 | remaining=4041, used_in_job=157, calls_in_job=158, paginated_in_job=51, pat:153 / github_token:5 |
| `GH_PAT_STEP_CALLS` | `__run_6`:128, `__run_3`:14, `__run_4`:7, `__run_5`:5, `__run_7`:3 |
| HTTP 429 / secondary rate limit | 0 seen |
| Missing-archive 404 calls | 8 |

**Semble / Serena**

| Metric | Value |
|---|---|
| `semble_query_calls` / `semble_query_bytes` | 17 / 511,058 (about 30.1 KB per query), all in review_autofix in coding-workflows |
| `semble_sources_total` / `static_dup_bytes` / `echo_lines_dropped` | 88 / 0 / 0 |
| `semble_bootstraps` / failed / unused / total ms | 15 / 0 / 0 / 238,765 (about 15.9 s each) |
| `semble_fallbacks` (contract-test / runtime) | 85 (48 / 37). Contract-test: CI, 4 per run. Runtime: implement only (tele-funtoken 33, coding-workflows 4) |
| `semble_fallback_reasons` | not in run rows (R3) |
| Serena query / fallback / response bytes / tool calls / ms | 0 / 0 / 0 / 0 / 0 |

| MCP target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| Serena (all targets) | 0 | 0 | 0 |

Other MCP servers observed: none.

**Findings check**

| Status | Count |
|---|---|
| new | 5 (R1, R2, R4, R5, G1) |
| recurring | 1 (R3) |
| reopened | 1 (M1) |
| unverified | 0 |
| dropped: already fixed on this ref | 4 (orchestrate-poll tests already a parallel job, line 1765; CI fan-out already capped by `max-parallel`; `resolver_terminal`/`ai_memory` analysis passthrough, PR 11169; implement post-Codex Semble gate, `semble_should_query`) |
| dropped: previously decided | 6 (CI queue-time separation, line 2287; CI lane split / sharding, lines 2301, 946; Semble index cache, lines 2299, 2329; fun-token dependency audit, line 2335; consumer-side `ai-tg-group-pool.yml` fix, outside repository per line 2308 precedent; poller `SEMBLE_AVAILABLE=false` under lazy mode, line 2213) |

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 0 of 563 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| No REVIEWER_FINDINGS lines in the window | - | - | - | - | - |
