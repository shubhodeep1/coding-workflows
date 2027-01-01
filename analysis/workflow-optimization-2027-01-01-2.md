<!-- workflow-log-analysis: window_start=2027-01-01T02:55:48Z window_end=2027-01-01T16:04:20Z run=53162335522 -->
## Executive Summary

**Data gaps:**
- **Six repositories were not analysed.** Their run listings failed with `API rate limit exceeded for user ID 11442166` (HTTP 403) between 16:05:28 and 16:05:45Z:
  - `shubhodeep1/tele-funtoken-msg-scoring`
  - `shubhodeep1/fun-token-multi-chain`
  - `shubhodeep1/binance-blessings`
  - `shubhodeep1/mongo-explorer`
  - `shubhodeep1/multi-user-ai-agent`
  - `shubhodeep1/fbc_shutdown`
- **`shubhodeep1/coding-workflows` is truncated.** `page_limit_reached=true`, so only part of its runs are listed.
- **Only two repositories have data:** `shubhodeep1/coding-workflows` and `shubhodeep1/bitsafe.io`.
- **The run-logs folder does not exist in this sandbox.** `/home/runner/work/_temp/workflow-log-output` is missing, so every finding rests on `analysis_context.json` (run rows and `log_summary`) plus reads of the current code. Confidence is lowered wherever a claim would need the untruncated step logs.

**Findings:**
- **The collector lost 6 of 8 repositories to a primary rate limit that was 1–18 seconds from resetting (Reliability 1).**
  - The poller run `53160985344` on `shubhodeep1/coding-workflows` ended with `GH_PAT_BUDGET … remaining=0 reset=1798819546`. That reset time is 16:05:46Z.
  - The collector's six 403s were at 16:05:28–16:05:45Z.
  - `gh_api_json` in `scripts/collect_workflow_logs.py` (lines 1590–1598) retries a "rate limit" error after only 1s and then 2s.
  - A bounded wait until the reset would have collected every repository.
  - Impact: restores coverage from 2 to 8 repositories in such windows. Confidence: high.
- **The review merge path holds a runner for about 45 minutes, and then often hands off to the poll tick anyway (Speed 1).**
  - The "Enable auto-merge on PR" step took 2143–2752s in 6 review runs: `53146161031`, `53143740378`, `53127143035`, `53131792270`, `53148201165` and `53151106575`.
  - Run `53143740378` recorded `auto_merge_wait outcome=timeout waited_s=2700 ci_state=absent`: CI never started inside the budget.
  - The CI runner wait has a p50 of 3382s, longer than the 45-minute budget.
  - Impact: roughly 20–30 minutes of per-run droplet time saved on affected runs. Confidence: medium.
- **Semble has been completely broken for this whole window.**
  - All 12 lazy bootstraps failed, with 12 fallbacks for `reason=lazy-bootstrap-failed`.
  - Every bootstrap with a stage recorded shows `stage=install_unavailable`.
  - There were 0 queries and 120,051 ms of bootstrap time was wasted.
  - The `stage=` token cannot tell a pip failure from a version-pin mismatch (Reliability 2).
  - Impact: one cause token is needed to diagnose a 100% failure rate. Confidence: high.
- **Reading AI memory takes 33–54 seconds in coding-workflows, and about 90% of that is the branch clone, not record selection (Speed 2).**
  - Examples: `retrieve_duration_ms_max=54353` with select 3325 ms (`53127143035`), and 33533 with select 3858 ms (`53146161031`). The bitsafe.io retrieves took 5.5–6.2s.
  - `read_memory_root_from_branch` (`scripts/ai_memory_lib.py`, lines 4219–4235) does a full-tree depth-1 clone.
  - Impact: about 25–45 seconds saved per review, clarify or implement run. Confidence: medium.
- **The promote-candidate backstop is stuck: the follower cannot read the cycle state (Orchestrator 1).**
  - The line `PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=state_unavailable … detail=extract_failed state_bytes=0 stage=initial` repeats (runs `53157662940` and `53161611416`).
  - The freeze age is 44873–46873s (about 13 hours) for tracking issue 12791.
  - The extractor's stderr is discarded at `scripts/promote_candidate_follow.sh:296`.
  - Confidence: medium.

## Speed Optimizations

