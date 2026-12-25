<!-- issue-pr-audit: window_start=2026-12-17T06:15:07Z window_end=2026-12-18T06:17:43Z run=50236592797 repos=105 -->
## Executive Summary

- **Totals.** 152 items were in the window: 80 in shubhodeep1/coding-workflows and 72 in five private repositories. 42 were flagged and all 42 were deep-reviewed. Of the flagged items, 11 were unnecessary, 1 was resolved incorrectly, 1 is blocked and 29 were tier-1 false alarms. 113 items are blocked: 18 new, 94 known, plus flagged heal #11454.
- **AUD-001 (biggest cause, still not fixed).** The work-in-progress cap counts every open `ai/issue-*` PR as in flight. That includes green lease waiters and PRs parked on `ai:needs-human`. So the count sat at 15–23 against a cap of 5 all window.
  - It held 5 of the 8 new coding-workflows blocked items (#11369, #11394, #11398, #11403, #11411) and 14 known ones.
  - Heal #10541 waited 16 days behind it.
  - The 2026-12-16 report planned this exact fix. The code (`scripts/plan_base_ci_gate.sh:494-521`) has not changed, so it is planned again here.
- **AUD-002 (new).** `PIPELINE_WIP_CAP_EXEMPT_LABELS` replaces the default list instead of adding to it. The repository variable therefore drops `ai:priority`, and the owner had to post `/approved` by hand on two `ai:priority` items (#11412, #11428).
- **Forward-merge churn.**
  - The previous report's forward-merge stacking plan still applies: six superseded forward-merge PRs merged after #11422 had already carried stable. One of them, #11410, left `env_gap_check.py` in a mixed state that crashes its alert builder.
  - **AUD-003 (new):** every one of the 8 forward-merge PRs in the window conflicted on the hand-edited `docs/INVENTORY.md`, and 4 conflicted on nothing else. The fragment carry gives up on any non-fragment file.
- **Heal intake.** AUD-004: red-main grouping only covers `push` runs of `ci.yml`, so the nightly self-test filed a second heal (#11425, closed as duplicate) for a test #11292 already tracks. AUD-005: the release CI gate names the failing CI job but not its run or job id, so heal #11454 cannot get the log and sits at the counterfactual hold.
- **Judges and the audit itself.** AUD-006: stall judges treat the advisory `ai:acceptance-unmet` label as a merge blocker (#11263, #11331). AUD-007: tier-1 still marks tracker issues and `ai:auto-heal-source` items as blocked; they are 60 of the 113 blocked entries.

## Coverage

- shubhodeep1/coding-workflows: items 80, flagged 27, deep-reviewed 27, blocked 42, read failures 0.
- private:ededf892: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:93b4e916: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:d3b0a60b: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:d358a171: items 0, flagged 0, deep-reviewed 0, blocked 1, read failures 0.
- FunTokenHubs/axelar-configs: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:f6d1069f: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:5668f5e5: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:7f209803: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:65c42009: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- FunTokenHubs/ccxt: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:b55b4966: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:24ea2ca7: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:3d02ce78: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:f3124e14: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- FunTokenHubs/freqtrade: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:78e941a7: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:6a6d1fa5: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:ab5e2d8f: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:1674e8f9: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:bf594f45: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:62a8b826: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:1a12ff5e: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:6ce5e85a: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:0e317736: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:f2f1edbb: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:29da452c: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:2808a7f0: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:45ad16fa: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:1f9ae246: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:8c9a6b34: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:1faefb40: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:78f38329: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:27fae29a: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:47833e27: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:c32401c9: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:aee34434: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:3362a64b: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:b23baa89: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:97dbf470: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:6fbdfab7: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:725135b2: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:b4bdd94d: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:d50a6050: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:a17ae4e2: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:a8566cab: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:0d70e9a9: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:628047a6: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:5d57490c: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:0c7d4751: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:67503001: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:dbbb3b32: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:abaaa7dd: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:558c2d16: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:91fa4591: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:04117890: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:150f9389: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:a64c9611: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:0a47de6a: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:8fa0f406: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:18397c32: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:8654e44a: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:68c58cd6: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:0a9486bc: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:ce2df271: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:90683527: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:5219426b: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:54b71b64: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:09c50986: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:e2a3f892: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:6fcb8d06: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:0ffdd245: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:73c1da30: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:8283cd1e: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:a0a74a70: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:a7d344a1: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:817e133b: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:d111d998: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:6dba2a5c: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:787c63c6: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:c4450c33: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:83678c25: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:641fdf7f: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:d485ce79: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:4149a181: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:ce75fa04: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:c1e3d9f5: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:119e5578: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:4acdd7c6: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:49947757: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:1dfdb202: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:4978fd1c: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:64eb8aad: items 2, flagged 0, deep-reviewed 0, blocked 8, read failures 0.
- private:1e3b8be2: items 0, flagged 0, deep-reviewed 0, blocked 1, read failures 0.
- private:eebf006f: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:aa1bda27: items 0, flagged 0, deep-reviewed 0, blocked 4, read failures 0.
- private:ff011075: items 7, flagged 3, deep-reviewed 3, blocked 4, read failures 0.
- private:56b362ee: items 1, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:0219c49d: items 1, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- shubhodeep1/mailhub-site: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:fa127352: items 0, flagged 0, deep-reviewed 0, blocked 4, read failures 0.
- private:57126e9c: items 0, flagged 0, deep-reviewed 0, blocked 2, read failures 0.
- private:d2870d93: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- private:97b772f2: items 61, flagged 12, deep-reviewed 12, blocked 46, read failures 0.
- private:f9436282: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0.
- Coverage gaps:
  - Every repository has status `ok` and the cursor 2026-12-17T06:15:07Z. No cursor was clamped, no listing was truncated and no read failed.
  - Discovery found 130 repositories and audited 105. The 25 it skipped are archived. None were excluded or cut by the repository cap (`truncated_by_repo_cap=0`), and no listing fell back.
  - Private items come with metadata only, so their flagged signals cannot be deep-read (see the previous report's private-attribution plan).
- No open earlier audit report PRs are listed, so this window re-reads none.

## Unnecessary Items

- https://github.com/shubhodeep1/coding-workflows/pull/11414 — creator shubhodeep1 via auto:forward-merge-stable — opened because the forward-merge of stable a9218139 conflicted on `agents.md`, `docs/INVENTORY.md` and a test — #11422 had carried all of stable by 2026-12-17 05:22. This PR still merged at 06:18 with additions=0 and deletions=2, after 7 review rounds and 2 security passes — prev-report plan «The forward-merge fallback keeps every resolver-merged PR open, so each stable push stacks another forward-merge PR»; AUD-003
- https://github.com/shubhodeep1/coding-workflows/pull/11379 — creator shubhodeep1 via auto:forward-merge-stable — opened for stable fdf006b9 because of a conflict on `docs/INVENTORY.md` only — already superseded by #11422, it merged at 07:04 after 10 review rounds — prev-report plan «The forward-merge fallback keeps every resolver-merged PR open, so each stable push stacks another forward-merge PR»; AUD-003
- https://github.com/shubhodeep1/coding-workflows/pull/11413 — creator shubhodeep1 via auto:forward-merge-stable — opened for stable 0cc1260d (conflicts on `agents.md`, INVENTORY and a test) — superseded by #11422, it merged at 07:42 after 6 review rounds and 2 security passes; it changed one line of a test — prev-report plan «The forward-merge fallback keeps every resolver-merged PR open, so each stable push stacks another forward-merge PR»; AUD-003
- https://github.com/shubhodeep1/coding-workflows/pull/11388 — creator shubhodeep1 via auto:forward-merge-stable — opened for stable 43f3a7d4 (INVENTORY conflict only) — superseded by #11422, it merged at 07:50 after 9 review rounds, bringing resolver text written on an old base (+114/−29) — prev-report plan «The forward-merge fallback keeps every resolver-merged PR open, so each stable push stacks another forward-merge PR»; AUD-003
- https://github.com/shubhodeep1/coding-workflows/pull/11399 — creator shubhodeep1 via auto:forward-merge-stable — opened for stable f0de48ed (INVENTORY conflict only) — superseded and CONFLICTING after 9 review rounds and 4 security cycles. The review-blocked judge closed it at 08:39 as "approach needs rework"; that text does not fit a superseded forward-merge — prev-report plan «The forward-merge fallback keeps every resolver-merged PR open, so each stable push stacks another forward-merge PR»; AUD-003
- https://github.com/shubhodeep1/coding-workflows/pull/11404 — creator shubhodeep1 via auto:forward-merge-stable — opened for stable 7a2f3128 (conflicts on `agents.md`, INVENTORY and a test) — superseded by #11422, it merged at 09:12 after 7 review rounds and 2 security passes; it changed 2 lines of one test — prev-report plan «The forward-merge fallback keeps every resolver-merged PR open, so each stable push stacks another forward-merge PR»; AUD-003
- https://github.com/shubhodeep1/coding-workflows/pull/11306 — creator shubhodeep1 via person (interactive session) — opened to stop the operator-step tick from ticking human steps — PR #11185 (same fix, opened 2026-12-12 in an earlier session) merged at 20:03, and this PR was closed unmerged at 20:59 after 7 review rounds — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11466 — creator shubhodeep1 via workflow-heal:shubhodeep1 — the heal intake filed the AI Validate pre-flight failure of TFMS run 50185016905 (no Docker Compose plugin on do-runner) — the same run and causes were already tracked by #11455 (runner side) and #11464 (misleading pre-flight text), which were filed outside the intake. It was closed as duplicate 51 minutes later to free a slot in the full heal budget — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11425 — creator shubhodeep1 via workflow-heal:shubhodeep1 — Nightly Validation Self-Test on main failed `test_unblock_scan_sweep_only_mode_runs_without_tracking_work` — that same test was already red in main CI and tracked by heal #11292 (#11428's body). The nightly run gets no red-main group key, so a second heal was filed; it was closed as duplicate on 2026-12-18 and #11481 has since opened with the same title — AUD-004
- private:ff011075#1160 — creator not in the metadata (private) via unknown automation — an open PR with 1 commit — changed_files=0 and additions=0, so it carries no change; the metadata cannot name its source — prev-report plan «Private items reach the audit without creating automation, timestamps or a duplicate peer, so their duplicates cannot be attributed»
- private:97b772f2#6783 — creator not in the metadata (private) via unknown automation — filed with a title that duplicates a recent item — closed as not planned, which with `duplicate_title` points to a twin that should not have been filed — prev-report plan «Private items reach the audit without creating automation, timestamps or a duplicate peer, so their duplicates cannot be attributed»

## Incorrectly Resolved Items

- https://github.com/shubhodeep1/coding-workflows/pull/11410 — creator shubhodeep1 via auto:forward-merge-stable — expected: forward stable ca5bb1d2 (runner env-gap check) onto main without regressions — it merged at 09:21, after #11422 had carried that stable commit, with 11 review rounds. Its activation verdict found the conflict resolution "left the alert-text builder in a mixed state": `env_gap_check.py` `telegram_text` crashes when gaps and a failed repository listing occur together (`repos_failed` is an int; `logs_failed` is never returned). A stale resolver diff on an old base reached main — prev-report plan «The forward-merge fallback keeps every resolver-merged PR open, so each stable push stacks another forward-merge PR»; AUD-003

## Blocked Items

- private:64eb8aad#326 — blocked since 2026-12-17 — stalled_pipeline:ai:operator-step — operator-step tracker issue reported as stalled; a tracker has no completion state — AUD-007
  - Evidence: the only latch label is `ai:operator-step`, which the label catalog describes as a tracker of person-only steps (`scripts/label_helpers.sh:162`).
- https://github.com/shubhodeep1/coding-workflows/issues/11263 — blocked since 2026-12-15 — label:ai:needs-human — linked PR #11269 is green (final CI 49271052578 and review 49252321149 passed on 1dc4d7fa) but never got the lease; attempt_merge and retrigger_review did nothing, and the judge also asked a person to clear the advisory `ai:acceptance-unmet` label — prev-report plan «Green merge-lease waiters wait days for a final CI run, and no stall-recovery action can start one»; AUD-006
  - Evidence: stall-judge attempts 3–5 (2026-12-15 14:28 to 18:56). recovery_count rose from 2 to 4 with no new runs. The PR is the fix for lease idle revocation, so it is stuck in the deadlock it fixes.
- https://github.com/shubhodeep1/coding-workflows/issues/11331 — blocked since 2026-12-18 — label:ai:needs-human (also ai:review-blocked) — linked PR #11395 went through final-CI failure and repair rounds, then was escalated; it carries the merge-on-grant and re-queue fix for the same lease/merge stall family — prev-report plan «Green merge-lease waiters wait days for a final CI run, and no stall-recovery action can start one»; AUD-006
  - Evidence: judge attempt 3 ruled out attempt_merge partly because of `ai:acceptance-unmet`. Attempt 5 (2026-12-17 16:53) saw final CI 50071042285 pending on b1862dd5. Escalated at 2026-12-18 04:57.
- https://github.com/shubhodeep1/coding-workflows/issues/11369 — blocked since 2026-12-16 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan ready since 2026-12-16 06:08; auto-approval held by the work-in-progress cap — AUD-001
  - Evidence: cap-hold comment at 06:10 ("23 pipeline pull requests are already in review or CI (cap 5)"). This issue is the heal-budget fix the intake needs: the budget was full again on 2026-12-18 (#11362, #11466 close comments).
- https://github.com/shubhodeep1/coding-workflows/pull/11381 — blocked since 2026-12-17 — stalled_pipeline:ai:merge-lease-wait — empty forward-merge PR (changed_files=0, additions=0) for stable 5392d895 still takes a place in the main lease queue after 10 commits and 8 reviews — prev-report plan «The forward-merge fallback keeps every resolver-merged PR open, so each stable push stacks another forward-merge PR»; AUD-003
  - Evidence: the body says the conflicting file was `docs/INVENTORY.md` only; a clean security pass on 442fee1a at 2026-12-17 01:33; rollup SUCCESS.
- https://github.com/shubhodeep1/coding-workflows/issues/11394 — blocked since 2026-12-16 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan ready since 13:10; held by the work-in-progress cap — AUD-001
  - Evidence: cap-hold comment at 13:11 ("21 ... (cap 5)").
- https://github.com/shubhodeep1/coding-workflows/issues/11398 — blocked since 2026-12-16 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan ready since 13:52; held by the work-in-progress cap — AUD-001
  - Evidence: cap-hold comment at 13:54 ("20 ... (cap 5)").
- https://github.com/shubhodeep1/coding-workflows/issues/11403 — blocked since 2026-12-17 — stalled_pipeline:ai:awaiting-approval — a test-only follow-up whose dependency resolved at 05:22; plan at 05:30, then held by the work-in-progress cap — AUD-001
  - Evidence: cap-hold comment at 05:31 ("17 ... (cap 5)").
- https://github.com/shubhodeep1/coding-workflows/issues/11411 — blocked since 2026-12-16 — stalled_pipeline:ai:awaiting-approval — README-only activation-gap fix, plan ready at 16:17, held by the work-in-progress cap — AUD-001
  - Evidence: cap-hold comment at 16:18 ("23 ... (cap 5)").
- private:ff011075#1074 — blocked since 2026-12-17 — stalled_pipeline:ai:plan-autopilot — plan-autopilot status issue reported as stalled — AUD-007
  - Evidence: the catalog describes `ai:plan-autopilot` as a "Stable status issue for the plan autopilot" (`scripts/label_helpers.sh:150`).
- private:97b772f2#6319 — blocked since 2026-12-16 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue, which never enters the pipeline by design, reported as stalled — AUD-007
  - Evidence: `ai:auto-heal-source` issues are excluded from the pipeline (`workflow-templates/ai-plan.yml:28-34`).
- private:97b772f2#6745 — blocked since 2026-12-16 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
  - Evidence: same latch-only shape as #6319.
- private:97b772f2#6751 — blocked since 2026-12-16 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
  - Evidence: same latch-only shape as #6319.
- private:97b772f2#6760 — blocked since 2026-12-17 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
  - Evidence: same latch-only shape as #6319.
- private:97b772f2#6762 — blocked since 2026-12-18 — label:ai:needs-human — needs-human escalation; the cause is not visible in metadata — observation
  - Evidence: latch `label:ai:needs-human` only.
- private:97b772f2#6766 — blocked since 2026-12-18 — label:ai:needs-human — needs-human escalation; the cause is not visible in metadata — observation
  - Evidence: latch `label:ai:needs-human` only.
- private:97b772f2#6778 — blocked since 2026-12-17 — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
  - Evidence: same latch-only shape as #6319.
- private:97b772f2#6781 — blocked since 2026-12-18 — label:ai:needs-human — needs-human escalation; the cause is not visible in metadata — observation
  - Evidence: latch `label:ai:needs-human` only.
- https://github.com/shubhodeep1/coding-workflows/issues/11454 — blocked since 2026-12-17 — ai:awaiting-approval, ai:priority, ai:workflow-heal; heal-counterfactual-hold UNVERIFIED — the release gate names the failing CI job `tests-system-python (22)` but gives no CI run or job id, so neither the heal evidence nor planning could read the log, and the counterfactual gate holds the plan — AUD-005
  - Evidence: the plan (16:51) says "`scripts/release_ci_gate.sh:84` logs only `check_run_id`"; AD-1 was reframed because the log is in neither the issue nor the repository; hold comment at 16:52. `stable` stays unmarked meanwhile.
- private:d358a171#18 — blocked since 2026-02-03 (317d) — stalled_pr:conflict — conflicting PR with 0 reviews; cause not visible in metadata — observation
- private:64eb8aad#316 — blocked since 2026-12-13 (4d) — stalled_pipeline:ai:security-audit — security-audit tracker reported as stalled — AUD-007
- private:64eb8aad#744 — blocked since 2026-11-24 (24d) — stalled_pipeline:ai:operator-step — operator-step tracker reported as stalled — AUD-007
- private:64eb8aad#839 — blocked since 2026-12-07 (11d) — stalled_pipeline:ai:plan-autopilot — plan-autopilot status issue reported as stalled — AUD-007
- private:64eb8aad#841 — blocked since 2026-12-07 (10d) — stalled_pipeline:ai:plan-decision — waits for an owner decision by design (`ai:plan-decision`) — observation
- private:64eb8aad#842 — blocked since 2026-12-07 (10d) — stalled_pipeline:ai:plan-decision — waits for an owner decision by design — observation
- private:64eb8aad#843 — blocked since 2026-12-07 (10d) — stalled_pipeline:ai:plan-decision — waits for an owner decision by design — observation
- private:64eb8aad#844 — blocked since 2026-12-07 (10d) — stalled_pipeline:ai:plan-decision — waits for an owner decision by design — observation
- private:1e3b8be2#482 — blocked since 2026-12-13 (4d) — stalled_pipeline:ai:security-audit — security-audit tracker reported as stalled — AUD-007
- https://github.com/shubhodeep1/coding-workflows/issues/3576 — blocked since 2026-11-29 (19d) — label:ai:needs-human — security-audit tracker parked on `ai:needs-human`, which latches by design and needs owner triage — observation
- https://github.com/shubhodeep1/coding-workflows/issues/3577 — blocked since 2026-12-14 (3d) — stalled_pipeline:ai:retro — weekly-retro tracker reported as stalled — AUD-007
- https://github.com/shubhodeep1/coding-workflows/issues/10453 — blocked since 2026-12-09 (9d) — label:ai:needs-human — the project's last phase (#11296, PR #11297) is stuck on a conflicting PR over a red integration branch, and the repair issue #11340 is held by the work-in-progress cap — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/10830 — blocked since 2026-12-07 (11d) — stalled_pipeline:ai:awaiting-approval — automation-path plan hold (`origin_unverified`) waits for a maintainer by design — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11003 — blocked since 2026-12-12 (5d) — label:ai:needs-human — green implementation PR stuck in the lease queue — prev-report plan «Green merge-lease waiters wait days for a final CI run, and no stall-recovery action can start one»
- https://github.com/shubhodeep1/coding-workflows/issues/11040 — blocked since 2026-12-10 (8d) — stalled_pipeline:ai:clarification,ai:engine-claude — clarification unanswered since 2026-12-10; cause not visible in the audit data — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11076 — blocked since 2026-12-10 (7d) — stalled_pipeline:ai:engine-claude — auto-approved at 2026-12-10 17:25, but the issue has no phase label and no PR; the cause is not visible in the audit data (#11339 covers a related no-phase-label path) — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11079 — blocked since 2026-12-14 (3d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan held by the work-in-progress cap (35 in flight, cap 5) — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11117 — blocked since 2026-12-12 (6d) — label:ai:needs-human — needs a DEEP_VERIFY_FAILED line that only a failing release run can supply — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11118 — blocked since 2026-12-14 (3d) — stalled_pipeline:ai:awaiting-approval,ai:workflow-heal — heal plan outside its locked scope, then held by the cap — https://github.com/shubhodeep1/coding-workflows/issues/11118
- https://github.com/shubhodeep1/coding-workflows/issues/11143 — blocked since 2026-12-11 (6d) — stalled_label:ai:blocked — operator step that waits on the same missing DEEP_VERIFY_FAILED line as #11117 — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11156 — blocked since 2026-12-15 (3d) — label:ai:needs-human — green repair PR #11236 starved in the lease queue — prev-report plan «Green merge-lease waiters wait days for a final CI run, and no stall-recovery action can start one»
- https://github.com/shubhodeep1/coding-workflows/issues/11167 — blocked since 2026-12-13 (4d) — label:ai:needs-human — green PR #11175 starved in the lease queue — prev-report plan «Green merge-lease waiters wait days for a final CI run, and no stall-recovery action can start one»
- https://github.com/shubhodeep1/coding-workflows/issues/11207 — blocked since 2026-12-14 (4d) — stalled_pipeline:ai:awaiting-approval,ai:workflow-heal — owner-approved heal that never started implement after the counterfactual hold — https://github.com/shubhodeep1/coding-workflows/issues/11207
- https://github.com/shubhodeep1/coding-workflows/issues/11239 — blocked since 2026-12-15 (2d) — label:ai:needs-human — green PR #11240 starved in the lease queue — prev-report plan «Green merge-lease waiters wait days for a final CI run, and no stall-recovery action can start one»
- https://github.com/shubhodeep1/coding-workflows/pull/11261 — blocked since 2026-12-14 (3d) — stalled_pr:conflict — orchestrator integration PR for project #11258 conflicts with main and has failing checks; no resolver run shows in the data — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11264 — blocked since 2026-12-17 (1d) — label:ai:needs-human — green PR #11271 never got a final CI run in the lease queue — prev-report plan «Green merge-lease waiters wait days for a final CI run, and no stall-recovery action can start one»
- https://github.com/shubhodeep1/coding-workflows/issues/11279 — blocked since 2026-12-14 (3d) — stalled_pipeline:ai:awaiting-approval — the owner's `/approved` at 12:39 did not start implement; most likely held by the cap (not confirmed) — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11296 — blocked since 2026-12-15 (2d) — label:ai:needs-human — phase 7 PR #11297 conflicts over a red integration branch; the repair #11340 is held by the cap — AUD-001
- https://github.com/shubhodeep1/coding-workflows/pull/11297 — blocked since 2026-12-15 (2d) — stalled_pr:conflict — conflicting, with failures inherited from the integration branch; the repair #11340 is held by the cap — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11298 — blocked since 2026-12-14 (3d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan held by the work-in-progress cap — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11310 — blocked since 2026-12-15 (3d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan held by the work-in-progress cap — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11311 — blocked since 2026-12-15 (3d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan held by the work-in-progress cap — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11312 — blocked since 2026-12-15 (3d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan held by the work-in-progress cap — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11319 — blocked since 2026-12-15 (3d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan held by the work-in-progress cap — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11323 — blocked since 2026-12-15 (3d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan held by the work-in-progress cap — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11334 — blocked since 2026-12-15 (2d) — stalled_pipeline:ai:awaiting-approval,ai:ci-budget — plan held by the work-in-progress cap — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11335 — blocked since 2026-12-15 (2d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan held by the work-in-progress cap — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11336 — blocked since 2026-12-15 (2d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan held by the work-in-progress cap — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11339 — blocked since 2026-12-15 (2d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan held by the work-in-progress cap — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11340 — blocked since 2026-12-15 (2d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan held by the work-in-progress cap — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11344 — blocked since 2026-12-16 (2d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan held by the work-in-progress cap — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11348 — blocked since 2026-12-16 (2d) — stalled_pipeline:ai:awaiting-approval — plan held by the work-in-progress cap — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11356 — blocked since 2026-12-16 (2d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — plan held by the work-in-progress cap — AUD-001
- private:aa1bda27#9 — blocked since 2026-11-22 (26d) — stalled_pipeline:ai:operator-step — operator-step tracker reported as stalled — AUD-007
- private:aa1bda27#16 — blocked since 2026-12-14 (3d) — stalled_pipeline:ai:retro — retro tracker reported as stalled — AUD-007
- private:aa1bda27#20 — blocked since 2026-12-13 (4d) — stalled_pipeline:ai:security-audit — security-audit tracker reported as stalled — AUD-007
- private:aa1bda27#54 — blocked since 2026-12-14 (4d) — stalled_pipeline:ai:operator-step — operator-step tracker reported as stalled — AUD-007
- private:ff011075#640 — blocked since 2026-12-13 (4d) — stalled_pipeline:ai:security-audit — security-audit tracker reported as stalled — AUD-007
- private:ff011075#657 — blocked since 2026-12-16 (2d) — stalled_pipeline:ai:operator-step — operator-step tracker reported as stalled — AUD-007
- private:ff011075#1118 — blocked since 2026-12-15 (3d) — stalled_pipeline:ai:awaiting-approval — plan awaiting approval; cause not visible in metadata (the cap defaults to off outside coding-workflows, `scripts/plan_base_ci_gate.sh:439-444`) — observation
- private:fa127352#38 — blocked since 2026-12-14 (3d) — stalled_pipeline:ai:retro — retro tracker reported as stalled — AUD-007
- private:fa127352#41 — blocked since 2026-11-28 (19d) — stalled_pipeline:ai:operator-step — operator-step tracker reported as stalled — AUD-007
- private:fa127352#50 — blocked since 2026-12-13 (4d) — stalled_pipeline:ai:security-audit — security-audit tracker reported as stalled — AUD-007
- private:fa127352#79 — blocked since 2026-12-04 (14d) — stalled_pipeline:ai:operator-step — operator-step tracker reported as stalled — AUD-007
- private:57126e9c#255 — blocked since 2026-12-13 (4d) — stalled_pipeline:ai:security-audit — security-audit tracker reported as stalled — AUD-007
- private:57126e9c#268 — blocked since 2026-11-25 (22d) — stalled_pipeline:ai:operator-step — operator-step tracker reported as stalled — AUD-007
- private:97b772f2#4572 — blocked since 2026-12-13 (4d) — stalled_pipeline:ai:security-audit — security-audit tracker reported as stalled — AUD-007
- private:97b772f2#5985 — blocked since 2026-12-15 (2d) — stalled_pipeline:ai:operator-step — operator-step tracker reported as stalled — AUD-007
- private:97b772f2#6065 — blocked since 2026-12-06 (11d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6067 — blocked since 2026-12-06 (11d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6077 — blocked since 2026-12-07 (11d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6129 — blocked since 2026-12-07 (10d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6136 — blocked since 2026-12-07 (10d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6137 — blocked since 2026-12-08 (10d) — label:ai:scope-blocked — scope-blocked item that needs a person by design — observation
- private:97b772f2#6161 — blocked since 2026-12-14 (4d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6221 — blocked since 2026-12-12 (5d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6244 — blocked since 2026-12-10 (8d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6260 — blocked since 2026-12-09 (8d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6273 — blocked since 2026-12-10 (8d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6284 — blocked since 2026-12-11 (7d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6285 — blocked since 2026-12-11 (7d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6287 — blocked since 2026-12-11 (7d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6288 — blocked since 2026-12-11 (7d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6299 — blocked since 2026-12-11 (7d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6300 — blocked since 2026-12-10 (8d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6307 — blocked since 2026-12-11 (7d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6320 — blocked since 2026-12-11 (7d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6324 — blocked since 2026-12-11 (7d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6325 — blocked since 2026-12-10 (7d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6328 — blocked since 2026-12-11 (7d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6401 — blocked since 2026-12-11 (6d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6407 — blocked since 2026-12-11 (6d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6423 — blocked since 2026-12-11 (6d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6424 — blocked since 2026-12-11 (6d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6425 — blocked since 2026-12-11 (6d) — stalled_pipeline:ai:awaiting-approval — plan awaiting approval; cause not visible in metadata — observation
- private:97b772f2#6464 — blocked since 2026-12-13 (5d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6501 — blocked since 2026-12-12 (5d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6511 — blocked since 2026-12-15 (2d) — stalled_pipeline:ai:plan-autopilot — plan-autopilot status issue reported as stalled — AUD-007
- private:97b772f2#6515 — blocked since 2026-12-15 (2d) — stalled_pipeline:ai:plan-decision — waits for an owner decision by design — observation
- private:97b772f2#6540 — blocked since 2026-12-13 (5d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6577 — blocked since 2026-12-13 (4d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6589 — blocked since 2026-12-15 (3d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6593 — blocked since 2026-12-14 (4d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007
- private:97b772f2#6722 — blocked since 2026-12-15 (2d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source issue reported as stalled — AUD-007

## Fix Plans

### AUD-001: The work-in-progress cap counts lease waiters and needs-human PRs as "in review or CI", so it never frees a slot

**Root cause:**
- `_pipeline_wip_cap_load_in_flight` (`scripts/plan_base_ci_gate.sh:494-521`) counts every open same-repository PR whose head is `ai/issue-<N>`. The jq filter is at `:501-507`, and the contract comment at `:321-324` defines "in flight" that way.
- The count includes PRs that cost no reviewer panel, security audit or CI run at the time: green `ai:merge-lease-wait` waiters and PRs parked on `ai:needs-human`.
- Lease starvation (the previous report's lease plan) keeps many such PRs open, so the count stayed at 15–23 against the cap of 5 (`:378`).
- The hold text (`:836`) still says those PRs are "already in review or CI".
- The 2026-12-16 report proposed the same fix. These lines have not changed since.

**Evidence:**
- New blocked: #11369 (23 in flight), #11394 (21), #11398 (20), #11403 (17), #11411 (23).
- Flagged: #11412 (17; needed an owner `/approved`), #11428 (15), #11431 (17), #11425 (16), #10541 (35; plan from 2026-12-14, auto-approved only on 2026-12-18).
- Sampled: #11456 (17), #11457 (15).
- Known: #11079, #11298, #11310, #11311, #11312, #11319, #11323, #11334, #11335, #11336, #11339, #11340, #11344, #11348, #11356, plus #10453/#11296/#11297, whose repair #11340 is held.

**Change:**
- `scripts/plan_base_ci_gate.sh:501-507`: drop PR rows whose `labels[].name` include any label in a new `PIPELINE_WIP_CAP_PARKED_PR_LABELS`.
  - Default: `ai:merge-lease-wait,ai:needs-human,ai:destructive-blocked,ai:scope-blocked`. Define it next to `:379` so the helper carries its own default (§8). An explicitly empty value restores today's count.
  - The REST `pulls` listing already returns labels, so this adds no API call (§14).
- Update the comment at `:321-343`.
- Make the hold text at `:836` say lease waiters and needs-human PRs are excluded.
- Add `parked=<n>` to the `PIPELINE_WIP_CAP` log line (`:430`) and register it in an `agents.d/` fragment.
- Add a README variables row.
- No workflow change: unset means on.

**Tests:**
- `tests/test_plan_base_ci_gate.py`:
  - 23 `ai/issue-*` PRs, 20 of them labelled `ai:merge-lease-wait` or `ai:needs-human`, gives in_flight=3 and passes;
  - an empty `PIPELINE_WIP_CAP_PARKED_PR_LABELS` keeps today's count;
  - a truncated (≥100) listing still fails open.

**Expected saving:** about 20 ready plans can be auto-approved on the next stall tick, with no manual `/approved`. That includes the fixes for the lease and heal-budget problems (#11331's family, #11369, #11340).

**Risk:** more implement runs can start while waiters later take the lease. The lease bounds the number of holders, so final-CI load stays bounded. The variable makes it reversible.

**Existing tracking:** same plan as the 2026-12-16 report's work-in-progress cap plan (not landed). #11356 covers only security follow-ups.

### AUD-002: A set `PIPELINE_WIP_CAP_EXEMPT_LABELS` replaces the default list, so `ai:priority` items are held

**Root cause:**
- `_pipeline_wip_cap_exempt` (`scripts/plan_base_ci_gate.sh:470-472`) uses the variable when it is set and falls back to `PIPELINE_WIP_CAP_DEFAULT_EXEMPT_LABELS` (`:379`) only when it is empty. The contract says so at `:343` ("A set value replaces the whole list").
- coding-workflows sets the variable, so `ai:priority`, which #11390/#11402 added to the default, is not exempt there.
- This also cancels #11428's purpose, which is to add `ai:priority` to red-main heals.

**Evidence:**
- #11428: the owner's `/approved` says "this ai:priority plan should have been exempt from the WIP cap; the repo variable PIPELINE_WIP_CAP_EXEMPT_LABELS overrides the default that adds ai:priority". The issue was held at 10:53.
- #11412 (`ai:priority`): held at 2026-12-17 05:00 until the owner approved it at 06:15.
- #10541 (`ai:priority` heal): held from 2026-12-14.

**Change:**
- `scripts/plan_base_ci_gate.sh:470-472`: build the exempt set as the union of the default list and the variable's labels.
- Add `PIPELINE_WIP_CAP_EXEMPT_LABELS_MODE` (default `add`, with the default inside the helper). `replace` keeps today's behaviour for a repository that wants to drop a default.
- Update the comment at `:337-343`, add a README row and an `agents.d/` fragment.
- Log `reason=priority_exempt` unchanged.

**Tests:**
- `tests/test_plan_base_ci_gate.py`:
  - with `PIPELINE_WIP_CAP_EXEMPT_LABELS=ai:foo`, an `ai:priority` issue passes and an `ai:foo` issue passes;
  - with `..._MODE=replace`, an `ai:priority` issue is held.

**Expected saving:** red-main heals and pipeline-queue fixes start without an owner action. That is 2–3 manual approvals in this window, and it unblocks the path #11428 intended.

**Risk:** repositories that relied on replace semantics to hold `ai:priority` items lose that hold unless they set `replace`. Low.

**Existing tracking:** none. #11428 assumed the label was exempt.

### AUD-003: Every forward-merge conflicts on the hand-edited `docs/INVENTORY.md`, and the fragment carry gives up on any non-fragment file

**Root cause:**
- `.github/workflows/forward-merge-stable-to-main.yml` `_fmc_try_carry` (`:250-363`) resolves only `changelog.d/`/`agents.d/` fragment conflicts (`:259`).
- Any other unmerged path sets `_fmc_other=1` and gives up (`:262`, `:266-270`). A conflict with no fragment at all returns at `:265`.
- `docs/INVENTORY.md` is a hand-maintained table that most PRs on both branches append to, so nearly every stable push conflicts on it. Each conflict then opens a fallback PR (`:381-397`), which costs a full review panel, security passes and a lease slot, and stacks under the previous report's forward-merge plan.

**Evidence:**
- All 8 forward-merge PRs in the window list `docs/INVENTORY.md` as conflicting.
- #11379, #11381, #11388 and #11399 conflicted on it alone.
- #11404, #11410, #11413 and #11414 also conflicted on `agents.md` and one test.

**Change:**
- In `_fmc_try_carry` (`:257-270`), treat `docs/INVENTORY.md` as a carryable path.
  - Take its stages 1 to 3 (`git show :1:/:2:/:3:`) and build a line union with `git merge-file --union`.
  - Accept the result only when no table row (keyed by its first cell, the file path) appears twice with different text. Otherwise fall back as today, with `reason=inventory_row_conflict`.
- Stage it with the carried fragments and log `FORWARD_MERGE_FRAGMENT_CARRY fragment=docs/INVENTORY.md outcome=carried|fallback`.
- Gate it behind `FORWARD_MERGE_INVENTORY_CARRY_ENABLED`, default `true` in the step.
- Check `wc -c` against the 480,000-byte guard (§24); move the body to `scripts/` if needed.

**Tests:**
- `tests/test_forward_merge_fragment_carry.py`:
  - an INVENTORY-only conflict with appended rows on both sides commits a clean merge;
  - the same row path edited differently falls back to the PR;
  - INVENTORY plus a code conflict still falls back.

**Expected saving:** about half the forward-merge PRs in this window (4 of 8) would have been direct merges. Each saves 6–10 review rounds, 2–4 security passes and a lease slot.

**Risk:** a union can keep a row that one side removed. The duplicate-row check and the fallback limit this. Medium-low.

**Existing tracking:** complements the previous report's forward-merge stacking plan, which closes stacked PRs but does not prevent conflicts.

### AUD-004: Red-main heal grouping only covers `push` runs of `ci.yml`, so a scheduled or nightly failure of the same test files another heal

**Root cause:**
- `red_main_group_reason` (`scripts/workflow_failure_heal.py:4582-4598`) returns `not_default_branch_push` for any event other than `push` (`:4592`) and `not_ci_workflow` for any file other than `ci.yml` (`:4594`).
- Default-branch CI also runs on `schedule` (`CI_DEFAULT_BRANCH_RUN_EVENTS`, `:389`), and the nightly self-test (`SCHEDULED_CHECK_WORKFLOW_FILES`, `:393`) runs the same tests.
- The group key (`:4628-4630`) also hashes the workflow name, so even a nightly run that passed the event and file checks would not match a CI heal.
- Two heals are filed for one failing test, which uses up the heal budget (`max_open_issues`) and the work-in-progress queue.

**Evidence:**
- #11425 (nightly, `test_unblock_scan_sweep_only_mode_runs_without_tracking_work`) duplicates #11292 (main CI, same test per #11428's body). It was closed as duplicate on 2026-12-18.
- #11481 then opened with the same title.

**Change:**
- `scripts/workflow_failure_heal.py:4582-4630`: accept `CI_DEFAULT_BRANCH_RUN_EVENTS` and `SCHEDULED_CHECK_WORKFLOW_FILES` on the default branch.
- Add a secondary test-level key, `red-main-test=<sha256(test node id)>`. It is derived from the first `FAILED tests/…::name` or "failing tests: name" line in the already-collected evidence tail, which needs no API call.
- Match an open heal that carries the same key in the duplicate scan (`:7020-7135`, next to `red_main_group`), and record an occurrence instead of filing a new heal.
- Add the header line through `:9172-9173`.
- Gate it behind the existing `WORKFLOW_HEAL_RED_MAIN_GROUPING_ENABLED`.

**Tests:**
- `tests/test_workflow_failure_heal.py`:
  - a nightly failure naming a test that an open CI heal carries is a duplicate (`match: red_main_test`);
  - a scheduled `ci.yml` run gets a group key;
  - a non-default-branch run still gets none;
  - an evidence tail with no test id falls back to today's rule.

**Expected saving:** one duplicate heal per red-main test, which saves a clarify/plan cycle and a heal-budget slot. This window: #11425, and likely #11481.

**Risk:** a wrong test-id parse could merge two different failures. Keep the parse strict, and keep separate heals when two different test ids appear.

**Existing tracking:** an earlier report («A red-main heal raised from a non-`push` CI run gets no `red-main-group` header…») named the push-only gate for the cap exemption. That plan has not landed (`:4592` unchanged), and it did not cover duplicates.

### AUD-005: The release CI gate names the failing CI job but not its run or job id, so release-gate heals cannot read the failure and stay held

**Root cause:**
- `_rcg_failed_jobs` (`scripts/release_ci_gate.sh:259-376`) prints only sanitised job names (`failed_jobs=…`).
- The gate line (`:84`, `:402-412`) carries the gate's own `check_run_id`, not the CI run id or the failing job ids.
- The heal intake and planner therefore cannot fetch the failing job's log. The planner writes `HEAL_COUNTERFACTUAL: UNVERIFIED` and the plan is held.

**Evidence:** #11454.
- The gate line: `RELEASE_CI_GATE outcome=fail reason=conclusion_failure check_run_id=154397248820 … failed_jobs=tests-system-python__22_`.
- The planner: "the gate does not log the CI run id either (`scripts/release_ci_gate.sh:84` logs only `check_run_id`)".
- AD-1 reframed the question because the log is unavailable, and the counterfactual hold followed at 16:52. `stable` stays unmarked.

**Change:**
- `scripts/release_ci_gate.sh:343-374`: also print `failed_job_ids=<id,…>` (at most `MAX_NAMES`). A GitHub Actions check-run id is its job id. Also print `ci_run_id=<id>`, taken from the `runs.json` row whose `check_suite_id` is `owner_suite` (`:313-341`).
- Widen the validation regex at `:407` to accept the new fields, still falling back to `failed_jobs=unavailable`.
- In the heal intake's evidence collection for `test-and-mark-stable.yml` failures (`scripts/workflow_failure_heal_intake.sh`; exact function to confirm), parse those fields from the failed step log. Fetch a bounded tail (for example 200 lines) of each failed job log with one `actions/jobs/<id>/logs` read per job, at most 2 jobs, and add it to the evidence under the untrusted-data framing.

**Tests:**
- `tests/test_release_ci_gate.py`: a failing suite prints `failed_job_ids` and `ci_run_id`; malformed data still prints `failed_jobs=unavailable`.
- `tests/test_workflow_failure_heal.py`: a release-gate report with `failed_job_ids` includes the job tail in the evidence, and a missing log fails open.

**Expected saving:** release-gate heals reach a verifiable counterfactual without a person pasting logs. #11454 and the release it blocks would have planned in one pass.

**Risk:** at most 2 extra API reads per release-gate failure. Job logs are untrusted text and must keep the existing framing. Low.

**Existing tracking:** https://github.com/shubhodeep1/coding-workflows/issues/11454 is the affected heal itself. It is held, not fixing this evidence gap. The 2026-12-16 report's counterfactual-expiry plan only closes such heals.

### AUD-006: Stall judges treat the advisory `ai:acceptance-unmet` label as a merge blocker and escalate on it

**Root cause:**
- `ai:acceptance-unmet` is advisory by contract: "an unmet done-check labels the PR (advisory, not a merge gate)" (`.github/workflows/implement.yml:4708`). It is synced only after a review commit (`scripts/review_autofix_step_prepush_test_gate.sh:1374-1437`), so it often stays stale on a green head.
- The stall-judge prompt's action guidance (`prompts/mode-judge-stall-recovery.txt:46-63`) never says so. Judges are inconsistent: some call the label informational, others rule out `attempt_merge` because of it or ask a person to clear it.

**Evidence:**
- #11331 judge attempt 3: "attempt_merge is ruled out … and the PR has the ai:acceptance-unmet label"; attempt 5 repeats it.
- #11263 attempts 4–5: "A human needs to … clear the stale ai:acceptance-unmet label".
- #11087 attempt 5 lists it as a possible refusal cause.
- Sampled #11479 merged carrying the label while its body table shows every acceptance item met.

**Change:**
- `prompts/mode-judge-stall-recovery.txt` after `:63`: add the rule "`ai:acceptance-unmet` is advisory (not a merge gate). Do not rule out `attempt_merge` or choose `escalate_human` because of it, and do not ask a person to remove it."
- Mirror the rule in `prompts/_templates/mode-judge-stall-recovery.txt` and, if it lists guidance keys, `prompts/contracts/mode-judge-stall-recovery.yml`. Regenerate per the repository's prompt build.

**Tests:** the prompt contract test for the stall judge asserts the new line in the rendered prompt and the template, and the prompt parity test still passes.

**Expected saving:** fewer wasted judge rounds and fewer false `ai:needs-human` escalations on green waiters (2 items in this window).

**Risk:** none for merge safety. Merge gates are enforced in code, not by the label. Low.

**Existing tracking:** none.

### AUD-007: Tier-1 audit rules latch tracker and auto-heal-source issues as stalled

**Root cause:**
- `blocked_latch` (`scripts/issue_pr_audit.py:945-970`) returns `stalled_pipeline:<labels>` for any open item that carries any `ai:` label and has not been updated within `stall_hours` (`:967-969`). The only exemption is `ai:waiting-on-dependency` (`NEVER_BLOCKED_LABEL`, `:99`).
- Long-lived tracker issues (`ai:operator-step`, `ai:retro`, `ai:security-audit`, `ai:plan-autopilot`; catalog text at `scripts/label_helpers.sh:149-162`) have no completion state.
- `ai:auto-heal-source` issues never enter the pipeline by design (`workflow-templates/ai-plan.yml:28-34`).
- Both are reported as blocked every day.
- The 2026-12-16 report proposed the tracker part. It has not landed (`:945-970` unchanged).

**Evidence:**
- New: private:64eb8aad#326, private:ff011075#1074, private:97b772f2#6319, #6745, #6751, #6760, #6778.
- Known: 53 entries (#3577; private:64eb8aad#316, #744, #839; private:1e3b8be2#482; private:aa1bda27#9, #16, #20, #54; private:ff011075#640, #657; private:fa127352#38, #41, #50, #79; private:57126e9c#255, #268; private:97b772f2#4572, #5985, #6511 and 33 `ai:auto-heal-source` items).

**Change:**
- `scripts/issue_pr_audit.py:98-99`: add `TRACKER_LABELS = ("ai:operator-step", "ai:retro", "ai:security-audit", "ai:plan-autopilot", "ai:auto-heal-source")`, overridable through a new `ISSUE_PR_AUDIT_TRACKER_LABELS` setting next to `:219` (default as listed).
- In `blocked_latch`, return `""` before the `stalled_pipeline` branch (`:967`) for an issue carrying a tracker label and no `HARD_BLOCK_LABELS`. Hard labels (for example #3576's `ai:needs-human`) still latch.
- Keep `ai:plan-decision` latched, because it is a real wait for an owner decision.

**Tests:**
- `tests/test_issue_pr_audit.py`:
  - a stale `ai:operator-step` or `ai:auto-heal-source` issue is not latched;
  - one that also has `ai:needs-human` latches `label:ai:needs-human`;
  - a stale `ai:awaiting-approval` or `ai:plan-decision` issue still latches.

**Expected saving:** 60 false blocked entries per run, about half the blocked list, and less digest noise.

**Risk:** a stuck tracker with no hard label goes unreported. Low.

**Existing tracking:** same cause as the 2026-12-16 report's tracker-latch plan (not landed); this plan adds `ai:plan-autopilot` and `ai:auto-heal-source`.

## Observations

- #11306 duplicated #11185: two interactive sessions on 2026-12-12 and 2026-12-15 shipped the same operator-step tick fix. Nothing in the automation caused it.
- #11466 raced manually filed issues #11455 and #11464 from the same consumer run, 50185016905. The heal intake dedupes by fingerprint, and the earlier issues were filed outside the intake, so this is not an intake defect.
- The do-runner droplets' `EACCES mkdir /opt/hostedtoolcache` (#11412) and missing Docker Compose plugin (#11455) were runner-image faults. #11429 and the live runner-scaler update fixed them. They explain several consumer review-editor failures and needs-human escalations in this window.
- #11454 suspects #11412's runner-boot change as the cause of the stable `tests-system-python (22)` failure. Its plan found the tests consistent by reading them, so the cause is unconfirmed until the job log is read (AUD-005).
- #11410's merged `env_gap_check.py` crash should reach an activation-gap fix issue through the activation verifier. That issue is not in the audit data.
- Private items private:97b772f2#6762, #6766, #6781 and private:d358a171#18, and the `ai:plan-decision` / `ai:scope-blocked` waits, need owner action. Their cause is not visible from metadata.

## Clean Items

- Clean counts from the audit data:
  - ai_implement_pr_clean: 36
  - auto_update_workflows_c4b4d6c63525_pr_clean: 3
  - generated_chore_clean: 3
  - human_issue_clean: 28
  - human_pr_clean: 15
  - orchestrator_issue_clean: 12
  - release_gate_fixture_clean: 9
  - workflow_heal_shubhodeep1_issue_clean: 4
  - Total: 110.
- Sample verdicts (10; no tier-1 rule change needed):
  - https://github.com/shubhodeep1/coding-workflows/issues/11456: correct. The plan is held by the cap (AUD-001) but was not yet past the stall threshold.
  - https://github.com/shubhodeep1/coding-workflows/issues/11457: correct. Same as #11456.
  - https://github.com/shubhodeep1/coding-workflows/pull/11471: correct. It waits for final CI (`ai:final-ci-merge-pending`).
  - https://github.com/shubhodeep1/coding-workflows/pull/11479: correct. It merged with a stale advisory `ai:acceptance-unmet` while every acceptance item reads met, which is evidence for AUD-006. Not a failure label, so tier-1 is right not to flag it.
  - private:ff011075#1158, private:97b772f2#6794, #6806, #6811, #6812, #6823: correct from metadata.
- Reviewed — no issue:
  - https://github.com/shubhodeep1/coding-workflows/pull/11140 and https://github.com/shubhodeep1/coding-workflows/issues/11134: delivered. The long cycle came from lease starvation (prev-report plan «Green merge-lease waiters wait days for a final CI run, and no stall-recovery action can start one»). Activation is DORMANT until the next release, as designed.
  - https://github.com/shubhodeep1/coding-workflows/pull/11091 and https://github.com/shubhodeep1/coding-workflows/issues/11087: delivered the lease-deadlock kick. The long cycle and label churn come from the same lease plan. The forwarding gap is tracked by #11456.
  - https://github.com/shubhodeep1/coding-workflows/pull/11178 and https://github.com/shubhodeep1/coding-workflows/issues/11177: delivered after a merge-base sync; activation LIVE. The long cycle comes from the same lease plan.
  - https://github.com/shubhodeep1/coding-workflows/pull/11062 and https://github.com/shubhodeep1/coding-workflows/issues/11057: delivered after 8 days in the lease queue (same lease plan).
  - https://github.com/shubhodeep1/coding-workflows/issues/11412: closed when its fix merged. The label churn came from cap holds and the owner's `/approved` (AUD-001, AUD-002).
  - https://github.com/shubhodeep1/coding-workflows/issues/11431: delivered after an owner approval ahead of the cap (AUD-001).
  - https://github.com/shubhodeep1/coding-workflows/pull/11185: person PR, merged after 7 rounds; activation LIVE.
  - https://github.com/shubhodeep1/coding-workflows/issues/11428: delivered. The cap hold that delayed it is AUD-002.
  - https://github.com/shubhodeep1/coding-workflows/issues/11362: closed by hand after #11377 fixed the root cause. Correct, not a noop.
  - https://github.com/shubhodeep1/coding-workflows/pull/11423: person PR, merged; activation LIVE.
  - https://github.com/shubhodeep1/coding-workflows/issues/10541: implement found the work already present and closed it with no change. The 16-day wait was the cap (AUD-001).
  - https://github.com/shubhodeep1/coding-workflows/pull/11449: still in review. Its 10 rounds include conflict-resolver failures already tracked by https://github.com/shubhodeep1/coding-workflows/issues/11470.
  - Private, signal not confirmable from metadata (prev-report plan «Private items reach the audit without creating automation, timestamps or a duplicate peer, so their duplicates cannot be attributed»): private:ff011075#1154, private:ff011075#876, private:97b772f2#6500, private:97b772f2#6789, private:97b772f2#6784, private:97b772f2#6758, private:97b772f2#6715, private:97b772f2#6795, private:97b772f2#6793, private:97b772f2#6820, private:97b772f2#6804, private:97b772f2#6822, private:97b772f2#6797.

## Metrics Appendix

- API calls: rest=127 graphql=14 failed=0
- Items in window: 152; flagged: 42; deep-reviewed: 42; blocked: 112
- Left out at the model input size cap: new blocked 0; flagged 0; clean sample 0; known blocked 0
- Open earlier audit report PRs (window re-read): 0
- engine rc: 0
- model attempt: 1
- model cost: unavailable
- model seconds: 584
- model tokens: unavailable
