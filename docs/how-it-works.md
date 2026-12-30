# How it works

The optional structured issue form and the default free-form issue path both enter the same clarify-first pipeline, so the state machine below describes the shared issue → PR flow.

## Pipeline overview

The primary issue → PR pipeline spans twelve core phases: clarify (`clarify.yml`, `internal-clarify.yml`), clarify-respond (`orchestrate_clarify_respond.yml`, `internal-orchestrate-clarify-respond.yml`), plan (`plan.yml`, `internal-plan.yml`), implement (`implement.yml`, `internal-implement.yml`), implement-diagnose (`scripts/implement_diagnose_post_codex_failure.sh`), implement-repair (`prompts/mode-implement-repair.txt`, `prompts/mode-implement-repair-syntax.txt`), review autofix (`review_autofix.yml`, `internal-review.yml`), conflict resolver (`scripts/review_conflict_resolve.sh` inside review autofix), orchestrate (`orchestrate.yml`, `internal-orchestrate.yml`, `orchestrate_poll.yml`, `internal-orchestrate-poll.yml`), judge (`prompts/mode-judge*.txt` plus `scripts/review_rb_judge.sh` in review-blocked recovery), validate (`validate.yml`, `internal-validate.yml`), and workflow log analysis (`workflow-log-analysis.yml`); the separate `check_failure_triage.yml` and workflow-failure-heal paths (`workflow_failure_heal.yml`, `workflow-failure-heal-intake.yml`) are adjacent automation, but not part of the main issue-state machine below. Heal listens for the human-needed escalation labels (`ai:needs-human` and the terminal latches) and for failed release runs, and re-enters the machine by opening an `ai:workflow-heal` issue.

## Label state machine

The diagram focuses on the main issue-phase labels from `.github/ai/label_contract.v1.json`. `ai:review-skipped` is shown because it is a PR-side label that changes the linked issue's next transition.

```mermaid
flowchart LR
  clarification["ai:clarification"] --> planning["ai:planning"]
  planning --> awaiting["ai:awaiting-approval"]
  awaiting --> implementing["ai:implementing"]
  implementing --> done["ai:done"]
  done --> ready["ai:ready-to-merge"]
  ready --> merged["ai:merged"]

  security_entry["judge complete"] --> security_pass["ai:security-pass"]
  security_pass -->|clean current-head audit| validating["ai:validating"]
  security_pass -->|passed SHA advanced only by clean sync merges, rebound| validating
  security_pass -->|findings| security_pass_fixing["ai:security-pass-fixing"]
  security_pass_fixing -->|fix issue merged, re-audit| security_pass
  security_pass -->|budget exhausted, judge accepts all| validating
  security_pass -->|budget exhausted, judge keep_fixing| security_pass_fixing
  security_pass -->|budget exhausted, judge fail or unavailable| security_pass_failed["ai:security-pass-failed"]
  security_pass_failed -->|/re-security-pass or /security-pass-waive| security_pass

  validating --> validated["ai:validated"]
  validating --> validation_failed["ai:validation-failed"]
  validation_failed -->|judge retry| done
  validation_failed -->|judge close| closed["ai:closed"]

  clarification --> blocked["ai:blocked"]
  implementing --> implementation_failed["ai:implementation-failed"]

  done --> review_blocked["ai:review-blocked"]
  review_blocked -->|judge merge/fix| ready
  review_blocked -->|judge close/reissue| closed

  done --> review_skipped["ai:review-skipped (PR label)"]
  review_skipped --> ready
```

ASCII fallback:

