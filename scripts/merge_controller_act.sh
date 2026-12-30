#!/usr/bin/env bash
# Merge queue controller, Phase 3: act (issue #12389; Refs #12239).
#
# Sourced library, never run by hand. Two entry points:
#
# _mc_act_run <tmp_dir> <default_branch>
#   Called by _mc_tick_run (scripts/review_merge_train.sh) inside the
#   _mc_tick subshell, only when MERGE_CONTROLLER_MODE resolves to `on`.
#   Uses the files the tick wrote (decisions.jsonl, record.txt,
#   record-next.txt, prs.jsonl) and the record globals of the tick's
#   _mc_record_read (_MC_RECORD_SHA/_MC_RECORD_TREE).
#   1. Tick claim: one compare-and-swap of the record (_mc_record_write)
#      carrying the decide step's `tick=`/`since=` lines, the previous
#      record's `attempt=` lines for heads still decided this tick, and one
#      `hold=<pr> <head> <reason>` line per hold decision. A lost claim
#      (another tick wrote first) logs `MERGE_CONTROLLER outcome=claim_lost`
#      and does nothing else.
#   2. Holds: on entering a hold (no `hold=` line for that PR and reason in
#      the previous record) one PR comment with the marker
#      `<!-- ai:merge-controller:v1 -->` is written or updated and one
#      Telegram message is sent (WARNING when a person must act, INFO
#      otherwise; ALERT_MSG_LEVEL is respected). A PR that leaves its hold
#      gets the hold text replaced by a short "no hold" note.
#   3. Actions, ascending PR order: first claim the attempt (increment its
#      `attempt=` line, one compare-and-swap; a lost claim stops every
#      remaining action), then call exactly one existing function:
#        dispatch_final_ci -> _pr_ensure_final_ci (PR_FINAL_CI_FORCE_REASON
#                             unposted|infra for table rows 8 and 10)
#        dispatch_review   -> _mt_dispatch_review
#        sync_base         -> _pr_base_fresh_for_merge
#        merge             -> _merge_lease_gate merge, then
#                             _mt_merge_lease_grant_merge (the existing
#                             --match-head-commit bound merge)
#      Log: MERGE_CONTROLLER_ACT pr= head= action= outcome=done|refused|failed reason=
#      A guard refusal counts as an attempt (the claim is already written).
#
# mc_standdown_row <row_json> <actor>
#   For the review sweep's dispatch loop (.github/workflows/review_autofix_sweep.yml).
#   Returns 0 (and logs MERGE_CONTROLLER_STANDDOWN) only for an approved
#   (head_gate_state success) head that _mc_owns says the controller owns;
#   1 otherwise, so the sweep dispatches as before.
#
# Untrusted data: titles, labels and comment bodies are never read into a
# comment, an alert or a shell word; only validated tokens (PR numbers,
# 40-hex SHAs, reason tokens, numeric run ids) are written.
# API (§14): per claim one POST git/commits plus one PATCH (or POST) git/refs
# (_mc_record_write follows the written commit, so no re-read); the existing
# functions' own calls; per hold change one marker-comment read plus at most
# one comment read and one write. No listing is re-read.

_MC_ACT_MARKER="<!-- ai:merge-controller:v1 -->"
_MC_ACT_RECORD_STATE=""

_mc_act_log()
{
	if declare -F _mt_log >/dev/null 2>&1; then
		_mt_log "$*"
	else
		printf '%s\n' "$*"
	fi
}

