<!-- workflow-log-analysis: window_start=2026-12-28T04:11:25Z window_end=2026-12-29T10:42:51Z run=52502806203 -->
## Executive Summary

- **The AI-memory branch clone has no time limit, and one review step stalled for 1,805 s.** Run 52458768207 (tele-funtoken-msg-scoring, AI Review, job `review / codex-agent`) spent 1,805 s of its 3,833 s in "Retrieve reviewer memory context (fail-open)". In that step the only network call with no timeout is the `git clone` in `_clone_memory_branch_for_read` (`scripts/ai_memory_lib.py:4162`), because `_run_git` (`:3143`) passes no `timeout=`. Healthy retrieves still spend 18–35 s in the branch read against 0.7–3.3 s in selection. A timeout (default 120 s), handled by the existing transient-read retry, would cap a stall at roughly 400 s instead of the 240-minute job timeout. That saves about 23 minutes per stall event. Confidence: medium, because it is an inference that the stall was the clone; that run's telemetry has `duration_ms` 0.
- **A PR closed in mid-run turns a review red.** Run 52488362256 (tele-funtoken-msg-scoring, AI Review) failed at "Checkout PR head branch" and was classed `root_failure_class=pr_closed`. The fetch loop in `scripts/review_autofix_step_checkout_pr_head_branch.sh` retries a deleted branch 4 times (`not_found`) and then exits 1. A PR-state recheck on that failure path would end it cleanly as `PR_CLOSED=true`, which removes the false failure and the heal noise that follows it. Confidence: high on the mechanism, low on how often it happens (1 run).
- **The Python Semble emitter drops `cause=`.** All 35 runtime `SEMBLE_FALLBACK reason=binary-unavailable target=overflow` lines (tele-funtoken implement runs 52481892964 and 52467287736) left `semble_fallback_causes` empty. They come from `scripts/targeted_file_context.py:673`, which lacks the `cause=` field that `scripts/semble_helpers.sh:368` adds. Matching the field gives the existing collector map data to read. Confidence: high.
- **The collector has no class for runner `Set up job` failures.** CI run 52471256480 (coding-workflows) failed in `tests-system-python (4)` / "Set up job" after 333 s and has `root_failure_class` null. A fallback class built from data the collector already fetches separates runner infrastructure from test failures. Confidence: low (1 run, logs not mounted).
- **Data gaps:**
  - `coverage.repositories_truncated` lists **shubhodeep1/tele-funtoken-msg-scoring** and **shubhodeep1/coding-workflows**, so only part of their runs are listed (`page_limit_reached: true`). No repository failed.
  - The run-logs directory `/home/runner/work/_temp/workflow-log-output` was not present in this sandbox. Every log claim below rests on `analysis_context.json` `log_summary` fields and the telemetry blocks.

## Speed Optimizations

