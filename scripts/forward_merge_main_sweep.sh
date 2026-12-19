#!/usr/bin/env bash
# Close forward-merge PRs whose `stable` side is already on `main` (#11526).
#
# Run as `bash scripts/forward_merge_main_sweep.sh <pre|post>` by the two
# "Close forward-merge PRs already contained in main" steps of
# .github/workflows/forward-merge-stable-to-main.yml. Not a manual script.
#
# Why: #11393 (`auto/forward-merge-stable-49800001224-1`) and #11381 were open
# at once. #11381 merged on 2026-12-19 and put all of `stable` into `main`,
# but #11393 stayed open with red final CI for 3 days. Its head still differed
# from `main` by its own `[ai-merge-resolve]` and `[ai-autofix]` commits on 6
# runner-scaler files, so merging it would have rolled those files on `main`
# back. `supersede_older_fallback_prs` in the fallback step runs only when a
# new fallback PR opens, and it keeps every PR whose head has commits not on
# `stable` (reason=not_ancestor|merge_head). Nothing closed an open
# forward-merge PR once `stable` reached `main` by another route.
#
# Rules:
#   - The `pre` pass runs on every path of the job (stable already in main,
#     after a direct push, and before the fallback PR). It lists the open
#     same-repository `auto/forward-merge-stable-*` PRs into `main` once and
#     writes the PRs it did not close to ${RUNNER_TEMP}/forward-merge-open-prs.txt
#     (output `open_prs_file`), which the fallback step and the `post` pass
#     reuse. The `post` pass makes no listing call and never touches this
#     run's own PR (FORWARD_MERGE_THIS_RUN_PR, reason=this_run_pr).
#   - A PR's stable side is every `git merge-base --all <head> origin/stable`.
#     The PR is closed only when every merge base is an ancestor of
#     `origin/main`. The second parent of the PR's first merge commit is not
#     used: a resolve commit that merged `main` into the branch has a `main`
#     commit as its second parent, which would close a PR that still carries
#     `stable` fixes.
#   - Fail closed: a failed listing, fetch or ancestry check closes nothing.
#     The branch is never deleted, so a wrongly closed PR can be reopened.
#   - The script never re-fetches `stable` and never touches HEAD, the index
#     or the worktree: the fallback step depends on the refs and the merge
#     commit the earlier steps left behind.
#   - Exit code is always 0.
#   - Known race: a push to an old PR branch between the check and
#     `gh pr close` is not guarded (gh has no head-SHA guard on close). The
#     job's concurrency group serializes forward-merge runs, and the branch
#     is kept.
#
# Log lines (prefix FORWARD_MERGE_FALLBACK):
#   outcome=superseded_by_main old_pr=<n> stable_side=<sha12> carrier=<sha12|none> carrier_pr=<n|none> pass=<p>
#   outcome=main_sweep_kept old_pr=<n> reason=stable_side_not_in_main|read_failed|ancestry_failed|no_stable_side|close_failed|this_run_pr pass=<p>
#   outcome=main_sweep_skipped pass=<p> reason=list_failed|main_fetch_failed|stable_ref_missing|shallow|cache_missing|no_repository|bad_pass
#   outcome=main_sweep_done pass=<p> checked=<n> closed=<n> kept=<n>
#
# API budget (CLAUDE.md §15): the `pre` pass makes one paginated
# `pulls?state=open&base=main` listing (one call per 100 PRs); the fallback
# step reuses it instead of its own listing. The `post` pass lists nothing.
# Each closed PR costs one `gh pr close`. The carrier is found with local git.

set -uo pipefail

FMMS_LINE_RE='^[1-9][0-9]* auto/forward-merge-stable-[A-Za-z0-9._/-]+$'
FMMS_CARRIER_SCAN_MAX=300
fmms_pass=""
fmms_checked=0
fmms_closed=0
fmms_kept=0
fmms_closed_list=""
fmms_remaining=""
fmms_this_run_pr=""

fmms_log()
{
	echo "FORWARD_MERGE_FALLBACK $*"
}

fmms_output()
{
	if [ -n "${GITHUB_OUTPUT:-}" ]; then
		echo "$1" >> "${GITHUB_OUTPUT}" || true
	fi
}

fmms_skip()
{
	fmms_log "outcome=main_sweep_skipped pass=${fmms_pass:-unknown} reason=$1"
}

fmms_keep()
{
	fmms_kept=$((fmms_kept + 1))
	fmms_remaining+="$1 $2"$'\n'
	fmms_log "outcome=main_sweep_kept old_pr=$1 reason=$3 pass=${fmms_pass}"
}

# fmms_fetch_main: refresh origin/main with the check step's bounded retry.
fmms_fetch_main()
{
	local attempt=1
	while [ "${attempt}" -le 3 ]; do
		if git fetch -q --no-tags origin +refs/heads/main:refs/remotes/origin/main >/dev/null 2>&1; then
			return 0
		fi
		if [ "${attempt}" -eq 3 ]; then
			return 1
		fi
		echo "::warning::main sweep: git fetch of main failed (attempt ${attempt}/3), retrying in $((2 ** attempt))s"
		sleep "$((2 ** attempt))"
		attempt=$((attempt + 1))
	done
	return 1
}

