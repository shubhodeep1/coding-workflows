#!/usr/bin/env bash
# Final-CI merge-ref freshness check (final-CI self-heal, 2026-11-17).
#
# A final CI run (ci.yml `workflow_dispatch`, cut-ci-runner-time Phase 4)
# checks out `refs/pull/<n>/merge` in every job. GitHub refreshes that ref
# lazily after the base moves, so a job can test the head merged into an
# older base tip: PR #9602's run on 2026-11-17 07:21 UTC tested a merge with
# base commit df30f80a although the base had been at its fix 8a1664a5 (push
# CI green) since 05:37, and failed on tests the base had already fixed. The
# shallow-checkout steps only checked the merge's second parent (the PR head).
#
# Runs as the step right after each final-CI checkout. It compares the
# checked-out merge commit's first parent with the base the run tests:
#   - The run's base is pinned (final-CI local merge, 2026-11-18): the newest
#     first-parent commit of the base branch whose committer date is not after
#     the event payload's `repository.pushed_at` (GITHUB_EVENT_PATH; without
#     it, the run's `created_at` from one `GET actions/runs/<GITHUB_RUN_ID>`),
#     i.e. the base tip when the run was dispatched. Every job of the run, and every
#     re-run attempt, computes the same pin from the same immutable history,
#     so all jobs test the same base even when they start an hour apart and
#     the base moves in between. When the live tip (`git ls-remote`, no API
#     call) is not newer than created_at the pin is the tip itself (one
#     depth-1 fetch of the tip, skipped when the object is local); otherwise
#     the base branch is fetched CI_FINAL_MERGE_REF_MERGE_DEPTH deep (default
#     200, 1-1000, never below --depth) and walked. A pin that cannot be
#     computed (run unreadable, pin deeper than that window, fetch failed)
#     falls back to the live tip, per job, as before the pin existed; the log
#     line then carries `pin=none pin_reason=<token>`.
#     Tooling-refresh skip (issue #11971): when the computed pin is a resolver
#     tooling refresh (`_refresh_integration_resolver_tooling` in
#     scripts/orchestrate_poll_process.sh copies the resolver scripts from
#     main without the tests that pin them, project #11904 / PR #11968), the
#     run pins its first parent instead, repeated over consecutive refreshes
#     for at most 3 steps. A commit counts as a refresh only when all of
#     these hold: the base branch matches `orchestrator/project-*`; it has
#     exactly one parent; its subject is exactly
#     `[ai-maint] refresh resolver tooling from main`; and every path it
#     changes against that parent is in CI_FINAL_MERGE_REF_TOOLING_REFRESH_PATHS
#     (exact strings, NUL-split; a subject alone can be written by any
#     pusher). The pin line then carries `pin=<parent> ... pin_skip=tooling_refresh
#     pin_from=<refresh sha>`, and the job merges into the parent through the
#     pinned-base path. A parent that cannot be fetched (`parent_unreadable`),
#     an unreadable diff (`paths_unreadable`) or a fourth consecutive refresh
#     (`too_many_refreshes`) keeps the computed pin and logs
#     `pin_skip=kept pin_skip_reason=<token>`; a failure partway through the
#     walk also keeps the computed pin. No API call: at most one depth-1
#     `git fetch` of a single parent commit per step. Without a pin (the
#     live-tip fallback) nothing is skipped.
#     Known gap: the pin uses committer date as a stand-in for push time.
#     If a commit is pushed to the base after dispatch but has an older
#     committer date (a direct push of a commit made locally earlier),
#     jobs that start after that push pin it, and jobs that started before
#     pin the older tip. GitHub's merge, squash and rebase buttons, and the
#     pipeline's own pushes, set the committer date at push time, so the
#     gap needs such a direct push. Closing it would take a push-time signal
#     that costs an extra API read per job (§15); the gap is left as it is.
#   - first parent equal to the pin (or the tip, without a pin): logs
#     `outcome=fresh` (reason `base_tip`, or `pinned_base` when the base has
#     moved since the run was created) and exits 0;
#   - different, and the pin is the live tip: up to
#     CI_FINAL_MERGE_REF_REFRESH_ATTEMPTS times (default 6, 1-20),
#     CI_FINAL_MERGE_REF_REFRESH_SECONDS apart (default 10, 1-60), reads
#     `pulls/<n>` (which makes GitHub recompute the merge ref), re-fetches the
#     merge ref and re-reads the tip. When the new merge commit still merges
#     the dispatched head (GITHUB_SHA) and its first parent is the pin (without
#     a pin: a base tip seen during this step), the job checks it out
#     (`outcome=refreshed`) and continues on the current combination;
#   - still stale after the attempts, or the base moved after the run was
#     created (GitHub's ref can never match the pin then, so no attempt is
#     made): the job builds the merge itself (`outcome=merged_locally`, reason
#     `not_refreshed` or `pinned_base`). It fetches GITHUB_SHA and the pin (or
#     the last tip read) CI_FINAL_MERGE_REF_MERGE_DEPTH deep (issue #12950:
#     up to 3 attempts, 5 s and 15 s apart, each bounded by `timeout -k 5 45`
#     when `timeout` exists; a single attempt when no earlier fetch of this
#     step worked, so the fetch_unavailable path is no slower; each failed
#     attempt logs `CI_FINAL_MERGE_REF_FETCH_RETRY` with git's last error
#     line, cleaned), runs
#     `git merge-tree --write-tree` (no worktree, no hooks, no merge drivers
#     beyond git's built-ins), writes the merge commit with `commit-tree`
#     (parents: base, head; fixed author, committer, dates and message; no
#     signing), checks it out and appends
#     `CI_FINAL_MERGE_REF_LOCAL_MERGE=<sha>` to GITHUB_ENV, so the later
#     shallow-fetch steps fetch its parents instead of a commit origin does
#     not have. The commit is a pure function of (base, head), so every job
#     that merges locally builds the same commit; the log carries `merge=` and
#     `tree=`, and the fresh and refreshed lines carry `tree=` too, so a run's
#     jobs can be compared;
#   - GitHub reports the PR as not mergeable during the attempts while the
#     tip is still the pin (`outcome=conflict reason=not_mergeable`; once the
#     tip has moved past the pin, or when the tip cannot be re-read after
#     that answer, the local merge into the pin decides), or
#     the local merge conflicts (`.gitattributes` merge drivers are ignored)
#     (`outcome=conflict reason=merge_conflict`): `::error::` and exit 1;
#   - the local merge cannot be built (`outcome=stale` with reason
#     `merge_base_too_deep`: the merge base is more than
#     CI_FINAL_MERGE_REF_MERGE_DEPTH commits below the head or the base, so the
#     head is far behind; `merge_fetch_failed`: every fetch attempt above
#     failed; `merge_tree_unsupported`: the
#     runner's git predates `--attr-source` (2.41); `merge_failed`): `::error::`
#     and exit 1, as a stale ref did before. The red `lint` sends the PR back
#     through `final-ci-failed`, and the review sweep's base sync
#     (scripts/review_final_ci_sweep.sh) updates a head that is behind.
#   - before that stale exit fails the job, `ci_final_merge_ref_sync_only`
#     (switch CI_FINAL_MERGE_REF_SYNC_ONLY_ACCEPT_ENABLED, default true;
#     issue #10177, Phase 10 / D10 of
#     docs/plans/pipeline-human-wait-elimination-plan.md) keeps the original
#     checkout and exits 0 (`outcome=stale_accepted
#     reason=sync_only_no_overlap`) when all of these hold, checked in this
#     order: (0) the PR's base is not the default branch (`git ls-remote
#     --symref origin HEAD`); (1) `compare/<tested_base>...<tip>` is `ahead`
#     with a complete listing (at most 250 commits, all listed, under 300
#     files); (2) every commit in that range is a default-branch commit
#     (`compare/<tested_base>...<default>`), an exact `chore: sync <default>
#     into <base>` two-parent merge whose second parent is a default-branch
#     commit, or a `[ai-merge-resolve]` commit; (3) none of the range's files
#     (with `previous_filename` for renames) is in the PR's paginated files
#     listing (at most 3000, counted against `changed_files`); a base tip
#     that moved during these reads is `truncated`. tested_base is
#     the first parent of the commit the job checked out, captured before the
#     refresh loop. Any failed condition or unreadable response keeps the
#     `::error::` and exit 1 and adds `detail=default_base|not_ahead|
#     truncated|foreign_commit|file_overlap|too_many_files|api_error` to the
#     stale line; with the switch off the stale line is unchanged. The
#     residual risk (sync and resolver content in files the PR does not
#     touch is not tested together with the PR) is recorded in D10; set the
#     switch to false to roll back.
#   - after every outcome that tests a tree other than the dispatched head
#     (fresh, refreshed, merged_locally, stale_accepted, and the fail-open
#     skipped exits base_ref_unreadable, tip_unreadable and fetch_unavailable,
#     which still test the checked-out merge ref; base=unknown when the base
#     branch is unreadable),
#     `ci_final_merge_ref_definition_check` (switch
#     CI_FINAL_MERGE_REF_STALE_DEFINITION_ENABLED, default true; issue #11554)
#     compares the blob of the dispatched workflow file (the path from
#     GITHUB_WORKFLOW_REF, validated; else .github/workflows/ci.yml) at the
#     head with the blob in the tested tree. GitHub runs the head's copy of
#     the workflow while the tree carries the base's scripts, so when the
#     blobs differ (in a clean merge only a base-side change can make them
#     differ; a file the tested tree lacks counts as different) the job logs
#     `outcome=stale_workflow_definition reason=base_side_changed` with
#     `tested_outcome=`, `workflow=`, `head_blob=`, `tested_blob=`, prints
#     `::error::` and exits 1 before any test runs (PRs #11471 and #11472:
#     inline cases in the head's ci.yml against main's release_ci_gate.sh).
#     No API call; one depth-1 `git fetch` of GITHUB_SHA only when the head's
#     commit is not local (a depth-1 merge-ref checkout). A head commit that
#     stays unreadable fails open (one plain line, the outcome kept); equal
#     blobs leave the outcome line unchanged. The poller's stall path
#     (STALL_FINAL_CI_STALE_WORKFLOW_SYNC in scripts/orchestrate_poll_process.sh)
#     updates such a branch from its base.
# Fail-open: not a final-CI run, the switch off, an unreadable base branch,
# tip or commit, a merge ref that could not be re-fetched at all and no other
# fetch of this step worked (e.g. a private repository and a checkout without
# persisted credentials), or a head that moved (the run is superseded anyway)
# logs and exits 0, so the job tests what it checked out, as before this
# check.
#
# Security: this step runs the PR's own copy of the script, before any test
# code, with the job's existing token (none in tests-sandbox-python). The
# local merge adds only `git fetch` calls to the same origin with the
# checkout's own credentials, and git commands that run no hooks
# (`core.hooksPath=/dev/null`), no signing and no editor; it reads or writes
# no secret, and the only files it writes outside .git are the checkout of the
# merged tree and short-lived mktemp files under TMPDIR (the tooling-refresh
# changed-path list, the sync-only work directory, the local-merge fetch's
# stderr) that hold no secret and are removed before their function returns.
# Only a cleaned last line of that stderr is printed (control characters, URL
# user info and `::` markers removed, at most 200 characters). GITHUB_ENV gets one validated 40-hex
# value.
#
# Usage: ci_final_merge_ref_fresh.sh [--depth <n>]   (fetch depth of the
# job's checkout, default 1, 1-50; the re-fetch keeps the same depth)
# Env: FINAL_CI_PR_NUMBER (empty = not a final-CI run, no-op), GITHUB_SHA,
# GITHUB_REPOSITORY, GITHUB_EVENT_PATH and GITHUB_RUN_ID (the pin), GITHUB_ENV
# (optional), GH_TOKEN
# (optional: without it, or when the token cannot read an endpoint, the PR and
# the run are read from the public REST API unauthenticated;
# CI_FINAL_MERGE_REF_API_URL overrides the API base for tests),
# CI_FINAL_MERGE_REF_FRESH_ENABLED (default true; true/1/yes/on), the refresh
# knobs above, CI_FINAL_MERGE_REF_MERGE_DEPTH (default 200),
# CI_FINAL_MERGE_REF_SYNC_ONLY_ACCEPT_ENABLED (default true; true/1/yes/on),
# CI_FINAL_MERGE_REF_STALE_DEFINITION_ENABLED (default true; true/1/yes/on),
# GITHUB_WORKFLOW_REF (optional; the workflow file compared),
# GITHUB_STEP_SUMMARY (optional; one line on a stale_accepted exit).
# API budget (§15): one `GET pulls/<n>` for the base branch name (the job's
# shallow-checkout step reads the same PR later for its own exports; the
# check must run before that step, so it cannot reuse that read), one
# `GET actions/runs/<id>` for the pin only when the event payload carries no
# `repository.pushed_at` (no earlier step of the job reads the run), plus one `GET pulls/<n>` per refresh attempt, only when the merge ref
# is stale and the pin is the live tip. The sync-only check adds up to 32 GETs
# per job (two `compare/...` reads plus at most 30 pages of
# `pulls/<n>/files?per_page=100`), only on the already-failing stale exit and
# never on the fresh, refreshed or merged-locally paths. Condition 0 needs no
# call, a failed compare check stops before the files listing, and a typical
# PR's listing is one page. `changed_files` comes from the widened `pulls/<n>`
# read above, not from a new call. Audited reads: the `pulls/<n>` read (base
# ref, changed_files, mergeable) and the `actions/runs/<id>` read carry no
# compare or files data, so the compare and files reads are new. Each of the
# ten final-CI jobs that reaches the stale exit pays it; on a token-less job a
# rate-limit refusal fails closed as `detail=api_error`. With GH_TOKEN set, a
# refused authenticated read is retried once without credentials over curl
# (`ci_final_merge_ref_api`), so a refused read costs two requests: the 32
# reads are at most 64 HTTP requests when every authenticated read is refused.
# Log: `CI_FINAL_MERGE_REF pr=<n> head=<sha> outcome=fresh|refreshed|merged_locally|stale|stale_accepted|stale_workflow_definition|conflict|skipped reason=<token> [base=<ref>] [tested_base=<sha>] [tip=<sha>] [attempt=<n>] [merge=<sha>] [tree=<sha>] [commits=<k>] [files=<m>] [pin=<sha>|pin=none pin_reason=<token>] [pin_skip=tooling_refresh pin_from=<sha>|pin_skip=kept pin_skip_reason=<token>] [detail=<token>]` (`stale_accepted` has reason `sync_only_no_overlap`;
# `stale_workflow_definition` has reason `base_side_changed` and the keys
# `base= tested_base= tested_outcome=fresh|refreshed|merged_locally|stale_accepted|skipped workflow= head_blob= tested_blob=<sha|none>`
# plus the pin note, and follows the tested outcome's own line).
# Log (issue #12950), after each failed local-merge fetch attempt:
# `CI_FINAL_MERGE_REF_FETCH_RETRY pr=<n> attempt=<i> rc=<rc> error=<cleaned last stderr line|none>`
# (rc 124 or 137: the attempt hit its 45 s bound).