```text
Happy path
  ai:clarification -> ai:planning -> ai:awaiting-approval -> ai:implementing
  -> ai:done -> ai:ready-to-merge -> ai:merged

Security-pass gate (default on, before validation or finalization)
  judge complete -> ai:security-pass -> clean -> ai:validating
  ai:security-pass (passed, head advanced only by clean sync merges) -> rebound
    to the new head without a model run -> ai:validating
  judge complete -> ai:security-pass -> findings -> ai:security-pass-fixing
    -> fix issue merged -> ai:security-pass (delta re-audit: files changed since
       the last audited commit + files of prior findings + the previous fix
       cycle's own code, whose hunks the auditor is told to treat as fresh
       attack surface; prior findings are re-verified by id)
  ai:security-pass -> MAX_SECURITY_PASS_CYCLES exhausted -> exhaustion judge
    -> accept all -> ai:validating | keep_fixing -> ai:security-pass-fixing
    -> fail or judge unavailable -> ai:security-pass-failed
    -> /re-security-pass or /security-pass-waive -> ai:security-pass

Validation branch
  ... -> ai:validating -> ai:validated
  ... -> ai:validating -> ai:validation-failed -> judge -> ai:done
  ... -> ai:validating -> ai:validation-failed -> judge -> ai:closed

Review and error branches
  ai:clarification -> ai:blocked
  ai:implementing -> ai:implementation-failed
  ai:done -> ai:review-blocked -> judge -> ai:ready-to-merge
  ai:done -> ai:review-blocked -> judge -> ai:closed
  ai:done -> ai:review-skipped (PR label) -> ai:ready-to-merge
```

Other live contract labels support recovery, diagnostics, or side channels rather than the main happy path above, including `ai:validation-fixing`, `ai:validation-recovery`, `ai:needs-human`, `ai:resolver-escalated`, `ai:harness-broken`, and per-phase failure labels such as `ai:clarify-failed`, `ai:plan-failed`, `ai:review-autofix-failed`, and `ai:validate-failed`.

The orchestrator's integration supersede gate (Refs #11872 plan D2, switch `INTEGRATION_JUDGE_SUPERSEDE_ENABLED`, default `false`) adds two tracking-issue labels: `ai:supersede-pending` means an integration-judge `supersede_with_base` verdict is waiting for approval, and `ai:supersede-approved` is a label approval of that verdict, bound to the current final-PR head; the poller removes both once the verdict is approved or voided.

## Command vocabulary