**1. Critical path: hand the review's final-CI merge wait to the poll tick early when CI has not started.**
- **Evidence:** the "Enable auto-merge on PR" step is the slowest step in 6 review runs: `53146161031` 2629s, `53143740378` 2747s, `53127143035` 2752s, `53131792270` 2143s, `53148201165` 2570s and `53151106575` 2749s.
  - The collector rows show:
    - `53143740378`: `auto_merge_wait outcome=timeout waited_s=2700 ci_state=absent`
    - `53146161031`: `outcome=blocked reason=failing_check ci_state=success waited_s=2580`
  - CI runner wait has p50 3382s and p95 4662s (14 runs). Full CI runs took 2015–6380s, for example `53147564916` at 6380s.
- **Root cause:** `AUTO_MERGE_CHECKS_WAIT_MINUTES` defaults to 45 (`.github/workflows/review_autofix.yml:1278`; `scripts/pr_checks_lib.sh:2686`).
  - The `codex-agent` job holds its own `do-runner-ci-<run_id>` droplet (`review_autofix.yml:1238`) for the whole wait.
  - The comment at `scripts/pr_checks_lib.sh:10904-10921` says the wait is "holding a runner".
  - On timeout, `_pr_final_ci_merge_pending_mark` already hands the merge to the poll tick through `_mt_final_ci_merge_resume`. When CI is still queued, the 45 minutes mostly buy nothing.
- **Change:** in `_pr_wait_for_required_checks` (`scripts/pr_checks_lib.sh`), add `AUTO_MERGE_CHECKS_QUEUED_HANDOFF_MINUTES`.
  - Default 15; 0 keeps today's behaviour. Give the default in the script as well, per §8.
  - After that many minutes, if the bound CI run for the head is still `queued` or absent, end the wait with outcome `timeout` and call the existing `_pr_final_ci_merge_pending_mark … checks_wait_timeout`.
  - Log one extra token on the existing line: `AUTOFIX_AUTO_MERGE_CHECKS … outcome=timeout … handoff=queued`.
  - This needs no new API call, because each poll already lists `actions/runs?head_sha=`.
- **Estimated saving:** about 30 minutes of droplet time per affected review run, and about 2.5 runner-hours over the 6 runs above. Once CI turns green, the merge waits at most one poll tick; polls started about every 5–15 minutes in this window.
- **Risk:** medium. The hand-off path runs in production, but the merge now lands up to one tick later in the queued case. Rollback is setting the variable to 0.

Finding check: reopened — the 2026-12-30 verdict "S1 step 2 (bound or stop the auto-merge wait early)" was rejected because "the doc itself gates it on step-1 data, which does not exist yet". That data now exists: `auto_merge_wait` rows for `53143740378` (timeout, `ci_state=absent`, 2700s) and `53146161031` (blocked, 2580s).

**2. Critical path: make the AI-memory read clone sparse.**
- **Evidence:** retrieve time (`duration_ms`) against select time (`select_duration_ms`):

  | Repo | Run | Retrieve | Select |
  |---|---|---|---|
  | coding-workflows | `53127143035` | 54,353 ms | 3,325 ms |
  | coding-workflows | `53143740378` | 35,121 ms | 3,331 ms |
  | coding-workflows | `53146161031` | 33,533 ms | 3,858 ms |
  | coding-workflows (clarify) | `53162333112` | 38,049 ms | 85 ms |
  | bitsafe.io (0 records considered) | `53097972458` | 6,183 ms | 2,463 ms |
  | bitsafe.io (0 records considered) | `53100997242` | 5,550 ms | 2,908 ms |

- **Root cause:** per its comment at `scripts/ai_memory.py:218-222`, `cmd_retrieve`'s `duration_ms` is the branch read plus selection plus the output write. The gap of about 30–50s is therefore the branch read.
  - `read_memory_root_from_branch` clones the whole memory-branch tree at `--depth 1` (`scripts/ai_memory_lib.py:4221-4235`).
  - The write path already uses `--filter=blob:none` with a sparse cone (`ai_memory_lib.py:3531-3534`).
  - That the large coding-workflows branch tree causes the gap is an inference, supported by bitsafe.io's empty memory being about 6x faster.
- **Change:**
  - In `_clone_memory_branch_for_read`, add `--filter=blob:none --no-checkout`, then a sparse checkout of `memory_root_relative` only.
  - If the sparse steps fail, fall back to the current clone, the same pattern `_clone_for_memory_branch` uses.
  - Keep the `_read_clone_timeout_secs()` timeout and `_run_memory_read_with_retry`.
- **Estimated saving:** about 25–45s per retrieve on coding-workflows, once on the critical path of every review, clarify and implement run.
- **Risk:** low to medium. A server without partial-clone support ignores the filter. `_sync_memory_reference_files` reads from `repo_root`, not from the clone.

