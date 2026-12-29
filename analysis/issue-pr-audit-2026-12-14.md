<!-- issue-pr-audit: window_start=2026-12-13T06:15:32Z window_end=2026-12-14T06:18:39Z run=49223839352 repos=105 -->
## Executive Summary
- The window covers 105 audited repositories. 140 items were in window: 52 in shubhodeep1/coding-workflows and 88 in private repositories. 45 were flagged and all 45 were deep-reviewed. 26 items are newly blocked: 17 in coding-workflows and 9 private. Verdicts: 3 unnecessary, 4 incorrectly resolved, 26 new blocked, and 37 flagged items judged fine.
- **Main new cause (AUD-001): a stale combined tree merged and turned main red.** PR #11158 merged on 2026-12-13 with final CI from 2026-12-11, run before #11196 landed. It still carried `ai:merge-lease-wait` and `ai:final-ci-merge-pending`, so it merged outside the lease and resume path. Main broke on a leg-4 step collision, which reopened #11156 and spawned heal #11234. PRs #11013 and #10998 also merged in this window with the lease-wait label still on. Nothing withdraws an armed GitHub auto-merge when a PR is parked in the lease queue.
- **Second new cause (AUD-002): two automations claim the same red-main run.** The post-merge check and the red-main heal intake do not coordinate. Heal #11234 duplicated the post-merge re-plan of #11156. #10806 was reopened by the post-merge check during a window when main was red for other reasons (the midnight test race fixed in #11260, and the leg-4 collision). It closed again an hour later.
- **Most blocked items are the known lease-starvation problem.** 15 of the 17 new coding-workflows blocked items are green PRs, or issues whose PRs are green, that never got final CI or a lease grant. This is covered by the previous report's AUD-001, the 2026-12-12 lease fixes merged in PR #11220 at 2026-12-13T23:36, and open issue #11263 (holder revoked as idle right after its final CI succeeds). Heal implement runs that give up with empty output are tracked by #11177 (PR #11178) and #11138.
- **Tier-1 rule gaps (AUD-003).** Title-hash-only state peers bypass the AUD-007 heal and forward-merge exemptions, so #11234, #11253 and #11257 were flagged as duplicate titles. No signal catches a PR merged while parked, or merged with a failing pre-push gate. Permanent `ai:retro` trackers are latched as blocked.

