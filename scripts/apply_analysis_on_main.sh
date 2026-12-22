#!/usr/bin/env bash
# apply_analysis_on_main.sh — hand ONE pending analysis doc to the orchestrator.
#
# The unattended equivalent of the interactive `/apply-analysis` command,
# limited to a single source doc per dispatch. Two callers:
#
#   * scripts/promote_main_cycle.sh (the daily promote cycle) dispatches the
#     PROVING run with APPLY_ANALYSIS_ROLE=proving after the smoke gate passed.
#   * The orchestrator poller dispatches the VERIFYING run with
#     APPLY_ANALYSIS_ROLE=verifying once the proving run has merged.
#
# The project is bound at dispatch time: orchestrate.yml's optional
# `tracking_labels` / `tracking_comment` inputs apply the tracking label and
# post the marker comment when the tracking issue is created, so nothing here
# has to guess which (model-titled) tracking issue is its own.
#
# Decision order (every exit is a logged, stable prefix):
#   APPLY_ANALYSIS_SKIPPED reason=disabled                   kill switch
#   APPLY_ANALYSIS_SKIPPED reason=project_in_flight          an open tracking issue
#                                                            still carries the label
#                                                            and has progressed in the
#                                                            last APPLY_ANALYSIS_STALL_HOURS
#                                                            (or the stall check failed:
#                                                            APPLY_ANALYSIS_STALL_CHECK
#                                                            outcome=failed reason=stall_check_failed)
#   APPLY_ANALYSIS_SKIPPED reason=projects_at_cap            every in-flight project is
#                                                            stalled, but
#                                                            APPLY_ANALYSIS_MAX_PROJECTS are
#                                                            already open (#11400)
#   APPLY_ANALYSIS_SKIPPED reason=orchestrate_run_in_flight  the orchestrator
#                                                            workflow is queued or
#                                                            running (its tracking
#                                                            issue does not exist yet)
#   APPLY_ANALYSIS_SKIPPED reason=no_docs                    nothing under the glob
#   APPLY_ANALYSIS_SKIPPED reason=all_docs_processed         every doc is recorded in
#                                                            the processing report or
#                                                            was dispatched before
#   APPLY_ANALYSIS_SKIPPED reason=scan_capped_behind_markers searches=<n>
#                                                            the scan stopped after
#                                                            APPLY_ANALYSIS_MAX_MARKER_SEARCHES
#                                                            marker-skipped docs with
#                                                            older docs unexamined and
#                                                            no doc printed
#   APPLY_ANALYSIS_SKIPPED reason=source_doc_removed         every unprocessed doc was
#                                                            already deleted on the
#                                                            dispatch branch tip
#                                                            (APPLY_ANALYSIS_DOC_GONE
#                                                            names each one)
#   APPLY_ANALYSIS_SKIPPED reason=guard_unavailable          the dispatch-history
#                                                            search, a candidate's
#                                                            comment read, or the
#                                                            workflow-runs list
#                                                            failed; fail closed
#   APPLY_ANALYSIS_CANDIDATES count=<n> docs=<a,b>           list-only mode; ends with
#                                                            ` capped_behind_markers=true`
#                                                            when the marker cap stopped
#                                                            the scan
#   APPLY_ANALYSIS_IN_FLIGHT_DOCS count=<n> docs=<a,b>       in-flight-docs mode
#   APPLY_ANALYSIS_DISPATCHED doc=<path> role=<role>
#   APPLY_ANALYSIS_DISPATCHED reason=in_flight_stalled stalled=<n,...> idle_hours=<h>
#                                                            second line after a dispatch
#                                                            the stall rule let through
#   APPLY_ANALYSIS_STALL_CHECK outcome=ok|failed|disabled ... stall check result
#                                                            (dispatch mode and
#                                                            stall-check-only mode)
#   APPLY_ANALYSIS_CANDIDATE_CAP raised_to=<n> reason=promote_cycle_min_docs
#                                                            (stderr) PROMOTE_CYCLE_MIN_DOCS
#                                                            raised the candidate cap
#
# Loop guard: the marker comment carries "apply-analysis-source-doc: <path>";
# before dispatching a doc the script searches tracking issues (open or
# closed) for that marker and skips docs dispatched before, whatever the
# outcome. A project that failed, or merged without deleting its doc, is a
# human decision, not a credit burner.
#
# API calls per run (§15): 1 issue list, 1 workflow-runs list, then per
# scanned doc 1 search plus 1 issue-comments read per search hit (the
# trusted-author check; up to 20 hits per doc), and 1 dispatch. The scan is
# bounded (plan P6 step 3, Refs #9116): it prints at most the effective
# candidate cap (APPLY_ANALYSIS_MAX_CANDIDATES, raised to
# PROMOTE_CYCLE_MIN_DOCS when larger) and stops after
# APPLY_ANALYSIS_MAX_MARKER_SEARCHES marker-skipped docs, so a run makes at
# most cap + marker cap search/issues calls (3 + 20 = 23 at the defaults) and
# up to 20 comment reads per searched doc (460 at the defaults), plus one
# contents read per printed doc checked on the dispatch branch tip (normally
# 1). A failed lookup still fails closed (guard_unavailable).
#
# Branch-tip check: a promote cycle reads the docs from the checkout it pinned
# when it started, but the daily log analysis purges reports older than its
# retention window from main in the meantime. Project #7021 was dispatched at
# 02:59 on 2026-10-10 for analysis/workflow-optimization-2026-09-09.md, which
# the 01:03 purge had already deleted, and its plan blocked with "source doc
# unavailable" (issue #7022). A doc must still exist on GITHUB_REF_NAME's tip
# before it is dispatched; a removed doc logs APPLY_ANALYSIS_DOC_GONE and the
# next unprocessed doc is tried.
#
# In-flight-docs mode (APPLY_ANALYSIS_IN_FLIGHT_DOCS=true) prints, one per
# line, every doc a trusted marker comment on an OPEN tracking issue names,
# so the log analysis purge can keep the docs live projects still read: 1 issue
# list call per page, 1 comments read per page per open tracking issue, and 1
# orchestrator runs read. Exit 2 when any read fails, or while an orchestrator
# run is queued or running (a just-dispatched project's tracking issue and
# marker comment do not exist until that run creates them).
#
# Environment (all optional unless stated):
#   GITHUB_REPOSITORY (required)  owner/repo
#   GH_TOKEN (required)           token able to dispatch workflows
#   GITHUB_REF_NAME               branch to dispatch on (default: main)
#   GITHUB_SHA                    commit the docs were read at
#   GITHUB_SERVER_URL             default https://github.com
#   GITHUB_RUN_ID                 for the "dispatched by" line
#   GITHUB_OUTPUT                 receives dispatched=/doc=/role=/candidate_count=
#   APPLY_ANALYSIS_ON_MAIN_ENABLED             default true
#   APPLY_ANALYSIS_ROLE                        proving (default) | verifying
#   APPLY_ANALYSIS_CYCLE_BASELINE_SHA          main tip when the cycle started (marker line)
#   APPLY_ANALYSIS_SMOKE_SHA                   main tip the smoke gate ran on (marker line)
#   APPLY_ANALYSIS_PROMOTE_SHA                 commit a verifying run promotes (marker line)
#   APPLY_ANALYSIS_PROVING_MERGE_SHA           the proving run's merge commit (marker line)
#   APPLY_ANALYSIS_PINNED                      true: the cycle is pinned to the frozen
#                                              promote-candidate branch (default false);
#                                              adds the apply-analysis-pinned marker line
#   APPLY_ANALYSIS_CONCURRENT                  true: the verifying run is dispatched alongside a
#                                              still-active proving run of a pinned cycle
#                                              (default false; promote-cycle P1); adds the
#                                              apply-analysis-concurrent marker line. Ignored
#                                              (with a warning) unless APPLY_ANALYSIS_PINNED is true
#   APPLY_ANALYSIS_IN_FLIGHT_EXCLUDE_ISSUE     tracking issue number the in-flight
#                                              guard ignores (the completing proving run)
#   APPLY_ANALYSIS_LIST_ONLY                   true: print the unprocessed docs, no dispatch
#   APPLY_ANALYSIS_IN_FLIGHT_DOCS              true: print the docs open projects use, no dispatch
#   APPLY_ANALYSIS_DOC_GLOB                    default analysis/workflow-optimization-*.md
#   APPLY_ANALYSIS_DOC_GLOB_EXTRA              default none (#10602: audit fix plans are filed
#                                              directly as ai:audit-fix issues); a second doc
#                                              stream scanned with the first one (#10153); the
#                                              old value analysis/issue-pr-audit-*.md still
#                                              works; `none` (or empty) turns it off
#   APPLY_ANALYSIS_REPORT_PATH                 default analysis/recommendation-processing-report.md
#   APPLY_ANALYSIS_ORCHESTRATE_WORKFLOW_FILE   default internal-orchestrate.yml
#   APPLY_ANALYSIS_TRACKING_LABEL              default ai:comprehensive-test-pending
#   APPLY_ANALYSIS_MAX_CANDIDATES              default 3; docs the scan prints at most
#                                              (raised to PROMOTE_CYCLE_MIN_DOCS when larger)
#   APPLY_ANALYSIS_MAX_MARKER_SEARCHES         default 20; marker-skipped docs before the
#                                              scan stops (rc 3, capped_behind_markers)
#   PROMOTE_CYCLE_MIN_DOCS                     read only to raise the candidate cap
#   APPLY_ANALYSIS_STALL_HOURS                 default 24; an in-flight project with no
#                                              progress for this many hours stops
#                                              blocking the queue (#11400); 0 turns the
#                                              stall rule off (today's project_in_flight)
#   APPLY_ANALYSIS_MAX_PROJECTS                default 2; most apply-analysis projects
#                                              open at once, stalled or not
#   APPLY_ANALYSIS_STALL_CHECK_ONLY            true: print one APPLY_ANALYSIS_STALL_CHECK
#                                              line for APPLY_ANALYSIS_STALL_CHECK_ISSUES
#                                              and exit (read-only; used by the promote
#                                              cycle's hold guard)
#   APPLY_ANALYSIS_STALL_CHECK_ISSUES          CSV of tracking issue numbers (at most 100)
#   TG_BOT_SECRET, TG_ADMIN_CHAT_ID / TG_CHAT_ID, ALERT_MSG_LEVEL
#                                              Telegram settings for the one WARNING sent
#                                              when the stall rule dispatches (best effort)
#
# Stall time-box (#11400): one project at a time stays the normal case, but a
# project whose tracking issue, phase issues and pull requests show no
# progress (a phase-label change, a PR opened, a push or a merge) for
# APPLY_ANALYSIS_STALL_HOURS no longer blocks the queue. Comments, such as the
# hourly ORCHESTRATOR_STATE_V2 bookkeeping, never count. A stall dispatch
# prefers the newest APPLY_ANALYSIS_DOC_GLOB_EXTRA (audit) doc. A failed or
# incomplete progress read keeps today's project_in_flight skip.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

