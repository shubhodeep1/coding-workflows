#!/usr/bin/env bash
# shellcheck shell=bash
# Body of the "Phase 1: Wait for clarify to complete" step (id: wait-clarify) of the e2e-smoke-test job in
# .github/workflows/test-and-mark-stable.yml, moved here verbatim (#11167)
# to keep that workflow 50,000+ bytes under the 430,000-byte test ceiling
# (tests/test_test_and_mark_stable_step_scripts_contract.py). The step keeps
# its name, id, if and env in the workflow; its run: block checks
# STABLE_E2E_STEP_SCRIPTS_VERIFIED and sources a github.sha-pinned copy
# of this file from RUNNER_TEMP, so exit/GITHUB_OUTPUT act on the step.
# The one edit: the inline steps.create-issue.outputs.created_after
# expression reads CLARIFY_WAIT_CREATED_AFTER, which the step's env: now sets.
set -euo pipefail
echo "Waiting for clarify to finish on issue #${ISSUE_NUMBER}..."
echo "Inactivity timeout: ${PHASE_TIMEOUT} minutes"
INACTIVITY_LIMIT=$((PHASE_TIMEOUT * 60))
LAST_ACTIVITY=$(date +%s)
PREV_STATE=""
RATE_LIMIT_BACKOFF=0

# The run-ID capture below matches runs by display_title, so an
# empty title is a missing input: fail before polling, as wait-plan
# does (PR #5035 review). An empty title would also turn off the
# lookup's title filter and bring back the unscoped lookup of run
# 36374918973.
if [ -z "${ISSUE_TITLE}" ]; then
  echo "::error::Missing issue title for Clarify run scoping"
  echo "status=run_id_missing" >> "$GITHUB_OUTPUT"
  exit 1
fi

. ./scripts/comprehensive_test_and_release_gh_api.sh
# Issue #10924: runner-wait cap and job ceiling for this phase.
if declare -F e2e_runner_wait_init >/dev/null; then
  e2e_runner_wait_init clarify "${E2E_CLARIFY_MAX_RUNNER_WAIT_MINUTES:-60}" "${E2E_RESERVE_FROM_CLARIFY_MINUTES:-}"
fi

# Robust workflow run-ID capture — retries on empty results to ride out
# the brief race window where the matching run isn't yet indexed by the
# API. Returns the run id on stdout (empty string if all attempts fail).
# Same rules as wait-plan's latest_scoped_run_field (issue #4723): only
# runs whose display_title is OUR issue title count, so a parallel smoke
# job's run is never taken, and the lookup walks pages of the created=>
# window (at most SCOPED_RUN_LOOKUP_MAX_PAGES, GitHub's 1,000-result
# ceiling), stopping at the first page with a match or a short page,
# because skipped issue_comment runs can push our run past page 1.
# A walk that read every page up to the cap is not retried.
SCOPED_RUN_LOOKUP_MAX_PAGES=10
capture_run_id() {
  local name_re="$1"
  local result=""
  local _attempt
  local scoped_lookup_rc=0
  for _attempt in 1 2 3 4 5; do
    scoped_lookup_rc=0
    result=$(find_latest_scoped_run_field "${TEST_REPO}" "${CLARIFY_WAIT_CREATED_AFTER:-}" "${name_re}" "${ISSUE_TITLE:-}" "id" "${SCOPED_RUN_LOOKUP_MAX_PAGES}") || scoped_lookup_rc=$?
    if [ -n "$result" ] && [ "$result" != "null" ]; then
      printf '%s' "$result"
      return 0
    fi
    # Exit 2: every page up to the cap was full and none held our
    # run, so a retry would repeat the same reads. A short or
    # unreadable window (exit 0 or 1) is retried.
    if [ "$scoped_lookup_rc" -eq 2 ]; then
      break
    fi
    sleep 2
  done
  printf ''
  return 0
}

