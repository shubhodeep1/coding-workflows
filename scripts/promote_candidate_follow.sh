#!/usr/bin/env bash
# promote_candidate_follow.sh — keep the `promote-candidate` branch at the main
# tip between promote cycles (Phase 2 of
# docs/plans/pin-promote-cycle-to-candidate-plan.md).
#
# The 13 `.github/workflows/internal-*.yml` wrappers call their reusable
# workflows at `@promote-candidate`. While a promote cycle is in flight the
# lightweight or annotated tag `promote-cycle-frozen` points at the candidate
# and this script leaves the branch alone; between cycles it fast-forwards the
# branch to the main tip. Every move is `force=false`, so the owner ruleset can
# forbid force updates and deletion. This script never creates branch
# protection; an unprotected branch gets one CRITICAL alert per UTC day.
#
# Run by .github/workflows/promote-candidate-follow.yml (push to main, hourly
# schedule, workflow_dispatch). Environment (defaults live here, §8):
#   GITHUB_REPOSITORY, GH_TOKEN      required
#   PROMOTE_CYCLE_PIN_ENABLED        default true; `false` ignores the freeze tag
#   PROMOTE_CYCLE_FREEZE_MAX_SECS    default 172800; past this age the freeze is
#                                    checked for a live owning cycle (issue #11242)
#   PROMOTE_CYCLE_FREEZE_IDLE_SECS   default 21600; an owning cycle whose newest
#                                    pipeline comment is older than this is idle
#   PROMOTE_CYCLE_FREEZE_HARD_MAX_SECS
#                                    default 345600; an older freeze is deleted
#                                    whatever its cycle does. A value not above
#                                    PROMOTE_CYCLE_FREEZE_MAX_SECS restores the
#                                    old delete-at-MAX behaviour (rollback)
#   PROMOTE_FOLLOW_FREEZE_ALERT_FILE default empty; which freeze-extension alerts
#                                    were already sent for the current tag object
#                                    (kept in the same Actions cache directory)
#   PROMOTE_CYCLE_INFRA_CRASH_LIMIT  default 3; 0 turns the crash-limit release off
#   COMPREHENSIVE_CYCLE_MARKER_TRUSTED_ASSOCIATIONS
#                                    default OWNER,MEMBER,COLLABORATOR (the poller's rule)
#   PROMOTE_FOLLOW_CRASH_PROGRESS_FILE
#                                    default empty (no carry-over); the crash-scan
#                                    progress file the workflow restores from and
#                                    saves to the Actions cache between runs
#   TG_BOT_SECRET / TG_CHAT_ID       alerts through scripts/tg_helpers.sh
#   GITHUB_EVENT_NAME                the unprotected alert fires only on `schedule`
#
# Crash-limit release (issue #10753): while a promote cycle is frozen, the
# poller runs the frozen candidate's code (internal-orchestrate-poll.yml calls
# orchestrate_poll.yml@promote-candidate), so the poller's infra-crash escape
# (#10711) cannot run before the candidate carries it. This script runs from
# main, so it applies the same check (follow_infra_crash_check): it finds the
# pinned ai:comprehensive-test-pending tracking issue whose trusted
# apply-analysis marker names the tag's candidate, reads that cycle's state,
# counts the review / final-CI runs of the cycle's PRs that died from runner
# infrastructure loss since frozen_at (ledger runs plus
# `ci_cancelled_rerun.py infra-crash-scan`, the poller's formula), and at
# PROMOTE_CYCLE_INFRA_CRASH_LIMIT with main ahead of the candidate deletes the
# tag, posts the poller's marker comment and one WARNING alert, then
# fast-forwards the branch in the same run. Every failure keeps the freeze
# (exit 0, PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=<token> source=follower).
# It never writes orchestrator state: the trusted marker comment tells the
# poller, whose gate then defers the promotion as pin_released.
# Progress carry-over: the poller keeps its scan progress in the cycle state,
# which the follower never writes, and a candidate older than #10713 has no
# ledger at all. So the follower keeps its own crash runs, checked attempt keys
# and PR -> issue map in PROMOTE_FOLLOW_CRASH_PROGRESS_FILE, which the workflow
# restores from and saves to the Actions cache (written only by runs on main).
# The file counts only for the same tag object, candidate, frozen_at and
# tracking issue; anything else starts empty. Each hourly run then classifies
# only attempts it has not seen, and the count grows like the poller's ledger.
# Just before the DELETE the run reads the tracking issue's comments and the
# tag again: a promotion that left `pending`, a trusted marker or tripped state
# (the frozen poller may have moved during the scan) keeps the freeze, and a
# tag that now points at another object is left alone (reason=tag_changed).
#
# GitHub API calls per run (§14): 3 reads (branch, tag ref, main ref), 1 more
# read only when the tag exists (annotated tag object), at most 1 write (POST,
# PATCH, or DELETE then PATCH). No other workflow reads this branch or tag, so
# no existing call can supply the data. Only while a fresh annotated freeze tag
# exists, the pin is on and the crash limit is above 0, the crash-limit check
# adds: 1 `user` read, 1 issue listing, the paginated comments of at most 5
# labelled issues, the scan's run listings (at most 3 pages per review wrapper
# and ci.yml) plus classification reads for at most FOLLOW_CRASH_SCAN_MAX_READS
# attempts, 1 compare (only at the limit), the tracking issue's comments and
# the tag ref once more (only at the limit with main ahead), and at most 1
# DELETE and 1 comment POST. The poller's own reads are in the frozen
# candidate's process, so none of them can be shared. Run lookups stay the
# scan's per-workflow listings filtered by creation time since frozen_at (the
# poller's formula, so both count the same runs) rather than one
# `actions/runs?head_sha=` call per wave PR: a wave PR has a new head SHA after
# every push, so a per-head lookup would miss attempts of earlier heads. The
# carried-over progress keeps classification reads to attempts not seen yet.
#
# Freeze liveness (issue #11242): a healthy promote cycle can take 48-52 h,
# longer than PROMOTE_CYCLE_FREEZE_MAX_SECS. A freeze older than that is no
# longer deleted on age alone: follow_freeze_liveness finds the owning cycle
# (the same lookup the crash check uses, follow_find_cycle, run once per run)
# and keeps the freeze (outcome=frozen_extended) while the token's own login
# commented on the tracking issue within PROMOTE_CYCLE_FREEZE_IDLE_SECS, or
# while the cycle cannot be read (fail closed). An idle or missing cycle, and
# any freeze older than PROMOTE_CYCLE_FREEZE_HARD_MAX_SECS, is deleted as
# before (outcome=stale_tag_deleted), after one more tag read: a tag gone
# meanwhile (reason=tag_gone) is not deleted, and one that changed or cannot be
# read (reason=tag_changed|tag_unavailable) keeps the freeze (outcome=skipped).
# One detail line per age decision:
#   PROMOTE_CYCLE_FREEZE_AGE outcome=extended|deleted|skipped liveness=<alive|unknown|
#     idle|not_found|unchecked> reason=<token|none> age_secs=<n>
#     tracking_issue=<n|none> last_progress_age_secs=<n|unknown>
# The extension sends one WARNING alert per tag object, and one CRITICAL alert
# once the freeze is within PROMOTE_CYCLE_FREEZE_IDLE_SECS of the hard ceiling.
# A freeze between the two limits makes the crash check's cycle reads (1 user
# read, 1 issue listing, at most 5 paginated comment reads), shared with the
# crash check in the same run, plus 1 pulls listing (one page of 100, only
# when the tracking issue has no recent pipeline comment: the poller skips
# unchanged-state writes, so its wave and final PRs are the other progress
# signal); past the hard ceiling no extra read is made.
#
# Every exit prints exactly one line:
#   PROMOTE_CANDIDATE_FOLLOW outcome=<advanced|current|frozen|frozen_extended|created|
#     unfrozen_disabled|stale_tag_deleted|crash_limit_released|unprotected|error>
#     [action=] [age_secs= tracking_issue=] [crashes=] [from= to=] [reason=] protected=<true|false|unknown>
#   (age_secs= alone also appears on frozen when the freeze age is known)
# Exit 0 for every outcome except `error` (exit 1). The token is never printed.

set -euo pipefail

FOLLOW_BRANCH="promote-candidate"
FOLLOW_TAG="promote-cycle-frozen"
FOLLOW_DEFAULT_FREEZE_MAX_SECS=172800
FOLLOW_DEFAULT_INFRA_CRASH_LIMIT=3
FOLLOW_DEFAULT_FREEZE_IDLE_SECS=21600
FOLLOW_DEFAULT_FREEZE_HARD_MAX_SECS=345600
FOLLOW_FREEZE_ALERT_FILE="${PROMOTE_FOLLOW_FREEZE_ALERT_FILE:-}"
FOLLOW_FREEZE_ALERT_SCHEMA="promote_follow_freeze_alerts.v1"
# Classification reads per follower run. The follower runs hourly, not every
# poller tick, so it reads more attempts per run than the poller's cap of 5.
FOLLOW_CRASH_SCAN_MAX_READS=30
FOLLOW_PROGRESS_FILE="${PROMOTE_FOLLOW_CRASH_PROGRESS_FILE:-}"
FOLLOW_PROGRESS_SCHEMA="promote_follow_crash_progress.v1"
FOLLOW_CRASH_LABEL="ai:comprehensive-test-pending"
FOLLOW_CRASH_MARKER="<!-- promote-cycle-infra-crash-escape -->"
FOLLOW_CRASH_TRUSTED_ASSOCIATIONS="${COMPREHENSIVE_CYCLE_MARKER_TRUSTED_ASSOCIATIONS:-OWNER,MEMBER,COLLABORATOR}"
FOLLOW_CRASHES=""
FOLLOW_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FOLLOW_PROTECTED="unknown"

