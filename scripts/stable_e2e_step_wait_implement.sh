#!/usr/bin/env bash
# shellcheck shell=bash
# Body of the "Phase 3b: Wait for PR creation (implement phase)" step of the e2e-smoke-test job in
# .github/workflows/test-and-mark-stable.yml, moved here verbatim (#10410)
# to keep that workflow at or under the 430,000-byte headroom ceiling
# (tests/test_test_and_mark_stable_step_scripts_contract.py). The step keeps
# its name, id, if and env in the workflow; its run: block checks
# STABLE_E2E_STEP_SCRIPTS_VERIFIED and sources a github.sha-pinned copy
# of this file from RUNNER_TEMP, so exit/GITHUB_OUTPUT act on the step.
# The one edit: the inline body's first line sourced scripts/gh_helpers.sh
# before set -euo pipefail; here set -euo pipefail comes first and the
# helper is sourced right after it, as in stable_e2e_step_deep_verify.sh.
# Issue #11080 added the job-deadline ceiling (E2E_IMPLEMENT_DEADLINE_EPOCH,
# set by Validate prerequisites).
set -euo pipefail

# Issue #10225: reads below go through gh_api_retry (scripts/gh_helpers.sh),
# which waits for a rate-limit reset instead of failing. A missing helper
# fails the step (fail closed).
if ! declare -F gh_api_retry >/dev/null 2>&1; then
  source scripts/gh_helpers.sh
fi
echo "Waiting for implementation PR on issue #${ISSUE_NUMBER}..."
echo "Inactivity timeout: ${PHASE_TIMEOUT} minutes"
INACTIVITY_LIMIT=$((PHASE_TIMEOUT * 60))
# The pre-push affected-test gate step may legitimately run longer
# than PHASE_TIMEOUT without a state change (#8244); it gets its own
# limit, which never shortens the normal one.
PREPUSH_GATE_STEP_NAME="Pre-push affected-test gate"
PREPUSH_GATE_STEP_STALL_MINUTES="${PREPUSH_GATE_STEP_STALL_MINUTES:-35}"
if ! [[ "${PREPUSH_GATE_STEP_STALL_MINUTES}" =~ ^[0-9]+$ ]]; then
  PREPUSH_GATE_STEP_STALL_MINUTES="${PHASE_TIMEOUT}"
