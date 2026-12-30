#!/usr/bin/env bash
#
# workflow_failure_heal_autofix_report.sh
#
# Runs as the last failure-path step of the review/autofix workflow
# (.github/workflows/review_autofix.yml, "Report autofix failure to workflow
# failure heal"), in consumer repositories and in coding-workflows alike. When
# the review/autofix run on a pull request has failed, it:
#
#   1. Names the failure (`failure_reason`) from the flags the run already set
#      (reviewer step failed, editor empty no-op, editor changes lost, editor
#      refusal) or from the
#      structured run summary's `finalize_reason`, falling back to
#      `workflow_failure`.
#   2. Counts how many review runs in a row failed on this pull request from
#      the PR comments the run fetched at its start. Editor summaries paired
#      with a later failure comment from the same run do not end the streak.
#      The reporter adds one for this run and makes no API reads for the count
#      (CLAUDE.md §15), except one `gh api user` read for the pipeline login
#      when the caller passes none (AUTOFIX_STREAK_AUTHOR_LOGIN below) and
#      there are PR comments to count. A streak of at least WORKFLOW_HEAL_AUTOFIX_FAILURE_STREAK
#      (default 1, so every failed run) is reported.
#   3. Builds the `autofix_failure` payload (scripts/workflow_failure_heal.py
#      build-autofix-payload) with the run summary line and the tail of the
#      run's own log files as evidence, and sends one `repository_dispatch`
#      (event type `workflow-failure-heal`) to coding-workflows, whose intake
#      diagnoses the failure and opens the heal issue.
#
# The reporter never fails the review job: every exit is 0 and every skip is
# a stable log line prefixed WORKFLOW_HEAL_AUTOFIX_REPORT.
#
# Required env (set by the workflow):
#   GITHUB_REPOSITORY              owner/repo of the pull request
#   GH_TOKEN                       GitHub token (GH_PAT) able to dispatch to coding-workflows
#   PR_NUMBER                      pull request number
#   GITHUB_RUN_ID                  this run
#
# Optional env (have defaults):
#   WORKFLOW_HEAL_ENABLED                  "false" to disable; default on
#   WORKFLOW_HEAL_AUTOFIX_FAILURE_STREAK   consecutive failed runs before reporting (default 1)
#   WORKFLOW_HEAL_UPSTREAM_REPO            dispatch target (default shubhodeep1/coding-workflows)
#   WORKFLOW_HEAL_PY                       path of workflow_failure_heal.py
#   RUNTIME_DIR                            the run's scratch dir (evidence + log tails)
#   PR_PAYLOAD_FILE                        PR JSON fetched at run start
#   PR_ISSUE_COMMENTS_FILE                 PR issue comments JSON fetched at run start
#   REPORT_WORKFLOW_NAME                   caller workflow display name (github.workflow)
#   REPORT_RUN_URL                         this run's URL
#   REPORT_REPORTER_RUN_URL                the reporting run's URL, sent as reporter_run_url
#                                          (default REPORT_RUN_URL). The non-retryable backfill
#                                          (#10476) sets it to its own run, so the OIDC report
#                                          identity binds to the run that requested it while
#                                          --run-url / run_refs keep the historical failed run
#   REPORT_WRAPPER_SHA                     coding-workflows ref the run used (SCRIPT_REF)
#   REPORT_SUMMARY_LINE_FILE               file holding the REVIEW_AUTOFIX_RUN_SUMMARY_V1 line
#   AUTOFIX_EDITOR_EMPTY_NOOP, EDITOR_CHANGES_LOST, EDITOR_NOOP_REFUSAL,
#   EDITOR_NOOP_SUSPICIOUS, RESOLVER_ESCALATED   run flags (true/false)
#   CHANGES_LOST_REDISPATCHED              editor-changes-lost retry outcome; "true" or
#                                          "skipped_peer_inflight" skips the report
#                                          (a retry is already recovering the PR)
#   EDITOR_PREFLIGHT_FAILED                the editor preflight failed (true/false); names
#                                          the failure editor_preflight_failed ahead of the
#                                          other flags (the editor never ran)
#   AUTOFIX_REVIEWERS_FAILED               the reviewer step failed, so the editor never ran
#                                          (true/false); names the failure reviewers_failed,
#                                          after editor_preflight_failed (the preflight step
#                                          runs first) and ahead of the editor flags
#   AUTOFIX_SANDBOX_PREPARE_FAILED         the review sandbox prepare failed, so the editor
#                                          never ran (true/false); names the failure
#                                          sandbox_prepare_failed, after reviewers_failed
#                                          and ahead of the editor flags
#   AUTOFIX_FAILURE_REASON                 failure_reason chosen by the caller (the
#                                          identical-failure cap passes identical_failure_cap);
#                                          wins over the flags when it is a valid reason token
#   FINGERPRINT_CAP_REASON                 failure_reason the identical-failure cap repeats
#                                          (default empty; inherited from the fingerprint-cap-block
#                                          job env); sent as repeated_failure_reason so the intake
#                                          recognises a cap on the resolver's host-only stop
#   AUTOFIX_FAILURE_FP                     fingerprint of the run's review-autofix-failure:v1
#                                          marker, sent as failure_fingerprint when 64 hex
#   PR_CHANGED_FILES_FILE                  the PR's changed files (one path per line) the run
#                                          already wrote; sent as changed_files (absent is fine)
#   AUTOFIX_STREAK_AUTHOR_LOGIN            login the workflow posts failure comments as, used only
#                                          to filter the streak count (default empty; the workflow
#                                          passes the gate's resolved login). When neither this nor
#                                          AUTOFIX_FAILURE_MARKER_AUTHOR is set, the reporter reads
#                                          the token's login (one `gh api user`); without a login
#                                          the streak counts only this run (fail closed)
#   AUTOFIX_FAILURE_MARKER_AUTHOR          login the workflow posts failure comments as (default
#                                          empty). When set, the runs named by that author's
#                                          review-autofix-failure:v1 markers for the PR head in
#                                          PR_ISSUE_COMMENTS_FILE lead run_refs, so the intake
#                                          reads the failed runs' logs (the identical-failure cap
#                                          sets it; its own run has no failed job)
#   REPORT_RUN_HEAD_SHA                    the failed run's own head SHA (default empty; a test
#                                          override). Used only when it is 40 hex; otherwise the
#                                          head comes from the pull_request event file. Not used
#                                          for identical_failure_cap reports (they keep the PR head)
#
# The payload's head_sha is the failed run's own head (issue #9250): the
# REPORT_RUN_HEAD_SHA override, else `.pull_request.head.sha` of
# GITHUB_EVENT_PATH when GITHUB_EVENT_NAME is pull_request and the event's PR
# number is PR_NUMBER, else the PR's current head. A PR head that moved while
# the run was going would otherwise fail the intake's verify_run head check;
# the intake still binds the older head to the PR through its compare
# (--head-ancestor) check. No API call: the event file is already on disk.
#
# Ownership facts for the intake's self-inflicted routing ride in the payload:
# base_branch (the PR JSON's base.ref), script_ref (REPORT_WRAPPER_SHA),
# changed_files (PR_CHANGED_FILES_FILE) and crash_file (extracted from the
# evidence, which includes the stage stderr tail the run assembled). No API call.

