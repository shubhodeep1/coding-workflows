#!/usr/bin/env bash
# shellcheck shell=bash
# Alt-model run lookups of the e2e-alt-model-test job in
# .github/workflows/test-and-mark-stable.yml (release gate run 45567683554,
# Refs #10303). Moved here verbatim from the run: bodies of the "Wait for
# clarify→plan→implement (alt-model)" and "Capture alt-model phase run ids"
# steps so the workflow stays under the 430,000-byte ceiling of
# tests/test_test_and_mark_stable_step_scripts_contract.py (50,000 bytes
# below the 480,000-byte guard). The steps keep their names, ids and env and
# source this file from the job's checkout; a missing file skips the
# lookups (fail open), so the step results and exit codes are unchanged.
# Sourcing only defines functions and the run-list cache state.

# Timeout diagnosis (release gate run 45567683554, Refs #10303): say
# whether implement for this issue was queued, skipped or never
# created. A bounded read (at most 3 pages), fail open; the exit
# code is unchanged.
# The reusable implement.yml has no runs of its own in this repo (the
# work runs under internal-implement.yml), so match on the issue title.
# Called by the wait step after its deadline passes.
alt_model_implement_diagnosis() {
  ALT_DIAG_TITLE="[E2E Smoke Test alt-model] update canary (run ${GITHUB_RUN_ID})"
  ALT_DIAG_PRE=0
  if [[ "${PRE_IMPLEMENT:-}" =~ ^[0-9]+$ ]]; then
    ALT_DIAG_PRE="${PRE_IMPLEMENT}"
  fi
  ALT_DIAG_QUERY="repos/${TEST_REPO}/actions/runs?per_page=100"
  if [[ "${ALT_ISSUE_CREATED_EPOCH:-}" =~ ^[0-9]+$ ]]; then
    ALT_DIAG_SINCE=$(date -u -d "@${ALT_ISSUE_CREATED_EPOCH}" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null) || ALT_DIAG_SINCE=""
    if [[ "${ALT_DIAG_SINCE}" =~ ^[0-9TZ:-]+$ ]]; then
      ALT_DIAG_QUERY="${ALT_DIAG_QUERY}&created=>${ALT_DIAG_SINCE}"
    fi
  fi
  ALT_DIAG_OK=0
  ALT_DIAG_LINES=""
  # Up to 3 pages of 100 (newest first); a failed page ends the read
  # and keeps the pages already read. Pages are trimmed to the fields
  # the filter below reads.
  ALT_DIAG_ACC=""
  ALT_DIAG_PAGE=1
  # 1 when a page failed after earlier pages were read (partial read).
  ALT_DIAG_PARTIAL=0
  while [ "${ALT_DIAG_PAGE}" -le 3 ]; do
    ALT_DIAG_PAGE_JSON=$(timeout 20 gh api "${ALT_DIAG_QUERY}&page=${ALT_DIAG_PAGE}" 2>/dev/null) || { ALT_DIAG_PARTIAL=1; break; }
    ALT_DIAG_PAGE_RUNS=$(printf '%s' "${ALT_DIAG_PAGE_JSON}" | jq -c 'if (.workflow_runs | type) == "array" then [.workflow_runs[] | {id, name, display_title, status, conclusion, event, created_at}] else error("invalid runs page") end' 2>/dev/null) || { ALT_DIAG_PARTIAL=1; break; }
    ALT_DIAG_ACC+="${ALT_DIAG_PAGE_RUNS}"$'\n'
    [ "$(printf '%s' "${ALT_DIAG_PAGE_RUNS}" | jq 'length' 2>/dev/null || echo 0)" -ge 100 ] || break
    ALT_DIAG_PAGE=$(( ALT_DIAG_PAGE + 1 ))
  done
  if [ -n "${ALT_DIAG_ACC}" ] \
      && ALT_DIAG_JSON=$(printf '%s' "${ALT_DIAG_ACC}" | jq -c -s '{workflow_runs: add}' 2>/dev/null) \
      && ALT_DIAG_LINES=$(printf '%s' "${ALT_DIAG_JSON}" | jq -r --arg t "${ALT_DIAG_TITLE}" --argjson pre "${ALT_DIAG_PRE}" '
        def tok: if type == "string" and test("^[a-z_]+$") then . else "invalid" end;
        if (.workflow_runs | type) != "array" then error("invalid runs page") else .workflow_runs end
        | [.[] | select((.name | type) == "string" and (.name | test("implement"; "i")))
               | select(.display_title == $t)
               | select((.id | type) == "number" and .id > $pre)]
        | sort_by(.id) | reverse | .[:10] | .[]
        | "\(.id) \(.status | tok) \((.conclusion // "none") | tok) \(.event | tok) \(.created_at | if type == "string" and test("^[0-9TZ:-]*$") then . else "" end)"
      ' 2>/dev/null); then
    ALT_DIAG_OK=1
  fi
  if [ "${ALT_DIAG_OK}" = "1" ]; then
    ALT_DIAG_FOUND=0
    ALT_DIAG_LINE_RE='^([0-9]+) ([a-z_]+) ([a-z_]+) ([a-z_]+) ([0-9TZ:-]*)$'
    while IFS= read -r ALT_DIAG_LINE; do
      [[ "${ALT_DIAG_LINE}" =~ ${ALT_DIAG_LINE_RE} ]] || continue
      ALT_DIAG_FOUND=1
      echo "::warning::Alt-model implement diagnosis: run #${BASH_REMATCH[1]} status=${BASH_REMATCH[2]} conclusion=${BASH_REMATCH[3]} event=${BASH_REMATCH[4]} created_at=${BASH_REMATCH[5]}"
    done <<< "${ALT_DIAG_LINES}"
    if [ "${ALT_DIAG_FOUND}" = "0" ] && [ "${ALT_DIAG_PARTIAL}" = "1" ]; then
      echo "::warning::Alt-model implement diagnosis: no implement run found for issue #${ISSUE_NUMBER} in the newest $(( (ALT_DIAG_PAGE - 1) * 100 )) runs read (partial read: page ${ALT_DIAG_PAGE} failed)"
    elif [ "${ALT_DIAG_FOUND}" = "0" ]; then
      # The page loop stops at a short page, so name the runs actually read.
      ALT_DIAG_READ_COUNT=$(printf '%s' "${ALT_DIAG_JSON}" | jq '.workflow_runs | length' 2>/dev/null) || ALT_DIAG_READ_COUNT=""
      [[ "${ALT_DIAG_READ_COUNT}" =~ ^[0-9]+$ ]] || ALT_DIAG_READ_COUNT="unknown"
      echo "::warning::Alt-model implement diagnosis: no implement run found for issue #${ISSUE_NUMBER} (never created, or outside the newest ${ALT_DIAG_READ_COUNT} runs read)"
    elif [ "${ALT_DIAG_PARTIAL}" = "1" ]; then
      # Runs above came from a partial read; older ones may be unread.
      echo "::warning::Alt-model implement diagnosis: runs above are from the newest $(( (ALT_DIAG_PAGE - 1) * 100 )) runs read (partial read: page ${ALT_DIAG_PAGE} failed)"
    fi
  else
    echo "::warning::Alt-model implement diagnosis: run lookup failed (state unknown)"
  fi
}

# Fallback for clarify/plan/implement (release gate run 45567683554,
# Refs #10303): in this repo the reusable clarify.yml, plan.yml and
# implement.yml have no runs of their own (the work runs under
# internal-*.yml), so their listings come back empty. On a miss,
# read the repo-wide run list once and match on this run's smoke
# issue title. Fail open: an unreadable list leaves the phase unset.
ALT_REPO_RUNS_JSON=""
ALT_REPO_RUNS_STATE="unread"
alt_repo_runs_load() {
  [ "${ALT_REPO_RUNS_STATE}" = "unread" ] || return 0
  ALT_REPO_RUNS_STATE="unavailable"
  local alt_query="repos/${TEST_REPO}/actions/runs?per_page=100"
  local alt_since=""
  if [[ "${ALT_ISSUE_CREATED_EPOCH:-}" =~ ^[0-9]+$ ]]; then
    alt_since=$(date -u -d "@${ALT_ISSUE_CREATED_EPOCH}" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null) || alt_since=""
    if [[ "${alt_since}" =~ ^[0-9TZ:-]+$ ]]; then
      alt_query="${alt_query}&created=>${alt_since}"
    fi
  fi
  # Up to 3 pages of 100 (newest first), so a busy window does not
  # push this issue's runs off page 1. Each page is trimmed to the
  # fields the matcher reads; a failed page ends the read and keeps
  # the pages already read.
  local alt_page=1 alt_page_json="" alt_page_runs="" alt_runs_acc="" alt_runs_partial=0
  while [ "${alt_page}" -le 3 ]; do
    alt_page_json=$(timeout 20 gh api "${alt_query}&page=${alt_page}" 2>/dev/null) || { alt_runs_partial=1; break; }
    alt_page_runs=$(printf '%s' "${alt_page_json}" | jq -c 'if (.workflow_runs | type) == "array" then [.workflow_runs[] | {id, name, display_title, status, conclusion, event, created_at}] else error("invalid runs page") end' 2>/dev/null) || { alt_runs_partial=1; break; }
    alt_runs_acc+="${alt_page_runs}"$'\n'
    [ "$(printf '%s' "${alt_page_runs}" | jq 'length' 2>/dev/null || echo 0)" -ge 100 ] || break
    alt_page=$(( alt_page + 1 ))
  done
  if [ -n "${alt_runs_acc}" ] \
      && ALT_REPO_RUNS_JSON=$(printf '%s' "${alt_runs_acc}" | jq -c -s '{workflow_runs: add}' 2>/dev/null); then
    ALT_REPO_RUNS_STATE="ok"
    if [ "${alt_runs_partial}" = "1" ]; then
      echo "  ⚠ alt-model repo-wide run list is partial (page ${alt_page} failed; matching on $(( (alt_page - 1) * 100 )) runs)"
    fi
  else
    ALT_REPO_RUNS_JSON=""
  fi
  return 0
}

# Only with a real baseline and the issue-creation epoch: a re-run
# attempt reuses the title, and the baseline is often a synthetic
# 0 (the reusable workflow has no runs), so the epoch's
# `created=>` filter is the bound that excludes earlier attempts.
# Called by the capture step for each phase; reads and sets the loop's
# WF, PRE, NEW_ID and ALT_MATCH_SOURCE.
alt_model_repo_wide_match() {
  ALT_SMOKE_TITLE="[E2E Smoke Test alt-model] update canary (run ${GITHUB_RUN_ID})"
  case "${WF}" in
    clarify) ALT_RAW_PRE="${PRE_CLARIFY:-}" ;;
    plan) ALT_RAW_PRE="${PRE_PLAN:-}" ;;
    implement) ALT_RAW_PRE="${PRE_IMPLEMENT:-}" ;;
    *) ALT_RAW_PRE="" ;;
  esac
  if [ -z "${NEW_ID}" ] && [[ "${ALT_RAW_PRE}" =~ ^[0-9]+$ ]] && [[ "${ALT_ISSUE_CREATED_EPOCH:-}" =~ ^[0-9]+$ ]]; then
    alt_repo_runs_load
    if [ "${ALT_REPO_RUNS_STATE}" = "ok" ]; then
      NEW_ID=$(printf '%s' "${ALT_REPO_RUNS_JSON}" | jq -r --arg t "${ALT_SMOKE_TITLE}" --arg wf "${WF}" --argjson pre "${PRE}" '
        [.workflow_runs[]
          | select((.name | type) == "string")
          | select(if $wf == "clarify" then ((.name | test("clarify"; "i")) and (.name | test("respond"; "i") | not))
                   elif $wf == "plan" then (.name | test("(^|[^a-z])plan([^a-z]|$)"; "i"))
                   else (.name | test("implement"; "i")) end)
          | select(.display_title == $t)
          | select((.id | type) == "number" and .id > $pre)
          | select(.conclusion != "skipped")]
        | sort_by(.created_at) | last | .id // empty
      ' 2>/dev/null) || NEW_ID=""
      [[ "${NEW_ID}" =~ ^[0-9]+$ ]] || NEW_ID=""
      [ -z "${NEW_ID}" ] || ALT_MATCH_SOURCE=" (repo-wide title match)"
    fi
  fi
}

