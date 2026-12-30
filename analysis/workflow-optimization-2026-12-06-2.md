<!-- workflow-log-analysis: window_start=2026-12-06T09:23:29Z window_end=2026-12-06T13:12:21Z run=47653333493 -->
# Workflow optimization report: 8 repositories, 773 runs (2026-12-06, 09:23–13:12 UTC)

## Executive Summary
- **Waiting for runners, not running steps, is the main source of latency.** Most of the long runs are runs waiting for a free runner on the shared account.
  - Every sampled log summary says "All GitHub-hosted runners … are busy". Waits seen:
    - 7m24s for about 5s of work in Alert Self-Fix 47651662864.
    - About 8 min for the internal poller 47651424291.
    - 4m16s for PR checks 47652882948.
  - CI jobs time out after 15–30 min (`.github/workflows/ci.yml`), yet `CI` 47639015007 ran 8,681s.
  - Collector runner wait for `review_autofix` is p50 225s / p95 859s, and for `ci` p50 688s / p95 4,625s.
  - The safe levers are small: stagger the poller crons (S1) and fix the runner-wait measurement (P1). Impact medium. Confidence high that queueing dominates, low on how much S1 recovers.
- **7 of the 10 failures cannot be classified from this telemetry.** They failed in the review step `Run reviewer models` (six in coding-workflows, one in tele-funtoken-msg-scoring).
  - The collector already works out `root_failure_class`, `symptom_step`, `ai_memory` and the runner-wait fields.
  - `scripts/analyze_workflow_logs.py::_normalized_run_view` (lines 228-264) drops them, so the analysis never sees them (R1).
  - Impact: makes about 70% of failures diagnosable at no API cost. Confidence high.
- **Failed review runs cost $29.42 of Claude spend (17.2% of $171.36) plus 33.47M OpenRouter tokens.**
  - The largest is 47646467164: $10.69 and 25.08M OpenRouter tokens, then it failed at `Push all pending commits`.
  - Fixing this depends on classifying the failures first (R1). Confidence high on the spend figures.
- **Semble's lazy bootstrap costs about 70.6s per review run** (19 bootstraps, 1,340,868 ms). That is about 11% of the `review_autofix` p50 of 632s.
  - Semble adds little context: 15.2 KB per query, 0 duplicate bytes.
  - An opt-in background pre-build (S2) could save up to about 70s per review run. Confidence medium.
- **tele-funtoken-msg-scoring pays about 1.86× more per Claude call** than coding-workflows ($2.92 vs $1.57).
  - Its Claude cache-write share is twice as high: 23.3% vs 11.4% of cache reads.
  - Run 47646282543 wrote 2,415,550 cache tokens and read only 945,128 ($19.77).
  - Per-stage Claude attribution (C2) would show where the writes come from. Confidence medium.
- **Data gaps:**
  - The full run-log directory `/home/runner/work/_temp/workflow-log-output` was not mounted. Every claim below rests on `analysis_context.json` and the `log_summary` fields.
  - Coverage lists no failed or truncated repositories. `insufficient_data` is false.

## Speed Optimizations
Ranked by expected latency reduction.

**S1 — Stagger the poller crons so seven poller jobs stop competing for runners at the same moments (critical path: queue wait)**
- **Evidence:**
  - `workflow-templates/ai-orchestrate-poll.yml` (consumer pollers) and `.github/workflows/internal-orchestrate-poll.yml` both use `cron: '*/15 * * * *'`.
  - Consumer poller runs were created in two bursts:
    - 12:46:04–12:47:41: 47651113640, 47651142575, 47651178212, 47651180238, 47651193924, 47651260957.
    - 13:01:46–13:03:54: 47652565805, 47652586192, 47652587295, 47652705125, 47652765215, 47652770658.
  - Each logged queue waits of 10–199s.
  - The internal poller 47651424291 (created 12:49:27) then waited about 8 min.
  - Review and CI jobs queued in the same window: 47651440453 waited 47s, and `CI quick` 47652898916 waited 2m19s.
- **Root cause (inference):** every poller is scheduled on the same 15-minute cron, so they fire in bursts on top of review and CI traffic on an account that is already saturated (§26).
- **Exact change:**
  - Internal poller: `cron: '7-59/15 * * * *'`.
  - Consumer template: `cron: '2-59/15 * * * *'`.
  - The concurrency groups stay as they are (`cancel-in-progress: false`, correct for pollers that write state).
  - This only spreads the peaks; it does not reduce total runner demand.
