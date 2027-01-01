<!-- issue-pr-audit: window_start=2026-12-28T06:22:04Z window_end=2026-12-29T06:21:00Z run=52460940750 repos=106 -->
## Executive Summary
- 106 repositories audited, 264 items in the window. 45 items were flagged and deep-reviewed: 14 in `shubhodeep1/coding-workflows` and 31 in private repositories. 10 items are blocked: 4 new, 5 actionable known, and 1 known with no new evidence.
- 2 issues were probably closed the wrong way. #12200 and #12242 were each closed as `completed` right after a partial-delivery PR merged (#12388, and the partial PR for #12242). This is the same cause as the previous audit's plan "A partially delivered issue can be closed as completed when its partial PR merges, losing the deferred items", so there is no new plan.
- 6 private issues closed as duplicates were unnecessary. Private items come with metadata only, so the automation that created them cannot be seen.
- New cause, AUD-001: the pre-push gate container gives every test unit and every baseline re-run one shared 512 MiB `/tmp`, and nothing cleans it between units. On PR #12437, baseline runs failed with "No usable temporary directory found", so whole test files were reported `baseline_names_unreadable` (unverified) instead of being compared.
- New cause, AUD-002: stall recovery keeps judging and re-triggering review on PRs held by the `.claude` live-copy release, which only a person can clear. On #12219, judge attempts 3 and 4 produced two more green heads before the owner posted `/release-claude-live`. PR #12285 (#12238) is still held.
- New tier-1 gap, AUD-003: a merged PR whose head checks are failing is not flagged. Sampled PR #12401 merged with rollup `FAILURE` and was not reviewed by tier-1.

## Coverage
- private:64eb8aad private pass: items=1 actions=1
- private:97b772f2 private pass: items=4 actions=4
- private:ff011075 private pass: items=1 actions=1
- shubhodeep1/coding-workflows: items 144, flagged 14, deep-reviewed 14, blocked 3, read failures 0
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
- private:64eb8aad: items 6, flagged 2, deep-reviewed 2, blocked 1, read failures 0
- private:1e3b8be2: items 1, flagged 1, deep-reviewed 1, blocked 0, read failures 0
- private:eebf006f: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:aa1bda27: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:f96a5f99: items 57, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:ff011075: items 1, flagged 1, deep-reviewed 1, blocked 1, read failures 0
- private:56b362ee: items 2, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:0219c49d: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- shubhodeep1/mailhub-site: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:fa127352: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:57126e9c: items 1, flagged 1, deep-reviewed 1, blocked 0, read failures 0
- private:d2870d93: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- private:97b772f2: items 52, flagged 26, deep-reviewed 26, blocked 4, read failures 0
- private:f9436282: items 0, flagged 0, deep-reviewed 0, blocked 0, read failures 0
- Coverage gaps: none. No repository had its cursor clamped, no listing was truncated and there were no read failures. Every repository reported `status=ok` with cursor 2026-12-28T06:22:04Z.
- Discovery: 131 repositories discovered, 106 audited, 25 skipped as archived, 0 excluded. `truncated_by_repo_cap=0`, so no repository was cut by the cap, and no fallback repository listing was reported.
- Open earlier audit report PRs: none, so this window re-reads no earlier report's window.
- Reading note: `scripts/orchestrate_poll_process.sh` is not in this read-only checkout. Claims about the poller's stall arm come from the stall-judge comments, not from lines read here.

## Unnecessary Items
- private:97b772f2#7176 — creator not visible (private, metadata only) via unknown automation — part of a burst of issues with the same title in one day — closed as `duplicate` of a peer opened in the same window — observation
- private:97b772f2#7178 — creator not visible (private, metadata only) via unknown automation — part of the same duplicate-title burst — closed as `duplicate` — observation
- private:97b772f2#7179 — creator not visible (private, metadata only) via unknown automation — part of the same duplicate-title burst — closed as `duplicate` — observation
- private:97b772f2#7180 — creator not visible (private, metadata only) via unknown automation — part of the same duplicate-title burst — closed as `duplicate` — observation
- private:97b772f2#7181 — creator not visible (private, metadata only) via unknown automation — part of the same duplicate-title burst — closed as `duplicate` — observation
- private:97b772f2#7182 — creator not visible (private, metadata only) via unknown automation — part of the same duplicate-title burst — closed as `duplicate` — observation