## Coverage
Format: repository: items in window / flagged / deep-reviewed / blocked / read failures. Every repository reported status ok, cursor 2026-12-13T06:15:32Z, not clamped, and no truncated listing.
- shubhodeep1/coding-workflows: 52 / 15 / 15 / 52 / 0
- private:ededf892: 0 / 0 / 0 / 0 / 0
- private:93b4e916: 0 / 0 / 0 / 0 / 0
- private:d3b0a60b: 0 / 0 / 0 / 0 / 0
- private:d358a171: 0 / 0 / 0 / 1 / 0
- FunTokenHubs/axelar-configs: 0 / 0 / 0 / 0 / 0
- private:f6d1069f: 0 / 0 / 0 / 0 / 0
- private:5668f5e5: 0 / 0 / 0 / 0 / 0
- private:7f209803: 0 / 0 / 0 / 0 / 0
- private:65c42009: 0 / 0 / 0 / 0 / 0
- FunTokenHubs/ccxt: 0 / 0 / 0 / 0 / 0
- private:b55b4966: 0 / 0 / 0 / 0 / 0
- private:24ea2ca7: 0 / 0 / 0 / 0 / 0
- private:3d02ce78: 0 / 0 / 0 / 0 / 0
- private:f3124e14: 0 / 0 / 0 / 0 / 0
- FunTokenHubs/freqtrade: 0 / 0 / 0 / 0 / 0
- private:78e941a7: 0 / 0 / 0 / 0 / 0
- private:6a6d1fa5: 0 / 0 / 0 / 0 / 0
- private:ab5e2d8f: 0 / 0 / 0 / 0 / 0
- private:1674e8f9: 0 / 0 / 0 / 0 / 0
- private:bf594f45: 0 / 0 / 0 / 0 / 0
- private:62a8b826: 0 / 0 / 0 / 0 / 0
- private:1a12ff5e: 0 / 0 / 0 / 0 / 0
- private:6ce5e85a: 0 / 0 / 0 / 0 / 0
- private:0e317736: 0 / 0 / 0 / 0 / 0
- private:f2f1edbb: 0 / 0 / 0 / 0 / 0
- private:29da452c: 0 / 0 / 0 / 0 / 0
- private:2808a7f0: 0 / 0 / 0 / 0 / 0
- private:45ad16fa: 0 / 0 / 0 / 0 / 0
- private:1f9ae246: 0 / 0 / 0 / 0 / 0
- private:8c9a6b34: 0 / 0 / 0 / 0 / 0
- private:1faefb40: 0 / 0 / 0 / 0 / 0
- private:78f38329: 0 / 0 / 0 / 0 / 0
- private:27fae29a: 0 / 0 / 0 / 0 / 0
- private:47833e27: 0 / 0 / 0 / 0 / 0
- private:c32401c9: 0 / 0 / 0 / 0 / 0
- private:aee34434: 0 / 0 / 0 / 0 / 0
- private:3362a64b: 0 / 0 / 0 / 0 / 0
- private:b23baa89: 0 / 0 / 0 / 0 / 0
- private:97dbf470: 0 / 0 / 0 / 0 / 0
- private:6fbdfab7: 0 / 0 / 0 / 0 / 0
- private:725135b2: 0 / 0 / 0 / 0 / 0
- private:b4bdd94d: 0 / 0 / 0 / 0 / 0
- private:d50a6050: 0 / 0 / 0 / 0 / 0
- private:a17ae4e2: 0 / 0 / 0 / 0 / 0
- private:a8566cab: 0 / 0 / 0 / 0 / 0
- private:0d70e9a9: 0 / 0 / 0 / 0 / 0
- private:628047a6: 0 / 0 / 0 / 0 / 0
- private:5d57490c: 0 / 0 / 0 / 0 / 0
- private:0c7d4751: 0 / 0 / 0 / 0 / 0
- private:67503001: 0 / 0 / 0 / 0 / 0
- private:dbbb3b32: 0 / 0 / 0 / 0 / 0
- private:abaaa7dd: 0 / 0 / 0 / 0 / 0
- private:558c2d16: 0 / 0 / 0 / 0 / 0
- private:91fa4591: 0 / 0 / 0 / 0 / 0
- private:04117890: 0 / 0 / 0 / 0 / 0
- private:150f9389: 0 / 0 / 0 / 0 / 0
- private:a64c9611: 0 / 0 / 0 / 0 / 0
- private:0a47de6a: 0 / 0 / 0 / 0 / 0
- private:8fa0f406: 0 / 0 / 0 / 0 / 0
- private:18397c32: 0 / 0 / 0 / 0 / 0
- private:8654e44a: 0 / 0 / 0 / 0 / 0
- private:68c58cd6: 0 / 0 / 0 / 0 / 0
- private:0a9486bc: 0 / 0 / 0 / 0 / 0
- private:ce2df271: 0 / 0 / 0 / 0 / 0
- private:90683527: 0 / 0 / 0 / 0 / 0
- private:5219426b: 0 / 0 / 0 / 0 / 0
- private:54b71b64: 0 / 0 / 0 / 0 / 0
- private:09c50986: 0 / 0 / 0 / 0 / 0
- private:e2a3f892: 0 / 0 / 0 / 0 / 0
- private:6fcb8d06: 0 / 0 / 0 / 0 / 0
- private:0ffdd245: 0 / 0 / 0 / 0 / 0
- private:73c1da30: 0 / 0 / 0 / 0 / 0
- private:8283cd1e: 0 / 0 / 0 / 0 / 0
- private:a0a74a70: 0 / 0 / 0 / 0 / 0
- private:a7d344a1: 0 / 0 / 0 / 0 / 0
- private:817e133b: 0 / 0 / 0 / 0 / 0
- private:d111d998: 0 / 0 / 0 / 0 / 0
- private:6dba2a5c: 0 / 0 / 0 / 0 / 0
- private:787c63c6: 0 / 0 / 0 / 0 / 0
- private:c4450c33: 0 / 0 / 0 / 0 / 0
- private:83678c25: 0 / 0 / 0 / 0 / 0
- private:641fdf7f: 0 / 0 / 0 / 0 / 0
- private:d485ce79: 0 / 0 / 0 / 0 / 0
- private:4149a181: 0 / 0 / 0 / 0 / 0
- private:ce75fa04: 0 / 0 / 0 / 0 / 0
- private:c1e3d9f5: 0 / 0 / 0 / 0 / 0
- private:119e5578: 0 / 0 / 0 / 0 / 0
- private:4acdd7c6: 0 / 0 / 0 / 0 / 0
- private:49947757: 0 / 0 / 0 / 0 / 0
- private:1dfdb202: 0 / 0 / 0 / 0 / 0
- private:4978fd1c: 0 / 0 / 0 / 0 / 0
- private:64eb8aad: 3 / 1 / 1 / 7 / 0
- private:1e3b8be2: 1 / 0 / 0 / 1 / 0
- private:eebf006f: 0 / 0 / 0 / 0 / 0
- private:aa1bda27: 2 / 1 / 1 / 2 / 0
- private:ff011075: 8 / 2 / 2 / 0 / 0
- private:56b362ee: 3 / 1 / 1 / 0 / 0
- private:0219c49d: 0 / 0 / 0 / 0 / 0
- shubhodeep1/mailhub-site: 0 / 0 / 0 / 0 / 0
- private:fa127352: 1 / 0 / 0 / 3 / 0
- private:57126e9c: 1 / 0 / 0 / 1 / 0
- private:d2870d93: 0 / 0 / 0 / 0 / 0
- private:97b772f2: 83 / 25 / 25 / 36 / 0
- private:f9436282: 0 / 0 / 0 / 0 / 0
- Discovery: 130 repositories discovered, 105 audited, 25 skipped as archived, 0 excluded. 0 were cut by the repository cap (`truncated_by_repo_cap=0`), and there was no failed-listing fallback. No coverage gap from discovery.
- Gaps: no cursor clamps, truncated listings or read failures in this window. No earlier audit report PR is open, so no earlier window was re-read. The earlier report PRs #10921 (2026-12-08 report) and #10998 (2026-12-09 report) merged inside this window.
- Private items are audited from metadata only. Their verdicts below rest on tier-1 signals and states, not on content.

## Unnecessary Items
- https://github.com/shubhodeep1/coding-workflows/issues/11234 — creator shubhodeep1 via workflow-heal:shubhodeep1 — filed at 15:20 on 2026-12-13 for red-main CI run 49118218994 (the leg-4 collision left by PR #11158) — the post-merge check reopened #11156 at 15:27 to re-plan the same failure, and that repair is PR #11236; #11234 then burned 3 implement runs (49128517986, 49138493720, 49146650559) and 4 stall-judge rounds before it closed as a duplicate — AUD-002
- private:97b772f2#6598 — creator not in metadata (private) via not in metadata — not in metadata — closed as a duplicate (tier-1 signals issue_duplicate and duplicate_title) — observation (metadata only)
- private:97b772f2#6563 — creator not in metadata (private) via not in metadata — not in metadata — closed not planned with a duplicate_title peer, which fits a duplicate filing — observation (metadata only)