1. **Bound the AI-memory read clone (critical path for review and implement).**
   - **Evidence:**
     - Run 52458768207: the step "Retrieve reviewer memory context (fail-open)" took 1,805 s of the 3,833 s run. Its memory telemetry shows `retrieve_duration_ms_max=0`, `retrieve_hits=0` and `retrieve_tokens_sum=195`.
     - Branch-read time on healthy runs (`duration_ms` minus `select_duration_ms`):

       | Run | Repo | Branch read |
       |---|---|---|
       | 52472664131 | coding-workflows | 35.1 s |
       | 52469374919 | coding-workflows | 32.7 s |
       | 52467383713 | coding-workflows | 33.7 s |
       | 52467145840 | coding-workflows | 32.8 s |
       | 52488362256 | tele-funtoken-msg-scoring | 17.9 s |
       | 52490082260 | tele-funtoken-msg-scoring | 20.4 s |

   - **Root cause:**
     - `scripts/review_autofix_step_reviewer_memory_context.sh` calls `memory_retrieve`, which runs `python3 ai_memory.py retrieve` with no wall-clock bound (`scripts/memory_helpers.sh:348`).
     - `cmd_retrieve` → `read_memory_root_from_branch` → `_run_git([... "clone", "--depth", "1" ...])` (`scripts/ai_memory_lib.py:4164`), and `_run_git` calls `subprocess.run` with no `timeout` (`:3158`).
     - `_run_memory_read_with_retry` (`:3814`) retries only when git returns an error, never when it hangs.
     - The OpenRouter keyword calls already use `timeout=30` (`:2234`, `:2357`).
     - Inference: the 1,805 s was a stalled clone. That run's consumer release seems to predate the retrieve `duration_ms` field from #12204, so its telemetry cannot confirm it.
   - **Exact change:** see Reliability item 1. Add `timeout` to `_run_git`, set from a new `AI_MEMORY_READ_CLONE_TIMEOUT_SECS` (default `120`), used only for the read clone.
   - **Estimated savings:** worst case falls from about 1,805 s (bounded today only by the 240-minute job `timeout-minutes`) to about 400 s (3 attempts × 120 s plus at most 40 s of backoff). That is about 23 minutes on each stall event. There is no change on healthy runs.
   - **Implementation risk:** low. The step is already fail-open (it writes `status: unavailable`), and `None` keeps today's behaviour for every other caller.
   - Finding check: new — `_run_git` at `scripts/ai_memory_lib.py:3143-3166` has no timeout on this ref. The report has no verdict on a memory clone timeout; the closest entry, line 1575, is about `LEDGER_EMIT_TIMEOUT_SECONDS`, which is a different path. The evidence is run 52458768207.

2. **Stop retrying a deleted PR head branch (micro-optimization).**
   - **Evidence:** run 52488362256 failed at "Checkout PR head branch" with a 16 s step and `root_failure_class=pr_closed`.
   - **Root cause:** the fetch loop backs off 2 + 4 + 8 s on `git_exit_class=not_found` before it gives up. A ref that does not exist cannot come back.
   - **Exact change:** see Reliability item 2.
   - **Estimated savings:** about 14 s per closed-PR event, plus the later failure-heal runs it triggers.
   - **Implementation risk:** low.
   - Finding check: new — `scripts/review_autofix_step_checkout_pr_head_branch.sh:250-273` retries every class, including `not_found`. The report has no verdict mentioning `pr_closed`.

These dominant latencies were observed but not recommended, because they were dropped by the Findings check (see the Metrics Appendix):

- CI runner wait: p50 1,630 s, p95 4,015 s over 15 runs.
- Semble bootstrap: 562,109 ms over 8 bootstraps, about 70 s each.

## Cost Optimizations

No new cost recommendation passed the Findings check in this window. What was evaluated:

- **Spend split:** Claude cost was $85.07 over 69 calls.
  - review_autofix: $65.20 (77%), 52 calls, 499 turns.
  - implement: $16.64, cache hit 0.975.
  - clarify: $1.67. orchestrate: $0.97. plan: $0.60.
  - The most expensive single run was 52490082260 (tele-funtoken-msg-scoring AI Review): $22.34, 12 Claude calls, 202 turns.
- **Prompt growth:** run 52484041898 read 40,633,254 OpenRouter cache tokens on 4 calls, about 10.2M per call. No `CONTEXT_BUDGET_WARN` fired (count 0 everywhere), so this is long agentic reviewer turns rather than budget pressure. There is no deep-dive log to tie it to a step, so no change is proposed.
- **Reviewer panel yield** (`reviewer_findings`, 4 runs): `anthropic/claude-opus-5.5` had 5 lone findings, 3 accepted. `claude-sonnet-5.5` and `z-ai/glm-5.3-flash` had 1 lone finding each, both rejected. `openai/gpt-6-luna` had 0 lone findings. Four runs are too few for a panel change, which carries quality risk.
- **Semble:** 8 queries logged 397,632 bytes from 61 sources with `static_dup_bytes_total=0`, so it adds no duplicate static context. The 35 runtime fallbacks produced no bytes.
- **Serena:** inactive (`SERENA_ENABLED: false` in run 52502891703; every counter is 0).
- **Reruns:** no costly rerun was seen. Run 52467145840 (attempt 2) and run 52467116276 (attempt 2) were reruns but finished with success.
- **Dropped as previously decided:** the clarify cache hit rate of 0.258 (runs 52502048085 and 52502043226 each wrote about 101k cache tokens to produce 192 and 1,114 output tokens) and the Semble bootstrap cost.

