#!/usr/bin/env bash
# Handle destructive-commit, scope-guard, and staged-support rejections after support cleanup.
# shellcheck disable=SC2153 # DCB_*, SVB_*, and SSB_* values are workflow environment inputs.
set -euo pipefail
# Signed job-token comments (run-volume plan item 15): route this script's
# gh comment calls through the shim even when no earlier step loaded it.
[ -z "${BASH_SOURCE[0]:-}" ] || AI_COMMENT_SIG_ACTIVATE_ONLY=1 source "$(dirname "${BASH_SOURCE[0]}")/gh_helpers.sh" >/dev/null 2>&1 || true

# Retry the idempotent safety-latch writes and their verification reads on
# transient GitHub errors through gh_retry. implement.yml stages gh_helpers.sh
# beside this runtime copy; when it is missing or fails to source, fail open
# to the raw gh calls below (today's behaviour) and never fail the handler.
# Comment posts stay single raw attempts so a retry cannot duplicate them.
GUARD_BLOCK_GH_RETRY_READY=false
GUARD_BLOCK_GH_HELPERS_FILE="$(dirname "${BASH_SOURCE[0]}")/gh_helpers.sh"
# shellcheck disable=SC1090
if [ -f "${GUARD_BLOCK_GH_HELPERS_FILE}" ] && source "${GUARD_BLOCK_GH_HELPERS_FILE}" && declare -F gh_retry >/dev/null 2>&1; then
	GUARD_BLOCK_GH_RETRY_READY=true
else
	echo "::warning::implement_handle_guard_block: gh_helpers.sh not available beside the handler (or failed to source); label writes and reads run without retries."
fi

# Idempotent gh writes only (issue label add/remove).
guard_block_gh()
{
	if [ "${GUARD_BLOCK_GH_RETRY_READY}" = "true" ]; then
		gh_retry "$@"
	else
		"$@"
	fi
}

# Ensure a label exists. One raw create attempt first, so the normal
# "already exists" case costs no retries (gh_retry does not treat it as
# permanent); only unexpected failures are retried (gh_retry repeats
# `gh label create`: it is not on its single-attempt POST-create list).
# Retry diagnostics go to stderr (the job log). Call only when ready.
guard_block_ensure_label()
{
	local label_name="$1" label_color="$2" label_description="$3" edit_existing="$4" create_err create_rc=0
	create_err="$(mktemp "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/guard-block-label.XXXXXX")" || return 1
	gh label create "${label_name}" --repo "${GITHUB_REPOSITORY}" \
		--color "${label_color}" --description "${label_description}" 2>"${create_err}" || create_rc=$?
	if [ "${create_rc}" -eq 0 ]; then
		rm -f "${create_err}"
		return 0
	fi
	if grep -qiE 'already[ _-]*exists|already_exists' "${create_err}" 2>/dev/null; then
		rm -f "${create_err}"
		if [ "${edit_existing}" = "true" ]; then
			gh_retry gh label edit "${label_name}" --repo "${GITHUB_REPOSITORY}" \
				--color "${label_color}" --description "${label_description}" >/dev/null || return 1
		fi
		return 0
	fi
	# Keep the unexpected first-attempt error in the job log before retrying.
	echo "::warning::implement_handle_guard_block: gh label create ${label_name} failed (rc=${create_rc}); retrying. stderr: $(head -c 500 "${create_err}" 2>/dev/null | tr '\n' ' ')" >&2
	rm -f "${create_err}"
	if gh_retry gh label create "${label_name}" --repo "${GITHUB_REPOSITORY}" \
		--color "${label_color}" --description "${label_description}" >/dev/null; then
		return 0
	fi
	if [ "${edit_existing}" = "true" ]; then
		gh_retry gh label edit "${label_name}" --repo "${GITHUB_REPOSITORY}" \
			--color "${label_color}" --description "${label_description}" >/dev/null || return 1
		return 0
	fi
	return 1
}

RUN_URL="${GITHUB_SERVER_URL:-https://github.com}/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}"

