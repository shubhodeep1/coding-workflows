#!/usr/bin/env bash
# Sync-quick final CI for merge-base freshness updates (merge-base sync churn,
# 2026-11-17; operator decision Q3: B).
#
# When the merge-base freshness gate (scripts/pr_checks_lib.sh
# _pr_base_fresh_for_merge) updates an approved PR from its base, the update
# head needs a CI run on the combined tree before it merges. When the base
# commits overlap the PR only in CI-wiring files (the list below) and the
# approved head already passed a full final CI run, the update head gets a
# quick run instead: static-checks, the PR's own test files and the tests that
# pin ci.yml's structure. The full suite still runs on `main` after the merge.
# A base move that touches no PR file merges with no CI at all, so the quick
# run is strictly more checking than that case gets.
#
#   ci_sync_quick.sh classify
#       Reads repository paths on stdin (NUL- or newline-separated) and prints
#       one line: `ci_wiring_only` when there is at least one path and every
#       path is on the list, otherwise `other <path>` (`other empty` for no
#       paths; %q-quoted). Always exits 0.
#   ci_sync_quick.sh full-ci-green <repo> <pr> <sha> [<workflow file>]
#       Exits 0 when <sha> has a successful full final CI run of <workflow
#       file> (default ci.yml; the dispatcher passes REVIEW_FINAL_CI_WORKFLOW)
#       for <pr>: event workflow_dispatch, run name exactly `CI [pr:<pr>]` (a
#       sync-quick run is named `CI [pr:<pr>] [sync-quick]` and never counts).
#       One `actions/workflows/ci.yml/runs?head_sha=` read. Any read failure
#       exits 1 (not green).
#   ci_sync_quick.sh verify
#       Run by ci.yml's tests-sync-quick job on a checkout of
#       refs/pull/<n>/merge with fetch-depth 3. Passes only when:
#         - CI_SYNC_QUICK_DOCS_ONLY is not `true` (the two modes never mix);
#         - HEAD is a merge whose second parent is CI_SYNC_QUICK_HEAD_SHA (the
#           update head the run's check-runs attach to);
#         - that update head is a two-parent merge [approved head, base tip];
#         - every path both the PR (base tip..update head) and the base
#           (approved head..update head) changed is on the list;
#         - the approved head passed a full final CI run (full-ci-green with
#           CI_SYNC_QUICK_REPOSITORY and CI_SYNC_QUICK_PR_NUMBER).
#       Anything else, including a git or API failure, exits 1, so a wrong
#       `sync_quick=true` input fails the job and with it `lint`.
#   ci_sync_quick.sh run-tests
#       After verify, on the same checkout: runs the PR's changed
#       tests/test_*.py files (pytest) and tests/test_*.sh files (bash) that
#       exist in the tree, plus the CI-structure tests listed below.
#   ci_sync_quick.sh delta-count
#       Issue #10317: reads overlap paths on stdin (newline-separated) and
#       counts the selector's picks for them in the current checkout with the
#       same functions verify uses (ci_sync_quick_delta_select and
#       ci_sync_quick_delta_cap). The current directory must be the top of a
#       git work tree. Prints one line to stdout,
#       `CI_SYNC_QUICK mode=delta_count outcome=ok selected=<n> cap=<c>`, and
#       exits 0; or `CI_SYNC_QUICK mode=delta_count outcome=fail
#       reason=no_repo_root|selector_failed` and exits 1. The dispatcher runs
#       it before asking for a delta run and sends a selection above the cap
#       straight to the full suite; any failure leaves the quick run as before.
#   ci_sync_quick.sh delta-supported
#       Prints `delta_supported` and exits 0: the capability probe the
#       dispatcher (scripts/pr_checks_lib.sh _pr_base_sync_dispatch_final_ci)
#       runs before it asks for a delta run. An older copy of this script has
#       no such subcommand, so the probe fails and the full suite is dispatched.
#
# Delta overlap (merge-lease short critical section, Phase 2, decision D1 of
# docs/plans/merge-lease-short-critical-section-plan.md): when the overlap has
# a path that is not CI wiring, verify passes only when
# MERGE_BASE_SYNC_DELTA_CI_ENABLED (default true; true/1/yes/on) is on, the
# update head is a two-parent merge [approved head, base tip], the approved
# head passed a full final CI run, and the pre-push selector
# (workflow-templates/.claude/hooks/prepush_affected_tests.py select, resolved
# next to this script) picks at most MERGE_BASE_SYNC_DELTA_MAX_TEST_FILES
# (default 60; 0-999, anything else means 60) test files for the overlap
# paths. run-tests then also runs each selected test file not already in the
# run, once (pytest for .py, bash for .sh); a selector error fails the job.
# A wiring-only or empty overlap behaves exactly as before. The full suite
# still runs on the base after the merge. Rollback:
# MERGE_BASE_SYNC_DELTA_CI_ENABLED=false (verify then fails with
# delta_disabled and the full final CI run follows).
# Delta reasons: verify `outcome=ok reason=delta_overlap`, or `outcome=fail
# reason=delta_disabled|approved_head_not_green|delta_selector_failed|delta_selection_too_large`;
# run-tests `outcome=fail reason=diff_failed|selector_failed|delta_selection_too_large`.
#
# The CI-wiring list (paths whose change on the base cannot change what the
# PR's own code does): .github/workflows/ci.yml and the tests that pin ci.yml
# (tests/test_ci_wires_every_test_file.py, tests/test_ci_job_split_contract.py,
# tests/test_ci_poll_test_sharding.py, tests/test_ci_docs_only_final_ci.py,
# tests/test_ci_sync_quick.py).
#
# Log: `CI_SYNC_QUICK mode=classify|full_ci_green|verify|run_tests outcome=<word> reason=<token>`
# (delta-count prints `CI_SYNC_QUICK mode=delta_count outcome=ok selected=<n> cap=<c>` or outcome=fail reason=<token>; issue #10317)
# (verify's delta pass logs outcome=ok reason=delta_overlap; see above).
# (classify logs to stderr; stdout carries only the result line).

