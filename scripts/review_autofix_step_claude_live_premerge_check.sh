#!/usr/bin/env bash
# shellcheck shell=bash
# Body of the "Pre-merge .claude live-copy check" step in
# .github/workflows/review_autofix.yml (issue #12257). The step sources this
# file in its own shell, so the step's if:, env: and continue-on-error: stay
# in the workflow; edit those there.
#
# A clean review of a PR whose head is held as review_mirror_commit (the
# review loop mirrored a template edit to its live `.claude/` copy, #12205)
# runs the post-merge auto-approve check (#10627) before the merge:
#   1. switch CLAUDE_LIVE_SYNC_AUTO_APPROVE_ENABLED (unset, empty or `true`),
#      AI_COMMENT_SIGNING_SECRET and a verified trusted checkout
#      (.codex-workflow-src at SCRIPT_REF); every script below runs from it,
#      never from the PR head;
#   2. `_claude_live_copy_premerge_hold check` must read held,
#      review_mirror_commit, mirror=true (every other PR stops here);
#   3. a signed record for this head already present: stop (one check per head);
#   4. the single-issue security pass `status` must be `clean`;
#   5. `sync_claude_live_copies.py premerge-auto-check` (mirrored paths only,
#      live == template on the head, no gate path, tripwires);
#   6. the isolated, credential-free AI review
#      (`claude_live_sync_auto_approve.py review`, under `env -i`);
#   7. `premerge-auto-record` builds the signed record (approve or hold plus
#      the reason), posted once as a PR comment;
#   8. the hold is evaluated again: mirror-release accepts the record as
#      via=auto_check (mirror_released_auto_check). "Enable auto-merge on PR"
#      re-evaluates the hold itself and continues the normal merge path.
# This step never merges. A missing prerequisite (steps 1, 4, 5 errors, no
# Docker, no Codex config) records nothing, so a later review run retries.
# Log: `CLAUDE_LIVE_SYNC_AUTO_APPROVE phase=premerge pr= head= outcome=approved|held|skipped reason=`.
set -euo pipefail

claude_live_premerge_log()
{
	echo "CLAUDE_LIVE_SYNC_AUTO_APPROVE phase=premerge pr=${clp_pr:-?} head=${clp_head:-?} outcome=$1 reason=$2" >&2
}

claude_live_premerge_cleanup()
{
	[ -z "${clp_git_dir:-}" ] || rm -rf -- "${clp_git_dir}"
	clp_git_dir=""
	[ -z "${clp_work:-}" ] || rm -rf -- "${clp_work}"
	clp_work=""
}