## Incorrectly Resolved Items
- https://github.com/shubhodeep1/coding-workflows/pull/11158 — creator shubhodeep1 via ai-implement — move the validation self-test step off the over-budget `tests-system-python` leg without breaking the leg contracts — it merged at 2026-12-13T13:55:38 on final CI run 48902227513 from 2026-12-11, which ran on a head from before #11196 (merged 2026-12-12) pinned another step to leg 4; it still had `ai:final-ci-merge-pending` and `ai:merge-lease-wait`, so the lease and resume path did not merge it; post-merge run 49118218994 went red on 3 tests in `tests/test_ci_poll_test_sharding.py`, #11156 reopened, a repair PR (#11236) followed and a duplicate heal (#11234) was filed — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11156 — creator shubhodeep1 via person (CI budget watch) — close once a tested leg move is on main — it closed on PR #11158, whose merged tree broke main; the post-merge check reopened it at 2026-12-13T15:27 and re-planned it, and the repair PR (#11236) is now waiting in the lease queue — AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/10806 — creator shubhodeep1 via person — stay closed after PR #10809 merged (2026-12-13T23:07), unless that PR broke its post-merge workflow — the post-merge check reopened it at 2026-12-14T00:56 while main was red for unrelated reasons (heal #11253: midnight date race in `tests/test_web_egress_allowlist_review.py`, run 49176683614; the leg-4 collision from #11158 was also still unfixed); the re-plan ended with `ai:closed` at 02:02, so the reopen bought only an extra plan cycle — AUD-002
- private:64eb8aad#916 — creator not in metadata (private) via not in metadata — close completed only once delivered — the tier-1 signal failure_label_at_close shows a failure label at close, but there is no further detail (metadata only) — observation

## Blocked Items
- https://github.com/shubhodeep1/coding-workflows/pull/10511 — blocked since 2026-12-08 (6 d) — stalled_pr:checks_failing — integration PR for project #10453 has been red since 2026-12-08 while its tracker waits on a person, and no automation re-validates it — tracking https://github.com/shubhodeep1/coding-workflows/issues/10453
  - rollup FAILURE, mergeable UNKNOWN, 79 files and about 8.5k lines added; tracker #10453 has carried `ai:needs-human` since 2026-12-09.
- https://github.com/shubhodeep1/coding-workflows/pull/11004 — blocked since 2026-12-12 (2 d) — stalled_pipeline:ai:engine-claude,ai:merge-lease-wait — green lease waiter with no final-CI run on its head, never granted the lease — previous report AUD-001 (final-CI E2BIG)
  - Issue #11001 judge rounds 13-15: final_ci none, attempt_merge ended in lease wait, escalated.
- https://github.com/shubhodeep1/coding-workflows/pull/11005 — blocked since 2026-12-12 (2 d) — stalled_pipeline:ai:acceptance-unmet,ai:engine-claude,ai:merge-lease-wait — final CI 48631856293 passed but the lease was never granted, and the stale acceptance label adds noise — previous report AUD-001 and AUD-002; https://github.com/shubhodeep1/coding-workflows/issues/11263
  - Issue #11000 judges: green since 2026-12-10, about 16 h past MERGE_LEASE_MAX_HOLD_MINUTES; they suspect a hard skip entry (`expired_unparked`).
- https://github.com/shubhodeep1/coding-workflows/pull/11009 — blocked since 2026-12-12 (2 d) — stalled_pipeline:ai:acceptance-unmet,ai:engine-claude,ai:merge-lease-wait — no final CI ever dispatched on head 9414ea76, and attempt_merge was refused for a counted non-lease reason — previous report AUD-001
  - Issue #11006 judges 5-7: recovery_count rose with each merge attempt; the review retrigger started no run.
- https://github.com/shubhodeep1/coding-workflows/issues/11043 — blocked since 2026-12-12 (2 d) — label:ai:needs-human — linked PR #11107 is green but has had no final CI and no lease grant for more than a day — previous report AUD-001
  - Judge attempts 3-6 (2026-12-12): retrigger_review and attempt_merge both changed nothing; escalated at 21:51.
- https://github.com/shubhodeep1/coding-workflows/pull/11091 — blocked since 2026-12-12 (2 d) — stalled_pipeline:ai:acceptance-unmet,ai:merge-lease-wait — this PR implements the lease/final-CI deadlock kick and is itself stuck in that deadlock (no final CI on 61f0ded6) — previous report AUD-001
  - Issue #11087 judges 3-6 escalated; the security pass is clean on head c113023b.
- https://github.com/shubhodeep1/coding-workflows/issues/11106 — blocked since 2026-12-14 (0 d) — label:ai:needs-human — PR #11113 passed final CI (49023485373) but the lease grant never came; grant-side starvation — 2026-12-12 AUD-001 lease fixes (PR #11220, merged 2026-12-13T23:36); https://github.com/shubhodeep1/coding-workflows/issues/11263
  - attempt_merge was chosen 8 times, each ending as attempt_merge_skipped_merge_lease_wait; escalated at attempt 12.
- https://github.com/shubhodeep1/coding-workflows/issues/11120 — blocked since 2026-12-13 (1 d) — label:ai:needs-human — PR #11122 has been green since 2026-12-11T17:32 (final CI 48837308023) and was never granted the lease — PR #11220; https://github.com/shubhodeep1/coding-workflows/issues/11263
  - Judges 7-10: about 42 h of waiting, more than three times the 720-minute maximum hold.
- https://github.com/shubhodeep1/coding-workflows/pull/11122 — blocked since 2026-12-12 (2 d) — stalled_pipeline:ai:acceptance-unmet,ai:merge-lease-wait — same green-but-never-granted waiter as #11120 — PR #11220; https://github.com/shubhodeep1/coding-workflows/issues/11263
  - rollup SUCCESS; pre-push gate pass with 0 unverified.
- https://github.com/shubhodeep1/coding-workflows/issues/11134 — blocked since 2026-12-13 (1 d) — label:ai:needs-human — PR #11140 has no final CI on 73fb57d3, and the retriggered reviews started no run because the sweep skips lease waiters — previous report AUD-001; https://github.com/shubhodeep1/coding-workflows/issues/11087
  - Judges 3-5: two retriggers with no new run; escalated at 07:23.
- https://github.com/shubhodeep1/coding-workflows/issues/11135 — blocked since 2026-12-13 (1 d) — label:ai:needs-human — PR #11139 has no final CI on bec4be35, and two attempt_merge tries were refused for counted reasons — previous report AUD-001
  - Judges 4-7; the refusal reason is not in the diagnostics.
- https://github.com/shubhodeep1/coding-workflows/issues/11138 — blocked since 2026-12-13 (1 d) — label:ai:needs-human — PR #11142 has no final CI on b1a209a2 and was never given the lease — previous report AUD-001
  - #11142 is the fix the heal runs (#11234, #11253) need for empty-output bails, so this block also holds back heal repair.