set -uo pipefail

log()
{
	echo "WORKFLOW_HEAL_AUTOFIX_REPORT $*"
}

ENABLED="${WORKFLOW_HEAL_ENABLED:-true}"
UPSTREAM_REPO="${WORKFLOW_HEAL_UPSTREAM_REPO:-shubhodeep1/coding-workflows}"
REPO="${GITHUB_REPOSITORY:-}"
PR="${PR_NUMBER:-}"
RUN_ID="${GITHUB_RUN_ID:-}"
RUN_URL="${REPORT_RUN_URL:-${GITHUB_SERVER_URL:-https://github.com}/${REPO}/actions/runs/${RUN_ID}}"
REPORTER_RUN_URL="${REPORT_REPORTER_RUN_URL:-${RUN_URL}}"
WORKFLOW_NAME="${REPORT_WORKFLOW_NAME:-${GITHUB_WORKFLOW:-review_autofix}}"
WRAPPER_SHA="$(printf '%s' "${REPORT_WRAPPER_SHA:-}" | tr '[:upper:]' '[:lower:]')"
STREAK_THRESHOLD="${WORKFLOW_HEAL_AUTOFIX_FAILURE_STREAK:-1}"
case "${STREAK_THRESHOLD}" in
	''|*[!0-9]*|0) STREAK_THRESHOLD=1 ;;
esac
export PYTHONDONTWRITEBYTECODE=1

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HEAL_PY="${WORKFLOW_HEAL_PY:-${script_dir}/workflow_failure_heal.py}"

# Optional helpers (staged by the review workflow; absent in tests).
if [ -f "${script_dir}/gh_helpers.sh" ]; then
	# shellcheck disable=SC1091
	source "${script_dir}/gh_helpers.sh" 2>/dev/null || true
