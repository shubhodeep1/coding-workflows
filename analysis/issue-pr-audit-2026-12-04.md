<!-- issue-pr-audit: window_start=2026-12-03T06:52:01Z window_end=2026-12-04T06:17:58Z run=47278069558 repos=100 -->
## Executive Summary

- 98 flagged or new-blocked items were classified across 100 audited repositories: 55 unnecessary, 6 incorrectly resolved, 38 blocked (5 new, 33 known) and 20 tier-1 false alarms. 1 of the 10 clean-sample items was a missed problem.
- **Template-only `.claude` changes merged and turned `main` red.** PRs #10574 and #10575 changed only the template copy of the pre-push hook and left the live copy behind. The parity test then failed on `main` from about 10:04 UTC on 2026-12-03. Downstream effects:
  - the release-gate heal #10609 was opened;
  - #10580 and #10587 were reopened by the check-after-merge;
  - PR #10487 was blocked on `review_editor_sandbox_path_excluded`;
  - the cause is already tracked by #10612 and #10608.
- **The check-after-merge blames issues for failures already on `main`.** It reopened #10580 and #10587 on a CI run that was red for that inherited reason (new AUD-003). The unblock judge then closed both as "nothing to implement" while the plan's verify step was still failing. That close is the cause of plan "The unblock judge's no-wait 'nothing to implement' close ignores a failed plan verify" in the previous report.
- **Review follow-up issues are filed for findings the reviewers called non-actionable.** #10543 was rated "non-actionable / reviewer-wrong", yet it was planned and implemented as PR #10574, which started the red-`main` chain (new AUD-001). #10578 is the same pattern.
- **Held heal issues never time out while their workflow is red for another reason.** The stale-close only counts whole-workflow green runs, so #10557 is stuck and #10555 sat for 2 days after its fix had shipped (AUD-002).
- **Smaller defects:**
  - #10064 was refused because the scope parser took a quoted example `files_touched:` block as the grant (AUD-004).
  - Tier-1 rules raised a false alarm on a recurring nightly chore PR (AUD-005) and missed #10543 (AUD-006).
  - 50 private-repo duplicate or not-planned closures cannot be attributed to any automation, because the audit data gives no creating automation for redacted items (AUD-007).

## Coverage

This window has no cursor clamps, truncated listings, read failures or discovery fallback. There are no open earlier audit report PRs, so this window re-reads no earlier window.

Coverage gaps:
- coding-workflows: 43 flagged, 29 deep-reviewed; the 14 flagged items not deep-reviewed are not in the audit data.
- private:ff011075: 13 flagged, 8 deep-reviewed.
- private:97b772f2: 46 flagged, 43 deep-reviewed.
- private:fa127352: its 1 flagged item was not deep-reviewed and is not listed.
- Discovery: 125 repositories discovered, 100 audited, 25 archived ones skipped, 0 excluded. `truncated_by_repo_cap=0` (no repository cut by the cap); no `fallback` (the repository listing did not fail).

Per repository:
- shubhodeep1/coding-workflows: items 96, flagged 43, deep-reviewed 29, blocked 6, read failures 0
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
- private:c1e3d9f5: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:119e5578: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:4acdd7c6: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:49947757: items 1, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:1dfdb202: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:64eb8aad: items 1, flagged 0, deep-reviewed 0, blocked 6, read failures 0
- private:1e3b8be2: items 0, flagged 0, deep-reviewed 0, blocked 2, read failures 0
- private:eebf006f: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:aa1bda27: items 0, flagged 0, deep-reviewed 0, blocked 5, read failures 0
- private:ff011075: items 13, flagged 13, deep-reviewed 8, blocked 3, read failures 0 (gap: 5 flagged items not deep-reviewed)
- private:fa127352: items 1, flagged 1, deep-reviewed 0, blocked 4, read failures 0 (gap: its flagged item is not in the audit data)
- private:57126e9c: items 0, flagged 0, deep-reviewed 0, blocked 2, read failures 0
- private:d2870d93: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:97b772f2: items 64, flagged 46, deep-reviewed 43, blocked 9, read failures 0 (gap: 3 flagged items not deep-reviewed)
- private:f9436282: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0

## Unnecessary Items