- https://github.com/shubhodeep1/coding-workflows/pull/11140 — blocked since 2026-12-13 (1 d) — stalled_pipeline:ai:acceptance-unmet,ai:engine-claude,ai:merge-lease-wait — same waiter as #11134 — previous report AUD-001
  - rollup PENDING; 6 review rounds, all passing.
- https://github.com/shubhodeep1/coding-workflows/issues/11167 — blocked since 2026-12-13 (1 d) — label:ai:needs-human — PR #11175 has no final CI; the judge suspects a hard skip entry that parks the head until it changes — 2026-12-12 AUD-001 green un-park (PR #11220)
  - Judge 6: the lease-wait label is re-applied on every poll, so the label-age hold never lapses.
- https://github.com/shubhodeep1/coding-workflows/issues/11177 — blocked since 2026-12-13 (1 d) — label:ai:needs-human — fix PR #11178 has no final CI on 1e208a6 and is stuck in the lease queue — previous report AUD-001
  - #11178 fixes heal-route "Prompt is too long", the cause of the empty-output heal implement failures (#11234, #11253).
- https://github.com/shubhodeep1/coding-workflows/issues/11183 — blocked since 2026-12-13 (1 d) — label:ai:needs-human — PR #11189 has no final CI, and duplicate candidate PR #11185 may confuse dedupe — previous report AUD-001
  - Judges 3-6: attempt_merge counted a refusal; retriggers produced no run.
- https://github.com/shubhodeep1/coding-workflows/issues/11186 — blocked since 2026-12-13 (1 d) — label:ai:needs-human — PR #11192 has final CI 48951993730 green with `ai:final-ci-merge-pending` and has waited about 34 h without a grant — PR #11220; https://github.com/shubhodeep1/coding-workflows/issues/11263
  - Judges 3-6.