# _mc_act_who <reason>: "<level>\t<who must act>" from a fixed table.
_mc_act_who()
{
	case "${1:-}" in
		stalled:*) printf 'INFO\tautomation: the controller keeps waiting on this step; no action is needed yet' ;;
		source_issue_not_planned) printf 'WARNING\tthe repository owner: the linked issue was closed as not planned' ;;
		label:*) printf 'WARNING\ta maintainer: remove the hold label once its cause is fixed' ;;
		live_copy:unverified) printf 'INFO\tautomation: the live-copy check has not run for this head yet; the merge-lease path runs it' ;;
		live_copy*) printf 'WARNING\ta maintainer: the PR changes the live .claude/ copy and needs a manual merge' ;;
		attempts_exhausted:*) printf 'WARNING\ta maintainer: the controller used all its attempts for this step' ;;
		*) printf 'WARNING\ta maintainer' ;;
	esac
}

# _mc_act_compose <record_next_file> <attempts_text> <holds_text>: prints the
# record message, capped at 200 lines. The header and `tick=` lines come
# first, then the act step's `attempt=` and `hold=` lines, and the decide
# step's `since=` lines last, so the cap (merge_controller.py writes up to
# RECORD_MAX_LINES since= lines) trims since= entries, never the attempt
# counts or hold state. Both parsers read the lines in any order.
# An `act=on` line follows `tick=`: _mc_owns (scripts/pr_checks_lib.sh)
# grants ownership only to a record that carries it, so a shadow write or the
# mode-`on` act_unavailable fallback write (which store record-next.txt
# as is) never stands the old actors down.
_mc_act_compose()
{
	{
		grep -v -e '^since=' -e '^act=' "$1" 2>/dev/null || true
		printf 'act=on\n'
		[ -z "$2" ] || printf '%s\n' "$2"
		[ -z "$3" ] || printf '%s\n' "$3"
		grep -- '^since=' "$1" 2>/dev/null || true
	} | sed '/^$/d' | head -n 200
}

# _mc_act_claim <base> <message>: one compare-and-swap. 0 written, 1 lost or
# failed (the caller stops).
_mc_act_claim()
{
	_mc_record_write "$1" "$2"
	_MC_ACT_RECORD_STATE="${_MC_RECORD_WRITE_STATE:-failed}"
	[ "${_MC_ACT_RECORD_STATE}" = "written" ]
}

# _mc_act_tg <level> <text>: best effort, never fatal. 0 sent or held back by
# ALERT_MSG_LEVEL, 1 Telegram not configured, 2 the send failed.
_mc_act_tg()
{
	local mat_level="$1" mat_text="$2"
	[ -n "${MERGE_TRAIN_TG_HELPERS:-}" ] && [ ! -L "${MERGE_TRAIN_TG_HELPERS}" ] && [ -f "${MERGE_TRAIN_TG_HELPERS}" ] || return 1
	if ! declare -F tg_send_msg >/dev/null 2>&1 || ! declare -F _tg_should_send >/dev/null 2>&1; then
		# shellcheck disable=SC1090
		source "${MERGE_TRAIN_TG_HELPERS}" 2>/dev/null || true
	fi
	declare -F tg_send_msg >/dev/null 2>&1 && declare -F _tg_should_send >/dev/null 2>&1 || return 1
	[ -n "${TG_BOT_SECRET:-}" ] && [ -n "${TG_ADMIN_CHAT_ID:-${TG_CHAT_ID:-}}" ] || return 1
	_tg_should_send "${mat_level}" || return 0
	tg_send_msg "${mat_text}" "${mat_level}" >/dev/null 2>&1 || return 2
	return 0
}