follow_emit()
{
	# $1 outcome, rest: key=value fields
	local outcome="$1"
	shift
	local line="PROMOTE_CANDIDATE_FOLLOW outcome=${outcome}"
	local field
	for field in "$@"; do
		[ -n "${field}" ] && line="${line} ${field}"
	done
	echo "${line} protected=${FOLLOW_PROTECTED}"
}

follow_fail()
{
	follow_emit error "reason=$1"
	exit 1
}

if [ ! -r "${FOLLOW_SCRIPT_DIR}/gh_helpers.sh" ]; then
	follow_fail helpers_missing
fi
# shellcheck source=gh_helpers.sh
# shellcheck disable=SC1091
source "${FOLLOW_SCRIPT_DIR}/gh_helpers.sh"
if [ -r "${FOLLOW_SCRIPT_DIR}/tg_helpers.sh" ]; then
	# shellcheck source=tg_helpers.sh
	# shellcheck disable=SC1091
	source "${FOLLOW_SCRIPT_DIR}/tg_helpers.sh"
fi

follow_alert()
{
	# $1 message, $2 level (default CRITICAL)
	if type tg_send_msg >/dev/null 2>&1; then
		tg_send_msg "$1" "${2:-CRITICAL}" >/dev/null 2>&1 || true
	else
		echo "::warning::promote_candidate_follow: tg_helpers.sh not available; alert not sent" >&2
	fi
}

