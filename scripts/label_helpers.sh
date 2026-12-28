#!/usr/bin/env bash
# label_helpers.sh — idempotent AI label creation helpers.
# Source this file in workflow steps that apply ai:* labels.
#
# Usage:
#   source scripts/label_helpers.sh
#   ensure_label_exists "ai:review-blocked" "${REPOSITORY}"

# Hardcoded label catalog (mirrors .github/ai/label_contract.v1.json).
# Keeps the helper self-contained so it works even when the contract
# file is not present in the checked-out repo.
# shellcheck source=gh_helpers.sh
LABEL_HELPERS_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -f "${LABEL_HELPERS_SCRIPT_DIR}/gh_helpers.sh" ]; then
	# shellcheck disable=SC1091
	source "${LABEL_HELPERS_SCRIPT_DIR}/gh_helpers.sh"
fi
# Fallback if gh_helpers.sh not available
if ! type gh_retry >/dev/null 2>&1; then
	gh_retry() { "$@"; }
fi

declare -A _AI_LABEL_COLORS=(
	["ai:clarification"]="f9d0c4"
	["ai:planning"]="d4c5f9"
	["ai:awaiting-approval"]="fbca04"
	["ai:implementing"]="0052cc"
	["ai:validating"]="1d76db"
	["ai:validated"]="0e8a16"
	["ai:validation-failed"]="e11d48"
	["ai:validation-fixing"]="d93f0b"
	["ai:validation-recovery"]="e3a21a"
	["ai:security-pass"]="1d76db"
	["ai:security-pass-fixing"]="d93f0b"
	["ai:security-pass-failed"]="e11d48"
	["ai:clarify-failed"]="e11d48"
	["ai:reclarify-requeue"]="fbca04"
	["ai:clarify-respond-failed"]="e11d48"
	["ai:plan-failed"]="e11d48"
	["ai:implement-diagnose-failed"]="e11d48"
	["ai:review-autofix-failed"]="e11d48"
	["ai:validate-failed"]="e11d48"
	["ai:integration-judge-failed"]="e11d48"
	["ai:log-analysis-failed"]="e11d48"
	["ai:memory-maintenance-failed"]="e11d48"
	["ai:done"]="0e8a16"
	["ai:ready-to-merge"]="0e8a16"
	["ai:needs-human"]="e11d48"
	["ai:claude-capacity-wait"]="fbca04"
	["ai:blocked"]="b60205"
	["ai:waiting-on-dependency"]="fbca04"
	["ai:merged"]="5319e7"
	["ai:review-blocked"]="e11d48"
	["ai:resolver-escalated"]="b60205"
	["ai:harness-broken"]="e11d48"
	["ai:force-merge"]="fbca04"
	["ai:integration-backpressure"]="e3a21a"
	["ai:implementation-failed"]="e11d48"
	["ai:implement-fix-up"]="d4c5f9"
	["ai:destructive-blocked"]="b60205"
	["ai:scope-blocked"]="b60205"
	["ai:split-to-project"]="a2eeef"
	["ai:closed"]="6a737d"
	["ai:orchestrator-tracking"]="a2eeef"
	["ai:orchestrator-managed"]="bfdadc"
	["ai:orchestrator-validate-required"]="c5def5"
	["ai:comprehensive-test-pending"]="1d76db"
	["ai:needs-prompt-review"]="fbca04"
	["ai:review-skipped"]="c2e0c6"
	["ai:skip-activation-verify"]="c2e0c6"
	["ai:merge-queued"]="c5def5"
	["ai:merge-lease-wait"]="c5def5"
	["ai:final-ci-merge-pending"]="c5def5"
	["ai:retro"]="5319e7"
	["ai:plan-autopilot"]="5319e7"
	["ai:plan-decision"]="fbca04"
	["ai:security-audit"]="5319e7"
	["ai:security"]="0e8a16"
	["force-review"]="fbca04"
	["e2e-smoke-test"]="5319e7"
	["ai:check-triage"]="d876e3"
	["ai:check-triage-escalated"]="b60205"
	["ai:workflow-heal"]="d876e3"
	["ai:workflow-heal-escalated"]="b60205"
	["ai:alert-triage"]="c5def5"
	["ai:alert-self-fix"]="5319e7"
	["ai:operator-step"]="fbca04"
	["ai:provider-outage"]="b60205"
	["ai:scheduled-validation-failed"]="b60205"
	["ai:unblock-closed"]="5c5c5c"
	["ai:codex"]="0e8a16"
	["ai:engine-claude"]="d4c5f9"
	["ai:acceptance-unmet"]="fbca04"
	["ai:verify-pending"]="c5def5"
	["ai:stable-hotfix"]="d93f0b"
	["ai:audit-fix"]="0e8a16"
	["ai:owner-approval-required"]="b60205"
)

