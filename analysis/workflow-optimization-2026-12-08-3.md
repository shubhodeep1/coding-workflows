<!-- workflow-log-analysis: window_start=2026-12-08T14:38:39Z window_end=2026-12-08T21:40:23Z run=48161393322 -->
## Executive Summary

- **Data gaps, read first.** `coverage.repositories_failed` and `coverage.repositories_truncated` are both empty, so all 8 repositories are fully listed (1,802 runs). The run-logs directory `/home/runner/work/_temp/workflow-log-output` does not exist in this sandbox, so I could not read any `errors/`, `slow/` or `recent/` log. All evidence below comes from `analysis_context.json` run rows, the `log_summary` fields and the code on this ref. `insufficient_data=false`.
- **Speed 1 / Cost 1 (new): an implement run was probably killed at the 180-min job limit inside the pre-push gate, and the issue then had to be implemented again.**
  - coding-workflows `Internal: AI Implement [issue:10945]` 48088458085 ran 12,873 s and was cancelled at `implement / implement` › `Pre-push affected-test gate`.
  - The same issue was implemented again in 48131598266: 9,662 s and $10.64, the costliest run in the window.
  - The gate sizes itself only to its own 3,300 s step budget (`scripts/implement_step_prepush_test_gate.sh:859`). It ignores the job's `timeout-minutes: 180` (`implement.yml:168`), even though `JOB_START_EPOCH` is already exported (`implement.yml:346`).
  - Fix: clamp the gate to the job's remaining budget.
  - Impact: up to about 2.7 h and about $10 per such run.
  - Confidence: medium. The timeout is an inference from 12,873 s minus about 2,182 s of implement p95 queue wait ≈ 178 min.
- **Speed 2 (new): runner-queue saturation got much worse in this window.**
  - ci runner wait p95 was **18,840 s**, against 6,325 s this morning. CI runs 48085878137 (23,479 s), 48085732964 (21,931 s) and 48086599761 (20,894 s) were all far beyond any 30-min job limit.
  - Between 20:51 and 21:37, every summarized job queued 28–40 min for 5 s–6 min of work: 48160279549, 48159378111, 48159377320, 48159300826, 48159144203, 48159139934, 48158538710.
  - Fix: a 48 h trial of `CI_SYSTEM_PYTHON_MAX_PARALLEL=12`, a variable flip only.
  - Confidence: medium.
- **Reliability 1 (new): the CI heal test step failed twice more and still cannot be attributed.** 48085878137 and 48086599761 failed at `tests-heal-plan-and-validation` › `Workflow failure heal contract and driver tests`, which makes 4 such failures in 2 windows. Per-shard completion lines would separate a timeout from a test regression. Confidence: high on the gap.
- **Reliability 2 (reopened): 26 runtime `SEMBLE_FALLBACK`s with no bootstrap may be a masked broken path.**
  - Affected implement runs: 48088458085 (9), 48131598266 (9), 48086346251 (6) and fun-token 48102473509 (2). None of them has a `SEMBLE_BOOTSTRAP` or `SEMBLE_QUERY` line.
  - `semble_query_block` reports every silent `semble_ensure_ready` early return as `reason=binary-unavailable` (`scripts/semble_helpers.sh:225-252,329-331`).
  - Fix: add a `pre=` field naming the failed precondition. Confidence: medium.
- **Reliability 3 (reopened): review failures are still unclassified, and they cost money.** tele-funtoken `AI Review` 48105703812 spent $1.64 and then failed at `review / codex-agent` › `Run reviewer models` with no failure class. `REVIEWER_ATTEMPT_RESULT` is still not parsed by `scripts/collect_workflow_logs.py`. Failed runs spent $2.63 of the window's $57.15 Claude spend. Confidence: high.
- **AI Memory (recurring):** `scripts/analyze_workflow_logs.py` still never mentions `ai_memory`, so memory health is blank again. Confidence: high.

## Speed Optimizations

**S1. Make the pre-push affected-test gate respect the remaining job budget (critical path)**
- **Evidence:**
  - coding-workflows 48088458085 (`Internal: AI Implement [issue:10945]`): conclusion `cancelled`, failure point `implement / implement` › `Pre-push affected-test gate`, duration 12,873 s, 9 runtime Semble fallbacks.
  - The same issue was re-implemented by 48131598266 (success, 9,662 s, 6 Claude calls, $10.638897, 19.7M cache-read tokens).
- **Root cause:**
  - `implement_prepush_test_gate_main` fixes `local step_budget=3300 editor_reserve=900` (`scripts/implement_step_prepush_test_gate.sh:859`). Every clamp at `:904-913` and `:813, :826, :928, :935` is relative to `gate_started`, not to job start.
  - The job has `timeout-minutes: 180` (`.github/workflows/implement.yml:168`) and the gate step has `timeout-minutes: 60` (`:3476`). A gate that starts with less than 60 min of job budget left can be killed by the job timeout before `Commit changes` (`:3495`) pushes anything.
  - 12,873 s minus the implement p95 runner wait of 2,182 s is about 10,691 s ≈ 178 min, which matches the 180-min job limit. This is an inference: I could not read the run's queue time or the annotation.