- **Estimated saving:** 1–3 min less queue wait for jobs that would otherwise land in a poller burst. Low confidence until P1 makes the waits measurable.
- **Risk:** low. Pollers still run 4 times an hour; consumers pick the change up on their next template sync.

Finding check: new — no prior verdict on cron staggering (the only "jitter" mention, report line 498, is about AI-memory push retries). Evidence: the burst run IDs above; both files still use `*/15`.

**S2 — Build the Semble index in the background during review setup (critical path)**
- **Evidence:**
  - `review_autofix`: 19 Semble bootstraps, 1,340,868 ms in total (about 70,572 ms each), 0 failed, 0 unused.
  - Examples: 47639038562 (75,186 ms), 47638162876 (99,620 ms), 47633342316 (93,822 ms).
  - 47651440453 had 2 bootstraps (121,858 ms) in one run.
  - The review workflow defaults to `SEMBLE_BOOTSTRAP_MODE: lazy` (`review_autofix.yml:314`). The non-lazy steps (`Install semble` and `Build semble index`, lines 2680-2749) run synchronously as well.
- **Root cause:** the lazy bootstrap in `scripts/semble_helpers.sh::semble_ensure_ready()` (line 221) builds the index inline when the first query arrives. Inference: that puts it serially on the path to the first prompt.
- **Exact change:**
  - Add an opt-in `SEMBLE_BOOTSTRAP_MODE=background`. The default stays `lazy`, so nothing changes unless the variable is set (§8).
  - In that mode a step right after checkout starts `build_semble_wrapper.sh` with `&` and writes a pid/state file.
  - `semble_ensure_ready()` waits on that state, bounded by the existing timeout. On failure it keeps the current fail-open path (`SEMBLE_FALLBACK`).
  - No caching across runs; the pickle-cache idea was rejected under §6.
- **Estimated saving:** up to about 70s per review run, minus whatever setup no longer overlaps.
- **Risk:** medium. CPU contention with concurrent setup steps, and the background process must be reaped on every exit path.

Finding check: new — prior Semble verdicts cover different ideas: query parallelism was rejected for 3-4s savings (report line 1310), and the index cache was rejected for unsafe deserialization (lines 2297 and 2327). Pre-building inside the same job is undecided; current code still bootstraps lazily inline.

## Cost Optimizations
Ranked by expected savings.

**C1 — Stop spending on review runs that end in failure (depends on R1)**
- **Evidence:** 8 failed `review_autofix` runs cost $29.42 of Claude spend and 33,469,383 OpenRouter tokens:

  | Run | Claude cost | OpenRouter tokens | Failed step |
  |---|---|---|---|
  | 47646467164 | $10.69 | 25,075,347 | `Push all pending commits` |
  | 47647000257 | $4.13 | 2,691,735 | `Run reviewer models` |
  | 47649884064 | $3.55 | 995,595 | `Run reviewer models` |
  | 47650298623 | $3.33 | 151,051 | `Run reviewer models` |
  | 47639038562 | $2.73 | 292,177 | `Run reviewer models` |
  | 47641119962 | $2.18 | 1,278,539 | `Run reviewer models` |
  | 47643043371 | $1.83 | 2,751,118 | `Run reviewer models` |
  | 47633452646 | $0.98 | 233,821 | `Run reviewer models` |

  - PR 10733 failed `Run reviewer models` twice (47647000257 at 12:02, 47649884064 at 12:32), and the sweep 47652459794 dispatched it again at 13:00.
  - The sweep's existing `review_round_cap` and `review_round_infra_backoff` skips already bound how often this can repeat.
- **Root cause:** unknown. Neither the failure class nor the reviewer `failure_class` reaches the analysis (see R1).
- **Exact change:** land R1, then classify the 7 reviewer failures by `REVIEWER_ATTEMPT_RESULT ... failure_class=` before choosing any cost fix. No hot-path change this week.
- **Estimated saving:** up to about $29 and about 33M tokens per comparable window, if the dominant failure class can be prevented.
- **Quality risk:** none from the telemetry change itself.

