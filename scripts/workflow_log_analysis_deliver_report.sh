#!/usr/bin/env bash
# Deliver one workflow-log-analysis report to the base branch through a pull
# request (issue #8963).
#
# Why: since 2026-10-26 the default-branch ruleset requires the `lint` and
# `ai-review/head-gate` checks and has no bypass actors, so the old direct
# push of the report to main failed with GH013 on every run. Each run now
# commits its report (and the deep-audit / API-redundancy sections) to its
# own branch, `auto/workflow-log-analysis-report-<run_id>-<run_attempt>`,
# and this script, run only by the `deliver-report` job of
# .github/workflows/workflow-log-analysis.yml, opens one PR for that branch.
# CI and the review workflow then post the required checks and merge it.
#
# Inputs (env):
#   REPORT_BRANCH          run branch (must match the run-branch pattern)
#   REPORT_FILE            analysis/workflow-optimization-<date>(-N).md
#   REPORT_PUSH_TOKEN      GH_PAT, read by a one-shot git credential helper
#   GH_TOKEN               GH_PAT for gh (a github.token PR starts no CI)
#   PURGED_DOCS            space-separated docs the purge deleted (optional)
#   AUDIT_STATUS           deep-audit status (optional)
#   API_REDUNDANCY_STATUS  API-redundancy status (optional)
#   DEEP_AUDIT_RESULT      needs.deep-audit.result (optional; the status
#                          output is set before the section push runs)
#   API_REDUNDANCY_RESULT  needs.api-redundancy.result (optional)
#   DEFAULT_BRANCH         repository default branch (optional; when set and
#                          different from GITHUB_REF_NAME, fail closed)
#   GITHUB_REF_TYPE / GITHUB_REF_NAME / GITHUB_REPOSITORY / GITHUB_RUN_ID
#   WLA_DELIVER_SECTIONS_ONLY      `true` turns on the sections-only mode
#                                  (issue #9503; default `false`)
#   WLA_DELIVER_SECTIONS_BRANCH    run branch the section jobs re-created
#                                  (sections-only mode; REPORT_BRANCH must
#                                  then be empty)
#   WLA_DELIVER_SECTIONS_BASE_SHA  target-branch tip that run branch forks
#                                  from (sections-only mode; 40 hex chars)
#   WLA_DELIVER_BRANCH_PREFIX      run-branch prefix (issue #10153; default
#                                  auto/workflow-log-analysis-report; must
#                                  match ^auto/[a-z0-9-]+$). The run branch is
#                                  <prefix>-<run_id>-<run_attempt>, and the
#                                  collision check covers that stream only.
#   WLA_DELIVER_DOC_PATTERN        ERE every report / purged doc path must
#                                  match (default: the workflow-optimization
#                                  pattern; must start ^analysis/ and end \.md$)
#   WLA_DELIVER_EXTRA_FILES        space-separated analysis/<name>.json files
#                                  the run branch may add or modify as regular
#                                  files, never delete (default empty)
#   WLA_DELIVER_CONFIG_FILES       space-separated config files the run branch
#                                  may modify as regular files, never delete
#                                  (issue #11083; default empty). The only
#                                  accepted value is the exact path
#                                  .github/ai/web_egress_probation.json; it
#                                  cannot be combined with the default stream
#                                  or with sections-only mode. While another
#                                  open PR of the same stream exists, the run
#                                  fails with reason=earlier_config_pr_open.
#
# A bad value of any of these fails closed with
# reason=delivery_config_invalid. The defaults keep the workflow-log-analysis
# delivery unchanged; the daily issue/PR audit (scripts/issue_pr_audit_run.sh)
# passes its own prefix, pattern and cursor file.
#
# Sections-only mode (issue #9503, project #9116 P1b): commit_report already
# delivered the report (pushed or pr_merged), and the deep-audit and
# API-redundancy jobs re-created the run branch from the target tip to carry
# their sections. The report is on the target branch by design, so there is
# no collision rename, and the run branch is diffed against the recorded
# base (which must be an ancestor of both the target and the run branch):
# only REPORT_FILE may change, as a regular file.
#
# GitHub API calls: 1 paginated `GET pulls?state=open&base=<base>` (fails
# open: only the base branch is checked for collisions), 1 `gh pr create`,
# and 1 `gh pr list --head` only when the create fails. Collision checks
# against other open report branches use one `git fetch`, not the API.
# Sections-only mode skips the listing: 1 `gh pr create`, plus 1
# `gh pr list --head` only when the create fails.
#
# All git work on the run branch happens in a temporary worktree, so the
# trusted checkout this script and the PR-body lint run from never switches
# to the LLM-written run-branch content.
#
# Log contract (stable prefix):
#   WORKFLOW_LOG_ANALYSIS_REPORT_DELIVERY outcome=pr_opened branch=<b> pr=<n> file=<path>
#   ::error::WORKFLOW_LOG_ANALYSIS_REPORT_DELIVERY outcome=failed reason=<reason> ...
#   ::warning::WORKFLOW_LOG_ANALYSIS_REPORT_DELIVERY outcome=degraded reason=<reason>
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# gh_retry; a missing helper falls back to a plain gh call below.
# shellcheck source=scripts/gh_helpers.sh
source "${SCRIPT_DIR}/gh_helpers.sh" 2>/dev/null || true