# Success needs the issue-scoped run ID: without it the soft-error
# analyser is skipped and deep verification fails the release later
# with zero failed steps (issue #4723). Fail here instead.
require_scoped_run_id() {
  local captured_scoped_run_id="$1"
  local scoped_phase_name="$2"
  if [[ "$captured_scoped_run_id" =~ ^[0-9]+$ ]]; then
    return 0
  fi
  echo "::error::Issue #${ISSUE_NUMBER} completed ${scoped_phase_name} but no non-skipped ${scoped_phase_name} run titled '${ISSUE_TITLE}' was found in the first ${SCOPED_RUN_LOOKUP_MAX_PAGES} pages of runs — failing at ${scoped_phase_name} capture instead of reporting success without a run ID"
  echo "status=run_id_missing" >> "$GITHUB_OUTPUT"
  exit 1
}

CLARIFY_ISSUE_URL="${GITHUB_SERVER_URL:-https://github.com}/${TEST_REPO}/issues/${ISSUE_NUMBER}"
# Prints the run ID of the last trusted comment (owner, member,
# collaborator or github-actions[bot]) starting with $1 whose Run: URL
# is in this repo; empty otherwise (#9223).
clarify_failure_comment_run_id() {
  printf '%s' "${CLARIFY_COMMENTS_JSON}" | jq -r --arg repo "${TEST_REPO}" --arg prefix "$1" '[.[]? | objects
    | select(.author_association == "OWNER" or .author_association == "MEMBER" or .author_association == "COLLABORATOR" or .user.login? == "github-actions[bot]")
    | (.body // "") | strings | select(startswith($prefix))
    | capture("Run: https://github\\.com/(?<r>[^/ ]+/[^/ ]+)/actions/runs/(?<id>[0-9]{1,20})")
    | select((.r | ascii_downcase) == ($repo | ascii_downcase)) | .id] | last // ""' 2>/dev/null || echo ""
}
CLARIFY_COMMENTS_JSON=""
# Space-separated run IDs whose failure comment was already compared
# with the newest scoped Clarify run.
CLARIFY_FAILURE_CHECKED_ID=""
CLARIFY_CANCELLED_RUN_ID=""
# Empty newest-run lookups per comment run ID, so each comment gets
# its own 3 tries and one comment cannot use up another's.
declare -A CLARIFY_FAILURE_LOOKUP_MISSES=()

# Job-deadline ceiling (#11080): E2E_CLARIFY_DEADLINE_EPOCH comes from
# Validate prerequisites; missing or not a number leaves it off.
CLARIFY_WAIT_STARTED_EPOCH=$(date +%s)
CLARIFY_WAIT_DEADLINE_EPOCH=""
if [[ "${E2E_CLARIFY_DEADLINE_EPOCH:-}" =~ ^[1-9][0-9]*$ ]]; then
  CLARIFY_WAIT_DEADLINE_EPOCH="${E2E_CLARIFY_DEADLINE_EPOCH}"
  echo "E2E_PHASE_DEADLINE phase=clarify outcome=armed deadline=${CLARIFY_WAIT_DEADLINE_EPOCH} remaining_seconds=$((CLARIFY_WAIT_DEADLINE_EPOCH - CLARIFY_WAIT_STARTED_EPOCH))"