Finding check: new — no prior verdict covers read-clone sparsity. The 2026-12-29 R1 (`AI_MEMORY_READ_CLONE_TIMEOUT_SECS`, applied) only bounds the clone, and the clone is still present at `ai_memory_lib.py:4221`.

*Micro-optimizations:* none proposed. The pre-push affected-test gate (2101–2986s in `53139688408`, `53136216661` and `53132274432`) cannot be analysed, because those rows were not log-selected and carry no `prepush_*_secs` fields.

## Cost Optimizations

Claude spend in the window was **$53.68**. Review/autofix accounts for **$50.24 (94%)**, at about $4–12 per run; for example, `53158655153` cost $11.82 over 12 calls and `53158777698` cost $10.86.
- OpenRouter totals: 35.05M tokens, of which 29.73M were cache reads.
- `break_glass_count=0`; `context_budget_warn_count=0`.
- Semble: 0 queries and 0 logged bytes. It is adding nothing to prompts, good or bad, because it never comes up.
- Serena sent no telemetry (it is disabled).

**1. Runner cost of the 45-minute merge wait.** Same finding as Speed 1.
- **Evidence:** about 2629–2752s of droplet time per affected run (6 runs listed in Speed 1). `runner_slots_by_family.review_autofix` is 33,777 slot-seconds over 10 runs.
- **Change:** as in Speed 1.
- **Estimated saving:** about 2.5 droplet-hours in this window.
- **Quality risk:** none to review quality. There is a small delay to merge.

Finding check: reopened — same evidence and prior verdict as Speed 1 (2026-12-30 "S1 step 2", rejected pending data that now exists).

**2. Wasted Semble bootstrap time.**
- **Evidence:** 12 bootstraps used 120,051 ms with 0 queries.
  - review_autofix: 10 bootstraps, 110,207 ms.
  - orchestrate_poll: 2 bootstraps, 9,844 ms (run `53160985344`, target `judge-context`).
  - All were `semble_bootstraps_unused`.
- **Change:** fix the root cause after the cause token from Reliability 2 identifies it. Changes to the bootstrap cache or skip policy were already decided and are not re-proposed here.
- **Estimated saving:** about 10s of runner time per review run. This is small; the real value is getting Semble working at all.
- **Quality risk:** none.

Finding check: recurring — the 2026-12-31-2 Reliability 1 verdict (`stage=` token, applied, PR 12720) is on this ref, yet 12 of 12 bootstraps still fail at `install_unavailable`.

## Reliability Improvements

**1. Let the collector wait out a primary rate limit before giving up on a repository.** Expected impact: coverage rises from 2 of 8 to 8 of 8 repositories in windows like this one.
- **Evidence:** `coverage.repositories_failed` lists 6 repositories, all `API rate limit exceeded for user ID 11442166 … (HTTP 403)`, at 16:05:28, :31, :35, :38, :41 and :45.
  - The shared PAT's reset is `1798819546`, which is 2027-01-01T16:05:46Z. Both pollers reported it: `53160985344` (`remaining=0`) and the bitsafe.io poller `53161007474`.
- **Root cause (retry/backoff):**
  - `RETRY_MARKERS` includes `"rate limit"` (`scripts/collect_workflow_logs.py:108-118`).
  - `gh_api_json` sleeps `backoff_seconds * attempt`, which is 1s then 2s, before raising (lines 1590–1598).
  - A primary limit needs a wait until `reset`, not a short backoff.
- **Change (in `gh_api_json`):**
  - Only for a primary limit: stderr contains `api rate limit exceeded` and not `secondary`.
  - Read `gh api rate_limit` once; this read does not count against the core budget (§14).
  - If `reset - now <= COLLECTOR_RATE_LIMIT_MAX_WAIT_SECS` (new, default 180), sleep until `reset + 2` and retry once. Otherwise raise as today.
  - Log `COLLECTOR_RATE_LIMIT_WAIT scope=<runs|jobs|logs> waited_s=<n> outcome=retry|skip`.
- **Rollback/fail-open:** a failed `rate_limit` read keeps today's behaviour. The maximum added time is 180s per collection.

Finding check: new — no prior verdict on collector primary-limit handling. The current code at `collect_workflow_logs.py:1590-1598` still uses the 1–2s backoff.

