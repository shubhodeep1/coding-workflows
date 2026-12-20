<!-- issue-pr-audit: window_start=2026-12-15T06:16:46Z window_end=2026-12-16T06:41:54Z run=49731133025 repos=105 -->
# Issue/PR audit, 2026-12-15T06:16:46Z to 2026-12-16T06:41:54Z (run 49731133025)

## Executive Summary

- **Counts.** 105 repositories were audited (130 discovered, 25 archived and skipped). 156 items fell in the window. 47 were flagged and all 47 got a deep review. 112 items are blocked: 31 newly blocked and 81 known.
- **Flagged-item verdicts.** 3 unnecessary, 4 incorrectly resolved, 1 blocked, and 39 confirmed fine. Most fine items are PRs that sat for days in the merge lease and then merged correctly.
- **Merge-lease starvation is still the main cause, and the previous report already plans it.** That plan is «A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit».
  - 11 PRs and their issues merged only after 4 to 8 days in `ai:merge-lease-wait`.
  - 8 newly blocked items are the same pattern: #11230, #11236, #11239, #11263, #11285 and #11295, plus #11091 and #11139, which were lease-starved before the review-round cap latched them.
  - 14 of the 22 known coding-workflows blocked items are lease waiters as well.
- **Biggest new cause (AUD-001): the work-in-progress cap holds every plan.** It counts every open `ai/issue-*` PR as "in review or CI", including PRs parked on the lease or on `ai:needs-human`. The count therefore sits at 22 to 35 against a cap of 5, and 15 approved-ready plans are held. Those include an `ai:priority` release fix and three orchestrator wave issues of project #11324.
- **Other new causes:**
  - **AUD-002:** a release-gate heal's locked scope misses the `stable_e2e_step_*.sh` script that holds the defect.
  - **AUD-003:** an implementation PR whose issue closed as not planned is refused the lease forever but never closed.
  - **AUD-004:** the tier-1 audit latches tracker issues (`ai:retro`, `ai:security-audit`, `ai:operator-step`) as stalled.
  - **AUD-005:** a partial-delivery issue was closed as completed. The cause is not confirmed.
  - **AUD-006:** heal issues held at the counterfactual gate never expire. They used up the heal intake's open-issue budget, and a new heal report was dropped.
- **Gap in this audit's own reading:** `scripts/orchestrate_poll_process.sh` is not in this read-only checkout. Plans that touch it name functions only, without line numbers.

## Coverage

- shubhodeep1/coding-workflows: items 75, flagged 33, deep-reviewed 33, blocked 48, read failures 0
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
- private:64eb8aad: items 3, flagged 0, deep-reviewed 0, blocked 7, read failures 0
- private:1e3b8be2: items 0, flagged 0, deep-reviewed 0, blocked 2, read failures 0
- private:eebf006f: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:aa1bda27: items 0, flagged 0, deep-reviewed 0, blocked 4, read failures 0
- private:ff011075: items 14, flagged 4, deep-reviewed 4, blocked 2, read failures 0
- private:56b362ee: items 4, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:0219c49d: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- shubhodeep1/mailhub-site: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:fa127352: items 0, flagged 0, deep-reviewed 0, blocked 4, read failures 0
- private:57126e9c: items 0, flagged 0, deep-reviewed 0, blocked 2, read failures 0
- private:d2870d93: items 1, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:97b772f2: items 59, flagged 10, deep-reviewed 10, blocked 42, read failures 0
- private:f9436282: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- **Discovery:** 130 discovered, 105 audited, 25 skipped as archived, 0 excluded, `truncated_by_repo_cap=0`, no `fallback` listing. No repository was cut by the repository cap and no repository listing failed.
- **Gaps:**
  - No cursor clamps, truncated listings or read failures were reported. Every cursor is 2026-12-15T06:16:46Z.
  - `scripts/orchestrate_poll_process.sh` is absent from this checkout. Plans that touch it cite function names only.
  - Private items are metadata only, so their verdicts rest on tier-1 signals and labels alone.
- **Earlier audit report PRs:** none are open, so this window re-reads no earlier window.

## Unnecessary Items

- https://github.com/shubhodeep1/coding-workflows/issues/11274 — creator shubhodeep1 via the review loop's unreachable-findings follow-up for PR #11270 (the creating-automation field says person, but the body carries `AI_REVIEW_UNREACHABLE_FOLLOWUP pr=11270`) — filed because a security-lens finding on `.github/ai/web_egress_denylist.json` was outside the editor's reach — its only finding is `CLASSIFICATION: non-actionable`, `REJECTION_KIND: reviewer-wrong` (`gist.github.com` is already a suffix entry), yet it still cost an orphan-sweep `/reclarify` and a clarify run before closing — prev-report «A security-lens finding the consolidator verified as reviewer-wrong still files a clarify→plan follow-up that can only block»
- https://github.com/shubhodeep1/coding-workflows/issues/10802 — creator shubhodeep1 via workflow-heal:shubhodeep1 — filed for the AI Implement failure on fun-token-multi-chain#986 (solc install in the sandbox image) — the owner noted on 2026-12-06 that it had the same cause as #10795/#10801, already fixed by #10800/#10803/#10804; it then sat held at the counterfactual gate for 9 days, used up the heal intake's open-issue budget, and was closed by hand on 2026-12-16 — AUD-006
- private:97b772f2#6741 — creator unknown (metadata only) via unknown (metadata only) — not visible (metadata only) — closed with state reason `duplicate` and tier-1 `duplicate_title` — observation

## Incorrectly Resolved Items

