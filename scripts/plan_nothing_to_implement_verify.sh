#!/usr/bin/env bash
# Verify a "nothing to implement" planning block and close the issue when the
# listed tests pass on the planning ref (issue #10015, Phase 8a of
# docs/plans/pipeline-human-wait-elimination-plan.md, Refs #9650).
#
# Step body of plan.yml "Verify nothing-to-implement block"
# (id: nothing_to_implement_verify). The step runs this file from the trusted
# workflow-source checkout (.codex-workflow-src/scripts/), never from the
# issue checkout, so its siblings (acceptance_check.py, heal_reproduce.sh,
# prepush_test_gate_run.sh, codex_isolated_exec.sh, gh_helpers.sh) are the
# same trusted SCRIPT_REF copies.
#
# Flow (always exits 0; any failure keeps today's blocked comment):
#   1. Only the exact planner reason
#      "work is already on the planning ref; nothing to implement" is handled
#      (same literal as UNBLOCK_NOTHING_TO_IMPLEMENT_REASON in
#      scripts/unblock_judge.sh). Any other reason: no output, no log.
#   2. PLAN_NOTHING_TO_IMPLEMENT_VERIFY_ENABLED off: outcome=skipped.
#   3. acceptance_check.py verify-targets picks the tests: the plan's
#      ACCEPTANCE test lines, else tests/ paths in the issue body. Whole files
#      are narrowed to the node ids the plan or issue names (issue #11045);
#      an unnamed whole file with more than
#      PLAN_NOTHING_TO_IMPLEMENT_VERIFY_MAX_FILE_TESTS top-level tests is
#      skipped (unverified_large_file). Nothing left to run but something
#      skipped ends blocked reason=timeout detail=unverified_large_file.
#   4. heal_reproduce.sh runs them in the credential-free gate container
#      with the planning HEAD as both tested commit and baseline, budget
#      PLAN_NOTHING_TO_IMPLEMENT_VERIFY_TIMEOUT_SECS (outer kill +300 s).
#   5. Every listed test must be not_reproduced/passes_at_failing_sha.
#      When the only non-passing tests are not_reproduced/pre_existing (no
#      unverified or timeout test), it ends blocked reason=env_red (#10720).
#      Failed notes carry the detail, e.g. "(failed: regression)"; timeout
#      notes have no detail token and stay "(timeout)".
#      A pass with skipped large files ends blocked reason=partial
#      detail=unverified_large_file; the note names the skipped files.
#   6. On pass: marker comment, close as completed, then the label swap (as
#      implement.yml Guard 0), delete the progress comment. No Telegram page.
#
# Env (each defaulted here):
#   PLAN_NOTHING_TO_IMPLEMENT_VERIFY_ENABLED  default true; 1/true/yes/on = on
#   ISSUE_NUMBER, BLOCKED_REASON, CODEX_OUTPUT_FILE, ISSUE_META_FILE  inputs
#   REPOSITORY                  default ${GITHUB_REPOSITORY}
#   REPO_DIR                    planning checkout, default ${GITHUB_WORKSPACE:-$PWD}
#   RUN_URL                     run link (default empty)
#   PLAN_PROGRESS_COMMENT_ID    progress comment to delete (default empty)
#   GITHUB_OUTPUT               step outputs (default /dev/null)
#   PLAN_NOTHING_TO_IMPLEMENT_VERIFY_ACCEPTANCE_HELPER  default acceptance_check.py next to this script
#   PLAN_NOTHING_TO_IMPLEMENT_VERIFY_REPRODUCE_SCRIPT   default heal_reproduce.sh next to this script
#   PLAN_NOTHING_TO_IMPLEMENT_VERIFY_TIMEOUT_SECS       default 600 (5..3600, else 600;
#                               heal_reproduce.sh's range); outer kill = value + 300 (issue #11045)
#   PLAN_NOTHING_TO_IMPLEMENT_VERIFY_MAX_FILE_TESTS     default 300 (0 = no cap; 0..999999,
#                               else 300); top-level tests above which an unnamed
#                               whole-file target is skipped (issue #11045)
#
# Outputs: outcome=closed|blocked|skipped, note=<one line, at most 300 chars>.
# Log (once per matching run):
#   PLAN_NOTHING_TO_IMPLEMENT issue=<n> outcome=closed|blocked|skipped
#     reason=passed|no_tests|failed|timeout|disabled|env_red|partial tests=<k>
#     targets=file|node|none skipped_large=<n>[ detail=<[a-z_]+>]
#   tests=<k> counts the runnable targets after narrowing and skipping.
set -uo pipefail

