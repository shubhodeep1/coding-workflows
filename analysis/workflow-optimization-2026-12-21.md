<!-- workflow-log-analysis: window_start=2026-12-20T11:43:00Z window_end=2026-12-21T18:41:23Z run=50871432501 -->
## Executive Summary

- **Two fixes for consumer repos are merged on this ref but have not been released to `@stable`, and that delay caused 38 of this window's failed or cancelled runs.** Two problems kept failing in tele-funtoken-msg-scoring:
  - `AI TG Group Pool` failed 31 of 31 runs at `model / analyze` → `Verify trusted Telegram group pool support`. Examples: 50867946312, 50856284599, 50630328488.
  - Seven `AI Validate` runs hit the 180-minute job limit, at about 10,784–11,163 s each. Six were cancelled (50668884481, 50715429780, 50799891814 and three more) and one failed (50688777613). Together they used 99,908 runner slot-seconds, 16% of the sampled total.

  Both causes are fixed on main: `changelog.d/11620-tg-group-pool-stable-tag-peel.md` and `changelog.d/11536-validation-step-deadline.md`. Both fragments are still unreleased. Run 50870209241 logged `AUTO_RELEASE_RUNNER_WAIT_CHECK outcome=bound_reached … last_age_hours=25`, so no release gate had run for 25 hours. Recommendation R3 adds a log line that names the pending fixes when the release gate dispatches or skips. Impact: about 38 failed or cancelled runs a day become visible as "fix pending release". Confidence: high on the lag; medium that it is the whole cause.
- **Six review/autofix runs on two PRs failed the same way and burned about 3.6 runner-hours.** The PRs were 11524 (4 runs) and 11582 (2 runs). Every failure was `exit_class=provenance` with `fp_violations=0 markers=0`, at the step `Run Codex resolver, validate, stage, commit`. The four runs with telemetry cost $1.89 of Claude usage. `RESOLVER_TERMINAL` does not include the head or base SHA, so the logs cannot show whether the per-head park from #10387 was bypassed or whether main kept moving under the PR. R2 adds `head=`/`base=` tokens. Impact: unblocks a breaker that could save about 3–4 runner-hours and about $2 a day. Confidence: medium.
- **`heal-pr-reconcile` does a full-history checkout on every PR close, then finishes in about 1 s with no work.** Runs 50869606768 and 50868715787 spent about 4–5 minutes before the reconcile step, while the step itself logged `noop reason=no_heal_issue`. S1 switches to a shallow checkout and fetches the full history only when a heal PR exists. Impact: about 3–4 hosted-runner minutes saved per closed PR, on the saturated `ubuntu-26.04` pool. Confidence: medium.
- **The `AI TG Group Pool` verify step uses one error message for three different checks**, so its 31 failures could not be told apart (`tg_group_pool.yml:188-193`). R1 adds a reason token for each check. Confidence: high.
- **Runtime Semble fallbacks are still happening in implement runs** (4 in run 50788562691), even though the 12-11 C2 fix is recorded as applied. The fallback reasons are not passed through to the run rows. C2 adds that pass-through. Confidence: medium.
- **Data gaps:**
  - `repositories_truncated`: **shubhodeep1/tele-funtoken-msg-scoring** and **shubhodeep1/coding-workflows**. Only part of their runs are listed, because the collector stops at 1,000 runs and `page_limit_reached=true`.
  - No repositories failed.
  - The run-logs directory `/home/runner/work/_temp/workflow-log-output` was not mounted. All step-level evidence comes from `analysis_context.json` and its `log_summary` fields.

## Speed Optimizations

**S1. Shallow checkout for `heal-pr-reconcile`, deepened only when a heal PR exists (critical path for every PR close; also frees runner slots)**
- **Evidence:**
  - coding-workflows `Internal: Cancel on PR Close`, run 50869606768 (307 s): the `heal-pr-reconcile` checkout ran from about 18:30:01 to 18:34:04 and fetched the full tag list. The reconcile step took about 1 s and logged `WORKFLOW_HEAL_PR_RECONCILE noop reason=no_heal_issue pr=11535 merged=true`.
  - Run 50868715787 (312 s): the job started at 18:24:25 and reconcile started at 18:29:17, about 5 minutes later. The step logged `noop reason=no_heal_issue pr=11644`.