| Command / surface | Where it appears | Consumed by | Transition or effect | Idempotency / dedupe key |
| --- | --- | --- | --- | --- |
| `/reclarify` | Issue comment (first line, or any later line of a comment without an `<!-- ai:` marker or the plan-comment trailer) | `.github/workflows/clarify.yml` | Re-enters `ai:clarification`; on comment-triggered reruns it removes stale `ai:planning`, `ai:awaiting-approval`, `ai:implementing`, and `ai:done` labels first. | Workflow concurrency group `ai-clarify-<issue-number>`; a newer `/reclarify` cancels the older clarify run. |
| `/answer` | Issue comment | `.github/workflows/plan.yml` | Moves `ai:clarification` or `ai:blocked` into `ai:planning`; on success the plan flow advances to `ai:awaiting-approval` and may auto-post `/approved`. | `processed_command_<issue>_<comment>_answer` via `make_processed_command_entry_id(issue_number, comment_id, command)`. |
| `/approved` | Issue comment | `.github/workflows/implement.yml` | Moves `ai:awaiting-approval` into `ai:implementing`; a successful implementation PR then advances the issue to `ai:done`. | `processed_command_<issue>_<comment>_approved`. |
| `/re-security-pass` | Tracking-issue comment | `scripts/orchestrate_poll_process.sh` (scheduled poller) | Resets a project in terminal `ai:security-pass-failed` back to `ai:security-pass` with `security_pass_cycle = 0` and re-runs the mandatory current-head audit on the same poll tick. | Only the newest `/re-security-pass` comment after the last state comment or `<!-- re-security-pass-dedup:<comment-id> -->` marker is honoured; the marker is posted on reset. |
| `/security-pass-waive <finding_id> [<finding_id> ...]` | Tracking-issue comment by a human OWNER/MEMBER/COLLABORATOR | `scripts/orchestrate_poll_process.sh` (scheduled poller) | Records the ids in `security_pass_waived_findings` (with file, line, and category when they are among the reported findings) and files one non-blocking `ai:security` follow-up per known finding. In terminal `ai:security-pass-failed` it then resets to `ai:security-pass` like `/re-security-pass` and re-audits on the same tick; in `ai:security-pass-fixing` it only persists. | Only the newest `/security-pass-waive` comment after the last state comment or `<!-- security-pass-waive-dedup:<comment-id> -->` marker is honoured; the marker is posted on acceptance and on rejection (bot or other author association, malformed id). |
| `/clarify-now` | Issue comment | No checked-in consumer on this ref | Reserved / unwired on the current branch; no live state transition was found in the checked-in workflows or scripts. | n/a |
| `[judge-fix]` | Commit subject on the PR branch | `scripts/review_rb_judge.sh` and `.github/workflows/review_autofix.yml` | Applies review-blocked fixes chosen by the judge so the issue can re-enter the review path and eventually reach `ai:ready-to-merge`. | Retry tracking counts `[judge-fix]` commits in branch history (`judge_fix_count`); there is no comment-level processed-command key. |
| `[ai-autofix]` | Commit subject on the PR branch | `.github/workflows/review_autofix.yml` | Continues the autofix loop while the PR stays under review. | Self-trigger suppression keys off PR head SHA plus GitHub-attributed bot identity; iteration tracking counts consecutive first-parent `[ai-autofix]` commits. |
| `[ai-merge-resolve]` | Commit subject on the PR branch | `scripts/review_conflict_resolve.sh` and `.github/workflows/review_autofix.yml` | Records conflict-resolution output, then re-runs reviewer coverage on the resolved PR head. | `AUTOFIX_RESOLVER_RETRY_STATE_V1` persisted in the PR body, keyed by PR head SHA plus the normalized failure signature. |
| `[force-review]` | PR title | `.github/workflows/review_autofix.yml` | Bypasses the deterministic review-skip gate so the full review/autofix path runs instead of labeling the PR `ai:review-skipped`. | Presence of the literal `[force-review]` title token at gate time. |
| `force-review` | PR label | `.github/workflows/review_autofix.yml` | Same deterministic-skip bypass as the title token. | Presence of the `force-review` label at gate time. |
| `/approve-supersede <head-sha>` | Tracking-issue comment whose whole trimmed body is the command, by an OWNER/MEMBER/COLLABORATOR non-bot author | `scripts/orchestrate_poll_process.sh` (`_integration_supersede_check_approval`) | Approves the pending integration-judge `supersede_with_base` verdict for the final-PR head it names: records `superseded_issue_fingerprints`, posts the resolver guidance and dispatches the resolver. Acts only with `INTEGRATION_JUDGE_SUPERSEDE_ENABLED=true`. | The approval binds to the final-PR head; a moved head voids the verdict and asks for re-approval, and existing `superseded_issue_fingerprints` entries are kept. |

There is no checked-in unbracketed `force-review` PR-title consumer on this ref; the live title token is `[force-review]`.

## Stall recovery ladder

The per-phase stall schedule lives in the `STALL_THRESHOLD_*` rows of [README.md](../README.md#required-variables). The declarative recovery ladder itself lives in [`STALL_RECOVERY_ACTIONS`](../scripts/orchestrate_lib.py) inside `scripts/orchestrate_lib.py`, with `run_stall_judge` escalation layered on top after the configured retry count. Read those two sources together: the README answers when the poller intervenes, and `orchestrate_lib.py` answers what it tries next.

## Source

Structurally inspired by `hesreallyhim/awesome-claude-code`'s `docs/HOW_IT_WORKS.md`, but this repository runs a much richer state machine: twelve core phases plus validation/review sub-states rather than an upstream four-state label flow.
