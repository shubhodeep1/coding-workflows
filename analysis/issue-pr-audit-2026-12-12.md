<!-- issue-pr-audit: window_start=2026-12-10T06:25:20Z window_end=2026-12-12T06:21:40Z run=48939320546 repos=105 -->
# Issue/PR audit report: 2026-12-10T06:25:20Z to 2026-12-12T06:21:40Z

## Executive Summary
- 1 repository had flagged items and 6 private repositories had other activity. 33 public items in `shubhodeep1/coding-workflows` were flagged and all 33 deep-reviewed. Private repo `ff011075` had 4 flagged, all reviewed. Private repo `97b772f2` had 60 flagged and 43 reviewed. 58 items are newly blocked; the rest of the blocked list was already known. 3 items were unnecessary, none were resolved incorrectly, and the remaining flagged items were false alarms.
- **Biggest cause (AUD-001): the merge lease on `main` is starving its waiters.** About 22 green, reviewed pull requests waited 1 to 5 days under `ai:merge-lease-wait`. Most never got a final CI run; some had one pass and still were not granted the lease (#11005, #11013, #11022, #11044). After the 24-hour hold lapsed, the stall judge tried `attempt_merge` and `retrigger_review`, which did nothing, and then labelled the linked issues `ai:needs-human`. That covers 19 of the newly blocked `ai:done` issues. The escalation half of this is already tracked by #11057, which is itself stuck in the same queue.
- **Forward-merge duplicates (AUD-002):** the forward-merge workflow opened #11095 while #11089 was still open with an older `stable` tip. That cost a heal issue (#11096), an open 14x heal (#11118) and 7 extra review rounds.
- **Heal scope too narrow (AUD-003):** heal issues are scoped to the failing workflow file but not to the scripts its failing step runs. #11096 had to be replaced by hand, and #11030 is held with `heal_scope_plan_out_of_scope`.
- **Unblock-judge gaps (AUD-004, AUD-005, AUD-006):**
  - `/judge_resume --reset-recovery` does not reset the integration-sync conflict counter, which leaves final PR #10954 conflicting.
  - A "no code change" `operator_step` verdict files a fix-up (#11119) that runs clarify, plan and implement for nothing.
  - The judge has no "wait for the next workflow run" verdict, so #11117 blocked on a person.
- **Tier-1 rule (AUD-007):** `duplicate_title` fires on fixed heal and forward-merge titles. Of this window's public `duplicate_title` flags, only #11095 was a real duplicate.
- **Checkout gap:** `scripts/orchestrate_poll_process.sh` is missing from this checkout, although tests still read it. Line numbers for that file come from the stall-judge comments and still need checking against the source.

## Coverage
- This window re-reads the windows of the two open earlier audit report PRs: https://github.com/shubhodeep1/coding-workflows/pull/10998 (issue-pr-audit-2026-12-09.md) and https://github.com/shubhodeep1/coding-workflows/pull/10921 (issue-pr-audit-2026-12-08.md). Items and causes they already cover are cited, not planned again.
- Discovery: 130 repositories discovered, 105 audited, 25 skipped as archived, 0 excluded. No repository was cut by the repository cap (`truncated_by_repo_cap=0`), and the repository listing did not fall back. No coverage gap from discovery.
- No repository had a cursor clamp, a truncated listing or a read failure (every repository status is `ok`, `clamped=false`).
- Coverage gap: private:97b772f2 had 60 items flagged but only 43 deep-reviewed. The other 17 flagged items were not shown to this audit.
- Checkout gap: `scripts/orchestrate_poll_process.sh` is missing from this checkout, although the tests still read it. Line ranges cited for that file come from stall-judge comments.
- shubhodeep1/coding-workflows: items 181, flagged 33, deep-reviewed 33, blocked 36, read failures 0
- private:ededf892: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:93b4e916: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:d3b0a60b: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:d358a171: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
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
- private:49947757: items 2, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:1dfdb202: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:4978fd1c: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:64eb8aad: items 4, flagged 0, deep-reviewed 0, blocked 8, read failures 0
- private:1e3b8be2: items 1, flagged 0, deep-reviewed 0, blocked 2, read failures 0
- private:eebf006f: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:aa1bda27: items 1, flagged 0, deep-reviewed 0, blocked 5, read failures 0
- private:ff011075: items 17, flagged 4, deep-reviewed 4, blocked 4, read failures 0
- private:56b362ee: items 15, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:0219c49d: items 8, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- shubhodeep1/mailhub-site: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:fa127352: items 1, flagged 0, deep-reviewed 0, blocked 4, read failures 0
- private:57126e9c: items 1, flagged 0, deep-reviewed 0, blocked 2, read failures 0
- private:d2870d93: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:97b772f2: items 186, flagged 60, deep-reviewed 43, blocked 37, read failures 0 (17 flagged items not deep-reviewed: coverage gap)
- private:f9436282: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0

## Unnecessary Items
- https://github.com/shubhodeep1/coding-workflows/pull/11095 — creator shubhodeep1 via auto:forward-merge-stable — the forward-merge of stable tip 33b63a2b conflicted, so the fallback opened a PR — #11089 was still open with an older stable tip (4571b04c) and conflicts in the same 3 files; the fallback reuses an open PR only if it already contains the new tip, so it opened a second PR; #11095's conflict resolution also covered #11089 (comment on #11096), and #11089 merged afterwards anyway, after 7 rounds and a 14x review failure streak (#11118) — AUD-002
- https://github.com/shubhodeep1/coding-workflows/issues/11096 — creator shubhodeep1 via workflow-heal:shubhodeep1 — 3 identical conflict-resolver failures on forward-merge PR #11089 — the heal scope marker allowed only workflow files, `tests/**` and `changelog.d`, but the fix was in `scripts/review_conflict_resolve.sh` and `prompts/conflict-resolver.txt`; its own clarify said so, and a person closed it as replaced by #11100 — AUD-003
- https://github.com/shubhodeep1/coding-workflows/issues/11119 — creator shubhodeep1 via orchestrator — the unblock judge chose `operator_step` for project #10892 (integration self-heal cap) — the body says "No code change … must not edit any file"; filing it as a fix-up still ran clarify, planning and implement, which closed it as a no-op 15 minutes later; the conflicts still need a person — AUD-005

## Incorrectly Resolved Items
none

## Blocked Items
- private:64eb8aad#326 — blocked since 2026-12-09 — stalled_pipeline:ai:operator-step — an operator-step tracker that the tier-1 latch reports as stalled (false alarm) — tracker exemption is a plan phase of project https://github.com/shubhodeep1/coding-workflows/issues/10453 (final PR #10511); item already covered by PR #10921
  - Metadata only. The only latch is the tracker label.
- https://github.com/shubhodeep1/coding-workflows/pull/10511 — blocked since 2026-12-08 — stalled_pr:conflict — project #10453's final PR (79 files) conflicts with main; integration self-heal has not resolved it and the tracking issue sits in `ai:needs-human` — AUD-004
  - mergeable=CONFLICTING, rollup=FAILURE, 21 reviews. The tracking issue #10453 has been `ai:needs-human` since 2026-12-09.
- https://github.com/shubhodeep1/coding-workflows/issues/10796 — blocked since 2026-12-12 — label:ai:needs-human, ai:review-blocked — PR #10808 fails conflict resolution (`conflict_resolver_combined_unverified`), and its heal is held for an unverified counterfactual — https://github.com/shubhodeep1/coding-workflows/issues/11030
  - Heal #11030 is `ai:awaiting-approval` with `HEAL_COUNTERFACTUAL: UNVERIFIED` (the failure artifact is missing from the evidence).
- https://github.com/shubhodeep1/coding-workflows/issues/10806 — blocked since 2026-12-12 — label:ai:needs-human — green PR #10809 waited about 5 days under `ai:merge-lease-wait` with no final CI; the judge escalated after its attempt_merge and retrigger_review tries did nothing — AUD-001 (escalation also tracked by #11057)
  - Judge attempts 3–10: `final_ci.state=none`, head 6ada09a4 unchanged, `attempt_merge_skipped_merge_lease_wait` every time.
- https://github.com/shubhodeep1/coding-workflows/pull/10809 — blocked since 2026-12-10 — stalled_pipeline:ai:engine-claude,ai:merge-lease-wait — the lease waiter never got a final-CI dispatch or a lease grant — AUD-001
  - rollup=PENDING, mergeable=MERGEABLE. The PR edits `.github/workflows/ci.yml`, so the base-path skip in `_merge_lease_direct_ready` (`scripts/pr_checks_lib.sh:6955-6957`) may apply.
- https://github.com/shubhodeep1/coding-workflows/issues/10856 — blocked since 2026-12-12 — label:ai:needs-human — PR #10861 sat about 36 h on head 8e438218 under the lease with no final CI; the judge suspects the head was parked by an `_unparked` skip — AUD-001
  - Judge attempt 11: "a park of 8e438218 fits the pattern … inferred, not read from the lease record".
- https://github.com/shubhodeep1/coding-workflows/issues/10944 — blocked since 2026-12-09 — label:ai:needs-human — PR #10962 is green but never got final CI or the lease; the judge also points to the `.claude` live-copy hold — AUD-001
  - The PR edits `.claude/commands/implement-plan-ai.md`, so the live-copy hold (#10612) may be the blocker.
- https://github.com/shubhodeep1/coding-workflows/pull/10954 — blocked since 2026-12-11 — stalled_pr:conflict — integration sync for project #10892 reached its lifetime resolver cap; `/judge_resume --reset-recovery` did not reset the conflict counter, so the cap fired again without a resolver run — AUD-004
  - Evidence is in the #11119 body: "the 01:52 judge_resume --reset-recovery reset recovery_count but did not lower the integration conflict counter. The cap fired again at 02:26 without running the resolver".
- https://github.com/shubhodeep1/coding-workflows/issues/10975 — blocked since 2026-12-12 — label:ai:needs-human — PR #10983 is green; no final CI ran on head bc56d027 and the lease was not granted for more than 24 h — AUD-001
  - Judge attempts 4–6 found no review or final-CI run after 2026-12-09 08:53.
- https://github.com/shubhodeep1/coding-workflows/issues/10978 — blocked since 2026-12-12 — label:ai:needs-human — PR #10985 is green with no final CI and still waiting for the lease — AUD-001
  - Attempt 3's retrigger_review started no run, because the review sweep skips `ai:merge-lease-wait` PRs.
- https://github.com/shubhodeep1/coding-workflows/issues/10984 — blocked since 2026-12-12 — label:ai:needs-human — the review on PR #10989's post-resolver head failed, two review retriggers never started a run, and the PR also waits for the lease — AUD-001
  - Review 48572660654 failed after resolver run 48559099550. The PR also carries `ai:acceptance-unmet`.
- https://github.com/shubhodeep1/coding-workflows/issues/10988 — blocked since 2026-12-12 — label:ai:needs-human — PR #10994 is green and the lease never dispatched final CI; recovery_count rose on attempt_merge, so the merge chain refused for a counted reason that the judge cannot see — AUD-001
  - Attempts 3 and 6 each raised the count. The refusal reason is not in the judge's diagnostics.
- https://github.com/shubhodeep1/coding-workflows/issues/10992 — blocked since 2026-12-12 — label:ai:needs-human — PR #10997 is green; 12 attempt_merge tries in a row ended as lease-wait skips with no final CI — AUD-001
  - Attempt 13: "Twelve attempt_merge recoveries in a row … final_ci.state is still 'none'".
- https://github.com/shubhodeep1/coding-workflows/issues/10993 — blocked since 2026-12-12 — label:ai:needs-human — PR #10995 is green and the lease tick never dispatched final CI for this waiter — AUD-001
  - The judge cites the tick's one-dispatch-per-base-per-tick rule (`scripts/review_merge_train.sh:2522-2532`).
- https://github.com/shubhodeep1/coding-workflows/issues/10996 — blocked since 2026-12-12 — label:ai:needs-human — PR #10999 is green with no final CI on head 3584a618, lease wait over a day — AUD-001
  - Attempt 6 suspects `_pr_ensure_final_ci` returned `exists` from an earlier failed run.
- https://github.com/shubhodeep1/coding-workflows/pull/10998 — blocked since 2026-12-10 — stalled_pipeline:ai:merge-lease-wait — the previous audit report PR, waiting for the lease after a clean security pass — AUD-001
  - Two clean security passes (cycles 1 and 2). rollup=PENDING.
- https://github.com/shubhodeep1/coding-workflows/issues/11000 — blocked since 2026-12-12 — label:ai:needs-human — PR #11005 had final CI succeed (run 48631856293) and still was not granted the lease for more than 16 h — AUD-001
  - Shows starvation on the grant side, not only on dispatch. The judge suspects a hard `expired_unparked` skip (`scripts/pr_checks_lib.sh:4748-4833`).
- https://github.com/shubhodeep1/coding-workflows/issues/11001 — blocked since 2026-12-12 — label:ai:needs-human — PR #11004 is green; after the hold lapsed, attempt_merge stopped at the lease gate before dispatching final CI — AUD-001
  - Attempts 5–15. The label has been on since 2026-12-10T20:03Z.
- https://github.com/shubhodeep1/coding-workflows/issues/11002 — blocked since 2026-12-11 — stalled_pipeline:ai:awaiting-approval,ai:priority,ai:workflow-heal — the heal plan is held as `HEAL_COUNTERFACTUAL: UNVERIFIED` because the evidence lacks run 48246333858's decision line and the gate runs — https://github.com/shubhodeep1/coding-workflows/issues/10992 (blocked under AUD-001)
  - Hold marker `ai:heal-counterfactual-hold:v1 issue=11002 result=UNVERIFIED`. This is generation 3 of 3.
- https://github.com/shubhodeep1/coding-workflows/issues/11006 — blocked since 2026-12-12 — label:ai:needs-human — PR #11009 is green; merge attempts were refused for counted reasons and final CI was never dispatched — AUD-001
  - Head 9414ea76 unchanged across attempts 3–7.
- https://github.com/shubhodeep1/coding-workflows/issues/11010 — blocked since 2026-12-12 — label:ai:needs-human — PR #11013 had final CI succeed (48436650408) and was not granted the lease for more than a day — AUD-001
  - The review sweep skips lease waiters, and the lease hand-off never reserved the lease for this PR.
- https://github.com/shubhodeep1/coding-workflows/issues/11016 — blocked since 2026-12-12 — label:ai:needs-human — PR #11022 had final CI succeed (48410309685) and waited about 34 h for the lease — AUD-001
  - The PR shares `plan.yml` and `implement.yml` paths with other holders.
- https://github.com/shubhodeep1/coding-workflows/issues/11027 — blocked since 2026-12-12 — label:ai:needs-human — PR #11029 got no final CI and no lease grant for about 37 h — AUD-001
  - This issue tracks forward-merge pushes that reset lease holders, which feeds the same starvation.
- https://github.com/shubhodeep1/coding-workflows/issues/11030 — blocked since 2026-12-09 — stalled_pipeline:ai:awaiting-approval,ai:workflow-heal — the plan needs `workflow-templates/.claude/hooks/prepush_affected_tests.py` and `scripts/prepush_test_gate_run.sh`, which are outside the heal scope marker, and the counterfactual is UNVERIFIED — AUD-003
  - The plan comment expects a `heal_scope_plan_out_of_scope` hold. The failure artifact `codex-review-autofix-failure-logs-48401584840-1` was not in the evidence.
- https://github.com/shubhodeep1/coding-workflows/issues/11040 — blocked since 2026-12-10 — stalled_pipeline:ai:clarification,ai:engine-claude — the issue depends on PR #10808 merging, and #10808 is held by #10796 and #11030 — https://github.com/shubhodeep1/coding-workflows/issues/11030
  - The body says "Start implementation only after #10808 is merged to main".
- https://github.com/shubhodeep1/coding-workflows/issues/11041 — blocked since 2026-12-12 — label:ai:needs-human — PR #11044 had final CI succeed (48511404633) and waited about 33 h for the lease; an unblock wait marker now waits on it — AUD-001
  - Marker `ai:unblock-wait:v1 item=11041 hold=pr_on_branch ref=11044@main`.
- https://github.com/shubhodeep1/coding-workflows/issues/11045 — blocked since 2026-12-12 — label:ai:needs-human — PR #11046 waited for the lease for more than 30 h; each retrigger made the editor push a new small head, which reset final CI — AUD-001
  - Heads 01283faf, then 1cf0dc41, then 6807f4c0, each with editor deletions in fragment files.
- https://github.com/shubhodeep1/coding-workflows/issues/11057 — blocked since 2026-12-12 — label:ai:needs-human — PR #11062 is held by the same lease starvation it was written to soften; the editor also trimmed 5 lines from the acceptance test file — AUD-001
  - Attempt 6 asks a person to confirm the acceptance tests survived the deletion in `tests/test_stall_recovery_pr_lookup.py`.
- https://github.com/shubhodeep1/coding-workflows/issues/11076 — blocked since 2026-12-10 — stalled_pipeline:ai:engine-claude — `/approved [auto-approved-by-plan]` at 17:25 started no implement run that moved the issue; it is left with no phase label, so standalone stall recovery does not enrol it (cause of the missing run not visible in the data) — https://github.com/shubhodeep1/coding-workflows/issues/10796
  - Labels show only `ai:engine-claude`. #10796 (state-based watchdog) covers items with no phase label, and is itself blocked.
- https://github.com/shubhodeep1/coding-workflows/issues/11079 — blocked since 2026-12-10 — stalled_pipeline:ai:awaiting-approval,ai:engine-claude — `/approved [auto-approved-by-plan]` at 18:06 started no implement run; possibly the work-in-progress cap hold, unconfirmed — https://github.com/shubhodeep1/coding-workflows/issues/11006
  - #11006 records `PIPELINE_WIP_CAP outcome=held in_flight=37 cap=5` on the poller path in this period.
- https://github.com/shubhodeep1/coding-workflows/issues/11117 — blocked since 2026-12-12 — label:ai:needs-human — needs a `DEEP_VERIFY_FAILED` line from a release-gate run that has not happened yet; the unblock judge has no verdict that waits for a future workflow run — AUD-006
  - The #11078 judge comment says: "No wait condition on the menu can detect a new run". The follow-up was created anyway and blocked at clarify.
- private:ff011075#1074 — blocked since 2026-12-10 — stalled_pipeline:ai:plan-autopilot — the plan-autopilot status issue is latched as a tracker (false alarm) — PR https://github.com/shubhodeep1/coding-workflows/pull/10921 (plan: the tracker-label exemption leaves out `ai:plan-autopilot`)
  - Metadata only.
- private:ff011075#1087 — blocked since 2026-12-10 — stalled_pipeline:ai:engine-claude,ai:orchestrator-tracking,ai:validated — a validated project that is probably waiting on a final PR with failing checks — observation
  - Metadata only. private:ff011075#1090 (checks failing) is a plausible final PR; not confirmed.
- private:ff011075#1090 — blocked since 2026-12-10 — stalled_pr:checks_failing — the PR's checks fail; the cause is not visible from metadata — observation
  - rollup=FAILURE, mergeable=MERGEABLE.
- private:97b772f2#6065 — blocked since 2026-12-10 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — tracker exemption in project https://github.com/shubhodeep1/coding-workflows/issues/10453; item covered by PR #10998
  - Metadata only.
- private:97b772f2#6067 — blocked since 2026-12-10 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption; covered by PR #10998
  - Metadata only.
- private:97b772f2#6077 — blocked since 2026-12-10 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption; covered by PR #10998
  - Metadata only.
- private:97b772f2#6239 — blocked since 2026-12-09 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Metadata only.
- private:97b772f2#6244 — blocked since 2026-12-10 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Metadata only.
- private:97b772f2#6253 — blocked since 2026-12-09 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Metadata only.
- private:97b772f2#6260 — blocked since 2026-12-09 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Metadata only.
- private:97b772f2#6268 — blocked since 2026-12-09 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Metadata only.
- private:97b772f2#6273 — blocked since 2026-12-10 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Metadata only.
- private:97b772f2#6284 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Metadata only.
- private:97b772f2#6285 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Metadata only.
- private:97b772f2#6287 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Metadata only.
- private:97b772f2#6288 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Metadata only.
- private:97b772f2#6299 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Metadata only.
- private:97b772f2#6300 — blocked since 2026-12-10 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Metadata only.
- private:97b772f2#6307 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Metadata only.
- private:97b772f2#6319 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Metadata only.
- private:97b772f2#6320 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Metadata only.
- private:97b772f2#6324 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Also flagged `duplicate_title`. Metadata only; the duplicate cannot be confirmed.
- private:97b772f2#6325 — blocked since 2026-12-10 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Also flagged `duplicate_title`. Metadata only; the duplicate cannot be confirmed.
- private:97b772f2#6328 — blocked since 2026-12-11 — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs; tier-1 latch false alarm — project #10453 tracker exemption
  - Also flagged `duplicate_title`. Metadata only; the duplicate cannot be confirmed.
- private:97b772f2#6330 — blocked since 2026-12-10 — stalled_pr:checks_failing — the PR's checks fail; the cause is not visible from metadata — observation
  - rollup=FAILURE, mergeable=UNKNOWN.
- private:97b772f2#6369 — blocked since 2026-12-11 — stalled_label:ai:blocked — blocked with `ai:blocked`; the reason is not visible from metadata — observation
  - Metadata only.
- private:64eb8aad#316 — blocked since 2026-12-06 (6 d) — stalled_pipeline:ai:security-audit — security-audit tracker latched (false alarm) — project #10453 tracker exemption; covered by PR #10998
- private:64eb8aad#744 — blocked since 2026-11-24 (18 d) — stalled_pipeline:ai:operator-step — operator-step tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:64eb8aad#839 — blocked since 2026-12-07 (5 d) — stalled_pipeline:ai:plan-autopilot — plan-autopilot status issue latched — PR #10921 (plan: the tracker-label exemption leaves out ai:plan-autopilot)
- private:64eb8aad#841 — blocked since 2026-12-07 (5 d) — stalled_pipeline:ai:plan-decision — waits for a member's answer by design — PR #10998 (plan: the tier-1 latch reports ai:plan-decision issues)
- private:64eb8aad#842 — blocked since 2026-12-07 (5 d) — stalled_pipeline:ai:plan-decision — waits for a member's answer by design — PR #10998 (plan: the tier-1 latch reports ai:plan-decision issues)
- private:64eb8aad#843 — blocked since 2026-12-07 (5 d) — stalled_pipeline:ai:plan-decision — waits for a member's answer by design — PR #10998 (plan: the tier-1 latch reports ai:plan-decision issues)
- private:64eb8aad#844 — blocked since 2026-12-07 (5 d) — stalled_pipeline:ai:plan-decision — waits for a member's answer by design — PR #10998 (plan: the tier-1 latch reports ai:plan-decision issues)
- private:1e3b8be2#482 — blocked since 2026-12-08 (4 d) — stalled_pipeline:ai:security-audit — security-audit tracker latched — project #10453 tracker exemption; covered by PR #10921
- private:1e3b8be2#495 — blocked since 2026-10-29 (44 d) — stalled_pipeline:ai:operator-step — operator-step tracker latched — project #10453 tracker exemption; covered by PR #10998
- https://github.com/shubhodeep1/coding-workflows/issues/3576 — blocked since 2026-11-29 (13 d) — label:ai:needs-human, ai:security-audit — security-audit tracker with `ai:needs-human` — project #10453 tracker exemption; covered by PR #10998
- https://github.com/shubhodeep1/coding-workflows/issues/3577 — blocked since 2026-11-30 (12 d) — stalled_pipeline:ai:retro — weekly retro tracker latched — project #10453 tracker exemption; covered by PR #10998
- https://github.com/shubhodeep1/coding-workflows/issues/10453 — blocked since 2026-12-09 (3 d) — label:ai:needs-human — tracking issue; final PR #10511 conflicts with main — AUD-004
- https://github.com/shubhodeep1/coding-workflows/issues/10802 — blocked since 2026-12-07 (5 d) — stalled_pipeline:ai:awaiting-approval,ai:workflow-heal — counterfactual hold; the cause was already fixed by #10800, #10803 and #10804 (owner comment), so the heal waits on a close — https://github.com/shubhodeep1/coding-workflows/issues/10802 (open heal); covered by PR #10998
- https://github.com/shubhodeep1/coding-workflows/pull/10814 — blocked since 2026-12-07 (5 d) — label:ai:needs-human, ai:merge-lease-wait — `review_editor_sandbox_path_excluded`: the fix needs a `.claude/` path the editor cannot write — covered by PR #10998
- https://github.com/shubhodeep1/coding-workflows/issues/10830 — blocked since 2026-12-07 (5 d) — stalled_pipeline:ai:awaiting-approval — merge-with-followup plan held with `origin_unverified` — PR #10921 (plan: a merge-with-followup issue from a PR with no linked issue always holds automation paths with origin_unverified)
- private:aa1bda27#9 — blocked since 2026-11-22 (20 d) — stalled_pipeline:ai:operator-step — operator-step tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:aa1bda27#16 — blocked since 2026-11-30 (12 d) — stalled_pipeline:ai:retro — retro tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:aa1bda27#20 — blocked since 2026-12-06 (6 d) — stalled_pipeline:ai:security-audit — security-audit tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:aa1bda27#51 — blocked since 2026-11-22 (20 d) — label:ai:needs-human — needs a person; not diagnosable from metadata — covered by PR #10998
- private:aa1bda27#54 — blocked since 2026-11-22 (20 d) — stalled_pipeline:ai:operator-step — operator-step tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:ff011075#640 — blocked since 2026-12-06 (6 d) — stalled_pipeline:ai:security-audit — security-audit tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:fa127352#38 — blocked since 2026-11-30 (12 d) — stalled_pipeline:ai:retro — retro tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:fa127352#41 — blocked since 2026-11-28 (14 d) — stalled_pipeline:ai:operator-step — operator-step tracker latched — project #10453 tracker exemption; covered by PR #10921
- private:fa127352#50 — blocked since 2026-12-09 (3 d) — stalled_pipeline:ai:security-audit — security-audit tracker latched — project #10453 tracker exemption
- private:fa127352#79 — blocked since 2026-12-04 (8 d) — stalled_pipeline:ai:operator-step — operator-step tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:57126e9c#255 — blocked since 2026-12-06 (6 d) — stalled_pipeline:ai:security-audit — security-audit tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:57126e9c#268 — blocked since 2026-11-25 (17 d) — stalled_pipeline:ai:operator-step — operator-step tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#4572 — blocked since 2026-12-06 (6 d) — stalled_pipeline:ai:security-audit — security-audit tracker latched — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#4749 — blocked since 2026-12-04 (8 d) — stalled_pipeline:ai:operator-step — operator-step tracker latched — project #10453 tracker exemption; covered by PR #10921
- private:97b772f2#6063 — blocked since 2026-12-06 (6 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6064 — blocked since 2026-12-06 (6 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6068 — blocked since 2026-12-06 (5 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6069 — blocked since 2026-12-06 (5 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6096 — blocked since 2026-12-07 (5 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6104 — blocked since 2026-12-07 (5 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6129 — blocked since 2026-12-07 (5 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6136 — blocked since 2026-12-07 (4 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6137 — blocked since 2026-12-10 (2 d) — label:ai:scope-blocked — scope-blocked, waits on a grant; not diagnosable from metadata — covered by PR #10998
- private:97b772f2#6161 — blocked since 2026-12-08 (4 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10998
- private:97b772f2#6174 — blocked since 2026-12-08 (4 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption; covered by PR #10921
- private:97b772f2#6186 — blocked since 2026-12-08 (4 d) — stalled_pipeline:ai:auto-heal-source — parked while an upstream heal runs — project #10453 tracker exemption

## Fix Plans

### AUD-001: Merge-lease waiters on `main` starve: final CI is never dispatched for most waiters, ready waiters are not granted, and stall recovery cannot move them
**Root cause** (inferred from judge diagnostics and the lease code; the lease record itself was not read):
- The lease tick in `scripts/review_merge_train.sh` scans at most 10 waiters per tick, in PR-number order (`tick_max_candidates=10`, line 2168).
- For not-ready waiters it dispatches at most one final CI per base per tick (lines 2522-2532). It does so only for a head with no final-CI run at all (`_mt_merge_lease_ready_final_ci`, lines 3438-3470, which needs `dispatch no_run`).
- With about 38 waiters during runner saturation, waiters outside the first 10 can go days without a final-CI run.
- A head released twice as `expired` or `revoked_idle` gets a hard `_unparked` skip. The tick then passes it over until the head changes (`scripts/pr_checks_lib.sh:4748-4833`). That would explain the PRs whose final CI passed but were never granted (#11005, #11013, #11022, #11044).
- On the stall side, according to the judge comments, `_standalone_attempt_merge_required_checks` in `scripts/orchestrate_poll_process.sh` runs the lease and base-freshness gate before the required-check wait that would dispatch final CI (about lines 3373-3377). The lease-wait outcome is not counted (about lines 35542-35551). So attempt_merge is a no-op, retrigger_review is skipped for lease waiters, and the judge ends at `ai:needs-human`.

**Evidence:**
- Issues: #10806, #10856, #10944, #10975, #10978, #10984, #10988, #10992, #10993, #10996, #11000, #11001, #11006, #11010, #11016, #11027, #11041, #11045, #11057.
- PRs: #10809, #10998, #11107.
- Merged after days in the queue: #10833, #10880, #10897, #10901, #10933, #10934, #10982, #10914.
- Sample item #10927 was escalated while green.

**Change:**
1. `scripts/review_merge_train.sh`, lines 2168 and 2480-2536: keep a per-base rotating start for the not-ready scan, stored in the tick's existing state or lease record. The one-dispatch-per-tick cap then reaches every waiter over successive ticks instead of only the first 10. Keep the one-per-tick bound (§26).
2. Same block: log one `MERGE_LEASE_QUEUE_STARVED pr= base= label_age_min= final_ci= skip=` line for each waiter labelled longer than `MERGE_LEASE_MAX_HOLD_MINUTES`. Then the cause can be read from the poll log instead of being guessed.
3. `scripts/pr_checks_lib.sh`, lines 4770-4833: a hard `expired_unparked` or `revoked_idle_unparked` entry on a head whose `ci/final` and `ai-review/head-gate` are both `success` becomes soft once, after `2 × MERGE_LEASE_MAX_HOLD_MINUTES`. The change is gated by a new `MERGE_LEASE_GREEN_UNPARK_ENABLED` switch, default `true`.
4. `scripts/orchestrate_poll_process.sh`, `_standalone_attempt_merge_required_checks`: on `lease_wait` with `ci/final` absent, call `_pr_ensure_final_ci` once per head before returning, so the waiter is ready when it is granted. This step is to be re-checked against the real file, which is missing from this checkout.

**Tests:**
- In `tests/test_merge_lease.py` and `tests/test_merge_lease_direct_ready_first.py`:
  - waiter 11 or later in queue order gets a final-CI dispatch within N ticks;
  - a green, `_unparked` head is un-parked once after the cap and never twice;
  - the starvation log line format.
- In `tests/test_orchestrate_poll_process.py`: the standalone lease_wait path dispatches final CI once per head.

**Expected saving:** about 20 false `ai:needs-human` escalations and 1–5 days of merge delay per affected PR in this window, plus about 3 judge runs per issue.

**Risk:**
- More final-CI runs while runners are saturated. The per-tick cap is kept, and rotation only changes which waiter gets the dispatch.
- Un-parking can bring back a head that was parked for a reason. It is limited to green, gate-confirmed heads, once per head.

**Existing tracking:**
- #11057 covers the hold lapse and escalation half, but it is blocked by this same cause.
- #11027 covers holders being reset by forward-merge pushes.
- #10888, now merged, covered live-copy holders keeping their slot.

### AUD-002: The forward-merge fallback opens a second PR while an open forward-merge PR carries an ancestor of the new stable tip
**Root cause:** In `.github/workflows/forward-merge-stable-to-main.yml`, lines 307-341, an open `auto/forward-merge-stable-*` PR is reused only when its head already contains the new `STABLE_TIP`. When `stable` advances while an earlier forward-merge PR is still open, a new PR is opened next to the old one. Both resolve the same conflicts, and the older one keeps running review and heal. This repeats the #8169/#8170 pattern that the reuse comment describes.

**Evidence:**
- #11089 (tip 4571b04c) was still open when #11095 (tip 33b63a2b) was opened, with the same 3 conflicting files.
- #11096 and #11118 (heal, 14 failures) were filed against #11089.
- #11089 merged 4.5 h after #11095 had already carried its content.

**Change:** same step, lines 331-341. When an open same-repo forward-merge PR's head (`refs/remotes/origin/${EXISTING_PR_REF}`) is an ancestor of `STABLE_TIP`, open the new PR as today. Then close the older PR with a comment, "superseded by #N, which carries stable <tip12>", and log `FORWARD_MERGE_FALLBACK outcome=superseded old_pr= new_pr=`. Skip the close, with a warning, when the old head is not an ancestor; that means a person resolved conflicts on it. Fail open on any read error.

**Tests:** a new contract test in `tests/` for the fallback script body. Cases:
- an ancestor open PR is closed as superseded;
- a non-ancestor PR (one carrying resolution commits) is kept;
- a PR that already contains the tip is still reused.

**Expected saving:** one forward-merge PR, about 7 review rounds and one heal issue per overlapping `stable` push.

**Risk:** closing a PR that a person was resolving by hand. This is mitigated by acting only when its head is a pure ancestor of `stable`.

**Existing tracking:** none. #11027 covers lease-aware direct pushes, which is a different cause.

### AUD-003: The heal scope marker leaves out the scripts the failing step runs, so a heal cannot reach the code that broke
**Root cause:** `render_heal_scope_marker` in `scripts/workflow_failure_heal.py` (lines 5094-5131, called at line 11355) builds the scope from five sources:
- the crash file;
- the workflow paths;
- test subjects;
- suspect-commit files;
- changed files.

It does not add the `scripts/` and `prompts/` files that the failing workflow step runs. For a review/autofix or resolver failure, the scope is only `.github/workflows/*.yml`, `tests/**` and `changelog.d/*.md`. The fix is in a script, so planning holds as `heal_scope_plan_out_of_scope` and a person must re-file.

**Evidence:**
- #11096: needed `scripts/review_conflict_resolve.sh` and `prompts/conflict-resolver.txt`; replaced by hand with #11100.
- #11030: needs `scripts/prepush_test_gate_run.sh` and the pre-push hook; held.
- #10802 (known blocked) shows the same REFRAME note.

**Change:** `scripts/workflow_failure_heal.py`, near lines 5094-5110 and the call at 11355. Add a `step_scripts` input, ordered after `workflow_paths` and before the subject reserve. It is derived without a model:
1. read the failing step's `run:` body from the workflow file at the failing SHA, using the step name already in the evidence;
2. pick out `scripts/<name>.(sh|py)` and `prompts/<name>.txt` references;
3. keep only paths that exist and pass `_safe_heal_path`.

Cap at 4 entries so `HEAL_SCOPE_SUBJECT_RESERVE` still holds. Wire the new input in `scripts/workflow_failure_heal_intake.sh` where the scope data is assembled.

**Tests:** in `tests/test_workflow_failure_heal.py`:
- a step that sources `scripts/review_conflict_resolve.sh` puts that path in the marker;
- nonexistent and unsafe paths are dropped;
- the 20-path cap and the subject reserve are unchanged;
- an empty `step_scripts` gives a byte-identical marker.

**Expected saving:** one hand re-filing plus one blocked heal per script-level failure (2 in this window).

**Risk:** a broader scope for heal edits. This is bounded to files the failing step actually runs; the implement automation-path guard still applies.

**Existing tracking:** none found. #10975 (an unblock re-issue with a wider scope) shows the manual workaround.

### AUD-004: `/judge_resume --reset-recovery` does not reset the integration-sync conflict counter, so a capped project re-fires the cap without running the resolver
**Root cause:** For a project stop, the unblock judge's retry action posts `/judge_resume --reset-recovery` (`scripts/unblock_actions.py:1868`, `reset_ops`). The poller handler resets `recovery_count` but not the integration self-heal conflict counter. The next sync tick then hits the lifetime cap of 10 resolver attempts again before trying anything. The handler and the counter live in `scripts/orchestrate_poll_process.sh`, which is not in this checkout; the orchestrator should locate them.

**Evidence:**
- #11119's body: "the 01:52 judge_resume --reset-recovery reset recovery_count but did not lower the integration conflict counter. The cap fired again at 02:26 without running the resolver".
- PR #10954 is conflicting and blocked.
- PR #10511 (project #10453) shows the same final-PR conflict stall. The cause there is not confirmed.

**Change:** in the poller's `/judge_resume` handler (`scripts/orchestrate_poll_process.sh`), make `--reset-recovery` also reset the project's integration-sync conflict and attempt counter once per round. Record a marker comment so the reset cannot loop, and log `INTEGRATION_SYNC_COUNTER_RESET project= round=`. Document the behaviour in the reset-command docstring in `scripts/unblock_actions.py` (around line 240).

**Tests:** in `tests/test_orchestrate_poll_process.py`:
- `--reset-recovery` on a capped project lowers the counter and the next tick runs the resolver;
- a second reset in the same round is refused.

**Expected saving:** one operator step and a stuck final PR per capped project (#10892, possibly #10453).

**Risk:** more resolver runs on projects whose conflicts truly cannot be resolved. This is bounded by one reset per unblock round and the existing round cap.

**Existing tracking:** none.

### AUD-005: An `operator_step` verdict with no code change is filed as a pipeline fix-up that runs clarify, planning and implement for nothing
**Root cause:**
- `_fixup_ops` in `scripts/unblock_actions.py` (lines 1967-2010) turns every `operator_step` verdict into a fix-up: a request comment on the tracking issue (lines 1998-2009) or a standalone `create_issue`. This happens even when the verdict's instructions say no file may change.
- The fix-up then runs the full pipeline and closes as "already implemented".
- The `operator_step` op (the operator-step tracker entry, lines 2085-2088 in the protected-handoff path) is the correct sink, but it is used only for protected-path handoffs.

**Evidence:** #11119 was filed, auto-answered and closed as a no-op within 15 minutes; the integration conflicts of project #10892 are still unresolved.

**Change:** `scripts/unblock_actions.py`, around lines 2213-2230 where `operator_step` is dispatched, and the verdict schema in `scripts/unblock_ledger.py`:
- when the verdict has no `placeholder` and its `instructions` declare no code change (a new boolean field `no_code_change` in the verdict schema, so this does not depend on matching text), emit `{"op": "operator_step", …}` plus a wait marker on the item, and file no fix-up;
- update `prompts/mode-judge-unblock.txt` and `prompts/_templates/mode-judge-unblock.txt` to describe the new field.

**Tests:** in `tests/test_unblock_judge.py`:
- `no_code_change=true` gives an operator-step op and a wait marker, with no `create_issue` or request comment;
- the default `false` keeps today's fix-up.

**Expected saving:** one clarify, plan and implement chain per operator-only verdict.

**Risk:** a verdict that wrongly sets `no_code_change` would skip a needed fix-up. The item still stays blocked and paged through the operator-step tracker.

**Existing tracking:** #11082 adds a `cancelled` verdict for owner-cancelled items. It is related but a different cause.

### AUD-006: The unblock judge cannot wait for the next run of a workflow, so it files follow-ups that block on a person until that run exists
**Root cause:** The unblock judge's wait menu has no condition for "the next completed run of workflow W on branch B". When an item's missing input is a log line that only a future scheduled run can produce, the judge picks `accept_with_followup`. The follow-up then blocks at clarify with `ai:needs-human`.

**Evidence:** #11078 (judge comment: "No wait condition on the menu can detect a new run") led to #11117, which is blocked on `ai:needs-human` waiting for a `DEEP_VERIFY_FAILED` line.

**Change:**
- `scripts/unblock_ledger.py`: add a wait kind `workflow_run`, validated as a workflow file name plus a branch.
- `scripts/unblock_scan.py`: resolve it with one runs listing per distinct workflow and branch per tick, batched and with fail-open (§14).
- `scripts/unblock_actions.py`: emit `ai:unblock-wait:v1 … hold=workflow_run ref=<file>@<branch> after=<ts>`.
- `prompts/mode-judge-unblock.txt` and its template: offer the kind.

**Tests:** in `tests/test_unblock_scan.py` and `tests/test_unblock_judge.py`:
- the wait resolves on a run completed after the marker;
- no resolve before then;
- a failed read keeps the wait.

**Expected saving:** one `ai:needs-human` follow-up and a person's polling per item that waits on a scheduled run.

**Risk:** a workflow that never runs again would leave the wait open. This is bounded by the existing escalation age for waits.

**Existing tracking:** none.

### AUD-007: Tier-1 `duplicate_title` flags fixed template titles (heal and forward-merge) and misses the one signal that matters, two forward-merge PRs open at once
**Root cause:** `waste_signals` in `scripts/issue_pr_audit.py` (lines 796-809) compares normalized titles within `RECENT_TITLE_DAYS`. It exempts only `GENERATED_CHORE_REF_RE` heads (line 110). Two kinds of items share a title by design:
- heal issues ("Workflow heal: CI failed on main", "… Test & Mark Stable Release failed on stable"), which carry distinct `workflow-failure-heal:fp=` markers;
- forward-merge PRs ("chore: forward-merge stable into main").

Both are flagged even when they are distinct.

**Evidence:**
- False positives: #11059, #11078, #11182, #11115, #11136.
- True positive: #11095 vs #11089, which were open at the same time.

**Change:** `scripts/issue_pr_audit.py`, lines 796-809:
1. For two issues that both carry a trusted `workflow-failure-heal:fp=<hex>` marker, compare the fingerprint (or the `red-main-group` key) instead of the title.
2. For heads matching `^auto/forward-merge-stable-`, flag only when the two PRs' open intervals overlap.
3. State peers that carry only a title hash keep today's behaviour.

**Tests:** in `tests/test_issue_pr_audit.py`:
- two heal issues with different fingerprints give no flag; the same fingerprint gives a flag;
- overlapping forward-merge PRs are flagged; sequential ones are not.

**Expected saving:** about 5 false flags per window in this repository, and fewer deep-review reads.

**Risk:** a real duplicate heal with a different fingerprint is no longer flagged. The heal intake's own dedupe is the primary guard for that.

**Existing tracking:** PR #10998 plans the same exemption for activation-log PRs (plan: "Tier-1 duplicate_title flags every activation-log PR"). This plan covers the other two template families.

## Observations
- Runner saturation (about 37 pipeline PRs in flight, per #11006) is the background to the lease starvation. It is being handled in repository settings and separate issues (#10927, merged; `CI_SYSTEM_PYTHON_MAX_PARALLEL` is an owner variable). It is not planned again here.
- private:ff011075#1087, private:ff011075#1090, private:97b772f2#6330 and private:97b772f2#6369 cannot be diagnosed from metadata. The failing checks or the `ai:blocked` reason may be in the consumer's own code.
- PR #11018 (for #10924) shows rollup=FAILURE at read time although it merged. No revert or follow-up fix was seen; this may be a check that finished after the merge.
- #11115 was closed as a duplicate 3 minutes after #11182 opened, but the two carry different `red-main-group` keys and different failing tests (stall-guard SIGTERM against comment-signature PATH leak). The duplicate target is not in the audit data. If the target was #11182, the stall-guard failure is no longer tracked, so check before treating it as resolved.
- PR #10809's pre-push gate recorded one failure caused by the change (`tests/test_consumer_activation_gates.py`) before later reviews passed. Recheck it if the PR is merged by hand.
- #11057's review editor deleted 5 lines from the plan's acceptance test file (`tests/test_stall_recovery_pr_lookup.py`). A person should confirm the red-on-base tests survived.

## Clean Items
- Clean counts:
  - ai_implement_pr_clean: 109
  - auto_update_workflows_be4bc9061d69_pr_clean: 6
  - auto_update_workflows_d13f09876c86_pr_clean: 3
  - generated_chore_clean: 8
  - human_issue_clean: 76
  - human_pr_clean: 45
  - orchestrator_issue_clean: 36
  - release_gate_fixture_clean: 36
  - workflow_heal_shubhodeep1_issue_clean: 1
- Sample verdicts:
  - https://github.com/shubhodeep1/coding-workflows/issues/11048 — clean (alt-model release-gate canary fixture, closed by cleanup; the double `/approved`, human then auto, was harmless).
  - https://github.com/shubhodeep1/coding-workflows/issues/10927 — clean as a result (merged). The stall judge's `ai:needs-human` escalation of a green PR at 17:54 was AUD-001 noise, not a tier-1 rule gap.
  - https://github.com/shubhodeep1/coding-workflows/issues/11082 — clean (`ai:done`, plan auto-approved, work in flight).
  - https://github.com/shubhodeep1/coding-workflows/issues/11186 — clean (ci-budget issue for `ci.yml` at 408,314 bytes, auto-answered as designed).
  - private:56b362ee#21, private:0219c49d#15, private:97b772f2#6195, private:97b772f2#6294, private:97b772f2#6387, private:97b772f2#6465 — clean from metadata; no signal missed that metadata could show.
  - No tier-1 miss was found in the sample beyond the `duplicate_title` false-positive pattern (AUD-007).
- Reviewed — no issue:
  - https://github.com/shubhodeep1/coding-workflows/pull/10850 — many rounds came from a stale branch and red final CI; merged. The stale-base hand-off is tracked by #11000.
  - https://github.com/shubhodeep1/coding-workflows/pull/10940 — project #10895 final PR; 13 rounds over 42 files; merged green.
  - https://github.com/shubhodeep1/coding-workflows/issues/10343 — closed correctly as delivered by PR #10807. The verify timeout is tracked by #11045 and the false unrouted alert by #11041.
  - https://github.com/shubhodeep1/coding-workflows/issues/10895 — validated tracking issue closed as designed; the label churn is the wave lifecycle.
  - https://github.com/shubhodeep1/coding-workflows/pull/10880 — merged; rounds inflated by the lease wait (AUD-001).
  - https://github.com/shubhodeep1/coding-workflows/pull/10868 — merged after 3 base syncs; partial delivery declared in the body.
  - https://github.com/shubhodeep1/coding-workflows/issues/10698 — closed after the work was confirmed on main; the verify timeout is tracked by #11045.
  - https://github.com/shubhodeep1/coding-workflows/pull/10982 — merged; lease wait (AUD-001).
  - https://github.com/shubhodeep1/coding-workflows/pull/10899 — merged; lease wait (AUD-001).
  - https://github.com/shubhodeep1/coding-workflows/pull/10833 — merged once the lease cleared (AUD-001).
  - https://github.com/shubhodeep1/coding-workflows/issues/11066 — project #10892 phase 5 closed not planned after a files_touched scope block (the phase 1 parser and push path did not fit); descoped, not a wrong resolution.
  - https://github.com/shubhodeep1/coding-workflows/issues/10829 — closed when PR #10833 merged.
  - https://github.com/shubhodeep1/coding-workflows/pull/10934 — merged; lease wait.
  - https://github.com/shubhodeep1/coding-workflows/pull/10933 — merged; lease wait.
  - https://github.com/shubhodeep1/coding-workflows/issues/11059 — heal delivered; the duplicate title is a template (AUD-007).
  - https://github.com/shubhodeep1/coding-workflows/pull/11102 — activation-log PR; the title is fixed by `/deploy-activate` (PR #10998 plan: "Tier-1 duplicate_title flags every activation-log PR").
  - https://github.com/shubhodeep1/coding-workflows/pull/11018 — merged and delivered #10924 (see the rollup note under Observations).
  - https://github.com/shubhodeep1/coding-workflows/pull/10901 — merged; lease wait.
  - https://github.com/shubhodeep1/coding-workflows/issues/10888 — closed when PR #10901 merged.
  - https://github.com/shubhodeep1/coding-workflows/issues/11078 — round delivered by #11081, and the follow-up #11117 was filed. The no-op close text is misleading but the outcome is right; the follow-up's block is AUD-006.
  - https://github.com/shubhodeep1/coding-workflows/issues/10987 — release blocker closed not planned after the gate fix #10924 merged; covered by PR #10998.
  - https://github.com/shubhodeep1/coding-workflows/pull/10914 — person-written fix, merged and LIVE; long cycle from the lease wait.
  - https://github.com/shubhodeep1/coding-workflows/pull/10897 — merged; lease wait.
  - https://github.com/shubhodeep1/coding-workflows/issues/10886 — closed when PR #10897 merged.
  - https://github.com/shubhodeep1/coding-workflows/pull/11107 — open and green, waiting for the lease (AUD-001).
  - https://github.com/shubhodeep1/coding-workflows/pull/11089 — merged and LIVE. The overlap with #11095 is attributed to #11095 (AUD-002), and its failure streak is tracked by the open heal https://github.com/shubhodeep1/coding-workflows/issues/11118.
  - https://github.com/shubhodeep1/coding-workflows/pull/11136 — forward-merge opened after #11095 merged; distinct (AUD-007 false positive).
  - https://github.com/shubhodeep1/coding-workflows/issues/10924 — merged via #11018; the label churn is the hold, grant and approve cycle.
  - https://github.com/shubhodeep1/coding-workflows/issues/11115 — closed duplicate; target not confirmed (see Observations).
  - https://github.com/shubhodeep1/coding-workflows/issues/11182 — open heal (auto-approved); the duplicate title is a template (AUD-007).
  - Private, metadata only (the tier-1 signal cannot be confirmed or refuted from the data given; no revert, reopen or failure label appears in the metadata):
    - private:ff011075#1078, private:ff011075#1098, private:ff011075#1099, private:ff011075#1100
    - private:97b772f2#6329, private:97b772f2#6278, private:97b772f2#6333, private:97b772f2#6095, private:97b772f2#6304, private:97b772f2#6322, private:97b772f2#6357, private:97b772f2#6349, private:97b772f2#6351, private:97b772f2#6348, private:97b772f2#6363, private:97b772f2#6332, private:97b772f2#6334
    - private:97b772f2#6358, private:97b772f2#6403, private:97b772f2#6407, private:97b772f2#6415, private:97b772f2#6406, private:97b772f2#6423, private:97b772f2#6424, private:97b772f2#6420, private:97b772f2#6425, private:97b772f2#6426, private:97b772f2#6427, private:97b772f2#6431, private:97b772f2#6432, private:97b772f2#6428
    - private:97b772f2#6397, private:97b772f2#6376, private:97b772f2#6456, private:97b772f2#6458, private:97b772f2#6461, private:97b772f2#6321, private:97b772f2#6316, private:97b772f2#6105, private:97b772f2#6092, private:97b772f2#6375, private:97b772f2#6380, private:97b772f2#6372, private:97b772f2#6390

## Metrics Appendix

- API calls: rest=134 graphql=20 failed=0
- Items in window: 417; flagged: 97; deep-reviewed: 80; blocked: 98
- Left out at the model input size cap: new blocked 0; flagged 0; clean sample 0; known blocked 0
- Open earlier audit report PRs (window re-read): 2
- engine rc: 0
- model attempt: 2
- model cost: unavailable
- model seconds: 449
- model tokens: unavailable