# fmms_valid_lines: keep only `<number> <ref>` lines with a safe ref; one
# warning when any line is dropped.
fmms_valid_lines()
{
	local line ref dropped=0
	while IFS= read -r line; do
		[ -n "${line}" ] || continue
		if [[ "${line}" =~ ${FMMS_LINE_RE} ]]; then
			ref="${line#* }"
			if git check-ref-format "refs/heads/${ref}" >/dev/null 2>&1; then
				printf '%s\n' "${line}"
				continue
			fi
		fi
		dropped=$((dropped + 1))
	done
	if [ "${dropped}" -gt 0 ]; then
		echo "::warning::main sweep: dropped ${dropped} invalid forward-merge PR line(s)" >&2
	fi
}

# find_main_carrier <mb...>: prints the oldest first-parent commit of
# origin/main (within FMMS_CARRIER_SCAN_MAX) that contains every merge base,
# i.e. the commit that brought the stable side onto main. Empty on failure.
find_main_carrier()
{
	local commit prev="" mb contains stopped=0 scanned=0
	while IFS= read -r commit; do
		[ -n "${commit}" ] || continue
		scanned=$((scanned + 1))
		contains=1
		for mb in "$@"; do
			if ! git merge-base --is-ancestor "${mb}" "${commit}" 2>/dev/null; then
				contains=0
				break
			fi
		done
		if [ "${contains}" -ne 1 ]; then
			stopped=1
			break
		fi
		prev="${commit}"
	done < <(git rev-list --first-parent --max-count="$((FMMS_CARRIER_SCAN_MAX + 1))" refs/remotes/origin/main 2>/dev/null)
	# One extra commit is read so a carrier at position FMMS_CARRIER_SCAN_MAX
	# is confirmed by the older commit that lacks the stable side. Scanning
	# past the window without such a commit means the carrier is beyond it,
	# so report none.
	if [ "${stopped}" -eq 0 ] && [ "${scanned}" -gt "${FMMS_CARRIER_SCAN_MAX}" ]; then
		prev=""
	fi
	printf '%s' "${prev}"
}

# fmms_carrier_pr <sha>: digits-only PR number from the carrier's subject.
fmms_carrier_pr()
{
	local subject merge_re='^Merge pull request #([0-9]+) ' squash_re='\(#([0-9]+)\)$'
	subject="$(git log -1 --format=%s "$1" 2>/dev/null || true)"
	if [[ "${subject}" =~ ${merge_re} ]]; then
		printf '%s' "${BASH_REMATCH[1]}"
	elif [[ "${subject}" =~ ${squash_re} ]]; then
		printf '%s' "${BASH_REMATCH[1]}"
	fi
}

sweep_one_pr()
{
	local number="$1" ref="$2" head="" mbs="" mb_rc=0 anc_rc mb carrier carrier_pr
	local carrier12 ss12 via comment close_err
	local -a mb_list=()
	fmms_checked=$((fmms_checked + 1))
	if [ "${fmms_pass}" = "post" ] && [ -n "${fmms_this_run_pr}" ] && [ "${number}" = "${fmms_this_run_pr}" ]; then
		fmms_keep "${number}" "${ref}" this_run_pr
		return 0
	fi
	if ! git fetch -q --no-tags origin "+refs/heads/${ref}:refs/remotes/origin/${ref}" >/dev/null 2>&1 \
		|| ! head="$(git rev-parse --verify -q "refs/remotes/origin/${ref}^{commit}" 2>/dev/null)" \
		|| [ -z "${head}" ]; then
		fmms_keep "${number}" "${ref}" read_failed
		return 0
	fi
	mbs="$(git merge-base --all "${head}" refs/remotes/origin/stable 2>/dev/null)" || mb_rc=$?
	if [ "${mb_rc}" -ne 0 ] && { [ "${mb_rc}" -ne 1 ] || [ -n "${mbs}" ]; }; then
		fmms_keep "${number}" "${ref}" ancestry_failed
		return 0
	fi
	while IFS= read -r mb; do
		[ -n "${mb}" ] && mb_list+=("${mb}")
	done <<< "${mbs}"
	if [ "${#mb_list[@]}" -eq 0 ]; then
		fmms_keep "${number}" "${ref}" no_stable_side
		return 0
	fi
	for mb in "${mb_list[@]}"; do
		anc_rc=0
		git merge-base --is-ancestor "${mb}" refs/remotes/origin/main 2>/dev/null || anc_rc=$?
		if [ "${anc_rc}" -eq 1 ]; then
			fmms_keep "${number}" "${ref}" stable_side_not_in_main
			return 0
		elif [ "${anc_rc}" -ne 0 ]; then
			fmms_keep "${number}" "${ref}" ancestry_failed
			return 0
		fi
	done
	ss12="${mb_list[0]:0:12}"
	carrier="$(find_main_carrier "${mb_list[@]}")"
	carrier_pr=""
	carrier12="none"
	if [ -n "${carrier}" ]; then
		carrier12="${carrier:0:12}"
		carrier_pr="$(fmms_carrier_pr "${carrier}")"
	fi
	# Only hex SHAs and digits reach the comment; commit subjects never do.
	if [ -n "${carrier_pr}" ] && [ "${carrier12}" != "none" ]; then
		via="through #${carrier_pr} (commit \`${carrier12}\`)"
	elif [ "${carrier12}" != "none" ]; then
		via="through commit \`${carrier12}\`"
	else
		via=""
	fi
	comment="Closing as superseded by \`main\`: the \`stable\` side of this forward-merge PR (\`${ss12}\`) is already on \`main\`${via:+ ${via}}. Merging it now would only apply this branch's own resolve/autofix commits and could roll files on \`main\` back. The branch is kept; reopen if this is wrong."
	close_err=""
	if close_err="$(gh pr close "${number}" --comment "${comment}" 2>&1 >/dev/null)"; then
		fmms_closed=$((fmms_closed + 1))
		fmms_closed_list="${fmms_closed_list:+${fmms_closed_list},}${number}"
		fmms_log "outcome=superseded_by_main old_pr=${number} stable_side=${ss12} carrier=${carrier12} carrier_pr=${carrier_pr:-none} pass=${fmms_pass}"
	else
		# First line of gh's error only, control characters dropped, capped at 200.
		close_err="$(printf '%s\n' "${close_err}" | head -n 1 | tr -d '\000-\037\177' | cut -c1-200 || true)"
		echo "::warning::Could not close forward-merge PR #${number} whose stable side is on main; leaving it open (${close_err:-no error text})."
		fmms_keep "${number}" "${ref}" close_failed
	fi
	return 0
}