set -uo pipefail

# Fixed identity and dates of the local merge commit: together with the fixed
# message they make the commit a pure function of (base, head).
CI_FINAL_MERGE_REF_LOCAL_IDENTITY_NAME="final-ci-local-merge"
CI_FINAL_MERGE_REF_LOCAL_IDENTITY_EMAIL="final-ci-local-merge@invalid"
CI_FINAL_MERGE_REF_LOCAL_DATE="2000-01-01T00:00:00+0000"
CI_FINAL_MERGE_REF_EMPTY_TREE="4b825dc642cb6eb9a060e54bf8d69288fbee4904"

# Resolver tooling refresh commits (issue #11971). The subject is the one
# `_refresh_integration_resolver_tooling` (scripts/orchestrate_poll_process.sh)
# writes for this repository's default branch, and the path list mirrors its
# `refresh_files` in the same order: the orchestrator script is edited by many
# concurrent PRs, so the list is not shared;
# tests/test_ci_final_merge_ref_fresh.py
# test_tooling_refresh_path_list_matches_the_orchestrator keeps both equal.
CI_FINAL_MERGE_REF_TOOLING_REFRESH_SUBJECT="[ai-maint] refresh resolver tooling from main"
CI_FINAL_MERGE_REF_TOOLING_REFRESH_PATHS=(
	"scripts/review_conflict_prepare.sh"
	"scripts/review_conflict_resolve.sh"
	"scripts/verify_integration_fingerprints.py"
	"scripts/check_resolver_diff.sh"
	"scripts/targeted_file_context.py"
	"prompts/conflict-resolver.txt"
	"prompts/integration-sync-conflict-resolver.txt"
	"prompts/integration-sync-conflict-resolver-retry-prelude.txt"
	"prompts/integration-sync-conflict-resolver-retry-timeout-prelude.txt"
)
CI_FINAL_MERGE_REF_TOOLING_REFRESH_MAX_STEPS=3

# Local-merge fetch retry (issue #12950). Constants, not settings: tests
# override the waits after sourcing the script. Worst case 3 x (45 s + 5 s
# kill grace) + 20 s of waits fits the smallest caller, the `lint` job's
# `timeout-minutes: 5`, next to the refresh loop before it (the issue's
# 120 s per attempt would not).
CI_FINAL_MERGE_REF_MERGE_FETCH_ATTEMPTS=3
CI_FINAL_MERGE_REF_MERGE_FETCH_WAITS=(5 15)
CI_FINAL_MERGE_REF_MERGE_FETCH_TIMEOUT_SECONDS=45

ci_final_merge_ref_log()
{
	echo "CI_FINAL_MERGE_REF pr=${FINAL_CI_PR_NUMBER:-?} head=${GITHUB_SHA:-?} outcome=$1 reason=$2${3:+ $3}"
}

# `ci_final_merge_ref_parents <rev>` prints "<first> <second>" from the raw
# commit object: in a depth-1 clone `git rev-parse <rev>^1` cannot see a
# parent that was not fetched, but the commit object still names it.
ci_final_merge_ref_parents()
{
	git cat-file -p "$1" 2>/dev/null | awk '/^$/ { exit } /^parent / { p = p (p == "" ? "" : " ") $2 } END { print p }'
}

