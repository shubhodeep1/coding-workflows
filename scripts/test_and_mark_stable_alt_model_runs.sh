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