WLA_DELIVER_PREFIX="WORKFLOW_LOG_ANALYSIS_REPORT_DELIVERY"
WLA_DELIVER_DEFAULT_BRANCH_PREFIX="auto/workflow-log-analysis-report"
WLA_DELIVER_DEFAULT_DOC_RE='^analysis/workflow-optimization-[0-9]{4}-[0-9]{2}-[0-9]{2}(-[0-9]+)?\.md$'
WLA_DELIVER_BRANCH_PREFIX="${WLA_DELIVER_BRANCH_PREFIX:-${WLA_DELIVER_DEFAULT_BRANCH_PREFIX}}"
WLA_DELIVER_DOC_PATTERN="${WLA_DELIVER_DOC_PATTERN:-${WLA_DELIVER_DEFAULT_DOC_RE}}"
WLA_DELIVER_EXTRA_FILES="${WLA_DELIVER_EXTRA_FILES:-}"
WLA_DELIVER_CONFIG_FILES="${WLA_DELIVER_CONFIG_FILES:-}"
# Exact path, compared by string equality (no pattern): issue #11083.
WLA_DELIVER_CONFIG_FILE_ALLOWED=".github/ai/web_egress_probation.json"
# Derived from the inputs above; validated in section 1 before any use.
WLA_DELIVER_BRANCH_RE="^${WLA_DELIVER_BRANCH_PREFIX}-[0-9]+-[0-9]+\$"
WLA_DELIVER_DOC_RE="${WLA_DELIVER_DOC_PATTERN}"
WLA_DELIVER_EXTRA_FILE_RE='^analysis/[a-z0-9_.-]+\.json$'
WLA_DELIVER_RULESET_RE='GH006|GH013|protected branch|push declined|repository rule'
WLA_DELIVER_MAX_PURGED_LISTED=50
WLA_DELIVER_SECTIONS_FETCH_DEPTH=200
WLA_DELIVER_SECTIONS_ONLY="${WLA_DELIVER_SECTIONS_ONLY:-false}"
wla_sections_only="false"
if [ "${WLA_DELIVER_SECTIONS_ONLY}" = "true" ]; then
	wla_sections_only="true"
fi
wla_sections_base=""

wla_deliver_redact()
{
	# Print a captured git/gh log to stderr with any URL credentials masked.
	sed -E 's#(https?://)[^/@[:space:]]+@#\1***@#g' "$1" >&2 || true
}

wla_deliver_fail()
{
	# $1 = reason; remaining args are extra key=value fields.
	local reason="$1"
	shift
	echo "::error::${WLA_DELIVER_PREFIX} outcome=failed reason=${reason}${*:+ $*}"
	exit 1
}

# --- 1. Validate inputs -----------------------------------------------------
if ! [[ "${WLA_DELIVER_BRANCH_PREFIX}" =~ ^auto/[a-z0-9-]+$ ]] \
	|| [[ "${WLA_DELIVER_DOC_PATTERN}" != '^analysis/'* ]] \
	|| [[ "${WLA_DELIVER_DOC_PATTERN}" != *'\.md$' ]]; then
	wla_deliver_fail delivery_config_invalid
fi
wla_extra_files=()
for wla_extra_file in ${WLA_DELIVER_EXTRA_FILES}; do
	if ! [[ "${wla_extra_file}" =~ ${WLA_DELIVER_EXTRA_FILE_RE} ]] || [[ "${wla_extra_file}" == *..* ]]; then
		wla_deliver_fail delivery_config_invalid
	fi
	wla_extra_files+=("${wla_extra_file}")
done
wla_default_stream="false"
if [ "${WLA_DELIVER_BRANCH_PREFIX}" = "${WLA_DELIVER_DEFAULT_BRANCH_PREFIX}" ]; then
	wla_default_stream="true"
fi
wla_config_files=()
for wla_config_file in ${WLA_DELIVER_CONFIG_FILES}; do
	if [ "${wla_config_file}" != "${WLA_DELIVER_CONFIG_FILE_ALLOWED}" ]; then
		wla_deliver_fail delivery_config_invalid
	fi
	wla_config_files+=("${wla_config_file}")