## Incorrectly Resolved Items
- https://github.com/shubhodeep1/coding-workflows/issues/12200 — creator shubhodeep1 via person — the issue should have stayed open after PR #12388 merged. That PR used `Refs`, carried `ai:partial-delivery:v1 issue=12200` and deferred 11 job reviews (release-check, lint, the heal-report jobs, forward-merge, sync-issue-status, the mark-stable sources, promote, intake, the heal-intake jobs, deliver-report and the heal report job) — instead it was closed as `completed` with `ai:merged` at 23:57:24Z, about 2 minutes after the merge at 23:55:07Z, and tier-1 `partial_delivery_closed` fired. No restart of the deferred items is visible — previous audit plan "A partially delivered issue can be closed as `completed` when its partial PR merges, losing the deferred items"
- https://github.com/shubhodeep1/coding-workflows/issues/12242 — creator shubhodeep1 via person (audit-fix filing) — the audit-fix issue should have stayed open for its deferred scope after its partial-delivery PR merged (the previous report's sample named PR #12346 as that partial delivery, using `Refs`) — instead it was closed as `completed` with `ai:merged` at 2026-12-28T11:31:12Z, and tier-1 `partial_delivery_closed` fired. Whether the deferred items (for example G5, the no-run watchdog scope note) were delivered elsewhere is not verified — previous audit plan "A partially delivered issue can be closed as `completed` when its partial PR merges, losing the deferred items"

## Blocked Items
- private:64eb8aad#1009 — blocked since 2026-12-27T06:36:27Z — stalled_pipeline:ai:plan-decision — the plan waits on a decision that needs a repository member; metadata only — observation
  - Latched for about 2 days; no plan text is available to tell whether the auto-answer of recommended options should have applied.
- https://github.com/shubhodeep1/coding-workflows/issues/12238 — blocked since 2026-12-28T20:53:29Z — ai:done, ai:engine-claude, ai:needs-human / label:ai:needs-human — the implementation PR #12285 is green but held by the `.claude` live-copy release, which needs a person — AUD-002
  - The issue is the root-cause fix for the `conflict_resolver_combined_unverified` heals, open heal https://github.com/shubhodeep1/coding-workflows/issues/12281, and for the `tests/test_orchestrate_poll_process.py` timeouts in this window's gate summaries (PRs #12329, #12340, #12388, #12304).
  - The issue carries `ai:needs-human` because of its PR. The hold comment (`scripts/pr_checks_lib.sh:7142-7149`) asks for the template copies to be pushed to `.claude/`, or for `/release-claude-live <sha12>` from a person.