declare -A _AI_LABEL_DESCS=(
	["ai:clarification"]="AI clarification required before planning"
	["ai:planning"]="AI planning in progress"
	["ai:awaiting-approval"]="Awaiting human approval to implement"
	["ai:implementing"]="AI implementation in progress"
	["ai:validating"]="Runtime validation in progress (post-judge)"
	["ai:validated"]="Runtime validation passed - ready for release"
	["ai:validation-failed"]="Runtime validation failed - manual review needed"
	["ai:validation-fixing"]="Validation fix-up issues in pipeline"
	["ai:validation-recovery"]="Validation failed — judge re-evaluating before retry"
	["ai:security-pass"]="Project security pass in progress"
	["ai:security-pass-fixing"]="Security-pass fix-up issue in pipeline"
	["ai:security-pass-failed"]="Project security pass exhausted its fix-cycle budget"
	["ai:clarify-failed"]="Clarify workflow failed before producing a valid response"
	["ai:reclarify-requeue"]="Trusted /reclarify failed before routing; poller will retry after PAT budget recovers"
	["ai:clarify-respond-failed"]="Orchestrator clarify-respond workflow failed before posting an answer"
	["ai:plan-failed"]="Plan workflow failed before producing an approved implementation plan"
	["ai:implement-diagnose-failed"]="Implement diagnose workflow failed while generating fix-up guidance"
	["ai:review-autofix-failed"]="Review/autofix workflow failed before completing the review pass"
	["ai:validate-failed"]="Validate workflow failed before runtime validation could complete"
	["ai:integration-judge-failed"]="Integration judge workflow failed before returning a verdict"
	["ai:log-analysis-failed"]="Workflow log analysis failed before producing an analysis report"
	["ai:memory-maintenance-failed"]="AI memory maintenance workflow failed before completing maintenance"
	["ai:done"]="Implementation PR created"
	["ai:ready-to-merge"]="PR review complete and ready to merge"
	["ai:needs-human"]="Escalated for human intervention; autonomous stall recovery is paused"
	["ai:claude-capacity-wait"]="Claude pool at capacity; work is waiting for the hourly resume pass"
	["ai:blocked"]="Orchestrator auto-answer loop blocked pending human intervention"
	["ai:waiting-on-dependency"]="Waiting on a PR, issue or release dependency; the poller resumes it when the dependency lands"
	["ai:merged"]="Linked PR merged"
	["ai:review-blocked"]="PR review/autofix could not resolve all issues — needs human intervention"
	["ai:resolver-escalated"]="Integration conflict resolver hit the escape threshold; redispatch waits for a new PR head"
	["ai:harness-broken"]="Validation harness is broken and requires manual repair before automated validation can continue"
	["ai:force-merge"]="Operator override requested to merge despite normal automation gates"
	["ai:integration-backpressure"]="Integration automation is intentionally throttled due to downstream backpressure"
	["ai:implementation-failed"]="Implementation produced no changes despite an approved plan — will be re-issued"
	["ai:implement-fix-up"]="Implement-phase post-Codex fix-up issue"
	["ai:destructive-blocked"]="Implementation blocked for mass/destructive deletions; this issue ID now waits for human review"
	["ai:scope-blocked"]="Implementation blocked: staged files fell outside files_touched scope; human review required"
	["ai:split-to-project"]="Plan too large for one grant; handed to an orchestrator project, closed when the project completes"
	["ai:closed"]="Linked PR closed without merge"
	["ai:orchestrator-tracking"]="Orchestrator project tracking issue"
	["ai:orchestrator-managed"]="Issue is managed by the AI orchestrator"
	["ai:orchestrator-validate-required"]="Orchestrator issue requires validate phase before completion"
	["ai:comprehensive-test-pending"]="Pending comprehensive release callback dispatch."
	["ai:needs-prompt-review"]="Validation prompt self-heal PR awaiting manual review"
	["ai:review-skipped"]="Reviewer panel + editor cycle skipped by deterministic gate (doc-only or under size threshold)"
	["ai:skip-activation-verify"]="Activation verification skips this merged PR (no verdict, no fix issue)"
	["ai:merge-queued"]="Review queued behind an older open PR that edits the same files (merge train)"
	["ai:merge-lease-wait"]="Approved; waits for the merge lease on its base before updating or merging (merge lease)"
	["ai:final-ci-merge-pending"]="Approved; the poll tick enables auto-merge when this head's final CI run passes"
	["ai:retro"]="Stable tracker issue for weekly workflow retrospectives"
	["ai:plan-autopilot"]="Stable status issue for the plan autopilot"
	["ai:plan-decision"]="Plan the autopilot cannot refresh without a decision"
	["ai:security-audit"]="Stable tracker issue for periodic default-branch security audits"
	["ai:security"]="Follow-up issue opened by the periodic security audit workflow"
	["force-review"]="Force a full review_autofix cycle, bypassing the deterministic pre-review skip"
	["e2e-smoke-test"]="E2E smoke test PR — review_autofix skips auto-merge"
	["ai:check-triage"]="Issue auto-filed from a failing PR check by check-failure triage"
	["ai:check-triage-escalated"]="Check-failure auto-fix chain hit the lineage cap; needs human attention"
	["ai:workflow-heal"]="Issue auto-filed from an escalated workflow failure by workflow failure heal"
	["ai:workflow-heal-escalated"]="Workflow failure heal chain hit the lineage cap; needs human attention"
	["ai:alert-triage"]="Issue filed by hourly alert triage for a captured workflow alert"
	["ai:alert-self-fix"]="Pull request opened by alert self-fix for a pipeline-blocking alert"
	["ai:operator-step"]="Steps only a person can take; the pipeline continues and gated work stays off until they are done"
	["ai:provider-outage"]="Model provider outage tracker (automation); the review sweep resumes and closes it on recovery"
	["ai:scheduled-validation-failed"]="Weekly scheduled validation of the default branch is failing; closes when a later run passes"
	["ai:unblock-closed"]="Closed by the unblock judge after every verdict was spent; a closed project is marked abandoned"
	["ai:codex"]="Per-issue switch: implement this standalone issue with the Codex pipeline instead of Claude"
	["ai:engine-claude"]="Run every model role of this work on Claude (Opus 5.5, high effort); ai:codex wins when both are set"
	["ai:acceptance-unmet"]="The PR does not yet meet its plan's done-check"
	["ai:verify-pending"]="Merged; waiting for the check after merge"
	["ai:stable-hotfix"]="Alert self-fix cherry-pick of a merged main fix onto stable (fleet outage)"
	["ai:audit-fix"]="Fix issue filed by the daily issue/PR audit"
	["ai:owner-approval-required"]="Only the owner's own /approved starts implementation; automation never approves this plan"
)