# Runner-wait-aware alt-model budget (issue #10924). Called by the "Wait for
# clarify→plan→implement (alt-model)" step when its DEADLINE passes. Time this
# issue's clarify, plan and implement runs waited for a runner does not count
# against the 4500 s budget, up to ALT_MODEL_MAX_RUNNER_WAIT_SECS (default
# 5400, at most 5400, 0 turns the extension off). Re-reads the repo-wide run
# list (alt_repo_runs_load, same name/title filter as alt_model_repo_wide_match)
# and reads the jobs of at most ALT_RUNNER_WAIT_MAX_RUNS (default 5) started
# runs once each (cached). A started run's wait runs from its first-started
# job's created_at to that job's started_at, so a run-level concurrency hold
# is not counted; a run whose jobs wait on a hold counts 0. The wait of a
# phase is the longest wait of its runs, so implement runs queued side by
# side are not counted twice.
#   queued now: returns 3 when the total reached the cap (with
#     DISPATCH_WATCH_STOP_RELEASE_GATE=true it asks the gate to stop itself),
#     else sets DEADLINE to min(now + 300, the time the cap is reached), 0;
#   nothing queued: DEADLINE = ALT_WAIT_BASE_STARTED_AT + 4500 + min(total,
#     cap); 0 when that is later than now, else 1;
#   a read failure: 1 (fail open: the step times out as before).
# Log line (stable prefix): ALT_MODEL_WAIT outcome=extended|started_budget|
# budget_spent|runner_wait_cap|fail_open ...; ALT_RW_TOTAL_SECS keeps the total.
ALT_RW_TOTAL_SECS=0
declare -A ALT_RW_STARTED_WAIT=()
alt_model_wait_extend() {
  local alt_rw_now alt_rw_cap="${ALT_MODEL_MAX_RUNNER_WAIT_SECS:-5400}" alt_rw_base="${ALT_WAIT_BASE_STARTED_AT:-}"
  local alt_rw_max_runs="${ALT_RUNNER_WAIT_MAX_RUNS:-5}" alt_rw_title alt_rw_lines="" alt_rw_line=""
  local alt_rw_id="" alt_rw_phase="" alt_rw_status="" alt_rw_created="" alt_rw_created_epoch=0 alt_rw_wait=0
  local alt_rw_jobs="" alt_rw_first_start="" alt_rw_start_epoch=0 alt_rw_jobs_reads=0 alt_rw_queued_id="" alt_rw_total=0
  local alt_rw_new_deadline=0 alt_rw_cap_at=0 alt_rw_counted alt_rw_job_created_epoch=0
  local -A alt_rw_phase_wait=()
  alt_rw_now=$(date +%s)
  [[ "${alt_rw_cap}" =~ ^[0-9]{1,6}$ ]] || alt_rw_cap=5400
  alt_rw_cap=$((10#${alt_rw_cap}))
  [ "${alt_rw_cap}" -le 5400 ] || alt_rw_cap=5400
  [[ "${alt_rw_max_runs}" =~ ^[0-9]{1,2}$ ]] || alt_rw_max_runs=5
  if [ "${alt_rw_cap}" -eq 0 ] || ! [[ "${alt_rw_base}" =~ ^[0-9]+$ ]]; then
    echo "ALT_MODEL_WAIT outcome=fail_open reason=off"
    return 1
  fi
  if ! [[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ ]]; then
    echo "ALT_MODEL_WAIT outcome=fail_open reason=no_run_id"
    return 1
  fi
  alt_rw_title="[E2E Smoke Test alt-model] update canary (run ${GITHUB_RUN_ID})"
  ALT_REPO_RUNS_STATE="unread"
  alt_repo_runs_load
  if [ "${ALT_REPO_RUNS_STATE}" != "ok" ]; then
    echo "ALT_MODEL_WAIT outcome=fail_open reason=runs_unreadable"
    return 1
  fi
  alt_rw_lines=$(printf '%s' "${ALT_REPO_RUNS_JSON}" | jq -r --arg t "${alt_rw_title}" '
    [.workflow_runs[]
      | select((.name | type) == "string" and .display_title == $t and .conclusion != "skipped")
      | select((.id | type) == "number" and .id > 0)
      | . + {phase: (if ((.name | test("clarify"; "i")) and (.name | test("respond"; "i") | not)) then "clarify"
                     elif (.name | test("(^|[^a-z])plan([^a-z]|$)"; "i")) then "plan"
                     elif (.name | test("implement"; "i")) then "implement" else "" end)}
      | select(.phase != "")]
    | sort_by(.id) | reverse | .[]
    | "\(.id) \(.phase) \((.status // "") | if test("^[a-z_]+$") then . else "unknown" end) \((.created_at // "") | if test("^[0-9TZ:-]+$") then . else "" end)"
  ' 2>/dev/null) || { echo "ALT_MODEL_WAIT outcome=fail_open reason=runs_unparsable"; return 1; }
  while IFS= read -r alt_rw_line; do
    [[ "${alt_rw_line}" =~ ^([0-9]+)\ (clarify|plan|implement)\ ([a-z_]+)\ ([0-9TZ:-]+)$ ]] || continue
    alt_rw_id="${BASH_REMATCH[1]}"; alt_rw_phase="${BASH_REMATCH[2]}"; alt_rw_status="${BASH_REMATCH[3]}"; alt_rw_created="${BASH_REMATCH[4]}"
    alt_rw_created_epoch=$(date -u -d "${alt_rw_created}" +%s 2>/dev/null) || continue
    alt_rw_wait=0
    case "${alt_rw_status}" in
      queued)
        alt_rw_wait=$(( alt_rw_now - alt_rw_created_epoch ))
        [ -n "${alt_rw_queued_id}" ] || alt_rw_queued_id="${alt_rw_id}"
        ;;
      in_progress|completed)
        if [ -n "${ALT_RW_STARTED_WAIT[${alt_rw_id}]:-}" ]; then
          alt_rw_wait="${ALT_RW_STARTED_WAIT[${alt_rw_id}]}"
        elif [ "${alt_rw_jobs_reads}" -lt "${alt_rw_max_runs}" ]; then
          alt_rw_jobs_reads=$(( alt_rw_jobs_reads + 1 ))
          # Rate-limit-aware read only (#10225): the step sources
          # scripts/gh_helpers.sh; load it here when it did not, and fail
          # open (the step times out as before) when it cannot be loaded.
          if ! declare -F gh_api_retry >/dev/null; then
            # shellcheck source=/dev/null
            { [ -f scripts/gh_helpers.sh ] && source scripts/gh_helpers.sh && declare -F gh_api_retry >/dev/null; } \
              || { echo "ALT_MODEL_WAIT outcome=fail_open reason=no_rate_limit_helper run=${alt_rw_id}"; return 1; }
          fi
          alt_rw_jobs=$(gh_api_retry "repos/${TEST_REPO}/actions/runs/${alt_rw_id}/jobs?per_page=100" 2>/dev/null) \
            || { echo "ALT_MODEL_WAIT outcome=fail_open reason=jobs_unreadable run=${alt_rw_id}"; return 1; }
          # The first job to start, "<started_at> <job created_at>", or "held"
          # when no job started and one waits on an environment/concurrency
          # hold. The wait runs from that job's created_at (its queueing), not
          # the run's, so a run-level concurrency hold is not counted.
          alt_rw_first_start=$(printf '%s' "${alt_rw_jobs}" | jq -r 'def ts: if type == "string" and test("^[0-9TZ:-]+$") then . else "" end;
            if (.jobs | type) != "array" then error("bad") else
              ([.jobs[] | select((.started_at | ts) != "")] | sort_by(.started_at) | first) as $f
              | if $f != null then "\($f.started_at) \($f.created_at | ts)"
                elif any(.jobs[]; ((.status // "") == "waiting" or (.status // "") == "pending") and ((.runner_name // "") == "")) then "held"
                else "" end end' 2>/dev/null) \
            || { echo "ALT_MODEL_WAIT outcome=fail_open reason=jobs_unparsable run=${alt_rw_id}"; return 1; }
          alt_rw_job_created_epoch="${alt_rw_created_epoch}"
          if [[ "${alt_rw_first_start}" =~ ^[0-9TZ:-]+\ ([0-9TZ:-]+)$ ]]; then
            alt_rw_job_created_epoch=$(date -u -d "${BASH_REMATCH[1]}" +%s 2>/dev/null) || alt_rw_job_created_epoch="${alt_rw_created_epoch}"
          fi
          alt_rw_first_start="${alt_rw_first_start%% *}"
          if [ "${alt_rw_first_start}" = "held" ]; then
            # A hold, not a runner wait (not cached: the run may still start).
            alt_rw_wait=0
          elif [ -n "${alt_rw_first_start}" ] && alt_rw_start_epoch=$(date -u -d "${alt_rw_first_start}" +%s 2>/dev/null); then
            alt_rw_wait=$(( alt_rw_start_epoch - alt_rw_job_created_epoch ))
            [ "${alt_rw_wait}" -ge 0 ] || alt_rw_wait=0
            ALT_RW_STARTED_WAIT[${alt_rw_id}]="${alt_rw_wait}"
          elif [ "${alt_rw_status}" = "in_progress" ]; then
            # No job started yet: the run still waits for a runner.
            alt_rw_wait=$(( alt_rw_now - alt_rw_created_epoch ))
            [ -n "${alt_rw_queued_id}" ] || alt_rw_queued_id="${alt_rw_id}"
          else
            ALT_RW_STARTED_WAIT[${alt_rw_id}]=0
          fi
        fi
        ;;
      *) ;; # pending/waiting/requested: a hold, not a runner wait.
    esac
    [ "${alt_rw_wait}" -ge 0 ] || alt_rw_wait=0
    if [ "${alt_rw_wait}" -gt "${alt_rw_phase_wait[${alt_rw_phase}]:-0}" ]; then
      alt_rw_phase_wait[${alt_rw_phase}]="${alt_rw_wait}"
    fi
  done <<< "${alt_rw_lines}"
  for alt_rw_counted in "${alt_rw_phase_wait[@]}"; do
    alt_rw_total=$(( alt_rw_total + alt_rw_counted ))
  done
  ALT_RW_TOTAL_SECS="${alt_rw_total}"
  if [ -n "${alt_rw_queued_id}" ]; then
    if [ "${alt_rw_total}" -ge "${alt_rw_cap}" ]; then
      echo "ALT_MODEL_WAIT outcome=runner_wait_cap run=${alt_rw_queued_id} total_wait_secs=${alt_rw_total} cap_secs=${alt_rw_cap}"
      if [ "$(printf '%s' "${DISPATCH_WATCH_STOP_RELEASE_GATE:-false}" | tr '[:upper:]' '[:lower:]')" = "true" ]; then
        bash "${E2E_RUNNER_WAIT_STOP_HELPER:-./scripts/dispatch_and_watch_workflow_run.sh}" --stop-release-gate \
          --repo "${TEST_REPO}" --watched-run-id "${alt_rw_queued_id}" --display-name alt-model \
          --runner-wait-reason runner_wait_cap || true
      fi
      return 3
    fi
    alt_rw_cap_at=$(( alt_rw_now + alt_rw_cap - alt_rw_total ))
    # Steps of 300 s keep the run-list and jobs re-reads to one per 5 minutes
    # (shared GH_PAT budget); the cap time still bounds the step exactly.
    alt_rw_new_deadline=$(( alt_rw_now + 300 ))
    [ "${alt_rw_cap_at}" -ge "${alt_rw_new_deadline}" ] || alt_rw_new_deadline="${alt_rw_cap_at}"
    DEADLINE="${alt_rw_new_deadline}"
    echo "ALT_MODEL_WAIT outcome=extended run=${alt_rw_queued_id} total_wait_secs=${alt_rw_total} cap_secs=${alt_rw_cap} deadline=${DEADLINE}"
    return 0
  fi
  [ "${alt_rw_total}" -le "${alt_rw_cap}" ] || alt_rw_total="${alt_rw_cap}"
  alt_rw_new_deadline=$(( alt_rw_base + 4500 + alt_rw_total ))
  if [ "${alt_rw_new_deadline}" -gt "${alt_rw_now}" ]; then
    DEADLINE="${alt_rw_new_deadline}"
    echo "ALT_MODEL_WAIT outcome=started_budget total_wait_secs=${ALT_RW_TOTAL_SECS} excluded_secs=${alt_rw_total} deadline=${DEADLINE}"
    return 0
  fi
  echo "ALT_MODEL_WAIT outcome=budget_spent total_wait_secs=${ALT_RW_TOTAL_SECS} excluded_secs=${alt_rw_total}"
  return 1
}
