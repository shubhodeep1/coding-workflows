<!-- agents: section="Workflow architecture" -->
### Release-gate merge hold, ready-PR skip and stale-tip retry (issue #10344)

- Merge hold: `_pr_base_fresh_for_merge` (scripts/pr_checks_lib.sh) calls `_pr_release_gate_merge_hold <repo> <pr> <head> <base>` right after `_pr_base_freshness` and before the overlap / lease `case`. Only for `<base> == RELEASE_GATE_MERGE_HOLD_BRANCH` (default `stable`) it makes one `actions/workflows/test-and-mark-stable.yml/runs?branch=<base>&per_page=20` read, keeps runs on that branch whose `display_title` has no `[cycle:` and does not end in ` [gate_only]` / ` [dry_run]`, and reuses `_pr_final_ci_release_gate_active` for the newest active run and its age. A run younger than `RELEASE_GATE_MERGE_HOLD_MAX_MINUTES` (default 300, `0` off) returns 1 with `PR_BASE_FRESHNESS_OUTCOME=release_gate_hold` / `PR_BASE_FRESHNESS_LAST_REASON=release_gate_active`: no branch update, no lease call. Unreadable listings fail open. `review_enable_auto_merge.sh` maps the outcome to `reason=release_gate_hold`; other callers show it through their generic defer branch.
- Run-name markers: `test-and-mark-stable.yml` titles runs without a cycle id `Test & Mark Stable Release [gate_only]` / `[dry_run]`; release-mode and `[cycle:<id>]` titles are unchanged.
- Ready-PR skip: `scripts/auto_release_stable.sh` runs `auto_release_ready_pr_check` last before the dispatch: one GraphQL read of open pull requests into the release branch (labels, labelled events, head commit `ai-review/head-gate` status). A ready PR younger than `AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS` (default 6, `0` off) skips with `AUTO_RELEASE_SKIPPED reason=ready_pr_pending`. Fails open.
- Stale-tip retry: both `RELEASE_STALE_TIP` exits write `${RUNNER_TEMP}/release_stale_tip`; the release job's last step (`if: failure()`) dispatches `auto-release-stable.yml -f stale_tip_run_id=${GITHUB_RUN_ID}` when the marker exists. The tick (`AUTO_RELEASE_STALE_TIP_RUN_ID`) subtracts that run from the gate in-flight count only after verifying it is listed active on the release branch and its `release` job is `completed` / `failure` (one jobs read); otherwise it counts it (fail closed).

<!-- agents: section="Stable log prefixes (contractual)" -->
- `RELEASE_GATE_MERGE_HOLD` — `outcome=deferred|bound_reached|clear|runs_unreadable|disabled pr=<n> base=<b> [head=<sha> gate_run=<id> gate_age_min=<n> max=<m>]`, the merge decision holding (or not holding) a merge into the release branch while a release-mode gate runs (issue #10344).
LOG_PREFIX.name=RELEASE_GATE_MERGE_HOLD
- `AUTO_RELEASE_READY_PR_CHECK` — `outcome=clear|bound_reached|read_failed|disabled`, the Auto release stable tick's ready-PR check before a dispatch (issue #10344).
LOG_PREFIX.name=AUTO_RELEASE_READY_PR_CHECK
- `AUTO_RELEASE_STALE_TIP_RETRY` — `outcome=excluded|not_excluded run=<id|invalid> [reason=<r>]`, the tick leaving (or not leaving) the stale-tip gate run out of its in-flight check (issue #10344).
LOG_PREFIX.name=AUTO_RELEASE_STALE_TIP_RETRY
- `RELEASE_STALE_TIP_RETRY` — `outcome=dispatched|dispatch_failed run=<id>`, the gate's release job dispatching the Auto release stable check after `RELEASE_STALE_TIP` (issue #10344).
LOG_PREFIX.name=RELEASE_STALE_TIP_RETRY