set -uo pipefail

CI_SYNC_QUICK_WIRING_PATHS=(
	".github/workflows/ci.yml"
	"tests/test_ci_wires_every_test_file.py"
	"tests/test_ci_job_split_contract.py"
	"tests/test_ci_poll_test_sharding.py"
	"tests/test_ci_docs_only_final_ci.py"
	"tests/test_ci_sync_quick.py"
)

ci_sync_quick_path_is_wiring()
{
	local candidate_path="$1" listed_path
	for listed_path in "${CI_SYNC_QUICK_WIRING_PATHS[@]}"; do
		[ "${candidate_path}" = "${listed_path}" ] && return 0
	done
	return 1
}

ci_sync_quick_classify_stdin()
{
	local candidate_path seen_paths=0
	# NUL or newline separated; a last path without a separator still counts.
	while IFS= read -r candidate_path || [ -n "${candidate_path}" ]; do
		[ -n "${candidate_path}" ] || continue
		seen_paths=$((seen_paths + 1))
		if ! ci_sync_quick_path_is_wiring "${candidate_path}"; then
			echo "CI_SYNC_QUICK mode=classify outcome=other reason=path_not_listed paths_read=${seen_paths}" >&2
			printf 'other %q\n' "${candidate_path}"
			return 0
		fi
	done < <(tr '\0' '\n')
	if [ "${seen_paths}" -eq 0 ]; then
		echo "CI_SYNC_QUICK mode=classify outcome=other reason=empty" >&2
		printf 'other empty\n'
		return 0
	fi
	echo "CI_SYNC_QUICK mode=classify outcome=ci_wiring_only reason=all_listed paths=${seen_paths}" >&2
	printf 'ci_wiring_only\n'
	return 0
}