- **Exact change:** additive and fail-open. It is modelled on the existing job-deadline pattern in `scripts/ci_main_delta.sh` (#10737).
  ```bash
  # scripts/implement_step_prepush_test_gate.sh, after line 859
  local job_timeout_s="${IMPLEMENT_JOB_TIMEOUT_SECONDS:-10800}" job_reserve_s="${PREPUSH_TEST_GATE_JOB_RESERVE_SECONDS:-1200}" job_left_s
  if [[ "${JOB_START_EPOCH:-}" =~ ^[0-9]{9,11}$ ]] && [[ "${job_timeout_s}" =~ ^[0-9]{1,6}$ ]] && [[ "${job_reserve_s}" =~ ^[0-9]{1,5}$ ]]; then
  	job_left_s=$(( job_timeout_s - ($(date +%s) - JOB_START_EPOCH) - job_reserve_s ))
  	if [ "${job_left_s}" -lt "${step_budget}" ]; then
  		implement_prepush_test_gate_log "outcome=warning reason=job_budget job_left_s=${job_left_s} step_budget=${step_budget}"
  		[ "${job_left_s}" -gt 0 ] && step_budget="${job_left_s}" || step_budget=0
  	fi
  fi
  ```
  - Add `IMPLEMENT_JOB_TIMEOUT_SECONDS: '10800'` to the gate step's `env:` in `implement.yml`, next to `PREPUSH_TEST_GATE_TIMEOUT_MINUTES`.
  - With `step_budget=0`, the existing `fit_minutes < 1` branch (`:905-909`) already logs `outcome=skipped reason=step_budget` and records UNVERIFIED. The step is `continue-on-error: true`, so commit and push still run.
  - The `PREPUSH_TEST_GATE` prefix is already registered, so no new prefix is needed.
- **Estimated savings:** avoids losing a whole run when the agent phase is slow. For issue 10945 that is about 2.7 h of end-to-end latency, plus the $10.64 rerun if the first run's change was viable (inference).
- **Risk:** low.
  - The gate is advisory (`continue-on-error: true`), and review and CI still test the pushed change.
  - If `JOB_START_EPOCH` is missing or not numeric, the clamp is skipped and today's behaviour is unchanged.
  - Rollback: delete the block.
- Finding check: new — `analysis/recommendation-processing-report.md` has only lines 1806 and 1993 on this gate (its existence and inventory parity, both `already-implemented`) and no verdict on job-budget awareness. `grep` finds no `job_budget` handling in the gate script on this ref.

**S2. Trial `CI_SYSTEM_PYTHON_MAX_PARALLEL=12` for 48 h (critical path for review/implement queueing)**
- **Evidence:**
  - `summary.runner_wait_by_family`: ci p95 **18,840 s** (4 runs), review_autofix p95 2,950 s, implement p95 2,182 s, clarify p95 1,359 s, security_codeql p50 1,345 s.
  - CI wall times of 20,894–23,479 s (48085878137, 48085732964, 48086599761) far exceed the 30-min job timeouts (`ci.yml:1668`), so they are queue time (inference).
  - The 20:51–21:37 burst queued jobs 28–40 min across 3 repos. Examples: sweep 48160279549 waited about 36.6 min, binance integrity 48159378111 about 37.2 min for 5 s of work, tele lint 48159144203 about 39.7 min for about 1 s of ruff.
- **Root cause (inference):** account-wide concurrency saturation (§26). The `tests-system-python` matrix still takes up to 16 slots per full CI run (`ci.yml:3351`, `max-parallel: ${{ fromJSON(vars.CI_SYSTEM_PYTHON_MAX_PARALLEL || '16') }}`).
- **Exact change:** set the repo variable `CI_SYSTEM_PYTHON_MAX_PARALLEL=12`. After 48 h, compare `runner_wait_seconds_max` / `_sum` (collector F1) for review_autofix, implement and clarify against this window, then keep or revert. No code change is needed.
- **Estimated savings:** a 25% drop in review p95 wait would be about 12 min per affected review run (inference). Full CI may add one shard wave (+5–10 min), but it is queue-bound already.
- **Risk:** low. It is a reversible variable, and per-leg timeouts are unchanged.
- Finding check: new — no verdict on the cap value. The same trial is in the unprocessed `analysis/workflow-optimization-2026-12-04-2.md` (S1) and `analysis/workflow-optimization-2026-12-08-2.md` (S2). The rejected "runner-queue logging" (report line 1856) is a different change.

**Micro-level, no change:** the consumer `AI Workflow Integrity` job (48159378111, 48159139934) does about 5–12 s of work. Its commit status `coding-workflows/workflow-integrity` is ruleset-required on every PR head (`workflow-templates/ai-workflow-integrity.yml:13-26`), and it already uses `cancel-in-progress: true`. There is no safe fold.

## Cost Optimizations

**C1. Avoid re-implementation after a job-timeout kill (cost side of S1)**
- **Evidence:** issue 10945's rerun 48131598266 cost $10.64 (18.6% of all Claude spend in the window, $57.15). The killed first run 48088458085 recorded no usage line (`claude_calls=0`).
- **Root cause:** same as S1.
- **Exact change:** S1.
- **Estimated savings:** about $8–11 per avoided rerun, based on the costs of 48131598266 ($10.64) and implement 48086346251 ($8.00).
- **Quality risk:** a skipped gate means one fewer pre-push signal. Review and CI still run.
- Finding check: new — see S1.

**C2. Stop paying again for unclassified review failures (depends on R3)**
- **Evidence:** failed-run spend was $2.63:
  - tele `AI Review` 48105703812, $1.637631: 2 calls, 1,403,796 cache read, plus a Semble query of 46,178 B / 8 sources / 23,481 ms bootstrap.
  - fun-token `AI Implement [issue:1059]` 48102473509, $0.731669.
  - tele `AI Clarify [issue:6195]` 48087001542, $0.25946.

  This morning's window had 13 such review failures (`analysis/workflow-optimization-2026-12-08-2.md` R2).
- **Root cause:** the failure class is never surfaced (R3), so deterministic classes cannot be routed to the existing non-retryable path.
- **Exact change:** R3 first. Routing waits for the data.
- **Estimated savings:** about $1–3 per window from the sampled telemetry. Claude telemetry covers only 10 of 153 review runs, so the true figure is likely larger (inference).
- **Quality risk:** none for the parser.
- Finding check: reopened — report line 1574 rejected collector-side work as having "no failure behind" it. This window adds 48105703812 ($1.64) to the 13 failures recorded this morning.

**Model, context and MCP assessment (no change recommended):**
- **Claude:**
  - 44 calls, $57.150468.
  - review_autofix: $36.15 over 30 calls ($1.20 per call).
  - implement: $19.93 over 12 calls ($1.66 per call; largest 48131598266 $10.64 and 48086346251 $8.00 with 108,576 output tokens over 3 calls).
  - clarify: $1.07 over 2 calls.
  - Implement's cost is driven by long sessions (cache read 33.3M), not by cache misses (read share 0.967).
- **Semble:**
  - 7 `SEMBLE_QUERY` (all `review_autofix`), 320,357 B in total (45.8 KB, about 11.4k tokens each), 49 sources (7.0 per query).
  - `static_dup_bytes_total=0` and `echo_lines_dropped=0`.
  - 7 bootstraps, 147,833 ms in total (21.1 s each), with 0 failed and 0 unused.
  - Against about 126.6k OpenRouter prompt tokens per call (1,772,215 / 14), Semble adds about 9% of non-duplicated context. It is reducing exploration, not adding noise.
  - The 26 implement runtime fallbacks added 0 bytes because they fail open. Their diagnosability is R2.
  - Restoring a cached index stays rejected on §6 grounds (report lines 2297, 2327).
- **Serena:** 0 queries, 0 fallbacks and 0 probes, so there is no signal.
- **Budget pressure:** `context_budget_warn_count=0` and `break_glass_count=0` in every run.

## Reliability Improvements

**R1. Emit a per-shard completion line in the CI heal test step**
- **Failure evidence:**
  - coding-workflows `CI [pr:10807]` 48085878137 (23,479 s) and `CI` 48086599761 (20,894 s) both failed at `tests-heal-plan-and-validation` › `Workflow failure heal contract and driver tests`, 4 min apart. Sibling `CI` 48085732964 (14:48) succeeded.
  - This morning, 48040856399 and 48040530645 failed at the same step.
  - All three CI runs carry the 4 expected contract-test Semble fallbacks.
- **Root cause category:** cannot be told apart from the available telemetry: a test regression, or the heal step exhausting the job's `timeout-minutes: 30` (`ci.yml:1668`).
  - Shards run in background subshells that write only an `.rc` file (`ci.yml:1793-1800`).
  - Results print only after every shard is reaped (`:1803-1826`), so a timeout kill leaves no per-shard evidence.
- **Exact fix:** inside the shard subshell (`ci.yml:1793-1799`):
  ```bash
  (
    shard_start="$(date +%s)"
    mapfile -t shard_tests < "/tmp/heal_shard_${shard}.txt"
    PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider \
      "${shard_tests[@]}" > "/tmp/heal_shard_${shard}.log" 2>&1
    shard_rc="$?"
    echo "${shard_rc}" > "/tmp/heal_shard_${shard}.rc"
    echo "HEAL_SHARD_DONE shard=${shard} tests=${#shard_tests[@]} rc=${shard_rc} elapsed_s=$(( $(date +%s) - shard_start ))"
  ) &
  ```
  Register `HEAL_SHARD_DONE` in an `agents.d/<id>-heal-shard-done.md` fragment under `Stable log prefixes (contractual)` (§25).
- **Expected impact:** a missing line means a timeout, and `rc!=0` names the failing shard. This splits the 4 unexplained failures into actionable classes, and gives budget-watch the per-shard timings it has noted as unreadable (#9045, #10200, #10400).
- **Rollback / fail-open:** delete the echo. Test behaviour and exit codes are unchanged.
- Finding check: new — no verdict in the processing report. `CI_SUBTEST_SLOW` (line 2298) covers only `tests/test_security_audit_workflow_contract.py`. The same change is R3 of the unprocessed `analysis/workflow-optimization-2026-12-08-2.md`, and `grep HEAL_SHARD_DONE` finds nothing on this ref.

**R2. Name the failed precondition on `SEMBLE_FALLBACK reason=binary-unavailable`**
- **Failure evidence:**
  - `semble_runtime_fallbacks=26`, all in the implement family: 48088458085 (9), 48131598266 (9), 48086346251 (6), fun-token 48102473509 (2).
  - Each of these runs has `semble_bootstraps=0` and `semble_query_calls=0`.
  - This morning's window had 0 runtime fallbacks.
- **Root cause category:** a masked precondition, not a healthy lazy-bootstrap failure.
  - Implement's `Install semble` and `Build semble index` steps are skipped in lazy mode (`implement.yml:2172,2195`), and the runtime workspace exports `SEMBLE_AVAILABLE=false` (`:349`).
  - The only implement callers of `semble_query_block` are the post-codex syntax repair (`scripts/implement_step_post_codex_syntax_repair.sh:517`) and the failure diagnose path (`scripts/implement_diagnose_post_codex_failure.sh:583`).
  - A real lazy bootstrap attempt always logs `SEMBLE_BOOTSTRAP … state=failed` (`semble_helpers.sh:280,284`), and none appeared.
  - So `semble_ensure_ready` returned through one of its silent early exits: not-lazy or disabled (`:227`), a recorded failed state (`:230`), `mkdir` (`:236`), lock fd (`:244`) or failed state after the lock (`:252`). `semble_query_block` then logs the generic `reason=binary-unavailable` (`:329-331`).
  - Inference: the fallback count tracks repair/diagnose attempts, about 9 per run on issue 10945.
- **Exact fix:** an additive diagnostic field on the existing line.
  - Set `_SEMBLE_READY_PRE` at each silent return in `semble_ensure_ready`: `pre=mode_or_disabled`, `pre=state_failed`, `pre=mkdir_failed`, `pre=lock_fd_failed`, `pre=state_failed_locked`.
  - Pass it on:
  ```bash
  # scripts/semble_helpers.sh:329-331
  if [ "${SEMBLE_AVAILABLE:-false}" != "true" ]; then
  	_semble_log_event "SEMBLE_FALLBACK" "target=${target}" "reason=binary-unavailable" "pre=${_SEMBLE_READY_PRE:-none}"
  	return 1
  fi
  ```
  - Reset `_SEMBLE_READY_PRE=""` next to `_SEMBLE_BOOTSTRAP_FALLBACK_LOGGED=false` (`:323`). The value set is fixed, so no untrusted text reaches the log.
  - `cost_audit.py` needs no change: it matches the prefix and keeps the runtime/contract-test split.
- **Expected reliability impact:** it separates "Semble intentionally unavailable in implement repair" (then gate the call with `semble_should_query` and stop logging it as a fallback) from a broken state file or lock path (a real rollout bug). One window of data decides which.
- **Rollback / fail-open:** the field is log-only, and the query path is unchanged.
- Finding check: reopened — line 2114 rejected "the per-target preflight-reason part … as instrumentation only", and line 2211 rejected poller availability as expected lazy behaviour. This window shows 26 runtime fallbacks with no bootstrap line in 4 implement runs, which is not the lazy-bootstrap path those verdicts covered.

**R3. Parse `REVIEWER_ATTEMPT_RESULT` into run rows**
- **Failure evidence:** tele-funtoken `AI Review` 48105703812 failed at `review / codex-agent` › `Run reviewer models` after 7,842 s and $1.64, with no failure class. This morning's window had 13 failures at the same step in 5 repos.
- **Root cause category:** an observability gap. `scripts/review_run_reviewers.sh` prints `REVIEWER_ATTEMPT_RESULT … failure_class=…`, but `grep REVIEWER_ATTEMPT_RESULT scripts/collect_workflow_logs.py` returns nothing on this ref.
- **Exact fix:**
  - Add a collector line regex and store `reviewer_attempts: {"failure_class": {<class>: n}, "by_model": {...}}`, with values validated as `[a-z_]+` or model slugs (log text is untrusted).
  - Carry the field in `_normalized_run_view`.
- **Expected impact:** every review failure becomes classifiable. This is the prerequisite for C2.
- **Fail-open:** when the line is missing, the field is omitted.
- Finding check: reopened — report line 1574 rejected collector-side work with "no failure behind" it. This window adds a $1.64 failure to the 13 recorded this morning (unprocessed `workflow-optimization-2026-12-08-2.md` R2).

**R4. Failures with no in-repo fix or no readable cause**
- **Evidence:**
  - fun-token-multi-chain `Security CodeQL JS-TS` › `CodeQL (javascript-typescript)` › `Enforce CodeQL severity gate`: 48145915275 and 48134514977. That is 2 of the 4 security_codeql runs (50%), plus 2 more this morning. Runner wait p50 was 1,345 s.
  - fun-token `AI Implement [issue:1059]` 48102473509 at `Run Codex implementation` (1,589 s, $0.73). The same signature occurred this morning (48022601715, issue 1051).
  - tele `AI Clarify [issue:6195]` 48087001542 at `Post clear-to-proceed comment` (2,485 s, $0.26). Issue 6195 then progressed: plan 48113473890 and implement 48122902766 both succeeded, so it recovered.
- **Root cause category:** unknown.
  - The CodeQL workflow is consumer-local and not in `workflow-templates/`.
  - The clarify step posts two comments, each a single unsafe-POST attempt with a bounded failure summary (`_gh_cmd_is_unsafe_post`, `scripts/gh_helpers.sh:2945-2957`), but that summary is in a log I cannot read.
- **Exact fix:** none proposed until logs are available.
- Finding check: unverified — the deep-dive logs were not mounted, and the consumer CodeQL workflow cannot be read from this checkout.

**BREAK_GLASS / CONTEXT_BUDGET_WARN / MCP fallbacks:**
- Both counts are 0 in every run, so there is no rubric or prompt-size pressure.
- `SEMBLE_FALLBACK`: 38 in total.
  - 12 contract-test, 4 in each CI run (48085878137, 48086599761, 48085732964). This is healthy test-only fail-open.
  - 26 runtime, all implement (R2).
- `SERENA_PROBE`: 0 ok, 0 failed, 0 skipped.

## AI Memory Health

- No `AI_MEMORY_TELEMETRY:` lines and no `ai_memory` run-row fields reach this analysis. The `log_summary` for 48159300826 and 48158538710 explicitly say none are visible, and both of those logs were truncated (by about 502,896 and 426,248 chars).
- As a result, `retrieve` hit rate, `estimated_tokens` against budget, the `keyword_method` mix, and `fail_open` / `enabled:false` counts cannot be computed.

**M1. Carry `ai_memory` (and `resolver_terminal`) through `_normalized_run_view`**
- **Evidence:** `grep ai_memory scripts/analyze_workflow_logs.py` returns no match on this ref. The collector already builds `runs[].ai_memory` (`_copy_ai_memory`, 11-28-2 M1).
- **Exact change:**
  ```python
  for _field in ("ai_memory", "resolver_terminal"):
      _val = run.get(_field)
      if isinstance(_val, (dict, list)) and _val:
          view[_field] = _val  # already bounded by the collector
  ```
- **Expected impact:** memory health and resolver exit classes become reportable from the next window. There are no new API calls.
- Finding check: recurring — 11-28-2 M1 is recorded `applied` (report line 2308), but this window again delivers no memory data to the analysis.

## GH API Call Audit

| Workflow / step | Pattern | Volume (this window) | Recommendation |
|---|---|---|---|
| `Internal: AI Review Autofix Sweep` 48160279549 › `__run_6` (inferred to be `Ensure the final CI run on reviewed PR heads` → `scripts/review_final_ci_sweep.sh`) | Per-head status reads (`:589`), base-run reads cached per base (`:236`), base-sync pass | 138 of 172 calls in the job; `used_in_job=290`, `remaining=3720`, `paginated_in_job=60` | No change. `FINAL_CI_SWEEP_MAX_PER_TICK` (default 10) already caps per-head reads; there was no 429; sweep request counters were rejected at report line 1854. |
| Same sweep › `__run_3` (`Enumerate open PRs…`) | One paginated pulls listing + run listings | 17 calls; `AUTOFIX_SWEEP_END dispatched=2 skipped_active=11 candidates=40 failures=0` | Healthy. |
| Consumer `AI Workflow Integrity` (48159378111, 48159139934) | 1 commit-status POST | 1 call per run | Healthy. |

- The `__run_N` → step mapping is an inference from GitHub's `GITHUB_ACTION` numbering of id-less script steps (`review_autofix_sweep.yml:146-1355`; `provider_outage` has an id).
- No HTTP 429, secondary rate limit or retry storm appears in any `log_summary`.
- The §14 batch helpers (`_fetch_candidate_issue_details_graphql`, `_fetch_linked_pr_status_graphql`) show no counter-evidence.
- No GH API recommendation passes the findings check this window (dropped: previously decided, line 1854).

## Prompt Cache & Memory System

- **`cache_hit_rate` (OpenRouter):** 0.85566, with coverage 1.0. That is 14,261,788 read / (1,772,215 prompt + 14,261,788 read + 633,580 write). By repo: tele-funtoken 0.896, coding-workflows 0.747.
- **Claude read share (computed):** fleet 0.918 (54.8M read / 59.7M). By family: implement 0.967, clarify 0.921, review_autofix 0.847.
- **Write-heavy outliers:**
  - coding-workflows `AI Review & Autofix [pr:10938]` 48137738057: read share 0.617, with 1,047,638 writes over 8 calls ($9.07). Round 3 also recorded `consolidator_missing` for all 3 reviewers.
  - tele `AI Review` 48114452805: 0.605.

  First-round writes cannot be told apart from prefix churn without logs. Extra cache logging was rejected (report line 1574), so it is not raised again.
- **`CONTEXT_BUDGET_WARN` = 0:** prompt growth is not eroding cache value.
- **Memory retrieval:** no data reaches the analysis (M1).
- No cache recommendation passes the findings check this window.

## Orchestrator Health

- **Poller.** orchestrate_poll ran 249 times: 116 succeeded and 133 were cancelled.
  - Every cancelled run was `cancelled_before_first_step`, with a runner-wait p50/p95 of 0 s over 133 runs.
  - Examples: 48166209712, 48164414495, 48163903152.
  - This is the concurrency group replacing a pending run (previously decided, line 1287).
  - Succeeded poll 48159300826 queued about 37 min, then worked about 6 min.
- **Phase gates.** Most phase runs ended skipped. This is normal trigger filtering (previously decided, line 1857).
  - clarify: 31 of 185 succeeded, 152 skipped.
  - plan: 19 of 146, 127 skipped.
  - implement: 19 of 145, 117 skipped.
  - orchestrate_clarify_respond: 4 of 145.
  - workflow_failure_heal: 0 of 227, all skipped.
  - check_failure_triage: 2 of 171.
- **Implement:**
  - Issue 10945 lost a run to a probable job timeout in the pre-push gate (S1).
  - Issue 10944 48086346251 took 8,525 s and $8.00.
- **Downstream health:**
  - validate: 1 run, cancelled before its first step (48163730456, `[tracking:0]`).
  - unblock_judge_dispatch: 13 of 13 succeeded.
  - promote_candidate_follow: 7 of 8.
- **Review sweep:** `skipped_active=11`, mostly `reason=merge_lease_wait`, with 3 `verdict_wait detail=final_ci_merge_pending` (48160279549). The merge train is the gate, which is consistent with long CI queueing.
- **Indicators to track:**
  - `PREPUSH_TEST_GATE … reason=job_budget` count (after S1).
  - `HEAL_SHARD_DONE rc!=0` per CI run (after R1).
  - Sweep `merge_lease_wait` share.
  - Poll `cancelled_before_first_step` share (currently 53%).
- No orchestrator recommendation beyond S1 passes the findings check.

## Pipeline Flow Bottlenecks

1. **Queueing dominates.**
   - ci runner wait p95 18,840 s. CI wall time of 20,894–23,479 s is almost all queue (inference).
   - review_autofix p50 duration 3,202 s, runner wait p95 2,950 s.
   - implement p95 wait 2,182 s; clarify p95 wait 1,359 s.
   - Consumer per-PR checks queued about 37 min in the 20:51–21:37 burst.
   - Fix: S2.
   - Finding check: new — see S2.
2. **Implement compute and retry overhead.** Issue 10945: 12,873 s lost, then a 9,662 s / $10.64 rerun. Fix: S1, the highest end-to-end win per incident.
   - Finding check: new — see S1.
3. **CI gate failures.** The heal step failed 2 times this window and 4 times in two windows, and cannot be attributed. Fix: R1.
   - Finding check: new — see R1.
4. **Review retry overhead.** 1 unclassified failure here ($1.64) and 13 this morning. Fix: R3, then C2.
   - Finding check: reopened — see R3.
5. **Merge/conflict overhead.** The sweep shows `merge_lease_wait` skips. Resolver data does not reach the analysis. Fix: M1.
   - Finding check: recurring — see M1.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Bottlenecks:**
  - CI runs of 20,894–23,479 s.
  - Review & Autofix runs of 4,076–10,162 s (e.g. 48101804855 at 10,162 s).
  - Implement issue 10945 at 12,873 s.
- **Failure modes:** 2 heal-step CI failures; 1 implement killed in the pre-push gate (likely the job timeout); 26 runtime Semble fallbacks.
- **Highest cost:**
  - $38.56 over 28 Claude calls.
  - 48131598266 $10.64; 48139755553 $9.48; 48137738057 $9.07; 48086346251 $8.00.
  - OpenRouter cache hit 0.747.
- **Top actions:**
  1. S1, the job-budget-aware pre-push gate.
     Finding check: new — no verdict on job-budget awareness (report lines 1806 and 1993 cover only the gate's existence).
  2. R1, `HEAL_SHARD_DONE`.
     Finding check: new — no verdict; also proposed in the unprocessed 12-08-2 R3.
  3. R2, Semble `pre=` field.
     Finding check: reopened — lines 2114 and 2211 answered by 26 runtime fallbacks with 0 bootstraps.

### shubhodeep1/tele-funtoken-msg-scoring
- **Bottlenecks:** AI Review runs of 3,744–7,892 s; lint and integrity checks queued about 36–40 min (48159144203, 48159139934).
- **Failure modes:** review 48105703812 (`Run reviewer models`); clarify 48087001542 (`Post clear-to-proceed comment`).
- **Highest cost:** $17.86 over 15 calls (48119042201 $7.05, 48113408579 $5.25). OpenRouter cache hit 0.896, the best in the fleet.
- **Top actions:**
  1. R3, reviewer attempt classes.
     Finding check: reopened — line 1574 answered by 48105703812 ($1.64, unclassified).
  2. S2, CI cap trial to relieve the shared pool.
     Finding check: new — unprocessed 12-04-2 S1 and 12-08-2 S2.
  3. M1, memory carry-through.
     Finding check: recurring — line 2308 applied, but there is still no memory data.

### shubhodeep1/fun-token-multi-chain
- **Bottlenecks:** CodeQL runner wait p50 1,345 s; 7 s p50 run duration overall (mostly skips).
- **Failure modes:** CodeQL severity gate 2 of 4 (48145915275, 48134514977); implement 48102473509 at `Run Codex implementation`.
- **Highest cost:** $0.73 (1 call).
- **Top actions:**
  1. R2, which also covers its 2 runtime Semble fallbacks.
     Finding check: reopened — see R2.
  2. R4, consumer CodeQL gate.
     Finding check: unverified — the consumer workflow is not readable and there are no logs.
  3. S2.
     Finding check: new — unprocessed 12-04-2 S1 and 12-08-2 S2.

### shubhodeep1/binance-blessings
- **Bottlenecks:** integrity 48159378111, secret scan 48159377320 and poll 48159300826 each queued about 36–37 min.
- **Failure modes:** no failures in this window; 21 cancelled, mostly superseded poll runs.
- **Cost:** no Claude or OpenRouter telemetry.
- **Top actions** (only one passes the check):
  1. S2.
     Finding check: new — unprocessed 12-04-2 S1 and 12-08-2 S2.

### shubhodeep1/mongo-explorer
- **Bottlenecks:** p50 1,360 s and p95 3,254.5 s; poll cancellations 48163903152 and 48161695188 (superseded pending runs).
- **Failure modes:** none.
- **Top actions:**
  1. S2.
     Finding check: new — unprocessed 12-04-2 S1 and 12-08-2 S2.

### shubhodeep1/multi-user-ai-agent
- **Bottlenecks:** p50 1,262 s; poll cancellations 48163544683 and 48160933367.
- **Failure modes:** none.
- **Top actions:**
  1. S2.
     Finding check: new — unprocessed 12-04-2 S1 and 12-08-2 S2.

### shubhodeep1/fbc_shutdown
- **Bottlenecks:** p50 1,332 s; poll cancellation 48163350894.
- **Failure modes:** none.
- **Top actions:**
  1. S2.
     Finding check: new — unprocessed 12-04-2 S1 and 12-08-2 S2.

### shubhodeep1/bitsafe.io
- **Bottlenecks:** p50 1,558 s and p95 3,239.6 s; poll cancellations 48163385258 and 48160766218.
- **Failure modes:** none.
- **Top actions:**
  1. S2.
     Finding check: new — unprocessed 12-04-2 S1 and 12-08-2 S2.

## Metrics Appendix

**Run counts and durations**

| Repository | Runs | Success | Failure | Cancelled | Other / skipped | Fail rate | p50 s | p95 s |
|---|---|---|---|---|---|---|---|---|
| coding-workflows | 703 | 226 | 2 | 44 | 431 | 0.28% | 7 | 5,118.6 |
| tele-funtoken-msg-scoring | 548 | 167 | 2 | 29 | 350 | 0.36% | 7 | 3,899.7 |
| fun-token-multi-chain | 264 | 76 | 3 | 23 | 162 | 1.14% | 7 | 2,417.1 |
| binance-blessings | 132 | 48 | 0 | 21 | 63 | 0% | 465.5 | 2,438.2 |
| bitsafe.io | 39 | 29 | 0 | 10 | 0 | 0% | 1,558 | 3,239.6 |
| mongo-explorer | 39 | 29 | 0 | 10 | 0 | 0% | 1,360 | 3,254.5 |
| multi-user-ai-agent | 39 | 28 | 0 | 11 | 0 | 0% | 1,262 | 2,657 |
| fbc_shutdown | 38 | 29 | 0 | 9 | 0 | 0% | 1,332 | 2,438.6 |
| **Total** | **1,802** | **632** | **7** | **157** | **1,006** | **0.39%** | **9** | **3,875** |

**Runner wait (s)**

| Family | p50 | p95 | Runs |
|---|---|---|---|
| ci | 0 | 18,840 | 4 |
| review_autofix | 0 | 2,950 | 2 |
| implement | 0 | 2,182 | 9 |
| clarify | 0 | 1,359 | 2 |
| security_codeql | 1,345 | 1,363 | 2 |
| orchestrate_poll | 0 | 0 | 133 |

**Token, cache and review telemetry** (120 runs with log telemetry; 113 wall-clock samples)

| Metric | Value |
|---|---|
| Claude calls / cost | 44 / $57.150468 |
| Claude input / output / cache write / cache read | 746 / 349,679 / 4,905,120 / 54,825,296 |
| Claude cost by family | review_autofix $36.15 (30); implement $19.93 (12); clarify $1.07 (2) |
| OpenRouter calls (usage available / unavailable) | 14 (14 / 0) |
| OpenRouter prompt / completion / total | 1,772,215 / 93,465 / 16,761,048 |
| OpenRouter cache write / read | 633,580 / 14,261,788 |
| Codex tokens / calls | 0 / 0 |
| `cache_hit_rate` / usage-available / coverage | 0.85566 / 0.85566 / 1.0 |
| Claude read share (computed) | 0.918 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` | 10,000 / 21,806,560 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Failed-run Claude spend | $2.63 (48105703812, 48102473509, 48087001542) |
| Reviewer findings (5 runs with lines, 1 unavailable run with 3 lines) | sonnet-5.5: 7 raised, 1 lone (accepted). glm-5.3-flash: 7 raised, 1 lone. opus-5.5: 1 raised, 1 lone (rejected). gpt-6-luna: 0. Unavailable: PR 10938 round 3 `consolidator_missing` (48137738057). |

**Semble per run**

| Repo / run | Bytes | Sources | Bootstrap ms |
|---|---|---|---|
| tele 48105703812 (failed) | 46,178 | 8 | 23,481 |
| cw 48139755553 | 46,583 | 8 | 17,332 |
| cw 48095662199 | 48,988 | 3 | 13,868 |
| cw 48137738057 | 42,812 | 9 | 19,711 |
| tele 48114452805 | 67,533 | 9 | 24,850 |
| tele 48119042201 | 30,970 | 6 | 23,097 |
| tele 48113408579 | 37,293 | 6 | 25,494 |
| **Total** | **320,357** (7 queries, 45.8 KB each) | **49** | **147,833** (7 bootstraps, 0 failed, 0 unused) |

- `static_dup_bytes_total` = 0 and `echo_lines_dropped` = 0.
- Fallbacks: 38 in total.
  - 12 contract-test, from CI 48085878137, 48086599761 and 48085732964.
  - 26 runtime, from implement 48088458085 (9), 48131598266 (9), 48086346251 (6) and 48102473509 (2).

**Serena and other MCP servers**

| Metric | Value |
|---|---|
| Serena query calls / response bytes / tool calls / ms | 0 / 0 / 0 / 0 |
| Serena fallbacks | 0 |
| Per-target availability (`probe_ok` / `probe_failed` / `probe_skipped`) | No targets observed: 0 / 0 / 0 |
| Other MCP servers observed | none |

**GH API summary**

| Signal | Value |
|---|---|
| Sweep 48160279549 calls | 172 (PAT 165, github_token 7), 60 paginated; top step `__run_6` with 138 calls |
| GH_PAT remaining at sweep end | 3,720 (290 used in job) |
| Integrity status posts | 1 per run |
| 429 / secondary rate-limit events | 0 observed |

**Findings check**

| Status | Count | Items |
|---|---|---|
| new | 3 | S1 (C1 shares it), S2, R1 |
| recurring | 1 | M1 |
| reopened | 2 | R2, R3 (C2 shares it) |
| unverified | 1 | R4 |
| dropped: already fixed on this ref | 2 | Semble contract-test/runtime split (`cost_audit.py`); `consolidator_missing` warning detail (the record line already prints `warnings=`, `review_findings_record.py:839-841`) |
| dropped: previously decided | 6 | Poll pre-step cancellations (1287); skipped-run volume (1857); runner-queue logging (1856); Semble index cache (2297, 2327); extra cache logging (1574); sweep request counters (1854) |

**Data gaps**
- The run-logs directory `/home/runner/work/_temp/workflow-log-output` does not exist in this sandbox, so no step log, `errors/`, `slow/` or `recent/` evidence could be read. The S1 timeout cause and the R4 root causes are therefore inferences or unverified.
- Claude telemetry covers 10 of 153 review runs and 13 of 145 implement runs (`success_sample_rate` 0.07).
- The `log_summary` logs for 48159300826 and 48158538710 were truncated by about 502,896 and 426,248 chars.
- `analysis/recommendation-processing-report.md` was readable; its latest entry is `issue-pr-audit-2026-12-05`. The optimization docs 12-04-2, 12-06, 12-06-2, 12-08 and 12-08-2 have no verdicts yet. Findings they share are marked `new`, or cite earlier verdicts where those exist.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 5 of 153 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 1.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 1 | 1 | 1 | 1 | 0 |
| `anthropic/claude-sonnet-5.5` | 3 | 7 | 1 | 0 | 1 |
| `openai/gpt-6-luna` | 1 | 0 | 0 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 4 | 7 | 1 | 0 | 0 |
