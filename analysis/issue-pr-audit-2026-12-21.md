<!-- issue-pr-audit: window_start=2026-12-19T06:37:02Z window_end=2026-12-21T06:20:34Z run=50739573958 repos=106 -->
## Executive Summary

- **Scope and counts.** 106 repositories audited (131 discovered, 25 archived and skipped). 73 flagged items: 40 in coding-workflows and 33 private. Of these, 5 are unnecessary, 6 incorrectly resolved and 2 blocked; the rest were false alarms or private items with nothing beyond metadata. There are 24 new blocked items and 46 known blocked items listed (plus 48 left out at the input cap). No read failures, no clamped cursors and no repository-cap truncation.
- **Biggest blocker is not a new cause.** The work-in-progress cap still counts every open `ai/issue-*` pull request as "in review or CI" (`scripts/plan_base_ci_gate.sh` lines 639-646). It reports 20 to 28 against a cap of 5, so ready plans wait for days: #11495, #11501, #11528, #11531, #11532, and 23 of the known blocked items. Earlier audits already planned this fix (2026-12-16 and 2026-12-18 reports) but it was never applied, because apply-analysis was stuck until PR #11475 merged on 2026-12-20. I cite those plans instead of planning the cause again.
- **New: security findings dropped without a fix (AUD-001).** A later clean single-issue audit closes security follow-ups and their fix PRs (#11543/#11562, #11570/#11612) without checking that the cited code changed. The unfiltered guidance read at `scripts/review_conflict_prepare.sh` lines 1972-1977 is still on `main`.
- **New: approved PRs never get final CI (AUD-002).** Approved, green PRs end their review with no final CI run and no `ai:final-ci-merge-pending` marker, so nothing resumes them. Affected: PR #11524 (#11513) and PR #11565 (#11560). Likely cause, not yet confirmed: two exits in `_pr_wait_for_required_checks` (`scripts/pr_checks_lib.sh` lines 2590-2611) return without marking the head.
- **New: two smaller causes.**
  - AUD-003: a re-plan after a failed post-merge check stops at "nothing to implement", and #11504 was closed as not planned while the poller tests still time out.
  - AUD-004: the heal intake opened #11587 for the Phase 7 failure that open heal #11500 already tracked; only the volatile `status=` token in the error line differed.
- **Missing context.** `scripts/orchestrate_poll_process.sh` is not in this audit checkout. Plans that touch it name functions only; the orchestrator must re-check the line ranges.

## Coverage

- shubhodeep1/coding-workflows: items 145, flagged 40, deep-reviewed 40, blocked 58, read failures 0 (status ok, cursor 2026-12-19T06:37:02Z, not clamped)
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
- private:64eb8aad: items 56, flagged 13, deep-reviewed 13, blocked 1, read failures 0
- private:1e3b8be2: items 2, flagged 0, deep-reviewed 0, blocked 1, read failures 0
- private:eebf006f: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:aa1bda27: items 2, flagged 0, deep-reviewed 0, blocked 3, read failures 0
- private:f96a5f99: items 2, flagged 1, deep-reviewed 1, blocked 0, read failures 0. Its cursor is 2026-12-20T06:20:34Z, one day later than the others, so its window is shorter. Not clamped.
- private:ff011075: items 17, flagged 5, deep-reviewed 5, blocked 1, read failures 0
- private:56b362ee: items 2, flagged 0, deep-reviewed 0, blocked 1, read failures 0
- private:0219c49d: items 0, flagged 0, deep-reviewed 0, blocked 1, read failures 0
- shubhodeep1/mailhub-site: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:fa127352: items 2, flagged 0, deep-reviewed 0, blocked 3, read failures 0
- private:57126e9c: items 2, flagged 0, deep-reviewed 0, blocked 1, read failures 0
- private:d2870d93: items 1, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:97b772f2: items 66, flagged 14, deep-reviewed 14, blocked 47, read failures 0
- private:f9436282: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- **Discovery:** 131 repositories discovered, 106 audited, 25 skipped as archived, 0 excluded. `truncated_by_repo_cap=0`, so no repository was cut by the cap. The data has no `fallback` entry, so no failed repository listing was reported.
- **Coverage gaps:**
  - No cursor clamps, truncated listings or read failures were reported for any repository.
  - 48 known blocked items were left out of the input at the size cap.
  - Private items carry metadata only, so their causes cannot be diagnosed here.
  - `scripts/orchestrate_poll_process.sh` is missing from this checkout, so poller line ranges could not be checked.
- **Open earlier audit report PRs:** none, so this window re-reads no other report's window.

## Unnecessary Items

- https://github.com/shubhodeep1/coding-workflows/pull/11393 — creator shubhodeep1 via auto:forward-merge-stable — opened on 2026-12-16 because a stable→main forward merge conflicted on `docs/INVENTORY.md` — forward-merge PR #11381 (lower number, so opened earlier) was still open and later carried all of `stable` into `main` (merged 2026-12-19 04:45); this PR ended up adding only its own resolution commits, which would have reverted 6 runner-scaler files, and was closed as superseded after 3 days red — tracking: analysis/issue-pr-audit-2026-12-17.md, plan 2 ("The forward-merge fallback keeps every resolver-merged PR open, so each stable push stacks another forward-merge PR"); the workflow reuses an open fallback PR only when it already contains the stable tip (`.github/workflows/forward-merge-stable-to-main.yml` lines 671-681)
- https://github.com/shubhodeep1/coding-workflows/issues/11557 — creator shubhodeep1 via workflow-heal:shubhodeep1 — generation-3 heal (same root fingerprint as #11502) for scheduled CI run 50511598169 on `ed806744`, which was queued about 4 hours behind the runner backlog — fix PR #11503 had already merged at 18:33, before the run executed at 20:12; the planner found nothing to implement and the watchdog closed it as already fixed — tracking: https://github.com/shubhodeep1/coding-workflows/issues/11559 (open PR #11561, superseded-by-merged-fix skip)
- https://github.com/shubhodeep1/coding-workflows/issues/11587 — creator shubhodeep1 via workflow-heal:shubhodeep1 — gen-1 heal for the Phase 7 timeout in release run 50580302014 on stable hotfix `3ac4d60` — the same Phase 7 cause was already tracked by open heal #11500, which was waiting for fix #11499 to reach `stable`; this issue got a new fingerprint only because the error line read `status=queued` instead of `status=in_progress`, and it was closed as a duplicate within 26 minutes — AUD-004
- private:97b772f2#6856 — creator not given (private metadata) via not given — not determinable from metadata — closed as duplicate (`issue_duplicate`) — observation
- private:97b772f2#6885 — creator not given (private metadata) via not given — not determinable from metadata — closed as duplicate (`issue_duplicate`) — observation

## Incorrectly Resolved Items

- https://github.com/shubhodeep1/coding-workflows/issues/11543 — creator shubhodeep1 via security-audit (single-issue pass) — expected the medium finding (judge-guidance comments read with no author filter) to be fixed or carried to the base branch — closed as "superseded by a clean security audit" of PR #11524 head `fbf433a`, but `scripts/review_conflict_prepare.sh` lines 1972-1977 on `main` still select `## Integration conflict diagnosis` comments with no `.user.login` check, while the state reads in the same block filter by `_conflict_state_login` (lines 1960-1969); the fix in PR #11562 was thrown away — AUD-001
- https://github.com/shubhodeep1/coding-workflows/pull/11562 — creator shubhodeep1 via ai-implement — expected to merge the fail-closed author filter for #11543 (pre-push gate: pass) — closed unmerged 1h45m after it opened by the follow-up retirement path, with no check that the finding's code had changed; the vulnerable selector is still on `main` — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11570 — creator shubhodeep1 via security-audit (single-issue pass) — expected the medium finding (`VALIDATION_FAIL_BODY` taken from a comment by any author) to be fixed — retired by the clean audit of PR #11565 head `5f496e7` after an approved plan and an implementation PR; this checkout lacks `scripts/orchestrate_poll_process.sh`, so whether `main` still has the unfiltered reader is not verified — AUD-001
- https://github.com/shubhodeep1/coding-workflows/pull/11612 — creator shubhodeep1 via ai-implement — expected to merge the author filter for #11570 — closed unmerged 63 minutes after it opened, by the same retirement path — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11504 — creator shubhodeep1 via person — expected the poller-test 180 s timeouts to be removed — after the fix merged, the post-merge check failed and planning was re-run; the planner answered "work is already on the planning ref; nothing to implement" while its own verify reported a listed test timing out on the planning ref; the issue was then closed as not planned, and the same file still times out in pre-push gates (PR #11612 lists `tests/test_orchestrate_poll_process.py: timeout`) — AUD-003
- https://github.com/shubhodeep1/coding-workflows/issues/11002 — creator shubhodeep1 via workflow-heal:shubhodeep1 — expected the third `stable_release_stale` heal (lineage #10324, #10758) to find and remove why no release gate ran on the stable tip — the plan was held UNVERIFIED for missing run logs, no maintainer answered, and the hold expired after 10 days, closing it as not planned with no fix and no proof the condition had cleared — tracking: analysis/issue-pr-audit-2026-12-16.md, plan 6 ("Heals held at the counterfactual gate…") and analysis/issue-pr-audit-2026-12-18.md, plan 5 ("The release CI gate names the failing CI job but not its run or job id…")

## Blocked Items

- private:1e3b8be2#495 — blocked since 2026-12-20T00:41:27Z — stalled_pipeline:ai:operator-step — the item is an operator-step tracker, which stays open by design, so the latch is a tier-1 false positive — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7 ("Tier-1 audit rules latch tracker and auto-heal-source issues as stalled")
  - Metadata only; the latch label is the tracker label.
- https://github.com/shubhodeep1/coding-workflows/pull/11236 — blocked since 2026-12-19T21:58:49Z — ai:acceptance-unmet, ai:merge-lease-wait; stalled_pr:checks_failing — a required check failed on a green-reviewed head and the lease waiter is never re-queued — https://github.com/shubhodeep1/coding-workflows/issues/11507
  - Rollup FAILURE, mergeable. The heal outcome comment (2026-12-19 03:09) opened #11507 (watchdog kind 3, required_check_failed).
  - Issue #11331 names this PR as one of its "green, unmerged" lease-stranding cases.
- https://github.com/shubhodeep1/coding-workflows/issues/11331 — blocked since 2026-12-18T04:57:04Z — ai:done, ai:needs-human — its implementation is stuck in the same lease and final-CI stranding it is meant to fix, and the stall judge escalated it — tracking: analysis/issue-pr-audit-2026-12-17.md, plan 1 ("Green merge-lease waiters wait days for a final CI run…")
  - The linked PR's state is not in the evidence.
- https://github.com/shubhodeep1/coding-workflows/issues/11495 — blocked since 2026-12-18T20:24:07Z — ai:awaiting-approval — the plan is ready but the WIP cap holds it (20 in flight, cap 5) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1 ("The work-in-progress cap counts lease waiters and needs-human PRs as 'in review or CI'…")
  - First held by the red-base hold (heal #11292, now closed), then by the WIP cap on 2026-12-18 20:24.
- https://github.com/shubhodeep1/coding-workflows/issues/11501 — blocked since 2026-12-19T05:49:43Z — ai:awaiting-approval, ai:ci-budget — the plan is ready but the WIP cap holds it (20 in flight, cap 5) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1 (WIP cap)
  - The attached log tail is a checkout TLS failure (`curl 56 GnuTLS recv error`, `bad pack header`), already covered by the 2026-12-19 audit's checkout-classifier plan.
- https://github.com/shubhodeep1/coding-workflows/issues/11511 — blocked since 2026-12-19T09:28:37Z — ai:done, ai:engine-claude — approved on 2026-12-19 05:49 and implemented, but the PR has not moved since; most likely the approved-head final-CI gap — AUD-002
  - The linked PR's state is not in the evidence. The phase is ai:done with no progress for more than 2 days.
- https://github.com/shubhodeep1/coding-workflows/issues/11512 — blocked since 2026-12-19T17:42:57Z — ai:review-blocked — the PR's review is blocked and no review-blocked judge outcome is in the evidence — observation
  - Plan approved on 2026-12-19 05:49. No later judge comment was supplied.
- https://github.com/shubhodeep1/coding-workflows/issues/11513 — blocked since 2026-12-20T02:21:26Z — ai:done, ai:engine-claude — PR #11524 is approved and green (gate pass, pr_caused=0) but has no final CI and no `ai:final-ci-merge-pending`, and neither retrigger_review nor escalate starts one — AUD-002
  - Stall judge attempts 3 and 4: final_ci.state=none and run_id=null on head `63fab77c`. The escalation was downgraded to retrigger_review, which started no run.
- https://github.com/shubhodeep1/coding-workflows/issues/11528 — blocked since 2026-12-19T09:50:32Z — ai:awaiting-approval, ai:engine-claude — the plan is ready but the WIP cap holds it (25 in flight, cap 5) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1 (WIP cap)
  - Owner comments (2026-12-19 08:50 and 09:50) added scope: the terminal marker and the cached resume state. The plan must be refreshed before implementation.
- https://github.com/shubhodeep1/coding-workflows/issues/11530 — blocked since 2026-12-19T12:12:33Z — ai:done, ai:priority — fix-up for #11400 (retrigger_review on a failed final CI after a green review); its PR has stalled, and its parent #11400 already closed when PR #11475 merged on 2026-12-20 — tracking: 2026-12-19 audit plan 2 ("Stall recovery's `retrigger_review` starts no run on an approved head whose final CI failed…")
  - This change is the implementation vehicle for that plan. Keep it open rather than closing it as an orphan.
- https://github.com/shubhodeep1/coding-workflows/issues/11531 — blocked since 2026-12-19T08:17:14Z — ai:awaiting-approval, ai:engine-claude — the plan is ready but the WIP cap holds it (27 in flight, cap 5) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1 (WIP cap)
- https://github.com/shubhodeep1/coding-workflows/issues/11532 — blocked since 2026-12-19T08:33:40Z — ai:awaiting-approval, ai:engine-claude — the plan is ready (enrichment contract reframed as a caller input) but the WIP cap holds it (27 in flight, cap 5) — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1 (WIP cap)
- https://github.com/shubhodeep1/coding-workflows/issues/11542 — blocked since 2026-12-19T15:35:49Z — ai:awaiting-approval, ai:engine-claude — security-filter change that by design needs the owner's approval (the issue body says "do not auto-approve"); the WIP cap also holds it — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11560 — blocked since 2026-12-21T05:57:51Z — ai:done, ai:needs-human — PR #11565 is approved and green (gate pass, pr_caused=0) but final CI never ran on head `b17be631`; retrigger_review and attempt_merge both started nothing, so the judge escalated — AUD-002
  - Judge attempts 3, 4 and 5: no ai:final-ci-merge-pending, final_ci none. attempt_merge's "dispatch missing final CI once" had no visible effect.
- private:56b362ee#53 — blocked since 2026-12-20T00:40:48Z — stalled_pipeline:ai:operator-step — operator-step tracker, open by design, so the latch is a false positive — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7 (tier-1 tracker latch)
- private:57126e9c#268 — blocked since 2026-12-20T00:41:35Z — stalled_pipeline:ai:operator-step — operator-step tracker, open by design, so the latch is a false positive — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7 (tier-1 tracker latch)
- private:97b772f2#6299 — blocked since 2026-12-18T20:47:27Z — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source item; tier-1 latches these as stalled — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7 (tier-1 tracker and auto-heal-source latch)
- private:97b772f2#6319 — blocked since 2026-12-19T16:40:51Z — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source item; tier-1 latches these as stalled — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6788 — blocked since 2026-12-19T04:20:21Z — stalled_pipeline:ai:engine-claude — open PR with rollup PENDING and no update past the stall window; cause not determinable from metadata — observation
- private:97b772f2#6793 — blocked since 2026-12-19T08:43:36Z — stalled_pr:conflict — open PR with a merge conflict; cause not determinable from metadata — observation
- private:97b772f2#6843 — blocked since 2026-12-20T19:41:49Z — label:ai:needs-human — escalated to a person; cause not determinable from metadata — observation
- private:97b772f2#6850 — blocked since 2026-12-19T12:43:54Z — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source item (also flagged duplicate_title); tier-1 latches these as stalled — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6853 — blocked since 2026-12-20T21:14:18Z — label:ai:needs-human — escalated to a person; cause not determinable from metadata — observation
- private:97b772f2#6867 — blocked since 2026-12-20T00:35:52Z — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source item (also flagged duplicate_title); tier-1 latches these as stalled — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7

Known blocked items (age as of 2026-12-21):

- private:d358a171#18 — blocked since 2026-02-03 — stalled_pr:conflict — long-standing conflicting PR, age 321 days — observation
- private:64eb8aad#839 — blocked since 2026-12-07 — stalled_pipeline:ai:plan-autopilot — age 14 days, cause not in metadata — observation
- https://github.com/shubhodeep1/coding-workflows/issues/3576 — blocked since 2026-11-29 — label:ai:needs-human, ai:security-audit — security audit tracker, open by design, age 22 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- https://github.com/shubhodeep1/coding-workflows/issues/3577 — blocked since 2026-12-14 — stalled_pipeline:ai:retro — weekly retro tracker, open by design, age 7 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- https://github.com/shubhodeep1/coding-workflows/issues/10453 — blocked since 2026-12-09 — label:ai:needs-human — audit-act project parked on phase 7 PR #11297 (conflict), age 12 days — observation
- https://github.com/shubhodeep1/coding-workflows/issues/10830 — blocked since 2026-12-07 — stalled_pipeline:ai:awaiting-approval — automation-path hold (origin_unverified), age 14 days — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11003 — blocked since 2026-12-12 — label:ai:needs-human — PR #11008 stranded as a lease waiter, age 9 days — tracking: analysis/issue-pr-audit-2026-12-17.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/pull/11008 — blocked since 2026-12-17 — ai:acceptance-unmet, ai:merge-lease-wait — green lease waiter with no final CI, age 4 days — tracking: analysis/issue-pr-audit-2026-12-17.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11040 — blocked since 2026-12-10 — stalled_pipeline:ai:clarification — clarification unanswered, age 11 days — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11076 — blocked since 2026-12-10 — stalled_pipeline:ai:engine-claude — approved 2026-12-10 with no later progress in the evidence, age 11 days — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11118 — blocked since 2026-12-14 — ai:awaiting-approval, ai:workflow-heal — heal-scope hold, then the WIP cap, age 7 days — https://github.com/shubhodeep1/coding-workflows/issues/11118
- https://github.com/shubhodeep1/coding-workflows/issues/11207 — blocked since 2026-12-14 — ai:awaiting-approval, ai:workflow-heal — owner approved on 2026-12-12 but it still sits in awaiting-approval, age 7 days — https://github.com/shubhodeep1/coding-workflows/issues/11207
- https://github.com/shubhodeep1/coding-workflows/issues/11239 — blocked since 2026-12-15 — label:ai:needs-human — PR #11240 stranded as a lease waiter with no final CI, age 6 days — tracking: analysis/issue-pr-audit-2026-12-17.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11279 — blocked since 2026-12-14 — stalled_pipeline:ai:awaiting-approval — `/approved` posted on 2026-12-14 12:39 but the phase never moved, age 7 days — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11296 — blocked since 2026-12-15 — label:ai:needs-human — phase 7 PR #11297 conflicting on a red integration branch, age 6 days — observation
- https://github.com/shubhodeep1/coding-workflows/pull/11297 — blocked since 2026-12-15 — stalled_pr:conflict — integration-branch conflict, age 6 days — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11298 — blocked since 2026-12-14 — stalled_pipeline:ai:awaiting-approval — WIP cap hold, age 7 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11310 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval — WIP cap hold, age 6 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11311 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval — WIP cap hold, age 6 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11312 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval — WIP cap hold, age 6 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11319 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval — WIP cap hold, age 6 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11323 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval — WIP cap hold, age 6 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11334 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval, ai:ci-budget — WIP cap hold, age 6 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11335 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval — WIP cap hold, age 6 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11336 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval — WIP cap hold, age 6 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11339 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval — WIP cap hold, age 6 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11340 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval — WIP cap hold, age 6 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11344 — blocked since 2026-12-16 — stalled_pipeline:ai:awaiting-approval — WIP cap hold, age 5 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11348 — blocked since 2026-12-16 — stalled_pipeline:ai:awaiting-approval — WIP cap hold, age 5 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11369 — blocked since 2026-12-16 — stalled_pipeline:ai:awaiting-approval — WIP cap hold, age 5 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11394 — blocked since 2026-12-16 — stalled_pipeline:ai:awaiting-approval — WIP cap hold, age 5 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11398 — blocked since 2026-12-16 — stalled_pipeline:ai:awaiting-approval — WIP cap hold, age 5 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11403 — blocked since 2026-12-17 — stalled_pipeline:ai:awaiting-approval — WIP cap hold, age 4 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11411 — blocked since 2026-12-16 — stalled_pipeline:ai:awaiting-approval — WIP cap hold, age 5 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- https://github.com/shubhodeep1/coding-workflows/issues/11430 — blocked since 2026-12-17 — stalled_pipeline:ai:awaiting-approval — WIP cap hold, age 4 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 1
- private:aa1bda27#9 — blocked since 2026-11-22 — stalled_pipeline:ai:operator-step — operator-step tracker, age 29 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:aa1bda27#16 — blocked since 2026-12-14 — stalled_pipeline:ai:retro — retro tracker, age 7 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:aa1bda27#54 — blocked since 2026-12-14 — stalled_pipeline:ai:operator-step — operator-step tracker, age 7 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:ff011075#1118 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval — awaiting approval, age 6 days, cause not in metadata — observation
- private:0219c49d#19 — blocked since 2026-12-18 — stalled_pipeline:ai:operator-step — operator-step tracker, age 3 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:fa127352#38 — blocked since 2026-12-14 — stalled_pipeline:ai:retro — retro tracker, age 7 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:fa127352#41 — blocked since 2026-11-28 — stalled_pipeline:ai:operator-step — operator-step tracker, age 23 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:fa127352#79 — blocked since 2026-12-04 — stalled_pipeline:ai:operator-step — operator-step tracker, age 17 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#5985 — blocked since 2026-12-15 — stalled_pipeline:ai:operator-step — operator-step tracker, age 6 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6065 — blocked since 2026-12-06 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 15 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7
- private:97b772f2#6067 — blocked since 2026-12-06 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source, age 15 days — tracking: analysis/issue-pr-audit-2026-12-18.md, plan 7

## Fix Plans

How earlier plans are cited above: plans from earlier audit reports are cited by file path and plan number, without their plan ids, so that no unplanned id appears on an item line. The 2026-12-16, 2026-12-17 and 2026-12-18 plans for the WIP cap, forward-merge stacking, tracker latches and lease waiters are still unapplied. Apply-analysis was stuck on project-in-flight until PR #11475 merged on 2026-12-20, so those plans should now reach the orchestrator and are not planned again here.

### AUD-001: A later clean security audit retires open security follow-ups and their fix PRs without checking that the finding's code changed

- **Root cause:** `single_pass_retire_followups` (`scripts/review_single_issue_security_pass.sh` lines 1183-1230) treats any later `status=clean` audit as superseding every earlier finding on the branch. It closes the follow-up issues and their open PRs into the branch, and the only input it uses is the clean marker. Model audits are not deterministic, so a finding the next audit fails to repeat is dropped even when its cited code is unchanged. That includes findings in pre-existing base-branch code.
- **Evidence:**
  - https://github.com/shubhodeep1/coding-workflows/issues/11543 and https://github.com/shubhodeep1/coding-workflows/pull/11562: the cited selector at `scripts/review_conflict_prepare.sh:2430` on the audited branch is still unfiltered on `main` at lines 1972-1977.
  - https://github.com/shubhodeep1/coding-workflows/issues/11570 and https://github.com/shubhodeep1/coding-workflows/pull/11612: retired the same way. Whether the code changed could not be checked, because `scripts/orchestrate_poll_process.sh` is absent from this checkout.
- **Change:** in `scripts/review_single_issue_security_pass.sh`, `single_pass_retire_followups` (lines 1193-1230 and the close loop that follows):
  1. Parse each follow-up's `- Location: \`<path>:<line>\`` line from the trusted body that `single_pass_followup_issues` already returns (lines 1126-1138).
  2. Compare that path between the audited head named in the issue (`- Audited head:`) and the clean head with a local `git diff --quiet <old> <new> -- <path>`. This adds no API call.
  3. When the path is unchanged, do not close the item. Log `outcome=followup_kept reason=location_unchanged`. Post one comment saying the finding still applies and is planned against the default branch, which hands it to the existing base-branch route covered by the 2026-12-15 audit's pre-existing-code plan.
  4. Make sure a kept follow-up does not gate the audited PR's merge, because the clean audit still governs the gate.
  5. Fail closed toward keeping: if the diff cannot be computed, keep the item open.
- **Tests:** extend the single-issue security-pass tests (`tests/test_single_issue_security_pass.py`) with three cases:
  - an unchanged cited path keeps the issue and its PR open;
  - a changed path still retires both;
  - an unparseable Location keeps the item.
- **Expected saving:** stops real medium-severity findings from silently disappearing. Two findings were dropped this window after a full plan, implement and review cycle each.
- **Risk:** follow-ups stay open longer, and the merge-side guard could hold the audited PR if decoupling is incomplete. Mitigate with the explicit "does not gate" rule and a test.
- **Existing tracking:** analysis/issue-pr-audit-2026-12-15.md, plan 4 (pre-existing base code filed as a PR finding) is related but does not cover retirement.

### AUD-002: An approved head whose final-CI dispatch is deferred or fails ends the review without the merge-pending marker, so no tick resumes it

- **Root cause (likely; confirm in the run logs):** in `_pr_wait_for_required_checks` (`scripts/pr_checks_lib.sh`), three exits return with no `_pr_final_ci_merge_pending_mark`:
  - the `PR_FINAL_CI_OUTCOME=deferred` exit (lines 2590-2594, `reason=final_ci_wiring_behind`);
  - the `dispatch_failed` exit (lines 2601-2611, `reason=final_ci_dispatch_failed`);
  - the `query_failed` budget exit (lines 2716-2719).

  The timeout exits at lines 2636, 2659 and 2731 do mark the head. Without the `ai:final-ci-merge-pending` status and label, the merge-train resume tick (`_mt_final_ci_merge_resume`, `scripts/review_merge_train.sh`) never picks the head up. The review gate's clean-same-head skip then makes stall `retrigger_review` a no-op, so the PR sits green with `final_ci=none` until a judge escalates it.
- **Evidence:**
  - https://github.com/shubhodeep1/coding-workflows/issues/11513 (PR #11524, head `63fab77c`, final_ci none, no merge-pending label, judge attempts 3-4).
  - https://github.com/shubhodeep1/coding-workflows/issues/11560 (PR #11565, head `b17be631`, the same symptom across judge attempts 3-5, then escalated).
  - Probably https://github.com/shubhodeep1/coding-workflows/issues/11511.
  - Verify with the `AUTOFIX_AUTO_MERGE_CHECKS ... reason=` line of review runs 50500734683 and 50597679659.
- **Change:**
  1. `scripts/pr_checks_lib.sh`: call `_pr_final_ci_merge_pending_mark "${pr_number}" "${head_sha}"` (guarded by `max_minutes > 0`, as at line 2636) on the `deferred`, `dispatch_failed` and `query_failed` exits.
  2. `scripts/review_merge_train.sh` `_mt_final_ci_merge_resume`: confirm that a marked head with no final CI run calls `_pr_ensure_final_ci` once per head and tick. If it does not, add that call, logging `FINAL_CI_MERGE_PENDING ... outcome=dispatched`.
  3. Stall recovery's attempt_merge path in `scripts/orchestrate_poll_process.sh` (`_standalone_attempt_merge_required_checks`, not in this checkout): log the `PR_FINAL_CI_OUTCOME` it got, so a judge can see why no run started.
- **Tests:** in `tests/test_review_final_ci.py` and `tests/test_merge_lease.py`:
  - each of the three exits leaves the marker (status and label);
  - the resume tick dispatches final CI exactly once for a marked head with no run;
  - a moved head clears the marker without merging.
- **Expected saving:** removes 3 to 5 stall-judge rounds (about 2 hours each) and one human escalation per affected PR. Two PRs this window took more than 20 hours each.
- **Risk:** a head whose CI wiring is behind could be marked repeatedly. Bound this with the existing once-per-head marker, and keep `_pr_final_ci_refused_base_update` (line 2607) as the path that moves the head.
- **Existing tracking:** related to, but distinct from, the 2026-12-19 audit's plan 2 (retrigger_review no-op after a *failed* final CI) and analysis/issue-pr-audit-2026-12-17.md, plan 1 (lease waiters). Neither covers heads that never had a final CI and carry no lease label.

### AUD-003: A re-plan after a failed post-merge check stops at "nothing to implement" because the planner sees the merged work on the planning ref

- **Root cause:**
  1. When `persist_postmerge_verify.py` grades a post-merge run `recurred` (lines 13-16), it reopens the issue in `ai:planning`, and the poller posts the generic retrigger `/answer`.
  2. The planner prompt in `scripts/run_plan_codex.sh` (lines 195-203) tells it to emit `PLAN_SELF_CHECK: BLOCKER: work is already on the planning ref; nothing to implement` whenever the work is present. Nothing tells it that a trusted `## Check after merge failed` comment (`HEADER_FAILED`, `scripts/persist_postmerge_verify.py` line 110) means the merged work did not hold.
  3. `scripts/plan_nothing_to_implement_verify.sh` then reproduces the timeout and keeps the block (step 5). The issue waits for a person, who closed it as not planned.
- **Evidence:** https://github.com/shubhodeep1/coding-workflows/issues/11504. The 2026-12-20 22:02 comment reads "post-merge check failed. Re-triggering plan generation"; the 22:26 comment reads "nothing to implement … 1 listed test(s) did not all pass on the planning ref (timeout)"; the issue was closed as not planned at 23:00. The same test file still times out (PR #11612 pre-push gate).
- **Change:**
  1. `scripts/run_plan_codex.sh` (around lines 195-203): add a rule. When the planning context contains a trusted `## Check after merge failed` comment newer than the last `ai:merged` event, the nothing-to-implement blocker is not allowed. The plan must address the failing job named in that comment.
  2. `.github/workflows/plan.yml` (the `BLOCKED_REASON` branch around line 2856): when that comment is present and the verify outcome is `blocked reason=failed|timeout`, re-run planning once with the verify note as context. Log `PLAN_NOTHING_TO_IMPLEMENT outcome=replanned reason=postmerge_recurred` (extend the existing reason vocabulary documented at `scripts/plan_nothing_to_implement_verify.sh` lines 69-72), and do not post a human-input block.
  3. Register the new reason token in an `agents.d/` fragment.
- **Tests:**
  - `tests/test_plan_clarify_blocked_output.py`: the prompt carries the new rule, and a recurred post-merge marker suppresses the block.
  - The plan-step test: a verify timeout with the marker re-plans once, and without the marker keeps today's block.
- **Expected saving:** stops fixes that did not work from being closed as not planned. In this case the 180 s poller timeouts kept costing final-CI and review rounds on unrelated PRs.
- **Risk:** possible re-plan loops. Bound to one re-plan per post-merge marker using the existing `PERSIST_MAX_APPROACHES` cap.
- **Existing tracking:** none found.

### AUD-004: The heal intake opens a new lineage for a release-gate failure that an open heal already tracks, because a run-state token changes the error signature

- **Root cause:**
  - `fingerprint()` (`scripts/workflow_failure_heal.py` lines 4564-4575) hashes the workflow, the step and `error_signature()` (lines 4529-4543).
  - `normalize_error_line` (lines 4520-4526) replaces SHAs, hashes and digits, but keeps run-state words. So `did not complete within 10m (status=in_progress)` and `(status=queued)` give different fingerprints for the same Phase 7 step and cause.
  - `cause_key()` (lines 4578-4589) groups on workflow, step and shape class. But the intake still filed #11587 as generation 1 rather than attaching it to the open #11500. Either the cause-key lookup is not run against open heals, or the shape class differed; heal intake run 50606287128 shows which.
- **Evidence:** https://github.com/shubhodeep1/coding-workflows/issues/11587 (fp `6f03…`), which duplicates https://github.com/shubhodeep1/coding-workflows/issues/11500 (fp `4616…`), same step "Phase 7: Close PR and verify cancel_on_pr_close fires". Closed by hand as a duplicate within 26 minutes.
- **Change:**
  1. `scripts/workflow_failure_heal.py`: in `normalize_error_line`, replace `status=<word>` and `conclusion=<word>` values with a placeholder, so the run state no longer splits fingerprints.
  2. In the intake's open-heal dedup (`scripts/workflow_failure_heal_intake.sh`, the step that looks for an existing heal by fingerprint), fall back to `cause_key` against open `ai:workflow-heal` issues for the same workflow file and target branch. A match records an occurrence comment on that issue instead of opening a new one. Log `WORKFLOW_HEAL skip reason=open_cause_match issue=<n>`, reusing the existing `WORKFLOW_HEAL skip reason=` shape that `scripts/workflow_failure_heal_queue.sh` parses.
- **Tests:** in `tests/test_workflow_failure_heal.py`:
  - two Phase 7 evidence texts that differ only in `status=` give one fingerprint;
  - an open heal with the same cause key absorbs a new report;
  - a different step still opens a new heal.
- **Expected saving:** one duplicate heal per repeat of a release-gate failure while the fix waits for a release, along with its clarify run and the session time spent closing it by hand.
- **Risk:** over-grouping two different causes on one step. Limit the cause-key match to open heals on the same workflow file and branch, and keep the fingerprint as the primary key.
- **Existing tracking:** https://github.com/shubhodeep1/coding-workflows/issues/11559 (open PR #11561) covers failures already fixed by a merged PR, not an open heal waiting for a release.

## Observations

- **GitHub API outage.** HTTP 503 on `pulls/<n>` failed the review run for PR #11416 (heal outcome: transient). That is a GitHub-side outage, not repository code.
- **Runner network failures.** Checkout and fetch failures (`curl 56 GnuTLS recv error`, `curl 92 HTTP/2 stream … CANCEL`) appear in the log tails attached to #11501, #11511 and #11512. Classifying them is covered by the 2026-12-19 audit's checkout-classifier plan; the outages themselves are runner-network events.
- **Hosted-runner backlog.** A scheduled CI run on `main` waited about 4 hours to start (#11557). The release CI gate gave up 7 minutes before `lint` went green (#11602, fixed by #11604 and forward-merged in PR #11609). PRs #11585 and #11607 move overflow work to droplets.
- **Approval by design.** #11542 changes a secret-file filter and by design needs the owner's approval. #11532's enrichment contract depends on a consumer plan this pipeline cannot read; the clarify answer reframed it as a caller input.
- **Missing script in this checkout.** `scripts/orchestrate_poll_process.sh` is absent here (scripts/ has `orchestrate_lib.py` and others, but not the poller). Stall judges cite lines in it (for example around 38160-38168 and 29832). Every plan touching it must be re-checked by the orchestrator.
- **Stale labels at merge.** Several PRs merged with labels that no longer applied: PR #11577 with `ai:final-ci-merge-pending`, PR #11541 with `ai:merge-lease-wait`, PR #11329 with `ai:review-autofix-failed`. This is harmless after merge and needs no plan of its own.
- **Approvals that did not take effect.** #11279 and #11207 got `/approved` from the owner on 2026-12-12 and 2026-12-14 but still carry `ai:awaiting-approval`. The evidence does not show whether a later hold re-applied the label.
- **Private items.** All private items in this window carry metadata only, so their causes cannot be diagnosed beyond their latch.

## Clean Items

**Clean counts (audit data):**
- ai_implement_pr_clean: 72
- auto_update_workflows_8ff526ddece5_pr_clean: 6
- auto_update_workflows_95bf28689388_pr_clean: 6
- auto_web_egress_review_pr_clean: 1
- generated_chore_clean: 7
- human_issue_clean: 46
- human_pr_clean: 19
- orchestrator_issue_clean: 39
- release_gate_fixture_clean: 27
- workflow_heal_shubhodeep1_issue_clean: 1

**Sample verdicts.** The tier-1 rules missed nothing in the sample:
- https://github.com/shubhodeep1/coding-workflows/issues/11548: E2E orchestrator smoke tracking issue closed by smoke cleanup. Clean.
- https://github.com/shubhodeep1/coding-workflows/pull/11541: merged implementation of #11079. Clean, though `ai:merge-lease-wait` stayed on after merge (stale label only).
- https://github.com/shubhodeep1/coding-workflows/issues/11447: merged WIP-cap priority-exemption fix. Clean.
- https://github.com/shubhodeep1/coding-workflows/issues/11588: open heal held at the counterfactual gate since 2026-12-20 12:02, still inside the stall window. Clean for now, and it is itself an open heal issue.
- https://github.com/shubhodeep1/coding-workflows/pull/11596: smoke fixture PR closed by E2E cleanup. Clean.
- https://github.com/shubhodeep1/coding-workflows/pull/11585: merged human PR. Clean (activation gaps are recorded on the PR).
- https://github.com/shubhodeep1/coding-workflows/pull/11561: open, waiting on final CI and the lease. Clean.
- private:fa127352#113: clean (metadata only).
- private:57126e9c#393: clean (metadata only).
- private:97b772f2#6893: clean (metadata only).

**Reviewed — no issue:**
- https://github.com/shubhodeep1/coding-workflows/issues/11242: long_cycle came from the lease and final-CI stalls already covered by earlier plans; merged correctly via PR #11473.
- https://github.com/shubhodeep1/coding-workflows/pull/11271: long_cycle; merged after a hand fix and the lease wait.
- https://github.com/shubhodeep1/coding-workflows/issues/11264: long_cycle and label_churn from lease waits and review-blocked swaps; delivered.
- https://github.com/shubhodeep1/coding-workflows/pull/11503: follow_up_fix is expected, since #11502's deferred scope was closed as not planned.
- https://github.com/shubhodeep1/coding-workflows/pull/11499: human fix for Phase 7; the follow-ups are the release wait (#11500).
- https://github.com/shubhodeep1/coding-workflows/issues/11502: correctly not planned; the deterministic cause was fixed by #11503 and the rest was a transient checkout failure.
- https://github.com/shubhodeep1/coding-workflows/issues/11079: long_cycle from the WIP cap hold; delivered by PR #11541.
- https://github.com/shubhodeep1/coding-workflows/pull/11509: duplicate_title against its own issue; tier-1 false positive covered by the 2026-12-19 audit's plan 6.
- https://github.com/shubhodeep1/coding-workflows/pull/11544: many_review_rounds on a large human PR; merged.
- https://github.com/shubhodeep1/coding-workflows/pull/11475: many_review_rounds; merged after the watchdog handled a final-CI failure the PR did not cause.
- https://github.com/shubhodeep1/coding-workflows/issues/11400: long_cycle came from the retrigger no-op covered by the 2026-12-19 audit's plan 2; delivered.
- https://github.com/shubhodeep1/coding-workflows/issues/11508: duplicate_title against its own PR #11509; closed as delivered.
- https://github.com/shubhodeep1/coding-workflows/pull/11556: forward-merge; merged and needed.
- https://github.com/shubhodeep1/coding-workflows/pull/11566: forward-merge that carried the newer stable commit `3ac4d60`; needed. It overlapped #11556 while both were open (the stacking covered by analysis/issue-pr-audit-2026-12-17.md, plan 2).
- https://github.com/shubhodeep1/coding-workflows/pull/11609: forward-merge of the #11602 fix; merged and needed.
- https://github.com/shubhodeep1/coding-workflows/issues/11292: red-main heal; delivered via #11469 after a conflict and a merge cycle.
- https://github.com/shubhodeep1/coding-workflows/pull/11175: long_cycle from lease waits; merged.
- https://github.com/shubhodeep1/coding-workflows/issues/11167: long_cycle; delivered.
- https://github.com/shubhodeep1/coding-workflows/pull/11471: many_review_rounds; one final-CI failure came from stale test cases (lasting fix tracked in #11554); merged.
- https://github.com/shubhodeep1/coding-workflows/issues/11417: long_cycle; delivered.
- https://github.com/shubhodeep1/coding-workflows/issues/11500: noop is expected; the heal waited for its fix to reach `stable`, then closed.
- https://github.com/shubhodeep1/coding-workflows/pull/11329: many_review_rounds and failure_label_at_close; the code was already on `main` from #11185, and the merge added the tests and docs. The failure label was stale.
- https://github.com/shubhodeep1/coding-workflows/issues/11602: heal delivered by PR #11604.
- https://github.com/shubhodeep1/coding-workflows/pull/11577: many_review_rounds; merged (stale merge-pending label).
- https://github.com/shubhodeep1/coding-workflows/issues/11601: heal approved by the owner over the counterfactual hold; delivered.
- https://github.com/shubhodeep1/coding-workflows/pull/11583: many_review_rounds on a large human runner-scaler PR; merged.
- https://github.com/shubhodeep1/coding-workflows/issues/11356: long_cycle from the WIP cap hold (analysis/issue-pr-audit-2026-12-18.md, plan 1); delivered.
- https://github.com/shubhodeep1/coding-workflows/pull/11607: open human PR still in review; not blocked.
- https://github.com/shubhodeep1/coding-workflows/issues/11457: long_cycle from the WIP cap hold; delivered.
- https://github.com/shubhodeep1/coding-workflows/pull/11416: long_cycle from the WIP cap and one transient GitHub 503; merged.
- https://github.com/shubhodeep1/coding-workflows/issues/11322: long_cycle; delivered.
- Private items whose tier-1 signal could not be checked beyond metadata, with no evidence of a problem:
  - private:64eb8aad#938, private:64eb8aad#849, private:64eb8aad#846, private:64eb8aad#841, private:64eb8aad#842, private:64eb8aad#843, private:64eb8aad#844, private:64eb8aad#941, private:64eb8aad#944, private:64eb8aad#947, private:64eb8aad#945, private:64eb8aad#956, private:64eb8aad#957
  - private:f96a5f99#2
  - private:ff011075#1162, private:ff011075#1160, private:ff011075#1170, private:ff011075#1173, private:ff011075#1176
  - private:97b772f2#6769, private:97b772f2#6768, private:97b772f2#6501, private:97b772f2#6865, private:97b772f2#6871, private:97b772f2#6883, private:97b772f2#6886, private:97b772f2#6849, private:97b772f2#6868, private:97b772f2#6896

## Metrics Appendix

- API calls: rest=137 graphql=19 failed=1
- Items in window: 297; flagged: 73; deep-reviewed: 73; blocked: 118
- Left out at the model input size cap: new blocked 0; flagged 0; clean sample 0; known blocked 48
- Open earlier audit report PRs (window re-read): 0
- engine rc: 0
- model attempt: 1
- model cost: unavailable
- model seconds: 509
- model tokens: unavailable