# Alert relay (Phase 2): send one CRITICAL Telegram message through
# ALERT_RELAY_URL (default https://alert-relay.shubhodeep.workers.dev; only an
# https:// value is used, "off" sends direct) with a 5 s timeout. A reply
# carrying X-Alert-Relay: 1 is final, even a Telegram error (the header dump is
# checked whatever curl's exit status); otherwise the
# direct api.telegram.org call runs. Written inline because tg_helpers.sh may
# be missing here. Returns the direct curl's status (0 when the relay answered)
# so each site keeps its own warning. Never logs the URL or the token.
_ihgb_tg_send()
{
  local tg_relay_text="$1" tg_relay_url tg_relay_hdr tg_relay_done=false
  tg_relay_url="${ALERT_RELAY_URL:-https://alert-relay.shubhodeep.workers.dev}"
  tg_relay_url="${tg_relay_url%/}"
  if [[ "${tg_relay_url}" == https://* ]] && tg_relay_hdr="$(mktemp 2>/dev/null)"; then
    local -a tg_relay_hdrs=(-H "X-Alert-Level: CRITICAL")
    [ -z "${GITHUB_REPOSITORY:-}" ] || tg_relay_hdrs+=(-H "X-Alert-Source: ${GITHUB_REPOSITORY}")
    if [ -n "${GITHUB_SERVER_URL:-}" ] && [ -n "${GITHUB_REPOSITORY:-}" ] && [ -n "${GITHUB_RUN_ID:-}" ]; then
      tg_relay_hdrs+=(-H "X-Alert-Run-Url: ${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}")
    fi
    curl -s --max-time 5 -D "${tg_relay_hdr}" -o /dev/null -X POST "${tg_relay_url}/bot${TG_BOT_SECRET}/sendMessage" \
      "${tg_relay_hdrs[@]}" \
      -d "chat_id=${TG_ADMIN_CHAT_ID}" \
      -d "disable_web_page_preview=true" \
      --data-urlencode "text=${tg_relay_text}" >/dev/null 2>&1 || true
    if grep -qi '^x-alert-relay:[[:space:]]*1[[:space:]]*$' "${tg_relay_hdr}" 2>/dev/null; then
      tg_relay_done=true
    fi
    rm -f "${tg_relay_hdr}"
  fi
  if [ "${tg_relay_done}" != "true" ]; then
    curl -s -X POST "https://api.telegram.org/bot${TG_BOT_SECRET}/sendMessage" \
      -d "chat_id=${TG_ADMIN_CHAT_ID}" \
      -d "disable_web_page_preview=true" \
      --data-urlencode "text=${tg_relay_text}" >/dev/null 2>&1 || return $?
  fi
  return 0
}
GUARD_COMMENT_FILE="$(mktemp "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/implement-guard-comment.XXXXXX")"
trap 'rm -f "${GUARD_COMMENT_FILE}"' EXIT

# Only a complete, bounded path list from this run can authorise a later
# unblock override. An absent marker leaves the guard human-gated.
guard_rejection_marker()
{
	local guard_kind="$1" guard_reason="$2" rejected_lines="$3" expected_count="$4" rejection_json rejection_count rejection_paths
	[[ "${ISSUE_NUMBER:-}" =~ ^[1-9][0-9]*$ && "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ && "${guard_reason}" =~ ^[a-z-]+$ ]] || return 1
	[[ "${expected_count}" =~ ^[1-9][0-9]*$ ]] || return 1
	rejection_json="$(printf '%s' "${rejected_lines}" | jq -R -s -c 'split("\n") | map(select(length > 0))')" || return 1
	rejection_count="$(jq 'length' <<< "${rejection_json}")" || return 1
	[ "${rejection_count}" -eq "${expected_count}" ] || return 1
	rejection_paths="$(jq -c '.[:100]' <<< "${rejection_json}" | base64 | tr -d '\n')" || return 1
	[ -n "${rejection_paths}" ] || return 1
	printf '<!-- ai:guard-rejection:v1 item=%s guard=%s reason=%s run=%s count=%s truncated=%s paths=%s -->\n' \
		"${ISSUE_NUMBER}" "${guard_kind}" "${guard_reason}" "${GITHUB_RUN_ID}" \
		"$((rejection_count > 100 ? 100 : rejection_count))" "$([ "${rejection_count}" -ge 100 ] && echo true || echo false)" "${rejection_paths}"
}

# Issue #10717 (issue/PR audit plan, Phase 5c): record the human step this
# guard waits on as an `approve-<issue>` entry on the ai:operator-step
# tracker, through gate_operator_step_upsert in label_helpers.sh. The helper
# is loaded only from a trusted support copy (the pre-editor staged run dir,
# then an absolute SUPPORT_SCRIPTS_DIR), never from the issue checkout's
# scripts/, which holds agent-written files when a guard fires. It runs in a
# subshell so label_helpers.sh (and the gh_helpers.sh it sources) cannot
# replace this handler's functions, and it can never change the exit code.
# Kill switch: GATE_OPERATOR_STEP_ENABLED=false (default true, in the helper).
guard_block_operator_step()
{
	local gate_key="$1" gate_dir="" gate_candidate=""
	for gate_candidate in "${IMPLEMENT_STAGED_SUPPORT_RUN_DIR:-}" "${SUPPORT_SCRIPTS_DIR:-}"; do
		case "${gate_candidate}" in
			/*) ;;
			*) continue ;;
		esac
		[ "${gate_candidate%/}" != "${GITHUB_WORKSPACE:-/nonexistent}/scripts" ] || continue
		if [ -f "${gate_candidate}/label_helpers.sh" ] && [ ! -L "${gate_candidate}/label_helpers.sh" ]; then
			gate_dir="${gate_candidate%/}"
			break
		fi
	done
	if [ -z "${gate_dir}" ]; then
		[[ "${gate_key}" =~ ^approve-[1-9][0-9]{0,9}$ ]] || gate_key="invalid"
		echo "::warning::GATE_OPERATOR_STEP no trusted label_helpers.sh copy is staged; operator step ${gate_key} was not recorded." >&2
		echo "GATE_OPERATOR_STEP key=${gate_key} outcome=failed reason=helper_missing" >&2
		return 0
	fi
	(
		SUPPORT_SCRIPTS_DIR="${gate_dir}"
		# shellcheck disable=SC1091
		source "${gate_dir}/label_helpers.sh" >/dev/null 2>&1 \
			&& gate_operator_step_upsert "${GITHUB_REPOSITORY:-}" "$@"
	) || true
	return 0
}

# Staged-support branch. The commit helper could not safely restore or re-base
# one or more support-ref copies onto the branch version, so halt this issue
# rather than send the same deterministic conflict through generic re-issue.
if [ -n "${SSB_REASON:-}" ]; then
  if [ "${GUARD_BLOCK_GH_RETRY_READY}" = "true" ]; then
    guard_block_ensure_label 'ai:needs-human' 'e11d48' \
      'Escalated for human intervention; autonomous stall recovery is paused' false \
      || true
  else
    gh label create 'ai:needs-human' --repo "${GITHUB_REPOSITORY}" \
      --color 'e11d48' --description 'Escalated for human intervention; autonomous stall recovery is paused' \
      2>/dev/null || true
  fi
  guard_block_gh gh issue edit "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" \
    --add-label 'ai:needs-human' --remove-label 'ai:implementing' 2>/dev/null || \
  guard_block_gh gh issue edit "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" \
    --add-label 'ai:needs-human' || true
  SSB_LATCH_STATUS_LINE="The workflow attempted to label this issue \`ai:needs-human\`, but the follow-up label read failed. Future redispatch is not confirmed blocked; re-check the label before redispatching."
  SSB_TG_LATCH_LINE="Could not verify ai:needs-human; the latch state is unknown and must be checked before redispatching."
  # No earlier staged-support call reads issue labels, so this dedicated read
  # verifies that the best-effort writes above actually halted automation.
  staged_support_latch_read_ok=false
  if [ "${GUARD_BLOCK_GH_RETRY_READY}" = "true" ]; then
    if staged_support_latched_labels="$(gh_retry gh issue view "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" --json labels -q '.labels[].name')"; then
      staged_support_latch_read_ok=true
    fi
  elif staged_support_latched_labels="$(gh issue view "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" --json labels -q '.labels[].name' 2>/dev/null)"; then
    staged_support_latch_read_ok=true
  fi
  if [ "${staged_support_latch_read_ok}" = true ]; then
    if grep -qxF 'ai:needs-human' <<< "${staged_support_latched_labels}"; then
      echo "Confirmed ai:needs-human is latched on #${ISSUE_NUMBER}; redispatch will be refused until a human removes it."
      SSB_LATCH_STATUS_LINE="This issue is confirmed labeled \`ai:needs-human\`; autonomous recovery is paused until a human removes the label."
      SSB_TG_LATCH_LINE="Confirmed ai:needs-human latch: autonomous recovery is paused until a human removes the label."
    else
      echo "::error::FAILED to latch ai:needs-human on #${ISSUE_NUMBER}; autonomous recovery is NOT paused. Apply the label manually before redispatching."
      SSB_LATCH_STATUS_LINE="The follow-up label read did not find \`ai:needs-human\`. Autonomous recovery is not confirmed paused; apply the label manually before redispatching."
      SSB_TG_LATCH_LINE="FAILED to confirm ai:needs-human latch: autonomous recovery is NOT paused until a human reapplies and verifies the label."
    fi
  else
    echo "::warning::Could not verify ai:needs-human on #${ISSUE_NUMBER}; gh issue view failed, so the latch state is unknown."
  fi
  {
    # Only a genuine git merge-file conflict is fixed by the editor-workspace
    # restore. Missing ledgers, baselines, unsafe paths, and tool failures stay
    # human-gated without the poller's auto-release marker.
    if [ "${SSB_AUTO_RELEASE_SAFE:-}" = "true" ]; then
      echo "<!-- ai:needs-human-latch reason=staged_support_rebase_conflict -->"
    fi
    echo "🚨 **Staged-support restore failed; implementation halted.**"
    echo
    echo "- Workflow run: ${RUN_URL}"
    echo
    echo "The commit was **not** created and **not** pushed. ${SSB_LATCH_STATUS_LINE} The listed support-ref copies could not be safely reconciled with this branch:"
    echo
    echo '```'
    printf '%s\n' "${SSB_FILES}" | sed '/^$/d'
    echo '```'
    echo
    echo "Apply the editor's intended changes against the branch versions, then remove \`ai:needs-human\` before redispatching."
  } > "${GUARD_COMMENT_FILE}"
  gh issue comment "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" \
    --body-file "${GUARD_COMMENT_FILE}" 2>/dev/null || true
  if [ -n "${TG_BOT_SECRET:-}" ] && [ -n "${TG_ADMIN_CHAT_ID:-}" ]; then
    TG_MSG="$(printf '%s\n' \
      "🚨 CRITICAL: staged-support restore blocked implementation" \
      "repo: ${GITHUB_REPOSITORY}" \
      "issue: #${ISSUE_NUMBER}" \
      "paths: ${SSB_FILES}" \
      "run: ${RUN_URL}" \
      "" \
      "${SSB_TG_LATCH_LINE}" \
      "Reconcile the editor changes with the branch versions before redispatching.")"
    _ihgb_tg_send "${TG_MSG}" || \
      echo "::warning::Telegram alert send failed for staged-support rejection on issue #${ISSUE_NUMBER}"
  else
    echo "::warning::TG_BOT_SECRET or TG_ADMIN_CHAT_ID unset; staged-support rejection was not sent to Telegram."
  fi
  exit 1
fi

# Final-attempt remediation hand-off (#11288). The commit step writes
# scope_violation_blocked=remediation-no-cause-in-code when an auto-heal
# remediation's final automated attempt (body heading `## Final automated
# attempt`) staged no code. Such an attempt may correctly find no cause in
# code, so instead of the ai:scope-blocked park this branch:
#   a. runs the trust check in the trusted staged-support copy of
#      files_touched_scope_guard.py (--remediation-final-attempt-source) on the
#      issue snapshot the commit guard ruled on: pipeline author, unfenced
#      marker, exactly one same-repo source_issue=<n>;
#   b. reads the source issue: it must be an open issue (not a PR) labelled
#      ai:auto-heal-source;
#   c. labels the source auto-heal:human-review;
#   d. closes this remediation as not planned;
#   e. posts one comment on each issue (single raw attempts via the shim).
# It applies no ai:scope-blocked, sends no Telegram alert and posts no
# ai:guard-rejection:v1 marker. Any refusal or failure before the close logs
# IMPLEMENT_REMEDIATION_NO_CAUSE outcome=fallback_park and falls through to
# today's remediation-no-code park below, unchanged.
if [ "${SVB_REASON:-}" = "remediation-no-cause-in-code" ]; then
  no_cause_reason=""
  no_cause_source=""
  no_cause_helper_dir="${IMPLEMENT_STAGED_SUPPORT_RUN_DIR:-}"
  no_cause_helper="${no_cause_helper_dir}/files_touched_scope_guard.py"
  no_cause_body_file="${ISSUE_BODY_FILE:-}"
  no_cause_meta_file="${ISSUE_META_FILE:-}"
  if ! [[ "${ISSUE_NUMBER:-}" =~ ^[1-9][0-9]*$ ]]; then
    no_cause_reason="issue_number_invalid"
  elif [ -z "${no_cause_helper_dir}" ] || [ ! -f "${no_cause_helper}" ] || [ -L "${no_cause_helper}" ]; then
    no_cause_reason="helper_missing"
  elif [ -z "${no_cause_body_file}" ] || [ ! -f "${no_cause_body_file}" ] \
    || [ -z "${no_cause_meta_file}" ] || [ ! -f "${no_cause_meta_file}" ]; then
    no_cause_reason="issue_snapshot_missing"
  else
    no_cause_record=""
    if ! no_cause_record="$(PYTHONDONTWRITEBYTECODE=1 python3 -I -B "${no_cause_helper}" \
      --remediation-final-attempt-source \
      --issue-body-file "${no_cause_body_file}" \
      --issue-meta-file "${no_cause_meta_file}" \
      --pipeline-login "${IMPLEMENT_SCOPE_PIPELINE_LOGIN:-}" \
      --issue-number "${ISSUE_NUMBER}" 2>/dev/null)"; then
      no_cause_reason="helper_error"
    else
      no_cause_outcome="$(printf '%s' "${no_cause_record}" | jq -r '.outcome // ""' 2>/dev/null || true)"
      if [ "${no_cause_outcome}" = "act" ]; then
        no_cause_source="$(printf '%s' "${no_cause_record}" | jq -r '.source_issue // ""' 2>/dev/null || true)"
        if ! [[ "${no_cause_source}" =~ ^[1-9][0-9]{0,9}$ ]] || [ "${no_cause_source}" = "${ISSUE_NUMBER}" ]; then
          no_cause_source=""
          no_cause_reason="helper_error"
        fi
      elif [ -n "${no_cause_outcome}" ]; then
        no_cause_reason="$(printf '%s' "${no_cause_record}" | jq -r '.reason // ""' 2>/dev/null || true)"
        [[ "${no_cause_reason}" =~ ^[a-z_]+$ ]] || no_cause_reason="unknown"
      else
        no_cause_reason="helper_error"
      fi
    fi
  fi
  if [ -z "${no_cause_reason}" ]; then
    # Audited existing calls: this handler reads only the remediation issue's
    # labels, and the implement job's ISSUE_META_FILE snapshot covers only the
    # remediation issue. Nothing reads the source issue, so this one GET is
    # new; it runs only on this rare final-attempt path.
    no_cause_source_json=""
    if ! no_cause_source_json="$(guard_block_gh gh api "repos/${GITHUB_REPOSITORY}/issues/${no_cause_source}" 2>/dev/null)" \
      || ! printf '%s' "${no_cause_source_json}" | jq -e 'type == "object"' >/dev/null 2>&1; then
      no_cause_reason="source_read_failed"
    elif printf '%s' "${no_cause_source_json}" | jq -e '.pull_request != null' >/dev/null 2>&1; then
      no_cause_reason="source_is_pr"
    elif ! printf '%s' "${no_cause_source_json}" | jq -e '.state == "open"' >/dev/null 2>&1; then
      no_cause_reason="source_closed"
    elif ! printf '%s' "${no_cause_source_json}" | jq -e '[.labels[]? | (.name? // .)] | index("ai:auto-heal-source") != null' >/dev/null 2>&1; then
      no_cause_reason="source_not_auto_heal"
    fi
  fi
  # Whether the source already carried auto-heal:human-review before this run,
  # so a close-failure undo never removes a label this run did not add.
  no_cause_label_preexisting=false
  if [ -z "${no_cause_reason}" ] && printf '%s' "${no_cause_source_json:-}" \
    | jq -e '[.labels[]? | (.name? // .)] | index("auto-heal:human-review") != null' >/dev/null 2>&1; then
    no_cause_label_preexisting=true
  fi
  if [ -z "${no_cause_reason}" ]; then
    # edit_existing=false: a label the consumer already defined is never edited.
    if [ "${GUARD_BLOCK_GH_RETRY_READY}" = "true" ]; then
      guard_block_ensure_label 'auto-heal:human-review' 'fbca04' \
        'Auto-heal found no cause in code; human review needed' false || true
    else
      gh label create 'auto-heal:human-review' --repo "${GITHUB_REPOSITORY}" \
        --color 'fbca04' --description 'Auto-heal found no cause in code; human review needed' \
        2>/dev/null || true
    fi
    if ! guard_block_gh gh issue edit "${no_cause_source}" --repo "${GITHUB_REPOSITORY}" \
      --add-label 'auto-heal:human-review' >/dev/null 2>&1; then
      no_cause_reason="source_label_failed"
    fi
  fi
  if [ -z "${no_cause_reason}" ]; then
    guard_block_gh gh issue edit "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" \
      --remove-label 'ai:implementing' >/dev/null 2>&1 || true
    if ! guard_block_gh gh issue close "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" \
      --reason "not planned" >/dev/null 2>&1; then
      no_cause_reason="close_failed"
      # A close GitHub applied but whose response was lost must not undo the
      # hand-off: re-read the state once (this rare path only) and carry on
      # when the remediation is already closed as not planned. A close with
      # another reason (someone else's) or a failed read keeps close_failed.
      no_cause_state="$(guard_block_gh gh issue view "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" \
        --json state,stateReason -q '.state + ":" + (.stateReason // "")' 2>/dev/null || true)"
      [ "${no_cause_state}" != "CLOSED:NOT_PLANNED" ] || no_cause_reason=""
    fi
    if [ "${no_cause_reason}" = "close_failed" ]; then
      # Undo the source label this run added so the fallback park leaves the
      # source unchanged; a label the source already had is kept.
      if [ "${no_cause_label_preexisting}" != "true" ]; then
        guard_block_gh gh issue edit "${no_cause_source}" --repo "${GITHUB_REPOSITORY}" \
          --remove-label 'auto-heal:human-review' >/dev/null 2>&1 \
          || echo "::warning::Could not remove auto-heal:human-review from source issue #${no_cause_source} after the failed close of #${ISSUE_NUMBER}; the source stays labelled while this remediation parks."
      fi
    fi
  fi
  if [ -z "${no_cause_reason}" ]; then
    {
      echo "🔎 **Auto-heal found no cause in code; this alert needs human review.**"
      echo
      echo "Auto-heal remediation #${ISSUE_NUMBER} ended its final automated attempt without finding a cause in code, so nothing was committed and no pull request was opened. The remediation was closed as not planned, and this issue is now labelled \`auto-heal:human-review\`."
      echo
      echo "- Remediation: #${ISSUE_NUMBER}"
      echo "- Workflow run: ${RUN_URL}"
      echo
      echo "<!-- auto-heal-human-review:v1 source=${no_cause_source} remediation=${ISSUE_NUMBER} run=${GITHUB_RUN_ID:-} -->"
    } > "${GUARD_COMMENT_FILE}"
    gh issue comment "${no_cause_source}" --repo "${GITHUB_REPOSITORY}" \
      --body-file "${GUARD_COMMENT_FILE}" 2>/dev/null \
      || echo "::warning::Could not post the human-review hand-off comment on source issue #${no_cause_source}; its auto-heal:human-review label still carries the outcome."
    {
      echo "**No cause found in code on the final automated attempt; closed as not planned.**"
      echo
      echo "This was the final automated attempt for source issue #${no_cause_source}. The run staged only docs, tests, fragments or DB contracts, which is not a fix, so nothing was committed and no pull request was opened. Source issue #${no_cause_source} is now labelled \`auto-heal:human-review\` for a person to review."
      echo
      echo "- Source issue: #${no_cause_source}"
      echo "- Workflow run: ${RUN_URL}"
      echo
      echo "Staged paths (not committed):"
      echo
      echo '```'
      printf '%s\n' "${SVB_FILES:-}" | sed '/^$/d'
      echo '```'
    } > "${GUARD_COMMENT_FILE}"
    gh issue comment "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" \
      --body-file "${GUARD_COMMENT_FILE}" 2>/dev/null \
      || echo "::warning::Could not post the no-cause-in-code close comment on #${ISSUE_NUMBER}; the close and the source label still carry the outcome."
    echo "IMPLEMENT_REMEDIATION_NO_CAUSE outcome=handed_off issue=${ISSUE_NUMBER} source=${no_cause_source}"
    # Keep the job red so the push/PR steps stay skipped, like the scope branch.
    exit 1
  fi
  echo "IMPLEMENT_REMEDIATION_NO_CAUSE outcome=fallback_park reason=${no_cause_reason} issue=${ISSUE_NUMBER:-} source=${no_cause_source:-none}"
  SVB_REASON="remediation-no-code"
fi

# Identity-unavailable requeue (#12370). The automation-path grant records
# reason=identity_unavailable when the pre-editor pipeline-login read failed.
# That is a transient GitHub read error, not a scope decision (the approval
# hold preflight already treats it as an error), so it must not become the
# human-only ai:scope-blocked latch. The guard still fails closed: no path is
# granted, nothing is committed or pushed, and the job stays red. This branch
# only swaps the latch for a re-approval: ai:awaiting-approval goes back on,
# one comment asks for /approved, and no ai:guard-rejection:v1 marker or
# Telegram alert is sent. It qualifies only when the guard's own reason (the
# first SVB_ALLOWLIST line) AND the trusted pre-editor grant file both say
# identity_unavailable for this issue; anything else falls through to the
# park below, unchanged (e.g. workflow_edits_disabled with a failed login
# read keeps the latch, because the guard refused on the setting first).
if [ "${SVB_REASON:-}" = "automation-path" ] \
  && [ "${SVB_ALLOWLIST%%$'\n'*}" = "reason=identity_unavailable" ]; then
  identity_requeue_reason=""
  identity_grant_file="${AUTOMATION_PATH_GRANT_FILE:-${RUNTIME_DIR:-/nonexistent}/automation_path_grant.json}"
  if ! [[ "${ISSUE_NUMBER:-}" =~ ^[1-9][0-9]*$ ]]; then
    identity_requeue_reason="issue_number_invalid"
  elif [ ! -f "${identity_grant_file}" ] || [ -L "${identity_grant_file}" ]; then
    identity_requeue_reason="grant_missing"
  elif ! jq -e --argjson issue "${ISSUE_NUMBER}" '
      type == "object"
      and .reason == "identity_unavailable"
      and .trusted == false
      and .issue_number == $issue
      and (.paths | type) == "array"
      and (.paths | length) == 0
    ' "${identity_grant_file}" >/dev/null 2>&1; then
    identity_requeue_reason="grant_mismatch"
  fi
  if [ -n "${identity_requeue_reason}" ]; then
    echo "IMPLEMENT_GUARD_BLOCK outcome=fallback_park reason=${identity_requeue_reason} issue=${ISSUE_NUMBER:-}"
  else
    # Same label colour/description as implement.yml's "Restore awaiting
    # approval label on skipped implementation" step; that step does not run
    # after this handler fails, so the label is restored here.
    if [ "${GUARD_BLOCK_GH_RETRY_READY}" = "true" ]; then
      guard_block_ensure_label 'ai:awaiting-approval' 'fbca04' \
        'Awaiting human approval to implement' false || true
    else
      gh label create 'ai:awaiting-approval' --repo "${GITHUB_REPOSITORY}" \
        --color 'fbca04' --description 'Awaiting human approval to implement' \
        2>/dev/null || true
    fi
    identity_label_state=ok
    guard_block_gh gh issue edit "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" \
      --add-label 'ai:awaiting-approval' --remove-label 'ai:implementing' >/dev/null 2>&1 \
      || identity_label_state=failed
    if [ "${identity_label_state}" = "ok" ]; then
      identity_next_step="This issue is back in \`ai:awaiting-approval\`; reply \`/approved\` to retry."
    else
      identity_next_step="The label update failed: add \`ai:awaiting-approval\` back (and remove \`ai:implementing\`) before replying \`/approved\`."
    fi
    {
      echo "**Implementation stopped: the pipeline login could not be read, so automation paths were not granted.**"
      echo
      echo "- Reason: \`identity_unavailable\`"
      echo "- Workflow run: ${RUN_URL}"
      echo
      echo "The commit was **not** created and **not** pushed. This is a transient GitHub read failure, not a scope decision, so \`ai:scope-blocked\` was not applied."
      echo
      echo "${identity_next_step}"
      echo
      echo "Staged automation paths (not committed):"
      echo
      echo '```'
      printf '%s\n' "${SVB_FILES:-}" | sed '/^$/d'
      echo '```'
    } > "${GUARD_COMMENT_FILE}"
    # Single raw attempt: a retry could duplicate the comment.
    identity_comment_state=ok
    if ! gh issue comment "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" \
      --body-file "${GUARD_COMMENT_FILE}" 2>/dev/null; then
      identity_comment_state=failed
      identity_warn_tail="the ai:awaiting-approval label still carries the outcome."
      if [ "${identity_label_state}" != "ok" ]; then
        identity_warn_tail="the label update also failed; add ai:awaiting-approval back (and remove ai:implementing) by hand."
      fi
      echo "::warning::Could not post the identity_unavailable re-approval comment on #${ISSUE_NUMBER}; ${identity_warn_tail}"
    fi
    # Issue #10717: a person still has to reply /approved; record that step.
    guard_block_operator_step "approve-${ISSUE_NUMBER}" \
      "Automation-path guard on #${ISSUE_NUMBER}" \
      "Re-approve #${ISSUE_NUMBER} after a transient pipeline-login read failure" \
      "Reply /approved on #${ISSUE_NUMBER} to retry the implementation; the pipeline login could not be read, so no automation paths were granted." || true
    echo "IMPLEMENT_GUARD_BLOCK outcome=requeue_approval reason=identity_unavailable issue=${ISSUE_NUMBER} label=${identity_label_state} comment=${identity_comment_state}"
    # Keep the job red so the push/PR steps stay skipped, like the park.
    exit 1
  fi
fi

# Scope-block branch. When either scope guard (files_touched preflight /
# commit-time, or the post-commit ai:scope label verifier) latched
# scope_violation_blocked, handle it here with a distinct
# ai:scope-blocked label + scope-specific comment/alert, then exit.
# The destructive-deletion branch below is unchanged and runs only
# when this was not a scope block.
if [ -n "${SVB_REASON:-}" ]; then
  SCOPE_HEADER="🚨 **files_touched scope guard rejected this implementation run.**"
  SCOPE_COUNT_LABEL="Out-of-scope staged paths"
  SCOPE_DETAIL_HEADING="Staged paths outside the issue's \`files_touched\` allowlist:"
  SCOPE_ALLOWLIST_HEADING="Declared \`files_touched\` allowlist:"
  SCOPE_COMMIT_STATE="The commit was **not** created and **not** pushed."
  SCOPE_REDISPATCH_HINT="If these paths are legitimately in scope, add them to the issue's \`files_touched\` list (or rerun with \`ALLOW_OUT_OF_SCOPE_FILES=true\`) and remove \`ai:scope-blocked\`. **Note:** the orchestrator judge may still regenerate this task under a different issue number — the per-issue block does not cover judge-cycle regeneration."
  SCOPE_TG_TITLE="🚨 CRITICAL: files_touched scope guard blocked implementation"
  SCOPE_TG_COUNT_LABEL="out-of-scope paths"
  SCOPE_TG_TRAILER="The orchestrator judge may still regenerate this task under a different issue number."
  if [ "${SVB_REASON}" = "scope-lock-label" ]; then
    SCOPE_HEADER="🚨 **Issue scope-lock rejected this implementation run.**"
    SCOPE_COUNT_LABEL="Out-of-scope committed paths"
    SCOPE_DETAIL_HEADING="Committed paths outside the active \`ai:scope:<glob>\` label:"
    SCOPE_ALLOWLIST_HEADING="Active \`ai:scope:<glob>\` glob:"
    SCOPE_COMMIT_STATE="The out-of-scope commit was created locally, rolled back before push, and **not** pushed."
    SCOPE_REDISPATCH_HINT="If these paths are legitimately in scope, update or remove the issue's \`ai:scope:<glob>\` label, then remove \`ai:scope-blocked\` and redispatch. **Note:** the orchestrator judge may still regenerate this task under a different issue number — the per-issue block does not cover judge-cycle regeneration."
    SCOPE_TG_TITLE="🚨 CRITICAL: ai:scope label blocked implementation"
  elif [ "${SVB_REASON}" = "automation-path" ]; then
    SCOPE_HEADER="🚨 **Automation-path grant guard rejected this implementation run.**"
    SCOPE_COUNT_LABEL="Ungranted automation paths"
    SCOPE_DETAIL_HEADING="Staged automation paths without a trusted exact grant:"
    SCOPE_ALLOWLIST_HEADING="Granted automation paths (exact files_touched entries from a trusted author) and grant reason:"
    SCOPE_COMMIT_STATE="The commit was **not** created and **not** pushed."
    SCOPE_REDISPATCH_HINT="Automation paths (.github/, .claude/, scripts/, prompts/, workflow-templates/) require ALLOW_WORKFLOW_EDITS=true, an issue authored by the pipeline account or an OWNER/MEMBER/COLLABORATOR, and an exact files_touched entry for each path. ALLOW_OUT_OF_SCOPE_FILES and ENFORCE_FILES_TOUCHED cannot override this guard. After correcting the grant, remove \`ai:scope-blocked\` and redispatch."
    SCOPE_TG_TITLE="🚨 CRITICAL: automation-path grant guard blocked implementation"
  elif [ "${SVB_REASON}" = "remediation-no-code" ]; then
    # Auto-heal remediation no-code guard (scripts/implement_commit_changes.sh):
    # the issue asks for a code fix and the staged change set held only docs,
    # tests, fragments or DB contracts. No allowlist applies, so that block is
    # left out of the comment below.
    SCOPE_HEADER="🚨 **Auto-heal remediation guard rejected this implementation run: no code change.**"
    SCOPE_COUNT_LABEL="Staged paths (all docs, tests, fragments or DB contracts)"
    SCOPE_DETAIL_HEADING="This issue is an auto-heal remediation (its body carries the \`<!-- auto-heal-remediation:v1\` marker), so it needs a code change. Every staged path matched \`*.md\`, \`tests/\`, \`docs/\`, \`changelog.d/\`, \`agents.d/\` or \`db/contracts/\`:"
    SCOPE_ALLOWLIST_HEADING=""
    SCOPE_COMMIT_STATE="The commit was **not** created, **not** pushed, and no pull request was opened."
    SCOPE_REDISPATCH_HINT="A person needs to decide what happens next: if the alert needs a code fix, say in the issue which code to change, then remove \`ai:scope-blocked\` and redispatch; if the alert needs no code change, close this issue by hand. To turn this guard off for the repository, set the repo variable \`REMEDIATION_NO_CODE_GUARD_ENABLED=false\`."
    SCOPE_TG_TITLE="⚠️ Auto-heal remediation produced no code change; issue parked"
    SCOPE_TG_COUNT_LABEL="non-code staged paths"
    SCOPE_TG_TRAILER="The alert behind this remediation is not fixed. Decide in the issue whether it needs a code change."
  fi
  # Issue #10935: every scope reason drops ai:implementing, so removing
  # ai:scope-blocked leaves the issue with no phase label.
  SCOPE_PHASE_RESTORE_HINT="Removing \`ai:scope-blocked\` leaves this issue with no phase label. Add \`ai:awaiting-approval\` back before posting \`/approved\`. A trusted \`/approved\` on an issue with no phase label restores it automatically only when a trusted implementation plan is already on the issue."
  # Builds and posts the one rejection comment; its last line is the
  # ai:guard-rejection:v1 marker.
  scope_post_guard_comment() {
    {
      echo "${SCOPE_HEADER}"
      echo
      echo "- ${SCOPE_COUNT_LABEL}: **${SVB_COUNT}**"
      echo "- Workflow run: ${RUN_URL}"
      echo
      echo "${SCOPE_COMMIT_STATE} ${SCOPE_LATCH_STATUS_LINE}"
      echo
      echo "${SCOPE_DETAIL_HEADING}"
      echo
      echo '```'
      printf '%s\n' "${SVB_FILES}" | sed '/^$/d'
      echo '```'
      echo
      if [ -n "${SCOPE_ALLOWLIST_HEADING}" ]; then
        echo "${SCOPE_ALLOWLIST_HEADING}"
        echo
        echo '```'
        printf '%s\n' "${SVB_ALLOWLIST}" | sed '/^$/d'
        echo '```'
        echo
      fi
      echo "${SCOPE_REDISPATCH_HINT}"
      echo
      echo "${SCOPE_PHASE_RESTORE_HINT}"
      if [ "${SVB_REASON}" = "scope-lock-label" ]; then
        guard_rejection_marker scope-lock "${SVB_REASON}" "${SVB_FILES}" "${SVB_COUNT}" || true
      elif [ "${SVB_REASON}" = "out-of-scope" ]; then
        guard_rejection_marker scope "${SVB_REASON}" "${SVB_FILES}" "${SVB_COUNT}" || true
      elif [ "${SVB_REASON}" = "automation-path" ]; then
        guard_rejection_marker automation-path "${SVB_REASON}" "${SVB_FILES}" "${SVB_COUNT}" || true
      elif [ "${SVB_REASON}" = "remediation-no-code" ]; then
        # guard=scope with a reason other than out-of-scope: the unblock ledger
        # never offers override_guard for it, and the heal reporter reads this
        # reason to skip the heal dispatch (a deliberate park, not a defect).
        guard_rejection_marker scope "${SVB_REASON}" "${SVB_FILES}" "${SVB_COUNT}" || true
      fi
    } > "${GUARD_COMMENT_FILE}"
    # Single raw attempt (a retry could duplicate the comment); fail open as
    # before, but say so: for remediation-no-code a missing marker means the
    # heal reporter will not recognise the park and may dispatch a heal; for
    # the other reasons the unblock ledger will not see the rejection marker.
    local scope_post_fail_consequence="the unblock ledger will not see this rejection"
    [ "${SVB_REASON}" != "remediation-no-code" ] \
      || scope_post_fail_consequence="the heal reporter may dispatch a heal for this park"
    gh issue comment "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" \
      --body-file "${GUARD_COMMENT_FILE}" 2>/dev/null \
      || echo "::warning::Could not post the guard rejection comment (reason=${SVB_REASON}) on #${ISSUE_NUMBER}; without its marker ${scope_post_fail_consequence}."
  }
  # remediation-no-code: post the comment (with its reason=remediation-no-code
  # marker) BEFORE adding ai:scope-blocked. The label fires `issues: labeled`
  # into scripts/workflow_failure_heal_report.sh, which skips this deliberate
  # park only when it can already read that marker; labelling first let a
  # fast reporter read the comments before the marker existed and dispatch a
  # heal. The comment therefore cannot carry the label read-back below; the
  # read-back still logs ::error and reaches Telegram when the latch fails.
  SCOPE_COMMENT_POSTED_BEFORE_LABEL=false
  if [ "${SVB_REASON}" = "remediation-no-code" ]; then
    SCOPE_LATCH_STATUS_LINE="The workflow labels this issue \`ai:scope-blocked\` right after posting this comment; while the label is present, the \`Validate approval phase\` step refuses redispatches of issue #${ISSUE_NUMBER}. If the label is missing, reapply it before redispatch."
    scope_post_guard_comment
    SCOPE_COMMENT_POSTED_BEFORE_LABEL=true
  fi
  SCOPE_BLOCK_LABEL_DESCRIPTION='Implementation blocked: staged files fell outside files_touched scope; human review required'
  if [ "${GUARD_BLOCK_GH_RETRY_READY}" = "true" ]; then
    guard_block_ensure_label 'ai:scope-blocked' 'b60205' "${SCOPE_BLOCK_LABEL_DESCRIPTION}" true \
      || \
      echo "::warning::Could not ensure the ai:scope-blocked label exists on ${GITHUB_REPOSITORY} — the GH_PAT may lack issues:write. The follow-up read below reports whether the issue itself ended up latched."
  elif ! gh label create 'ai:scope-blocked' \
    --repo "${GITHUB_REPOSITORY}" \
    --color 'b60205' \
    --description "${SCOPE_BLOCK_LABEL_DESCRIPTION}" \
    2>/dev/null \
    && ! gh label edit 'ai:scope-blocked' \
    --repo "${GITHUB_REPOSITORY}" \
    --color 'b60205' \
    --description "${SCOPE_BLOCK_LABEL_DESCRIPTION}" \
    2>/dev/null; then
    echo "::warning::Could not ensure the ai:scope-blocked label exists on ${GITHUB_REPOSITORY} — the GH_PAT may lack issues:write. The follow-up read below reports whether the issue itself ended up latched."
  fi
  guard_block_gh gh issue edit "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" \
    --add-label 'ai:scope-blocked' \
    --remove-label 'ai:implementing' 2>/dev/null || \
  guard_block_gh gh issue edit "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" \
    --add-label 'ai:scope-blocked' || true
  SCOPE_LATCH_STATUS_LINE="The workflow attempted to label this issue \`ai:scope-blocked\`, but the follow-up label read failed. Future redispatch is **not confirmed blocked**; re-check the label manually before redispatch."
  SCOPE_TG_LATCH_LINE="Could not verify ai:scope-blocked latch: gh issue view failed after the write attempt, so redispatch refusal is unknown until a human rechecks the label."
  scope_latch_read_ok=false
  if [ "${GUARD_BLOCK_GH_RETRY_READY}" = "true" ]; then
    if scope_latched_labels="$(gh_retry gh issue view "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" --json labels -q '.labels[].name')"; then
      scope_latch_read_ok=true
    fi
  elif scope_latched_labels="$(gh issue view "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" --json labels -q '.labels[].name' 2>/dev/null)"; then
    scope_latch_read_ok=true
  fi
  if [ "${scope_latch_read_ok}" = true ]; then
    if grep -qxF 'ai:scope-blocked' <<< "${scope_latched_labels}"; then
      echo "Confirmed ai:scope-blocked is latched on #${ISSUE_NUMBER}; redispatch will be refused until a human removes it."
      SCOPE_LATCH_STATUS_LINE="This issue is confirmed labeled \`ai:scope-blocked\`; the \`Validate approval phase\` step will refuse future redispatches of issue #${ISSUE_NUMBER} until a human removes the label."
      SCOPE_TG_LATCH_LINE="Confirmed ai:scope-blocked latch: future redispatch of this exact issue ID will be refused until a human removes the label."
    else
      echo "::error::FAILED to latch ai:scope-blocked on #${ISSUE_NUMBER}; the redispatch block is NOT in effect. Apply it manually: (gh label edit ai:scope-blocked --repo ${GITHUB_REPOSITORY} --color b60205 --description 'Implementation blocked: staged files fell outside files_touched scope; human review required' || gh label create ai:scope-blocked --repo ${GITHUB_REPOSITORY} --color b60205 --description 'Implementation blocked: staged files fell outside files_touched scope; human review required') && gh issue edit ${ISSUE_NUMBER} --repo ${GITHUB_REPOSITORY} --add-label ai:scope-blocked"
      SCOPE_LATCH_STATUS_LINE="The workflow attempted to label this issue \`ai:scope-blocked\`, but the follow-up label read did **not** find it. Future redispatch is **not confirmed blocked**; reapply the label manually before redispatch."
      SCOPE_TG_LATCH_LINE="FAILED to confirm ai:scope-blocked latch: redispatch refusal is NOT in effect until a human reapplies and rechecks the label."
    fi
  else
    echo "::warning::Could not verify ai:scope-blocked on #${ISSUE_NUMBER}; gh issue view failed, so the latch state is unknown. Re-check manually: gh issue view ${ISSUE_NUMBER} --repo ${GITHUB_REPOSITORY} --json labels -q '.labels[].name'"
    SCOPE_LATCH_STATUS_LINE="The workflow attempted to label this issue \`ai:scope-blocked\`, but verification failed, so the latch state is unknown. Re-check the issue labels manually before assuming the \`Validate approval phase\` redispatch block is active."
    SCOPE_TG_LATCH_LINE="Could not verify ai:scope-blocked; the latch state is unknown and must be checked manually."
  fi
  if [ "${SCOPE_COMMENT_POSTED_BEFORE_LABEL}" != true ]; then
    scope_post_guard_comment
  fi
  if [ -n "${TG_BOT_SECRET:-}" ] && [ -n "${TG_ADMIN_CHAT_ID:-}" ]; then
    TG_MSG="$(printf '%s\n' \
      "${SCOPE_TG_TITLE}" \
      "repo: ${GITHUB_REPOSITORY}" \
      "issue: #${ISSUE_NUMBER}" \
      "${SCOPE_TG_COUNT_LABEL}: ${SVB_COUNT}" \
      "run: ${RUN_URL}" \
      "" \
      "${SCOPE_TG_LATCH_LINE}" \
      "${SCOPE_TG_TRAILER}")"
    _ihgb_tg_send "${TG_MSG}" || \
      echo "::warning::Telegram alert send failed for scope rejection on issue #${ISSUE_NUMBER}"
  else
    echo "::warning::TG_BOT_SECRET or TG_ADMIN_CHAT_ID unset; scope rejection was not sent to Telegram."
  fi
  # Issue #10717: the scope comment is posted and the latch is set; record
  # the human step on the operator-step tracker (fail-open).
  # The remediation-no-code branch has no out-of-scope paths: its step is
  # the decision its hint (SCOPE_REDISPATCH_HINT) asks for.
  GATE_OP_SOURCE="Scope guard on #${ISSUE_NUMBER}"
  GATE_OP_TITLE="Grant or approve the out-of-scope paths of #${ISSUE_NUMBER}"
  if [ "${SVB_REASON}" = "remediation-no-code" ]; then
    GATE_OP_SOURCE="Remediation no-code guard on #${ISSUE_NUMBER}"
    GATE_OP_TITLE="Decide whether #${ISSUE_NUMBER} needs a code change"
  fi
  guard_block_operator_step "approve-${ISSUE_NUMBER}" \
    "${GATE_OP_SOURCE}" \
    "${GATE_OP_TITLE}" \
    "${SCOPE_REDISPATCH_HINT}" || true
  # Preserve the non-zero exit — keep the job red and skip the
  # downstream push/PR steps, exactly like the destructive branch.
  exit 1
fi

REASON_HUMAN="${DCB_REASON}"
DCB_COUNT_LABEL="Staged deletions"
DCB_LIST_HEADING="Staged deletion list"
DCB_REDISPATCH_HINT="If these deletions are legitimate, set the repository variable \`ALLOW_WORKFLOW_EDITS=true\` (for canonical-source deletions) or \`ALLOW_BULK_DELETE=true\` (for threshold-triggered rejections) under Settings → Secrets and variables → Actions, then remove \`ai:destructive-blocked\` from the issue if it is present and redispatch. **Note:** the orchestrator judge may still regenerate this task under a different issue number — the per-issue block does not cover judge-cycle regeneration (see PRs #917/#931 for context)."
TG_COUNT_LINE="deletions: ${DCB_COUNT}"
case "${DCB_REASON}" in
  canonical-source)
    REASON_HUMAN="canonical workflow-source file deletion"
    ;;
  bulk-delete)
    if [ -n "${DCB_THRESHOLD_LABEL}" ] && [ -n "${DCB_EFFECTIVE_THRESHOLD}" ]; then
      REASON_HUMAN="bulk deletion exceeded ${DCB_THRESHOLD_LABEL}=${DCB_EFFECTIVE_THRESHOLD}"
    elif [ -n "${DCB_THRESHOLD_LABEL}" ]; then
      REASON_HUMAN="bulk deletion exceeded ${DCB_THRESHOLD_LABEL}"
    else
      REASON_HUMAN="bulk deletion exceeded BULK_DELETE_THRESHOLD"
    fi
    ;;
  unsafe-fetched-manifest)
    REASON_HUMAN="artifact-cleanup manifest contained unsafe path(s)"
    DCB_COUNT_LABEL="Unsafe manifest paths"
    DCB_LIST_HEADING="Unsafe manifest path list"
    DCB_REDISPATCH_HINT="The commit helper refused to process these manifest entries because they were not safe repo-relative cleanup paths. Inspect the runtime-fetched manifest producer or any tool that rewrote \`FETCHED_MANIFEST\`, then rerun after the manifest contains only safe relative paths. **Note:** the orchestrator judge may still regenerate this task under a different issue number — the per-issue block does not cover judge-cycle regeneration."
    TG_COUNT_LINE="unsafe_manifest_paths: ${DCB_COUNT}"
    ;;
esac

# Only the rejected bulk-delete list is eligible for an unblock override.
# Comments are informational; the Actions artifact is the provenance record.
if [ "${DCB_REASON}" = "bulk-delete" ] && [[ "${ISSUE_NUMBER}" =~ ^[1-9][0-9]*$ ]] \
  && [[ "${GITHUB_RUN_ID}" =~ ^[1-9][0-9]*$ ]] \
  && [[ "${GITHUB_RUN_ATTEMPT:-}" =~ ^[1-9][0-9]*$ ]]; then
  rejection_dir="${RUNTIME_DIR:-${RUNNER_TEMP:-/tmp}}/destructive_rejection"
  if mkdir -p "${rejection_dir}" && printf '%s\n' "${DCB_DELETIONS}" | jq -Rsc \
    --argjson issue "${ISSUE_NUMBER}" --argjson run "${GITHUB_RUN_ID}" \
    --argjson attempt "${GITHUB_RUN_ATTEMPT}" \
    '{schema:"destructive_rejection.v1", issue:$issue, run_id:$run, run_attempt:$attempt, reason:"bulk-delete", paths:(split("\n") | map(select(length > 0)))}' \
    > "${rejection_dir}/destructive_rejection.json" \
    && jq -e '.paths | length > 0' "${rejection_dir}/destructive_rejection.json" >/dev/null \
    && [ -n "${GITHUB_OUTPUT:-}" ] \
    && printf 'rejection_snapshot=true\n' >> "${GITHUB_OUTPUT}"; then
    rejection_pointer="<!-- ai:destructive-rejection:v1 item=${ISSUE_NUMBER} run=${GITHUB_RUN_ID} attempt=${GITHUB_RUN_ATTEMPT} -->"
  else
    echo "::warning::Could not record destructive rejection snapshot; override approval will remain blocked."
  fi
fi

# 1. Ensure the latch label exists. Color/description are
#    hardcoded to mirror scripts/label_helpers.sh and
#    .github/ai/label_contract.v1.json without sourcing them —
#    that helper may be gone after consumer-repo cleanup.
#    `gh label create` exits non-zero (and prints to stderr) when
#    the label already exists — the normal idempotent case — so
#    fall back to `gh label edit`; only a genuine double-failure
#    (e.g. the GH_PAT lacks issues:write) reaches the warning.
#    The old `2>/dev/null || true` swallowed exactly that failure;
#    the follow-up read in step (2b) confirms the issue-level latch
#    when GitHub accepts the verification read.
DESTRUCTIVE_BLOCK_LABEL_DESCRIPTION='Implementation blocked for mass/destructive deletions; this issue ID now waits for human review'
if [ "${GUARD_BLOCK_GH_RETRY_READY}" = "true" ]; then
  guard_block_ensure_label 'ai:destructive-blocked' 'b60205' "${DESTRUCTIVE_BLOCK_LABEL_DESCRIPTION}" true \
    || \
    echo "::warning::Could not ensure the ai:destructive-blocked label exists on ${GITHUB_REPOSITORY} — the GH_PAT may lack issues:write. The follow-up read below reports whether the issue itself ended up latched."
elif ! gh label create 'ai:destructive-blocked' \
  --repo "${GITHUB_REPOSITORY}" \
  --color 'b60205' \
  --description 'Implementation blocked for mass/destructive deletions; this issue ID now waits for human review' \
  2>/dev/null \
  && ! gh label edit 'ai:destructive-blocked' \
  --repo "${GITHUB_REPOSITORY}" \
  --color 'b60205' \
  --description 'Implementation blocked for mass/destructive deletions; this issue ID now waits for human review' \
  2>/dev/null; then
  echo "::warning::Could not ensure the ai:destructive-blocked label exists on ${GITHUB_REPOSITORY} — the GH_PAT may lack issues:write. The follow-up read below reports whether the issue itself ended up latched."
fi

# 2. Apply ai:destructive-blocked, clear ai:implementing so the
#    issue is visibly in a halt state rather than a transient
#    one. Best-effort — if gh is unavailable we still fire the
#    TG alert below.
guard_block_gh gh issue edit "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" \
  --add-label 'ai:destructive-blocked' \
  --remove-label 'ai:implementing' 2>/dev/null || \
guard_block_gh gh issue edit "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" \
  --add-label 'ai:destructive-blocked' || true

# 2b. Verify the latch actually engaged. The best-effort edits
#     above swallow their errors so the comment + TG alert still
#     fire, but a silent miss means the `Validate approval phase`
#     redispatch refusal never takes effect — the exact failure
#     seen on a consumer repo where the label was never created.
#     Read the post-write label set (a dedicated call: no earlier
#     step in this handler fetches it). A successful read can prove
#     the latch is present or missing; if the read itself fails,
#     warn that the state is unknown instead of falsely claiming
#     the label is absent. grep reads a here-string (not a
#     pipeline) so set -o pipefail cannot misfire on -q's early exit.
destructive_latch_read_ok=false
if [ "${GUARD_BLOCK_GH_RETRY_READY}" = "true" ]; then
  if latched_labels="$(gh_retry gh issue view "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" --json labels -q '.labels[].name')"; then
    destructive_latch_read_ok=true
  fi
elif latched_labels="$(gh issue view "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" --json labels -q '.labels[].name' 2>/dev/null)"; then
  destructive_latch_read_ok=true
fi
if [ "${destructive_latch_read_ok}" = true ]; then
  if grep -qxF 'ai:destructive-blocked' <<< "${latched_labels}"; then
    echo "Confirmed ai:destructive-blocked is latched on #${ISSUE_NUMBER}; redispatch will be refused until a human removes it."
  else
    echo "::error::FAILED to latch ai:destructive-blocked on #${ISSUE_NUMBER}; the redispatch block is NOT in effect. Apply it manually: (gh label edit ai:destructive-blocked --repo ${GITHUB_REPOSITORY} --color b60205 --description 'Implementation blocked for mass/destructive deletions; this issue ID now waits for human review' || gh label create ai:destructive-blocked --repo ${GITHUB_REPOSITORY} --color b60205 --description 'Implementation blocked for mass/destructive deletions; this issue ID now waits for human review') && gh issue edit ${ISSUE_NUMBER} --repo ${GITHUB_REPOSITORY} --add-label ai:destructive-blocked"
  fi
else
  echo "::warning::Could not verify ai:destructive-blocked on #${ISSUE_NUMBER}; gh issue view failed, so the latch state is unknown. Re-check manually: gh issue view ${ISSUE_NUMBER} --repo ${GITHUB_REPOSITORY} --json labels -q '.labels[].name'"
fi

# 3. Post a visible issue comment describing what was rejected
#    and what the operator needs to do. Embeds the deletion
#    list in a fenced block so humans can audit which files
#    the codex run tried to unlink.
{
  echo "🚨 **Destructive-commit guard rejected this implementation run.**"
  echo
  echo "- Reason: \`${DCB_REASON}\` (${REASON_HUMAN})"
  echo "- ${DCB_COUNT_LABEL}: **${DCB_COUNT}**"
  echo "- Workflow run: ${RUN_URL}"
  echo
  echo "The commit was **not** created and **not** pushed. The workflow attempted to apply \`ai:destructive-blocked\`; verify that the label is present before relying on the \`Validate approval phase\` redispatch block. Once present, future redispatches of issue #${ISSUE_NUMBER} will be refused until a human removes the label."
  echo
  echo "${DCB_LIST_HEADING}:"
  echo
  echo '```'
  printf '%s\n' "${DCB_DELETIONS}" | sed '/^$/d'
  echo '```'
  echo
  echo "${DCB_REDISPATCH_HINT}"
  if [ -n "${rejection_pointer:-}" ]; then
    echo
    echo "${rejection_pointer}"
  fi
  guard_rejection_marker destructive "${DCB_REASON}" "${DCB_DELETIONS}" "${DCB_COUNT}" || true
} > "${GUARD_COMMENT_FILE}"
gh issue comment "${ISSUE_NUMBER}" --repo "${GITHUB_REPOSITORY}" \
  --body-file "${GUARD_COMMENT_FILE}" 2>/dev/null || true

# 4. Fire a CRITICAL Telegram alert (inline — tg_helpers.sh may
#    have been removed by consumer-repo cleanup). Build the
#    message body via printf so every line stays within the
#    YAML block-scalar indentation level; curl's
#    --data-urlencode then transmits the embedded newlines.
if [ -n "${TG_BOT_SECRET:-}" ] && [ -n "${TG_ADMIN_CHAT_ID:-}" ]; then
  TG_MSG="$(printf '%s\n' \
    "🚨 CRITICAL: destructive-commit guard blocked implementation" \
    "repo: ${GITHUB_REPOSITORY}" \
    "issue: #${ISSUE_NUMBER}" \
    "reason: ${DCB_REASON} (${REASON_HUMAN})" \
    "${TG_COUNT_LINE}" \
    "run: ${RUN_URL}" \
    "" \
    "Issue is now ai:destructive-blocked. A human must review and remove the label before this exact issue ID can be redispatched. The orchestrator judge may still regenerate this task under a different issue number.")"
  _ihgb_tg_send "${TG_MSG}" || \
    echo "::warning::Telegram alert send failed for destructive-commit rejection on issue #${ISSUE_NUMBER}"
else
  echo "::warning::TG_BOT_SECRET or TG_ADMIN_CHAT_ID unset; destructive-commit rejection was not sent to Telegram."
fi

# Issue #10717: the destructive comment is posted and the latch is set;
# record the human step on the operator-step tracker (fail-open).
guard_block_operator_step "approve-${ISSUE_NUMBER}" \
  "Destructive guard on #${ISSUE_NUMBER}" \
  "Approve or reject the destructive change on #${ISSUE_NUMBER}" \
  "${DCB_REDISPATCH_HINT}" || true

# Preserve the non-zero exit from commit_changes — do NOT
# swallow the failure here. The job should still fail so
# operators see a red X in Actions UI, and so downstream
# steps (Push branch, Create PR) are skipped.
exit 1