# `ci_final_merge_ref_api <path under repos/<owner>/<repo>/> <jq filter>`: one
# GET through `gh api`. A job that gets no token (tests-sandbox-python passes
# none, see tests/test_sandbox_python_coverage.py), or whose token cannot read
# the endpoint (a job with `permissions:` that omit `actions`), reads the
# public REST endpoint without credentials instead. Prints nothing and
# returns 1 on failure.
ci_final_merge_ref_api()
{
	local api_path="$1" filter="$2" api_json=""
	if [ -n "${GH_TOKEN:-}" ] && gh api "repos/${GITHUB_REPOSITORY}/${api_path}" --jq "${filter}" 2>/dev/null; then
		return 0
	fi
	api_json="$(curl -fsS --max-time 20 -H "Accept: application/vnd.github+json" \
		"${CI_FINAL_MERGE_REF_API_URL:-https://api.github.com}/repos/${GITHUB_REPOSITORY}/${api_path}" 2>/dev/null)" || return 1
	printf '%s' "${api_json}" | jq -r "${filter}" 2>/dev/null
}

# `ci_final_merge_ref_pull <jq filter>`: one `GET pulls/<n>`.
ci_final_merge_ref_pull()
{
	ci_final_merge_ref_api "pulls/${FINAL_CI_PR_NUMBER}" "$1"
}

ci_final_merge_ref_tip()
{
	git ls-remote origin "refs/heads/$1" 2>/dev/null | awk 'NR == 1 { print $1 }'
}

# `ci_final_merge_ref_compute_pin <base ref> <live tip> <merge depth>` sets
# CI_FINAL_MERGE_REF_PIN (40-hex or empty) and CI_FINAL_MERGE_REF_PIN_REASON,
# and CI_FINAL_MERGE_REF_FETCHED=true when one of its fetches worked.
ci_final_merge_ref_compute_pin()
{
	local base_ref="$1" live_tip="$2" merge_depth="$3" run_created="" run_created_epoch="" tip_epoch="" pinned=""
	CI_FINAL_MERGE_REF_PIN=""
	CI_FINAL_MERGE_REF_PIN_REASON=""
	CI_FINAL_MERGE_REF_PIN_SOURCE=""
	# The event payload's `repository.pushed_at` (the repository's last push of
	# any branch when the event was created) is the same file in every job and
	# attempt and costs no API call or token scope; every base push before the
	# dispatch is at or before it, and none after. Without it, the run's
	# `created_at` (one GET) bounds the same tip.
	if [ -n "${GITHUB_EVENT_PATH:-}" ] && [ -r "${GITHUB_EVENT_PATH}" ]; then
		run_created="$(jq -r '.repository.pushed_at // "" | tostring' "${GITHUB_EVENT_PATH}" 2>/dev/null || true)"
	fi
	if [[ "${run_created}" =~ ^[1-9][0-9]{8,10}$ ]]; then
		run_created_epoch="${run_created}"
	elif [[ "${run_created}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]; then
		run_created_epoch="$(date -u -d "${run_created}" +%s 2>/dev/null || true)"
	fi
	if [[ "${run_created_epoch}" =~ ^[0-9]+$ ]]; then
		CI_FINAL_MERGE_REF_PIN_SOURCE="event_pushed_at"
	else
		CI_FINAL_MERGE_REF_PIN_SOURCE="run_created_at"
		if ! [[ "${GITHUB_RUN_ID:-}" =~ ^[1-9][0-9]*$ ]]; then
			CI_FINAL_MERGE_REF_PIN_REASON="run_id_invalid"
			return 0
		fi
		run_created="$(ci_final_merge_ref_api "actions/runs/${GITHUB_RUN_ID}" '.created_at // ""' || true)"
		run_created_epoch=""
		if ! [[ "${run_created}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] \
			|| ! run_created_epoch="$(date -u -d "${run_created}" +%s 2>/dev/null)" || ! [[ "${run_created_epoch}" =~ ^[0-9]+$ ]]; then
			CI_FINAL_MERGE_REF_PIN_REASON="run_created_unreadable"
			return 0
		fi
	fi
	# Cheap path: the live tip already existed when the run was created. Fetch
	# only a missing tip, so a deeper checkout keeps its history.
	if ! git cat-file -e "${live_tip}^{commit}" 2>/dev/null; then
		if git fetch --no-tags --quiet --depth=1 origin "${live_tip}" 2>/dev/null; then
			CI_FINAL_MERGE_REF_FETCHED=true
		fi
	fi
	tip_epoch="$(git log -1 --format=%ct "${live_tip}" 2>/dev/null || true)"
	if [[ "${tip_epoch}" =~ ^[0-9]+$ ]] && [ "${tip_epoch}" -le "${run_created_epoch}" ]; then
		CI_FINAL_MERGE_REF_PIN="${live_tip}"
		CI_FINAL_MERGE_REF_PIN_REASON="tip_before_run"
		return 0
	fi
	# The base moved after the run was created (or the tip's date is
	# unknown): walk the base's first-parent chain back to created_at.
	if ! git fetch --no-tags --quiet --depth="${merge_depth}" origin "+refs/heads/${base_ref}:refs/remotes/ci-final-merge-ref/base" 2>/dev/null; then
		CI_FINAL_MERGE_REF_PIN_REASON="base_fetch_failed"
		return 0
	fi
	CI_FINAL_MERGE_REF_FETCHED=true
	pinned="$(git rev-list --first-parent --max-count=1 --until="${run_created_epoch}" refs/remotes/ci-final-merge-ref/base 2>/dev/null || true)"
	if ! [[ "${pinned}" =~ ^[0-9a-f]{40}$ ]]; then
		CI_FINAL_MERGE_REF_PIN_REASON="beyond_depth"
		return 0
	fi
	CI_FINAL_MERGE_REF_PIN="${pinned}"
	CI_FINAL_MERGE_REF_PIN_REASON="base_at_run_created"
}

# `ci_final_merge_ref_is_tooling_refresh <base ref> <commit>` (issue #11971):
# returns 0 when <commit> is a resolver tooling refresh (see the header) and
# sets CI_FINAL_MERGE_REF_TOOLING_REFRESH_PARENT; 1 when it is not; 2 when it
# looks like one but cannot be verified (CI_FINAL_MERGE_REF_TOOLING_REFRESH_REASON
# = parent_unreadable | paths_unreadable). Commit text is only compared as a
# string; only 40-hex SHAs read from git reach a git command line.
ci_final_merge_ref_is_tooling_refresh()
{
	local tr_base_ref="$1" tr_commit="$2" tr_p1="" tr_p2="" tr_subject="" tr_path="" tr_known="" tr_match=false tr_list=""
	local -a tr_changed=()
	CI_FINAL_MERGE_REF_TOOLING_REFRESH_PARENT=""
	CI_FINAL_MERGE_REF_TOOLING_REFRESH_REASON=""
	[[ "${tr_base_ref}" == orchestrator/project-* ]] || return 1
	[[ "${tr_commit}" =~ ^[0-9a-f]{40}$ ]] || return 1
	read -r tr_p1 tr_p2 <<< "$(ci_final_merge_ref_parents "${tr_commit}")"
	if ! [[ "${tr_p1:-}" =~ ^[0-9a-f]{40}$ ]] || [ -n "${tr_p2:-}" ]; then
		return 1
	fi
	tr_subject="$(git show -s --format=%s "${tr_commit}" 2>/dev/null || true)"
	[ "${tr_subject}" = "${CI_FINAL_MERGE_REF_TOOLING_REFRESH_SUBJECT}" ] || return 1
	if ! git cat-file -e "${tr_p1}^{commit}" 2>/dev/null; then
		if git -c core.hooksPath=/dev/null fetch --no-tags --quiet --depth=1 origin "${tr_p1}" >/dev/null 2>&1; then
			CI_FINAL_MERGE_REF_FETCHED=true
		fi
	fi
	if ! git cat-file -e "${tr_p1}^{commit}" 2>/dev/null; then
		CI_FINAL_MERGE_REF_TOOLING_REFRESH_REASON="parent_unreadable"
		return 2
	fi
	# Two explicit trees: works when <commit> is a shallow boundary. One run,
	# so its exit status always decides `paths_unreadable`.
	if ! tr_list="$(mktemp 2>/dev/null)" \
		|| ! git diff-tree --no-commit-id --no-renames --name-only -r -z "${tr_p1}" "${tr_commit}" > "${tr_list}" 2>/dev/null; then
		[ -z "${tr_list}" ] || rm -f "${tr_list}"
		CI_FINAL_MERGE_REF_TOOLING_REFRESH_REASON="paths_unreadable"
		return 2
	fi
	mapfile -d '' -t tr_changed < "${tr_list}"
	rm -f "${tr_list}"
	[ "${#tr_changed[@]}" -gt 0 ] || return 1
	for tr_path in "${tr_changed[@]}"; do
		tr_match=false
		for tr_known in "${CI_FINAL_MERGE_REF_TOOLING_REFRESH_PATHS[@]}"; do
			if [ "${tr_path}" = "${tr_known}" ]; then
				tr_match=true
				break
			fi
		done
		[ "${tr_match}" = "true" ] || return 1
	done
	CI_FINAL_MERGE_REF_TOOLING_REFRESH_PARENT="${tr_p1}"
	return 0
}

# `ci_final_merge_ref_skip_tooling_refresh <base ref> <pin>` (issue #11971):
# walks back over consecutive tooling refreshes from <pin>, at most
# CI_FINAL_MERGE_REF_TOOLING_REFRESH_MAX_STEPS steps. On a skip it sets
# CI_FINAL_MERGE_REF_PIN to the first non-refresh commit; on any failure it
# keeps <pin>. Sets CI_FINAL_MERGE_REF_PIN_SKIP_NOTE (empty when <pin> is not
# a refresh).
ci_final_merge_ref_skip_tooling_refresh()
{
	local sk_base_ref="$1" sk_pin="$2" sk_cur="$2" sk_steps=0 sk_rc=0 sk_reason=""
	CI_FINAL_MERGE_REF_PIN_SKIP_NOTE=""
	while :; do
		sk_rc=0
		ci_final_merge_ref_is_tooling_refresh "${sk_base_ref}" "${sk_cur}" || sk_rc=$?
		[ "${sk_rc}" -eq 0 ] || break
		if [ "${sk_steps}" -ge "${CI_FINAL_MERGE_REF_TOOLING_REFRESH_MAX_STEPS}" ]; then
			sk_reason="too_many_refreshes"
			break
		fi
		sk_cur="${CI_FINAL_MERGE_REF_TOOLING_REFRESH_PARENT}"
		sk_steps=$((sk_steps + 1))
	done
	if [ "${sk_rc}" -eq 2 ]; then
		sk_reason="${CI_FINAL_MERGE_REF_TOOLING_REFRESH_REASON:-parent_unreadable}"
	fi
	if [ -n "${sk_reason}" ]; then
		# Keep today's pin: an intermediate commit is still a refresh.
		echo "CI_FINAL_MERGE_REF: pinned base ${sk_pin} of ${sk_base_ref} is a resolver tooling refresh, but ${sk_reason}; testing it as pinned."
		CI_FINAL_MERGE_REF_PIN_SKIP_NOTE="pin_skip=kept pin_skip_reason=${sk_reason}"
		return 0
	fi
	if [ "${sk_steps}" -gt 0 ]; then
		echo "CI_FINAL_MERGE_REF: pinned base ${sk_pin} of ${sk_base_ref} is a resolver tooling refresh; testing its parent ${sk_cur} (${sk_steps} refresh commit(s) skipped)."
		CI_FINAL_MERGE_REF_PIN="${sk_cur}"
		CI_FINAL_MERGE_REF_PIN_SKIP_NOTE="pin_skip=tooling_refresh pin_from=${sk_pin}"
	fi
	return 0
}

# `ci_final_merge_ref_fetch_error_line <stderr file>` (issue #12950) prints
# the last non-empty line of git's stderr, safe for the public job log:
# control characters removed, URL user info (`user:password@`, `token@`)
# removed, runs of `:` squeezed so no `::` workflow-command marker is left,
# cut at 200 characters; `none` when nothing is left.
ci_final_merge_ref_fetch_error_line()
{
	local el_line=""
	if [ -n "${1:-}" ] && [ -r "$1" ]; then
		el_line="$(tr '\r' '\n' < "$1" 2>/dev/null | LC_ALL=C tr -d '\000-\011\013-\037\177' \
			| sed -E 's#(://)[^/[:space:]]*@#\1#g' | tr -s ':' | awk 'NF { l = $0 } END { print l }' 2>/dev/null || true)"
	fi
	el_line="${el_line:0:200}"
	printf '%s\n' "${el_line:-none}"
}

# `ci_final_merge_ref_merge_locally <base commit> <merge depth>` builds the
# merge of GITHUB_SHA into <base commit> and checks it out. Sets
# CI_FINAL_MERGE_REF_LOCAL_COMMIT / _TREE on success and
# CI_FINAL_MERGE_REF_LOCAL_REASON on failure. Returns 0 (checked out),
# 1 (merge conflict), 2 (could not build: see the reason).
ci_final_merge_ref_merge_locally()
{
	local merge_into="$1" merge_depth="$2" merge_tree_out="" merge_tree_rc=0 local_tree="" local_commit=""
	local mf_attempts=1 mf_attempt=0 mf_rc=0 mf_err_file="" mf_ok=false mf_use_timeout=false mf_git_dir=""
	CI_FINAL_MERGE_REF_LOCAL_COMMIT=""
	CI_FINAL_MERGE_REF_LOCAL_TREE=""
	CI_FINAL_MERGE_REF_LOCAL_REASON=""
	# Issue #12950: retry the fetch only when an earlier fetch of this step
	# worked; otherwise one attempt, so the fetch_unavailable fail-open path
	# gets no slower. stderr goes to a file (not a command substitution), so
	# a remote-helper child that outlives `timeout` cannot hold a pipe open.
	[ "${CI_FINAL_MERGE_REF_FETCHED:-false}" = "true" ] && mf_attempts="${CI_FINAL_MERGE_REF_MERGE_FETCH_ATTEMPTS}"
	command -v timeout >/dev/null 2>&1 && mf_use_timeout=true
	mf_err_file="$(mktemp 2>/dev/null)" || mf_err_file=""
	for (( mf_attempt = 1; mf_attempt <= mf_attempts; mf_attempt++ )); do
		mf_rc=0
		if [ "${mf_use_timeout}" = "true" ]; then
			timeout -k 5 "${CI_FINAL_MERGE_REF_MERGE_FETCH_TIMEOUT_SECONDS}" \
				git fetch --no-tags --quiet --depth="${merge_depth}" origin "${GITHUB_SHA}" "${merge_into}" 2>"${mf_err_file:-/dev/null}" || mf_rc=$?
		else
			git fetch --no-tags --quiet --depth="${merge_depth}" origin "${GITHUB_SHA}" "${merge_into}" 2>"${mf_err_file:-/dev/null}" || mf_rc=$?
		fi
		if [ "${mf_rc}" -eq 0 ]; then
			mf_ok=true
			break
		fi
		echo "CI_FINAL_MERGE_REF_FETCH_RETRY pr=${FINAL_CI_PR_NUMBER:-?} attempt=${mf_attempt} rc=${mf_rc} error=$(ci_final_merge_ref_fetch_error_line "${mf_err_file}")"
		# rc 137: `timeout -k` killed this step's own depth-limited fetch, so
		# git left its shallow.lock behind; drop it after every such attempt
		# (the last one too), so neither a retry nor a later fetch of this job
		# (the definition check, the shallow-checkout steps) meets the stale
		# lock. No other git runs in this step.
		if [ "${mf_rc}" -eq 137 ] && mf_git_dir="$(git rev-parse --git-dir 2>/dev/null)" && [ -n "${mf_git_dir}" ]; then
			rm -f -- "${mf_git_dir}/shallow.lock"
		fi
		if [ "${mf_attempt}" -lt "${mf_attempts}" ]; then
			sleep "${CI_FINAL_MERGE_REF_MERGE_FETCH_WAITS[mf_attempt - 1]:-0}"
		fi
	done
	[ -z "${mf_err_file}" ] || rm -f -- "${mf_err_file}"
	if [ "${mf_ok}" != "true" ]; then
		CI_FINAL_MERGE_REF_LOCAL_REASON="merge_fetch_failed"
		return 2
	fi
	CI_FINAL_MERGE_REF_FETCHED=true
	if ! git merge-base "${merge_into}" "${GITHUB_SHA}" >/dev/null 2>&1; then
		CI_FINAL_MERGE_REF_LOCAL_REASON="merge_base_too_deep"
		return 2
	fi
	# Attributes come from the empty tree, so a `.gitattributes` merge driver
	# (this repository sets `CHANGELOG.md merge=union`) cannot resolve a
	# conflict that GitHub's merge would report: a doubtful merge fails.
	merge_tree_out="$(git -c core.hooksPath=/dev/null --attr-source="${CI_FINAL_MERGE_REF_EMPTY_TREE}" merge-tree --write-tree --no-messages "${merge_into}" "${GITHUB_SHA}" 2>/dev/null)" || merge_tree_rc=$?
	if [ "${merge_tree_rc}" -eq 129 ]; then
		# Usage error: the runner's git predates `--attr-source` (git 2.41),
		# so tell an old git apart from a merge that really failed.
		CI_FINAL_MERGE_REF_LOCAL_REASON="merge_tree_unsupported"
		return 2
	fi
	if [ "${merge_tree_rc}" -eq 1 ]; then
		CI_FINAL_MERGE_REF_LOCAL_REASON="merge_conflict"
		return 1
	fi
	local_tree="$(printf '%s\n' "${merge_tree_out}" | awk 'NR == 1 { print $1 }')"
	if [ "${merge_tree_rc}" -ne 0 ] || ! [[ "${local_tree}" =~ ^[0-9a-f]{40}$ ]]; then
		CI_FINAL_MERGE_REF_LOCAL_REASON="merge_failed"
		return 2
	fi
	local_commit="$(printf 'Final-CI local merge of %s into %s\n' "${GITHUB_SHA}" "${merge_into}" \
		| GIT_AUTHOR_NAME="${CI_FINAL_MERGE_REF_LOCAL_IDENTITY_NAME}" GIT_AUTHOR_EMAIL="${CI_FINAL_MERGE_REF_LOCAL_IDENTITY_EMAIL}" \
			GIT_AUTHOR_DATE="${CI_FINAL_MERGE_REF_LOCAL_DATE}" GIT_COMMITTER_NAME="${CI_FINAL_MERGE_REF_LOCAL_IDENTITY_NAME}" \
			GIT_COMMITTER_EMAIL="${CI_FINAL_MERGE_REF_LOCAL_IDENTITY_EMAIL}" GIT_COMMITTER_DATE="${CI_FINAL_MERGE_REF_LOCAL_DATE}" \
			git -c commit.gpgsign=false -c core.hooksPath=/dev/null commit-tree "${local_tree}" -p "${merge_into}" -p "${GITHUB_SHA}" 2>/dev/null)"
	if ! [[ "${local_commit}" =~ ^[0-9a-f]{40}$ ]]; then
		CI_FINAL_MERGE_REF_LOCAL_REASON="merge_failed"
		return 2
	fi
	if ! git -c core.hooksPath=/dev/null checkout --quiet --detach --force "${local_commit}" 2>/dev/null \
		|| [ "$(git rev-parse HEAD 2>/dev/null)" != "${local_commit}" ] \
		|| [ "$(git rev-parse 'HEAD^{tree}' 2>/dev/null)" != "${local_tree}" ]; then
		CI_FINAL_MERGE_REF_LOCAL_REASON="merge_failed"
		return 2
	fi
	CI_FINAL_MERGE_REF_LOCAL_COMMIT="${local_commit}"
	CI_FINAL_MERGE_REF_LOCAL_TREE="${local_tree}"
	if [ -n "${GITHUB_ENV:-}" ]; then
		echo "CI_FINAL_MERGE_REF_LOCAL_MERGE=${local_commit}" >> "${GITHUB_ENV}"
	fi
	return 0
}

# `ci_final_merge_ref_definition_check <outcome> <base ref> <tested base>
# <pin note>` (issue #11554): run after a success line whose tree is not the
# dispatched head. Returns 1 (after `::error::` and the
# stale_workflow_definition line) when the tested tree's copy of the
# dispatched workflow file differs from the head's; 0 otherwise, including
# the switch off and an unreadable head commit (fail-open).
ci_final_merge_ref_definition_check()
{
	local def_outcome="$1" def_base_ref="$2" def_tested_base="$3" def_pin_note="$4"
	local def_switch="" def_path=".github/workflows/ci.yml" def_head_blob="" def_tested_blob="" def_base_hint="${def_base_ref}"
	# The base_ref_unreadable exit passes `unknown`: name no such branch.
	[ "${def_base_ref}" = "unknown" ] && def_base_hint="its base branch"
	def_switch="$(printf '%s' "${CI_FINAL_MERGE_REF_STALE_DEFINITION_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	case "${def_switch}" in
		true|1|yes|on) ;;
		*) return 0 ;;
	esac
	# Only a validated path under .github/workflows/ is used in a rev-parse.
	if [[ "${GITHUB_WORKFLOW_REF:-}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/(\.github/workflows/[A-Za-z0-9._-]+\.ya?ml)@ ]]; then
		def_path="${BASH_REMATCH[1]}"
	fi
	# The fresh and refreshed paths test a depth-1 merge-ref checkout that
	# may not hold the head commit itself: fetch it once (same origin, no
	# hooks, objects only).
	if ! git cat-file -e "${GITHUB_SHA}^{commit}" 2>/dev/null; then
		git -c core.hooksPath=/dev/null fetch --no-tags --quiet --depth=1 origin "${GITHUB_SHA}" >/dev/null 2>&1 || true
	fi
	if ! git cat-file -e "${GITHUB_SHA}^{commit}" 2>/dev/null; then
		echo "CI_FINAL_MERGE_REF: could not read the head's ${def_path}; workflow definition not compared."
		return 0
	fi
	# An empty value is a file the tree lacks (none at the head means the
	# dispatched workflow came from elsewhere; equal when both lack it).
	def_head_blob="$(git rev-parse --verify --quiet "${GITHUB_SHA}:${def_path}" 2>/dev/null || true)"
	def_tested_blob="$(git rev-parse --verify --quiet "HEAD:${def_path}" 2>/dev/null || true)"
	[[ "${def_head_blob}" =~ ^[0-9a-f]{40}$ ]] || def_head_blob=""
	[[ "${def_tested_blob}" =~ ^[0-9a-f]{40}$ ]] || def_tested_blob=""
	if [ "${def_head_blob}" = "${def_tested_blob}" ]; then
		return 0
	fi
	echo "::error::CI_FINAL_MERGE_REF: this final CI run uses the PR head's ${def_path} (${def_head_blob:-none}), but the tree it tests carries the base's newer copy (${def_tested_blob:-none}). The steps would test the base's scripts against old expectations, so the job stops here; this is not a defect in the PR. Updating the branch from ${def_base_hint} fixes it."
	ci_final_merge_ref_log stale_workflow_definition base_side_changed "base=${def_base_ref} tested_base=${def_tested_base} tested_outcome=${def_outcome} workflow=${def_path} head_blob=${def_head_blob:-none} tested_blob=${def_tested_blob:-none} ${def_pin_note}"
	return 1
}

# `ci_final_merge_ref_default_branch` prints the short name of origin's
# default branch from `git ls-remote --symref origin HEAD` (no API call), or
# nothing and returns 1 when it is unreadable or not a safe ref name.
ci_final_merge_ref_default_branch()
{
	local symref_name=""
	symref_name="$(git ls-remote --symref origin HEAD 2>/dev/null \
		| awk -F '\t' '$2 == "HEAD" && index($1, "ref: refs/heads/") == 1 { print substr($1, 17); exit }')"
	if ! [[ "${symref_name}" =~ ^[A-Za-z0-9._/-]+$ ]] || [[ "${symref_name}" == *..* ]] || [[ "${symref_name}" == -* ]]; then
		return 1
	fi
	printf '%s\n' "${symref_name}"
}

# jq filters of the sync-only check. Every field is non-empty ("-" for a
# missing value), so a tab-split read cannot shift fields; commit subjects
# and file names are JSON-encoded, so no author-controlled tab or newline can
# break a line, and they are only ever compared as strings.
CI_FINAL_MERGE_REF_SYNC_ONLY_RANGE_FILTER='if type == "object" and has("status") then ("H\t\(.status // "-" | tostring)\t\(.total_commits // "-" | tostring)\t\((.commits // []) | length)\t\((.files // []) | length)", ((.commits // [])[] | "C\t\(.sha // "-")\t\((.parents // []) | length)\t\((.parents // [])[1].sha // "-")\t\((.commit.message // "") | split("\n") | (.[0] // "") | tojson)"), ((.files // [])[] | "F\t\(.filename // "" | tojson)", (select(.status == "renamed" and ((.previous_filename // "") != "")) | "F\t\(.previous_filename | tojson)"))) else empty end'
CI_FINAL_MERGE_REF_SYNC_ONLY_DEFAULT_FILTER='if type == "object" and has("status") then ("H\t\(.status // "-" | tostring)\t\(.total_commits // "-" | tostring)\t\((.commits // []) | length)", ((.commits // [])[] | "C\t\(.sha // "-")")) else empty end'
CI_FINAL_MERGE_REF_SYNC_ONLY_FILES_FILTER='if type == "array" then ("A\t\(length)", (.[] | "F\t\(.filename // "" | tojson)", (select(.status == "renamed" and ((.previous_filename // "") != "")) | "F\t\(.previous_filename | tojson)"))) else empty end'

# `ci_final_merge_ref_sync_only <tested_base> <tip> <base ref> <changed_files>
# <checked-out commit>`: the stale-path acceptance described in the header.
# Sets CI_FINAL_MERGE_REF_SYNC_ONLY_DETAIL (first failed condition),
# _COMMITS, _FILES and _TIP (the tip it judged). Returns 0 to accept, 1 to
# reject. The temporary directory is removed here on every return; no EXIT
# trap is set, so a caller's trap is never replaced.
ci_final_merge_ref_sync_only()
{
	local so_work_dir="" so_rc=0
	CI_FINAL_MERGE_REF_SYNC_ONLY_DETAIL=""
	CI_FINAL_MERGE_REF_SYNC_ONLY_COMMITS=""
	CI_FINAL_MERGE_REF_SYNC_ONLY_FILES=""
	CI_FINAL_MERGE_REF_SYNC_ONLY_TIP=""
	if ! so_work_dir="$(mktemp -d 2>/dev/null)" || [ ! -d "${so_work_dir}" ]; then
		CI_FINAL_MERGE_REF_SYNC_ONLY_DETAIL="api_error"
		return 1
	fi
	ci_final_merge_ref_sync_only_check "${so_work_dir}" "$@" || so_rc=$?
	rm -rf -- "${so_work_dir}"
	if [ "${so_rc}" -ne 0 ]; then
		[ -n "${CI_FINAL_MERGE_REF_SYNC_ONLY_DETAIL}" ] || CI_FINAL_MERGE_REF_SYNC_ONLY_DETAIL="api_error"
		return 1
	fi
	return 0
}

# `ci_final_merge_ref_sync_only_fail <detail>` records the first failed
# condition; callers return 1 right after it.
ci_final_merge_ref_sync_only_fail()
{
	CI_FINAL_MERGE_REF_SYNC_ONLY_DETAIL="$1"
	return 0
}

ci_final_merge_ref_sync_only_check()
{
	local so_dir="$1" so_tested_base="$2" so_tip="$3" so_base_ref="$4" so_changed_files="$5" so_checked_out="$6"
	local so_p1="" so_p2="" so_p3="" so_default="" so_kind="" so_status="" so_total="" so_listed="" so_nfiles=""
	local so_sha="" so_pcount="" so_second="" so_subject="" so_sync_subject="" so_pages=0 so_page=0 so_entries=0
	local so_page_count="" so_lines=0 so_range_total=0 so_now_tip=""
	# Pre-checks (all api_error): a readable tip, the original checkout with
	# parents <tested_base> <head>, and a readable default branch.
	if ! [[ "${so_tip}" =~ ^[0-9a-f]{40}$ ]]; then
		so_tip="$(ci_final_merge_ref_tip "${so_base_ref}")"
	fi
	if ! [[ "${so_tip}" =~ ^[0-9a-f]{40}$ ]] || ! [[ "${so_tested_base}" =~ ^[0-9a-f]{40}$ ]] \
		|| ! [[ "${so_checked_out}" =~ ^[0-9a-f]{40}$ ]] || ! [[ "${FINAL_CI_PR_NUMBER:-}" =~ ^[1-9][0-9]*$ ]]; then
		ci_final_merge_ref_sync_only_fail api_error; return 1
	fi
	CI_FINAL_MERGE_REF_SYNC_ONLY_TIP="${so_tip}"
	# A failed local merge can leave HEAD elsewhere; accepting means "keep the
	# original checkout", so restore and verify it.
	if [ "$(git rev-parse HEAD 2>/dev/null)" != "${so_checked_out}" ]; then
		git -c core.hooksPath=/dev/null checkout --quiet --detach --force "${so_checked_out}" >/dev/null 2>&1 || true
	fi
	if [ "$(git rev-parse HEAD 2>/dev/null)" != "${so_checked_out}" ]; then
		ci_final_merge_ref_sync_only_fail api_error; return 1
	fi
	read -r so_p1 so_p2 so_p3 <<< "$(ci_final_merge_ref_parents HEAD)"
	if [ "${so_p1:-}" != "${so_tested_base}" ] || [ "${so_p2:-}" != "${GITHUB_SHA:-}" ] || [ -n "${so_p3:-}" ]; then
		ci_final_merge_ref_sync_only_fail api_error; return 1
	fi
	so_default="$(ci_final_merge_ref_default_branch || true)"
	if [ -z "${so_default}" ]; then
		ci_final_merge_ref_sync_only_fail api_error; return 1
	fi
	# (0) Integration base only: for a default-branch PR every commit in range
	# is a default-branch commit, so (2) would pass vacuously.
	if [ "${so_base_ref}" = "${so_default}" ]; then
		ci_final_merge_ref_sync_only_fail default_base; return 1
	fi
	# (1) Ancestry and a complete range listing.
	ci_final_merge_ref_api "compare/${so_tested_base}...${so_tip}" "${CI_FINAL_MERGE_REF_SYNC_ONLY_RANGE_FILTER}" > "${so_dir}/range" 2>/dev/null || true
	IFS=$'\t' read -r so_kind so_status so_total so_listed so_nfiles < <(grep -m 1 $'^H\t' "${so_dir}/range" 2>/dev/null || true)
	if [ "${so_kind:-}" != "H" ] || ! [[ "${so_total:-}" =~ ^[0-9]{1,9}$ ]] || ! [[ "${so_listed:-}" =~ ^[0-9]{1,9}$ ]] \
		|| ! [[ "${so_nfiles:-}" =~ ^[0-9]{1,9}$ ]]; then
		ci_final_merge_ref_sync_only_fail api_error; return 1
	fi
	if [ "${so_status}" != "ahead" ]; then
		ci_final_merge_ref_sync_only_fail not_ahead; return 1
	fi
	if [ "$((10#${so_total}))" -gt 250 ] || [ "$((10#${so_listed}))" -ne "$((10#${so_total}))" ] || [ "$((10#${so_nfiles}))" -ge 300 ]; then
		ci_final_merge_ref_sync_only_fail truncated; return 1
	fi
	so_range_total=$((10#${so_total}))
	grep $'^C\t' "${so_dir}/range" > "${so_dir}/range_commits" 2>/dev/null || true
	so_lines="$(wc -l < "${so_dir}/range_commits" | tr -d ' ')"
	if [ "${so_lines}" != "$((10#${so_listed}))" ]; then
		ci_final_merge_ref_sync_only_fail api_error; return 1
	fi
	grep $'^F\t' "${so_dir}/range" | cut -f 2- | LC_ALL=C sort -u > "${so_dir}/range_files" 2>/dev/null || true
	# (2) Commit types, against the complete set of default-branch commits.
	ci_final_merge_ref_api "compare/${so_tested_base}...${so_default}" "${CI_FINAL_MERGE_REF_SYNC_ONLY_DEFAULT_FILTER}" > "${so_dir}/default" 2>/dev/null || true
	so_kind="" so_status="" so_total="" so_listed=""
	IFS=$'\t' read -r so_kind so_status so_total so_listed < <(grep -m 1 $'^H\t' "${so_dir}/default" 2>/dev/null || true)
	if [ "${so_kind:-}" != "H" ] || ! [[ "${so_total:-}" =~ ^[0-9]{1,9}$ ]] || ! [[ "${so_listed:-}" =~ ^[0-9]{1,9}$ ]]; then
		ci_final_merge_ref_sync_only_fail api_error; return 1
	fi
	if [ "$((10#${so_total}))" -gt 250 ] || [ "$((10#${so_listed}))" -ne "$((10#${so_total}))" ]; then
		ci_final_merge_ref_sync_only_fail truncated; return 1
	fi
	grep $'^C\t' "${so_dir}/default" | cut -f 2 > "${so_dir}/default_set" 2>/dev/null || true
	if grep -qvE '^[0-9a-f]{40}$' "${so_dir}/default_set"; then
		ci_final_merge_ref_sync_only_fail api_error; return 1
	fi
	# The subject scripts/orchestrate_poll_process.sh writes, JSON-encoded the
	# way the filter encodes subjects (branch names hold no character that
	# JSON escapes).
	so_sync_subject="\"chore: sync ${so_default} into ${so_base_ref}\""
	while IFS=$'\t' read -r so_kind so_sha so_pcount so_second so_subject; do
		if ! [[ "${so_sha}" =~ ^[0-9a-f]{40}$ ]]; then
			ci_final_merge_ref_sync_only_fail api_error; return 1
		fi
		if grep -qxF -- "${so_sha}" "${so_dir}/default_set"; then
			continue
		fi
		if [ "${so_pcount}" = "2" ] && [ "${so_subject}" = "${so_sync_subject}" ] \
			&& [[ "${so_second}" =~ ^[0-9a-f]{40}$ ]] && grep -qxF -- "${so_second}" "${so_dir}/default_set"; then
			continue
		fi
		if [[ "${so_subject}" == '"[ai-merge-resolve]'* ]]; then
			continue
		fi
		ci_final_merge_ref_sync_only_fail foreign_commit; return 1
	done < "${so_dir}/range_commits"
	# (3) No overlap with the PR's complete changed-file list.
	if ! [[ "${so_changed_files}" =~ ^[0-9]{1,9}$ ]]; then
		ci_final_merge_ref_sync_only_fail api_error; return 1
	fi
	so_changed_files=$((10#${so_changed_files}))
	if [ "${so_changed_files}" -gt 3000 ]; then
		ci_final_merge_ref_sync_only_fail too_many_files; return 1
	fi
	so_pages=$(( (so_changed_files + 99) / 100 ))
	: > "${so_dir}/pr_raw"
	for (( so_page = 1; so_page <= so_pages; so_page++ )); do
		if ! ci_final_merge_ref_api "pulls/${FINAL_CI_PR_NUMBER}/files?per_page=100&page=${so_page}" "${CI_FINAL_MERGE_REF_SYNC_ONLY_FILES_FILTER}" > "${so_dir}/page" 2>/dev/null; then
			ci_final_merge_ref_sync_only_fail api_error; return 1
		fi
		so_page_count="$(awk -F '\t' '$1 == "A" { print $2; exit }' "${so_dir}/page")"
		if ! [[ "${so_page_count}" =~ ^[0-9]{1,4}$ ]]; then
			ci_final_merge_ref_sync_only_fail api_error; return 1
		fi
		so_entries=$(( so_entries + 10#${so_page_count} ))
		grep $'^F\t' "${so_dir}/page" >> "${so_dir}/pr_raw" 2>/dev/null || true
	done
	if [ "${so_entries}" -ne "${so_changed_files}" ]; then
		ci_final_merge_ref_sync_only_fail truncated; return 1
	fi
	cut -f 2- "${so_dir}/pr_raw" | LC_ALL=C sort -u > "${so_dir}/pr_files"
	if [ -n "$(LC_ALL=C comm -12 "${so_dir}/range_files" "${so_dir}/pr_files")" ]; then
		ci_final_merge_ref_sync_only_fail file_overlap; return 1
	fi
	# The base can move while the reads above run; commits past the judged tip
	# were never classified, so a moved tip is an incomplete listing
	# (`truncated`) and an unreadable one `api_error`. One `git ls-remote`.
	so_now_tip="$(ci_final_merge_ref_tip "${so_base_ref}")"
	if ! [[ "${so_now_tip}" =~ ^[0-9a-f]{40}$ ]]; then
		ci_final_merge_ref_sync_only_fail api_error; return 1
	fi
	if [ "${so_now_tip}" != "${so_tip}" ]; then
		# Plain diagnostic (not the contractual stale line): tells a moved tip
		# apart from an incomplete compare or files listing, both `truncated`.
		echo "CI_FINAL_MERGE_REF: ${so_base_ref} moved from ${so_tip} to ${so_now_tip} during the sync-only check; not accepting."
		ci_final_merge_ref_sync_only_fail truncated; return 1
	fi
	CI_FINAL_MERGE_REF_SYNC_ONLY_COMMITS="${so_range_total}"
	CI_FINAL_MERGE_REF_SYNC_ONLY_FILES="$(wc -l < "${so_dir}/range_files" | tr -d ' ')"
	return 0
}

ci_final_merge_ref_main()
{
	local depth=1 switch attempts sleep_s base_ref tip first second seen_tips attempt mergeable fetched
	local merge_depth pin pin_note merge_into merge_reason local_rc=0 head_tree fresh_tip deferred_to_pin=false
	local sync_only_tested_base="" sync_only_checked_out="" sync_only_pr_changed_files="" sync_only_pull_line=""
	local sync_only_switch="" sync_only_detail_note=""
	CI_FINAL_MERGE_REF_FETCHED=false
	while [ "$#" -gt 0 ]; do
		case "$1" in
			--depth) depth="${2:-}"; shift 2 ;;
			*) shift ;;
		esac
	done
	{ [[ "${depth}" =~ ^[0-9]{1,2}$ ]] && [ "$((10#${depth}))" -ge 1 ] && [ "$((10#${depth}))" -le 50 ]; } || depth=1
	depth=$((10#${depth}))
	if [ -z "${FINAL_CI_PR_NUMBER:-}" ]; then
		ci_final_merge_ref_log skipped not_final_ci
		return 0
	fi
	switch="$(printf '%s' "${CI_FINAL_MERGE_REF_FRESH_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	case "${switch}" in
		true|1|yes|on) ;;
		*)
			ci_final_merge_ref_log skipped disabled
			return 0
			;;
	esac
	if ! [[ "${FINAL_CI_PR_NUMBER}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${GITHUB_SHA:-}" =~ ^[0-9a-f]{40}$ ]] \
		|| ! [[ "${GITHUB_REPOSITORY:-}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
		ci_final_merge_ref_log skipped invalid_input
		return 0
	fi
	attempts="${CI_FINAL_MERGE_REF_REFRESH_ATTEMPTS:-6}"
	{ [[ "${attempts}" =~ ^[0-9]{1,2}$ ]] && [ "$((10#${attempts}))" -ge 1 ] && [ "$((10#${attempts}))" -le 20 ]; } || attempts=6
	attempts=$((10#${attempts}))
	sleep_s="${CI_FINAL_MERGE_REF_REFRESH_SECONDS:-10}"
	{ [[ "${sleep_s}" =~ ^[0-9]{1,2}$ ]] && [ "$((10#${sleep_s}))" -ge 1 ] && [ "$((10#${sleep_s}))" -le 60 ]; } || sleep_s=10
	sleep_s=$((10#${sleep_s}))
	merge_depth="${CI_FINAL_MERGE_REF_MERGE_DEPTH:-200}"
	{ [[ "${merge_depth}" =~ ^[0-9]{1,4}$ ]] && [ "$((10#${merge_depth}))" -ge 1 ] && [ "$((10#${merge_depth}))" -le 1000 ]; } || merge_depth=200
	merge_depth=$((10#${merge_depth}))
	[ "${merge_depth}" -ge "${depth}" ] || merge_depth="${depth}"

	read -r first second <<< "$(ci_final_merge_ref_parents HEAD)"
	if ! [[ "${first:-}" =~ ^[0-9a-f]{40}$ ]] || [ "${second:-}" != "${GITHUB_SHA}" ]; then
		# Not a two-parent merge of the dispatched head: the shallow-checkout
		# steps fail such a checkout with their own message.
		ci_final_merge_ref_log skipped not_a_merge_of_the_head "tested_base=${first:-none}"
		return 0
	fi
	# The sync-only check at the stale exit needs the tested base as the
	# first parent of the commit actually checked out: the refresh loop
	# reassigns `first` from each re-fetched ref, so keep it separately.
	sync_only_tested_base="${first}"
	sync_only_checked_out="$(git rev-parse HEAD 2>/dev/null || true)"
	# One read gives the base branch and, for that check, `changed_files`.
	sync_only_pull_line="$(ci_final_merge_ref_pull '"\(.base.ref // "")\t\(.changed_files // "" | tostring)"' || true)"
	base_ref="${sync_only_pull_line%%$'\t'*}"
	if [[ "${sync_only_pull_line}" == *$'\t'* ]]; then
		sync_only_pr_changed_files="${sync_only_pull_line#*$'\t'}"
	fi
	if ! [[ "${base_ref}" =~ ^[A-Za-z0-9._/-]+$ ]] || [[ "${base_ref}" == *..* ]] || [[ "${base_ref}" == -* ]]; then
		echo "::warning::CI_FINAL_MERGE_REF: could not read the base branch of PR #${FINAL_CI_PR_NUMBER}; testing the checked-out merge ref unverified."
		ci_final_merge_ref_log skipped base_ref_unreadable "tested_base=${first}"
		ci_final_merge_ref_definition_check skipped unknown "${first}" "" || return 1
		return 0
	fi
	tip="$(ci_final_merge_ref_tip "${base_ref}")"
	if ! [[ "${tip}" =~ ^[0-9a-f]{40}$ ]]; then
		echo "::warning::CI_FINAL_MERGE_REF: could not read the tip of ${base_ref}; testing the checked-out merge ref unverified."
		ci_final_merge_ref_log skipped tip_unreadable "base=${base_ref} tested_base=${first}"
		ci_final_merge_ref_definition_check skipped "${base_ref}" "${first}" "" || return 1
		return 0
	fi
	ci_final_merge_ref_compute_pin "${base_ref}" "${tip}" "${merge_depth}"
	pin="${CI_FINAL_MERGE_REF_PIN}"
	CI_FINAL_MERGE_REF_PIN_SKIP_NOTE=""
	if [ -n "${pin}" ]; then
		# Issue #11971: never pin a resolver tooling refresh commit.
		ci_final_merge_ref_skip_tooling_refresh "${base_ref}" "${pin}"
		pin="${CI_FINAL_MERGE_REF_PIN}"
		pin_note="pin=${pin} pin_source=${CI_FINAL_MERGE_REF_PIN_SOURCE}${CI_FINAL_MERGE_REF_PIN_SKIP_NOTE:+ ${CI_FINAL_MERGE_REF_PIN_SKIP_NOTE}}"
	else
		pin_note="pin=none pin_reason=${CI_FINAL_MERGE_REF_PIN_REASON:-unknown}"
		echo "CI_FINAL_MERGE_REF: could not pin the run's base (${CI_FINAL_MERGE_REF_PIN_REASON:-unknown}); this job tests the live tip of ${base_ref}."
	fi
	merge_into="${pin:-${tip}}"
	if [ "${first}" = "${merge_into}" ]; then
		head_tree="$(git rev-parse 'HEAD^{tree}' 2>/dev/null || echo none)"
		if [ "${first}" = "${tip}" ]; then
			ci_final_merge_ref_log fresh base_tip "base=${base_ref} tested_base=${first} tree=${head_tree} ${pin_note}"
			ci_final_merge_ref_definition_check fresh "${base_ref}" "${first}" "${pin_note}" || return 1
		else
			ci_final_merge_ref_log fresh pinned_base "base=${base_ref} tested_base=${first} tip=${tip} tree=${head_tree} ${pin_note}"
			ci_final_merge_ref_definition_check fresh "${base_ref}" "${first}" "${pin_note}" || return 1
		fi
		return 0
	fi
	if [ "${merge_into}" = "${tip}" ]; then
		merge_reason="not_refreshed"
		echo "CI_FINAL_MERGE_REF: refs/pull/${FINAL_CI_PR_NUMBER}/merge merges ${GITHUB_SHA} into ${first}, but ${base_ref} is at ${tip}; asking GitHub to recompute the merge ref."
		seen_tips=" ${tip} "
		for (( attempt = 1; attempt <= attempts; attempt++ )); do
			mergeable="$(ci_final_merge_ref_pull '.mergeable | tostring' || true)"
			[ -n "${mergeable}" ] || mergeable="unknown"
			if [ "${mergeable}" = "false" ] && [ -n "${pin}" ]; then
				# The cached tip predates GitHub's answer (on attempt 1 it was
				# read before the pin): re-read it, so a conflict GitHub found
				# with a tip that moved past the pin is recognised as such.
				fresh_tip="$(ci_final_merge_ref_tip "${base_ref}")"
				if [[ "${fresh_tip}" =~ ^[0-9a-f]{40}$ ]]; then
					tip="${fresh_tip}"
					seen_tips+="${tip} "
				else
					# Unknown whether GitHub judged the pin or a newer tip: the
					# local merge into the pin decides (a real conflict with the
					# pin still fails as merge_conflict).
					echo "CI_FINAL_MERGE_REF: GitHub reports a conflict but the tip of ${base_ref} could not be re-read; merging into this run's base ${pin} locally to decide."
					deferred_to_pin=true
					break
				fi
			fi
			if [ "${mergeable}" = "false" ] && [ -n "${pin}" ] && [ "${tip}" != "${pin}" ]; then
				# GitHub judged a newer tip than the run's pin: let the local
				# merge into the pin decide, as the run's other jobs do.
				echo "CI_FINAL_MERGE_REF: GitHub reports a conflict with ${base_ref} at ${tip}, past this run's base ${pin}; merging into the pin locally."
				deferred_to_pin=true
				break
			fi
			if [ "${mergeable}" = "false" ]; then
				echo "::error::CI_FINAL_MERGE_REF: PR #${FINAL_CI_PR_NUMBER} no longer merges cleanly into ${base_ref} (${tip}); GitHub cannot refresh refs/pull/${FINAL_CI_PR_NUMBER}/merge. Resolve the conflict with the base; this is not a test failure."
				ci_final_merge_ref_log conflict not_mergeable "base=${base_ref} tested_base=${first} tip=${tip} ${pin_note}"
				return 1
			fi
			sleep "${sleep_s}"
			fetched=false
			if git fetch --no-tags --quiet --depth="${depth}" origin "+refs/pull/${FINAL_CI_PR_NUMBER}/merge:refs/remotes/pull/${FINAL_CI_PR_NUMBER}/merge" 2>/dev/null; then
				fetched=true
				CI_FINAL_MERGE_REF_FETCHED=true
			fi
			tip="$(ci_final_merge_ref_tip "${base_ref}")"
			[[ "${tip}" =~ ^[0-9a-f]{40}$ ]] && seen_tips+="${tip} "
			[ "${fetched}" = "true" ] || continue
			read -r first second <<< "$(ci_final_merge_ref_parents "refs/remotes/pull/${FINAL_CI_PR_NUMBER}/merge")"
			if [ "${second:-}" != "${GITHUB_SHA}" ]; then
				# The PR head moved: a newer final run replaces this one.
				ci_final_merge_ref_log skipped head_moved "base=${base_ref} merged_head=${second:-none}"
				return 0
			fi
			# With a pin, only a merge into the pin keeps the run's jobs on one
			# base; without one, any tip seen during this step is current.
			if [[ "${first:-}" =~ ^[0-9a-f]{40}$ ]] && { [ "${first}" = "${pin:-}" ] || { [ -z "${pin}" ] && [[ "${seen_tips}" == *" ${first} "* ]]; }; }; then
				if git checkout --quiet --detach --force "refs/remotes/pull/${FINAL_CI_PR_NUMBER}/merge"; then
					head_tree="$(git rev-parse 'HEAD^{tree}' 2>/dev/null || echo none)"
					ci_final_merge_ref_log refreshed base_tip "base=${base_ref} tested_base=${first} attempt=${attempt} tree=${head_tree} ${pin_note}"
					ci_final_merge_ref_definition_check refreshed "${base_ref}" "${first}" "${pin_note}" || return 1
					return 0
				fi
				echo "::warning::CI_FINAL_MERGE_REF: could not check out the refreshed merge ref; retrying."
			fi
		done
		if [ "${deferred_to_pin}" != "true" ] && [ "${CI_FINAL_MERGE_REF_FETCHED}" != "true" ]; then
			# No fetch worked (e.g. a private repository and a checkout without
			# persisted credentials): staleness is known but cannot be fixed
			# here, so warn and test the checkout rather than fail a run that
			# may pass.
			echo "::warning::CI_FINAL_MERGE_REF: refs/pull/${FINAL_CI_PR_NUMBER}/merge merges into ${first}, not the tip ${tip:-unknown} of ${base_ref}, and could not be re-fetched; testing the checked-out merge ref."
			ci_final_merge_ref_log skipped fetch_unavailable "base=${base_ref} tested_base=${first} tip=${tip:-none}"
			ci_final_merge_ref_definition_check skipped "${base_ref}" "${first}" "" || return 1
			return 0
		fi
		# Without a pin, merge into the newest tip read (the attempts re-read it).
		if [ -z "${pin}" ] && [[ "${tip}" =~ ^[0-9a-f]{40}$ ]]; then
			merge_into="${tip}"
		fi
		if [ "${deferred_to_pin}" != "true" ]; then
			echo "CI_FINAL_MERGE_REF: GitHub did not recompute refs/pull/${FINAL_CI_PR_NUMBER}/merge after ${attempts} attempt(s) (it still merges into ${first:-unknown}); merging ${GITHUB_SHA} into ${merge_into} locally."
		fi
	else
		merge_reason="pinned_base"
		echo "CI_FINAL_MERGE_REF: this run's base is ${pin}, the tip of ${base_ref} when the run was created; ${base_ref} is now at ${tip} and refs/pull/${FINAL_CI_PR_NUMBER}/merge merges into ${first}, so the job merges ${GITHUB_SHA} into ${pin} locally."
	fi
	ci_final_merge_ref_merge_locally "${merge_into}" "${merge_depth}" || local_rc=$?
	if [ "${local_rc}" -eq 0 ]; then
		ci_final_merge_ref_log merged_locally "${merge_reason}" "base=${base_ref} tested_base=${merge_into} tip=${tip:-none} merge=${CI_FINAL_MERGE_REF_LOCAL_COMMIT} tree=${CI_FINAL_MERGE_REF_LOCAL_TREE} ${pin_note}"
		ci_final_merge_ref_definition_check merged_locally "${base_ref}" "${merge_into}" "${pin_note}" || return 1
		return 0
	fi
	if [ "${local_rc}" -eq 1 ]; then
		echo "::error::CI_FINAL_MERGE_REF: PR #${FINAL_CI_PR_NUMBER} (${GITHUB_SHA}) does not merge cleanly into ${base_ref} at ${merge_into}. Resolve the conflict with the base; this is not a test failure."
		ci_final_merge_ref_log conflict merge_conflict "base=${base_ref} tested_base=${merge_into} tip=${tip:-none} ${pin_note}"
		return 1
	fi
	if [ "${CI_FINAL_MERGE_REF_LOCAL_REASON}" = "merge_fetch_failed" ] && [ "${CI_FINAL_MERGE_REF_FETCHED}" != "true" ]; then
		echo "::warning::CI_FINAL_MERGE_REF: refs/pull/${FINAL_CI_PR_NUMBER}/merge merges into ${first}, not ${merge_into}, and nothing could be fetched; testing the checked-out merge ref."
		ci_final_merge_ref_log skipped fetch_unavailable "base=${base_ref} tested_base=${first} tip=${tip:-none}"
		ci_final_merge_ref_definition_check skipped "${base_ref}" "${first}" "" || return 1
		return 0
	fi
	sync_only_switch="$(printf '%s' "${CI_FINAL_MERGE_REF_SYNC_ONLY_ACCEPT_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	case "${sync_only_switch}" in
		true|1|yes|on)
			if ci_final_merge_ref_sync_only "${sync_only_tested_base}" "${tip:-}" "${base_ref}" "${sync_only_pr_changed_files}" "${sync_only_checked_out}"; then
				echo "CI_FINAL_MERGE_REF: refs/pull/${FINAL_CI_PR_NUMBER}/merge is stale, but ${base_ref} moved from ${sync_only_tested_base} to ${CI_FINAL_MERGE_REF_SYNC_ONLY_TIP} only by syncs of the default branch and [ai-merge-resolve] commits that touch none of the PR's files; testing the checked-out merge."
				ci_final_merge_ref_log stale_accepted sync_only_no_overlap "base=${base_ref} tested_base=${sync_only_tested_base} tip=${CI_FINAL_MERGE_REF_SYNC_ONLY_TIP} commits=${CI_FINAL_MERGE_REF_SYNC_ONLY_COMMITS} files=${CI_FINAL_MERGE_REF_SYNC_ONLY_FILES} ${pin_note}"
				ci_final_merge_ref_definition_check stale_accepted "${base_ref}" "${sync_only_tested_base}" "${pin_note}" || return 1
				if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
					echo "Final CI tested base \`${sync_only_tested_base}\` of \`${base_ref}\`: the ${CI_FINAL_MERGE_REF_SYNC_ONLY_COMMITS} sync commit(s) up to \`${CI_FINAL_MERGE_REF_SYNC_ONLY_TIP}\` touch none of the PR's files (CI_FINAL_MERGE_REF outcome=stale_accepted)." >> "${GITHUB_STEP_SUMMARY}" 2>/dev/null || true
				fi
				return 0
			fi
			sync_only_detail_note=" detail=${CI_FINAL_MERGE_REF_SYNC_ONLY_DETAIL:-api_error}"
			;;
	esac
	if [ "${CI_FINAL_MERGE_REF_LOCAL_REASON}" = "merge_tree_unsupported" ]; then
		echo "::error::CI_FINAL_MERGE_REF: the runner's git does not support --attr-source (git 2.41 or newer is required), so the job could not build the merge of ${GITHUB_SHA} into ${merge_into} (${base_ref}) itself. This is a runner problem, not a defect in the PR."
	else
		echo "::error::CI_FINAL_MERGE_REF: refs/pull/${FINAL_CI_PR_NUMBER}/merge merges into ${first:-unknown}, not ${merge_into} (${base_ref}), and the job could not build the merge itself (${CI_FINAL_MERGE_REF_LOCAL_REASON:-unknown}). This run would test an old base, so it stops here; this is not a defect in the PR. The review sweep updates a head that is behind its base, and the next final run tests the current base."
	fi
	ci_final_merge_ref_log stale "${CI_FINAL_MERGE_REF_LOCAL_REASON:-merge_failed}" "base=${base_ref} tested_base=${first:-none} tip=${tip:-none} ${pin_note}${sync_only_detail_note}"
	return 1
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
	ci_final_merge_ref_main "$@"
fi