PNTI_REASON_LITERAL="work is already on the planning ref; nothing to implement"
pnti_self="$(realpath -e "${BASH_SOURCE[0]}" 2>/dev/null)" || pnti_self="${BASH_SOURCE[0]}"
pnti_dir="$(dirname "${pnti_self}")"

pnti_issue="${ISSUE_NUMBER:-}"
pnti_reason="${BLOCKED_REASON:-}"
pnti_repo="${REPOSITORY:-${GITHUB_REPOSITORY:-}}"
pnti_repo_dir="${REPO_DIR:-${GITHUB_WORKSPACE:-$PWD}}"
pnti_run_url="${RUN_URL:-}"
pnti_progress_id="${PLAN_PROGRESS_COMMENT_ID:-}"
pnti_output="${GITHUB_OUTPUT:-/dev/null}"
pnti_helper="${PLAN_NOTHING_TO_IMPLEMENT_VERIFY_ACCEPTANCE_HELPER:-${pnti_dir}/acceptance_check.py}"
pnti_reproduce="${PLAN_NOTHING_TO_IMPLEMENT_VERIFY_REPRODUCE_SCRIPT:-${pnti_dir}/heal_reproduce.sh}"
pnti_tmp_base="${RUNNER_TEMP:-${TMPDIR:-/tmp}}"
pnti_work=""
pnti_targets_kind="none"
pnti_skipped_count=0
pnti_skipped_file=""

# Budget (issue #11045): 5..3600 s (the range heal_reproduce.sh accepts for
# WORKFLOW_HEAL_REPRODUCE_TIMEOUT_SECS), anything else falls back to 600.
pnti_timeout_secs="${PLAN_NOTHING_TO_IMPLEMENT_VERIFY_TIMEOUT_SECS:-600}"
if ! [[ "${pnti_timeout_secs}" =~ ^([5-9]|[1-9][0-9]{1,3})$ ]] || [ "${pnti_timeout_secs}" -gt 3600 ]; then
	pnti_timeout_secs=600
fi
pnti_outer_timeout=$((pnti_timeout_secs + 300))
# Whole-file size cap (issue #11045): 0 turns it off, invalid falls back to 300.
pnti_max_file_tests="${PLAN_NOTHING_TO_IMPLEMENT_VERIFY_MAX_FILE_TESTS:-300}"
if [[ "${pnti_max_file_tests}" =~ ^[0-9]{1,6}$ ]]; then
	pnti_max_file_tests=$((10#${pnti_max_file_tests}))
else
	pnti_max_file_tests=300
fi

# 1. Exact reason only (trailing whitespace and CR removed).
pnti_reason="${pnti_reason//$'\r'/}"
pnti_reason="${pnti_reason%"${pnti_reason##*[![:space:]]}"}"
if [ "${pnti_reason}" != "${PNTI_REASON_LITERAL}" ]; then
	exit 0
fi

if ! [[ "${pnti_issue}" =~ ^[1-9][0-9]{0,9}$ ]]; then
	pnti_issue="0"
fi

pnti_cleanup()
{
	if [ -n "${pnti_work}" ] && [ -d "${pnti_work}" ]; then
		rm -rf "${pnti_work}"
	fi
}
trap pnti_cleanup EXIT

# Single-line, control-character-free output value.
pnti_one_line()
{
	printf '%s' "$1" | tr -d '\000-\037\177' | cut -c1-300
}

pnti_finish()
{
	local outcome="$1" reason="$2" count="$3" detail="${4:-}" note="${5:-}"
	local kind
	case "${pnti_targets_kind}" in
		file|node|none) kind="${pnti_targets_kind}" ;;
		*) kind="none" ;;
	esac
	[[ "${pnti_skipped_count}" =~ ^[0-9]+$ ]] || pnti_skipped_count=0
	local line="PLAN_NOTHING_TO_IMPLEMENT issue=${pnti_issue} outcome=${outcome} reason=${reason} tests=${count}"
	line+=" targets=${kind} skipped_large=${pnti_skipped_count}"
	detail="$(printf '%s' "${detail}" | tr -cd 'a-z_')"
	if [ -n "${detail}" ]; then
		line+=" detail=${detail}"
	fi
	echo "${line}"
	{
		printf 'outcome=%s\n' "${outcome}"
		printf 'note=%s\n' "$(pnti_one_line "${note}")"
	} >> "${pnti_output}" 2>/dev/null || true
	exit 0
}

# 2. Switch (parsed like PLAN_SELF_CHECK_ENABLED: 1/true/yes/on = on).
case "$(printf '%s' "${PLAN_NOTHING_TO_IMPLEMENT_VERIFY_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
	""|1|true|yes|on) ;;
	*) pnti_finish skipped disabled 0 ;;
