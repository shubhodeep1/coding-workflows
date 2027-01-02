#!/usr/bin/env bash
# Signed job-token comments (run-volume plan item 15): route this script's
# gh comment calls through the shim even when no earlier step loaded it.
[ -z "${BASH_SOURCE[0]:-}" ] || AI_COMMENT_SIG_ACTIVATE_ONLY=1 source "$(dirname "${BASH_SOURCE[0]}")/gh_helpers.sh" >/dev/null 2>&1 || true
# review_merge_train.sh — serialize ai/issue-* PRs that edit the same files.
#
# Problem this solves: when several ai/issue-* PRs open against one base
# within minutes and edit the same files (an auto-heal burst opened 14
# issues for one incident in tele-funtoken-msg-scoring on 2026-09-07; the
# binance-blessings project-249 wave ran three phases into twap_router.py),
# every merge of one sibling makes every remaining sibling conflict. Each of
# those then spends a reviewer pass, an editor pass and a Codex resolver
# round, and the cycle repeats on the next merge: O(n^2) resolver runs and
# one "Merge conflicts resolved automatically" ping per run.
#
# Policy (Q2 = "lowest PR number wins"): a PR whose changed files overlap an
# OLDER open same-repository ai/issue-* PR on the same base is queued — labelled
# ai:merge-queued and its review run soft-exits — until every older
# overlapping PR is merged or closed. Fork heads are never blockers.
# Issue #6570 (plan P1, docs/plans/remove-unattended-pipeline-stuck-states-plan.md)
# narrows "overlap" with three default-on rules, applied in this order to each
# path-overlapping older PR by _mt_blockers_for_into (so gate and release
# always decide the same way):
#   1. Priority lane (MERGE_TRAIN_PRIORITY_LABELS): a PR whose verified linked
#      issue carries a priority label never waits behind a verified
#      non-priority PR. Two priority PRs keep lowest-number-first.
#   2. Bounded head (MERGE_TRAIN_HEAD_MAX_AGE_HOURS): an older PR that is not
#      itself queued and has been under review longer than the cap stops
#      blocking. Incomplete history or an unverified PR keeps the blocker.
#   3. Real conflicts (MERGE_TRAIN_CONFLICT_CHECK_ENABLED): an older PR whose
#      head `git merge-tree --write-tree` merges cleanly with this PR's head
#      stops blocking. Any git error keeps the blocker (conflict=unknown).
# Every rule can only remove a blocker; any failure keeps today's behaviour.
# The queue
# is released by the `release` subcommand, run from cancel_on_pr_close.yml whenever a PR closes
# (event path, immediate) and from orchestrate_poll.yml on every tick
# (backstop; runs even when the repo has no active orchestrator project).
#
# Usage:
#   review_merge_train.sh gate      # inside review_autofix.yml, before reviewers
#   review_merge_train.sh release   # after a PR closes / on every poll tick
#
# Env (both):
#   GH_TOKEN, GITHUB_REPOSITORY            required
#   MERGE_TRAIN_ENABLED                    default true; any other value = no-op
#   MERGE_TRAIN_MAX_OLDER_PRS              default 20; older PRs examined per PR
#   MERGE_TRAIN_IGNORE_PATHS                default .ai/.workspace_source_manifest.txt;
#                                           exact paths separated by comma/newline, none disables
#   MERGE_TRAIN_LABEL                      default ai:merge-queued
#   MERGE_TRAIN_HEAD_REF_PREFIX            default ai/issue-
#   MERGE_TRAIN_ALLOW_WORKFLOW_EDITS       default true; forwarded on dispatch
#   MERGE_TRAIN_CONFLICT_CHECK_ENABLED     default true (true/1/yes/on); other = off
#   MERGE_TRAIN_HEAD_MAX_AGE_HOURS         default 6; 0 disables the age bypass;
#                                          a non-integer warns and falls back to 6
#   MERGE_TRAIN_PRIORITY_LABELS            default ai:workflow-heal,ai:security,ai:priority
#                                          (comma-separated); empty, none or off
#                                          disables the priority lane
# Env (gate):
#   PR_NUMBER, BASE_BRANCH, TARGET_BRANCH  required (TARGET_BRANCH = PR head ref)
#   IS_SMOKE_TEST                         only literal true bypasses overlap checks
#   PR_DIFF_FILE                           optional; parsed for this PR's paths
#   GITHUB_ENV                             receives AUTOFIX_MERGE_QUEUED=true and
#                                          AUTOFIX_STALE_BASE_SKIP=true when queued
# Env (release):
#   BASE_BRANCH                            optional; restrict to PRs on this base
#   MERGE_TRAIN_DISPATCH_WORKFLOWS         default "ai-review.yml internal-review.yml review_autofix.yml"
#   MERGE_TRAIN_STALE_UNATTRIBUTED_RUN_HOURS default 6; 0 = off. Age after which an
#                                          untitled, not-started review dispatch stops
#                                          making the active-run listing incomplete
#                                          (_mt_inflight_review_branches)
#   MERGE_TRAIN_STALL_ALERT_HOURS          default 24; 0 = off. Age of the oldest
#                                          still-queued PR that triggers the daily
#                                          queue-age note (_mt_release_stall_alert)
#   MERGE_TRAIN_STALL_ALERT_HOUR_UTC       default 1 (09:00 SGT); first UTC hour of the
#                                          3-hour slot in which the note may be sent
#   FORWARD_MERGE_FALLBACK_AUTO_MERGE      default true; only literal true lets the
#                                          final-CI resume enable merge-commit
#                                          auto-merge on an auto/forward-merge-stable-*
#                                          head (_mt_final_ci_merge_resume)
#   MERGE_TRAIN_TG_HELPERS                 path of scripts/tg_helpers.sh from the trusted
#                                          support checkout; unset = no queue-age note
#   TG_BOT_SECRET, TG_ADMIN_CHAT_ID, ALERT_MSG_LEVEL   scripts/tg_helpers.sh
#
# API budget (CLAUDE.md §15), all REST via `gh api`:
#   gate:    1 list call (open PRs on BASE_BRANCH, oldest first) +
#            ceil(files/100) `pulls/N/files` calls per older ai/issue-* PR,
#            at most MERGE_TRAIN_MAX_OLDER_PRS PRs; this PR's own paths come
#            from PR_DIFF_FILE (already fetched by review_collect_pr_metadata.sh)
#            and fall back to one `pulls/PR/files` call when the diff is empty,
#            unparseable, or uses Git C-quoted paths; +1 paginated comments-list
#            call whenever blockers exist, plus conditional label/comment writes
#            when queue state changes. When at least one older PR overlaps
#            and the priority lane is on (or an overlapping blocker is older
#            than MERGE_TRAIN_HEAD_MAX_AGE_HOURS), +1 aliased GraphQL call
#            (_mt_pr_meta_prefetch) covers this PR and every overlapping
#            blocker. The conflict check uses git only (a `git fetch` by SHA of
#            missing heads plus `git merge-tree`), no API calls.
#            Gate-side release adds one comments-list
#            call, up to one marker PATCH, and one label DELETE. A marker lookup
#            adds one cached /user read; a bypass candidate adds a paginated
#            issues/N/events read and one collaborator-permission read.
#   release: 1 list call (open PRs, all bases, 100 per page) + the active-run
#            listing that prevents dispatch beside an active review (one
#            `actions/runs?status=<s>` call per 100 runs for each of
#            requested, pending, queued, waiting, in_progress, then all five
#            again, follow-ups bounded by created_at,
#            at most 10 each — normally 10 calls — read once,
#            only when a queued PR passes the base filter; see
#            _mt_inflight_review_branches) + files calls
#            as above, cached per PR for the run; at most 1 GraphQL call per
#            evaluated queued PR with overlapping blockers, covering only PR
#            numbers not already cached this run; one /user read on the first
#            marker lookup; each unblocked queued PR adds
#            1 comments-list call and up to 1 marker PATCH before its label-
#            removal claim. A release adds 1 workflow dispatch and a best-effort
#            released-comment upsert. A failed dispatch tries to restore the
#            label (best-effort, +1 call) so the next release
#            invocation retries it; if that restore fails too, a ::warning:: is
#            logged and the PR stays unlabelled until its next review-triggering
#            event (push, re-run, or orchestrator stall recovery).
#
# Fail-open contract: general lookup failures, missing input or unexpected shape log
# a ::warning:: and exit 0 WITHOUT queuing (gate) or WITHOUT releasing
# (release). An incomplete active-run listing counts as such a failure:
# release then leaves every queued PR queued (MERGE_TRAIN_RELEASE_RUNS_INCOMPLETE)
# rather than dispatch beside a review it could not see. The train only ever
# delays a review run; it never blocks a
# merge, and a PR that is wrongly left queued is picked up by the next
# release tick once its blockers are gone. After blockers are known, an
# unverifiable or unconsumed *bypass* keeps the PR queued.
set -euo pipefail

_mt_log() { printf '%s\n' "$*"; _mc_note_queue_line "$*" 2>/dev/null || true; }
_mt_warn() { printf '::warning::%s\n' "$*"; }
# Merge queue controller shadow comparison (issue #12240): _mt_log keeps this
# tick's queue outcomes (MERGE_LEASE / FINAL_CI_MERGE_RESUME /
# MERGE_TRAIN_RELEASED lines, at most 500) as "<pr> <token>" in
# _MC_QUEUE_NOTES for MERGE_CONTROLLER_COMPARE. Pure bash, no output, always 0.
_MC_QUEUE_NOTES=""
_MC_QUEUE_NOTES_COUNT=0
_mc_note_queue_line()
{
	local mcn_line="${1:-}" mcn_kind mcn_pr mcn_token
	case "${mcn_line}" in
		"MERGE_LEASE pr="*) mcn_kind="lease" ;;
		"FINAL_CI_MERGE_RESUME pr="*) mcn_kind="resume" ;;
		"MERGE_TRAIN_RELEASED pr="*) mcn_kind="released" ;;
		*) return 0 ;;
	esac
	[ "${_MC_QUEUE_NOTES_COUNT}" -lt 500 ] || return 0
	[[ "${mcn_line}" =~ ^[A-Z_]+\ pr=([1-9][0-9]{0,9})(\ |$) ]] || return 0
	mcn_pr="${BASH_REMATCH[1]}"
	mcn_token="${mcn_kind}"
	if [[ "${mcn_line}" =~ \ outcome=([a-z_]{1,40})(\ |$) ]]; then
		mcn_token="${mcn_kind}:${BASH_REMATCH[1]}"
	fi
	_MC_QUEUE_NOTES+="${mcn_pr} ${mcn_token}"$'\n'
	_MC_QUEUE_NOTES_COUNT=$((_MC_QUEUE_NOTES_COUNT + 1))
	return 0
}

if [ -n "${SUPPORT_SCRIPTS_DIR:-}" ] && [ -f "${SUPPORT_SCRIPTS_DIR}/gh_helpers.sh" ]; then
	# shellcheck disable=SC1091
	source "${SUPPORT_SCRIPTS_DIR}/gh_helpers.sh" 2>/dev/null || true
elif [ -f "$(dirname "${BASH_SOURCE[0]}")/gh_helpers.sh" ]; then
	# shellcheck disable=SC1091
	source "$(dirname "${BASH_SOURCE[0]}")/gh_helpers.sh" 2>/dev/null || true
fi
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
# Merge lease and final-CI merge resume (scripts/pr_checks_lib.sh), used by
# the release step only. Best-effort: an older support checkout without the
# library skips both, and the release behaves as before.
MT_PR_CHECKS_LIB_LOADED=false
if [ -n "${SUPPORT_SCRIPTS_DIR:-}" ] && [ -f "${SUPPORT_SCRIPTS_DIR}/pr_checks_lib.sh" ]; then
	# shellcheck disable=SC1091
	source "${SUPPORT_SCRIPTS_DIR}/pr_checks_lib.sh" 2>/dev/null && MT_PR_CHECKS_LIB_LOADED=true
elif [ -f "$(dirname "${BASH_SOURCE[0]}")/pr_checks_lib.sh" ]; then
	# shellcheck disable=SC1091
	source "$(dirname "${BASH_SOURCE[0]}")/pr_checks_lib.sh" 2>/dev/null && MT_PR_CHECKS_LIB_LOADED=true
fi
type _merge_lease_gate >/dev/null 2>&1 || MT_PR_CHECKS_LIB_LOADED=false

MT_SUBCOMMAND="${1:-}"
MT_ENABLED="${MERGE_TRAIN_ENABLED:-true}"
MT_LABEL="${MERGE_TRAIN_LABEL:-ai:merge-queued}"
MT_PREFIX="${MERGE_TRAIN_HEAD_REF_PREFIX:-ai/issue-}"
MT_MAX_OLDER="${MERGE_TRAIN_MAX_OLDER_PRS:-20}"
MT_IGNORE_RAW="${MERGE_TRAIN_IGNORE_PATHS-.ai/.workspace_source_manifest.txt}"
MT_IGNORE_PATHS=""
MT_REPO="${GITHUB_REPOSITORY:-}"
MT_MARKER="<!-- merge-train:queued -->"
MT_RELEASED_MARKER="<!-- merge-train:released -->"
MT_BYPASSED_MARKER="<!-- merge-train:bypassed -->"
MT_RETIRED_MARKER="<!-- merge-train:queue-retired -->"
# Queue-age note (release, _mt_release_stall_alert): the full first line is
# "<!-- merge-train:stalled alert_date=YYYY-MM-DD -->".
MT_STALLED_MARKER_PREFIX="<!-- merge-train:stalled"
MT_AUTOMATION_LOGIN=""
[[ "${MT_MAX_OLDER}" =~ ^[0-9]+$ ]] || MT_MAX_OLDER=20

# Exact paths only. The empty string and the repo-variable sentinel 'none'
# deliberately retain legacy overlap behavior.
if [ "$(printf '%s' "${MT_IGNORE_RAW}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" != "none" ]; then
	while IFS= read -r mt_ignored_path; do
		mt_ignored_path="$(printf '%s' "${mt_ignored_path}" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')"
		[ -n "${mt_ignored_path}" ] || continue
		case "${mt_ignored_path}" in
			*'*'*|*'?'*|*'['*) _mt_warn "merge-train: ignoring glob entry in MERGE_TRAIN_IGNORE_PATHS: ${mt_ignored_path}"; continue ;;
		esac
		MT_IGNORE_PATHS+="${mt_ignored_path}"$'\n'
	done < <(printf '%s\n' "${MT_IGNORE_RAW}" | tr ',' '\n')
fi
MT_IGNORE_PATHS="${MT_IGNORE_PATHS%$'\n'}"

case "$(printf '%s' "${MT_ENABLED}" | tr '[:upper:]' '[:lower:]')" in
	true|1|yes|on) ;;
	*)
		_mt_log "MERGE_TRAIN_DISABLED subcommand=${MT_SUBCOMMAND:-none} MERGE_TRAIN_ENABLED=${MT_ENABLED}"
		exit 0
		;;
esac

if [ -z "${MT_REPO}" ]; then
	_mt_warn "review_merge_train.sh: GITHUB_REPOSITORY unset; fail-open (no-op)."
	exit 0
fi

# Issue #6570 settings. Every one defaults inside the script (§8) so a caller
# that does not export them gets the default-on behaviour.
case "$(printf '%s' "${MERGE_TRAIN_CONFLICT_CHECK_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
	true|1|yes|on) MT_CONFLICT_CHECK="true" ;;
	*) MT_CONFLICT_CHECK="false" ;;
esac
MT_HEAD_MAX_AGE_HOURS="${MERGE_TRAIN_HEAD_MAX_AGE_HOURS:-6}"
if ! [[ "${MT_HEAD_MAX_AGE_HOURS}" =~ ^[0-9]{1,6}$ ]]; then
	_mt_warn "review_merge_train.sh: MERGE_TRAIN_HEAD_MAX_AGE_HOURS='${MT_HEAD_MAX_AGE_HOURS}' is not a whole number of hours; using 6."
	MT_HEAD_MAX_AGE_HOURS=6
fi
MT_HEAD_MAX_AGE_HOURS=$((10#${MT_HEAD_MAX_AGE_HOURS}))
# Unset means the default; an explicitly empty value disables the lane. A repo
# variable cannot pass an empty string through `vars.X || 'default'`, so
# `none` / `off` also disable it.
MT_PRIORITY_LABELS_RAW="${MERGE_TRAIN_PRIORITY_LABELS-ai:workflow-heal,ai:security,ai:priority}"
case "$(printf '%s' "${MT_PRIORITY_LABELS_RAW}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" in
	''|none|off) MT_PRIORITY_LABELS_JSON='[]' ;;
	*)
		if ! MT_PRIORITY_LABELS_JSON="$(printf '%s' "${MT_PRIORITY_LABELS_RAW}" | jq -Rsc 'split(",") | map(gsub("^\\s+|\\s+$"; "")) | map(select(length > 0)) | unique' 2>/dev/null)" \
			|| ! [[ "${MT_PRIORITY_LABELS_JSON}" == \[* ]]; then
			_mt_warn "review_merge_train.sh: could not parse MERGE_TRAIN_PRIORITY_LABELS; priority lane disabled for this run."
			MT_PRIORITY_LABELS_JSON='[]'
		fi
		;;
esac
# Which subcommand is evaluating blockers; appears in the per-blocker log lines.
MT_EVAL_SOURCE=""

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

# Paths changed by a PR, one per line, sorted. Cached per PR number for the
# lifetime of the process (release examines many PRs against the same older
# set).
#
# Output-variable API: `_mt_pr_files_into <varname> <pr>` assigns the list to
# the caller's variable and returns 1 (leaving it untouched) when the API
# call fails so callers can fail open explicitly. Callers MUST use this form
# rather than `files="$(_mt_pr_files N)"`: a command substitution runs the
# function in a subshell, so the cache write is discarded on return and every
# queued PR re-fetched the same older PRs' file lists (CLAUDE.md §15). The
# printing form `_mt_pr_files` is kept for compatibility and still fills the
# cache when it is called directly (not inside `$(...)`).
#
# A renamed file contributes both its new path (`filename`) and its old path
# (`previous_filename`, when a non-empty string), matching the both-sides
# parse in _mt_own_files_into. Otherwise a queued PR editing the old path of
# an older PR's rename would not be seen as overlapping (fail-open).
# An entry that is not an object, or whose filename is missing, empty or not
# a string, contributes no path (it no longer fails the whole lookup or
# yields a literal "null" path).
#
# API budget: one paginated `GET /pulls/{n}/files` per distinct PR per run.
declare -A _MT_FILES_CACHE=()
# API-cost counters for MERGE_TRAIN_RELEASE_SUMMARY only (file_list_fetches=,
# file_list_cache_hits=); _mt_release resets them at the start of each pass.
# A fetch counts once per logical lookup (gh_retry retries are not counted
# separately) and is counted even when the call fails. They never feed back
# into any decision.
_MT_FILE_LIST_FETCHES=0
_MT_FILE_LIST_CACHE_HITS=0
_mt_pr_files_into() {
	local __mt_files_dest="$1" __mt_files_pr="$2" __mt_files_out=""
	if [ -n "${_MT_FILES_CACHE[${__mt_files_pr}]+x}" ]; then
		_MT_FILE_LIST_CACHE_HITS=$((_MT_FILE_LIST_CACHE_HITS + 1))
		printf -v "${__mt_files_dest}" '%s' "${_MT_FILES_CACHE[${__mt_files_pr}]}"
		return 0
	fi
	_MT_FILE_LIST_FETCHES=$((_MT_FILE_LIST_FETCHES + 1))
	if ! __mt_files_out="$(gh_retry gh api --paginate "repos/${MT_REPO}/pulls/${__mt_files_pr}/files?per_page=100" --jq '.[] | select(type == "object") | (.filename | select(type == "string" and length > 0)), (.previous_filename | select(type == "string" and length > 0))' 2>/dev/null)"; then
		return 1
	fi
	__mt_files_out="$(printf '%s\n' "${__mt_files_out}" | sed '/^$/d' | sort -u)"
	_MT_FILES_CACHE[${__mt_files_pr}]="${__mt_files_out}"
	printf -v "${__mt_files_dest}" '%s' "${__mt_files_out}"
}

_mt_pr_files() {
	local __mt_files_printed=""
	_mt_pr_files_into __mt_files_printed "$1" || return 1
	printf '%s' "${__mt_files_printed}"
}

# This PR's paths from the diff review_collect_pr_metadata.sh already fetched
# (zero API calls); falls back to _mt_pr_files_into. Same output-variable
# contract: `_mt_own_files_into <varname> <pr>`; `_mt_own_files` prints.
_mt_own_files_into() {
	local __mt_own_dest="$1" __mt_own_pr="$2" diff_file="${PR_DIFF_FILE:-}"
	if [ -n "${diff_file}" ] && [ -s "${diff_file}" ]; then
		# Git C-quotes headers containing non-ASCII/control bytes. The REST
		# filenames are canonical, so use them rather than compare quoted text.
		if grep -q '^diff --git "' "${diff_file}"; then
			_mt_pr_files_into "${__mt_own_dest}" "${__mt_own_pr}"
			return $?
		fi
		# `diff --git a/<old> b/<new>` — take the b/ side; renames count on
		# both sides so the old path is included too.
		local parsed_files
		parsed_files="$(sed -n 's#^diff --git a/\(.*\) b/\(.*\)$#\1\n\2#p' "${diff_file}" | sed '/^$/d' | sort -u)"
		if [ -n "${parsed_files}" ]; then
			printf -v "${__mt_own_dest}" '%s' "${parsed_files}"
			return 0
		fi
	fi
	_mt_pr_files_into "${__mt_own_dest}" "${__mt_own_pr}"
}

_mt_own_files() {
	local __mt_own_printed=""
	_mt_own_files_into __mt_own_printed "$1" || return 1
	printf '%s' "${__mt_own_printed}"
}

# Intersection of two newline-separated sorted lists.
_mt_drop_ignored() {
	if [ -z "${MT_IGNORE_PATHS}" ]; then
		printf '%s\n' "$1"
	else
		printf '%s\n' "$1" | grep -Fxv -f <(printf '%s\n' "${MT_IGNORE_PATHS}") || true
	fi
}

_mt_ignored_in() {
	[ -n "${MT_IGNORE_PATHS}" ] || return 0
	printf '%s\n' "$1" | grep -Fx -f <(printf '%s\n' "${MT_IGNORE_PATHS}") | sort -u || true
}

_mt_intersect() {
	comm -12 <(_mt_drop_ignored "$1" | sed '/^$/d' | sort -u) <(_mt_drop_ignored "$2" | sed '/^$/d' | sort -u)
}

# Open PRs, oldest first, one compact JSON object per line:
# {number, head, head_repo, head_sha, created_at, base, draft, labels[], title}.
# title (merge-lease Phase 2) is author text: read only through jq, never
# logged; the lease tick matches `[skip ai]` in it as a fixed string.
# head_sha and created_at (issue #6570) feed the conflict check and the head
# age cap; older consumers ignore them. `tojson` matters: `gh api --jq`
# pretty-prints object results across several lines, and the callers read
# this output line by line. $1 = base branch filter (empty = all bases).
_mt_list_open_prs() {
	local base="$1" endpoint
	endpoint="repos/${MT_REPO}/pulls?state=open&sort=created&direction=asc&per_page=100"
	if [ -n "${base}" ]; then
		endpoint="${endpoint}&base=${base}"
	fi
	gh_retry gh api --paginate "${endpoint}" \
		--jq '.[] | {number: .number, head: .head.ref, head_repo: (.head.repo.full_name // ""), head_sha: (.head.sha // ""), created_at: (.created_at // ""), updated_at: (.updated_at // ""), base: .base.ref, draft: .draft, labels: [.labels[].name], title: (.title // "")} | tojson' 2>/dev/null
}

# Older open same-repository ai/issue-* PRs (same base, lower number, not
# draft, not review-blocked / closed-labelled) whose files overlap $4 (this PR's paths).
# `_mt_blockers_for_into <varname> <pr> <base> <own_files> <prs_json>` assigns
# newline-separated "#N:path,path" lines (empty when unblocked) to the caller's
# variable; returns 1 on API failure. It must run in the caller's shell, not a
# `$(...)` subshell, so the file lists it pulls through _mt_pr_files_into stay
# cached for the next queued PR the release loop evaluates. `_mt_blockers_for`
# is the printing form kept for compatibility.
#
# Two phases (issue #6570). Phase A collects the path-overlapping older PRs
# exactly as before (same filters, same MT_MAX_OLDER cap). Phase B drops a
# candidate only on positive evidence: the priority lane, a stale head, or a
# clean `git merge-tree`; anything unverifiable keeps it.
_mt_blockers_for_into() {
	local __mt_blockers_dest="$1" pr="$2" base="$3" own_files="$4" prs_json="$5"
	local examined=0 line num head head_repo draft labels files common __mt_blockers_acc=""
	local -a __mt_cand_num=() __mt_cand_head=() __mt_cand_sha=() __mt_cand_created=() __mt_cand_labels=() __mt_cand_common=()
	while IFS= read -r line; do
		[ -n "${line}" ] || continue
		num="$(printf '%s' "${line}" | jq -r '.number')"
		head="$(printf '%s' "${line}" | jq -r '.head')"
		head_repo="$(printf '%s' "${line}" | jq -r '.head_repo')"
		draft="$(printf '%s' "${line}" | jq -r '.draft')"
		labels="$(printf '%s' "${line}" | jq -r '.labels | join(",")')"
		[[ "${num}" =~ ^[0-9]+$ ]] || continue
		[ "${num}" -lt "${pr}" ] || continue
		[[ "${head}" == "${MT_PREFIX}"* ]] || continue
		if [ -z "${head_repo}" ] || [ "${head_repo,,}" != "${MT_REPO,,}" ]; then
			_mt_log "MERGE_TRAIN_FOREIGN_HEAD_SKIPPED pr=${pr} older=${num}"
			continue
		fi
		[ "${draft}" != "true" ] || continue
		case ",${labels}," in
			*,ai:review-blocked,*|*,ai:closed,*|*,ai:merged,*) continue ;;
		esac
		examined=$((examined + 1))
		if [ "${examined}" -gt "${MT_MAX_OLDER}" ]; then
			_mt_log "MERGE_TRAIN_OLDER_PR_CAP pr=${pr} cap=${MT_MAX_OLDER} action=stop_examining"
			break
		fi
		if ! _mt_pr_files_into files "${num}"; then
			return 1
		fi
		common="$(_mt_intersect "${own_files}" "${files}")"
		if [ -n "${common}" ]; then
			__mt_cand_num+=("${num}")
			__mt_cand_head+=("${head}")
			__mt_cand_sha+=("$(printf '%s' "${line}" | jq -r '.head_sha // ""')")
			__mt_cand_created+=("$(printf '%s' "${line}" | jq -r '.created_at // ""')")
			__mt_cand_labels+=("${labels}")
			__mt_cand_common+=("$(printf '%s\n' "${common}" | paste -sd, -)")
		fi
	done < <(printf '%s\n' "${prs_json}" | jq -c 'select(.base == $b)' --arg b "${base}")

	if [ "${#__mt_cand_num[@]}" -eq 0 ]; then
		printf -v "${__mt_blockers_dest}" '%s' ""
		return 0
	fi

	# Phase B. This PR's own head (for priority and the conflict probe) comes
	# from its own row in the listing both callers already hold.
	local own_line own_head="" own_sha="" idx age_needed="false" meta_args=() now_epoch created_epoch
	local own_priority="off" own_priority_rc=1 cand_priority_rc cand_priority stale_state conflict_state action shown
	local skipped_stale=0 skipped_priority=0 skipped_clean=0 source_name="${MT_EVAL_SOURCE:-unknown}"
	own_line="$(printf '%s\n' "${prs_json}" | jq -c --argjson n "${pr}" 'select(.number == $n)' 2>/dev/null | head -n 1 || true)"
	if [ -n "${own_line}" ]; then
		own_head="$(printf '%s' "${own_line}" | jq -r '.head // ""')"
		own_sha="$(printf '%s' "${own_line}" | jq -r '.head_sha // ""')"
	fi
	now_epoch="$(date -u +%s)"
	if [ "${MT_HEAD_MAX_AGE_HOURS}" -gt 0 ]; then
		for idx in "${!__mt_cand_num[@]}"; do
			_mt_has_label "${__mt_cand_labels[$idx]}" && continue
			created_epoch="$(_mt_iso_epoch "${__mt_cand_created[$idx]}")" || continue
			if [ $((now_epoch - created_epoch)) -gt $((MT_HEAD_MAX_AGE_HOURS * 3600)) ]; then
				meta_args+=("${__mt_cand_num[$idx]}+timeline")
				age_needed="true"
			fi
		done
	fi
	if [ "${MT_PRIORITY_LABELS_JSON}" != "[]" ]; then
		meta_args+=("${pr}")
		for idx in "${!__mt_cand_num[@]}"; do
			meta_args+=("${__mt_cand_num[$idx]}")
		done
	fi
	if [ "${#meta_args[@]}" -gt 0 ]; then
		_mt_pr_meta_prefetch "${meta_args[@]}"
	fi
	if [ "${MT_PRIORITY_LABELS_JSON}" != "[]" ]; then
		own_priority_rc=0
		_mt_pr_is_priority "${pr}" "${own_head}" || own_priority_rc=$?
		case "${own_priority_rc}" in
			0) own_priority="yes" ;;
			1) own_priority="no" ;;
			*) own_priority="unknown" ;;
		esac
	fi

	for idx in "${!__mt_cand_num[@]}"; do
		num="${__mt_cand_num[$idx]}"
		cand_priority="n/a"
		stale_state="unchecked"
		[ "${MT_HEAD_MAX_AGE_HOURS}" -gt 0 ] || stale_state="off"
		conflict_state="unchecked"
		action="block"
		shown="${__mt_cand_common[$idx]}"
		# 1. Priority lane: only a verified priority PR passes a verified
		# non-priority blocker; an unknown blocker is kept.
		if [ "${own_priority}" = "yes" ]; then
			cand_priority_rc=0
			_mt_pr_is_priority "${num}" "${__mt_cand_head[$idx]}" || cand_priority_rc=$?
			case "${cand_priority_rc}" in
				0) cand_priority="yes" ;;
				1) cand_priority="no" ;;
				*) cand_priority="unknown" ;;
			esac
			if [ "${cand_priority}" = "no" ]; then
				action="skip"
				skipped_priority=$((skipped_priority + 1))
			fi
		fi
		# 2. Bounded head.
		if [ "${action}" = "block" ] && [ "${MT_HEAD_MAX_AGE_HOURS}" -gt 0 ]; then
			stale_state="no"
			if [ "${age_needed}" = "true" ] && _mt_blocker_is_stale "${num}" "${__mt_cand_head[$idx]}" "${__mt_cand_labels[$idx]}" "${now_epoch}"; then
				stale_state="yes"
				action="skip"
				skipped_stale=$((skipped_stale + 1))
			fi
		fi
		# 3. Real conflict.
		if [ "${action}" = "block" ] && [ "${MT_CONFLICT_CHECK}" = "true" ]; then
			_mt_conflict_probe "${own_sha}" "${__mt_cand_sha[$idx]}"
			conflict_state="${_MT_PROBE_RESULT}"
			case "${conflict_state}" in
				none|ignored)
					action="skip"
					skipped_clean=$((skipped_clean + 1))
					;;
				conflict)
					if [ -n "${_MT_PROBE_PATHS}" ]; then
						shown="$(printf '%s\n' "${_MT_PROBE_PATHS}" | sed '/^$/d' | paste -sd, -)"
					fi
					;;
			esac
		fi
		_mt_log "MERGE_TRAIN_GATE pr=${pr} source=${source_name} older=${num} overlap=paths conflict=${conflict_state} priority=${own_priority}:${cand_priority} stale=${stale_state} action=${action}"
		if [ "${action}" = "block" ]; then
			__mt_blockers_acc+="#${num}:${shown}"$'\n'
		fi
	done
	_mt_log "MERGE_TRAIN_GATE pr=${pr} source=${source_name} skipped_stale_head=${skipped_stale} skipped_priority=${skipped_priority} skipped_clean=${skipped_clean}"
	# Match what the former `$(...)` capture produced: no trailing newline.
	printf -v "${__mt_blockers_dest}" '%s' "${__mt_blockers_acc%$'\n'}"
	return 0
}

# Epoch seconds for a GitHub UTC timestamp (YYYY-MM-DDTHH:MM:SSZ, optional
# fractional seconds). Returns 1 for anything else, so callers keep blockers.
_mt_iso_epoch()
{
	local ts="$1"
	[[ "${ts}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z$ ]] || return 1
	date -u -d "${ts}" +%s 2>/dev/null
}

# Batched PR metadata for the priority lane and the head-age cap (issue #6570).
#
# Input:     PR numbers; "N+timeline" also requests N's queue-label history.
# Output:    _MT_META_CACHE[N] = compact JSON
#            {head_ref, created_at, closing:[{number, labels[]}],
#             timeline: null | {complete, events:[{type, created_at}]},
#             cross_repo: bool | null, pr_labels: [name] | null}
#            (cross_repo and pr_labels, issue #11757: GitHub's
#            isCrossRepository and the PR's own first 50 labels, from the
#            same query; an entry cached without them reads as null).
#            (events are the MT_LABEL label/unlabel events only). A number the
#            call could not verify gets _MT_META_FAILED[N]=1 and no cache entry.
# API calls: one aliased GraphQL query for every number not already cached
#            (or cached without the history it now needs); 0 when all are
#            cached. Audit (§14): the REST pulls listing carries neither label
#            history nor the linked issues' labels, and the existing
#            issues/N/events read in _mt_bypass_authorized is one REST call
#            per PR. A single aliased query is the only shape that covers N
#            blockers in one call.
# Fail-open: a failed or malformed call caches nothing and marks the numbers
#            failed (no retry this run); callers then keep every blocker and
#            grant no priority.
declare -A _MT_META_CACHE=()
declare -A _MT_META_FAILED=()
_mt_pr_meta_prefetch()
{
	local arg meta_num want_timeline query="" response="" owner name parsed
	local -a fetch_nums=()
	local -A fetch_timeline=()
	owner="${MT_REPO%%/*}"
	name="${MT_REPO#*/}"
	if ! [[ "${owner}" =~ ^[A-Za-z0-9_.-]+$ && "${name}" =~ ^[A-Za-z0-9_.-]+$ ]]; then
		_mt_warn "merge-train: metadata lookup skipped; repository '${MT_REPO}' is not owner/name."
		return 0
	fi
	for arg in "$@"; do
		meta_num="${arg%+timeline}"
		want_timeline="false"
		[ "${arg}" != "${meta_num}" ] && want_timeline="true"
		[[ "${meta_num}" =~ ^[1-9][0-9]*$ ]] || continue
		[ -z "${_MT_META_FAILED[${meta_num}]+x}" ] || continue
		if [ -n "${_MT_META_CACHE[${meta_num}]+x}" ]; then
			if [ "${want_timeline}" != "true" ] || printf '%s' "${_MT_META_CACHE[${meta_num}]}" | jq -e '.timeline != null' >/dev/null 2>&1; then
				continue
			fi
		fi
		if [ -z "${fetch_timeline[${meta_num}]+x}" ]; then
			fetch_nums+=("${meta_num}")
			fetch_timeline[${meta_num}]="${want_timeline}"
		elif [ "${want_timeline}" = "true" ]; then
			fetch_timeline[${meta_num}]="true"
		fi
	done
	[ "${#fetch_nums[@]}" -gt 0 ] || return 0
	query='query($owner:String!,$name:String!){repository(owner:$owner,name:$name){'
	for meta_num in "${fetch_nums[@]}"; do
		query+="p${meta_num}:pullRequest(number:${meta_num}){number headRefName createdAt isCrossRepository labels(first:50){nodes{name}} closingIssuesReferences(first:10){nodes{number labels(first:50){nodes{name}}}}"
		if [ "${fetch_timeline[${meta_num}]}" = "true" ]; then
			query+=' timelineItems(itemTypes:[LABELED_EVENT,UNLABELED_EVENT],last:100){pageInfo{hasPreviousPage} nodes{__typename ... on LabeledEvent{createdAt label{name}} ... on UnlabeledEvent{createdAt label{name}}}}'
		fi
		query+='}'
	done
	query+='}}'
	if ! response="$(gh_retry gh api graphql -f query="${query}" -f owner="${owner}" -f name="${name}" 2>/dev/null)" \
		|| ! printf '%s' "${response}" | jq -e '.data.repository | type == "object"' >/dev/null 2>&1; then
		_mt_warn "merge-train: metadata lookup failed for PR(s) ${fetch_nums[*]}; keeping their blockers and granting no priority."
		for meta_num in "${fetch_nums[@]}"; do
			_MT_META_FAILED[${meta_num}]=1
		done
		return 0
	fi
	# `$queue_label`, not `$label`: jq 1.6 reads `label` as a keyword.
	for meta_num in "${fetch_nums[@]}"; do
		if parsed="$(printf '%s' "${response}" | jq -ce --arg k "p${meta_num}" --argjson n "${meta_num}" --arg queue_label "${MT_LABEL}" '
			.data.repository[$k] as $p
			| if ($p | type) != "object" or $p.number != $n then error("unverified") else
				{head_ref: ($p.headRefName // ""),
				 created_at: ($p.createdAt // ""),
				 closing: [($p.closingIssuesReferences.nodes // [])[] | select(type == "object") | {number: .number, labels: [(.labels.nodes // [])[] | .name? // empty]}],
				 cross_repo: (if ($p.isCrossRepository | type) == "boolean" then $p.isCrossRepository else null end),
				 pr_labels: (if ($p.labels.nodes | type) == "array" then [$p.labels.nodes[] | .name? // empty | strings] else null end),
				 timeline: (if ($p.timelineItems | type) == "object" then
					{complete: ($p.timelineItems.pageInfo.hasPreviousPage == false),
					 events: [($p.timelineItems.nodes // [])[] | select(type == "object" and (.label.name? // "") == $queue_label) | {type: .__typename, created_at: (.createdAt // "")}]}
					else null end)}
			end' 2>/dev/null)"; then
			_MT_META_CACHE[${meta_num}]="${parsed}"
		else
			_mt_warn "merge-train: metadata for PR #${meta_num} missing or unverified; keeping it as a blocker."
			_MT_META_FAILED[${meta_num}]=1
		fi
	done
	return 0
}

# Priority lane membership (issue #6570). `_mt_pr_is_priority <pr> <head_ref>`
# returns 0 = priority, 1 = not priority, 2 = unknown. Priority needs every
# one of: head ref `${MT_PREFIX}<M>`, GitHub's headRefName equal to it, M among
# GitHub's closingIssuesReferences, and issue M carrying a label from
# MERGE_TRAIN_PRIORITY_LABELS. PR body text never grants priority.
# Issue #11757 (the pr_labels rule of PR_PRIORITY_LANE_JQ_DEF in
# scripts/pr_checks_lib.sh): a label from MERGE_TRAIN_PRIORITY_LABELS on the
# PR itself (cached pr_labels) also gives 0, for any head, when the head is
# not a fork head (cross_repo false) and GitHub's headRefName equals the
# listed head. With such a label a fork head gives 1 (any head, as the jq
# lane gives false), and an unknown fork state or headRefName gives 2 (any
# head, as the jq lane gives null: a `${MT_PREFIX}<M>` head does not fall
# through to the linked-issue rules below). No cache entry, or one without
# pr_labels, keeps the earlier result. The linked-issue rules give 1 for a
# cached cross_repo true (a fork head), as the jq lane gives false.
_mt_pr_is_priority()
{
	local pr="$1" head_ref="$2" issue_ref meta own_label_state="none"
	if [ -n "${head_ref}" ] && [ -n "${_MT_META_CACHE[${pr}]+x}" ]; then
		# `$pl_label`, not `$label`: jq 1.6 reads `label` as a keyword.
		own_label_state="$(printf '%s' "${_MT_META_CACHE[${pr}]}" | jq -r --arg h "${head_ref}" \
			--argjson wanted "${MT_PRIORITY_LABELS_JSON:-[]}" '
			if type != "object" or (.pr_labels | type) != "array"
				or (any(.pr_labels[]; . as $pl_label | type == "string" and any($wanted[]; . == $pl_label)) | not) then "none"
			elif .cross_repo == true then "fork"
			elif .cross_repo != false then "unknown"
			elif (.head_ref | type) != "string" or .head_ref != $h then "unknown"
			else "yes" end' 2>/dev/null)" || own_label_state="none"
		case "${own_label_state}" in
			yes) return 0 ;;
			# A fork head with its own wanted label is never priority, as in
			# pr_priority_lane_verified (cross_repo true gives false there).
			fork) return 1 ;;
			# Unknown fork state or headRefName stays unknown for every head,
			# as pr_priority_lane_verified gives null; never a blocker bypass.
			unknown) return 2 ;;
		esac
	fi
	issue_ref="${head_ref#"${MT_PREFIX}"}"
	if [ -z "${head_ref}" ] || [ "${issue_ref}" = "${head_ref}" ] || ! [[ "${issue_ref}" =~ ^[1-9][0-9]*$ ]]; then
		return 1
	fi
	[ -n "${_MT_META_CACHE[${pr}]+x}" ] || return 2
	meta="${_MT_META_CACHE[${pr}]}"
	# A known fork head is never priority, as in pr_priority_lane_verified
	# (cross_repo true gives false there before its linked-issue rule). A
	# missing or null cross_repo keeps the earlier linked-issue result.
	if printf '%s' "${meta}" | jq -e '.cross_repo == true' >/dev/null 2>&1; then
		return 1
	fi
	if ! printf '%s' "${meta}" | jq -e --arg h "${head_ref}" '.head_ref == $h' >/dev/null 2>&1; then
		return 2
	fi
	if printf '%s' "${meta}" | jq -e --argjson m "${issue_ref}" --argjson wanted "${MT_PRIORITY_LABELS_JSON}" \
		'any(.closing[]; .number == $m and any(.labels[]; . as $l | any($wanted[]; . == $l)))' >/dev/null 2>&1; then
		return 0
	fi
	return 1
}

# Head-age cap (issue #6570). `_mt_blocker_is_stale <num> <head> <labels_csv>
# <now_epoch>` returns 0 only when the blocker is not itself queued, its
# metadata matches the listed head, and its review started more than
# MERGE_TRAIN_HEAD_MAX_AGE_HOURS ago. Review start is the newest queue-label
# removal; a PR never queued (no queue-label event in a complete history)
# starts at its creation. A newest event that is a label add, an incomplete
# history without a removal, a malformed timestamp or a same-second tie keeps
# the blocker (the tie rule of _mt_bypass_authorized).
_mt_blocker_is_stale()
{
	local num="$1" head="$2" labels="$3" now_epoch="$4" meta start start_epoch
	[ "${MT_HEAD_MAX_AGE_HOURS}" -gt 0 ] || return 1
	_mt_has_label "${labels}" && return 1
	[ -n "${_MT_META_CACHE[${num}]+x}" ] || return 1
	meta="${_MT_META_CACHE[${num}]}"
	if ! start="$(printf '%s' "${meta}" | jq -er --arg h "${head}" '
		def ts_ok: type == "string" and test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\\.[0-9]+)?Z$");
		if .head_ref != $h or .timeline == null then error("keep")
		elif (.timeline.events | length) == 0 then
			(if .timeline.complete == true and (.created_at | ts_ok) then .created_at else error("keep") end)
		elif any(.timeline.events[]; (.created_at | ts_ok) | not) then error("keep")
		else
			(.timeline.events | max_by(.created_at) | .created_at) as $newest
			| [.timeline.events[] | select(.created_at == $newest)] as $top
			| if ($top | length) != 1 or $top[0].type != "UnlabeledEvent" then error("keep") else $newest end
		end' 2>/dev/null)"; then
		return 1
	fi
	start_epoch="$(_mt_iso_epoch "${start}")" || return 1
	[ $((now_epoch - start_epoch)) -gt $((MT_HEAD_MAX_AGE_HOURS * 3600)) ]
}

# Conflict probe (issue #6570). `_mt_conflict_probe <own_sha> <blocker_sha>`
# sets _MT_PROBE_RESULT to none (the heads merge cleanly), conflict (git
# reports a content conflict; _MT_PROBE_PATHS lists the paths), ignored (every
# conflicted path is in MERGE_TRAIN_IGNORE_PATHS; does not block) or unknown
# (any other outcome). Runs in the caller's shell so its caches persist.
# Missing heads are fetched by SHA with --no-write-fetch-head (FETCH_HEAD for
# later steps is untouched) and --depth=200 only in an already-shallow clone,
# so a full clone is never made shallow. merge-tree writes only objects; it
# runs no hooks and no PR-supplied merge driver. No API calls.
#
# Outside a git checkout (the `release` callers in orchestrate_poll.yml and
# cancel_on_pr_close.yml run before or without one), the probe uses a private
# bare repository under RUNNER_TEMP (or TMPDIR) whose origin is
# ${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}.git, fetches the two heads by SHA
# with --depth=200, and removes the repository when the script exits. GH_TOKEN
# (or GITHUB_TOKEN) authenticates the fetch through GIT_CONFIG_* environment
# entries, never argv or a config file. Without that fallback every probe in
# those callers returned `unknown` and kept the blocker. Logs
# MERGE_TRAIN_PROBE_REPO outcome=created|unavailable once per run.
declare -A _MT_FETCHED_SHA=()
_MT_GIT_PROBE_OK=""
_MT_PROBE_RESULT="unknown"
_MT_PROBE_PATHS=""
_MT_PROBE_GIT_DIR=""

# Plan D9 (merge-lease Phase 4, Refs #9781): the five probe functions below are
# thin wrappers over the shared `_pr_*` probe in scripts/pr_checks_lib.sh when
# the staged library has it, including the overrides helper
# `_pr_probe_repo_log` (`declare -F`, like every other train use of the
# library). The bodies after each delegation are the fallback for an older
# staged library only. Through the overrides the wrappers keep the
# merge-train-probe.* directory, MT_REPO as the origin and the
# MERGE_TRAIN_PROBE_REPO lines on stdout (_mt_log); `ignored` stays mapped
# here through MERGE_TRAIN_IGNORE_PATHS. With the shared probe the EXIT
# cleanup is chained onto the caller's trap instead of replacing it.
_mt_probe_via_lib()
{
	declare -F _pr_merge_tree_probe >/dev/null 2>&1 && declare -F _pr_mt_git >/dev/null 2>&1 \
		&& declare -F _pr_mt_git_fetch >/dev/null 2>&1 && declare -F _pr_probe_repo_init >/dev/null 2>&1 \
		&& declare -F _pr_probe_repo_cleanup >/dev/null 2>&1 && declare -F _pr_probe_repo_log >/dev/null 2>&1
}

# git in the probe repository when one was created, else in the cwd checkout.
_mt_git()
{
	if _mt_probe_via_lib; then
		_pr_mt_git "$@"
		return
	fi
	if [ -n "${_MT_PROBE_GIT_DIR}" ]; then
		git --git-dir="${_MT_PROBE_GIT_DIR}" "$@"
	else
		git "$@"
	fi
}

# `_mt_git_fetch <seconds> <fetch args...>`: git fetch under `timeout`, in the
# probe repository when one exists. For an https origin the token rides as an
# HTTP extraheader through GIT_CONFIG_* variables exported in a subshell, so it
# never reaches argv (ps) or a config file.
_mt_git_fetch()
{
	if _mt_probe_via_lib; then
		_pr_mt_git_fetch "$@"
		return
	fi
	local fetch_timeout="$1"
	shift
	(
		local token="${GH_TOKEN:-${GITHUB_TOKEN:-}}" server="${GITHUB_SERVER_URL:-https://github.com}" basic
		local -a git_dir_args=()
		if [ -n "${_MT_PROBE_GIT_DIR}" ]; then
			git_dir_args=(--git-dir="${_MT_PROBE_GIT_DIR}")
			if [ -n "${token}" ] && [[ "${server}" =~ ^https:// ]]; then
				basic="$(printf 'x-access-token:%s' "${token}" | base64 | tr -d '\n')"
				export GIT_CONFIG_COUNT=1
				export GIT_CONFIG_KEY_0="http.${server%/}/.extraheader"
				export GIT_CONFIG_VALUE_0="AUTHORIZATION: basic ${basic}"
			fi
		fi
		GIT_TERMINAL_PROMPT=0 timeout "${fetch_timeout}" git ${git_dir_args[@]+"${git_dir_args[@]}"} fetch "$@"
	)
}

_mt_probe_repo_cleanup()
{
	if _mt_probe_via_lib; then
		_pr_probe_repo_cleanup
		return 0
	fi
	if [ -n "${_MT_PROBE_GIT_DIR}" ] && [[ "${_MT_PROBE_GIT_DIR}" == */merge-train-probe.* ]]; then
		rm -rf -- "${_MT_PROBE_GIT_DIR}"
	fi
}

# Create the private probe repository; returns 1 (probe stays unknown) when
# the repository slug is unusable or git cannot create it.
_mt_probe_repo_init()
{
	local server="${GITHUB_SERVER_URL:-https://github.com}" probe_dir
	if _mt_probe_via_lib; then
		# Call-scoped overrides (see _mt_probe_via_lib). An empty MT_REPO stays
		# invalid_repository instead of falling back to GITHUB_REPOSITORY.
		local _PR_PROBE_DIR_PREFIX="merge-train-probe" _PR_PROBE_REPO_SLUG="${MT_REPO:-none}"
		local _PR_PROBE_LOG_PREFIX="MERGE_TRAIN_PROBE_REPO" _PR_PROBE_LOG_FN="_mt_log"
		_pr_probe_repo_init
		return
	fi
	if ! [[ "${MT_REPO}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
		_mt_log "MERGE_TRAIN_PROBE_REPO outcome=unavailable reason=invalid_repository"
		return 1
	fi
	if ! probe_dir="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/merge-train-probe.XXXXXX" 2>/dev/null)" \
		|| ! env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE -u GIT_OBJECT_DIRECTORY -u GIT_COMMON_DIR git init -q --bare "${probe_dir}" >/dev/null 2>&1 \
		|| ! env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE -u GIT_OBJECT_DIRECTORY -u GIT_COMMON_DIR git --git-dir="${probe_dir}" remote add origin "${server%/}/${MT_REPO}.git" >/dev/null 2>&1; then
		[ -n "${probe_dir:-}" ] && rm -rf -- "${probe_dir}"
		_mt_log "MERGE_TRAIN_PROBE_REPO outcome=unavailable reason=init_failed"
		return 1
	fi
	_MT_PROBE_GIT_DIR="${probe_dir}"
	trap _mt_probe_repo_cleanup EXIT
	_mt_log "MERGE_TRAIN_PROBE_REPO outcome=created origin=${server%/}/${MT_REPO}.git"
	return 0
}
_mt_conflict_probe()
{
	local own_sha="$1" other_sha="$2" probe_sha probe_out="" probe_rc=0
	local -a probe_missing=() probe_depth=()
	_MT_PROBE_RESULT="unknown"
	_MT_PROBE_PATHS=""
	if ! [[ "${own_sha}" =~ ^[0-9a-f]{40}$ && "${other_sha}" =~ ^[0-9a-f]{40}$ ]]; then
		return 0
	fi
	if _mt_probe_via_lib; then
		# Same overrides as _mt_probe_repo_init: the shared probe creates the
		# private repository itself when there is no checkout.
		local _PR_PROBE_DIR_PREFIX="merge-train-probe" _PR_PROBE_REPO_SLUG="${MT_REPO:-none}"
		local _PR_PROBE_LOG_PREFIX="MERGE_TRAIN_PROBE_REPO" _PR_PROBE_LOG_FN="_mt_log"
		_pr_merge_tree_probe "${own_sha}" "${other_sha}"
		case "${_PR_PROBE_RESULT:-unknown}" in
			none) _MT_PROBE_RESULT="none" ;;
			conflict)
				_MT_PROBE_RESULT="conflict"
				_MT_PROBE_PATHS="${_PR_PROBE_PATHS:-}"
				# As below: conflicts only in MERGE_TRAIN_IGNORE_PATHS do not block.
				if [ -n "${_MT_PROBE_PATHS}" ] && [ -z "$(_mt_drop_ignored "${_MT_PROBE_PATHS}" | sed '/^$/d')" ]; then
					_MT_PROBE_RESULT="ignored"
				fi
				;;
			*) _MT_PROBE_RESULT="unknown" ;;
		esac
		return 0
	fi
	if [ -z "${_MT_GIT_PROBE_OK}" ]; then
		if git merge-tree --write-tree --name-only --no-messages HEAD HEAD >/dev/null 2>&1; then
			_MT_GIT_PROBE_OK="yes"
		elif ! git rev-parse --git-dir >/dev/null 2>&1 && _mt_probe_repo_init; then
			# No checkout here: probe in the private repository instead.
			_MT_GIT_PROBE_OK="yes"
		else
			_MT_GIT_PROBE_OK="no"
		fi
	fi
	[ "${_MT_GIT_PROBE_OK}" = "yes" ] || return 0
	for probe_sha in "${own_sha}" "${other_sha}"; do
		if ! _mt_git cat-file -e "${probe_sha}^{commit}" 2>/dev/null; then
			[ "${_MT_FETCHED_SHA[${probe_sha}]:-}" = "failed" ] && return 0
			probe_missing+=("${probe_sha}")
		fi
	done
	if [ "${#probe_missing[@]}" -gt 0 ]; then
		# The private probe repository starts empty: fetch shallow there too.
		if [ -n "${_MT_PROBE_GIT_DIR}" ] || [ "$(git rev-parse --is-shallow-repository 2>/dev/null || true)" = "true" ]; then
			probe_depth=(--depth=200)
		fi
		if ! _mt_git_fetch 120 --no-tags --quiet --no-write-fetch-head \
			${probe_depth[@]+"${probe_depth[@]}"} origin "${probe_missing[@]}" >/dev/null 2>&1; then
			for probe_sha in "${probe_missing[@]}"; do
				_MT_FETCHED_SHA[${probe_sha}]="failed"
			done
			return 0
		fi
		for probe_sha in "${probe_missing[@]}"; do
			if _mt_git cat-file -e "${probe_sha}^{commit}" 2>/dev/null; then
				_MT_FETCHED_SHA[${probe_sha}]="ok"
			else
				_MT_FETCHED_SHA[${probe_sha}]="failed"
				return 0
			fi
		done
	fi
	probe_out="$(_mt_git merge-tree --write-tree --name-only --no-messages "${own_sha}" "${other_sha}" 2>/dev/null)" || probe_rc=$?
	case "${probe_rc}" in
		0) _MT_PROBE_RESULT="none" ;;
		1)
			_MT_PROBE_RESULT="conflict"
			_MT_PROBE_PATHS="$(printf '%s\n' "${probe_out}" | sed '1d' | sed '/^$/d' | sort -u)"
			# Conflicts only in MERGE_TRAIN_IGNORE_PATHS (the generated
			# workspace manifest by default) do not block: the path-overlap
			# rule already ignores those files, and the later merge
			# regenerates them.
			if [ -n "${_MT_PROBE_PATHS}" ] && [ -z "$(_mt_drop_ignored "${_MT_PROBE_PATHS}" | sed '/^$/d')" ]; then
				_MT_PROBE_RESULT="ignored"
			fi
			;;
		*) _MT_PROBE_RESULT="unknown" ;;
	esac
	return 0
}

_mt_blockers_for() {
	local __mt_blockers_printed=""
	# The per-blocker log lines (issue #6570) go to stderr so stdout keeps
	# carrying only the blocker list, as before.
	_mt_blockers_for_into __mt_blockers_printed "$@" >&2 || return 1
	printf '%s' "${__mt_blockers_printed}"
}

_mt_ensure_label() {
	if type ensure_label_exists >/dev/null 2>&1; then
		ensure_label_exists "${MT_LABEL}" "${MT_REPO}" || true
	elif [ -n "${SUPPORT_SCRIPTS_DIR:-}" ] && [ -f "${SUPPORT_SCRIPTS_DIR}/label_helpers.sh" ]; then
		# shellcheck disable=SC1091
		source "${SUPPORT_SCRIPTS_DIR}/label_helpers.sh" 2>/dev/null || true
		type ensure_label_exists >/dev/null 2>&1 && { ensure_label_exists "${MT_LABEL}" "${MT_REPO}" || true; }
	else
		gh_retry gh label create "${MT_LABEL}" --repo "${MT_REPO}" --color "c5def5" \
			--description "Review queued behind an older open PR that edits the same files (merge train)" >/dev/null 2>&1 || true
	fi
}

# The open-PR list contains current labels but neither comment authors nor
# label-event history; the comments list supplies authors but not label events.
# Resolve the authenticated account once, in the caller's shell (not $(...)).
_mt_resolve_automation_login()
{
	local login=""
	[ -z "${MT_AUTOMATION_LOGIN}" ] || return 0
	login="$(gh_retry gh api user --jq '.login // ""' 2>/dev/null)" || return 1
	login="$(printf '%s' "${login}" | tr '[:upper:]' '[:lower:]')"
	[[ "${login}" =~ ^[a-z0-9][a-z0-9-]*(\[bot\])?$ ]] || return 1
	MT_AUTOMATION_LOGIN="${login}"
}

# Latest trusted marker as "id created_at"; empty means not found. The old
# id-only helper remains for callers that do not need the creation time.
_mt_find_marker_comment()
{
	local pr="$1" marker="$2"
	[ -n "${MT_AUTOMATION_LOGIN}" ] || return 1
	gh_retry gh api --paginate "repos/${MT_REPO}/issues/${pr}/comments?per_page=100" \
		--jq ".[] | select((.user.login // \"\" | ascii_downcase) == \"${MT_AUTOMATION_LOGIN}\" and ((.body // \"\") | startswith(\"${marker}\"))) | \"\\(.id) \\(.created_at)\"" 2>/dev/null | LC_ALL=C sort -k2,2r -k1,1nr | sed -n '1p'
}

_mt_find_marker_comment_id()
{
	local comment=""
	comment="$(_mt_find_marker_comment "$@")" || return 1
	printf '%s' "${comment%% *}"
}

# The latest label event must be a later, human-authorized removal. A failed
# verification returns a stable reason token; no comment body can satisfy it.
_mt_bypass_authorized()
{
	local pr="$1" marker_created_at="$2" events="" last_event="" action="" event_label="" timestamp="" actor="" role=""
	if ! [[ "${marker_created_at}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]; then
		echo removal_not_after_marker
		return 1
	fi
	# No existing listing includes label events; read them once, across all pages.
	if ! events="$(gh_retry gh api --paginate "repos/${MT_REPO}/issues/${pr}/events?per_page=100" \
		--jq '.[] | select(.event=="labeled" or .event=="unlabeled") | [.event, (.label.name // ""), .created_at, (.actor.login // "")] | @tsv' 2>/dev/null)"; then
		echo events_unavailable
		return 1
	fi
	# Pagination order is not an authority for which label cycle is current.
	# A same-second tie cannot establish which actor removed the label last.
	if ! last_event="$(printf '%s\n' "${events}" | awk -F '\t' -v l="${MT_LABEL}" '$2==l {if ($3 > newest) {newest=$3; last=$0; tied=0} else if ($3 == newest) tied=1} END {if (tied) exit 1; print last}')"; then
		echo events_unavailable
		return 1
	fi
	IFS=$'\t' read -r action event_label timestamp actor <<< "${last_event}"
	if [ "${action}" != "unlabeled" ] || [ "${event_label}" != "${MT_LABEL}" ]; then
		echo no_label_removal
		return 1
	fi
	if ! [[ "${timestamp}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ && "${timestamp}" > "${marker_created_at}" ]]; then
		echo removal_not_after_marker
		return 1
	fi
	actor="$(printf '%s' "${actor}" | tr '[:upper:]' '[:lower:]')"
	if ! [[ "${actor}" =~ ^[a-z0-9][a-z0-9-]*(\[bot\])?$ ]] || [[ "${actor}" == *'[bot]' || "${actor}" == "ghost" ]]; then
		echo actor_unknown
		return 1
	fi
	if ! role="$(gh_retry gh api "repos/${MT_REPO}/collaborators/${actor}/permission" --jq '.role_name // ""' 2>/dev/null)"; then
		echo permission_unavailable
		return 1
	fi
	case "${role}" in
		admin|maintain|write|triage) return 0 ;;
		*) echo actor_unauthorized; return 1 ;;
	esac
}

_mt_replace_comment()
{
	local comment_id="$1" body="$2"
	[[ "${comment_id}" =~ ^[0-9]+$ ]] || return 1
	gh_retry gh api -X PATCH "repos/${MT_REPO}/issues/comments/${comment_id}" \
		-f body="${body}" >/dev/null 2>&1
}

# Upsert one marker comment per PR so repeated gate runs never spam.
# $1 = pr, $2 = marker, $3 = body, $4 = optional already-looked-up comment id.
# Skips the write when an identical body already carries the marker.
# Returns the status of the write it made: 0 when no write was needed or the
# PATCH/POST succeeded, the failed gh status otherwise, and 1 when the marker
# lookup failed. Callers handle a non-zero status (warn and continue).
_mt_upsert_comment() {
	local pr="$1" marker="$2" body="$3" existing_id="" existing_body write_rc=0
	if [ "$#" -ge 4 ]; then
		existing_id="$4"
	elif ! existing_id="$(_mt_find_marker_comment_id "${pr}" "${marker}")"; then
		return 1
	fi
	if [[ "${existing_id}" =~ ^[0-9]+$ ]]; then
		existing_body="$(gh_retry gh api "repos/${MT_REPO}/issues/comments/${existing_id}" --jq '.body' 2>/dev/null || true)"
		if [ "${existing_body}" = "${body}" ]; then
			return 0
		fi
		gh_retry gh api -X PATCH "repos/${MT_REPO}/issues/comments/${existing_id}" -f body="${body}" >/dev/null 2>&1 || write_rc=$?
		return "${write_rc}"
	fi
	gh_retry gh api -X POST "repos/${MT_REPO}/issues/${pr}/comments" -f body="${body}" >/dev/null 2>&1 || write_rc=$?
	return "${write_rc}"
}

_mt_has_label() {
	local labels_csv="$1"
	case ",${labels_csv}," in
		*,"${MT_LABEL}",*) return 0 ;;
	esac
	return 1
}

# ---------------------------------------------------------------------------
# gate
# ---------------------------------------------------------------------------
_mt_gate() {
	local pr="${PR_NUMBER:-}" base="${BASE_BRANCH:-}" head="${TARGET_BRANCH:-}"
	MT_EVAL_SOURCE="gate"
	if ! [[ "${pr}" =~ ^[0-9]+$ ]] || [ -z "${base}" ] || [ -z "${head}" ]; then
		_mt_warn "merge-train gate: invalid inputs PR_NUMBER='${pr}' BASE_BRANCH='${base}' TARGET_BRANCH='${head}'; fail-open (not queued)."
		return 0
	fi
	if [[ "${head}" != "${MT_PREFIX}"* ]]; then
		_mt_log "MERGE_TRAIN_GATE pr=${pr} head=${head} result=not_ai_issue_branch action=continue"
		return 0
	fi
	local own_files="" prs_json blockers="" ignored_csv="none"
	if [ "${IS_SMOKE_TEST:-}" != "true" ]; then
		if ! _mt_own_files_into own_files "${pr}"; then
			_mt_warn "merge-train gate: could not list changed files for PR #${pr}; fail-open (not queued)."
			return 0
		fi
		if [ -z "${own_files}" ]; then
			_mt_log "MERGE_TRAIN_GATE pr=${pr} result=no_changed_files action=continue"
			return 0
		fi
		ignored_csv="$( _mt_ignored_in "${own_files}" | paste -sd, - )"
		ignored_csv="${ignored_csv:-none}"
	fi
	if ! prs_json="$(_mt_list_open_prs "${base}")"; then
		_mt_warn "merge-train gate: could not list open PRs on ${base}; fail-open (not queued)."
		return 0
	fi
	if [ "${IS_SMOKE_TEST:-}" != "true" ]; then
		if ! _mt_blockers_for_into blockers "${pr}" "${base}" "${own_files}" "${prs_json}"; then
			_mt_warn "merge-train gate: could not list files of an older PR; fail-open (not queued)."
			return 0
		fi
	fi
	local own_labels queued_comment_id queued_comment_created queued_comment bypass_reason queue_label_persisted queue_state_verified
	own_labels="$(printf '%s\n' "${prs_json}" | jq -r --argjson n "${pr}" 'select(.number == $n) | .labels | join(",")' 2>/dev/null | head -n 1 || true)"
	if [ -z "${blockers}" ]; then
		_mt_log "MERGE_TRAIN_GATE pr=${pr} base=${base} result=unblocked action=continue ignored=${ignored_csv}"
		if _mt_has_label "${own_labels}"; then
			if ! _mt_resolve_automation_login || ! queued_comment_id="$(_mt_find_marker_comment_id "${pr}" "${MT_MARKER}")"; then
				_mt_warn "merge-train gate: could not inspect queue marker for unblocked PR #${pr}; retaining ${MT_LABEL} for the release backstop."
				return 0
			fi
			if [[ "${queued_comment_id}" =~ ^[0-9]+$ ]] && \
			   ! _mt_replace_comment "${queued_comment_id}" "${MT_RETIRED_MARKER}
**Merge train queue retired.** The train found no older overlapping PRs; the current review run is continuing."; then
				_mt_warn "merge-train gate: could not retire the queue marker for unblocked PR #${pr}; retaining ${MT_LABEL} to avoid arming a false bypass."
				return 0
			fi
			if gh_retry gh api -X DELETE "repos/${MT_REPO}/issues/${pr}/labels/$(printf '%s' "${MT_LABEL}" | jq -sRr @uri)" >/dev/null 2>&1; then
				_mt_log "MERGE_TRAIN_RELEASED pr=${pr} source=gate"
			else
				_mt_warn "merge-train gate: could not remove ${MT_LABEL} from unblocked PR #${pr}; the release backstop will retry."
			fi
		fi
		return 0
	fi
	queue_state_verified="true"
	if ! _mt_resolve_automation_login || ! queued_comment="$(_mt_find_marker_comment "${pr}" "${MT_MARKER}")"; then
		_mt_warn "merge-train gate: could not inspect prior queue state for PR #${pr}; keeping it queued."
		queue_state_verified="false"
		queued_comment=""
	fi
	queued_comment_id="${queued_comment%% *}"
	queued_comment_created="${queued_comment#* }"
	if ! _mt_has_label "${own_labels}" && [[ "${queued_comment_id}" =~ ^[0-9]+$ ]]; then
		if bypass_reason="$(_mt_bypass_authorized "${pr}" "${queued_comment_created}")"; then
			if gh_retry gh api -X PATCH "repos/${MT_REPO}/issues/comments/${queued_comment_id}" \
				-f body="${MT_BYPASSED_MARKER}
**Merge train bypassed once.** The queue label was removed while older overlapping PRs remain open, so this review run is proceeding. A later run will evaluate the train normally." >/dev/null 2>&1; then
				_mt_log "MERGE_TRAIN_GATE pr=${pr} base=${base} result=bypassed blockers=$(printf '%s\n' "${blockers}" | sed 's/:.*//' | paste -sd, -) action=continue ignored=${ignored_csv}"
				return 0
			fi
			_mt_warn "merge-train gate: could not persist the one-shot bypass marker for PR #${pr}; keeping it queued."
			bypass_reason="marker_update_failed"
		fi
		_mt_log "MERGE_TRAIN_GATE pr=${pr} base=${base} result=bypass_rejected reason=${bypass_reason} action=queue"
	fi
	local blocker_numbers blocker_lines
	blocker_numbers="$(printf '%s\n' "${blockers}" | sed 's/:.*//' | paste -sd' ' -)"
	blocker_lines="$(printf '%s\n' "${blockers}" | sed 's/^\(#[0-9]*\):\(.*\)$/- \1 — `\2`/' | sed 's/,/`, `/g')"
	_mt_log "MERGE_TRAIN_GATE pr=${pr} base=${base} result=queued blockers=${blocker_numbers// /,} action=soft_exit ignored=${ignored_csv}"
	_mt_ensure_label
	queue_label_persisted="true"
	if ! _mt_has_label "${own_labels}"; then
		queue_label_persisted="false"
		if GH_RETRY_IDEMPOTENT=true gh_retry gh api -X POST "repos/${MT_REPO}/issues/${pr}/labels" -f "labels[]=${MT_LABEL}" >/dev/null 2>&1; then
			queue_label_persisted="true"
		else
			_mt_warn "merge-train gate: could not add ${MT_LABEL} to PR #${pr}; the run still soft-exits and no bypass marker will be armed."
		fi
	fi
	if [ "${queue_label_persisted}" = "true" ] && [ "${queue_state_verified}" = "true" ]; then
		_mt_upsert_comment "${pr}" "${MT_MARKER}" "${MT_MARKER}
**Review queued (merge train).** This PR edits files that older open PRs on \`${base}\` also change and would conflict with them (or the conflict could not be checked), so its review/autofix run waits until they merge or close. Lowest PR number goes first; the queue is released automatically when a blocker closes (and re-checked on every orchestrator poll tick).

Blocked by:
${blocker_lines}

Set the repository variable \`MERGE_TRAIN_ENABLED=false\` to disable the train, or remove the \`${MT_LABEL}\` label and re-run the review to bypass it once." "${queued_comment_id}" \
			|| _mt_warn "merge-train gate: could not upsert the queued comment for PR #${pr}; continuing."
	fi
	if [ -n "${GITHUB_ENV:-}" ]; then
		{
			echo "AUTOFIX_MERGE_QUEUED=true"
			echo "AUTOFIX_MERGE_QUEUED_BLOCKERS=${blocker_numbers}"
			echo "AUTOFIX_STALE_BASE_SKIP=true"
		} >> "${GITHUB_ENV}"
	fi
	return 0
}

# ---------------------------------------------------------------------------
# release
# ---------------------------------------------------------------------------
# The open-PR list cannot report active workflow runs. One cycle-local Actions
# lookup covers every queued PR and avoids a per-PR API call inside the loop.
# Each active review run prints its head branch. A review run dispatched from
# the default branch (issues #4618, #4701) has the default branch as its
# head, so a workflow_dispatch run prints "pr:<N>" from the name the wrappers
# give it ("Internal: AI Review & Autofix [pr:<N>]" / "AI Review [pr:<N>]")
# and never its head branch. Git refs cannot contain ":", so the two kinds of
# key never collide, and _mt_release checks both.
#
# Listing (security, issue #5443): every run in each active status is read,
# page by page. The previous single page of the newest 100 runs of every
# workflow covered well under the 250-minute review budget in coding-workflows
# (153 internal-review.yml dispatches in 5 hours, 2026-09-29), and a failed
# lookup released anyway, so the train could dispatch a second review beside
# a pending one. A run's `path` can also end in an "@<ref>" suffix
# (".github/workflows/ai-review.yml@refs/heads/main" for a workflow defined
# outside the repository's own workflow directory); the suffix is stripped
# before the workflow-file match.
#
# Provenance (issue #6629, re-issue of #5152): a workflow_dispatch run's
# title comes from the dispatched ref's workflow file, so anyone who can push
# a branch copy of a wrapper can dispatch a same-named run from that branch.
# A workflow_dispatch review run is therefore keyed "pr:<N>" only when it is
# trusted: head_branch is the default branch (read once by
# _mt_resolve_default_branch, no fallback) or null, and the title is paired
# with its own wrapper path (".github/workflows/internal-review.yml" with
# "Internal: AI Review & Autofix [pr:<N>]", ".github/workflows/ai-review.yml"
# with "AI Review [pr:<N>]", after stripping "@<ref>" and a leading
# "<this repo>/" prefix). A dispatch run on any other non-empty branch, or a
# PR-named one whose title and path do not pair, is dropped: it is not a
# trusted review run, and counting it as unattributed would let a spoof hold
# every release (Q3). An untitled dispatch on the default branch (or null)
# is still unattributed (review_autofix.yml self-dispatches).
#
# Stale unattributed runs: GitHub sometimes accepts a dispatch and never
# starts it. The run then stays in a not-started status with no jobs and a
# title that was never rendered (coding-workflows run 41814678900, queued
# from 2026-11-04: every release pass ended reason=unattributed_run for six
# days and 16 PRs stayed queued). Such a run is not an in-flight review, so
# an untitled default-branch dispatch whose own status is queued, requested,
# pending or waiting and whose created_at is more than
# MERGE_TRAIN_STALE_UNATTRIBUTED_RUN_HOURS old (default 6, the longest a
# GitHub-hosted job can run; 0 turns the rule off; anything that is not a
# whole number of at most 4 digits warns and uses 6) is dropped instead of
# making the listing incomplete, and logged once on stderr:
#   MERGE_TRAIN_RUNS_LISTING outcome=ignored reason=stale_unattributed_run runs=<n> ids=<id,...> max_age_hours=<h>
# An in_progress run, a younger run, or one with a missing or malformed
# created_at is still unattributed. If a dropped run does start later, the
# release may have dispatched a second review of the same PR; the review
# workflows' per-PR concurrency groups keep the two from running together.
#
# Input:     none (MT_REPO).
# Output:    one key per line on stdout, sorted and unique: the head branch
#            of each active review run that is not a workflow_dispatch run,
#            and "pr:<N>" for a trusted workflow_dispatch run named for PR <N>.
#            Every run an active-status query returned counts as active,
#            whatever its own status field says.
# Returns:   0 = the listing is complete: a PR with no key has no active run.
#            1 = the listing is incomplete. Stdout carries nothing; the caller
#            must not release on it, and the next invocation retries.
# API calls: one `GET repos/<repo>` for the default branch, before any
#            listing call (_mt_resolve_default_branch), then
#            one `GET actions/runs?status=<s>&per_page=100&page=1` for each
#            non-terminal status, requested, pending, queued, waiting,
#            in_progress (PR #5451 review round 3: `requested` is a new run's
#            state before it is queued; `waiting` is only reached through a
#            deployment environment, which the review workflows do not use,
#            and is read so a wrapper that adds one is still covered), then
#            all five once more. The repo's other
#            active-run guards count the same five statuses
#            (scripts/apply_analysis_on_main.sh, scripts/auto_release_stable.sh).
#            Order (PR #5451 review round 4, and the review of head fd3ad67):
#            the queries run one after another, so a run that leaves a status
#            after that status was read and enters one that was read before
#            it is in neither result. Each pass reads the statuses in
#            lifecycle order, so a run whose status only moves forward during
#            a pass is returned by that pass however often it moves: it never
#            falls behind the status being read. The backward moves,
#            `in_progress` to `waiting` (a later job reaching a deployment
#            environment) and `waiting` to `queued` (an approved job), only
#            happen through a deployment environment, which the review
#            workflows do not use. A run is missed only when it moves
#            backward during both passes, within the seconds the listing
#            takes.
#            A status is complete when one response holds
#            every run its query matched (workflow_runs reaches total_count).
#            Otherwise the next query adds `&created=<=<oldest created_at
#            read>` and asks again, at most 10 queries ("pages") per status.
#            A created_at with fractional seconds is rounded up to the next
#            whole second, so the inclusive bound still covers that run.
#            Normally 10 calls, one per status query. REST only (CLAUDE.md §15).
# Keyset:    the listing is filtered by status and sorted by created_at,
#            newest first (checked live on 2026-09-30), so offset pages
#            (`page=2`, …) skip a run whenever runs above it leave the status
#            and others enter below it between two reads, even when
#            total_count stays the same. Each follow-up query instead starts
#            at the oldest created_at already read (inclusive, so runs
#            created in the same second are read again and deduplicated by
#            id): every run that stays in the status while the listing is
#            read is returned by some query, wherever other runs come and go.
#            A run created after the first query was issued is outside the
#            listing, as it is for any single snapshot.
# Incomplete: a page that failed after gh_retry, a malformed page (including
#            a total_count that is not a whole number, a workflow_runs that
#            is missing, null, or not an array, which the projection passes
#            through for the type check to reject (PR #5451 review round 5),
#            a workflow_runs entry that is not an object, which the projection
#            also passes through (PR #5451, review of head 73e97f5),
#            a run with no numeric id, no non-empty path, no non-empty
#            status, or no non-empty event (the event decides whether a run is
#            keyed by its PR-named title or its head_branch, AD-17), which the
#            listing can neither deduplicate nor classify,
#            and a missing or malformed created_at on a page that needs a
#            next query), a short page
#            before its total_count (the listing shifted while it was read),
#            more runs than 10 queries read or a query that adds no new run
#            (more than 100 runs created in one second), a review run that
#            yields no key (a non-dispatch run with no non-empty head_branch,
#            or a workflow_dispatch run with no PR-named title, whatever its
#            head_branch, so it could belong to any queued PR; PR #5451,
#            review of head fd3ad67 and review round 2), or a failed key
#            filter. Each is logged once on stderr
#            (CLAUDE.md §8):
#            An unresolvable default branch is incomplete too
#            (reason=default_branch_unavailable status=none), reported before
#            any actions/runs call.
#            MERGE_TRAIN_RUNS_LISTING outcome=incomplete reason=<default_branch_unavailable|page_failed|malformed_page|listing_shifted|truncated|unattributed_run|filter_failed> status=<s> page=<p> read=<n> total=<n>
#            A shifted page is first re-read up to
#            MERGE_TRAIN_RUNS_LISTING_SHIFT_RETRIES times per listing (default 2,
#            0-5; MERGE_TRAIN_RUNS_LISTING_SHIFT_RETRY_SLEEP seconds apart,
#            default 2), each logged as
#            MERGE_TRAIN_RUNS_LISTING outcome=retry reason=listing_shifted ... attempt=<n>/<max>
#            A first-page re-read whose union of runs read so far covers the
#            latest total_count is complete, logged as
#            MERGE_TRAIN_RUNS_LISTING outcome=accepted reason=union_covers_total status=<s> page=1 read=<n> total=<n>
# The repository's default branch for review-run provenance (issue #6629).
# One `GET repos/<repo>` per process; no fallback, so a failed read is never
# mistaken for "main". Output-variable API: `_mt_resolve_default_branch
# <varname>` assigns the branch and returns 0, or returns 1. Runs in the
# caller's shell (not $(...)) so MT_DEFAULT_BRANCH memoizes the result.
MT_DEFAULT_BRANCH=""
_mt_resolve_default_branch()
{
	local __mt_db_dest="$1" __mt_db_value=""
	if [ -z "${MT_DEFAULT_BRANCH}" ]; then
		__mt_db_value="$(gh_retry gh api -X GET "repos/${MT_REPO}" --jq '.default_branch' 2>/dev/null)" || return 1
		if ! [[ "${__mt_db_value}" =~ ^[A-Za-z0-9._/-]+$ ]] || [ "${__mt_db_value}" = "null" ]; then
			return 1
		fi
		MT_DEFAULT_BRANCH="${__mt_db_value}"
	fi
	printf -v "${__mt_db_dest}" '%s' "${MT_DEFAULT_BRANCH}"
}

# MT_INFLIGHT_RUNS_ALL_JSON (issue #9983): the raw runs every status page of
# the last call read (a JSON array of {id, status, event, head_branch,
# head_sha, display_title, path, created_at}), set only when the call returns
# 0 (every page read and every review run classified; an unattributed run or
# a failed filter leaves it ""). Read by _mt_lease_runs_seed from the
# caller's shell. Stdout, return codes and log lines are unchanged.
MT_INFLIGHT_RUNS_ALL_JSON=""
_mt_inflight_review_branches()
{
	local __mt_runs_max_pages=10 __mt_runs_status="" __mt_runs_page=0 __mt_runs_reason=""
	local __mt_runs_default_branch=""
	MT_INFLIGHT_RUNS_ALL_JSON=""
	if ! _mt_resolve_default_branch __mt_runs_default_branch; then
		_mt_warn "merge-train release: could not resolve the default branch; review dispatch runs cannot be verified." >&2
		echo "MERGE_TRAIN_RUNS_LISTING outcome=incomplete reason=default_branch_unavailable status=none page=0 read=0 total=0" >&2
		return 1
	fi
	local __mt_runs_page_json="" __mt_runs_page_len=0 __mt_runs_total=0 __mt_runs_read=0 __mt_runs_read_before=0
	local __mt_runs_query="" __mt_runs_created_bound=""
	local __mt_runs_status_runs='[]' __mt_runs_all='[]' __mt_runs_keys="" __mt_runs_keyed='[]'
	local __mt_runs_classified='{}' __mt_runs_stale_ids="" __mt_runs_stale_count=0 __mt_runs_now_epoch=0
	# Issue #9473: a queued review run older than ZOMBIE_RUN_MAX_QUEUED_HOURS
	# is wedged (zero jobs, cannot be cancelled); it is dropped instead of
	# holding a PR or making the listing incomplete.
	local __mt_runs_zq_cutoff=0 __mt_runs_zq_def="" __mt_runs_zombie_ids='[]' __mt_runs_zombie_runs='[]'
	__mt_runs_zq_cutoff="$(zombie_queued_cutoff_epoch 2>/dev/null || echo 0)"
	[[ "${__mt_runs_zq_cutoff}" =~ ^[0-9]+$ ]] || __mt_runs_zq_cutoff=0
	__mt_runs_zq_def="$(zombie_queued_jq_def 2>/dev/null || printf '%s' 'def is_wedged_queued($cutoff): false;')"
	local __mt_runs_stale_hours="${MERGE_TRAIN_STALE_UNATTRIBUTED_RUN_HOURS:-6}"
	if ! [[ "${__mt_runs_stale_hours}" =~ ^[0-9]{1,4}$ ]]; then
		_mt_warn "merge-train release: MERGE_TRAIN_STALE_UNATTRIBUTED_RUN_HOURS is not a whole number of hours; using 6." >&2
		__mt_runs_stale_hours=6
	fi
	__mt_runs_stale_hours=$((10#${__mt_runs_stale_hours}))
	__mt_runs_now_epoch="$(date -u +%s 2>/dev/null)" || __mt_runs_now_epoch=0
	[[ "${__mt_runs_now_epoch}" =~ ^[0-9]+$ ]] || __mt_runs_now_epoch=0
	local __mt_runs_shift_retries=0 __mt_runs_shift_retry_max="${MERGE_TRAIN_RUNS_LISTING_SHIFT_RETRIES:-2}" __mt_runs_shift_sleep="${MERGE_TRAIN_RUNS_LISTING_SHIFT_RETRY_SLEEP:-2}"
	[[ "${__mt_runs_shift_retry_max}" =~ ^[0-5]$ ]] || __mt_runs_shift_retry_max=2
	[[ "${__mt_runs_shift_sleep}" =~ ^[0-9]{1,2}$ ]] || __mt_runs_shift_sleep=2
	for __mt_runs_status in requested pending queued waiting in_progress requested pending queued waiting in_progress; do
		__mt_runs_page=1
		__mt_runs_total=0
		__mt_runs_read=0
		__mt_runs_created_bound=""
		__mt_runs_status_runs='[]'
		while :; do
			__mt_runs_query="repos/${MT_REPO}/actions/runs?status=${__mt_runs_status}&per_page=100&page=1"
			if [ -n "${__mt_runs_created_bound}" ]; then
				__mt_runs_query="${__mt_runs_query}&created=%3C%3D${__mt_runs_created_bound}"
			fi
			if ! __mt_runs_page_json="$(gh_retry gh api -X GET "${__mt_runs_query}" \
				--jq '{total_count: .total_count, workflow_runs: (.workflow_runs | if type == "array" then [.[] | if type == "object" then {id: .id, status: .status, event: .event, head_branch: .head_branch, head_sha: .head_sha, display_title: .display_title, path: .path, created_at: .created_at} else . end] else . end)}' \
				2>/dev/null)"; then
				__mt_runs_reason="page_failed"
				break 2
			fi
			if ! printf '%s' "${__mt_runs_page_json}" \
				| jq -e '(.total_count | type == "number" and . >= 0 and . == floor) and (.workflow_runs | type == "array") and all(.workflow_runs[]; type == "object" and (.id | type == "number") and (.path | type == "string" and length > 0) and (.status | type == "string" and length > 0) and (.event | type == "string" and length > 0))' >/dev/null 2>&1; then
				__mt_runs_reason="malformed_page"
				break 2
			fi
			__mt_runs_read_before="${__mt_runs_read}"
			# Accumulate through stdin, never --argjson: 1,000 runs can exceed
			# the kernel's single-argument limit (MAX_ARG_STRLEN, 128 KiB).
			if ! __mt_runs_total="$(printf '%s' "${__mt_runs_page_json}" | jq -r '.total_count | floor' 2>/dev/null)" \
				|| ! __mt_runs_page_len="$(printf '%s' "${__mt_runs_page_json}" | jq -r '.workflow_runs | length' 2>/dev/null)" \
				|| ! __mt_runs_status_runs="$(printf '%s\n%s\n' "${__mt_runs_status_runs}" "${__mt_runs_page_json}" \
					| jq -cs '(.[0] + .[1].workflow_runs) | unique_by(.id)' 2>/dev/null)" \
				|| ! __mt_runs_read="$(printf '%s' "${__mt_runs_status_runs}" | jq -r 'length' 2>/dev/null)" \
				|| ! [[ "${__mt_runs_total}" =~ ^[0-9]+$ && "${__mt_runs_page_len}" =~ ^[0-9]+$ && "${__mt_runs_read}" =~ ^[0-9]+$ ]]; then
				__mt_runs_reason="malformed_page"
				break 2
			fi
			# One response is a consistent snapshot of its own query, so the
			# status is complete once a response holds everything it matched.
			# total_count belongs to this query alone (each follow-up query has
			# its own created bound), so it is never compared with the runs
			# accumulated across queries.
			if [ "${__mt_runs_page_len}" -ge "${__mt_runs_total}" ]; then
				break
			fi
			if [ "${__mt_runs_page_len}" -lt 100 ]; then
				# Re-reads of the same first-page query accumulate in the union;
				# once it holds at least as many runs as the latest total_count
				# the listing is accepted as a best-effort cover. This is a
				# count, not proof: a run that left the status since stays in
				# the union and can mask a live run no read returned, so the
				# release may re-dispatch a review that is already in flight
				# (bounded by the second status pass and the pr-autofix
				# concurrency group; accepted trade-off, Q59). GitHub's count and its listing
				# disagree for several seconds while runs churn, so three reads
				# 2 s apart all came back short (run 38043169762, Q59). Later
				# pages carry their own created bound, so this is page 1 only.
				if [ "${__mt_runs_page}" -eq 1 ] && [ "${__mt_runs_read}" -ge "${__mt_runs_total}" ]; then
					echo "MERGE_TRAIN_RUNS_LISTING outcome=accepted reason=union_covers_total status=${__mt_runs_status} page=${__mt_runs_page} read=${__mt_runs_read} total=${__mt_runs_total}" >&2
					break
				fi
				# Runs changed status between GitHub's count and its listing. One
				# run starting mid-read used to abort the whole release tick
				# (run 38003551535); re-read the same query a bounded number of
				# times (shared by every status of this listing) first. Runs
				# already read stay in the union, so a re-read only adds runs.
				if [ "${__mt_runs_shift_retries}" -lt "${__mt_runs_shift_retry_max}" ]; then
					__mt_runs_shift_retries=$((__mt_runs_shift_retries + 1))
					echo "MERGE_TRAIN_RUNS_LISTING outcome=retry reason=listing_shifted status=${__mt_runs_status} page=${__mt_runs_page} read=${__mt_runs_read} total=${__mt_runs_total} attempt=${__mt_runs_shift_retries}/${__mt_runs_shift_retry_max}" >&2
					sleep "${__mt_runs_shift_sleep}"
					continue
				fi
				__mt_runs_reason="listing_shifted"
				break 2
			fi
			if [ "${__mt_runs_read}" -le "${__mt_runs_read_before}" ]; then
				# The bound is inclusive, so more than 100 runs created in one
				# second return the same page forever.
				__mt_runs_reason="truncated"
				break 2
			fi
			if [ "${__mt_runs_page}" -ge "${__mt_runs_max_pages}" ]; then
				__mt_runs_reason="truncated"
				break 2
			fi
			# GitHub reports whole seconds today; a fractional created_at is
			# rounded up so the inclusive bound never drops the oldest second.
			if ! __mt_runs_created_bound="$(printf '%s' "${__mt_runs_page_json}" | jq -r '[.workflow_runs[].created_at | if type == "string" and test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\\.[0-9]+)?Z$") then ((sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601) + (if test("\\.[0-9]*[1-9][0-9]*Z$") then 1 else 0 end)) else error("malformed created_at") end] | min | todateiso8601' 2>/dev/null)" \
				|| ! [[ "${__mt_runs_created_bound}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]; then
				__mt_runs_reason="malformed_page"
				break 2
			fi
			__mt_runs_page=$((__mt_runs_page + 1))
		done
		if ! __mt_runs_all="$(printf '%s\n%s\n' "${__mt_runs_all}" "${__mt_runs_status_runs}" | jq -cs '.[0] + .[1]' 2>/dev/null)"; then
			__mt_runs_reason="filter_failed"
			break
		fi
	done
	if [ -z "${__mt_runs_reason}" ]; then
		# One array of keys per review run. A review run with no key at all (no
		# non-empty head_branch and no PR-named dispatch title) could belong to
		# any queued PR, so the listing is incomplete (PR #5451, review of head fd3ad67).
		# A workflow_dispatch run is keyed only by its PR-named title: its
		# head_branch is the ref the workflow ran from (the default branch since
		# issue #4701), never the PR it reviews, so a dispatch without a
		# PR-named title (review_autofix.yml has no run-name and re-dispatches
		# itself) is unattributed (PR #5451 review round 2, AD-16).
		# Issue #6629: only a trusted dispatch run (see the header) gets its
		# "pr:<N>" key; a dispatch on another non-empty branch, or a PR-named
		# one whose title and path do not pair, is dropped (no key, not counted).
		# The filter classifies each review run once: {k: [keys]} for a run that
		# is counted (an empty list is an unattributed run) or {s: id} for a
		# stale unattributed run that is dropped (see the header). A clock that
		# could not be read ($now 0) turns the stale rule off.
		if ! __mt_runs_classified="$(printf '%s' "${__mt_runs_all}" | jq -c --arg db "${__mt_runs_default_branch}" --arg repo "${MT_REPO}" \
			--argjson now "${__mt_runs_now_epoch}" --argjson stale_secs "$((__mt_runs_stale_hours * 3600))" \
			--argjson zq_cutoff "${__mt_runs_zq_cutoff}" "${__mt_runs_zq_def}"'
			def mt_review_path:
				((.path // "") | if type == "string" then . else "" end | sub("@.*$"; "")) as $p
				| if $repo != "" and ($p | ascii_downcase | startswith(($repo | ascii_downcase) + "/"))
					then $p[(($repo | length) + 1):]
					else $p
					end;
			def mt_stale_unattributed:
				$stale_secs > 0 and $now > 0
				and ((.status // "") as $s | $s == "queued" or $s == "requested" or $s == "pending" or $s == "waiting")
				and (.created_at
					| if type == "string" and test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\\.[0-9]+)?Z$")
						then ((sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601) <= ($now - $stale_secs))
						else false
						end);
			[.[]?
			| select((.path // "") | sub("@.*$"; "") | test("(^|/)(review_autofix|internal-review|ai-review)\\.ya?ml$"))
			| (if (.event // "") == "workflow_dispatch" then
				((.display_title // "") | if type == "string" then . else "" end) as $t
				| [$t | capture("^(Internal: AI Review & Autofix|AI Review) \\[pr:(?<pr>[1-9][0-9]*)\\]$")? | .pr] as $prs
				| if ((.head_branch | type) == "string" and .head_branch != "" and .head_branch != $db) then empty
					elif ($prs | length) == 0 then (if mt_stale_unattributed then {s: .id} else {k: []} end)
					elif (mt_review_path == ".github/workflows/internal-review.yml" and $t == ("Internal: AI Review & Autofix [pr:" + $prs[0] + "]"))
						or (mt_review_path == ".github/workflows/ai-review.yml" and $t == ("AI Review [pr:" + $prs[0] + "]")) then {k: ["pr:" + $prs[0]]}
					else empty
					end
				else {k: [.head_branch | select(type == "string" and length > 0)]}
				end) as $mt_c
			| if ($mt_c | has("k")) and is_wedged_queued($zq_cutoff) then {z: .id} else $mt_c end] as $m
			| {keyed: [$m[] | select(has("k")) | .k], stale: ([$m[] | select(has("s")) | .s] | unique),
				zombie: ([$m[] | select(has("z")) | .z] | unique)}' 2>/dev/null)" \
			|| ! __mt_runs_keyed="$(printf '%s' "${__mt_runs_classified}" | jq -c '.keyed' 2>/dev/null)" \
			|| ! __mt_runs_stale_ids="$(printf '%s' "${__mt_runs_classified}" | jq -r '.stale | map(tostring) | join(",")' 2>/dev/null)" \
			|| ! __mt_runs_stale_count="$(printf '%s' "${__mt_runs_classified}" | jq -r '.stale | length' 2>/dev/null)"; then
			__mt_runs_reason="filter_failed"
		elif ! __mt_runs_zombie_ids="$(printf '%s' "${__mt_runs_classified}" | jq -c '.zombie // []' 2>/dev/null)"; then
			__mt_runs_reason="filter_failed"
		elif ! printf '%s' "${__mt_runs_keyed}" | jq -e 'all(.[]; length > 0)' >/dev/null 2>&1; then
			__mt_runs_reason="unattributed_run"
		elif ! __mt_runs_keys="$(printf '%s' "${__mt_runs_keyed}" | jq -r '.[][]' 2>/dev/null)"; then
			__mt_runs_reason="filter_failed"
		fi
	fi
	if [ "${__mt_runs_zombie_ids}" != "[]" ] && [ -n "${__mt_runs_zombie_ids}" ] && [ "${__mt_runs_reason}" != "filter_failed" ]; then
		__mt_runs_zombie_runs="$(printf '%s' "${__mt_runs_all}" | jq -c --argjson ids "${__mt_runs_zombie_ids}" '[.[]? | select(type == "object" and (.id as $i | $ids | index($i)))] | unique_by(.id)' 2>/dev/null || echo '[]')"
		zombie_queued_log_ignored merge_train_release "${__mt_runs_zq_cutoff}" <<< "${__mt_runs_zombie_runs}"
	fi
	if [ -n "${__mt_runs_stale_ids}" ] && [ "${__mt_runs_reason}" != "filter_failed" ]; then
		echo "MERGE_TRAIN_RUNS_LISTING outcome=ignored reason=stale_unattributed_run runs=${__mt_runs_stale_count} ids=${__mt_runs_stale_ids} max_age_hours=${__mt_runs_stale_hours}" >&2
	fi
	if [ -n "${__mt_runs_reason}" ]; then
		echo "MERGE_TRAIN_RUNS_LISTING outcome=incomplete reason=${__mt_runs_reason} status=${__mt_runs_status} page=${__mt_runs_page} read=${__mt_runs_read} total=${__mt_runs_total}" >&2
		return 1
	fi
	# A complete listing: keep the raw runs for the merge-lease activity tests
	# (issue #9983). An incomplete one (any reason above) proves nothing.
	MT_INFLIGHT_RUNS_ALL_JSON="${__mt_runs_all}"
	printf '%s\n' "${__mt_runs_keys}" | sed '/^$/d' | sort -u
}

# Dispatch ref (security, issue #4701): the dispatch always runs the default
# branch's workflow file and passes only a validated PR number. Dispatching
# `--ref <PR head branch>` ran that branch's unmerged copy of the review
# workflow with `secrets: inherit` and write permissions (the finding issue
# #4618 fixed in review_autofix_sweep.yml). review_autofix.yml checks out the
# PR head from the PR's metadata either way. The review wrappers name the
# dispatched run for its PR, which _mt_inflight_review_branches keys as
# "pr:<N>". MERGE_TRAIN_DISPATCHED keeps its ref= field, now "default".
_mt_dispatch_review() {
	local pr="$1" head="$2" wf
	local allow_edits="${MERGE_TRAIN_ALLOW_WORKFLOW_EDITS:-true}"
	if ! [[ "${pr}" =~ ^[1-9][0-9]*$ ]]; then
		_mt_warn "merge-train release: invalid PR number '${pr}' for head ${head}; not dispatching."
		return 1
	fi
	# SHELL-001: an unquoted expansion of the list also glob-expanded items
	# such as `*.yml` against the working directory. `read -a` splits on the
	# default IFS (spaces, tabs, newlines; -d '' keeps every line) and never
	# does pathname expansion, so global `set -f` is not needed. `|| true`:
	# read -d '' returns 1 at end of input under set -e.
	local -a mt_dispatch_workflow_list=()
	IFS=$' \t\n' read -r -d '' -a mt_dispatch_workflow_list \
		<<< "${MERGE_TRAIN_DISPATCH_WORKFLOWS:-ai-review.yml internal-review.yml review_autofix.yml}" || true
	for wf in "${mt_dispatch_workflow_list[@]}"; do
		if gh_retry gh workflow run "${wf}" --repo "${MT_REPO}" \
			-f pr_number="${pr}" -f allow_workflow_edits="${allow_edits}" >/dev/null 2>&1; then
			_mt_log "MERGE_TRAIN_DISPATCHED pr=${pr} workflow=${wf} ref=default head=${head}"
			return 0
		fi
	done
	return 1
}

# Judge dispatch for a lease grant that rested on the review-blocked judge's
# merge decision (issue #9987, MERGE_LEASE_ELIGIBLE_GATE=judge_decision): the
# judge had decided to merge and deferred only for the lease, so the granted
# PR goes straight back to the judge's merge path (force_rb_judge=true: no
# reviewer/editor round) instead of a review run that would end
# ai:review-blocked again. Default-branch workflow, validated PR number only
# (as _dispatch_rb_judge_for_pr in scripts/orchestrate_poll_process.sh).
# Order: the review wrappers that accept force_rb_judge (ai-review.yml,
# internal-review.yml) first, with force_rb_judge=true and
# allow_workflow_edits=false. Their dispatched runs are titled
# `<workflow> [pr:<n>]`, so the #9983 holder check (_mt_lease_pr_runs_active)
# sees the granted holder's judge run as live work and does not revoke it as
# revoked_no_head_gate while the judge is still queued or running.
# review_rb_judge_dispatch.yml has no `[pr:<n>]` run name and runs on the
# default-branch head, so that check cannot see its run; it is the second
# tier (e.g. a consumer whose review wrapper predates force_rb_judge). Only
# when none of those can be dispatched, the plain _mt_dispatch_review (a
# degraded last resort: a review round, as before this change, rather than
# leaving the granted lease with no run at all).
# API: one workflow dispatch per grant when the first wrapper exists (the
# source repo has no ai-review.yml, so one failed dispatch first). At most
# 2 + 1 + the review list.
_mt_dispatch_rb_judge() {
	local mt_rbj_pr="$1" mt_rbj_head="$2" mt_rbj_wf
	if ! [[ "${mt_rbj_pr}" =~ ^[1-9][0-9]*$ ]]; then
		_mt_warn "merge-train release: invalid PR number '${mt_rbj_pr}' for head ${mt_rbj_head}; not dispatching."
		return 1
	fi
	# allow_workflow_edits=false explicitly: internal-review.yml defaults the
	# input to true, and a judge-only run must not get workflow-edit capability
	# (review_rb_judge_dispatch.yml keeps it off by default).
	for mt_rbj_wf in ai-review.yml internal-review.yml; do
		if gh_retry gh workflow run "${mt_rbj_wf}" --repo "${MT_REPO}" \
			-f pr_number="${mt_rbj_pr}" -f force_rb_judge=true -f allow_workflow_edits=false >/dev/null 2>&1; then
			_mt_log "MERGE_TRAIN_DISPATCHED pr=${mt_rbj_pr} workflow=${mt_rbj_wf} ref=default head=${mt_rbj_head}"
			return 0
		fi
	done
	if gh_retry gh workflow run review_rb_judge_dispatch.yml --repo "${MT_REPO}" \
		-f pr_number="${mt_rbj_pr}" >/dev/null 2>&1; then
		_mt_log "MERGE_TRAIN_DISPATCHED pr=${mt_rbj_pr} workflow=review_rb_judge_dispatch.yml ref=default head=${mt_rbj_head}"
		return 0
	fi
	_mt_warn "merge-train release: could not dispatch a force_rb_judge review wrapper or review_rb_judge_dispatch.yml for PR #${mt_rbj_pr}; falling back to the review dispatch."
	_mt_dispatch_review "${mt_rbj_pr}" "${mt_rbj_head}"
}

# Queue-age note: one Telegram WARNING a day while the oldest still-queued PR
# is older than MERGE_TRAIN_STALL_ALERT_HOURS (default 24, 0 = off).
#
# Why: from 2026-11-04 the coding-workflows train released nothing for six
# days (see "Stale unattributed runs" above) and nothing reported it. The note
# states a fact, how long the oldest queued PR has been open and what the last
# pass counted, not a diagnosis: one incomplete listing is routine, so a tick's
# own result cannot tell a stall from churn.
#
# Input:     $1 PR number of the oldest still-queued PR, $2 its age in
#            seconds, $3 PRs still queued after this pass, $4 its counters as text.
# Called by: _mt_release on poll ticks only (no BASE_BRANCH filter), so a PR
#            close event never sends it.
# Once a day: sent only in the 3-hour UTC slot that starts at
#            MERGE_TRAIN_STALL_ALERT_HOUR_UTC (default 1), and only when the
#            PR has no automation-authored note for today. The note is one
#            PR comment whose first line is
#            "<!-- merge-train:stalled alert_date=YYYY-MM-DD -->", updated in
#            place each day. It is written before Telegram is called, so a
#            failed write sends nothing and a failed send is not repeated
#            that day.
# API calls: none unless the age, the slot, the Telegram helpers and the alert
#            level all allow a send. Then one `GET user` (cached per process,
#            _mt_resolve_automation_login), one paginated comments list of
#            that PR and one comment PATCH or POST. The open-PR list and the
#            active-run listing this pass already read carry no comments, so
#            neither can answer "was today's note sent".
# Fail-open: every failure logs its outcome and returns 0; no release, label
#            or dispatch decision depends on it.
# Log:       MERGE_TRAIN_STALL_ALERT pr=<n> age_secs=<n> queued=<n> outcome=<sent|not_delivered|already_alerted|outside_slot|telegram_unavailable|telegram_unconfigured|below_alert_level|marker_unavailable|marker_write_failed>
_mt_release_stall_alert()
{
	local stall_pr="$1" stall_age_secs="$2" stall_examined="$3" stall_detail="$4"
	local stall_hours="${MERGE_TRAIN_STALL_ALERT_HOURS:-24}" stall_slot_hour="${MERGE_TRAIN_STALL_ALERT_HOUR_UTC:-1}"
	local stall_now_epoch="" stall_now_hour="" stall_today="" stall_rows="" stall_row="" stall_comment_id="" stall_comment_created="" stall_last_date=""
	local stall_body="" stall_msg="" stall_msg_id="" stall_age_hours=0 stall_filter="" stall_outcome=""
	if ! [[ "${stall_hours}" =~ ^[0-9]{1,4}$ ]]; then
		_mt_warn "merge-train release: MERGE_TRAIN_STALL_ALERT_HOURS is not a whole number of hours; using 24."
		stall_hours=24
	fi
	stall_hours=$((10#${stall_hours}))
	[ "${stall_hours}" -gt 0 ] || return 0
	[[ "${stall_pr}" =~ ^[1-9][0-9]*$ && "${stall_age_secs}" =~ ^[0-9]+$ ]] || return 0
	[ "${stall_age_secs}" -ge "$((stall_hours * 3600))" ] || return 0
	stall_age_hours=$((stall_age_secs / 3600))
	if ! [[ "${stall_slot_hour}" =~ ^[0-9]{1,2}$ ]] || [ "$((10#${stall_slot_hour}))" -gt 23 ]; then
		stall_slot_hour=1
	fi
	stall_slot_hour=$((10#${stall_slot_hour}))
	stall_now_epoch="$(date -u +%s 2>/dev/null)" || stall_now_epoch=""
	# One clock read: the hour comes from the same epoch, so an hour or
	# midnight boundary between two date calls cannot skew the slot offset.
	if [[ "${stall_now_epoch}" =~ ^[0-9]+$ ]]; then
		stall_now_hour="$(date -u -d "@${stall_now_epoch}" +%H 2>/dev/null)" || stall_now_hour=""
	fi
	# The note is keyed by the UTC date the slot started, so a slot that
	# crosses midnight (start hour 22 or 23) still sends only once.
	if [[ "${stall_now_epoch}" =~ ^[0-9]+$ && "${stall_now_hour}" =~ ^[0-9]{2}$ ]]; then
		stall_today="$(date -u -d "@$((stall_now_epoch - ((10#${stall_now_hour} - stall_slot_hour + 24) % 24) * 3600))" +%Y-%m-%d 2>/dev/null)" || stall_today=""
	fi
	if ! [[ "${stall_now_hour}" =~ ^[0-9]{2}$ && "${stall_today}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] \
		|| [ "$(( (10#${stall_now_hour} - stall_slot_hour + 24) % 24 ))" -ge 3 ]; then
		stall_outcome="outside_slot"
	elif [ -z "${MERGE_TRAIN_TG_HELPERS:-}" ] || [ -L "${MERGE_TRAIN_TG_HELPERS}" ] || [ ! -f "${MERGE_TRAIN_TG_HELPERS}" ]; then
		stall_outcome="telegram_unavailable"
	fi
	if [ -z "${stall_outcome}" ]; then
		# shellcheck disable=SC1090
		source "${MERGE_TRAIN_TG_HELPERS}" 2>/dev/null || true
		if ! type tg_send_msg >/dev/null 2>&1 || ! type _tg_should_send >/dev/null 2>&1; then
			stall_outcome="telegram_unavailable"
		elif [ -z "${TG_BOT_SECRET:-}" ] || [ -z "${TG_ADMIN_CHAT_ID:-${TG_CHAT_ID:-}}" ]; then
			stall_outcome="telegram_unconfigured"
		elif ! _tg_should_send WARNING; then
			stall_outcome="below_alert_level"
		fi
	fi
	if [ -z "${stall_outcome}" ]; then
		# Same trust rule as _mt_find_marker_comment (only the automation
		# account's comment counts), plus the note's date in the same call.
		stall_filter='.[] | select((.user.login // "" | ascii_downcase) == "MT_LOGIN" and ((.body // "") | startswith("MT_PREFIX"))) | "\(.id) \(.created_at) \((.body | capture("^MT_PREFIX alert_date=(?<d>[0-9]{4}-[0-9]{2}-[0-9]{2}) -->").d) // "none")"'
		stall_filter="${stall_filter//MT_PREFIX/${MT_STALLED_MARKER_PREFIX}}"
		if ! _mt_resolve_automation_login; then
			stall_outcome="marker_unavailable"
		else
			stall_filter="${stall_filter//MT_LOGIN/${MT_AUTOMATION_LOGIN}}"
			if ! stall_rows="$(gh_retry gh api --paginate "repos/${MT_REPO}/issues/${stall_pr}/comments?per_page=100" --jq "${stall_filter}" 2>/dev/null)"; then
				stall_outcome="marker_unavailable"
			fi
		fi
	fi
	if [ -z "${stall_outcome}" ]; then
		stall_row="$(printf '%s\n' "${stall_rows}" | sed '/^$/d' | LC_ALL=C sort -k2,2r -k1,1nr | sed -n '1p')"
		read -r stall_comment_id stall_comment_created stall_last_date <<< "${stall_row}" || true
		if [ "${stall_last_date}" = "${stall_today}" ]; then
			stall_outcome="already_alerted"
		fi
	fi
	if [ -z "${stall_outcome}" ]; then
		stall_body="${MT_STALLED_MARKER_PREFIX} alert_date=${stall_today} -->
**Merge train: still queued.** This PR has been open for ${stall_age_hours} hours and is the oldest of ${stall_examined} pull request(s) still labelled \`${MT_LABEL}\`. Last release pass: ${stall_detail}. When \`runs_incomplete\` is not 0, look for \`MERGE_TRAIN_RUNS_LISTING outcome=incomplete\` in the latest orchestrator poll run. This note is updated at most once a day while the queue stays this old."
		if [[ "${stall_comment_id}" =~ ^[0-9]+$ ]]; then
			_mt_replace_comment "${stall_comment_id}" "${stall_body}" || stall_outcome="marker_write_failed"
		else
			gh_retry gh api -X POST "repos/${MT_REPO}/issues/${stall_pr}/comments" -f body="${stall_body}" >/dev/null 2>&1 || stall_outcome="marker_write_failed"
		fi
	fi
	if [ -z "${stall_outcome}" ]; then
		stall_msg="Merge train: ${stall_examined} queued PR(s) in ${MT_REPO}; the oldest, #${stall_pr}, has been open ${stall_age_hours}h. Last release pass: ${stall_detail}. https://github.com/${MT_REPO}/pull/${stall_pr}"
		stall_msg_id="$(tg_send_msg "${stall_msg}" WARNING 2>/dev/null || true)"
		if [ -n "${stall_msg_id}" ]; then
			stall_outcome="sent"
		else
			stall_outcome="not_delivered"
		fi
	fi
	_mt_log "MERGE_TRAIN_STALL_ALERT pr=${stall_pr} age_secs=${stall_age_secs} queued=${stall_examined} outcome=${stall_outcome}"
	return 0
}

# Epoch milliseconds for elapsed_ms= in MERGE_TRAIN_RELEASE_SUMMARY. Bash's
# own EPOCHREALTIME is read first: on ubuntu-26.04 runners (Rust uutils
# coreutils) `date +%s%3N` sometimes returned a reading one digit short,
# which printed negative elapsed_ms (#9240). On bash < 5 `date +%s%3N` is
# used when it has 13+ digits (BSD/busybox date may print a literal "3N" or
# nothing); anything else falls back to whole seconds * 1000. No API calls.
_mt_now_ms()
{
	local __mt_now_ms_val __mt_now_ms_real="${EPOCHREALTIME:-}"
	if [[ "${__mt_now_ms_real}" =~ ^([0-9]+)[.,]([0-9]{6})$ ]]; then
		printf '%s\n' "$(( 10#${BASH_REMATCH[1]} * 1000 + 10#${BASH_REMATCH[2]} / 1000 ))"
		return 0
	fi
	__mt_now_ms_val="$(date +%s%3N 2>/dev/null || true)"
	if [[ "${__mt_now_ms_val}" =~ ^[0-9]{13,}$ ]]; then
		printf '%s\n' "${__mt_now_ms_val}"
	else
		__mt_now_ms_val="$(date -u +%s 2>/dev/null || true)"
		[[ "${__mt_now_ms_val}" =~ ^[0-9]+$ ]] || __mt_now_ms_val=0
		printf '%s\n' "$(( 10#${__mt_now_ms_val} * 1000 ))"
	fi
}

# Lease queue snapshot (merge-lease-parallel Phase 1, Refs #9781; plan steps
# 1.3 and K2). `_mt_merge_lease_queue_log <base> <open-PR rows (JSONL)>
# <holder|-> <acquired epoch> <exclude_csv>` prints one
# `MERGE_LEASE_QUEUE base=<ref> holder=<n|-> held_s=<s|-> waiters=<count>
# order=<comma list|->` line: the labelled non-draft waiters on <base> in
# queue order (_merge_lease_queue_order), without the PRs in <exclude_csv>
# (the holders, and waiters this tick unlabelled). No API call; prints
# nothing when the staged library predates _merge_lease_queue_order.
# _MT_LEASE_QUEUE_ROWS / _MT_LEASE_QUEUE_GONE carry the holder rows and the
# unlabelled waiters out of _mt_merge_lease_tick_multi for this line.
# Issue #11420: an optional 6th argument <not_ready_count> appends
# ` not_ready=<n>` at the end of the line (the waiters this tick handed back,
# _mt_merge_lease_not_ready_handback); 0, empty or not a whole number leaves
# the line as before. _MT_LEASE_QUEUE_NOT_READY carries the multi-holder count.
_MT_LEASE_QUEUE_ROWS=""
_MT_LEASE_QUEUE_GONE=""
_MT_LEASE_QUEUE_NOT_READY=0

# _mt_merge_lease_queue_len <comma list>: how many PRs the list holds.
_mt_merge_lease_queue_len()
{
	local lq_count_list="${1:-}"
	local -a lq_count_items=()
	if [ -z "${lq_count_list}" ]; then
		echo 0
		return 0
	fi
	IFS=',' read -r -a lq_count_items <<< "${lq_count_list}"
	echo "${#lq_count_items[@]}"
}

_mt_merge_lease_queue_log()
{
	local lq_base="$1" lq_prs_json="$2" lq_holder="${3:--}" lq_acquired="${4:-0}" lq_exclude="${5:-}" lq_not_ready="${6:-}"
	local lq_base_prs lq_order="" lq_held="-" lq_not_ready_field=""
	declare -F _merge_lease_queue_order >/dev/null 2>&1 || return 0
	lq_base_prs="$(printf '%s\n' "${lq_prs_json}" | jq -sc --arg b "${lq_base}" '[ .[] | select(type == "object" and .base == $b) ]' 2>/dev/null)" || lq_base_prs="[]"
	[ -n "${lq_base_prs}" ] || lq_base_prs="[]"
	lq_order="$(_merge_lease_queue_order "${lq_base_prs}" "" "${lq_exclude}" "${_MT_PRIORITY_LANE_PRS:-}" 2>/dev/null)" || lq_order=""
	[[ "${lq_holder}" =~ ^[1-9][0-9]*$ ]] || lq_holder="-"
	if [ "${lq_holder}" != "-" ]; then
		lq_held="$(_merge_lease_metric_hold_seconds "${lq_acquired}" 2>/dev/null)" || lq_held=""
		[ -n "${lq_held}" ] || lq_held="-"
	fi
	[[ "${lq_not_ready}" =~ ^[1-9][0-9]{0,5}$ ]] && lq_not_ready_field=" not_ready=${lq_not_ready}"
	_mt_log "MERGE_LEASE_QUEUE base=${lq_base} holder=${lq_holder} held_s=${lq_held} waiters=$(_mt_merge_lease_queue_len "${lq_order}") order=${lq_order:--}${lq_not_ready_field}"
	return 0
}

# Lease scan rotation (AUD-001 of the 2026-12-12 issue/PR audit; Refs #11209).
# Both tick loops (_mt_merge_lease_tick, _mt_merge_lease_tick_multi) inspect at
# most 10 waiters per base per tick in queue order and dispatch at most one
# final CI per base per tick. With ~38 waiters, waiters past the 10th went
# days with no final-CI run. The 10-candidate grant scan is unchanged (same
# candidates, same order, same grants, same priority lane). When it hit the
# cap with the one-dispatch budget still unused, one dispatch-only probe
# (_mt_merge_lease_rotation_probe) inspects R[GITHUB_RUN_NUMBER mod |R|],
# where R is the rest of the queue (_merge_lease_queue_order with the same
# skip, exclude, priority-lane-defer and priority filters), so over |R| ticks
# every waiter past the cap is offered the dispatch budget, priority ones
# included. The probe never grants: a ready waiter earlier in order-key order
# is still granted first, and rotation only decides which not-ready waiter is
# inspected for the dispatch. Stateless: no lease-record field. API: the probe
# makes the same reads one more scanned candidate makes: those of
# _merge_lease_pr_eligible (the .claude live-copy hold check, which can read
# pulls/<pr>/files in either tick; the statuses read; the required-checks
# reads of _pr_wait_for_required_checks), pulls/<pr> for readiness, the runs
# listing before a dispatch and, in the multi-holder tick with a live holder,
# the paginated pulls/<pr>/files read of _merge_lease_pr_paths. That is one
# waiter's reads, at most once per base per tick and only on the capped path;
# no per-waiter loop over the queue.
# Switch: MERGE_LEASE_SCAN_ROTATION_ENABLED (default true here, §8); only the
# literal `false` turns the probe off (today's scan exactly).
# _MT_LEASE_SCAN_SEEN: newline-separated `pr reason final_ci` notes of the
# waiters the current base scan visited (_mt_merge_lease_scan_note), read by
# _mt_merge_lease_starved_log; reset before each base scan. Issue #11787:
# each note carries three more fields, `<head|-> <true|false>
# <green_since_epoch|->` (readers of fields 1 to 3 are unaffected).
_MT_LEASE_SCAN_SEEN=""

_mt_merge_lease_scan_rotation_on()
{
	[ "${MERGE_LEASE_SCAN_ROTATION_ENABLED:-true}" != "false" ] || return 1
	return 0
}

# _mt_merge_lease_rotation_probe <base> <base rows (JSON array)> <skips>
# <exclude_csv> <priority_csv> <login> <not_planned (newline list)>
# [<holder rows (`pr head ...` lines)>]: the dispatch-only rotation probe
# described above. With holder rows (the multi-holder tick) it also skips a
# waiter whose paths intersect a live holder (holder_shares_paths), as the
# scan does. Eligibility runs in the live-copy hold's check mode, so the probe
# posts no hold; the scan applies it once it reaches the waiter. The caller runs it only when
# its scan reached the candidate cap with readiness on (#10098) and the
# one-dispatch budget unused; <exclude_csv> holds every waiter the scan
# visited plus the priority-lane deferrals. Returns 0 when it dispatched a
# final CI (the caller marks the budget used), 1 otherwise (switch off,
# GITHUB_RUN_NUMBER unset or not 1-18 digits, empty R, missing helpers, a
# not-planned source issue, an ineligible or unconfirmed head gate, a ready
# waiter, or no dispatch needed). No unlabel, skip entry or grant; logs
# `MERGE_LEASE pr=<n> base=<b> mode=tick outcome=skipped reason=<r>
# scan=rotation` for the probed waiter and records it for the starved log.
_mt_merge_lease_rotation_probe()
{
	local lrp_base="${1:-}" lrp_prs="${2:-[]}" lrp_skips="${3:-}" lrp_excl="${4:-}" lrp_prio="${5:-}" lrp_login="${6:-}" lrp_np="${7:-}"
	local lrp_hold="${8:-}" lrp_paths="" lrp_h="" lrp_h_head=""
	local lrp_run="${GITHUB_RUN_NUMBER:-}" lrp_order="" lrp_pr="" lrp_row="" lrp_head="" lrp_labels="" lrp_why=""
	local -a lrp_items=()
	_mt_merge_lease_scan_rotation_on || return 1
	[[ "${lrp_run}" =~ ^[0-9]{1,18}$ ]] || return 1
	declare -F _merge_lease_queue_order >/dev/null 2>&1 && declare -F _merge_lease_pr_eligible >/dev/null 2>&1 || return 1
	[[ "${lrp_prio}" =~ ^[1-9][0-9]*(,[1-9][0-9]*)*$ ]] || lrp_prio=""
	lrp_excl="$(printf '%s' "${lrp_excl}" | tr -cd '0-9,')"
	lrp_order="$(_merge_lease_queue_order "${lrp_prs}" "${lrp_skips}" "${lrp_excl}" "${lrp_prio}" 2>/dev/null)" || lrp_order=""
	[[ "${lrp_order}" =~ ^[1-9][0-9]*(,[1-9][0-9]*)*$ ]] || return 1
	IFS=',' read -r -a lrp_items <<< "${lrp_order}"
	[ "${#lrp_items[@]}" -gt 0 ] || return 1
	lrp_pr="${lrp_items[$(( 10#${lrp_run} % ${#lrp_items[@]} ))]}"
	[[ "${lrp_pr}" =~ ^[1-9][0-9]*$ ]] || return 1
	if [ -n "${lrp_np}" ] && grep -qx -- "${lrp_pr}" <<< "${lrp_np}"; then
		_mt_log "MERGE_LEASE pr=${lrp_pr} base=${lrp_base} mode=tick outcome=skipped reason=source_issue_not_planned scan=rotation"
		_mt_merge_lease_scan_note "${lrp_pr}" source_issue_not_planned -
		return 1
	fi
	lrp_row="$(jq -c --argjson n "${lrp_pr}" '[ .[] | select(type == "object" and .number == $n) ][0] // {}' <<< "${lrp_prs}" 2>/dev/null)" || lrp_row="{}"
	lrp_head="$(jq -r '.head_sha // ""' <<< "${lrp_row}" 2>/dev/null)" || lrp_head=""
	lrp_labels="$(jq -r '[ (.labels // [])[] | if type == "object" then .name else . end ] | join("\n")' <<< "${lrp_row}" 2>/dev/null)" || lrp_labels=""
	if ! _CLAUDE_LIVE_COPY_HOLD_ELIGIBLE_MODE=check _merge_lease_pr_eligible "${lrp_pr}" "${lrp_head}" "$(jq -r '.title // ""' <<< "${lrp_row}" 2>/dev/null)" \
		"$(jq -r '.draft // false' <<< "${lrp_row}" 2>/dev/null)" "${lrp_base}" "${lrp_login}" "" "${lrp_labels}"; then
		lrp_why="${MERGE_LEASE_INELIGIBLE_REASON:-no_head_gate}"
		_mt_log "MERGE_LEASE pr=${lrp_pr} base=${lrp_base} mode=tick outcome=skipped reason=${lrp_why} scan=rotation"
		_mt_merge_lease_scan_note "${lrp_pr}" "${lrp_why}" -
		return 1
	fi
	# Only a confirmed head gate is checked for readiness (as the scan does).
	if [ "${MERGE_LEASE_GATE_CONFIRMED:-false}" != "true" ]; then
		_mt_log "MERGE_LEASE pr=${lrp_pr} base=${lrp_base} mode=tick outcome=skipped reason=gate_unconfirmed scan=rotation"
		_mt_merge_lease_scan_note "${lrp_pr}" gate_unconfirmed -
		return 1
	fi
	if [ -n "${lrp_hold}" ]; then
		lrp_paths="$(_merge_lease_pr_paths "${lrp_pr}" 2>/dev/null)" || lrp_paths="*"
		[ -n "${lrp_paths}" ] || lrp_paths="*"
		while read -r lrp_h lrp_h_head _; do
			[[ "${lrp_h}" =~ ^[1-9][0-9]*$ ]] || continue
			[ "${lrp_h_head}" != "-" ] || lrp_h_head=""
			_merge_lease_paths_intersect "$(_merge_lease_holder_paths "${lrp_h}")" "${lrp_paths}" "${lrp_head}" "${lrp_h_head}" || continue
			MERGE_LEASE_SOFT_SHARED=""
			_mt_log "MERGE_LEASE pr=${lrp_pr} base=${lrp_base} mode=tick outcome=skipped reason=holder_shares_paths blocker=${lrp_h} scan=rotation"
			_mt_merge_lease_scan_note "${lrp_pr}" holder_shares_paths -
			return 1
		done <<< "${lrp_hold}"
		MERGE_LEASE_SOFT_SHARED=""
	fi
	if _mt_merge_lease_pr_ready_cached "${lrp_pr}" "${lrp_head}" "${lrp_base}"; then
		# Ready: needs no dispatch, and the probe never grants it ahead of an
		# earlier waiter; the scan grants it once it is reached in order.
		_mt_merge_lease_scan_note "${lrp_pr}" rotation_probe_ready "${MERGE_LEASE_FINAL_CI_STATE:-}"
		return 1
	fi
	lrp_why="${MERGE_LEASE_NOT_READY_REASON:-final_ci_pending}"
	_mt_log "MERGE_LEASE pr=${lrp_pr} base=${lrp_base} mode=tick outcome=skipped reason=${lrp_why} scan=rotation"
	_mt_merge_lease_scan_note "${lrp_pr}" "${lrp_why}" "${MERGE_LEASE_FINAL_CI_STATE:-}"
	[ "${lrp_why}" = "final_ci_pending" ] || return 1
	_mt_merge_lease_ready_final_ci "${lrp_pr}" "${lrp_head}" \
		"$(jq -r '.head // ""' <<< "${lrp_row}" 2>/dev/null)" "$(jq -r '.head_repo // ""' <<< "${lrp_row}" 2>/dev/null)" || return 1
	return 0
}

# _mt_merge_lease_not_ready_handback <pr> <base> <class> (issue #11420): hands
# a not-ready waiter back to the path that can make it ready. Removes
# ai:merge-lease-wait (_merge_lease_unlabel_wait, one DELETE) and logs
# `MERGE_LEASE pr=<n> base=<b> mode=tick outcome=handed_back reason=<class>
# route=<route>`. Routes: final_ci_missing -> final_ci_sweep
# (scripts/review_final_ci_sweep.sh), final_ci_failed -> final_ci_repair (the
# review sweep's approved_head_final_ci_failed retry), acceptance_unmet ->
# review, conflict -> conflict_resolve (the review run's conflict path). No
# dispatch here: the scheduled sweeps skip only wait-labelled PRs, dedupe
# their runs, and the lease gate labels the PR again once it reaches the merge
# path. 0 when handed back; 1 (nothing done) for a bad PR number or class.
# Issue #11779: _merge_lease_not_ready_class no longer produces
# acceptance_unmet; its arm stays for older callers and the documented route
# vocabulary.
_mt_merge_lease_not_ready_handback()
{
	local nrh_pr="${1:-}" nrh_base="${2:-}" nrh_class nrh_route
	[[ "${nrh_pr}" =~ ^[1-9][0-9]*$ ]] || return 1
	nrh_class="$(printf '%s' "${3:-}" | LC_ALL=C tr -cd 'a-z_')"
	case "${nrh_class}" in
		final_ci_missing) nrh_route="final_ci_sweep" ;;
		final_ci_failed) nrh_route="final_ci_repair" ;;
		acceptance_unmet) nrh_route="review" ;;
		conflict) nrh_route="conflict_resolve" ;;
		*) return 1 ;;
	esac
	# The DELETE result is checked here (_merge_lease_unlabel_wait swallows
	# it): a waiter that keeps its label is not reported as handed back. A 404
	# means the label is already gone (removed concurrently), which is the
	# hand-back's end state, as scripts/label_helpers.sh treats it.
	local nrh_del_err=""
	if ! nrh_del_err="$(gh_retry _safe_gh_jq -X DELETE "repos/${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}/issues/${nrh_pr}/labels/$(printf '%s' "${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}" | jq -sRr @uri)" 2>&1 >/dev/null)" \
		&& ! grep -qiE 'HTTP 404|Not Found' <<<"${nrh_del_err}"; then
		_mt_log "MERGE_LEASE pr=${nrh_pr} base=${nrh_base} mode=tick outcome=handback_failed reason=${nrh_class} route=${nrh_route}"
		return 1
	fi
	_mt_log "MERGE_LEASE pr=${nrh_pr} base=${nrh_base} mode=tick outcome=handed_back reason=${nrh_class} route=${nrh_route}"
	return 0
}

# _mt_merge_lease_final_ci_handback_due (issue #11420): 0 when a
# final_ci_missing waiter's own runs listing was read this tick
# (MT_LEASE_FINAL_CI_DECISION) and shows the lease will not start its final CI:
# a `dispatch <reason>` other than no_run (the final-CI sweep dispatches those),
# or `dispatch no_run` whose dispatch failed. 1 (keep the label) for a run in
# flight or finished (`exists ...`; ci/final stays absent until the run posts
# it), a listing not read (after this tick's one dispatch, or a failed read),
# and any other dispatch outcome (deferred, exists).
# Issue #12275 (Refs #12239): `exists success|failure` is due too when
# _mt_merge_lease_ready_final_ci set MT_LEASE_FINAL_CI_UNPOSTED_DUE=1 in this
# call (the run finished 30+ minutes ago without posting ci/final and the one
# forced dispatch for that head is spent, not possible, or was refused).
_mt_merge_lease_final_ci_handback_due()
{
	case "${MT_LEASE_FINAL_CI_DECISION:-}" in
		"dispatch no_run") [ "${PR_FINAL_CI_OUTCOME:-}" = "dispatch_failed" ] ;;
		"dispatch "?*) return 0 ;;
		"exists success"|"exists failure") [ "${MT_LEASE_FINAL_CI_UNPOSTED_DUE:-0}" = 1 ] ;;
		*) return 1 ;;
	esac
}

# _mt_merge_lease_fci_checks_read_ok (issue #11787): 0 only when the
# required-checks wait of the _merge_lease_pr_eligible call just made ended
# allow_all, or ended ok or timeout with the head's CI runs listing read and
# no run live (MERGE_LEASE_CI_ACTIVE=false). A final-CI-failed entry is
# granted only then: a failed read (query_failed, blocked, or any other
# outcome), or an ok / timeout whose actions/runs listing could not be read,
# leaves MERGE_LEASE_CI_ACTIVE=unknown, so a final-CI run still running on the
# head cannot be ruled out and the entry is kept (fail closed for this grant
# only). allow_all never reads the runs listing, so it is left as it was.
# An `ok` read with the runs listing turned off on purpose
# (AUTO_MERGE_WAIT_WORKFLOWS empty, `none` or `off`, so
# PR_CHECKS_RUNS_READ=disabled) also passes: no required check was pending,
# and with the listing off no final-CI run can be seen any other way, so the
# entry would otherwise never clear. A `timeout` with the listing off stays
# fail closed.
# No API call.
_mt_merge_lease_fci_checks_read_ok()
{
	case "${PR_CHECKS_WAIT_OUTCOME:-}" in
		allow_all) return 0 ;;
		ok|timeout) [ "${MERGE_LEASE_CI_ACTIVE:-}" = "false" ] && return 0 ;;
	esac
	if [ "${PR_CHECKS_WAIT_OUTCOME:-}" = "ok" ] && [ "${PR_CHECKS_RUNS_READ:-}" = "disabled" ] \
		&& [ "${MERGE_LEASE_CI_ACTIVE:-}" != "true" ]; then
		return 0
	fi
	return 1
}

# _mt_merge_lease_scan_note <pr> <skip_reason> <final_ci_state|->: records a
# visited waiter for _mt_merge_lease_starved_log. The state maps absent->none,
# pending, success, failure|error->failure, anything else->unknown.
# Issue #11787: also records, from the globals the last _merge_lease_pr_eligible
# call left (no API call), the head its statuses were read for
# (MERGE_LEASE_ELIGIBLE_STATUSES_HEAD, else -), whether the pipeline head
# gate was confirmed (MERGE_LEASE_GATE_CONFIRMED) and, when the newest
# `ci/final` status in MERGE_LEASE_ELIGIBLE_STATUSES_JSON is `success`, its
# created_at as epoch seconds (else -). The reader compares the head with the
# waiter's own head, so values left by another candidate are never used.
_mt_merge_lease_scan_note()
{
	local lsn_pr="${1:-}" lsn_why lsn_state lsn_head="-" lsn_gate="false" lsn_green="-"
	[[ "${lsn_pr}" =~ ^[1-9][0-9]*$ ]] || return 0
	lsn_why="$(printf '%s' "${2:-}" | LC_ALL=C tr -cd 'a-z_')"
	[ -n "${lsn_why}" ] || lsn_why="unknown"
	case "${3:-}" in
		absent) lsn_state="none" ;;
		pending|success) lsn_state="${3}" ;;
		failure|error) lsn_state="failure" ;;
		*) lsn_state="unknown" ;;
	esac
	if [[ "${MERGE_LEASE_ELIGIBLE_STATUSES_HEAD:-}" =~ ^[0-9a-f]{40}$ ]]; then
		lsn_head="${MERGE_LEASE_ELIGIBLE_STATUSES_HEAD}"
		[ "${MERGE_LEASE_GATE_CONFIRMED:-false}" != "true" ] || lsn_gate="true"
		if [ -n "${MERGE_LEASE_ELIGIBLE_STATUSES_JSON:-}" ]; then
			lsn_green="$(jq -r '[ .[]? | select(type == "object" and .context == "ci/final") ][0]
				| if . != null and .state == "success" then (try ((.created_at // "") | fromdateiso8601 | floor | tostring) catch "-") else "-" end' \
				<<< "${MERGE_LEASE_ELIGIBLE_STATUSES_JSON}" 2>/dev/null)" || lsn_green="-"
			[[ "${lsn_green}" =~ ^[0-9]{1,12}$ ]] || lsn_green="-"
		fi
	fi
	_MT_LEASE_SCAN_SEEN="${_MT_LEASE_SCAN_SEEN}${lsn_pr} ${lsn_why} ${lsn_state} ${lsn_head} ${lsn_gate} ${lsn_green}"$'\n'
	return 0
}

# _mt_merge_lease_starved_log <base> <base rows> <exclude_csv> <cap_hit 0|1>
# <defer_csv> <skip_held_prs (space-separated)> <priority_csv>: one
# `MERGE_LEASE_QUEUE_STARVED pr=<n> base=<b> label_age_min=<m|unknown>
# final_ci=<none|pending|success|failure|unknown> skip=<reason>` line per
# labelled non-draft waiter (holders and this tick's grants excluded) whose
# age is above MERGE_LEASE_MAX_HOLD_MINUTES (_merge_lease_max_hold_seconds),
# or whose age is unknown and that the 10-candidate cap passed over.
# label_age_min is now minus the row's updated_at (a lower bound: adding the
# wait label bumps updated_at; no label timestamp is in the rows the tick
# holds); unknown when absent or unparsable. final_ci is the ci/final state
# this tick read, unknown for a waiter it did not read. skip: the visited
# reason, else skip_head_unchanged, priority_lane_deferred, scan_cap (not
# visited, cap reached) or not_scanned. jq plus one `date` per base; no API
# call; logging only, returns 0 on every path.
# Issue #11787: also one `MERGE_LEASE_GREEN_WAIT pr=<n> base=<b> waited_h=<h>
# reason=<visited reason> skip_entry=<token|none>` line per such waiter this
# scan read on its current head (the note's head equals the row's head_sha)
# with a confirmed pipeline head gate and a `ci/final` success, whose wait is
# at least MERGE_LEASE_GREEN_WAIT_ALERT_HOURS (default 24; anything but a
# whole number from 1 to 999 uses 24). The wait is now minus the newest
# `ci/final` success's created_at, else the row's updated_at age.
# skip_entry is the newest MERGE_LEASE_SKIPS token for <pr>:<head> (none when
# there is none). Independent of the starved line's age rule.
_mt_merge_lease_starved_log()
{
	local lsl_base="${1:-}" lsl_prs="${2:-[]}" lsl_excl="${3:-}" lsl_cap_hit="${4:-0}" lsl_defer="${5:-}" lsl_held="${6:-}" lsl_prio="${7:-}"
	local lsl_order="" lsl_limit_s="" lsl_limit_min lsl_now lsl_ages="" lsl_pr lsl_age lsl_why lsl_fci lsl_seen
	# Issue #11787: green-wait line state.
	local lsl_gw_hours="${MERGE_LEASE_GREEN_WAIT_ALERT_HOURS:-24}" lsl_gw_heads="" lsl_gw_extra="" lsl_gw_head lsl_gw_gate lsl_gw_since
	local lsl_gw_row_head lsl_gw_wait_s lsl_gw_token
	[[ "${lsl_gw_hours}" =~ ^[1-9][0-9]{0,2}$ ]] || lsl_gw_hours=24
	local -a lsl_items=()
	declare -F _merge_lease_queue_order >/dev/null 2>&1 || return 0
	[[ "${lsl_prio}" =~ ^[1-9][0-9]*(,[1-9][0-9]*)*$ ]] || lsl_prio=""
	lsl_excl="$(printf '%s' "${lsl_excl}" | tr -cd '0-9,')"
	lsl_order="$(_merge_lease_queue_order "${lsl_prs}" "" "${lsl_excl}" "${lsl_prio}" 2>/dev/null)" || lsl_order=""
	[[ "${lsl_order}" =~ ^[1-9][0-9]*(,[1-9][0-9]*)*$ ]] || return 0
	if declare -F _merge_lease_max_hold_seconds >/dev/null 2>&1; then
		lsl_limit_s="$(_merge_lease_max_hold_seconds 2>/dev/null)" || lsl_limit_s=""
	fi
	if ! [[ "${lsl_limit_s}" =~ ^[0-9]{1,9}$ ]]; then
		lsl_limit_min="${MERGE_LEASE_MAX_HOLD_MINUTES:-720}"
		[[ "${lsl_limit_min}" =~ ^[0-9]{1,6}$ ]] || lsl_limit_min=720
		lsl_limit_s=$(( 10#${lsl_limit_min} * 60 ))
	fi
	lsl_limit_min=$(( 10#${lsl_limit_s} / 60 ))
	lsl_now="$(date -u +%s 2>/dev/null)" || lsl_now=""
	if [[ "${lsl_now}" =~ ^[0-9]{1,12}$ ]]; then
		lsl_ages="$(jq -r --argjson now "${lsl_now}" '.[]? | if type == "array" then .[] else . end | select(type == "object")
			| "\(.number) \(try ((($now - ((.updated_at // "") | fromdateiso8601)) / 60) | floor | if . < 0 then 0 else . end | tostring) catch "unknown")"' <<< "${lsl_prs}" 2>/dev/null)" || lsl_ages=""
		lsl_gw_heads="$(jq -r '.[]? | if type == "array" then .[] else . end | select(type == "object") | "\(.number) \(.head_sha // "-")"' <<< "${lsl_prs}" 2>/dev/null)" || lsl_gw_heads=""
	fi
	IFS=',' read -r -a lsl_items <<< "${lsl_order}"
	for lsl_pr in "${lsl_items[@]}"; do
		[[ "${lsl_pr}" =~ ^[1-9][0-9]*$ ]] || continue
		lsl_age="$(awk -v p="${lsl_pr}" '$1 == p { print $2; exit }' <<< "${lsl_ages}" 2>/dev/null)" || lsl_age=""
		[[ "${lsl_age}" =~ ^[0-9]{1,12}$ ]] || lsl_age="unknown"
		lsl_seen="$(awk -v p="${lsl_pr}" '$1 == p { print $2 " " $3; exit }' <<< "${_MT_LEASE_SCAN_SEEN:-}" 2>/dev/null)" || lsl_seen=""
		lsl_why=""
		lsl_fci="unknown"
		if [ -n "${lsl_seen}" ]; then
			read -r lsl_why lsl_fci <<< "${lsl_seen}"
		elif [[ " ${lsl_held} " == *" ${lsl_pr} "* ]]; then
			lsl_why="skip_head_unchanged"
		elif [ -n "${lsl_defer}" ] && printf ',%s,' "${lsl_defer}" | grep -Fq ",${lsl_pr},"; then
			lsl_why="priority_lane_deferred"
		elif [ "${lsl_cap_hit}" = 1 ]; then
			lsl_why="scan_cap"
		else
			lsl_why="not_scanned"
		fi
		case "${lsl_fci}" in
			none|pending|success|failure) ;;
			*) lsl_fci="unknown" ;;
		esac
		[[ "${lsl_why}" =~ ^[a-z_]+$ ]] || lsl_why="unknown"
		# Issue #11787: a green, confirmed waiter that has waited too long.
		if [ -n "${lsl_seen}" ] && [[ "${lsl_now}" =~ ^[0-9]{1,12}$ ]]; then
			lsl_gw_extra="$(awk -v p="${lsl_pr}" '$1 == p { print $4 " " $5 " " $6; exit }' <<< "${_MT_LEASE_SCAN_SEEN:-}" 2>/dev/null)" || lsl_gw_extra=""
			lsl_gw_head=""
			lsl_gw_gate=""
			lsl_gw_since=""
			read -r lsl_gw_head lsl_gw_gate lsl_gw_since <<< "${lsl_gw_extra}"
			lsl_gw_row_head="$(awk -v p="${lsl_pr}" '$1 == p { print $2; exit }' <<< "${lsl_gw_heads}" 2>/dev/null)" || lsl_gw_row_head=""
			if [[ "${lsl_gw_head}" =~ ^[0-9a-f]{40}$ ]] && [ "${lsl_gw_head}" = "${lsl_gw_row_head}" ] && [ "${lsl_gw_gate}" = "true" ] \
				&& { [ "${lsl_fci}" = "success" ] || [[ "${lsl_gw_since}" =~ ^[0-9]{1,12}$ ]]; }; then
				lsl_gw_wait_s=""
				if [[ "${lsl_gw_since}" =~ ^[0-9]{1,12}$ ]]; then
					lsl_gw_wait_s=$(( 10#${lsl_now} - 10#${lsl_gw_since} ))
				elif [[ "${lsl_age}" =~ ^[0-9]{1,12}$ ]]; then
					lsl_gw_wait_s=$(( 10#${lsl_age} * 60 ))
				fi
				if [[ "${lsl_gw_wait_s}" =~ ^[0-9]+$ ]] && [ "${lsl_gw_wait_s}" -ge $(( 10#${lsl_gw_hours} * 3600 )) ]; then
					lsl_gw_token="$({ printf '%s\n' "${MERGE_LEASE_SKIPS:-}" | grep -E "^${lsl_pr}:${lsl_gw_head}:[a-z][a-z_]{0,39}\$" || true; } | tail -n1 | cut -d: -f3)"
					[[ "${lsl_gw_token}" =~ ^[a-z][a-z_]{0,39}$ ]] || lsl_gw_token="none"
					_mt_log "MERGE_LEASE_GREEN_WAIT pr=${lsl_pr} base=${lsl_base} waited_h=$(( lsl_gw_wait_s / 3600 )) reason=${lsl_why} skip_entry=${lsl_gw_token}"
				fi
			fi
		fi
		if [ "${lsl_age}" = "unknown" ]; then
			[ "${lsl_why}" = "scan_cap" ] || continue
		elif [ "${lsl_age}" -le "${lsl_limit_min}" ]; then
			continue
		fi
		_mt_log "MERGE_LEASE_QUEUE_STARVED pr=${lsl_pr} base=${lsl_base} label_age_min=${lsl_age} final_ci=${lsl_fci} skip=${lsl_why}"
	done
	return 0
}

# Priority lane at the lease grant (issue #10048; helpers and env in
# scripts/pr_checks_lib.sh). Before this, the lease queue ranked only by the
# PR's own labels and MERGE_LEASE_PRIORITY_HEAD_PREFIXES; a priority label on
# the linked issue did not count.
# _mt_priority_lane_prepare <open-PR rows (JSONL)>: once per process, and only
# when the lane is on, the label list is not empty and some row waits for the
# lease, sets _MT_PRIORITY_LANE_PRS to the comma-separated open, non-draft,
# same-repository PRs (at most 100) with a `${MT_PREFIX}<M>` head or (issue
# #11757) a MERGE_TRAIN_PRIORITY_LABELS label in the listed REST labels that
# _mt_pr_is_priority verifies (0 only; 1 or 2 give no priority; a PR's own
# label is verified on GitHub's labels from the same metadata query). API: one aliased GraphQL query
# through _mt_pr_meta_prefetch (PRs already cached cost nothing); a failed
# read leaves the list empty, so the queue order is as before. Runs in the
# caller's shell so the cache persists.
# _mt_priority_lane_defer_for_base <base rows (JSON array)>: sets
# _MT_PRIORITY_LANE_DEFER_CSV to the labelled lease waiters that are not
# priority and are held back this tick: a priority PR's review, security-audit
# or final-CI run has been queued (not wedged) for PRIORITY_LANE_WAIT_MINUTES
# (_pr_priority_lane_pressure over the tick's run cache, _MT_LEASE_RUNS_JSON),
# and the hold started less than PRIORITY_LANE_MAX_DEFER_MINUTES ago (the
# waiter's updated_at only when the hold start is unknown;
# _pr_priority_lane_decide, `PRIORITY_LANE ... surface=lease`). The run cache
# is the one _mt_lease_pr_runs_active uses (at most one listing pass per
# tick); a cache that is not "ok" holds nothing back. No other API call.
_MT_PRIORITY_LANE_PRS=""
_MT_PRIORITY_LANE_PREPARED=""
_MT_PRIORITY_LANE_HOLD=""
# When the active hold started (epoch; the starvation-cap origin).
_MT_PRIORITY_LANE_HOLD_SINCE=""
_MT_PRIORITY_LANE_DEFER_CSV=""
# Issue #10980: PRs already logged as MERGE_LEASE_PRIORITY source=linked_issue
# in this process (comma-separated), so the line prints once per PR.
_MT_LEASE_PRIORITY_LOGGED=""
_mt_priority_lane_on()
{
	declare -F _pr_priority_lane_enabled >/dev/null 2>&1 || return 1
	_pr_priority_lane_enabled || return 1
	[ "${MT_PRIORITY_LABELS_JSON:-[]}" != "[]" ]
}
_mt_priority_lane_prepare()
{
	local plp_rows="${1:-}" plp_num plp_head plp_rc plp_idx plp_repo plp_waiting="" plp_own_csv="" plp_linked plp_issue_ref
	local -a plp_nums=() plp_heads=()
	[ -z "${_MT_PRIORITY_LANE_PREPARED}" ] || return 0
	_mt_priority_lane_on || return 0
	plp_repo="$(printf '%s' "${MT_REPO}" | tr '[:upper:]' '[:lower:]')"
	[ -n "${plp_repo}" ] || return 0
	# Nothing waits for a lease: no grant decision, no read.
	printf '%s\n' "${plp_rows}" | jq -se --arg l "${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}" \
		'any(.[]; type == "object" and (.draft // false) == false and ([(.labels // [])[] | if type == "object" then .name else . end] | index($l) != null))' >/dev/null 2>&1 || return 0
	_MT_PRIORITY_LANE_PREPARED=1
	_MT_PRIORITY_LANE_PRS=""
	while read -r plp_num plp_head; do
		[[ "${plp_num:-}" =~ ^[1-9][0-9]*$ ]] || continue
		plp_nums+=("${plp_num}")
		plp_heads+=("${plp_head}")
	done < <(printf '%s\n' "${plp_rows}" | jq -r --arg repo "${plp_repo}" --arg p "${MT_PREFIX}" \
		--argjson wanted "${MT_PRIORITY_LABELS_JSON:-[]}" '
		select(type == "object" and (.draft // false) == false)
		| select(((.head_repo // "") | tostring | ascii_downcase) == $repo)
		| select((((.head // "") | tostring) as $h | $p != "" and ($h | startswith($p)) and (($h | ltrimstr($p)) | test("^[1-9][0-9]*$")))
			# Issue #11757: or a wanted label on the PR itself (verified below).
			or ([(.labels // [])[] | if type == "object" then .name else . end] as $pl_names
				| any($wanted[]; . as $pl_label | any($pl_names[]; . == $pl_label))))
		| "\(.number) \(.head)"' 2>/dev/null | head -n 100)
	[ "${#plp_nums[@]}" -gt 0 ] || return 0
	_mt_pr_meta_prefetch "${plp_nums[@]}"
	# Issue #10980: the waiting PRs (wait label in the rows already held; no
	# call), for the MERGE_LEASE_PRIORITY source=linked_issue log line.
	plp_waiting="$(printf '%s\n' "${plp_rows}" | jq -r --arg l "${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}" '
		select(type == "object" and (.draft // false) == false
			and ([(.labels // [])[] | if type == "object" then .name else . end] | index($l) != null))
		| .number | tostring | select(test("^[1-9][0-9]*$"))' 2>/dev/null | paste -sd, -)" || plp_waiting=""
	# Issue #11757: PRs that carry a wanted label themselves are already ranked
	# by _merge_lease_order_key; the source=linked_issue line is theirs only
	# when their `${MT_PREFIX}<M>` linked issue M also carries a wanted label
	# (checked on the cached metadata below, no call), as before #11757.
	plp_own_csv="$(printf '%s\n' "${plp_rows}" | jq -r --argjson wanted "${MT_PRIORITY_LABELS_JSON:-[]}" '
		select(type == "object")
		| select([(.labels // [])[] | if type == "object" then .name else . end] as $pl_names
			| any($wanted[]; . as $pl_label | any($pl_names[]; . == $pl_label)))
		| .number | tostring | select(test("^[1-9][0-9]*$"))' 2>/dev/null | paste -sd, -)" || plp_own_csv=""
	for plp_idx in "${!plp_nums[@]}"; do
		plp_rc=0
		_mt_pr_is_priority "${plp_nums[${plp_idx}]}" "${plp_heads[${plp_idx}]}" || plp_rc=$?
		if [ "${plp_rc}" -eq 0 ]; then
			_MT_PRIORITY_LANE_PRS="${_MT_PRIORITY_LANE_PRS:+${_MT_PRIORITY_LANE_PRS},}${plp_nums[${plp_idx}]}"
			plp_linked=1
			if printf ',%s,' "${plp_own_csv}" | grep -Fq ",${plp_nums[${plp_idx}]},"; then
				plp_linked=0
				plp_issue_ref="${plp_heads[${plp_idx}]#"${MT_PREFIX}"}"
				if [ -n "${MT_PREFIX}" ] && [ "${plp_issue_ref}" != "${plp_heads[${plp_idx}]}" ] \
					&& [[ "${plp_issue_ref}" =~ ^[1-9][0-9]*$ ]] \
					&& printf '%s' "${_MT_META_CACHE[${plp_nums[${plp_idx}]}]:-}" | jq -e --argjson m "${plp_issue_ref}" \
						--argjson wanted "${MT_PRIORITY_LABELS_JSON:-[]}" \
						'any((.closing // [])[]; .number == $m and any((.labels // [])[]; . as $l | any($wanted[]; . == $l)))' >/dev/null 2>&1; then
					plp_linked=1
				fi
			fi
			# Issue #10980: linked-issue priority already reaches the grant
			# through _MT_PRIORITY_LANE_PRS; log it once, no label write.
			if printf ',%s,' "${plp_waiting}" | grep -Fq ",${plp_nums[${plp_idx}]}," \
				&& [ "${plp_linked}" -eq 1 ] \
				&& ! printf ',%s,' "${_MT_LEASE_PRIORITY_LOGGED}" | grep -Fq ",${plp_nums[${plp_idx}]},"; then
				_MT_LEASE_PRIORITY_LOGGED="${_MT_LEASE_PRIORITY_LOGGED:+${_MT_LEASE_PRIORITY_LOGGED},}${plp_nums[${plp_idx}]}"
				_mt_log "MERGE_LEASE_PRIORITY pr=${plp_nums[${plp_idx}]} source=linked_issue outcome=already"
			fi
		fi
	done
	return 0
}
_mt_priority_lane_defer_for_base()
{
	local pld_rows="${1:-[]}" pld_rc=0 pld_now pld_wedged pld_cutoff=0 pld_hit pld_n pld_u
	_MT_PRIORITY_LANE_DEFER_CSV=""
	_mt_priority_lane_on || return 0
	[ -n "${_MT_PRIORITY_LANE_PRS}" ] || return 0
	declare -F _pr_priority_lane_pressure >/dev/null 2>&1 && declare -F _pr_priority_lane_decide >/dev/null 2>&1 || return 0
	[ -n "${PRIORITY_LANE_MAX_DEFER_S:-}" ] || _pr_priority_lane_settings
	[ "${PRIORITY_LANE_MAX_DEFER_S:-0}" -gt 0 ] 2>/dev/null || return 0
	if [ -z "${_MT_PRIORITY_LANE_HOLD}" ]; then
		if [ -z "${_MT_LEASE_RUNS_STATE}" ]; then
			_mt_inflight_review_branches >/dev/null || pld_rc=$?
			_mt_lease_runs_seed "${pld_rc}"
		fi
		_MT_PRIORITY_LANE_HOLD=false
		if [ "${_MT_LEASE_RUNS_STATE}" = "ok" ]; then
			pld_now="$(date -u +%s 2>/dev/null)" || pld_now=0
			[[ "${pld_now}" =~ ^[0-9]+$ ]] || pld_now=0
			pld_wedged="$(_merge_lease_wedged_queued_seconds 2>/dev/null)" || pld_wedged=0
			[[ "${pld_wedged}" =~ ^[0-9]+$ ]] || pld_wedged=0
			[ "${pld_wedged}" -gt 0 ] && [ "${pld_now}" -gt "${pld_wedged}" ] && pld_cutoff=$((pld_now - pld_wedged))
			pld_hit="$(_pr_priority_lane_pressure "${_MT_LEASE_RUNS_JSON}" "${_MT_PRIORITY_LANE_PRS}" "${pld_cutoff}" "${pld_now}" "${MT_DEFAULT_BRANCH}")"
			if [[ "${pld_hit}" =~ ^([1-9][0-9]*)\ ([0-9]+)(\ ([1-9][0-9]*))?$ ]]; then
				_MT_PRIORITY_LANE_HOLD=true
				_MT_PRIORITY_LANE_HOLD_SINCE="${BASH_REMATCH[4]}"
				_mt_log "PRIORITY_LANE_HOLD outcome=active pr=${BASH_REMATCH[1]} age_min=${BASH_REMATCH[2]} surface=lease"
			else
				_mt_log "PRIORITY_LANE_HOLD outcome=none surface=lease"
			fi
		else
			_mt_log "PRIORITY_LANE_HOLD outcome=read_failed surface=lease"
		fi
	fi
	[ "${_MT_PRIORITY_LANE_HOLD}" = "true" ] || return 0
	while read -r pld_n pld_u; do
		[[ "${pld_n:-}" =~ ^[1-9][0-9]*$ ]] || continue
		printf ',%s,' "${_MT_PRIORITY_LANE_PRS}" | grep -Fq ",${pld_n}," && continue
		if ! _pr_priority_lane_decide lease "${pld_n}" false true "${pld_u}" "" "${_MT_PRIORITY_LANE_HOLD_SINCE}"; then
			_MT_PRIORITY_LANE_DEFER_CSV="${_MT_PRIORITY_LANE_DEFER_CSV:+${_MT_PRIORITY_LANE_DEFER_CSV},}${pld_n}"
		fi
	done < <(jq -r --arg l "${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}" '.[]? | select(type == "object" and (.draft // false) == false)
		| select([(.labels // [])[] | if type == "object" then .name else . end] | index($l) != null)
		| "\(.number) \((.updated_at // "") | tostring | if test("^[0-9T:.Z-]+$") then . else "-" end)"' <<< "${pld_rows}" 2>/dev/null)
	return 0
}

# _mt_lease_pr_runs_active <pr> <head_sha> (issue #9983, G2/G3): whether a
# run that works on PR <pr> is queued or in progress and not wedged, from the
# active-run listing of _mt_inflight_review_branches (the `actions/runs?
# status=<s>` pages; see its header). A run counts when its status is
# in_progress, or queued/requested/pending/waiting and younger than
# _merge_lease_wedged_queued_seconds (a missing or malformed created_at
# counts), and it either runs on <head_sha> or is a `workflow_dispatch` run on
# the default branch titled `<workflow> [pr:<pr>]` (optionally followed by
# ` [<mode>]`), as the sweep's review dispatch is.
# Returns 0 active, 1 the listing is complete and has none, 2 unknown (a
# listing page failed, the default branch is unknown, a bad PR number or a
# failed filter; the caller keeps the holder, fail-open).
# API: one listing pass per tick (about 10 status reads plus the memoized
# `GET repos/<repo>`), cached in _MT_LEASE_RUNS_STATE / _MT_LEASE_RUNS_JSON,
# which _mt_merge_lease_tick resets unless _mt_release already seeded them
# from its own listing pass in this invocation (_MT_LEASE_RUNS_SEEDED=1, set
# only for an "ok" seed); none after the first call of a tick. A PR whose
# review that release pass just dispatched (_MT_LEASE_DISPATCHED_PRS, space-
# separated, set by _mt_release around its tick call only) returns 0 with no
# listing read: GitHub creates a dispatched run after the 204, so a listing
# taken right after it may not show the run yet. Runs in the caller's shell (not $(...)) so
# the cache persists. The listing's MERGE_TRAIN_RUNS_LISTING lines stay on
# stderr. An incomplete listing (non-zero return) caches "failed" (return 2).
_MT_LEASE_RUNS_STATE=""
_MT_LEASE_RUNS_JSON=""
_MT_LEASE_RUNS_SEEDED=""
_MT_LEASE_DISPATCHED_PRS=""
# _mt_lease_runs_seed <listing rc>: fills the lease cache from the
# _mt_inflight_review_branches call just made in this shell: "ok" with its raw
# runs only when it returned 0 with a JSON array, "failed" otherwise. No API.
_mt_lease_runs_seed()
{
	_MT_LEASE_RUNS_STATE="failed"
	_MT_LEASE_RUNS_JSON=""
	if [ "${1:-1}" = "0" ] && [ -n "${MT_INFLIGHT_RUNS_ALL_JSON}" ] \
		&& jq -e 'type == "array"' >/dev/null 2>&1 <<< "${MT_INFLIGHT_RUNS_ALL_JSON}"; then
		_MT_LEASE_RUNS_JSON="${MT_INFLIGHT_RUNS_ALL_JSON}"
		_MT_LEASE_RUNS_STATE="ok"
	fi
	return 0
}
_mt_lease_pr_runs_active()
{
	local lra_pr="${1:-}" lra_head="${2:-}" lra_now lra_wedged lra_hit lra_rc=0
	[[ "${lra_pr}" =~ ^[1-9][0-9]*$ ]] || return 2
	# Its `[pr:<n>]` review was dispatched by this release pass (#9983).
	case " ${_MT_LEASE_DISPATCHED_PRS:-} " in
		*" ${lra_pr} "*) return 0 ;;
	esac
	[[ "${lra_head}" =~ ^[0-9a-f]{40}$ ]] || lra_head=""
	declare -F _merge_lease_wedged_queued_seconds >/dev/null 2>&1 || return 2
	if [ -z "${_MT_LEASE_RUNS_STATE}" ]; then
		_mt_inflight_review_branches >/dev/null || lra_rc=$?
		_mt_lease_runs_seed "${lra_rc}"
	fi
	[ "${_MT_LEASE_RUNS_STATE}" = "ok" ] && [ -n "${MT_DEFAULT_BRANCH}" ] || return 2
	lra_now="$(date -u +%s 2>/dev/null)" || lra_now=0
	[[ "${lra_now}" =~ ^[0-9]+$ ]] || lra_now=0
	lra_wedged="$(_merge_lease_wedged_queued_seconds 2>/dev/null)" || lra_wedged=0
	[[ "${lra_wedged}" =~ ^[0-9]+$ ]] || lra_wedged=0
	lra_hit="$(printf '%s' "${_MT_LEASE_RUNS_JSON}" | jq -r --arg pr "${lra_pr}" --arg hs "${lra_head}" --arg db "${MT_DEFAULT_BRANCH}" \
		--argjson now "${lra_now}" --argjson wedged_s "${lra_wedged}" '
		def lra_queued: (.status // "") as $s | $s == "queued" or $s == "requested" or $s == "pending" or $s == "waiting";
		def lra_wedged:
			$wedged_s > 0 and $now > 0 and lra_queued
			and (.created_at
				| if type == "string" and test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\\.[0-9]+)?Z$")
					then ((sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601) <= ($now - $wedged_s))
					else false
					end);
		any(.[]?; type == "object"
			and ((.status // "") == "in_progress" or lra_queued)
			and (lra_wedged | not)
			and (($hs != "" and (.head_sha // "") == $hs)
				or ((.event // "") == "workflow_dispatch" and (.head_branch // "") == $db
					and ((.display_title // "") | type == "string" and test("^.+ \\[pr:" + $pr + "\\]( \\[[a-z0-9-]+\\])?$")))))' 2>/dev/null)" || lra_hit=""
	case "${lra_hit}" in
		true) return 0 ;;
		false) return 1 ;;
	esac
	return 2
}

# Merge-train idle probe (issue #11106, GH_PAT budget). Decides, before the
# lease tick, whether the tick has anything to do. Returns 0 to skip the tick,
# 1 to run it. Any doubt runs the tick (fail open to today's behaviour).
#   1. MERGE_TRAIN_IDLE_SKIP_ENABLED false|0|no|off: run, reason=disabled.
#   2. Library missing or MERGE_LEASE_ENABLED off: run, reason=lease_off (the
#      tick returns at once on its own; the probe makes no call).
#   3. An open PR in $1 (the listing _mt_release already read) carries
#      MERGE_LEASE_WAIT_LABEL, MT_LABEL or FINAL_CI_MERGE_PENDING_LABEL: run,
#      reason=waiters (no API call).
#   4. One `git/matching-refs` read (the tick's own first read; the listing is
#      kept in _MT_LEASE_REFS_SEED so a tick that runs reuses it). Failure or a
#      non-array: run, reason=probe_failed. No refs: skip, reason=no_refs.
#   5. Every ref SHA must be 40 lowercase hex, else run, reason=probe_failed.
#   6. The record commit messages are read with batched GraphQL (at most 50
#      aliases per query; only validated SHAs are interpolated, owner and name
#      are GraphQL variables). A missing alias or failed call: run,
#      reason=probe_failed.
#   7. A record is held when its first line is not `merge-lease v1`, when it
#      has a `state=held` line and a `pr=<n>` line, or when it has any
#      `holder=` line (conservative superset of _merge_lease_read in
#      scripts/pr_checks_lib.sh). Any held record: run, reason=held.
#   8. Otherwise skip, reason=all_released.
# Why skipping is safe: a released record with no labelled waiter gives the
# tick nothing to free or grant (_merge_lease_queue_first considers only
# MERGE_LEASE_WAIT_LABEL waiters), so the tick would only read and log.
# API calls (§14): at most 1 REST read plus ceil(refs / 50) GraphQL reads, in
# place of the tick's 1 + 1 per lease ref REST reads (each lease read is seeded
# from the listing, so it is 1 commit read) on an idle pass.
# Log: MERGE_TRAIN_IDLE_PROBE outcome=skip|run reason=<token> refs=<n|unknown>
_mt_lease_idle_probe()
{
	local probe_prs_json="${1:-}" probe_switch="${MERGE_TRAIN_IDLE_SKIP_ENABLED:-true}" probe_prefix probe_refs_json=""
	local probe_n=0 probe_sha probe_owner probe_name probe_query probe_resp probe_verdict probe_k
	local -a probe_shas=()
	local probe_i probe_start
	_MT_LEASE_REFS_SEED=""
	case "${probe_switch,,}" in
		false|0|no|off)
			_mt_log "MERGE_TRAIN_IDLE_PROBE outcome=run reason=disabled refs=unknown"
			return 1
			;;
	esac
	if [ "${MT_PR_CHECKS_LIB_LOADED}" != "true" ] || ! declare -F _merge_lease_enabled >/dev/null 2>&1 || ! _merge_lease_enabled; then
		_mt_log "MERGE_TRAIN_IDLE_PROBE outcome=run reason=lease_off refs=unknown"
		return 1
	fi
	if ! printf '%s\n' "${probe_prs_json}" | jq -se --arg w "${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}" --arg q "${MT_LABEL}" \
		--arg p "${FINAL_CI_MERGE_PENDING_LABEL:-ai:final-ci-merge-pending}" \
		'[ .[] | select(type == "object") | (.labels // [])[] | if type == "object" then .name else . end
		| select(. == $w or . == $q or . == $p) ] | length == 0' >/dev/null 2>&1; then
		_mt_log "MERGE_TRAIN_IDLE_PROBE outcome=run reason=waiters refs=unknown"
		return 1
	fi
	probe_prefix="$(_merge_lease_ref_name "")"
	if ! probe_refs_json="$(gh_retry _safe_gh_jq "repos/${MT_REPO}/git/matching-refs/${probe_prefix%/}" 2>/dev/null)" \
		|| ! jq -e 'type == "array"' >/dev/null 2>&1 <<< "${probe_refs_json}"; then
		_mt_log "MERGE_TRAIN_IDLE_PROBE outcome=run reason=probe_failed refs=unknown"
		return 1
	fi
	_MT_LEASE_REFS_SEED="${probe_refs_json}"
	while IFS= read -r probe_sha; do
		if ! [[ "${probe_sha}" =~ ^[0-9a-f]{40}$ ]]; then
			_mt_log "MERGE_TRAIN_IDLE_PROBE outcome=run reason=probe_failed refs=unknown"
			return 1
		fi
		probe_shas+=("${probe_sha}")
	done < <(jq -r '.[] | if type == "object" then (.object.sha // "" | tostring) else "" end' <<< "${probe_refs_json}" 2>/dev/null)
	probe_n="${#probe_shas[@]}"
	if [ "$(jq -r 'length' <<< "${probe_refs_json}" 2>/dev/null)" != "${probe_n}" ]; then
		_mt_log "MERGE_TRAIN_IDLE_PROBE outcome=run reason=probe_failed refs=unknown"
		return 1
	fi
	if [ "${probe_n}" -eq 0 ]; then
		_mt_log "MERGE_TRAIN_IDLE_PROBE outcome=skip reason=no_refs refs=0"
		return 0
	fi
	probe_owner="${MT_REPO%%/*}"
	probe_name="${MT_REPO#*/}"
	if ! [[ "${probe_owner}" =~ ^[A-Za-z0-9_.-]+$ ]] || ! [[ "${probe_name}" =~ ^[A-Za-z0-9_.-]+$ ]]; then
		_mt_log "MERGE_TRAIN_IDLE_PROBE outcome=run reason=probe_failed refs=${probe_n}"
		return 1
	fi
	probe_start=0
	while [ "${probe_start}" -lt "${probe_n}" ]; do
		probe_query='query($o:String!,$n:String!){repository(owner:$o,name:$n){'
		probe_k=0
		probe_i="${probe_start}"
		while [ "${probe_i}" -lt "${probe_n}" ] && [ "${probe_k}" -lt 50 ]; do
			probe_query="${probe_query}r${probe_k}:object(oid:\"${probe_shas[${probe_i}]}\"){... on Commit{message}} "
			probe_k=$((probe_k + 1))
			probe_i=$((probe_i + 1))
		done
		probe_query="${probe_query}}}"
		if ! probe_resp="$(gh_retry gh api graphql -f query="${probe_query}" -f o="${probe_owner}" -f n="${probe_name}" 2>/dev/null)"; then
			_mt_log "MERGE_TRAIN_IDLE_PROBE outcome=run reason=probe_failed refs=${probe_n}"
			return 1
		fi
		probe_verdict="$(jq -r --argjson k "${probe_k}" '
			(.data.repository // null) as $r
			| if ($r | type) != "object" then "fail"
			else [ range(0; $k) | "r\(.)" as $a | $r[$a]
				| if type == "object" and (.message | type) == "string" then .message else null end ] as $m
			| if any($m[]; . == null) then "fail"
			elif any($m[]; split("\n") as $l
				| ($l[0] != "merge-lease v1")
				or (any($l[]; startswith("state=held")) and any($l[]; test("^pr=[1-9][0-9]*$")))
				or any($l[]; startswith("holder="))) then "held"
			else "released" end end' <<< "${probe_resp}" 2>/dev/null)" || probe_verdict="fail"
		case "${probe_verdict}" in
			released) ;;
			held)
				_mt_log "MERGE_TRAIN_IDLE_PROBE outcome=run reason=held refs=${probe_n}"
				return 1
				;;
			*)
				_mt_log "MERGE_TRAIN_IDLE_PROBE outcome=run reason=probe_failed refs=${probe_n}"
				return 1
				;;
		esac
		probe_start="${probe_i}"
	done
	_mt_log "MERGE_TRAIN_IDLE_PROBE outcome=skip reason=all_released refs=${probe_n}"
	return 0
}

# Merge-lease tick (scripts/pr_checks_lib.sh "Merge lease"). For each lease
# ref (one `git/matching-refs` call), frees a held lease whose holder is no
# longer open (from the open-PR list this pass already read) or whose expiry
# passed, then reserves a free lease for the first waiter in queue order
# (priority label, then lowest PR number), removes that waiter's
# MERGE_LEASE_WAIT_LABEL and re-dispatches its review. The reservation makes
# the waiter the holder, so its merge path updates the branch at once.
#
# Input: $1 the _mt_list_open_prs output (one JSON object per line), $2 the
# base filter ("" = every base).
# A base with a labelled waiter and no lease ref yet is visited too, as a free
# lease (_mt_merge_lease_recordless_bases): its first visit costs 1 per-base
# matching-refs read plus the create of an empty released record (1 base-tip
# read + 1 commit POST + 1 ref POST); later ticks list the ref like any other.
# API calls: 1 matching-refs read (none when the idle probe seeded the
# listing, _MT_LEASE_REFS_SEED); per lease ref 1 commit read, because the
# listing's `object.sha` seeds _merge_lease_read (_MERGE_LEASE_READ_SEED_SHA);
# a ref the listing lacks, or one with an invalid SHA, falls back to the
# per-base matching-refs read; a release write is 1 commit POST + 1 ref PATCH; a grant adds 1 paginated files read,
# the write, 1 label DELETE and 1 workflow dispatch. No call when the library
# is unavailable or MERGE_LEASE_ENABLED is off.
# Fail-open: every failure logs and returns 0; a lease left held expires
# after MERGE_LEASE_TTL_MINUTES.
# Log: MERGE_LEASE pr=<n> base=<ref> mode=tick outcome=held|released|granted|
# no_waiter|write_failed|lost_race reason=<token>
# Phase 1 (Refs #9781): `outcome=released` lines end with
# ` held_s=<s|-> merged=true|false` and `outcome=granted` lines with
# ` queue_len=<eligible waiters>` (before ` holders=<n>` in the multi-holder
# tick; omitted when the staged library predates _merge_lease_queue_order).
# After each lease ref's decision one MERGE_LEASE_QUEUE line follows
# (_mt_merge_lease_queue_log); none after a record read failure.
# Metrics: one MERGE_LEASE_METRIC mode=tick line after each of those (and
# event=unavailable after the two read warnings), with hold_s from the record
# already read and waiters counted from $1. No extra API call.
# Phase 2 (merge-lease-parallel, Refs #9781; MERGE_LEASE_REVOKE_ENABLED,
# default true, and only when the staged library has _merge_lease_pr_eligible):
# - Revocation: a held, unexpired holder found in $1 is released when
#   _merge_lease_pr_eligible says it can no longer merge
#   (reason=revoked_draft|revoked_skip_ai|revoked_hold_label|
#   revoked_no_head_gate|revoked_final_ci_failed; revoked_hold_label when it
#   carries a MERGE_LEASE_HOLD_LABELS label, Refs #9969), or when MERGE_LEASE_IDLE_MINUTES (default 180)
#   have passed since the record's updated=/acquired= and no CI run or
#   required check is running on its head (reason=revoked_idle). A holder
#   missing from $1 keeps today's closed-check only. Issue #11263: a holder
#   whose required checks are green on its head, or with a run that completed
#   since updated=/acquired= or within the idle time of now, is never
#   revoked_idle (see G2 below).
# - Skip list: an expired or revoked holder is added to the record as
#   `skip=<pr>:<head>` (the release write); entries whose PR is no longer open
#   on the base with that head are pruned from $1 (no API call). A labelled
#   waiter held back by an entry logs outcome=skipped
#   reason=skip_head_unchanged and keeps its label. The tick never grants it
#   on that head (D4); when the queue holds no other waiter, the skip-held
#   waiters are unlabelled instead, so the sweep dispatches them again and the
#   update-mode gate decides (its lone-caller rule), and no labelled waiter is
#   stranded.
# - Grant-time eligibility: up to 10 candidates per base per tick, in queue
#   order; an ineligible one is unlabelled and logs outcome=skipped
#   reason=draft|skip_ai|hold_label|no_head_gate|final_ci_failed
#   (event=skipped). When
#   none is left after a skip: outcome=no_waiter reason=no_eligible_waiter.
# API budget (§14): draft, title, labels and head come from the open-PR
# listing $1 already read (no call). Per evaluated PR (the holder, and grant
# candidates up to the first eligible one; draft, `[skip ai]` and a hold
# label cost nothing): 1
# commit-statuses read plus the required-checks reads of
# _pr_wait_for_required_checks (0-minute budget, no dispatch), and for the
# idle test at most one `actions/runs` read when those did not read the runs.
# Plus one cached `GET user` per tick. No dedicated endpoint exists for
# "can this PR merge"; these are the reads _mt_final_ci_merge_resume already
# uses for the same question. Every read failure is eligible (fail-open).
# Phase 5 (merge-lease-parallel, Refs #9781): when the staged library has the
# multi-holder helpers (tick_p5_lib) and MERGE_LEASE_MAX_HOLDERS > 1 or the
# record lists 2+ live holders, the base is handled by
# _mt_merge_lease_tick_multi (below); otherwise the block here runs unchanged.
# Issue #9983 (holders kept while their runs are queued):
# - G1: a holder past the head-gate grace with a review or CI run queued or
#   in progress on its head (not wedged) stays eligible
#   (_merge_lease_pr_eligible reads the head runs once). With none there, the
#   cached listing (_mt_lease_pr_runs_active) is checked before revoking with
#   revoked_no_head_gate: the `[pr:<n>]` review dispatch runs on the default
#   branch. Active keeps it (holder_runs_active); unknown keeps it.
# - G2: past MERGE_LEASE_IDLE_MINUTES with no run on its head, the holder is
#   revoked_idle only when the active-run listing (_mt_lease_pr_runs_active,
#   one listing pass per tick, cached for every base and holder) has no live
#   run on its head and no `<workflow> [pr:<n>]` dispatch run for it; an
#   unreadable listing keeps it (fail-open).
#   Issue #11263: before that, a holder whose required checks are green on
#   its head (MERGE_LEASE_REQUIRED_CHECKS_GREEN: confirmed pipeline head-gate,
#   wait outcome ok with at least one check-run, no live run, named CI check
#   success) is kept with `outcome=held reason=holder_final_ci_green` and left
#   to merge-resume; and a run on its head that completed after the record's
#   updated=/acquired=, or within MERGE_LEASE_IDLE_MINUTES of now, counts as
#   activity (`reason=holder_recent_run_completed`). Runs that concluded
#   cancelled, skipped or startup_failure do not count. Both come from reads
#   already made (the `actions/runs?head_sha=` listing and the required-checks
#   reads); no API call is added. The TTL and the maximum hold still end every
#   hold. An older staged library leaves both unset: today's behaviour.
# - Issue #11419: a holder whose full final-CI run failed at attempt 1 on an
#   infrastructure verdict (_merge_lease_final_ci_infra_rerun_hold in the
#   staged library; MERGE_LEASE_INFRA_RERUN_HOLD_ENABLED, default true) is
#   not revoked_final_ci_failed but kept with `outcome=held
#   reason=final_ci_infra_rerun` while the sweep's one re-run is pending or
#   running (bounded by MERGE_LEASE_IDLE_MINUTES from the failed run's
#   updated_at, plus the TTL and maximum hold). A failed attempt 2, a test
#   failure or any unclear read revokes as before. Budget: one classify-run
#   call on that path only (see the helper); an older library: today's
#   behaviour.
# - G3: a queued run at least ZOMBIE_RUN_MAX_QUEUED_HOURS old (default 24)
#   is wedged and never counts.
# - G4: a holder kept because a live run was found logs `outcome=held
#   reason=holder_runs_active` (and the held metric uses that reason); the
#   TTL and the maximum hold still end every hold.
# - G6: a release with merged=false writes `skip=<pr>:<head>:<reason>` (the
#   reason is the release reason); `skip=<pr>:<head>` stays valid input. Only
#   written when the staged library has _merge_lease_skips_hard (an older
#   library would drop three-field entries).
# - G5: an entry with no reason or reason revoked_no_head_gate is "soft": its
#   waiter is not passed over but reached as a grant candidate, and the
#   candidate's existing eligibility read (pipeline head-gate success on the
#   head) decides; if it is still ineligible it keeps its label and logs
#   outcome=skipped reason=skip_head_unchanged, as a hard entry does.
# API budget (#9983): at most one `actions/runs?head_sha=` read per holder
# per tick (only after the grace, or for the idle test when no read was made)
# and at most one listing pass per tick (only for a holder past the grace or
# the idle time with no live run on its head; none when _mt_release already
# seeded the cache from its own listing; a holder whose review that pass
# dispatched counts as active with no listing read). G5 adds no
# call: it reuses the candidate's statuses read inside the 10-candidate cap,
# and grants a soft
# entry's waiter only on a confirmed success (MERGE_LEASE_GATE_CONFIRMED).
# Issue #10044 (un-park expired and idle holders once per head):
# - G1: skip entries with reason expired or revoked_idle are soft too (the
#   staged library's _merge_lease_skip_reason_is_soft), so a holder whose
#   hold ran out waiting for runners takes its queue place again once its
#   head-gate passes on the skip head.
# - G2: the grant write keeps the new holder's own entry on its head as
#   `<reason>_unparked` (hard; _merge_lease_skip_block), and a release of
#   that head for expired, revoked_idle or revoked_no_head_gate writes the
#   `_unparked` token (the last stays soft and is kept as the marker on the
#   next grant, so a head-gate failure cannot reset the budget)
#   (_merge_lease_skip_release_token), so each head is un-parked at most
#   once. A head change prunes the entry as before.
# - G3: such a grant logs outcome=unparked
#   reason=head_gate_passed_after_<expired|revoked_idle> before the granted
#   line. No metric event.
# - G4: every other reason keeps the hard rule.
# `_unparked` tokens are written only when the staged library has both
# helpers (tick_unpark_lib). No API call is added: the un-park reuses the
# candidate's statuses read.
# Issue #11224 (green un-park after the cap, Refs #11209): an
# `expired_unparked` / `revoked_idle_unparked` entry of a PR that held no row
# in the record as read, parked for 2 x MERGE_LEASE_MAX_HOLD_MINUTES
# (_merge_lease_green_unpark_due), is left out of the hard queue filter and
# reached as a candidate. It is granted only when eligible with a confirmed
# head-gate success and a newest `ci/final` success in the same statuses read
# (_merge_lease_green_unpark_confirmed); the token is spent first
# (`unparked_green_spent`, hard for good on that head) and the grant logs
# outcome=unparked reason=green_after_cap before the granted line. Otherwise
# it stays skip-held with its label, and it is never the ready fallback. The
# rotation probe still gets the unfiltered hard list. Needs the staged helpers
# and MERGE_LEASE_GREEN_UNPARK_ENABLED not `false` (tick_green_lib). No API
# call is added: a due waiter uses its candidate statuses read in the cap.
# Issue #12846 (merge on hold; extends the #11331 merge on grant): a kept
# holder whose eligibility call this tick set MERGE_LEASE_REQUIRED_CHECKS_GREEN
# with a head_gate gate, no infra re-run hold and no live CI gets
# _mt_merge_lease_grant_merge (the merge-on-grant gates, switches and head
# binding, unchanged) after its `outcome=held` line, which is kept as is. Logs
# `outcome=merged_on_hold reason=head_approved_green method=<m> head=<sha>` or
# `outcome=merge_on_hold_skipped reason=<token>` (the merge-on-grant tokens,
# plus merge_controller_owns when the merge controller owns the PR: no merge
# call). API: none while CI runs (the flag comes from reads already made);
# for a green holder, the merge-on-grant gate reads and merge call. A closed
# holder is released as holder_closed on the next tick, as before.
_mt_merge_lease_tick()
{
	local tick_prs_json="$1" tick_base_filter="$2"
	local tick_read_seed_sha=""
	local tick_refs_json tick_prefix tick_ref tick_base tick_rc tick_reason tick_base_prs tick_first tick_first_head tick_paths
	# Metrics (MERGE_LEASE_METRIC, observability only): skipped when the staged
	# library predates _merge_lease_metric; never change a decision below.
	local tick_metric_ok=0 tick_waiters="" tick_grant_ts=""
	declare -F _merge_lease_metric >/dev/null 2>&1 && tick_metric_ok=1
	# Phase 2 state (see the header). tick_p2_lib: the staged library has the
	# Phase 2 helpers; tick_p2: on for this base.
	local tick_p2_lib=0 tick_p2=0 tick_login="" tick_login_tried=0 tick_open_heads tick_holder_row tick_holder_head tick_holder_title
	local tick_holder_draft tick_since tick_idle_s tick_ci_active tick_skip_head tick_excluded tick_skipped_any tick_cand_n tick_skip_pr
	local tick_first_row tick_skip_why tick_skip_held tick_queue_skips tick_skip_held_prs tick_queue_empty
	# Priority lane (issue #10048): waiters held back this tick, and whether
	# the queue was empty only because of them.
	local tick_lane_exclude tick_priority_deferred tick_scan_gone="" tick_starve_d4=""
	# Hold labels (Refs #9969): newline-separated label names from the listing.
	local tick_holder_labels="" tick_first_labels=""
	# Issue #12846: this tick's eligibility call read the holder's head as
	# approved and green (merge on hold; see the header).
	local tick_mh_green=0
	# Issue #9987: the gate the granted waiter's eligibility rested on
	# (MERGE_LEASE_ELIGIBLE_GATE); judge_decision routes the grant to the judge.
	local tick_first_gate="" tick_gate_field="" tick_dispatch_fn=""
	# Issue #9983: the held reason, three-field skip entries (tick_skip3), and
	# whether the candidate has a soft skip entry on its head.
	local tick_held_why="holder_open" tick_skip3=0 tick_first_soft=0 tick_cand_head="" tick_runs_rc=0
	# Issue #11263: newest completed run on the holder's head, and now, for the idle test.
	local tick_last_done=0 tick_idle_now=0
	# Issue #10241 (G4): waiters whose `ai/issue-<n>` source issue is closed as not planned.
	local tick_not_planned=""
	declare -F _merge_lease_skips_hard >/dev/null 2>&1 && declare -F _merge_lease_skips_soft >/dev/null 2>&1 && tick_skip3=1
	# Issue #10044: the staged library un-parks expired/revoked_idle entries
	# once per head (tick_unpark_lib), and the candidate's un-parked reason.
	local tick_unpark_lib=0 tick_unpark_why="" tick_rel_token=""
	[ "${tick_skip3}" = 1 ] && declare -F _merge_lease_skip_release_token >/dev/null 2>&1 \
		&& declare -F _merge_lease_skip_reason_is_soft >/dev/null 2>&1 && tick_unpark_lib=1
	# Issue #11224: green un-park after the cap (see the header).
	local tick_green_lib=0 tick_green_due="" tick_green_kept="" tick_read_holder_prs="" tick_hard_skips_all=""
	local tick_first_green=0 tick_first_green_ok=1 tick_green_wait=0
	local tick_first_cxl=false
	# Issue #11787: final-CI-failed entries whose head went green (see the header).
	local tick_fci_lib=0 tick_fci_due="" tick_fci_kept="" tick_first_fci_green=0
	if [ "${tick_unpark_lib}" = 1 ] && declare -F _merge_lease_green_unpark_due >/dev/null 2>&1 \
		&& declare -F _merge_lease_green_unpark_confirmed >/dev/null 2>&1 \
		&& declare -F _merge_lease_green_unpark_spend >/dev/null 2>&1 \
		&& declare -F _merge_lease_green_unpark_enabled >/dev/null 2>&1 && _merge_lease_green_unpark_enabled; then
		tick_green_lib=1
		declare -F _merge_lease_final_ci_green_due >/dev/null 2>&1 && tick_fci_lib=1
	fi
	# Issue #10098 (ready-first grant, conflict release): on only when the
	# staged library has the helpers and the switch is not `false`.
	local tick_ready_on=0 tick_conflict_on=0 tick_free_at_read=0 tick_fb_pr="" tick_fb_gate="" tick_fb_unpark=""
	local tick_fci_dispatched=0 tick_grant_reason="" tick_fb_idle=0 tick_conflict_prs=""
	# Issue #11420: hand not-ready waiters back (tick_nr_on), per-base count.
	local tick_nr_on=0 tick_nr_class="" tick_nr_keep=1 tick_not_ready_n=0
	if [ "${tick_skip3}" = 1 ] && declare -F _merge_lease_pr_ready >/dev/null 2>&1 \
		&& declare -F _merge_lease_ready_grant_enabled >/dev/null 2>&1 && _merge_lease_ready_grant_enabled; then
		tick_ready_on=1
	fi
	if [ "${tick_ready_on}" = 1 ] && declare -F _merge_lease_not_ready_class >/dev/null 2>&1 \
		&& declare -F _merge_lease_queue_ready_only_enabled >/dev/null 2>&1 && _merge_lease_queue_ready_only_enabled; then
		tick_nr_on=1
	fi
	if [ "${tick_skip3}" = 1 ] && declare -F _merge_lease_pr_ready >/dev/null 2>&1 \
		&& declare -F _merge_lease_conflict_release_enabled >/dev/null 2>&1 && _merge_lease_conflict_release_enabled \
		&& declare -F _merge_lease_label_conflict_released >/dev/null 2>&1; then
		tick_conflict_on=1
	fi
	# Readiness results of this tick (_mt_merge_lease_pr_ready_cached), so the
	# conflict-release waiter scan and the grant loop read pulls/<pr> once per
	# waiter head.
	_MT_LEASE_READY_CACHE=""
	# One active-run listing pass per tick (_mt_lease_pr_runs_active); the
	# release pass's listing, when it seeded the cache, is that pass.
	if [ "${_MT_LEASE_RUNS_SEEDED:-}" != "1" ]; then
		_MT_LEASE_RUNS_STATE=""
		_MT_LEASE_RUNS_JSON=""
	fi
	_MT_LEASE_RUNS_SEEDED=""
	# merged=true|false on the released metric (plan K1, wasted-hold share).
	local tick_merged="false" tick_holder_state=""
	local tick_max_candidates=10
	# Phase 1 queue fields (queue_len=, held_s=, MERGE_LEASE_QUEUE).
	local tick_queue_ok=0 tick_queue_len_field="" tick_q_gone="" tick_rel_held=""
	local tick_rel_pr=""
	declare -F _merge_lease_queue_order >/dev/null 2>&1 && tick_queue_ok=1
	# Phase 5: tick_p5_lib, the staged library has the multi-holder helpers.
	local tick_p5_lib=0 tick_max_holders=1
	if declare -F _merge_lease_max_holders >/dev/null 2>&1 && declare -F _merge_lease_write_holders >/dev/null 2>&1 \
		&& declare -F _merge_lease_rows_without >/dev/null 2>&1; then
		tick_p5_lib=1
	fi
	if declare -F _merge_lease_pr_eligible >/dev/null 2>&1 && declare -F _merge_lease_revoke_enabled >/dev/null 2>&1 \
		&& declare -F _merge_lease_idle_seconds >/dev/null 2>&1; then
		tick_p2_lib=1
	fi
	[ "${MT_PR_CHECKS_LIB_LOADED}" = "true" ] || return 0
	_merge_lease_enabled || return 0
	[ "${tick_p5_lib}" = 1 ] && tick_max_holders="$(_merge_lease_max_holders)"
	tick_prefix="$(_merge_lease_ref_name "")"
	tick_refs_json=""
	if [ -n "${_MT_LEASE_REFS_SEED:-}" ]; then
		# Issue #11106: this pass's idle probe already read the listing.
		tick_refs_json="${_MT_LEASE_REFS_SEED}"
		_MT_LEASE_REFS_SEED=""
	elif ! tick_refs_json="$(gh_retry _safe_gh_jq "repos/${MT_REPO}/git/matching-refs/${tick_prefix%/}" 2>/dev/null)"; then
		tick_refs_json=""
	fi
	if ! jq -e 'type == "array"' >/dev/null 2>&1 <<< "${tick_refs_json}"; then
		_mt_warn "MERGE_LEASE mode=tick outcome=unavailable reason=refs_list_failed (no lease freed or granted this tick)"
		[ "${tick_metric_ok}" = 1 ] && _merge_lease_metric unavailable "" "" tick refs_list_failed "" "" "" || true
		return 0
	fi
	while IFS= read -r tick_ref; do
		[ -n "${tick_ref}" ] || continue
		tick_base="${tick_ref#refs/"${tick_prefix}"}"
		_merge_lease_valid_base "${tick_base}" || continue
		if [ -n "${tick_base_filter}" ] && [ "${tick_base}" != "${tick_base_filter}" ]; then
			continue
		fi
		tick_rc=0
		# Seed the read with this ref's SHA from the listing above (exact
		# `.ref` match: matching-refs matches by prefix, `release` vs
		# `release/x`), so it costs 1 commit read instead of 2 calls. Safe
		# against a stale seed (the ref moved after this tick's listing or the
		# idle probe's _MT_LEASE_REFS_SEED): _merge_lease_cas_commit commits each
		# write as a child of MERGE_LEASE_SHA (`parents[]`) and moves the ref
		# with `PATCH ... -F force=false`, so the write fails closed; its
		# unseeded re-read returns 3 (lost_race) and never overwrites a newer
		# record. The holder re-dispatch writes its marker by that CAS before it
		# dispatches, and a grant writes the record before its unlabel and
		# dispatch, so neither acts on a stale record. Read-only decisions use a
		# record no older than the listing: the same exposure an unseeded read
		# has to a concurrent writer, corrected by the next tick.
		tick_read_seed_sha="$(jq -r --arg r "refs/${tick_prefix}${tick_base}" '[ .[] | select(type == "object" and .ref == $r) | .object.sha // empty ][0] // ""' <<< "${tick_refs_json}" 2>/dev/null)" || tick_read_seed_sha=""
		_MERGE_LEASE_READ_SEED_SHA="${tick_read_seed_sha}"
		_merge_lease_read "${tick_base}" || tick_rc=$?
		# A staged library older than the seed does not consume it; clear it.
		_MERGE_LEASE_READ_SEED_SHA=""
		# No record yet (a base from _mt_merge_lease_recordless_bases): a free
		# lease. Seed an empty released record through the create path a first
		# acquire uses (as _merge_lease_release_hold_holder does), so its
		# `updated=` persists: ready_fallback never takes a missing record for a
		# long-idle one, yet counts idle time from this first visit instead of
		# never (a waiter whose ci/final stays pending would otherwise wait for
		# good), and later ticks reach the base through the listing. A lost
		# create race (3) leaves the competitor's record, re-read, in the
		# globals. A failed write (1) takes the read_failed path below; the next
		# tick retries.
		if [ "${tick_rc}" -eq 2 ]; then
			tick_rc=0
			_merge_lease_write "${tick_base}" released "" "" "" || tick_rc=$?
			if [ "${tick_rc}" -eq 0 ]; then
				MERGE_LEASE_UPDATED="$(date -u +%s)"
				_mt_log "MERGE_LEASE base=${tick_base} mode=tick outcome=seeded reason=recordless_waiter"
			elif [ "${tick_rc}" -eq 3 ]; then
				tick_rc=0
			fi
		fi
		if [ "${tick_rc}" -ne 0 ]; then
			_mt_warn "MERGE_LEASE base=${tick_base} mode=tick outcome=unavailable reason=read_failed"
			[ "${tick_metric_ok}" = 1 ] && _merge_lease_metric unavailable "${tick_base}" "" tick read_failed "" "" "" || true
			continue
		fi
		# Issue #11224: the PRs holding a row in the record as read; only they
		# are excluded from the green un-park (a release below never makes the
		# head it released due in the same tick).
		tick_read_holder_prs=""
		tick_green_due=""
		tick_fci_due=""
		tick_green_wait=0
		if [ "${tick_green_lib}" = 1 ]; then
			[ "${MERGE_LEASE_STATE:-}" != "held" ] || tick_read_holder_prs="${MERGE_LEASE_PR:-}"
			tick_read_holder_prs="${tick_read_holder_prs} $(printf '%s\n' "${MERGE_LEASE_HOLDER_ALL_ROWS:-}" | awk 'NF { print $1 }' | tr '\n' ' ')"
		fi
		# Issue #10098: per-base ready-first state; ready_fallback needs a slot
		# that was already free when the record was read.
		tick_free_at_read=0
		[ "${MERGE_LEASE_STATE:-}" = "held" ] || tick_free_at_read=1
		tick_fb_pr=""
		tick_fb_gate=""
		tick_fb_unpark=""
		tick_fci_dispatched=0
		tick_not_ready_n=0
		tick_grant_reason=""
		# Waiters for this base, from the open-PR list already read (no API call).
		tick_waiters=""
		if [ "${tick_metric_ok}" = 1 ]; then
			tick_waiters="$(printf '%s\n' "${tick_prs_json}" | jq -s --arg b "${tick_base}" --arg l "${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}" \
				'[ .[] | select(type == "object" and .base == $b and (.draft // false) == false)
				| select([ (.labels // [])[] | if type == "object" then .name else . end ] | index($l) != null) ] | length' 2>/dev/null)" || tick_waiters=""
		fi
		tick_p2=0
		if [ "${tick_p2_lib}" = 1 ] && _merge_lease_revoke_enabled; then
			tick_p2=1
			if [ "${tick_login_tried}" = 0 ]; then
				# Once per tick; a failure leaves the login empty (fail-open:
				# only the draft and `[skip ai]` checks apply).
				tick_login_tried=1
				if _mt_resolve_automation_login; then
					tick_login="${MT_AUTOMATION_LOGIN}"
				else
					_mt_warn "MERGE_LEASE mode=tick outcome=unavailable reason=login_unavailable (eligibility fails open this tick)"
				fi
			fi
			# Prune skip entries whose PR is not open on this base with the
			# same head (from $1; no API call).
			if [ -n "${MERGE_LEASE_SKIPS:-}" ]; then
				tick_open_heads="$(printf '%s\n' "${tick_prs_json}" | jq -r --arg b "${tick_base}" 'select(type == "object" and .base == $b) | "\(.number):\(.head_sha // "")"' 2>/dev/null)" || tick_open_heads=""
				# Compare the first two fields, so `pr:head:reason` entries
				# (issue #9983) are kept as `pr:head` entries are.
				MERGE_LEASE_SKIPS="$(printf '%s\n' "${MERGE_LEASE_SKIPS}" | awk -F: 'NR == FNR { if ($0 != "") open[$0] = 1; next } ($1 ":" $2) in open' \
					<(printf '%s\n' "${tick_open_heads}") - 2>/dev/null || true)"
			fi
		else
			# Phase 2 off: no skip entry is honoured or carried forward.
			MERGE_LEASE_SKIPS=""
		fi
		# With MERGE_LEASE_MAX_HOLDERS=1 a record still listing 2+ live holders
		# (left by an earlier cap above 1) also takes the multi-holder tick: its
		# per-holder eligibility / CI reads cost extra API calls only while that
		# record drains; the single-holder block checks only the primary and would
		# never release the other holders. A fresh N=1 record never gets here.
		if [ "${tick_p5_lib}" = 1 ] && { [ "${tick_max_holders}" -gt 1 ] || [ "${MERGE_LEASE_HOLDER_COUNT:-0}" -gt 1 ]; }; then
			_MT_LEASE_QUEUE_ROWS=""
			_MT_LEASE_QUEUE_GONE=""
			_MT_LEASE_QUEUE_NOT_READY=0
			_mt_merge_lease_tick_multi "${tick_base}" "${tick_prs_json}" "${tick_max_holders}" "${tick_p2}" "${tick_login}" "${tick_metric_ok}" "${tick_waiters}" || true
			# One MERGE_LEASE_QUEUE line for the base: the primary (first row) is
			# the holder; every holder and every unlabelled waiter is left out.
			_mt_merge_lease_queue_log "${tick_base}" "${tick_prs_json}" "$(printf '%s\n' "${_MT_LEASE_QUEUE_ROWS}" | awk 'NF { print $1; exit }')" \
				"$(printf '%s\n' "${_MT_LEASE_QUEUE_ROWS}" | awk 'NF { print $4; exit }')" \
				"$(printf '%s\n' "${_MT_LEASE_QUEUE_ROWS}" | awk 'NF { print $1 }' | paste -sd, -)${_MT_LEASE_QUEUE_GONE}" "${_MT_LEASE_QUEUE_NOT_READY}" || true
			continue
		fi
		if [ "${MERGE_LEASE_STATE}" = "held" ]; then
			tick_reason=""
			tick_mh_green=0
			tick_held_why="holder_open"
			tick_merged="false"
			tick_holder_head=""
			tick_holder_row=""
			if [ "${tick_p2}" = 1 ]; then
				# Same base only: a holder retargeted elsewhere keeps the closed-check path.
				tick_holder_row="$(printf '%s\n' "${tick_prs_json}" | jq -c --argjson n "${MERGE_LEASE_PR}" --arg b "${tick_base}" 'select(type == "object" and .number == $n and .base == $b)' 2>/dev/null | head -n1)" || tick_holder_row=""
				tick_holder_head="$(jq -r '.head_sha // ""' <<< "${tick_holder_row:-null}" 2>/dev/null)" || tick_holder_head=""
			fi
			if [ "${MERGE_LEASE_EXPIRES}" -le "$(date -u +%s)" ]; then
				tick_reason="expired"
			elif [ "${tick_p2}" = 1 ] && [ -n "${tick_holder_row}" ]; then
				# Phase 2 revocation: the holder is open and listed (its row,
				# read above, is the evidence; no closed-check is needed).
				tick_holder_title="$(jq -r '.title // ""' <<< "${tick_holder_row}" 2>/dev/null)" || tick_holder_title=""
				tick_holder_draft="$(jq -r '.draft // false' <<< "${tick_holder_row}" 2>/dev/null)" || tick_holder_draft="false"
				tick_holder_labels="$(jq -r '[ (.labels // [])[] | if type == "object" then .name else . end ] | join("\n")' <<< "${tick_holder_row}" 2>/dev/null)" || tick_holder_labels=""
				tick_since="$((10#${MERGE_LEASE_UPDATED:-0}))"
				[ "$((10#${MERGE_LEASE_ACQUIRED:-0}))" -le "${tick_since}" ] || tick_since="$((10#${MERGE_LEASE_ACQUIRED:-0}))"
				if ! _merge_lease_pr_eligible "${MERGE_LEASE_PR}" "${tick_holder_head}" "${tick_holder_title}" "${tick_holder_draft}" \
					"${tick_base}" "${tick_login}" "${tick_since}" "${tick_holder_labels}"; then
					tick_reason="revoked_${MERGE_LEASE_INELIGIBLE_REASON:-no_head_gate}"
					# #9983 G1: no live run on the head past the grace. The review
					# dispatch runs on the default branch (`[pr:<n>]` title), so
					# check the cached active-run listing before revoking: active
					# keeps it (holder_runs_active), unknown keeps it (fail-open).
					if [ "${tick_reason}" = "revoked_no_head_gate" ] && [ "${MERGE_LEASE_HEAD_RUNS_READ:-false}" = "true" ]; then
						tick_runs_rc=0
						_mt_lease_pr_runs_active "${MERGE_LEASE_PR}" "${tick_holder_head}" || tick_runs_rc=$?
						case "${tick_runs_rc}" in
							0) tick_reason=""; tick_held_why="holder_runs_active" ;;
							1) ;;
							*) tick_reason="" ;;
						esac
					fi
				elif [ -n "${tick_login}" ]; then
					# Issue #12846: captured first, because later calls in this arm
					# (the ready-waiter scan, the head-runs read) rewrite these
					# globals. No API call: the eligibility call's own reads.
					if [ "${MERGE_LEASE_REQUIRED_CHECKS_GREEN:-false}" = "true" ] && [ "${MERGE_LEASE_ELIGIBLE_GATE:-}" = "head_gate" ] \
						&& [ "${MERGE_LEASE_INFRA_RERUN_HELD:-false}" != "true" ] && [ "${MERGE_LEASE_CI_ACTIVE:-}" != "true" ]; then
						tick_mh_green=1
					fi
					# #9983 G1/G4: kept past the head-gate grace by a live run.
					if [ "${MERGE_LEASE_HEAD_RUNS_READ:-false}" = "true" ] && [ "${MERGE_LEASE_CI_ACTIVE:-}" = "true" ]; then
						tick_held_why="holder_runs_active"
					fi
					tick_idle_s="$(_merge_lease_idle_seconds)"
					tick_idle_now="$(date -u +%s)"
					if [ "${tick_idle_s}" -gt 0 ] && [ "${tick_since}" -gt 0 ] && [ $(( tick_idle_now - tick_since )) -ge "${tick_idle_s}" ]; then
						if [ "${MERGE_LEASE_REQUIRED_CHECKS_GREEN:-false}" = "true" ]; then
							# Issue #11263: the required checks are green on the
							# holder's head; merge-resume merges it, so never
							# revoke it as idle (TTL / max hold still apply).
							tick_held_why="holder_final_ci_green"
						else
						tick_ci_active="${MERGE_LEASE_CI_ACTIVE:-unknown}"
						tick_last_done="${MERGE_LEASE_HEAD_LAST_RUN_COMPLETED_EPOCH:-0}"
						# Not when the eligibility check already read the head
						# runs (#9983 budget: one head_sha read per holder).
						if [ "${tick_ci_active}" = "unknown" ] && [ "${MERGE_LEASE_HEAD_RUNS_READ:-false}" != "true" ] \
							&& [[ "${tick_holder_head}" =~ ^[0-9a-f]{40}$ ]]; then
							PR_CHECKS_REPOSITORY="${MT_REPO}" _pr_head_ci_runs_pending "${tick_holder_head}" || true
							if [ "${PR_CHECKS_RUNS_READ:-}" = "true" ]; then
								tick_ci_active="false"
								[ "${PR_CHECKS_RUNS_PENDING_LIVE:-${PR_CHECKS_RUNS_PENDING:-0}}" -eq 0 ] || tick_ci_active="true"
								tick_last_done="${PR_CHECKS_RUNS_LAST_COMPLETED_EPOCH:-0}"
							fi
						fi
						[[ "${tick_last_done}" =~ ^[0-9]+$ ]] || tick_last_done=0
						case "${tick_ci_active}" in
							true) tick_held_why="holder_runs_active" ;;
							false)
								# Issue #11263 (plan item 1): a run on the head that
								# completed (not cancelled, skipped or startup_failure)
								# after the record's updated=/acquired=, or within the
								# idle time of now, is activity: keep the holder. The
								# TTL and the maximum hold still end every hold.
								if [ "$((10#${tick_last_done}))" -gt 0 ] \
									&& { [ "$((10#${tick_last_done}))" -gt "${tick_since}" ] || [ $(( tick_idle_now - 10#${tick_last_done} )) -lt "${tick_idle_s}" ]; }; then
									tick_held_why="holder_recent_run_completed"
								else
								# #9983 G2: a review dispatch (or any live run on the
								# head) in the cached active-run listing keeps it.
								tick_runs_rc=0
								_mt_lease_pr_runs_active "${MERGE_LEASE_PR}" "${tick_holder_head}" || tick_runs_rc=$?
								case "${tick_runs_rc}" in
									0) tick_held_why="holder_runs_active" ;;
									1) tick_reason="revoked_idle" ;;
								esac
								fi
								;;
						esac
						fi
					fi
					# Issue #11419: kept while the sweep's one re-run of an
					# infrastructure final-CI failure is pending or running.
					# An older staged library leaves the flag unset (today).
					if [ "${MERGE_LEASE_INFRA_RERUN_HELD:-false}" = "true" ]; then
						tick_held_why="final_ci_infra_rerun"
					fi
					# Issue #10098 step 5: a holder that conflicts with its base
					# (mergeable == false) is released once (label first, then
					# release; a labelled holder keeps its slot) while another
					# waiter is ready. The pulls/<pr> read and the waiter scan
					# run only when the listing shows a labelled waiter.
					if [ -z "${tick_reason}" ] && [ "${tick_conflict_on}" = 1 ] \
						&& ! _merge_lease_has_conflict_released_label "${tick_holder_labels}"; then
						tick_conflict_prs="$(printf '%s\n' "${tick_prs_json}" | jq -sc --arg b "${tick_base}" '[ .[] | select(type == "object" and .base == $b) ]' 2>/dev/null)" || tick_conflict_prs="[]"
						if [ -n "$(_merge_lease_queue_order "${tick_conflict_prs}" "$(_merge_lease_skips_hard "${MERGE_LEASE_SKIPS:-}")" "${MERGE_LEASE_PR}" 2>/dev/null || true)" ]; then
							_merge_lease_pr_mergeable "${MERGE_LEASE_PR}" "${tick_holder_head}" || true
							if [ "${MERGE_LEASE_PR_MERGEABLE:-unknown}" = "false" ] \
								&& _mt_merge_lease_ready_waiter_exists "${tick_base}" "${tick_conflict_prs}" "${MERGE_LEASE_PR}" "${tick_login}" \
								&& _merge_lease_label_conflict_released "${MERGE_LEASE_PR}"; then
								tick_reason="released_conflict"
							fi
						fi
					fi
				fi
			elif ! printf '%s\n' "${tick_prs_json}" | jq -e --argjson n "${MERGE_LEASE_PR}" 'select(type == "object" and .number == $n)' >/dev/null 2>&1; then
				# The open-PR list was read at the start of this pass; confirm
				# with a live read so a holder opened since is never freed.
				# The same read returns merged_at (plan step 1.1; no new call).
				tick_holder_state="$(gh_retry _safe_gh_jq "repos/${MT_REPO}/pulls/${MERGE_LEASE_PR}" --jq '"\(.state // "") \(if (.merged_at // null) != null then "true" else "false" end)"' 2>/dev/null | tail -n1)"
				if [ "${tick_holder_state%% *}" = "closed" ]; then
					tick_reason="holder_closed"
					[ "${tick_holder_state##* }" != "true" ] || tick_merged="true"
				fi
			fi
			if [ -z "${tick_reason}" ]; then
				_mt_log "MERGE_LEASE pr=${MERGE_LEASE_PR} base=${tick_base} mode=tick outcome=held reason=${tick_held_why}"
				[ "${tick_metric_ok}" = 1 ] && _merge_lease_metric held "${tick_base}" "${MERGE_LEASE_PR}" tick "${tick_held_why}" "$(_merge_lease_metric_hold_seconds "${MERGE_LEASE_ACQUIRED:-0}" 2>/dev/null)" "${tick_waiters}" || true
				# Issue #12846: a holder granted while its checks were pending
				# is merged once this tick read its head approved and green
				# (merge on grant runs only at the grant). Same gates as
				# merge on grant; a controller-owned PR is left to it.
				if [ "${tick_mh_green}" = 1 ] && [ -n "${tick_holder_row}" ]; then
					if declare -F _mc_owns_enabled >/dev/null 2>&1 && _mc_owns_enabled \
						&& _mc_owns "${tick_base}" "$(jq -r '.head_repo // "-"' <<< "${tick_holder_row}" 2>/dev/null)" - - "${MERGE_LEASE_PR}" "${tick_holder_head}"; then
						_mt_log "MERGE_LEASE pr=${MERGE_LEASE_PR} base=${tick_base} mode=tick outcome=merge_on_hold_skipped reason=merge_controller_owns"
					elif _mt_merge_lease_grant_merge "${tick_holder_row}" "${tick_base}"; then
						_mt_log "MERGE_LEASE pr=${MERGE_LEASE_PR} base=${tick_base} mode=tick outcome=merged_on_hold reason=head_approved_green method=${_MT_MERGE_ON_GRANT_METHOD} head=${tick_holder_head}"
					else
						_mt_log "MERGE_LEASE pr=${MERGE_LEASE_PR} base=${tick_base} mode=tick outcome=merge_on_hold_skipped reason=${_MT_MERGE_ON_GRANT_REASON:-unknown}"
					fi
				fi
				_mt_merge_lease_queue_log "${tick_base}" "${tick_prs_json}" "${MERGE_LEASE_PR}" "${MERGE_LEASE_ACQUIRED:-0}" "${MERGE_LEASE_PR}" || true
				continue
			fi
			# Issue #11331: the release token is per holder; a value left by an
			# earlier base must not reach the revoked_idle requeue below.
			tick_rel_token=""
			if [ "${tick_p2}" = 1 ] && [ "${tick_reason}" != "holder_closed" ]; then
				# Skip the released holder until its head changes (or, for
				# revoked_no_head_gate, until its head-gate passes; #9983 G5).
				tick_skip_head="${tick_holder_head:-${MERGE_LEASE_HEAD}}"
				if [[ "${tick_skip_head}" =~ ^[0-9a-f]{40}$ ]]; then
					if [ "${tick_unpark_lib}" = 1 ]; then
						# #10044 G2: a head that already used its un-park stays hard.
						tick_rel_token="$(_merge_lease_skip_release_token "${MERGE_LEASE_PR}" "${tick_skip_head}" "${tick_reason}")" || tick_rel_token="${tick_reason}"
						MERGE_LEASE_SKIPS="$(printf '%s\n%s\n' "${MERGE_LEASE_SKIPS:-}" "${MERGE_LEASE_PR}:${tick_skip_head}:${tick_rel_token:-${tick_reason}}" | sed '/^$/d')"
					else
						MERGE_LEASE_SKIPS="$(printf '%s\n%s\n' "${MERGE_LEASE_SKIPS:-}" "${MERGE_LEASE_PR}:${tick_skip_head}$([ "${tick_skip3}" = 1 ] && printf ':%s' "${tick_reason}")" | sed '/^$/d')"
					fi
				fi
			fi
			tick_rc=0
			# Issue #10098: the refused write re-reads the record, which resets
			# MERGE_LEASE_PR, so the label rollback uses the PR captured here.
			tick_rel_pr="${MERGE_LEASE_PR}"
			_merge_lease_write "${tick_base}" released "${MERGE_LEASE_PR}" "${MERGE_LEASE_HEAD}" "" || tick_rc=$?
			if [ "${tick_rc}" -ne 0 ]; then
				# Issue #10098: the holder was not released, so it must not keep
				# the one-time conflict-released marker. On a lost race the
				# winner may have released it (and kept the shared label), so
				# the label goes only while the re-read record still holds it.
				if [ "${tick_reason}" = "released_conflict" ] && declare -F _merge_lease_unlabel_conflict_released >/dev/null 2>&1 \
					&& _mt_merge_lease_conflict_unlabel_due "${tick_rc}" "${tick_rel_pr}"; then
					_merge_lease_unlabel_conflict_released "${tick_rel_pr}"
				fi
				_mt_log "MERGE_LEASE pr=${MERGE_LEASE_PR} base=${tick_base} mode=tick outcome=$([ "${tick_rc}" -eq 3 ] && echo lost_race || echo write_failed) reason=${tick_reason}"
				[ "${tick_metric_ok}" = 1 ] && _merge_lease_metric "$([ "${tick_rc}" -eq 3 ] && echo lost_race || echo write_failed)" "${tick_base}" "${MERGE_LEASE_PR}" tick "${tick_reason}" "" "${tick_waiters}" || true
				_mt_merge_lease_queue_log "${tick_base}" "${tick_prs_json}" "${MERGE_LEASE_PR}" "${MERGE_LEASE_ACQUIRED:-0}" "${MERGE_LEASE_PR}" || true
				continue
			fi
			# Phase 1 step 1.1: held_s (from the record's acquired=; `-` without
			# one) and merged= (true only for a merged closed holder).
			tick_rel_held="$(_merge_lease_metric_hold_seconds "${MERGE_LEASE_ACQUIRED:-0}" 2>/dev/null)" || tick_rel_held=""
			_mt_log "MERGE_LEASE pr=${MERGE_LEASE_PR} base=${tick_base} mode=tick outcome=released reason=${tick_reason} held_s=${tick_rel_held:--} merged=${tick_merged}"
			[ "${tick_metric_ok}" = 1 ] && _merge_lease_metric released "${tick_base}" "${MERGE_LEASE_PR}" tick "${tick_reason}" "$(_merge_lease_metric_hold_seconds "${MERGE_LEASE_ACQUIRED:-0}" 2>/dev/null)" "${tick_waiters}" "" "" "${tick_merged}" || true
			# Issue #11331: an idle holder that is still approved and green goes
			# back in the queue instead of being stranded without a label.
			if [ "${tick_reason}" = "revoked_idle" ]; then
				_mt_merge_lease_requeue_released "${tick_rel_pr}" "${tick_holder_head}" "${tick_base}" "${tick_holder_row}" "${tick_rel_token:-${tick_reason}}"
			fi
			MERGE_LEASE_STATE="released"
		fi
		# The rows keep _mt_list_open_prs's `head` and `head_repo` fields: they
		# feed the lease queue's forward-merge priority (merge-lease-parallel
		# Phase 3, Refs #9781). Do not trim them from the projection.
		tick_base_prs="$(printf '%s\n' "${tick_prs_json}" | jq -sc --arg b "${tick_base}" '[ .[] | select(type == "object" and .base == $b) ]' 2>/dev/null || echo '[]')"
		# Issue #10241 (G4): one batched source-issue read per base (fail open);
		# an older staged library without the helper keeps today's grant.
		tick_not_planned=""
		if [ "${tick_p2}" = 1 ] && declare -F _merge_lease_not_planned_source_prs >/dev/null 2>&1 \
			&& declare -F _merge_lease_source_issue_guard_enabled >/dev/null 2>&1 && _merge_lease_source_issue_guard_enabled; then
			tick_not_planned="$(_merge_lease_not_planned_source_prs "${tick_base_prs}" "${tick_base}")" || tick_not_planned=""
		fi
		tick_excluded=""
		# Per lease ref: waiters this base handed back to the sweep.
		tick_q_gone=""
		tick_skipped_any=0
		tick_cand_n=0
		tick_skip_held=0
		tick_skip_held_prs=""
		tick_queue_empty=0
		tick_priority_deferred=0
		_mt_priority_lane_prepare "${tick_prs_json}"
		_MT_PRIORITY_LANE_DEFER_CSV=""
		[ "${tick_p2}" = 1 ] && _mt_priority_lane_defer_for_base "${tick_base_prs}"
		tick_queue_skips="${MERGE_LEASE_SKIPS:-}"
		# #9983 G5: only hard entries pass a waiter over; a soft one is reached
		# as a candidate below.
		[ "${tick_skip3}" = 1 ] && tick_queue_skips="$(_merge_lease_skips_hard "${MERGE_LEASE_SKIPS:-}")"
		# Issue #11224: due green un-park entries leave the hard filter (the
		# rotation probe keeps the unfiltered list). A filter failure keeps
		# the unfiltered list and un-parks nobody (fail closed).
		tick_hard_skips_all="${tick_queue_skips}"
		if [ "${tick_green_lib}" = 1 ] && [ "${tick_p2}" = 1 ] && [ -n "${tick_queue_skips}" ]; then
			tick_green_due="$(_merge_lease_green_unpark_due "${tick_read_holder_prs}")" || tick_green_due=""
			if [ -n "${tick_green_due}" ]; then
				if tick_green_kept="$(awk -F: 'NR == FNR { if ($0 != "") due[$0] = 1; next } $0 != "" && !(($1 ":" $2) in due)' \
					<(printf '%s\n' "${tick_green_due}") - <<< "${tick_queue_skips}" 2>/dev/null)"; then
					tick_queue_skips="${tick_green_kept}"
				else
					tick_green_due=""
				fi
			fi
		fi
		# Issue #11787: final-CI-failed entries leave the hard filter too; a
		# filter failure keeps the list and un-parks nobody (fail closed).
		if [ "${tick_fci_lib}" = 1 ] && [ "${tick_p2}" = 1 ] && [ -n "${tick_queue_skips}" ]; then
			tick_fci_due="$(_merge_lease_final_ci_green_due "${tick_read_holder_prs}")" || tick_fci_due=""
			if [ -n "${tick_fci_due}" ]; then
				if tick_fci_kept="$(awk -F: 'NR == FNR { if ($0 != "") due[$0] = 1; next } $0 != "" && !(($1 ":" $2) in due)' \
					<(printf '%s\n' "${tick_fci_due}") - <<< "${tick_queue_skips}" 2>/dev/null)"; then
					tick_queue_skips="${tick_fci_kept}"
				else
					tick_fci_due=""
				fi
			fi
		fi
		if [ "${tick_p2}" = 1 ] && [ -n "${tick_queue_skips}" ]; then
			# Labelled waiters held back by a skip entry keep their label.
			while IFS= read -r tick_skip_pr; do
				[[ "${tick_skip_pr}" =~ ^[1-9][0-9]*$ ]] || continue
				tick_skipped_any=1
				tick_skip_held=1
				tick_skip_held_prs="${tick_skip_held_prs:+${tick_skip_held_prs} }${tick_skip_pr}"
				_mt_log "MERGE_LEASE pr=${tick_skip_pr} base=${tick_base} mode=tick outcome=skipped reason=skip_head_unchanged"
				[ "${tick_metric_ok}" = 1 ] && _merge_lease_metric skipped "${tick_base}" "${tick_skip_pr}" tick skip_head_unchanged "" "${tick_waiters}" - || true
			done < <(jq -r --arg l "${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}" --arg s "${tick_queue_skips}" \
				'($s | split("\n") | map(select(length > 0) | split(":")[0:2] | join(":"))) as $sk | .[] | select(type == "object" and (.draft // false) == false)
				| select([ (.labels // [])[] | if type == "object" then .name else . end ] | index($l) != null)
				| .number as $n | (.head_sha // "") as $hs | select(($sk | index("\($n):\($hs)")) != null) | $n' <<< "${tick_base_prs}" 2>/dev/null)
		fi
		# Lease scan rotation (Refs #11209): visited-waiter notes and the
		# waiters this scan unlabelled, for this base.
		_MT_LEASE_SCAN_SEEN=""
		tick_scan_gone=""
		while :; do
			if [ "${tick_p2}" = 1 ]; then
				tick_lane_exclude="${tick_excluded}"
				[ -z "${_MT_PRIORITY_LANE_DEFER_CSV}" ] || tick_lane_exclude="${tick_excluded:+${tick_excluded},}${_MT_PRIORITY_LANE_DEFER_CSV}"
				tick_first="$(_merge_lease_queue_first "${tick_base_prs}" "" "${tick_queue_skips}" "${tick_lane_exclude}" "${_MT_PRIORITY_LANE_PRS}")"
				# Empty: every waiter in the queue was checked or skip-held (not
				# the 10-candidate cap). Empty only because of priority-lane
				# deferrals (issue #10048): the lease stays free, the waiters
				# keep their label, and the queue-empty handling does not run.
				if [ -z "${tick_first}" ]; then
					if [ -n "${_MT_PRIORITY_LANE_DEFER_CSV}" ] \
						&& [ -n "$(_merge_lease_queue_first "${tick_base_prs}" "" "${tick_queue_skips}" "${tick_excluded}" "${_MT_PRIORITY_LANE_PRS}")" ]; then
						tick_priority_deferred=1
					else
						tick_queue_empty=1
					fi
				fi
			else
				tick_first="$(_merge_lease_queue_first "${tick_base_prs}" "" "" "" "${_MT_PRIORITY_LANE_PRS}")"
			fi
			tick_first_gate=""
			[ -n "${tick_first}" ] && [ "${tick_p2}" = 1 ] || break
			# Grant-time eligibility (Phase 2): waiters need a pipeline head-gate
			# success, or a pipeline judge-decision status (issue #9987).
			tick_cand_n=$((tick_cand_n + 1))
			tick_first_row="$(jq -c --argjson n "${tick_first}" '[ .[] | select(.number == $n) ][0] // {}' <<< "${tick_base_prs}" 2>/dev/null)" || tick_first_row="{}"
			tick_first_labels="$(jq -r '[ (.labels // [])[] | if type == "object" then .name else . end ] | join("\n")' <<< "${tick_first_row}" 2>/dev/null)" || tick_first_labels=""
			tick_cand_head="$(jq -r '.head_sha // ""' <<< "${tick_first_row}" 2>/dev/null)" || tick_cand_head=""
			# Merge queue controller Phase 3 (issue #12389): a waiter the
			# controller owns is left to it (no grant, hand-back or dispatch);
			# it keeps its label. No API call outside mode `on`.
			if declare -F _mc_owns_enabled >/dev/null 2>&1 && _mc_owns_enabled \
				&& _mc_owns "${tick_base}" "$(jq -r '.head_repo // "-"' <<< "${tick_first_row}" 2>/dev/null)" - - "${tick_first}" "${tick_cand_head}"; then
				_mt_log "MERGE_CONTROLLER_STANDDOWN actor=lease_tick pr=${tick_first}"
				tick_excluded="${tick_excluded:+${tick_excluded},}${tick_first}"
				tick_first=""
				[ "${tick_cand_n}" -lt "${tick_max_candidates}" ] || break
				continue
			fi
			# #9983 G5: does a soft skip entry hold this candidate's head?
			tick_first_soft=0
			tick_unpark_why=""
			if [ "${tick_skip3}" = 1 ] && [[ "${tick_cand_head}" =~ ^[0-9a-f]{40}$ ]] \
				&& grep -Eq -- "^${tick_first}:${tick_cand_head}(:|\$)" <<< "$(_merge_lease_skips_soft "${MERGE_LEASE_SKIPS:-}")"; then
				tick_first_soft=1
				# #10044 G3: the soft entry's reason, for the un-park log line.
				if [ "${tick_unpark_lib}" = 1 ]; then
					tick_unpark_why="$({ grep -E -- "^${tick_first}:${tick_cand_head}:" <<< "$(_merge_lease_skips_soft "${MERGE_LEASE_SKIPS:-}")" || true; } | tail -n1 | cut -d: -f3)"
					case "${tick_unpark_why}" in
						expired|revoked_idle) ;;
						*) tick_unpark_why="" ;;
					esac
				fi
			fi
			# Issue #11224: a due green un-park entry on this head is handled as
			# a soft one, and also needs a `ci/final` success (tick_first_green_ok).
			tick_first_green=0
			tick_first_green_ok=1
			tick_first_fci_green=0
			if [ "${tick_first_soft}" = 0 ] && [ -n "${tick_green_due}" ] && [[ "${tick_cand_head}" =~ ^[0-9a-f]{40}$ ]] \
				&& grep -qxF -- "${tick_first}:${tick_cand_head}" <<< "${tick_green_due}"; then
				tick_first_soft=1
				tick_first_green=1
			fi
			# Issue #11787: a final-CI-failed entry on this head takes the same
			# confirmed-green test, without the spend.
			if [ "${tick_first_soft}" = 0 ] && [ -n "${tick_fci_due}" ] && [[ "${tick_cand_head}" =~ ^[0-9a-f]{40}$ ]] \
				&& grep -qxF -- "${tick_first}:${tick_cand_head}" <<< "${tick_fci_due}"; then
				tick_first_soft=1
				tick_first_green=1
				tick_first_fci_green=1
			fi
			# Issue #10241 (G4): an orphan of an unblock re-issue (its source issue
			# closed as not planned) takes the ineligible path below, unlabelled.
			if [ -n "${tick_not_planned}" ] && grep -qx -- "${tick_first}" <<< "${tick_not_planned}"; then
				MERGE_LEASE_INELIGIBLE_REASON="source_issue_not_planned"
				tick_first_soft=0
				tick_first_green=0
				tick_first_fci_green=0
			elif _merge_lease_pr_eligible "${tick_first}" "${tick_cand_head}" \
				"$(jq -r '.title // ""' <<< "${tick_first_row}" 2>/dev/null)" "$(jq -r '.draft // false' <<< "${tick_first_row}" 2>/dev/null)" \
				"${tick_base}" "${tick_login}" "" "${tick_first_labels}"; then
				# Issue #12227: kept before any other call can reset it.
				tick_first_cxl="${MERGE_LEASE_FINAL_CI_CANCELLED_HELD:-false}"
				# Issue #11224: read before any other call can replace the kept
				# statuses response.
				if [ "${tick_first_green}" = 1 ] && _merge_lease_green_unpark_confirmed "${tick_cand_head}"; then
					tick_first_green_ok=0
					# Issue #11787: a final-CI-failed entry is never granted while
					# a final-CI run on the head is still running: its newest
					# `ci/final` can be an older success (revoked_final_ci_job_failed).
					# A failed required-checks read (query_failed, blocked), or an
					# unreadable runs listing, leaves MERGE_LEASE_CI_ACTIVE=unknown,
					# so it also keeps the entry.
					if [ "${tick_first_fci_green}" = 1 ] && { [ "${MERGE_LEASE_CI_ACTIVE:-}" = "true" ] \
						|| ! _mt_merge_lease_fci_checks_read_ok; }; then
						tick_first_green_ok=1
					fi
				fi
				tick_first_gate="${MERGE_LEASE_ELIGIBLE_GATE:-}"
				# #9983 G5: a soft entry clears only on a confirmed head-gate
				# success; a fail-open eligible (failed login or statuses read)
				# keeps it, so the waiter stays skip-held below.
				if ! { [ "${tick_first_soft}" = 1 ] && [ "${MERGE_LEASE_GATE_CONFIRMED:-false}" != "true" ]; } \
					&& ! { [ "${tick_first_green}" = 1 ] && [ "${tick_first_green_ok}" != 0 ]; }; then
					# Issue #10098: a confirmed waiter is granted only when ready
					# (ci/final success, not conflicting); an unconfirmed
					# (judge decision, fail-open) one is granted as before.
					if [ "${tick_ready_on}" != 1 ] || [ "${MERGE_LEASE_GATE_CONFIRMED:-false}" != "true" ] \
						|| _mt_merge_lease_pr_ready_cached "${tick_first}" "${tick_cand_head}" "${tick_base}"; then
						break
					fi
					# Not ready: gets no skip entry; keeps its label unless handed back (#11420).
					tick_skip_why="${MERGE_LEASE_NOT_READY_REASON:-final_ci_pending}"
					tick_skipped_any=1
					_mt_log "MERGE_LEASE pr=${tick_first} base=${tick_base} mode=tick outcome=skipped reason=${tick_skip_why}"
					[ "${tick_metric_ok}" = 1 ] && _merge_lease_metric skipped "${tick_base}" "${tick_first}" tick "${tick_skip_why}" "" "${tick_waiters}" - || true
					_mt_merge_lease_scan_note "${tick_first}" "${tick_skip_why}" "${MERGE_LEASE_FINAL_CI_STATE:-}"
					# Issue #11224 (D5): a green un-park waiter is never the ready
					# fallback; it keeps its label and is tried again next tick.
					[ "${tick_first_green}" != 1 ] || tick_green_wait=1
					# Issue #11420: the hand-back class, from data already read
					# (empty keeps the label, as before; never a green un-park waiter).
					# Issue #11779: a waiter with ai:acceptance-unmet takes the same
					# class path as any other, so an approved labelled head with no
					# ci/final reaches the final_ci_missing dispatch branch.
					tick_nr_class=""
					if [ "${tick_nr_on}" = 1 ] && [ "${tick_first_green}" != 1 ]; then
						tick_nr_class="$(_merge_lease_not_ready_class "${tick_first_labels}" "${tick_skip_why}" "${MERGE_LEASE_FINAL_CI_STATE:-}" \
							"$(jq -r '.head_repo // ""' <<< "${tick_first_row}" 2>/dev/null)" "${MT_REPO:-}")" || tick_nr_class=""
					fi
					tick_nr_keep=1
					MT_LEASE_FINAL_CI_DECISION=""
					case "${tick_nr_class}" in
						""|final_ci_missing)
							# Step 3: at most one final-CI dispatch per base per tick, only
							# for a head with no final-CI run at all.
							if [ "${tick_skip_why}" = "final_ci_pending" ] && [ "${tick_fci_dispatched}" = 0 ] \
								&& _mt_merge_lease_ready_final_ci "${tick_first}" "${tick_cand_head}" \
									"$(jq -r '.head // ""' <<< "${tick_first_row}" 2>/dev/null)" "$(jq -r '.head_repo // ""' <<< "${tick_first_row}" 2>/dev/null)"; then
								tick_fci_dispatched=1
							elif [ "${MT_LEASE_FINAL_CI_GATE_HELD:-0}" = 1 ]; then
								# Issue #10266: a release gate holds every full run this
								# tick; trying later waiters would only add reads.
								tick_fci_dispatched=1
							elif [ -n "${tick_nr_class}" ] && _mt_merge_lease_final_ci_handback_due; then
								# Issue #11420 (D2): this head's own runs listing shows the
								# lease will not start its final CI: the final-CI sweep owns
								# it. A run in flight or an unread listing keeps the label.
								tick_nr_keep=0
							fi
							;;
						*) tick_nr_keep=0 ;;
					esac
					if [ "${tick_nr_keep}" = 0 ] && _mt_merge_lease_not_ready_handback "${tick_first}" "${tick_base}" "${tick_nr_class}"; then
						tick_scan_gone="${tick_scan_gone},${tick_first}"
						tick_not_ready_n=$((tick_not_ready_n + 1))
					elif [ -z "${tick_fb_pr}" ] && [ "${tick_first_green}" != 1 ] && [ "${tick_first_cxl}" != "true" ]; then
						# Issue #12227: a waiter kept only because its final CI
						# was cancelled (outcome=held reason=final_ci_cancelled)
						# is never the ready fallback: as a holder its red summary
						# check would revoke it as final_ci_failed next tick. It
						# keeps its label and is granted once ci/final succeeds.
						tick_fb_pr="${tick_first}"
						tick_fb_gate="${tick_first_gate}"
						tick_fb_unpark="${tick_unpark_why}"
					fi
					tick_excluded="${tick_excluded:+${tick_excluded},}${tick_first}"
					tick_first=""
					[ "${tick_cand_n}" -lt "${tick_max_candidates}" ] || break
					continue
				fi
			fi
			tick_skip_why="${MERGE_LEASE_INELIGIBLE_REASON:-no_head_gate}"
			tick_skipped_any=1
			# A confirmed head-gate success clears the soft entry (G5): a waiter
			# still ineligible for another reason (final_ci_failed, ...) takes
			# the normal ineligible path below with its real reason. Issue
			# #11224: a green un-park waiter always stays held by its entry here.
			if { [ "${tick_first_soft}" = 1 ] && [ "${MERGE_LEASE_GATE_CONFIRMED:-false}" != "true" ]; } \
				|| [ "${tick_first_green}" = 1 ]; then
				# Still held back by its soft entry: as a hard skip-held waiter,
				# it keeps its label (and the D4 lone-waiter rule below applies).
				tick_skip_held=1
				tick_skip_held_prs="${tick_skip_held_prs:+${tick_skip_held_prs} }${tick_first}"
				_mt_log "MERGE_LEASE pr=${tick_first} base=${tick_base} mode=tick outcome=skipped reason=skip_head_unchanged"
				[ "${tick_metric_ok}" = 1 ] && _merge_lease_metric skipped "${tick_base}" "${tick_first}" tick skip_head_unchanged "" "${tick_waiters}" - || true
				_mt_merge_lease_scan_note "${tick_first}" skip_head_unchanged -
				tick_excluded="${tick_excluded:+${tick_excluded},}${tick_first}"
				tick_first=""
				[ "${tick_cand_n}" -lt "${tick_max_candidates}" ] || break
				continue
			fi
			_merge_lease_unlabel_wait "${tick_first}"
			tick_scan_gone="${tick_scan_gone},${tick_first}"
			_mt_log "MERGE_LEASE pr=${tick_first} base=${tick_base} mode=tick outcome=skipped reason=${tick_skip_why}"
			[ "${tick_metric_ok}" = 1 ] && _merge_lease_metric skipped "${tick_base}" "${tick_first}" tick "${tick_skip_why}" "" "${tick_waiters}" - || true
			_mt_merge_lease_scan_note "${tick_first}" "${tick_skip_why}" -
			tick_excluded="${tick_excluded:+${tick_excluded},}${tick_first}"
			tick_first=""
			[ "${tick_cand_n}" -lt "${tick_max_candidates}" ] || break
		done
		# Lease scan rotation (Refs #11209): the scan hit the cap, granted
		# nobody and left the dispatch budget unused: one dispatch-only probe
		# of a waiter past the cap (never a grant).
		if [ "${tick_p2}" = 1 ] && [ "${tick_ready_on}" = 1 ] && [ -z "${tick_first}" ] && [ "${tick_fci_dispatched}" = 0 ] \
			&& [ "${tick_cand_n}" -ge "${tick_max_candidates}" ]; then
			tick_lane_exclude="${tick_excluded}${tick_scan_gone}"
			[ -z "${_MT_PRIORITY_LANE_DEFER_CSV}" ] || tick_lane_exclude="${tick_lane_exclude},${_MT_PRIORITY_LANE_DEFER_CSV}"
			# Issue #11224: the unfiltered hard list, as before the green un-park.
			if _mt_merge_lease_rotation_probe "${tick_base}" "${tick_base_prs}" "${tick_hard_skips_all}" "${tick_lane_exclude}" \
				"${_MT_PRIORITY_LANE_PRS:-}" "${tick_login}" "${tick_not_planned}"; then
				tick_fci_dispatched=1
			fi
		fi
		# Issue #10098 step 4 (liveness): no waiter was ready and the slot has
		# been free for MERGE_LEASE_IDLE_MINUTES (0 means 60) since the record's
		# updated= time: grant the first eligible waiter by the old rule.
		if [ -z "${tick_first}" ] && [ -n "${tick_fb_pr}" ] && [ "${tick_free_at_read}" = 1 ]; then
			tick_fb_idle="$(_merge_lease_idle_seconds)"
			[ "${tick_fb_idle}" -gt 0 ] || tick_fb_idle=3600
			if [[ "${MERGE_LEASE_UPDATED:-0}" =~ ^[0-9]+$ ]] && [ $(( $(date -u +%s) - 10#${MERGE_LEASE_UPDATED:-0} )) -ge "${tick_fb_idle}" ]; then
				tick_first="${tick_fb_pr}"
				tick_first_gate="${tick_fb_gate}"
				tick_unpark_why="${tick_fb_unpark}"
				tick_first_green=0
				tick_first_fci_green=0
				tick_grant_reason="ready_fallback"
				tick_excluded="$(printf '%s\n' "${tick_excluded}" | tr ',' '\n' | { grep -vxF -- "${tick_fb_pr}" || true; } | sed '/^$/d' | paste -sd, -)"
			fi
		fi
		# Lease scan rotation (Refs #11209): starved-waiter lines; logging only.
		# Skip-held waiters D4 unlabels below (same condition) get no line.
		if [ "${tick_p2}" = 1 ]; then
			tick_starve_d4=""
			if [ -z "${tick_first}" ] && [ "${tick_priority_deferred}" != 1 ] && [ "${tick_queue_empty}" = 1 ] \
				&& [ "${tick_skip_held}" = 1 ] && [ -z "${tick_fb_pr}" ] && [ "${tick_green_wait}" = 0 ]; then
				tick_starve_d4=",$(printf '%s' "${tick_skip_held_prs}" | tr ' ' ',')"
			fi
			_mt_merge_lease_starved_log "${tick_base}" "${tick_base_prs}" "${tick_first}${tick_q_gone}${tick_scan_gone}${tick_starve_d4}" \
				"$([ "${tick_cand_n}" -ge "${tick_max_candidates}" ] && echo 1 || echo 0)" \
				"${_MT_PRIORITY_LANE_DEFER_CSV:-}" "${tick_skip_held_prs}" "${_MT_PRIORITY_LANE_PRS:-}" || true
		fi
		if [ -z "${tick_first}" ] && [ "${tick_priority_deferred}" = 1 ]; then
			_mt_merge_lease_queue_log "${tick_base}" "${tick_prs_json}" - 0 "${tick_excluded}${tick_q_gone}" "${tick_not_ready_n}" || true
			continue
		fi
		if [ -z "${tick_first}" ]; then
			# Issue #10098: a waiter skipped as not ready (tick_fb_pr) keeps its
			# label and is still queued, so D4 does not apply (#11224: nor for a
			# not-ready green un-park waiter, tick_green_wait).
			if [ "${tick_p2}" = 1 ] && [ "${tick_queue_empty}" = 1 ] && [ "${tick_skip_held}" = 1 ] && [ -z "${tick_fb_pr}" ] \
				&& [ "${tick_green_wait}" = 0 ]; then
				# D4: a skip entry blocks a re-grant on the same head, so the tick
				# never grants a skip-held waiter. With no other waiter left it
				# would keep its label, and the sweep skips labelled PRs, so it
				# is unlabelled: the sweep dispatches it again and the update-mode
				# gate (lone-caller rule) decides. Its skip entry stays.
				for tick_skip_pr in ${tick_skip_held_prs}; do
					_merge_lease_unlabel_wait "${tick_skip_pr}"
					tick_q_gone="${tick_q_gone},${tick_skip_pr}"
				done
			fi
			if [ "${tick_skipped_any}" = 0 ]; then
				_mt_log "MERGE_LEASE pr=- base=${tick_base} mode=tick outcome=no_waiter reason=lease_free"
				[ "${tick_metric_ok}" = 1 ] && _merge_lease_metric no_waiter "${tick_base}" "" tick lease_free "" 0 - || true
			else
				# Phase 2: every waiter left was skipped (ineligible or on the skip list).
				_mt_log "MERGE_LEASE pr=- base=${tick_base} mode=tick outcome=no_waiter reason=no_eligible_waiter"
				[ "${tick_metric_ok}" = 1 ] && _merge_lease_metric no_waiter "${tick_base}" "" tick no_eligible_waiter "" 0 - || true
			fi
			_mt_merge_lease_queue_log "${tick_base}" "${tick_prs_json}" - 0 "${tick_excluded}${tick_q_gone}" "${tick_not_ready_n}" || true
			continue
		fi
		# Phase 1: eligible waiters at grant time (the granted PR included;
		# skip-held and ineligible waiters left out). No API call.
		tick_queue_len_field=""
		if [ "${tick_queue_ok}" = 1 ]; then
			tick_queue_len_field=" queue_len=$(_mt_merge_lease_queue_len "$(_merge_lease_queue_order "${tick_base_prs}" "${tick_queue_skips}" "${tick_excluded}" "${_MT_PRIORITY_LANE_PRS}" 2>/dev/null || true)")"
		fi
		tick_first_head="$(jq -r --argjson n "${tick_first}" '[ .[] | select(.number == $n) | .head_sha // "" ][0] // ""' <<< "${tick_base_prs}" 2>/dev/null)"
		tick_paths="$(_merge_lease_pr_paths "${tick_first}" 2>/dev/null || true)"
		# Issue #11224: spend the head's green un-park before the grant write
		# (in memory; a failed write leaves the record as it was).
		# Issue #11787: a final-CI-failed entry spends nothing; the grant write
		# drops it (_merge_lease_skip_block).
		if [ "${tick_green_lib}" = 1 ] && [ "${tick_first_green}" = 1 ] && [ "${tick_first_fci_green}" != 1 ]; then
			_merge_lease_green_unpark_spend "${tick_first}" "${tick_first_head}" || true
		fi
		tick_rc=0
		_merge_lease_write "${tick_base}" held "${tick_first}" "${tick_first_head}" "${tick_paths:-*}" || tick_rc=$?
		if [ "${tick_rc}" -ne 0 ]; then
			_mt_log "MERGE_LEASE pr=${tick_first} base=${tick_base} mode=tick outcome=$([ "${tick_rc}" -eq 3 ] && echo lost_race || echo write_failed) reason=grant"
			[ "${tick_metric_ok}" = 1 ] && _merge_lease_metric "$([ "${tick_rc}" -eq 3 ] && echo lost_race || echo write_failed)" "${tick_base}" "${tick_first}" tick grant "" "${tick_waiters}" - || true
			_mt_merge_lease_queue_log "${tick_base}" "${tick_prs_json}" - 0 "${tick_excluded}" "${tick_not_ready_n}" || true
			continue
		fi
		# Grant time for the metric: the write above, not after unlabel/dispatch.
		tick_grant_ts="$(date -u +%s 2>/dev/null)" || tick_grant_ts=""
		# #10044 G3: the grant un-parked a soft expired/revoked_idle entry (only
		# reached on a confirmed head-gate success); the write kept it as the
		# `_unparked` marker.
		if [ "${tick_unpark_lib}" = 1 ] && [ -n "${tick_unpark_why}" ]; then
			_mt_log "MERGE_LEASE pr=${tick_first} base=${tick_base} mode=tick outcome=unparked reason=head_gate_passed_after_${tick_unpark_why}"
		fi
		# Issue #11224: the grant used the head's one green un-park.
		if [ "${tick_green_lib}" = 1 ] && [ "${tick_first_green}" = 1 ]; then
			if [ "${tick_first_fci_green}" = 1 ]; then
				# Issue #11787: the head's final CI went green after its failure.
				_mt_log "MERGE_LEASE pr=${tick_first} base=${tick_base} mode=tick outcome=unparked reason=final_ci_green_after_failure"
			else
				_mt_log "MERGE_LEASE pr=${tick_first} base=${tick_base} mode=tick outcome=unparked reason=green_after_cap"
			fi
		fi
		# Unlabel before the dispatch: if the dispatch fails, the sweep (which
		# skips labelled waiters) picks the PR up again within 30 minutes.
		_merge_lease_unlabel_wait "${tick_first}"
		tick_gate_field=""
		tick_dispatch_fn="_mt_dispatch_review"
		if [ "${tick_first_gate}" = "judge_decision" ]; then
			tick_gate_field=" gate=judge_decision"
			tick_dispatch_fn="_mt_dispatch_rb_judge"
		else
			# Issue #11331: an approved, green head merges here; a review
			# dispatch on it would take the clean_same_head skip and never
			# merge. Any refusal dispatches as before.
			if _mt_merge_lease_grant_merge "$(jq -c --argjson n "${tick_first}" '[ .[] | select(.number == $n) ][0] // {}' <<< "${tick_base_prs}" 2>/dev/null)" "${tick_base}"; then
				_mt_log "MERGE_LEASE pr=${tick_first} base=${tick_base} mode=tick outcome=granted reason=${tick_grant_reason:-first_in_queue}${tick_queue_len_field}${tick_gate_field}"
				[ "${tick_metric_ok}" = 1 ] && _merge_lease_metric granted "${tick_base}" "${tick_first}" tick "${tick_grant_reason:-first_in_queue}" 0 "${tick_waiters}" "${tick_first}" "${tick_grant_ts}" || true
				_mt_log "MERGE_LEASE pr=${tick_first} base=${tick_base} mode=tick outcome=merged_on_grant reason=head_approved_green method=${_MT_MERGE_ON_GRANT_METHOD} head=${tick_first_head}"
				_mt_merge_lease_queue_log "${tick_base}" "${tick_prs_json}" "${tick_first}" "${tick_grant_ts:-0}" "${tick_excluded:+${tick_excluded},}${tick_first}" "${tick_not_ready_n}" || true
				continue
			fi
			_mt_log "MERGE_LEASE pr=${tick_first} base=${tick_base} mode=tick outcome=merge_on_grant_skipped reason=${_MT_MERGE_ON_GRANT_REASON:-unknown}"
		fi
		if "${tick_dispatch_fn}" "${tick_first}" "$(jq -r --argjson n "${tick_first}" '[ .[] | select(.number == $n) | .head // "" ][0] // ""' <<< "${tick_base_prs}" 2>/dev/null)"; then
			_mt_log "MERGE_LEASE pr=${tick_first} base=${tick_base} mode=tick outcome=granted reason=${tick_grant_reason:-first_in_queue}${tick_queue_len_field}${tick_gate_field}"
			[ "${tick_metric_ok}" = 1 ] && _merge_lease_metric granted "${tick_base}" "${tick_first}" tick "${tick_grant_reason:-first_in_queue}" 0 "${tick_waiters}" "${tick_first}" "${tick_grant_ts}" || true
		else
			_mt_log "MERGE_LEASE pr=${tick_first} base=${tick_base} mode=tick outcome=granted reason=dispatch_failed_sweep_retries${tick_queue_len_field}${tick_gate_field}"
			[ "${tick_metric_ok}" = 1 ] && _merge_lease_metric granted "${tick_base}" "${tick_first}" tick dispatch_failed_sweep_retries 0 "${tick_waiters}" "${tick_first}" "${tick_grant_ts}" || true
		fi
		_mt_merge_lease_queue_log "${tick_base}" "${tick_prs_json}" "${tick_first}" "${tick_grant_ts:-0}" "${tick_excluded:+${tick_excluded},}${tick_first}" "${tick_not_ready_n}" || true
	done < <(jq -r --arg p "refs/${tick_prefix}" '.[] | select(type == "object" and ((.ref // "") | startswith($p))) | .ref' <<< "${tick_refs_json}" 2>/dev/null
		_mt_merge_lease_recordless_bases "${tick_prs_json}" "${tick_refs_json}" "refs/${tick_prefix}")
	return 0
}

# Bases the tick must visit although they have no lease ref yet. Only a grant
# creates the ref, so a waiter labelled before its base's first grant (update
# mode waits with final_ci_pending on a new orchestrator/project-<N> branch)
# was never visited and stayed unmerged with every check green (#12937).
# Input: $1 the open-PR JSON lines, $2 the matching-refs listing (an array),
# $3 the ref prefix (refs/merge-lease/). Output: one ref name per base with an
# open, non-draft waiter and no ref in $2. No API call. Fail-open: bad input
# prints nothing, which is the listing-only tick. The listing goes in through
# a file descriptor, not argv, so a long one cannot hit the per-argument limit.
_mt_merge_lease_recordless_bases()
{
	printf '%s\n' "$1" | jq -rs --slurpfile refs <(printf '%s' "$2") --arg p "$3" --arg l "${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}" \
		'([ ($refs[0] // [])[] | select(type == "object") | .ref ]) as $have
		| [ .[] | select(type == "object" and (.draft // false) == false and ((.base // "") | type == "string" and length > 0))
			| select([ (.labels // [])[] | if type == "object" then .name else . end ] | index($l) != null) | $p + .base ]
		| unique[] | select(. as $r | $have | index($r) == null)' 2>/dev/null || true
}

# Kept-holder re-dispatch switch (issue #10571). On only when
# MERGE_LEASE_HOLDER_REDISPATCH_ENABLED is exactly `true` (the default lives
# here, so a helper run without the workflow env line behaves the same); any
# other value keeps the tick as before. Off, silently, when the staged
# library predates the record marker (_merge_lease_redispatch_block).
_mt_merge_lease_holder_redispatch_on()
{
	[ "${MERGE_LEASE_HOLDER_REDISPATCH_ENABLED:-true}" = "true" ] || return 1
	declare -F _merge_lease_redispatch_block >/dev/null 2>&1 || return 1
	declare -F _merge_lease_holder_paths >/dev/null 2>&1 || return 1
	declare -F _merge_lease_paths_intersect >/dev/null 2>&1 || return 1
	declare -F _merge_lease_write_holders >/dev/null 2>&1
}

# _mt_merge_lease_holder_redispatch <base> <live rows> <gate_ok> <ci_active>
# <heads> <read rows> <released> [<merged>] (issue #10571). A merge-lease holder that
# waited on an earlier holder (`MERGE_LEASE ... mode=merge outcome=wait
# reason=holder_shares_paths`) gets no wait label (_merge_lease_gate_multi),
# so nothing re-dispatched it once that holder left but the 30-minute review
# sweep, while it kept its slot. Called by _mt_merge_lease_tick_multi after
# its release pass. <live rows> are the kept rows in record order;
# <gate_ok>, <ci_active> and <released> are space-padded PR lists, <heads>
# one `pr listed_head head_ref` line per holder the release pass checked, and
# <read rows> the rows as read (for the blocker= field). For each live
# holder H in record order the first check that fails decides:
#   merged_on_hold         H is in <merged> (optional space-padded PR list,
#                          issue #12846): the tick's merge-on-hold call for H
#                          succeeded this tick. No marker write, no dispatch;
#                          H still counts as an earlier holder for the rest;
#   already_dispatched     `H:<listed head>` is in MERGE_LEASE_REDISPATCHED;
#   head_gate_not_success  the release pass read no confirmed pipeline
#                          ai-review/head-gate success on H's listed head
#                          (also: no listing row, Phase 2 off, judge gate);
#   runs_active            the release pass saw CI or a run active on H;
#   still_blocked          an earlier holder in record order shares H's
#                          recorded paths (_merge_lease_paths_intersect with
#                          both heads, as the gate decides; no API read);
#   runs_active            _mt_lease_pr_runs_active (the tick's cached
#                          listing) finds a run, or cannot tell. When nothing
#                          in this tick filled the listing (no merge-queued
#                          PR, no G1/G3 read), this helper fills it (one
#                          listing pass per tick) only for a holder that
#                          waited on an earlier holder: a `H:waited` record
#                          line (written once per hold by the first tick
#                          that saw an earlier holder share H's recorded or
#                          live paths, and dropped by the dispatch), or an
#                          earlier holder this tick released that shared
#                          H's recorded paths. Any other holder gets
#                          "unknown" and the sweep retries, so a
#                          healthy-holder tick still makes no listing
#                          (#10266/#10339). The release pass's head-runs read
#                          (MERGE_LEASE_CI_ACTIVE=false) is not used as
#                          "idle": it reads only AUTO_MERGE_WAIT_WORKFLOWS runs
#                          on the head and cannot see a `[pr:<n>]` review or
#                          final CI dispatched on the default branch (such as
#                          the sweep's), so it would dispatch a second review
#                          (checked before the files read, so a running holder
#                          costs no files read);
#   still_blocked          one live files read of H shares paths with an
#                          earlier holder (a PR that grew onto its paths
#                          after it joined), or that read fails or is empty
#                          (fail closed with a warning: the sweep retries,
#                          as before).
# H's listed head may differ from the head in its row (the row head is
# written before a freshness-sync push); the gate decides on the PR head, so
# the listed head is used and the marker is kept for any head of a holder
# (_merge_lease_redispatch_block).
# Otherwise the marker `H:<listed head>` is written first (one compare-and-swap
# _merge_lease_write_holders; only its winner dispatches, so the three tick
# sites dispatch at most once per (PR, head) per hold), then the review is
# dispatched with _mt_dispatch_review: outcome=dispatched reason=blocker_left,
# with blocker= the earlier holder this tick released that shared H's paths
# (the live list when this tick read it, else the recorded paths), `-` when
# it left earlier. A failed dispatch keeps
# the marker and logs skipped reason=dispatch_failed (the sweep retries, as
# before); a failed or lost marker write does not dispatch, logs the same and
# returns 1 (the caller ends the base for this tick).
# Log (stable): MERGE_LEASE_HOLDER_REDISPATCH pr=<n> base=<b> head=<sha|->
# outcome=dispatched|skipped reason=<token> blocker=<n|->
_mt_merge_lease_holder_redispatch()
{
	local rd_base="$1" rd_rows="$2" rd_gate_ok="${3:- }" rd_ci_active="${4:- }" rd_heads="${5:-}" rd_read_rows="${6:-}" rd_released="${7:- }"
	local rd_merged="${8:- }"
	local rd_line rd_h rd_row_head rd_listed rd_ref rd_reason rd_blocker rd_own rd_live rd_earlier rd_e rd_e_head rd_runs_rc rd_rc
	local rd_r rd_log_head rd_waited rd_flag rd_left
	local -a rd_row_arr=() rd_before=()
	mapfile -t rd_row_arr < <(printf '%s\n' "${rd_rows}" | sed '/^$/d')
	for rd_line in ${rd_row_arr[@]+"${rd_row_arr[@]}"}; do
		read -r rd_h rd_row_head _ <<< "${rd_line}"
		[[ "${rd_h}" =~ ^[1-9][0-9]*$ ]] || continue
		[[ "${rd_row_head}" =~ ^[0-9a-f]{40}$ ]] || rd_row_head=""
		# Earlier holders in record order (the gate's rule), before H is added.
		rd_earlier=(${rd_before[@]+"${rd_before[@]}"})
		rd_before+=("${rd_line}")
		rd_listed=""
		rd_ref=""
		read -r _ rd_listed rd_ref <<< "$(printf '%s\n' "${rd_heads}" | awk -v p="${rd_h}" '$1 == p { print; exit }')"
		[[ "${rd_listed}" =~ ^[0-9a-f]{40}$ ]] || rd_listed=""
		[ "${rd_ref:--}" != "-" ] || rd_ref=""
		rd_log_head="${rd_listed:-${rd_row_head:--}}"
		# Issue #12846: merged on hold this tick; a review dispatch on its
		# approved, unchanged head would take the clean_same_head skip.
		if [[ "${rd_merged}" == *" ${rd_h} "* ]]; then
			_mt_log "MERGE_LEASE_HOLDER_REDISPATCH pr=${rd_h} base=${rd_base} head=${rd_log_head} outcome=skipped reason=merged_on_hold blocker=-"
			continue
		fi
		rd_reason=""
		rd_blocker=""
		rd_live=""
		rd_flag=0
		rd_left=""
		# `H:waited`: an earlier tick saw an earlier holder share H's paths.
		rd_waited=0
		! grep -Fxq -- "${rd_h}:waited" <<< "${MERGE_LEASE_REDISPATCHED:-}" || rd_waited=1
		if [ -n "${rd_listed}" ] && grep -Fxq -- "${rd_h}:${rd_listed}" <<< "${MERGE_LEASE_REDISPATCHED:-}"; then
			rd_reason="already_dispatched"
		elif [ -z "${rd_listed}" ] || [[ "${rd_gate_ok}" != *" ${rd_h} "* ]]; then
			rd_reason="head_gate_not_success"
		elif [[ " ${rd_ci_active} " == *" ${rd_h} "* ]]; then
			rd_reason="runs_active"
		fi
		rd_own="$(_merge_lease_holder_paths "${rd_h}")"
		# Waited marker (whatever the reason below): an earlier holder shares
		# H's recorded paths (2-argument form, no soft probe, no API read).
		if [ "${rd_waited}" = 0 ] && [ "${#rd_earlier[@]}" -gt 0 ]; then
			for rd_e in "${rd_earlier[@]}"; do
				read -r rd_r _ <<< "${rd_e}"
				if _merge_lease_paths_intersect "$(_merge_lease_holder_paths "${rd_r}")" "${rd_own}"; then
					rd_flag=1
					break
				fi
			done
		fi
		if [ -z "${rd_reason}" ] && [ "${#rd_earlier[@]}" -gt 0 ]; then
			for rd_e in "${rd_earlier[@]}"; do
				read -r rd_r rd_e_head _ <<< "${rd_e}"
				[[ "${rd_e_head}" =~ ^[0-9a-f]{40}$ ]] || rd_e_head=""
				MERGE_LEASE_SOFT_SHARED=""
				if _merge_lease_paths_intersect "$(_merge_lease_holder_paths "${rd_r}")" "${rd_own}" "${rd_listed}" "${rd_e_head}"; then
					rd_blocker="${rd_r}"
					break
				fi
			done
			MERGE_LEASE_SOFT_SHARED=""
			[ -z "${rd_blocker}" ] || rd_reason="still_blocked"
		fi
		if [ -z "${rd_reason}" ]; then
			# An earlier holder this tick released that shared H's recorded
			# paths (no API read).
			while IFS= read -r rd_e; do
				read -r rd_r _ <<< "${rd_e}"
				[[ "${rd_r}" =~ ^[1-9][0-9]*$ ]] || continue
				[ "${rd_r}" != "${rd_h}" ] || break
				[[ "${rd_released}" == *" ${rd_r} "* ]] || continue
				if _merge_lease_paths_intersect "$(_merge_lease_holder_paths "${rd_r}")" "${rd_own}"; then
					rd_left="${rd_r}"
					break
				fi
			done <<< "${rd_read_rows}"
			# The tick's listing is read when this tick already has it. It is
			# filled here (_mt_lease_pr_runs_active, once per tick) only for
			# a holder that waited on an earlier holder (`H:waited`, or its
			# blocker was released this tick), so a healthy-holder tick still
			# makes no listing (#10266/#10339). Otherwise the answer is
			# unknown, which counts as active below, and the sweep retries.
			# The head CI read (MERGE_LEASE_CI_ACTIVE) cannot see a review
			# dispatched on the default branch, so it never stands in for it.
			rd_runs_rc=2
			if [ -n "${_MT_LEASE_RUNS_STATE:-}" ] || [ "${rd_waited}" = 1 ] || [ -n "${rd_left}" ]; then
				rd_runs_rc=0
				_mt_lease_pr_runs_active "${rd_h}" "${rd_listed}" || rd_runs_rc=$?
			fi
			# 0 active; 2 unknown counts as active (the #9983 G1 keep rule).
			[ "${rd_runs_rc}" = 1 ] || rd_reason="runs_active"
		fi
		if [ -z "${rd_reason}" ] && [ "${#rd_earlier[@]}" -gt 0 ]; then
			# A PR that grew onto an earlier holder's paths after it joined
			# still waits on it at the gate: one live files read.
			if rd_live="$(_merge_lease_pr_paths "${rd_h}" 2>/dev/null)" && [ -n "${rd_live}" ]; then
				for rd_e in "${rd_earlier[@]}"; do
					read -r rd_r rd_e_head _ <<< "${rd_e}"
					[[ "${rd_e_head}" =~ ^[0-9a-f]{40}$ ]] || rd_e_head=""
					MERGE_LEASE_SOFT_SHARED=""
					if _merge_lease_paths_intersect "$(_merge_lease_holder_paths "${rd_r}")" "${rd_live}" "${rd_listed}" "${rd_e_head}"; then
						rd_blocker="${rd_r}"
						break
					fi
				done
				MERGE_LEASE_SOFT_SHARED=""
				[ -z "${rd_blocker}" ] || { rd_reason="still_blocked"; [ "${rd_waited}" = 1 ] || rd_flag=1; }
			else
				# Fail closed (issue requirement 5): leave the holder as before.
				rd_live=""
				_mt_warn "MERGE_LEASE_HOLDER_REDISPATCH pr=${rd_h} base=${rd_base}: files read failed or empty; not dispatching (the review sweep retries)"
				rd_reason="still_blocked"
			fi
		fi
		if [ -n "${rd_reason}" ]; then
			if [ "${rd_flag}" = 1 ]; then
				# Record `H:waited` once per hold (one compare-and-swap write),
				# so a later tick lists runs for H after its blocker left.
				MERGE_LEASE_REDISPATCHED="$(printf '%s\n%s\n' "${MERGE_LEASE_REDISPATCHED:-}" "${rd_h}:waited" | sed '/^$/d')"
				rd_rc=0
				_merge_lease_write_holders "${rd_base}" "${rd_rows}" || rd_rc=$?
				if [ "${rd_rc}" -ne 0 ]; then
					_mt_warn "MERGE_LEASE_HOLDER_REDISPATCH pr=${rd_h} base=${rd_base}: waited marker write $([ "${rd_rc}" -eq 3 ] && echo lost_race || echo failed) (the review sweep retries)"
					_mt_log "MERGE_LEASE_HOLDER_REDISPATCH pr=${rd_h} base=${rd_base} head=${rd_log_head} outcome=skipped reason=${rd_reason} blocker=${rd_blocker:--}"
					return 1
				fi
			fi
			_mt_log "MERGE_LEASE_HOLDER_REDISPATCH pr=${rd_h} base=${rd_base} head=${rd_log_head} outcome=skipped reason=${rd_reason} blocker=${rd_blocker:--}"
			continue
		fi
		# blocker=: an earlier holder (read order) this tick released that
		# shared H's paths (the live list when read above, else the recorded
		# paths; no soft probe, this only names the holder in the log line);
		# `-` when it left in an earlier tick.
		while IFS= read -r rd_e; do
			read -r rd_r _ <<< "${rd_e}"
			[[ "${rd_r}" =~ ^[1-9][0-9]*$ ]] || continue
			[ "${rd_r}" != "${rd_h}" ] || break
			[[ "${rd_released}" == *" ${rd_r} "* ]] || continue
			if _merge_lease_paths_intersect "$(_merge_lease_holder_paths "${rd_r}")" "${rd_live:-${rd_own}}"; then
				rd_blocker="${rd_r}"
				break
			fi
		done <<< "${rd_read_rows}"
		# Merge queue controller Phase 3 (issue #12389): an owned holder's
		# re-dispatch is left to the controller (no marker write, no dispatch).
		if [ -n "${rd_listed}" ] && declare -F _mc_owns_enabled >/dev/null 2>&1 && _mc_owns_enabled \
			&& _mc_owns "${rd_base}" - - - "${rd_h}" "${rd_listed}"; then
			_mt_log "MERGE_CONTROLLER_STANDDOWN actor=lease_tick pr=${rd_h}"
			continue
		fi
		# Marker first: only the compare-and-swap winner dispatches. The
		# dispatch consumes H's `waited` marker.
		MERGE_LEASE_REDISPATCHED="$(printf '%s\n%s\n' "${MERGE_LEASE_REDISPATCHED:-}" "${rd_h}:${rd_listed}" | { grep -Fxv -- "${rd_h}:waited" || true; } | sed '/^$/d')"
		rd_rc=0
		_merge_lease_write_holders "${rd_base}" "${rd_rows}" || rd_rc=$?
		if [ "${rd_rc}" -ne 0 ]; then
			_mt_warn "MERGE_LEASE_HOLDER_REDISPATCH pr=${rd_h} base=${rd_base}: marker write $([ "${rd_rc}" -eq 3 ] && echo lost_race || echo failed); not dispatching (the review sweep retries)"
			_mt_log "MERGE_LEASE_HOLDER_REDISPATCH pr=${rd_h} base=${rd_base} head=${rd_log_head} outcome=skipped reason=dispatch_failed blocker=${rd_blocker:--}"
			return 1
		fi
		if _mt_dispatch_review "${rd_h}" "${rd_ref:-${rd_listed}}"; then
			_mt_log "MERGE_LEASE_HOLDER_REDISPATCH pr=${rd_h} base=${rd_base} head=${rd_log_head} outcome=dispatched reason=blocker_left blocker=${rd_blocker:--}"
		else
			_mt_warn "MERGE_LEASE_HOLDER_REDISPATCH pr=${rd_h} base=${rd_base}: review dispatch failed (the review sweep retries)"
			_mt_log "MERGE_LEASE_HOLDER_REDISPATCH pr=${rd_h} base=${rd_base} head=${rd_log_head} outcome=skipped reason=dispatch_failed blocker=${rd_blocker:--}"
		fi
	done
	return 0
}

# Multi-holder lease tick for one base (merge-lease-parallel Phase 5, Refs
# #9781). Called by _mt_merge_lease_tick after the record is read and the
# Phase 2 skip list pruned, when the staged library has the Phase 5 helpers and
# MERGE_LEASE_MAX_HOLDERS > 1 or the record lists 2+ live holders.
# Args: <base> <open-PR rows ($1 of the tick)> <max holders> <tick_p2>
# <login> <metric_ok> <waiters>.
# Release pass: every holder row of a held record (expired rows included)
# gets the single-holder checks with its own head and times: expired; Phase 2
# revocation and idle test (tick_p2); closed (live read when missing from the
# listing). Each release is its own compare-and-swap write that keeps the
# other holders (_merge_lease_rows_without: a released primary promotes the
# oldest-acquired holder; one holder left is written in the v1 shape with its
# own expiry) or frees the lease (_merge_lease_write released) when none is
# left; an expired or revoked holder gets a skip entry. A failed or lost write
# ends this base for this tick. Kept holders log outcome=held
# reason=holder_open holders=<n>.
# Grant pass: while fewer than <max holders> hold the lease, the Phase 2
# candidate loop (queue order, skip list, eligibility with unlabel, 10
# candidates shared) also requires the waiter's paths to be disjoint from
# every live holder (_merge_lease_paths_intersect with both heads, so the
# Phase 4 soft class applies; unreadable files count as `*`). An overlapping
# waiter keeps its label and logs outcome=skipped reason=holder_shares_paths
# blocker=<holder>. A grant onto a free lease writes the single-holder record
# (_merge_lease_write); otherwise the waiter is added as a holder. Then
# unlabel and dispatch as the single-holder tick; the line ends holders=<n>.
# API (§14): per holder and per grant as the single-holder tick, plus one
# files read per waiter tested for overlap (within the 10-candidate cap).
# Issue #9983: as the single-holder tick (see its header): G1/G2/G3 keep a
# holder whose runs are queued, kept holders log reason=holder_runs_active
# holders=<n>, skip entries carry the release reason, and a soft entry's
# waiter is reached as a candidate (still ineligible: label kept,
# reason=skip_head_unchanged). Same budget: one head_sha read per holder and
# the tick's one cached listing pass.
# Issue #11263: as the single-holder tick's G2 note, kept holders log
# reason=holder_final_ci_green or holder_recent_run_completed; neither counts
# as CI-active for the kept-holder re-dispatch below.
# Issue #11419: as the single-holder tick, a holder kept by the infra re-run
# hold logs reason=final_ci_infra_rerun holders=<n> (checked first); it counts
# as CI-active, so it is not re-dispatched.
# Issue #10571: after the outcome=held lines (and before the grant pass, so
# also with every slot taken) each kept live holder gets one
# MERGE_LEASE_HOLDER_REDISPATCH line, and a holder that no earlier holder
# blocks any more is re-dispatched (_mt_merge_lease_holder_redispatch).
# API: none for a holder blocked by its recorded paths or already
# dispatched, except one compare-and-swap write per hold for the first tick
# that sees it blocked (`redispatch=<pr>:waited`); the tick's cached run
# listing, filled here (once per tick) only for a holder that waited on an
# earlier holder, otherwise read only when this tick already filled it
# (without it the holder is left to the review sweep), before any files
# read; at most one
# files read per idle holder whose recorded
# paths share nothing with an earlier holder; per dispatch one
# compare-and-swap write and one workflow dispatch.
# Issue #12846: as the single-holder tick's merge on hold. The release pass
# marks a holder green from its eligibility call (no API call); after that
# holder's `outcome=held ... holders=<n>` line the kept-holder loop runs
# _mt_merge_lease_grant_merge on its listed row (merged_on_hold /
# merge_on_hold_skipped lines), and a merged holder is not re-dispatched
# (MERGE_LEASE_HOLDER_REDISPATCH ... reason=merged_on_hold).
# Fail-open: every failure logs and returns 0.
_mt_merge_lease_tick_multi()
{
	local tm_base="$1" tm_prs_json="$2" tm_max="$3" tm_p2="$4" tm_login="$5" tm_metric_ok="$6" tm_waiters="$7"
	local tm_rows="" tm_line tm_h tm_h_head tm_h_exp tm_h_acq tm_h_upd tm_now tm_reason tm_listed_row tm_listed_head tm_title tm_draft
	local tm_since tm_idle_s tm_ci_active tm_skip_head tm_new_rows tm_rc tm_count=0 tm_outcome tm_base_prs tm_excluded=""
	local tm_merged="false" tm_holder_state=""
	local tm_queue_skips tm_skip_pr tm_skip_held=0 tm_skip_held_prs="" tm_starve_d4="" tm_skipped_any=0 tm_cand_n=0 tm_granted=0 tm_queue_empty=0
	local tm_first tm_first_row tm_first_head tm_first_paths tm_blocker tm_skip_why tm_grant_ts tm_new_row
	local tm_max_candidates=10 tm_queue_len_field="" tm_rel_held=""
	# Priority lane (issue #10048), as in _mt_merge_lease_tick.
	local tm_lane_exclude tm_priority_deferred=0
	# Hold labels (Refs #9969): newline-separated label names from the listing.
	local tm_holder_labels="" tm_first_labels=""
	# Issue #9987: as tick_first_gate in _mt_merge_lease_tick.
	local tm_first_gate="" tm_gate_field="" tm_dispatch_fn=""
	# Issue #9983: holders kept by a live run, three-field skip entries, and
	# the candidate's soft-entry flag.
	local tm_runs_active_prs=" " tm_runs_rc=0 tm_skip3=0 tm_first_soft=0 tm_held_why
	# Issue #11263: holders kept by green required checks or a recently
	# completed run (held reason only; not CI-active for the re-dispatch).
	local tm_final_ci_green_prs=" " tm_recent_run_prs=" " tm_last_done=0 tm_idle_now=0
	# Issue #11419: holders kept while an infra final-CI re-run is pending.
	local tm_infra_rerun_prs=" "
	declare -F _merge_lease_skips_hard >/dev/null 2>&1 && declare -F _merge_lease_skips_soft >/dev/null 2>&1 && tm_skip3=1
	# Issue #10044: as the single-holder tick's tick_unpark_lib.
	local tm_unpark_lib=0 tm_unpark_why="" tm_rel_token=""
	# Issue #10241 (G4): waiters whose `ai/issue-<n>` source issue is closed as not planned.
	local tm_not_planned=""
	[ "${tm_skip3}" = 1 ] && declare -F _merge_lease_skip_release_token >/dev/null 2>&1 \
		&& declare -F _merge_lease_skip_reason_is_soft >/dev/null 2>&1 && tm_unpark_lib=1
	# Issue #11224: as the single-holder tick's tick_green_lib.
	local tm_green_lib=0 tm_green_due="" tm_green_kept="" tm_read_holder_prs="" tm_hard_skips_all=""
	local tm_first_green=0 tm_green_wait=0
	local tm_first_cxl=false
	# Issue #11787: as the single-holder tick's tick_fci_lib.
	local tm_fci_lib=0 tm_fci_due="" tm_fci_kept="" tm_first_fci_green=0
	if [ "${tm_unpark_lib}" = 1 ] && declare -F _merge_lease_green_unpark_due >/dev/null 2>&1 \
		&& declare -F _merge_lease_green_unpark_confirmed >/dev/null 2>&1 \
		&& declare -F _merge_lease_green_unpark_spend >/dev/null 2>&1 \
		&& declare -F _merge_lease_green_unpark_enabled >/dev/null 2>&1 && _merge_lease_green_unpark_enabled; then
		tm_green_lib=1
		declare -F _merge_lease_final_ci_green_due >/dev/null 2>&1 && tm_fci_lib=1
	fi
	# Issue #10098: as the single-holder tick's tick_ready_on/tick_conflict_on.
	local tm_ready_on=0 tm_conflict_on=0 tm_first_confirmed="false" tm_fb_pr="" tm_fb_gate="" tm_fb_paths="" tm_fb_used=0
	local tm_fb_take=0 tm_fci_dispatched=0 tm_grant_reason="" tm_released=0 tm_read_count=0 tm_read_newest=0 tm_fb_idle=0
	local tm_conflict_prs="" tm_fb_since=0 tm_conflict_excl=""
	# Issue #10571: release-pass facts for the kept-holder re-dispatch
	# (_mt_merge_lease_holder_redispatch); no extra call fills them.
	local tm_rd_gate_ok=" " tm_rd_ci_active=" " tm_rd_heads="" tm_rd_read_rows="" tm_rd_released=" " tm_rd_head_ref=""
	# Issue #12846: holders read approved and green in the release pass, and
	# holders whose merge call succeeded this tick (space-padded PR lists).
	local tm_mh_green=" " tm_mh_merged=" " tm_mh_row="" tm_mh_head=""
	# The ready-waiter scan's answer for this base (0 found, 1 none, empty not
	# run yet): computed once and reused for every conflicting holder.
	local tm_rwe_result=""
	# Issue #11420: hand not-ready waiters back, as the single-holder tick.
	local tm_nr_on=0 tm_nr_class="" tm_nr_keep=1
	if [ "${tm_skip3}" = 1 ] && declare -F _merge_lease_pr_ready >/dev/null 2>&1 \
		&& declare -F _merge_lease_ready_grant_enabled >/dev/null 2>&1 && _merge_lease_ready_grant_enabled; then
		tm_ready_on=1
	fi
	if [ "${tm_ready_on}" = 1 ] && declare -F _merge_lease_not_ready_class >/dev/null 2>&1 \
		&& declare -F _merge_lease_queue_ready_only_enabled >/dev/null 2>&1 && _merge_lease_queue_ready_only_enabled; then
		tm_nr_on=1
	fi
	if [ "${tm_skip3}" = 1 ] && declare -F _merge_lease_pr_ready >/dev/null 2>&1 \
		&& declare -F _merge_lease_conflict_release_enabled >/dev/null 2>&1 && _merge_lease_conflict_release_enabled \
		&& declare -F _merge_lease_label_conflict_released >/dev/null 2>&1; then
		tm_conflict_on=1
	fi
	local -a tm_row_arr=()
	[ "${MERGE_LEASE_STATE}" = "held" ] && tm_rows="${MERGE_LEASE_HOLDER_ALL_ROWS:-}"
	# Phase 1 MERGE_LEASE_QUEUE line (written by the caller from these).
	_MT_LEASE_QUEUE_ROWS="${tm_rows}"
	_MT_LEASE_QUEUE_GONE=""
	_MT_LEASE_QUEUE_NOT_READY=0
	mapfile -t tm_row_arr < <(printf '%s\n' "${tm_rows}" | sed '/^$/d')
	tm_rd_read_rows="${tm_rows}"
	# Issue #11224: the PRs holding a row in the record as read.
	if [ "${tm_green_lib}" = 1 ]; then
		[ "${MERGE_LEASE_STATE:-}" != "held" ] || tm_read_holder_prs="${MERGE_LEASE_PR:-}"
		tm_read_holder_prs="${tm_read_holder_prs} $(printf '%s\n' "${tm_rows}" | awk 'NF { print $1 }' | tr '\n' ' ')"
	fi
	# Issue #10098 (D8): holders at read and their newest acquired/updated
	# time, for ready_fallback (no record field is added).
	tm_read_count="${#tm_row_arr[@]}"
	tm_read_newest="$(printf '%s\n' "${tm_rows}" | awk '{ for (i = 4; i <= 5; i++) if ($i ~ /^[0-9]+$/ && $i + 0 > m) m = $i + 0 } END { print m + 0 }' 2>/dev/null)" || tm_read_newest=0
	[[ "${tm_read_newest}" =~ ^[0-9]+$ ]] || tm_read_newest=0
	for tm_line in ${tm_row_arr[@]+"${tm_row_arr[@]}"}; do
		read -r tm_h tm_h_head tm_h_exp tm_h_acq tm_h_upd <<< "${tm_line}"
		[[ "${tm_h}" =~ ^[1-9][0-9]*$ ]] || continue
		[ "${tm_h_head}" != "-" ] || tm_h_head=""
		tm_reason=""
		tm_merged="false"
		tm_listed_row=""
		tm_listed_head=""
		if [ "${tm_p2}" = 1 ]; then
			tm_listed_row="$(printf '%s\n' "${tm_prs_json}" | jq -c --argjson n "${tm_h}" --arg b "${tm_base}" 'select(type == "object" and .number == $n and .base == $b)' 2>/dev/null | head -n1)" || tm_listed_row=""
			tm_listed_head="$(jq -r '.head_sha // ""' <<< "${tm_listed_row:-null}" 2>/dev/null)" || tm_listed_head=""
		fi
		tm_now="$(date -u +%s)"
		if [ "${tm_h_exp}" -le "${tm_now}" ]; then
			tm_reason="expired"
		elif [ "${tm_p2}" = 1 ] && [ -n "${tm_listed_row}" ]; then
			tm_title="$(jq -r '.title // ""' <<< "${tm_listed_row}" 2>/dev/null)" || tm_title=""
			tm_draft="$(jq -r '.draft // false' <<< "${tm_listed_row}" 2>/dev/null)" || tm_draft="false"
			tm_holder_labels="$(jq -r '[ (.labels // [])[] | if type == "object" then .name else . end ] | join("\n")' <<< "${tm_listed_row}" 2>/dev/null)" || tm_holder_labels=""
			tm_since="$((10#${tm_h_upd:-0}))"
			[ "$((10#${tm_h_acq:-0}))" -le "${tm_since}" ] || tm_since="$((10#${tm_h_acq:-0}))"
			if ! _merge_lease_pr_eligible "${tm_h}" "${tm_listed_head}" "${tm_title}" "${tm_draft}" "${tm_base}" "${tm_login}" "${tm_since}" "${tm_holder_labels}"; then
				tm_reason="revoked_${MERGE_LEASE_INELIGIBLE_REASON:-no_head_gate}"
				# #9983 G1: a `[pr:<n>]` review dispatch on the default branch in
				# the cached listing keeps it; an unknown listing keeps it too.
				if [ "${tm_reason}" = "revoked_no_head_gate" ] && [ "${MERGE_LEASE_HEAD_RUNS_READ:-false}" = "true" ]; then
					tm_runs_rc=0
					_mt_lease_pr_runs_active "${tm_h}" "${tm_listed_head}" || tm_runs_rc=$?
					case "${tm_runs_rc}" in
						0) tm_reason=""; tm_runs_active_prs="${tm_runs_active_prs}${tm_h} " ;;
						1) ;;
						*) tm_reason="" ;;
					esac
				fi
			elif [ -n "${tm_login}" ]; then
				# Issue #10571: this call's head-gate and CI answers, for the
				# kept-holder re-dispatch below (no extra call).
				if [ "${MERGE_LEASE_ELIGIBLE_GATE:-}" = "head_gate" ] && [ "${MERGE_LEASE_GATE_CONFIRMED:-false}" = "true" ]; then
					tm_rd_gate_ok="${tm_rd_gate_ok}${tm_h} "
				fi
				# Issue #12846: as the single-holder tick's tick_mh_green.
				if [ "${MERGE_LEASE_REQUIRED_CHECKS_GREEN:-false}" = "true" ] && [ "${MERGE_LEASE_ELIGIBLE_GATE:-}" = "head_gate" ] \
					&& [ "${MERGE_LEASE_INFRA_RERUN_HELD:-false}" != "true" ] && [ "${MERGE_LEASE_CI_ACTIVE:-}" != "true" ]; then
					tm_mh_green="${tm_mh_green}${tm_h} "
				fi
				if [ "${MERGE_LEASE_CI_ACTIVE:-}" = "true" ] \
					|| { [ "${MERGE_LEASE_CI_ACTIVE:-}" = "unknown" ] && [ "${MERGE_LEASE_HEAD_RUNS_READ:-false}" = "true" ]; }; then
					tm_rd_ci_active="${tm_rd_ci_active}${tm_h} "
				fi
				tm_rd_head_ref="$(jq -r '.head // ""' <<< "${tm_listed_row}" 2>/dev/null)" || tm_rd_head_ref=""
				[[ "${tm_rd_head_ref}" =~ ^[A-Za-z0-9._/-]+$ ]] || tm_rd_head_ref="-"
				tm_rd_heads+="${tm_h} ${tm_listed_head:--} ${tm_rd_head_ref}"$'\n'
				# #9983 G1/G4: kept past the head-gate grace by a live run.
				if [ "${MERGE_LEASE_HEAD_RUNS_READ:-false}" = "true" ] && [ "${MERGE_LEASE_CI_ACTIVE:-}" = "true" ]; then
					tm_runs_active_prs="${tm_runs_active_prs}${tm_h} "
				fi
				# Issue #11419: as the single-holder tick (CI active, so no re-dispatch).
				if [ "${MERGE_LEASE_INFRA_RERUN_HELD:-false}" = "true" ]; then
					tm_infra_rerun_prs="${tm_infra_rerun_prs}${tm_h} "
				fi
				tm_idle_s="$(_merge_lease_idle_seconds)"
				tm_idle_now="$(date -u +%s)"
				if [ "${tm_idle_s}" -gt 0 ] && [ "${tm_since}" -gt 0 ] && [ $(( tm_idle_now - tm_since )) -ge "${tm_idle_s}" ]; then
					if [ "${MERGE_LEASE_REQUIRED_CHECKS_GREEN:-false}" = "true" ]; then
						# Issue #11263: as the single-holder tick.
						tm_final_ci_green_prs="${tm_final_ci_green_prs}${tm_h} "
					else
					tm_ci_active="${MERGE_LEASE_CI_ACTIVE:-unknown}"
					tm_last_done="${MERGE_LEASE_HEAD_LAST_RUN_COMPLETED_EPOCH:-0}"
					if [ "${tm_ci_active}" = "unknown" ] && [ "${MERGE_LEASE_HEAD_RUNS_READ:-false}" != "true" ] \
						&& [[ "${tm_listed_head}" =~ ^[0-9a-f]{40}$ ]]; then
						PR_CHECKS_REPOSITORY="${MT_REPO}" _pr_head_ci_runs_pending "${tm_listed_head}" || true
						if [ "${PR_CHECKS_RUNS_READ:-}" = "true" ]; then
							tm_ci_active="false"
							[ "${PR_CHECKS_RUNS_PENDING_LIVE:-${PR_CHECKS_RUNS_PENDING:-0}}" -eq 0 ] || tm_ci_active="true"
							tm_last_done="${PR_CHECKS_RUNS_LAST_COMPLETED_EPOCH:-0}"
						fi
					fi
					[[ "${tm_last_done}" =~ ^[0-9]+$ ]] || tm_last_done=0
					case "${tm_ci_active}" in
						true) tm_runs_active_prs="${tm_runs_active_prs}${tm_h} " ;;
						false)
							# Issue #11263: as the single-holder tick (completed
							# after updated=/acquired=, or within the idle time of now).
							if [ "$((10#${tm_last_done}))" -gt 0 ] \
								&& { [ "$((10#${tm_last_done}))" -gt "${tm_since}" ] || [ $(( tm_idle_now - 10#${tm_last_done} )) -lt "${tm_idle_s}" ]; }; then
								tm_recent_run_prs="${tm_recent_run_prs}${tm_h} "
							else
							tm_runs_rc=0
							_mt_lease_pr_runs_active "${tm_h}" "${tm_listed_head}" || tm_runs_rc=$?
							case "${tm_runs_rc}" in
								0) tm_runs_active_prs="${tm_runs_active_prs}${tm_h} " ;;
								1) tm_reason="revoked_idle" ;;
							esac
							fi
							;;
					esac
					fi
				fi
				# Issue #10098 step 5: as the single-holder tick; the waiter scan
				# leaves out every holder.
				if [ -z "${tm_reason}" ] && [ "${tm_conflict_on}" = 1 ] \
					&& ! _merge_lease_has_conflict_released_label "${tm_holder_labels}"; then
					tm_conflict_prs="$(printf '%s\n' "${tm_prs_json}" | jq -sc --arg b "${tm_base}" '[ .[] | select(type == "object" and .base == $b) ]' 2>/dev/null)" || tm_conflict_prs="[]"
					tm_conflict_excl="$(printf '%s\n' "${tm_rows}" | awk 'NF { print $1 }' | paste -sd, -)"
					if [ -n "$(_merge_lease_queue_order "${tm_conflict_prs}" "$(_merge_lease_skips_hard "${MERGE_LEASE_SKIPS:-}")" "${tm_conflict_excl}" 2>/dev/null || true)" ]; then
						_merge_lease_pr_mergeable "${tm_h}" "${tm_listed_head}" || true
						if [ "${MERGE_LEASE_PR_MERGEABLE:-unknown}" = "false" ]; then
							if [ -z "${tm_rwe_result}" ]; then
								tm_rwe_result=1
								_mt_merge_lease_ready_waiter_exists "${tm_base}" "${tm_conflict_prs}" "${tm_conflict_excl}" "${tm_login}" && tm_rwe_result=0
							fi
							if [ "${tm_rwe_result}" = 0 ] && _merge_lease_label_conflict_released "${tm_h}"; then
								tm_reason="released_conflict"
							fi
						fi
					fi
				fi
			fi
		elif ! printf '%s\n' "${tm_prs_json}" | jq -e --argjson n "${tm_h}" 'select(type == "object" and .number == $n)' >/dev/null 2>&1; then
			tm_holder_state="$(gh_retry _safe_gh_jq "repos/${MT_REPO}/pulls/${tm_h}" --jq '"\(.state // "") \(if (.merged_at // null) != null then "true" else "false" end)"' 2>/dev/null | tail -n1)"
			if [ "${tm_holder_state%% *}" = "closed" ]; then
				tm_reason="holder_closed"
				[ "${tm_holder_state##* }" != "true" ] || tm_merged="true"
			fi
		fi
		[ -n "${tm_reason}" ] || continue
		# Issue #11331: as the single-holder tick, no stale release token.
		tm_rel_token=""
		if [ "${tm_p2}" = 1 ] && [ "${tm_reason}" != "holder_closed" ]; then
			tm_skip_head="${tm_listed_head:-${tm_h_head}}"
			if [[ "${tm_skip_head}" =~ ^[0-9a-f]{40}$ ]]; then
				if [ "${tm_unpark_lib}" = 1 ]; then
					# #10044 G2: a head that already used its un-park stays hard.
					tm_rel_token="$(_merge_lease_skip_release_token "${tm_h}" "${tm_skip_head}" "${tm_reason}")" || tm_rel_token="${tm_reason}"
					MERGE_LEASE_SKIPS="$(printf '%s\n%s\n' "${MERGE_LEASE_SKIPS:-}" "${tm_h}:${tm_skip_head}:${tm_rel_token:-${tm_reason}}" | sed '/^$/d')"
				else
					MERGE_LEASE_SKIPS="$(printf '%s\n%s\n' "${MERGE_LEASE_SKIPS:-}" "${tm_h}:${tm_skip_head}$([ "${tm_skip3}" = 1 ] && printf ':%s' "${tm_reason}")" | sed '/^$/d')"
				fi
			fi
		fi
		tm_new_rows="$(_merge_lease_rows_without "${tm_h}" "${tm_rows}")"
		tm_rc=0
		if [ -z "${tm_new_rows}" ]; then
			_merge_lease_write "${tm_base}" released "${tm_h}" "${tm_h_head}" "" || tm_rc=$?
		else
			_merge_lease_write_holders "${tm_base}" "${tm_new_rows}" || tm_rc=$?
		fi
		if [ "${tm_rc}" -ne 0 ]; then
			# Issue #10098: as the single-holder tick, an unreleased holder
			# does not keep the one-time conflict-released marker.
			if [ "${tm_reason}" = "released_conflict" ] && declare -F _merge_lease_unlabel_conflict_released >/dev/null 2>&1 \
				&& _mt_merge_lease_conflict_unlabel_due "${tm_rc}" "${tm_h}"; then
				_merge_lease_unlabel_conflict_released "${tm_h}"
			fi
			tm_outcome="write_failed"
			[ "${tm_rc}" -eq 3 ] && tm_outcome="lost_race"
			_mt_log "MERGE_LEASE pr=${tm_h} base=${tm_base} mode=tick outcome=${tm_outcome} reason=${tm_reason}"
			[ "${tm_metric_ok}" = 1 ] && _merge_lease_metric "${tm_outcome}" "${tm_base}" "${tm_h}" tick "${tm_reason}" "" "${tm_waiters}" "${tm_h}" || true
			return 0
		fi
		tm_rel_held="$(_merge_lease_metric_hold_seconds "${tm_h_acq:-0}" 2>/dev/null)" || tm_rel_held=""
		_mt_log "MERGE_LEASE pr=${tm_h} base=${tm_base} mode=tick outcome=released reason=${tm_reason} held_s=${tm_rel_held:--} merged=${tm_merged}"
		# Issue #11331: as the single-holder tick.
		if [ "${tm_reason}" = "revoked_idle" ]; then
			_mt_merge_lease_requeue_released "${tm_h}" "${tm_listed_head}" "${tm_base}" "${tm_listed_row}" "${tm_rel_token:-${tm_reason}}"
		fi
		tm_released=1
		tm_rd_released="${tm_rd_released}${tm_h} "
		[ "${tm_metric_ok}" = 1 ] && _merge_lease_metric released "${tm_base}" "${tm_h}" tick "${tm_reason}" "$(_merge_lease_metric_hold_seconds "${tm_h_acq:-0}" 2>/dev/null)" "${tm_waiters}" "${tm_h}" "" "${tm_merged}" || true
		tm_rows="${tm_new_rows}"
		_MT_LEASE_QUEUE_ROWS="${tm_rows}"
	done
	# Every expired row was released above, so the rows left are live.
	mapfile -t tm_row_arr < <(printf '%s\n' "${tm_rows}" | sed '/^$/d')
	tm_count="${#tm_row_arr[@]}"
	for tm_line in ${tm_row_arr[@]+"${tm_row_arr[@]}"}; do
		read -r tm_h _ _ tm_h_acq _ <<< "${tm_line}"
		tm_excluded="${tm_excluded:+${tm_excluded},}${tm_h}"
		tm_held_why="holder_open"
		case "${tm_runs_active_prs}" in
			*" ${tm_h} "*) tm_held_why="holder_runs_active" ;;
			*)
				# Issue #11263: green required checks, then a recently completed run.
				case "${tm_final_ci_green_prs}" in
					*" ${tm_h} "*) tm_held_why="holder_final_ci_green" ;;
					*)
						case "${tm_recent_run_prs}" in
							*" ${tm_h} "*) tm_held_why="holder_recent_run_completed" ;;
						esac
						;;
				esac
				;;
		esac
		# Issue #11419: the infra re-run hold wins over every other held reason.
		case "${tm_infra_rerun_prs}" in
			*" ${tm_h} "*) tm_held_why="final_ci_infra_rerun" ;;
		esac
		_mt_log "MERGE_LEASE pr=${tm_h} base=${tm_base} mode=tick outcome=held reason=${tm_held_why} holders=${tm_count}"
		[ "${tm_metric_ok}" = 1 ] && _merge_lease_metric held "${tm_base}" "${tm_h}" tick "${tm_held_why}" "$(_merge_lease_metric_hold_seconds "${tm_h_acq:-0}" 2>/dev/null)" "${tm_waiters}" "${tm_h}" || true
		# Issue #12846: merge on hold, as the single-holder tick.
		if [ "${tm_p2}" = 1 ] && [[ "${tm_mh_green}" == *" ${tm_h} "* ]]; then
			tm_mh_row="$(printf '%s\n' "${tm_prs_json}" | jq -c --argjson n "${tm_h}" --arg b "${tm_base}" 'select(type == "object" and .number == $n and .base == $b)' 2>/dev/null | head -n1)" || tm_mh_row=""
			tm_mh_head="$(jq -r '.head_sha // ""' <<< "${tm_mh_row:-null}" 2>/dev/null)" || tm_mh_head=""
			if [ -z "${tm_mh_row}" ]; then
				:
			elif declare -F _mc_owns_enabled >/dev/null 2>&1 && _mc_owns_enabled \
				&& _mc_owns "${tm_base}" "$(jq -r '.head_repo // "-"' <<< "${tm_mh_row}" 2>/dev/null)" - - "${tm_h}" "${tm_mh_head}"; then
				_mt_log "MERGE_LEASE pr=${tm_h} base=${tm_base} mode=tick outcome=merge_on_hold_skipped reason=merge_controller_owns"
			elif _mt_merge_lease_grant_merge "${tm_mh_row}" "${tm_base}"; then
				_mt_log "MERGE_LEASE pr=${tm_h} base=${tm_base} mode=tick outcome=merged_on_hold reason=head_approved_green method=${_MT_MERGE_ON_GRANT_METHOD} head=${tm_mh_head}"
				tm_mh_merged="${tm_mh_merged}${tm_h} "
			else
				_mt_log "MERGE_LEASE pr=${tm_h} base=${tm_base} mode=tick outcome=merge_on_hold_skipped reason=${_MT_MERGE_ON_GRANT_REASON:-unknown}"
			fi
		fi
	done
	# Issue #10571: re-dispatch a kept holder no earlier holder blocks any more
	# (also when every slot is taken). A failed or lost marker write ends this
	# base, as every other failed write in this tick does.
	if [ "${tm_count}" -gt 0 ] && _mt_merge_lease_holder_redispatch_on; then
		_mt_merge_lease_holder_redispatch "${tm_base}" "${tm_rows}" "${tm_rd_gate_ok}" "${tm_rd_ci_active}${tm_runs_active_prs}" \
			"${tm_rd_heads}" "${tm_rd_read_rows}" "${tm_rd_released}" "${tm_mh_merged}" || return 0
	fi
	[ "${tm_count}" -lt "${tm_max}" ] || return 0
	tm_base_prs="$(printf '%s\n' "${tm_prs_json}" | jq -sc --arg b "${tm_base}" '[ .[] | select(type == "object" and .base == $b) ]' 2>/dev/null || echo '[]')"
	# Issue #10241 (G4): one batched source-issue read for this base (fail open).
	if [ "${tm_p2}" = 1 ] && declare -F _merge_lease_not_planned_source_prs >/dev/null 2>&1 \
		&& declare -F _merge_lease_source_issue_guard_enabled >/dev/null 2>&1 && _merge_lease_source_issue_guard_enabled; then
		tm_not_planned="$(_merge_lease_not_planned_source_prs "${tm_base_prs}" "${tm_base}")" || tm_not_planned=""
	fi
	tm_queue_skips=""
	tm_hard_skips_all=""
	if [ "${tm_p2}" = 1 ] && [ -n "${MERGE_LEASE_SKIPS:-}" ]; then
		tm_queue_skips="${MERGE_LEASE_SKIPS}"
		# #9983 G5: only hard entries pass a waiter over.
		[ "${tm_skip3}" = 1 ] && tm_queue_skips="$(_merge_lease_skips_hard "${MERGE_LEASE_SKIPS}")"
		# #10044: a live holder's retained `_unparked` marker never makes it a
		# skip-held waiter (holders are excluded from the queue anyway).
		# An awk failure keeps the unfiltered list (fail closed: parked waiters
		# stay parked).
		if [ -n "${tm_queue_skips}" ] && [ -n "${tm_rows}" ]; then
			local tm_queue_unheld=""
			if tm_queue_unheld="$(awk -F: 'NR == FNR { if ($1 != "") held[$1] = 1; next } $0 != "" && !($1 in held)' \
				<(printf '%s\n' "${tm_rows}" | awk 'NF { print $1 }') - <<< "${tm_queue_skips}" 2>/dev/null)"; then
				tm_queue_skips="${tm_queue_unheld}"
			fi
		fi
		# Issue #11224: as the single-holder tick (the rotation probe keeps
		# the list above; a filter failure un-parks nobody).
		tm_hard_skips_all="${tm_queue_skips}"
		if [ "${tm_green_lib}" = 1 ] && [ -n "${tm_queue_skips}" ]; then
			tm_green_due="$(_merge_lease_green_unpark_due "${tm_read_holder_prs}")" || tm_green_due=""
			if [ -n "${tm_green_due}" ]; then
				if tm_green_kept="$(awk -F: 'NR == FNR { if ($0 != "") due[$0] = 1; next } $0 != "" && !(($1 ":" $2) in due)' \
					<(printf '%s\n' "${tm_green_due}") - <<< "${tm_queue_skips}" 2>/dev/null)"; then
					tm_queue_skips="${tm_green_kept}"
				else
					tm_green_due=""
				fi
			fi
		fi
		# Issue #11787: final-CI-failed entries, as the single-holder tick.
		if [ "${tm_fci_lib}" = 1 ] && [ -n "${tm_queue_skips}" ]; then
			tm_fci_due="$(_merge_lease_final_ci_green_due "${tm_read_holder_prs}")" || tm_fci_due=""
			if [ -n "${tm_fci_due}" ]; then
				if tm_fci_kept="$(awk -F: 'NR == FNR { if ($0 != "") due[$0] = 1; next } $0 != "" && !(($1 ":" $2) in due)' \
					<(printf '%s\n' "${tm_fci_due}") - <<< "${tm_queue_skips}" 2>/dev/null)"; then
					tm_queue_skips="${tm_fci_kept}"
				else
					tm_fci_due=""
				fi
			fi
		fi
		while IFS= read -r tm_skip_pr; do
			[[ "${tm_skip_pr}" =~ ^[1-9][0-9]*$ ]] || continue
			tm_skipped_any=1
			tm_skip_held=1
			tm_skip_held_prs="${tm_skip_held_prs:+${tm_skip_held_prs} }${tm_skip_pr}"
			_mt_log "MERGE_LEASE pr=${tm_skip_pr} base=${tm_base} mode=tick outcome=skipped reason=skip_head_unchanged"
			[ "${tm_metric_ok}" = 1 ] && _merge_lease_metric skipped "${tm_base}" "${tm_skip_pr}" tick skip_head_unchanged "" "${tm_waiters}" - || true
		done < <(jq -r --arg l "${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}" --arg s "${tm_queue_skips}" \
			'($s | split("\n") | map(select(length > 0) | split(":")[0:2] | join(":"))) as $sk | .[] | select(type == "object" and (.draft // false) == false)
			| select([ (.labels // [])[] | if type == "object" then .name else . end ] | index($l) != null)
			| .number as $n | (.head_sha // "") as $hs | select(($sk | index("\($n):\($hs)")) != null) | $n' <<< "${tm_base_prs}" 2>/dev/null)
	fi
	_mt_priority_lane_prepare "${tm_prs_json}"
	_MT_PRIORITY_LANE_DEFER_CSV=""
	[ "${tm_p2}" = 1 ] && _mt_priority_lane_defer_for_base "${tm_base_prs}"
	# Lease scan rotation (Refs #11209): visited-waiter notes for this base.
	_MT_LEASE_SCAN_SEEN=""
	while [ "${tm_count}" -lt "${tm_max}" ]; do
		# Issue #10098: the candidate cap is checked here so an empty queue or
		# the cap can still take the ready_fallback pick once (tm_fb_take).
		tm_fb_take=0
		tm_grant_reason=""
		tm_first=""
		if [ "${tm_cand_n}" -lt "${tm_max_candidates}" ]; then
			tm_lane_exclude="${tm_excluded}"
			[ -z "${_MT_PRIORITY_LANE_DEFER_CSV}" ] || tm_lane_exclude="${tm_excluded:+${tm_excluded},}${_MT_PRIORITY_LANE_DEFER_CSV}"
			tm_first="$(_merge_lease_queue_first "${tm_base_prs}" "" "${tm_queue_skips}" "${tm_lane_exclude}" "${_MT_PRIORITY_LANE_PRS}")"
			if [ -z "${tm_first}" ]; then
				# Empty only because of priority-lane deferrals: no queue-empty handling.
				if [ -n "${_MT_PRIORITY_LANE_DEFER_CSV}" ] \
					&& [ -n "$(_merge_lease_queue_first "${tm_base_prs}" "" "${tm_queue_skips}" "${tm_excluded}" "${_MT_PRIORITY_LANE_PRS}")" ]; then
					tm_priority_deferred=1
				else
					tm_queue_empty=1
				fi
			fi
		fi
		if [ -z "${tm_first}" ]; then
			# Step 4 (D8): no waiter was ready, no grant or release this tick, a
			# slot was free at read, and nothing touched the record or a holder
			# row for MERGE_LEASE_IDLE_MINUTES (0 means 60).
			tm_fb_since="$((10#${MERGE_LEASE_UPDATED:-0}))"
			[ "${tm_read_newest}" -le "${tm_fb_since}" ] || tm_fb_since="${tm_read_newest}"
			tm_fb_idle="$(_merge_lease_idle_seconds)"
			[ "${tm_fb_idle}" -gt 0 ] || tm_fb_idle=3600
			if [ -n "${tm_fb_pr}" ] && [ "${tm_fb_used}" = 0 ] && [ "${tm_granted}" -eq 0 ] && [ "${tm_released}" = 0 ] \
				&& [ "${tm_read_count}" -lt "${tm_max}" ] && [ $(( $(date -u +%s) - tm_fb_since )) -ge "${tm_fb_idle}" ]; then
				tm_fb_used=1
				tm_fb_take=1
				tm_grant_reason="ready_fallback"
				tm_first="${tm_fb_pr}"
			else
				break
			fi
		fi
		tm_cand_n=$((tm_cand_n + 1))
		tm_excluded="${tm_excluded:+${tm_excluded},}${tm_first}"
		tm_first_row="$(jq -c --argjson n "${tm_first}" '[ .[] | select(.number == $n) ][0] // {}' <<< "${tm_base_prs}" 2>/dev/null)" || tm_first_row="{}"
		tm_first_head="$(jq -r '.head_sha // ""' <<< "${tm_first_row}" 2>/dev/null)" || tm_first_head=""
		# Merge queue controller Phase 3 (issue #12389): an owned waiter is
		# left to the controller (already in tm_excluded; keeps its label).
		if [ "${tm_fb_take}" != 1 ] && declare -F _mc_owns_enabled >/dev/null 2>&1 && _mc_owns_enabled \
			&& _mc_owns "${tm_base}" "$(jq -r '.head_repo // "-"' <<< "${tm_first_row}" 2>/dev/null)" - - "${tm_first}" "${tm_first_head}"; then
			_mt_log "MERGE_CONTROLLER_STANDDOWN actor=lease_tick_multi pr=${tm_first}"
			continue
		fi
		tm_first_labels="$(jq -r '[ (.labels // [])[] | if type == "object" then .name else . end ] | join("\n")' <<< "${tm_first_row}" 2>/dev/null)" || tm_first_labels=""
		tm_first_gate=""
		tm_first_soft=0
		tm_unpark_why=""
		if [ "${tm_p2}" = 1 ] && [ "${tm_skip3}" = 1 ] && [[ "${tm_first_head}" =~ ^[0-9a-f]{40}$ ]] \
			&& grep -Eq -- "^${tm_first}:${tm_first_head}(:|\$)" <<< "$(_merge_lease_skips_soft "${MERGE_LEASE_SKIPS:-}")"; then
			tm_first_soft=1
			# #10044 G3: the soft entry's reason, for the un-park log line.
			if [ "${tm_unpark_lib}" = 1 ]; then
				tm_unpark_why="$({ grep -E -- "^${tm_first}:${tm_first_head}:" <<< "$(_merge_lease_skips_soft "${MERGE_LEASE_SKIPS:-}")" || true; } | tail -n1 | cut -d: -f3)"
				case "${tm_unpark_why}" in
					expired|revoked_idle) ;;
					*) tm_unpark_why="" ;;
				esac
			fi
		fi
		# Issue #11224: a due green un-park entry, as the single-holder tick
		# (never for the ready fallback pick).
		tm_first_green=0
		tm_first_fci_green=0
		if [ "${tm_fb_take}" = 0 ] && [ "${tm_first_soft}" = 0 ] && [ -n "${tm_green_due}" ] && [[ "${tm_first_head}" =~ ^[0-9a-f]{40}$ ]] \
			&& grep -qxF -- "${tm_first}:${tm_first_head}" <<< "${tm_green_due}"; then
			tm_first_soft=1
			tm_first_green=1
		fi
		# Issue #11787: a final-CI-failed entry on this head, without the spend.
		if [ "${tm_fb_take}" = 0 ] && [ "${tm_first_soft}" = 0 ] && [ -n "${tm_fci_due}" ] && [[ "${tm_first_head}" =~ ^[0-9a-f]{40}$ ]] \
			&& grep -qxF -- "${tm_first}:${tm_first_head}" <<< "${tm_fci_due}"; then
			tm_first_soft=1
			tm_first_green=1
			tm_first_fci_green=1
		fi
		# Issue #10241 (G4): an orphan of an unblock re-issue is unlabelled and skipped.
		if [ "${tm_p2}" = 1 ] && [ -n "${tm_not_planned}" ] && grep -qx -- "${tm_first}" <<< "${tm_not_planned}"; then
			tm_skipped_any=1
			_merge_lease_unlabel_wait "${tm_first}"
			_MT_LEASE_QUEUE_GONE="${_MT_LEASE_QUEUE_GONE},${tm_first}"
			_mt_log "MERGE_LEASE pr=${tm_first} base=${tm_base} mode=tick outcome=skipped reason=source_issue_not_planned"
			[ "${tm_metric_ok}" = 1 ] && _merge_lease_metric skipped "${tm_base}" "${tm_first}" tick source_issue_not_planned "" "${tm_waiters}" - || true
			_mt_merge_lease_scan_note "${tm_first}" source_issue_not_planned -
			continue
		fi
		# #9983 G5: a soft entry clears only on a confirmed head-gate success.
		if [ "${tm_fb_take}" = 0 ] && [ "${tm_p2}" = 1 ] && { ! _merge_lease_pr_eligible "${tm_first}" "${tm_first_head}" \
			"$(jq -r '.title // ""' <<< "${tm_first_row}" 2>/dev/null)" "$(jq -r '.draft // false' <<< "${tm_first_row}" 2>/dev/null)" \
			"${tm_base}" "${tm_login}" "" "${tm_first_labels}" \
			|| { [ "${tm_first_soft}" = 1 ] && [ "${MERGE_LEASE_GATE_CONFIRMED:-false}" != "true" ]; } \
			|| { [ "${tm_first_green}" = 1 ] && ! _merge_lease_green_unpark_confirmed "${tm_first_head}"; } \
			|| { [ "${tm_first_fci_green}" = 1 ] && { [ "${MERGE_LEASE_CI_ACTIVE:-}" = "true" ] || ! _mt_merge_lease_fci_checks_read_ok; }; }; }; then
			tm_skip_why="${MERGE_LEASE_INELIGIBLE_REASON:-no_head_gate}"
			tm_skipped_any=1
			# A confirmed head-gate success clears the soft entry (G5); a waiter
			# still ineligible for another reason takes the normal path below.
			# Issue #11224: a green un-park waiter always stays held here.
			if { [ "${tm_first_soft}" = 1 ] && [ "${MERGE_LEASE_GATE_CONFIRMED:-false}" != "true" ]; } \
				|| [ "${tm_first_green}" = 1 ]; then
				# #9983 G5: still held back by its soft entry; keeps its label.
				tm_skip_held=1
				tm_skip_held_prs="${tm_skip_held_prs:+${tm_skip_held_prs} }${tm_first}"
				_mt_log "MERGE_LEASE pr=${tm_first} base=${tm_base} mode=tick outcome=skipped reason=skip_head_unchanged"
				[ "${tm_metric_ok}" = 1 ] && _merge_lease_metric skipped "${tm_base}" "${tm_first}" tick skip_head_unchanged "" "${tm_waiters}" - || true
				_mt_merge_lease_scan_note "${tm_first}" skip_head_unchanged -
				continue
			fi
			_merge_lease_unlabel_wait "${tm_first}"
			_MT_LEASE_QUEUE_GONE="${_MT_LEASE_QUEUE_GONE},${tm_first}"
			_mt_log "MERGE_LEASE pr=${tm_first} base=${tm_base} mode=tick outcome=skipped reason=${tm_skip_why}"
			[ "${tm_metric_ok}" = 1 ] && _merge_lease_metric skipped "${tm_base}" "${tm_first}" tick "${tm_skip_why}" "" "${tm_waiters}" - || true
			_mt_merge_lease_scan_note "${tm_first}" "${tm_skip_why}" -
			continue
		fi
		tm_first_confirmed="false"
		# Issue #12227: only from this iteration's eligibility call.
		tm_first_cxl=false
		if [ "${tm_fb_take}" = 0 ] && [ "${tm_p2}" = 1 ]; then tm_first_cxl="${MERGE_LEASE_FINAL_CI_CANCELLED_HELD:-false}"; fi
		if [ "${tm_fb_take}" = 1 ]; then
			tm_first_gate="${tm_fb_gate}"
			tm_first_paths="${tm_fb_paths}"
		else
			if [ "${tm_p2}" = 1 ]; then tm_first_gate="${MERGE_LEASE_ELIGIBLE_GATE:-}"; tm_first_confirmed="${MERGE_LEASE_GATE_CONFIRMED:-false}"; fi
			tm_first_paths="$(_merge_lease_pr_paths "${tm_first}" 2>/dev/null)" || tm_first_paths="*"
		fi
		[ -n "${tm_first_paths}" ] || tm_first_paths="*"
		tm_blocker=""
		for tm_line in ${tm_row_arr[@]+"${tm_row_arr[@]}"}; do
			# The fallback pick already passed this check this tick.
			[ "${tm_fb_take}" = 0 ] || break
			read -r tm_h tm_h_head _ <<< "${tm_line}"
			[ "${tm_h_head}" != "-" ] || tm_h_head=""
			if _merge_lease_paths_intersect "$(_merge_lease_holder_paths "${tm_h}")" "${tm_first_paths}" "${tm_first_head}" "${tm_h_head}"; then
				tm_blocker="${tm_h}"
				break
			fi
		done
		MERGE_LEASE_SOFT_SHARED=""
		if [ -n "${tm_blocker}" ]; then
			# Keeps its label: the next tick tries again once that holder leaves.
			tm_skipped_any=1
			_mt_log "MERGE_LEASE pr=${tm_first} base=${tm_base} mode=tick outcome=skipped reason=holder_shares_paths blocker=${tm_blocker}"
			[ "${tm_metric_ok}" = 1 ] && _merge_lease_metric skipped "${tm_base}" "${tm_first}" tick holder_shares_paths "" "${tm_waiters}" "${tm_blocker}" || true
			_mt_merge_lease_scan_note "${tm_first}" holder_shares_paths -
			continue
		fi
		# Issue #10098: readiness last, so pulls/<pr> is read only for a
		# candidate that passed every other check; as the single-holder tick.
		if [ "${tm_fb_take}" = 0 ] && [ "${tm_ready_on}" = 1 ] && [ "${tm_p2}" = 1 ] && [ "${tm_first_confirmed}" = "true" ] \
			&& ! _mt_merge_lease_pr_ready_cached "${tm_first}" "${tm_first_head}" "${tm_base}"; then
			tm_skip_why="${MERGE_LEASE_NOT_READY_REASON:-final_ci_pending}"
			tm_skipped_any=1
			_mt_log "MERGE_LEASE pr=${tm_first} base=${tm_base} mode=tick outcome=skipped reason=${tm_skip_why}"
			[ "${tm_metric_ok}" = 1 ] && _merge_lease_metric skipped "${tm_base}" "${tm_first}" tick "${tm_skip_why}" "" "${tm_waiters}" - || true
			_mt_merge_lease_scan_note "${tm_first}" "${tm_skip_why}" "${MERGE_LEASE_FINAL_CI_STATE:-}"
			# Issue #11224 (D5): a green un-park waiter is never the fallback.
			[ "${tm_first_green}" != 1 ] || tm_green_wait=1
			# Issue #11420: the hand-back class (as the single-holder tick).
			# Issue #11779: ai:acceptance-unmet no longer selects a class here.
			tm_nr_class=""
			if [ "${tm_nr_on}" = 1 ] && [ "${tm_first_green}" != 1 ]; then
				tm_nr_class="$(_merge_lease_not_ready_class "${tm_first_labels}" "${tm_skip_why}" "${MERGE_LEASE_FINAL_CI_STATE:-}" \
					"$(jq -r '.head_repo // ""' <<< "${tm_first_row}" 2>/dev/null)" "${MT_REPO:-}")" || tm_nr_class=""
			fi
			tm_nr_keep=1
			MT_LEASE_FINAL_CI_DECISION=""
			case "${tm_nr_class}" in
				""|final_ci_missing)
					if [ "${tm_skip_why}" = "final_ci_pending" ] && [ "${tm_fci_dispatched}" = 0 ] \
						&& _mt_merge_lease_ready_final_ci "${tm_first}" "${tm_first_head}" \
							"$(jq -r '.head // ""' <<< "${tm_first_row}" 2>/dev/null)" "$(jq -r '.head_repo // ""' <<< "${tm_first_row}" 2>/dev/null)"; then
						tm_fci_dispatched=1
					elif [ "${MT_LEASE_FINAL_CI_GATE_HELD:-0}" = 1 ]; then
						# Issue #10266: a release gate holds every full run this tick.
						tm_fci_dispatched=1
					elif [ -n "${tm_nr_class}" ] && _mt_merge_lease_final_ci_handback_due; then
						# Issue #11420 (D2): the final-CI sweep owns this head (its
						# runs listing was read; no run in flight).
						tm_nr_keep=0
					fi
					;;
				*) tm_nr_keep=0 ;;
			esac
			if [ "${tm_nr_keep}" = 0 ] && _mt_merge_lease_not_ready_handback "${tm_first}" "${tm_base}" "${tm_nr_class}"; then
				_MT_LEASE_QUEUE_GONE="${_MT_LEASE_QUEUE_GONE},${tm_first}"
				_MT_LEASE_QUEUE_NOT_READY=$((_MT_LEASE_QUEUE_NOT_READY + 1))
			elif [ -z "${tm_fb_pr}" ] && [ "${tm_first_green}" != 1 ] && [ "${tm_first_cxl}" != "true" ]; then
				# Issue #12227: a final_ci_cancelled waiter is never the ready
				# fallback (as the single-holder tick).
				tm_fb_pr="${tm_first}"
				tm_fb_gate="${tm_first_gate}"
				tm_fb_paths="${tm_first_paths}"
			fi
			continue
		fi
		# Phase 1: eligible waiters at grant time (the candidate included;
		# holders, skip-held and unlabelled ineligible waiters left out).
		tm_queue_len_field=""
		if declare -F _merge_lease_queue_order >/dev/null 2>&1; then
			tm_queue_len_field=" queue_len=$(_mt_merge_lease_queue_len "$(_merge_lease_queue_order "${tm_base_prs}" "${tm_queue_skips}" \
				"$(printf '%s\n' "${tm_rows}" | awk 'NF { print $1 }' | paste -sd, -)${_MT_LEASE_QUEUE_GONE}" "${_MT_PRIORITY_LANE_PRS}" 2>/dev/null || true)")"
		fi
		tm_now="$(date -u +%s)"
		[[ "${tm_first_head}" =~ ^[0-9a-f]{40}$ ]] && tm_new_row="${tm_first} ${tm_first_head}" || tm_new_row="${tm_first} -"
		tm_new_row="${tm_new_row} $((tm_now + $(_merge_lease_ttl_seconds))) ${tm_now} ${tm_now}"
		# Issue #11224: spend the head's green un-park before the grant write.
		if [ "${tm_green_lib}" = 1 ] && [ "${tm_first_green}" = 1 ] && [ "${tm_first_fci_green}" != 1 ]; then
			_merge_lease_green_unpark_spend "${tm_first}" "${tm_first_head}" || true
		fi
		tm_rc=0
		if [ "${tm_count}" -eq 0 ]; then
			_merge_lease_write "${tm_base}" held "${tm_first}" "${tm_first_head}" "${tm_first_paths}" || tm_rc=$?
		else
			_merge_lease_holder_paths_set "${tm_first}" "${tm_first_paths}"
			_merge_lease_write_holders "${tm_base}" "$(printf '%s\n%s\n' "${tm_rows}" "${tm_new_row}" | sed '/^$/d')" || tm_rc=$?
		fi
		if [ "${tm_rc}" -ne 0 ]; then
			tm_outcome="write_failed"
			[ "${tm_rc}" -eq 3 ] && tm_outcome="lost_race"
			_mt_log "MERGE_LEASE pr=${tm_first} base=${tm_base} mode=tick outcome=${tm_outcome} reason=grant"
			[ "${tm_metric_ok}" = 1 ] && _merge_lease_metric "${tm_outcome}" "${tm_base}" "${tm_first}" tick grant "" "${tm_waiters}" - || true
			return 0
		fi
		tm_grant_ts="$(date -u +%s 2>/dev/null)" || tm_grant_ts=""
		# #10044 G3: as the single-holder tick.
		if [ "${tm_unpark_lib}" = 1 ] && [ -n "${tm_unpark_why}" ]; then
			_mt_log "MERGE_LEASE pr=${tm_first} base=${tm_base} mode=tick outcome=unparked reason=head_gate_passed_after_${tm_unpark_why}"
		fi
		# Issue #11224: as the single-holder tick.
		if [ "${tm_green_lib}" = 1 ] && [ "${tm_first_green}" = 1 ]; then
			if [ "${tm_first_fci_green}" = 1 ]; then
				# Issue #11787: the head's final CI went green after its failure.
				_mt_log "MERGE_LEASE pr=${tm_first} base=${tm_base} mode=tick outcome=unparked reason=final_ci_green_after_failure"
			else
				_mt_log "MERGE_LEASE pr=${tm_first} base=${tm_base} mode=tick outcome=unparked reason=green_after_cap"
			fi
		fi
		_merge_lease_holder_paths_set "${tm_first}" "${tm_first_paths}"
		tm_rows="$(printf '%s\n%s\n' "${tm_rows}" "${tm_new_row}" | sed '/^$/d')"
		_MT_LEASE_QUEUE_ROWS="${tm_rows}"
		tm_row_arr+=("${tm_new_row}")
		tm_count=$((tm_count + 1))
		tm_granted=$((tm_granted + 1))
		_merge_lease_unlabel_wait "${tm_first}"
		tm_gate_field=""
		tm_dispatch_fn="_mt_dispatch_review"
		if [ "${tm_first_gate}" = "judge_decision" ]; then
			tm_gate_field=" gate=judge_decision"
			tm_dispatch_fn="_mt_dispatch_rb_judge"
		else
			# Issue #11331: as the single-holder tick.
			if _mt_merge_lease_grant_merge "$(jq -c --argjson n "${tm_first}" '[ .[] | select(.number == $n) ][0] // {}' <<< "${tm_base_prs}" 2>/dev/null)" "${tm_base}"; then
				_mt_log "MERGE_LEASE pr=${tm_first} base=${tm_base} mode=tick outcome=granted reason=${tm_grant_reason:-first_in_queue}${tm_queue_len_field} holders=${tm_count}${tm_gate_field}"
				[ "${tm_metric_ok}" = 1 ] && _merge_lease_metric granted "${tm_base}" "${tm_first}" tick "${tm_grant_reason:-first_in_queue}" 0 "${tm_waiters}" "${tm_first}" "${tm_grant_ts}" || true
				_mt_log "MERGE_LEASE pr=${tm_first} base=${tm_base} mode=tick outcome=merged_on_grant reason=head_approved_green method=${_MT_MERGE_ON_GRANT_METHOD} head=${tm_first_head}"
				continue
			fi
			_mt_log "MERGE_LEASE pr=${tm_first} base=${tm_base} mode=tick outcome=merge_on_grant_skipped reason=${_MT_MERGE_ON_GRANT_REASON:-unknown}"
		fi
		if "${tm_dispatch_fn}" "${tm_first}" "$(jq -r '.head // ""' <<< "${tm_first_row}" 2>/dev/null)"; then
			_mt_log "MERGE_LEASE pr=${tm_first} base=${tm_base} mode=tick outcome=granted reason=${tm_grant_reason:-first_in_queue}${tm_queue_len_field} holders=${tm_count}${tm_gate_field}"
			[ "${tm_metric_ok}" = 1 ] && _merge_lease_metric granted "${tm_base}" "${tm_first}" tick "${tm_grant_reason:-first_in_queue}" 0 "${tm_waiters}" "${tm_first}" "${tm_grant_ts}" || true
		else
			_mt_log "MERGE_LEASE pr=${tm_first} base=${tm_base} mode=tick outcome=granted reason=dispatch_failed_sweep_retries${tm_queue_len_field} holders=${tm_count}${tm_gate_field}"
			[ "${tm_metric_ok}" = 1 ] && _merge_lease_metric granted "${tm_base}" "${tm_first}" tick dispatch_failed_sweep_retries 0 "${tm_waiters}" "${tm_first}" "${tm_grant_ts}" || true
		fi
	done
	# Lease scan rotation (Refs #11209): as the single-holder tick, one
	# dispatch-only probe past the cap while the dispatch budget is unused.
	if [ "${tm_p2}" = 1 ] && [ "${tm_ready_on}" = 1 ] && [ "${tm_fci_dispatched}" = 0 ] && [ "${tm_cand_n}" -ge "${tm_max_candidates}" ]; then
		tm_lane_exclude="${tm_excluded}${_MT_LEASE_QUEUE_GONE}"
		[ -z "${_MT_PRIORITY_LANE_DEFER_CSV}" ] || tm_lane_exclude="${tm_lane_exclude},${_MT_PRIORITY_LANE_DEFER_CSV}"
		# Issue #11224: the unfiltered hard list, as before the green un-park.
		if _mt_merge_lease_rotation_probe "${tm_base}" "${tm_base_prs}" "${tm_hard_skips_all}" "${tm_lane_exclude}" \
			"${_MT_PRIORITY_LANE_PRS:-}" "${tm_login}" "${tm_not_planned}" "${tm_rows}"; then
			tm_fci_dispatched=1
		fi
	fi
	# Lease scan rotation (Refs #11209): starved-waiter lines; logging only.
	# Skip-held waiters D4 unlabels below (same condition) get no line.
	if [ "${tm_p2}" = 1 ]; then
		tm_starve_d4=""
		if [ "${tm_granted}" -eq 0 ] && [ "${tm_queue_empty}" = 1 ] && [ "${tm_skip_held}" = 1 ] && [ -z "${tm_fb_pr}" ] \
			&& [ "${tm_green_wait}" = 0 ]; then
			tm_starve_d4=",$(printf '%s' "${tm_skip_held_prs}" | tr ' ' ',')"
		fi
		_mt_merge_lease_starved_log "${tm_base}" "${tm_base_prs}" "$(printf '%s\n' "${tm_rows}" | awk 'NF { print $1 }' | paste -sd, -)${_MT_LEASE_QUEUE_GONE}${tm_starve_d4}" \
			"$([ "${tm_cand_n}" -ge "${tm_max_candidates}" ] && echo 1 || echo 0)" \
			"${_MT_PRIORITY_LANE_DEFER_CSV:-}" "${tm_skip_held_prs}" "${_MT_PRIORITY_LANE_PRS:-}" || true
	fi
	[ "${tm_granted}" -eq 0 ] || return 0
	if [ "${tm_p2}" = 1 ] && [ "${tm_queue_empty}" = 1 ] && [ "${tm_skip_held}" = 1 ] && [ -z "${tm_fb_pr}" ] \
		&& [ "${tm_green_wait}" = 0 ]; then
		# D4, as the single-holder tick: hand skip-held waiters back to the sweep
		# (not while a not-ready waiter, tm_fb_pr, keeps its label; #10098;
		# nor a not-ready green un-park waiter, tm_green_wait; #11224).
		for tm_skip_pr in ${tm_skip_held_prs}; do
			_merge_lease_unlabel_wait "${tm_skip_pr}"
			_MT_LEASE_QUEUE_GONE="${_MT_LEASE_QUEUE_GONE},${tm_skip_pr}"
		done
	fi
	[ "${tm_count}" -eq 0 ] || return 0
	# Waiters held back by the priority lane: the lease stays free (issue #10048).
	[ "${tm_priority_deferred}" = 0 ] || return 0
	if [ "${tm_skipped_any}" = 0 ]; then
		_mt_log "MERGE_LEASE pr=- base=${tm_base} mode=tick outcome=no_waiter reason=lease_free"
		[ "${tm_metric_ok}" = 1 ] && _merge_lease_metric no_waiter "${tm_base}" "" tick lease_free "" 0 - || true
	else
		_mt_log "MERGE_LEASE pr=- base=${tm_base} mode=tick outcome=no_waiter reason=no_eligible_waiter"
		[ "${tm_metric_ok}" = 1 ] && _merge_lease_metric no_waiter "${tm_base}" "" tick no_eligible_waiter "" 0 - || true
	fi
	return 0
}

# _mt_merge_lease_ready_final_ci <pr> <head_sha> <head_ref> <head_repo>
# (issue #10098 step 3): for a waiter skipped with final_ci_pending whose
# ci/final status is absent (MERGE_LEASE_FINAL_CI_STATE=absent), reads the
# final-CI runs on its head once (the endpoint _pr_ensure_final_ci uses) and,
# only when there is no run at all (`dispatch no_run`: none queued, running or
# completed) or, since issue #12119, every run on the head was cancelled or hit
# startup_failure and there are at most 2 of them (`dispatch only_unfinished`
# with _merge_lease_final_ci_cancelled_retry_ok), calls _pr_ensure_final_ci
# with that listing (no second read; its own dedupe and REVIEW_FINAL_CI lines
# apply). Fork heads (<head_repo> other
# than MT_REPO) are never dispatched. 0 only when it dispatched; 1 otherwise
# (fail-open: the review sweep still dispatches as before). The caller makes
# at most one dispatch per base per tick.
# Release-gate hold (issue #10266): when this tick's lease run cache is filled
# (_MT_LEASE_RUNS_STATE=ok) it is passed as PR_FINAL_CI_RELEASE_GATE_RUNS_JSON,
# so a full final CI waits while a test-and-mark-stable.yml run is active
# (outcome deferred, return 1: the next tick decides again). The cache is
# never filled for the hold: issue #10266 allows no added API call per tick.
# It is filled only by an earlier step of the same tick (holder revoke / idle
# checks, a non-empty priority lane, the release pass); every other tick,
# including the common healthy-holder tick and a free lease with an empty
# merge-train queue, and a failed listing (state "failed") pass
# PR_FINAL_CI_RELEASE_GATE_RUNS_UNREAD=1: a full-suite dispatch then logs
# `RELEASE_GATE_FINAL_CI_HOLD outcome=runs_unread pr= head=` and dispatches as
# before (fail-open); docs-only and sync-quick dispatches log no hold line.
# Issue #10339 checked whether MT_INFLIGHT_RUNS_ALL_JSON could stand in for an
# unfilled cache: it cannot, because every in-shell listing seeds the cache
# right away (_mt_lease_runs_seed), so a tick whose cache is not "ok" has no
# complete listing to reuse. The healthy-holder tick and the empty-queue free
# lease stay runs_unread; holding them needs an added per-tick API call, which
# issue #10266 rules out.
# With RELEASE_GATE_FINAL_CI_HOLD_MAX_MINUTES at 0 (hold off) no hold line is
# logged. Sets
# MT_LEASE_FINAL_CI_GATE_HELD=1 (0 otherwise, reset on every call) when the
# gate held the dispatch, so both callers stop trying later waiters of that
# base in this tick, as after a dispatch (no further reads).
# Issue #11420: sets MT_LEASE_FINAL_CI_DECISION (empty otherwise, reset on
# every call) to the runs-listing decision once the head's runs were read
# (`exists in_flight`, `dispatch no_run`, ...), so the not-ready hand-back can
# tell an in-flight run (ci/final stays absent until the run ends) from a head
# the lease will not dispatch (_mt_merge_lease_final_ci_handback_due).
# Issue #12275 (Refs #12239): a finished run that never posted ci/final
# (`exists success|failure`, ci/final absent, the newest run on the head
# updated 30+ minutes ago, from the listing already read) gets one forced
# full-suite dispatch per head (PR_FINAL_CI_FORCE_REASON=unposted). The
# `redispatch=<pr>:<head>:unposted` marker is written to the merge-lease
# record first (_merge_lease_final_ci_force_mark), so only the
# compare-and-swap winner dispatches; a release-gate deferral drops it again.
# When the marker is already there (spent), no record can carry it, or the
# forced call did not dispatch, MT_LEASE_FINAL_CI_UNPOSTED_DUE=1 (0 otherwise,
# reset on every call) and the waiter is handed back. One
# `MERGE_LEASE pr= base= mode=tick outcome=final_ci_force reason=<dispatched|
# spent|lost_race|write_failed|no_record|gate_held|not_dispatched> head=` line.
MT_LEASE_FINAL_CI_GATE_HELD=0
MT_LEASE_FINAL_CI_DECISION=""
MT_LEASE_FINAL_CI_UNPOSTED_DUE=0
_mt_merge_lease_ready_final_ci()
{
	local rfc_pr="${1:-}" rfc_sha="${2:-}" rfc_ref="${3:-}" rfc_repo="${4:-}" rfc_wf="${REVIEW_FINAL_CI_WORKFLOW:-}" rfc_runs="" rfc_decision=""
	local rfc_gate_runs="" rfc_gate_unread="" rfc_force=""
	MT_LEASE_FINAL_CI_GATE_HELD=0
	MT_LEASE_FINAL_CI_DECISION=""
	MT_LEASE_FINAL_CI_UNPOSTED_DUE=0
	[ -n "${rfc_wf}" ] || return 1
	[ "${MERGE_LEASE_FINAL_CI_STATE:-}" = "absent" ] || return 1
	[ -n "${MT_REPO:-}" ] && [ "${rfc_repo}" = "${MT_REPO}" ] || return 1
	declare -F _pr_ensure_final_ci >/dev/null 2>&1 || return 1
	[ -n "${PR_FINAL_CI_JQ_DECISION_DEF:-}" ] || return 1
	[[ "${rfc_wf}" =~ ^[A-Za-z0-9._-]+\.ya?ml$ ]] || return 1
	[[ "${rfc_pr}" =~ ^[1-9][0-9]*$ ]] && [[ "${rfc_sha}" =~ ^[0-9a-f]{40}$ ]] || return 1
	[[ "${rfc_ref}" =~ ^[A-Za-z0-9._/-]+$ ]] && [[ "${rfc_ref}" != *..* ]] && [[ "${rfc_ref}" != -* ]] || return 1
	rfc_runs="$(gh_retry _safe_gh_jq "repos/${MT_REPO}/actions/workflows/${rfc_wf}/runs?head_sha=${rfc_sha}&per_page=20" 2>/dev/null)" || return 1
	rfc_decision="$(printf '%s' "${rfc_runs}" | jq -r --arg path ".github/workflows/${rfc_wf}" --arg sha "${rfc_sha}" "${PR_FINAL_CI_JQ_DECISION_DEF}"' _pr_final_ci_decision' 2>/dev/null | tail -n1)" || return 1
	MT_LEASE_FINAL_CI_DECISION="${rfc_decision}"
	case "${rfc_decision}" in
		"dispatch no_run") ;;
		"dispatch only_unfinished")
			# Issue #12119: every run on the head was cancelled or hit
			# startup_failure (at most 2); start one more. From the third, or
			# with a library that lacks the helper, keep today's return 1.
			declare -F _merge_lease_final_ci_cancelled_retry_ok >/dev/null 2>&1 || return 1
			_merge_lease_final_ci_cancelled_retry_ok "${rfc_runs}" "${rfc_sha}" "${rfc_wf}" || return 1
			;;
		"exists success"|"exists failure")
			# Issue #12275: a finished run whose ci/final never appeared.
			_mt_merge_lease_final_ci_unposted_due "${rfc_pr}" "${rfc_sha}" "${rfc_wf}" "${rfc_runs}" || return 1
			rfc_force="unposted"
			;;
		*) return 1 ;;
	esac
	# Issue #10266: only a cache this tick already filled is read (see the
	# header); no listing is made for the hold.
	# An unfilled cache is reported by _pr_ensure_final_ci (runs_unread), and
	# only when it reaches the full-suite dispatch the hold applies to.
	if [ "${_MT_LEASE_RUNS_STATE:-}" = "ok" ] && [ -n "${_MT_LEASE_RUNS_JSON:-}" ]; then
		rfc_gate_runs="${_MT_LEASE_RUNS_JSON}"
	else
		rfc_gate_unread=1
	fi
	if [ -n "${rfc_force}" ]; then
		_mt_merge_lease_final_ci_force_dispatch "${rfc_pr}" "${rfc_sha}" "${rfc_ref}" "${rfc_runs}" "${rfc_gate_runs}" "${rfc_gate_unread}"
		return $?
	fi
	PR_FINAL_CI_RELEASE_GATE_RUNS_UNREAD="${rfc_gate_unread}" PR_FINAL_CI_RELEASE_GATE_RUNS_JSON="${rfc_gate_runs}" PR_FINAL_CI_RUNS_JSON="${rfc_runs}" PR_CHECKS_REPOSITORY="${MT_REPO}" _pr_ensure_final_ci "${MT_REPO}" "${rfc_pr}" "${rfc_sha}" "${rfc_ref}" || return 1
	if [ "${PR_FINAL_CI_OUTCOME:-}" = "deferred" ] && [ "${PR_FINAL_CI_REASON:-}" = "release_gate_active" ]; then
		MT_LEASE_FINAL_CI_GATE_HELD=1
		return 1
	fi
	[ "${PR_FINAL_CI_OUTCOME:-}" = "dispatched" ] || return 1
	return 0
}

# _mt_merge_lease_final_ci_unposted_due <pr> <head_sha> <workflow> <runs_json>
# (issue #12275): 0 when the newest run of <workflow> on <head_sha> in the
# listing _mt_merge_lease_ready_final_ci already read finished (updated_at)
# at least 30 minutes ago, so its ci/final is taken as never coming. 1 when
# it is newer, or no time parses (fail closed: the label is kept). The
# 30-minute window is a fixed constant (no setting): a run posts ci/final as
# it ends, so half an hour is well past any normal posting delay. No API call.
_mt_merge_lease_final_ci_unposted_due()
{
	local fud_newest="" fud_now=""
	fud_newest="$(printf '%s' "${4:-}" | jq -r --arg path ".github/workflows/${3:-}" --arg sha "${2:-}" '
		[.workflow_runs[]? | select(type == "object")
			| select(((.path // "") | split("@") | .[0]) == $path and (.head_sha // "") == $sha)
			| ((.updated_at // "") | tostring | sub("\\.[0-9]+Z$"; "Z") | (try fromdateiso8601 catch null))
			| select(type == "number")] | max // empty | floor' 2>/dev/null | tail -n1)" || return 1
	[[ "${fud_newest}" =~ ^[0-9]+$ ]] || return 1
	fud_now="$(date -u +%s 2>/dev/null)"
	[[ "${fud_now}" =~ ^[0-9]+$ ]] || return 1
	[ $((fud_now - fud_newest)) -ge 1800 ]
}

# _mt_merge_lease_final_ci_force_dispatch <pr> <head_sha> <head_ref> <runs_json>
# <gate_runs_json> <gate_unread> (issue #12275): the one forced final-CI
# dispatch for a head whose finished run never posted ci/final (see
# _mt_merge_lease_ready_final_ci). Same return contract as that function
# (0 only when it dispatched); sets MT_LEASE_FINAL_CI_UNPOSTED_DUE /
# MT_LEASE_FINAL_CI_GATE_HELD.
_mt_merge_lease_final_ci_force_dispatch()
{
	local ffd_pr="$1" ffd_sha="$2" ffd_ref="$3" ffd_runs="$4" ffd_gate_runs="$5" ffd_gate_unread="$6"
	local ffd_base ffd_rc=0 ffd_why=""
	ffd_base="$(printf '%s\n' "${MERGE_LEASE_RECORD_MESSAGE:-}" | sed -n '/^paths:$/q; s/^base=//p' | head -n1 | LC_ALL=C tr -cd 'A-Za-z0-9._/-')"
	if grep -Fxq -- "${ffd_pr}:${ffd_sha}:unposted" <<< "${MERGE_LEASE_REDISPATCHED:-}"; then
		MT_LEASE_FINAL_CI_UNPOSTED_DUE=1
		_mt_log "MERGE_LEASE pr=${ffd_pr} base=${ffd_base:--} mode=tick outcome=final_ci_force reason=spent head=${ffd_sha}"
		return 1
	fi
	# The release-gate hold _pr_ensure_final_ci applies is checked here first,
	# from the same gate listing (no API call), so a planned hold writes no
	# marker: no add/drop pair of record writes on every tick of the hold, and
	# no marker left spent by a failed drop.
	if [ -n "${ffd_gate_runs}" ] && declare -F _pr_final_ci_release_gate_active >/dev/null 2>&1; then
		local ffd_gate_max="${RELEASE_GATE_FINAL_CI_HOLD_MAX_MINUTES:-300}" ffd_gate_found="" ffd_gate_age=""
		[[ "${ffd_gate_max}" =~ ^[0-9]{1,5}$ ]] || { echo "::warning::RELEASE_GATE_FINAL_CI_HOLD_MAX_MINUTES must be an integer from 0 to 99999; using 300."; ffd_gate_max=300; }
		ffd_gate_max=$((10#${ffd_gate_max}))
		if [ "${ffd_gate_max}" -gt 0 ] && ffd_gate_found="$(_pr_final_ci_release_gate_active "${ffd_gate_runs}")"; then
			ffd_gate_age="${ffd_gate_found##* }"
			if [[ "${ffd_gate_age}" =~ ^[0-9]+$ ]] && [ "${ffd_gate_age}" -lt "${ffd_gate_max}" ]; then
				PR_FINAL_CI_OUTCOME="deferred"
				PR_FINAL_CI_REASON="release_gate_active"
				MT_LEASE_FINAL_CI_GATE_HELD=1
				_mt_log "MERGE_LEASE pr=${ffd_pr} base=${ffd_base:--} mode=tick outcome=final_ci_force reason=gate_held head=${ffd_sha}"
				return 1
			fi
		fi
	fi
	if ! declare -F _merge_lease_final_ci_force_mark >/dev/null 2>&1; then
		ffd_rc=2
	else
		_merge_lease_final_ci_force_mark "${ffd_pr}" "${ffd_sha}" add || ffd_rc=$?
	fi
	case "${ffd_rc}" in
		0) ;;
		2)
			# No record to dedupe against: never force.
			MT_LEASE_FINAL_CI_UNPOSTED_DUE=1
			_mt_log "MERGE_LEASE pr=${ffd_pr} base=${ffd_base:--} mode=tick outcome=final_ci_force reason=no_record head=${ffd_sha}"
			return 1
			;;
		3)
			_mt_log "MERGE_LEASE pr=${ffd_pr} base=${ffd_base:--} mode=tick outcome=final_ci_force reason=lost_race head=${ffd_sha}"
			return 1
			;;
		*)
			_mt_log "MERGE_LEASE pr=${ffd_pr} base=${ffd_base:--} mode=tick outcome=final_ci_force reason=write_failed head=${ffd_sha}"
			return 1
			;;
	esac
	PR_FINAL_CI_OUTCOME=""
	PR_FINAL_CI_REASON=""
	PR_FINAL_CI_FORCE_REASON=unposted PR_FINAL_CI_RELEASE_GATE_RUNS_UNREAD="${ffd_gate_unread}" PR_FINAL_CI_RELEASE_GATE_RUNS_JSON="${ffd_gate_runs}" PR_FINAL_CI_RUNS_JSON="${ffd_runs}" PR_CHECKS_REPOSITORY="${MT_REPO}" _pr_ensure_final_ci "${MT_REPO}" "${ffd_pr}" "${ffd_sha}" "${ffd_ref}" || true
	if [ "${PR_FINAL_CI_OUTCOME:-}" = "dispatched" ]; then
		_mt_log "MERGE_LEASE pr=${ffd_pr} base=${ffd_base:--} mode=tick outcome=final_ci_force reason=dispatched head=${ffd_sha}"
		return 0
	fi
	if [ "${PR_FINAL_CI_OUTCOME:-}" = "deferred" ] && [ "${PR_FINAL_CI_REASON:-}" = "release_gate_active" ]; then
		# A planned hold does not use up the one attempt (best effort: a failed
		# drop leaves the marker spent).
		ffd_rc=0
		_merge_lease_final_ci_force_mark "${ffd_pr}" "${ffd_sha}" drop || ffd_rc=$?
		[ "${ffd_rc}" -eq 0 ] || ffd_why=" drop=failed"
		MT_LEASE_FINAL_CI_GATE_HELD=1
		_mt_log "MERGE_LEASE pr=${ffd_pr} base=${ffd_base:--} mode=tick outcome=final_ci_force reason=gate_held head=${ffd_sha}${ffd_why}"
		return 1
	fi
	MT_LEASE_FINAL_CI_UNPOSTED_DUE=1
	_mt_log "MERGE_LEASE pr=${ffd_pr} base=${ffd_base:--} mode=tick outcome=final_ci_force reason=not_dispatched head=${ffd_sha}"
	return 1
}

# _mt_merge_lease_ready_waiter_exists <base> <base_prs_json> <exclude_csv> <login>
# (issue #10098 step 5): 0 when a labelled waiter of <base> in queue order
# (hard skip entries and <exclude_csv> left out; at most 10 candidates) is
# eligible with a confirmed head-gate (_merge_lease_pr_eligible) and ready
# (_merge_lease_pr_ready); 1 otherwise. No unlabel, log or dispatch. Used
# only for the conflicting-holder test. API: as the grant loop's checks.
_mt_merge_lease_ready_waiter_exists()
{
	local rwe_base="${1:-}" rwe_prs="${2:-[]}" rwe_excl="${3:-}" rwe_login="${4:-}" rwe_skips="" rwe_n=0 rwe_pr rwe_row rwe_head rwe_labels
	rwe_skips="$(_merge_lease_skips_hard "${MERGE_LEASE_SKIPS:-}")"
	while [ "${rwe_n}" -lt 10 ]; do
		rwe_pr="$(_merge_lease_queue_first "${rwe_prs}" "" "${rwe_skips}" "${rwe_excl}")"
		[ -n "${rwe_pr}" ] || return 1
		rwe_n=$((rwe_n + 1))
		rwe_excl="${rwe_excl:+${rwe_excl},}${rwe_pr}"
		rwe_row="$(jq -c --argjson n "${rwe_pr}" '[ .[] | select(.number == $n) ][0] // {}' <<< "${rwe_prs}" 2>/dev/null)" || rwe_row="{}"
		rwe_head="$(jq -r '.head_sha // ""' <<< "${rwe_row}" 2>/dev/null)" || rwe_head=""
		rwe_labels="$(jq -r '[ (.labels // [])[] | if type == "object" then .name else . end ] | join("\n")' <<< "${rwe_row}" 2>/dev/null)" || rwe_labels=""
		_merge_lease_pr_eligible "${rwe_pr}" "${rwe_head}" "$(jq -r '.title // ""' <<< "${rwe_row}" 2>/dev/null)" \
			"$(jq -r '.draft // false' <<< "${rwe_row}" 2>/dev/null)" "${rwe_base}" "${rwe_login}" "" "${rwe_labels}" || continue
		[ "${MERGE_LEASE_GATE_CONFIRMED:-false}" = "true" ] || continue
		_mt_merge_lease_pr_ready_cached "${rwe_pr}" "${rwe_head}" "${rwe_base}" || continue
		return 0
	done
	return 1
}

# _mt_merge_lease_conflict_unlabel_due <write_rc> <holder_pr> (issue #10098):
# 0 when a refused conflict-release write should take the one-time label off
# <holder_pr> again. rc 3 (lost race) left the winning record in the
# MERGE_LEASE_* globals (_merge_lease_cas_commit re-read it): the label goes
# when that record still lists <holder_pr> as a holder; otherwise it stays only
# when the record carries a `<holder_pr>:<head>:released_conflict` skip entry,
# because only a winner that released it for a conflict relies on the shared
# label (D6). A winner that released it for another reason (expired,
# revoked_idle, ...) leaves no such entry, so the label this tick just added
# goes. Any other rc: 0 (an unknown outcome after a refused write and a failed
# re-read also removes it: a wrongly kept label would keep a conflicting
# holder's slot on every later head, a wrongly removed one allows at most one
# more conflict release, on a changed head).
# The entry may be for any head: overlapping ticks can list the holder at
# different heads (the winner released it on H1, this tick listed H2), and
# any released_conflict entry for <holder_pr> proves its one conflict release
# happened, which is what the label marks.
_mt_merge_lease_conflict_unlabel_due()
{
	[ "${1:-}" = 3 ] || return 0
	if [ "${MERGE_LEASE_STATE:-}" = "held" ] \
		&& printf '%s\n' "${MERGE_LEASE_HOLDER_ALL_ROWS:-}" | awk -v p="${2:-}" 'p != "" && $1 == p { f = 1 } END { exit !f }'; then
		return 0
	fi
	printf '%s\n' "${MERGE_LEASE_SKIPS:-}" | awk -F: -v p="${2:-}" 'p != "" && $1 == p && length($2) == 40 && $2 ~ /^[0-9a-f]+$/ && $3 == "released_conflict" { f = 1 } END { exit !f }' && return 1
	return 0
}

# _mt_merge_lease_pr_ready_cached <pr> <head_sha> <base> (issue #10098): as
# _merge_lease_pr_ready, but a result for the same <pr>:<head_sha> earlier in
# this tick (_MT_LEASE_READY_CACHE, reset at the start of _mt_merge_lease_tick)
# is reused with its MERGE_LEASE_NOT_READY_REASON / MERGE_LEASE_FINAL_CI_STATE,
# so the waiter scan and the grant loop make one pulls/<pr> read per head.
# The caller has just run _merge_lease_pr_eligible for the same head. The key
# also carries the newest ci/final state of that fresh statuses response, so a
# ci/final that changed since the cached result misses the cache and is
# checked again (no extra call; only the pulls/<pr> read is reused).
_mt_merge_lease_pr_ready_cached()
{
	local rdc_key="${1:-}:${2:-}" rdc_line="" rdc_rc=0 rdc_reason="" rdc_state="" rdc_fci="-"
	if [ -n "${REVIEW_FINAL_CI_WORKFLOW:-}" ] && [ -n "${MERGE_LEASE_ELIGIBLE_STATUSES_JSON:-}" ] \
		&& [ "${MERGE_LEASE_ELIGIBLE_STATUSES_HEAD:-}" = "${2:-}" ]; then
		rdc_fci="$(jq -r '[ .[] | select(type == "object" and .context == "ci/final") ][0] | if . == null then "absent" else ((.state // "") | tostring | gsub("[^a-z_]"; "")) end' <<< "${MERGE_LEASE_ELIGIBLE_STATUSES_JSON}" 2>/dev/null)" || rdc_fci="-"
		[ -n "${rdc_fci}" ] || rdc_fci="-"
	fi
	rdc_key="${rdc_key}:${rdc_fci}"
	rdc_line="$(printf '%s\n' "${_MT_LEASE_READY_CACHE:-}" | awk -v k="${rdc_key}" '$1 == k { print; exit }' 2>/dev/null)" || rdc_line=""
	if [ -n "${rdc_line}" ]; then
		read -r _ rdc_rc rdc_reason rdc_state <<< "${rdc_line}"
		if [[ "${rdc_rc}" =~ ^[01]$ ]]; then
			MERGE_LEASE_NOT_READY_REASON="${rdc_reason#-}"
			MERGE_LEASE_FINAL_CI_STATE="${rdc_state#-}"
			return "${rdc_rc}"
		fi
		rdc_rc=0
	fi
	_merge_lease_pr_ready "$@" || rdc_rc=$?
	_MT_LEASE_READY_CACHE="$(printf '%s\n%s %s %s %s\n' "${_MT_LEASE_READY_CACHE:-}" "${rdc_key}" "${rdc_rc}" \
		"${MERGE_LEASE_NOT_READY_REASON:--}" "${MERGE_LEASE_FINAL_CI_STATE:--}" | sed '/^$/d')"
	return "${rdc_rc}"
}

# Final-CI merge resume (scripts/pr_checks_lib.sh "Final-CI merge resume").
# For each open PR labelled FINAL_CI_MERGE_PENDING_LABEL: when its head still
# carries the pipeline's `pending` FINAL_CI_MERGE_PENDING_CONTEXT status and a
# pipeline-posted `ai-review/head-gate` success, its required checks are
# green now (_pr_wait_for_required_checks with a 0-minute budget: one read,
# no final-CI dispatch, no new marker), and the base is fresh and the merge
# lease allows it (_pr_base_fresh_for_merge), this enables head-bound
# auto-merge, marks the status success, labels the linked issues
# ai:ready-to-merge and removes the PR label. A head without the marker (the
# branch moved), a fork or draft, an integration head, or a failed required
# check removes the label: the normal review path owns it.
#
# Merge method: squash, except for forward-merge fallback heads
# (auto/forward-merge-stable-*), which get a merge commit (--merge, the same
# method as review_enable_auto_merge.sh). A squash or rebase would strip
# stable's commits from main's ancestry and promote-main-to-stable.yml's
# ancestry pre-flight would refuse. The review path does not own these heads
# once its required-checks wait timed out, so this tick is their only
# automatic merge (incident: #9891 sat green until a human merged it). They
# pass every gate below and are gated by FORWARD_MERGE_FALLBACK_AUTO_MERGE
# (default true; any other value drops them with
# reason=forward_merge_auto_merge_disabled before the statuses read).
#
# Input: as _mt_merge_lease_tick.
# API calls per labelled PR: 1 statuses read, the checks read(s) of
# _pr_wait_for_required_checks, the freshness reads, and on success 1 merge
# call, 1 status POST, 1 GraphQL closing-issues read, 1 label POST per issue
# and 1 label DELETE. Plus one cached `GET user`.
# Fail-open: never merges on an unreadable state; logs and leaves the label.
# Log: FINAL_CI_MERGE_RESUME pr=<n> head=<sha> outcome=auto_merge_enabled|
# waiting|deferred|dropped|failed reason=<token> (dropped with
# reason=no_named_ci_configured hands a base without a named CI check back to
# the review path); the auto_merge_enabled line
# and the auto_merge_refused warning end with method=squash|merge.
#
# Open-guard retries (issue #11511): a marker whose description carries
# `(open_guard_unavailable)` was written by a review merge path whose live PR
# read failed (_pr_final_ci_merge_pending_mark ... open_guard_unavailable).
# The description is trusted only after the creator check below. For those
# heads: a marker older than MERGE_OPEN_GUARD_RETRY_MAX_HOURS (default 24;
# invalid values fall back to 24) is dropped with a warning
# (reason=open_guard_retry_expired, nothing merges; an unparseable
# created_at counts as not expired), and a base with no named CI check
# (ci_state=disabled) resumes when the required-checks read is ok with at
# least one check-run (the MERGE_LEASE_REQUIRED_CHECKS_GREEN `none` rule),
# otherwise it waits (reason=no_check_runs). The auto_merge_enabled line then
# carries reason=open_guard_retry. The poll cadence is the backoff; no extra
# API call (the statuses read is reused).
#
# Cancelled final-CI attempts (issue #11721): the required-checks read runs
# with PR_CHECKS_CI_CANCELLED_PROBE=true, so a `failed` outcome whose head's
# latest CI attempt was cancelled (PR_CHECKS_WAIT_CI_CANCELLED=true: only the
# aggregate job failed and others were cancelled, or every CI run was
# cancelled) means the rerun has not started yet. Any marker then waits
# (reason=ci_attempt_cancelled, label kept) until the newest marker is older
# than FINAL_CI_CANCELLED_RERUN_MAX_HOURS (default 6; invalid values fall
# back to 6), when it is dropped with a warning
# (reason=ci_cancelled_rerun_expired, nothing merges; an unparseable
# created_at counts as not expired). A started rerun reads as pending
# (waiting reason=required_checks_timeout), a green rerun merges through the
# gates below, and a real failure (cancelled false, or unknown on a marker
# without the `(ci_attempt_cancelled)` token) drops the label as before
# (reason=required_checks_failed); `unknown` on a `(ci_attempt_cancelled)`
# marker waits under the same age bound (`... ci_attempt=unknown`). API: at most one extra
# attempt-jobs read per labelled PR per tick, only while the head's latest
# CI attempt sits failed; the created_at comes from the statuses read above.
_mt_final_ci_merge_resume()
{
	local resume_prs_json="$1" resume_base_filter="$2"
	local resume_label="${FINAL_CI_MERGE_PENDING_LABEL:-ai:final-ci-merge-pending}"
	local resume_context="${FINAL_CI_MERGE_PENDING_CONTEXT:-ai-review/final-ci-merge-pending}"
	local resume_line resume_num resume_head_ref resume_sha resume_head_repo resume_base resume_draft resume_statuses
	local resume_marker resume_gate resume_issue resume_issues resume_block_candidate
	local resume_owner="${MT_REPO%%/*}" resume_name="${MT_REPO#*/}"
	local resume_auto_merge_on="true" resume_labels resume_block_label resume_merge_method resume_hold_rc
	local resume_og_retry resume_og_created resume_og_max_hours="${MERGE_OPEN_GUARD_RETRY_MAX_HOURS:-24}" resume_og_now
	local resume_cancel_max_hours="${FINAL_CI_CANCELLED_RERUN_MAX_HOURS:-6}" resume_cancel_created resume_cancel_now resume_cancel_mark
	[ "${MT_PR_CHECKS_LIB_LOADED}" = "true" ] || return 0
	[[ "${resume_og_max_hours}" =~ ^[1-9][0-9]{0,5}$ ]] || resume_og_max_hours=24
	[[ "${resume_cancel_max_hours}" =~ ^[1-9][0-9]{0,5}$ ]] || resume_cancel_max_hours=6
	case "$(printf '%s' "${FINAL_CI_MERGE_RESUME_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
		true|1|yes|on) ;;
		*) return 0 ;;
	esac
	# ENABLE_AUTO_MERGE is the review path's kill switch; an operator who
	# turns it off after a head was marked must not get a merge from here.
	[ "${ENABLE_AUTO_MERGE:-true}" = "true" ] || resume_auto_merge_on="false"
	while IFS= read -r resume_line; do
		[ -n "${resume_line}" ] || continue
		resume_num="$(jq -r '.number' <<< "${resume_line}")"
		resume_head_ref="$(jq -r '.head // ""' <<< "${resume_line}")"
		resume_sha="$(jq -r '.head_sha // ""' <<< "${resume_line}")"
		resume_head_repo="$(jq -r '.head_repo // ""' <<< "${resume_line}")"
		resume_base="$(jq -r '.base // ""' <<< "${resume_line}")"
		resume_draft="$(jq -r '.draft // false' <<< "${resume_line}")"
		[[ "${resume_num}" =~ ^[1-9][0-9]*$ ]] || continue
		if [ -n "${resume_base_filter}" ] && [ "${resume_base}" != "${resume_base_filter}" ]; then
			continue
		fi
		if ! _mt_resolve_automation_login; then
			_mt_warn "FINAL_CI_MERGE_RESUME outcome=failed reason=login_unavailable (nothing resumed this tick)"
			return 0
		fi
		if [ "${resume_head_repo}" != "${MT_REPO}" ] || [ "${resume_draft}" = "true" ] || ! [[ "${resume_sha}" =~ ^[0-9a-f]{40}$ ]] \
			|| grep -Eq -- "${ORCH_INTEGRATION_BRANCH_PATTERN:-^orchestrator/project-}" <<<"${resume_head_ref}"; then
			_mt_final_ci_pending_unlabel "${resume_num}" "${resume_label}"
			_mt_log "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha:-?} outcome=dropped reason=not_eligible"
			continue
		fi
		# Merge queue controller Phase 3 (issue #12389): an owned PR is left to
		# the controller (no merge, no label change). No API call outside `on`.
		if declare -F _mc_owns_enabled >/dev/null 2>&1 && _mc_owns_enabled \
			&& _mc_owns "${resume_base}" "${resume_head_repo}" - - "${resume_num}" "${resume_sha}"; then
			_mt_log "MERGE_CONTROLLER_STANDDOWN actor=final_ci_merge_resume pr=${resume_num}"
			continue
		fi
		# Forward-merge fallback heads must keep stable's ancestry: merge
		# commit only (never squash or rebase). One place decides the flag.
		resume_merge_method="squash"
		if [[ "${resume_head_ref}" =~ ^auto/forward-merge-stable- ]]; then
			resume_merge_method="merge"
		fi
		# A hold placed after the head was marked wins: drop the label and
		# leave the PR to the review path (auto-merge off, a human hold, a
		# review block, the merge train queue, a failed security pass).
		resume_labels="$(jq -r '(.labels // []) | join(",")' <<< "${resume_line}" 2>/dev/null || true)"
		resume_block_label=""
		for resume_block_candidate in ai:needs-human ai:review-blocked ai:merge-queued ai:security-pass-failed "${MT_LABEL}"; do
			if printf ',%s,' "${resume_labels}" | grep -Fq ",${resume_block_candidate},"; then
				resume_block_label="${resume_block_candidate}"
				break
			fi
		done
		if [ "${resume_auto_merge_on}" != "true" ] || [ -n "${resume_block_label}" ]; then
			_mt_final_ci_pending_unlabel "${resume_num}" "${resume_label}"
			_mt_log "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=dropped reason=$([ "${resume_auto_merge_on}" != "true" ] && echo auto_merge_disabled || echo "blocked_by_${resume_block_label}")"
			continue
		fi
		# Issue #10612: a head that changed a `.claude` template and left the
		# live copy behind never merges from here; the apply mode posts the
		# visible hold. An unknown result (fetch, read or helper error) keeps
		# the label and waits for the next tick.
		if declare -F _claude_live_copy_premerge_hold >/dev/null 2>&1; then
			resume_hold_rc=0
			PR_CHECKS_REPOSITORY="${MT_REPO}" _claude_live_copy_premerge_hold apply "${resume_num}" "${resume_sha}" "${resume_base}" || resume_hold_rc=$?
			if [ "${resume_hold_rc}" -eq 1 ]; then
				_mt_final_ci_pending_unlabel "${resume_num}" "${resume_label}"
				_mt_log "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=dropped reason=blocked_by_claude_live_copy_hold"
				continue
			elif [ "${resume_hold_rc}" -ne 0 ]; then
				_mt_log "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=deferred reason=claude_live_copy_hold_unknown"
				continue
			fi
		fi
		# The forward-merge fallback's own kill switch (same exact `true`
		# comparison as review_autofix.yml); checked before the statuses read.
		if [ "${resume_merge_method}" = "merge" ] && [ "${FORWARD_MERGE_FALLBACK_AUTO_MERGE:-true}" != "true" ]; then
			_mt_final_ci_pending_unlabel "${resume_num}" "${resume_label}"
			_mt_log "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=dropped reason=forward_merge_auto_merge_disabled"
			continue
		fi
		if ! resume_statuses="$(gh_retry _safe_gh_jq "repos/${MT_REPO}/commits/${resume_sha}/statuses?per_page=100" 2>/dev/null)" \
			|| ! jq -e 'type == "array"' >/dev/null 2>&1 <<< "${resume_statuses}"; then
			_mt_log "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=waiting reason=statuses_unavailable"
			continue
		fi
		# Newest first: the latest status per context decides.
		resume_marker="$(jq -r --arg c "${resume_context}" '[ .[] | select(.context == $c) ][0] | if . == null then "" else "\(.state) \((.creator.login // "") | ascii_downcase)" end' <<< "${resume_statuses}" 2>/dev/null)"
		resume_gate="$(jq -r '[ .[] | select(.context == "ai-review/head-gate") ][0] | if . == null then "" else "\(.state) \((.creator.login // "") | ascii_downcase)" end' <<< "${resume_statuses}" 2>/dev/null)"
		if [ "${resume_marker}" != "pending ${MT_AUTOMATION_LOGIN}" ]; then
			_mt_final_ci_pending_unlabel "${resume_num}" "${resume_label}"
			_mt_log "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=dropped reason=no_marker_on_head"
			continue
		fi
		# Issue #11511: the newest marker (already creator-checked above) tells
		# an open-guard retry apart by its description token; bounded by age.
		resume_og_retry="$(jq -r --arg c "${resume_context}" '[ .[] | select(.context == $c) ][0] | if ((.description // "") | type) == "string" and ((.description // "") | contains("(open_guard_unavailable)")) then "true" else "false" end' <<< "${resume_statuses}" 2>/dev/null)" || resume_og_retry="false"
		if [ "${resume_og_retry}" = "true" ]; then
			resume_og_created="$(jq -r --arg c "${resume_context}" '[ .[] | select(.context == $c) ][0] | (.created_at // "") | try (fromdateiso8601 | floor | tostring) catch ""' <<< "${resume_statuses}" 2>/dev/null)" || resume_og_created=""
			resume_og_now="$(date -u +%s 2>/dev/null)" || resume_og_now=""
			if [[ "${resume_og_created}" =~ ^[0-9]+$ ]] && [[ "${resume_og_now}" =~ ^[0-9]+$ ]] \
				&& [ $(( resume_og_now - resume_og_created )) -gt $(( resume_og_max_hours * 3600 )) ]; then
				_mt_final_ci_pending_unlabel "${resume_num}" "${resume_label}"
				_mt_warn "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=dropped reason=open_guard_retry_expired (marker older than ${resume_og_max_hours}h; nothing merged, a new review run or a maintainer merges it)"
				continue
			fi
		else
			resume_og_retry="false"
		fi
		if [ "${resume_gate}" != "success ${MT_AUTOMATION_LOGIN}" ]; then
			_mt_log "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=waiting reason=head_gate_not_success"
			continue
		fi
		# Issue #11511: an open-guard retry can merge on a base with no named CI
		# check (below), so it opts into the #11281 optional-failure gate the
		# review path uses; a failed non-required check then waits
		# (reason=required_checks_blocked). Checks-timeout marks are unchanged.
		if ! PR_CHECKS_CI_CANCELLED_PROBE=true PR_CHECKS_OPTIONAL_FAILURE_GATE_CALLER="${resume_og_retry}" PR_CHECKS_REPOSITORY="${MT_REPO}" REVIEW_FINAL_CI_WORKFLOW="" _pr_wait_for_required_checks "${resume_num}" "${resume_sha}" "${resume_base}" 0; then
			# Issue #11721: a `(ci_attempt_cancelled)` marker whose probe read
			# `unknown` (jobs read failed, truncated or ambiguous) also waits
			# under the same age bound; only a definite `false` drops it.
			resume_cancel_mark="$(jq -r --arg c "${resume_context}" '[ .[] | select(.context == $c) ][0] | if ((.description // "") | type) == "string" and ((.description // "") | contains("(ci_attempt_cancelled)")) then "true" else "false" end' <<< "${resume_statuses}" 2>/dev/null)" || resume_cancel_mark="false"
			if [ "${PR_CHECKS_WAIT_OUTCOME:-}" = "failed" ] && { [ "${PR_CHECKS_WAIT_CI_CANCELLED:-}" = "true" ] \
				|| { [ "${PR_CHECKS_WAIT_CI_CANCELLED:-}" = "unknown" ] && [ "${resume_cancel_mark}" = "true" ]; }; }; then
				# Issue #11721: the latest CI attempt was cancelled and its
				# rerun has not started; wait, bounded by the marker's age.
				resume_cancel_created="$(jq -r --arg c "${resume_context}" '[ .[] | select(.context == $c) ][0] | (.created_at // "") | try (fromdateiso8601 | floor | tostring) catch ""' <<< "${resume_statuses}" 2>/dev/null)" || resume_cancel_created=""
				resume_cancel_now="$(date -u +%s 2>/dev/null)" || resume_cancel_now=""
				if [[ "${resume_cancel_created}" =~ ^[0-9]+$ ]] && [[ "${resume_cancel_now}" =~ ^[0-9]+$ ]] \
					&& [ $(( resume_cancel_now - resume_cancel_created )) -gt $(( resume_cancel_max_hours * 3600 )) ]; then
					_mt_final_ci_pending_unlabel "${resume_num}" "${resume_label}"
					_mt_warn "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=dropped reason=ci_cancelled_rerun_expired (marker older than ${resume_cancel_max_hours}h and the cancelled CI attempt was not rerun; nothing merged, a new review run or a maintainer merges it)"
				else
					_mt_log "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=waiting reason=ci_attempt_cancelled$([ "${PR_CHECKS_WAIT_CI_CANCELLED:-}" = "unknown" ] && echo " ci_attempt=unknown")"
				fi
			elif [ "${PR_CHECKS_WAIT_OUTCOME:-}" = "failed" ]; then
				_mt_final_ci_pending_unlabel "${resume_num}" "${resume_label}"
				_mt_log "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=dropped reason=required_checks_failed"
			else
				_mt_log "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=waiting reason=required_checks_${PR_CHECKS_WAIT_OUTCOME:-unknown}"
			fi
			continue
		fi
		# Resume only on a named required CI check that exists and passed: a
		# base whose wait would read "no check-runs" as green is left to the
		# review path, which polls a grace period first.
		# A base with no named CI check configured (ci_state=disabled) can
		# never reach "success" here, so hand the PR back to the review path
		# now instead of waiting forever (incident: fun-token-multi-chain
		# PR #1029 sat labelled from 02:51 to 08:48 on 2026-12-08).
		# Issue #11511: an open-guard retry has no review run to hand back to,
		# so on such a base it resumes when the read is ok with at least one
		# check-run (the MERGE_LEASE_REQUIRED_CHECKS_GREEN `none` rule).
		if [ "${PR_CHECKS_LAST_CI_STATE:-}" = "disabled" ] && [ "${resume_og_retry}" = "true" ]; then
			if [ "${PR_CHECKS_WAIT_OUTCOME:-}" != "ok" ] || ! [[ "${PR_CHECKS_LAST_TOTAL:-}" =~ ^[0-9]+$ ]] \
				|| [ "${PR_CHECKS_LAST_TOTAL}" -le 0 ]; then
				_mt_log "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=waiting reason=no_check_runs"
				continue
			fi
		elif [ "${PR_CHECKS_LAST_CI_STATE:-}" = "disabled" ]; then
			_mt_final_ci_pending_unlabel "${resume_num}" "${resume_label}"
			_mt_log "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=dropped reason=no_named_ci_configured"
			continue
		elif [ "${PR_CHECKS_LAST_CI_STATE:-}" != "success" ]; then
			_mt_log "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=waiting reason=no_named_ci_success ci_check=${PR_CHECKS_LAST_CI_NAME:-none}"
			continue
		fi
		# Issue #10260: one live PR read before the lease/update request and
		# the merge call; a PR closed since it was marked never merges. A
		# missing guard (stale library) fails closed.
		if ! declare -F _pr_merge_open_guard >/dev/null 2>&1; then
			_mt_log "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=waiting reason=pr_state_unavailable"
			continue
		fi
		if ! PR_MERGE_OPEN_GUARD_LOGGED="" PR_CHECKS_REPOSITORY="${MT_REPO}" _pr_merge_open_guard "${resume_num}" "${resume_sha}" pre_merge; then
			case "${PR_MERGE_OPEN_GUARD_REASON:-pr_state_unavailable}" in
				pr_closed|pr_merged)
					_mt_final_ci_pending_unlabel "${resume_num}" "${resume_label}"
					if [ "${PR_MERGE_OPEN_GUARD_REASON}" = "pr_closed" ] && declare -F _pr_merge_open_guard_release_lease >/dev/null 2>&1; then
						PR_CHECKS_REPOSITORY="${MT_REPO}" _pr_merge_open_guard_release_lease "${resume_num}" "${resume_base}" || true
					fi
					_mt_log "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=dropped reason=${PR_MERGE_OPEN_GUARD_REASON}"
					;;
				*)
					_mt_log "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=waiting reason=${PR_MERGE_OPEN_GUARD_REASON:-pr_state_unavailable}"
					;;
			esac
			continue
		fi
		if ! PR_CHECKS_REPOSITORY="${MT_REPO}" REVIEW_FINAL_CI_WORKFLOW="" _pr_base_fresh_for_merge "${resume_num}" "${resume_sha}" "${resume_base}"; then
			_mt_log "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=deferred reason=${PR_BASE_FRESHNESS_OUTCOME:-unknown}"
			continue
		fi
		if ! gh_retry gh pr merge "${resume_num}" --repo "${MT_REPO}" "--${resume_merge_method}" --auto --match-head-commit "${resume_sha}" >/dev/null 2>&1; then
			_mt_warn "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=failed reason=auto_merge_refused method=${resume_merge_method}"
			continue
		fi
		if [ "${resume_og_retry}" = "true" ]; then
			gh_retry _safe_gh_jq -X POST "repos/${MT_REPO}/statuses/${resume_sha}" -f state=success -f "context=${resume_context}" \
				-f "description=PR state read again; head-bound auto-merge enabled by the poll tick" >/dev/null 2>&1 || true
		else
			gh_retry _safe_gh_jq -X POST "repos/${MT_REPO}/statuses/${resume_sha}" -f state=success -f "context=${resume_context}" \
				-f "description=Final CI passed; head-bound auto-merge enabled by the poll tick" >/dev/null 2>&1 || true
		fi
		_mt_final_ci_pending_unlabel "${resume_num}" "${resume_label}"
		resume_issues="$(gh_retry gh api graphql -f query='query($o:String!,$r:String!,$n:Int!){repository(owner:$o,name:$r){pullRequest(number:$n){closingIssuesReferences(first:10){nodes{number}}}}}' \
			-f "o=${resume_owner}" -f "r=${resume_name}" -F "n=${resume_num}" --jq '.data.repository.pullRequest.closingIssuesReferences.nodes[].number' 2>/dev/null || true)"
		while IFS= read -r resume_issue; do
			[[ "${resume_issue}" =~ ^[1-9][0-9]*$ ]] || continue
			GH_RETRY_IDEMPOTENT=true gh_retry _safe_gh_jq -X POST "repos/${MT_REPO}/issues/${resume_issue}/labels" -f "labels[]=ai:ready-to-merge" >/dev/null 2>&1 \
				|| _mt_warn "FINAL_CI_MERGE_RESUME pr=${resume_num} issue=${resume_issue} outcome=label_failed"
		done <<< "${resume_issues}"
		_mt_log "FINAL_CI_MERGE_RESUME pr=${resume_num} head=${resume_sha} outcome=auto_merge_enabled reason=$([ "${resume_og_retry}" = "true" ] && echo open_guard_retry || echo final_ci_green) method=${resume_merge_method}"
	done < <(printf '%s\n' "${resume_prs_json}" | jq -c --arg l "${resume_label}" 'select(type == "object" and ((.labels // []) | index($l)) != null)' 2>/dev/null)
	return 0
}

_mt_final_ci_pending_unlabel()
{
	gh_retry _safe_gh_jq -X DELETE "repos/${MT_REPO}/issues/$1/labels/$(printf '%s' "$2" | jq -sRr @uri)" >/dev/null 2>&1 || true
}

# Issue #11331: merge on grant, and requeue a revoked_idle holder.
#
# A lease grant used to dispatch ai-review.yml to do the merge. A review run
# on an unchanged, already-approved head takes the `clean_same_head`
# deterministic skip and never reaches its merge step, so the holder idled
# until `revoked_idle merged=false` and then, with no wait label, no merge
# path picked it up again (TFMS PRs #6674, #6678, #6698 sat approved and green
# for hours; coding-workflows #11236 the same).
#
# _mt_merge_lease_head_approved_green <pr> <head_sha> <base>
# 0 when <head_sha> carries an automation-authored ai-review/head-gate
# success (the newest status of that context; the creator is
# MT_AUTOMATION_LOGIN, so a PR author cannot forge it) and its required
# checks are green now (_pr_wait_for_required_checks with a 0-minute budget,
# no final-CI dispatch, with the #11281 optional-failure gate on). The named
# CI check must be `success` or `disabled` (a base with no named CI check:
# the automation head gate proves the review path already finished its
# zero-check grace on this exact head). Sets _MT_HEAD_READY_REASON on every
# return (`approved_green`, or the refusal token). Any read failure returns 1
# (fail closed: the caller keeps today's behaviour).
# API calls: 1 statuses read (none when MERGE_LEASE_ELIGIBLE_STATUSES_JSON
# already holds this head's statuses), the check reads of
# _pr_wait_for_required_checks, and one cached `GET user`.
_mt_merge_lease_head_approved_green()
{
	local hag_pr="$1" hag_head="$2" hag_base="$3" hag_statuses="" hag_gate=""
	_MT_HEAD_READY_REASON="unknown"
	if ! [[ "${hag_pr}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${hag_head}" =~ ^[0-9a-f]{40}$ ]]; then
		_MT_HEAD_READY_REASON="not_eligible"
		return 1
	fi
	if ! _mt_resolve_automation_login || [ -z "${MT_AUTOMATION_LOGIN:-}" ]; then
		_MT_HEAD_READY_REASON="login_unavailable"
		return 1
	fi
	if [ -n "${MERGE_LEASE_ELIGIBLE_STATUSES_JSON:-}" ] && [ "${MERGE_LEASE_ELIGIBLE_STATUSES_HEAD:-}" = "${hag_head}" ]; then
		hag_statuses="${MERGE_LEASE_ELIGIBLE_STATUSES_JSON}"
	elif ! hag_statuses="$(gh_retry _safe_gh_jq "repos/${MT_REPO}/commits/${hag_head}/statuses?per_page=100" 2>/dev/null)"; then
		hag_statuses=""
	fi
	# An empty body is checked on its own: some jq builds exit 0 under -e
	# when they read no input at all.
	if [ -z "${hag_statuses}" ] || ! jq -e 'type == "array"' >/dev/null 2>&1 <<< "${hag_statuses}"; then
		_MT_HEAD_READY_REASON="statuses_unavailable"
		return 1
	fi
	# Newest first: the latest ai-review/head-gate status decides.
	hag_gate="$(jq -r '[ .[] | select(type == "object" and .context == "ai-review/head-gate") ][0] | if . == null then "" else "\(.state) \((.creator.login // "") | ascii_downcase)" end' <<< "${hag_statuses}" 2>/dev/null)" || hag_gate=""
	if [ "${hag_gate}" != "success ${MT_AUTOMATION_LOGIN}" ]; then
		_MT_HEAD_READY_REASON="not_approved"
		return 1
	fi
	if ! declare -F _pr_wait_for_required_checks >/dev/null 2>&1; then
		_MT_HEAD_READY_REASON="checks_unavailable"
		return 1
	fi
	if ! PR_CHECKS_REPOSITORY="${MT_REPO}" REVIEW_FINAL_CI_WORKFLOW="" PR_CHECKS_OPTIONAL_FAILURE_GATE_CALLER=true \
		_pr_wait_for_required_checks "${hag_pr}" "${hag_head}" "${hag_base}" 0; then
		_MT_HEAD_READY_REASON="checks_$(printf '%s' "${PR_CHECKS_WAIT_OUTCOME:-unknown}" | tr -c 'a-z0-9_' '_')"
		return 1
	fi
	case "${PR_CHECKS_LAST_CI_STATE:-}" in
		success|disabled) ;;
		*)
			_MT_HEAD_READY_REASON="ci_$(printf '%s' "${PR_CHECKS_LAST_CI_STATE:-unknown}" | tr -c 'a-z0-9_' '_')"
			return 1
			;;
	esac
	_MT_HEAD_READY_REASON="approved_green"
	return 0
}

# _mt_merge_lease_block_label <labels_nl>
# Prints the first label of <labels_nl> (newline-separated names) that keeps
# the tick from merging or requeueing a PR: the _mt_final_ci_merge_resume
# list (ai:needs-human, ai:review-blocked, ai:merge-queued,
# ai:security-pass-failed, the merge-train label), e2e-smoke-test (mirrors
# scripts/review_enable_auto_merge.sh's e2e gate; the orchestrator stall
# attempt_merge arm checks the same list) and, when the staged
# library has it, any configured merge-lease hold label (printed as
# `hold_label`; hold label names are never logged). Empty when none.
_mt_merge_lease_block_label()
{
	local mlb_labels="$1" mlb_candidate
	# e2e-smoke-test: review_enable_auto_merge.sh never auto-merges such a PR
	# while its e2e gate runs, so merge on grant and the requeue never do.
	for mlb_candidate in ai:needs-human ai:review-blocked ai:merge-queued ai:security-pass-failed e2e-smoke-test "${MT_LABEL}"; do
		# GitHub label names are case-insensitive; the stall arm and
		# _merge_lease_has_hold_label match the same way.
		if grep -Fxiq -- "${mlb_candidate}" <<<"${mlb_labels}"; then
			printf '%s' "${mlb_candidate}"
			return 0
		fi
	done
	if declare -F _merge_lease_has_hold_label >/dev/null 2>&1 && _merge_lease_has_hold_label "${mlb_labels}"; then
		printf '%s' "hold_label"
	fi
	return 0
}

# _mt_merge_on_grant <pr_row_json> <base>
# Called by the merge-lease tick right after a grant write and unlabel, before
# the review dispatch (issue #11331). Runs the _mt_final_ci_merge_resume gate
# sequence on the granted PR and, when every gate passes, enables head-bound
# auto-merge (`gh pr merge --auto --match-head-commit <head>`) and labels the
# linked issues ai:ready-to-merge (best effort). Returns 0 only when the merge
# call succeeded; the caller then skips the dispatch. Any refusal (including
# a refused merge call) returns 1 and the caller dispatches as before.
# Sets _MT_MERGE_ON_GRANT_REASON (refusal token, or head_approved_green) and
# _MT_MERGE_ON_GRANT_METHOD (squash|merge).
# Switches (no new env var): ENABLE_AUTO_MERGE (default true; the review
# path's kill switch) and MERGE_LEASE_READY_GRANT_ENABLED (default true).
# API calls: _mt_merge_lease_head_approved_green, 1 PR read (open guard), the
# freshness reads, and on success 1 merge call, 1 GraphQL closing-issues read
# and 1 label POST per linked issue.
_mt_merge_on_grant()
{
	local mog_row="$1" mog_base="$2" mog_pr mog_head mog_head_ref mog_head_repo mog_draft mog_labels mog_block
	local mog_hold_rc mog_issues mog_issue mog_owner="${MT_REPO%%/*}" mog_name="${MT_REPO#*/}" mog_live_labels="" mog_integ_rc=0
	_MT_MERGE_ON_GRANT_REASON="disabled"
	_MT_MERGE_ON_GRANT_METHOD="squash"
	[ "${ENABLE_AUTO_MERGE:-true}" = "true" ] || return 1
	[ "${MT_PR_CHECKS_LIB_LOADED:-}" = "true" ] || return 1
	declare -F _merge_lease_ready_grant_enabled >/dev/null 2>&1 && _merge_lease_ready_grant_enabled || return 1
	mog_pr="$(jq -r '.number // ""' <<< "${mog_row:-null}" 2>/dev/null)" || mog_pr=""
	mog_head="$(jq -r '.head_sha // ""' <<< "${mog_row:-null}" 2>/dev/null)" || mog_head=""
	mog_head_ref="$(jq -r '.head // ""' <<< "${mog_row:-null}" 2>/dev/null)" || mog_head_ref=""
	mog_head_repo="$(jq -r '.head_repo // ""' <<< "${mog_row:-null}" 2>/dev/null)" || mog_head_repo=""
	mog_draft="$(jq -r '.draft // false' <<< "${mog_row:-null}" 2>/dev/null)" || mog_draft="true"
	mog_labels="$(jq -r '[ (.labels // [])[] | if type == "object" then .name else . end ] | join("\n")' <<< "${mog_row:-null}" 2>/dev/null)" || mog_labels=""
	_MT_MERGE_ON_GRANT_REASON="not_eligible"
	# An integration head (integration PR into main) or an integration base
	# (sub-issue PR, merged only by the orchestrator's main ready-to-merge
	# loop and its integration gates) never merges here. grep exit 0 is a
	# match; exit >1 (an invalid pattern) also refuses (fail closed).
	mog_integ_rc=0
	grep -Eq -- "${ORCH_INTEGRATION_BRANCH_PATTERN:-^orchestrator/project-}" <<<"${mog_head_ref}"$'\n'"${mog_base}" || mog_integ_rc=$?
	if ! [[ "${mog_pr}" =~ ^[1-9][0-9]*$ ]] || [ "${mog_head_repo}" != "${MT_REPO}" ] || [ "${mog_draft}" != "false" ] \
		|| ! [[ "${mog_head}" =~ ^[0-9a-f]{40}$ ]] \
		|| [ "${mog_integ_rc}" -ne 1 ]; then
		return 1
	fi
	mog_block="$(_mt_merge_lease_block_label "${mog_labels}")"
	if [ -n "${mog_block}" ]; then
		_MT_MERGE_ON_GRANT_REASON="blocked_by_${mog_block}"
		return 1
	fi
	# Forward-merge fallback heads keep stable's ancestry: merge commit only.
	if [[ "${mog_head_ref}" =~ ^auto/forward-merge-stable- ]]; then
		_MT_MERGE_ON_GRANT_METHOD="merge"
		if [ "${FORWARD_MERGE_FALLBACK_AUTO_MERGE:-true}" != "true" ]; then
			_MT_MERGE_ON_GRANT_REASON="forward_merge_auto_merge_disabled"
			return 1
		fi
	fi
	if declare -F _claude_live_copy_premerge_hold >/dev/null 2>&1; then
		mog_hold_rc=0
		PR_CHECKS_REPOSITORY="${MT_REPO}" _claude_live_copy_premerge_hold apply "${mog_pr}" "${mog_head}" "${mog_base}" || mog_hold_rc=$?
		if [ "${mog_hold_rc}" -eq 1 ]; then
			_MT_MERGE_ON_GRANT_REASON="claude_live_copy_hold"
			return 1
		elif [ "${mog_hold_rc}" -ne 0 ]; then
			_MT_MERGE_ON_GRANT_REASON="claude_live_copy_unknown"
			return 1
		fi
	fi
	if ! _mt_merge_lease_head_approved_green "${mog_pr}" "${mog_head}" "${mog_base}"; then
		_MT_MERGE_ON_GRANT_REASON="${_MT_HEAD_READY_REASON:-unknown}"
		return 1
	fi
	# A missing guard (stale library) fails closed.
	if ! declare -F _pr_merge_open_guard >/dev/null 2>&1 || ! declare -F _pr_base_fresh_for_merge >/dev/null 2>&1; then
		_MT_MERGE_ON_GRANT_REASON="pr_state_unavailable"
		return 1
	fi
	if ! PR_MERGE_OPEN_GUARD_LOGGED="" PR_CHECKS_REPOSITORY="${MT_REPO}" _pr_merge_open_guard "${mog_pr}" "${mog_head}" pre_merge; then
		_MT_MERGE_ON_GRANT_REASON="$(printf '%s' "${PR_MERGE_OPEN_GUARD_REASON:-pr_state_unavailable}" | tr -c 'a-z0-9_' '_')"
		return 1
	fi
	if ! PR_CHECKS_REPOSITORY="${MT_REPO}" REVIEW_FINAL_CI_WORKFLOW="" _pr_base_fresh_for_merge "${mog_pr}" "${mog_head}" "${mog_base}"; then
		_MT_MERGE_ON_GRANT_REASON="base_$(printf '%s' "${PR_BASE_FRESHNESS_OUTCOME:-unknown}" | tr -c 'a-z0-9_' '_')"
		return 1
	fi
	# The listing row can be minutes old, and the review run this path
	# replaces re-read labels before merging: re-read them live so a block
	# or hold label added since the listing stops the merge. A failed read
	# refuses (labels_unavailable) and the caller dispatches the review.
	if ! mog_live_labels="$(gh_retry _safe_gh_jq "repos/${MT_REPO}/issues/${mog_pr}/labels?per_page=100" 2>/dev/null)" \
		|| [ -z "${mog_live_labels}" ] \
		|| ! mog_live_labels="$(jq -r 'if type == "array" then ([ .[] | if type == "object" then (.name // "") else tostring end ] | join("\n")) else error("not an array") end' <<< "${mog_live_labels}" 2>/dev/null)"; then
		_MT_MERGE_ON_GRANT_REASON="labels_unavailable"
		return 1
	fi
	mog_block="$(_mt_merge_lease_block_label "${mog_live_labels}")"
	if [ -n "${mog_block}" ]; then
		_MT_MERGE_ON_GRANT_REASON="blocked_by_${mog_block}"
		return 1
	fi
	if ! gh_retry gh pr merge "${mog_pr}" --repo "${MT_REPO}" "--${_MT_MERGE_ON_GRANT_METHOD}" --auto --match-head-commit "${mog_head}" >/dev/null 2>&1; then
		_MT_MERGE_ON_GRANT_REASON="merge_call_failed"
		return 1
	fi
	_MT_MERGE_ON_GRANT_REASON="head_approved_green"
	mog_issues="$(gh_retry gh api graphql -f query='query($o:String!,$r:String!,$n:Int!){repository(owner:$o,name:$r){pullRequest(number:$n){closingIssuesReferences(first:10){nodes{number}}}}}' \
		-f "o=${mog_owner}" -f "r=${mog_name}" -F "n=${mog_pr}" --jq '.data.repository.pullRequest.closingIssuesReferences.nodes[].number' 2>/dev/null || true)"
	while IFS= read -r mog_issue; do
		[[ "${mog_issue}" =~ ^[1-9][0-9]*$ ]] || continue
		GH_RETRY_IDEMPOTENT=true gh_retry _safe_gh_jq -X POST "repos/${MT_REPO}/issues/${mog_issue}/labels" -f "labels[]=ai:ready-to-merge" >/dev/null 2>&1 \
			|| _mt_warn "MERGE_LEASE pr=${mog_pr} base=${mog_base} mode=tick issue=${mog_issue} outcome=label_failed reason=merged_on_grant"
	done <<< "${mog_issues}"
	return 0
}

# _mt_merge_lease_grant_merge <pr_row_json> <base>
# Runs _mt_merge_on_grant in a subshell, so the library globals its gates
# set (the lease record re-read of _pr_base_fresh_for_merge, the checks
# state) never leak into the tick that granted the slot. Copies the result
# back into _MT_MERGE_ON_GRANT_REASON / _MT_MERGE_ON_GRANT_METHOD. Returns 0
# only when the merge call succeeded. No temp file: refuse (reason
# tmp_unavailable) and let the caller dispatch.
_mt_merge_lease_grant_merge()
{
	local mlgm_file mlgm_rc=0 mlgm_line=""
	_MT_MERGE_ON_GRANT_REASON="tmp_unavailable"
	_MT_MERGE_ON_GRANT_METHOD="squash"
	mlgm_file="$(mktemp "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/merge-on-grant.XXXXXX" 2>/dev/null)" || return 1
	(
		mlgm_sub_rc=0
		_mt_merge_on_grant "$1" "$2" || mlgm_sub_rc=$?
		printf '%s %s\n' "${_MT_MERGE_ON_GRANT_REASON:-unknown}" "${_MT_MERGE_ON_GRANT_METHOD:-squash}" > "${mlgm_file}"
		exit "${mlgm_sub_rc}"
	) || mlgm_rc=$?
	mlgm_line="$(head -n1 -- "${mlgm_file}" 2>/dev/null)" || mlgm_line=""
	rm -f -- "${mlgm_file}"
	_MT_MERGE_ON_GRANT_REASON="${mlgm_line%% *}"
	_MT_MERGE_ON_GRANT_METHOD="${mlgm_line##* }"
	[ -n "${_MT_MERGE_ON_GRANT_REASON}" ] || _MT_MERGE_ON_GRANT_REASON="unknown"
	case "${_MT_MERGE_ON_GRANT_METHOD}" in squash|merge) ;; *) _MT_MERGE_ON_GRANT_METHOD="squash" ;; esac
	[ "${mlgm_rc}" -eq 0 ] && [ "${_MT_MERGE_ON_GRANT_REASON}" = "head_approved_green" ]
}

# _mt_merge_lease_requeue_released <pr> <head_sha> <base> <listed_row_json> [<release_token>]
# Issue #11331: after a `revoked_idle` release, put a holder that is still
# open, not a draft, unblocked, approved and green back in the queue (re-add
# the wait label). It rejoins the queue under the existing order (priority
# group, then lowest PR number); no enqueue position is recorded, so it is
# not placed behind the waiters already queued. Its soft revoked_idle skip
# entry lets the next grant reach it once (#10044 G3), and that grant goes
# through merge-on-grant. <release_token> is the skip token the tick wrote
# (default revoked_idle): a hard token (revoked_idle_unparked,
# unparked_green_spent) holds the head out of the queue, so the label would
# only hide the PR from the review sweep; it logs reason=skip_hard instead.
# Same switches as _mt_merge_on_grant. Runs in a subshell
# (no tick state changes). API calls: _mt_merge_lease_head_approved_green and
# 1 label POST. Never fails the tick.
# Log: MERGE_LEASE pr=<n> base=<b> mode=tick outcome=requeued
# reason=revoked_idle_approved_green, or outcome=requeue_skipped reason=<token>.
_mt_merge_lease_requeue_released()
{
	(
		mlr_pr="$1"; mlr_head="$2"; mlr_base="$3"; mlr_row="$4"; mlr_token="${5:-revoked_idle}"; mlr_why=""
		if [ "${mlr_token}" != "revoked_idle" ]; then
			mlr_why="skip_hard"
		elif [ "${ENABLE_AUTO_MERGE:-true}" != "true" ] || [ "${MT_PR_CHECKS_LIB_LOADED:-}" != "true" ] \
			|| ! declare -F _merge_lease_ready_grant_enabled >/dev/null 2>&1 || ! _merge_lease_ready_grant_enabled \
			|| ! declare -F _merge_lease_label_wait >/dev/null 2>&1; then
			mlr_why="disabled"
		elif [ -z "${mlr_row}" ] || [ "$(jq -r '.number // ""' <<< "${mlr_row}" 2>/dev/null)" != "${mlr_pr}" ]; then
			mlr_why="not_listed_open"
		elif [ "$(jq -r '.draft // false' <<< "${mlr_row}" 2>/dev/null)" != "false" ] \
			|| [ "$(jq -r '.head_repo // ""' <<< "${mlr_row}" 2>/dev/null)" != "${MT_REPO}" ]; then
			mlr_why="not_eligible"
		else
			mlr_block="$(_mt_merge_lease_block_label "$(jq -r '[ (.labels // [])[] | if type == "object" then .name else . end ] | join("\n")' <<< "${mlr_row}" 2>/dev/null)")"
			if [ -n "${mlr_block}" ]; then
				mlr_why="blocked_by_${mlr_block}"
			elif ! _mt_merge_lease_head_approved_green "${mlr_pr}" "${mlr_head}" "${mlr_base}"; then
				mlr_why="${_MT_HEAD_READY_REASON:-unknown}"
			elif ! PR_CHECKS_REPOSITORY="${MT_REPO}" _merge_lease_label_wait "${mlr_pr}"; then
				mlr_why="label_failed"
			fi
		fi
		if [ -z "${mlr_why}" ]; then
			_mt_log "MERGE_LEASE pr=${mlr_pr} base=${mlr_base} mode=tick outcome=requeued reason=revoked_idle_approved_green"
		else
			_mt_log "MERGE_LEASE pr=${mlr_pr} base=${mlr_base} mode=tick outcome=requeue_skipped reason=${mlr_why}"
		fi
		exit 0
	) || true
	return 0
}

# ---------------------------------------------------------------------------
# Merge queue controller, Phase 1: shadow decide-and-log (issue #12240;
# Refs #12239). Called once at the end of _mt_release, after
# _mt_final_ci_merge_resume, whether the lease tick ran or was skipped as idle.
# It never changes a PR, issue, label or workflow in any mode: the only writes
# are the controller's own record ref refs/merge-controller/<base> (POST
# git/commits, PATCH or POST git/refs through _merge_lease_cas_commit).
#
# MERGE_CONTROLLER_MODE: off | shadow | on. Unset or empty defaults to shadow
# in shubhodeep1/coding-workflows and off everywhere else (§8: the default is
# here, not only in the workflow env); any other value counts as off. `on`
# runs as shadow in Phase 1 (nothing calls scripts/merge_controller_act.sh
# yet); without that script it also logs outcome=act_unavailable.
# Phase 3 (issue #12389): `on` with scripts/merge_controller_act.sh next to
# merge_controller.py is the effective mode `on`: after the decision lines
# _mc_tick_run sources that script and calls _mc_act_run (claim, then one
# existing function per decision; MERGE_CONTROLLER_ACT lines). Without the
# script `on` still runs as shadow with outcome=act_unavailable. Shadow and
# off are unchanged. New outcome tokens: claim_lost, act_skipped.
# MERGE_CONTROLLER_MAX_ATTEMPTS (2, 1-5), MERGE_CONTROLLER_STALL_HOURS (6,
# 1-48) and MERGE_CONTROLLER_STUCK_RUN_HOURS (24) are read and clamped by
# scripts/merge_controller.py.
#
# Logs (stable prefixes):
#   MERGE_CONTROLLER pr=<n> head=<sha> base=<b> mode=<m> decision=<d> reason=<r>
#     final_ci=<state> since=<epoch> attempts=<action:n,...|-> waits_on=<n,...|->
#   MERGE_CONTROLLER_COMPARE pr=<n> head=<sha> controller=<decision>:<reason>
#     queue=<what this tick's queue did for the PR|idle_skip|none>
#   MERGE_CONTROLLER outcome=<token> ... (one line per failure or summary)
# Every failure logs one line and returns 0; the controller never fails the
# tick. API calls: see the batching contract in scripts/merge_controller.py,
# plus 2 record reads and 2 record writes per tick when an owned candidate
# exists (none when no PR is approved), one lease record read when the lease
# tick ran, and one active-run listing only when this pass holds none and a
# PR is approved (snapshot `--runs defer` exit 3, then `--resume`).
# ---------------------------------------------------------------------------
_MC_MODE=""
_MC_RECORD_SHA=""
_MC_RECORD_TREE=""
_MC_RECORD_MSG=""
_MC_RECORD_WRITE_STATE=""

# _mc_mode: sets _MC_MODE to off|shadow|on (effective mode) and logs
# outcome=act_unavailable when `on` is requested without the act script.
_mc_mode()
{
	local mc_raw="${MERGE_CONTROLLER_MODE:-}" mc_repo_lc
	mc_repo_lc="$(printf '%s' "${MT_REPO}" | tr '[:upper:]' '[:lower:]')"
	if [ -z "${mc_raw}" ]; then
		if [ "${mc_repo_lc}" = "shubhodeep1/coding-workflows" ]; then
			mc_raw="shadow"
		else
			mc_raw="off"
		fi
	fi
	mc_raw="$(printf '%s' "${mc_raw}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
	case "${mc_raw}" in
		shadow) _MC_MODE="shadow" ;;
		on)
			if [ ! -f "$(_mc_script_dir)/merge_controller_act.sh" ]; then
				_mt_log "MERGE_CONTROLLER outcome=act_unavailable mode=on"
				# Without the act script `on` behaves as shadow.
				_MC_MODE="shadow"
			else
				# Phase 3 (issue #12389): the act step runs.
				_MC_MODE="on"
			fi
			;;
		*) _MC_MODE="off" ;;
	esac
	return 0
}

# Directory the controller helpers are staged in (SUPPORT_SCRIPTS_DIR first,
# like the other support scripts), else next to this script.
_mc_script_dir()
{
	if [ -n "${SUPPORT_SCRIPTS_DIR:-}" ] && [ -f "${SUPPORT_SCRIPTS_DIR}/merge_controller.py" ]; then
		printf '%s' "${SUPPORT_SCRIPTS_DIR}"
	else
		printf '%s' "$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)"
	fi
}

# _mc_record_read <base>: 0 found (_MC_RECORD_SHA/TREE/MSG set), 2 absent,
# 1 read failed. One matching-refs read plus one commit read.
_mc_record_read()
{
	local mcr_base="${1:-}" mcr_refs mcr_commit mcr_sha
	_MC_RECORD_SHA=""
	_MC_RECORD_TREE=""
	_MC_RECORD_MSG=""
	declare -F _merge_lease_valid_base >/dev/null 2>&1 && _merge_lease_valid_base "${mcr_base}" || return 1
	mcr_refs="$(gh_retry gh api "repos/${MT_REPO}/git/matching-refs/merge-controller/${mcr_base}" 2>/dev/null)" || return 1
	jq -e 'type == "array"' >/dev/null 2>&1 <<< "${mcr_refs}" || return 1
	mcr_sha="$(jq -r --arg r "refs/merge-controller/${mcr_base}" '[ .[] | select(type == "object" and .ref == $r) | .object.sha // empty ][0] // ""' <<< "${mcr_refs}" 2>/dev/null)" || return 1
	[ -n "${mcr_sha}" ] || return 2
	[[ "${mcr_sha}" =~ ^[0-9a-f]{40}$ ]] || return 1
	mcr_commit="$(gh_retry gh api "repos/${MT_REPO}/git/commits/${mcr_sha}" 2>/dev/null)" || return 1
	_MC_RECORD_TREE="$(jq -r '.tree.sha // ""' <<< "${mcr_commit}" 2>/dev/null)"
	[[ "${_MC_RECORD_TREE}" =~ ^[0-9a-f]{40}$ ]] || { _MC_RECORD_TREE=""; return 1; }
	_MC_RECORD_MSG="$(jq -r '.message // ""' <<< "${mcr_commit}" 2>/dev/null)"
	_MC_RECORD_SHA="${mcr_sha}"
	return 0
}

# _mc_record_write <base> <message>: compare-and-swap through the shared
# _merge_lease_cas_commit (called unchanged, in a subshell so no lease global
# changes; MERGE_LEASE_REF_PREFIX points it at refs/merge-controller/). Its own
# re-read only parses `merge-lease v1` records, so a refused write is told
# apart here with one _mc_record_read. Never retries. Sets
# _MC_RECORD_WRITE_STATE to written|conflict|failed and logs one line on a
# conflict or failure.
_mc_record_write()
{
	local mcw_base="${1:-}" mcw_msg="${2:-}" mcw_rc=0 mcw_prev="${_MC_RECORD_SHA}" mcw_reread=0
	local mcw_new="" mcw_new_sha="" mcw_new_tree=""
	_MC_RECORD_WRITE_STATE="failed"
	if ! declare -F _merge_lease_cas_commit >/dev/null 2>&1; then
		_mt_log "MERGE_CONTROLLER outcome=record_write_failed reason=lib_missing"
		return 0
	fi
	# Issue #12389: the subshell prints the written commit and tree, so a
	# later claim of the same tick (the act step) descends from it.
	mcw_new="$(
		MERGE_LEASE_REF_PREFIX="refs/merge-controller/"
		MERGE_LEASE_SHA="${_MC_RECORD_SHA}"
		MERGE_LEASE_TREE="${_MC_RECORD_TREE}"
		_merge_lease_cas_commit "${mcw_base}" "${mcw_msg}" >/dev/null 2>&1 || exit $?
		printf '%s %s' "${MERGE_LEASE_SHA:-}" "${MERGE_LEASE_TREE:-}"
	)" 2>/dev/null || mcw_rc=$?
	if [ "${mcw_rc}" -eq 0 ]; then
		_MC_RECORD_WRITE_STATE="written"
		read -r mcw_new_sha mcw_new_tree _ <<< "${mcw_new}" || true
		if [[ "${mcw_new_sha:-}" =~ ^[0-9a-f]{40}$ ]] && [[ "${mcw_new_tree:-}" =~ ^[0-9a-f]{40}$ ]]; then
			_MC_RECORD_SHA="${mcw_new_sha}"
			_MC_RECORD_TREE="${mcw_new_tree}"
			_MC_RECORD_MSG="${mcw_msg}"
		else
			# The write landed but its commit is unknown: a later claim of
			# this tick would race a stale SHA, so report it as failed.
			_MC_RECORD_WRITE_STATE="failed"
			_mt_log "MERGE_CONTROLLER outcome=record_write_failed reason=state_unread"
		fi
		return 0
	fi
	if [ "${mcw_rc}" -ne 3 ]; then
		_mc_record_read "${mcw_base}" || mcw_reread=$?
		if [ "${mcw_reread}" -eq 0 ] && [ "${_MC_RECORD_SHA}" != "${mcw_prev}" ]; then
			mcw_rc=3
		fi
	fi
	if [ "${mcw_rc}" -eq 3 ]; then
		_MC_RECORD_WRITE_STATE="conflict"
		_mt_log "MERGE_CONTROLLER outcome=record_conflict base=${mcw_base}"
	else
		_mt_log "MERGE_CONTROLLER outcome=record_write_failed base=${mcw_base}"
	fi
	return 0
}

# _mc_context_json <default_branch> <lease_tick> <released_prs>: the context
# the snapshot passes to the decision table, built from caches this release
# pass already holds. API: one lease record read only when the lease tick ran.
_mc_context_json()
{
	local mcc_base="$1" mcc_lease_tick="$2" mcc_released="${3:-}"
	local mcc_hold="" mcc_gate="unknown" mcc_gate_rc=0 mcc_lane_on=false mcc_lease="null" mcc_max=2 mcc_lease_out="" mcc_rc=0
	local mcc_live_enabled=true mcc_live_repo=true mcc_live_cache='{}' mcc_key mcc_outcome mcc_hold_repo
	if declare -F _merge_lease_hold_labels >/dev/null 2>&1; then
		mcc_hold="$(_merge_lease_hold_labels 2>/dev/null)" || mcc_hold=""
	else
		mcc_hold="$(printf '%s' "${MERGE_LEASE_HOLD_LABELS-ai:needs-human,ai:security-pass-failed,ai:review-blocked,ai:scope-blocked}" | tr ',' '\n' | sed 's/^[[:space:]]*//; s/[[:space:]]*$//' | sed '/^$/d')"
	fi
	# Row 14 uses the merge hold itself (_pr_release_gate_merge_hold), not the
	# final-CI dispatch deferral probe: it applies only when <base> is
	# RELEASE_GATE_MERGE_HOLD_BRANCH (default stable; no call otherwise),
	# counts only release-mode runs, is age-capped and fails open like the
	# queue. Its log line is discarded; the PR number argument is log-only.
	if declare -F _pr_release_gate_merge_hold >/dev/null 2>&1; then
		_pr_release_gate_merge_hold "${MT_REPO}" 0 "" "${mcc_base}" >/dev/null 2>&1 || mcc_gate_rc=$?
		case "${mcc_gate_rc}" in
			0) mcc_gate="active" ;;
			*) mcc_gate="idle" ;;
		esac
	fi
	if _mt_priority_lane_on >/dev/null 2>&1; then
		mcc_lane_on=true
	fi
	if declare -F _merge_lease_max_holders >/dev/null 2>&1; then
		mcc_max="$(_merge_lease_max_holders 2>/dev/null)" || mcc_max=2
	fi
	[[ "${mcc_max}" =~ ^[0-9]{1,3}$ ]] || mcc_max=2
	if [ "${MT_PR_CHECKS_LIB_LOADED}" != "true" ] || ! declare -F _merge_lease_enabled >/dev/null 2>&1; then
		mcc_lease="null"
	elif ! _merge_lease_enabled 2>/dev/null || [ "${mcc_lease_tick}" = "skipped_idle" ]; then
		# Lease off, or the idle probe proved every record released.
		mcc_lease="$(jq -cn --argjson m "$((10#${mcc_max}))" '{max_holders: $m, holders: []}')"
	else
		mcc_lease_out="$(
			_merge_lease_read "${mcc_base}" >/dev/null 2>&1
			mcc_read_rc=$?
			printf 'rc=%s\n' "${mcc_read_rc}"
			if [ "${mcc_read_rc}" -eq 0 ]; then
				printf '%s\n' "${MERGE_LEASE_HOLDER_ROWS:-}" | sed '/^$/d; s/^/row=/'
				printf '%s\n' "${MERGE_LEASE_HOLDER_PATHS:-}" | sed '/^$/d; s/^/path=/'
			fi
		)" || mcc_rc=1
		case "$(head -n1 <<<"${mcc_lease_out}")" in
			rc=0|rc=2)
				mcc_lease="$(printf '%s\n' "${mcc_lease_out}" | jq -Rsc --argjson m "$((10#${mcc_max}))" '
					split("\n") as $l
					| ([$l[] | select(startswith("path=")) | .[5:] | capture("^(?<pr>[1-9][0-9]{0,9})\t(?<p>.+)$")?]) as $paths
					| {max_holders: $m, holders: [$l[] | select(startswith("row=")) | .[4:] | split(" ")[0]
						| select(test("^[1-9][0-9]{0,9}$")) | tonumber
						| . as $n | ([$paths[] | select(.pr == ($n | tostring)) | .p]) as $ps
						| {pr: $n, paths: (if ($ps | length) == 0 or any($ps[]; . == "*") then "*" else $ps end)}]}' 2>/dev/null)" || mcc_lease="null"
				;;
			*) mcc_lease="null" ;;
		esac
		[ -n "${mcc_lease}" ] || mcc_lease="null"
	fi
	case "$(printf '%s' "${CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" in
		false|0|no|off) mcc_live_enabled=false ;;
	esac
	mcc_hold_repo="${CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY:-shubhodeep1/coding-workflows}"
	if [ "${mcc_hold_repo}" != "*" ] && [ "$(printf '%s' "${mcc_hold_repo}" | tr '[:upper:]' '[:lower:]')" != "$(printf '%s' "${MT_REPO}" | tr '[:upper:]' '[:lower:]')" ]; then
		mcc_live_repo=false
	fi
	if declare -p _CLAUDE_LIVE_COPY_HOLD_CACHE >/dev/null 2>&1; then
		for mcc_key in "${!_CLAUDE_LIVE_COPY_HOLD_CACHE[@]}"; do
			[[ "${mcc_key}" =~ ^[1-9][0-9]{0,9}:[0-9a-f]{40}$ ]] || continue
			mcc_outcome="$(jq -r '.outcome // ""' <<< "${_CLAUDE_LIVE_COPY_HOLD_CACHE[${mcc_key}]}" 2>/dev/null)" || mcc_outcome=""
			[[ "${mcc_outcome}" =~ ^[a-z_]{1,40}$ ]] || mcc_outcome="unknown"
			mcc_live_cache="$(jq -c --arg k "${mcc_key}" --arg v "${mcc_outcome}" '.[$k] = $v' <<< "${mcc_live_cache}" 2>/dev/null)" || mcc_live_cache='{}'
		done
	fi
	jq -cn \
		--arg hold "${mcc_hold}" \
		--arg gate "${mcc_gate}" \
		--argjson lane_on "${mcc_lane_on}" \
		--arg defer "${_MT_PRIORITY_LANE_DEFER_CSV:-}" \
		--argjson lease "${mcc_lease}" \
		--argjson live_enabled "${mcc_live_enabled}" \
		--argjson live_repo "${mcc_live_repo}" \
		--argjson live_cache "${mcc_live_cache}" \
		--arg released "${mcc_released}" \
		'{hold_labels: [$hold | split("\n")[] | select(length > 0)],
		  release_gate: $gate,
		  priority_lane: {on: $lane_on, defer: [$defer | split(",")[] | select(test("^[1-9][0-9]{0,9}$")) | tonumber]},
		  lease: $lease,
		  live_copy: {enabled: $live_enabled, repo_applies: $live_repo, cache: $live_cache},
		  active_dispatched: [$released | split(" ")[] | select(test("^[1-9][0-9]{0,9}$")) | tonumber]}'
}

# _mc_tick <prs_json> <base_filter> <lease_tick> [released_prs]: see the block
# header. Runs in a subshell so no failure (set -u included) reaches the tick.
_mc_tick()
{
	( _mc_tick_run "$@" ) || _mt_log "MERGE_CONTROLLER outcome=failed reason=internal_error"
	return 0
}

_mc_tick_run()
{
	set +e
	local mct_prs_json="${1:-}" mct_base_filter="${2:-}" mct_lease_tick="${3:-ran}" mct_released="${4:-}"
	local mct_dir mct_helper mct_default="" mct_candidates mct_tmp mct_now mct_runs_arg="-" mct_rc=0 mct_record_state="written"
	local mct_record_present=0 mct_line mct_pr mct_head mct_base mct_decision mct_reason mct_final mct_since mct_attempts mct_waits
	local mct_queue mct_owned=0 mct_logged=0 mct_record_rc=0
	_mc_mode
	if [ "${_MC_MODE}" = "off" ]; then
		_mt_log "MERGE_CONTROLLER outcome=disabled mode=off"
		return 0
	fi
	mct_dir="$(_mc_script_dir)"
	mct_helper="${mct_dir}/merge_controller.py"
	if [ ! -f "${mct_helper}" ]; then
		_mt_log "MERGE_CONTROLLER outcome=skipped reason=helper_missing"
		return 0
	fi
	if ! command -v python3 >/dev/null 2>&1 || ! command -v jq >/dev/null 2>&1; then
		_mt_log "MERGE_CONTROLLER outcome=skipped reason=tool_missing"
		return 0
	fi
	if ! _mt_resolve_default_branch mct_default; then
		_mt_log "MERGE_CONTROLLER outcome=skipped reason=default_branch_unavailable"
		return 0
	fi
	if [ -n "${mct_base_filter}" ] && [ "${mct_base_filter}" != "${mct_default}" ]; then
		_mt_log "MERGE_CONTROLLER outcome=skipped reason=base_filter"
		return 0
	fi
	# Candidates from the listing _mt_release already holds (no API call).
	mct_candidates="$(printf '%s\n' "${mct_prs_json}" | jq -R --arg repo "${MT_REPO}" --arg base "${mct_default}" '
		fromjson? | select(type == "object" and .draft == false and ((.head_repo // "") | ascii_downcase) == ($repo | ascii_downcase)
			and .base == $base and (((.title // "") | ascii_downcase) | contains("[skip ai]") | not)) | .number' 2>/dev/null | grep -c '^[1-9]')" || mct_candidates=0
	if [ "${mct_candidates:-0}" -eq 0 ]; then
		_mt_log "MERGE_CONTROLLER outcome=decided mode=${_MC_MODE} owned=0 decisions=0 record=skipped"
		return 0
	fi
	if ! _mt_resolve_automation_login; then
		_mt_log "MERGE_CONTROLLER outcome=skipped reason=login_unavailable"
		return 0
	fi
	if ! mct_tmp="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/merge-controller.XXXXXX" 2>/dev/null)"; then
		_mt_log "MERGE_CONTROLLER outcome=skipped reason=tmp_unavailable"
		return 0
	fi
	# Expand the path now: the trap runs when the _mc_tick subshell exits,
	# after this function's locals are gone (set -u is still on).
	# shellcheck disable=SC2064
	trap "rm -rf -- $(printf '%q' "${mct_tmp}")" EXIT
	# The active-run listing: reused when this pass already holds it.
	# Otherwise it is deferred: the snapshot exits 3 only when an approved
	# PR needs it, and only then is it read once (the same seed path
	# _mt_lease_pr_runs_active uses), so a tick with no approved PR makes
	# no listing (#11106 idle savings, §14).
	if [ "${_MT_LEASE_RUNS_STATE}" = "ok" ] && printf '%s' "${_MT_LEASE_RUNS_JSON}" > "${mct_tmp}/runs.json"; then
		mct_runs_arg="${mct_tmp}/runs.json"
	elif [ -z "${_MT_LEASE_RUNS_STATE}" ]; then
		mct_runs_arg="defer"
	fi
	printf '%s\n' "${mct_prs_json}" > "${mct_tmp}/prs.jsonl"
	if ! _mc_context_json "${mct_default}" "${mct_lease_tick}" "${mct_released}" > "${mct_tmp}/context.json" 2>/dev/null \
		|| ! jq -e 'type == "object"' "${mct_tmp}/context.json" >/dev/null 2>&1; then
		_mt_log "MERGE_CONTROLLER outcome=failed reason=context_failed"
		return 0
	fi
	mct_now="$(date -u +%s)"
	mct_rc=0
	python3 -I -B "${mct_helper}" snapshot --repo "${MT_REPO}" --default-branch "${mct_default}" --login "${MT_AUTOMATION_LOGIN}" \
		--prs "${mct_tmp}/prs.jsonl" --runs "${mct_runs_arg}" --context "${mct_tmp}/context.json" \
		--final-ci-workflow "${REVIEW_FINAL_CI_WORKFLOW:-}" --now "${mct_now}" --out "${mct_tmp}/snapshot.json" >/dev/null 2>&1 || mct_rc=$?
	if [ "${mct_rc}" -eq 3 ]; then
		# Approved PRs exist and no listing is held: read it once, then finish
		# the snapshot from the partial one (no second GraphQL query).
		mct_rc=0
		_mt_inflight_review_branches >/dev/null || mct_rc=$?
		_mt_lease_runs_seed "${mct_rc}"
		mct_runs_arg="-"
		if [ "${_MT_LEASE_RUNS_STATE}" = "ok" ] && printf '%s' "${_MT_LEASE_RUNS_JSON}" > "${mct_tmp}/runs.json"; then
			mct_runs_arg="${mct_tmp}/runs.json"
		fi
		mv -f -- "${mct_tmp}/snapshot.json" "${mct_tmp}/partial.json" 2>/dev/null \
			|| { _mt_log "MERGE_CONTROLLER outcome=failed reason=partial_move_failed"; return 0; }
		mct_rc=0
		python3 -I -B "${mct_helper}" snapshot --repo "${MT_REPO}" --default-branch "${mct_default}" --login "${MT_AUTOMATION_LOGIN}" \
			--prs "${mct_tmp}/prs.jsonl" --runs "${mct_runs_arg}" --context "${mct_tmp}/context.json" \
			--final-ci-workflow "${REVIEW_FINAL_CI_WORKFLOW:-}" --now "${mct_now}" --resume "${mct_tmp}/partial.json" \
			--out "${mct_tmp}/snapshot.json" >/dev/null 2>&1 || mct_rc=$?
	fi
	if [ "${mct_rc}" -ne 0 ]; then
		_mt_log "MERGE_CONTROLLER outcome=failed reason=snapshot_failed"
		return 0
	fi
	# No approved (or approval-unreadable) PR: no decision line, so neither
	# the record read nor the record write is made.
	if [ "$(jq -r '.owned // 1' "${mct_tmp}/snapshot.json" 2>/dev/null)" = "0" ]; then
		_mt_log "MERGE_CONTROLLER outcome=decided mode=${_MC_MODE} owned=0 decisions=0 record=skipped"
		return 0
	fi
	: > "${mct_tmp}/record.txt"
	_mc_record_read "${mct_default}" || mct_record_rc=$?
	case "${mct_record_rc}" in
		0)
			mct_record_present=1
			if [ "$(head -n1 <<<"${_MC_RECORD_MSG}")" = "merge-controller v1" ]; then
				printf '%s\n' "${_MC_RECORD_MSG}" > "${mct_tmp}/record.txt"
			else
				# An unreadable record is replaced (its SHA is known, so the CAS
				# stays safe); the decisions start from an empty record.
				_mt_log "MERGE_CONTROLLER outcome=record_invalid base=${mct_default}"
			fi
			;;
		2) ;;
		*) mct_record_state="unreadable" ;;
	esac
	mct_rc=0
	python3 -I -B "${mct_helper}" decide --snapshot "${mct_tmp}/snapshot.json" --record "${mct_tmp}/record.txt" \
		--now "${mct_now}" --record-out "${mct_tmp}/record-next.txt" > "${mct_tmp}/decisions.jsonl" 2>/dev/null || mct_rc=$?
	if [ "${mct_rc}" -eq 2 ]; then
		_mt_log "MERGE_CONTROLLER outcome=failed reason=decide_invalid"
		return 0
	elif [ "${mct_rc}" -ne 0 ]; then
		_mt_log "MERGE_CONTROLLER outcome=failed reason=decide_failed"
		return 0
	fi
	while IFS=$'\t' read -r mct_pr mct_head mct_base mct_decision mct_reason mct_final mct_since mct_attempts mct_waits; do
		mct_owned=$((mct_owned + 1))
		# Defence in depth: only validated tokens reach the log.
		[[ "${mct_pr}" =~ ^[1-9][0-9]{0,9}$ ]] && [[ "${mct_head}" =~ ^[0-9a-f]{40}$ ]] \
			&& [[ "${mct_base}" =~ ^[A-Za-z0-9._/-]{1,200}$ ]] \
			&& [[ "${mct_decision}" =~ ^(wait|hold|merge|sync_base|dispatch_review|dispatch_final_ci)$ ]] \
			&& [[ "${mct_reason}" =~ ^[A-Za-z0-9:._/=@,-]{1,120}$ ]] \
			&& [[ "${mct_final}" =~ ^(passed|running|passed_unposted|failed_infra|failed|partial_failed|cancelled|missing|unknown)$ ]] \
			&& [[ "${mct_since}" =~ ^[0-9]{1,12}$ ]] && [[ "${mct_attempts}" =~ ^(-|[a-z_]+:[0-9]{1,2}(,[a-z_]+:[0-9]{1,2})*)$ ]] \
			&& [[ "${mct_waits}" =~ ^(-|[0-9]{1,20}(,[0-9]{1,20})*)$ ]] || continue
		mct_logged=$((mct_logged + 1))
		_mt_log "MERGE_CONTROLLER pr=${mct_pr} head=${mct_head} base=${mct_base} mode=${_MC_MODE} decision=${mct_decision} reason=${mct_reason} final_ci=${mct_final} since=${mct_since} attempts=${mct_attempts} waits_on=${mct_waits}"
		mct_queue="$(printf '%s\n' "${_MC_QUEUE_NOTES}" | awk -v p="${mct_pr}" '$1 == p { t = $2 } END { print t }')"
		if [ -z "${mct_queue}" ]; then
			if [ "${mct_lease_tick}" = "skipped_idle" ]; then
				mct_queue="idle_skip"
			else
				mct_queue="none"
			fi
		fi
		_mt_log "MERGE_CONTROLLER_COMPARE pr=${mct_pr} head=${mct_head} controller=${mct_decision}:${mct_reason} queue=${mct_queue}"
	done < <(jq -r 'select(type == "object")
		| [(.pr | tostring), .head, .base, .decision, .reason, .final_ci, (.since | tostring),
			(if (.attempts | type) == "object" and (.attempts | length) > 0 then ([.attempts | to_entries[] | "\(.key):\(.value)"] | join(",")) else "-" end),
			(if (.waits_on | type) == "array" and (.waits_on | length) > 0 then ([.waits_on[] | tostring] | join(",")) else "-" end)]
		| @tsv' "${mct_tmp}/decisions.jsonl" 2>/dev/null)
	# Phase 3 (issue #12389): in `on` the act step makes the record writes
	# (tick claim, then one claim per action). A failed source falls back to
	# the shadow write below.
	if [ "${_MC_MODE}" = "on" ]; then
		if [ "${mct_record_state}" = "unreadable" ]; then
			_mt_log "MERGE_CONTROLLER outcome=act_skipped reason=record_unreadable"
		elif [ ! -s "${mct_tmp}/record-next.txt" ]; then
			mct_record_state="failed"
		else
			# shellcheck source=/dev/null
			if source "${mct_dir}/merge_controller_act.sh" 2>/dev/null && declare -F _mc_act_run >/dev/null 2>&1; then
				[ "${mct_record_present}" -eq 1 ] || { _MC_RECORD_SHA=""; _MC_RECORD_TREE=""; }
				_mc_act_run "${mct_tmp}" "${mct_default}"
				mct_record_state="${_MC_ACT_RECORD_STATE:-failed}"
				_mt_log "MERGE_CONTROLLER outcome=decided mode=${_MC_MODE} owned=${mct_owned} decisions=${mct_logged} record=${mct_record_state}"
				return 0
			fi
			_mt_log "MERGE_CONTROLLER outcome=act_unavailable mode=on"
		fi
	fi
	if [ "${mct_record_state}" != "unreadable" ]; then
		if [ ! -s "${mct_tmp}/record-next.txt" ]; then
			mct_record_state="failed"
		else
			[ "${mct_record_present}" -eq 1 ] || { _MC_RECORD_SHA=""; _MC_RECORD_TREE=""; }
			_mc_record_write "${mct_default}" "$(cat -- "${mct_tmp}/record-next.txt")"
			mct_record_state="${_MC_RECORD_WRITE_STATE:-failed}"
		fi
	fi
	_mt_log "MERGE_CONTROLLER outcome=decided mode=${_MC_MODE} owned=${mct_owned} decisions=${mct_logged} record=${mct_record_state}"
	return 0
}

_mt_release() {
	local base_filter="${BASE_BRANCH:-}" prs_json line num head base labels files blockers inflight_review_branches="" released=0 examined=0
	local release_queue_comment_id release_comment_body release_label_restored
	# The active-run listing is read once, lazily, the first time a queued PR
	# passes the base filter (issue #5443): "" = not read yet, "complete", or
	# "incomplete". An incomplete listing proves nothing about active reviews,
	# so every queued PR stays queued this invocation and the next close event
	# or poll tick retries.
	local release_runs_listing_state="" release_listing_file="" release_listing_rc=1
	# Per-reason leave-queued counts for MERGE_TRAIN_RELEASE_SUMMARY, so a tick
	# that examines queued PRs and releases none can be attributed. Each counted
	# branch is terminal for its PR, so released + the counts == examined.
	local release_count_overlap=0 release_count_active_review=0 release_count_runs_incomplete=0
	local release_count_files_unavailable=0 release_count_blockers_unavailable=0 release_count_marker_unavailable=0
	local release_count_claim_skipped=0 release_count_dispatch_failed=0
	local release_created_at="" release_created_epoch="" release_oldest_created_epoch="" release_oldest_age="none"
	# Queue-age note (_mt_release_stall_alert): the oldest queued PR and the
	# PRs this pass released, so a PR released just now is never reported.
	local release_oldest_pr="" release_released_prs=" "
	local release_now_epoch
	# API-cost counters (analysis/workflow-optimization-2026-10-08.md, GH API
	# Call Audit #1): reset per pass; they add no calls and change no decision.
	local release_start_ms release_elapsed_ms=0 release_active_listing_calls=0
	release_start_ms="$(_mt_now_ms)"
	_MT_FILE_LIST_FETCHES=0
	_MT_FILE_LIST_CACHE_HITS=0
	release_now_epoch="$(date -u +%s)"
	MT_EVAL_SOURCE="release"
	if ! prs_json="$(_mt_list_open_prs "")"; then
		_mt_warn "merge-train release: could not list open PRs; fail-open (nothing released)."
		return 0
	fi
	while IFS= read -r line; do
		[ -n "${line}" ] || continue
		num="$(printf '%s' "${line}" | jq -r '.number')"
		head="$(printf '%s' "${line}" | jq -r '.head')"
		base="$(printf '%s' "${line}" | jq -r '.base')"
		labels="$(printf '%s' "${line}" | jq -r '.labels | join(",")')"
		[[ "${num}" =~ ^[1-9][0-9]*$ ]] || continue
		_mt_has_label "${labels}" || continue
		if [ -n "${base_filter}" ] && [ "${base}" != "${base_filter}" ]; then
			continue
		fi
		examined=$((examined + 1))
		# Oldest queued age: created_at is already in the _mt_list_open_prs
		# output, so this adds no API call (CLAUDE.md §14). A missing or
		# malformed timestamp is skipped (fail-open).
		release_created_at="$(printf '%s' "${line}" | jq -r '.created_at // ""' 2>/dev/null || true)"
		if release_created_epoch="$(_mt_iso_epoch "${release_created_at}")" && [[ "${release_created_epoch}" =~ ^[0-9]+$ ]]; then
			if [ -z "${release_oldest_created_epoch}" ] || [ "${release_created_epoch}" -lt "${release_oldest_created_epoch}" ]; then
				release_oldest_created_epoch="${release_created_epoch}"
				release_oldest_pr="${num}"
			fi
		fi
		if [ -z "${release_runs_listing_state}" ]; then
			# Counted here, not inside the listing.
			release_active_listing_calls=$((release_active_listing_calls + 1))
			release_listing_rc=1
			# Issue #9983 G2: in this shell (stdout to a temp file), so the raw
			# runs seed the lease tick's cache and the tick lists no second
			# time. Without a temp file the listing runs in $(...) as before.
			if release_listing_file="$(mktemp "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/merge-train-runs.XXXXXX" 2>/dev/null)"; then
				_mt_inflight_review_branches > "${release_listing_file}" && release_listing_rc=0
				inflight_review_branches="$(cat -- "${release_listing_file}" 2>/dev/null)" || release_listing_rc=1
				rm -f -- "${release_listing_file}"
				_mt_lease_runs_seed "${release_listing_rc}"
				# Only a good seed replaces the tick's own listing pass; a failed
				# one lets the tick try again.
				[ "${_MT_LEASE_RUNS_STATE}" != "ok" ] || _MT_LEASE_RUNS_SEEDED=1
			elif inflight_review_branches="$(_mt_inflight_review_branches)"; then
				release_listing_rc=0
			fi
			if [ "${release_listing_rc}" = 0 ]; then
				release_runs_listing_state="complete"
			else
				release_runs_listing_state="incomplete"
				inflight_review_branches=""
				_mt_warn "merge-train release: could not list every active review run; leaving queued PRs queued for the next close event or poll tick."
			fi
		fi
		if [ "${release_runs_listing_state}" != "complete" ]; then
			_mt_log "MERGE_TRAIN_RELEASE_RUNS_INCOMPLETE pr=${num} head=${head} action=leave_queued"
			release_count_runs_incomplete=$((release_count_runs_incomplete + 1))
			continue
		fi
		# An empty head is never a pattern: grep -Fx with "" matches a blank
		# line, and a run whose head_branch is "" prints one.
		if [ -n "${inflight_review_branches}" ] && grep -Fxq -e "pr:${num}" ${head:+-e "${head}"} <<<"${inflight_review_branches}"; then
			_mt_log "MERGE_TRAIN_RELEASE_ACTIVE pr=${num} head=${head} action=leave_queued"
			release_count_active_review=$((release_count_active_review + 1))
			continue
		fi
		files=""
		if ! _mt_pr_files_into files "${num}"; then
			_mt_warn "merge-train release: could not list files for queued PR #${num}; leaving it queued."
			release_count_files_unavailable=$((release_count_files_unavailable + 1))
			continue
		fi
		blockers=""
		if ! _mt_blockers_for_into blockers "${num}" "${base}" "${files}" "${prs_json}"; then
			_mt_warn "merge-train release: could not evaluate blockers for PR #${num}; leaving it queued."
			release_count_blockers_unavailable=$((release_count_blockers_unavailable + 1))
			continue
		fi
		if [ -n "${blockers}" ]; then
			_mt_log "MERGE_TRAIN_STILL_QUEUED pr=${num} blockers=$(printf '%s\n' "${blockers}" | sed 's/:.*//' | paste -sd, -)"
			release_count_overlap=$((release_count_overlap + 1))
			continue
		fi
		release_queue_comment_id=""
		if ! _mt_resolve_automation_login || ! release_queue_comment_id="$(_mt_find_marker_comment_id "${num}" "${MT_MARKER}")"; then
			_mt_warn "merge-train release: could not inspect the queue marker for PR #${num}; leaving it queued to avoid arming a false bypass."
			release_count_marker_unavailable=$((release_count_marker_unavailable + 1))
			continue
		fi
		if [[ "${release_queue_comment_id}" =~ ^[0-9]+$ ]] && \
		   ! _mt_replace_comment "${release_queue_comment_id}" "${MT_RETIRED_MARKER}
**Merge train release claimed.** The train found no older overlapping PRs and is dispatching review."; then
			_mt_warn "merge-train release: could not retire the queue marker for PR #${num}; leaving it queued."
			release_count_marker_unavailable=$((release_count_marker_unavailable + 1))
			continue
		fi
		# Claim this release by removing the queue label. Concurrent release
		# invocations cannot both claim it. The queued marker is retired first so
		# an automation-owned label removal can never look like a human bypass.
		if ! gh_retry gh api -X DELETE "repos/${MT_REPO}/issues/${num}/labels/$(printf '%s' "${MT_LABEL}" | jq -sRr @uri)" >/dev/null 2>&1; then
			_mt_log "MERGE_TRAIN_RELEASE_CLAIM_SKIPPED pr=${num} action=leave_to_peer"
			release_count_claim_skipped=$((release_count_claim_skipped + 1))
			continue
		fi
		if _mt_dispatch_review "${num}" "${head}"; then
			release_comment_body="${MT_RELEASED_MARKER}
**Merge train released.** Every older PR that edited the same files has merged or closed; the review/autofix run was re-dispatched for \`${head}\`."
			_mt_upsert_comment "${num}" "${MT_RELEASED_MARKER}" "${release_comment_body}" \
				|| _mt_warn "merge-train release: could not upsert the released comment for PR #${num}; continuing."
			released=$((released + 1))
			release_released_prs="${release_released_prs}${num} "
			_mt_log "MERGE_TRAIN_RELEASED pr=${num} source=release"
		else
			release_count_dispatch_failed=$((release_count_dispatch_failed + 1))
			release_label_restored="false"
			if GH_RETRY_IDEMPOTENT=true gh_retry gh api -X POST "repos/${MT_REPO}/issues/${num}/labels" -f "labels[]=${MT_LABEL}" >/dev/null 2>&1; then
				release_label_restored="true"
			else
				_mt_warn "merge-train release: dispatch and ${MT_LABEL} restoration both failed for PR #${num}; a later PR event must re-evaluate it."
			fi
			if [[ "${release_queue_comment_id}" =~ ^[0-9]+$ ]] && [ "${release_label_restored}" = "true" ]; then
				_mt_replace_comment "${release_queue_comment_id}" "${MT_MARKER}
**Review queued (merge train).** Every older overlapping PR has closed, but the review workflow dispatch failed. Automatic release will retry on the next close event or poll tick." \
					|| _mt_warn "merge-train release: could not restore the queue marker for PR #${num}; the queue label remains authoritative."
			fi
			if [ "${release_label_restored}" = "true" ]; then
				_mt_warn "merge-train release: PR #${num} unblocked but the review workflow could not be dispatched; ${MT_LABEL} was restored for the next close event or poll tick."
			else
				_mt_warn "merge-train release: PR #${num} remains unlabelled after dispatch and label restoration failed; its retired marker cannot be mistaken for a human bypass."
			fi
		fi
	done < <(printf '%s\n' "${prs_json}")
	# Lease hand-off first (a closed holder frees its lease), then the
	# final-CI resume, whose merge-mode lease check then sees the freed lease.
	# Issue #9983: a review dispatched by this pass is not in the listing taken
	# before it, and GitHub creates the run after the dispatch returns, so a
	# second listing could miss it too. The tick instead counts a holder whose
	# `[pr:<n>]` review this pass dispatched as active (holder_runs_active),
	# and reuses the seeded listing for every other holder (one pass).
	_MT_LEASE_DISPATCHED_PRS="${release_released_prs}"
	# Issue #10612: the tick's eligibility check posts the visible `.claude`
	# live-copy hold (latch comment, ai:needs-human, operator-step entry).
	# Issue #11106: on a pass that released nothing, the idle probe skips the
	# lease tick when no PR waits and every lease record is released
	# (_mt_lease_idle_probe; any doubt runs the tick).
	local release_lease_tick="ran"
	if [ "${released}" -eq 0 ] && _mt_lease_idle_probe "${prs_json}"; then
		release_lease_tick="skipped_idle"
	else
		_CLAUDE_LIVE_COPY_HOLD_ELIGIBLE_MODE="apply"
		_mt_merge_lease_tick "${prs_json}" "${base_filter}" || true
		_CLAUDE_LIVE_COPY_HOLD_ELIGIBLE_MODE="check"
	fi
	_MT_LEASE_REFS_SEED=""
	_MT_LEASE_DISPATCHED_PRS=""
	_mt_final_ci_merge_resume "${prs_json}" "${base_filter}" || true
	# Merge queue controller, Phase 1 shadow (issue #12240): decide and log only.
	_mc_tick "${prs_json}" "${base_filter}" "${release_lease_tick}" "${release_released_prs}" || true
	if [ -n "${release_oldest_created_epoch}" ]; then
		release_oldest_age=$((release_now_epoch - release_oldest_created_epoch))
		# Clock skew: a future-dated PR reports 0, never a negative age.
		[ "${release_oldest_age}" -ge 0 ] || release_oldest_age=0
	fi
	# Fields are only ever appended, never reordered or renamed: the per-reason
	# fields (overlap= through oldest_queued_age_secs=) were appended after
	# base_filter= so the prefix and first three fields stay byte-identical.
	# The API-cost fields (file_list_fetches= through elapsed_ms=) are appended
	# last, after oldest_queued_age_secs=; they add no calls. lease_tick=
	# (issue #11106: ran|skipped_idle) is appended after elapsed_ms=.
	release_elapsed_ms=$(( $(_mt_now_ms) - release_start_ms ))
	[ "${release_elapsed_ms}" -ge 0 ] || release_elapsed_ms=0
	_mt_log "MERGE_TRAIN_RELEASE_SUMMARY examined=${examined} released=${released} base_filter=${base_filter:-*} overlap=${release_count_overlap} active_review=${release_count_active_review} runs_incomplete=${release_count_runs_incomplete} files_unavailable=${release_count_files_unavailable} blockers_unavailable=${release_count_blockers_unavailable} marker_unavailable=${release_count_marker_unavailable} claim_skipped=${release_count_claim_skipped} dispatch_failed=${release_count_dispatch_failed} oldest_queued_age_secs=${release_oldest_age} file_list_fetches=${_MT_FILE_LIST_FETCHES} file_list_cache_hits=${_MT_FILE_LIST_CACHE_HITS} active_listing_calls=${release_active_listing_calls} elapsed_ms=${release_elapsed_ms} lease_tick=${release_lease_tick}"
	if [ -z "${base_filter}" ] && [ -n "${release_oldest_pr}" ] && [[ "${release_oldest_age}" =~ ^[0-9]+$ ]] \
		&& [[ "${release_released_prs}" != *" ${release_oldest_pr} "* ]]; then
		_mt_release_stall_alert "${release_oldest_pr}" "${release_oldest_age}" "$((examined - released))" \
			"released=${released} overlap=${release_count_overlap} active_review=${release_count_active_review} runs_incomplete=${release_count_runs_incomplete}" || true
	fi
	return 0
}

case "${MT_SUBCOMMAND}" in
	gate) _mt_gate ;;
	release) _mt_release ;;
	*)
		echo "usage: review_merge_train.sh gate|release" >&2
		exit 2
		;;
esac