- private:aa1bda27#16 — blocked since 2026-12-07 (7 d) — stalled_pipeline:ai:retro — a long-lived retro tracker latched as stalled; false positive of the blocked latch — AUD-003
- private:97b772f2#6065 — blocked since 2026-12-06 (8 d) — stalled_pipeline:ai:auto-heal-source — a consumer auto-heal source item waiting on its heal; cause not in metadata — observation
- private:97b772f2#6067 — blocked since 2026-12-06 (8 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting; cause not in metadata — observation
- private:97b772f2#6077 — blocked since 2026-12-07 (7 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting; cause not in metadata — observation
- private:97b772f2#6221 — blocked since 2026-12-12 (2 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting; cause not in metadata — observation
- private:97b772f2#6464 — blocked since 2026-12-13 (1 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting; cause not in metadata — observation
- private:97b772f2#6501 — blocked since 2026-12-12 (2 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting; cause not in metadata — observation
- private:97b772f2#6540 — blocked since 2026-12-13 (1 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting; cause not in metadata — observation
- private:97b772f2#6574 — blocked since 2026-12-14 (0 d) — label:ai:scope-blocked — held by the scope guard (also flagged duplicate_title); cause not in metadata — observation
- private:d358a171#18 — blocked since 2026-02-03 (314 d) — stalled_pr:conflict — merge conflict never resolved — observation
- private:64eb8aad#326 — blocked since 2026-12-09 (5 d) — stalled_pipeline:ai:operator-step — operator step waiting on a person — observation
- private:64eb8aad#744 — blocked since 2026-11-24 (20 d) — stalled_pipeline:ai:operator-step — operator step waiting on a person — observation
- private:64eb8aad#839 — blocked since 2026-12-07 (7 d) — stalled_pipeline:ai:plan-autopilot — plan autopilot item waiting on a decision — observation
- private:64eb8aad#841 — blocked since 2026-12-07 (7 d) — stalled_pipeline:ai:plan-decision — waiting on an owner decision — observation
- private:64eb8aad#842 — blocked since 2026-12-07 (7 d) — stalled_pipeline:ai:plan-decision — waiting on an owner decision — observation
- private:64eb8aad#843 — blocked since 2026-12-07 (7 d) — stalled_pipeline:ai:plan-decision — waiting on an owner decision — observation
- private:64eb8aad#844 — blocked since 2026-12-07 (7 d) — stalled_pipeline:ai:plan-decision — waiting on an owner decision — observation
- private:1e3b8be2#495 — blocked since 2026-10-29 (46 d) — stalled_pipeline:ai:operator-step — operator step waiting on a person — observation
- https://github.com/shubhodeep1/coding-workflows/issues/3576 — blocked since 2026-11-29 (15 d) — label:ai:needs-human — security audit tracker held for a person by design — observation
- https://github.com/shubhodeep1/coding-workflows/issues/3577 — blocked since 2026-11-30 (14 d) — stalled_pipeline:ai:retro — permanent weekly retro tracker latched as stalled — AUD-003
- https://github.com/shubhodeep1/coding-workflows/issues/10453 — blocked since 2026-12-09 (5 d) — label:ai:needs-human — project tracker escalated while its integration PR #10511 is red — observation
- https://github.com/shubhodeep1/coding-workflows/issues/10802 — blocked since 2026-12-07 (7 d) — stalled_pipeline:ai:awaiting-approval,ai:workflow-heal — counterfactual hold; a comment says the work is superseded by #10800/#10803/#10804, but the issue was never closed — https://github.com/shubhodeep1/coding-workflows/issues/10802
- https://github.com/shubhodeep1/coding-workflows/pull/10814 — blocked since 2026-12-07 (7 d) — label:ai:needs-human — the review editor sandbox cannot edit the needed `.claude/` path, and the head also carries a revoked_idle skip — https://github.com/shubhodeep1/coding-workflows/issues/11263
- https://github.com/shubhodeep1/coding-workflows/issues/10830 — blocked since 2026-12-07 (7 d) — stalled_pipeline:ai:awaiting-approval — automation-path plan hold (origin_unverified) waiting for an exact grant or `/approved` — observation
- https://github.com/shubhodeep1/coding-workflows/issues/10856 — blocked since 2026-12-12 (2 d) — label:ai:needs-human — PR #10861 parked in the lease queue with no final CI — previous report AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/10925 — blocked since 2026-12-12 (2 d) — label:ai:needs-human — PR #11084 has no final CI, and its ci.yml edit can defer the dispatch — previous report AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/10944 — blocked since 2026-12-09 (5 d) — label:ai:needs-human — PR #10962 was revoked as idle minutes after its final CI passed (2026-12-14) — https://github.com/shubhodeep1/coding-workflows/issues/11263
- https://github.com/shubhodeep1/coding-workflows/issues/10975 — blocked since 2026-12-12 (2 d) — label:ai:needs-human — PR #10983 has no final CI dispatched — previous report AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/10978 — blocked since 2026-12-12 (2 d) — label:ai:needs-human — PR #10985 has no final CI dispatched — previous report AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/10984 — blocked since 2026-12-12 (2 d) — label:ai:needs-human — PR #10989 review failed after a resolver run, and the retriggers never started — https://github.com/shubhodeep1/coding-workflows/issues/11087
- https://github.com/shubhodeep1/coding-workflows/issues/10988 — blocked since 2026-12-12 (2 d) — label:ai:needs-human — PR #10994 has no final CI dispatched — previous report AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/10993 — blocked since 2026-12-12 (2 d) — label:ai:needs-human — PR #10995 has no final CI dispatched — previous report AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/10996 — blocked since 2026-12-12 (2 d) — label:ai:needs-human — PR #10999 has no final CI dispatched — previous report AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11000 — blocked since 2026-12-12 (2 d) — label:ai:needs-human — PR #11005 is green and was never granted the lease — PR #11220; https://github.com/shubhodeep1/coding-workflows/issues/11263
- https://github.com/shubhodeep1/coding-workflows/issues/11001 — blocked since 2026-12-12 (2 d) — label:ai:needs-human — PR #11004 has no final CI dispatched — previous report AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11002 — blocked since 2026-12-11 (3 d) — stalled_pipeline:ai:awaiting-approval,ai:priority,ai:workflow-heal — heal counterfactual hold (unverified evidence) — https://github.com/shubhodeep1/coding-workflows/issues/11002
- https://github.com/shubhodeep1/coding-workflows/issues/11003 — blocked since 2026-12-12 (2 d) — label:ai:needs-human — ai:done item whose PR is stuck in the lease queue — previous report AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11006 — blocked since 2026-12-12 (2 d) — label:ai:needs-human — PR #11009 has no final CI dispatched — previous report AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11016 — blocked since 2026-12-12 (2 d) — label:ai:needs-human — PR #11022 is green and was never granted the lease — PR #11220; https://github.com/shubhodeep1/coding-workflows/issues/11263
- https://github.com/shubhodeep1/coding-workflows/pull/11022 — blocked since 2026-12-11 (3 d) — stalled_pipeline:ai:acceptance-unmet,ai:engine-claude,ai:merge-lease-wait — green waiter with final CI 48410309685 passed and no grant — PR #11220; https://github.com/shubhodeep1/coding-workflows/issues/11263
- https://github.com/shubhodeep1/coding-workflows/issues/11040 — blocked since 2026-12-10 (4 d) — stalled_pipeline:ai:clarification,ai:engine-claude — waiting on PR #10808, which has its own open heal — https://github.com/shubhodeep1/coding-workflows/issues/11030
- https://github.com/shubhodeep1/coding-workflows/issues/11041 — blocked since 2026-12-12 (2 d) — label:ai:needs-human — PR #11044 is green and was never granted the lease; an unblock-wait hold is on it — PR #11220; https://github.com/shubhodeep1/coding-workflows/issues/11263
- https://github.com/shubhodeep1/coding-workflows/pull/11044 — blocked since 2026-12-11 (3 d) — stalled_pipeline:ai:engine-claude,ai:merge-lease-wait — green waiter with final CI 48511404633 passed and no grant — PR #11220; https://github.com/shubhodeep1/coding-workflows/issues/11263
- https://github.com/shubhodeep1/coding-workflows/issues/11045 — blocked since 2026-12-12 (2 d) — label:ai:needs-human — PR #11046 has no final CI and is stuck in the lease queue — previous report AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11057 — blocked since 2026-12-12 (2 d) — label:ai:needs-human — PR #11062 has no final CI, and attempt_merge was refused even after the E2BIG fix landed — previous report AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11076 — blocked since 2026-12-10 (4 d) — stalled_pipeline:ai:engine-claude — auto-approved on 2026-12-10 but no phase label and no PR followed; the cause is not in the audit data — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11079 — blocked since 2026-12-10 (4 d) — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — still awaiting approval after the 18:06 auto-approval; the cause is not in the audit data — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11082 — blocked since 2026-12-13 (1 d) — label:ai:needs-human — PR #11086 passed final CI on 2026-12-13 but is still unmerged, and the review-blocked judge dispatch is failing — https://github.com/shubhodeep1/coding-workflows/issues/11207
- https://github.com/shubhodeep1/coding-workflows/issues/11087 — blocked since 2026-12-12 (2 d) — label:ai:needs-human — PR #11091 is stuck in the deadlock it was written to fix — previous report AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11094 — blocked since 2026-12-12 (2 d) — label:ai:needs-human — PR #11098 has no final CI dispatched — previous report AUD-001
- https://github.com/shubhodeep1/coding-workflows/issues/11117 — blocked since 2026-12-12 (2 d) — label:ai:needs-human — needs a DEEP_VERIFY_FAILED line that only a future failing gate run can provide — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11118 — blocked since 2026-12-11 (3 d) — stalled_pipeline:ai:awaiting-approval,ai:workflow-heal — heal scope hold (the plan needs `scripts/` files outside the heal scope) — https://github.com/shubhodeep1/coding-workflows/issues/11118
- https://github.com/shubhodeep1/coding-workflows/issues/11143 — blocked since 2026-12-11 (3 d) — stalled_label:ai:blocked — operator-step fix-up waiting for the same missing evidence as #11117 — observation
- private:aa1bda27#9 — blocked since 2026-11-22 (22 d) — stalled_pipeline:ai:operator-step — operator step waiting on a person — observation
- private:fa127352#38 — blocked since 2026-11-30 (14 d) — stalled_pipeline:ai:retro — long-lived retro tracker latched as stalled — AUD-003
- private:fa127352#41 — blocked since 2026-11-28 (16 d) — stalled_pipeline:ai:operator-step — operator step waiting on a person — observation
- private:fa127352#79 — blocked since 2026-12-04 (10 d) — stalled_pipeline:ai:operator-step — operator step waiting on a person — observation
- private:57126e9c#268 — blocked since 2026-11-25 (19 d) — stalled_pipeline:ai:operator-step — operator step waiting on a person — observation
- private:97b772f2#6104 — blocked since 2026-12-07 (7 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6129 — blocked since 2026-12-07 (7 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6136 — blocked since 2026-12-07 (7 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6137 — blocked since 2026-12-08 (6 d) — label:ai:scope-blocked — held by the scope guard — observation
- private:97b772f2#6174 — blocked since 2026-12-08 (6 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6186 — blocked since 2026-12-08 (6 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6239 — blocked since 2026-12-09 (5 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6244 — blocked since 2026-12-10 (4 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6253 — blocked since 2026-12-09 (5 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6260 — blocked since 2026-12-09 (5 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6268 — blocked since 2026-12-09 (5 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6273 — blocked since 2026-12-10 (4 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6284 — blocked since 2026-12-11 (3 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6285 — blocked since 2026-12-11 (3 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6287 — blocked since 2026-12-11 (3 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6288 — blocked since 2026-12-11 (3 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6299 — blocked since 2026-12-11 (3 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6300 — blocked since 2026-12-10 (4 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6307 — blocked since 2026-12-11 (3 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6320 — blocked since 2026-12-11 (3 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6324 — blocked since 2026-12-11 (3 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6325 — blocked since 2026-12-10 (4 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6328 — blocked since 2026-12-11 (3 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6401 — blocked since 2026-12-11 (3 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6407 — blocked since 2026-12-11 (3 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6423 — blocked since 2026-12-11 (3 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6424 — blocked since 2026-12-11 (3 d) — stalled_pipeline:ai:auto-heal-source — consumer auto-heal source waiting — observation
- private:97b772f2#6425 — blocked since 2026-12-11 (3 d) — stalled_pipeline:ai:awaiting-approval — waiting for plan approval — observation