REPO="${GITHUB_REPOSITORY:-}"
if ! [[ "${REPO}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
	follow_fail invalid_repository
fi
if [ -z "${GH_TOKEN:-}" ]; then
	follow_fail gh_token_missing
fi

PIN_ENABLED=true
_pin_raw="${PROMOTE_CYCLE_PIN_ENABLED:-true}"
if [ "$(printf '%s' "${_pin_raw}" | tr '[:upper:]' '[:lower:]')" = "false" ]; then
	PIN_ENABLED=false
fi

FREEZE_MAX_SECS="${PROMOTE_CYCLE_FREEZE_MAX_SECS:-${FOLLOW_DEFAULT_FREEZE_MAX_SECS}}"
if ! [[ "${FREEZE_MAX_SECS}" =~ ^[0-9]{1,12}$ ]] || [ "$(( 10#${FREEZE_MAX_SECS} ))" -eq 0 ]; then
	echo "::warning::PROMOTE_CYCLE_FREEZE_MAX_SECS is not a positive integer; using ${FOLLOW_DEFAULT_FREEZE_MAX_SECS}" >&2
	FREEZE_MAX_SECS="${FOLLOW_DEFAULT_FREEZE_MAX_SECS}"
fi
FREEZE_MAX_SECS="$(( 10#${FREEZE_MAX_SECS} ))"

# follow_positive_secs <name> <raw> <default>: the FREEZE_MAX_SECS parsing for
# the liveness settings (issue #11242); prints the value, warns on fallback.
follow_positive_secs()
{
	local name="$1" raw="$2" fallback="$3"
	if ! [[ "${raw}" =~ ^[0-9]{1,12}$ ]] || [ "$(( 10#${raw} ))" -eq 0 ]; then
		echo "::warning::${name} is not a positive integer; using ${fallback}" >&2
		raw="${fallback}"
	fi
	echo "$(( 10#${raw} ))"
}
FREEZE_IDLE_SECS="$(follow_positive_secs PROMOTE_CYCLE_FREEZE_IDLE_SECS "${PROMOTE_CYCLE_FREEZE_IDLE_SECS:-${FOLLOW_DEFAULT_FREEZE_IDLE_SECS}}" "${FOLLOW_DEFAULT_FREEZE_IDLE_SECS}")"
FREEZE_HARD_MAX_SECS="$(follow_positive_secs PROMOTE_CYCLE_FREEZE_HARD_MAX_SECS "${PROMOTE_CYCLE_FREEZE_HARD_MAX_SECS:-${FOLLOW_DEFAULT_FREEZE_HARD_MAX_SECS}}" "${FOLLOW_DEFAULT_FREEZE_HARD_MAX_SECS}")"
if [ "${FREEZE_HARD_MAX_SECS}" -le "${FREEZE_MAX_SECS}" ]; then
	# Rollback switch: no extension, the freeze is deleted at FREEZE_MAX_SECS.
	echo "::warning::PROMOTE_CYCLE_FREEZE_HARD_MAX_SECS is not above PROMOTE_CYCLE_FREEZE_MAX_SECS; the freeze is deleted at PROMOTE_CYCLE_FREEZE_MAX_SECS" >&2
	FREEZE_HARD_MAX_SECS="${FREEZE_MAX_SECS}"
fi

FOLLOW_TMP="$(mktemp -d "${TMPDIR:-/tmp}/promote_candidate_follow.XXXXXX")" || follow_fail tmpdir_unavailable
trap 'rm -rf "${FOLLOW_TMP}"' EXIT

# follow_api <out-file> <gh api args...>: runs gh_api_retry in this shell so
# GH_API_RETRY_LAST_STATUS stays readable; prints the exit code to FOLLOW_RC.
FOLLOW_RC=0
follow_api()
{
	local out="$1"
	shift
	FOLLOW_RC=0
	gh_api_retry "$@" > "${out}" || FOLLOW_RC=$?
}

follow_is_not_found()
{
	[ "${FOLLOW_RC}" -ne 0 ] && [ "${GH_API_RETRY_LAST_STATUS:-}" = "404" ]
}

# follow_json_get <file> <key>...: print a nested string or boolean field
# (booleans as true/false), or nothing when it is missing or another type.
follow_json_get()
{
	python3 -I -B -c '
import json, sys
try:
	value = json.load(open(sys.argv[1], encoding="utf-8"))
	for key in sys.argv[2:]:
		value = value[key] if isinstance(value, dict) else None
except Exception:
	value = None
if isinstance(value, bool):
	print("true" if value else "false")
elif isinstance(value, str):
	sys.stdout.write(value)
' "$@" 2>/dev/null || true
}

follow_valid_sha()
{
	[[ "$1" =~ ^[0-9a-f]{40}$ ]]
}

# follow_crash_skip <reason> [key=value...]: one skip line; the freeze stays.
follow_crash_skip()
{
	local reason="$1"
	shift
	local line="PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=${reason} source=follower"
	local field
	for field in "$@"; do
		[ -n "${field}" ] && line="${line} ${field}"
	done
	echo "${line}"
}

# Why the last follow_crash_cycle_state call failed (issue #12691, log only):
# FOLLOW_STATE_DETAIL is one fixed token (comments_filter|extract_failed|empty|
# oversize|schema_invalid; empty on success) and FOLLOW_STATE_BYTES the
# extracted state's measured size (0 when it was not measured).
FOLLOW_STATE_DETAIL=""
FOLLOW_STATE_BYTES=0

# follow_crash_cycle_state <comments-file> <login> <state-out>: the V2 state
# chain from the login's own comments (8 MiB cap). Returns 1 when it is
# missing or invalid; prints nothing. Sets FOLLOW_STATE_DETAIL and
# FOLLOW_STATE_BYTES (see above) for the callers' skip lines.
follow_crash_cycle_state()
{
	local comments="$1" login="$2" state="$3" state_bytes
	FOLLOW_STATE_DETAIL=""
	FOLLOW_STATE_BYTES=0
	jq -c --arg login "${login}" '[.[]? | select((.user.login // "") == $login)]' "${comments}" > "${state}.comments" 2>/dev/null \
		|| { FOLLOW_STATE_DETAIL=comments_filter; return 1; }
	PYTHONDONTWRITEBYTECODE=1 python3 "${FOLLOW_SCRIPT_DIR}/orchestrate_state_v2.py" extract \
		--comments-json "${state}.comments" > "${state}" 2>/dev/null || { FOLLOW_STATE_DETAIL=extract_failed; return 1; }
	state_bytes="$(wc -c < "${state}" 2>/dev/null | tr -d ' \n' || true)"
	# A size that cannot be read is unusable like an empty state.
	[[ "${state_bytes}" =~ ^[0-9]+$ ]] || { FOLLOW_STATE_DETAIL=empty; return 1; }
	FOLLOW_STATE_BYTES="${state_bytes}"
	[ "${state_bytes}" -gt 0 ] || { FOLLOW_STATE_DETAIL=empty; return 1; }
	[ "${state_bytes}" -le $((8 * 1024 * 1024)) ] || { FOLLOW_STATE_DETAIL=oversize; return 1; }
	jq -e 'type == "object" and (.schema_version == "orchestrate_state.v1") and (.status | type == "string")
		and (.waves | type == "array") and (.current_wave | type == "number") and (.total_waves | type == "number")
		and (.issue_number_map | type == "object") and (.pending_issue_defs | type == "object")' "${state}" >/dev/null 2>&1 \
		|| { FOLLOW_STATE_DETAIL=schema_invalid; return 1; }
}

# follow_crash_cycle_gates <comments-file> <state-file> <tracking>: the gates
# against a second trip (state tripped or a trusted marker comment) and a
# promotion that already left `pending`. Prints the skip line and returns 1
# when a gate holds.
follow_crash_cycle_gates()
{
	local comments="$1" state="$2" tracking="$3" promotion_status
	if [ "$(jq -r '.promote_cycle_infra_crash.tripped // false' "${state}" 2>/dev/null || echo false)" = "true" ] \
		|| jq -e --arg trusted "${FOLLOW_CRASH_TRUSTED_ASSOCIATIONS}" --arg marker "${FOLLOW_CRASH_MARKER}" '
			def trusted: (((.author_association // "") as $a | ($trusted | split(",") | map(gsub("^\\s+|\\s+$"; "")) | index($a)) != null)
			              or ((.user.login // "") == "github-actions[bot]"));
			any(.[]?; type == "object" and ((.body // "") | type == "string" and contains($marker)) and trusted)' "${comments}" >/dev/null 2>&1; then
		follow_crash_skip already_released "tracking_issue=${tracking}"
		return 1
	fi
	promotion_status="$(jq -r '.comprehensive_promotion.status // "pending" | tostring' "${state}" 2>/dev/null || echo pending)"
	if [ "${promotion_status}" != "pending" ]; then
		[[ "${promotion_status}" =~ ^[a-z_]{1,40}$ ]] || promotion_status="invalid"
		follow_crash_skip promotion_started "tracking_issue=${tracking}" "status=${promotion_status}"
		return 1
	fi
	return 0
}

# follow_crash_save_progress <tracking> <candidate> <since>: writes the
# `progress` object of ${FOLLOW_TMP}/ledger.json to PROMOTE_FOLLOW_CRASH_PROGRESS_FILE
# (no-op when unset) and sets the step output crash_progress=saved, which
# gates the workflow's cache save. A write failure only warns: the next run
# then starts from the previous cache entry.
follow_crash_save_progress()
{
	[ -n "${FOLLOW_PROGRESS_FILE}" ] || return 0
	if mkdir -p "$(dirname "${FOLLOW_PROGRESS_FILE}")" 2>/dev/null \
		&& jq -c --arg schema "${FOLLOW_PROGRESS_SCHEMA}" --arg tag "${TAG_OBJECT_SHA}" --arg cand "$2" --arg since "$3" \
			--argjson tracking "$1" '{schema_version: $schema, tag_object: $tag, candidate: $cand, since: $since,
				tracking_issue: $tracking} + .progress' "${FOLLOW_TMP}/ledger.json" > "${FOLLOW_PROGRESS_FILE}.tmp" 2>/dev/null \
		&& mv -f "${FOLLOW_PROGRESS_FILE}.tmp" "${FOLLOW_PROGRESS_FILE}"; then
		if [ -n "${GITHUB_OUTPUT:-}" ]; then
			echo "crash_progress=saved" >> "${GITHUB_OUTPUT}" 2>/dev/null || true
		fi
	else
		rm -f "${FOLLOW_PROGRESS_FILE}.tmp" 2>/dev/null || true
		echo "::warning::promote_candidate_follow: the crash-scan progress could not be written; the next run starts from the previous one."
	fi
	return 0
}

# follow_find_cycle <candidate> (issues #10753, #11242): the token's login,
# then the open ai:comprehensive-test-pending issue whose trusted, pinned
# apply-analysis marker names the candidate (comprehensive_cycle_metadata_json's
# rule). Makes its reads at most once per run and candidate; prints nothing.
# Sets FOLLOW_CYCLE_RESULT=found|identity_unavailable|issues_unavailable|
# comments_unavailable|issues_truncated|cycle_not_found|cycle_ambiguous, and
# FOLLOW_CYCLE_LOGIN, FOLLOW_CYCLE_TRACKING, FOLLOW_CYCLE_COMMENTS (normalised
# comments file), FOLLOW_CYCLE_FAIL_ISSUE, FOLLOW_CYCLE_ISSUE_TOTAL, and
# FOLLOW_CYCLE_MATCHED_ISSUES (issue #12787: the comma-separated numbers of the
# matching tracking issues, in loop order, at most 5; set on every read).
FOLLOW_CYCLE_CANDIDATE=""
FOLLOW_CYCLE_RESULT=""
FOLLOW_CYCLE_LOGIN=""
FOLLOW_CYCLE_TRACKING=""
FOLLOW_CYCLE_COMMENTS=""
FOLLOW_CYCLE_FAIL_ISSUE=""
FOLLOW_CYCLE_ISSUE_TOTAL=0
FOLLOW_CYCLE_MATCHED_ISSUES=""
follow_find_cycle()
{
	local candidate="$1"
	if [ -n "${FOLLOW_CYCLE_RESULT}" ] && [ "${FOLLOW_CYCLE_CANDIDATE}" = "${candidate}" ]; then
		return 0
	fi
	FOLLOW_CYCLE_CANDIDATE="${candidate}"
	FOLLOW_CYCLE_LOGIN=""
	FOLLOW_CYCLE_TRACKING=""
	FOLLOW_CYCLE_COMMENTS=""
	FOLLOW_CYCLE_FAIL_ISSUE=""
	FOLLOW_CYCLE_ISSUE_TOTAL=0
	FOLLOW_CYCLE_MATCHED_ISSUES=""

	# Identity: state comments count only from the token's own login.
	local login
	follow_api "${FOLLOW_TMP}/user.json" user
	if [ "${FOLLOW_RC}" -ne 0 ]; then
		FOLLOW_CYCLE_RESULT=identity_unavailable
		return 0
	fi
	login="$(follow_json_get "${FOLLOW_TMP}/user.json" login)"
	if ! [[ "${login}" =~ ^[A-Za-z0-9][A-Za-z0-9-]*(\[bot\])?$ ]]; then
		FOLLOW_CYCLE_RESULT=identity_unavailable
		return 0
	fi
	FOLLOW_CYCLE_LOGIN="${login}"

	# The cycle: an open labelled issue whose trusted, pinned apply-analysis
	# marker names the candidate.
	follow_api "${FOLLOW_TMP}/issues.json" "repos/${REPO}/issues?labels=${FOLLOW_CRASH_LABEL}&state=open&per_page=20"
	if [ "${FOLLOW_RC}" -ne 0 ]; then
		FOLLOW_CYCLE_RESULT=issues_unavailable
		return 0
	fi
	local issue_list issue matches=0 tracking="" issue_total=0
	if ! issue_list="$(jq -r '[.[]? | select(type == "object" and .pull_request == null) | .number | select(type == "number" and . > 0) | floor] | .[:5] | .[] | tostring' "${FOLLOW_TMP}/issues.json" 2>/dev/null)"; then
		FOLLOW_CYCLE_RESULT=issues_unavailable
		return 0
	fi
	issue_total="$(jq -r '[.[]? | select(type == "object" and .pull_request == null) | .number | select(type == "number" and . > 0)] | length' "${FOLLOW_TMP}/issues.json" 2>/dev/null || echo 0)"
	[[ "${issue_total}" =~ ^[0-9]+$ ]] || issue_total=0
	FOLLOW_CYCLE_ISSUE_TOTAL="${issue_total}"
	for issue in ${issue_list}; do
		[[ "${issue}" =~ ^[1-9][0-9]{0,9}$ ]] || continue
		follow_api "${FOLLOW_TMP}/comments_raw_${issue}.json" --paginate "repos/${REPO}/issues/${issue}/comments?per_page=100"
		if [ "${FOLLOW_RC}" -ne 0 ] \
			|| ! jq -s -c '[.[] | if type == "array" then .[] else empty end]' "${FOLLOW_TMP}/comments_raw_${issue}.json" > "${FOLLOW_TMP}/comments_${issue}.json" 2>/dev/null; then
			FOLLOW_CYCLE_RESULT=comments_unavailable
			FOLLOW_CYCLE_FAIL_ISSUE="${issue}"
			return 0
		fi
		if jq -e --arg trusted "${FOLLOW_CRASH_TRUSTED_ASSOCIATIONS}" --arg cand "${candidate}" '
			def line($body; $key): (($body | capture("(?m)^" + $key + ": (?<v>[^\r\n]+)")? // {v: ""}) | .v | gsub("^\\s+|\\s+$"; ""));
			def is_marker: ((.body // "") | test("(?m)^apply-analysis-source-doc: "));
			def trusted: (((.author_association // "") as $a | ($trusted | split(",") | map(gsub("^\\s+|\\s+$"; "")) | index($a)) != null)
			              or ((.user.login // "") == "github-actions[bot]"));
			([ .[] | select(is_marker and trusted) | .body ] | last // "") as $body
			| ([ .[] | select(is_marker and (trusted | not)) ] | length > 0) as $untrusted
			| (line($body; "apply-analysis-pinned") == "true") and ($untrusted | not)
			  and ($cand == line($body; "apply-analysis-smoke-sha") or $cand == line($body; "apply-analysis-promote-sha"))' \
			"${FOLLOW_TMP}/comments_${issue}.json" >/dev/null 2>&1; then
			matches=$((matches + 1))
			tracking="${issue}"
			FOLLOW_CYCLE_MATCHED_ISSUES="${FOLLOW_CYCLE_MATCHED_ISSUES:+${FOLLOW_CYCLE_MATCHED_ISSUES},}${issue}"
		fi
	done
	if [ "${matches}" -eq 0 ]; then
		if [ "${issue_total}" -gt 5 ]; then
			FOLLOW_CYCLE_RESULT=issues_truncated
		else
			FOLLOW_CYCLE_RESULT=cycle_not_found
		fi
		return 0
	fi
	if [ "${matches}" -gt 1 ]; then
		FOLLOW_CYCLE_RESULT=cycle_ambiguous
		return 0
	fi
	FOLLOW_CYCLE_TRACKING="${tracking}"
	FOLLOW_CYCLE_COMMENTS="${FOLLOW_TMP}/comments_${tracking}.json"
	FOLLOW_CYCLE_RESULT=found
	return 0
}

# follow_freeze_liveness (issue #11242): is the cycle owning a freeze older than
# FREEZE_MAX_SECS still progressing? Sets FOLLOW_LIVENESS=alive|idle|not_found|
# unknown, FOLLOW_LIVENESS_REASON (token, empty for alive) and
# FOLLOW_LAST_PROGRESS_AGE (seconds or `unknown`). Progress is the newest
# updated_at/created_at of a comment by the token's own login on the matched
# tracking issue, or, since the poller posts a state chain only when the state
# changes, the newest update of a same-repository PR into or from the cycle's
# integration branch (one pulls listing, only when the comments look idle).
# An outside comment never counts. A read failure is `unknown` (the
# freeze is kept; the hard ceiling bounds it). Needs NOW.
FOLLOW_LIVENESS=""
FOLLOW_LIVENESS_REASON=""
FOLLOW_LAST_PROGRESS_AGE=unknown
follow_freeze_liveness()
{
	FOLLOW_LIVENESS=unknown
	FOLLOW_LIVENESS_REASON=""
	FOLLOW_LAST_PROGRESS_AGE=unknown
	local candidate="" newest="" newest_rc=0
	if [ "${TAG_TYPE}" = "tag" ] && [ -s "${FOLLOW_TMP}/tag_object.json" ]; then
		candidate="$(follow_json_get "${FOLLOW_TMP}/tag_object.json" object sha)"
	fi
	if ! follow_valid_sha "${candidate}"; then
		FOLLOW_LIVENESS_REASON=tag_unavailable
		return 0
	fi
	follow_find_cycle "${candidate}"
	case "${FOLLOW_CYCLE_RESULT}" in
		found) ;;
		cycle_not_found)
			FOLLOW_LIVENESS=not_found
			FOLLOW_LIVENESS_REASON=cycle_not_found
			return 0
			;;
		identity_unavailable|issues_unavailable|comments_unavailable|issues_truncated|cycle_ambiguous)
			FOLLOW_LIVENESS_REASON="${FOLLOW_CYCLE_RESULT}"
			return 0
			;;
		*)
			FOLLOW_LIVENESS_REASON=cycle_unknown
			return 0
			;;
	esac
	# A trusted crash-escape marker: the pin was already released for this cycle.
	if jq -e --arg trusted "${FOLLOW_CRASH_TRUSTED_ASSOCIATIONS}" --arg marker "${FOLLOW_CRASH_MARKER}" '
		def trusted: (((.author_association // "") as $a | ($trusted | split(",") | map(gsub("^\\s+|\\s+$"; "")) | index($a)) != null)
		              or ((.user.login // "") == "github-actions[bot]"));
		any(.[]?; type == "object" and ((.body // "") | type == "string" and contains($marker)) and trusted)' "${FOLLOW_CYCLE_COMMENTS}" >/dev/null 2>&1; then
		FOLLOW_LIVENESS=not_found
		FOLLOW_LIVENESS_REASON=already_released
		return 0
	fi
	# A comment the poller posted signed through the job token (repository
	# secret AI_COMMENT_SIGNING_SECRET, scripts/gh_helpers.sh) reads here as
	# github-actions[bot] with an `ai-comment-sig:v1 ... as=<login>` line: the
	# follower holds no secret, so it is counted unverified. That can only
	# keep a freeze longer, and FREEZE_HARD_MAX_SECS still bounds it. Like the
	# signer (scripts/comment_signature.py SIG_LINE_RE), the line must be the
	# body's last one and name this repo (lower case), this issue and the login.
	newest="$(jq -r --arg login "${FOLLOW_CYCLE_LOGIN}" --arg sigpfx "<!-- ai-comment-sig:v1 repo=$(printf '%s' "${REPO}" | tr '[:upper:]' '[:lower:]') issue=${FOLLOW_CYCLE_TRACKING} as=${FOLLOW_CYCLE_LOGIN} " '
		[.[]? | select(type == "object" and (((.user.login // "") == $login)
			or ((.user.login // "") == "github-actions[bot]" and ((.body // "") | type == "string" and contains("\n")
				and (split("\n") | last | startswith($sigpfx) and endswith(" -->"))))))
		 | (.updated_at // .created_at // "") | select(type == "string")
		 | (try (sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601) catch empty) | select(type == "number") | floor]
		| max // empty' "${FOLLOW_CYCLE_COMMENTS}" 2>/dev/null)" || newest_rc=$?
	# A comments file jq cannot read is a read failure (fail closed), not idle.
	if [ "${newest_rc}" -ne 0 ]; then
		FOLLOW_LIVENESS_REASON=comments_unavailable
		return 0
	fi
	if [[ "${newest}" =~ ^[0-9]{1,12}$ ]]; then
		# A comment dated in the future counts as now.
		[ "${newest}" -le "${NOW}" ] || newest="${NOW}"
		FOLLOW_LAST_PROGRESS_AGE=$(( NOW - newest ))
		if [ "${FOLLOW_LAST_PROGRESS_AGE}" -le "${FREEZE_IDLE_SECS}" ]; then
			FOLLOW_LIVENESS=alive
			return 0
		fi
	fi
	# Second signal: the poller writes no state comment while its state is
	# unchanged (post_state_comment, ORCH_STATE_SKIP_UNCHANGED), so a cycle in
	# one long phase (review-fix rounds, CI) can be quiet on its tracking issue
	# for hours. One bounded pulls listing, made only when the comments look
	# idle: a same-repository PR into the cycle's integration branch (a wave PR)
	# or from it (the final PR) updated within the idle window (a push, review,
	# comment or merge) is progress. An unreadable state, a failed listing or
	# a listing whose 100 newest entries are all inside the window keeps the
	# freeze. So does a state with no usable integration branch (missing,
	# empty, invalid or unreadable, or `main`, which every PR into main would
	# match): its PRs cannot be checked, so the cycle is not known to be idle
	# (reason=integration_branch_unavailable; the hard ceiling bounds it).
	local int_branch="" pr_newest="" pr_oldest="" pr_count="" pr_rc=0
	if ! follow_crash_cycle_state "${FOLLOW_CYCLE_COMMENTS}" "${FOLLOW_CYCLE_LOGIN}" "${FOLLOW_TMP}/liveness_state.json"; then
		FOLLOW_LIVENESS_REASON=state_unavailable
		return 0
	fi
	# Only a JSON string counts: a number or boolean must not become a
	# branch-shaped name (e.g. 123 -> "123") and turn "unusable" into "idle".
	int_branch="$(jq -r 'if (.integration_branch | type) == "string" then .integration_branch else "" end' "${FOLLOW_TMP}/liveness_state.json" 2>/dev/null)" || int_branch=""
	if ! [[ "${int_branch}" =~ ^[A-Za-z0-9._/-]{1,200}$ ]] || [ "${int_branch}" = "main" ]; then
		FOLLOW_LIVENESS_REASON=integration_branch_unavailable
		return 0
	fi
	if [[ "${int_branch}" =~ ^[A-Za-z0-9._/-]{1,200}$ ]]; then
		follow_api "${FOLLOW_TMP}/liveness_pulls.json" "repos/${REPO}/pulls?state=all&sort=updated&direction=desc&per_page=100"
		if [ "${FOLLOW_RC}" -ne 0 ]; then
			FOLLOW_LIVENESS_REASON=pulls_unavailable
			return 0
		fi
		pr_newest="$(jq -r --arg branch "${int_branch}" --arg repo "$(printf '%s' "${REPO}" | tr '[:upper:]' '[:lower:]')" '
			def epoch: (.updated_at // "") | select(type == "string")
				| (try (sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601) catch empty) | select(type == "number") | floor;
			if type != "array" then error("not a list") else . end
			| [.[] | select(type == "object"
				and ((.head.repo.full_name // "") | type == "string" and ascii_downcase == $repo)
				and ((.base.ref // "") == $branch or (.head.ref // "") == $branch)) | epoch]
			| max // empty' "${FOLLOW_TMP}/liveness_pulls.json" 2>/dev/null)" || pr_rc=$?
		[ "${pr_rc}" -ne 0 ] || pr_count="$(jq -r 'length' "${FOLLOW_TMP}/liveness_pulls.json" 2>/dev/null)" || pr_rc=$?
		[ "${pr_rc}" -ne 0 ] || pr_oldest="$(jq -r '[.[] | select(type == "object") | (.updated_at // "") | select(type == "string")
			| (try (sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601) catch empty) | select(type == "number") | floor] | min // empty' \
			"${FOLLOW_TMP}/liveness_pulls.json" 2>/dev/null)" || pr_rc=$?
		if [ "${pr_rc}" -ne 0 ]; then
			FOLLOW_LIVENESS_REASON=pulls_unavailable
			return 0
		fi
		if [[ "${pr_newest}" =~ ^[0-9]{1,12}$ ]]; then
			[ "${pr_newest}" -le "${NOW}" ] || pr_newest="${NOW}"
			if [ "${FOLLOW_LAST_PROGRESS_AGE}" = "unknown" ] || [ $(( NOW - pr_newest )) -lt "${FOLLOW_LAST_PROGRESS_AGE}" ]; then
				FOLLOW_LAST_PROGRESS_AGE=$(( NOW - pr_newest ))
			fi
			if [ $(( NOW - pr_newest )) -le "${FREEZE_IDLE_SECS}" ]; then
				FOLLOW_LIVENESS=alive
				return 0
			fi
		fi
		# Sorted newest first: a full page whose oldest entry is still inside the
		# window may hide a cycle PR on the next page.
		if [[ "${pr_count}" =~ ^[0-9]+$ ]] && [ "${pr_count}" -ge 100 ] \
			&& { ! [[ "${pr_oldest}" =~ ^[0-9]{1,12}$ ]] || [ $(( NOW - pr_oldest )) -le "${FREEZE_IDLE_SECS}" ]; }; then
			FOLLOW_LIVENESS_REASON=pulls_truncated
			return 0
		fi
	fi
	FOLLOW_LIVENESS=idle
	FOLLOW_LIVENESS_REASON=cycle_idle
	return 0
}

# follow_freeze_alert_once <kind> <threshold-secs> <message> <level> (issue
# #11242): sends each kind (extended|ceiling) at most once per tag object.
# The sent kinds live in PROMOTE_FOLLOW_FREEZE_ALERT_FILE (4 KiB cap, schema
# promote_follow_freeze_alerts.v1, an entry for another tag object counts as
# empty), in the Actions cache directory the crash-scan progress uses; a
# write sets crash_progress=saved so the existing save step keeps it. Without
# a usable file (unset, oversized or unparsable, or its cache directory was
# not restored) the alert goes out only while the freeze is at most one hour
# past <threshold-secs>, so the hourly runs send it about once.
# Needs FREEZE_AGE and TAG_OBJECT_SHA.
follow_freeze_alert_once()
{
	local kind="$1" threshold="$2" message="$3" level="$4"
	local file="${FOLLOW_FREEZE_ALERT_FILE}" known=false state='{"extended":false,"ceiling":false}' bytes parsed=""
	if [ -n "${file}" ]; then
		if [ -f "${file}" ]; then
			bytes="$(wc -c < "${file}" 2>/dev/null | tr -d ' \n' || true)"
			if [[ "${bytes}" =~ ^[0-9]+$ ]] && [ "${bytes}" -le 4096 ] \
				&& parsed="$(jq -c --arg schema "${FOLLOW_FREEZE_ALERT_SCHEMA}" --arg tag "${TAG_OBJECT_SHA}" '
					if type == "object" and .schema_version == $schema and .tag_object == $tag
					then {extended: (.extended == true), ceiling: (.ceiling == true)}
					else {extended: false, ceiling: false} end' "${file}" 2>/dev/null)" && [ -n "${parsed}" ]; then
				known=true
				state="${parsed}"
			fi
		elif [ -d "$(dirname "${file}")" ]; then
			# The cache directory was restored but holds no alert record yet.
			known=true
		fi
	fi
	if [ "${known}" = "true" ]; then
		if [ "$(printf '%s' "${state}" | jq -r --arg kind "${kind}" '.[$kind] == true' 2>/dev/null || echo false)" = "true" ]; then
			return 0
		fi
	elif [ $(( FREEZE_AGE - threshold )) -gt 3600 ]; then
		return 0
	fi
	follow_alert "${message}" "${level}"
	[ -n "${file}" ] || return 0
	if mkdir -p "$(dirname "${file}")" 2>/dev/null \
		&& printf '%s' "${state}" | jq -c --arg schema "${FOLLOW_FREEZE_ALERT_SCHEMA}" --arg tag "${TAG_OBJECT_SHA}" --arg kind "${kind}" \
			'{schema_version: $schema, tag_object: $tag, extended: .extended, ceiling: .ceiling} | .[$kind] = true' > "${file}.tmp" 2>/dev/null \
		&& mv -f "${file}.tmp" "${file}"; then
		if [ -n "${GITHUB_OUTPUT:-}" ]; then
			echo "crash_progress=saved" >> "${GITHUB_OUTPUT}" 2>/dev/null || true
		fi
	else
		rm -f "${file}.tmp" 2>/dev/null || true
		echo "::warning::promote_candidate_follow: the freeze alert state could not be written; the ${kind} alert may repeat within its first hour."
	fi
	return 0
}

# follow_infra_crash_check (issue #10753): the poller's crash-count escape
# (scripts/orchestrate_poll_process.sh promote_cycle_infra_crash_escape), run
# from main during a freeze. Called only while a fresh freeze tag exists and the
# pin is on. Sets ACTION=crash_limit_released (and FOLLOW_CRASHES) after it
# deleted the tag, ACTION="" when the tag was already gone, and leaves
# ACTION=frozen otherwise. Every read failure or ambiguity keeps the freeze.
# Count and limit follow the poller: the same limit parsing, the same ledger
# plus scan merge, the same `created_at >= frozen_at` count.
follow_infra_crash_check()
{
	local limit="${PROMOTE_CYCLE_INFRA_CRASH_LIMIT:-${FOLLOW_DEFAULT_INFRA_CRASH_LIMIT}}"
	if ! [[ "${limit}" =~ ^[0-9]{1,4}$ ]]; then
		echo "::warning::PROMOTE_CYCLE_INFRA_CRASH_LIMIT is not a whole number; the crash-count escape uses ${FOLLOW_DEFAULT_INFRA_CRASH_LIMIT}."
		limit="${FOLLOW_DEFAULT_INFRA_CRASH_LIMIT}"
	fi
	limit=$((10#${limit}))
	# The poller's crash ledger keeps at most 200 runs.
	if [ "${limit}" -gt 200 ]; then
		echo "::warning::PROMOTE_CYCLE_INFRA_CRASH_LIMIT is above 200 (the crash ledger size); the crash-count escape uses ${FOLLOW_DEFAULT_INFRA_CRASH_LIMIT}."
		limit="${FOLLOW_DEFAULT_INFRA_CRASH_LIMIT}"
	fi
	if [ "${limit}" -eq 0 ]; then
		follow_crash_skip disabled
		return 0
	fi

	# The candidate is the commit the annotated tag points at.
	local candidate="" since=""
	if [ "${TAG_TYPE}" = "tag" ] && [ -s "${FOLLOW_TMP}/tag_object.json" ]; then
		candidate="$(follow_json_get "${FOLLOW_TMP}/tag_object.json" object sha)"
	fi
	if ! follow_valid_sha "${candidate}"; then
		if [ "${TAG_TYPE}" = "tag" ]; then
			follow_crash_skip tag_unavailable
		else
			follow_crash_skip frozen_at_unknown
		fi
		return 0
	fi
	if [[ "${FROZEN_AT:-}" =~ ^[0-9]{1,12}$ ]]; then
		since="$(date -u -d "@${FROZEN_AT}" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -r "${FROZEN_AT}" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || true)"
	fi
	if ! [[ "${since}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]; then
		follow_crash_skip frozen_at_unknown "candidate=${candidate}"
		return 0
	fi

	# Identity, the labelled-issue listing and the marker match: shared with
	# the freeze liveness check (follow_find_cycle runs at most once per run).
	follow_find_cycle "${candidate}"
	case "${FOLLOW_CYCLE_RESULT}" in
		found) ;;
		comments_unavailable)
			follow_crash_skip comments_unavailable "tracking_issue=${FOLLOW_CYCLE_FAIL_ISSUE}" "candidate=${candidate}"
			return 0
			;;
		issues_truncated)
			# Only the first 5 labelled issues are read: say so instead of cycle_not_found.
			follow_crash_skip issues_truncated "candidate=${candidate}" "labelled_issues=${FOLLOW_CYCLE_ISSUE_TOTAL}"
			return 0
			;;
		identity_unavailable|issues_unavailable|cycle_not_found)
			follow_crash_skip "${FOLLOW_CYCLE_RESULT}" "candidate=${candidate}"
			return 0
			;;
		cycle_ambiguous)
			# Issue #12787: name the competing tracking issues (log only).
			follow_crash_skip cycle_ambiguous "candidate=${candidate}" "tracking_issues=${FOLLOW_CYCLE_MATCHED_ISSUES}"
			return 0
			;;
		*)
			follow_crash_skip cycle_not_found "candidate=${candidate}"
			return 0
			;;
	esac
	local login="${FOLLOW_CYCLE_LOGIN}" tracking="${FOLLOW_CYCLE_TRACKING}"
	local comments="${FOLLOW_CYCLE_COMMENTS}"

	# The cycle's state: the V2 chain from the token's own comments (8 MiB cap).
	local state="${FOLLOW_TMP}/state.json"
	if ! follow_crash_cycle_state "${comments}" "${login}" "${state}"; then
		follow_crash_skip state_unavailable "tracking_issue=${tracking}" "candidate=${candidate}" "detail=${FOLLOW_STATE_DETAIL:-unknown}" "state_bytes=${FOLLOW_STATE_BYTES:-0}" "stage=initial"
		return 0
	fi

	# Gates against a second trip and a promotion already under way.
	follow_crash_cycle_gates "${comments}" "${state}" "${tracking}" || return 0

	# The follower's own progress from earlier runs of this freeze (see the
	# header): only an entry for the same tag object, candidate, frozen_at and
	# tracking issue counts; its fields are filtered like the poller's ledger.
	local progress="${FOLLOW_TMP}/progress.json" progress_bytes
	printf '{"runs":[],"checked":[],"pr_issue":{}}' > "${progress}"
	if [ -n "${FOLLOW_PROGRESS_FILE}" ] && [ -s "${FOLLOW_PROGRESS_FILE}" ]; then
		progress_bytes="$(wc -c < "${FOLLOW_PROGRESS_FILE}" 2>/dev/null | tr -d ' \n' || true)"
		if [[ "${progress_bytes}" =~ ^[0-9]+$ ]] && [ "${progress_bytes}" -le $((1024 * 1024)) ] \
			&& jq -c --arg schema "${FOLLOW_PROGRESS_SCHEMA}" --arg tag "${TAG_OBJECT_SHA}" --arg cand "${candidate}" \
				--arg since "${since}" --argjson tracking "${tracking}" '
				if type == "object" and .schema_version == $schema and .tag_object == $tag and .candidate == $cand
					and .since == $since and .tracking_issue == $tracking then
					{runs: ([(.runs // [])[]? | select(type == "object" and (.run_id | type) == "number" and (.attempt | type) == "number"
							and (.kind == "runner_lost" or .kind == "memory_limit")
							and ((.created_at // "") | type == "string" and test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")))
							| {run_id, attempt, kind, created_at,
							   pr: (if (.pr | type) == "number" then .pr else null end),
							   issue: (if (.issue | type) == "number" then .issue else null end),
							   wrapper: (if (.wrapper == "ai-review.yml" or .wrapper == "internal-review.yml" or .wrapper == "ci.yml") then .wrapper else "" end)}]
							| .[-200:]),
					 checked: ([(.checked // [])[]? | select(type == "string" and test("^[0-9]{1,20}:[0-9]{1,4}$"))] | .[-200:]),
					 pr_issue: ((.pr_issue // {}) | if type == "object" then with_entries(select((.key | test("^[0-9]{1,10}$")) and (.value | type) == "number")) else {} end
							| to_entries | .[-500:] | from_entries)}
				else empty end' "${FOLLOW_PROGRESS_FILE}" > "${progress}.tmp" 2>/dev/null \
			&& [ -s "${progress}.tmp" ]; then
			mv -f "${progress}.tmp" "${progress}"
		else
			rm -f "${progress}.tmp"
		fi
	fi

	# Scan (the poller's inputs and known-file).
	local issues final_pr final_branch scan="" scan_rc=0 outcome truncated=false new_crashes=0 checked=0
	issues="$(jq -r '[.waves[]?.issues[]?.github_issue | tonumber? | select(. > 0) | floor | tostring] | unique | join(",")' "${state}" 2>/dev/null || true)"
	[[ "${issues}" =~ ^([1-9][0-9]{0,9}(,[1-9][0-9]{0,9})*)?$ ]] || issues=""
	final_pr="$(jq -r '.final_merge_pr // 0 | tostring' "${state}" 2>/dev/null || echo 0)"
	[[ "${final_pr}" =~ ^[1-9][0-9]{0,9}$ ]] || final_pr=0
	final_branch="$(jq -r '.integration_branch // "" | tostring' "${state}" 2>/dev/null || true)"
	[[ "${final_branch}" =~ ^[A-Za-z0-9._/-]{1,200}$ ]] || final_branch=""
	jq -c --slurpfile progress "${progress}" '(.promote_cycle_infra_crash // {}) as $l | $progress[0] as $p
		| {keys: (([($l.runs // [])[]? | select(type == "object") | "\(.run_id):\(.attempt)"] + [($l.checked // [])[]? | select(type == "string")]
		     + [$p.runs[] | "\(.run_id):\(.attempt)"] + $p.checked) | unique),
		   pr_issue: ((($l.pr_issue // {}) | if type == "object" then . else {} end) + $p.pr_issue)}' "${state}" > "${FOLLOW_TMP}/known.json" 2>/dev/null \
		|| printf '{}' > "${FOLLOW_TMP}/known.json"
	if [ -f "${FOLLOW_SCRIPT_DIR}/ci_cancelled_rerun.py" ]; then
		scan="$(PYTHONDONTWRITEBYTECODE=1 timeout 240 python3 "${FOLLOW_SCRIPT_DIR}/ci_cancelled_rerun.py" infra-crash-scan \
			--repo "${REPO}" --since "${since}" --issues "${issues}" --final-pr "${final_pr}" --final-branch "${final_branch}" \
			--known-file "${FOLLOW_TMP}/known.json" --max-reads "${FOLLOW_CRASH_SCAN_MAX_READS}" \
			2>/dev/null | tail -n 1)" || scan_rc=$?
		outcome="$(printf '%s' "${scan}" | jq -r 'if type == "object" and (.outcome | type) == "string" then .outcome else "error" end' 2>/dev/null || echo error)"
		case "${outcome}" in ok|listing_unavailable|invalid_args|error) ;; *) outcome="error" ;; esac
		[ "${scan_rc}" -eq 0 ] || outcome="error"
	else
		outcome="helper_missing"
	fi
	if [ "${outcome}" = "ok" ] \
		&& [ "$(printf '%s' "${scan}" | jq -r 'if .truncated == true then "true" else "false" end' 2>/dev/null || echo false)" = "true" ]; then
		truncated=true
		echo "::warning::PROMOTE_CYCLE_INFRA_CRASH_SCAN source=follower tracking_issue=${tracking}: a run listing since the freeze was truncated or unavailable; crashes may be missed."
	fi
	# The poller's ledger merge (orchestrate_poll_process.sh) over the state's
	# runs plus the follower's carried-over runs; `progress` is what the next
	# run of this freeze starts from (the follower's own runs, checked keys and
	# PR -> issue map, capped like the poller's ledger).
	if [ "${outcome}" = "ok" ] && ! jq -c --argjson scan "${scan}" --slurpfile progress "${progress}" '
		def dedupe: . as $a | [range(0; length) as $i | select(($a[:$i] | index([$a[$i]])) == null) | $a[$i]];
		(.promote_cycle_infra_crash // {} | if type == "object" then . else {} end) as $l
		| $progress[0] as $p
		| ([($l.runs // [])[]? | select(type == "object")]) as $state_runs
		| ([$state_runs[] | "\(.run_id):\(.attempt)"]) as $state_keys
		| ($p.runs | map(select(("\(.run_id):\(.attempt)") as $k | ($state_keys | index([$k])) == null))) as $carried
		| ($state_runs + $carried) as $old
		| ([$old[] | "\(.run_id):\(.attempt)"]) as $oldkeys
		| ([($scan.crashes // [])[]?
		    | select(type == "object" and (.run_id | type) == "number" and (.attempt | type) == "number"
		        and (.kind == "runner_lost" or .kind == "memory_limit")
		        and ((.created_at // "") | type == "string" and test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")))
		    | select(("\(.run_id):\(.attempt)") as $k | ($oldkeys | index([$k])) == null)
		    | {run_id, attempt, kind, created_at,
		       pr: (if (.pr | type) == "number" then .pr else null end),
		       issue: (if (.issue | type) == "number" then .issue else null end),
		       wrapper: (if (.wrapper == "ai-review.yml" or .wrapper == "internal-review.yml" or .wrapper == "ci.yml") then .wrapper else "" end)}]
		    | unique_by("\(.run_id):\(.attempt)")) as $new
		| {runs: (($old + $new) | .[-200:]), new: ($new | length),
		   progress: {runs: (($carried + $new) | .[-200:]),
		     checked: (($p.checked + [($scan.checked // [])[]? | select(type == "string" and test("^[0-9]{1,20}:[0-9]{1,4}$"))]) | dedupe | .[-200:]),
		     pr_issue: ($p.pr_issue
		       + (($scan.pr_issue // {}) | if type == "object" then with_entries(select((.key | test("^[0-9]{1,10}$")) and (.value | type) == "number")) else {} end)
		       | to_entries | .[-500:] | from_entries)}}' "${state}" > "${FOLLOW_TMP}/ledger.json" 2>/dev/null; then
		outcome="error"
	fi
	local scan_crashes=0
	if [ "${outcome}" = "ok" ]; then
		new_crashes="$(jq -r '.new' "${FOLLOW_TMP}/ledger.json" 2>/dev/null || echo 0)"
		checked="$(printf '%s' "${scan}" | jq -r '(.checked // []) | length' 2>/dev/null || echo 0)"
		scan_crashes="$(printf '%s' "${scan}" | jq -r '(.crashes // []) | length' 2>/dev/null || echo 0)"
		[[ "${new_crashes}" =~ ^[0-9]+$ ]] || new_crashes=0
		[[ "${checked}" =~ ^[0-9]+$ ]] || checked=0
		[[ "${scan_crashes}" =~ ^[0-9]+$ ]] || scan_crashes=0
		follow_crash_save_progress "${tracking}" "${candidate}" "${since}"
	fi
	echo "PROMOTE_CYCLE_INFRA_CRASH_SCAN source=follower tracking_issue=${tracking} outcome=${outcome} new_crashes=${new_crashes} checked=${checked} truncated=${truncated}"
	if [ "${outcome}" != "ok" ]; then
		follow_crash_skip "scan_${outcome}" "tracking_issue=${tracking}" "candidate=${candidate}"
		return 0
	fi
	if [ $((checked + scan_crashes)) -ge "${FOLLOW_CRASH_SCAN_MAX_READS}" ]; then
		echo "::warning::PROMOTE_CYCLE_INFRA_CRASH_SCAN source=follower tracking_issue=${tracking}: the scan reached its read cap (${FOLLOW_CRASH_SCAN_MAX_READS}); older attempts wait for the next run."
	fi

	local count
	count="$(jq -r --arg since "${since}" '[.runs[]? | select(type == "object" and ((.created_at // "") | type == "string") and (.created_at // "") >= $since)] | length' "${FOLLOW_TMP}/ledger.json" 2>/dev/null || echo 0)"
	[[ "${count}" =~ ^[0-9]+$ ]] || count=0
	echo "PROMOTE_CYCLE_INFRA_CRASH_COUNT source=follower tracking_issue=${tracking} crashes=${count} limit=${limit}"
	[ "${count}" -ge "${limit}" ] || return 0

	# main must be ahead of the candidate (the poller's rule).
	local compare_status=""
	if [ "${MAIN_SHA}" = "${candidate}" ]; then
		follow_crash_skip no_newer_main "tracking_issue=${tracking}" "crashes=${count}" "candidate=${candidate}" "main=${MAIN_SHA}"
		return 0
	fi
	follow_api "${FOLLOW_TMP}/compare.json" "repos/${REPO}/compare/${candidate}...${MAIN_SHA}"
	[ "${FOLLOW_RC}" -ne 0 ] || compare_status="$(follow_json_get "${FOLLOW_TMP}/compare.json" status)"
	case "${compare_status}" in
		ahead) ;;
		identical)
			follow_crash_skip no_newer_main "tracking_issue=${tracking}" "crashes=${count}" "candidate=${candidate}" "main=${MAIN_SHA}"
			return 0
			;;
		behind|diverged)
			follow_crash_skip main_not_ahead "tracking_issue=${tracking}" "crashes=${count}" "candidate=${candidate}" "main=${MAIN_SHA}" "status=${compare_status}"
			return 0
			;;
		*)
			follow_crash_skip compare_unavailable "tracking_issue=${tracking}" "crashes=${count}" "candidate=${candidate}" "main=${MAIN_SHA}"
			return 0
			;;
	esac

	# Re-check right before the release: the scan and compare can take minutes,
	# and the frozen poller may have started the promotion, tripped, or posted
	# the marker meanwhile. Any read failure keeps the freeze.
	local recheck="${FOLLOW_TMP}/recheck_comments.json" recheck_state="${FOLLOW_TMP}/recheck_state.json" tag_now=""
	follow_api "${FOLLOW_TMP}/recheck_raw.json" --paginate "repos/${REPO}/issues/${tracking}/comments?per_page=100"
	if [ "${FOLLOW_RC}" -ne 0 ] \
		|| ! jq -s -c '[.[] | if type == "array" then .[] else empty end]' "${FOLLOW_TMP}/recheck_raw.json" > "${recheck}" 2>/dev/null; then
		follow_crash_skip comments_unavailable "tracking_issue=${tracking}" "candidate=${candidate}"
		return 0
	fi
	if ! follow_crash_cycle_state "${recheck}" "${login}" "${recheck_state}"; then
		follow_crash_skip state_unavailable "tracking_issue=${tracking}" "candidate=${candidate}" "detail=${FOLLOW_STATE_DETAIL:-unknown}" "state_bytes=${FOLLOW_STATE_BYTES:-0}" "stage=recheck"
		return 0
	fi
	follow_crash_cycle_gates "${recheck}" "${recheck_state}" "${tracking}" || return 0
	# The tag must still be the one this run read: never delete another freeze.
	follow_api "${FOLLOW_TMP}/tag_recheck.json" "repos/${REPO}/git/ref/tags/${FOLLOW_TAG}"
	if follow_is_not_found; then
		follow_crash_skip already_released "tracking_issue=${tracking}" "crashes=${count}"
		ACTION=""
		return 0
	fi
	[ "${FOLLOW_RC}" -ne 0 ] || tag_now="$(follow_json_get "${FOLLOW_TMP}/tag_recheck.json" object sha)"
	if [ "${FOLLOW_RC}" -ne 0 ] || [ -z "${tag_now}" ]; then
		follow_crash_skip tag_unavailable "tracking_issue=${tracking}" "crashes=${count}" "candidate=${candidate}"
		return 0
	fi
	if [ "${tag_now}" != "${TAG_OBJECT_SHA}" ]; then
		follow_crash_skip tag_changed "tracking_issue=${tracking}" "crashes=${count}" "candidate=${candidate}"
		# Issue #11934: a changed tag is another freeze whose age this run never
		# read, so the final frozen line omits age_secs (as on the stale-age path).
		FREEZE_AGE=""
		return 0
	fi

	# Release: the age limit's DELETE.
	follow_api "${FOLLOW_TMP}/crash_delete.json" -X DELETE "repos/${REPO}/git/refs/tags/${FOLLOW_TAG}"
	if [ "${FOLLOW_RC}" -ne 0 ]; then
		if [ "${GH_API_RETRY_LAST_STATUS:-}" = "404" ] || [ "${GH_API_RETRY_LAST_STATUS:-}" = "422" ]; then
			# The tag was on the same object one call earlier: a 404/422 is most
			# likely a retried DELETE whose first attempt succeeded, so this run
			# released the pin and still leaves the trace (marker, alert, log).
			echo "::notice::promote_candidate_follow: the tag DELETE answered ${GH_API_RETRY_LAST_STATUS} right after the tag was read; treating the pin as released by this run."
		else
			# The next hourly run retries the DELETE.
			follow_crash_skip delete_failed "tracking_issue=${tracking}" "crashes=${count}" "candidate=${candidate}" "main=${MAIN_SHA}"
			return 0
		fi
	fi
	local runs_md body
	runs_md="$(jq -r --arg since "${since}" '[.runs[]? | select(type == "object" and (.created_at // "") >= $since)]
		| .[] | "- run \(.run_id) attempt \(.attempt): \(.kind)" + (if (.pr | type) == "number" then " (PR #\(.pr))" else "" end)' "${FOLLOW_TMP}/ledger.json" 2>/dev/null || true)"
	body="${FOLLOW_CRASH_MARKER}
## ⚠️ Pin released early

${count} review or final-CI run(s) of this cycle's own PRs died from runner infrastructure loss since the freeze (limit \`PROMOTE_CYCLE_INFRA_CRASH_LIMIT=${limit}\`), and \`main\` (\`${MAIN_SHA}\`) is ahead of the pinned candidate \`${candidate}\`:

${runs_md}

The \`promote-cycle-frozen\` tag was released by the promote-candidate follower, which runs from \`main\` while the poller runs the frozen candidate, so \`promote-candidate\` follows \`main\` again. The candidate \`${candidate:0:7}\` will not be promoted; the remaining wave work still finishes and the next promote cycle pins a fresh candidate."
	follow_api "${FOLLOW_TMP}/crash_comment.json" -X POST "repos/${REPO}/issues/${tracking}/comments" -f "body=${body}"
	if [ "${FOLLOW_RC}" -ne 0 ]; then
		echo "::warning::promote_candidate_follow: the pin-release comment on #${tracking} could not be posted; the pin is released anyway."
	fi
	follow_alert "Project #${tracking}: promote-cycle pin released early by the promote-candidate follower after ${count} infrastructure crashes; candidate ${candidate:0:7} will not be promoted, promote-candidate follows main (${MAIN_SHA:0:7})." WARNING
	echo "PROMOTE_CYCLE_PIN_RELEASED reason=infra_crash_limit crashes=${count} candidate=${candidate} main=${MAIN_SHA} tracking_issue=${tracking} source=follower"
	ACTION=crash_limit_released
	FOLLOW_CRASHES="${count}"
	return 0
}

# 1. Read the branch, the tag and the main tip.
BRANCH_EXISTS=true
BRANCH_SHA=""
follow_api "${FOLLOW_TMP}/branch.json" "repos/${REPO}/branches/${FOLLOW_BRANCH}"
if [ "${FOLLOW_RC}" -ne 0 ]; then
	if follow_is_not_found; then
		BRANCH_EXISTS=false
	else
		follow_fail branch_read_failed
	fi
else
	BRANCH_SHA="$(follow_json_get "${FOLLOW_TMP}/branch.json" commit sha)"
	follow_valid_sha "${BRANCH_SHA}" || follow_fail branch_read_invalid
	case "$(follow_json_get "${FOLLOW_TMP}/branch.json" protected)" in
		true) FOLLOW_PROTECTED=true ;;
		false) FOLLOW_PROTECTED=false ;;
		*) FOLLOW_PROTECTED=unknown ;;
	esac
fi

TAG_EXISTS=true
TAG_TYPE=""
TAG_OBJECT_SHA=""
follow_api "${FOLLOW_TMP}/tag.json" "repos/${REPO}/git/ref/tags/${FOLLOW_TAG}"
if [ "${FOLLOW_RC}" -ne 0 ]; then
	if follow_is_not_found; then
		TAG_EXISTS=false
	else
		# Fail closed: an unreadable tag could be a frozen cycle.
		follow_fail tag_read_failed
	fi
else
	TAG_TYPE="$(follow_json_get "${FOLLOW_TMP}/tag.json" object type)"
	TAG_OBJECT_SHA="$(follow_json_get "${FOLLOW_TMP}/tag.json" object sha)"
fi

follow_api "${FOLLOW_TMP}/main.json" "repos/${REPO}/git/ref/heads/main"
[ "${FOLLOW_RC}" -eq 0 ] || follow_fail main_read_failed
MAIN_SHA="$(follow_json_get "${FOLLOW_TMP}/main.json" object sha)"
follow_valid_sha "${MAIN_SHA}" || follow_fail main_read_invalid

# 2. Missing branch: create it at the main tip. No fresh protection read.
if [ "${BRANCH_EXISTS}" = "false" ]; then
	follow_api "${FOLLOW_TMP}/create.json" -X POST "repos/${REPO}/git/refs" \
		-f "ref=refs/heads/${FOLLOW_BRANCH}" -f "sha=${MAIN_SHA}"
	[ "${FOLLOW_RC}" -eq 0 ] || follow_fail create_failed
	# A new branch has no ruleset yet: apply the step-5 daily alert here too.
	if [ "${GITHUB_EVENT_NAME:-}" = "schedule" ] && [ "$(date -u +%H)" = "00" ]; then
		follow_alert "promote-candidate follower (${REPO}): created the branch ${FOLLOW_BRANCH}; its protection was not read (protected=${FOLLOW_PROTECTED}). Operator step: confirm or add the promote-candidate ruleset (no deletion, no force-push, updates only from the pipeline account)."
		follow_emit unprotected action=created "to=${MAIN_SHA}"
		exit 0
	fi
	follow_emit created "to=${MAIN_SHA}"
	exit 0
fi

# 3. Freeze tag.
ACTION=""
FOLLOW_EXTEND_FIELDS=""
if [ "${TAG_EXISTS}" = "true" ]; then
	if [ "${PIN_ENABLED}" = "false" ]; then
		ACTION=unfrozen_disabled
	else
		FROZEN_AT=""
		if [ "${TAG_TYPE}" = "tag" ]; then
			follow_valid_sha "${TAG_OBJECT_SHA}" || follow_fail tag_object_invalid
			follow_api "${FOLLOW_TMP}/tag_object.json" "repos/${REPO}/git/tags/${TAG_OBJECT_SHA}"
			[ "${FOLLOW_RC}" -eq 0 ] || follow_fail tag_object_read_failed
			TAG_MESSAGE="$(follow_json_get "${FOLLOW_TMP}/tag_object.json" message)"
			if [[ "${TAG_MESSAGE}" =~ (^|[^[:alnum:]_])frozen_at=([0-9]{1,12})([[:space:]]|$) ]]; then
				FROZEN_AT="$(( 10#${BASH_REMATCH[2]} ))"
			fi
		fi
		NOW="$(date +%s)"
		FREEZE_AGE=""
		if [[ "${FROZEN_AT}" =~ ^[0-9]+$ ]] && [[ "${NOW}" =~ ^[0-9]+$ ]] && [ "${FROZEN_AT}" -le "${NOW}" ]; then
			FREEZE_AGE=$(( NOW - FROZEN_AT ))
		fi
		if [ -n "${FREEZE_AGE}" ] && [ "${FREEZE_AGE}" -gt "${FREEZE_MAX_SECS}" ]; then
			# Issue #11242: past FREEZE_MAX_SECS, delete only a freeze whose cycle
			# is gone or idle, or any freeze past FREEZE_HARD_MAX_SECS.
			FREEZE_DELETE_REASON=""
			FREEZE_SKIP_REASON=""
			FREEZE_TRACKING=none
			if [ "${FREEZE_AGE}" -gt "${FREEZE_HARD_MAX_SECS}" ]; then
				FREEZE_DELETE_REASON=hard_ceiling
				FOLLOW_LIVENESS=unchecked
			else
				follow_freeze_liveness
				[ -z "${FOLLOW_CYCLE_TRACKING}" ] || FREEZE_TRACKING="${FOLLOW_CYCLE_TRACKING}"
				case "${FOLLOW_LIVENESS}" in
					idle|not_found) FREEZE_DELETE_REASON="${FOLLOW_LIVENESS_REASON}" ;;
				esac
			fi
			if [ -n "${FREEZE_DELETE_REASON}" ] && [ "${FREEZE_DELETE_REASON}" != "hard_ceiling" ]; then
				# The liveness reads took time: the tag must still be the one this run
				# read (the crash release's rule), so another freeze is never deleted.
				FREEZE_TAG_NOW=""
				follow_api "${FOLLOW_TMP}/age_tag_recheck.json" "repos/${REPO}/git/ref/tags/${FOLLOW_TAG}"
				if follow_is_not_found; then
					FREEZE_SKIP_REASON=tag_gone
				else
					[ "${FOLLOW_RC}" -ne 0 ] || FREEZE_TAG_NOW="$(follow_json_get "${FOLLOW_TMP}/age_tag_recheck.json" object sha)"
					if [ -z "${FREEZE_TAG_NOW}" ]; then
						FREEZE_SKIP_REASON=tag_unavailable
					elif [ "${FREEZE_TAG_NOW}" != "${TAG_OBJECT_SHA}" ]; then
						FREEZE_SKIP_REASON=tag_changed
					fi
				fi
			fi
			if [ -n "${FREEZE_SKIP_REASON}" ]; then
				# Gone meanwhile: nothing to delete, follow main. Changed or
				# unreadable: keep the freeze; the next hourly run decides again.
				echo "PROMOTE_CYCLE_FREEZE_AGE outcome=skipped liveness=${FOLLOW_LIVENESS} reason=${FREEZE_SKIP_REASON} age_secs=${FREEZE_AGE} tracking_issue=${FREEZE_TRACKING} last_progress_age_secs=${FOLLOW_LAST_PROGRESS_AGE}"
				ACTION=frozen
				[ "${FREEZE_SKIP_REASON}" != "tag_gone" ] || ACTION=""
				# Issue #11934: a changed tag is another freeze whose age this run
				# never read, so the final frozen line omits age_secs.
				[ "${FREEZE_SKIP_REASON}" != "tag_changed" ] || FREEZE_AGE=""
			elif [ -n "${FREEZE_DELETE_REASON}" ]; then
				echo "PROMOTE_CYCLE_FREEZE_AGE outcome=deleted liveness=${FOLLOW_LIVENESS} reason=${FREEZE_DELETE_REASON} age_secs=${FREEZE_AGE} tracking_issue=${FREEZE_TRACKING} last_progress_age_secs=${FOLLOW_LAST_PROGRESS_AGE}"
				follow_api "${FOLLOW_TMP}/delete.json" -X DELETE "repos/${REPO}/git/refs/tags/${FOLLOW_TAG}"
				[ "${FOLLOW_RC}" -eq 0 ] || follow_fail stale_tag_delete_failed
				if [ "${FREEZE_DELETE_REASON}" = "hard_ceiling" ]; then
					FREEZE_DELETE_WHY="it was older than PROMOTE_CYCLE_FREEZE_HARD_MAX_SECS=${FREEZE_HARD_MAX_SECS}s (reason=hard_ceiling)"
				else
					FREEZE_DELETE_WHY="it was older than ${FREEZE_MAX_SECS}s and its promote cycle is not progressing (reason=${FREEZE_DELETE_REASON}, tracking issue ${FREEZE_TRACKING})"
				fi
				follow_alert "promote-candidate follower (${REPO}): the freeze tag ${FOLLOW_TAG} (frozen_at=${FROZEN_AT}) was deleted because ${FREEZE_DELETE_WHY}; the branch ${FOLLOW_BRANCH} follows main again. Check why the promote cycle did not finish."
				ACTION=stale_tag_deleted
			else
				# alive, or unknown (fail closed): keep the freeze.
				FREEZE_TRACKING_TEXT="#${FREEZE_TRACKING}"
				[ "${FREEZE_TRACKING}" != "none" ] || FREEZE_TRACKING_TEXT="unknown"
				FREEZE_EXTEND_REASON="${FOLLOW_LIVENESS_REASON:-none}"
				echo "PROMOTE_CYCLE_FREEZE_AGE outcome=extended liveness=${FOLLOW_LIVENESS} reason=${FREEZE_EXTEND_REASON} age_secs=${FREEZE_AGE} tracking_issue=${FREEZE_TRACKING} last_progress_age_secs=${FOLLOW_LAST_PROGRESS_AGE}"
				ACTION=frozen_extended
				FOLLOW_EXTEND_FIELDS="age_secs=${FREEZE_AGE} tracking_issue=${FREEZE_TRACKING}"
				if [ "${FOLLOW_LIVENESS}" = "alive" ]; then
					FREEZE_STATE_TEXT="the cycle owning it (${FREEZE_TRACKING_TEXT}) is still progressing"
				else
					FOLLOW_EXTEND_FIELDS="${FOLLOW_EXTEND_FIELDS} reason=${FREEZE_EXTEND_REASON}"
					FREEZE_STATE_TEXT="the cycle owning it could not be checked (reason=${FREEZE_EXTEND_REASON})"
				fi
				follow_freeze_alert_once extended "${FREEZE_MAX_SECS}" \
					"promote-candidate follower (${REPO}): the freeze tag ${FOLLOW_TAG} is $(( FREEZE_AGE / 3600 ))h old (over PROMOTE_CYCLE_FREEZE_MAX_SECS=${FREEZE_MAX_SECS}s); ${FREEZE_STATE_TEXT}, so it was kept, up to PROMOTE_CYCLE_FREEZE_HARD_MAX_SECS=${FREEZE_HARD_MAX_SECS}s." WARNING
				FREEZE_CEILING_AT=$(( FREEZE_HARD_MAX_SECS - FREEZE_IDLE_SECS ))
				[ "${FREEZE_CEILING_AT}" -ge "${FREEZE_MAX_SECS}" ] || FREEZE_CEILING_AT="${FREEZE_MAX_SECS}"
				if [ "${FREEZE_AGE}" -gt "${FREEZE_CEILING_AT}" ]; then
					follow_freeze_alert_once ceiling "${FREEZE_CEILING_AT}" \
						"promote-candidate follower (${REPO}): the freeze tag ${FOLLOW_TAG} held by tracking issue ${FREEZE_TRACKING_TEXT} is $(( FREEZE_AGE / 3600 ))h old and is deleted at PROMOTE_CYCLE_FREEZE_HARD_MAX_SECS=${FREEZE_HARD_MAX_SECS}s, in about $(( (FREEZE_HARD_MAX_SECS - FREEZE_AGE) / 3600 ))h; the candidate is then not promoted. Check why the promote cycle has not finished." CRITICAL
				fi
				# The infra-crash escape still applies to an extended freeze; it
				# reuses the cycle lookup made above.
				follow_infra_crash_check || ACTION=frozen_extended
			fi
		else
			# Lightweight, unparsable, fresh or future freeze: leave the branch,
			# unless the cycle reached the infra-crash limit (issue #10753).
			ACTION=frozen
			follow_infra_crash_check || ACTION=frozen
		fi
	fi
fi

# 4. Fast-forward to the main tip (never force, never rewind).
FROM_TO=""
# An extended freeze (issue #11242) keeps the branch on the candidate too.
if [ "${ACTION}" != "frozen" ] && [ "${ACTION}" != "frozen_extended" ]; then
	if [ "${BRANCH_SHA}" = "${MAIN_SHA}" ]; then
		[ -n "${ACTION}" ] || ACTION=current
	else
		follow_api "${FOLLOW_TMP}/patch.json" -X PATCH "repos/${REPO}/git/refs/heads/${FOLLOW_BRANCH}" \
			-f "sha=${MAIN_SHA}" -F "force=false"
		[ "${FOLLOW_RC}" -eq 0 ] || follow_fail patch_rejected
		[ -n "${ACTION}" ] || ACTION=advanced
		FROM_TO="from=${BRANCH_SHA} to=${MAIN_SHA}"
	fi
fi

# The age and tracking issue of an extended freeze, on its lines only; a
# plain freeze carries only its age (set just below).
EXTEND_OUT=""
[ "${ACTION}" != "frozen_extended" ] || EXTEND_OUT="${FOLLOW_EXTEND_FIELDS}"
# Issue #11934: a plain freeze carries its age when the tag's frozen_at is
# known; never unknown or negative (a future freeze leaves FREEZE_AGE empty).
if [ "${ACTION}" = "frozen" ] && [[ "${FREEZE_AGE:-}" =~ ^[0-9]+$ ]]; then
	EXTEND_OUT="age_secs=${FREEZE_AGE}"
fi

# 5. Unprotected branch: one CRITICAL alert per UTC day, no stored state.
if [ "${FOLLOW_PROTECTED}" != "true" ] && [ "${GITHUB_EVENT_NAME:-}" = "schedule" ] \
	&& [ "$(date -u +%H)" = "00" ]; then
	follow_alert "promote-candidate follower (${REPO}): the branch ${FOLLOW_BRANCH} is not protected (protected=${FOLLOW_PROTECTED}). Operator step: add the promote-candidate ruleset (no deletion, no force-push, updates only from the pipeline account)."
	# shellcheck disable=SC2086
	follow_emit unprotected "action=${ACTION}" ${EXTEND_OUT} ${FOLLOW_CRASHES:+"crashes=${FOLLOW_CRASHES}"} ${FROM_TO}
	exit 0
fi

# shellcheck disable=SC2086
follow_emit "${ACTION}" ${EXTEND_OUT} ${FOLLOW_CRASHES:+"crashes=${FOLLOW_CRASHES}"} ${FROM_TO}
exit 0