## Reliability Improvements

1. **Add a timeout to the AI-memory read clone so it retries like other transient failures.**
   - **Failure evidence:** run 52458768207, a 1,805 s stall in the fail-open memory step, as in Speed item 1.
   - **Root cause category:** an external call with no bound (network or git hang).
   - **Exact fix:**

     ```python
     # scripts/ai_memory_lib.py
     def _run_git(cwd, args, check=True, *, inherit_location_env=False, input_text=None, timeout=None):
         try:
             process = subprocess.run(["git", *args], cwd=str(cwd), check=False, text=True,
                 capture_output=True, env=..., input=input_text, timeout=timeout)
         except subprocess.TimeoutExpired:
             # Wording must classify as transient `network` in _is_transient_memory_read_failure /
             # _classify_memory_push_retry_reason; pin that in a test.
             raise MemoryGitError(f"git {args[0]} timed out after {timeout}s (operation timed out)") from None
         ...
     # _clone_memory_branch_for_read: pass timeout=_read_clone_timeout_secs()
     # (AI_MEMORY_READ_CLONE_TIMEOUT_SECS, default 120, invalid/<=0 -> 120)
     ```

   - **Expected impact:** a memory-read stall can no longer hold a review or implement job beyond about 400 s. The existing `memory-read-retry` telemetry line then records it as `retry_reason=network`.
   - **Rollback / fail-open:** setting the variable very high restores today's behaviour. Write clones and pushes are unchanged because the new parameter defaults to `None`. After the retries are used up, `cmd_retrieve` already writes `status: unavailable` and returns 0.
   - Finding check: new — the code is present at `scripts/ai_memory_lib.py:3158` and `:4164` on this ref, and the processing report has no prior verdict on it.

2. **End a review cleanly when the PR closed before head checkout.**
   - **Failure evidence:** run 52488362256 (tele-funtoken-msg-scoring, `review / codex-agent`, "Checkout PR head branch") has `conclusion=failure` and `root_failure_class=pr_closed`.
   - **Root cause category:** a race with the PR lifecycle. The step is skipped only when `env.PR_CLOSED == 'true'` (`.github/workflows/review_autofix.yml:2707`), and that flag was set from earlier metadata.
   - **Exact fix:**
     - In the fetch loop of `scripts/review_autofix_step_checkout_pr_head_branch.sh`, act when `REVIEW_HEAD_CHECKOUT_GIT_EXIT_CLASS=not_found`.
     - Run one `gh pr view "${PR_NUMBER}" --json state --jq .state`, guarded so `PR_NUMBER` must match `^[0-9]+$`.
     - On `CLOSED` or `MERGED`: write `PR_CLOSED=true` to `$GITHUB_ENV`, set the stage to a new `pr_closed` token (added to the allowlist at `:123`, with outcome `skipped_closed`), and `exit 0`.
     - Add `GH_TOKEN: ${{ secrets.GH_PAT }}` to the step's `env:`, as "Collect PR metadata" does.
     - API audit (§14): `PR_META_FILE` is a snapshot taken before the close, so it cannot answer the question. The call runs only on this failure path.
   - **Expected impact:** removes this class of false-red review run and the workflow-failure-heal and triage runs it sets off.
   - **Rollback / fail-open:** if the `gh` call fails or returns `OPEN`, the code falls through to today's retry and `exit 1`, so it fails closed.
   - Finding check: new — the fetch loop at `:250-273` treats `not_found` like any other class on this ref, and no report entry covers `pr_closed`.

