<!-- issue-pr-audit: window_start=2026-12-04T06:15:53Z window_end=2026-12-05T06:15:53Z run=47486748536 repos=101 -->
## Executive Summary
- 59 flagged items reviewed (50 in shubhodeep1/coding-workflows, 9 private), plus 3 new and 30 known blocked items. Verdicts: 13 unnecessary, 1 incorrectly resolved, 45 fine. No coverage gaps: no cursor clamps, no read failures, no truncation.
- **Biggest waste: follow-ups for live-copy drift.** The review loop filed 9 "Review findings the autofix editor cannot reach" issues for PRs #10252 and #10376. Every one restated the same drift between `.claude/hooks/prepush_affected_tests.py` and its template, which the required parity test already blocks. Each waited on its parent PR, was planned, and closed as "nothing to implement" (AUD-002). Duplicate issues per PR are a separate cause, tracked by #10564.
- **Every "nothing to implement" verify in the window failed.** 13 issues went through "Planning blocked: human input required" and were then closed 1.5 to 2.6 hours later by the unblock judge with `fixup=none`. The verify runs the listed tests in the gate container with the planning HEAD as both trees. A test that is already red in that container (`tests/test_claude_template_live_parity.py` is listed as an inherited container failure on #10376, #10252 and #10635) therefore always fails, so the verify cannot tell missing work from a broken environment. The judge then closes anyway (AUD-001). This merges the unlanded plans from the 2026-12-01 and 2026-12-03 reports.
- **One wrong completion.** Tracking issue #10483 closed `completed` with `ai:validated` after the unblock judge's descope (#10663) reverted Phase 4 (moving JUDGE_INTERIM to the Claude pool). The dropped phase survives only as a note in a plan document; no follow-up issue was filed (AUD-003).
- **Tier-1 noise from three causes the 2026-12-03 report planned that are still unchanged on main:**
  - `noop` on sweep-closed `ai:merged` and validated tracking issues: 11 false flags (AUD-004).
  - E2E smoke fixtures: 9 false flags (AUD-005).
  - Tracker issues latched as blocked: about 19 entries (AUD-006).

  They dropped out because the 2026-12-04 report only cited them, and the apply project took only that report's own plans (AUD-007).

## Coverage
- shubhodeep1/coding-workflows: items=103 flagged=50 deep_reviewed=50 blocked=2 read_failures=0 status=ok cursor=2026-12-04T06:17:58Z, not clamped
- private:ededf892: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:93b4e916: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:d3b0a60b: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:d358a171: items=0 flagged=0 deep_reviewed=0 blocked=1 read_failures=0 status=ok
- FunTokenHubs/axelar-configs: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:f6d1069f: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:5668f5e5: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:7f209803: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:65c42009: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- FunTokenHubs/ccxt: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:b55b4966: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:24ea2ca7: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:3d02ce78: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:f3124e14: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- FunTokenHubs/freqtrade: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:78e941a7: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:6a6d1fa5: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:ab5e2d8f: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:1674e8f9: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:bf594f45: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:62a8b826: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:1a12ff5e: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:6ce5e85a: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:0e317736: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:f2f1edbb: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:29da452c: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:2808a7f0: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:45ad16fa: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:1f9ae246: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:8c9a6b34: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:1faefb40: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:78f38329: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:27fae29a: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:47833e27: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:c32401c9: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:aee34434: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:3362a64b: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:b23baa89: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:97dbf470: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:6fbdfab7: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:725135b2: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:b4bdd94d: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:d50a6050: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:a17ae4e2: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:a8566cab: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:0d70e9a9: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:628047a6: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:5d57490c: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:0c7d4751: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:67503001: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:dbbb3b32: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:abaaa7dd: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:558c2d16: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:91fa4591: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:04117890: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:150f9389: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:a64c9611: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:0a47de6a: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:8fa0f406: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:18397c32: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:8654e44a: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:68c58cd6: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:0a9486bc: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:ce2df271: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:90683527: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:5219426b: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:54b71b64: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:09c50986: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:e2a3f892: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:6fcb8d06: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:0ffdd245: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:73c1da30: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:8283cd1e: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:a0a74a70: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:a7d344a1: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:817e133b: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:d111d998: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:6dba2a5c: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:787c63c6: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:c4450c33: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:83678c25: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:641fdf7f: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:d485ce79: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:4149a181: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:ce75fa04: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok. Its cursor is 2026-12-04T06:15:53Z (the window start), not the 06:17:58Z the other repositories use. It is not clamped, so this is not a gap.
- private:c1e3d9f5: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:119e5578: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:4acdd7c6: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:49947757: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:1dfdb202: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:64eb8aad: items=8 flagged=3 deep_reviewed=3 blocked=4 read_failures=0 status=ok
- private:1e3b8be2: items=0 flagged=0 deep_reviewed=0 blocked=2 read_failures=0 status=ok
- private:eebf006f: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:aa1bda27: items=0 flagged=0 deep_reviewed=0 blocked=5 read_failures=0 status=ok
- private:ff011075: items=0 flagged=0 deep_reviewed=0 blocked=3 read_failures=0 status=ok
- private:fa127352: items=0 flagged=0 deep_reviewed=0 blocked=5 read_failures=0 status=ok
- private:57126e9c: items=0 flagged=0 deep_reviewed=0 blocked=2 read_failures=0 status=ok
- private:d2870d93: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- private:97b772f2: items=31 flagged=6 deep_reviewed=6 blocked=10 read_failures=0 status=ok
- private:f9436282: items=0 flagged=0 deep_reviewed=0 blocked=0 read_failures=0 status=ok
- **discovery:** 126 repositories discovered, 101 audited, 25 skipped as archived, 0 excluded. No repository was cut by the repository cap (`truncated_by_repo_cap=0`) and the repository listing did not fall back (no `fallback`).
- **Gaps:** no cursor clamps, truncated listings or read failures in this window. No earlier audit report PR is open, so no earlier window was re-read.

## Unnecessary Items
- https://github.com/shubhodeep1/coding-workflows/issues/10626 — creator shubhodeep1 via workflow-heal:shubhodeep1 — filed for the release gate's parity failure on `promote-candidate` (run 47237174709) — same root cause as #10608 (live `.claude/hooks/prepush_affected_tests.py` behind its template after #10543/#10554) under a different workflow fingerprint; it waited on held sync PR #10593, then planning found nothing to implement — https://github.com/shubhodeep1/coding-workflows/issues/10645 (issue dedup gate project; Phase 1 merged, no caller wired yet)
- https://github.com/shubhodeep1/coding-workflows/issues/10634 — creator shubhodeep1 via workflow-heal:shubhodeep1 — filed for the nightly self-test's parity failure (run 47251210078) — third heal for the same live-hook drift; resolved by #10593 with nothing left to implement — https://github.com/shubhodeep1/coding-workflows/issues/10645
- https://github.com/shubhodeep1/coding-workflows/issues/10262 — creator shubhodeep1 via review loop unreachable follow-up (`AI_REVIEW_UNREACHABLE_FOLLOWUP pr=10252`) — must-fix live-hook drift findings (`live_safety_hook`) — the parent PR could not merge without fixing the drift (the parity test is a required check), so the follow-up could only find nothing to implement; it is one of 7 follow-ups for one PR — AUD-002; duplicate issues per PR tracked by https://github.com/shubhodeep1/coding-workflows/issues/10564
- https://github.com/shubhodeep1/coding-workflows/issues/10278 — creator shubhodeep1 via review loop unreachable follow-up (pr=10252) — the same drift finding (iss_a27c18f3dc24b8df) as #10262 — duplicate of a finding the parity check already enforced; closed as nothing to implement — AUD-002; https://github.com/shubhodeep1/coding-workflows/issues/10564
- https://github.com/shubhodeep1/coding-workflows/issues/10357 — creator shubhodeep1 via review loop unreachable follow-up (pr=10252) — class-qualified comparison missing from the live hook — a runtime symptom of the same drift ("the fix is the same as ISSUE 001"); closed as nothing to implement — AUD-002; https://github.com/shubhodeep1/coding-workflows/issues/10564
- https://github.com/shubhodeep1/coding-workflows/issues/10367 — creator shubhodeep1 via review loop unreachable follow-up (pr=10252) — `_is_indirect_entry()` drift in the live hook — "resolved by the Issue 001 copy" by its own text; closed about 20 minutes after its dependency resumed — AUD-002; https://github.com/shubhodeep1/coding-workflows/issues/10564
- https://github.com/shubhodeep1/coding-workflows/issues/10509 — creator shubhodeep1 via review loop unreachable follow-up (pr=10252) — a `duplicate-of:001` block for the same drift — classified as a duplicate by the consolidator yet still filed as a fifth follow-up; closed as nothing to implement — AUD-002; https://github.com/shubhodeep1/coding-workflows/issues/10564
- https://github.com/shubhodeep1/coding-workflows/issues/10576 — creator shubhodeep1 via review loop unreachable follow-up (pr=10252) — must-fix drift at live line 635 — same drift; closed as nothing to implement after #10252 merged — AUD-002; https://github.com/shubhodeep1/coding-workflows/issues/10564
- https://github.com/shubhodeep1/coding-workflows/issues/10579 — creator shubhodeep1 via review loop unreachable follow-up (pr=10252) — drift plus one implicit-execution finding on the live hook — same drift (the security block also asked for the byte copy); closed as nothing to implement — AUD-002; https://github.com/shubhodeep1/coding-workflows/issues/10564
- https://github.com/shubhodeep1/coding-workflows/issues/10377 — creator shubhodeep1 via review loop unreachable follow-up (pr=10376) — live-hook copy direction and a PR-body note — the must-fix is the same parity-enforced drift; the nice-to-have is a PR-description edit, not a file change — AUD-002
- https://github.com/shubhodeep1/coding-workflows/issues/10411 — creator shubhodeep1 via review loop unreachable follow-up (pr=10376) — copy direction of the live hook — the parity check enforces this; the blocks appended later are `CLASSIFICATION: non-actionable` — AUD-002; non-actionable part: prev-report plan «Review loop files unreachable follow-up issues for findings the reviewers classified non-actionable»
- https://github.com/shubhodeep1/coding-workflows/issues/10446 — creator shubhodeep1 via unblock judge accept-with-follow-up (`ai:unblock-provenance:v1 source_pr=10376`; the creating-automation field says "person") — check after #10376 that the two hook copies are byte-identical and run the parity test — this only re-runs a check the integration PR's required parity test already enforces; closed as nothing to implement — AUD-002
- private:97b772f2#6038 — creator not in metadata (private item) via unknown — a pull request with 0 changed files, 0 additions and 2 commits — an empty diff delivers nothing; the creating automation cannot be attributed from redacted metadata — prev-report plan «Redacted private items carry no creating automation, so tier-1 waste in private repositories cannot be attributed»

## Incorrectly Resolved Items
- https://github.com/shubhodeep1/coding-workflows/issues/10483 — creator shubhodeep1 via orchestrator — all four phases delivered (capacity tiers, MEMORY_LEARNINGS, SOFT_ERROR_ANALYZER, JUDGE_INTERIM on the Claude pool) — the unblock judge's descope fix-up #10663 reverted Phase 4 (JUDGE_INTERIM, issue #10585) so final PR #10487 could pass `lint`. The tracking issue then closed `completed` with `ai:validated`. The only record that Phase 4 "must be redone in a new project" is a note in `docs/plans/claude-pool-capacity-tiers-remaining-callers-plan.md`; no follow-up issue appears in the data — AUD-003

## Blocked Items
- private:fa127352#79 — blocked since 2026-12-04T05:12:14Z — stalled_pipeline:ai:operator-step — operator-step tracker waiting for a person by design, read as a stalled pipeline by the idle rule — AUD-006
  - The 2026-12-03 report listed this item as blocked since 2026-11-16. The new date comes from the latch fingerprint (labels plus latch) being reset, not from progress.
  - Metadata only; the latch is the same shape as the known private:fa127352#41 and private:aa1bda27#9.
- private:97b772f2#4749 — blocked since 2026-12-04T05:13:51Z — stalled_pipeline:ai:operator-step — operator-step tracker waiting for a person by design — AUD-006
  - The 2026-12-03 report listed it as blocked since 2026-11-30, so this is a re-latch, not a new stall.
- private:97b772f2#5961 — blocked since 2026-12-04T05:35:26Z — stalled_pr:checks_failing — PR checks are red (rollup FAILURE) with no new commits and no repair path visible in metadata — observation
  - Stats: 25 files, +824/−43, 4 commits, 2 reviews, `MERGEABLE`, rollup `FAILURE`. The 2026-12-03 report already listed it as blocked since 2026-12-01, so it has been stuck about 4 days.
- private:d358a171#18 — blocked since 2026-02-03T20:39:12Z (305 days) — stalled_pr:conflict — PR conflicting for 10 months, no reviews — observation
- private:64eb8aad#316 — blocked since 2026-11-29T08:16:06Z (6 days) — stalled_pipeline:ai:security-audit — security-audit tracker idle by design — AUD-006
- private:64eb8aad#744 — blocked since 2026-11-24T02:39:21Z (11 days) — stalled_pipeline:ai:operator-step — operator-step tracker waiting for a person — AUD-006
- private:64eb8aad#820 — blocked since 2026-12-01T05:57:47Z (4 days) — stalled_pr:checks_failing — red checks, one commit, no repair — observation
- private:64eb8aad#827 — blocked since 2026-12-01T10:28:08Z (4 days) — stalled_pr:checks_failing — red checks, one commit, no repair — observation
- private:1e3b8be2#482 — blocked since 2026-11-29T08:08:21Z (6 days) — stalled_pipeline:ai:security-audit — security-audit tracker idle by design — AUD-006
- private:1e3b8be2#495 — blocked since 2026-10-29T01:57:37Z (37 days) — stalled_pipeline:ai:operator-step — operator-step tracker waiting for a person — AUD-006
- https://github.com/shubhodeep1/coding-workflows/issues/3576 — blocked since 2026-11-29T05:37:33Z (6 days) — label:ai:needs-human (ai:security-audit) — the security-audit tracker has held `ai:needs-human` since finding #10337 stalled. #10337 merged and closed on 2026-12-04, so the latch may now be stale — https://github.com/shubhodeep1/coding-workflows/issues/10343
- https://github.com/shubhodeep1/coding-workflows/issues/3577 — blocked since 2026-11-30T10:13:49Z (5 days) — stalled_pipeline:ai:retro — weekly retro tracker idle between weekly posts by design — AUD-006
- private:aa1bda27#9 — blocked since 2026-11-22T03:19:35Z (13 days) — stalled_pipeline:ai:operator-step — operator-step tracker waiting for a person — AUD-006
- private:aa1bda27#16 — blocked since 2026-11-30T10:18:17Z (5 days) — stalled_pipeline:ai:retro — retro tracker idle by design — AUD-006
- private:aa1bda27#20 — blocked since 2026-11-29T08:07:06Z (6 days) — stalled_pipeline:ai:security-audit — security-audit tracker idle by design — AUD-006
- private:aa1bda27#51 — blocked since 2026-11-22T18:54:00Z (13 days) — label:ai:needs-human — waits for a person (metadata only) — observation
- private:aa1bda27#54 — blocked since 2026-11-22T18:54:01Z (13 days) — stalled_pipeline:ai:operator-step — operator-step tracker waiting for a person — AUD-006
- private:ff011075#640 — blocked since 2026-11-29T08:08:05Z (6 days) — stalled_pipeline:ai:security-audit — security-audit tracker idle by design — AUD-006
- private:ff011075#657 — blocked since 2026-12-02T09:08:57Z (3 days) — stalled_pipeline:ai:operator-step — operator-step tracker waiting for a person — AUD-006
- private:ff011075#909 — blocked since 2026-11-21T04:18:57Z (14 days) — stalled_pr:checks_failing — red checks, no reviews, no repair — observation
- private:fa127352#38 — blocked since 2026-11-30T10:21:06Z (5 days) — stalled_pipeline:ai:retro — retro tracker idle by design — AUD-006
- private:fa127352#41 — blocked since 2026-11-28T06:36:21Z (7 days) — stalled_pipeline:ai:operator-step — operator-step tracker waiting for a person — AUD-006
- private:fa127352#50 — blocked since 2026-11-29T08:13:36Z (6 days) — stalled_pipeline:ai:security-audit — security-audit tracker idle by design — AUD-006
- private:fa127352#94 — blocked since 2026-11-30T04:46:08Z (5 days) — stalled_pipeline:ai:scheduled-validation-failed — scheduled validation failure with no follow-up activity (metadata only) — observation
- private:57126e9c#255 — blocked since 2026-11-29T08:11:43Z (6 days) — stalled_pipeline:ai:security-audit — security-audit tracker idle by design — AUD-006
- private:57126e9c#268 — blocked since 2026-11-25T18:22:35Z (10 days) — stalled_pipeline:ai:operator-step — operator-step tracker waiting for a person — AUD-006
- private:97b772f2#4572 — blocked since 2026-11-29T08:11:35Z (6 days) — stalled_pipeline:ai:security-audit — security-audit tracker idle by design — AUD-006
- private:97b772f2#5822 — blocked since 2026-11-25T12:21:18Z (10 days) — stalled_pipeline:ai:auto-heal-source — auto-heal source issue idle (metadata only) — observation
- private:97b772f2#5823 — blocked since 2026-11-25T12:36:53Z (10 days) — stalled_pipeline:ai:auto-heal-source — auto-heal source issue idle (metadata only) — observation
- private:97b772f2#5824 — blocked since 2026-11-25T15:28:14Z (10 days) — stalled_pipeline:ai:done — open with `ai:done` for 10 days, so likely never closed after delivery (metadata only) — observation
- private:97b772f2#5825 — blocked since 2026-11-25T15:49:24Z (10 days) — stalled_pipeline:ai:done — open with `ai:done`, likely never closed after delivery (metadata only) — observation
- private:97b772f2#5936 — blocked since 2026-11-30T14:21:22Z (5 days) — stalled_pipeline:ai:auto-heal-source — auto-heal source issue idle (metadata only) — observation
- private:97b772f2#5937 — blocked since 2026-11-30T15:21:57Z (5 days) — stalled_pipeline:ai:awaiting-approval — plan waiting for approval with no answer (metadata only) — observation
- private:97b772f2#5990 — blocked since 2026-12-01T16:59:47Z (4 days) — stalled_pr:checks_failing — red checks after 3 commits and 3 reviews, no repair — observation

## Fix Plans
### AUD-001: The "nothing to implement" verify cannot tell missing work from a test that is red in the gate container, and the unblock judge closes these blocks without reading the verify
- **Root cause:**
  - `scripts/plan_nothing_to_implement_verify.sh:156-181` runs the listed tests through `heal_reproduce.sh` with the planning HEAD as both the tested commit and the baseline (`--sha "${pnti_head}" --baseline "${pnti_head}"`). It passes only when every test is `not_reproduced/passes_at_failing_sha` (line 170).
  - A test that fails in the credential-free gate container on that very tree comes back as `not_reproduced/pre_existing` (`scripts/heal_reproduce.sh:227-247`). The step then reports plain `failed`, and the note at lines 107-110 drops the per-test reason (it appears only in the log line, lines 88-92).
  - `tests/test_claude_template_live_parity.py` is one of the tests that is red in the container on the merge-base: the pre-push gate lists it as an inherited failure on #10376, #10252 and #10635. So every verify that names it fails.
  - The block then sits until `unblock_nothing_to_implement_close` in `scripts/unblock_judge.sh:1123-1131` closes it with `fixup=none`, without reading the `Verify:` line. The helper at lines 969-981 checks only the reason literal.
  - Result: one human-input block plus one judge run per issue, a block whose wording claims a person is needed, and no signal when a failure is real.
- **Evidence:** 13 blocks in this window. Each has a "Verify: … did not all pass on the planning ref (failed)" or "no tests found" note, and each was closed by the judge 1.5 to 2.6 hours later with `fixup=none`:
  - https://github.com/shubhodeep1/coding-workflows/issues/10608
  - https://github.com/shubhodeep1/coding-workflows/issues/10626
  - https://github.com/shubhodeep1/coding-workflows/issues/10634
  - https://github.com/shubhodeep1/coding-workflows/issues/10411
  - https://github.com/shubhodeep1/coding-workflows/issues/10377
  - https://github.com/shubhodeep1/coding-workflows/issues/10446
  - https://github.com/shubhodeep1/coding-workflows/issues/10262
  - https://github.com/shubhodeep1/coding-workflows/issues/10278
  - https://github.com/shubhodeep1/coding-workflows/issues/10357
  - https://github.com/shubhodeep1/coding-workflows/issues/10509
  - https://github.com/shubhodeep1/coding-workflows/issues/10415
  - https://github.com/shubhodeep1/coding-workflows/issues/10576
  - https://github.com/shubhodeep1/coding-workflows/issues/10579

  In the cases that can be checked, the work really was present. #10415's requested test exists at `tests/test_prepush_affected_tests.py:353-355`. #10608's drift was synced by #10593 before its plan ran, and the activation comment on #10593 confirmed matching copies. The failed verify therefore came from the environment, not from missing work.
- **Change:**
  - `scripts/plan_nothing_to_implement_verify.sh:165-181`: add a verdict that finishes `blocked` with `reason=env_red` when every test that did not pass is `pre_existing` (red on the planning HEAD inside the gate container). Give it a note that says so, for example "Verify: N listed test(s) also fail in the gate container on the planning ref (pre_existing); this does not show missing work." Append the detail token to the `failed` and `timeout` notes too.
  - `scripts/unblock_judge.sh:969-981` / `1123-1131`: on the no-wait path, keep today's close for blocks whose `Verify:` note is `no_tests` or `env_red`. Hold for a normal judge round only when the note is `failed` with another detail, or `timeout`, and log `UNBLOCK_JUDGE … op=nothing_to_implement outcome=skip reason=verify_failed`. Read only the already-fetched `item_comments.json` (§14).
  - Add a switch with a default in the script, `UNBLOCK_NOTHING_TO_IMPLEMENT_FAILED_VERIFY_HOLD_ENABLED` (default `true`). Register the new log reasons in an `agents.d/` fragment.
- **Tests:**
  - `tests/test_plan_nothing_to_implement_verify.py`: a repro result whose only non-passing tests are `pre_existing` gives `reason=env_red` and its note; a `regression` result stays `failed`.
  - `tests/test_unblock_judge.py`: an `env_red` block and a `no_tests` block still close with `fixup=none`; a `failed` block with a regression detail is judged, not closed; with the switch `false`, behaviour is unchanged.
- **Expected saving:** in this window, 13 honest block notes instead of misleading "human input required" ones, and real failures stop being closed blind. Once the gate image carries the #10249 dependency fixes (python3-yaml), most of these verifies can pass and close in the plan run itself, saving about 13 judge runs a day like this one.
- **Risk:** a real failure inside a test that is also red in the container is still indistinguishable. Fixing the container red list (#10249 hole 2) shrinks that set over time.
- **Existing tracking:** same cause as «The unblock judge's no-wait "nothing to implement" close ignores a failed plan verify» (`analysis/issue-pr-audit-2026-12-03.md:229-236`) and the 2026-12-01 plan it cites. Neither landed: `scripts/unblock_judge.sh:1123-1131` has no verify check. This plan replaces both, scoping the hold so that container-red tests do not turn every such issue into a judge round. The container environment gap itself is tracked by https://github.com/shubhodeep1/coding-workflows/issues/10249 (merged; reaches the gate images through promotion).

### AUD-002: The review ledger opens follow-up issues for findings on paired `.claude/` live copies, which the required parity check already enforces
- **Root cause:**
  - `scripts/review_untrusted_workspace.py:808-809` gives the unreachable reason `live_safety_hook` only to paths in `PAIRED_LIVE_COPIES` (line 76). These are live copies whose template twin the editor can change.
  - `scripts/review_issue_ledger.sh:2207-2215` turns every non-exempt finding on such a path into `status="unreachable"` with `u_followup="pending"`. `review_unreachable_followup_sync` (`scripts/review_apply_fixes.sh:1112-1176`) then opens or extends an `ai:clarification` follow-up issue.
  - Because `tests/test_claude_template_live_parity.py` requires a paired live copy to equal its template, every non-security finding on a paired live copy is one of two things: a template change (reachable) or drift that the PR has to clear before it can merge. A follow-up issue can never have work left once the parent merges.
  - The unblock judge's `accept_with_followup` path (`scripts/unblock_actions.py:1909`) filed #10446 for the same parity re-check.
- **Evidence:**
  - PR #10252 follow-ups: https://github.com/shubhodeep1/coding-workflows/issues/10262, https://github.com/shubhodeep1/coding-workflows/issues/10278, https://github.com/shubhodeep1/coding-workflows/issues/10357, https://github.com/shubhodeep1/coding-workflows/issues/10367, https://github.com/shubhodeep1/coding-workflows/issues/10509, https://github.com/shubhodeep1/coding-workflows/issues/10576, https://github.com/shubhodeep1/coding-workflows/issues/10579.
  - PR #10376 follow-ups: https://github.com/shubhodeep1/coding-workflows/issues/10377, https://github.com/shubhodeep1/coding-workflows/issues/10411.
  - Judge follow-up: https://github.com/shubhodeep1/coding-workflows/issues/10446.
  - All ended "nothing to implement" after the parent merged. Each cost a dependency wait, a plan run and a judge run (AUD-001).
- **Change:**
  - `scripts/review_issue_ledger.sh:2192-2215`: before the `status="unreachable"` branch, when `u_reason` would be `live_safety_hook` and the lens is not security (`unreachable_lens_is_security`), set `status="accepted-residual"`. Add a row to the editor-summary notes (the same channel as `no_change_site_rows` at line 2205) saying "paired live copy: the parity check and the live-copy sync/pre-merge hold carry this change". Write nothing to `UNREACHABLE_NEW_FILE`. Security findings keep today's hold and follow-up.
  - Add switch `REVIEW_UNREACHABLE_PAIRED_LIVE_COPY_RESIDUAL_ENABLED` (default `true`, set in the script).
  - In `prompts/_templates/mode-judge-unblock.txt` and the assembled `prompts/mode-judge-unblock.txt`, state that `accept_with_followup` must not be used when the only follow-up action is re-running a check that is already required on the integration PR.
- **Tests:**
  - `tests/test_review_issue_ledger.py`: a must-fix `live_safety_hook` block becomes accepted-residual with no row in `review_unreachable_new.tsv`; a security-lens block on the same path still produces a row; a `dot_directory` block still produces a row; with the switch `false`, behaviour is unchanged.
  - `tests/test_review_unreachable_followup.py`: the note is rendered in the summary.
- **Expected saving:** 10 follow-up issues in this window. Each one is a clarify, plan and judge round, plus a "human input required" page.
- **Risk:** a real defect that exists only in the live copy is not tracked separately. The parity check makes such a state unmergeable, and the #10612 pre-merge hold (PR #10631) parks the PR with an operator step, so it stays visible.
- **Existing tracking:** related but different: prev-report plan «Review loop files unreachable follow-up issues for findings the reviewers classified non-actionable» (implemented as #10680, covers non-actionable blocks only); https://github.com/shubhodeep1/coding-workflows/issues/10564 (duplicate issues after ledger cache misses); https://github.com/shubhodeep1/coding-workflows/issues/10612 (pre-merge hold). None of them stops must-fix paired-copy follow-ups.

### AUD-003: An unblock-judge descope that reverts a whole orchestrator phase leaves no tracked follow-up, so the tracking issue closes as fully delivered
- **Root cause:** `scripts/unblock_actions.py:1768-1769` handles `descope` by emitting only the fix-up ops (`_fixup_ops(ctx, verdict, "descope")`). Unlike `accept_with_followup` (line ~1909, which files a "Follow-up to #N" issue), nothing records the dropped scope as tracked work. When the descope reverts a merged child phase of an orchestrator project, the validator and the poller later close the tracking issue `completed` with `ai:validated`. The dropped phase lives only in whatever note the fix-up writes into a plan document.
- **Evidence:** https://github.com/shubhodeep1/coding-workflows/issues/10663 (descope r3 reverting Phase 4, issue #10585). https://github.com/shubhodeep1/coding-workflows/pull/10487 merged without Phase 4. https://github.com/shubhodeep1/coding-workflows/issues/10483 closed `completed` with `ai:validated`. No follow-up issue for JUDGE_INTERIM appears in the audit data.
- **Change:**
  - `scripts/unblock_actions.py` (descope branch, lines 1768-1769): when the item is an `ai:orchestrator-tracking` issue and the verdict reverts merged child work, also emit the follow-up-issue op that `accept_with_followup` already uses. Its body names the dropped child issue(s), carries the descope reason, and has `Refs #<tracking>` with no auto-close keyword (§21).
  - `prompts/_templates/mode-judge-unblock.txt` / `prompts/mode-judge-unblock.txt`: require a `dropped_scope` field for a descope on a tracking issue.
  - Add switch `UNBLOCK_DESCOPE_FOLLOWUP_ENABLED` (default `true`).
- **Tests:** `tests/test_unblock_judge.py`: a tracking-issue descope with `dropped_scope` emits one follow-up op with a `Refs` link; a standalone-issue descope is unchanged; a missing `dropped_scope` on a tracking descope fails validation; with the switch off, behaviour is unchanged.
- **Expected saving:** prevents silent loss of delivered-then-reverted phases. In this window that is one whole phase (the JUDGE_INTERIM pool move).
- **Risk:** a descope that was meant to drop scope for good opens a follow-up a person has to close. The follow-up can be closed as not planned.
- **Existing tracking:** none found. `scripts/partial_delivery.py` covers standalone plans with `## Deferred scope`, not judge descopes on projects.

### AUD-004: Tier-1 `noop` fires on orchestrator child issues the merged-PR sweep closed and on validated tracking issues
- **Root cause:** `waste_signals` in `scripts/issue_pr_audit.py:747-748` marks every automation-created issue closed `completed` without a `PullRequest` closer as `noop`. Orchestrator children merge into integration branches and are closed by the poller sweep, labelled `ai:merged`. Tracking issues are linked by `Refs` (§21), so they never have a PR closer either.
- **Evidence:** in this window, 11 false flags, all merged and closed as designed:
  - https://github.com/shubhodeep1/coding-workflows/issues/10613
  - https://github.com/shubhodeep1/coding-workflows/issues/10654
  - https://github.com/shubhodeep1/coding-workflows/issues/10645
  - https://github.com/shubhodeep1/coding-workflows/issues/10682
  - https://github.com/shubhodeep1/coding-workflows/issues/10663
  - https://github.com/shubhodeep1/coding-workflows/issues/10681
  - https://github.com/shubhodeep1/coding-workflows/issues/10680
  - https://github.com/shubhodeep1/coding-workflows/issues/10658
  - https://github.com/shubhodeep1/coding-workflows/issues/10689
  - https://github.com/shubhodeep1/coding-workflows/issues/10690
  - https://github.com/shubhodeep1/coding-workflows/issues/10483 (`ai:validated`)

  Probably also private:64eb8aad#821, #822 and private:97b772f2#6015, #6030 (metadata only).
- **Change:** in `scripts/issue_pr_audit.py:747`, skip `noop` when the labels contain `ai:merged`, or contain both `ai:orchestrator-tracking` and `ai:validated`. Keep `noop` for `ai:closed` closes and for PRs with `changed_files == 0` (line 745).
- **Tests:** in `tests/test_issue_pr_audit.py`: an `ai:merged` child closed by the sweep has no `noop`; a validated tracking issue has no `noop`; an `ai:closed` nothing-to-implement close keeps `noop`; an empty PR keeps `noop`.
- **Expected saving:** about 11 deep-review slots per day.
- **Risk:** a sweep close after an empty merge is no longer flagged on the issue. The PR's own `noop` still catches it.
- **Existing tracking:** the 2026-12-03 report planned this as «Tier-1 `noop` fires on issues the merged-PR sweep closed and on validated tracking issues» (lines 251-258) and the 2026-12-01 report before it. Line 747 is unchanged on main, so this is re-planned under AUD-007.

### AUD-005: Tier-1 rules flag the release gate's E2E smoke fixtures
- **Root cause:** the E2E jobs of `.github/workflows/test-and-mark-stable.yml` create clarify, smoke, alt-model, review-blocked and orchestrate fixtures, then close them as not planned (issues) or unmerged (PRs) during cleanup. `waste_signals` (`scripts/issue_pr_audit.py:707-710`, `749-750`) has no rule for them, so `closed_unmerged_pr`, `issue_not_planned` and `fast_close` fire on every release-gate run.
- **Evidence:** 9 flagged items from run 47373255811:
  - https://github.com/shubhodeep1/coding-workflows/issues/10668
  - https://github.com/shubhodeep1/coding-workflows/issues/10671
  - https://github.com/shubhodeep1/coding-workflows/issues/10672
  - https://github.com/shubhodeep1/coding-workflows/issues/10673
  - https://github.com/shubhodeep1/coding-workflows/pull/10675
  - https://github.com/shubhodeep1/coding-workflows/issues/10667
  - https://github.com/shubhodeep1/coding-workflows/issues/10678
  - https://github.com/shubhodeep1/coding-workflows/pull/10676
  - https://github.com/shubhodeep1/coding-workflows/issues/10669
- **Change:** in `scripts/issue_pr_audit.py`, add a `release_gate_fixture` predicate used by `waste_signals` and `clean_category` (lines 760-766). It requires the pipeline login as author, and one of these:
  - the `e2e-smoke-test` label;
  - a title matching `^(\[Orchestrator\] )?\[E2E [A-Za-z -]+( \d+)?\]` together with a run id;
  - an `ai/issue-<n>` head of such an issue.

  Fixtures skip those three signals and count as `release_gate_fixture_clean`. `long_cycle` is kept.
- **Tests:** in `tests/test_issue_pr_audit.py`: a cleanup-closed smoke fixture is clean; an orchestrator E2E child closed within 2 minutes has no `fast_close`; the same title from another author is still flagged; a fixture stuck for 72 hours still gets `long_cycle`.
- **Expected saving:** about 9 to 14 false flags per release-gate day.
- **Risk:** a real cleanup bug is no longer surfaced by these rules. Release-gate heals still catch gate failures.
- **Existing tracking:** the 2026-12-03 report's «Tier-1 rules flag the release gate's E2E smoke fixtures» (lines 260-267). Not on main (no E2E handling in `scripts/issue_pr_audit.py`); re-planned under AUD-007.

### AUD-006: The blocked latch treats long-lived tracker issues as stalled pipeline work
- **Root cause:** `blocked_latch` in `scripts/issue_pr_audit.py:769-794` latches any open item that has an `ai:*` label and has been idle for `stall_hours` (default 24, line 183) as `stalled_pipeline:`. Retro, security-audit and operator-step trackers are idle by design. Only `ai:waiting-on-dependency` is exempt (line 99). `blocked_fingerprint` (lines 797-799) also re-dates a tracker whenever its labels change, so the same trackers come back as "new blocked".
- **Evidence:**
  - New in this window: private:fa127352#79 and private:97b772f2#4749. The 2026-12-03 report listed both with older dates, so these are re-latches.
  - Known: https://github.com/shubhodeep1/coding-workflows/issues/3577 and 17 private trackers (`ai:security-audit` ×7, `ai:operator-step` ×7, `ai:retro` ×2), as listed under Blocked Items.
- **Change:** in `blocked_latch`, after the hard-label check (line 778), return `""` for an issue that does either of the following:
  - its body starts with `<!-- ai:retro-tracker:v1 -->`, `<!-- ai:security-audit-tracker:v1 -->` or the operator-step tracker marker;
  - it carries only tracker labels (`ai:retro`, `ai:security-audit`, `ai:operator-step`) and no phase label.

  Report the excluded ones as a `trackers_waiting=<n>` count in the digest. Hard labels still latch, so #3576 stays listed.
- **Tests:** in `tests/test_issue_pr_audit.py`: retro, security-audit and operator-step trackers idle for 48 hours are not blocked; a tracker with `ai:needs-human` still latches `label:ai:needs-human`; a non-tracker `ai:operator-step` work item still latches; `trackers_waiting` counts them.
- **Expected saving:** about 19 blocked entries and 2 "new blocked" false diagnoses per day.
- **Risk:** a broken tracker (for example a retro that stopped posting) leaves the blocked list. The count keeps it visible.
- **Existing tracking:** the 2026-12-03 report's «The blocked latch treats long-lived tracker issues as stalled pipeline work» (lines 269-276), cited by the 2026-12-04 report. `blocked_latch` is unchanged on main; re-planned under AUD-007.

### AUD-007: Plans that a later audit report only cites drop out of the apply path
- **Root cause:**
  - The prompt's dedupe rule (`prompts/mode-issue-pr-audit.txt:29-31`) tells each run to cite earlier plans instead of re-planning.
  - The audit data only lists `prior_aud_titles`, read from the newest report alone (`scripts/issue_pr_audit.py:1104-1110`, rendered at line 1394).
  - The analysis-apply project applies only the newest report's own `### AUD-###` sections. Project #10679 took AUD-001/003/004/005/006 of `issue-pr-audit-2026-12-04.md`.
  - So a cause the 2026-12-04 report cited as "prev-report plan …" never reaches any apply project, and nothing records whether it landed.
- **Evidence:** the 2026-12-03 plans for the failed-verify close, tier-1 `noop`, E2E fixtures and tracker latch were cited, not re-planned, by `analysis/issue-pr-audit-2026-12-04.md` (for example lines 206-235). Their code is unchanged on main: `scripts/unblock_judge.sh:1123-1131` and `scripts/issue_pr_audit.py:747` and `769-794` are as described, and there is no E2E handling. Meanwhile the 2026-12-04 plans went into https://github.com/shubhodeep1/coding-workflows/pull/10683.
- **Change:**
  - `scripts/issue_pr_audit.py` `prior_aud_titles` (lines 1104-1110): also collect the titles that the newest report's item lines cite as «prev-report plan …», together with the report file they came from. Render them at line 1394 under a separate heading, "Earlier plans cited but not yet applied (plan again unless landed)".
  - `prompts/mode-issue-pr-audit.txt:29-31`: allow citing instead of re-planning only for plans of the immediately previous report or an open apply PR. A cause whose plan exists only in an older report must be planned again with an `AUD-###` heading, after checking whether the change has landed.
  - Keep `scripts/check_issue_pr_audit_report.py` unchanged unless it rejects the new heading text.
- **Tests:** in `tests/test_issue_pr_audit.py`: a newest report that cites an older plan title yields that title in the new list; the rendered audit data contains the new heading; a report with no citations renders `- none`.
- **Expected saving:** keeps planned fixes from being lost. Four plans in this window (AUD-001, AUD-004, AUD-005, AUD-006) had dropped out this way, the oldest for 4 days.
- **Risk:** a cause can be planned twice when its fix is in flight on an integration branch not yet on main. The apply step should dedupe by title against open projects.
- **Existing tracking:** none.

## Observations
- private:d358a171#18 (conflicting for 305 days), private:64eb8aad#820, #827, private:ff011075#909, private:97b772f2#5990 and #5961 are PRs with red checks or conflicts and no repair activity. Metadata only, so the cause cannot be placed in this repository's automation.
- private:97b772f2#5822, #5823 and #5936 (`ai:auto-heal-source`), #5824 and #5825 (open with `ai:done`), #5937 (`ai:awaiting-approval`), private:fa127352#94 (`ai:scheduled-validation-failed`) and private:aa1bda27#51 (`ai:needs-human`) are idle in a consumer repository. Metadata only.
- The release blocker on `stable` (CI `lint` red on tip `97b88d7af355`; fix #10628 on `main` not yet promoted) is tracked by the open heal https://github.com/shubhodeep1/coding-workflows/issues/10694. Its plan is on counterfactual hold (`partial_jobs_not_deferred`: the `validate` job is not named under Deferred scope). That wait is for a person.

## Clean Items
- **Counts from the audit data:** ai_implement_pr_clean 32, generated_chore_clean 2, human_issue_clean 30, human_pr_clean 13, orchestrator_issue_clean 4, workflow_heal_shubhodeep1_issue_clean 2.
- **Sample verdicts:** the tier-1 rules missed nothing in the sample.
  - https://github.com/shubhodeep1/coding-workflows/pull/10593: fine. The held `.claude` sync needed a human because the template change came from a pipeline branch. That provenance hold is now covered by auto-approval in #10627 / PR #10635.
  - https://github.com/shubhodeep1/coding-workflows/pull/10657: fine. It delivered the acceptance test for #10654.
  - https://github.com/shubhodeep1/coding-workflows/issues/10694: fine. It is an open heal under counterfactual hold.
  - https://github.com/shubhodeep1/coding-workflows/pull/10691: fine. It carries `ai:acceptance-unmet` although its body's acceptance table shows every row met. The label is synced only after an autofix commit (`scripts/review_autofix_step_prepush_test_gate.sh:1229-1287`), so one of the two is stale. This is low confidence and not waste, so there is no plan.
  - https://github.com/shubhodeep1/coding-workflows/issues/10629: fine.
  - https://github.com/shubhodeep1/coding-workflows/pull/10655: fine.
  - private:64eb8aad#835, private:97b772f2#6044, #6040 and #6048: fine (metadata only).
- **Reviewed — no issue:**
  - **AUD-004 (sweep-closed or validated issues flagged `noop`):** https://github.com/shubhodeep1/coding-workflows/issues/10613, https://github.com/shubhodeep1/coding-workflows/issues/10645, https://github.com/shubhodeep1/coding-workflows/issues/10682, https://github.com/shubhodeep1/coding-workflows/issues/10663 (descope fix-up merged as instructed), https://github.com/shubhodeep1/coding-workflows/issues/10681, https://github.com/shubhodeep1/coding-workflows/issues/10680, https://github.com/shubhodeep1/coding-workflows/issues/10658, https://github.com/shubhodeep1/coding-workflows/issues/10689, https://github.com/shubhodeep1/coding-workflows/issues/10690.
  - https://github.com/shubhodeep1/coding-workflows/issues/10654: `noop` false alarm (AUD-004). Its plan found option 1 already shipped and delivered the acceptance-criterion test as PR #10657.
  - **AUD-005 (E2E fixtures, cleaned up as designed):** https://github.com/shubhodeep1/coding-workflows/issues/10668, https://github.com/shubhodeep1/coding-workflows/issues/10671, https://github.com/shubhodeep1/coding-workflows/issues/10672, https://github.com/shubhodeep1/coding-workflows/issues/10673, https://github.com/shubhodeep1/coding-workflows/pull/10675, https://github.com/shubhodeep1/coding-workflows/issues/10667, https://github.com/shubhodeep1/coding-workflows/issues/10678, https://github.com/shubhodeep1/coding-workflows/pull/10676, https://github.com/shubhodeep1/coding-workflows/issues/10669.
  - **Long cycle or many review rounds, merged green with no follow-up fix or revert:** https://github.com/shubhodeep1/coding-workflows/pull/10397, https://github.com/shubhodeep1/coding-workflows/issues/10387, https://github.com/shubhodeep1/coding-workflows/pull/10572, https://github.com/shubhodeep1/coding-workflows/pull/10631, https://github.com/shubhodeep1/coding-workflows/pull/10649, https://github.com/shubhodeep1/coding-workflows/pull/10595, https://github.com/shubhodeep1/coding-workflows/pull/10635, https://github.com/shubhodeep1/coding-workflows/pull/10487, https://github.com/shubhodeep1/coding-workflows/issues/10337.
  - **Long cycle caused by the editor sandbox being unable to write `.claude/`** (now covered by the #10612 pre-merge hold): https://github.com/shubhodeep1/coding-workflows/pull/10252, https://github.com/shubhodeep1/coding-workflows/issues/10249, https://github.com/shubhodeep1/coding-workflows/pull/10376, https://github.com/shubhodeep1/coding-workflows/issues/10374.
  - **Needed, resolved by the work landing elsewhere; latency from AUD-001:** https://github.com/shubhodeep1/coding-workflows/issues/10608 (red `main` resolved by sync #10593) and https://github.com/shubhodeep1/coding-workflows/issues/10415 (its test is at `tests/test_prepush_affected_tests.py:353-355`).
  - https://github.com/shubhodeep1/coding-workflows/issues/10557: inconclusive heal, held by counterfactual approval and closed after the failure did not recur. The hold behaviour is prev-report plan «The stale-close for counterfactual-held heal issues needs whole-workflow green runs, so an unrelated red keeps the hold forever».
  - https://github.com/shubhodeep1/coding-workflows/pull/10697: `duplicate_title` on a generated chore PR. The fix (prev-report plan «Tier-1 `duplicate_title` fires on recurring generated chore PRs», #10682) is on `orchestrator/project-10679`, not yet on `main`.
  - https://github.com/shubhodeep1/coding-workflows/pull/10683: the open integration PR that carries the 2026-12-04 plans. Its rollup is FAILURE, but it is about 10 hours old and still under review.
  - **Private, metadata only, no waste shown:** private:64eb8aad#826, private:64eb8aad#822 and private:64eb8aad#821 (probably the AUD-004 pattern), private:97b772f2#5917 (closed unmerged with green checks; the reason is not visible), private:97b772f2#6030 and private:97b772f2#6015 (probably the AUD-004 pattern), private:97b772f2#5943, private:97b772f2#5518.

## Metrics Appendix

- API calls: rest=121 graphql=9 failed=0
- Items in window: 142; flagged: 59; deep-reviewed: 59; blocked: 34
- Left out at the model input size cap: new blocked 0; flagged 0; clean sample 0; known blocked 0
- Open earlier audit report PRs (window re-read): 0
- engine rc: 0
- model attempt: 1
- model cost: unavailable
- model seconds: 522
- model tokens: unavailable
