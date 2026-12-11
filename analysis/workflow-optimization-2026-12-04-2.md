<!-- workflow-log-analysis: window_start=2026-12-04T00:41:21Z window_end=2026-12-04T16:28:12Z run=47375844993 -->
## Executive Summary

- **Window coverage.** 2,759 runs across 8 repos: 1,418 succeeded, 41 failed, 42 were cancelled and 1,258 were skipped or other. `insufficient_data` is false. **Data gaps:** `shubhodeep1/coding-workflows` is listed in `repositories_truncated` (page limit reached), so only part of its runs are here. No repository failed collection. The run-logs folder `/home/runner/work/_temp/workflow-log-output` was not mounted, so every claim below rests on `analysis_context.json` rows, `log_summary` text and the current code.
- **The review failure cluster has no visible root cause (high impact, medium confidence).** 32 of the 34 `review_autofix` failures cluster in two places:
  - 20 coding-workflows runs failed in step "Run reviewer models".
  - 12 runs (tele-funtoken 9, binance 1, coding-workflows 2) failed with the last finished step being the successful "Pre-review deterministic merge-topology gate". These logged zero model calls and used about 16.0 h of wall time in total.
  - The collector parses neither `REVIEWER_ATTEMPT_RESULT failure_class=` nor which step was still running, so this report cannot say why any of them failed. The recommended collector changes (R1, R2) add no API calls.
- **Spend on failed reviews (high confidence on the numbers).** The 11 failed "Run reviewer models" runs that carry telemetry used $23.20 of Claude spend, 41% of the window's $56.84, plus about 6.31M OpenRouter tokens. PR #10655 alone failed 4 times (47316201755, 47340482465, 47360109413, 47365700961).
- **Runner pool saturation is the main latency cost (high confidence).**
  - CI runner wait: p50 7,522 s, p95 8,642 s (7 runs). `review_autofix` runner wait: p50 550 s, p95 1,564 s (34 runs).
  - Successful `CI [pr:N] [delta]` runs, which skip the 32-leg shard job, still took 9,455–10,780 s.
  - Almost every `log_summary` reports "All GitHub-hosted runners … are busy".
  - Recommendations: S1, a measured trial of the existing `CI_SYSTEM_PYTHON_MAX_PARALLEL` knob (low confidence), and S2, folding two hourly consumer jobs into one.
- **Main CI is repeatedly red on the template-parity step (medium impact, low confidence on cause).** Main CI failed 3 times at `tests-hooks-and-orchestrator` / "Live .claude/ copies match their templates" (47283394630, 47300340789, 47348426955), between about 06:42 and 13:54 UTC. R3 adds a parseable drift line.
- **The promote freeze is opaque (low impact, medium confidence).** `PROMOTE_CANDIDATE_FOLLOW outcome=frozen` appeared in 47375070905 and 47376191102. The line has no freeze age or tag type, and a lightweight or unparsable tag never ages out (`scripts/promote_candidate_follow.sh` around line 225). O1 adds those fields.

## Speed Optimizations

**S1. Runner-queue wait dominates CI and review wall time (critical path)**
- **Evidence:**
  - `summary.runner_wait_by_family`: ci p50 7,522 s / p95 8,642 s; review_autofix p50 550 s / p95 1,564 s.
  - Delta CI runs that are pure queue: 47310637916 `CI [pr:10648] [delta]` at 10,780 s, 47302402778 at 10,309 s, 47289901839 at 10,222 s.
  - Review gate waits: 47370609937 waited about 4 min ("review gate … busy"); 47372960349 `pr-body-lint` was queued 8 m 47 s for a 1-step job.