3. **Give the Python Semble fallback the same `cause=` field as the shell helper.**
   - **Failure evidence:**
     - Run 52481892964 had 10 `binary-unavailable` fallbacks and run 52467287736 had 25, all `target=overflow`.
     - `semble_fallback_causes` is `{}` in every repo even though the 35 runtime fallbacks are counted.
     - This is a fail-open path that is working (no bytes were lost), but the gap in its telemetry hides why the binary was unavailable.
   - **Root cause category:** an observability gap. `_log_semble_event("SEMBLE_FALLBACK", target="overflow", reason=payload)` at `scripts/targeted_file_context.py:672-678` emits no `cause`. `scripts/semble_helpers.sh:367-368` adds `cause=$(_semble_fallback_cause)`, using tokens such as `disabled`, `eager_not_ready` and `prior_bootstrap_failed` (`:223`).
   - **Exact fix:**
     - When `payload == "binary-unavailable"`, add `cause=<token>`.
     - Compute the token with a helper that mirrors `_semble_fallback_cause` one token for one token, reading `SEMBLE_ENABLED`, `SEMBLE_BOOTSTRAP_MODE` and `SEMBLE_BOOTSTRAP_STATE_FILE`.
     - Pin shell/Python parity in a test.
     - `scripts/cost_audit.py` already aggregates `semble_fallback_causes`.
   - **Expected impact:** the next window can tell a release that predates the gate from a lazy bootstrap that never ran, or from a bootstrap that failed.
   - **Rollback:** the field is additive.
   - Finding check: new — the overflow emitter has no `cause=` on this ref. The prior verdict "C2 … `cause=` on `SEMBLE_FALLBACK reason=binary-unavailable` in `scripts/semble_helpers.sh`" (applied, report line 2401) covered only the shell emitter. The fallback volume itself is dropped as already fixed (12-26 R2, PR 12077).

4. **Add a collector `root_failure_class` for runner `Set up job` failures.**
   - **Failure evidence:** run 52471256480 (coding-workflows CI) failed with `failure_point.step_name="Set up job"`, step duration 333 s, `run_attempt=1` and `root_failure_class` null.
   - **Root cause category:** runner or infrastructure, which the collector does not classify. `_apply_root_failure_class_from_full_logs` (`scripts/collect_workflow_logs.py:3224-3240`) reads only log-line markers, and a `Set up job` failure emits none of them.
   - **Exact fix:** after the env-gap fallback, if the class is still `None` and `run["failure_point"]["step_name"] == "Set up job"`, set `runner_setup_failed`. This uses jobs data the collector already holds, so it adds no API calls.
   - **Expected impact:** the analyst can separate runner-setup failures from test failures and check whether the `action_resolution` rerun path in `scripts/ci_cancelled_rerun.py:1195` caught them. It reduces misrouted triage.
   - **Rollback:** the field is additive.
   - Finding check: new — `scripts/collect_workflow_logs.py` has no "Set up job" handling (grep found no match), and the report has no prior verdict on it.

- **Policy-pressure markers:** `BREAK_GLASS` 0 and `CONTEXT_BUDGET_WARN` 0 in every repo and family. There is no rubric or prompt-size pressure.
- **Semble:** the 36 `contract-test` fallbacks all come from CI's contract tests, 4 per CI run, and are excluded as expected. The 35 runtime fallbacks are covered in item 3.
- **Serena:** no `SERENA_PROBE` or `SERENA_FALLBACK` lines (`probe_ok`, `probe_failed` and `probe_skipped` are all 0), consistent with `SERENA_ENABLED: false`.

## AI Memory Health