claude_live_premerge_check_main()
{
	local clp_switch clp_src clp_file clp_rc clp_out clp_outcome clp_reason clp_state clp_model clp_codex_home
	local clp_repo="${REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	clp_pr="${PR_NUMBER:-}"
	clp_head="${INITIAL_HEAD_SHA:-}"
	clp_git_dir=""
	clp_work=""

	clp_switch="$(printf '%s' "${CLAUDE_LIVE_SYNC_AUTO_APPROVE_ENABLED:-}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
	if [ -n "${clp_switch}" ] && [ "${clp_switch}" != "true" ]; then
		claude_live_premerge_log skipped disabled
		return 0
	fi
	if ! [[ "${clp_pr}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${clp_head}" =~ ^[0-9a-f]{40}$ ]] \
		|| ! [[ "${clp_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
		claude_live_premerge_log held invalid_input
		return 0
	fi
	if [ -z "${AI_COMMENT_SIGNING_SECRET:-}" ]; then
		claude_live_premerge_log held signing_secret_unset
		return 0
	fi
	clp_src="${GITHUB_WORKSPACE:-$PWD}/.codex-workflow-src"
	if ! [[ "${SCRIPT_REF:-}" =~ ^[0-9a-f]{40}$ ]] || [ "${REVIEW_SUPPORT_SOURCE_VERIFIED_SHA:-}" != "${SCRIPT_REF}" ] \
		|| [ -L "${clp_src}" ] \
		|| [ "$(env -u GIT_DIR -u GIT_WORK_TREE git -C "${clp_src}" rev-parse HEAD 2>/dev/null)" != "${SCRIPT_REF}" ]; then
		claude_live_premerge_log held trusted_checkout_unverified
		return 0
	fi
	for clp_file in scripts/claude_live_sync_auto_approve.py scripts/sync_claude_live_copies.py scripts/pr_checks_lib.sh \
		scripts/gh_helpers.sh scripts/comment_signature.py scripts/codex_isolated_exec.sh scripts/write_codex_config.sh \
		scripts/codex_model_catalog.json prompts/mode-claude-live-sync-review.txt; do
		if [ ! -f "${clp_src}/${clp_file}" ] || [ -L "${clp_src}/${clp_file}" ] || [ -L "$(dirname -- "${clp_src}/${clp_file}")" ]; then
			claude_live_premerge_log held trusted_checkout_unverified
			return 0
		fi
	done
	# shellcheck source=/dev/null
	source "${clp_src}/scripts/gh_helpers.sh" 2>/dev/null || true
	type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }
	# shellcheck source=/dev/null
	source "${clp_src}/scripts/pr_checks_lib.sh" 2>/dev/null || true
	if ! declare -F _claude_live_copy_premerge_hold >/dev/null 2>&1 || ! declare -F _claude_live_copy_auto_check_git >/dev/null 2>&1; then
		claude_live_premerge_log held hold_library_unavailable
		return 0
	fi

	# Step 2: only a head held as review_mirror_commit goes further.
	clp_rc=0
	_claude_live_copy_premerge_hold check "${clp_pr}" "${clp_head}" "${DEFAULT_BRANCH:-main}" || clp_rc=$?
	if [ "${clp_rc}" != "1" ] || [ "${CLAUDE_LIVE_COPY_HOLD_OUTCOME:-}" != "held" ] \
		|| [ "${CLAUDE_LIVE_COPY_HOLD_REASON:-}" != "review_mirror_commit" ] || [ "${CLAUDE_LIVE_COPY_HOLD_MIRROR:-false}" != "true" ]; then
		claude_live_premerge_log skipped "not_mirror_held hold=${CLAUDE_LIVE_COPY_HOLD_OUTCOME:-unknown}/${CLAUDE_LIVE_COPY_HOLD_REASON:-unknown}"
		return 0
	fi

	clp_work="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/claude-live-premerge.XXXXXX" 2>/dev/null)" || clp_work=""
	if [ -z "${clp_work}" ] || [ ! -d "${clp_work}" ]; then
		claude_live_premerge_log held workdir_unavailable
		return 0
	fi

	# Step 3: one check per head. The comments the release just read are
	# reused; a missing copy is read once here.
	if [ "${_CLAUDE_LIVE_COPY_MIRROR_COMMENTS_KEY:-}" = "${clp_pr}:${clp_head}" ] && [ -n "${_CLAUDE_LIVE_COPY_MIRROR_COMMENTS:-}" ]; then
		printf '%s' "${_CLAUDE_LIVE_COPY_MIRROR_COMMENTS}" > "${clp_work}/comments.json"
	elif ! clp_out="$(gh_retry gh api --paginate "repos/${clp_repo}/issues/${clp_pr}/comments?per_page=100" 2>/dev/null)" \
		|| ! jq -s 'add // []' <<< "${clp_out}" > "${clp_work}/comments.json" 2>/dev/null; then
		claude_live_premerge_log held comments_unavailable
		claude_live_premerge_cleanup
		return 0
	fi
	clp_out="$(PYTHONDONTWRITEBYTECODE=1 timeout 120 python3 -I -B "${clp_src}/scripts/sync_claude_live_copies.py" premerge-auto-find \
		--head "${clp_head}" --repository "${clp_repo}" --pr "${clp_pr}" --comments-file "${clp_work}/comments.json")" || clp_out=""
	clp_outcome="$(jq -r '.outcome // ""' <<< "${clp_out}" 2>/dev/null || true)"
	if [ "${clp_outcome}" = "found" ]; then
		claude_live_premerge_log held "already_checked verdicts=$(jq -r '(.verdicts // []) | join(",")' <<< "${clp_out}" 2>/dev/null || true)"
		claude_live_premerge_cleanup
		return 0
	elif [ "${clp_outcome}" != "none" ]; then
		claude_live_premerge_log held record_lookup_failed
		claude_live_premerge_cleanup
		return 0
	fi

	# Step 4: the security audit must be clean on this head.
	# Same read as review_rb_judge_security_pass.sh (status mode writes nothing).
	clp_out="$(GITHUB_OUTPUT="" bash "${SUPPORT_SCRIPTS_DIR:-${clp_src}/scripts}/review_single_issue_security_pass.sh" status 2>/dev/null || true)"
	clp_state="$(printf '%s\n' "${clp_out}" | sed -n 's/^SINGLE_ISSUE_SECURITY_PASS_STATE=//p' | tail -n 1)"
	if [ "${clp_state}" != "clean" ]; then
		claude_live_premerge_log held "security_pass_not_clean state=${clp_state:-unknown}"
		claude_live_premerge_cleanup
		return 0
	fi

	# Step 5: deterministic part.
	if ! _claude_live_copy_auto_check_git "${clp_pr}" "${clp_head}" "${CLAUDE_LIVE_COPY_HOLD_BASE:-${DEFAULT_BRANCH:-main}}"; then
		claude_live_premerge_log held fetch_failed
		claude_live_premerge_cleanup
		return 0
	fi
	clp_git_dir="${CLAUDE_LIVE_COPY_AUTO_GIT_DIR}"
	clp_out="$(env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE -u GIT_OBJECT_DIRECTORY -u GIT_COMMON_DIR PYTHONDONTWRITEBYTECODE=1 \
		timeout 300 python3 -I -B "${clp_src}/scripts/sync_claude_live_copies.py" premerge-auto-check \
		--git-dir "${clp_git_dir}" --base "${CLAUDE_LIVE_COPY_AUTO_BASE_SHA}" --head "${clp_head}" \
		--repository "${clp_repo}" --pr "${clp_pr}" --review-dir "${clp_work}/review")" || true
	clp_outcome="$(jq -r '.outcome // ""' <<< "${clp_out}" 2>/dev/null || true)"
	case "${clp_outcome}" in
		held)
			echo "Pre-merge .claude check: tripwire $(jq -r '.reason // ""' <<< "${clp_out}") on .claude/$(jq -r '.path // ""' <<< "${clp_out}")"
			;;
		review_pending)
			# Step 6: the isolated AI review. Codex runs in the credential-free
			# codex_isolated_exec.sh container (Docker), with a config written
			# into a private CODEX_HOME by the trusted write_codex_config.sh.
			clp_model="${CLAUDE_LIVE_SYNC_REVIEW_MODEL:-openai/gpt-6-sol}"
			[[ "${clp_model}" =~ ^[A-Za-z0-9/_.:-]+$ ]] || clp_model="openai/gpt-6-sol"
			clp_codex_home="${clp_work}/codex-home"
			if ! command -v docker >/dev/null 2>&1 || [ -z "${OPENROUTER_API_KEY:-}" ] \
				|| ! mkdir -p -m 0700 "${clp_codex_home}" \
				|| ! (cd "${clp_work}" && env -u GIT_DIR -u GIT_WORK_TREE bash "${clp_src}/scripts/write_codex_config.sh" \
					--model "${clp_model}" --reasoning high --web-search disabled \
					--catalog-path "${clp_src}/scripts/codex_model_catalog.json" \
					--project-path "${clp_work}/review/bundle" --config-path "${clp_codex_home}/config.toml" >/dev/null 2>&1) \
				|| [ ! -f "${clp_codex_home}/config.toml" ]; then
				claude_live_premerge_log held review_unavailable
				claude_live_premerge_cleanup
				return 0
			fi
			# No GitHub, signing or Telegram secret reaches the reviewer:
			# `env -i` keeps only this list, and run_review strips its own
			# secret list again.
			env -i PATH="${PATH}" HOME="${HOME:-/tmp}" RUNNER_TEMP="${RUNNER_TEMP:-/tmp}" TMPDIR="${TMPDIR:-/tmp}" \
				CODEX_HOME="${clp_codex_home}" OPENROUTER_API_KEY="${OPENROUTER_API_KEY:-}" CODEX_VERSION="${CODEX_VERSION:-}" \
				DOCKER_HOST="${DOCKER_HOST:-}" GITHUB_ACTIONS="${GITHUB_ACTIONS:-}" \
				CLAUDE_LIVE_SYNC_REVIEW_MODEL="${clp_model}" CLAUDE_LIVE_SYNC_REVIEW_TIMEOUT_SECS="${CLAUDE_LIVE_SYNC_REVIEW_TIMEOUT_SECS:-}" \
				PYTHONDONTWRITEBYTECODE=1 \
				python3 -I -B "${clp_src}/scripts/claude_live_sync_auto_approve.py" review --dir "${clp_work}/review" || true
			;;
		*)
			claude_live_premerge_log held "$(jq -r '.reason // "check_failed"' <<< "${clp_out}" 2>/dev/null || echo check_failed)"
			claude_live_premerge_cleanup
			return 0
			;;
	esac

	# Step 7: the signed record, posted once.
	clp_out="$(env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE -u GIT_OBJECT_DIRECTORY -u GIT_COMMON_DIR PYTHONDONTWRITEBYTECODE=1 \
		timeout 300 python3 -I -B "${clp_src}/scripts/sync_claude_live_copies.py" premerge-auto-record \
		--git-dir "${clp_git_dir}" --base "${CLAUDE_LIVE_COPY_AUTO_BASE_SHA}" --head "${clp_head}" \
		--repository "${clp_repo}" --pr "${clp_pr}" --review-dir "${clp_work}/review" --body-file "${clp_work}/record.md")" || true
	if [ "$(jq -r '.outcome // ""' <<< "${clp_out}" 2>/dev/null || true)" != "record" ] || [ ! -s "${clp_work}/record.md" ]; then
		claude_live_premerge_log held "$(jq -r '.reason // "record_failed"' <<< "${clp_out}" 2>/dev/null || echo record_failed)"
		claude_live_premerge_cleanup
		return 0
	fi
	clp_reason="$(jq -r '.reason // ""' <<< "${clp_out}")"
	[[ "${clp_reason}" =~ ^[a-z0-9_]{1,64}$ ]] || clp_reason="unparsed"
	if ! gh_retry gh api -X POST "repos/${clp_repo}/issues/${clp_pr}/comments" -f "body=$(cat "${clp_work}/record.md")" >/dev/null 2>&1; then
		claude_live_premerge_log held "record_post_failed verdict_reason=${clp_reason}"
		claude_live_premerge_cleanup
		return 0
	fi
	claude_live_premerge_cleanup

	# Step 8: evaluate the hold again; only mirror-release can clear it.
	_claude_live_copy_hold_cache_drop "${clp_pr}" "${clp_head}"
	clp_rc=0
	_claude_live_copy_premerge_hold check "${clp_pr}" "${clp_head}" "${DEFAULT_BRANCH:-main}" || clp_rc=$?
	if [ "${clp_rc}" = "0" ] && [ "${CLAUDE_LIVE_COPY_HOLD_REASON:-}" = "mirror_released_auto_check" ]; then
		claude_live_premerge_log approved mirror_released_auto_check
	elif [ "${clp_reason}" = "approved" ]; then
		# The approve record is posted; a later hold evaluation releases the head.
		claude_live_premerge_log held approve_posted_recheck_pending
	else
		claude_live_premerge_log held "${clp_reason}"
	fi
	return 0
}

claude_live_premerge_check_main || true
claude_live_premerge_cleanup || true