source "${SCRIPT_DIR}/gh_helpers.sh" 2>/dev/null || true
type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }
# Issue #9473: wedged-queued run filter from gh_helpers.sh. When the helpers
# could not be sourced, these no-op fallbacks keep the pre-#9473 behaviour
# (every queued run counts as active).
declare -F zombie_queued_cutoff_epoch >/dev/null 2>&1 || zombie_queued_cutoff_epoch()
{
	printf '0'
}
declare -F zombie_queued_jq_def >/dev/null 2>&1 || zombie_queued_jq_def()
{
	printf '%s\n' 'def is_wedged_queued($cutoff): false;'
}
declare -F zombie_queued_log_ignored >/dev/null 2>&1 || zombie_queued_log_ignored()
{
	cat >/dev/null 2>&1 || true
	return 0
}
# Telegram helpers for the stall-dispatch WARNING (#11400); fail open when absent.
if [ -r "${SCRIPT_DIR}/tg_helpers.sh" ]; then
	# shellcheck source=tg_helpers.sh
	# shellcheck disable=SC1091
	source "${SCRIPT_DIR}/tg_helpers.sh" || true
fi

APPLY_ANALYSIS_SOURCE_DOC_MARKER="apply-analysis-source-doc"
APPLY_ANALYSIS_ON_MAIN_ENABLED="${APPLY_ANALYSIS_ON_MAIN_ENABLED:-true}"
APPLY_ANALYSIS_ROLE="${APPLY_ANALYSIS_ROLE:-proving}"
APPLY_ANALYSIS_CYCLE_BASELINE_SHA="${APPLY_ANALYSIS_CYCLE_BASELINE_SHA:-}"
APPLY_ANALYSIS_SMOKE_SHA="${APPLY_ANALYSIS_SMOKE_SHA:-}"
APPLY_ANALYSIS_PROMOTE_SHA="${APPLY_ANALYSIS_PROMOTE_SHA:-}"
APPLY_ANALYSIS_PROVING_MERGE_SHA="${APPLY_ANALYSIS_PROVING_MERGE_SHA:-}"
APPLY_ANALYSIS_IN_FLIGHT_EXCLUDE_ISSUE="${APPLY_ANALYSIS_IN_FLIGHT_EXCLUDE_ISSUE:-}"
APPLY_ANALYSIS_PINNED="${APPLY_ANALYSIS_PINNED:-false}"
APPLY_ANALYSIS_CONCURRENT="${APPLY_ANALYSIS_CONCURRENT:-false}"
APPLY_ANALYSIS_LIST_ONLY="${APPLY_ANALYSIS_LIST_ONLY:-false}"
APPLY_ANALYSIS_IN_FLIGHT_DOCS="${APPLY_ANALYSIS_IN_FLIGHT_DOCS:-false}"
APPLY_ANALYSIS_DOC_GLOB="${APPLY_ANALYSIS_DOC_GLOB:-analysis/workflow-optimization-*.md}"
APPLY_ANALYSIS_DOC_GLOB_EXTRA="${APPLY_ANALYSIS_DOC_GLOB_EXTRA-none}"
case "${APPLY_ANALYSIS_DOC_GLOB_EXTRA}" in
	none|NONE|None|"${APPLY_ANALYSIS_DOC_GLOB}") APPLY_ANALYSIS_DOC_GLOB_EXTRA="" ;;
esac
APPLY_ANALYSIS_REPORT_PATH="${APPLY_ANALYSIS_REPORT_PATH:-analysis/recommendation-processing-report.md}"
APPLY_ANALYSIS_ORCHESTRATE_WORKFLOW_FILE="${APPLY_ANALYSIS_ORCHESTRATE_WORKFLOW_FILE:-internal-orchestrate.yml}"
APPLY_ANALYSIS_TRACKING_LABEL="${APPLY_ANALYSIS_TRACKING_LABEL:-ai:comprehensive-test-pending}"
# Scan bounds (plan P6 step 3, Refs #9116): unprocessed_docs prints at most
# APPLY_ANALYSIS_MAX_CANDIDATES docs and stops after
# APPLY_ANALYSIS_MAX_MARKER_SEARCHES docs skipped for a trusted dispatch
# marker. Bounded positive integers; an invalid value warns and falls back.
APPLY_ANALYSIS_MAX_CANDIDATES="${APPLY_ANALYSIS_MAX_CANDIDATES:-3}"
APPLY_ANALYSIS_MAX_MARKER_SEARCHES="${APPLY_ANALYSIS_MAX_MARKER_SEARCHES:-20}"
for apply_analysis_cap_env in APPLY_ANALYSIS_MAX_CANDIDATES:3 APPLY_ANALYSIS_MAX_MARKER_SEARCHES:20; do
	apply_analysis_cap_name="${apply_analysis_cap_env%%:*}"
	apply_analysis_cap_default="${apply_analysis_cap_env#*:}"
	if ! [[ "${!apply_analysis_cap_name}" =~ ^[1-9][0-9]{0,5}$ ]]; then
		printf '::warning::%s must be a positive integer from 1 to 999999 (got %q); using %s.\n' "${apply_analysis_cap_name}" "$(printf '%s' "${!apply_analysis_cap_name}" | cut -c1-40)" "${apply_analysis_cap_default}" >&2
		printf -v "${apply_analysis_cap_name}" '%s' "${apply_analysis_cap_default}"
	fi
done
# Stall time-box settings (#11400). Bounded integers so the hours-to-seconds
# product cannot overflow; no leading zero (bash would read it as octal).
APPLY_ANALYSIS_STALL_HOURS="${APPLY_ANALYSIS_STALL_HOURS:-24}"
if ! [[ "${APPLY_ANALYSIS_STALL_HOURS}" =~ ^(0|[1-9][0-9]{0,5})$ ]]; then
	printf '::warning::APPLY_ANALYSIS_STALL_HOURS must be an integer from 0 to 999999 (got %q); using 24.\n' "$(printf '%s' "${APPLY_ANALYSIS_STALL_HOURS}" | cut -c1-40)" >&2
	APPLY_ANALYSIS_STALL_HOURS=24
fi
APPLY_ANALYSIS_MAX_PROJECTS="${APPLY_ANALYSIS_MAX_PROJECTS:-2}"
if ! [[ "${APPLY_ANALYSIS_MAX_PROJECTS}" =~ ^[1-9][0-9]{0,5}$ ]]; then
	printf '::warning::APPLY_ANALYSIS_MAX_PROJECTS must be a positive integer from 1 to 999999 (got %q); using 2.\n' "$(printf '%s' "${APPLY_ANALYSIS_MAX_PROJECTS}" | cut -c1-40)" >&2
	APPLY_ANALYSIS_MAX_PROJECTS=2
fi
APPLY_ANALYSIS_STALL_CHECK_ONLY="${APPLY_ANALYSIS_STALL_CHECK_ONLY:-false}"
APPLY_ANALYSIS_STALL_CHECK_ISSUES="${APPLY_ANALYSIS_STALL_CHECK_ISSUES:-}"
# Phase labels whose add or remove counts as progress. Fixed internal list,
# not an env var: the stage labels of PHASE_LABELS_PRIORITY in
# scripts/orchestrate_lib.py, including the validation, review-blocked and
# security-pass stages; the stage outcomes ai:validation-failed and
# ai:security-pass-failed are kept on purpose. Left out on purpose, because
# moving into them is not forward progress: the human and dependency latches
# (ai:needs-human, ai:blocked, ai:waiting-on-dependency), the per-workflow
# failure labels (ai:clarify-failed, ai:plan-failed, ai:implementation-failed,
# ai:review-autofix-failed, ai:validate-failed and the like) and the terminal
# or wait states ai:closed, ai:claude-capacity-wait and ai:split-to-project.
APPLY_ANALYSIS_PHASE_LABELS_JSON='["ai:clarification","ai:planning","ai:awaiting-approval","ai:implementing","ai:done","ai:validating","ai:validation-fixing","ai:validation-recovery","ai:validated","ai:validation-failed","ai:review-blocked","ai:security-pass","ai:security-pass-fixing","ai:security-pass-failed","ai:ready-to-merge","ai:merged"]'
APPLY_ANALYSIS_STALL_ALERT_TIMED_OUT=false
apply_analysis_stall_dispatch=false
# Same setting the poller uses for its marker parser: comment authors whose
# author_association is listed (plus github-actions[bot]) may vouch that a
# doc was dispatched before. Anyone else's comment is ignored.
COMPREHENSIVE_CYCLE_MARKER_TRUSTED_ASSOCIATIONS="${COMPREHENSIVE_CYCLE_MARKER_TRUSTED_ASSOCIATIONS:-OWNER,MEMBER,COLLABORATOR}"
GITHUB_REF_NAME="${GITHUB_REF_NAME:-main}"
GITHUB_SERVER_URL="${GITHUB_SERVER_URL:-https://github.com}"
GITHUB_SHA="${GITHUB_SHA:-}"
GITHUB_RUN_ID="${GITHUB_RUN_ID:-0}"

