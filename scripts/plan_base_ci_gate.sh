#!/usr/bin/env bash
# scripts/plan_base_ci_gate.sh -- red-base plan auto-approval hold (Phase 2 of
# docs/plans/stuck-backlog-prevention-plan.md, Refs #9421).
#
# Sourced by .github/workflows/plan.yml, step "Auto-approve clear plan"
# (id: auto_approve), immediately before the `/approved [auto-approved-by-plan]`
# post. While the default branch's newest decisive push CI run failed and a
# trusted open ai:workflow-heal issue tracks that workflow on that branch, the
# step holds the approval instead of starting an implement run whose PR would
# inherit the red base.
#
# This file is a library: sourcing it only defines functions and changes no
# `set` options. Executed directly, it prints a usage line and exits 2.
#
# Environment (each with a default here, as well as in the workflow env):
#   RED_BASE_APPROVAL_HOLD_ENABLED  kill switch, default `true`. Unset, empty,
#                                   true/1/yes/on keep it on; false/0/no/off turn
#                                   it off; any other value turns it off with a
#                                   ::warning::.
#   RED_BASE_HOLD_WORKFLOWS         comma-separated workflow paths whose push runs
#                                   decide "red", default `.github/workflows/ci.yml`
#                                   (at most 5 valid entries).
#
# Fail mode: every read fails open (no hold, legacy behaviour). Only a failed
# newest decisive push run that a trusted heal issue tracks holds.
#
# GitHub API cost (§14), only on an approval that is about to be posted: one
# runs read per configured workflow; plus one heal-issues read only when a
# workflow failed; plus one comments read and one post only when holding. No
# retry loop beyond gh_retry.
#
# Log line (stable prefix RED_BASE_APPROVAL_HOLD):
#   RED_BASE_APPROVAL_HOLD outcome=<held|pass|skipped> issue=<n> heal=<N|none>
#     workflow=<path|none> run=<id|none> status=<red|green|pending|unknown> reason=<token>

RED_BASE_HOLD_DEFAULT_WORKFLOWS=".github/workflows/ci.yml"
RED_BASE_HOLD_MAX_WORKFLOWS=5

# Calls `gh api` through the step's gh_retry/_safe_gh_jq when they exist.
_red_base_hold_gh_api()
{
	if type gh_retry >/dev/null 2>&1 && type _safe_gh_jq >/dev/null 2>&1; then
		gh_retry _safe_gh_jq "$@"
	else
		gh api "$@"
	fi
}

# Calls `gh <args>` through the step's gh_retry when it exists (the comments
# read with --paginate and the comment post, which _safe_gh_jq does not cover).
_red_base_hold_gh()
{
	if type gh_retry >/dev/null 2>&1; then
		gh_retry gh "$@"
	else
		gh "$@"
	fi
}

# _red_base_hold_log <outcome> <issue>: prints the one RED_BASE_APPROVAL_HOLD
# line from the RED_BASE_HOLD_* globals.
_red_base_hold_log()
{
	local log_outcome="$1" log_issue="$2"
	[[ "${log_issue}" =~ ^[1-9][0-9]{0,9}$ ]] || log_issue="none"
	echo "RED_BASE_APPROVAL_HOLD outcome=${log_outcome} issue=${log_issue} heal=${RED_BASE_HOLD_HEAL:-none} workflow=${RED_BASE_HOLD_WORKFLOW:-none} run=${RED_BASE_HOLD_RUN_ID:-none} status=${RED_BASE_HOLD_STATUS:-unknown} reason=${RED_BASE_HOLD_REASON:-unknown}"
}

# _red_base_hold_flag_on: returns 0 when the kill switch is on.
_red_base_hold_flag_on()
{
	local flag_value="${RED_BASE_APPROVAL_HOLD_ENABLED-true}"
	flag_value="${flag_value#"${flag_value%%[![:space:]]*}"}"
	flag_value="${flag_value%"${flag_value##*[![:space:]]}"}"
	flag_value="$(printf '%s' "${flag_value}" | tr '[:upper:]' '[:lower:]')"
	case "${flag_value}" in
		''|true|1|yes|on) return 0 ;;
		false|0|no|off) return 1 ;;
		*)
			echo "::warning::RED_BASE_APPROVAL_HOLD_ENABLED has an invalid value; treating the red-base approval hold as off."
			return 1
			;;
	esac
}

# _red_base_hold_workflows: prints the valid, de-duplicated workflow paths from
# RED_BASE_HOLD_WORKFLOWS, one per line, at most RED_BASE_HOLD_MAX_WORKFLOWS.
_red_base_hold_workflows()
{
	local raw_list="${RED_BASE_HOLD_WORKFLOWS-}" entry="" kept_count=0 kept_seen=" "
	local -a raw_entries=()
	[ -n "${raw_list//[[:space:],]/}" ] || raw_list="${RED_BASE_HOLD_DEFAULT_WORKFLOWS}"
	IFS=',' read -r -a raw_entries <<< "${raw_list}"
	for entry in "${raw_entries[@]}"; do
		entry="${entry#"${entry%%[![:space:]]*}"}"
		entry="${entry%"${entry##*[![:space:]]}"}"
		[ -n "${entry}" ] || continue
		if ! [[ "${entry}" =~ ^\.github/workflows/[A-Za-z0-9_.-]{1,100}\.ya?ml$ ]] || [[ "${entry}" == *..* ]]; then
			echo "::warning::RED_BASE_HOLD_WORKFLOWS: ignoring an entry that is not a .github/workflows/<file>.yml path." >&2
			continue
		fi
		case "${kept_seen}" in
			*" ${entry} "*)
				echo "::warning::RED_BASE_HOLD_WORKFLOWS: ignoring duplicate entry ${entry}." >&2
				continue
				;;
		esac
		if [ "${kept_count}" -ge "${RED_BASE_HOLD_MAX_WORKFLOWS}" ]; then
			echo "::warning::RED_BASE_HOLD_WORKFLOWS: ignoring ${entry}; at most ${RED_BASE_HOLD_MAX_WORKFLOWS} workflows are read." >&2
			continue
		fi
		kept_seen="${kept_seen}${entry} "
		kept_count=$((kept_count + 1))
		printf '%s\n' "${entry}"
	done
}

