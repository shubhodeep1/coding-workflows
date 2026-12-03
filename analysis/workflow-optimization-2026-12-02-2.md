<!-- workflow-log-analysis: window_start=2026-11-28T18:04:50Z window_end=2026-12-02T12:50:13Z run=46885057693 -->
## Executive Summary

- **Data gaps.** `coverage.repositories_truncated` lists four repositories, so only part of their runs were collected: shubhodeep1/tele-funtoken-msg-scoring, shubhodeep1/fun-token-multi-chain, shubhodeep1/binance-blessings and shubhodeep1/coding-workflows. No repository failed. The full run-logs directory (`/home/runner/work/_temp/workflow-log-output`) was not mounted, so deep-dive step logs could not be read. Evidence comes from `analysis_context.json` (run rows, `cost_telemetry` and `log_summary`) and the current repository code.
- **The hourly closed-PR cleanup silently does nothing in 6 of 8 repos.** Each scheduled `cancel-active-runs` tick sends a malformed GraphQL query (`Field must have selections (field 'repository' …)`), retries it 5 times with 1–16 s backoff, logs `##[error]gh command failed after 5 attempts`, and then reports "found no cancellable … runs". The cause is that `_cpr_fetch_pr_state_batches` (`.github/workflows/cancel_on_pr_close.yml:244-258`) sends `repository(...){}` when a batch holds no numeric PR number. Impact: removes about 30 wasted GraphQL calls and 16–22 s per tick, and restores the cleanup. Confidence: high for the defect, medium for the exact trigger. (Reliability 1, GH API 1)
- **The sweep's cancelled-CI re-run is disabled.** In `Internal: AI Review Autofix Sweep` run 46883825443, about 27 PRs logged `CI_CANCELLED_RERUN … action=skip reason=invalid_listing`, and no rerun was triggered. `ci.yml` now has a `schedule:` trigger (lines 29-30), but `list_runs()` in `scripts/ci_cancelled_rerun.py:396` rejects every listing that contains an event outside `pull_request`/`push`/`workflow_dispatch`. Impact: restores automatic re-runs of cancelled CI. The fix is one line. Confidence: high. (Reliability 2)
- **58% of review/autofix failures cannot be attributed to a step.** 29 of 50 `review_autofix` failures have `failure_point.step_name = null`: binance-blessings 10, tele-funtoken-msg-scoring 15, fun-token-multi-chain 3, coding-workflows 1. The reason is that `extract_failure_point` (`scripts/collect_workflow_logs.py:1110-1115`) returns `None` when a failed job ran steps but none concluded `failure`. Impact: makes the largest failure family diagnosable. The change only adds fields and touches no runtime path. Confidence: high. (Reliability 3)
- **Probing the Claude account pool adds 21–38 s to every Claude-engine job.** `scripts/claude_pool_token.sh:254-272` probes 13 accounts one after another: 38 s of a 74 s job in 46883402693 and about 21 s in 46882957744. Impact: about 15–30 s saved per job, across 144 `unblock_judge_dispatch` runs plus heal intake and review runs. Confidence: medium. (Speed 1)
- **Claude spend is invisible in cost telemetry.** `codex_calls=0` in every run. `build_run_cost_telemetry` (`scripts/cost_audit.py:611`) copies only `RUN_COST_TELEMETRY_FIELDS`, which has no `claude_*` keys, so Claude-engine jobs (unblock judge, heal intake) report zero cost. Impact: makes the Claude half of spend measurable. Confidence: high. (Cost 1)

## Speed Optimizations