**2. Add a Semble install cause token, to separate a masked broken rollout from healthy fail-open.** Expected impact: one cause token to diagnose a 100% failure rate.
- **Evidence:** Semble runtime fallbacks by run:

  | Run | Fallbacks | Stage | Target |
  |---|---|---|---|
  | `53158777698` | 2 | `install_unavailable` | `reviewer-context` |
  | `53158655153` | 2 | `install_unavailable` | `reviewer-context` |
  | `53146161031` | 1 | `install_unavailable` | `reviewer-context` |
  | `53143740378` | 1 | `install_unavailable` | `reviewer-context` |
  | `53127143035` | 1 | `install_unavailable` | `reviewer-context` |
  | `53160985344` | 2 | `install_unavailable` | `judge-context` |
  | bitsafe.io `53097972458` | 1 | none recorded | `reviewer-context` |
  | bitsafe.io `53100997242` | 1 | none recorded | `reviewer-context` |

  - The poller `log_summary` shows `SEMBLE_INSTALL_MS: 4902` followed by `SEMBLE_AVAILABLE: false`.
  - This is a broken rollout hidden by fail-open, not rare healthy fallback. The 40 `contract-test` fallbacks are test noise and are already counted separately.
- **Root cause:** `install_unavailable` means `install_semble.sh` exited 0 after `mark_unavailable` (`scripts/semble_helpers.sh:358-359`). That happens when pip failed or when the installed binary does not match the pin (`scripts/install_semble.sh:234-239`). The specific cause goes only to free-text `log` lines.
- **Change:**
  - In `install_semble.sh`, have `mark_unavailable` take a fixed token: `python_missing|mktemp_failed|neutral_cwd|pip_failed|pin_mismatch`. Write it as the second line of `SEMBLE_INSTALL_RESULT_FILE`.
  - In `semble_ensure_ready`, read it and append `cause=<token>` to the `SEMBLE_BOOTSTRAP … stage=install_unavailable` line and its `SEMBLE_FALLBACK` line.
  - `build_run_cost_telemetry` already aggregates `semble_fallback_causes`, so no collector change is needed.
- **Fail-open:** unchanged; the token is only logged.

Finding check: recurring — the 2026-12-31-2 Reliability 1 verdict (`stage=` token, applied) did not stop the failures: 12 of 12 still fail in this window, and `stage` alone cannot name the failure.