- private:ff011075#1118 — blocked since 2026-12-27T14:40:28Z — stalled_pipeline:ai:awaiting-approval — a plan has waited about 2 days for an approval that stall recovery did not post, which points to a hard approval hold; metadata only — observation
  - Stall recovery approves plans held only by the WIP cap (as on #12200 and #12223). A 2-day wait suggests a safety hold, for example the automation-path hold or owner approval.
- private:97b772f2#6425 — blocked since 2026-12-27T15:23:48Z — stalled_pipeline:ai:awaiting-approval — a plan waits for an approval stall recovery did not post, most likely a safety hold; metadata only — observation
  - Same reasoning as private:ff011075#1118.
- https://github.com/shubhodeep1/coding-workflows/issues/10830 — blocked since 2026-12-26T07:37:44Z — ai:awaiting-approval / stalled_pipeline:ai:awaiting-approval — the automation-path plan hold (`origin_unverified`) on `.github/workflows/ci.yml` needs a maintainer's `/approved`; a safety gate by design — observation
- https://github.com/shubhodeep1/coding-workflows/pull/12285 — blocked since 2026-12-28T06:11:44Z — ai:engine-claude, ai:needs-human / label:ai:needs-human — the `.claude` live-copy release hold on a green PR (MERGEABLE, rollup SUCCESS); the pipeline kept running review and security cycles on it (security pass cycle=8 at 21:37Z) — AUD-002
- private:97b772f2#6137 — blocked since 2026-12-08T02:27:42Z — label:ai:scope-blocked — implement refused the issue's scope, and a trusted scope grant has been missing for 21 days; metadata only — observation
- private:97b772f2#6515 — blocked since 2026-12-15T13:52:50Z — stalled_pipeline:ai:plan-decision — a plan decision has waited 14 days for a repository member; metadata only — observation
- private:97b772f2#7032 — blocked since 2026-12-25T20:09:32Z — stalled_pipeline:ai:engine-claude,ai:orchestrator-tracking,ai:validated — a validated tracking issue whose project has not finished for 4 days; metadata only, so the final-merge state cannot be read — observation
- private:d358a171#18 — blocked since 2026-02-03T20:39:12Z (about 329 days) — stalled_pr:conflict — known conflicting PR with no reviews; no new evidence — observation

## Fix Plans

### AUD-001: The pre-push gate shares one 512 MiB `/tmp` across every test unit and baseline re-run, so a full tmpfs turns comparisons into `baseline_names_unreadable`
- **Root cause:**
  - `scripts/prepush_test_gate_run.sh:539-547` (line 541) mounts a single `--tmpfs /tmp:rw,exec,nosuid,nodev,size=512m` for the whole gate run. The container root is `--read-only`, and `/baseline` is a read-only bind.
  - In `workflow-templates/.claude/hooks/prepush_affected_tests.py`, `_child_env` (865-871) passes the same `TMPDIR` to every unit. `_run_one` (874-933) never removes what a unit leaves in `/tmp`, including after a timeout kill (891-914), and `run_units` (936-943) re-runs failed units on the baseline in the same container.
  - After about 100 test files, the leftovers can fill the tmpfs. Python's `tempfile` then fails on both trees, and the name comparison in `classify_failures` (1347-1383) marks the unit `names_unreadable`, which is reported as unverified.
- **Evidence:**
  - https://github.com/shubhodeep1/coding-workflows/pull/12437 (sample): 110 tests and checks run. `tests/test_ai_engine.py` and `tests/test_alert_levels_human_only.py` were reported `baseline_names_unreadable`, with merge-base error `FileNotFoundError: [Errno 2] No usable temporary directory found in ['/tmp', '/var/tmp', '/usr/tmp', '/baseline']`. The same tests also "failed on this change", and 40 items were unverified.
  - Possibly related, not proven: whole files reported as failing on the merge-base on PR #12408 (`tests/test_fingerprint_state_selfheal.py` 0/12, `tests/test_orchestrate_integration_ahead_by_gate.py` 1/26, `tests/test_orchestrator_concurrency_caps.py` 4/25), which presumably pass in CI.
- **Change:**
  1. In `_run_one` (874-933), create a per-unit directory with `tempfile.mkdtemp(prefix="unit-", dir="/tmp")` before `Popen`.
  2. Pass it as `TMPDIR`, `TMP` and `TEMP` through a new optional parameter on `_child_env` (default `None` keeps today's environment). Remove the directory with `shutil.rmtree(..., ignore_errors=True)` in a `finally` that also covers the timeout path.
  3. If `mkdtemp` raises `OSError`, return status `error` with reason `tmp_unavailable`, so the summary names the cause instead of `baseline_names_unreadable`. Log one `PREPUSH_TEST_GATE phase=tmp outcome=exhausted` line.
  4. Do not change the tmpfs size, the wall time, the shard count or the rule that an unverified result is refused.
  5. Change the template only. `.claude/hooks/prepush_affected_tests.py` must follow through the usual live-copy step (`tests/test_claude_template_live_parity.py`).
- **Tests:** in `tests/test_prepush_affected_tests.py`:
  - a unit that writes files into `TMPDIR` leaves nothing behind;
  - two units get different `TMPDIR` values;
  - a unit killed at the deadline still has its directory removed;
  - an `mkdtemp` failure yields unverified with `tmp_unavailable`;
  - the docker run line assertion (line 1022) stays unchanged.
- **Expected saving:** removes one source of false unverified gate results on large selections. Unverified results make the conflict resolver and the final CI repair refuse a change (the heal #12281 class), and they turn real comparisons into noise.
- **Risk:** low to medium. A test that expects files in `/tmp` to persist across separate test files would break, which is unlikely. Changing the template itself triggers the `.claude` live-copy hold, so the merge needs a person's release.
- **Existing tracking:** none found. #12238 (PR #12285) and PR #12313 address gate timeouts and resolver scoping, not tmpfs exhaustion.

### AUD-002: Stall recovery keeps judging and re-triggering review on PRs held by the `.claude` live-copy release
- **Root cause:**
  - The live-copy hold (`scripts/pr_checks_lib.sh:7084-7160`) parks a PR whose `.claude/` live copies differ from `workflow-templates/.claude/`. It posts a per-head marker `<!-- ai:claude-live-copy-premerge-hold:v1 pr=<n> head=<sha> -->` (line 7094), sets `ai:needs-human` and writes an operator step. Only a person can clear it, by pushing the copies or posting `/release-claude-live <sha12>`.
  - Stall recovery does not read that hold. The judge sees only "parked with `ai:needs-human`" and asks a maintainer to "check why the PR was parked".
  - `resolve_effective_stall_recovery_action` (`scripts/orchestrate_lib.py:2586-2611`, lines 2609-2610) turns `escalate_human` into the ladder fallback, `retrigger_review` for `ai:done`, unless terminalization is on.
  - Each re-trigger ran review again and produced a new head. The new head then needs its own hold check and its own final CI.
- **Evidence:**
  - https://github.com/shubhodeep1/coding-workflows/issues/12219: attempt 3 shows "Decision (judge): escalate_human / Decision (effective): retrigger_review". Attempt 4 says the re-trigger "produced two more green heads (7eb92575, then 1c3a1195) and did not clear the label".
  - https://github.com/shubhodeep1/coding-workflows/pull/12304: 9 reviews, then merged at 06:03Z only after the owner's `/release-claude-live 021140dd288f` at 05:22Z.
  - https://github.com/shubhodeep1/coding-workflows/pull/12285 (and its issue https://github.com/shubhodeep1/coding-workflows/issues/12238): 13 commits and 13 reviews, security pass cycle=8, still held.
- **Change:**
  1. In `scripts/orchestrate_lib.py:2586-2611`, add an optional parameter (for example `known_human_hold: str = ""`; check the name is unused in the module). When it is non-empty, return `skip` whatever the candidate is. All existing callers keep the default.
  2. In the poller's stall arm in `scripts/orchestrate_poll_process.sh` (not in this checkout; the arm that calls the stall judge for `ai:done` and logs `blocked_by_ai:needs-human`, which the judges cite near lines 31583-31585):
     - when the linked PR has `ai:needs-human` and a trusted hold marker for its current head, skip the judge call and the re-trigger;
     - pass `known_human_hold=claude_live_copy_hold`;
     - log `ORCH_STALL_SKIP reason=claude_live_copy_hold` in the existing format.
     - Read the marker from the PR comments the tick already reads, where possible (§14).
  3. Add the hold reason to the stall diagnostics snapshot, and add a rule to `prompts/_templates/mode-judge-stall-recovery.txt` (rules at lines 54-66), then regenerate `prompts/mode-judge-stall-recovery.txt`: a PR under the live-copy hold is reported, never re-triggered.
- **Tests:**
  - in `tests/test_orchestrate_lib.py`: a known hold gives `skip`; an empty hold leaves today's results unchanged.
  - in `tests/test_needs_human_head_latch_release.py` (or a new small poller test, not the 1161-test poller file): a PR with the hold marker on its current head gets no judge call and no review dispatch; a new head without a marker resumes normal recovery.
- **Expected saving:** on #12219, two judge calls and at least two review-plus-final-CI cycles in one day. PR #12285 shows the same pattern. The person still gets the existing operator step once.
- **Risk:** low. Once the copies are pushed the head changes, the marker no longer matches and recovery resumes. A stale marker on an old head is ignored because the match is by head.
- **Existing tracking:** the 2026-12-19 report's plan "Stall recovery's `retrigger_review` starts no run on an approved head whose final CI failed, and `escalate_human` is turned back into that no-op" covers the downgrade for re-triggers that do nothing. Its step 1 is not on `main`: lines 2609-2610 are unchanged. This plan covers a different case, a known human hold where the re-trigger does real but wasted work. PR #12340 (#12257) changed the live-copy pre-merge check on 2026-12-28 and does not touch stall recovery.

### AUD-003: Tier-1 does not flag a merged PR whose head checks are failing
- **Root cause:** `signals_for` in `scripts/issue_pr_audit.py:1246-1314` uses the `rollup` field only for the blocked latch of open PRs (`stalled_pr:checks_failing`, lines 1356-1357). A merged PR with rollup `FAILURE` or `ERROR` gets no signal, so it lands in the clean pool.
- **Evidence:** https://github.com/shubhodeep1/coding-workflows/pull/12401 (sample) merged at 2026-12-28T14:51:53Z with rollup `FAILURE`. It was classed clean. Whether the failing check was required, or a superseded `[delta]` run while `ci/final` passed, is not visible in the audit data.
- **Change:** in `scripts/issue_pr_audit.py`, next to the merged-PR `follow_up_fix` block (1250-1257), add the signal `merged_checks_failing`: a PR with `merged_at` set and `detail.get("rollup")` in (`FAILURE`, `ERROR`), skipping trusted orchestrator integration PRs (the `trusted_integration_pr` rule at 1261-1263). Document that the rollup is read at audit time on the head commit.
- **Tests:** in `tests/test_issue_pr_audit.py`:
  - a merged PR with rollup `FAILURE` is flagged;
  - `SUCCESS`, `PENDING` or an empty rollup is not flagged;
  - an unmerged closed PR keeps only `closed_unmerged_pr`;
  - a trusted integration PR is not flagged.
- **Expected saving:** merges past red checks reach the deep review instead of the clean pool, so a wrong merge is found on the next day, not by chance.
- **Risk:** low. It may produce false alarms where a stale `[delta]` failure stays on the head while `ci/final` passed. The deep review clears those as "Reviewed — no issue". No new API call.
- **Existing tracking:** none found.

## Observations
- The pre-push gate was unverified on most implement PRs in this window (#12293, #12329, #12340, #12388, #12363, #12408, #12437). Selections of 260 to 366 files ran out of the 15-minute budget, with 128 to 242 files never started. `tests/test_orchestrate_poll_process.py` (1161 tests) timed out repeatedly. This is tracked by #12238 (PR #12285, held under AUD-002) and by merged PR #12313 for the resolver. The `ai:acceptance-unmet` labels left on merged PRs are advisory by design (`scripts/pr_checks_lib.sh:8883-8903`).
- Several PRs had 2 to 4 base syncs before merging (#12329, #12363, #12408) because `main` kept changing `scripts/orchestrate_poll_process.sh`, `README.md` and `ci.yml`. The merge queue controller project (Phase 2 delivered by #12275) is the existing tracking.
- Inherited gate failures repeat on the merge-base in the gate sandbox: `tests/test_review_sandbox_claude_roles.py` ("Review isolation requires Docker and Python") and `tests/test_heal_isolated_claude_editor.py`. They are sandbox limits, not caused by the PRs. AUD-001 may explain part of the rest.
- private:97b772f2 opened at least 30 issues with repeating titles in one day (#7175 to #7207, including #6067 and #3529); 6 were closed as duplicates. The creating automation is not visible in the redacted metadata. The private pass, which reads the full text, is where this can be attributed.
- Five private items were reopened and later closed as completed after long cycles (private:64eb8aad#229, private:1e3b8be2#425, private:ff011075#337, private:57126e9c#132, private:97b772f2#3529). The metadata shows no evidence of a wrong final outcome.

## Clean Items
- Clean counts from the audit data:
  - ai_implement_pr_clean: 66
  - auto_update_workflows_872535002e51_pr_clean: 2
  - ci_budget_watch_issue_clean: 5
  - generated_chore_clean: 2
  - human_issue_clean: 38
  - human_pr_clean: 76
  - orchestrator_issue_clean: 24
  - orchestrator_pr_clean: 4
  - unblock_judge_issue_clean: 1
  - workflow_heal_shubhodeep1_issue_clean: 1
- Sample verdicts:
  - https://github.com/shubhodeep1/coding-workflows/issues/12223: delivered (`ai:merged`). The WIP-cap hold was approved by stall recovery about 21 hours later; clean.
  - https://github.com/shubhodeep1/coding-workflows/issues/12275: orchestrator Phase 2, delivered; clean.
  - https://github.com/shubhodeep1/coding-workflows/pull/12375: gate pass, 2 rounds, merged; clean.
  - https://github.com/shubhodeep1/coding-workflows/pull/12402: gate pass, acceptance met, merged; clean.
  - https://github.com/shubhodeep1/coding-workflows/pull/12401: merged with rollup `FAILURE` and not flagged by tier-1. This is a possible miss, planned as AUD-003.
  - https://github.com/shubhodeep1/coding-workflows/pull/12437: merged, but the gate comparison was spoiled by `/tmp` exhaustion. Tier-1 had no rule for it; the cause is AUD-001.
  - https://github.com/shubhodeep1/coding-workflows/issues/12440: the poller `ENABLE_AUTO_MERGE` fix, delivered with `ai:verify-pending`; clean.
  - https://github.com/shubhodeep1/coding-workflows/pull/12408: merged after 2 base syncs, security pass clean; clean.
  - private:f96a5f99#73: merged, green; clean.
  - private:f96a5f99#88: merged, green; clean.
- Reviewed — no issue:
  - https://github.com/shubhodeep1/coding-workflows/pull/12293 — merged with security pass clean. The gate was unverified on a 366-file selection (see Observations); the rounds were normal review cycles.
  - https://github.com/shubhodeep1/coding-workflows/pull/12391 — a person's PR, merged after 7 rounds with security pass clean; the activation DORMANT result is expected until `@stable`.
  - https://github.com/shubhodeep1/coding-workflows/pull/12313 — merged after 3 security cycles; delivers #12311.
  - https://github.com/shubhodeep1/coding-workflows/pull/12329 — merged after its final CI failed and 3 base syncs; the merge-pending labels are from the final-CI path.
  - https://github.com/shubhodeep1/coding-workflows/pull/12340 — merged; `ai:acceptance-unmet` is advisory.
  - https://github.com/shubhodeep1/coding-workflows/pull/12388 — a correct partial delivery (`Refs` plus marker). The wrong part is the issue close, listed under #12200.
  - https://github.com/shubhodeep1/coding-workflows/pull/12363 — merged after 4 base syncs caused by `main` changing the same files.
  - https://github.com/shubhodeep1/coding-workflows/pull/12304 — merged after the owner's live-copy release. The extra rounds came from stall re-triggers under the hold (AUD-002). The gate's single "caused" failure was the expected template/live-copy parity failure.
  - https://github.com/shubhodeep1/coding-workflows/issues/12219 — delivered by #12304; the long wait is AUD-002.
  - https://github.com/shubhodeep1/coding-workflows/issues/12309 — delivered after #12291 and #12307 merged; the label churn came from the reclarify and replan steps.
  - https://github.com/shubhodeep1/coding-workflows/issues/12377 — orchestrator tracking issue, validated and closed as completed; the label churn is its normal phase movement.
  - https://github.com/shubhodeep1/coding-workflows/issues/12360 — orchestrator tracking issue in `ai:comprehensive-test-pending`, in progress; the label churn is its normal phase movement.
  - private:64eb8aad#1091 — closed unmerged, a 1-commit PR with failing checks; nothing shows it should have merged.
  - private:64eb8aad#229 — reopened, then closed as completed; no sign of a wrong final outcome.
  - private:1e3b8be2#425 — reopened, then closed as completed.
  - private:ff011075#337 — reopened, then closed as completed.
  - private:57126e9c#132 — reopened, then closed as completed.
  - private:97b772f2#3529 — reopened, then closed as completed.
  - private:97b772f2#7175 — open peer of the duplicate-title burst (see Observations).
  - private:97b772f2#7177 — open peer of the burst.
  - private:97b772f2#7189 — open peer of the burst.
  - private:97b772f2#7196 — open peer of the burst.
  - private:97b772f2#6067 — closed as completed; repeated title, long cycle.
  - private:97b772f2#7183 — closed as completed; repeated title.
  - private:97b772f2#7184 — closed as completed; repeated title.
  - private:97b772f2#7185 — closed as completed; repeated title.
  - private:97b772f2#7186 — closed as completed; repeated title.
  - private:97b772f2#7190 — closed as completed; repeated title.
  - private:97b772f2#7191 — closed as completed; repeated title.
  - private:97b772f2#7193 — closed as completed; repeated title.
  - private:97b772f2#7194 — closed as completed; repeated title.
  - private:97b772f2#7199 — closed as completed; repeated title.
  - private:97b772f2#7200 — closed as completed; repeated title.
  - private:97b772f2#7201 — closed as completed; repeated title.
  - private:97b772f2#7202 — closed as completed; repeated title.
  - private:97b772f2#7205 — closed as completed; repeated title.
  - private:97b772f2#7207 — closed as completed; repeated title.

## Actions
- private:64eb8aad#1009 — report_only — product_decision — none — The plan has waited about 2 days on a decision that needs a repository member; metadata only, so no pipeline defect is visible.
- https://github.com/shubhodeep1/coding-workflows/issues/12238 — report_only — in_progress — AUD-002 — Implementation is done in PR 12285, which is green and waits only for the .claude live-copy release; that PR carries the approval action, so the issue needs none of its own.
- private:ff011075#1118 — approval_step — safety_gate — none — Plan has waited about 2 days for an approval that stall recovery did not post, which points to a hard approval hold; metadata only.
- private:97b772f2#6425 — approval_step — safety_gate — none — Plan waits for an approval that stall recovery did not post, most likely a safety hold; metadata only.
- https://github.com/shubhodeep1/coding-workflows/issues/10830 — approval_step — safety_gate — none — Automation-path plan hold (origin_unverified) on .github/workflows/ci.yml; a maintainer must review the plan and approve it.
- https://github.com/shubhodeep1/coding-workflows/pull/12285 — approval_step — safety_gate — none — Green PR changes workflow-templates .claude hooks; the live-copy release hold needs a person to push the live copies or release this head.
- private:97b772f2#6137 — approval_step — safety_gate — none — Implement refused the issue's scope 21 days ago; a trusted scope grant or a decision to narrow the issue is needed. Metadata only.
- private:97b772f2#6515 — report_only — product_decision — none — A plan decision has waited 14 days for a repository member; metadata only, so no pipeline defect is visible.
- private:97b772f2#7032 — operator_step — operator_action — none — A validated orchestrator tracking issue has not finished for 4 days; metadata only, so the final-merge state and cause cannot be read here.

## Metrics Appendix

- API calls: rest=130 graphql=15 failed=0
- Items in window: 264; flagged: 45; deep-reviewed: 45; blocked: 10
- Left out at the model input size cap: new blocked 0; flagged 0; clean sample 0; known blocked 0
- Open earlier audit report PRs (window re-read): 0
- Actions: actions=9 actions_dropped=0
- engine rc: 0
- model attempt: 1
- model cost: unavailable
- model seconds: 429
- model tokens: unavailable