done
if [ "${#wla_config_files[@]}" -gt 0 ] && { [ "${wla_default_stream}" = "true" ] || [ "${WLA_DELIVER_SECTIONS_ONLY}" = "true" ]; }; then
	# A config file never rides on the workflow-log-analysis report stream.
	wla_deliver_fail delivery_config_invalid
fi
wla_deliver_is_config_file()
{
	local wla_candidate
	for wla_candidate in ${wla_config_files[@]+"${wla_config_files[@]}"}; do
		[ "${wla_candidate}" = "$1" ] && return 0
	done
	return 1
}
wla_deliver_is_extra_file()
{
	local wla_candidate
	for wla_candidate in ${wla_extra_files[@]+"${wla_extra_files[@]}"}; do
		[ "${wla_candidate}" = "$1" ] && return 0
	done
	return 1
}
if [ "${GITHUB_REF_TYPE:-}" != "branch" ]; then
	echo "Report delivery needs a branch ref (got ref_type='${GITHUB_REF_TYPE:-unknown}')."
	wla_deliver_fail run_context_invalid
fi
TARGET_BRANCH="${GITHUB_REF_NAME:-}"
if ! [[ "${TARGET_BRANCH}" =~ ^[A-Za-z0-9._/-]+$ ]] \
	|| ! [[ "${GITHUB_REPOSITORY:-}" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]] \
	|| ! [[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ ]]; then
	wla_deliver_fail run_context_invalid
fi
# The report PR must target the default branch. The run branch forks from the
# dispatched ref, so swapping --base would carry unrelated commits: a dispatch
# from any other ref fails closed instead. An empty DEFAULT_BRANCH skips this.
if [ -n "${DEFAULT_BRANCH:-}" ] && [ "${DEFAULT_BRANCH}" != "${TARGET_BRANCH}" ]; then
	echo "Report delivery runs only on the default branch (ref '${TARGET_BRANCH}' is not the default branch)."
	wla_deliver_fail run_context_invalid
fi
if [ "${wla_sections_only}" = "true" ] && { [ "${wla_default_stream}" != "true" ] || [ "${#wla_extra_files[@]}" -gt 0 ]; }; then
	# Sections exist only for the workflow-log-analysis report.
	wla_deliver_fail delivery_config_invalid
fi
if [ "${wla_sections_only}" = "true" ]; then
	# The two modes are exclusive: a full-report run branch is never a
	# sections-only one.
	if [ -n "${REPORT_BRANCH:-}" ]; then
		wla_deliver_fail report_branch_invalid
	fi
	REPORT_BRANCH="${WLA_DELIVER_SECTIONS_BRANCH:-}"
fi
REPORT_BRANCH="${REPORT_BRANCH:-}"
if ! [[ "${REPORT_BRANCH}" =~ ${WLA_DELIVER_BRANCH_RE} ]]; then
	wla_deliver_fail report_branch_invalid
fi
if [ "${wla_sections_only}" = "true" ]; then
	wla_sections_base="${WLA_DELIVER_SECTIONS_BASE_SHA:-}"
	if ! [[ "${wla_sections_base}" =~ ^[0-9a-f]{40}$ ]]; then
		wla_deliver_fail section_base_invalid "branch=${REPORT_BRANCH}"
	fi
fi
REPORT_FILE="${REPORT_FILE:-}"
if ! [[ "${REPORT_FILE}" =~ ${WLA_DELIVER_DOC_RE} ]]; then
	wla_deliver_fail report_file_invalid "branch=${REPORT_BRANCH}"
fi
# Fail closed: a PR opened with github.token starts no CI, so it could never
# get the required checks and merge.
if [ -z "${REPORT_PUSH_TOKEN:-}" ] || [ -z "${GH_TOKEN:-}" ]; then
	wla_deliver_fail token_missing "branch=${REPORT_BRANCH}"
fi

# --- 2. Authenticate git ----------------------------------------------------
# The checkout does not persist credentials; a one-shot helper reads the
# token from the env. The token is never echoed.
export GIT_CONFIG_COUNT=1
export GIT_CONFIG_KEY_0=credential.helper
export GIT_CONFIG_VALUE_0='!f() { printf "username=x-access-token\npassword=%s\n" "${REPORT_PUSH_TOKEN}"; }; f'

work_tmp="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/wla-report-delivery.XXXXXX")"
worktree_dir="${work_tmp}/wt"
wla_deliver_cleanup()
{
	if [ -d "${worktree_dir}" ]; then
		git worktree remove --force "${worktree_dir}" >/dev/null 2>&1 || true
	fi
	git worktree prune >/dev/null 2>&1 || true
	rm -rf "${work_tmp}"
}
trap wla_deliver_cleanup EXIT