- https://github.com/shubhodeep1/coding-workflows/issues/9938 — creator shubhodeep1 via unblock judge (descope fix-up, `ai:unblock-fixup:v1 round=2`; data field says person) — created to apply a round-2 descope to PR #9283's head branch — planning refused it on 2026-11-22 because the fix-up had no Integration branch line, PR #9283 closed unmerged the same day, and the orphan sat `ai:blocked` for 12 days until the owner closed it — tracking https://github.com/shubhodeep1/coding-workflows/issues/10629
- https://github.com/shubhodeep1/coding-workflows/issues/10555 — creator shubhodeep1 via workflow-heal:shubhodeep1 — filed for the release gate's Phase 1 Clarify-run lookup failure (run 46884306440) — the same fix (back-dating `created_after`) shipped in #10556 at 16:32 on 2026-12-02 while this issue sat under a counterfactual hold (UNVERIFIED); the stale-close never fired because later gate runs on `stable` failed at later stages, and the owner closed it by hand 2 days later — AUD-002
- https://github.com/shubhodeep1/coding-workflows/issues/10578 — creator shubhodeep1 via review loop unreachable follow-up (`AI_REVIEW_UNREACHABLE_FOLLOWUP pr=10574`) — filed for live-copy drift of `.claude/hooks/prepush_affected_tests.py` — the only finding was `CLASSIFICATION: non-actionable`, `REJECTION_KIND: out-of-scope` (both reviewers rated it a NIT, and the post-merge sync covers it); the owner closed it with nothing to fix — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/10590 — creator shubhodeep1 via review loop unreachable follow-up (`pr=10575`) — filed for live-copy drift of the same hook — both findings ask to mirror a template change into `.claude/`, which the post-merge sync (held PR #10593) does; nothing in the issue was actionable by the pipeline, and the owner closed it — tracking https://github.com/shubhodeep1/coding-workflows/issues/10612
- https://github.com/shubhodeep1/coding-workflows/issues/10543 — creator shubhodeep1 via review loop unreachable follow-up (`pr=10522`; clean sample, tier-1 missed it) — filed for a TOCTOU note in `_load_stamp` — the finding was `CLASSIFICATION: non-actionable`, `REJECTION_KIND: reviewer-wrong` ("No change needed beyond ISSUE 001"), yet it was planned and implemented as PR #10574, which left the live hook behind and turned `main` red — AUD-001
- private:ff011075#922 — creator not in metadata (private item) — closed as duplicate after more than 72 h — the duplicate close shows it was not needed; the creating automation cannot be determined from metadata — AUD-007
- private:ff011075#925 — creator not in metadata (private item) — closed as duplicate after more than 72 h — duplicate of another item; not attributable from metadata — AUD-007
- private:ff011075#929 — creator not in metadata (private item) — closed as duplicate after more than 72 h — duplicate of another item; not attributable from metadata — AUD-007
- private:ff011075#941 — creator not in metadata (private item) — closed as duplicate after more than 72 h — duplicate of another item; not attributable from metadata — AUD-007
- private:ff011075#944 — creator not in metadata (private item) — closed as duplicate after more than 72 h — duplicate of another item; not attributable from metadata — AUD-007
- private:ff011075#956 — creator not in metadata (private item) — closed as duplicate after more than 72 h — duplicate of another item; not attributable from metadata — AUD-007
- private:ff011075#962 — creator not in metadata (private item) — closed as duplicate after more than 72 h — duplicate of another item; not attributable from metadata — AUD-007
- private:ff011075#948 — creator not in metadata (private item) — closed as duplicate after more than 72 h — duplicate of another item; not attributable from metadata — AUD-007
- private:97b772f2#6018 — creator not in metadata (private item) — recurring same-title issue — closed not planned with a duplicate title inside 7 days; not attributable from metadata — AUD-007
- private:97b772f2#5939 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5867 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5857 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5815 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5809 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5808 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5805 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5799 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5724 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5695 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5671 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5650 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5647 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5624 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5604 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5576 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5561 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5557 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5552 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5525 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5523 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5519 — creator not in metadata (private item) — recurring same-title issue, reopened once — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5516 — creator not in metadata (private item) — recurring same-title issue, reopened once — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5511 — creator not in metadata (private item) — recurring same-title issue, reopened once — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5489 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5466 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5455 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5443 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5423 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5422 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5414 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5413 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5395 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5391 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5390 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5387 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5379 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5826 — creator not in metadata (private item) — recurring same-title issue — closed not planned, duplicate title, long cycle — AUD-007
- private:97b772f2#5444 — creator not in metadata (private item) — not given — closed not planned after more than 72 h with `ai:*` labels; whether it was stale or never needed cannot be told from metadata — AUD-007
- private:97b772f2#5704 — creator not in metadata (private item) — not given — closed not planned after more than 72 h; not attributable from metadata — AUD-007
- private:97b772f2#5703 — creator not in metadata (private item) — not given — closed not planned after more than 72 h; not attributable from metadata — AUD-007

## Incorrectly Resolved Items

- https://github.com/shubhodeep1/coding-workflows/pull/10574 — creator shubhodeep1 via ai-implement — expected the `_load_stamp` fix in both hook copies, as the approved plan for #10543 listed both — it merged at 10:04:57 on 2026-12-03 changing only `workflow-templates/.claude/hooks/prepush_affected_tests.py`. Its own acceptance row `test_claude_template_live_parity.py::test_live_copies_match_their_templates` was `unmet`, it merged with `ai:acceptance-unmet`, and `main` push CI failed on the parity test from about 10:04 (heal #10608; #10612 incident text). Unreachable follow-up #10578 was filed the same day — tracking https://github.com/shubhodeep1/coding-workflows/issues/10612
- https://github.com/shubhodeep1/coding-workflows/pull/10575 — creator shubhodeep1 via ai-implement — expected the owner-check change in both hook copies — it merged at 16:37 on 2026-12-03 with only the template changed and `ai:acceptance-unmet`, adding more live-copy drift while `main` was already red on the parity test. Follow-up #10590 carried a `must-fix` finding on the live copy — tracking https://github.com/shubhodeep1/coding-workflows/issues/10612
- https://github.com/shubhodeep1/coding-workflows/issues/10609 — creator shubhodeep1 via workflow-heal:shubhodeep1 — expected the release gate's red `CI / lint` on `stable` (run 47108874199) to be diagnosed and fixed — the planner stopped with "work is already on the planning ref; nothing to implement", although "10 listed test(s) did not all pass on the planning ref". The unblock judge closed it as completed 53 minutes later (`ai:unblock-nothing-to-implement:v1`); the gate is still failing (#10626 open) — prev-report plan "The unblock judge's no-wait 'nothing to implement' close ignores a failed plan verify"
- https://github.com/shubhodeep1/coding-workflows/issues/10580 — creator shubhodeep1 via person (pipeline-processed) — expected the merged `max-parallel` cap to be verified after merge — the check-after-merge reopened it at 15:55:15 on a `ci.yml` run that was red because of the inherited parity failure on `main` (#10608). The re-plan then found nothing to implement with 2 listed tests failing, and the unblock judge closed it as completed anyway; the verdict was never grounded either way — AUD-003; prev-report plan "The unblock judge's no-wait 'nothing to implement' close ignores a failed plan verify"
- https://github.com/shubhodeep1/coding-workflows/issues/10587 — creator shubhodeep1 via person (`budget-watch` CI-budget issue) — expected the slow orchestrate-poll steps to be moved and verified after merge — it was reopened in the same second as #10580 (15:55:16) by the same inherited `main` red. The re-plan found nothing to implement with 1 listed test failing, and the unblock judge closed it as completed — AUD-003; prev-report plan "The unblock judge's no-wait 'nothing to implement' close ignores a failed plan verify"
- https://github.com/shubhodeep1/coding-workflows/issues/10064 — creator shubhodeep1 via person — expected `docs/INVENTORY.md` to be added to the plan grant — the scope guard used the `files_touched:` block quoted from #9669 in the Context section as this issue's grant (`extract_files_touched` takes the first block). The pipeline therefore never wrote its own grant, the commit was refused (`ai:scope-blocked`), the issue sat 10 days, and it was closed and re-issued instead of implemented — AUD-004