- https://github.com/shubhodeep1/coding-workflows/issues/11294 — creator shubhodeep1 via security-audit.yml (PR security audit of #11004; the field says person) — expected the default-branch defect "red-base approval hold disabled on the unified staging path" (`plan.yml:842`) to be fixed where it lives — the plan put the fix on PR #11004's branch `ai/issue-11001` ("fix is planned on PR #11004's own branch"), and the issue closed with `ai:merged`; PR #11004 is still unmerged (#11001 is a known blocked item), so main keeps the defect, and the follow-up first deadlocked waiting on the PR it audits (see #11319) — prev-report «A PR security audit files pre-existing base-branch code as a PR finding, and the fix is planned onto the PR branch»
- https://github.com/shubhodeep1/coding-workflows/issues/11227 — creator shubhodeep1 via the unblock judge `operator_step` fix-up (`ai:unblock-fixup:v1 item=10856`) — a pipeline-code change (`MERGE_LEASE_WAITER_RECOVERY_ENABLED`) was expected either to ship or to be withdrawn together with its PR — it closed as not planned once #10856 merged, but its implementation PR #11230 stays open with `ai:merge-lease-wait`; the lease refuses it forever (`source_issue_not_planned`), it counts toward the work-in-progress cap, and it is now latched as blocked — AUD-003
- https://github.com/shubhodeep1/coding-workflows/issues/10984 — creator shubhodeep1 via person — expected the issue to stay open and clarify to restart for the deferred scope, because PR #10989 used `Refs` and carries `<!-- ai:partial-delivery:v1 issue=10984 -->` with a `### Deferred scope` section (forwarding `UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED` in the poll workflow, plus the README row) — it closed `completed` with `ai:merged` 4 minutes after the merge (02:31:39 → 02:35:55), so the deferred items are dropped — AUD-005
- https://github.com/shubhodeep1/coding-workflows/issues/10832 — creator shubhodeep1 via the review loop's unreachable-findings follow-up for PR #10814 (the field says person) — expected the must-fix SECURITY finding on `.claude/hooks/prepush_affected_tests.py` (a heredoc-stripping fail-open) to be fully closed — the 05:05 plan listed three shapes that still fail open in `_heredocs_feed_only_data_readers` (`cat <<'EOF' | $SHELL`, process or command substitution, a second heredoc on the same line), yet the issue was closed `completed` 46 minutes later by owner decision Q138 A, citing commit 837db1a2 — observation (a person's decision; outside automation)

## Blocked Items

- https://github.com/shubhodeep1/coding-workflows/issues/11363 — blocked since 2026-12-16 — ai:awaiting-approval, ai:workflow-heal; counterfactual hold `UNVERIFIED` — the fix must edit `scripts/stable_e2e_step_verify_bait_removed.sh`, which the heal's locked scope does not include, so the plan cannot be auto-approved and needs a maintainer — AUD-002
  - AD-1: "The fix has to edit `scripts/stable_e2e_step_verify_bait_removed.sh`, which is outside this heal issue's locked scope". The plan expects a hold and sends the issue to the unblock fix-up route.
  - `test-and-mark-stable.yml:1791-1796` sources the script from `${RUNNER_TEMP}/stable-e2e-step-scripts/`. The intake's step-script regex (`workflow_failure_heal.py:11746`) does not recognise that path.
  - Its `duplicate_title` match with #10541 is a false alarm: the fingerprints and failing steps differ.
- https://github.com/shubhodeep1/coding-workflows/issues/3577 — blocked since 2026-12-14 — stalled_pipeline:ai:retro — this is the weekly-retro tracker issue, not a pipeline item; tier-1 latches any open `ai:*` item after 24h without an update — AUD-004
  - The body is the `ai:retro-tracker:v1` tracker managed by `workflow-log-analysis.yml`, so it has no completion state.
- https://github.com/shubhodeep1/coding-workflows/issues/10541 — blocked since 2026-12-14 — ai:awaiting-approval, ai:workflow-heal; pipeline-wip-cap hold — the work-in-progress cap holds this release-gate heal because 35 open `ai/issue-*` PRs count as in flight, most of them parked — AUD-001
  - The owner posted `/approved` at 2026-12-14T02:04, then the cap hold at 21:31 said 35 PRs were in flight against a cap of 5.
- https://github.com/shubhodeep1/coding-workflows/issues/11079 — blocked since 2026-12-14 — ai:awaiting-approval, ai:engine-claude; pipeline-wip-cap hold — the plan is ready but held by the work-in-progress cap's inflated in-flight count — AUD-001
  - It was auto-approved on 2026-12-10T18:06, was back at awaiting approval later, and got the cap hold at 2026-12-14T21:32 (35 against 5).
- https://github.com/shubhodeep1/coding-workflows/pull/11091 — blocked since 2026-12-12 — label:ai:needs-human (review-round cap, head eb8fa841) — head eb8fa841 stays unapproved while security follow-up #11341 (2 medium findings, in clarification, depends on #11338) is open, so the sweep's 10-round cap put `ai:needs-human` back 4 hours after the owner removed it — https://github.com/shubhodeep1/coding-workflows/issues/11331
  - The owner's 01:07 comment says review passed on eb8fa841 but final CI never ran; round-cap comments followed at 23:01 and 05:02.
  - The cap never fires on an approved head (`review_sweep_round_cap.sh:49-51`), so the open security findings are what keeps the head unapproved.
- https://github.com/shubhodeep1/coding-workflows/issues/11118 — blocked since 2026-12-14 — ai:awaiting-approval, ai:workflow-heal; heal_scope_plan_out_of_scope, then a wip-cap hold — the heal's frozen scope excludes the three scripts the plan must edit (`review_conflict_resolve.sh`, `workflow_failure_heal.py`, `unblock_ledger.py`), and `/approved` cannot widen it — AUD-002
  - The hold comment from 2026-12-11T11:40 says implementation would refuse these files; the cap hold came on 2026-12-14T21:32.
