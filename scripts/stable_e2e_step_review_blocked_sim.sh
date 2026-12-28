#!/usr/bin/env bash
# shellcheck shell=bash
# Body of the "Phase 6: Simulate review-blocked and verify poller handles it" step of the e2e-smoke-test job in
# .github/workflows/test-and-mark-stable.yml, moved here verbatim (#10410)
# to keep that workflow at or under the 430,000-byte headroom ceiling
# (tests/test_test_and_mark_stable_step_scripts_contract.py). The step keeps
# its name, id, if and env in the workflow; its run: block checks
# STABLE_E2E_STEP_SCRIPTS_VERIFIED and sources a github.sha-pinned copy
# of this file from RUNNER_TEMP, so exit/GITHUB_OUTPUT act on the step.
# The one edit: the inline body's first line sourced scripts/gh_helpers.sh
# before set -euo pipefail; here set -euo pipefail comes first and the
# helper is sourced right after it, as in stable_e2e_step_deep_verify.sh.
set -euo pipefail

# Issue #10225: reads below go through gh_api_retry (scripts/gh_helpers.sh),
# which waits for a rate-limit reset instead of failing. A missing helper
# fails the step (fail closed).
if ! declare -F gh_api_retry >/dev/null 2>&1; then
  source scripts/gh_helpers.sh
fi
echo "Setting up review-blocked simulation..."

# 6a: Label the test issue as review-blocked (simulating autofix exhaustion)
echo "Labeling issue #${ISSUE_NUMBER} as ai:review-blocked..."
# Ensure the label exists before applying it (idempotent: check then create)
if ! gh_api_retry "repos/${TEST_REPO}/labels/ai:review-blocked" >/dev/null 2>&1; then
  gh api "repos/${TEST_REPO}/labels" \
    -X POST \
    -f name="ai:review-blocked" \
    -f color="e11d48" \
    -f description="PR review/autofix could not resolve all issues — needs human intervention" \
    >/dev/null 2>&1 || true
fi
gh api "repos/${TEST_REPO}/issues/${ISSUE_NUMBER}/labels" \
  -X POST \
  -f "labels[]=ai:review-blocked" >/dev/null 2>&1 || true
# Remove other ai: phase labels to simulate a clean review-blocked state
for label in ai:done ai:ready-to-merge ai:implementing ai:merged; do
  gh api "repos/${TEST_REPO}/issues/${ISSUE_NUMBER}/labels/${label}" \
    -X DELETE >/dev/null 2>&1 || true
done

# 6b: Create a tracking issue with orchestrator state pointing to this issue
TRACKING_BODY="## Project: E2E Review-Blocked Simulation

Synthetic tracking issue for testing the orchestrator's review-blocked handling.