fi
type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }

# --- Gates -----------------------------------------------------------------

if [ "$(printf '%s' "${ENABLED}" | tr '[:upper:]' '[:lower:]')" = "false" ]; then
	log "skip reason=disabled (WORKFLOW_HEAL_ENABLED=false) repo=${REPO}"
	exit 0
fi
if [ -z "${REPO}" ] || ! [[ "${PR}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${RUN_ID}" =~ ^[0-9]+$ ]]; then
	log "skip reason=missing_context repo=${REPO:-none} pr=${PR:-none} run=${RUN_ID:-none}"
	exit 0
fi
if [ ! -f "${HEAL_PY}" ]; then
	log "skip reason=heal_helper_missing path=${HEAL_PY}"
	exit 0
fi
if [ "${RESOLVER_ESCALATED:-false}" = "true" ]; then
	# ai:resolver-escalated is applied to the PR; the label-triggered heal
	# wrapper reports that escalation with the resolver's own evidence.
	log "skip reason=resolver_escalated pr=${PR}"
	exit 0
fi

WORK_DIR="${RUNTIME_DIR:-${TMPDIR:-/tmp}}"
[ -d "${WORK_DIR}" ] || WORK_DIR="${TMPDIR:-/tmp}"
REPORT_DIR="${WORK_DIR}/workflow_heal_autofix_report"
mkdir -p "${REPORT_DIR}"

# --- Failure reason ----------------------------------------------------------

SUMMARY_LINE_FILE="${REPORT_SUMMARY_LINE_FILE:-${WORK_DIR}/review_autofix_run_summary_line.txt}"
FINALIZE_REASON=""
if [ -s "${SUMMARY_LINE_FILE}" ]; then
	FINALIZE_REASON="$(sed -n 's/^REVIEW_AUTOFIX_RUN_SUMMARY_V1 //p' "${SUMMARY_LINE_FILE}" | head -1 | jq -r '.finalize_reason // ""' 2>/dev/null || echo "")"
fi
if [ -n "${AUTOFIX_FAILURE_REASON:-}" ] && [[ "${AUTOFIX_FAILURE_REASON}" =~ ^[a-z][a-z0-9_:-]{0,79}$ ]]; then
	FAILURE_REASON="${AUTOFIX_FAILURE_REASON}"
elif [ "${EDITOR_PREFLIGHT_FAILED:-false}" = "true" ]; then
	FAILURE_REASON="editor_preflight_failed"
elif [ "${AUTOFIX_REVIEWERS_FAILED:-false}" = "true" ]; then
	# The reviewer step failed, so the editor never ran.
	FAILURE_REASON="reviewers_failed"
elif [ "${AUTOFIX_SANDBOX_PREPARE_FAILED:-false}" = "true" ]; then
	# The review sandbox could not be prepared, so the editor never ran.
	FAILURE_REASON="sandbox_prepare_failed"
elif [ "${AUTOFIX_EDITOR_EMPTY_NOOP:-false}" = "true" ]; then
	FAILURE_REASON="editor_empty_noop"
elif [ "${EDITOR_CHANGES_LOST:-false}" = "true" ]; then
	FAILURE_REASON="editor_changes_lost"
elif [ "${EDITOR_NOOP_REFUSAL:-false}" = "true" ]; then
	FAILURE_REASON="editor_refusal"
elif [ -n "${FINALIZE_REASON}" ] && [[ "${FINALIZE_REASON}" =~ ^[a-z][a-z0-9_:-]{0,79}$ ]]; then
	FAILURE_REASON="${FINALIZE_REASON}"
else
	FAILURE_REASON="workflow_failure"
fi
# A confirmed model-provider outage (scripts/provider_outage.py) is a
# repo-wide event with its own tracker and alert, not a PR defect: no per-PR
# heal issue (issue #6633).
if [ "${FAILURE_REASON}" = "provider_unavailable" ]; then
	log "skip reason=provider_unavailable pr=${PR}"
	exit 0
fi
# A Claude pool capacity wait (issue #7370) is the same repo-wide pause: the
# capacity tracker and the hourly resume pass handle it, so no heal issue.
if [ "${FAILURE_REASON}" = "claude_capacity" ]; then
	log "skip reason=claude_capacity pr=${PR}"
	exit 0
fi
# The conflict resolver answered BLOCKED (issue #11003): a semantic conflict
# the run handed to the unblock judge (PR labelled ai:review-autofix-failed),
# not a workflow defect, so no heal report. The intake's skip_reason() drops
# it too, including identical-failure-cap reports that repeat it.
if [ "${FAILURE_REASON}" = "semantic_conflict" ]; then
	log "skip reason=semantic_conflict pr=${PR}"
	exit 0