# --- 3. List other open report PRs (one paginated call, fail open) ---------
gh_list_cmd=(gh)
if declare -F gh_retry >/dev/null 2>&1; then
	gh_list_cmd=(gh_retry gh)
fi
other_branches=()
declare -A seen_branches=()
pr_list_raw="${work_tmp}/open-prs.raw"
pr_list_json="${work_tmp}/open-prs.json"
if [ "${wla_sections_only}" = "true" ]; then
	# The listing only feeds the collision rename, which this mode skips.
	echo "INFO: sections-only delivery: no collision check against other report pull requests."
elif "${gh_list_cmd[@]}" api --paginate "repos/${GITHUB_REPOSITORY}/pulls?state=open&base=${TARGET_BRANCH}&per_page=100" \
	>"${pr_list_raw}" 2>"${work_tmp}/open-prs.err" \
	&& jq -s 'add // [] | if type == "array" then . else error("not an array") end' "${pr_list_raw}" >"${pr_list_json}" 2>/dev/null; then
	while IFS= read -r head_ref; do
		[[ "${head_ref}" =~ ${WLA_DELIVER_BRANCH_RE} ]] || continue
		[ "${head_ref}" = "${REPORT_BRANCH}" ] && continue
		[ -n "${seen_branches[${head_ref}]:-}" ] && continue
		seen_branches[${head_ref}]=1
		other_branches+=("${head_ref}")
	done < <(jq -r --arg repo "${GITHUB_REPOSITORY}" \
		'.[] | select(type == "object") | select((.head.repo.full_name // "") == $repo) | (.head.ref // empty) | strings' \
		"${pr_list_json}")
else
	wla_deliver_redact "${work_tmp}/open-prs.err"
	if [ "${#wla_config_files[@]}" -gt 0 ]; then
		# The config stream fails closed: without the listing the
		# earlier_config_pr_open guard cannot run (issue #11083).
		wla_deliver_fail pr_list_failed "branch=${REPORT_BRANCH}"
	fi
	echo "::warning::${WLA_DELIVER_PREFIX} outcome=degraded reason=pr_list_failed"
fi
if [ "${wla_sections_only}" != "true" ]; then
	echo "INFO: ${#other_branches[@]} other open report pull request branch(es) to check for collisions."
	if [ "${#other_branches[@]}" -gt 0 ]; then
		# An earlier run's report PR of this stream is still open (#10153 D10).
		echo "INFO: earlier_report_open=true"
		if [ "${#wla_config_files[@]}" -gt 0 ]; then
			# Two open PRs editing the same config file conflict, and the
			# later one would be built on a stale base (issue #11083).
			wla_deliver_fail earlier_config_pr_open "branch=${REPORT_BRANCH}"
		fi
	fi
fi

# --- 4. Fetch the base, the run branch and other report branches -----------
wla_deliver_spec()
{
	printf '+refs/heads/%s:refs/remotes/origin/%s' "$1" "$1"
}
fetch_specs=("$(wla_deliver_spec "${TARGET_BRANCH}")" "$(wla_deliver_spec "${REPORT_BRANCH}")")
for head_ref in ${other_branches[@]+"${other_branches[@]}"}; do
	fetch_specs+=("$(wla_deliver_spec "${head_ref}")")
done
fetch_log="${work_tmp}/fetch.log"
if [ "${wla_sections_only}" = "true" ]; then
	# Deep enough to reach the recorded base from the run branch tip and
	# from the current target tip. --depth counts from each fetched tip. A
	# combined fetch does not deepen the fetch-depth: 1 checkout's target tip
	# when that ref is already up to date, so the target is then deepened on
	# its own: --depth first, --deepen (relative to the shallow boundary) as
	# the fallback, since git versions differ in which one moves it.
	if ! git fetch --no-tags "--depth=${WLA_DELIVER_SECTIONS_FETCH_DEPTH}" origin "${fetch_specs[0]}" "${fetch_specs[1]}" >"${fetch_log}" 2>&1; then
		wla_deliver_redact "${fetch_log}"
		wla_deliver_fail fetch_failed "branch=${REPORT_BRANCH}"
	fi
	for wla_sections_deepen_flag in "--depth=${WLA_DELIVER_SECTIONS_FETCH_DEPTH}" "--deepen=${WLA_DELIVER_SECTIONS_FETCH_DEPTH}"; do
		if git merge-base --is-ancestor "${wla_sections_base}" "refs/remotes/origin/${TARGET_BRANCH}" 2>/dev/null; then
			break
		fi
		git fetch --no-tags "${wla_sections_deepen_flag}" origin "${fetch_specs[0]}" >>"${fetch_log}" 2>&1 || true
	done