**3. Classify the failures that currently end at step level with no reason.** Expected impact: 2 failure classes become attributable.
- **Evidence:**
  - bitsafe.io `53080336164` (AI Memory Maintenance) failed at "Run memory compaction" after 0s. The step prints `reason=support_checkout_missing|script_unavailable|support_commit_mismatch` in its `::error::` lines (`.github/workflows/memory_maintenance.yml:490-503`), but `scripts/collect_workflow_logs.py` has no parser for it.
  - coding-workflows `53134705101` (Security Audit, PR #12793) failed at "Resolve trusted audit support commit" after 0s. Its `::error::` exits (`.github/workflows/security-audit.yml:193`, `:201` and `:211`) carry no reason token at all.
- **Root cause category:** an observability gap. Both are fail-closed trust checks that exit in under a second.
- **Change:**
  - Add `_root_failure_class_from_memory_compaction`, beside `_root_failure_class_from_promote_cycle_failed` (`collect_workflow_logs.py:3635`). It parses `ai-memory compaction in … (reason=<token>`.
  - Append `(reason=identity_unapproved|main_unprotected|stable_tag_unavailable)` to the three security-audit `::error::` lines, and parse that the same way.
- **Fail-open:** the parsers fail open, and the workflow exits stay fail-closed.

Finding check: new — no prior verdict covers either class, and grep finds no compaction or security-audit parser in `collect_workflow_logs.py`.

**4. Reviewer panel collapse from `memory_limit`.** Expected impact: lower; low confidence.
- **Evidence:**
  - `53143740378` (PR 12834, round 3) recorded `reviewer: memory_limit 3, ok 1`; the killed models were `z-ai/glm-5.3-flash` twice and `openai/gpt-6-luna` once. Only the two Claude reviewers' findings were counted, and 2 OpenRouter calls had usage unavailable.
  - bitsafe.io `53097972458` recorded 1 `gpt-6-luna` `memory_limit`.
- **Root cause (inference):** the `REVIEWER_MAX_RSS_MB` cap is 6000 MB (`scripts/review_run_reviewers.sh:157`), and `memory_limit` is not retried. Peak RSS is recorded (#11862), but the run rows do not carry it.
- **Change:** have the collector keep the `peak_rss_mb` value next to `engine_attempts.reviewer_memory_limit_models`. That shows whether kills cluster near the cap or are runaway growth before any cap change.
- **Rollback:** additive field only.

Finding check: new — the prior entry "reviewer-memory … reductions" is listed as *Intentionally deferred* (report line 407). Attribution (PR 11945) is on the ref, but the kills continue.

## AI Memory Health

From the 6 rows with `ai_memory`:

| Metric | Value |
|---|---|
| Retrieves | 7 |
| Hits (`records_selected>0`) | 5 (71%) |
| Misses | 2, both `miss_no_eligible` on bitsafe.io (`53097972458`, `53100997242`; `records_considered=0`, 134 tokens) |
| `keyword_method` | `llm` 5, `plain` 2 (clarify `53162333112`), `none` 0 |
| Tokens per hit | about 1,366–1,397 (the budget is not in the telemetry) |
| `fail_open`, `disabled`, `unavailable` | all 0 |
| Push retries | highest in `53127143035`: `push_retries_max=8`, 13 `non_fast_forward` |

- The dominant cost is read latency: 33–54s on coding-workflows against about 6s on bitsafe.io. See Speed 2.

**1. Sparse read clone.** See Speed 2.

Finding check: new — same evidence as Speed 2; no prior verdict on read-clone sparsity.

Push contention (up to 8 retries, 13 `non_fast_forward`) was already decided and is not re-proposed.

## GH API Call Audit

**Observations (no recommendation):**
- **Poller** (`GH_PAT_STEP_CALLS`):

  | Run | Calls | `process_tracking` | `merge_train_release` | Remaining at end |
  |---|---|---|---|---|
  | `53157990531` | 202 | 129 | 53 | 2990 |
  | `53159770485` | 229 | 138 | 70 | 1257 (below `POLL_OPTIONAL_PAT_FLOOR=1500`) |
  | `53160985344` | 261 | 169 | 71 | 0 (403) |

  - Over the three runs the shared PAT dropped from 2990 to 0.
  - bitsafe.io polls use the same PAT: `53161007474` (21 calls, remaining 1245) and `53159239920` (43 calls, remaining 2520).
  - The `process_tracking` call volume was previously decided, so it is not re-proposed.
  - `merge_train_release` is a core backstop step with no budget gate (`orchestrate_poll.yml:436-443`). Its poller `MERGE_TRAIN_RELEASE_SUMMARY` counters were truncated out of the summaries, so no saving from batching it can be shown.
- **Other consumers:**
  - `runner_env_gap_check` `53160497793`: 116 calls for 30 jobs.
  - Sweep `53159070052`: 36 calls, of which 18 were `sweep_enumerate`.
  - Post-merge jobs: 2 calls each.
  - No HTTP 429 or secondary-limit events were seen.

**1. Collector wait until the primary-limit reset.** See Reliability 1.
- No API calls are added; only one `rate_limit` read, which does not count against the core budget.
- Rate-limit risk reduction: 6 repository listings recovered instead of lost.

Finding check: new — same evidence as Reliability 1 (`collect_workflow_logs.py:1590-1598`).

## Prompt Cache & Memory System

- **Claude:**
  - `claude_cache_hit_rate` 0.751 overall: review_autofix 0.743, implement 0.915, security_audit 0.849.
  - Clarify is 0.248: run `53162333112` wrote 107,326 cache tokens and read 35,474 over 2 single-turn calls.
  - Cache writes were 6.98M against 21.08M reads.
- **OpenRouter:**
  - `cache_hit_rate_usage_available` is 0.855, with coverage 0.95 (38 of 40 calls had usage).
  - The overall `cache_hit_rate` is `null` because 2 calls in `53143740378` had no usage, matching the `memory_limit` kills.
  - Per repo: bitsafe.io 0.915 (coverage 1.0); coding-workflows usage-available 0.794.
- **Warnings:** there were no `CONTEXT_BUDGET_WARN` lines, so there is no sign of prompt-size pressure.

No new recommendations. The clarify and review prompt-cache layout and its instrumentation were already decided; they are counted under "dropped: previously decided".

## Orchestrator Health

**1. The promote-candidate crash-release backstop cannot read the cycle state.**
- **Evidence:**
  - `53157662940` (15:18): `PROMOTE_CANDIDATE_FOLLOW outcome=frozen age_secs=44873`.
  - `53161611416` (15:52): `age_secs=46873`.
  - Both print `PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=state_unavailable … tracking_issue=12791 … detail=extract_failed state_bytes=0 stage=initial`.
  - Every consumer run in the window executes the promote-candidate commit `a008b3a5`.
- **Root cause:** `orchestrate_state_v2.py extract` fails, but its stderr and exit code are discarded (`2>/dev/null`, `scripts/promote_candidate_follow.sh:295-296`).
- **Change:**
  - Record the extractor's exit code and the first stderr token, reduced to `[a-z_]` and at most 32 characters, into `FOLLOW_STATE_EXTRACT_RC` and `FOLLOW_STATE_EXTRACT_ERR`.
  - Append `extract_rc=<n> extract_err=<token>` to both `state_unavailable` lines (lines 742 and 900).
  - This is log only; the freeze-keeping behaviour is unchanged.
- **Indicator:** count of `PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=state_unavailable` per day, and the freeze `age_secs` trend.

Finding check: recurring — the 2026-12-31 Reliability 1 verdict (follower `detail=`/`state_bytes=`/`stage=`, applied, PR 12718) is on the ref, but the skip is still happening on every follower tick in this window.

**Other indicators (observations):**
- orchestrate_poll: 95 runs, 74 success, 21 `cancelled_before_first_step` (for example `53161779074`, `53161336150`, `53160293598`).
- Poll p50 is 251s and p95 1077s; coding-workflows poll steps ran 7.8–16.4 minutes.
- `MERGE_LEASE_QUEUE base=main holder=12841 held_s=3152 waiters=0`.
- `MERGE_CONTROLLER` is still in `shadow` mode.
- Sweep `53159070052`: `dispatched=1 skipped_active=6 candidates=8`.
- The zombie queued runs `47900176961` and `47900652161` (about 596 hours old) are correctly ignored (`ZOMBIE_RUN_IGNORED`).

## Pipeline Flow Bottlenecks

Ordered by end-to-end impact:

1. **Queueing (CI).**
   - CI runner wait: p50 3382s, p95 4662s (14 runs).
   - Review/autofix runner wait: p50 270s, p95 3731s.
   - CI quick jobs queued 70–152s (for example `53159530545` 152s, `53160032492` 112s).
   - Re-sharding and queue changes were previously decided and are not re-proposed.
2. **Review → merge hand-off.** The 45-minute in-runner wait is dominated by CI queueing, not compute. See Speed 1.

   Finding check: reopened — 2026-12-30 "S1 step 2" was rejected for lack of data, and `auto_merge_wait` now shows `timeout ci_state=absent waited_s=2700` in `53143740378`.
3. **Compute in CI.**
   - "Orchestrate poll process unit tests": 1076–1513s (for example `53147564916`, `53149682970`).
   - System-Python shards: 1118–1751s.
   - Both were previously decided (parallel job already exists; sharding rejected).
4. **Fixed setup tax per AI phase.** AI-memory retrieve read takes 30–50s. See Speed 2.

   Finding check: new — `read_memory_root_from_branch` is a full-tree clone at `ai_memory_lib.py:4221`.
5. **Retries and conflicts.** No retries (`retries=0` on every listed row). No merge-conflict signals were surfaced.
6. **Pre-push gate.** 911–2986s (`53147060459`, `53139688408`, `53136216661`, `53132274432`) is unattributed: the rows lack `prepush_*` fields (not log-selected). This is a data gap, not a recommendation.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows (truncated listing)
- **Bottlenecks:**
  - CI queue (p50 3382s).
  - The 45-minute review merge wait.
  - Memory retrieve of 33–54s.
  - Poller runs of 7.8–16.4 minutes.
- **Failure modes:**
  - 47 failures (4.7%). 44 are GitHub's Copilot code review, which this repo does not own and whose check-runs are already excluded from the merge gate (`scripts/pr_checks_lib.sh:343`, `:823`, `:967`).
  - 2 are CI: `53134059085` (wiring-guard step) and `53149682970` (`tests/test_merge_lease_ready_grant.py`).
  - 1 is security audit (`53134705101`).
  - The PAT reached 0 in `53160985344`.
- **Cost drivers:** review/autofix spends $38.81 of Claude across 46 calls, plus 17.48M OpenRouter tokens.
- **Top actions:**
  1. Early queued hand-off for the merge wait (Speed 1).
     Finding check: reopened — 2026-12-30 "S1 step 2" rejected pending data; `53143740378` now shows `timeout ci_state=absent` after 2700s.
  2. Collector primary-limit wait (Reliability 1).
     Finding check: new — `collect_workflow_logs.py:1590-1598` backs off 1–2s; PAT reset was 16:05:46Z, 1–18s after the failed listings (16:05:28–45Z).
  3. Sparse memory read clone (Speed 2).
     Finding check: new — `ai_memory_lib.py:4221-4235` full-tree clone; 30–50s gap between retrieve and select in `53127143035` and `53146161031`.

### shubhodeep1/bitsafe.io
- **Bottlenecks:** runner queue waits on `do-runner-4gb`: about 100s in `53157508456` and about 86s in `53158128432`.
- **Failure modes:**
  - 1 failure: `53080336164`, memory compaction, 0s, reason not collected.
  - Semble: 3 of 3 bootstraps failed (48,844 ms).
  - Memory retrieves miss with 0 records considered.
- **Cost drivers:** $14.87 of Claude across 20 calls. `cache_hit_rate` is 0.915.
- **Top actions:**
  1. Semble cause token (Reliability 2).
     Finding check: recurring — 2026-12-31-2 R1 `stage=` applied; all 3 bitsafe.io bootstraps still failed.
  2. Memory-compaction failure classification (Reliability 3).
     Finding check: new — no parser for `memory_maintenance.yml:490-503` `reason=` tokens in `collect_workflow_logs.py`.
  3. No third action is supported by this window's bitsafe.io evidence.

### shubhodeep1/tele-funtoken-msg-scoring
Not analysed: the run listing failed with a primary rate limit at 16:05:28Z.
- Action: restore collection (Reliability 1).
  Finding check: new — failed 18s before the PAT reset at 16:05:46Z.

### shubhodeep1/fun-token-multi-chain
Not analysed: the run listing failed with a primary rate limit at 16:05:31Z.
- Action: Reliability 1.
  Finding check: new — failed 15s before the reset.

### shubhodeep1/binance-blessings
Not analysed: the run listing failed with a primary rate limit at 16:05:35Z.
- Action: Reliability 1.
  Finding check: new — failed 11s before the reset.

### shubhodeep1/mongo-explorer
Not analysed: the run listing failed with a primary rate limit at 16:05:38Z.
- Action: Reliability 1.
  Finding check: new — failed 8s before the reset.

### shubhodeep1/multi-user-ai-agent
Not analysed: the run listing failed with a primary rate limit at 16:05:41Z.
- Action: Reliability 1.
  Finding check: new — failed 5s before the reset.

### shubhodeep1/fbc_shutdown
Not analysed: the run listing failed with a primary rate limit at 16:05:45Z.
- Action: Reliability 1.
  Finding check: new — failed 1s before the reset.

## Metrics Appendix

**Runs**

| Scope | Runs | Success | Failure | Cancelled | Other/skipped | p50 s | p95 s |
|---|---|---|---|---|---|---|---|
| All | 1144 | 514 (44.9%) | 48 (4.2%) | 35 | 547 | 11 | 2366 |
| coding-workflows | 996 | 414 | 47 (4.72%) | 35 | 500 | 10 | 2530.5 |
| bitsafe.io | 148 | 100 | 1 (0.68%) | 0 | 47 | 116.5 | 339.6 |
| review_autofix | 144 | 144 | 0 | 0 | 0 | 602.5 | 4043.6 |
| ci | 93 | 80 | 2 | 11 | 0 | 489 | 5172.2 |
| orchestrate_poll | 95 | 74 | 0 | 21 | 0 | 251 | 1076.8 |
| copilot_pull_request_reviewer | 47 | 3 | 44 (93.6%) | 0 | 0 | 57 | 230.2 |
| security_audit | 17 | 16 | 1 | 0 | 0 | 189 | 377.6 |
| memory_maintenance | 1 | 0 | 1 | 0 | 0 | 16 | 16 |

**Cost, tokens and review telemetry**

| Metric | All | coding-workflows | bitsafe.io |
|---|---|---|---|
| Claude cost USD | 53.68 | 38.81 | 14.87 |
| Claude calls / turns | 66 / 298 | 46 / 203 | 20 / 95 |
| Claude output tokens | 187,442 | 95,869 | 91,573 |
| Claude cache read / write | 21.08M / 6.98M | 13.69M / 5.23M | 7.39M / 1.75M |
| `claude_cache_hit_rate` | 0.751 | 0.723 | 0.809 |
| OR calls (usage available) | 40 (38) | 28 (26) | 12 (12) |
| OR prompt / completion / total | 2.70M / 256k / 35.05M | 1.69M / 165k / 17.48M | 1.00M / 91k / 17.56M |
| `cache_hit_rate` | null (coverage 0.95; usage-available 0.855) | null (0.929; 0.794) | 0.915 |
| `wall_clock_p50_ms` / `p99_ms` | 39,500 / 5,801,400 | 34,000 / 5,808,000 | 251,000 / 1,748,700 |
| `break_glass_count` | 0 | 0 | 0 |
| `context_budget_warn_count` | 0 | 0 | 0 |

**GH API (`GH_PAT_BUDGET` and `GH_PAT_STEP_CALLS`)**

| Run | Job | Calls | Top steps | Remaining |
|---|---|---|---|---|
| `53160985344` | poll | 261 | process_tracking 169, merge_train_release 71 | 0 (403) |
| `53159770485` | poll | 229 | 138 / 70 | 1257 |
| `53157990531` | poll | 202 | 129 / 53 | 2990 |
| bitsafe.io `53159239920` | poll | 43 | standalone_stall_recovery 17 | 2520 |
| bitsafe.io `53161007474` | poll | 21 | unblock_scan 5 | 1245 |
| `53159070052` | sweep | 36 | sweep_enumerate 18 | 2868 |
| `53160497793` | env-gap-check | 116 | — | — |

- Collector listing failures: 6 (primary rate limit, 16:05:28–45Z).

**Semble, Serena and MCP availability**

| Server / target | Probe/bootstrap ok | failed | skipped | Queries | Logged bytes | Fallbacks |
|---|---|---|---|---|---|---|
| Semble (all) | 0 | 12 | 0 | 0 | 0 | 52 (contract-test 40, lazy-bootstrap-failed 12) |
| Semble `reviewer-context` | 0 | 10 | 0 | 0 | 0 | 10 |
| Semble `judge-context` | 0 | 2 | 0 | 0 | 0 | 2 |
| Serena | 0 | 0 | 0 | 0 | 0 response bytes | 0 |

- Semble bootstrap time: 120,051 ms in total, all unused. Sources 0; `static_dup_bytes` 0.
- Other MCP servers observed: none.

**AI memory:** 7 retrieves; 5 hits (71%); `llm` 5, `plain` 2; highest retrieve duration 54,353 ms; `fail_open` 0; highest push retries 8.

**Reviewer findings:**
- 144 review runs, of which 6 had finding lines.
- openai/gpt-6-luna: raised 4; lone 3 (1 accepted, 2 rejected).
- anthropic/claude-opus-5.5: raised 2; lone 1, rejected.
- anthropic/claude-sonnet-5.5: raised 1.
- z-ai/glm-5.3-flash: raised 1.

**Findings check**

| Status | Count |
|---|---|
| new | 4 (collector rate-limit wait; sparse memory read; failure classification; reviewer peak RSS) |
| recurring | 2 (Semble cause token; follower extractor rc) |
| reopened | 1 (early hand-off of the merge wait) |
| unverified | 0 |
| dropped: already fixed on this ref | 3 (Copilot check excluded from the merge gate; Semble contract-test/runtime split; reviewer `memory_limit` attribution, PR 11945) |
| dropped: previously decided | 10 (CI queue and re-sharding; poller `process_tracking` calls; prompt-cache layout; Semble bootstrap/index cache; poller `SEMBLE_AVAILABLE=false`; memory push contention; skipped-run fan-out; zombie-run reaper; Copilot reviewer (not owned, obsolete); promote-candidate unfreeze) |

Cross-referenced items in Cost, AI Memory Health, GH API, Pipeline Flow and Per-Repo carry the status of the finding they restate; each finding is counted once.

**Data gaps:**
- The run-logs folder `/home/runner/work/_temp/workflow-log-output` is absent, so no deep-dive step logs were available.
- Six repositories failed and coding-workflows is truncated (see Executive Summary).
- Pre-push gate rows lack `prepush_*` fields.
- The poller's `MERGE_TRAIN_RELEASE_SUMMARY` was truncated out of the run summaries.
- The `auto_merge_wait` blocked check name is excluded from the report by design.
- `analysis/recommendation-processing-report.md` was readable.

**Next collection steps:**
- Re-run the collection after the Reliability 1 change.
- Include the pre-push-dominated review and implement runs in the slow-run log selection.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 6 of 144 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 6 | 2 | 1 | 1 | 0 |
| `anthropic/claude-sonnet-5.5` | 6 | 1 | 0 | 0 | 0 |
| `openai/gpt-6-luna` | 5 | 4 | 3 | 2 | 1 |
| `z-ai/glm-5.3-flash` | 5 | 1 | 0 | 0 | 0 |