fi
# Lost editor changes that the run already retried (a fresh review was
# dispatched, or one was already in flight) are being recovered: the run posts
# no failure comment and ends green, so the intake would only reject the
# report as not_failed and page (PR #8718, run 41564230342, 2026-11-03). The
# retry-unavailable paths need a person and are still reported (the CAN_PUSH
# path also posts a PR failure comment; push-disabled sends only a Telegram
# WARNING). Those runs also end green, so the intake accepts their report only
# while the run is still in progress and may still reject it as not_failed.
if [ "${FAILURE_REASON}" = "editor_changes_lost" ] \
	&& { [ "${CHANGES_LOST_REDISPATCHED:-}" = "true" ] || [ "${CHANGES_LOST_REDISPATCHED:-}" = "skipped_peer_inflight" ]; }; then
	log "skip reason=changes_lost_retrying pr=${PR} redispatched=${CHANGES_LOST_REDISPATCHED}"
	exit 0
fi

# --- Streak ------------------------------------------------------------------

COMMENTS_FILE="${PR_ISSUE_COMMENTS_FILE:-}"
PRIOR_FAILURES=0
# Security-pass finding autofix-streak-counts-untrusted-comments: only the
# pipeline identity's comments may count toward or end the streak, because any
# PR commenter can post text that starts like a failure comment or an editor
# summary. The login comes from the caller (the cap path's
# AUTOFIX_FAILURE_MARKER_AUTHOR, else the gate's resolved login in
# AUTOFIX_STREAK_AUTHOR_LOGIN), else from the token itself. Without a valid
# login, or with a staged helper that predates the filter, the streak counts
# only this run (fail closed): an unfiltered count could be inflated by
# forged comments to force heal dispatches.
# Prints the sanitized login when it is a valid GitHub login, else nothing.
# Each source is validated before the next is tried, so a malformed caller
# value still falls through to the token's own login.
streak_valid_login()
{
	local candidate
	candidate="$(printf '%s' "${1:-}" | head -1 | tr -d '[:space:]')"
	if [[ "${candidate}" =~ ^[A-Za-z0-9-]{1,39}(\[bot\])?$ ]]; then
		printf '%s' "${candidate}"
	fi
	return 0
}
STREAK_AUTHOR_LOGIN="${AUTOFIX_FAILURE_MARKER_AUTHOR:-}"
STREAK_AUTHOR_LOGIN="$(streak_valid_login "${STREAK_AUTHOR_LOGIN}")"
if [ -z "${STREAK_AUTHOR_LOGIN}" ]; then
	STREAK_AUTHOR_LOGIN="$(streak_valid_login "${AUTOFIX_STREAK_AUTHOR_LOGIN:-}")"
fi
if [ -z "${STREAK_AUTHOR_LOGIN}" ] && [ -n "${GH_TOKEN:-}" ] && [ -n "${COMMENTS_FILE}" ] && [ -s "${COMMENTS_FILE}" ]; then
	# CLAUDE.md §15 / unattended §14: no call this reporter already makes
	# returns the identity authenticated by GH_TOKEN (the PR and comments
	# reads come from the run's start), and the gate resolves it only when its
	# cap scan runs. One read, only on a failed run with PR comments to count.
	STREAK_AUTHOR_LOGIN="$(gh_retry gh api user --jq '.login // ""' 2>/dev/null || echo "")"
	STREAK_AUTHOR_LOGIN="$(streak_valid_login "${STREAK_AUTHOR_LOGIN}")"
fi
STREAK_ARGS=(--comments-json "${COMMENTS_FILE}")
STREAK_AUTHOR_FILTER="off"
STREAK_COUNT_PRIOR="false"
if [ -n "${STREAK_AUTHOR_LOGIN}" ] && grep -q 'autofix-failure-streak-author-login:v1' "${HEAL_PY}" 2>/dev/null; then
	STREAK_ARGS+=(--author-login "${STREAK_AUTHOR_LOGIN}")
	STREAK_AUTHOR_FILTER="on"
	STREAK_COUNT_PRIOR="true"
elif [ -n "${STREAK_AUTHOR_LOGIN}" ]; then
	log "warn reason=streak_author_filter_unavailable pr=${PR}; staged helper predates the author filter, counting this run only"
else
	log "warn reason=streak_author_login_unavailable pr=${PR}; counting this run only"