fi
clarify_wait_deadline_reached_exit() {
  [ -n "$CLARIFY_WAIT_DEADLINE_EPOCH" ] || return 0
  local clarify_deadline_now clarify_deadline_run_id clarify_deadline_note clarify_deadline_missing_note
  clarify_deadline_now=$(date +%s)
  [ "$clarify_deadline_now" -ge "$CLARIFY_WAIT_DEADLINE_EPOCH" ] || return 0
  # No retrying run lookup when this poll's label read failed
  # (gh_api_safe gave up, e.g. on a rate limit): it would delay the
  # timeout and add calls on the throttled token. The flag is set
  # in this shell; RATE_LIMIT_BACKOFF only changes in the reads'
  # $(...) subshells. A run this poll already looked up is reused.
  clarify_deadline_run_id=""
  clarify_deadline_missing_note=" (Clarify run lookup skipped: a GitHub API read failed on this poll)"
  # A lookup this poll already made is reused even when it found
  # nothing, so it is never repeated (#11080 review).
  if [ "${CLARIFY_LATEST_RUN_LOOKED_UP:-0}" -eq 1 ]; then
    clarify_deadline_run_id="${CLARIFY_LATEST_RUN_ID:-}"
    clarify_deadline_missing_note=" (no non-skipped Clarify run titled '${ISSUE_TITLE}' found)"
  # CLARIFY_POLL_READ_FAILED does the same for this poll's comments
  # reads, which can fail after a successful label read.
  elif [ "${CLARIFY_LABELS_READ_FAILED:-0}" -eq 0 ] && [ "${CLARIFY_POLL_READ_FAILED:-0}" -eq 0 ]; then
    clarify_deadline_run_id=$(capture_run_id "Clarif")
    clarify_deadline_missing_note=" (no non-skipped Clarify run titled '${ISSUE_TITLE}' found)"
  fi
  if [[ "$clarify_deadline_run_id" =~ ^[0-9]+$ ]]; then
    clarify_deadline_note=" (Clarify run: https://github.com/${TEST_REPO}/actions/runs/${clarify_deadline_run_id})"
  else
    clarify_deadline_run_id="unknown"
    clarify_deadline_note="$clarify_deadline_missing_note"
  fi
  echo "::error::Clarify wait reached its job-deadline ceiling after $(( (clarify_deadline_now - CLARIFY_WAIT_STARTED_EPOCH) / 60 )) minutes; the later phases' budgets would not fit in the remaining job time${clarify_deadline_note}"
  echo "E2E_PHASE_DEADLINE phase=clarify outcome=reached waited_seconds=$((clarify_deadline_now - CLARIFY_WAIT_STARTED_EPOCH)) deadline=${CLARIFY_WAIT_DEADLINE_EPOCH} run=${clarify_deadline_run_id}"
  echo "status=timeout" >> "$GITHUB_OUTPUT"
  echo "deadline_reached=true" >> "$GITHUB_OUTPUT"
  exit 1
}