## Blocked Items

- private:64eb8aad#826 — blocked since 2026-12-01T11:19:49Z (3 days, new) — stalled_pipeline:ai:engine-claude — an open pipeline PR with a pending rollup and no progress since 2026-12-01; stall recovery skips an issue whose open linked PR exists and never counts or escalates the skip — tracking https://github.com/shubhodeep1/coding-workflows/issues/10641
  - Evidence: latch `stalled_pipeline:ai:engine-claude`; stats show 3 commits, 3 reviews, rollup `PENDING`, `MERGEABLE`. Its parent issue private:64eb8aad#822 has been blocked in `ai:awaiting-approval` since 2026-12-02. #10641 is planned and auto-approved for exactly this skip.
- https://github.com/shubhodeep1/coding-workflows/pull/10487 — blocked since 2026-12-04T04:56:56Z (new) — label:ai:needs-human — review/autofix stopped non-retryably (`review_editor_sandbox_path_excluded` on head `5eef4ae43f63`) because the fix needs a `.claude/` path the editor sandbox does not admit; most likely the template/live-copy drift that reached `main` through #10574/#10575 (inferred, not confirmed from logs) — tracking https://github.com/shubhodeep1/coding-workflows/issues/10612
  - Evidence: heal-intake comment at 2026-12-04T04:07:23Z (run 47263762872) says "No heal issue was opened" and asks a person to push the `.claude/` change. Rollup is `FAILURE` with 13 reviews. The same reason blocks the known PR #10252. Held sync PR #10593 would bring the live copy in line.
- https://github.com/shubhodeep1/coding-workflows/issues/10557 — blocked since 2026-12-02T19:45:32Z (new) — stalled_pipeline:ai:awaiting-approval,ai:workflow-heal — the heal scope excluded `scripts/sandbox_image.sh`, so the plan could not add the pull-error logging it needed and its counterfactual stayed UNVERIFIED; the stale-close that should retire the hold needs every later `ci.yml` run on `main` to be green, and `main` has been red for an unrelated reason (#10608) — AUD-002
  - Evidence: AD-1 chose B ("heal scope cannot be widened"), and the plan deferred the helper logging. The hold comment at 19:35:44Z reads `HEAL_COUNTERFACTUAL: UNVERIFIED`. The scope cause is plan "The heal scope leaves out scripts run by the failed run's own steps" in the previous report. `heal_stale_decision` keeps the issue while any run after the anchor is not `success` (`scripts/workflow_failure_heal.py:11660-11661`).
- private:ff011075#657 — blocked since 2026-12-02T09:08:57Z (new) — stalled_pipeline:ai:operator-step — an operator-step tracker issue is latched as stalled pipeline work, though it is a long-lived tracker by design — prev-report plan "The blocked latch treats long-lived tracker issues as stalled pipeline work"
  - Evidence: the latch is `stalled_pipeline:ai:operator-step`, the same shape as the known private:64eb8aad#744, private:aa1bda27#9 and private:fa127352#41.
- private:97b772f2#5985 — blocked since 2026-12-02T21:08:01Z (new) — stalled_pipeline:ai:operator-step — an operator-step tracker issue is latched as stalled pipeline work — prev-report plan "The blocked latch treats long-lived tracker issues as stalled pipeline work"
  - Evidence: latch `stalled_pipeline:ai:operator-step`; metadata only.