- **Retrieve operations:** 10 runs carry `ai_memory`, with 1 retrieve each.
  - **Hit rate:** 60% (6 of 10 with records selected).
  - **Zero-record retrieves:** 4, all tele-funtoken-msg-scoring reviewer runs using the `llm` keyword method with 195 estimated tokens: 52488362256, 52458768207, 52484041898 and 52490082260.
  - **Tokens:** the sum is 7,421, about 742 per retrieve, which is well within budget. The per-call `token_budget` value is not in the summaries.
  - **`keyword_method`:** `llm` 6, `plain` 4 (all implement runs), `none` 0.
  - **`fail_open`:** 0, `enabled: false` 0, `unavailable` 0.
- **Latency:** where `duration_ms` is present (6 runs), the total is 20.3–38.4 s against selection at 0.7–3.3 s. About 93% of retrieve time (172.8 s of 185.0 s) is the branch read. Five runs report `retrieve_duration_ms_max=0`; inference: their consumer release predates #12204. The 1,805 s stall in run 52458768207 is covered in Reliability item 1.
  - Finding check: new — the same finding as Reliability item 1 (`scripts/ai_memory_lib.py:3158`, no timeout).
- **Push contention:** 42 `non_fast_forward` push retries across the 10 runs. The highest `push_retries_max` was 6, in run 52458768207, against the `AI_MEMORY_PUSH_RETRIES` default of 8. Runs 52481892964 and 52467145840 reached 5. No push ran out of retries. Batching and push-semantics changes were decided earlier, so nothing new is proposed. The indicator to watch is `push_retries_max` reaching 8.

## GH API Call Audit

There is no new batching recommendation. Every observed budget is healthy and no HTTP 429 or secondary rate limit appeared.

| Workflow / run | Calls in job | Top step hot spots | PAT remaining |
|---|---|---|---|
| orchestrate_poll, tele-funtoken 52500995148 | 81 (8 paginated) | `process_tracking:63`, `__run_14:5` | 3,817 |
| orchestrate_poll, tele-funtoken 52501511308 | 52 | `process_tracking:34` | 4,868 |
| orchestrate_poll, fun-token 52502033364 | 30 | `process_tracking:12` | 4,995 |
| orchestrate_poll, other consumers (52502401545, 52502031158, 52501862071, 52501728658, 52501605938) | 25–27 | `unblock_scan:6` | 3,800–4,996 |
| review_autofix sweep 52501425367 (coding-workflows) | 66 (21 paginated) | `sweep_final_ci:34`, `sweep_enumerate:17` | 3,850 |
| workflow_failure_heal 52503464392 | 5 | `__run_8:5` | 1,440 |

- `process_tracking` is the label for the whole "Process each tracking issue" step (`.github/workflows/orchestrate_poll.yml:2039`, `tests/test_poll_pat_budget.py:49`), and it grows with the number of active tracking issues: 63 calls in tele-funtoken against 12 in fun-token. There is no per-sub-call breakdown to show an unbatched loop, so no §14 change can be grounded. Breaking down poller phases was decided earlier.
- The heal reporter's `remaining=1440` (run 52503464392) is the lowest value seen. It is on the token path that the 12-28-2 R2 wait cap already covers.

## Prompt Cache & Memory System

- **Overall:** `cache_hit_rate` 0.886 (OpenRouter usage coverage 1.0). Claude cache hit 0.901, with 80.9M read and 8.9M write tokens.
- **By family:** implement 0.975, review_autofix 0.866, plan 0.682, orchestrate 0.624, clarify 0.258.
- **By repo:** tele-funtoken-msg-scoring 0.905, coding-workflows 0.776.
- **Fragmentation signal:** clarify writes about 3 times as many cache tokens as it reads in each call (101,912 write against 35,474 read in run 52502048085). These are one-shot prompts with no reuse window. Prompt-cache layout was decided earlier, so nothing is proposed.
- **Context-budget pressure:** none (`context_budget_warn_count=0`).
- **Memory retrieval:** 60% hit rate, with the latency profile described in AI Memory Health. The only recommendation is Reliability item 1.
  - Finding check: new — the same timeout gap in `scripts/ai_memory_lib.py:3158`, and the processing report has no prior verdict on it.