elif ! git fetch --no-tags --depth=1 origin "${fetch_specs[@]}" >"${fetch_log}" 2>&1; then
	wla_deliver_redact "${fetch_log}"
	# One missing branch (a PR merged since the listing) fails the whole
	# fetch. The base and the run branch are required; others are optional.
	if ! git fetch --no-tags --depth=1 origin "${fetch_specs[0]}" "${fetch_specs[1]}" >"${fetch_log}" 2>&1; then
		wla_deliver_redact "${fetch_log}"
		wla_deliver_fail fetch_failed "branch=${REPORT_BRANCH}"
	fi
	echo "::warning::${WLA_DELIVER_PREFIX} outcome=degraded reason=fetch_partial"
	for head_ref in ${other_branches[@]+"${other_branches[@]}"}; do
		git fetch --no-tags --depth=1 origin "$(wla_deliver_spec "${head_ref}")" >/dev/null 2>&1 || true
	done
fi
run_ref="refs/remotes/origin/${REPORT_BRANCH}"
if ! git rev-parse --verify -q "${run_ref}^{commit}" >/dev/null; then
	wla_deliver_fail fetch_failed "branch=${REPORT_BRANCH}"
fi
if [ "${wla_sections_only}" = "true" ]; then
	# The base must sit on both the target and the run branch, so the PR's
	# merge base is the base and the PR diff is exactly the diff checked below.
	# The reason key stays section_base_invalid; this line tells a base the
	# fetch did not bring in apart from a base that is not an ancestor.
	if ! git cat-file -e "${wla_sections_base}^{commit}" 2>/dev/null; then
		echo "Recorded section base ${wla_sections_base} is not in the delivery checkout after a ${WLA_DELIVER_SECTIONS_FETCH_DEPTH}-commit fetch."
	fi
	if ! git merge-base --is-ancestor "${wla_sections_base}" "refs/remotes/origin/${TARGET_BRANCH}" 2>/dev/null \
		|| ! git merge-base --is-ancestor "${wla_sections_base}" "${run_ref}" 2>/dev/null; then
		# The fetch log (credentials masked) tells a failed deepen fetch apart
		# from a base that is genuinely not an ancestor.
		wla_deliver_redact "${fetch_log}"
		wla_deliver_fail section_base_invalid "branch=${REPORT_BRANCH}"
	fi
fi
collision_refs=()
for head_ref in "${TARGET_BRANCH}" ${other_branches[@]+"${other_branches[@]}"}; do
	if git rev-parse --verify -q "refs/remotes/origin/${head_ref}^{commit}" >/dev/null; then
		collision_refs+=("refs/remotes/origin/${head_ref}")
	fi
done

# --- 5. Temporary worktree at the run branch --------------------------------
if ! git worktree add --detach "${worktree_dir}" "${run_ref}" >"${work_tmp}/worktree.log" 2>&1; then
	wla_deliver_redact "${work_tmp}/worktree.log"
	wla_deliver_fail worktree_failed "branch=${REPORT_BRANCH}"
fi

# The run branch is written after LLM-driven steps: it may only change
# analysis docs (the report, its renames and purged docs). Compare it with
# the trusted checkout it forks from; an uncomputable diff also fails closed.
# Sections-only mode diffs against the recorded target tip instead, so
# commits that landed on the target since this checkout do not show up.
changed_paths_file="${work_tmp}/changed-paths.txt"
wla_diff_base="HEAD"
if [ "${wla_sections_only}" = "true" ]; then
	wla_diff_base="${wla_sections_base}"
fi
if ! git diff --no-renames --name-only "${wla_diff_base}" "${run_ref}" >"${changed_paths_file}" 2>/dev/null; then
	wla_deliver_fail unexpected_paths "branch=${REPORT_BRANCH}"
fi
if [ "${wla_sections_only}" = "true" ] && ! [ -s "${changed_paths_file}" ]; then
	wla_deliver_fail no_section_changes "branch=${REPORT_BRANCH}"
