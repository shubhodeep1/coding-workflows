#!/usr/bin/env bash
# promote_main_cycle.sh — the daily promote cycle for `main`.
#
# Runs from the `cycle` job of .github/workflows/promote-main-to-stable.yml.
# A promotion of `main` to `stable` happens only after main has been proven
# end to end, in this order:
#
#   1. code change on main since the last promotion (the `stable` tag) and
#      since the last cycle's baseline; a tip whose cycle failed (smoke gate
#      failed or timed out, dispatch failed) is retried on later ticks until
#      PROMOTE_CYCLE_MAX_ATTEMPTS failed cycle runs have covered it without a
#      code change in between, so a transient gate failure recovers by itself
#      and a deterministic one stops costing gate runs after the budget and
#      waits for main to move with real code;
#   2. smoke gate: test-and-mark-stable.yml in gate_only mode on main;
#   3. PROVING apply-analysis run dispatched (one analysis doc, labelled
#      ai:comprehensive-test-pending, marker comment carries the cycle SHAs).
#
# The orchestrator poller carries the cycle from there (verifying run,
# pinned promotion, merge hold) — see README 12f.
#
# Decision order (every exit is a logged, stable prefix):
#   PROMOTE_CYCLE_SKIPPED reason=disabled
#   PROMOTE_CYCLE_SKIPPED reason=stable_hold_active to=<v>  rollback-stable.yml rolled the
#                                                           stable tag back; only a deliberate
#                                                           release clears the hold (#9342)
#   PROMOTE_CYCLE_SKIPPED reason=stable_hold_unknown        the hold could not be read; fail
#                                                           closed before any guard or freeze
#   PROMOTE_CYCLE_SKIPPED reason=another_run_active         a previous cycle job is still running
#   PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight            a labelled tracking issue is open
#                                                           and still holds (see the bounded hold)
#   PROMOTE_CYCLE_HOLD_RELEASED tracking_issue=<n> reason=<label> latch_age_secs=<n> max_hours=<n>
#                                                           not an exit: a tracking issue parked on
#                                                           a human latch label for at least
#                                                           PROMOTE_CYCLE_HOLD_MAX_HOURS no longer
#                                                           holds the cycle (WARNING alert sent)
#   PROMOTE_CYCLE_SKIPPED reason=no_code_changes            nothing but non-code paths changed
#   PROMOTE_CYCLE_SKIPPED reason=no_code_changes_since_last_cycle
#   PROMOTE_CYCLE_SKIPPED reason=no_code_changes_since_failed_run   PROMOTE_CYCLE_MAX_ATTEMPTS
#                                                           failed cycle runs already
#                                                           covered this tip (issue #11980:
#                                                           not for an infra retry run,
#                                                           PROMOTE_CYCLE_INFRA_RETRY_RUN=true)
#   PROMOTE_CYCLE_SKIPPED reason=base_not_ancestor          main diverged from the stable
#                                                           tag / last baseline, or the
#                                                           stable BRANCH is not an
#                                                           ancestor of the main tip (or,
#                                                           pinned, of the frozen
#                                                           candidate; detail ref=heads/
#                                                           stable); cannot fast-forward,
#                                                           so no cycle
#   PROMOTE_CYCLE_FORWARD_MERGE_PENDING prs=<n,...|none|lookup_failed> base=<sha> head=<sha> ref=heads/<stable>
#                                                           not an exit: printed before a
#                                                           base_not_ancestor skip whose
#                                                           detail has ref=heads/; names the
#                                                           open same-repo forward-merge
#                                                           fallback PR(s) into main and sends
#                                                           one best-effort WARNING alert
#                                                           (#9919, Refs #9891)
#   PROMOTE_CYCLE_SKIPPED reason=insufficient_docs          fewer than PROMOTE_CYCLE_MIN_DOCS docs
#   PROMOTE_CYCLE_SKIPPED reason=scan_capped_behind_markers available=<n> required=<m>
#                                                           the dispatcher's doc scan was
#                                                           capped behind dispatch markers
#                                                           with fewer than
#                                                           PROMOTE_CYCLE_MIN_DOCS docs
#                                                           (also a ::warning::)
#   PROMOTE_CYCLE_SKIPPED reason=guard_unavailable          an API guard failed; fail closed
#   PROMOTE_CYCLE_SKIPPED reason=gate_busy                  another test-and-mark-stable run (a
#                                                           stable release, any branch) stayed
#                                                           active for the whole wait budget
#   PROMOTE_CYCLE_SKIPPED reason=smoke_gate_cancelled run=<id> cause=<runner_wait|job_timeout|other|unknown>
#                                                           the gate was cancelled, not
#                                                           failed: nothing was proven either
#                                                           way, so the tip is retried next tick.
#                                                           cause=runner_wait: the gate cancelled
#                                                           itself for a long runner wait (its job
#                                                           log carries RELEASE_GATE_RUNNER_WAIT
#                                                           outcome=cancel_requested gate_run=<id>);
#                                                           the step output gate_cancel_cause
#                                                           carries the same value and the
#                                                           workflow's marker step lets the poller
#                                                           retry within the hour (issue #10266).
#                                                           cause=job_timeout (issue #11869): a
#                                                           cancelled job's check run carries the
#                                                           "has exceeded the maximum execution
#                                                           time" failure annotation; with
#                                                           event_start=true the workflow's
#                                                           timeout marker step lets the poller
#                                                           retry (issue #11980:
#                                                           reason=gate_timeout_infra, at least
#                                                           60 minutes later, no code change on
#                                                           main needed, capped by
#                                                           PROMOTE_CYCLE_INFRA_RETRY_MAX)
#   PROMOTE_CYCLE_FAILED reason=smoke_gate_failed run=<id> conclusion=<c> failed_job=<name|unknown> failed_step=<name|unknown> cause=<infra|other|unknown>
#                                                           cause (issue #11980): infra when every failed
#                                                           gate job (at most 3) logged a helper run that
#                                                           `concluded cancelled` or a core-bucket
#                                                           GH_API_RETRY gave_up with status 403/429, in
#                                                           its own log or in a watched child run of this
#                                                           repository; other when one shows neither;
#                                                           unknown when a read failed (never retried as
#                                                           infra). Also the gate_failure_cause output
#   PROMOTE_CYCLE_FAILED reason=smoke_gate_timeout [detail=jobs_unreadable|real_failure_present|no_runner_wait_evidence|cancel_failed]
#   PROMOTE_CYCLE_GATE_WAIT_EXPIRED run=<id> outcome=<cancel_requested|completed_meanwhile|cancel_failed|real_failure_present|no_runner_wait_evidence|jobs_unreadable> waited_secs=<n>
#                                                           issue #10924: the gate wait ran out with
#                                                           the gate still running. The cycle cancels
#                                                           the gate and skips with smoke_gate_cancelled
#                                                           cause=runner_wait (the #10266 same-day
#                                                           retry) only when its jobs show no real
#                                                           failure (failed steps that all start with
#                                                           RUNNER_WAIT_ONLY:, and jobs named in
#                                                           DISPATCH_WATCH_STOP_IGNORE_JOBS, do not
#                                                           count) and there is runner-wait evidence:
#                                                           a gate job queued without a runner, a job
#                                                           failed only by RUNNER_WAIT_ONLY: steps, or
#                                                           a gate job still in a "Wait for" step
#                                                           while the repository has queued runs.
#                                                           Otherwise (no evidence: a slow gate; a
#                                                           real failure; unreadable jobs; a failed
#                                                           cancel) it fails with smoke_gate_timeout
#                                                           and detail=<outcome>
#   PROMOTE_CYCLE_FAILED reason=smoke_head_checkout_failed  main advanced during the gate and
#                                                           the smoke-tested commit could not
#                                                           be checked out for the dispatch
#   PROMOTE_CYCLE_FAILED reason=pin_head_mismatch          pinned cycle: the gate ran on a
#                                                           commit other than the frozen candidate
#   PROMOTE_CYCLE_DISPATCHED doc=<path> baseline=<sha> smoke=<sha> pinned=<true|false>
#
# Asynchronous smoke gate (issue #11043, PROMOTE_CYCLE_ASYNC_GATE_ENABLED):
#   PROMOTE_CYCLE_SKIPPED reason=gate_in_flight run=<id> [pending=finish]
#                                                           guard 2b: the newest [cycle:<id>]
#                                                           gate is still running, or completed
#                                                           with its finish run still to come
#   PROMOTE_CYCLE_GATE_STARTED cycle_run=<id> gate_ref=<ref> baseline=<sha> pinned=<true|false>
#                                                           the start run dispatched the gate,
#                                                           wrote its state and ended
#                                                           (outcome=gate_started); the freeze
#                                                           tag stays for the finish run
#   PROMOTE_CYCLE_PENDING_FIXES count=<n|unknown> refs=<#id,...[,+more]|none>
#                                                           printed once right after
#                                                           PROMOTE_CYCLE_GATE_STARTED; changelog.d
#                                                           fragments marked fixed (merged, not yet
#                                                           released); heuristic, log-only, no API
#                                                           calls (issue #11758)
#   PROMOTE_CYCLE_STABLE_LAG stable=<sha7> commits_behind=<n|unknown> age_h=<n|unknown>
#                                                           printed once after guard 3 finds code
#                                                           changes since the stable tag (issue
#                                                           #11907): commits main is ahead of the
#                                                           tag and hours since the tag's commit,
#                                                           from the compare guard 3 already read;
#                                                           a ::warning:: above
#                                                           PROMOTE_STABLE_LAG_WARN_HOURS; log-only,
#                                                           no API calls
#   PROMOTE_CYCLE_FINISH outcome=<dispatched|not_due|already_finished|none|read_failed|gate_overdue|disabled|dispatch_failed> gate_run=<id|none> cycle_run=<id|none>
#                                                           the poller's finish check, and the
#                                                           finish phase's already_finished and
#                                                           gate_overdue lines. A finish run
#                                                           then prints the in-job lines above
#                                                           (smoke_gate_cancelled, smoke_gate_failed,
#                                                           pin_head_mismatch, PROMOTE_CYCLE_DISPATCHED)
#                                                           with the same outputs; it fails with
#                                                           finish_input_invalid,
#                                                           finish_state_unavailable,
#                                                           finish_state_mismatch or finish_not_due
#                                                           when it cannot trust the started cycle
#
# Pinned mode (docs/plans/pin-promote-cycle-to-candidate-plan.md, phase 3):
# after guards 1-6 the cycle checks that pinning can run (switch on, every
# internal-*.yml wrapper calls @promote-candidate or calls only local
# ./.github/workflows/ reusable workflows, every reusable workflow
# resolves its support from promote-candidate, and the promote-candidate
# branch exists and is protected). When it can, the cycle freezes the branch
# at the candidate (the main tip) with the annotated tag promote-cycle-frozen,
# runs the smoke gate on the branch and passes the candidate as baseline and
# smoke SHA, so the verifying run promotes exactly that commit. Any skipped,
# failed or timed-out step after the freeze deletes the tag (EXIT trap). Log:
#   PROMOTE_CYCLE_PIN outcome=skipped reason=<disabled|released_cycle_holds_pin|wrappers_not_pinned|support_not_pinned|branch_missing|branch_unprotected|branch_lookup_failed|freeze_failed>
#   PROMOTE_CYCLE_PIN outcome=stale_tag_deleted age=<n>s|unknown
#   PROMOTE_CYCLE_PIN outcome=candidate_advanced main_tip=<sha> candidate=<sha>
#   PROMOTE_CYCLE_PIN outcome=frozen candidate=<sha>
# A skipped pre-flight or a failed freeze (other than a tag race, which skips
# with cycle_in_flight) runs the cycle unpinned, exactly as before.
#
# Non-code paths (do not count as a change): analysis/**, ai-memory/**,
# docs/**, tests/e2e_smoke_canary.txt, CHANGELOG.md and every *.md — except
# any CLAUDE.md and anything under a .claude/ directory (the root tree and the
# workflow-templates/.claude/ twin the @stable sync ships to consumers), and
# the markdown the pipeline reads into model context (#7662): README.md,
# unattended_system_instructions.md, ai_pipeline.md, agents.md, AGENTS.md,
# codex.md, probably_unnecessary_but_read_if_stuck.md and agents.d/**, which
# therefore count as code. The case pattern lines of is_code_path must stay
# identical to comprehensive_cycle_is_code_path in orchestrate_poll_process.sh.
#
# Environment (all optional unless stated):
#   GITHUB_REPOSITORY (required), GH_TOKEN (required)
#   GITHUB_RUN_ID                       this run (excluded from the active-run guard)
#   GITHUB_OUTPUT                       receives outcome=/doc=/baseline_sha=/smoke_run_id=
#   PROMOTE_CYCLE_ENABLED               default true
#   PROMOTE_CYCLE_DEFAULT_BRANCH        default main
#   PROMOTE_CYCLE_STABLE_TAG            default stable
#   PROMOTE_CYCLE_STABLE_BRANCH         default stable (the branch the promotion
#                                       fast-forwards; must be an ancestor of the
#                                       candidate, #7888)
#   PROMOTE_CYCLE_WORKFLOW_FILE         default promote-main-to-stable.yml (self)
#   PROMOTE_CYCLE_GATE_WORKFLOW_FILE    default test-and-mark-stable.yml
#   PROMOTE_CYCLE_GATE_WAIT_SECS        default 20700 (issue #10924: was 18000; the
#                                       gate's waits no longer count runner wait, so
#                                       the gate can run longer)
#   PROMOTE_CYCLE_GATE_WAIT_HORIZON_SECS default 20700: the gate wait also ends at
#                                       script start + this, so the idle wait plus
#                                       the gate wait fit the cycle job's 360 minutes.
#                                       Job environment only, not a repository
#                                       variable: it is tied to the job's
#                                       timeout-minutes, and a larger value would let
#                                       GitHub kill the job mid-wait with no result
#   PROMOTE_CYCLE_GATE_REPO_QUEUED_MIN_AGE_SECS default 300 (issue #10924): at
#                                       gate wait expiry, a repository run queued
#                                       since the gate dispatch counts as
#                                       runner-wait evidence only once queued this
#                                       long; 0 turns the age check off
#   PROMOTE_CYCLE_GATE_IDLE_WAIT_SECS   default 1800
#   PROMOTE_CYCLE_GATE_POLL_SECS        default 60
#   PROMOTE_CYCLE_MIN_DOCS              default 2 (proving + verifying)
#   PROMOTE_CYCLE_MAX_ATTEMPTS          default 3 (failed cycle runs per tip before
#                                       the tip is held; costs at most that many
#                                       extra compare calls per tick)
#   PROMOTE_CYCLE_TRACKING_LABEL        default ai:comprehensive-test-pending
#   APPLY_ANALYSIS_DISPATCHER           default scripts/apply_analysis_on_main.sh
#   PROMOTE_CYCLE_OPERATOR_STEP_HELPER  default scripts/operator_step_issue.py
#   PROMOTE_CYCLE_PIN_ENABLED           default true; only `false` (any case) turns
#                                       pinned mode off
#   PROMOTE_CYCLE_FREEZE_MAX_SECS       default 172800; age reported for a stale
#                                       promote-cycle-frozen tag
#   STABLE_HOLD_BRANCH / STABLE_HOLD_FILE  read by scripts/stable_hold.sh (defaults
#                                       ai/stable-hold, stable-hold.json); the hold
#                                       read is 1 contents GET per run (§14)
#   PROMOTE_CYCLE_HOLD_RELEASE_ENABLED  default true; `false` (anything not truthy)
#                                       makes every labelled tracking issue hold, as
#                                       before the bounded hold
#   PROMOTE_CYCLE_HOLD_MAX_HOURS        default 24; a tracking issue whose newest
#                                       human latch label (PROMOTE_CYCLE_HOLD_LATCH_LABELS)
#                                       is at least this old stops holding the cycle.
#                                       A non-positive-integer value falls back to 24
#                                       with a warning.
#   TG_BOT_SECRET, TG_ADMIN_CHAT_ID / TG_CHAT_ID, ALERT_MSG_LEVEL
#                                       Telegram settings for the WARNING sent when a
#                                       hold is released (best effort, via tg_helpers.sh)
#   APPLY_ANALYSIS_STALL_HOURS          default 24 (#11400); an unlatched tracking
#                                       issue whose project has not progressed for this
#                                       many hours stops holding the cycle (checked
#                                       through the dispatcher's stall-check-only mode);
#                                       0 turns the stall release off
#   APPLY_ANALYSIS_MAX_PROJECTS         default 2 (#11400); at or above this many open
#                                       tracking issues no issue is released and the
#                                       cycle skips cycle_in_flight with
#                                       projects_at_cap=<n>/<max>
#   RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES
#                                       default 30 (issue #10037): before the smoke
#                                       gate, skip with runner_wait_long while the
#                                       oldest queued job of a live queued run of this
#                                       repository has waited this long (issue #10181:
#                                       job wait, not run age); 0 disables the check
#   AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS
#                                       default 24: the runner-wait bound. Once the
#                                       newest gate-only gate run is this old (or
#                                       there is none in the listing) the cycle runs
#                                       whatever the wait. Issue #10987: a gate run
#                                       cancelled for a runner wait (at most 3 read)
#                                       is skipped and does not restart the window
#                                       (log field skipped_self_cancels=<n> on the
#                                       bound_reached, clear, read_failed and
#                                       runner_wait_long lines)
#   PROMOTE_CYCLE_RETRY_CHECK_ONLY      default false. The orchestrator poller sets it
#                                       to true: the script then only decides whether
#                                       to re-dispatch a cycle skipped with
#                                       runner_wait_long (`-f cycle_retry=true`, at
#                                       most once an hour) and exits 0 (log prefix
#                                       PROMOTE_CYCLE_RETRY). It never runs the cycle.
#                                       Issue #10266: it also re-dispatches a cycle
#                                       skipped with smoke_gate_cancelled
#                                       cause=runner_wait (reason=gate_runner_wait_cancel)
#                                       and when a release-blocker report is not delivered
#                                       Issue #11072: it also re-dispatches a
#                                       [cycle-retry] run that skipped gate_busy
#                                       (reason=gate_busy_retry)
#                                       Issue #11869: with
#                                       PROMOTE_CYCLE_EVENT_START_ENABLED on, it
#                                       also re-dispatches a cycle skipped with
#                                       smoke_gate_cancelled cause=job_timeout once
#                                       at least 60 minutes later, without a
#                                       move on main (issue #11980:
#                                       reason=gate_timeout_infra, capped by
#                                       PROMOTE_CYCLE_INFRA_RETRY_MAX); and a
#                                       smoke_gate_failed cycle with cause=infra
#                                       (reason=gate_failed_infra, same rules)
#   PROMOTE_CYCLE_ASYNC_GATE_ENABLED    default true (issue #11043): the cycle starts the
#                                       smoke gate and ends (outcome=gate_started,
#                                       state artifact promote-cycle-state); a later
#                                       `[cycle-finish] [gate:<id>]` run finishes it.
#                                       false keeps the in-job gate wait below
#   PROMOTE_CYCLE_GATE_MAX_HOURS        default 24 (issue #11043): a started gate still
#                                       running this long after its creation gets a
#                                       finish run that ends the cycle with
#                                       smoke_gate_timeout detail=gate_overdue (the gate
#                                       is not cancelled); 1-160 (the state artifact is
#                                       kept 7 days; 8 hours stay for the poller tick,
#                                       the finish run's queue and its download), any
#                                       other value warns and uses 24
#   PROMOTE_CYCLE_FINISH_CHECK_ONLY     default false. The orchestrator poller sets it to
#                                       true: the script only decides whether to
#                                       dispatch a finish run for the newest started
#                                       gate (log prefix PROMOTE_CYCLE_FINISH) and exits 0
#   PROMOTE_CYCLE_FINISH_GATE_RUN       default empty; the workflow's
#                                       cycle_finish_gate_run input. Set: the script runs
#                                       the finish phase for that gate run (digits only,
#                                       otherwise fails with finish_input_invalid)
#   PROMOTE_CYCLE_STATE_DIR             default ${RUNNER_TEMP:-/tmp}/promote-cycle-state;
#                                       where the start run writes promote-cycle-state.json
#   PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX default 3 (issue #10266): at most this many
#                                       poller retries after a gate runner-wait
#                                       self-cancel or (issue #11072) a gate_busy
#                                       skip of a [cycle-retry] run:
#                                       [cycle-retry] runs created in
#                                       the last 24 h on any main tip (retries run on
#                                       the tip of their dispatch), and on the
#                                       newest cycle run's tip at any age; 1-99,
#                                       any other value warns and uses 3. Issue
#                                       #10886: forward_merge_landed retries share
#                                       this cap; so do (Refs #11258, issue
#                                       #11869) cycle_ended and
#                                       gate_failed_main_moved retries. Issue
#                                       #11980: [cycle-retry] [infra] runs do not
#                                       count here
#   PROMOTE_CYCLE_INFRA_RETRY_MAX       default 3 (issue #11980): at most this many
#                                       gate_failed_infra / gate_timeout_infra
#                                       retries, counted as the
#                                       `[cycle-retry] [infra]` runs created in the
#                                       last 24 h, and on the tested head at any
#                                       age, from the same runs listing; 1-99, any
#                                       other value warns and uses 3
#   PROMOTE_CYCLE_FORWARD_MERGE_RETRY_ENABLED
#                                       default true (issue #10886). In the poller
#                                       retry check, also re-dispatch a cycle
#                                       skipped with base_not_ancestor on
#                                       heads/<stable> or on the release tag
#                                       compare (guard 3) (its "Record
#                                       forward-merge-pending skip for the poller
#                                       retry" marker step ran) once the
#                                       heads/<stable> tip (resolved first, never
#                                       the release tag of the same name) is
#                                       behind or identical in
#                                       compare/<main>...<branch sha> (+2 reads;
#                                       reason=forward_merge_landed);
#                                       false logs outcome=not_runner_wait as before
#   PROMOTE_STABLE_LAG_WARN_HOURS       default 72 (issue #11907): hours since the
#                                       stable tag's commit above which the
#                                       PROMOTE_CYCLE_STABLE_LAG line adds a
#                                       ::warning::. Log/warning only, never
#                                       gates; a value that is not a positive
#                                       integer (at most 6 digits) warns and
#                                       falls back to 72
#   PROMOTE_CYCLE_EVENT_START_ENABLED   default true (promote-cycle P2, Refs #11258).
#                                       Cycle mode: emits the `event_start` step
#                                       output that gates the cycle-in-flight,
#                                       cycle-dispatch, smoke-gate-failure and
#                                       (issue #11869) smoke-gate-timeout-cancel
#                                       marker steps. Retry check: also
#                                       re-dispatches when the newest cycle run
#                                       carries one of those markers and ended
#                                       less than 24 hours ago (a dispatched
#                                       cycle at least 10 minutes ago), under
#                                       the gate-cancel cap: reason=cycle_ended
#                                       (no open ai:comprehensive-test-pending
#                                       issue, +1 issues read; then also no
#                                       queued or running orchestrator run
#                                       created since the cycle run started,
#                                       +1 runs read) or
#                                       reason=gate_failed_main_moved (a code
#                                       change on main since the failed run's
#                                       head; +1 compare read) or (issue #11869)
#                                       reason=gate_timeout_infra (issue
#                                       #11980: a gate cancelled by a job time
#                                       limit; no compare read, 60-minute
#                                       floor, PROMOTE_CYCLE_INFRA_RETRY_MAX) or
#                                       reason=gate_failed_infra (the infra
#                                       marker step ran; same rules). false keeps the
#                                       check exactly as before
#   RELEASE_BLOCKER_HEAL_ENABLED        default true (kill switch for the
#                                       release-blocker reporters below)
#   RELEASE_BLOCKER_CYCLE_SKIP_STREAK   default 3; consecutive scheduled ticks
#                                       (this one included) that skipped gate_busy
#                                       or smoke_gate_cancelled before
#                                       cycle_gate_unavailable is reported (1-10;
#                                       any other value warns and uses 3)
#   RELEASE_BLOCKER_UNTRUSTED_HOLD_SECS default 86400
#   RELEASE_BLOCKER_CYCLE_STALE_SECS    default 259200
#                                       (a non-integer threshold warns and
#                                       falls back to its default)
#   RELEASE_BLOCKER_HEAL_PY             default scripts/workflow_failure_heal.py
#
# Release-blocker reporters (stuck-states P4 / release-blocker Phase 2b,
# Refs #8291). The cycle-side twin of the Phase 2a reporters in
# auto_release_stable.sh. Inside skip_cycle, before the PROMOTE_CYCLE_SKIPPED
# line and without changing it, GITHUB_OUTPUT or the exit code, a tick sends
# at most one `release_blocker` heal report (workflow_failure_heal.py
# build-blocker-payload + request-report-identity + wrap-dispatch, then one
# `POST repos/<self>/dispatches`, head_branch=main, no run_refs) when:
#   cycle_gate_unavailable       this tick skipped gate_busy or
#                                smoke_gate_cancelled and so did the previous
#                                RELEASE_BLOCKER_CYCLE_SKIP_STREAK-1 completed
#                                scheduled ticks (read from their `cycle` job
#                                logs; only when every one of them concluded
#                                success). Issue #11043: a tick that logged
#                                PROMOTE_CYCLE_GATE_STARTED is read through its
#                                [cycle-finish] run's log (+1 gate listing once,
#                                +2 calls a tick); a finish run counts as its
#                                start run's tick
#   cycle_held_untrusted_marker  this tick skipped cycle_in_flight and a held
#                                tracking issue (first 5 checked) carries the
#                                poller's trusted "Untrusted apply-analysis
#                                marker" alert, posted at least
#                                RELEASE_BLOCKER_UNTRUSTED_HOLD_SECS ago, with no
#                                trusted baseline marker after it
#   cycle_stale                  neither of the above reported, main is ahead of
#                                the stable tag with code changes, the skip is
#                                not disabled / insufficient_docs /
#                                cycle_in_flight / another_run_active (nor a
#                                guard_unavailable before the baseline-marker
#                                read; any other skip before guard 4 reads the
#                                marker itself), and the
#                                later of the last cycle's baseline marker and
#                                the oldest unreleased commit is at least
#                                RELEASE_BLOCKER_CYCLE_STALE_SECS old
# All three evidences carry `gate_run=<id|none> gate_run_key=<last_run|run|none>`
# parsed from the skip detail (cycle_held_untrusted_marker only when the detail
# names one), and cycle_stale also carries `skip_detail=<masked>`, so the heal
# intake can read the gate run's conclusion and failed jobs (issue #10992).
# Log lines:
#   RELEASE_BLOCKER_REPORTED reason=<r> age=<n> branch=<b> sha=<tip|none> run_ref=none
#   RELEASE_BLOCKER_REPORT_SKIPPED reason=disabled|payload_invalid|dispatch_denied|guard_unavailable|streak_broken blocker=<r> ...
#     (guard_unavailable lookup=work_dir|jobs|cycle_job|logs|run_created_at|untrusted_comments|untrusted_parse|baseline_marker)
# payload_invalid and dispatch_denied also send a Telegram WARNING. A reporter
# failure never fails or changes the tick. Failed cycle runs (fail_cycle) are
# not reported here: the intake already receives them through workflow_run.
#
# Bounded hold (stuck-states P4, Refs #8291): guard 2 reads the labels of the
# open tracking issues it already lists. An issue without a latch label holds
# the cycle as before. For issues carrying one of ai:harness-broken,
# ai:validation-failed, ai:security-pass-failed, ai:blocked or ai:needs-human,
# one batched GraphQL read fetches their LabeledEvent history; the newest event
# of any present latch label is the latch start. At least
# PROMOTE_CYCLE_HOLD_MAX_HOURS old: the issue is released (logged, WARNING
# alert) and no longer holds. A failed, unverified, incomplete or unparseable
# history keeps the issue holding (fail closed). While the promote-cycle-frozen
# tag exists (and PROMOTE_CYCLE_PIN_ENABLED is not false) a released issue
# still holds: the follower keeps promote-candidate, which every internal-*.yml
# wrapper calls, frozen on the parked cycle's candidate, so a new cycle would
# prove old code (skip detail tag=promote-cycle-frozen, no release alert; the
# follower deletes the tag after PROMOTE_CYCLE_FREEZE_MAX_SECS). A tick that
# released an issue runs unpinned (PROMOTE_CYCLE_PIN reason=released_cycle_holds_pin): the
# released cycle may still own the promote-cycle-frozen tag and its poller
# deletes that tag without an ownership check when it ends, so a new pinned
# cycle sharing the tag would lose its freeze.
#
# Stall release (#11400): below APPLY_ANALYSIS_MAX_PROJECTS listed tracking
# issues, every issue that would hold is checked once through
# `APPLY_ANALYSIS_STALL_CHECK_ONLY=true bash "${APPLY_ANALYSIS_DISPATCHER}"`
# (the dispatcher owns the single progress check). A project with no progress
# for APPLY_ANALYSIS_STALL_HOURS is released (PROMOTE_CYCLE_HOLD_RELEASED
# reason=in_flight_stalled; latch_age_secs carries the idle time; no alert
# here, the dispatcher sends one WARNING when it dispatches). A missing,
# failed or disabled stall-check line keeps every issue holding. At or above
# the project cap with every issue released the cycle still skips
# cycle_in_flight (detail projects_at_cap=<n>/<max>). The freeze-tag check
# covers stall releases as well.
#
# Operator-step drain (plan item 4d): whenever the `stable` tag resolves, the
# cycle first runs `operator_step_issue.py tick` with the tag's commit, before
# the code-change guard (right after a promotion that guard usually skips with
# no_code_changes). Every ai:operator-step entry whose recorded merge commit is
# an ancestor of the tag commit, and whose every unticked step is a release
# step, gets a superseding ticked comment; an entry that holds a human step
# (secret, setting, deploy, go-live switch) stays open (outcome=human_steps,
# the same rule as `operator_step_issue.py resolve`). It fetches
# commit history only (--filter=tree:0) for the local ancestor check, and it
# is fail-open: a fetch or tick failure logs a ::warning:: and the cycle
# continues unchanged. It rides PROMOTE_CYCLE_ENABLED and this nightly cron.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

source "${SCRIPT_DIR}/gh_helpers.sh" 2>/dev/null || true
type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }
# gh_read (issue #9888) moves polling reads to the job token; without
# gh_helpers.sh it is plain gh on the PAT, as before.
type gh_read >/dev/null 2>&1 || gh_read() { if [ "${1:-}" = "--same-repo-only" ]; then shift; fi; gh "$@"; }
# promote_cycle_gate_runs_read <endpoint> (Refs #10101, option C): the gate-run
# reads of the idle check and the wait loop. gh_read falls back to the PAT
# only on 401/403/404 or a rate limit; on a 5xx or a non-HTTP error it
# returns the job-token failure, and wrapping it in gh_retry asked the job
# token again on every attempt, so the PAT was never tried and the idle check
# skipped the cycle as guard_unavailable. Now the job token is tried once and
# any failure runs the bounded PAT loop (the same shape as gh_api_safe in
# comprehensive_test_and_release_gh_api.sh). A failed attempt's stdout is
# discarded; stdout carries only the successful body, and GH_READ_FALLBACK
# lines and gh_retry warnings go to stderr. No token is ever printed. With
# GH_READ_TOKEN unset or GH_READ_TOKEN_ENABLED off this is `gh_retry gh api`,
# exactly as before #9888.
promote_cycle_gate_runs_read()
{
	local gate_runs_read_out=""
	local gate_runs_read_enabled="${GH_READ_TOKEN_ENABLED:-true}"
	case "${gate_runs_read_enabled,,}" in
		false|0|no|off)
			gh_retry gh api "$1"
			return $?
			;;
	esac
	if [ -z "${GH_READ_TOKEN:-}" ]; then
		gh_retry gh api "$1"
		return $?
	fi
	if gate_runs_read_out="$(gh_read --same-repo-only api "$1")"; then
		printf '%s' "${gate_runs_read_out}"
		return 0
	fi
	gh_retry gh api "$1"
}
# Issue #9473: wedged-queued run filter from gh_helpers.sh. When the helpers
# could not be sourced, these no-op fallbacks keep the pre-#9473 behaviour
# (every queued run counts as active).
declare -F zombie_queued_cutoff_epoch >/dev/null 2>&1 || zombie_queued_cutoff_epoch()
{
	printf '0'
}
declare -F zombie_queued_jq_def >/dev/null 2>&1 || zombie_queued_jq_def()
{
	printf '%s\n' 'def is_wedged_queued($cutoff): false;'
}
declare -F zombie_queued_log_ignored >/dev/null 2>&1 || zombie_queued_log_ignored()
{
	cat >/dev/null 2>&1 || true
	return 0
}
# Issue #10037: runner-wait reader from gh_helpers.sh. Without the helpers the
# check fails open (the cycle runs as before).
declare -F release_gate_oldest_queued_wait >/dev/null 2>&1 || release_gate_oldest_queued_wait()
{
	echo "outcome=read_failed oldest_queued_min=- queued_in_window=- calls=0"
}
if [ -r "${SCRIPT_DIR}/tg_helpers.sh" ]; then
	# shellcheck source=tg_helpers.sh
	# shellcheck disable=SC1091
	source "${SCRIPT_DIR}/tg_helpers.sh"
fi

PROMOTE_CYCLE_ENABLED="${PROMOTE_CYCLE_ENABLED:-true}"
PROMOTE_CYCLE_DEFAULT_BRANCH="${PROMOTE_CYCLE_DEFAULT_BRANCH:-main}"
PROMOTE_CYCLE_STABLE_TAG="${PROMOTE_CYCLE_STABLE_TAG:-stable}"
PROMOTE_CYCLE_STABLE_BRANCH="${PROMOTE_CYCLE_STABLE_BRANCH:-stable}"
PROMOTE_CYCLE_WORKFLOW_FILE="${PROMOTE_CYCLE_WORKFLOW_FILE:-promote-main-to-stable.yml}"
PROMOTE_CYCLE_GATE_WORKFLOW_FILE="${PROMOTE_CYCLE_GATE_WORKFLOW_FILE:-test-and-mark-stable.yml}"
PROMOTE_CYCLE_GATE_WAIT_SECS="${PROMOTE_CYCLE_GATE_WAIT_SECS:-20700}"
# Issue #10924: the gate wait never runs past script start + this horizon, so
# a long idle wait cannot push the cycle job past its 360-minute limit.
PROMOTE_CYCLE_GATE_WAIT_HORIZON_SECS="${PROMOTE_CYCLE_GATE_WAIT_HORIZON_SECS:-20700}"
PROMOTE_CYCLE_SCRIPT_STARTED_AT="$(date +%s)"
PROMOTE_CYCLE_GATE_IDLE_WAIT_SECS="${PROMOTE_CYCLE_GATE_IDLE_WAIT_SECS:-1800}"
PROMOTE_CYCLE_GATE_POLL_SECS="${PROMOTE_CYCLE_GATE_POLL_SECS:-60}"
PROMOTE_CYCLE_MIN_DOCS="${PROMOTE_CYCLE_MIN_DOCS:-2}"
PROMOTE_CYCLE_MAX_ATTEMPTS="${PROMOTE_CYCLE_MAX_ATTEMPTS:-3}"
PROMOTE_CYCLE_TRACKING_LABEL="${PROMOTE_CYCLE_TRACKING_LABEL:-ai:comprehensive-test-pending}"
# Runner-wait check (issue #10037). A bad value warns and falls back: the
# check is an addition to the cycle and must not stop it.
RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES="${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES:-30}"
if ! [[ "${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES}" =~ ^[0-9]{1,5}$ ]]; then
	echo "::warning::RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES is not a non-negative integer of at most 5 digits; using 30."
	RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES=30
