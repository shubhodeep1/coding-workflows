# shellcheck shell=bash
set -euo pipefail

is_truthy() {
  local value
  value="$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')"
  case "${value}" in
    1|true|yes|on)
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}

normalize_stall_guard_thresholds() {
  CODEX_STALL_GUARD_ENABLED="${CODEX_STALL_GUARD_ENABLED:-false}"
  if is_truthy "${CODEX_STALL_GUARD_ENABLED}"; then
    CODEX_STALL_GUARD_ENABLED="true"
  else
    CODEX_STALL_GUARD_ENABLED="false"
  fi

  if [ -z "${STALL_THRESHOLD_IMPLEMENTING_MINUTES:-}" ] && [ "${CODEX_STALL_GUARD_ENABLED}" = "true" ]; then
    STALL_THRESHOLD_IMPLEMENTING_MINUTES="90"
  fi
}

workflow_run_cache_load() {
  local run_json="$1"
  local parsed workflow_name workflow_path head_branch run_id start_epoch

  if [ "${WORKFLOW_RUN_CACHE_KEY:-}" = "${run_json}" ]; then
    return 0
  fi

  parsed="$(printf '%s' "${run_json}" | jq -r '
    def parse_epoch(value):
      ((value // empty | tostring | sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601?) // empty);
    [
      (.name // ""),
      (.path // ""),
      (.head_branch // ""),
      ((.id // "") | tostring),
      ((parse_epoch(.run_started_at) // parse_epoch(.created_at) // "") | tostring)
    ] | @tsv
  ' 2>/dev/null || true)"
  if [ -z "${parsed}" ]; then
    WORKFLOW_RUN_CACHE_KEY=""
    WORKFLOW_RUN_CACHE_NAME=""
    WORKFLOW_RUN_CACHE_PATH=""
    WORKFLOW_RUN_CACHE_HEAD_BRANCH=""
    WORKFLOW_RUN_CACHE_ID=""
    WORKFLOW_RUN_CACHE_START_EPOCH=""
    return 1
  fi

  IFS=$'\t' read -r workflow_name workflow_path head_branch run_id start_epoch <<< "${parsed}"
  WORKFLOW_RUN_CACHE_KEY="${run_json}"
  WORKFLOW_RUN_CACHE_NAME="${workflow_name}"
  WORKFLOW_RUN_CACHE_PATH="${workflow_path}"
  WORKFLOW_RUN_CACHE_HEAD_BRANCH="${head_branch}"
  WORKFLOW_RUN_CACHE_ID="${run_id}"
  WORKFLOW_RUN_CACHE_START_EPOCH="${start_epoch}"
  return 0
}

workflow_run_is_implement() {
  local run_json="$1"
  local workflow_name workflow_path

  workflow_run_cache_load "${run_json}" || return 1
  workflow_name="${WORKFLOW_RUN_CACHE_NAME:-}"
  workflow_path="${WORKFLOW_RUN_CACHE_PATH:-}"

  case "${workflow_path}" in
    */implement.yml|*/internal-implement.yml|implement.yml|internal-implement.yml)
      return 0
      ;;
  esac

  case "${workflow_name}" in
    *AI\ Implement*|*Internal\ Implement*)
      return 0
      ;;
  esac

  return 1
}

workflow_run_is_review_family() {
  local run_json="$1"
  local workflow_name workflow_path

  workflow_run_cache_load "${run_json}" || return 1
  workflow_name="${WORKFLOW_RUN_CACHE_NAME:-}"
  workflow_path="${WORKFLOW_RUN_CACHE_PATH:-}"

  case "${workflow_path}" in
    */ai-review.yml|*/internal-review.yml|*/review_autofix.yml|ai-review.yml|internal-review.yml|review_autofix.yml)
      return 0
      ;;
  esac

  case "${workflow_name}" in
    AI\ Review|Internal\ Review|Review\ Autofix|Internal:\ AI\ Review\ \&\ Autofix|Codex\ PR\ Self-Healing\ Semantic\ Agent)
      return 0
      ;;
  esac

  return 1
}

workflow_run_stall_threshold_seconds() {
  local run_json="$1"
  local stall_minutes="${STALL_THRESHOLD_MINUTES:-120}"

  workflow_run_cache_load "${run_json}" || {
    printf '%s' "$(( stall_minutes * 60 ))"
    return 0
  }

  if workflow_run_is_review_family "${run_json}"; then
    stall_minutes="${REVIEW_RUN_MAX_RUNTIME_MINUTES:-${stall_minutes}}"
  elif workflow_run_is_implement "${run_json}"; then
    if [ -n "${STALL_THRESHOLD_IMPLEMENTING_MINUTES:-}" ]; then
      stall_minutes="${STALL_THRESHOLD_IMPLEMENTING_MINUTES}"
    elif [ "${stall_minutes}" -lt 250 ]; then
      # The implement job may run 180 minutes (implement.yml timeout-minutes)
      # after a queue wait, so the 120-minute general cutoff read a live build
      # as a zombie, and stall recovery started a second one. A real build
      # took 158 minutes (tele-funtoken-msg-scoring#7033). 250 matches the
      # review-family window.
      stall_minutes=250
    fi
  fi

  printf '%s' "$(( stall_minutes * 60 ))"
}

workflow_run_is_fresh() {
  local run_json="$1"
  local now_epoch="$2"
  local start_epoch threshold_secs

  workflow_run_cache_load "${run_json}" || return 1
  start_epoch="${WORKFLOW_RUN_CACHE_START_EPOCH:-}"
  [[ "${start_epoch}" =~ ^[0-9]+$ ]] || return 1

  threshold_secs="$(workflow_run_stall_threshold_seconds "${run_json}")"
  [[ "${threshold_secs}" =~ ^[0-9]+$ ]] || threshold_secs=$(( STALL_THRESHOLD_MINUTES * 60 ))

  [ $(( now_epoch - start_epoch )) -lt "${threshold_secs}" ]
}

build_active_issue_set() {
  local now_epoch
  now_epoch="$(date +%s)"
  local stall_secs=$(( STALL_THRESHOLD_MINUTES * 60 ))
  local review_stall_secs=$(( REVIEW_RUN_MAX_RUNTIME_MINUTES * 60 ))

  # Fetch active runs from the shared per-tick actions-runs loader.
  # This preserves one conditional API retrieval per tick.
  local actions_runs_blob
  actions_runs_blob="$(_load_actions_runs_cached)"

  # Preserve historical status selection semantics (in_progress/queued, max 50
  # each) while sourcing from one shared payload.
  local runs_json
  runs_json="$(printf '%s' "${actions_runs_blob}" | jq -c '[.workflow_runs[]? | select((.status // "") == "in_progress")] | .[:50]' 2>/dev/null || echo '[]')"
  [ -n "${runs_json}" ] || runs_json='[]'
  # Issue #9473: a queued run older than ZOMBIE_RUN_MAX_QUEUED_HOURS is
  # wedged (zero jobs, cannot be cancelled). Drop it before the 50-run
  # window so wedged runs cannot crowd out live queued runs.
  local bais_zq_cutoff
  bais_zq_cutoff="$(zombie_queued_cutoff_epoch 2>/dev/null || echo 0)"
  [[ "${bais_zq_cutoff}" =~ ^[0-9]+$ ]] || bais_zq_cutoff=0
  if declare -F zombie_queued_log_ignored >/dev/null 2>&1; then
    zombie_queued_log_ignored build_active_issue_set "${bais_zq_cutoff}" <<< "${actions_runs_blob}"
  fi
  local queued_json
  queued_json="$(printf '%s' "${actions_runs_blob}" | jq -c --argjson zq_cutoff "${bais_zq_cutoff}" "$(zombie_queued_jq_def 2>/dev/null || printf '%s' 'def is_wedged_queued($cutoff): false;')"'[.workflow_runs[]? | select((.status // "") == "queued") | select(is_wedged_queued($zq_cutoff) | not)] | .[:50]' 2>/dev/null || echo '[]')"
  [ -n "${queued_json}" ] || queued_json='[]'


  # Merge both lists
  local all_runs
  all_runs="$(echo "${runs_json}" "${queued_json}" | jq -s 'add // []' 2>/dev/null || echo '[]')"

  # Filter out zombie runs using the effective per-run threshold.
  # Review-family runs use REVIEW_RUN_MAX_RUNTIME_MINUTES inside
  # workflow_run_stall_threshold_seconds(), so they stay in the active set
  # longer than other workflows without duplicating the jq filter here.
  local fresh_runs='[]'
  local -a fresh_run_rows=()
  local run_json
  while IFS= read -r run_json; do
    [ -n "${run_json}" ] || continue
    if workflow_run_is_fresh "${run_json}" "${now_epoch}"; then
      fresh_run_rows+=("${run_json}")
    fi
  done < <(printf '%s' "${all_runs}" | jq -c '.[]?' 2>/dev/null || true)

  if [ "${#fresh_run_rows[@]}" -gt 0 ]; then
    fresh_runs="$(printf '%s\n' "${fresh_run_rows[@]}" | jq -s '.' 2>/dev/null || echo '[]')"
  fi

  local fresh_count
  fresh_count="${#fresh_run_rows[@]}"
  local total_count
  total_count="$(printf '%s' "${all_runs}" | jq 'length' 2>/dev/null || echo '0')"
  [[ "${total_count}" =~ ^[0-9]+$ ]] || total_count=0
  if [ "${total_count}" -gt "${fresh_count}" ]; then
    echo "  Active runs: ${total_count} total, ${fresh_count} fresh ($(( total_count - fresh_count )) zombie runs excluded; general stale cutoff >$(( stall_secs / 60 ))m, review-family cutoff >$(( review_stall_secs / 60 ))m)." >&2
  fi

  # Extract issue numbers from fresh runs via head_branch patterns.
  # Implement branches typically follow patterns like "ai/issue-42",
  # "ai/42-feature-name", or "ai-implement-42".
  local issue_nums
  issue_nums="$(echo "${fresh_runs}" | jq -r '
    [.[] |
     .head_branch // "" |
     select(test("(?:^|/)(?:ai/(?:issue-)?|ai-(?:implement-)?)[0-9]+(?:$|[^0-9])")) |
     capture("(?:^|/)(?:ai/(?:issue-)?|ai-(?:implement-)?)(?<num>[0-9]+)(?:$|[^0-9])") | .num
    ] | unique | .[]
  ' 2>/dev/null || true)"

  # Fallback extraction for AI-prefixed branches (single issue number only)
  local branch_nums
  branch_nums="$(echo "${fresh_runs}" | jq -r '
    [.[] | .head_branch // "" |
     select(test("(^|/)(?:ai/(?:issue-)?|ai-(?:implement-)?)[0-9]+(?:$|[^0-9])")) |
     capture("(^|/)(?:ai/(?:issue-)?|ai-(?:implement-)?)(?<num>[0-9]+)(?:$|[^0-9])") | .num
    ] | unique | .[]
  ' 2>/dev/null || true)"

  # [issue:N] run-name linkage (stuck-backlog Phase 3). Clarify, plan and
  # implement wrappers run on the default branch, so head_branch carries no
  # issue number; their run-name is "<workflow name> [issue:N]". A run links
  # only when its event is issues/issue_comment AND display_title equals name
  # (GitHub copies a custom run-name into the REST `name`) or name +
  # " [issue:N]" exactly, so a pull-request title carrying a forged tag cannot
  # suppress another issue's stall recovery. Without a custom run-name, `name`
  # is the workflow's own name, so an issue title cannot equal it and be
  # tagged. Untagged runs are unaffected. Tagged queued runs stay linked up to QUEUED_RUN_ZOMBIE_MINUTES
  # (default 1440) after creation, because a backed-up queue holds them past
  # the general stall cutoff.
  QUEUED_RUN_ZOMBIE_MINUTES="${QUEUED_RUN_ZOMBIE_MINUTES:-1440}"
  local tagged_zombie_minutes="${QUEUED_RUN_ZOMBIE_MINUTES}"
  if ! [[ "${tagged_zombie_minutes}" =~ ^[1-9][0-9]{0,6}$ ]]; then
    tagged_zombie_minutes="${STALL_THRESHOLD_MINUTES:-120}"
  fi
  [[ "${tagged_zombie_minutes}" =~ ^[0-9]+$ ]] || tagged_zombie_minutes=120
  local tagged_run_jq_defs='
    def tagged_issue_num:
      if (((.event // "") == "issues") or ((.event // "") == "issue_comment"))
         and ((.name | type) == "string")
         and ((.display_title | type) == "string")
      then
        ((.display_title | capture("\\[issue:(?<num>[1-9][0-9]{0,9})\\]$")? | .num) // null) as $n
        | if ($n != null) and ((.display_title == .name) or (.display_title == (.name + " [issue:" + $n + "]"))) then $n else empty end
      else empty end;
    def created_epoch:
      ((.created_at // empty | tostring | sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601?) // null);
  '
  local tagged_fresh_nums
  tagged_fresh_nums="$(printf '%s' "${fresh_runs}" | jq -r "${tagged_run_jq_defs}"' [.[]? | tagged_issue_num] | unique | .[]' 2>/dev/null || true)"
  local tagged_queued_nums
  tagged_queued_nums="$(printf '%s' "${all_runs}" | jq -r \
    --argjson now "${now_epoch}" \
    --argjson max_age "$(( tagged_zombie_minutes * 60 ))" \
    "${tagged_run_jq_defs}"' [.[]? | select((.status // "") == "queued") | created_epoch as $c | select($c != null and ($now - $c) < $max_age) | tagged_issue_num] | unique | .[]' 2>/dev/null || true)"

  # Combine and deduplicate
  printf '%s\n%s\n%s\n%s\n' "${issue_nums}" "${branch_nums}" "${tagged_fresh_nums}" "${tagged_queued_nums}" | sort -u | grep -E '^[0-9]+$' || true
}

cancel_zombie_runs_for_issue() {
  local issue_num="$1"
  local now_epoch
  now_epoch="$(date +%s)"

  # Reuse the shared actions-runs blob and preserve prior in_progress+50 scope.
  local actions_runs_blob
  actions_runs_blob="$(_load_actions_runs_cached)"

  local runs_json
  runs_json="$(printf '%s' "${actions_runs_blob}" | jq -c '[.workflow_runs[]? | select((.status // "") == "in_progress")] | .[:50]' 2>/dev/null || echo '[]')"
  [ -n "${runs_json}" ] || runs_json='[]'

  local -a zombie_run_ids=()
  local run_json run_id head_branch
  while IFS= read -r run_json; do
    [ -n "${run_json}" ] || continue
    if workflow_run_is_fresh "${run_json}" "${now_epoch}"; then
      continue
    fi

    workflow_run_cache_load "${run_json}" || continue
    head_branch="${WORKFLOW_RUN_CACHE_HEAD_BRANCH:-}"
    if ! printf '%s\n' "${head_branch}" | grep -Eq "(^|/)(ai/(issue-)?|ai-(implement-)?)${issue_num}([^0-9]|$)"; then
      continue
    fi

    if workflow_run_is_review_family "${run_json}"; then
      continue
    fi

    run_id="${WORKFLOW_RUN_CACHE_ID:-}"
    if [[ "${run_id}" =~ ^[0-9]+$ ]]; then
      zombie_run_ids+=("${run_id}")
    fi
  done < <(printf '%s' "${runs_json}" | jq -c '.[]?' 2>/dev/null || true)

  if [ "${#zombie_run_ids[@]}" -gt 0 ]; then
    for run_id in "${zombie_run_ids[@]}"; do
      echo "  Cancelling zombie workflow run ${run_id} for issue #${issue_num}..."
      gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/runs/${run_id}/cancel" -X POST 2>/dev/null || true
    done
  fi
}

zombie_queued_cutoff_epoch()
{
	local _zq_hours="${ZOMBIE_RUN_MAX_QUEUED_HOURS:-24}" _zq_now=""
	if ! [[ "${_zq_hours}" =~ ^[0-9]{1,5}$ ]]; then
		echo "::warning::ZOMBIE_RUN_MAX_QUEUED_HOURS is not a whole number of hours; wedged-queued filter disabled" >&2
		printf '0'
		return 0
	fi
	_zq_hours=$((10#${_zq_hours}))
	if [ "${_zq_hours}" -le 0 ]; then
		printf '0'
		return 0
	fi
	_zq_now="$(date -u +%s 2>/dev/null || true)"
	if ! [[ "${_zq_now}" =~ ^[0-9]+$ ]] || [ "${_zq_now}" -le $((_zq_hours * 3600)) ]; then
		printf '0'
		return 0
	fi
	printf '%s' "$((_zq_now - _zq_hours * 3600))"
}

zombie_queued_jq_def()
{
	cat <<'JQ_DEF'
def zq_created_epoch:
  ((.created_at // .createdAt) as $zq_ts
   | if ($zq_ts | type) == "string" and ($zq_ts | length) > 0
     then (try ($zq_ts | sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601) catch null)
     else null end);
def zq_run_id: (.id // .databaseId // "-");
def zq_workflow: (.path // .workflowName // .name // "-");
def is_wedged_queued($cutoff):
  type == "object"
  and ($cutoff | type) == "number" and $cutoff > 0
  and ((.status // "") | if type == "string" then ascii_downcase else "" end) == "queued"
  and (zq_created_epoch as $zq_c | $zq_c != null and $zq_c <= $cutoff);
JQ_DEF
}

zombie_queued_log_ignored()
{
	local _zq_guard="${1:-unknown}" _zq_cutoff="${2:-0}" _zq_now="" _zq_rows="" _zq_id _zq_wf _zq_age
	_zq_guard="$(printf '%s' "${_zq_guard}" | tr -c 'A-Za-z0-9_.-' '_')"
	if ! [[ "${_zq_cutoff}" =~ ^[0-9]+$ ]] || [ "${_zq_cutoff}" -le 0 ]; then
		cat >/dev/null 2>&1 || true
		return 0
	fi
	_zq_now="$(date -u +%s 2>/dev/null || true)"
	[[ "${_zq_now}" =~ ^[0-9]+$ ]] || _zq_now=0
	_zq_rows="$(jq -r --argjson zq_cutoff "${_zq_cutoff}" --argjson zq_now "${_zq_now}" "$(zombie_queued_jq_def)"'
		(if type == "array" then .[] elif type == "object" then ((.workflow_runs // []) | if type == "array" then .[] else empty end) else empty end)
		| select(is_wedged_queued($zq_cutoff))
		| [(zq_run_id | tostring | gsub("[^A-Za-z0-9_.-]"; "_")),
		   (zq_workflow | tostring | gsub("[^A-Za-z0-9_./@-]"; "_")),
		   (if $zq_now > 0 then (((($zq_now - zq_created_epoch) / 3600) | floor) | tostring) else "-" end)]
		| @tsv' 2>/dev/null || true)"
	[ -n "${_zq_rows}" ] || return 0
	if ! declare -p _ZOMBIE_RUN_IGNORED_SEEN >/dev/null 2>&1; then
		declare -gA _ZOMBIE_RUN_IGNORED_SEEN=()
	fi
	while IFS=$'\t' read -r _zq_id _zq_wf _zq_age; do
		[ -n "${_zq_id}" ] || continue
		[ -z "${_ZOMBIE_RUN_IGNORED_SEEN["${_zq_guard}:${_zq_id}"]+x}" ] || continue
		_ZOMBIE_RUN_IGNORED_SEEN["${_zq_guard}:${_zq_id}"]=1
		echo "ZOMBIE_RUN_IGNORED run=${_zq_id} workflow=${_zq_wf} age_h=${_zq_age} guard=${_zq_guard}" >&2
	done <<< "${_zq_rows}"
	return 0
}