for required_env in GITHUB_REPOSITORY GH_TOKEN; do
	if [ -z "${!required_env:-}" ]; then
		echo "::error::apply_analysis_on_main.sh requires ${required_env}."
		exit 1
	fi
done
case "${APPLY_ANALYSIS_ROLE}" in
	proving|verifying) ;;
	*)
		echo "::error::APPLY_ANALYSIS_ROLE must be 'proving' or 'verifying' (got '${APPLY_ANALYSIS_ROLE}')."
		exit 1
		;;
esac
for sha_env in APPLY_ANALYSIS_CYCLE_BASELINE_SHA APPLY_ANALYSIS_SMOKE_SHA APPLY_ANALYSIS_PROMOTE_SHA APPLY_ANALYSIS_PROVING_MERGE_SHA; do
	if [ -n "${!sha_env}" ] && ! [[ "${!sha_env}" =~ ^[0-9a-f]{40}$ ]]; then
		echo "::error::${sha_env} must be a 40-hex commit SHA (got '${!sha_env}')."
		exit 1
	fi
done
# Only the literal `true` marks a pinned cycle; anything else is unpinned.
case "$(printf '%s' "${APPLY_ANALYSIS_PINNED}" | tr '[:upper:]' '[:lower:]')" in
	true) apply_analysis_pinned_cycle=true ;;
	false|"") apply_analysis_pinned_cycle=false ;;
	*)
		echo "::warning::APPLY_ANALYSIS_PINNED must be true or false; treating '${APPLY_ANALYSIS_PINNED}' as false." >&2
		apply_analysis_pinned_cycle=false
		;;
esac
# Promote-cycle P1: only the literal `true` marks a concurrent run, and only
# on a pinned cycle (Q10 A); anything else keeps the sequential wording.
case "$(printf '%s' "${APPLY_ANALYSIS_CONCURRENT}" | tr '[:upper:]' '[:lower:]')" in
	true) apply_analysis_concurrent_cycle=true ;;
	false|"") apply_analysis_concurrent_cycle=false ;;
	*)
		echo "::warning::APPLY_ANALYSIS_CONCURRENT must be true or false; treating '$(printf '%s' "${APPLY_ANALYSIS_CONCURRENT}" | cut -c1-40)' as false." >&2
		apply_analysis_concurrent_cycle=false
		;;
esac
if [ "${apply_analysis_concurrent_cycle}" = "true" ] && [ "${apply_analysis_pinned_cycle}" != "true" ]; then
	echo "::warning::APPLY_ANALYSIS_CONCURRENT=true needs a pinned cycle (APPLY_ANALYSIS_PINNED=true); treating it as false." >&2
	apply_analysis_concurrent_cycle=false
fi
if [ -n "${APPLY_ANALYSIS_IN_FLIGHT_EXCLUDE_ISSUE}" ] && ! [[ "${APPLY_ANALYSIS_IN_FLIGHT_EXCLUDE_ISSUE}" =~ ^[0-9]+$ ]]; then
	echo "::error::APPLY_ANALYSIS_IN_FLIGHT_EXCLUDE_ISSUE must be an issue number."
	exit 1
fi

emit_output()
{
	if [ -n "${GITHUB_OUTPUT:-}" ]; then
		printf '%s=%s\n' "$1" "$2" >> "${GITHUB_OUTPUT}"
	fi
}

skip_dispatch()
{
	local reason="$1"
	local detail="${2:-}"
	echo "APPLY_ANALYSIS_SKIPPED reason=${reason}${detail:+ ${detail}}"
	emit_output dispatched false
	emit_output doc ""
	emit_output role "${APPLY_ANALYSIS_ROLE}"
	exit 0
}

is_truthy()
{
	case "$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')" in
		1|true|yes|on) return 0 ;;
		*) return 1 ;;
	esac
}

# open_tracking_issue_numbers [extra-label]
# JSON array of open ai:orchestrator-tracking issue numbers, optionally
# narrowed to issues that also carry <extra-label>. One API call per page of
# 100; every page is read so the purge's in-flight list cannot drop a project
# past the first 100 open tracking issues.
open_tracking_issue_numbers()
{
	local labels="ai:orchestrator-tracking"
	if [ -n "${1:-}" ]; then
		labels="${labels},$1"
	fi
	local encoded_labels
	encoded_labels="$(printf '%s' "${labels}" | sed 's/:/%3A/g; s/,/%2C/g')"
	gh_retry gh api --paginate --slurp "repos/${GITHUB_REPOSITORY}/issues?state=open&labels=${encoded_labels}&per_page=100" \
		| jq -c '[.[][] | select(has("pull_request") | not) | .number] | sort'
}

