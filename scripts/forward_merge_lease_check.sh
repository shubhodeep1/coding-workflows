#!/usr/bin/env bash
# Merge-lease check for the stable -> main forward-merge (issue #11027).
#
# Sourced by the "Check merge lease before direct push" step of
# .github/workflows/forward-merge-stable-to-main.yml. Not a manual script:
# nothing here runs when the file is executed directly.
#
# Why: the forward-merge pushed its merge commit straight to `main` and ignored
# the merge lease. On 2026-12-09 PR #11017 merged into `stable` at 18:58 and
# the forward-merge pushed 8a1bfb94 to `main` at 19:01. It changed
# .github/workflows/implement.yml, which the lease holder PR #10867 also
# changes, so #10867's base-freshness gate updated it from `main` again after
# its full final CI had gone green (19:48), and about 10 PRs queued behind the
# lease waited another full final-CI run.
#
# Now, when a live lease holder on `main` changes a file the forward-merge
# would change, the direct push is skipped and the existing fallback PR path
# (`merge_status=push_rejected`) opens or reuses an `auto/forward-merge-stable-*`
# PR. That head prefix already gets lease priority
# (MERGE_LEASE_PRIORITY_HEAD_PREFIXES, #9814), so it merges right after the
# holder.
#
# Rules:
#   - FORWARD_MERGE_LEASE_AWARE (default `true`): any value other than
#     true/1/yes/on gives outcome `disabled` and today's direct push, with no
#     API call.
#   - MERGE_LEASE_ENABLED off (the lease switch, _merge_lease_enabled) also
#     gives `disabled` and a direct push with no API call.
#   - The lease is only read (scripts/pr_checks_lib.sh _merge_lease_read: at
#     most 2 REST reads through gh_retry), never written.
#   - A lease read failure, or a missing library, gives outcome `read_failed`
#     and a direct push (fail open, today's behaviour).
#   - The changed-file list is local (git merge-tree, no API call). When it
#     cannot be worked out it is `*`, which overlaps every holder (the lease's
#     own rule for an unknown file list).
#
# One line per run:
#   FORWARD_MERGE_LEASE_CHECK outcome=push_direct|deferred_to_pr|read_failed|disabled holders=<n> overlap=<n> stable=<tip12>

# forward_merge_lease_aware: 0 when the switch is on (default), 1 otherwise.
forward_merge_lease_aware()
{
	case "$(printf '%s' "${FORWARD_MERGE_LEASE_AWARE:-true}" | tr '[:upper:]' '[:lower:]')" in
		true|1|yes|on) return 0 ;;
	esac
	return 1
}

# forward_merge_lease_changed_files <base_ref> <stable_ref>: prints the files
# merging <stable_ref> into <base_ref> would change against <base_ref>, one per
# line. A conflicting merge (merge-tree rc 1) uses the three-dot diff: the
# direct step's fragment carry (issue #11137) can resolve a fragment-only
# conflict and push, so the overlap must still be checked, and the three-dot
# diff lists every file stable changed, conflicted ones included. Any other
# failure also falls back to the three-dot diff (never fewer files), then
# to `*`.
forward_merge_lease_changed_files()
{
	local fml_base_ref="$1" fml_stable_ref="$2" fml_mt_out fml_mt_rc fml_tree fml_files
	fml_mt_rc=0
	fml_mt_out="$(git merge-tree --write-tree --no-messages "${fml_base_ref}" "${fml_stable_ref}" 2>/dev/null)" || fml_mt_rc=$?
	if [ "${fml_mt_rc}" -eq 0 ]; then
		fml_tree="$(printf '%s\n' "${fml_mt_out}" | head -n1)"
		if [[ "${fml_tree}" =~ ^[0-9a-f]{40}([0-9a-f]{24})?$ ]] \
			&& fml_files="$(git diff --name-only "${fml_base_ref}" "${fml_tree}" 2>/dev/null)"; then
			printf '%s\n' "${fml_files}" | sed '/^$/d'
			return 0
		fi
	fi
	if fml_files="$(git diff --name-only "${fml_base_ref}...${fml_stable_ref}" 2>/dev/null)"; then
		printf '%s\n' "${fml_files}" | sed '/^$/d'
		return 0
	fi
	printf '%s\n' '*'
	return 0
}