## Fix Plans

### AUD-001: A PR parked in the merge-lease queue keeps its armed GitHub auto-merge, so GitHub can merge it later onto a moved base without fresh CI
- **Root cause:** The review path (`scripts/review_enable_auto_merge.sh` lines 538 and 589) and the final-CI merge resume (`scripts/review_merge_train.sh` line 4151) arm `gh pr merge --auto --match-head-commit` after one freshness check. The code itself says GitHub auto-merge never passes through the merge lease or the final-CI resume (`scripts/pr_checks_lib.sh` lines 5935-5938). The only place it is withdrawn is the `.claude` live-copy hold (lines 5939-5942). When a PR is later parked (`_merge_lease_label_wait`, lines 7754-7764) or deferred by the freshness gate (`_pr_base_fresh_for_merge` overlap, unknown and lease_wait returns, lines 3350-3431; resume deferral, `review_merge_train.sh` lines 4147-4150), any armed auto-merge stays live. Once required checks report green, GitHub merges the head onto whatever main is, and the base-freshness overlap check is skipped. This is unconfirmed: the audit data does not show who pressed merge on #11158. Before implementing, the orchestrator should read #11158's timeline for `AutoMergeEnabledEvent` and the merging actor.
- **Evidence:** https://github.com/shubhodeep1/coding-workflows/pull/11158 merged at 13:55:38 with `ai:final-ci-merge-pending` and `ai:merge-lease-wait` still on. Its final CI came from 2026-12-11, before #11196 (which pins a step to leg 4) landed on 2026-12-12. Main went red (run 49118218994), https://github.com/shubhodeep1/coding-workflows/issues/11156 reopened, and https://github.com/shubhodeep1/coding-workflows/issues/11234 was filed. https://github.com/shubhodeep1/coding-workflows/pull/11013 merged 4 s later, also with `ai:merge-lease-wait`. https://github.com/shubhodeep1/coding-workflows/pull/10998 merged with `ai:merge-lease-wait`.
- **Change:**
  1. In `scripts/pr_checks_lib.sh` `_merge_lease_label_wait` (lines 7754-7764), after the label POST succeeds, withdraw any armed auto-merge for the PR. Reuse the withdraw pattern of `scripts/review_head_gate.sh` lines 50-81, passing the known `auto_merge` state when the caller already holds the PR JSON so no new read is needed (§14). Otherwise make at most one `pulls/<n>` read per PR per process.
  2. Apply the same withdraw on the `overlap` (update path) and `unknown` returns of `_pr_base_fresh_for_merge` (lines 3350-3408).
  3. In `scripts/review_merge_train.sh` lines 4147-4150, withdraw before `continue` on a deferral.
  4. Log `MERGE_LEASE_AUTO_MERGE_WITHDRAW pr= head= reason=<lease_wait|overlap|unknown|resume_deferred> outcome=<disabled|not_enabled|failed>`. Gate it behind a new defaulted switch `LEASE_PARK_AUTO_MERGE_WITHDRAW_ENABLED=true`; confirm the name is unique first.
  5. Add an `agents.d/` fragment for the new prefix and a `changelog.d/` fragment.