- **Root cause (inference):** the account's concurrent-job pool is shared. The `tests-system-python` matrix still takes 16 slots per full run (`max-parallel: ${{ fromJSON(vars.CI_SYSTEM_PYTHON_MAX_PARALLEL || '16') }}`, `.github/workflows/ci.yml:3901`), plus about 20 other jobs. #10580 added this cap on 2026-12-03, and this window still shows 550 s median review waits.
- **Exact change:** no code change. Run a 48 h trial with repo variable `CI_SYSTEM_PYTHON_MAX_PARALLEL=12`. Compare the collector's `runner_wait_seconds_max` / `runner_wait_seconds_sum` (F1) for `review_autofix` and `orchestrate_poll` against this window, then keep or revert.
- **Estimated savings:** if review runner wait p50 drops by about 25%, roughly 2–3 min per review run. A full CI run gets about 1 extra shard wave (+5–10 min), which matters less because full CI runs are mostly queue.
- **Risk:** low, since it is a variable and reversible. Per-leg `timeout-minutes` is unaffected (comment at `ci.yml:3895-3897`).
- Finding check: new — no prior verdict on the cap's value; the related "runner-queue logging" (report line 1855) and re-sharding (line 2001) verdicts concern different changes.

**S2. Fold `security-hold-sweep` into `provider-outage-resume` in the consumer `ai-review.yml` (micro-optimization, runner-slot relief)**
- **Evidence:** hourly schedule jobs wait much longer for a runner than they work:
  - fbc_shutdown 47375572346: 56 s wait, about 5 s of work.
  - multi-user-ai-agent 47375542647: 3 m 35 s wait, about 4 s of work.
  - bitsafe.io 47375584237: about 3 min wait, 0.7 s of sweep.
  - mongo-explorer 47375284974: 9 s wait, under 1 s of work.
  - tele-funtoken 47375132791: 33 s wait.
- **Root cause:** `workflow-templates/ai-review.yml:94-136` runs two sequential jobs (`needs: provider-outage-resume`) with identical `permissions:` blocks. §26 allows merging sequential jobs.
- **Exact change:** append the sweep's checkout and run steps to `provider-outage-resume`. Gate them with `if: vars.SINGLE_ISSUE_SECURITY_PASS_ENABLED == 'true' && steps.provider_outage.outputs.paused != 'true'`. Keep the `provider-outage-resume` job id and its `outputs.paused`. Update `tests/test_review_security_hold_sweep.py`, `tests/test_review_autofix_provider_outage_contract.py` and `tests/test_update_workflows_guardrails.py`, which cite `security-hold-sweep`.
- **Estimated savings:** one runner job and one queue wait per consumer per hour, about 7 × 24 = 168 jobs per day across consumers, and 10 s to 3.5 min per tick.
- **Risk:** medium-low, because contract tests change. To roll back, restore the job.
- Finding check: new — no prior verdict for these jobs in the processing report.

## Cost Optimizations

**C1. Spend on review runs that fail in "Run reviewer models"**
- **Evidence:**
  - 11 telemetry-bearing failures cost $23.20 (41% of $56.84) and about 6.31M OR tokens (11.8% of 53.6M). The largest are 47336988196 ($3.93), 47365700961 ($3.00), 47369197899 ($2.83) and 47367379915 ($2.28).
  - PR #10655 failed 4 times in about 5 h.
- **Root cause:** unknown, because `REVIEWER_ATTEMPT_RESULT … failure_class=` (`scripts/review_run_reviewers.sh:4330`) is not parsed by the collector. The `identical_failure_cap` (`scripts/review_autofix_step_fingerprint_cap_block.sh:200`) is per head SHA, so whether the four #10655 heads differed cannot be checked.
- **Exact change:** see R2, which is the shared fix. Once the classes are visible, a deterministic class (for example `provider_request_invalid`) can be routed by the existing non-retryable path.
- **Estimated savings:** up to about $5–10 per day if half the repeats are deterministic (inference).
- **Quality risk:** none, since the change is collector-only.
- Finding check: reopened — see R2.

**Semble and Serena assessment (no change recommended).**
- **Semble** is behaving well:
  - 20 `SEMBLE_QUERY` calls returned 296,659 bytes (about 14.8 KB each) and 126 sources (6.3 per query). `static_dup_bytes` and `echo_lines_dropped` were both 0, so there is no evidence of noisy duplicated context.
  - 20 bootstraps took 1,288,277 ms in total (64.4 s each). None failed, none went unused, and there were 0 runtime fallbacks.
  - Restoring a cached index was rejected on §6 grounds (report line 2326), so the 64 s bootstrap is not re-raised.
