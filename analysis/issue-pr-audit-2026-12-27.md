<!-- issue-pr-audit: window_start=2026-12-26T06:21:38Z window_end=2026-12-27T06:15:37Z run=52066107552 repos=106 -->
# Daily issue/PR audit: 2026-12-26T06:21:38Z to 2026-12-27T06:15:37Z (run 52066107552)

## Executive Summary
- 299 items were in the window across 106 audited repositories. 83 were flagged and 80 deep-reviewed (3 flagged items in private:97b772f2 were not deep-reviewed). 12 items are blocked, 11 of them actionable. Classification: 8 unnecessary, 4 incorrectly resolved, 12 blocked, and every other flagged item fine.
- The Claude key broker outage of 2026-12-25 produced five heal issues, each from a single inconclusive failure (#12093, #12094, #12109, #12171 and the red-main #12125). All were closed as duplicates or no-ops. Open audit fix #11918 already covers this cause.
- Workflow-heal scopes still stop at the failing step's own scripts. Four heals (#12093, #12109, #12211, #11821) were held or closed as not planned because the fix needed a script one or two hops further away (AUD-001).
- Stall recovery approved plans that had waited days behind the WIP cap without checking whether the work had already landed. The result was a no-op implement run (#11643), a tests-only PR for a fix already on `main` (#11886/#12149), and a verbatim reissue (#12226) closed 17 minutes later (AUD-002).
- New blocked causes:
  - #11892 was escalated to a person while a review run on its head was still executing (AUD-003).
  - The plan autopilot's money guard matched the word "routing" in a non-financial question and parked #11851 (AUD-004).
  - The audit itself counts the plan-autopilot status tracker as blocked (AUD-006).
  - A transient identity read in implement latched #12104 as `ai:scope-blocked` (AUD-007).
- Pre-push gates in many PRs end with the direct test of the changed poller script marked `timeout`. That lets PR-caused failures reach final CI (AUD-005).

## Coverage
- private:64eb8aad private pass: items=1 actions=1
- private:97b772f2 private pass: items=5 actions=5
- private:ff011075 private pass: items=1 actions=1
- shubhodeep1/coding-workflows: items 204, flagged 56, deep-reviewed 56, blocked 4, read failures 0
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
- private:64eb8aad: items 9, flagged 2, deep-reviewed 2, blocked 1, read failures 0
- private:1e3b8be2: items 4, flagged 3, deep-reviewed 3, blocked 0, read failures 0
- private:eebf006f: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:aa1bda27: items 3, flagged 2, deep-reviewed 2, blocked 0, read failures 0
- private:f96a5f99: items 6, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:ff011075: items 2, flagged 0, deep-reviewed 0, blocked 1, read failures 0
- private:56b362ee: items 1, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:0219c49d: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- shubhodeep1/mailhub-site: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:fa127352: items 3, flagged 2, deep-reviewed 2, blocked 0, read failures 0
- private:57126e9c: items 5, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:d2870d93: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:97b772f2: items 62, flagged 18, deep-reviewed 15, blocked 5, read failures 0. **Gap:** 3 flagged items were not deep-reviewed.
- private:f9436282: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- Gaps:
  - No cursor clamp, truncated listing or read failure was reported for any repository.
  - Discovery found 131 repositories and audited 106. 25 were skipped as archived and 0 excluded. The repository cap cut none (`truncated_by_repo_cap=0`), and no repository listing fell back.
- No open earlier audit report PRs exist, so this window re-reads no earlier window.

## Unnecessary Items
- https://github.com/shubhodeep1/coding-workflows/issues/12093 — creator shubhodeep1 via workflow-heal:shubhodeep1 — filed for one inconclusive implement failure on #11600 (`CLAUDE_POOL broker_unavailable code=429`) — the failure was the 2026-12-25 Claude key broker outage, already handled by #12038 and PR #12063; it was closed as a duplicate of #12038 after a clarify loop that stopped on a heal-scope conflict — https://github.com/shubhodeep1/coding-workflows/issues/11918 (the scope conflict is AUD-001)
- https://github.com/shubhodeep1/coding-workflows/issues/12094 — creator shubhodeep1 via workflow-heal:shubhodeep1 — filed for one inconclusive plan failure on tele-funtoken-msg-scoring#6680 during the same broker outage — it duplicated #12038; the plan had already been withheld as `HEAL_COUNTERFACTUAL: UNVERIFIED` — https://github.com/shubhodeep1/coding-workflows/issues/11918
- https://github.com/shubhodeep1/coding-workflows/issues/12109 — creator shubhodeep1 via workflow-heal:shubhodeep1 — filed for one inconclusive implement failure on #11603 (broker 429) — it duplicated #12038, and its plan was held as `heal_scope_plan_out_of_scope` for `scripts/ai_engine.sh` and two other scripts — https://github.com/shubhodeep1/coding-workflows/issues/11918 (the scope hold is AUD-001)
- https://github.com/shubhodeep1/coding-workflows/issues/12171 — creator shubhodeep1 via workflow-heal:shubhodeep1 — filed for one inconclusive implement failure on #11617 (broker 429) — the outage had already ended and #12038 covered it; clarify auto-answered and the issue closed 15 minutes later as a no-op with `ai:closed` — https://github.com/shubhodeep1/coding-workflows/issues/11918
- https://github.com/shubhodeep1/coding-workflows/issues/12125 — creator shubhodeep1 via workflow-heal:shubhodeep1 — red-main heal for CI run 51858011535 at `36c339b4`, diagnosis inconclusive — the failing test (`test_review_collect_pr_metadata_helper_...`) was a shared `RUNNER_TEMP` cache leak that PR #12033 had already fixed on main; planning found nothing to implement — https://github.com/shubhodeep1/coding-workflows/issues/11918
- https://github.com/shubhodeep1/coding-workflows/issues/12211 — creator shubhodeep1 via workflow-heal:shubhodeep1 — watchdog stall heal for #11616 stuck in `ai:implementation-failed` — the real fix (remove the label when a retry starts or succeeds) needs `implement.yml` or `scripts/unblock_actions.py`, which the heal scope does not allow; it was superseded 10 minutes after filing by the hand-filed #12213 — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11643 — creator shubhodeep1 via check-triage — filed for a lint plus `tests-system-python (6)/(7)` failure on integration PR #11261 — its plan sat 5 days behind the WIP cap; stall recovery approved it on 2026-12-26 without re-checking, and implement found the fix already on the branch (empty diff, `ai:implement-success-noop`) — AUD-002
- https://github.com/shubhodeep1/coding-workflows/issues/12226 — creator shubhodeep1 via stall-recovery close_and_reissue (recorded as person) — verbatim reissue of #11886 after PR #12149 stalled — the code fix had been on main since #11940 (2026-12-24); the reissue was planned, held by the WIP cap (41 in flight) and closed by hand as already fixed 17 minutes after filing — AUD-002

## Incorrectly Resolved Items
- https://github.com/shubhodeep1/coding-workflows/issues/11886 — creator shubhodeep1 via person — expected a one-line `encodings.ascii` preload in `scripts/codex_stall_guard.sh` plus a test — the same fix had already landed via #11940 before the 5-day-old plan was approved on 2026-12-26; implement added only tests, both red-on-base targets were "unmet (passes on base)", two `retrigger_review` rounds changed nothing, and stall recovery closed and reissued it instead of closing it as delivered — AUD-002
- https://github.com/shubhodeep1/coding-workflows/pull/12149 — creator shubhodeep1 via ai-implement — expected to deliver #11886 — it was a tests-only PR for a fix already on main, kept `ai:acceptance-unmet` and was closed unmerged by stall recovery after 164 minutes in `ai:done`; the merge-queue/review loop it went through is tracked separately as #12222 (PR #12228) — AUD-002
- https://github.com/shubhodeep1/coding-workflows/issues/11821 — creator shubhodeep1 via workflow-heal:shubhodeep1 — expected the heal to fix the TFMS #6804 `conflict_resolver_combined_unverified` failure — the main cause shipped via PR #11798, but the remaining fix needed `scripts/prepush_test_gate_run.sh` and `workflow-templates/.claude/hooks/prepush_affected_tests.py`, outside the heal scope; it was closed as not planned and refiled by hand as #12219 — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11616 — creator shubhodeep1 via person — expected all three activation gaps of PR #11585 to be closed or tracked — PR #12091 said `Refs #11616` and declared deferred scope (port of the runner-scaler `/ci-overflow` handler), yet the issue closed as completed with `ai:merged` about 50 seconds after the merge; the deferred work relies on open PR #11583 — tracking: #12100 / PR #12126, partial-delivery reopen; merged 2026-12-27 00:32, effect on this close not yet verified

## Blocked Items
- https://github.com/shubhodeep1/coding-workflows/issues/11851 — blocked since 2026-12-25T06:38:59Z — ai:plan-decision; stalled_pipeline:ai:plan-decision — the plan autopilot's deterministic human-only guard matched the word "routing" in Q9, a review-autofix plan question with no money content, so it is never auto-decided — AUD-004
  - The body says "Waiting for you: Q9 (funds, trading behaviour, keys, wallets or accounts)". Q9 is about P1/D5 of `docs/plans/review-autofix-deterministic-editor-failure-resume-plan.md` and contains "terminal routing to ai:review-blocked".
  - `HUMAN_ONLY_GUARD_RE` in `scripts/plan_autopilot.py:220-226` matches a bare `routing`.
  - The previous audit already recorded an operator step for it (tracker #10858), and the item is still open.
- https://github.com/shubhodeep1/coding-workflows/issues/11892 — blocked since 2026-12-24T02:19:11Z — ai:done, ai:engine-claude, ai:needs-human; label:ai:needs-human — the stall judge escalated while review run 52060482747 for PR #12170's head was still executing, after final CI 52056113610 failed lint, orchestrate-poll (2) and tests-system-python (9) on a head whose implement and review gates were both unverified — AUD-003
  - Stall judge attempt 3 at 05:30Z and 05:42Z says "Review run 52060482747 is still in progress", then escalates because "review_waiting_for_runner is false".
  - The journal shows implement and review with gate `unverified`. The PR edits `scripts/orchestrate_poll_process.sh` and its test, and that test file is the one other PR gates in this window report as `timeout` (AUD-005).
- https://github.com/shubhodeep1/coding-workflows/issues/12084 — blocked since 2026-12-26T04:53:24Z — ai:awaiting-approval, ai:engine-claude; stalled_pipeline — the plan was withheld (`path_not_granted`) because auto-decisions AD-1 and AD-2 widened the scope to `.github/workflows/tg_group_pool.yml` and `scripts/templates/tg_group_pool_common.md`, which no `files_touched` grant covers — previous report plan "Clarify-respond auto-decides options that need protected paths outside files_touched, which no decision grant can cover"
  - The hold comment at 04:35Z carries the `ai:automation-path-plan-hold:v1 reason=path_not_granted` marker.
  - The fix needs a trusted grant: either an exact `files_touched` entry or a maintainer's approve command.
- private:97b772f2#7032 — blocked since 2026-12-25T20:09:32Z — ai:engine-claude, ai:orchestrator-tracking, ai:validated; stalled_pipeline — a validated tracking project that has not finalised; with metadata only, the cause cannot be determined — observation
  - Validated tracking projects elsewhere in the window finalised on their own (for example #12068). Re-check in the next audit.
- private:d358a171#18 — blocked since 2026-02-03T20:39:12Z — stalled_pr:conflict — open PR in `CONFLICTING` state for about 11 months, with 0 reviews and an empty rollup; no pipeline activity in the window — observation
  - stats: 15 commits, 2,709 additions, 9 files.
- private:64eb8aad#1009 — blocked since 2026-12-22T19:20:19Z — stalled_pipeline:ai:plan-decision — plan-decision questions wait for a repository member — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11813 — blocked since 2026-12-23T23:37:23Z — ai:plan-autopilot; stalled_pipeline:ai:plan-autopilot — this is the plan-autopilot status tracker, not a work item; the audit's blocked latch does not treat `ai:plan-autopilot` as a tracker label — AUD-006
- private:ff011075#1118 — blocked since 2026-12-15T00:20:21Z — stalled_pipeline:ai:awaiting-approval — the plan waits for a trusted approval; metadata only — observation
- private:97b772f2#6137 — blocked since 2026-12-08T02:27:42Z — label:ai:scope-blocked — the implement scope guard latched the issue; a person must correct the grant and remove the label — observation
- private:97b772f2#6425 — blocked since 2026-12-11T13:25:44Z — stalled_pipeline:ai:awaiting-approval — the plan waits for a trusted approval; metadata only — observation
- private:97b772f2#6511 — blocked since 2026-12-15T13:52:59Z — stalled_pipeline:ai:plan-autopilot — the latch label is the plan-autopilot tracker label, so this is likely that repository's status tracker — AUD-006
- private:97b772f2#6515 — blocked since 2026-12-15T13:52:50Z — stalled_pipeline:ai:plan-decision — plan-decision questions wait for a repository member — observation

## Fix Plans

### AUD-001: Workflow-heal scope stops at the failing step's own scripts, so heals whose fix lies one or two hops away are held or closed as not planned
- **Root cause:**
  - `render_heal_scope_marker` (`scripts/workflow_failure_heal.py:5448-5501`) adds at most `HEAL_SCOPE_STEP_SCRIPTS_MAX` (4, line 5445) scripts, and only those the failing step names directly (`heal_scope_source_step_scripts`, around line 12906).
  - Its own plan, `docs/plans/heal-scope-linked-runs-script-closure-plan.md` (refresh note, lines 20-28), still lists the depth-3 closure (G2) and the `WORKFLOW_HEAL_SCRIPT_CLOSURE_RESERVE` budget as missing.
  - Scripts that the step script sources (for example `scripts/ai_engine.sh` from `implement_step_run_codex_implementation.sh`) are therefore never in scope.
- **Evidence:**
  - https://github.com/shubhodeep1/coding-workflows/issues/12109: plan held for `scripts/ai_engine.sh`.
  - https://github.com/shubhodeep1/coding-workflows/issues/12093: clarify answers conflicted, because the fix needed two `scripts/` files.
  - https://github.com/shubhodeep1/coding-workflows/issues/11821: needed `scripts/prepush_test_gate_run.sh` and the pre-push hook; refiled as #12219.
  - https://github.com/shubhodeep1/coding-workflows/issues/12211: a watchdog stall heal with no failed run, so it had no seed at all; superseded by #12213.
- **Change:** implement P2 (G2) of the existing plan.
  - In `scripts/workflow_failure_heal.py`, extend `heal_scope_source_step_scripts` (about 12906-12965) to follow `source`/`.`/`python3 scripts/X` references to a depth of 3, read at the scope commit with `git show`.
  - Add the reserve to `render_heal_scope_marker` (5464-5486), with existence checks and the existing 20-path cap.
  - Wire it in `scripts/workflow_failure_heal_intake.sh` behind the existing `HEAL_SCOPE_STEP_SCRIPTS_ENABLED` switch.
  - For watchdog reports with no run, record in the heal body that the scope cannot be derived. Clarify should then offer only "close and file an ordinary issue" (G5), not a scope change.
- **Tests:** in `tests/test_workflow_failure_heal_scope_tests.py`:
  - the #12109 shape: a step script that sources `scripts/ai_engine.sh` puts it in the marker;
  - depth 4 is excluded;
  - the cap is honoured;
  - a symlink or missing file is skipped;
  - with the switch off, the marker is byte-identical to today.
- **Expected saving:** about 4 heal issues a day that each ran clarify and plan and then stopped for a person or closed as not planned.
- **Risk:** medium. It widens what a heal may edit; paths still come only from repository content at the frozen scope commit, never from model output.
- **Existing tracking:** `docs/plans/heal-scope-linked-runs-script-closure-plan.md` (PARTIAL, no open issue). Not covered by #11918.

### AUD-002: Stall recovery approves plans that waited days behind the WIP cap without checking that the work is still missing, and close_and_reissue copies the stale plan
- **Root cause:**
  - The WIP-cap hold (`scripts/plan_base_ci_gate.sh:310-420`) parks an `ai:awaiting-approval` plan until a slot frees. Stall recovery then posts `/approved` ("Standalone stall recovery: plan approval stalled") whatever the plan's age.
  - Plans 2 to 5 days old were implemented against a base that already held the fix.
  - When the resulting PR's red-on-base targets all show "unmet (passes on base)", the stall judge (`prompts/_templates/mode-judge-stall-recovery.txt:26-49`) has no signal that the work is already delivered. It chose `close_and_reissue`, which reissued the same plan text.
- **Evidence:**
  - https://github.com/shubhodeep1/coding-workflows/issues/11643: plan from 12-21, approved 12-26, empty diff.
  - https://github.com/shubhodeep1/coding-workflows/issues/11886: plan from 12-24, fix #11940 landed the same day, approved 12-26.
  - https://github.com/shubhodeep1/coding-workflows/pull/12149
  - https://github.com/shubhodeep1/coding-workflows/issues/12226: verbatim reissue, closed as already fixed.
- **Change:**
  1. Where stall recovery releases a WIP-held plan, in the poller's standalone auto-approve path in `scripts/orchestrate_poll_process.sh` (locate it by the "plan approval stalled" comment text; this checkout does not contain the file) and the FIFO release in `scripts/plan_base_ci_gate.sh:367-383`:
     - When the newest trusted plan comment is older than a new `WIP_HELD_PLAN_MAX_AGE_HOURS` (default 48; check that the name is unused), post the re-plan command instead of approving.
     - The plan phase already stops with "work is already on the planning ref" when the work has landed.
  2. Pass the done-check state "every red-on-base target passes on base" into the stall judge context. Add a rule to the prompt template (and its rendered copy `prompts/mode-judge-stall-recovery.txt`): in that state, prefer re-planning or escalation over `close_and_reissue`, and never reissue a plan verbatim.
- **Tests:**
  - `tests/test_plan_base_ci_gate.py`: a held plan older than the threshold yields re-plan, not approve; a fresh plan is approved as today; the switch default is present.
  - A judge prompt contract test for the new rule.
- **Expected saving:** one implement run, 2 to 6 review rounds and one reissue per stale plan; 3 such chains in this window.
- **Risk:** low to medium. Old plans pay one extra plan run; there is no loss of safety.
- **Existing tracking:** none. #12222 (PR #12228) covers only the merge-queue/review loop of #12149.

### AUD-003: The stall judge may escalate to a person while a review run on the PR's current head is executing
- **Root cause:**
  - The hold only covers a review that is queued and waiting for a runner. The prompt field is defined at `prompts/_templates/mode-judge-stall-recovery.txt:12-13`, and the rule "do not choose `escalate_human` or `close_and_reissue`" at lines 50-51 applies only when `review_waiting_for_runner` is `true`.
  - An in-progress review on the same head, which can still repair the failing checks, does not hold escalation.
- **Evidence:**
  - https://github.com/shubhodeep1/coding-workflows/issues/11892: judge attempts at 05:30Z and 05:42Z both say review run 52060482747 is in progress and still escalate, and `ai:needs-human` was applied.
  - https://github.com/shubhodeep1/coding-workflows/issues/11865 shows the same reasoning pattern in its attempt 4 (escalation downgraded).
- **Change:**
  - In the poller code that computes `review_waiting_for_runner` (`scripts/orchestrate_poll_process.sh`, not in this checkout; tests in `tests/test_orchestrate_stall_active_runs_cache.py` reference it), add a new field `review_running_for_head`. It is `true` when a review run for the current head is `in_progress`, started after the last head push and not past the wedged cutoff.
  - Hold `escalate_human` and `close_and_reissue` in code while it is true, as is already done for the waiting case.
  - Document the field in the prompt template at lines 10-13 and 50-51, and regenerate `prompts/mode-judge-stall-recovery.txt`.
- **Tests:**
  - `tests/test_orchestrate_stall_active_runs_cache.py`: an in-progress run on the head holds escalation; an in-progress run on an older head does not; a wedged run does not.
  - A prompt contract test for the new field.
- **Expected saving:** avoids `ai:needs-human` handoffs that the running review would have cleared; one in this window.
- **Risk:** low. The wedged cutoff bounds the hold.
- **Existing tracking:** none.

### AUD-004: The plan-autopilot money guard matches the bare word "routing", so non-financial questions wait for a person
- **Root cause:**
  - `HUMAN_ONLY_GUARD_RE` (`scripts/plan_autopilot.py:220-226`) is a deterministic safety net that blocks auto-decide for any question whose text matches it. It includes the bare word `routing`, which in this repository almost always means label or work routing.
  - Q9 of #11851 ("move D5's terminal routing to ai:review-blocked") therefore waits for a member, and the body cites "funds, trading behaviour, keys, wallets or accounts".
- **Evidence:** https://github.com/shubhodeep1/coding-workflows/issues/11851 (blocked since 2026-12-25 and already handed to an operator step once).
- **Change:**
  - In `scripts/plan_autopilot.py:220-226`, replace `routing` with money-qualified forms (`order routing`, `trade routing`, `payment routing`, `smart order routing`).
  - Keep every other term and the model's own `human_only` tag unchanged, and update the comment at lines 214-219.
  - When the guard holds a question, record the matched term in the decision issue, so a false positive can be seen without a code read.
- **Tests:** `tests/test_plan_autopilot.py`:
  - the #11851 Q9 text is not held;
  - "order routing" and "smart order routing" still are;
  - a question the model tags `human_only` is still held;
  - the matched term appears in the rendered body.
- **Expected saving:** lets non-financial plan decisions auto-decide instead of waiting days for a member.
- **Risk:** low to medium. It narrows a safety regex; the money-qualified forms and the model tag still hold real trading questions.
- **Existing tracking:** none.

### AUD-005: The pre-push gate runs affected tests in path order under a 15-minute cap, so the direct test of a changed poller script times out and stays unverified
- **Root cause:**
  - `plan_units` (`workflow-templates/.claude/hooks/prepush_affected_tests.py:702-714`, live twin `.claude/hooks/prepush_affected_tests.py`) ranks the direct and named tests first only when `--round-diff-file` is given. Otherwise it keeps the sorted order.
  - The run is bounded by `PREPUSH_TEST_GATE_TIMEOUT_MINUTES` (default 15, `scripts/prepush_test_gate_run.sh:98`).
  - Large direct tests such as `tests/test_orchestrate_poll_process.py` therefore end as `timeout`. The gate reports `unverified` with "failures caused by this change: 0", and PR-caused failures surface only in final CI.
- **Evidence:** `tests/test_orchestrate_poll_process.py: timeout` in the gates of:
  - https://github.com/shubhodeep1/coding-workflows/pull/12164
  - https://github.com/shubhodeep1/coding-workflows/pull/12131
  - https://github.com/shubhodeep1/coding-workflows/pull/12166
  - https://github.com/shubhodeep1/coding-workflows/pull/12154

  https://github.com/shubhodeep1/coding-workflows/issues/11892: PR #12170 edits that script, both gates are unverified, and final CI fails orchestrate-poll (2).
- **Change:**
  - In `plan_units` of both copies, always order entries with the `explicit`/`tests_file` reasons (the direct test of a changed file) ahead of the others, not only in ranked mode.
  - Report a direct test that timed out as `timeout_direct` in the gate summary, so the review editor and the stall judge see that the change itself is unverified.
  - Check #12219 first: it carries scope for these same two files and may overlap.
- **Tests:** in `tests/test_prepush_affected_tests.py`:
  - unranked mode puts the direct test first;
  - the timeout of a direct test is reported as `timeout_direct`;
  - ranked mode is unchanged;
  - both copies stay identical (existing twin test).
- **Expected saving:** catches PR-caused failures before push; fewer final-CI failures, review rounds and stall escalations on poller changes.
- **Risk:** low. Only the order and a reason token change; the time budget does not.
- **Existing tracking:** possibly part of #12219 (not listed in the audit data; verify before filing).

### AUD-006: The audit's blocked latch counts the plan-autopilot status tracker as a stalled item
- **Root cause:**
  - `blocked_latch` (`scripts/issue_pr_audit.py:1295-1322`) excludes tracker items through `TRACKER_PARKING_LABELS` (lines 127-136).
  - That list lacks `ai:plan-autopilot`, the label of the per-repository "Plan autopilot status" issue that the `plan_autopilot` job of `orchestrate_poll.yml` keeps open on purpose.
  - After 24 hours without an update, it becomes `stalled_pipeline:ai:plan-autopilot` and an actionable blocked item.
- **Evidence:**
  - https://github.com/shubhodeep1/coding-workflows/issues/11813: the status body says "Updated by the plan_autopilot job".
  - private:97b772f2#6511: same latch label.
- **Change:** add `"ai:plan-autopilot"` to `TRACKER_PARKING_LABELS` in `scripts/issue_pr_audit.py:127-136`. Questions a person must answer live on separate `ai:plan-decision` issues, which stay blockable.
- **Tests:** `tests/test_issue_pr_audit.py`:
  - an open `ai:plan-autopilot` issue stalled for 48 hours yields no latch;
  - `ISSUE_PR_AUDIT_TRACKER_LABELS=none` still latches it;
  - an `ai:plan-decision` issue still latches.
- **Expected saving:** two false actionable blocked items per audit, plus the operator steps or holds written for them.
- **Risk:** low.
- **Existing tracking:** none. Related to #11991 (tier-1 waste rules), which does not cover the blocked latch.

### AUD-007: A transient failure of the implement identity read latches an issue as `ai:scope-blocked`
- **Root cause:**
  - `.github/workflows/implement.yml:2483` reads the pipeline login with one `gh api user --jq .login 2>/dev/null || true` and no retry.
  - When that read fails (2026-12-26 was a rate-limited day; see the `rate_limited` security-pass holds), `build_automation_grant` (`scripts/files_touched_scope_guard.py:610-611`) records `reason=identity_unavailable`.
  - The commit-time guard then denies every automation path, and `scripts/implement_handle_guard_block.sh` (around lines 411-533) applies `ai:scope-blocked`, which only a person can remove. A transient read failure becomes a permanent, human-only block.
- **Evidence:** https://github.com/shubhodeep1/coding-workflows/issues/12104 (guard rejection run 51912201022, "Granted automation paths ... reason=identity_unavailable"; a maintainer had to re-approve).
- **Change:**
  1. In `implement.yml` around lines 2480-2490, retry the identity read a bounded number of times (for example 3, with a short backoff) before giving up.
  2. In `scripts/implement_handle_guard_block.sh`, when the automation-path guard's grant reason is `identity_unavailable`, take the existing non-latching requeue branch (lines 253-263) instead of the `ai:scope-blocked` park. Log a stable reason token, and leave every other reason unchanged.
- **Tests:**
  - `tests/test_implement_step_scripts_contract.py` or `tests/test_files_touched_scope_guard.py`: an `identity_unavailable` grant does not latch `ai:scope-blocked`, and `untrusted_author` and `path_not_granted` still do.
  - A workflow contract test that the identity read retries.
- **Expected saving:** a human re-approval per affected issue, plus the implement runs a person has to redispatch.
- **Risk:** low. Fail-closed behaviour stays: an unreadable identity still never grants paths, it only retries instead of latching.
- **Existing tracking:** none.

## Observations
- The Claude key broker outage of 2026-12-25 came from the Cloudflare account's daily Worker request limit (HTTP 429, `error code: 1027`). That limit is outside this repository's automation. The pipeline response is #12038 / PR #12063, now merged.
- GitHub API rate limiting on 2026-12-26/27 put single-issue security passes on transient holds (PR #12141, #12157, #12136), and probably caused the identity read failure behind AUD-007. The account's API quota is shared across all repositories (§14).
- The WIP cap ran at 41 to 43 in-flight pipeline PRs against a cap of 20 (#12210, #12226), and many plans waited 2 to 5 days. This is a capacity condition, not a defect. AUD-002 covers the stale-plan consequence.
- private:d358a171#18 has been conflicting since February with no reviews or pipeline activity. Whether this repository runs the pipeline on that PR cannot be seen from metadata.
- Several stall-judge rounds (#11865, #11723, #11800, #11771) turned on an `ai:acceptance-unmet` label that no-edit review rounds did not clear. The items all merged in the window. PR #12115 (#12098) shipped the no-edit rescore on 2026-12-26, so these may be leftovers from before that fix.

## Clean Items
- Clean item counts in the audit data:
  - ai_implement_pr_clean: 102
  - auto_update_workflows_6f34b6c1d9b5_pr_clean: 5
  - ci_budget_watch_issue_clean: 4
  - generated_chore_clean: 2
  - human_issue_clean: 52
  - human_pr_clean: 22
  - orchestrator_issue_clean: 22
  - orchestrator_pr_clean: 4
  - review_unreachable_followup_issue_clean: 1
  - workflow_heal_shubhodeep1_issue_clean: 2
- Sample verdicts:
  - https://github.com/shubhodeep1/coding-workflows/issues/12069: fine.
  - https://github.com/shubhodeep1/coding-workflows/pull/12135: merged while labelled `ai:acceptance-unmet`. The tier-1 rules missed it, but the previous report's plan "Tier-1 rules do not flag a PR merged while labelled `ai:acceptance-unmet`" already covers that miss. The label is advisory, so the merge itself is fine.
  - https://github.com/shubhodeep1/coding-workflows/issues/12059: fine.
  - https://github.com/shubhodeep1/coding-workflows/pull/12115: fine.
  - https://github.com/shubhodeep1/coding-workflows/issues/12182: fine (a real memory-branch push contention fix, merged).
  - https://github.com/shubhodeep1/coding-workflows/issues/12210: fine (a valid write-guard finding, re-routed to the default branch after PR #12126 merged).
  - https://github.com/shubhodeep1/coding-workflows/pull/12147: fine (in progress; final CI held until the branch's `ci.yml` is updated).
  - private:97b772f2#7110, private:97b772f2#7130, private:97b772f2#7097: fine.
- Reviewed, no issue:
  - Long cycles from multi-day WIP-cap holds, each closed after its PR merged:
    - https://github.com/shubhodeep1/coding-workflows/issues/11495
    - https://github.com/shubhodeep1/coding-workflows/issues/11669
    - https://github.com/shubhodeep1/coding-workflows/issues/11463
    - https://github.com/shubhodeep1/coding-workflows/issues/11528
    - https://github.com/shubhodeep1/coding-workflows/issues/11715
    - https://github.com/shubhodeep1/coding-workflows/issues/11751
    - https://github.com/shubhodeep1/coding-workflows/issues/11642
    - https://github.com/shubhodeep1/coding-workflows/issues/11772
    - https://github.com/shubhodeep1/coding-workflows/issues/11719
    - https://github.com/shubhodeep1/coding-workflows/issues/11702
    - https://github.com/shubhodeep1/coding-workflows/issues/11844
    - https://github.com/shubhodeep1/coding-workflows/issues/11711
    - https://github.com/shubhodeep1/coding-workflows/issues/11709
    - https://github.com/shubhodeep1/coding-workflows/issues/11800
    - https://github.com/shubhodeep1/coding-workflows/issues/11771
    - https://github.com/shubhodeep1/coding-workflows/issues/11865
    - https://github.com/shubhodeep1/coding-workflows/issues/11793
    - https://github.com/shubhodeep1/coding-workflows/issues/11704
    - https://github.com/shubhodeep1/coding-workflows/issues/11723
  - A stale failure or verify label left at close after a successful merge:
    - https://github.com/shubhodeep1/coding-workflows/issues/11531
    - https://github.com/shubhodeep1/coding-workflows/issues/11542
    - https://github.com/shubhodeep1/coding-workflows/issues/12038 (`ai:clarify-failed` left over; the unblock judge confirmed later stages succeeded)
    - https://github.com/shubhodeep1/coding-workflows/issues/12036
  - Correct outcome, but a human re-approval was needed after an `identity_unavailable` scope block: https://github.com/shubhodeep1/coding-workflows/issues/12104 (AUD-007).
  - Many review rounds driven by security-pass cycles and merge-base syncs, with no rework evidence:
    - https://github.com/shubhodeep1/coding-workflows/pull/12058
    - https://github.com/shubhodeep1/coding-workflows/pull/12114
    - https://github.com/shubhodeep1/coding-workflows/pull/12131
    - https://github.com/shubhodeep1/coding-workflows/pull/12146
    - https://github.com/shubhodeep1/coding-workflows/pull/12091
    - https://github.com/shubhodeep1/coding-workflows/pull/12166 (open, waiting on the merge lease)
  - Label churn from normal phase moves:
    - https://github.com/shubhodeep1/coding-workflows/pull/12129 (merged with an advisory `ai:acceptance-unmet`; see the sample note above)
    - https://github.com/shubhodeep1/coding-workflows/pull/12126
    - https://github.com/shubhodeep1/coding-workflows/pull/12141
    - https://github.com/shubhodeep1/coding-workflows/issues/12068
  - Fine, other reasons:
    - https://github.com/shubhodeep1/coding-workflows/pull/12164: no follow-up fix found in the data.
    - https://github.com/shubhodeep1/coding-workflows/issues/11921: the data holds no deferred-scope text for it, so there is no evidence of lost work.
    - https://github.com/shubhodeep1/coding-workflows/pull/12217: recurring forward-merge chore title; covered by https://github.com/shubhodeep1/coding-workflows/issues/11991.
  - Open and in progress:
    - https://github.com/shubhodeep1/coding-workflows/pull/12155: conflicting with failing checks; tracked by https://github.com/shubhodeep1/coding-workflows/issues/12232.
    - https://github.com/shubhodeep1/coding-workflows/pull/12136
    - https://github.com/shubhodeep1/coding-workflows/pull/12119
    - https://github.com/shubhodeep1/coding-workflows/pull/12144
    - https://github.com/shubhodeep1/coding-workflows/pull/12143
    - https://github.com/shubhodeep1/coding-workflows/pull/12154
    - https://github.com/shubhodeep1/coding-workflows/pull/12157
  - Private items (metadata only, no evidence of a problem behind the tier-1 signal):
    - private:64eb8aad#1052, private:64eb8aad#1088
    - private:1e3b8be2#642, private:1e3b8be2#643, private:1e3b8be2#645
    - private:aa1bda27#71, private:aa1bda27#70
    - private:fa127352#121, private:fa127352#120
    - private:97b772f2#7085, private:97b772f2#7086, private:97b772f2#7090, private:97b772f2#7092
    - private:97b772f2#6723, private:97b772f2#6719
    - private:97b772f2#7109, private:97b772f2#6850, private:97b772f2#7116, private:97b772f2#7106
    - private:97b772f2#7122, private:97b772f2#7133, private:97b772f2#7134, private:97b772f2#7093, private:97b772f2#7102

## Actions
- https://github.com/shubhodeep1/coding-workflows/issues/11851 — fix_issue — pipeline_defect — AUD-004 — Q9 is a non-financial plan question held for a person only because the plan autopilot human-only guard matches the bare word routing.
- https://github.com/shubhodeep1/coding-workflows/issues/11892 — fix_issue — pipeline_defect — AUD-003 — Stall judge escalated to ai:needs-human while review run 52060482747 on PR 12170's head was still executing; the hold covers only queued reviews.
- https://github.com/shubhodeep1/coding-workflows/issues/12084 — approval_step — safety_gate — none — Plan withheld as path_not_granted for tg_group_pool.yml and tg_group_pool_common.md added by auto-decisions; an automation-path grant needs a trusted maintainer.
- private:97b772f2#7032 — report_only — in_progress — none — Validated tracking project not yet finalised; metadata only, so no cause can be shown. Similar projects finalised on their own in this window; re-check next audit.
- private:64eb8aad#1009 — operator_step — operator_action — none — Plan-decision issue waits for a repository member to answer its questions.
- https://github.com/shubhodeep1/coding-workflows/issues/11813 — report_only — not_blocked — AUD-006 — This is the plan-autopilot status tracker, which stays open by design; the audit latch does not treat ai:plan-autopilot as a tracker label.
- private:ff011075#1118 — approval_step — safety_gate — none — Plan has waited at ai:awaiting-approval since 2026-12-15 and needs a trusted approval.
- private:97b772f2#6137 — approval_step — safety_gate — none — Implement scope guard latched ai:scope-blocked on 2026-12-08; a trusted person must correct the grant and remove the label.
- private:97b772f2#6425 — approval_step — safety_gate — none — Plan has waited at ai:awaiting-approval since 2026-12-11 and needs a trusted approval.
- private:97b772f2#6511 — report_only — not_blocked — AUD-006 — Latch label is the plan-autopilot tracker label, so this is most likely that repository's status tracker, not a stalled work item.
- private:97b772f2#6515 — operator_step — operator_action — none — Plan-decision issue waits for a repository member to answer its questions.

## Metrics Appendix

- API calls: rest=132 graphql=18 failed=0
- Items in window: 299; flagged: 83; deep-reviewed: 80; blocked: 12
- Left out at the model input size cap: new blocked 0; flagged 0; clean sample 0; known blocked 0
- Open earlier audit report PRs (window re-read): 0
- Actions: actions=11 actions_dropped=0
- engine rc: 0
- model attempt: 2
- model cost: unavailable
- model seconds: 380
- model tokens: unavailable