## Orchestrator Health

- **Poller:** 729 of 745 runs succeeded and 16 were cancelled, with no failures. Phase gates skip closed or unmanaged work correctly: run 52503170544 logged `AI_PHASE_GATE_V1 … reason=issue_closed outcome=skip issue=12486`.
- **Merge train:** run 52500984467 logged `examined=3 released=0 overlap=3 oldest_queued_age_secs=11477`, so 3 PRs were held for about 3.2 h on file overlap. The sweep in run 52501425367 agrees, with `skipped_merge_queued=3 skipped_merge_lease_wait=3`. Indicator to track: `oldest_queued_age_secs` above 4 h.
- **Promote follower:** run 52502949082 logged `PROMOTE_CANDIDATE_FOLLOW outcome=frozen age_secs=1114 protected=true`, well under the 21,600 s idle threshold.
- **Zombie queued runs:** 47900176961 and 47900652161 (about 519 h old) are ignored by the existing stale guard. That was already fixed on this ref.
- **Fan-out:** issue-comment events still start 4 to 5 skipped 1–2 s runs per issue (for example issue 12480: runs 52503516328, 52503515601, 52503515720 and 52503515559). This was decided earlier (comment router).
- **New recommendations:** none passed the Findings check for this section.

## Pipeline Flow Bottlenecks

| Stage | Compute (slowest observed step) | Queue | Retry / merge overhead |
|---|---|---|---|
| clarify | step `clarify`, runs 52502048085 and 52502043226 | 215–267 s queue on 442–543 s runs | none |
| plan | `sign-automated-approval` takes 1 s; the work is in the plan job | about 55 s (run 52501444208) | none |
| implement | "Run Codex implementation" 1,759–3,028 s (runs 52467287736, 52467383713) | p50 7 s | one `IMPLEMENT_REPAIR` turn (run 52467145840) |
| review/autofix | "Run reviewer models" 926–1,635 s; "Pre-push affected-test gate" 965–2,027 s; memory retrieve 18–35 s, with one 1,805 s stall | p50 107 s, p95 1,929 s | "Enable auto-merge on PR" 2,755 s (run 52469374919, waits for checks) |
| CI | "System-Python test shard" up to 2,521 s; "Orchestrate poll process unit tests" 1,050–1,960 s | **p50 1,630 s, p95 4,015 s** | about 48.5 jobs and about 45,256 slot-seconds per run |
| orchestrate/validate | poll 130–682 s | 0 s on self-hosted `do-runner-4gb`; 2–4 min on GitHub-hosted runs | none |

- Runner queueing on GitHub-hosted runners ("All GitHub-hosted runners … are busy") is the largest delay end to end. It appears in many `log_summary` entries, for example 52502154611 (3 m 25 s) and 52502030277 (3 m 11 s). CI queue time and re-sharding were decided earlier, so they are listed only as an observation here.
- The one ordered fix on the review path is Reliability item 1, which removes a tail of up to 30 minutes.
  - Finding check: new — `scripts/ai_memory_lib.py:3158` has no timeout on this ref, and the report has no prior verdict on it.

## Per-Repo Breakdown

### shubhodeep1/tele-funtoken-msg-scoring
- **Top bottlenecks:** a 1,805 s memory step in run 52458768207, and poller runs of 420–682 s driven by `process_tracking` (63 calls).
- **Top failure modes:** the closed-PR checkout failure (run 52488362256) and a consumer lint step (run 52481848586).
- **Highest-cost drivers:** AI Review runs, $51.68 in total with $22.34 in run 52490082260. Truncated repo.
- **Prioritized actions:**
  1. Memory clone timeout (Reliability item 1).
     Finding check: new — no timeout at `scripts/ai_memory_lib.py:3158`; evidence is run 52458768207.
  2. Closed-PR clean exit (Reliability item 2).
     Finding check: new — the `not_found` path in `scripts/review_autofix_step_checkout_pr_head_branch.sh:250-273`; evidence is run 52488362256.
  3. Semble `cause=` match in the Python emitter (Reliability item 3).
     Finding check: new — `scripts/targeted_file_context.py:672-678`; evidence is runs 52481892964 and 52467287736.