ci_sync_quick_full_ci_green()
{
	local green_repo="${1:-}" green_pr="${2:-}" green_sha="${3:-}" green_wf="${4:-ci.yml}" green_runs="" green_count=""
	if ! [[ "${green_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [[ "${green_repo}" == *..* ]] \
		|| ! [[ "${green_wf}" =~ ^[A-Za-z0-9._-]+\.ya?ml$ ]] \
		|| ! [[ "${green_pr}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${green_sha}" =~ ^[0-9a-f]{40}$ ]]; then
		echo "CI_SYNC_QUICK mode=full_ci_green outcome=fail reason=invalid_input"
		return 1
	fi
	if ! green_runs="$(gh api "repos/${green_repo}/actions/workflows/${green_wf}/runs?head_sha=${green_sha}&per_page=50" 2>/dev/null)"; then
		echo "CI_SYNC_QUICK mode=full_ci_green outcome=fail reason=read_failed sha=${green_sha}"
		return 1
	fi
	green_count="$(printf '%s' "${green_runs}" | jq -r --arg sha "${green_sha}" --arg title "CI [pr:${green_pr}]" --arg path ".github/workflows/${green_wf}" '
		if (type == "object" and (.workflow_runs | type) == "array") then
			[.workflow_runs[] | select(type == "object")
				| select(((.path // "") | split("@") | .[0]) == $path)
				| select((.head_sha // "") == $sha and (.event // "") == "workflow_dispatch")
				| select((.display_title // "") == $title and (.status // "") == "completed" and (.conclusion // "") == "success")]
			| length
		else "invalid" end' 2>/dev/null | tail -n1)"
	if ! [[ "${green_count}" =~ ^[0-9]+$ ]]; then
		echo "CI_SYNC_QUICK mode=full_ci_green outcome=fail reason=invalid_response sha=${green_sha}"
		return 1
	fi
	if [ "${green_count}" -eq 0 ]; then
		echo "CI_SYNC_QUICK mode=full_ci_green outcome=fail reason=no_full_green_run sha=${green_sha}"
		return 1
	fi
	echo "CI_SYNC_QUICK mode=full_ci_green outcome=pass reason=full_green_run sha=${green_sha} runs=${green_count}"
	return 0
}

ci_sync_quick_fail()
{
	echo "CI_SYNC_QUICK mode=verify outcome=fail reason=$1${2:+ $2}"
	echo "::error::Sync-quick final CI: $3 The test jobs were skipped on the dispatcher's word, so this run fails."
	return 1
}

# Sets CI_SYNC_QUICK_UPDATE_HEAD, CI_SYNC_QUICK_APPROVED_HEAD and
# CI_SYNC_QUICK_BASE_TIP from the checked-out merge; returns 1 (logged) when
# the shape is wrong.
ci_sync_quick_read_merge()
{
	local expected_head="${CI_SYNC_QUICK_HEAD_SHA:-}" merge_parents update_parents
	local -a merge_parent_list=() update_parent_list=()
	CI_SYNC_QUICK_UPDATE_HEAD=""
	CI_SYNC_QUICK_APPROVED_HEAD=""
	CI_SYNC_QUICK_BASE_TIP=""
	if ! [[ "${expected_head}" =~ ^[0-9a-f]{40}$ ]]; then
		ci_sync_quick_fail head_sha_invalid "" "CI_SYNC_QUICK_HEAD_SHA is not a commit SHA."
		return 1
	fi
	if ! merge_parents="$(git rev-list --parents -n 1 HEAD 2>/dev/null)"; then
		ci_sync_quick_fail merge_unreadable "" "the checked-out merge commit could not be read."
		return 1
	fi
	read -r -a merge_parent_list <<< "${merge_parents}"
	if [ "${#merge_parent_list[@]}" -ne 3 ]; then
		ci_sync_quick_fail not_a_merge "parents=$(( ${#merge_parent_list[@]} - 1 ))" "HEAD is not the PR's merge commit."
		return 1
	fi
	if [ "${merge_parent_list[2]}" != "${expected_head}" ]; then
		ci_sync_quick_fail head_moved "merge_head=${merge_parent_list[2]} run_head=${expected_head}" \
			"the merge ref tests ${merge_parent_list[2]}, not the head this run reports on (${expected_head})."
		return 1
	fi
	if ! update_parents="$(git rev-list --parents -n 1 "${expected_head}" 2>/dev/null)"; then
		ci_sync_quick_fail update_unreadable "" "the update head ${expected_head} could not be read."
		return 1
	fi
	read -r -a update_parent_list <<< "${update_parents}"
	if [ "${#update_parent_list[@]}" -ne 3 ]; then
		ci_sync_quick_fail update_not_a_merge "parents=$(( ${#update_parent_list[@]} - 1 ))" \
			"the head ${expected_head} is not a merge of an approved head with its base."
		return 1
	fi
	CI_SYNC_QUICK_UPDATE_HEAD="${expected_head}"
	CI_SYNC_QUICK_APPROVED_HEAD="${update_parent_list[1]}"
	CI_SYNC_QUICK_BASE_TIP="${update_parent_list[2]}"
	return 0
}

# Delta switch: MERGE_BASE_SYNC_DELTA_CI_ENABLED, default true; whitespace is
# stripped (like the merge-lease switches); on for
# true/1/yes/on (any letter case), off for anything else.
ci_sync_quick_delta_enabled()
{
	case "$(printf '%s' "${MERGE_BASE_SYNC_DELTA_CI_ENABLED:-true}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')" in
		true|1|yes|on) return 0 ;;
	esac
	return 1
}

# Prints the delta selection cap: MERGE_BASE_SYNC_DELTA_MAX_TEST_FILES when it
# is 1-3 decimal digits (0-999), else 60.
ci_sync_quick_delta_cap()
{
	local cap_value="${MERGE_BASE_SYNC_DELTA_MAX_TEST_FILES:-60}"
	if [[ "${cap_value}" =~ ^[0-9]{1,3}$ ]]; then
		printf '%s\n' "$((10#${cap_value}))"
	else
		printf '60\n'
	fi
}

# Sets CI_SYNC_QUICK_OVERLAP to the paths both the PR (base tip..update head)
# and the base (approved head..update head) changed, one per line, sorted.
# Needs ci_sync_quick_read_merge first. Returns 1 (no log) when a diff fails.
ci_sync_quick_overlap()
{
	local pr_paths base_paths
	CI_SYNC_QUICK_OVERLAP=""
	if ! pr_paths="$(git diff --no-renames --name-only "${CI_SYNC_QUICK_BASE_TIP}" "${CI_SYNC_QUICK_UPDATE_HEAD}" 2>/dev/null)" \
		|| ! base_paths="$(git diff --no-renames --name-only "${CI_SYNC_QUICK_APPROVED_HEAD}" "${CI_SYNC_QUICK_UPDATE_HEAD}" 2>/dev/null)"; then
		return 1
	fi
	CI_SYNC_QUICK_OVERLAP="$(comm -12 <(printf '%s\n' "${pr_paths}" | sed '/^$/d' | LC_ALL=C sort -u) <(printf '%s\n' "${base_paths}" | sed '/^$/d' | LC_ALL=C sort -u))"
	return 0
}

# The pre-push selector, resolved next to this script: a staged copy in the
# same directory (scripts/stage_workflow_support.sh installs one into the
# review job's support bundle; issue #10317) when it is a regular file and not
# a symlink, else workflow-templates/... relative to this script (the
# repository layout, as in CI). Never taken from the current directory.
ci_sync_quick_selector_path()
{
	local script_dir="."
	case "${BASH_SOURCE[0]}" in
		*/*) script_dir="${BASH_SOURCE[0]%/*}" ;;
	esac
	if [ -f "${script_dir}/prepush_affected_tests.py" ] && [ ! -L "${script_dir}/prepush_affected_tests.py" ]; then
		printf '%s/prepush_affected_tests.py\n' "${script_dir}"
		return 0
	fi
	printf '%s/../workflow-templates/.claude/hooks/prepush_affected_tests.py\n' "${script_dir}"
}

# Runs the selector over CI_SYNC_QUICK_OVERLAP with --repo-root . (the current
# checkout). Sets CI_SYNC_QUICK_DELTA_COUNT to the number of unique selected
# paths and CI_SYNC_QUICK_DELTA_TESTS to the ones that are safe to run:
# relative, no `..`, not starting with `-`, ending in .py or .sh, and a file in
# the tree. Returns 1 when the selector fails or its JSON is unreadable or has
# the wrong shape.
ci_sync_quick_delta_select()
{
	local delta_changed_file delta_selection_file delta_selector delta_paths="" delta_path delta_rc=0
	local -A delta_seen=()
	CI_SYNC_QUICK_DELTA_TESTS=()
	CI_SYNC_QUICK_DELTA_COUNT=0
	delta_selector="$(ci_sync_quick_selector_path)"
	delta_changed_file="$(mktemp)" || return 1
	if ! delta_selection_file="$(mktemp)"; then
		rm -f "${delta_changed_file}"
		return 1
	fi
	printf '%s\n' "${CI_SYNC_QUICK_OVERLAP:-}" | sed '/^$/d' > "${delta_changed_file}"
	if ! PYTHONDONTWRITEBYTECODE=1 python3 "${delta_selector}" select --repo-root . \
		--changed-files-file "${delta_changed_file}" --out "${delta_selection_file}" >/dev/null 2>&1; then
		delta_rc=1
	elif ! delta_paths="$(jq -r '
		if type == "object" and (.affected_tests | type) == "array"
			and all(.affected_tests[]; type == "object" and (.path | type) == "string" and ((.path | contains("\n")) | not))
		then .affected_tests[].path
		else error("unexpected selection shape") end' "${delta_selection_file}" 2>/dev/null)"; then
		delta_rc=1
	fi
	rm -f "${delta_changed_file}" "${delta_selection_file}"
	[ "${delta_rc}" -eq 0 ] || return 1
	while IFS= read -r delta_path; do
		[ -n "${delta_path}" ] || continue
		[ -z "${delta_seen[${delta_path}]:-}" ] || continue
		delta_seen["${delta_path}"]=1
		CI_SYNC_QUICK_DELTA_COUNT=$((CI_SYNC_QUICK_DELTA_COUNT + 1))
		case "${delta_path}" in
			/*|-*|*..*) continue ;;
			*.py|*.sh) ;;
			*) continue ;;
		esac
		[ -f "${delta_path}" ] || continue
		CI_SYNC_QUICK_DELTA_TESTS+=("${delta_path}")
	done <<< "${delta_paths}"
	return 0
}

# verify's branch for an overlap with a path that is not CI wiring ($1, the
# first such path). Needs ci_sync_quick_read_merge and ci_sync_quick_overlap.
ci_sync_quick_verify_delta()
{
	local delta_first="$1" delta_cap
	if ! ci_sync_quick_delta_enabled; then
		ci_sync_quick_fail delta_disabled "first=${delta_first}" \
			"the base and the PR both changed ${delta_first}, which is not a CI-wiring file, and delta final CI (MERGE_BASE_SYNC_DELTA_CI_ENABLED) is off."
		return 1
	fi
	if ! ci_sync_quick_full_ci_green "${CI_SYNC_QUICK_REPOSITORY:-}" "${CI_SYNC_QUICK_PR_NUMBER:-}" "${CI_SYNC_QUICK_APPROVED_HEAD}"; then
		ci_sync_quick_fail approved_head_not_green "approved_head=${CI_SYNC_QUICK_APPROVED_HEAD}" \
			"the approved head ${CI_SYNC_QUICK_APPROVED_HEAD} has no successful full final CI run."
		return 1
	fi
	if ! ci_sync_quick_delta_select; then
		ci_sync_quick_fail delta_selector_failed "" "the pre-push test selector failed on the overlap paths."
		return 1
	fi
	delta_cap="$(ci_sync_quick_delta_cap)"
	if [ "${CI_SYNC_QUICK_DELTA_COUNT}" -gt "${delta_cap}" ]; then
		ci_sync_quick_fail delta_selection_too_large "selected=${CI_SYNC_QUICK_DELTA_COUNT} cap=${delta_cap}" \
			"the selector picked ${CI_SYNC_QUICK_DELTA_COUNT} test files for the overlap, more than MERGE_BASE_SYNC_DELTA_MAX_TEST_FILES (${delta_cap})."
		return 1
	fi
	echo "CI_SYNC_QUICK mode=verify outcome=ok reason=delta_overlap head=${CI_SYNC_QUICK_UPDATE_HEAD} approved_head=${CI_SYNC_QUICK_APPROVED_HEAD} selected=${CI_SYNC_QUICK_DELTA_COUNT} cap=${delta_cap} overlap=$(printf '%s' "${CI_SYNC_QUICK_OVERLAP}" | tr '\n' ',')"
	return 0
}

# delta-count (issue #10317): see the header. stdin is the overlap paths.
ci_sync_quick_delta_count()
{
	local count_top="" count_here="" count_cap
	count_top="$(git rev-parse --show-toplevel 2>/dev/null)" || count_top=""
	count_here="$(pwd -P 2>/dev/null)" || count_here=""
	if [ -n "${count_top}" ]; then
		count_top="$(cd -- "${count_top}" 2>/dev/null && pwd -P)" || count_top=""
	fi
	if [ -z "${count_top}" ] || [ "${count_top}" != "${count_here}" ]; then
		echo "CI_SYNC_QUICK mode=delta_count outcome=fail reason=no_repo_root"
		return 1
	fi
	CI_SYNC_QUICK_OVERLAP="$(tr '\0' '\n' | sed '/^$/d' | LC_ALL=C sort -u)"
	if ! ci_sync_quick_delta_select; then
		echo "CI_SYNC_QUICK mode=delta_count outcome=fail reason=selector_failed"
		return 1
	fi
	count_cap="$(ci_sync_quick_delta_cap)"
	echo "CI_SYNC_QUICK mode=delta_count outcome=ok selected=${CI_SYNC_QUICK_DELTA_COUNT} cap=${count_cap}"
	return 0
}

ci_sync_quick_verify()
{
	local overlap verdict
	if [ "${CI_SYNC_QUICK_DOCS_ONLY:-false}" = "true" ]; then
		ci_sync_quick_fail mixed_modes "" "docs_only and sync_quick were both requested."
		return 1
	fi
	ci_sync_quick_read_merge || return 1
	if ! ci_sync_quick_overlap; then
		ci_sync_quick_fail diff_failed "" "git diff of the update head against its parents failed."
		return 1
	fi
	overlap="${CI_SYNC_QUICK_OVERLAP}"
	if [ -n "${overlap}" ]; then
		verdict="$(printf '%s\n' "${overlap}" | ci_sync_quick_classify_stdin 2>/dev/null)"
		if [ "${verdict}" != "ci_wiring_only" ]; then
			ci_sync_quick_verify_delta "${verdict#other }"
			return $?
		fi
	fi
	if ! ci_sync_quick_full_ci_green "${CI_SYNC_QUICK_REPOSITORY:-}" "${CI_SYNC_QUICK_PR_NUMBER:-}" "${CI_SYNC_QUICK_APPROVED_HEAD}"; then
		ci_sync_quick_fail approved_head_not_green "approved_head=${CI_SYNC_QUICK_APPROVED_HEAD}" \
			"the approved head ${CI_SYNC_QUICK_APPROVED_HEAD} has no successful full final CI run."
		return 1
	fi
	echo "CI_SYNC_QUICK mode=verify outcome=pass reason=ci_wiring_overlap head=${CI_SYNC_QUICK_UPDATE_HEAD} approved_head=${CI_SYNC_QUICK_APPROVED_HEAD} overlap=$(printf '%s' "${overlap:-none}" | tr '\n' ',')"
	return 0
}

ci_sync_quick_run_tests()
{
	local changed_path listed_path rc=0 delta_added=0 delta_cap
	local -a py_tests=() sh_tests=()
	local -A seen_tests=()
	ci_sync_quick_read_merge || return 1
	while IFS= read -r changed_path; do
		case "${changed_path}" in
			tests/test_*.py|tests/test_*.sh) ;;
			*) continue ;;
		esac
		[ -f "${changed_path}" ] && [ -z "${seen_tests[${changed_path}]:-}" ] || continue
		seen_tests["${changed_path}"]=1
		case "${changed_path}" in
			*.py) py_tests+=("${changed_path}") ;;
			*.sh) sh_tests+=("${changed_path}") ;;
		esac
	done < <(git diff --no-renames --name-only --diff-filter=d "${CI_SYNC_QUICK_BASE_TIP}" "${CI_SYNC_QUICK_UPDATE_HEAD}" 2>/dev/null)
	for listed_path in "${CI_SYNC_QUICK_WIRING_PATHS[@]}"; do
		case "${listed_path}" in
			tests/test_*.py) ;;
			*) continue ;;
		esac
		[ -f "${listed_path}" ] && [ -z "${seen_tests[${listed_path}]:-}" ] || continue
		seen_tests["${listed_path}"]=1
		py_tests+=("${listed_path}")
	done
	# Delta overlap: the selector's picks for the paths both sides changed,
	# each file once. A wiring-only or empty overlap adds nothing (as before).
	if ! ci_sync_quick_overlap; then
		echo "CI_SYNC_QUICK mode=run_tests outcome=fail reason=diff_failed"
		return 1
	fi
	if [ -n "${CI_SYNC_QUICK_OVERLAP}" ] && ci_sync_quick_delta_enabled \
		&& [ "$(printf '%s\n' "${CI_SYNC_QUICK_OVERLAP}" | ci_sync_quick_classify_stdin 2>/dev/null)" != "ci_wiring_only" ]; then
		if ! ci_sync_quick_delta_select; then
			echo "CI_SYNC_QUICK mode=run_tests outcome=fail reason=selector_failed"
			return 1
		fi
		delta_cap="$(ci_sync_quick_delta_cap)"
		if [ "${CI_SYNC_QUICK_DELTA_COUNT}" -gt "${delta_cap}" ]; then
			echo "CI_SYNC_QUICK mode=run_tests outcome=fail reason=delta_selection_too_large selected=${CI_SYNC_QUICK_DELTA_COUNT} cap=${delta_cap}"
			return 1
		fi
		for listed_path in "${CI_SYNC_QUICK_DELTA_TESTS[@]}"; do
			[ -z "${seen_tests[${listed_path}]:-}" ] || continue
			seen_tests["${listed_path}"]=1
			delta_added=$((delta_added + 1))
			case "${listed_path}" in
				*.py) py_tests+=("${listed_path}") ;;
				*.sh) sh_tests+=("${listed_path}") ;;
			esac
		done
	fi
	echo "CI_SYNC_QUICK mode=run_tests outcome=start reason=selected python=${#py_tests[@]} shell=${#sh_tests[@]} delta=${delta_added}"
	if [ "${#py_tests[@]}" -gt 0 ]; then
		PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider "${py_tests[@]}" || rc=1
	fi
	for listed_path in "${sh_tests[@]}"; do
		bash "${listed_path}" || rc=1
	done
	if [ "${rc}" -ne 0 ]; then
		echo "CI_SYNC_QUICK mode=run_tests outcome=fail reason=tests_failed"
		return 1
	fi
	echo "CI_SYNC_QUICK mode=run_tests outcome=pass reason=tests_passed"
	return 0
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
	case "${1:-}" in
		classify) ci_sync_quick_classify_stdin ;;
		delta-count) ci_sync_quick_delta_count ;;
		delta-supported) echo delta_supported ;;
		full-ci-green) shift; ci_sync_quick_full_ci_green "$@" ;;
		verify) ci_sync_quick_verify ;;
		run-tests) ci_sync_quick_run_tests ;;
		*)
			echo "usage: ci_sync_quick.sh classify | full-ci-green <repo> <pr> <sha> | verify | run-tests | delta-supported | delta-count" >&2
			exit 2
			;;
	esac
fi