fmms_main()
{
	local listing="" line number ref cache_file cache_tmp
	fmms_pass="${1:-}"
	case "${fmms_pass}" in
		pre|post) ;;
		*)
			fmms_pass="unknown"
			fmms_skip bad_pass
			return 0
			;;
	esac
	if [[ "${FORWARD_MERGE_THIS_RUN_PR:-}" =~ ^[1-9][0-9]*$ ]]; then
		fmms_this_run_pr="${FORWARD_MERGE_THIS_RUN_PR}"
	fi
	if [ -z "${GITHUB_REPOSITORY:-}" ]; then
		fmms_skip no_repository
		return 0
	fi
	if [ "$(git rev-parse --is-shallow-repository 2>/dev/null)" != "false" ]; then
		fmms_skip shallow
		return 0
	fi
	if ! git rev-parse --verify -q "refs/remotes/origin/stable^{commit}" >/dev/null 2>&1; then
		fmms_skip stable_ref_missing
		return 0
	fi
	if ! fmms_fetch_main; then
		fmms_skip main_fetch_failed
		return 0
	fi
	if [ "${fmms_pass}" = "pre" ]; then
		if ! listing="$(gh api "repos/${GITHUB_REPOSITORY}/pulls?state=open&base=main&per_page=100" --paginate \
			--jq '.[] | select((.head.repo.full_name // "") == env.GITHUB_REPOSITORY and (.head.ref | startswith("auto/forward-merge-stable-"))) | "\(.number) \(.head.ref)"' 2>/dev/null)"; then
			echo "::warning::main sweep: could not list open forward-merge PRs; closing nothing."
			fmms_skip list_failed
			return 0
		fi
	else
		cache_file="${FORWARD_MERGE_OPEN_PRS_FILE:-}"
		# Same trust check as the fallback step: only a file under RUNNER_TEMP.
		case "${cache_file}" in
			"${RUNNER_TEMP:-/tmp}"/*) ;;
			*) cache_file="" ;;
		esac
		if [ -z "${cache_file}" ] || [[ "${cache_file}" == *..* ]] || [ -L "${cache_file}" ] || [ ! -f "${cache_file}" ]; then
			fmms_skip cache_missing
			return 0
		fi
		if ! listing="$(cat -- "${cache_file}" 2>/dev/null)"; then
			fmms_skip cache_missing
			return 0
		fi
	fi
	listing="$(printf '%s\n' "${listing}" | fmms_valid_lines)"
	while read -r number ref; do
		[ -n "${ref:-}" ] || continue
		sweep_one_pr "${number}" "${ref}" </dev/null
	done <<< "${listing}"
	if [ "${fmms_pass}" = "pre" ]; then
		cache_file="${RUNNER_TEMP:-/tmp}/forward-merge-open-prs.txt"
		cache_tmp="${cache_file}.tmp.$$"
		if printf '%s' "${fmms_remaining}" > "${cache_tmp}" && mv -f -- "${cache_tmp}" "${cache_file}"; then
			fmms_output "open_prs_file=${cache_file}"
		else
			rm -f -- "${cache_tmp}" 2>/dev/null || true
			echo "::warning::main sweep: could not write ${cache_file}; the fallback step lists open PRs itself."
		fi
	fi
	fmms_output "closed_prs=${fmms_closed_list}"
	fmms_log "outcome=main_sweep_done pass=${fmms_pass} checked=${fmms_checked} closed=${fmms_closed} kept=${fmms_kept}"
	return 0
}

fmms_main "$@" || true
exit 0