- **Root cause:** `.github/workflows/internal-cancel-on-pr-close.yml:45-50` checks out `main` with `fetch-depth: 0` before the script runs. The script decides the no-op from a single issues API listing (`scripts/workflow_failure_heal_pr_reconcile.sh:99-109`). Git history is needed only on the retarget path (`_retarget_heal`, `:157-171`, which fetches refs and merges).
- **Exact change:**
  - In the workflow, set `fetch-depth: 1`.
  - In `_retarget_heal`, before the existing `git fetch` calls, add a deepen step. If `git rev-parse --is-shallow-repository` prints `true`, run `git fetch --quiet --no-tags --unshallow origin main`. If that fails, set `RETARGET_FAIL_REASON="unshallow_failed"` and `return 1`, the same way `fetch_failed` is handled.
  - This touches no new API calls, no new jobs, and no permissions.
- **Estimated savings:** about 3–4 runner-minutes per closed PR on `ubuntu-26.04`. That pool showed `All GitHub-hosted runners … are busy` in runs 50871805976, 50871670206 and 50867739480. Part of the 4–5 minute gap may be queue time rather than fetch time (inference).
- **Implementation risk:** low to medium. The merge path is rare, but it must keep full ancestry, which the unshallow step restores. Rollback is to set `fetch-depth: 0` again.

Finding check: new — the processing report has no verdict on this job. The earlier rejection "Speed #4 (narrower sync checkout)" at line 2286 was about a different checkout and was based on one run. `fetch-depth: 0` is still at `internal-cancel-on-pr-close.yml:50`.

*Not recommended (dropped):* CI re-sharding. The CI family has runner wait p50 6,338 s and 459 jobs across 8 runs (477,821 slot-seconds). Re-sharding was rejected at report lines 1744 and 2004 because shard imbalance was unverified and no slow case was named, and this window adds no per-case timing that answers those reasons. The `[delta]` and full final-CI runs already share `ci-final-pr-<N>` with cancel-in-progress (`ci.yml:154-156`).

## Cost Optimizations

**C1. Resolver provenance repeats: about $1.89 and 3.6 runner-hours in one window.** This is the same finding as R2 and is counted once there.
- **Evidence:** `review / codex-agent` → `Run Codex resolver, validate, stage, commit` failed with `rc=1 exit_class=provenance fp_violations=0 markers=0` in these runs:

  | Run | PR | Duration | Claude cost |
  |---|---|---|---|
  | 50780782664 | 11524 | 2,008 s | not parsed |
  | 50790113836 | 11524 | 2,103 s | $0.236 |
  | 50798947507 | 11524 | 2,641 s | $0.362 |
  | 50806302014 | 11524 | 2,308 s | $0.240 |
  | 50780751746 | 11582 | 1,957 s | not parsed |
  | 50790071260 | 11582 | 2,104 s | $1.051 (`attempts=2`) |

  The total is 13,121 s of runner time. These four costs make up the entire review_autofix Claude cost in the window.
- **Quality-risk note:** none from logging alone. See R2 for the change.

Finding check: new — same as R2 (counted once).

**C2. Pass `semble_fallback_reasons` into run rows so runtime fallbacks in implement runs can be attributed**
- **Evidence:** coding-workflows `Internal: AI Implement [issue:11630]`, run 50788562691, failed at `Run Codex implementation` after 423 s with `semble_runtime_fallbacks=4`, `semble_query_calls=0`, and a Claude cost of $0.918. The run's cache hit rate was 0.83, the lowest in the window. The analysis view does not carry the fallback reason: `scripts/analyze_workflow_logs.py` passes through `resolver_terminal` and `ai_memory` (`:263-272`) but not `semble_fallback_reasons`.
- **Root cause:** the per-run reason map exists in `scripts/cost_audit.py` (12-11 R5, applied) but is not copied into `_normalized_run_view`.
- **Exact change:** copy a bounded `semble_fallback_reasons` dict (allowlisted reason keys and int counts) into the run view next to `resolver_terminal`.
- **Estimated savings:** indirect. It shows whether the `semble_should_query` gate from 12-11 C2 is being bypassed. Each implement failure of this kind costs about $0.9.
- **Quality risk:** none, because the change is to analysis data only.

