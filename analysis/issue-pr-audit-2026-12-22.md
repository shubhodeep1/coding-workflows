<!-- issue-pr-audit: window_start=2026-12-21T06:20:34Z window_end=2026-12-22T06:19:07Z run=50986204081 repos=106 -->
# Daily issue and PR audit: 2026-12-21T06:20Z to 2026-12-22T06:19Z (run 50986204081)

## Executive Summary
- 31 flagged items were deep-reviewed: 19 in coding-workflows and 12 private. Verdicts: 3 unnecessary (#11626, #11632, #11633), 1 incorrectly resolved (#11607), and 27 fine.
- 20 new blocked items, 6 of them in coding-workflows. coding-workflows has 51 blocked items in total, 45 of them carried over.
- The biggest cause by count is still the pipeline work-in-progress cap. About 40 coding-workflows plans wait at `ai:awaiting-approval`; 4 of today's 6 new ones (#11600, #11603, #11616, #11617) are only held by it, and #11608 is held by it too. The 2026-12-18 plan 1 covers it and still has not landed: on 2026-12-22 01:13 the cap held with 8 in flight against a cap of 5.
- New cause (AUD-001): the cap holds a review follow-up whose fix must land on an open PR's branch.
  - Follow-up #11608 was a one-line data fix for PR #11607. It was held one minute after its plan.
  - The PR then churned 7 review rounds and was closed as "approach needs rework", although the re-issue (#11630) says the approach was sound.
- New cause (AUD-002): the orphan sweep treats a follow-up waiting at `ai:awaiting-approval` as in flight. #11608 is still open about 21 hours after its PR closed.
- New cause (AUD-003): heal fingerprints keep the `[pr:N]` part of the run name, so one failure class gets one heal per PR. #11632 and #11633 were filed next to the open heal #11470.
- New cause (AUD-004): the "already implemented" close on implement promises a wave-completion judge, but no such judge runs for standalone issues. #11632 was closed that way with no commit and no check.
- The tier-1 audit rules still count tracker-type issues as stalled. That produced 7 private `ai:security-audit` latches (one per repository, 08:06–08:17Z on 12-20), an `ai:operator-step` latch and a new `ai:scheduled-validation-failed` latch. Earlier plans cover this and are still unapplied (`scripts/issue_pr_audit.py:967-969` latches any `ai:*` label).

## Coverage
- shubhodeep1/coding-workflows: items 113, flagged 19, deep-reviewed 19, blocked 51, read failures 0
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
- private:49947757: items 1, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:1dfdb202: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:4978fd1c: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:64eb8aad: items 21, flagged 2, deep-reviewed 2, blocked 4, read failures 0
- private:1e3b8be2: items 2, flagged 1, deep-reviewed 1, blocked 2, read failures 0
- private:eebf006f: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:aa1bda27: items 1, flagged 0, deep-reviewed 0, blocked 3, read failures 0
- private:f96a5f99: items 6, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:ff011075: items 2, flagged 1, deep-reviewed 1, blocked 2, read failures 0
- private:56b362ee: items 3, flagged 0, deep-reviewed 0, blocked 1, read failures 0
- private:0219c49d: items 0, flagged 0, deep-reviewed 0, blocked 1, read failures 0
- shubhodeep1/mailhub-site: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:fa127352: items 3, flagged 0, deep-reviewed 0, blocked 3, read failures 0
- private:57126e9c: items 2, flagged 1, deep-reviewed 1, blocked 2, read failures 0
- private:d2870d93: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:97b772f2: items 29, flagged 7, deep-reviewed 7, blocked 50, read failures 0
- private:f9436282: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- Discovery: 131 repositories discovered, 106 audited, 25 skipped as archived, 0 excluded.
  - No repository was cut by the repository cap (`truncated_by_repo_cap=0`), and the repository listing did not fall back.
- No cursor was clamped, no listing was truncated and no read failed in any repository.
- No earlier audit report PR is open, so this window re-reads none.
- Coverage gap in this audit's own reads: `scripts/orchestrate_poll_process.sh`, which tests such as `tests/test_stall_reissue_green_pr_guard.py:33` reference, is not in this checkout. Poller-side causes (stall escalation, the WIP-cap poller gate) were checked only through agents fragments and earlier reports, and no new plan here depends on that file.

## Unnecessary Items
- https://github.com/shubhodeep1/coding-workflows/issues/11633 — creator shubhodeep1 via workflow-heal:shubhodeep1 — filed when the review run on PR #11524 failed with `conflict_resolver_combined_unverified` (step "Run Codex resolver, validate, stage, commit") — the same failure class was already tracked by the open heal #11470 (PR #11449), and #11632 had been filed 15 minutes earlier for PR #11582. The locked heal scope could not hold the real fix (the pre-push gate deadline in `prepush_affected_tests.py` and `prepush_test_gate_run.sh`, per AD-1). Planning blocked with `option_not_no_work`, and a person closed it 30 minutes after it opened and re-filed the work as #11635 — AUD-003
- https://github.com/shubhodeep1/coding-workflows/issues/11632 — creator shubhodeep1 via workflow-heal:shubhodeep1 — generation-2 heal for PR #11582's `conflict_resolver_combined_unverified` failure — a duplicate of the failure class that open heal #11470 already tracks, opened because the heal key keeps `[pr:11582]`. It was then closed as "Already implemented" with an empty diff, 8 minutes after a hand `/approved`. The close comment promises a wave-completion judge, but none runs for a standalone heal, so nothing checked the claim — AUD-003; close path AUD-004
- https://github.com/shubhodeep1/coding-workflows/pull/11626 — creator shubhodeep1 via auto:web-egress-review — the daily web-egress review proposed `registry.npmjs.org` for probation — anyone can publish content on that host. Every reviewer flagged it, the PR reached the 10-round review cap (`ai:needs-human` at 16:31Z), and the owner closed it (Q192 A) and denylisted the host in #11644 — tracking link https://github.com/shubhodeep1/coding-workflows/issues/11644

## Incorrectly Resolved Items
- https://github.com/shubhodeep1/coding-workflows/pull/11607 — creator shubhodeep1 via person (interactive session PR, `ai:priority`) — expected: two test-comment rewordings and one `not_consumer_opt_in` entry for `CW_DO_OVERFLOW` land on the PR branch, then the PR merges — what happened:
  - The must-fix finding was out of the editor's reach (`.github/ai/`, `dot_directory`), so it went to follow-up #11608 with `route=pr_branch blocking=1`.
  - #11608's plan was ready at 2026-12-20T18:55Z, and the WIP cap held it at 18:56Z (20 in flight).
  - The PR stayed red (rollup FAILURE), churned 7 review rounds, and the review-blocked judge closed it on 2026-12-21T09:35Z as "the approach needs rework".
  - The re-issue #11630 says the opposite ("the approach … [is] all sound … Do not redesign") and lists the same entry as blocker 2.
  - The re-issue then needed a hand footer fix and a hand `/approved` (11:50Z), and it merged as PR #11641 on 2026-12-22T00:55Z — AUD-001

## Blocked Items
New blocked items:
- private:64eb8aad#316 — blocked since 2026-12-20T08:17:40Z — stalled_pipeline:ai:security-audit — a security-audit tracker-type label is latched as stalled (metadata only) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
  - Evidence: one of 7 `ai:security-audit` latches in 7 private repositories, all set between 08:06Z and 08:17Z on 2026-12-20. That matches a single scheduled audit touching each repository's tracker. `scripts/issue_pr_audit.py:967-969` latches any `ai:*` label.
- private:64eb8aad#326 — blocked since 2026-12-21T00:41:20Z — stalled_pipeline:ai:operator-step — the operator-step tracker label is latched as stalled (metadata only) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
  - Evidence: latched at the daily operator-step tick time (00:41Z), the same pattern as the known operator-step latches below.
- private:64eb8aad#977 — blocked since 2026-12-21T04:27:35Z — stalled_pipeline:ai:scheduled-validation-failed — the scheduled-validation status issue (one per red repository by design, README.md:211-213) is latched as a stalled pipeline (metadata only) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
  - Evidence: README.md:883 lists `ai:scheduled-validation-failed` among the labels the pipeline excludes, next to `ai:operator-step` and `ai:retro`. The earlier plan's label list should include it. The red validation itself is handled by its own fix issue (`SCHEDULED_VALIDATION_FIX_ISSUE_ENABLED`).
- private:1e3b8be2#482 — blocked since 2026-12-20T08:09:06Z — stalled_pipeline:ai:security-audit — a security-audit tracker-type label is latched as stalled (metadata only) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
  - Evidence: part of the same 08:06–08:17Z batch as private:64eb8aad#316.
- https://github.com/shubhodeep1/coding-workflows/issues/11588 — blocked since 2026-12-20T12:14:44Z — ai:awaiting-approval, ai:workflow-heal — the heal counterfactual gate withheld approval (`UNVERIFIED`) because the failing run's HTTP status and log are unavailable, and the hold never expires — tracking: https://github.com/shubhodeep1/coding-workflows/issues/11588 and analysis/issue-pr-audit-2026-12-16.md, plan 6
  - Evidence: plan at 12:00:49Z, hold marker `ai:heal-counterfactual-hold:v1 issue=11588 … result=UNVERIFIED` at 12:02:04Z. The evidence bundle reports `logs_unavailable`, so the "add evidence and re-plan" path cannot succeed without a person.
- https://github.com/shubhodeep1/coding-workflows/issues/11600 — blocked since 2026-12-20T18:33:34Z — ai:awaiting-approval, ai:ci-budget — plan ready, held first by the red-base hold (heal #11601) and then by the WIP cap (20 in flight, cap 5) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
  - Evidence: hold markers `ai:red-base-approval-hold:v1 heal=11601` (15:48Z) and `ai:pipeline-wip-cap-hold:v1` (18:33Z). The plan measured the file at 383,879 bytes, not the 422,454 the issue states. #11674, approved 2026-12-22, also edits `test-and-mark-stable.yml`, so the plan may need a re-check against main when it is released.
- https://github.com/shubhodeep1/coding-workflows/issues/11603 — blocked since 2026-12-20T18:33:39Z — ai:awaiting-approval, ai:ci-budget — plan ready, held by the red-base hold and then by the WIP cap (20 in flight, cap 5) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
  - Evidence: plan at 16:00:59Z, red-base hold at 16:02:29Z, WIP-cap hold at 18:33:38Z.
- https://github.com/shubhodeep1/coding-workflows/issues/11608 — blocked since 2026-12-20T19:08:11Z — ai:awaiting-approval — the WIP cap held a PR-branch follow-up that opens no new PR, and after its parent PR #11607 closed unmerged the orphan sweep counted it as in flight, so it is never closed — AUD-001, AUD-002
  - Evidence: plan at 18:55:22Z, WIP-cap hold at 18:56:56Z. The parent PR #11607 closed 2026-12-21T09:35Z; the same fix was delivered through #11630 / PR #11641 (merged 2026-12-22T00:55Z). The issue is still open at the end of the window.
- https://github.com/shubhodeep1/coding-workflows/issues/11616 — blocked since 2026-12-21T01:46:15Z — ai:awaiting-approval — plan ready (gaps 1 and 3; gap 2 deferred to the scaler sync), held by the WIP cap (19 in flight, cap 5) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
  - Evidence: plan at 01:38:49Z, WIP-cap hold at 01:39:54Z.
- https://github.com/shubhodeep1/coding-workflows/issues/11617 — blocked since 2026-12-21T02:52:19Z — ai:awaiting-approval — plan ready (a README-only fix), held by the WIP cap (18 in flight, cap 5) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
  - Evidence: plan at 02:33:31Z, WIP-cap hold at 02:34:55Z.
- private:aa1bda27#20 — blocked since 2026-12-20T08:06:39Z — stalled_pipeline:ai:security-audit — a security-audit tracker-type label is latched as stalled (metadata only) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
  - Evidence: part of the same 08:06–08:17Z batch.
- private:ff011075#640 — blocked since 2026-12-20T08:11:03Z — stalled_pipeline:ai:security-audit — a security-audit tracker-type label is latched as stalled (metadata only) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
  - Evidence: part of the same batch.
- private:fa127352#50 — blocked since 2026-12-20T08:10:20Z — stalled_pipeline:ai:security-audit — a security-audit tracker-type label is latched as stalled (metadata only) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
  - Evidence: part of the same batch.
- private:57126e9c#255 — blocked since 2026-12-20T08:12:16Z — stalled_pipeline:ai:security-audit — a security-audit tracker-type label is latched as stalled (metadata only) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
  - Evidence: part of the same batch.
- private:97b772f2#4572 — blocked since 2026-12-20T08:14:50Z — stalled_pipeline:ai:security-audit — a security-audit tracker-type label is latched as stalled (metadata only) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
  - Evidence: part of the same batch.
- private:97b772f2#6300 — blocked since 2026-12-20T16:40:06Z — stalled_pipeline:ai:auto-heal-source — a consumer auto-heal source issue is latched by the tier-1 rule (metadata only) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
  - Evidence: one of about 40 `ai:auto-heal-source` latches in this repository; the label is the consumer's own auto-heal intake marker.
- private:97b772f2#6722 — blocked since 2026-12-21T00:43:58Z — stalled_pipeline:ai:auto-heal-source — a consumer auto-heal source issue is latched by the tier-1 rule (metadata only) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
  - Evidence: latched at the 00:4xZ daily tick, like #6868.
- private:97b772f2#6788 — blocked since 2026-12-19T04:20:21Z — stalled_pr:conflict — open PR conflicting with its base after 6 review rounds; the cause is not determinable from metadata — observation
  - Evidence: mergeable=CONFLICTING, rollup=PENDING, additions 6,456 over 30 files. Whether the conflict resolver ran is not in the metadata.
- private:97b772f2#6868 — blocked since 2026-12-21T00:43:59Z — stalled_pipeline:ai:auto-heal-source — a consumer auto-heal source issue is latched by the tier-1 rule (metadata only) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
  - Evidence: same tick as #6722.
- private:97b772f2#6883 — blocked since 2026-12-20T11:38:23Z — stalled_pipeline:ai:auto-heal-source — a consumer auto-heal source issue is latched by the tier-1 rule (metadata only) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
  - Evidence: metadata only.

Known blocked items (age as of 2026-12-22):
- private:d358a171#18 — blocked since 2026-02-03 — stalled_pr:conflict — long-standing conflicting PR, age 322 days — observation
- private:64eb8aad#839 — blocked since 2026-12-07 — stalled_pipeline:ai:plan-autopilot — age 15 days, cause not in metadata — observation
- private:1e3b8be2#495 — blocked since 2026-12-20 — stalled_pipeline:ai:operator-step — operator-step tracker latched, age 2 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- https://github.com/shubhodeep1/coding-workflows/issues/3576 — blocked since 2026-11-29 — label:ai:needs-human, ai:security-audit — security audit tracker, open by design, age 23 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- https://github.com/shubhodeep1/coding-workflows/issues/10453 — blocked since 2026-12-09 — label:ai:needs-human — audit-act project parked on phase 7 PR #11297 (conflict), age 13 days — observation
- https://github.com/shubhodeep1/coding-workflows/issues/10830 — blocked since 2026-12-07 — stalled_pipeline:ai:awaiting-approval — automation-path hold (`origin_unverified`), age 15 days — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11003 — blocked since 2026-12-12 — label:ai:needs-human — PR #11008 stranded as a lease waiter, age 10 days — tracking: analysis/issue-pr-audit-2026-12-17.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11076 — blocked since 2026-12-10 — stalled_pipeline:ai:engine-claude — auto-approved 2026-12-10 17:25 with no phase label and no later progress, age 12 days — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11118 — blocked since 2026-12-14 — stalled_pipeline:ai:awaiting-approval,ai:workflow-heal — `heal_scope_plan_out_of_scope`, then the WIP cap, age 8 days — https://github.com/shubhodeep1/coding-workflows/issues/11118
- https://github.com/shubhodeep1/coding-workflows/issues/11207 — blocked since 2026-12-14 — stalled_pipeline:ai:awaiting-approval,ai:workflow-heal — WIP-cap hold despite the owner's `/approved` on 2026-12-12, age 8 days — https://github.com/shubhodeep1/coding-workflows/issues/11207
- https://github.com/shubhodeep1/coding-workflows/issues/11239 — blocked since 2026-12-15 — label:ai:needs-human — PR #11240 stranded as a lease waiter with no final CI, age 7 days — tracking: analysis/issue-pr-audit-2026-12-17.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11279 — blocked since 2026-12-14 — stalled_pipeline:ai:awaiting-approval — `/approved` posted 2026-12-14 12:39 but the phase never moved, age 8 days — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11296 — blocked since 2026-12-15 — label:ai:needs-human — phase 7 PR #11297 conflicting on a red integration branch, age 7 days — observation
- https://github.com/shubhodeep1/coding-workflows/pull/11297 — blocked since 2026-12-15 — stalled_pr:conflict — integration-branch conflict, age 7 days — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11298 — blocked since 2026-12-14 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold, age 8 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11310 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold, age 7 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11311 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold, age 7 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11312 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold, age 7 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11319 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold, age 7 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11323 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold, age 7 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11334 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval,ai:ci-budget — WIP-cap hold, age 7 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11335 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold, age 7 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11336 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold, age 7 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11339 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold, age 7 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11340 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold, age 7 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11348 — blocked since 2026-12-16 — stalled_pipeline:ai:awaiting-approval — WIP-cap hold, age 6 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11369 — blocked since 2026-12-16 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold, age 6 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11394 — blocked since 2026-12-16 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold, age 6 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11398 — blocked since 2026-12-16 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold, age 6 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11403 — blocked since 2026-12-17 — stalled_pipeline:ai:awaiting-approval — WIP-cap hold, age 5 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11411 — blocked since 2026-12-16 — stalled_pipeline:ai:awaiting-approval — WIP-cap hold, age 6 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11430 — blocked since 2026-12-17 — stalled_pipeline:ai:awaiting-approval — WIP-cap hold, age 5 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11432 — blocked since 2026-12-17 — stalled_pipeline:ai:awaiting-approval — WIP-cap hold, age 5 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11434 — blocked since 2026-12-17 — stalled_pipeline:ai:awaiting-approval — WIP-cap hold, age 5 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11436 — blocked since 2026-12-17 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold, age 5 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11452 — blocked since 2026-12-17 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold, age 5 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11456 — blocked since 2026-12-17 — stalled_pipeline:ai:awaiting-approval — WIP-cap hold, age 5 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11459 — blocked since 2026-12-17 — stalled_pipeline:ai:awaiting-approval,ai:workflow-heal — counterfactual hold (`UNVERIFIED`, per-reviewer logs missing), age 5 days — https://github.com/shubhodeep1/coding-workflows/issues/11459 and analysis/issue-pr-audit-2026-12-16.md, plan 6
- https://github.com/shubhodeep1/coding-workflows/issues/11460 — blocked since 2026-12-17 — stalled_pipeline:ai:awaiting-approval,ai:ci-budget — WIP-cap hold, age 5 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11462 — blocked since 2026-12-17 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold, age 5 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11463 — blocked since 2026-12-18 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold (this is the fix for held heals filling the heal budget), age 4 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11464 — blocked since 2026-12-18 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold, age 4 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11495 — blocked since 2026-12-18 — stalled_pipeline:ai:awaiting-approval — red-base hold, then the WIP cap, age 4 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11501 — blocked since 2026-12-19 — stalled_pipeline:ai:awaiting-approval,ai:ci-budget — red-base hold, then the WIP cap, age 3 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11528 — blocked since 2026-12-19 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold, age 3 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11531 — blocked since 2026-12-19 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold, age 3 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11532 — blocked since 2026-12-19 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — WIP-cap hold, age 3 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11542 — blocked since 2026-12-19 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — security-filter change that needs the owner's approval by design; the WIP cap also holds it; age 3 days — observation
- private:aa1bda27#9 — blocked since 2026-11-22 — stalled_pipeline:ai:operator-step — operator-step tracker latched, age 30 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:aa1bda27#54 — blocked since 2026-12-14 — stalled_pipeline:ai:operator-step — operator-step tracker latched, age 8 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:ff011075#1118 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval — awaiting approval, age 7 days, cause not in metadata — observation
- private:56b362ee#53 — blocked since 2026-12-20 — stalled_pipeline:ai:operator-step — operator-step tracker latched, age 2 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:0219c49d#19 — blocked since 2026-12-18 — stalled_pipeline:ai:operator-step — operator-step tracker latched, age 4 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:fa127352#41 — blocked since 2026-11-28 — stalled_pipeline:ai:operator-step — operator-step tracker latched, age 24 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:fa127352#79 — blocked since 2026-12-04 — stalled_pipeline:ai:operator-step — operator-step tracker latched, age 18 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:57126e9c#268 — blocked since 2026-12-20 — stalled_pipeline:ai:operator-step — operator-step tracker latched, age 2 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6065 — blocked since 2026-12-06 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 16 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6067 — blocked since 2026-12-06 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 16 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6077 — blocked since 2026-12-07 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 15 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6129 — blocked since 2026-12-07 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 15 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6136 — blocked since 2026-12-07 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 15 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6137 — blocked since 2026-12-08 — label:ai:scope-blocked — scope-blocked, age 14 days, cause not in metadata — observation
- private:97b772f2#6161 — blocked since 2026-12-14 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 8 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6221 — blocked since 2026-12-12 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 10 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6244 — blocked since 2026-12-10 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 12 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6260 — blocked since 2026-12-09 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 13 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6273 — blocked since 2026-12-10 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 12 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6284 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 11 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6285 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 11 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6287 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 11 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6288 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 11 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6299 — blocked since 2026-12-18 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 4 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6307 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 11 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6319 — blocked since 2026-12-19 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 3 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6320 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 11 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6324 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 11 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6325 — blocked since 2026-12-10 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 12 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6328 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 11 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6401 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 11 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6407 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 11 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6423 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 11 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6424 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 11 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6425 — blocked since 2026-12-11 — stalled_pipeline:ai:awaiting-approval — awaiting approval, age 11 days, cause not in metadata — observation
- private:97b772f2#6511 — blocked since 2026-12-15 — stalled_pipeline:ai:plan-autopilot — age 7 days, cause not in metadata — observation
- private:97b772f2#6515 — blocked since 2026-12-15 — stalled_pipeline:ai:plan-decision — waiting on a plan decision, age 7 days, cause not in metadata — observation
- private:97b772f2#6540 — blocked since 2026-12-13 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 9 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6577 — blocked since 2026-12-13 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 9 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6589 — blocked since 2026-12-15 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 7 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6593 — blocked since 2026-12-14 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 8 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6745 — blocked since 2026-12-16 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 6 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6751 — blocked since 2026-12-16 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 6 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6761 — blocked since 2026-12-18 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 4 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6778 — blocked since 2026-12-17 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 5 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6789 — blocked since 2026-12-17 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 5 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6793 — blocked since 2026-12-19 — stalled_pr:conflict — open PR with a merge conflict, cause not determinable from metadata, age 3 days — observation
- private:97b772f2#6817 — blocked since 2026-12-18 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 4 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6843 — blocked since 2026-12-20 — label:ai:needs-human — escalated to a person, cause not determinable from metadata, age 2 days — observation
- private:97b772f2#6850 — blocked since 2026-12-19 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 3 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6853 — blocked since 2026-12-20 — label:ai:needs-human — escalated to a person, cause not determinable from metadata, age 2 days — observation
- private:97b772f2#6867 — blocked since 2026-12-20 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 2 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7

## Fix Plans

### AUD-001: The WIP cap holds a review follow-up that must land on an open PR's branch, so that PR's blocking fix never arrives
**Root cause:**
- `pipeline_wip_cap_hold_check` in `scripts/plan_base_ci_gate.sh` exempts a security-audit follow-up of an open PR (#11356: `_pipeline_wip_cap_security_followup` at lines 584-624, called at 876-882). It has no matching exemption for the review loop's "Review findings the autofix editor cannot reach" follow-ups routed to the PR branch.
- Those follow-ups carry `<!-- AI_REVIEW_UNREACHABLE_ROUTE pr=<n> route=pr_branch blocking=<m> -->`, written at `scripts/review_apply_fixes.sh:1374`. They open no new PR and finish work already in flight.
- The in-flight set only contains `ai/issue-<N>` heads (lines 644-646), so such a follow-up is never `already_in_flight`. It is held whenever the cap is reached (lines 894-898), or queued behind older holds (lines 899-917).

**Evidence:**
- https://github.com/shubhodeep1/coding-workflows/issues/11608: plan at 2026-12-20T18:55:22Z, WIP-cap hold at 18:56:56Z, and a second blocking finding at 19:05Z.
- https://github.com/shubhodeep1/coding-workflows/pull/11607: rollup FAILURE on exactly that test, 7 review rounds, closed by the review-blocked judge on 2026-12-21T09:35Z as "approach needs rework".
- https://github.com/shubhodeep1/coding-workflows/issues/11630: says the approach was sound and repeats the same fix as blocker 2. It needed a hand footer fix and a hand `/approved`, and merged via https://github.com/shubhodeep1/coding-workflows/pull/11641.

**Change:**
- In `scripts/plan_base_ci_gate.sh`, add `_pipeline_wip_cap_unreachable_followup <labels_json> <issue_body>` next to lines 584-624. Check first that the name is unused. It returns 0 only when all of these hold:
  - the body has exactly one `AI_REVIEW_UNREACHABLE_ROUTE` line matching an anchored regex;
  - `route=pr_branch` and `blocking` ≥ 1;
  - the trailing `<!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr=<n> -->` marker (`review_apply_fixes.sh:1406`) names the same `<n>`;
  - `<n>` is in `PIPELINE_WIP_OPEN_PR_CACHE` (fail closed when that cache is unset, as in line 600).
- Call it right after the security check (lines 876-882) with the new reason `unreachable_followup_of_in_flight_pr`, logged as `pass`.
- Add the new reason token to the `PIPELINE_WIP_CAP` registry through a new `agents.d/<issue>-wip-cap-unreachable-followup.md` fragment. Do not edit the agents file directly.

**Tests:** `tests/test_plan_base_ci_gate.py`:
- a `blocking=1` `pr_branch` follow-up of an open PR passes at the cap;
- `blocking=0`, any other route, a closed parent PR, a duplicate route line and mismatched PR numbers are each still held;
- the security-follow-up cases are unchanged.

**Expected saving:** one review-blocked close and re-issue cycle per occurrence. Here that was about 7 review rounds, a re-issue plan and implement, a fresh security pass and final CI, and roughly 15 hours of delay. It also saves the hand edits the re-issue needed.

**Risk:**
- Low. The cap can be exceeded by the number of open PRs that have a blocking follow-up; each one finishes existing work.
- The body is untrusted, so it is only matched against anchored patterns. As the code comments at lines 590-591 note, the cap is a throughput control, not an authorization boundary.

**Existing tracking:** none. It is the analogue of the merged #11356 exemption. The separate cap-counting defect is in analysis/issue-pr-audit-2026-12-18.md, plan 1.

### AUD-002: The orphan sweep treats a review follow-up waiting at `ai:awaiting-approval` as in flight, so it is never closed after its PR closes unmerged
**Root cause:**
- Rule 2 of `sweep_select` in `scripts/orphan_fixup_close.py` skips a findings issue as `in_flight` unless its labels are a subset of `FINDINGS_IDLE_LABELS` (lines 446-448).
- That set is defined at lines 169-170: blocked, waiting-on-dependency, needs-human, scope-blocked and unblock-closed. It does not include `ai:awaiting-approval`.
- So a follow-up whose plan is parked (by the WIP cap, a counterfactual hold or an automation-path hold) never reaches the `findings_parent_closed` close at lines 476-481.
- A parked follow-up also stays in the WIP-cap FIFO queue, where `queue_waiting` counts it ahead of newer plans (`scripts/plan_base_ci_gate.sh:899-917`).

**Evidence:** https://github.com/shubhodeep1/coding-workflows/issues/11608 has only the `ai:awaiting-approval` label. Its parent PR #11607 closed unmerged at 2026-12-21T09:35Z, and the issue is still open about 21 hours later. Its fix was delivered through #11630 / PR #11641.

**Change:**
- In `scripts/orphan_fixup_close.py` `sweep_select`, keep the `in_flight` skip for the merged-parent reroute branch.
- For the closed-unmerged branch, accept `FINDINGS_IDLE_LABELS` plus `ai:awaiting-approval` (no implement has started). Keep rejecting `ai:implementing`, `ai:done` and any linked PR; the existing `timeline-check` with `--require-no-linked-pr` still guards the close.
- Update the docstring at lines 83-96 to match.

**Tests:** `tests/test_orphan_fixup_close.py`:
- an `ai:awaiting-approval` findings issue whose parent closed unmerged past the grace period gets `close_not_planned`;
- the same issue with a merged parent is still skipped as `in_flight`;
- `ai:implementing` is still skipped.

**Expected saving:** stale follow-ups leave the blocked list and the WIP queue automatically. Here that is one item, plus a WIP queue slot it holds ahead of newer plans.

**Risk:** Low. Note that `tests/test_orphan_fixup_close.py::test_sweep_fails_closed_on_failed_reads_and_failed_close` is reported failing on the merge-base in the pre-push sections of PR #11565 and PR #11395. Check the suite state first.

**Existing tracking:** none.

### AUD-003: Heal fingerprints and cause keys keep the `[pr:N]` / `[issue:N]` run-name suffix, so one failure class opens a separate heal for every PR
**Root cause:**
- `fingerprint()` and `cause_key()` in `scripts/workflow_failure_heal.py` (lines 4564-4589) strip only `_CYCLE_RUN_NAME_SUFFIX_RE` (`[cycle:N]`, line 810) from the run name.
- The intake passes the full run name (`FIRST_WORKFLOW_NAME`, for example `Internal: AI Review & Autofix [pr:11524]`) to both: `scripts/workflow_failure_heal_intake.sh:2614` and `:2686-2698`.
- So identical failures on different PRs get different fingerprints and cause keys. The intake's `cause_match` duplicate check (line 3480) and the orphan sweep's `heal_superseded` fingerprint match can never join them.

**Evidence:**
- https://github.com/shubhodeep1/coding-workflows/issues/11632 (`[pr:11582]`) and https://github.com/shubhodeep1/coding-workflows/issues/11633 (`[pr:11524]`) were filed 15 minutes apart. Both have the same reason, `conflict_resolver_combined_unverified`, and the same step, "Run Codex resolver, validate, stage, commit".
- Open heal https://github.com/shubhodeep1/coding-workflows/issues/11470 (`[pr:11449]`) already tracks that class.
- #11633 was closed by hand and re-filed as #11635. #11632 was closed as a no-op.
- Open heal #11588 shows the same suffix shape for issues (`AI Plan [issue:6882]`).

**Change:**
- In `scripts/workflow_failure_heal.py`, add a new uniquely named regex, for example `_ITEM_RUN_NAME_SUFFIX_RE = re.compile(r"\s*\[(?:pr|issue|tracking):[0-9]+\]\s*$", re.IGNORECASE)`.
- Apply it after the cycle strip in both `fingerprint()` and `cause_key()`.
- Keep the `workflow-failure-heal:source=` header and the per-head identical-failure cap unchanged.
- If a switch is wanted, give it a default in the helper itself (CLAUDE.md §8).

**Tests:** `tests/test_workflow_failure_heal.py`:
- the same workflow, step and signature with `[pr:1]` and `[pr:2]` give one fingerprint and one cause key;
- `[cycle:N]` behaviour is unchanged;
- different failing steps still differ.

**Expected saving:** one clarify, clarify-respond and plan run per duplicate heal; this window had two, plus one hand close and re-file. It also frees heal budget slots (`max_open_issues`).

**Risk:**
- Medium-low. Reports from different PRs now share a lineage, so the generation cap (3) is reached sooner. A PR-specific defect will append to the existing heal instead of opening a new one.
- Heals that are already open keep their old fingerprint, so the first matching report after the change may still open one more heal.

**Existing tracking:** related to analysis/issue-pr-audit-2026-12-21.md, plan 4 (a run-state token in release-gate error signatures). That plan targets a different input (the signature, not the run name).

### AUD-004: The implement "already implemented" close promises a wave-completion judge that never runs for standalone issues, so the claim goes unchecked
**Root cause:**
- Guard 0 in `.github/workflows/implement.yml` (lines 3989-4016) closes any issue with `ai:closed` when the model says the work is already present and the worktree delta is empty.
- Its comment says "The wave-completion judge will verify and re-open this issue". That judge only exists for orchestrator sub-issues. A standalone issue or heal gets no check.
- The ancestor no-op cap close at line 4158 makes the same promise.

**Evidence:** https://github.com/shubhodeep1/coding-workflows/issues/11632, a standalone `ai:workflow-heal`:
- the owner posted `/approved` at 2026-12-22T01:02:20Z;
- it was closed at 01:10:24Z with no commit (run 50940794868);
- for the same failure class, #11633's AD-1 states the fix lies outside a heal's locked scope, so "already present" is not established.

**Change:**
- In the Guard 0 branch of `.github/workflows/implement.yml`, when the issue lacks `ai:orchestrator-managed`, run the existing nothing-to-implement verification (`scripts/plan_nothing_to_implement_verify.sh`) on the approved plan's `ACCEPTANCE:` tests before closing. Its interface needs confirming at implementation time.
- Close only when the verification passes; that path already posts `ai:implement-success-noop:v1`.
- Otherwise leave the issue open with `ai:blocked` and reason `noop_unverified`. `scripts/unblock_judge.sh:1363-1378` already reads that marker.
- Change the comment text on the standalone path so it does not name the wave-completion judge. Leave the orchestrator path's text unchanged.
- Move the body into a script if the workflow grows. `implement.yml` must stay under the 480,000-byte guard.

**Tests:** `tests/test_implement_post_codex_recovery.py`:
- a standalone no-op whose verification fails stays open with `ai:blocked`;
- a standalone no-op that passes closes as today;
- an orchestrator-managed no-op is unchanged.

**Expected saving:** prevents needed fixes, especially heals, from being closed unverified. The cost is one verification run per standalone no-op.

**Risk:** Low to medium. Some correct no-ops will now need the unblock judge before they close.

**Existing tracking:** none.

## Observations
- The trigger for #11588 was GitHub returning non-JSON bodies on `repos/…/pulls` for 16 seconds while the timeline call in the same step succeeded. That part is a GitHub-side fault; the heal tracks making `plan.yml` more robust to it.
- PR #11621 was graded DORMANT because the deployed runner scaler ran from `hotfix/runner-scaler-live`, which main did not yet have. Gap 2 of #11616 is deferred to the scaler sync for the same reason. #11669 now records the sync on main, so this is an operational deployment matter.
- The pre-push test gate times out on large selections. PR bodies show "Unverified" counts of 151 (#11524), 279 (#11641) and 65 (#11395), mostly `timeout`. This drives the `ai:acceptance-unmet` labels and review churn on several merged PRs. It is tracked by #11635, re-filed from #11633; its state is not in the evidence.
- Pre-push "inherited failures" list tests failing on the merge-base that CI passes. Examples: `tests/test_review_rb_judge_label_propagation.py`, with 14 failures in #11565 and #11672, and the dependency-missing `jinja2` failures in #11641. This points to differences between the pre-push sandbox and CI, not to red main; the cause is not in the evidence.
- The web-egress review has proposed a host anyone can publish to twice: `github.com` in #11267 and `registry.npmjs.org` in #11626.
  - `gate_host` (`scripts/web_egress_allowlist_review.py:524-542`) checks only the denylist, the registrable domain, the Tranco rank and the domain age.
  - The owner is handling this through denylist entries (#11644), so no plan is made here. A third occurrence would justify a gate change.
- #11331: the stall escalation at 19:29Z on 12-21 added `ai:needs-human` while linked PR #11395 already carried `ai:final-ci-merge-pending`, and a person had to undo it. The PR also carried `ai:acceptance-unmet`, which analysis/issue-pr-audit-2026-12-18.md plan 6 covers. The poller source is not in this checkout, so the cause is not confirmed.
- #11691: the late-comment re-plan `/answer` at 04:25Z started no plan run until stall recovery re-triggered it at 06:19Z. The cause is not visible (possibly a runner queue); watch for a repeat.
- The private `ai:auto-heal-source` items belong to that consumer's own auto-heal intake. Their workload is outside this repository's automation; only the audit latch is in scope (tracked above).
- #11683 and private:97b772f2#6915 are eagerly created orchestrator integration PRs with an empty diff. #11683's rollup FAILURE on an empty diff means a check failed regardless of the project's content; which check is not in the evidence.

## Clean Items
Counts from the audit data:
- `ai_implement_pr_clean`: 41
- `auto_restore_managed_workflows_pr_clean`: 1
- `auto_update_workflows_c4f990474623_pr_clean`: 5
- `generated_chore_clean`: 5
- `human_issue_clean`: 38
- `human_pr_clean`: 25
- `orchestrator_issue_clean`: 18
- `release_gate_fixture_clean`: 18
- `workflow_heal_shubhodeep1_issue_clean`: 1

Sample verdicts:
- https://github.com/shubhodeep1/coding-workflows/pull/11625 — clean: the audit report PR merged with activation LIVE.
- https://github.com/shubhodeep1/coding-workflows/issues/11658 — clean so far: the plan is ready and the WIP cap holds it (11 in flight). It is younger than the stall threshold, and the 2026-12-18 plan 1 covers the cap.
- https://github.com/shubhodeep1/coding-workflows/issues/11669 — clean so far: same WIP-cap hold (8 in flight).
- https://github.com/shubhodeep1/coding-workflows/pull/11672 — clean: open, lease-waiting, security pass clean.
- https://github.com/shubhodeep1/coding-workflows/issues/11691 — clean: planning re-triggered (see Observations).
- https://github.com/shubhodeep1/coding-workflows/issues/11681 — clean: orchestrator-managed, auto-approved.
- https://github.com/shubhodeep1/coding-workflows/pull/11695 — clean: merged with the pre-push gate passing.
- https://github.com/shubhodeep1/coding-workflows/pull/11692 — clean: open, partial delivery with declared deferred scope.
- private:64eb8aad#980 and private:64eb8aad#992 — clean (metadata only).
- The tier-1 rules missed no problem in the sample. The tracker-latch defect in the tier-1 blocked rule is already planned (analysis/issue-pr-audit-2026-12-18.md, plan 7); that plan's label list should also cover `ai:scheduled-validation-failed`.

Reviewed — no issue:
- https://github.com/shubhodeep1/coding-workflows/pull/11621 — `follow_up_fix` reflects the expected scaler-side activation gap (DORMANT); the workflow change is correct.
- https://github.com/shubhodeep1/coding-workflows/pull/11523 — 7 rounds over 2 days, then a merge-base sync and a CI-only merge; merged green.
- https://github.com/shubhodeep1/coding-workflows/issues/11040 — rightly closed as not planned: superseded by #11201 / PR #11205, matching clarify's recommended option.
- https://github.com/shubhodeep1/coding-workflows/pull/11520 — merged after a clean security pass.
- https://github.com/shubhodeep1/coding-workflows/pull/11565 — the shellcheck failure found at pre-push was resolved before the merge (rollup SUCCESS).
- https://github.com/shubhodeep1/coding-workflows/pull/11261 — orchestrator project #11258's final PR; validation succeeded.
- https://github.com/shubhodeep1/coding-workflows/issues/11258 — 4 waves delivered, closed `ai:validated`.
- https://github.com/shubhodeep1/coding-workflows/pull/11524 — merged. Churn came from pre-push timeouts (#11635) and the resolver failure behind heal #11633.
- https://github.com/shubhodeep1/coding-workflows/pull/11395 — merged after 17 rounds, a lease-conflict release and a rate-limited security-pass hold that resolved itself.
- https://github.com/shubhodeep1/coding-workflows/issues/11331 — closed by its PR merge. The stale escalation is noted under Observations.
- https://github.com/shubhodeep1/coding-workflows/pull/11641 — merged; the re-issue of #11607 delivered.
- https://github.com/shubhodeep1/coding-workflows/issues/11630 — closed `ai:merged` (`label_churn` came from the re-issue footer repair).
- https://github.com/shubhodeep1/coding-workflows/pull/11683 — eager integration PR, empty by design.
- https://github.com/shubhodeep1/coding-workflows/issues/11465 — delivered by PR #11638, `ai:verify-pending` at close.
- https://github.com/shubhodeep1/coding-workflows/issues/11674 — moving: auto-approved and implementing.
- private:64eb8aad#229, private:1e3b8be2#425, private:ff011075#337, private:57126e9c#132, private:97b772f2#3529 — reopened and closed completed, metadata only. The same signal in five repositories suggests a recurring tracker-type issue, but it cannot be confirmed.
- private:64eb8aad#986 — closed not planned, metadata only.
- private:97b772f2#6900, private:97b772f2#6898, private:97b772f2#6906, private:97b772f2#6464, private:97b772f2#6913 — merged or closed with rollup SUCCESS or PENDING, metadata only; the signals cannot be confirmed.
- private:97b772f2#6915 — open PR with an empty diff (`noop`), metadata only; it matches an eager integration PR.

## Metrics Appendix

- API calls: rest=133 graphql=15 failed=2
- Items in window: 183; flagged: 31; deep-reviewed: 31; blocked: 120
- Left out at the model input size cap: new blocked 0; flagged 0; clean sample 0; known blocked 0
- Open earlier audit report PRs (window re-read): 0
- engine rc: 0
- model attempt: 1
- model cost: unavailable
- model seconds: 659
- model tokens: unavailable