_AI_PHASE_LABELS='["ai:done","ai:implementing","ai:awaiting-approval","ai:planning","ai:clarification","ai:validating","ai:validated","ai:validation-failed","ai:validation-fixing","ai:validation-recovery","ai:security-pass","ai:security-pass-fixing","ai:security-pass-failed","ai:ready-to-merge","ai:needs-human","ai:blocked","ai:waiting-on-dependency","ai:review-blocked","ai:implementation-failed","ai:merged","ai:closed"]'

# Process-local cache of labels confirmed to exist, keyed "<repo>|<label>".
# Holds only confirmed outcomes (create succeeded, or GitHub said the label
# already exists); failures are never cached. Guarded so re-sourcing keeps
# the existing cache. Subshells ($(...), pipelines) get a copy that is
# discarded, so they may repeat one create; that is acceptable.
if [[ "$(declare -p _AI_LABEL_ENSURED_CACHE 2>/dev/null)" != "declare -A"* ]]; then
	declare -gA _AI_LABEL_ENSURED_CACHE=()
fi

# ensure_label_exists <label_name> [repo]
#
# Creates the label if it does not already exist.  Idempotent — safe to
# call multiple times.  Uses hardcoded catalog above; falls back to
# sensible defaults for unknown labels.
#
# $1  — label name  (required)
# $2  — repo slug   (optional; defaults to GITHUB_REPOSITORY)
ensure_label_exists() {
	local label_name="${1:?ensure_label_exists: label_name required}"
	local repo="${2:-${GITHUB_REPOSITORY:-}}"
	local color="${_AI_LABEL_COLORS["${label_name}"]:-1d76db}"
	local description="${_AI_LABEL_DESCS["${label_name}"]:-AI workflow label}"

	if [ -z "${repo}" ]; then
		echo "ensure_label_exists: repo required (pass as \$2 or set GITHUB_REPOSITORY)" >&2
		return 1
	fi

	local _label_cache_key="${repo}|${label_name}"
	if [ -n "${_AI_LABEL_ENSURED_CACHE["${_label_cache_key}"]+x}" ]; then
		echo "::debug::ensure_label_exists: label '${label_name}' already ensured in this process for '${repo}', skipping API call." >&2
		return 0
	fi

	local _label_err_file
	_label_err_file="$(mktemp 2>/dev/null || echo '/dev/null')"

	if gh_retry gh label create "${label_name}" \
		--repo "${repo}" \
		--color "${color}" \
		--description "${description}" \
		>/dev/null 2>"${_label_err_file}"; then
		[ "${_label_err_file}" = "/dev/null" ] || rm -f "${_label_err_file}"
		_AI_LABEL_ENSURED_CACHE["${_label_cache_key}"]=1
		return 0
	fi

	local _label_err=""
	_label_err="$(cat "${_label_err_file}" 2>/dev/null || true)"
	[ "${_label_err_file}" = "/dev/null" ] || rm -f "${_label_err_file}"

	if printf '%s' "${_label_err}" | grep -Eiq 'already[ _-]*exists|already_exists'; then
		_AI_LABEL_ENSURED_CACHE["${_label_cache_key}"]=1
		echo "::debug::ensure_label_exists: label already exists, skipping '${label_name}'." >&2
		return 0
	fi

	echo "::warning::ensure_label_exists: failed to create label '${label_name}' in repo '${repo}': ${_label_err}" >&2
	return 1
}