**1. Run the Claude pool probes in parallel, with a cap (critical path for every Claude-engine job)**
- **Evidence:** in tele-funtoken-msg-scoring run 46883402693 (`Unblock judge #5943`), "Resolve Claude credential" ran 13 probes one by one from 12:40:40 to 12:41:13, about 38 s of a 74 s run. Two probes (TEAM2, TEAM6) took about 9 s each. In fun-token-multi-chain run 46882957744 (`Unblock judge #969`) the step took about 21 s, while the judging step took about 5 s. `unblock_judge_dispatch` ran 144 times in the window.
- **Root cause:** `for name in "${accounts[@]}"; do … timeout … claude -p … done` in `scripts/claude_pool_token.sh:254-272` is a serial loop. The step's total time is the sum of all probe latencies.
- **Exact change:** start each probe subshell in the background, each with its own transcript (already per-account: `probe-${name}.jsonl`) and its own `HOME`/`CLAUDE_CONFIG_DIR` under `${work}`, so concurrent CLIs do not share `~/.claude` state. Cap concurrency with a new env var `CLAUDE_POOL_PROBE_PARALLEL` (default `4`, `1` keeps today's serial behaviour). After `wait`, parse the transcripts in the original `accounts[]` order, so the `probes` JSON and `CLAUDE_POOL probe` log lines keep their order.
- **Estimated savings:** with 13 probes at 1–9 s each and parallelism 4, about 8–12 s instead of 21–38 s, so roughly 15–30 s per job. Across 144 unblock-judge runs that is about 36–72 runner-minutes per window (inference).
- **Risk:** medium-low. The risk is concurrent CLI state, which the per-probe config dir addresses. The broker choice is unchanged because `engine_py choose` still sees the same records. Rollback: set `CLAUDE_POOL_PROBE_PARALLEL=1`.
- Finding check: new — the probe loop is still serial at `scripts/claude_pool_token.sh:254`. The name `CLAUDE_POOL_PROBE_PARALLEL` appears only in unprocessed docs (`analysis/workflow-optimization-2026-11-23.md` … `-11-27-2.md`). `analysis/recommendation-processing-report.md` has no verdict on pool probing.

**2. Reuse the Semble index across review runs of the same tree (micro to moderate)**
- **Evidence:** `review_autofix` had 14 bootstraps totalling 903,984 ms, about 64.6 s each. Examples: 46881219252 took 110,754 ms (tele-funtoken), 46874688874 70,510 ms, 46857116908 46,286 ms. Each bootstrap fed one query of about 14.9 KB (209,219 bytes over 14 queries). PR 10434 alone had at least 4 long review runs: 46824136849, 46853846794, 46862469499 and 46872548748.
- **Root cause:** `scripts/build_semble_wrapper.sh:127-131` writes the index to `${RUNTIME_DIR:-${RUNNER_TEMP}}/.semble-index`, and no workflow restores it with `actions/cache`. A grep of `review_autofix.yml` finds no `semble-index`.
- **Exact change:** add an `actions/cache` restore/save around the wrapper build, keyed on `semble-index-${{ runner.os }}-<pinned semble version>-<head tree SHA>`. Skip the build when `SEMBLE_INDEX_PATH` exists and loads, and keep the current fail-soft path on any load error.
- **Estimated savings:** about 45–60 s per re-review of an unchanged tree. The hit rate is unknown, because autofix pushes change the tree (inference).
- **Risk:** low. The tree-SHA key prevents a stale index, and no job is added. Rollback: remove the step.
- Finding check: new — the index build is not cached on this ref (`build_semble_wrapper.sh:127-131`). It was proposed as S1 in `analysis/workflow-optimization-2026-11-28-2.md`, which has no verdict in the processing report.

Cross-reference: Reliability 1 also removes the 16–22 s of retry backoff in each affected `cancel-active-runs` tick.

## Cost Optimizations

**1. Export `claude_*` fields in per-run cost telemetry**
- **Evidence:** every run row in this window shows `codex_calls=0` and `codex_tokens_used=0`. Claude-engine jobs, such as unblock judge 46883402693 with `CLAUDE_POOL available=true … accounts=13`, show no model spend in `cost_telemetry`. Fleet OpenRouter spend is visible: 52 calls, 40,439,198 total tokens.
- **Root cause:** `build_run_cost_telemetry` (`scripts/cost_audit.py:609-613`) builds `{field: parsed[field] for field in RUN_COST_TELEMETRY_FIELDS}`. That tuple (`:209-245`) has no `claude_*` keys, even though `parse_log` fills `CLAUDE_COUNT_KEYS` (`:128`) and the aggregate path sums them (`:1071-1093`).
- **Exact change:**
  ```python
  telemetry = {field: parsed[field] for field in RUN_COST_TELEMETRY_FIELDS}
  telemetry.update({k: parsed[k] for k in CLAUDE_COUNT_KEYS})
  telemetry["claude_cost_usd"] = parsed["claude_cost_usd"]
  ```
  Include the same keys in `AGGREGATABLE_COST_FIELDS` (`:246`). The fields are added alongside the existing ones, so current consumers ignore them.
- **Estimated savings:** indirect. Claude spend becomes attributable per run and family, which is required before Claude reasoning or model levels can be tuned.
- **Quality risk:** none. No model, prompt or effort change.
- Finding check: new — `scripts/cost_audit.py:611` still omits `claude_*`. It was raised as C1 in `analysis/workflow-optimization-2026-11-28-2.md`, which has no verdict.

**Semble and Serena assessment (no change proposed).** Semble added about 15 KB per review against prompts of 94,741–2,134,190 tokens, roughly 0.2–3% of a prompt. It neither materially reduces prompt growth nor adds noise: `semble_static_dup_bytes_total=0` and `semble_echo_lines_dropped=0`. Its cost is the bootstrap time (Speed 2), not tokens. Serena was disabled (`SERENA_ENABLED=false` in 46884160417 and 46883290112): 0 queries, 0 response bytes, 0 tool calls.

Failed review runs that had telemetry used 2,966,983 tokens (46874701332, 46857116908, 46874688874, 46881219252, 46854168817 and 46862746005), about 7.3% of the window's total. Reliability 3 is the prerequisite for reducing that.

## Reliability Improvements

**1. Skip empty PR-state batches in the scheduled closed-PR cleanup**
- **Failure evidence:** six scheduled `cancel` / `cancel-active-runs` runs between 12:40 and 12:43 UTC each failed 5 of 5 `gh api graphql` attempts with `Field must have selections (field 'repository' returns Repository but has no selections)` and `$owner`/`$name` declared but unused. Each then logged `Scheduled close cleanup could not resolve PR-state batch 1; preserving affected runs.`:
  - mongo-explorer 46883888869
  - binance-blessings 46883868360
  - multi-user-ai-agent 46883815907
  - bitsafe.io 46883612116
  - fbc_shutdown 46883489367
  - coding-workflows 46883895915

  The two runs that did not fail (tele-funtoken-msg-scoring 46883568198, fun-token-multi-chain 46883930540) logged no batch warning.
- **Root cause category:** a request-construction bug. `_cpr_fetch_pr_state_batches` (`cancel_on_pr_close.yml:240-258`) always builds `query(...){repository(owner:$owner,name:$name){` + aliases + `}}` and calls GraphQL even when the chunk contains no numeric PR number. The result is an empty selection set, which is exactly the reported error. Inference: on these runners, `split -l 50` of an empty `pr-numbers.txt` (built at `:317-321`) yields one empty chunk. This fits the pattern that the affected repos were the ones with no PR-linked active runs.
- **Exact fix** (inside `_cpr_fetch_pr_state_batches`):
  ```bash
              printf '{}\n' > "${output_file}"
              # No PR numbers: nothing to resolve, and an empty selection set is
              # rejected by GraphQL ("Field must have selections").
              if ! grep -qE '^[0-9]+$' "${numbers_file}"; then
                return 0
              fi
              ...
              local batch_pr_count=0
              while IFS= read -r pr_number; do
                case "${pr_number}" in ''|*[!0-9]*) continue ;; esac
                query+="pr_${pr_number}:pullRequest(number:${pr_number}){number state}"
                batch_pr_count=$((batch_pr_count + 1))
              done < "${batch_file_part}"
              query+='}}'
              [ "${batch_pr_count}" -gt 0 ] || continue
  ```
  Add a case to `tests/test_cancel_on_pr_close_closed_pr_runs.py` with an empty active-run snapshot that asserts no `gh api graphql` call is made.
- **Expected impact:** removes 6 false `##[error]` lines per hourly tick (`cron: "23 * * * *"`, `workflow-templates/ai-cancel-on-pr-close.yml:8`), about 30 GraphQL calls per tick, and 16–22 s per run. When a tick does have PR-linked runs, the cleanup resolves them as designed.
- **Rollback / fail-open:** the guard only short-circuits when there are no numbers. A non-empty batch follows the existing path unchanged, and the existing preserve-on-failure behaviour remains.
- Finding check: new — the defect is present at `.github/workflows/cancel_on_pr_close.yml:244-258`. It was raised in `analysis/workflow-optimization-2026-11-27.md` and `-11-28-2.md`, neither of which has a verdict in the processing report. The last processed doc is 2026-10-08.

**2. Accept `schedule` CI runs in `ci_cancelled_rerun.list_runs`**
- **Failure evidence:** in coding-workflows run 46883825443 (`Internal: AI Review Autofix Sweep`), every visible `CI_CANCELLED_RERUN` line (about 27 PRs, 10252–10542) shows `run=none action=skip reason=invalid_listing`, and no reruns were triggered. The same job spent `calls_in_job=117 paginated_in_job=23`.
- **Root cause category:** a contract drift between workflow triggers and validation. `.github/workflows/ci.yml:29-30` added `schedule: cron "30 4,10,16,22 * * *"` (issue #10156). `list_runs()` raises `invalid_listing` for any run whose `event` is not in `("pull_request", "push", "workflow_dispatch")` (`scripts/ci_cancelled_rerun.py:396`). As a result, any completed listing of the last 100 CI runs that contains a scheduled run is discarded as a whole.
- **Exact fix:** add `"schedule"` to the allowed event tuple at `ci_cancelled_rerun.py:396`. Scheduled runs run on main heads, and the downstream per-PR matching uses `head_sha`/`pull_requests`, so a scheduled run never matches a PR head. Add a fixture with one `event: "schedule"` run to `tests/test_ci_cancelled_rerun.py` and assert the listing is accepted.
- **Expected impact:** restores automatic single re-runs of cancelled CI for every open PR, which is 0% today in this sample. It also stops discarding the listing calls the job already makes.
- **Rollback / fail-open:** a one-token revert. All other schema checks (head SHA, path, conclusion and timestamps) stay strict.
- Finding check: new — the defect is present at `scripts/ci_cancelled_rerun.py:396`, and `ci.yml` has `schedule:` at lines 29-30. It was raised in `analysis/workflow-optimization-2026-11-29.md`, which has no verdict in the processing report.

**3. Attribute the terminal step when a failed job has no failed step (collector)**
- **Failure evidence:** 29 of 50 `review_autofix` failures have `job_name: "review / codex-agent"` and `step_name: null`. Examples: binance-blessings 46653877766 (5,496 s) and 46584826548 (5,109 s); tele-funtoken-msg-scoring 46866684065 and 46881219252; fun-token-multi-chain 46668397117; coding-workflows 46871150737 (4,646 s). These are not job timeouts: the `codex-agent` job has `timeout-minutes: 240` (`review_autofix.yml:1946`), and the durations range from 960 to 5,496 s.
- **Root cause category:** an attribution gap in the collector. `extract_failure_point` (`scripts/collect_workflow_logs.py:1110-1115`) returns `step_name=None` for a failed job that ran steps when no step has `conclusion == "failure"`, for example when the terminal step was `cancelled` or `timed_out`.
- **Exact fix:** in that branch, scan the job's steps in reverse and set additive keys `failure_point["terminal_step"]` and `failure_point["terminal_step_conclusion"]` to the last step whose conclusion is not `skipped`/`success`, falling back to the last step that ran. Leave `step_name` as `None` (backward compatible) and mirror the step into `symptom_step` only when it was `None`. Then bump the cache-version constant the way the cancelled-point backfill does (`:1145-1165`), so cached rows are re-derived.
- **Expected impact:** 29 of 50 review failures (58%) become attributable to a step, which identifies the next fix for the largest failure family.
- **Rollback / fail-open:** the keys are new and optional, and readers that ignore them are unaffected.
- Finding check: new — the gap is present at `scripts/collect_workflow_logs.py:1114`. The only related verdict is the applied `pre_runner_failure` work (processing report line 1236), which covers jobs that never ran a step, not this case.

**4. Unblock the dependency audit gate in fun-token-multi-chain (consumer action)**
- **Failure evidence:** `security_dependency_audit` failed 9 of 9 runs at `Enforce dependency audit gate`, for `session-server` (46650258961, 46844190732, 46736697860, 46824165811, 46818049403), `price-keeper` (46682693990, 46698454353) and `relayer` (46876655586).
- **Root cause category:** a gate enforcing real advisories in consumer dependencies (inference: no logs in the context show the findings).
- **Exact fix:** in fun-token-multi-chain, bump or override the flagged packages for those three services. Do not weaken the gate.
- **Expected impact:** −9 failures per window, 6% of all failures.
- **Rollback:** not applicable.
- Finding check: unverified — the consumer repository's code and the run logs were not readable from this checkout.

`BREAK_GLASS` and `CONTEXT_BUDGET_WARN`: 0 in every run. There is no rubric or prompt-size pressure signal.

Semble fallbacks: 25 in total. 24 are contract-test fallbacks in CI (46860641069, 46824336729, 46837836669, 46833448773 and 46830200213, 4 each) and in `test_and_mark_stable` 46828234419 (4); this is expected fail-open. 1 is a runtime fallback in implement 46870081912, which failed at `Run Codex implementation`; a single occurrence is healthy and rare, not a masked rollout. Serena probes: 0 OK, 0 failed, 0 skipped.

## AI Memory Health

No `AI_MEMORY_TELEMETRY` line appears in any `log_summary` in this window, and the deep-dive logs were not mounted. So retrieve hit rate, `estimated_tokens` versus budget, `keyword_method` distribution, `fail_open` and `enabled:false` counts, and push retries cannot be measured.

**1. Parse `AI_MEMORY_TELEMETRY` into run rows in the collector**
- **Evidence:** `scripts/collect_workflow_logs.py` imports `ai_memory_lib` (lines 30-38) but never extracts `AI_MEMORY_TELEMETRY` (grep finds only line 2184, a retries default). This section has been empty in this window and in `analysis/workflow-optimization-2026-11-28-2.md`.
- **Exact change:** while scanning logs (alongside the existing reviewer-findings extraction), add `run["ai_memory"] = {"retrieve": n, "retrieve_hits": n, "retrieve_tokens_sum": n, "fail_open": n, "disabled": n, "keyword_method": {...}, "push_retries_max": n}`. Parse each line's JSON and skip any malformed line.
- **Expected impact:** memory hit rate and fail-open rate become visible in every window, with no runtime change.
- Finding check: reopened — the 2026-10-08 verdict rejected AI Memory Health as measurement-only, because `AI_MEMORY_TELEMETRY` "is already emitted" (processing report line 2282). The new evidence addresses that reason: the lines are emitted, but the collector drops them. The analysis prompt requires this section, and it is that consumer that has no data.

## GH API Call Audit

**1. Classify GraphQL schema-validation errors as permanent in `gh_retry`**
- **Evidence:** the six cleanup runs in Reliability 1 each made 5 attempts (1/2/4/8/16 s backoff) on a deterministic validation error: about 30 wasted calls per hourly tick, roughly 720 per day across the fleet (inference from `cron: "23 * * * *"`). Each attempt also logged `gh_retry: dropped 694 bytes of stdout`.
- **Root cause:** `_is_gh_permanent_failure` (`scripts/gh_helpers.sh:2127-2130`) matches only HTTP 400/401/404/422 text and a few fixed messages. `gh api graphql` reports schema errors without such a status, so they are retried as transient.
- **Exact change:** add `|Field must have selections|is declared by [^ ]+ ?(query|operation)? ?but not used|Field '[A-Za-z_]+' doesn't exist on type|Parse error on ` to the regex. Rate-limit and transient detection are untouched.
- **Estimated reduction:** 4 of 5 calls per malformed-query occurrence, and any future query bug fails after 1 attempt. Rate-limit risk goes down; no call is added.
- Finding check: new — the regex at `scripts/gh_helpers.sh:2129` has no GraphQL patterns. It was raised in `analysis/workflow-optimization-2026-11-24.md`, `-11-27.md` and `-11-28-2.md`, none of which has a verdict. The applied API-003 verdict (line 1800) covers only HTTP 401.

**Other volumes observed (no change proposed):**

| Run | Step / job | Calls |
|---|---|---|
| sweep 46883825443 | review autofix sweep | `calls_in_job=117 paginated_in_job=23`, 116 on the PAT; part of this is the discarded CI listing fixed by Reliability 2 |
| heal intake 46883951862 | intake | `calls_in_job=16 paginated_in_job=2` |
| 46884160417 | post-merge dispatch | `calls_in_job=1` |
| 46884096613 | post-merge dispatch | `calls_in_job=0` |
| 46883290112 | post-merge validate dispatch (binance) | `used_in_job=3` |

- `promote_candidate_follow` (46884160640, 46884108668) makes one `GH_API_RETRY outcome=permanent … status=404 … promote-cycle-frozen` lookup per run, which is the expected "not frozen" probe and is not retried.
- No HTTP 429 or secondary-rate-limit events were observed.

## Prompt Cache & Memory System

- **Overall:** `cache_hit_rate` 0.79698, with 31,946,598 cache-read and 999,014 cache-write tokens against 7,138,965 prompt tokens. All 52 OpenRouter calls reported usage.
- **Per repo:** binance-blessings 0.846, coding-workflows 0.809, tele-funtoken-msg-scoring 0.719, fun-token-multi-chain 0.680. Cache writes are concentrated in consumers (fun-token-multi-chain 518,891, binance-blessings 336,830), while coding-workflows wrote only 5,054.
- **Low-hit runs:** all failed first-pass reviews: 46874701332 (0.006 on 311,316 prompt tokens), 46854168817 (0.0 on 133,819) and 46862746005 (0.0 on 94,741). High-hit successes: 46833922474 (0.909) and 46831103915 (0.870). Inference: low hits track the first review round (cold prefix), not prefix instability. No fragmentation source is evidenced in this window.
- **No `CONTEXT_BUDGET_WARN` lines.** Prompt growth is not eroding cache value.
- **No new recommendation.** Without deep-dive logs no specific unstable-prefix cause can be shown, and per-phase prompt-cache logging was previously rejected as measurement-only (processing report line 1633). Memory retrieval effectiveness is covered under AI Memory Health.

## Orchestrator Health

- **Poller:** `orchestrate_poll` ran 1,715 times with 0 failures and 172 cancelled (10%, superseded ticks). p50 was 583 s and p95 2,206 s. Outliers clustered on 2026-11-30 across four consumers at once: bitsafe.io 46376407836 (5,113 s) and 46354266719 (3,979 s), fbc_shutdown 46378328654 (4,378 s) and 46354160053 (4,303 s), mongo-explorer 46376800013 (4,147 s), multi-user-ai-agent 46354281749 (4,107 s). Inference: shared runner or API contention rather than per-repo state.
- **Stuck holds:** the unblock judges keep holding items whose operator step is still unset: `UNBLOCK_JUDGE item=5943 … hold=placeholder_retired ref=FANTASY_PRICING_BACKTEST_REVIEW_UNSET_OPERATOR_STEP outcome=holding` (46883402693) and item 969 `BSC_FUNOFT_ACTIVATION_UNSET_OPERATOR_STEP` (46882957744). All 144 unblock-judge runs succeeded.
- **Merge lease:** in 46883895915, PR 10434 held the main lease with `AUTOFIX_AUTO_MERGE_CHECKS outcome=timeout pending=21 ci_state=failure`, blocking 10414 and 10482. Both merged by 12:44 (46884096403), so the lease cleared.
- **PR 10434 loop:** at least 5 long review runs (46824136849, 46853846794, 46862469499, 46872548748 and others). Round 4 had `consolidator_missing` for all 4 reviewers (46862469499).
- **Poller support files:** the mongo-explorer poller 46884696964 logged `SEMBLE_AVAILABLE: false` and the `Optional support script … not found … merge-train release will be skipped this tick` notice (`orchestrate_poll.yml:297`). The helper name was truncated in the summary, so it is unverified which file was missing.
- **Indicators to track:** `ORCH_POLL_CYCLE_SUMMARY` wall time per repo; the count of `UNBLOCK_JUDGE … outcome=holding` per item age; `MERGE_LEASE outcome=proceed` latency behind a failing holder; review runs per PR (PR 10434 ≥ 5).
- **No new orchestrator change is proposed this window.** The cleanup fix in Reliability 1 is the actionable item that touches consumer control-plane health.

## Pipeline Flow Bottlenecks

| Stage | Dominant cost | Measured | Class |
|---|---|---|---|
| clarify / plan | negligible | p50 1–2 s (mostly skipped gates), p95 632 / 857 s | compute |
| implement | 220 runs, 1 failure (46870081912, Semble runtime fallback) | p95 867 s; slow 46822150012 (4,592 s), 46854623716 (3,949 s) | compute |
| review / autofix | 783 runs, 50 failures | p50 750 s, p95 4,459 s; telemetry wall p50 2,299 s, p99 9,459 s | compute + retry |
| CI | 78 runs, 13 failures | p50 606 s, p95 7,129 s; slow 46824336729 (11,645 s) | compute / queue |
| release gate | `test_and_mark_stable` 46828234419 failed at `Dispatch internal-validate.yml standalone` | 8,149 s; auto-release retried (46884248984, "1 failed attempt(s) so far, budget 3") | retry |
| short control jobs | runner queue | 61 of 73 s (46883027766); 43 of 62 s (46883067881); 47 s (46883290100); about 4–5 min for `heal-pr-reconcile` (46884096396, 46884160325) | queue |

**Repeated CI shard failure.** `tests-system-python (16)` failed in 3 runs (46828278922, 46818610566, 46816813315 for PR 10482). Shards 23 and 24 failed once each. No logs were available, so the failing test is unknown. Pull the shard-16 log from 46828278922 before acting; no CI change is proposed (see the dropped count).

**Fixes in order of end-to-end impact:**
1. Reliability 3: unblocks root-causing the largest failure family.
2. Reliability 2: cancelled-CI reruns, fewer stalled PRs.
3. Reliability 1 and GH API 1: consumer cleanup plus API waste.
4. Speed 1: probe parallelism.
5. Speed 2: Semble cache.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows (truncated)
- **Runs:** 993 runs, 58 failures (5.8%), p95 4,156 s.
- **Bottlenecks:** CI p95 7,129 s; review runs of 7,000–9,600 s (46814420203, 46831103915, 46862469499).
- **Failure modes:** 17 review failures (16 at `Run reviewer models`, 1 with a null step at 46871150737); CI shard 16 failing three times; the release gate 46828234419.
- **Cost driver:** 23,886,151 tokens (80.3% cache read).
- **Prioritized actions:**
  1. Reliability 2 (`ci_cancelled_rerun` schedule event). Finding check: new — `scripts/ci_cancelled_rerun.py:396`; 11-29 doc unprocessed.
  2. Reliability 3 (collector terminal-step attribution). Finding check: new — `scripts/collect_workflow_logs.py:1114`.
  3. GH API 1 (GraphQL permanent classification). Finding check: new — `scripts/gh_helpers.sh:2129`; 11-24/11-27/11-28-2 docs unprocessed.

### shubhodeep1/binance-blessings (truncated)
- **Runs:** 1,000 runs, 19 failures (1.9%).
- **Failure modes:** 10 review failures with a null step (for example 46653877766, 5,496 s); 1 at `review / gate` (46631971476); Copilot `pre_runner_failure`.
- **Cost driver:** 9,752,041 tokens, cache hit 0.846. Scheduled cleanup failure in 46883868360.
- **Prioritized actions:**
  1. Reliability 3. Finding check: new — `scripts/collect_workflow_logs.py:1114`.
  2. Reliability 1. Finding check: new — `.github/workflows/cancel_on_pr_close.yml:244-258`.
  3. Speed 1 (benefits its Claude-engine jobs). Finding check: new — `scripts/claude_pool_token.sh:254`.

### shubhodeep1/tele-funtoken-msg-scoring (truncated)
- **Runs:** 1,000 runs, 20 failures (2.0%).
- **Failure modes:** 15 review failures with a null step, plus 2 at `Run reviewer models` (46681710602, 46851696226).
- **Bottleneck:** the slowest Semble bootstraps (89.2 s average; 110,754 ms in 46881219252). Unblock judge 46883402693 spent 38 s on probes.
- **Prioritized actions:**
  1. Reliability 3. Finding check: new — `scripts/collect_workflow_logs.py:1114`.
  2. Speed 1. Finding check: new — `scripts/claude_pool_token.sh:254`.
  3. Speed 2. Finding check: new — `build_semble_wrapper.sh:127-131`; 11-28-2 S1 unprocessed.

### shubhodeep1/fun-token-multi-chain (truncated)
- **Runs:** 1,000 runs, 21 failures (2.1%).
- **Failure modes:** 9 of 9 `security_dependency_audit` failures; 3 of 5 `opBNB Migration Credit` failures at `Run step 009` (46641421139, 46652472492, 46668944868); 4 review failures.
- **Cost driver:** 5,963,946 tokens, cache hit 0.680 (the fleet's lowest), with 518,891 cache-write tokens.
- **Prioritized actions:**
  1. Reliability 4 (dependency advisories). Finding check: unverified — consumer code and logs not readable.
  2. Reliability 3. Finding check: new — `scripts/collect_workflow_logs.py:1114`.
  3. Speed 1 (unblock judge 46882957744, 21 s of probes). Finding check: new — `scripts/claude_pool_token.sh:254`.

### shubhodeep1/mongo-explorer
- **Runs:** 519 runs, 14 failures (2.7%); validate 46353381959 failed at `Enforce validation outcome`.
- **Notes:** poller 46884696964 had Semble unavailable and a missing optional helper; scheduled cleanup failed in 46883888869.
- **Prioritized actions:**
  1. Reliability 1. Finding check: new — `.github/workflows/cancel_on_pr_close.yml:244-258`.
  2. GH API 1. Finding check: new — `scripts/gh_helpers.sh:2129`.
  3. Reliability 3 (attribute its failures). Finding check: new — `scripts/collect_workflow_logs.py:1114`.

### shubhodeep1/multi-user-ai-agent
- **Runs:** 531 runs, 2 failures (0.4%).
- **Notes:** cleanup failure in 46883815907 (about 22 s of 32 s in retries); the provider-outage sweep 46883027766 queued 61 of 73 s.
- **Prioritized actions:**
  1. Reliability 1. Finding check: new — `cancel_on_pr_close.yml:244-258`.
  2. GH API 1. Finding check: new — `scripts/gh_helpers.sh:2129`.
  3. None further evidenced.

### shubhodeep1/fbc_shutdown
- **Runs:** 548 runs, 14 failures (2.6%); review 46262563073 failed at `Checkout PR head branch`.
- **Notes:** cleanup failure in 46883489367 (about 22 s of 40 s); poller outliers of 4,378 and 4,303 s.
- **Prioritized actions:**
  1. Reliability 1. Finding check: new — `cancel_on_pr_close.yml:244-258`.
  2. GH API 1. Finding check: new — `scripts/gh_helpers.sh:2129`.
  3. Reliability 3. Finding check: new — `scripts/collect_workflow_logs.py:1114`.

### shubhodeep1/bitsafe.io
- **Runs:** 530 runs, 1 failure (0.2%).
- **Notes:** cleanup failure in 46883612116 (about 16 s of 34 s); poller outliers of 5,113 and 3,979 s.
- **Prioritized actions:**
  1. Reliability 1. Finding check: new — `cancel_on_pr_close.yml:244-258`.
  2. GH API 1. Finding check: new — `scripts/gh_helpers.sh:2129`.
  3. None further evidenced.

## Metrics Appendix

**Runs**

| Scope | Runs | Success | Failure | Cancelled | Other | Fail rate | p50 s | p95 s |
|---|---|---|---|---|---|---|---|---|
| All | 6,121 | 3,828 | 149 | 208 | 1,936 | 2.43% | 199 | 2,233 |
| coding-workflows | 993 | 342 | 58 | 21 | 572 | 5.84% | 8 | 4,156 |
| binance-blessings | 1,000 | 512 | 19 | 22 | 447 | 1.90% | 95.5 | 2,107 |
| fun-token-multi-chain | 1,000 | 573 | 21 | 27 | 379 | 2.10% | 134.5 | 1,661 |
| tele-funtoken-msg-scoring | 1,000 | 475 | 20 | 23 | 482 | 2.00% | 26.5 | 1,792 |
| mongo-explorer | 519 | 468 | 14 | 26 | 11 | 2.70% | 296 | 2,505 |
| fbc_shutdown | 548 | 494 | 14 | 27 | 13 | 2.55% | 340 | 1,922 |
| multi-user-ai-agent | 531 | 482 | 2 | 31 | 16 | 0.38% | 362 | 2,140 |
| bitsafe.io | 530 | 482 | 1 | 31 | 16 | 0.19% | 384.5 | 2,418 |

**Failures by family (149):** `review_autofix` 50, `copilot_pull_request_reviewer` 48, `tier1_*` 16 (4 families × 4, all 0 s), `ci` 13, `security_dependency_audit` 9, `memory_maintenance` 6 (of 7), `opbnb_migration_credit` 3, and one each for `test_and_mark_stable`, `implement`, `validate` and `finalize_project_26`.

**Tokens and cost**

| Metric | Value |
|---|---|
| `or_calls` (usage available / unavailable) | 52 (52 / 0) |
| Prompt / completion tokens | 7,138,965 / 360,145 |
| Cache read / write tokens | 31,946,598 / 999,014 |
| Total tokens | 40,439,198 |
| `cache_hit_rate` (all / review_autofix) | 0.79698 / 0.797191 |
| `codex_calls` / `codex_tokens_used` | 0 / 0 |
| `claude_*` | not exported per run (Cost 1) |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (114 samples) | 22,500 / 9,529,480 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (review_autofix, 28 samples) | 2,299,000 / 9,458,920 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Tokens on failed review runs with telemetry | 2,966,983 (7.3%) |

**GH API**

| Source | Calls |
|---|---|
| Cleanup GraphQL retries (6 runs × 5) | 30 failed calls per tick |
| Sweep 46883825443 | 117 calls (23 paginated) |
| Heal intake 46883951862 | 16 calls (2 paginated) |
| Post-merge dispatch 46884160417 / 46884096613 | 1 / 0 calls |
| 429 / secondary limits | 0 observed |

**Semble and Serena**

| Metric | Value |
|---|---|
| `semble_query_calls` / `semble_query_bytes` | 14 / 209,219 (about 14,944 B per query) |
| `semble_sources_total` / `static_dup_bytes` / `echo_lines_dropped` | 95 / 0 / 0 |
| `semble_bootstraps` / failed / unused / ms | 14 / 0 / 0 / 903,984 (about 64,570 ms each) |
| `semble_fallbacks` (contract-test / runtime) | 25 (24 / 1: implement 46870081912) |
| Serena query / fallback / response bytes / tool calls / ms | 0 / 0 / 0 / 0 / 0 |

**MCP availability per target**

| Target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| Serena (all targets) | 0 | 0 | 0 |

Other MCP servers observed: none.

**Reviewer findings:** 783 review runs; 3 with lines. 1 run was unavailable (46862469499, `consolidator_missing` × 4). `minimax/minimax-m3` raised 5 findings with 2 lone, both rejected.

**Findings check**

| Status | Count |
|---|---|
| new | 8 (Speed 1, Speed 2, Cost 1, Reliability 1, Reliability 2, Reliability 3, GH API 1, and Reliability 4 counted under unverified below) → 7 new |
| recurring | 0 |
| reopened | 1 (AI Memory 1) |
| unverified | 1 (Reliability 4) |
| dropped: already fixed on this ref | 0 |
| dropped: previously decided | 4: Copilot reviewer `pre_runner_failure` batching or fixes (no owned workflow, processing report line 545); CI first-failing-test logging and re-sharding for shard 16 (lines 2280, 1999, 2046); runner queue-time fields (line 1236); prompt-cache logging (line 1633) |

Counts are distinct findings. Per-repo actions reuse them.

**Data gaps**
- The run-logs directory was not mounted, so no step logs could be read.
- The processing report is readable, but its last processed source doc is `workflow-optimization-2026-10-08.md`. The November docs that first raised items 1–3 and Cost 1 have no verdicts.
- Four repositories were truncated (listed in the Executive Summary).
- No log excerpts exist for the `memory_maintenance` (6 of 7 failed) and `tier1_*` failures, and their repository is not identified in the context.
- `test_and_mark_stable` 46828234419 has no log to root-cause from.
- The helper name in the poller's missing-helper notice was truncated.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 3 of 783 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 1.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-sonnet-5.5` | 2 | 3 | 1 | 0 | 0 |
| `google/gemini-3.1-flash-lite` | 2 | 2 | 0 | 0 | 0 |
| `minimax/minimax-m3` | 2 | 5 | 2 | 2 | 0 |
| `z-ai/glm-5.3-flash` | 2 | 4 | 0 | 0 | 0 |