fi
if [ "${STREAK_COUNT_PRIOR}" != "true" ]; then
	:
elif [ -n "${COMMENTS_FILE}" ] && [ -s "${COMMENTS_FILE}" ]; then
	PRIOR_FAILURES="$(python3 "${HEAL_PY}" autofix-failure-streak "${STREAK_ARGS[@]}" 2>/dev/null || echo 0)"
	[[ "${PRIOR_FAILURES}" =~ ^[0-9]+$ ]] || PRIOR_FAILURES=0
else
	log "warn pr_comments_unavailable pr=${PR}; counting this run only"
fi
STREAK=$((PRIOR_FAILURES + 1))
if [ "${FAILURE_REASON}" = "identical_failure_cap" ] && [ "${PRIOR_FAILURES}" -gt 0 ]; then
	# The cap run stops in the gate and posts a cap comment, not a failure
	# comment: the failures are exactly the ones already on the PR.
	STREAK="${PRIOR_FAILURES}"
fi
if [ "${STREAK}" -lt "${STREAK_THRESHOLD}" ]; then
	log "skip reason=below_streak pr=${PR} reason=${FAILURE_REASON} streak=${STREAK} threshold=${STREAK_THRESHOLD} streak_author_filter=${STREAK_AUTHOR_FILTER}"
	exit 0
fi

# --- Evidence ----------------------------------------------------------------

EVIDENCE_FILE="${REPORT_DIR}/evidence.txt"
{
	echo "failure_reason=${FAILURE_REASON}"
	echo "finalize_reason=${FINALIZE_REASON:-unknown}"
	echo "consecutive_failed_runs=${STREAK}"
	echo "flags: EDITOR_PREFLIGHT_FAILED=${EDITOR_PREFLIGHT_FAILED:-} AUTOFIX_REVIEWERS_FAILED=${AUTOFIX_REVIEWERS_FAILED:-} AUTOFIX_SANDBOX_PREPARE_FAILED=${AUTOFIX_SANDBOX_PREPARE_FAILED:-} AUTOFIX_EDITOR_EMPTY_NOOP=${AUTOFIX_EDITOR_EMPTY_NOOP:-} EDITOR_NOOP_SUSPICIOUS=${EDITOR_NOOP_SUSPICIOUS:-} EDITOR_NOOP_REFUSAL=${EDITOR_NOOP_REFUSAL:-} EDITOR_CHANGES_LOST=${EDITOR_CHANGES_LOST:-} HAS_PR_DIFF=${HAS_PR_DIFF:-} PR_DIFF_SOURCE=${PR_DIFF_SOURCE:-}"
	# The step's first error ("Assemble failure evidence"), as an ::error:: line
	# so the intake's error signature ranks it first; the tails below often
	# carry only model output. Written to the evidence file, never to stdout.
	# A value of only CR/LF/blanks emits nothing: a bare ::error:: line would
	# become a signature shared by every such report.
	heal_first_error_line="$(printf '%s' "${AUTOFIX_FAILURE_FIRST_ERROR:-}" | tr -d '\r\n' | cut -c1-400)"
	if [ -n "${heal_first_error_line//[[:space:]]/}" ]; then
		printf '::error::%s\n' "${heal_first_error_line}"
	fi
	# The bounded stderr tail of the failing stages ("Assemble failure
	# evidence"): it carries the shell error that names the crash file.
	if [ -n "${RUNTIME_DIR:-}" ] && [ -s "${RUNTIME_DIR}/failure_evidence_tail.txt" ]; then
		echo "--- failure_evidence_tail.txt (tail) ---"
		tail -n 40 "${RUNTIME_DIR}/failure_evidence_tail.txt" 2>/dev/null | cut -c1-400
	fi
	# Per-slot / summariser exit codes and self-named script errors when the
	# reviewer step failed ("Post editor summary comment" writes it).
	if [ -n "${RUNTIME_DIR:-}" ] && [ -s "${RUNTIME_DIR}/reviewers_failure_evidence.txt" ]; then
		echo "--- reviewers_failure_evidence.txt ---"
		head -n 40 "${RUNTIME_DIR}/reviewers_failure_evidence.txt" 2>/dev/null | cut -c1-400
	fi
	# The sandbox prepare's last error and the prepare stderr tail when the
	# review sandbox could not be prepared ("Post editor summary comment").
	if [ -n "${RUNTIME_DIR:-}" ] && [ -s "${RUNTIME_DIR}/sandbox_prepare_failure_evidence.txt" ]; then
		echo "--- sandbox_prepare_failure_evidence.txt ---"
		head -n 10 "${RUNTIME_DIR}/sandbox_prepare_failure_evidence.txt" 2>/dev/null | cut -c1-400
		echo "--- sandbox_prepare_stderr.txt (tail) ---"
		tail -n 40 "${RUNTIME_DIR}/sandbox_prepare_stderr.txt" 2>/dev/null | cut -c1-400
	fi
	if [ -s "${SUMMARY_LINE_FILE}" ]; then
		head -c 6000 "${SUMMARY_LINE_FILE}"
		echo
	fi
	# Tail of the run's own log files (bounded): the codex / editor logs the
	# workflow keeps in RUNTIME_DIR until its cleanup step.
	if [ -n "${RUNTIME_DIR:-}" ] && [ -d "${RUNTIME_DIR}" ]; then
		while IFS= read -r log_file; do
			[ -n "${log_file}" ] || continue
			echo "--- $(basename "${log_file}") (tail) ---"
			tail -n 40 "${log_file}" 2>/dev/null | cut -c1-400
		done < <(find "${RUNTIME_DIR}" -maxdepth 1 -type f \( -name '*log*.txt' -o -name '*.log' \) -size +0 2>/dev/null | sort | head -3)
	fi
} > "${EVIDENCE_FILE}" 2>/dev/null