Finding check: recurring — the root-cause classification was applied earlier (report line 1375: `root_failure_class`, PR #7725; line 1561: `REVIEWER_ATTEMPT_RESULT`, #8097). This window still shows 0 of 10 failing rows with a class, because `_normalized_run_view` drops the field.

**C2 — Attribute Claude usage per stage to find the cache-write hotspot in tele-funtoken-msg-scoring**
- **Evidence:**

  | Repository | Claude cost | Claude calls | Cost per call | Cache writes | Cache reads | Write/read |
  |---|---|---|---|---|---|---|
  | tele-funtoken-msg-scoring | $61.34 | 21 | $2.92 | 6,712,678 | 28,748,175 | 23.3% |
  | coding-workflows | $110.02 | 70 | $1.57 | 9,889,964 | 86,656,508 | 11.4% |

  - Run 47646282543 (`AI Review`) made 8 Claude calls with about 302K cache-write tokens per call, against 945,128 reads in total ($19.77).
  - Run 47649869219 cost $26.77.
  - `scripts/cost_audit.py` buckets Claude usage only by model (`claude_models`, around line 869). It has an `or_phases` split for OpenRouter but nothing equivalent for Claude.
- **Root cause (inference):** either cache prefixes expire between review stages, or the prompt prefix differs per stage. The current telemetry cannot tell these apart.
- **Exact change:**
  - Echo `CLAUDE_CALL stage=<reviewer|editor|judge|…> model=<m>` immediately before each Claude CLI call in the review path.
  - In `cost_audit.py`, attribute the next `"type":"result"` usage to that stage in a new `claude_stages` map, built like `or_phases`.
  - This is additive and fails open; prompt bytes are unchanged.
- **Estimated saving:** if the excess write share is fixable, bringing tele-funtoken down to the coding-workflows ratio would remove about 3.4M written tokens per window. The dollar amount depends on the model.
- **Quality risk:** none.

Finding check: reopened — prompt-cache logging was rejected as measurement-only with no defect (report lines 2285 and 2337). This window shows a defect signal: a 2× cache-write share and a run whose writes exceeded its reads ($19.77).

**Semble and Serena assessment (no recommendation):**
- Semble adds 288,261 bytes over 19 queries, about 15.2 KB each with 6.1 sources. That is under 0.1% of the 10.84M OpenRouter prompt tokens.
- `semble_static_dup_bytes_total` = 0 and `semble_echo_lines_dropped` = 0, so it is not adding noisy context. Its cost is latency (S2), not tokens.
- Serena is disabled (`SERENA_ENABLED: false` in the 47651440453 summary); all Serena counters are 0.

## Reliability Improvements
Ranked by expected reduction in failures and reruns.

**R1 — Pass the collector's triage fields through to the analysis view**
- **Evidence:**
  - Failures by step:
    - 7 of 10 at `Run reviewer models`: 47639038562, 47641119962, 47647000257, 47643043371, 47649884064, 47650298623 (coding-workflows) and 47633452646 (tele-funtoken-msg-scoring).
    - 1 at `Push all pending commits` (47646467164).
    - 1 at `Checkout repository` in CI `static-checks` (47643776294, 1,043s).
    - 1 with no failing step (47641852011).
  - None of these rows carries `root_failure_class` or `symptom_step`, and no run row anywhere has `ai_memory`.
  - `_normalized_run_view` copies only `failure_point`, `log_summary`, `cost_telemetry`, `reviewer_findings`, the three `RUN_DIAGNOSTIC_STATUS_FIELDS` and `duration_known`.
  - The collector does set:
    - `root_failure_class` (`collect_workflow_logs.py:2124-2135`)
    - `ai_memory` (2425-2435)
    - `resolver_terminal` (2263-2273)
    - `runner_wait_seconds_max` / `runner_wait_seconds_sum` (1020-1050)
- **Root cause category:** observability loss inside the analysis pipeline.
- **Exact change:** additive edit in `scripts/analyze_workflow_logs.py`. The new constant name was checked and is not already used.
  ```python
  RUN_TRIAGE_PASSTHROUGH_FIELDS = ("root_failure_class", "symptom_step", "runner_wait_seconds_max", "runner_wait_seconds_sum")
  # in _normalized_run_view, after the diagnostic-status loop:
  for field_name in RUN_TRIAGE_PASSTHROUGH_FIELDS:
  	field_value = run.get(field_name)
  	if field_value is not None:
  		view[field_name] = field_value
  ai_memory = run.get("ai_memory")
  if isinstance(ai_memory, dict) and ai_memory:
  	view["ai_memory"] = dict(ai_memory)
  resolver_terminal = run.get("resolver_terminal")
  if isinstance(resolver_terminal, list) and resolver_terminal:
  	view["resolver_terminal"] = [dict(e) for e in resolver_terminal[:REVIEWER_FINDINGS_MAX_PER_RUN] if isinstance(e, dict)]
  ```
- **Expected impact:** about 70% of this window's failures become classifiable without the full-log directory. The AI-memory and runner-wait sections stop being blind.
- **Rollback / fail-open:** keys are only added when present, so existing readers are unaffected.

Finding check: recurring — earlier entries applied these fields in the collector: report line 1375 (`root_failure_class`), line 2308 (M1 `runs[].ai_memory`), line 2312 (F1 runner wait) and line 2302 (R1 `resolver_terminal`). Line 2132 (Reliability 4) is the analysis-view precedent. This window still shows none of these fields in the analysis context.

**R2 — Name the step that was running when a job failed with no failing step**
- **Evidence:**
  - 47641852011 (tele-funtoken-msg-scoring, `AI Review`) ran 3,881s and ended as `failure`.
  - Its failure point has `step_name: null` and `terminal_step: "Pre-review deterministic merge-topology gate"` with conclusion `success`. Model usage was zero.
  - `_terminal_step_of_job` (`collect_workflow_logs.py:1291-1320`) falls back to the last step that ran, so it names a successful step.
- **Root cause (inference):** a job-level stop with no step conclusion, such as a lost runner (see the #10660 note at `review_run_reviewers.sh:149-152`) or a timeout. The step that was actually running is not recorded.
- **Exact change:**
  - Add `_first_unfinished_step_of_job(job)`. It returns the first step after the last completed one whose `status != "completed"` or whose `conclusion` is empty.
  - Emit it as an additive `unfinished_step` in the job-level branch of `extract_failure_point` (lines 1339-1348).
  - It uses the jobs payload the collector already fetched, so no new API call.
- **Expected impact:** points directly at the dying step for job-level failures (1 of 10 this window, and it was the longest failure).
- **Fail-open:** the field is omitted when no step matches.

Finding check: recurring — terminal-step attribution was applied (report line 2332, Reliability 3, PR 10563). This window still shows a misleading `success` terminal step for 47641852011.

**Fallback, break-glass and context-budget signals (no recommendation):**
- `SEMBLE_FALLBACK`: 18 in total.
  - 16 are contract-test events in CI runs 47639015007, 47639582042, 47635711542 and 47639057440, 4 each. These are healthy test noise, already separated on this ref.
  - 2 are runtime fallbacks in implement run 47640566391. That is rare fail-open behaviour, not a broken rollout.
- `BREAK_GLASS` and `CONTEXT_BUDGET_WARN`: 0 everywhere, so no rubric or prompt-size pressure was seen.
- Serena probes: 0 OK, 0 failed, 0 skipped.

## AI Memory Health
- No `AI_MEMORY_TELEMETRY` line was visible:
  - Every log summary that mentions it says it was absent (for example 47651440453, 47652661121, 47650832437).
  - No run row in this context has an `ai_memory` block.
  - The full-log directory, where the lines would appear, was not mounted.
- Retrieve hit rate, average `estimated_tokens` against budget, `keyword_method` mix, zero-record retrieves, `fail_open`/`enabled:false` entries and push retries cannot be computed for this window.
- `memory_maintenance` ran once (47637875468, success, 669s).

**AM1 — Pass `runs[].ai_memory` through to the analysis view** (the same change as R1, then confirm emission from the next window's rows).

Finding check: recurring — AI-memory run-row telemetry was applied (report line 2308, M1; line 2334, already-implemented). This window still shows zero `ai_memory` data at the analysis layer because `_normalized_run_view` drops it.

## GH API Call Audit
Observations from log summaries; no 429, secondary rate-limit or retry events were visible.

| Run | Workflow / job | Calls | Paginated | By token | Remaining | Hotspot |
|---|---|---|---|---|---|---|
| 47652459794 | review-autofix sweep / `sweep` | 36 | 12 | pat 31, github_token 5 | 3,005 | `__run_3`: 15 |
| 47651478043 | heal intake / `intake` | 24 | 3 | pat 24 | 3,367 | `intake_run`: 19 |
| 47651440453 | review / `codex-agent` | 30 | 15 | pat 30 | 2,723 | `GH_PR_READ_CACHE hits=2 misses=3` |
| 47652536119 | workflow integrity | 1 POST status | — | — | — | — |

- In 47651440453, `used_in_job=675` against `calls_in_job=30` (inference): about 645 points of the shared personal access token's quota were drawn by concurrent jobs during that 17-minute job. The poller's `POLL_OPTIONAL_PAT_FLOOR: 1500` already protects optional work.
- The sweep's `CI_CANCELLED_RERUN` checked 11 PRs, all `reason=no_attributable_run`, inside its 36-call total. That is bounded.
- No unbatched per-item loop or missed cache was evident in the visible logs, so there is no new batching recommendation. The full-log gap prevents a per-step audit of pollers; their logs were truncated by 340k–1.2M characters.

## Prompt Cache & Memory System

| Measure | Value |
|---|---|
| OpenRouter `cache_hit_rate_usage_available` | 0.86968 |
| OpenRouter `cache_hit_rate_coverage` | 0.990291 (1 call without usage) |
| OpenRouter `cache_hit_rate` | null (because of that call) |
| Claude cache-read share, read / (read + write + input) | 115,404,683 / 132,008,725 = 87.4% |

- **Low-hit runs are mostly failures, not fragmentation.**
  - 47650298623 (0.0, 1 OpenRouter call), 47633452646 (0.0079, 2 calls) and 47639038562 (0.298, 2 calls) all failed at `Run reviewer models` after 1–2 calls.
  - The first call always writes, so early failure explains the low rate. Successful runs with 8 calls sit at 0.72–0.96.
- **The real fragmentation signal is Claude cache writes in tele-funtoken-msg-scoring** (see C2): 47646282543 wrote 2.42M and read 0.95M; the repository's write/read share is 23.3%.
- Context-budget pressure is absent (`context_budget_warn_count` = 0).
- **Recommendation:** C2 (per-stage Claude attribution) is the only cache item this window; see the Cost section for its finding check.

## Orchestrator Health
- **Pollers are healthy but spend much of their time queued.**
  - `orchestrate_poll`: 127 runs, 119 successful, 8 cancelled (superseded pending runs), p50 347s, p95 1,057s.
  - Internal poller bodies take about 11 min (47651424291: 12:57:46–13:08:39; 47650799961).
  - Semble is never available in pollers (`SEMBLE_AVAILABLE: false`, lazy mode). That is expected, per the prior verdict at report line 2211.
- **Clarify and wave flow:**
  - Issues 10774, 10775 and 10776 each started 4 comment-triggered wrappers per comment, mostly skipped (see P2).
  - The real work ran: plan 47650832437 (issue 10775, 540s) and clarify 47652146910 / 47652661121.
- **Unblock judge:**
  - Item 876 is correctly `holding` on `placeholder_retired`.
  - Item 10611 logged `op=hold hold=pr_check_green ref=10487@CI outcome=skip reason=hold_check_unavailable` after `triage_resolution ... status=unverified` (47653110852).

**O1 — Add a `detail=` sub-reason when a hold condition is `unknown`**
- **Evidence:**
  - `unblock_pr_check_green_condition` (`scripts/unblock_judge.sh:484-530`) has 8 separate `echo unknown` exits:
    - ref decode
    - gate script missing
    - default branch unreadable
    - gate returned non-zero
    - unexpected gate status
    - verdict missing PR or check name
    - PR state unreadable
  - The caller logs only `reason=hold_check_unavailable` (line 3484).
- **Root cause:** the diagnostic is lost. Inference: for 10611, `status=unverified` passed line 509, so the exit came from line 513 (missing `pr`/`check_name`) or line 528 (missing `pr_state`).
- **Exact change:**
  - Before each `echo unknown`, write a slug (for example `verdict_missing_pr_or_check`, `pr_state_unreadable`, `gate_rc`) to `${RUNTIME_DIR}/hold_unknown_reason`.
  - Remove that file alongside `hold_met_reason` at line 3449.
  - Append ` detail=$(head -1 … | tr -cd 'a-z_' | cut -c1-40)` to the line-3484 log, following the existing `hold_met_reason` pattern at lines 3469-3471.
  - Additive only; the `reason=` token and the hold behaviour are unchanged.
- **Indicator to track:** count of `UNBLOCK_JUDGE … reason=hold_check_unavailable` by `detail=`.

Finding check: new — no prior verdict mentions `hold_check_unavailable` or `pr_check_green` diagnostics. Current code still logs no sub-reason (line 3484).

## Pipeline Flow Bottlenecks
- **Queueing dominates end-to-end time** (clarify → plan → implement → review/autofix → validate).
  - CI: 47639015007 ran 8,681s and 47635711542 ran 6,291s, while the CI critical path is at most about 50–55 min at the `timeout-minutes` caps (inference).
  - Review/autofix: runner wait p50 225s / p95 859s; slow successful reviews run 2,546–6,434s.
  - Implement: 47640566391 ran 6,476s.
- **Compute:** review p50 632s, of which about 70s is Semble bootstrap (S2).
- **Retries:** 0 workflow-level retries; review rounds are bounded by the sweep's round cap and backoff.
- **Merge/conflict:** 1 push failure (47646467164). The bounded transient push retry is already on this ref; without the log, the failure class is unknown.

**P1 — Exclude jobs that never started from the runner-wait measurement**
- **Evidence:**
  - `runner_wait_by_family.orchestrate_poll` reports p50 0 / p95 0 over 8 runs, which equals the family's 8 cancelled runs (inference: only failure and cancelled runs have jobs fetched).
  - Yet the poller log summaries report 13s–8 min queue waits (47651378957, 47651424291, 47651113640).
  - `_runner_wait_from_jobs` (`collect_workflow_logs.py:1020-1050`) counts every job with both timestamps, including jobs cancelled before their first step (for example 47643339431, `poll / poll`, `cancelled_before_first_step`).
- **Root cause:** never-started jobs contribute 0s (clamped) waits, which hide real queueing.
- **Exact change:** in `_runner_wait_from_jobs`, `continue` when `_job_never_ran_a_step(job)` is true (that helper already exists, used at line 1334). The fields are still omitted when no job qualifies.
- **Impact:** S1 and §26 work get trustworthy before/after numbers. No API change.

Finding check: new — the runner-wait fields were applied (report line 2312, F1), but the zero-wait contamination from never-started jobs is a new defect in that code. This differs from the rejected queue-time logging proposals (lines 1856 and 2337).

**P2 — One workflow run per issue comment instead of four (lowest priority)**
- **Evidence:**
  - These four families are almost entirely skipped runs:

    | Family | Runs | Not successful |
    |---|---|---|
    | clarify | 54 | 44 |
    | plan | 40 | 35 |
    | implement | 41 | 35 |
    | orchestrate_clarify_respond | 42 | 41 |

  - Each comment starts all four `issue_comment` wrappers. Examples: 47653628234, 47653628241, 47653628208 and 47653628159 at 13:12:34 for issue 10776.
  - The job-level `if:` gates keep most of these off runners. A few took 9–10s (47652805641, 47652807605), and every one still adds a run to the queue and the API.
  - GitHub cannot filter `issue_comment` by comment body at the trigger level.
- **Exact change:** one wrapper file with four `uses:` jobs that keep their existing `if:` expressions.
- **Risk:** high.
  - The poller's stall recovery matches `run-name` `[issue:N]` per workflow (`internal-plan.yml:2-7`).
  - Workflow names are contractual (§10), so the names must be preserved or aliased.
- **Impact:** about 177 runs become about 54 in this window. It shrinks queue and API noise, not runner minutes.

Finding check: new — the prior entry `event-fanout-reduction` was deferred, not rejected (report line 554; also lines 701 and 765). The cause is still present.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Runs:** 508 runs, 8 failures (1.57%), 15 cancelled, 272 skipped or other; p50 9s, p95 2,389s.
- **Cost:**
  - Claude: $110.02 over 70 calls.
  - OpenRouter: 87.95M tokens, cache hit (usage available) 0.873.
  - Semble: 14 queries, 226,026 bytes, 916,147 ms bootstrap. 16 contract-test fallbacks and 2 runtime fallbacks.
- **Top bottlenecks:** CI queueing (8,681s / 6,795s / 6,291s runs) and long reviews (47633174616, 6,434s).
- **Top failure modes:** `Run reviewer models` (6 runs), push (47646467164) and CI checkout (47643776294).
- **Top 3 actions:**
  1. R1 — pass the triage fields through to the analysis view. Finding check: recurring — report line 1375 and line 2308 applied; this window has 0 classified failures.
  2. S2 — background Semble build in review. Finding check: new — no prior verdict on in-job pre-building; current lazy inline bootstrap at `semble_helpers.sh:221`.
  3. O1 — unblock-hold `detail=`. Finding check: new — no prior verdict; `unblock_judge.sh:3484` has no sub-reason.

### shubhodeep1/tele-funtoken-msg-scoring
- **Runs:** 129 runs, 2 failures (47641852011, 47633452646), 54 other; p50 42s, p95 719s.
- **Cost:**
  - Claude: $61.34 over 21 calls ($2.92 per call), cache-write share 23.3%.
  - OpenRouter: 27.79M tokens, cache hit 0.858.
  - Semble: 5 bootstraps averaging about 84.9s.
- **Scheduled no-op:** the `app-games-api Worker deploy` gate (47650835148) waited 66s for a runner and then did nothing (`skipped reason=deploy_not_enabled`).
- **Top 3 actions:**
  1. C2 — per-stage Claude attribution. Finding check: reopened — report lines 2285 and 2337 rejected it as measurement-only; this window shows a 2× write share and run 47646282543 with writes greater than reads.
  2. R2 — record the unfinished step for job-level failures. Finding check: recurring — report line 2332 applied; 47641852011 still shows a `success` terminal step.
  3. Disable or remove the schedule on the `app-games-api Worker deploy` gate while `DEPLOY_ENABLED` is empty. This is a consumer-side change, so it is not tracked as a recommendation for this repo. Finding check: unverified — that workflow file lives in the consumer repository and could not be read from this checkout.

### shubhodeep1/fun-token-multi-chain
- **Runs:** 25 runs, 0 failures; p50 306s, p95 537s. Dominated by pollers (47652765215 waited about 57s; 47651180238 about 199s of its 452s).
- **Unblock judge:** 47651812985 (item 876) held correctly.
- **Top actions:**
  1. S1 — stagger the poller cron. Finding check: new — no prior verdict; the template still uses `*/15`.
  2. P1 — fix the runner-wait measurement. Finding check: new — a new defect in F1 (report line 2312).

### shubhodeep1/binance-blessings
- **Runs:** 22 runs, 0 failures; p50 296s, p95 517s. Poller queue waits 10–13s (47652587295, 47651178212).
- **Top actions:**
  1. S1. Finding check: new — no prior verdict; `*/15` in `workflow-templates/ai-orchestrate-poll.yml`.
  2. P1. Finding check: new — a new defect in F1 (report line 2312).

### shubhodeep1/mongo-explorer
- **Runs:** 23 runs, 0 failures; p50 170s, p95 382s. Poller waits about 5s (47653127733) and about 22s (47651378957).
- **Top actions:**
  1. S1. Finding check: new — no prior verdict; `*/15` template.
  2. P1. Finding check: new — a new defect in F1 (report line 2312).

### shubhodeep1/multi-user-ai-agent
- **Runs:** 22 runs, 0 failures; p50 240s, p95 409s. Poller waits of 2m18s (47652770658) and about 173s (47651260957).
- **Top actions:**
  1. S1. Finding check: new — no prior verdict; `*/15` template.
  2. P1. Finding check: new — a new defect in F1 (report line 2312).

### shubhodeep1/fbc_shutdown
- **Runs:** 22 runs, 0 failures; p50 166s, p95 317s. Poller waits of about 109s (47652586192) and about 2.5 min (47651142575).
- **Top actions:**
  1. S1. Finding check: new — no prior verdict; `*/15` template.
  2. P1. Finding check: new — a new defect in F1 (report line 2312).

### shubhodeep1/bitsafe.io
- **Runs:** 22 runs, 0 failures; p50 278s, p95 562s. Poller waits of about 150s (47652705125, about 45% of its run) and about 2 min (47651193924).
- **Top actions:**
  1. S1. Finding check: new — no prior verdict; `*/15` template.
  2. P1. Finding check: new — a new defect in F1 (report line 2312).

## Metrics Appendix

**Run outcomes**

| Scope | Runs | Success | Failure | Cancelled | Other | p50 (s) | p95 (s) |
|---|---|---|---|---|---|---|---|
| All | 773 | 422 | 10 (1.29%; 2.24% of non-skipped) | 15 | 326 | 82 | 1,545 |
| review_autofix | 95 | 83 | 9 (9.47%) | 1 | 2 | 632 | 4,022 |
| ci | 37 | 31 | 1 | 5 | 0 | 354 | 6,392 |
| orchestrate_poll | 127 | 119 | 0 | 8 | 0 | 347 | 1,057 |
| implement | 41 | 5 | 0 | 1 | 35 | 1 | 1,107 |
| clarify / plan / clarify-respond | 54 / 40 / 42 | 10 / 5 / 1 | 0 | 0 | 44 / 35 / 41 | 1 / 1 / 1 | 442 / 687 / 10 |
| workflow_failure_heal | 75 | 0 | 0 | 0 | 75 | 1 | 10 |

**Runner wait (collector; biased toward failed and cancelled runs — see P1)**

| Family | Runs | p50 (s) | p95 (s) |
|---|---|---|---|
| ci | 3 | 688 | 4,625 |
| review_autofix | 9 | 225 | 859 |
| orchestrate_poll | 8 | 0 | 0 |
| implement | 1 | 0 | 0 |

**Model usage and review telemetry**

| Metric | Value |
|---|---|
| Claude calls / cost | 91 / $171.36 (review_autofix $152.06 = 88.7%) |
| Claude input / output / cache write / cache read tokens | 1,400 / 772,778 / 16,602,642 / 115,404,683 |
| OpenRouter calls (usage available / unavailable) | 103 (102 / 1) |
| OpenRouter prompt / completion / total tokens | 10,841,080 / 1,008,912 / 115,744,606 |
| OpenRouter cache read / write tokens | 99,783,325 / 4,111,289 |
| `cache_hit_rate` | null |
| `cache_hit_rate_usage_available` / coverage | 0.86968 / 0.990291 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` | 26,000 / 6,728,010 (122 samples) |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Codex calls / tokens | 0 / 0 |

**Semble, Serena and other MCP servers**

| Metric | Value |
|---|---|
| Semble queries / bytes | 19 / 288,261 (15,172 average; 116 sources) |
| Semble bootstraps (failed / unused) / total ms | 19 (0 / 0) / 1,340,868 (70,572 average) |
| Semble static duplicate bytes / echo lines dropped | 0 / 0 |
| Semble fallbacks (contract-test / runtime) | 18 (16 / 2) |
| Serena queries / fallbacks / response bytes / tool calls | 0 / 0 / 0 / 0 |
| Serena probes: `probe_ok` / `probe_failed` / `probe_skipped` | 0 / 0 / 0 |
| Other MCP servers observed | none |

**GitHub API (visible log summaries)**

| Run | Calls | Remaining personal access token quota | Notes |
|---|---|---|---|
| sweep 47652459794 | 36 | 3,005 | 12 paginated |
| heal intake 47651478043 | 24 | 3,367 | |
| review 47651440453 | 30 | 2,723 | `used_in_job=675`; PR read cache 2 hits / 3 misses |

No 429s were visible.

**Reviewer findings** (6 runs with lines, out of 95 review runs)

| Reviewer | Raised | Shared | Lone | Lone accepted | Lone rejected |
|---|---|---|---|---|---|
| anthropic/claude-sonnet-5.5 | 24 | 21 | 3 | 0 | 2 |
| minimax/minimax-m3 | 22 | 20 | 2 | 0 | 2 |
| google/gemini-3.1-flash-lite | 20 | 17 | 3 | 0 | 3 |
| z-ai/glm-5.3-flash | 20 | 18 | 2 | 0 | 2 |
| openai/gpt-6-luna | 19 | 17 | 2 | 0 | 1 |

**Findings check** (counted by unique finding)

| Status | Count | Findings |
|---|---|---|
| new | 5 | S1, S2, O1, P1, P2 |
| recurring | 3 | R1 (also cited by C1 and AM1), R2 |
| reopened | 1 | C2 |
| unverified | 1 | tele-funtoken deploy-gate note: consumer workflow file not readable from this checkout |
| dropped: already fixed on this ref | 3 | Semble contract-test fallback noise (`semble_contract_test_fallbacks`); repeat review dispatch on PR 10733 (`review_round_cap` / `review_round_infra_backoff` in `review_autofix_sweep.yml`); push-failure retry (`AUTOFIX_PUSH_TRANSIENT_RETRY`) |
| dropped: previously decided | 2 | Semble index cache (report lines 2297 and 2327); runner queue-time logging (report lines 1856 and 2337) |

**Data gaps**
- The full run-log directory `/home/runner/work/_temp/workflow-log-output` does not exist in this sandbox. No untruncated step logs were read. Failure root causes, `REVIEWER_ATTEMPT_RESULT`, `AUTOFIX_PUSH_*`, `ORCH_POLL_CYCLE_SUMMARY` and `AI_MEMORY_TELEMETRY` lines could not be checked.
- The success sample rate is 0.07; 125 runs had log telemetry.
- The processing report (`analysis/recommendation-processing-report.md`) was readable.
- No repositories failed or were truncated.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 6 of 95 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-sonnet-5.5` | 6 | 24 | 3 | 2 | 0 |
| `google/gemini-3.1-flash-lite` | 6 | 20 | 3 | 3 | 0 |
| `minimax/minimax-m3` | 6 | 22 | 2 | 2 | 0 |
| `openai/gpt-6-luna` | 6 | 19 | 2 | 1 | 0 |
| `z-ai/glm-5.3-flash` | 6 | 20 | 2 | 2 | 0 |