while true; do
  NOW=$(date +%s)
  IDLE=$((NOW - LAST_ACTIVITY))

  # Same LABELS value as the former `|| echo ""`, plus a read-failed
  # flag for the deadline exit (#11080).
  CLARIFY_LABELS_READ_FAILED=0
  CLARIFY_LATEST_RUN_LOOKED_UP=0
  LABELS=$(gh_api_safe_print "repos/${TEST_REPO}/issues/${ISSUE_NUMBER}" \
    --jq '[.labels[].name] | join(",")') || CLARIFY_LABELS_READ_FAILED=1
  # A failed label read shows no status this poll, so a reached
  # deadline ends the wait before the retrying reads below.
  if [ "$CLARIFY_LABELS_READ_FAILED" -eq 1 ]; then
    clarify_wait_deadline_reached_exit
  fi

  # If rate-limited, skip this cycle (don't corrupt state)
  if [ "$RATE_LIMIT_BACKOFF" -gt 0 ] && [ -z "$LABELS" ]; then
    clarify_wait_deadline_reached_exit
    continue
  fi

  # Same values as before; a failed read also sets CLARIFY_POLL_READ_FAILED.
  CLARIFY_POLL_READ_FAILED=0
  COMMENT_COUNT=$(gh_api_safe_print "repos/${TEST_REPO}/issues/${ISSUE_NUMBER}/comments" \
    --jq 'length' || { echo "0"; exit 1; }) || CLARIFY_POLL_READ_FAILED=1

  CUR_STATE="labels=${LABELS};comments=${COMMENT_COUNT}"

  # Reset inactivity timer on any state change
  if [ "$CUR_STATE" != "$PREV_STATE" ]; then
    if [ -n "$PREV_STATE" ]; then
      echo "  ↻ Activity detected (state changed) — resetting inactivity timer"
    fi
    LAST_ACTIVITY=$NOW
    IDLE=0
    PREV_STATE="$CUR_STATE"
  fi

  # Clarify succeeded if we see planning or awaiting-approval
  if echo "$LABELS" | grep -qE 'ai:planning|ai:awaiting-approval'; then
    echo "✓ Clarify phase completed — issue moved to planning"
    CLARIFY_RUN_ID=$(capture_run_id "Clarif")
    require_scoped_run_id "$CLARIFY_RUN_ID" "Clarify"
    echo "run_id=${CLARIFY_RUN_ID}" >> "$GITHUB_OUTPUT"
    echo "status=success" >> "$GITHUB_OUTPUT"
    exit 0
  fi

  # Claude pool at capacity: the phase paused (#7370); fail fast with its own status (#8217).
  if [[ ",${LABELS}," == *",ai:claude-capacity-wait,"* ]]; then
    echo "::error::Clarify phase paused — Claude pool at capacity (ai:claude-capacity-wait); release gate cannot complete until capacity returns"
    echo "status=claude_capacity" >> "$GITHUB_OUTPUT"
    exit 1
  fi

  # Check for failure: look for error comments from bot. The list is
  # oldest first, so read 100 to see clarify's own failure comment and
  # take the last (newest) bot comment (#9223).
  CLARIFY_COMMENTS_JSON=$(gh_api_safe_print "repos/${TEST_REPO}/issues/${ISSUE_NUMBER}/comments?per_page=100" || { echo ""; exit 1; }) || CLARIFY_POLL_READ_FAILED=1
  LAST_BOT_COMMENT=$(printf '%s' "$CLARIFY_COMMENTS_JSON" | jq -r '[.[]? | objects | select(.user.login? == "github-actions[bot]")] | .[-1].body // ""' 2>/dev/null || echo "")
  if echo "$LAST_BOT_COMMENT" | grep -qi "failed\|error\|clarification.*needed"; then
    if echo "$LAST_BOT_COMMENT" | grep -qi "clarification.*needed\|NEEDS_CLARIFICATION"; then
      echo "::error::Clarify phase requested human clarification — test issue may not be clear enough"
      echo "status=clarification_needed" >> "$GITHUB_OUTPUT"
      exit 1
    fi
  fi

  # Clarify's own failed or cancelled/timed-out comment (posted with
  # GH_PAT): fail fast only when it names the newest scoped Clarify run
  # (#9223). Bodies are untrusted: only a numeric run ID of this repo is
  # read, never echoed. An empty run lookup is retried on later polls,
  # up to 3 times per comment run ID, before that comment counts as
  # checked.
  CLARIFY_FAILURE_RUN_ID=$(clarify_failure_comment_run_id "AI clarification workflow failed for ")
  CLARIFY_CANCELLED_RUN_ID=$(clarify_failure_comment_run_id "AI clarification workflow was cancelled/timed out for ")
  # The newest Clarify run is looked up at most once per poll and
  # shared by both comments.
  CLARIFY_LATEST_RUN_ID=""
  CLARIFY_LATEST_RUN_LOOKED_UP=0
  # Both comments naming one run ID count once per poll, so that ID
  # keeps its full 3 tries; CLARIFY_CANCELLED_RUN_ID stays set for the
  # timeout note.
  CLARIFY_CANCELLED_LOOP_RUN_ID="$CLARIFY_CANCELLED_RUN_ID"
  [ "$CLARIFY_CANCELLED_LOOP_RUN_ID" != "$CLARIFY_FAILURE_RUN_ID" ] || CLARIFY_CANCELLED_LOOP_RUN_ID=""
  for CLARIFY_COMMENT_RUN_ID in "$CLARIFY_FAILURE_RUN_ID" "$CLARIFY_CANCELLED_LOOP_RUN_ID"; do
    [[ "$CLARIFY_COMMENT_RUN_ID" =~ ^[0-9]+$ ]] || continue
    [[ " ${CLARIFY_FAILURE_CHECKED_ID} " == *" ${CLARIFY_COMMENT_RUN_ID} "* ]] && continue
    if [ "$CLARIFY_LATEST_RUN_LOOKED_UP" -eq 0 ]; then
      CLARIFY_LATEST_RUN_ID=$(capture_run_id "Clarif")
      CLARIFY_LATEST_RUN_LOOKED_UP=1
    fi
    if ! [[ "$CLARIFY_LATEST_RUN_ID" =~ ^[0-9]+$ ]]; then
      CLARIFY_FAILURE_LOOKUP_MISSES[$CLARIFY_COMMENT_RUN_ID]=$(( ${CLARIFY_FAILURE_LOOKUP_MISSES[$CLARIFY_COMMENT_RUN_ID]:-0} + 1 ))
      [ "${CLARIFY_FAILURE_LOOKUP_MISSES[$CLARIFY_COMMENT_RUN_ID]}" -lt 3 ] || CLARIFY_FAILURE_CHECKED_ID+=" ${CLARIFY_COMMENT_RUN_ID}"
      echo "  ⚠ Clarify failure comment names run ${CLARIFY_COMMENT_RUN_ID}; no non-skipped Clarify run titled '${ISSUE_TITLE}' found to compare it with — still waiting"
      continue
    fi
    CLARIFY_FAILURE_CHECKED_ID+=" ${CLARIFY_COMMENT_RUN_ID}"
    if [ "$CLARIFY_LATEST_RUN_ID" = "$CLARIFY_COMMENT_RUN_ID" ]; then
      echo "::error::Clarify phase failed — pipeline failure comment on issue #${ISSUE_NUMBER} (Clarify run: https://github.com/${TEST_REPO}/actions/runs/${CLARIFY_LATEST_RUN_ID})"
      echo "status=clarify_failed" >> "$GITHUB_OUTPUT"
      exit 1
    fi
    echo "  ⚠ Clarify failure comment names run ${CLARIFY_COMMENT_RUN_ID}; newer Clarify run ${CLARIFY_LATEST_RUN_ID} exists — still waiting"
  done

  # Checked after the success, capacity, clarification-needed and
  # failure exits, so a status first seen on the deadline's poll
  # keeps its own value (#11080).
  clarify_wait_deadline_reached_exit

  # Inactivity timeout
  # Issue #10924: a watched run waiting for a hosted runner is not
  # inactivity (e2e_runner_wait_probe in comprehensive_test_and_release_gh_api.sh,
  # throttled to one probe per 60 s while idle). On the runner-wait cap the
  # step passes and the RUNNER_WAIT_ONLY: marker step after it fails the job.
  if [ "$IDLE" -ge 120 ] && declare -F e2e_runner_wait_probe_due >/dev/null && e2e_runner_wait_probe_due "$NOW"; then
    CLARIFY_RW_RUN_ID=$(capture_run_id "Clarif")
    E2E_RW_PROBE_RC=0
    e2e_runner_wait_probe "$NOW" "${CLARIFY_RW_RUN_ID}" || E2E_RW_PROBE_RC=$?
    if [ "$E2E_RW_PROBE_RC" -eq 0 ]; then
      LAST_ACTIVITY=$NOW
      IDLE=0
    elif [ "$E2E_RW_PROBE_RC" -eq 3 ]; then
      e2e_runner_wait_finish clarify "${CLARIFY_RW_RUN_ID}" runner_wait_cap
      exit 0
    fi
  fi
  if [ "$IDLE" -ge "$INACTIVITY_LIMIT" ]; then
    CLARIFY_STALL_RUN_ID=$(capture_run_id "Clarif")
    # At most one run URL: the cancelled run only when no newest run is found.
    if [[ "$CLARIFY_STALL_RUN_ID" =~ ^[0-9]+$ ]]; then
      CLARIFY_STALL_NOTE=" (Clarify run: https://github.com/${TEST_REPO}/actions/runs/${CLARIFY_STALL_RUN_ID})"
    else
      CLARIFY_STALL_NOTE=" (no non-skipped Clarify run titled '${ISSUE_TITLE}' found)"
      if [[ "$CLARIFY_CANCELLED_RUN_ID" =~ ^[0-9]+$ ]]; then
        CLARIFY_STALL_NOTE+=" (cancelled Clarify run: https://github.com/${TEST_REPO}/actions/runs/${CLARIFY_CANCELLED_RUN_ID})"
      fi
    fi
    echo "::error::Clarify phase stalled — no activity for ${PHASE_TIMEOUT} minutes${CLARIFY_STALL_NOTE}"
    echo "status=timeout" >> "$GITHUB_OUTPUT"
    echo "  Issue: ${CLARIFY_ISSUE_URL}"
    exit 1
  fi

  REMAINING=$(( (INACTIVITY_LIMIT - IDLE + 59) / 60 ))
  echo "  ... idle ${IDLE}s (timeout in ~${REMAINING}m) — labels: ${LABELS:-none}"
  sleep "$POLL_INTERVAL"
done