# trusted_marker_comment_present <issue-number> <marker-line>
# 0 when the issue carries a comment containing <marker-line> as a whole
# line, posted by github-actions[bot] or an author whose author_association
# is in COMPREHENSIVE_CYCLE_MARKER_TRUSTED_ASSOCIATIONS; 1 when only
# untrusted (or no) comments carry it; 2 when the comments could not be read.
trusted_marker_comment_present()
{
	local issue_number="$1"
	local marker_line="$2"
	local found
	if ! found="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/issues/${issue_number}/comments?per_page=100" 2>/dev/null \
		| jq -r --arg line "${marker_line}" --arg trusted "${COMPREHENSIVE_CYCLE_MARKER_TRUSTED_ASSOCIATIONS}" '
			($trusted | split(",") | map(ascii_upcase | gsub("^\\s+|\\s+$"; ""))) as $ok
			| [.[]? | select(((.body // "") | split("\n") | index($line)) != null)
				| select((.user.login // "") == "github-actions[bot]" or (((.author_association // "") | ascii_upcase) as $a | $ok | index($a)) != null)]
			| length')"; then
		return 2
	fi
	[[ "${found}" =~ ^[0-9]+$ ]] || return 2
	[ "${found}" -gt 0 ] && return 0
	return 1
}

# doc_dispatched_before <path>
# 0 when a tracking issue (open or closed) carries this doc's marker in a
# comment from a trusted author, 1 when none does, 2 when the lookup failed.
# The search only finds candidates (it matches any comment body); the
# author check on each candidate is what makes the answer trustworthy, so a
# stray comment cannot make the dispatcher skip a doc forever.
doc_dispatched_before()
{
	local doc_path="$1"
	local marker_line="${APPLY_ANALYSIS_SOURCE_DOC_MARKER}: ${doc_path}"
	local query numbers issue_number rc
	query="repo:${GITHUB_REPOSITORY} is:issue label:ai:orchestrator-tracking in:comments \"${marker_line}\""
	if ! numbers="$(gh_retry gh api -X GET search/issues -f "q=${query}" -f per_page=20 2>/dev/null | jq -r '.items[]?.number | select(. != null)')"; then
		return 2
	fi
	[ -n "${numbers}" ] || return 1
	while IFS= read -r issue_number; do
		[[ "${issue_number}" =~ ^[0-9]+$ ]] || continue
		# No set -e toggling here: the caller runs this under its own
		# set +e window and re-enabling errexit inside it would abort the
		# script on the return 1 below.
		if trusted_marker_comment_present "${issue_number}" "${marker_line}"; then
			return 0
		else
			rc=$?
		fi
		[ "${rc}" -eq 2 ] && return 2
		echo "::warning::Tracking issue #${issue_number} carries the marker for ${doc_path} only in a comment from an untrusted author; ignoring it." >&2
	done <<< "${numbers}"
	return 1
}

# doc_exists_on_ref <path> <ref>
# 0 when <path> is a file on <ref> of the repository, 1 when GitHub answers
# 404 (the doc was deleted there), 2 when the read failed otherwise.
doc_exists_on_ref()
{
	local doc_path="$1"
	local ref="$2"
	local doc_type rc=0 stderr_file
	[[ "${doc_path}" =~ ^[A-Za-z0-9._/-]+$ ]] && [[ "${doc_path}" != *..* ]] || return 2
	[[ "${ref}" =~ ^[A-Za-z0-9._/-]+$ ]] || return 2
	stderr_file="$(mktemp)"
	doc_type="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/contents/${doc_path}?ref=${ref}" --jq '.type' 2>"${stderr_file}")" || rc=$?
	if [ "${rc}" -ne 0 ]; then
		# Only an explicit 404 means the doc is gone; any other error fails closed.
		if grep -qF 'HTTP 404' "${stderr_file}"; then
			rm -f "${stderr_file}"
			return 1
		fi
		rm -f "${stderr_file}"
		return 2
	fi
	rm -f "${stderr_file}"
	[ "${doc_type}" = "file" ] && return 0
	return 1
}

# in_flight_docs
# Prints every doc path a trusted marker comment on an open tracking issue
# names, one per line, sorted and unique. Returns 2 when a read failed.
in_flight_docs()
{
	local open_json issue_number comments_json
	local docs=""
	open_json="$(open_tracking_issue_numbers)" || return 2
	printf '%s' "${open_json}" | jq -e 'type == "array"' >/dev/null 2>&1 || return 2
	while IFS= read -r issue_number; do
		[[ "${issue_number}" =~ ^[0-9]+$ ]] || continue
		# Every page: a marker past the first 100 comments must still keep its doc.
		comments_json="$(gh_retry gh api --paginate --slurp "repos/${GITHUB_REPOSITORY}/issues/${issue_number}/comments?per_page=100" 2>/dev/null)" || return 2
		docs+="$(printf '%s' "${comments_json}" | jq -r --arg prefix "${APPLY_ANALYSIS_SOURCE_DOC_MARKER}: " --arg trusted "${COMPREHENSIVE_CYCLE_MARKER_TRUSTED_ASSOCIATIONS}" '
			($trusted | split(",") | map(ascii_upcase | gsub("^\\s+|\\s+$"; ""))) as $ok
			| .[]? | .[]?
			| select((.user.login // "") == "github-actions[bot]" or (((.author_association // "") | ascii_upcase) as $a | $ok | index($a)) != null)
			| (.body // "") | split("\n")[] | select(startswith($prefix)) | ltrimstr($prefix)
			| select(test("^[A-Za-z0-9._/-]+$"))' 2>/dev/null)" || return 2
		docs+=$'\n'
	done < <(printf '%s' "${open_json}" | jq -r '.[]')
	printf '%s\n' "${docs}" | sed '/^$/d' | sort -u
}

# orchestrate_run_in_flight
# 0 when the orchestrator workflow has a queued or running run, 1 when it has
# none, 2 when the runs list could not be read (callers fail closed).
orchestrate_run_in_flight()
{
	local runs_json active zq_cutoff zq_def
	if ! runs_json="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/workflows/${APPLY_ANALYSIS_ORCHESTRATE_WORKFLOW_FILE}/runs?per_page=20")"; then
		return 2
	fi
	# Issue #9473: a queued run older than ZOMBIE_RUN_MAX_QUEUED_HOURS is
	# wedged (zero jobs, cannot be cancelled) and is not in flight.
	zq_cutoff="$(zombie_queued_cutoff_epoch 2>/dev/null || echo 0)"
	[[ "${zq_cutoff}" =~ ^[0-9]+$ ]] || zq_cutoff=0
	zq_def="$(zombie_queued_jq_def 2>/dev/null || printf '%s' 'def is_wedged_queued($cutoff): false;')"
	zombie_queued_log_ignored apply_analysis_orchestrate_in_flight "${zq_cutoff}" <<< "${runs_json}"
	active="$(printf '%s' "${runs_json}" | jq -r --argjson zq_cutoff "${zq_cutoff}" "${zq_def}"'[.workflow_runs[]? | select(.status == "queued" or .status == "in_progress" or .status == "waiting" or .status == "requested" or .status == "pending") | select(is_wedged_queued($zq_cutoff) | not)] | length' 2>/dev/null || true)"
	[[ "${active}" =~ ^[0-9]+$ ]] || return 2
	[ "${active}" -gt 0 ] && return 0
	return 1
}

# apply_analysis_graphql_call <query> [allow_item_not_found]
# One `gh api graphql` call with the repository owner/name as variables.
# Prints the response; non-zero when the call failed, the response carries
# `errors`, or `.data.repository` is not an object (callers fail closed).
# With allow_item_not_found=true, NOT_FOUND errors on `p<n>` aliases only
# (a deleted or transferred linked item) are accepted; the alias is null.
apply_analysis_graphql_call()
{
	local query="$1"
	local allow_item_not_found="${2:-false}"
	local owner="${GITHUB_REPOSITORY%%/*}"
	local name="${GITHUB_REPOSITORY#*/}"
	local response err_file err_line
	if ! [[ "${owner}" =~ ^[A-Za-z0-9_.-]+$ ]] || ! [[ "${name}" =~ ^[A-Za-z0-9_.-]+$ ]]; then
		return 1
	fi
	err_file="$(mktemp)" || return 1
	if ! response="$(gh_retry gh api graphql -f query="${query}" -f owner="${owner}" -f name="${name}" 2>"${err_file}")"; then
		# One short, single-line reason: the last stderr line, without a
		# leading workflow-command prefix.
		err_line="$(grep -v '^[[:space:]]*$' "${err_file}" 2>/dev/null | tail -n1 | sed 's/^::[a-z]*:://' | tr -d '\r' | tr -c '[:print:]' ' ' | cut -c1-120 | tr -s ':' | sed 's/::/: :/g' || true)"
		rm -f "${err_file}"
		echo "::warning::Apply-analysis stall check: GraphQL progress read failed: ${err_line:-no error output}" >&2
		return 1
	fi
	rm -f "${err_file}"
	[ "${allow_item_not_found}" = "true" ] || allow_item_not_found=false
	if ! printf '%s' "${response}" | jq -e --argjson allow "${allow_item_not_found}" 'type == "object" and ((.data.repository? // null) | type) == "object"
		and ((.errors // []) | type == "array" and all(.[]; $allow and type == "object" and .type == "NOT_FOUND"
			and ((.path // []) | type == "array" and length == 2 and .[0] == "repository" and (.[1] | type == "string" and test("^p[1-9][0-9]*$")))))' >/dev/null 2>&1; then
		echo "::warning::Apply-analysis stall check: GraphQL progress read returned errors or no repository data." >&2
		return 1
	fi
	printf '%s\n' "${response}"
}

# apply_analysis_progress_read <tracking_csv>
# The single progress check of the stall time-box (#11400); the promote
# cycle's hold guard reaches it through APPLY_ANALYSIS_STALL_CHECK_ONLY.
# Batching contract (§14):
#   input   CSV of up to 100 tracking issue numbers (^[1-9][0-9]*$ each), the
#           numbers open_tracking_issue_numbers already returned.
#   output  one compact JSON object on stdout:
#           {"<T>":{"last_progress_epoch":<n>,"open_phases":[{"number":N,"label":"ai:..."}]}}
#   calls   1 aliased read over the tracking issues (createdAt, body, label and
#           cross-reference timeline) + ceil(linked/50) aliased reads over the
#           linked phase issues and pull requests (at most 200 linked, so at
#           most 5 calls). Never a per-item loop.
#   failure non-zero on a failed call, `errors` in a response, a missing or
#           mismatched alias, an unparseable timestamp, more than 100 tracking
#           issues or more than 200 linked items; callers keep today's
#           project_in_flight skip (stall_check_failed).
# Progress: createdAt of the tracking issue, phase issues and PRs; phase-label
# (APPLY_ANALYSIS_PHASE_LABELS_JSON) LabeledEvent/UnlabeledEvent times; PR
# force pushes, commits and merges. Comments, cross-reference times and
# updatedAt never count, so ORCHESTRATOR_STATE_V2 comments cannot reset the
# clock. Linked items are the tracking body's `**<id>**: #<n>` rows plus
# same-repository cross-reference sources whose body carries the orchestrator
# back-reference line `- Tracking issue: #<T>` (TRACKING_ISSUE_LINE_RE in
# scripts/orchestrate_lib.py), so an unrelated issue or PR that only mentions
# the tracking issue (`Refs #<T>`) never resets the clock. A linked item that
# no longer resolves (NOT_FOUND) adds no times instead of failing the read.
# Audited calls: open_tracking_issue_numbers returns numbers only; no other
# call in this script reads timelines.
apply_analysis_progress_read()
{
	local tracking_csv="$1"
	local -a tracking_list=() linked_list=()
	local aliases="" page_aliases n i query read1 read2 links_json items_file merged rc=0
	local label_frag='... on LabeledEvent{createdAt label{name}} ... on UnlabeledEvent{createdAt label{name}}'
	local pr_frag
	[[ "${tracking_csv}" =~ ^[1-9][0-9]*(,[1-9][0-9]*)*$ ]] || return 1
	IFS=',' read -r -a tracking_list <<< "${tracking_csv}"
	if [ "${#tracking_list[@]}" -lt 1 ] || [ "${#tracking_list[@]}" -gt 100 ]; then
		return 1
	fi
	pr_frag="number createdAt mergedAt timelineItems(itemTypes:[HEAD_REF_FORCE_PUSHED_EVENT,PULL_REQUEST_COMMIT,MERGED_EVENT,LABELED_EVENT,UNLABELED_EVENT],last:30){nodes{__typename ... on HeadRefForcePushedEvent{createdAt} ... on PullRequestCommit{commit{committedDate}} ... on MergedEvent{createdAt} ${label_frag}}}"
	for n in "${tracking_list[@]}"; do
		aliases+=" t${n}:issue(number:${n}){number createdAt body timelineItems(itemTypes:[LABELED_EVENT,UNLABELED_EVENT,CROSS_REFERENCED_EVENT],last:100){nodes{__typename ${label_frag} ... on CrossReferencedEvent{isCrossRepository source{__typename ... on Issue{number body} ... on PullRequest{number body}}}}}}"
	done
	query="query(\$owner:String!,\$name:String!){repository(owner:\$owner,name:\$name){${aliases} }}"
	read1="$(apply_analysis_graphql_call "${query}")" || return 1
	# {"<T>": [linked numbers]}; a missing or mismatched alias is an error.
	links_json="$(printf '%s' "${read1}" | jq -c --arg csv "${tracking_csv}" '
		def backref($t): (if type == "string" then . else "" end)
			| any(split("\n")[]; test("^[ \\t]*(-[ \\t]*)?(\\*\\*Tracking issue:\\*\\*|Tracking issue:)[ \\t]*#\($t)[ \\t\\r]*$"));
		.data.repository as $r
		| reduce ($csv | split(",")[] | tonumber) as $t ({};
			($r["t\($t)"]) as $node
			| if ($node | type) != "object" or $node.number != $t then error("alias t\($t) missing") else . end
			| .[($t | tostring)] = ([
				(($node.body // "") | if type == "string" then . else "" end | scan("\\*\\*[^*\\n]+\\*\\*: #([0-9]+)") | .[0] | tonumber),
				((($node.timelineItems // {}).nodes // [])[]? | select(type == "object" and .__typename == "CrossReferencedEvent" and .isCrossRepository == false)
					| .source | select(type == "object" and (.body | backref($t))) | (.number? // empty) | select(type == "number"))
			  ] | map(select(. > 0 and . != $t)) | unique))' 2>/dev/null)" || return 1
	mapfile -t linked_list < <(printf '%s' "${links_json}" | jq -r '[.[][]] | unique | .[]' 2>/dev/null || true)
	if [ "${#linked_list[@]}" -gt 200 ]; then
		echo "::warning::Apply-analysis stall check: ${#linked_list[@]} linked items exceed the 200-item bound." >&2
		return 1
	fi
	items_file="$(mktemp)" || return 1
	printf '{}' > "${items_file}"
	for (( i = 0; i < ${#linked_list[@]}; i += 50 )); do
		page_aliases=""
		for n in "${linked_list[@]:i:50}"; do
			if ! [[ "${n}" =~ ^[1-9][0-9]*$ ]]; then
				rm -f "${items_file}"
				return 1
			fi
			page_aliases+=" p${n}:issueOrPullRequest(number:${n}){__typename ... on Issue{number state createdAt labels(first:20){nodes{name}} timelineItems(itemTypes:[LABELED_EVENT,UNLABELED_EVENT,CROSS_REFERENCED_EVENT,CONNECTED_EVENT],last:50){nodes{__typename ${label_frag} ... on CrossReferencedEvent{isCrossRepository source{__typename ... on PullRequest{${pr_frag}}}} ... on ConnectedEvent{isCrossRepository source{__typename ... on PullRequest{${pr_frag}}} subject{__typename ... on PullRequest{${pr_frag}}}}}}} ... on PullRequest{${pr_frag}}}"
		done
		query="query(\$owner:String!,\$name:String!){repository(owner:\$owner,name:\$name){${page_aliases} }}"
		if ! read2="$(apply_analysis_graphql_call "${query}" true)"; then
			rm -f "${items_file}"
			return 1
		fi
		if ! merged="$(printf '%s' "${read2}" | jq -c --slurpfile cur "${items_file}" '$cur[0] + .data.repository' 2>/dev/null)"; then
			rm -f "${items_file}"
			return 1
		fi
		printf '%s' "${merged}" > "${items_file}"
	done
	printf '%s' "${read1}" | jq -c \
		--slurpfile items "${items_file}" \
		--argjson links "${links_json}" \
		--argjson P "${APPLY_ANALYSIS_PHASE_LABELS_JSON}" '
		def ts: if type == "string" then fromdateiso8601 else error("unparseable timestamp") end;
		def isphase: (((.label // {}) | if type == "object" then (.name // "") else "" end)) as $l | ($P | index($l)) != null;
		def tl: [((.timelineItems // {}).nodes // [])[]? | select(type == "object")];
		def label_times: tl[] | select((.__typename == "LabeledEvent" or .__typename == "UnlabeledEvent") and isphase) | .createdAt | ts;
		def pr_times:
			(.createdAt | ts),
			(if .mergedAt != null then (.mergedAt | ts) else empty end),
			# GraphQL has no event for an ordinary push: committedDate stands in
			# for its time. A rebase shows up as a HeadRefForcePushedEvent.
			(tl[] | if .__typename == "HeadRefForcePushedEvent" or .__typename == "MergedEvent" then (.createdAt | ts)
				elif .__typename == "PullRequestCommit" then (.commit.committedDate | ts)
				elif (.__typename == "LabeledEvent" or .__typename == "UnlabeledEvent") and isphase then (.createdAt | ts)
				else empty end);
		def item_times:
			if .__typename == "PullRequest" then pr_times
			else
				(.createdAt | ts),
				label_times,
				(tl[] | select((.__typename == "CrossReferencedEvent" or .__typename == "ConnectedEvent") and .isCrossRepository == false)
					| (.source, .subject) | select(type == "object" and .__typename == "PullRequest") | pr_times)
			end;
		.data.repository as $r
		| ($items[0] // {}) as $it
		| reduce ($links | keys[]) as $k ({};
			($r["t\($k)"]) as $t
			| [$links[$k][] as $n | ($it["p\($n)"]) as $node
				| if $node == null and ($it | has("p\($n)")) then empty
				  elif ($node | type) != "object" or $node.number != $n then error("alias p\($n) missing") else $node end] as $linked
			| .[$k] = {
				last_progress_epoch: ([($t.createdAt | ts), ($t | label_times), ($linked[] | item_times)] | max | floor),
				open_phases: [$linked[] | select(.__typename == "Issue" and .state == "OPEN")
					| . as $i
					| ([$P[] as $p | select(any(((($i.labels // {}).nodes) // [])[]?; (.name? // "") == $p)) | $p] | first) as $l
					| select($l != null) | {number: $i.number, label: $l}]
			})' 2>/dev/null || rc=$?
	rm -f "${items_file}"
	return "${rc}"
}

# apply_analysis_stall_classify <tracking_csv>
# Runs apply_analysis_progress_read and sets APPLY_ANALYSIS_STALLED_CSV,
# APPLY_ANALYSIS_ACTIVE_CSV, APPLY_ANALYSIS_IDLE_SECS_PAIRS (n:secs,...),
# APPLY_ANALYSIS_MIN_IDLE_HOURS (floor of the smallest stalled idle time) and
# APPLY_ANALYSIS_STALL_REASON_TEXT (up to 5 open phase issues as `#N <label>`,
# built from numbers and the fixed label list only, never titles). An issue is
# stalled when it has not progressed for APPLY_ANALYSIS_STALL_HOURS. Returns 1
# when the progress read failed. Runs in the calling shell (sets globals).
apply_analysis_stall_classify()
{
	local tracking_csv="$1"
	local progress now stall_secs classified
	local -a classified_lines=()
	APPLY_ANALYSIS_STALLED_CSV=""
	APPLY_ANALYSIS_ACTIVE_CSV=""
	APPLY_ANALYSIS_IDLE_SECS_PAIRS=""
	APPLY_ANALYSIS_MIN_IDLE_HOURS=""
	APPLY_ANALYSIS_STALL_REASON_TEXT=""
	progress="$(apply_analysis_progress_read "${tracking_csv}")" || return 1
	[ -n "${progress}" ] || return 1
	now="$(date -u +%s)"
	stall_secs=$((APPLY_ANALYSIS_STALL_HOURS * 3600))
	classified="$(printf '%s' "${progress}" | jq -r --arg csv "${tracking_csv}" --argjson now "${now}" --argjson cap "${stall_secs}" '
		. as $p
		| [($csv | split(",")[] | tonumber) as $n | ($p[($n | tostring)]) as $e
			| if ($e | type) != "object" or (($e.last_progress_epoch | type) != "number") then error("missing \($n)") else . end
			| {n: $n, idle: ([($now - $e.last_progress_epoch), 0] | max | floor), phases: ($e.open_phases // [])}] as $rows
		| [$rows[] | select(.idle >= $cap)] as $st
		| [$rows[] | select(.idle < $cap)] as $ac
		| ([$st[].n | tostring] | join(",")),
		  ([$ac[].n | tostring] | join(",")),
		  ([$rows[] | "\(.n):\(.idle)"] | join(",")),
		  (if ($st | length) > 0 then ([$st[].idle] | min / 3600 | floor | tostring) else "" end),
		  ([$st[].phases[]? | select(type == "object" and (.number | type) == "number" and (.label | type) == "string")] | .[0:5]
			| if length == 0 then "no open phase issue carries a phase label"
			  else (map("#\(.number) \(.label)") | join(", "))
				+ (if any(.[]; .label == "ai:awaiting-approval") then " (often held by the pipeline WIP cap or a plan gate)" else "" end)
			  end)' 2>/dev/null)" || return 1
	mapfile -t classified_lines <<< "${classified}"
	[ "${#classified_lines[@]}" -eq 5 ] || return 1
	APPLY_ANALYSIS_STALLED_CSV="${classified_lines[0]}"
	APPLY_ANALYSIS_ACTIVE_CSV="${classified_lines[1]}"
	APPLY_ANALYSIS_IDLE_SECS_PAIRS="${classified_lines[2]}"
	APPLY_ANALYSIS_MIN_IDLE_HOURS="${classified_lines[3]}"
	APPLY_ANALYSIS_STALL_REASON_TEXT="${classified_lines[4]}"
	return 0
}

# apply_analysis_stall_check_line
# The APPLY_ANALYSIS_STALL_CHECK outcome=ok line for the last classification.
apply_analysis_stall_check_line()
{
	echo "APPLY_ANALYSIS_STALL_CHECK outcome=ok stalled=${APPLY_ANALYSIS_STALLED_CSV:-none} active=${APPLY_ANALYSIS_ACTIVE_CSV:-none} idle_secs=${APPLY_ANALYSIS_IDLE_SECS_PAIRS} stall_hours=${APPLY_ANALYSIS_STALL_HOURS}"
}

# apply_analysis_stall_alert <text>: best-effort WARNING; never fails the run.
# tg_send_msg's curl has no time limit, so the send runs in the background and
# is abandoned after 30 seconds (the promote_cycle_hold_alert pattern).
apply_analysis_stall_alert()
{
	local pid waited=0 limit=150
	if [ "${APPLY_ANALYSIS_STALL_ALERT_TIMED_OUT}" = "true" ]; then
		return 0
	fi
	if type tg_send_msg >/dev/null 2>&1; then
		( tg_send_msg "$1" WARNING >/dev/null 2>&1 || true ) &
		pid=$!
		# 150 polls of 0.2 s = 30 s.
		while kill -0 "${pid}" 2>/dev/null && [ "${waited}" -lt "${limit}" ]; do
			sleep 0.2
			waited=$((waited + 1))
		done
		if kill -0 "${pid}" 2>/dev/null; then
			pkill -P "${pid}" 2>/dev/null || true
			kill "${pid}" 2>/dev/null || true
			APPLY_ANALYSIS_STALL_ALERT_TIMED_OUT=true
			echo "::warning::apply_analysis_on_main: stall-dispatch alert timed out after 30s; not sent" >&2
		fi
		wait "${pid}" 2>/dev/null || true
	else
		echo "::warning::apply_analysis_on_main: tg_helpers.sh not available; stall-dispatch alert not sent" >&2
	fi
	return 0
}

# apply_analysis_last_stream
# Prints `extra` when the doc listed last in the processing report belongs to
# the APPLY_ANALYSIS_DOC_GLOB_EXTRA stream, `primary` when it belongs to
# APPLY_ANALYSIS_DOC_GLOB, and `none` with no report or no listed doc. Local
# file read only, no API call.
apply_analysis_last_stream()
{
	local primary_base extra_base token last="none"
	primary_base="$(basename -- "${APPLY_ANALYSIS_DOC_GLOB}")"
	extra_base="$(basename -- "${APPLY_ANALYSIS_DOC_GLOB_EXTRA}")"
	if [ -f "${APPLY_ANALYSIS_REPORT_PATH}" ]; then
		while IFS= read -r token; do
			# shellcheck disable=SC2053
			if [ -n "${APPLY_ANALYSIS_DOC_GLOB_EXTRA}" ] && [[ "${token}" == ${extra_base} ]]; then
				last="extra"
			elif [[ "${token}" == ${primary_base} ]]; then
				last="primary"
			fi
		done < <(grep -oE '[A-Za-z0-9._-]+\.md' "${APPLY_ANALYSIS_REPORT_PATH}" 2>/dev/null || true)
	fi
	printf '%s\n' "${last}"
}

# apply_analysis_candidate_docs
# Prints every doc under APPLY_ANALYSIS_DOC_GLOB, plus APPLY_ANALYSIS_DOC_GLOB_EXTRA
# when set (#10153), newest first. Without the extra stream the order is the
# original reverse version sort. With it: by the YYYY-MM-DD date in the file
# name, then the same-day -N suffix (highest first), then on a tie the stream
# that was not processed last goes first (apply_analysis_last_stream), so
# neither stream starves the other.
apply_analysis_candidate_docs()
{
	if [ -z "${APPLY_ANALYSIS_DOC_GLOB_EXTRA}" ]; then
		compgen -G "${APPLY_ANALYSIS_DOC_GLOB}" | sort -rV || true
		return 0
	fi
	local primary_rank=0 extra_rank=1 doc rank stamp suffix name
	if [ "$(apply_analysis_last_stream)" = "primary" ]; then
		primary_rank=1
		extra_rank=0
	fi
	{
		while IFS= read -r doc; do
			[ -n "${doc}" ] && printf '%s\t%s\n' "${primary_rank}" "${doc}"
		done < <(compgen -G "${APPLY_ANALYSIS_DOC_GLOB}" || true)
		while IFS= read -r doc; do
			[ -n "${doc}" ] && printf '%s\t%s\n' "${extra_rank}" "${doc}"
		done < <(compgen -G "${APPLY_ANALYSIS_DOC_GLOB_EXTRA}" || true)
	} | while IFS=$'\t' read -r rank doc; do
		name="$(basename -- "${doc}")"
		stamp="0000-00-00"
		suffix=1
		if [[ "${name}" =~ ([0-9]{4}-[0-9]{2}-[0-9]{2})(-([0-9]+))?\.md$ ]]; then
			stamp="${BASH_REMATCH[1]}"
			suffix="${BASH_REMATCH[3]:-1}"
		fi
		printf '%s\t%06d\t%s\t%s\n' "${stamp}" "$((10#${suffix}))" "${rank}" "${doc}"
	done | sort -t $'\t' -k1,1r -k2,2r -k3,3n -k4,4 | awk -F '\t' '!seen[$4]++ { print $4 }'
	return 0
}

# unprocessed_docs
# Prints one unprocessed doc path per line, newest first (reverse version sort
# of the dated filenames, so a same-day -2/-3 doc comes before the day's first
# doc). Newest first keeps the proving and verifying runs on findings closest
# to the current code; older docs are mostly already implemented or stale by
# the time they are reached. Docs listed in the processing report or carrying
# a dispatch marker are skipped with a warning (stderr; stdout carries doc
# paths only). The scan is bounded (plan P6 step 3): it stops once
# APPLY_ANALYSIS_EFFECTIVE_MAX_CANDIDATES docs are printed, or once
# APPLY_ANALYSIS_MAX_MARKER_SEARCHES docs were skipped for a trusted marker.
# Returns 0 when every candidate was examined or the candidate cap was
# reached; 3 only when the marker cap stopped the scan with at least one
# candidate unexamined (a cap reached on the last candidate is a complete
# scan); 2 when the marker search is unavailable (fail closed).
# On a stall dispatch (#11400) the scan goes on past the candidate cap, looking
# only at APPLY_ANALYSIS_DOC_GLOB_EXTRA (audit) docs, until it has printed one
# audit doc, so the audit-first partition below can prefer the newest
# unprocessed audit doc even behind newer workflow-optimization docs. Still
# bounded by APPLY_ANALYSIS_MAX_MARKER_SEARCHES and the candidate list.
unprocessed_docs()
{
	local candidate candidate_basename dispatched_rc
	local candidates=()
	local docs_printed=0 marker_skips=0 candidate_index candidate_total
	local candidate_cap="${APPLY_ANALYSIS_EFFECTIVE_MAX_CANDIDATES:-${APPLY_ANALYSIS_MAX_CANDIDATES}}"
	local stall_want_extra=false stall_extra_found=false stall_extra_glob_base="" candidate_is_extra
	if [ "${apply_analysis_stall_dispatch:-false}" = "true" ] && [ -n "${APPLY_ANALYSIS_DOC_GLOB_EXTRA}" ]; then
		stall_want_extra=true
		stall_extra_glob_base="$(basename -- "${APPLY_ANALYSIS_DOC_GLOB_EXTRA}")"
	fi
	while IFS= read -r candidate; do
		[ -n "${candidate}" ] && candidates+=("${candidate}")
	done < <(apply_analysis_candidate_docs)
	candidate_total="${#candidates[@]}"
	for (( candidate_index = 0; candidate_index < candidate_total; candidate_index++ )); do
		candidate="${candidates[${candidate_index}]}"
		candidate_basename="$(basename "${candidate}")"
		candidate_is_extra=false
		# shellcheck disable=SC2053
		if [ "${stall_want_extra}" = "true" ] && [[ "${candidate_basename}" == ${stall_extra_glob_base} ]]; then
			candidate_is_extra=true
		fi
		# Past the cap (stall dispatch only): look at audit docs only.
		if [ "${docs_printed}" -ge "${candidate_cap}" ] && [ "${candidate_is_extra}" != "true" ]; then
			continue
		fi
		if [ -f "${APPLY_ANALYSIS_REPORT_PATH}" ] && grep -qF -- "${candidate_basename}" "${APPLY_ANALYSIS_REPORT_PATH}"; then
			echo "::warning::${candidate} is already listed in ${APPLY_ANALYSIS_REPORT_PATH} but still exists; skipping it (delete it by hand or via a normal PR)." >&2
			continue
		fi
		set +e
		doc_dispatched_before "${candidate}"
		dispatched_rc=$?
		set -e
		case "${dispatched_rc}" in
			0)
				echo "::warning::${candidate} was dispatched to the orchestrator before (marker comment found) but still exists; skipping it — decide by hand whether to re-run it." >&2
				marker_skips=$((marker_skips + 1))
				if [ "${marker_skips}" -ge "${APPLY_ANALYSIS_MAX_MARKER_SEARCHES}" ] && [ $((candidate_index + 1)) -lt "${candidate_total}" ]; then
					echo "::warning::Stopped the analysis doc scan after ${marker_skips} docs skipped for a dispatch marker (APPLY_ANALYSIS_MAX_MARKER_SEARCHES=${APPLY_ANALYSIS_MAX_MARKER_SEARCHES}); $((candidate_total - candidate_index - 1)) older doc(s) not examined." >&2
					return 3
				fi
				continue
				;;
			1)
				printf '%s\n' "${candidate}"
				docs_printed=$((docs_printed + 1))
				[ "${candidate_is_extra}" = "true" ] && stall_extra_found=true
				if [ "${docs_printed}" -ge "${candidate_cap}" ] \
					&& { [ "${stall_want_extra}" != "true" ] || [ "${stall_extra_found}" = "true" ]; }; then
					return 0
				fi
				;;
			*)
				return 2
				;;
		esac
	done
	return 0
}

# Runs whatever the kill switch says: it only reads, and the purge relies on it.
if is_truthy "${APPLY_ANALYSIS_IN_FLIGHT_DOCS}"; then
	set +e
	in_flight_output="$(in_flight_docs)"
	in_flight_rc=$?
	set -e
	if [ "${in_flight_rc}" -ne 0 ]; then
		echo "APPLY_ANALYSIS_IN_FLIGHT_DOCS outcome=unavailable" >&2
		exit 2
	fi
	# A dispatched project gets its tracking issue and marker comment from the
	# orchestrator run, after dispatch, so its doc is not listed above yet.
	# While such a run is queued or running, report unavailable so the purge
	# skips this run instead of deleting that doc.
	set +e
	orchestrate_run_in_flight
	in_flight_run_rc=$?
	set -e
	if [ "${in_flight_run_rc}" -eq 0 ]; then
		echo "APPLY_ANALYSIS_IN_FLIGHT_DOCS outcome=unavailable reason=orchestrate_run_in_flight" >&2
		exit 2
	elif [ "${in_flight_run_rc}" -ne 1 ]; then
		echo "APPLY_ANALYSIS_IN_FLIGHT_DOCS outcome=unavailable reason=orchestrate_runs_unreadable" >&2
		exit 2
	fi
	printf '%s\n' "${in_flight_output}" | sed '/^$/d'
	echo "APPLY_ANALYSIS_IN_FLIGHT_DOCS count=$(printf '%s\n' "${in_flight_output}" | sed '/^$/d' | wc -l | tr -d ' ') docs=$(printf '%s\n' "${in_flight_output}" | sed '/^$/d' | paste -sd, -)" >&2
	exit 0
fi

# Stall-check-only mode (#11400): read-only, runs whatever the kill switch
# says (the promote cycle's hold guard calls it), prints exactly one
# APPLY_ANALYSIS_STALL_CHECK line on stdout and exits 0.
if is_truthy "${APPLY_ANALYSIS_STALL_CHECK_ONLY}"; then
	stall_check_commas="${APPLY_ANALYSIS_STALL_CHECK_ISSUES//[^,]/}"
	if ! [[ "${APPLY_ANALYSIS_STALL_CHECK_ISSUES}" =~ ^[1-9][0-9]*(,[1-9][0-9]*)*$ ]] \
		|| [ "$(( ${#stall_check_commas} + 1 ))" -gt 100 ]; then
		echo "::error::APPLY_ANALYSIS_STALL_CHECK_ISSUES must be a comma-separated list of 1 to 100 issue numbers." >&2
		exit 1
	fi
	if [ "${APPLY_ANALYSIS_STALL_HOURS}" -eq 0 ]; then
		echo "APPLY_ANALYSIS_STALL_CHECK outcome=disabled stall_hours=0"
		exit 0
	fi
	if apply_analysis_stall_classify "${APPLY_ANALYSIS_STALL_CHECK_ISSUES}"; then
		apply_analysis_stall_check_line
	else
		echo "APPLY_ANALYSIS_STALL_CHECK outcome=failed reason=stall_check_failed"
	fi
	exit 0
fi

if ! is_truthy "${APPLY_ANALYSIS_ON_MAIN_ENABLED}"; then
	skip_dispatch disabled
fi

# The promote cycle needs PROMOTE_CYCLE_MIN_DOCS candidates (proving +
# verifying), so a larger valid value raises the candidate cap. An invalid or
# smaller value is ignored here; the promote cycle validates it itself.
# Leading zeros are stripped first: the promote cycle accepts a value such as
# `04`, so the dispatcher must honour it too. A set value still unusable after
# that warns on stderr (stdout is parsed by list-only callers).
APPLY_ANALYSIS_EFFECTIVE_MAX_CANDIDATES="${APPLY_ANALYSIS_MAX_CANDIDATES}"
apply_analysis_min_docs="${PROMOTE_CYCLE_MIN_DOCS:-}"
# The zero run is dropped as a string first, so any number of leading zeros
# (the cycle's ^[0-9]+$ check allows them) normalizes, while at most 18
# significant digits ever reach 64-bit arithmetic.
if [[ "${apply_analysis_min_docs}" =~ ^0*([0-9]{1,18})$ ]]; then
	apply_analysis_min_docs="$((10#${BASH_REMATCH[1]}))"
fi
if [ -n "${apply_analysis_min_docs}" ] && ! [[ "${apply_analysis_min_docs}" =~ ^[1-9][0-9]{0,5}$ ]]; then
	printf '::warning::PROMOTE_CYCLE_MIN_DOCS must be a positive integer below 1000000 to raise the candidate cap (got %q); the cap stays at %s.\n' "$(printf '%s' "${PROMOTE_CYCLE_MIN_DOCS}" | cut -c1-40)" "${APPLY_ANALYSIS_EFFECTIVE_MAX_CANDIDATES}" >&2
elif [ -n "${apply_analysis_min_docs}" ] && [ "${apply_analysis_min_docs}" -gt "${APPLY_ANALYSIS_EFFECTIVE_MAX_CANDIDATES}" ]; then
	APPLY_ANALYSIS_EFFECTIVE_MAX_CANDIDATES="${apply_analysis_min_docs}"
	echo "APPLY_ANALYSIS_CANDIDATE_CAP raised_to=${APPLY_ANALYSIS_EFFECTIVE_MAX_CANDIDATES} reason=promote_cycle_min_docs" >&2
fi

if is_truthy "${APPLY_ANALYSIS_LIST_ONLY}"; then
	set +e
	docs_output="$(unprocessed_docs)"
	docs_rc=$?
	set -e
	if [ "${docs_rc}" -ne 0 ] && [ "${docs_rc}" -ne 3 ]; then
		skip_dispatch guard_unavailable "mode=list_only"
	fi
	candidates_capped_suffix=""
	if [ "${docs_rc}" -eq 3 ]; then
		candidates_capped_suffix=" capped_behind_markers=true"
	fi
	candidate_count=0
	candidate_csv=""
	while IFS= read -r line; do
		[ -n "${line}" ] || continue
		candidate_count=$((candidate_count + 1))
		candidate_csv="${candidate_csv:+${candidate_csv},}${line}"
	done <<< "${docs_output}"
	echo "APPLY_ANALYSIS_CANDIDATES count=${candidate_count} docs=${candidate_csv}${candidates_capped_suffix}"
	emit_output dispatched false
	emit_output candidate_count "${candidate_count}"
	emit_output candidate_docs "${candidate_csv}"
	exit 0
fi

in_flight_json="$(open_tracking_issue_numbers "${APPLY_ANALYSIS_TRACKING_LABEL}")"
# The project cap counts every open tracking issue, including the one
# APPLY_ANALYSIS_IN_FLIGHT_EXCLUDE_ISSUE names: the poller's verifying
# dispatch excludes its own project, which is still open (#11400).
in_flight_open_total="$(printf '%s' "${in_flight_json}" | jq -r 'length')"
in_flight_open_csv="$(printf '%s' "${in_flight_json}" | jq -r 'join(",")')"
if [ -n "${APPLY_ANALYSIS_IN_FLIGHT_EXCLUDE_ISSUE}" ]; then
	in_flight_json="$(printf '%s' "${in_flight_json}" | jq -c --argjson n "${APPLY_ANALYSIS_IN_FLIGHT_EXCLUDE_ISSUE}" '[.[] | select(. != $n)]')"
fi
in_flight_count="$(printf '%s' "${in_flight_json}" | jq -r 'length')"
if [ "${in_flight_count}" -gt 0 ]; then
	in_flight_csv="$(printf '%s' "${in_flight_json}" | jq -r 'join(",")')"
	# Stall time-box (#11400): an in-flight project that has not progressed
	# for APPLY_ANALYSIS_STALL_HOURS stops blocking the queue, up to
	# APPLY_ANALYSIS_MAX_PROJECTS open projects. Any failure keeps today's skip.
	if [ "${APPLY_ANALYSIS_STALL_HOURS}" -eq 0 ]; then
		skip_dispatch project_in_flight "tracking_issues=${in_flight_csv}"
	fi
	if apply_analysis_stall_classify "${in_flight_csv}"; then
		apply_analysis_stall_check_line
	else
		echo "APPLY_ANALYSIS_STALL_CHECK outcome=failed reason=stall_check_failed"
		skip_dispatch project_in_flight "tracking_issues=${in_flight_csv}"
	fi
	if [ -n "${APPLY_ANALYSIS_ACTIVE_CSV}" ] || [ -z "${APPLY_ANALYSIS_STALLED_CSV}" ]; then
		skip_dispatch project_in_flight "tracking_issues=${in_flight_csv}"
	fi
	# Check-then-dispatch, no reservation: a promote cycle and a poller
	# verifying dispatch that overlap before either run is visible can open
	# one project over the cap (the same accepted window as project_in_flight;
	# orchestrate_run_in_flight below narrows it).
	if [ "${in_flight_open_total}" -ge "${APPLY_ANALYSIS_MAX_PROJECTS}" ]; then
		skip_dispatch projects_at_cap "tracking_issues=${in_flight_open_csv} max_projects=${APPLY_ANALYSIS_MAX_PROJECTS}"
	fi
	apply_analysis_stall_dispatch=true
fi

set +e
orchestrate_run_in_flight
orchestrate_run_in_flight_rc=$?
set -e
case "${orchestrate_run_in_flight_rc}" in
	0) skip_dispatch orchestrate_run_in_flight "workflow=${APPLY_ANALYSIS_ORCHESTRATE_WORKFLOW_FILE}" ;;
	1) ;;
	*) skip_dispatch guard_unavailable "lookup=workflow-runs:${APPLY_ANALYSIS_ORCHESTRATE_WORKFLOW_FILE}" ;;
esac

if ! compgen -G "${APPLY_ANALYSIS_DOC_GLOB}" >/dev/null \
	&& { [ -z "${APPLY_ANALYSIS_DOC_GLOB_EXTRA}" ] || ! compgen -G "${APPLY_ANALYSIS_DOC_GLOB_EXTRA}" >/dev/null; }; then
	skip_dispatch no_docs "glob=${APPLY_ANALYSIS_DOC_GLOB}"
fi

set +e
docs_output="$(unprocessed_docs)"
docs_rc=$?
set -e
if [ "${docs_rc}" -ne 0 ] && [ "${docs_rc}" -ne 3 ]; then
	skip_dispatch guard_unavailable
fi
if [ -z "$(printf '%s\n' "${docs_output}" | sed '/^$/d')" ]; then
	if [ "${docs_rc}" -eq 3 ]; then
		# No doc printed, so every search was a marker hit: searches = marker cap.
		skip_dispatch scan_capped_behind_markers "searches=${APPLY_ANALYSIS_MAX_MARKER_SEARCHES}"
	fi
	skip_dispatch all_docs_processed
fi
# Audit docs first on a stall dispatch (#11400): audit reports carry the fixes
# for whatever blocks the pipeline. A stable partition of the docs already
# scanned (newest first within each group); no extra API call.
if [ "${apply_analysis_stall_dispatch}" = "true" ] && [ -n "${APPLY_ANALYSIS_DOC_GLOB_EXTRA}" ]; then
	stall_extra_base="$(basename -- "${APPLY_ANALYSIS_DOC_GLOB_EXTRA}")"
	stall_audit_docs=""
	stall_other_docs=""
	while IFS= read -r stall_doc_line; do
		[ -n "${stall_doc_line}" ] || continue
		# shellcheck disable=SC2053
		if [[ "$(basename -- "${stall_doc_line}")" == ${stall_extra_base} ]]; then
			stall_audit_docs+="${stall_doc_line}"$'\n'
		else
			stall_other_docs+="${stall_doc_line}"$'\n'
		fi
	done <<< "${docs_output}"
	docs_output="${stall_audit_docs}${stall_other_docs}"
	# The marker cap (APPLY_ANALYSIS_MAX_MARKER_SEARCHES) can end the past-cap
	# audit search before it reaches an audit doc. The run still dispatches the
	# newest unprocessed doc it found (skipping would bring back the starvation
	# #11400 fixes), but says so: stderr only, stdout is parsed by callers.
	if [ -z "${stall_audit_docs}" ] && [ "${docs_rc}" -eq 3 ]; then
		echo "::warning::Apply-analysis stall dispatch: the marker-search cap (APPLY_ANALYSIS_MAX_MARKER_SEARCHES=${APPLY_ANALYSIS_MAX_MARKER_SEARCHES}) stopped the scan before an unprocessed audit doc was found; the newest other unprocessed doc that still exists on ${GITHUB_REF_NAME} is dispatched instead (none, if every one is gone: see APPLY_ANALYSIS_SKIPPED below). Record abandoned marker docs in ${APPLY_ANALYSIS_REPORT_PATH} to clear the backlog." >&2
	fi
fi
# The first unprocessed doc that still exists on the dispatch branch tip; the
# plan and implement stages read the doc from that branch, not from this
# cycle's pinned checkout.
# Accepted residual race: this read, the dispatch below, and the purge's
# in-flight check (APPLY_ANALYSIS_IN_FLIGHT_DOCS) are separate point-in-time
# reads. A purge whose orchestrator-runs read lands in the few seconds between
# `gh workflow run` returning and the new run becoming listable can still
# delete the doc. Closing that fully needs a cross-workflow lock (a shared
# concurrency group would hold the daily log analysis behind the up-to-340-
# minute promote cycle); the outcome is a blocked plan the unblock judge
# handles, as in #7022, not lost work.
selected_doc=""
gone_count=0
while IFS= read -r candidate_doc; do
	[ -n "${candidate_doc}" ] || continue
	set +e
	doc_exists_on_ref "${candidate_doc}" "${GITHUB_REF_NAME}"
	doc_exists_rc=$?
	set -e
	case "${doc_exists_rc}" in
		0)
			selected_doc="${candidate_doc}"
			break
			;;
		1)
			gone_count=$((gone_count + 1))
			echo "APPLY_ANALYSIS_DOC_GONE doc=${candidate_doc} ref=${GITHUB_REF_NAME}"
			;;
		*)
			skip_dispatch guard_unavailable "lookup=contents:${candidate_doc}"
			;;
	esac
done <<< "${docs_output}"
if [ -z "${selected_doc}" ]; then
	skip_dispatch source_doc_removed "ref=${GITHUB_REF_NAME} docs=${gone_count}"
fi

selected_basename="$(basename "${selected_doc}")"
ref_sha="${GITHUB_SHA:-${GITHUB_REF_NAME}}"
doc_url="${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}/blob/${ref_sha}/${selected_doc}"
run_url="${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}"

project_description="$(cat <<DESC
Apply analysis recommendations from ${selected_basename}

These are analysis recommendation docs, NOT a pre-approved spec. Step 1, before planning any implementation issue: read the source doc in full and record a verdict for every finding against the current default branch: \`applied-candidate\` (still valid and safe), \`already-implemented\`, or \`rejected\` (with the reason). A finding is \`applied-candidate\` only when it is still correct, still applicable, and safe under the repository rules (security and correctness first; never rename or remove existing identifiers without an alias; MongoDB changes ship their /db/contracts update; no standalone manual scripts, wire work into existing automation; never use auto-close keywords against ai:orchestrator-tracking issues). Plan implementation issues only for \`applied-candidate\` findings. If no finding is \`applied-candidate\`, the project is a single PR that deletes the source doc and appends its verdict table to the processing report.

Scope: process ONLY the single source doc referenced below. Do not read, modify, or delete any other file under analysis/. In the final PR of this project: delete the source doc and append an entry for it to ${APPLY_ANALYSIS_REPORT_PATH} (path, date, and a per-recommendation verdict: applied, already-implemented, or rejected with the reason). Never delete or modify analysis/last_collection_timestamp.txt, analysis/validation-selftest-status.json or analysis/issue_pr_audit_state.json.

Source doc: ${selected_doc} (branch ${GITHUB_REF_NAME} at ${ref_sha})
Source doc URL: ${doc_url}
Dispatched by the promote cycle (${APPLY_ANALYSIS_ROLE} run): ${run_url}
DESC
)"

marker_lines="${APPLY_ANALYSIS_SOURCE_DOC_MARKER}: ${selected_doc}
apply-analysis-role: ${APPLY_ANALYSIS_ROLE}"
[ -n "${APPLY_ANALYSIS_CYCLE_BASELINE_SHA}" ] && marker_lines+=$'\n'"apply-analysis-cycle-baseline-sha: ${APPLY_ANALYSIS_CYCLE_BASELINE_SHA}"
[ -n "${APPLY_ANALYSIS_SMOKE_SHA}" ] && marker_lines+=$'\n'"apply-analysis-smoke-sha: ${APPLY_ANALYSIS_SMOKE_SHA}"
[ -n "${APPLY_ANALYSIS_PROMOTE_SHA}" ] && marker_lines+=$'\n'"apply-analysis-promote-sha: ${APPLY_ANALYSIS_PROMOTE_SHA}"
[ -n "${APPLY_ANALYSIS_PROVING_MERGE_SHA}" ] && marker_lines+=$'\n'"apply-analysis-proving-merge-sha: ${APPLY_ANALYSIS_PROVING_MERGE_SHA}"
[ "${apply_analysis_pinned_cycle}" = "true" ] && marker_lines+=$'\n'"apply-analysis-pinned: true"
[ "${apply_analysis_concurrent_cycle}" = "true" ] && marker_lines+=$'\n'"apply-analysis-concurrent: true"

if [ "${APPLY_ANALYSIS_ROLE}" = "verifying" ] && [ "${apply_analysis_concurrent_cycle}" = "true" ]; then
	role_prose="This is the VERIFYING run of a pinned promote cycle, dispatched while the proving run is still active: the proving and verifying projects run at the same time on the pinned candidate \`apply-analysis-promote-sha\` (the commit the smoke gate tested and that the \`promote-candidate\` branch is frozen on), and the second of the two to reach ready-to-merge promotes it to \`stable\`. Commits merged into \`main\` during the cycle, this run's own merge included, ride the next cycle."
elif [ "${APPLY_ANALYSIS_ROLE}" = "proving" ] && [ "${apply_analysis_concurrent_cycle}" = "true" ]; then
	role_prose="This is the PROVING run of a pinned promote cycle: the orchestrator poller dispatches the verifying run on the next analysis doc while this run is still active, so the proving and verifying projects run at the same time on the pinned candidate (the commit the smoke gate tested on the frozen \`promote-candidate\` branch), and the second of the two to reach ready-to-merge promotes it to \`stable\`. This project's own merge rides the next cycle."
elif [ "${APPLY_ANALYSIS_ROLE}" = "verifying" ] && [ "${apply_analysis_pinned_cycle}" = "true" ]; then
	role_prose="This is the VERIFYING run of a pinned promote cycle. When it reaches ready-to-merge, the orchestrator poller promotes the pinned candidate \`apply-analysis-promote-sha\` to \`stable\`: the commit the smoke gate tested and that the \`promote-candidate\` branch is frozen on. Commits merged into \`main\` during the cycle, this run's own merge included, ride the next cycle."
elif [ "${APPLY_ANALYSIS_ROLE}" = "proving" ] && [ "${apply_analysis_pinned_cycle}" = "true" ]; then
	role_prose="This is the PROVING run of a pinned promote cycle: once it merges, the orchestrator poller dispatches the verifying run on the next analysis doc, and that run's ready-to-merge point promotes the pinned candidate (the commit the smoke gate tested on the frozen \`promote-candidate\` branch) to \`stable\`. This project's own merge rides the next cycle."
elif [ "${APPLY_ANALYSIS_ROLE}" = "verifying" ]; then
	role_prose="This is the VERIFYING run of a promote cycle: it re-proves the pipeline on top of the proving run's merged changes. When it reaches ready-to-merge, the orchestrator poller promotes \`apply-analysis-promote-sha\` to \`stable\` and holds this project's final merge until that release finishes. Its own merge never promotes anything; the next daily cycle covers it."
else
	role_prose="This is the PROVING run of a promote cycle: once it merges, the orchestrator poller dispatches the verifying run on the next analysis doc, and that run's ready-to-merge point promotes \`main\` (including this project's merge) to \`stable\`."
fi
marker_comment="$(cat <<COMMENT
<!-- ${APPLY_ANALYSIS_SOURCE_DOC_MARKER} -->
## Apply-analysis dispatch

${marker_lines}

Dispatched by ${run_url} for the single source doc above; the tracking issue carries \`${APPLY_ANALYSIS_TRACKING_LABEL}\`. ${role_prose} The marker lines are machine-read by the poller and are the loop guard: this doc is never dispatched automatically again.
COMMENT
)"

echo "Dispatching ${APPLY_ANALYSIS_ORCHESTRATE_WORKFLOW_FILE} on ${GITHUB_REF_NAME} for ${selected_doc} (role=${APPLY_ANALYSIS_ROLE})."
gh_retry gh workflow run "${APPLY_ANALYSIS_ORCHESTRATE_WORKFLOW_FILE}" \
	--repo "${GITHUB_REPOSITORY}" \
	--ref "${GITHUB_REF_NAME}" \
	-f "project_description=${project_description}" \
	-f "tracking_labels=${APPLY_ANALYSIS_TRACKING_LABEL}" \
	-f "tracking_comment=${marker_comment}"

echo "APPLY_ANALYSIS_DISPATCHED doc=${selected_doc} role=${APPLY_ANALYSIS_ROLE}"
if [ "${apply_analysis_stall_dispatch}" = "true" ]; then
	# Second line only; the poller and the promote cycle parse the doc= line.
	echo "APPLY_ANALYSIS_DISPATCHED reason=in_flight_stalled stalled=${APPLY_ANALYSIS_STALLED_CSV} idle_hours=${APPLY_ANALYSIS_MIN_IDLE_HOURS}"
	apply_analysis_stall_alert "Apply-analysis: project(s) #${APPLY_ANALYSIS_STALLED_CSV//,/, #} in ${GITHUB_REPOSITORY} have not progressed for ${APPLY_ANALYSIS_MIN_IDLE_HOURS}h (limit ${APPLY_ANALYSIS_STALL_HOURS}h): ${APPLY_ANALYSIS_STALL_REASON_TEXT}. Dispatched ${selected_doc} anyway." || true
fi
emit_output dispatched true
emit_output doc "${selected_doc}"
emit_output role "${APPLY_ANALYSIS_ROLE}"
