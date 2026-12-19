<!-- issue-pr-audit: window_start=2026-12-16T06:41:54Z window_end=2026-12-17T06:15:07Z run=49988324773 repos=105 -->
## Executive Summary

- The window had 155 items in 4 repositories with activity (82 in shubhodeep1/coding-workflows). 56 were flagged and all 56 were deep-reviewed. 109 items are blocked: 21 new and 88 known. Of the flagged items, 15 were unnecessary, 2 were resolved incorrectly and 39 were tier-1 false alarms.
- **AUD-001 is the biggest delay.** Green merge-lease waiters do not get a final CI run: the lease tick starts at most one final CI per base per tick, and no stall-recovery action can start one. Six PRs took 5–7 days to merge (#10994, #11004, #11098, #11139, #11142, #11189). Four new items and eight known items sit on `ai:needs-human` with `final_ci=none`. The stall judge keeps picking no-op actions because its prompt has no rule for lease waiters.
- **AUD-002: forward-merge PRs pile up.** `forward-merge-stable-to-main.yml` keeps an older forward-merge PR open once the conflict resolver has merged it (`reason=merge_head`), so every stable push opened another PR. 12 opened in one day; 11 were redundant. One merged empty (#11375), and 8 are still open in the lease queue after #11422 carried all of stable.
- **The work-in-progress cap held 8 new plans.** The previous report's work-in-progress cap plan covers it. The fixes for the cap and lease problems (#11356, #11339, #11340, #11344) are themselves held by the cap.
- **AUD-003: private items cannot be attributed.** Private repositories arrive without creating automation, timestamps or the duplicate-title peer, so 4 private duplicates are unnecessary but their creator is unknown.
- Tracker latches (`ai:operator-step`, `ai:retro`, `ai:security-audit`, `ai:auto-heal-source`, plus `ai:plan-autopilot`) still account for 52 of the 109 blocked items. The previous report's tier-1 tracker-latch plan covers them; it has not landed yet (#11296 is blocked).

## Coverage

- shubhodeep1/coding-workflows: 82 items, 36 flagged, 36 deep-reviewed, 46 blocked, 0 read failures; cursor 2026-12-16T06:41:54Z, not clamped
- private:ededf892: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:93b4e916: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:d3b0a60b: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:d358a171: 0 items, 0 flagged, 0 deep-reviewed, 1 blocked, 0 read failures; not clamped
- FunTokenHubs/axelar-configs: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:f6d1069f: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:5668f5e5: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:7f209803: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:65c42009: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- FunTokenHubs/ccxt: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:b55b4966: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:24ea2ca7: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:3d02ce78: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:f3124e14: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- FunTokenHubs/freqtrade: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:78e941a7: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:6a6d1fa5: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:ab5e2d8f: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:1674e8f9: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:bf594f45: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:62a8b826: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:1a12ff5e: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:6ce5e85a: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:0e317736: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:f2f1edbb: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:29da452c: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:2808a7f0: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:45ad16fa: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:1f9ae246: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:8c9a6b34: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:1faefb40: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:78f38329: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:27fae29a: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:47833e27: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:c32401c9: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:aee34434: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:3362a64b: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:b23baa89: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:97dbf470: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:6fbdfab7: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:725135b2: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:b4bdd94d: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:d50a6050: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:a17ae4e2: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:a8566cab: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:0d70e9a9: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:628047a6: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:5d57490c: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:0c7d4751: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:67503001: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:dbbb3b32: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:abaaa7dd: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:558c2d16: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:91fa4591: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:04117890: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:150f9389: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:a64c9611: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:0a47de6a: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:8fa0f406: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:18397c32: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:8654e44a: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:68c58cd6: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:0a9486bc: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:ce2df271: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:90683527: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:5219426b: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:54b71b64: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:09c50986: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:e2a3f892: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:6fcb8d06: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:0ffdd245: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:73c1da30: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:8283cd1e: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:a0a74a70: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:a7d344a1: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:817e133b: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:d111d998: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:6dba2a5c: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:787c63c6: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:c4450c33: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:83678c25: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:641fdf7f: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:d485ce79: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:4149a181: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:ce75fa04: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:c1e3d9f5: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:119e5578: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:4acdd7c6: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:49947757: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:1dfdb202: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:4978fd1c: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:64eb8aad: 0 items, 0 flagged, 0 deep-reviewed, 8 blocked, 0 read failures; not clamped
- private:1e3b8be2: 0 items, 0 flagged, 0 deep-reviewed, 1 blocked, 0 read failures; not clamped
- private:eebf006f: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:aa1bda27: 0 items, 0 flagged, 0 deep-reviewed, 4 blocked, 0 read failures; not clamped
- private:ff011075: 14 items, 1 flagged, 1 deep-reviewed, 3 blocked, 0 read failures; not clamped
- private:56b362ee: 6 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:0219c49d: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- shubhodeep1/mailhub-site: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:fa127352: 0 items, 0 flagged, 0 deep-reviewed, 4 blocked, 0 read failures; not clamped
- private:57126e9c: 0 items, 0 flagged, 0 deep-reviewed, 2 blocked, 0 read failures; not clamped
- private:d2870d93: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- private:97b772f2: 53 items, 19 flagged, 19 deep-reviewed, 40 blocked, 0 read failures; not clamped
- private:f9436282: 0 items, 0 flagged, 0 deep-reviewed, 0 blocked, 0 read failures; not clamped
- Discovery: 130 repositories discovered, 105 audited, 25 skipped because they are archived, 0 excluded. The repository cap cut none (`truncated_by_repo_cap=0`), and no failed repository listing (`fallback`) was reported, so neither is a gap.
- Coverage gaps: every repository reports `status=ok`. There were no cursor clamps, truncated listings or read failures.
- No open earlier audit report PRs are listed, so this window re-reads none.
- Gap in the checkout: `scripts/orchestrate_poll_process.sh` is not in this checkout. The line numbers AUD-001 gives for it come from stall-judge comments, not from this checkout.

## Unnecessary Items

- https://github.com/shubhodeep1/coding-workflows/pull/11375 — creator shubhodeep1 via auto:forward-merge-stable — opened because the forward-merge of stable 87e6c738 into main conflicted on `docs/INVENTORY.md` — merged at 2026-12-17T02:16 with additions=0, changed_files=0 after 8 review rounds and a security pass; later forward-merge PRs had already carried its stable commits, and the supersede step kept it open once it became a resolver merge head — AUD-002
- https://github.com/shubhodeep1/coding-workflows/pull/11379 — creator shubhodeep1 via auto:forward-merge-stable — opened for stable fdf006b9 (INVENTORY conflict) — superseded: #11422 (stable 450ed595, merged 2026-12-17T05:22) carries every older stable commit, yet this PR is still open with 10 review rounds — AUD-002
- https://github.com/shubhodeep1/coding-workflows/pull/11381 — creator shubhodeep1 via auto:forward-merge-stable — opened for stable 5392d895 (INVENTORY conflict) — open with additions=0, changed_files=0, 8 reviews and two security passes, and still holding a place in the merge-lease queue (`ai:merge-lease-wait`) — AUD-002
- https://github.com/shubhodeep1/coding-workflows/pull/11388 — creator shubhodeep1 via auto:forward-merge-stable — opened for stable 43f3a7d4 — superseded by #11422; still open in the lease queue after 9 review rounds; its remaining diff (+114/−29) is resolver text on an old base — AUD-002
- https://github.com/shubhodeep1/coding-workflows/pull/11393 — creator shubhodeep1 via auto:forward-merge-stable — opened for stable 67bbfa8e — superseded by #11422; still open with `ai:merge-lease-wait` and `ai:priority` after 9 review rounds and 4 security cycles — AUD-002
- https://github.com/shubhodeep1/coding-workflows/pull/11399 — creator shubhodeep1 via auto:forward-merge-stable — opened for stable f0de48ed — superseded by #11422; still open in the lease queue after 9 review rounds and 4 security cycles — AUD-002
- https://github.com/shubhodeep1/coding-workflows/pull/11401 — creator shubhodeep1 via auto:forward-merge-stable — opened for stable 540bdb27 — merged 14 minutes before #11422, which carried the same stable commits; it cost 9 review rounds and 3 security cycles — AUD-002
- https://github.com/shubhodeep1/coding-workflows/pull/11404 — creator shubhodeep1 via auto:forward-merge-stable — opened for stable 7a2f3128 (conflicts on `agents.md`, INVENTORY and a test) — superseded by #11422; still open in the lease queue — AUD-002
- https://github.com/shubhodeep1/coding-workflows/pull/11410 — creator shubhodeep1 via auto:forward-merge-stable — opened for stable ca5bb1d2 — superseded by #11422; still open in the lease queue after 9 review rounds — AUD-002
- https://github.com/shubhodeep1/coding-workflows/pull/11413 — creator shubhodeep1 via auto:forward-merge-stable — opened for stable 0cc1260d — superseded by #11422; still open in the lease queue after 3 security cycles — AUD-002
- https://github.com/shubhodeep1/coding-workflows/pull/11414 — creator shubhodeep1 via auto:forward-merge-stable — opened for stable a9218139 (the #11359 heal fix) — #11422 carried that fix to main (its activation comment names the npm-prefix step); this PR is still open in the lease queue after 7 review rounds — AUD-002
- private:97b772f2#6573 — creator not in the metadata (private) via unknown automation — filed with a title that duplicates a recent item — closed as not planned, which with `duplicate_title` points to a twin that should not have been filed; the metadata cannot name the source — AUD-003
- private:97b772f2#6574 — creator not in the metadata (private) via unknown automation — filed with a title that duplicates a recent item — closed as not planned together with its twin #6573 — AUD-003
- private:97b772f2#6748 — creator not in the metadata (private) via unknown automation — filed with a title that duplicates a recent item — closed as duplicate; the tier-1 peer is not named, so the creator cannot be found — AUD-003
- private:97b772f2#6752 — creator not in the metadata (private) via unknown automation — filed with a title that duplicates a recent item — closed as duplicate; same pattern as #6748 one day later — AUD-003

## Incorrectly Resolved Items

- https://github.com/shubhodeep1/coding-workflows/issues/11363 — creator shubhodeep1 via workflow-heal:shubhodeep1 — expected: the heal pipeline fixes the release-gate step that treated a GitHub rate-limit return code (75) as fatal (`retry_dispatch_failed`) — the plan said the fix needs `scripts/stable_e2e_step_verify_bait_removed.sh`, which the heal's locked scope excludes, and the plan was then held at the counterfactual gate (UNVERIFIED); the issue was closed as duplicate 5 hours later with no heal PR, and the duplicate target is not in the audit data — previous-report plans "A heal's locked scope misses the release-gate step script that holds the defect" and "Heals held at the counterfactual gate never expire"
- https://github.com/shubhodeep1/coding-workflows/issues/11380 — creator shubhodeep1 via workflow-heal:shubhodeep1 — expected: a heal that fixes the Phase 7 cancel-on-close timeout — classified inconclusive; the plan targeted the wrong cause (a whole-run wait), and its counterfactual gate held it (UNVERIFIED). A manual watchdog comment then found the real cause: the `jq` run selector in `scripts/stable_e2e_step_verify_cancel_on_close.sh` follows any newer `pull_request` run. That script is outside the heal scope. The issue closed as duplicate with no heal PR — previous-report plans "A heal's locked scope misses the release-gate step script that holds the defect" and "Heals held at the counterfactual gate never expire"

## Blocked Items

- private:64eb8aad#849 — blocked since 2026-12-16 (1d) — stalled_pipeline:ai:engine-claude — open PR (+18161/65 files, 28 commits) with 0 reviews and pending checks; it has only the engine label and no phase label, so no stage owns it; cause not visible in metadata — observation
  - Evidence: reviews=0, rollup=PENDING, mergeable=MERGEABLE; latch is only `ai:engine-claude`.
- https://github.com/shubhodeep1/coding-workflows/pull/11140 — blocked since 2026-12-16 (1d) — stalled_pipeline:ai:acceptance-unmet,ai:engine-claude,ai:merge-lease-wait — green lease waiter (rollup SUCCESS, security pass clean on 5c7cc6d6 at 2026-12-16 04:18) that has not merged since 2026-12-11; source issue #11134 is on `ai:needs-human` — AUD-001
  - Evidence: #11134 stall-judge attempts 3–5 say retrigger_review started no run and `final_ci.state=none` on the head.
- https://github.com/shubhodeep1/coding-workflows/issues/11264 — blocked since 2026-12-17 (0d) — label:ai:needs-human — PR #11271 is green (review run 49560978146 succeeded) but has never had a final CI run under `ai:merge-lease-wait`, and the judge escalated after five no-op attempt_merge rounds; the no-phase-label `/reclarify` is tracked by #11339 — AUD-001
  - Evidence: stall-judge attempts 7–9 on 2026-12-16 report `final_ci.state=none, run_id=null` and that the rotation probe did not reach the head in about 19 hours.
- https://github.com/shubhodeep1/coding-workflows/pull/11286 — blocked since 2026-12-16 (1d) — stalled_pipeline:ai:acceptance-unmet,ai:engine-claude,ai:merge-lease-wait — the pre-push gate lists 6 caused template/live-copy parity failures (`.claude/` twins) that the review editor cannot edit, and the PR also waits for the lease; the `.claude/` twin fix is tracked by #11344, which the work-in-progress cap holds — AUD-001
  - Evidence: body "Failures caused by this change: 6" (`test_claude_template_live_parity.py`, guard parity tests); issue #11285 judge says the PR also carries `ai:review-autofix-failed`.
- https://github.com/shubhodeep1/coding-workflows/pull/11297 — blocked since 2026-12-15 (1d) — stalled_pr:conflict — phase 7 PR of project #10453; final CI failed on failures inherited from the red integration branch; #11343 repaired that branch on 2026-12-16, but the PR now conflicts and nothing resolves it — observation
  - Evidence: rollup FAILURE, mergeable CONFLICTING; #11343 body names #11297 as failing on inherited tests; issue #11340 (classify inherited failures, repair a red sync) is held by the work-in-progress cap.
- https://github.com/shubhodeep1/coding-workflows/issues/11334 — blocked since 2026-12-15 (1d) — stalled_pipeline:ai:awaiting-approval,ai:ci-budget — plan ready since 2026-12-15 09:03; auto-approval held by the work-in-progress cap ("29 ... in review or CI (cap 5)") — previous-report plan "The work-in-progress cap counts parked PRs as in review or CI"
  - Evidence: `ai:pipeline-wip-cap-hold:v1` comment at 2026-12-15 09:05.
- https://github.com/shubhodeep1/coding-workflows/issues/11335 — blocked since 2026-12-15 (1d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan ready; auto-approval held by the work-in-progress cap (28 in flight, cap 5) — previous-report plan "The work-in-progress cap counts parked PRs as in review or CI"
  - Evidence: cap-hold comment at 2026-12-15 10:18.
- https://github.com/shubhodeep1/coding-workflows/issues/11336 — blocked since 2026-12-15 (1d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan ready; auto-approval held by the work-in-progress cap (26 in flight, cap 5) — previous-report plan "The work-in-progress cap counts parked PRs as in review or CI"
  - Evidence: cap-hold comment at 2026-12-15 14:19.
- https://github.com/shubhodeep1/coding-workflows/pull/11337 — blocked since 2026-12-15 (1d) — stalled_pipeline:ai:merge-lease-wait — green person PR (rollup SUCCESS, security pass clean at 2026-12-15 15:03) waiting for the lease with no final CI dispatched — AUD-001
  - Evidence: no activity after the security pass; only label `ai:merge-lease-wait`.
- https://github.com/shubhodeep1/coding-workflows/issues/11339 — blocked since 2026-12-15 (1d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan ready; auto-approval held by the work-in-progress cap (25 in flight, cap 5) — previous-report plan "The work-in-progress cap counts parked PRs as in review or CI"
  - Evidence: cap-hold comment at 2026-12-15 16:04.
- https://github.com/shubhodeep1/coding-workflows/issues/11340 — blocked since 2026-12-15 (1d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan ready; auto-approval held by the work-in-progress cap (25 in flight, cap 5) — previous-report plan "The work-in-progress cap counts parked PRs as in review or CI"
  - Evidence: cap-hold comment at 2026-12-15 17:19; this issue is the fix that phase PR #11297 needs.
- https://github.com/shubhodeep1/coding-workflows/issues/11344 — blocked since 2026-12-16 (1d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan ready; auto-approval held by the work-in-progress cap (22 in flight, cap 5) — previous-report plan "The work-in-progress cap counts parked PRs as in review or CI"
  - Evidence: cap-hold comment at 2026-12-16 00:47; this is the fix that #11286 needs.
- https://github.com/shubhodeep1/coding-workflows/issues/11348 — blocked since 2026-12-16 (1d) — stalled_pipeline:ai:awaiting-approval — plan ready; auto-approval held by the work-in-progress cap (20 in flight, cap 5) — previous-report plan "The work-in-progress cap counts parked PRs as in review or CI"
  - Evidence: cap-hold comment at 2026-12-16 02:53.
- https://github.com/shubhodeep1/coding-workflows/issues/11356 — blocked since 2026-12-16 (1d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan ready; auto-approval held by the work-in-progress cap (22 in flight, cap 5), even though this issue exempts security follow-ups from that same cap — previous-report plan "The work-in-progress cap counts parked PRs as in review or CI"
  - Evidence: cap-hold comment at 2026-12-16 04:31.
- private:ff011075#657 — blocked since 2026-12-16 (1d) — stalled_pipeline:ai:operator-step — tracker issue latched as stalled; a tracker is not a pipeline item — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
  - Evidence: latch is only `ai:operator-step`.
- private:97b772f2#5985 — blocked since 2026-12-15 (1d) — stalled_pipeline:ai:operator-step — tracker issue latched as stalled — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
  - Evidence: latch is only `ai:operator-step`.
- private:97b772f2#6511 — blocked since 2026-12-15 (1d) — stalled_pipeline:ai:plan-autopilot — the plan-autopilot status tracker (`scripts/label_helpers.sh:150`: "Stable status issue for the plan autopilot") is latched as stalled; the previous plan's label list must add `ai:plan-autopilot` — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
  - Evidence: label description in `scripts/label_helpers.sh:150`; latch logic `scripts/issue_pr_audit.py:967-969`.
- private:97b772f2#6515 — blocked since 2026-12-15 (1d) — stalled_pipeline:ai:plan-decision — a plan that needs an owner decision (`scripts/label_helpers.sh:151`); this is a designed human gate — observation
  - Evidence: label description "Plan the autopilot cannot refresh without a decision".
- private:97b772f2#6717 — blocked since 2026-12-17 (0d) — label:ai:needs-human — escalated to a person; cause not visible in metadata — observation
  - Evidence: hard label `ai:needs-human` only.
- private:97b772f2#6722 — blocked since 2026-12-15 (1d) — stalled_pipeline:ai:auto-heal-source — a consumer auto-heal source item parked while the upstream heal runs is latched as stalled — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
  - Evidence: `ai:auto-heal-source` is consumer-owned and excluded from clarify/plan/implement (`workflow-templates/ai-plan.yml:28-34`).
- private:97b772f2#6750 — blocked since 2026-12-17 (0d) — label:ai:needs-human — escalated to a person; cause not visible in metadata — observation
  - Evidence: hard label `ai:needs-human` only.
- private:d358a171#18 — blocked since 2026-02-03 (317d) — stalled_pr:conflict — conflicting PR with no reviews, left untouched for 10 months — observation
- private:64eb8aad#316 — blocked since 2026-12-13 (3d) — stalled_pipeline:ai:security-audit — tracker latched as stalled — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:64eb8aad#744 — blocked since 2026-11-24 (23d) — stalled_pipeline:ai:operator-step — tracker latched as stalled — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:64eb8aad#839 — blocked since 2026-12-07 (10d) — stalled_pipeline:ai:plan-autopilot — plan-autopilot status tracker latched as stalled — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:64eb8aad#841 — blocked since 2026-12-07 (9d) — stalled_pipeline:ai:plan-decision — plan waiting on an owner decision (designed human gate) — observation
- private:64eb8aad#842 — blocked since 2026-12-07 (9d) — stalled_pipeline:ai:plan-decision — plan waiting on an owner decision (designed human gate) — observation
- private:64eb8aad#843 — blocked since 2026-12-07 (9d) — stalled_pipeline:ai:plan-decision — plan waiting on an owner decision (designed human gate) — observation
- private:64eb8aad#844 — blocked since 2026-12-07 (9d) — stalled_pipeline:ai:plan-decision — plan waiting on an owner decision (designed human gate) — observation
- private:1e3b8be2#482 — blocked since 2026-12-13 (3d) — stalled_pipeline:ai:security-audit — tracker latched as stalled — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- https://github.com/shubhodeep1/coding-workflows/issues/3576 — blocked since 2026-11-29 (18d) — label:ai:needs-human — security-audit tracker carrying `ai:needs-human`, reported as blocked — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- https://github.com/shubhodeep1/coding-workflows/issues/3577 — blocked since 2026-12-14 (2d) — stalled_pipeline:ai:retro — retro tracker latched as stalled — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- https://github.com/shubhodeep1/coding-workflows/issues/10453 — blocked since 2026-12-09 (8d) — label:ai:needs-human — project tracking issue; phase 7 (#11296 / PR #11297) is stuck on inherited red CI and now a conflict — tracking https://github.com/shubhodeep1/coding-workflows/issues/11340
- https://github.com/shubhodeep1/coding-workflows/issues/10541 — blocked since 2026-12-14 (2d) — stalled_pipeline:ai:awaiting-approval,ai:workflow-heal — heal plan held by the work-in-progress cap after the owner's /approved — previous-report plan "The work-in-progress cap counts parked PRs as in review or CI"
- https://github.com/shubhodeep1/coding-workflows/issues/10830 — blocked since 2026-12-07 (10d) — stalled_pipeline:ai:awaiting-approval — automation-path plan hold (`origin_unverified`) waits for a maintainer /approved, and nothing reminds anyone — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11002 — blocked since 2026-12-11 (6d) — stalled_pipeline:ai:awaiting-approval,ai:priority,ai:workflow-heal — heal held at the counterfactual gate (UNVERIFIED) with no expiry — previous-report plan "Heals held at the counterfactual gate never expire"
- https://github.com/shubhodeep1/coding-workflows/issues/11003 — blocked since 2026-12-12 (4d) — label:ai:needs-human — green implementation PR escalated after the lease wait with no final CI — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11040 — blocked since 2026-12-10 (7d) — stalled_pipeline:ai:clarification,ai:engine-claude — never left clarification; its scope (pipeline_stall intake arm, watchdog switches) shipped through #11201, closed completed on 2026-12-16 — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11057 — blocked since 2026-12-12 (5d) — label:ai:needs-human — PR #11062 green but final CI never dispatched under the lease — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11076 — blocked since 2026-12-10 (6d) — stalled_pipeline:ai:engine-claude — after the auto /approved on 2026-12-10 17:25 the issue has no phase label and no implementation PR; cause not visible in the audit data — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11079 — blocked since 2026-12-14 (2d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — approved plan then held by the work-in-progress cap (35 in flight) — previous-report plan "The work-in-progress cap counts parked PRs as in review or CI"
- https://github.com/shubhodeep1/coding-workflows/issues/11117 — blocked since 2026-12-12 (5d) — label:ai:needs-human — waits for a `DEEP_VERIFY_FAILED` line from a future failing release-gate run; only a person can supply it — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11118 — blocked since 2026-12-14 (2d) — stalled_pipeline:ai:awaiting-approval,ai:workflow-heal — heal plan out of heal scope (`scripts/`) and also held by the work-in-progress cap — previous-report plan "The work-in-progress cap counts parked PRs as in review or CI"
- https://github.com/shubhodeep1/coding-workflows/issues/11134 — blocked since 2026-12-13 (3d) — label:ai:needs-human — PR #11140 green, waiting for the lease with `final_ci=none` — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11143 — blocked since 2026-12-11 (5d) — stalled_label:ai:blocked — unblock operator step that waits for the same missing `DEEP_VERIFY_FAILED` evidence as #11117 — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11156 — blocked since 2026-12-15 (2d) — label:ai:needs-human — repair PR #11236 green (final CI 49166528144 success) but not granted the lease — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11167 — blocked since 2026-12-13 (3d) — label:ai:needs-human — PR #11175 green, final CI never dispatched under the lease — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11177 — blocked since 2026-12-13 (3d) — label:ai:needs-human — PR #11178 green, final CI never dispatched under the lease — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11207 — blocked since 2026-12-14 (3d) — stalled_pipeline:ai:awaiting-approval,ai:workflow-heal — heal with a counterfactual hold; the owner's /approved on 2026-12-12 did not move it off awaiting-approval (cause unverified) — previous-report plan "Heals held at the counterfactual gate never expire"
- https://github.com/shubhodeep1/coding-workflows/issues/11239 — blocked since 2026-12-15 (1d) — label:ai:needs-human — PR #11240 green, `final_ci=none`, lease wait — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11242 — blocked since 2026-12-14 (2d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude,ai:priority — `ai:priority` plan held by the work-in-progress cap — previous-report plan "The work-in-progress cap counts parked PRs as in review or CI"
- https://github.com/shubhodeep1/coding-workflows/pull/11261 — blocked since 2026-12-14 (2d) — stalled_pr:conflict — final PR of project #11258 conflicts with main and CI is red; no resolver progress in the audit data — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11263 — blocked since 2026-12-15 (1d) — label:ai:needs-human — PR #11269 green (final CI 49271052578 success) but not granted the lease; it is itself a lease fix — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11279 — blocked since 2026-12-14 (2d) — stalled_pipeline:ai:awaiting-approval — the owner's /approved at 2026-12-14 12:39 after an `origin_unverified` hold did not start implementation; cause not visible — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11285 — blocked since 2026-12-16 (1d) — label:ai:needs-human — PR #11286 blocked by `.claude/` twin findings the editor cannot fix and by the lease wait — tracking https://github.com/shubhodeep1/coding-workflows/issues/11344
- https://github.com/shubhodeep1/coding-workflows/pull/11295 — blocked since 2026-12-14 (2d) — stalled_pipeline:ai:merge-lease-wait — green person PR, security pass clean on 2026-12-14, waiting for the lease without final CI — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11296 — blocked since 2026-12-15 (1d) — label:ai:needs-human,ai:orchestrator-managed — phase 7 PR #11297 red on inherited failures, now conflicting — tracking https://github.com/shubhodeep1/coding-workflows/issues/11340
- https://github.com/shubhodeep1/coding-workflows/issues/11298 — blocked since 2026-12-14 (2d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan held by the work-in-progress cap (34 in flight) — previous-report plan "The work-in-progress cap counts parked PRs as in review or CI"
- https://github.com/shubhodeep1/coding-workflows/issues/11310 — blocked since 2026-12-15 (2d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan held by the work-in-progress cap (33 in flight) — previous-report plan "The work-in-progress cap counts parked PRs as in review or CI"
- https://github.com/shubhodeep1/coding-workflows/issues/11311 — blocked since 2026-12-15 (2d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan held by the work-in-progress cap (33 in flight) — previous-report plan "The work-in-progress cap counts parked PRs as in review or CI"
- https://github.com/shubhodeep1/coding-workflows/issues/11312 — blocked since 2026-12-15 (2d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan held by the work-in-progress cap (33 in flight) — previous-report plan "The work-in-progress cap counts parked PRs as in review or CI"
- https://github.com/shubhodeep1/coding-workflows/issues/11319 — blocked since 2026-12-15 (2d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan held by the work-in-progress cap (31 in flight) — previous-report plan "The work-in-progress cap counts parked PRs as in review or CI"
- https://github.com/shubhodeep1/coding-workflows/issues/11323 — blocked since 2026-12-15 (2d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan held by the work-in-progress cap (32 in flight) — previous-report plan "The work-in-progress cap counts parked PRs as in review or CI"
- private:aa1bda27#9 — blocked since 2026-11-22 (25d) — stalled_pipeline:ai:operator-step — tracker latched as stalled — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:aa1bda27#16 — blocked since 2026-12-14 (2d) — stalled_pipeline:ai:retro — tracker latched as stalled — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:aa1bda27#20 — blocked since 2026-12-13 (3d) — stalled_pipeline:ai:security-audit — tracker latched as stalled — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:aa1bda27#54 — blocked since 2026-12-14 (3d) — stalled_pipeline:ai:operator-step — tracker latched as stalled — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:ff011075#640 — blocked since 2026-12-13 (3d) — stalled_pipeline:ai:security-audit — tracker latched as stalled — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:ff011075#1118 — blocked since 2026-12-15 (2d) — stalled_pipeline:ai:awaiting-approval — plan awaiting approval; the hold reason is not visible in metadata — observation
- private:fa127352#38 — blocked since 2026-12-14 (2d) — stalled_pipeline:ai:retro — tracker latched as stalled — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:fa127352#41 — blocked since 2026-11-28 (18d) — stalled_pipeline:ai:operator-step — tracker latched as stalled — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:fa127352#50 — blocked since 2026-12-13 (3d) — stalled_pipeline:ai:security-audit — tracker latched as stalled — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:fa127352#79 — blocked since 2026-12-04 (13d) — stalled_pipeline:ai:operator-step — tracker latched as stalled — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:57126e9c#255 — blocked since 2026-12-13 (3d) — stalled_pipeline:ai:security-audit — tracker latched as stalled — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:57126e9c#268 — blocked since 2026-11-25 (21d) — stalled_pipeline:ai:operator-step — tracker latched as stalled — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#4572 — blocked since 2026-12-13 (3d) — stalled_pipeline:ai:security-audit — tracker latched as stalled — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6065 — blocked since 2026-12-06 (10d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6067 — blocked since 2026-12-06 (10d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6077 — blocked since 2026-12-07 (10d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6129 — blocked since 2026-12-07 (9d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6136 — blocked since 2026-12-07 (9d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6137 — blocked since 2026-12-08 (9d) — label:ai:scope-blocked — the scope guard needs a person to widen `files_touched` — observation
- private:97b772f2#6161 — blocked since 2026-12-14 (3d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6221 — blocked since 2026-12-12 (4d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6244 — blocked since 2026-12-10 (7d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6260 — blocked since 2026-12-09 (7d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6273 — blocked since 2026-12-10 (7d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6284 — blocked since 2026-12-11 (6d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6285 — blocked since 2026-12-11 (6d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6287 — blocked since 2026-12-11 (6d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6288 — blocked since 2026-12-11 (6d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6299 — blocked since 2026-12-11 (6d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6300 — blocked since 2026-12-10 (7d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6307 — blocked since 2026-12-11 (6d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6320 — blocked since 2026-12-11 (6d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6324 — blocked since 2026-12-11 (6d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6325 — blocked since 2026-12-10 (6d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6328 — blocked since 2026-12-11 (6d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6401 — blocked since 2026-12-11 (5d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6407 — blocked since 2026-12-11 (5d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6423 — blocked since 2026-12-11 (5d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6424 — blocked since 2026-12-11 (5d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6425 — blocked since 2026-12-11 (5d) — stalled_pipeline:ai:awaiting-approval — plan awaiting approval; the hold reason is not visible in metadata — observation
- private:97b772f2#6464 — blocked since 2026-12-13 (4d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6501 — blocked since 2026-12-12 (4d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6540 — blocked since 2026-12-13 (4d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6577 — blocked since 2026-12-13 (3d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6589 — blocked since 2026-12-15 (2d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"
- private:97b772f2#6593 — blocked since 2026-12-14 (3d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source parked while the upstream heal runs — previous-report plan "Tier-1 audit rules latch tracker issues as stalled"

## Fix Plans

### AUD-001: Green merge-lease waiters wait days for a final CI run, and no stall-recovery action can start one

- **Root cause:**
  - Final CI for a lease waiter is started only by the lease tick, and only once per base per tick. `scripts/review_merge_train.sh:2933-2943` says "at most one final-CI dispatch per base per tick". The rotation probe (`:2979-2991`, `_mt_merge_lease_rotation_probe` at `:1830-1895`) runs only when the 10-candidate scan granted nobody and left that one dispatch unused. It then picks one waiter by `GITHUB_RUN_NUMBER mod |R|`, not by how long the waiter has been green.
  - With 17–35 PRs in flight and several forward-merge PRs sharing paths with holders (`holder_shares_paths`), green waiters went 1–5 days with `final_ci=none`.
  - The stall judge cannot get out of this. Per the stall-judge comments, standalone `attempt_merge` stops at the lease/base-freshness gate in `_standalone_attempt_merge_required_checks` before any final-CI dispatch; they cite `scripts/orchestrate_poll_process.sh` around L3373-3377 and L35542-35551 (that file is not in this checkout). `retrigger_review` is skipped by the review sweep for lease waiters.
  - `prompts/mode-judge-stall-recovery.txt:53-62` gives rules for `final_ci` states `failure`, `cancelled` and `pending`, but none for `state=none` on a lease waiter. So the judge repeats no-op actions and then escalates.
- **Evidence:**
  - New blocked items: https://github.com/shubhodeep1/coding-workflows/pull/11140, https://github.com/shubhodeep1/coding-workflows/issues/11264, https://github.com/shubhodeep1/coding-workflows/pull/11286, https://github.com/shubhodeep1/coding-workflows/pull/11337.
  - Known blocked items: #11003, #11057, #11134, #11156, #11167, #11177, #11239, #11263, #11295.
  - Long-cycle merges in the window: #10994 (7 days), #11004 (7 days), #11098 (6 days), #11139 (5 days), #11142 (5 days), #11189 (4 days). Their judges recorded `final_ci=none` under `ai:merge-lease-wait` over many attempts.
  - Forward-merge PRs in the lease queue: #11381, #11388, #11393, #11399, #11404, #11410, #11413, #11414.
- **Change:**
  1. In `scripts/review_merge_train.sh`, replace the single `tick_fci_dispatched` flag (`:2500`, `:2586`, `:2935-2943`, `:2982-2990`, and the multi-holder probe near `:3898`) with a small budget. Add a new variable, `MERGE_LEASE_FINAL_CI_DISPATCHES_PER_TICK`, with default 2; `1` restores today's behaviour. Keep the existing gate-held short-circuit (`MT_LEASE_FINAL_CI_GATE_HELD`).
  2. Order the probe set R by how long each head has been green without final CI, oldest first (the label age already used by the stall hold), instead of `GITHUB_RUN_NUMBER mod |R|` (`:1845`). This bounds how long any green waiter can go without a dispatch.
  3. In the standalone `attempt_merge` arm of `scripts/orchestrate_poll_process.sh`: when a lease waiter has `final_ci=none` on its current head, call `_mt_merge_lease_ready_final_ci` once per head (deduplicated by head SHA) before returning `attempt_merge_skipped_merge_lease_wait`.
  4. In `prompts/mode-judge-stall-recovery.txt`, after `:62`, add a rule: for a PR labelled `ai:merge-lease-wait` with `final_ci.state=none`, `retrigger_review` is a no-op; choose `attempt_merge` once per head, then `escalate_human`. Mirror the rule in `prompts/_templates/`.
  - Revalidate against PR #11396 (issue #11342, merged 2026-12-17 04:13) and the open #11269 / #11062 before changing anything.
- **Tests:**
  - Extend the merge-lease tick tests (`tests/test_merge_lease_ready_grant.py`, `tests/test_merge_lease_direct_ready_first.py`): two not-ready waiters both get a dispatch with budget 2; budget 1 keeps today's behaviour; a gate-held tick still dispatches none; the probe picks the waiter green the longest.
  - Add a stall-arm test in `tests/test_stall_recovery_attempt_merge_requeue.py`: a lease waiter with no final CI gets exactly one dispatch per head.
  - Add a prompt-contract assertion for the new judge rule.
- **Expected saving:** about 15 green PRs per day stop waiting 1–5 days for a first final CI. This removes most of the about 30 stall-judge rounds, and the `ai:needs-human` escalations, these items drew in the window. It also frees work-in-progress cap slots that parked waiters now hold.
- **Risk:** more parallel full or delta CI runs compete for runners (§26). Keep the default budget at 2 and rely on delta CI (#11094 merged). A dispatch on a head that later rebases is wasted; the per-head dedup keeps that to one run.
- **Existing tracking:** #11342 / PR #11396 (merged in the window; effect not yet visible), #11263 / PR #11269, #11057 / PR #11062. Lease plans from earlier audits (the 2026-12-12 rotation probe) landed but did not drain the queue.

### AUD-002: The forward-merge fallback keeps every resolver-merged PR open, so each stable push stacks another forward-merge PR

- **Root cause:**
  - `.github/workflows/forward-merge-stable-to-main.yml` opens a new PR from a run-id branch for every conflicting stable push (`:590`, `:701-705`). Its supersede pass closes an older PR only when that PR's head is still an ancestor of the new stable tip.
  - Once the review conflict resolver has merged main into the older PR, its head is a merge of main and an older stable. The pass logs `supersede_skipped reason=merge_head` and keeps it (`:559-567`).
  - The reuse check (`:620-636`) also only reuses a PR whose head already contains the new tip.
  - So in practice every forward-merge PR stays open. Each one goes through its own review rounds, security passes, final CI and lease queue, even after a newer forward-merge has carried all of its stable commits.
  - The conflict is almost always the hand-maintained `docs/INVENTORY.md` (plus `agents.md` and a test).
- **Evidence:** 12 forward-merge PRs opened in one day: https://github.com/shubhodeep1/coding-workflows/pull/11375 (merged empty), #11379, #11381 (0 changes, open), #11388, #11393, #11399, #11401, #11404, #11410, #11413, #11414, and #11422 (which carried stable 450ed595 and merged at 2026-12-17 05:22). Eight are still open with 5–10 review rounds each.
- **Change:**
  1. In `.github/workflows/forward-merge-stable-to-main.yml` (move the body into a `scripts/forward_merge_*.sh` step script if the file grows, §24), add a third outcome to the supersede loop (`:559-567`). When the old head is a merge whose `^2` is an ancestor of `STABLE_TIP` and whose `^1` is an ancestor of `origin/main`, the new PR carries every stable commit the old one did. Close the old PR with the existing "Superseded by" comment and log `FORWARD_MERGE_FALLBACK outcome=superseded reason=merge_head_older_stable`. Keep `reason=merge_head` only when `^2` is not an ancestor of the new tip.
  2. Add a post-merge sweep in the same workflow. On a push to main that carries a forward-merge commit, close every open `auto/forward-merge-stable-*` PR whose stable parent is now an ancestor of main. Log `outcome=superseded reason=stable_in_main`. Same single listing call as `:622`.
  3. Optional, after measuring: add a `merge=union` attribute for `docs/INVENTORY.md`, guarded by `tests/inventory_parity.py`, so its row-append conflicts stop forcing the fallback.
- **Tests:** extend `tests/test_forward_merge_fallback_dedupe.py` with three cases:
  - an older merge-head PR whose stable parent is an ancestor of the new tip is closed;
  - a merge head holding commits not on stable is kept;
  - once main contains its stable parent, the sweep closes the PR.
- **Expected saving:** about 10 redundant forward-merge PRs per busy day, each costing 5–10 review runs, 1–4 security passes, a final CI and a lease slot. Shorter lease queues also help AUD-001.
- **Risk:** closing a PR whose resolver merge holds a manual fix that is not on stable. The ancestry checks keep any PR with commits off stable and main, and the closed PR stays reopenable.
- **Existing tracking:** none found (#11118 covers resolver no-progress on forward-merge PRs, not the stacking).

### AUD-003: Private items reach the audit without creating automation, timestamps or a duplicate peer, so their duplicates cannot be attributed

- **Root cause:**
  - `_render_entry` (`scripts/issue_pr_audit.py:1532-1534`) prints only kind and state for redacted entries. It drops the creating-automation category (`creating_automation`, `:645-662`), which is derived from fixed prefixes, and it drops created and closed times.
  - The `duplicate_title` signal (`:882-884`) does not record which peer matched, so a private duplicate cannot be paired with its twin.
  - The audit therefore cannot say which automation filed the duplicate pairs it flags. This gap appeared in the clean-sample check of the tier-1 rules.
- **Evidence:** private:97b772f2#6573, private:97b772f2#6574, private:97b772f2#6748, private:97b772f2#6752 (duplicates closed as not planned or duplicate); private:97b772f2#6745, #6751, #6760, #6761, #6778 (open `duplicate_title` items left undetermined).
- **Change:**
  1. In `issue_pr_audit.py:1532-1534`, render for redacted entries:
     - the creating-automation category, limited to a fixed vocabulary (`ai-implement`, `orchestrator`, `workflow-heal`, `auto`, `bot`, `person`) with no branch slug;
     - created and closed timestamps.
  2. At `:882-884`, record the matched peer as `duplicate_title:<n>` and render it as `private:<hash>#<n>` for redacted repositories. No title text, label or head ref leaves the redaction.
  3. Update `prompts/mode-issue-pr-audit.txt` to explain the field.
- **Tests:** in `tests/test_issue_pr_audit.py`:
  - a redacted entry renders the category and timestamps but no title, labels or head ref;
  - an `auto/<slug>` head renders as `auto` only;
  - a duplicate pair names its peer label;
  - unredacted output is unchanged.
- **Expected saving:** lets the daily audit attribute and plan fixes for duplicate filings in private consumers. 4 to 9 items per day were left unattributed in this window.
- **Risk:** a small leak of process metadata (category and times) for private repositories. Keep the vocabulary fixed and add a redaction test.
- **Existing tracking:** none.

## Observations

- **Lease waiter tied to a person's choice.** #11337 and #11295 are owner PRs on `claude/*` branches waiting in the same lease queue (AUD-001). No separate cause.
- **Duplicate person-filed follow-ups.** #11040 and #11201 were both filed for the #10808 watchdog gaps. #11201 shipped (closed completed on 2026-12-16); #11040 still sits in clarification and should be closed as superseded.
- **`/approved` that did not take effect.** On #11279 (2026-12-14 12:39) and #11207 (2026-12-12 20:24) the owner's `/approved` left the item at `ai:awaiting-approval`. The audit data does not show why; check the implement-trigger logs before planning anything.
- **Missing evidence only a person can supply.** #11117 and #11143 wait for a `DEEP_VERIFY_FAILED` line from a future failing release-gate run.
- **Human gates with no reminder.** #10830 has waited 10 days on an `origin_unverified` automation-path hold. private:97b772f2#6137 is scope-blocked. The `ai:plan-decision` items (private:64eb8aad#841–#844, private:97b772f2#6515) wait on owner decisions.
- **Old conflicting PRs.** private:d358a171#18 has conflicted since 2026-02-03. #11261 (project #11258 final PR) conflicts and is red.
- **Runner-scaler app on a PR branch.** #11412 records that the live `runner-scaler` app was deployed from PR #11346's branch before merge. That was an operator deployment choice, not pipeline code.

## Clean Items

- **Counts:** ai_implement_pr_clean 29, auto_update_workflows_c4b4d6c63525_pr_clean 2, generated_chore_clean 3, human_issue_clean 29, human_pr_clean 15, orchestrator_issue_clean 8, release_gate_fixture_clean 12, workflow_heal_shubhodeep1_issue_clean 1.
- **Sample verdicts:**
  - https://github.com/shubhodeep1/coding-workflows/pull/11376: fine. E2E smoke PR closed by the gate's own cleanup.
  - https://github.com/shubhodeep1/coding-workflows/issues/11387: fine. Smoke child issue closed by the fixture.
  - https://github.com/shubhodeep1/coding-workflows/pull/11406: fine. Gate passed, one review round.
  - https://github.com/shubhodeep1/coding-workflows/issues/11326: fine and merged. It waited 33 hours on the work-in-progress cap (previous-report work-in-progress cap plan); a cap-hold comment was posted 8 minutes after the owner's `/approved`, which is noise but did not block it.
  - private:ff011075#1149, private:ff011075#1150, private:97b772f2#6744, private:97b772f2#6754, private:97b772f2#6705, private:97b772f2#6738: no problem visible in metadata.
  - The tier-1 rules missed nothing in the sample beyond the private-metadata gap planned as AUD-003.
- **Reviewed — no issue:**
  - https://github.com/shubhodeep1/coding-workflows/pull/11374: previous audit report PR, merged cleanly.
  - https://github.com/shubhodeep1/coding-workflows/pull/11343: needed repair of the red integration branch; the review rounds were normal. The cause is tracked by #11340.
  - https://github.com/shubhodeep1/coding-workflows/pull/10994: correct merge; the long cycle came from the lease (AUD-001).
  - https://github.com/shubhodeep1/coding-workflows/issues/10988: closed by #10994 (AUD-001 cycle time).
  - https://github.com/shubhodeep1/coding-workflows/issues/11341: security finding correctly retired by a clean audit of a newer head.
  - https://github.com/shubhodeep1/coding-workflows/pull/11004: correct merge; AUD-001 cycle time.
  - https://github.com/shubhodeep1/coding-workflows/issues/11001: closed by #11004; activation DORMANT pending the next release, as designed.
  - https://github.com/shubhodeep1/coding-workflows/pull/11142: correct merge; AUD-001 cycle time.
  - https://github.com/shubhodeep1/coding-workflows/pull/11189: correct merge; AUD-001 cycle time.
  - https://github.com/shubhodeep1/coding-workflows/issues/11138: closed by #11142.
  - https://github.com/shubhodeep1/coding-workflows/issues/11183: closed by #11189; `ai:verify-pending` is a post-merge state.
  - https://github.com/shubhodeep1/coding-workflows/issues/11201: closed after PR #11205 merged; AUD-001 cycle time.
  - https://github.com/shubhodeep1/coding-workflows/issues/11405: generation-3 heal correctly concluded that no file change was needed, because #11408 had already added `failed_jobs` reporting.
  - https://github.com/shubhodeep1/coding-workflows/issues/11350: fixed by PR #11359, which was merged by hand. The heal-into-stable merge gap is tracked by #11331 / PR #11395.
  - https://github.com/shubhodeep1/coding-workflows/pull/11139: correct merge; AUD-001 cycle time.
  - https://github.com/shubhodeep1/coding-workflows/issues/11135: closed by #11139.
  - https://github.com/shubhodeep1/coding-workflows/pull/11098: correct merge; AUD-001 cycle time.
  - https://github.com/shubhodeep1/coding-workflows/pull/11346: large person PR; its review rounds matched its 30 commits.
  - https://github.com/shubhodeep1/coding-workflows/issues/11094: closed by #11098.
  - https://github.com/shubhodeep1/coding-workflows/pull/11396: merged lease fix; normal rounds.
  - https://github.com/shubhodeep1/coding-workflows/issues/11412: label churn from scope widening and the owner's approval; progressing.
  - https://github.com/shubhodeep1/coding-workflows/pull/11422: the forward-merge that carried stable 450ed595; correct.
  - https://github.com/shubhodeep1/coding-workflows/pull/11395: in progress (final CI base-synced 2026-12-17 05:32).
  - private:ff011075#1148: no evidence of a wrong resolution in metadata.
  - private:97b772f2#6745, private:97b772f2#6751, private:97b772f2#6760, private:97b772f2#6761, private:97b772f2#6778: open `duplicate_title` items; undetermined from metadata (AUD-003).
  - private:97b772f2#6746, private:97b772f2#6747, private:97b772f2#6552: closed as not planned; no evidence of a problem in metadata.
  - private:97b772f2#6239, private:97b772f2#6253, private:97b772f2#6268, private:97b772f2#6549: long cycle, closed as completed.
  - private:97b772f2#6728, private:97b772f2#6729: closed as completed; the duplicate-title peer cannot be identified (AUD-003).
  - private:97b772f2#6330: closed PR with many review rounds; no evidence of a problem in metadata.

## Metrics Appendix

- API calls: rest=127 graphql=14 failed=0
- Items in window: 155; flagged: 56; deep-reviewed: 56; blocked: 109
- Left out at the model input size cap: new blocked 0; flagged 0; clean sample 0; known blocked 0
- Open earlier audit report PRs (window re-read): 0
- engine rc: 0
- model attempt: 1
- model cost: unavailable
- model seconds: 555
- model tokens: unavailable