# --- PR payload ----------------------------------------------------------------

PR_JSON_FILE="${PR_PAYLOAD_FILE:-}"
if [ -z "${PR_JSON_FILE}" ] || ! jq -e 'type == "object" and (.number != null)' "${PR_JSON_FILE}" >/dev/null 2>&1; then
	PR_JSON_FILE="${REPORT_DIR}/pr.json"
	PR_FETCH_ERROR_FILE="${REPORT_DIR}/pr_fetch_error.txt"
	if ! gh_retry gh api --method GET "repos/${REPO}/pulls/${PR}" > "${PR_JSON_FILE}" 2> "${PR_FETCH_ERROR_FILE}"; then
		log "skip reason=pr_fetch_failed pr=${PR} detail=$(head -c 300 "${PR_FETCH_ERROR_FILE}" | tr '\n' ' ')"
		exit 0
	fi
fi

# --- Run head (issue #9250) ---------------------------------------------------------

# The failed run's own head, so the intake's verify_run (run.head_sha ==
# payload.head_sha) holds even when the PR head moved during the run. Both
# sources are untrusted: 40 lowercase hex only, and the intake re-checks the
# value against the run object and the PR head's ancestry. Only when the staged
# helper knows --run-head-sha (an older copy would reject it and the report
# would be lost). pull_request_target is left out: that run's head is the base
# branch, not the PR head. The identical_failure_cap report is left out too: its
# counted failure markers carry the gate head (the API PR read), and the cap
# only reports when the PR head still equals that gate head, so the event head
# would miss those markers and drop the failed runs from run_refs.
RUN_HEAD_SHA=""
RUN_HEAD_SOURCE="none"
if [ "${FAILURE_REASON}" != "identical_failure_cap" ] && grep -q 'run-head-sha' "${HEAL_PY}" 2>/dev/null; then
	if [ -n "${REPORT_RUN_HEAD_SHA:-}" ]; then
		RUN_HEAD_OVERRIDE="$(printf '%s' "${REPORT_RUN_HEAD_SHA}" | tr '[:upper:]' '[:lower:]')"
		if [[ "${RUN_HEAD_OVERRIDE}" =~ ^[0-9a-f]{40}$ ]]; then
			RUN_HEAD_SHA="${RUN_HEAD_OVERRIDE}"
			RUN_HEAD_SOURCE="override"
		fi
	fi
	if [ -z "${RUN_HEAD_SHA}" ] && [ "${GITHUB_EVENT_NAME:-}" = "pull_request" ] \
		&& [ -n "${GITHUB_EVENT_PATH:-}" ] && [ -f "${GITHUB_EVENT_PATH}" ] && [ -r "${GITHUB_EVENT_PATH}" ]; then
		RUN_HEAD_EVENT_SHA="$(jq -r '.pull_request.head.sha // ""' "${GITHUB_EVENT_PATH}" 2>/dev/null | head -1 | tr '[:upper:]' '[:lower:]' || echo "")"
		RUN_HEAD_EVENT_PR="$(jq -r '.pull_request.number // ""' "${GITHUB_EVENT_PATH}" 2>/dev/null | head -1 || echo "")"
		if [[ "${RUN_HEAD_EVENT_SHA}" =~ ^[0-9a-f]{40}$ ]] && [ "${RUN_HEAD_EVENT_PR}" = "${PR}" ]; then
			RUN_HEAD_SHA="${RUN_HEAD_EVENT_SHA}"
			RUN_HEAD_SOURCE="event"
		fi
	fi
