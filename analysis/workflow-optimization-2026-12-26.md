<!-- workflow-log-analysis: window_start=2026-12-24T00:34:38Z window_end=2026-12-26T00:24:58Z run=51870495200 -->
## Executive Summary

- **Implement fails often and leaves no cause in the logs.** 13 of 37 implement runs that actually ran failed (35%; 13 failures, 24 successes). Every failure stopped in the step `implement / implement → Run Codex implementation`, after 114–306 s. None of the 13 has a `CLAUDE_POOL run` line, any Codex or OpenRouter usage (`claude_calls=0`, `codex_calls=0`, `or_calls=0`), or `implement_commit`. The same issues failed again and again: tele-funtoken #6507 three times (51847119464, 51857999529, 51865930100) and #6568 twice (51854366138, 51864065631). Fix: emit one `IMPLEMENT_RUN_RESULT` line with a fixed reason, and have the collector map it into `root_failure_class` (R1). Impact: the 13 failures become classifiable, which allows stopping re-dispatch of failures that will always fail (about 2,500 s of runner time on #6507/#6568 alone). Confidence: medium.
- **The 62 runtime Semble fallbacks are caused by our own code, not a broken Semble rollout.** All 62 are `reason=binary-unavailable target=overflow` in implement runs, and none has a `cause=`. In `scripts/targeted_file_context.py:810`, `main()` falls back to the plan text as the Semble query even when the caller did not pass `--semble-bin`/`--semble-index`. Implement does not pass them by default (`TARGETED_FILE_CONTEXT_SEMBLE_OVERFLOW_ENABLED` defaults to `false`). Fix: one-line gate (R2). Impact: implement runtime fallbacks go from 62 to about 0, and `semble_fallbacks_excluding_disabled` becomes a real health signal again. Confidence: high.
- **Failure-log slots went to one repeated failure.** The log selector picks failures by recency, so 13 slots went to implement failures with the same signature. Meanwhile 12 hourly `tg_group_pool` failures (70.6% failure rate) and 2 `security_audit` failures got no logs (`not_selected`). Fix: take one failure per (repository, family, failing step) first (R3). Impact: about 4–6 more distinct failure modes logged per window, with no extra API calls. Confidence: medium.
- **The security-audit checkout takes most of the job.** `Checkout audit data` uses `fetch-depth: 0` and took 400 s of a 484 s job (51846557093) and 223 s of 299 s (51847510020). Fix: a blobless partial clone (S1). Estimated saving: 150–300 s per audit run. Confidence: medium. Risk: the per-file hunk diff may degrade, which needs a check first.
- **Memory retrieval was the slowest step in two failed runs, and there is no timing field for it.** `Retrieve memory context` took 116 s in plan run 51846905051 and 100 s in clarify run 51853402026, longer than their engine steps (43–44 s). The successful `retrieve` telemetry has no `duration_ms` (M1, reopened). Confidence: low–medium.
- **Data gaps:**
  - Truncated repositories: `shubhodeep1/tele-funtoken-msg-scoring`, `shubhodeep1/binance-blessings` and `shubhodeep1/coding-workflows` (`page_limit_reached: true`). Only part of their runs are listed.
  - No repository failed collection.
  - The run-logs directory (`/home/runner/work/_temp/workflow-log-output`) was not mounted in this sandbox. Every log-level claim below rests on `analysis_context.json` (run rows and `log_summary`) plus code reading.

## Speed Optimizations