fi
while IFS= read -r changed_path; do
	if [ "${wla_sections_only}" != "true" ] && wla_deliver_is_config_file "${changed_path}"; then
		# A config file (issue #11083) may only be modified or added as a
		# regular file, never deleted or turned into a link or gitlink.
		changed_mode="$(git ls-tree --full-tree "${run_ref}" -- "${changed_path}" | awk '{print $1}')" || changed_mode="unreadable"
		if [ "${changed_mode}" != "100644" ]; then
			echo "Run branch changes config file '${changed_path}' to a deletion or non-regular file (mode ${changed_mode:-none})."
			wla_deliver_fail unexpected_paths "branch=${REPORT_BRANCH}"
		fi
		continue
	fi
	if [ "${wla_sections_only}" != "true" ] && wla_deliver_is_extra_file "${changed_path}"; then
		# An extra file (e.g. the audit cursor) may only be added or
		# modified as a regular file, never deleted or turned into a link.
		changed_mode="$(git ls-tree --full-tree "${run_ref}" -- "${changed_path}" | awk '{print $1}')" || changed_mode="unreadable"
		if [ "${changed_mode}" != "100644" ]; then
			echo "Run branch changes extra file '${changed_path}' to a deletion or non-regular file (mode ${changed_mode:-none})."
			wla_deliver_fail unexpected_paths "branch=${REPORT_BRANCH}"
		fi
		continue
	fi
	if ! [[ "${changed_path}" =~ ${WLA_DELIVER_DOC_RE} ]]; then
		echo "Run branch changes a path outside the analysis docs: ${changed_path}"
		wla_deliver_fail unexpected_paths "branch=${REPORT_BRANCH}"
	fi
	# Sections are appended to the report: no other doc may change.
	if [ "${wla_sections_only}" = "true" ] && [ "${changed_path}" != "${REPORT_FILE}" ]; then
		echo "Sections-only run branch changes a doc other than the report: ${changed_path}"
		wla_deliver_fail unexpected_paths "branch=${REPORT_BRANCH}"
	fi
	# A matching name is not enough: only a regular file (or a deletion of a
	# purged doc) may reach the PR, never a symlink or gitlink at a doc path.
	changed_mode="$(git ls-tree --full-tree "${run_ref}" -- "${changed_path}" | awk '{print $1}')" || changed_mode="unreadable"
	if [ -n "${changed_mode}" ] && [ "${changed_mode}" != "100644" ]; then
		echo "Run branch changes '${changed_path}' to a non-regular file (mode ${changed_mode})."
		wla_deliver_fail unexpected_paths "branch=${REPORT_BRANCH}"
	fi
	if [ "${wla_sections_only}" = "true" ] && [ -z "${changed_mode}" ]; then
		echo "Sections-only run branch deletes '${changed_path}'."
		wla_deliver_fail unexpected_paths "branch=${REPORT_BRANCH}"
	fi
done <"${changed_paths_file}"

# A rerun after an earlier rename: the rename commit names the new path.
if ! git cat-file -e "${run_ref}:${REPORT_FILE}" 2>/dev/null; then
	renamed_path="$(git log -1 --format=%B "${run_ref}" | sed -nE 's/^Report-file: (.*)$/\1/p' | tail -n 1)"
	if [[ "${renamed_path}" =~ ${WLA_DELIVER_DOC_RE} ]] && git cat-file -e "${run_ref}:${renamed_path}" 2>/dev/null; then
		echo "INFO: '${REPORT_FILE}' was already renamed to '${renamed_path}' on ${REPORT_BRANCH}."
		REPORT_FILE="${renamed_path}"
	else
		wla_deliver_fail report_file_missing "branch=${REPORT_BRANCH} file=${REPORT_FILE}"
	fi
fi

# --- 6. Rename on collision (committed locally; pushed after the lint) -----
wla_deliver_path_taken()
{
	local path="$1" ref
	for ref in "${collision_refs[@]}"; do
		if git cat-file -e "${ref}:${path}" 2>/dev/null; then
			return 0
		fi
	done
	return 1
}
renamed_from=""
# Sections-only mode: the report is on the target branch by design, so
# finding its path there must not create a -2 copy.
if [ "${wla_sections_only}" != "true" ] && wla_deliver_path_taken "${REPORT_FILE}"; then
	# The stem comes from the report path itself, so any dated stream works.
	if ! [[ "${REPORT_FILE}" =~ ^(analysis/[a-z0-9-]+-[0-9]{4}-[0-9]{2}-[0-9]{2})(-[0-9]+)?\.md$ ]]; then
		wla_deliver_fail report_file_invalid "branch=${REPORT_BRANCH}"
	fi
	report_base="${BASH_REMATCH[1]}"
	next_suffix=2
	while wla_deliver_path_taken "${report_base}-${next_suffix}.md" \
		|| git cat-file -e "${run_ref}:${report_base}-${next_suffix}.md" 2>/dev/null; do
		next_suffix=$((next_suffix + 1))
	done
	new_report_file="${report_base}-${next_suffix}.md"
	if ! [[ "${new_report_file}" =~ ${WLA_DELIVER_DOC_RE} ]]; then
		wla_deliver_fail report_file_invalid "branch=${REPORT_BRANCH}"
	fi
	git -C "${worktree_dir}" mv -- "${REPORT_FILE}" "${new_report_file}"
	git -C "${worktree_dir}" \
		-c user.name="github-actions[bot]" \
		-c user.email="github-actions[bot]@users.noreply.github.com" \
		commit -q -m "chore: rename workflow log analysis report to avoid collision" -m "Report-file: ${new_report_file}"
	echo "INFO: renamed '${REPORT_FILE}' to '${new_report_file}' (the path is taken on ${TARGET_BRANCH} or another open report branch)."
	renamed_from="${REPORT_FILE}"
	REPORT_FILE="${new_report_file}"