### shubhodeep1/coding-workflows
- **Top bottlenecks:** CI runner wait (p50 1,630 s) and the pre-push gate (2,027 s in run 52479504973).
- **Top failure modes:**
  - `tests/test_no_multiline_pipe_into_grep_q.py` failed on PR 12458 (runs 52480533126 and 52473870940). The guard caught the PR's own code.
  - The "Set up job" failure in run 52471256480.
- **Highest-cost driver:** review_autofix, part of $33.39 in total. Truncated repo.
- **Prioritized actions:**
  1. Memory clone timeout (Reliability item 1).
     Finding check: new — `scripts/ai_memory_lib.py:3158`; retrieve branch reads of 32–35 s in runs 52472664131 and 52467383713.
  2. Collector `runner_setup_failed` class (Reliability item 4).
     Finding check: new — no "Set up job" handling in `scripts/collect_workflow_logs.py`; evidence is run 52471256480.
  3. No third action passed the check. CI queue and re-sharding were decided earlier.

### shubhodeep1/fun-token-multi-chain
- **Top issues:** 4 of 4 Security Dependency Audit runs failed at "Dependency Audit Gate (solana)" (runs 52499481512, 52489369285, 52492034291, 52496690974). This gate belongs to the consumer and was decided earlier. Poller usage is light (30 calls).
- **Prioritized actions:** none passed the check. No run in this window points to a code change in this repository.

### shubhodeep1/binance-blessings
- **Top issues:** one AI Workflow Integrity failure at "Read consumer workflow trees (data only)" (run 52225616674, 91 s). No log was available, so the cause is unknown.
- **Prioritized actions:** none. Next collection step: include run 52225616674's step log in the deep-dive set.

### shubhodeep1/bitsafe.io
- 0 failures in 207 runs, and poller PAT remaining was 3,800. No action is justified by this window.

### shubhodeep1/fbc_shutdown
- 0 failures in 206 runs, and poller PAT remaining was 3,817. No action is justified by this window.

### shubhodeep1/mongo-explorer
- 0 failures in 195 runs, with a 2 m 12 s queue on poll run 52502401545. No action is justified by this window.

### shubhodeep1/multi-user-ai-agent
- 0 failures in 206 runs, with about 2 m queues on runs 52502031158 and 52500933442. No action is justified by this window.

## Metrics Appendix

**Runs and outcomes**

| Repo | Runs | Success | Failure | Cancelled | Other | Fail rate | p50 s | p95 s |
|---|---|---|---|---|---|---|---|---|
| tele-funtoken-msg-scoring | 996 | 348 | 2 | 8 | 638 | 0.20% | 7 | 1,198.8 |
| coding-workflows | 1,000 | 353 | 3 | 19 | 625 | 0.30% | 2 | 1,944.1 |
| fun-token-multi-chain | 311 | 221 | 4 | 0 | 86 | 1.29% | 142 | 697.5 |
| binance-blessings | 308 | 234 | 1 | 0 | 73 | 0.32% | 161 | 1,011.9 |
| bitsafe.io | 207 | 191 | 0 | 0 | 16 | 0% | 258 | 385 |
| fbc_shutdown | 206 | 193 | 0 | 0 | 13 | 0% | 152.5 | 286.3 |
| mongo-explorer | 195 | 184 | 0 | 0 | 11 | 0% | 153 | 340 |
| multi-user-ai-agent | 206 | 190 | 0 | 0 | 16 | 0% | 271 | 478.8 |
| **Total** | **3,429** | **1,914** | **10** | **27** | **1,478** | 0.29% | 31 | 1,048 |