fi
PREPUSH_GATE_STALL_LIMIT=$((10#${PREPUSH_GATE_STEP_STALL_MINUTES} * 60))
LAST_ACTIVITY=$(date +%s)
PHASE_START=$(date +%s)
# Grace period before declaring "all runs completed" failure.
# The /approved comment needs time to trigger the implement
# workflow via webhook — without this, the poller can see a
# stale completed implement run (e.g. from AUTO_IMPLEMENT_ON_CLEAR_PLAN
# auto-approval) and exit before the real run even starts.
MIN_GRACE_SECONDS=60
PREV_STATE=""
RATE_LIMIT_BACKOFF=0

# The run-ID capture below matches runs by display_title, so an
# empty title is a missing input: fail before polling, as wait-plan
# does (PR #5035 review). An empty title would also turn off the
# lookup's title filter and bring back the unscoped lookup of run
# 36374918973.
if [ -z "${ISSUE_TITLE}" ]; then
  echo "::error::Missing issue title for Implement run scoping"
  echo "status=run_id_missing" >> "$GITHUB_OUTPUT"
  exit 1
fi

. ./scripts/comprehensive_test_and_release_gh_api.sh
# Issue #10924: runner-wait cap and job ceiling for this phase.
if declare -F e2e_runner_wait_init >/dev/null; then
  e2e_runner_wait_init implement "${E2E_IMPLEMENT_MAX_RUNNER_WAIT_MINUTES:-60}" "${E2E_RESERVE_FROM_IMPLEMENT_MINUTES:-}"
fi

# Robust workflow run-ID capture — retries on empty results to ride out
# the brief race window where the matching run isn't yet indexed by the
# API, and pages past the first 100 runs (find_latest_scoped_run_field) in case of high concurrent
# workflow run volume on the target repo. Returns the run id on stdout
# (empty string if all attempts fail).
# Use approval timestamp to filter implement runs so we exclude
# stale runs triggered by AUTO_IMPLEMENT_ON_CLEAR_PLAN auto-approval
# during the plan phase. Fall back to issue creation time if Phase 3a
# was skipped (plan auto-approved directly to ai:implementing).
IMPL_CREATED_AFTER="${IMPL_CREATED_AFTER_INPUT:-}"

# The progress-counter metrics below are only progress signals. A terminal
# decision needs every page of this issue's runs (not other issues'
# Implement runs). A full tenth page or an unreadable page is unknown.
SCOPED_IMPL_ACTIVE_ID=""
SCOPED_IMPL_CAPPED=0
SCOPED_IMPL_NEXT_WALK=0
scoped_implement_runs_complete() {
  local scoped_impl_page=1
  local scoped_impl_json=""
  local scoped_impl_summary=""
  local scoped_impl_count=0
  local scoped_impl_matches=0
  SCOPED_IMPL_RUN_ID=""
  SCOPED_IMPL_RUN_CONCLUSION=""
  SCOPED_IMPL_RUN_TOTAL=0
  SCOPED_IMPL_ACTIVE_ID=""
  while [ "$scoped_impl_page" -le "$SCOPED_RUN_LOOKUP_MAX_PAGES" ]; do
    scoped_impl_json=$(gh_api_safe_print "repos/${TEST_REPO}/actions/runs?per_page=100&page=${scoped_impl_page}&created=>${IMPL_CREATED_AFTER}") || return 1
    scoped_impl_summary=$(printf '%s' "$scoped_impl_json" | jq -sce --arg title "$ISSUE_TITLE" '
      if length != 1 or (.[0].workflow_runs | type) != "array" or (.[0].workflow_runs | length) > 100 then error("invalid runs page") else .[0].workflow_runs end
      | {count: length, matches: [.[] | select((.name | type) == "string" and (.name | test("Implement"; "i"))) | select(.display_title == $title) | select(.conclusion != "skipped")]}
      | if all(.matches[]; (.id | type == "number" and . > 0 and floor == .) and
          (.status | type == "string" and IN("queued", "in_progress", "completed", "requested", "waiting", "pending")) and
          (if .status == "completed" then (.conclusion | IN("success", "failure", "cancelled", "timed_out", "action_required", "neutral", "stale", "startup_failure")) else .conclusion == null end))
        then . else error("invalid matching Implement run") end
    ' 2>/dev/null) || return 1
    scoped_impl_count=$(printf '%s' "$scoped_impl_summary" | jq -r '.count')
    scoped_impl_matches=$(printf '%s' "$scoped_impl_summary" | jq -r '.matches | length')
    SCOPED_IMPL_RUN_TOTAL=$((SCOPED_IMPL_RUN_TOTAL + scoped_impl_matches))
    if [ -z "$SCOPED_IMPL_RUN_ID" ] && [ "$scoped_impl_matches" -gt 0 ]; then
      SCOPED_IMPL_RUN_ID=$(printf '%s' "$scoped_impl_summary" | jq -r '.matches[0].id')
      SCOPED_IMPL_RUN_CONCLUSION=$(printf '%s' "$scoped_impl_summary" | jq -r '.matches[0].conclusion // "unknown"')
    fi
    SCOPED_IMPL_ACTIVE_ID=$(printf '%s' "$scoped_impl_summary" | jq -r '[.matches[] | select(.status != "completed")] | first | .id // empty')
    if [ -n "$SCOPED_IMPL_ACTIVE_ID" ]; then
      return 2
    fi
    if [ "$scoped_impl_count" -lt 100 ]; then
      [ "$SCOPED_IMPL_RUN_TOTAL" -gt 0 ] || return 1
      return 0
    fi
    scoped_impl_page=$((scoped_impl_page + 1))
  done
  SCOPED_IMPL_CAPPED=1
  return 1
}

# Same rules as wait-plan's latest_scoped_run_field (issue #4723): only
# runs whose display_title is OUR issue title count, so a parallel smoke
# job's Implement run is never taken, and the lookup walks pages of the
# created=> window (at most SCOPED_RUN_LOOKUP_MAX_PAGES, GitHub's
# 1,000-result ceiling), stopping at the first page with a match or a
# short page. Run 36504041362 found no Implement run ID because ours sat
# at index 137 of the window when the PR appeared. A walk that read
# every page up to the cap is not retried.
SCOPED_RUN_LOOKUP_MAX_PAGES=10
capture_run_id() {
  local name_re="$1"
  local result=""
  local _attempt
  local scoped_lookup_rc=0
  for _attempt in 1 2 3 4 5; do
    scoped_lookup_rc=0
    result=$(find_latest_scoped_run_field "${TEST_REPO}" "${IMPL_CREATED_AFTER}" "${name_re}" "${ISSUE_TITLE:-}" "id" "${SCOPED_RUN_LOOKUP_MAX_PAGES}") || scoped_lookup_rc=$?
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

# Watched run URLs (#8248): ids already read, no API calls.
E2E_WATCHED_RUN_IDS=""
e2e_note_watched_run() {
  local -a ids=()
  local watched_id watched_seen=0 watched_rest=""
  [[ "${1:-}" =~ ^[0-9]+$ ]] || return 0
  # A repeat moves to the newest slot (no new line), so the cap never evicts a run still polled.
  for watched_id in ${E2E_WATCHED_RUN_IDS}; do
    if [ "$watched_id" = "$1" ]; then watched_seen=1; else watched_rest+=" $watched_id"; fi
  done
  read -r -a ids <<< "${watched_rest} $1"
  [ "${#ids[@]}" -le 5 ] || ids=("${ids[@]: -5}")
  E2E_WATCHED_RUN_IDS="${ids[*]}"
  [ "$watched_seen" = 1 ] || echo "  ↳ Watching ${2:-} run $1: https://github.com/${TEST_REPO}/actions/runs/$1"
}
e2e_watched_run_urls() {
  local id urls=""
  for id in ${E2E_WATCHED_RUN_IDS}; do urls+=" https://github.com/${TEST_REPO}/actions/runs/${id}"; done
  [ -z "$urls" ] || printf ' (watched runs:%s)' "$urls"
}

# Progress counter (issue #7968). Counts only THIS issue's non-skipped
# Implement runs, with the selection and validation rules of
# scoped_implement_runs_complete, walking pages of the created=>
# window up to SCOPED_RUN_LOOKUP_MAX_PAGES and stopping at the first
# page with a match or a short page. Run 39926633796 read one
# unscoped 50-run page, never saw its Implement run, and timed out
# instead of reporting implement_failed. An unreadable or malformed
# page leaves the totals at 0 / unknown, as the old fallback did.
scoped_implement_progress_counts() {
  local progress_page=1
  local progress_json=""
  local progress_summary=""
  local progress_count=0
  local progress_page_matches=0
  local progress_matches="[]"
  IMPL_RUN_TOTAL="0"; IMPL_RUN_IN_PROGRESS="0"; IMPL_RUN_STATUS="unknown"; IMPL_RUN_ID_LATEST=""; IMPL_RUN_CONCLUSION_LATEST="unknown"; IMPL_RUN_ID_WORKING=""
  while [ "$progress_page" -le "$SCOPED_RUN_LOOKUP_MAX_PAGES" ]; do
    progress_json=$(gh_api_safe_print "repos/${TEST_REPO}/actions/runs?per_page=100&page=${progress_page}&created=>${IMPL_CREATED_AFTER}") || return 1
    progress_summary=$(printf '%s' "$progress_json" | jq -sce --arg title "$ISSUE_TITLE" '
      if length != 1 or (.[0].workflow_runs | type) != "array" or (.[0].workflow_runs | length) > 100 then error("invalid runs page") else .[0].workflow_runs end
      | {count: length, matches: [.[] | select((.name | type) == "string" and (.name | test("Implement"; "i"))) | select(.display_title == $title) | select(.conclusion != "skipped")]}
      | if all(.matches[]; (.id | type == "number" and . > 0 and floor == .) and
          (.status | type == "string" and IN("queued", "in_progress", "completed", "requested", "waiting", "pending")) and
          (if .status == "completed" then (.conclusion | IN("success", "failure", "cancelled", "timed_out", "action_required", "neutral", "stale", "startup_failure")) else .conclusion == null end))
        then . else error("invalid matching Implement run") end
    ' 2>/dev/null) || return 1
    progress_count=$(printf '%s' "$progress_summary" | jq -r '.count') || return 1
    progress_page_matches=$(printf '%s' "$progress_summary" | jq -r '.matches | length') || return 1
    if [ "$progress_page_matches" -gt 0 ]; then
      progress_matches=$(printf '%s' "$progress_summary" | jq -c '.matches') || return 1
      break
    fi
    if [ "$progress_count" -lt 100 ]; then
      break
    fi
    progress_page=$((progress_page + 1))
  done
  IMPL_RUN_TOTAL=$(printf '%s' "$progress_matches" | jq -r 'length') || IMPL_RUN_TOTAL="0"
  IMPL_RUN_IN_PROGRESS=$(printf '%s' "$progress_matches" | jq -r '[.[] | select(.status != "completed")] | length') || IMPL_RUN_IN_PROGRESS="0"
  IMPL_RUN_STATUS=$(printf '%s' "$progress_matches" | jq -r 'sort_by(.created_at) | last | .status // "unknown"') || IMPL_RUN_STATUS="unknown"
  IMPL_RUN_ID_LATEST=$(printf '%s' "$progress_matches" | jq -r 'sort_by(.created_at) | last | .id // empty') || IMPL_RUN_ID_LATEST=""
  # Watch the newest in_progress run: a peer held pending by the
  # ai-implement-<repo>-<issue> concurrency group has no jobs and hid
  # the working run's steps (run 40608957733, issue #8241).
  IMPL_RUN_ID_WORKING=$(printf '%s' "$progress_matches" | jq -r '[.[] | select(.status == "in_progress")] | sort_by(.created_at) | last | .id // empty') || IMPL_RUN_ID_WORKING=""
  # The matching page held only a pending/queued run and was full, so
  # the older in_progress run may sit on a later page. Look for it
  # there (bounded by the page cap); counts stay from the first page,
  # and a failed read keeps the latest-run fallback.
  if [ -z "$IMPL_RUN_ID_WORKING" ] && [ "$IMPL_RUN_IN_PROGRESS" != "0" ] && [ "$progress_count" -ge 100 ]; then
    local working_page=$((progress_page + 1))
    local working_json=""
    local working_found=""
    while [ "$working_page" -le "$SCOPED_RUN_LOOKUP_MAX_PAGES" ]; do
      working_json=$(gh_api_safe_print "repos/${TEST_REPO}/actions/runs?per_page=100&page=${working_page}&created=>${IMPL_CREATED_AFTER}") || break
      working_found=$(printf '%s' "$working_json" | jq -sre --arg title "$ISSUE_TITLE" '
        if length != 1 or (.[0].workflow_runs | type) != "array" then error("invalid runs page") else .[0].workflow_runs end
        | {count: length, id: ([.[] | select((.name | type) == "string" and (.name | test("Implement"; "i"))) | select(.display_title == $title) | select(.status == "in_progress") | select(.id | type == "number" and . > 0 and floor == .)] | sort_by(.created_at) | last | .id // "")}
        | "\(.count) \(.id)"
      ' 2>/dev/null) || break
      if [ -n "${working_found#* }" ]; then
        IMPL_RUN_ID_WORKING="${working_found#* }"
        break
      fi
      if [ "${working_found%% *}" -lt 100 ]; then
        break
      fi
      working_page=$((working_page + 1))
    done
  fi
  if [ -z "$IMPL_RUN_ID_WORKING" ]; then IMPL_RUN_ID_WORKING="$IMPL_RUN_ID_LATEST"; fi
  IMPL_RUN_CONCLUSION_LATEST=$(printf '%s' "$progress_matches" | jq -r 'sort_by(.created_at) | last | .conclusion // "unknown"') || IMPL_RUN_CONCLUSION_LATEST="unknown"
  return 0
}

# Issue #8376 (run 40876853022): on the stall exit only, log why the
# scoped Implement run made no progress. Fail-open: called in a
# subshell after status=timeout is written. API strings go through
# tojson and every line starts with "stall-diag", so no workflow command.
# API audit: the paged window reads (scoped_implement_progress_counts)
# carry no by-ID run/jobs detail and no repo-wide in-progress list;
# these four reads run once, on the stall exit only.
log_implement_stall_diagnostics() {
  set +e
  local stall_diag_id="${IMPL_RUN_ID_LATEST:-}" stall_diag_json="" stall_diag_out="" stall_diag_status="${IMPL_RUN_STATUS:-}"
  local stall_diag_defs='def s: (if type == "string" then .[:120] else . end) | tojson;'
  local stall_diag_runs='def runs($k): if (.workflow_runs | type) != "array" then error("bad") else [.workflow_runs[] | select((.name | type) == "string" and (.name | test("Implement"; "i")) and (.id | tostring) != $id) | select($k == "in-progress-run" or .status != "completed")] | if length == 0 then "  stall-diag \($k): none" else (.[:20][] | "  stall-diag \($k): id=\(.id | s) title_matches=\(.display_title == $title) title=\(.display_title | s) status=\(.status | s) event=\(.event | s) created_at=\(.created_at | s) run_started_at=\(.run_started_at | s)"), (if length > 20 then "  stall-diag \($k): truncated, \(length - 20) more" else empty end) end end;'
  echo "Implement stall diagnostics (cause unverified; may be environmental): window created>${IMPL_CREATED_AFTER:-}"
  if [[ "$stall_diag_id" =~ ^[0-9]+$ ]]; then
    stall_diag_json=$(timeout 30 gh api "repos/${TEST_REPO}/actions/runs/${stall_diag_id}" 2>/dev/null || true)
    stall_diag_out=$(printf '%s' "$stall_diag_json" | jq -r --argjson id "$stall_diag_id" "$stall_diag_defs"' if type == "object" and .id == $id then "  stall-diag latest-run: id=\(.id) name=\(.name | s) event=\(.event | s) status=\(.status | s) conclusion=\(.conclusion | s) created_at=\(.created_at | s) run_started_at=\(.run_started_at | s) updated_at=\(.updated_at | s) run_attempt=\(.run_attempt | s)" else empty end' 2>/dev/null)
    echo "${stall_diag_out:-  stall-diag latest-run: unavailable}"
    # Prefer the fresh status over the 30s-cached one for the warning.
    stall_diag_out=$(printf '%s' "$stall_diag_json" | jq -r --argjson id "$stall_diag_id" 'if type == "object" and .id == $id and (.status | type) == "string" then .status else empty end' 2>/dev/null)
    stall_diag_status="${stall_diag_out:-$stall_diag_status}"
    stall_diag_json=$(timeout 30 gh api "repos/${TEST_REPO}/actions/runs/${stall_diag_id}/jobs?per_page=30" 2>/dev/null || true)
    stall_diag_out=$(printf '%s' "$stall_diag_json" | jq -r "$stall_diag_defs"' if (.jobs | type) != "array" then error("bad") elif (.jobs | length) == 0 then "  stall-diag jobs: none" else .jobs[:30][] | "  stall-diag job: name=\(.name | s) status=\(.status | s) conclusion=\(.conclusion | s) started_at=\(.started_at | s) runner=\(.runner_name | s) step=\([.steps[]? | select(.status == "in_progress")] | last | .name // null | s)" end' 2>/dev/null)
    echo "${stall_diag_out:-  stall-diag jobs: unavailable}"
  else
    stall_diag_id=""
    echo "  stall-diag latest-run: none (no scoped Implement run in window)"
  fi
  stall_diag_json=$(timeout 30 gh api "repos/${TEST_REPO}/actions/runs?per_page=100&created=>${IMPL_CREATED_AFTER:-}" 2>/dev/null || true)
  stall_diag_out=$(printf '%s' "$stall_diag_json" | jq -r --arg id "$stall_diag_id" --arg title "${ISSUE_TITLE:-}" "$stall_diag_defs$stall_diag_runs"' runs("window-run")' 2>/dev/null)
  echo "${stall_diag_out:-  stall-diag window-run: unavailable}"
  # One page of 100 runs only: say so when it is full, so "none" is not read as absence.
  if printf '%s' "$stall_diag_json" | jq -e '(.workflow_runs | type) == "array" and (.workflow_runs | length) >= 100' >/dev/null 2>&1; then
    echo "  stall-diag window-run: note: only the newest 100 runs in the window were read"
  fi
  stall_diag_json=$(timeout 30 gh api "repos/${TEST_REPO}/actions/runs?status=in_progress&per_page=100" 2>/dev/null || true)
  stall_diag_out=$(printf '%s' "$stall_diag_json" | jq -r --arg id "$stall_diag_id" --arg title "${ISSUE_TITLE:-}" "$stall_diag_defs$stall_diag_runs"' runs("in-progress-run")' 2>/dev/null)
  echo "${stall_diag_out:-  stall-diag in-progress-run: unavailable}"
  if [[ ",${IMPL_PREV_LABELS:-}," == *",ai:implementing,"* ]] && [[ "$stall_diag_status" =~ ^(pending|queued|waiting|requested)$ ]]; then
    echo "::warning::Issue #${ISSUE_NUMBER} carries ai:implementing but its latest scoped Implement run ${stall_diag_id:-unknown} is still ${stall_diag_status} at the stall — the run never started; see the stall-diag lines for a concurrency holder (cause unverified, may be environmental)"
  fi
}

# Job-deadline ceiling (#11080). Validate prerequisites sets
# E2E_IMPLEMENT_DEADLINE_EPOCH so this wait (pre-push gate extension
# included) leaves the serial budget of every later phase plus the
# finalization reserve; missing or not a number leaves the ceiling off.
IMPL_WAIT_STARTED_EPOCH=$(date +%s)
IMPL_WAIT_DEADLINE_EPOCH=""
if [[ "${E2E_IMPLEMENT_DEADLINE_EPOCH:-}" =~ ^[1-9][0-9]*$ ]]; then
  IMPL_WAIT_DEADLINE_EPOCH="${E2E_IMPLEMENT_DEADLINE_EPOCH}"
  echo "E2E_PHASE_DEADLINE phase=implement outcome=armed deadline=${IMPL_WAIT_DEADLINE_EPOCH} remaining_seconds=$((IMPL_WAIT_DEADLINE_EPOCH - IMPL_WAIT_STARTED_EPOCH))"
fi
implement_wait_deadline_reached_exit() {
  [ -n "$IMPL_WAIT_DEADLINE_EPOCH" ] || return 0
  local impl_deadline_now impl_deadline_run_id
  impl_deadline_now=$(date +%s)
  [ "$impl_deadline_now" -ge "$IMPL_WAIT_DEADLINE_EPOCH" ] || return 0
  impl_deadline_run_id="${IMPL_RUN_ID_LATEST:-}"
  [[ "$impl_deadline_run_id" =~ ^[0-9]+$ ]] || impl_deadline_run_id="unknown"
  echo "::error::Implement wait reached its job-deadline ceiling after $(( (impl_deadline_now - IMPL_WAIT_STARTED_EPOCH) / 60 )) minutes; the later phases' budgets would not fit in the remaining job time$(e2e_watched_run_urls)"
  echo "E2E_PHASE_DEADLINE phase=implement outcome=reached waited_seconds=$((impl_deadline_now - IMPL_WAIT_STARTED_EPOCH)) deadline=${IMPL_WAIT_DEADLINE_EPOCH} run=${impl_deadline_run_id}"
  echo "status=timeout" >> "$GITHUB_OUTPUT"
  echo "deadline_reached=true" >> "$GITHUB_OUTPUT"
  ( log_implement_stall_diagnostics ) || echo "  stall-diag: diagnostics failed (ignored)"
  exit 1
}

IMPL_PREV_LABELS=""
# The counter can read up to SCOPED_RUN_LOOKUP_MAX_PAGES pages, so it
# re-reads at most every 30s and the last counts are reused in between.
IMPL_PROGRESS_NEXT_READ=0
while true; do
  NOW=$(date +%s)
  IDLE=$((NOW - LAST_ACTIVITY))

  # Search for PRs that reference this issue
  # The implement workflow creates branch ai/issue-<N>
  PR_NUMBER=$(gh_api_safe_print "repos/${TEST_REPO}/pulls?state=open&head=${TEST_REPO%%/*}:ai/issue-${ISSUE_NUMBER}&per_page=1" \
    --jq '.[0].number // empty' || echo "")

  # If rate-limited, skip this cycle (don't corrupt state)
  if [ "$RATE_LIMIT_BACKOFF" -gt 0 ] && [ -z "$PR_NUMBER" ]; then
    implement_wait_deadline_reached_exit
    sleep "$POLL_INTERVAL"
    continue
  fi

  if [ -n "$PR_NUMBER" ]; then
    echo "✓ Implementation PR #${PR_NUMBER} created"
    IMPL_RUN_ID=$(capture_run_id "Implement")
    require_scoped_run_id "$IMPL_RUN_ID" "Implement"
    echo "run_id=${IMPL_RUN_ID}" >> "$GITHUB_OUTPUT"
    echo "pr_number=${PR_NUMBER}" >> "$GITHUB_OUTPUT"
    echo "status=success" >> "$GITHUB_OUTPUT"
    exit 0
  fi

  # Track labels and implement workflow run status for activity detection
  LABELS=$(gh_api_safe_print "repos/${TEST_REPO}/issues/${ISSUE_NUMBER}" \
    --jq '[.labels[].name] | join(",")' || echo "")

  # Name the run when the issue goes back to awaiting approval, so a
  # skipped or failed implement run is visible in this log.
  IMPL_RETURNED_TO_APPROVAL=false
  if [[ ",${IMPL_PREV_LABELS}," == *",ai:implementing,"* ]] && [[ ",${LABELS}," == *",ai:awaiting-approval,"* ]] && [[ ",${LABELS}," != *",ai:implementing,"* ]]; then
    IMPL_RETURNED_TO_APPROVAL=true
  fi

  # Count this issue's Implement runs across pages (issue #7968). The
  # return to awaiting approval forces a fresh read, so its log line
  # does not print counts cached up to 30s earlier.
  if [ "$IMPL_RETURNED_TO_APPROVAL" = true ] || [ "$NOW" -ge "$IMPL_PROGRESS_NEXT_READ" ]; then
    IMPL_PROGRESS_NEXT_READ=$((NOW + 30))
    if ! scoped_implement_progress_counts; then
      IMPL_RUN_TOTAL="0"; IMPL_RUN_IN_PROGRESS="0"; IMPL_RUN_STATUS="unknown"; IMPL_RUN_ID_LATEST=""; IMPL_RUN_CONCLUSION_LATEST="unknown"; IMPL_RUN_ID_WORKING=""
    fi
  fi

  e2e_note_watched_run "${IMPL_RUN_ID_LATEST:-}" Implement
  e2e_note_watched_run "${IMPL_RUN_ID_WORKING:-}" Implement

  if [ "$IMPL_RETURNED_TO_APPROVAL" = true ]; then
    echo "  ↩ Issue #${ISSUE_NUMBER} returned to ai:awaiting-approval — latest scoped Implement run: id=${IMPL_RUN_ID_LATEST:-unknown} status=${IMPL_RUN_STATUS} conclusion=${IMPL_RUN_CONCLUSION_LATEST}"
  fi
  # A failed label read returns "" and must not erase the last observation.
  if [ -n "$LABELS" ]; then
    IMPL_PREV_LABELS="$LABELS"
  fi

  # Claude pool at capacity: the phase paused (#7370); fail fast with its own status (#8217).
  if [[ ",${LABELS}," == *",ai:claude-capacity-wait,"* ]]; then
    echo "::error::Implement phase paused — Claude pool at capacity (ai:claude-capacity-wait); release gate cannot complete until capacity returns"
    echo "status=claude_capacity" >> "$GITHUB_OUTPUT"
    exit 1
  fi

  # Checked after the success and capacity exits, so a PR or capacity
  # pause first seen on the deadline's poll keeps its own status (#11080).
  implement_wait_deadline_reached_exit

  # ── Adaptive signals: step name + commit count ──
  IMPL_STEP_NAME=""
  if [ -n "$IMPL_RUN_ID_WORKING" ]; then
    IMPL_STEP_NAME=$(gh_api_safe_print "repos/${TEST_REPO}/actions/runs/${IMPL_RUN_ID_WORKING}/jobs?per_page=10" \
      --jq '[.jobs[].steps[] | select(.status == "in_progress")] | last | .name // ""' || echo "")
  fi

  IMPL_BRANCH="ai/issue-${ISSUE_NUMBER}"
  COMMIT_COUNT=$(gh_api_safe_print "repos/${TEST_REPO}/commits?sha=${IMPL_BRANCH}&per_page=1" \
    --jq '.[0].sha // ""' || echo "")

  CUR_STATE="labels=${LABELS};impl_run=${IMPL_RUN_STATUS};total=${IMPL_RUN_TOTAL};active=${IMPL_RUN_IN_PROGRESS};step=${IMPL_STEP_NAME};head=${COMMIT_COUNT};working=${IMPL_RUN_ID_WORKING}"

  # Reset inactivity timer on any state change
  if [ "$CUR_STATE" != "$PREV_STATE" ]; then
    if [ -n "$PREV_STATE" ]; then
      echo "  ↻ Activity detected (state changed) — resetting inactivity timer"
    fi
    LAST_ACTIVITY=$NOW
    IDLE=0
    # Issue #10924 review: real activity closes any open runner-wait stretch.
    E2E_RW_LAST_WAITING_AT=0
    PREV_STATE="$CUR_STATE"
  fi

  # Detect implement workflow failure — only if THIS issue's runs have completed
  # AND enough time has elapsed for the real implement workflow to start.
  # Without the grace period, stale completed runs (e.g. from
  # AUTO_IMPLEMENT_ON_CLEAR_PLAN auto-approval during the plan phase)
  # cause a false failure before the /approved-triggered run starts.
  ELAPSED_SECS=$((NOW - PHASE_START))
  if [ "$IMPL_RUN_TOTAL" -gt 0 ] && [ "$IMPL_RUN_IN_PROGRESS" -eq 0 ] && [ "$ELAPSED_SECS" -ge "$MIN_GRACE_SECONDS" ]; then
    # A known active run is cheaper to check by ID than walking the
    # repository-wide run list again. On completion, scan for peers.
    if [ -n "$SCOPED_IMPL_ACTIVE_ID" ] && [ "$NOW" -ge "$SCOPED_IMPL_NEXT_WALK" ]; then
      SCOPED_IMPL_ACTIVE_JSON=$(gh_api_safe_print "repos/${TEST_REPO}/actions/runs/${SCOPED_IMPL_ACTIVE_ID}") || SCOPED_IMPL_ACTIVE_JSON=""
      if printf '%s' "$SCOPED_IMPL_ACTIVE_JSON" | jq -se --arg title "$ISSUE_TITLE" --argjson id "$SCOPED_IMPL_ACTIVE_ID" '
        length == 1 and (.[0].id == $id) and (.[0].display_title == $title) and
        (.[0].name | type == "string" and test("Implement"; "i")) and
        (.[0].status | IN("queued", "in_progress", "requested", "waiting", "pending"))
      ' >/dev/null 2>&1; then
        SCOPED_IMPL_NEXT_WALK=0
      elif printf '%s' "$SCOPED_IMPL_ACTIVE_JSON" | jq -se --argjson id "$SCOPED_IMPL_ACTIVE_ID" 'length == 1 and .[0].id == $id and .[0].status == "completed"' >/dev/null 2>&1; then
        SCOPED_IMPL_ACTIVE_ID=""
        SCOPED_IMPL_NEXT_WALK=0
      else
        # An unreadable or malformed by-ID response is not proof of completion.
        SCOPED_IMPL_ACTIVE_ID=""
        SCOPED_IMPL_NEXT_WALK=$((NOW + 120))
      fi
    fi
    if [ -z "$SCOPED_IMPL_ACTIVE_ID" ] && [ "$SCOPED_IMPL_CAPPED" -eq 0 ] && [ "$NOW" -ge "$SCOPED_IMPL_NEXT_WALK" ]; then
      SCOPED_IMPL_NEXT_WALK=$((NOW + 120))
      if scoped_implement_runs_complete; then
        # Keep the existing PR recheck and confirm the run list again
        # after it: a newly indexed active run must not be missed.
        sleep "$POLL_INTERVAL"
        PR_RECHECK=$(gh_api_retry "repos/${TEST_REPO}/pulls?state=open&head=${TEST_REPO%%/*}:ai/issue-${ISSUE_NUMBER}&per_page=1" \
          --jq '.[0].number // empty' 2>/dev/null) || PR_RECHECK=""
        if [ -n "$PR_RECHECK" ]; then
          continue
        fi
        if scoped_implement_runs_complete; then
          e2e_note_watched_run "${SCOPED_IMPL_RUN_ID:-}" Implement
          echo "::error::All ${SCOPED_IMPL_RUN_TOTAL} implement workflow run(s) completed but no PR was created (issue run_id=${SCOPED_IMPL_RUN_ID} conclusion=${SCOPED_IMPL_RUN_CONCLUSION})$(e2e_watched_run_urls)"
          echo "status=implement_failed" >> "$GITHUB_OUTPUT"
          exit 1
        fi
        if [ -n "$SCOPED_IMPL_ACTIVE_ID" ]; then
          SCOPED_IMPL_NEXT_WALK=0
        fi
      elif [ -n "$SCOPED_IMPL_ACTIVE_ID" ]; then
        SCOPED_IMPL_NEXT_WALK=0
      fi
    fi
  elif [ "$IMPL_RUN_TOTAL" -gt 0 ] && [ "$IMPL_RUN_IN_PROGRESS" -eq 0 ] && [ "$ELAPSED_SECS" -lt "$MIN_GRACE_SECONDS" ]; then
    echo "  ⏳ All ${IMPL_RUN_TOTAL} implement run(s) completed but grace period active (${ELAPSED_SECS}s/${MIN_GRACE_SECONDS}s) — waiting for /approved-triggered run to start"
  fi

  e2e_note_watched_run "${SCOPED_IMPL_RUN_ID:-}" Implement
  e2e_note_watched_run "${SCOPED_IMPL_ACTIVE_ID:-}" Implement

  # Issue #10924: a watched run waiting for a hosted runner is not
  # inactivity (e2e_runner_wait_probe in comprehensive_test_and_release_gh_api.sh,
  # throttled to one probe per 60 s while idle). On the runner-wait cap the
  # step passes and the RUNNER_WAIT_ONLY: marker step after it fails the job.
  if [ "$IDLE" -ge 120 ] && declare -F e2e_runner_wait_probe_due >/dev/null && e2e_runner_wait_probe_due "$NOW"; then
    IMPL_RW_RUN_ID="${IMPL_RUN_ID_WORKING:-${IMPL_RUN_ID_LATEST:-}}"
    E2E_RW_PROBE_RC=0
    e2e_runner_wait_probe "$NOW" "${IMPL_RW_RUN_ID}" || E2E_RW_PROBE_RC=$?
    if [ "$E2E_RW_PROBE_RC" -eq 0 ]; then
      LAST_ACTIVITY=$NOW
      IDLE=0
    elif [ "$E2E_RW_PROBE_RC" -eq 3 ]; then
      e2e_runner_wait_finish implement "${IMPL_RW_RUN_ID}" runner_wait_cap
      exit 0
    fi
  fi

  # Inactivity timeout (extended while the pre-push gate step runs)
  EFFECTIVE_LIMIT=$INACTIVITY_LIMIT
  EFFECTIVE_LIMIT_MINUTES=$PHASE_TIMEOUT
  LIMIT_SUFFIX=""
  if [ "$IMPL_STEP_NAME" = "$PREPUSH_GATE_STEP_NAME" ] && [ "$PREPUSH_GATE_STALL_LIMIT" -gt "$INACTIVITY_LIMIT" ]; then
    EFFECTIVE_LIMIT=$PREPUSH_GATE_STALL_LIMIT
    EFFECTIVE_LIMIT_MINUTES=$PREPUSH_GATE_STEP_STALL_MINUTES
    LIMIT_SUFFIX=" (pre-push gate step: limit ${PREPUSH_GATE_STEP_STALL_MINUTES}m)"
  fi
  if [ "$IDLE" -ge "$EFFECTIVE_LIMIT" ]; then
    echo "::error::Implement phase stalled — no activity for ${EFFECTIVE_LIMIT_MINUTES} minutes${LIMIT_SUFFIX}$(e2e_watched_run_urls)"
    echo "status=timeout" >> "$GITHUB_OUTPUT"
    ( log_implement_stall_diagnostics ) || echo "  stall-diag: diagnostics failed (ignored)"
    exit 1
  fi

  REMAINING=$(( (EFFECTIVE_LIMIT - IDLE + 59) / 60 ))
  echo "  ... idle ${IDLE}s (timeout in ~${REMAINING}m) — impl_runs: ${IMPL_RUN_TOTAL} total, ${IMPL_RUN_IN_PROGRESS} active, latest: ${IMPL_RUN_STATUS}, labels: ${LABELS:-none}${LIMIT_SUFFIX}"
  sleep "$POLL_INTERVAL"
done