# forward_merge_lease_decide <base> <base_ref> <stable_ref>: sets
# FORWARD_MERGE_LEASE_OUTCOME, FORWARD_MERGE_LEASE_DECISION,
# FORWARD_MERGE_LEASE_HOLDERS, FORWARD_MERGE_LEASE_OVERLAP and
# FORWARD_MERGE_LEASE_OVERLAP_PRS, prints the FORWARD_MERGE_LEASE_CHECK line,
# and always returns 0.
forward_merge_lease_decide()
{
	local fml_base="$1" fml_base_ref="$2" fml_stable_ref="$3"
	local fml_tip fml_read_rc fml_changed="" fml_changed_rc=0 fml_row fml_pr fml_holder_paths
	FORWARD_MERGE_LEASE_OUTCOME="push_direct"
	FORWARD_MERGE_LEASE_DECISION="push_direct"
	FORWARD_MERGE_LEASE_HOLDERS=0
	FORWARD_MERGE_LEASE_OVERLAP=0
	FORWARD_MERGE_LEASE_OVERLAP_PRS=""
	fml_tip="$(git rev-parse --verify --quiet "${fml_stable_ref}^{commit}" 2>/dev/null || true)"
	if [[ "${fml_tip}" =~ ^[0-9a-f]{40}$ ]]; then
		fml_tip="${fml_tip:0:12}"
	else
		fml_tip="unknown"
	fi
	if ! forward_merge_lease_aware; then
		FORWARD_MERGE_LEASE_OUTCOME="disabled"
	elif declare -F _merge_lease_enabled >/dev/null 2>&1 && ! _merge_lease_enabled; then
		# MERGE_LEASE_ENABLED is off: no gate enforces a leftover held
		# record, so it must not defer the forward-merge (no API call).
		FORWARD_MERGE_LEASE_OUTCOME="disabled"
	elif ! declare -F _merge_lease_enabled >/dev/null 2>&1 \
		&& [[ ! "$(printf '%s' "${MERGE_LEASE_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" =~ ^(true|1|yes|on)$ ]]; then
		# Library not loaded: same rule as _merge_lease_enabled, so an off switch still logs `disabled`.
		FORWARD_MERGE_LEASE_OUTCOME="disabled"
	elif ! declare -F _merge_lease_read >/dev/null 2>&1 \
		|| ! declare -F _merge_lease_holder_paths >/dev/null 2>&1 \
		|| ! declare -F _merge_lease_paths_intersect >/dev/null 2>&1; then
		FORWARD_MERGE_LEASE_OUTCOME="read_failed"
		echo "::warning::FORWARD_MERGE_LEASE_CHECK lease library unavailable; pushing directly (fail-open)"
	else
		fml_read_rc=0
		_merge_lease_read "${fml_base}" || fml_read_rc=$?
		if [ "${fml_read_rc}" -eq 1 ]; then
			FORWARD_MERGE_LEASE_OUTCOME="read_failed"
			echo "::warning::FORWARD_MERGE_LEASE_CHECK lease read failed; pushing directly (fail-open)"
		elif [ "${fml_read_rc}" -eq 0 ] && [ -n "${MERGE_LEASE_HOLDER_ROWS:-}" ]; then
			FORWARD_MERGE_LEASE_HOLDERS="$(printf '%s\n' "${MERGE_LEASE_HOLDER_ROWS}" | grep -c .)" || FORWARD_MERGE_LEASE_HOLDERS=0
			fml_changed="$(forward_merge_lease_changed_files "${fml_base_ref}" "${fml_stable_ref}")" || fml_changed_rc=$?
			# An empty change list cannot overlap: the direct step pushes
			# nothing. A real conflict still opens the conflict PR first.
			if [ "${fml_changed_rc}" -eq 0 ] && [ -n "${fml_changed}" ]; then
				while IFS= read -r fml_row; do
					[ -n "${fml_row}" ] || continue
					fml_pr="${fml_row%% *}"
					[[ "${fml_pr}" =~ ^[1-9][0-9]*$ ]] || continue
					fml_holder_paths="$(_merge_lease_holder_paths "${fml_pr}")"
					# A `*` line anywhere in the holder's list claims every path.
					if printf '%s\n' "${fml_holder_paths}" | grep -Fxq '*' \
						|| _merge_lease_paths_intersect "${fml_changed}" "${fml_holder_paths}"; then
						FORWARD_MERGE_LEASE_OVERLAP=$((FORWARD_MERGE_LEASE_OVERLAP + 1))
						FORWARD_MERGE_LEASE_OVERLAP_PRS+="${FORWARD_MERGE_LEASE_OVERLAP_PRS:+,}${fml_pr}"
					fi
				done <<< "${MERGE_LEASE_HOLDER_ROWS}"
			fi
			if [ "${FORWARD_MERGE_LEASE_OVERLAP}" -gt 0 ]; then
				FORWARD_MERGE_LEASE_OUTCOME="deferred_to_pr"
				FORWARD_MERGE_LEASE_DECISION="deferred_to_pr"
				echo "::notice::Merge-lease holder PR(s) #${FORWARD_MERGE_LEASE_OVERLAP_PRS//,/, #} change files this forward-merge changes; deferring to the fallback PR so the holder is not updated from main mid-CI."
			fi
		fi
	fi
	echo "FORWARD_MERGE_LEASE_CHECK outcome=${FORWARD_MERGE_LEASE_OUTCOME} holders=${FORWARD_MERGE_LEASE_HOLDERS} overlap=${FORWARD_MERGE_LEASE_OVERLAP} stable=${fml_tip}"
	return 0
}

# forward_merge_lease_check_step: the workflow step entry point. Sources the
# lease library from this checkout, decides for main, and writes `decision=`,
# `outcome=` and `overlap_prs=` to $GITHUB_OUTPUT.
forward_merge_lease_check_step()
{
	local fml_dir fml_overlap_prs
	fml_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
	if [ -f "${fml_dir}/gh_helpers.sh" ] && [ -f "${fml_dir}/pr_checks_lib.sh" ]; then
		# shellcheck disable=SC1091
		source "${fml_dir}/gh_helpers.sh" || true
		# shellcheck disable=SC1091
		source "${fml_dir}/pr_checks_lib.sh" || true
	fi
	forward_merge_lease_decide main origin/main origin/stable
	fml_overlap_prs="${FORWARD_MERGE_LEASE_OVERLAP_PRS}"
	[[ "${fml_overlap_prs}" =~ ^[0-9,]*$ ]] || fml_overlap_prs=""
	if [ -n "${GITHUB_OUTPUT:-}" ]; then
		{
			echo "decision=${FORWARD_MERGE_LEASE_DECISION}"
			echo "outcome=${FORWARD_MERGE_LEASE_OUTCOME}"
			echo "overlap_prs=${fml_overlap_prs}"
		} >> "${GITHUB_OUTPUT}"
	fi
	return 0
}