# set_issue_phase_label_resilient <issue_number> <target_label> [repo]
#
# Always returns 0. Callers that need to know whether the label landed read
# SET_ISSUE_PHASE_LABEL_RESILIENT_OUTCOME afterwards (issue #7099):
# `applied` (the target POST, or the POST fallback, succeeded), `failed` (the
# POST failed) or `skipped` (missing arguments / repo). The helper only POSTs
# the target and DELETEs stale phase labels; it never PUTs the full set.
set_issue_phase_label_resilient() {
	SET_ISSUE_PHASE_LABEL_RESILIENT_OUTCOME=""
	local issue_number="${1:-}"
	local target_label="${2:-}"
	local repo="${3:-${GITHUB_REPOSITORY:-}}"

	if [ -z "${issue_number}" ] || [ -z "${target_label}" ]; then
		echo "::warning::set_issue_phase_label_resilient: issue_number and target_label are required; skipping." >&2
		SET_ISSUE_PHASE_LABEL_RESILIENT_OUTCOME="skipped"
		return 0
	fi
	if [ -z "${repo}" ]; then
		echo "::warning::set_issue_phase_label_resilient: repo required for issue #${issue_number}; skipping." >&2
		SET_ISSUE_PHASE_LABEL_RESILIENT_OUTCOME="skipped"
		return 0
	fi

	ensure_label_exists "${target_label}" "${repo}" || true

	local _cur=""
	if ! _cur="$(gh_retry gh api --paginate "repos/${repo}/issues/${issue_number}/labels" \
		--jq '[.[].name]' 2>/dev/null | jq -cs 'add // []')"; then
		echo "::warning::set_issue_phase_label_resilient: GET labels failed for #${issue_number} — falling back to POST add." >&2
		if GH_RETRY_IDEMPOTENT=true gh_retry gh api -X POST "repos/${repo}/issues/${issue_number}/labels" \
			-f "labels[]=${target_label}" >/dev/null 2>&1; then
			SET_ISSUE_PHASE_LABEL_RESILIENT_OUTCOME="applied"
		else
			SET_ISSUE_PHASE_LABEL_RESILIENT_OUTCOME="failed"
			echo "::warning::set_issue_phase_label_resilient: POST fallback also failed for #${issue_number}." >&2
		fi
		return 0
	fi

	_cur="${_cur:-[]}"
	# BUG-001: this helper used to PUT the whole computed label set
	# ((current - phase labels) + target). Any label added between the GET
	# above and that PUT (ai:orchestrator-managed, force-review,
	# ai:needs-human, ai:merge-queued, ...) was silently removed by the stale
	# replacement payload. The swap is now additive: POST the target first, so
	# the issue is never without a phase label, then DELETE each stale phase
	# label from the GET snapshot one at a time. Non-phase labels are never
	# touched. API cost: 1 GET + 1 POST + one DELETE per stale phase label
	# (usually 1), instead of 1 GET + 1 PUT. A phase label added concurrently
	# between the GET and the DELETEs can remain; the existing label repair
	# (scripts/ai_labels.py repair-labels / reconcile_managed_issue_labels)
	# reconciles it.
	local _stale=""
	if ! _stale="$(printf '%s' "${_cur}" | jq -c --argjson p "${_AI_PHASE_LABELS}" --arg t "${target_label}" \
		'[.[] | select(. as $l | $p | index($l) != null) | select(. != $t)] | unique' 2>/dev/null)"; then
		echo "::warning::set_issue_phase_label_resilient: failed to compute new labels for #${issue_number} — falling back to POST add." >&2
		if GH_RETRY_IDEMPOTENT=true gh_retry gh api -X POST "repos/${repo}/issues/${issue_number}/labels" \
			-f "labels[]=${target_label}" >/dev/null 2>&1; then
			SET_ISSUE_PHASE_LABEL_RESILIENT_OUTCOME="applied"
		else
			SET_ISSUE_PHASE_LABEL_RESILIENT_OUTCOME="failed"
			echo "::warning::set_issue_phase_label_resilient: POST fallback also failed for #${issue_number}." >&2
		fi
		return 0
	fi

	if ! GH_RETRY_IDEMPOTENT=true gh_retry gh api -X POST "repos/${repo}/issues/${issue_number}/labels" \
		-f "labels[]=${target_label}" >/dev/null 2>&1; then
		SET_ISSUE_PHASE_LABEL_RESILIENT_OUTCOME="failed"
		echo "::warning::set_issue_phase_label_resilient: POST add failed for #${issue_number}." >&2
		return 0
	fi
	SET_ISSUE_PHASE_LABEL_RESILIENT_OUTCOME="applied"

	local _stale_name="" _stale_enc="" _del_err=""
	while IFS= read -r _stale_name; do
		[ -n "${_stale_name}" ] || continue
		if ! _stale_enc="$(jq -rn --arg l "${_stale_name}" '$l|@uri' 2>/dev/null)" || [ -z "${_stale_enc}" ]; then
			echo "::warning::set_issue_phase_label_resilient: could not remove stale phase label '${_stale_name}' from #${issue_number}." >&2
			continue
		fi
		if _del_err="$(GH_RETRY_IDEMPOTENT=true gh_retry gh api -X DELETE \
			"repos/${repo}/issues/${issue_number}/labels/${_stale_enc}" </dev/null 2>&1 >/dev/null)"; then
			continue
		fi
		# A 404 means the label is already gone (removed concurrently).
		if printf '%s' "${_del_err}" | grep -qiE 'HTTP 404|Not Found'; then
			continue
		fi
		local _del_first=""
		# gh_retry prints its retry notices first and gh's own error last.
		_del_first="$(printf '%s\n' "${_del_err}" | tr -d '\r' | awk 'NF { l = $0 } END { print substr(l, 1, 200) }')"
		echo "::warning::set_issue_phase_label_resilient: could not remove stale phase label '${_stale_name}' from #${issue_number}: ${_del_first//::/: :}" >&2
	done < <(printf '%s' "${_stale}" | jq -r '.[]' 2>/dev/null || true)
	return 0
}