esac

pnti_note_failed()
{
	# Optional $3 is the detail token; with it the note reads "(failed: regression)".
	# The leading text up to "(" is unchanged so existing readers keep matching.
	local pnti_note_detail
	pnti_note_detail="$(printf '%s' "${3:-}" | tr -cd 'a-z_' | cut -c1-64)"
	if [ -n "${pnti_note_detail}" ]; then
		printf 'Verify: %s listed test(s) did not all pass on the planning ref (%s: %s); the block stays.' "$1" "$2" "${pnti_note_detail}"
	else
		printf 'Verify: %s listed test(s) did not all pass on the planning ref (%s); the block stays.' "$1" "$2"
	fi
}
# The env_red note must never contain the pass phrase that
# scripts/unblock_judge.sh unblock_nothing_to_implement_verified matches.
pnti_note_env_red()
{
	printf 'Verify: %s listed test(s) also fail in the gate container on the planning ref (pre_existing); this does not show missing work; the block stays.' "$1"
}
# Partial pass (issue #11045): the listed tests passed but large files were
# skipped. The note carries "did not all pass on the planning ref (timeout:"
# so scripts/unblock_judge.sh unblock_nothing_to_implement_verify_failed holds
# the block (#10728); a note matching neither judge pattern would be closed.
# It never contains the pass-but-close-failed phrase that
# unblock_nothing_to_implement_verified matches.
# The paths go last, so the 300-character cut only shortens the list.
pnti_note_partial()
{
	local pnti_partial_paths=""
	if [ -n "${3:-}" ] && [ -f "$3" ]; then
		pnti_partial_paths="$(tr '\n' ' ' < "$3" | tr -d '`\000-\037\177')"
		pnti_partial_paths="${pnti_partial_paths%"${pnti_partial_paths##*[![:space:]]}"}"
	fi
	printf 'Verify: %s test(s) passed, but %s large test file(s) were not run, so the tests did not all pass on the planning ref (timeout: unverified_large_file); the block stays: %s' "$1" "$2" "${pnti_partial_paths}"
}
# env_red with skipped large files (issue #11045): the runnable tests also
# fail on the planning ref (pre_existing) and large files were not run. Like
# pnti_note_partial it carries "did not all pass on the planning ref
# (timeout:" so the unblock judge holds the block instead of closing it (the
# plain env_red note would be closed), and it never contains the
# pass-but-close-failed phrase. The paths go last.
pnti_note_partial_env_red()
{
	local pnti_partial_env_red_paths=""
	if [ -n "${3:-}" ] && [ -f "$3" ]; then
		pnti_partial_env_red_paths="$(tr '\n' ' ' < "$3" | tr -d '`\000-\037\177')"
		pnti_partial_env_red_paths="${pnti_partial_env_red_paths%"${pnti_partial_env_red_paths##*[![:space:]]}"}"
	fi
	printf 'Verify: %s listed test(s) also fail in the gate container (pre_existing) and %s large test file(s) were not run, so the tests did not all pass on the planning ref (timeout: unverified_large_file); the block stays: %s' "$1" "$2" "${pnti_partial_env_red_paths}"
}
PNTI_NOTE_NO_TESTS="Verify: no tests found in the plan's ACCEPTANCE lines or the issue body; the block stays."

pnti_work="$(mktemp -d "${pnti_tmp_base}/plan-nti-verify.XXXXXX" 2>/dev/null)" || pnti_work=""
if [ -z "${pnti_work}" ] || [ ! -d "${pnti_work}" ]; then
	pnti_finish blocked no_tests 0 tmp_unavailable "${PNTI_NOTE_NO_TESTS}"
fi

# 3. Targets.
pnti_targets_json="${pnti_work}/targets.json"
pnti_tests_file="${pnti_work}/tests.txt"
pnti_issue_json="${ISSUE_META_FILE:-}"
if [ -z "${pnti_issue_json}" ] || [ ! -f "${pnti_issue_json}" ]; then
	pnti_issue_json="${pnti_work}/issue_empty.json"
	printf '{}\n' > "${pnti_issue_json}"
fi
pnti_plan_file="${CODEX_OUTPUT_FILE:-}"
if [ -z "${pnti_plan_file}" ] || [ ! -f "${pnti_plan_file}" ]; then
	pnti_plan_file="${pnti_work}/plan_empty.txt"
	: > "${pnti_plan_file}"
fi
if [ ! -f "${pnti_helper}" ] || [ -L "${pnti_helper}" ]; then
	pnti_finish blocked no_tests 0 helper_absent "${PNTI_NOTE_NO_TESTS}"
fi
if ! PYTHONDONTWRITEBYTECODE=1 python3 -I -B "${pnti_helper}" verify-targets --plan-file "${pnti_plan_file}" \
	--issue-json "${pnti_issue_json}" --repo-root "${pnti_repo_dir}" --out "${pnti_targets_json}" \
	--max-file-tests "${pnti_max_file_tests}" >/dev/null 2>&1; then
	pnti_finish blocked no_tests 0 helper_absent "${PNTI_NOTE_NO_TESTS}"
fi
if ! jq -r '.tests[]? | select(type == "string")' "${pnti_targets_json}" > "${pnti_tests_file}" 2>/dev/null; then
	: > "${pnti_tests_file}"
fi
pnti_count="$(grep -c . "${pnti_tests_file}" 2>/dev/null)" || pnti_count=0
[[ "${pnti_count}" =~ ^[0-9]+$ ]] || pnti_count=0
pnti_skipped_file="${pnti_work}/skipped.txt"
if ! jq -r '.skipped_large[]? | select(type == "string")' "${pnti_targets_json}" > "${pnti_skipped_file}" 2>/dev/null; then
	: > "${pnti_skipped_file}"
fi
pnti_skipped_count="$(grep -c . "${pnti_skipped_file}" 2>/dev/null)" || pnti_skipped_count=0
[[ "${pnti_skipped_count}" =~ ^[0-9]+$ ]] || pnti_skipped_count=0
pnti_targets_kind="$(jq -r 'if (.targets | type) == "string" then .targets else "none" end' "${pnti_targets_json}" 2>/dev/null)" || pnti_targets_kind="none"
case "${pnti_targets_kind}" in
	file|node|none) ;;
	*) pnti_targets_kind="none" ;;