fi

# --- 7. PR body + auto-close lint (before any push) ------------------------
run_url="${GITHUB_SERVER_URL:-https://github.com}/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}"
wla_deliver_status()
{
	if [[ "${1:-}" =~ ^[a-z_]+$ ]]; then
		printf '%s' "$1"
	else
		printf 'not run'
	fi
}
wla_deliver_section_status()
{
	# $1 = section status output, $2 = the section job's result. The status is
	# set before the section push, so only a successful job confirms it.
	if [ -z "${2:-}" ] || [ "${2}" = "success" ]; then
		wla_deliver_status "${1:-}"
	elif [[ "${2}" =~ ^[a-z_]+$ ]]; then
		printf 'not confirmed (job %s)' "$2"
	else
		printf 'not confirmed'
	fi
}
purged_listed=()
purged_extra=0
for purged_doc in ${PURGED_DOCS:-}; do
	[[ "${purged_doc}" =~ ${WLA_DELIVER_DOC_RE} ]] || continue
	if [ "${#purged_listed[@]}" -ge "${WLA_DELIVER_MAX_PURGED_LISTED}" ]; then
		purged_extra=$((purged_extra + 1))
		continue
	fi
	purged_listed+=("${purged_doc}")
done
body_file="${work_tmp}/body.md"
{
	echo "Workflow log analysis report from run ${run_url}."
	echo ""
	echo "- Report: \`${REPORT_FILE}\`"
	if [ -n "${renamed_from}" ]; then
		echo "- Renamed from \`${renamed_from}\`, which is already taken on \`${TARGET_BRANCH}\` or another open report branch."
	fi
	echo "- Deep audit section: $(wla_deliver_section_status "${AUDIT_STATUS:-}" "${DEEP_AUDIT_RESULT:-}")"
	echo "- API redundancy section: $(wla_deliver_section_status "${API_REDUNDANCY_STATUS:-}" "${API_REDUNDANCY_RESULT:-}")"
	echo ""
	if [ "${#purged_listed[@]}" -gt 0 ]; then
		echo "Older analysis docs deleted by the retention purge (each one is already listed in \`analysis/recommendation-processing-report.md\`):"
		for purged_doc in "${purged_listed[@]}"; do
			echo "- \`${purged_doc}\`"
		done
		if [ "${purged_extra}" -gt 0 ]; then
			echo "- and ${purged_extra} more"
		fi
	else
		echo "No older analysis docs were deleted by the retention purge."
	fi
	echo ""
	echo "The default branch requires status checks and has no bypass actors, so the workflow opens this pull request instead of pushing the report directly. CI and the review workflow merge it."
} >"${body_file}"
if [ "${wla_default_stream}" != "true" ]; then
	# Another report stream (#10153): no deep-audit or API-redundancy sections.
	{
		echo "Issue/PR audit report from run ${run_url}."
		echo ""
		echo "- Report: \`${REPORT_FILE}\`"
		if [ -n "${renamed_from}" ]; then
			echo "- Renamed from \`${renamed_from}\`, which is already taken on \`${TARGET_BRANCH}\` or another open report branch."
		fi
		for wla_extra_file in ${wla_extra_files[@]+"${wla_extra_files[@]}"}; do
			echo "- State: \`${wla_extra_file}\`"
		done
		echo ""
		if [ "${#purged_listed[@]}" -gt 0 ]; then
			echo "Older reports deleted by the retention purge (each one is already listed in \`analysis/recommendation-processing-report.md\`):"
			for purged_doc in "${purged_listed[@]}"; do
				echo "- \`${purged_doc}\`"
			done
			if [ "${purged_extra}" -gt 0 ]; then
				echo "- and ${purged_extra} more"
			fi
		else
			echo "No older reports were deleted by the retention purge."
		fi
		echo ""
		echo "The default branch requires status checks and has no bypass actors, so the workflow opens this pull request instead of pushing the report directly. CI and the review workflow merge it."
	} >"${body_file}"
fi
if [ "${#wla_config_files[@]}" -gt 0 ]; then
	# Config stream (issue #11083): the web egress allowlist review.
	{
		echo "Web egress allowlist review from run ${run_url}."
		echo ""
		echo "- Report: \`${REPORT_FILE}\`"
		if [ -n "${renamed_from}" ]; then
			echo "- Renamed from \`${renamed_from}\`, which is already taken on \`${TARGET_BRANCH}\` or another open report branch."
		fi
		for wla_config_file in "${wla_config_files[@]}"; do
			echo "- Config: \`${wla_config_file}\`"
		done
		echo ""
		echo "The default branch requires status checks and has no bypass actors, so the workflow opens this pull request instead of pushing the change directly. CI and the review workflow merge it."
	} >"${body_file}"