- **Serena** is disabled (`SERENA_ENABLED=false`) and logged 0 calls.

## Reliability Improvements

**R1. Record which step was still running when a job failed after a successful last step (no new API calls)**
- **Evidence:**
  - 12 failures show `terminal_step: "Pre-review deterministic merge-topology gate"` with `terminal_step_conclusion: success`: tele-funtoken 47275066924, 47311009731, 47306010901, 47298124740, 47282780659, 47325136738, 47277315369, 47355610748, 47274978247; binance-blessings 47305464713; coding-workflows 47286688371, 47300958907.
  - They total 57,665 s, and every telemetry-bearing one shows `claude_calls=0`, `or_calls=0`.
- **Root cause (inference):** `_terminal_step_of_job` (`scripts/collect_workflow_logs.py:1291`) skips steps with a null conclusion. The next real step, "Run reviewer models" (`review_autofix.yml:3376`), probably started and never finished (runner loss or kill). A job timeout would normally mark the step `cancelled`.
- **Exact change:** in `extract_failure_point`, when the terminal step's conclusion is `success` and the job concluded `failure`, add the first later step whose `status != "completed"` or whose conclusion is null:
  ```python
  # failure_point["unfinished_step"] = name of first step after the terminal step
  # with status != "completed" or conclusion null; plus
  # failure_point["job_gap_secs"] = job.completed_at - terminal_step.completed_at
  ```
  The data comes from the jobs payload already fetched.
- **Expected impact:** these 12 failures (35% of review_autofix failures) can then be attributed instead of looking like a gate failure.
- **Fail-open:** missing fields give `None`.
- Finding check: new — extends the applied 12-02-2 Reliability 3 `terminal_step` (report line 2331), which only covers finished steps; no verdict exists for in-flight-step attribution.

