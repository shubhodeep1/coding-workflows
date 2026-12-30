<!-- issue-pr-audit: window_start=2026-12-12T06:21:40Z window_end=2026-12-13T06:15:32Z run=49074525027 repos=105 -->
## Executive Summary
- **Counts.** 105 repositories were audited and 3 had items in the window. `shubhodeep1/coding-workflows` had 61 items: 11 flagged, all 11 deep-reviewed. private:ff011075 had 14 items with 5 flagged and reviewed. private:97b772f2 had 81 items with 25 flagged and reviewed. private:64eb8aad had 5 items, none flagged. 21 items are newly blocked. No item was unnecessary and none was resolved incorrectly. All 41 flagged items were false alarms: long cycles and review rounds from the merge-lease wait, fixed template titles, or private metadata that cannot be confirmed.
- **Main cause: the merge lease on `main` is still starving green PRs.** It accounts for 14 of the 21 newly blocked items (#10925, #10981, #10994, #10995, #11003, #11013, #11022, #11043, #11044, #11087, #11092, #11094, and others) and for about 20 known blocked items. The previous report's lease-starvation plan (analysis/issue-pr-audit-2026-12-12.md) covers the queue side.
- **New, more specific cause (AUD-001).** Two final-CI dispatch paths hand a large runs listing to `_pr_ensure_final_ci` as an environment prefix:
  - the wait helper, `scripts/pr_checks_lib.sh:2142-2145`;
  - the lease tick, `scripts/review_merge_train.sh:3463`. Here the listing includes the cached in-flight runs, up to 10 pages.
  - In bash, prefix assignments on a function call are exported to the function's child processes. A listing over 128 KiB therefore makes `jq` and `gh` fail with E2BIG. That matches the `read_failed` → `dispatch_failed reason=head_ref_unavailable` sequence recorded in #11092, and the many `final_ci.state=none` heads.
- **Fixes are stuck behind the bug they fix.** Each of these PRs edits the lease or final-CI path, and each waits in the same broken queue: PR #11099 (#11092), PR #11091 (#11087), PR #11062 (#11057) and PR #11098 (#11094).
- **Smaller new cause (AUD-002).** `ai:acceptance-unmet` is only synced after an editor commit. A later round that passes without a commit leaves the label stale, and stall judges then treat it as a blocker (#11087 attempt 3).
- **Recurring causes already tracked:** heal scope too narrow (#11118), the unblock judge cannot wait for a future run (#11143), and resolver `conflict_resolver_combined_unverified` (#11082 → open heal #11207).

## Coverage
- This window re-reads the windows of the two open earlier audit report PRs, https://github.com/shubhodeep1/coding-workflows/pull/10998 (issue-pr-audit-2026-12-09.md) and https://github.com/shubhodeep1/coding-workflows/pull/10921 (issue-pr-audit-2026-12-08.md). Items and causes they already cover are cited, not planned again.
- Discovery: 130 repositories discovered, 105 audited, 25 skipped as archived, 0 excluded. No repository was cut by the repository cap (`truncated_by_repo_cap=0`), and the repository listing did not fall back. Discovery left no coverage gap.
- No repository had a cursor clamp, a truncated listing or a read failure (every status is `ok`, `clamped=false`). Every flagged item was deep-reviewed.
- Checkout gap: `scripts/orchestrate_poll_process.sh` is not in this checkout. Line numbers for it are taken from stall-judge comments and need re-checking.
- shubhodeep1/coding-workflows: items 61, flagged 11, deep-reviewed 11, blocked 45, read failures 0
- private:ededf892: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:93b4e916: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:d3b0a60b: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:d358a171: items 0, flagged 0, deep-reviewed 0, blocked 1, read failures 0
- FunTokenHubs/axelar-configs: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:f6d1069f: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:5668f5e5: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:7f209803: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:65c42009: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- FunTokenHubs/ccxt: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:b55b4966: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:24ea2ca7: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:3d02ce78: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:f3124e14: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- FunTokenHubs/freqtrade: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:78e941a7: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:6a6d1fa5: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:ab5e2d8f: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:1674e8f9: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:bf594f45: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:62a8b826: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:1a12ff5e: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:6ce5e85a: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:0e317736: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:f2f1edbb: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:29da452c: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:2808a7f0: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:45ad16fa: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:1f9ae246: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:8c9a6b34: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:1faefb40: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:78f38329: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:27fae29a: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:47833e27: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:c32401c9: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:aee34434: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:3362a64b: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:b23baa89: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:97dbf470: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:6fbdfab7: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:725135b2: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:b4bdd94d: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:d50a6050: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:a17ae4e2: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:a8566cab: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:0d70e9a9: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:628047a6: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:5d57490c: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:0c7d4751: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:67503001: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:dbbb3b32: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:abaaa7dd: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:558c2d16: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:91fa4591: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:04117890: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:150f9389: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:a64c9611: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:0a47de6a: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:8fa0f406: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:18397c32: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:8654e44a: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:68c58cd6: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:0a9486bc: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:ce2df271: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:90683527: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:5219426b: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:54b71b64: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:09c50986: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:e2a3f892: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:6fcb8d06: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:0ffdd245: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:73c1da30: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:8283cd1e: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:a0a74a70: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:a7d344a1: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:817e133b: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:d111d998: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:6dba2a5c: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:787c63c6: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:c4450c33: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:83678c25: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:641fdf7f: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:d485ce79: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:4149a181: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:ce75fa04: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:c1e3d9f5: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:119e5578: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:4acdd7c6: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:49947757: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:1dfdb202: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:4978fd1c: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:64eb8aad: items 5, flagged 0, deep-reviewed 0, blocked 8, read failures 0
- private:1e3b8be2: items 0, flagged 0, deep-reviewed 0, blocked 2, read failures 0
- private:eebf006f: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:aa1bda27: items 0, flagged 0, deep-reviewed 0, blocked 5, read failures 0
- private:ff011075: items 14, flagged 5, deep-reviewed 5, blocked 4, read failures 0
- private:56b362ee: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:0219c49d: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- shubhodeep1/mailhub-site: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:fa127352: items 0, flagged 0, deep-reviewed 0, blocked 4, read failures 0
- private:57126e9c: items 0, flagged 0, deep-reviewed 0, blocked 2, read failures 0
- private:d2870d93: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:97b772f2: items 81, flagged 25, deep-reviewed 25, blocked 40, read failures 0
- private:f9436282: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0

## Unnecessary Items
none

## Incorrectly Resolved Items
none

## Blocked Items
- private:d358a171#18 — blocked since 2026-02-03 (312 d) — stalled_pr:conflict — a pull request in a consumer that has conflicted for months with no reviews; the cause cannot be seen from metadata — observation (item already covered by PR #10921)
  - Metadata only: mergeable=CONFLICTING, 15 commits, 0 reviews, empty rollup.
- https://github.com/shubhodeep1/coding-workflows/issues/10925 — blocked since 2026-12-12 — label:ai:needs-human — green PR #11084 (head d076e605) never got final CI under `ai:merge-lease-wait`; attempt_merge and retrigger_review did nothing — AUD-001; queue side covered by the 2026-12-12 report's lease-starvation plan
  - Judge attempts 3–6: `final_ci.state=none`, review run 48649123925 is the newest, recovery_count 2→5.
  - The PR edits `.github/workflows/ci.yml`, so the final-CI wiring check may also defer it.
- https://github.com/shubhodeep1/coding-workflows/pull/10981 — blocked since 2026-12-11 — stalled_pipeline:ai:merge-lease-wait — person-written port of #10918, green (rollup SUCCESS, 4 reviews), waiting for the lease — AUD-001; 2026-12-12 lease-starvation plan
  - This PR is what #10453 needs before `/judge_resume --reset-recovery` can clear the integration cap. So the lease wait also keeps project #10453 blocked.
- https://github.com/shubhodeep1/coding-workflows/pull/10994 — blocked since 2026-12-12 — stalled_pr:checks_failing — a stale failed review run (48624403348) on head fecf78b5 keeps the rollup red; no new review starts because the sweep skips lease waiters, and no final CI ever ran — AUD-001; 2026-12-12 lease-starvation plan
  - Linked issue #10988: retrigger_review twice and attempt_merge twice did nothing. The body's acceptance table shows every row `met` but the PR still carries `ai:acceptance-unmet` (AUD-002).
- https://github.com/shubhodeep1/coding-workflows/pull/10995 — blocked since 2026-12-11 — stalled_pipeline:ai:acceptance-unmet,ai:engine-claude,ai:merge-lease-wait — green head b6e0779e with no final CI dispatched for days — AUD-001
  - The #10993 judge attempts 7–9 cite `final_ci.state=none` and counted merge refusals.
- https://github.com/shubhodeep1/coding-workflows/issues/11003 — blocked since 2026-12-12 — label:ai:needs-human — PR #11008 got a new head (168faa2d) and a green review, but final CI is still `none` and the PR still waits for the lease after 16 judge attempts — AUD-001; 2026-12-12 lease-starvation plan
  - Attempt 16 (03:59Z): recovery_count 15, `final_ci.state=none` on 168faa2d.
- https://github.com/shubhodeep1/coding-workflows/pull/11013 — blocked since 2026-12-11 — stalled_pipeline:ai:acceptance-unmet,ai:engine-claude,ai:merge-lease-wait — final CI 48436650408 passed, but the lease was never granted (grant side) — 2026-12-12 report lease-starvation plan (hard `_unparked` skip)
  - Linked issue #11010 is escalated: "the lease hand-off has never reserved the lease for this PR".
- https://github.com/shubhodeep1/coding-workflows/pull/11022 — blocked since 2026-12-11 — stalled_pipeline:ai:acceptance-unmet,ai:engine-claude,ai:merge-lease-wait — final CI 48410309685 passed, but the lease was not granted for days (grant side) — 2026-12-12 report lease-starvation plan
  - The editor-summary comments in the window show 75 check-runs and 0 failed on head 5510514.
- https://github.com/shubhodeep1/coding-workflows/issues/11043 — blocked since 2026-12-12 — label:ai:needs-human — green PR #11107 (head 99407f57) never had final CI started; neither retrigger_review nor attempt_merge moved it — AUD-001; 2026-12-12 lease-starvation plan
  - Judge attempts 3–6. The newest review run is 48832943361 from 2026-12-11T17:08.
- https://github.com/shubhodeep1/coding-workflows/pull/11044 — blocked since 2026-12-11 — stalled_pipeline:ai:engine-claude,ai:merge-lease-wait — final CI 48511404633 passed, but the lease was not granted for more than 2 days (grant side) — 2026-12-12 report lease-starvation plan
  - Item #11041 is parked on `ai:unblock-wait:v1 item=11041 hold=pr_on_branch ref=11044@main`.
- https://github.com/shubhodeep1/coding-workflows/issues/11082 — blocked since 2026-12-13 — label:ai:needs-human, ai:review-blocked — resolver failures with `conflict_resolver_combined_unverified` put PR #11086 into review-blocked; the review-blocked judge dispatch failed 3 times, so the issue went to a person even though final CI 49027545329 passed on head fdee7044 — https://github.com/shubhodeep1/coding-workflows/issues/11207
  - Judge attempt 5 (01:34Z): final CI succeeded, mergeable=true, gate success. The `ai:needs-human` latch came at 03:36Z.
  - The same failure reason is tracked for #10808 by the open heal https://github.com/shubhodeep1/coding-workflows/issues/11030.
- https://github.com/shubhodeep1/coding-workflows/issues/11087 — blocked since 2026-12-12 — label:ai:needs-human — its own PR #11091 (the lease/final-CI deadlock kick) is stuck in that same deadlock with no final CI on head 61f0ded6 — AUD-001; 2026-12-12 lease-starvation plan
  - Attempt 3 refused attempt_merge because of `ai:acceptance-unmet`. That label is stale by design (AUD-002).
- https://github.com/shubhodeep1/coding-workflows/issues/11092 — blocked since 2026-12-12 — label:ai:needs-human — PR #11099 fixes the E2BIG final-CI dispatch failure but cannot get final CI itself, because every automated path goes through the broken helper — AUD-001
  - The judge (attempts 5–6) points to `scripts/pr_checks_lib.sh` L2143. This audit confirmed the prefix assignment at lines 2142-2145, plus a second site at `scripts/review_merge_train.sh:3463`.
- https://github.com/shubhodeep1/coding-workflows/issues/11094 — blocked since 2026-12-12 — label:ai:needs-human — green PR #11098 (head 94dfa1af) never had final CI dispatched in more than 30 h — AUD-001; 2026-12-12 lease-starvation plan
  - The PR edits `.github/workflows/ci.yml`. Attempt 5 cites `_standalone_attempt_merge_required_checks` running the lease gate before the final-CI dispatch.
- https://github.com/shubhodeep1/coding-workflows/issues/11118 — blocked since 2026-12-11 — stalled_pipeline:ai:awaiting-approval,ai:workflow-heal — the plan needs `scripts/review_conflict_resolve.sh`, `scripts/workflow_failure_heal.py` and `scripts/unblock_ledger.py`, which are outside the heal scope marker (`heal_scope_plan_out_of_scope`) — 2026-12-12 report plan "heal scope marker leaves out the scripts the failing step runs"
  - Hold marker `ai:automation-path-plan-hold:v1 issue=11118 reason=heal_scope_plan_out_of_scope`. The source PR #11089 has since merged, so the trigger is gone but the cause remains.
- https://github.com/shubhodeep1/coding-workflows/issues/11143 — blocked since 2026-12-11 — stalled_label:ai:blocked — an unblock `operator_step` fix-up with a placeholder flag that needs a `DEEP_VERIFY_FAILED` line from a release-gate run that has not happened yet; clarify-resolve escalated Q1 — 2026-12-12 report plans "judge cannot wait for the next workflow run" and "operator_step verdict filed as a pipeline fix-up"
  - The body includes "Do not change any code until a comment on #11117 supplies the ::error::DEEP_VERIFY_FAILED … line".
- private:97b772f2#6401 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — tracker exemption in project https://github.com/shubhodeep1/coding-workflows/issues/10453
  - Metadata only.
- private:97b772f2#6407 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Metadata only.
- private:97b772f2#6423 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Metadata only.
- private:97b772f2#6424 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Metadata only.
- private:97b772f2#6425 — blocked since 2026-12-11 — stalled_pipeline:ai:awaiting-approval — a plan waiting for approval; the hold reason is not visible from metadata — observation
  - Metadata only.
- private:64eb8aad#316 — blocked since 2026-12-06 (6 d) — stalled_pipeline:ai:security-audit — security-audit tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:64eb8aad#326 — blocked since 2026-12-09 (3 d) — stalled_pipeline:ai:operator-step — operator-step tracker latched — project #10453 tracker exemption; covered by PR #10921
- private:64eb8aad#744 — blocked since 2026-11-24 (19 d) — stalled_pipeline:ai:operator-step — operator-step tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:64eb8aad#839 — blocked since 2026-12-07 (6 d) — stalled_pipeline:ai:plan-autopilot — plan-autopilot status issue latched — PR #10921 (plan: the tracker-label exemption leaves out ai:plan-autopilot)
- private:64eb8aad#841 — blocked since 2026-12-07 (5 d) — stalled_pipeline:ai:plan-decision — waits for a member's answer by design — PR #10998 (plan: the tier-1 latch reports ai:plan-decision issues)
- private:64eb8aad#842 — blocked since 2026-12-07 (5 d) — stalled_pipeline:ai:plan-decision — waits for a member's answer by design — PR #10998 (plan: the tier-1 latch reports ai:plan-decision issues)
- private:64eb8aad#843 — blocked since 2026-12-07 (5 d) — stalled_pipeline:ai:plan-decision — waits for a member's answer by design — PR #10998 (plan: the tier-1 latch reports ai:plan-decision issues)
- private:64eb8aad#844 — blocked since 2026-12-07 (5 d) — stalled_pipeline:ai:plan-decision — waits for a member's answer by design — PR #10998 (plan: the tier-1 latch reports ai:plan-decision issues)
- private:1e3b8be2#482 — blocked since 2026-12-08 (4 d) — stalled_pipeline:ai:security-audit — security-audit tracker latched — project #10453 tracker exemption; covered by PR #10921
- private:1e3b8be2#495 — blocked since 2026-10-29 (45 d) — stalled_pipeline:ai:operator-step — operator-step tracker latched — project #10453 tracker exemption; covered by PR #10998
- https://github.com/shubhodeep1/coding-workflows/issues/3576 — blocked since 2026-11-29 (14 d) — label:ai:needs-human, ai:security-audit — security-audit tracker with `ai:needs-human` — project #10453 tracker exemption; covered by PR #10998
- https://github.com/shubhodeep1/coding-workflows/issues/3577 — blocked since 2026-11-30 (12 d) — stalled_pipeline:ai:retro — weekly retro tracker latched — project #10453 tracker exemption; covered by PR #10998
- https://github.com/shubhodeep1/coding-workflows/issues/10453 — blocked since 2026-12-09 (4 d) — label:ai:needs-human — final PR #10511 conflicts; the counter-reset port PR #10981 is stuck in the lease queue — 2026-12-12 report plan "reset-recovery does not reset the integration-sync conflict counter"
- https://github.com/shubhodeep1/coding-workflows/pull/10511 — blocked since 2026-12-08 (4 d) — stalled_pr:conflict — project #10453's final PR conflicts with main — 2026-12-12 report plan "reset-recovery does not reset the integration-sync conflict counter"
- https://github.com/shubhodeep1/coding-workflows/issues/10802 — blocked since 2026-12-07 (6 d) — stalled_pipeline:ai:awaiting-approval,ai:workflow-heal — counterfactual hold; the owner notes the cause was fixed by #10800/#10803/#10804, so the heal waits on a close — https://github.com/shubhodeep1/coding-workflows/issues/10802 (open heal); covered by PR #10998
- https://github.com/shubhodeep1/coding-workflows/issues/10806 — blocked since 2026-12-12 (1 d) — label:ai:needs-human — green PR #10809 never got final CI under the lease — AUD-001; 2026-12-12 lease-starvation plan
- https://github.com/shubhodeep1/coding-workflows/pull/10814 — blocked since 2026-12-07 (5 d) — label:ai:needs-human — `review_editor_sandbox_path_excluded`, the fix needs a `.claude/` path the editor cannot write — covered by PR #10998
- https://github.com/shubhodeep1/coding-workflows/issues/10830 — blocked since 2026-12-07 (6 d) — stalled_pipeline:ai:awaiting-approval — merge-with-followup plan held with `origin_unverified` — PR #10921 (plan: merge-with-followup origin_unverified)
- https://github.com/shubhodeep1/coding-workflows/issues/10856 — blocked since 2026-12-12 (1 d) — label:ai:needs-human — green PR #10861 sits under the lease with no final CI — AUD-001; 2026-12-12 lease-starvation plan
- https://github.com/shubhodeep1/coding-workflows/issues/10944 — blocked since 2026-12-09 (4 d) — label:ai:needs-human — green PR #10962 never got final CI or the lease — AUD-001; 2026-12-12 lease-starvation plan
- https://github.com/shubhodeep1/coding-workflows/issues/10975 — blocked since 2026-12-12 (1 d) — label:ai:needs-human — green PR #10983 has no final CI, lease wait — AUD-001; 2026-12-12 lease-starvation plan
- https://github.com/shubhodeep1/coding-workflows/issues/10978 — blocked since 2026-12-12 (1 d) — label:ai:needs-human — green PR #10985 has no final CI, lease wait — AUD-001; 2026-12-12 lease-starvation plan
- https://github.com/shubhodeep1/coding-workflows/issues/10984 — blocked since 2026-12-12 (1 d) — label:ai:needs-human — failed post-resolver review on PR #10989, retriggers never ran, lease wait — AUD-001; 2026-12-12 lease-starvation plan
- https://github.com/shubhodeep1/coding-workflows/issues/10988 — blocked since 2026-12-12 (1 d) — label:ai:needs-human — PR #10994 has no final CI and a stale red review check — AUD-001; 2026-12-12 lease-starvation plan
- https://github.com/shubhodeep1/coding-workflows/issues/10993 — blocked since 2026-12-12 (1 d) — label:ai:needs-human — PR #10995 never had final CI dispatched — AUD-001; 2026-12-12 lease-starvation plan
- https://github.com/shubhodeep1/coding-workflows/issues/10996 — blocked since 2026-12-12 (1 d) — label:ai:needs-human — PR #10999 has no final CI on head 3584a618 — AUD-001; 2026-12-12 lease-starvation plan
- https://github.com/shubhodeep1/coding-workflows/pull/10998 — blocked since 2026-12-10 (2 d) — stalled_pipeline:ai:merge-lease-wait — the 2026-12-09 audit report PR waits for the lease — AUD-001; 2026-12-12 lease-starvation plan
- https://github.com/shubhodeep1/coding-workflows/issues/11000 — blocked since 2026-12-12 (1 d) — label:ai:needs-human — PR #11005's final CI passed but the lease was not granted — 2026-12-12 report lease-starvation plan (grant side)
- https://github.com/shubhodeep1/coding-workflows/issues/11001 — blocked since 2026-12-12 (1 d) — label:ai:needs-human — PR #11004 stops at the lease gate before any final-CI dispatch — AUD-001; 2026-12-12 lease-starvation plan
- https://github.com/shubhodeep1/coding-workflows/issues/11002 — blocked since 2026-12-11 (2 d) — stalled_pipeline:ai:awaiting-approval,ai:priority,ai:workflow-heal — heal plan held as `HEAL_COUNTERFACTUAL: UNVERIFIED`; the evidence fix #10992 merged at 2026-12-12T16:58 but this heal was filed before it — https://github.com/shubhodeep1/coding-workflows/issues/11002 (open heal)
- https://github.com/shubhodeep1/coding-workflows/issues/11006 — blocked since 2026-12-12 (1 d) — label:ai:needs-human — PR #11009 has counted merge refusals and no final CI — AUD-001; 2026-12-12 lease-starvation plan
- https://github.com/shubhodeep1/coding-workflows/issues/11010 — blocked since 2026-12-12 (1 d) — label:ai:needs-human — PR #11013's final CI passed but the lease was not granted — 2026-12-12 report lease-starvation plan (grant side)
- https://github.com/shubhodeep1/coding-workflows/issues/11016 — blocked since 2026-12-12 (1 d) — label:ai:needs-human — PR #11022's final CI passed but the lease was not granted — 2026-12-12 report lease-starvation plan (grant side)
- https://github.com/shubhodeep1/coding-workflows/issues/11040 — blocked since 2026-12-10 (3 d) — stalled_pipeline:ai:clarification,ai:engine-claude — dependency #10808 merged at 2026-12-12T14:04, but nothing resumed clarify (no dependency-wait marker recorded) — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11041 — blocked since 2026-12-12 (1 d) — label:ai:needs-human — waits on PR #11044, whose final CI passed but which was never granted the lease — 2026-12-12 report lease-starvation plan (grant side)
- https://github.com/shubhodeep1/coding-workflows/issues/11045 — blocked since 2026-12-12 (1 d) — label:ai:needs-human — PR #11046 has no final CI; each retrigger pushed a new small head — AUD-001; 2026-12-12 lease-starvation plan
- https://github.com/shubhodeep1/coding-workflows/issues/11057 — blocked since 2026-12-12 (1 d) — label:ai:needs-human — PR #11062 is held by the starvation it was written to soften — AUD-001; 2026-12-12 lease-starvation plan
- https://github.com/shubhodeep1/coding-workflows/issues/11076 — blocked since 2026-12-10 (2 d) — stalled_pipeline:ai:engine-claude — auto-approved plan with no phase label left, so stall recovery does not enrol it — https://github.com/shubhodeep1/coding-workflows/issues/10796 (state-based watchdog, merged in PR #10808)
- https://github.com/shubhodeep1/coding-workflows/issues/11079 — blocked since 2026-12-10 (2 d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — `/approved` started no implement run; the work-in-progress cap hold is likely — https://github.com/shubhodeep1/coding-workflows/issues/11006
- https://github.com/shubhodeep1/coding-workflows/issues/11117 — blocked since 2026-12-12 (1 d) — label:ai:needs-human — needs a `DEEP_VERIFY_FAILED` line from a future release-gate run — 2026-12-12 report plan "judge cannot wait for the next workflow run"
- private:aa1bda27#9 — blocked since 2026-11-22 (21 d) — stalled_pipeline:ai:operator-step — operator-step tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:aa1bda27#16 — blocked since 2026-11-30 (12 d) — stalled_pipeline:ai:retro — retro tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:aa1bda27#20 — blocked since 2026-12-06 (6 d) — stalled_pipeline:ai:security-audit — security-audit tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:aa1bda27#51 — blocked since 2026-11-22 (20 d) — label:ai:needs-human — needs a person; cannot be diagnosed from metadata — covered by PR #10998
- private:aa1bda27#54 — blocked since 2026-11-22 (20 d) — stalled_pipeline:ai:operator-step — operator-step tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:ff011075#640 — blocked since 2026-12-06 (6 d) — stalled_pipeline:ai:security-audit — security-audit tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:ff011075#1074 — blocked since 2026-12-10 (2 d) — stalled_pipeline:ai:plan-autopilot — plan-autopilot status issue latched — PR #10921 (plan: the tracker-label exemption leaves out ai:plan-autopilot)
- private:ff011075#1087 — blocked since 2026-12-10 (2 d) — stalled_pipeline:ai:engine-claude,ai:orchestrator-tracking,ai:validated — validated project probably waiting on a final PR with failing checks — observation
- private:ff011075#1090 — blocked since 2026-12-10 (2 d) — stalled_pr:checks_failing — checks fail; the cause is not visible from metadata — observation
- private:fa127352#38 — blocked since 2026-11-30 (12 d) — stalled_pipeline:ai:retro — retro tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:fa127352#41 — blocked since 2026-11-28 (14 d) — stalled_pipeline:ai:operator-step — operator-step tracker latched — project #10453 tracker exemption; covered by PR #10921
- private:fa127352#50 — blocked since 2026-12-09 (4 d) — stalled_pipeline:ai:security-audit — security-audit tracker latched — project #10453 tracker exemption
- private:fa127352#79 — blocked since 2026-12-04 (9 d) — stalled_pipeline:ai:operator-step — operator-step tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:57126e9c#255 — blocked since 2026-12-06 (6 d) — stalled_pipeline:ai:security-audit — security-audit tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:57126e9c#268 — blocked since 2026-11-25 (17 d) — stalled_pipeline:ai:operator-step — operator-step tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#4572 — blocked since 2026-12-06 (6 d) — stalled_pipeline:ai:security-audit — security-audit tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6063 — blocked since 2026-12-06 (6 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6064 — blocked since 2026-12-06 (6 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6065 — blocked since 2026-12-10 (3 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6067 — blocked since 2026-12-10 (3 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6068 — blocked since 2026-12-06 (6 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6069 — blocked since 2026-12-06 (6 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6077 — blocked since 2026-12-10 (3 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6096 — blocked since 2026-12-07 (6 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6104 — blocked since 2026-12-07 (6 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6129 — blocked since 2026-12-07 (5 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6136 — blocked since 2026-12-07 (5 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6137 — blocked since 2026-12-10 (3 d) — label:ai:scope-blocked — waits on a scope grant; cannot be diagnosed from metadata — covered by PR #10998
- private:97b772f2#6161 — blocked since 2026-12-08 (5 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6174 — blocked since 2026-12-08 (4 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10921
- private:97b772f2#6186 — blocked since 2026-12-08 (4 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption
- private:97b772f2#6239 — blocked since 2026-12-09 (3 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption
- private:97b772f2#6244 — blocked since 2026-12-10 (3 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption
- private:97b772f2#6253 — blocked since 2026-12-09 (3 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption
- private:97b772f2#6260 — blocked since 2026-12-09 (3 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption
- private:97b772f2#6268 — blocked since 2026-12-09 (3 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption
- private:97b772f2#6273 — blocked since 2026-12-10 (3 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption
- private:97b772f2#6284 — blocked since 2026-12-11 (2 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption
- private:97b772f2#6285 — blocked since 2026-12-11 (2 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption
- private:97b772f2#6287 — blocked since 2026-12-11 (2 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption
- private:97b772f2#6288 — blocked since 2026-12-11 (2 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption
- private:97b772f2#6299 — blocked since 2026-12-11 (2 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption
- private:97b772f2#6300 — blocked since 2026-12-10 (3 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption
- private:97b772f2#6307 — blocked since 2026-12-11 (2 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption
- private:97b772f2#6319 — blocked since 2026-12-11 (2 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption
- private:97b772f2#6320 — blocked since 2026-12-11 (2 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption
- private:97b772f2#6324 — blocked since 2026-12-11 (2 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption
- private:97b772f2#6325 — blocked since 2026-12-10 (2 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption
- private:97b772f2#6328 — blocked since 2026-12-11 (2 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption
- private:97b772f2#6369 — blocked since 2026-12-11 (2 d) — stalled_label:ai:blocked — blocked; the reason is not visible from metadata — observation

## Fix Plans

### AUD-001: Final-CI dispatch passes large runs listings as environment prefixes to `_pr_ensure_final_ci`, so `jq`/`gh` can fail with E2BIG and green lease waiters never get final CI
**Root cause** (from the code read in this checkout, plus judge evidence; not yet reproduced):
- **Wait helper.** `_pr_wait_for_required_checks` calls `_pr_ensure_final_ci` with `PR_FINAL_CI_RUNS_JSON="${PR_CHECKS_RUNS_RAW_JSON:-}"` as a command prefix (`scripts/pr_checks_lib.sh:2142-2145`). That value is the repo-wide `actions/runs?head_sha=…&per_page=100` listing (`scripts/pr_checks_lib.sh:1477-1481`).
- **Lease tick.** `_mt_merge_lease_ready_final_ci` makes the same kind of call (`scripts/review_merge_train.sh:3463`). It passes `PR_FINAL_CI_RUNS_JSON="${rfc_runs}"` and also `PR_FINAL_CI_RELEASE_GATE_RUNS_JSON="${_MT_LEASE_RUNS_JSON}"`. When the tick's cache is filled, that second value is `MT_INFLIGHT_RUNS_ALL_JSON`, up to 10 pages of in-flight runs (`scripts/review_merge_train.sh:1309-1509`, `1938-1944`).
- **Why it fails.** Bash exports prefix assignments on a function call to every external command the function runs. Linux limits one environment string to 131,072 bytes (MAX_ARG_STRLEN), as the comment at `scripts/gh_helpers.sh:3832-3835` already notes. Past that limit, the first `jq` in `_pr_ensure_final_ci` (`scripts/pr_checks_lib.sh:1683`) fails, which is logged as `outcome=read_failed action=dispatch` (line 1703). The `gh` calls after it fail the same way, giving `dispatch_failed reason=head_ref_unavailable` (line 1718).
- **Why it gets worse.** A head that waits longer collects more runs, so the listing grows. The older the waiter, the less likely it is to ever get final CI.

**Evidence:**
- #11092 run logs: `REVIEW_FINAL_CI … outcome=read_failed action=dispatch`, then `outcome=dispatch_failed reason=head_ref_unavailable` on the same-repo branch `ai/issue-10888`.
- `final_ci.state=none` heads in this window: #10925 (PR #11084), #10995, #11003 (PR #11008), #11043 (PR #11107), #11087 (PR #11091), #11092 (PR #11099), #11094 (PR #11098).
- Known items with the same state: #10806, #10856, #10944, #10975, #10978, #10984, #10988, #10993, #10996, #11001, #11006, #11045, #11057, PR #10998.

**Change:**
1. `scripts/pr_checks_lib.sh:2142-2145`: do not pass `PR_FINAL_CI_RUNS_JSON` as a command prefix. Assign it as a plain shell variable before the call, run `export -n PR_FINAL_CI_RUNS_JSON` defensively, and `unset` it after the call. `PR_FINAL_CI_SYNC_QUICK` and `PR_FINAL_CI_BASE_REF` are small and can stay as prefixes.
2. `scripts/review_merge_train.sh:3463`: do the same for `PR_FINAL_CI_RUNS_JSON` and `PR_FINAL_CI_RELEASE_GATE_RUNS_JSON`. Check where `_pr_ensure_final_ci` reads the release-gate listing, and make sure it uses stdin or a here-string, never argv.
3. `scripts/pr_checks_lib.sh:1683` and `1701-1704`: when `runs_json` is not empty but the decision is empty, log the jq exit status, `REVIEW_FINAL_CI … outcome=read_failed detail=jq_rc_<n>` (rc 126 or 127 means an exec failure). The cause then shows in the logs and does not have to be guessed. Check the new log key against the agents.md log-prefix registry through an `agents.d/` fragment (§25).

**Tests:**
- `tests/test_review_final_ci.py`: a 200 KiB `PR_CHECKS_RUNS_RAW_JSON` with no `ci.yml` run still reaches the dispatch through a stubbed `gh` (outcome `dispatched`).
- `tests/test_merge_lease.py`: `_mt_merge_lease_ready_final_ci` with a 1 MiB `_MT_LEASE_RUNS_JSON` still dispatches.
- A static test: no `PR_FINAL_CI_*_JSON=` prefix assignment appears on a command line in `scripts/`.

**Expected saving:** a final-CI dispatch for about 20 waiters that were never served, fewer `ai:needs-human` escalations of green PRs (about 15 in this window), and 3–6 stall-judge runs per affected issue.

**Risk:**
- The theory is inferred. It explains the `none` heads but not the PRs whose final CI passed and that were still not granted the lease (#11005, #11013, #11022, #11044). The grant side stays with the previous report's lease-starvation plan.
- Bootstrap: the PR carrying this fix needs final CI too, and gets it through the same broken path (see Observations).

**Existing tracking:** #11092 and its PR #11099 hold a fix for the `pr_checks_lib.sh:2143` site, according to the #11092 judge. Whether PR #11099 also covers `review_merge_train.sh:3463` is not visible in the data, so the orchestrator should check that first. The queue side (rotation, the `_unparked` skip, the standalone lease-wait dispatch) is the 2026-12-12 report's lease-starvation plan, which is not re-planned here.

### AUD-002: `ai:acceptance-unmet` is synced only after an editor commit, so it goes stale and stall judges treat it as a blocker
**Root cause:** The "Sync done-check label" step in `.github/workflows/review_autofix.yml` (lines 3909-3910) runs only when `steps.commit_changes.outputs.did_commit == 'true'`. `review_prepush_test_gate_acceptance_label_main` (`scripts/review_autofix_step_prepush_test_gate.sh:1224-1285`) removes the label when the state is `met`. But a later round that meets the done-check without committing never reaches that step. PRs therefore merge or wait with a stale `ai:acceptance-unmet`.

**Evidence:**
- PR #10994's body acceptance table shows every row `met`, yet the PR carries `ai:acceptance-unmet`.
- #11087 judge attempt 3 refused attempt_merge, citing `ai:acceptance-unmet` as "not yet meeting its done-check".
- #11057 judge attempt 4: "The review step only changes that label after an editor commit, so another clean review cannot clear it."
- Merged PRs #10808, #10997 and #11029 still carried the label at merge.

**Change:**
- `.github/workflows/review_autofix.yml:3910`: drop the `did_commit` requirement only when `${RUNTIME_DIR}/acceptance_result.json` exists for the current head. Keep every other condition.
- `scripts/review_autofix_step_prepush_test_gate.sh:1229-1285`: before acting, check that the result's head SHA matches the PR head, and log `PERSIST acceptance_label outcome=skipped reason=head_mismatch` when it does not.
- Check `wc -c` on the workflow against the 480,000-byte guard (§24); the change is one condition.

**Tests:** in `tests/test_review_prepush_test_gate.py`:
- a no-commit round with `met` for the same head removes the label;
- a head mismatch leaves it alone;
- `unmet` with no commit adds it.

**Expected saving:** fewer judge mis-steps and wasted recovery attempts on green PRs, and labels that are accurate at merge.

**Risk:** one extra label write per no-commit round. Writes still happen only on a state change.

**Existing tracking:** none found.

## Observations
- **Bootstrap deadlock (operator action, not a plan).** The PRs that fix the lease and final-CI path are stuck behind it: PR #11099 (#11092), PR #11091 (#11087), PR #11062 (#11057) and PR #11098 (#11094). PR #11099 needs one manual `ci.yml` dispatch on its head, or a reviewed manual merge. After that, the fleet's final-CI dispatch can recover through automation.
- **Runner saturation** is still the background to the lease waits (see the 2026-12-12 report's Observations). It is not planned again.
- **Open heal #11030 still open.** It tracks `conflict_resolver_combined_unverified` for #10808, which merged at 2026-12-12T14:04. The same failure reason has recurred on PR #11086, now tracked by heal https://github.com/shubhodeep1/coding-workflows/issues/11207. Check whether #11030 should be folded into #11207.
- **#11040 not resumed.** Its body says "Depends on: #10808", but no dependency-wait marker appears in the data, and it has sat in `ai:clarification` since 2026-12-10. The data does not show why the clarify run never parked it; check the clarify run for that issue.
- **Metadata-only items.** private:d358a171#18 (a consumer PR conflicting since February), private:ff011075#1087, private:ff011075#1090, private:97b772f2#6369 and private:97b772f2#6425 cannot be diagnosed from metadata. They may sit in the consumers' own code.
- **#11002 can re-plan.** It was filed before #10992 merged (2026-12-12T16:58). The evidence that #10992 adds is now available, so a `/reclarify` on #11002 could clear its UNVERIFIED hold.

## Clean Items
- Clean counts:
  - ai_implement_pr_clean: 47
  - auto_update_workflows_be4bc9061d69_pr_clean: 3
  - generated_chore_clean: 2
  - human_issue_clean: 37
  - human_pr_clean: 8
  - orchestrator_issue_clean: 22
  - workflow_heal_shubhodeep1_issue_clean: 1
- Sample verdicts:
  - https://github.com/shubhodeep1/coding-workflows/issues/11197: clean. A wave issue of project #11160 went through auto-answer, plan, auto-approve and merge in one hour.
  - private:64eb8aad#911, private:64eb8aad#912, private:64eb8aad#913, private:64eb8aad#914: clean from metadata.
  - private:97b772f2#6475, private:97b772f2#6479, private:97b772f2#6516, private:97b772f2#6520, private:97b772f2#6540: clean from metadata.
  - The sample showed no tier-1 miss, so no tier-1 plan is needed. The `duplicate_title` false positives below are already covered by the 2026-12-12 report's tier-1 duplicate_title plan.
- Reviewed — no issue:
  - https://github.com/shubhodeep1/coding-workflows/issues/11182: heal delivered and merged. `duplicate_title` matched a fixed heal template title.
  - https://github.com/shubhodeep1/coding-workflows/pull/10808: merged with partial delivery declared (kind 8 deferred to #11040). The long cycle and review rounds came from resolver failures (tracked by #11030) and the lease wait. The stale `ai:acceptance-unmet` is AUD-002.
  - https://github.com/shubhodeep1/coding-workflows/issues/10796: closed when PR #10808 merged. The label churn is the review-blocked/done cycle.
  - https://github.com/shubhodeep1/coding-workflows/pull/10997: merged after 13+ lease-wait recoveries (AUD-001 and the lease-starvation plan).
  - https://github.com/shubhodeep1/coding-workflows/issues/10992: closed when PR #10997 merged.
  - https://github.com/shubhodeep1/coding-workflows/pull/10954: project #10892's final PR. It merged green after the integration-cap stall (2026-12-12 report's reset-recovery plan).
  - https://github.com/shubhodeep1/coding-workflows/issues/10892: validated tracking issue, closed as designed.
  - https://github.com/shubhodeep1/coding-workflows/pull/11174: project #11160's final PR (40 files). 16 rounds, the last with no edits; merged green.
  - https://github.com/shubhodeep1/coding-workflows/issues/11042: closed when PR #11105 merged. `ai:verify-pending` is the post-merge check by design. The long wait was the lease.
  - https://github.com/shubhodeep1/coding-workflows/pull/11029: merged after a long lease wait.
  - https://github.com/shubhodeep1/coding-workflows/issues/11027: closed when PR #11029 merged.
  - Private, metadata only (the tier-1 signal cannot be confirmed from the data, and no revert, reopen or failure label appears):
    - private:ff011075#1098, private:ff011075#1100, private:ff011075#1101, private:ff011075#1104, private:ff011075#1109
    - private:97b772f2#6372, private:97b772f2#6375, private:97b772f2#6380, private:97b772f2#6390, private:97b772f2#6485, private:97b772f2#6486, private:97b772f2#6489, private:97b772f2#6490, private:97b772f2#6492, private:97b772f2#6494, private:97b772f2#6496, private:97b772f2#6498, private:97b772f2#6501
    - private:97b772f2#6505, private:97b772f2#6512, private:97b772f2#6517, private:97b772f2#6518, private:97b772f2#6524, private:97b772f2#6525, private:97b772f2#6526, private:97b772f2#6529, private:97b772f2#6534, private:97b772f2#6542, private:97b772f2#6543, private:97b772f2#6544

## Metrics Appendix

- API calls: rest=132 graphql=15 failed=0
- Items in window: 161; flagged: 41; deep-reviewed: 41; blocked: 111
- Left out at the model input size cap: new blocked 0; flagged 0; clean sample 0; known blocked 0
- Open earlier audit report PRs (window re-read): 2
- engine rc: 0
- model attempt: 1
- model cost: unavailable
- model seconds: 383
- model tokens: unavailable