**Tokens, cache and timing**

| Metric | Value |
|---|---|
| Claude calls / cost | 69 / $85.07 |
| Claude input / output tokens | 1,060 / 531,325 |
| Claude cache write / read tokens | 8,894,531 / 80,881,243 (hit 0.901) |
| OpenRouter calls / prompt / completion / total tokens | 32 / 5,088,737 / 285,058 / 80,636,348 |
| OpenRouter cache write / read tokens | 4,093,051 / 71,169,595 |
| `cache_hit_rate` (coverage) | 0.886 (1.0) |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (126 samples) | 10,000 / 6,306,250 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Runner wait p50 / p95, CI (15 runs) | 1,630 s / 4,015 s |
| Runner wait p50 / p95, review_autofix (9 runs) | 107 s / 1,929 s |

**GH API:** see the GH API Call Audit table. PAT remaining ranged from 1,440 (heal report) to 4,996, with no 429s.

**Semble**

| Metric | Value |
|---|---|
| Queries / bytes / sources / `static_dup_bytes` | 8 / 397,632 / 61 / 0 |
| Bootstraps / failed / unused / total ms | 8 / 0 / 0 / 562,109 (about 70.3 s each) |
| Fallbacks total | 71: 36 `contract-test` (CI), 35 `binary-unavailable` runtime (`target=overflow`) |
| `semble_fallback_causes` | `{}` (see Reliability item 3) |

**Serena:** queries 0, response bytes 0, tool calls 0, fallbacks 0. There is no per-tool breakdown because there were no calls.

**Per-target MCP availability**

| Server / target | probe_ok | probe_failed | probe_skipped | Runtime fallbacks |
|---|---|---|---|---|
| Serena (all targets) | 0 | 0 | 0 | 0 |
| Semble / overflow | n/a | n/a | n/a | 35 |
| Semble / contract-test | n/a | n/a | n/a | 36 (expected) |

**Other MCP servers observed:** none.

**Findings check**

| Status | Count |
|---|---|
| new | 4 |
| recurring | 0 |
| reopened | 0 |
| unverified | 0 |
| dropped: already fixed on this ref | 3 |
| dropped: previously decided | 8 |

- **Dropped as already fixed on this ref (3):**
  - The volume of overflow Semble `binary-unavailable` fallbacks: the 12-26 R2 gate, PR 12077. Release propagation to v1.51.0 is unverified.
  - The `consolidator_missing` detail: the `REVIEW_FINDINGS` outcome line already prints `warnings=` (`scripts/review_findings_record.py:841-847`).
  - Reviewer `memory_limit` attribution by model: PR 11945.
- **Dropped as previously decided (8):**
  - CI runner queue and re-sharding.
  - The fun-token-multi-chain dependency audit gate.
  - Semble bootstrap and index cache.
  - Clarify prompt-cache layout.
  - Memory push batching and contention.
  - The skipped-run fan-out and comment router.
  - The consumer lint step (run 52481848586).
  - Poller `SEMBLE_AVAILABLE=false` under lazy mode.

**Data gaps**
- Run-logs directory `/home/runner/work/_temp/workflow-log-output` was missing from this sandbox, so no `errors/`, `slow/` or `recent/` logs were read.
- `page_limit_reached: true`, and shubhodeep1/tele-funtoken-msg-scoring and shubhodeep1/coding-workflows are truncated.
- The success sample rate is 0.07.
- Five memory retrieves report `duration_ms` 0.
- Many `log_summary` entries note truncation of 17k–2.08M characters.
- `analysis/recommendation-processing-report.md` was readable; it is 424 KB, so it was searched by topic rather than read in full.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 6 of 366 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 2.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 4 | 19 | 5 | 2 | 3 |
| `anthropic/claude-sonnet-5.5` | 4 | 11 | 1 | 1 | 0 |
| `openai/gpt-6-luna` | 4 | 11 | 0 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 4 | 14 | 1 | 1 | 0 |