# gate_operator_step_upsert <repo> <key> <source> <title> <instructions>
#
# Issue #10717 (issue/PR audit plan, Phase 5c): a safety gate (scope guard,
# destructive guard, plan hold) or a manual-merge stop records the one human
# step it waits on as an entry on the repository's `ai:operator-step` tracker,
# through `operator_step_issue.py upsert`. The daily observable tick
# (`operator_step_issue.py tick --observable`, rule `item_resolved`) ticks the
# entry once the item is closed or has lost its gate labels.
#
# - Kill switch GATE_OPERATOR_STEP_ENABLED (default `true`, read here so an
#   older workflow without the env line keeps working): only `false` (any
#   case) disables, with no API call.
# - <key> must match ^(approve|merge)-[1-9][0-9]{0,9}$; <repo> OWNER/REPO.
# - The writer is taken only from the directory this file was loaded from,
#   then SUPPORT_SCRIPTS_DIR (regular, non-symlink file). It never looks in
#   the current directory's scripts/: callers load this file from a trusted
#   support directory, never from an agent-written checkout.
# - Title is cleaned and capped at 120 characters, instructions at 1000:
#   HTML comment markers removed, control characters turned into spaces,
#   leading `/` stripped, `@` mentions defused with a word joiner.
# - The writer runs without the comment-signing env, so the entry is written
#   by the GH_PAT login that upsert dedupes on.
# - Fail-open: always returns 0 and never prints to stdout. One log line per
#   call on stderr:
#   GATE_OPERATOR_STEP key=<key|invalid> outcome=written|unchanged|disabled|failed [reason=...]
#   (writer exit 3 with `posted: true` logs outcome=written reason=tracker_recheck_failed)
#
# GitHub API budget (§14): one `gh api user`, one tracker listing, one
# paginated comment read and at most one comment post (none when the newest
# entry for the key already has the same content), plus the label/tracker
# creation the first time only. Callers invoke it after their own duplicate
# checks, so a re-evaluated hold adds no calls.
gate_operator_step_upsert() {
	local gos_repo="${1:-}" gos_key="${2:-}" gos_source="${3:-}" gos_title="${4:-}" gos_instructions="${5:-}"
	local gos_enabled="${GATE_OPERATOR_STEP_ENABLED:-true}"
	local gos_key_token="invalid"
	if [[ "${gos_key}" =~ ^(approve|merge)-[1-9][0-9]{0,9}$ ]]; then
		gos_key_token="${gos_key}"
	fi
	if [ "${gos_enabled,,}" = "false" ]; then
		echo "GATE_OPERATOR_STEP key=${gos_key_token} outcome=disabled" >&2
		return 0
	fi
	if [ "${gos_key_token}" = "invalid" ] || ! [[ "${gos_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
		echo "GATE_OPERATOR_STEP key=${gos_key_token} outcome=failed reason=invalid_args" >&2
		return 0
	fi

	local gos_helper="" gos_dir=""
	for gos_dir in "${LABEL_HELPERS_SCRIPT_DIR:-}" "${SUPPORT_SCRIPTS_DIR:-}"; do
		[ -n "${gos_dir}" ] || continue
		if [ -f "${gos_dir}/operator_step_issue.py" ] && [ ! -L "${gos_dir}/operator_step_issue.py" ]; then
			gos_helper="${gos_dir}/operator_step_issue.py"
			break
		fi
	done
	if [ -z "${gos_helper}" ]; then
		echo "::warning::GATE_OPERATOR_STEP operator_step_issue.py is not staged next to label_helpers.sh or in SUPPORT_SCRIPTS_DIR; operator step ${gos_key} was not recorded." >&2
		echo "GATE_OPERATOR_STEP key=${gos_key} outcome=failed reason=helper_missing" >&2
		return 0
	fi

	local gos_steps_file="" gos_result_file=""
	if ! gos_steps_file="$(mktemp "${RUNNER_TEMP:-/tmp}/gate-operator-step-XXXXXX" 2>/dev/null)" \
		|| ! gos_result_file="$(mktemp "${RUNNER_TEMP:-/tmp}/gate-operator-step-XXXXXX" 2>/dev/null)"; then
		[ -z "${gos_steps_file}" ] || rm -f "${gos_steps_file}"
		echo "GATE_OPERATOR_STEP key=${gos_key} outcome=failed reason=mktemp_failed" >&2
		return 0
	fi
	# shellcheck disable=SC2016 # jq program, not a shell expansion.
	if ! jq -n --arg title "${gos_title}" --arg instructions "${gos_instructions}" '
		def gos_clean($limit):
			until((test("<!--|-->") | not); gsub("<!--"; "") | gsub("-->"; ""))
			| gsub("[\\x00-\\x1f\\x7f]"; " ")
			| sub("^[/ ]+"; "")
			| gsub("@"; "@\u2060")
			| .[0:$limit]
			| sub("\\s+$"; "");
		[{title: ($title | gos_clean(120)), instructions: ($instructions | gos_clean(1000))}]
		| if (.[0].title | length) == 0 then .[0].title = "Operator step" else . end
	' > "${gos_steps_file}" 2>/dev/null; then
		rm -f "${gos_steps_file}" "${gos_result_file}"
		echo "GATE_OPERATOR_STEP key=${gos_key} outcome=failed reason=steps_build_failed" >&2
		return 0
	fi

	local gos_rc=0
	env -u AI_COMMENT_SIGNING_SECRET -u AI_COMMENT_JOB_TOKEN \
		timeout 120 python3 -I -B "${gos_helper}" upsert \
		--repo "${gos_repo}" \
		--key "${gos_key}" \
		--source "${gos_source}" \
		--steps-file "${gos_steps_file}" > "${gos_result_file}" </dev/null || gos_rc=$?
	if [ "${gos_rc}" -eq 0 ]; then
		local gos_posted=""
		gos_posted="$(jq -r 'if type == "object" and has("posted") then (.posted | tostring) else "" end' "${gos_result_file}" 2>/dev/null || true)"
		rm -f "${gos_steps_file}" "${gos_result_file}"
		if [ "${gos_posted}" = "false" ]; then
			echo "GATE_OPERATOR_STEP key=${gos_key} outcome=unchanged" >&2
		else
			echo "GATE_OPERATOR_STEP key=${gos_key} outcome=written" >&2
		fi
		return 0
	fi
	local gos_error="" gos_rc_posted=""
	gos_error="$(grep -m 1 '[^[:space:]]' "${gos_result_file}" 2>/dev/null | tr -d '\000-\037\177' | cut -c1-200 || true)"
	if [ "${gos_rc}" -eq 3 ]; then
		# Exit 3: the entry was posted, only the open-tracker re-check after
		# the post (or its reopen) failed; the write itself landed.
		gos_rc_posted="$(jq -r 'if type == "object" and .posted == true then "true" else "" end' "${gos_result_file}" 2>/dev/null || true)"
	fi
	rm -f "${gos_steps_file}" "${gos_result_file}"
	if [ "${gos_rc_posted}" = "true" ]; then
		echo "::warning::GATE_OPERATOR_STEP ${gos_key} was posted, but the tracker re-check after the post failed: ${gos_error:-no output}" >&2
		echo "GATE_OPERATOR_STEP key=${gos_key} outcome=written reason=tracker_recheck_failed" >&2
		return 0
	fi
	echo "::warning::GATE_OPERATOR_STEP upsert failed for ${gos_key} (rc=${gos_rc}): ${gos_error:-no output}" >&2
	echo "GATE_OPERATOR_STEP key=${gos_key} outcome=failed reason=upsert_rc_${gos_rc}" >&2
	return 0
}