---
*This issue is managed by the AI orchestrator. Do not edit manually.*
\`ai:orchestrator-tracking\`"

# Ensure the label exists before creating the issue (idempotent: check then create)
if ! gh_api_retry "repos/${TEST_REPO}/labels/ai:orchestrator-tracking" >/dev/null 2>&1; then
  gh api "repos/${TEST_REPO}/labels" \
    -X POST \
    -f name="ai:orchestrator-tracking" \
    -f color="a2eeef" \
    -f description="Orchestrator project tracking issue" \
    >/dev/null 2>&1 || true
fi

# Create the issue WITH the label atomically so the issues:opened
# event payload already contains ai:orchestrator-tracking.  This
# prevents the clarify workflow from running on the tracking issue
# (its guard checks labels at event time).
TRACKING_NUMBER=$(gh api "repos/${TEST_REPO}/issues" \
  --method POST \
  --input - \
  --jq '.number' <<ISSUEJSON
{
  "title": "[E2E Smoke Test] Review-Blocked Simulation (run ${GITHUB_RUN_ID})",
  "body": $(printf '%s' "${TRACKING_BODY}" | jq -Rs .),
  "labels": ["ai:orchestrator-tracking"]
}
ISSUEJSON
)

echo "Created tracking issue #${TRACKING_NUMBER}"
echo "tracking_number=${TRACKING_NUMBER}" >> "$GITHUB_OUTPUT"

# 6c: Post orchestrator state as a comment on the tracking issue
STATE_JSON=$(jq -n \
  --argjson issue_number "${ISSUE_NUMBER}" \
  '{
    schema_version: "orchestrate_state.v1",
    project_title: "E2E Review-Blocked Simulation",
    total_issues: 1,
    total_waves: 1,
    current_wave: 1,
    judge_cycle: 0,
    recovery_attempted: false,
    review_blocked_retries: {},
    status: "in_progress",
    waves: [{wave: 1, issues: [
      {id: "test-issue", github_issue: $issue_number, status: "pending"}
    ]}],
    dependency_edges: [],
    issue_number_map: {"test-issue": $issue_number},
    pending_issue_defs: {}
  }')

STATE_COMMENT="<!-- ORCHESTRATOR_STATE_V1
${STATE_JSON}
ORCHESTRATOR_STATE_V1 -->"

# Diagnostic: capture gh stdout + stderr so 4xx errors surface
# the API's errors[] payload instead of the opaque
# "gh: Validation Failed (HTTP 422)" that happens when the response
# body is redirected to /dev/null.
if ! POST_OUT="$(mktemp)"; then
  echo "::error::Failed to create temp file for stdout capture (mktemp failed)"
  exit 1
fi
if ! POST_ERR="$(mktemp)"; then
  rm -f "${POST_OUT}"
  echo "::error::Failed to create temp file for stderr capture (mktemp failed)"
  exit 1
fi

# GitHub has a brief eventual-consistency window between issues.create
# and the new issue node being resolvable by id for child writes
# (comments). The first POST after create can fail with HTTP 422
# "Could not resolve to a node with the global id of '<node_id>'".
# Retry on that specific class of 422 with bounded backoff; a 422
# for any other reason fails fast.
COMMENT_POST_OK=0
COMMENT_POST_MAX_ATTEMPTS=5
COMMENT_POST_SLEEP=2
for ((attempt = 1; attempt <= COMMENT_POST_MAX_ATTEMPTS; attempt++)); do
  : >"${POST_OUT}"
  : >"${POST_ERR}"
  if jq -n --arg body "${STATE_COMMENT}" '{"body": $body}' | \
      gh api "repos/${TEST_REPO}/issues/${TRACKING_NUMBER}/comments" \
        --method POST --input - >"${POST_OUT}" 2>"${POST_ERR}"; then
    COMMENT_POST_OK=1
    break
  fi
  # Retry only on the eventual-consistency 422 ("Could not resolve to
  # a node") — every other failure (auth, validation, 5xx, etc.) is
  # surfaced immediately so we don't mask real bugs.
  if grep -qi "Could not resolve to a node" "${POST_ERR}" "${POST_OUT}" 2>/dev/null && \
     grep -qi "HTTP 422" "${POST_ERR}" "${POST_OUT}" 2>/dev/null; then
    if [ "${attempt}" -lt "${COMMENT_POST_MAX_ATTEMPTS}" ]; then
      echo "  ⏳ Comment POST hit eventual-consistency 422 (attempt ${attempt}/${COMMENT_POST_MAX_ATTEMPTS}) — retrying in ${COMMENT_POST_SLEEP}s"
      sleep "${COMMENT_POST_SLEEP}"
      COMMENT_POST_SLEEP=$((COMMENT_POST_SLEEP * 2))
      continue
    fi
  fi
  break
done

if [ "${COMMENT_POST_OK}" -ne 1 ]; then
  echo "::error::Failed to post orchestrator state comment (repo=${TEST_REPO} tracking_issue=${TRACKING_NUMBER})"
  echo "::group::gh stderr"
  cat "${POST_ERR}" || true
  echo "::endgroup::"
  echo "::group::API response body (first 4KB of stdout)"
  head -c 4096 "${POST_OUT}" || true
  echo ""
  echo "::endgroup::"
  rm -f "${POST_OUT}" "${POST_ERR}"
  exit 1
fi
rm -f "${POST_OUT}" "${POST_ERR}"

echo "Posted orchestrator state to tracking issue #${TRACKING_NUMBER}"

# 6d: Trigger the poller workflow and pin the exact run registered by
# this dispatch. A later scheduled/manual poller must never replace
# the run whose status and logs this phase attributes to Phase 6.
RATE_LIMIT_BACKOFF=0
. ./scripts/comprehensive_test_and_release_gh_api.sh
# Issue #10924: runner-wait cap and job ceiling for this phase.
if declare -F e2e_runner_wait_init >/dev/null; then
  e2e_runner_wait_init orchestrate "${E2E_ORCHESTRATE_MAX_RUNNER_WAIT_MINUTES:-60}" "${E2E_RESERVE_FROM_ORCHESTRATE_MINUTES:-}"
fi

REGISTERED_POLLER_RUN_ID=""
POLLER_DISPATCH_REF="ai/issue-${ISSUE_NUMBER}"
dispatch_and_register_poller()
{
  local workflow_file="$1"
  local baseline_id=""
  local registration_deadline
  local runs_json=""
  local candidate_query=""
  local candidate_count=""
  local candidate_id=""
  local dispatch_started_epoch=""
  local dispatch_output=""
  local lookup_started_epoch=""
  local lookup_failed_secs=0
  local lookup_extended_secs=0
  local lookup_extension_cap_secs=600

  # The run list is the fallback for a gh that prints no run link. The old
  # broad actions/runs lookup could select a peer poller, so this is
  # intentionally scoped to the unique smoke-test issue branch.
  candidate_query="repos/${TEST_REPO}/actions/workflows/${workflow_file}/runs?event=workflow_dispatch&branch=${POLLER_DISPATCH_REF}&per_page=10"
  if ! baseline_id=$(gh_api_safe_quiet_print "${candidate_query}" \
    --jq '.workflow_runs[0].id // 0'); then
    echo "  Poller wrapper ${workflow_file} is unavailable for snapshot/dispatch."
    return 1
  fi
  if ! [[ "${baseline_id}" =~ ^[0-9]+$ ]]; then
    echo "::error::Malformed pre-dispatch run id for ${workflow_file}: '${baseline_id}'"
    return 2
  fi

  dispatch_started_epoch=$(date +%s)
  if ! dispatch_output=$(gh workflow run "${workflow_file}" --repo "${TEST_REPO}" --ref "${POLLER_DISPATCH_REF}" 2>/dev/null); then
    echo "  Poller wrapper ${workflow_file} could not be dispatched."
    return 1
  fi
  if [ -n "${dispatch_output}" ]; then
    printf '%s\n' "${dispatch_output}"
  fi
  # Newer gh versions print the link of the run they created. Use it, so a
  # rate-limited run list cannot fail the gate (run 52194351475).
  while IFS= read -r candidate_id; do
    if [[ "${candidate_id}" =~ ^https://[A-Za-z0-9.-]+/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/actions/runs/([1-9][0-9]{0,17})[[:space:]]*$ ]] \
        && [ "${BASH_REMATCH[1],,}" = "${TEST_REPO,,}" ] && [ "${BASH_REMATCH[2]}" -gt "${baseline_id}" ]; then
      REGISTERED_POLLER_RUN_ID="${BASH_REMATCH[2]}"
      return 0
    fi
  done <<< "${dispatch_output}"
  candidate_id=""

  registration_deadline=$(( $(date +%s) + 90 ))
  while [ "$(date +%s)" -lt "${registration_deadline}" ]; do
    lookup_started_epoch=$(date +%s)
    if ! runs_json=$(gh_api_safe_quiet_print "${candidate_query}"); then
      echo "::warning::Could not list post-dispatch runs for ${workflow_file}; retrying within the registration window."
      # A failed read can wait 210 s on a rate limit. That time says nothing
      # about the run, so it does not use up the window (at most 10 minutes).
      lookup_failed_secs=$(( $(date +%s) - lookup_started_epoch ))
      if [ "$(( lookup_extended_secs + lookup_failed_secs ))" -gt "${lookup_extension_cap_secs}" ]; then
        lookup_failed_secs=$(( lookup_extension_cap_secs - lookup_extended_secs ))
      fi
      lookup_extended_secs=$(( lookup_extended_secs + lookup_failed_secs ))
      registration_deadline=$(( registration_deadline + lookup_failed_secs ))
      sleep 5
      continue
    fi
    if ! printf '%s' "${runs_json}" \
      | jq -se 'length == 1 and (.[0] | type == "object" and (.workflow_runs | type == "array"))' \
      >/dev/null 2>&1; then
      echo "::warning::Malformed run-list payload for ${workflow_file}; retrying within the registration window."
      sleep 5
      continue
    fi

    candidate_count=$(printf '%s' "${runs_json}" \
      | jq -r \
        --arg dispatch_ref "${POLLER_DISPATCH_REF}" \
        --argjson baseline_id "${baseline_id}" \
        --argjson dispatch_started_epoch "${dispatch_started_epoch}" \
        '[.workflow_runs[] | select(.event == "workflow_dispatch" and .id > $baseline_id and .head_branch == $dispatch_ref and ((.created_at | fromdateiso8601? // 0) >= ($dispatch_started_epoch - 5)))] | length' \
      2>/dev/null || echo "")
    if ! [[ "${candidate_count}" =~ ^[0-9]+$ ]]; then
      echo "::warning::Malformed candidate count while registering ${workflow_file}; retrying within the registration window."
      sleep 5
      continue
    fi
    if [ "${candidate_count}" -gt 1 ]; then
      echo "::error::Ambiguous ${workflow_file} registration: ${candidate_count} branch-scoped runs appeared after baseline ${baseline_id}."
      return 2
    fi
    if [ "${candidate_count}" -eq 1 ]; then
      candidate_id=$(printf '%s' "${runs_json}" \
        | jq -r \
          --arg dispatch_ref "${POLLER_DISPATCH_REF}" \
          --argjson baseline_id "${baseline_id}" \
          --argjson dispatch_started_epoch "${dispatch_started_epoch}" \
          '.workflow_runs[] | select(.event == "workflow_dispatch" and .id > $baseline_id and .head_branch == $dispatch_ref and ((.created_at | fromdateiso8601? // 0) >= ($dispatch_started_epoch - 5))) | .id' \
        2>/dev/null || echo "")
      if ! [[ "${candidate_id}" =~ ^[0-9]+$ ]] || [ "${candidate_id}" -lt 1 ]; then
        echo "::error::Registered ${workflow_file} run id is not a positive integer: '${candidate_id}'"
        return 2
      fi
      REGISTERED_POLLER_RUN_ID="${candidate_id}"
      return 0
    fi
    sleep 5
  done

  echo "::error::${workflow_file} dispatch did not register a branch-scoped run within 90 seconds (+${lookup_extended_secs}s for failed run-list reads)."
  return 2
}

echo "Triggering orchestrator poller..."
POLLER_WORKFLOW="internal-orchestrate-poll.yml"
if dispatch_and_register_poller "${POLLER_WORKFLOW}"; then
  :
else
  POLLER_REGISTRATION_RC=$?
  if [ "${POLLER_REGISTRATION_RC}" -eq 2 ]; then
    exit 1
  fi
  POLLER_WORKFLOW="ai-orchestrate-poll.yml"
  if dispatch_and_register_poller "${POLLER_WORKFLOW}"; then
    :
  else
    POLLER_REGISTRATION_RC=$?
    if [ "${POLLER_REGISTRATION_RC}" -eq 2 ]; then
      exit 1
    fi
    echo "::warning::Could not trigger poller workflow. Skipping review-blocked verification."
    echo "status=skipped" >> "$GITHUB_OUTPUT"
    # Cleanup tracking issue
    gh api "repos/${TEST_REPO}/issues/${TRACKING_NUMBER}" \
      -X PATCH -f state=closed -f state_reason=not_planned 2>/dev/null || true
    exit 0
  fi
fi

POLLER_RUN_ID="${REGISTERED_POLLER_RUN_ID}"
if ! [[ "${POLLER_RUN_ID}" =~ ^[0-9]+$ ]] || [ "${POLLER_RUN_ID}" -lt 1 ]; then
  echo "::error::Phase 6 did not register a positive poller run id."
  exit 1
fi
echo "poller_run_id=${POLLER_RUN_ID}" >> "$GITHUB_OUTPUT"
echo "Poller run #${POLLER_RUN_ID} registered from ${POLLER_WORKFLOW}. Waiting for it to process the review-blocked issue..."

# 6e: Wait for the poller to handle the review-blocked issue
# The poller should: invoke judge → merge/fix/close_and_reissue
# We verify by checking if the label changed from ai:review-blocked
INACTIVITY_LIMIT=$((PHASE_TIMEOUT * 60))
LAST_ACTIVITY=$(date +%s)
PREV_STATE=""
PREV_LABELS=""

while true; do
  NOW=$(date +%s)
  IDLE=$((NOW - LAST_ACTIVITY))

  if ! LABELS=$(gh_api_safe_quiet_print "repos/${TEST_REPO}/issues/${ISSUE_NUMBER}" \
    --jq '[.labels[].name] | join(",")'); then
    if [ "$IDLE" -ge "$INACTIVITY_LIMIT" ]; then
      echo "::error::Review-blocked issue #${ISSUE_NUMBER} labels remained unreadable for ${PHASE_TIMEOUT} minutes"
      echo "status=timeout" >> "$GITHUB_OUTPUT"
      gh api "repos/${TEST_REPO}/issues/${TRACKING_NUMBER}" \
        -X PATCH -f state=closed -f state_reason=not_planned 2>/dev/null || true
      exit 0
    fi
    echo "::warning::Could not read review-blocked issue #${ISSUE_NUMBER} labels; retrying within the inactivity window"
    sleep "$POLL_INTERVAL"
    continue
  fi

  # If rate-limited, skip this cycle (don't corrupt state)
  if [ "$RATE_LIMIT_BACKOFF" -gt 0 ] && [ -z "$LABELS" ]; then
    sleep "$POLL_INTERVAL"
    continue
  fi

  # Label progress and terminal success remain authoritative even
  # when the separate Actions run endpoint is temporarily unreadable.
  if [ "$LABELS" != "$PREV_LABELS" ]; then
    if [ -n "$PREV_LABELS" ]; then
      echo "  ↻ Label change detected — resetting inactivity timer"
    fi
    LAST_ACTIVITY=$NOW
    IDLE=0
    # Issue #10924 review: real activity closes any open runner-wait stretch.
    E2E_RW_LAST_WAITING_AT=0
    PREV_LABELS="$LABELS"
  fi

  # Success: poller has driven the review-blocked issue to a
  # terminal state. Two shapes are accepted:
  #   1. ai:review-blocked has been cleared entirely (judge fixed
  #      or closed-and-reissued the issue), OR
  #   2. ai:review-blocked is still present alongside a terminal
  #      label (ai:merged or ai:ready-to-merge) — the judge-merge
  #      path legitimately leaves the original review-blocked label
  #      on the issue while merging the PR.
  REVIEW_BLOCKED_PRESENT=0
  TERMINAL_LABEL_PRESENT=0
  if echo "$LABELS" | grep -q 'ai:review-blocked'; then
    REVIEW_BLOCKED_PRESENT=1
  fi
  if echo "$LABELS" | grep -qE 'ai:merged|ai:ready-to-merge'; then
    TERMINAL_LABEL_PRESENT=1
  fi
  if [ "$REVIEW_BLOCKED_PRESENT" -eq 0 ] || [ "$TERMINAL_LABEL_PRESENT" -eq 1 ]; then
    echo "✓ Review-blocked simulation passed — poller handled the issue"
    echo "  Current labels: ${LABELS}"

    if echo "$LABELS" | grep -q 'ai:merged'; then
      echo "  Action: merge (judge merged the PR; ai:review-blocked retained on issue)"
    elif echo "$LABELS" | grep -q 'ai:ready-to-merge'; then
      echo "  Action: merge (judge decided to merge as-is)"
    elif echo "$LABELS" | grep -q 'ai:closed'; then
      echo "  Action: close_and_reissue (judge closed the PR)"
    else
      echo "  Action: fix or other (labels: ${LABELS})"
    fi

    echo "status=success" >> "$GITHUB_OUTPUT"

    gh api "repos/${TEST_REPO}/issues/${TRACKING_NUMBER}" \
      -X PATCH -f state=closed -f state_reason=not_planned 2>/dev/null || true
    exit 0
  fi

  # Observe only the run pinned immediately after this phase's
  # dispatch. Never substitute a newer scheduled/manual poller.
  if ! POLLER_RUN=$(gh_api_safe_quiet_print \
    "repos/${TEST_REPO}/actions/runs/${POLLER_RUN_ID}"); then
    if [ "$IDLE" -ge "$INACTIVITY_LIMIT" ]; then
      echo "::error::Pinned poller run #${POLLER_RUN_ID} remained unreadable for ${PHASE_TIMEOUT} minutes"
      echo "status=timeout" >> "$GITHUB_OUTPUT"
      gh api "repos/${TEST_REPO}/issues/${TRACKING_NUMBER}" \
        -X PATCH -f state=closed -f state_reason=not_planned 2>/dev/null || true
      exit 0
    fi
    echo "::warning::Could not read pinned poller run #${POLLER_RUN_ID}; retrying within the inactivity window"
    sleep "$POLL_INTERVAL"
    continue
  fi
  if ! printf '%s' "${POLLER_RUN}" \
    | jq -se 'length == 1 and (.[0] | type == "object" and (.status | type == "string") and ((.conclusion == null) or (.conclusion | type == "string")))' \
    >/dev/null 2>&1; then
    if [ "$IDLE" -ge "$INACTIVITY_LIMIT" ]; then
      echo "::error::Pinned poller run #${POLLER_RUN_ID} returned malformed payloads for ${PHASE_TIMEOUT} minutes"
      echo "status=timeout" >> "$GITHUB_OUTPUT"
      gh api "repos/${TEST_REPO}/issues/${TRACKING_NUMBER}" \
        -X PATCH -f state=closed -f state_reason=not_planned 2>/dev/null || true
      exit 0
    fi
    echo "::warning::Pinned poller run #${POLLER_RUN_ID} returned a malformed payload; retrying within the inactivity window"
    sleep "$POLL_INTERVAL"
    continue
  fi
  POLLER_STATUS=$(printf '%s' "${POLLER_RUN}" | jq -r '.status')
  POLLER_CONCLUSION=$(printf '%s' "${POLLER_RUN}" | jq -r '.conclusion // "null"')

  CUR_STATE="labels=${LABELS};poller=${POLLER_STATUS};conclusion=${POLLER_CONCLUSION}"

  # Still track full state for debug logging
  PREV_STATE="$CUR_STATE"

  # Check if the poller workflow failed
  if [ "${POLLER_STATUS}" = "completed" ] && [ "${POLLER_CONCLUSION}" = "failure" ]; then
    echo "::warning::Poller workflow failed — review-blocked handling may not have been reached"
    echo "status=poller_failed" >> "$GITHUB_OUTPUT"
    gh api "repos/${TEST_REPO}/issues/${TRACKING_NUMBER}" \
      -X PATCH -f state=closed -f state_reason=not_planned 2>/dev/null || true
    exit 0
  fi

  # Inactivity timeout
  # Issue #10924: a watched run waiting for a hosted runner is not
  # inactivity (e2e_runner_wait_probe in comprehensive_test_and_release_gh_api.sh,
  # throttled to one probe per 60 s while idle). Phase 6 never blocks the
  # release (Verify reads status=timeout as a non-blocking WARN), so on the
  # runner-wait cap it takes the same non-blocking timeout path as a stall:
  # no runner_wait output (its RUNNER_WAIT_ONLY: marker step stays skipped),
  # no gate stop, and the tracking issue is closed. The probe runs only while
  # the run read above is queued or in_progress (any other status is never a
  # runner wait), so it adds no GH_PAT read for a started-and-done run.
  if [ "$IDLE" -ge 120 ] && { [ "${POLLER_STATUS}" = "queued" ] || [ "${POLLER_STATUS}" = "in_progress" ]; } \
      && declare -F e2e_runner_wait_probe_due >/dev/null && e2e_runner_wait_probe_due "$NOW"; then
    E2E_RW_PROBE_RC=0
    e2e_runner_wait_probe "$NOW" "${POLLER_RUN_ID}" || E2E_RW_PROBE_RC=$?
    if [ "$E2E_RW_PROBE_RC" -eq 0 ]; then
      LAST_ACTIVITY=$NOW
      IDLE=0
    elif [ "$E2E_RW_PROBE_RC" -eq 3 ]; then
      echo "E2E_RUNNER_WAIT phase=orchestrate run=${POLLER_RUN_ID:-none} outcome=cap total_wait_secs=${E2E_RW_TOTAL_SECS:-0} cap_secs=${E2E_RW_CAP_SECS:-0} limit=${E2E_RW_LIMIT:-cap}"
      echo "::warning::Review-blocked sim: orchestrate-poll run ${POLLER_RUN_ID:-none} waited $(( ${E2E_RW_TOTAL_SECS:-0} / 60 )) minutes for a runner (cap); runner wait, non-blocking"
      echo "status=timeout" >> "$GITHUB_OUTPUT"
      gh api "repos/${TEST_REPO}/issues/${TRACKING_NUMBER}" \
        -X PATCH -f state=closed -f state_reason=not_planned 2>/dev/null || true
      exit 0
    fi
  fi

  if [ "$IDLE" -ge "$INACTIVITY_LIMIT" ]; then
    echo "::warning::Review-blocked sim stalled — no activity for ${PHASE_TIMEOUT} minutes"
    echo "status=timeout" >> "$GITHUB_OUTPUT"
    gh api "repos/${TEST_REPO}/issues/${TRACKING_NUMBER}" \
      -X PATCH -f state=closed -f state_reason=not_planned 2>/dev/null || true
    exit 0
  fi

  REMAINING=$(( (INACTIVITY_LIMIT - IDLE + 59) / 60 ))
  echo "  ... idle ${IDLE}s (timeout in ~${REMAINING}m) — labels: ${LABELS:-none}"
  sleep "$POLL_INTERVAL"
done