fi
RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES=$((10#${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES}))
AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS="${AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS:-24}"
if ! [[ "${AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS}" =~ ^[0-9]{1,5}$ ]]; then
	echo "::warning::AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS is not a non-negative integer of at most 5 digits; using 24."
	AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS=24
fi
AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS=$((10#${AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS}))
PROMOTE_CYCLE_RETRY_CHECK_ONLY="${PROMOTE_CYCLE_RETRY_CHECK_ONLY:-false}"
# Display title of a poller retry run (run-name in promote-main-to-stable.yml).
PROMOTE_CYCLE_RETRY_TITLE="Promote main to stable [cycle-retry]"
# Name of the cycle job's marker step; a contract with the workflow YAML.
PROMOTE_CYCLE_RETRY_MARKER_STEP="Record runner-wait skip for the poller retry"
# Marker step for a gate that cancelled itself for a long runner wait (issue
# #10266); a contract with the workflow YAML, like the step above.
PROMOTE_CYCLE_GATE_CANCEL_MARKER_STEP="Record runner-wait gate cancel for the poller retry"
# Marker step for a [cycle-retry] run that skipped gate_busy (issue #11072); a
# contract with the workflow YAML, like the steps above.
PROMOTE_CYCLE_GATE_BUSY_MARKER_STEP="Record gate-busy retry skip for the poller retry"
PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX="${PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX:-3}"
if ! [[ "${PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX}" =~ ^[1-9][0-9]?$ ]]; then
	echo "::warning::PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX must be an integer from 1 to 99; using 3."
	PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX=3
fi
# Asynchronous smoke gate (issue #11043). The start run dispatches the gate and
# ends; the poller's finish check dispatches a `[cycle-finish] [gate:<id>]` run
# that runs the post-gate steps. A bad bound warns and falls back to 24 (no
# leading zero). The ceiling is 160 hours: the promote-cycle-state artifact is
# kept 7 days (168 hours), and an overdue finish run needs it, so the bound
# leaves 8 hours for the poller tick, the finish run's queue and its download.
PROMOTE_CYCLE_ASYNC_GATE_ENABLED="${PROMOTE_CYCLE_ASYNC_GATE_ENABLED:-true}"
PROMOTE_CYCLE_GATE_MAX_HOURS="${PROMOTE_CYCLE_GATE_MAX_HOURS:-24}"
if ! [[ "${PROMOTE_CYCLE_GATE_MAX_HOURS}" =~ ^[1-9][0-9]{0,2}$ ]] || [ "${PROMOTE_CYCLE_GATE_MAX_HOURS}" -gt 160 ]; then
	echo "::warning::PROMOTE_CYCLE_GATE_MAX_HOURS must be an integer from 1 to 160 (the promote-cycle-state artifact is kept 7 days); using 24."
	PROMOTE_CYCLE_GATE_MAX_HOURS=24
fi
# Stable-lag warning threshold (issue #11907). Log/warning only, so a bad value
# warns and falls back to 72 instead of failing the cycle.
PROMOTE_STABLE_LAG_WARN_HOURS="${PROMOTE_STABLE_LAG_WARN_HOURS:-72}"
if ! [[ "${PROMOTE_STABLE_LAG_WARN_HOURS}" =~ ^[1-9][0-9]{0,5}$ ]]; then
	echo "::warning::PROMOTE_STABLE_LAG_WARN_HOURS must be a positive integer of at most 6 digits; using 72."
	PROMOTE_STABLE_LAG_WARN_HOURS=72
fi
PROMOTE_CYCLE_FINISH_CHECK_ONLY="${PROMOTE_CYCLE_FINISH_CHECK_ONLY:-false}"
PROMOTE_CYCLE_FINISH_GATE_RUN="${PROMOTE_CYCLE_FINISH_GATE_RUN:-}"
PROMOTE_CYCLE_STATE_DIR="${PROMOTE_CYCLE_STATE_DIR:-${RUNNER_TEMP:-/tmp}/promote-cycle-state}"
# Display-title prefix of a finish run (run-name in promote-main-to-stable.yml).
PROMOTE_CYCLE_FINISH_TITLE_PREFIX="Promote main to stable [cycle-finish]"
# Artifact the workflow's upload step publishes; a contract with the YAML.
PROMOTE_CYCLE_STATE_ARTIFACT="promote-cycle-state"
PROMOTE_CYCLE_STATE_FILE_NAME="promote-cycle-state.json"
# Gate-runs listing cached by guard 2b for the streak reader (one read a run).
PROMOTE_CYCLE_ASYNC_GATE_RUNS_JSON=""
# The start run a finish run carries on; the streak reader skips it as a tick.
PROMOTE_CYCLE_FINISH_START_RUN=""
# Marker step for a base_not_ancestor skip on heads/<stable> or on the release
# tag compare (guard 3) (issue #10886); a contract with the workflow YAML, like the two steps above.
PROMOTE_CYCLE_FORWARD_MERGE_MARKER_STEP="Record forward-merge-pending skip for the poller retry"
PROMOTE_CYCLE_FORWARD_MERGE_RETRY_ENABLED="${PROMOTE_CYCLE_FORWARD_MERGE_RETRY_ENABLED:-true}"
# Event-driven cycle start (promote-cycle P2, Refs #11258). The three marker
# step names below are a contract with the workflow YAML, like the steps above.
PROMOTE_CYCLE_EVENT_START_ENABLED="${PROMOTE_CYCLE_EVENT_START_ENABLED:-true}"
PROMOTE_CYCLE_IN_FLIGHT_MARKER_STEP="Record cycle-in-flight skip for the poller retry"
PROMOTE_CYCLE_DISPATCH_MARKER_STEP="Record cycle dispatch for the poller retry"
PROMOTE_CYCLE_GATE_FAILED_MARKER_STEP="Record smoke-gate failure for the poller retry"
# Marker step for a smoke gate cancelled because one of its jobs hit its own
# time limit (cause=job_timeout, issue #11869); a contract with the workflow
# YAML like the steps above, also gated by PROMOTE_CYCLE_EVENT_START_ENABLED.
PROMOTE_CYCLE_GATE_TIMEOUT_MARKER_STEP="Record smoke-gate timeout cancel for the poller retry"
# Issue #11980: marker step for a smoke gate that failed only through
# infrastructure faults (gate_failure_cause=infra); a contract with the
# workflow YAML like the steps above, also gated by event_start.
PROMOTE_CYCLE_GATE_INFRA_MARKER_STEP="Record smoke-gate infra failure for the poller retry"
# Display title of an infra retry run (run-name in promote-main-to-stable.yml
# with cycle_retry_reason=infra). Infra retries are counted by this title
# against PROMOTE_CYCLE_INFRA_RETRY_MAX, not the gate-cancel cap.
PROMOTE_CYCLE_INFRA_RETRY_TITLE="${PROMOTE_CYCLE_RETRY_TITLE} [infra]"
PROMOTE_CYCLE_INFRA_RETRY_MAX="${PROMOTE_CYCLE_INFRA_RETRY_MAX:-3}"
# Set by the workflow (true only for a cycle_retry_reason=infra retry run):
# exempts the run from the PROMOTE_CYCLE_MAX_ATTEMPTS per-tip budget.
PROMOTE_CYCLE_INFRA_RETRY_RUN="${PROMOTE_CYCLE_INFRA_RETRY_RUN:-false}"
if ! [[ "${PROMOTE_CYCLE_INFRA_RETRY_MAX}" =~ ^[1-9][0-9]?$ ]]; then
	echo "::warning::PROMOTE_CYCLE_INFRA_RETRY_MAX must be an integer from 1 to 99; using 3."
	PROMOTE_CYCLE_INFRA_RETRY_MAX=3
fi
# Set by the poller workflow only: a file the same job's "Process each tracking
# issue" step writes when it dispatched a verifying run this tick (empty
# default: no hold, as before).
PROMOTE_CYCLE_VERIFYING_DISPATCH_MARKER_FILE="${PROMOTE_CYCLE_VERIFYING_DISPATCH_MARKER_FILE:-}"
APPLY_ANALYSIS_DISPATCHER="${APPLY_ANALYSIS_DISPATCHER:-${SCRIPT_DIR}/apply_analysis_on_main.sh}"
PROMOTE_CYCLE_OPERATOR_STEP_HELPER="${PROMOTE_CYCLE_OPERATOR_STEP_HELPER:-${SCRIPT_DIR}/operator_step_issue.py}"
PROMOTE_CYCLE_PIN_ENABLED="${PROMOTE_CYCLE_PIN_ENABLED:-true}"
PROMOTE_CYCLE_FREEZE_MAX_SECS="${PROMOTE_CYCLE_FREEZE_MAX_SECS:-172800}"
if ! [[ "${PROMOTE_CYCLE_FREEZE_MAX_SECS}" =~ ^[0-9]+$ ]] || [ "${PROMOTE_CYCLE_FREEZE_MAX_SECS}" -lt 1 ]; then
	echo "::warning::PROMOTE_CYCLE_FREEZE_MAX_SECS must be a positive integer; using 172800."
	PROMOTE_CYCLE_FREEZE_MAX_SECS=172800
fi
PROMOTE_CYCLE_HOLD_RELEASE_ENABLED="${PROMOTE_CYCLE_HOLD_RELEASE_ENABLED:-true}"
PROMOTE_CYCLE_HOLD_MAX_HOURS="${PROMOTE_CYCLE_HOLD_MAX_HOURS:-24}"
# A bad optional variable must not stop the nightly cycle: warn and use 24.
# No leading zero (bash arithmetic would read it as octal) and at most 6
# digits, so the hours-to-seconds product cannot overflow.
if ! [[ "${PROMOTE_CYCLE_HOLD_MAX_HOURS}" =~ ^[1-9][0-9]{0,5}$ ]]; then
	echo "::warning::PROMOTE_CYCLE_HOLD_MAX_HOURS must be a positive integer; using 24."
	PROMOTE_CYCLE_HOLD_MAX_HOURS=24
fi
# Stall release settings (#11400), validated like the dispatcher's own copy.
APPLY_ANALYSIS_STALL_HOURS="${APPLY_ANALYSIS_STALL_HOURS:-24}"
if ! [[ "${APPLY_ANALYSIS_STALL_HOURS}" =~ ^(0|[1-9][0-9]{0,5})$ ]]; then
	echo "::warning::APPLY_ANALYSIS_STALL_HOURS must be an integer from 0 to 999999; using 24."
	APPLY_ANALYSIS_STALL_HOURS=24
fi
APPLY_ANALYSIS_MAX_PROJECTS="${APPLY_ANALYSIS_MAX_PROJECTS:-2}"
if ! [[ "${APPLY_ANALYSIS_MAX_PROJECTS}" =~ ^[1-9][0-9]{0,5}$ ]]; then
	echo "::warning::APPLY_ANALYSIS_MAX_PROJECTS must be a positive integer; using 2."
	APPLY_ANALYSIS_MAX_PROJECTS=2
fi
# Release-blocker reporters (Phase 2b, Refs #8291). Like the hold settings, a
# bad value warns and falls back: a reporter must never stop the cycle.
RELEASE_BLOCKER_HEAL_ENABLED="${RELEASE_BLOCKER_HEAL_ENABLED:-true}"
RELEASE_BLOCKER_CYCLE_SKIP_STREAK="${RELEASE_BLOCKER_CYCLE_SKIP_STREAK:-3}"
RELEASE_BLOCKER_UNTRUSTED_HOLD_SECS="${RELEASE_BLOCKER_UNTRUSTED_HOLD_SECS:-86400}"
RELEASE_BLOCKER_CYCLE_STALE_SECS="${RELEASE_BLOCKER_CYCLE_STALE_SECS:-259200}"
RELEASE_BLOCKER_HEAL_PY="${RELEASE_BLOCKER_HEAL_PY:-${SCRIPT_DIR}/workflow_failure_heal.py}"
# The cap of 10 bounds the job and log reads of the streak check.
if ! [[ "${RELEASE_BLOCKER_CYCLE_SKIP_STREAK}" =~ ^([1-9]|10)$ ]]; then
	release_blocker_streak_shown="$(printf '%s' "${RELEASE_BLOCKER_CYCLE_SKIP_STREAK}" | tr -cd 'A-Za-z0-9_.:+-')"
	echo "::warning::RELEASE_BLOCKER_CYCLE_SKIP_STREAK must be an integer from 1 to 10 (got '${release_blocker_streak_shown:0:40}'); using 3."
	RELEASE_BLOCKER_CYCLE_SKIP_STREAK=3
fi
for release_blocker_threshold_spec in RELEASE_BLOCKER_UNTRUSTED_HOLD_SECS:86400 RELEASE_BLOCKER_CYCLE_STALE_SECS:259200; do
	release_blocker_threshold_name="${release_blocker_threshold_spec%%:*}"
	release_blocker_threshold_default="${release_blocker_threshold_spec#*:}"
	if ! [[ "${!release_blocker_threshold_name}" =~ ^[0-9]{1,10}$ ]]; then
		release_blocker_threshold_shown="$(printf '%s' "${!release_blocker_threshold_name}" | tr -cd 'A-Za-z0-9_.:+-')"
		echo "::warning::${release_blocker_threshold_name} must be a non-negative integer (got '${release_blocker_threshold_shown:0:40}'); using ${release_blocker_threshold_default}."
		printf -v "${release_blocker_threshold_name}" '%s' "${release_blocker_threshold_default}"
	else
		# Canonical decimal: jq --argjson rejects leading zeros (0086400).
		printf -v "${release_blocker_threshold_name}" '%d' "$((10#${!release_blocker_threshold_name}))"
	fi
done
# Human latch labels (all in .github/ai/label_contract.v1.json). A fixed list,
# not a repo variable, so configuration cannot widen what gets released.
PROMOTE_CYCLE_HOLD_LATCH_LABELS=(ai:harness-broken ai:validation-failed ai:security-pass-failed ai:blocked ai:needs-human)
# Fixed names shared with promote_candidate_follow.sh and the poller.
PROMOTE_CYCLE_PIN_BRANCH="promote-candidate"
PROMOTE_CYCLE_PIN_TAG="promote-cycle-frozen"
# Reusable workflows whose support ref must follow promote-candidate (phase 1).
PROMOTE_CYCLE_PIN_REUSABLE_WORKFLOWS=(cancel_on_pr_close check_failure_triage clarify implement issue_pr_status memory_maintenance orchestrate_clarify_respond orchestrate_poll orchestrate plan review_autofix validate workflow_failure_heal)
GITHUB_RUN_ID="${GITHUB_RUN_ID:-0}"
CYCLE_BASELINE_MARKER="apply-analysis-cycle-baseline-sha"
# Same setting the poller and the dispatcher use: only marker comments from
# github-actions[bot] or these author_associations are cycle state.
COMPREHENSIVE_CYCLE_MARKER_TRUSTED_ASSOCIATIONS="${COMPREHENSIVE_CYCLE_MARKER_TRUSTED_ASSOCIATIONS:-OWNER,MEMBER,COLLABORATOR}"

for required_env in GITHUB_REPOSITORY GH_TOKEN; do
	if [ -z "${!required_env:-}" ]; then
		echo "::error::promote_main_cycle.sh requires ${required_env}."
		exit 1
	fi
done
for numeric_env in PROMOTE_CYCLE_GATE_WAIT_SECS PROMOTE_CYCLE_GATE_WAIT_HORIZON_SECS PROMOTE_CYCLE_GATE_IDLE_WAIT_SECS PROMOTE_CYCLE_GATE_POLL_SECS PROMOTE_CYCLE_MIN_DOCS PROMOTE_CYCLE_MAX_ATTEMPTS; do
	if ! [[ "${!numeric_env}" =~ ^[0-9]+$ ]] || [ "${!numeric_env}" -lt 1 ]; then
		echo "::error::${numeric_env} must be a positive integer (got '${!numeric_env}')."
		exit 1
	fi
done

emit_output()
{
	if [ -n "${GITHUB_OUTPUT:-}" ]; then
		printf '%s=%s\n' "$1" "$2" >> "${GITHUB_OUTPUT}"
	fi
}

skip_cycle()
{
	local reason="$1"
	local detail="${2:-}"
	# Release-blocker reporters (Phase 2b): before the skip line, never fatal.
	release_blocker_on_skip "${reason}" "${detail}" || true
	# Stable branch diverged from main: name the forward-merge PR (#9919).
	promote_cycle_forward_merge_pending "${reason}" "${detail}" || true
	echo "PROMOTE_CYCLE_SKIPPED reason=${reason}${detail:+ ${detail}}"
	emit_output outcome "skipped:${reason}"
	exit 0
}

fail_cycle()
{
	local reason="$1"
	local detail="${2:-}"
	echo "PROMOTE_CYCLE_FAILED reason=${reason}${detail:+ ${detail}}"
	emit_output outcome "failed:${reason}"
	exit 1
}

# sanitize_gate_name <name>: whitespace becomes "_", only [A-Za-z0-9._:()/-]
# is kept, at most 80 characters, and an empty result becomes "unknown". Job
# and step names come from workflow YAML and must not add log fields.
sanitize_gate_name()
{
	local cleaned
	cleaned="$(printf '%s' "${1:-}" | tr '[:space:]' '_' | tr -cd 'A-Za-z0-9._:()/-' | cut -c1-80 || true)"
	printf '%s' "${cleaned:-unknown}"
}

# gate_failure_jobs_read <run_id> (issue #11980): the one jobs read of a
# failed gate run (at most 2 attempts), shared by gate_failure_location and
# gate_failure_infra_cause. Prints the JSON; returns 1 when the read fails.
gate_failure_jobs_read()
{
	local run_id="$1" jobs_json=""
	local jobs_attempts="${GH_RETRY_MAX_ATTEMPTS:-2}"
	if ! [[ "${jobs_attempts}" =~ ^[0-9]+$ ]] || [ "${jobs_attempts}" -gt 2 ] || [ "${jobs_attempts}" -lt 1 ]; then
		jobs_attempts=2
	fi
	[[ "${run_id}" =~ ^[0-9]+$ ]] || return 1
	if ! jobs_json="$(GH_RETRY_MAX_ATTEMPTS="${jobs_attempts}" gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/runs/${run_id}/jobs?per_page=100" 2>/dev/null)"; then
		echo "::notice::promote cycle: jobs read for smoke-gate run ${run_id} failed; failed job and step are logged as unknown" >&2
		return 1
	fi
	printf '%s' "${jobs_json}"
}

# gate_failure_location <run_id> [jobs_json]: prints "failed_job=<j> failed_step=<s>" for
# the first failed (or timed-out) job of the gate run and its first failed
# step, with "unknown" for anything that cannot be read. Never fails. Issue
# #11980: with a second argument (the shared jobs read, empty when it
# failed) no jobs read is made here.
gate_failure_location()
{
	local run_id="$1"
	local jobs_json="" located="" job_name="" step_name="" jobs_given="false"
	if [ "$#" -ge 2 ]; then
		jobs_json="${2:-}"
		jobs_given="true"
	fi
	# Cap this diagnostic read at 2 attempts so a failing jobs read cannot
	# hold up the failure exit (gh_retry defaults to 5 attempts).
	local jobs_attempts="${GH_RETRY_MAX_ATTEMPTS:-2}"
	if ! [[ "${jobs_attempts}" =~ ^[0-9]+$ ]] || [ "${jobs_attempts}" -gt 2 ] || [ "${jobs_attempts}" -lt 1 ]; then
		jobs_attempts=2
	fi
	# API-call audit (CLAUDE.md §15 / unattended §14): the calls this run
	# already makes are the self-runs listing, the in-flight issues listing,
	# the default-branch ref, the stable tag ref and tag object reads, the
	# compare read, the operator-step search/issues and issue-comments reads,
	# the gate idle check, the before-dispatch listing and the poll loop's
	# actions/workflows/<gate>/runs listing. None of them returns job or step
	# data (workflow-run objects carry only status and conclusion), so one
	# jobs read is needed. It is made only on the failure path; a successful
	# gate makes no extra call (a cancelled gate makes the reads of
	# gate_cancel_cause below instead).
	if [ "${jobs_given}" != "true" ] && [[ "${run_id}" =~ ^[0-9]+$ ]]; then
		jobs_json="$(GH_RETRY_MAX_ATTEMPTS="${jobs_attempts}" gate_failure_jobs_read "${run_id}")" || jobs_json=""
	fi
	if [ -n "${jobs_json}" ]; then
		located="$(printf '%s' "${jobs_json}" | jq -r '
			[.jobs[]? | select(.conclusion == "failure" or .conclusion == "timed_out")]
			| first // empty
			| [(.name // ""), ([.steps[]? | select(.conclusion == "failure")] | first | .name // "")]
			| map(tostring | gsub("\\s"; "_"))
			| @tsv' 2>/dev/null || true)"
	fi
	if [ -n "${located}" ]; then
		job_name="${located%%$'\t'*}"
		step_name="${located#*$'\t'}"
	fi
	printf 'failed_job=%s failed_step=%s\n' "$(sanitize_gate_name "${job_name}")" "$(sanitize_gate_name "${step_name}")"
}

# gate_failure_infra_cause <run_id> <jobs_json> (issue #11980): prints why a
# failed gate run failed: infra, other or unknown. Only the failed jobs
# (failure or timed_out) count; more than 3 gives other. A failed job is an
# infrastructure fault when its log (\r and ANSI codes stripped, as in
# gate_cancel_cause) shows
#   (a) `run #<id> concluded cancelled` (scripts/dispatch_and_watch_workflow_run.sh:
#       a helper run it watched was cancelled), or
#   (b) `GH_API_RETRY outcome=gave_up kind=<k> bucket=core status=403|429 `
#       (scripts/gh_helpers.sh: the core rate limit ran out),
# or, failing that, when one of the newest 3 watched child runs it links
# (https://github.com/<this repository>/actions/runs/<id>; other
# repositories' URLs are ignored) shows (b) in the log of its first failed job.
# infra only when every failed job has such evidence: a real failure next to an
# infrastructure fault is never retried as infra. A failed job without evidence
# gives other; a failed read, or a job without a numeric id, gives unknown
# (never retried as infra: fail closed). Log text is untrusted: it is only
# matched with fixed patterns, and run ids are taken as digits only.
# API calls (§14 audit): none of the listings this script reads carries log
# data, and the shared jobs read carries none either, so job-log reads are
# needed. At most 9 reads in total (job logs, child jobs reads, child job
# logs), only for a failed gate; reaching the budget with evidence still
# missing gives unknown.
gate_failure_infra_cause()
{
	local run_id="$1" jobs_json="${2:-}"
	local failed_ids="" failed_count=0 job_id="" log_file="" clean_file="" child_ids="" child_id="" child_jobs="" child_job_id=""
	local reads=0 read_budget=9 job_has_evidence="false" repo_re=""
	local infra_cancel_re='run #[0-9]+ concluded cancelled([^A-Za-z0-9_]|$)'
	local infra_rate_re='GH_API_RETRY outcome=gave_up kind=[a-z_]+ bucket=core status=(403|429) '
	local jobs_attempts="${GH_RETRY_MAX_ATTEMPTS:-2}"
	if ! [[ "${jobs_attempts}" =~ ^[0-9]+$ ]] || [ "${jobs_attempts}" -gt 2 ] || [ "${jobs_attempts}" -lt 1 ]; then
		jobs_attempts=2
	fi
	if ! [[ "${run_id}" =~ ^[0-9]{1,20}$ ]] || [ -z "${jobs_json}" ] \
		|| ! printf '%s' "${jobs_json}" | jq -e '(.jobs | type) == "array"' >/dev/null 2>&1; then
		printf 'unknown\n'
		return 0
	fi
	if ! failed_ids="$(printf '%s' "${jobs_json}" | jq -r '.jobs[] | select(type == "object" and ((.conclusion // "") == "failure" or (.conclusion // "") == "timed_out")) | ((.id // "-") | tostring | if . == "" then "-" else . end)' 2>/dev/null)"; then
		printf 'unknown\n'
		return 0
	fi
	failed_count="$(printf '%s' "${failed_ids}" | grep -c . || true)"
	[[ "${failed_count}" =~ ^[0-9]+$ ]] || failed_count=0
	if [ "${failed_count}" -eq 0 ] || [ "${failed_count}" -gt 3 ]; then
		printf 'other\n'
		return 0
	fi
	repo_re="$(printf '%s' "${GITHUB_REPOSITORY}" | sed 's/[.]/\\./g')"
	if ! log_file="$(mktemp 2>/dev/null)" || ! clean_file="$(mktemp 2>/dev/null)"; then
		[ -z "${log_file}" ] || rm -f "${log_file}"
		printf 'unknown\n'
		return 0
	fi
	while IFS= read -r job_id; do
		[ -n "${job_id}" ] || continue
		if ! [[ "${job_id}" =~ ^[0-9]{1,20}$ ]] || [ "${reads}" -ge "${read_budget}" ]; then
			rm -f "${log_file}" "${clean_file}"
			printf 'unknown\n'
			return 0
		fi
		reads=$((reads + 1))
		# gh-loop-ok: at most 3 failed gate jobs, inside the 9-read budget
		if ! GH_RETRY_MAX_ATTEMPTS="${jobs_attempts}" gh_retry gh api --allow-escape-sequences "repos/${GITHUB_REPOSITORY}/actions/jobs/${job_id}/logs" > "${log_file}" 2>/dev/null; then
			rm -f "${log_file}" "${clean_file}"
			printf 'unknown\n'
			return 0
		fi
		tr -d '\r' < "${log_file}" | sed -E 's/\x1b\[[0-9;]*[A-Za-z]//g' > "${clean_file}" 2>/dev/null || true
		if grep -qE "${infra_cancel_re}|${infra_rate_re}" "${clean_file}"; then
			continue
		fi
		# The newest 3 distinct watched run ids of this repository.
		child_ids="$(grep -oE "https://github\.com/${repo_re}/actions/runs/[0-9]{1,20}" "${clean_file}" | sed 's#.*/##' | tac | awk '!seen[$0]++' | head -n 3 || true)"
		job_has_evidence="false"
		while IFS= read -r child_id; do
			[[ "${child_id}" =~ ^[0-9]{1,20}$ ]] || continue
			if [ "${reads}" -ge "${read_budget}" ]; then
				rm -f "${log_file}" "${clean_file}"
				printf 'unknown\n'
				return 0
			fi
			reads=$((reads + 1))
			# gh-loop-ok: at most 3 watched child runs per job, inside the 9-read budget
			if ! child_jobs="$(GH_RETRY_MAX_ATTEMPTS="${jobs_attempts}" gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/runs/${child_id}/jobs?per_page=100" 2>/dev/null)" \
				|| ! child_job_id="$(printf '%s' "${child_jobs}" | jq -r 'if (.jobs | type) == "array" then ([.jobs[] | select(type == "object" and ((.conclusion // "") == "failure" or (.conclusion // "") == "timed_out"))] | first | ((.id // "") | tostring)) else error("no jobs") end' 2>/dev/null)"; then
				rm -f "${log_file}" "${clean_file}"
				printf 'unknown\n'
				return 0
			fi
			[[ "${child_job_id}" =~ ^[0-9]{1,20}$ ]] || continue
			if [ "${reads}" -ge "${read_budget}" ]; then
				rm -f "${log_file}" "${clean_file}"
				printf 'unknown\n'
				return 0
			fi
			reads=$((reads + 1))
			# gh-loop-ok: one log per watched child run, inside the 9-read budget
			if ! GH_RETRY_MAX_ATTEMPTS="${jobs_attempts}" gh_retry gh api --allow-escape-sequences "repos/${GITHUB_REPOSITORY}/actions/jobs/${child_job_id}/logs" > "${log_file}" 2>/dev/null; then
				rm -f "${log_file}" "${clean_file}"
				printf 'unknown\n'
				return 0
			fi
			if grep -qE "${infra_rate_re}" < <(tr -d '\r' < "${log_file}" | sed -E 's/\x1b\[[0-9;]*[A-Za-z]//g'); then
				job_has_evidence="true"
				break
			fi
		done <<< "${child_ids}"
		if [ "${job_has_evidence}" != "true" ]; then
			rm -f "${log_file}" "${clean_file}"
			printf 'other\n'
			return 0
		fi
	done <<< "${failed_ids}"
	rm -f "${log_file}" "${clean_file}"
	printf 'infra\n'
	return 0
}

# Issue #10924: same prefix as DISPATCH_WATCH_RUNNER_WAIT_STEP_PREFIX in
# scripts/dispatch_and_watch_workflow_run.sh (tests/test_promote_main_cycle.py
# checks they match). A gate job that fails only through steps named with it
# ended on its own runner wait and is not a real failure.
PROMOTE_CYCLE_RUNNER_WAIT_STEP_PREFIX="RUNNER_WAIT_ONLY:"

# gate_wait_expired_real_failures <run_id> (issue #10924): prints two
# numbers, "<real> <runner_wait_evidence>". real: gate jobs with a real
# failure: a job that ended failure or timed_out, or has a failed step, unless
# every failed step starts with PROMOTE_CYCLE_RUNNER_WAIT_STEP_PREFIX and the
# job is not timed_out (the rw_only rule of dispatch_watch_stop_release_gate,
# copied), or its exact name is in DISPATCH_WATCH_STOP_IGNORE_JOBS (default
# `workflow-log-analysis-test`, the same non-blocking list the gate's own
# runner-wait stop leaves out). runner_wait_evidence: jobs queued without a
# runner plus rw_only jobs. A third number, watch_waits, counts in_progress
# jobs whose in_progress step is a watched-run wait ("Wait for ..." in its
# name): the gate's waits no longer count their watched run's runner wait, so
# a gate stretched by queued child runs shows its own job in_progress with a
# runner (issue #10924 review); the caller pairs it with
# gate_wait_expired_repo_queued. Prints "<real> <runner_wait_evidence>
# <watch_waits>". Returns 1 when the jobs cannot be read. API calls: 1 jobs
# read (at most 2 attempts), only when the gate wait ran out with the gate
# still running; no listing this script already reads carries job data.
gate_wait_expired_real_failures()
{
	local run_id="$1" jobs_json="" real_count=""
	local jobs_attempts="${GH_RETRY_MAX_ATTEMPTS:-2}"
	local expired_ignore="${DISPATCH_WATCH_STOP_IGNORE_JOBS-workflow-log-analysis-test}"
	if ! [[ "${jobs_attempts}" =~ ^[0-9]+$ ]] || [ "${jobs_attempts}" -gt 2 ] || [ "${jobs_attempts}" -lt 1 ]; then
		jobs_attempts=2
	fi
	[[ "${run_id}" =~ ^[0-9]{1,20}$ ]] || return 1
	jobs_json="$(GH_RETRY_MAX_ATTEMPTS="${jobs_attempts}" gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/runs/${run_id}/jobs?per_page=100" 2>/dev/null)" || return 1
	real_count="$(printf '%s' "${jobs_json}" | jq -er --arg stop_ignore "${expired_ignore}" --arg rw_prefix "${PROMOTE_CYCLE_RUNNER_WAIT_STEP_PREFIX}" '
		def rw_only: [.steps[]? | select(.conclusion == "failure" or .conclusion == "timed_out")] as $fs | (.conclusion != "timed_out") and ($fs | length) > 0 and all($fs[]; (.name // "") | tostring | startswith($rw_prefix));
		def failed: .conclusion == "failure" or .conclusion == "timed_out" or any(.steps[]?; .conclusion == "failure" or .conclusion == "timed_out");
		([$stop_ignore | splits("\\s+") | select(length > 0)]) as $ig
		| .jobs | if type == "array" then
			[.[] | select((((.name // "") | tostring) as $n | any($ig[]; . == $n)) | not)] as $counted
			| "\([$counted[] | select(failed) | select(rw_only | not)] | length) \(([$counted[] | select((.status // "") == "queued" and ((.runner_name // "") == ""))] | length) + ([$counted[] | select(failed) | select(rw_only)] | length)) \([$counted[] | select((.status // "") == "in_progress" and any(.steps[]?; (.status // "") == "in_progress" and ((.name // "") | tostring | test("wait for"; "i"))))] | length)"
		else error("no jobs") end' 2>/dev/null)" || return 1
	[[ "${real_count}" =~ ^[0-9]+\ [0-9]+\ [0-9]+$ ]] || return 1
	printf '%s\n' "${real_count}"
}

# gate_wait_expired_repo_queued <watch_waits> <since_epoch> (issue #10924
# review): returns 0 when a gate job is still in a watched-run wait step
# (watch_waits > 0) and this repository, where the gate's watched runs live
# (the cycle dispatches the gate without test_repo), has at least one queued
# run created at or after since_epoch (the gate dispatch): the hosted-runner
# queue, not the gate, is what is still pending. Runs queued before the gate
# started never count, wedged (zombie) runs included: the gate wait is far
# shorter than ZOMBIE_RUN_MAX_QUEUED_HOURS. A run must also have been queued
# for at least PROMOTE_CYCLE_GATE_REPO_QUEUED_MIN_AGE_SECS (default 300; 0
# turns the age check off), so a run queued only for a moment in a busy
# repository is not evidence (issue #10924 review). Prints the count on success.
# Fail closed: a missing since_epoch, or a failed or malformed read, returns
# 1 (no evidence). API calls: 1 queued-runs read (created>= filter,
# per_page=100, counted again client-side on created_at), only at gate wait
# expiry with no real failure and no other evidence. Audited: the
# runner-wait check before the gate (release_gate_oldest_queued_wait) reads
# queued runs hours earlier, and the jobs read above carries no repo queue.
gate_wait_expired_repo_queued()
{
	local watch_waits="${1:-0}" since_epoch="${2:-}" since_iso="" queued_json="" queued_count=""
	local queued_min_age="${PROMOTE_CYCLE_GATE_REPO_QUEUED_MIN_AGE_SECS:-300}" queued_upto=0
	[[ "${watch_waits}" =~ ^[0-9]+$ ]] && [ "${watch_waits}" -gt 0 ] || return 1
	[[ "${since_epoch}" =~ ^[0-9]{1,12}$ ]] || return 1
	[[ "${queued_min_age}" =~ ^[0-9]{1,6}$ ]] || queued_min_age=300
	queued_min_age=$(( 10#${queued_min_age} ))
	# -1 disables the upper bound (min age 0); else the newest created_at that counts.
	queued_upto=-1
	[ "${queued_min_age}" -eq 0 ] || queued_upto=$(( $(date +%s) - queued_min_age ))
	since_iso="$(date -u -d "@${since_epoch}" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null)" || return 1
	queued_json="$(timeout 20 gh api -X GET "repos/${GITHUB_REPOSITORY}/actions/runs" -f status=queued -f "created=>=${since_iso}" -f per_page=100 2>/dev/null)" || return 1
	queued_count="$(printf '%s' "${queued_json}" | jq -r --argjson since "${since_epoch}" --argjson upto "${queued_upto}" 'if type == "object" and (.workflow_runs | type) == "array" then [.workflow_runs[] | select(type == "object") | (((.created_at // "") | tostring | sub("\\.[0-9]+Z$"; "Z")) | (try fromdateiso8601 catch 0)) | select(. >= $since and ($upto < 0 or . <= $upto))] | length else empty end' 2>/dev/null || true)"
	[[ "${queued_count}" =~ ^[0-9]+$ ]] && [ "${queued_count}" -gt 0 ] || return 1
	printf '%s\n' "${queued_count}"
}

# gate_cancel_cause <run_id> (issue #10266): prints why a cancelled gate run
# was cancelled. runner_wait: a job cancelled in one of the gate's watch steps
# logged `RELEASE_GATE_RUNNER_WAIT outcome=cancel_requested gate_run=<run_id>`
# (scripts/dispatch_and_watch_workflow_run.sh: the gate stopped itself for a
# long runner wait). job_timeout (issue #11869): no runner-wait line, every
# log read succeeded, and a cancelled job's check run carries the failure
# annotation "... has exceeded the maximum execution time ..." (the job hit
# its own timeout-minutes). other: every read succeeded and neither was found
# (a person or another run cancelled it). unknown: a read failed. runner_wait
# keeps priority over job_timeout. Never fails.
# The watch-step names are the ones workflow_failure_heal_intake.sh treats as
# watch steps. API calls (cancelled path only): 1 jobs read (at most 2
# attempts, as gate_failure_location) + at most 6 job-log reads; it stops at
# the first match. Then, only when no log matched and none failed, at most 6
# check-run annotation reads (at most 2 attempts each), stopping at the first
# match. No listing this script already reads carries job, log or annotation
# data (§14 audit), so these reads are needed; they run once per cancelled
# gate.
gate_cancel_cause()
{
	local run_id="$1"
	local jobs_json="" candidates="" job_id="" step_name="" log_file="" read_failed="false" checked=0
	local jobs_attempts="${GH_RETRY_MAX_ATTEMPTS:-2}"
	if ! [[ "${jobs_attempts}" =~ ^[0-9]+$ ]] || [ "${jobs_attempts}" -gt 2 ] || [ "${jobs_attempts}" -lt 1 ]; then
		jobs_attempts=2
	fi
	if ! [[ "${run_id}" =~ ^[0-9]{1,20}$ ]]; then
		printf 'unknown\n'
		return 0
	fi
	if ! jobs_json="$(GH_RETRY_MAX_ATTEMPTS="${jobs_attempts}" gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/runs/${run_id}/jobs?per_page=100" 2>/dev/null)" \
		|| ! printf '%s' "${jobs_json}" | jq -e '(.jobs | type) == "array"' >/dev/null 2>&1; then
		printf 'unknown\n'
		return 0
	fi
	if ! candidates="$(printf '%s' "${jobs_json}" | jq -r '.jobs[]? | select((.conclusion // "") == "cancelled")
		| [((.id // "") | tostring), ([.steps[]? | select((.conclusion // "") == "cancelled")] | first | .name // "" | tostring | gsub("[\\t\\r\\n]"; " "))]
		| @tsv' 2>/dev/null)"; then
		printf 'unknown\n'
		return 0
	fi
	if ! log_file="$(mktemp 2>/dev/null)"; then
		printf 'unknown\n'
		return 0
	fi
	while IFS=$'\t' read -r job_id step_name; do
		[[ "${job_id}" =~ ^[0-9]{1,20}$ ]] || continue
		case "${step_name}" in
			"Phase 4: Wait for review & autofix to complete"|"Dispatch & watch — "*|"Dispatch internal-orchestrate.yml with multi-issue project"|"Dispatch internal-validate.yml standalone"|"Wait for clarify→plan→implement (alt-model)") ;;
			*) continue ;;
		esac
		if [ "${checked}" -ge 6 ]; then
			# Candidates left unread: not proven foreign, so unknown, not other.
			read_failed="true"
			break
		fi
		checked=$((checked + 1))
		# Job logs carry ANSI colour codes; gh rejects them without
		# --allow-escape-sequences (as in release_blocker_check_skip_streak).
		if ! GH_RETRY_MAX_ATTEMPTS="${jobs_attempts}" gh_retry gh api --allow-escape-sequences "repos/${GITHUB_REPOSITORY}/actions/jobs/${job_id}/logs" > "${log_file}" 2>/dev/null; then
			read_failed="true"
			continue
		fi
		# The line must start with the marker (after the log timestamp) and
		# name this gate run; process substitution keeps an early grep exit
		# from failing the match under pipefail.
		if grep -qE "^[^ ]+ RELEASE_GATE_RUNNER_WAIT outcome=cancel_requested gate_run=${run_id}( |\$)" < <(tr -d '\r' < "${log_file}" | sed -E 's/\x1b\[[0-9;]*[A-Za-z]//g'); then
			rm -f "${log_file}"
			printf 'runner_wait\n'
			return 0
		fi
	done <<< "${candidates}"
	rm -f "${log_file}"
	if [ "${read_failed}" = "true" ]; then
		printf 'unknown\n'
		return 0
	fi
	# Issue #11869: no runner-wait evidence and every log read succeeded. A
	# job that hit its own timeout-minutes looks like a manual cancel in the
	# jobs list; GitHub records it only as a failure-level check-run
	# annotation ("The job running on runner <name> has exceeded the maximum
	# execution time of <N> minutes."), so read the annotations of at most 6
	# cancelled jobs, in jobs-list order, and stop at the first match. The
	# check-run id is the trailing digits of check_run_url (an Actions job id
	# is its check-run id, the fallback). A failed or non-array read gives
	# unknown; more than 6 cancelled jobs with no match stay other.
	local timeout_candidates="" check_run_id="" annotations_json="" timeout_match="" annotations_failed="false" annotation_reads=0
	if ! timeout_candidates="$(printf '%s' "${jobs_json}" | jq -r '.jobs[]? | select((.conclusion // "") == "cancelled")
		| (((.check_run_url // "") | tostring | (try capture("/(?<id>[0-9]{1,20})$").id catch "") // "") as $cr
			| if $cr != "" then $cr else ((.id // "") | tostring) end)' 2>/dev/null)"; then
		printf 'unknown\n'
		return 0
	fi
	while IFS= read -r check_run_id; do
		[[ "${check_run_id}" =~ ^[0-9]{1,20}$ ]] || continue
		if [ "${annotation_reads}" -ge 6 ]; then
			break
		fi
		annotation_reads=$((annotation_reads + 1))
		if ! annotations_json="$(GH_RETRY_MAX_ATTEMPTS="${jobs_attempts}" gh_retry gh api "repos/${GITHUB_REPOSITORY}/check-runs/${check_run_id}/annotations?per_page=100" 2>/dev/null)"; then
			annotations_failed="true"
			continue
		fi
		if ! timeout_match="$(printf '%s' "${annotations_json}" | jq -r 'if type == "array" then ([.[] | select(type == "object" and (.annotation_level // "") == "failure" and (((.message // "") | tostring) | contains("has exceeded the maximum execution time")))] | length) else error("not an array") end' 2>/dev/null)" \
			|| ! [[ "${timeout_match}" =~ ^[0-9]+$ ]]; then
			annotations_failed="true"
			continue
		fi
		if [ "${timeout_match}" -gt 0 ]; then
			printf 'job_timeout\n'
			return 0
		fi
	done <<< "${timeout_candidates}"
	if [ "${annotations_failed}" = "true" ]; then
		printf 'unknown\n'
	else
		printf 'other\n'
	fi
	return 0
}

is_truthy()
{
	case "$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')" in
		1|true|yes|on) return 0 ;;
		*) return 1 ;;
	esac
}

# promote_cycle_pending_fixes_line [dir]: print one log-only line
#   PROMOTE_CYCLE_PENDING_FIXES count=<n|unknown> refs=<#id,...[,+more]|none>
# count is the number of <dir>/*.md fragments (default changelog.d) whose
# first line is exactly "<!-- changelog: fixed -->" (a trailing CR ignored);
# refs lists the leading "<1-12 digits>-" issue/PR prefix of each counted
# filename, sorted, deduplicated and capped at 20 entries (",+more" when
# capped). Files without that prefix count but are not listed. An unreadable directory prints count=unknown.
# Heuristic only: the cycle checks out main, which can be ahead of the pinned
# candidate, and a release's fragment deletion reaches main only through the
# forward merge. Zero API calls; always returns 0 so it never fails the cycle.
# Output carries only integers and #<digits> tokens, never file content.
# Refs #11684 (issue #11758).
promote_cycle_pending_fixes_line()
{
	local pfl_dir="${1:-changelog.d}"
	local pfl_file=""
	local pfl_first=""
	local pfl_base=""
	local pfl_count=0
	local pfl_refs=""
	local pfl_idx=0
	local -a pfl_ids=()
	local -a pfl_sorted=()
	if [ ! -d "${pfl_dir}" ] || [ ! -r "${pfl_dir}" ] || [ ! -x "${pfl_dir}" ]; then
		echo "PROMOTE_CYCLE_PENDING_FIXES count=unknown refs=none"
		return 0
	fi
	for pfl_file in "${pfl_dir}"/*.md; do
		[ -f "${pfl_file}" ] || continue
		pfl_first=""
		# Group the read so a failed open of an unreadable fragment is silenced too.
		# Same parsing as auto_release_pending_fixes_report
		# (scripts/auto_release_stable.sh): bounded read, CR stripped,
		# "<digits>-" prefix normalized base 10, so both lines agree.
		{ IFS= read -r -n 64 pfl_first < "${pfl_file}"; } 2>/dev/null || true
		pfl_first="${pfl_first%$'\r'}"
		[ "${pfl_first}" = "<!-- changelog: fixed -->" ] || continue
		pfl_count=$(( pfl_count + 1 ))
		pfl_base="${pfl_file##*/}"
		if [[ "${pfl_base}" =~ ^([0-9]{1,12})- ]]; then
			pfl_ids+=("$(( 10#${BASH_REMATCH[1]} ))")
		fi
	done
	if [ "${#pfl_ids[@]}" -gt 0 ]; then
		mapfile -t pfl_sorted < <(printf '%s\n' "${pfl_ids[@]}" | sort -n -u) || true
	fi
	for pfl_idx in "${!pfl_sorted[@]}"; do
		if [ "${pfl_idx}" -ge 20 ]; then
			pfl_refs="${pfl_refs},+more"
			break
		fi
		[[ "${pfl_sorted[${pfl_idx}]}" =~ ^[0-9]+$ ]] || continue
		if [ -n "${pfl_refs}" ]; then
			pfl_refs="${pfl_refs},#${pfl_sorted[${pfl_idx}]}"
		else
			pfl_refs="#${pfl_sorted[${pfl_idx}]}"
		fi
	done
	echo "PROMOTE_CYCLE_PENDING_FIXES count=${pfl_count} refs=${pfl_refs:-none}"
	return 0
}

# is_code_path <path>: 0 when the path counts as a code change.
is_code_path()
{
	local p="$1"
	case "${p}" in
		CLAUDE.md|*/CLAUDE.md|.claude/*|*/.claude/*|README.md|unattended_system_instructions.md|ai_pipeline.md|agents.md|AGENTS.md|codex.md|probably_unnecessary_but_read_if_stuck.md|agents.d/*) return 0 ;;
	esac
	case "${p}" in
		analysis/*|ai-memory/*|docs/*|tests/e2e_smoke_canary.txt|CHANGELOG.md|*.md) return 1 ;;
	esac
	return 0
}

# code_changes_between <base_sha> <head_sha>
# Sets CODE_CHANGES_OUT to the code paths changed between the two commits
# (one per line), or to "" when only non-code paths changed. Returns 2 on
# API failure. Runs in the main shell (no command substitution) so the
# callers' skip_cycle exits really exit. A compare payload truncated by
# GitHub (300 files / 250 commits) is treated as a code change: better a
# spurious cycle than a missed one.
# CODE_CHANGES_OLDEST_COMMIT_AT gets the committer date of the first commit
# in the compare payload (the oldest one GitHub returned) on an `ahead`
# status, else "" (read by the cycle_stale reporter).
# CODE_CHANGES_TOTAL_COMMITS gets the payload's total_commits (digits only,
# else "") and CODE_CHANGES_BASE_COMMIT_AT the base commit's committer date
# (author date as fallback, else ""), for every status that returns after the
# compare read (read by the PROMOTE_CYCLE_STABLE_LAG line, issue #11907).
CODE_CHANGES_OUT=""
CODE_CHANGES_OLDEST_COMMIT_AT=""
CODE_CHANGES_TOTAL_COMMITS=""
CODE_CHANGES_BASE_COMMIT_AT=""
code_changes_between()
{
	local base="$1"
	local head="$2"
	local payload
	CODE_CHANGES_OUT=""
	CODE_CHANGES_STATUS=""
	CODE_CHANGES_OLDEST_COMMIT_AT=""
	CODE_CHANGES_TOTAL_COMMITS=""
	CODE_CHANGES_BASE_COMMIT_AT=""
	if ! payload="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/compare/${base}...${head}")"; then
		return 2
	fi
	local status total_commits file_count
	status="$(printf '%s' "${payload}" | jq -r '.status // empty')"
	total_commits="$(printf '%s' "${payload}" | jq -r '.total_commits // 0')"
	file_count="$(printf '%s' "${payload}" | jq -r '(.files // []) | length')"
	CODE_CHANGES_STATUS="${status}"
	# Same payload, no extra API call (issue #11907). A missing total_commits
	# stays "" (logged as unknown), unlike the total_commits local above.
	local cc_lag_total cc_lag_base_at
	cc_lag_total="$(printf '%s' "${payload}" | jq -r '.total_commits // empty | tostring' 2>/dev/null || true)"
	if [[ "${cc_lag_total}" =~ ^[0-9]{1,9}$ ]]; then
		CODE_CHANGES_TOTAL_COMMITS="${cc_lag_total}"
	fi
	cc_lag_base_at="$(printf '%s' "${payload}" | jq -r '.base_commit.commit.committer.date // .base_commit.commit.author.date // empty | tostring' 2>/dev/null || true)"
	if [[ "${cc_lag_base_at}" =~ ^[0-9A-Za-z:.+-]{1,40}$ ]]; then
		CODE_CHANGES_BASE_COMMIT_AT="${cc_lag_base_at}"
	fi
	case "${status}" in
		ahead)
			CODE_CHANGES_OLDEST_COMMIT_AT="$(printf '%s' "${payload}" | jq -r '(.commits // [])[0]? | (.commit.committer.date // .commit.author.date // empty) | tostring' 2>/dev/null || true)"
			;;
		identical|behind)
			return 0
			;;
		*)
			# `diverged` (or an unknown status): head does not descend from
			# base, so the promotion's fast-forward preflight would refuse it
			# anyway. Skip now instead of spending a smoke gate and a proving
			# run on a tip that cannot be promoted.
			return 3
			;;
	esac
	if [ "${file_count}" -ge 300 ] || [ "${total_commits}" -ge 250 ]; then
		CODE_CHANGES_OUT="(compare payload truncated: ${file_count} files, ${total_commits} commits — treated as a code change)"
		return 0
	fi
	local path
	while IFS= read -r path; do
		[ -n "${path}" ] || continue
		if is_code_path "${path}"; then
			CODE_CHANGES_OUT+="${path}"$'\n'
		fi
	done < <(printf '%s' "${payload}" | jq -r '(.files // [])[] | .filename, (.previous_filename // empty)')
	CODE_CHANGES_OUT="${CODE_CHANGES_OUT%$'\n'}"
	return 0
}

resolve_tag_commit()
{
	local tag="$1"
	local ref_json object_type object_sha tag_ref_error_file
	tag_ref_error_file="$(mktemp)"
	if ! ref_json="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/git/ref/tags/${tag}" 2>"${tag_ref_error_file}")"; then
		if grep -qE '(^|[^0-9])404([^0-9]|$)' "${tag_ref_error_file}"; then
			rm -f "${tag_ref_error_file}"
			return 1
		fi
		cat "${tag_ref_error_file}" >&2
		rm -f "${tag_ref_error_file}"
		return 2
	fi
	rm -f "${tag_ref_error_file}"
	object_type="$(printf '%s' "${ref_json}" | jq -r '.object.type // empty' 2>/dev/null || true)"
	object_sha="$(printf '%s' "${ref_json}" | jq -r '.object.sha // empty' 2>/dev/null || true)"
	if [ "${object_type}" = "tag" ] && [[ "${object_sha}" =~ ^[0-9a-f]{40}$ ]]; then
		gh_retry gh api "repos/${GITHUB_REPOSITORY}/git/tags/${object_sha}" | jq -er '.object.sha | select(test("^[0-9a-f]{40}$"))'
	elif [ "${object_type}" = "commit" ]; then
		[[ "${object_sha}" =~ ^[0-9a-f]{40}$ ]] || return 2
		printf '%s\n' "${object_sha}"
	else
		return 2
	fi
}

# last_cycle_baseline_sha [with_time]: the baseline SHA recorded by the most
# recent cycle (any outcome), or empty. Exit 2 when the search failed. With
# `with_time` it prints "<sha> <created_at>" (the marker comment's creation
# time, possibly empty) for the cycle_stale reporter; without it the output
# is the bare SHA.
# The search matches any comment body, so each candidate issue's comments
# are re-read and only a marker posted by github-actions[bot] or a trusted
# author_association counts; a stray comment cannot fake a completed cycle.
last_cycle_baseline_sha()
{
	local query numbers issue_number sha
	local with_time="false"
	if [ "${1:-}" = "with_time" ]; then
		with_time="true"
	fi
	query="repo:${GITHUB_REPOSITORY} is:issue label:ai:orchestrator-tracking in:comments \"${CYCLE_BASELINE_MARKER}:\""
	if ! numbers="$(gh_retry gh api -X GET search/issues -f "q=${query}" -f sort=created -f order=desc -f per_page=10 2>/dev/null | jq -r '.items[]?.number | select(. != null)')"; then
		return 2
	fi
	[ -n "${numbers}" ] || return 0
	while IFS= read -r issue_number; do
		[[ "${issue_number}" =~ ^[0-9]+$ ]] || continue
		if ! sha="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/issues/${issue_number}/comments?per_page=100" \
			| jq -r --arg m "${CYCLE_BASELINE_MARKER}" --arg trusted "${COMPREHENSIVE_CYCLE_MARKER_TRUSTED_ASSOCIATIONS}" --arg with_time "${with_time}" '
				($trusted | split(",") | map(ascii_upcase | gsub("^\\s+|\\s+$"; ""))) as $ok
				| [.[]? | select((.user.login // "") == "github-actions[bot]" or (((.author_association // "") | ascii_upcase) as $a | $ok | index($a)) != null)
					| ((.created_at // "") | tostring) as $at
					| .body // "" | capture("(?m)^" + $m + ": (?<sha>[0-9a-f]{40})")? | {sha: .sha, at: $at}] | last // empty
				| if $with_time == "true" then "\(.sha) \(.at | gsub("[^0-9A-Za-z:.+-]"; ""))" else .sha end')"; then
			return 2
		fi
		if [ -n "${sha}" ]; then
			printf '%s\n' "${sha}"
			return 0
		fi
		echo "::warning::Tracking issue #${issue_number} matched the cycle-baseline marker only in comments from untrusted authors; ignoring it." >&2
	done <<< "${numbers}"
	return 0
}

# require_code_changes <base_sha> <head_sha> <skip_reason>
# Exits the cycle (skip) unless a code path changed between the commits.
require_code_changes()
{
	local rc
	set +e
	code_changes_between "$1" "$2"
	rc=$?
	set -e
	if [ "${rc}" -eq 3 ]; then
		# Right after a release the stable tag is the stable branch tip, so a
		# main that lacks the forward-merge stops here, before
		# require_stable_branch_ancestor. Same retry marker (issue #10886): the
		# poller dispatches only once the stable branch is an ancestor of main.
		if [ -n "${tag_commit:-}" ] && [ "$1" = "${tag_commit}" ]; then
			emit_output stable_branch_diverged true
		fi
		skip_cycle base_not_ancestor "base=$1 head=$2 status=${CODE_CHANGES_STATUS:-unknown}"
	fi
	if [ "${rc}" -ne 0 ]; then
		skip_cycle guard_unavailable "compare=$1...$2"
	fi
	if [ -z "${CODE_CHANGES_OUT}" ]; then
		skip_cycle "$3" "base=$1 head=$2"
	fi
}

# resolve_stable_branch_commit: prints the stable branch tip (heads/, never
# the tag of the same name). Exit 2 on any failure, a missing branch included.
resolve_stable_branch_commit()
{
	local sha
	if ! sha="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/git/ref/heads/${PROMOTE_CYCLE_STABLE_BRANCH}" 2>/dev/null | jq -r '.object.sha // empty' 2>/dev/null)"; then
		return 2
	fi
	[[ "${sha}" =~ ^[0-9a-f]{40}$ ]] || return 2
	printf '%s\n' "${sha}"
}

# require_stable_branch_ancestor <head_sha> <known_compared_base>
# Exits the cycle (skip) unless the stable branch is an ancestor of
# <head_sha> (identical or ahead), because promote-main-to-stable.yml can
# only fast-forward it (#7888). <known_compared_base> is a commit that
# require_code_changes already compared with <head_sha> (diverged and
# behind were skipped there), so a branch at that commit needs no second
# compare. Runs in the main shell so skip_cycle really exits.
# API calls: 1 ref read, +1 compare when neither shortcut applies.
require_stable_branch_ancestor()
{
	local head="$1"
	local known_base="${2:-}"
	local branch_sha rc saved_out saved_status
	set +e
	branch_sha="$(resolve_stable_branch_commit)"
	rc=$?
	set -e
	if [ "${rc}" -ne 0 ]; then
		skip_cycle guard_unavailable "lookup=branch:${PROMOTE_CYCLE_STABLE_BRANCH}"
	fi
	if [ "${branch_sha}" = "${head}" ]; then
		return 0
	fi
	if [ -n "${known_base}" ] && [ "${branch_sha}" = "${known_base}" ]; then
		return 0
	fi
	# code_changes_between overwrites the tag-compare globals the caller logs.
	saved_out="${CODE_CHANGES_OUT}"
	saved_status="${CODE_CHANGES_STATUS:-}"
	set +e
	code_changes_between "${branch_sha}" "${head}"
	rc=$?
	set -e
	if [ "${rc}" -eq 3 ] || { [ "${rc}" -eq 0 ] && [ "${CODE_CHANGES_STATUS:-}" != "ahead" ] && [ "${CODE_CHANGES_STATUS:-}" != "identical" ]; }; then
		# Issue #10886: the workflow's forward-merge marker step reads this, so
		# the poller can retry once the forward-merge PR lands. Only this
		# base_not_ancestor skip (a stable BRANCH main lacks) and the release
		# tag one in require_code_changes emit it.
		emit_output stable_branch_diverged true
		skip_cycle base_not_ancestor "base=${branch_sha} head=${head} status=${CODE_CHANGES_STATUS:-unknown} ref=heads/${PROMOTE_CYCLE_STABLE_BRANCH}"
	fi
	if [ "${rc}" -ne 0 ]; then
		skip_cycle guard_unavailable "compare=${branch_sha}...${head}"
	fi
	CODE_CHANGES_OUT="${saved_out}"
	CODE_CHANGES_STATUS="${saved_status}"
	return 0
}

# tick_operator_steps <tag_commit>: tick ai:operator-step entries whose merge
# commit the `stable` tag now includes (plan item 4d). Always returns 0.
tick_operator_steps()
{
	local tag_sha="$1"
	local helper="${PROMOTE_CYCLE_OPERATOR_STEP_HELPER}"
	local tick_output tick_rc
	local -a fetch_args=(--quiet --filter=tree:0)
	if ! [[ "${tag_sha}" =~ ^[0-9a-f]{40}$ ]]; then
		echo "::warning::Operator-step tick skipped: invalid stable commit."
		return 0
	fi
	if [ ! -f "${helper}" ]; then
		echo "::warning::Operator-step tick skipped: ${helper} is missing."
		return 0
	fi
	# The cycle checkout is shallow; the ancestor check needs commit history
	# (no trees or blobs). A full clone rejects --unshallow, so ask first.
	if [ "$(git rev-parse --is-shallow-repository 2>/dev/null || true)" = "true" ]; then
		fetch_args+=(--unshallow)
	fi
	if ! git fetch "${fetch_args[@]}" origin "+refs/tags/${PROMOTE_CYCLE_STABLE_TAG}:refs/tags/${PROMOTE_CYCLE_STABLE_TAG}" "${PROMOTE_CYCLE_DEFAULT_BRANCH}" >/dev/null 2>&1; then
		echo "::warning::Operator-step tick: commit history fetch failed; entries whose commits are missing stay open."
	fi
	set +e
	tick_output="$(PYTHONDONTWRITEBYTECODE=1 python3 "${helper}" tick --repo "${GITHUB_REPOSITORY}" --stable-sha "${tag_sha}" --repo-dir "${REPO_ROOT}" 2>&1)"
	tick_rc=$?
	set -e
	if [ "${tick_rc}" -ne 0 ]; then
		echo "::warning::Operator-step tick failed (rc=${tick_rc}): $(printf '%s' "${tick_output}" | tr '\r\n' '  ' | cut -c1-300)"
		return 0
	fi
	printf '%s\n' "${tick_output}"
	return 0
}

# --- Pinned mode (phase 3) ----------------------------------------------------
# API calls (§14): pre-flight makes 1 read (branches/promote-candidate). A
# freeze makes 1 tag-ref read, 2 POSTs (tag object, tag ref) and 1 branch
# PATCH; +1 tag-object read and 1 DELETE when a stale tag exists; +1 branch
# read, 1 compare, 1 POST and 1 tag-ref PATCH when the follower already moved
# the branch past the main tip. The EXIT trap adds 1 DELETE on a skip or fail.
# None of these runs inside a loop.
pin_mode=false
pin_candidate_sha=""
PIN_PREFLIGHT_REASON=""
PIN_FREEZE_DETAIL=""
PIN_TAG_CREATED=false
# Set by promote_cycle_hold_guard when it released a parked tracking issue.
PROMOTE_CYCLE_HOLD_RELEASED_ISSUES=""
# Set once a hold-release alert timed out; later alerts this tick are skipped
# so the waits cannot add up against the job cap.
PROMOTE_CYCLE_HOLD_ALERT_TIMED_OUT=false

is_http_404()
{
	grep -qE '(^|[^0-9])404([^0-9]|$)' "$1" 2>/dev/null
}

# pin_preflight: 0 when pinned mode can run; else sets PIN_PREFLIGHT_REASON.
pin_preflight()
{
	PIN_PREFLIGHT_REASON=""
	if [ "$(printf '%s' "${PROMOTE_CYCLE_PIN_ENABLED}" | tr '[:upper:]' '[:lower:]')" = "false" ]; then
		PIN_PREFLIGHT_REASON=disabled
		return 1
	fi
	# A released parked cycle may still own the shared freeze tag, and its
	# poller deletes the tag when it ends; never share the tag with it.
	if [ -n "${PROMOTE_CYCLE_HOLD_RELEASED_ISSUES}" ]; then
		PIN_PREFLIGHT_REASON=released_cycle_holds_pin
		return 1
	fi
	local -a wrappers=()
	local name unpinned branch_json protected err_file
	shopt -s nullglob
	wrappers=(.github/workflows/internal-*.yml)
	shopt -u nullglob
	if [ "${#wrappers[@]}" -eq 0 ]; then
		PIN_PREFLIGHT_REASON=wrappers_not_pinned
		return 1
	fi
	# A wrapper whose reusable-workflow calls are all local
	# (uses: ./.github/workflows/...) runs the YAML and scripts of its own
	# commit and is not part of the pinned pipeline, so it does not have to
	# name promote-candidate (internal-sync-ai-labels.yml; the same exception
	# as INTERNAL_LOCAL_CALLERS in tests/test_promote_candidate_follow.py).
	# Every reusable-workflow call of a wrapper must be local or name
	# @promote-candidate, and a wrapper needs at least one such call: a
	# wrapper mixing a @promote-candidate call with a call at another ref
	# (e.g. @main) keeps the cycle unpinned too, and the log names it.
	local pin_uses_any_re="^[[:space:]]*(-[[:space:]]+)?uses:[[:space:]]*[\"']?[^[:space:]#]*\.github/workflows/"
	local pin_uses_local_re="^[[:space:]]*(-[[:space:]]+)?uses:[[:space:]]*[\"']?\./\.github/workflows/"
	# A pinned call names @promote-candidate as the whole ref of the uses:
	# value: only a closing quote, whitespace or a # comment may follow, so
	# "@main # @promote-candidate" and "@promote-candidate-2" do not count.
	local pin_uses_pinned_re="^[[:space:]]*(-[[:space:]]+)?uses:[[:space:]]*[\"']?[^[:space:]#\"']*@promote-candidate[\"']?[[:space:]]*(#.*)?$"
	local pin_uses_all pin_uses_other
	unpinned=""
	for name in "${wrappers[@]}"; do
		pin_uses_all="$(grep -cE "${pin_uses_any_re}" "${name}" 2>/dev/null || true)"
		# Calls that are neither local nor at @promote-candidate. An
		# unreadable wrapper gives an empty pin_uses_all and stays rejected.
		pin_uses_other="$(grep -E "${pin_uses_any_re}" "${name}" 2>/dev/null | grep -vE "${pin_uses_local_re}" | grep -vcE "${pin_uses_pinned_re}" || true)"
		if [ "${pin_uses_all:-0}" -gt 0 ] && [ "${pin_uses_other:-1}" = "0" ]; then
			continue
		fi
		# Name every rejected wrapper, not only the first one.
		echo "pin_preflight: wrapper without @promote-candidate: ${name}" >&2
		unpinned="${name}"
	done
	if [ -n "${unpinned}" ]; then
		PIN_PREFLIGHT_REASON=wrappers_not_pinned
		return 1
	fi
	for name in "${PROMOTE_CYCLE_PIN_REUSABLE_WORKFLOWS[@]}"; do
		if [ ! -f ".github/workflows/${name}.yml" ] || ! grep -q 'source=promote_candidate' ".github/workflows/${name}.yml"; then
			PIN_PREFLIGHT_REASON=support_not_pinned
			return 1
		fi
	done
	err_file="$(mktemp)"
	if ! branch_json="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/branches/${PROMOTE_CYCLE_PIN_BRANCH}" 2>"${err_file}")"; then
		if is_http_404 "${err_file}"; then
			PIN_PREFLIGHT_REASON=branch_missing
		else
			PIN_PREFLIGHT_REASON=branch_lookup_failed
		fi
		rm -f "${err_file}"
		return 1
	fi
	rm -f "${err_file}"
	protected="$(printf '%s' "${branch_json}" | jq -r '.protected // false' 2>/dev/null || true)"
	if [ "${protected}" != "true" ]; then
		PIN_PREFLIGHT_REASON=branch_unprotected
		return 1
	fi
	return 0
}

# pin_delete_tag: 0 when the freeze tag is gone (deleted or already absent).
pin_delete_tag()
{
	local err_file
	err_file="$(mktemp)"
	if gh_retry gh api -X DELETE "repos/${GITHUB_REPOSITORY}/git/refs/tags/${PROMOTE_CYCLE_PIN_TAG}" >/dev/null 2>"${err_file}"; then
		rm -f "${err_file}"
		return 0
	fi
	if is_http_404 "${err_file}" || grep -qiE '(^|[^0-9])422([^0-9]|$)|does not exist' "${err_file}"; then
		rm -f "${err_file}"
		return 0
	fi
	rm -f "${err_file}"
	return 1
}

# pin_release_freeze: EXIT trap after the freeze; never changes the exit code.
pin_release_freeze()
{
	[ "${PIN_TAG_CREATED}" = "true" ] || return 0
	if pin_delete_tag; then
		PIN_TAG_CREATED=false
		echo "Released the ${PROMOTE_CYCLE_PIN_TAG} tag (the cycle stopped before dispatching its proving run)."
	else
		echo "::warning::Could not delete the ${PROMOTE_CYCLE_PIN_TAG} tag; the next cycle or the follower's age limit removes it."
	fi
	return 0
}

# pin_create_tag_object <commit_sha>: prints the new annotated tag object SHA.
pin_create_tag_object()
{
	local frozen_at run_id
	frozen_at="$(date +%s)"
	run_id="${GITHUB_RUN_ID}"
	[[ "${run_id}" =~ ^[0-9]+$ ]] || run_id=0
	gh api -X POST "repos/${GITHUB_REPOSITORY}/git/tags" \
		-f "tag=${PROMOTE_CYCLE_PIN_TAG}" \
		-f "message=frozen_at=${frozen_at} cycle_run=${run_id}" \
		-f "object=$1" \
		-f "type=commit" 2>/dev/null | jq -er '.sha | select(test("^[0-9a-f]{40}$"))'
}

# pin_freeze <main_tip>: 0 frozen (pin_candidate_sha set, EXIT trap armed);
# 1 failed (PIN_FREEZE_DETAIL set; caller runs unpinned). A tag race skips the
# cycle with cycle_in_flight. Never call in a command substitution.
pin_freeze()
{
	local tip="$1"
	local err_file tag_ref_json tag_obj frozen_at age_note tag_obj_sha branch_tip compare_status new_obj
	PIN_FREEZE_DETAIL=""
	err_file="$(mktemp)"
	# Guards 1-2 showed no other cycle job and no labelled tracking issue, so a
	# tag that still exists is stale. (A tick that released a parked issue
	# never reaches here: pin_preflight runs it unpinned.)
	if tag_ref_json="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/git/ref/tags/${PROMOTE_CYCLE_PIN_TAG}" 2>"${err_file}")"; then
		age_note="age=unknown"
		tag_obj="$(printf '%s' "${tag_ref_json}" | jq -r 'if (.object.type // "") == "tag" then .object.sha else empty end' 2>/dev/null || true)"
		if [[ "${tag_obj}" =~ ^[0-9a-f]{40}$ ]]; then
			frozen_at="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/git/tags/${tag_obj}" 2>/dev/null | jq -r '.message // ""' 2>/dev/null | sed -nE 's/^frozen_at=([0-9]+)( .*)?$/\1/p' | head -n 1 || true)"
			if [[ "${frozen_at}" =~ ^[0-9]+$ ]]; then
				age_note="age=$(( $(date +%s) - frozen_at ))s"
			fi
		fi
		echo "::warning::Stale ${PROMOTE_CYCLE_PIN_TAG} tag with no cycle in flight (${age_note}, limit ${PROMOTE_CYCLE_FREEZE_MAX_SECS}s); deleting it."
		if ! pin_delete_tag; then
			rm -f "${err_file}"
			PIN_FREEZE_DETAIL=stale_tag_delete
			return 1
		fi
		echo "PROMOTE_CYCLE_PIN outcome=stale_tag_deleted ${age_note}"
	elif ! is_http_404 "${err_file}"; then
		rm -f "${err_file}"
		PIN_FREEZE_DETAIL=tag_lookup
		return 1
	fi
	if ! tag_obj_sha="$(pin_create_tag_object "${tip}")"; then
		rm -f "${err_file}"
		PIN_FREEZE_DETAIL=tag_object_create
		return 1
	fi
	# One attempt: a retried ref create is not idempotent.
	if ! gh api -X POST "repos/${GITHUB_REPOSITORY}/git/refs" -f "ref=refs/tags/${PROMOTE_CYCLE_PIN_TAG}" -f "sha=${tag_obj_sha}" >/dev/null 2>"${err_file}"; then
		if grep -qi 'already exists' "${err_file}"; then
			rm -f "${err_file}"
			skip_cycle cycle_in_flight "tag=${PROMOTE_CYCLE_PIN_TAG}"
		fi
		rm -f "${err_file}"
		# GitHub may have created the ref even though the response failed;
		# guards 1-2 showed no other cycle owns it, so remove it (idempotent).
		pin_delete_tag || echo "::warning::Could not delete a possibly created ${PROMOTE_CYCLE_PIN_TAG} tag; the next cycle or the follower's age limit removes it."
		PIN_FREEZE_DETAIL=tag_ref_create
		return 1
	fi
	PIN_TAG_CREATED=true
	trap pin_release_freeze EXIT
	if gh api -X PATCH "repos/${GITHUB_REPOSITORY}/git/refs/heads/${PROMOTE_CYCLE_PIN_BRANCH}" -f "sha=${tip}" -F force=false >/dev/null 2>"${err_file}"; then
		rm -f "${err_file}"
		pin_candidate_sha="${tip}"
		return 0
	fi
	rm -f "${err_file}"
	# Not a fast-forward: the follower may already have moved the branch past
	# the tip read at cycle start. Then the branch tip is the candidate.
	branch_tip="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/git/ref/heads/${PROMOTE_CYCLE_PIN_BRANCH}" 2>/dev/null | jq -r '.object.sha // empty' 2>/dev/null || true)"
	if ! [[ "${branch_tip}" =~ ^[0-9a-f]{40}$ ]]; then
		PIN_FREEZE_DETAIL=branch_patch
		return 1
	fi
	if [ "${branch_tip}" = "${tip}" ]; then
		pin_candidate_sha="${tip}"
		return 0
	fi
	compare_status="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/compare/${tip}...${branch_tip}" 2>/dev/null | jq -r '.status // empty' 2>/dev/null || true)"
	if [ -z "${compare_status}" ]; then
		PIN_FREEZE_DETAIL=compare_unavailable
		return 1
	fi
	if [ "${compare_status}" != "ahead" ]; then
		PIN_FREEZE_DETAIL=branch_not_fast_forward
		return 1
	fi
	if ! new_obj="$(pin_create_tag_object "${branch_tip}")"; then
		PIN_FREEZE_DETAIL=candidate_tag_object
		return 1
	fi
	# Re-points the tag ref (never a branch) at the new tag object.
	if ! gh api -X PATCH "repos/${GITHUB_REPOSITORY}/git/refs/tags/${PROMOTE_CYCLE_PIN_TAG}" -f "sha=${new_obj}" -F force=true >/dev/null 2>&1; then
		PIN_FREEZE_DETAIL=candidate_tag_ref
		return 1
	fi
	pin_candidate_sha="${branch_tip}"
	echo "PROMOTE_CYCLE_PIN outcome=candidate_advanced main_tip=${tip} candidate=${branch_tip}"
	return 0
}

# --- Bounded hold (stuck-states P4) -------------------------------------------

# promote_cycle_hold_alert <text>: best-effort WARNING; never fails the cycle.
# tg_send_msg's curl has no time limit, so the send runs in the background and
# is abandoned after 30 seconds.
promote_cycle_hold_alert()
{
	local pid waited=0 limit=150
	if [ "${PROMOTE_CYCLE_HOLD_ALERT_TIMED_OUT}" = "true" ]; then
		echo "::warning::promote_main_cycle: an earlier hold-release alert timed out; this one is not sent" >&2
		return 0
	fi
	if type tg_send_msg >/dev/null 2>&1; then
		( tg_send_msg "$1" WARNING >/dev/null 2>&1 || true ) &
		pid=$!
		# 150 polls of 0.2 s = 30 s.
		while kill -0 "${pid}" 2>/dev/null && [ "${waited}" -lt "${limit}" ]; do
			sleep 0.2
			waited=$((waited + 1))
		done
		if kill -0 "${pid}" 2>/dev/null; then
			pkill -P "${pid}" 2>/dev/null || true
			kill "${pid}" 2>/dev/null || true
			PROMOTE_CYCLE_HOLD_ALERT_TIMED_OUT=true
			echo "::warning::promote_main_cycle: hold-release alert timed out after 30s; not sent" >&2
		fi
		wait "${pid}" 2>/dev/null || true
	else
		echo "::warning::promote_main_cycle: tg_helpers.sh not available; hold-release alert not sent" >&2
	fi
	return 0
}

# promote_cycle_forward_merge_pending <skip_reason> <skip_detail>
# A base_not_ancestor skip on the stable BRANCH (detail ref=heads/<stable>)
# means stable holds a commit main lacks, which the forward-merge fallback PR
# (auto/forward-merge-stable-*, merge commit only) is meant to bring in. On
# 2026-11-22 such a PR (#9891) sat green and unmerged while the cycle skipped
# silently. This prints PROMOTE_CYCLE_FORWARD_MERGE_PENDING and sends one
# best-effort WARNING naming the open PR(s). Runs at most once per tick, is
# always called as `|| true` (errexit is off here, so every step is checked),
# and never changes the skip, its output or the exit code.
# API calls (§14): 1 REST read, only on this skip path. Audited: nothing else
# in this script lists pull requests (guard 2's issues listing is
# label-filtered tracking issues and drops PRs). One page of 100 open PRs
# into the default branch; a forward-merge PR beyond it is missed, which is
# acceptable for a best-effort alert. Fail open: a failed read logs
# prs=lookup_failed and the alert says so.
promote_cycle_forward_merge_pending_done="false"
promote_cycle_forward_merge_pending()
{
	local fm_reason="${1:-}" fm_detail="${2:-}"
	local fm_base="unknown" fm_head="unknown" fm_pulls_json="" fm_numbers="" fm_prs="" fm_num="" fm_list_text="" fm_text=""
	[ "${fm_reason}" = "base_not_ancestor" ] || return 0
	case " ${fm_detail}" in
		*" ref=heads/"*) ;;
		*) return 0 ;;
	esac
	[ "${promote_cycle_forward_merge_pending_done}" = "true" ] && return 0
	promote_cycle_forward_merge_pending_done="true"
	if [[ " ${fm_detail}" =~ \ base=([0-9a-f]{40})( |$) ]]; then
		fm_base="${BASH_REMATCH[1]}"
	fi
	if [[ " ${fm_detail}" =~ \ head=([0-9a-f]{40})( |$) ]]; then
		fm_head="${BASH_REMATCH[1]}"
	fi
	# Only same-repo heads: a fork can name its branch auto/forward-merge-stable-*
	# and must never be named in an alert that asks an operator to merge it.
	# URLs are built from the repo and the number, never copied from html_url.
	if fm_pulls_json="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/pulls?state=open&base=${PROMOTE_CYCLE_DEFAULT_BRANCH}&per_page=100" 2>/dev/null)" \
		&& fm_numbers="$(printf '%s' "${fm_pulls_json}" | jq -r --arg repo "${GITHUB_REPOSITORY}" '
			if type == "array" then . else error("not an array") end
			| .[]
			| select(type == "object")
			| select((((.head // {}) | .ref // "") | tostring | startswith("auto/forward-merge-stable-"))
				and ((((.head // {}) | .repo // {}) | if type == "object" then (.full_name // "") else "" end) == $repo))
			| (.number // empty) | tostring' 2>/dev/null)"; then
		while IFS= read -r fm_num; do
			[[ "${fm_num}" =~ ^[1-9][0-9]{0,9}$ ]] || continue
			fm_prs+="${fm_num},"
			fm_list_text+=" #${fm_num} $(release_blocker_safe "${GITHUB_SERVER_URL:-https://github.com}")/${GITHUB_REPOSITORY}/pull/${fm_num};"
		done <<< "${fm_numbers}"
		fm_prs="${fm_prs%,}"
		if [ -z "${fm_prs}" ]; then
			fm_prs="none"
			fm_list_text=" No open forward-merge PR: check forward-merge-stable-to-main.yml runs."
		else
			fm_list_text=" Open forward-merge PR(s):${fm_list_text}"
		fi
	else
		fm_prs="lookup_failed"
		fm_list_text=" Forward-merge PR lookup failed: check the open PRs into ${PROMOTE_CYCLE_DEFAULT_BRANCH} and forward-merge-stable-to-main.yml runs."
	fi
	echo "PROMOTE_CYCLE_FORWARD_MERGE_PENDING prs=${fm_prs} base=${fm_base} head=${fm_head} ref=heads/${PROMOTE_CYCLE_STABLE_BRANCH}"
	fm_text="Promote cycle skipped in ${GITHUB_REPOSITORY}: ${PROMOTE_CYCLE_STABLE_BRANCH} (${fm_base}) is not an ancestor of ${PROMOTE_CYCLE_DEFAULT_BRANCH} (${fm_head}).${fm_list_text} Merge with 'Create a merge commit' (never squash or rebase); the promote cycle stays skipped until ${PROMOTE_CYCLE_STABLE_BRANCH} is an ancestor of ${PROMOTE_CYCLE_DEFAULT_BRANCH}."
	promote_cycle_hold_alert "${fm_text}" || true
	return 0
}

# promote_cycle_hold_history <owner> <name> <issue_number>...
# Batching contract (§14):
#   input   up to 100 issue numbers (guard 2's listing is per_page=100), each
#           matching ^[1-9][0-9]*$; owner and name matching ^[A-Za-z0-9_.-]+$.
#   output  the raw GraphQL response on stdout; one alias i<n> per issue with
#           its number and its last 100 LABELED_EVENT timeline items.
#   calls   exactly 1 (gh api graphql through gh_retry).
#   failure non-zero exit; the caller keeps every candidate holding (fail
#           closed), never a per-issue fallback loop.
# Audited calls: guard 2's REST issues listing carries current labels only, no
# label-event times, and no other call in this script returns timeline data.
promote_cycle_hold_history()
{
	local owner="$1"
	local name="$2"
	shift 2
	local aliases="" issue_number count=0 query response err_file err_line
	if ! [[ "${owner}" =~ ^[A-Za-z0-9_.-]+$ ]] || ! [[ "${name}" =~ ^[A-Za-z0-9_.-]+$ ]]; then
		return 1
	fi
	for issue_number in "$@"; do
		[[ "${issue_number}" =~ ^[1-9][0-9]*$ ]] || return 1
		count=$((count + 1))
		aliases+=" i${issue_number}:issue(number:${issue_number}){number timelineItems(itemTypes:[LABELED_EVENT],last:100){pageInfo{hasPreviousPage} nodes{... on LabeledEvent{createdAt label{name}}}}}"
	done
	if [ "${count}" -lt 1 ] || [ "${count}" -gt 100 ]; then
		return 1
	fi
	query="query(\$owner:String!,\$name:String!){repository(owner:\$owner,name:\$name){${aliases} }}"
	err_file="$(mktemp)" || return 1
	if ! response="$(gh_retry gh api graphql -f query="${query}" -f owner="${owner}" -f name="${name}" 2>"${err_file}")"; then
		# One short, single-line reason (auth, rate limit, query error): the last
		# stderr line, without a leading workflow-command prefix.
		err_line="$(grep -v '^[[:space:]]*$' "${err_file}" 2>/dev/null | tail -n1 | sed 's/^::[a-z]*:://' | tr -d '\r' | tr -c '[:print:]' ' ' | cut -c1-120 | tr -s ':' | sed 's/::/: :/g' || true)"
		rm -f "${err_file}"
		echo "::warning::Promote cycle hold: GraphQL label history read failed: ${err_line:-no error output}" >&2
		return 1
	fi
	rm -f "${err_file}"
	if ! printf '%s' "${response}" | jq -e 'type == "object" and ((.data.repository? // null) | type) == "object"' >/dev/null 2>&1; then
		return 1
	fi
	printf '%s\n' "${response}"
}

# promote_cycle_hold_decide <listing_json> <history_json|""> <now_epoch> <cap_secs>
# Prints one line per listed issue, in listing order:
#   hold <n>                       no latch label: holds as before
#   release <n> <label> <age_secs> newest latch at least cap_secs old
#   keep <n> <reason>              latch_recent, or history_unverified /
#                                  history_incomplete / history_unparseable
# <label> is the latch label whose newest event sets the age: with several
# latch labels the newest event sets the age (D2); the age never falls back to
# the issue's creation time. The history goes to jq through a file, not argv,
# so a large response cannot hit the per-argument limit (MAX_ARG_STRLEN).
promote_cycle_hold_decide()
{
	local listing="$1"
	local history="${2:-}"
	local now="$3"
	local cap="$4"
	local latch_json hist_file rc=0
	[ -n "${history}" ] || history="null"
	latch_json="$(printf '%s\n' "${PROMOTE_CYCLE_HOLD_LATCH_LABELS[@]}" | jq -R . | jq -sc .)"
	hist_file="$(mktemp)" || return 1
	printf '%s' "${history}" > "${hist_file}"
	printf '%s' "${listing}" | jq -r \
		--argjson L "${latch_json}" \
		--slurpfile hist "${hist_file}" \
		--argjson now "${now}" \
		--argjson cap "${cap}" '
		(($hist[0]? // null) | (try .data.repository catch null) | if type == "object" then . else {} end) as $repo
		| .[]
		| select((.number | type) == "number")
		| . as $issue
		| ($issue.number) as $n
		| [$L[] as $l | select(any(($issue.labels // [])[]; . == $l)) | $l] as $present
		| if ($present | length) == 0 then "hold \($n)"
		  else
			($repo["i\($n)"]) as $node
			| if ($node | type) != "object" or ($node.number != $n) then "keep \($n) history_unverified"
			  else
				[(((($node.timelineItems // {}) | if type == "object" then . else {} end).nodes) // [])[]? | select(type == "object")] as $events
				| [$present[] as $l | [$events[] | select(((.label // {}) | if type == "object" then (.name // "") else "" end) == $l) | .createdAt]] as $per
				| if any($per[]; length == 0) then "keep \($n) history_incomplete"
				  else
					[$per[][] | (try (if type == "string" then fromdateiso8601 else null end) catch null)] as $times
					| if any($times[]; . == null) then "keep \($n) history_unparseable"
					  else
						([range(0; $present | length) as $k | {l: $present[$k], t: ([$per[$k][] | fromdateiso8601] | max)}] | max_by(.t)) as $newest
						| (($now - $newest.t) | floor) as $age
						| if $age >= $cap then "release \($n) \($newest.l) \($age)"
						  else "keep \($n) latch_recent" end
					  end
				  end
			  end
		  end' || rc=$?
	rm -f "${hist_file}"
	return "${rc}"
}

# promote_cycle_hold_stall_release <decisions>
# Stall release (#11400). Runs the dispatcher's stall-check-only mode once for
# every `hold <n>` decision and prints the decisions with each stalled issue
# turned into `release <n> in_flight_stalled <idle_secs>`. A missing, failed,
# disabled or malformed APPLY_ANALYSIS_STALL_CHECK line prints the decisions
# unchanged (fail closed: every issue keeps holding).
promote_cycle_hold_stall_release()
{
	local decisions="$1"
	local hold_csv stall_line stalled idle_pairs outcome
	hold_csv="$(printf '%s\n' "${decisions}" | awk '$1 == "hold" && $2 ~ /^[1-9][0-9]*$/ { print $2 }' | paste -sd, -)"
	if [ -z "${hold_csv}" ]; then
		printf '%s\n' "${decisions}"
		return 0
	fi
	# The check runs once; its stderr (warnings) reaches the job log as is.
	stall_line="$(APPLY_ANALYSIS_STALL_CHECK_ONLY=true \
		APPLY_ANALYSIS_STALL_CHECK_ISSUES="${hold_csv}" \
		APPLY_ANALYSIS_STALL_HOURS="${APPLY_ANALYSIS_STALL_HOURS}" \
		APPLY_ANALYSIS_MAX_PROJECTS="${APPLY_ANALYSIS_MAX_PROJECTS}" \
		GITHUB_OUTPUT="" \
		bash "${APPLY_ANALYSIS_DISPATCHER}" | sed -n '/^APPLY_ANALYSIS_STALL_CHECK /p' | tail -n 1)" || stall_line=""
	stalled="$(printf '%s\n' "${stall_line}" | sed -n 's/^APPLY_ANALYSIS_STALL_CHECK outcome=ok .*stalled=\([^ ]*\).*/\1/p')"
	idle_pairs="$(printf '%s\n' "${stall_line}" | sed -n 's/^APPLY_ANALYSIS_STALL_CHECK outcome=ok .*idle_secs=\([^ ]*\).*/\1/p')"
	if ! [[ "${stalled}" =~ ^([1-9][0-9]*(,[1-9][0-9]*)*|none)$ ]] || ! [[ "${idle_pairs}" =~ ^[1-9][0-9]*:[0-9]+(,[1-9][0-9]*:[0-9]+)*$ ]]; then
		outcome="$(printf '%s\n' "${stall_line}" | sed -n 's/^APPLY_ANALYSIS_STALL_CHECK outcome=\([a-z_]*\).*/\1/p')"
		echo "::warning::Promote cycle hold: stall check unavailable (${outcome:-missing}); keeping tracking issues ${hold_csv} holding." >&2
		printf '%s\n' "${decisions}"
		return 0
	fi
	printf '%s\n' "${decisions}" | awk -v stalled=",${stalled}," -v pairs=",${idle_pairs}," '
		$1 == "hold" && index(stalled, "," $2 ",") > 0 {
			p = index(pairs, "," $2 ":")
			if (p > 0) {
				rest = substr(pairs, p + length($2) + 2)
				idle = substr(rest, 1, index(rest, ",") - 1)
				if (idle ~ /^[0-9]+$/) { print "release " $2 " in_flight_stalled " idle; next }
			}
		}
		{ print }'
}

# promote_cycle_hold_guard <listing_json> <in_flight_csv>
# Guard 2 when tracking issues are open. Exits through skip_cycle while any
# issue still holds; returns 0 when every issue was released. Runs in the
# main shell so skip_cycle really exits. Disabled, or with no latch label on
# any listed issue, it behaves exactly as before (no extra API call).
promote_cycle_hold_guard()
{
	local listing="$1"
	local in_flight_csv="$2"
	local latch_json candidates history_json="" decisions now cap_secs remaining=""
	local action issue_number detail age hours listed_count decided_count=0 tag_err_file
	local -a candidate_list=()
	if ! is_truthy "${PROMOTE_CYCLE_HOLD_RELEASE_ENABLED}"; then
		skip_cycle cycle_in_flight "tracking_issues=${in_flight_csv}"
	fi
	latch_json="$(printf '%s\n' "${PROMOTE_CYCLE_HOLD_LATCH_LABELS[@]}" | jq -R . | jq -sc .)"
	candidates="$(printf '%s' "${listing}" | jq -r --argjson L "${latch_json}" '.[] | . as $i | select(any($L[]; . as $l | any(($i.labels // [])[]; . == $l))) | .number' 2>/dev/null || true)"
	if [ -z "${candidates}" ]; then
		# No latch label: with the stall release off this is today's skip.
		if [ "${APPLY_ANALYSIS_STALL_HOURS}" -eq 0 ]; then
			skip_cycle cycle_in_flight "tracking_issues=${in_flight_csv}"
		fi
		# Stall release on (#11400): every listed issue holds unless the stall
		# check below releases it; no label-history read is needed.
		if ! decisions="$(printf '%s' "${listing}" | jq -r '.[] | select((.number | type) == "number") | "hold \(.number)"' 2>/dev/null)"; then
			skip_cycle cycle_in_flight "tracking_issues=${in_flight_csv}"
		fi
	else
		mapfile -t candidate_list <<< "${candidates}"
		if ! history_json="$(promote_cycle_hold_history "${GITHUB_REPOSITORY%%/*}" "${GITHUB_REPOSITORY#*/}" "${candidate_list[@]}")"; then
			echo "::warning::Promote cycle hold: label history unavailable; keeping tracking issues $(printf '%s\n' "${candidate_list[@]}" | paste -sd, -) holding."
			history_json=""
		fi
		now="$(date -u +%s)"
		cap_secs=$((PROMOTE_CYCLE_HOLD_MAX_HOURS * 3600))
		if ! decisions="$(promote_cycle_hold_decide "${listing}" "${history_json}" "${now}" "${cap_secs}" 2>/dev/null)"; then
			echo "::warning::Promote cycle hold: could not evaluate the latch ages; keeping every tracking issue holding."
			skip_cycle cycle_in_flight "tracking_issues=${in_flight_csv}"
		fi
	fi
	listed_count="$(printf '%s' "${listing}" | jq -r 'length' 2>/dev/null || echo "")"
	# Project cap (#11400): at or above APPLY_ANALYSIS_MAX_PROJECTS open
	# tracking issues the cycle never adds another project. With holders left
	# the loop below gives today's skip; with every issue released the skip
	# keeps the stable cycle_in_flight reason (release-blocker classifiers key
	# on it). Below the cap, issues that would hold get the stall check.
	if [[ "${listed_count}" =~ ^[0-9]+$ ]] && [ "${listed_count}" -ge "${APPLY_ANALYSIS_MAX_PROJECTS}" ]; then
		if [ -n "${decisions}" ] && ! printf '%s\n' "${decisions}" | grep -qv '^release '; then
			skip_cycle cycle_in_flight "tracking_issues=${in_flight_csv} projects_at_cap=${listed_count}/${APPLY_ANALYSIS_MAX_PROJECTS}"
		fi
	elif [ "${APPLY_ANALYSIS_STALL_HOURS}" -gt 0 ] && printf '%s\n' "${decisions}" | grep -q '^hold '; then
		decisions="$(promote_cycle_hold_stall_release "${decisions}")"
	fi
	# While the freeze tag exists the follower keeps promote-candidate (which
	# every internal-*.yml wrapper calls) on the parked cycle's candidate, so a
	# new cycle would run old pipeline code: keep holding until the tag is gone.
	# With pinning off the follower ignores the tag. 1 read, only on a release.
	if printf '%s\n' "${decisions}" | grep -q '^release ' \
		&& [ "$(printf '%s' "${PROMOTE_CYCLE_PIN_ENABLED}" | tr '[:upper:]' '[:lower:]')" != "false" ]; then
		tag_err_file="$(mktemp)"
		if gh_retry gh api "repos/${GITHUB_REPOSITORY}/git/ref/tags/${PROMOTE_CYCLE_PIN_TAG}" >/dev/null 2>"${tag_err_file}"; then
			rm -f "${tag_err_file}"
			echo "::warning::Promote cycle hold: a tracking issue is past the latch cap, but the ${PROMOTE_CYCLE_PIN_TAG} tag still freezes ${PROMOTE_CYCLE_PIN_BRANCH}; keeping every tracking issue holding."
			skip_cycle cycle_in_flight "tracking_issues=${in_flight_csv} tag=${PROMOTE_CYCLE_PIN_TAG}"
		fi
		if ! is_http_404 "${tag_err_file}"; then
			rm -f "${tag_err_file}"
			skip_cycle guard_unavailable "lookup=tag:${PROMOTE_CYCLE_PIN_TAG}"
		fi
		rm -f "${tag_err_file}"
	fi
	while IFS=' ' read -r action issue_number detail age; do
		[ -n "${action}" ] || continue
		decided_count=$((decided_count + 1))
		if ! [[ "${issue_number}" =~ ^[1-9][0-9]*$ ]]; then
			skip_cycle cycle_in_flight "tracking_issues=${in_flight_csv}"
		fi
		case "${action}" in
			hold)
				remaining+="${issue_number},"
				;;
			keep)
				remaining+="${issue_number},"
				case "${detail}" in
					history_*)
						echo "::warning::Promote cycle hold: tracking issue #${issue_number} keeps holding (${detail}); its latch age could not be proven."
						;;
				esac
				;;
			release)
				if ! [[ "${age}" =~ ^[0-9]+$ ]]; then
					skip_cycle cycle_in_flight "tracking_issues=${in_flight_csv}"
				fi
				hours=$((age / 3600))
				PROMOTE_CYCLE_HOLD_RELEASED_ISSUES+="${issue_number},"
				if [ "${detail}" = "in_flight_stalled" ]; then
					# Stall release (#11400): same keys for parser stability;
					# latch_age_secs carries the idle time. No alert here.
					echo "PROMOTE_CYCLE_HOLD_RELEASED tracking_issue=${issue_number} reason=in_flight_stalled latch_age_secs=${age} max_hours=${APPLY_ANALYSIS_STALL_HOURS}"
					echo "::warning::Promote cycle hold released: tracking issue #${issue_number} has made no progress for ${hours}h (stall limit ${APPLY_ANALYSIS_STALL_HOURS}h); the cycle no longer waits for it."
					continue
				fi
				echo "PROMOTE_CYCLE_HOLD_RELEASED tracking_issue=${issue_number} reason=${detail} latch_age_secs=${age} max_hours=${PROMOTE_CYCLE_HOLD_MAX_HOURS}"
				echo "::warning::Promote cycle hold released: tracking issue #${issue_number} has been parked on ${detail} for ${hours}h (cap ${PROMOTE_CYCLE_HOLD_MAX_HOURS}h); the cycle no longer waits for it."
				promote_cycle_hold_alert "Promote cycle: tracking issue #${issue_number} in ${GITHUB_REPOSITORY} has been parked on ${detail} for ${hours}h (cap ${PROMOTE_CYCLE_HOLD_MAX_HOURS}h); the daily cycle no longer waits for it."
				;;
			*)
				skip_cycle cycle_in_flight "tracking_issues=${in_flight_csv}"
				;;
		esac
	done <<< "${decisions}"
	# Every listed issue must get exactly one decision; otherwise fail closed.
	if [ "${decided_count}" != "${listed_count}" ]; then
		echo "::warning::Promote cycle hold: ${decided_count} decision(s) for ${listed_count:-unknown} tracking issue(s); keeping every tracking issue holding."
		skip_cycle cycle_in_flight "tracking_issues=${in_flight_csv}"
	fi
	remaining="${remaining%,}"
	if [ -n "${remaining}" ]; then
		skip_cycle cycle_in_flight "tracking_issues=${remaining}"
	fi
	return 0
}

# --- Release-blocker reporters (stuck-states P4 / Phase 2b, Refs #8291) -------
# The Phase 2a reporter shape from auto_release_stable.sh, for the cycle side.
# Every function below is called as `<fn> || true` (the entry point
# release_blocker_on_skip runs from skip_cycle that way), so errexit is off
# inside them: each step is checked explicitly and none can fail or change the
# tick. No EXIT trap is set here: pin_release_freeze owns the EXIT trap, so
# the work dir is removed by release_blocker_cleanup instead.
release_blocker_fired="false"
release_blocker_on_skip_done="false"
# Set by guard 3 once main is ahead of the stable tag with code changes.
release_blocker_main_ahead="false"
release_blocker_oldest_commit_at=""
release_blocker_commits_truncated="false"
# Creation time of the last cycle's trusted baseline marker (guard 4).
release_blocker_baseline_at=""
# Set once a marker search succeeded (guard 4, or cycle_stale's own read on a
# skip before guard 4); cycle_stale needs it so a
# guard_unavailable skip before that read never falls back to the
# oldest-commit clock alone.
release_blocker_baseline_read="false"
RELEASE_BLOCKER_WORK_DIR=""

# Print an API-derived value reduced to safe characters, at most 200 bytes.
release_blocker_safe()
{
	local release_blocker_safe_value
	release_blocker_safe_value="$(printf '%s' "${1:-}" | tr -cd 'A-Za-z0-9_.:/@+=,-')"
	printf '%s' "${release_blocker_safe_value:0:200}"
}

# release_blocker_gate_run_line <raw_skip_detail> (issue #10992): print
# `gate_run=<id|none> gate_run_key=<last_run|run|none>` for the gate run a
# skip detail names. The first `last_run=` word wins, else the first `run=`
# word (runner_wait_long uses last_run=, smoke_gate_cancelled uses run=). The
# id is printed only when it is 1-20 digits; otherwise gate_run=none with the
# key that was found. The heal intake reads this whole line to fetch the gate
# run's conclusion and failed jobs. Reads no API data; always returns 0.
release_blocker_gate_run_line()
{
	local release_blocker_gate_word="" release_blocker_gate_key="none" release_blocker_gate_value=""
	local -a release_blocker_gate_words=()
	read -ra release_blocker_gate_words <<< "${1:-}" || true
	for release_blocker_gate_word in "${release_blocker_gate_words[@]}"; do
		if [[ "${release_blocker_gate_word}" == last_run=* ]]; then
			release_blocker_gate_key="last_run"
			release_blocker_gate_value="${release_blocker_gate_word#last_run=}"
			break
		fi
	done
	if [ "${release_blocker_gate_key}" = "none" ]; then
		for release_blocker_gate_word in "${release_blocker_gate_words[@]}"; do
			if [[ "${release_blocker_gate_word}" == run=* ]]; then
				release_blocker_gate_key="run"
				release_blocker_gate_value="${release_blocker_gate_word#run=}"
				break
			fi
		done
	fi
	if [[ "${release_blocker_gate_value}" =~ ^[0-9]{1,20}$ ]]; then
		printf 'gate_run=%s gate_run_key=%s\n' "${release_blocker_gate_value}" "${release_blocker_gate_key}"
	else
		printf 'gate_run=none gate_run_key=%s\n' "${release_blocker_gate_key}"
	fi
	return 0
}

# Print the epoch seconds of an ISO-8601 UTC timestamp; nothing when it is
# missing or unparseable.
release_blocker_epoch_from_iso()
{
	local release_blocker_iso="${1:-}"
	[ -n "${release_blocker_iso}" ] || return 0
	jq -rn --arg ts "${release_blocker_iso}" '$ts | sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601? | floor' 2>/dev/null || true
}

# Print floor(now - <iso>) clamped at 0; nothing for a missing or unparseable
# timestamp (callers treat empty as "age unknown").
release_blocker_age_from_iso()
{
	local release_blocker_iso="${1:-}"
	[ -n "${release_blocker_iso}" ] || return 0
	jq -rn --arg ts "${release_blocker_iso}" '($ts | sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601?) as $t | [((now - $t) | floor), 0] | max' 2>/dev/null || true
}

# promote_cycle_stable_lag_line <tag_commit> (issue #11907)
# Prints PROMOTE_CYCLE_STABLE_LAG stable=<sha7> commits_behind=<n|unknown>
# age_h=<n|unknown> from the globals the tag compare in code_changes_between
# set (no API call), plus a ::warning:: when age_h is above
# PROMOTE_STABLE_LAG_WARN_HOURS. Only digits reach the log (no API text).
# Log-only: always returns 0.
promote_cycle_stable_lag_line()
{
	local psl_sha7="${1:0:7}"
	local psl_commits="unknown"
	local psl_age_h="unknown"
	local psl_age_secs=""
	if [[ "${CODE_CHANGES_TOTAL_COMMITS:-}" =~ ^[0-9]{1,9}$ ]]; then
		psl_commits="${CODE_CHANGES_TOTAL_COMMITS}"
	fi
	psl_age_secs="$(release_blocker_age_from_iso "${CODE_CHANGES_BASE_COMMIT_AT:-}" || true)"
	if [[ "${psl_age_secs}" =~ ^[0-9]{1,15}$ ]]; then
		psl_age_h=$(( psl_age_secs / 3600 ))
	fi
	echo "PROMOTE_CYCLE_STABLE_LAG stable=${psl_sha7} commits_behind=${psl_commits} age_h=${psl_age_h}"
	if [[ "${psl_age_h}" =~ ^[0-9]+$ ]] && [ "${psl_age_h}" -gt "${PROMOTE_STABLE_LAG_WARN_HOURS}" ]; then
		echo "::warning::Stable (${psl_sha7}) is ${psl_age_h}h behind ${PROMOTE_CYCLE_DEFAULT_BRANCH} (${psl_commits} commits); promotion is the fix path for consumer-side failures."
	fi
	return 0
}

# Print the Actions URL of a run in this repository, or `none` when the id is
# not numeric (URLs are rebuilt from ids, never copied from html_url).
release_blocker_run_url()
{
	local release_blocker_url_id="${1:-}"
	if [[ "${release_blocker_url_id}" =~ ^[0-9]{1,20}$ ]]; then
		printf '%s/%s/actions/runs/%s' "$(release_blocker_safe "${GITHUB_SERVER_URL:-https://github.com}")" "${GITHUB_REPOSITORY}" "${release_blocker_url_id}"
	else
		printf 'none'
	fi
}

release_blocker_ensure_work_dir()
{
	if [ -z "${RELEASE_BLOCKER_WORK_DIR}" ]; then
		RELEASE_BLOCKER_WORK_DIR="$(mktemp -d 2>/dev/null)" || RELEASE_BLOCKER_WORK_DIR=""
	fi
	[ -n "${RELEASE_BLOCKER_WORK_DIR}" ] && [ -d "${RELEASE_BLOCKER_WORK_DIR}" ]
}

# Removes the evidence, log, payload, OIDC token and envelope files.
release_blocker_cleanup()
{
	if [ -n "${RELEASE_BLOCKER_WORK_DIR}" ]; then
		rm -rf "${RELEASE_BLOCKER_WORK_DIR}"
	fi
	RELEASE_BLOCKER_WORK_DIR=""
	return 0
}

# release_blocker_evidence_header <reason> <age_secs> <limit_text> <tip>
# The fixed first line keeps the intake fingerprint stable across ticks.
release_blocker_evidence_header()
{
	local release_blocker_header_reason="$1" release_blocker_header_age="$2" release_blocker_header_limit="$3" release_blocker_header_tip="${4:-}"
	[[ "${release_blocker_header_tip}" =~ ^[0-9a-f]{40}$ ]] || release_blocker_header_tip="none"
	printf 'reason=%s\n' "${release_blocker_header_reason}"
	printf 'branch=%s tip=%s tag=%s tag_commit=%s\n' "$(release_blocker_safe "${PROMOTE_CYCLE_DEFAULT_BRANCH}")" "${release_blocker_header_tip}" "$(release_blocker_safe "${PROMOTE_CYCLE_STABLE_TAG}")" "$(release_blocker_safe "${tag_commit:-none}")"
	printf 'age_secs=%s %s\n' "${release_blocker_header_age}" "${release_blocker_header_limit}"
}

release_blocker_alert()
{
	local release_blocker_alert_skip="$1" release_blocker_alert_reason="$2"
	local release_blocker_alert_pid release_blocker_alert_waited=0
	if ! type tg_send_msg >/dev/null 2>&1; then
		echo "::warning::promote_main_cycle: tg_helpers.sh not available; release-blocker alert not sent" >&2
		return 0
	fi
	# tg_send_msg's curl has no time limit, so the send runs in the background
	# and is abandoned after 30 seconds (150 polls of 0.2 s).
	( tg_send_msg "Release blocker report could not be dispatched (${release_blocker_alert_skip}): ${release_blocker_alert_reason} on $(release_blocker_safe "${PROMOTE_CYCLE_DEFAULT_BRANCH}") in ${GITHUB_REPOSITORY}. Refs #8291" WARNING >/dev/null 2>&1 || true ) &
	release_blocker_alert_pid=$!
	while kill -0 "${release_blocker_alert_pid}" 2>/dev/null && [ "${release_blocker_alert_waited}" -lt 150 ]; do
		sleep 0.2
		release_blocker_alert_waited=$((release_blocker_alert_waited + 1))
	done
	if kill -0 "${release_blocker_alert_pid}" 2>/dev/null; then
		pkill -P "${release_blocker_alert_pid}" 2>/dev/null || true
		kill "${release_blocker_alert_pid}" 2>/dev/null || true
		echo "::warning::Release blocker Telegram alert timed out after 30s; not sent."
	fi
	wait "${release_blocker_alert_pid}" 2>/dev/null || true
	return 0
}

# report_release_blocker <reason> <age_secs> <evidence_file> <head_sha>
# Build, sign, envelope and send one release_blocker heal report. No run_refs:
# the cycle reasons name no failed run (the intake drops claimed runs that did
# not fail). Returns 0.
report_release_blocker()
{
	local rb_reason="$1" rb_age="$2" rb_evidence="$3" rb_head_sha="${4:-}"
	local rb_branch="" rb_payload="" rb_identity="" rb_envelope="" rb_error="" rb_identity_status="" rb_detail="" rb_sha_shown="none"
	rb_branch="$(release_blocker_safe "${PROMOTE_CYCLE_DEFAULT_BRANCH}")"
	release_blocker_fired="true"
	if ! is_truthy "${RELEASE_BLOCKER_HEAL_ENABLED}"; then
		echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=disabled blocker=${rb_reason}"
		return 0
	fi
	if ! release_blocker_ensure_work_dir; then
		echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=payload_invalid blocker=${rb_reason} stage=build detail=work_dir_unavailable"
		release_blocker_alert payload_invalid "${rb_reason}"
		return 0
	fi
	rb_payload="${RELEASE_BLOCKER_WORK_DIR}/payload.json"
	rb_identity="${RELEASE_BLOCKER_WORK_DIR}/report_identity.jwt"
	rb_envelope="${RELEASE_BLOCKER_WORK_DIR}/dispatch.json"
	rb_error="${RELEASE_BLOCKER_WORK_DIR}/error.txt"
	local -a rb_build_args=(
		build-blocker-payload
		--repo "${GITHUB_REPOSITORY}"
		--workflow-name "${GITHUB_WORKFLOW:-Promote main to stable}"
		--reason "${rb_reason}"
		--evidence-file "${rb_evidence}"
		--age-secs "${rb_age}"
		--head-branch "${PROMOTE_CYCLE_DEFAULT_BRANCH}"
	)
	if [[ "${rb_head_sha}" =~ ^[0-9a-f]{40}$ ]]; then
		rb_build_args+=(--head-sha "${rb_head_sha}")
		rb_sha_shown="${rb_head_sha}"
	fi
	if [[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]{1,20}$ ]]; then
		rb_build_args+=(
			--reporter-run-id "${GITHUB_RUN_ID}"
			--reporter-run-url "$(release_blocker_run_url "${GITHUB_RUN_ID}")"
		)
		if [[ "${GITHUB_RUN_ATTEMPT:-1}" =~ ^[0-9]{1,10}$ ]]; then
			rb_build_args+=(--reporter-run-attempt "${GITHUB_RUN_ATTEMPT:-1}")
		fi
	fi
	if ! PYTHONDONTWRITEBYTECODE=1 python3 "${RELEASE_BLOCKER_HEAL_PY}" "${rb_build_args[@]}" > "${rb_payload}" 2> "${rb_error}"; then
		rb_detail="$(release_blocker_safe "$(head -c 200 "${rb_error}" 2>/dev/null | tr '\n' ' ' | tr ' ' '_')")"
		echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=payload_invalid blocker=${rb_reason} stage=build detail=${rb_detail:-none}"
		release_blocker_alert payload_invalid "${rb_reason}"
		return 0
	fi
	local -a rb_wrap_args=(wrap-dispatch --payload-json "${rb_payload}")
	if [ -n "${ACTIONS_ID_TOKEN_REQUEST_URL:-}" ]; then
		rb_identity_status="$(PYTHONDONTWRITEBYTECODE=1 python3 "${RELEASE_BLOCKER_HEAL_PY}" request-report-identity --out "${rb_identity}" 2>/dev/null || echo "identity=absent reason=helper_failed")"
		rb_identity_status="$(printf '%s' "${rb_identity_status}" | head -1 | tr -cd 'A-Za-z0-9_=. -')"
		echo "Release blocker report identity: ${rb_identity_status:-identity=absent reason=unknown} blocker=${rb_reason}"
		if [ -s "${rb_identity}" ]; then
			rb_wrap_args+=(--report-identity-file "${rb_identity}")
		fi
	else
		echo "Release blocker report identity: identity=absent reason=oidc_unavailable blocker=${rb_reason}"
	fi
	if ! PYTHONDONTWRITEBYTECODE=1 python3 "${RELEASE_BLOCKER_HEAL_PY}" "${rb_wrap_args[@]}" > "${rb_envelope}" 2> "${rb_error}"; then
		rm -f "${rb_identity}"
		echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=payload_invalid blocker=${rb_reason} stage=wrap"
		release_blocker_alert payload_invalid "${rb_reason}"
		return 0
	fi
	rm -f "${rb_identity}"
	if ! gh_retry gh api -X POST "repos/${GITHUB_REPOSITORY}/dispatches" --input "${rb_envelope}" >/dev/null 2> "${rb_error}"; then
		rm -f "${rb_envelope}"
		rb_detail="$(release_blocker_safe "$(head -c 200 "${rb_error}" 2>/dev/null | tr '\n' ' ' | tr ' ' '_')")"
		echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=dispatch_denied blocker=${rb_reason} detail=${rb_detail:-none}"
		echo "::warning::Release blocker report ${rb_reason} on ${rb_branch} could not be dispatched to ${GITHUB_REPOSITORY}."
		release_blocker_alert dispatch_denied "${rb_reason}"
		return 0
	fi
	rm -f "${rb_envelope}"
	echo "RELEASE_BLOCKER_REPORTED reason=${rb_reason} age=${rb_age} branch=${rb_branch} sha=${rb_sha_shown} run_ref=none"
	return 0
}

# release_blocker_check_skip_streak <current_reason> <current_detail>
# cycle_gate_unavailable: this tick and the previous
# RELEASE_BLOCKER_CYCLE_SKIP_STREAK-1 completed scheduled ticks all skipped
# gate_busy or smoke_gate_cancelled.
# API calls (§14): the runs come from guard 1's self-run listing. The skip
# reason of an earlier tick is in no listing this script reads (run objects
# carry only status and conclusion, a gate_busy tick leaves no gate run, and
# job summaries are not exposed by the REST API), so per earlier tick: 1 GET
# actions/runs/<id>/jobs and 1 GET actions/jobs/<id>/logs, at most 2x9 calls
# and none unless every earlier tick concluded success.
release_blocker_check_skip_streak()
{
	local rb_current="$1" rb_current_detail="${2:-}"
	local rb_needed=$((RELEASE_BLOCKER_CYCLE_SKIP_STREAK - 1))
	local rb_runs="" rb_count=0 rb_id="" rb_created="" rb_conclusion="" rb_jobs="" rb_job_id="" rb_log_file="" rb_matched=""
	local rb_oldest="" rb_lines="" rb_age="" rb_evidence=""
	if [ "${rb_needed}" -gt 0 ]; then
		# A finish run (issue #11043) stands for its start run's tick, so that
		# start run is not an earlier tick.
		rb_runs="$(printf '%s' "${self_runs_json:-}" | jq -r --arg me "${GITHUB_RUN_ID}" --arg start "${PROMOTE_CYCLE_FINISH_START_RUN:-}" --argjson n "${rb_needed}" '
			[.workflow_runs[]? | select(.event == "schedule" and ((.id // "") | tostring) != $me and ((.id // "") | tostring) != $start and .status == "completed")]
			| sort_by([(.run_number // 0), ((.created_at // "") | tostring)]) | reverse | .[:$n][]
			| [((.id // "") | tostring), ((.created_at // "") | tostring), ((.conclusion // "") | tostring)] | @tsv' 2>/dev/null)" || rb_runs=""
		rb_count="$(printf '%s' "${rb_runs}" | grep -c . || true)"
		[[ "${rb_count}" =~ ^[0-9]+$ ]] || rb_count=0
		if [ "${rb_count}" -lt "${rb_needed}" ]; then
			return 0
		fi
		# A skip concludes success; any other conclusion breaks the streak
		# before a single extra API call.
		while IFS=$'\t' read -r rb_id rb_created rb_conclusion; do
			if [ "${rb_conclusion}" != "success" ] || ! [[ "${rb_id}" =~ ^[0-9]{1,20}$ ]]; then
				return 0
			fi
		done <<< "${rb_runs}"
		if ! release_blocker_ensure_work_dir; then
			echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=cycle_gate_unavailable lookup=work_dir"
			return 0
		fi
		rb_log_file="${RELEASE_BLOCKER_WORK_DIR}/cycle_job.log"
		while IFS=$'\t' read -r rb_id rb_created rb_conclusion; do
			if ! rb_jobs="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/runs/${rb_id}/jobs?per_page=100" 2>/dev/null)"; then
				echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=cycle_gate_unavailable lookup=jobs run=${rb_id}"
				return 0
			fi
			rb_job_id="$(printf '%s' "${rb_jobs}" | jq -r '[.jobs[]? | select(.name == "cycle")] | first | .id // empty' 2>/dev/null || true)"
			if ! [[ "${rb_job_id}" =~ ^[0-9]{1,20}$ ]]; then
				# No cycle job in that run: the streak is not proven.
				echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=cycle_gate_unavailable lookup=cycle_job run=${rb_id}"
				return 0
			fi
			# Job logs carry ANSI colour codes; gh rejects them without
			# --allow-escape-sequences (as in workflow_failure_heal_intake.sh).
			if ! gh_retry gh api --allow-escape-sequences "repos/${GITHUB_REPOSITORY}/actions/jobs/${rb_job_id}/logs" > "${rb_log_file}" 2>/dev/null; then
				echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=cycle_gate_unavailable lookup=logs run=${rb_id}"
				return 0
			fi
			# Log lines carry a timestamp prefix; match the fixed token only.
			rb_matched="$(tr -d '\r' < "${rb_log_file}" | sed -E 's/\x1b\[[0-9;]*[A-Za-z]//g' | grep -oE '^[^ ]+ PROMOTE_CYCLE_SKIPPED reason=(gate_busy|smoke_gate_cancelled)( |$)' | tail -n 1 | sed -E 's/.* reason=([a-z_]+).*/\1/' || true)"
			if [ -z "${rb_matched}" ]; then
				# Issue #11043: a tick that started its gate asynchronously
				# ended in its [cycle-finish] run.
				rb_matched="$(release_blocker_async_tick_skip "${rb_id}" "${rb_log_file}" || true)"
			fi
			if [ -z "${rb_matched}" ]; then
				echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=streak_broken blocker=cycle_gate_unavailable run=${rb_id}"
				return 0
			fi
			rb_lines+="run=$(release_blocker_run_url "${rb_id}") reason=${rb_matched}"$'\n'
			rb_oldest="${rb_created}"
		done <<< "${rb_runs}"
		rb_age="$(release_blocker_age_from_iso "${rb_oldest}")"
		if [ -z "${rb_age}" ]; then
			echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=cycle_gate_unavailable lookup=run_created_at"
			return 0
		fi
	else
		rb_age=0
	fi
	release_blocker_ensure_work_dir || return 0
	rb_evidence="${RELEASE_BLOCKER_WORK_DIR}/evidence.txt"
	{
		release_blocker_evidence_header cycle_gate_unavailable "${rb_age}" "streak=${RELEASE_BLOCKER_CYCLE_SKIP_STREAK}" "${main_tip:-}"
		printf 'run=%s reason=%s detail=%s\n' "$(release_blocker_run_url "${GITHUB_RUN_ID}")" "${rb_current}" "$(release_blocker_safe "$(printf '%s' "${rb_current_detail}" | tr ' ' '_')")"
		# Before the earlier ticks so the evidence cap never cuts it (#10992).
		release_blocker_gate_run_line "${rb_current_detail}"
		printf '%s' "${rb_lines}"
	} > "${rb_evidence}"
	report_release_blocker cycle_gate_unavailable "${rb_age}" "${rb_evidence}" "${main_tip:-}"
	return 0
}

# release_blocker_async_tick_skip <tick_run_id> <log_file> (issue #11043): for
# an earlier tick whose cycle job log shows PROMOTE_CYCLE_GATE_STARTED, print
# the skip reason (gate_busy|smoke_gate_cancelled) its `[cycle-finish]
# [gate:<g>]` run logged, or nothing (the caller logs streak_broken: fail
# open). The tick maps to its gate through the gate listing (guard 2b's cache,
# read once when empty) and to its finish run through self_runs_json. Calls:
# +1 gate listing at most once a run, +2 (jobs, log) a tick. Overwrites the
# log file with the finish run's log.
release_blocker_async_tick_skip()
{
	local at_tick="$1" at_log="$2" at_clean="" at_gate="" at_finish="" at_jobs="" at_job_id=""
	at_clean="$(tr -d '\r' < "${at_log}" | sed -E 's/\x1b\[[0-9;]*[A-Za-z]//g' || true)"
	printf '%s\n' "${at_clean}" | grep -E "^[^ ]+ PROMOTE_CYCLE_GATE_STARTED cycle_run=${at_tick}( |\$)" >/dev/null || return 0
	if [ -z "${PROMOTE_CYCLE_ASYNC_GATE_RUNS_JSON}" ]; then
		PROMOTE_CYCLE_ASYNC_GATE_RUNS_JSON="$(promote_cycle_async_gate_runs_read)" || { PROMOTE_CYCLE_ASYNC_GATE_RUNS_JSON=""; return 0; }
	fi
	at_gate="$(printf '%s' "${PROMOTE_CYCLE_ASYNC_GATE_RUNS_JSON}" | jq -r --arg title "Test & Mark Stable Release [cycle:${at_tick}]" '[.workflow_runs[]? | select((.display_title // "") == $title)] | sort_by(.created_at) | last | .id // empty' 2>/dev/null || true)"
	[[ "${at_gate}" =~ ^[0-9]{1,20}$ ]] || return 0
	at_finish="$(printf '%s' "${self_runs_json:-}" | jq -r --arg title "${PROMOTE_CYCLE_FINISH_TITLE_PREFIX} [gate:${at_gate}]" '[.workflow_runs[]? | select((.display_title // "") == $title and .status == "completed")] | sort_by(.created_at) | last | .id // empty' 2>/dev/null || true)"
	[[ "${at_finish}" =~ ^[0-9]{1,20}$ ]] || return 0
	at_jobs="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/runs/${at_finish}/jobs?per_page=100" 2>/dev/null)" || return 0
	at_job_id="$(printf '%s' "${at_jobs}" | jq -r '[.jobs[]? | select(.name == "cycle")] | first | .id // empty' 2>/dev/null || true)"
	[[ "${at_job_id}" =~ ^[0-9]{1,20}$ ]] || return 0
	gh_retry gh api --allow-escape-sequences "repos/${GITHUB_REPOSITORY}/actions/jobs/${at_job_id}/logs" > "${at_log}" 2>/dev/null || return 0
	tr -d '\r' < "${at_log}" | sed -E 's/\x1b\[[0-9;]*[A-Za-z]//g' | grep -oE '^[^ ]+ PROMOTE_CYCLE_SKIPPED reason=(gate_busy|smoke_gate_cancelled)( |$)' | tail -n 1 | sed -E 's/.* reason=([a-z_]+).*/\1/' || true
}

# release_blocker_untrusted_comments <owner> <name> <issue_number>...
# Batching contract (§14):
#   input   1-5 issue numbers (the first ones of the cycle_in_flight skip),
#           each matching ^[1-9][0-9]*$; owner and name matching
#           ^[A-Za-z0-9_.-]+$.
#   output  the raw GraphQL response on stdout; one alias u<n> per issue with
#           its number and its last 30 comments (createdAt, body,
#           authorAssociation, author.login).
#   calls   exactly 1 (gh api graphql through gh_retry).
#   failure non-zero exit; the caller logs guard_unavailable and reports
#           nothing (fail open, no per-issue fallback loop).
# Audited calls: guard 2's REST issues listing carries labels only; the
# baseline-marker comments read runs after guard 2 (and REST returns the
# oldest comment page, where the poller's alert may be missing); the hold
# guard's GraphQL batch reads LabeledEvent history, not comments.
release_blocker_untrusted_comments()
{
	local owner="$1"
	local name="$2"
	shift 2
	local aliases="" issue_number count=0 query response
	if ! [[ "${owner}" =~ ^[A-Za-z0-9_.-]+$ ]] || ! [[ "${name}" =~ ^[A-Za-z0-9_.-]+$ ]]; then
		return 1
	fi
	for issue_number in "$@"; do
		[[ "${issue_number}" =~ ^[1-9][0-9]*$ ]] || return 1
		count=$((count + 1))
		aliases+=" u${issue_number}:issue(number:${issue_number}){number comments(last:30){nodes{createdAt body authorAssociation author{login}}}}"
	done
	if [ "${count}" -lt 1 ] || [ "${count}" -gt 5 ]; then
		return 1
	fi
	query="query(\$owner:String!,\$name:String!){repository(owner:\$owner,name:\$name){${aliases} }}"
	if ! response="$(gh_retry gh api graphql -f query="${query}" -f owner="${owner}" -f name="${name}" 2>/dev/null)"; then
		return 1
	fi
	if ! printf '%s' "${response}" | jq -e 'type == "object" and ((.data.repository? // null) | type) == "object"' >/dev/null 2>&1; then
		return 1
	fi
	printf '%s\n' "${response}"
}

# release_blocker_check_untrusted_hold <skip_detail>
# cycle_held_untrusted_marker: a held tracking issue whose newest trusted
# "Untrusted apply-analysis marker" alert (posted by the poller,
# orchestrate_poll_process.sh) is at least RELEASE_BLOCKER_UNTRUSTED_HOLD_SECS
# old and has no trusted baseline marker after it. Trusted = github-actions
# or COMPREHENSIVE_CYCLE_MARKER_TRUSTED_ASSOCIATIONS, as in
# last_cycle_baseline_sha. The oldest such alert is reported.
# API calls: 1 GraphQL read; +1 GET git/ref/heads/<default> only when a
# report is sent (main_tip is not known yet at guard 2).
release_blocker_check_untrusted_hold()
{
	local rb_detail="${1:-}" rb_csv="" rb_response="" rb_nums_json="" rb_found="" rb_issue="" rb_alerted_at="" rb_age="" rb_tip="" rb_evidence=""
	local -a rb_issues=()
	rb_csv="$(printf '%s' "${rb_detail}" | sed -nE 's/^(.* )?tracking_issues=([0-9,]+)( .*)?$/\2/p' | head -n 1)"
	if ! [[ "${rb_csv}" =~ ^[1-9][0-9]*(,[1-9][0-9]*)*$ ]]; then
		return 0
	fi
	IFS=',' read -r -a rb_issues <<< "${rb_csv}"
	rb_issues=("${rb_issues[@]:0:5}")
	if ! rb_response="$(release_blocker_untrusted_comments "${GITHUB_REPOSITORY%%/*}" "${GITHUB_REPOSITORY#*/}" "${rb_issues[@]}")"; then
		echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=cycle_held_untrusted_marker lookup=untrusted_comments"
		return 0
	fi
	rb_nums_json="$(printf '%s\n' "${rb_issues[@]}" | jq -sc 'map(tonumber)' 2>/dev/null || echo '[]')"
	if ! rb_found="$(printf '%s' "${rb_response}" | jq -r \
		--argjson nums "${rb_nums_json}" \
		--argjson cap "${RELEASE_BLOCKER_UNTRUSTED_HOLD_SECS}" \
		--arg trusted "${COMPREHENSIVE_CYCLE_MARKER_TRUSTED_ASSOCIATIONS}" '
		($trusted | split(",") | map(ascii_upcase | gsub("^\\s+|\\s+$"; ""))) as $ok
		| ((.data.repository // {}) | if type == "object" then . else {} end) as $repo
		| [ $nums[] as $n
			| ($repo["u\($n)"] // null) as $node
			| select(($node | type) == "object" and $node.number == $n)
			| [ ((($node.comments // {}) | if type == "object" then . else {} end).nodes // [])[]? | select(type == "object")
				| select((((.author // {}) | if type == "object" then (.login // "") else "" end) as $l | $l == "github-actions" or $l == "github-actions[bot]")
					or (((.authorAssociation // "") | tostring | ascii_upcase) as $a | ($ok | index($a)) != null))
				| {at: ((.createdAt // "") | tostring), body: ((.body // "") | tostring)}
				| . + {t: (.at | (try (sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601) catch null))}
				| select(.t != null) ] as $tc
			| ([$tc[] | select(.body | test("^## .{0,8}Untrusted apply-analysis marker"))] | max_by(.t)) as $alert
			| select($alert != null)
			| select([$tc[] | select(.t > $alert.t and (.body | test("(?m)^apply-analysis-cycle-baseline-sha: [0-9a-f]{40}")))] | length == 0)
			| ((now - $alert.t) | floor) as $age
			| select($age >= $cap)
			| {n: $n, at: $alert.at, age: $age} ]
		| max_by(.age) // empty
		| "\(.n) \(.at) \(.age)"' 2>/dev/null)"; then
		echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=cycle_held_untrusted_marker lookup=untrusted_parse"
		return 0
	fi
	[ -n "${rb_found}" ] || return 0
	read -r rb_issue rb_alerted_at rb_age <<< "${rb_found}"
	if ! [[ "${rb_issue}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${rb_age}" =~ ^[0-9]+$ ]]; then
		return 0
	fi
	rb_tip="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/git/ref/heads/${PROMOTE_CYCLE_DEFAULT_BRANCH}" 2>/dev/null | jq -r '.object.sha // empty' 2>/dev/null || true)"
	[[ "${rb_tip}" =~ ^[0-9a-f]{40}$ ]] || rb_tip=""
	release_blocker_ensure_work_dir || return 0
	rb_evidence="${RELEASE_BLOCKER_WORK_DIR}/evidence.txt"
	{
		release_blocker_evidence_header cycle_held_untrusted_marker "${rb_age}" "threshold_secs=${RELEASE_BLOCKER_UNTRUSTED_HOLD_SECS}" "${rb_tip}"
		printf 'tracking_issue=%s/%s/issues/%s alerted_at=%s\n' "$(release_blocker_safe "${GITHUB_SERVER_URL:-https://github.com}")" "${GITHUB_REPOSITORY}" "${rb_issue}" "$(release_blocker_safe "${rb_alerted_at}")"
		printf 'checked_issues=%s\n' "$(printf '%s\n' "${rb_issues[@]}" | paste -sd, -)"
		# Only when the skip detail names a gate run (#10992); a
		# cycle_in_flight detail normally has no such word.
		if [[ " ${rb_detail} " == *" last_run="* ]] || [[ " ${rb_detail} " == *" run="* ]]; then
			release_blocker_gate_run_line "${rb_detail}"
		fi
	} > "${rb_evidence}"
	report_release_blocker cycle_held_untrusted_marker "${rb_age}" "${rb_evidence}" "${rb_tip}"
	return 0
}

# release_blocker_check_cycle_stale <skip_reason> [<skip_detail>]
# The optional skip detail (issue #10992) adds `skip_detail=<masked>` and the
# `gate_run=<id|none> gate_run_key=<k>` line to the evidence.
# cycle_stale: main is ahead of the stable tag with code changes and the
# later of the last cycle's baseline marker and the oldest unreleased commit
# is at least RELEASE_BLOCKER_CYCLE_STALE_SECS old. After guard 4 it reads
# no extra data; a skip before guard 4 reads the baseline marker itself
# (1 search + up to 10 comment reads).
release_blocker_check_cycle_stale()
{
	local rb_skip_reason="${1:-}" rb_skip_detail_arg="${2:-}" rb_marker_t="" rb_commit_t="" rb_clock="" rb_age="" rb_now="" rb_evidence="" rb_skip_detail_safe=""
	[ "${release_blocker_main_ahead}" = "true" ] || return 0
	case "${rb_skip_reason}" in
		disabled|insufficient_docs|cycle_in_flight|another_run_active) return 0 ;;
	esac
	# A skip before guard 4 (base_not_ancestor on heads/stable) has not read the
	# last cycle's baseline marker yet: read it here so the clock is still the
	# later of the two times. A transient guard_unavailable skip reports nothing.
	# API calls: 1 search + up to 10 comment reads, only on that path.
	if [ "${release_blocker_baseline_read}" != "true" ]; then
		[ "${rb_skip_reason}" != "guard_unavailable" ] || return 0
		local rb_marker_line=""
		if ! rb_marker_line="$(last_cycle_baseline_sha with_time)"; then
			echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=cycle_stale lookup=baseline_marker"
			return 0
		fi
		release_blocker_baseline_read=true
		if [ "${rb_marker_line}" != "${rb_marker_line%% *}" ]; then
			release_blocker_baseline_at="${rb_marker_line#* }"
		fi
	fi
	rb_marker_t="$(release_blocker_epoch_from_iso "${release_blocker_baseline_at}")"
	rb_commit_t="$(release_blocker_epoch_from_iso "${release_blocker_oldest_commit_at}")"
	[[ "${rb_marker_t}" =~ ^[0-9]+$ ]] || rb_marker_t=""
	[[ "${rb_commit_t}" =~ ^[0-9]+$ ]] || rb_commit_t=""
	rb_clock="${rb_marker_t}"
	if [ -n "${rb_commit_t}" ] && { [ -z "${rb_clock}" ] || [ "${rb_commit_t}" -gt "${rb_clock}" ]; }; then
		rb_clock="${rb_commit_t}"
	fi
	# Neither time is known: the age cannot be proven, so nothing is reported.
	[ -n "${rb_clock}" ] || return 0
	rb_now="$(date -u +%s)"
	rb_age=$((rb_now - rb_clock))
	[ "${rb_age}" -ge 0 ] || rb_age=0
	[ "${rb_age}" -ge "${RELEASE_BLOCKER_CYCLE_STALE_SECS}" ] || return 0
	release_blocker_ensure_work_dir || return 0
	rb_evidence="${RELEASE_BLOCKER_WORK_DIR}/evidence.txt"
	{
		release_blocker_evidence_header cycle_stale "${rb_age}" "threshold_secs=${RELEASE_BLOCKER_CYCLE_STALE_SECS}" "${main_tip:-}"
		printf 'baseline_marker_at=%s oldest_commit_at=%s commits_truncated=%s\n' "$(release_blocker_safe "${release_blocker_baseline_at:-none}")" "$(release_blocker_safe "${release_blocker_oldest_commit_at:-none}")" "${release_blocker_commits_truncated}"
		printf 'skip_reason=%s\n' "$(release_blocker_safe "${rb_skip_reason}")"
		rb_skip_detail_safe="$(release_blocker_safe "$(printf '%s' "${rb_skip_detail_arg}" | tr ' ' '_')")"
		printf 'skip_detail=%s\n' "${rb_skip_detail_safe:-none}"
		release_blocker_gate_run_line "${rb_skip_detail_arg}"
	} > "${rb_evidence}"
	report_release_blocker cycle_stale "${rb_age}" "${rb_evidence}" "${main_tip:-}"
	return 0
}

# release_blocker_on_skip <skip_reason> <skip_detail>: called first thing in
# skip_cycle. Runs once per tick and sends at most one report: the streak or
# the untrusted-hold check (by reason), then the stale check when neither
# reported. Always returns 0.
release_blocker_on_skip()
{
	local rb_skip_reason="${1:-}" rb_skip_detail="${2:-}" rb_relevant="false"
	[ "${release_blocker_on_skip_done}" = "true" ] && return 0
	release_blocker_on_skip_done="true"
	case "${rb_skip_reason}" in
		gate_busy|smoke_gate_cancelled|cycle_in_flight) rb_relevant="true" ;;
	esac
	if [ "${release_blocker_main_ahead}" = "true" ]; then
		case "${rb_skip_reason}" in
			disabled|insufficient_docs|cycle_in_flight|another_run_active|gate_in_flight) ;;
			*) rb_relevant="true" ;;
		esac
	fi
	[ "${rb_relevant}" = "true" ] || return 0
	# Kill switch: no detection read, no report.
	if ! is_truthy "${RELEASE_BLOCKER_HEAL_ENABLED}"; then
		echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=disabled blocker=cycle_reporters skip_reason=$(release_blocker_safe "${rb_skip_reason}")"
		return 0
	fi
	case "${rb_skip_reason}" in
		gate_busy|smoke_gate_cancelled)
			release_blocker_check_skip_streak "${rb_skip_reason}" "${rb_skip_detail}" || true
			;;
		cycle_in_flight)
			release_blocker_check_untrusted_hold "${rb_skip_detail}" || true
			;;
	esac
	if [ "${release_blocker_fired}" != "true" ]; then
		release_blocker_check_cycle_stale "${rb_skip_reason}" "${rb_skip_detail}" || true
	fi
	release_blocker_cleanup
	return 0
}

# Poller retry check (issue #10037, G2 / AD-1). The orchestrator poller runs
# this script with PROMOTE_CYCLE_RETRY_CHECK_ONLY=true every tick. It only
# re-dispatches the cycle (`-f cycle_retry=true`, which the workflow routes to
# the guarded `cycle` job, never to `promote`) when the newest cycle run is a
# successful runner_wait_long skip (its marker step ran) that ended 60 minutes
# to 24 hours ago. A retry becomes the newest cycle run, so retries come at
# most once an hour; whether main still needs a cycle is left to the
# dispatched cycle's own guards. A due candidate is dispatched only when the
# current runner wait is below RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES
# (outcome=wait_long otherwise). API calls: 0 when disabled, 1 runs listing,
# +1 jobs read and +1 runner-wait read (2 when more than 100 runs are queued)
# only for a due candidate, +1 dispatch. Always exits 0.
#
# Issue #10266: a newest cycle run whose gate cancelled itself for a long
# runner wait (its "Record runner-wait gate cancel for the poller retry"
# marker step ran) is retried the same way, logged with
# reason=gate_runner_wait_cancel. A cancel by a person or another run leaves
# no marker (outcome=not_runner_wait). That path is also capped: once
# PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX [cycle-retry] runs were created in the
# last 24 h, on any main tip (each retry runs on the tip of its dispatch, so a
# per-head count would restart whenever main moves; runner_wait_long retries
# count too), counted from the runs listing above (per_page=100, no extra
# call), it logs outcome=cap_reached and dispatches nothing. The same cap
# also applies to the [cycle-retry] runs of the newest cycle run's head, of any
# age in that listing (per tip), so retries= is the larger of the two counts.
# The runner_wait_long path itself is unchanged and uncapped.
#
# Issue #10886: a newest cycle run that skipped base_not_ancestor on
# heads/<stable> or on the release tag compare (guard 3) (its "Record forward-merge-pending skip for the poller retry"
# marker step ran) is retried with reason=forward_merge_landed once `stable`
# is an ancestor of `main` again, so a forward-merge PR that lands after the
# daily tick does not cost a day. It shares the gate-cancel cap above (no API
# call), then reads git/ref/heads/<stable> and compare/<main>...<branch sha>
# (+2 calls, only for a due, uncapped candidate with this marker; the bare
# name `stable` would resolve to the release tag): behind or identical
# continues to the runner-wait check and the dispatch; any other status logs
# outcome=forward_merge_pending; a failed read logs outcome=read_failed
# lookup=branch or lookup=compare (fail closed). PROMOTE_CYCLE_FORWARD_MERGE_RETRY_ENABLED=false
# skips the marker read, so the run logs outcome=not_runner_wait as before.
#
# Issue #11072: a newest cycle run that is itself a [cycle-retry] run and
# skipped gate_busy (its "Record gate-busy retry skip for the poller retry"
# marker step ran; the workflow writes it only for retry runs) is retried the
# same way, logged with reason=gate_busy_retry, under the same cap block and
# PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX. That run counts toward retries= itself,
# so the first gate-busy retry shows at least retries=1 and, under the default
# cap of 3, a busy gate gets at most 2 more retries. Scheduled and plain manual
# gate_busy skips carry no marker (outcome=not_runner_wait, unchanged).
#
# Promote-cycle P2 (Refs #11258), only while PROMOTE_CYCLE_EVENT_START_ENABLED
# is truthy (false keeps every line and call above exactly as before):
#   - there is no age floor before the jobs read; once the marker is known the
#     legacy reasons above still need 60 minutes and a dispatched cycle 10
#     (outcome=not_due);
#   - a successful newest cycle run whose "Record cycle-in-flight skip for the
#     poller retry" or "Record cycle dispatch for the poller retry" marker step
#     ran gives reason=cycle_ended: after the shared cap block, one
#     issues?labels=<PROMOTE_CYCLE_TRACKING_LABEL>&state=open read must list no
#     issue (outcome=cycle_open open=<n> otherwise; a failed read logs
#     outcome=read_failed lookup=issues); for either marker, one
#     APPLY_ANALYSIS_ORCHESTRATE_WORKFLOW_FILE (default
#     internal-orchestrate.yml) runs read (created=>= the cycle run's
#     created_at when known) must also show no queued or running
#     run created since the cycle run started (its created_at; no upper
#     bound, so the verifying run the poller dispatches later also holds it),
#     since the tracking issue only exists once that run has decomposed
#     the doc (outcome=cycle_open ... detail=orchestrate_in_flight; a failed
#     read logs outcome=read_failed lookup=orchestrate_runs);
#   - a failed newest cycle run (completed/failure) whose "Record smoke-gate
#     failure for the poller retry" marker step ran gives
#     reason=gate_failed_main_moved: after the cap, one compare read from the
#     run's head to main (code_changes_between, same non-code path rules)
#     must show a code change (outcome=no_code_change otherwise; a failed read
#     logs outcome=read_failed lookup=compare, an unusable head lookup=head).
#     A failed run without that marker logs the unchanged not_runner_wait
#     conclusion=failure line.
#   - issue #11869: a successful newest cycle run (a smoke_gate_cancelled skip
#     exits 0) whose "Record smoke-gate timeout cancel for the poller retry"
#     marker step ran (the gate was cancelled because one of its jobs hit its
#     own time limit, cause=job_timeout) gives (issue #11980)
#     reason=gate_timeout_infra: the 60-minute floor, the [cycle-finish]
#     start-head rewrite and PROMOTE_CYCLE_INFRA_RETRY_MAX, but no compare
#     read (main need not move). A gate cancelled by a person or another run
#     (cause=other) carries no marker and is never retried.
#   - issue #11980: a failed newest cycle run whose "Record smoke-gate infra
#     failure for the poller retry" marker step also ran (the gate failed
#     only through infrastructure faults, gate_failure_cause=infra) gives
#     reason=gate_failed_infra, handled like gate_timeout_infra. Infra
#     retries are dispatched with cycle_retry_reason=infra (title
#     "[cycle-retry] [infra]") and counted by that title only.
# All other reasons share PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX
# (outcome=cap_reached); every reason shares the runner-wait check below.
# API budget: +1 issues read for cycle_ended (+1 orchestrator runs read when
# no labelled issue is open), +1 compare read for gate_failed_main_moved,
# only for a due, uncapped candidate. A failed read dispatches nothing.
promote_cycle_retry_check()
{
	local rc_runs="" rc_active="" rc_fields="" rc_id="" rc_status="" rc_conclusion="" rc_updated="" rc_age="" rc_jobs="" rc_marker=""
	local rc_head="" rc_cancel_marker="" rc_busy_marker="" rc_reason="" rc_tip_retries="" rc_head_full="" rc_head_retries="0"
	local rc_fm_marker="0" rc_compare_json="" rc_compare_status="" rc_compare_raw="" rc_stable_sha=""
	local rc_cutoff="0" rc_def="" rc_wait="" rc_wait_outcome="" rc_wait_min=""
	local rc_event_start="false" rc_gate_failed_run="false" rc_event_marker="0" rc_min_age="60"
	local rc_issues_json="" rc_open="" rc_cmp_rc="0" rc_dispatch_marker="0" rc_orch_json="" rc_orch_active="" rc_created="" rc_start_head=""
	local rc_infra_marker="0" rc_is_infra="false" rc_retry_cap="${PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX}" rc_count_title="${PROMOTE_CYCLE_RETRY_TITLE}"
	if is_truthy "${PROMOTE_CYCLE_EVENT_START_ENABLED}"; then
		# P2: no floor before the jobs read; only a dispatched cycle waits
		# 10 minutes, and the legacy reasons 60, once the marker is known.
		rc_event_start="true"
		rc_min_age="0"
	fi
	if ! is_truthy "${PROMOTE_CYCLE_ENABLED}"; then
		echo "PROMOTE_CYCLE_RETRY outcome=disabled reason=cycle_disabled"
		return 0
	fi
	if [ "${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES}" -eq 0 ]; then
		echo "PROMOTE_CYCLE_RETRY outcome=disabled reason=runner_wait_check_off"
		return 0
	fi
	# per_page=100 (issue #10266): this one listing also counts the
	# gate-cancel retries of the last 24 h, so it must hold more runs than
	# the largest cap (99).
	if ! rc_runs="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/workflows/${PROMOTE_CYCLE_WORKFLOW_FILE}/runs?per_page=100" 2>/dev/null)" \
		|| ! printf '%s' "${rc_runs}" | jq -e '(.workflow_runs | type) == "array"' >/dev/null 2>&1; then
		echo "PROMOTE_CYCLE_RETRY outcome=read_failed lookup=runs"
		return 0
	fi
	rc_cutoff="$(zombie_queued_cutoff_epoch || echo 0)"
	[[ "${rc_cutoff}" =~ ^[0-9]+$ ]] || rc_cutoff=0
	rc_def="$(zombie_queued_jq_def 2>/dev/null || printf '%s' 'def is_wedged_queued($cutoff): false;')"
	zombie_queued_log_ignored promote_cycle_retry "${rc_cutoff}" <<< "${rc_runs}"
	rc_active="$(printf '%s' "${rc_runs}" | jq -r --argjson zq_cutoff "${rc_cutoff}" "${rc_def}"'[.workflow_runs[]? | select(.status == "queued" or .status == "in_progress" or .status == "waiting" or .status == "requested" or .status == "pending") | select(is_wedged_queued($zq_cutoff) | not)] | length' 2>/dev/null || echo "")"
	if ! [[ "${rc_active}" =~ ^[0-9]+$ ]]; then
		echo "PROMOTE_CYCLE_RETRY outcome=read_failed lookup=runs"
		return 0
	fi
	if [ "${rc_active}" -gt 0 ]; then
		echo "PROMOTE_CYCLE_RETRY outcome=cycle_active active_runs=${rc_active}"
		return 0
	fi
	# Issue #11043: a [cycle-finish] run carries the outcome (and the marker
	# steps) of a cycle that started its gate asynchronously.
	rc_fields="$(printf '%s' "${rc_runs}" | jq -r --arg retry_title "${PROMOTE_CYCLE_RETRY_TITLE}" --arg infra_title "${PROMOTE_CYCLE_INFRA_RETRY_TITLE}" --arg finish_prefix "${PROMOTE_CYCLE_FINISH_TITLE_PREFIX}" '[.workflow_runs[]? | select(.event == "schedule" or (.event == "workflow_dispatch" and ((.display_title // "") == $retry_title or (.display_title // "") == $infra_title or ((.display_title // "") | startswith($finish_prefix)))))] | sort_by(.created_at) | last // empty | ((.id // "") | tostring), ((.status // "") | tostring), ((.conclusion // "") | tostring), ((.updated_at // "") | tostring), ((.head_sha // "") | tostring)' 2>/dev/null || true)"
	{ IFS= read -r rc_id; IFS= read -r rc_status; IFS= read -r rc_conclusion; IFS= read -r rc_updated; IFS= read -r rc_head; } <<< "${rc_fields}" || true
	if ! [[ "${rc_id:-}" =~ ^[0-9]{1,20}$ ]]; then
		echo "PROMOTE_CYCLE_RETRY outcome=no_cycle_run"
		return 0
	fi
	if [ "${rc_status}" != "completed" ] || [ "${rc_conclusion}" != "success" ]; then
		# P2: a failed run may carry the smoke-gate-failure marker; only that
		# marker is accepted for it below.
		if [ "${rc_event_start}" = "true" ] && [ "${rc_status}" = "completed" ] && [ "${rc_conclusion}" = "failure" ]; then
			rc_gate_failed_run="true"
		else
			echo "PROMOTE_CYCLE_RETRY outcome=not_runner_wait run=${rc_id} conclusion=$(printf '%s' "${rc_conclusion:-none}" | tr -cd 'a-z_')"
			return 0
		fi
	fi
	rc_age="$(jq -rn --arg ts "${rc_updated:-}" '($ts | sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601?) as $t | if $t == null then empty else ([((now - $t) / 60 | floor), 0] | max) end' 2>/dev/null || true)"
	if ! [[ "${rc_age}" =~ ^[0-9]+$ ]]; then
		echo "PROMOTE_CYCLE_RETRY outcome=read_failed lookup=updated_at run=${rc_id}"
		return 0
	fi
	if [ "${rc_age}" -lt "${rc_min_age}" ]; then
		echo "PROMOTE_CYCLE_RETRY outcome=not_due run=${rc_id} age_min=${rc_age}"
		return 0
	fi
	if [ "${rc_age}" -ge 1440 ]; then
		# The daily schedule owns a skip this old.
		echo "PROMOTE_CYCLE_RETRY outcome=stale run=${rc_id} age_min=${rc_age}"
		return 0
	fi
	if ! rc_jobs="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/runs/${rc_id}/jobs?per_page=100" 2>/dev/null)" \
		|| ! printf '%s' "${rc_jobs}" | jq -e '(.jobs | type) == "array"' >/dev/null 2>&1; then
		echo "PROMOTE_CYCLE_RETRY outcome=read_failed lookup=jobs run=${rc_id}"
		return 0
	fi
	if [ "${rc_gate_failed_run}" = "true" ]; then
		rc_marker="0"
	else
		rc_marker="$(printf '%s' "${rc_jobs}" | jq -r --arg step "${PROMOTE_CYCLE_RETRY_MARKER_STEP}" '[.jobs[]? | .steps[]? | select((.name // "") == $step and (.conclusion // "") == "success")] | length' 2>/dev/null || echo 0)"
	fi
	# P2: the legacy reasons keep their 60-minute floor (a no-op while the
	# switch is off, because the check above already needed 60 minutes).
	if [[ "${rc_marker}" =~ ^[0-9]+$ ]] && [ "${rc_marker}" -gt 0 ] && [ "${rc_age}" -lt 60 ]; then
		echo "PROMOTE_CYCLE_RETRY outcome=not_due run=${rc_id} age_min=${rc_age}"
		return 0
	fi
	if ! [[ "${rc_marker}" =~ ^[0-9]+$ ]] || [ "${rc_marker}" -eq 0 ]; then
		if [ "${rc_gate_failed_run}" = "true" ]; then
			# Issue #11980: the infra marker (gate_failure_cause=infra) is read
			# first from the same jobs response (no API call); the plain
			# failure marker step runs beside it.
			rc_infra_marker="$(printf '%s' "${rc_jobs}" | jq -r --arg step "${PROMOTE_CYCLE_GATE_INFRA_MARKER_STEP}" '[.jobs[]? | .steps[]? | select((.name // "") == $step and (.conclusion // "") == "success")] | length' 2>/dev/null || echo 0)"
			# P2: a failed run counts only with the smoke-gate-failure marker.
			rc_event_marker="$(printf '%s' "${rc_jobs}" | jq -r --arg step "${PROMOTE_CYCLE_GATE_FAILED_MARKER_STEP}" '[.jobs[]? | .steps[]? | select((.name // "") == $step and (.conclusion // "") == "success")] | length' 2>/dev/null || echo 0)"
			if ! [[ "${rc_event_marker}" =~ ^[0-9]+$ ]] || [ "${rc_event_marker}" -eq 0 ]; then
				echo "PROMOTE_CYCLE_RETRY outcome=not_runner_wait run=${rc_id} conclusion=failure"
				return 0
			fi
			if [[ "${rc_infra_marker}" =~ ^[0-9]+$ ]] && [ "${rc_infra_marker}" -gt 0 ]; then
				rc_reason="gate_failed_infra"
			else
				rc_reason="gate_failed_main_moved"
			fi
		else
		# Issue #10266: a gate that cancelled itself for a long runner wait.
		rc_cancel_marker="$(printf '%s' "${rc_jobs}" | jq -r --arg step "${PROMOTE_CYCLE_GATE_CANCEL_MARKER_STEP}" '[.jobs[]? | .steps[]? | select((.name // "") == $step and (.conclusion // "") == "success")] | length' 2>/dev/null || echo 0)"
		if [[ "${rc_cancel_marker}" =~ ^[0-9]+$ ]] && [ "${rc_cancel_marker}" -gt 0 ]; then
			rc_reason="gate_runner_wait_cancel"
		elif [ "${rc_event_start}" = "true" ] && [ "$(printf '%s' "${rc_jobs}" | jq -r --arg step "${PROMOTE_CYCLE_GATE_TIMEOUT_MARKER_STEP}" '[.jobs[]? | .steps[]? | select((.name // "") == $step and (.conclusion // "") == "success")] | length' 2>/dev/null || echo 0)" != "0" ]; then
			# Issue #11869: a gate cancelled because one of its jobs hit its
			# own time limit. Read from the same jobs response (no API call).
			# Issue #11980: an infrastructure fault, retried without a move on
			# main after the 60-minute floor, under PROMOTE_CYCLE_INFRA_RETRY_MAX.
			rc_reason="gate_timeout_infra"
		else
			# Issue #11072: a [cycle-retry] run that skipped gate_busy. Read
			# from the same jobs response; no API call is added.
			rc_busy_marker="$(printf '%s' "${rc_jobs}" | jq -r --arg step "${PROMOTE_CYCLE_GATE_BUSY_MARKER_STEP}" '[.jobs[]? | .steps[]? | select((.name // "") == $step and (.conclusion // "") == "success")] | length' 2>/dev/null || echo 0)"
			if ! [[ "${rc_busy_marker}" =~ ^[0-9]+$ ]] || [ "${rc_busy_marker}" -eq 0 ]; then
				# Issue #10886: a base_not_ancestor skip on heads/<stable> or on
				# the release tag compare (guard 3).
				if is_truthy "${PROMOTE_CYCLE_FORWARD_MERGE_RETRY_ENABLED}"; then
					rc_fm_marker="$(printf '%s' "${rc_jobs}" | jq -r --arg step "${PROMOTE_CYCLE_FORWARD_MERGE_MARKER_STEP}" '[.jobs[]? | .steps[]? | select((.name // "") == $step and (.conclusion // "") == "success")] | length' 2>/dev/null || echo 0)"
				fi
				if ! [[ "${rc_fm_marker}" =~ ^[0-9]+$ ]] || [ "${rc_fm_marker}" -eq 0 ]; then
					# P2: a cycle_in_flight skip or a dispatched cycle, read
					# from the same jobs response (no API call is added).
					if [ "${rc_event_start}" = "true" ]; then
						rc_event_marker="$(printf '%s' "${rc_jobs}" | jq -r --arg step_a "${PROMOTE_CYCLE_IN_FLIGHT_MARKER_STEP}" --arg step_b "${PROMOTE_CYCLE_DISPATCH_MARKER_STEP}" '[.jobs[]? | .steps[]? | select(((.name // "") == $step_a or (.name // "") == $step_b) and (.conclusion // "") == "success")] | length' 2>/dev/null || echo 0)"
					fi
					if ! [[ "${rc_event_marker}" =~ ^[0-9]+$ ]] || [ "${rc_event_marker}" -eq 0 ]; then
						echo "PROMOTE_CYCLE_RETRY outcome=not_runner_wait run=${rc_id}"
						return 0
					fi
					rc_reason="cycle_ended"
					# A dispatched cycle (no cycle-in-flight skip) has the
					# 10-minute floor; both markers get the orchestrator-run
					# check below.
					rc_dispatch_marker="$(printf '%s' "${rc_jobs}" | jq -r --arg step_a "${PROMOTE_CYCLE_IN_FLIGHT_MARKER_STEP}" --arg step_b "${PROMOTE_CYCLE_DISPATCH_MARKER_STEP}" '[.jobs[]? | .steps[]? | select((.conclusion // "") == "success") | (.name // "")] | if index($step_a) != null then 0 elif index($step_b) != null then 1 else 0 end' 2>/dev/null || echo 0)"
				else
					rc_reason="forward_merge_landed"
				fi
			else
				rc_reason="gate_busy_retry"
			fi
		fi
		fi # end of the P2 gate-failed branch (legacy chain left unindented)
		# P2: the legacy reasons keep their 60-minute floor.
		# Issue #11980: gate_failed_infra and gate_timeout_infra are not
		# exempt, so a rate-limit window can reset before the retry.
		if [ "${rc_reason}" = "gate_failed_infra" ] || [ "${rc_reason}" = "gate_timeout_infra" ]; then
			rc_is_infra="true"
			rc_retry_cap="${PROMOTE_CYCLE_INFRA_RETRY_MAX}"
			rc_count_title="${PROMOTE_CYCLE_INFRA_RETRY_TITLE}"
		fi
		if [ "${rc_age}" -lt 60 ] && [ "${rc_reason}" != "cycle_ended" ] && [ "${rc_reason}" != "gate_failed_main_moved" ]; then
			echo "PROMOTE_CYCLE_RETRY outcome=not_due run=${rc_id} age_min=${rc_age}"
			return 0
		fi
		if [ "${rc_dispatch_marker}" = "1" ] && [ "${rc_age}" -lt 10 ]; then
			echo "PROMOTE_CYCLE_RETRY outcome=not_due run=${rc_id} age_min=${rc_age}"
			return 0
		fi
		# Counted on any head: each retry runs on main's tip at dispatch, so a
		# head_sha filter restarts the count whenever main moves, and a pool
		# that never clears could start a gate every hour. Every [cycle-retry]
		# run created in the last 24 h counts, the retries of runner_wait_long
		# skips included (the listing carries no step data). head= in the
		# cap line is the newest cycle run's head.
		# Per tip as well (issue #10266 acceptance "at most 3 times for one
		# tip"): [cycle-retry] runs on that head in the same listing, of any
		# age, so a main that stays put for days cannot get 3 more retries
		# every 24 h. The cap applies when either count reaches it; no call
		# is added. An unusable head skips only the per-tip count.
		rc_head_full=""
		[[ "${rc_head:-}" =~ ^[0-9a-f]{40}$ ]] && rc_head_full="${rc_head}"
		if [ "${rc_reason}" = "gate_failed_main_moved" ] || [ "${rc_is_infra}" = "true" ]; then
			# P2: a failed [cycle-finish] run is dispatched on main as it is
			# at finish time, so its head is not the commit the smoke gate
			# tested. Key the compare (and the per-tip cap) on the newest
			# schedule or [cycle-retry] start run created before it, from the
			# same runs listing (no API call). None listed: its own head, as
			# the failed-attempt guard falls back.
			rc_start_head="$(printf '%s' "${rc_runs}" | jq -r --arg id "${rc_id}" --arg retry_title "${PROMOTE_CYCLE_RETRY_TITLE}" --arg infra_title "${PROMOTE_CYCLE_INFRA_RETRY_TITLE}" --arg finish_prefix "${PROMOTE_CYCLE_FINISH_TITLE_PREFIX}" '
				([.workflow_runs[]? | select(((.id // "") | tostring) == $id)] | first // {}) as $newest
				| if ((($newest.display_title // "") | tostring) | startswith($finish_prefix)) then
					([.workflow_runs[]? | select(.event == "schedule" or (.event == "workflow_dispatch" and ((.display_title // "") == $retry_title or (.display_title // "") == $infra_title)))
						| select(((.created_at // "") | tostring) < (($newest.created_at // "") | tostring))]
						| sort_by(.created_at) | last // {} | ((.head_sha // "") | tostring))
				else "" end' 2>/dev/null || true)"
			if [[ "${rc_start_head}" =~ ^[0-9a-f]{40}$ ]]; then
				rc_head_full="${rc_start_head}"
				rc_head="${rc_start_head}"
			fi
		fi
		rc_head="$(printf '%s' "${rc_head:-}" | tr -cd '0-9a-f' | cut -c1-12)"
		# Issue #11980: infra reasons count the [cycle-retry] [infra] runs
		# against PROMOTE_CYCLE_INFRA_RETRY_MAX; every other reason counts the
		# exact [cycle-retry] title (infra retries excluded) against
		# PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX. Same listing, no call added.
		rc_tip_retries="$(printf '%s' "${rc_runs}" | jq -r --arg retry_title "${rc_count_title}" '[.workflow_runs[]? | select(.event == "workflow_dispatch" and (.display_title // "") == $retry_title) | select((((.created_at // "") | tostring | sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601?) // 0) > (now - 86400))] | length' 2>/dev/null || true)"
		if ! [[ "${rc_tip_retries}" =~ ^[0-9]+$ ]]; then
			echo "PROMOTE_CYCLE_RETRY outcome=read_failed lookup=runs run=${rc_id} reason=${rc_reason}"
			return 0
		fi
		if [ -n "${rc_head_full}" ]; then
			rc_head_retries="$(printf '%s' "${rc_runs}" | jq -r --arg retry_title "${rc_count_title}" --arg head "${rc_head_full}" '[.workflow_runs[]? | select(.event == "workflow_dispatch" and (.display_title // "") == $retry_title and (.head_sha // "") == $head)] | length' 2>/dev/null || true)"
			if ! [[ "${rc_head_retries}" =~ ^[0-9]+$ ]]; then
				echo "PROMOTE_CYCLE_RETRY outcome=read_failed lookup=runs run=${rc_id} reason=${rc_reason}"
				return 0
			fi
			if [ "${rc_head_retries}" -gt "${rc_tip_retries}" ]; then
				rc_tip_retries="${rc_head_retries}"
			fi
		fi
		if [ "${rc_tip_retries}" -ge "${rc_retry_cap}" ]; then
			echo "PROMOTE_CYCLE_RETRY outcome=cap_reached reason=${rc_reason} after_run=${rc_id} head=${rc_head:-unknown} retries=${rc_tip_retries} max=${rc_retry_cap}"
			return 0
		fi
		if [ "${rc_reason}" = "forward_merge_landed" ]; then
			# Issue #10886 (§14 audit): the runs listing, the jobs read and the
			# runner-wait read this function already makes carry no branch
			# ancestry, so these reads are needed. They run after the cap so a
			# capped candidate spends no call. The bare name `stable` is also
			# the release tag (an ancestor of main), so the branch tip is
			# resolved through heads/ first (1 ref read), the same way guard 4
			# does, and compared by SHA (1 compare read). behind or identical:
			# the stable branch is an ancestor of main again. A failed read
			# fails closed; the next tick or the daily schedule tries again.
			if ! rc_stable_sha="$(resolve_stable_branch_commit)"; then
				echo "PROMOTE_CYCLE_RETRY outcome=read_failed lookup=branch run=${rc_id} reason=${rc_reason}"
				return 0
			fi
			rc_compare_status=""
			rc_compare_raw=""
			if rc_compare_json="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/compare/${PROMOTE_CYCLE_DEFAULT_BRANCH}...${rc_stable_sha}" 2>/dev/null)"; then
				rc_compare_raw="$(printf '%s' "${rc_compare_json}" | jq -r '.status // empty' 2>/dev/null || true)"
				# Log copy only; the gate below matches the raw value exactly,
				# so an unexpected status fails closed. A status outside the
				# four GitHub documents is logged as the fixed word
				# `unexpected`, never as a trimmed look-alike (e.g. behind2).
				case "${rc_compare_raw}" in
					identical|ahead|behind|diverged) rc_compare_status="${rc_compare_raw}" ;;
					"") rc_compare_status="" ;;
					*) rc_compare_status="unexpected" ;;
				esac
			fi
			if [ -z "${rc_compare_status}" ]; then
				echo "PROMOTE_CYCLE_RETRY outcome=read_failed lookup=compare run=${rc_id} reason=${rc_reason}"
				return 0
			fi
			if [ "${rc_compare_raw}" != "behind" ] && [ "${rc_compare_raw}" != "identical" ]; then
				echo "PROMOTE_CYCLE_RETRY outcome=forward_merge_pending run=${rc_id} status=${rc_compare_status}"
				return 0
			fi
		fi
		if [ "${rc_reason}" = "cycle_ended" ] && [ -n "${PROMOTE_CYCLE_VERIFYING_DISPATCH_MARKER_FILE}" ] \
			&& [ -s "${PROMOTE_CYCLE_VERIFYING_DISPATCH_MARKER_FILE}" ]; then
			# P2: the poller dispatched a verifying run earlier in this job and
			# removed the proving label; that run may not be listed yet, so the
			# reads below could both see nothing. Hold without an API call.
			echo "PROMOTE_CYCLE_RETRY outcome=cycle_open run=${rc_id} open=0 reason=${rc_reason} detail=verifying_dispatched"
			return 0
		fi
		if [ "${rc_reason}" = "cycle_ended" ]; then
			# P2 (§14 audit): the runs listing and the jobs read carry no issue
			# labels, so one labelled-issues read is needed. It runs after the
			# cap so a capped candidate spends no call. A failed read, or any
			# open labelled issue (pull requests excluded), dispatches nothing.
			rc_open=""
			if rc_issues_json="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/issues?labels=$(printf '%s' "${PROMOTE_CYCLE_TRACKING_LABEL}" | sed 's/:/%3A/g; s/,/%2C/g')&state=open&per_page=100" 2>/dev/null)"; then
				rc_open="$(printf '%s' "${rc_issues_json}" | jq -r 'if type == "array" then ([.[] | select(has("pull_request") | not)] | length) else empty end' 2>/dev/null || true)"
			fi
			if ! [[ "${rc_open}" =~ ^[0-9]+$ ]]; then
				echo "PROMOTE_CYCLE_RETRY outcome=read_failed lookup=issues run=${rc_id} reason=${rc_reason}"
				return 0
			fi
			if [ "${rc_open}" -gt 0 ]; then
				echo "PROMOTE_CYCLE_RETRY outcome=cycle_open run=${rc_id} open=${rc_open} reason=${rc_reason}"
				return 0
			fi
			# A dispatched cycle's tracking issue exists only once its
			# orchestrator run has decomposed the doc (§14 audit: no read above
			# carries orchestrator runs, so one runs read, for either marker:
			# the poller also dispatches the verifying run and removes the
			# label in one tick after a cycle-in-flight skip). A queued or
			# running run (wedged queued runs aside) holds
			# the retry; a failed read dispatches nothing. Only a run created
			# since the cycle run started (its created_at, taken from the runs
			# listing above, no extra call) counts. There is no upper bound:
			# the poller dispatches the verifying project's orchestrator run
			# after the cycle run ended and removes the proving label in the
			# same tick, so that run must hold the retry until the verifying
			# tracking issue exists. Without matching a run to the cycle, an
			# unrelated orchestrator run created after the cycle started also
			# holds it until that run finishes (the safe direction). An unknown
			# start time counts every active run. With a known start time the
			# read is scoped to runs created since then (created=>=, as in
			# gate_wait_expired_repo_queued), so newer runs cannot push the relevant
			# one off the 100-run page.
			if [ "${rc_reason}" = "cycle_ended" ]; then
				rc_orch_active=""
				rc_created="$(printf '%s' "${rc_runs}" | jq -r --arg id "${rc_id}" '[.workflow_runs[]? | select(((.id // "") | tostring) == $id)] | (first // {}) | (.created_at // "") | tostring' 2>/dev/null || true)"
				[[ "${rc_created}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z$ ]] || rc_created=""
				if rc_orch_json="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/workflows/${APPLY_ANALYSIS_ORCHESTRATE_WORKFLOW_FILE:-internal-orchestrate.yml}/runs?per_page=100${rc_created:+&created=>=${rc_created}}" 2>/dev/null)"; then
					rc_orch_active="$(printf '%s' "${rc_orch_json}" | jq -r --argjson zq_cutoff "${rc_cutoff}" --arg lo "${rc_created}" "${rc_def}"'if (.workflow_runs | type) == "array" then ([.workflow_runs[] | select(.status == "queued" or .status == "in_progress" or .status == "waiting" or .status == "requested" or .status == "pending") | select(is_wedged_queued($zq_cutoff) | not) | select(((.created_at // "") | tostring) as $c | ($lo == "" or $c == "" or $c >= $lo))] | length) else empty end' 2>/dev/null || true)"
				fi
				if ! [[ "${rc_orch_active}" =~ ^[0-9]+$ ]]; then
					echo "PROMOTE_CYCLE_RETRY outcome=read_failed lookup=orchestrate_runs run=${rc_id} reason=${rc_reason}"
					return 0
				fi
				if [ "${rc_orch_active}" -gt 0 ]; then
					echo "PROMOTE_CYCLE_RETRY outcome=cycle_open run=${rc_id} open=0 reason=${rc_reason} detail=orchestrate_in_flight active_runs=${rc_orch_active}"
					return 0
				fi
			fi
		fi
		if [ "${rc_reason}" = "gate_failed_main_moved" ]; then
			# P2 (§14 audit): no earlier read here carries the diff since the
			# failed run's head, so one compare read is needed (after the cap).
			# The run head is the failed tip, the same one the cycle's failed-
			# attempt guard uses; the non-code path rules are is_code_path's.
			if [ -z "${rc_head_full}" ]; then
				echo "PROMOTE_CYCLE_RETRY outcome=read_failed lookup=head run=${rc_id} reason=${rc_reason}"
				return 0
			fi
			rc_cmp_rc=0
			code_changes_between "${rc_head_full}" "${PROMOTE_CYCLE_DEFAULT_BRANCH}" || rc_cmp_rc=$?
			if [ "${rc_cmp_rc}" -eq 2 ]; then
				echo "PROMOTE_CYCLE_RETRY outcome=read_failed lookup=compare run=${rc_id} reason=${rc_reason}"
				return 0
			fi
			if [ "${rc_cmp_rc}" -eq 3 ]; then
				echo "PROMOTE_CYCLE_RETRY outcome=no_code_change run=${rc_id} reason=${rc_reason} status=diverged"
				return 0
			fi
			if [ "${rc_cmp_rc}" -ne 0 ] || [ -z "${CODE_CHANGES_OUT}" ]; then
				echo "PROMOTE_CYCLE_RETRY outcome=no_code_change run=${rc_id} reason=${rc_reason}"
				return 0
			fi
		fi
	fi
	# Retry only when the wait has dropped (G2): a retry dispatched into a
	# long wait takes a runner slot just to skip again (§26). Same reader and
	# limit as the cycle's own check; a failed read dispatches (fail open). A
	# skip still held here past 24 h goes back to the daily schedule.
	rc_wait="$(release_gate_oldest_queued_wait "${GITHUB_REPOSITORY}" "${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES}" "${rc_cutoff}" 2>/dev/null || true)"
	rc_wait_outcome="$(printf '%s' "${rc_wait}" | sed -n 's/^outcome=\([a-z_]*\) .*/\1/p' | head -n 1)"
	rc_wait_min="$(printf '%s' "${rc_wait}" | sed -n 's/.* oldest_queued_min=\([0-9]*\) .*/\1/p' | head -n 1)"
	if [ "${rc_wait_outcome}" = "long" ] && [[ "${rc_wait_min}" =~ ^[0-9]+$ ]] && [ "${rc_wait_min}" -ge "${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES}" ]; then
		echo "PROMOTE_CYCLE_RETRY outcome=wait_long after_run=${rc_id} oldest_queued_min=${rc_wait_min} max=${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES}${rc_reason:+ reason=${rc_reason}}"
		return 0
	fi
	if [ "${rc_wait_outcome}" != "short" ] && [ "${rc_wait_outcome}" != "long" ]; then
		echo "::warning::PROMOTE_CYCLE_RETRY wait_check=read_failed after_run=${rc_id} — dispatching without the runner-wait check."
	fi
	# One attempt, no gh_retry: a retried dispatch is not idempotent. The
	# dispatched run's another_run_active guard covers a race.
	# Issue #11980: an infra retry carries cycle_retry_reason=infra, which only
	# changes the run title ([cycle-retry] [infra]) so the caps stay apart.
	local -a rc_dispatch_extra=()
	[ "${rc_is_infra}" != "true" ] || rc_dispatch_extra=(-f cycle_retry_reason=infra)
	if gh workflow run "${PROMOTE_CYCLE_WORKFLOW_FILE}" --repo "${GITHUB_REPOSITORY}" --ref "${PROMOTE_CYCLE_DEFAULT_BRANCH}" -f cycle_retry=true ${rc_dispatch_extra[@]+"${rc_dispatch_extra[@]}"} >/dev/null 2>&1; then
		echo "PROMOTE_CYCLE_RETRY outcome=dispatched after_run=${rc_id} age_min=${rc_age}${rc_reason:+ reason=${rc_reason}}"
	else
		echo "::warning::PROMOTE_CYCLE_RETRY outcome=dispatch_failed after_run=${rc_id}"
	fi
	return 0
}
# --- Asynchronous smoke gate (issue #11043) ------------------------------------
# With PROMOTE_CYCLE_ASYNC_GATE_ENABLED on, the cycle does not wait for its
# smoke gate in the job (a hosted job cannot run past 360 minutes, and the
# waiting job held a runner from the pool the gate waits for). The start run
# dispatches the gate, writes promote-cycle-state.json (the workflow uploads it
# as the promote-cycle-state artifact) and ends with outcome=gate_started. The
# orchestrator poller's finish check (PROMOTE_CYCLE_FINISH_CHECK_ONLY=true)
# dispatches one `[cycle-finish] [gate:<id>]` run once the gate completes, and
# that run (PROMOTE_CYCLE_FINISH_GATE_RUN=<id>) runs the post-gate steps below.

# promote_cycle_gate_outcome_tail: everything after the gate result is known,
# moved verbatim from the in-job path so the in-job cycle and a finish run
# print the same lines and outputs. Reads the globals gate_run_id,
# gate_conclusion, gate_head_sha, pin_mode, pin_candidate_sha,
# cycle_baseline_sha, main_tip and smoke_sha. Exits through skip_cycle or
# fail_cycle, or returns after the proving dispatch.
promote_cycle_gate_outcome_tail()
{
	if [ "${gate_conclusion}" = "cancelled" ]; then
		# A cancelled gate proved nothing either way (concurrency, a runner loss,
		# an operator). Skip rather than fail so the tip is retried next tick
		# instead of waiting for main to move. Issue #10266: record whether the
		# gate cancelled itself for a long runner wait, so the workflow's marker
		# step lets the poller retry it within the hour.
		gate_cancel_cause_value="$(gate_cancel_cause "${gate_run_id}" || echo unknown)"
		case "${gate_cancel_cause_value}" in
			runner_wait|job_timeout|other|unknown) ;;
			*) gate_cancel_cause_value="unknown" ;;
		esac
		emit_output gate_cancel_cause "${gate_cancel_cause_value}"
		skip_cycle smoke_gate_cancelled "run=${gate_run_id} cause=${gate_cancel_cause_value}"
	fi
	if [ "${gate_conclusion}" != "success" ]; then
		# Issue #11980: one jobs read shared by the failure location and the
		# infrastructure classification (an empty value means it failed).
		gate_failure_jobs_json="$(gate_failure_jobs_read "${gate_run_id}")" || gate_failure_jobs_json=""
		gate_failure_where="$(gate_failure_location "${gate_run_id}" "${gate_failure_jobs_json}" || echo "failed_job=unknown failed_step=unknown")"
		gate_failure_cause_value="$(gate_failure_infra_cause "${gate_run_id}" "${gate_failure_jobs_json}" || echo unknown)"
		case "${gate_failure_cause_value}" in
			infra|other|unknown) ;;
			*) gate_failure_cause_value="unknown" ;;
		esac
		emit_output gate_failure_cause "${gate_failure_cause_value}"
		fail_cycle smoke_gate_failed "run=${gate_run_id} conclusion=${gate_conclusion} ${gate_failure_where} cause=${gate_failure_cause_value}"
	fi
	# Pinned: the gate ran on the frozen branch, so its head must be the candidate.
	if [ "${pin_mode}" = "true" ]; then
		if ! [[ "${gate_head_sha:-}" =~ ^[0-9a-f]{40}$ ]] || [ "${gate_head_sha}" != "${pin_candidate_sha}" ]; then
			fail_cycle pin_head_mismatch "gate_head=${gate_head_sha:-none} candidate=${pin_candidate_sha}"
		fi
		smoke_sha="${pin_candidate_sha}"
	# The gate checked out whatever main was when its run started; that commit,
	# not the tip read before dispatch, is what was smoke-tested. Anything that
	# lands after it shows up as untested in the poller's quiescence check.
	elif [[ "${gate_head_sha:-}" =~ ^[0-9a-f]{40}$ ]]; then
		if [ "${gate_head_sha}" != "${main_tip}" ]; then
			echo "::warning::main advanced from ${main_tip} to ${gate_head_sha} before the smoke gate started; recording the gate's head as the smoke-tested commit."
		fi
		smoke_sha="${gate_head_sha}"
	fi
	echo "Smoke gate passed on ${smoke_sha} (run ${gate_run_id})."

	# The dispatcher reads the analysis docs from this checkout and stamps
	# GITHUB_SHA into the project description, so both must be the smoke-tested
	# commit, not the tip this job happened to check out. Move the working tree
	# there when the gate tested a newer commit (or, pinned, when the candidate
	# advanced past the tip read at cycle start); refuse the cycle if that fails.
	if [ "${smoke_sha}" != "${main_tip}" ]; then
		if ! git fetch --quiet --depth 1 origin "${smoke_sha}" \
			|| ! git checkout --quiet --detach "${smoke_sha}" \
			|| [ "$(git rev-parse HEAD 2>/dev/null || true)" != "${smoke_sha}" ]; then
			fail_cycle smoke_head_checkout_failed "sha=${smoke_sha}"
		fi
		echo "Checked out the smoke-tested commit ${smoke_sha} for the proving dispatch."
	fi

	# 8. Proving run.
	dispatch_output="$(APPLY_ANALYSIS_ROLE=proving \
		APPLY_ANALYSIS_PINNED="${pin_mode}" \
		APPLY_ANALYSIS_CYCLE_BASELINE_SHA="${cycle_baseline_sha}" \
		APPLY_ANALYSIS_SMOKE_SHA="${smoke_sha}" \
		GITHUB_SHA="${smoke_sha}" \
		GITHUB_OUTPUT="" \
		bash "${APPLY_ANALYSIS_DISPATCHER}")"
	printf '%s\n' "${dispatch_output}"
	dispatched_doc="$(printf '%s\n' "${dispatch_output}" | sed -n 's/^APPLY_ANALYSIS_DISPATCHED doc=\([^ ]*\).*/\1/p')"
	if [ -z "${dispatched_doc}" ]; then
		skip_reason="$(printf '%s\n' "${dispatch_output}" | sed -n 's/^APPLY_ANALYSIS_SKIPPED reason=\([^ ]*\).*/\1/p' | tail -n 1)"
		skip_cycle "dispatcher:${skip_reason:-unknown}" "smoke_run=${gate_run_id}"
	fi
	echo "PROMOTE_CYCLE_DISPATCHED doc=${dispatched_doc} baseline=${cycle_baseline_sha} smoke=${smoke_sha} pinned=${pin_mode}"
	# The proving run now carries the cycle: keep the freeze tag until the poller
	# releases it on a terminal promotion state.
	trap - EXIT
	PIN_TAG_CREATED=false
	emit_output outcome dispatched
	emit_output doc "${dispatched_doc}"
	emit_output baseline_sha "${cycle_baseline_sha}"
	emit_output pinned "${pin_mode}"
	emit_output candidate_sha "${pin_candidate_sha}"
}

# promote_cycle_async_gate_runs_read: the workflow_dispatch gate runs listing
# (per_page=50) read by guard 2b, the finish check and the streak reader.
# stdout is the body; exit 1 on a failed read or a body without the array.
promote_cycle_async_gate_runs_read()
{
	local agr_out=""
	agr_out="$(promote_cycle_gate_runs_read "repos/${GITHUB_REPOSITORY}/actions/workflows/${PROMOTE_CYCLE_GATE_WORKFLOW_FILE}/runs?event=workflow_dispatch&per_page=50&exclude_pull_requests=true" 2> >(grep -a '^GH_READ_FALLBACK ' >&2 || true))" || return 1
	printf '%s' "${agr_out}" | jq -e '(.workflow_runs | type) == "array"' >/dev/null 2>&1 || return 1
	printf '%s' "${agr_out}"
}

# promote_cycle_newest_cycle_gate <gate_runs_json>: one field a line (id,
# status, conclusion, created_at, updated_at, head_branch, cycle run id) of
# the newest `Test & Mark Stable Release [cycle:<id>]` run, or nothing.
promote_cycle_newest_cycle_gate()
{
	printf '%s' "$1" | jq -r '[.workflow_runs[]? | select((.display_title // "") | test("^Test & Mark Stable Release \\[cycle:[0-9]+\\]$"))] | sort_by(.created_at) | last // empty
		| ((.id // "") | tostring), ((.status // "") | tostring), ((.conclusion // "") | tostring), ((.created_at // "") | tostring), ((.updated_at // "") | tostring), ((.head_branch // "") | tostring), ((.display_title // "") | capture("\\[cycle:(?<c>[0-9]+)\\]$").c)' 2>/dev/null || true
}

# promote_cycle_async_start_updated <self_runs_json> <run_id>: the updated_at
# of that run when it is a schedule or [cycle-retry] cycle run that concluded
# success (a start run), or nothing.
promote_cycle_async_start_updated()
{
	printf '%s' "$1" | jq -r --arg id "$2" --arg retry_title "${PROMOTE_CYCLE_RETRY_TITLE}" --arg infra_title "${PROMOTE_CYCLE_INFRA_RETRY_TITLE}" '[.workflow_runs[]? | select(((.id // "") | tostring) == $id and (.event == "schedule" or (.event == "workflow_dispatch" and ((.display_title // "") == $retry_title or (.display_title // "") == $infra_title))) and .status == "completed" and .conclusion == "success")] | first | .updated_at // empty' 2>/dev/null || true
}

# promote_cycle_finish_runs <self_runs_json> <gate_run_id> [success]: how many
# runs carry the finish title of that gate (any status), or with `success`
# only the other completed successful ones. Empty on a parse failure.
promote_cycle_finish_runs()
{
	printf '%s' "$1" | jq -r --arg title "${PROMOTE_CYCLE_FINISH_TITLE_PREFIX} [gate:$2]" --arg me "${GITHUB_RUN_ID}" --arg mode "${3:-any}" '[.workflow_runs[]? | select((.display_title // "") == $title) | select($mode == "any" or ((((.id // "") | tostring) != $me) and .status == "completed" and .conclusion == "success"))] | length' 2>/dev/null || true
}

# promote_cycle_state_artifact_count <run_id>: how many unexpired
# promote-cycle-state artifacts that run has (one artifacts read). stdout is
# the count; exit 1 on a failed read or an unparseable body.
promote_cycle_state_artifact_count()
{
	local sac_body="" sac_count=""
	sac_body="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/runs/$1/artifacts?name=${PROMOTE_CYCLE_STATE_ARTIFACT}" 2>/dev/null)" || return 1
	sac_count="$(printf '%s' "${sac_body}" | jq -r --arg n "${PROMOTE_CYCLE_STATE_ARTIFACT}" 'if (.artifacts | type) == "array" then [.artifacts[] | select((.name // "") == $n and ((.expired // false) | not))] | length else empty end' 2>/dev/null || true)"
	[[ "${sac_count}" =~ ^[0-9]+$ ]] || return 1
	printf '%s' "${sac_count}"
}

# Seconds a gate may run and still have completed before its asynchronous
# start run ended (artifact upload, skipped marker steps, teardown). A gate
# that completed at or before its start run ended and ran longer than this was
# waited for in the job; a shorter one is ambiguous (a startup_failure or an
# immediate cancel of an asynchronous start), so the state artifact decides,
# and only while the start run ended less than PROMOTE_CYCLE_GATE_MAX_HOURS
# ago: an asynchronous start uploads its artifact before it ends, so a later
# read cannot change the answer, and the window outlasts hours of poller queue
# delay (#11043). Reads stay bounded (§14): at most one a tick, only for such a
# fast gate, only inside that window; an in-job fast gate without an artifact
# costs that read each tick until the window ends.
PROMOTE_CYCLE_ASYNC_FAST_GATE_SECS=3600

# promote_cycle_gate_in_flight_guard (guard 2b, whatever the async switch says): skips with
# gate_in_flight while the newest [cycle:<id>] gate run is live (not a wedged
# queued run), or completed less than PROMOTE_CYCLE_GATE_MAX_HOURS ago after
# its start run ended (an asynchronous start) with no finish run yet, so
# pin_freeze never deletes that cycle's freeze tag as stale. One gate listing,
# cached in PROMOTE_CYCLE_ASYNC_GATE_RUNS_JSON; the finish lookup reads guard
# 1's self_runs_json. A failed read skips guard_unavailable (fail closed);
# unreadable timestamps let the cycle run (the listing check is best effort).
promote_cycle_gate_in_flight_guard()
{
	local gif_fields="" gif_id="" gif_status="" gif_conclusion="" gif_created="" gif_updated="" gif_branch="" gif_cycle=""
	local gif_wedged="" gif_start_updated="" gif_start_epoch="" gif_updated_epoch="" gif_finish="" gif_age="" gif_created_epoch="" gif_state_count=""
	if ! PROMOTE_CYCLE_ASYNC_GATE_RUNS_JSON="$(promote_cycle_async_gate_runs_read)"; then
		PROMOTE_CYCLE_ASYNC_GATE_RUNS_JSON=""
		skip_cycle guard_unavailable "lookup=workflow-runs:${PROMOTE_CYCLE_GATE_WORKFLOW_FILE}"
	fi
	gif_fields="$(promote_cycle_newest_cycle_gate "${PROMOTE_CYCLE_ASYNC_GATE_RUNS_JSON}")"
	{ IFS= read -r gif_id; IFS= read -r gif_status; IFS= read -r gif_conclusion; IFS= read -r gif_created; IFS= read -r gif_updated; IFS= read -r gif_branch; IFS= read -r gif_cycle; } <<< "${gif_fields}" || true
	[[ "${gif_id:-}" =~ ^[0-9]{1,20}$ ]] || return 0
	case "${gif_status}" in
		queued|in_progress|waiting|requested|pending)
			# The same selection as promote_cycle_newest_cycle_gate, so the same run.
			gif_wedged="$(printf '%s' "${PROMOTE_CYCLE_ASYNC_GATE_RUNS_JSON}" | jq -r --argjson zq_cutoff "${zq_cutoff:-0}" "${zq_def:-def is_wedged_queued(\$cutoff): false;}"'[.workflow_runs[]? | select((.display_title // "") | test("^Test & Mark Stable Release \\[cycle:[0-9]+\\]$"))] | sort_by(.created_at) | last | if . != null and is_wedged_queued($zq_cutoff) then "true" else "false" end' 2>/dev/null || echo false)"
			if [ "${gif_wedged}" = "true" ]; then
				echo "Gate run ${gif_id} is a wedged queued run; it does not hold the cycle."
				return 0
			fi
			skip_cycle gate_in_flight "run=${gif_id}"
			;;
		completed)
			[[ "${gif_cycle:-}" =~ ^[0-9]{1,20}$ ]] || return 0
			gif_start_updated="$(promote_cycle_async_start_updated "${self_runs_json:-}" "${gif_cycle}")"
			[ -n "${gif_start_updated}" ] || return 0
			gif_start_epoch="$(release_blocker_epoch_from_iso "${gif_start_updated}")"
			gif_updated_epoch="$(release_blocker_epoch_from_iso "${gif_updated}")"
			[[ "${gif_start_epoch}" =~ ^[0-9]+$ ]] && [[ "${gif_updated_epoch}" =~ ^[0-9]+$ ]] || return 0
			if [ "${gif_start_epoch}" -ge "${gif_updated_epoch}" ]; then
				# An in-job cycle ended after its gate: nothing to finish. A gate
				# that completed fast may still belong to an asynchronous start;
				# its state artifact decides (one read, fail open).
				gif_created_epoch="$(release_blocker_epoch_from_iso "${gif_created}")"
				[[ "${gif_created_epoch}" =~ ^[0-9]+$ ]] || return 0
				[ $(( gif_updated_epoch - gif_created_epoch )) -lt "${PROMOTE_CYCLE_ASYNC_FAST_GATE_SECS}" ] || return 0
				[ $(( $(date +%s) - gif_start_epoch )) -lt $(( PROMOTE_CYCLE_GATE_MAX_HOURS * 3600 )) ] || return 0
				gif_state_count="$(promote_cycle_state_artifact_count "${gif_cycle}")" || return 0
				[ "${gif_state_count}" -gt 0 ] || return 0
			fi
			gif_finish="$(promote_cycle_finish_runs "${self_runs_json:-}" "${gif_id}")"
			[[ "${gif_finish}" =~ ^[0-9]+$ ]] && [ "${gif_finish}" -eq 0 ] || return 0
			gif_age=$(( $(date +%s) - gif_updated_epoch ))
			[ "${gif_age}" -lt $(( PROMOTE_CYCLE_GATE_MAX_HOURS * 3600 )) ] || return 0
			# A start run without the state artifact (an in-job wait whose gate
			# cancel was finalised after the run ended) never gets a finish run,
			# so it must not hold ticks. One read, only on this path; a failed
			# read keeps the hold (fail closed).
			if [ -z "${gif_state_count}" ] && gif_state_count="$(promote_cycle_state_artifact_count "${gif_cycle}")" && [ "${gif_state_count}" -eq 0 ]; then
				echo "Gate run ${gif_id} has no ${PROMOTE_CYCLE_STATE_ARTIFACT} artifact on run ${gif_cycle}; no finish run can come, so it does not hold the cycle."
				return 0
			fi
			skip_cycle gate_in_flight "run=${gif_id} pending=finish"
			;;
	esac
	return 0
}

# promote_cycle_write_state: writes promote-cycle-state.json (mode 0600) for
# the finish run, right before the gate dispatch. Exit 1 on any failure; the
# caller then waits for the gate in the job, as before #11043.
promote_cycle_write_state()
{
	local ws_file="${PROMOTE_CYCLE_STATE_DIR}/${PROMOTE_CYCLE_STATE_FILE_NAME}" ws_at="" ws_iso=""
	[[ "${GITHUB_RUN_ID}" =~ ^[1-9][0-9]{0,19}$ ]] || return 1
	mkdir -p "${PROMOTE_CYCLE_STATE_DIR}" 2>/dev/null || return 1
	ws_at="$(date +%s)"
	ws_iso="$(date -u -d "@${ws_at}" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || true)"
	(
		umask 077
		jq -n \
			--arg schema "promote_cycle_state.v1" \
			--arg run "${GITHUB_RUN_ID}" \
			--arg baseline "${cycle_baseline_sha}" \
			--arg tip "${main_tip}" \
			--arg pin "${pin_mode}" \
			--arg cand "${pin_candidate_sha}" \
			--arg ref "${gate_ref}" \
			--argjson at "${ws_at}" \
			--arg at_iso "${ws_iso}" \
			'{schema: $schema, cycle_run_id: $run, cycle_baseline_sha: $baseline, main_tip: $tip, pin_mode: $pin, pin_candidate_sha: $cand, gate_ref: $ref, gate_dispatched_at: $at, gate_dispatched_at_iso: $at_iso}' > "${ws_file}"
	) 2>/dev/null || return 1
	chmod 600 "${ws_file}" 2>/dev/null || true
	jq -e '.schema == "promote_cycle_state.v1"' "${ws_file}" >/dev/null 2>&1 || return 1
	return 0
}

# Poller finish check (PROMOTE_CYCLE_FINISH_CHECK_ONLY=true). Finds the newest
# [cycle:<X>] gate run G. It dispatches promote-main-to-stable.yml with
# cycle_finish_gate_run=G (outcome=dispatched) when X is a successful
# schedule or [cycle-retry] run that ended before G completed (an
# asynchronous start), no `[cycle-finish] [gate:G]` run exists in any status,
# and X's promote-cycle-state artifact is unexpired. A G still running is
# not_due until PROMOTE_CYCLE_GATE_MAX_HOURS after its creation, then gets the
# same dispatch (outcome=gate_overdue). It runs whatever
# PROMOTE_CYCLE_ASYNC_GATE_ENABLED says, so a cycle started before the switch
# went off still finishes. API calls (§14): 0 when disabled; 2 listings (this
# workflow per_page=100, the gate per_page=50); +1 artifacts read and +1
# dispatch only for a due gate without a finish run. Always exits 0.
promote_cycle_finish_check()
{
	local fc_runs="" fc_gate_runs="" fc_fields="" fc_gate_id="" fc_gate_status="" fc_gate_conclusion="" fc_gate_created="" fc_gate_updated="" fc_gate_branch="" fc_cycle=""
	local fc_start_updated="" fc_start_epoch="" fc_gate_updated_epoch="" fc_gate_created_epoch="" fc_finish="" fc_age="" fc_outcome="dispatched" fc_artifact_count=""
	local fc_none_detail="state_missing"
	if ! is_truthy "${PROMOTE_CYCLE_ENABLED}"; then
		echo "PROMOTE_CYCLE_FINISH outcome=disabled gate_run=none cycle_run=none"
		return 0
	fi
	if ! fc_runs="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/workflows/${PROMOTE_CYCLE_WORKFLOW_FILE}/runs?per_page=100" 2>/dev/null)" \
		|| ! printf '%s' "${fc_runs}" | jq -e '(.workflow_runs | type) == "array"' >/dev/null 2>&1; then
		echo "PROMOTE_CYCLE_FINISH outcome=read_failed gate_run=none cycle_run=none lookup=runs"
		return 0
	fi
	if ! fc_gate_runs="$(promote_cycle_async_gate_runs_read)"; then
		echo "PROMOTE_CYCLE_FINISH outcome=read_failed gate_run=none cycle_run=none lookup=gate_runs"
		return 0
	fi
	fc_fields="$(promote_cycle_newest_cycle_gate "${fc_gate_runs}")"
	{ IFS= read -r fc_gate_id; IFS= read -r fc_gate_status; IFS= read -r fc_gate_conclusion; IFS= read -r fc_gate_created; IFS= read -r fc_gate_updated; IFS= read -r fc_gate_branch; IFS= read -r fc_cycle; } <<< "${fc_fields}" || true
	if ! [[ "${fc_gate_id:-}" =~ ^[0-9]{1,20}$ ]] || ! [[ "${fc_cycle:-}" =~ ^[0-9]{1,20}$ ]]; then
		echo "PROMOTE_CYCLE_FINISH outcome=none gate_run=none cycle_run=none"
		return 0
	fi
	fc_start_updated="$(promote_cycle_async_start_updated "${fc_runs}" "${fc_cycle}")"
	if [ -z "${fc_start_updated}" ]; then
		echo "PROMOTE_CYCLE_FINISH outcome=none gate_run=${fc_gate_id} cycle_run=${fc_cycle} detail=start_not_completed"
		return 0
	fi
	if [ "${fc_gate_status}" = "completed" ]; then
		fc_start_epoch="$(release_blocker_epoch_from_iso "${fc_start_updated}")"
		fc_gate_updated_epoch="$(release_blocker_epoch_from_iso "${fc_gate_updated}")"
		if ! [[ "${fc_start_epoch}" =~ ^[0-9]+$ ]] || ! [[ "${fc_gate_updated_epoch}" =~ ^[0-9]+$ ]]; then
			echo "PROMOTE_CYCLE_FINISH outcome=read_failed gate_run=${fc_gate_id} cycle_run=${fc_cycle} lookup=updated_at"
			return 0
		fi
		if [ "${fc_start_epoch}" -ge "${fc_gate_updated_epoch}" ]; then
			# The start run ended after its gate. A long gate was waited for in
			# the job: nothing to finish. A fast one (startup_failure, an
			# immediate cancel) may have completed before an asynchronous start
			# run's upload and teardown, so the state artifact decides below,
			# while the start run ended less than PROMOTE_CYCLE_GATE_MAX_HOURS
			# ago (bounded reads; a delayed poller still finds it).
			fc_gate_created_epoch="$(release_blocker_epoch_from_iso "${fc_gate_created}")"
			if ! [[ "${fc_gate_created_epoch}" =~ ^[0-9]+$ ]] \
				|| [ $(( fc_gate_updated_epoch - fc_gate_created_epoch )) -ge "${PROMOTE_CYCLE_ASYNC_FAST_GATE_SECS}" ] \
				|| [ $(( $(date +%s) - fc_start_epoch )) -ge $(( PROMOTE_CYCLE_GATE_MAX_HOURS * 3600 )) ]; then
				echo "PROMOTE_CYCLE_FINISH outcome=none gate_run=${fc_gate_id} cycle_run=${fc_cycle} detail=in_job"
				return 0
			fi
			fc_none_detail="in_job"
		fi
	fi
	fc_finish="$(promote_cycle_finish_runs "${fc_runs}" "${fc_gate_id}")"
	if ! [[ "${fc_finish}" =~ ^[0-9]+$ ]]; then
		echo "PROMOTE_CYCLE_FINISH outcome=read_failed gate_run=${fc_gate_id} cycle_run=${fc_cycle} lookup=runs"
		return 0
	fi
	if [ "${fc_finish}" -gt 0 ]; then
		echo "PROMOTE_CYCLE_FINISH outcome=already_finished gate_run=${fc_gate_id} cycle_run=${fc_cycle}"
		return 0
	fi
	if [ "${fc_gate_status}" != "completed" ]; then
		fc_gate_created_epoch="$(release_blocker_epoch_from_iso "${fc_gate_created}")"
		if ! [[ "${fc_gate_created_epoch}" =~ ^[0-9]+$ ]]; then
			echo "PROMOTE_CYCLE_FINISH outcome=read_failed gate_run=${fc_gate_id} cycle_run=${fc_cycle} lookup=created_at"
			return 0
		fi
		fc_age=$(( $(date +%s) - fc_gate_created_epoch ))
		[ "${fc_age}" -ge 0 ] || fc_age=0
		if [ "${fc_age}" -lt $(( PROMOTE_CYCLE_GATE_MAX_HOURS * 3600 )) ]; then
			echo "PROMOTE_CYCLE_FINISH outcome=not_due gate_run=${fc_gate_id} cycle_run=${fc_cycle} status=$(printf '%s' "${fc_gate_status}" | tr -cd 'a-z_') age_secs=${fc_age}"
			return 0
		fi
		fc_outcome="gate_overdue"
	fi
	if ! fc_artifact_count="$(promote_cycle_state_artifact_count "${fc_cycle}")"; then
		echo "PROMOTE_CYCLE_FINISH outcome=read_failed gate_run=${fc_gate_id} cycle_run=${fc_cycle} lookup=artifacts"
		return 0
	fi
	if [ "${fc_artifact_count}" -eq 0 ]; then
		echo "PROMOTE_CYCLE_FINISH outcome=none gate_run=${fc_gate_id} cycle_run=${fc_cycle} detail=${fc_none_detail}"
		return 0
	fi
	# One attempt, no gh_retry: a retried dispatch is not idempotent. A lost
	# dispatch is retried on the next tick (still no finish run); the finish
	# run's concurrency group and its own already_finished checks cover a race.
	if gh workflow run "${PROMOTE_CYCLE_WORKFLOW_FILE}" --repo "${GITHUB_REPOSITORY}" --ref "${PROMOTE_CYCLE_DEFAULT_BRANCH}" -f "cycle_finish_gate_run=${fc_gate_id}" >/dev/null 2>&1; then
		echo "PROMOTE_CYCLE_FINISH outcome=${fc_outcome} gate_run=${fc_gate_id} cycle_run=${fc_cycle}"
	else
		echo "::warning::PROMOTE_CYCLE_FINISH outcome=dispatch_failed gate_run=${fc_gate_id} cycle_run=${fc_cycle}"
	fi
	return 0
}

# Finish phase (PROMOTE_CYCLE_FINISH_GATE_RUN=<G>, the `[cycle-finish]` run).
# Trusts nothing it reads before cross-checking it: the gate run must be a
# workflow_dispatch run of the gate workflow titled [cycle:<X>]; X must be a
# successful schedule or [cycle-retry] run in this workflow's listing; X's
# state artifact must parse, name X, carry 40-hex SHAs, a ref that matches the
# pin mode and the gate run's branch, and a dispatch time no later than 300 s
# after the gate run's creation. Already finished (another successful finish
# run of G, or the trusted baseline marker of this cycle's proving run)
# prints PROMOTE_CYCLE_FINISH outcome=already_finished and exits 0. Pinned,
# the EXIT trap that releases promote-cycle-frozen is armed only when the tag
# still points at this cycle's candidate. A gate still running after
# PROMOTE_CYCLE_GATE_MAX_HOURS ends the cycle with smoke_gate_timeout
# detail=gate_overdue (the gate is not cancelled). Otherwise the post-gate
# steps run unchanged (promote_cycle_gate_outcome_tail).
# API calls: 1 gate run read, 1 runs listing (per_page=100, the finish
# check's page size, so a start run the check found is found here too),
# the artifact download, the baseline-marker search (+ comment reads), and
# pinned at most 2 freeze-tag reads.
promote_cycle_finish_phase()
{
	local fp_gate="${PROMOTE_CYCLE_FINISH_GATE_RUN}" fp_gate_json="" fp_fields="" fp_id="" fp_path_ok="" fp_event="" fp_status="" fp_conclusion=""
	local fp_branch="" fp_head="" fp_created="" fp_cycle="" fp_done="" fp_dir="" fp_file="" fp_state="" fp_schema="" fp_run="" fp_baseline=""
	local fp_tip="" fp_pin="" fp_cand="" fp_ref="" fp_at="" fp_created_epoch="" fp_age="" fp_last="" fp_last_rc=0 fp_tag="" fp_tag_rc=0
	if ! [[ "${fp_gate}" =~ ^[1-9][0-9]{0,19}$ ]]; then
		fail_cycle finish_input_invalid "cycle_finish_gate_run=$(printf '%s' "${fp_gate}" | tr -cd '0-9A-Za-z_-' | cut -c1-40)"
	fi
	if ! is_truthy "${PROMOTE_CYCLE_ENABLED}"; then
		skip_cycle disabled
	fi
	if ! fp_gate_json="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/runs/${fp_gate}" 2>/dev/null)"; then
		fail_cycle finish_state_unavailable "lookup=gate_run run=${fp_gate}"
	fi
	fp_fields="$(printf '%s' "${fp_gate_json}" | jq -r --arg file "${PROMOTE_CYCLE_GATE_WORKFLOW_FILE}" 'if type == "object" then
			((.id // "") | tostring),
			(if ((.path // "") | tostring | split("@")[0] | endswith("/" + $file)) then "true" else "false" end),
			((.event // "") | tostring), ((.status // "") | tostring), ((.conclusion // "") | tostring),
			((.head_branch // "") | tostring), ((.head_sha // "") | tostring), ((.created_at // "") | tostring),
			((.display_title // "") | tostring | ((capture("^Test & Mark Stable Release \\[cycle:(?<c>[0-9]+)\\]$") | .c) // ""))
		else empty end' 2>/dev/null || true)"
	{ IFS= read -r fp_id; IFS= read -r fp_path_ok; IFS= read -r fp_event; IFS= read -r fp_status; IFS= read -r fp_conclusion; IFS= read -r fp_branch; IFS= read -r fp_head; IFS= read -r fp_created; IFS= read -r fp_cycle; } <<< "${fp_fields}" || true
	if [ "${fp_id:-}" != "${fp_gate}" ] || [ "${fp_path_ok:-}" != "true" ] || [ "${fp_event:-}" != "workflow_dispatch" ] || ! [[ "${fp_cycle:-}" =~ ^[1-9][0-9]{0,19}$ ]]; then
		fail_cycle finish_state_unavailable "lookup=gate_run run=${fp_gate}"
	fi
	# Guard 1's listing: the start run, an earlier finish run, and the streak
	# reader's ticks all come from it. per_page=100 like the finish check that
	# dispatched this run, so its start run is on the page.
	if ! self_runs_json="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/workflows/${PROMOTE_CYCLE_WORKFLOW_FILE}/runs?per_page=100" 2>/dev/null)" \
		|| ! printf '%s' "${self_runs_json}" | jq -e '(.workflow_runs | type) == "array"' >/dev/null 2>&1; then
		fail_cycle finish_state_unavailable "lookup=runs"
	fi
	PROMOTE_CYCLE_FINISH_START_RUN="${fp_cycle}"
	if [ -z "$(promote_cycle_async_start_updated "${self_runs_json}" "${fp_cycle}")" ]; then
		fail_cycle finish_state_unavailable "lookup=start_run run=${fp_cycle}"
	fi
	fp_done="$(promote_cycle_finish_runs "${self_runs_json}" "${fp_gate}" success)"
	if [[ "${fp_done}" =~ ^[0-9]+$ ]] && [ "${fp_done}" -gt 0 ]; then
		echo "PROMOTE_CYCLE_FINISH outcome=already_finished gate_run=${fp_gate} cycle_run=${fp_cycle}"
		emit_output outcome already_finished
		exit 0
	fi
	fp_dir="$(mktemp -d)"
	if ! gh_retry gh run download "${fp_cycle}" --repo "${GITHUB_REPOSITORY}" --name "${PROMOTE_CYCLE_STATE_ARTIFACT}" --dir "${fp_dir}" >/dev/null 2>&1; then
		rm -rf "${fp_dir}"
		fail_cycle finish_state_unavailable "lookup=artifact run=${fp_cycle}"
	fi
	fp_file="${fp_dir}/${PROMOTE_CYCLE_STATE_FILE_NAME}"
	if [ -f "${fp_file}" ] && [ ! -L "${fp_file}" ]; then
		fp_state="$(jq -r 'if type == "object" then
				((.schema // "") | tostring), ((.cycle_run_id // "") | tostring), ((.cycle_baseline_sha // "") | tostring),
				((.main_tip // "") | tostring), ((.pin_mode // "") | tostring), ((.pin_candidate_sha // "") | tostring),
				((.gate_ref // "") | tostring), ((.gate_dispatched_at // "") | tostring)
			else empty end' "${fp_file}" 2>/dev/null || true)"
	fi
	rm -rf "${fp_dir}"
	{ IFS= read -r fp_schema; IFS= read -r fp_run; IFS= read -r fp_baseline; IFS= read -r fp_tip; IFS= read -r fp_pin; IFS= read -r fp_cand; IFS= read -r fp_ref; IFS= read -r fp_at; } <<< "${fp_state}" || true
	[ "${fp_schema:-}" = "promote_cycle_state.v1" ] || fail_cycle finish_state_mismatch "field=schema"
	[ "${fp_run:-}" = "${fp_cycle}" ] || fail_cycle finish_state_mismatch "field=cycle_run_id"
	[[ "${fp_baseline:-}" =~ ^[0-9a-f]{40}$ ]] || fail_cycle finish_state_mismatch "field=cycle_baseline_sha"
	[[ "${fp_tip:-}" =~ ^[0-9a-f]{40}$ ]] || fail_cycle finish_state_mismatch "field=main_tip"
	case "${fp_pin:-}" in
		true)
			[[ "${fp_cand:-}" =~ ^[0-9a-f]{40}$ ]] && [ "${fp_cand}" = "${fp_baseline}" ] || fail_cycle finish_state_mismatch "field=pin_candidate_sha"
			[ "${fp_ref:-}" = "${PROMOTE_CYCLE_PIN_BRANCH}" ] || fail_cycle finish_state_mismatch "field=gate_ref"
			;;
		false)
			[ -z "${fp_cand:-}" ] || fail_cycle finish_state_mismatch "field=pin_candidate_sha"
			[ "${fp_ref:-}" = "${PROMOTE_CYCLE_DEFAULT_BRANCH}" ] || fail_cycle finish_state_mismatch "field=gate_ref"
			;;
		*)
			fail_cycle finish_state_mismatch "field=pin_mode"
			;;
	esac
	[[ "${fp_at:-}" =~ ^[0-9]{1,12}$ ]] || fail_cycle finish_state_mismatch "field=gate_dispatched_at"
	[ "${fp_branch:-}" = "${fp_ref}" ] || fail_cycle finish_state_mismatch "field=gate_head_branch"
	fp_created_epoch="$(release_blocker_epoch_from_iso "${fp_created}")"
	# The gate is created seconds after the state's dispatch time; allow 300 s
	# of clock skew before it and an hour after it.
	if ! [[ "${fp_created_epoch}" =~ ^[0-9]+$ ]] || [ "${fp_created_epoch}" -lt $(( fp_at - 300 )) ] || [ "${fp_created_epoch}" -gt $(( fp_at + 3600 )) ]; then
		fail_cycle finish_state_mismatch "field=gate_created_at"
	fi
	# The proving run of this baseline already exists (its marker comment).
	set +e
	fp_last="$(last_cycle_baseline_sha)"
	fp_last_rc=$?
	set -e
	if [ "${fp_last_rc}" -ne 0 ]; then
		skip_cycle guard_unavailable "search=${CYCLE_BASELINE_MARKER}"
	fi
	if [ "${fp_last}" = "${fp_baseline}" ]; then
		echo "PROMOTE_CYCLE_FINISH outcome=already_finished gate_run=${fp_gate} cycle_run=${fp_cycle}"
		emit_output outcome already_finished
		exit 0
	fi
	# Freeze ownership: release the tag on a stop only when it is this cycle's.
	if [ "${fp_pin}" = "true" ]; then
		set +e
		fp_tag="$(resolve_tag_commit "${PROMOTE_CYCLE_PIN_TAG}")"
		fp_tag_rc=$?
		set -e
		if [ "${fp_tag_rc}" -eq 0 ] && [ "${fp_tag}" = "${fp_cand}" ]; then
			PIN_TAG_CREATED=true
			trap pin_release_freeze EXIT
		else
			echo "::warning::The ${PROMOTE_CYCLE_PIN_TAG} tag does not point at this cycle's candidate ${fp_cand} (lookup rc=${fp_tag_rc}); the finish run leaves it alone."
		fi
	fi
	main_tip="${fp_tip}"
	cycle_baseline_sha="${fp_baseline}"
	pin_mode="${fp_pin}"
	pin_candidate_sha="${fp_cand}"
	gate_ref="${fp_ref}"
	smoke_sha="${cycle_baseline_sha}"
	gate_run_id="${fp_gate}"
	gate_conclusion=""
	gate_head_sha=""
	echo "Smoke gate run: ${gate_run_id} (finishing the cycle started by run ${fp_cycle})"
	emit_output smoke_run_id "${gate_run_id}"
	if [ "${fp_status}" != "completed" ]; then
		fp_age=$(( $(date +%s) - fp_created_epoch ))
		if [ "${fp_age}" -ge $(( PROMOTE_CYCLE_GATE_MAX_HOURS * 3600 )) ]; then
			echo "PROMOTE_CYCLE_FINISH outcome=gate_overdue gate_run=${fp_gate} cycle_run=${fp_cycle}"
			fail_cycle smoke_gate_timeout "run=${fp_gate} still running after ${fp_age}s detail=gate_overdue"
		fi
		fail_cycle finish_not_due "run=${fp_gate} status=$(printf '%s' "${fp_status}" | tr -cd 'a-z_')"
	fi
	gate_conclusion="$(printf '%s' "${fp_conclusion}" | tr -cd 'a-z_')"
	gate_head_sha="${fp_head}"
	# The dispatcher reads the docs from this checkout. This job checked out
	# main as it is now; the in-job path ran on the tip read at cycle start,
	# so move there first (the tail moves on to the gate's head if needed).
	if [ "${gate_conclusion}" = "success" ] && [ "$(git rev-parse HEAD 2>/dev/null || true)" != "${main_tip}" ]; then
		if ! git fetch --quiet --depth 1 origin "${main_tip}" \
			|| ! git checkout --quiet --detach "${main_tip}" \
			|| [ "$(git rev-parse HEAD 2>/dev/null || true)" != "${main_tip}" ]; then
			fail_cycle smoke_head_checkout_failed "sha=${main_tip}"
		fi
	fi
	promote_cycle_gate_outcome_tail
}

if is_truthy "${PROMOTE_CYCLE_RETRY_CHECK_ONLY}"; then
	promote_cycle_retry_check || true
	exit 0
fi
# Issue #11043: the poller's finish check, then a finish run (which takes
# priority over cycle_retry; the workflow never sets both).
if is_truthy "${PROMOTE_CYCLE_FINISH_CHECK_ONLY}"; then
	promote_cycle_finish_check || true
	exit 0
fi
# Promote-cycle P2 (Refs #11258): the cycle job's P2 marker steps run only
# when this output is true, so PROMOTE_CYCLE_EVENT_START_ENABLED=false keeps
# the run graph as before. Stdout is unchanged. Emitted before the finish
# branch: with the async smoke gate (the default) the [cycle-finish] run is
# the one that ends `dispatched` or `failed:smoke_gate_failed`, so its marker
# steps need this output too.
if is_truthy "${PROMOTE_CYCLE_EVENT_START_ENABLED}"; then
	emit_output event_start true
else
	emit_output event_start false
fi

if [ -n "${PROMOTE_CYCLE_FINISH_GATE_RUN}" ]; then
	promote_cycle_finish_phase
	exit 0
fi

if ! is_truthy "${PROMOTE_CYCLE_ENABLED}"; then
	skip_cycle disabled
fi

# 0. Stable rollback hold (#9342): before guard 1 and any pinned-mode freeze,
#    so a held cycle never leaves a frozen tag behind. `unknown`, a failing
#    or missing helper and any unexpected output all skip (fail closed).
stable_hold_line="$(bash "${SCRIPT_DIR}/stable_hold.sh" read || true)"
case "${stable_hold_line}" in
	inactive) ;;
	"active "*)
		stable_hold_to="${stable_hold_line#active }"
		[[ "${stable_hold_to}" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || skip_cycle stable_hold_unknown
		echo "::warning::A stable rollback hold is active (stable rolled back to ${stable_hold_to}); a deliberate release clears it."
		skip_cycle stable_hold_active "to=${stable_hold_to}"
		;;
	*) skip_cycle stable_hold_unknown ;;
esac

# 1. Another cycle job still running (the schedule fired while a previous
#    tick waits on its smoke gate): skip, do not queue behind it.
self_runs_json="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/workflows/${PROMOTE_CYCLE_WORKFLOW_FILE}/runs?per_page=20")"
# Issue #9473: a queued run older than ZOMBIE_RUN_MAX_QUEUED_HOURS is wedged
# (zero jobs, cannot be cancelled) and does not count as active.
# stderr is kept so an invalid ZOMBIE_RUN_MAX_QUEUED_HOURS warning shows.
zq_cutoff="$(zombie_queued_cutoff_epoch || echo 0)"
[[ "${zq_cutoff}" =~ ^[0-9]+$ ]] || zq_cutoff=0
zq_def="$(zombie_queued_jq_def 2>/dev/null || printf '%s' 'def is_wedged_queued($cutoff): false;')"
zombie_queued_log_ignored promote_cycle_self "${zq_cutoff}" <<< "${self_runs_json}"
other_active="$(printf '%s' "${self_runs_json}" | jq -r --arg me "${GITHUB_RUN_ID}" --argjson zq_cutoff "${zq_cutoff}" "${zq_def}"'[.workflow_runs[]? | select((.id|tostring) != $me) | select(.status == "queued" or .status == "in_progress" or .status == "waiting" or .status == "requested" or .status == "pending") | select(is_wedged_queued($zq_cutoff) | not)] | length')"
[[ "${other_active}" =~ ^[0-9]+$ ]] || other_active=0
if [ "${other_active}" -gt 0 ]; then
	skip_cycle another_run_active "active_runs=${other_active}"
fi

# 2. A cycle already in flight (proving or verifying run open). A tracking
#    issue parked on a human latch label for PROMOTE_CYCLE_HOLD_MAX_HOURS no
#    longer holds (bounded hold, see promote_cycle_hold_guard).
encoded_labels="$(printf '%s' "ai:orchestrator-tracking,${PROMOTE_CYCLE_TRACKING_LABEL}" | sed 's/:/%3A/g; s/,/%2C/g')"
in_flight_listing="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/issues?state=open&labels=${encoded_labels}&per_page=100" | jq -c '[.[] | select(has("pull_request") | not) | {number, labels: [(.labels // [])[] | (.name? // empty)]}]')"
in_flight="$(printf '%s' "${in_flight_listing}" | jq -r '[.[].number] | join(",")')"
if [ -n "${in_flight}" ]; then
	promote_cycle_hold_guard "${in_flight_listing}" "${in_flight}"
fi

# 2b. Issue #11043: a smoke gate an asynchronous cycle started is still running
#     or still waits for its finish run. Never start a second gate. Runs
#     whatever PROMOTE_CYCLE_ASYNC_GATE_ENABLED says, like the poller's finish
#     check and the finish run: a gate started before the switch went off
#     still finishes, and a tick must not freeze or dispatch over it. With no
#     started gate it costs one gate listing and lets the cycle run.
promote_cycle_gate_in_flight_guard

# 3. Code change since the last promotion.
main_tip="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/git/ref/heads/${PROMOTE_CYCLE_DEFAULT_BRANCH}" | jq -r '.object.sha // empty')"
if ! [[ "${main_tip}" =~ ^[0-9a-f]{40}$ ]]; then
	echo "::error::Could not resolve branch ${PROMOTE_CYCLE_DEFAULT_BRANCH}."
	exit 1
fi
set +e
tag_commit="$(resolve_tag_commit "${PROMOTE_CYCLE_STABLE_TAG}")"
tag_lookup_rc=$?
set -e
case "${tag_lookup_rc}" in
	0)
		# Before the code-change guard: right after a promotion it skips.
		tick_operator_steps "${tag_commit}" || true
		require_code_changes "${tag_commit}" "${main_tip}" no_code_changes
		# Issue #11907: before require_stable_branch_ancestor, whose second
		# compare would overwrite the tag compare's globals.
		promote_cycle_stable_lag_line "${tag_commit}" || true
		# cycle_stale reporter: main carries unreleased code from here on.
		release_blocker_main_ahead=true
		release_blocker_oldest_commit_at="${CODE_CHANGES_OLDEST_COMMIT_AT:-}"
		case "${CODE_CHANGES_OUT}" in
			"(compare payload truncated"*) release_blocker_commits_truncated=true ;;
		esac
		require_stable_branch_ancestor "${main_tip}" "${tag_commit}"
		echo "Code changes since ${PROMOTE_CYCLE_STABLE_TAG} (${tag_commit:0:7}):"
		printf '%s\n' "${CODE_CHANGES_OUT}" | sed 's/^/  /'
		;;
	1)
		echo "::warning::Tag ${PROMOTE_CYCLE_STABLE_TAG} does not exist; treating main as never promoted."
		require_stable_branch_ancestor "${main_tip}" ""
		;;
	*)
		skip_cycle guard_unavailable "lookup=tag:${PROMOTE_CYCLE_STABLE_TAG}"
		;;
esac

# 4. Not the same tip the last cycle already covered (Q14: retry only after
#    main moves with code), regardless of that cycle's outcome.
set +e
last_baseline_with_time="$(last_cycle_baseline_sha with_time)"
last_baseline_rc=$?
set -e
if [ "${last_baseline_rc}" -ne 0 ]; then
	skip_cycle guard_unavailable "search=${CYCLE_BASELINE_MARKER}"
fi
release_blocker_baseline_read=true
# "<sha> <created_at>": the SHA keeps today's checks; the time feeds cycle_stale.
last_baseline="${last_baseline_with_time%% *}"
if [ "${last_baseline_with_time}" != "${last_baseline}" ]; then
	release_blocker_baseline_at="${last_baseline_with_time#* }"
fi
if [[ "${last_baseline}" =~ ^[0-9a-f]{40}$ ]] && [ "${last_baseline}" != "${tag_commit:-}" ]; then
	require_code_changes "${last_baseline}" "${main_tip}" no_code_changes_since_last_cycle
fi

# 5. Not a tip whose smoke gate, dispatch, or scheduled cycle job already
#    failed, timed out, or was cancelled PROMOTE_CYCLE_MAX_ATTEMPTS times.
#    Failed scheduled cycle runs are walked
#    newest first; each one whose head has no code change up to the current
#    tip is one spent attempt, and the walk stops at the first run that a code
#    change separates from the tip (older runs predate that change). The
#    newest failed run keeps the pre-budget handling of a diverged head
#    (skip base_not_ancestor) and of a compare failure (skip guard_unavailable).
# A poller retry run (workflow_dispatch with the retry display title, issue
# #10037) is a cycle run too, so a failed retry spends an attempt. So is a
# failed [cycle-finish] run (issue #11043): an asynchronous start concludes
# success, so its gate's failure lands there. The finish run is dispatched on
# main as it is at finish time, so it is keyed on the head of the gate run it
# names (the commit the cycle tested), read from the gate listing (guard 2b's
# cache, or one read when a failed finish run is in the window); a gate not on
# that page falls back to the finish run's own head.
failed_finish_gate_heads="{}"
if printf '%s' "${self_runs_json}" | jq -e --arg finish_prefix "${PROMOTE_CYCLE_FINISH_TITLE_PREFIX}" '[.workflow_runs[]? | select(.event == "workflow_dispatch" and ((.display_title // "") | startswith($finish_prefix)) and .status == "completed" and (.conclusion == "failure" or .conclusion == "cancelled" or .conclusion == "timed_out"))] | length > 0' >/dev/null 2>&1; then
	if [ -z "${PROMOTE_CYCLE_ASYNC_GATE_RUNS_JSON}" ]; then
		PROMOTE_CYCLE_ASYNC_GATE_RUNS_JSON="$(promote_cycle_async_gate_runs_read)" || PROMOTE_CYCLE_ASYNC_GATE_RUNS_JSON=""
	fi
	failed_finish_gate_heads="$(printf '%s' "${PROMOTE_CYCLE_ASYNC_GATE_RUNS_JSON}" | jq -c '[.workflow_runs[]? | select(((.head_sha // "") | tostring | test("^[0-9a-f]{40}$"))) | {key: ((.id // "") | tostring), value: .head_sha}] | from_entries' 2>/dev/null || true)"
	[ -n "${failed_finish_gate_heads}" ] || failed_finish_gate_heads="{}"
fi
failed_cycle_heads="$(printf '%s' "${self_runs_json}" | jq -r --argjson max "${PROMOTE_CYCLE_MAX_ATTEMPTS}" --arg retry_title "${PROMOTE_CYCLE_RETRY_TITLE}" --arg infra_title "${PROMOTE_CYCLE_INFRA_RETRY_TITLE}" --arg finish_prefix "${PROMOTE_CYCLE_FINISH_TITLE_PREFIX}" --argjson gate_heads "${failed_finish_gate_heads}" '[.workflow_runs[]? | select((.event == "schedule" or (.event == "workflow_dispatch" and ((.display_title // "") == $retry_title or (.display_title // "") == $infra_title or ((.display_title // "") | startswith($finish_prefix))))) and .status == "completed" and (.conclusion == "failure" or .conclusion == "cancelled" or .conclusion == "timed_out"))] | sort_by(.created_at) | reverse | .[:$max] | .[] | (if ((.display_title // "") | startswith($finish_prefix)) then ($gate_heads[((.display_title // "") | (try capture("\\[gate:(?<g>[0-9]+)\\]$").g catch ""))] // .head_sha) else .head_sha end) // empty')"
failed_attempts_on_tip=0
last_failed_head=""
while IFS= read -r failed_cycle_head; do
	[[ "${failed_cycle_head}" =~ ^[0-9a-f]{40}$ ]] || continue
	[ -n "${last_failed_head}" ] || last_failed_head="${failed_cycle_head}"
	if [ "${failed_cycle_head}" = "${main_tip}" ]; then
		failed_attempts_on_tip=$((failed_attempts_on_tip + 1))
		continue
	fi
	set +e
	code_changes_between "${failed_cycle_head}" "${main_tip}"
	failed_compare_rc=$?
	set -e
	if [ "${failed_compare_rc}" -eq 3 ]; then
		if [ "${failed_cycle_head}" = "${last_failed_head}" ]; then
			skip_cycle base_not_ancestor "base=${failed_cycle_head} head=${main_tip} status=${CODE_CHANGES_STATUS:-unknown}"
		fi
		break
	fi
	if [ "${failed_compare_rc}" -ne 0 ]; then
		if [ "${failed_cycle_head}" = "${last_failed_head}" ]; then
			skip_cycle guard_unavailable "compare=${failed_cycle_head}...${main_tip}"
		fi
		break
	fi
	[ -z "${CODE_CHANGES_OUT}" ] || break
	failed_attempts_on_tip=$((failed_attempts_on_tip + 1))
done <<< "${failed_cycle_heads}"
# Issue #11980: an infra retry run (PROMOTE_CYCLE_INFRA_RETRY_RUN=true, set by
# the workflow only for cycle_retry_reason=infra) retries the tested tip on
# purpose; its own failures, and the [cycle-finish] failures of earlier infra
# retries, would otherwise spend this budget before PROMOTE_CYCLE_INFRA_RETRY_MAX
# is reached (the poller caps infra retries per head at any age).
if [ "${failed_attempts_on_tip}" -ge "${PROMOTE_CYCLE_MAX_ATTEMPTS}" ] && [ "${PROMOTE_CYCLE_INFRA_RETRY_RUN:-false}" = "true" ]; then
	echo "Infra retry on ${main_tip}: ${failed_attempts_on_tip} failed attempt(s) since the last code change reach the budget ${PROMOTE_CYCLE_MAX_ATTEMPTS}; PROMOTE_CYCLE_INFRA_RETRY_MAX caps infra retries instead."
elif [ "${failed_attempts_on_tip}" -ge "${PROMOTE_CYCLE_MAX_ATTEMPTS}" ]; then
	skip_cycle no_code_changes_since_failed_run "base=${last_failed_head} head=${main_tip} attempts=${failed_attempts_on_tip} max=${PROMOTE_CYCLE_MAX_ATTEMPTS}"
fi
if [ "${failed_attempts_on_tip}" -gt 0 ]; then
	echo "Retrying the cycle on ${main_tip}: ${failed_attempts_on_tip} failed attempt(s) since the last code change, budget ${PROMOTE_CYCLE_MAX_ATTEMPTS}."
fi

# 6. Enough analysis docs for a proving AND a verifying run.
#    PROMOTE_CYCLE_MIN_DOCS is forwarded so the dispatcher's bounded scan
#    (plan P6 step 3) prints at least that many docs when they exist. A line
#    ending in ` capped_behind_markers=true` means the scan stopped behind
#    dispatch markers before it examined every doc.
candidates_line="$(PROMOTE_CYCLE_MIN_DOCS="${PROMOTE_CYCLE_MIN_DOCS}" APPLY_ANALYSIS_LIST_ONLY=true GITHUB_OUTPUT="" bash "${APPLY_ANALYSIS_DISPATCHER}" | sed -n '/^APPLY_ANALYSIS_CANDIDATES /p' | tail -n 1)"
candidate_count=0
if [[ "${candidates_line}" =~ ^APPLY_ANALYSIS_CANDIDATES\ count=([0-9]+) ]]; then
	candidate_count="${BASH_REMATCH[1]}"
fi
candidates_capped=false
if [[ "${candidates_line}" == *" capped_behind_markers=true" ]]; then
	candidates_capped=true
fi
if [ "${candidate_count}" -lt "${PROMOTE_CYCLE_MIN_DOCS}" ]; then
	if [ "${candidates_capped}" = "true" ]; then
		echo "::warning::PROMOTE_CYCLE_SKIPPED reason=scan_capped_behind_markers available=${candidate_count} required=${PROMOTE_CYCLE_MIN_DOCS}"
		skip_cycle scan_capped_behind_markers "available=${candidate_count} required=${PROMOTE_CYCLE_MIN_DOCS}"
	fi
	skip_cycle insufficient_docs "available=${candidate_count} required=${PROMOTE_CYCLE_MIN_DOCS}"
fi

# 6b. Pinned-mode pre-flight (phase 3). Any missing prerequisite runs the
#     cycle unpinned, exactly as before.
if pin_preflight; then
	pin_mode=true
else
	echo "PROMOTE_CYCLE_PIN outcome=skipped reason=${PIN_PREFLIGHT_REASON}"
fi

# 7. Smoke gate on main.
#
# The gate workflow's e2e-smoke-test job runs under a per-repository
# concurrency group with cancel-in-progress, so dispatching our gate while a
# stable release gate is running would cancel that release. Wait for the
# gate workflow to be idle on every branch first, and skip the tick if it
# never frees within the separate idle-wait budget.
idle_wait_deadline=$(( $(date +%s) + PROMOTE_CYCLE_GATE_IDLE_WAIT_SECS ))
while :; do
	# Only the contractual GH_READ_FALLBACK line (issue #9888) survives the
	# stderr filter; other gh/gh_retry noise stays dropped, as before.
	gate_runs_json="$(promote_cycle_gate_runs_read "repos/${GITHUB_REPOSITORY}/actions/workflows/${PROMOTE_CYCLE_GATE_WORKFLOW_FILE}/runs?per_page=30" 2> >(grep -a '^GH_READ_FALLBACK ' >&2 || true) || echo "")"
	zombie_queued_log_ignored promote_cycle_gate_idle "${zq_cutoff}" <<< "${gate_runs_json}"
	active_gate_runs="$(printf '%s' "${gate_runs_json}" \
		| jq -r --argjson zq_cutoff "${zq_cutoff}" "${zq_def}"'[.workflow_runs[]? | select(.status == "queued" or .status == "in_progress" or .status == "waiting" or .status == "requested" or .status == "pending") | select(is_wedged_queued($zq_cutoff) | not)] | length' 2>/dev/null || echo "")"
	[[ "${active_gate_runs}" =~ ^[0-9]+$ ]] || skip_cycle guard_unavailable "lookup=workflow-runs:${PROMOTE_CYCLE_GATE_WORKFLOW_FILE}"
	if [ "${active_gate_runs}" -eq 0 ]; then
		break
	fi
	if [ "$(date +%s)" -ge "${idle_wait_deadline}" ]; then
		skip_cycle gate_busy "active_runs=${active_gate_runs} waited=${PROMOTE_CYCLE_GATE_IDLE_WAIT_SECS}s"
	fi
	echo "Waiting: ${active_gate_runs} ${PROMOTE_CYCLE_GATE_WORKFLOW_FILE} run(s) active (a stable release gate must not be cancelled by ours)."
	sleep "${PROMOTE_CYCLE_GATE_POLL_SECS}"
done
# Runner-wait check (issue #10037, G1). Before the freeze, so a
# runner_wait_long skip never touches the promote-cycle-frozen tag. The skip
# spends no attempt (the run ends success) and the workflow's marker step lets
# the orchestrator poller retry the cycle later the same day. Bound (AD-2):
# once the newest gate-only gate run (from the idle listing above, no extra
# call) is AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS old, or there is none, the
# cycle runs whatever the wait. Fail open on a failed read.
if [ "${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES}" -eq 0 ]; then
	echo "PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=disabled"
else
	# Issues #10987 / #11120: since #10924 a cycle cancels its own gate when
	# the gate wait runs out on a runner wait (smoke_gate_cancelled
	# cause=runner_wait). That cancelled gate must not restart the window, or
	# the next daily tick skips again with runner_wait_long. Walk the gate-only
	# runs of the idle listing (no extra call) newest first and use the first
	# one that counts:
	#   - a run that is not cancelled counts (running, queued, any other
	#     conclusion), as before;
	#   - a cancelled run already at least the window old counts: every older
	#     run is older still, so no read can change the result;
	#   - once PROMOTE_CYCLE_RW_BOUND_MAX_CANCEL_READS cancelled runs were
	#     read, the next one counts;
	#   - otherwise the cancelled run is read. First the cycle run named by
	#     the gate's [cycle:<id>] title: its PROMOTE_CYCLE_GATE_CANCEL_MARKER_STEP
	#     ended success exactly when that cycle skipped with
	#     smoke_gate_cancelled cause=runner_wait (as promote_cycle_retry_check
	#     reads it), whatever the gate's jobs showed when it was cancelled
	#     (queued, in a watched-run wait, or RUNNER_WAIT_ONLY:), so it skips
	#     the run. Then the cycle's own self-cancel evidence
	#     (gate_wait_expired_real_failures: no real failure and runner-wait
	#     evidence, e.g. a job failed only by RUNNER_WAIT_ONLY: steps) skips
	#     it; an unreadable jobs list counts it without a second read of the
	#     same endpoint. Then gate_cancel_cause: runner_wait skips it,
	#     job_timeout (issue #11869), other or unknown counts it.
	# No run left means no gate (bound reached). Fail closed toward counting:
	# a failed read never skips a run, as before.
	# API calls: none unless the newest gate run is cancelled and younger
	# than the window; then per cancelled run (at most 3) 1 cycle-run jobs
	# read (single attempt), plus, when that does not decide, 1 gate jobs read
	# (at most 2 attempts), plus, when that does not decide, gate_cancel_cause
	# (1 jobs read + at most 6 job-log reads + at most 6 check-run
	# annotation reads, issue #11869). Audited: the idle listing and
	# the cycle-runs listing (self_runs_json) carry no job, step or log data;
	# both gate helpers are reused unchanged.
	PROMOTE_CYCLE_RW_BOUND_MAX_CANCEL_READS=3
	rw_gate_candidates="$(printf '%s' "${gate_runs_json}" | jq -r '[.workflow_runs[]? | select((.display_title // "") | startswith("Test & Mark Stable Release [cycle:"))] | sort_by(.created_at) | reverse | .[] | "\(.id)\t\((.created_at // "") | (try (sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601) catch 0))\t\((.conclusion // "") | tostring | if test("^[a-z_]+$") then . else "none" end)\t\((.display_title // "") | tostring | (try capture("\\[cycle:(?<c>[1-9][0-9]{0,19})\\]").c catch "none") // "none")"' 2>/dev/null || true)"
	rw_last_run_id=""
	rw_last_created_epoch=""
	rw_cancel_reads=0
	rw_skipped_self_cancels=0
	rw_now_epoch="$(date -u +%s)"
	# Every field is non-empty ("none" placeholders): IFS tab is whitespace,
	# so an empty field would shift the ones after it.
	while IFS=$'\t' read -r rw_cand_id rw_cand_epoch rw_cand_conclusion rw_cand_cycle_id; do
		# An unparseable id ends the walk with no gate (bound reached), as before.
		[[ "${rw_cand_id:-}" =~ ^[1-9][0-9]*$ ]] || break
		rw_cand_age_hours="unknown"
		if [[ "${rw_cand_epoch:-}" =~ ^[1-9][0-9]*$ ]] && [ "${rw_now_epoch}" -ge "${rw_cand_epoch}" ]; then
			rw_cand_age_hours=$(( (rw_now_epoch - rw_cand_epoch) / 3600 ))
		fi
		if [ "${rw_cand_conclusion:-}" != "cancelled" ] || [ "${rw_cand_age_hours}" = "unknown" ] \
			|| [ "${rw_cand_age_hours}" -ge "${AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS}" ] \
			|| [ "${rw_cancel_reads}" -ge "${PROMOTE_CYCLE_RW_BOUND_MAX_CANCEL_READS}" ]; then
			rw_last_run_id="${rw_cand_id}"
			rw_last_created_epoch="${rw_cand_epoch:-}"
			break
		fi
		rw_cancel_reads=$((rw_cancel_reads + 1))
		# Ownership check: the gate's cycle run recorded the runner-wait cancel
		# marker. A failed or unparseable read decides nothing (fail closed).
		if [[ "${rw_cand_cycle_id:-}" =~ ^[1-9][0-9]{0,19}$ ]] \
			&& rw_cycle_jobs_json="$(timeout 20 gh api "repos/${GITHUB_REPOSITORY}/actions/runs/${rw_cand_cycle_id}/jobs?per_page=100" 2>/dev/null)"; then
			rw_cycle_marker="$(printf '%s' "${rw_cycle_jobs_json}" | jq -r --arg step "${PROMOTE_CYCLE_GATE_CANCEL_MARKER_STEP}" '[.jobs[]? | .steps[]? | select((.name // "") == $step and (.conclusion // "") == "success")] | length' 2>/dev/null || echo 0)"
			if [[ "${rw_cycle_marker}" =~ ^[0-9]+$ ]] && [ "${rw_cycle_marker}" -gt 0 ]; then
				rw_skipped_self_cancels=$((rw_skipped_self_cancels + 1))
				continue
			fi
		fi
		# Pre-check: the cycle's own runner-wait cancel (PROMOTE_CYCLE_GATE_WAIT_EXPIRED).
		if rw_selfcancel_evidence="$(gate_wait_expired_real_failures "${rw_cand_id}")"; then
			rw_selfcancel_real=""
			rw_selfcancel_rw_count=""
			read -r rw_selfcancel_real rw_selfcancel_rw_count _ <<< "${rw_selfcancel_evidence}" || true
			if [ "${rw_selfcancel_real:-}" = "0" ] && [[ "${rw_selfcancel_rw_count:-}" =~ ^[0-9]+$ ]] && [ "${rw_selfcancel_rw_count}" -gt 0 ]; then
				rw_skipped_self_cancels=$((rw_skipped_self_cancels + 1))
				continue
			fi
		else
			# Jobs unreadable: count the run (cause unknown) without reading the
			# same jobs endpoint again in gate_cancel_cause.
			rw_last_run_id="${rw_cand_id}"
			rw_last_created_epoch="${rw_cand_epoch:-}"
			break
		fi
		rw_cand_cause="$(gate_cancel_cause "${rw_cand_id}" || echo unknown)"
		case "${rw_cand_cause}" in
			runner_wait|job_timeout|other|unknown) ;;
			*) rw_cand_cause="unknown" ;;
		esac
		if [ "${rw_cand_cause}" = "runner_wait" ]; then
			rw_skipped_self_cancels=$((rw_skipped_self_cancels + 1))
			continue
		fi
		rw_last_run_id="${rw_cand_id}"
		rw_last_created_epoch="${rw_cand_epoch:-}"
		break
	done <<< "${rw_gate_candidates}"
	[[ "${rw_last_run_id:-}" =~ ^[1-9][0-9]*$ ]] || rw_last_run_id=""
	rw_last_age_hours="unknown"
	if [ -n "${rw_last_run_id}" ] && [[ "${rw_last_created_epoch:-}" =~ ^[1-9][0-9]*$ ]]; then
		rw_now_epoch="$(date -u +%s)"
		if [ "${rw_now_epoch}" -ge "${rw_last_created_epoch}" ]; then
			rw_last_age_hours=$(( (rw_now_epoch - rw_last_created_epoch) / 3600 ))
		fi
	fi
	if [ -z "${rw_last_run_id}" ] || [ "${rw_last_age_hours}" = "unknown" ] \
		|| [ "${rw_last_age_hours}" -ge "${AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS}" ]; then
		echo "PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=bound_reached last_run=${rw_last_run_id:-none} last_age_hours=${rw_last_age_hours} window_hours=${AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS} skipped_self_cancels=${rw_skipped_self_cancels}"
	else
		rw_result="$(release_gate_oldest_queued_wait "${GITHUB_REPOSITORY}" "${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES}" "${zq_cutoff}" 2>/dev/null || true)"
		rw_outcome="$(printf '%s' "${rw_result}" | sed -n 's/^outcome=\([a-z_]*\) .*/\1/p' | head -n 1)"
		rw_oldest_min="$(printf '%s' "${rw_result}" | sed -n 's/.* oldest_queued_min=\([0-9]*\) .*/\1/p' | head -n 1)"
		# Issue #10181: `runs_unread=<n>` may follow `calls=`, so neither
		# pattern is anchored at the end of the line.
		rw_calls="$(printf '%s' "${rw_result}" | sed -n 's/.* calls=\([0-9]*\).*/\1/p' | head -n 1)"
		rw_runs_unread="$(printf '%s' "${rw_result}" | sed -n 's/.* runs_unread=\([0-9]*\).*/\1/p' | head -n 1)"
		[[ "${rw_runs_unread}" =~ ^[0-9]+$ ]] || rw_runs_unread=""
		if [ "${rw_outcome}" = "long" ] && [[ "${rw_oldest_min}" =~ ^[0-9]+$ ]] && [ "${rw_oldest_min}" -ge "${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES}" ]; then
			skip_cycle runner_wait_long "oldest_queued_min=${rw_oldest_min} max=${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES} last_run=${rw_last_run_id} last_age_hours=${rw_last_age_hours} window_hours=${AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS} skipped_self_cancels=${rw_skipped_self_cancels}"
		elif [ "${rw_outcome}" = "short" ] || [ "${rw_outcome}" = "long" ]; then
			echo "PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=clear max=${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES} calls=${rw_calls:-0}${rw_runs_unread:+ runs_unread=${rw_runs_unread}} skipped_self_cancels=${rw_skipped_self_cancels}"
		else
			echo "::warning::PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=read_failed calls=${rw_calls:-0} skipped_self_cancels=${rw_skipped_self_cancels} — running the cycle without the runner-wait check."
		fi
	fi
fi
# Freeze after the idle wait, right before the gate, so a gate_busy skip never
# touches the tag and the freeze window stays short.
gate_ref="${PROMOTE_CYCLE_DEFAULT_BRANCH}"
cycle_baseline_sha="${main_tip}"
if [ "${pin_mode}" = "true" ]; then
	if pin_freeze "${main_tip}"; then
		gate_ref="${PROMOTE_CYCLE_PIN_BRANCH}"
		cycle_baseline_sha="${pin_candidate_sha}"
		echo "PROMOTE_CYCLE_PIN outcome=frozen candidate=${pin_candidate_sha}"
	else
		pin_release_freeze || true
		trap - EXIT
		pin_mode=false
		echo "PROMOTE_CYCLE_PIN outcome=skipped reason=freeze_failed detail=${PIN_FREEZE_DETAIL:-unknown}"
	fi
fi
# Pinned: the stable branch can move between step 3 and the freeze, and an
# adopted candidate can differ from main_tip, so check it again. A skip here
# releases the freeze tag through the EXIT trap.
if [ "${pin_mode}" = "true" ]; then
	require_stable_branch_ancestor "${pin_candidate_sha}" ""
fi
before_gate_ids="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/workflows/${PROMOTE_CYCLE_GATE_WORKFLOW_FILE}/runs?event=workflow_dispatch&per_page=50" | jq -c '[.workflow_runs[]?.id]')"
# Issue #11043: write the finish run's state before the dispatch, so a failed
# write still falls back to today's in-job wait before any gate exists.
promote_cycle_async_start=false
if is_truthy "${PROMOTE_CYCLE_ASYNC_GATE_ENABLED}"; then
	if promote_cycle_write_state; then
		promote_cycle_async_start=true
	else
		echo "::warning::Could not write ${PROMOTE_CYCLE_STATE_FILE_NAME} for the finish run; waiting for the smoke gate in this job instead."
	fi
fi
echo "Dispatching ${PROMOTE_CYCLE_GATE_WORKFLOW_FILE} on ${gate_ref} with gate_only=true (smoke gate for ${cycle_baseline_sha})."
gh_retry gh workflow run "${PROMOTE_CYCLE_GATE_WORKFLOW_FILE}" \
	--repo "${GITHUB_REPOSITORY}" \
	--ref "${gate_ref}" \
	-f gate_only=true \
	-f "gate_cycle_id=${GITHUB_RUN_ID}"
smoke_sha="${cycle_baseline_sha}"
if [ "${promote_cycle_async_start}" = "true" ]; then
	# The finish run carries the cycle from here; keep the freeze tag.
	echo "PROMOTE_CYCLE_GATE_STARTED cycle_run=${GITHUB_RUN_ID} gate_ref=${gate_ref} baseline=${cycle_baseline_sha} pinned=${pin_mode}"
	# Issue #11758: log-only pending-fixes heuristic; never fails the cycle.
	promote_cycle_pending_fixes_line "${REPO_ROOT}/changelog.d" || true
	trap - EXIT
	PIN_TAG_CREATED=false
	emit_output outcome gate_started
	emit_output baseline_sha "${cycle_baseline_sha}"
	emit_output pinned "${pin_mode}"
	emit_output candidate_sha "${pin_candidate_sha}"
	exit 0
fi

gate_dispatched_at="$(date +%s)"
deadline=$(( gate_dispatched_at + PROMOTE_CYCLE_GATE_WAIT_SECS ))
# Issue #10924: never past script start + the horizon (the job time limit).
gate_wait_horizon=$(( PROMOTE_CYCLE_SCRIPT_STARTED_AT + PROMOTE_CYCLE_GATE_WAIT_HORIZON_SECS ))
if [ "${gate_wait_horizon}" -lt "${deadline}" ]; then
	echo "Gate wait clamped to the ${PROMOTE_CYCLE_GATE_WAIT_HORIZON_SECS}s horizon from script start ($(( gate_wait_horizon - gate_dispatched_at ))s left of ${PROMOTE_CYCLE_GATE_WAIT_SECS}s)."
	deadline="${gate_wait_horizon}"
fi
gate_run_id=""
gate_conclusion=""
gate_head_sha=""
while [ "$(date +%s)" -lt "${deadline}" ]; do
	sleep "${PROMOTE_CYCLE_GATE_POLL_SECS}"
	runs_json="$(promote_cycle_gate_runs_read "repos/${GITHUB_REPOSITORY}/actions/workflows/${PROMOTE_CYCLE_GATE_WORKFLOW_FILE}/runs?event=workflow_dispatch&per_page=50")" || continue
	if [ -z "${gate_run_id}" ]; then
		gate_run_id="$(printf '%s' "${runs_json}" | jq -r --argjson before "${before_gate_ids}" --arg branch "${gate_ref}" --arg title "Test & Mark Stable Release [cycle:${GITHUB_RUN_ID}]" '[.workflow_runs[]? | select((.id as $id | ($before | index($id) | not)) and (.head_branch // "") == $branch and (.display_title // "") == $title)] | sort_by(.created_at) | first | .id // empty')"
		[ -n "${gate_run_id}" ] || continue
		echo "Smoke gate run: ${gate_run_id}"
	fi
	run_state="$(printf '%s' "${runs_json}" | jq -r --argjson id "${gate_run_id}" '[.workflow_runs[]? | select(.id == $id)] | first | ((.status // "") + " " + (.conclusion // "") + " " + (.head_sha // ""))')"
	run_status="$(printf '%s' "${run_state}" | cut -d' ' -f1)"
	run_conclusion="$(printf '%s' "${run_state}" | cut -d' ' -f2)"
	gate_head_sha="$(printf '%s' "${run_state}" | cut -d' ' -f3)"
	if [ "${run_status}" = "completed" ]; then
		gate_conclusion="${run_conclusion}"
		break
	fi
done
if [ -z "${gate_run_id}" ]; then
	fail_cycle smoke_gate_timeout "no run appeared within ${PROMOTE_CYCLE_GATE_WAIT_SECS}s"
fi
emit_output smoke_run_id "${gate_run_id}"
if [ -z "${gate_conclusion}" ]; then
	# Issue #10924: the gate's waits no longer count runner wait, so a gate
	# still running here may be held up by the runner queue. The issue's
	# options (a wait of ~30000 s, or a wait that skips the gate's queued time)
	# both outlast this job's own 360-minute limit, GitHub's maximum, so the
	# job would be killed mid-wait with no result. Instead, at expiry: with no
	# real failure in the gate's jobs and positive runner-wait evidence (a job
	# queued without a runner, a job failed only by RUNNER_WAIT_ONLY: steps, or
	# a job still in a watched-run wait step while the repository has queued
	# runs), cancel the gate and skip as smoke_gate_cancelled
	# cause=runner_wait (the #10266 same-day retry). A real failure, no
	# runner-wait evidence (a slow gate), an unreadable jobs list or a failed
	# cancel keeps the old smoke_gate_timeout failure (fail closed). A cancel
	# that fails because the gate just completed reads the run once and uses
	# its conclusion.
	gate_waited_secs=$(( $(date +%s) - gate_dispatched_at ))
	gate_expired_detail=""
	gate_expired_rw_evidence=""
	gate_expired_watch_waits=""
	gate_expired_repo_queued=""
	if ! gate_expired_real="$(gate_wait_expired_real_failures "${gate_run_id}")"; then
		gate_expired_detail="jobs_unreadable"
	else
		read -r gate_expired_real gate_expired_rw_evidence gate_expired_watch_waits <<< "${gate_expired_real}"
	fi
	# Issue #10924 review: a gate stretched by its watched runs' runner wait
	# shows its own job in_progress in a "Wait for" step; with runs queued in
	# the repository since the gate dispatch, that is runner-wait evidence too
	# (the incident shape of promote run 47965141027).
	if [ -z "${gate_expired_detail}" ] && [ "${gate_expired_real}" = "0" ] && [ "${gate_expired_rw_evidence:-0}" = "0" ] \
		&& gate_expired_repo_queued="$(gate_wait_expired_repo_queued "${gate_expired_watch_waits:-0}" "${gate_dispatched_at}")"; then
		echo "Gate run ${gate_run_id} has ${gate_expired_watch_waits} job(s) in a watched-run wait step and the repository has ${gate_expired_repo_queued} queued run(s): runner-wait evidence."
		gate_expired_rw_evidence="${gate_expired_watch_waits}"
	fi
	if [ -n "${gate_expired_detail}" ]; then
		:
	elif [ "${gate_expired_real}" != "0" ]; then
		gate_expired_detail="real_failure_present"
	elif [ "${gate_expired_rw_evidence:-0}" = "0" ]; then
		gate_expired_detail="no_runner_wait_evidence"
	else
		gate_cancel_landed="false"
		# Cancel is idempotent, so one retry is safe.
		for gate_cancel_attempt in 1 2; do
			if timeout 20 gh api -X POST "repos/${GITHUB_REPOSITORY}/actions/runs/${gate_run_id}/cancel" >/dev/null 2>&1; then
				gate_cancel_landed="true"
				break
			fi
			[ "${gate_cancel_attempt}" = "2" ] || sleep 5
		done
		if [ "${gate_cancel_landed}" = "true" ]; then
			echo "PROMOTE_CYCLE_GATE_WAIT_EXPIRED run=${gate_run_id} outcome=cancel_requested waited_secs=${gate_waited_secs}"
			emit_output gate_cancel_cause runner_wait
			skip_cycle smoke_gate_cancelled "run=${gate_run_id} cause=runner_wait"
		fi
		gate_expired_detail="cancel_failed"
		# The cancel is refused for a run that completed meanwhile (HTTP 409):
		# one run read, only on this path.
		gate_reread_state="$(timeout 20 gh api "repos/${GITHUB_REPOSITORY}/actions/runs/${gate_run_id}" 2>/dev/null \
			| jq -r --argjson id "${gate_run_id}" 'if type == "object" and .id == $id and .status == "completed" and ((.conclusion // "") | test("^[a-z_]+$")) and ((.head_sha // "") | test("^[0-9a-f]{40}$")) then .conclusion + " " + .head_sha else empty end' 2>/dev/null || true)"
		if [ -n "${gate_reread_state}" ]; then
			gate_conclusion="$(printf '%s' "${gate_reread_state}" | cut -d' ' -f1)"
			gate_head_sha="$(printf '%s' "${gate_reread_state}" | cut -d' ' -f2)"
			echo "PROMOTE_CYCLE_GATE_WAIT_EXPIRED run=${gate_run_id} outcome=completed_meanwhile waited_secs=${gate_waited_secs} conclusion=${gate_conclusion}"
			gate_expired_detail=""
		fi
	fi
	if [ -n "${gate_expired_detail}" ]; then
		echo "PROMOTE_CYCLE_GATE_WAIT_EXPIRED run=${gate_run_id} outcome=${gate_expired_detail} waited_secs=${gate_waited_secs}"
		fail_cycle smoke_gate_timeout "run=${gate_run_id} still running after ${gate_waited_secs}s detail=${gate_expired_detail}"
	fi
fi
promote_cycle_gate_outcome_tail