fi
PR_HEAD_SHA_FOR_LOG="$(jq -r '.head.sha // ""' "${PR_JSON_FILE}" 2>/dev/null | head -1 | tr -cd '0-9a-fA-F' || echo "")"

# --- Build, validate, dispatch ----------------------------------------------------

PAYLOAD_FILE="${REPORT_DIR}/payload.json"
BUILD_ARGS=(--repo "${REPO}" --pr-json "${PR_JSON_FILE}" --workflow-name "${WORKFLOW_NAME}" --failure-reason "${FAILURE_REASON}" \
	--failure-evidence-file "${EVIDENCE_FILE}" --failure-streak "${STREAK}" --run-id "${RUN_ID}" --run-url "${RUN_URL}" \
	--wrapper-sha "${WRAPPER_SHA}" --reporter-run-url "${REPORTER_RUN_URL}")
if [ -n "${COMMENTS_FILE}" ] && [ -s "${COMMENTS_FILE}" ]; then
	BUILD_ARGS+=(--comments-json "${COMMENTS_FILE}")
fi
if [[ "${AUTOFIX_FAILURE_FP:-}" =~ ^[0-9a-f]{64}$ ]]; then
	BUILD_ARGS+=(--failure-fingerprint "${AUTOFIX_FAILURE_FP}")
fi
# Only when the staged helper knows the flag (an older copy would reject it and
# the report would be lost).
if [ -n "${AUTOFIX_FAILURE_MARKER_AUTHOR:-}" ] && grep -q 'failure-marker-author' "${HEAL_PY}" 2>/dev/null; then
	BUILD_ARGS+=(--failure-marker-author "${AUTOFIX_FAILURE_MARKER_AUTHOR}")
fi
# Ownership facts: only when the staged helper knows the flags (an older copy
# would reject them and the report would be lost; the intake then routes the
# report without ownership, as before).
if grep -q 'classify-crash-ownership' "${HEAL_PY}" 2>/dev/null; then
	BASE_BRANCH_REF="$(jq -r '.base.ref // ""' "${PR_JSON_FILE}" 2>/dev/null || echo "")"
	BUILD_ARGS+=(--base-branch "${BASE_BRANCH_REF}" --script-ref "${REPORT_WRAPPER_SHA:-}")
	if [ -n "${PR_CHANGED_FILES_FILE:-}" ] && [ -s "${PR_CHANGED_FILES_FILE}" ]; then
		BUILD_ARGS+=(--changed-files-file "${PR_CHANGED_FILES_FILE}")
	fi
fi
# The failure reason an identical-failure cap report repeats, so the intake can
# recognise a cap that only repeats the resolver's host-only stop (#6738, #6756). Taken
# from the gate's FINGERPRINT_CAP_REASON (job env of fingerprint-cap-block),
# else from the trusted head markers already fetched; never from the evidence
# text, which carries PR-influenced log tails. Empty keeps the old dispatch.
REPEATED_FAILURE_REASON=""
if [ "${FAILURE_REASON}" = "identical_failure_cap" ] && grep -q 'repeated-failure-reason' "${HEAL_PY}" 2>/dev/null; then
	if [[ "${FINGERPRINT_CAP_REASON:-}" =~ ^[a-z][a-z0-9_:-]{0,79}$ ]]; then
		REPEATED_FAILURE_REASON="${FINGERPRINT_CAP_REASON}"
	elif [ -n "${COMMENTS_FILE}" ] && [ -s "${COMMENTS_FILE}" ] && [ -n "${AUTOFIX_FAILURE_MARKER_AUTHOR:-}" ]; then
		CAP_HEAD_SHA="$(jq -r '.head.sha // ""' "${PR_JSON_FILE}" 2>/dev/null || echo "")"
		if [[ "${CAP_HEAD_SHA}" =~ ^[0-9a-fA-F]{40}$ ]]; then
			CAP_MARKER_REASON="$(python3 "${HEAL_PY}" autofix-identical-failure-count --comments-json "${COMMENTS_FILE}" \
				--head-sha "${CAP_HEAD_SHA}" --author-login "${AUTOFIX_FAILURE_MARKER_AUTHOR}" 2>/dev/null \
				| sed -n 's/^reason=//p' | head -1 || true)"
			if [[ "${CAP_MARKER_REASON}" =~ ^[a-z][a-z0-9_:-]{0,79}$ ]]; then
				REPEATED_FAILURE_REASON="${CAP_MARKER_REASON}"
			fi
		fi
	fi