**R2. Parse `REVIEWER_ATTEMPT_RESULT` and `AUTOFIX_FAILURE_REASON` into run rows**
- **Evidence:** 20 coding-workflows failures at "Run reviewer models" (for example 47340482465, 47336988196, 47350429184, 47369197899, 47367379915) give no failure class in the context. A grep shows the collector parses `GH_PAT_BUDGET` but not these lines.
- **Root cause:** the emission exists (#8097, report line 1560), but the collector does not read it.
- **Exact change:** add a line regex for `REVIEWER_ATTEMPT_RESULT pass= slot= attempt= model= exit_code= … failure_class=` to `scripts/collect_workflow_logs.py`. Store `reviewer_attempts: {failure_class: count, model: {failure_class: count}}` on the run row. Validate the fields as `[a-z_]+` / model slugs, since this is untrusted log text, and strip them for untrusted-origin rows as `ai_memory` is (`collect_workflow_logs.py:1144`).
- **Expected impact:** every review failure can be classified. This makes C1's routing possible and could cut repeat failures on deterministic classes.
- **Fail-open:** if the line is missing, the field is omitted.
- Finding check: reopened — "collector-side work" was rejected as measurement-only with no failure behind it (report line 1573). This window has 20 unexplained failures costing $23.20, which answers that reason.

**R3. Main CI fails on template-parity drift**
- **Evidence:** CI runs 47283394630, 47300340789 and 47348426955 (push "CI", main) failed at `tests-hooks-and-orchestrator` / "Live .claude/ copies match their templates". Each failure arrived 10,051 s, 13,382 s and 4,911 s after the run was created.
- **Root cause category:** by design, push CI stays strict (`ci.yml:1015-1018`) while `sync-claude-live-copies.yml` opens a sync PR. Main is red until that PR merges. Which paths drifted is not visible without logs.
- **Exact change:** in `tests/test_claude_template_live_parity.py::test_live_copies_match_their_templates`, before the assert, print one parseable line: `CLAUDE_PARITY_DRIFT mode=<push|pr> pending=<n> drift=<comma-separated paths>`. The heal intake and the collector can then link it to the open sync PR or a `held` alert.
- **Expected impact:** faster triage of red main CI. No behaviour change.
- **Rollback:** delete the print.
- Finding check: new — no prior verdict on live-parity drift in the processing report.

**BREAK_GLASS / CONTEXT_BUDGET_WARN / MCP fallbacks:**
- `break_glass_count=0` and `context_budget_warn_count=0` in every run.
- `SEMBLE_FALLBACK`: 40, all `contract_test` (4 per CI run across 10 CI runs, in tests). 0 runtime fallbacks, so this is healthy fail-open and not a masked broken rollout.
- `SERENA_PROBE`: 0 ok, 0 failed, 0 skipped.

## AI Memory Health

No `AI_MEMORY_TELEMETRY:` lines and no `ai_memory` row summaries appear in this window. The collector adds `ai_memory` only when it parses lines (`collect_workflow_logs.py:1447-1449`), so `retrieve` hit rate, `estimated_tokens` against budget, `keyword_method` mix, `fail_open` and `enabled:false` counts cannot be computed. The likely causes are heavy log truncation (for example 47369254994 dropped 963,385 chars and 47372960874 about 1.9M) and the missing run-logs folder. The next collection should include the mounted `errors/` and `recent/` logs for `implement`, `plan` and `review_autofix`, then grep for `AI_MEMORY_TELEMETRY`. No new counters are recommended, because memory-health counters were previously rejected as measurement-only (report line 1573).

## GH API Call Audit

- **review_autofix `codex-agent`** (`GH_PAT_BUDGET phase=end`):

  | Run | calls_in_job | used_in_job | remaining |
  |---|---|---|---|
  | 47373158016 | 32 | 177 | 4,764 |
  | 47372960874 | 36 | 631 | 4,313 |
  | 47370609937 | 29 | — | 4,561 |
  | 47369492213 | 33 | 789 | 2,776 |

  The lowest remaining budget seen is 2,776 (55% of the hourly budget used). No 429 or secondary rate limit was seen.
- **`GH_PR_READ_CACHE`:** 6 hits / 20 lookups (30%) across 4 runs. Misses of 3–4 per job are probably distinct reads, so there is no batching gap to recommend (inference).
- **Review Autofix Sweep 47371109510:** 48 calls (pat 41, github_token 7), hot spots `__run_6:18`, `__run_3:16`. 17 PRs were evaluated, all `skip`. This is about 2.8 calls per PR and in line with the §14 sweep snapshot design. No change.
- **cancel_on_pr_close (consumers):**
  - bitsafe.io 47376141626, tele-funtoken 47376019951 and fbc_shutdown 47375951463 each made 5 futile `gh api graphql` attempts ("Field must have selections … repository"), about 13–31 s of backoff per run.
  - Not recommended. The cause is fixed on this ref: the empty-batch guard at `cancel_on_pr_close.yml:254-274` and permanent GraphQL errors in `_is_gh_permanent_failure` (11-28-2 R2 and G1).
  - Consumers run `@stable` (SHA `e6384379`, which predates the fix), and the `changelog.d/wfopt-2026-11-28-2-*` fragments are still unreleased. This will clear on the next stable promotion. To confirm, look for `gh command failed after 5 attempts` disappearing from consumer `AI Cancel on PR Close` runs.
- **Skipped-run volume:** `workflow_failure_heal` had 202 runs and 0 successes; `check_failure_triage` 266 with 266 other; `integration_pr_readiness` 49 with 49 other. These are `issues`/`pull_request: labeled` triggers that cannot filter on label name at the trigger (`internal-workflow-failure-heal.yml:3-21`). No safe trigger-level fix exists, so no change.

## Prompt Cache & Memory System

- **`cache_hit_rate`** is null overall because coverage is mixed. `cache_hit_rate_usage_available` is 0.809, with coverage 0.974 (74 of 76 OR calls carry usage).
- **OR tokens:** prompt 7,273,638; cache read 42,915,556; cache write 2,858,779; total 53,599,509.
- **Claude:** cache read 43,319,817 against write 6,523,995, an 86.9% read share.
- **Zero-hit runs:** 47336988196 and 47324881466 had an OR hit rate of 0.0 with `or_calls=1` and 117–153k uncached prompt tokens. A single-call run has no earlier prefix to hit, so this is expected, not fragmentation.
- There is no `CONTEXT_BUDGET_WARN` pressure (0 lines; `CONTEXT_BUDGET_WARN_RATIO=0.7` is configured per 47370894364).
- No change recommended. Prompt reordering for cache gains was previously rejected as medium quality risk (report line 1926).

## Orchestrator Health

- **Pollers:**
  - `orchestrate_poll`: 483 runs, 0 failures, 31 cancelled. The cancellations are concurrency replacement; cancellation diagnostics were previously rejected (report line 1286).
  - Consumer pollers ran 131–567 s, with 21–142 s of that spent waiting for runners (for example mongo-explorer 47375293087 waited 142 s).
  - `SEMBLE_AVAILABLE=false` under lazy mode is expected (report line 2210).
- **Clarify → plan:**
  - Issue #10664 was auto-answered, and plan 47369254994 succeeded ($2.88, 41,318 output tokens).
  - Its wrappers created 4 skipped run sets in 10 min (15:50–16:00), which is normal label/comment fan-out.
  - Unblock judge 47370608145 closed #10446 with `op=nothing_to_implement`.
  - Auto-heal reconcile 47375329020 has 3 children `in_progress` (5825, 5937, 5824).
- **O1. Promote-cycle freeze has no age (diagnostic addition).**
  - Evidence: 47375070905 and 47376191102 logged `PROMOTE_CANDIDATE_FOLLOW outcome=frozen protected=true`.
  - Root cause: the `frozen` branch (`scripts/promote_candidate_follow.sh:224-227`) also catches a lightweight or unparsable tag, which never reaches the 172,800 s auto-delete. The emitted line does not tell a healthy in-flight cycle from a stuck one.
  - Exact change: on `ACTION=frozen`, pass `tag_type=${TAG_TYPE:-unknown} frozen_at=${FROZEN_AT:-none} age_secs=<NOW-FROZEN_AT or none>` to `follow_emit`. These are values already computed, with no new API calls.
  - Impact: a stuck freeze, which holds `promote-candidate` (and so the internal wrappers) on a stale SHA, becomes visible on the hourly tick.
  - Observable indicator: `age_secs` approaching `PROMOTE_CYCLE_FREEZE_MAX_SECS`, or `frozen_at=none`.
  - Finding check: new — no prior verdict on `promote_candidate_follow` in the processing report.

## Pipeline Flow Bottlenecks

Bottlenecks in order of end-to-end impact:

1. **Queueing (dominant).** CI runner wait p50 is 7,522 s. Review gate jobs wait 41 s–4 min (47369492213, 47370609937). `pr-body-lint` waited 7.5–8.8 min (47370871416, 47372960349). Fix: S1, then S2.
2. **Review compute plus failure retries.** review_autofix p50 is 716 s and p95 5,156 s, with a 10.1% failure rate (34/335). 20 failures at reviewers and 12 with an unfinished step after the gate cause re-dispatch loops (PR #10655 ×4). Fix: R2 and R1 for attribution, then route deterministic classes.
3. **Merge and promotion.** Main CI went red 3 times on parity drift (R3). The stable lag holds fixes back from consumers (the cancel_on_pr_close example) while the freeze is opaque (O1).
4. **Clarify, plan and implement compute are small.** Plan p50 is 2 s (mostly skips), with successful runs around 630 s. Implement had 11 successes, and the slow ones took 3,096–5,568 s (47331489543, 47305109745). No change in this window.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows (truncated)
- **Runs:** 999 runs, 28 failures (2.8%), 25 cancelled, p50 10 s, p95 4,174 s.
- **Top failure modes:** "Run reviewer models" ×20; main CI parity ×3; `tests-system-python` shards (47300489703 shard 5, 47302939503 shard 23); "Fetch base commits" (47344254082).
- **Highest cost:** review_autofix at $52.98 of $56.84 Claude spend.
- **Top actions:**
  1. R2: parse reviewer attempt classes.
     Finding check: reopened — report line 1573 rejection answered by 20 unexplained failures and $23.20 of spend.
  2. R3: parity drift line.
     Finding check: new — no prior verdict on live-parity drift.
  3. S1: `CI_SYSTEM_PYTHON_MAX_PARALLEL` trial.
     Finding check: new — no prior verdict on the cap value.

### shubhodeep1/tele-funtoken-msg-scoring
- **Runs:** 970 runs, 12 failures, 14 cancelled, p95 1,482 s.
- **Top failure mode:** 9 review runs whose last finished step is the merge-topology gate (for example 47275066924 at 7,486 s). Also 47262993826 (reviewers cancelled), 47245056486 ("Checkout PR head branch"), 47288441073 (`build-test` / "Install dependencies").
- **Top actions:**
  1. R1: unfinished-step attribution.
     Finding check: new — extends the applied `terminal_step` (report line 2331) to in-flight steps.
  2. S2: fold the hourly sweep job.
     Finding check: new — no prior verdict.
  3. O1: freeze age.
     Finding check: new — no prior verdict.

### shubhodeep1/binance-blessings
- **Runs:** 234 runs, 1 failure (47305464713, the same gate pattern), p95 1,470 s.
- **Action:** R1.
  Finding check: new — see R1.

### shubhodeep1/bitsafe.io
- **Runs:** 96 runs, 0 failures. Runner waits of up to 3 min on hourly jobs (47375584237).
- **Action:** S2.
  Finding check: new — see S2.

### shubhodeep1/fbc_shutdown
- **Runs:** 101 runs, 0 failures. 56 s queue for 5 s of work (47375572346).
- **Action:** S2.
  Finding check: new — see S2.

### shubhodeep1/fun-token-multi-chain
- **Runs:** 168 runs, 0 failures. Poller 47374880744 ran 279 s.
- **Action:** S2.
  Finding check: new — see S2.

### shubhodeep1/mongo-explorer
- **Runs:** 97 runs, 0 failures. Poller queue of 142 s (47375293087).
- **Action:** S2.
  Finding check: new — see S2.

### shubhodeep1/multi-user-ai-agent
- **Runs:** 94 runs, 0 failures. 3 m 35 s queue for 4 s of work (47375542647).
- **Action:** S2.
  Finding check: new — see S2.

## Metrics Appendix

**Runs and outcomes by repository**

| Repo | Runs | Success | Fail | Cancelled | Fail rate | p50 s | p95 s |
|---|---|---|---|---|---|---|---|
| coding-workflows | 999 | 414 | 28 | 25 | 2.8% | 10 | 4,174 |
| tele-funtoken-msg-scoring | 970 | 359 | 12 | 14 | 1.2% | 8 | 1,482 |
| binance-blessings | 234 | 154 | 1 | 2 | 0.4% | 259 | 1,470 |
| fun-token-multi-chain | 168 | 112 | 0 | 0 | 0% | 106 | 958 |
| fbc_shutdown | 101 | 96 | 0 | 1 | 0% | 151 | 1,103 |
| mongo-explorer | 97 | 93 | 0 | 0 | 0% | 164 | 1,015 |
| bitsafe.io | 96 | 96 | 0 | 0 | 0% | 248 | 1,126 |
| multi-user-ai-agent | 94 | 94 | 0 | 0 | 0% | 260 | 1,058 |
| **All** | 2,759 | 1,418 | 41 | 42 | 1.5% | 59 | 1,936 |

**Key workflow families**

| Family | Runs | Fail | Fail rate | p50 s | p95 s | Runner wait p50 / p95 s |
|---|---|---|---|---|---|---|
| review_autofix | 335 | 34 | 10.1% | 716 | 5,156 | 550 / 1,564 (34 runs) |
| ci | 83 | 6 | 7.2% | 664 | 11,130 | 7,522 / 8,642 (7 runs) |
| orchestrate_poll | 483 | 0 | 0% | 374 | 1,389 | 0 / 0 (31 runs, all cancelled before start, so biased) |
| cancel_on_pr_close | 151 | 0 | 0% | 145 | 1,132 | 160 / 233 |

**Telemetry**

| Metric | Value |
|---|---|
| `cache_hit_rate` | null (mixed coverage) |
| `cache_hit_rate_usage_available` / coverage | 0.809 / 0.974 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` | 161,000 / 13,118,300 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| OR prompt / completion / cache read / cache write / total | 7,273,638 / 551,536 / 42,915,556 / 2,858,779 / 53,599,509 |
| OR calls (usage available / unavailable) | 76 (74 / 2) |
| Claude calls / output / cache read / cache write / cost | 48 / 316,633 / 43,319,817 / 6,523,995 / $56.84 |
| Claude cost on failed "Run reviewer models" runs | $23.20 (11 runs) |
| Codex tokens | 0 |

**GH API**

| Source | Value |
|---|---|
| `GH_PAT_BUDGET` codex-agent calls_in_job | 29–36 (4 runs); lowest remaining 2,776 |
| Sweep 47371109510 | 48 calls (pat 41 / github_token 7); top `__run_6:18`, `__run_3:16` |
| `GH_PR_READ_CACHE` | 6 hits / 14 misses (30%) |
| cancel_on_pr_close futile GraphQL retries | 15 calls across 3 consumer runs (fixed on ref, awaiting `@stable`) |
| 429 / secondary rate limit | 0 seen |

**Semble / Serena / MCP**

| Metric | Value |
|---|---|
| Semble query calls / bytes / sources | 20 / 296,659 (about 14.8 KB per query) / 126 |
| Semble bootstraps / failed / unused / total ms | 20 / 0 / 0 / 1,288,277 (64.4 s avg) |
| Semble fallbacks (contract_test / runtime) | 40 (40 / 0) |
| Semble static_dup_bytes / echo_lines_dropped | 0 / 0 |
| Serena query / fallback / response bytes | 0 / 0 / 0 |

| MCP target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| serena | 0 | 0 | 0 |

No other MCP servers were observed.

**Findings check**

| Status | Count |
|---|---|
| new | 5 (S1, S2, R1, R3, O1) |
| recurring | 0 |
| reopened | 1 (R2 / C1) |
| unverified | 0 |
| dropped: already fixed on this ref | 1 (cancel_on_pr_close empty GraphQL batch, 11-28-2 R2/G1) |
| dropped: previously decided | 4 (poller Semble availability, line 2210; runner-queue logging, line 1855; cancelled-poll diagnostics, line 1286; poller support-stage/startup annotations and AI-memory counters, line 1573) |

**Data gaps**
- The run-logs folder (`/home/runner/work/_temp/workflow-log-output`) was not mounted, so `summary.json`, `errors/`, `slow/` and `recent/` were not read. All step-level root causes are inferred.
- `coding-workflows` was truncated (page limit).
- Most `log_summary` texts note heavy truncation (up to about 1.9M chars), so token usage, `AI_MEMORY_TELEMETRY` and per-step GH API counts are incomplete.
- `orchestrate_poll` runner-wait stats come only from cancelled runs.
- `analysis/recommendation-processing-report.md` was readable and used.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 1 of 335 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-sonnet-5.5` | 1 | 2 | 1 | 1 | 0 |
| `minimax/minimax-m3` | 1 | 1 | 0 | 0 | 0 |
| `openai/gpt-6-luna` | 1 | 1 | 0 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 1 | 1 | 0 | 0 | 0 |