fi
if [ "${wla_sections_only}" = "true" ]; then
	# The purge landed with the report (push mode) or did not run (PR mode).
	{
		echo "Workflow log analysis report sections from run ${run_url}."
		echo ""
		echo "- Report: \`${REPORT_FILE}\` (already on \`${TARGET_BRANCH}\`)"
		echo "- Deep audit section: $(wla_deliver_section_status "${AUDIT_STATUS:-}" "${DEEP_AUDIT_RESULT:-}")"
		echo "- API redundancy section: $(wla_deliver_section_status "${API_REDUNDANCY_STATUS:-}" "${API_REDUNDANCY_RESULT:-}")"
		echo ""
		echo "The default branch requires status checks and has no bypass actors, so the workflow opens this pull request instead of pushing the report directly. CI and the review workflow merge it."
	} >"${body_file}"
fi
if ! python3 "${SCRIPT_DIR}/lint_pr_body_auto_close.py" --pr-body-file "${body_file}" --repo "${GITHUB_REPOSITORY}"; then
	wla_deliver_fail pr_body_lint_failed "branch=${REPORT_BRANCH}"
fi

# --- 6b. Push the rename (branch only this run writes: fast-forward) -------
if [ -n "${renamed_from}" ]; then
	push_log="${work_tmp}/push.log"
	push_attempt=0
	push_max_attempts=3
	push_backoff_secs=5
	while : ; do
		push_attempt=$((push_attempt + 1))
		push_exit=0
		git -C "${worktree_dir}" push origin "HEAD:refs/heads/${REPORT_BRANCH}" >"${push_log}" 2>&1 || push_exit=$?
		wla_deliver_redact "${push_log}"
		if [ "${push_exit}" -eq 0 ]; then
			break
		fi
		if grep -qiE "${WLA_DELIVER_RULESET_RE}" "${push_log}"; then
			wla_deliver_fail push_rejected_by_ruleset "branch=${REPORT_BRANCH}"
		fi
		if [ "${push_attempt}" -ge "${push_max_attempts}" ]; then
			wla_deliver_fail push_failed "branch=${REPORT_BRANCH} rc=${push_exit}"
		fi
		echo "::warning::Report rename push attempt ${push_attempt} failed; retrying in ${push_backoff_secs}s."
		sleep "${push_backoff_secs}"
		push_backoff_secs=$((push_backoff_secs * 2))
	done
fi

# --- 8. Open the PR (one create; list fallback covers reruns) --------------
pr_title="chore: add workflow log analysis report ($(basename "${REPORT_FILE}"))"
if [ "${wla_sections_only}" = "true" ]; then
	pr_title="chore: add workflow log analysis report sections ($(basename "${REPORT_FILE}"))"
elif [ "${#wla_config_files[@]}" -gt 0 ]; then
	pr_title="chore(web-egress): probation review ($(basename "${REPORT_FILE}"))"
elif [ "${wla_default_stream}" != "true" ]; then
	pr_title="chore: add issue/PR audit report ($(basename "${REPORT_FILE}"))"
fi
create_err="${work_tmp}/create.err"
pr_number=""
if create_out="$(gh pr create --repo "${GITHUB_REPOSITORY}" --base "${TARGET_BRANCH}" --head "${REPORT_BRANCH}" --title "${pr_title}" --body-file "${body_file}" 2>"${create_err}")"; then
	pr_number="$(printf '%s\n' "${create_out}" | sed -nE 's#.*/pull/([0-9]+).*#\1#p' | tail -n 1)"
fi
if ! [[ "${pr_number}" =~ ^[0-9]+$ ]]; then
	pr_number="$(gh pr list --repo "${GITHUB_REPOSITORY}" --head "${REPORT_BRANCH}" --state open --json number --jq '.[0].number // empty' 2>/dev/null || true)"
fi
if ! [[ "${pr_number}" =~ ^[0-9]+$ ]]; then
	wla_deliver_redact "${create_err}"
	wla_deliver_fail pr_create_failed "branch=${REPORT_BRANCH}"
fi

# --- 9. Report ---------------------------------------------------------------
# The branch stays after the PR opens (the ruleset blocks deletion).
echo "${WLA_DELIVER_PREFIX} outcome=pr_opened branch=${REPORT_BRANCH} pr=${pr_number} file=${REPORT_FILE}"
if [ -n "${GITHUB_OUTPUT:-}" ]; then
	{
		echo "pr_number=${pr_number}"
		echo "report_file=${REPORT_FILE}"
	} >>"${GITHUB_OUTPUT}"
fi