- private:d358a171#18 — blocked since 2026-02-03T20:39:12Z (304 days) — stalled_pr:conflict — PR is `CONFLICTING`, with 0 reviews and 15 commits, in a repository with no window activity — observation
- private:64eb8aad#316 — blocked since 2026-11-29T08:16:06Z (5 days) — stalled_pipeline:ai:security-audit — security-audit tracker latched as stalled — prev-report plan "The blocked latch treats long-lived tracker issues as stalled pipeline work"
- private:64eb8aad#744 — blocked since 2026-11-24T02:39:21Z (10 days) — stalled_pipeline:ai:operator-step — operator-step tracker latched as stalled — prev-report plan "The blocked latch treats long-lived tracker issues as stalled pipeline work"
- private:64eb8aad#820 — blocked since 2026-12-01T05:57:47Z (3 days) — stalled_pr:checks_failing — open PR with failing checks and no further pipeline action — tracking https://github.com/shubhodeep1/coding-workflows/issues/10641
- private:64eb8aad#822 — blocked since 2026-12-02T00:56:22Z (2 days) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude,ai:orchestrator-managed — stall recovery skips the issue forever because an open linked PR exists — tracking https://github.com/shubhodeep1/coding-workflows/issues/10641
- private:64eb8aad#827 — blocked since 2026-12-01T10:28:08Z (3 days) — stalled_pr:checks_failing — open PR with failing checks and no further pipeline action — tracking https://github.com/shubhodeep1/coding-workflows/issues/10641
- private:1e3b8be2#482 — blocked since 2026-11-29T08:08:21Z (5 days) — stalled_pipeline:ai:security-audit — security-audit tracker latched as stalled — prev-report plan "The blocked latch treats long-lived tracker issues as stalled pipeline work"
- private:1e3b8be2#495 — blocked since 2026-10-29T01:57:37Z (36 days) — stalled_pipeline:ai:operator-step — operator-step tracker latched as stalled — prev-report plan "The blocked latch treats long-lived tracker issues as stalled pipeline work"
- https://github.com/shubhodeep1/coding-workflows/issues/3576 — blocked since 2026-11-29T05:37:33Z (5 days) — label:ai:needs-human — the security-audit tracker carries `ai:needs-human`, which latches a long-lived tracker as blocked — prev-report plan "The blocked latch treats long-lived tracker issues as stalled pipeline work"
- https://github.com/shubhodeep1/coding-workflows/issues/3577 — blocked since 2026-11-30T10:13:49Z (4 days) — stalled_pipeline:ai:retro — the weekly retro tracker is latched as stalled pipeline work — prev-report plan "The blocked latch treats long-lived tracker issues as stalled pipeline work"
- https://github.com/shubhodeep1/coding-workflows/pull/10252 — blocked since 2026-12-03T06:17:51Z (1 day) — label:ai:needs-human — final CI fails the `.claude` live-copy parity test, and review/autofix reports `review_editor_sandbox_path_excluded` because the editor cannot write `.claude/**` — tracking https://github.com/shubhodeep1/coding-workflows/issues/10612
- https://github.com/shubhodeep1/coding-workflows/pull/10376 — blocked since 2026-12-01T06:23:41Z (3 days) — label:ai:needs-human — fix-up for #10252 whose red-on-base acceptance (parity test) needs a `.claude/` live-copy edit that no pipeline editor may make — tracking https://github.com/shubhodeep1/coding-workflows/issues/10612
- private:aa1bda27#9 — blocked since 2026-11-22T03:19:35Z (12 days) — stalled_pipeline:ai:operator-step — operator-step tracker latched as stalled — prev-report plan "The blocked latch treats long-lived tracker issues as stalled pipeline work"
- private:aa1bda27#16 — blocked since 2026-11-30T10:18:17Z (4 days) — stalled_pipeline:ai:retro — retro tracker latched as stalled — prev-report plan "The blocked latch treats long-lived tracker issues as stalled pipeline work"
- private:aa1bda27#20 — blocked since 2026-11-29T08:07:06Z (5 days) — stalled_pipeline:ai:security-audit — security-audit tracker latched as stalled — prev-report plan "The blocked latch treats long-lived tracker issues as stalled pipeline work"
- private:aa1bda27#51 — blocked since 2026-11-22T18:54:00Z (12 days) — label:ai:needs-human — waiting on a person; the cause is not visible in metadata — observation
- private:aa1bda27#54 — blocked since 2026-11-22T18:54:01Z (12 days) — stalled_pipeline:ai:operator-step — operator-step tracker latched as stalled — prev-report plan "The blocked latch treats long-lived tracker issues as stalled pipeline work"
- private:ff011075#640 — blocked since 2026-11-29T08:08:05Z (5 days) — stalled_pipeline:ai:security-audit — security-audit tracker latched as stalled — prev-report plan "The blocked latch treats long-lived tracker issues as stalled pipeline work"
- private:ff011075#909 — blocked since 2026-11-21T04:18:57Z (13 days) — stalled_pr:checks_failing — open PR with failing checks and 0 reviews; no pipeline action visible in metadata — observation
- private:fa127352#38 — blocked since 2026-11-30T10:21:06Z (4 days) — stalled_pipeline:ai:retro — retro tracker latched as stalled — prev-report plan "The blocked latch treats long-lived tracker issues as stalled pipeline work"
- private:fa127352#41 — blocked since 2026-11-28T06:36:21Z (6 days) — stalled_pipeline:ai:operator-step — operator-step tracker latched as stalled — prev-report plan "The blocked latch treats long-lived tracker issues as stalled pipeline work"
- private:fa127352#50 — blocked since 2026-11-29T08:13:36Z (5 days) — stalled_pipeline:ai:security-audit — security-audit tracker latched as stalled — prev-report plan "The blocked latch treats long-lived tracker issues as stalled pipeline work"
- private:fa127352#94 — blocked since 2026-11-30T04:46:08Z (4 days) — stalled_pipeline:ai:scheduled-validation-failed — scheduled validation failure issue with no follow-up; cause not visible in metadata — observation
- private:57126e9c#255 — blocked since 2026-11-29T08:11:43Z (5 days) — stalled_pipeline:ai:security-audit — security-audit tracker latched as stalled — prev-report plan "The blocked latch treats long-lived tracker issues as stalled pipeline work"
- private:57126e9c#268 — blocked since 2026-11-25T18:22:35Z (9 days) — stalled_pipeline:ai:operator-step — operator-step tracker latched as stalled — prev-report plan "The blocked latch treats long-lived tracker issues as stalled pipeline work"
- private:97b772f2#4572 — blocked since 2026-11-29T08:11:35Z (5 days) — stalled_pipeline:ai:security-audit — security-audit tracker latched as stalled — prev-report plan "The blocked latch treats long-lived tracker issues as stalled pipeline work"
- private:97b772f2#5822 — blocked since 2026-11-25T12:21:18Z (9 days) — stalled_pipeline:ai:auto-heal-source — auto-heal source issue with no progress; cause not visible in metadata — observation
- private:97b772f2#5823 — blocked since 2026-11-25T12:36:53Z (9 days) — stalled_pipeline:ai:auto-heal-source — auto-heal source issue with no progress; cause not visible in metadata — observation
- private:97b772f2#5824 — blocked since 2026-11-25T15:28:14Z (9 days) — stalled_pipeline:ai:done — stuck after implement (`ai:done`) with no PR progress visible in metadata — observation
- private:97b772f2#5825 — blocked since 2026-11-25T15:49:24Z (9 days) — stalled_pipeline:ai:done — stuck after implement (`ai:done`) with no PR progress visible in metadata — observation
- private:97b772f2#5936 — blocked since 2026-11-30T14:21:22Z (4 days) — stalled_pipeline:ai:auto-heal-source — auto-heal source issue with no progress; cause not visible in metadata — observation
- private:97b772f2#5937 — blocked since 2026-11-30T15:21:57Z (4 days) — stalled_pipeline:ai:awaiting-approval — plan held awaiting approval; whether an open linked PR exists is not in metadata — observation
- private:97b772f2#5990 — blocked since 2026-12-01T16:59:47Z (3 days) — stalled_pr:checks_failing — open PR with failing checks and no further pipeline action — tracking https://github.com/shubhodeep1/coding-workflows/issues/10641