Finding check: recurring — 12-11 C2 ("implement Semble fallback stream and its cause") is recorded `applied` at report line 2393, but run 50788562691 still shows 4 runtime fallbacks. The pass-through itself was proposed as 12-20-2 C1, which has no verdict yet.

*Semble and Serena assessment (no change):*
- **Review/autofix Semble:** 10 queries, 674,669 bytes, 53 sources and `static_dup_bytes=0`, so there is no duplicate static context. Bootstraps took 176,779 ms in total, about 17.7 s each, with 0 failed and 0 unused.
- **Recent review runs:** they used about 84–238 KB across 2 queries each (50869961497: 237,888 B; 50867739480: 236,774 B; 50869761998: 84,234 B). The Claude cache hit rate stayed at 0.90–0.97, so Semble output is not hurting the cache prefix.
- **Serena:** 2 fallbacks, both `disabled` (`serena_fallbacks_excluding_disabled=0`), and no queries. Serena is inactive by configuration, not broken.

## Reliability Improvements

**R1. Give each `Verify trusted Telegram group pool support` failure a reason token (expected to cut diagnosis time for 31 failures a day)**
- **Failure evidence:** tele-funtoken `tg_group_pool` failed 31 of 31 runs, all at `model / analyze` → `Verify trusted Telegram group pool support`, each in 10–111 s. Examples: 50867946312, 50844340939, 50820644222, 50799818381, 50788941116.
- **Root cause category:** an unattributable fail-closed check. `tg_group_pool.yml:188-193` prints one `::error::` line for three different conditions: the SHA format, a checkout HEAD mismatch, and a missing `scripts/tg_group_pool.sh`. The actual cause, an unpeeled annotated `stable` tag, is fixed on main (#11620) but not yet released.
- **Exact fix:** split the condition into three branches, each emitting `TG_GROUP_POOL_SUPPORT_VERIFY outcome=fail reason=sha_format|head_mismatch|script_missing` before `exit 1`. The existing `::error::` text stays unchanged.
- **Expected impact:** the next regression of this kind can be read directly from the log. Pass and fail outcomes do not change.
- **Rollback / fail-open:** the step stays fail-closed. Only the log text changes.

Finding check: new — same as 12-20-2 R2, which has no verdict in the processing report. The combined condition is still at `tg_group_pool.yml:188-193`.

**R2. Add `head=` and `base=` (12-character SHAs) to `RESOLVER_TERMINAL` so repeated provenance failures can be classified**
- **Failure evidence:** the six runs listed in C1 all logged `RESOLVER_TERMINAL … exit_class=provenance`. PR 11524 failed at 10:30, 11:25, 12:18 and 13:01, and then passed review run 50867739480 at 18:19. During that time main was moving quickly: run 50869745605 logged `MERGE_BASE_FRESHNESS pr=11240 … behind_by=59`.
- **Root cause category:** not attributable from the logs. `_resolver_provenance_park` (`review_conflict_resolve.sh:4028-4085`) promises that "the next run on this head calls no model", but the `printf` at `:544` prints no head or base. Two explanations fit the evidence:
  - The park was bypassed on the same head, which would be a defect.
  - A new base on each run produced a new conflict, which is churn caused by the base advancing.
- **Exact fix:** record the head and base at merge start and print them at the terminal line. Then accept those keys in the collector, whose regex at `collect_workflow_logs.py:171-177` already allows 8 tail tokens of up to 20 `[a-z0-9_]` characters, and add them to the allowlist (`RESOLVER_TERMINAL_TAIL_KEYS` and `_TAIL_VALUES`, `:471-474`) with a `^[0-9a-f]{12}$` check:
  ```bash
  # at merge start (names unused elsewhere in the repo)
  _rt_head="$(git rev-parse -q --verify HEAD 2>/dev/null | cut -c1-12)"; [[ "${_rt_head}" =~ ^[0-9a-f]{12}$ ]] || _rt_head=unknown
  _rt_base="$(git rev-parse -q --verify MERGE_HEAD 2>/dev/null | cut -c1-12)"; [[ "${_rt_base}" =~ ^[0-9a-f]{12}$ ]] || _rt_base=unknown
  # appended to the existing RESOLVER_TERMINAL printf: ... integration_sync=%s head=%s base=%s
  ```
- **Expected reliability impact:** a breaker can be built on this data. If the repeats share a head, they point to a park bypass. If they share a base, the PR can be held until the base moves. The six failures in this window would have been five fewer model runs.
- **Rollback / fail-open:** the tokens are additive. Values that are not valid SHAs print `unknown`, and older parsers ignore the tail tokens.

Finding check: new — no prior verdict covers head or base on `RESOLVER_TERMINAL`. The related "R1 step 3 (same-head breaker)" was rejected at report line 2305 as "premature until `exit_class` data exists". That data now exists (6 provenance terminals), but it cannot show whether the repeats share a head without this change.

**R3. Log which merged fixes are waiting for `@stable` whenever the release gate dispatches or skips**
- **Failure evidence:**
  - tele-funtoken: 31 `tg_group_pool` failures, plus 7 validate runs that ended at about 185 minutes (50688777613, 50668884481, 50668920998, 50668954718, 50708840575, 50715429780, 50737968326, 50766143208, 50799891814; the `slow_runs` empty archives are `cancelled_before_first_step`).
  - Both causes are fixed by fragments that are still unreleased on this ref (#11620, #11536).
  - Run 50870209241 logged `AUTO_RELEASE_RUNNER_WAIT_CHECK outcome=bound_reached last_run=50656029407 last_age_hours=25`, then `AUTO_RELEASE_DISPATCHED sha=af8cf726…`. The stable tag was still `8ff526dd`, which is the ref every consumer poller ran (for example 50870149255).
- **Root cause category:** release lag under the runner-wait back-off. The back-off is intentional (`auto_release_stable.sh:116-131`, #10037): it holds a release for at most `AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS`.
- **Exact fix:** next to the existing `AUTO_RELEASE_RUNNER_WAIT_CHECK` and `AUTO_RELEASE_DISPATCHED` lines, emit `AUTO_RELEASE_PENDING_FIXES count=<n> refs=<issue numbers>`. Build it by listing `changelog.d/*.md` files whose first line is `<!-- changelog: fixed -->` in the checkout the script already has. This needs no API call.
- **Expected impact:** a long consumer failure streak can be matched to "fix pending release" within one tick. A later owner decision on a shorter window for fix releases can then use measured data. This recommendation does not change that policy.
- **Rollback / fail-open:** the line is log-only. If the directory listing fails, print `count=unknown` and continue.

Finding check: new — the processing report has no verdict on release-lag visibility. The back-off behaviour at `auto_release_stable.sh:1172` is unchanged.

*BREAK_GLASS / CONTEXT_BUDGET_WARN:* there are 0 of each in the window, so there is no pressure from rubric or prompt size. In run 50867739480, `REVIEW_BREAK_GLASS_ENABLED: false`.

*MCP fail-open:*
- Semble had 32 fallbacks. 28 were contract-test lines inside CI runs (4 each in 50790335023, 50792441685, 50788116834, 50792525914, 50787497801, 50811532988 and 50827287902), which is healthy synthetic noise. 4 were runtime fallbacks (C2).
- Serena had 0 probe failures.

## AI Memory Health

`AI_MEMORY_TELEMETRY` is present in 11 run rows:

| Metric | Value |
|---|---|
| `retrieve` ops | 5: review 50790113836, 50798947507, 50806302014 and 50790071260; implement 50788562691 |
| Hit rate (`records_selected > 0`) | 5/5 = 100% |
| Average `estimated_tokens` | 1,438.8 (four at 1,398–1,400 and one at 1,600) |
| Token budget | not exposed in the run rows |
| `keyword_method` | llm 4, plain 1 (implement), none 0 |
| `fail_open: true` | 4 of 7 ops in validate 50688777613, which also had 0 retrieves |
| `enabled: false` / unavailable | 0 / 0 |
| Max push retries | 2 (50798947507) |
| Pollers | 5 runs at 2 ops each and 0 retrieves (50870688153, 50870288376, 50870246792, 50870191410, 50870149255) |

Retrieval is healthy where it runs. The cluster of fail-open entries in a single validate run cannot be explained without the log archive, and that run also hit the 180-minute limit (R3 context). There is no new recommendation: memory instrumentation proposals were rejected at report lines 2179 and 2287, and this window shows no defect.

## GH API Call Audit

- **Review sweep 50869862944:**
  - `GH_PAT_BUDGET … calls_in_job=50 paginated_in_job=16 calls_by_token=pat:45,github_token:5`, with `GH_PAT_STEP_CALLS top=__run_6:20,__run_3:18`.
  - The sweep is bounded: `AUTOFIX_SWEEP_END dispatched=1 skipped_active=5 candidates=13 failures=0`.
- **Post-merge dispatch 50869606964:** `used_in_job=24 calls_in_job=0`. `used_in_job` is a rate-limit delta on a PAT shared with concurrent jobs, so this is not a leak in this job (inference). Run 50868715705 shows matching counts (`used_in_job=1 calls_in_job=1`).
- **Merge train:**
  - coding-workflows 50869745605: `file_list_fetches=3 … elapsed_ms=35642`, at about 0.75 s per base `MERGE_LEASE` tick.
  - tele-funtoken 50869236996: `elapsed_ms=13454` across many `orchestrator/project-*` bases, with `active_listing_calls=0 file_list_fetches=0`.
  - Lease scan rotation was applied in AUD-001 (report line 2412), so no batching gap was found.
- **Promote follower:** runs 50869609724, 50868719424 and 50867896700 each log `GH_API_RETRY outcome=permanent … status=404 … tags/promote-cycle-frozen` and a `##[warning]`. This is the expected "no freeze tag" path (`promote_candidate_follow.sh:953-956` sets `TAG_EXISTS=false`). It is benign noise, and no change is recommended.
- **Rate limits:** no 429 or secondary-rate-limit events appeared in any `log_summary`.

There is no new batching recommendation, and no per-item loop without a cache was observed (§14).

## Prompt Cache & Memory System

- **Window totals:**
  - `claude_cache_hit_rate` 0.925: 3,868,519 cache-read tokens against 312,675 cache-write tokens, over 7 calls and 81 turns, for $4.10.
  - `cache_hit_rate` (Codex/OpenRouter) is null, because no Codex or OpenRouter usage lines were parsed (`codex_calls=0`, `or_calls=0`) even though `MODEL_EDITOR: openai/gpt-6-sol` is configured. This is a data gap.
- **By family:**

  | Family | Claude cache hit rate | Cost |
  |---|---|---|
  | review_autofix | 0.954 | $1.89 |
  | validate | 0.916 | $1.30 (one run, 20 turns) |
  | implement | 0.830 | $0.92 (50788562691, 95,252 cache-write tokens on 5 turns) |

  The implement run is the only weak hit rate, and it coincides with its 4 runtime Semble fallbacks (C2). The likely cause is a cold prefix on the fallback path (inference).
- **Cache pressure:** `CONTEXT_BUDGET_WARN` = 0, so prompt growth is not eroding cache value.
- **Memory retrieval** adds about 1.4k tokens per call, which is small next to the 260k–1.3M cache-read tokens per run.

There is no new recommendation. Prompt-cache instrumentation was rejected at report line 2287, and the hit rates are healthy.

## Orchestrator Health

- **Release lag** is the main orchestrator-side pain point this window (R3). Consumer pollers in all 6 consumer repos (examples: 50870688153, 50870246792, 50870149255) ran at `8ff526dd` while fixes waited on main.
- **Auto-heal backlog:** tele-funtoken 50868284139 logged `AUTO_HEAL_RECONCILE … listed=41 processed=20 in_progress=20 skipped_budget=21`. The budget cap works, but half the sources wait each tick. Indicator to track: the `skipped_budget` / `listed` ratio.
- **Wedged queued runs:** `AUTOFIX_SWEEP_STALE_QUEUED` and `ZOMBIE_RUN_IGNORED` fire for internal-review runs 41814678900 (68,159 minutes queued), 47900176961 and 47900652161. The close cleanup in 50869745605 "preserved 5 active run(s) without pull-request linkage", dating from 2026-08-19 and 2026-09-13. They are already excluded from decisions, so no action is needed.
- **Merge lease contention:** 50869745605 logged `MERGE_LEASE pr=11240 … outcome=wait reason=held holder=11524 … holders=2`. PR 11524 held the lease while it repeatedly failed provenance (R2).
- **Unblock judge:** 50869906377 logged `UNBLOCK_JUDGE item=6680 … outcome=holding` with all 13 pool accounts allowed. Healthy.
- **Indicators to track:**
  - `AUTO_RELEASE_PENDING_FIXES count` (R3)
  - `RESOLVER_TERMINAL exit_class=provenance` repeats per `pr` and `head` (R2)
  - `AUTO_HEAL_RECONCILE skipped_budget`
  - `tg_group_pool` failure rate after the next stable tag

## Pipeline Flow Bottlenecks

| Stage | Dominant overhead | Evidence |
|---|---|---|
| CI (final/full) | Queueing and fan-out | 8 runs, 459 jobs, 477,821 slot-seconds (77% of the sampled 622,535); runner wait p50 6,338 s / p95 9,205 s; wall time 9,016–13,748 s (50790335023, 50792441685). Part of the "wait" is jobs held by the matrix `max-parallel: 16` (`ci.yml:2851`) (inference). |
| Validate | Compute up to the job limit | tele-funtoken runs of about 185 minutes; 99,908 slot-seconds; fixed by #11536, pending release (R3). |
| Review/autofix | Compute plus merge/conflict retries | p50 226 s, p95 2,864 s; 6 provenance failures at about 2,000–2,600 s each (R2); runner wait p50 289 s. |
| Orchestrate poll | Compute (self-hosted, 0 s wait) | p95 1,633 s; coding-workflows slow runs at 1,961–2,391 s (50850531246, 50838526152). Logs are truncated by about 475–555k characters, so the dominant step is unknown. |
| PR close | Checkout | 4–5 minutes of fetch before a 1 s no-op (S1). |
| Clarify / plan | Not a bottleneck | Mostly skipped (p50 1–2 s). |

Fixes in order of end-to-end impact:
1. R3, so consumer fixes are visible and delivered.
2. R2, then a provenance breaker.
3. S1.

The CI fan-out recommendation was dropped as previously decided (see Speed).

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Bottlenecks:** CI queueing (above); review/autofix runs of 1–1.6 hours (50830188660: 5,789 s; 50854316015: 5,552 s).
- **Failures (11):**
  - 6 resolver provenance failures (PRs 11524 and 11582).
  - 4 CI failures: `tests-system-python (7)` in 50827287902 and 50793322198, `tests-system-python (5)` in 50787553021, and `Clarify loop guard unit tests` in 50782658388.
  - 1 implement failure (50788562691).
  - There are no logs for the CI shard failures, and the CI first-failing-test proposal was rejected at report line 2285.
- **Cost drivers:** Claude $2.81; Semble 674,669 bytes.
- **Actions:**
  1. R2 (`RESOLVER_TERMINAL` head/base). Finding check: new — same as R2 (counted once).
  2. S1 (shallow `heal-pr-reconcile` checkout). Finding check: new — same as S1 (counted once).
  3. C2 (Semble fallback reasons in run rows). Finding check: recurring — same as C2 (counted once).

### shubhodeep1/tele-funtoken-msg-scoring
- **Failures (34):**
  - `tg_group_pool` × 31.
  - validate × 1 (50688777613: `raw_status=needs_fixes`, `self_heal_attempt 0/2`), plus 6 validate cancellations at about 11,104 s.
  - `cs_investigate` × 2 at `Validate verdict, post it to the hub and file the cs_report source` (50754697397, 50750245822). These have no logs, so no recommendation.
- **Cost drivers:** validate Claude cost $1.30; 99,908 validate slot-seconds.
- **Actions:**
  1. R3 (pending-fix visibility). Finding check: new — same as R3 (counted once).
  2. R1 (TG verify reason tokens). Finding check: new — same as R1 (counted once).

### shubhodeep1/mongo-explorer
- **Failures:** 36 zero-second `tier1-*` workflow failures across 6 families. This is a consumer-side workflow file issue; the proposal was dropped as previously decided (report line 2308, "outside this repository").
- **No prioritized action from this window.**

### shubhodeep1/fbc_shutdown
- **Failures:** 12 zero-second `tier1-*` failures, the same pattern as mongo-explorer (dropped as previously decided).
- **No prioritized action from this window.**

### shubhodeep1/multi-user-ai-agent
- **Failures:** `npm-audit` × 2 (50667334964, 50667063489) and `Finalize Project 26` → `Verify Phase 3 parity` (50667334956). These are owned by the consumer repository and have no logs.
- **No prioritized action from this window.**

### shubhodeep1/fun-token-multi-chain
- **Failures:**
  - `Dependency Audit Gate (price-keeper)` (50667548769), dropped as previously decided (report line 2335).
  - `AI Review` → `Checkout PR head branch` (50667307354), a single run with no logs.
- **No prioritized action from this window.**

### shubhodeep1/binance-blessings
- **Failures:** 1, `AI Validate [tracking:0]` at `Enforce validation outcome` (50727574201, no logs). 445 "other" runs, mostly skipped phase runs.
- **No prioritized action from this window.**

### shubhodeep1/bitsafe.io
- **Failures:** 0 failures in 211 runs.
- **No prioritized action from this window.**

## Metrics Appendix

**Runs and outcomes**

| Scope | Runs | Success | Failure | Cancelled | Other | Failure rate | p50 / p95 duration (s) |
|---|---|---|---|---|---|---|---|
| All | 4,048 | 2,353 | 99 | 76 | 1,520 | 2.4% | 54 / 1,417 |
| coding-workflows (truncated) | 1,000 | 401 | 11 | 29 | 559 | 1.1% | 8 / 2,394 |
| tele-funtoken-msg-scoring (truncated) | 1,000 | 508 | 34 | 38 | 420 | 3.4% | 27 / 1,636 |
| binance-blessings | 896 | 441 | 1 | 9 | 445 | 0.1% | 10 / 994 |
| mongo-explorer | 265 | 206 | 36 | 0 | 23 | 13.6% | 139 / 277 |
| fun-token-multi-chain | 240 | 209 | 2 | 0 | 29 | 0.8% | 404 / 552 |
| fbc_shutdown | 223 | 198 | 12 | 0 | 13 | 5.4% | 142 / 260 |
| multi-user-ai-agent | 213 | 195 | 3 | 0 | 15 | 1.4% | 238 / 391 |
| bitsafe.io | 211 | 195 | 0 | 0 | 16 | 0% | 234 / 348 |

**Failures by family:** `tg_group_pool` 31 (100%), `tier1_*` 48 (6 × 8, 100%), `review_autofix` 7, `ci` 4, `validate` 2, `cs_investigate` 2, `npm_audit_gate` 2, `implement` 1, `security_dependency_audit` 1, `finalize_project_26` 1.

**Runner slots and wait (sampled)**

| Family | Slot-seconds | Jobs | Runner wait p50 / p95 (s) |
|---|---|---|---|
| ci | 477,821 | 459 | 6,338 / 9,205 |
| validate | 99,908 | 20 | 1 / 60 |
| orchestrate_poll | 32,454 | 159 | 0 / 0 |
| review_autofix | 9,568 | 62 | 289 / 654 |
| security_dependency_audit | 458 | 9 | 841 / 841 |
| tg_group_pool | 297 | 62 | 1 / 76 |

**Tokens, cache and review telemetry**

| Metric | Value |
|---|---|
| Claude calls / turns / cost | 7 / 81 / $4.102 |
| Claude input / output / cache write / cache read tokens | 120 / 41,332 / 312,675 / 3,868,519 |
| `claude_cache_hit_rate` | 0.925 (review 0.954, validate 0.916, implement 0.830) |
| `cache_hit_rate` (Codex/OpenRouter) | null (0 Codex or OpenRouter calls parsed) |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` | 18,500 / 11,607,590 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |

**GH API**

| Run | Signal |
|---|---|
| 50869862944 (sweep) | 50 calls (pat 45, github_token 5), 16 paginated; top steps `__run_6`: 20, `__run_3`: 18 |
| 50869606964 (post-merge) | `used_in_job=24`, `calls_in_job=0` (shared-PAT delta) |
| 50869745605 (merge train) | `file_list_fetches=3`, `elapsed_ms=35642` |
| All | 0 HTTP 429 / secondary-rate-limit events observed |

**Semble / Serena**

| Metric | Value |
|---|---|
| Semble queries / bytes / sources / `static_dup_bytes` | 11 / 680,808 / 54 / 0 (about 61.9 KB per query) |
| Semble bootstraps (failed / unused) / total ms | 11 (0 / 0) / 205,724 (about 18.7 s each) |
| Semble fallbacks: total / contract-test / runtime / excluding disabled | 32 / 28 / 4 / 32 |
| Serena queries / response bytes / tool calls | 0 / 0 / 0 |
| Serena fallbacks (excluding disabled) | 2 (0) |
| Serena per-tool breakdown | none (no queries) |
| MCP availability, target `serena` | `probe_ok` 0 / `probe_failed` 0 / `probe_skipped` 0 |
| Per-target Semble breakdown | not present in run rows (data gap) |
| Other MCP servers observed | none |

**Findings check**

| Status | Count |
|---|---|
| new | 4 (S1, R1, R2, R3; C1 is counted with R2) |
| recurring | 1 (C2) |
| reopened | 0 |
| unverified | 0 |
| dropped: already fixed on this ref | 3 (tg stable-tag peel #11620; validate step deadline #11536; delta/full CI coalescing `ci-final-pr-<N>`) |
| dropped: previously decided | 6 (tier1 consumer failures, line 2308; CI re-sharding/rebalance, lines 1744/2004; CI first-failing-test logging, line 2285; poller `SEMBLE_AVAILABLE=false` under lazy mode, line 2213; Semble contract-test vs runtime separation, line 1840; AI memory / prompt-cache instrumentation, lines 2179/2287) |

**Data gaps**
- The run-logs directory `/home/runner/work/_temp/workflow-log-output` was not mounted, so no step-level log excerpts were read. Failing runs marked `not_selected` (CI shard failures, the provenance runs 50780782664 and 50780751746, and all of `cs_investigate`, `npm_audit_gate`, finalize and tier1) have no logs.
- tele-funtoken-msg-scoring and coding-workflows are truncated at 1,000 runs (`page_limit_reached`).
- The sampled success rate is 0.07, and only one sampled success run was included.
- Codex and OpenRouter token usage is absent, so `cache_hit_rate` is null.
- `analysis/workflow-optimization-2026-12-20-2.md` is not yet processed into `analysis/recommendation-processing-report.md`. Its R2, R5 and C1 have no verdicts; they are cited above as R1, as part of the context for R3, and as C2.
- `reviewer_findings`: 461 review runs, 0 with reviewer-finding lines.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 0 of 461 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| No REVIEWER_FINDINGS lines in the window | - | - | - | - | - |