fi
if [ -n "${REPEATED_FAILURE_REASON}" ]; then
	BUILD_ARGS+=(--repeated-failure-reason "${REPEATED_FAILURE_REASON}")
fi
if [ -n "${RUN_HEAD_SHA}" ]; then
	BUILD_ARGS+=(--run-head-sha "${RUN_HEAD_SHA}")
fi
if ! python3 "${HEAL_PY}" build-autofix-payload "${BUILD_ARGS[@]}" > "${PAYLOAD_FILE}" 2> "${REPORT_DIR}/build_error.txt"; then
	log "skip reason=payload_build_failed pr=${PR} detail=$(head -c 200 "${REPORT_DIR}/build_error.txt" | tr '\n' ' ')"
	exit 0
fi

# Host-only resolver stops (#6745) are forwarded, not dropped: the intake
# verifies their provenance and posts one PR diagnosis with ai:needs-human
# (#6756), falling back to its own host_only_conflict_manual_merge skip, so no
# heal issue is filed for them either way.
SKIP_REASON="$(python3 "${HEAL_PY}" skip-reason --payload-json "${PAYLOAD_FILE}" --self-repo "${REPO}" --defer-host-only-autofix 2>/dev/null || echo "")"
if [ -n "${SKIP_REASON}" ]; then
	log "skip reason=${SKIP_REASON} pr=${PR} failure=${FAILURE_REASON}"
	exit 0
fi

# The report is enveloped under client_payload.report: GitHub rejects a
# client_payload with more than 10 top-level properties (HTTP 422).
# Report identity (issue #6559): see workflow_failure_heal_report.sh. Only
# when the staged helper knows the subcommand (an older copy would fail it);
# the token file is 0600, never printed, and removed on exit.
IDENTITY_FILE="${REPORT_DIR}/report_identity.jwt"
DISPATCH_FILE="${REPORT_DIR}/dispatch.json"
trap 'rm -f "${IDENTITY_FILE}" "${DISPATCH_FILE}"' EXIT
WRAP_ARGS=(--payload-json "${PAYLOAD_FILE}")
if grep -q 'request-report-identity' "${HEAL_PY}" 2>/dev/null; then
	IDENTITY_STATUS="$(python3 "${HEAL_PY}" request-report-identity --out "${IDENTITY_FILE}" 2>/dev/null || echo "identity=absent reason=helper_failed")"
	IDENTITY_STATUS="$(printf '%s' "${IDENTITY_STATUS}" | head -1 | tr -cd 'A-Za-z0-9_=. -')"
	log "${IDENTITY_STATUS:-identity=absent reason=unknown} pr=${PR}"
	if [ -s "${IDENTITY_FILE}" ]; then
		WRAP_ARGS+=(--report-identity-file "${IDENTITY_FILE}")
	fi
else
	log "identity=absent reason=helper_outdated pr=${PR}"
fi
if ! python3 "${HEAL_PY}" wrap-dispatch "${WRAP_ARGS[@]}" > "${DISPATCH_FILE}" 2> "${REPORT_DIR}/build_error.txt"; then
	log "skip reason=dispatch_envelope_failed pr=${PR} detail=$(head -c 200 "${REPORT_DIR}/build_error.txt" | tr '\n' ' ')"
	exit 0
fi
DISPATCH_ERROR_FILE="${REPORT_DIR}/dispatch_error.txt"
if ! gh_retry gh api -X POST "repos/${UPSTREAM_REPO}/dispatches" --input "${DISPATCH_FILE}" >/dev/null 2> "${DISPATCH_ERROR_FILE}"; then
	log "skip reason=dispatch_denied pr=${PR} failure=${FAILURE_REASON} streak=${STREAK} upstream=${UPSTREAM_REPO} detail=$(head -c 300 "${DISPATCH_ERROR_FILE}" | tr '\n' ' ')"
	exit 0
fi
log "dispatched pr=${PR} failure=${FAILURE_REASON} streak=${STREAK} workflow=${WORKFLOW_NAME} wrapper_sha=${WRAPPER_SHA:-none} upstream=${UPSTREAM_REPO} streak_author_filter=${STREAK_AUTHOR_FILTER} run_head=${RUN_HEAD_SHA:-none} run_head_source=${RUN_HEAD_SOURCE} pr_head=${PR_HEAD_SHA_FOR_LOG:-none}"
exit 0