## Fix Plans

### AUD-001: Review loop files unreachable follow-up issues for findings the reviewers classified non-actionable

**Root cause:** The review issue ledger marks a finding `unreachable` with a pending follow-up whenever its file has an `UNREACHABLE_PATH_REASON` (for example `live_safety_hook`). It never looks at the consolidated `CLASSIFICATION:` / `REJECTION_KIND:` of the block. The only exception, added by #10438, is the `CHANGE_SITE: none` note. So a finding that the consolidator itself rated `non-actionable` (`reviewer-wrong` or `out-of-scope`) still opens or extends an `ai:clarification` follow-up issue. The pipeline then plans and implements that issue as normal work.

**Evidence:**
- #10543: `non-actionable` / `reviewer-wrong`, "No change needed beyond ISSUE 001". It was implemented as PR #10574, which turned `main` red.
- #10578: `non-actionable` / `out-of-scope`.
- #10438: second comment at 2026-12-03T12:45 appended a `non-actionable` / `out-of-scope` finding.

**Change:**
- `scripts/review_issue_ledger.sh:2192-2216`: before the `status="unreachable"` branch (line 2207), treat a non-security block whose `CLASSIFICATION:` is `non-actionable` as `accepted-residual`. Use the same path as the no-change-site note (lines 2197-2206): list it in the editor summary and do not write it to `UNREACHABLE_NEW_FILE`.
- Security findings (`unreachable_lens_is_security`) keep today's behaviour.
- Log one new reason on the existing `REVIEW_UNREACHABLE` line in `scripts/review_apply_fixes.sh:1112-1140`, for example a `nonactionable=<n>` count.
- Add a switch with a default, for example `REVIEW_UNREACHABLE_SKIP_NONACTIONABLE=true`, after checking the name is unique.

**Tests:**
- Extend `tests/test_review_issue_ledger.py`: a `live_safety_hook` block with `CLASSIFICATION: non-actionable` produces no row in `review_unreachable_new.tsv`; a `must-fix` block does; a security-lens `non-actionable` block still does.
- Extend `tests/test_review_unreachable_followup.py` for the summary rendering.

