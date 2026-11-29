<!-- issue-pr-audit: window_start=2026-11-28T06:22:06Z window_end=2026-11-29T06:22:06Z run=46231600808 repos=100 -->
## Executive Summary
- 63 flagged items and 59 new blocked items were reviewed in 100 repositories; only `shubhodeep1/coding-workflows` and 8 private repositories had activity. Verdicts: 7 unnecessary, 2 incorrectly resolved and 60 blocked (59 new, plus #10262, which tier-1 cannot flag). The other 54 flagged items and all 10 clean-sample items are fine.
- **Duplicate and deadlocked follow-ups:** the review loop opened four "unreachable findings" follow-up issues for the same PR #10252 (#10262, #10278, #10312, #10314). It creates a new issue whenever the cached ledger has lost the stored number (AUD-001). Each follow-up then waits on #10252, while its blocker finding keeps #10252 from merging, so they deadlock (AUD-002).
- **Heal intake noise:** one Claude-pool broker refusal (`broker_refused_workflow_sha_unverifiable`, root-caused in #9990) produced a separate heal issue per engine role (#9861, #9955, #10035, plus #9866 and the still-open #9865), because the fingerprint is per role (AUD-003). A single inconclusive transient failure also opened #10053 (AUD-004).
- **Heal scope too narrow:** the heal scope marker leaves out the scripts the failing step runs. Real defects therefore end in `heal_scope_plan_out_of_scope` or counterfactual holds and expire (#9837, #10289), see AUD-005. Standalone stall recovery then auto-approved the held #10289 plan, which implement will refuse (AUD-006).
- **Red merge into an integration branch:** #10085 merged into `orchestrator/project-9394` with a failing rollup. The merge gate's fallback required-check list for unprotected bases does not include quick CI's `static-checks`, so two fix-up issues followed (AUD-007).
- **Tier-1 false alarms:** about 45 of the 59 new blocked items are tracker or parking issues (`ai:security-audit`, `ai:retro`, `ai:operator-step`, consumer-owned `ai:auto-heal-source`, `ai:scheduled-validation-failed`) that the `stalled_pipeline` rule treats as work (AUD-008). Every orchestrator child closed by the poller's merged sweep was flagged `noop` (AUD-010). Unblock fix-ups filed where planning cannot route them keep #9709, #9938, #10073 and #10134 blocked (AUD-009).

## Coverage
- shubhodeep1/coding-workflows: items=119 flagged=63 deep_reviewed=63 blocked=13 read_failures=0 (no cursor clamp)
- private:ededf892: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:93b4e916: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:d3b0a60b: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:d358a171: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- FunTokenHubs/axelar-configs: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:f6d1069f: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:5668f5e5: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:7f209803: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:65c42009: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- FunTokenHubs/ccxt: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:b55b4966: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:24ea2ca7: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:3d02ce78: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:f3124e14: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- FunTokenHubs/freqtrade: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:78e941a7: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:6a6d1fa5: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:ab5e2d8f: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:1674e8f9: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:bf594f45: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:62a8b826: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:1a12ff5e: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:6ce5e85a: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:0e317736: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:f2f1edbb: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:29da452c: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:2808a7f0: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:45ad16fa: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:1f9ae246: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:8c9a6b34: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:1faefb40: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:78f38329: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:27fae29a: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:47833e27: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:c32401c9: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:aee34434: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:3362a64b: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:b23baa89: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:97dbf470: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:6fbdfab7: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:725135b2: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:b4bdd94d: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:d50a6050: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:a17ae4e2: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:a8566cab: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:0d70e9a9: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:628047a6: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:5d57490c: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:0c7d4751: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:67503001: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:dbbb3b32: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:abaaa7dd: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:558c2d16: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:91fa4591: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:04117890: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:150f9389: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:a64c9611: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:0a47de6a: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:8fa0f406: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:18397c32: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:8654e44a: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:68c58cd6: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:0a9486bc: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:ce2df271: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:90683527: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:5219426b: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:54b71b64: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:09c50986: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:e2a3f892: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:6fcb8d06: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:0ffdd245: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:73c1da30: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:8283cd1e: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:a0a74a70: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:a7d344a1: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:817e133b: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:d111d998: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:6dba2a5c: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:787c63c6: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:c4450c33: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:83678c25: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:641fdf7f: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:d485ce79: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:4149a181: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:c1e3d9f5: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:119e5578: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:4acdd7c6: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:49947757: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:1dfdb202: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:64eb8aad: items=1 flagged=0 deep_reviewed=0 blocked=2 read_failures=0
- private:1e3b8be2: items=0 flagged=0 deep_reviewed=0 blocked=2 read_failures=0
- private:eebf006f: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:aa1bda27: items=0 flagged=0 deep_reviewed=0 blocked=5 read_failures=0
- private:ff011075: items=1 flagged=0 deep_reviewed=0 blocked=2 read_failures=0
- private:fa127352: items=1 flagged=0 deep_reviewed=0 blocked=4 read_failures=0
- private:57126e9c: items=0 flagged=0 deep_reviewed=0 blocked=2 read_failures=0
- private:d2870d93: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- private:97b772f2: items=11 flagged=0 deep_reviewed=0 blocked=46 read_failures=0
- private:f9436282: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0
- Discovery: 125 discovered, 100 audited, 25 skipped as archived, 0 excluded, `truncated_by_repo_cap=0`. No repositories were cut by the cap and no repository listing fell back. No cursor clamps, truncated listings or read failures were reported. No earlier audit report PRs are open, so this run re-reads no other window.
- Gap in this audit's own evidence: this read-only checkout has no `scripts/orchestrate_poll_process.sh`, although `.github/workflows/orchestrate_poll.yml:1186` runs it. Fix plans that touch it (AUD-006, AUD-009) name functions and tests instead of line ranges.

## Unnecessary Items
- https://github.com/shubhodeep1/coding-workflows/issues/10278 — creator shubhodeep1 via review loop (`review_unreachable_followup_sync`, person-attributed by tier-1) — collected an unreachable `.claude/hooks/prepush_affected_tests.py` finding of PR #10252 — #10262 (same title, same `AI_REVIEW_UNREACHABLE_FOLLOWUP pr=10252` marker) was already open; the contract is one follow-up per PR, with later findings added as comments — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/10312 — creator shubhodeep1 via review loop — same as above, for a later round of PR #10252 — third duplicate of #10262 — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/10314 — creator shubhodeep1 via review loop — same as above — fourth duplicate of #10262, created 41 minutes after #10312 — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/9955 — creator shubhodeep1 via workflow-heal:shubhodeep1 — `WAVE_JUDGE` refused Claude (`no_credential`, pool reason `broker_refused_workflow_sha_unverifiable`) — same broker cause as #9861, opened only because the fingerprint includes the role; the owner moved the root cause to #9990 on 11-23 — AUD-003
- https://github.com/shubhodeep1/coding-workflows/issues/10035 — creator shubhodeep1 via workflow-heal:shubhodeep1 — `STALL_JUDGE` refused Claude with the same broker reason — duplicate of #9861 and #9955 for one broker cause (#9990) — AUD-003
- https://github.com/shubhodeep1/coding-workflows/issues/9866 — creator shubhodeep1 via workflow-heal:shubhodeep1 — consumer `AI Plan` failed on `broker_refused_workflow_sha_unverifiable` (filed as a plan phase failure) — same broker cause again, filed through the phase-failure path; its plan was confined to `plan.yml` and held UNVERIFIED — AUD-003
- https://github.com/shubhodeep1/coding-workflows/issues/10053 — creator shubhodeep1 via workflow-heal:shubhodeep1 — one implement run failed once on git clone 403s, classification `inconclusive` — one transient, unexplained failure ("Consecutive failed implement runs: 1"); the plan admitted the cause was unconfirmed, the hold stayed open 4 days, and the issue closed not planned with nothing delivered — AUD-004

## Incorrectly Resolved Items
- https://github.com/shubhodeep1/coding-workflows/pull/10085 — creator shubhodeep1 via ai-implement — alert-triage phase 3 should merge into `orchestrator/project-9394` only on green checks — it merged at 13:08 with `rollup=FAILURE`. Evidence: judge follow-up #10265 ("SEVERITY: BLOCKER for CI", missing `prompts/_templates/mode-alert-break-glass-review.txt`); fix-up #10270 reports integration CI run 46148101475 red in `static-checks`, `tests-release-and-log-analysis` and `tests-system-python`; the review sweep had already hit its 10-round cap at 00:46. The fallback required-check list for an unprotected base has no quick-CI job — AUD-007
- https://github.com/shubhodeep1/coding-workflows/issues/9837 — creator shubhodeep1 via workflow-heal:shubhodeep1 — fix the clarify source-snapshot rejection in `scripts/clarify_isolated_run.sh` (classification `workflow-defect`) — the heal scope allowed only `tests/**` and `changelog.d/*.md`, so the plan could only add a regression test. It was held with `HEAL_COUNTERFACTUAL: FAIL ... until the out-of-scope helper fix lands` and closed not planned on 11-28 after 6 days; the defect was never fixed — AUD-005

## Blocked Items
- private:64eb8aad#316 — blocked since 2026-11-22T08:24:04Z — stalled_pipeline:ai:security-audit — a security-audit tracker issue, not a work item; tier-1 false positive — AUD-008
  - Metadata only: open issue whose only latch is the long-lived `ai:security-audit` tracker label.
- private:64eb8aad#744 — blocked since 2026-11-24T02:39:21Z — stalled_pipeline:ai:operator-step — waits for a person's operator step by design (the pipeline carries on meanwhile); tier-1 treats it as a stall — AUD-008
  - Metadata only: `ai:operator-step` latch.
- private:1e3b8be2#482 — blocked since 2026-11-22T08:21:41Z — stalled_pipeline:ai:security-audit — security-audit tracker; tier-1 false positive — AUD-008
  - Metadata only: tracker label latch.
- private:1e3b8be2#495 — blocked since 2026-10-29T01:57:37Z — stalled_pipeline:ai:operator-step — waiting on a person's operator step for a month — AUD-008
  - Metadata only: `ai:operator-step` latch; the long wait suggests the operator step was never done.
- https://github.com/shubhodeep1/coding-workflows/issues/3576 — blocked since 2026-11-29T05:37:33Z — label:ai:needs-human (ai:security-audit) — the security-audit tracker got `ai:needs-human`, which the tracker exclusion (changelog `3576-security-audit-tracker-pipeline-exclude`, which strips `ai:blocked` and phase labels) does not handle; the source of the label is not in the audit data — observation
  - The tracker body is pipeline-managed (`ai:security-audit-tracker:v1`). `security-audit.yml` never adds `ai:needs-human`, so another path added it at 05:37.
- https://github.com/shubhodeep1/coding-workflows/issues/3577 — blocked since 2026-11-23T09:33:57Z — stalled_pipeline:ai:retro — the weekly retro tracker gets a comment only weekly (last one W47 on 11-16); not a work item — AUD-008
  - Body: "This issue is managed by .github/workflows/workflow-log-analysis.yml". Its weekly cadence is longer than the 24-hour stall window.
- https://github.com/shubhodeep1/coding-workflows/pull/9442 — blocked since 2026-11-29T04:40:14Z — label:ai:needs-human (ai:engine-claude) — the final PR of project #9421 conflicts, and the resolver's fingerprint check on `main` fails `must_contain` for `.github/workflows/lint-pr-body-auto-close.yml`, which `main` deleted in #9698; the main-side supersede fix (PR #10123) is stuck at the review round cap — https://github.com/shubhodeep1/coding-workflows/issues/10304
  - The retry state shows `last_failure_reason=fingerprint_violations` with `regressed_by_resolver` on that file. The heal outcome comment links #10304 (generation 2/3).
- https://github.com/shubhodeep1/coding-workflows/pull/9502 — blocked since 2026-11-29T02:25:16Z — label:ai:needs-human (ai:acceptance-unmet) — the PR's own failures (`tests/test_files_touched_scope_guard.py`, `tests/test_orchestrate_lib.py`, `shellcheck`) were never repaired over 20 commits since 11-14, and the PR now waits for a person — observation
  - The pre-push gate reports "Failures caused by this change: 3"; `rollup=FAILURE`.
- https://github.com/shubhodeep1/coding-workflows/issues/9678 — blocked since 2026-11-21T12:24:06Z — stalled_pipeline:ai:ci-budget,ai:closed — the issue is open but carries the terminal `ai:closed` label and no phase label, so no automation will pick it up again; the step that labelled it without closing it is not visible in this checkout — observation
  - The last stall state (11-18) was `ai:review-blocked` with a conflict override. `implement.yml` is still reported at 440,172 bytes.
- https://github.com/shubhodeep1/coding-workflows/pull/9709 — blocked since 2026-11-29T06:13:29Z — label:ai:needs-human (ai:review-blocked) — a person's PR on `claude/fold-plan-archival-check` conflicts on host-only `.claude/commands/` paths the resolver cannot write; its descope fix-up #10073 cannot be routed to a `claude/*` head — AUD-009
  - #10073's planning comment: "unblock_actions.py routes only ai/issue-N heads". `mergeable=CONFLICTING`.
- https://github.com/shubhodeep1/coding-workflows/issues/9938 — blocked since 2026-11-24T15:02:06Z — stalled_label:ai:blocked — this descope fix-up for PR #9283 was filed without an `Integration branch:` line before the routing fix in `_fixup_body` (comment "#9938"); the existing issue was never re-routed or re-filed — AUD-009
  - Planning blocked on 11-22 with "planning and implement ref is main with no Integration branch line"; there was no activity after that.
- https://github.com/shubhodeep1/coding-workflows/issues/10064 — blocked since 2026-11-25T02:24:20Z — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — automation-path plan hold `path_not_granted` waits for a maintainer `/approved` by design — observation
  - Hold comment of 11-24 17:50 names `plan.yml`, `files_touched_scope_guard.py` and `orchestrate_poll_process.sh`. No maintainer has answered for 4 days.
- https://github.com/shubhodeep1/coding-workflows/issues/10073 — blocked since 2026-11-24T22:07:37Z — stalled_label:ai:blocked — an unblock descope fix-up whose target head `claude/fold-plan-archival-check` is not `ai/issue-<n>`, so no `Integration branch:` line is written and planning blocks — AUD-009
  - `_fixup_ops` (`scripts/unblock_actions.py:1145-1160`) still creates the issue for heads that `_fixup_body` (1131-1139) cannot route.
- https://github.com/shubhodeep1/coding-workflows/pull/10123 — blocked since 2026-11-27T01:31:25Z — label:ai:needs-human (ai:acceptance-unmet) — the review sweep's round cap (22 rounds in 48 hours on head `de9ce1e4`); this is the main-side base-deletion supersede that #9442 needs — https://github.com/shubhodeep1/coding-workflows/issues/10304
  - The acceptance table shows every red-on-base test met, yet the review never approved.
- https://github.com/shubhodeep1/coding-workflows/issues/10134 — blocked since 2026-11-25T23:12:54Z — stalled_label:ai:blocked — the operator-step fix-up for project #9421 was told to change `scripts/verify_integration_fingerprints.py` "on the default branch", but as a project fix-up it carries `Integration branch: orchestrator/project-9421`, where #9930 had already added the supersede, so planning found "nothing to implement" — AUD-009
  - Planning comment of 11-25 21:28: "work is already on the planning ref; nothing to implement".
- https://github.com/shubhodeep1/coding-workflows/pull/10139 — blocked since 2026-11-29T04:20:06Z — label:ai:needs-human (ai:acceptance-unmet) — handed to a person 2 hours before the window closed; the audit data does not show the trigger (probably the review round cap) — observation
  - Pre-push gate passed with 0 failures caused by the change; `rollup=PENDING`.
- https://github.com/shubhodeep1/coding-workflows/issues/10289 — blocked since 2026-11-29T05:27:18Z — label:ai:needs-human (ai:awaiting-approval, ai:workflow-heal) — the heal plan needed `scripts/review_conflict_resolve.sh`, which is outside the heal scope (AUD-005). Standalone stall recovery then posted `/approved` despite the hold that says `/approved` cannot help, and the issue escalated — AUD-006
  - Hold `heal_scope_plan_out_of_scope` at 20:38, then "/approved — Standalone stall recovery: plan approval stalled" at 21:45.
- https://github.com/shubhodeep1/coding-workflows/issues/10262 — blocked since 2026-11-28T12:57:09Z — ai:waiting-on-dependency (excluded from tier-1) — waits for PR #10252 to merge, but its blocker finding (and the later security finding in #10314) keeps #10252 from merging; this circular wait can only end at the 7-day escalation — AUD-002
  - The parking comment shows `AI_DEPENDENCY_WAIT_V1 {"kind":"pr","number":10252}` on its own source PR.
- private:aa1bda27#9 — blocked since 2026-11-22T03:19:35Z — stalled_pipeline:ai:operator-step — waiting on a person's operator step — AUD-008
  - Metadata only.
- private:aa1bda27#16 — blocked since 2026-11-23T09:37:41Z — stalled_pipeline:ai:retro — retro tracker; tier-1 false positive — AUD-008
  - Metadata only.
- private:aa1bda27#20 — blocked since 2026-11-22T08:18:19Z — stalled_pipeline:ai:security-audit — security-audit tracker; tier-1 false positive — AUD-008
  - Metadata only.
- private:aa1bda27#51 — blocked since 2026-11-22T18:54:00Z — label:ai:needs-human — handed to a person; no detail available for a private item — observation
  - Metadata only.
- private:aa1bda27#54 — blocked since 2026-11-22T18:54:01Z — stalled_pipeline:ai:operator-step — waiting on a person's operator step — AUD-008
  - Metadata only; created one second after #51, so probably its operator-step companion.
- private:ff011075#640 — blocked since 2026-11-22T08:18:18Z — stalled_pipeline:ai:security-audit — security-audit tracker; tier-1 false positive — AUD-008
  - Metadata only.
- private:ff011075#909 — blocked since 2026-11-21T04:18:57Z — stalled_pr:checks_failing — PR with failing checks and no activity for 8 days; no detail available — observation
  - Metadata only: `rollup=FAILURE`, `mergeable=MERGEABLE`, 1 commit.
- private:fa127352#38 — blocked since 2026-11-23T09:40:07Z — stalled_pipeline:ai:retro — retro tracker; tier-1 false positive — AUD-008
  - Metadata only.
- private:fa127352#51 — blocked since 2026-11-16T12:40:04Z — label:ai:needs-human — handed to a person 13 days ago — observation
  - Metadata only.
- private:fa127352#79 — blocked since 2026-11-16T12:40:06Z — stalled_pipeline:ai:operator-step — waiting on a person's operator step (companion of #51) — AUD-008
  - Metadata only.
- private:fa127352#94 — blocked since 2026-11-23T04:30:11Z — stalled_pipeline:ai:scheduled-validation-failed — a status tracker that closes when a later scheduled validation passes; not a pipeline work item — AUD-008
  - Metadata only; the underlying validation failure is the consumer's.
- private:57126e9c#255 — blocked since 2026-11-15T08:41:04Z — stalled_pipeline:ai:security-audit — security-audit tracker; tier-1 false positive — AUD-008
  - Metadata only.
- private:57126e9c#268 — blocked since 2026-11-25T18:22:35Z — stalled_pipeline:ai:operator-step — waiting on a person's operator step — AUD-008
  - Metadata only.
- private:97b772f2#4572 — blocked since 2026-11-22T08:18:18Z — stalled_pipeline:ai:security-audit — security-audit tracker; tier-1 false positive — AUD-008
  - Metadata only.
- private:97b772f2#4749 — blocked since 2026-11-24T02:46:05Z — stalled_pipeline:ai:operator-step — waiting on a person's operator step — AUD-008
  - Metadata only.
- private:97b772f2#5379 — blocked since 2026-11-18T03:49:25Z — stalled_pipeline:ai:auto-heal-source — parked on purpose with the consumer-owned `ai:auto-heal-source` label, which keeps it out of clarify, plan and implement; tier-1 false positive — AUD-008
  - Metadata only.
- private:97b772f2#5387 — blocked since 2026-11-18T03:49:23Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5390 — blocked since 2026-11-18T03:49:22Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5391 — blocked since 2026-11-18T03:49:21Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5395 — blocked since 2026-11-18T03:49:20Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5413 — blocked since 2026-11-18T03:49:18Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5414 — blocked since 2026-11-18T03:49:17Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5422 — blocked since 2026-11-18T03:49:16Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5423 — blocked since 2026-11-18T03:49:14Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5443 — blocked since 2026-11-18T03:49:13Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5444 — blocked since 2026-11-17T09:44:15Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5455 — blocked since 2026-11-18T03:49:12Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5466 — blocked since 2026-11-18T03:49:10Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5489 — blocked since 2026-11-18T03:49:26Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5511 — blocked since 2026-11-18T21:01:14Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source (reopened) — AUD-008
  - Metadata only.
- private:97b772f2#5516 — blocked since 2026-11-18T21:01:16Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source (reopened) — AUD-008
  - Metadata only.
- private:97b772f2#5519 — blocked since 2026-11-18T21:01:18Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source (reopened) — AUD-008
  - Metadata only.
- private:97b772f2#5523 — blocked since 2026-11-18T22:57:33Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5525 — blocked since 2026-11-19T00:35:13Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5552 — blocked since 2026-11-19T09:49:20Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5557 — blocked since 2026-11-19T10:44:32Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5561 — blocked since 2026-11-19T10:48:42Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5576 — blocked since 2026-11-19T17:35:09Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5604 — blocked since 2026-11-20T02:12:53Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5624 — blocked since 2026-11-20T06:34:24Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5647 — blocked since 2026-11-20T14:41:08Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5650 — blocked since 2026-11-20T16:35:58Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5671 — blocked since 2026-11-21T00:41:06Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5695 — blocked since 2026-11-21T10:12:51Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5703 — blocked since 2026-11-21T14:37:32Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5704 — blocked since 2026-11-22T04:24:38Z — label:ai:needs-human — handed to a person; no detail available — observation
  - Metadata only.
- private:97b772f2#5724 — blocked since 2026-11-22T07:41:54Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5799 — blocked since 2026-11-24T09:14:53Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5805 — blocked since 2026-11-24T13:09:29Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5808 — blocked since 2026-11-24T19:39:47Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5809 — blocked since 2026-11-24T23:44:37Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5815 — blocked since 2026-11-25T09:03:22Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5822 — blocked since 2026-11-25T12:21:18Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5823 — blocked since 2026-11-25T12:36:53Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5824 — blocked since 2026-11-25T15:28:14Z — stalled_pipeline:ai:done — open in `ai:done` for 4 days; whether its PR merged or stalled cannot be seen for a private item — observation
  - Metadata only.
- private:97b772f2#5825 — blocked since 2026-11-25T15:49:24Z — stalled_pipeline:ai:done — same as #5824 — observation
  - Metadata only.
- private:97b772f2#5826 — blocked since 2026-11-25T13:04:15Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5857 — blocked since 2026-11-26T17:41:57Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.
- private:97b772f2#5867 — blocked since 2026-11-27T08:48:08Z — stalled_pipeline:ai:auto-heal-source — consumer-parked auto-heal source — AUD-008
  - Metadata only.

## Fix Plans

### AUD-001: Unreachable-findings follow-up is re-created whenever the cached ledger has lost its number
**Root cause:** `review_unreachable_followup_sync` reads the follow-up number only from the ledger header (`UNREACHABLE_FOLLOWUP_ISSUE:`). It checks for an existing open issue only when the header holds the `orphan` sentinel. The ledger comes from a best-effort `actions/cache/restore` (`continue-on-error: true`, prefix restore-key). When a restore misses or returns an older save without the header, the function runs `gh issue create` again.
**Evidence:** #10262, #10278, #10312 and #10314 all have the title "Review findings the autofix editor cannot reach - PR #10252" and the marker `AI_REVIEW_UNREACHABLE_FOLLOWUP pr=10252`. They were created at 12:28, 18:22, 03:44 and 04:12.
**Change:** In `scripts/review_apply_fixes.sh:1132-1158`, run the existing `ru_find_jq` lookup (one `gh issue list` call) whenever the ledger has no numeric `UNREACHABLE_FOLLOWUP_ISSUE`, not only on the orphan path, and keep the "lookup failed → skip create" fail-safe. The lookup at line 1150 already has the right shape. Optionally widen it to `--state all` so a follow-up closed as resolved is reused or commented on instead of duplicated. Update the contract comment at 1092-1105 (one list call per round when the ledger has no number).
**Tests:** `tests/test_review_unreachable_followup.py`: (a) no ledger header and an existing open issue with the marker → comment, no create; (b) no header and no match → one create; (c) lookup fails → no create.
**Expected saving:** one follow-up issue per PR instead of 4, and 3 fewer clarify runs, dependency parks and Telegram messages per affected PR.
**Risk:** low; one extra list call only on rounds whose ledger has no number.
**Existing tracking:** none (follow-up feature from #10057).

### AUD-002: An unreachable blocker finding is parked waiting on the PR it blocks
**Root cause:** The follow-up body says `Refs #<pr>` and that the PR cannot be fixed in its own loop (`scripts/review_apply_fixes.sh:1215-1235`). Clarify then reads the source PR as a dependency and parks the follow-up in `ai:waiting-on-dependency`. When the finding is a blocker or security finding ("it still keeps the PR blocked", line 1235), the PR cannot merge until the follow-up lands, and the follow-up waits for the PR to merge. For `live_safety_hook` paths (`.claude/hooks/`), no sandboxed editor can make the fix in either place.
**Evidence:** #10262, #10278, #10312 and #10314 are each parked with `AI_DEPENDENCY_WAIT_V1 {"kind":"pr","number":10252}`. The findings are severity `blocker`, and #10314 includes a "Security finding" bullet.
**Change:** (1) In the body builder at `scripts/review_apply_fixes.sh:1215-1247`, when any listed finding is blocker or security severity, write a machine-readable `<!-- AI_REVIEW_UNREACHABLE_BLOCKS_SOURCE pr=<n> -->` line and state that the source PR waits on this issue. (2) In the clarify dependency-wait detection, never record the source PR named by that marker as a dependency (the code that writes `AI_DEPENDENCY_WAIT_V1` was not located in this read-only pass; the implementer must find it). (3) For `live_safety_hook` reasons, hand the PR to a person once with the exact host-side copy needed, instead of filing a follow-up nobody can implement.
**Tests:** a body-builder test asserting the marker for blocker or security rows; a clarify dependency test asserting that a follow-up carrying the marker is not parked on its own source PR.
**Expected saving:** removes a deadlock that otherwise lasts until `DEPENDENCY_WAIT_ESCALATE_DAYS` (7 days), plus repeated review rounds on #10252.
**Risk:** medium; it touches clarify's dependency classifier, so keep the change limited to the marker.
**Existing tracking:** none.

### AUD-003: Engine-fallback heal fingerprint is per role, so one broker refusal opens one heal issue per role
**Root cause:** `engine_fallback_fingerprint(role, reason)` (`scripts/workflow_failure_heal.py:2242-2244`) hashes the role into the fingerprint. One broker-side cause (`broker_refused_workflow_sha_unverifiable`) seen by SECURITY_AUDIT, PLAN, WAVE_JUDGE and STALL_JUDGE therefore files separate heal issues. The phase-failure path files yet another for the same cause.
**Evidence:** #9861, #9955, #10035, #9866 and the still-open https://github.com/shubhodeep1/coding-workflows/issues/9865. The owner's 11-23 comment on #9861 and #9955 moves all of them to #9990.
**Change:** In `engine_fallback_fingerprint` and its caller near `scripts/workflow_failure_heal.py:2288-2346` (where `pool_reason` is added to the evidence), use `fingerprint("ai-engine-fallback", "pool", <pool_reason token>)` when the pool reason is a valid `broker_refused_*` / `broker_unavailable_*` token, and keep the per-role fingerprint otherwise. Apply the same pool-reason key in `phase_failure_fingerprint` (line 4298) when the failure evidence carries `AI_ENGINE_FALLBACK_REPORT ... pool_reason=`.
**Tests:** `tests/test_workflow_failure_heal.py`: two roles with the same broker pool reason give one fingerprint; a role without a pool reason keeps today's fingerprint.
**Expected saving:** 4 to 5 heal issues per broker incident become 1, along with the plan runs and the 4 to 7 days of counterfactual holds each one goes through.
**Risk:** low; additive, keyed on an allowlisted token.
**Existing tracking:** https://github.com/shubhodeep1/coding-workflows/issues/9865 (same cause, still open); #9990 for the broker fix itself.

### AUD-004: Heal intake opens an upstream issue for a single inconclusive failure
**Root cause:** `UPSTREAM_ISSUE_CLASSIFICATIONS = ("workflow-defect", "inconclusive")` (`scripts/workflow_failure_heal.py:294`) opens an issue for an `inconclusive` diagnosis even when only one run failed. Such plans cannot pass the counterfactual gate, are held, and expire unfixed.
**Evidence:** #10053 ("Consecutive failed implement runs on this issue: 1", git 403, held UNVERIFIED, expired after 4 days). #9724 is similar (partly delivered through PR #9729; the rest expired).
**Change:** In the intake decision that uses `UPSTREAM_ISSUE_CLASSIFICATIONS`, require for `inconclusive` that the consecutive-failure count is ≥ 2 or that the same fingerprint was reported before. Otherwise log `WORKFLOW_HEAL skip reason=inconclusive_single` and file nothing. Add an env switch with default `true` (§8).
**Tests:** `tests/test_workflow_failure_heal.py`: inconclusive with count 1 → no issue; inconclusive with count 2 → issue; workflow-defect with count 1 → issue (unchanged).
**Expected saving:** about one heal issue per day of noise, plus its clarify and plan runs and the hold notices.
**Risk:** medium; a real but rare defect waits for a second occurrence. The switch restores today's behaviour.
**Existing tracking:** none.

### AUD-005: Heal scope marker omits the scripts the failing step runs
**Root cause:** `render_heal_scope_marker` (`scripts/workflow_failure_heal.py:4885-4922`) admits the crash file, the workflow paths, test subjects, suspect commits and changed files. It does not admit the `scripts/*.sh|*.py` that the failing step's `run:` body invokes. When the defect sits in such a script, the plan is held `heal_scope_plan_out_of_scope` or confined to tests, which gives counterfactual `FAIL`.
**Evidence:** #9837 (fix needed in `scripts/clarify_isolated_run.sh`, scope `tests/**` only); #10289 (fix needed in `scripts/review_conflict_resolve.sh` for step "Run Codex resolver, validate, stage, commit"); #9866 (fix needed in `scripts/claude_pool_token.sh`); #10018's history (its first heal, #9863, was held the same way).
**Change:** Add a helper next to `heal_scope_step_script_glob` (around 4816) that reads the failing step's `run:` body in the scoped workflow at the scope commit and extracts directly invoked `scripts/<name>.(sh|py)` paths (`bash scripts/...`, `python3 scripts/...`, `source scripts/...`, `"${SUPPORT_SCRIPTS_DIR}/..."`). Pass them to `render_heal_scope_marker` as `suspect_files`-priority entries, still checked by `_safe_heal_path` and `exists`, and still within the 20-path cap.
**Tests:** `tests/test_workflow_failure_heal_scope_tests.py`: a step body that calls `bash scripts/review_conflict_resolve.sh` puts that path in the marker; a missing script is skipped; the cap is still enforced.
**Expected saving:** heal issues for script defects become implementable instead of expiring after 4 to 7 days (#9837 and #10289 this window).
**Risk:** medium; it widens the edit scope of heal issues, limited to scripts the failing step itself runs.
**Existing tracking:** https://github.com/shubhodeep1/coding-workflows/issues/10289 (one instance).

### AUD-006: Standalone stall recovery auto-approves a plan held as heal-scope out of scope
**Root cause:** Standalone stall recovery posts "/approved — Standalone stall recovery: plan approval stalled. Auto-approving to proceed." for a stalled `ai:awaiting-approval` issue. Its automation-path re-check (tests around `tests/test_orchestrate_poll_process.py:31174-31192`) covers the grant and flag holds, but does not honour a plan-source `ai:automation-path-plan-hold:v1 ... reason=heal_scope_plan_out_of_scope` marker, whose own comment says `/approved` cannot help.
**Evidence:** #10289: hold posted at 20:38, recovery `/approved` at 21:45, then `ai:needs-human`.
**Change:** In the standalone stall auto-approve gate of `scripts/orchestrate_poll_process.sh` (the function that writes `AI_PHASE_GATE_V1 phase=stall_recovery gate=auto_approve`; not in this checkout, so line numbers could not be cited), skip when the latest trusted hold marker has `reason=heal_scope_plan_out_of_scope`, `heal_scope_unverified` or `heal_scope_plan_paths_missing` (the same set `plan.yml:3583` lists). Log `STALL_SKIP ... reason=heal_scope_plan_hold`. The counterfactual-expiry path stays the exit.
**Tests:** a `tests/test_orchestrate_poll_process.py` case shaped like `test_managed_auto_approve_holds_protected_plan_with_flag_off`, with a heal-scope hold comment, asserting no `/approved` and the skip line.
**Expected saving:** stops pointless implement dispatches and false `ai:needs-human` escalations on heal issues.
**Risk:** low.
**Existing tracking:** https://github.com/shubhodeep1/coding-workflows/issues/10289.

### AUD-007: Merge gates on unprotected integration branches ignore a failing quick CI
**Root cause:** `_pr_required_check_names_for_base` (`scripts/pr_checks_lib.sh:173-220`) uses branch protection, and for an unprotected base it falls back to `ORCH_FINAL_MERGE_REQUIRED_CHECKS_DEFAULT` (line 112: `CI,lint,Integration PR readiness check,...,review / gate`). That list has no quick-CI job such as `static-checks`. The judge's `merge_with_followup` gate (`scripts/review_rb_judge.sh:4190-4236`) therefore treats a red `static-checks` as advisory on `orchestrator/project-*` bases.
**Evidence:** #10085 merged with `rollup=FAILURE`. #10265 and #10270 were opened afterwards for the CI blocker. #10270 cites the red integration CI run 46148101475 (`static-checks` and two more jobs). #10206 had added `tests/test_assemble_prompt.py` to `static-checks` earlier the same day. The exact check-run name on integration PRs was not verified in this pass.
**Change:** Add the quick-CI job check-run names (confirm them from `.github/workflows/ci_pr_quick.yml` and `.github/workflows/ci.yml`, e.g. `static-checks` or `quick / static-checks`) to `ORCH_FINAL_MERGE_REQUIRED_CHECKS_DEFAULT` at `scripts/pr_checks_lib.sh:112` and its twin in `scripts/orchestrate_poll_process.sh`. Keep the `ORCH_FINAL_MERGE_REQUIRED_CHECKS` override (§10).
**Tests:** `tests/test_review_merge_train.py` or `tests/test_merge_lease.py`: an unprotected base with a failed `static-checks` makes `_pr_checks_completed` return blocking; a protected base is unchanged.
**Expected saving:** no red merges into integration branches, and no fix-up issues or extra integration CI runs (2 issues and about 1 full CI run this window).
**Risk:** medium; a flaky quick check now blocks integration merges, and the final-CI repair route already handles red heads.
**Existing tracking:** none.

### AUD-008: Tier-1 blocked latch flags tracker and parking labels as stalled pipeline work
**Root cause:** `blocked_latch` (`scripts/issue_pr_audit.py:769-794`) returns `stalled_pipeline:` for any open item with any `ai:*` label that has been idle for `stall_hours` (24). Long-lived trackers and deliberately parked items match: `ai:security-audit` and `ai:retro` (trackers, `.github/ai/label_contract.v1.json:204-211`), `ai:operator-step` (person steps; "the pipeline continues", line 248), `ai:scheduled-validation-failed` (closes on a later passing run, line 256) and the consumer-owned `ai:auto-heal-source`, which keeps an issue out of clarify, plan and implement. Separately, `NEVER_BLOCKED_LABEL` (line 99) hides a dependency wait on the item's own source PR (#10262, AUD-002).
**Evidence:** about 45 of the 59 new blocked items: all `stalled_pipeline:ai:security-audit` / `ai:retro` / `ai:operator-step` / `ai:auto-heal-source` / `ai:scheduled-validation-failed` private items listed above, plus #3577.
**Change:** Add `NON_WORK_LABELS = ("ai:security-audit", "ai:retro", "ai:operator-step", "ai:auto-heal-source", "ai:scheduled-validation-failed")` near `scripts/issue_pr_audit.py:98-104`. In `blocked_latch`, compute `pipeline` from `ai:*` labels minus `NON_WORK_LABELS`, and return `""` when only non-work labels remain. Allow an `ISSUE_PR_AUDIT_NON_WORK_LABELS` env override with this default (§8). Keep hard labels (`ai:needs-human`) blocking. For `ai:operator-step`, optionally flag only when older than a separate threshold (e.g. 14 days).
**Tests:** the issue_pr_audit test module: a tracker issue with only `ai:security-audit` → no latch; `ai:security-audit` + `ai:needs-human` → `label:ai:needs-human`; an ordinary `ai:done` item idle 24 hours → `stalled_pipeline:ai:done` (unchanged).
**Expected saving:** about 45 fewer false blocked lines per audit and a smaller deep-review prompt.
**Risk:** low; an operator step that never finishes is hidden unless the optional age threshold is added.
**Existing tracking:** none.

### AUD-009: Unblock fix-ups are filed where planning cannot route them
**Root cause:** `_fixup_ops` (`scripts/unblock_actions.py:1145-1160`) always files a fix-up. `_fixup_body` (1131-1139) writes `- Integration branch:` only for trusted `ai/issue-<n>` heads (`PR_FIXUP_HEAD_REF_RE`, line 209). Fix-ups for other heads (`claude/*`) land on `main`, where planning rightly refuses them. Fix-ups filed before the #9938 routing fix are never re-routed. Project fix-ups (the `ctx["tracking"]` branch) always inherit the project's integration branch, even when the judge's instructions require the change "on the default branch".
**Evidence:** #10073 (for #9709, head `claude/fold-plan-archival-check`); #9938 (planning blocked on 11-22, still open); #10134 (told to change the default branch, planned on `orchestrator/project-9421`: "work is already on the planning ref; nothing to implement"). These keep #9709 and #9442 blocked.
**Change:** (1) In `_fixup_ops`, for `ctx["kind"] == "pr"` heads that do not match `PR_FIXUP_HEAD_REF_RE` and are not tracking fix-ups, return the existing operator hand-off ops (`_protected_handoff_ops`, 1167+) instead of `create_issue`, so no unroutable issue is filed. (2) Add an optional `target_branch: "default"` field to the verdict schema. For a tracking fix-up with that value, include `Integration branch: <default branch>` in the request so `adopt_unblock_fixup_requests` in `scripts/orchestrate_poll_process.sh` files it against `main`. (3) In `scripts/unblock_scan.py`, re-route or close as superseded any open `ai:unblock-fixup:v1` issue whose body has no Integration branch line while its provenance names a routable head (#9938).
**Tests:** `tests/test_unblock_scan.py` and the unblock_actions tests: a `claude/*` head gives a hand-off and no issue; an `ai/issue-<n>` head keeps today's line; a tracking verdict with `target_branch=default` carries the main line.
**Expected saving:** ends 4 permanently blocked fix-ups, and the planning and clarify runs plus unblock-judge rounds they cause.
**Risk:** medium; it changes the unblock judge's action output, so keep each part behind a default-on switch.
**Existing tracking:** none (#9938 shipped only the `ai/issue-<n>` part).

### AUD-010: Tier-1 `noop` flags orchestrator children closed by the poller's merged sweep
**Root cause:** `scripts/issue_pr_audit.py:743-748` treats a completed, automation-created issue as `noop` unless a `ClosedEvent` has `closer == "PullRequest"`. Orchestrator children merge into integration branches, which GitHub does not auto-close from. The poller's `close_merged_issues_sweep` closes them instead, after labelling them `ai:merged`.
**Evidence:** #10080, #10265, #10270, #10285, #10291, #10292, #10293 and #10306, all closed completed with `ai:merged`. #10293 and #10306 have the comment "Closing: linked PR #N was merged".
**Change:** At `scripts/issue_pr_audit.py:747`, also count as closed-by-PR an item that carries `ai:merged` at close (via the existing `labels_at_close`) or whose `ClosedEvent` follows a merged cross-referenced PR (`CrossReferencedEvent` source state `MERGED`).
**Tests:** an orchestrator child with `ai:merged` and a bot `ClosedEvent` → no `noop`; an automation issue closed completed with no PR and no `ai:merged` → `noop` (unchanged).
**Expected saving:** about 8 fewer false flagged items per audit.
**Risk:** low.
**Existing tracking:** none.

## Observations
- The base-deletion supersede that project #9421 needs exists only on its integration branch (#9930). The main-side copy is in PR #10123, which hit the review round cap (22 rounds in 48 hours). #9442 cannot finish until a person lands #10123. Tracked by https://github.com/shubhodeep1/coding-workflows/issues/10304.
- The release gate on `stable` has been blocked for more than 84 hours (`last_gate_failed`). The budget backport (#10305) merged and the diagnostics PR #10311 is open. Runner starvation of `internal-memory-maintenance` is environmental, per the issue's own deferred scope. Tracked by https://github.com/shubhodeep1/coding-workflows/issues/10303. The smoke run 46140903455 ("✗ Some phases failed", #10259) belongs to the same gate.
- The broker refusals behind #9861, #9866, #9955 and #10035 come from the Claude pool broker Worker's GitHub compare calls running out of REST budget (owner's finding of 11-23, plan #9990). The broker deployment and its read-token secret are operator-side.
- Several PRs are handed to a person by the review round cap, and the audit data does not show their root causes (#9502, #10123, #10139). #9502 has carried its own 3 failing checks since 11-14.
- #9678 is open with the terminal `ai:closed` label, and #3576 got `ai:needs-human` from a path not visible in the audit data. Both need a look at the poller's close and label paths in `scripts/orchestrate_poll_process.sh`, which is missing from this checkout.
- #10064 waits for maintainer approval under the automation-path plan hold, which works as designed.
- Private items with `ai:needs-human`, `ai:done` or failing checks (aa1bda27#51, fa127352#51, 97b772f2#5704, 97b772f2#5824, 97b772f2#5825, ff011075#909) could only be classified from metadata.

## Clean Items
- Counts from the audit data: ai_implement_pr_clean 27, generated_chore_clean 3, human_issue_clean 19, human_pr_clean 16, orchestrator_issue_clean 3, workflow_heal_shubhodeep1_issue_clean 2.
- Sample verdicts, all fine with no missed signal: #10206, #10224, #10250, #10271, #10151, #10301, #10317, #10310, private:97b772f2#5882, private:97b772f2#5886. The tier-1 rule problems this run found (AUD-008, AUD-010, and the hidden circular dependency wait in AUD-002) came from flagged and blocked items, not from the sample.
- Reviewed — no issue:
  - https://github.com/shubhodeep1/coding-workflows/pull/10152 (many commits; merged after a clean security pass)
  - https://github.com/shubhodeep1/coding-workflows/pull/10228 (merged, rollup success)
  - https://github.com/shubhodeep1/coding-workflows/pull/10070 (merged, rollup success)
  - https://github.com/shubhodeep1/coding-workflows/issues/10057 (long cycle; delivered by #10070; the duplicates are AUD-001)
  - https://github.com/shubhodeep1/coding-workflows/issues/10254 (E2E clarify negative test, closed by cleanup)
  - https://github.com/shubhodeep1/coding-workflows/issues/10258 (E2E orchestrate smoke child, cleaned up)
  - https://github.com/shubhodeep1/coding-workflows/issues/10257 (E2E orchestrate smoke child, cleaned up)
  - https://github.com/shubhodeep1/coding-workflows/issues/10256 (E2E orchestrate smoke tracking, cleaned up)
  - https://github.com/shubhodeep1/coding-workflows/pull/10054 (closed by stall recovery after 9 resolver failures; the work was re-issued as #10260)
  - https://github.com/shubhodeep1/coding-workflows/issues/10049 (close_and_reissue to #10260; closed "completed" with `ai:closed` although the work moved to the replacement, a cosmetic state reason)
  - https://github.com/shubhodeep1/coding-workflows/pull/10227 (closed by the stall judge after 4 resolver runs on the same head; re-issue #10261 merged)
  - https://github.com/shubhodeep1/coding-workflows/issues/10223 (re-issued as #10261, which merged; same cosmetic "completed" state reason)
  - https://github.com/shubhodeep1/coding-workflows/pull/10264 (E2E alt-model smoke PR, cleaned up)
  - https://github.com/shubhodeep1/coding-workflows/issues/10259 (E2E smoke; the phase failure belongs to #10303)
  - https://github.com/shubhodeep1/coding-workflows/issues/10255 (E2E alt-model smoke, cleaned up)
  - https://github.com/shubhodeep1/coding-workflows/issues/10080 (delivered by #10085; tier-1 `noop` is AUD-010; the red merge is AUD-007)
  - https://github.com/shubhodeep1/coding-workflows/issues/9892 (delivered by #9902)
  - https://github.com/shubhodeep1/coding-workflows/pull/9902 (merged, rollup success)
  - https://github.com/shubhodeep1/coding-workflows/issues/10018 (work was already on main; the unblock judge closed it correctly)
  - https://github.com/shubhodeep1/coding-workflows/issues/10265 (follow-up caused by AUD-007; the template twin was delivered by #10271 for #10270; `noop` is AUD-010)
  - https://github.com/shubhodeep1/coding-workflows/pull/10126 (merged after a clean editor round)
  - https://github.com/shubhodeep1/coding-workflows/pull/10237 (merged, rollup success)
  - https://github.com/shubhodeep1/coding-workflows/issues/10270 (delivered by #10271; overlaps #10265 as a side effect of AUD-007)
  - https://github.com/shubhodeep1/coding-workflows/pull/9359 (merged, rollup success)
  - https://github.com/shubhodeep1/coding-workflows/issues/9342 (delivered by #9359)
  - https://github.com/shubhodeep1/coding-workflows/issues/10124 (delivered by #10126)
  - https://github.com/shubhodeep1/coding-workflows/issues/10275 (E2E clarify negative test)
  - https://github.com/shubhodeep1/coding-workflows/issues/10279 (E2E orchestrate smoke tracking, cleaned up)
  - https://github.com/shubhodeep1/coding-workflows/issues/10282 (E2E smoke child, cleaned up)
  - https://github.com/shubhodeep1/coding-workflows/issues/10281 (E2E smoke child, cleaned up)
  - https://github.com/shubhodeep1/coding-workflows/pull/10284 (E2E alt-model smoke PR, cleaned up)
  - https://github.com/shubhodeep1/coding-workflows/issues/10274 (E2E alt-model smoke, cleaned up)
  - https://github.com/shubhodeep1/coding-workflows/issues/9724 (part delivered by PR #9729; the remaining plan was held UNVERIFIED and expired by design)
  - https://github.com/shubhodeep1/coding-workflows/issues/9861 (first heal for the broker cause; superseded by #9990, so closing it not planned is appropriate; the duplicates are AUD-003)
  - https://github.com/shubhodeep1/coding-workflows/pull/10163 (merged after a clean security pass)
  - https://github.com/shubhodeep1/coding-workflows/pull/10110 (merged, rollup success)
  - https://github.com/shubhodeep1/coding-workflows/issues/10104 (delivered by #10110)
  - https://github.com/shubhodeep1/coding-workflows/issues/10287 (E2E review-blocked simulation tracking)
  - https://github.com/shubhodeep1/coding-workflows/pull/10286 (E2E smoke PR, cleaned up)
  - https://github.com/shubhodeep1/coding-workflows/issues/10276 (E2E smoke: all phases passed)
  - https://github.com/shubhodeep1/coding-workflows/pull/10133 (merged after a clean security pass)
  - https://github.com/shubhodeep1/coding-workflows/issues/10260 (intended re-issue of #10049, planned and in progress)
  - https://github.com/shubhodeep1/coding-workflows/issues/10091 (delivered by #10133)
  - https://github.com/shubhodeep1/coding-workflows/issues/10285 (orchestrator child merged to the integration branch; `noop` is AUD-010)
  - https://github.com/shubhodeep1/coding-workflows/issues/10292 (same)
  - https://github.com/shubhodeep1/coding-workflows/issues/10293 (same; closed by the sweep after #10297 merged)
  - https://github.com/shubhodeep1/coding-workflows/issues/10291 (same; delivered by #10299)
  - https://github.com/shubhodeep1/coding-workflows/issues/10294 (same)
  - https://github.com/shubhodeep1/coding-workflows/issues/10261 (intended re-issue of #10223; merged)
  - https://github.com/shubhodeep1/coding-workflows/pull/10305 (partial delivery for #10303, using `Refs` correctly)
  - https://github.com/shubhodeep1/coding-workflows/issues/10303 (open heal, in progress; label churn from the partial-delivery restart)
  - https://github.com/shubhodeep1/coding-workflows/issues/10306 (orchestrator child; closed by the sweep after #10308 merged)
  - https://github.com/shubhodeep1/coding-workflows/pull/10311 (second partial-delivery PR for #10303, by design)

## Metrics Appendix

- API calls: rest=126 graphql=11 failed=0
- Items in window: 133; flagged: 63; deep-reviewed: 63; blocked: 76
- Left out at the model input size cap: new blocked 0; flagged 0; clean sample 0; known blocked 0
- Open earlier audit report PRs (window re-read): 0
- engine rc: 0
- model attempt: 1
- model cost: unavailable
- model seconds: 513
- model tokens: unavailable