- **Tests:** `tests/test_merge_lease.py`: a park on a PR with armed auto-merge disables it once; a park with auto-merge off makes no write; a failed disable logs `failed` and keeps the wait. `tests/test_review_merge_train.py`: a resume deferral withdraws auto-merge. The withdraw must never run when the switch is `false`.
- **Expected saving:** Prevents red-main incidents like this one: one red main, one duplicate heal with 3 failed implement runs and 4 judge rounds, one re-plan, and one repair PR (#11236) now back in the lease queue.
- **Risk:** Low to medium. A withdrawn auto-merge has to be re-armed by the review or resume path after the grant, which is the designed path. Withdrawing a holder's own auto-merge by mistake would delay a merge but never merge anything wrong.
- **Existing tracking:** None for the auto-merge bypass. Related but different: 2026-12-12 AUD-001 (lease scan rotation and green un-park, PR #11220) and #11263 (idle revoke after green final CI).

### AUD-002: The post-merge check and the red-main heal intake both act on the same failing default-branch run, with no shared owner and no flake check
- **Root cause:**
  - `scripts/persist_postmerge_verify.py` grades `recurred` on any failed job. The only exception is the inherited check (lines 398-418, 563-591), which needs the same job to have failed on the first parent's run. A failure from a flaky test, or from another merge landing in the same window, is graded `recurred`, and the issue is reopened and re-planned.
  - Separately, `scripts/workflow_failure_heal_intake.sh` dedupes red-main heals only against other heals (red-main group key at lines 2586-2632, decision log at lines 3008-3023). It never checks whether a post-merge marker already owns the merge commit, so the same run gets two repair pipelines.
- **Evidence:**
  - https://github.com/shubhodeep1/coding-workflows/issues/11234 (heal filed at 15:20 for run 49118218994) duplicated the post-merge re-plan of https://github.com/shubhodeep1/coding-workflows/issues/11156 (15:27) for the same run.
  - https://github.com/shubhodeep1/coding-workflows/issues/10806 was reopened at 00:56 on 2026-12-14. Heal https://github.com/shubhodeep1/coding-workflows/issues/11253 (01:01) put that window's main failure down to a midnight date race in a test (fixed by PR #11260). #10806 closed again with `ai:closed` at 02:02.
- **Change:**
  1. In `scripts/persist_postmerge_verify.py` `check`, before grading `recurred` (where `_inherited_failure` is called), re-run the failed jobs of the graded run once. Reuse the `rerun-failed-jobs` call already in `scripts/ci_cancelled_rerun.py`, bounded by a marker so it happens once per merge SHA. Grade `wait` until that attempt completes: a pass gives `held`, a repeat failure gives `recurred`.
  2. Record the graded run id in the `recurred` marker (an added JSON key; older markers stay valid).
  3. In `scripts/workflow_failure_heal_intake.sh`, before opening a red-main heal for a default-branch run: if the run's head SHA is the merge commit of a PR whose closing issue carries a trusted `AI_POSTMERGE_VERIFY_V1` marker for that `merge_sha` (pending or recurred), post the heal diagnosis as a comment on that issue instead of filing. Log `red_main_group ... outcome=duplicate reason=postmerge_verify_owner`. This costs one `commits/<sha>/pulls` read and one comments read, and only for default-branch red runs. Document the audited existing calls (§14).
  4. Fail open: any read failure keeps today's behaviour.
  5. Gate the change behind new defaulted switches `POSTMERGE_VERIFY_FLAKE_RERUN_ENABLED=true` and `HEAL_RED_MAIN_POSTMERGE_OWNER_ENABLED=true`; check both names are unique first.
- **Tests:**
  - `tests/test_persist_postmerge_verify.py` (or the existing test for this script): failed then passed on re-run gives `held`; failed twice gives `recurred` with the run id in the marker; a re-run request failure keeps `recurred`.
  - `tests/test_workflow_failure_heal.py` / intake tests: a pending post-merge marker on the merge SHA gives `duplicate reason=postmerge_verify_owner` and no issue; no marker files the heal as today.
- **Expected saving:** One duplicate heal per post-merge failure (#11234: 3 implement runs and 4 stall-judge rounds) and one wrong reopen and re-plan per flaky main failure (#10806).
- **Risk:** Medium. The re-run delays a true `recurred` by one CI attempt on a saturated runner pool. Deferring to the post-merge owner gives up the heal's independent diagnosis, which is mitigated by posting that diagnosis on the issue.
- **Existing tracking:** None. #10681 added the inherited check and does not cover flakes or heal overlap.

### AUD-003: Tier-1 audit rules: state peers bypass the AUD-007 duplicate exemptions, merged-while-parked and gate-fail merges go unflagged, and permanent trackers count as blocked
- **Root cause:**
  - In `scripts/issue_pr_audit.py` `waste_signals`, title-hash-only state peers (added at lines 1342-1344) match on hash equality alone (lines 867-869). This skips the heal-fingerprint and forward-merge-overlap exemptions of AUD-007 (lines 853-881).
  - Re-delivery PRs for the same `ai/issue-<n>` head are flagged even when the first one merged before the second was opened.
  - No signal reads the labels at merge (`labels_at_close`, lines 717-728) for `ai:merge-lease-wait` or `ai:final-ci-merge-pending`, or a body that says "Failures caused by this change: N" with N > 0.
  - `blocked_latch` (lines 967-969) turns any stalled `ai:*` label into `stalled_pipeline`, including long-lived `ai:retro` trackers.
- **Evidence:**
  - False duplicate_title flags: https://github.com/shubhodeep1/coding-workflows/issues/11234, https://github.com/shubhodeep1/coding-workflows/issues/11253, https://github.com/shubhodeep1/coding-workflows/pull/11257, plus sequential re-deliveries https://github.com/shubhodeep1/coding-workflows/pull/11158 and https://github.com/shubhodeep1/coding-workflows/pull/11236.
  - Missed signals: #11158 (the real fault, merged while parked) was flagged only for its title; https://github.com/shubhodeep1/coding-workflows/pull/10809 merged with a pre-push gate of "fail" (1 failure caused by the change) and was not flagged for it.
  - Tracker false blocks: https://github.com/shubhodeep1/coding-workflows/issues/3577, private:aa1bda27#16, private:fa127352#38.
- **Change:**
  1. In `waste_signals` (lines 850-884), skip hash-only state peers when the item is a trusted heal issue or a forward-merge PR, since they cannot prove a duplicate. Treat two `ai/issue-<n>` PRs as duplicates only when their open intervals overlap, reusing `_forward_merge_overlap` (lines 812-824).
  2. Add signals `merged_while_parked` (computed from `labels_at_close` on merged PRs) and `merged_gate_fail` (parsed from the bounded body text already kept).
  3. In `blocked_latch`, exclude a new `TRACKER_LABELS` set (start with `ai:retro`) from `stalled_pipeline`.
  4. Update the signal list in `prompts/mode-issue-pr-audit.txt` if it lists signals.
- **Tests:** `tests/test_issue_pr_audit.py`:
  - a heal issue whose only peer is a matching title hash is not flagged;
  - a re-delivery PR created after the first merged is not flagged, while concurrent ones are;
  - a PR merged with `ai:merge-lease-wait` at close gets `merged_while_parked`;
  - a body with "Failures caused by this change: 1" gets `merged_gate_fail`;
  - an open `ai:retro` tracker gets no latch.
- **Expected saving:** About 5 false flags per run in coding-workflows, plus 3 tracker items listed as blocked every day. It also surfaces stale merges like #11158 on the day they happen.
- **Risk:** Low. These are advisory signals only. A suppressed state-peer match could hide a real heal duplicate whose peer has left the window, which is acceptable because the heal intake's own dedupe covers that.
- **Existing tracking:** 2026-12-12 AUD-007 (duplicate_title templates) was applied in PR #11220 for listed peers only; this plan completes it for state peers.

## Observations
- **Runner saturation and the shared Actions concurrency limit** (GitHub-side) stretch every final-CI and lease hold. This is the background behind the long cycles of #11013, #11010, #10921 and #10998.
- **Branch protection on `main`** does not appear to require branches to be up to date before merging. That GitHub setting would independently stop the AUD-001 stale merge, and it is outside the shipped automation.
- **GH_PAT REST quota exhaustion** is tracked in https://github.com/shubhodeep1/coding-workflows/issues/11106, which is itself blocked on its PR's lease.
- **Heal implement runs that give up with empty output** (#11234, #11253) come from the heal route inlining the 2.2 MB agents file ("Prompt is too long"). This is already tracked in #11177 / PR #11178 and #11138 / PR #11142, both stuck in the lease queue.
- **private:97b772f2** has a large backlog of `ai:auto-heal-source` items (about 30 blocked). The cause cannot be determined from metadata; it needs a look inside that repository.
- **#11076 and #11079** were auto-approved, but no implement phase or PR followed and there is no run evidence in the audit data. Worth checking for a lost `/approved` dispatch.
- **#11261** (and the earlier eager integration PRs) runs CI on a zero-file diff and reports FAILURE. That is a small runner cost under saturation, and it is by design for eager integration PRs.

## Clean Items
- Clean counts: ai_implement_pr_clean 34, auto_update_workflows_c4b4d6c63525_pr_clean 6, generated_chore_clean 3, human_issue_clean 25, human_pr_clean 16, orchestrator_issue_clean 16, release_gate_fixture_clean 9 (109 total).
- **Sample verdicts (all fine):**
  - https://github.com/shubhodeep1/coding-workflows/issues/11249: release-gate smoke fixture, closed by cleanup.
  - https://github.com/shubhodeep1/coding-workflows/pull/11230: lease wait under 24 h, not yet stuck.
  - https://github.com/shubhodeep1/coding-workflows/pull/11254: person-authored plan doc.
  - https://github.com/shubhodeep1/coding-workflows/pull/11260: direct one-line fix for #11253.
  - https://github.com/shubhodeep1/coding-workflows/issues/11263: progressing normally.
  - private:fa127352#108 and private:57126e9c#392: matching sync-PR shape.
  - private:97b772f2#6570, private:97b772f2#6581, private:97b772f2#6610.
  - No sampled item showed a missed problem. The tier-1 gaps found this run come from flagged items and are planned in AUD-003.
- **Reviewed — no issue:**
  - https://github.com/shubhodeep1/coding-workflows/pull/11013: long cycle from lease starvation, covered by the previous report's AUD-001. It merged with the lease-wait label still on (AUD-001 risk) but no breakage was seen.
  - https://github.com/shubhodeep1/coding-workflows/issues/11010: delivered by #11013.
  - https://github.com/shubhodeep1/coding-workflows/issues/11237: orchestrator sub-issue merged into the integration branch within 23 min; the fast close is expected.
  - https://github.com/shubhodeep1/coding-workflows/pull/11236: legitimate repair PR after the reopen; duplicate title is a false flag (AUD-003).
  - https://github.com/shubhodeep1/coding-workflows/pull/10809: long cycle from lease starvation. The reopen of its issue is covered under #10806 (AUD-002), and the gate-fail body is a tier-1 gap (AUD-003).
  - https://github.com/shubhodeep1/coding-workflows/pull/11220: project final PR, 38 files, 17 rounds; proportionate to its size.
  - https://github.com/shubhodeep1/coding-workflows/pull/11261: eager integration PR with no diff yet, by design.
  - https://github.com/shubhodeep1/coding-workflows/pull/10921: audit report PR; long cycle from lease and runner waits.
  - https://github.com/shubhodeep1/coding-workflows/issues/11253: needed heal, resolved by PR #11260; duplicate title is a false flag (AUD-003).
  - https://github.com/shubhodeep1/coding-workflows/pull/11257: forward-merge conflict PR; template title (AUD-003).
  - https://github.com/shubhodeep1/coding-workflows/pull/10998: audit report PR; long cycle from the lease wait.
  - Private items, metadata only, with no evidence beyond their tier-1 signal: private:aa1bda27#51, private:ff011075#1090, private:ff011075#1087, private:56b362ee#27, private:97b772f2#6064, private:97b772f2#6063, private:97b772f2#6573, private:97b772f2#6577, private:97b772f2#6524, private:97b772f2#6578, private:97b772f2#6069, private:97b772f2#6068, private:97b772f2#6589, private:97b772f2#6593, private:97b772f2#6561, private:97b772f2#6592, private:97b772f2#6601, private:97b772f2#6590, private:97b772f2#6608, private:97b772f2#6360, private:97b772f2#6412, private:97b772f2#6096, private:97b772f2#6369, private:97b772f2#6270, private:97b772f2#6309, private:97b772f2#6498. Their duplicate_title flags may be the state-peer bypass in AUD-003.

## Metrics Appendix

- API calls: rest=129 graphql=14 failed=0
- Items in window: 154; flagged: 45; deep-reviewed: 45; blocked: 103
- Left out at the model input size cap: new blocked 0; flagged 0; clean sample 0; known blocked 0
- Open earlier audit report PRs (window re-read): 0
- engine rc: 0
- model attempt: 2
- model cost: unavailable
- model seconds: 489
- model tokens: unavailable