esac
if [ "${pnti_count}" -eq 0 ] && [ "${pnti_skipped_count}" -gt 0 ]; then
	# Every target was a large unnamed file: today's timeout path (issue #11045).
	pnti_finish blocked timeout 0 unverified_large_file "$(pnti_note_failed "${pnti_skipped_count}" timeout)"
fi
if [ "${pnti_count}" -eq 0 ]; then
	pnti_finish blocked no_tests 0 "" "${PNTI_NOTE_NO_TESTS}"
fi

# 4. Run the tests: planning HEAD as tested commit and baseline.
pnti_head="$(git -c core.fsmonitor=false -c core.hooksPath=/dev/null -C "${pnti_repo_dir}" rev-parse --verify --quiet 'HEAD^{commit}' 2>/dev/null)" || pnti_head=""
if ! [[ "${pnti_head}" =~ ^[0-9a-f]{40}$ ]]; then
	pnti_finish blocked failed "${pnti_count}" head_unavailable "$(pnti_note_failed "${pnti_count}" failed head_unavailable)"
fi
if [ ! -f "${pnti_reproduce}" ] || [ -L "${pnti_reproduce}" ]; then
	pnti_finish blocked failed "${pnti_count}" support_missing "$(pnti_note_failed "${pnti_count}" failed support_missing)"
