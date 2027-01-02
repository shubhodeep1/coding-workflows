<!-- issue-pr-audit: window_start=2027-01-01T06:19:44Z window_end=2027-01-02T06:20:31Z run=53257411851 repos=106 -->
# Issue/PR audit: 2027-01-01T06:19:44Z to 2027-01-02T06:20:31Z (run 53257411851)

## Executive Summary
- **Counts:** 68 flagged items across 5 repositories, all deep-reviewed. 3 are new blocked items, 1 is an actionable known blocked item and 1 is a known blocked item. 6 items were unnecessary, none was incorrectly resolved, and 62 were tier-1 false alarms.
- **Stale audit-fix issues:** the three unnecessary public items are audit-fix issues filed at 06:30 on 2027-01-01 from fix plans in the 2026-12-16, 12-17 and 12-18 reports (#12805, #12806, #12808). Each was closed as not planned within 20 minutes because the work had already shipped. The previous report's plan "The audit-fix filer files plans from reports weeks old without checking them again" already covers this cause, so it is not planned again.
- **Auto-decided plan decision never applied (AUD-001):** #11851 has had "Waiting for you: none" since 2026-12-23. The plan autopilot has neither applied it nor closed it. Two earlier audits asked the owner to "Answer plan decision Q9", but the issue has no Q9.
- **Tier-1 noise from three rules (62 false alarms):**
  - `merged_checks_failing` counts GitHub's advisory Copilot reviewer, which fails on every PR with `custom_instructions_too_large` (AUD-002).
  - `duplicate_title` flags sequential pipeline `auto/` PRs whose lifetimes never overlapped (AUD-003).
  - `merged_acceptance_unmet` can never be exempted in a private repository, which gave 28 flags the deep review cannot check (AUD-004).
- **Pre-push gate blame:** the gate blamed unrelated tests on the change in #12784, #12785, #12817, #12883 and #12885, and its merge-base runs hit "No space left on device" and "No usable temporary directory". The previous report's plan "The pre-push gate blames the change for test failures that pass when re-run in isolation" covers this. PR #12816 delivered the fix, but its activation verdict is DORMANT until the next `@stable` release.

## Coverage
- private:64eb8aad private pass: items=1 actions=1
- private:97b772f2 private pass: items=1 actions=1
- shubhodeep1/coding-workflows: items 123, flagged 22, deep-reviewed 22, blocked 2, read failures 0 (autopilot ok)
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
- private:64eb8aad: items 14, flagged 6, deep-reviewed 6, blocked 1, read failures 0 (autopilot ok)
- private:1e3b8be2: items 4, flagged 0, deep-reviewed 0, blocked 0, read failures 0 (autopilot ok)
- private:eebf006f: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:aa1bda27: items 2, flagged 0, deep-reviewed 0, blocked 0, read failures 0 (autopilot no_status_issue)
- private:f96a5f99: items 6, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:ff011075: items 18, flagged 2, deep-reviewed 2, blocked 0, read failures 0 (autopilot ok)
- private:56b362ee: items 2, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:0219c49d: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- shubhodeep1/mailhub-site: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:fa127352: items 2, flagged 0, deep-reviewed 0, blocked 0, read failures 0 (autopilot no_status_issue)
- private:57126e9c: items 48, flagged 16, deep-reviewed 16, blocked 0, read failures 0 (autopilot ok)
- private:d2870d93: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:97b772f2: items 61, flagged 22, deep-reviewed 22, blocked 1, read failures 0 (autopilot ok)
- private:f9436282: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- Gaps:
  - No cursor clamps, truncated listings or read failures: every repository has status ok and clamped=false.
  - Private items were reviewed from metadata only, so their bodies and comments could not be checked.
  - private:aa1bda27 and private:fa127352 report autopilot=no_status_issue.
- Discovery: 131 repositories discovered, 106 audited, 25 skipped as archived, 0 excluded. No repository was cut by the repository cap (truncated_by_repo_cap=0), and the repository listing did not fall back.
- No earlier audit report PRs are open, so this window re-reads no earlier window.

## Unnecessary Items
- https://github.com/shubhodeep1/coding-workflows/issues/12806 — creator shubhodeep1 via issue-pr-audit-fix — filed on 2027-01-01 from a forward-merge-stacking fix plan in the 2026-12-17 report — #11526 (post-merge sweep) and #12104 (clean merge-head supersede) had already shipped both required changes; clarify-respond closed it as not planned after 17 minutes — observation: covered by the previous report's plan "The audit-fix filer files plans from reports weeks old without checking them again"
- https://github.com/shubhodeep1/coding-workflows/issues/12805 — creator shubhodeep1 via issue-pr-audit-fix — filed on 2027-01-01 from a tracker-latch fix plan in the 2026-12-18 report — #10454 and #12369 had already added `TRACKER_PARKING_LABELS` and the `ISSUE_PR_AUDIT_TRACKER_LABELS` override; closed as not planned after 18 minutes — observation: covered by the previous report's plan "The audit-fix filer files plans from reports weeks old without checking them again"
- https://github.com/shubhodeep1/coding-workflows/issues/12808 — creator shubhodeep1 via issue-pr-audit-fix — filed on 2027-01-01 from a WIP-cap parked-PR fix plan in the 2026-12-16 report — #12602 and #12676 had already shipped the idle parked-PR exclusion, and every held plan the plan named was closed; closed as not planned after 18 minutes — observation: covered by the previous report's plan "The audit-fix filer files plans from reports weeks old without checking them again"
- private:97b772f2#7054 — creator person via person — opened as an issue with the same title as private:97b772f2#7045 — same-title twin; closed in the same second-range as private:97b772f2#7056, which suggests all three tracked one thing — observation: no pipeline automation found behind it (metadata only)
- private:97b772f2#7056 — creator person via person — opened as an issue with the same title as private:97b772f2#7045 — same-title twin, closed together with private:97b772f2#7054 — observation: no pipeline automation found behind it (metadata only)
- private:97b772f2#7366 — creator person via person — opened as an issue with the same title as private:97b772f2#7359 — same-title twin opened about an hour after its peer; both still open — observation: no pipeline automation found behind it (metadata only)

## Incorrectly Resolved Items
none

## Blocked Items
- https://github.com/shubhodeep1/coding-workflows/issues/11851 — blocked since 2027-01-01T03:41:57Z — ai:plan-decision; stalled_pipeline:ai:plan-decision — Q2 was auto-decided on 2026-12-23 and the body says nothing waits on the owner, but no plan autopilot audit has applied or closed the decision, and the audit's operator steps asked the owner to answer a Q9 that does not exist — AUD-001
  - The body says "Auto-decided: Q2 ... Waiting for you: none. The next audit applies these decisions." The auto-decisions comment from 2026-12-23 picks option A.
  - The audit posted comments on 2026-12-25 (cycle 1) and 2026-12-28 (cycle 2) recording the operator step "Answer plan decision Q9 on issue 11851". The issue asks only Q2.
  - `scripts/plan_autopilot.py` `run_decisions` (lines 3166-3213) closes a decision issue only when collect forwarded its answer set and the audit listed the plan in `applied_decisions`. Nothing escalates an auto-complete set that stays unapplied.
  - `scripts/issue_pr_audit.py` `blocked_latch` (lines 1783-1826) has no case for a plan-decision issue with no waiting question, so it latches `stalled_pipeline:ai:plan-decision` as if the owner owed an answer.
- https://github.com/shubhodeep1/coding-workflows/issues/12660 — blocked since 2027-01-01T03:41:56Z — ai:plan-decision; stalled_pipeline:ai:plan-decision — the keyword guard held Q1 for a repository member because it mentions key-material templates, and no member has answered yet — observation: the guard works as designed and the owner has to answer
  - The body says "Waiting for you: Q1 ... Keyword guard matches: Q1 (`key`)". `HUMAN_ONLY_GUARD_RE` in `scripts/plan_autopilot.py` (lines 350-356) matches `keys?`, and the question is about which credential and key-material templates the isolated editor admits. That is security-relevant, so holding it for a person is the intended behaviour.
  - The auto-decisions comment from 2026-12-31 says "Waiting for you: Q1". There is no member answer in the comments.
- private:97b772f2#7316 — blocked since 2026-12-31T08:23:06Z — stalled_pipeline:ai:plan-decision — a plan-decision issue waiting on a repository member's answer (metadata only) — observation
  - A person opened it on 2026-12-31. The latch is a plan decision; nothing in the metadata shows any question was auto-decided.
- private:64eb8aad#1009 — blocked since 2026-12-30T06:37:12Z — stalled_pipeline:ai:plan-decision — a plan-decision issue waiting on a repository member's answer (metadata only) — observation
- private:d358a171#18 — blocked since 2026-02-03T20:39:12Z — stalled_pr:conflict — a person-opened PR with merge conflicts, blocked for about 333 days — observation

## Fix Plans

### AUD-001: Auto-decided plan-decision issues are never applied or closed, and the audit asks the owner to answer them anyway
- **Root cause:**
  - A plan-decision issue whose every question was auto-decided ("Waiting for you: none", written by `decision_body` in `scripts/plan_autopilot.py` line 2828) closes only through one path. Collect (lines 1819-1857) has to forward the complete auto answer set. Then the audit has to list the plan in `applied_decisions`, and `run_decisions` closes the issue (lines 3166-3213).
  - When that does not happen, nothing times out or escalates. For #11851 it has not happened for 9 days. The repository alone does not show whether collect never forwarded the set or the audit dropped it.
  - The daily issue/PR audit then latches the issue as `stalled_pipeline:ai:plan-decision` (`blocked_latch`, `scripts/issue_pr_audit.py` lines 1783-1826) as if the owner owed an answer.
  - Its act step filed a model-written operator step naming a question that does not exist ("Q9"). `apply_operator_step` (`scripts/issue_pr_audit_items.py` lines 848-892) checks the step text against nothing.
- **Evidence:** https://github.com/shubhodeep1/coding-workflows/issues/11851. It was auto-decided on 2026-12-23. Operator steps posted on 2026-12-25 and 2026-12-28 said "Answer plan decision Q9", and the issue only asks Q2.
- **Change:**
  1. `scripts/plan_autopilot.py`:
     - In `run_decisions` (lines 3069-3228), record in the state marker when a plan's complete auto answer set was first forwarded (`auto_forwarded_at`).
     - When the set is still unapplied and not refused after `PLAN_AUTOPILOT_DECISION_UNAPPLIED_HOURS` (new, default `48` set in the helper per §8), log one `decision_log_line` (line 622) with `outcome=unapplied reason=auto_complete_not_applied`, set `comments=-1` so the next collect forwards the set again, and add the issue to the status report.
     - First confirm from the plan autopilot logs whether #11851's set was forwarded after 2026-12-23. If it was never forwarded, fix the collect skip at line 1819 instead.
  2. `scripts/issue_pr_audit.py` `blocked_latch` (lines 1803-1826):
     - For a non-redacted, trusted `ai:plan-decision` issue (the same trust rule as `_plan_decision_identity`, lines 1384-1400) whose body carries the exact line `Waiting for you: none. The next audit applies these decisions.`, return a distinct latch `stalled_pipeline:plan-decision-unapplied`.
     - Then the report routes it as a pipeline defect, not as an owner wait.
  3. `scripts/issue_pr_audit_items.py` `apply_operator_step` (lines 848-892):
     - For an item labelled `ai:plan-decision`, skip the step with `reason=no_owner_question` when the trusted body says nothing is waiting.
     - Also skip it when the step text names a `Q<n>` that is not in the body's `## Questions` section.
     - Log on the existing `ISSUE_PR_AUDIT_ACT` line.
- **Tests:**
  - `tests/test_plan_autopilot.py`: a complete auto set still unapplied past the bound logs `outcome=unapplied` and resets `comments` to -1. A refused set does not.
  - `tests/test_issue_pr_audit.py`: a stale trusted plan-decision issue with "Waiting for you: none." gets the new latch. One with "Waiting for you: Q1" keeps `stalled_pipeline:ai:plan-decision`. A redacted repository keeps today's latch.
  - `tests/test_issue_pr_audit_items.py`: an operator step for a no-wait plan-decision issue, or one naming a missing Q-ID, is skipped with `reason=no_owner_question`.
- **Expected saving:**
  - No owner time spent on decisions that need no owner.
  - Auto-decided plan refreshes land within about two days instead of never.
  - One fewer false owner-wait in the blocked list per stuck issue.
- **Risk:** low. It touches only the decision-issue bookkeeping and an audit latch name. An answer set that keeps failing is forwarded again, at most once per bound.
- **Existing tracking:** none (related #11851)

### AUD-002: Tier-1 `merged_checks_failing` counts GitHub's advisory Copilot reviewer as a failed check
- **Root cause:**
  - The audit reads only `statusCheckRollup { state }` of the last commit (`scripts/issue_pr_audit.py` lines 924-926 and 981-983) and flags any merged PR whose rollup is `FAILURE` or `ERROR` (lines 1636-1637).
  - Since 2027-01-01 the `copilot-pull-request-reviewer` check fails on every PR with HTTP 422 `custom_instructions_too_large`, so the rollup is red even when every real check passed.
  - #12823 taught the merge gate in `scripts/pr_checks_lib.sh` (lines 343, 815-823, 945-967) to ignore that one completed check, but the audit still counts it.
  - The same rollup also feeds `_acceptance_unmet_exempt` (line 1489) and the `stalled_pr:checks_failing` latch (line 1813).
- **Evidence:**
  - Flagged PRs: https://github.com/shubhodeep1/coding-workflows/pull/12784, https://github.com/shubhodeep1/coding-workflows/pull/12810, https://github.com/shubhodeep1/coding-workflows/pull/12817, https://github.com/shubhodeep1/coding-workflows/pull/12830, https://github.com/shubhodeep1/coding-workflows/pull/12816, private:57126e9c#449, private:57126e9c#468, private:97b772f2#7340.
  - The editor summaries on #12810, #12785, #12815 and #12821 name the failed Copilot check as the only red check.
  - For the other items, Copilot is the likely cause but is not verified, because the audit does not read check names.
- **Change:**
  1. `scripts/issue_pr_audit.py` lines 924-926: extend the existing GraphQL selection with `contexts(first: 50) { nodes { ... on CheckRun { name status conclusion } ... on StatusContext { context state } } }` inside `statusCheckRollup`. This adds no new call (§14).
  2. Lines 981-983: compute `rollup_effective`, which is `SUCCESS` when the state is `FAILURE` or `ERROR` and every failing context is a completed CheckRun named exactly `copilot-pull-request-reviewer`. Otherwise it keeps the raw state. Keep `rollup` unchanged (§10).
  3. Use `rollup_effective` at lines 1489, 1636 and 1813. A truncated contexts page, or an unreadable one, keeps the raw state (fail closed to today's flag).
- **Tests:** in `tests/test_issue_pr_audit.py`:
  - a merged PR whose only failure is a completed Copilot check is not flagged;
  - a failed Copilot check plus a failed `ruff`, or a check whose name only starts with the Copilot name, is still flagged;
  - a truncated contexts list keeps the flag.
- **Expected saving:** 8 false `merged_checks_failing` flags in this window, and similar every day while GitHub's Copilot check keeps failing.
- **Risk:** low. The exclusion is exact-name and completed-only, the same rule `pr_checks_lib.sh` already uses.
- **Existing tracking:** none (related #12823)

### AUD-003: Tier-1 `duplicate_title` flags sequential pipeline `auto/` PRs whose lifetimes never overlapped
- **Root cause:**
  - The open-interval overlap test `_forward_merge_overlap` (`scripts/issue_pr_audit.py` lines 1459-1471) is applied only when both PRs are on `auto/forward-merge-stable-*` heads (lines 1574-1575).
  - Other pipeline `auto/` PRs that reuse a fixed title by design (attributed `auto:<slug>` by `creating_automation`, lines 1113-1115) are flagged even when the first merged or closed before the second opened. One example is the twice-daily workflow-update PRs in consumers.
  - State peers (`recent_title_peers`, lines 1180-1196, row format `<created>|<number>|<hash>`) carry no end time or head kind. So a forward-merge PR matched against a kept peer, such as #12862, skips the overlap test entirely.
- **Evidence:**
  - private:64eb8aad#1155 and private:64eb8aad#1156, private:ff011075#1262 and private:ff011075#1267, private:97b772f2#7376 and private:97b772f2#7387: all "auto" pairs whose lifetimes do not overlap.
  - https://github.com/shubhodeep1/coding-workflows/pull/12862 was flagged against a peer the listed overlap rule did not clear.
- **Change:**
  1. `scripts/issue_pr_audit.py` lines 1574-1575: apply `_forward_merge_overlap` to any PR pair where both heads start with `auto/` and the same `auto:<slug>` attribution holds. Head refs are not body text, so this is allowed for redacted repositories (D7).
  2. `_recent_title_row` and `RECENT_TITLE_RE` (lines 329 and 1199-1203): append an optional `|end=<ISO>` and `|auto=<slug-hash>` for PRs on `auto/` heads, and have `recent_title_peers` read them back. Old rows without the fields keep today's comparison (backward compatible).
  3. Use the fields at lines 1554-1560 so a state peer with a known end and the same auto kind gets the overlap test.
- **Tests:** in `tests/test_issue_pr_audit.py`:
  - two same-title `auto/update-…` PRs, the first closed before the second opened, are not flagged; overlapping ones are;
  - a state row with `end=` before the item's creation and the same auto kind is not a duplicate;
  - an old-format row still matches.
- **Expected saving:** 7 false `duplicate_title` flags in this window.
- **Risk:** low. Two auto PRs that really ran at the same time are still flagged.
- **Existing tracking:** none

### AUD-004: Tier-1 `merged_acceptance_unmet` can never be exempted in a private repository
- **Root cause:**
  - `_acceptance_unmet_exempt` (`scripts/issue_pr_audit.py` lines 1474-1495) returns `False` at once for a redacted repository (line 1485), because the caused-failure count comes from the PR body.
  - Since #11779 the label is advisory, never a merge gate.
  - The deep review gets only metadata for private items, so it can never clear these flags. Every green private merge with the label becomes an unreviewable flag.
- **Evidence:** 28 flags in this window:
  - private:64eb8aad#1149, #1147, #1151, #1154;
  - private:57126e9c#450, #453, #466, #467, #470, #471, #475, #478, #480, #482, #484, #486, #488;
  - private:97b772f2#7335, #7353, #7364, #7365, #7367, #7370, #7371, #7375, #7383, #7384, #7389.
  - All have rollup SUCCESS.
- **Change:**
  1. In `_acceptance_unmet_exempt`, replace the early `return False` for redacted repositories with a body-free rule: exempt when the author is trusted (line 1487) and the rollup is exactly `SUCCESS` (line 1489, or the AUD-002 `rollup_effective`). Do not read the body.
  2. Count such items in a new clean category `acceptance_unmet_green_redacted` through `clean_category` (lines 1710-1718), so the volume stays visible.
  3. Update the comment at lines 1690-1701 to record the accepted risk.
- **Tests:** in `tests/test_issue_pr_audit.py`:
  - a redacted, trusted, green merged PR with `ai:acceptance-unmet` is not flagged and lands in the new category;
  - a redacted red merge is still flagged;
  - an untrusted author is still flagged;
  - the public-repository rule with a caused count above 0 is unchanged.
- **Expected saving:** 28 false flags in this window, which is 41% of all flags.
- **Risk:** medium-low. A private PR merged green with a pre-push failure the gate blamed on the change is no longer flagged. Today the audit cannot review those anyway, and D7 stays intact because no body text is read.
- **Existing tracking:** none (related #12596)

## Observations
- **GitHub Copilot check:** `copilot-pull-request-reviewer` fails on every pull request with HTTP 422 `custom_instructions_too_large`, which comes from GitHub's own action. #12823 stopped it from withholding merges. AUD-002 stops it from feeding the audit.
- **Pre-push gate environment errors:** merge-base runs hit `OSError: [Errno 28] No space left on device` and "No usable temporary directory" (#12785, #12817), and unrelated tests were blamed on the change. Examples are `tests/test_dispatch_and_watch_rate_limit.py` on both #12784 and #12885, and `tests/test_conflict_guard_hook_template_merge.py` on #12784. The previous report's pre-push blame plan covers this. #12816 delivered it, but its activation verdict is DORMANT until the next `@stable` release.
- **Duplicate remainder issue:** #12777 was closed by an interactive Claude Code session, which named #12828 as the remainder issue for the learnings extractor. #12826 already covered the same work. Both were implemented: `changelog.d/12826-learnings-extract-trusted-checkout.md` and `changelog.d/12828-learnings-extract-trusted-checkout.md` describe the same step change. This is an interactive-session cause, outside the shipped automation.
- **Needs-human label left after merge:** #12816 merged while still labelled `ai:needs-human`, most likely the `.claude` live-copy hold whose release did not remove the label. #12810 (activation LIVE) fixed that release bug.
- **Private person-created duplicates:** private:97b772f2#7045, #7054, #7056 and private:97b772f2#7359, #7366 are same-title issues from a person. No automation shipped here was identified behind them.
- **Rate-limit failure:** the #12777 implementation run failed on the hourly GitHub API limit (`INTEGRATION_REF_RESOLVE outcome=rate_limited`). It was a one-off.
- **Old conflicted PR:** private:d358a171#18 is a person's PR that has been conflicted since 2026-02-03. It needs its owner to rebase or close it.

## Clean Items
- **Counts:**
  - ai_implement_pr_clean 41
  - auto_update_workflows_0762ed326571_pr_clean 7
  - auto_update_workflows_7d628effdeca_pr_clean 4
  - ci_budget_watch_issue_clean 1
  - generated_chore_clean 11
  - human_issue_clean 37
  - human_pr_clean 31
  - issue_pr_audit_fix_issue_clean 7
  - orchestrator_issue_clean 45
  - orchestrator_pr_clean 9
  - release_gate_fixture_clean 18
  - unblock_judge_issue_clean 1
- **Sample verdicts:** all 10 sampled items are clean, and the tier-1 rules missed nothing in them.
  - https://github.com/shubhodeep1/coding-workflows/pull/12795 carries `ai:acceptance-unmet`, but it is green with 0 failures caused by the change, so the #12596 exemption applies as designed.
  - https://github.com/shubhodeep1/coding-workflows/issues/12787, https://github.com/shubhodeep1/coding-workflows/issues/12792, https://github.com/shubhodeep1/coding-workflows/pull/12843, https://github.com/shubhodeep1/coding-workflows/issues/12842 and https://github.com/shubhodeep1/coding-workflows/issues/12861 were delivered as planned.
  - https://github.com/shubhodeep1/coding-workflows/pull/12858 was closed by E2E smoke cleanup.
  - private:64eb8aad#1144, private:56b362ee#74 and private:57126e9c#438 are clean on metadata.
- **Reviewed — no issue:**
  - https://github.com/shubhodeep1/coding-workflows/pull/12797: the follow_up_fix cross-reference is unrelated. The gate passed, acceptance was met and the rollup is SUCCESS.
  - https://github.com/shubhodeep1/coding-workflows/pull/12784: the red rollup is from the Copilot check (AUD-002). The blamed tests are unrelated (previous report's pre-push blame plan).
  - https://github.com/shubhodeep1/coding-workflows/pull/12785: the editor confirmed every deliverable. The 2 blamed tests are unrelated (previous report's pre-push blame plan).
  - https://github.com/shubhodeep1/coding-workflows/issues/12824: the must-fix review follow-up was closed once commit d27e6d9ee35 on the PR branch carried the fix.
  - https://github.com/shubhodeep1/coding-workflows/pull/12820: delivered, acceptance met. The follow-up cross-reference is the stable cs_verdict forward-merge #12862, not a fix of this PR.
  - https://github.com/shubhodeep1/coding-workflows/pull/12810: the red rollup is only the Copilot check (AUD-002). Activation LIVE.
  - https://github.com/shubhodeep1/coding-workflows/issues/12777: delivered by #12789, and the remainder is tracked separately (see Observations).
  - https://github.com/shubhodeep1/coding-workflows/pull/12821: the parity failures were expected for a template-only change per the /answer. The live copies were synced before merge and the rollup is SUCCESS.
  - https://github.com/shubhodeep1/coding-workflows/issues/12794: label churn from a BLOCKED verdict, then the /answer re-plan. Delivered by #12821.
  - https://github.com/shubhodeep1/coding-workflows/pull/12815: merged through the final-CI merge path. The gate was unverified because of timeouts, and the review confirmed the code.
  - https://github.com/shubhodeep1/coding-workflows/pull/12823: the Copilot merge-gate fix itself. The follow-up cross-reference is expected.
  - https://github.com/shubhodeep1/coding-workflows/pull/12817: delivered the audit-fix attribution (`changelog.d/12800-audit-fix-creator-attribution.md`). Red rollup likely from Copilot (AUD-002).
  - https://github.com/shubhodeep1/coding-workflows/pull/12830: 0 failures caused by the change. Red rollup likely from Copilot (AUD-002).
  - https://github.com/shubhodeep1/coding-workflows/pull/12816: delivered the pre-push head re-run (DORMANT until `@stable`). Red rollup likely from Copilot (AUD-002).
  - https://github.com/shubhodeep1/coding-workflows/issues/12846: label churn during a normal approve, implement and merge cycle.
  - https://github.com/shubhodeep1/coding-workflows/pull/12862: a needed forward-merge. Flagged as a duplicate against a peer the overlap rule could not clear (AUD-003).
  - https://github.com/shubhodeep1/coding-workflows/pull/12793: a large 26-file change with many rounds but a green merge. No rework evidence.
  - https://github.com/shubhodeep1/coding-workflows/pull/12885: green merge. The blamed tests include the same unrelated `tests/test_dispatch_and_watch_rate_limit.py` failures as #12784 (previous report's pre-push blame plan).
  - https://github.com/shubhodeep1/coding-workflows/pull/12883: green merge after a base sync. Blamed tests are likely unrelated (previous report's pre-push blame plan).
  - Private acceptance-unmet merges with a green rollup (AUD-004):
    - private:64eb8aad#1149, private:64eb8aad#1147, private:64eb8aad#1151, private:64eb8aad#1154;
    - private:57126e9c#450, private:57126e9c#453 (also 7 reviews), private:57126e9c#466, private:57126e9c#467, private:57126e9c#470, private:57126e9c#471, private:57126e9c#475, private:57126e9c#478, private:57126e9c#480, private:57126e9c#482, private:57126e9c#484, private:57126e9c#486, private:57126e9c#488;
    - private:97b772f2#7335, private:97b772f2#7353, private:97b772f2#7364, private:97b772f2#7365, private:97b772f2#7367, private:97b772f2#7370, private:97b772f2#7371, private:97b772f2#7375, private:97b772f2#7383, private:97b772f2#7384, private:97b772f2#7389.
  - private:64eb8aad#1155 and private:64eb8aad#1156: auto twins whose lifetimes do not overlap (AUD-003).
  - private:ff011075#1262 and private:ff011075#1267: auto twins whose lifetimes do not overlap (AUD-003).
  - private:97b772f2#7376 and private:97b772f2#7387: auto twins whose lifetimes do not overlap (AUD-003).
  - private:57126e9c#449 and private:57126e9c#468: red rollup is likely the Copilot check on a single-file merge (AUD-002).
  - private:97b772f2#7340: red rollup is likely the Copilot check (AUD-002). The acceptance label is advisory.
  - private:57126e9c#446 and private:97b772f2#7317: label churn on orchestrator issues that closed completed.
  - private:97b772f2#7281 and private:97b772f2#7356: person twins whose lifetimes do not overlap.
  - private:97b772f2#7045 and private:97b772f2#7359: the originals of the person-created duplicates; the later twins are listed under Unnecessary Items.

## Actions
- https://github.com/shubhodeep1/coding-workflows/issues/11851 — fix_issue — pipeline_defect — AUD-001 — Q2 was auto-decided on 2026-12-23 and nothing waits on the owner, but the plan autopilot never applied or closed the decision, and earlier audits asked the owner to answer a Q9 that does not exist.
- https://github.com/shubhodeep1/coding-workflows/issues/12660 — operator_step — operator_action — none — The keyword guard deliberately held Q1 for a repository member because it concerns key-material and credential template admission; only a member answer unblocks the plan refresh.
- private:97b772f2#7316 — operator_step — operator_action — none — Open plan-decision issue waiting for a repository member answer since 2026-12-31; metadata only, no auto-decision visible.
- private:64eb8aad#1009 — operator_step — operator_action — none — Open plan-decision issue waiting for a repository member answer since 2026-12-30; metadata only, no auto-decision visible.

## Metrics Appendix

- API calls: rest=130 graphql=16 failed=0
- Items in window: 280; flagged: 68; deep-reviewed: 68; blocked: 5
- Left out at the model input size cap: new blocked 0; flagged 0; clean sample 0; known blocked 0
- Open earlier audit report PRs (window re-read): 0
- Queued behind the work-in-progress cap (not blocked): 0
- Actions: actions=4 actions_dropped=0
- Plan autopilot status not readable (no status issue, unreadable marker or parser unavailable): 2
- engine rc: 0
- model attempt: 2
- model cost: unavailable
- model seconds: 450
- model tokens: unavailable