**Expected saving:** in this window, 2 to 3 follow-up issues and 1 implement/review cycle (PR #10574: 2 commits, 2 reviews, a merge-base sync). It would also have avoided the red-`main` chain that #10574 started.

**Risk:** a consolidator misclassification hides a real finding. Mitigation: the finding stays in the PR's editor summary comment, and security findings are exempt.

**Existing tracking:** none for the classification filter. #10629 covers closing follow-up issues after their PR merges, and #10612 covers holding template-only `.claude` PRs; both are related but distinct.

### AUD-002: The stale-close for counterfactual-held heal issues needs whole-workflow green runs, so an unrelated red keeps the hold forever

**Root cause:** `heal_stale_decision` grades the newest runs of the heal issue's workflow on its branch. It keeps the issue (`run_not_green`) when any run after the anchor did not conclude `success`. It does not ask whether the step or job named in the heal issue failed again. When the same workflow is red for a different cause, as `main` CI was from the parity drift (#10608) or the `stable` release gate failing later (#10626), the held issue can never close, and nothing else retires an UNVERIFIED hold.

**Evidence:**
- #10557: held since 2026-12-02T19:35 with `ai:awaiting-approval`; failing job `tests-sandbox-python (clarify)`; `main` red on the parity test afterwards.
- #10555: held for 2 days after #10556 fixed its Phase 1 failure, because later gate runs failed at later stages. The owner closed it by hand.

**Change:**
- `scripts/workflow_failure_heal.py:11612-11663`: when a post-anchor run is not green, count it as "not a recurrence" if one of these holds:
  - (a) it has no trusted occurrence comment on this issue; the anchor logic at lines 11590-11601 already moves on recurrences, and the intake fingerprints failures;
  - (b) its failure is filed under a different open heal fingerprint, from the poller's existing heal-issue listing, so no new API call is needed.
- Close only after `green_runs` such non-recurring runs, with a distinct reason such as `close` / `no_recurrence_other_failure`.
- Keep `HEAL_STALE_DEFAULT_MIN_AGE_HOURS` (line 11366).
- Gate it behind a new defaulted variable, for example `HEAL_STALE_COUNT_UNRELATED_RED=true`, after checking the name is unique.
- The hold comment in `.github/workflows/plan.yml:3658-3720` is unchanged.

**Tests:** in `tests/test_workflow_failure_heal.py`:
- held issue, 5 red runs after the anchor with no occurrence comment and another heal fingerprint open → `close`;
- the same with an occurrence comment after the anchor → `keep`;
- flag off → today's `run_not_green`.

**Expected saving:** 2 heal issues held 1 to 2 days in this window, plus the manual triage the owner did on 2026-12-04.

**Risk:** closing a heal issue whose failure is masked by an earlier-failing job in the same run. Mitigation: require that the run reached the originally failing step, and fail open (keep) when this cannot be read.

**Existing tracking:** the scope half of #10557 is plan "The heal scope leaves out scripts run by the failed run's own steps" in the previous report. No tracking exists for the stale-close gap.

### AUD-003: Check-after-merge reopens an issue on a failure that was already on the base before the merge

**Root cause:** `check_one` picks the first completed run of the marker's workflow that contains the merge commit. When the marker names no job, or the named job is the aggregate, `decide` maps any failing run conclusion to `recurred`. It then reopens the issue in `ai:planning`. Nothing compares the failure with the state of `main` just before the merge, so an inherited red reopens every issue merged during it.

**Evidence:**
- #10580 and #10587 were both reopened within the same second (15:55:15 and 15:55:16 on 2026-12-03) while `main` CI was red on the parity test (#10608). Each was then closed as "nothing to implement" with its verify still failing.

**Change:**
- `scripts/persist_postmerge_verify.py:700-718`: before returning `recurred`, read the jobs of the newest completed run of the same workflow on the pre-merge commit. Bound this to one extra call, and only on the `recurred` path.
- If the failing job (from `job_verdict`, lines 314-330, or the first failed job when no job is named) also failed there, return a new `inherited` outcome. It removes `ai:verify-pending`, posts the existing unverified-style comment naming the inherited job, and does not count towards `PERSIST_MAX_APPROACHES`.
- `decide` (lines 333-347) and `log` reasons gain `inherited`.
- Add a defaulted switch, for example `POSTMERGE_VERIFY_INHERITED_CHECK=true`.

**Tests:** in `tests/test_persist_postmerge_verify.py`:
- failing job also failed on the parent → `inherited`, no reopen;
- passed on the parent → `recurred` as today;
- parent unreadable → `recurred` (fail closed, keeping today's behaviour).

**Expected saving:** 2 wrong reopens, 2 plan runs and 2 unblock-judge runs in this window. These recur on every red-`main` episode.

**Risk:** a real regression in a job that is already red is masked. That is accepted: the red job is already owned by the `main` heal issue.

**Existing tracking:** none. The follow-on close is plan "The unblock judge's no-wait 'nothing to implement' close ignores a failed plan verify" in the previous report.

### AUD-004: The `files_touched` parser takes a quoted example block as the issue's grant

**Root cause:** `extract_files_touched` returns the first line equal to `files_touched:` anywhere in the issue body. It does not skip fenced code blocks or quoted context, and it does not prefer the block after the `<!-- ai:pipeline-plan-grant:v1 -->` marker. An issue that quotes another issue's grant as an example gets that grant. The pipeline also skips writing its own plan grant because a block is "present". The twin copy in `scripts/review_reject_verify.sh` has the same behaviour.

**Evidence:**
- #10064: the unblock judge's `reissue` reason names `scripts/files_touched_scope_guard.py` lines 229-270 and the quoted #9669 block.
- The issue sat `ai:scope-blocked` for 10 days and was closed and re-issued.

**Change:**
- `scripts/files_touched_scope_guard.py:229-270`: track fenced-code state (lines starting with three or more backticks or tildes) and skip candidates inside a fence.
- When an `ai:pipeline-plan-grant:v1` marker is present, parse the first block after it.
- Mirror the same change in `scripts/review_reject_verify.sh:152` (`extract_files_touched`), which is documented as a verbatim port, so the implement-time and review-time guards still agree.

**Tests:** in `tests/test_files_touched_scope_guard.py`:
- a body with a fenced example block followed by a real grant uses the real grant;
- a body with only a fenced example returns `None`, so the pipeline writes its own grant;
- the grant after the plan-grant marker wins;
- a parity test that both copies return the same result.

**Expected saving:** 1 issue stalled 10 days, plus an unblock-judge round and a re-issue.

**Risk:** an issue whose only grant is deliberately inside a fence loses it. No pipeline writer fences its grant (see the #10438 and #10543 bodies), so the risk is low.

**Existing tracking:** none (the re-issue of #10064 works around it in the issue body only).

### AUD-005: Tier-1 `duplicate_title` fires on recurring generated chore PRs

**Root cause:** `waste_signals` compares normalized titles within 7 days for every item. Generated chore PRs (`auto/validation-selftest-status-*` and the others matched by `GENERATED_CHORE_REF_RE`, line 107) reuse one fixed title by design. Today `clean_category` (lines 760-763) is the only place that recognizes them.

**Evidence:** #10581 (`chore: update validation self-test status`, head `auto/validation-selftest-status-47020291403-1`, merged and green).

**Change:** `scripts/issue_pr_audit.py:713-726`: skip the `duplicate_title` comparison when the item's head ref matches `GENERATED_CHORE_REF_RE`.

**Tests:** in `tests/test_issue_pr_audit.py`, two same-title PRs on `auto/validation-selftest-status-*` refs raise no `duplicate_title`, and two same-title human PRs still do.

**Expected saving:** about 1 false-flagged item per day, and its deep-review slot.

**Risk:** a stuck generator opening many PRs is no longer flagged by title. Other signals (`closed_unmerged_pr`, `many_review_rounds`) still apply.

**Existing tracking:** none.

### AUD-006: Tier-1 rules miss follow-up issues filed from non-actionable review findings

**Root cause:** A follow-up issue filed by the review loop for a `non-actionable` finding is closed by its merged PR. So it trips no `noop`, `not_planned` or `fast_close` signal, and the waste lands silently in `human_issue_clean`.

**Evidence:** #10543 (clean sample): `CLASSIFICATION: non-actionable`, `REJECTION_KIND: reviewer-wrong`, implemented as PR #10574.

**Change:** `scripts/issue_pr_audit.py:696-757`: add a signal, for example `nonactionable_followup`. It fires when an issue body contains `<!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr=` and every `CLASSIFICATION:` line in it is `non-actionable`. Read only the in-memory body; no new API call. Register the signal wherever the signal list is documented or tested.

**Tests:** in `tests/test_issue_pr_audit.py`:
- a follow-up body with only `non-actionable` blocks is flagged;
- one with a `must-fix` block is not;
- a non-follow-up body is not.

**Expected saving:** makes AUD-001's regressions visible in the daily audit (1 missed item this window).

**Risk:** false flags when a follow-up mixes classifications. The "every block" rule avoids this.

**Existing tracking:** none.

### AUD-007: Redacted private items carry no creating automation, so tier-1 waste in private repositories cannot be attributed

**Root cause:** `_render_entry` prints only kind and state for a redacted entry. It drops the `creating automation` value, the created/closed times and the pipeline labels. None of these name the repository, but without them the auditor cannot tell which automation created a batch of duplicate or not-planned issues.

**Evidence:**
- 8 `issue_duplicate` closures in private:ff011075 (#922 to #962).
- 42 `issue_not_planned` closures in private:97b772f2, 39 of them with `duplicate_title`, e.g. #5379 to #6018.

**Change:** `scripts/issue_pr_audit.py:1337-1339`: for redacted entries, also print:
- the creating-automation kind, without any login suffix after `:`, from `creating_automation` (lines 610-613);
- `created`, `closed` and `merged` timestamps;
- only labels from a fixed `ai:*` allowlist.

Keep titles, bodies, comments, head refs and authors out. Gate it behind a defaulted variable, for example `ISSUE_PR_AUDIT_PRIVATE_AUTOMATION_METADATA=true`.

**Tests:** in `tests/test_issue_pr_audit.py`:
- a redacted entry renders the automation kind and allowlisted `ai:*` labels;
- it never renders the title, body, head ref, a non-`ai:` label or a login.

**Expected saving:** lets the next audit attribute about 50 private closures a day to a cause in this repository, instead of filing them as unattributable.

**Risk:** leaking private metadata into a public report. The allowlist plus the existing `should_redact` gate (lines 232-234) bound this; review the allowlist under §6.

**Existing tracking:** none.

## Observations

- **Revoked ChatGPT reviewer account.** The ChatGPT pool account `TEAM1` had its refresh token revoked. The `chatgpt-pool-refresh.yml` runs in the separate `claude-workers` repository reported `auth_failed`, and PR #10526 rightly reverted the reviewer go-live. Re-enabling needs a fresh sign-in on the account, which is outside this repository's automation. The PR body notes that the reviewer classifier logs only reason codes, so the `run_failed` phase from 22:43 on 2026-12-01 is unexplained.
- **Partial follow-up visibility for #10487.** The non-retryable `review_editor_sandbox_path_excluded` comment on PR #10487 names no path, so this audit could not confirm which `.claude/` file the fix needs. Confirming it requires the review run log (heal intake run 47263762872).
- **Old conflicting PR.** private:d358a171#18 has been `CONFLICTING` with 0 reviews for 304 days in a repository with no window activity. It is likely abandoned. Closing it is a repository-owner decision.
- **Private blocked items with no visible cause.** private:97b772f2#5822, #5823, #5936 (`ai:auto-heal-source`), #5824, #5825 (`ai:done`), #5937, private:fa127352#94 and private:aa1bda27#51 cannot be diagnosed from metadata. AUD-007 would make their automation visible.

## Clean Items

Counts from the audit data:
- ai_implement_pr_clean: 29
- dependabot_bot_pr_clean: 1
- generated_chore_clean: 3
- human_issue_clean: 24
- human_pr_clean: 11
- orchestrator_issue_clean: 4
- workflow_heal_shubhodeep1_issue_clean: 1

Sample verdicts:
- https://github.com/shubhodeep1/coding-workflows/issues/10543 — **missed problem**: follow-up filed and implemented from a non-actionable finding (reported under Unnecessary; AUD-001, tier-1 gap AUD-006).
- https://github.com/shubhodeep1/coding-workflows/pull/10498 — fine: merged green after 2 merge-base syncs.
- https://github.com/shubhodeep1/coding-workflows/pull/10592 — fine: merged; it closed #10585.
- https://github.com/shubhodeep1/coding-workflows/pull/10507 — fine: merged green after 1 merge-base sync.
- https://github.com/shubhodeep1/coding-workflows/issues/10612 — fine but worth watching: the plan was approved, and implementation stalled and was re-triggered twice (01:01 and 03:07 on 2026-12-04). It also carries `ai:awaiting-approval` and `ai:done` together. Not blocked yet.
- https://github.com/shubhodeep1/coding-workflows/pull/10632 — fine: human fix, merged green, activation LIVE.
- https://github.com/shubhodeep1/coding-workflows/issues/10641 — fine: clarified, planned and auto-approved within the window.
- private:97b772f2#6024 — fine: closed with rollup `SUCCESS`.
- private:97b772f2#6032 — fine for now: open with rollup `FAILURE` and 2 commits; not blocked yet.
- private:97b772f2#6031 — fine: closed with rollup `SUCCESS`.

Reviewed — no issue:
- https://github.com/shubhodeep1/coding-workflows/issues/10584 — `noop` false alarm: orchestrator sub-issue closed by the merged-PR sweep (`ai:merged`). Prev-report plan "Tier-1 `noop` fires on issues the merged-PR sweep closed and on validated tracking issues".
- https://github.com/shubhodeep1/coding-workflows/issues/10515 — `noop` false alarm: `ai:merged` orchestrator phase issue, same prev-report plan.
- https://github.com/shubhodeep1/coding-workflows/issues/10585 — `noop` false alarm: closed at 17:18 after PR #10592 merged at 17:16. Same prev-report plan.
- https://github.com/shubhodeep1/coding-workflows/issues/10558 — `noop` false alarm: `ai:validated` tracking issue. Same prev-report plan.
- https://github.com/shubhodeep1/coding-workflows/pull/10581 — `duplicate_title` false alarm: recurring nightly self-test status chore, merged green (AUD-005).
- https://github.com/shubhodeep1/coding-workflows/issues/10597 — E2E orchestrate smoke fixture, cleaned up by the release gate. Prev-report plan "Tier-1 rules flag the release gate's E2E smoke fixtures".
- https://github.com/shubhodeep1/coding-workflows/issues/10598 — E2E smoke child fixture, same prev-report plan.
- https://github.com/shubhodeep1/coding-workflows/issues/10599 — E2E smoke child fixture, same prev-report plan.
- https://github.com/shubhodeep1/coding-workflows/issues/10596 — E2E alt-model smoke fixture (run 47108874199), same prev-report plan.
- https://github.com/shubhodeep1/coding-workflows/issues/10606 — E2E review-blocked simulation fixture, same prev-report plan.
- https://github.com/shubhodeep1/coding-workflows/issues/10618 — E2E orchestrate smoke tracking fixture, same prev-report plan.
- https://github.com/shubhodeep1/coding-workflows/issues/10619 — E2E smoke child fixture, same prev-report plan.
- https://github.com/shubhodeep1/coding-workflows/issues/10620 — E2E smoke child fixture, same prev-report plan.
- https://github.com/shubhodeep1/coding-workflows/issues/10624 — E2E review-blocked simulation fixture, same prev-report plan.
- https://github.com/shubhodeep1/coding-workflows/pull/10441 — `many_review_rounds` / `label_churn`: needed root-cause fix (no-change-site notes, now at `scripts/review_issue_ledger.sh:2192-2206`), merged green. The churn came from 6 security-pass cycles on a PR open for 2.5 days.
- https://github.com/shubhodeep1/coding-workflows/issues/10438 — `duplicate_title`: a follow-up for a PR-body nit, which AD-1 turned into the pipeline fix that #10441 shipped. Resolved correctly.
- https://github.com/shubhodeep1/coding-workflows/pull/10577 — `many_review_rounds` (7 reviews): merged green; no follow-up fix or revert.
- https://github.com/shubhodeep1/coding-workflows/pull/10521 — `many_review_rounds` (10 reviews, security-pass cycle 5): merged; no follow-up fix or revert.
- https://github.com/shubhodeep1/coding-workflows/pull/10526 — `revert_pr`: the owner-approved revert of the ChatGPT reviewer go-live after the account's token was revoked. Correct action (see Observations).
- private:97b772f2#5953 — `noop` / `long_cycle`: closed as completed; metadata only, and no evidence of a wrong close.

## Metrics Appendix

- API calls: rest=121 graphql=12 failed=0
- Items in window: 176; flagged: 103; deep-reviewed: 80; blocked: 38
- Left out at the model input size cap: new blocked 0; flagged 0; clean sample 0; known blocked 0
- Open earlier audit report PRs (window re-read): 0
- engine rc: 0
- model attempt: 1
- model cost: unavailable
- model seconds: 455
- model tokens: unavailable