fi
pnti_repro_json="${pnti_work}/repro.json"
WORKFLOW_HEAL_REPRODUCE_TIMEOUT_SECS="${pnti_timeout_secs}" timeout --kill-after=30s "${pnti_outer_timeout}" \
	bash "${pnti_reproduce}" --tests-file "${pnti_tests_file}" --sha "${pnti_head}" --baseline "${pnti_head}" \
	--repo "${pnti_repo_dir}" --out "${pnti_repro_json}" >/dev/null 2>&1
pnti_rc=$?

# 5. Decide.
if [ "${pnti_rc}" -eq 124 ] || [ "${pnti_rc}" -eq 137 ]; then
	pnti_finish blocked timeout "${pnti_count}" "" "$(pnti_note_failed "${pnti_count}" timeout)"
fi
pnti_verdict="$(jq -r --argjson want "${pnti_count}" '
	if (type != "object") or (.schema != "heal_repro.v1") then "failed:invalid_result"
	elif ((.reason // "") == "timeout") or any(.tests[]?; (.reason // "") == "timeout") then "timeout:"
	elif ((.tests | type) != "array") or ((.tests | length) == 0) then "failed:" + ((.reason // "no_tests") | tostring)
	elif (.tests | length) != $want then "failed:count_mismatch"
	elif all(.tests[]; (.status == "not_reproduced") and (.reason == "passes_at_failing_sha")) then "passed:"
	# AUD-001 (analysis/issue-pr-audit-2026-12-05.md, #10720): the container also
	# fails these tests on the planning ref; env_red, not failed. Earlier branches
	# already enforce schema, non-empty list, count and no timeout.
	elif all(.tests[]; (.status == "not_reproduced") and ((.reason == "passes_at_failing_sha") or (.reason == "pre_existing")))
		then "env_red:" + ([.tests[] | select(.reason == "pre_existing")] | length | tostring)
	elif any(.tests[]; .status == "unverified") then "failed:" + ([.tests[] | select(.status == "unverified") | (.reason // "unverified") | tostring][0])
	# Detail: the first failure that is neither a pass nor pre_existing (the
	# one that is not explained by the environment), e.g. "regression".
	else "failed:" + ([.tests[] | select(((.status == "not_reproduced") and ((.reason == "passes_at_failing_sha") or (.reason == "pre_existing"))) | not) | (.reason // .status // "failed") | tostring][0] // "")
	end' "${pnti_repro_json}" 2>/dev/null)" || pnti_verdict="failed:invalid_result"
[ -n "${pnti_verdict}" ] || pnti_verdict="failed:invalid_result"
pnti_kind="${pnti_verdict%%:*}"
pnti_detail="$(printf '%s' "${pnti_verdict#*:}" | tr -cd 'a-z_' | cut -c1-64)"
case "${pnti_kind}" in
	passed)
		# Large files were skipped: a partial pass never closes (issue #11045).
		if [ "${pnti_skipped_count}" -gt 0 ]; then
			pnti_finish blocked partial "${pnti_count}" unverified_large_file \
				"$(pnti_note_partial "${pnti_count}" "${pnti_skipped_count}" "${pnti_skipped_file}")"
		fi ;;
	env_red)
		pnti_env_red_count="${pnti_verdict#env_red:}"
		[[ "${pnti_env_red_count}" =~ ^[1-9][0-9]{0,3}$ ]] || pnti_env_red_count="${pnti_count}"
		# Large files were skipped: a partial run never closes (issue #11045).
		if [ "${pnti_skipped_count}" -gt 0 ]; then
			pnti_finish blocked partial "${pnti_count}" unverified_large_file \
				"$(pnti_note_partial_env_red "${pnti_env_red_count}" "${pnti_skipped_count}" "${pnti_skipped_file}")"
		fi
		pnti_finish blocked env_red "${pnti_count}" "" "$(pnti_note_env_red "${pnti_env_red_count}")" ;;
	timeout) pnti_finish blocked timeout "${pnti_count}" "${pnti_detail}" "$(pnti_note_failed "${pnti_count}" timeout "${pnti_detail}")" ;;
	*) pnti_finish blocked failed "${pnti_count}" "${pnti_detail}" "$(pnti_note_failed "${pnti_count}" failed "${pnti_detail}")" ;;
esac

# 6. Close on pass: comment, close, labels.
pnti_note_failed_pass="Verify: ${pnti_count} test(s) passed on the planning ref, but the issue could not be closed automatically; the block stays."
if [ -z "${pnti_repo}" ] || [ "${pnti_issue}" = "0" ]; then
	pnti_finish blocked passed "${pnti_count}" comment_failed "${pnti_note_failed_pass}"
fi
# shellcheck source=/dev/null
source "${pnti_dir}/gh_helpers.sh" >/dev/null 2>&1 || true
type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }

pnti_list=""
while IFS= read -r pnti_test || [ -n "${pnti_test}" ]; do
	pnti_test="$(printf '%s' "${pnti_test}" | tr -d '`\000-\037\177' | cut -c1-300)"
	[ -n "${pnti_test}" ] || continue
	pnti_list+="- \`${pnti_test}\`"$'\n'
done < "${pnti_tests_file}"
pnti_body="$(printf '%s\n' \
	'✅ **Already implemented — verified.**' \
	'' \
	'Planning found the requested work already present on the planning ref, and the listed tests passed there:' \
	'' \
	"${pnti_list%$'\n'}" \
	'' \
	"Run: ${pnti_run_url}" \
	'' \
	"<!-- ai:implement-success-noop:v1 issue=${pnti_issue} -->")"
if ! gh_retry gh api "repos/${pnti_repo}/issues/${pnti_issue}/comments" -f body="${pnti_body}" >/dev/null 2>&1; then
	pnti_finish blocked passed "${pnti_count}" comment_failed "${pnti_note_failed_pass}"
fi

# Close before labelling (as scripts/check_failure_triage.sh does): a failed
# close leaves the labels untouched, so an open issue never carries the
# terminal ai:closed label (orchestrate_lib.py checks ai:closed before phase
# labels and would read the still-blocked issue as closed).
if ! gh_retry gh issue close "${pnti_issue}" --repo "${pnti_repo}" --reason completed >/dev/null 2>&1; then
	# The marker comment exists; the Phase 8b judge closes the issue from it.
	pnti_finish blocked passed "${pnti_count}" close_failed "${pnti_note_failed_pass}"
fi

gh_retry gh label create 'ai:closed' --repo "${pnti_repo}" \
	--color '6b7280' --description 'Issue closed by automation (superseded, duplicated, or already complete)' \
	>/dev/null 2>&1 || true
# The issue is already closed (terminal for the orchestrator); a failed label
# swap is only a warning.
gh_retry gh issue edit "${pnti_issue}" --repo "${pnti_repo}" \
	--remove-label 'ai:done' --remove-label 'ai:implementing' \
	--remove-label 'ai:planning' --remove-label 'ai:clarification' \
	--remove-label 'ai:awaiting-approval' --remove-label 'ai:ready-to-merge' \
	--remove-label 'ai:implementation-failed' --remove-label 'ai:blocked' \
	--add-label 'ai:closed' >/dev/null 2>&1 || \
gh_retry gh issue edit "${pnti_issue}" --repo "${pnti_repo}" \
	--add-label 'ai:closed' >/dev/null 2>&1 || \
echo "::warning::issue #${pnti_issue} is closed but its labels could not be swapped to ai:closed"

if [[ "${pnti_progress_id}" =~ ^[0-9]+$ ]]; then
	gh_retry gh api -X DELETE "repos/${pnti_repo}/issues/comments/${pnti_progress_id}" >/dev/null 2>&1 || true
fi

pnti_finish closed passed "${pnti_count}" "" "Verify: ${pnti_count} test(s) passed on the planning ref; issue closed as completed."