# red_base_approval_hold_check <repo> <default_branch> <issue_number> <labels_json> [heal_route]
#
# Sets RED_BASE_HOLD_STATUS, RED_BASE_HOLD_REASON, RED_BASE_HOLD_RED,
# RED_BASE_HOLD_HEAL, RED_BASE_HOLD_WORKFLOW and RED_BASE_HOLD_RUN_ID, logs one
# RED_BASE_APPROVAL_HOLD line, and returns 0 to hold or 1 not to hold. It never
# exits, and no error makes it return 0.
# shellcheck disable=SC2034 # the RED_BASE_HOLD_* globals are read by the caller.
red_base_approval_hold_check()
{
	local hold_repo="${1-}" hold_branch="${2-}" hold_issue="${3-}" hold_labels="${4-[]}" hold_heal_route="${5-false}"
	local workflow_path="" workflow_file="" branch_encoded="" runs_json="" run_state="" run_conclusion="" run_id=""
	local any_unknown="false" any_pending="false" heal_listing="" heal_number="" heal_failed="false"
	local -a hold_workflows=() failed_workflows=() failed_run_ids=()
	local failed_index=0

	RED_BASE_HOLD_STATUS="unknown"
	RED_BASE_HOLD_REASON="unknown"
	RED_BASE_HOLD_RED="false"
	RED_BASE_HOLD_HEAL="none"
	RED_BASE_HOLD_WORKFLOW="none"
	RED_BASE_HOLD_RUN_ID="none"

	if ! _red_base_hold_flag_on; then
		RED_BASE_HOLD_REASON="disabled"
		_red_base_hold_log skipped "${hold_issue}"
		return 1
	fi
	if [ "${hold_heal_route}" = "true" ] \
		|| printf '%s' "${hold_labels}" | jq -e 'type == "array" and any(.[]?; . == "ai:workflow-heal")' >/dev/null 2>&1; then
		RED_BASE_HOLD_REASON="heal_issue_exempt"
		_red_base_hold_log skipped "${hold_issue}"
		return 1
	fi
	if ! [[ "${hold_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] \
		|| ! [[ "${hold_branch}" =~ ^[A-Za-z0-9._/-]{1,200}$ ]] || [[ "${hold_branch}" == *..* ]] \
		|| ! [[ "${hold_issue}" =~ ^[1-9][0-9]{0,9}$ ]]; then
		RED_BASE_HOLD_REASON="input_invalid"
		_red_base_hold_log pass "${hold_issue}"
		return 1
	fi
	mapfile -t hold_workflows < <(_red_base_hold_workflows)
	if [ "${#hold_workflows[@]}" -eq 0 ]; then
		RED_BASE_HOLD_REASON="no_workflows"
		_red_base_hold_log pass "${hold_issue}"
		return 1
	fi

	branch_encoded="${hold_branch//\//%2F}"
	for workflow_path in "${hold_workflows[@]}"; do
		workflow_file="${workflow_path##*/}"
		run_state=""
		# per_page=30 (one call either way): a burst of cancelled push runs must not
		# push the newest success/failure off the page and read as "pending".
		if runs_json="$(_red_base_hold_gh_api "repos/${hold_repo}/actions/workflows/${workflow_file}/runs?branch=${branch_encoded}&event=push&status=completed&per_page=30" 2>/dev/null)"; then
			run_state="$(printf '%s' "${runs_json}" | jq -r '
				if type != "object" or (.workflow_runs | type) != "array" then error("bad_listing") else . end
				| [.workflow_runs[] | select(type == "object") | select((.conclusion // "") | IN("success", "failure"))]
				| sort_by(.created_at // "") | last
				| if . == null then "pending" else "\(.conclusion) \(.id // "" | tostring)" end' 2>/dev/null | tail -n1)" || run_state=""
		fi
		run_conclusion="${run_state%% *}"
		case "${run_conclusion}" in
			success) ;;
			pending) any_pending="true" ;;
			failure)
				run_id="${run_state#* }"
				[[ "${run_id}" =~ ^[1-9][0-9]{0,19}$ ]] || run_id="none"
				failed_workflows+=("${workflow_path}")
				failed_run_ids+=("${run_id}")
				;;
			*) any_unknown="true" ;;
		esac
	done

	if [ "${#failed_workflows[@]}" -eq 0 ]; then
		if [ "${any_unknown}" = "true" ]; then
			RED_BASE_HOLD_STATUS="unknown"
			RED_BASE_HOLD_REASON="runs_lookup_failed"
		elif [ "${any_pending}" = "true" ]; then
			RED_BASE_HOLD_STATUS="pending"
			RED_BASE_HOLD_REASON="no_completed_run"
		else
			RED_BASE_HOLD_STATUS="green"
			RED_BASE_HOLD_REASON="base_green"
		fi
		_red_base_hold_log pass "${hold_issue}"
		return 1
	fi

	# The heal-issue match is the one triage_base_failure_heal_issue uses in
	# scripts/check_failure_triage.sh (#9272), which cannot be sourced.
	if ! heal_listing="$(_red_base_hold_gh_api -X GET "repos/${hold_repo}/issues" \
		-f state=open -f labels=ai:workflow-heal -f sort=created -f direction=asc -F per_page=100 2>/dev/null)" \
		|| ! printf '%s' "${heal_listing}" | jq -e 'type == "array"' >/dev/null 2>&1; then
		heal_failed="true"
	fi
	if [ "${heal_failed}" = "true" ]; then
		RED_BASE_HOLD_STATUS="unknown"
		RED_BASE_HOLD_REASON="heal_lookup_failed"
		RED_BASE_HOLD_WORKFLOW="${failed_workflows[0]}"
		RED_BASE_HOLD_RUN_ID="${failed_run_ids[0]}"
		_red_base_hold_log pass "${hold_issue}"
		return 1
	fi
	for failed_index in "${!failed_workflows[@]}"; do
		heal_number="$(printf '%s' "${heal_listing}" | jq -r \
			--arg source "<!-- workflow-failure-heal:source=${hold_repo}#run -->" \
			--arg workflow "<!-- workflow-failure-heal:workflow=${failed_workflows[${failed_index}]} -->" \
			--arg target "- **Target branch:** \`${hold_branch}\`" '
			[ .[]
				| select(type == "object")
				| select(.pull_request == null)
				| select((.author_association // "") as $a | ["OWNER", "MEMBER", "COLLABORATOR"] | index($a))
				| select(
					([(.body // "" | tostring) | split("\n")[] | rtrimstr("\r")]) as $l
					| ($l[3] // "") == $source
					and ($l[0:7] | index($workflow)) != null
					and ($l | index($target)) != null)
				| .number ]
			| first // empty' 2>/dev/null | tail -n1)" || heal_number=""
		if [[ "${heal_number}" =~ ^[1-9][0-9]{0,9}$ ]]; then
			RED_BASE_HOLD_STATUS="red"
			RED_BASE_HOLD_REASON="base_ci_red"
			RED_BASE_HOLD_RED="true"
			RED_BASE_HOLD_HEAL="${heal_number}"
			RED_BASE_HOLD_WORKFLOW="${failed_workflows[${failed_index}]}"
			RED_BASE_HOLD_RUN_ID="${failed_run_ids[${failed_index}]}"
			_red_base_hold_log held "${hold_issue}"
			return 0
		fi
	done
	RED_BASE_HOLD_STATUS="pending"
	RED_BASE_HOLD_REASON="failure_untracked"
	RED_BASE_HOLD_WORKFLOW="${failed_workflows[0]}"
	RED_BASE_HOLD_RUN_ID="${failed_run_ids[0]}"
	_red_base_hold_log pass "${hold_issue}"
	return 1
}

# red_base_approval_hold_comment <repo> <issue_number> <default_branch>
#
# Posts one hold comment ending with `<!-- ai:red-base-approval-hold:v1 heal=<N> -->`
# after a held red_base_approval_hold_check. Skips the post when a trusted
# comment newer than the newest plan comment already carries the same marker;
# a failed comments read posts anyway. A failed post only warns; a hold never
# turns into an approval.
red_base_approval_hold_comment()
{
	local comment_repo="${1-}" comment_issue="${2-}" comment_branch="${3-}"
	local comment_heal="${RED_BASE_HOLD_HEAL:-none}" comment_workflow="${RED_BASE_HOLD_WORKFLOW:-none}" comment_run="${RED_BASE_HOLD_RUN_ID:-none}"
	local comment_marker="" comments_json="" duplicate="false" hold_body="" run_line=""
	if ! [[ "${comment_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] \
		|| ! [[ "${comment_issue}" =~ ^[1-9][0-9]{0,9}$ ]] \
		|| ! [[ "${comment_branch}" =~ ^[A-Za-z0-9._/-]{1,200}$ ]] || [[ "${comment_branch}" == *..* ]] \
		|| ! [[ "${comment_heal}" =~ ^[1-9][0-9]{0,9}$ ]] \
		|| ! [[ "${comment_workflow}" =~ ^\.github/workflows/[A-Za-z0-9_.-]{1,100}\.ya?ml$ ]] || [[ "${comment_workflow}" == *..* ]]; then
		echo "::warning::Red-base approval hold comment not posted for issue #${comment_issue//[^0-9]/}: invalid input."
		return 1
	fi
	[[ "${comment_run}" =~ ^[1-9][0-9]{0,19}$ ]] || comment_run="none"
	comment_marker="<!-- ai:red-base-approval-hold:v1 heal=${comment_heal} -->"
	if comments_json="$(_red_base_hold_gh api --paginate "repos/${comment_repo}/issues/${comment_issue}/comments?per_page=100" 2>/dev/null | jq -s -c 'add // []' 2>/dev/null)"; then
		duplicate="$(printf '%s' "${comments_json}" | jq -r --arg marker "${comment_marker}" '
			def trusted: ((.user.login // "" | test("\\[bot\\]$")) or ((.author_association // "") | IN("OWNER", "MEMBER", "COLLABORATOR")));
			def event_key: [(.created_at // ""), ((.id // .databaseId // 0) | tonumber? // 0)];
			def is_plan: ((.body // "") | test("(^|\n)\\s*implementation\\s+plan\\b"; "i"));
			(map(select(trusted and is_plan)) | max_by(event_key)) as $plan
			| any(.[]; trusted and ((.body // "") | contains($marker))
				and (if $plan == null then true else (event_key > ($plan | event_key)) end))' 2>/dev/null)" || duplicate="false"
	else
		echo "::warning::Could not read comments on issue #${comment_issue} to de-duplicate the red-base approval hold comment; posting it."
	fi
	if [ "${duplicate}" = "true" ]; then
		echo "Red-base approval hold already reported for issue #${comment_issue}; not posting another comment."
		return 0
	fi
	if [ "${comment_run}" != "none" ]; then
		run_line="failed (run ${GITHUB_SERVER_URL:-https://github.com}/${comment_repo}/actions/runs/${comment_run})"
	else
		run_line="failed"
	fi
	hold_body="**Automatic approval held: CI on \`${comment_branch}\` is red.**"$'\n\n'
	hold_body+="The plan is ready. The newest \`${comment_workflow}\` push run on \`${comment_branch}\` ${run_line}, and workflow-heal issue #${comment_heal} tracks it, so no automatic \`/approved\` was posted. A pull request started now would inherit the red base and fail CI."$'\n\n'
	hold_body+="Stall recovery re-checks base CI before it approves, and a maintainer can reply \`/approved\` to start now. \`RED_BASE_APPROVAL_HOLD_ENABLED=false\` turns the hold off."$'\n\n'
	hold_body+="${comment_marker}"
	if ! _red_base_hold_gh api "repos/${comment_repo}/issues/${comment_issue}/comments" -f body="${hold_body}" >/dev/null 2>&1; then
		echo "::warning::Could not post the red-base approval hold comment for issue #${comment_issue}."
	fi
	return 0
}

# ---------------------------------------------------------------------------
# Pipeline work-in-progress cap (second check at the same two call sites).
#
# Nothing else limits how many pipeline pull requests are in review and CI at
# once. Each one costs a reviewer panel, a security audit and a full CI run
# per head, so a burst of approved plans saturates the account's runner pool
# and every pull request then waits on every other one. While
# PIPELINE_WIP_CAP or more issues are in flight, an automatic `/approved` is
# held: the issue stays at ai:awaiting-approval and the poller's stall
# recovery approves it on a later tick, once a slot is free. A human
# `/approved` is never held.
#
# In flight = open pull requests whose head is `ai/issue-<N>` in this
# repository, plus open issues labelled ai:implementing (an implement run that
# has not opened its pull request yet). The issue being checked never counts
# against itself, so a re-run of work that is already in flight is not held.
#
# Never held (they jump the queue): a heal issue for red default-branch CI
# (label ai:workflow-heal plus a `<!-- workflow-failure-heal:red-main-group=`
# header line), the heal route, any issue labelled ai:priority
# (PIPELINE_WIP_CAP_ALWAYS_EXEMPT_LABELS, #11447), and any issue carrying a
# label listed in PIPELINE_WIP_CAP_EXEMPT_LABELS.
#
# Also never held (#11356): a security-audit follow-up of a pull request that
# is already open, because it finishes work that is already in flight instead
# of starting new work. It needs all of: the ai:security label, a first body
# line starting with `<!-- ai:security-finding:`, exactly one
# `- Pull request: #N` line, and N among the open same-repository pull
# requests of the in-flight pulls read (PIPELINE_WIP_OPEN_PR_CACHE). Anything
# else fails closed (the normal cap decision applies). The check runs after
# the in-flight read, so a failed or truncated read still passes as
# in_flight_lookup_failed. Reason token: security_followup_of_in_flight_pr.
#
# Also never held (#12469), by the same stance and after the same read: a
# follow-up that only finishes the work of an open same-repository pull
# request N (_pipeline_wip_cap_inflight_followup). Either a review-unreachable
# findings issue routed onto N's head branch (exactly one
# `<!-- AI_REVIEW_UNREACHABLE_ROUTE pr=N route=pr_branch blocking=B -->` line
# with B > 0, directly below the pipeline `- **Target branch:**` line, plus
# exactly one `<!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr=N -->` line), or a
# check-failure triage issue (label ai:check-triage, body lines 1-4 exactly
# the fp=<64 hex>, gen=<digits>, root=<64 hex> and
# `<!-- check-failure-triage:pr=N -->` header that
# scripts/resolve_integration_ref.sh fullmatches after CRLF normalisation (no
# padding), exactly
# one `check-failure-triage:pr=` line, and no
# `<!-- check-failure-triage:base=<ref> -->` line, #9674). N must be among the open
# same-repository pull requests (PIPELINE_WIP_OPEN_PR_CACHE); anything else
# fails closed. Reason token: followup_of_in_flight_pr.
#
# Environment (each with a default here, as well as in the workflow env):
#   PIPELINE_WIP_CAP                non-negative integer; 0 turns the cap off.
#                                   Unset or empty: 5 in
#                                   shubhodeep1/coding-workflows, 0 elsewhere.
#                                   Any other value turns it off with a
#                                   ::warning::.
#   PIPELINE_WIP_CAP_EXEMPT_LABELS  comma-separated labels that are never
#                                   held, default
#                                   `ai:comprehensive-test-pending,ai:priority`.
#                                   `ai:priority` is the merge-train priority
#                                   label (#10048), so pipeline-queue fixes are
#                                   not held by the backlog they fix (#11390).
#                                   A set value replaces the default list
#                                   only: `ai:priority`
#                                   (PIPELINE_WIP_CAP_ALWAYS_EXEMPT_LABELS) is
#                                   always added to it (#11447). The cap
#                                   itself has one off switch,
#                                   PIPELINE_WIP_CAP=0.
#   PIPELINE_WIP_IDLE_PR_HOURS      non-negative integer hours, default 24 when
#                                   unset or empty; 0 turns idle-PR exclusion
#                                   off (#12602). Any other value uses 24 with
#                                   one ::warning::.
#   PIPELINE_WIP_IDLE_PR_LABELS     comma-separated PR labels that mark a stuck
#                                   PR, default
#                                   `ai:review-blocked,ai:blocked,ai:needs-human,
#                                   ai:merge-lease-wait,ai:destructive-blocked,
#                                   ai:scope-blocked` when blank (#12602;
#                                   lease-wait and hold labels added by #12676).
#   PIPELINE_WIP_MAX_HOLD_HOURS     non-negative integer hours, default 72 when
#                                   unset or empty; 0 turns aged release off
#                                   (#12602). Any other value uses 72 with one
#                                   ::warning::.
#   PIPELINE_WIP_AGED_OVERFLOW      non-negative integer, default 2 when unset
#                                   or empty: an aged release may take in-flight
#                                   up to PIPELINE_WIP_CAP + this value; 0 means
#                                   free slots only, so no aged release (#12602).
#                                   Any other value uses 2 with one ::warning::.
#
# Idle pull requests (#12602): an open same-repository `ai/issue-<N>` pull
# request that carries a label from PIPELINE_WIP_IDLE_PR_LABELS and whose
# `updated_at` is at least PIPELINE_WIP_IDLE_PR_HOURS old does not count as
# in flight, and neither does an ai:implementing issue N behind it. Both
# fields come from the open-pulls read already made. A missing, unparseable
# or future `updated_at` keeps the PR counting (fail safe toward the legacy
# count). Idle PRs stay in PIPELINE_WIP_OPEN_PR_CACHE, so the #11356 and
# #12469 follow-up exemptions still see them, and an issue whose own PR is
# idle still passes as already_in_flight. A lease waiter
# (ai:merge-lease-wait) or a PR parked on a hold label keeps counting until it
# has gone the idle-hours window without an update (#12676). The hold comment
# names the idle labels and the window when idle-PR exclusion is on.
#
# Aged holds (#12602): when in-flight has reached the cap, the oldest entry of
# the held queue (the first `.queue` entry not in flight) whose hold time
# (`held_at`) is at least PIPELINE_WIP_MAX_HOLD_HOURS old passes as
# aged_release while in-flight is below PIPELINE_WIP_CAP +
# PIPELINE_WIP_AGED_OVERFLOW. At most one aged release per process
# (PIPELINE_WIP_AGED_RELEASE_ISSUE is a shell global, so each
# orchestrate_poll_process.sh or plan.yml process of one tick can grant its
# own, and the combined in-flight count can pass cap + overflow until implement
# labels those issues ai:implementing or opens their pull requests); the check
# reserves the slot itself (pipeline_wip_cap_note_start). Before granting it,
# the check merges the ai:implementing listing into the in-flight set
# (_pipeline_wip_cap_union_implementing; the in-flight read skips that listing
# at the cap), so issues earlier releases approved count toward cap + overflow
# once implement has labelled them; a failed read keeps the cap_reached hold.
# A failed or truncated queue read
# (queue null or queue_partial) never grants it, so the legacy cap_reached
# hold applies. Priority-exempt issues keep counting toward in-flight. Queue
# entries whose own PR is idle (PIPELINE_WIP_IDLE_CACHE) are skipped like
# in-flight ones when the queue head and the entries ahead are counted. In
# the poller, an aged release still goes through the #12365 stale-plan check
# (_plan_wip_held_stale_replan): with the defaults (72 h hold, 48 h plan age)
# the first aged release re-plans the issue, which keeps its queue place
# through the stale-replan marker's held_at, and the fresh plan is approved
# by a later aged release or free slot.
#
# Also never held (#11006): an issue that an open, trusted release-blocker
# heal issue waits on (labels ai:workflow-heal + ai:waiting-on-dependency, a
# `- **Blocker reason:** ` body line, and a newest trusted
# AI_DEPENDENCY_WAIT_V1 marker with kind=issue naming this repository and the
# issue). Reason token: release_blocker_dependency.
#
# FIFO queue (#11006): an open ai:awaiting-approval issue whose newest trusted
# `<!-- ai:pipeline-wip-cap-hold:v1 -->` comment is newer than its newest
# trusted plan comment, with no later trusted `/approved`, is queued at that
# comment's time. With a free slot, an issue is still held (reason
# queue_waiting) while in-flight + queued issues ahead of it (older holds that
# are not in flight; every entry for a fresh plan) reach the cap, so a free
# slot goes to the oldest held issue first.
#
# Release on a later exempt label (#11690): a held issue that later gains an
# exempt label (by a person, or ai:priority inherited from a tracking issue
# labelled ai:comprehensive-test-pending) is released by the poller on its
# next tick: pipeline_wip_cap_exempt_release_check decides, with no read, and
# the poller then runs every other plan gate before it posts `/approved`.
# Log line (stable prefix PIPELINE_WIP_CAP_EXEMPT_RELEASE):
#   PIPELINE_WIP_CAP_EXEMPT_RELEASE outcome=<release|stay> issue=<n>
#     reason=<exempt|not_exempt|paused>
#   (the poller adds outcome=approved and outcome=post_failed).
#
# Fail mode: every read fails open (no hold).
#
# GitHub API cost (§14): one open-pulls read; plus one ai:implementing issues
# read only when the pulls alone are under the cap, or (#12602), at or above
# it, once per process when an aged release is about to be granted; plus one GraphQL call
# (held queue + release-blocker dependencies, _pipeline_wip_cap_load_queue)
# once the decision needs it; plus one comments read and one post only when
# holding (the poller passes the comments it already has, so it skips the
# read). The poller reads the in-flight set and the queue once per process
# (PIPELINE_WIP_IN_FLIGHT_CACHE, PIPELINE_WIP_QUEUE_CACHE) and adds each issue
# it approves, so one tick cannot hand the same free slot to several issues.
# The security follow-up check (#11356) and the in-flight follow-up check
# (#12469) reuse the open-pulls read and add no call. Idle-PR exclusion
# (#12602) reuses the open-pulls read and aged release reuses the queue
# GraphQL cache and the existing ai:implementing read: no new kind of call.
#
# Log line (stable prefix PIPELINE_WIP_CAP):
#   PIPELINE_WIP_CAP outcome=<held|pass|skipped> issue=<n> in_flight=<n|unknown>
#     cap=<n> reason=<token> [idle_excluded=<n>]
#   reasons: disabled, input_invalid, priority_exempt, in_flight_lookup_failed,
#   already_in_flight, cap_reached, slot_free, queue_waiting (held),
#   release_blocker_dependency (skipped), security_followup_of_in_flight_pr
#   (pass), followup_of_in_flight_pr (pass, #12469), aged_release (pass,
#   #12602).
#   idle_excluded=<n> (#12602) is appended last, only when the in-flight set
#   was read in this check with PIPELINE_WIP_IDLE_PR_HOURS above 0; with the
#   switch off the line is unchanged.
#
# Log line (stable prefix PIPELINE_WIP_CAP_EXEMPT, #11447), printed once per
# process by pipeline_wip_cap_hold_check after the disabled and input checks:
#   PIPELINE_WIP_CAP_EXEMPT effective=<comma-separated labels> source=<var|default>
#   source=default when PIPELINE_WIP_CAP_EXEMPT_LABELS is blank or lists the
#   same labels as the default; source=var otherwise, so an override that
#   drops a label shows up in the log.
#
# Stale held plans (#12365): a plan that waited behind the cap for days may
# describe work the base already holds. pipeline_wip_cap_held_plan_age (pure,
# no GitHub read) returns 0 when the issue carries a current trusted hold
# marker (pipeline_wip_cap_hold_marked) and its newest trusted plan comment is
# at least WIP_HELD_PLAN_MAX_AGE_HOURS old. The poller's
# _plan_auto_approval_gate then re-plans the issue once (label ai:planning plus
# an /answer with `<!-- ai:wip-held-stale-replan:v1 issue=<n> held_at=<iso> -->`)
# instead of posting `/approved`.
#   WIP_HELD_PLAN_MAX_AGE_HOURS     non-negative integer hours, default 48 when
#                                   unset or empty; 0 turns the check off; any
#                                   other value uses 48 with one ::warning::.
# Place-keeping: _pipeline_wip_cap_load_queue reads a trusted stale re-plan
# marker for the same issue that is older than the current hold marker, and
# when its held_at is a valid UTC ISO-8601 time earlier than that hold marker,
# queues the issue at held_at, so the re-plan keeps its original FIFO place.
# A missing or invalid held_at keeps the hold marker's time. No extra read, so
# the place is kept only while the re-plan marker is among the issue's last 40
# comments (the queue query's window); a marker followed by a trusted
# /approved before the current hold belongs to an earlier cycle and is ignored.
# Log line (stable prefix PIPELINE_WIP_CAP_STALE_PLAN, printed by the poller):
#   PIPELINE_WIP_CAP_STALE_PLAN outcome=<replan|fresh|age_unknown|disabled|already_replanned|
#     phase_capped|replan_label_failed|replan_comment_failed|replan_comment_confirmed>
#     issue=<n> age_hours=<n|unknown> max_age_hours=<n>

PIPELINE_WIP_CAP_SOURCE_REPO="shubhodeep1/coding-workflows"
PIPELINE_WIP_CAP_SOURCE_REPO_DEFAULT=10
PIPELINE_WIP_CAP_DEFAULT_EXEMPT_LABELS="ai:comprehensive-test-pending,ai:priority"
# #11447: always exempt, added to the configured or default list. A set
# PIPELINE_WIP_CAP_EXEMPT_LABELS (e.g. one written before #11390) cannot drop
# it; PIPELINE_WIP_CAP=0 stays the only off switch.
PIPELINE_WIP_CAP_ALWAYS_EXEMPT_LABELS="ai:priority"
# Effective exempt list and its source (var|default), set by
# _pipeline_wip_cap_exempt_resolve; "true" once the list has been logged.
PIPELINE_WIP_CAP_EXEMPT_EFFECTIVE=""
PIPELINE_WIP_CAP_EXEMPT_SOURCE=""
PIPELINE_WIP_CAP_EXEMPT_LOGGED=""
PIPELINE_WIP_CAP_HOLD_MARKER="<!-- ai:pipeline-wip-cap-hold:v1 -->"
# Sorted JSON array of in-flight issue numbers, or empty when not read yet.
PIPELINE_WIP_IN_FLIGHT_CACHE=""
# Sorted JSON array of open same-repository PR numbers from the in-flight
# pulls read, or empty when not read yet (#11356).
PIPELINE_WIP_OPEN_PR_CACHE=""
# {"queue":[{"number":n,"held_at":"<iso>"}...],"queue_partial":null|[...],
#  "rb_deps":[n...]} once read.
PIPELINE_WIP_QUEUE_CACHE=""
# "" (not read yet) | loaded | failed; a failed read is not repeated.
PIPELINE_WIP_QUEUE_STATE=""
# Queued issues ahead of the checked issue on a queue_waiting hold.
PIPELINE_WIP_HOLD_QUEUED="0"
# Labels that pause stall recovery (ai:needs-human plus
# STALL_RECOVERY_LATCH_LABELS in scripts/orchestrate_lib.py): a held issue
# carrying one is never released automatically, so it takes no queue place
# (#11006 review; e.g. stall-recovery exhaustion adds ai:needs-human but keeps
# ai:awaiting-approval).
# Issue #11770: ai:owner-approval-required is also listed. It is phase-scoped,
# not a stall latch: a plan that waits for the owner's own /approved is never
# released automatically, so it must not take a queue place either.
# Issue #12365: stale held-plan check (pipeline_wip_cap_held_plan_age).
PIPELINE_WIP_STALE_PLAN_DEFAULT_MAX_AGE=48
PIPELINE_WIP_STALE_PLAN_MARKER_PREFIX="<!-- ai:wip-held-stale-replan:v1 "
# Age in whole hours of the newest trusted plan comment ("unknown" when not
# computed) and the effective WIP_HELD_PLAN_MAX_AGE_HOURS (0 = off).
PIPELINE_WIP_STALE_PLAN_AGE_HOURS="unknown"
PIPELINE_WIP_STALE_PLAN_MAX_AGE="${PIPELINE_WIP_STALE_PLAN_DEFAULT_MAX_AGE}"
# "true" once the invalid-value warning has been printed in this process.
PIPELINE_WIP_STALE_PLAN_WARNED=""
# Issue #12602: idle-PR exclusion and aged-hold release defaults.
PIPELINE_WIP_IDLE_PR_DEFAULT_HOURS=24
# #12676: lease waiters and PRs parked on a hold label are idle too (after the
# same PIPELINE_WIP_IDLE_PR_HOURS wait).
PIPELINE_WIP_IDLE_PR_DEFAULT_LABELS="ai:review-blocked,ai:blocked,ai:needs-human,ai:merge-lease-wait,ai:destructive-blocked,ai:scope-blocked"
PIPELINE_WIP_MAX_HOLD_DEFAULT_HOURS=72
PIPELINE_WIP_AGED_OVERFLOW_DEFAULT=2
# Idle PR count from the in-flight read ("" = not computed or switch off), the
# idle issue numbers (JSON array, "" when not read), and the idle count for
# the current check's log line.
PIPELINE_WIP_IDLE_EXCLUDED=""
PIPELINE_WIP_IDLE_CACHE=""
PIPELINE_WIP_HOLD_IDLE_EXCLUDED=""
# Issue granted the one aged release of this process ("" = none yet).
PIPELINE_WIP_AGED_RELEASE_ISSUE=""
# "true" once the ai:implementing listing is merged into
# PIPELINE_WIP_IN_FLIGHT_CACHE in this process (#12602): at or above the cap
# _pipeline_wip_cap_load_in_flight skips it, so an aged release reads it first.
PIPELINE_WIP_IMPLEMENTING_READ=""
# Space-separated variable names already warned about (one warning each).
PIPELINE_WIP_STARVATION_WARNED=""
# Value resolved by _pipeline_wip_cap_int_setting.
PIPELINE_WIP_INT_SETTING_VALUE=""
PIPELINE_WIP_QUEUE_PAUSED_LABELS_JSON='["ai:needs-human","ai:destructive-blocked","ai:scope-blocked","ai:workflow-heal-escalated","ai:owner-approval-required"]'

# Shared jq definitions over REST-shaped comments ({id, created_at, body,
# author_association, user.login}): trusted author, event order, plan comment.
PIPELINE_WIP_TRUSTED_JQ_DEFS='
	def trusted: ((.user.login // "" | test("\\[bot\\]$")) or ((.author_association // "") | IN("OWNER", "MEMBER", "COLLABORATOR")));
	def event_key: [(.created_at // ""), ((.id // .databaseId // 0) | tonumber? // 0)];
	def is_plan: ((.body // "") | test("(^|\n)\\s*implementation\\s+plan\\b"; "i"));
	def is_approved: ((.body // "") | test("\\A\\s*/approved(\\s|\\z)"));
'

# Issue #12372: a workflow-heal plan that plan.yml held as outside the heal
# scope (an `ai:automation-path-plan-hold:v1` marker with reason
# `heal_scope_plan_out_of_scope`) is refused by implement's commit guard
# (out_of_heal_scope), so the poller must not auto-approve it and it must not
# take a WIP queue place. Other heal_scope_* reasons (check_unavailable,
# unverified, plan_paths_missing) are not refused by implement as such, and
# plan.yml advises `/approved` for them, so they keep today's behaviour.
# Used after PIPELINE_WIP_TRUSTED_JQ_DEFS (trusted, event_key, is_plan).
# heal_scope_hold($issue) runs over a REST-shaped comments array and returns
# {id, reason, source, key} for the newest trusted hold marker for issue
# $issue (a string) with reason heal_scope_plan_out_of_scope that is newer than the newest
# trusted plan comment (or any such marker when no plan comment exists), or
# null. The marker regex and the plan rule are copied word for word from
# scripts/implement_approval_hold_preflight.sh (and plan.yml).
PIPELINE_HEAL_SCOPE_HOLD_JQ_DEFS='
	def heal_scope_hold_marker: ((.body // "") | (capture("<!-- ai:automation-path-plan-hold:v1 issue=(?<issue>[0-9]+) reason=(?<reason>[a-z_]+) source=(?<source>[a-z]+) paths=(?<paths>[A-Za-z0-9+/=]*) -->") // null));
	def heal_scope_hold($issue):
		(map(select(type == "object" and trusted and is_plan)) | max_by(event_key)) as $hsh_plan
		| [ .[] | select(type == "object" and trusted) | . as $hsh_c | heal_scope_hold_marker as $hsh_m
			| select($hsh_m != null and $hsh_m.issue == $issue and $hsh_m.reason == "heal_scope_plan_out_of_scope")
			| select($hsh_plan == null or (($hsh_c | event_key) > ($hsh_plan | event_key)))
			| {id: (($hsh_c.id // $hsh_c.databaseId // 0) | tostring), reason: $hsh_m.reason, source: $hsh_m.source,
				key: ($hsh_c | event_key)} ]
		| max_by(.key);
'
# Set by pipeline_heal_scope_hold_active on a hold (#12372).
PIPELINE_HEAL_SCOPE_HOLD_ID=""
PIPELINE_HEAL_SCOPE_HOLD_REASON=""
PIPELINE_HEAL_SCOPE_HOLD_SOURCE=""

# One GraphQL call, two aliased issue listings (held queue + release-blocker
# dependency waits). Variables go through -f, never into the query text.
# shellcheck disable=SC2016 # $owner/$name are GraphQL variables, not shell.
_PIPELINE_WIP_QUEUE_QUERY='query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    held: issues(labels: ["ai:awaiting-approval"], states: OPEN, first: 100) {
      pageInfo { hasNextPage }
      nodes { number labels(first: 30) { pageInfo { hasNextPage } nodes { name } }
        comments(last: 40) { nodes { databaseId createdAt body authorAssociation author { login } } } }
    }
    waiting: issues(labels: ["ai:waiting-on-dependency"], states: OPEN, first: 50) {
      pageInfo { hasNextPage }
      nodes { number body authorAssociation author { login } labels(first: 30) { nodes { name } }
        comments(last: 30) { nodes { databaseId createdAt body authorAssociation author { login } } } }
    }
  }
}'

# _pipeline_wip_cap_log <outcome> <issue>: prints the one PIPELINE_WIP_CAP line
# from the PIPELINE_WIP_HOLD_* globals.
_pipeline_wip_cap_log()
{
	local wip_log_outcome="$1" wip_log_issue="$2"
	[[ "${wip_log_issue}" =~ ^[1-9][0-9]{0,9}$ ]] || wip_log_issue="none"
	local wip_log_idle=""
	# #12602: appended last, only when this check read the in-flight set with
	# idle-PR exclusion on; otherwise the line is unchanged.
	if [[ "${PIPELINE_WIP_HOLD_IDLE_EXCLUDED:-}" =~ ^[0-9]{1,6}$ ]]; then
		wip_log_idle=" idle_excluded=${PIPELINE_WIP_HOLD_IDLE_EXCLUDED}"
	fi
	echo "PIPELINE_WIP_CAP outcome=${wip_log_outcome} issue=${wip_log_issue} in_flight=${PIPELINE_WIP_HOLD_IN_FLIGHT:-unknown} cap=${PIPELINE_WIP_HOLD_CAP:-0} reason=${PIPELINE_WIP_HOLD_REASON:-unknown}${wip_log_idle}"
}

# _pipeline_wip_cap_int_setting <var_name> <default> <max_digits> (#12602):
# sets PIPELINE_WIP_INT_SETTING_VALUE to the non-negative integer in the named
# variable (surrounding spaces ignored), or to <default> when it is unset or
# empty. Any other value uses <default> and prints one
# `::warning::<VAR> has an invalid value; using <default>.` on stderr per
# variable per process. Must run in the caller's shell (not in $(...)) so the
# warning is printed once. Always returns 0.
_pipeline_wip_cap_int_setting()
{
	local wis_name="${1-}" wis_default="${2-0}" wis_digits="${3-6}" wis_raw=""
	PIPELINE_WIP_INT_SETTING_VALUE="${wis_default}"
	[[ "${wis_name}" =~ ^[A-Z_][A-Z0-9_]{0,63}$ ]] || return 0
	[[ "${wis_digits}" =~ ^[1-9]$ ]] || wis_digits=6
	wis_raw="${!wis_name-}"
	wis_raw="${wis_raw#"${wis_raw%%[![:space:]]*}"}"
	wis_raw="${wis_raw%"${wis_raw##*[![:space:]]}"}"
	[ -n "${wis_raw}" ] || return 0
	if [[ "${wis_raw}" =~ ^[0-9]{1,${wis_digits}}$ ]]; then
		PIPELINE_WIP_INT_SETTING_VALUE="$(( 10#${wis_raw} ))"
		return 0
	fi
	case " ${PIPELINE_WIP_STARVATION_WARNED} " in
		*" ${wis_name} "*) ;;
		*)
			PIPELINE_WIP_STARVATION_WARNED="${PIPELINE_WIP_STARVATION_WARNED:+${PIPELINE_WIP_STARVATION_WARNED} }${wis_name}"
			echo "::warning::${wis_name} has an invalid value; using ${wis_default}." >&2
			;;
	esac
	return 0
}

# _pipeline_wip_cap_idle_labels_json (#12602): prints the idle-PR label list
# (PIPELINE_WIP_IDLE_PR_LABELS, or the default when it holds only spaces and
# commas) as a JSON array of trimmed, non-empty, unique strings built by jq
# from raw input, so no label text reaches a jq filter. Prints nothing and
# returns 1 when jq fails.
_pipeline_wip_cap_idle_labels_json()
{
	local wil_raw="${PIPELINE_WIP_IDLE_PR_LABELS-}"
	[ -n "${wil_raw//[[:space:],]/}" ] || wil_raw="${PIPELINE_WIP_IDLE_PR_DEFAULT_LABELS}"
	printf '%s' "${wil_raw}" | jq -Rsc 'split(",") | map(gsub("^\\s+|\\s+$"; "")) | map(select(. != ""))
		| reduce .[] as $l ([]; if any(.[]; . == $l) then . else . + [$l] end)' 2>/dev/null
}

# pipeline_wip_cap_value <repo>: prints the effective cap (0 = off).
pipeline_wip_cap_value()
{
	local wip_value_repo="${1-}" wip_value_raw="${PIPELINE_WIP_CAP-}"
	wip_value_raw="${wip_value_raw#"${wip_value_raw%%[![:space:]]*}"}"
	wip_value_raw="${wip_value_raw%"${wip_value_raw##*[![:space:]]}"}"
	if [ -z "${wip_value_raw}" ]; then
		if [ "${wip_value_repo}" = "${PIPELINE_WIP_CAP_SOURCE_REPO}" ]; then
			printf '%s\n' "${PIPELINE_WIP_CAP_SOURCE_REPO_DEFAULT}"
		else
			printf '0\n'
		fi
		return 0
	fi
	if [[ "${wip_value_raw}" =~ ^[0-9]{1,4}$ ]]; then
		printf '%s\n' "$(( 10#${wip_value_raw} ))"
		return 0
	fi
	echo "::warning::PIPELINE_WIP_CAP has an invalid value; treating the work-in-progress cap as off." >&2
	printf '0\n'
}

# _pipeline_wip_cap_exempt_resolve: sets PIPELINE_WIP_CAP_EXEMPT_EFFECTIVE to
# the configured list (PIPELINE_WIP_CAP_EXEMPT_LABELS, or the default when it
# holds only spaces and commas) followed by
# PIPELINE_WIP_CAP_ALWAYS_EXEMPT_LABELS, trimmed, without empty entries or
# duplicates (first seen order), and PIPELINE_WIP_CAP_EXEMPT_SOURCE to
# `default` (variable blank, or the same labels as the default) or `var`.
# Must run in the caller's shell, not in $(...). Always returns 0. When jq
# fails, the plain `<configured>,<always>` string is stored only so the log
# line stays readable; it is approximate (untrimmed, may repeat a label, and
# `source` comes from a raw string comparison). It does NOT keep ai:priority
# exempt: the membership check in _pipeline_wip_cap_exempt is `jq -e` too, so
# without jq no label is exempt and the cap fails open through the in-flight
# read, which also needs jq (same as before #11447).
_pipeline_wip_cap_exempt_resolve()
{
	local wip_resolve_var="${PIPELINE_WIP_CAP_EXEMPT_LABELS-}" wip_resolve_configured="" wip_resolve_out=""
	wip_resolve_configured="${wip_resolve_var}"
	[ -n "${wip_resolve_configured//[[:space:],]/}" ] || wip_resolve_configured="${PIPELINE_WIP_CAP_DEFAULT_EXEMPT_LABELS}"
	if wip_resolve_out="$(jq -rn --arg configured "${wip_resolve_configured}" --arg always "${PIPELINE_WIP_CAP_ALWAYS_EXEMPT_LABELS}" \
		--arg var "${wip_resolve_var}" --arg default "${PIPELINE_WIP_CAP_DEFAULT_EXEMPT_LABELS}" '
		def labels: split(",") | map(gsub("^\\s+|\\s+$"; "")) | map(select(. != ""));
		def first_seen: reduce .[] as $l ([]; if any(.[]; . == $l) then . else . + [$l] end);
		(($configured | labels) + ($always | labels) | first_seen | join(",")) as $effective
		| (if ($var | labels) == [] or (($var | labels | unique) == ($default | labels | unique)) then "default" else "var" end) as $source
		| "\($source) \($effective)"' 2>/dev/null)" && [ -n "${wip_resolve_out}" ]; then
		PIPELINE_WIP_CAP_EXEMPT_SOURCE="${wip_resolve_out%% *}"
		PIPELINE_WIP_CAP_EXEMPT_EFFECTIVE="${wip_resolve_out#* }"
		return 0
	fi
	PIPELINE_WIP_CAP_EXEMPT_EFFECTIVE="${wip_resolve_configured},${PIPELINE_WIP_CAP_ALWAYS_EXEMPT_LABELS}"
	if [ -z "${wip_resolve_var//[[:space:],]/}" ] || [ "${wip_resolve_var}" = "${PIPELINE_WIP_CAP_DEFAULT_EXEMPT_LABELS}" ]; then
		PIPELINE_WIP_CAP_EXEMPT_SOURCE="default"
	else
		PIPELINE_WIP_CAP_EXEMPT_SOURCE="var"
	fi
	return 0
}

# _pipeline_wip_cap_exempt_log_once: prints one
# `PIPELINE_WIP_CAP_EXEMPT effective=<labels> source=<var|default>` line per
# process (stdout, like _pipeline_wip_cap_log). Control characters are removed
# from the logged value only. Always returns 0.
_pipeline_wip_cap_exempt_log_once()
{
	local wip_exempt_log_value=""
	[ "${PIPELINE_WIP_CAP_EXEMPT_LOGGED:-}" != "true" ] || return 0
	PIPELINE_WIP_CAP_EXEMPT_LOGGED="true"
	_pipeline_wip_cap_exempt_resolve
	wip_exempt_log_value="$(printf '%s' "${PIPELINE_WIP_CAP_EXEMPT_EFFECTIVE}" | tr -d '[:cntrl:]')" || wip_exempt_log_value=""
	echo "PIPELINE_WIP_CAP_EXEMPT effective=${wip_exempt_log_value:-none} source=${PIPELINE_WIP_CAP_EXEMPT_SOURCE:-default}"
	return 0
}

# _pipeline_wip_cap_exempt <labels_json> <issue_body> <heal_route> [repo issue_number]:
# returns 0 when the issue is in a class that is never held. With the
# optional repo and issue number it also applies the release-blocker
# dependency rule (one GraphQL read, cached); pipeline_wip_cap_hold_check
# calls the cheap three-argument form first and that rule only once a hold
# decision needs the queue.
_pipeline_wip_cap_exempt()
{
	local wip_exempt_labels="${1-[]}" wip_exempt_body="${2-}" wip_exempt_heal_route="${3-false}"
	local wip_exempt_repo="${4-}" wip_exempt_issue="${5-}"
	if [ -n "${wip_exempt_repo}" ] && [ -n "${wip_exempt_issue}" ]; then
		_pipeline_wip_cap_exempt "${wip_exempt_labels}" "${wip_exempt_body}" "${wip_exempt_heal_route}" && return 0
		_pipeline_wip_cap_rb_dependency "${wip_exempt_repo}" "${wip_exempt_issue}"
		return $?
	fi
	local wip_exempt_list="" wip_exempt_line=""
	[ "${wip_exempt_heal_route}" != "true" ] || return 0
	# #11447: the configured (or default) list plus the always-exempt labels.
	_pipeline_wip_cap_exempt_resolve
	wip_exempt_list="${PIPELINE_WIP_CAP_EXEMPT_EFFECTIVE}"
	if printf '%s' "${wip_exempt_labels}" | jq -e --arg list "${wip_exempt_list}" '
			($list | split(",") | map(gsub("^\\s+|\\s+$"; "")) | map(select(. != ""))) as $exempt
			| type == "array" and any(.[]?; . as $l | ($l | type) == "string" and ($exempt | index($l)) != null)' >/dev/null 2>&1; then
		return 0
	fi
	printf '%s' "${wip_exempt_labels}" | jq -e 'type == "array" and any(.[]?; . == "ai:workflow-heal")' >/dev/null 2>&1 || return 1
	# Same rule as parse_red_main_group_marker in scripts/workflow_failure_heal.py:
	# only the leading run of heal header lines is read.
	while IFS= read -r wip_exempt_line || [ -n "${wip_exempt_line}" ]; do
		wip_exempt_line="${wip_exempt_line%$'\r'}"
		[[ "${wip_exempt_line}" == "<!-- workflow-failure-heal:"* ]] || break
		if [[ "${wip_exempt_line}" =~ ^\<\!--\ workflow-failure-heal:red-main-group=[0-9a-f]+\ --\>$ ]]; then
			return 0
		fi
	done <<< "${wip_exempt_body}"
	return 1
}

# _pipeline_wip_cap_security_followup <labels_json> <issue_body>: returns 0
# when the issue is a security-audit follow-up of an open pull request
# (#11356): label ai:security, first body line starting with
# `<!-- ai:security-finding:`, exactly one `- Pull request: #N` line (the
# _PLAN_SECURITY_PR_LINE_RE shape in scripts/orchestrate_lib.py, positive N
# only) before the `## Findings` heading, and N in PIPELINE_WIP_OPEN_PR_CACHE.
# The body author is not checked: the ai:security label is the trust anchor
# (the cap is a throughput control, not an authorization boundary). Returns 1 otherwise, including
# when the open-PR set was never read (fails closed). The body is untrusted:
# it is only pattern-matched, and N reaches jq through --argjson after the
# anchored regex.
_pipeline_wip_cap_security_followup()
{
	local wsf_labels="${1-[]}" wsf_body="${2-}" wsf_line="" wsf_first="true" wsf_candidates=0 wsf_pr=""
	local wsf_pr_re='^[[:space:]]*-[[:space:]]*Pull request:[[:space:]]*#([1-9][0-9]{0,9})[[:space:]]*$'
	local wsf_candidate_re='^[[:space:]]*-[[:space:]]*Pull request:'
	[ -n "${PIPELINE_WIP_OPEN_PR_CACHE}" ] || return 1
	printf '%s' "${wsf_labels}" | jq -e 'type == "array" and any(.[]?; . == "ai:security")' >/dev/null 2>&1 || return 1
	while IFS= read -r wsf_line || [ -n "${wsf_line}" ]; do
		wsf_line="${wsf_line%$'\r'}"
		if [ "${wsf_first}" = "true" ]; then
			wsf_first="false"
			[[ "${wsf_line}" == "<!-- ai:security-finding:"* ]] || return 1
			continue
		fi
		# The trusted header ends at `## Findings` (scripts/security_audit.sh);
		# model-written finding prose after it is not scanned.
		[[ "${wsf_line}" == "## Findings"* ]] && break
		[[ "${wsf_line}" =~ ${wsf_candidate_re} ]] || continue
		wsf_candidates=$((wsf_candidates + 1))
		[ "${wsf_candidates}" -eq 1 ] || return 1
		if [[ "${wsf_line}" =~ ${wsf_pr_re} ]]; then
			wsf_pr="${BASH_REMATCH[1]}"
		else
			return 1
		fi
	done <<< "${wsf_body}"
	[ "${wsf_first}" = "false" ] || return 1
	[[ "${wsf_pr}" =~ ^[1-9][0-9]{0,9}$ ]] || return 1
	printf '%s' "${PIPELINE_WIP_OPEN_PR_CACHE}" | jq -e --argjson n "${wsf_pr}" 'type == "array" and index($n) != null' >/dev/null 2>&1
}

# _pipeline_wip_cap_inflight_followup <labels_json> <issue_body>: returns 0
# when the issue only finishes work on an open same-repository pull request
# N (#12469), in one of two shapes:
#   A. a review-unreachable findings issue routed onto PR N's head branch:
#      exactly one body line containing AI_REVIEW_UNREACHABLE_ROUTE, which is
#      `<!-- AI_REVIEW_UNREACHABLE_ROUTE pr=N route=pr_branch blocking=B -->`
#      (UNREACHABLE_ROUTE_MARKER_RE in scripts/dependency_wait_resume.py) with
#      B > 0, directly below the pipeline `- **Target branch:** \`<head>\``
#      line (both writers, scripts/review_apply_fixes.sh and _routed_body,
#      write that pair), plus exactly one
#      `<!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr=N -->` line for the same N.
#      Labels are not checked (these issues carry only ai:clarification).
#   B. a check-failure triage issue: label ai:check-triage, body lines 1-4
#      exactly `<!-- check-failure-triage:fp=<64 hex> -->`,
#      `<!-- check-failure-triage:gen=<digits> -->`,
#      `<!-- check-failure-triage:root=<64 hex> -->` and
#      `<!-- check-failure-triage:pr=N -->`, the header
#      scripts/resolve_integration_ref.sh fullmatches after turning CRLF into
#      LF (no padding on those lines, so a body the resolver refuses as
#      marker_invalid fails closed here too), exactly one line containing
#      `check-failure-triage:pr=` (so a lone marker quoted further down fails
#      closed), and no
#      `<!-- check-failure-triage:base=<ref> -->` line: a base-keyed triage
#      issue (#9674) is resolved to the default branch, so its fix opens a new
#      pull request instead of finishing PR N.
# N must be in PIPELINE_WIP_OPEN_PR_CACHE. Returns 1 otherwise, including
# when the open-PR set was never read (fails closed). Same trust stance as
# _pipeline_wip_cap_security_followup: the body is untrusted and only
# pattern-matched, N reaches jq through --argjson after an anchored regex,
# and the "exactly one" counts make injected extra markers fail closed.
_pipeline_wip_cap_inflight_followup()
{
	local wif_labels="${1-[]}" wif_body="${2-}" wif_line="" wif_prev="" wif_first="true" wif_pr=""
	local wif_route_count=0 wif_route_pr="" wif_route_blocking=""
	local wif_followup_count=0 wif_followup_pr=""
	local wif_triage_first="false" wif_triage_count=0 wif_triage_pr="" wif_triage_base="false" wif_lineno=0
	local wif_triage_hdr_ok="true"
	local wif_route_re='^<!-- AI_REVIEW_UNREACHABLE_ROUTE pr=([1-9][0-9]{0,9}) route=pr_branch blocking=([0-9]{1,6}) -->$'
	# shellcheck disable=SC2016 # the backticks are literal Markdown, not command substitution.
	local wif_target_re='^- \*\*Target branch:\*\* `[^`]+`$'
	local wif_followup_re='^<!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr=([1-9][0-9]{0,9}) -->$'
	local wif_triage_fp_re='^<!-- check-failure-triage:fp=[0-9a-f]{64} -->$'
	local wif_triage_pr_re='^<!-- check-failure-triage:pr=([1-9][0-9]{0,9}) -->$'
	local wif_triage_gen_re='^<!-- check-failure-triage:gen=[0-9]+ -->$'
	local wif_triage_root_re='^<!-- check-failure-triage:root=[0-9a-f]{64} -->$'
	[ -n "${PIPELINE_WIP_OPEN_PR_CACHE}" ] || return 1
	while IFS= read -r wif_line || [ -n "${wif_line}" ]; do
		wif_lineno=$((wif_lineno + 1))
		# The resolver turns CRLF into LF before its header fullmatch, so strip one CR.
		wif_line="${wif_line%$'\r'}"
		if [ "${wif_first}" = "true" ]; then
			wif_first="false"
			[[ "${wif_line}" =~ ${wif_triage_fp_re} ]] && wif_triage_first="true"
		fi
		if { [ "${wif_lineno}" -eq 2 ] && ! [[ "${wif_line}" =~ ${wif_triage_gen_re} ]]; } \
			|| { [ "${wif_lineno}" -eq 3 ] && ! [[ "${wif_line}" =~ ${wif_triage_root_re} ]]; }; then
			wif_triage_hdr_ok="false"
		fi
		if [[ "${wif_line}" == *"AI_REVIEW_UNREACHABLE_ROUTE"* ]]; then
			wif_route_count=$((wif_route_count + 1))
			# Target-branch pair first, so BASH_REMATCH holds the route marker's groups.
			if [[ "${wif_prev}" =~ ${wif_target_re} ]] && [[ "${wif_line}" =~ ${wif_route_re} ]]; then
				wif_route_pr="${BASH_REMATCH[1]}"
				wif_route_blocking="${BASH_REMATCH[2]}"
			fi
		fi
		if [[ "${wif_line}" == *"AI_REVIEW_UNREACHABLE_FOLLOWUP pr="* ]]; then
			wif_followup_count=$((wif_followup_count + 1))
			if [[ "${wif_line}" =~ ${wif_followup_re} ]]; then
				wif_followup_pr="${BASH_REMATCH[1]}"
			fi
		fi
		if [[ "${wif_line}" == *"check-failure-triage:pr="* ]]; then
			wif_triage_count=$((wif_triage_count + 1))
			if [ "${wif_lineno}" -eq 4 ] && [[ "${wif_line}" =~ ${wif_triage_pr_re} ]]; then
				wif_triage_pr="${BASH_REMATCH[1]}"
			fi
		fi
		# #9674 base-keyed header: the fix goes to the default branch in a new PR.
		[[ "${wif_line}" == *"check-failure-triage:base="* ]] && wif_triage_base="true"
		wif_prev="${wif_line}"
	done <<< "${wif_body}"
	if [ "${wif_route_count}" -eq 1 ] && [[ "${wif_route_pr}" =~ ^[1-9][0-9]{0,9}$ ]] \
		&& [[ "${wif_route_blocking}" =~ ^[0-9]{1,6}$ ]] && [ "$((10#${wif_route_blocking}))" -gt 0 ] \
		&& [ "${wif_followup_count}" -eq 1 ] && [ "${wif_followup_pr}" = "${wif_route_pr}" ]; then
		wif_pr="${wif_route_pr}"
	elif [ "${wif_triage_first}" = "true" ] && [ "${wif_triage_hdr_ok}" = "true" ] \
		&& [ "${wif_triage_count}" -eq 1 ] && [ "${wif_triage_base}" = "false" ] \
		&& [[ "${wif_triage_pr}" =~ ^[1-9][0-9]{0,9}$ ]] \
		&& printf '%s' "${wif_labels}" | jq -e 'type == "array" and any(.[]?; . == "ai:check-triage")' >/dev/null 2>&1; then
		wif_pr="${wif_triage_pr}"
	else
		return 1
	fi
	[[ "${wif_pr}" =~ ^[1-9][0-9]{0,9}$ ]] || return 1
	printf '%s' "${PIPELINE_WIP_OPEN_PR_CACHE}" | jq -e --argjson n "${wif_pr}" 'type == "array" and index($n) != null' >/dev/null 2>&1
}

# _pipeline_wip_cap_load_in_flight <repo> <cap>: fills
# PIPELINE_WIP_IN_FLIGHT_CACHE (unless already set) and returns 0, or returns 1
# when a read failed or the pulls listing may be truncated.
_pipeline_wip_cap_load_in_flight()
{
	local wip_load_repo="$1" wip_load_cap="$2" wip_load_pulls="" wip_load_issues="" wip_load_set=""
	local wip_load_parsed="" wip_load_open_prs="" wip_load_idle_hours="" wip_load_idle_labels="" wip_load_idle=""
	[ -z "${PIPELINE_WIP_IN_FLIGHT_CACHE}" ] || return 0
	# #12602: idle-PR exclusion inputs (0 hours = off, the legacy count).
	_pipeline_wip_cap_int_setting PIPELINE_WIP_IDLE_PR_HOURS "${PIPELINE_WIP_IDLE_PR_DEFAULT_HOURS}" 6
	wip_load_idle_hours="${PIPELINE_WIP_INT_SETTING_VALUE}"
	[[ "${wip_load_idle_hours}" =~ ^[0-9]+$ ]] || wip_load_idle_hours="0"
	wip_load_idle_labels="[]"
	if [ "${wip_load_idle_hours}" -gt 0 ]; then
		wip_load_idle_labels="$(_pipeline_wip_cap_idle_labels_json)" || wip_load_idle_labels=""
		if ! printf '%s' "${wip_load_idle_labels}" | jq -e 'type == "array"' >/dev/null 2>&1; then
			# No usable label list: no PR can be idle (legacy count).
			wip_load_idle_labels="[]"
		fi
	fi
	if ! wip_load_pulls="$(_red_base_hold_gh_api "repos/${wip_load_repo}/pulls?state=open&per_page=100" 2>/dev/null)"; then
		return 1
	fi
	# One jq pass: the in-flight issue numbers (unchanged) and, for the
	# security follow-up exemption (#11356), the open same-repository PR numbers.
	# #12602: an ai/issue-<N> PR with an idle label and an updated_at at least
	# idle_hours old goes to `idle` instead of `in_flight` (open_prs unchanged).
	wip_load_parsed="$(printf '%s' "${wip_load_pulls}" | jq -c --arg repo "${wip_load_repo}" \
		--argjson idle_hours "${wip_load_idle_hours}" --argjson idle_labels "${wip_load_idle_labels}" '
		def iso_epoch: if type != "string" or length > 64 then null
			else ((sub("\\.[0-9]+"; "") | sub("[+-]00:00$"; "Z") | fromdateiso8601?) // null) end;
		def idle_pr: $idle_hours > 0
			and ([(.labels // [])[]? | (if type == "object" then .name else . end) | strings]
				| any(. as $l | ($idle_labels | index($l)) != null))
			and ((.updated_at | iso_epoch) as $t | $t != null and $t <= now and (now - $t) >= ($idle_hours * 3600));
		if type != "array" then error("bad_listing") else . end
		| if length >= 100 then error("truncated") else . end
		| [.[] | select(type == "object")
			| select(((.head.repo.full_name // "") | ascii_downcase) == ($repo | ascii_downcase))] as $same
		| [$same[] | select((.head.ref // "") | test("^ai/issue-[1-9][0-9]{0,9}$"))
			| {n: (.head.ref | sub("^ai/issue-"; "") | tonumber), idle: idle_pr}] as $ai
		| ([$ai[] | select(.idle | not) | .n] | unique) as $busy
		| {in_flight: $busy,
			open_prs: ([$same[] | .number | numbers | select(. > 0 and . == floor)] | unique),
			idle: (([$ai[] | select(.idle) | .n] | unique) - $busy)}' 2>/dev/null | tail -n1)" || wip_load_parsed=""
	[ -n "${wip_load_parsed}" ] || return 1
	wip_load_idle="$(printf '%s' "${wip_load_parsed}" | jq -c '.idle | if type == "array" then . else error("bad") end' 2>/dev/null)" || wip_load_idle=""
	[ -n "${wip_load_idle}" ] || return 1
	wip_load_set="$(printf '%s' "${wip_load_parsed}" | jq -c '.in_flight | if type == "array" then . else error("bad") end' 2>/dev/null)" || wip_load_set=""
	wip_load_open_prs="$(printf '%s' "${wip_load_parsed}" | jq -c '.open_prs | if type == "array" then . else error("bad") end' 2>/dev/null)" || wip_load_open_prs=""
	[ -n "${wip_load_set}" ] || return 1
	if [ "$(printf '%s' "${wip_load_set}" | jq -r 'length' 2>/dev/null || echo 0)" -lt "${wip_load_cap}" ]; then
		if ! wip_load_issues="$(_red_base_hold_gh_api -X GET "repos/${wip_load_repo}/issues" \
			-f state=open -f labels=ai:implementing -F per_page=100 2>/dev/null)"; then
			return 1
		fi
		# #12602: the issue behind an idle PR is not added back by its label.
		wip_load_set="$(printf '%s' "${wip_load_issues}" | jq -c --argjson pulls "${wip_load_set}" --argjson idle "${wip_load_idle}" '
			if type != "array" then error("bad_listing") else . end
			| (($pulls + [.[] | select(type == "object") | select(.pull_request == null) | .number | numbers]) - $idle) | unique' 2>/dev/null | tail -n1)" || wip_load_set=""
		[ -n "${wip_load_set}" ] || return 1
		PIPELINE_WIP_IMPLEMENTING_READ="true"
	fi
	PIPELINE_WIP_IN_FLIGHT_CACHE="${wip_load_set}"
	PIPELINE_WIP_OPEN_PR_CACHE="${wip_load_open_prs}"
	PIPELINE_WIP_IDLE_CACHE="${wip_load_idle}"
	if [ "${wip_load_idle_hours}" -gt 0 ]; then
		PIPELINE_WIP_IDLE_EXCLUDED="$(printf '%s' "${wip_load_idle}" | jq -r 'length' 2>/dev/null)" || PIPELINE_WIP_IDLE_EXCLUDED=""
		[[ "${PIPELINE_WIP_IDLE_EXCLUDED}" =~ ^[0-9]+$ ]] || PIPELINE_WIP_IDLE_EXCLUDED=""
	else
		PIPELINE_WIP_IDLE_EXCLUDED=""
	fi
	return 0
}

# _pipeline_wip_cap_load_queue <repo>: fills PIPELINE_WIP_QUEUE_CACHE.
#
# Batching contract (§14):
#   input   owner/repo (anchored regex; split into GraphQL variables).
#   output  PIPELINE_WIP_QUEUE_CACHE =
#           {"queue":[{"number":n,"held_at":"<iso>"}...] (oldest first, ties
#           by number), "rb_deps":[n...] (sorted, unique)}.
#   calls   one `gh api graphql` per process (two aliased issue listings:
#           open ai:awaiting-approval with comments(last:40), open
#           ai:waiting-on-dependency with body, labels and comments(last:30));
#           the result, success or failure, is cached for the process.
#   failure a failed call, a GraphQL error or malformed JSON returns 1;
#           callers then fail open (no queue hold, no exemption). Each alias
#           is judged on its own: a truncated page (hasNextPage) or a malformed
#           listing on one alias sets only its own field to null ("queue":
#           null keeps the legacy cap decision, "rb_deps": null grants no
#           exemption), so one listing's size never switches off the other.
#           A truncated (not malformed) held page is kept as "queue_partial":
#           its entries are real older holds, so pipeline_wip_cap_hold_check
#           uses them as a lower bound on the issues ahead (#11006 review);
#           pipeline_wip_cap_held_queue still reports the queue unavailable.
#           Every unavailable part logs one ::notice:: (stderr) per process.
_pipeline_wip_cap_load_queue()
{
	local wq_repo="${1-}" wq_owner="" wq_name="" wq_raw="" wq_parsed="" wq_parts="" wq_heal_guard="false"
	case "${PIPELINE_WIP_QUEUE_STATE:-}" in
		loaded) return 0 ;;
		failed) return 1 ;;
	esac
	if ! [[ "${wq_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
		PIPELINE_WIP_QUEUE_STATE="failed"
		_pipeline_wip_cap_queue_notice input_invalid "held,waiting"
		return 1
	fi
	wq_owner="${wq_repo%%/*}"
	wq_name="${wq_repo#*/}"
	if ! wq_raw="$(_red_base_hold_gh api graphql -f query="${_PIPELINE_WIP_QUEUE_QUERY}" -f owner="${wq_owner}" -f name="${wq_name}" 2>/dev/null)"; then
		PIPELINE_WIP_QUEUE_STATE="failed"
		_pipeline_wip_cap_queue_notice read_failed "held,waiting"
		return 1
	fi
	# Same marker regex as WAIT_MARKER_RE in scripts/dependency_wait_resume.py;
	# an invalid newest trusted wait marker yields nothing (newest_trusted_wait).
	# The payload's `since` must be a UTC ISO-8601 time (Z or +00:00, optional
	# fractional seconds) that is not in the future, as _validate_wait requires;
	# other offsets are not parsed here and grant no exemption (legacy hold).
	# #12372: with the heal-scope hold guard on, an issue whose newest trusted
	# plan is followed by a heal_scope_plan_out_of_scope hold takes no queue place
	# (stall recovery never approves it automatically).
	wq_heal_guard="false"
	if pipeline_heal_scope_hold_guard_on; then
		wq_heal_guard="true"
	fi
	# #12365: a trusted stale re-plan marker of the same issue, older than the
	# current hold marker, keeps the issue's original queue place (held_at)
	# when held_at is a valid UTC time earlier than that hold marker, no trusted
	# /approved lies between the two, and the marker is still within the
	# comments(last: 40) window.
	wq_parsed="$(printf '%s' "${wq_raw}" | jq -c --arg repo "${wq_repo}" --arg marker "${PIPELINE_WIP_CAP_HOLD_MARKER}" \
		--arg heal_guard "${wq_heal_guard}" \
		--arg stale_prefix "${PIPELINE_WIP_STALE_PLAN_MARKER_PREFIX}" \
		--argjson paused "${PIPELINE_WIP_QUEUE_PAUSED_LABELS_JSON}" "${PIPELINE_WIP_TRUSTED_JQ_DEFS}${PIPELINE_HEAL_SCOPE_HOLD_JQ_DEFS}"'
		def iso_epoch: if type != "string" or length > 64 then null
			else ((sub("\\.[0-9]+"; "") | sub("[+-]00:00$"; "Z") | fromdateiso8601?) // null) end;
		def kept_held_at($c_all; $n; $mark):
			($mark.created_at | iso_epoch) as $mark_epoch
			| if $mark_epoch == null then null else
				([ $c_all[]
					| select(.body | contains($stale_prefix + "issue=\($n) "))
					| select(event_key < ($mark | event_key))
					| . as $s
					| select((any($c_all[]; is_approved and (event_key > ($s | event_key))
						and (event_key < ($mark | event_key)))) | not)
					| ((.body | capture("<!-- ai:wip-held-stale-replan:v1 issue=(?<i>[0-9]{1,10}) held_at=(?<h>[0-9T:.Z+-]{1,40}) -->")?) // null)
					| select(. != null and .i == ($n | tostring))
					| (.h | iso_epoch)
					| select(. != null and . < $mark_epoch) ] | min) as $kept
				| if $kept == null then null else ($kept | todateiso8601) end end;
		def rest_shape: {id: (.databaseId // 0), created_at: (.createdAt // "" | tostring), body: (.body // "" | tostring),
			author_association: (.authorAssociation // ""), user: {login: (.author.login // "")}};
		def comments_of: [(.comments.nodes // [])[]? | select(type == "object") | rest_shape | select(trusted)];
		def listing_ok: if type != "object" then false elif (.pageInfo | type) != "object" then false
			elif .pageInfo.hasNextPage != false then false else ((.nodes | type) == "array") end;
		def listing_truncated: type == "object" and ((.pageInfo | type) == "object")
			and .pageInfo.hasNextPage == true and ((.nodes | type) == "array");
		if type != "object" or (.errors // null) != null then error("graphql_error") else . end
		| .data.repository as $r
		| if ($r | type) != "object" then error("bad_listing") else . end
		| ($r.held | listing_ok) as $held_ok
		| ($r.waiting | listing_ok) as $waiting_ok
		| (if ($held_ok or ($r.held | listing_truncated)) | not then null else ([ $r.held.nodes[] | select(type == "object") | select((.number | type) == "number")
			| select([(.labels.nodes // [])[]? | .name? | strings] | any(. as $l | $paused | index($l) != null) | not)
			| select(((.labels.pageInfo.hasNextPage) // false) != true)
			| .number as $n
			| comments_of as $c
			| select($heal_guard != "true" or (($c | heal_scope_hold($n | tostring)) == null))
			| ($c | map(select(is_plan)) | max_by(event_key)) as $plan
			| ($c | map(select((.body | contains($marker))
				and (if $plan == null then true else (event_key > ($plan | event_key)) end))) | max_by(event_key)) as $mark
			| select($mark != null)
			| select((any($c[]; is_approved and (event_key > ($mark | event_key)))) | not)
			| (kept_held_at($c; $n; $mark)) as $kept
			| {number: $n, held_at: ($kept // $mark.created_at)} ]
			| sort_by([.held_at, .number])) end) as $held_page
		| (if $held_ok then $held_page else null end) as $queue
		| (if $held_ok then null else $held_page end) as $queue_partial
		| (if ($waiting_ok | not) then null else ([ $r.waiting.nodes[] | select(type == "object") | select((.number | type) == "number")
			| select([(.labels.nodes // [])[]? | .name? | strings] as $l
				| ($l | index("ai:workflow-heal")) != null and ($l | index("ai:waiting-on-dependency")) != null)
			| select({author_association: (.authorAssociation // ""), user: {login: (.author.login // "")}} | trusted)
			| select((.body // "" | tostring) | split("\n") | map(sub("\r$"; "")) | any(startswith("- **Blocker reason:** ")))
			| .number as $w
			| (comments_of | map(select(.body | contains("AI_DEPENDENCY_WAIT_V1"))) | max_by(event_key)) as $wait
			| select($wait != null)
			| ([$wait.body | scan("<!--\\s*AI_DEPENDENCY_WAIT_V1\\s+(\\{[^<>]{1,1000}\\})\\s*-->")] | last) as $m
			| select($m != null)
			| (($m[0] | fromjson?) // null)
			| select(type == "object" and .kind == "issue"
				and ((.repo | type) == "string") and ((.repo | ascii_downcase) == ($repo | ascii_downcase))
				and ((.number | type) == "number") and .number > 0 and .number == (.number | floor) and .number != $w
				and ((.since | type) == "string") and ((.since | length) <= 64)
				and ((((.since | sub("\\.[0-9]+"; "") | sub("[+-]00:00$"; "Z") | fromdateiso8601?) // null) as $since
					| ($since != null and $since <= now))))
			| .number ] | unique) end) as $deps
		| {queue: $queue, queue_partial: $queue_partial, rb_deps: $deps}' 2>/dev/null | tail -n1)" || wq_parsed=""
	if [ -z "${wq_parsed}" ]; then
		PIPELINE_WIP_QUEUE_STATE="failed"
		_pipeline_wip_cap_queue_notice parse_failed "held,waiting"
		return 1
	fi
	PIPELINE_WIP_QUEUE_CACHE="${wq_parsed}"
	PIPELINE_WIP_QUEUE_STATE="loaded"
	wq_parts="$(printf '%s' "${wq_parsed}" | jq -r '[(if .queue == null then "held" else empty end),
		(if .rb_deps == null then "waiting" else empty end)] | join(",")' 2>/dev/null)" || wq_parts=""
	[ -z "${wq_parts}" ] || _pipeline_wip_cap_queue_notice truncated_or_malformed "${wq_parts}"
	return 0
}

# _pipeline_wip_cap_queue_notice <reason> <parts>: one ::notice:: on stderr
# when the held queue (held) and/or the release-blocker listing (waiting) is
# unavailable, so a fallback to the legacy decision shows in the log. Called
# at most once per process (the load result is cached).
_pipeline_wip_cap_queue_notice()
{
	echo "::notice::Work-in-progress cap queue read incomplete: reason=${1-unknown} unavailable=${2-held,waiting}. A missing held queue keeps the legacy cap decision (a truncated one still holds behind the older holds it lists); a missing waiting listing grants no release-blocker exemption." >&2
}

# pipeline_wip_cap_hold_marked <comments_json>: returns 0 when the REST-shaped
# comments array holds a trusted hold marker newer than the newest trusted plan
# comment (the issue already has its queue place), 1 otherwise or on bad input.
pipeline_wip_cap_hold_marked()
{
	printf '%s' "${1-}" | jq -e --arg marker "${PIPELINE_WIP_CAP_HOLD_MARKER}" "${PIPELINE_WIP_TRUSTED_JQ_DEFS}"'
		if type != "array" then false else
			(map(select(type == "object" and trusted and is_plan)) | max_by(event_key)) as $plan
			| (map(select(type == "object" and trusted and is_approved) | event_key) | max) as $approved
			| any(.[]; type == "object" and trusted and ((.body // "") | contains($marker))
				and (if $plan == null then true else (event_key > ($plan | event_key)) end)
				and (if $approved == null then true else (event_key > $approved) end)) end' >/dev/null 2>&1
}

# pipeline_heal_scope_hold_guard_on: returns 0 when the heal-scope hold guard
# (#12372) is on. STALL_APPROVE_HEAL_SCOPE_HOLD_GUARD_ENABLED defaults to
# `true` here (§8); false/0/no/off (any case, surrounding spaces ignored) turn
# it off. Any other value keeps it on: the guard only withholds automatic
# approvals that implement's heal-scope commit guard would refuse anyway.
pipeline_heal_scope_hold_guard_on()
{
	local hsg_value="${STALL_APPROVE_HEAL_SCOPE_HOLD_GUARD_ENABLED-true}"
	hsg_value="${hsg_value#"${hsg_value%%[![:space:]]*}"}"
	hsg_value="${hsg_value%"${hsg_value##*[![:space:]]}"}"
	hsg_value="$(printf '%s' "${hsg_value}" | tr '[:upper:]' '[:lower:]')"
	case "${hsg_value}" in
		false|0|no|off) return 1 ;;
	esac
	return 0
}

# pipeline_heal_scope_hold_active <issue_number> <comments_json>
#
# Issue #12372: returns 0 when the guard is on and the REST-shaped comments
# array holds a trusted `ai:automation-path-plan-hold:v1` marker for this
# issue with reason `heal_scope_plan_out_of_scope`, newer than the newest trusted plan
# comment (PIPELINE_HEAL_SCOPE_HOLD_JQ_DEFS). On a hold it sets
# PIPELINE_HEAL_SCOPE_HOLD_ID (comment id, digits only), _REASON ([a-z_],
# at most 80 characters) and _SOURCE ([a-z], at most 40 characters).
# Returns 1 when the switch is off, no hold is found, the issue number is
# invalid, the input is not a JSON array, or jq fails. It never exits and
# makes no GitHub call.
pipeline_heal_scope_hold_active()
{
	local hsa_issue="${1-}" hsa_comments="${2-}" hsa_out="" hsa_id="" hsa_reason="" hsa_source=""
	PIPELINE_HEAL_SCOPE_HOLD_ID=""
	PIPELINE_HEAL_SCOPE_HOLD_REASON=""
	PIPELINE_HEAL_SCOPE_HOLD_SOURCE=""
	pipeline_heal_scope_hold_guard_on || return 1
	[[ "${hsa_issue}" =~ ^[1-9][0-9]{0,9}$ ]] || return 1
	hsa_out="$(printf '%s' "${hsa_comments}" | jq -r --arg issue "${hsa_issue}" \
		"${PIPELINE_WIP_TRUSTED_JQ_DEFS}${PIPELINE_HEAL_SCOPE_HOLD_JQ_DEFS}"'
		if type != "array" then error("bad_input") else . end
		| heal_scope_hold($issue)
		| if . == null then empty else "\(.id) \(.reason) \(.source)" end' 2>/dev/null | tail -n1)" || hsa_out=""
	[ -n "${hsa_out}" ] || return 1
	read -r hsa_id hsa_reason hsa_source <<< "${hsa_out}"
	hsa_id="$(printf '%s' "${hsa_id}" | tr -cd '0-9' | cut -c1-20)"
	hsa_reason="$(printf '%s' "${hsa_reason}" | tr -cd 'a-z_' | cut -c1-80)"
	hsa_source="$(printf '%s' "${hsa_source}" | tr -cd 'a-z' | cut -c1-40)"
	[ "${hsa_reason}" = "heal_scope_plan_out_of_scope" ] || return 1
	PIPELINE_HEAL_SCOPE_HOLD_ID="${hsa_id:-0}"
	PIPELINE_HEAL_SCOPE_HOLD_REASON="${hsa_reason}"
	PIPELINE_HEAL_SCOPE_HOLD_SOURCE="${hsa_source:-unknown}"
	return 0
}

# pipeline_wip_cap_held_plan_age <comments_json> [now_epoch] (#12365)
#
# Pure (no GitHub read, never exits). Sets PIPELINE_WIP_STALE_PLAN_MAX_AGE to
# the effective WIP_HELD_PLAN_MAX_AGE_HOURS (default 48, 0 = off, any other
# value 48 with one ::warning:: per process on stderr) and, for a held plan,
# PIPELINE_WIP_STALE_PLAN_AGE_HOURS to the whole-hour age of the newest
# trusted plan comment (same `trusted`/`is_plan` definitions as
# pipeline_wip_cap_hold_marked). Returns 0 ("stale, re-plan") only when the
# check is on, the REST-shaped comments carry a current trusted hold marker
# (pipeline_wip_cap_hold_marked) and that age is at least the maximum; 1
# otherwise, including every parse error, so the caller approves as today.
# now_epoch (default: the current UTC time) is for tests.
# shellcheck disable=SC2034 # the PIPELINE_WIP_STALE_PLAN_* globals are read by the caller.
pipeline_wip_cap_held_plan_age()
{
	local wpa_comments="${1-}" wpa_now="${2-}" wpa_raw="${WIP_HELD_PLAN_MAX_AGE_HOURS-}" wpa_max="" wpa_age=""
	PIPELINE_WIP_STALE_PLAN_AGE_HOURS="unknown"
	wpa_raw="${wpa_raw#"${wpa_raw%%[![:space:]]*}"}"
	wpa_raw="${wpa_raw%"${wpa_raw##*[![:space:]]}"}"
	if [ -z "${wpa_raw}" ]; then
		wpa_max="${PIPELINE_WIP_STALE_PLAN_DEFAULT_MAX_AGE}"
	elif [[ "${wpa_raw}" =~ ^[0-9]{1,6}$ ]]; then
		wpa_max="$(( 10#${wpa_raw} ))"
	else
		wpa_max="${PIPELINE_WIP_STALE_PLAN_DEFAULT_MAX_AGE}"
		if [ "${PIPELINE_WIP_STALE_PLAN_WARNED:-}" != "true" ]; then
			PIPELINE_WIP_STALE_PLAN_WARNED="true"
			echo "::warning::WIP_HELD_PLAN_MAX_AGE_HOURS has an invalid value; using ${PIPELINE_WIP_STALE_PLAN_DEFAULT_MAX_AGE} hours." >&2
		fi
	fi
	PIPELINE_WIP_STALE_PLAN_MAX_AGE="${wpa_max}"
	[ "${wpa_max}" -gt 0 ] || return 1
	pipeline_wip_cap_hold_marked "${wpa_comments}" || return 1
	if ! [[ "${wpa_now}" =~ ^[1-9][0-9]{0,11}$ ]]; then
		wpa_now="$(date -u +%s 2>/dev/null)" || wpa_now=""
		[[ "${wpa_now}" =~ ^[1-9][0-9]{0,11}$ ]] || return 1
	fi
	wpa_age="$(printf '%s' "${wpa_comments}" | jq -r --argjson now "${wpa_now}" "${PIPELINE_WIP_TRUSTED_JQ_DEFS}"'
		if type != "array" then error("bad_comments") else . end
		| (map(select(type == "object" and trusted and is_plan)) | max_by(event_key)) as $plan
		| if $plan == null then error("no_plan") else . end
		| ($plan.created_at | if type == "string" then . else error("bad_time") end
			| sub("\\.[0-9]+"; "") | sub("[+-]00:00$"; "Z") | fromdateiso8601) as $t
		| if $t > $now then error("future_plan") else ((($now - $t) / 3600) | floor) end' 2>/dev/null | tail -n1)" || wpa_age=""
	[[ "${wpa_age}" =~ ^[0-9]{1,9}$ ]] || return 1
	PIPELINE_WIP_STALE_PLAN_AGE_HOURS="${wpa_age}"
	[ "${wpa_age}" -ge "${wpa_max}" ]
}

# pipeline_wip_cap_exempt_release_check <issue_number> <labels_json> <issue_body> <comments_json>
#
# Issue #11690: returns 0 ("release") when an issue the cap held now carries
# a label exempt from the cap, so the poller can approve it on its next tick
# instead of waiting for stall recovery's threshold. All of these must hold:
# a valid issue number; pipeline_wip_cap_hold_marked on the REST-shaped
# comments (a trusted hold marker newer than the newest trusted plan comment,
# with no later trusted `/approved`); no label from
# PIPELINE_WIP_QUEUE_PAUSED_LABELS_JSON; and _pipeline_wip_cap_exempt with
# heal_route false (the effective exempt list, which always includes
# ai:priority, or a red-main heal header). Returns 1 otherwise. It never reads
# from GitHub and never exits; the caller still runs every other plan gate.
# For a marked issue only it prints one line (an unmarked issue returns 1
# silently, so ordinary ticks do not flood the log):
#   PIPELINE_WIP_CAP_EXEMPT_RELEASE outcome=<release|stay> issue=<n>
#     reason=<exempt|not_exempt|paused>
pipeline_wip_cap_exempt_release_check()
{
	local wer_issue="${1-}" wer_labels="${2-[]}" wer_body="${3-}" wer_comments="${4-[]}"
	[[ "${wer_issue}" =~ ^[1-9][0-9]{0,9}$ ]] || return 1
	printf '%s' "${wer_labels}" | jq -e 'type == "array"' >/dev/null 2>&1 || wer_labels="[]"
	pipeline_wip_cap_hold_marked "${wer_comments}" || return 1
	_pipeline_wip_cap_exempt_log_once
	if printf '%s' "${wer_labels}" | jq -e --argjson paused "${PIPELINE_WIP_QUEUE_PAUSED_LABELS_JSON}" '
			any(.[]?; . as $l | ($l | type) == "string" and ($paused | index($l)) != null)' >/dev/null 2>&1; then
		echo "PIPELINE_WIP_CAP_EXEMPT_RELEASE outcome=stay issue=${wer_issue} reason=paused"
		return 1
	fi
	if _pipeline_wip_cap_exempt "${wer_labels}" "${wer_body}" false; then
		echo "PIPELINE_WIP_CAP_EXEMPT_RELEASE outcome=release issue=${wer_issue} reason=exempt"
		return 0
	fi
	echo "PIPELINE_WIP_CAP_EXEMPT_RELEASE outcome=stay issue=${wer_issue} reason=not_exempt"
	return 1
}

# pipeline_wip_cap_held_queue <repo>: prints the held queue, oldest first, one
# `<issue_number> <held_at>` line per entry. Returns 1 (prints nothing) when
# the queue cannot be read.
pipeline_wip_cap_held_queue()
{
	_pipeline_wip_cap_load_queue "${1-}" || return 1
	printf '%s' "${PIPELINE_WIP_QUEUE_CACHE}" | jq -r '.queue | if type == "array" then (.[] | "\(.number) \(.held_at)") else error("unavailable") end' 2>/dev/null || return 1
}

# _pipeline_wip_cap_rb_dependency <repo> <issue_number>: returns 0 when an
# open, trusted release-blocker heal issue waits on the issue (read from the
# queue cache; a failed read returns 1, so the exemption fails open).
_pipeline_wip_cap_rb_dependency()
{
	local wrb_repo="${1-}" wrb_issue="${2-}"
	[[ "${wrb_issue}" =~ ^[1-9][0-9]{0,9}$ ]] || return 1
	_pipeline_wip_cap_load_queue "${wrb_repo}" || return 1
	printf '%s' "${PIPELINE_WIP_QUEUE_CACHE}" | jq -e --argjson n "${wrb_issue}" '(.rb_deps // []) | index($n) != null' >/dev/null 2>&1
}

# _pipeline_wip_cap_aged_release_ok <issue_number> <cap> <in_flight> (#12602):
# returns 0 when the issue may take this process's one aged release: aging is
# on (PIPELINE_WIP_MAX_HOLD_HOURS above 0), in_flight is below cap +
# PIPELINE_WIP_AGED_OVERFLOW, no other issue took the aged release in this
# process, the full held queue is loaded (`.queue` is an array, not
# queue_partial), and the issue is the first queue entry not in flight with a
# held_at at least PIPELINE_WIP_MAX_HOLD_HOURS in the past. Returns 1
# otherwise, including every parse error. Reads no GitHub data itself.
_pipeline_wip_cap_aged_release_ok()
{
	local war_issue="${1-}" war_cap="${2-0}" war_others="${3-}" war_max="" war_overflow=""
	[[ "${war_issue}" =~ ^[1-9][0-9]{0,9}$ ]] || return 1
	[[ "${war_cap}" =~ ^[0-9]+$ ]] && [[ "${war_others}" =~ ^[0-9]+$ ]] || return 1
	_pipeline_wip_cap_int_setting PIPELINE_WIP_MAX_HOLD_HOURS "${PIPELINE_WIP_MAX_HOLD_DEFAULT_HOURS}" 6
	war_max="${PIPELINE_WIP_INT_SETTING_VALUE}"
	[[ "${war_max}" =~ ^[0-9]+$ ]] && [ "${war_max}" -gt 0 ] || return 1
	_pipeline_wip_cap_int_setting PIPELINE_WIP_AGED_OVERFLOW "${PIPELINE_WIP_AGED_OVERFLOW_DEFAULT}" 3
	war_overflow="${PIPELINE_WIP_INT_SETTING_VALUE}"
	[[ "${war_overflow}" =~ ^[0-9]+$ ]] || return 1
	[ "${war_others}" -lt $((war_cap + war_overflow)) ] || return 1
	if [ -n "${PIPELINE_WIP_AGED_RELEASE_ISSUE}" ] && [ "${PIPELINE_WIP_AGED_RELEASE_ISSUE}" != "${war_issue}" ]; then
		return 1
	fi
	[ "${PIPELINE_WIP_QUEUE_STATE:-}" = "loaded" ] || return 1
	printf '%s' "${PIPELINE_WIP_IN_FLIGHT_CACHE}" | jq -e 'type == "array"' >/dev/null 2>&1 || return 1
	printf '%s' "${PIPELINE_WIP_QUEUE_CACHE}" | jq -e --argjson n "${war_issue}" --argjson inflight "${PIPELINE_WIP_IN_FLIGHT_CACHE}" \
		--argjson idle "${PIPELINE_WIP_IDLE_CACHE:-[]}" --argjson max_hours "${war_max}" '
		def iso_epoch: if type != "string" or length > 64 then null
			else ((sub("\\.[0-9]+"; "") | sub("[+-]00:00$"; "Z") | fromdateiso8601?) // null) end;
		.queue | if type != "array" then error("unavailable") else . end
		| ([.[] | select(type == "object") | select(. as $e | (($inflight + $idle) | index($e.number)) == null)] | first) as $head
		| $head != null and $head.number == $n
			and (($head.held_at | iso_epoch) as $t | $t != null and $t <= now and (now - $t) >= ($max_hours * 3600))' >/dev/null 2>&1
}

# _pipeline_wip_cap_union_implementing <repo> (#12602): merges the open
# ai:implementing issues (no pull request yet, minus PIPELINE_WIP_IDLE_CACHE)
# into PIPELINE_WIP_IN_FLIGHT_CACHE unless this process already did. At or
# above the cap _pipeline_wip_cap_load_in_flight skips that listing, so without
# it an issue an earlier process or tick approved through aged_release, whose
# pull request is not open yet, would not count toward cap + overflow. Same
# call as the under-cap read, at most once per process, and only when an aged
# release is about to be granted. Returns 1 (cache unchanged) on any failure.
_pipeline_wip_cap_union_implementing()
{
	local wui_repo="${1-}" wui_issues="" wui_set=""
	[ "${PIPELINE_WIP_IMPLEMENTING_READ:-}" != "true" ] || return 0
	[[ "${wui_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || return 1
	printf '%s' "${PIPELINE_WIP_IN_FLIGHT_CACHE}" | jq -e 'type == "array"' >/dev/null 2>&1 || return 1
	if ! wui_issues="$(_red_base_hold_gh_api -X GET "repos/${wui_repo}/issues" \
		-f state=open -f labels=ai:implementing -F per_page=100 2>/dev/null)"; then
		return 1
	fi
	wui_set="$(printf '%s' "${wui_issues}" | jq -c --argjson cached "${PIPELINE_WIP_IN_FLIGHT_CACHE}" --argjson idle "${PIPELINE_WIP_IDLE_CACHE:-[]}" '
		if type != "array" then error("bad_listing") else . end
		| ($cached + (([.[] | select(type == "object") | select(.pull_request == null) | .number | numbers]) - $idle)) | unique' 2>/dev/null | tail -n1)" || wui_set=""
	[ -n "${wui_set}" ] || return 1
	PIPELINE_WIP_IN_FLIGHT_CACHE="${wui_set}"
	PIPELINE_WIP_IMPLEMENTING_READ="true"
	return 0
}

# pipeline_wip_cap_hold_check <repo> <issue_number> <labels_json> [issue_body] [heal_route] [fresh]
#
# fresh (default false): `true` only when the caller knows the issue has just
# got a new plan (plan.yml), so it is newer than every hold marker; a truncated
# held page then still counts as a lower bound on the issues ahead of it.
#
# Sets PIPELINE_WIP_HOLD_REASON, PIPELINE_WIP_HOLD_IN_FLIGHT,
# PIPELINE_WIP_HOLD_CAP and PIPELINE_WIP_HOLD_QUEUED, logs one PIPELINE_WIP_CAP
# line, and returns 0 to hold (cap_reached, queue_waiting) or 1 not to hold.
# It never exits, and no error makes it return 0. A pass
# reserves nothing; the caller calls pipeline_wip_cap_note_start once the
# approval is certain. The exception is aged_release (#12602): that pass
# reserves its slot itself, so a process grants at most one.
# shellcheck disable=SC2034 # the PIPELINE_WIP_HOLD_* globals are read by the caller.
pipeline_wip_cap_hold_check()
{
	local wip_repo="${1-}" wip_issue="${2-}" wip_labels="${3-[]}" wip_body="${4-}" wip_heal_route="${5-false}"
	local wip_fresh="${6-false}"
	local wip_cap="" wip_others="" wip_queue_loaded="false" wip_ahead=""

	PIPELINE_WIP_HOLD_REASON="unknown"
	PIPELINE_WIP_HOLD_IN_FLIGHT="unknown"
	PIPELINE_WIP_HOLD_CAP="0"
	PIPELINE_WIP_HOLD_QUEUED="0"
	PIPELINE_WIP_HOLD_IDLE_EXCLUDED=""

	wip_cap="$(pipeline_wip_cap_value "${wip_repo}")"
	[[ "${wip_cap}" =~ ^[0-9]+$ ]] || wip_cap="0"
	PIPELINE_WIP_HOLD_CAP="${wip_cap}"
	if [ "${wip_cap}" -eq 0 ]; then
		PIPELINE_WIP_HOLD_REASON="disabled"
		_pipeline_wip_cap_log skipped "${wip_issue}"
		return 1
	fi
	if ! [[ "${wip_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || ! [[ "${wip_issue}" =~ ^[1-9][0-9]{0,9}$ ]]; then
		PIPELINE_WIP_HOLD_REASON="input_invalid"
		_pipeline_wip_cap_log pass "${wip_issue}"
		return 1
	fi
	_pipeline_wip_cap_exempt_log_once
	if _pipeline_wip_cap_exempt "${wip_labels}" "${wip_body}" "${wip_heal_route}"; then
		PIPELINE_WIP_HOLD_REASON="priority_exempt"
		_pipeline_wip_cap_log skipped "${wip_issue}"
		return 1
	fi
	if ! _pipeline_wip_cap_load_in_flight "${wip_repo}" "${wip_cap}"; then
		PIPELINE_WIP_HOLD_REASON="in_flight_lookup_failed"
		_pipeline_wip_cap_log pass "${wip_issue}"
		return 1
	fi
	PIPELINE_WIP_HOLD_IDLE_EXCLUDED="${PIPELINE_WIP_IDLE_EXCLUDED}"
	# #12602: an issue whose own PR is idle is still work already in flight.
	if printf '%s' "${PIPELINE_WIP_IN_FLIGHT_CACHE}" | jq -e --argjson n "${wip_issue}" --argjson idle "${PIPELINE_WIP_IDLE_CACHE:-[]}" \
		'index($n) != null or ($idle | index($n)) != null' >/dev/null 2>&1; then
		PIPELINE_WIP_HOLD_IN_FLIGHT="$(printf '%s' "${PIPELINE_WIP_IN_FLIGHT_CACHE}" | jq -r 'length' 2>/dev/null || echo unknown)"
		PIPELINE_WIP_HOLD_REASON="already_in_flight"
		_pipeline_wip_cap_log pass "${wip_issue}"
		return 1
	fi
	wip_others="$(printf '%s' "${PIPELINE_WIP_IN_FLIGHT_CACHE}" | jq -r 'length' 2>/dev/null | tail -n1)" || wip_others=""
	if ! [[ "${wip_others}" =~ ^[0-9]+$ ]]; then
		PIPELINE_WIP_HOLD_REASON="in_flight_lookup_failed"
		_pipeline_wip_cap_log pass "${wip_issue}"
		return 1
	fi
	PIPELINE_WIP_HOLD_IN_FLIGHT="${wip_others}"
	# #11356: a security follow-up of an open pull request finishes in-flight
	# work; checked before the GraphQL read, so a pass costs no extra call.
	if _pipeline_wip_cap_security_followup "${wip_labels}" "${wip_body}"; then
		PIPELINE_WIP_HOLD_REASON="security_followup_of_in_flight_pr"
		_pipeline_wip_cap_log pass "${wip_issue}"
		return 1
	fi
	# #12469: a review-unreachable follow-up routed onto an open PR's branch,
	# or a check-failure triage issue of an open PR, finishes in-flight work
	# (a blocking follow-up held by the cap its own PR fills would deadlock);
	# it reuses the open-pulls read, so a pass costs no extra call.
	if _pipeline_wip_cap_inflight_followup "${wip_labels}" "${wip_body}"; then
		PIPELINE_WIP_HOLD_REASON="followup_of_in_flight_pr"
		_pipeline_wip_cap_log pass "${wip_issue}"
		return 1
	fi
	# #11006: one GraphQL read (cached) serves both the release-blocker
	# dependency exemption and the FIFO queue; a failed read keeps the
	# legacy decision (cap_reached or slot_free).
	if _pipeline_wip_cap_load_queue "${wip_repo}"; then
		wip_queue_loaded="true"
	fi
	if [ "${wip_queue_loaded}" = "true" ] && _pipeline_wip_cap_rb_dependency "${wip_repo}" "${wip_issue}"; then
		PIPELINE_WIP_HOLD_REASON="release_blocker_dependency"
		_pipeline_wip_cap_log skipped "${wip_issue}"
		return 1
	fi
	if [ "${wip_others}" -ge "${wip_cap}" ]; then
		# #12602: the oldest held issue past PIPELINE_WIP_MAX_HOLD_HOURS takes
		# one slot per process up to cap + PIPELINE_WIP_AGED_OVERFLOW. Before
		# granting it, count the ai:implementing issues too (skipped at the cap
		# by the in-flight read), so issues earlier aged releases approved that
		# have no pull request yet fill the overflow; a failed read keeps the hold.
		if [ "${wip_queue_loaded}" = "true" ] && _pipeline_wip_cap_aged_release_ok "${wip_issue}" "${wip_cap}" "${wip_others}" \
			&& _pipeline_wip_cap_union_implementing "${wip_repo}" \
			&& wip_others="$(printf '%s' "${PIPELINE_WIP_IN_FLIGHT_CACHE}" | jq -r 'length' 2>/dev/null | tail -n1)" \
			&& [[ "${wip_others}" =~ ^[0-9]+$ ]] && PIPELINE_WIP_HOLD_IN_FLIGHT="${wip_others}" \
			&& _pipeline_wip_cap_aged_release_ok "${wip_issue}" "${wip_cap}" "${wip_others}"; then
			PIPELINE_WIP_AGED_RELEASE_ISSUE="${wip_issue}"
			pipeline_wip_cap_note_start "${wip_issue}"
			PIPELINE_WIP_HOLD_REASON="aged_release"
			_pipeline_wip_cap_log pass "${wip_issue}"
			return 1
		fi
		PIPELINE_WIP_HOLD_REASON="cap_reached"
		_pipeline_wip_cap_log held "${wip_issue}"
		return 0
	fi
	if [ "${wip_queue_loaded}" = "true" ]; then
		# Entries ahead: not this issue, not already in flight, and held before
		# this issue (every entry when this issue is not queued, a fresh plan).
		# A truncated held listing gives only its first page (queue_partial):
		# it is a lower bound only for an issue on that page (ordered by its
		# own hold time) or a caller-declared fresh plan (newer than every
		# hold). Any other issue missing from the page may be an older hold
		# past the page, so it keeps the legacy decision (0 ahead).
		# #12602: an entry whose own PR is idle passes as already_in_flight, so
		# it is not ahead either.
		wip_ahead="$(printf '%s' "${PIPELINE_WIP_QUEUE_CACHE}" | jq -r --argjson n "${wip_issue}" --argjson inflight "${PIPELINE_WIP_IN_FLIGHT_CACHE}" \
			--argjson idle "${PIPELINE_WIP_IDLE_CACHE:-[]}" --arg fresh "${wip_fresh}" '
			(.queue // .queue_partial // []) as $q
			| ([$q[] | select(.number == $n)] | first) as $self
			| if .queue == null and $self == null and $fresh != "true" then 0 else
				[$q[] | select(.number != $n) | select(. as $e | (($inflight + $idle) | index($e.number)) == null)
				| select($self == null or ([.held_at, .number] < [$self.held_at, $n]))] | length end' 2>/dev/null | tail -n1)" || wip_ahead=""
		if [[ "${wip_ahead}" =~ ^[0-9]+$ ]] && [ $((wip_others + wip_ahead)) -ge "${wip_cap}" ]; then
			PIPELINE_WIP_HOLD_QUEUED="${wip_ahead}"
			PIPELINE_WIP_HOLD_REASON="queue_waiting"
			_pipeline_wip_cap_log held "${wip_issue}"
			return 0
		fi
	fi
	PIPELINE_WIP_HOLD_REASON="slot_free"
	_pipeline_wip_cap_log pass "${wip_issue}"
	return 1
}

# pipeline_wip_cap_note_start <issue_number>: adds an issue that is about to
# be approved to PIPELINE_WIP_IN_FLIGHT_CACHE. No-op when the set was never
# read (cap off, exempt issue, failed read). Always returns 0.
pipeline_wip_cap_note_start()
{
	local wip_note_issue="${1-}" wip_note_set=""
	[[ "${wip_note_issue}" =~ ^[1-9][0-9]{0,9}$ ]] || return 0
	[ -n "${PIPELINE_WIP_IN_FLIGHT_CACHE}" ] || return 0
	if wip_note_set="$(printf '%s' "${PIPELINE_WIP_IN_FLIGHT_CACHE}" | jq -c --argjson n "${wip_note_issue}" '(. + [$n]) | unique' 2>/dev/null)" \
		&& [ -n "${wip_note_set}" ]; then
		PIPELINE_WIP_IN_FLIGHT_CACHE="${wip_note_set}"
	fi
	return 0
}

# pipeline_wip_cap_hold_comment <repo> <issue_number> [comments_json]
#
# Posts one hold comment ending with `<!-- ai:pipeline-wip-cap-hold:v1 -->`
# after a held pipeline_wip_cap_hold_check. Skips the post when a trusted
# comment newer than the newest plan comment already carries the marker; a
# failed comments read posts anyway. A non-empty JSON array in the optional
# third argument (REST comment shape, e.g. the poller's cached comments) is
# used instead of reading the comments. A failed post only warns; a hold never
# turns into an approval. The marker's time orders the FIFO queue (#11006).
pipeline_wip_cap_hold_comment()
{
	local wip_comment_repo="${1-}" wip_comment_issue="${2-}" wip_comment_supplied="${3-}"
	local wip_comment_marker="${PIPELINE_WIP_CAP_HOLD_MARKER}" wip_comments_json="" wip_duplicate="false" wip_hold_body=""
	local wip_comment_in_flight="${PIPELINE_WIP_HOLD_IN_FLIGHT:-unknown}" wip_comment_cap="${PIPELINE_WIP_HOLD_CAP:-0}"
	local wip_comment_queued="${PIPELINE_WIP_HOLD_QUEUED:-0}" wip_comments_ok="false"
	local wip_comment_idle_hours="" wip_comment_idle_labels="" wip_comment_idle_note=""
	if ! [[ "${wip_comment_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] \
		|| ! [[ "${wip_comment_issue}" =~ ^[1-9][0-9]{0,9}$ ]] \
		|| ! [[ "${wip_comment_in_flight}" =~ ^[0-9]+$ ]] || ! [[ "${wip_comment_cap}" =~ ^[1-9][0-9]*$ ]]; then
		echo "::warning::Work-in-progress cap hold comment not posted for issue #${wip_comment_issue//[^0-9]/}: invalid input."
		return 1
	fi
	[[ "${wip_comment_queued}" =~ ^[0-9]+$ ]] || wip_comment_queued="0"
	if [ -n "${wip_comment_supplied}" ] \
		&& printf '%s' "${wip_comment_supplied}" | jq -e 'type == "array" and length > 0' >/dev/null 2>&1; then
		wip_comments_json="${wip_comment_supplied}"
		wip_comments_ok="true"
	elif wip_comments_json="$(_red_base_hold_gh api --paginate "repos/${wip_comment_repo}/issues/${wip_comment_issue}/comments?per_page=100" 2>/dev/null | jq -s -c 'add // []' 2>/dev/null)"; then
		wip_comments_ok="true"
	fi
	if [ "${wip_comments_ok}" = "true" ]; then
		wip_duplicate="$(printf '%s' "${wip_comments_json}" | jq -r --arg marker "${wip_comment_marker}" "${PIPELINE_WIP_TRUSTED_JQ_DEFS}"'
			(map(select(trusted and is_plan)) | max_by(event_key)) as $plan
			| (map(select(trusted and is_approved) | event_key) | max) as $approved
			| any(.[]; trusted and ((.body // "") | contains($marker))
				and (if $plan == null then true else (event_key > ($plan | event_key)) end)
				and (if $approved == null then true else (event_key > $approved) end))' 2>/dev/null)" || wip_duplicate="false"
	else
		echo "::warning::Could not read comments on issue #${wip_comment_issue} to de-duplicate the work-in-progress cap hold comment; posting it."
	fi
	if [ "${wip_duplicate}" = "true" ]; then
		echo "Work-in-progress cap hold already reported for issue #${wip_comment_issue}; not posting another comment."
		return 0
	fi
	# #12676: name the idle labels the in-flight count leaves out, from the same
	# resolved settings the loader uses (the comment may be built in a later
	# process than the check). Backticks, CR and LF are dropped from each label
	# so a variable value cannot leave its code span or add lines.
	_pipeline_wip_cap_int_setting PIPELINE_WIP_IDLE_PR_HOURS "${PIPELINE_WIP_IDLE_PR_DEFAULT_HOURS}" 6
	wip_comment_idle_hours="${PIPELINE_WIP_INT_SETTING_VALUE}"
	[[ "${wip_comment_idle_hours}" =~ ^[0-9]+$ ]] || wip_comment_idle_hours="0"
	if [ "${wip_comment_idle_hours}" -gt 0 ]; then
		wip_comment_idle_labels="$(_pipeline_wip_cap_idle_labels_json | jq -r '
			if type != "array" then error("bad") else . end
			| map(strings | gsub("[`\r\n]"; "")) | map(select(. != "")) | map("`" + . + "`") | join(", ")' 2>/dev/null)" || wip_comment_idle_labels=""
		if [ -n "${wip_comment_idle_labels}" ]; then
			wip_comment_idle_note="Open pipeline pull requests labelled ${wip_comment_idle_labels} and not updated for ${wip_comment_idle_hours} hours are not counted."$'\n\n'
		fi
	fi
	if [ "${PIPELINE_WIP_HOLD_REASON:-}" = "queue_waiting" ]; then
		wip_hold_body="**Automatic approval held: ${wip_comment_in_flight} pipeline pull requests in review or CI plus ${wip_comment_queued} older held issues fill the cap (${wip_comment_cap}).**"$'\n\n'
		wip_hold_body+="${wip_comment_idle_note}"
		wip_hold_body+="The plan is ready. Each pull request in flight costs a reviewer panel, a security audit and a full CI run per head, so no automatic \`/approved\` was posted while the free slots go to older holds."$'\n\n'
	else
		wip_hold_body="**Automatic approval held: ${wip_comment_in_flight} pipeline pull requests are already in review or CI (cap ${wip_comment_cap}).**"$'\n\n'
		wip_hold_body+="${wip_comment_idle_note}"
		wip_hold_body+="The plan is ready. Each pull request in flight costs a reviewer panel, a security audit and a full CI run per head, so no automatic \`/approved\` was posted while the cap is reached."$'\n\n'
	fi
	if [ "${PIPELINE_WIP_HOLD_REASON:-}" = "queue_waiting" ]; then
		wip_hold_body+="${wip_comment_queued} held issues are ahead of this one in the approval queue; free slots go to the oldest hold first."$'\n\n'
	fi
	wip_hold_body+="Stall recovery re-checks the cap and approves once a slot is free, and a maintainer can reply \`/approved\` to start now. \`PIPELINE_WIP_CAP\` sets the cap; \`0\` turns it off."$'\n\n'
	wip_hold_body+="${wip_comment_marker}"
	if ! _red_base_hold_gh api "repos/${wip_comment_repo}/issues/${wip_comment_issue}/comments" -f body="${wip_hold_body}" >/dev/null 2>&1; then
		echo "::warning::Could not post the work-in-progress cap hold comment for issue #${wip_comment_issue}."
	fi
	return 0
}

if [ "${BASH_SOURCE[0]}" = "${0}" ]; then
	echo "usage: source scripts/plan_base_ci_gate.sh, then call red_base_approval_hold_check <repo> <default_branch> <issue_number> <labels_json> [heal_route]" >&2
	echo "       or pipeline_wip_cap_hold_check <repo> <issue_number> <labels_json> [issue_body] [heal_route] [fresh]" >&2
	echo "       or pipeline_wip_cap_held_queue <repo>" >&2
	echo "       or pipeline_wip_cap_exempt_release_check <issue_number> <labels_json> <issue_body> <comments_json>" >&2
	echo "       or pipeline_wip_cap_held_plan_age <comments_json> [now_epoch]" >&2
	exit 2
fi