_mc_act_run()
{
	local mca_tmp="${1:-}" mca_base="${2:-}" mca_repo="${MT_REPO:-${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}}"
	local mca_rows mca_pr mca_head mca_decision mca_reason mca_run mca_line mca_attempts="" mca_holds="" mca_prev_holds=""
	local mca_n mca_key mca_msg mca_who mca_level mca_body mca_failed_run mca_cid mca_row mca_ref mca_rc mca_outcome mca_why
	local mca_tg_rc mca_hold_retry=0 mca_tg_due mca_prev_line mca_holds_shown=""
	local -A mca_decided=() mca_attempt_n=() mca_attempt_run=() mca_hold_now=()
	local -a mca_attempt_keys=()
	_MC_ACT_RECORD_STATE="skipped"
	[ -d "${mca_tmp}" ] && [ -s "${mca_tmp}/record-next.txt" ] || { _MC_ACT_RECORD_STATE="failed"; return 0; }
	# Validated decision rows: pr head decision reason run.
	mca_rows="$(jq -r 'select(type == "object")
		| [(.pr | tostring), (.head // ""), (.decision // ""), (.reason // ""),
			(if (.waits_on | type) == "array" and (.waits_on | length) > 0 then (.waits_on[0] | tostring) else "-" end)]
		| @tsv' "${mca_tmp}/decisions.jsonl" 2>/dev/null)" || mca_rows=""
	mca_rows="$(while IFS=$'\t' read -r mca_pr mca_head mca_decision mca_reason mca_run; do
		[[ "${mca_pr}" =~ ^[1-9][0-9]{0,9}$ ]] && [[ "${mca_head}" =~ ^[0-9a-f]{40}$ ]] \
			&& [[ "${mca_decision}" =~ ^(wait|hold|merge|sync_base|dispatch_review|dispatch_final_ci)$ ]] \
			&& [[ "${mca_reason}" =~ ^[A-Za-z0-9:._/=@,-]{1,120}$ ]] || continue
		[[ "${mca_run}" =~ ^[0-9]{1,20}$ ]] || mca_run="-"
		printf '%s\t%s\t%s\t%s\t%s\n' "${mca_pr}" "${mca_head}" "${mca_decision}" "${mca_reason}" "${mca_run}"
	done <<< "${mca_rows}" | sort -n -k1,1)"
	while IFS=$'\t' read -r mca_pr mca_head mca_decision mca_reason mca_run; do
		[ -n "${mca_pr}" ] || continue
		mca_decided["${mca_pr} ${mca_head}"]=1
		if [ "${mca_decision}" = "hold" ]; then
			mca_hold_now["${mca_pr}"]="${mca_head} ${mca_reason}"
			mca_holds+="hold=${mca_pr} ${mca_head} ${mca_reason}"$'\n'
		fi
	done <<< "${mca_rows}"
	# Previous record: attempt= lines of heads still decided (a new head
	# resets the count) and the act step's own hold= lines.
	# `|| [ -n ... ]`: the stored message may end without a newline.
	while IFS= read -r mca_line || [ -n "${mca_line}" ]; do
		if [[ "${mca_line}" =~ ^attempt=([1-9][0-9]{0,9})\ ([0-9a-f]{40})\ (merge|sync_base|dispatch_review|dispatch_final_ci)\ ([0-9]{1,2})\ ([0-9]{1,20}|-)$ ]]; then
			[ -n "${mca_decided["${BASH_REMATCH[1]} ${BASH_REMATCH[2]}"]+x}" ] || continue
			mca_key="${BASH_REMATCH[1]} ${BASH_REMATCH[2]} ${BASH_REMATCH[3]}"
			[ -z "${mca_attempt_n["${mca_key}"]+x}" ] || continue
			mca_attempt_keys+=("${mca_key}")
			mca_attempt_n["${mca_key}"]="$((10#${BASH_REMATCH[4]}))"
			mca_attempt_run["${mca_key}"]="${BASH_REMATCH[5]}"
		elif [[ "${mca_line}" =~ ^hold=([1-9][0-9]{0,9})\ ([0-9a-f]{40})\ ([A-Za-z0-9:._/=@,-]{1,120})$ ]]; then
			mca_prev_holds+="${BASH_REMATCH[1]} ${BASH_REMATCH[2]} ${BASH_REMATCH[3]}"$'\n'
		fi
	done < "${mca_tmp}/record.txt"
	_mc_act_attempts_text()
	{
		local mcat_k
		for mcat_k in ${mca_attempt_keys[@]+"${mca_attempt_keys[@]}"}; do
			printf 'attempt=%s %s %s\n' "${mcat_k}" "${mca_attempt_n["${mcat_k}"]}" "${mca_attempt_run["${mcat_k}"]}"
		done
	}
	# 1. Tick claim. It carries only hold= lines a previous tick already
	# showed (the exact line, else that PR's previous line). A hold entered
	# this tick is recorded only after its comment landed (follow-up claim
	# below), so a pass interrupted between the claim and the comment leaves
	# it unrecorded and the next tick posts the comment again.
	for mca_pr in $(printf '%s\n' "${!mca_hold_now[@]}" | sort -n); do
		read -r mca_head mca_reason <<< "${mca_hold_now[${mca_pr}]}"
		if grep -Fxq -- "${mca_pr} ${mca_head} ${mca_reason}" <<< "${mca_prev_holds}"; then
			mca_holds_shown+="hold=${mca_pr} ${mca_head} ${mca_reason}"$'\n'
		else
			mca_prev_line="$(awk -v p="${mca_pr}" '$1 == p { print "hold=" $1 " " $2 " " $3; exit }' <<< "${mca_prev_holds}")"
			[ -z "${mca_prev_line}" ] || mca_holds_shown+="${mca_prev_line}"$'\n'
		fi
	done
	mca_attempts="$(_mc_act_attempts_text)"
	mca_msg="$(_mc_act_compose "${mca_tmp}/record-next.txt" "${mca_attempts}" "${mca_holds_shown}")"
	if ! _mc_act_claim "${mca_base}" "${mca_msg}"; then
		[ "${_MC_ACT_RECORD_STATE}" != "conflict" ] || _mc_act_log "MERGE_CONTROLLER outcome=claim_lost base=${mca_base}"
		return 0
	fi
	# 2. Holds entered this tick.
	for mca_pr in $(printf '%s\n' "${!mca_hold_now[@]}" | sort -n); do
		read -r mca_head mca_reason <<< "${mca_hold_now[${mca_pr}]}"
		# The same hold at the same head is already shown. A new head for the
		# same reason refreshes the comment's Head line without a second
		# Telegram message (one per PR and reason).
		grep -Fxq -- "${mca_pr} ${mca_head} ${mca_reason}" <<< "${mca_prev_holds}" && continue
		mca_tg_due=1
		if awk -v p="${mca_pr}" -v r="${mca_reason}" '$1 == p && $3 == r { f = 1 } END { exit !f }' <<< "${mca_prev_holds}"; then
			mca_tg_due=0
		fi
		IFS=$'\t' read -r mca_level mca_who <<< "$(_mc_act_who "${mca_reason}")"
		mca_failed_run="none was recorded"
		if [[ "${mca_reason}" =~ run=([0-9]{1,20}) ]]; then
			mca_failed_run="https://github.com/${mca_repo}/actions/runs/${BASH_REMATCH[1]}"
		fi
		mca_body="${_MC_ACT_MARKER}
**Merge queue controller: this PR is on hold.**

- Reason: \`${mca_reason}\`
- Who must act: ${mca_who}
- Failed run: ${mca_failed_run}
- Head: \`${mca_head}\`

The controller takes this PR up again on its own once the reason is gone."
		mca_tg_rc=0
		if declare -F _mt_upsert_comment >/dev/null 2>&1 && _mt_upsert_comment "${mca_pr}" "${_MC_ACT_MARKER}" "${mca_body}"; then
			_mc_act_log "MERGE_CONTROLLER_HOLD pr=${mca_pr} head=${mca_head} reason=${mca_reason} comment=written"
		else
			_mc_act_log "MERGE_CONTROLLER_HOLD pr=${mca_pr} head=${mca_head} reason=${mca_reason} comment=failed"
			mca_tg_rc=2
		fi
		# Telegram only once the comment landed: a failing comment write is
		# retried next tick and must not send one alert per tick meanwhile.
		if [ "${mca_tg_due}" -eq 1 ] && [ "${mca_tg_rc}" -eq 0 ]; then
			_mc_act_tg "${mca_level}" "Merge queue controller: PR #${mca_pr} in ${mca_repo} is on hold (${mca_reason}). Who must act: ${mca_who}." || {
				[ $? -eq 2 ] && mca_tg_rc=2
				_mc_act_log "MERGE_CONTROLLER_HOLD pr=${mca_pr} head=${mca_head} reason=${mca_reason} telegram=unavailable"
			}
		fi
		# A failed comment write or Telegram send leaves this hold out of the
		# record, so the next tick treats it as new and tries again (an
		# unconfigured Telegram is not retried).
		if [ "${mca_tg_rc}" -eq 2 ]; then
			mca_holds="$(printf '%s' "${mca_holds}" | grep -Fxv -- "hold=${mca_pr} ${mca_head} ${mca_reason}" || true)"
			[ -z "${mca_holds}" ] || mca_holds+=$'\n'
			# Keep this PR's previous hold= line (if any): the next tick then
			# still knows an earlier hold was shown, so it neither re-alerts a
			# reason already sent nor loses the comment to clear later.
			mca_prev_line="$(awk -v p="${mca_pr}" '$1 == p { print "hold=" $1 " " $2 " " $3; exit }' <<< "${mca_prev_holds}")"
			[ -z "${mca_prev_line}" ] || mca_holds+="${mca_prev_line}"$'\n'
			mca_hold_retry=1
		fi
	done
	if [ "${mca_hold_retry}" -eq 1 ] || [ "${mca_holds}" != "${mca_holds_shown}" ]; then
		mca_msg="$(_mc_act_compose "${mca_tmp}/record-next.txt" "${mca_attempts}" "${mca_holds}")"
		if ! _mc_act_claim "${mca_base}" "${mca_msg}"; then
			[ "${_MC_ACT_RECORD_STATE}" != "conflict" ] || _mc_act_log "MERGE_CONTROLLER outcome=claim_lost base=${mca_base}"
			return 0
		fi
	fi
	# Holds left: replace the hold text of a PR that is still open.
	while read -r mca_pr _ mca_reason; do
		[[ "${mca_pr}" =~ ^[1-9][0-9]{0,9}$ ]] || continue
		[ -z "${mca_hold_now[${mca_pr}]+x}" ] || continue
		jq -e --argjson n "${mca_pr}" 'select(type == "object" and .number == $n)' "${mca_tmp}/prs.jsonl" >/dev/null 2>&1 || continue
		declare -F _mt_find_marker_comment_id >/dev/null 2>&1 && declare -F _mt_replace_comment >/dev/null 2>&1 || continue
		mca_cid="$(_mt_find_marker_comment_id "${mca_pr}" "${_MC_ACT_MARKER}" 2>/dev/null)" || mca_cid=""
		[[ "${mca_cid}" =~ ^[0-9]+$ ]] || continue
		if _mt_replace_comment "${mca_cid}" "${_MC_ACT_MARKER}
No hold: the merge queue controller is handling this PR."; then
			_mc_act_log "MERGE_CONTROLLER_HOLD pr=${mca_pr} reason=${mca_reason} comment=cleared"
		fi
	done <<< "$(printf '%s' "${mca_prev_holds}" | sort -u)"
	# 3. Actions.
	while IFS=$'\t' read -r mca_pr mca_head mca_decision mca_reason mca_run; do
		[ -n "${mca_pr}" ] || continue
		case "${mca_decision}" in
			merge|sync_base|dispatch_review|dispatch_final_ci) ;;
			*) continue ;;
		esac
		mca_key="${mca_pr} ${mca_head} ${mca_decision}"
		if [ -z "${mca_attempt_n["${mca_key}"]+x}" ]; then
			mca_attempt_keys+=("${mca_key}")
			mca_attempt_n["${mca_key}"]=0
		fi
		mca_n="${mca_attempt_n["${mca_key}"]}"
		[ "${mca_n}" -lt 99 ] || mca_n=98
		mca_attempt_n["${mca_key}"]="$((mca_n + 1))"
		mca_attempt_run["${mca_key}"]="${mca_run}"
		mca_attempts="$(_mc_act_attempts_text)"
		mca_msg="$(_mc_act_compose "${mca_tmp}/record-next.txt" "${mca_attempts}" "${mca_holds}")"
		if ! _mc_act_claim "${mca_base}" "${mca_msg}"; then
			[ "${_MC_ACT_RECORD_STATE}" != "conflict" ] || _mc_act_log "MERGE_CONTROLLER outcome=claim_lost pr=${mca_pr} base=${mca_base}"
			return 0
		fi
		mca_row="$(jq -c --argjson n "${mca_pr}" 'select(type == "object" and .number == $n)' "${mca_tmp}/prs.jsonl" 2>/dev/null | head -n1)" || mca_row=""
		[ -n "${mca_row}" ] || mca_row='{}'
		mca_ref="$(jq -r '.head // ""' <<< "${mca_row}" 2>/dev/null)" || mca_ref=""
		mca_rc=0
		mca_outcome="failed"
		mca_why="unknown"
		case "${mca_decision}" in
			dispatch_final_ci)
				if ! declare -F _pr_ensure_final_ci >/dev/null 2>&1; then
					mca_why="lib_missing"
				else
					PR_FINAL_CI_OUTCOME=""
					case "${mca_reason}" in
						unposted|infra) PR_FINAL_CI_FORCE_REASON="${mca_reason}" _pr_ensure_final_ci "${mca_repo}" "${mca_pr}" "${mca_head}" "${mca_ref}" || mca_rc=$? ;;
						# Explicitly unforced: no force value from an earlier
						# decision of this tick can carry over.
						*) PR_FINAL_CI_FORCE_REASON="" _pr_ensure_final_ci "${mca_repo}" "${mca_pr}" "${mca_head}" "${mca_ref}" || mca_rc=$? ;;
					esac
					mca_why="final_ci_$(printf '%s' "${PR_FINAL_CI_OUTCOME:-unknown}" | tr -cd 'a-z_')"
					case "${PR_FINAL_CI_OUTCOME:-}" in
						dispatched) mca_outcome="done" ;;
						exists|deferred|disabled) mca_outcome="refused" ;;
						*) mca_outcome="failed" ;;
					esac
				fi
				;;
			dispatch_review)
				if ! declare -F _mt_dispatch_review >/dev/null 2>&1; then
					mca_why="lib_missing"
				elif _mt_dispatch_review "${mca_pr}" "${mca_head}"; then
					mca_outcome="done"
					mca_why="dispatched"
				else
					mca_why="dispatch_failed"
				fi
				;;
			sync_base)
				if ! declare -F _pr_base_fresh_for_merge >/dev/null 2>&1; then
					mca_why="lib_missing"
				else
					PR_BASE_FRESHNESS_OUTCOME=""
					_pr_base_fresh_for_merge "${mca_pr}" "${mca_head}" "${mca_base}" || mca_rc=$?
					mca_why="freshness_$(printf '%s' "${PR_BASE_FRESHNESS_OUTCOME:-unknown}" | tr -cd 'a-z_')"
					if [ "${mca_rc}" -ne 0 ] && [ "${PR_BASE_FRESHNESS_OUTCOME:-}" = "overlap" ] \
						&& [ "${PR_BASE_FRESH_UPDATE_OUTCOME:-}" = "accepted" ]; then
						mca_outcome="done"
					elif [ "${PR_BASE_FRESH_UPDATE_OUTCOME:-}" = "failed" ]; then
						mca_outcome="failed"
						mca_why="freshness_update_failed"
					else
						mca_outcome="refused"
					fi
				fi
				;;
			merge)
				if ! declare -F _merge_lease_gate >/dev/null 2>&1 || ! declare -F _mt_merge_lease_grant_merge >/dev/null 2>&1; then
					mca_why="lib_missing"
				else
					_merge_lease_gate "${mca_pr}" "${mca_base}" "${mca_head}" merge || mca_rc=$?
					if [ "${mca_rc}" -eq 1 ]; then
						mca_outcome="refused"
						mca_why="lease_$(printf '%s' "${MERGE_LEASE_REASON:-wait}" | tr -cd 'a-z0-9_')"
					elif [ "${mca_rc}" -ne 0 ]; then
						mca_why="lease_rc_${mca_rc}"
					elif _mt_merge_lease_grant_merge "${mca_row}" "${mca_base}"; then
						mca_outcome="done"
						mca_why="merged"
					else
						mca_outcome="refused"
						mca_why="$(printf '%s' "${_MT_MERGE_ON_GRANT_REASON:-unknown}" | tr -cd 'a-z0-9_')"
					fi
				fi
				;;
		esac
		[ -n "${mca_why}" ] || mca_why="unknown"
		_mc_act_log "MERGE_CONTROLLER_ACT pr=${mca_pr} head=${mca_head} action=${mca_decision} outcome=${mca_outcome} reason=${mca_why}"
	done <<< "${mca_rows}"
	return 0
}

# mc_standdown_row <row_json> <actor>: see the header.
mc_standdown_row()
{
	local mcs_row="${1:-}" mcs_actor="${2:-sweep}" mcs_fields mcs_n mcs_sha mcs_base mcs_repo mcs_gate mcs_dir
	local mcs_mode="${MERGE_CONTROLLER_MODE:-}"
	# Mode first (the _mc_owns_enabled parse), so off and shadow load nothing
	# into the caller's shell and make no call.
	if [ -z "${mcs_mode}" ]; then
		if [ "$(printf '%s' "${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" | tr '[:upper:]' '[:lower:]')" = "shubhodeep1/coding-workflows" ]; then
			mcs_mode="shadow"
		else
			mcs_mode="off"
		fi
	fi
	[ "$(printf '%s' "${mcs_mode}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" = "on" ] || return 1
	if ! declare -F _mc_owns >/dev/null 2>&1; then
		mcs_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)" || return 1
		[ -f "${mcs_dir}/pr_checks_lib.sh" ] || return 1
		if ! declare -F gh_retry >/dev/null 2>&1 && [ -f "${mcs_dir}/gh_helpers.sh" ]; then
			# shellcheck source=/dev/null
			source "${mcs_dir}/gh_helpers.sh" >/dev/null 2>&1 || true
		fi
		# shellcheck source=/dev/null
		source "${mcs_dir}/pr_checks_lib.sh" >/dev/null 2>&1 || true
		declare -F _mc_owns >/dev/null 2>&1 || return 1
	fi
	declare -F _mc_owns_enabled >/dev/null 2>&1 && _mc_owns_enabled || return 1
	[[ "${mcs_actor}" =~ ^[a-z_]{1,40}$ ]] || mcs_actor="sweep"
	mcs_fields="$(jq -r 'if type == "object" then [(.number // "" | tostring), (.head_sha // ""), (.base // .base_ref // ""),
		(.head_repo // "-"), (.head_gate_state // "-")] | @tsv else empty end' <<< "${mcs_row}" 2>/dev/null)" || return 1
	IFS=$'\t' read -r mcs_n mcs_sha mcs_base mcs_repo mcs_gate <<< "${mcs_fields}"
	[ "${mcs_gate}" = "success" ] || return 1
	_mc_owns "${mcs_base}" "${mcs_repo:--}" success - "${mcs_n}" "${mcs_sha}" || return 1
	echo "MERGE_CONTROLLER_STANDDOWN actor=${mcs_actor} pr=${mcs_n}"
	return 0
}
