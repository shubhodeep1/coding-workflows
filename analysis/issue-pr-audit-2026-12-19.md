<!-- issue-pr-audit: window_start=2026-12-18T06:17:43Z window_end=2026-12-19T06:37:02Z run=50451938422 repos=105 -->
# Daily issue/PR audit: 2026-12-18T06:17:43Z to 2026-12-19T06:37:02Z

## Executive Summary
- This window had 100 items in window across 105 audited repositories: 30 flagged (21 in `shubhodeep1/coding-workflows`, 9 private), 24 newly blocked items, 98 known blocked items, and 10 clean-sample items. Plans from the previous report are cited by their title, not their number.
- The biggest cause by count is still the pipeline work-in-progress cap. It holds 11 of the new blocked plans and about 20 of the known ones (#11430–#11465, #11079, #11298–#11411). The previous report's plans already cover it: "WIP cap counts lease waiters and needs-human PRs" and "a set `PIPELINE_WIP_CAP_EXEMPT_LABELS` replaces the default list". Neither has landed; #11447, the fix for the second, is itself now `ai:needs-human`.
- New cause, AUD-001: on #11417, final CI for PR #11471 failed in its own `git fetch` (`Failed to connect to github.com port 443`, `RPC failed; curl 56 GnuTLS`). The checkout-failure classifier in `scripts/ci_cancelled_rerun.py:228-242` does not recognise that wording, so the failure was handed back as the PR's fault instead of re-run, and the issue ended with a person.
- New cause, AUD-002: on three `ai:priority` items (#11292, #11417, #11447), stall recovery's `retrigger_review` started no run on an approved head whose final CI had failed. `resolve_effective_stall_recovery_action` (`scripts/orchestrate_lib.py:2601`) also turns the judge's `escalate_human` back into that same no-op. Each item lost 2–4 judge rounds (about 4–8 h) before reaching a person.
- Three smaller new causes, AUD-003 to AUD-005:
  - #11454 was a heal filed for a CI job that was cancelled, not failed.
  - #11361 was an unblock follow-up that duplicated the open review-findings issue #11289.
  - #11143 was an `operator_step` code fix-up created for an item that only lacked a log line.
- AUD-006 fixes tier-1 `duplicate_title` false alarms in `scripts/issue_pr_audit.py` (issue/PR pairs, and hash-only state peers).
- Red-main heal duplicates continued. #11493 and #11502 re-filed the test failure that #11292 already tracks, from scheduled CI runs. The previous plan "red-main heal grouping only covers push runs of ci.yml" covers this, and two fix PRs (#11469, #11503) now target the same test harness.

## Coverage
- No earlier audit report PRs are open, so no other window was re-read.
- Gap in this checkout: `scripts/orchestrate_poll_process.sh` is missing here. Another run in the window also noted the poller script was missing from its snapshot as oversize. Line numbers for that file come from judge comments and were not checked.
- discovery: 130 repositories discovered, 105 audited, 25 skipped as archived, 0 excluded. `truncated_by_repo_cap=0` and no `fallback` listing, so there is no discovery gap.
- No repository had a cursor clamp, a truncated listing or a read failure (every status is `ok`, `clamped=false`).

Each line below gives items in window, flagged, deep-reviewed, blocked and read failures.
- shubhodeep1/coding-workflows: items 63, flagged 21, deep-reviewed 21, blocked 55, read failures 0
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
- private:64eb8aad: items 3, flagged 1, deep-reviewed 1, blocked 9, read failures 0
- private:1e3b8be2: items 0, flagged 0, deep-reviewed 0, blocked 1, read failures 0
- private:eebf006f: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:aa1bda27: items 0, flagged 0, deep-reviewed 0, blocked 4, read failures 0
- private:ff011075: items 9, flagged 0, deep-reviewed 0, blocked 3, read failures 0
- private:56b362ee: items 2, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:0219c49d: items 0, flagged 0, deep-reviewed 0, blocked 1, read failures 0
- shubhodeep1/mailhub-site: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:fa127352: items 0, flagged 0, deep-reviewed 0, blocked 4, read failures 0
- private:57126e9c: items 0, flagged 0, deep-reviewed 0, blocked 1, read failures 0
- private:d2870d93: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:97b772f2: items 23, flagged 8, deep-reviewed 8, blocked 43, read failures 0
- private:f9436282: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0

## Unnecessary Items
- https://github.com/shubhodeep1/coding-workflows/issues/11493 — creator shubhodeep1 via workflow-heal:shubhodeep1 — filed for scheduled CI run 50225451125 on `main` (04:32 UTC, the `30 4,…` cron), whose orchestrate-poll failure was `test_unblock_scan_sweep_only_mode_runs_without_tracking_work` — the same test, with the same host-environment-leak diagnosis, that the open heal #11292 already tracks. It was also closed as "already fixed" on the strength of the runner-boot test alone, and the same test came back 5 h later as #11502 — previous plan "red-main heal grouping only covers push runs of ci.yml"
- https://github.com/shubhodeep1/coding-workflows/issues/11502 — creator shubhodeep1 via workflow-heal:shubhodeep1 — generation 2 of #11493's lineage, from scheduled run 50276914214 (`event schedule`), for the same unblock-scan test — duplicates #11292. Two fix PRs now target the same `_run_poller` harness (#11469 for #11292, #11503 for #11502), and the #11292 judge also names a third candidate PR, #11450. The `Checkout repository` failure in the same run was a network fault (AUD-001) — previous plan "red-main heal grouping only covers push runs of ci.yml"
- https://github.com/shubhodeep1/coding-workflows/issues/11505 — creator shubhodeep1 via workflow-heal:shubhodeep1 — CI failure on `main` run 50339088265 (poller tests timing out at 180 s) — the automated diagnosis failed ("codex exited non-zero"), so the issue was filed `inconclusive` with a fingerprint that could not match #11504, which already tracked the same timeouts. A person closed it as a duplicate, and the heal scope check had already refused it (`out_of_heal_scope`) — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11454 — creator shubhodeep1 via workflow-heal:shubhodeep1 — the release gate refused `stable` at 6bd0b5db because `CI / lint` was not green — the failing leg `tests-system-python (22)` had been cancelled by back-to-back pushes to `stable`, not failed. `scripts/release_ci_gate.sh:276` puts `cancelled` into `failed_jobs` without saying so, so the heal opened a `workflow-defect` issue that no plan could fix. It was held for 2 days on a counterfactual (job log absent) and closed by a person as "nothing in the gate is wrong" — AUD-003
- https://github.com/shubhodeep1/coding-workflows/issues/11361 — creator shubhodeep1 via unblock judge `accept_with_followup` (marker `ai:unblock-provenance:v1 source_pr=11286`) — a follow-up to wire the PR size guard into `.claude/settings.json` after #11286 — the open review-findings issue #11289 (marker `AI_REVIEW_UNREACHABLE_FOLLOWUP pr=11286`) already covered this work, and the new issue's own body says "if #11289 is still open, link it and do not duplicate the work". `scripts/unblock_actions.py:2694-2705` creates the issue without checking. Both waited on the same dependency and were closed within 2 minutes of each other — AUD-004
- https://github.com/shubhodeep1/coding-workflows/issues/11143 — creator shubhodeep1 via unblock judge `operator_step` (marker `ai:unblock-fixup:v1 item=11117`) — a fix-up to unblock #11117 — the only thing missing was evidence (a `DEEP_VERIFY_FAILED` log line), so no code could be written. The fix-up still asked for a code change behind a placeholder env var, sat in `ai:blocked` for 8 days, and was closed together with #11117. `prompts/mode-judge-unblock.txt:23,40,62` steers the judge to "operator_step with an `_UNSET_OPERATOR_STEP` placeholder" rather than `no_code_change` — AUD-005
- private:97b772f2#6829 — creator not shown (private metadata only) via unknown — not shown — closed as duplicate (tier-1 `issue_duplicate`); no further detail available — observation
- private:97b772f2#6830 — creator not shown (private metadata only) via unknown — not shown — closed as duplicate (tier-1 `issue_duplicate`); no further detail available — observation
- private:97b772f2#6831 — creator not shown (private metadata only) via unknown — not shown — closed as duplicate (tier-1 `issue_duplicate`); no further detail available — observation
- private:97b772f2#6833 — creator not shown (private metadata only) via unknown — not shown — closed as duplicate (tier-1 `issue_duplicate`); no further detail available — observation

## Incorrectly Resolved Items
none

## Blocked Items
- private:64eb8aad#849 — blocked since 2026-12-18T06:11:10Z — `stalled_pr:checks_failing` — open PR, 18,161 additions over 65 files, rollup FAILURE and 0 reviews; private metadata only, cause not diagnosable here — observation
  - Evidence: mergeable=MERGEABLE, 29 commits, reviews=0. No review run is visible in the metadata.
- https://github.com/shubhodeep1/coding-workflows/pull/11008 — blocked since 2026-12-17T20:02:19Z — `ai:acceptance-unmet, ai:engine-claude, ai:merge-lease-wait` — approved PR stuck in the merge-lease queue with a pending rollup; issue #11003 is already `ai:needs-human` — https://github.com/shubhodeep1/coding-workflows/issues/11331
  - Evidence: two clean security passes (12-12 and 12-17); open since 2026-12-09. Same lease-starvation family as #11263 and #11331. The previous plan "stall judges treat the advisory ai:acceptance-unmet label as a merge blocker" also applies.
- https://github.com/shubhodeep1/coding-workflows/pull/11175 — blocked since 2026-12-18T06:00:21Z — `ai:acceptance-unmet`, `stalled_pr:checks_failing` — final CI red; the PR's own gate lists only failures inherited from the merge-base (red main) and nothing it caused, and issue #11167 was already escalated, so no automated repair follows — https://github.com/shubhodeep1/coding-workflows/issues/11292
  - Evidence: PR body "Failures caused by this change: 0; Inherited failures: 3" (`tests/test_orchestrate_poll_process.py`, `tests/test_review_rereview_and_approval_rubric.py`, `tests/test_implement_semble_contract.py`); rollup FAILURE.
- https://github.com/shubhodeep1/coding-workflows/issues/11292 — blocked since 2026-12-19T04:35:25Z — `ai:done, ai:needs-human, ai:priority, ai:workflow-heal` — fix PR #11469's final CI (run 50387770197) failed; `retrigger_review` started no run; the escalation was turned back into `retrigger_review` once before it held — AUD-002
  - Evidence: attempt 10 at 01:21Z chose `retrigger_review`, with no new run (newest is still 50328964217). The second attempt-10 decision at 01:37Z was "Decision (judge): escalate_human / Decision (effective): retrigger_review". Attempt 11 at 03:44Z finally escalated. `scripts/orchestrate_lib.py:2601` does the downgrade.
- https://github.com/shubhodeep1/coding-workflows/issues/11322 — blocked since 2026-12-18T00:22:32Z — `ai:done, ai:engine-claude` — in `ai:done` since 12-18 after a hand `/approved` (the WIP cap held the automatic one); the implementation PR's state is not in the evidence, so the stall point (lease or final CI) is unconfirmed — observation
  - Evidence: WIP-cap holds on 12-15 ("32 … in review or CI (cap 5)") and 12-16, then a hand `/approved` at 2026-12-16T22:37Z.
- https://github.com/shubhodeep1/coding-workflows/issues/11417 — blocked since 2026-12-19T03:55:15Z — `ai:done, ai:engine-claude, ai:needs-human, ai:priority` — final CI for PR #11471 (run 50357557964) failed inside `git fetch` to github.com, a network fault; it was not recognised as a checkout-fetch failure and re-run, and four `retrigger_review` attempts started nothing — AUD-001, AUD-002
  - Evidence (failed-job log tail): `fatal: unable to access 'https://github.com/shubhodeep1/coding-workflows/': Failed to connect to github.com port 443 after 9 ms`, then `error: RPC failed; curl 56 GnuTLS recv error (-110)`, `fatal: protocol error: bad pack header`, `The process '/usr/bin/git' failed with exit code 128`.
  - `CHECKOUT_FETCH_STRONG` (`scripts/ci_cancelled_rerun.py:238-242`) only accepts `RPC failed; HTTP (408|429|5xx)`, `unexpected disconnect` or `remote end hung up`. `checkout_fetch_annotations` (`:512-516`) also requires every message to match a listed form, so `classify-run` (called from `scripts/review_final_ci_failed.sh:297-317`) cannot return `checkout_fetch` here.
- https://github.com/shubhodeep1/coding-workflows/issues/11430 — blocked since 2026-12-17T07:59:54Z — `ai:awaiting-approval` — plan held by the WIP cap ("17 … (cap 5)") — previous plan "WIP cap counts lease waiters and needs-human PRs"
  - Evidence: hold comment at 2026-12-17T07:22:18Z with marker `ai:pipeline-wip-cap-hold:v1`.
- https://github.com/shubhodeep1/coding-workflows/issues/11432 — blocked since 2026-12-17T09:04:10Z — `ai:awaiting-approval` — plan held by the WIP cap ("17 … (cap 5)") — previous plan "WIP cap counts lease waiters and needs-human PRs"
  - Evidence: hold comment at 2026-12-17T08:52:40Z.
- https://github.com/shubhodeep1/coding-workflows/issues/11434 — blocked since 2026-12-17T09:42:32Z — `ai:awaiting-approval` — plan held by the WIP cap ("17 … (cap 5)") — previous plan "WIP cap counts lease waiters and needs-human PRs"
  - Evidence: hold comment at 2026-12-17T09:38:36Z.
- https://github.com/shubhodeep1/coding-workflows/issues/11436 — blocked since 2026-12-17T13:11:11Z — `ai:awaiting-approval, ai:engine-claude` — plan held by the WIP cap ("15 … (cap 5)") — previous plan "WIP cap counts lease waiters and needs-human PRs"
  - Evidence: hold comment at 2026-12-17T13:05:57Z.
- https://github.com/shubhodeep1/coding-workflows/issues/11447 — blocked since 2026-12-19T04:17:06Z — `ai:done, ai:engine-claude, ai:needs-human, ai:priority` — fix PR #11472's final CI (run 50267675875) failed; `retrigger_review` at attempt 6, and the attempt-7 escalation turned into another `retrigger_review`, both started no run — AUD-002
  - Evidence: newest review runs are still 50208539134 and 50202653056; head unchanged at 402fce743d35. Attempt 8 escalated through `MAX_JUDGE_REPLAY=2`. This is the fix for the previous plan "a set `PIPELINE_WIP_CAP_EXEMPT_LABELS` replaces the default list".
- https://github.com/shubhodeep1/coding-workflows/issues/11452 — blocked since 2026-12-17T17:28:37Z — `ai:awaiting-approval, ai:engine-claude` — plan held by the WIP cap ("18 … (cap 5)") — previous plan "WIP cap counts lease waiters and needs-human PRs"
  - Evidence: hold comment at 2026-12-17T17:09:03Z. This issue is the existing tracking for part of AUD-002.
- https://github.com/shubhodeep1/coding-workflows/issues/11456 — blocked since 2026-12-17T18:04:32Z — `ai:awaiting-approval` — plan held by the WIP cap ("17 … (cap 5)") — previous plan "WIP cap counts lease waiters and needs-human PRs"
  - Evidence: hold comment at 2026-12-17T17:51:16Z.
- https://github.com/shubhodeep1/coding-workflows/issues/11459 — blocked since 2026-12-17T22:30:29Z — `ai:awaiting-approval, ai:workflow-heal` — heal counterfactual hold (`UNVERIFIED`): the per-reviewer logs of run 50163312632 are not in the heal evidence, and nobody has replied — https://github.com/shubhodeep1/coding-workflows/issues/11463
  - Evidence: marker `ai:heal-counterfactual-hold:v1 issue=11459 … result=UNVERIFIED`. #11463 tracks held heal issues filling the heal budget. The hold escalation closes such issues after 3 days, as on #11454.
- https://github.com/shubhodeep1/coding-workflows/issues/11460 — blocked since 2026-12-17T22:13:55Z — `ai:awaiting-approval, ai:ci-budget` — CI-budget plan held by the WIP cap ("15 … (cap 5)") — previous plan "WIP cap counts lease waiters and needs-human PRs"
  - Evidence: hold comment at 2026-12-17T22:11:02Z. `review_autofix.yml` is at 400,278 bytes against a 430,000-byte test ceiling.
- https://github.com/shubhodeep1/coding-workflows/issues/11462 — blocked since 2026-12-17T23:02:23Z — `ai:awaiting-approval, ai:engine-claude` — plan held by the WIP cap ("13 … (cap 5)") — previous plan "WIP cap counts lease waiters and needs-human PRs"
  - Evidence: hold comment at 2026-12-17T23:01:09Z.
- https://github.com/shubhodeep1/coding-workflows/issues/11463 — blocked since 2026-12-18T00:42:35Z — `ai:awaiting-approval, ai:engine-claude` — plan held by the WIP cap ("13 … (cap 5)") — previous plan "WIP cap counts lease waiters and needs-human PRs"
  - Evidence: hold comment at 2026-12-18T00:27:57Z.
- https://github.com/shubhodeep1/coding-workflows/issues/11464 — blocked since 2026-12-18T00:24:42Z — `ai:awaiting-approval, ai:engine-claude` — plan held by the WIP cap ("13 … (cap 5)") — previous plan "WIP cap counts lease waiters and needs-human PRs"
  - Evidence: hold comment at 2026-12-18T00:05:56Z.
- https://github.com/shubhodeep1/coding-workflows/issues/11465 — blocked since 2026-12-18T00:24:45Z — `ai:awaiting-approval, ai:engine-claude` — plan held by the WIP cap ("13 … (cap 5)") — previous plan "WIP cap counts lease waiters and needs-human PRs"
  - Evidence: hold comment at 2026-12-18T00:15:45Z. This issue is the fix for `origin_unverified` holds such as #10830 and #11279.
- https://github.com/shubhodeep1/coding-workflows/issues/11470 — blocked since 2026-12-18T03:25:51Z — `ai:awaiting-approval, ai:workflow-heal` — the plan needs `scripts/review_sandbox/Dockerfile` and `scripts/prepush_test_gate_run.sh`, which are outside the heal scope (`heal_scope_plan_out_of_scope`, a designed hold in `scripts/files_touched_scope_guard.py:2364-2367`), and it was then held by the WIP cap — https://github.com/shubhodeep1/coding-workflows/issues/11470
  - Evidence: marker `ai:automation-path-plan-hold:v1 issue=11470 reason=heal_scope_plan_out_of_scope`, then a WIP-cap hold at 03:25Z. Unblocking needs a maintainer to post `/reclarify`, or the fix made as an ordinary issue.
- private:0219c49d#19 — blocked since 2026-12-18T00:43:28Z — `stalled_pipeline:ai:operator-step` — operator-step tracker issue latched as stalled — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
  - Evidence: latch only; private metadata.
- private:97b772f2#6761 — blocked since 2026-12-18T00:31:28Z — `stalled_pipeline:ai:auto-heal-source` — auto-heal source issue latched as stalled — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
  - Evidence: latch only.
- private:97b772f2#6789 — blocked since 2026-12-17T13:47:38Z — `stalled_pipeline:ai:auto-heal-source` — auto-heal source issue latched as stalled — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
  - Evidence: latch only.
- private:97b772f2#6817 — blocked since 2026-12-18T00:32:40Z — `stalled_pipeline:ai:auto-heal-source` — auto-heal source issue latched as stalled — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
  - Evidence: latch only.

Known blocked items (no new diagnosis):
- private:d358a171#18 — blocked since 2026-02-03T20:39:12Z (319 days) — `stalled_pr:conflict` — PR conflicting with its base for over 10 months — observation
- private:64eb8aad#316 — blocked since 2026-12-13T08:18:17Z (6 days) — `stalled_pipeline:ai:security-audit` — security-audit tracker latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:64eb8aad#326 — blocked since 2026-12-17T00:41:40Z (2 days) — `stalled_pipeline:ai:operator-step` — operator-step tracker latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:64eb8aad#744 — blocked since 2026-11-24T02:39:21Z (25 days) — `stalled_pipeline:ai:operator-step` — operator-step tracker latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:64eb8aad#839 — blocked since 2026-12-07T01:55:50Z (12 days) — `stalled_pipeline:ai:plan-autopilot` — waiting on an owner plan decision — observation
- private:64eb8aad#841 — blocked since 2026-12-07T07:57:28Z (12 days) — `stalled_pipeline:ai:plan-decision` — waiting on an owner plan decision — observation
- private:64eb8aad#842 — blocked since 2026-12-07T07:59:19Z (12 days) — `stalled_pipeline:ai:plan-decision` — waiting on an owner plan decision — observation
- private:64eb8aad#843 — blocked since 2026-12-07T09:25:29Z (12 days) — `stalled_pipeline:ai:plan-decision` — waiting on an owner plan decision — observation
- private:64eb8aad#844 — blocked since 2026-12-07T09:25:29Z (12 days) — `stalled_pipeline:ai:plan-decision` — waiting on an owner plan decision — observation
- private:1e3b8be2#482 — blocked since 2026-12-13T08:09:10Z (6 days) — `stalled_pipeline:ai:security-audit` — security-audit tracker latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- https://github.com/shubhodeep1/coding-workflows/issues/3576 — blocked since 2026-11-29T05:37:33Z (20 days) — `label:ai:needs-human` — security-audit tracker carrying `ai:needs-human` — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- https://github.com/shubhodeep1/coding-workflows/issues/3577 — blocked since 2026-12-14T09:33:51Z (5 days) — `stalled_pipeline:ai:retro` — weekly retro tracker latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- https://github.com/shubhodeep1/coding-workflows/issues/10453 — blocked since 2026-12-09T01:53:09Z (10 days) — `label:ai:needs-human` — orchestrator tracking issue; the owner resolved the final-PR conflicts and posted `/judge_resume --reset-recovery` on 12-19, so recovery is in progress — observation
- https://github.com/shubhodeep1/coding-workflows/issues/10830 — blocked since 2026-12-07T04:55:33Z (12 days) — `stalled_pipeline:ai:awaiting-approval` — automation-path hold `origin_unverified` on a review-blocked follow-up with an empty parent — https://github.com/shubhodeep1/coding-workflows/issues/11465
- https://github.com/shubhodeep1/coding-workflows/issues/11003 — blocked since 2026-12-12T10:26:59Z (7 days) — `label:ai:needs-human` — its PR #11008 is waiting in the merge-lease queue — https://github.com/shubhodeep1/coding-workflows/issues/11331
- https://github.com/shubhodeep1/coding-workflows/issues/11040 — blocked since 2026-12-10T03:48:19Z (9 days) — `stalled_pipeline:ai:clarification,ai:engine-claude` — stalled in clarification, waiting on #10808 with no parked dependency marker in the evidence — observation
- https://github.com/shubhodeep1/coding-workflows/issues/11076 — blocked since 2026-12-10T17:25:21Z (9 days) — `stalled_pipeline:ai:engine-claude` — no phase label left after `/approved`, so no stage picks it up — https://github.com/shubhodeep1/coding-workflows/issues/11339
- https://github.com/shubhodeep1/coding-workflows/issues/11079 — blocked since 2026-12-14T21:32:29Z (4 days) — `stalled_pipeline:ai:awaiting-approval,ai:engine-claude` — WIP-cap hold ("35 … (cap 5)") — previous plan "WIP cap counts lease waiters and needs-human PRs"
- https://github.com/shubhodeep1/coding-workflows/issues/11118 — blocked since 2026-12-14T21:32:41Z (4 days) — `stalled_pipeline:ai:awaiting-approval,ai:workflow-heal` — `heal_scope_plan_out_of_scope`, then a WIP-cap hold — https://github.com/shubhodeep1/coding-workflows/issues/11118
- https://github.com/shubhodeep1/coding-workflows/issues/11167 — blocked since 2026-12-13T13:28:06Z (6 days) — `label:ai:needs-human` — escalated after lease starvation; its PR #11175 now fails final CI — https://github.com/shubhodeep1/coding-workflows/issues/11331
- https://github.com/shubhodeep1/coding-workflows/issues/11207 — blocked since 2026-12-14T06:02:21Z (5 days) — `stalled_pipeline:ai:awaiting-approval,ai:workflow-heal` — WIP-cap hold despite the owner's `/approved` on 12-12 — previous plan "WIP cap counts lease waiters and needs-human PRs"
- https://github.com/shubhodeep1/coding-workflows/issues/11239 — blocked since 2026-12-15T09:59:36Z (4 days) — `label:ai:needs-human` — green PR #11240 never got final CI while waiting for the lease — https://github.com/shubhodeep1/coding-workflows/issues/11331
- https://github.com/shubhodeep1/coding-workflows/issues/11264 — blocked since 2026-12-17T04:36:56Z (2 days) — `label:ai:needs-human` — green PR #11271 never got final CI while waiting for the lease — https://github.com/shubhodeep1/coding-workflows/issues/11331
- https://github.com/shubhodeep1/coding-workflows/issues/11279 — blocked since 2026-12-14T12:43:24Z (5 days) — `stalled_pipeline:ai:awaiting-approval` — `origin_unverified` hold still in place after the owner's `/approved` — https://github.com/shubhodeep1/coding-workflows/issues/11465
- https://github.com/shubhodeep1/coding-workflows/issues/11296 — blocked since 2026-12-15T16:54:19Z (3 days) — `label:ai:needs-human` — phase PR #11297 conflicts and its integration branch is red — https://github.com/shubhodeep1/coding-workflows/issues/11340
- https://github.com/shubhodeep1/coding-workflows/pull/11297 — blocked since 2026-12-15T14:15:22Z (3 days) — `stalled_pr:conflict` — conflicting with the red `orchestrator/project-10453` branch — https://github.com/shubhodeep1/coding-workflows/issues/11340
- https://github.com/shubhodeep1/coding-workflows/issues/11298 — blocked since 2026-12-14T23:17:17Z (4 days) — `stalled_pipeline:ai:awaiting-approval,ai:engine-claude` — WIP-cap hold — previous plan "WIP cap counts lease waiters and needs-human PRs"
- https://github.com/shubhodeep1/coding-workflows/issues/11310 — blocked since 2026-12-15T03:29:15Z (4 days) — `stalled_pipeline:ai:awaiting-approval,ai:engine-claude` — WIP-cap hold — previous plan "WIP cap counts lease waiters and needs-human PRs"
- https://github.com/shubhodeep1/coding-workflows/issues/11311 — blocked since 2026-12-15T03:29:16Z (4 days) — `stalled_pipeline:ai:awaiting-approval,ai:engine-claude` — WIP-cap hold — previous plan "WIP cap counts lease waiters and needs-human PRs"
- https://github.com/shubhodeep1/coding-workflows/issues/11312 — blocked since 2026-12-15T03:29:18Z (4 days) — `stalled_pipeline:ai:awaiting-approval,ai:engine-claude` — WIP-cap hold — previous plan "WIP cap counts lease waiters and needs-human PRs"
- https://github.com/shubhodeep1/coding-workflows/issues/11319 — blocked since 2026-12-15T04:45:48Z (4 days) — `stalled_pipeline:ai:awaiting-approval,ai:engine-claude` — WIP-cap hold — previous plan "WIP cap counts lease waiters and needs-human PRs"
- https://github.com/shubhodeep1/coding-workflows/issues/11323 — blocked since 2026-12-15T05:34:56Z (4 days) — `stalled_pipeline:ai:awaiting-approval,ai:engine-claude` — WIP-cap hold — previous plan "WIP cap counts lease waiters and needs-human PRs"
- https://github.com/shubhodeep1/coding-workflows/issues/11331 — blocked since 2026-12-18T04:57:04Z (1 day) — `label:ai:needs-human` — the lease merge-on-grant fix is itself review-blocked and needs a person — https://github.com/shubhodeep1/coding-workflows/issues/11331
- https://github.com/shubhodeep1/coding-workflows/issues/11334 — blocked since 2026-12-15T09:12:09Z (4 days) — `stalled_pipeline:ai:awaiting-approval,ai:ci-budget` — WIP-cap hold — previous plan "WIP cap counts lease waiters and needs-human PRs"
- https://github.com/shubhodeep1/coding-workflows/issues/11335 — blocked since 2026-12-15T10:22:27Z (4 days) — `stalled_pipeline:ai:awaiting-approval,ai:engine-claude` — WIP-cap hold — previous plan "WIP cap counts lease waiters and needs-human PRs"
- https://github.com/shubhodeep1/coding-workflows/issues/11336 — blocked since 2026-12-15T14:29:24Z (4 days) — `stalled_pipeline:ai:awaiting-approval,ai:engine-claude` — WIP-cap hold — previous plan "WIP cap counts lease waiters and needs-human PRs"
- https://github.com/shubhodeep1/coding-workflows/issues/11339 — blocked since 2026-12-15T16:20:36Z (3 days) — `stalled_pipeline:ai:awaiting-approval,ai:engine-claude` — WIP-cap hold — previous plan "WIP cap counts lease waiters and needs-human PRs"
- https://github.com/shubhodeep1/coding-workflows/issues/11340 — blocked since 2026-12-15T17:33:00Z (3 days) — `stalled_pipeline:ai:awaiting-approval,ai:engine-claude` — WIP-cap hold — previous plan "WIP cap counts lease waiters and needs-human PRs"
- https://github.com/shubhodeep1/coding-workflows/issues/11344 — blocked since 2026-12-16T01:05:25Z (3 days) — `stalled_pipeline:ai:awaiting-approval,ai:engine-claude` — WIP-cap hold — previous plan "WIP cap counts lease waiters and needs-human PRs"
- https://github.com/shubhodeep1/coding-workflows/issues/11348 — blocked since 2026-12-16T03:02:32Z (3 days) — `stalled_pipeline:ai:awaiting-approval` — WIP-cap hold — previous plan "WIP cap counts lease waiters and needs-human PRs"
- https://github.com/shubhodeep1/coding-workflows/issues/11356 — blocked since 2026-12-16T04:51:51Z (3 days) — `stalled_pipeline:ai:awaiting-approval,ai:engine-claude` — WIP-cap hold — previous plan "WIP cap counts lease waiters and needs-human PRs"
- https://github.com/shubhodeep1/coding-workflows/issues/11369 — blocked since 2026-12-16T06:38:12Z (3 days) — `stalled_pipeline:ai:awaiting-approval,ai:engine-claude` — WIP-cap hold — previous plan "WIP cap counts lease waiters and needs-human PRs"
- https://github.com/shubhodeep1/coding-workflows/issues/11394 — blocked since 2026-12-16T13:27:23Z (2 days) — `stalled_pipeline:ai:awaiting-approval,ai:engine-claude` — WIP-cap hold — previous plan "WIP cap counts lease waiters and needs-human PRs"
- https://github.com/shubhodeep1/coding-workflows/issues/11398 — blocked since 2026-12-16T14:05:16Z (2 days) — `stalled_pipeline:ai:awaiting-approval,ai:engine-claude` — WIP-cap hold — previous plan "WIP cap counts lease waiters and needs-human PRs"
- https://github.com/shubhodeep1/coding-workflows/issues/11403 — blocked since 2026-12-17T05:33:41Z (2 days) — `stalled_pipeline:ai:awaiting-approval` — WIP-cap hold — previous plan "WIP cap counts lease waiters and needs-human PRs"
- https://github.com/shubhodeep1/coding-workflows/issues/11411 — blocked since 2026-12-16T16:33:19Z (3 days) — `stalled_pipeline:ai:awaiting-approval` — WIP-cap hold — previous plan "WIP cap counts lease waiters and needs-human PRs"
- private:aa1bda27#9 — blocked since 2026-11-22T03:19:35Z (27 days) — `stalled_pipeline:ai:operator-step` — operator-step tracker latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:aa1bda27#16 — blocked since 2026-12-14T09:37:06Z (5 days) — `stalled_pipeline:ai:retro` — retro tracker latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:aa1bda27#20 — blocked since 2026-12-13T08:07:41Z (6 days) — `stalled_pipeline:ai:security-audit` — security-audit tracker latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:aa1bda27#54 — blocked since 2026-12-14T03:55:42Z (5 days) — `stalled_pipeline:ai:operator-step` — operator-step tracker latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:ff011075#640 — blocked since 2026-12-13T08:11:48Z (6 days) — `stalled_pipeline:ai:security-audit` — security-audit tracker latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:ff011075#1074 — blocked since 2026-12-17T02:40:44Z (2 days) — `stalled_pipeline:ai:plan-autopilot` — waiting on an owner plan decision — observation
- private:ff011075#1118 — blocked since 2026-12-15T00:20:21Z (4 days) — `stalled_pipeline:ai:awaiting-approval` — waiting for plan approval; the cause cannot be seen in private metadata — observation
- private:fa127352#38 — blocked since 2026-12-14T09:49:17Z (5 days) — `stalled_pipeline:ai:retro` — retro tracker latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:fa127352#41 — blocked since 2026-11-28T06:36:21Z (21 days) — `stalled_pipeline:ai:operator-step` — operator-step tracker latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:fa127352#50 — blocked since 2026-12-13T08:13:27Z (6 days) — `stalled_pipeline:ai:security-audit` — security-audit tracker latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:fa127352#79 — blocked since 2026-12-04T05:12:14Z (15 days) — `stalled_pipeline:ai:operator-step` — operator-step tracker latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:57126e9c#255 — blocked since 2026-12-13T08:12:10Z (6 days) — `stalled_pipeline:ai:security-audit` — security-audit tracker latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#4572 — blocked since 2026-12-13T08:10:44Z (6 days) — `stalled_pipeline:ai:security-audit` — security-audit tracker latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#5985 — blocked since 2026-12-15T23:06:01Z (3 days) — `stalled_pipeline:ai:operator-step` — operator-step tracker latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6065 — blocked since 2026-12-06T07:33:40Z (13 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6067 — blocked since 2026-12-06T18:39:02Z (12 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6077 — blocked since 2026-12-07T00:33:43Z (12 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6129 — blocked since 2026-12-07T15:19:48Z (11 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6136 — blocked since 2026-12-07T18:22:58Z (11 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6137 — blocked since 2026-12-08T02:27:42Z (11 days) — `label:ai:scope-blocked` — scope guard blocked it; detail not visible in private metadata — observation
- private:97b772f2#6161 — blocked since 2026-12-14T00:40:52Z (5 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6221 — blocked since 2026-12-12T09:45:54Z (7 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6244 — blocked since 2026-12-10T00:35:31Z (9 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6260 — blocked since 2026-12-09T15:34:09Z (9 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6273 — blocked since 2026-12-10T00:35:25Z (9 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6284 — blocked since 2026-12-11T00:38:41Z (8 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6285 — blocked since 2026-12-11T00:38:42Z (8 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6287 — blocked since 2026-12-11T00:38:43Z (8 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6288 — blocked since 2026-12-11T00:38:43Z (8 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6300 — blocked since 2026-12-10T03:52:17Z (9 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6307 — blocked since 2026-12-11T00:38:44Z (8 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6320 — blocked since 2026-12-11T00:38:46Z (8 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6324 — blocked since 2026-12-11T00:38:46Z (8 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6325 — blocked since 2026-12-10T06:43:18Z (9 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6328 — blocked since 2026-12-11T00:38:47Z (8 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6401 — blocked since 2026-12-11T11:28:11Z (7 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6407 — blocked since 2026-12-11T08:32:42Z (7 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6423 — blocked since 2026-12-11T12:22:39Z (7 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6424 — blocked since 2026-12-11T12:24:03Z (7 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6425 — blocked since 2026-12-11T13:25:44Z (7 days) — `stalled_pipeline:ai:awaiting-approval` — waiting for plan approval; the cause cannot be seen in private metadata — observation
- private:97b772f2#6464 — blocked since 2026-12-13T00:34:04Z (6 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6501 — blocked since 2026-12-12T14:37:17Z (6 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6511 — blocked since 2026-12-15T13:52:59Z (3 days) — `stalled_pipeline:ai:plan-autopilot` — waiting on an owner plan decision — observation
- private:97b772f2#6515 — blocked since 2026-12-15T13:52:50Z (3 days) — `stalled_pipeline:ai:plan-decision` — waiting on an owner plan decision — observation
- private:97b772f2#6540 — blocked since 2026-12-13T00:34:43Z (6 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6577 — blocked since 2026-12-13T18:13:16Z (5 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6589 — blocked since 2026-12-15T00:30:45Z (4 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6593 — blocked since 2026-12-14T01:45:31Z (5 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6722 — blocked since 2026-12-15T15:42:14Z (3 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6745 — blocked since 2026-12-16T08:35:02Z (2 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6751 — blocked since 2026-12-16T11:34:43Z (2 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"
- private:97b772f2#6778 — blocked since 2026-12-17T05:41:07Z (2 days) — `stalled_pipeline:ai:auto-heal-source` — auto-heal source latched — previous plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled"

## Fix Plans

### AUD-001: The checkout-failure classifier does not recognise connection or TLS failures, so a final CI that failed in `git fetch` is handed back to review instead of re-run
- **Root cause:** `classify-run` returns `checkout_fetch`, which makes the final-CI path re-run the job instead of handing it back (`scripts/review_final_ci_failed.sh:297-317`), only when two rules both hold (`scripts/ci_cancelled_rerun.py:512-516`):
  - every annotation fully matches one of the listed forms in `CHECKOUT_FETCH_MESSAGES` (`:228-235`);
  - at least one matches a form in `CHECKOUT_FETCH_STRONG` (`:238-242`).

  The listed forms cover `RPC failed; HTTP (408|429|5xx) …`, `unexpected disconnect`, `remote end hung up`, `early EOF` and `expected 'packfile'`. They do not cover these forms:
  - `fatal: unable to access 'https://github.com/<repo>/': Failed to connect to github.com port 443 …`
  - `error: RPC failed; curl 56 GnuTLS recv error (-110) …` (no HTTP code)
  - `fatal: protocol error: bad pack header`

  Any of these makes the whole job "not a checkout failure", so the run is treated as the PR's own failure.
- **Evidence:**
  - https://github.com/shubhodeep1/coding-workflows/issues/11417: the log tail of PR #11471's final CI run 50357557964 shows exactly these three lines, followed by `git … exit code 128`. Four `retrigger_review` rounds and a `needs-human` escalation followed.
  - https://github.com/shubhodeep1/coding-workflows/issues/11502: `tests-system-python (25)` failed at `Checkout repository` in CI run 50276914214 for the same reason.
  - The annotation text is inferred from the `##[error]` log lines; whether GitHub strips the `fatal:`/`error:` prefix should be checked against a stored annotation fixture.
- **Change:** `scripts/ci_cancelled_rerun.py:224-242`:
  - Add fully anchored forms for `(fatal: )?unable to access 'https://github\.com/[^']+/': (Failed to connect to github\.com port 443 .*|Could not resolve host: github\.com|.*TLS.*)`, `(error: )?RPC failed; curl \d+ .*` and `(fatal: )?protocol error: bad pack header`.
  - Count the first two as strong.
  - Add optional `fatal: ` / `error: ` prefixes to the existing forms if annotations carry them.
  - Keep the rule that every message must match, so a real test failure in the same job still blocks the classification.
  - The step-scope rule (`CHECKOUT_STEP_NAME` / `CHECKOUT_STEP_PREFIX`, `:243-244`) stays unchanged.
- **Tests:** in `tests/test_ci_cancelled_rerun.py`:
  - a job with the #11417 annotation set classifies as `checkout_fetch`;
  - the same set plus `FAILED tests/...` does not;
  - a bare `exit code 128` alone still does not.
- **Expected saving:** one `needs-human` escalation and about 3–4 stall-judge rounds per network-blipped final CI. On #11417 the issue sat about 9 h, from the final-CI failure at 19:57Z to the 02:59Z escalation.
- **Risk:** low. The re-run path is bounded by the existing per-head re-run caps in `classify-run`. A pattern that is too broad could re-run a real fetch-time defect once.
- **Existing tracking:** none found.

### AUD-002: Stall recovery's `retrigger_review` starts no run on an approved head whose final CI failed, and `escalate_human` is turned back into that no-op
- **Root cause:**
  - When the stall judge picks `retrigger_review` for an `ai:done` issue whose PR head is approved and whose final CI failed, no review run starts. The head is unchanged, and the review gate's same-head skips (`clean_same_head`, `scripts/review_autofix_step_evaluate_gate.sh:1149-1153`; terminal same-head, `:454-469`) let only a trusted `ai:final-ci-failed:v1` hand-back marker re-arm one review (`:454-458`).
  - The judges report no new review run in `recent_review_workflow_outcomes`. The standalone arm in `scripts/orchestrate_poll_process.sh` (`_stall_route_open_impl_pr`, `_dispatch_review_for_conflicts`, `_has_active_autofix_run`) is not in this checkout, so whether the skip happens in the poller (dedup or settling) or in the gate is unverified.
  - Separately, `resolve_effective_stall_recovery_action` (`scripts/orchestrate_lib.py:2601-2602`) replaces every `escalate_human` with the phase ladder's fallback, `retrigger_review` for `ai:done`, unless terminalization is on. Each item therefore spends one more judge round (about 2 h) on the same no-op before the `MAX_JUDGE_REPLAY=2` backstop honours the escalation.
- **Evidence:**
  - https://github.com/shubhodeep1/coding-workflows/issues/11292: attempt 10 at 01:21Z (`retrigger_review`) started nothing; attempt 10 at 01:37Z was "Decision (judge): escalate_human / Decision (effective): retrigger_review"; escalation came at 03:44Z.
  - https://github.com/shubhodeep1/coding-workflows/issues/11417: `retrigger_review` at 22:01, 22:19 and 22:39, plus a downgraded escalation at 00:42, all with no new review run after 50273682449.
  - https://github.com/shubhodeep1/coding-workflows/issues/11447: a `retrigger_review` at 16:33 with no run, then a downgraded escalation at 18:48.
- **Change:**
  1. In `scripts/orchestrate_lib.py:2578-2603`, add an optional parameter, for example `last_effective_action_noop: bool = False`, with a name that does not collide with existing ones. When it is true and the candidate is `escalate_human` whose fallback equals the last effective action, honour `escalate_human`. All callers keep the default, so behaviour is unchanged until the poller passes it.
  2. In the poller's standalone `retrigger_review` arm (`scripts/orchestrate_poll_process.sh`):
     - When the linked PR's final CI on the current head ended in `failure` and no `ai:final-ci-failed:v1` marker exists for that head, run the existing final-CI failed hand-back (`scripts/review_final_ci_failed.sh`) for that run id instead of a plain review dispatch. That path classifies infra failures (AUD-001) and posts the marker the gate needs.
     - Log `STALL_RETRIGGER_REVIEW outcome=<dispatched|final_ci_handback|skipped> reason=<…>` in the existing skip-log format (#11452 / `tests/test_stall_retrigger_review_skip_log.py`).
     - Record in the stall state whether the last action started a run, so step 1 has its input.
- **Tests:**
  - `tests/test_orchestrate_lib.py`: an escalation after a no-op `retrigger_review` is honoured; the default path is unchanged.
  - `tests/test_stall_retrigger_review_skip_log.py`: an `ai:done` issue with a failed final CI on an approved head routes to `final_ci_handback` and logs it.
- **Expected saving:** about 2–4 judge rounds (4–8 h of stall time and the judge tokens) per item. Three `ai:priority` items hit this in this window.
- **Risk:** medium. Honouring an escalation earlier sends items to a person sooner. Mitigate by honouring it only when the last action provably started nothing (same head, no newer review run).
- **Existing tracking:** https://github.com/shubhodeep1/coding-workflows/issues/11452 covers the related case of a failed non-review check under a clean same-head skip; it is itself held by the WIP cap. Earlier stall judges cite a 2026-12-13 audit plan for lease waiters, which does not cover failed final CI.

### AUD-003: The release CI gate lists cancelled jobs as failed jobs, so a release refused only because pushes cancelled each other's CI is filed as a workflow-defect heal
- **Root cause:** `_rcg_failed_jobs` in `scripts/release_ci_gate.sh:276` treats `cancelled` like `failure` and `timed_out` (`FAILED = {"failure", "timed_out", "cancelled"}`), and `:361-374` prints them all as one `failed_jobs=` list. The gate is right not to release on a cancelled run (security audit #6532). The problem is that the heal intake cannot tell "cancelled by a superseding push" from a real failure, so it files a `workflow-defect` heal with no job log to read.
- **Evidence:**
  - https://github.com/shubhodeep1/coding-workflows/issues/11454: `RELEASE_CI_GATE outcome=fail … failed_jobs=tests-system-python__22_`. The job (154251969342) was cancelled because four pushes to `stable` cancelled each other's CI. The issue was held for 2 days on a counterfactual and closed by a person as "nothing in the gate is wrong".
- **Change:**
  - `scripts/release_ci_gate.sh:361-374`: keep the `failed_jobs=` line unchanged (log keys are contractual, §10). Add a second line, `cancelled_jobs=<names>`, listing the subset whose conclusion is `cancelled`, plus `cancelled_only=true` when every listed job was cancelled.
  - In the heal intake's release-gate routing (`scripts/workflow_failure_heal.py` / `scripts/workflow_failure_heal_intake.sh`, which parse the gate log; exact lines not confirmed in this read), treat `cancelled_only=true` as transient. Re-dispatch CI on the stable tip once, or skip filing with a logged `WORKFLOW_HEAL outcome=skip reason=release_ci_cancelled_only`, instead of opening a heal.
  - The previous plan "release CI gate names the failing CI job but not its run or job id" adds the run and job ids; implement the two together.
- **Tests:**
  - `tests/test_release_ci_gate.py`: a suite with one cancelled and no failed job prints `cancelled_jobs=` and `cancelled_only=true`; a mixed suite does not print `cancelled_only`.
  - Heal-intake test: `cancelled_only=true` files no heal.
- **Expected saving:** one unplannable heal issue, a counterfactual hold and a person's investigation per cancelled-CI release refusal. Pushes to `stable` in bursts (runner-scaler hotfixes) make this recurring.
- **Risk:** low. The release decision itself is unchanged; only heal routing changes.
- **Existing tracking:** the previous report's plan "release CI gate names the failing CI job but not its run or job id" is related but does not cover cancellation.

### AUD-004: The unblock judge's `accept_with_followup` opens a new follow-up even when the PR already has an open review-findings follow-up
- **Root cause:** `scripts/unblock_actions.py:2694-2705` always emits a `create_issue` op titled `Follow-up to #<item>: …`. The review loop already keeps one deduplicated issue per PR for findings the editor cannot reach. It is found by the marker `<!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr=<n> -->`, as `scripts/review_apply_fixes.sh:1216` does, and `scripts/plan_nothing_to_implement_verify.sh:325` and `scripts/orphan_fixup_close.py:87` also read it. The judge's instructions even said not to duplicate it, but nothing enforces that.
- **Evidence:** https://github.com/shubhodeep1/coding-workflows/issues/11361 duplicates https://github.com/shubhodeep1/coding-workflows/issues/11289. Both had the same scope (live `.claude/settings.json` wiring for #11286), both were parked on the same dependency, and both closed within 2 minutes.
- **Change:** `scripts/unblock_actions.py:2694-2705`, `kind == "pr"` only:
  - When the context already lists an open issue carrying `AI_REVIEW_UNREACHABLE_FOLLOWUP pr=<item>`, emit a `comment` op on that issue with the judge's instructions instead of `create_issue`, and log `outcome=followup_merged_into_existing`.
  - Feed the listing from the context build in `scripts/unblock_judge.sh`. Reuse an existing issue listing if one is present (§14); otherwise one search call per `accept_with_followup` verdict, which is rare.
  - If the listing fails, create the issue as today (fail open).
- **Tests:** `tests/test_unblock_actions.py`:
  - an existing unreachable-findings issue produces a comment op and no `create_issue`;
  - no existing issue, or a failed listing, keeps `create_issue`.
- **Expected saving:** one duplicate issue per affected PR, plus its clarify, plan and dependency-wait cycle.
- **Risk:** low. It only changes where the follow-up text lands.
- **Existing tracking:** none found.

### AUD-005: The unblock judge prompt steers evidence-only blocks to a code-change `operator_step`, which creates a fix-up nobody can implement
- **Root cause:** `prompts/mode-judge-unblock.txt:23` tells the judge, when nothing on the menu fits, to pick "`operator_step` with an `_UNSET_OPERATOR_STEP` placeholder". Line 40 applies the same rule to missing credentials. The `no_code_change` field (`:62`) exists, but the prompt does not say to use it when the only missing input is evidence (a log line or run URL) rather than a configuration value. The result is a fix-up issue that asks for a gated code change which cannot be written until the evidence arrives.
- **Evidence:** https://github.com/shubhodeep1/coding-workflows/issues/11143, created 12-11 for #11117. Its body reads "Do not change any code until a comment on #11117 supplies the ::error::DEEP_VERIFY_FAILED … line". Clarify escalated on the same day ("missing: … the exact ... line"). It sat `ai:blocked` until it was closed by hand with #11117 on 12-19.
- **Change:**
  - `prompts/mode-judge-unblock.txt` lines 23, 40 and 62, and the matching `prompts/_templates/mode-judge-unblock.txt` (regenerate per the template convention): when the only missing input is evidence from a future or past run, choose `wait` (when a detectable condition exists) or `operator_step` with `no_code_change: true` and `operator_instructions` naming the evidence. Never choose a placeholder-gated code fix-up.
  - Optionally add a deterministic check in `scripts/unblock_actions.py` (`operator_step` branch): instructions that begin "Do not change any code until" with `no_code_change` false are refused with a logged `reason=operator_step_evidence_only`.
- **Tests:** the existing unblock-judge prompt contract test (`tests/test_unblock_judge.py`) asserts the new rule text. `tests/test_unblock_actions.py` covers the optional check.
- **Expected saving:** one blocked fix-up issue per evidence-wait item, plus its clarify run and escalation. #11143 held a blocked issue for 8 days.
- **Risk:** low. It is a prompt change plus an optional refusal that falls back to today's path.
- **Existing tracking:** none found. #11117's closing comment says the `workflow_run` hold that waited on `main` for a `stable`-only workflow is "tracked in a separate issue" (number not given).

### AUD-006: Tier-1 `duplicate_title` flags an issue and its own PR, and compares heal issues against hash-only state peers without their heal identity
- **Root cause:** in `scripts/issue_pr_audit.py`:
  - State peers loaded from `recent_titles` (`recent_title_peers`, `:674-683`, merged in at `:1342-1344`) carry only `<created>|<number>|<title hash>`. Lines `:867-869` therefore compare title hashes before the heal-identity branch (`:870-871`), so a heal issue with a generic title ("Workflow heal: CI failed on main", "… Test & Mark Stable Release failed on stable") is flagged against any same-titled heal of the past 7 days, whatever its fingerprint or root.
  - The plain title branch (`:873-881`) also flags a person-filed issue and the PR that implements it under the same title (`Refs #N`).
- **Evidence (missed or false signals in this window's sample):**
  - https://github.com/shubhodeep1/coding-workflows/issues/11508 and https://github.com/shubhodeep1/coding-workflows/pull/11509: the PR body says `Refs #11508`.
  - https://github.com/shubhodeep1/coding-workflows/issues/11454 (fingerprint 743245…) and https://github.com/shubhodeep1/coding-workflows/issues/11500 (root 4616698…): both carry a generic heal title. Which peer matched each is not in the audit data, so the state-peer path is the likely but unconfirmed trigger.
- **Change:**
  1. `scripts/issue_pr_audit.py:686-697` (`next_recent_titles`) and the `RECENT_TITLE_RE` parser: append an optional fourth field holding a 12-char hash of the trusted heal identity (fingerprint or red-main group). Keep reading 3-field rows; old rows have no identity.
  2. `:867-869`: when the item has a heal identity and the state peer has one, compare identities; when the peer has none, skip it (no flag).
  3. In the title branch (`:873`), skip a pair where one side is a PR whose body links the other (`(Refs|Closes|Fixes|Resolves) #<n>`) or whose head ref is `ai/issue-<n>`. Use only fields already read: no new API call (§14).
- **Tests:** `tests/test_issue_pr_audit.py`:
  - an issue plus a `Refs`-linked PR with the same title is not flagged;
  - two heal issues with the same title and different fingerprints, one only in state, are not flagged;
  - same fingerprint is still flagged;
  - an old 3-field state row still parses.
- **Expected saving:** about 3–4 false `duplicate_title` deep reviews per daily audit (4 of 21 coding-workflows flags here: #11454, #11500, #11508, #11509).
- **Risk:** low. It is advisory signal logic. A heal pair with different fingerprints but a true duplicate cause (like #11493 and #11292) is caught by the heal-side grouping plan, not by this title rule.
- **Existing tracking:** the previous report's plan "tier-1 audit rules latch tracker and auto-heal-source issues as stalled" is a different rule. Earlier heal and forward-merge title exceptions came from #11214.

## Observations
- Interactive watchdog closes:
  - #11493 was closed as "already fixed" by a session that looked only at the runner-boot failure, although the issue body also listed the unblock-scan failure. The same test came back as #11502 the same day.
  - #11505 was correctly closed as a duplicate of #11504.

  Both are operator actions, not shipped automation. Grouping heals for scheduled CI runs (previous plan "red-main heal grouping only covers push runs of ci.yml") would have kept both from being filed.
- Duplicate fix PRs for one red-main test: #11469 (for #11292), #11503 (for #11502) and the candidate #11450 all target `_run_poller` environment isolation in `tests/test_orchestrate_poll_process.py`. A person should keep one and close the others; the heal-grouping plan above prevents the next set.
- #11505: the heal's automated diagnosis failed ("codex exited non-zero"), so the issue was filed `inconclusive` with only a raw log tail. It is a single instance, so there is no plan; watch for recurrence.
- private:64eb8aad#849 (18k-line PR, 0 reviews, failing checks), private:d358a171#18 (conflicting since February), and the private `ai:plan-decision`/`ai:plan-autopilot`/`ai:awaiting-approval`/`ai:scope-blocked` items: private metadata only, so no cause can be named here.
- #11322: the implementation PR's state is not in the evidence. It most likely sits in the lease or final-CI queue (#11331 family).
- #11117: its `workflow_run` hold waited for a run on `main` for a workflow that runs only on `stable`. The closing comment says the lasting fix is tracked separately (issue number not given).
- `scripts/orchestrate_poll_process.sh` is missing from this audit checkout, as another run in the window also reported. Plans that touch the poller (AUD-002) give function names, not verified line ranges.

## Clean Items
Clean item counts from the audit data:
- ai_implement_pr_clean: 21
- auto_update_workflows_c4b4d6c63525_pr_clean: 1
- generated_chore_clean: 3
- human_issue_clean: 21
- human_pr_clean: 6
- orchestrator_issue_clean: 7
- release_gate_fixture_clean: 9
- workflow_heal_shubhodeep1_issue_clean: 2

Sample verdicts:
- https://github.com/shubhodeep1/coding-workflows/pull/11482 — clean: gate pass, acceptance met, merged in about 3 h.
- https://github.com/shubhodeep1/coding-workflows/issues/11491 — clean: E2E orchestrator smoke fixture closed by cleanup.
- https://github.com/shubhodeep1/coding-workflows/issues/11492 — clean: E2E clarify-negative fixture; clarify asked questions as designed.
- https://github.com/shubhodeep1/coding-workflows/pull/11468 — clean: merged with CI green while `ai:acceptance-unmet` was set and the acceptance rows read "not run". That label is advisory by design (previous plan "stall judges treat the advisory ai:acceptance-unmet label as a merge blocker").
- https://github.com/shubhodeep1/coding-workflows/issues/11495 — clean for now: held first by the red-base hold (#11292), then by the WIP cap ("20 … (cap 5)"). It will latch as blocked under the previous plan "WIP cap counts lease waiters and needs-human PRs" if it stays held.
- https://github.com/shubhodeep1/coding-workflows/pull/11499 — clean for now: watchdog fix for #11500, rollup FAILURE about 12 h after opening, in review.
- https://github.com/shubhodeep1/coding-workflows/issues/11518 — clean for now: orchestrator phase P3, plan held by the WIP cap ("19 … (cap 5)").
- https://github.com/shubhodeep1/coding-workflows/issues/11515 — clean: auto-decided, planned, owner `/approved` past the red-base hold, now implementing.
- private:64eb8aad#930 — clean (metadata only).
- private:97b772f2#6826 — clean (metadata only).
- Tier-1 rule check on the sample: the only gaps found are the `duplicate_title` false alarms planned in AUD-006. No sampled item hid an unflagged unnecessary or wrongly resolved item.

Reviewed — no issue:
- https://github.com/shubhodeep1/coding-workflows/issues/11481 — generation 2 heal of the nightly runner-image canary; needed, fixed by PR #11484 (c1e70aad). `duplicate_title` is its own lineage.
- https://github.com/shubhodeep1/coding-workflows/issues/11500 — open generation 2 release-gate heal; needed. Phase 7 timeout cause is fixed by PR #11499 (watchdog). `duplicate_title` is its lineage (#11380); see AUD-006.
- https://github.com/shubhodeep1/coding-workflows/issues/11156 — CI budget for leg 14; delivered by #11158/#11233 (as #11417 records) and closed by `close_merged_issues_sweep`. `reopened`/`label_churn` came from the lease-wait escalation.
- https://github.com/shubhodeep1/coding-workflows/pull/11269 — merge-lease idle fix; merged green. `long_cycle` was lease starvation (#11331).
- https://github.com/shubhodeep1/coding-workflows/issues/11263 — closed by merge of PR #11269. `long_cycle` as above.
- https://github.com/shubhodeep1/coding-workflows/issues/10611 — CI triage closed `not_planned` as superseded: PR #10487 merged with `CI` green on its final head (marker `ai:plan-superseded:v1`).
- https://github.com/shubhodeep1/coding-workflows/pull/11467 — merged green after 2 reviews; `many_review_rounds` counts commits, not reviewer churn.
- https://github.com/shubhodeep1/coding-workflows/issues/11117 — needed follow-up; closed when deep verify was shown passing on runs 49182931432 and 50297419672. The long hold is noted under Observations.
- https://github.com/shubhodeep1/coding-workflows/pull/11381 — forward-merge of `stable` into `main`; needed for ancestry and merged as a merge commit. 9 reviews and 2 security passes on a zero-diff PR came from the `docs/INVENTORY.md` conflict (previous plan "every forward-merge conflicts on the hand-edited docs/INVENTORY.md").
- https://github.com/shubhodeep1/coding-workflows/pull/11286 — PR size guard; merged green after the watchdog fixed the `.claude/` finding the editor cannot reach. The review churn is tracked by #11344.
- https://github.com/shubhodeep1/coding-workflows/issues/11285 — closed by merge of PR #11286.
- https://github.com/shubhodeep1/coding-workflows/issues/11289 — review-findings follow-up for #11286; resumed after the dependency resolved and closed.
- https://github.com/shubhodeep1/coding-workflows/pull/11449 — merged green. The conflict-resolver churn is tracked by the open heal https://github.com/shubhodeep1/coding-workflows/issues/11470.
- https://github.com/shubhodeep1/coding-workflows/issues/11508 — owner-decided change, implemented in the owner's PR #11509. `duplicate_title` is a false alarm (AUD-006).
- https://github.com/shubhodeep1/coding-workflows/pull/11509 — implements #11508, final CI pending, clean security pass. `duplicate_title` is a false alarm (AUD-006).
- private:64eb8aad#903 — closed completed; `noop`/`long_cycle` cannot be confirmed from private metadata.
- private:97b772f2#6760 — closed completed; `duplicate_title` cannot be confirmed from metadata.
- private:97b772f2#6786 — closed completed; `duplicate_title` cannot be confirmed from metadata.
- private:97b772f2#6836 — open; `duplicate_title` cannot be confirmed from metadata.
- private:97b772f2#6767 — merged with rollup SUCCESS; `many_review_rounds` (7 commits, 7 reviews) with no failure signal.

## Metrics Appendix

- API calls: rest=130 graphql=12 failed=0
- Items in window: 100; flagged: 30; deep-reviewed: 30; blocked: 122
- Left out at the model input size cap: new blocked 0; flagged 0; clean sample 0; known blocked 0
- Open earlier audit report PRs (window re-read): 0
- engine rc: 0
- model attempt: 1
- model cost: unavailable
- model seconds: 534
- model tokens: unavailable
