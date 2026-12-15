<!-- issue-pr-audit: window_start=2026-12-14T06:18:39Z window_end=2026-12-15T06:16:46Z run=49475753092 repos=105 -->
I have the evidence I need and am writing the report. Six fix plans:

1. Lease parks with no exit.
2. Security-lens non-actionable follow-ups.
3. Consumer heal scope.
4. PR security audit scope.
5. Red-main heals from scheduled CI held by the WIP cap.
6. Tier-1 rule gaps.

## Executive Summary
- 105 repositories audited: 160 items in window (94 in shubhodeep1/coding-workflows, 66 private), 49 flagged and all 49 deep-reviewed. 106 items are blocked: 25 new and 81 known. Verdicts for flagged items: 2 unnecessary, 4 incorrectly resolved, 2 blocked, 41 fine.
- **The lease queue still parks green PRs with no automated exit (AUD-001).** The 2026-12-13 lease fixes did let 9 long-waiting PRs merge in this window (#11107, #11113, #10962, #10995, #11005, #11009, #11022, #11046, #10981). But 6 new coding-workflows blocked items are still parked green heads:
  - green heads after their one green un-park: #11236 for #11156, #11205 for #11201, #11086;
  - heads whose final CI never started: #11230 for #11227, #11189.

  In `scripts/pr_checks_lib.sh`, a head that has spent its one green un-park, or has no `ci/final`, never becomes a lease candidate again. The PRs meant to fix this (#11230, #11091) are stuck behind the same lease.
- **Red-main heal #11292 is held behind the WIP cap (AUD-005).** The cap exempts a red-main heal only when it carries the `red-main-group=` header, and `red_main_group_reason` gives that header to `push` runs only. #11292 has no such header, so it waits behind 35 in-flight PRs while main stays red.
- **Pipeline-created waste:**
  - Review follow-up #11274 holds only a security-lens finding the consolidator had already verified as reviewer-wrong (AUD-002).
  - Security finding #11294 reports code that predates PR #11004, already fixed on main by #11009, and was planned onto #11004's branch (AUD-004).
  - Heal #11265 had a sound plan but was closed not planned, because a consumer-sourced heal scope cannot include the `workflow-templates/` file the diagnosis named (AUD-003).
- **Tier-1 false alarms (AUD-006):**
  - 5 new private `ai:auto-heal-source` items are latched as `stalled_pipeline`, though that label marks items that never enter the pipeline.
  - The stall-recovery re-issue pair #11203/#11273 is flagged `duplicate_title`.
  - Permanent `ai:security-audit` trackers latched as blocked (7 new) are already covered by the previous report's tier-1 tracker plan.

## Coverage
Format: repository: items in window / flagged / deep-reviewed / blocked / read failures. Every repository reported status ok, cursor 2026-12-14T06:18:39Z, not clamped, and no truncated listing.
- shubhodeep1/coding-workflows: 94 / 30 / 30 / 42 / 0
- private:ededf892: 0 / 0 / 0 / 0 / 0
- private:93b4e916: 0 / 0 / 0 / 0 / 0
- private:d3b0a60b: 0 / 0 / 0 / 0 / 0
- private:d358a171: 0 / 0 / 0 / 1 / 0
- FunTokenHubs/axelar-configs: 0 / 0 / 0 / 0 / 0
- private:f6d1069f: 0 / 0 / 0 / 0 / 0
- private:5668f5e5: 0 / 0 / 0 / 0 / 0
- private:7f209803: 0 / 0 / 0 / 0 / 0
- private:65c42009: 0 / 0 / 0 / 0 / 0
- FunTokenHubs/ccxt: 0 / 0 / 0 / 0 / 0
- private:b55b4966: 0 / 0 / 0 / 0 / 0
- private:24ea2ca7: 0 / 0 / 0 / 0 / 0
- private:3d02ce78: 0 / 0 / 0 / 0 / 0
- private:f3124e14: 0 / 0 / 0 / 0 / 0
- FunTokenHubs/freqtrade: 0 / 0 / 0 / 0 / 0
- private:78e941a7: 0 / 0 / 0 / 0 / 0
- private:6a6d1fa5: 0 / 0 / 0 / 0 / 0
- private:ab5e2d8f: 0 / 0 / 0 / 0 / 0
- private:1674e8f9: 0 / 0 / 0 / 0 / 0
- private:bf594f45: 0 / 0 / 0 / 0 / 0
- private:62a8b826: 0 / 0 / 0 / 0 / 0
- private:1a12ff5e: 0 / 0 / 0 / 0 / 0
- private:6ce5e85a: 0 / 0 / 0 / 0 / 0
- private:0e317736: 0 / 0 / 0 / 0 / 0
- private:f2f1edbb: 0 / 0 / 0 / 0 / 0
- private:29da452c: 0 / 0 / 0 / 0 / 0
- private:2808a7f0: 0 / 0 / 0 / 0 / 0
- private:45ad16fa: 0 / 0 / 0 / 0 / 0
- private:1f9ae246: 0 / 0 / 0 / 0 / 0
- private:8c9a6b34: 0 / 0 / 0 / 0 / 0
- private:1faefb40: 0 / 0 / 0 / 0 / 0
- private:78f38329: 0 / 0 / 0 / 0 / 0
- private:27fae29a: 0 / 0 / 0 / 0 / 0
- private:47833e27: 0 / 0 / 0 / 0 / 0
- private:c32401c9: 0 / 0 / 0 / 0 / 0
- private:aee34434: 0 / 0 / 0 / 0 / 0
- private:3362a64b: 0 / 0 / 0 / 0 / 0
- private:b23baa89: 0 / 0 / 0 / 0 / 0
- private:97dbf470: 0 / 0 / 0 / 0 / 0
- private:6fbdfab7: 0 / 0 / 0 / 0 / 0
- private:725135b2: 0 / 0 / 0 / 0 / 0
- private:b4bdd94d: 0 / 0 / 0 / 0 / 0
- private:d50a6050: 0 / 0 / 0 / 0 / 0
- private:a17ae4e2: 0 / 0 / 0 / 0 / 0
- private:a8566cab: 0 / 0 / 0 / 0 / 0
- private:0d70e9a9: 0 / 0 / 0 / 0 / 0
- private:628047a6: 0 / 0 / 0 / 0 / 0
- private:5d57490c: 0 / 0 / 0 / 0 / 0
- private:0c7d4751: 0 / 0 / 0 / 0 / 0
- private:67503001: 0 / 0 / 0 / 0 / 0
- private:dbbb3b32: 0 / 0 / 0 / 0 / 0
- private:abaaa7dd: 0 / 0 / 0 / 0 / 0
- private:558c2d16: 0 / 0 / 0 / 0 / 0
- private:91fa4591: 0 / 0 / 0 / 0 / 0
- private:04117890: 0 / 0 / 0 / 0 / 0
- private:150f9389: 0 / 0 / 0 / 0 / 0
- private:a64c9611: 0 / 0 / 0 / 0 / 0
- private:0a47de6a: 0 / 0 / 0 / 0 / 0
- private:8fa0f406: 0 / 0 / 0 / 0 / 0
- private:18397c32: 0 / 0 / 0 / 0 / 0
- private:8654e44a: 0 / 0 / 0 / 0 / 0
- private:68c58cd6: 0 / 0 / 0 / 0 / 0
- private:0a9486bc: 0 / 0 / 0 / 0 / 0
- private:ce2df271: 0 / 0 / 0 / 0 / 0
- private:90683527: 0 / 0 / 0 / 0 / 0
- private:5219426b: 0 / 0 / 0 / 0 / 0
- private:54b71b64: 0 / 0 / 0 / 0 / 0
- private:09c50986: 0 / 0 / 0 / 0 / 0
- private:e2a3f892: 0 / 0 / 0 / 0 / 0
- private:6fcb8d06: 0 / 0 / 0 / 0 / 0
- private:0ffdd245: 0 / 0 / 0 / 0 / 0
- private:73c1da30: 0 / 0 / 0 / 0 / 0
- private:8283cd1e: 0 / 0 / 0 / 0 / 0
- private:a0a74a70: 0 / 0 / 0 / 0 / 0
- private:a7d344a1: 0 / 0 / 0 / 0 / 0
- private:817e133b: 0 / 0 / 0 / 0 / 0
- private:d111d998: 0 / 0 / 0 / 0 / 0
- private:6dba2a5c: 0 / 0 / 0 / 0 / 0
- private:787c63c6: 0 / 0 / 0 / 0 / 0
- private:c4450c33: 0 / 0 / 0 / 0 / 0
- private:83678c25: 0 / 0 / 0 / 0 / 0
- private:641fdf7f: 0 / 0 / 0 / 0 / 0
- private:d485ce79: 0 / 0 / 0 / 0 / 0
- private:4149a181: 0 / 0 / 0 / 0 / 0
- private:ce75fa04: 0 / 0 / 0 / 0 / 0
- private:c1e3d9f5: 0 / 0 / 0 / 0 / 0
- private:119e5578: 0 / 0 / 0 / 0 / 0
- private:4acdd7c6: 0 / 0 / 0 / 0 / 0
- private:49947757: 0 / 0 / 0 / 0 / 0
- private:1dfdb202: 0 / 0 / 0 / 0 / 0
- private:4978fd1c: 0 / 0 / 0 / 0 / 0
- private:64eb8aad: 8 / 1 / 1 / 7 / 0
- private:1e3b8be2: 1 / 1 / 1 / 2 / 0
- private:eebf006f: 0 / 0 / 0 / 0 / 0
- private:aa1bda27: 0 / 0 / 0 / 3 / 0
- private:ff011075: 23 / 3 / 3 / 1 / 0
- private:56b362ee: 15 / 1 / 1 / 0 / 0
- private:0219c49d: 1 / 0 / 0 / 0 / 0
- shubhodeep1/mailhub-site: 0 / 0 / 0 / 0 / 0
- private:fa127352: 3 / 0 / 0 / 3 / 0
- private:57126e9c: 1 / 1 / 1 / 2 / 0
- private:d2870d93: 2 / 0 / 0 / 0 / 0
- private:97b772f2: 112 / 12 / 12 / 45 / 0
- private:f9436282: 0 / 0 / 0 / 0 / 0
- **Discovery:** 130 repositories discovered, 105 audited, 25 skipped as archived, 0 excluded. None were cut by the repository cap (`truncated_by_repo_cap=0`), and the repository listing did not fall back. Discovery left no coverage gap.
- **Gaps:**
  - No cursor clamps, truncated listings or read failures in this window.
  - No earlier audit report PR is open, so no earlier window was re-read.
  - Private items are audited from metadata only.
  - Evidence gap: `scripts/orchestrate_poll_process.sh` is not in this read-only checkout, although `.github/workflows/orchestrate_poll.yml` line 1321 runs it. Statements about the stall-judge and attempt_merge paths rest on the judge comments quoted in the audit data, not on reading that file.

## Unnecessary Items
- https://github.com/shubhodeep1/coding-workflows/issues/11274 — creator shubhodeep1 via review loop of PR #11270 (`scripts/review_apply_fixes.sh` unreachable follow-up) — filed for a SECURITY-lens finding on `.github/ai/web_egress_denylist.json`, which the autofix editor cannot change (dot_directory) — the follow-up's only finding was classified `non-actionable` with `REJECTION_KIND: reviewer-wrong`, and the evidence shows `gist.github.com` already in the `suffixes` array. Planning could only end "work is already on the planning ref; nothing to implement", with no tests, so the issue sits at `ai:blocked` with auto-answer paused — AUD-002
- https://github.com/shubhodeep1/coding-workflows/issues/11294 — creator shubhodeep1 via `.github/workflows/security-audit.yml` (PR audit of #11004 at 2340e98a; the audit data records the creating automation as "person") — filed a low-severity finding that `plan_base_ci_gate.sh` is not staged on the unified support path, so the red-base hold and WIP cap are skipped in plan runs — this was a pre-existing main defect, not one PR #11004 introduced. Issue #11006 tracked the same defect, and PR #11009 fixed it on main at 2026-12-14T21:20 (activation LIVE: "`stage_support_for_phase.sh` now includes that helper in the plan phase's bundle"). Even so, #11294 was planned onto PR #11004's own branch and a person approved it at 04:52, so it duplicates #11009 and adds conflict risk to an already-capped PR — AUD-004

## Incorrectly Resolved Items
- https://github.com/shubhodeep1/coding-workflows/issues/11265 — creator shubhodeep1 via workflow-heal:shubhodeep1 — expected the heal pipeline to fix the consumer validation failure it diagnosed: the poll wrapper template forwards `OPENROUTER_MGMT_KEY`. The plan for that was sound — the plan edits `workflow-templates/ai-orchestrate-poll.yml`, which is outside the frozen heal scope. Auto-approval was withheld with `heal_scope_plan_out_of_scope`, and the owner closed the issue not planned and re-filed it by hand as #11275 (Q110 A). One clarify and one plan run were spent, plus a manual re-file — AUD-003
- https://github.com/shubhodeep1/coding-workflows/pull/11113 — creator shubhodeep1 via ai-implement — expected the GH_PAT budget changes (idle-tick backoff for the unblock scan) to merge without breaking main CI — open heal #11292 attributes the red CI on main (run 49336800990, head 6bcae048, about 7 h after this merge) to the new idle-tick gate. On a scheduled CI run the gate skips `run_unblock_scan`, so `test_unblock_scan_sweep_only_mode_runs_without_tracking_work` fails. The heal calls this "very likely but not confirmed". PR CI could not catch it, because it never runs with `GITHUB_EVENT_NAME=schedule` — https://github.com/shubhodeep1/coding-workflows/issues/11292
- https://github.com/shubhodeep1/coding-workflows/issues/11106 — creator shubhodeep1 via person — expected to close on a PR that leaves main green — it closed on PR #11113, whose idle-tick gate is the likely cause of red-main heal #11292 (see the line above) — https://github.com/shubhodeep1/coding-workflows/issues/11292
- https://github.com/shubhodeep1/coding-workflows/pull/11267 — creator shubhodeep1 via auto:web-egress-review — expected "CI and the review workflow merge it" (body), as the daily probation config update — it went through 7 review rounds, then the review-blocked judge closed it unmerged at 10:05 ("the approach needs rework", re-issued as a new issue). This was a generated 86-line report and config PR, and the audit data does not show the judge's reasoning — observation

## Blocked Items
- private:64eb8aad#316 — blocked since 2026-12-13 — stalled_pipeline:ai:security-audit — very likely the repository's permanent security-audit tracker, latched as blocked by the any-`ai:`-label rule — previous report's tier-1 plan "state peers bypass … permanent trackers count as blocked"
  - Metadata only. Same latch label and the same 08:07-08:18 update burst on 2026-12-13 as six other repositories' items: one weekly audit run touched every tracker.
- private:1e3b8be2#482 — blocked since 2026-12-13 — stalled_pipeline:ai:security-audit — permanent security-audit tracker latched as blocked — previous report's tier-1 plan "state peers bypass … permanent trackers count as blocked"
  - Metadata only; same 2026-12-13 08:xx burst.
- https://github.com/shubhodeep1/coding-workflows/pull/11004 — blocked since 2026-12-12 — label:ai:needs-human — the review sweep's 10-rounds-in-48-hours cap was reached with the head 2340e98a still unapproved. The open security finding #11294 against this head reports code that predates the PR — AUD-004
  - Review-round-cap comment at 2026-12-15T02:02 (head 2340e98a). Rollup PENDING, mergeable.
  - #11294 was planned onto this branch rather than taking main's fix (#11009) by a base sync.
- https://github.com/shubhodeep1/coding-workflows/pull/11086 — blocked since 2026-12-14 — stalled_pipeline:ai:acceptance-unmet,ai:engine-claude,ai:merge-lease-wait — final CI 49027545329 passed on 2026-12-13 and the single-issue security pass is clean (cycle 3), but the lease was never granted — AUD-001
  - Issue #11082 judges 3-5 (2026-12-12/13) chose attempt_merge each time; the PR is still parked. Heal https://github.com/shubhodeep1/coding-workflows/issues/11207 tracks the earlier resolver failures on this PR.
- https://github.com/shubhodeep1/coding-workflows/issues/11156 — blocked since 2026-12-15 — label:ai:needs-human — repair PR #11236 has been green (final CI 49166528144, review 49160636178 on 0f1b5fa) for more than a day and was never granted the lease; main stays red from the #11158 leg-4 collision — AUD-001
  - Judge attempts 3-5: attempt_merge led back to lease wait; the escalate became retrigger_review, which started no run.
  - The judges point to an `expired_unparked` / `unparked_green_spent` skip entry for 11236:0f1b5fa.
  - The stale-merge origin (#11158) is covered by the previous report's plan "A PR parked in the merge-lease queue keeps its armed GitHub auto-merge…".
- https://github.com/shubhodeep1/coding-workflows/pull/11189 — blocked since 2026-12-14 — stalled_pipeline:ai:acceptance-unmet,ai:engine-claude,ai:merge-lease-wait — green head ab738b30 (security pass clean, cycle 2) with no final CI ever dispatched, parked in the lease queue — AUD-001
  - Issue #11183 judges 3-6: attempt_merge was refused for a counted reason, and the retriggers produced no run. Duplicate candidate PR #11185 exists.
- https://github.com/shubhodeep1/coding-workflows/issues/11201 — blocked since 2026-12-14 — label:ai:needs-human — PR #11205 is green (review 49183964539 and final CI 49191051833 on 2d9f6363) and never got the lease — AUD-001
  - Judge attempts 3-7 chose attempt_merge 5 times. Attempt 8's escalate became retrigger_review, which started no run (the sweep skips lease waiters). Attempt 9 escalated.
- https://github.com/shubhodeep1/coding-workflows/issues/11207 — blocked since 2026-12-14 — stalled_pipeline:ai:awaiting-approval,ai:workflow-heal — the owner's `/approved` (2026-12-12T20:24) produced no implement progress and the issue still carries `ai:awaiting-approval`. Its source PR #11086 has since passed final CI, so the heal may be moot. The audit data does not show why implement did not run — https://github.com/shubhodeep1/coding-workflows/issues/11207
  - `internal-implement.yml` lines 22-52 accept an owner `/approved`, so the trigger itself should have fired. Same pattern as known item #11076.
- https://github.com/shubhodeep1/coding-workflows/issues/11227 — blocked since 2026-12-14 — label:ai:needs-human — its fix PR #11230 (the lease-waiter recovery) is itself stuck in the lease/final-CI deadlock: final_ci none on f0029daa — AUD-001
  - Judge attempts 3-5. The review round 49288028766 gate fail (pr_caused=1) also needs a look before merge.
- private:aa1bda27#20 — blocked since 2026-12-13 — stalled_pipeline:ai:security-audit — permanent security-audit tracker latched as blocked — previous report's tier-1 plan "state peers bypass … permanent trackers count as blocked"
  - Metadata only; same 2026-12-13 08:xx burst.
- private:aa1bda27#54 — blocked since 2026-12-14 — stalled_pipeline:ai:operator-step — an operator-step item waiting on a person; the cause is not in the metadata — observation
  - Metadata only.
- private:ff011075#640 — blocked since 2026-12-13 — stalled_pipeline:ai:security-audit — permanent security-audit tracker latched as blocked — previous report's tier-1 plan "state peers bypass … permanent trackers count as blocked"
  - Metadata only; same burst.
- private:fa127352#50 — blocked since 2026-12-13 — stalled_pipeline:ai:security-audit — permanent security-audit tracker latched as blocked — previous report's tier-1 plan "state peers bypass … permanent trackers count as blocked"
  - Metadata only; same burst.
- private:57126e9c#255 — blocked since 2026-12-13 — stalled_pipeline:ai:security-audit — permanent security-audit tracker latched as blocked — previous report's tier-1 plan "state peers bypass … permanent trackers count as blocked"
  - Metadata only; same burst.
- private:97b772f2#4572 — blocked since 2026-12-13 — stalled_pipeline:ai:security-audit — permanent security-audit tracker latched as blocked — previous report's tier-1 plan "state peers bypass … permanent trackers count as blocked"
  - Metadata only; same burst.
- private:97b772f2#6161 — blocked since 2026-12-14 — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item, which by design never enters the pipeline (`workflow-templates/ai-plan.yml` lines 28-34), latched by the any-`ai:`-label rule — AUD-006
  - Metadata only.
- private:97b772f2#6319 — blocked since 2026-12-14 — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item latched by the any-`ai:`-label rule — AUD-006
  - Metadata only.
- private:97b772f2#6330 — blocked since 2026-12-13 — stalled_label:ai:review-blocked — review-blocked PR with failing checks (rollup FAILURE, 9 review rounds); the cause is not in the metadata — observation
  - Metadata only.
- private:97b772f2#6552 — blocked since 2026-12-13 — stalled_label:ai:blocked — blocked waiting for input; the cause is not in the metadata — observation
  - Metadata only.
- private:97b772f2#6573 — blocked since 2026-12-13 — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item latched by the any-`ai:`-label rule — AUD-006
  - Metadata only.
- private:97b772f2#6574 — blocked since 2026-12-14 — label:ai:needs-human,ai:scope-blocked — held by the scope guard and handed to a person; the cause is not in the metadata — observation
  - Metadata only.
- private:97b772f2#6577 — blocked since 2026-12-13 — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item latched by the any-`ai:`-label rule — AUD-006
  - Metadata only.
- private:97b772f2#6593 — blocked since 2026-12-14 — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item latched by the any-`ai:`-label rule — AUD-006
  - Metadata only.
- private:97b772f2#6667 — blocked since 2026-12-15 — label:ai:needs-human — escalated to a person; the cause is not in the metadata — observation
  - Metadata only.
- private:97b772f2#6676 — blocked since 2026-12-15 — label:ai:needs-human — escalated to a person; the cause is not in the metadata — observation
  - Metadata only.
- https://github.com/shubhodeep1/coding-workflows/issues/11292 — blocked since 2026-12-14 — ai:awaiting-approval,ai:workflow-heal (WIP-cap hold at 21:33) — red-main heal held by `PIPELINE_WIP_CAP` (35 in flight, cap 5) because its body has no `red-main-group=` header — AUD-005
  - The header lines are fp/gen/root/source/classification/workflow only. The heal itself says the failing CI run was most likely a `schedule` event.
- https://github.com/shubhodeep1/coding-workflows/pull/11286 — blocked since 2026-12-14 — ai:acceptance-unmet,ai:engine-claude,ai:merge-lease-wait,ai:review-autofix-failed — 6 PR-caused failures, all template/live-copy parity tests for `.claude` hooks. The review editor cannot write `.claude/` live copies, so the PR waits on the designed `.claude` live-copy pre-merge operator step (`scripts/pr_checks_lib.sh` 5866-5900), and on the lease — observation
- private:d358a171#18 — blocked since 2026-02-03 (315 d) — stalled_pr:conflict — merge conflict never resolved — observation
- private:64eb8aad#744 — blocked since 2026-11-24 (21 d) — stalled_pipeline:ai:operator-step — operator step waiting on a person — observation
- private:64eb8aad#839 — blocked since 2026-12-07 (8 d) — stalled_pipeline:ai:plan-autopilot — waiting on a plan-autopilot decision — observation
- private:64eb8aad#841 — blocked since 2026-12-07 (8 d) — stalled_pipeline:ai:plan-decision — waiting on an owner decision — observation
- private:64eb8aad#842 — blocked since 2026-12-07 (8 d) — stalled_pipeline:ai:plan-decision — waiting on an owner decision — observation
- private:64eb8aad#843 — blocked since 2026-12-07 (8 d) — stalled_pipeline:ai:plan-decision — waiting on an owner decision — observation
- private:64eb8aad#844 — blocked since 2026-12-07 (8 d) — stalled_pipeline:ai:plan-decision — waiting on an owner decision — observation
- private:1e3b8be2#495 — blocked since 2026-10-29 (47 d) — stalled_pipeline:ai:operator-step — operator step waiting on a person — observation
- https://github.com/shubhodeep1/coding-workflows/issues/3576 — blocked since 2026-11-29 (16 d) — label:ai:needs-human — security audit tracker held for a person by design — observation
- https://github.com/shubhodeep1/coding-workflows/issues/10453 — blocked since 2026-12-09 (6 d) — label:ai:needs-human — project tracker escalated while its integration PR is red — observation
- https://github.com/shubhodeep1/coding-workflows/issues/10802 — blocked since 2026-12-07 (8 d) — stalled_pipeline:ai:awaiting-approval,ai:workflow-heal — counterfactual hold; a comment says #10800/#10803/#10804 superseded it, but it was never closed — https://github.com/shubhodeep1/coding-workflows/issues/10802
- https://github.com/shubhodeep1/coding-workflows/pull/10814 — blocked since 2026-12-07 (8 d) — label:ai:merge-lease-wait,ai:needs-human — the review editor sandbox cannot edit the needed `.claude/` path — observation
- https://github.com/shubhodeep1/coding-workflows/issues/10830 — blocked since 2026-12-07 (8 d) — stalled_pipeline:ai:awaiting-approval — automation-path plan hold (origin_unverified) waiting for an exact grant or `/approved` — observation
- https://github.com/shubhodeep1/coding-workflows/issues/10856 — blocked since 2026-12-12 (3 d) — label:ai:needs-human — PR #10861 is parked in the lease queue with no final CI — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/10925 — blocked since 2026-12-12 (3 d) — label:ai:needs-human — PR #11084 has no final CI and is parked in the lease queue — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/10975 — blocked since 2026-12-12 (3 d) — label:ai:needs-human — PR #10983 has no final CI and is parked — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/10978 — blocked since 2026-12-12 (3 d) — label:ai:needs-human — PR #10985 has no final CI and is parked — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/10984 — blocked since 2026-12-12 (3 d) — label:ai:needs-human — PR #10989's review failed after a resolver run, the retriggers never started and the PR is parked — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/10988 — blocked since 2026-12-12 (3 d) — label:ai:needs-human — PR #10994 has no final CI and is parked — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/10996 — blocked since 2026-12-12 (3 d) — label:ai:needs-human — PR #10999 has no final CI and is parked — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11001 — blocked since 2026-12-12 (3 d) — label:ai:needs-human — PR #11004 hit the review-round cap (see #11004 above) — AUD-004
- https://github.com/shubhodeep1/coding-workflows/issues/11002 — blocked since 2026-12-11 (4 d) — stalled_pipeline:ai:awaiting-approval,ai:priority,ai:workflow-heal — heal counterfactual hold (unverified evidence) — https://github.com/shubhodeep1/coding-workflows/issues/11002
- https://github.com/shubhodeep1/coding-workflows/issues/11003 — blocked since 2026-12-12 (3 d) — label:ai:needs-human — ai:done item whose PR is parked in the lease queue — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11040 — blocked since 2026-12-10 (5 d) — stalled_pipeline:ai:clarification,ai:engine-claude — waiting on PR #10808, which has its own open heal; #11201 was filed for the same gaps — https://github.com/shubhodeep1/coding-workflows/issues/11030
- https://github.com/shubhodeep1/coding-workflows/issues/11041 — blocked since 2026-12-12 (3 d) — label:ai:needs-human — PR #11044 is green and was never granted the lease; an unblock-wait hold is on the issue — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11057 — blocked since 2026-12-12 (3 d) — label:ai:needs-human — PR #11062 has no final CI, and attempt_merge was refused for counted reasons — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11076 — blocked since 2026-12-10 (5 d) — stalled_pipeline:ai:engine-claude — auto-approved at 17:25 on 2026-12-10, but no implement phase or PR followed; same pattern as #11207 — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11082 — blocked since 2026-12-13 (2 d) — label:ai:needs-human — PR #11086 passed final CI but is parked (see above) — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11087 — blocked since 2026-12-12 (3 d) — label:ai:needs-human — its fix PR #11091 is stuck in the deadlock it was written to fix — AUD-001
- https://github.com/shubhodeep1/coding-workflows/pull/11091 — blocked since 2026-12-12 (3 d) — stalled_pipeline:ai:acceptance-unmet,ai:merge-lease-wait — no final CI on its head; parked — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11094 — blocked since 2026-12-12 (3 d) — label:ai:needs-human — PR #11098 has no final CI and is parked — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11117 — blocked since 2026-12-12 (3 d) — label:ai:needs-human — needs a DEEP_VERIFY_FAILED line that only a future failing gate run can supply — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11120 — blocked since 2026-12-13 (2 d) — label:ai:needs-human — PR #11122 green since 2026-12-11 and never granted the lease — AUD-001
- https://github.com/shubhodeep1/coding-workflows/pull/11122 — blocked since 2026-12-12 (3 d) — stalled_pipeline:ai:acceptance-unmet,ai:merge-lease-wait — green waiter (final CI 48837308023) never granted — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11134 — blocked since 2026-12-13 (2 d) — label:ai:needs-human — PR #11140 has no final CI and is parked — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11135 — blocked since 2026-12-13 (2 d) — label:ai:needs-human — PR #11139 has no final CI and is parked — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11138 — blocked since 2026-12-13 (2 d) — label:ai:needs-human — PR #11142 has no final CI and is parked — AUD-001
- https://github.com/shubhodeep1/coding-workflows/pull/11140 — blocked since 2026-12-13 (2 d) — stalled_pipeline:ai:acceptance-unmet,ai:engine-claude,ai:merge-lease-wait — same waiter as #11134 — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11143 — blocked since 2026-12-11 (4 d) — stalled_label:ai:blocked — operator-step fix-up waiting for the same missing evidence as #11117 — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11167 — blocked since 2026-12-13 (2 d) — label:ai:needs-human — PR #11175 has no final CI and is parked — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11177 — blocked since 2026-12-13 (2 d) — label:ai:needs-human — fix PR #11178 has no final CI and is parked — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11183 — blocked since 2026-12-13 (2 d) — label:ai:needs-human — PR #11189 has no final CI and is parked — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11186 — blocked since 2026-12-13 (2 d) — label:ai:needs-human — PR #11192 has green final CI and was never granted the lease — AUD-001
- private:aa1bda27#9 — blocked since 2026-11-22 (23 d) — stalled_pipeline:ai:operator-step — operator step waiting on a person — observation
- private:fa127352#41 — blocked since 2026-11-28 (17 d) — stalled_pipeline:ai:operator-step — operator step waiting on a person — observation
- private:fa127352#79 — blocked since 2026-12-04 (11 d) — stalled_pipeline:ai:operator-step — operator step waiting on a person — observation
- private:57126e9c#268 — blocked since 2026-11-25 (20 d) — stalled_pipeline:ai:operator-step — operator step waiting on a person — observation
- private:97b772f2#6065 — blocked since 2026-12-06 (9 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item latched by the any-`ai:`-label rule — AUD-006
- private:97b772f2#6067 — blocked since 2026-12-06 (9 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6077 — blocked since 2026-12-07 (8 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6129 — blocked since 2026-12-07 (8 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6136 — blocked since 2026-12-07 (8 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6137 — blocked since 2026-12-08 (7 d) — label:ai:scope-blocked — held by the scope guard — observation
- private:97b772f2#6174 — blocked since 2026-12-08 (7 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6186 — blocked since 2026-12-08 (7 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6221 — blocked since 2026-12-12 (3 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6239 — blocked since 2026-12-09 (6 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6244 — blocked since 2026-12-10 (5 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6253 — blocked since 2026-12-09 (6 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6260 — blocked since 2026-12-09 (6 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6268 — blocked since 2026-12-09 (6 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6273 — blocked since 2026-12-10 (5 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6284 — blocked since 2026-12-11 (4 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6285 — blocked since 2026-12-11 (4 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6287 — blocked since 2026-12-11 (4 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6288 — blocked since 2026-12-11 (4 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6299 — blocked since 2026-12-11 (4 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6300 — blocked since 2026-12-10 (5 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6307 — blocked since 2026-12-11 (4 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6320 — blocked since 2026-12-11 (4 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6324 — blocked since 2026-12-11 (4 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6325 — blocked since 2026-12-10 (5 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6328 — blocked since 2026-12-11 (4 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6401 — blocked since 2026-12-11 (4 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6407 — blocked since 2026-12-11 (4 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6423 — blocked since 2026-12-11 (4 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6424 — blocked since 2026-12-11 (4 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6425 — blocked since 2026-12-11 (4 d) — stalled_pipeline:ai:awaiting-approval — waiting for plan approval — observation
- private:97b772f2#6464 — blocked since 2026-12-13 (2 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6501 — blocked since 2026-12-12 (3 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006
- private:97b772f2#6540 — blocked since 2026-12-13 (2 d) — stalled_pipeline:ai:auto-heal-source — consumer-owned auto-heal source item — AUD-006

## Fix Plans

### AUD-001: A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit
- **Root cause:** In `scripts/pr_checks_lib.sh`, any hard skip entry parks a head until the head changes (`_merge_lease_skips_hard`, lines 5045-5050). The #11224 green un-park has two gaps:
  1. It re-candidates only `expired_unparked`/`revoked_idle_unparked` entries, and only when both `ci/final` and the head-gate are `success` (comment at lines 5011-5018; `_merge_lease_green_unpark_due`, lines 5201-5223). A head whose final CI was never dispatched never qualifies.
  2. Once granted, the entry becomes `unparked_green_spent`, which "stays parked for good" (`_merge_lease_skip_release_token`, lines 5083-5088 and 5108-5114).

  No automated path then moves the head or dispatches final CI. Per the judge comments, attempt_merge stops at the lease gate before the final-CI dispatch, and retrigger_review is skipped by the sweep for lease waiters. The stall judges spend 5-9 rounds each before escalating. The PRs written to fix this (#11230, #11091) are parked in the same queue.
- **Evidence:**
  - Green with final CI, never granted: https://github.com/shubhodeep1/coding-workflows/issues/11156 (PR #11236), https://github.com/shubhodeep1/coding-workflows/issues/11201 (PR #11205), https://github.com/shubhodeep1/coding-workflows/pull/11086.
  - No final CI ever: https://github.com/shubhodeep1/coding-workflows/issues/11227 (PR #11230), https://github.com/shubhodeep1/coding-workflows/pull/11189.
  - Conflicts that built up while parked led to close_and_reissue of https://github.com/shubhodeep1/coding-workflows/pull/11204.
  - Long cycles (3-6 days in lease wait) of PRs that merged in this window: #11107, #11113, #10962, #10995, #11005, #11009, #11022, #11046.
  - About 25 known blocked coding-workflows items.
- **Change:**
  1. `scripts/pr_checks_lib.sh` `_merge_lease_green_unpark_due` (lines 5201-5223): also re-candidate a hard-parked head whose head-gate is `success` and whose `ci/final` is absent with no run in flight. For such a head, call `_pr_ensure_final_ci` (line 1840) once per head instead of granting, so the next tick sees `ci/final` and the existing green un-park applies. This is the change #11227 specifies; deliver it through PR #11230 rather than a new PR.
  2. For an `unparked_green_spent` head older than 2 × `MERGE_LEASE_MAX_HOLD_MINUTES` whose `ci/final` and head-gate are both `success`, do a base sync (the existing `_pr_base_sync_for_fresh_ci` update-branch, bound to the head SHA), at most once per head and twice per PR. The new head gets a fresh un-park budget through the normal review and final-CI path. Log `MERGE_LEASE_SPENT_HEAD_SYNC pr= head= outcome=<synced|refused|cap>`.
  3. Gate items 1-2 behind `MERGE_LEASE_WAITER_RECOVERY_ENABLED` (the name #11227 already chose; default true). Add an `agents.d/` log-prefix fragment and a `changelog.d/` fragment.
  4. Bootstrap: these fixes can only land through the lease they repair. Label #11230 `ai:priority`, which is already in `MERGE_TRAIN_PRIORITY_LABELS` (`scripts/review_merge_train.sh` line 233). If priority does not bypass a hard park, a one-time owner merge is the remaining path; record that as an operator step.
- **Tests:** `tests/test_merge_lease.py`:
  - a hard-parked head with head-gate success and no `ci/final` dispatches final CI once, and not again on the same head;
  - a spent head past 2 × max hold is base-synced once, and twice at most per PR;
  - switch `false` keeps today's park.
- **Expected saving:** About 5-9 stall-judge model calls per parked PR (more than 20 items in the last 3 audits), plus the reissue cost of conflicted waiters (#11204: 3 resolver runs and a full re-implement). Merges land days earlier.
- **Risk:** Medium. Item 2 changes the head, so it costs a review and CI cycle and can create conflicts. It is bounded per PR, and the update-branch is refused on conflict.
- **Existing tracking:** https://github.com/shubhodeep1/coding-workflows/issues/11227 (PR #11230) covers the no-`ci/final` half. https://github.com/shubhodeep1/coding-workflows/issues/11087 (PR #11091) covers the stall-side kick, and #11263 the idle revoke. All three are stuck behind this cause. Related plans: the 2026-12-13 report's final-CI E2BIG plan and the 2026-12-14 report's armed-auto-merge plan. This plan adds the spent-head exit and the bootstrap step.

### AUD-002: A security-lens finding the consolidator verified as reviewer-wrong still files a clarify→plan follow-up that can only block
- **Root cause:** `scripts/review_issue_ledger.sh` turns a `non-actionable` finding on an unreachable path into an author-side note only when its lens is not security (lines 2315-2333, which call `unreachable_lens_is_security` at lines 1777-1787). A security-lens finding whose rejection `scripts/review_reject_verify.sh` verified (`REJECTION_KIND: reviewer-wrong` with runtime-path evidence, `verified_rejections.json`) therefore opens an "unreachable" follow-up through `scripts/review_apply_fixes.sh` (marker at line 1270). Planning that issue can only end in "nothing to implement". #10993 lets `scripts/plan_nothing_to_implement_verify.sh` close a follow-up only when its cited files changed after creation, which does not apply when no change is needed. The issue then sits at `ai:blocked`, and the PR stays held.
- **Evidence:** https://github.com/shubhodeep1/coding-workflows/issues/11274. Its only finding is classified `non-actionable` / `reviewer-wrong`, the planner blocked at 08:13, and tier-1 flagged it `nonactionable_followup`.
- **Change:** Keep the security hold, because a person should confirm a security rejection (§6). Do not route the follow-up through clarify→plan:
  1. In `review_issue_ledger.sh` lines 2315-2333, when the lens is security and the block's rejection is in `verified_rejections.json` for this round, record the row with seventh field `security_verified_rejection`.
  2. In `review_apply_fixes.sh`, file the follow-up for those rows with `ai:needs-human` and no pipeline phase label, so clarify never runs. Its body asks for one confirmation: a reply `/approved` clears the PR hold.
  3. Gate it behind a new defaulted switch `REVIEW_UNREACHABLE_SECURITY_VERIFIED_ROUTE_ENABLED=true`; confirm the name is unique first.
- **Tests:** `tests/test_review_issue_ledger.py` (or the existing ledger test): a security non-actionable finding with a verified rejection gets the new field, and one without verification keeps today's path. Contract test: the follow-up gets no phase label.
- **Expected saving:** One clarify and one plan run per such follow-up, plus an `ai:blocked` item that otherwise needs a manual close.
- **Risk:** Low. The PR hold is unchanged; only the routing of the follow-up changes.
- **Existing tracking:** #10680 covered non-security findings only.

### AUD-003: A consumer-sourced workflow-heal scope can never include the `workflow-templates/` twin of the consumer's managed wrapper
- **Root cause:** In `scripts/workflow_failure_heal_intake.sh`, both scope-widening helpers return early for consumer reports:
  - `_heal_scope_suspect_paths` logs `consumer_report` at lines 3821-3823;
  - `_heal_scope_source_step_scripts` requires `SOURCE_REPO == SELF_REPO` at line 3939.

  A consumer failure caused by a re-synced managed wrapper (a `.github/workflows/ai-*.yml` copy of `workflow-templates/ai-*.yml`) therefore gets a frozen scope without the template. The plan gate then holds the correct plan with `heal_scope_plan_out_of_scope` (`.github/workflows/plan.yml` 3860-3880, 4434), and only a person can move it.
- **Evidence:** https://github.com/shubhodeep1/coding-workflows/issues/11265 (plan edits `workflow-templates/ai-orchestrate-poll.yml`; held 06:55; closed not planned and re-filed by hand as #11275). Known item https://github.com/shubhodeep1/coding-workflows/issues/10802 shows the same scope wall for consumer-sourced script defects.
- **Change:**
  1. Add `_heal_scope_consumer_template_twins` next to `_heal_scope_suspect_paths`. For a consumer report, take the consumer's verified failing run. From the consumer repository's own compare between its last green run of that workflow and the failing SHA (authenticated `files[]` metadata, never the diagnosis text), select the changed `.github/workflows/ai-*.yml` files that have a byte-identical-named `workflow-templates/` twin at the scope ref. Add at most 4 twins to the frozen scope.
  2. Gate it behind a new defaulted switch `WORKFLOW_HEAL_CONSUMER_TEMPLATE_SCOPE_ENABLED=true`. Log `HEAL_SCOPE_TEMPLATE_TWINS outcome=<added|none|skipped> count=<n>`.
  3. §14 batching: reuse the compare call pattern of `suspect-scope` (2 single-attempt GETs) and document the audited calls.
- **Tests:** `tests/test_workflow_failure_heal.py`: a consumer report whose compare lists `.github/workflows/ai-orchestrate-poll.yml` adds `workflow-templates/ai-orchestrate-poll.yml`; a non-wrapper file adds nothing; a failed read keeps today's scope; switch off adds nothing.
- **Expected saving:** One clarify and one plan run, plus a manual re-file, per consumer wrapper regression.
- **Risk:** Medium. It widens what a heal may edit, but only to template twins of files the consumer's own sync changed, as recorded in authenticated metadata.
- **Existing tracking:** The 2026-12-13 tier of heal-scope step scripts (Refs #11209) covers this repository's own reports only.

### AUD-004: A PR security audit files pre-existing base-branch code as a PR finding, and the fix is planned onto the PR branch
- **Root cause:** `.github/workflows/security-audit.yml` scopes a PR audit to the files changed in `merge-base..head` (lines 351-360). The prompt still audits "the entire checked-out repository" (`prompts/mode-security-audit.txt` lines 15-16) and has no rule separating lines the PR changed from pre-existing lines in a touched file. A finding on unchanged lines is filed against the PR with `Integration branch: <PR head ref>`, so planning targets the PR branch. That holds even when main has, or is about to get, the fix.
- **Evidence:** https://github.com/shubhodeep1/coding-workflows/issues/11294 reports `plan.yml:842` and `stage_support_for_phase.sh`. Those are the same defect as #11006, which PR #11009 fixed on main at 21:20 on 2026-12-14. #11294 was planned onto `ai/issue-11001` and approved, adding work to https://github.com/shubhodeep1/coding-workflows/pull/11004, which is already at the review-round cap.
- **Change:**
  1. In the step that files PR findings (the security-audit job's findings filer), compute whether each finding's cited line falls inside a hunk of `git diff merge-base..head` for that file, using the checkout the job already has (no API call).
  2. For out-of-hunk findings, file against the default branch (tracker path, no `Integration branch` line), deduped by the existing `ai:security-finding:<slug>` marker. Log `SECURITY_AUDIT_FINDING_ROUTE pr= slug= route=<pr|base>`.
  3. Gate it behind `SECURITY_AUDIT_PR_HUNK_ROUTING_ENABLED=true`.
- **Tests:** `tests/test_security_audit_workflow_contract.py`: an in-hunk finding is filed against the PR; an out-of-hunk finding routes to base; switch off keeps today's behaviour.
- **Expected saving:** One plan and implement cycle on a PR branch per misattributed finding, plus avoided conflicts with the main fix.
- **Risk:** Low to medium. A PR that newly makes pre-existing code reachable could be under-attributed; the base finding is still filed, so nothing is lost.
- **Existing tracking:** None found.

### AUD-005: A red-main heal raised from a non-`push` CI run gets no `red-main-group` header, so the WIP cap holds it
- **Root cause:** `red_main_group_reason` returns `not_default_branch_push` for any event other than `push` (`scripts/workflow_failure_heal.py` line 4592). The header is then not written (lines 9121-9122). The WIP-cap exemption for red-main heals keys on that header (`scripts/plan_base_ci_gate.sh` lines 473-483). A heal for a scheduled CI failure on main is therefore queued behind every in-flight PR.
- **Evidence:** https://github.com/shubhodeep1/coding-workflows/issues/11292 has headers fp/gen/root/source/classification/workflow and no `red-main-group`. It was held at 21:33 with 35 in flight against a cap of 5, and its own diagnosis says the failing CI run was most likely a `schedule` event. The audit data does not show the run's event, so confirm it from run 49336800990 before implementing.
- **Change:**
  1. Accept `schedule` (and `workflow_dispatch` on the default branch) in `red_main_group_reason`, lines 4592-4593. Keep the CI_WORKFLOW_FILES and job checks.
  2. Gate it behind `WORKFLOW_HEAL_RED_MAIN_SCHEDULE_ENABLED=true`, read through the intake env next to `WORKFLOW_HEAL_RED_MAIN_GROUPING_ENABLED` (`scripts/workflow_failure_heal_intake.sh` line 194).
  3. Alternatively, have `_pipeline_wip_cap_exempt` also exempt an `ai:workflow-heal` issue whose `workflow=` header is a CI workflow and whose `Failed on branch` is the default branch. That changes only the gate, not grouping.
- **Tests:** `tests/test_workflow_failure_heal.py`: a schedule run on main yields a key, and a PR-branch schedule run does not. `tests/test_plan_base_ci_gate.py`: a heal with the header is exempt.
- **Expected saving:** Hours of red main per scheduled-run failure while the fix waits for a WIP slot.
- **Risk:** Low. Grouping a schedule failure with a push failure of the same job merges occurrences that share a cause.
- **Existing tracking:** None. Issue #9823 introduced the push-only key.

### AUD-006: Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles
- **Root cause:**
  - In `scripts/issue_pr_audit.py`, `blocked_latch` (lines 945-970) turns any stalled `ai:*` label into `stalled_pipeline`. `ai:auto-heal-source` marks consumer items that never enter the pipeline (`workflow-templates/ai-plan.yml` lines 28-34), so about 35 items per run are listed as pipeline stalls.
  - The `duplicate_title` loop (lines 850-884) has exemptions for heal fingerprints and forward-merge overlap only. A stall-recovery `close_and_reissue` copies the title on purpose, so both the closed original and its re-issue are flagged.
- **Evidence:**
  - Latched auto-heal-source items: private:97b772f2#6161, private:97b772f2#6319, private:97b772f2#6573, private:97b772f2#6577, private:97b772f2#6593 (new), plus 29 known 97b772f2 items.
  - Re-issue pair: https://github.com/shubhodeep1/coding-workflows/issues/11203 (closed 07:51:33 with "Re-issuing with additional guidance") and https://github.com/shubhodeep1/coding-workflows/issues/11273 (created 07:51:11).
- **Change:**
  1. In `blocked_latch`, give items carrying `ai:auto-heal-source` a distinct latch `waiting_upstream:ai:auto-heal-source`. Do not latch them at all when no other `ai:` label is present. Fold this into the `TRACKER_LABELS` exclusion the previous report's tier-1 plan adds, and add `ai:security-audit` and `ai:operator-step` trackers there too.
  2. In the `duplicate_title` loop, skip a listed peer when one of the pair was closed by stall recovery with a trusted re-issue comment and the open intervals do not overlap (reuse `_forward_merge_overlap`, line 812).
  3. If `prompts/mode-issue-pr-audit.txt` lists latch kinds, update it there too.
- **Tests:** `tests/test_issue_pr_audit.py`: an open `ai:auto-heal-source` item gets no `stalled_pipeline` latch; a closed original and its re-issue with non-overlapping intervals are not flagged; two concurrent same-title issues still are.
- **Expected saving:** About 35 false blocked lines and 2 false flags per run.
- **Risk:** Low. These are advisory signals only.
- **Existing tracking:** The previous report's plan "Tier-1 audit rules: state peers bypass the AUD-007 duplicate exemptions, merged-while-parked and gate-fail merges go unflagged, and permanent trackers count as blocked" covers state peers (#11257, #11292, #11320 here) and `ai:retro`. This plan adds the two gaps it does not cover.

## Observations
- **Runner saturation and the shared GitHub Actions concurrency limit** (GitHub-side) still stretch final-CI and lease holds. The WIP cap reports 31-35 pipeline PRs in flight against a cap of 5.
- **#11207 and #11076 got an approval but no implement progress.** `internal-implement.yml` accepts the comment, so the drop happens later, and the audit data has no implement run evidence. Read the `Internal: AI Implement [issue:11207]` runs after 2026-12-12T20:24 before planning. #11207 may also be moot now that PR #11086 has passed final CI.
- **#11267's review-blocked close** gives no reason in the audit data. Generated web-egress probation PRs went through 7 full reviewer rounds; whether such config-report PRs should get the full panel is a policy question.
- **#11286 is designed to wait on an operator step:** PRs that change `workflow-templates/.claude/` hooks need a person to push the `.claude` live copies (`CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED`).
- **#11330** is an eager orchestrator project PR with an empty diff (by design); its FAILURE rollup is expected until the first wave lands.
- **Private repositories:**
  - 97b772f2 carries many `needs-human`, `scope-blocked` and `review-blocked` items (#6330, #6552, #6574, #6667, #6676) whose causes cannot be read from metadata.
  - Operator-step and plan-decision items in 64eb8aad, aa1bda27, fa127352, 57126e9c and 1e3b8be2 wait on people by design.
- **Missing context:** `scripts/orchestrate_poll_process.sh` is absent from this checkout. The stall-judge ladder (escalate_human downgraded to retrigger_review, which starts no run for lease waiters) could not be re-read here; #11087 already specifies the retrigger_review skip-reason fix.

## Clean Items
- **Counts from the audit data:**
  - `ai_implement_pr_clean`: 62
  - `auto_update_workflows_c4b4d6c63525_pr_clean`: 3
  - `generated_chore_clean`: 3
  - `human_issue_clean`: 66
  - `human_pr_clean`: 54
  - `orchestrator_issue_clean`: 14
  - `release_gate_fixture_clean`: 9
- **Sample verdicts:**
  - https://github.com/shubhodeep1/coding-workflows/issues/11310 is clean: its plan is held by the WIP cap as designed (not a heal).
  - private:64eb8aad#918, private:ff011075#1133, private:56b362ee#34, private:56b362ee#36, private:97b772f2#6652, private:97b772f2#6645, private:97b772f2#6679, private:97b772f2#6700 and private:97b772f2#6697 are clean from metadata. Note that #6652 closed with a 1-line change and `CONFLICTING` status; that is not verifiable from metadata.
  - The tier-1 rules missed no problem in the sample.
- **Reviewed — no issue:**
  - https://github.com/shubhodeep1/coding-workflows/issues/10811 — long cycle came from waiting on dependency PR #10809 in the lease queue; resolved by a merged follow-up.
  - https://github.com/shubhodeep1/coding-workflows/pull/11204 — designed close_and_reissue after 3 resolver runs changed 0 files; the conflicts built up while parked (AUD-001).
  - https://github.com/shubhodeep1/coding-workflows/issues/11203 — closed for re-issue by design; duplicate_title is a false alarm (AUD-006).
  - https://github.com/shubhodeep1/coding-workflows/issues/11273 — the re-issue; its plan correctly reuses #11212's counter reset.
  - https://github.com/shubhodeep1/coding-workflows/pull/11257 — forward-merge PR; duplicate_title comes from a state peer (previous report's tier-1 plan).
  - https://github.com/shubhodeep1/coding-workflows/pull/11107 — merged correctly; long cycle is AUD-001.
  - https://github.com/shubhodeep1/coding-workflows/issues/11043 — closed by its merged PR; label churn came from stall-judge rounds.
  - https://github.com/shubhodeep1/coding-workflows/pull/10962 — merged after 3 base syncs; activation fine.
  - https://github.com/shubhodeep1/coding-workflows/issues/10944 — closed by its merged PR.
  - https://github.com/shubhodeep1/coding-workflows/pull/10981 — port merged; changelog `10912-judge-resume-integration-cap-reset.md` states that the #11212 counter reset still runs, so it is no duplicate.
  - https://github.com/shubhodeep1/coding-workflows/pull/10995 — merged correctly; long cycle is AUD-001.
  - https://github.com/shubhodeep1/coding-workflows/issues/10993 — closed by its merged PR.
  - https://github.com/shubhodeep1/coding-workflows/pull/11005 — merged correctly; long cycle is AUD-001.
  - https://github.com/shubhodeep1/coding-workflows/pull/11009 — merged; activation LIVE.
  - https://github.com/shubhodeep1/coding-workflows/issues/11006 — closed by its merged PR.
  - https://github.com/shubhodeep1/coding-workflows/issues/11000 — closed by its merged PR.
  - https://github.com/shubhodeep1/coding-workflows/pull/11022 — merged; DORMANT only until promote-candidate catches up.
  - https://github.com/shubhodeep1/coding-workflows/issues/11016 — closed by its merged PR.
  - https://github.com/shubhodeep1/coding-workflows/pull/11046 — merged; acceptance met.
  - https://github.com/shubhodeep1/coding-workflows/issues/11045 — closed by its merged PR.
  - https://github.com/shubhodeep1/coding-workflows/pull/11320 — docs-only person PR with a fixed title (state peer).
  - https://github.com/shubhodeep1/coding-workflows/pull/11330 — eager empty project PR by design.
  - Private flagged items, metadata only, no defect evidence:
    - private:64eb8aad#229
    - private:1e3b8be2#425
    - private:ff011075#337
    - private:ff011075#1102
    - private:ff011075#1118
    - private:56b362ee#27
    - private:57126e9c#132
    - private:97b772f2#6208
    - private:97b772f2#6104
    - private:97b772f2#6367
    - private:97b772f2#6555
    - private:97b772f2#3529
    - private:97b772f2#6629
    - private:97b772f2#6635
    - private:97b772f2#6611
    - private:97b772f2#6583
    - private:97b772f2#6636
    - private:97b772f2#6677
    - private:97b772f2#6669

## Metrics Appendix

- API calls: rest=128 graphql=18 failed=0
- Items in window: 260; flagged: 49; deep-reviewed: 49; blocked: 106
- Left out at the model input size cap: new blocked 0; flagged 0; clean sample 0; known blocked 0
- Open earlier audit report PRs (window re-read): 0
- engine rc: 0
- model attempt: 1
- model cost: unavailable
- model seconds: 568
- model tokens: unavailable