- https://github.com/shubhodeep1/coding-workflows/pull/11139 — blocked since 2026-12-16 — label:ai:needs-human; ai:acceptance-unmet (review-round cap, head 391bf411) — head 391bf411 drew 10 review rounds in 48h without being approved, and the audit data does not show why review would not converge — observation
  - This head replaced bec4be35, which had been lease-starved (escalations on #11135).
- https://github.com/shubhodeep1/coding-workflows/pull/11230 — blocked since 2026-12-14 — ai:acceptance-unmet, ai:merge-lease-wait — its source issue #11227 closed as not planned on 2026-12-15, so the lease skips it with `source_issue_not_planned` and nothing closes it; before that it was a lease-starved green waiter — AUD-003
  - The security pass on f0029daa was clean, and stall judges #11227 attempts 4 and 5 found no final CI.
- https://github.com/shubhodeep1/coding-workflows/pull/11236 — blocked since 2026-12-15 — ai:acceptance-unmet, ai:merge-lease-wait — this green repair PR for red main (final CI 49166528144 passed) is never granted the lease — prev-report «A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit»
  - Stall judge #11156 attempts 3 to 5 escalated it; main stays red until it merges.
- https://github.com/shubhodeep1/coding-workflows/issues/11239 — blocked since 2026-12-15 — label:ai:needs-human; ai:done — PR #11240 is green but has no final CI and waits on the lease; attempt_merge and retrigger_review changed nothing — prev-report «A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit»
  - Stall judge attempts 3 to 6, with escalation at 09:59 on 2026-12-15.
- https://github.com/shubhodeep1/coding-workflows/issues/11242 — blocked since 2026-12-14 — ai:awaiting-approval, ai:priority; pipeline-wip-cap hold — a priority promote-cycle fix is held by the inflated in-flight count, because `ai:priority` is not an exempt label — AUD-001
  - It was auto-approved on 2026-12-14T00:03, and the cap hold came at 21:33.
- https://github.com/shubhodeep1/coding-workflows/pull/11261 — blocked since 2026-12-14 — stalled_pr:conflict; rollup FAILURE — the integration PR for project #11258 conflicts with main and its CI is red; no resolver progress shows in the audit data — https://github.com/shubhodeep1/coding-workflows/issues/11273
  - #11273 (merged 2026-12-15) changes how projects recover from the integration-conflict lifetime cap; whether that frees this project is not yet visible.
- https://github.com/shubhodeep1/coding-workflows/issues/11263 — blocked since 2026-12-15 — label:ai:needs-human; ai:done — PR #11269 has final CI 49271052578 green but the lease is never granted; this PR is itself the fix for idle lease revocation — prev-report «A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit»
- https://github.com/shubhodeep1/coding-workflows/issues/11279 — blocked since 2026-12-14 — stalled_pipeline:ai:awaiting-approval — a maintainer `/approved` at 12:39 followed the `origin_unverified` automation-path hold, yet the issue stayed at awaiting approval and the audit data shows no implement run or refusal — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11285 — blocked since 2026-12-16 — label:ai:needs-human; ai:review-blocked — PR #11286 is green (final CI 49403819773) but stuck behind the lease, carrying a stale `ai:review-autofix-failed`; three recoveries did nothing — prev-report «A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit»
  - The heal report from this escalation was not filed because the heal budget was exhausted (close comments on #10802 and #11030); see AUD-006.
- https://github.com/shubhodeep1/coding-workflows/pull/11295 — blocked since 2026-12-14 — ai:merge-lease-wait — this human PR is green (rollup SUCCESS, clean security pass) but waits for the lease — prev-report «A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit»
- https://github.com/shubhodeep1/coding-workflows/issues/11296 — blocked since 2026-12-15 — label:ai:needs-human; ai:orchestrator-managed — Phase 7 PR #11297 fails on tests it inherited from the red `orchestrator/project-10453` branch (main sync 89f5f05a and conflict resolve 534e7e6e kept the branch side) — https://github.com/shubhodeep1/coding-workflows/pull/11343
- https://github.com/shubhodeep1/coding-workflows/issues/11298 — blocked since 2026-12-14 — ai:awaiting-approval, ai:engine-claude; pipeline-wip-cap hold — the plan is ready but held by the inflated in-flight count (34 against 5) — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11310 — blocked since 2026-12-15 — ai:awaiting-approval, ai:engine-claude; pipeline-wip-cap hold — the plan is ready but held (33 against 5) — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11311 — blocked since 2026-12-15 — ai:awaiting-approval, ai:engine-claude; pipeline-wip-cap hold — the plan is ready but held (33 against 5) — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11312 — blocked since 2026-12-15 — ai:awaiting-approval, ai:engine-claude; pipeline-wip-cap hold — the plan is ready but held (33 against 5) — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11319 — blocked since 2026-12-15 — ai:awaiting-approval, ai:engine-claude; pipeline-wip-cap hold — the plan (no dependency wait on the audited PR) is ready but held (31 against 5) — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11322 — blocked since 2026-12-15 — ai:awaiting-approval, ai:engine-claude; pipeline-wip-cap hold — the plan (broker peels the annotated tag) is ready but held (32 against 5) — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11323 — blocked since 2026-12-15 — ai:awaiting-approval, ai:engine-claude; pipeline-wip-cap hold — the plan is ready but held (32 against 5) — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11325 — blocked since 2026-12-15 — ai:awaiting-approval, ai:orchestrator-managed; pipeline-wip-cap hold — a wave issue of project #11324 is held, which stalls the project — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11326 — blocked since 2026-12-15 — ai:awaiting-approval, ai:orchestrator-managed; pipeline-wip-cap hold — a wave issue of project #11324 is held — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11327 — blocked since 2026-12-15 — ai:awaiting-approval, ai:orchestrator-managed; pipeline-wip-cap hold — a wave issue of project #11324 is held — AUD-001
- private:aa1bda27#16 — blocked since 2026-12-14 — stalled_pipeline:ai:retro — a retro tracker latched as stalled by the tier-1 rule — AUD-004
  - Metadata only; the `ai:retro` latch matches the tracker pattern of #3577.
- private:fa127352#38 — blocked since 2026-12-14 — stalled_pipeline:ai:retro — a retro tracker latched as stalled by the tier-1 rule — AUD-004
  - Metadata only.
- private:ff011075#1118 — blocked since 2026-12-15 — stalled_pipeline:ai:awaiting-approval — the cause cannot be determined from metadata — observation
  - Metadata only.
- private:97b772f2#6589 — blocked since 2026-12-15 — stalled_pipeline:ai:auto-heal-source — a consumer auto-heal source item latched by the tier-1 rule — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
  - Metadata only.
- private:97b772f2#6705 — blocked since 2026-12-15 — stalled_pipeline:ai:auto-heal-source — a consumer auto-heal source item latched by the tier-1 rule — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
  - Metadata only.
- private:d358a171#18 — blocked since 2026-02-03 (316 d) — stalled_pr:conflict — a conflicting PR with no activity — observation
- private:64eb8aad#316 — blocked since 2026-12-13 (3 d) — stalled_pipeline:ai:security-audit — a tracker latched as stalled — AUD-004
- private:64eb8aad#744 — blocked since 2026-11-24 (22 d) — stalled_pipeline:ai:operator-step — a tracker latched as stalled — AUD-004
- private:64eb8aad#839 — blocked since 2026-12-07 (9 d) — stalled_pipeline:ai:plan-autopilot — waits on a plan decision (metadata only) — observation
- private:64eb8aad#841 — blocked since 2026-12-07 (9 d) — stalled_pipeline:ai:plan-decision — waits on a plan decision (metadata only) — observation
- private:64eb8aad#842 — blocked since 2026-12-07 (9 d) — stalled_pipeline:ai:plan-decision — waits on a plan decision (metadata only) — observation
- private:64eb8aad#843 — blocked since 2026-12-07 (9 d) — stalled_pipeline:ai:plan-decision — waits on a plan decision (metadata only) — observation
- private:64eb8aad#844 — blocked since 2026-12-07 (9 d) — stalled_pipeline:ai:plan-decision — waits on a plan decision (metadata only) — observation
- private:1e3b8be2#482 — blocked since 2026-12-13 (3 d) — stalled_pipeline:ai:security-audit — a tracker latched as stalled — AUD-004
- private:1e3b8be2#495 — blocked since 2026-10-29 (48 d) — stalled_pipeline:ai:operator-step — a tracker latched as stalled — AUD-004
- https://github.com/shubhodeep1/coding-workflows/issues/3576 — blocked since 2026-11-29 (17 d) — label:ai:needs-human; ai:security-audit — the security-audit tracker carries a needs-human hand-over — observation
- https://github.com/shubhodeep1/coding-workflows/issues/10453 — blocked since 2026-12-09 (7 d) — label:ai:needs-human; ai:orchestrator-tracking — the project's integration branch CI is red, so Phase 7 (#11296) cannot pass — https://github.com/shubhodeep1/coding-workflows/pull/11343
- https://github.com/shubhodeep1/coding-workflows/issues/10830 — blocked since 2026-12-07 (9 d) — stalled_pipeline:ai:awaiting-approval — the `origin_unverified` automation-path hold on `.github/workflows/ci.yml` needs a maintainer `/approved` or an exact grant — observation
- https://github.com/shubhodeep1/coding-workflows/issues/10988 — blocked since 2026-12-12 (4 d) — label:ai:needs-human; ai:done — PR #10994 is a green lease waiter that never got a final CI — prev-report «A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit»
- https://github.com/shubhodeep1/coding-workflows/issues/11001 — blocked since 2026-12-12 (4 d) — label:ai:needs-human; ai:done — PR #11004 is lease-starved and now also carries security follow-up #11294 — prev-report «A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit»
- https://github.com/shubhodeep1/coding-workflows/issues/11002 — blocked since 2026-12-11 (5 d) — stalled_pipeline:ai:awaiting-approval, ai:priority, ai:workflow-heal — held at the counterfactual gate since 2026-12-09 with no expiry — AUD-006
- https://github.com/shubhodeep1/coding-workflows/issues/11003 — blocked since 2026-12-12 (4 d) — label:ai:needs-human; ai:done — done with needs-human, the same lease-wait pattern (no new evidence) — prev-report «A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit»
- https://github.com/shubhodeep1/coding-workflows/issues/11040 — blocked since 2026-12-10 (6 d) — stalled_pipeline:ai:clarification, ai:engine-claude — stalled in clarification; it covers the same two gaps as #11201 (pipeline_stall intake arm, watchdog switch forwarding) — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11057 — blocked since 2026-12-12 (4 d) — label:ai:needs-human; ai:done — PR #11062 is a lease waiter with no final CI — prev-report «A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit»
- https://github.com/shubhodeep1/coding-workflows/issues/11076 — blocked since 2026-12-10 (6 d) — stalled_pipeline:ai:engine-claude — after auto-approval on 2026-12-10 the issue has no phase label; the cause is not in the audit data — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11094 — blocked since 2026-12-12 (4 d) — label:ai:needs-human; ai:done — PR #11098 is a lease waiter with no final CI — prev-report «A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit»
- https://github.com/shubhodeep1/coding-workflows/issues/11117 — blocked since 2026-12-12 (4 d) — label:ai:needs-human; ai:clarification — waits by design for a `DEEP_VERIFY_FAILED` line from a future failing release-gate run — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11134 — blocked since 2026-12-13 (3 d) — label:ai:needs-human; ai:done — PR #11140 is a lease waiter with no final CI — prev-report «A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit»
- https://github.com/shubhodeep1/coding-workflows/issues/11135 — blocked since 2026-12-13 (3 d) — label:ai:needs-human; ai:done — PR #11139 was lease-starved and is now review-round capped (see above) — prev-report «A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit»
- https://github.com/shubhodeep1/coding-workflows/issues/11138 — blocked since 2026-12-13 (3 d) — label:ai:needs-human; ai:done — PR #11142 is a lease waiter with no final CI — prev-report «A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit»
- https://github.com/shubhodeep1/coding-workflows/issues/11143 — blocked since 2026-12-11 (5 d) — stalled_label:ai:blocked — an operator-step fix-up for #11117 that needs evidence only a person can supply — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11156 — blocked since 2026-12-15 (1 d) — label:ai:needs-human; ai:done — repair PR #11236 is green but never granted the lease — prev-report «A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit»
- https://github.com/shubhodeep1/coding-workflows/issues/11167 — blocked since 2026-12-13 (3 d) — label:ai:needs-human; ai:done — PR #11175 is a lease waiter (possibly a skip entry) — prev-report «A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit»
- https://github.com/shubhodeep1/coding-workflows/issues/11177 — blocked since 2026-12-13 (3 d) — label:ai:needs-human; ai:done — PR #11178 is a lease waiter with no final CI — prev-report «A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit»
- https://github.com/shubhodeep1/coding-workflows/issues/11183 — blocked since 2026-12-13 (3 d) — label:ai:needs-human; ai:done — PR #11189 is a lease waiter with no final CI — prev-report «A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit»
- https://github.com/shubhodeep1/coding-workflows/issues/11201 — blocked since 2026-12-14 (2 d) — label:ai:needs-human; ai:done — PR #11205 has final CI green but is never granted the lease — prev-report «A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit»
- https://github.com/shubhodeep1/coding-workflows/issues/11207 — blocked since 2026-12-14 (2 d) — stalled_pipeline:ai:awaiting-approval, ai:workflow-heal — a heal held at the counterfactual gate for PR #11086, which merged on 2026-12-15; nothing closes it — AUD-006
- private:aa1bda27#9 — blocked since 2026-11-22 (24 d) — stalled_pipeline:ai:operator-step — a tracker latched as stalled — AUD-004
- private:aa1bda27#20 — blocked since 2026-12-13 (3 d) — stalled_pipeline:ai:security-audit — a tracker latched as stalled — AUD-004
- private:aa1bda27#54 — blocked since 2026-12-14 (2 d) — stalled_pipeline:ai:operator-step — a tracker latched as stalled — AUD-004
- private:ff011075#640 — blocked since 2026-12-13 (3 d) — stalled_pipeline:ai:security-audit — a tracker latched as stalled — AUD-004
- private:fa127352#41 — blocked since 2026-11-28 (18 d) — stalled_pipeline:ai:operator-step — a tracker latched as stalled — AUD-004
- private:fa127352#50 — blocked since 2026-12-13 (3 d) — stalled_pipeline:ai:security-audit — a tracker latched as stalled — AUD-004
- private:fa127352#79 — blocked since 2026-12-04 (12 d) — stalled_pipeline:ai:operator-step — a tracker latched as stalled — AUD-004
- private:57126e9c#255 — blocked since 2026-12-13 (3 d) — stalled_pipeline:ai:security-audit — a tracker latched as stalled — AUD-004
- private:57126e9c#268 — blocked since 2026-11-25 (21 d) — stalled_pipeline:ai:operator-step — a tracker latched as stalled — AUD-004
- private:97b772f2#4572 — blocked since 2026-12-13 (3 d) — stalled_pipeline:ai:security-audit — a tracker latched as stalled — AUD-004
- private:97b772f2#6065 — blocked since 2026-12-06 (10 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6067 — blocked since 2026-12-06 (10 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6077 — blocked since 2026-12-07 (9 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6129 — blocked since 2026-12-07 (9 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6136 — blocked since 2026-12-07 (9 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6137 — blocked since 2026-12-08 (8 d) — label:ai:scope-blocked — scope-blocked (metadata only) — observation
- private:97b772f2#6161 — blocked since 2026-12-14 (2 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6221 — blocked since 2026-12-12 (4 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6239 — blocked since 2026-12-09 (7 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6244 — blocked since 2026-12-10 (6 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6253 — blocked since 2026-12-09 (7 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6260 — blocked since 2026-12-09 (7 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6268 — blocked since 2026-12-09 (7 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6273 — blocked since 2026-12-10 (6 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6284 — blocked since 2026-12-11 (5 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6285 — blocked since 2026-12-11 (5 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6287 — blocked since 2026-12-11 (5 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6288 — blocked since 2026-12-11 (5 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6299 — blocked since 2026-12-11 (5 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6300 — blocked since 2026-12-10 (6 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6307 — blocked since 2026-12-11 (5 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6320 — blocked since 2026-12-11 (5 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6324 — blocked since 2026-12-11 (5 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6325 — blocked since 2026-12-10 (6 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6328 — blocked since 2026-12-11 (5 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6330 — blocked since 2026-12-13 (3 d) — stalled_label:ai:review-blocked; rollup FAILURE — a review-blocked PR (metadata only) — observation
- private:97b772f2#6401 — blocked since 2026-12-11 (5 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6407 — blocked since 2026-12-11 (5 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6423 — blocked since 2026-12-11 (5 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6424 — blocked since 2026-12-11 (5 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6425 — blocked since 2026-12-11 (5 d) — stalled_pipeline:ai:awaiting-approval — awaiting approval (metadata only) — observation
- private:97b772f2#6464 — blocked since 2026-12-13 (3 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6501 — blocked since 2026-12-12 (4 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6540 — blocked since 2026-12-13 (3 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6552 — blocked since 2026-12-13 (3 d) — stalled_label:ai:blocked — blocked (metadata only) — observation
- private:97b772f2#6573 — blocked since 2026-12-13 (3 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6574 — blocked since 2026-12-14 (2 d) — label:ai:needs-human, ai:scope-blocked — needs a person and is scope-blocked (metadata only) — observation
- private:97b772f2#6577 — blocked since 2026-12-13 (3 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»
- private:97b772f2#6593 — blocked since 2026-12-14 (2 d) — stalled_pipeline:ai:auto-heal-source — an auto-heal source latch — prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles»

## Fix Plans

### AUD-001: The work-in-progress cap counts parked PRs as "in review or CI", so it stays at its limit and holds every ready plan

**Root cause:**
- `_pipeline_wip_cap_load_in_flight` (`scripts/plan_base_ci_gate.sh:489-516`) builds the in-flight set from every open PR whose head is `ai/issue-<N>` (the jq at `:496-502`).
- That set includes PRs that cost no reviewer panel, security audit or CI run: lease waiters (`ai:merge-lease-wait`, where review has already passed), PRs parked on `ai:needs-human`, and orphan PRs whose source issue closed as not planned (#11230).
- With about 30 such PRs open because of lease starvation, the count stayed at 22 to 35 against the cap of 5 (`PIPELINE_WIP_CAP_SOURCE_REPO_DEFAULT=5`, `:373`).
- So every automatic `/approved` is held, including `ai:priority` items and orchestrator wave issues.
- The comment at `:321-324` defines "in flight" by head ref alone. The hold text at `:831-832` then says these PRs are "already in review or CI", which is not true for parked PRs.
- The queue already treats `ai:needs-human` as paused (`PIPELINE_WIP_QUEUE_PAUSED_LABELS_JSON`, `:390`), but the in-flight set does not.

**Evidence:**
- Held plans: #10541, #11079, #11118, #11242 (`ai:priority`), #11298, #11310, #11311, #11312, #11319, #11322, #11323.
- Held orchestrator wave issues of project #11324: #11325, #11326, #11327.
- Also held: #10832 and #11294 before their manual resolution, and the sampled #11339.
- The PRs counted as in flight include lease waiters and needs-human PRs named in the stall-judge comments: #11240, #11269, #11286, #11236, #11230, #11091, #11139, #11004, #11062, #11098, #11140, #11142, #11175, #11178, #11189, #11205.

**Change:**
- `scripts/plan_base_ci_gate.sh:496-502`: drop PR rows whose `labels[].name` include any label in a new `PIPELINE_WIP_CAP_PARKED_PR_LABELS`, defaulting to `ai:merge-lease-wait,ai:needs-human,ai:destructive-blocked,ai:scope-blocked`. The default lives in the helper itself (§8), and an empty value restores today's count. The REST `pulls` listing already returns labels, so this needs no extra API call (§14).
- Update the contract comment at `:321-324`.
- Make the hold text at `:828-832` say "pull requests in review or CI (parked lease waiters and needs-human PRs excluded)".
- Log the excluded count on the existing `PIPELINE_WIP_CAP` line (for example `parked=<n>`) and register the new field through an `agents.d/` fragment.
- Optional, owner decision: add `ai:priority` to `PIPELINE_WIP_CAP_DEFAULT_EXEMPT_LABELS` (`:374`).

**Tests:**
- `tests/test_plan_base_ci_gate.py`:
  - a listing of 30 `ai/issue-*` PRs, 28 labelled `ai:merge-lease-wait` or `ai:needs-human`, yields in-flight 2 and passes;
  - an empty `PIPELINE_WIP_CAP_PARKED_PR_LABELS` keeps today's count;
  - a truncated listing still fails open.

**Expected saving:** about 15 held plans (3 of them orchestrator waves) can be auto-approved again on the next stall tick, with no manual `/approved`.

**Risk:** more implement runs start at once while many waiters later get the lease. Lease holders are bounded by `MERGE_LEASE_MAX_HOLDERS` (2), so CI load from waiters stays bounded. The change is reversible with the variable.

**Existing tracking:** none. Prev-report «A red-main heal raised from a non-`push` CI run gets no `red-main-group` header, so the WIP cap holds it» covers only one exemption, not the in-flight count.

### AUD-002: A heal's locked scope misses the release-gate step script that holds the defect

**Root cause:**
- The intake widens a heal's frozen scope to the scripts the failing step runs (`_heal_scope_source_step_scripts`, `scripts/workflow_failure_heal_intake.sh:3906-3996`, which calls `heal_scope_source_step_scripts`, `scripts/workflow_failure_heal.py:11764-11792`).
- The candidate regex `_HEAL_SOURCE_STEP_SCRIPT_RE` (`workflow_failure_heal.py:11746`) only recognises `scripts/…` and `${SUPPORT_SCRIPTS_DIR…}/…`.
- `test-and-mark-stable.yml` steps source their bodies as `STABLE_E2E_STEP_SCRIPT="${RUNNER_TEMP}/stable-e2e-step-scripts/stable_e2e_step_<name>.sh"` (for example `.github/workflows/test-and-mark-stable.yml:1791-1796`), so no script is added.
- The fallback glob `heal_scope_step_script_glob` (`workflow_failure_heal.py:5220-5226`) maps that workflow to `scripts/test_and_mark_stable_step_*.sh`. No such file exists; the real scripts are `scripts/stable_e2e_step_*.sh`.
- Heals that were already filed (#11118, from before the step-script widening) are never re-scoped.

**Evidence:**
- #11363: AD-1 says the fix "has to edit `scripts/stable_e2e_step_verify_bait_removed.sh`, which is outside this heal issue's locked scope".
- #10975: the unblock judge re-issued #10965 because "this heal issue's frozen scope leaves out the two scripts that hold the defect" (`stable_e2e_step_wait_review.sh`, `dispatch_and_watch_workflow_run.sh`).
- #11118: held at `heal_scope_plan_out_of_scope` since 2026-12-11.

**Change:**
- `scripts/workflow_failure_heal.py:11746`: add the alternatives `\$\{RUNNER_TEMP\}/stable-e2e-step-scripts/` and `"\$\{RUNNER_TEMP\}/stable-e2e-step-scripts/`, mapped to `scripts/<name>`. The existing `_safe_heal_path` and `exists` checks at `:11789` still apply.
- `:5220-5226`: add a small override map so that `.github/workflows/test-and-mark-stable.yml` becomes `scripts/stable_e2e_step_*.sh`, keeping `_HEAL_SCOPE_STEP_GLOB_RE` (`:5217`) valid.
- Check whether `heal_scope_recovery_check` (`:5511`) can re-run step-script widening on `/reclarify` for an open heal held at `heal_scope_plan_out_of_scope`. If it can, wire it; if not, leave #11118 to a manual `/reclarify`.

**Tests:**
- `tests/test_workflow_failure_heal.py`:
  - a run whose failed step is "Phase 4b: Verify editor restored canary (pytest + retry)" adds `scripts/stable_e2e_step_verify_bait_removed.sh`;
  - the glob for `test-and-mark-stable.yml` matches the `stable_e2e_step_` prefix;
  - a path outside `scripts/` is still rejected.

**Expected saving:** release-gate heals become auto-approvable instead of needing an unblock re-issue (#10965 to #10975) or a maintainer, which cuts at least one clarify/plan cycle and about a day of release delay per heal.

**Risk:** the scope grows by at most `HEAL_SCOPE_STEP_SCRIPTS_MAX` (4) files that actually ran in the failing step. Low.

**Existing tracking:** an earlier audit's step-script widening (comment at `workflow_failure_heal_intake.sh:3906`, Refs #11209) introduced this mechanism. Prev-report «A consumer-sourced workflow-heal scope can never include the `workflow-templates/` twin of the consumer's managed wrapper» is a different gap.

### AUD-003: An implementation PR whose source issue closed as not planned stays open forever

**Root cause:**
- `_merge_lease_not_planned_source_prs` (`scripts/pr_checks_lib.sh:4967-4992`) and its callers in the lease tick (`scripts/review_merge_train.sh:1847-1850`, `:2786-2895`) refuse the lease to a waiter whose source issue is `CLOSED`/`NOT_PLANNED`, logging `source_issue_not_planned`.
- Nothing closes the PR or removes `ai:merge-lease-wait`. It stays open, counts toward the work-in-progress cap (AUD-001), and is latched as blocked.
- The unblock judge's `operator_step` fix-ups make this common: a pipeline-code fix is filed against one stuck item and closed as not planned once that item resolves, while its PR is still open.

**Evidence:**
- #11227 closed as not planned at 2026-12-15T23:02 ("nothing left for this fix-up to unblock").
- PR #11230 (`ai/issue-11227`) is still open with `ai:merge-lease-wait` and is latched as blocked.

**Change:**
- In the lease tick, where `tick_not_planned` is computed (`scripts/review_merge_train.sh:2786-2789`), add a disposition behind `MERGE_LEASE_NOT_PLANNED_ORPHAN_CLOSE_ENABLED`. The default is `true` and lives in the script (§8).
- For each orphan PR, once per head:
  - remove `ai:merge-lease-wait`;
  - post one trusted comment with the marker `<!-- ai:not-planned-orphan:v1 pr=<n> issue=<m> -->`;
  - close the PR (never delete the branch, so a reopen restores it).
- Reuse the issue-state GraphQL read the tick already makes, so no new read is needed (§14).
- Log `MERGE_LEASE_ORPHAN pr=<n> issue=<m> outcome=closed|skipped reason=<r>` and register the prefix in an `agents.d/` fragment.

**Tests:**
- `tests/test_merge_lease.py`:
  - a waiter whose source issue is not planned is unlabelled, commented and closed once;
  - a second tick posts nothing;
  - the switch set to `false` keeps today's skip-only behaviour;
  - a failed issue read closes nothing.

**Expected saving:** orphan PRs leave the work-in-progress count and the blocked list without a person closing them.

**Risk:** this closes a PR a person might still want, for example a still-useful systemic fix. It is mitigated by the comment and by being reopenable; the owner may prefer a `ai:needs-human` hand-over instead of the close.

**Existing tracking:** none.

### AUD-004: Tier-1 audit rules latch tracker issues (`ai:retro`, `ai:security-audit`, `ai:operator-step`) as stalled

**Root cause:**
- `blocked_latch` (`scripts/issue_pr_audit.py:945-970`) returns `stalled_pipeline:<labels>` for any open item that carries an `ai:` label and has gone `stall_hours` (24, `:218`) without an update (`:967-969`).
- Long-lived tracker issues carry such labels by design and have no completion state: the weekly-retro tracker (`ai:retro`), the security-audit tracker (`ai:security-audit`) and the operator-step tracker (`ai:operator-step`). They are reported as blocked every day.
- The only exempt label is `ai:waiting-on-dependency` (`NEVER_BLOCKED_LABEL`, `:99`).

**Evidence:**
- New in this window: #3577, private:aa1bda27#16, private:fa127352#38.
- Known: private:64eb8aad#316, #744; private:1e3b8be2#482, #495; private:aa1bda27#9, #20, #54; private:ff011075#640; private:fa127352#41, #50, #79; private:57126e9c#255, #268; private:97b772f2#4572.

**Change:**
- `scripts/issue_pr_audit.py:98-99`: add `TRACKER_LABELS = ("ai:retro", "ai:security-audit", "ai:operator-step")`, extendable through a new `ISSUE_PR_AUDIT_TRACKER_LABELS` setting with that default.
- In `blocked_latch` (`:945-970`), return `""` before the `stalled_pipeline` branch when the item is an issue carrying a tracker label and no `HARD_BLOCK_LABELS`.
- A hard label such as `ai:needs-human` (as on #3576) still latches.

**Tests:**
- `tests/test_issue_pr_audit.py`:
  - a stale open issue labelled `ai:retro` (or `ai:operator-step`) is not latched;
  - one that also carries `ai:needs-human` still latches `label:ai:needs-human`;
  - a stale `ai:awaiting-approval` issue still latches.

**Expected saving:** about 17 false blocked entries per run, and less noise in the daily digest.

**Risk:** a tracker that really is stuck would not be reported unless it carries a hard label. Low.

**Existing tracking:** related to prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles». That plan covers a different label set through the same branch of `blocked_latch`, so both can land in one change.

### AUD-005: A partial-delivery issue was closed as completed after its PR merged (cause not confirmed)

**Root cause (not confirmed):**
- PR #10989's body carries the exact `<!-- ai:partial-delivery:v1 issue=10984 -->` line, followed by `### Deferred scope (not delivered by this PR)` and bullets. That is the shape `parse_pr_body` accepts (`scripts/partial_delivery.py:735-762`).
- Both closers are meant to keep such an issue open:
  - `handle_partial_delivery_merge` in `.github/workflows/issue_pr_status.yml:303-410`, called at `:878-884`;
  - the poller's close sweep (`.github/workflows/orchestrate_poll.yml:1940`: "the close sweep leaves a bound partial-delivery PR's issue open").
- Still, #10984 closed `completed` 4 minutes after the merge.
- Candidate skips in `handle_partial_delivery_merge`:
  - `author_mismatch` (`:334-335`) or `unbound_issue` (`:320-324`), possible after the `ai:merge-base-sync:v1` update commit 9e1946cf;
  - a different closer, such as the poller sweep in `scripts/orchestrate_poll_process.sh`, which is not in this checkout.

**Evidence:** #10984 and PR #10989 (the `ai:partial-delivery:v1` marker, `Refs` rather than `Closes`, the deferred items, the merge-base sync comment at 00:47).

**Change:**
1. Read the `PARTIAL_DELIVERY mode=merge pr=10989` line, or its absence, in the `issue_pr_status.yml` run for the merge, and the poller close-sweep log for #10984, to find the closer and the skip reason.
2. Fix that gate so that a merged PR whose body has a valid partial-delivery section for its bound `ai/issue-<n>` head keeps the issue open, including after a merge-base-sync update commit.
3. Add a tier-1 signal `partial_delivery_closed` in `scripts/issue_pr_audit.py`, next to the `noop` and `long_cycle` rules at `:900-931`: a closed `completed` issue whose closing PR body carries the marker. The audit then flags such closes directly.

**Tests:**
- `tests/test_partial_delivery.py` and the `issue_pr_status` workflow tests: a merged partial PR whose head received a merge-base-sync commit keeps the issue open with `outcome=kept_open`.
- `tests/test_issue_pr_audit.py`: the new signal fires.

**Expected saving:** deferred scope is not lost silently. Here the lost item is the operator switch forwarding for `UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED`.

**Risk:** low. Validate the cause first, because the gate may be correct and another closer at fault.

**Existing tracking:** none.

### AUD-006: Heals held at the counterfactual gate never expire and use up the heal intake's open-issue budget

**Root cause:**
- `HEAL_COUNTERFACTUAL_HOLD_MAX_DAYS` (default 3, `.github/workflows/orchestrate_poll.yml:1300-1301`, `README.md:192`) is meant to escalate a held heal at 1.5 days and close it as not planned at 3 days.
- In this window held heals stayed open far longer:
  - #10802: held 2026-12-06, open 9.3 days;
  - #11030: held 2026-12-09, open 6.3 days;
  - #11002: held 2026-12-09, still open;
  - #11207: its source PR #11086 merged on 2026-12-15, and the heal is still open after an owner `/approved`.
- They count toward `WORKFLOW_HEAL_MAX_OPEN_ISSUES` (default 10; `scripts/workflow_failure_heal_intake.sh:410`, decision at `scripts/workflow_failure_heal.py:7218-7219`).
- The intake therefore returned `budget_exhausted` and dropped a new report: "the report from #11285 was not filed", per the close comments on #10802 and #11030.
- The expiry check (`_heal_counterfactual_hold_expiry_check` in `scripts/orchestrate_poll_process.sh`) is not in this checkout, so why it did not fire (skipped, kept, or never reached) is unconfirmed.
- Nothing closes a heal whose source item has since merged or closed.

**Evidence:** #10802, #11030, #11002, #11207, #11285.

**Change:**
1. Read the `HEAL_COUNTERFACTUAL_HOLD_EXPIRY issue=<n> outcome=… reason=…` lines in recent `orchestrate_poll.yml` runs for #11002 and #11207, and fix the gate that keeps them, for example a branch that is never reached or `ai:priority`/answered handling.
2. In the same expiry check, close a held heal as not planned when its `workflow-failure-heal:source` item is closed or merged and no new occurrence was recorded in `HEAL_COUNTERFACTUAL_HOLD_MAX_DAYS`. Log `reason=source_resolved`.
3. In `scripts/workflow_failure_heal.py:7218`, count only heals not held at the counterfactual or scope gates toward `max_open`, or log `held=<n>` on `budget_exhausted`. The owner decides which.

**Tests:**
- `tests/test_heal_counterfactual_hold_expiry.py`: a hold older than the maximum days with a merged source PR expires with `reason=source_resolved`.
- `tests/test_workflow_failure_heal.py`: the budget decision with 10 open issues, 4 of them held.

**Expected saving:** no dropped heal reports and no manual stale-heal cleanup sessions (two were done by hand on 2026-12-16).

**Risk:** closing a held heal that still has value. It is mitigated by requiring a resolved source and no recurrence.

**Existing tracking:** the counterfactual hold expiry already exists (#9986, `docs/plans/pipeline-human-wait-elimination-plan.md:310-314`); this plan fixes its effectiveness. The open heals #11002 and #11207 are affected items, not plans.

## Observations

- **Runner queue saturation and the shared `GH_PAT` quota** caused the underlying release-gate failure in #10541 (child runs queued 20 to 34 minutes, core quota reset at 08:07). This is environmental and on GitHub's side; the watcher defects are already the subject of #10541.
- **Project #10453.** `orchestrator/project-10453` went red after the main sync on 2026-12-14 (89f5f05a) and the conflict resolve on 2026-12-15 (534e7e6e), both of which kept the branch side. #11343 repairs the data. The audit data does not say whether the resolve was automated, so no plan is made. Re-check once #11343 merges.
- **#10832** was closed by the owner's decision (Q138 A), although its plan listed three heredoc shapes that still fail open in the pre-push hook. Re-filing is the owner's choice.
- **#11040 and #11201** describe the same follow-up (the `pipeline_stall` intake arm and forwarding the watchdog switches). #11040 has sat in clarification since 2026-12-10; closing it as a duplicate would remove one blocked item.
- **#11279:** a maintainer `/approved` did not move it out of `ai:awaiting-approval`, and the audit data has no implement run or refusal comment. A manual look at its run history is needed.
- **#11139:** the reason review does not converge on head 391bf411 is not in the audit data.
- **#11091** is held by real security findings (#11341, which depends on #11338). The round cap is acting as designed. The owner tracks the root cause in #11331.
- **Waiting on human evidence by design:** #11117 and #11143 need a `DEEP_VERIFY_FAILED` line from a future failing release-gate run.
- **Private items** (all `private:` labels, flagged or blocked) were judged from metadata only. #6741's duplicate close is reported without a cause.
- **Coverage of this audit:** `scripts/orchestrate_poll_process.sh` is absent from this checkout. Line numbers quoted from it in judge comments could not be verified.

## Clean Items

**Clean counts from the audit data:**

| Category | Count |
| --- | --- |
| ai_implement_pr_clean | 22 |
| auto_update_workflows_c4b4d6c63525_pr_clean | 3 |
| generated_chore_clean | 3 |
| human_issue_clean | 33 |
| human_pr_clean | 23 |
| orchestrator_issue_clean | 8 |
| release_gate_fixture_clean | 15 |
| workflow_heal_shubhodeep1_issue_clean | 2 |

**Sample verdicts.** Every sampled item is fine, and the tier-1 rules missed nothing:
- https://github.com/shubhodeep1/coding-workflows/issues/11339: held by the work-in-progress cap since 2026-12-15T16:04, which is under the 24h stall threshold, so it is not latched yet. It is evidence for AUD-001.
- https://github.com/shubhodeep1/coding-workflows/issues/11341: a security-audit follow-up in clarification.
- https://github.com/shubhodeep1/coding-workflows/pull/11357: a release-gate fixture PR.
- https://github.com/shubhodeep1/coding-workflows/issues/11361: a correct dependency wait on #11286.
- https://github.com/shubhodeep1/coding-workflows/issues/11372: the clarify negative-test fixture.
- private:ff011075#1143, private:97b772f2#6699, private:97b772f2#6743, private:97b772f2#6739, private:97b772f2#6740.

**Reviewed — no issue:**
- https://github.com/shubhodeep1/coding-workflows/pull/11044: merged; the long cycle came from lease starvation (prev-report «A green lease waiter that has used its one green un-park, or has no `ci/final`, stays parked with no automated exit»).
- https://github.com/shubhodeep1/coding-workflows/issues/11041: delivered by #11044; activation LIVE.
- https://github.com/shubhodeep1/coding-workflows/pull/10999: merged after the lease wait.
- https://github.com/shubhodeep1/coding-workflows/issues/10996: delivered; activation DORMANT only until the next `@stable`.
- https://github.com/shubhodeep1/coding-workflows/pull/11192: merged after the lease wait.
- https://github.com/shubhodeep1/coding-workflows/issues/11186: CI budget issue delivered by #11192.
- https://github.com/shubhodeep1/coding-workflows/pull/11086: merged after the lease wait.
- https://github.com/shubhodeep1/coding-workflows/issues/11082: delivered by #11086.
- https://github.com/shubhodeep1/coding-workflows/pull/11318: a human PR closed in favour of #11335 by owner decision.
- https://github.com/shubhodeep1/coding-workflows/pull/11084: merged after the lease wait and a merge-base sync.
- https://github.com/shubhodeep1/coding-workflows/issues/10925: delivered by #11084; the label churn came from stall recovery.
- https://github.com/shubhodeep1/coding-workflows/pull/11277: merged; 7 rounds with clean security passes.
- https://github.com/shubhodeep1/coding-workflows/issues/11273: delivered. Its duplicate title is a planned re-issue of #11203, which prev-report «Tier-1 audit rules latch consumer `ai:auto-heal-source` items as stalled and flag stall-recovery re-issues as duplicate titles» already addresses.
- https://github.com/shubhodeep1/coding-workflows/pull/10861: merged after the lease wait.
- https://github.com/shubhodeep1/coding-workflows/issues/10856: delivered by #10861.
- https://github.com/shubhodeep1/coding-workflows/pull/11122: merged after about 4 days in the lease.
- https://github.com/shubhodeep1/coding-workflows/issues/11120: delivered by #11122.
- https://github.com/shubhodeep1/coding-workflows/pull/10983: merged after the lease wait.
- https://github.com/shubhodeep1/coding-workflows/issues/10975: delivered. It was a re-issue that AUD-002 would have avoided.
- https://github.com/shubhodeep1/coding-workflows/pull/10985: merged after a merge-base sync.
- https://github.com/shubhodeep1/coding-workflows/issues/10978: delivered by #10985.
- https://github.com/shubhodeep1/coding-workflows/pull/10989: merged as a partial delivery. Its issue's close is reported under AUD-005.
- https://github.com/shubhodeep1/coding-workflows/pull/11343: an open human repair PR; the rounds are normal for its size.
- https://github.com/shubhodeep1/coding-workflows/pull/10814: a human PR, merged; activation LIVE.
- https://github.com/shubhodeep1/coding-workflows/issues/11030: correctly closed as superseded after PR #10808 merged. It was stale for 6 days (AUD-006 evidence).
- https://github.com/shubhodeep1/coding-workflows/pull/11346: an open human PR; rounds are within the norm and its security pass is clean.
- Private items, all metadata only with no contrary evidence: private:ff011075#1135, private:ff011075#1138, private:ff011075#1130, private:ff011075#1141, private:97b772f2#6174, private:97b772f2#6703, private:97b772f2#6186, private:97b772f2#6668, private:97b772f2#6722, private:97b772f2#6728, private:97b772f2#5963, private:97b772f2#6732, private:97b772f2#6729.

## Metrics Appendix

- API calls: rest=127 graphql=14 failed=0
- Items in window: 156; flagged: 47; deep-reviewed: 47; blocked: 112
- Left out at the model input size cap: new blocked 0; flagged 0; clean sample 0; known blocked 0
- Open earlier audit report PRs (window re-read): 0
- engine rc: 0
- model attempt: 1
- model cost: unavailable
- model seconds: 594
- model tokens: unavailable