**S1 — Use a blobless partial clone for the security-audit data checkout (critical path of every security-audit run)**
- **Evidence:** shubhodeep1/coding-workflows, workflow `Security Audit`, job `security-audit`, step `Checkout audit data`:
  - Run 51846557093 (PR #12031): 400 s of a 484 s job.
  - Run 51847510020 (PR #12030): 223 s of a 299 s job.
  - Family p50 is 481 s.
  - Runner wait is p50 7 s / p95 263 s, so this time is clone time, not queueing.
- **Root cause:** `.github/workflows/security-audit.yml:321-329` checks out the whole repository history with all blobs (`fetch-depth: 0`). The scope resolver only needs commits and trees:
  - `git merge-base` at line 351.
  - `git diff --name-only` in `scripts/security_audit.sh:914,937,965`.
- **Exact change:** add `filter: blob:none` to that checkout, keeping `fetch-depth: 0`. `review_autofix.yml:1833` already uses this pattern. The checkout still materialises HEAD's blobs.
  ```yaml
        - name: Checkout audit data
          uses: actions/checkout@v7
          with:
            ref: ${{ env.AUDIT_DATA_SHA }}
            path: audit-data
            persist-credentials: false
            fetch-depth: 0
            # Partial clone: history (commits/trees) for merge-base and
            # --name-only diffs; historical blobs are not downloaded.
            filter: blob:none
  ```
- **Estimated saving:** 150–300 s per audit run. This assumes blob transfer dominates a full clone of a repository with about 12k PRs/issues of history (an inference, not measured).
- **Implementation risk:** medium.
  - The per-file hunk rendering at `scripts/security_audit.sh:1274` runs a content `git diff`. That needs base-side blobs, which a partial clone fetches lazily, and lazy fetch has no credentials because `persist-credentials: false`. It already fails open to `hunks unavailable ... listed by name`, but audit quality would drop.
  - Before merging, confirm with one dispatch on a PR range that no `git diff failed for` warnings appear. If they do, prefetch the base blobs of the in-scope files with an authenticated `git fetch` in `Verify audit data and resolve scope`.
  - Rollback: delete the line.
- Finding check: new — runs 51846557093 and 51847510020, step `Checkout audit data`. The current `security-audit.yml:329` still uses `fetch-depth: 0` with no filter. No processing-report entry covers the audit checkout (the closest are lines 911 and 1271, which are about path diagnostics).

Other latency seen in this window, with no new item because each was dropped by the findings check:
- CI runner wait p50 2,005 s / p95 2,502 s (n=3), and CI p50 wall clock 5,594 s.
- `orchestrate-poll (1)` → `Orchestrate poll process unit tests` at 1,203 s in run 51858011535.
- Runner pickup waits of 78–145 s on binance-blessings `do-runner` (51869311768: 145 s; 51869309036: 97 s; 51869634812: 78 s).

These are counted as "previously decided" in the Metrics Appendix.

## Cost Optimizations

Spend in this window (log-telemetry runs):
- Claude: $41.169042 over 28 calls and 493 turns.
  - implement: $20.495 (8 calls, about $2.56 per call).
  - review_autofix: $15.018 (12 calls) plus OpenRouter 12,522,766 total tokens.
  - plan: $3.613. Clarify-respond: $1.070. Clarify: $0.972.
- Largest single runs, both with healthy cache reuse:
  - tele-funtoken implement #7043, run 51763554332: $8.35, 79 turns, 7,610 s, Claude cache hit 0.982.
  - coding-workflows implement #11463, run 51824715159: $5.92, 65 turns.
- Breaks and warnings: `context_budget_warn_count=0` and `break_glass_count=0` everywhere, so there is no prompt-size pressure.
- Semble:
  - Only 2 real queries (review_autofix), 97,228 bytes total (about 48.6 KB each), 14 sources, `static_dup_bytes=0`, `echo_lines_dropped=0`. That is focused, non-duplicated context for reviewers.
  - The cost side is bootstrap time: 113,600 ms for 2 bootstraps, including 85,769 ms on tele-funtoken for a single query. This is the Semble index cache topic, which was previously decided (see the appendix).
  - The 62 runtime fallbacks carry no token cost. They are a telemetry artefact; see R2.
- Serena: disabled (`SERENA_ENABLED: false`), with 0 queries, fallbacks and probes. There is nothing to judge.
- Reviewer panel: `anthropic/claude-opus-5.5` and `anthropic/claude-sonnet-5.5` raised 0 lone findings, and `openai/gpt-6-luna` and `z-ai/glm-5.3-flash` raised 1 lone accepted finding each. That covers only 2 runs with lines (51837016781, 51834835864), which is far too few to justify changing the panel.

No cost-specific change passes the findings check this window. The most avoidable runner spend is re-dispatching implement failures that will always fail (about 2,507 s across the 5 tele-funtoken failures on #6507/#6568). Stopping it depends on first classifying those failures (R1), so it is not raised as a separate item.

## Reliability Improvements

**R1 — Give implement failures a structured reason: an `IMPLEMENT_RUN_RESULT` line plus collector `root_failure_class` (largest failure-rate signal in the window)**
- **Evidence:**
  - implement family: 13 failures against 24 successes among executed runs (35%).
  - shubhodeep1/coding-workflows: 51854350055 (#11531), 51859911381 (#11600), 51861344879 (#11603), 51866718887 (#11617), 51858428584 (#11586), 51856637410 (#11542), 51864965842 (#11616), 51863211783 (#11608).
  - shubhodeep1/tele-funtoken-msg-scoring: 51847119464, 51857999529 and 51865930100 (#6507), and 51854366138 and 51864065631 (#6568).
  - Every one failed at `implement / implement → Run Codex implementation`, 114–306 s into the step.
  - 12 of the 13 had logs downloaded. They show:
    - `claude_calls=0`, `codex_calls=0`, `or_calls=0`.
    - No `engine_attempts`, which the collector builds from `CLAUDE_POOL run` lines (`scripts/collect_workflow_logs.py:3294`).
    - No `implement_commit`.
  - Failed clarify 51853402026 and plan 51860222643 / 51846905051 show the same pattern: fast engine-step failures (39–44 s) with no usage.
- **Root cause category:** observability gap. The underlying failure is unknown.
  - `scripts/ai_engine.sh:1097-1220` writes a `CLAUDE_POOL run` line for every Claude attempt. Their absence suggests these runs failed before any engine attempt, or ran on an engine whose usage is not echoed. This is an inference.
  - `scripts/implement_step_run_codex_implementation.sh` has about 12 distinct `::error::` exits (lines 472, 752, 823, 861, 900, 1158, 1197, 1263, 1425, 1461, 1644) with free-text messages.
  - `root_failure_class` is parsed only from `REVIEW_AUTOFIX_RUN_SUMMARY_V1` (`collect_workflow_logs.py:2698-2724`). Implement failures therefore always end up with `root_failure_class=null`.
- **Exact fix:**
  1. In `implement_step_run_codex_implementation.sh`, add `implement_run_result_reason="unclassified"` and `implement_run_result_stage="pre_engine"`. Set them at each existing `::error::` site:
     - `prompt_too_large` (472), `isolation_support_missing` (752), `isolation_prepare_failed` (823), `blocked` (861/1197/1263), `budget_exhausted` (900), `prompt_too_long` (1158), `request_user_input` (1425), `empty_output_streak` (1461), `diagnosed_failure` (1644).
     - Set `stage=engine` right before the engine call.
     - Emit one line from an EXIT trap: `IMPLEMENT_RUN_RESULT outcome=<success|failure> stage=<pre_engine|engine|post_engine> reason=<token> attempts=<n> engine=<name> exit_code=<rc>`.
     - Leave the existing `::error::` text unchanged (§10).
  2. In `collect_workflow_logs.py`, when no review summary is found, fall back to the last `IMPLEMENT_RUN_RESULT ... reason=` token. Validate it against the existing `ROOT_FAILURE_CLASS_RE` (`[a-z0-9_]{1,64}`).
  3. Register the prefix through an `agents.d/<issue>-implement-run-result.md` fragment under "Stable log prefixes (contractual)" (§25).
- **Expected impact:** next window, each of these failures (13 now) gets a cause bucket. That is the precondition for stopping re-dispatch of deterministic failures (#6507 ×3, #6568 ×2) and for a targeted fix.
- **Rollback / fail-open:** log-only. The trap must not change the step's exit code, and the collector parser fails open to `null` like the existing parser.
- Finding check: new — the 13 runs above, step `Run Codex implementation`. There is no implement reason line in current code, and `root_failure_class` is review-only (`collect_workflow_logs.py:2698`). The processing report applied `root_failure_class` for review only (line 1382) and `IMPLEMENT_COMMIT_RESULT` (line 2441), which runs after the failure point in these runs.

**R2 — Stop the implicit plan-text Semble query in `targeted_file_context.py` (separates "not opted in" from a broken rollout)**
- **Evidence:**
  - Runtime `SEMBLE_FALLBACK` lines: 62 in the implement family, all `binary-unavailable`, all with `semble_fallback_targets: {"overflow": N}`.
  - Examples: 51856637410 (9), 51763554332 (16), 51864965842 (6), 51754732170 (6), 51854350055 (4).
  - `semble_fallback_causes` is `{}` in every repo, even though `semble_helpers.sh:368,379` always writes `cause=`.
  - Implement runs had 0 Semble queries and 0 bootstraps.
- **Root cause category:** logic bug that produces misleading telemetry.
  - `implement_step_run_codex_implementation.sh:302-310` passes `--plan-file` always, but passes `--semble-bin/--semble-index` only when `TARGETED_FILE_CONTEXT_SEMBLE_OVERFLOW_ENABLED=true` and `SEMBLE_INDEX_AVAILABLE=true`.
  - `targeted_file_context.py:810` still sets `semble_query_text` to the plan text.
  - `emit_context` (lines 627-678) then calls `_run_semble_query` for every file that overflows the budget. `shutil.which("semble")` finds nothing, so it logs `reason=binary-unavailable` from the Python emitter, which writes no `cause=`.
  - The rendered output is the same marker either way. Only the telemetry is wrong.
- **Exact fix:**
  ```python
  	context = emit_context(
  		...
  		semble_query_text=_read_optional_query_text(args.semble_query_from)
  		or ((plan_text.strip() or None) if args.semble_index else None),
  		...
  	)
  ```
  Add a regression test to `tests/test_targeted_file_context.py`: a plan file, no Semble arguments and an overflowing file should produce no `SEMBLE_FALLBACK` on stderr. The existing tests always pass `semble_index` (for example line 421), so they keep passing.
- **Expected impact:** implement runtime fallbacks go from 62 to about 0. `semble_fallbacks_excluding_disabled` then counts only opted-in failures, so a real bootstrap or binary regression is no longer hidden among dozens of false alarms per day.
- **Rollback / fail-open:** a one-expression revert. Context output does not change.
- Finding check: recurring — the processing report line 2398 recorded 2026-12-11 C2 ("implement Semble fallback stream and its cause") as applied: a `semble_should_query` gate in the post-Codex syntax-repair and diagnose scripts. This window still shows 62 implement fallbacks from a third entry point (`targeted_file_context.py`) that gate does not cover. The 12-24 P1 `semble_fallback_targets` (line 2522) is what exposed `target=overflow`.

**R3 — Pick one failure log per distinct failure signature before filling by recency (diagnostic coverage)**
- **Evidence:**
  - Log downloads went to 12 implement failures sharing one signature (implement / `Run Codex implementation`).
  - Left `log_download_status=not_selected`:
    - 12 hourly `tg_group_pool` failures in tele-funtoken (51746352176 … 51828272648) at step `Verify trusted Telegram group pool support`, 0 s step, 70.6% family failure rate.
    - `security_audit` 51846557093 and 51847510020.
    - Clarify 51853402026 and plan 51846905051.
    - Implement 51847119464.
- **Root cause category:** collector selection policy.
  - `select_notable_runs_for_logs` (`collect_workflow_logs.py:2286-2309`) sorts failures only by `_failure_log_rank` (job-less 0-second runs last) and then by recency.
  - A burst of identical late-day failures therefore takes every slot.
- **Exact fix:**
  - Add a pure helper `_log_selection_failure_signature(run)` that returns `(repository, workflow_family, failure_point.step_name)`.
  - In the failed-runs pass, first take the most recent run of each distinct signature (still applying `_failure_log_rank`), then fill the remaining slots by recency as today.
- **Expected impact:** this window would have logged about 5 more distinct modes (tg_group_pool, security_audit, clarify, plan, CI) within the same slot budget. That includes the `TG_GROUP_POOL_SUPPORT_VERIFY ... reason=` token already shipped in PR 11694 but never collected.
- **Rollback / fail-open:** a sort-order change only. Slot count and API calls are unchanged.
- Finding check: new — the runs above have `not_selected` while 12 same-signature implement runs were selected. Current `select_notable_runs_for_logs` has no signature diversity. The processing report covers only the job-less-last ordering (lines 2475 and 2298-2302, applied), which is a different key.

**Fallback and probe accounting:**
- Contract-test Semble fallbacks: 36, all in coding-workflows CI (`context=contract-test`). They are already excluded from the runtime and `excluding_disabled` counts. This is healthy and expected.
- `SERENA_PROBE`: none.
- Other `*_FALLBACK`/`*_PROBE` prefixes: none.
- `BREAK_GLASS` and `CONTEXT_BUDGET_WARN`: 0.

## AI Memory Health

`AI_MEMORY_TELEMETRY` aggregates were available for 20 runs: 12 failed implement, 1 plan and 7 slow runs.
- **Retrieves:** 20, with hits (`records_selected>0`) in 18, a 90% hit rate. Zero-record retrieves:
  - Review 51834835864 (tele-funtoken, `keyword_method=llm`, 311 tokens).
  - One of 2 retrieves in plan 51860222643.
- **Tokens:** 19,306 estimated in total, 965 per retrieve on average.
  - The coding-workflows implement retrieves sit at 1,574–1,600 tokens.
  - The tele-funtoken implement retrieves are consistently 449.
  - Inference: coding-workflows is hitting a budget around 1,600. `token_budget` is not in the aggregate, so this is unconfirmed.
- **`keyword_method`:** plain 16, llm 4, none 0. Implement uses plain; review and plan use llm.
- **Fail-open:** 12 events, all force-tick (`force-tick-get` 6 / `force-tick-put` 6), in tele-funtoken runs 51763554332, 51833339238 and 51830127654. `fail_open_stderr_categories` is absent; these runs predate the current stable (`stable=24fd6e1 age_h=5`). Per the 12-24 R2 verdict (processing report line 2519), the categories should appear once consumers run the new stable. No new change is proposed for this.
- **`enabled: false`:** 0.
- **Push retries:** max 3 (validate 51830127654). `non_fast_forward` retries total 11, including 4 in 51854350055, a sign of concurrent implement pushes to the memory branch. All of them recovered.

**M1 — Add `duration_ms` to successful `retrieve` telemetry, and `retrieve_duration_ms_max` in the collector**
- **Evidence:** the `slowest_step` for shubhodeep1/coding-workflows plan 51846905051 (#12036) is `Retrieve memory context`, 116 s. For clarify 51853402026 (#12038) it is the same step, 100 s. Both are longer than those runs' engine steps (43 s and 44 s).
- **Root cause:** unknown. Candidates are the memory-branch clone and the LLM keyword call. The success payload at `scripts/ai_memory.py:344-356` carries no timing. `duration_ms` exists only on shell fail-open payloads (`scripts/memory_helpers.sh:148`).
- **Exact change:**
  - Wrap `retrieve_memory_context(...)` in `time.monotonic()` and pass `duration_ms=<int>` to `_emit_telemetry("retrieve", ...)`.
  - In `collect_workflow_logs.py` (the ai_memory aggregation around line 3123), add `retrieve_duration_ms_max`.
- **Expected impact:** shows whether the 100–116 s comes from retrieval logic or from clone/setup, which decides whether a cap is worth it. The cost is one integer per retrieve.
- **Risk:** additive JSON key; the parsers ignore unknown keys.
- Finding check: reopened — the earlier "memory/prompt-cache instrumentation" rejection (cited at processing report lines 2483, 2505 and 2524) gave no demonstrated latency defect as its reason. The 12-24 S1 `slowest_step` field (line 2514, applied) now shows the memory step as the slowest step in 2 of 2 failed clarify/plan runs.

## GH API Call Audit

- **Rate limits:** no HTTP 429s, secondary rate limits or `GH_PAT_BUDGET` lines appear in any `log_summary` this window.
- **Configured floors, as seen in the poller env** (mongo-explorer 51869966341): `POLL_OPTIONAL_PAT_FLOOR: 1500`, `POLL_RELEASE_GATE_PAT_RESERVE: 1000`, `GH_CALL_COUNTER_PAGES_ENABLED: true`.
- **Observed low-volume patterns:**
  - binance-blessings integrity 51869309036 made a single `POST .../statuses`.
  - The push-mode integrity run 51869307355 made no call.
  - The promote cycle 51869906689 used one compare call, truncated at 300 files.
- **Run volume:** about 1,700 runs ended skipped/other: check_failure_triage 506, workflow_failure_heal 363, clarify 196, orchestrate_clarify_respond 189, plan 156, implement 153. Each comment-triggered event fans out into 4 job-level skips (for example issue 12038 at 00:18:17, 00:19:51 and 00:19:56). These were previously decided (issue-comment router, skipped-run decision events) and are counted in the appendix only.
- **Data gap:** the per-call counters were not visible because logs were truncated and the run-logs directory was not mounted. No batching recommendation passes the findings check. R3 changes which logs are fetched, not how many API calls are made.

## Prompt Cache & Memory System

- **`cache_hit_rate`** (OpenRouter, usage-available): 0.873854 with coverage 1.0. coding-workflows 0.877519, tele-funtoken 0.871092.
- **`claude_cache_hit_rate`:** 0.956302 overall.
  - By family: implement 0.978, plan 0.923, review_autofix 0.921, clarify 0.742, orchestrate_clarify_respond 0.730.
- **Where fragmentation happens:** in short, single-shot phases.
  - Clarify wrote 107,864 cache tokens against 310,004 read over 2 calls.
  - Clarify-respond wrote 115,982 against 313,766 read.
  - The prefix is rebuilt on each infrequent call, so cache writes are about 25% of cached input. Long multi-turn implement runs reuse it well (51763554332: 18.65M read / 0.34M write).
- **No `CONTEXT_BUDGET_WARN` pressure.**
- **Memory retrieval** adds 449–1,600 tokens per call (see AI Memory Health). That is small next to the prefix.
- **Stable-prefix / cache-breakpoint layout changes:** previously decided (processing report line 874), so no item.
- **Fail-open:** `OPENROUTER_PROMPT_CACHE_DISABLED: false` in every visible env, with no cache fail-open events.

## Orchestrator Health

- **Repeated implement dispatch on failing issues:** tele-funtoken #6507 (3 failures, 20:58 → 23:43) and #6568 (2 failures). Without a reason class (R1) the poller cannot tell a deterministic failure from a transient one.
  - Indicator: failures per issue per day, with alerting at ≥2 and the same `IMPLEMENT_RUN_RESULT reason`.
- **Clarify loops:** coding-workflows #12036, #12038, #12039 and #12041 each produced bursts of 4 skipped workflow runs per comment.
  - Clarify-respond for #12039 (51869542510) succeeded in 445 s under `ORCHESTRATOR_MAX_CLARIFY_CYCLES: 3`.
  - Clarify #12038 (51853402026) and plan #12036 (51846905051) failed fast at the engine step (covered by R1/M1).
- **Plan → implement handoff in tele-funtoken:** plan 51869999639 (#6680) logged `PLAN_AUTO_APPROVAL outcome=skip reason=credentials_unset missing=AI_PIPELINE_APPROVAL_SECRET`, and implement for #6680 shows only skipped runs (51869999593, 51870455051). This is a consumer secret that is not configured. The warning is designed behaviour (`workflow-templates/ai-plan.yml:179`). There is no code change here; the indicator is the count of `PLAN_AUTO_APPROVAL outcome=skip` per repo.
- **Promote cycle** (51869906689):
  - `PROMOTE_CYCLE_STABLE_LAG stable=24fd6e1 commits_behind=62 age_h=5`.
  - `PROMOTE_CYCLE_PIN outcome=frozen` on candidate 36c339b.
  - `PROMOTE_CYCLE_PENDING_FIXES count=35`.
  - The gate run 51869967899 was dispatched.
  - Healthy progression; the indicator is `commits_behind` against `PROMOTE_STABLE_LAG_WARN_HOURS`.
- **Validate:** `Internal: AI Validate [tracking:0]` 51870451144 failed at `Fetch workflow support files` (6 s). Its log was downloaded but is not readable here. The `tracking:0` title suggests a dispatch with no tracking issue (an inference); verify next window.

## Pipeline Flow Bottlenecks

| Stage | Queueing | Compute | Retry / rework | Merge / conflict |
|---|---|---|---|---|
| clarify / plan | plan pickup 38–78 s (binance 51869634812: 78 s) | `Retrieve memory context` 100–116 s in failed runs (M1); plan agent about 7.5 min (51869634812) | 3 fast engine failures (R1 pattern) | n/a |
| implement | p50 6 s / p95 14 s | engine-dominated: 51763554332 Claude 5,783 s of 7,610 s | 13 failures, 35% of executed runs; repeated per issue (R1) | `non_fast_forward` memory pushes: 11 retries, all recovered |
| review/autofix | binance `do-runner` 96–145 s | p50 106 s, p95 2,149 s; 1 reviewer timeout (51837016781) | n/a | none observed |
| CI | p50 2,005 s (previously decided) | p50 5,594 s; slowest shard 1,203 s | 1 failure (51858011535, `tests/test_review_autofix_review_pipeline_contract.py`) | n/a |
| security audit | p95 263 s | checkout 223–400 s (S1) | 2 failures, no logs (R3) | n/a |

Fixes ordered by end-to-end impact:
1. R1: removes repeated failed implement cycles, the biggest rework loop.
2. S1: per-PR security pass latency.
3. R3: diagnostic coverage for the tg/security/clarify modes.
4. M1: clarify/plan latency attribution.
5. R2: telemetry correctness only.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Bottlenecks:** CI wall clock (p50 5,594 s, runner wait p50 2,005 s), review/autofix runs of 1,700–4,100 s, security-audit checkout.
- **Failure modes:** 8 implement engine-step failures; clarify, plan and validate fast failures; 2 security_audit failures; 1 CI contract-test failure.
- **Cost drivers:** $18.17 Claude (review panel run 51837016781 $10.20; implement 51824715159 $5.92) plus 5.4M OpenRouter tokens.
- **Actions:**
  1. Add the `IMPLEMENT_RUN_RESULT` line and collector `root_failure_class` (R1).
     Finding check: new — 8 failed implement runs (for example 51854350055, 51866718887); no implement reason line in current code.
  2. Use a blobless audit-data checkout (S1).
     Finding check: new — 51846557093 / 51847510020; `security-audit.yml:329` unchanged.
  3. Gate the plan-text Semble query (R2).
     Finding check: recurring — 28 runtime fallbacks here; prior C2 applied (processing report line 2398).

### shubhodeep1/tele-funtoken-msg-scoring (truncated)
- **Bottlenecks:** orchestrate_poll runs of 1,700–2,900 s (for example 51768954293), and implement 51763554332 at 7,610 s.
- **Failure modes:**
  - 12 hourly `tg_group_pool` support-verify failures.
  - 5 implement failures on #6507/#6568.
  - Plan failure 51860222643.
  - Auto-approval skipped because `AI_PIPELINE_APPROVAL_SECRET` is unset.
- **Cost drivers:** $20.00 Claude, the largest repo (implement #7043 $8.35); 7.1M OpenRouter tokens; 85.8 s Semble bootstrap for 1 query.
- **Actions:**
  1. R1 (implement reason line).
     Finding check: new — 51847119464 / 51857999529 / 51865930100 (#6507) and 51854366138 / 51864065631 (#6568).
  2. R3 (signature-diverse log selection) so the `TG_GROUP_POOL_SUPPORT_VERIFY reason=` token is collected.
     Finding check: new — 12 tg runs `not_selected` (for example 51828272648).
  3. R2 (Semble gate).
     Finding check: recurring — 34 runtime fallbacks here; prior C2 applied (line 2398).

### shubhodeep1/binance-blessings (truncated)
- **Bottlenecks:** `do-runner` pickup waits of 78–145 s on review, integrity and plan.
- **Failure modes:** none (0 failures, 11 cancelled).
- **Cost drivers:** plan #1077 run 51869634812, $3.00, 54 turns.
- **Actions:** none pass the findings check. Runner pickup capacity was previously decided (runner saturation, CI queue).

### shubhodeep1/fun-token-multi-chain
- Failure modes: 3 `Dependency Audit Gate` failures (51831572531, 51505755005, 51721666725).
- Actions: none pass the findings check. Previously decided as consumer-owned (processing report line 2465).

### shubhodeep1/mongo-explorer
- Failure modes: 12 job-less 0-second `tier1-*` failures.
- Actions: none pass the findings check. Previously decided (line 2465).

### shubhodeep1/fbc_shutdown
- Failure modes: 12 job-less 0-second `tier1-*` failures.
- Actions: none pass the findings check. Previously decided (line 2465).

### shubhodeep1/multi-user-ai-agent
- Failure modes: 2 `npm Audit Gate` failures and 1 `Finalize Project 26` failure.
- Actions: none pass the findings check. Previously decided as consumer-owned (line 2465).

### shubhodeep1/bitsafe.io
- 390 runs, 0 failures, no AI telemetry.
- Actions: none.

## Metrics Appendix

**Runs**

| Repo | Runs | Success | Failure (rate) | Cancelled | Other | p50 s | p95 s |
|---|---|---|---|---|---|---|---|
| tele-funtoken-msg-scoring | 1,000 | 429 | 18 (1.8%) | 23 | 530 | 10 | 1,397 |
| coding-workflows | 998 | 448 | 14 (1.4%) | 19 | 517 | 10 | 1,968 |
| binance-blessings | 1,000 | 527 | 0 | 11 | 462 | 13 | 987 |
| fun-token-multi-chain | 424 | 350 | 3 (0.7%) | 0 | 71 | 193 | 564 |
| bitsafe.io | 390 | 317 | 0 | 0 | 73 | 226 | 331 |
| fbc_shutdown | 324 | 300 | 12 (3.7%) | 0 | 12 | 140 | 218 |
| mongo-explorer | 315 | 296 | 12 (3.8%) | 0 | 7 | 142 | 251 |
| multi-user-ai-agent | 307 | 298 | 3 (1.0%) | 0 | 6 | 244 | 360 |
| **Total** | **4,758** | **2,965** | **62 (1.3%)** | **53** | **1,678** | **29** | **1,041** |

Selected families:
- implement: 37 executed, 13 failed (35%).
- tg_group_pool: 12 of 17 failed.
- security_audit: 2 of 7 failed.
- tier1_*: 24 of 24 failed (0 s, consumer).

**Tokens and cost**

| Metric | Value |
|---|---|
| Claude calls / turns / duration | 28 / 493 / 18,571,704 ms |
| Claude input / output / cache write / cache read | 770 / 420,148 / 2,865,762 / 62,731,737 |
| `claude_cost_usd` (implement / review_autofix / plan / clarify_respond / clarify) | 41.169 (20.495 / 15.018 / 3.613 / 1.070 / 0.972) |
| OR calls (available / unavailable) | 9 (9 / 0) |
| OR prompt / completion / cache read / cache write / total | 654,964 / 101,874 / 10,854,041 / 911,887 / 12,522,766 |
| `codex_calls` / `codex_tokens_used` | 0 / 0 |
| `cache_hit_rate` / usage-available / coverage | 0.873854 / 0.873854 / 1.0 |
| `claude_cache_hit_rate` | 0.956302 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (128 samples) | 5,500 / 6,783,640 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |

**Runner wait (p50 / p95 s):**
- ci: 2,005 / 2,502 (n=3)
- security_dependency_audit: 95 / 408
- npm_audit_gate: 69 / 91
- plan: 38 / 43
- validate: 17 / 17
- implement: 6 / 14
- orchestrate_poll: 0 / 0 (n=46)

**GH API:** no 429s, rate-limit events or `GH_PAT_BUDGET` lines visible. Per-call counts are unavailable this window.

**Semble / Serena**

| Metric | Value |
|---|---|
| `semble_query_calls` / bytes | 2 / 97,228 (about 48.6 KB per query; review_autofix only) |
| sources / `static_dup_bytes` / `echo_lines_dropped` | 14 / 0 / 0 |
| bootstraps / failed / unused / ms | 2 / 0 / 0 / 113,600 (coding-workflows 27,831; tele-funtoken 85,769) |
| `semble_fallbacks` (contract-test / runtime) | 98 (36 / 62) |
| fallback reasons | binary-unavailable 62 (all `target=overflow`, all implement), contract-test 36 |
| `semble_fallback_causes` | `{}` (the Python emitter writes no `cause=`; see R2) |
| Serena query / fallback / response bytes / tool calls / ms | 0 / 0 / 0 / 0 / 0 |

| MCP target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| Serena (all targets) | 0 | 0 | 0 |

Other MCP servers observed: none.

**AI memory:**
- 20 retrieves, 18 hits (90%), 19,306 estimated tokens (965 average).
- `keyword_method`: llm 4 / plain 16 / none 0.
- fail_open 12 (force-tick get 6 / put 6), disabled 0, `push_retries_max` 3, `non_fast_forward` 11.

**Reviewer findings:** 577 review runs, 2 with lines.
- opus-5.5: 5 raised / 0 lone.
- sonnet-5.5: 6 / 0.
- gpt-6-luna: 6 / 1 (accepted).
- glm-5.3-flash: 7 / 1 (accepted).

**Findings check**

| Status | Count |
|---|---|
| new | 3 (S1, R1, R3) |
| recurring | 1 (R2) |
| reopened | 1 (M1) |
| unverified | 0 |
| dropped: already fixed on this ref | 2 (Semble contract-test fallback exclusion, PR 11910; security_audit failure diagnostics, which already emit a sanitized stderr tail and provider class, processing report line 1271) |
| dropped: previously decided | 7 (tier1 zero-second consumer failures; fun-token dependency audit / npm audit / Finalize Project 26 consumer failures, line 2465; consumer-side tg_group_pool workflow, line 2447; CI runner queue and re-sharding, line 2524; Semble bootstrap/index cache, line 2524; issue-comment fan-out router / skipped-run events, lines 2483/2524; prompt-cache layout, line 874) |

**Data gaps:**
- `/home/runner/work/_temp/workflow-log-output` was not present, so no deep-dive step logs could be read. Log-level evidence comes only from `log_summary` and run rows.
- Repositories truncated by the page limit: tele-funtoken-msg-scoring, binance-blessings, coding-workflows.
- `token_budget` for retrieves is not aggregated.
- GH API per-call counters were not visible.
- The processing report was readable and was used.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 2 of 577 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 2 | 5 | 0 | 0 | 0 |
| `anthropic/claude-sonnet-5.5` | 2 | 6 | 0 | 0 | 0 |
| `openai/gpt-6-luna` | 2 | 6 | 1 | 0 | 1 |
| `z-ai/glm-5.3-flash` | 2 | 7 | 1 | 0 | 1 |
