#!/usr/bin/env bash
# pr_checks_lib.sh — Shared PR check-runs merge gate.
#
# Single source of truth for the "are all blocking check-runs on a PR's
# head commit acceptable?" gate used by BOTH merge paths:
#   - scripts/orchestrate_poll_process.sh (orchestrator poller: the final
#     integration-merge gate AND the four review-blocked merge gates).
#   - scripts/review_rb_judge.sh (standalone review-blocked judge's
#     merge_with_followup gate).
#
# Before this library existed the two paths each carried their own copy
# of the gate and they drifted: the orchestrator's `_pr_checks_completed`
# grew a Layer-1 "required checks only" filter (branch protection ∪
# ORCH_FINAL_MERGE_REQUIRED_CHECKS) while review_rb_judge.sh stayed on the
# legacy "block on ANY failing check-run" behaviour. That asymmetry
# deadlocked review-blocked-judge merges whenever a non-required /
# environmental check (e.g. CodeQL when code scanning is disabled at the
# repo level) was permanently red: the judge approved, but the stricter
# gate refused, the issue stayed ai:review-blocked, and stall recovery
# re-fired forever. Hosting the gate here lets every caller share the
# required-checks filter so the two gates can never drift again.
#
# Dependencies (provided by the caller's environment, not re-declared
# here): `gh_retry` and `_safe_gh_jq` from scripts/gh_helpers.sh, plus
# `jq`. Source gh_helpers.sh before sourcing this file.
#
# Optional inputs read from the environment (all default-safe under
# `set -u`):
#   PR_CHECKS_REPOSITORY   — owner/repo to query; defaults to
#                            ${GITHUB_REPOSITORY}. review_rb_judge.sh sets
#                            this to its ${REPOSITORY}.
#   PR_CHECKS_SELF_RUN_ID  — when non-empty, check-runs whose details_url
#                            points at this GitHub Actions run id are
#                            excluded from the blocking count. Needed by
#                            review_rb_judge.sh, which runs INSIDE the
#                            `review / codex-agent` job that is itself a
#                            still-in_progress check-run on the polled SHA
#                            (see PR #2703). The orchestrator leaves this
#                            unset, so the exclusion is a no-op there.
#   ORCH_FINAL_MERGE_REQUIRED_CHECKS — operator override for the required
#                            set (sentinels: "*" = legacy block-on-any,
#                            "" = allow-all). Unset → built-in default.
#
# Output side-channel:
#   PR_CHECKS_LAST_REASON  — set by _pr_checks_completed on every return so
#                            callers that need a granular reason (e.g.
#                            review_rb_judge.sh's judge_skip_reason) can map
#                            it. Values: ok | blocking | query_failed |
#                            unresolved_head_sha | allow_all.
#   PR_CHECKS_LAST_PENDING — set by _pr_checks_completed (reset to 0 on
#                            entry): count of still-running check-runs on
#                            the head (self-run excluded). Read by
#                            _pr_wait_for_required_checks to tell a
#                            settled failure from a pending one.
#   PR_CHECKS_LAST_BLOCKING_NAMES — set by _pr_checks_completed (reset to ""
#                            on entry, so every early return leaves it
#                            empty): newline-separated `name:conclusion` of
#                            the check-runs the blocking count selected (a
#                            running check reports `queued`/`in_progress`;
#                            control characters in the name become spaces).
#                            Filled by _pr_checks_blocking_detail from the
#                            listing already fetched (no extra API call).
#   PR_CHECKS_LAST_BLOCKING_RUN_IDS — same order: newline-separated
#                            `run_id:conclusion`; run_id is the Actions run
#                            id from a details_url on this server and
#                            repository, or `none` for any other check.
#                            The return value and PR_CHECKS_LAST_REASON never
#                            depend on either (issue #10137/#10368).
#   PR_CHECKS_LAST_BLOCKING_JOB_IDS — same order and reset rules:
#                            newline-separated `job_id:conclusion`; job_id is
#                            the `/job/<id>` segment of an Actions details_url
#                            on this server and repository, or `none` for any
#                            other check. Additive (issue #11000; read by the
#                            review-blocked judge's base-sync try); never
#                            changes the return value or the globals above.
#   PR_CHECKS_LAST_REQUIRED_SOURCE — set by _pr_checks_completed (reset to ""
#                            on entry): where the required set came from
#                            (protection | env | default | legacy; see
#                            _pr_required_check_names_and_source_for_base).
#                            Two-argument callers get `legacy`. Issue #11281.
#   PR_CHECKS_LAST_OPTIONAL_FAILED_COUNT / PR_CHECKS_LAST_OPTIONAL_FAILED_NAME
#                          — set by _pr_checks_completed (reset to 0 / "" on
#                            entry). Filled only on the final `ok` return, only
#                            when the caller opted in with
#                            PR_CHECKS_OPTIONAL_FAILURE_GATE_CALLER=true and the
#                            source is `default`: the number of check names
#                            with a check-run on the head that completed with
#                            failure, timed_out or action_required and has no
#                            newer completed same-name run in the same Actions
#                            run (or newer successful one when both are bound
#                            CI runs, as in _bound_rerun_succeeded), or
#                            completed cancelled and is the newest of its name
#                            (self run, the #9212 gate drop, GitHub's
#                            `copilot-pull-request-reviewer` and names starting
#                            with the literal `review / ` left out), and the
#                            first such name in sort order, cleaned to
#                            [A-Za-z0-9._/()-] and cut to 100 characters. Same
#                            listing, no API call; the return value and
#                            PR_CHECKS_LAST_REASON never depend on them (issue
#                            #11281). Read only by _pr_wait_for_required_checks.
#   PR_CHECKS_OPTIONAL_FAILURE_GATE_CALLER — call-scoped opt-in (default
#                            false; never a repository variable or workflow
#                            env entry). Set only by
#                            scripts/review_enable_auto_merge.sh on its
#                            _pr_wait_for_required_checks call and on its
#                            post-wait _pr_base_sync_inline_merge call (whose
#                            Step 4 wait inherits it) (issue #11281), and by
#                            scripts/review_merge_train.sh on its approved-
#                            and-green head check before a merge-on-grant
#                            (issue #11331).
#                            scripts/review_merge_train.sh
#                            _mt_final_ci_merge_resume for open-guard retry
#                            markers only (issue #11511).
#   AUTO_MERGE_WAIT_WORKFLOWS — workflow names (comma-separated, default
#                            "CI"; none/off disables) whose not-yet-completed
#                            runs on the head keep _pr_wait_for_required_checks
#                            waiting (_pr_head_ci_runs_pending).
#   PR_CHECKS_LAST_TOTAL   — set by _pr_checks_completed when it reads the
#                            check-runs: total non-self check-runs on the
#                            head (0 = none registered yet).
#   PR_CHECKS_LAST_CI_NAME — set by _pr_checks_completed on entry: the
#                            resolved AUTO_MERGE_REQUIRED_CI_CHECK name
#                            (`none` when the requirement is off).
#   PR_CHECKS_LAST_CI_STATE — set by _pr_checks_completed: state of that
#                            named check on the head, aggregated over every
#                            non-self check-run with that exact name:
#                            failure (any completed run whose conclusion is
#                            not success, so skipped/neutral/cancelled count
#                            as failure) > pending > success > absent.
#                            When bound (PR_CHECKS_CI_RUN_IDS), two kinds of
#                            run are left out: a cancelled run superseded by
#                            a newer run, and a completed non-success run
#                            older than the newest successful run (PR #9839);
#                            unknown when the check-runs could not be read;
#                            disabled when the name is `none`. Computed from
#                            the check-runs listing the gate already fetched
#                            (no extra API call) and enforced only by
#                            _pr_wait_for_required_checks; the return value
#                            of _pr_checks_completed does not depend on it.
#   PR_CHECKS_CI_RUN_IDS   — optional input: when set, only check-runs whose
#                            details_url run id is in this comma-separated
#                            list count toward PR_CHECKS_LAST_CI_STATE
#                            (_pr_wait_for_required_checks passes the
#                            AUTO_MERGE_WAIT_WORKFLOWS run ids on the head).
#                            Unset: match by name and head SHA only.
#   PR_CHECKS_GATE_SUPERSEDED — stderr log line (not a variable) written by
#                            _pr_checks_completed when the newest failed
#                            `review / gate` check-run on the head is checked
#                            against the `ai-review/head-gate` commit status
#                            (issue #9212): outcome=superseded when a newer
#                            success status for the exact head SHA drops it
#                            from the blocking set, outcome=skip reason=<token>
#                            otherwise (the check-run keeps blocking).
#   PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE / PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE_KEY
#                          — internal shell globals (not inputs) written by
#                            _pr_checks_completed: the token's own login for
#                            the #9212 creator check, keyed on a sha256
#                            fingerprint of GH_TOKEN|GITHUB_TOKEN. Written only
#                            after a successful, regex-valid `GET user` read (a
#                            failed or invalid read is never cached); they
#                            persist across calls in the same shell, and a
#                            token change re-reads.

# shellcheck extended-analysis=false
# File-wide directive (must precede the first command), as in
# orchestrate_poll_process.sh (issue #6680): on this ~8,400-line library
# ShellCheck's extended dataflow analysis exhausts memory and is killed with
# no diagnostic. Turning it off for this file only keeps the parse and
# per-command checks that `shellcheck --severity=error` relies on. ShellCheck
# releases older than 0.10.0 ignore an unknown directive with a warning
# (SC1107), which that error-level CI step does not fail on.

# Built-in default required-check set. Defined set-if-unset so a caller
# that already declared it (the orchestrator does, near
# MAX_FINAL_MERGE_ATTEMPTS) keeps its value, and a caller that never set
# it (review_rb_judge.sh) still gets a SAFE non-empty default rather than
# the empty-string allow-all sentinel. Keep this string identical to the
# orchestrate_poll_process.sh ORCH_FINAL_MERGE_REQUIRED_CHECKS_DEFAULT
# assignment; tests/test_pr_checks_lib_required_filter.py pins them equal.
# `quick / static-checks` is the CI quick check-run (ci_pr_quick.yml job
# `quick` calling the ci.yml job `static-checks`). It is listed because the
# full `lint` aggregate is absent from a head until final CI runs, so a red
# quick check used to pass every merge gate on a base without classic
# branch protection (#11919). A consumer without CI quick never reports
# that name, so it has no effect there.
: "${ORCH_FINAL_MERGE_REQUIRED_CHECKS_DEFAULT:=CI,lint,Integration PR readiness check,Lint plan-archival completeness,Lint PR body for auto-close keywords against orchestrator-tracking issues,pr-body-lint,review / gate,quick / static-checks}"

# jq definitions shared by the gate filters below and by
# _summarize_final_merge_blockers (scripts/orchestrate_poll_process.sh).
# Callers pass --arg ci (the resolved AUTO_MERGE_REQUIRED_CI_CHECK name)
# and --arg bound (PR_CHECKS_CI_RUN_IDS, or `__unbound__`).
# _mark_superseded tags each check-run with `_superseded`. For most names a
# run is superseded when a newer run of the same name exists (highest id,
# then latest started_at), so a re-run replaces a cancelled attempt. The
# configured CI check name can be shared by jobs of other workflows (here
# `lint` was also the job of lint-plan-archival.yml, which re-ran on every
# body edit of a PR that changes docs/completed/**, and of the PR-body
# lint; both are step groups of the `pr-body-lint` job of pr-checks.yml
# since 2026-11-18, and a branch that predates that
# still reports the old name), so for that
# name a newer run supersedes only when it comes from the same Actions run
# (a re-run attempt) or when both runs are bound CI runs. Otherwise an
# unrelated workflow's `lint` would hide a cancelled CI `lint`.
# _bound_rerun_succeeded (CI name only, PR #9839): a completed run that is
# bound to the CI workflow (PR_CHECKS_CI_RUN_IDS) and has a newer bound run
# of the same name that completed with `success`. The gate filters drop such
# a run, so a failed CI `lint` that a later CI run on the same head passed no
# longer blocks the head forever (#9839: `lint` failed at 17:15 because
# `orchestrate-poll (3)` was cancelled, passed at 18:01, and every merge
# attempt still read `failure`). A newer failure, a still-running newer run,
# or unbound name-only matching keeps the older failure blocking.
PR_CHECKS_JQ_SUPERSEDE_DEFS='
def _run_id: [(.details_url // "") | capture("/actions/runs/(?<id>[0-9]+)(/|$)") | .id] | first;
def _bound_ci_run: ($bound != "__unbound__") and (_run_id as $rid | ($rid != null) and (($bound | split(",") | index($rid)) != null));
def _newer_than($r): [(.id // 0), (.started_at // "")] > [($r.id // 0), ($r.started_at // "")];
def _mark_superseded:
	group_by(.name // "")
	| map(
		if ($ci != "" and $ci != "none" and $ci != "__invalid__" and ((.[0].name // "") == $ci)) then
			. as $grp
			| map(
				. as $r
				| ($r | _run_id) as $rrid
				| ($r | _bound_ci_run) as $rb
				| . + {_superseded: ([$grp[] | select(_newer_than($r) and (((_run_id) as $nid | ($nid != null and $nid == $rrid)) or ($rb and _bound_ci_run)))] | length > 0),
					_bound_rerun_succeeded: ($rb and ([$grp[] | select(_newer_than($r) and _bound_ci_run and .status == "completed" and .conclusion == "success")] | length > 0))}
			)
		else
			max_by([(.id // 0), (.started_at // "")]) as $newest | map(. + {_superseded: (. != $newest)})
		end
	)
	| add // [];
'

# Helper: returns the comma-separated list of check-run names treated as
# blocking for the given base ref. Resolution: branch protection's
# required_status_checks.contexts first (server-side truth), then the
# operator allowlist in ORCH_FINAL_MERGE_REQUIRED_CHECKS, then the
# built-in default. Sentinels passed through verbatim: "*" = legacy mode,
# "" = allow-all.
#
# §15 hygiene: this issues one extra `gh api` call per invocation when
# the base ref is known. The call is fail-fast (gh_retry recognises
# "Branch not protected" 404 as a non-retryable permanent failure), so
# unprotected branches resolve in one round trip and fall through to
# the env var.
_pr_required_check_names_for_base()
{
	local names_for_base_out="" names_for_base_tab=$'\t'
	names_for_base_out="$(_pr_required_check_names_and_source_for_base "${1:-}")"
	echo "${names_for_base_out#*"${names_for_base_tab}"}"
}

# _pr_required_check_names_and_source_for_base <base_ref>
# Issue #11281: same resolution (and the same single protection read) as
# _pr_required_check_names_for_base, but prints one line
# `<source><TAB><csv>`, where <source> names where the set came from:
#   protection — non-empty branch protection required_status_checks.contexts
#   legacy     — "*" for a slash-containing ref that could not be encoded
#   env        — ORCH_FINAL_MERGE_REQUIRED_CHECKS is set (possibly "")
#   default    — the built-in ORCH_FINAL_MERGE_REQUIRED_CHECKS_DEFAULT
# _pr_required_check_names_for_base wraps it and prints only the csv, so its
# output is unchanged for its callers.
_pr_required_check_names_and_source_for_base()
{
	local base_ref="${1:-}"
	local repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local contexts=""
	if [ -n "${base_ref}" ]; then
		local protection_ref
		local protection_json
		# GitHub treats the branch name as a single path segment here, so
		# slash-containing refs (for example release/v1) must be URL-encoded.
		protection_ref="$(printf '%s' "${base_ref}" | jq -sRr '@uri' 2>/dev/null || echo "")"
		# Fall back to Python's byte-safe encoder when the jq helper is not
		# available. If no encoder is available for a slash-containing ref,
		# fail closed to legacy "*" rather than probing the wrong unencoded
		# protection path and silently downgrading branch-protection truth.
		if [ -z "${protection_ref}" ]; then
			protection_ref="$(printf '%s' "${base_ref}" | python3 -c 'import sys, urllib.parse; print(urllib.parse.quote_from_bytes(sys.stdin.buffer.read(), safe=""))' 2>/dev/null || echo "")"
		fi
		if [ -z "${protection_ref}" ]; then
			case "${base_ref}" in
				*/*)
					printf 'legacy\t*\n'
					return 0
					;;
			esac
		fi
		protection_json="$(gh_retry _safe_gh_jq "repos/${repo}/branches/${protection_ref:-${base_ref}}/protection" 2>/dev/null || echo "")"
		if [ -n "${protection_json}" ]; then
			contexts="$(printf '%s' "${protection_json}" | jq -r '
				if (type == "object" and (.required_status_checks // null) != null) then
					(.required_status_checks.contexts // []) | join(",")
				else
					""
				end
			' 2>/dev/null | tail -n1)"
		fi
	fi
	if [ -n "${contexts}" ]; then
		printf 'protection\t%s\n' "${contexts}"
		return 0
	fi
	# ORCH_FINAL_MERGE_REQUIRED_CHECKS resolution: honour an explicit
	# value (possibly the empty string for allow-all) verbatim —
	# `${VAR-…}` not `${VAR:-…}` because an explicit empty string must
	# remain empty (allow-all sentinel). When the var was never set we
	# fall back to the built-in default declared above.
	if [ -n "${ORCH_FINAL_MERGE_REQUIRED_CHECKS+x}" ]; then
		printf 'env\t%s\n' "${ORCH_FINAL_MERGE_REQUIRED_CHECKS}"
	else
		printf 'default\t%s\n' "${ORCH_FINAL_MERGE_REQUIRED_CHECKS_DEFAULT}"
	fi
}

# _pr_checks_blocking_detail <check_runs_json> <required_names_csv> <self_run> <gate_drop_id> [use_required_filter]
# Issue #10137/#10368: fills PR_CHECKS_LAST_BLOCKING_NAMES and
# PR_CHECKS_LAST_BLOCKING_RUN_IDS with the check-runs the blocking count in
# _pr_checks_completed selects. The selection repeats that count's filters
# (the "*" branch and the required-set branch, the shared supersede defs,
# the self-run and the #9212 gate-drop exclusions); keep the two in step
# (tests/test_pr_checks_lib_required_filter.py checks the line count equals
# the blocking count). The optional fifth argument is the count's
# use_required_filter ("true" when omitted): "false" leaves out a completed
# `copilot-pull-request-reviewer` run, as the count does for callers that
# omit BASE_REF (#12790). Reads only the listing passed in. Fails open: on any
# jq error both globals stay empty and it returns 0.
_pr_checks_blocking_detail()
{
	local check_runs_json="${1:-}" names_csv="${2:-}" self_run="${3:-}" gate_drop_id="${4:-}"
	local detail_use_filter="${5:-true}"
	local detail_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" detail_prefix="" detail_selected="" detail_names="" detail_run_ids=""
	local detail_job_ids=""
	PR_CHECKS_LAST_BLOCKING_NAMES=""
	PR_CHECKS_LAST_BLOCKING_RUN_IDS=""
	PR_CHECKS_LAST_BLOCKING_JOB_IDS=""
	if [[ "${detail_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
		detail_prefix="${GITHUB_SERVER_URL:-https://github.com}/${detail_repo}/actions/runs/"
	fi
	detail_selected="$(printf '%s' "${check_runs_json}" | jq -c --arg names "${names_csv}" --arg use_filter "${detail_use_filter}" --arg self_run "${self_run}" --arg gate_drop_id "${gate_drop_id}" --arg prefix "${detail_prefix}" --arg ci "${PR_CHECKS_LAST_CI_NAME:-none}" --arg bound "${PR_CHECKS_CI_RUN_IDS-__unbound__}" "${PR_CHECKS_JQ_SUPERSEDE_DEFS}"'
		def _is_self_check_run: ($self_run != "") and ((.details_url // "") | test("/actions/runs/" + $self_run + "(/|$)"));
		def _is_failed_copilot_review: ($use_filter == "false") and (.status == "completed") and (((.name // "") | tostring) == "copilot-pull-request-reviewer");
		def _is_pending: .status != "completed" or (.conclusion != "success" and .conclusion != "neutral" and .conclusion != "skipped" and (.conclusion != "cancelled" or (._superseded | not)) and (._bound_rerun_succeeded | not));
		($names | split(",") | map(gsub("^\\s+|\\s+$"; ""))) as $required |
		(
			if (type == "array") then
				[.[]? | (.check_runs // [])[]]
			elif (type == "object" and (.check_runs | type == "array")) then
				.check_runs
			else
				null
			end
		) as $runs |
		if ($runs == null) then empty
		else
			[$runs | _mark_superseded | .[] | select(
				(
					if $names == "*" then
						_is_pending and (_is_failed_copilot_review | not)
					else
						(.status != "completed")
						or (
							(.conclusion != "success" and .conclusion != "neutral" and .conclusion != "skipped" and (.conclusion != "cancelled" or (._superseded | not)) and (._bound_rerun_succeeded | not))
							and (.name as $n | $required | index($n))
						)
					end
				)
				and (_is_self_check_run | not)
				and (($gate_drop_id == "") or (((.id // "") | tostring) != $gate_drop_id))
			) | {
				n: ((.name // "") | tostring | gsub("[[:cntrl:]]"; " ")),
				c: ((.conclusion // .status // "unknown") | tostring | gsub("[^A-Za-z0-9_]"; "")),
				r: (((.details_url // "") | tostring) as $u
					| if ($prefix != "" and ($u | startswith($prefix))) then
						(($u | ltrimstr($prefix) | capture("^(?<id>[0-9]+)(/|$)") | .id) // "none")
					else "none" end),
				j: (((.details_url // "") | tostring) as $u
					| if ($prefix != "" and ($u | startswith($prefix))) then
						(($u | ltrimstr($prefix) | capture("^[0-9]+/job/(?<id>[0-9]+)(/|$)") | .id) // "none")
					else "none" end)
			}]
		end
	' 2>/dev/null)" || return 0
	[ -n "${detail_selected}" ] || return 0
	detail_names="$(printf '%s' "${detail_selected}" | jq -r '.[] | "\(.n):\(.c)"' 2>/dev/null)" || return 0
	detail_run_ids="$(printf '%s' "${detail_selected}" | jq -r '.[] | "\(.r):\(.c)"' 2>/dev/null)" || return 0
	detail_job_ids="$(printf '%s' "${detail_selected}" | jq -r '.[] | "\(.j):\(.c)"' 2>/dev/null)" || return 0
	PR_CHECKS_LAST_BLOCKING_NAMES="${detail_names}"
	PR_CHECKS_LAST_BLOCKING_RUN_IDS="${detail_run_ids}"
	PR_CHECKS_LAST_BLOCKING_JOB_IDS="${detail_job_ids}"
	return 0
}

# Helper: Check whether all check-runs on a PR's head commit have
# completed AND none of the check-runs that count as "required"
# are in an unacceptable conclusion (success/neutral/skipped are
# acceptable; cancelled, timed_out, action_required, failure and
# startup_failure block). Returns 0 when nothing is blocking, 1 otherwise
# (including API errors). Sets PR_CHECKS_LAST_REASON on every return.
#
# A cancelled check-run blocks only while it is the newest check-run of
# its name (highest id, then latest started_at): re-running a job creates
# a new check-run with the same name on the same SHA, so a cancelled run
# that a newer run superseded does not block. For the configured CI check
# name (shared with other workflows' jobs) only a newer run from the same
# Actions run, or a bound CI run, supersedes (PR_CHECKS_JQ_SUPERSEDE_DEFS).
# Every other check-run is evaluated on its own: a failed, timed-out or
# still-running run blocks even when a newer run of the same name exists.
# A check-run carries no workflow identity, so a newer same-name run from
# another workflow (until 2026-11-18 this repo had jobs named `lint` outside
# ci.yml, and a branch that predates their fold into pr-checks.yml still
# reports them) must not hide a
# failure or an in-progress run, nor a cancelled run of the CI check.
# Newest is decided before the self-run
# exclusion, so an older cancelled attempt of the caller's own job never
# resurfaces. A cancelled required check with nothing newer is a settled
# failure (pending=0).
#
# The gate's "required" set is resolved per call as:
#   1. Branch protection's `required_status_checks.contexts` on the
#      PR's base ref, when non-empty.
#   2. Comma-separated names in ORCH_FINAL_MERGE_REQUIRED_CHECKS, otherwise.
#   3. The built-in ORCH_FINAL_MERGE_REQUIRED_CHECKS_DEFAULT, if unset.
# Sentinel "*" restores legacy fail-closed-on-any-failure behaviour;
# sentinel "" (env var explicitly empty) makes the gate allow-all.
#
# The check-runs API call uses --paginate --slurp so commits with >100
# check-runs don't hide failures on later pages.
#
# Review-gate supersede (issue #9212). A re-dispatched review run's own
# `review / gate` check-run attaches to the commit the workflow runs on
# (`main`), not to the PR head, so it never supersedes a gate job that
# failed on the head in the PR's first review run (PR #9168: run
# 42736609134 died on a rate limit in 3 seconds and every later green
# review was refused with reason=required_checks_failed). When `review /
# gate` counts as blocking (legacy "*" mode, or it is in the required set)
# and its NEWEST check-run on the head completed with a conclusion other
# than success/neutral/skipped, the gate reads the head's commit statuses
# (one conditional `GET commits/<sha>/statuses?per_page=100`, first page,
# newest first; no call at all when the gate did not fail) and drops that
# one check-run from the blocking count only when the newest status with
# context `ai-review/head-gate` (pinned literal, the value
# scripts/review_head_gate.sh posts; not read from the environment) has state
# success, names the full 40-hex head SHA, was created strictly after
# the check-run's completed_at, and whose `creator.login` equals the
# caller token's own login (one `GET user`, only when every other condition
# holds; the same identity review_head_gate_post_status posts with), so a
# principal that can merely write commit statuses cannot relax the check.
# Every other case keeps blocking. Each
# evaluation logs one `PR_CHECKS_GATE_SUPERSEDED pr=<n> head=<sha>
# failed_run=<actions run id|unknown> check_run=<id> ... outcome=superseded
# status_created_at=<ts>` or `... outcome=skip reason=<token>` line to
# STDERR, because _pr_wait_for_required_checks discards this function's
# stdout and that is the auto-merge path PR #9168 was stuck on. Skip
# reasons: short_head_sha, status_read_failed, no_head_gate_status,
# status_not_success, status_sha_mismatch, status_not_newer,
# unparseable_timestamp, untrusted_status_creator, creator_check_failed.
# PR_CHECKS_LAST_REASON values, PENDING/TOTAL and
# the CI side channel are unaffected.
#
# Usage:  _pr_checks_completed <PR_NUMBER> [<HEAD_SHA>] [<BASE_REF>]
#   HEAD_SHA optional: when omitted, fetched from the PR.
#   BASE_REF optional: callers that pass it (even as "") opt into the
#   required-checks filter. Legacy callers that omit BASE_REF entirely
#   keep the pre-filter "all check-runs must pass" behaviour, except that
#   a failed `copilot-pull-request-reviewer` run does not count.
_pr_checks_completed()
{
	PR_CHECKS_LAST_REASON="query_failed"
	PR_CHECKS_LAST_PENDING=0
	# shellcheck disable=SC2034  # output for callers (documented above)
	PR_CHECKS_LAST_BLOCKING_NAMES=""
	# shellcheck disable=SC2034  # output for callers (documented above)
	PR_CHECKS_LAST_BLOCKING_RUN_IDS=""
	# shellcheck disable=SC2034  # output for callers (documented above)
	PR_CHECKS_LAST_BLOCKING_JOB_IDS=""
	PR_CHECKS_LAST_TOTAL=""
	# Issue #11281 side channel (documented above); never changes the result.
	# shellcheck disable=SC2034  # output for callers (documented above)
	PR_CHECKS_LAST_REQUIRED_SOURCE=""
	PR_CHECKS_LAST_OPTIONAL_FAILED_NAME=""
	PR_CHECKS_LAST_OPTIONAL_FAILED_COUNT=0
	# stderr dropped: _pr_wait_for_required_checks warns once per wait instead
	# of this call repeating an invalid-name warning on every poll.
	PR_CHECKS_LAST_CI_NAME="$(_pr_auto_merge_required_ci_check_name "${3:-}" 2>/dev/null)"
	PR_CHECKS_LAST_CI_STATE="unknown"
	if [ "${PR_CHECKS_LAST_CI_NAME}" = "none" ]; then
		PR_CHECKS_LAST_CI_STATE="disabled"
	fi
	local pr_number="$1"
	local head_sha="${2:-}"
	local base_ref="${3:-}"
	local repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local self_run="${PR_CHECKS_SELF_RUN_ID:-}"
	local use_required_filter="false"
	if [ "$#" -ge 3 ]; then
		use_required_filter="true"
	fi

	# Fetch the PR JSON once if we need the head SHA from it. Callers only
	# opt into required-check filtering when they pass BASE_REF explicitly;
	# every legacy caller that omits BASE_REF keeps the original fail-closed
	# "all check-runs on the head SHA must pass" behaviour.
	if [ -z "${head_sha}" ] || [ "${head_sha}" = "null" ]; then
		local pr_json
		pr_json="$(_pr_checks_wait_read "repos/${repo}/pulls/${pr_number}" || echo "")"
		head_sha="$(printf '%s' "${pr_json}" | jq -r 'if (type == "object" and .head.sha?) then .head.sha else empty end' 2>/dev/null | tail -n1)"
		if [ "${use_required_filter}" = "true" ] && [ -z "${base_ref}" ]; then
			base_ref="$(printf '%s' "${pr_json}" | jq -r 'if (type == "object" and .base.ref?) then .base.ref else empty end' 2>/dev/null | tail -n1)"
		fi
	fi
	if [ -z "${head_sha}" ] || [ "${head_sha}" = "null" ]; then
		echo "  [check-runs] Could not resolve head SHA for PR #${pr_number}. Skipping merge."
		PR_CHECKS_LAST_REASON="unresolved_head_sha"
		return 1
	fi

	local required_names_csv required_names_source="legacy" required_names_line="" required_names_tab=$'\t'
	required_names_csv="*"
	if [ "${use_required_filter}" = "true" ]; then
		# Inside _pr_wait_for_required_checks (issue #9926) the required set
		# is resolved once per wait and base ref: the wait's locals
		# (_pr_wait_memo_active, _pr_wait_required_*) are visible here by
		# dynamic scope. Standalone callers never see them and read
		# protection on every call, as before. The protection read stays on
		# the caller's token (it needs Administration read).
		if [ "${_pr_wait_memo_active:-0}" = "1" ] && [ "${_pr_wait_required_set:-0}" = "1" ] \
			&& [ "${_pr_wait_required_base-}" = "${base_ref}" ]; then
			required_names_csv="${_pr_wait_required_csv-}"
			required_names_source="${_pr_wait_required_source:-unknown}"
		else
			# Issue #11281: the sibling resolver also reports the source (same
			# single protection read); the csv is exactly what
			# _pr_required_check_names_for_base prints.
			required_names_line="$(_pr_required_check_names_and_source_for_base "${base_ref}")"
			required_names_source="${required_names_line%%"${required_names_tab}"*}"
			required_names_csv="${required_names_line#*"${required_names_tab}"}"
			if [ "${_pr_wait_memo_active:-0}" = "1" ]; then
				_pr_wait_required_set=1
				_pr_wait_required_base="${base_ref}"
				_pr_wait_required_csv="${required_names_csv}"
				_pr_wait_required_source="${required_names_source}"
			fi
		fi
	fi
	# shellcheck disable=SC2034  # output for callers (documented above)
	PR_CHECKS_LAST_REQUIRED_SOURCE="${required_names_source}"

	local check_runs_json
	# Fallback to '{}' (NOT '[]') on API failure. The jq filter below has
	# two matching branches: `type == "array"` (production --paginate
	# --slurp shape) and the elif `type == "object"` (legacy single-object
	# shape). An empty object '{}' matches neither — falls through to
	# `else empty`, the numeric guard below trips, and the helper returns
	# 1 (fail-closed). An empty array '[]' would match the first branch
	# and produce `incomplete=0`, fail-OPEN — treating an API error as "no
	# check-runs" and letting the merge proceed.
	check_runs_json="$(_pr_checks_wait_read --paginate --slurp "repos/${repo}/commits/${head_sha}/check-runs?per_page=100" || echo "{}")"
	# Snapshot fingerprint for the wait's back-off (issue #9926): one sorted
	# [id, status, conclusion] entry per check-run, local jq only. Set
	# only inside a wait; "" when the listing is not usable.
	if [ "${_pr_wait_memo_active:-0}" = "1" ]; then
		PR_CHECKS_LAST_CHECK_RUNS_FP="$(printf '%s' "${check_runs_json}" | jq -c '
			try (
				(if (type == "array") then [.[]? | (.check_runs // [])[]]
				elif (type == "object" and (.check_runs | type == "array")) then .check_runs
				else null end)
				| if (. == null) then "" else (map([(.id // 0), (.status // ""), (.conclusion // null)]) | sort) end
			) catch ""
		' 2>/dev/null | tail -n1)"
	fi

	# Side channel for _pr_wait_for_required_checks (issue #6963): the state
	# of the configured CI check (AUTO_MERGE_REQUIRED_CI_CHECK) on this head,
	# from the listing fetched above. Computed before the allow-all return so
	# it is populated on every path that read the check-runs. Every matching
	# run counts (fail closed): a failed or still-running run with that name
	# outranks a successful one, and the API failure sentinel '{}' yields
	# `unknown`, never `success`. One exception, only when the runs are bound
	# to the CI workflow (PR_CHECKS_CI_RUN_IDS): a cancelled run superseded by
	# a newer bound run of the same name is dropped, as in the gate below, so
	# a re-run of a cancelled CI check unblocks the wait. Likewise a completed
	# failure older than the newest successful bound run is dropped
	# (_bound_rerun_succeeded in the gate, PR #9839); a still-running run, or
	# a failure newer than that success, still counts. Unbound (name-only)
	# matching keeps every run, since another workflow's same-name run could
	# otherwise hide the cancellation. The name reaches jq only through --arg.
	# `__invalid__` (a malformed explicit value with no repository default)
	# never matches a check-run: the state stays `unknown` and the wait times
	# out rather than silently dropping the requirement the operator set.
	if [ "${PR_CHECKS_LAST_CI_NAME}" != "none" ] && [ "${PR_CHECKS_LAST_CI_NAME}" != "__invalid__" ]; then
		local ci_state
		ci_state="$(printf '%s' "${check_runs_json}" | jq -r --arg ci "${PR_CHECKS_LAST_CI_NAME}" --arg self_run "${self_run}" --arg sha "${head_sha}" --arg bound "${PR_CHECKS_CI_RUN_IDS-__unbound__}" '
			def _is_self_check_run: ($self_run != "") and ((.details_url // "") | test("/actions/runs/" + $self_run + "(/|$)"));
			def _is_bound_run: ($bound == "__unbound__") or (([(.details_url // "") | capture("/actions/runs/(?<id>[0-9]+)(/|$)") | .id] | first) as $rid
				| ($rid != null) and (($bound | split(",") | index($rid)) != null));
			(
				if (type == "array") then [.[]? | select(type == "object") | (.check_runs // [])[]]
				elif (type == "object" and (.check_runs | type == "array")) then .check_runs
				else null end
			) as $runs |
			if ($runs == null) then "unknown"
			else
				[$runs[] | select(type == "object" and .name == $ci and ((.head_sha // $sha) | tostring | startswith($sha)) and (_is_self_check_run | not) and _is_bound_run)] as $all |
				(if ($bound == "__unbound__") or (($all | length) == 0) then $all
				else ($all | max_by([(.id // 0), (.started_at // "")])) as $newest
					| ([$all[] | select(.status == "completed" and .conclusion == "success")] | max_by([(.id // 0), (.started_at // "")])) as $newest_ok
					| [$all[] | select(.conclusion != "cancelled" or . == $newest)
						| select(
							($newest_ok == null)
							or (.status != "completed")
							or (.conclusion == "success")
							or (([($newest_ok.id // 0), ($newest_ok.started_at // "")] > [(.id // 0), (.started_at // "")]) | not)
						)]
				end) as $m |
				if ([$m[] | select(.status == "completed" and .conclusion != "success")] | length) > 0 then "failure"
				elif ([$m[] | select(.status != "completed")] | length) > 0 then "pending"
				elif ([$m[] | select(.conclusion == "success")] | length) > 0 then "success"
				else "absent" end
			end
		' 2>/dev/null | tail -n1)"
		case "${ci_state}" in
			absent|pending|success|failure) PR_CHECKS_LAST_CI_STATE="${ci_state}" ;;
			*) PR_CHECKS_LAST_CI_STATE="unknown" ;;
		esac
	fi

	# Allow-all sentinel: env var explicitly set to "" means treat every
	# check-run as advisory. Branch protection (when present) is enforced
	# server-side by GitHub at merge time.
	if [ "${required_names_csv}" = "" ]; then
		echo "  [check-runs] Required-checks gate is empty (allow-all); proceeding with merge for PR #${pr_number} (SHA ${head_sha:0:7})."
		PR_CHECKS_LAST_REASON="allow_all"
		return 0
	fi

	# Review-gate supersede (issue #9212; see the comment above this
	# function). The check name is fixed on purpose (not an env var) so the
	# relaxation stays narrow: one check name, one commit, a verdict newer
	# than the failure.
	local gate_sup_check_name="review / gate"
	local gate_sup_drop_id=""
	local gate_sup_countable="false"
	if [ "${required_names_csv}" = "*" ]; then
		gate_sup_countable="true"
	elif jq -n -e --arg names "${required_names_csv}" --arg n "${gate_sup_check_name}" '
		($names | split(",") | map(gsub("^\\s+|\\s+$"; ""))) | index($n) != null
	' >/dev/null 2>&1; then
		gate_sup_countable="true"
	fi
	if [ "${gate_sup_countable}" = "true" ]; then
		# Newest `review / gate` run (same ordering as _newer_than, chosen
		# before the self-run exclusion), emitted only when it failed.
		local gate_sup_failed=""
		gate_sup_failed="$(printf '%s' "${check_runs_json}" | jq -r --arg n "${gate_sup_check_name}" --arg self_run "${self_run}" '
			def _is_self_check_run: ($self_run != "") and ((.details_url // "") | test("/actions/runs/" + $self_run + "(/|$)"));
			(
				if (type == "array") then [.[]? | select(type == "object") | (.check_runs // [])[]]
				elif (type == "object" and (.check_runs | type == "array")) then .check_runs
				else null end
			) as $runs |
			if ($runs == null) then empty
			else
				[$runs[] | select(type == "object" and .name == $n)] as $g |
				if ($g | length) == 0 then empty
				else
					($g | max_by([(.id // 0), (.started_at // "")])) as $r |
					if ($r.status == "completed")
						and (($r.conclusion // "") as $c | ($c != "success" and $c != "neutral" and $c != "skipped"))
						and (($r.id | type) == "number")
						and ((($r.completed_at // "") | type) == "string") and (($r.completed_at // "") != "")
						and (($r | _is_self_check_run) | not)
					then
						"\($r.id)\t\($r.completed_at)\t\(([($r.details_url // "") | tostring | capture("/actions/runs/(?<id>[0-9]+)(/|$)") | .id] | first) // "unknown")"
					else empty end
				end
			end
		' 2>/dev/null | tail -n1)"
		if [ -n "${gate_sup_failed}" ]; then
			local gate_sup_check_id="" gate_sup_failed_at="" gate_sup_run_id="" gate_sup_reason="" gate_sup_created_at=""
			IFS=$'\t' read -r gate_sup_check_id gate_sup_failed_at gate_sup_run_id <<< "${gate_sup_failed}"
			[[ "${gate_sup_run_id}" =~ ^[0-9]+$ ]] || gate_sup_run_id="unknown"
			if ! [[ "${gate_sup_check_id}" =~ ^[0-9]+$ ]]; then
				# Unusable id: the drop could not target the run, keep blocking.
				gate_sup_reason="status_read_failed"
			elif ! [[ "${head_sha}" =~ ^[0-9a-f]{40}$ ]]; then
				# The status must name the full head SHA; a short or odd SHA
				# also never reaches the URL below.
				gate_sup_reason="short_head_sha"
			else
				# §14: no statuses read exists on this path to reuse. The only
				# other statuses read in this file is the combined
				# `commits/<sha>/status` in _pr_ruleset_required_check_blockers,
				# a separate helper the orchestrator calls only on
				# mergeable_state=blocked; there is no cycle-local statuses
				# cache. The list endpoint returns statuses newest first, so
				# the first page holds the newest head-gate status; a miss
				# keeps blocking (no_head_gate_status).
				local gate_sup_statuses_json="" gate_sup_decision=""
				# Pinned to the literal scripts/review_head_gate.sh posts, so an
				# inherited REVIEW_HEAD_GATE_CONTEXT cannot widen which status relaxes
				# the required check.
				local gate_sup_status_ctx="ai-review/head-gate"
				# Inside _pr_wait_for_required_checks (issue #9926) a successful
				# read is reused for the same head SHA for the rest of the wait,
				# unless the newest status of the gate context (the one the
				# decision below reads) is `pending` or absent (then every poll
				# reads again). The list holds history, so superseded pending
				# head-gate entries and unrelated contexts (e.g. the unresolved
				# ai-review/final-ci-merge-pending mark) must not block the memo.
				# A failed read is never cached (status_read_failed, as before).
				# Standalone callers read on every call.
				local gate_sup_status_read_ok=0
				if [ "${_pr_wait_memo_active:-0}" = "1" ] && [ -n "${_pr_wait_statuses_json-}" ] \
					&& [ "${_pr_wait_statuses_sha-}" = "${head_sha}" ]; then
					gate_sup_statuses_json="${_pr_wait_statuses_json}"
					gate_sup_status_read_ok=1
				elif gate_sup_statuses_json="$(_pr_checks_wait_read "repos/${repo}/commits/${head_sha}/statuses?per_page=100" 2>/dev/null)"; then
					gate_sup_status_read_ok=1
					if [ "${_pr_wait_memo_active:-0}" = "1" ]; then
						_pr_wait_statuses_last="${gate_sup_statuses_json}"
						if printf '%s' "${gate_sup_statuses_json}" | jq -e --arg ctx "${gate_sup_status_ctx}" '
							type == "array"
							and ([.[] | select(type == "object" and .context == $ctx)] as $s
								| ($s | length) > 0 and (($s | max_by([(.created_at // ""), (.id // 0)])).state != "pending"))
						' >/dev/null 2>&1; then
							_pr_wait_statuses_sha="${head_sha}"
							_pr_wait_statuses_json="${gate_sup_statuses_json}"
						else
							_pr_wait_statuses_sha=""
							_pr_wait_statuses_json=""
						fi
					fi
				fi
				if [ "${gate_sup_status_read_ok}" = "1" ]; then
					gate_sup_decision="$(printf '%s' "${gate_sup_statuses_json}" | jq -r \
						--arg ctx "${gate_sup_status_ctx}" \
						--arg sha "${head_sha}" --arg failed_at "${gate_sup_failed_at}" '
						if (type != "array") then "skip\tstatus_read_failed"
						else
							[.[] | select(type == "object" and .context == $ctx)] as $s |
							if ($s | length) == 0 then "skip\tno_head_gate_status"
							else
								($s | max_by([(.created_at // ""), (.id // 0)])) as $st |
								if ($st.state != "success") then "skip\tstatus_not_success"
								elif (((($st.url // "") | tostring) | endswith("/statuses/" + $sha)) | not) then "skip\tstatus_sha_mismatch"
								else
									(try ([($st.created_at | fromdateiso8601), ($failed_at | fromdateiso8601)]) catch null) as $ts |
									if ($ts == null) then "skip\tunparseable_timestamp"
									elif ($ts[0] > $ts[1]) then "superseded\t\($st.created_at)\t\(($st.creator.login? // "") | tostring)"
									else "skip\tstatus_not_newer" end
								end
							end
						end
					' 2>/dev/null | tail -n1)"
				fi
				case "${gate_sup_decision}" in
					superseded$'\t'*)
						# Bind the status to its author (review finding, #9212):
						# only a status the token's own login posted (the identity
						# review_head_gate_post_status uses) may relax the check.
						# §14: one `user` read, only on this candidate path (same read
						# as _pr_base_sync_count). A valid login is cached for the
						# shell in PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE, keyed on a
						# fingerprint of GH_TOKEN/GITHUB_TOKEN, so the polls of
						# _pr_wait_for_required_checks do not repeat it and a token
						# switch re-reads. A failed or invalid read is never cached
						# (retried next call). Any read or match failure blocks.
						local gate_sup_creator="" gate_sup_self_login="" gate_sup_token_fp=""
						IFS=$'\t' read -r gate_sup_created_at gate_sup_creator <<< "${gate_sup_decision#superseded$'\t'}"
						gate_sup_token_fp="$(printf '%s|%s' "${GH_TOKEN:-}" "${GITHUB_TOKEN:-}" | sha256sum 2>/dev/null | cut -c1-64)"
						if [ -n "${gate_sup_token_fp}" ] && [ "${PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE_KEY:-}" = "${gate_sup_token_fp}" ]; then
							gate_sup_self_login="${PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE:-}"
						fi
						if [ -z "${gate_sup_self_login}" ]; then
							gate_sup_self_login="$(gh_retry _safe_gh_jq user 2>/dev/null | jq -r 'if type == "object" then (.login // "") else "" end' 2>/dev/null | tail -n1)"
							if [ -n "${gate_sup_token_fp}" ] && [[ "${gate_sup_self_login}" =~ ^[A-Za-z0-9][A-Za-z0-9-]*(\[bot\])?$ ]]; then
								PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE="${gate_sup_self_login}"
								PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE_KEY="${gate_sup_token_fp}"
							fi
						fi
						if ! [[ "${gate_sup_self_login}" =~ ^[A-Za-z0-9][A-Za-z0-9-]*(\[bot\])?$ ]]; then
							gate_sup_reason="creator_check_failed"
						elif [ "${gate_sup_creator}" != "${gate_sup_self_login}" ]; then
							gate_sup_reason="untrusted_status_creator"
						else
							gate_sup_drop_id="${gate_sup_check_id}"
						fi
						;;
					skip$'\t'no_head_gate_status|skip$'\t'status_not_success|skip$'\t'status_sha_mismatch|skip$'\t'status_not_newer|skip$'\t'unparseable_timestamp)
						gate_sup_reason="${gate_sup_decision#skip$'\t'}"
						;;
					*)
						gate_sup_reason="status_read_failed"
						;;
				esac
			fi
			if [ -n "${gate_sup_drop_id}" ]; then
				echo "PR_CHECKS_GATE_SUPERSEDED pr=${pr_number} head=${head_sha} failed_run=${gate_sup_run_id} check_run=${gate_sup_check_id} status_created_at=${gate_sup_created_at} outcome=superseded" >&2
			else
				echo "PR_CHECKS_GATE_SUPERSEDED pr=${pr_number} head=${head_sha} failed_run=${gate_sup_run_id} check_run=${gate_sup_check_id:-unknown} outcome=skip reason=${gate_sup_reason:-status_read_failed}" >&2
			fi
		fi
	fi

	# Self-run exclusion predicate (jq): a check-run hosted by the current
	# GitHub Actions run is never counted as blocking. $self_run="" makes
	# the predicate always false, so the exclusion is a no-op for callers
	# (the orchestrator) that run from a separate workflow off the polled
	# SHA's check-run list. See PR #2703 for the review_rb_judge.sh case.
	local incomplete
	if [ "${required_names_csv}" = "*" ]; then
		# Legacy fail-closed-on-any-failure behaviour (with self-run exclusion).
		# A failed `copilot-pull-request-reviewer` run does not count for
		# callers that omit BASE_REF (use_required_filter=false; not the
		# resolver's fail-closed slash-ref `legacy` path): it reviews a diff and
		# checks nothing, and since 2027-01-01 it fails on every PR, so the
		# poller never merged approved wave PRs (#12790, #12779). A running
		# one still counts, and an operator's explicit "*" counts every run.
		incomplete="$(printf '%s' "${check_runs_json}" | jq -r --arg use_filter "${use_required_filter}" --arg self_run "${self_run}" --arg gate_drop_id "${gate_sup_drop_id}" --arg ci "${PR_CHECKS_LAST_CI_NAME:-none}" --arg bound "${PR_CHECKS_CI_RUN_IDS-__unbound__}" "${PR_CHECKS_JQ_SUPERSEDE_DEFS}"'
			def _is_self_check_run: ($self_run != "") and ((.details_url // "") | test("/actions/runs/" + $self_run + "(/|$)"));
			def _is_failed_copilot_review: ($use_filter == "false") and (.status == "completed") and (((.name // "") | tostring) == "copilot-pull-request-reviewer");
			def _is_pending: .status != "completed" or (.conclusion != "success" and .conclusion != "neutral" and .conclusion != "skipped" and (.conclusion != "cancelled" or (._superseded | not)) and (._bound_rerun_succeeded | not));
			(
				if (type == "array") then
					[.[]? | (.check_runs // [])[]]
				elif (type == "object" and (.check_runs | type == "array")) then
					.check_runs
				else
					null
				end
			) as $runs |
			if ($runs == null) then empty
			else
				[$runs | _mark_superseded | .[] | select(_is_pending and (_is_self_check_run | not)) | select(_is_failed_copilot_review | not) | select(($gate_drop_id == "") or (((.id // "") | tostring) != $gate_drop_id))] | length
			end
		' 2>/dev/null | tail -n1)"
	else
		# Required-set filter: pending check-runs (status != "completed")
		# always block — autofix or any other in-flight workflow shouldn't
		# race a merge — but FAILED check-runs only block when their
		# `name` appears in required_names_csv. This preserves the original
		# "pending blocks" semantic while letting non-required advisory
		# failures (Copilot, optional reviewers, CodeQL, etc.) through.
		# Whitespace around comma-separated tokens is trimmed so operators
		# can format the env var with spaces after commas.
		incomplete="$(printf '%s' "${check_runs_json}" | jq -r --arg names "${required_names_csv}" --arg self_run "${self_run}" --arg gate_drop_id "${gate_sup_drop_id}" --arg ci "${PR_CHECKS_LAST_CI_NAME:-none}" --arg bound "${PR_CHECKS_CI_RUN_IDS-__unbound__}" "${PR_CHECKS_JQ_SUPERSEDE_DEFS}"'
			def _is_self_check_run: ($self_run != "") and ((.details_url // "") | test("/actions/runs/" + $self_run + "(/|$)"));
			($names | split(",") | map(gsub("^\\s+|\\s+$"; ""))) as $required |
			(
				if (type == "array") then
					[.[]? | (.check_runs // [])[]]
				elif (type == "object" and (.check_runs | type == "array")) then
					.check_runs
				else
					null
				end
			) as $runs |
			if ($runs == null) then empty
			else
				[$runs | _mark_superseded | .[] | select(
					(
						(.status != "completed")
						or (
							(.conclusion != "success" and .conclusion != "neutral" and .conclusion != "skipped" and (.conclusion != "cancelled" or (._superseded | not)) and (._bound_rerun_succeeded | not))
							and (.name as $n | $required | index($n))
						)
					)
					and (_is_self_check_run | not)
					and (($gate_drop_id == "") or (((.id // "") | tostring) != $gate_drop_id))
				)] | length
			end
		' 2>/dev/null | tail -n1)"
	fi
	if ! [[ "${incomplete}" =~ ^[0-9]+$ ]]; then
		echo "  [check-runs] Could not query check-runs for PR #${pr_number} (SHA ${head_sha:0:7}). Skipping merge."
		PR_CHECKS_LAST_REASON="query_failed"
		return 1
	fi
	# Side channel for callers that wait: how many of the blocking runs are
	# still running (status != completed, self-run excluded). A blocking
	# result with zero pending runs is a settled failure, not a wait.
	# Every running check-run counts, as in the blocking count above, so a
	# blocking result with pending=0 is always a settled failure.
	PR_CHECKS_LAST_PENDING="$(printf '%s' "${check_runs_json}" | jq -r --arg self_run "${self_run}" '
		def _is_self_check_run: ($self_run != "") and ((.details_url // "") | test("/actions/runs/" + $self_run + "(/|$)"));
		(
			if (type == "array") then [.[]? | (.check_runs // [])[]]
			elif (type == "object" and (.check_runs | type == "array")) then .check_runs
			else [] end
		) | [.[] | select(.status != "completed" and (_is_self_check_run | not))] | length
	' 2>/dev/null | tail -n1)"
	[[ "${PR_CHECKS_LAST_PENDING}" =~ ^[0-9]+$ ]] || PR_CHECKS_LAST_PENDING=0
	# Total non-self check-runs on the head: 0 on a fresh push means CI has
	# not registered yet, which the wait must not read as green.
	PR_CHECKS_LAST_TOTAL="$(printf '%s' "${check_runs_json}" | jq -r --arg self_run "${self_run}" '
		def _is_self_check_run: ($self_run != "") and ((.details_url // "") | test("/actions/runs/" + $self_run + "(/|$)"));
		(
			if (type == "array") then [.[]? | (.check_runs // [])[]]
			elif (type == "object" and (.check_runs | type == "array")) then .check_runs
			else [] end
		) | [.[] | select(_is_self_check_run | not)] | length
	' 2>/dev/null | tail -n1)"
	# Unparseable count: treat as "none registered" so the wait polls the
	# grace intervals rather than reading a jq failure as green.
	[[ "${PR_CHECKS_LAST_TOTAL}" =~ ^[0-9]+$ ]] || PR_CHECKS_LAST_TOTAL=0

	if [ "${incomplete}" -gt 0 ]; then
		if [ "${required_names_csv}" = "*" ]; then
			echo "  [check-runs] PR #${pr_number} has ${incomplete} blocking check-run(s) (SHA ${head_sha:0:7}). Skipping merge."
		else
			echo "  [check-runs] PR #${pr_number} has ${incomplete} blocking required check-run(s) (SHA ${head_sha:0:7}, required-set=${required_names_csv}). Skipping merge."
		fi
		# Issue #10137/#10368: name the blocking runs for the review-blocked
		# judge's settled-check diagnostics. Same listing, no API call;
		# fails open (the globals stay empty).
		_pr_checks_blocking_detail "${check_runs_json}" "${required_names_csv}" "${self_run}" "${gate_sup_drop_id}" "${use_required_filter}" || true
		PR_CHECKS_LAST_REASON="blocking"
		return 1
	fi

	if [ "${required_names_csv}" = "*" ]; then
		echo "  [check-runs] All check-runs completed and acceptable for PR #${pr_number} (SHA ${head_sha:0:7}). Proceeding with merge."
	else
		echo "  [check-runs] All required check-runs completed and acceptable for PR #${pr_number} (SHA ${head_sha:0:7}). Proceeding with merge."
	fi
	# Issue #11281 (TFMS PR #6627): with no required set from branch
	# protection or the operator (source `default`), GitHub enforces nothing
	# and `gh pr merge --auto` merges at once, so a failed check outside the
	# required set landed on the default branch. For the opted-in caller
	# only, name the check names with a failed run on the head. Same
	# listing, local jq only; fills the side channel and never changes this
	# function's return value or reason. Fails closed (count 1, name
	# `unparseable`) when the listing cannot be scanned. Supersession follows
	# the blocking contract above (a check-run carries no workflow identity):
	# a cancelled run counts only while it is the newest run of its name; a
	# failure, timed_out or action_required run is superseded only by a newer
	# same-name run of the same Actions run (a re-run attempt; runs without
	# an Actions run id in details_url compare by name) or, as in
	# _bound_rerun_succeeded (#9839), by a newer successful run of the same
	# name when both are bound CI runs (PR_CHECKS_CI_RUN_IDS), so a newer
	# same-name success from another workflow cannot hide it. Only a completed
	# newer run supersedes; a queued or running one keeps the failure counted.
	# GitHub's own Copilot reviewer (`copilot-pull-request-reviewer`) is left
	# out: it comments on a diff and checks nothing. Since 2027-01-01 it fails
	# on every PR with `custom_instructions_too_large`, which withheld the
	# merge of approved, green PRs (#12790, #12779) on every such base.
	if [ "${PR_CHECKS_OPTIONAL_FAILURE_GATE_CALLER:-false}" = "true" ] && [ "${required_names_source}" = "default" ]; then
		local optional_failed_line="" optional_failed_count="" optional_failed_name=""
		optional_failed_line="$(printf '%s' "${check_runs_json}" | jq -r --arg self_run "${self_run}" --arg gate_drop_id "${gate_sup_drop_id}" --arg bound "${PR_CHECKS_CI_RUN_IDS-__unbound__}" '
			def _is_self_check_run: ($self_run != "") and ((.details_url // "") | test("/actions/runs/" + $self_run + "(/|$)"));
			def _opt_run_id: [(.details_url // "") | capture("/actions/runs/(?<id>[0-9]+)(/|$)") | .id] | first;
			def _opt_bound_ci_run: ($bound != "__unbound__") and (_opt_run_id as $rid | ($rid != null) and (($bound | split(",") | index($rid)) != null));
			(
				if (type == "array") then [.[]? | select(type == "object") | (.check_runs // [])[]]
				elif (type == "object" and (.check_runs | type == "array")) then .check_runs
				else null end
			) as $runs |
			if ($runs == null) then empty
			else
				[$runs[]
					| select(type == "object")
					| select((_is_self_check_run) | not)
					| select(($gate_drop_id == "") or (((.id // "") | tostring) != $gate_drop_id))
					| select(((.name // "") | tostring | startswith("review / ")) | not)
					| select(((.name // "") | tostring) != "copilot-pull-request-reviewer")
				] as $scan
				| [$scan[]
					| . as $r
					| ($r | _opt_run_id) as $rrid
					| ($r | _opt_bound_ci_run) as $rbound
					| ($r.conclusion // "") as $rconc
					| select(.status == "completed" and ($rconc as $c | ["failure", "timed_out", "cancelled", "action_required"] | index($c)))
					| select(([$scan[]
						| select(((.name // "") | tostring) == (($r.name // "") | tostring))
						| select(.status == "completed")
						| select(($rconc == "cancelled") or (_opt_run_id == $rrid) or ($rbound and _opt_bound_ci_run and .conclusion == "success"))
						| select([(.id // 0), (.started_at // "")] > [($r.id // 0), ($r.started_at // "")])
					] | length) == 0)
					| (.name // "") | tostring | gsub("[^A-Za-z0-9._/()-]"; "_") | .[0:100]
				]
				| unique
				| "\(length)\t\(.[0] // "")"
			end
		' 2>/dev/null | tail -n1)"
		IFS=$'\t' read -r optional_failed_count optional_failed_name <<< "${optional_failed_line}"
		if ! [[ "${optional_failed_count}" =~ ^[0-9]+$ ]]; then
			optional_failed_count=1
			optional_failed_name="unparseable"
		fi
		[ "${optional_failed_count}" -eq 0 ] || [ -n "${optional_failed_name}" ] || optional_failed_name="unnamed"
		PR_CHECKS_LAST_OPTIONAL_FAILED_COUNT="${optional_failed_count}"
		PR_CHECKS_LAST_OPTIONAL_FAILED_NAME="${optional_failed_name}"
	fi
	PR_CHECKS_LAST_REASON="ok"
	return 0
}

# ---------------------------------------------------------------------------
# _pr_ruleset_required_check_blockers HEAD_SHA BASE_REF
#
# Names the repository-ruleset required status checks that are not passing
# on HEAD_SHA. _pr_checks_completed reads required names only from classic
# branch protection and judges only check-runs, so a ruleset-required commit
# status (for example `coding-workflows/workflow-integrity`) is invisible to
# it. shubhodeep1/fun-token-multi-chain#579 spent all three final-merge
# attempts on a PR GitHub reported as mergeable_state=blocked for exactly
# that reason.
#
# Input:  HEAD_SHA (40 hex), BASE_REF (branch name; URL-encoded here).
# Output: PR_RULESET_BLOCKERS_SUMMARY, a comma list of "context (state)"
#         where state is failure / error / pending / missing.
# Return: 0 no blockers (or the base has no ruleset-required checks),
#         1 at least one blocker,
#         2 a lookup failed; callers fail open and keep their old behaviour.
# API calls (§15): 1 (GET rules/branches/<base>) when no required checks
# are configured; otherwise +1 (GET commits/<sha>/status) and +1
# (GET commits/<sha>/check-runs) only when some context has no commit
# status. Callers should invoke it only when GitHub already reports the PR
# as mergeable_state=blocked, so unblocked merges pay nothing.
# Matching is by context name. A context is satisfied by its commit status
# (success) or, when it has none, by its newest check-run of that name
# (success / neutral / skipped). Neither present counts as `missing`, which
# GitHub also treats as blocking.
# ---------------------------------------------------------------------------
_pr_ruleset_required_check_blockers()
{
	PR_RULESET_BLOCKERS_SUMMARY=""
	local head_sha="$1"
	local base_ref="$2"
	local repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	[[ "${head_sha}" =~ ^[0-9a-f]{40}$ ]] || return 2
	[ -n "${base_ref}" ] && [ -n "${repo}" ] || return 2

	local ruleset_base_enc
	ruleset_base_enc="$(printf '%s' "${base_ref}" | jq -sRr '@uri' 2>/dev/null || echo "")"
	[ -n "${ruleset_base_enc}" ] || return 2

	local rules_json ruleset_contexts_json
	rules_json="$(gh_retry _safe_gh_jq "repos/${repo}/rules/branches/${ruleset_base_enc}?per_page=100" 2>/dev/null)" || return 2
	ruleset_contexts_json="$(printf '%s' "${rules_json}" | jq -c '
		if type == "array" then
			[.[] | select(type == "object" and .type == "required_status_checks")
				| (.parameters.required_status_checks // [])[] | .context // empty | strings]
			| unique
		else error("unexpected rules payload") end
	' 2>/dev/null)" || return 2
	[ -n "${ruleset_contexts_json}" ] || return 2
	if [ "${ruleset_contexts_json}" = "[]" ]; then
		return 0
	fi

	local combined_status_json
	combined_status_json="$(gh_retry _safe_gh_jq "repos/${repo}/commits/${head_sha}/status?per_page=100" 2>/dev/null)" || return 2
	printf '%s' "${combined_status_json}" | jq -e 'type == "object"' >/dev/null 2>&1 || return 2

	# Check-runs are fetched only when a required context has no commit status.
	local ruleset_check_runs_json='[]'
	if printf '%s' "${combined_status_json}" | jq -e --argjson req "${ruleset_contexts_json}" '
		[(.statuses // [])[] | .context] as $seen | [$req[] as $ctx | select(($seen | index($ctx)) == null)] | length > 0
	' >/dev/null 2>&1; then
		ruleset_check_runs_json="$(gh_retry _safe_gh_jq --paginate --slurp "repos/${repo}/commits/${head_sha}/check-runs?per_page=100" 2>/dev/null)" || return 2
		ruleset_check_runs_json="$(printf '%s' "${ruleset_check_runs_json}" | jq -c '
			if type == "array" then [.[]? | select(type == "object") | (.check_runs // [])[]]
			elif (type == "object" and (.check_runs | type == "array")) then .check_runs
			else error("unexpected check-runs payload") end
		' 2>/dev/null)" || return 2
	fi

	PR_RULESET_BLOCKERS_SUMMARY="$(printf '%s' "${combined_status_json}" | jq -r \
		--argjson req "${ruleset_contexts_json}" --argjson runs "${ruleset_check_runs_json}" '
		(.statuses // []) as $statuses |
		[$req[] as $ctx |
			([$statuses[] | select(.context == $ctx)] | first) as $st |
			if $st != null then
				(if $st.state == "success" then empty else "\($ctx) (\($st.state))" end)
			else
				([$runs[] | select(.name == $ctx)] | max_by([(.id // 0), (.started_at // "")])) as $run |
				if $run == null then "\($ctx) (missing)"
				elif $run.status != "completed" then "\($ctx) (pending)"
				elif ($run.conclusion == "success" or $run.conclusion == "neutral" or $run.conclusion == "skipped") then empty
				else "\($ctx) (\($run.conclusion // "unknown"))" end
			end
		] | join(", ")
	' 2>/dev/null)" || { PR_RULESET_BLOCKERS_SUMMARY=""; return 2; }

	[ -n "${PR_RULESET_BLOCKERS_SUMMARY}" ] && return 1
	return 0
}

# ---------------------------------------------------------------------------
# _pr_sync_merge_blocked_guard <pr_json|pr_number> [base_ref] [blockers_hint]
#
# Issue #9939. Refuses a synchronous (non --auto) `gh pr merge` while GitHub
# reports the PR as mergeable_state=blocked. The pipeline merges with the
# owner's admin GH_PAT, and a direct merge of a blocked PR by an admin is a
# ruleset bypass: every merge on main from 2026-11-21 12:23 UTC landed that
# way (rule-suite log: `Required status check "lint" is expected.`), because
# _pr_ruleset_required_check_blockers matches by name and counted the
# dispatched final CI's `lint` check-run, which GitHub never evaluates for
# the PR. Callers defer to their existing retry (next poll, the judge firing
# again, or GitHub's own auto-merge) instead.
#
# Input:  $1 the PR's REST JSON (a value starting with `{`, used as it is),
#         or a PR number (digits; then 1 GET pulls/<n>).
#         $2 optional base ref; wins over .base.ref.
#         $3 optional blockers summary the caller already computed; when
#         given, no ruleset lookup is made.
# Output: SYNC_MERGE_BLOCKED_GUARD_STATE (mergeable_state, or none /
#         unreadable), SYNC_MERGE_BLOCKED_GUARD_BLOCKERS.
# Return: 0 proceed, 1 defer.
# Decision:
#   blocked                  -> defer; blockers from $3, else from
#                               _pr_ruleset_required_check_blockers
#                               (rc 1 -> its summary, else `unknown`).
#   unknown / null / missing -> defer (GitHub is still computing it).
#   unreadable input         -> defer (fails closed: merging past a rule is
#                               security-sensitive).
#   anything else (clean, unstable, has_hooks, behind, dirty, draft)
#                            -> proceed, no output; GitHub itself refuses
#                               dirty and draft.
# Deferral log (one line; blockers last because the summary has spaces):
#   SYNC_MERGE_BLOCKED_GUARD outcome=deferred pr=<n> head=<sha|unknown>
#     state=<blocked|unknown|none|unreadable> blockers=<summary|unknown|none>
# Switch: PR_SYNC_MERGE_BLOCKED_GUARD_ENABLED (default true). Only false / 0 /
# no / off (any case) disables it; then it logs
# `SYNC_MERGE_BLOCKED_GUARD outcome=disabled pr=<n>` and returns 0 with no
# API call. A consumer that relies on admin-bypass merges sets it to false.
# API calls (§15): 0 for JSON input, 1 GET for a PR number, plus the 1-3
# GETs of _pr_ruleset_required_check_blockers only when the state is
# blocked and no hint is given.
# Issue #9993 (G3): when the blockers are exactly
# `<FINAL_CI_WIRING_STATUS_CONTEXT> (missing)` (default `ci/final`), the
# deferral also calls _pr_final_ci_wiring_behind_update ... blocked_status
# (its own budget; it acts only on a head whose final CI run succeeded). The
# guard's return value and its SYNC_MERGE_BLOCKED_GUARD line are unchanged.
# ---------------------------------------------------------------------------
_pr_sync_merge_blocked_guard()
{
	local guard_input="${1:-}"
	local guard_base_ref="${2:-}"
	local guard_blockers_hint="${3:-}"
	local guard_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local guard_pr_json="" guard_pr="" guard_head="" guard_state="" guard_blockers=""
	SYNC_MERGE_BLOCKED_GUARD_STATE=""
	SYNC_MERGE_BLOCKED_GUARD_BLOCKERS=""

	if [[ "${guard_input}" =~ ^[0-9]+$ ]]; then
		guard_pr="${guard_input}"
	fi

	local guard_enabled="${PR_SYNC_MERGE_BLOCKED_GUARD_ENABLED:-true}"
	case "$(printf '%s' "${guard_enabled}" | tr '[:upper:]' '[:lower:]')" in
		false|0|no|off)
			if [ -z "${guard_pr}" ] && [ "${guard_input:0:1}" = "{" ]; then
				guard_pr="$(printf '%s' "${guard_input}" | jq -r '.number // empty' 2>/dev/null || true)"
			fi
			echo "SYNC_MERGE_BLOCKED_GUARD outcome=disabled pr=${guard_pr:-unknown}"
			return 0
			;;
	esac

	if [ -n "${guard_pr}" ]; then
		if [ -n "${guard_repo}" ]; then
			guard_pr_json="$(gh_retry _safe_gh_jq "repos/${guard_repo}/pulls/${guard_pr}" 2>/dev/null)" || guard_pr_json=""
		fi
	elif [ "${guard_input:0:1}" = "{" ]; then
		guard_pr_json="${guard_input}"
	fi

	if [ -z "${guard_pr_json}" ] || ! printf '%s' "${guard_pr_json}" | jq -e 'type == "object"' >/dev/null 2>&1; then
		guard_state="unreadable"
	else
		[ -n "${guard_pr}" ] || guard_pr="$(printf '%s' "${guard_pr_json}" | jq -r '(.number // empty) | tostring' 2>/dev/null || true)"
		guard_head="$(printf '%s' "${guard_pr_json}" | jq -r '.head.sha // empty' 2>/dev/null || true)"
		[[ "${guard_head}" =~ ^[0-9a-f]{40}$ ]] || guard_head=""
		[ -n "${guard_base_ref}" ] || guard_base_ref="$(printf '%s' "${guard_pr_json}" | jq -r '.base.ref // empty' 2>/dev/null || true)"
		guard_state="$(printf '%s' "${guard_pr_json}" | jq -r '.mergeable_state // empty' 2>/dev/null || true)"
		[[ "${guard_state}" =~ ^[a-z_]+$ ]] || guard_state=""
		[ -n "${guard_state}" ] || guard_state="none"
	fi

	case "${guard_state}" in
		blocked)
			if [ -n "${guard_blockers_hint}" ]; then
				guard_blockers="${guard_blockers_hint}"
			elif [ -n "${guard_head}" ] && declare -F _pr_ruleset_required_check_blockers >/dev/null 2>&1; then
				local guard_ruleset_rc=0
				_pr_ruleset_required_check_blockers "${guard_head}" "${guard_base_ref}" || guard_ruleset_rc=$?
				if [ "${guard_ruleset_rc}" = "1" ] && [ -n "${PR_RULESET_BLOCKERS_SUMMARY:-}" ]; then
					guard_blockers="${PR_RULESET_BLOCKERS_SUMMARY}"
				else
					guard_blockers="unknown"
				fi
			else
				guard_blockers="unknown"
			fi
			;;
		unknown|none|unreadable)
			guard_blockers="unknown"
			;;
		*)
			SYNC_MERGE_BLOCKED_GUARD_STATE="${guard_state}"
			return 0
			;;
	esac

	SYNC_MERGE_BLOCKED_GUARD_STATE="${guard_state}"
	SYNC_MERGE_BLOCKED_GUARD_BLOCKERS="${guard_blockers}"
	echo "SYNC_MERGE_BLOCKED_GUARD outcome=deferred pr=${guard_pr:-unknown} head=${guard_head:-unknown} state=${guard_state} blockers=${guard_blockers}"
	# Issue #9993 (G3): a green head blocked only by a missing final-CI status
	# may sit on a branch whose workflow copy cannot post it; route it to the
	# CI-wiring update. The guard still defers. A caller that set
	# REVIEW_FINAL_CI_WORKFLOW to empty (final CI off) gets no wiring call.
	local guard_wiring_wf=""
	if [ "${guard_state}" = "blocked" ] && [ -n "${guard_head}" ] && [ -n "${guard_pr}" ] \
		&& [ "${guard_blockers}" = "${FINAL_CI_WIRING_STATUS_CONTEXT:-ci/final} (missing)" ] \
		&& declare -F _pr_final_ci_wiring_behind_update >/dev/null 2>&1 \
		&& guard_wiring_wf="$(_pr_final_ci_wiring_workflow)"; then
		_pr_final_ci_wiring_behind_update "${guard_pr}" "${guard_head}" "${guard_base_ref}" "${guard_wiring_wf}" blocked_status || true
	fi
	return 1
}

# ---------------------------------------------------------------------------
# _pr_merge_open_guard <pr_number> <bound_head_sha> <phase> [<pr_json>]
#
# Issue #10260 (re-issued from #10049). A review run merged
# tele-funtoken-msg-scoring PR #5800 22 minutes after a maintainer closed it
# without merging: the gate passed while the PR was open, the merge job
# started after the close, and GitHub accepts a merge of a closed, unmerged
# PR whose branch still exists (`--match-head-commit` binds only the head).
# Every review merge path calls this guard when it starts (before the merge
# lease or a branch update) and once more right before the merge call.
#
# Input:  $1 PR number; $2 the head SHA the job is bound to (40-hex);
#         $3 phase (start|pre_merge|lease; used only in warnings);
#         $4 optional PR REST JSON (a value starting with `{`, used as it
#         is, no call); otherwise 1 GET pulls/<n>.
# Output: PR_MERGE_OPEN_GUARD_REASON (empty on proceed),
#         PR_MERGE_OPEN_GUARD_CLOSED_AT (ISO-8601 or empty),
#         PR_MERGE_OPEN_GUARD_BASE_REF (.base.ref or empty).
# Return: 0 proceed, 1 refuse (merge nothing).
# Decision, in order:
#   invalid input / failed read / non-object JSON / state not open|closed
#                            -> pr_state_unavailable (fails closed)
#   closed and merged_at set -> pr_merged
#   closed                   -> pr_closed
#   draft                    -> pr_draft
#   head.sha != bound        -> head_moved
# Log (one stdout line per job on a refusal; PR_MERGE_OPEN_GUARD_LOGGED):
#   AUTOFIX_MERGE_SKIPPED pr=<n> head_sha=<sha> reason=pr_closed closed_at=<iso>
#   AUTOFIX_MERGE_SKIPPED pr=<n> head_sha=<sha> reason=<reason>
# pr_state_unavailable also emits a ::warning:: naming the phase.
# Switch: PR_MERGE_OPEN_GUARD_ENABLED (default true). Only false / 0 / no /
# off (any case) disables it; then it returns 0 with no log and no call.
# API calls (§14): 0 for JSON input, 1 GET otherwise. Never called inside a
# wait loop.
# Audit (§14): callers that already hold a fresh PR read pass it as $4 (0
# calls); the GET runs only where no read exists after the last wait, since
# the guard needs the live pre-merge state.
# ---------------------------------------------------------------------------
_pr_merge_open_guard()
{
	local open_guard_pr="${1:-}" open_guard_bound="${2:-}" open_guard_phase="${3:-unknown}" open_guard_input="${4:-}"
	local open_guard_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local open_guard_json="" open_guard_fields="" open_guard_state="" open_guard_draft="" open_guard_head=""
	local open_guard_closed_at="" open_guard_merged_at="" open_guard_reason=""
	PR_MERGE_OPEN_GUARD_REASON=""
	PR_MERGE_OPEN_GUARD_CLOSED_AT=""
	PR_MERGE_OPEN_GUARD_BASE_REF=""

	case "$(printf '%s' "${PR_MERGE_OPEN_GUARD_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
		false|0|no|off) return 0 ;;
	esac

	if ! [[ "${open_guard_pr}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${open_guard_bound}" =~ ^[0-9a-f]{40}$ ]]; then
		open_guard_reason="pr_state_unavailable"
	elif [ "${open_guard_input:0:1}" = "{" ]; then
		open_guard_json="${open_guard_input}"
	elif [ -n "${open_guard_repo}" ]; then
		open_guard_json="$(gh_retry _safe_gh_jq "repos/${open_guard_repo}/pulls/${open_guard_pr}" 2>/dev/null)" || open_guard_json=""
	fi

	if [ -z "${open_guard_reason}" ]; then
		if [ -z "${open_guard_json}" ] || ! open_guard_fields="$(printf '%s' "${open_guard_json}" | jq -r '
			if type != "object" then error("not an object") else . end
			| [ (if (.state | type) == "string" then .state else "" end),
				(if .draft == true then "true" else "false" end),
				(if (.head | type) == "object" and (.head.sha | type) == "string" then .head.sha else "" end),
				(if (.closed_at | type) == "string" then .closed_at else "" end),
				(if (.merged_at | type) == "string" then .merged_at else "" end),
				(if (.base | type) == "object" and (.base.ref | type) == "string" then .base.ref else "" end) ]
			| map(gsub("[\u001f\n\r]"; "")) | join("\u001f")' 2>/dev/null)"; then
			open_guard_reason="pr_state_unavailable"
		else
			# Unit separator (not whitespace), so empty fields keep their place.
			IFS=$'\x1f' read -r open_guard_state open_guard_draft open_guard_head open_guard_closed_at open_guard_merged_at PR_MERGE_OPEN_GUARD_BASE_REF <<< "${open_guard_fields}"
			[[ "${open_guard_closed_at}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z$ ]] || open_guard_closed_at=""
			[[ "${PR_MERGE_OPEN_GUARD_BASE_REF}" =~ ^[A-Za-z0-9._/-]+$ ]] || PR_MERGE_OPEN_GUARD_BASE_REF=""
			PR_MERGE_OPEN_GUARD_CLOSED_AT="${open_guard_closed_at}"
			case "${open_guard_state}" in
				closed)
					if [ -n "${open_guard_merged_at}" ]; then
						open_guard_reason="pr_merged"
					else
						open_guard_reason="pr_closed"
					fi
					;;
				open)
					if [ "${open_guard_draft}" = "true" ]; then
						open_guard_reason="pr_draft"
					elif [ "${open_guard_head}" != "${open_guard_bound}" ]; then
						open_guard_reason="head_moved"
					fi
					;;
				*)
					open_guard_reason="pr_state_unavailable"
					;;
			esac
		fi
	fi

	[ -n "${open_guard_reason}" ] || return 0
	PR_MERGE_OPEN_GUARD_REASON="${open_guard_reason}"
	if [ "${open_guard_reason}" = "pr_state_unavailable" ]; then
		echo "::warning::Could not read the live state of PR #${open_guard_pr:-unknown} (phase ${open_guard_phase}); failing closed: nothing is merged. A review merge path that marks this head (FINAL_CI_MERGE_PENDING reason=open_guard_unavailable) is retried by the merge-train poll tick; otherwise only a new review run retries."
	fi
	if [ "${PR_MERGE_OPEN_GUARD_LOGGED:-}" != "true" ]; then
		PR_MERGE_OPEN_GUARD_LOGGED="true"
		if [ "${open_guard_reason}" = "pr_closed" ]; then
			echo "AUTOFIX_MERGE_SKIPPED pr=${open_guard_pr:-unknown} head_sha=${open_guard_bound:-unknown} reason=pr_closed closed_at=${open_guard_closed_at:--}"
		else
			echo "AUTOFIX_MERGE_SKIPPED pr=${open_guard_pr:-unknown} head_sha=${open_guard_bound:-unknown} reason=${open_guard_reason}"
		fi
	fi
	return 1
}

# _pr_merge_open_guard_release_lease <pr_number> <base_ref>
#
# Issue #10260: a review merge job that refused a closed PR
# (_pr_merge_open_guard reason pr_closed) gives back the merge lease when
# that PR holds it, so younger PRs are not kept waiting for the TTL. A single
# holder gets a `released` record; with several holders only its row is
# removed (`released` when none are left). A lost compare-and-swap (rc 3) is
# re-read and retried once. Logs `MERGE_LEASE ... mode=release
# outcome=released reason=pr_closed` only when it released something. Fails
# open: a read or write failure only warns (the merge-train tick frees a
# closed holder as `holder_closed`). API: 1-2 reads plus at most 2 writes.
_pr_merge_open_guard_release_lease()
{
	local open_rel_pr="${1:-}" open_rel_base="${2:-}" open_rel_attempt open_rel_rc open_rel_rows
	[[ "${open_rel_pr}" =~ ^[1-9][0-9]*$ ]] || return 0
	declare -F _merge_lease_enabled >/dev/null 2>&1 || return 0
	_merge_lease_enabled || return 0
	_merge_lease_valid_base "${open_rel_base}" || return 0
	for open_rel_attempt in 1 2; do
		open_rel_rc=0
		_merge_lease_read "${open_rel_base}" || open_rel_rc=$?
		if [ "${open_rel_rc}" -eq 2 ]; then
			return 0
		elif [ "${open_rel_rc}" -ne 0 ]; then
			echo "::warning::Could not read the merge lease on ${open_rel_base} to release it for closed PR #${open_rel_pr}; the merge-train tick frees it."
			return 0
		fi
		[ "${MERGE_LEASE_STATE:-}" = "held" ] || return 0
		open_rel_rc=0
		# Every holder row of the record (live or expired); a single-holder
		# record is its one row, so this covers both record shapes.
		open_rel_rows="${MERGE_LEASE_HOLDER_ALL_ROWS:-}"
		if [ -z "$(_merge_lease_holder_row "${open_rel_pr}" "${open_rel_rows}")" ]; then
			return 0
		fi
		open_rel_rows="$(_merge_lease_rows_without "${open_rel_pr}" "${open_rel_rows}")"
		if [ -z "${open_rel_rows}" ]; then
			_merge_lease_write "${open_rel_base}" released "${open_rel_pr}" "${MERGE_LEASE_HEAD:-}" "" || open_rel_rc=$?
		else
			_merge_lease_write_holders "${open_rel_base}" "${open_rel_rows}" || open_rel_rc=$?
		fi
		if [ "${open_rel_rc}" -eq 0 ]; then
			_merge_lease_log "${open_rel_pr}" "${open_rel_base}" release released pr_closed
			return 0
		fi
		[ "${open_rel_rc}" -eq 3 ] || break
	done
	echo "::warning::Could not release the merge lease on ${open_rel_base} for closed PR #${open_rel_pr}; the merge-train tick frees it."
	return 0
}

# Issue #10888: `_merge_lease_release_hold_holder <pr> <base> <head>
# <hold_reason> <mode>`. A PR that _merge_lease_gate makes wait on the
# `.claude` live-copy hold (hold_reason claude_live_copy_hold or
# claude_live_copy_unknown) gives back the lease slot it already holds;
# before, it kept the slot until the TTL (#10809 blocked four PRs for 8
# hours). Same read / row removal / writers / one compare-and-swap retry as
# _pr_merge_open_guard_release_lease. No skip entry is written: the PR keeps
# its ai:merge-lease-wait label, so the merge-train tick reaches it as a
# queued waiter and its grant-time _merge_lease_pr_eligible (apply mode)
# re-runs the hold check, exactly as for a waiter that never held a slot. A
# confirmed hold then gets the visible hold (latch comment, ai:needs-human,
# auto-merge withdrawn); an unknown result is unlabelled and re-dispatched by
# the sweep, and a cleared one is granted again (judge_decision included). A
# skip entry would pass the head over before that check (hard) or keep a
# judge_decision waiter parked (soft: cleared only by a confirmed head-gate).
# The PR's own skip entries (its `_unparked` marker) are dropped, so the tick
# does not pass the head over. A PR that holds no row is a no-op with no
# write; on the compare-and-swap retry a row whose head or acquired time
# changed (re-acquired meanwhile) is left alone. The caller skips a
# head_moved result (a newer run owns the PR) and a failed wait label.
# Only with MERGE_LEASE_REVOKE_ENABLED on. Logs `MERGE_LEASE ...
# outcome=released reason=<hold_reason>` when it released. Fails open: a read
# or write failure only warns (the tick or the TTL frees the slot). Always
# returns 0. API: 1-2 reads plus at most 2 writes.
_merge_lease_release_hold_holder()
{
	local rhh_pr="${1:-}" rhh_base="${2:-}" rhh_head="${3:-}" rhh_reason="${4:-}" rhh_mode="${5:-}"
	local rhh_attempt rhh_rc rhh_rows rhh_row rhh_acquired rhh_first_key="" rhh_key
	[[ "${rhh_pr}" =~ ^[1-9][0-9]*$ ]] || return 0
	case "${rhh_reason}" in
		claude_live_copy_hold|claude_live_copy_unknown) ;;
		*) return 0 ;;
	esac
	_merge_lease_revoke_enabled || return 0
	_merge_lease_valid_base "${rhh_base}" || return 0
	for rhh_attempt in 1 2; do
		rhh_rc=0
		_merge_lease_read "${rhh_base}" || rhh_rc=$?
		if [ "${rhh_rc}" -eq 2 ]; then
			# Issue #10888 step 3: no lease ref on this base, so no slot to give
			# back. The merge-train tick lists existing lease refs
			# (git/matching-refs) and, since #12937, bases with a labelled
			# waiter but no ref (_mt_merge_lease_recordless_bases, which seeds
			# the same record on its first visit). Seed an empty released
			# record (no holder, no skip entry; `pr=` empty parses as released)
			# through the create path a first acquire uses: the tick then
			# reaches the waiter like any other and its apply-mode eligibility
			# re-runs the hold. A lost create race (3) means the ref exists now.
			# A failed write (1) is tried once more after a re-read (the loop's
			# second attempt). Fail-open: a second failure only warns, and the
			# tick's own seed on its next visit is the fallback.
			# API: at most 3 calls per write attempt (two attempts at most), once
			# per base (the ref then exists).
			rhh_rc=0
			_merge_lease_write "${rhh_base}" released "" "" "" || rhh_rc=$?
			if [ "${rhh_rc}" -eq 0 ]; then
				_merge_lease_log "${rhh_pr}" "${rhh_base}" "${rhh_mode}" seeded "${rhh_reason}"
				# Holder `-`: the seeded record has none (an empty 8th argument
				# would fall back to MERGE_LEASE_PR).
				_merge_lease_metric seeded "${rhh_base}" "${rhh_pr}" "${rhh_mode}" "${rhh_reason}" "" "" - || true
			elif [ "${rhh_rc}" -ne 3 ]; then
				[ "${rhh_attempt}" -eq 2 ] || continue
				echo "::warning::Could not create the merge lease record on ${rhh_base} for waiting PR #${rhh_pr} (${rhh_reason}); the merge-train tick creates it when it next visits this base with the waiter labelled."
			fi
			return 0
		elif [ "${rhh_rc}" -ne 0 ]; then
			echo "::warning::Could not read the merge lease on ${rhh_base} to release it for PR #${rhh_pr} at ${rhh_head:-?} (${rhh_reason}); the merge-train tick or the TTL frees it."
			return 0
		fi
		[ "${MERGE_LEASE_STATE:-}" = "held" ] || return 0
		rhh_rc=0
		# Every holder row of the record (live or expired); a single-holder
		# record is its one row, so this covers both record shapes.
		rhh_rows="${MERGE_LEASE_HOLDER_ALL_ROWS:-}"
		rhh_row="$(_merge_lease_holder_row "${rhh_pr}" "${rhh_rows}")"
		[ -n "${rhh_row}" ] || return 0
		# Row head and acquired time: after a lost compare-and-swap, a row
		# that changed is a new acquisition (another run) and stays.
		rhh_key="$(printf '%s\n' "${rhh_row}" | awk '{ print $2 " " $4 }')"
		[ -n "${rhh_first_key}" ] || rhh_first_key="${rhh_key}"
		[ "${rhh_key}" = "${rhh_first_key}" ] || return 0
		rhh_acquired="$(printf '%s\n' "${rhh_row}" | awk '{ print $4 }')"
		# Drop this PR's own skip entries: a holder carries at most its
		# hard `_unparked` marker (issue #10044), and a kept marker makes the
		# tick pass the still-labelled head over as skip_head_unchanged before
		# its apply-mode re-check. This resets that head's one un-park; the
		# re-check still gates every re-grant. Subshell-local (see the gate).
		MERGE_LEASE_SKIPS="$(_merge_lease_skips_normalize "${MERGE_LEASE_SKIPS:-}" "${rhh_pr}")"
		rhh_rows="$(_merge_lease_rows_without "${rhh_pr}" "${rhh_rows}")"
		if [ -z "${rhh_rows}" ]; then
			_merge_lease_write "${rhh_base}" released "${rhh_pr}" "${MERGE_LEASE_HEAD:-}" "" || rhh_rc=$?
		else
			_merge_lease_write_holders "${rhh_base}" "${rhh_rows}" || rhh_rc=$?
		fi
		if [ "${rhh_rc}" -eq 0 ]; then
			_merge_lease_log "${rhh_pr}" "${rhh_base}" "${rhh_mode}" released "${rhh_reason}"
			_merge_lease_metric released "${rhh_base}" "${rhh_pr}" "${rhh_mode}" "${rhh_reason}" "$(_merge_lease_metric_hold_seconds "${rhh_acquired:-0}" 2>/dev/null)" "" "${rhh_pr}" || true
			return 0
		fi
		[ "${rhh_rc}" -eq 3 ] || break
	done
	echo "::warning::Could not release the merge lease on ${rhh_base} for PR #${rhh_pr} at ${rhh_head:-?} (${rhh_reason}); the merge-train tick or the TTL frees it."
	return 0
}

# ---------------------------------------------------------------------------
# Required-checks wait before enabling auto-merge (2026-10-09).
#
# `gh pr merge --auto` merges as soon as the base branch's required status
# checks pass. A base branch with no branch protection has none, so the
# merge happens the moment auto-merge is enabled, whatever CI says: #6906
# landed on `main` while its own pull-request CI run (37924079118) already
# showed `orchestrate-poll (3)` failing on the merge ref, and `main` went
# red. The orchestrator's direct merges already gate on
# `_pr_checks_completed`; the review workflow's auto-merge paths did not.
#
#   _pr_wait_for_required_checks <pr> <head_sha> <base_ref> [<max_minutes>]
#       Polls `_pr_checks_completed` (with PR_CHECKS_SELF_RUN_ID so the
#       calling run's own check-runs never count) until the required set is
#       green, a required check has failed with nothing left running, the
#       budget is spent, or the head cannot be resolved. A failed
#       check-runs query is retried until the budget is spent (a transient
#       API error must not refuse a green PR). Returns 0 only when the gate
#       reports ok (or allow-all). Sets PR_CHECKS_WAIT_WAITED_S to the
#       seconds slept and PR_CHECKS_WAIT_OUTCOME to
#       ok|allow_all|failed|timeout|query_failed|unresolved_head_sha and
#       logs `AUTOFIX_AUTO_MERGE_CHECKS pr=<n> head_sha=<sha> outcome=<...>
#       waited_s=<n> pending=<n> ci_check=<name> ci_state=<state>`.
#       Opt-in outcome `blocked` (issue #11281, TFMS PR #6627): when the
#       caller sets PR_CHECKS_OPTIONAL_FAILURE_GATE_CALLER=true on the call
#       (scripts/review_enable_auto_merge.sh and, for merge-on-grant,
#       scripts/review_merge_train.sh do) and the required set
#       came from the built-in default (no protection contexts,
#       ORCH_FINAL_MERGE_REQUIRED_CHECKS unset), a wait that would return
#       ok instead returns 1 with outcome=blocked when another check name on
#       the head has a run that completed with failure, timed_out or
#       action_required (not superseded by a newer completed re-run in the
#       same Actions run, or a newer bound CI run's success) or a newest run
#       that completed cancelled, logging
#       `... outcome=blocked
#       waited_s=<n> pending=0 reason=failing_check check=<name>
#       ci_check=<name> ci_state=<state>`. Every other caller is unchanged.
#
# Env: AUTO_MERGE_CHECKS_WAIT_MINUTES (default 45; 0 = one check, no wait),
# AUTO_MERGE_CHECKS_POLL_SECONDS (default 60, the base poll interval),
# AUTO_MERGE_CHECKS_POLL_MAX_SECONDS (default 180, the back-off cap; issue
# #9926). One check-runs listing per poll (the branch-protection read once
# per wait), and, while a named CI check is required, one
# `actions/runs?head_sha=` read per poll to bind it to a CI run.
# With REVIEW_FINAL_CI_WORKFLOW set (cut-ci-runner-time Phase 4) and the
# named CI check absent on the head, or every CI run on it cancelled, the
# first poll calls `_pr_ensure_final_ci` once with that poll's runs listing
# (no extra read; one `GET pulls/<pr>` when PR_CHECKS_HEAD_REF is unset, and
# at most one dispatch), then keeps waiting for the dispatched run.
# AUTO_MERGE_CHECKS_ABSENT_HANDOFF_MINUTES (default 15; 0 = off; only for
# waits with a budget, max_minutes > 0): once the named CI check has stayed
# absent with nothing pending for that long, and at least that much budget is
# left, the wait stops with outcome=timeout reason=ci_absent_handoff and marks
# the head final-CI-merge-pending; the other timeout lines carry
# reason=budget_exhausted_state (named-CI arm) or reason=budget_exhausted.
#
# Named CI check (issue #6963, AUTO_MERGE_REQUIRED_CI_CHECK). An empty
# check-run list used to count as green after two grace intervals, and a
# non-CI check (for example an earlier run's `review / gate` success on the
# same head) could satisfy the required set although CI never ran. When a
# CI check name is configured, the wait returns ok only once a check-run of
# exactly that name exists on the reviewed head and every such run
# succeeded: absent/pending/unknown keep polling until the budget is spent
# (outcome timeout), and a failed, skipped, neutral or cancelled run ends
# the wait with outcome failed. With bound runs (PR_CHECKS_CI_RUN_IDS) a
# cancelled run superseded by a newer run, or a completed non-success run
# older than a newer successful run of that name (PR #9839), does not count;
# a newer failure or a still-running run still does. The zero-check-runs
# grace applies only when the requirement is off. Every
# AUTOFIX_AUTO_MERGE_CHECKS line ends with
# `ci_check=<name> ci_state=<state>`. Actions pull_request CI records its
# check-runs on the PR head SHA (the job checks out the test-merge ref), so
# the reviewed-head binding and the callers' --match-head-commit stay as
# they are.

# Resolve AUTO_MERGE_REQUIRED_CI_CHECK. Prints the check-run name to require,
# or `none` when the requirement is off. Unset or empty means the repository
# default: `lint` (the aggregate job of ci.yml) in shubhodeep1/coding-workflows,
# `none` elsewhere, because consumer CI check names are unknown. Only an
# explicit `none` (any case) disables the requirement, since a repository
# variable cannot hold an empty string and the workflow passes `|| ''`. A
# value with a comma or control character, or longer than 100 characters,
# warns and falls back to the repository default.
# Optional $1: the PR's base ref, kept for the callers' signature. Every PR,
# for every base since issue #7283, gets one full ci.yml run when review
# finishes with its head (cut-ci-runner-time Phase 4), so the `lint`
# default applies to every base: a PR stacked on another branch (a fix PR
# routed to a failing PR's ai/issue-* head, a heal PR) waits for its own CI
# `lint` before it merges. An explicitly configured name also applies to
# every base.
_pr_auto_merge_required_ci_check_name()
{
	local raw="${AUTO_MERGE_REQUIRED_CI_CHECK-}"
	local repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	# shellcheck disable=SC2034  # base ref accepted for the callers' signature (#7283)
	local ci_check_base_ref="${1:-}"
	local default_name="none"
	case "$(printf '%s' "${repo}" | tr '[:upper:]' '[:lower:]')" in
		shubhodeep1/coding-workflows) default_name="lint" ;;
	esac
	raw="${raw#"${raw%%[![:space:]]*}"}"
	raw="${raw%"${raw##*[![:space:]]}"}"
	if [ -z "${raw}" ]; then
		echo "${default_name}"
		return 0
	fi
	if [ "$(printf '%s' "${raw}" | tr '[:upper:]' '[:lower:]')" = "none" ]; then
		echo "none"
		return 0
	fi
	if [ "${#raw}" -gt 100 ] || [[ "${raw}" == *,* ]] || [[ "${raw}" =~ [[:cntrl:]] ]]; then
		# Fail closed: an operator who set a value meant to require a check, so
		# an invalid value never turns the requirement off. With no repository
		# default, the sentinel `__invalid__` keeps it on and unsatisfiable.
		[ "${default_name}" = "none" ] && default_name="__invalid__"
		echo "::warning::AUTO_MERGE_REQUIRED_CI_CHECK is not a valid check-run name (comma, control character or over 100 characters); using '${default_name}'." >&2
		echo "${default_name}"
		return 0
	fi
	echo "${raw}"
}

# `_pr_head_ci_runs_pending <head_sha>` sets PR_CHECKS_RUNS_PENDING to the
# number of workflow runs on <head_sha> whose workflow name is listed in
# AUTO_MERGE_WAIT_WORKFLOWS (comma-separated, default "CI"; "none" disables)
# (matched case-insensitively, as the "none"/"off" check is) and whose
# status is not completed, the caller's own run excluded.
# Why: a workflow run exists (queued) as soon as the push event fires, but
# its jobs' check-runs appear only when they start. A fast check that
# already passed (the PR-body lint) made the head look green while CI was
# still queued, so the required-checks wait could return before CI ran.
# It also sets PR_CHECKS_RUNS_UNRUN to the number of listed workflows whose
# every run on <head_sha> completed as cancelled or startup_failure: such a
# run (for example cancelled while still queued) leaves no check-runs, so
# the check-run gate alone would read the head as green although CI never
# produced a result. The wait refuses with reason=ci_run_cancelled; a
# later re-run returns the workflow to pending.
# A run's `name` is its run name, so a `workflow_dispatch` final CI run of
# ci.yml is named `CI [pr:<n>]` (or `CI [pr:<n>] [<mode>]`), not `CI`
# (cut-ci-runner-time Phase 4). A `workflow_dispatch` run whose name is a
# listed workflow name followed by `[pr:<n>]` and an optional `[<mode>]`
# counts as a run of that workflow (PR_CHECKS_JQ_WAIT_WORKFLOW_KEY_DEF), so
# the final run's `lint` binds and a queued final run counts as pending.
# Without this, a head whose only CI run is its final run never binds
# `lint` and the wait always timed out (`ci_state=absent`).
# Issue #9983: PR_CHECKS_RUNS_PENDING_LIVE is PR_CHECKS_RUNS_PENDING minus
# the wedged runs: a run whose status is queued, requested, pending or
# waiting and whose created_at is at least ZOMBIE_RUN_MAX_QUEUED_HOURS old
# (_merge_lease_wedged_queued_seconds, the #9473 rule; default 24). A run
# with a missing or malformed created_at, or an unreadable clock, stays live
# (fail-open). Only the merge-lease activity decisions read it; every other
# caller keeps PR_CHECKS_RUNS_PENDING. Same jq pass, no extra call.
# Issue #11263: PR_CHECKS_RUNS_LAST_COMPLETED_EPOCH is the newest updated_at
# (epoch seconds; a completed run's updated_at is its completion time) of a
# completed run of the listed workflows on the head, self excluded. Runs that
# concluded cancelled, skipped or startup_failure produced no CI result and
# do not count. 0 when there is none, the read failed or updated_at is
# malformed. Only the merge-lease idle test reads it. Same jq pass.
# Input: head SHA. Output: PR_CHECKS_RUNS_PENDING, PR_CHECKS_RUNS_UNRUN,
# PR_CHECKS_RUNS_PENDING_LIVE, PR_CHECKS_RUNS_LAST_COMPLETED_EPOCH (integers), PR_CHECKS_RUNS_IDS (comma-separated run ids of the listed
# workflows on the head, self excluded) and PR_CHECKS_RUNS_READ
# (true | false when the read failed or was skipped | disabled), return 0.
# API calls: one REST `actions/runs?head_sha=` read (per_page=100); none
# when disabled or the SHA/repository is unusable. Fail-open: a failed or
# malformed read counts as 0 pending (the check-run gate still applies).
# jq def shared by both _pr_head_ci_runs_pending filters: `_wait_wf_key`
# maps a workflow run to the listed workflow name it belongs to (lowercase),
# or "" when it belongs to none. `$wanted` is the lowercased name list.
PR_CHECKS_JQ_WAIT_WORKFLOW_KEY_DEF='
	def _wait_wf_key($wanted):
		(.name // "" | ascii_downcase) as $n
		| if ($wanted | index($n)) != null then $n
		elif (.event // "") == "workflow_dispatch" then
			([$n | capture("^(?<base>.+) \\[pr:[1-9][0-9]*\\]( \\[[a-z0-9-]+\\])?$")? | .base] | first) as $base
			| if ($base != null) and (($wanted | index($base)) != null) then $base else "" end
		else "" end;
'

_pr_head_ci_runs_pending()
{
	local head_sha="$1" repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" names_csv runs_json self_run
	PR_CHECKS_RUNS_PENDING=0
	PR_CHECKS_RUNS_UNRUN=0
	PR_CHECKS_RUNS_PENDING_LIVE=0
	PR_CHECKS_RUNS_LAST_COMPLETED_EPOCH=0
	PR_CHECKS_RUNS_READ="false"
	PR_CHECKS_RUNS_IDS=""
	PR_CHECKS_RUNS_RAW_JSON=""
	names_csv="${AUTO_MERGE_WAIT_WORKFLOWS-CI}"
	case "$(printf '%s' "${names_csv}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" in
		""|none|off) PR_CHECKS_RUNS_READ="disabled"; return 0 ;;
	esac
	[[ "${head_sha}" =~ ^[0-9a-f]{40}$ ]] && [[ "${repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || return 0
	self_run="${PR_CHECKS_SELF_RUN_ID:-${GITHUB_RUN_ID:-}}"
	runs_json="$(_pr_checks_wait_read "repos/${repo}/actions/runs?head_sha=${head_sha}&per_page=100" 2>/dev/null || echo "")"
	# Kept for _pr_ensure_final_ci (cut-ci-runner-time Phase 4), so the
	# final-CI check in _pr_wait_for_required_checks reuses this listing
	# instead of reading the runs again (§15).
	PR_CHECKS_RUNS_RAW_JSON="${runs_json}"
	local counts runs_now runs_wedged_s
	runs_now="$(date -u +%s 2>/dev/null)" || runs_now=0
	[[ "${runs_now}" =~ ^[0-9]+$ ]] || runs_now=0
	runs_wedged_s="$(_merge_lease_wedged_queued_seconds 2>/dev/null)" || runs_wedged_s=0
	[[ "${runs_wedged_s}" =~ ^[0-9]+$ ]] || runs_wedged_s=0
	counts="$(printf '%s' "${runs_json}" | jq -r --arg names "${names_csv}" --arg self_run "${self_run}" \
		--argjson now "${runs_now}" --argjson wedged_s "${runs_wedged_s}" "${PR_CHECKS_JQ_WAIT_WORKFLOW_KEY_DEF}"'
		def _runs_wedged:
			$wedged_s > 0 and $now > 0
			and ((.status // "") as $s | $s == "queued" or $s == "requested" or $s == "pending" or $s == "waiting")
			and (.created_at
				| if type == "string" and test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\\.[0-9]+)?Z$")
					then ((sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601) <= ($now - $wedged_s))
					else false
					end);
		def _runs_done_epoch:
			(.updated_at
				| if type == "string" and test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\\.[0-9]+)?Z$")
					then (try (sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601) catch 0)
					else 0
					end);
		($names | split(",") | map(gsub("^\\s+|\\s+$"; "") | ascii_downcase) | map(select(length > 0))) as $wanted
		| [(.workflow_runs // [])[]
			| select((.id | tostring) != $self_run)
			| select(_wait_wf_key($wanted) != "")] as $runs
		| ($runs | map(select(.status != "completed")) | length) as $pending
		| ($runs | map(select(.status != "completed" and (_runs_wedged | not))) | length) as $live
		| ($runs | group_by(_wait_wf_key($wanted))
			| map(select(all(.[]; .status == "completed" and (.conclusion == "cancelled" or .conclusion == "startup_failure"))))
			| length) as $unrun
		| ([$runs[] | select(.status == "completed"
				and ((.conclusion // "") as $c | ($c == "cancelled" or $c == "skipped" or $c == "startup_failure") | not))
			| _runs_done_epoch] | max // 0 | floor) as $last_completed
		| "\($pending) \($unrun) \($live) \($last_completed)"' 2>/dev/null | tail -n1)"
	# Three fields since #9983 (four since #11263): read them by position, so
	# the live count never lands in PR_CHECKS_RUNS_UNRUN.
	read -r PR_CHECKS_RUNS_PENDING PR_CHECKS_RUNS_UNRUN PR_CHECKS_RUNS_PENDING_LIVE PR_CHECKS_RUNS_LAST_COMPLETED_EPOCH _ <<< "${counts}" || true
	[[ "${PR_CHECKS_RUNS_PENDING}" =~ ^[0-9]+$ ]] || PR_CHECKS_RUNS_PENDING=0
	[[ "${PR_CHECKS_RUNS_UNRUN}" =~ ^[0-9]+$ ]] || PR_CHECKS_RUNS_UNRUN=0
	[[ "${PR_CHECKS_RUNS_PENDING_LIVE}" =~ ^[0-9]+$ ]] || PR_CHECKS_RUNS_PENDING_LIVE="${PR_CHECKS_RUNS_PENDING}"
	[[ "${PR_CHECKS_RUNS_LAST_COMPLETED_EPOCH}" =~ ^[0-9]+$ ]] || PR_CHECKS_RUNS_LAST_COMPLETED_EPOCH=0
	# Run ids of the listed workflows on this head (self excluded), for the
	# named CI check binding (issue #6963). Same listing, no extra call.
	local run_ids
	run_ids="$(printf '%s' "${runs_json}" | jq -r --arg names "${names_csv}" --arg self_run "${self_run}" "${PR_CHECKS_JQ_WAIT_WORKFLOW_KEY_DEF}"'
		($names | split(",") | map(gsub("^\\s+|\\s+$"; "") | ascii_downcase) | map(select(length > 0))) as $wanted
		| if (type == "object" and (.workflow_runs | type) == "array") then
			[.workflow_runs[] | select((.id | tostring) != $self_run)
				| select(_wait_wf_key($wanted) != "") | (.id | tostring)] | "ids:" + join(",")
		else "invalid" end' 2>/dev/null | tail -n1)"
	if [[ "${run_ids}" =~ ^ids:[0-9,]*$ ]]; then
		PR_CHECKS_RUNS_READ="true"
		PR_CHECKS_RUNS_IDS="${run_ids#ids:}"
	fi
	return 0
}

# ---------------------------------------------------------------------------
# Final CI run at the end of review (cut-ci-runner-time Phase 4,
# docs/plans/cut-ci-runner-time-plan.md, Refs #9528).
#
#   _pr_ensure_final_ci <repo> <pr> <head sha> [<head ref>]
#
# Makes sure the head that review finished with has (or gets) one run of the
# workflow file named by REVIEW_FINAL_CI_WORKFLOW (default empty: the helper
# is a no-op, so consumers and callers that never set it are unaffected).
# Decision, from the runs of that workflow file on <head sha>:
#   - a run that is queued / in progress / waiting, or one that completed
#     `success` or `failure`, already covers the head (a `push` run on an
#     orchestrator/project-* head counts too): nothing is dispatched. A head
#     whose run failed is never re-dispatched, so a head review cannot fix
#     stays red instead of looping;
#   - otherwise (no run, or only cancelled / timed_out / startup_failure
#     runs) it dispatches <workflow> on <head ref> with -f pr_number=<pr>
#     -f head_sha=<head sha>.
# Inputs: the arguments above; REVIEW_FINAL_CI_WORKFLOW (a bare
# `<name>.yml` file under .github/workflows); optional PR_FINAL_CI_RUNS_JSON,
# an `actions/runs?head_sha=<sha>` listing the caller already read (the
# helper then reads nothing; runs are matched by `.path`); optional
# PR_FINAL_CI_SYNC_QUICK=true (set only by _pr_base_sync_dispatch_final_ci for
# a verified freshness-update head): a dispatch that is not docs-only passes
# -f sync_quick=true, and when the workflow refuses that input the full suite
# is dispatched once more (one `REVIEW_FINAL_CI_SYNC_QUICK pr= head=
# outcome=dispatched|dispatch_refused` line).
# CI wiring behind the base (issue #9993): before it dispatches, the helper
# calls _pr_final_ci_wiring_behind_update <pr> <sha> <base ref> <workflow>
# dispatch, unless PR_FINAL_CI_WIRING_SKIP=true (set only by
# _pr_base_sync_dispatch_final_ci for a verified update head).
# scripts/review_enable_auto_merge.sh sets PR_FINAL_CI_WIRING_NO_UPDATE=true
# on its two exits that never merge (auto-merge off, e2e-smoke-test): the
# check still runs and a behind head is held (no dispatch on the stale
# workflow), but it takes no merge lease and gets no new head mid-gate. The
# helper sets the same mode itself when its PR read carries the
# `e2e-smoke-test` label, but that read is made only when no head ref or no
# base ref (below) was known (the sweep); a caller that passes both, such as
# _pr_wait_for_required_checks, must set PR_FINAL_CI_WIRING_NO_UPDATE itself
# for such a PR. The base ref is
# the optional PR_FINAL_CI_BASE_REF, else PR_BASE_FRESHNESS_BASE_REF when the
# freshness side channel is for <sha>, else `.base.ref` of the PR read (made
# only on this dispatch path, and shared with the head-ref read). When that
# helper updated the branch, asked for an update, or holds it (lease, refused
# update, recorded refusal), nothing is dispatched on this head:
# PR_FINAL_CI_OUTCOME=deferred, PR_FINAL_CI_REASON=ci_wiring_behind and one
# `REVIEW_FINAL_CI pr= head= outcome=deferred reason=ci_wiring_behind` line.
# Any other result (not behind, switch off, comparison failed) dispatches as
# before (fail-open).
# Release-gate hold (issue #10266): optional PR_FINAL_CI_RELEASE_GATE_RUNS_JSON,
# a JSON array of the repository's active runs the caller already read (set
# only by the merge-lease tick from its run cache; empty for every other
# caller, which then behaves as before). Right before the full-suite dispatch
# (never the docs-only or sync-quick forms; a refused one that falls through to
# the full suite is held), a queued or running test-and-mark-stable.yml run
# younger than RELEASE_GATE_FINAL_CI_HOLD_MAX_MINUTES (default 300; 0 turns
# the hold off) defers it: PR_FINAL_CI_OUTCOME=deferred,
# PR_FINAL_CI_REASON=release_gate_active, one `RELEASE_GATE_FINAL_CI_HOLD
# outcome=deferred pr= head= gate_run= gate_age_min= max=` line and one
# `REVIEW_FINAL_CI pr= head= outcome=deferred reason=release_gate_active` line.
# A gate at or past the bound logs outcome=bound_reached and an unreadable
# input logs outcome=runs_unreadable; both dispatch (fail-open). A caller that
# has no listing sets PR_FINAL_CI_RELEASE_GATE_RUNS_UNREAD=1 instead: a
# full-suite dispatch then logs outcome=runs_unread pr= head= (bound > 0
# only) and dispatches. No API call.
# Outputs: PR_FINAL_CI_OUTCOME = dispatched | exists | disabled | deferred |
# dispatch_failed | invalid_input; PR_FINAL_CI_REASON = the decision's reason
# token (in_flight, success, failure, no_run, ci_wiring_behind,
# release_gate_active, ...; empty
# when there was none);
# PR_FINAL_CI_FAILED_AT = the newest failed full run's `updated_at` when the
# reason is `failure` (empty otherwise); one `REVIEW_FINAL_CI pr= head= outcome=
# reason=` line per decision (plus `outcome=read_failed action=dispatch` when
# the listing could not be read). Always returns 0 except for invalid input
# (1); it never fails its caller's step.
# Diagnostics and head-ref fallback (issue #11092): the read_failed line ends
# `detail=runs_json_empty|runs_json_unparseable source=caller_listing|own_read
# bytes=<n>`, and the head_ref_unavailable line ends `detail=pr_read_empty|
# pr_read_unparseable|head_ref_missing|head_ref_invalid|caller_ref_invalid`.
# When the PR read gives no object, or one with no head ref, it is retried
# once (one extra call, only then); when it still names no head ref and no
# head repository other than this one, the optional
# PR_FINAL_CI_HEAD_REF_FALLBACK (default empty; the review-blocked judge sets
# it from its own same-repository PR read) is used after the same ref
# validation, with one `REVIEW_FINAL_CI pr= head= outcome=ref_fallback
# source=caller detail=<token>` line. PR_FINAL_CI_RUNS_JSON and
# PR_FINAL_CI_RELEASE_GATE_RUNS_JSON are copied to locals and un-exported on
# entry, so a large listing no longer breaks the programs the helper starts
# (E2BIG past the 128 KiB per-string environment limit).
# API calls (§15): one `GET actions/workflows/<file>/runs?head_sha=<sha>&per_page=20`
# unless PR_FINAL_CI_RUNS_JSON is given; one `GET pulls/<pr>` only when
# <head ref> is empty; one `GET pulls/<pr>/files?per_page=100` only when it
# dispatches (docs-only final CI, run-volume plan item 4; one
# `REVIEW_FINAL_CI_DOCS_ONLY pr= head= docs_only= reason=` line); at most one
# `workflow_dispatch`, or two when a docs_only=true dispatch is refused and
# the full-suite dispatch is tried once more. On the dispatch path only, the
# wiring check above (§14/§15 API hygiene): 0 calls when the freshness side
# channel covers <sha>, else one `GET pulls/<pr>` when no base ref is known
# plus the helper's own budget (see _pr_final_ci_wiring_behind_update).
# Delta-foreign re-run (issue #10925): on `dispatch delta_failed`, when
# FINAL_CI_DELTA_FOREIGN_RERUN_ENABLED (default true; `false` = off, anything
# else = off with a warning) is on and the newest failed `[delta]` run of the
# head is at run_attempt 1, `ci_cancelled_rerun.py delta-foreign-rerun` (90 s
# timeout) re-runs that run's failed jobs when its `final-ci-failed` job wrote
# the deferral notice: one attempt-1 jobs GET, one annotations GET, one
# `rerun-failed-jobs` POST and, when refused, one run GET. `posted` or
# `in_flight` answer PR_FINAL_CI_OUTCOME=exists, PR_FINAL_CI_REASON=in_flight
# with no dispatch; anything else dispatches as below. One
# `REVIEW_FINAL_CI_DELTA_FOREIGN_RERUN pr= head= run= outcome=posted|in_flight|skip
# [reason=]` line per delta_failed decision.
# Fail-open: a failed
# read dispatches anyway, because a duplicate run is harmless and a missing
# run blocks the merge (the required `lint` check never appears).
# The final-CI decision over an `actions/.../runs` listing ($path, $sha):
# "exists in_flight|success|failure", "dispatch delta_failed|sync_quick_failed|
# only_unfinished|no_run" or "read_failed". Shared with the review sweep's
# review_sweep_final_ci_state (scripts/review_sweep_head_gate.sh), so the two
# cannot drift apart.
PR_FINAL_CI_JQ_DECISION_DEF='def _pr_final_ci_decision:
		if (type == "object" and (.workflow_runs | type) == "array") then
			[.workflow_runs[]
				| select(type == "object")
				| select(((.path // "") | split("@") | .[0]) == $path)
				| select((.head_sha // "") == $sha)] as $runs
			| ($runs | map(select(((.display_title // "") | (endswith(" [sync-quick]") or endswith(" [delta]"))) | not))) as $full_runs
			| if any($runs[]; (.status // "") != "completed") then "exists in_flight"
			elif any($runs[]; (.conclusion // "") == "success") then "exists success"
			elif any($full_runs[]; (.conclusion // "") == "failure") then "exists failure"
			elif any($runs[]; (.conclusion // "") == "failure" and ((.display_title // "") | endswith(" [delta]"))) then "dispatch delta_failed"
			elif any($runs[]; (.conclusion // "") == "failure") then "dispatch sync_quick_failed"
			elif ($runs | length) > 0 then "dispatch only_unfinished"
			else "dispatch no_run" end
		else "read_failed" end;'

# `_pr_final_ci_delta_enabled <repo>`: returns 0 when a head's first final
# run should be the delta suite (owner decision Q12 A). FINAL_CI_DELTA_ENABLED:
# true/1/yes/on = on; false/0/no/off = off; unset or empty = on in
# shubhodeep1/coding-workflows and off elsewhere (a consumer's ci.yml may not
# have the pr_delta input yet); any other value = off with a warning. No API call.
_pr_final_ci_delta_enabled()
{
	local final_ci_delta_switch
	final_ci_delta_switch="$(printf '%s' "${FINAL_CI_DELTA_ENABLED:-}" | tr '[:upper:]' '[:lower:]')"
	case "${final_ci_delta_switch}" in
		true|1|yes|on) return 0 ;;
		false|0|no|off) return 1 ;;
		'') [ "${1:-}" = "shubhodeep1/coding-workflows" ] ;;
		*)
			echo "::warning::FINAL_CI_DELTA_ENABLED has an unrecognised value; the full suite runs. Use true or false."
			return 1
			;;
	esac
}

# `_merge_lease_final_ci_cancelled_retry_ok <runs_json> <head_sha> <workflow_file> [<blocking_run_ids_nl>]`
# (issue #12119): 0 when the head's final CI never produced a result because
# every run of <workflow_file> on <head_sha> was cancelled or hit
# startup_failure, so one more final-CI run is due instead of a hand-back as
# final_ci_failed. Shared by _merge_lease_pr_eligible (a waiter keeps its queue
# place, `outcome=held reason=final_ci_cancelled`) and the merge tick's
# _mt_merge_lease_ready_final_ci (it starts the run), so both use one limit.
# Returns 0 only when all of these hold:
#   - <workflow_file> is a plain `*.yml`/`*.yaml` name and <head_sha> 40 hex;
#   - PR_FINAL_CI_JQ_DECISION_DEF over <runs_json> answers exactly
#     `dispatch only_unfinished` (the shared decision; its words do not change);
#   - the runs that decision selects (path before `@` equals
#     .github/workflows/<workflow_file>, head_sha equals <head_sha>) all
#     completed with conclusion cancelled or startup_failure (timed_out,
#     skipped or neutral keep today's answer);
#   - their count is 1.._MERGE_LEASE_FINAL_CI_CANCELLED_MAX (2): from the third
#     cancelled run on, today's answer applies, so a run that is always
#     cancelled still reaches a person;
#   - when <blocking_run_ids_nl> is given and not empty (the `run_id:conclusion`
#     lines of PR_CHECKS_LAST_BLOCKING_RUN_IDS), every line's run id is one of
#     those cancelled final-CI runs (a `none` id or another run's id returns 1,
#     so a failed check from another workflow is never hidden).
# Returns 1 otherwise, including a jq failure (fail closed to today's answer).
# Sets MERGE_LEASE_FINAL_CI_CANCELLED_RUNS to the cancelled-run count (0 when
# the listing was not usable). API calls: none (reads only <runs_json>).
# Never makes a head ready: _merge_lease_pr_ready still needs `ci/final`
# success, which a cancelled run never posts.
_MERGE_LEASE_FINAL_CI_CANCELLED_MAX=2
# Issue #12227: `<pr>:<head>` keys whose `outcome=held reason=final_ci_cancelled`
# line was already printed by this process, so the rotation probe and the
# ready-waiter check do not repeat the tick's line.
declare -gA _MERGE_LEASE_FINAL_CI_CANCELLED_LOGGED=()
_merge_lease_final_ci_cancelled_retry_ok()
{
	local mlfc_runs="${1:-}" mlfc_sha="${2:-}" mlfc_wf="${3:-}" mlfc_blocking="${4:-}"
	local mlfc_out="" mlfc_decision="" mlfc_all="" mlfc_count="" mlfc_ids="" mlfc_line="" mlfc_rid=""
	# shellcheck disable=SC2034  # output for callers (documented above)
	MERGE_LEASE_FINAL_CI_CANCELLED_RUNS=0
	[[ "${mlfc_wf}" =~ ^[A-Za-z0-9._-]+\.ya?ml$ ]] || return 1
	[[ "${mlfc_sha}" =~ ^[0-9a-f]{40}$ ]] || return 1
	[ -n "${mlfc_runs}" ] && [ -n "${PR_FINAL_CI_JQ_DECISION_DEF:-}" ] || return 1
	mlfc_out="$(printf '%s' "${mlfc_runs}" | jq -r --arg path ".github/workflows/${mlfc_wf}" --arg sha "${mlfc_sha}" "${PR_FINAL_CI_JQ_DECISION_DEF}"'
		_pr_final_ci_decision as $d
		| if $d == "read_failed" then "read_failed|false|0|"
		else
			[.workflow_runs[]
				| select(type == "object")
				| select(((.path // "") | split("@") | .[0]) == $path)
				| select((.head_sha // "") == $sha)] as $runs
			| ($runs | all(.[]; (.status // "") == "completed"
				and ((.conclusion // "") as $c | $c == "cancelled" or $c == "startup_failure"))) as $all
			| [$d, ($all | tostring), ($runs | length | tostring), ([$runs[] | ((.id // "") | tostring)] | join(","))] | join("|")
		end' 2>/dev/null | tail -n1)" || return 1
	IFS='|' read -r mlfc_decision mlfc_all mlfc_count mlfc_ids <<< "${mlfc_out}" || true
	[[ "${mlfc_count}" =~ ^[0-9]+$ ]] || return 1
	[ "${mlfc_decision}" = "dispatch only_unfinished" ] || return 1
	[ "${mlfc_all}" = "true" ] || return 1
	# shellcheck disable=SC2034  # output for callers (documented above)
	MERGE_LEASE_FINAL_CI_CANCELLED_RUNS="${mlfc_count}"
	[ "${mlfc_count}" -ge 1 ] && [ "${mlfc_count}" -le "${_MERGE_LEASE_FINAL_CI_CANCELLED_MAX}" ] || return 1
	[[ "${mlfc_ids}" =~ ^[0-9]+(,[0-9]+)*$ ]] || return 1
	if [ -n "${mlfc_blocking}" ]; then
		while IFS= read -r mlfc_line; do
			[ -n "${mlfc_line}" ] || continue
			mlfc_rid="${mlfc_line%%:*}"
			[[ "${mlfc_rid}" =~ ^[0-9]+$ ]] || return 1
			[[ ",${mlfc_ids}," == *",${mlfc_rid},"* ]] || return 1
		done <<< "${mlfc_blocking}"
	fi
	return 0
}

# `_pr_final_ci_delta_foreign_rerun <repo> <pr> <head sha> <runs listing json> <workflow file>`
# (issue #10925): sends the one `rerun-failed-jobs` POST a failed delta
# final-CI run was deferred to. Acts only when PR_FINAL_CI_JQ_DECISION_DEF over
# <runs listing json> answers `dispatch delta_failed` (else returns 2 with no
# log and no call), FINAL_CI_DELTA_FOREIGN_RERUN_ENABLED is on (default true;
# `false` = off; anything else = off with a warning) and the newest failed
# `[delta]` run of the head is at run_attempt 1. Then
# `ci_cancelled_rerun.py delta-foreign-rerun` (90 s timeout) checks the
# deferral notice and posts the re-run. Returns 0 on `posted` / `in_flight`,
# 1 otherwise; both log one
# `REVIEW_FINAL_CI_DELTA_FOREIGN_RERUN pr= head= run= outcome=posted|in_flight|skip [reason=]`
# line, and a skip after the helper ran (refused, read_failed, helper_failed)
# also writes a ::warning::. Callers: _pr_ensure_final_ci (decision
# `dispatch delta_failed`) and _merge_lease_pr_eligible (before it revokes a
# head with `final_ci_failed`, so a lease holder keeps its slot while the
# deferred re-run runs). API calls: none for the decision; when the helper
# runs, one attempt-1 jobs GET, one annotations GET, one POST and, when the
# POST is refused, one run GET.
_pr_final_ci_delta_foreign_rerun()
{
	local foreign_repo="$1" foreign_pr="$2" foreign_sha="$3" foreign_runs_json="$4" foreign_wf="$5"
	local final_ci_foreign_switch final_ci_foreign_run="" final_ci_foreign_id="" final_ci_foreign_attempt=""
	local final_ci_foreign_helper final_ci_foreign_answer="" final_ci_foreign_skip="" final_ci_foreign_decision=""
	[[ "${foreign_wf}" =~ ^[A-Za-z0-9._-]+\.ya?ml$ ]] || return 2
	final_ci_foreign_decision="$(printf '%s' "${foreign_runs_json}" | jq -r --arg path ".github/workflows/${foreign_wf}" --arg sha "${foreign_sha}" "${PR_FINAL_CI_JQ_DECISION_DEF}"' _pr_final_ci_decision' 2>/dev/null | tail -n1)"
	[ "${final_ci_foreign_decision}" = "dispatch delta_failed" ] || return 2
	# dirname also covers a library sourced by a bare file name.
	final_ci_foreign_helper="$(dirname -- "${BASH_SOURCE[0]}")/ci_cancelled_rerun.py"
	final_ci_foreign_switch="$(printf '%s' "${FINAL_CI_DELTA_FOREIGN_RERUN_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	case "${final_ci_foreign_switch}" in
		''|true) ;;
		false) final_ci_foreign_skip="disabled" ;;
		*)
			echo "::warning::FINAL_CI_DELTA_FOREIGN_RERUN_ENABLED has an unrecognised value; a failed delta final CI run gets the full run. Use true or false."
			final_ci_foreign_skip="disabled"
			;;
	esac
	if [ -z "${final_ci_foreign_skip}" ]; then
		# The newest failed delta run of this head, from the listing (no API call).
		final_ci_foreign_run="$(printf '%s' "${foreign_runs_json}" | jq -r --arg path ".github/workflows/${foreign_wf}" --arg sha "${foreign_sha}" '
			[.workflow_runs[]? | select(type == "object")
				| select(((.path // "") | split("@") | .[0]) == $path and (.head_sha // "") == $sha)
				| select((.conclusion // "") == "failure" and ((.display_title // "") | endswith(" [delta]")))]
			| sort_by((.created_at // "" | tostring), (.id // 0 | tostring)) | last
			| if type == "object" then "\(.id // "") \(.run_attempt // "")" else "" end' 2>/dev/null | tail -n1)"
		read -r final_ci_foreign_id final_ci_foreign_attempt <<<"${final_ci_foreign_run}"
		if ! [[ "${final_ci_foreign_id:-}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${final_ci_foreign_attempt:-}" =~ ^[1-9][0-9]*$ ]]; then
			final_ci_foreign_skip="attempt_unknown"
		elif [ "${final_ci_foreign_attempt}" != "1" ]; then
			final_ci_foreign_skip="not_attempt_one"
		elif [ ! -f "${final_ci_foreign_helper}" ]; then
			final_ci_foreign_skip="helper_missing"
		fi
	fi
	if [ -z "${final_ci_foreign_skip}" ]; then
		final_ci_foreign_answer="$(PYTHONDONTWRITEBYTECODE=1 timeout 90 python3 "${final_ci_foreign_helper}" delta-foreign-rerun \
			--repo "${foreign_repo}" --run-id "${final_ci_foreign_id}" --pr "${foreign_pr}" 2>/dev/null | tail -n1)"
		case "${final_ci_foreign_answer}" in
			posted|in_flight)
				echo "REVIEW_FINAL_CI_DELTA_FOREIGN_RERUN pr=${foreign_pr} head=${foreign_sha} run=${final_ci_foreign_id} outcome=${final_ci_foreign_answer}"
				return 0
				;;
		esac
		if [[ "${final_ci_foreign_answer}" =~ ^skip\ reason=([a-z_]+)$ ]]; then
			final_ci_foreign_skip="${BASH_REMATCH[1]}"
		else
			final_ci_foreign_skip="helper_failed"
		fi
	fi
	echo "REVIEW_FINAL_CI_DELTA_FOREIGN_RERUN pr=${foreign_pr} head=${foreign_sha} run=${final_ci_foreign_id:-none} outcome=skip reason=${final_ci_foreign_skip}"
	case "${final_ci_foreign_skip}" in
		refused|read_failed|helper_failed)
			echo "::warning::The deferred re-run of failed delta final CI run ${final_ci_foreign_id} for PR #${foreign_pr} was not sent (${final_ci_foreign_skip}); the head falls back to the full-run path (_pr_ensure_final_ci dispatches the full run; the merge-lease check revokes the head with final_ci_failed)."
			;;
	esac
	return 1
}

# Final-CI dispatch with the optional self_hosted input (issue #11421).
# Called only from _pr_ensure_final_ci, whose locals it reads (bash dynamic
# scope): final_ci_self_hosted ("true" adds `-f self_hosted=true`). A ref
# whose workflow predates the input refuses the dispatch with
# "Unexpected inputs provided"; that definite refusal (no run was created) is
# retried once without the input, so the run goes to GitHub-hosted runners.
# Any other failure is not retried (one attempt, as before). The refusal text
# is matched only, never logged.
_pr_final_ci_workflow_run()
{
	local pfwr_err="" pfwr_pr="" pfwr_sha="" pfwr_arg=""
	if [ "${final_ci_self_hosted:-false}" != "true" ]; then
		gh workflow run "$@" >/dev/null 2>&1
		return $?
	fi
	if pfwr_err="$(gh workflow run "$@" -f self_hosted=true 2>&1 >/dev/null)"; then
		return 0
	fi
	if grep -qF "Unexpected inputs provided" <<<"${pfwr_err}"; then
		for pfwr_arg in "$@"; do
			case "${pfwr_arg}" in
				pr_number=*) pfwr_pr="${pfwr_arg#pr_number=}" ;;
				head_sha=*) pfwr_sha="${pfwr_arg#head_sha=}" ;;
			esac
		done
		final_ci_self_hosted="dropped"
		echo "REVIEW_FINAL_CI pr=${pfwr_pr} head=${pfwr_sha} self_hosted=dropped reason=input_unknown"
		gh workflow run "$@" >/dev/null 2>&1
		return $?
	fi
	return 1
}

# Droplets first when the runner scaler gives a fresh reading, GitHub-hosted
# otherwise (scripts/final_ci_overflow.sh; CI_OVERFLOW_MINUTES=1-9999 restores
# GitHub-hosted first).
# Called only from _pr_ensure_final_ci once a same-repository head has been
# cleared for droplets; clears final_ci_self_hosted (bash dynamic scope) when
# the overflow check keeps the run on GitHub-hosted runners. A support bundle
# that did not stage the helper next to this file keeps the run hosted and
# says so (reason=helper_missing) instead of failing silently.
_pr_final_ci_overflow()
{
	local pfco_helper
	pfco_helper="$(dirname "${BASH_SOURCE[0]}")/final_ci_overflow.sh"
	if [ ! -f "${pfco_helper}" ]; then
		echo "REVIEW_FINAL_CI pr=$1 head=$2 overflow=hosted reason=helper_missing"
		final_ci_self_hosted="false"
		return 0
	fi
	bash "${pfco_helper}" "$1" "$2" || final_ci_self_hosted="false"
	return 0
}

_pr_ensure_final_ci()
{
	local repo="$1" pr="$2" sha="$3" ref="${4:-}"
	local wf="${REVIEW_FINAL_CI_WORKFLOW:-}" runs_json="" decision="" reason="" pr_json="" head_repo=""
	local final_ci_docs_only="false" final_ci_docs_only_classifier="" final_ci_docs_only_files="" final_ci_docs_only_verdict=""
	local final_ci_self_hosted="false" final_ci_self_hosted_head_repo=""
	# Issue #11092: callers pass the run listings as `VAR=... _pr_ensure_final_ci`,
	# and bash exports such a prefix to every program the function starts. A
	# head with many runs makes the listing larger than Linux's per-string
	# environment limit (MAX_ARG_STRLEN, 128 KiB), so every jq and gh below
	# failed with E2BIG (`read_failed` then `head_ref_unavailable`). Keep the
	# values in locals and drop the export attribute (`local` alone does not).
	local final_ci_runs_in="${PR_FINAL_CI_RUNS_JSON:-}" final_ci_gate_runs_in="${PR_FINAL_CI_RELEASE_GATE_RUNS_JSON:-}"
	local final_ci_runs_source="own_read" final_ci_read_detail="" final_ci_ref_detail="" final_ci_ref_fallback=""
	export -n PR_FINAL_CI_RUNS_JSON PR_FINAL_CI_RELEASE_GATE_RUNS_JSON 2>/dev/null || true
	# Issue #12275 (Refs #12239): optional PR_FINAL_CI_FORCE_REASON, default
	# empty (today's behaviour, unchanged). `unposted` or `infra` dispatch the
	# full suite although a finished run exists (`exists success|failure`);
	# never while a run on the head is in flight (`exists in_flight` still
	# answers exists). Any other value is ignored as empty. The caller owns the
	# per-head dedupe (_mt_merge_lease_ready_final_ci records one forced
	# dispatch per head in the merge-lease record).
	local final_ci_force_reason="${PR_FINAL_CI_FORCE_REASON:-}"
	export -n PR_FINAL_CI_FORCE_REASON 2>/dev/null || true
	case "${final_ci_force_reason}" in
		unposted|infra) ;;
		*) final_ci_force_reason="" ;;
	esac
	PR_FINAL_CI_OUTCOME=""
	PR_FINAL_CI_REASON=""
	PR_FINAL_CI_FAILED_AT=""
	if [ -z "${wf}" ]; then
		PR_FINAL_CI_OUTCOME="disabled"
		echo "REVIEW_FINAL_CI pr=${pr:-?} head=${sha:-?} outcome=disabled reason=workflow_unset"
		return 0
	fi
	if ! [[ "${wf}" =~ ^[A-Za-z0-9._-]+\.ya?ml$ ]] \
		|| ! [[ "${repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [[ "${repo}" == *..* ]] \
		|| ! [[ "${pr}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${sha}" =~ ^[0-9a-f]{40}$ ]]; then
		PR_FINAL_CI_OUTCOME="invalid_input"
		echo "::warning::REVIEW_FINAL_CI pr=${pr:-?} head=${sha:-?} outcome=invalid_input (workflow, repository, PR number or head SHA is not usable)"
		return 1
	fi
	if [ -n "${final_ci_runs_in}" ]; then
		runs_json="${final_ci_runs_in}"
		final_ci_runs_source="caller_listing"
	else
		runs_json="$(gh_retry _safe_gh_jq "repos/${repo}/actions/workflows/${wf}/runs?head_sha=${sha}&per_page=20" 2>/dev/null || echo "")"
	fi
	decision="$(printf '%s' "${runs_json}" | jq -r --arg path ".github/workflows/${wf}" --arg sha "${sha}" "${PR_FINAL_CI_JQ_DECISION_DEF}"' _pr_final_ci_decision' 2>/dev/null | tail -n1)"
	# Issue #12275: a forced dispatch over a finished run (never in flight).
	if [ -n "${final_ci_force_reason}" ] && { [ "${decision}" = "exists success" ] || [ "${decision}" = "exists failure" ]; }; then
		decision="dispatch force_${final_ci_force_reason}"
	fi
	case "${decision}" in
		"exists "*)
			PR_FINAL_CI_OUTCOME="exists"
			PR_FINAL_CI_REASON="${decision#exists }"
			if [ "${PR_FINAL_CI_REASON}" = "failure" ]; then
				# Newest failed full run's completion time, for the review sweep's
				# base sync (scripts/review_final_ci_sweep.sh); no extra read.
				PR_FINAL_CI_FAILED_AT="$(printf '%s' "${runs_json}" | jq -r --arg path ".github/workflows/${wf}" --arg sha "${sha}" '
					[.workflow_runs[]? | select(type == "object")
						| select(((.path // "") | split("@") | .[0]) == $path and (.head_sha // "") == $sha)
						| select((.conclusion // "") == "failure" and (((.display_title // "") | (endswith(" [sync-quick]") or endswith(" [delta]"))) | not))
						| (.updated_at // "")] | map(select(test("^[0-9]{4}-"))) | max // ""' 2>/dev/null | tail -n1)"
			fi
			echo "REVIEW_FINAL_CI pr=${pr} head=${sha} outcome=exists reason=${PR_FINAL_CI_REASON}"
			return 0
			;;
		"dispatch "*) reason="${decision#dispatch }"; PR_FINAL_CI_REASON="${reason}" ;;
		*)
			reason="read_failed"
			# Issue #11092: say which read failed (${#...} is a builtin: no
			# program is started for the byte count).
			if [ -z "${runs_json}" ]; then
				final_ci_read_detail="runs_json_empty"
			else
				final_ci_read_detail="runs_json_unparseable"
			fi
			echo "REVIEW_FINAL_CI pr=${pr} head=${sha} outcome=read_failed action=dispatch detail=${final_ci_read_detail} source=${final_ci_runs_source} bytes=${#runs_json}"
			;;
	esac
	# Delta-foreign re-run (issue #10925): a failed delta run whose in-run
	# `final-ci-failed` job found every failing test passing on the base wrote
	# a fixed notice instead of a marker (GitHub refuses to re-run a run that
	# is still in progress). Its failed jobs are re-run once here, at attempt
	# 1 only, instead of dispatching the full suite; anything else falls
	# through to the full run below.
	if [ "${reason}" = "delta_failed" ] && _pr_final_ci_delta_foreign_rerun "${repo}" "${pr}" "${sha}" "${runs_json}" "${wf}"; then
		PR_FINAL_CI_OUTCOME="exists"
		PR_FINAL_CI_REASON="in_flight"
		echo "REVIEW_FINAL_CI pr=${pr} head=${sha} outcome=exists reason=in_flight"
		return 0
	fi
	if [ -z "${ref}" ]; then
		pr_json="$(gh_retry _safe_gh_jq "repos/${repo}/pulls/${pr}" 2>/dev/null || echo "")"
		# Issue #11092: one retry, only when the first read gave no object or
		# an object that names no head ref (jq -e exits 0 on empty input, so
		# empty is tested on its own).
		if [ -z "${pr_json}" ] || ! printf '%s' "${pr_json}" \
			| jq -e 'type == "object" and ((.head.ref // "") | type == "string" and length > 0)' >/dev/null 2>&1; then
			pr_json="$(gh_retry _safe_gh_jq "repos/${repo}/pulls/${pr}" 2>/dev/null || echo "")"
		fi
		ref="$(printf '%s' "${pr_json}" | jq -r 'if type == "object" then (.head.ref // "") else "" end' 2>/dev/null | tail -n1)"
		head_repo="$(printf '%s' "${pr_json}" | jq -r 'if type == "object" then (.head.repo.full_name // "") else "" end' 2>/dev/null | tail -n1)"
		if [ -n "${head_repo}" ] && [ "${head_repo}" != "${repo}" ]; then
			PR_FINAL_CI_OUTCOME="dispatch_failed"
			PR_FINAL_CI_REASON="fork_head"
			echo "::warning::REVIEW_FINAL_CI pr=${pr} head=${sha} outcome=dispatch_failed reason=fork_head (a workflow can only be dispatched on a branch of ${repo})"
			return 0
		fi
		if [ -z "${pr_json}" ]; then
			final_ci_ref_detail="pr_read_empty"
		elif ! printf '%s' "${pr_json}" | jq -e 'type == "object"' >/dev/null 2>&1; then
			final_ci_ref_detail="pr_read_unparseable"
		elif [ -z "${ref}" ]; then
			final_ci_ref_detail="head_ref_missing"
		else
			final_ci_ref_detail="head_ref_invalid"
		fi
		# Issue #11092: the caller's own PR read (PR_FINAL_CI_HEAD_REF_FALLBACK,
		# default empty) is used only when this read named no head repository
		# or this repository; a fork found by a successful read has already
		# ended `fork_head` above.
		final_ci_ref_fallback="${PR_FINAL_CI_HEAD_REF_FALLBACK:-}"
		if [ -z "${ref}" ] && { [ -z "${head_repo}" ] || [ "${head_repo}" = "${repo}" ]; } && [ -n "${final_ci_ref_fallback}" ] \
			&& [[ "${final_ci_ref_fallback}" =~ ^[A-Za-z0-9._/-]+$ ]] && [[ "${final_ci_ref_fallback}" != *..* ]] \
			&& [[ "${final_ci_ref_fallback}" != -* ]]; then
			ref="${final_ci_ref_fallback}"
			echo "REVIEW_FINAL_CI pr=${pr} head=${sha} outcome=ref_fallback source=caller detail=${final_ci_ref_detail}"
		fi
	else
		final_ci_ref_detail="caller_ref_invalid"
	fi
	if ! [[ "${ref}" =~ ^[A-Za-z0-9._/-]+$ ]] || [[ "${ref}" == *..* ]] || [[ "${ref}" == -* ]]; then
		PR_FINAL_CI_OUTCOME="dispatch_failed"
		echo "::warning::REVIEW_FINAL_CI pr=${pr} head=${sha} outcome=dispatch_failed reason=head_ref_unavailable detail=${final_ci_ref_detail:-head_ref_invalid}"
		return 0
	fi
	# CI wiring behind the base (issue #9993): GitHub runs the head branch's
	# own copy of <workflow> while its jobs run the base's scripts, so a branch
	# that lacks the base's commits to that file gets a false failure or no
	# `ci/final`. Update such a branch instead of dispatching on it.
	if [ "${PR_FINAL_CI_WIRING_SKIP:-}" != "true" ] && declare -F _pr_final_ci_wiring_behind_update >/dev/null 2>&1; then
		local final_ci_wiring_base=""
		# The base ref is resolved only with the switch on, so off makes no call.
		if _pr_final_ci_wiring_enabled; then
			final_ci_wiring_base="${PR_FINAL_CI_BASE_REF:-}"
			if [ -z "${final_ci_wiring_base}" ] && [ "${PR_BASE_FRESHNESS_HEAD_SHA:-}" = "${sha}" ]; then
				final_ci_wiring_base="${PR_BASE_FRESHNESS_BASE_REF:-}"
			fi
			if [ -z "${final_ci_wiring_base}" ]; then
				[ -n "${pr_json}" ] || pr_json="$(gh_retry _safe_gh_jq "repos/${repo}/pulls/${pr}" 2>/dev/null || echo "")"
				final_ci_wiring_base="$(printf '%s' "${pr_json}" | jq -r 'if type == "object" then (.base.ref // "") else "" end' 2>/dev/null | tail -n1)"
			fi
		fi
		# An e2e-smoke-test PR's branch is never updated mid-gate: the review
		# step's e2e exit is check-only, and the final-CI sweep reaches the same
		# head without that flag. The labels come from the PR read above (the
		# sweep path always makes it), so this costs no call.
		local final_ci_wiring_no_update="${PR_FINAL_CI_WIRING_NO_UPDATE:-}"
		if [ -n "${pr_json}" ] && printf '%s' "${pr_json}" | jq -e 'type == "object"
			and ([(.labels // [])[]? | select(type == "object") | (.name // "")] | any(. == "e2e-smoke-test"))' >/dev/null 2>&1; then
			final_ci_wiring_no_update="true"
		fi
		PR_FINAL_CI_WIRING_NO_UPDATE="${final_ci_wiring_no_update}" \
			_pr_final_ci_wiring_behind_update "${pr}" "${sha}" "${final_ci_wiring_base}" "${wf}" dispatch || true
		case "${PR_FINAL_CI_WIRING_OUTCOME:-}" in
			updated|requested|held)
				PR_FINAL_CI_OUTCOME="deferred"
				PR_FINAL_CI_REASON="ci_wiring_behind"
				echo "REVIEW_FINAL_CI pr=${pr} head=${sha} outcome=deferred reason=ci_wiring_behind"
				return 0
				;;
		esac
	fi
	# Self-hosted final CI (issue #11421, owner decision Q152 A / Q154 B):
	# ci.yml routes its read-only test jobs to the runner-scaler droplets only
	# for a final-CI dispatch with self_hosted=true (and only while the repo
	# variable CI_SELF_HOSTED_ENABLED is true). The input is passed only for
	# this repository's ci.yml and only when the PR's head repository is known
	# to be this repository, so fork code never reaches a droplet. Consumers
	# and other workflows never get the input.
	# §14: the no-ref path above already read pulls/<n> (reused here). Callers
	# that pass PR_CHECKS_HEAD_REF carry no head repository, so this makes one
	# pulls/<n> read in this repository only, once per dispatched head. A
	# failed or empty read leaves self_hosted off (hosted runners).
	if [ "${repo}" = "shubhodeep1/coding-workflows" ] && { [ "${wf}" = "ci.yml" ] || [ "${wf}" = ".github/workflows/ci.yml" ]; }; then
		final_ci_self_hosted_head_repo="${head_repo}"
		if [ -z "${final_ci_self_hosted_head_repo}" ]; then
			[ -n "${pr_json}" ] || pr_json="$(gh_retry _safe_gh_jq "repos/${repo}/pulls/${pr}" 2>/dev/null || echo "")"
			final_ci_self_hosted_head_repo="$(printf '%s' "${pr_json}" | jq -r 'if type == "object" then (.head.repo.full_name // "") else "" end' 2>/dev/null | tail -n1)"
		fi
		if [ -n "${final_ci_self_hosted_head_repo}" ] && [ "${final_ci_self_hosted_head_repo}" = "${repo}" ]; then
			final_ci_self_hosted="true"
		fi
	fi
	# Docs-only final CI (run-volume plan item 4): a PR whose changed files
	# are all on the scripts/ci_docs_only_paths.sh list gets docs_only=true,
	# so ci.yml skips its test jobs and `lint` re-checks the merged tree.
	# Anything unreadable, a full first page (100 files, maybe more), or a
	# missing classifier counts as code and dispatches the full suite.
	final_ci_docs_only="false"
	final_ci_docs_only_classifier="${BASH_SOURCE[0]%/*}/ci_docs_only_paths.sh"
	# A forced dispatch (issue #12275) always runs the full suite, so the
	# changed-files read is skipped (no discarded REST call).
	if [ -n "${final_ci_force_reason}" ]; then
		echo "REVIEW_FINAL_CI_DOCS_ONLY pr=${pr} head=${sha} docs_only=false reason=forced"
	elif [ -f "${final_ci_docs_only_classifier}" ]; then
		final_ci_docs_only_files="$(gh_retry _safe_gh_jq "repos/${repo}/pulls/${pr}/files?per_page=100" 2>/dev/null || echo "")"
		[ -n "${final_ci_docs_only_files}" ] && final_ci_docs_only_verdict="$(printf '%s' "${final_ci_docs_only_files}" \
			| jq -j 'if type == "array" and length > 0 and length < 100 and all(.[]; type == "object" and ((.filename // null) | type) == "string" and ((.previous_filename // "") | type) == "string") then .[] | .filename, (.previous_filename // empty) | (. + "\u0000") else empty end' 2>/dev/null \
			| bash "${final_ci_docs_only_classifier}" classify 2>/dev/null)"
		# The whole output must be the one word: anything else is code.
		[ "${final_ci_docs_only_verdict}" = "docs_only" ] && final_ci_docs_only="true"
		final_ci_docs_only_verdict="${final_ci_docs_only_verdict%%[[:space:]]*}"
		echo "REVIEW_FINAL_CI_DOCS_ONLY pr=${pr} head=${sha} docs_only=${final_ci_docs_only} reason=${final_ci_docs_only_verdict:-files_unreadable}"
	else
		echo "REVIEW_FINAL_CI_DOCS_ONLY pr=${pr} head=${sha} docs_only=false reason=classifier_missing"
	fi
	# A forced dispatch (issue #12275) always runs the full suite, so it never
	# takes the docs-only run.
	if [ "${final_ci_docs_only}" = "true" ] && [ -z "${final_ci_force_reason}" ]; then
		if gh workflow run "${wf}" --repo "${repo}" --ref "${ref}" -f pr_number="${pr}" -f head_sha="${sha}" -f docs_only=true >/dev/null 2>&1; then
			PR_FINAL_CI_OUTCOME="dispatched"
			echo "REVIEW_FINAL_CI pr=${pr} head=${sha} outcome=dispatched reason=${reason} workflow=${wf}"
			return 0
		fi
		# A branch whose workflow predates the docs_only input refuses the
		# dispatch; the full-suite dispatch below still covers the head (a
		# duplicate run after a lost success response is harmless).
		echo "::warning::REVIEW_FINAL_CI_DOCS_ONLY pr=${pr} head=${sha} docs_only=dispatch_refused (retrying once without docs_only)"
	fi
	# The overflow read runs only for the dispatches below that pass
	# self_hosted (sync-quick, delta, full), never for a docs-only run.
	if [ "${final_ci_self_hosted}" = "true" ]; then
		_pr_final_ci_overflow "${pr}" "${sha}"
	fi
	# Sync-quick final CI (merge-base sync churn): ci.yml's tests-sync-quick
	# re-checks the claim, so a wrong flag fails CI instead of skipping tests.
	# A failed sync-quick run is never answered with another quick run.
	# A forced dispatch (issue #12275) always runs the full suite.
	if [ "${PR_FINAL_CI_SYNC_QUICK:-false}" = "true" ] && [ "${reason}" != "sync_quick_failed" ] && [ -z "${final_ci_force_reason}" ]; then
		if _pr_final_ci_workflow_run "${wf}" --repo "${repo}" --ref "${ref}" -f pr_number="${pr}" -f head_sha="${sha}" -f sync_quick=true; then
			PR_FINAL_CI_OUTCOME="dispatched"
			echo "REVIEW_FINAL_CI_SYNC_QUICK pr=${pr} head=${sha} outcome=dispatched"
			echo "REVIEW_FINAL_CI pr=${pr} head=${sha} outcome=dispatched reason=${reason} workflow=${wf} self_hosted=${final_ci_self_hosted}"
			return 0
		fi
		echo "::warning::REVIEW_FINAL_CI_SYNC_QUICK pr=${pr} head=${sha} outcome=dispatch_refused (retrying once with the full suite)"
	fi
	# Delta final CI (owner decision Q12 A): a head's first final run tests only
	# what its changes select (ci.yml input pr_delta, scripts/ci_main_delta.sh
	# PR mode); the run itself falls back to the full suite when the selection
	# cannot be trusted, and a failed delta run is answered with a full run
	# (reason delta_failed, never another delta run). The full suite still
	# runs on main's 6-hourly schedule.
	if [ "${reason}" != "delta_failed" ] && [ "${reason}" != "sync_quick_failed" ] && [ -z "${final_ci_force_reason}" ] && _pr_final_ci_delta_enabled "${repo}"; then
		if _pr_final_ci_workflow_run "${wf}" --repo "${repo}" --ref "${ref}" -f pr_number="${pr}" -f head_sha="${sha}" -f pr_delta=true; then
			PR_FINAL_CI_OUTCOME="dispatched"
			echo "REVIEW_FINAL_CI_DELTA pr=${pr} head=${sha} outcome=dispatched"
			echo "REVIEW_FINAL_CI pr=${pr} head=${sha} outcome=dispatched reason=${reason} workflow=${wf} self_hosted=${final_ci_self_hosted}"
			return 0
		fi
		# A branch whose ci.yml predates the pr_delta input refuses it.
		echo "::warning::REVIEW_FINAL_CI_DELTA pr=${pr} head=${sha} outcome=dispatch_refused (retrying once with the full suite)"
	fi
	# Release-gate hold (issue #10266): a full run takes about 45 jobs of the
	# account's runner pool, so while a release gate runs it waits for the
	# next tick. Only the caller's own run listing is read (no API call).
	# PR_FINAL_CI_RELEASE_GATE_RUNS_UNREAD=1: the caller could not supply its
	# run listing; logged here so only a full-suite dispatch reports it.
	if [ -n "${final_ci_gate_runs_in}" ] || [ "${PR_FINAL_CI_RELEASE_GATE_RUNS_UNREAD:-}" = "1" ]; then
		local final_ci_gate_max="${RELEASE_GATE_FINAL_CI_HOLD_MAX_MINUTES:-300}" final_ci_gate_found="" final_ci_gate_rc=0
		local final_ci_gate_run="" final_ci_gate_age=""
		if ! [[ "${final_ci_gate_max}" =~ ^[0-9]{1,5}$ ]]; then
			echo "::warning::RELEASE_GATE_FINAL_CI_HOLD_MAX_MINUTES must be an integer from 0 to 99999; using 300."
			final_ci_gate_max=300
		fi
		final_ci_gate_max=$((10#${final_ci_gate_max}))
		if [ "${final_ci_gate_max}" -gt 0 ] && [ -z "${final_ci_gate_runs_in}" ]; then
			echo "RELEASE_GATE_FINAL_CI_HOLD outcome=runs_unread pr=${pr} head=${sha}"
		elif [ "${final_ci_gate_max}" -gt 0 ]; then
			final_ci_gate_found="$(_pr_final_ci_release_gate_active "${final_ci_gate_runs_in}")" || final_ci_gate_rc=$?
			if [ "${final_ci_gate_rc}" -eq 0 ]; then
				final_ci_gate_run="${final_ci_gate_found%% *}"
				final_ci_gate_age="${final_ci_gate_found##* }"
				if [[ "${final_ci_gate_age}" =~ ^[0-9]+$ ]] && [ "${final_ci_gate_age}" -lt "${final_ci_gate_max}" ]; then
					PR_FINAL_CI_OUTCOME="deferred"
					PR_FINAL_CI_REASON="release_gate_active"
					echo "RELEASE_GATE_FINAL_CI_HOLD outcome=deferred pr=${pr} head=${sha} gate_run=${final_ci_gate_run} gate_age_min=${final_ci_gate_age} max=${final_ci_gate_max}"
					echo "REVIEW_FINAL_CI pr=${pr} head=${sha} outcome=deferred reason=release_gate_active"
					return 0
				fi
				echo "RELEASE_GATE_FINAL_CI_HOLD outcome=bound_reached pr=${pr} head=${sha} gate_run=${final_ci_gate_run} gate_age_min=${final_ci_gate_age:-?} max=${final_ci_gate_max}"
			elif [ "${final_ci_gate_rc}" -ne 1 ]; then
				echo "RELEASE_GATE_FINAL_CI_HOLD outcome=runs_unreadable pr=${pr} head=${sha}"
			fi
		fi
	fi
	# One attempt: a retry after a lost success response would start a
	# second run; the review sweep's safety net retries a failed dispatch.
	if _pr_final_ci_workflow_run "${wf}" --repo "${repo}" --ref "${ref}" -f pr_number="${pr}" -f head_sha="${sha}"; then
		PR_FINAL_CI_OUTCOME="dispatched"
		echo "REVIEW_FINAL_CI pr=${pr} head=${sha} outcome=dispatched reason=${reason} workflow=${wf} self_hosted=${final_ci_self_hosted}"
		return 0
	fi
	PR_FINAL_CI_OUTCOME="dispatch_failed"
	# A branch created before ci.yml had its workflow_dispatch trigger
	# cannot be dispatched; updating the branch from its base fixes that.
	PR_FINAL_CI_REASON="dispatch_refused"
	echo "::warning::REVIEW_FINAL_CI pr=${pr} head=${sha} outcome=dispatch_failed reason=dispatch_refused workflow=${wf} (if the branch predates the workflow's workflow_dispatch trigger, update it from its base branch)"
	return 0
}

# _pr_final_ci_release_gate_active <runs_json> (issue #10266): <runs_json> is
# a JSON array of workflow runs (or an object with a `workflow_runs` array).
# Prints `<run id> <age minutes>` for the newest queued / in_progress /
# requested / pending / waiting run whose `.path` (before any `@`) is
# .github/workflows/test-and-mark-stable.yml, optionally behind an
# `<owner>/<repo>/` prefix, and whose `created_at` parses.
# Returns 0 when there is one, 1 when there is none, 2 when the input is not
# such JSON. No API call.
_pr_final_ci_release_gate_active()
{
	local rga_runs="${1:-}" rga_found=""
	if ! printf '%s' "${rga_runs}" | jq -e 'type == "array" or (type == "object" and ((.workflow_runs // null) | type) == "array")' >/dev/null 2>&1; then
		return 2
	fi
	rga_found="$(printf '%s' "${rga_runs}" | jq -r '(if type == "array" then . else .workflow_runs end)
		| [.[]? | select(type == "object")
			| select((.path // "") | tostring | split("@")[0]
				| . == ".github/workflows/test-and-mark-stable.yml" or endswith("/.github/workflows/test-and-mark-stable.yml"))
			| select(((.status // "") | tostring) as $s | ["queued", "in_progress", "requested", "pending", "waiting"] | index($s))
			| select((.id // "") | tostring | test("^[0-9]{1,20}$"))
			| {id: (.id | tostring), t: ((.created_at // "") | tostring | sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601?)}
			| select(.t != null)]
		| sort_by(.t) | last // empty
		| "\(.id) \([((now - .t) / 60 | floor), 0] | max)"' 2>/dev/null)" || return 2
	[ -n "${rga_found}" ] || return 1
	printf '%s\n' "${rga_found}"
	return 0
}

# _pr_release_gate_merge_hold <repo> <pr> <head_sha> <base_ref> (issue
# #10344): a merge into the release branch while a release-mode
# test-and-mark-stable.yml run for that branch is in flight moves the tip
# under the gate, and its release job then refuses to publish
# (RELEASE_STALE_TIP; run 46234788999 on 2026-11-29 ran 2h58m for nothing).
# Returns 0 when the merge must wait, 1 otherwise. Does nothing (no API
# call, no log line) unless <base_ref> is RELEASE_GATE_MERGE_HOLD_BRANCH
# (default `stable`), so pull requests into `main` are never affected.
# Release mode: runs whose display_title has no `[cycle:` marker and does not
# end in ` [gate_only]` or ` [dry_run]` (the gate's run-name). Bounded by
# RELEASE_GATE_MERGE_HOLD_MAX_MINUTES (default 300; 0 turns the hold off) so
# a wedged gate cannot block the branch for good. Fails open: an unreadable
# listing lets the merge proceed (the stale-tip guard still protects the
# release). Every outcome logs one RELEASE_GATE_MERGE_HOLD line.
_pr_release_gate_merge_hold()
{
	local rgmh_repo="${1:-}" rgmh_pr="${2:-}" rgmh_head="${3:-}" rgmh_base="${4:-}"
	local rgmh_branch="${RELEASE_GATE_MERGE_HOLD_BRANCH:-stable}" rgmh_max="${RELEASE_GATE_MERGE_HOLD_MAX_MINUTES:-300}"
	local rgmh_runs="" rgmh_filtered="" rgmh_found="" rgmh_rc=0 rgmh_run="" rgmh_age=""
	if ! [[ "${rgmh_branch}" =~ ^[A-Za-z0-9._/-]+$ ]] || [[ "${rgmh_branch}" == *..* ]]; then
		echo "::warning::RELEASE_GATE_MERGE_HOLD_BRANCH must match ^[A-Za-z0-9._/-]+\$ without '..'; using stable."
		rgmh_branch="stable"
	fi
	[ -n "${rgmh_base}" ] && [ "${rgmh_base}" = "${rgmh_branch}" ] || return 1
	if ! [[ "${rgmh_max}" =~ ^[0-9]{1,5}$ ]]; then
		echo "::warning::RELEASE_GATE_MERGE_HOLD_MAX_MINUTES must be an integer from 0 to 99999; using 300."
		rgmh_max=300
	fi
	rgmh_max=$((10#${rgmh_max}))
	if [ "${rgmh_max}" -eq 0 ]; then
		echo "RELEASE_GATE_MERGE_HOLD outcome=disabled pr=${rgmh_pr} base=${rgmh_base}"
		return 1
	fi
	if ! [[ "${rgmh_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
		echo "::warning::RELEASE_GATE_MERGE_HOLD outcome=runs_unreadable pr=${rgmh_pr} base=${rgmh_base} reason=repo_unknown"
		return 1
	fi
	# §14: reuse the in-flight run listing the merge-train tick already read
	# (_MT_LEASE_RUNS_JSON when _MT_LEASE_RUNS_STATE=ok: every in-flight run
	# of the repository with id, status, head_branch, display_title, path and
	# created_at), so the resume path makes no extra read. No such listing
	# exists on the review_enable_auto_merge.sh path, and the merge-train
	# cache is filled only on some ticks (#10266), so otherwise this one read
	# is made, only for pull requests into the release branch with the hold on.
	local rgmh_scoped="true"
	if [ "${_MT_LEASE_RUNS_STATE:-}" = "ok" ] && [ -n "${_MT_LEASE_RUNS_JSON:-}" ] \
		&& printf '%s' "${_MT_LEASE_RUNS_JSON}" | jq -e 'type == "array"' >/dev/null 2>&1; then
		rgmh_runs="$(printf '%s' "${_MT_LEASE_RUNS_JSON}" | jq -c '{workflow_runs: .}' 2>/dev/null)" || rgmh_runs=""
		rgmh_scoped="false"
	else
		rgmh_runs="$(gh_retry _safe_gh_jq "repos/${rgmh_repo}/actions/workflows/test-and-mark-stable.yml/runs?branch=${rgmh_base}&per_page=20" 2>/dev/null)" || rgmh_runs=""
	fi
	# A workflow-scoped listing's run without `.path` belongs to the gate; a
	# repository-wide cached listing's run must name its own `.path`.
	rgmh_filtered="$(printf '%s' "${rgmh_runs}" | jq -c --arg branch "${rgmh_base}" --arg scoped "${rgmh_scoped}" '
		if type == "object" and ((.workflow_runs // null) | type) == "array" then
			{workflow_runs: [.workflow_runs[] | select(type == "object")
				| select(((.head_branch // "") | tostring) == $branch)
				| select(((.display_title // .name // "") | tostring) as $t
					| ($t | contains("[cycle:") | not) and ($t | endswith(" [gate_only]") | not) and ($t | endswith(" [dry_run]") | not))
				| select($scoped == "true" or ((.path // "") | tostring) != "")
				| .path = ((.path // ".github/workflows/test-and-mark-stable.yml") | tostring)]}
		else error("not a run listing") end' 2>/dev/null)" || rgmh_filtered=""
	if [ -z "${rgmh_filtered}" ]; then
		echo "::warning::RELEASE_GATE_MERGE_HOLD outcome=runs_unreadable pr=${rgmh_pr} base=${rgmh_base}"
		return 1
	fi
	rgmh_found="$(_pr_final_ci_release_gate_active "${rgmh_filtered}")" || rgmh_rc=$?
	if [ "${rgmh_rc}" -eq 1 ]; then
		echo "RELEASE_GATE_MERGE_HOLD outcome=clear pr=${rgmh_pr} base=${rgmh_base}"
		return 1
	fi
	if [ "${rgmh_rc}" -ne 0 ]; then
		echo "::warning::RELEASE_GATE_MERGE_HOLD outcome=runs_unreadable pr=${rgmh_pr} base=${rgmh_base}"
		return 1
	fi
	rgmh_run="${rgmh_found%% *}"
	rgmh_age="${rgmh_found##* }"
	if [[ "${rgmh_age}" =~ ^[0-9]+$ ]] && [ "${rgmh_age}" -lt "${rgmh_max}" ]; then
		echo "RELEASE_GATE_MERGE_HOLD outcome=deferred pr=${rgmh_pr} head=${rgmh_head:-unknown} base=${rgmh_base} gate_run=${rgmh_run} gate_age_min=${rgmh_age} max=${rgmh_max}"
		return 0
	fi
	echo "RELEASE_GATE_MERGE_HOLD outcome=bound_reached pr=${rgmh_pr} head=${rgmh_head:-unknown} base=${rgmh_base} gate_run=${rgmh_run} gate_age_min=${rgmh_age:-?} max=${rgmh_max}"
	return 1
}

# ---------------------------------------------------------------------------
# Required-checks wait: cached stable reads, back-off and read routing
# (GH_PAT budget part C, issue #9926).
#
# _pr_wait_for_required_checks declares wait-scoped locals that
# _pr_checks_completed and _pr_head_ci_runs_pending see by bash dynamic
# scope (standalone callers never see them, so they behave as before):
#   - branch protection (the required set) is read once per wait and base
#     ref instead of once per poll (_pr_wait_required_*). A protection read
#     that fails falls back to the env/default set for the whole wait; the
#     next wait reads it fresh, and protection edited mid-wait is seen by
#     the next wait;
#   - the head's commit statuses (gate-supersede path only) are read once
#     per head SHA per wait, unless the newest `ai-review/head-gate` status
#     is `pending` or absent, in which case every poll reads them again
#     (superseded entries and other contexts are ignored); a failed read is
#     never cached.
# Back-off: the poll interval starts at AUTO_MERGE_CHECKS_POLL_SECONDS and
# doubles after each poll whose snapshot (runs + check-runs + statuses +
# parsed reason/pending/CI state) is unchanged, up to
# AUTO_MERGE_CHECKS_POLL_MAX_SECONDS (default 180; a value that is not
# 1-999999, or is below the base interval, turns back-off off). A changed
# snapshot resets it to the base. The "no check-runs registered yet" grace
# and the sleep after a final-CI dispatch always use the base interval, and
# the grace counts two polls (ticks), not seconds. Every sleep is clamped to
# the remaining AUTO_MERGE_CHECKS_WAIT_MINUTES budget, so the deadline is
# never overshot.
# Read routing: when the wait has a budget (max_minutes > 0) and `gh_read`
# (scripts/gh_helpers.sh, #9897) is defined, the per-poll reads (runs
# listing, check-runs, statuses, the PR read) go through
# `gh_read --same-repo-only api ...` (a failed routed read retries once with
# `gh_retry _safe_gh_jq`; the job's GITHUB_TOKEN, PAT fallback
# inside gh_read). Otherwise, and always for protection, `GET user`, the
# final-CI helper and every write, the call is `gh_retry _safe_gh_jq` as
# before. A 0-minute wait (merge train, poller) makes exactly today's calls.
# §14 audit: no new API calls; protection drops from one call per poll to one
# per wait, statuses to one per head SHA unless pending; the snapshot
# fingerprint is local jq/sha256sum work over listings already read.
# ---------------------------------------------------------------------------

# Per-poll read router (same output contract as `gh_retry _safe_gh_jq`:
# stdout only on success, non-zero on failure). A failed routed read falls
# back once to the caller's token (`gh_retry _safe_gh_jq`), so a token,
# scope or call-shape problem on the routed path never fails the wait.
# The routed read makes a single attempt and is not wrapped in gh_retry (no
# retry sleeps or rate-limit waits), so a failing routed path costs one call
# and the fallback alone owns the retry schedule; time spent in reads is not
# counted in `waited`, so two full schedules per read could push the wait
# well past AUTO_MERGE_CHECKS_WAIT_MINUTES. Without gh_retry, a recovered
# job-token failure also emits no `::error::`, no rate-limit Telegram alert
# and no breaker trip (gh_retry's _gh_cmd_bucket has no gh_read case and
# would charge the shared breaker file to the PAT's `core` bucket).
_pr_checks_wait_read()
{
	# `declare -F`: only the shell function from scripts/gh_helpers.sh turns
	# routing on, never an alias or a stray executable of that name on PATH.
	if [ "${_pr_wait_route_reads:-0}" = "1" ] && declare -F gh_read >/dev/null 2>&1; then
		local wait_read_out="" wait_read_rc=0
		wait_read_out="$(gh_read --same-repo-only api "$@")" || wait_read_rc=$?
		if [ "${wait_read_rc}" -eq 0 ]; then
			printf '%s\n' "${wait_read_out}"
			return 0
		fi
		echo "  [check-runs] routed read failed (rc=${wait_read_rc}); retrying with the caller token." >&2
	fi
	gh_retry _safe_gh_jq "$@"
}

# Updates the wait's cur_interval/last_fp (dynamic scope) from this poll's
# snapshot: doubles up to poll_max_seconds when unchanged, else resets.
_pr_wait_backoff_step()
{
	local backoff_fp_src="" backoff_fp=""
	backoff_fp_src="$(
		printf '%s\n' "${PR_CHECKS_LAST_REASON:-}" "${PR_CHECKS_LAST_PENDING:-}" "${PR_CHECKS_LAST_CI_STATE:-}" "${PR_CHECKS_LAST_CHECK_RUNS_FP:-}"
		printf '%s' "${PR_CHECKS_RUNS_RAW_JSON:-}" | jq -c 'try ([(.workflow_runs // [])[]? | [(.id // 0), (.status // ""), (.conclusion // null)]] | sort) catch ""' 2>/dev/null | tail -n1
		printf '%s' "${_pr_wait_statuses_last:-}" | jq -c 'try ([.[]? | [(.id // 0), (.state // "")]] | sort) catch ""' 2>/dev/null | tail -n1
	)"
	backoff_fp="$(printf '%s' "${backoff_fp_src}" | sha256sum 2>/dev/null | cut -c1-64)"
	backoff_fp="${backoff_fp:-${backoff_fp_src}}"
	if [ "${wait_ticks:-0}" -gt 0 ] && [ -n "${last_fp}" ] && [ "${backoff_fp}" = "${last_fp}" ]; then
		cur_interval=$((cur_interval * 2))
		[ "${cur_interval}" -le "${poll_max_seconds}" ] || cur_interval="${poll_max_seconds}"
	else
		cur_interval="${poll_seconds}"
	fi
	last_fp="${backoff_fp}"
}

# Sets the wait's next_sleep to min(<seconds>, remaining budget), floor 1.
_pr_wait_clamp_sleep()
{
	local clamp_remaining=$((max_minutes * 60 - waited))
	next_sleep="$1"
	if [ "${clamp_remaining}" -lt "${next_sleep}" ]; then
		next_sleep="${clamp_remaining}"
	fi
	[ "${next_sleep}" -ge 1 ] || next_sleep=1
}

# _pr_ci_adopt_unlisted_cancelled_runs <head_sha> <bound_ids_csv>
#
# PRs #11998 and #12007 (2026-12-25): GitHub leaves some cancelled runs out of
# `actions/runs?head_sha=` although `actions/runs/<id>` still returns them and
# their check-runs stay on the head. The failed `lint` aggregate of such a run
# is then not bound to CI, so the newer green CI run on the same head does not
# supersede it and the wait refused an approved, green head on every review.
# Reads each blocking check-run's Actions run that the listing did not have
# and accepts it only when that run is on this head, belongs to a workflow in
# AUTO_MERGE_WAIT_WORKFLOWS, and completed `cancelled`. A run that really
# failed, a run of another workflow, another head or an unreadable run is not
# accepted, so its check-run keeps blocking (fail closed).
# Input: PR_CHECKS_LAST_BLOCKING_RUN_IDS of the last gate call. Output:
# PR_CHECKS_ADOPTED_RUN_IDS (comma-separated, empty when none). Logs
# `AUTOFIX_CI_RUN_ADOPTED head_sha=<sha> run=<id> reason=cancelled_unlisted`.
# API calls: one REST run read per distinct unlisted run behind a check-run
# named PR_CHECKS_LAST_CI_NAME, at most 6; none when nothing is unlisted.
_pr_ci_adopt_unlisted_cancelled_runs()
{
	local adopt_head="${1:-}" adopt_bound="${2:-}" adopt_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local adopt_id="" adopt_json="" adopt_ok="" adopt_reads=0 adopt_ids=""
	PR_CHECKS_ADOPTED_RUN_IDS=""
	[[ "${adopt_head}" =~ ^[0-9a-f]{40}$ ]] && [[ "${adopt_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || return 0
	# Only runs behind a check-run named the CI check can change the result
	# (_mark_superseded reads $bound for that group alone), so pair the
	# same-order name and run-id lists and keep those ids, numerically sorted.
	adopt_ids="$(paste -d '\t' <(printf '%s\n' "${PR_CHECKS_LAST_BLOCKING_NAMES:-}") <(printf '%s\n' "${PR_CHECKS_LAST_BLOCKING_RUN_IDS:-}") \
		| ADOPT_CI_NAME="${PR_CHECKS_LAST_CI_NAME:-}" awk -F '\t' '{ n = $1; sub(/:[^:]*$/, "", n); r = $2; sub(/:.*$/, "", r); if (n == ENVIRON["ADOPT_CI_NAME"] && r ~ /^[1-9][0-9]*$/) print r }' \
		| sort -un)" || return 0
	while IFS= read -r adopt_id; do
		[ -n "${adopt_id}" ] || continue
		case ",${adopt_bound}," in *",${adopt_id},"*) continue ;; esac
		[ "${adopt_reads}" -lt 6 ] || break
		adopt_reads=$((adopt_reads + 1))
		adopt_json="$(_pr_checks_wait_read "repos/${adopt_repo}/actions/runs/${adopt_id}" 2>/dev/null </dev/null || echo "")"
		adopt_ok="$(printf '%s' "${adopt_json}" | jq -r --arg id "${adopt_id}" --arg head "${adopt_head}" --arg names "${AUTO_MERGE_WAIT_WORKFLOWS-CI}" "${PR_CHECKS_JQ_WAIT_WORKFLOW_KEY_DEF}"'
			($names | split(",") | map(gsub("^\\s+|\\s+$"; "") | ascii_downcase) | map(select(length > 0))) as $wanted
			| type == "object" and ((.id // "") | tostring) == $id and .head_sha == $head
				and .status == "completed" and .conclusion == "cancelled" and _wait_wf_key($wanted) != ""' 2>/dev/null | tail -n1)" || adopt_ok=""
		[ "${adopt_ok}" = "true" ] || continue
		PR_CHECKS_ADOPTED_RUN_IDS="${PR_CHECKS_ADOPTED_RUN_IDS:+${PR_CHECKS_ADOPTED_RUN_IDS},}${adopt_id}"
		echo "AUTOFIX_CI_RUN_ADOPTED head_sha=${adopt_head} run=${adopt_id} reason=cancelled_unlisted"
	done <<< "${adopt_ids}"
	return 0
}

_pr_wait_for_required_checks()
{
	local pr_number="$1"
	local head_sha="${2:-}"
	local base_ref="${3:-}"
	local max_minutes="${4:-${AUTO_MERGE_CHECKS_WAIT_MINUTES:-45}}"
	local poll_seconds="${AUTO_MERGE_CHECKS_POLL_SECONDS:-60}"
	local poll_max_seconds="${AUTO_MERGE_CHECKS_POLL_MAX_SECONDS:-180}"
	local waited=0 rc=0 ci_runs_fresh=0 ci_bind ci_required_name final_ci_checked=0 final_ci_resolve_quick=""
	# Wait-scoped memo and back-off state (issue #9926; see the block above).
	local _pr_wait_memo_active=1 _pr_wait_required_set=0 _pr_wait_required_base="" _pr_wait_required_csv=""
	# Issue #11281: the memoised required set's source, next to its csv.
	local _pr_wait_required_source=""
	local _pr_wait_statuses_sha="" _pr_wait_statuses_json="" _pr_wait_statuses_last="" _pr_wait_route_reads=0
	local wait_ticks=0 cur_interval=0 last_fp="" next_sleep=0
	# Issue #11721: cancelled final-CI attempt probe (see
	# _pr_final_ci_attempt_cancelled). On for the marking callers
	# (max_minutes > 0) and for a caller that opts in with
	# PR_CHECKS_CI_CANCELLED_PROBE=true (the merge-train resume step); other
	# 0-minute callers make no extra call and log exactly as before.
	local ci_cancel_probe=0 ci_attempt_field=""
	# Absent-CI hand-off (workflow-optimization-2027-01-01 S1/R1): minutes the
	# required CI check may stay absent, with nothing pending, before a wait
	# with a real budget stops early and marks the head for the merge-train
	# resume. 0 = off; a non-integer falls back to 15. ci_absent_since is the
	# `waited` value at which the current absent streak began (-1 = none).
	local ci_absent_handoff_minutes="${AUTO_MERGE_CHECKS_ABSENT_HANDOFF_MINUTES:-15}" ci_absent_since=-1
	PR_CHECKS_LAST_CHECK_RUNS_FP=""
	ci_required_name="$(_pr_auto_merge_required_ci_check_name "${base_ref}")"
	PR_CHECKS_WAIT_OUTCOME="timeout"
	PR_CHECKS_WAIT_WAITED_S=0
	PR_CHECKS_WAIT_CI_CANCELLED=""
	# shellcheck disable=SC2034  # read by callers
	PR_CHECKS_WAIT_CI_CANCELLED_RUN=""
	[[ "${max_minutes}" =~ ^[0-9]+$ ]] || max_minutes=45
	[[ "${ci_absent_handoff_minutes}" =~ ^[0-9]{1,6}$ ]] || ci_absent_handoff_minutes=15
	ci_absent_handoff_minutes=$((10#${ci_absent_handoff_minutes}))
	if [ "${max_minutes}" -gt 0 ] || [ "${PR_CHECKS_CI_CANCELLED_PROBE:-}" = "true" ]; then
		ci_cancel_probe=1
	fi
	[[ "${poll_seconds}" =~ ^[1-9][0-9]*$ ]] || poll_seconds=60
	if ! [[ "${poll_max_seconds}" =~ ^[1-9][0-9]{0,5}$ ]] || ! [ "${poll_max_seconds}" -ge "${poll_seconds}" ] 2>/dev/null; then
		poll_max_seconds="${poll_seconds}"
	fi
	cur_interval="${poll_seconds}"
	[ "${max_minutes}" -gt 0 ] && _pr_wait_route_reads=1
	while :; do
		rc=0
		# Bind the named CI check to a run of an AUTO_MERGE_WAIT_WORKFLOWS
		# workflow on this head (issue #6963): another workflow can have a
		# job named `lint` (the plan-archival and PR-body lints did until
		# 2026-11-18, and still do on a branch that predates their fold
		# into the `pr-body-lint` job of pr-checks.yml),
		# and its success must not stand in for CI. With the runs listing
		# unreadable, a success is not trusted (state unknown, keep polling);
		# with AUTO_MERGE_WAIT_WORKFLOWS=none the match is by name only.
		ci_runs_fresh=0
		ci_bind="__unbound__"
		if [ "${ci_required_name}" != "none" ]; then
			_pr_head_ci_runs_pending "${head_sha}"
			ci_runs_fresh=1
			[ "${PR_CHECKS_RUNS_READ}" = "true" ] && ci_bind="${PR_CHECKS_RUNS_IDS}"
		fi
		PR_CHECKS_CI_RUN_IDS="${ci_bind}" PR_CHECKS_SELF_RUN_ID="${PR_CHECKS_SELF_RUN_ID:-${GITHUB_RUN_ID:-}}" \
			_pr_checks_completed "${pr_number}" "${head_sha}" "${base_ref}" >/dev/null || rc=$?
		# The bound CI check is green and nothing is running, yet the gate
		# blocks: look for cancelled CI runs the runs listing left out, and
		# evaluate once more with them bound.
		if [ "${PR_CHECKS_LAST_REASON}" = "blocking" ] && [ "${PR_CHECKS_LAST_PENDING:-0}" = "0" ] \
			&& [ "${PR_CHECKS_LAST_CI_STATE}" = "success" ] && [ "${ci_bind}" != "__unbound__" ]; then
			_pr_ci_adopt_unlisted_cancelled_runs "${head_sha}" "${ci_bind}"
			if [ -n "${PR_CHECKS_ADOPTED_RUN_IDS}" ]; then
				rc=0
				PR_CHECKS_CI_RUN_IDS="${ci_bind:+${ci_bind},}${PR_CHECKS_ADOPTED_RUN_IDS}" PR_CHECKS_SELF_RUN_ID="${PR_CHECKS_SELF_RUN_ID:-${GITHUB_RUN_ID:-}}" \
					_pr_checks_completed "${pr_number}" "${head_sha}" "${base_ref}" >/dev/null || rc=$?
			fi
		fi
		if [ "${ci_runs_fresh}" = "1" ] && [ "${PR_CHECKS_RUNS_READ}" = "false" ] && [ "${PR_CHECKS_LAST_CI_STATE}" = "success" ]; then
			PR_CHECKS_LAST_CI_STATE="unknown"
		fi
		# Final CI at the end of review (cut-ci-runner-time Phase 4): when the
		# required CI check is missing on the head (or every CI run on it was
		# cancelled), make sure the head gets its one full run, once per wait.
		# No-op unless REVIEW_FINAL_CI_WORKFLOW is set. Reuses the runs
		# listing _pr_head_ci_runs_pending just read (§15); PR_CHECKS_HEAD_REF
		# (optional) saves the helper's PR read.
		if [ "${final_ci_checked}" = "0" ] && [ -n "${REVIEW_FINAL_CI_WORKFLOW:-}" ] && [ "${ci_required_name}" != "none" ] \
			&& { [ "${PR_CHECKS_LAST_CI_STATE:-}" = "absent" ] || [ "${PR_CHECKS_RUNS_UNRUN:-0}" -gt 0 ]; }; then
			final_ci_checked=1
			# Resolution-only review (merge-lease short critical section plan,
			# Phase 3): a head that is still exactly the gate-verified
			# resolution commit gets the delta [sync-quick] run; anything
			# else (including any commit on top of it) gets the full run.
			final_ci_resolve_quick="${PR_FINAL_CI_SYNC_QUICK:-false}"
			if type _pr_merge_resolve_final_ci_quick >/dev/null 2>&1 && [ -n "${REVIEW_REMERGE_HEAD:-}" ]; then
				final_ci_resolve_quick="$(_pr_merge_resolve_final_ci_quick "${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" "${pr_number}" "${head_sha}")" || final_ci_resolve_quick="false"
			fi
			PR_FINAL_CI_SYNC_QUICK="${final_ci_resolve_quick}" \
			PR_FINAL_CI_RUNS_JSON="${PR_CHECKS_RUNS_RAW_JSON:-}" PR_FINAL_CI_BASE_REF="${base_ref}" \
				_pr_ensure_final_ci "${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" \
				"${pr_number}" "${head_sha}" "${PR_CHECKS_HEAD_REF:-}" || true
			if [ "${PR_FINAL_CI_OUTCOME:-}" = "dispatched" ] && [ "${waited}" -lt $((max_minutes * 60)) ]; then
				# Base interval; the back-off restarts after a dispatch (#9926).
				cur_interval="${poll_seconds}"
				last_fp=""
				_pr_wait_clamp_sleep "${poll_seconds}"
				echo "  [check-runs] PR #${pr_number}: dispatched the final CI run for ${head_sha:0:7}; waiting ${next_sleep}s."
				sleep "${next_sleep}"
				waited=$((waited + next_sleep))
				wait_ticks=$((wait_ticks + 1))
				PR_CHECKS_WAIT_WAITED_S="${waited}"
				# A dispatched final CI run is about to bind: restart the
				# absent-CI streak.
				ci_absent_since=-1
				continue
			fi
			# The branch's CI wiring is behind its base (issue #9993): the
			# head was updated (or waits for an update) instead of getting a
			# final CI run, so the required check cannot appear on it. Stop
			# now rather than hold the runner for the whole budget.
			if [ "${PR_FINAL_CI_OUTCOME:-}" = "deferred" ]; then
				PR_CHECKS_WAIT_OUTCOME="timeout"
				echo "AUTOFIX_AUTO_MERGE_CHECKS pr=${pr_number} head_sha=${head_sha:-unknown} outcome=timeout waited_s=${waited} pending=${PR_CHECKS_RUNS_PENDING:-0} reason=final_ci_wiring_behind ci_check=${PR_CHECKS_LAST_CI_NAME:-none} ci_state=${PR_CHECKS_LAST_CI_STATE:-unknown}"
				return 1
			fi
			# The head has no CI run and none could be started (a branch
			# whose ci.yml predates the workflow_dispatch trigger, a fork
			# head, an unreadable head ref): the required check cannot
			# appear on this head, so stop now with the same timeout outcome
			# instead of holding the runner for the whole budget (PR #9579,
			# 2026-11-17: 45 minutes per review run, every sweep tick).
			if [ "${PR_FINAL_CI_OUTCOME:-}" = "dispatch_failed" ] && [ "${PR_CHECKS_LAST_CI_STATE:-}" = "absent" ] \
				&& [ "${PR_CHECKS_RUNS_PENDING:-0}" -eq 0 ]; then
				# A refused dispatch on a branch whose CI workflow predates the
				# workflow_dispatch trigger: update the approved branch from its
				# base once, so the update head can get its final CI.
				if [ "${PR_FINAL_CI_REASON:-}" = "dispatch_refused" ]; then
					_pr_final_ci_refused_base_update "${pr_number}" "${head_sha}" "${base_ref}" || true
				fi
				PR_CHECKS_WAIT_OUTCOME="timeout"
				echo "AUTOFIX_AUTO_MERGE_CHECKS pr=${pr_number} head_sha=${head_sha:-unknown} outcome=timeout waited_s=${waited} pending=0 reason=final_ci_dispatch_failed ci_check=${PR_CHECKS_LAST_CI_NAME:-none} ci_state=${PR_CHECKS_LAST_CI_STATE:-unknown}"
				return 1
			fi
		fi
		# Absent-CI streak: the required CI check is absent, no check-run is
		# pending, no listed CI run is queued or running, and the runs listing
		# was readable. Any change restarts the streak.
		if [ "${PR_CHECKS_LAST_CI_STATE:-}" = "absent" ] && [ "${PR_CHECKS_LAST_PENDING:-0}" = "0" ] \
			&& [ "${PR_CHECKS_RUNS_PENDING:-0}" = "0" ] && [ "${PR_CHECKS_RUNS_READ:-}" = "true" ]; then
			[ "${ci_absent_since}" -ge 0 ] || ci_absent_since="${waited}"
		else
			ci_absent_since=-1
		fi
		case "${PR_CHECKS_LAST_REASON}" in
			ok|allow_all)
				# A listed CI workflow run on this head is still queued or
				# running: its check-runs may not exist yet, so keep waiting.
				# Not under allow_all: that sentinel ignores every check-run's
				# outcome (branch protection decides), so CI's result would be
				# ignored after the wait too.
				if [ "${PR_CHECKS_LAST_REASON}" = "ok" ]; then
					[ "${ci_runs_fresh}" = "1" ] || _pr_head_ci_runs_pending "${head_sha}"
					if [ "${PR_CHECKS_RUNS_PENDING:-0}" -gt 0 ] && [ "${waited}" -lt $((max_minutes * 60)) ]; then
						_pr_wait_backoff_step
						_pr_wait_clamp_sleep "${cur_interval}"
						echo "  [check-runs] PR #${pr_number}: ${PR_CHECKS_RUNS_PENDING} CI workflow run(s) on ${head_sha:0:7} not completed yet; waiting ${next_sleep}s."
						sleep "${next_sleep}"
						waited=$((waited + next_sleep))
						wait_ticks=$((wait_ticks + 1))
						PR_CHECKS_WAIT_WAITED_S="${waited}"
						continue
					fi
					if [ "${PR_CHECKS_RUNS_PENDING:-0}" -gt 0 ]; then
						PR_CHECKS_WAIT_OUTCOME="timeout"
						echo "AUTOFIX_AUTO_MERGE_CHECKS pr=${pr_number} head_sha=${head_sha:-unknown} outcome=timeout waited_s=${waited} pending=${PR_CHECKS_RUNS_PENDING} reason=ci_run_pending ci_check=${PR_CHECKS_LAST_CI_NAME:-none} ci_state=${PR_CHECKS_LAST_CI_STATE:-unknown}"
						if [ "${max_minutes}" -gt 0 ]; then _pr_final_ci_merge_pending_mark "${pr_number}" "${head_sha}"; fi
						return 1
					fi
					if [ "${PR_CHECKS_RUNS_UNRUN:-0}" -gt 0 ]; then
						PR_CHECKS_WAIT_OUTCOME="failed"
						# Issue #11721: every run of a listed workflow was
						# cancelled (or hit startup_failure), so no job read is
						# needed. A marking caller records the head so the poll
						# tick merges it once a rerun passes. A bound run that
						# ended startup_failure is never rerun automatically, so
						# that head reads `false` and is refused without a mark;
						# so does a bound run of another listed workflow that
						# ended `failure` (or any conclusion other than
						# cancelled, success, skipped or neutral).
						ci_attempt_field=""
						if [ "${ci_cancel_probe}" = "1" ]; then
							PR_CHECKS_WAIT_CI_CANCELLED="$(printf '%s' "${PR_CHECKS_RUNS_RAW_JSON:-}" | jq -r --arg ids "${PR_CHECKS_RUNS_IDS:-}" '
								($ids | split(",") | map(select(length > 0))) as $bound
								| [(.workflow_runs // [])[]? | select(type == "object")
									| select(((.id // "") | tostring) as $rid | ($bound | index($rid)) != null)]
								| if length == 0 then "unknown"
									elif any(.[]; .conclusion == "startup_failure") then "false"
									elif all(.[]; .status == "completed" and ((.conclusion // "") as $c | ($c == "cancelled" or $c == "success" or $c == "skipped" or $c == "neutral")))
										and any(.[]; .conclusion == "cancelled") then "true"
									else "false" end' 2>/dev/null | tail -n1)" || PR_CHECKS_WAIT_CI_CANCELLED=""
							case "${PR_CHECKS_WAIT_CI_CANCELLED}" in
								true|false) ;;
								*) PR_CHECKS_WAIT_CI_CANCELLED="unknown" ;;
							esac
							ci_attempt_field=" ci_attempt=$(_pr_wait_ci_attempt_token)"
						fi
						echo "AUTOFIX_AUTO_MERGE_CHECKS pr=${pr_number} head_sha=${head_sha:-unknown} outcome=failed waited_s=${waited} pending=0 reason=ci_run_cancelled ci_check=${PR_CHECKS_LAST_CI_NAME:-none} ci_state=${PR_CHECKS_LAST_CI_STATE:-unknown}${ci_attempt_field}"
						if [ "${max_minutes}" -gt 0 ] && [ "${PR_CHECKS_WAIT_CI_CANCELLED}" = "true" ]; then
							_pr_final_ci_merge_pending_mark "${pr_number}" "${head_sha}" ci_attempt_cancelled
						fi
						return 1
					fi
				fi
				# Named CI check required (issue #6963): it must exist on the
				# head and have succeeded. An empty listing never authorizes.
				if [ "${PR_CHECKS_LAST_CI_NAME:-none}" != "none" ]; then
					case "${PR_CHECKS_LAST_CI_STATE:-unknown}" in
						success) ;;
						failure)
							PR_CHECKS_WAIT_OUTCOME="failed"
							# Issue #11721: tell a cancelled attempt (only the
							# aggregate job failed, others cancelled) from a real
							# failure; only the former marks the head.
							ci_attempt_field=""
							if [ "${ci_cancel_probe}" = "1" ]; then
								_pr_final_ci_attempt_cancelled "${PR_CHECKS_LAST_CI_NAME}"
								ci_attempt_field=" ci_attempt=$(_pr_wait_ci_attempt_token)"
							fi
							echo "AUTOFIX_AUTO_MERGE_CHECKS pr=${pr_number} head_sha=${head_sha:-unknown} outcome=failed waited_s=${waited} pending=${PR_CHECKS_LAST_PENDING:-0} ci_check=${PR_CHECKS_LAST_CI_NAME:-none} ci_state=${PR_CHECKS_LAST_CI_STATE:-unknown}${ci_attempt_field}"
							if [ "${max_minutes}" -gt 0 ] && [ "${PR_CHECKS_WAIT_CI_CANCELLED}" = "true" ]; then
								_pr_final_ci_merge_pending_mark "${pr_number}" "${head_sha}" ci_attempt_cancelled
							fi
							return 1
							;;
						*)
							if [ "${waited}" -ge $((max_minutes * 60)) ]; then
								PR_CHECKS_WAIT_OUTCOME="timeout"
								echo "AUTOFIX_AUTO_MERGE_CHECKS pr=${pr_number} head_sha=${head_sha:-unknown} outcome=timeout waited_s=${waited} pending=${PR_CHECKS_LAST_PENDING:-0} reason=budget_exhausted_state ci_check=${PR_CHECKS_LAST_CI_NAME:-none} ci_state=${PR_CHECKS_LAST_CI_STATE:-unknown}"
								if [ "${max_minutes}" -gt 0 ]; then _pr_final_ci_merge_pending_mark "${pr_number}" "${head_sha}"; fi
								return 1
							fi
							# Absent-CI hand-off: no CI is bound to the head and
							# nothing is pending, so the rest of the budget buys
							# nothing. Mark the head (the merge-train poll tick
							# merges it once CI passes) and stop with the usual
							# timeout. Only for waits with a budget, and never
							# when the budget left is below the threshold.
							if [ "${ci_absent_handoff_minutes}" -gt 0 ] && [ "${max_minutes}" -gt 0 ] \
								&& [ "${ci_absent_since}" -ge 0 ] && [ "${PR_CHECKS_LAST_CI_STATE:-}" = "absent" ] \
								&& [ $((waited - ci_absent_since)) -ge $((ci_absent_handoff_minutes * 60)) ] \
								&& [ $((max_minutes * 60 - waited)) -ge $((ci_absent_handoff_minutes * 60)) ]; then
								PR_CHECKS_WAIT_OUTCOME="timeout"
								PR_CHECKS_WAIT_WAITED_S="${waited}"
								echo "AUTOFIX_AUTO_MERGE_CHECKS pr=${pr_number} head_sha=${head_sha:-unknown} outcome=timeout waited_s=${waited} pending=0 reason=ci_absent_handoff ci_check=${PR_CHECKS_LAST_CI_NAME:-none} ci_state=${PR_CHECKS_LAST_CI_STATE:-unknown}"
								if [ "${max_minutes}" -gt 0 ]; then _pr_final_ci_merge_pending_mark "${pr_number}" "${head_sha}"; fi
								return 1
							fi
							_pr_wait_backoff_step
							_pr_wait_clamp_sleep "${cur_interval}"
							echo "  [check-runs] PR #${pr_number}: required CI check '${PR_CHECKS_LAST_CI_NAME}' is ${PR_CHECKS_LAST_CI_STATE:-unknown} on ${head_sha:0:7}; waiting ${next_sleep}s (${waited}/$((max_minutes * 60))s)."
							sleep "${next_sleep}"
							waited=$((waited + next_sleep))
							wait_ticks=$((wait_ticks + 1))
							PR_CHECKS_WAIT_WAITED_S="${waited}"
							continue
							;;
					esac
				# No check-run registered yet (fresh push, CI not queued): poll up
				# to two more intervals before reading "none" as green. A repo
				# with no CI at all still proceeds once that grace is spent. Only
				# when no named CI check is required. The grace counts polls
				# (ticks) and always sleeps the base interval (#9926), so the
				# back-off never stretches it.
				elif [ "${PR_CHECKS_LAST_REASON}" = "ok" ] && [ "${PR_CHECKS_LAST_TOTAL:-1}" = "0" ] \
					&& [ "${wait_ticks}" -lt 2 ] && [ "${waited}" -lt $((max_minutes * 60)) ]; then
					cur_interval="${poll_seconds}"
					last_fp=""
					_pr_wait_clamp_sleep "${poll_seconds}"
					echo "  [check-runs] PR #${pr_number}: no check-runs registered on ${head_sha:0:7} yet; waiting ${next_sleep}s for CI to register."
					sleep "${next_sleep}"
					waited=$((waited + next_sleep))
					wait_ticks=$((wait_ticks + 1))
					PR_CHECKS_WAIT_WAITED_S="${waited}"
					continue
				fi
				# Issue #11281: the opted-in caller (review auto-merge) on a base
				# whose required set is the built-in default withholds the merge
				# when another check on the head has a failed run that the scan
				# in _pr_checks_completed does not treat as superseded; GitHub
				# would merge such a head at once. Checked after every wait step
				# above, so pending runs keep their wait.
				if [ "${PR_CHECKS_OPTIONAL_FAILURE_GATE_CALLER:-false}" = "true" ] \
					&& [ "${PR_CHECKS_LAST_OPTIONAL_FAILED_COUNT:-0}" -gt 0 ] 2>/dev/null; then
					PR_CHECKS_WAIT_OUTCOME="blocked"
					echo "  [check-runs] PR #${pr_number}: check-run '${PR_CHECKS_LAST_OPTIONAL_FAILED_NAME:-unnamed}' (+$((PR_CHECKS_LAST_OPTIONAL_FAILED_COUNT - 1)) more) failed on ${head_sha:0:7} and the base requires no checks; auto-merge withheld."
					echo "AUTOFIX_AUTO_MERGE_CHECKS pr=${pr_number} head_sha=${head_sha:-unknown} outcome=blocked waited_s=${waited} pending=0 reason=failing_check check=${PR_CHECKS_LAST_OPTIONAL_FAILED_NAME:-unnamed} ci_check=${PR_CHECKS_LAST_CI_NAME:-none} ci_state=${PR_CHECKS_LAST_CI_STATE:-unknown}"
					return 1
				fi
				PR_CHECKS_WAIT_OUTCOME="${PR_CHECKS_LAST_REASON}"
				echo "AUTOFIX_AUTO_MERGE_CHECKS pr=${pr_number} head_sha=${head_sha:-unknown} outcome=${PR_CHECKS_WAIT_OUTCOME} waited_s=${waited} pending=0 ci_check=${PR_CHECKS_LAST_CI_NAME:-none} ci_state=${PR_CHECKS_LAST_CI_STATE:-unknown}"
				return 0
				;;
			blocking)
				if [ "${PR_CHECKS_LAST_PENDING:-0}" -eq 0 ]; then
					PR_CHECKS_WAIT_OUTCOME="failed"
					# Issue #11721: the named CI check is in the required set
					# (the built-in default has `lint`), so a failed `lint`
					# lands here. Probed only when every blocking check-run
					# belongs to the one failed CI run attempt.
					ci_attempt_field=""
					if [ "${ci_cancel_probe}" = "1" ] && [ "${PR_CHECKS_LAST_CI_STATE:-}" = "failure" ]; then
						_pr_final_ci_attempt_cancelled "${PR_CHECKS_LAST_CI_NAME:-none}" "${PR_CHECKS_LAST_BLOCKING_RUN_IDS:-}"
						ci_attempt_field=" ci_attempt=$(_pr_wait_ci_attempt_token)"
					fi
					echo "AUTOFIX_AUTO_MERGE_CHECKS pr=${pr_number} head_sha=${head_sha:-unknown} outcome=failed waited_s=${waited} pending=0 ci_check=${PR_CHECKS_LAST_CI_NAME:-none} ci_state=${PR_CHECKS_LAST_CI_STATE:-unknown}${ci_attempt_field}"
					if [ "${max_minutes}" -gt 0 ] && [ "${PR_CHECKS_WAIT_CI_CANCELLED}" = "true" ]; then
						_pr_final_ci_merge_pending_mark "${pr_number}" "${head_sha}" ci_attempt_cancelled
					fi
					return 1
				fi
				;;
			query_failed)
				# Transient API failure: keep polling within the budget.
				if [ "${waited}" -ge $((max_minutes * 60)) ]; then
					PR_CHECKS_WAIT_OUTCOME="query_failed"
					echo "AUTOFIX_AUTO_MERGE_CHECKS pr=${pr_number} head_sha=${head_sha:-unknown} outcome=query_failed waited_s=${waited} pending=${PR_CHECKS_LAST_PENDING:-0} ci_check=${PR_CHECKS_LAST_CI_NAME:-none} ci_state=${PR_CHECKS_LAST_CI_STATE:-unknown}"
					return 1
				fi
				;;
			*)
				PR_CHECKS_WAIT_OUTCOME="${PR_CHECKS_LAST_REASON:-query_failed}"
				echo "::warning::AUTOFIX_AUTO_MERGE_CHECKS pr=${pr_number} head_sha=${head_sha:-unknown} outcome=${PR_CHECKS_WAIT_OUTCOME} waited_s=${waited} pending=${PR_CHECKS_LAST_PENDING:-0} ci_check=${PR_CHECKS_LAST_CI_NAME:-none} ci_state=${PR_CHECKS_LAST_CI_STATE:-unknown}"
				return 1
				;;
		esac
		if [ "${waited}" -ge $((max_minutes * 60)) ]; then
			PR_CHECKS_WAIT_OUTCOME="timeout"
			echo "AUTOFIX_AUTO_MERGE_CHECKS pr=${pr_number} head_sha=${head_sha:-unknown} outcome=timeout waited_s=${waited} pending=${PR_CHECKS_LAST_PENDING:-0} reason=budget_exhausted ci_check=${PR_CHECKS_LAST_CI_NAME:-none} ci_state=${PR_CHECKS_LAST_CI_STATE:-unknown}"
			if [ "${max_minutes}" -gt 0 ]; then _pr_final_ci_merge_pending_mark "${pr_number}" "${head_sha}"; fi
			return 1
		fi
		_pr_wait_backoff_step
		_pr_wait_clamp_sleep "${cur_interval}"
		echo "  [check-runs] PR #${pr_number}: ${PR_CHECKS_LAST_PENDING:-0} required/pending check-run(s) still running; waiting ${next_sleep}s (${waited}/$((max_minutes * 60))s)."
		sleep "${next_sleep}"
		waited=$((waited + next_sleep))
		wait_ticks=$((wait_ticks + 1))
		PR_CHECKS_WAIT_WAITED_S="${waited}"
	done
}

# ---------------------------------------------------------------------------
# Merge-base freshness gate (operator decision Q35: A, 2026-10-09).
#
# A green PR whose base branch moved after its CI ran can merge code that
# was never tested against the current base: #6741 (issue #6729) merged on
# 2026-10-09 08:42 UTC with check-runs from the previous day, after #6549
# had changed the code its new tests exercised, and `main` CI was red for
# the next three hours. GitHub's auto-merge binds to the PR head, not to the
# base the checks ran against, and "require branches to be up to date" is
# not enabled because it costs one CI run per merged sibling on every open
# PR (the merge train holds 25-30 PRs that edit the same files).
#
# The gate re-validates only when it can matter: when the commits the base
# gained since the PR's merge-base touch a file the PR also touches. Then
# the branch is updated from the base (GitHub's update-branch merge), which
# fires `synchronize`, so CI and review run on the combined tree and the
# merge waits for that round. Base commits that touch only other files
# merge immediately, as before.
#
#   _pr_base_freshness <pr> [<head_sha>] [<base_ref>]
#       Prints exactly one word: fresh (the base gained no commits), clean
#       (the base commits touch no PR file), overlap (at least one shared
#       path, or the base-side diff is too large to prove otherwise, or a
#       test one side added names a file the other side changed: reason
#       test_reads_changed_file, issue #12385),
#       disabled (MERGE_BASE_FRESHNESS_ENABLED is off), unknown (API
#       failure, or an unresolved head or base). Sets PR_BASE_FRESHNESS_OUTCOME to the
#       same word, plus PR_BASE_FRESHNESS_LAST_REASON,
#       PR_BASE_FRESHNESS_HEAD_SHA, PR_BASE_FRESHNESS_BEHIND_BY,
#       PR_BASE_FRESHNESS_OVERLAP and PR_BASE_FRESHNESS_BASE_SHA (the base
#       tip the compare saw, empty when its commit list was truncated), and
#       PR_BASE_FRESHNESS_BASE_PATHS (issue #9993: the compare's base-side
#       file names, one per line, `__truncated__` at 300+ files, empty when
#       the base gained no commits or the compare failed).
#   _pr_base_sync_for_fresh_ci <pr> <head_sha>
#       PUT /pulls/{n}/update-branch bound to <head_sha>; returns 0 when
#       GitHub accepted the update.
#   _pr_base_fresh_for_merge <pr> [<head_sha>] [<base_ref>]
#       The one call merge paths make. Returns 0 when the merge may go
#       ahead (fresh, clean, disabled), 1 after requesting the base update
#       on overlap (also when that request failed), so the caller skips this
#       round and lets the synchronize run re-validate, and 1 without any
#       update request on unknown (an API failure, or an unresolved head or
#       base): freshness could not be proven, so the merge defers this round
#       and the caller retries on its next poll tick or review round
#       (security-pass finding merge-freshness-unknown-proceeds; before it,
#       unknown proceeded, so a failed compare or PR-files read let a PR
#       merge without re-validating the combined tree).
#       MERGE_BASE_FRESHNESS_ENABLED=false remains the kill switch.
#       Issue #12869: a caller may opt in to waiting and reading again after
#       an `unknown` outcome whose reason is compare_failed, pr_files_failed
#       or unresolved_head_or_base, through the call-scoped env var
#       PR_BASE_FRESHNESS_UNKNOWN_RETRY_DELAYS (seconds, space separated,
#       1 to 4 whole numbers of 0..600; default empty = no wait, the
#       behaviour before; anything else is ignored with a warning). Every
#       other outcome leaves the loop at once. The release-gate hold, the
#       merge lease and the branch update run only after the last read, so
#       no lease is taken and no update is asked for during a wait. Only the
#       two review-job merge scripts set it (to `30 120 420`); the poller,
#       merge train and merge controller loop over many PRs and leave it
#       unset. After the last try `unknown` still defers.
#
# Read failure class (issue #12869): when the compare read or the PR-files
# read leaves the outcome `unknown`, _pr_base_freshness logs one stderr line
# (stdout stays one word): `MERGE_BASE_FRESHNESS_READ pr=<n>
# read=compare|files attempt=<k> class=rate_limited|http_<code>|network|
# parse|unknown|cache_or_read` (cache_or_read: the run-local cached files
# read, whose stderr is not kept). Only the fixed class token is logged;
# the read's stderr and response text never are.
#
# API budget (§15): one `compare/{head}...{base}` call plus one paginated
# `pulls/{n}/files` listing per gated merge, one `pulls/{n}` read when the
# caller passes no head SHA or base ref, and the update-branch PUT on
# overlap. Log lines: `MERGE_BASE_FRESHNESS pr=<n> head_sha=<sha>
# base=<ref> outcome=<word> reason=<token> behind_by=<k> overlap=<paths|->`
# and `MERGE_BASE_SYNC pr=<n> head_sha=<sha> action=update_branch
# outcome=accepted|failed`.
#
# Env: MERGE_BASE_FRESHNESS_ENABLED (default true; true/1/yes/on,
# case-insensitive; anything else disables the gate and every merge path
# behaves as before).
#
# Soft path class (merge-lease Phase 4, Refs #9781): when every shared path
# is in MERGE_LEASE_SOFT_PATHS (see the "Soft path class" section), a
# `git merge-tree` probe of the head against the compared base tip decides:
# a clean merge gives `clean` with reason soft_paths_merge_clean; a conflict
# gives `overlap` with reason soft_paths_conflict; a probe that cannot
# decide (no complete base tip, fetch failure, a clean merge that combines
# content in a non-soft path such as a followed rename, ...) gives `overlap`
# with reason soft_paths_probe_unknown. Any shared non-soft path keeps
# reason shared_paths with no probe. PR_BASE_FRESHNESS_SOFT_OVERLAP holds
# the shared soft paths (comma-separated) in those three cases. The
# MERGE_BASE_FRESHNESS lines of _pr_base_fresh_for_merge end with
# `soft_overlap=<paths|->`. An empty MERGE_LEASE_SOFT_PATHS, `none` or
# `off` keeps the behaviour before Phase 4.
#
# Test reads a changed file (issue #12385): on 2026-12-28 #12317 added a test
# that reads scripts/stage_workflow_support.sh and #12293 changed that script;
# the paths were disjoint, so #12293 merged on a final CI that never ran the
# new test and `main` went red. Where the path rule would return `clean`
# (reason no_shared_paths, or soft_paths_merge_clean after a clean soft
# probe), the added lines (`+` lines of the `patch` field) of files under
# `tests/` on each side are matched against the basenames the other side
# changed (filename and previous_filename), whole-token. A match gives
# `overlap` with reason test_reads_changed_file and the changed path in
# PR_BASE_FRESHNESS_OVERLAP, so the existing update path runs; the final CI
# for that reason is the full suite (_pr_base_sync_dispatch_final_ci), since
# ci_sync_quick.sh picks tests by shared paths and would skip the test.
# Both directions count: a new base test naming a file the PR changed, and a
# new PR test naming a file the base changed. Never targets: files under
# `tests/`, basenames `ci.yml` (many tests mention it), soft paths
# (MERGE_LEASE_SOFT_PATHS), and basenames outside [A-Za-z0-9_][A-Za-z0-9_.-]*.
# A missing `patch` (GitHub leaves it out for large diffs) is not a match,
# and a failed scan keeps today's outcome. The decision logs one stderr line
# (stdout stays one word): `MERGE_BASE_FRESHNESS_TEST_READS pr=<n>
# head_sha=<sha> outcome=matched|none|scan_failed matched=<paths|->
# test_files=<n> no_patch=<n>`. It reads the two documents already loaded
# (no extra API call) and runs after the MERGE_BASE_FRESHNESS_ENABLED check,
# so the kill switch turns it off too.
#
# Issue #12869: the checked PR_BASE_FRESHNESS_UNKNOWN_RETRY_DELAYS, printed
# on one line, or nothing (empty or invalid). An invalid value logs one
# warning to stderr (the raw value is never printed) and acts as empty.
_pr_base_freshness_unknown_retry_delays()
{
	local freshness_delays_raw="${PR_BASE_FRESHNESS_UNKNOWN_RETRY_DELAYS:-}" freshness_delays_tok
	local -a freshness_delays_toks=()
	[ -n "${freshness_delays_raw}" ] || return 0
	if [[ "${freshness_delays_raw}" =~ ^[0-9\ ]+$ ]]; then
		IFS=' ' read -r -a freshness_delays_toks <<<"${freshness_delays_raw}"
	fi
	if [ "${#freshness_delays_toks[@]}" -lt 1 ] || [ "${#freshness_delays_toks[@]}" -gt 4 ]; then
		echo "::warning::[base-freshness] PR_BASE_FRESHNESS_UNKNOWN_RETRY_DELAYS ignored (invalid value); not waiting" >&2
		return 0
	fi
	for freshness_delays_tok in "${freshness_delays_toks[@]}"; do
		if ! [[ "${freshness_delays_tok}" =~ ^(0|[1-9][0-9]{0,2})$ ]] || [ "${freshness_delays_tok}" -gt 600 ]; then
			echo "::warning::[base-freshness] PR_BASE_FRESHNESS_UNKNOWN_RETRY_DELAYS ignored (invalid value); not waiting" >&2
			return 0
		fi
	done
	printf '%s\n' "${freshness_delays_toks[*]}"
}

# Issue #12869: one fixed class token for a failed freshness read.
# $1 the read's exit code, $2 the file holding its stderr (may be empty or
# /dev/null). Prints nothing taken from the stderr itself.
_pr_base_freshness_read_class()
{
	local freshness_class_rc="${1:-1}" freshness_class_err_file="${2:-}" freshness_class_err=""
	if [ "${freshness_class_rc}" = "0" ]; then
		echo "parse"
		return 0
	fi
	if [ -n "${freshness_class_err_file}" ] && [ -f "${freshness_class_err_file}" ]; then
		freshness_class_err="$(head -c 65536 "${freshness_class_err_file}" 2>/dev/null || true)"
	fi
	if [ "${freshness_class_rc}" = "75" ]; then
		echo "rate_limited"
		return 0
	fi
	if declare -F _is_gh_rate_limit >/dev/null 2>&1; then
		if _is_gh_rate_limit "${freshness_class_err}"; then
			echo "rate_limited"
			return 0
		fi
	elif grep -qiE 'rate limit|abuse detection|secondary rate|HTTP 429' <<<"${freshness_class_err}"; then
		echo "rate_limited"
		return 0
	fi
	if [[ "${freshness_class_err}" =~ HTTP\ ([0-9]{3}) ]]; then
		echo "http_${BASH_REMATCH[1]}"
		return 0
	fi
	if grep -qiE 'could not resolve|connection (reset|refused)|timed? ?out|i/o timeout|TLS|EOF|network is unreachable' <<<"${freshness_class_err}"; then
		echo "network"
		return 0
	fi
	echo "unknown"
}

# Issue #12869: the MERGE_BASE_FRESHNESS_READ line (stderr, so the stdout of
# _pr_base_freshness stays one word). $1 pr, $2 compare|files, $3 attempt,
# $4 class token.
_pr_base_freshness_read_log()
{
	echo "MERGE_BASE_FRESHNESS_READ pr=${1:-unknown} read=${2:-unknown} attempt=${3:-1} class=${4:-unknown}" >&2
}

_pr_base_freshness()
{
	local pr_number="$1"
	local head_sha="${2:-}"
	local base_ref="${3:-}"
	local repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	PR_BASE_FRESHNESS_OUTCOME=""
	PR_BASE_FRESHNESS_LAST_REASON=""
	PR_BASE_FRESHNESS_HEAD_SHA=""
	PR_BASE_FRESHNESS_BEHIND_BY=""
	PR_BASE_FRESHNESS_OVERLAP=""
	PR_BASE_FRESHNESS_BASE_REF=""
	PR_BASE_FRESHNESS_BASE_SHA=""
	PR_BASE_FRESHNESS_SOFT_OVERLAP=""
	# The PR's own paths (newline-separated) and the PR they belong to, kept
	# for the merge lease (_merge_lease_gate) so it never re-reads the files.
	PR_BASE_FRESHNESS_PR_PATHS=""
	PR_BASE_FRESHNESS_PR_PATHS_FOR=""
	# Issue #10980: whether the same files list adds or changes a
	# `<!-- changelog: security -->` fragment (`1`, `0`, or empty when
	# unknown), and the PR it belongs to; read by _merge_lease_security_priority_on.
	PR_BASE_FRESHNESS_SECURITY_FRAGMENT=""
	PR_BASE_FRESHNESS_SECURITY_FRAGMENT_FOR=""
	# The base-side paths of the compare (newline-separated; `__truncated__`
	# when it lists 300+ files), kept for _pr_final_ci_wiring_behind_update
	# (issue #9993) so it never re-reads the compare for this head.
	PR_BASE_FRESHNESS_BASE_PATHS=""
	case "$(printf '%s' "${MERGE_BASE_FRESHNESS_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
		true|1|yes|on) ;;
		*)
			PR_BASE_FRESHNESS_LAST_REASON="disabled"
			PR_BASE_FRESHNESS_OUTCOME="disabled"
			echo "disabled"
			return 0
			;;
	esac
	if [ -z "${head_sha}" ] || [ "${head_sha}" = "null" ] || [ -z "${base_ref}" ] || [ "${base_ref}" = "null" ]; then
		local pr_json
		pr_json="$(gh_retry _safe_gh_jq "repos/${repo}/pulls/${pr_number}" 2>/dev/null || echo "")"
		if [ -z "${head_sha}" ] || [ "${head_sha}" = "null" ]; then
			head_sha="$(printf '%s' "${pr_json}" | jq -r 'if (type == "object" and .head.sha?) then .head.sha else empty end' 2>/dev/null | tail -n1)"
		fi
		if [ -z "${base_ref}" ] || [ "${base_ref}" = "null" ]; then
			base_ref="$(printf '%s' "${pr_json}" | jq -r 'if (type == "object" and .base.ref?) then .base.ref else empty end' 2>/dev/null | tail -n1)"
		fi
	fi
	if ! [[ "${head_sha}" =~ ^[0-9a-f]{7,40}$ ]] || [ -z "${base_ref}" ]; then
		PR_BASE_FRESHNESS_LAST_REASON="unresolved_head_or_base"
		PR_BASE_FRESHNESS_OUTCOME="unknown"
		echo "unknown"
		return 0
	fi
	PR_BASE_FRESHNESS_HEAD_SHA="${head_sha}"
	PR_BASE_FRESHNESS_BASE_REF="${base_ref}"

	# `compare/{head}...{base}`: `ahead_by` counts the commits the base
	# gained since the merge-base and `files` is the base-side diff. GitHub
	# returns at most 300 files and does not flag the cut, so 300 means the
	# extent is unknown and counts as overlap (re-validate rather than
	# merge blind).
	local compare_json ahead_by base_files_count
	# Issue #12869: keep the read's stderr (never logged) and exit code for
	# the MERGE_BASE_FRESHNESS_READ class; /dev/null when mktemp fails.
	local freshness_read_attempt="${PR_BASE_FRESHNESS_READ_ATTEMPT:-1}" freshness_read_err="" freshness_read_rc=0
	[[ "${freshness_read_attempt}" =~ ^[1-9][0-9]{0,2}$ ]] || freshness_read_attempt=1
	freshness_read_err="$(mktemp "${TMPDIR:-/tmp}/pr_base_read_err.XXXXXX" 2>/dev/null)" || freshness_read_err=""
	compare_json="$(gh_retry _safe_gh_jq "repos/${repo}/compare/${head_sha}...${base_ref}" 2>"${freshness_read_err:-/dev/null}")" || freshness_read_rc=$?
	ahead_by="$(printf '%s' "${compare_json}" | jq -r 'if (type == "object" and (.ahead_by | type) == "number") then .ahead_by else empty end' 2>/dev/null | tail -n1)"
	if ! [[ "${ahead_by}" =~ ^[0-9]+$ ]]; then
		_pr_base_freshness_read_log "${pr_number}" compare "${freshness_read_attempt}" \
			"$(_pr_base_freshness_read_class "${freshness_read_rc}" "${freshness_read_err}")"
		[ -z "${freshness_read_err}" ] || rm -f "${freshness_read_err}"
		PR_BASE_FRESHNESS_LAST_REASON="compare_failed"
		PR_BASE_FRESHNESS_OUTCOME="unknown"
		echo "unknown"
		return 0
	fi
	[ -z "${freshness_read_err}" ] || rm -f "${freshness_read_err}"
	freshness_read_err=""
	PR_BASE_FRESHNESS_BEHIND_BY="${ahead_by}"
	# The base tip the compare saw: the last listed commit, but only when the
	# list is complete (GitHub lists at most 250 commits). Used to bind the
	# freshness-update marker to the exact base side of the update commit.
	PR_BASE_FRESHNESS_BASE_SHA="$(printf '%s' "${compare_json}" | jq -r '
		if (type == "object" and (.commits | type) == "array" and (.commits | length) > 0 and (.commits | length) == .ahead_by)
		then (.commits[-1].sha // "") else "" end' 2>/dev/null | tail -n1)"
	[[ "${PR_BASE_FRESHNESS_BASE_SHA}" =~ ^[0-9a-f]{40}$ ]] || PR_BASE_FRESHNESS_BASE_SHA=""
	if [ "${ahead_by}" -eq 0 ]; then
		PR_BASE_FRESHNESS_LAST_REASON="up_to_date"
		PR_BASE_FRESHNESS_OUTCOME="fresh"
		echo "fresh"
		return 0
	fi
	base_files_count="$(printf '%s' "${compare_json}" | jq -r 'if (type == "object") then ((.files // []) | length) else empty end' 2>/dev/null | tail -n1)"
	if ! [[ "${base_files_count}" =~ ^[0-9]+$ ]]; then
		_pr_base_freshness_read_log "${pr_number}" compare "${freshness_read_attempt}" parse
		PR_BASE_FRESHNESS_LAST_REASON="compare_failed"
		PR_BASE_FRESHNESS_OUTCOME="unknown"
		echo "unknown"
		return 0
	fi
	if [ "${base_files_count}" -ge 300 ]; then
		PR_BASE_FRESHNESS_BASE_PATHS="__truncated__"
		PR_BASE_FRESHNESS_LAST_REASON="base_diff_truncated"
		PR_BASE_FRESHNESS_OVERLAP="(base diff lists ${base_files_count} files; extent unknown)"
		PR_BASE_FRESHNESS_OUTCOME="overlap"
		echo "overlap"
		return 0
	fi
	# Issue #9993: the base-side names (renames under both), no extra call.
	PR_BASE_FRESHNESS_BASE_PATHS="$(printf '%s' "${compare_json}" | jq -r '
		[ (.files // [])[]? | select(type == "object") | (.filename // empty), (.previous_filename // empty)
		  | select(type == "string") ] | unique | .[]' 2>/dev/null || true)"

	# The PR's own paths: `--paginate --slurp` yields an array of pages,
	# each an array of file objects; renames count under both names.
	local pr_files_json tmp_compare tmp_pr_files overlap freshness_soft_input=""
	# Issue #12385: the test-read scan (see the header comment).
	local freshness_test_reads="" freshness_test_files="0" freshness_test_no_patch="0" freshness_test_scan="failed"
	# Issue #9928: in the review job (GH_PR_READ_CACHE_JOB set) the files list
	# comes from the run-local PR read cache, one flat array keyed by head.
	# Issue #12869: the class a pr_files_failed exit logs. The cached read
	# runs gh_retry_to_file in a subshell, so its stderr is not kept there.
	local freshness_files_class="parse"
	if [ -n "${GH_PR_READ_CACHE_JOB:-}" ] && type gh_pr_cached_read >/dev/null 2>&1; then
		pr_files_json="$(gh_pr_cached_read files "${repo}" "${pr_number}" "${head_sha}" 2>/dev/null || echo "{}")"
		freshness_files_class="cache_or_read"
	else
		freshness_read_rc=0
		freshness_read_err="$(mktemp "${TMPDIR:-/tmp}/pr_base_read_err.XXXXXX" 2>/dev/null)" || freshness_read_err=""
		pr_files_json="$(gh_retry _safe_gh_jq --paginate --slurp "repos/${repo}/pulls/${pr_number}/files?per_page=100" 2>"${freshness_read_err:-/dev/null}")" || freshness_read_rc=$?
		if [ "${freshness_read_rc}" != "0" ]; then
			# Same document as the `|| echo "{}"` form before: stdout, then {}.
			pr_files_json="${pr_files_json}"$'\n''{}'
		fi
		[ "${freshness_read_rc}" = "0" ] || freshness_files_class="$(_pr_base_freshness_read_class "${freshness_read_rc}" "${freshness_read_err}")"
		[ -z "${freshness_read_err}" ] || rm -f "${freshness_read_err}"
		freshness_read_err=""
	fi
	# Issue #10980: the files list was read for this PR; an unreadable list
	# (or an early return below) leaves the scan unknown, so the lease wait
	# does not read it again (_merge_lease_security_fragment_fill).
	PR_BASE_FRESHNESS_SECURITY_FRAGMENT_FOR="${pr_number}"
	if ! tmp_compare="$(mktemp "${TMPDIR:-/tmp}/pr_base_compare.XXXXXX" 2>/dev/null)"; then
		PR_BASE_FRESHNESS_LAST_REASON="tmp_failed"
		PR_BASE_FRESHNESS_OUTCOME="unknown"
		echo "unknown"
		return 0
	fi
	if ! tmp_pr_files="$(mktemp "${TMPDIR:-/tmp}/pr_base_files.XXXXXX" 2>/dev/null)"; then
		rm -f "${tmp_compare}"
		PR_BASE_FRESHNESS_LAST_REASON="tmp_failed"
		PR_BASE_FRESHNESS_OUTCOME="unknown"
		echo "unknown"
		return 0
	fi
	printf '%s' "${compare_json}" > "${tmp_compare}"
	printf '%s' "${pr_files_json}" > "${tmp_pr_files}"
	# Issue #12869: keep jq's exit status (a pipe into `tail` hid it). A
	# files body that does not parse is `__invalid__` (pr_files_failed,
	# retried and logged), never an empty overlap that reads as clean.
	local freshness_overlap_out=""
	if freshness_overlap_out="$(jq -n -r --slurpfile compare "${tmp_compare}" --slurpfile pr_files "${tmp_pr_files}" '
		def names: [ .[]? | select(type == "object") | (.filename // empty), (.previous_filename // empty) ];
		(($compare[0].files // []) | names) as $base_paths
		| ($pr_files[0]
			| if type == "array" then ([ .[]? | if type == "array" then .[] else . end ] | names)
			  else null end) as $pr_paths
		| if $pr_paths == null then "__invalid__"
		  elif ($pr_files[0] | [ .[]? | if type == "array" then .[] else . end ] | length) >= 3000 then "__capped__"
		  else ([ $base_paths[] | select(. as $p | $pr_paths | index($p)) ] | unique | join(",")) end
	' 2>/dev/null)"; then
		overlap="$(tail -n1 <<<"${freshness_overlap_out}")"
	else
		overlap="__invalid__"
	fi
	if [ "${overlap}" != "__invalid__" ] && [ "${overlap}" != "__capped__" ]; then
		# Phase 4: with the soft class on, a path holding CR/LF (or a name
		# that is not a string) makes the cached list `*` (overlaps every
		# holder), so the lease's newline split can never turn one hard path
		# into soft fragments.
		local freshness_soft_on=""
		[ -z "$(_merge_lease_soft_entries 2>/dev/null)" ] || freshness_soft_on="1"
		PR_BASE_FRESHNESS_PR_PATHS="$(jq -r --arg soft_on "${freshness_soft_on}" '
			[ .[]? | if type == "array" then .[] else . end | select(type == "object")
			  | (.filename // empty), (.previous_filename // empty) ] | unique
			| if $soft_on != "" and any(.[]; (type != "string") or test("[\n\r]")) then "*" else .[] end
		' "${tmp_pr_files}" 2>/dev/null || true)"
		PR_BASE_FRESHNESS_PR_PATHS_FOR="${pr_number}"
		# Issue #10980: the security-fragment scan reuses this files list (no
		# API call). Anything but `0` or `1` is unknown: no lease priority.
		PR_BASE_FRESHNESS_SECURITY_FRAGMENT="$(_merge_lease_security_fragment_scan < "${tmp_pr_files}" 2>/dev/null | tail -n1)" \
			|| PR_BASE_FRESHNESS_SECURITY_FRAGMENT=""
		case "${PR_BASE_FRESHNESS_SECURITY_FRAGMENT}" in
			0|1) ;;
			*) PR_BASE_FRESHNESS_SECURITY_FRAGMENT="" ;;
		esac
		PR_BASE_FRESHNESS_SECURITY_FRAGMENT_FOR="${pr_number}"
		# Phase 4: the real shared paths, one per line, for the soft split.
		# The comma-joined `overlap` is display only: a path holding a comma
		# would split into pieces that may each look soft. A path holding a
		# newline, or a name that is not a string, turns the list into
		# "/unsafe-path", which no soft entry can match (entries never start
		# with `/`), so the split fails closed.
		freshness_soft_input="$(jq -n -r --slurpfile compare "${tmp_compare}" --slurpfile pr_files "${tmp_pr_files}" '
			def names: [ .[]? | select(type == "object") | (.filename // empty), (.previous_filename // empty) ];
			(($compare[0].files // []) | names) as $base_paths
			| ([ $pr_files[0][]? | if type == "array" then .[] else . end ] | names) as $pr_paths
			| [ $base_paths[] | select(. as $p | $pr_paths | index($p)) ] | unique
			| if any(.[]; (type != "string") or test("[\n\r]")) then "/unsafe-path" else .[] end
		' 2>/dev/null || true)"
		# Issue #12385: added test lines on one side naming a file the other
		# side changed. Patch text is jq data only; a basename reaches the
		# regex only after the character allow-list, so `.` is the only
		# character to escape. First line: counts; then one path per line.
		local freshness_test_out freshness_test_head freshness_test_soft freshness_test_p
		# Only where a `clean` decision point can read it: no shared path,
		# or the soft class is on (every shared path may still be soft).
		if { [ -z "${overlap}" ] || [ -n "${freshness_soft_on}" ]; } \
			&& freshness_test_out="$(jq -n -r --slurpfile compare "${tmp_compare}" --slurpfile pr_files "${tmp_pr_files}" '
			def flat: [ .[]? | if type == "array" then .[] else . end | select(type == "object") ];
			def is_test: ((.filename | type) == "string") and (.filename | startswith("tests/"));
			def targets: [ .[] | (.filename // empty), (.previous_filename // empty)
				| select(type == "string" and . != "") | select(test("[\n\r]") | not)
				| select(startswith("tests/") | not)
				| select((split("/") | last) as $b | $b != "ci.yml" and ($b | test("^[A-Za-z0-9_][A-Za-z0-9_.-]*$"))) ] | unique;
			def added: [ .[] | select(is_test) | select((.patch | type) == "string")
				| .patch | split("\n")[] | select(startswith("+")) | .[1:] ] | join("\n");
			def named_in($blob): select((split("/") | last | gsub("\\."; "\\.")) as $esc
				| $blob | test("(?<![A-Za-z0-9_.-])" + $esc + "(?![A-Za-z0-9_-]|\\.[A-Za-z0-9_-])"));
			(($compare[0].files // []) | flat) as $base
			| ($pr_files[0] | if type == "array" then flat else [] end) as $pr
			| ($base | added) as $base_blob
			| ($pr | added) as $pr_blob
			| [ ($base + $pr)[] | select(is_test) ] as $tests
			| "test_files=\($tests | length) no_patch=\([ $tests[] | select((.patch | type) != "string") ] | length)",
			  ([ ($base | targets)[] | named_in($pr_blob) ] + [ ($pr | targets)[] | named_in($base_blob) ] | unique | .[])
		' 2>/dev/null)"; then
			freshness_test_head="$(head -n1 <<<"${freshness_test_out}")"
			if [[ "${freshness_test_head}" =~ ^test_files=([0-9]+)\ no_patch=([0-9]+)$ ]]; then
				freshness_test_files="${BASH_REMATCH[1]}"
				freshness_test_no_patch="${BASH_REMATCH[2]}"
				freshness_test_scan="ok"
				freshness_test_soft="$(_merge_lease_soft_entries 2>/dev/null)"
				while IFS= read -r freshness_test_p; do
					[ -n "${freshness_test_p}" ] || continue
					if [ -n "${freshness_test_soft}" ] && _merge_lease_soft_path "${freshness_test_p}" "${freshness_test_soft}"; then
						continue
					fi
					freshness_test_reads="${freshness_test_reads:+${freshness_test_reads},}${freshness_test_p}"
				done < <(printf '%s\n' "${freshness_test_out}" | tail -n +2)
			fi
		fi
	fi
	rm -f "${tmp_compare}" "${tmp_pr_files}"
	if [ "${overlap}" = "__invalid__" ] || [ -z "${overlap+x}" ]; then
		_pr_base_freshness_read_log "${pr_number}" files "${freshness_read_attempt}" "${freshness_files_class}"
		PR_BASE_FRESHNESS_LAST_REASON="pr_files_failed"
		PR_BASE_FRESHNESS_OUTCOME="unknown"
		echo "unknown"
		return 0
	fi
	if [ "${overlap}" = "__capped__" ]; then
		# GitHub lists at most 3,000 PR files; beyond that a shared path
		# may be missing, so re-validate rather than merge blind.
		PR_BASE_FRESHNESS_LAST_REASON="pr_files_truncated"
		PR_BASE_FRESHNESS_OVERLAP="(PR file list capped at 3000; extent unknown)"
		PR_BASE_FRESHNESS_OUTCOME="overlap"
		echo "overlap"
		return 0
	fi
	if [ -z "${overlap}" ]; then
		if _pr_base_freshness_test_reads_apply; then
			echo "overlap"
			return 0
		fi
		PR_BASE_FRESHNESS_LAST_REASON="no_shared_paths"
		PR_BASE_FRESHNESS_OUTCOME="clean"
		echo "clean"
		return 0
	fi
	# Soft path class (Phase 4): only when every shared path is soft does a
	# merge-tree probe decide; any shared hard path keeps shared_paths.
	_merge_lease_split_soft "${freshness_soft_input}"
	if [ -z "${_MERGE_LEASE_HARD_LIST}" ] && [ -n "${_MERGE_LEASE_SOFT_LIST}" ]; then
		PR_BASE_FRESHNESS_SOFT_OVERLAP="$(printf '%s' "${_MERGE_LEASE_SOFT_LIST}" | paste -sd, -)"
		_PR_PROBE_RESULT="unknown"
		if [[ "${head_sha}" =~ ^[0-9a-f]{40}$ ]] && [ -n "${PR_BASE_FRESHNESS_BASE_SHA}" ]; then
			_pr_soft_merge_tree_probe "${head_sha}" "${PR_BASE_FRESHNESS_BASE_SHA}"
		fi
		case "${_PR_PROBE_RESULT}" in
			none)
				# Issue #12385: a clean soft merge still needs no new test
				# on either side naming a file the other side changed.
				if _pr_base_freshness_test_reads_apply; then
					echo "overlap"
					return 0
				fi
				PR_BASE_FRESHNESS_LAST_REASON="soft_paths_merge_clean"
				PR_BASE_FRESHNESS_OUTCOME="clean"
				echo "clean"
				return 0
				;;
			conflict) PR_BASE_FRESHNESS_LAST_REASON="soft_paths_conflict" ;;
			*) PR_BASE_FRESHNESS_LAST_REASON="soft_paths_probe_unknown" ;;
		esac
		PR_BASE_FRESHNESS_OVERLAP="${overlap}"
		PR_BASE_FRESHNESS_OUTCOME="overlap"
		echo "overlap"
		return 0
	fi
	PR_BASE_FRESHNESS_OVERLAP="${overlap}"
	PR_BASE_FRESHNESS_LAST_REASON="shared_paths"
	PR_BASE_FRESHNESS_OUTCOME="overlap"
	echo "overlap"
	return 0
}

# Issue #12385: called only from _pr_base_freshness at its two `clean`
# decision points; reads that function's freshness_test_* locals (bash
# dynamic scope). Logs MERGE_BASE_FRESHNESS_TEST_READS on stderr and, on a
# match, sets the overlap side channels and returns 0 (the caller prints the
# word). Returns 1 when nothing matched or the scan failed (today's outcome).
_pr_base_freshness_test_reads_apply()
{
	local test_reads_outcome="none"
	if [ "${freshness_test_scan:-failed}" != "ok" ]; then
		test_reads_outcome="scan_failed"
	elif [ -n "${freshness_test_reads:-}" ]; then
		test_reads_outcome="matched"
	fi
	echo "MERGE_BASE_FRESHNESS_TEST_READS pr=${pr_number:-?} head_sha=${head_sha:-unknown} outcome=${test_reads_outcome} matched=${freshness_test_reads:--} test_files=${freshness_test_files:-0} no_patch=${freshness_test_no_patch:-0}" >&2
	[ "${test_reads_outcome}" = "matched" ] || return 1
	PR_BASE_FRESHNESS_OVERLAP="${freshness_test_reads}"
	PR_BASE_FRESHNESS_LAST_REASON="test_reads_changed_file"
	PR_BASE_FRESHNESS_OUTCOME="overlap"
	return 0
}

_pr_base_sync_for_fresh_ci()
{
	local pr_number="$1"
	local head_sha="$2"
	local repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	if ! [[ "${head_sha}" =~ ^[0-9a-f]{7,40}$ ]]; then
		echo "::warning::MERGE_BASE_SYNC pr=${pr_number} head_sha=${head_sha:-unknown} action=update_branch outcome=failed reason=unresolved_head_sha"
		return 1
	fi
	if gh_retry _safe_gh_jq -X PUT "repos/${repo}/pulls/${pr_number}/update-branch" -f "expected_head_sha=${head_sha}" >/dev/null 2>&1; then
		echo "MERGE_BASE_SYNC pr=${pr_number} head_sha=${head_sha} action=update_branch outcome=accepted"
		return 0
	fi
	echo "::warning::MERGE_BASE_SYNC pr=${pr_number} head_sha=${head_sha} action=update_branch outcome=failed"
	return 1
}


# Freshness-update markers and the update cap (#7084, Q60: A; hardened by
# security-pass findings freshness-sync-signed-merge-review-bypass and
# merge-base-sync-cap-proceeds-on-overlap).
#
# Only merge paths call _pr_base_fresh_for_merge, so a head it updates has
# already been approved for merge. After each accepted update the helper
# waits for the commit GitHub produced, verifies it is GitHub's own two-parent
# merge of the approved head with the base tip the freshness check saw, and
# only then posts one PR comment ending in
#   <!-- ai:merge-base-sync:v1 pr=<n> from=<approved head> sync=<k> base=<base tip> merge=<update commit> -->
# The review gate (scripts/review_head_gate.sh freshness-sync) lets exactly
# that `merge` commit, with parents [from, base], skip the reviewer panel: the
# deterministic-skip-merge job only waits for CI, then merges. Any other head
# (for example a later conflict-resolver merge on top of a branch reset to the
# approved head) is reviewed normally. When the update commit cannot be
# observed or verified, no marker is posted and the synchronize run reviews
# normally (fail safe).
#
# Remaining overlap never authorizes a merge: the function always requests
# another head-bound update and returns 1, so the merge waits for CI on the
# combined tree of the current head and base. MERGE_BASE_FRESHNESS_MAX_SYNCS
# (default 2, 0-9; anything else uses 2) is now only a warning threshold:
# once that many markers exist (0: from the first update), each further
# update logs `::warning::MERGE_BASE_FRESHNESS ... action=update
# reason=max_syncs_exceeded`. Before, reaching the cap merged without
# validating the latest combined tree.
#
# `_pr_base_sync_count <pr>` sets PR_BASE_SYNC_COUNT to the number of markers
# (legacy and bound) for <pr> posted by the token's own login; returns 1
# (count unknown) when either read fails. It also sets
# PR_BASE_SYNC_FINAL_CI_COUNT to how many of them the review sweep posted
# after a failed final CI run (they carry `<!-- ai:final-ci-base-sync:v1 pr=<n> -->`
# in their text; empty when unknown), and PR_BASE_SYNC_LOGIN to the token's
# own login once the `user` read succeeded.
# `_pr_base_sync_count <pr> <head sha>` (optional 2nd arg, issue #10093) also
# sets PR_BASE_SYNC_STALE_WORKFLOW_MARKED from the same comments read (no
# extra call): `true` when a Bot or an OWNER/MEMBER/COLLABORATOR comment
# carries `<!-- ai:final-ci-stale-workflow:v1 pr=<n> head=<sha> -->`
# (scripts/review_final_ci_failed.sh; same trust rule as its failed-marker
# check) and no such comment carries that head's
# `<!-- ai:final-ci-failed:v1 pr=<n> head=<sha> -->` (already handed back),
# `false` otherwise, `""` when no valid head was given or the read failed.
# PR_BASE_SYNC_INHERITED_MARKED is set the same way for
# `<!-- ai:final-ci-inherited:v1 pr=<n> head=<sha> base_run=<id> -->`.
# Issue #12279: from the same comments read (no extra call) it also sets
# PR_BASE_SYNC_INHERITED_CHECK_COUNT, how many of the token's own valid
# ai:merge-base-sync:v1 markers carry the stall rule's tag
# `<!-- ai:inherited-check-sync:v1 pr=<n> base=<40-hex> -->`
# (scripts/orchestrate_poll_process.sh _stall_inherited_check_sync), and
# PR_BASE_SYNC_INHERITED_CHECK_TIPS, the space-separated `base=` SHAs of
# those tags; both stay empty when a read fails. They are not the
# ai:final-ci-inherited:v1 concept above (PR_BASE_SYNC_INHERITED_MARKED).
# API budget (§15): one `user` read and one paginated issue-comments read,
# only on the overlap path. On the CI-wiring update path (issue #9993),
# _pr_final_ci_wiring_note_seen read both once already for its hold marker;
# that path runs once per head, so the second read is accepted. The review
# gate's own comments read happens in another job and cannot be shared. In
# the review job (GH_PR_READ_CACHE_JOB set) the comments read goes through
# the run-local PR read cache (issue #9928; keyed with no head SHA, so it
# expires after 120 s and PR writes evict it).
_pr_base_sync_count()
{
	local pr_number="$1" sync_stale_head="${2:-}"
	local repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local sync_login sync_comments_json
	PR_BASE_SYNC_COUNT=""
	PR_BASE_SYNC_FINAL_CI_COUNT=""
	PR_BASE_SYNC_LOGIN=""
	PR_BASE_SYNC_STALE_WORKFLOW_MARKED=""
	PR_BASE_SYNC_INHERITED_MARKED=""
	PR_BASE_SYNC_INHERITED_CHECK_COUNT=""
	PR_BASE_SYNC_INHERITED_CHECK_TIPS=""
	sync_login="$(gh_retry _safe_gh_jq user 2>/dev/null | jq -r 'if type == "object" then (.login // "") else "" end' 2>/dev/null | tail -n1)"
	[[ "${sync_login}" =~ ^[A-Za-z0-9][A-Za-z0-9-]*(\[bot\])?$ ]] || return 1
	# Kept for the review sweep's base sync, which trusts only this login's
	# ai-review/head-gate status (scripts/review_final_ci_sweep.sh).
	PR_BASE_SYNC_LOGIN="${sync_login}"
	if [ -n "${GH_PR_READ_CACHE_JOB:-}" ] && type gh_pr_cached_read >/dev/null 2>&1; then
		sync_comments_json="$(gh_pr_cached_read issue_comments "${repo}" "${pr_number}" 2>/dev/null)" || return 1
	else
		sync_comments_json="$(gh_retry _safe_gh_jq --paginate --slurp "repos/${repo}/issues/${pr_number}/comments?per_page=100" 2>/dev/null)" || return 1
	fi
	PR_BASE_SYNC_COUNT="$(printf '%s' "${sync_comments_json}" | jq -r --arg login "${sync_login}" --arg pr "${pr_number}" '
		[ .[]? | if type == "array" then .[] else . end
		  | select(type == "object" and ((.user.login // "") == $login))
		  | (.body // "") | select(type == "string" and startswith("**Branch updated from `") and test("<!-- ai:merge-base-sync:v1 pr=" + $pr + " from=[0-9a-f]{40} sync=[0-9]+( base=[0-9a-f]{40} merge=[0-9a-f]{40}( inline_run=[0-9]+)?)? -->\\s*$")) ]
		| length' 2>/dev/null | tail -n1)"
	if ! [[ "${PR_BASE_SYNC_COUNT}" =~ ^[0-9]+$ ]]; then
		PR_BASE_SYNC_COUNT=""
		return 1
	fi
	# The subset the review sweep made after a failed final CI run
	# (scripts/review_final_ci_sweep.sh); same read, same trust rules.
	PR_BASE_SYNC_FINAL_CI_COUNT="$(printf '%s' "${sync_comments_json}" | jq -r --arg login "${sync_login}" --arg pr "${pr_number}" '
		[ .[]? | if type == "array" then .[] else . end
		  | select(type == "object" and ((.user.login // "") == $login))
		  | (.body // "") | select(type == "string" and startswith("**Branch updated from `") and contains("<!-- ai:final-ci-base-sync:v1 pr=" + $pr + " -->") and test("<!-- ai:merge-base-sync:v1 pr=" + $pr + " from=[0-9a-f]{40} sync=[0-9]+( base=[0-9a-f]{40} merge=[0-9a-f]{40}( inline_run=[0-9]+)?)? -->\\s*$")) ]
		| length' 2>/dev/null | tail -n1)"
	[[ "${PR_BASE_SYNC_FINAL_CI_COUNT}" =~ ^[0-9]+$ ]] || PR_BASE_SYNC_FINAL_CI_COUNT=""
	# Issue #12279: the subset the stall rule made because every failed check
	# of the head passed on the base tip; same read, same trust rules. One
	# output line: `<count> <tip> <tip> ...`.
	local sync_inherited_check_line=""
	sync_inherited_check_line="$(printf '%s' "${sync_comments_json}" | jq -r --arg login "${sync_login}" --arg pr "${pr_number}" '
		[ .[]? | if type == "array" then .[] else . end
		  | select(type == "object" and ((.user.login // "") == $login))
		  | (.body // "") | select(type == "string" and startswith("**Branch updated from `") and test("<!-- ai:merge-base-sync:v1 pr=" + $pr + " from=[0-9a-f]{40} sync=[0-9]+( base=[0-9a-f]{40} merge=[0-9a-f]{40}( inline_run=[0-9]+)?)? -->\\s*$"))
		  | (capture("<!-- ai:inherited-check-sync:v1 pr=" + $pr + " base=(?<b>[0-9a-f]{40}) -->")? | .b) ]
		| ([length | tostring] + .) | join(" ")' 2>/dev/null | tail -n1)"
	if [[ "${sync_inherited_check_line}" =~ ^[0-9]+(\ [0-9a-f]{40})*$ ]]; then
		PR_BASE_SYNC_INHERITED_CHECK_COUNT="${sync_inherited_check_line%% *}"
		if [ "${sync_inherited_check_line}" != "${PR_BASE_SYNC_INHERITED_CHECK_COUNT}" ]; then
			# shellcheck disable=SC2034  # output for callers (documented above)
			PR_BASE_SYNC_INHERITED_CHECK_TIPS="${sync_inherited_check_line#* }"
		fi
	fi
	# Stale-workflow marker for this head (issue #10093); same read.
	if [[ "${sync_stale_head}" =~ ^[0-9a-f]{40}$ ]]; then
		PR_BASE_SYNC_STALE_WORKFLOW_MARKED="$(printf '%s' "${sync_comments_json}" | jq -r \
			--arg marker "<!-- ai:final-ci-stale-workflow:v1 pr=${pr_number} head=${sync_stale_head} -->" \
			--arg failed "<!-- ai:final-ci-failed:v1 pr=${pr_number} head=${sync_stale_head} -->" '
			[ .[]? | if type == "array" then .[] else . end
			  | select(type == "object")
			  | select(((.user.type // "") == "Bot") or ((.author_association // "") | IN("OWNER", "MEMBER", "COLLABORATOR")))
			  | (.body // "") | select(type == "string") ] as $bodies
			| any($bodies[]; contains($marker)) and (any($bodies[]; contains($failed)) | not)' 2>/dev/null | tail -n1)"
		[[ "${PR_BASE_SYNC_STALE_WORKFLOW_MARKED}" =~ ^(true|false)$ ]] || PR_BASE_SYNC_STALE_WORKFLOW_MARKED="false"
		# Inherited-failure marker for this head (a final run that failed only on
		# tests the base's own red CI fails too; scripts/review_final_ci_failed.sh);
		# same read, same trust rule, and a head already handed back counts as unmarked.
		PR_BASE_SYNC_INHERITED_MARKED="$(printf '%s' "${sync_comments_json}" | jq -r \
			--arg marker "<!-- ai:final-ci-inherited:v1 pr=${pr_number} head=${sync_stale_head} " \
			--arg failed "<!-- ai:final-ci-failed:v1 pr=${pr_number} head=${sync_stale_head} -->" '
			[ .[]? | if type == "array" then .[] else . end
			  | select(type == "object")
			  | select(((.user.type // "") == "Bot") or ((.author_association // "") | IN("OWNER", "MEMBER", "COLLABORATOR")))
			  | (.body // "") | select(type == "string") ] as $bodies
			| any($bodies[]; contains($marker)) and (any($bodies[]; contains($failed)) | not)' 2>/dev/null | tail -n1)"
		[[ "${PR_BASE_SYNC_INHERITED_MARKED}" =~ ^(true|false)$ ]] || PR_BASE_SYNC_INHERITED_MARKED="false"
	fi
}

# `_pr_base_sync_observe_update_commit <pr> <from head> [<base ref>]`
# Waits for the commit an accepted update-branch produced and verifies it.
# `PUT pulls/{n}/update-branch` answers 202 with no commit SHA, so the PR is
# polled until its head differs from <from head>: up to
# MERGE_BASE_SYNC_HEAD_POLL_ATTEMPTS reads (default 5, 1-20),
# MERGE_BASE_SYNC_HEAD_POLL_SECONDS apart (default 3, 1-30); invalid values use
# the defaults. The new head must have exactly two parents, the first being
# <from head>, be committed by `web-flow` with a verified signature, and its
# second parent must equal PR_BASE_FRESHNESS_BASE_SHA exactly. When the
# compare commit list was truncated (more than 250 base commits) that tip is
# unknown and no marker is posted (base_tip_unknown, no reads): mere
# containment in the base would also accept a later web conflict-resolver
# merge [approved head, newer base tip] made by a branch writer, so the next
# run reviews in full instead. Only an exact [approved head, compared tip]
# pair, which GitHub merged without conflict, admits no editable merge.
# <base ref> is accepted for compatibility and unused.
# Sets PR_BASE_SYNC_MERGE_SHA / PR_BASE_SYNC_BASE_SHA (plus, from the read
# that saw the new head, PR_BASE_SYNC_HEAD_REF, PR_BASE_SYNC_HEAD_REPO and
# PR_BASE_SYNC_MERGEABLE = true|false|null) and returns 0 on
# success; otherwise returns 1 with PR_BASE_SYNC_OBSERVE_REASON =
# head_not_observed | base_tip_unknown | pull_read_failed |
# commit_read_failed | parents_mismatch | not_github_merge | base_mismatch.
# API budget (§15): at most MERGE_BASE_SYNC_HEAD_POLL_ATTEMPTS `pulls/{n}`
# reads and one `commits/{sha}` read, all on the accepted-update path. The earlier
# `pulls/{n}` read in _pr_base_freshness cannot be reused: the head changes
# after the PUT.
_pr_base_sync_observe_update_commit()
{
	local pr_number="$1" from_head="$2"
	local repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local observe_attempts="${MERGE_BASE_SYNC_HEAD_POLL_ATTEMPTS:-5}" observe_sleep="${MERGE_BASE_SYNC_HEAD_POLL_SECONDS:-3}"
	local observe_i observe_head="" observe_pull_ok="false" observe_commit observe_parents observe_first observe_second observe_verified observe_committer
	PR_BASE_SYNC_MERGE_SHA=""
	PR_BASE_SYNC_BASE_SHA=""
	PR_BASE_SYNC_OBSERVE_REASON=""
	PR_BASE_SYNC_HEAD_REF=""
	PR_BASE_SYNC_HEAD_REPO=""
	PR_BASE_SYNC_MERGEABLE=""
	# Merge-lease Phase 4: the same read, kept for _pr_base_sync_inline_merge.
	PR_BASE_SYNC_PULL_JSON=""
	if [[ "${observe_attempts}" =~ ^[0-9]+$ ]] && [ "${observe_attempts}" -ge 1 ] && [ "${observe_attempts}" -le 20 ]; then :; else observe_attempts=5; fi
	if [[ "${observe_sleep}" =~ ^[0-9]+$ ]] && [ "${observe_sleep}" -ge 1 ] && [ "${observe_sleep}" -le 30 ]; then :; else observe_sleep=3; fi
	if ! [[ "${from_head}" =~ ^[0-9a-f]{40}$ ]]; then
		PR_BASE_SYNC_OBSERVE_REASON="head_not_observed"
		return 1
	fi
	if ! [[ "${PR_BASE_FRESHNESS_BASE_SHA:-}" =~ ^[0-9a-f]{40}$ ]]; then
		PR_BASE_SYNC_OBSERVE_REASON="base_tip_unknown"
		return 1
	fi
	for (( observe_i = 1; observe_i <= observe_attempts; observe_i++ )); do
		sleep "${observe_sleep}"
		local observe_pull_json=""
		if observe_pull_json="$(gh_retry _safe_gh_jq "repos/${repo}/pulls/${pr_number}" 2>/dev/null)"; then
			observe_pull_ok="true"
			observe_head="$(printf '%s' "${observe_pull_json}" | jq -r 'if (type == "object") then (.head.sha // "") else "" end' 2>/dev/null | tail -n1)"
			if [[ "${observe_head}" =~ ^[0-9a-f]{40}$ ]] && [ "${observe_head}" != "${from_head}" ]; then
				# Kept for _pr_base_sync_dispatch_final_ci: the same read names the
				# head branch and whether GitHub has computed the merge ref yet.
				PR_BASE_SYNC_HEAD_REF="$(printf '%s' "${observe_pull_json}" | jq -r 'if type == "object" then (.head.ref // "") else "" end' 2>/dev/null | tail -n1)"
				PR_BASE_SYNC_HEAD_REPO="$(printf '%s' "${observe_pull_json}" | jq -r 'if type == "object" then (.head.repo.full_name // "") else "" end' 2>/dev/null | tail -n1)"
				PR_BASE_SYNC_MERGEABLE="$(printf '%s' "${observe_pull_json}" | jq -r 'if type == "object" then (.mergeable | tostring) else "null" end' 2>/dev/null | tail -n1)"
				PR_BASE_SYNC_PULL_JSON="${observe_pull_json}"
				break
			fi
		fi
		observe_head=""
	done
	if [ -z "${observe_head}" ]; then
		if [ "${observe_pull_ok}" = "true" ]; then
			PR_BASE_SYNC_OBSERVE_REASON="head_not_observed"
		else
			PR_BASE_SYNC_OBSERVE_REASON="pull_read_failed"
		fi
		return 1
	fi
	if ! observe_commit="$(gh_retry _safe_gh_jq "repos/${repo}/commits/${observe_head}" 2>/dev/null)"; then
		PR_BASE_SYNC_OBSERVE_REASON="commit_read_failed"
		return 1
	fi
	observe_parents="$(printf '%s' "${observe_commit}" | jq -r 'if type == "object" then ([.parents[]?.sha] | length) else -1 end' 2>/dev/null | tail -n1)"
	observe_first="$(printf '%s' "${observe_commit}" | jq -r 'if type == "object" then (.parents[0].sha // "") else "" end' 2>/dev/null | tail -n1)"
	observe_second="$(printf '%s' "${observe_commit}" | jq -r 'if type == "object" then (.parents[1].sha // "") else "" end' 2>/dev/null | tail -n1)"
	observe_verified="$(printf '%s' "${observe_commit}" | jq -r 'if type == "object" then ((.commit.verification.verified // false) | tostring) else "false" end' 2>/dev/null | tail -n1)"
	observe_committer="$(printf '%s' "${observe_commit}" | jq -r 'if type == "object" then (.committer.login // "") else "" end' 2>/dev/null | tail -n1)"
	if [ "${observe_parents}" != "2" ] || [ "${observe_first}" != "${from_head}" ] || ! [[ "${observe_second}" =~ ^[0-9a-f]{40}$ ]]; then
		PR_BASE_SYNC_OBSERVE_REASON="parents_mismatch"
		return 1
	fi
	if [ "${observe_verified}" != "true" ] || [ "${observe_committer}" != "web-flow" ]; then
		PR_BASE_SYNC_OBSERVE_REASON="not_github_merge"
		return 1
	fi
	if [ "${observe_second}" != "${PR_BASE_FRESHNESS_BASE_SHA}" ]; then
		PR_BASE_SYNC_OBSERVE_REASON="base_mismatch"
		return 1
	fi
	PR_BASE_SYNC_MERGE_SHA="${observe_head}"
	PR_BASE_SYNC_BASE_SHA="${observe_second}"
	return 0
}

# Post the marker for an accepted, verified update. Args: <pr> <approved head>
# <sync number> <sync max> <base sha> <merge sha>. Without a full 40-hex
# approved head, base and merge SHA no marker is posted, so the synchronize
# run reviews normally (fail safe).
_pr_base_sync_marker_post()
{
	local pr_number="$1" head_sha="$2" sync_number="$3" sync_max="$4" sync_base_sha="${5:-}" sync_merge_sha="${6:-}"
	local repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local base_label="${PR_BASE_FRESHNESS_BASE_REF:-the base branch}" sync_body sync_lead
	local overlap_label="${PR_BASE_FRESHNESS_OVERLAP:-shared paths}"
	local sync_inline_field=""
	# Merge-lease Phase 4: true only when this call posted a marker carrying
	# inline_run=<this run> (read by _pr_base_sync_inline_merge).
	PR_BASE_SYNC_INLINE_MARKED="false"
	# Keep the comment far below GitHub's 65,536-character body limit.
	[ "${#overlap_label}" -le 2000 ] || overlap_label="${overlap_label:0:2000}, ..."
	if ! [[ "${head_sha}" =~ ^[0-9a-f]{40}$ ]]; then
		echo "MERGE_BASE_SYNC_MARKER pr=${pr_number} head_sha=${head_sha:-unknown} outcome=skipped reason=short_head_sha"
		return 0
	fi
	if ! [[ "${sync_base_sha}" =~ ^[0-9a-f]{40}$ ]] || ! [[ "${sync_merge_sha}" =~ ^[0-9a-f]{40}$ ]]; then
		echo "MERGE_BASE_SYNC_MARKER pr=${pr_number} head_sha=${head_sha} outcome=skipped reason=unbound_update"
		return 0
	fi
	# PR_BASE_SYNC_MARKER_LEAD (optional): replaces the sentence that says why
	# the branch was updated; the review sweep sets it for a sync after a failed
	# final CI run. The heading and the closing marker line never change, so
	# _pr_base_sync_count and the review gate read every marker the same way.
	sync_lead="${PR_BASE_SYNC_MARKER_LEAD:-}"
	if [ -z "${sync_lead}" ]; then
		sync_lead="$(printf '`%s` gained %s commit(s) that touch files this PR also changes (%s), so CI must run on the combined tree first.' \
			"${base_label}" "${PR_BASE_FRESHNESS_BEHIND_BY:-?}" "${overlap_label}")"
	fi
	# Merge-lease Phase 4 (inline update-and-merge): a caller that merges the
	# update head in its own job (PR_BASE_SYNC_INLINE_CALLER=true, set as a
	# per-call prefix) names its run, so the pushed synchronize run's gate
	# can tell that a live job owns this head. Without the switch or the
	# caller flag the marker is byte-identical to before.
	case "$(printf '%s' "${MERGE_LEASE_INLINE_SYNC_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
		true|1|yes|on)
			if [ "${PR_BASE_SYNC_INLINE_CALLER:-}" = "true" ] && [[ "${GITHUB_RUN_ID:-}" =~ ^[1-9][0-9]{0,19}$ ]]; then
				sync_inline_field=" inline_run=${GITHUB_RUN_ID}"
			fi
			;;
	esac
	sync_body="$(printf '**Branch updated from `%s` before merging** (update %s; warning threshold %s).\n\n%s This head was already approved for merge: the next review run for update commit `%s` only waits for CI and then merges, without running the reviewers again. Any other head is reviewed normally. If the base changes these files again before the merge, the branch is updated again and the merge waits for CI on the new combined tree.\n\n<!-- ai:merge-base-sync:v1 pr=%s from=%s sync=%s base=%s merge=%s%s -->' \
		"${base_label}" "${sync_number}" "${sync_max}" "${sync_lead}" "${sync_merge_sha}" "${pr_number}" "${head_sha}" "${sync_number}" "${sync_base_sha}" "${sync_merge_sha}" "${sync_inline_field}")"
	# One attempt only: a retried POST whose first response was lost would
	# post a duplicate marker.
	if _safe_gh_jq -X POST "repos/${repo}/issues/${pr_number}/comments" -f "body=${sync_body}" >/dev/null 2>&1; then
		echo "MERGE_BASE_SYNC_MARKER pr=${pr_number} head_sha=${head_sha} sync=${sync_number} merge=${sync_merge_sha} outcome=posted"
		[ -z "${sync_inline_field}" ] || PR_BASE_SYNC_INLINE_MARKED="true"
	else
		echo "::warning::MERGE_BASE_SYNC_MARKER pr=${pr_number} head_sha=${head_sha} sync=${sync_number} outcome=failed (the synchronize run reviews normally)"
	fi
	# Issue #9928: this bare POST bypasses the gh_retry eviction hook, so drop
	# the run-local cached comments (a failed attempt may still have posted).
	if type gh_pr_cache_evict >/dev/null 2>&1; then
		gh_pr_cache_evict "${repo}" "${pr_number}" issue_comments >/dev/null 2>&1 || true
	fi
	return 0
}

# Resolution-only review marker (docs/plans/merge-lease-short-critical-section-plan.md
# Phase 3, D4). Called once from review_autofix.yml "Push all pending
# commits" after the push loop. Args: <pr> <pre-resolution head>
# (LOCAL_HEAD_SHA, the head this review run started on). When the pushed
# HEAD is exactly the resolver's [ai-merge-resolve] merge of that head with
# the base tip, and that head has a pipeline ai-review/head-gate success,
# posts one comment ending in
#   <!-- ai:merge-resolve from=<pre-resolution head> resolve=<HEAD> base=<HEAD^2> -->
# which review_head_gate.sh merge-resolve verifies on the synchronize run.
# Local checks first (no API read): CONFLICT_RESOLVED=true, the switch
# MERGE_RESOLVE_DELTA_REVIEW_ENABLED on (empty or true; false off; any other
# value warns and counts as off), exactly two parents, HEAD^1 == the
# pre-resolution head, an [ai-merge-resolve] subject. Autofix commits on
# either side of the resolution, or a push-retry merge, fail them and no
# marker is posted (the head is reviewed in full). Reads, only after the
# local checks: one `gh api user` (the GH_PAT login; no existing call in the
# step exposes it) and one `commits/<from>/statuses`. One single-attempt POST,
# the same comment path as _pr_base_sync_marker_post. Logs one
# MERGE_RESOLVE_MARKER pr= head= outcome=posted|skipped|failed reason=<token>
# line (silent when CONFLICT_RESOLVED is not true). Always returns 0.
_pr_merge_resolve_marker_post()
{
	local mr_pr="${1:-}" mr_expected="${2:-}" mr_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local mr_switch mr_head mr_first mr_second mr_subject mr_login mr_gate mr_gate_state mr_gate_creator mr_body
	[ "${CONFLICT_RESOLVED:-false}" = "true" ] || return 0
	mr_head="$(git rev-parse --verify -q HEAD 2>/dev/null || true)"
	mr_switch="$(printf '%s' "${MERGE_RESOLVE_DELTA_REVIEW_ENABLED:-true}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')"
	case "${mr_switch}" in
		''|true) ;;
		false)
			echo "MERGE_RESOLVE_MARKER pr=${mr_pr:-?} head=${mr_head:-?} outcome=skipped reason=disabled"
			return 0
			;;
		*)
			echo "::warning::MERGE_RESOLVE_DELTA_REVIEW_ENABLED has an unrecognised value; no resolution marker is posted. Use true or false."
			echo "MERGE_RESOLVE_MARKER pr=${mr_pr:-?} head=${mr_head:-?} outcome=skipped reason=disabled"
			return 0
			;;
	esac
	if ! [[ "${mr_pr}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${mr_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || ! [[ "${mr_head}" =~ ^[0-9a-f]{40}$ ]]; then
		echo "MERGE_RESOLVE_MARKER pr=${mr_pr:-?} head=${mr_head:-?} outcome=skipped reason=not_resolution"
		return 0
	fi
	mr_first="$(git rev-parse --verify -q "HEAD^1" 2>/dev/null || true)"
	mr_second="$(git rev-parse --verify -q "HEAD^2" 2>/dev/null || true)"
	mr_subject="$(git log -1 --format=%s HEAD 2>/dev/null || true)"
	if ! [[ "${mr_second}" =~ ^[0-9a-f]{40}$ ]] || git rev-parse --verify -q "HEAD^3" >/dev/null 2>&1 \
		|| [[ "${mr_subject}" != "[ai-merge-resolve]"* ]]; then
		echo "MERGE_RESOLVE_MARKER pr=${mr_pr} head=${mr_head} outcome=skipped reason=not_resolution"
		return 0
	fi
	if ! [[ "${mr_expected}" =~ ^[0-9a-f]{40}$ ]] || [ "${mr_first}" != "${mr_expected}" ]; then
		echo "MERGE_RESOLVE_MARKER pr=${mr_pr} head=${mr_head} outcome=skipped reason=parent_mismatch"
		return 0
	fi
	if ! mr_login="$(_safe_gh_jq user --jq '.login // ""' 2>/dev/null)" || [ -z "${mr_login}" ] \
		|| ! mr_gate="$(_safe_gh_jq "repos/${mr_repo}/commits/${mr_first}/statuses?per_page=100" \
			--jq '[.[] | select(.context == "ai-review/head-gate")][0] // {} | "\(.state // "none") \(.creator.login // "-")"' 2>/dev/null)"; then
		echo "MERGE_RESOLVE_MARKER pr=${mr_pr} head=${mr_head} outcome=skipped reason=read_failed"
		return 0
	fi
	read -r mr_gate_state mr_gate_creator <<< "${mr_gate:-none -}"
	if [ "${mr_gate_state}" != "success" ] \
		|| [ "$(printf '%s' "${mr_gate_creator}" | tr '[:upper:]' '[:lower:]')" != "$(printf '%s' "${mr_login}" | tr '[:upper:]' '[:lower:]')" ]; then
		echo "MERGE_RESOLVE_MARKER pr=${mr_pr} head=${mr_head} outcome=skipped reason=from_not_approved"
		return 0
	fi
	mr_body="$(printf '**Merge conflict resolved on an approved head.** Commit `%s` merges the base tip `%s` into approved head `%s`. The next review run checks only what the resolution changed (`git show --remerge-diff`); any later commit is reviewed in full.\n\n<!-- ai:merge-resolve from=%s resolve=%s base=%s -->' \
		"${mr_head}" "${mr_second}" "${mr_first}" "${mr_first}" "${mr_head}" "${mr_second}")"
	# One attempt only: a retried POST whose first response was lost would
	# post a duplicate marker.
	if _safe_gh_jq -X POST "repos/${mr_repo}/issues/${mr_pr}/comments" -f "body=${mr_body}" >/dev/null 2>&1; then
		echo "MERGE_RESOLVE_MARKER pr=${mr_pr} head=${mr_head} outcome=posted reason=verified from=${mr_first} base=${mr_second}"
	else
		echo "::warning::MERGE_RESOLVE_MARKER pr=${mr_pr} head=${mr_head} outcome=failed reason=post_failed (the synchronize run reviews in full)"
	fi
	if type gh_pr_cache_evict >/dev/null 2>&1; then
		gh_pr_cache_evict "${mr_repo}" "${mr_pr}" issue_comments >/dev/null 2>&1 || true
	fi
	return 0
}

# Final CI for a verified resolution head (merge-lease short critical section
# plan, Phase 3). Args: <repo> <pr> <head sha>. Prints `true` only when the
# approved head is still exactly the gate-verified resolution commit
# (REVIEW_REMERGE_HEAD), it has exactly two local parents, the
# ci_sync_quick.sh delta-supported probe passes (absent before Phase 2),
# MERGE_BASE_SYNC_DELTA_CI_ENABLED is on (true/1/yes/on, the
# _pr_base_sync_dispatch_final_ci parse) and `from` (head^1) passed a full
# final CI run (ci_sync_quick.sh full-ci-green). Prints `false` otherwise;
# silent `false` with no log when REVIEW_REMERGE_HEAD is empty (every other
# caller). Logs MERGE_RESOLVE_FINAL_CI pr= head= outcome=quick|full
# reason=<token> to stderr so the caller can capture the verdict.
_pr_merge_resolve_final_ci_quick()
{
	local mrq_repo="${1:-}" mrq_pr="${2:-}" mrq_head="${3:-}" mrq_from mrq_classifier mrq_probe mrq_switch
	if [ -z "${REVIEW_REMERGE_HEAD:-}" ]; then
		echo "false"
		return 0
	fi
	mrq_log()
	{
		echo "MERGE_RESOLVE_FINAL_CI pr=${mrq_pr:-?} head=${mrq_head:-?} outcome=$1 reason=$2" >&2
	}
	if ! [[ "${REVIEW_REMERGE_HEAD}" =~ ^[0-9a-f]{40}$ ]] || [ "${REVIEW_REMERGE_HEAD}" != "${mrq_head}" ]; then
		mrq_log full head_not_resolution
		echo "false"
		return 0
	fi
	mrq_from="$(git rev-parse --verify -q "${mrq_head}^1" 2>/dev/null || true)"
	if ! [[ "${mrq_from}" =~ ^[0-9a-f]{40}$ ]] || ! git rev-parse --verify -q "${mrq_head}^2" >/dev/null 2>&1 \
		|| git rev-parse --verify -q "${mrq_head}^3" >/dev/null 2>&1; then
		mrq_log full parents_unavailable
		echo "false"
		return 0
	fi
	mrq_switch="$(printf '%s' "${MERGE_BASE_SYNC_DELTA_CI_ENABLED:-true}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')"
	case "${mrq_switch}" in
		true|1|yes|on) ;;
		*)
			mrq_log full delta_ci_disabled
			echo "false"
			return 0
			;;
	esac
	mrq_classifier="${BASH_SOURCE[0]%/*}/ci_sync_quick.sh"
	mrq_probe=""
	if [ -f "${mrq_classifier}" ]; then
		mrq_probe="$(bash "${mrq_classifier}" delta-supported 2>/dev/null)" || mrq_probe=""
	fi
	if [ "${mrq_probe}" != "delta_supported" ]; then
		mrq_log full delta_unsupported
		echo "false"
		return 0
	fi
	if ! bash "${mrq_classifier}" full-ci-green "${mrq_repo}" "${mrq_pr}" "${mrq_from}" "${REVIEW_FINAL_CI_WORKFLOW:-}" >/dev/null 2>&1; then
		mrq_log full approved_head_not_full_green
		echo "false"
		return 0
	fi
	mrq_log quick merge_resolve
	echo "true"
	return 0
}

# Final CI at the moment of a verified freshness update (merge-base sync
# churn, 2026-11-17; operator decision Q3: B). Before this, the update head's
# final CI run was dispatched only when a later review run reached the
# required-checks wait, after the synchronize review (and, before the
# security-pass inheritance, a fresh audit) had waited for a runner; with
# multi-hour queues `main` usually moved again first. Now the merge path that
# made the update dispatches the run right away, so the review run that
# follows finds it in flight (`_pr_ensure_final_ci` outcome=exists) instead of
# starting it.
#
#   _pr_base_sync_dispatch_final_ci <pr> <approved head> <update head>
#
# No-op unless REVIEW_FINAL_CI_WORKFLOW is set and MERGE_BASE_SYNC_FINAL_CI_ENABLED
# (default true; true/1/yes/on) is on. Requires the observe step's read to
# name a same-repository head branch, and GitHub to have computed the merge
# ref for the update head (`mergeable` true): ci.yml tests refs/pull/<n>/merge,
# so a dispatch before that could test the previous head. The observe read
# counts as the first check; up to MERGE_BASE_SYNC_MERGE_REF_POLL_ATTEMPTS more
# `pulls/{n}` reads (default 3, 0-10), MERGE_BASE_SYNC_HEAD_POLL_SECONDS apart.
# Anything unmet logs and returns: the required-checks wait still dispatches
# the run later, as before.
# Sync-quick: with MERGE_BASE_SYNC_QUICK_CI_ENABLED (default true) on, when every
# overlap path is a CI-wiring file (scripts/ci_sync_quick.sh classify) and the
# approved head passed a full final CI run (ci_sync_quick.sh full-ci-green, one
# runs read), the dispatch passes sync_quick=true; ci.yml's tests-sync-quick
# re-checks both conditions.
# Delta (merge-lease short critical section, Phase 2, D1): when the classifier
# says `other`, MERGE_BASE_SYNC_DELTA_CI_ENABLED (default true; true/1/yes/on)
# is on, `ci_sync_quick.sh delta-supported` prints delta_supported and the
# approved head passed a full final CI run (the same full-ci-green read), the
# dispatch also passes sync_quick=true (reason delta_overlap); tests-sync-quick
# then runs the delta suite. A failed check logs overlap_other or
# approved_head_not_full_green and dispatches the full suite.
# Pre-dispatch count (issue #10317, change 3): once the delta arm would pass
# sync_quick=true, `ci_sync_quick.sh delta-count` (the same selector and cap
# functions verify uses) counts the selection for the overlap paths in the
# current checkout, bounded by `timeout 120` when available. Only a line
# `CI_SYNC_QUICK mode=delta_count outcome=ok selected=<n> cap=<c>` with n > c
# switches to the full suite at once (reason delta_selection_too_large,
# sync_quick=false), instead of a quick run that would fail its verify step.
# Anything else (an older script without delta-count, no repository root,
# a selector failure, a timeout) dispatches the quick run as before, and the
# tests-sync-quick verify step stays the authority.
# API budget (§15): the merge-ref reads above, at most one runs read for the
# sync-quick check (wiring or delta arm, never both), then _pr_ensure_final_ci's
# own runs read, PR-files read and dispatch. The delta count makes no GitHub
# call. Always returns 0.
# Log: `MERGE_BASE_SYNC_FINAL_CI pr=<n> head=<sha> outcome=<word> reason=<token> sync_quick=true|false`.
_pr_base_sync_dispatch_final_ci()
{
	local pr_number="$1" sync_from_head="$2" sync_update_head="$3"
	local repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local sync_ci_attempts="${MERGE_BASE_SYNC_MERGE_REF_POLL_ATTEMPTS:-3}" sync_ci_sleep="${MERGE_BASE_SYNC_HEAD_POLL_SECONDS:-3}"
	local sync_ci_i sync_ci_pull sync_ci_pull_head sync_ci_quick="false" sync_ci_verdict="" sync_ci_classifier sync_ci_reason="full_suite"
	local sync_ci_delta_switch sync_ci_delta_probe="" sync_ci_delta_count=""
	local sync_ci_count_dir="." sync_ci_count_script="" sync_ci_count_candidate="" sync_ci_count_top=""
	# Merge-lease Phase 4: whether this call dispatched (or found) a quick
	# final-CI run for the update head; read by _pr_base_sync_inline_merge.
	PR_BASE_SYNC_CI_QUICK="false"
	PR_BASE_SYNC_CI_OUTCOME=""
	sync_ci_log()
	{
		echo "MERGE_BASE_SYNC_FINAL_CI pr=${pr_number:-?} head=${sync_update_head:-?} outcome=$1 reason=$2 sync_quick=${sync_ci_quick}"
	}
	case "$(printf '%s' "${MERGE_BASE_SYNC_FINAL_CI_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
		true|1|yes|on) ;;
		*) sync_ci_log skipped disabled; return 0 ;;
	esac
	if [ -z "${REVIEW_FINAL_CI_WORKFLOW:-}" ]; then
		sync_ci_log skipped workflow_unset
		return 0
	fi
	if ! [[ "${sync_from_head}" =~ ^[0-9a-f]{40}$ ]] || ! [[ "${sync_update_head}" =~ ^[0-9a-f]{40}$ ]] \
		|| ! [[ "${repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
		sync_ci_log skipped invalid_input
		return 0
	fi
	if [ "${PR_BASE_SYNC_HEAD_REPO:-}" != "${repo}" ] || ! [[ "${PR_BASE_SYNC_HEAD_REF:-}" =~ ^[A-Za-z0-9._/-]+$ ]] \
		|| [[ "${PR_BASE_SYNC_HEAD_REF}" == *..* ]] || [[ "${PR_BASE_SYNC_HEAD_REF}" == -* ]]; then
		sync_ci_log skipped head_branch_unusable
		return 0
	fi
	if [[ "${sync_ci_attempts}" =~ ^[0-9]+$ ]] && [ "${#sync_ci_attempts}" -le 2 ] && [ "$((10#${sync_ci_attempts}))" -le 10 ]; then
		sync_ci_attempts="$((10#${sync_ci_attempts}))"
	else
		sync_ci_attempts=3
	fi
	if [[ "${sync_ci_sleep}" =~ ^[0-9]+$ ]] && [ "${#sync_ci_sleep}" -le 2 ] && [ "$((10#${sync_ci_sleep}))" -ge 1 ] && [ "$((10#${sync_ci_sleep}))" -le 30 ]; then
		sync_ci_sleep="$((10#${sync_ci_sleep}))"
	else
		sync_ci_sleep=3
	fi
	sync_ci_i=0
	while [ "${PR_BASE_SYNC_MERGEABLE:-null}" = "null" ] && [ "${sync_ci_i}" -lt "${sync_ci_attempts}" ]; do
		sync_ci_i=$((sync_ci_i + 1))
		sleep "${sync_ci_sleep}"
		sync_ci_pull="$(gh_retry _safe_gh_jq "repos/${repo}/pulls/${pr_number}" 2>/dev/null || echo "")"
		sync_ci_pull_head="$(printf '%s' "${sync_ci_pull}" | jq -r 'if type == "object" then (.head.sha // "") else "" end' 2>/dev/null | tail -n1)"
		# A failed or unreadable read is not a head move: keep polling.
		[ -n "${sync_ci_pull_head}" ] || continue
		if [ "${sync_ci_pull_head}" != "${sync_update_head}" ]; then
			sync_ci_log skipped head_moved
			return 0
		fi
		PR_BASE_SYNC_MERGEABLE="$(printf '%s' "${sync_ci_pull}" | jq -r 'if type == "object" then (.mergeable | tostring) else "null" end' 2>/dev/null | tail -n1)"
	done
	if [ "${PR_BASE_SYNC_MERGEABLE:-null}" != "true" ]; then
		sync_ci_log skipped "merge_ref_${PR_BASE_SYNC_MERGEABLE:-null}"
		return 0
	fi
	case "$(printf '%s' "${MERGE_BASE_SYNC_QUICK_CI_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
		true|1|yes|on)
			sync_ci_classifier="${BASH_SOURCE[0]%/*}/ci_sync_quick.sh"
			if [ "${PR_BASE_FRESHNESS_LAST_REASON:-}" = "test_reads_changed_file" ] && [ -n "${PR_BASE_FRESHNESS_OVERLAP:-}" ]; then
				# Issue #12385: the overlap is a test on one side naming a file
				# the other side changed, not a shared path. ci_sync_quick.sh
				# recomputes the overlap as a path intersection (empty here), so
				# a quick or delta run would never run that test: send the full
				# suite. A real match always sets the overlap; a stale reason
				# with an empty overlap (the wiring caller shadows it to "")
				# falls through and logs the default reason.
				sync_ci_reason="test_reads_changed_file"
			elif [ -f "${sync_ci_classifier}" ] && [ -n "${PR_BASE_FRESHNESS_OVERLAP:-}" ]; then
				sync_ci_verdict="$(printf '%s' "${PR_BASE_FRESHNESS_OVERLAP}" | tr ',' '\n' | bash "${sync_ci_classifier}" classify 2>/dev/null)"
				# reason= stays one token: the classifier's `other <path>` is logged as overlap_other.
				if [ "${sync_ci_verdict}" != "ci_wiring_only" ]; then
					sync_ci_reason="overlap_other"
					sync_ci_delta_switch="$(printf '%s' "${MERGE_BASE_SYNC_DELTA_CI_ENABLED:-true}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')"
					case "${sync_ci_delta_switch}" in
						true|1|yes|on)
							# Probe first: an older ci_sync_quick.sh has no delta mode.
							sync_ci_delta_probe="$(bash "${sync_ci_classifier}" delta-supported 2>/dev/null)" || sync_ci_delta_probe=""
							if [ "${sync_ci_delta_probe}" = "delta_supported" ]; then
								if bash "${sync_ci_classifier}" full-ci-green "${repo}" "${pr_number}" "${sync_from_head}" "${REVIEW_FINAL_CI_WORKFLOW:-}"; then
									sync_ci_quick="true"
									sync_ci_reason="delta_overlap"
									# Issue #10317: count before dispatching (see above).
									# Issue #10401: the count needs a git work-tree root;
									# deterministic-skip-merge runs at a workspace with no work
									# tree, so it uses the PR-head checkout of its security pass
									# (DET_SKIP_SECURITY_PASS_CHECKOUT, same default as the inline
									# sync pass). The script path is made absolute first because
									# that job sources this library by a relative path. When the
									# current directory is already a work-tree root it is kept;
									# when neither is, the count logs no_repo_root as before.
									sync_ci_count_script="${sync_ci_classifier}"
									sync_ci_count_dir="."
									sync_ci_count_top="$(cd -- "${sync_ci_classifier%/*}" 2>/dev/null && pwd -P)" || sync_ci_count_top=""
									if [ -n "${sync_ci_count_top}" ] && [ -f "${sync_ci_count_top}/ci_sync_quick.sh" ]; then
										sync_ci_count_script="${sync_ci_count_top}/ci_sync_quick.sh"
										sync_ci_count_top="$(git rev-parse --show-toplevel 2>/dev/null)" || sync_ci_count_top=""
										[ -z "${sync_ci_count_top}" ] || sync_ci_count_top="$(cd -- "${sync_ci_count_top}" 2>/dev/null && pwd -P)" || sync_ci_count_top=""
										if [ -z "${sync_ci_count_top}" ] || [ "${sync_ci_count_top}" != "$(pwd -P 2>/dev/null)" ]; then
											# Second candidate: the credential-free PR-head checkout that
											# deterministic-skip-merge makes when the security pass is off
											# (review_autofix.yml "Checkout PR head for delta count").
											for sync_ci_count_candidate in "${DET_SKIP_SECURITY_PASS_CHECKOUT:-${GITHUB_WORKSPACE:-.}/.codex-skip-pr-head}" "${GITHUB_WORKSPACE:-.}/.codex-skip-count-head"; do
												[ -d "${sync_ci_count_candidate}" ] && [ ! -L "${sync_ci_count_candidate}" ] || continue
												sync_ci_count_candidate="$(cd -- "${sync_ci_count_candidate}" 2>/dev/null && pwd -P)" || sync_ci_count_candidate=""
												sync_ci_count_top=""
												if [ -n "${sync_ci_count_candidate}" ]; then
													sync_ci_count_top="$(git -C "${sync_ci_count_candidate}" rev-parse --show-toplevel 2>/dev/null)" || sync_ci_count_top=""
													[ -z "${sync_ci_count_top}" ] || sync_ci_count_top="$(cd -- "${sync_ci_count_top}" 2>/dev/null && pwd -P)" || sync_ci_count_top=""
												fi
												if [ -n "${sync_ci_count_top}" ] && [ "${sync_ci_count_top}" = "${sync_ci_count_candidate}" ]; then
													sync_ci_count_dir="${sync_ci_count_candidate}"
													break
												fi
											done
										fi
									fi
									if command -v timeout >/dev/null 2>&1; then
										sync_ci_delta_count="$(printf '%s' "${PR_BASE_FRESHNESS_OVERLAP}" | tr ',' '\n' | ( cd -- "${sync_ci_count_dir}" && timeout 120 bash "${sync_ci_count_script}" delta-count ) 2>/dev/null)" || true
									else
										sync_ci_delta_count="$(printf '%s' "${PR_BASE_FRESHNESS_OVERLAP}" | tr ',' '\n' | ( cd -- "${sync_ci_count_dir}" && bash "${sync_ci_count_script}" delta-count ) 2>/dev/null)" || true
									fi
									sync_ci_delta_count="$(printf '%s\n' "${sync_ci_delta_count}" | grep -E '^CI_SYNC_QUICK mode=delta_count ' | tail -n1)" || sync_ci_delta_count=""
									if [ -n "${sync_ci_delta_count}" ]; then
										echo "${sync_ci_delta_count}"
									else
										# Older script, a timeout or a crash: keep the quick run, but say so.
										echo "CI_SYNC_QUICK mode=delta_count outcome=fail reason=no_output"
									fi
									if [[ "${sync_ci_delta_count}" =~ ^CI_SYNC_QUICK\ mode=delta_count\ outcome=ok\ selected=([0-9]{1,6})\ cap=([0-9]{1,3})$ ]] \
										&& [ "$((10#${BASH_REMATCH[1]}))" -gt "$((10#${BASH_REMATCH[2]}))" ]; then
										sync_ci_quick="false"
										sync_ci_reason="delta_selection_too_large"
									fi
								else
									sync_ci_reason="approved_head_not_full_green"
								fi
							fi
							;;
					esac
				elif bash "${sync_ci_classifier}" full-ci-green "${repo}" "${pr_number}" "${sync_from_head}" "${REVIEW_FINAL_CI_WORKFLOW:-}"; then
					sync_ci_quick="true"
					sync_ci_reason="ci_wiring_only"
				else
					sync_ci_reason="approved_head_not_full_green"
				fi
			fi
			;;
	esac
	# PR_FINAL_CI_WIRING_SKIP: the update head was just verified as GitHub's
	# merge with the base tip, so its wiring is current (issue #9993).
	PR_FINAL_CI_WIRING_SKIP=true PR_FINAL_CI_SYNC_QUICK="${sync_ci_quick}" \
		_pr_ensure_final_ci "${repo}" "${pr_number}" "${sync_update_head}" "${PR_BASE_SYNC_HEAD_REF}" || true
	PR_BASE_SYNC_CI_QUICK="${sync_ci_quick}"
	PR_BASE_SYNC_CI_OUTCOME="${PR_FINAL_CI_OUTCOME:-}"
	sync_ci_log "${PR_FINAL_CI_OUTCOME:-unknown}" "${sync_ci_reason}"
	return 0
}

_pr_base_fresh_for_merge()
{
	local pr_number="$1"
	local head_sha="${2:-}"
	local base_ref="${3:-}"
	# Merge-lease Phase 4: clear the side channels _pr_base_sync_inline_merge
	# reads, so a value from an earlier call in this shell is never taken
	# for an update made by this call.
	PR_BASE_SYNC_INLINE_MARKED="false"
	PR_BASE_SYNC_CI_QUICK="false"
	PR_BASE_SYNC_CI_OUTCOME=""
	PR_BASE_SYNC_MERGE_SHA=""
	PR_BASE_SYNC_INLINE_HEAD=""
	# Issue #11087: accepted|failed when the overlap branch below requested
	# a branch update in this call (empty otherwise). Read only by
	# _merge_lease_deadlock_kick, so it never asks for a second update.
	PR_BASE_FRESH_UPDATE_OUTCOME=""
	# Run in this shell (no command substitution) so the side-channel
	# variables survive for the log line and the update call.
	# Issue #12869: a caller that sets PR_BASE_FRESHNESS_UNKNOWN_RETRY_DELAYS
	# waits and reads again after an `unknown` outcome from a failed read
	# (compare_failed, pr_files_failed, unresolved_head_or_base). Every other
	# outcome leaves the loop at once. The release-gate hold, the lease gate
	# and the branch update below run only after the last read.
	local freshness_retry_text="" freshness_retry_index=0 freshness_retry_total freshness_retry_delay
	local -a freshness_retry_list=()
	freshness_retry_text="$(_pr_base_freshness_unknown_retry_delays)"
	[ -z "${freshness_retry_text}" ] || IFS=' ' read -r -a freshness_retry_list <<<"${freshness_retry_text}"
	freshness_retry_total=$(( ${#freshness_retry_list[@]} + 1 ))
	# Function-local (dynamic scope reaches _pr_base_freshness), so it
	# never leaks to or overwrites a value in the calling shell.
	local PR_BASE_FRESHNESS_READ_ATTEMPT=1
	_pr_base_freshness "${pr_number}" "${head_sha}" "${base_ref}" >/dev/null
	while [ "${PR_BASE_FRESHNESS_OUTCOME:-}" = "unknown" ] && [ "${freshness_retry_index}" -lt "${#freshness_retry_list[@]}" ]; do
		case "${PR_BASE_FRESHNESS_LAST_REASON:-}" in
			compare_failed|pr_files_failed|unresolved_head_or_base) ;;
			*) break ;;
		esac
		freshness_retry_delay="${freshness_retry_list[${freshness_retry_index}]}"
		freshness_retry_index=$(( freshness_retry_index + 1 ))
		echo "  [base-freshness] PR #${pr_number}: could not verify the base (${PR_BASE_FRESHNESS_LAST_REASON}); checking again in ${freshness_retry_delay}s (attempt $(( freshness_retry_index + 1 )) of ${freshness_retry_total})."
		sleep "${freshness_retry_delay}" || true
		PR_BASE_FRESHNESS_READ_ATTEMPT=$(( freshness_retry_index + 1 ))
		_pr_base_freshness "${pr_number}" "${head_sha}" "${base_ref}" >/dev/null
	done
	# Release-gate merge hold (issue #10344): before any branch update or
	# lease call, so a held PR gets neither while the gate runs.
	if _pr_release_gate_merge_hold "${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" "${pr_number}" \
		"${PR_BASE_FRESHNESS_HEAD_SHA:-${head_sha:-}}" "${base_ref:-${PR_BASE_FRESHNESS_BASE_REF:-}}"; then
		PR_BASE_FRESHNESS_OUTCOME="release_gate_hold"
		PR_BASE_FRESHNESS_LAST_REASON="release_gate_active"
		echo "MERGE_BASE_FRESHNESS pr=${pr_number} head_sha=${PR_BASE_FRESHNESS_HEAD_SHA:-${head_sha:-unknown}} base=${base_ref:-${PR_BASE_FRESHNESS_BASE_REF:-unknown}} outcome=release_gate_hold reason=release_gate_active action=defer"
		echo "  [release-gate] PR #${pr_number}: a release-mode test-and-mark-stable.yml run for ${base_ref:-${PR_BASE_FRESHNESS_BASE_REF:-the base}} is in flight; deferring the merge until it ends."
		return 1
	fi
	case "${PR_BASE_FRESHNESS_OUTCOME:-unknown}" in
		overlap)
			echo "MERGE_BASE_FRESHNESS pr=${pr_number} head_sha=${PR_BASE_FRESHNESS_HEAD_SHA:-unknown} base=${base_ref:-unknown} outcome=overlap reason=${PR_BASE_FRESHNESS_LAST_REASON} behind_by=${PR_BASE_FRESHNESS_BEHIND_BY:--} overlap=${PR_BASE_FRESHNESS_OVERLAP:--} soft_overlap=${PR_BASE_FRESHNESS_SOFT_OVERLAP:--}"
			# Merge lease: only the lease holder for this base updates its
			# branch. Any other PR waits without updating, so N approved PRs
			# no longer each spend a CI run on a combined tree the next merge
			# makes stale. A lease that cannot be read fails open (as before).
			# Issue #10317: ready_first makes a fresh acquire wait for a green
			# full final CI on this head first (_merge_lease_direct_ready).
			if ! _merge_lease_gate "${pr_number}" "${base_ref:-${PR_BASE_FRESHNESS_BASE_REF:-}}" "${PR_BASE_FRESHNESS_HEAD_SHA:-}" update ready_first; then
				PR_BASE_FRESHNESS_OUTCOME="lease_wait"
				PR_BASE_FRESHNESS_LAST_REASON="merge_lease_${MERGE_LEASE_REASON:-held}"
				if [ "${MERGE_LEASE_REASON:-}" = "source_issue_not_planned" ]; then
					# Issue #10241 (G4): the gate unlabelled an orphan; no grant will come.
					echo "  [merge-lease] PR #${pr_number}: its ai/issue-<n> source issue is closed as not planned, so the merge lease for ${base_ref:-${PR_BASE_FRESHNESS_BASE_REF:-the base}} is not granted to it; not updating the branch."
				else
					if [ "${MERGE_LEASE_REASON:-}" = "claude_live_copy_hold" ] && [ "${CLAUDE_LIVE_COPY_HOLD_REASON:-}" = "review_mirror_commit" ]; then
						# Issue #11344: the copies already match; a person releases the head.
						echo "  [merge-lease] PR #${pr_number}: the review loop mirrored .claude/ live copies on ${PR_BASE_FRESHNESS_HEAD_SHA:-this head}; not taking the merge lease. A maintainer must approve this head or comment /release-claude-live <sha12> (the poll tick posts the paths and sets ai:needs-human)."
					elif [ "${MERGE_LEASE_REASON:-}" = "claude_live_copy_hold" ]; then
						# Issue #10612.
						echo "  [merge-lease] PR #${pr_number}: it changes workflow-templates/.claude/ files but leaves their .claude/ live copies different on ${PR_BASE_FRESHNESS_HEAD_SHA:-this head}; not taking the merge lease. Copy each template to its live copy on this branch (the poll tick posts the paths and sets ai:needs-human)."
					elif [ "${MERGE_LEASE_REASON:-}" = "claude_live_copy_unknown" ]; then
						echo "  [merge-lease] PR #${pr_number}: the .claude live-copy check could not run (${CLAUDE_LIVE_COPY_HOLD_REASON:-unknown}); not taking the merge lease this time. The next run checks again."
					elif [ "${MERGE_LEASE_REASON:-}" = "final_ci_pending" ]; then
						echo "  [merge-lease] PR #${pr_number}: waiting for its final CI on ${PR_BASE_FRESHNESS_HEAD_SHA:-this head} before taking the merge lease for ${base_ref:-${PR_BASE_FRESHNESS_BASE_REF:-the base}}; not updating the branch. This PR is labelled ${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait} and is re-dispatched when the lease is granted to it."
					else
						echo "  [merge-lease] PR #${pr_number}: the merge lease for ${base_ref:-${PR_BASE_FRESHNESS_BASE_REF:-the base}} is held by or queued for PR #${MERGE_LEASE_BLOCKER:-?}; not updating the branch. This PR is labelled ${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait} and is re-dispatched when the lease is granted to it."
					fi
				fi
				return 1
			fi
			local sync_max="${MERGE_BASE_FRESHNESS_MAX_SYNCS:-2}" sync_done=""
			[[ "${sync_max}" =~ ^[0-9]$ ]] || sync_max=2
			if [ "${sync_max}" -eq 0 ]; then
				sync_done=0
			elif _pr_base_sync_count "${pr_number}"; then
				sync_done="${PR_BASE_SYNC_COUNT}"
			fi
			# Remaining overlap never authorizes a merge: past the threshold the
			# branch is still updated, so the merge waits for CI on a commit
			# bound to the current head and base.
			if [ -n "${sync_done}" ] && [ "${sync_done}" -ge "${sync_max}" ]; then
				echo "::warning::MERGE_BASE_FRESHNESS pr=${pr_number} head_sha=${PR_BASE_FRESHNESS_HEAD_SHA:-unknown} outcome=overlap action=update reason=max_syncs_exceeded syncs=${sync_done} max=${sync_max}"
			fi
			echo "  [base-freshness] PR #${pr_number}: the base gained ${PR_BASE_FRESHNESS_BEHIND_BY:-?} commit(s) touching ${PR_BASE_FRESHNESS_OVERLAP:-shared paths}; updating the branch so CI runs on the combined tree before merging (update $(( ${sync_done:-0} + 1 )), warning threshold ${sync_max})."
			PR_BASE_FRESH_UPDATE_OUTCOME="failed"
			if _pr_base_sync_for_fresh_ci "${pr_number}" "${PR_BASE_FRESHNESS_HEAD_SHA}"; then
				PR_BASE_FRESH_UPDATE_OUTCOME="accepted"
				if _pr_base_sync_observe_update_commit "${pr_number}" "${PR_BASE_FRESHNESS_HEAD_SHA}" "${base_ref:-${PR_BASE_FRESHNESS_BASE_REF:-}}"; then
					_pr_base_sync_marker_post "${pr_number}" "${PR_BASE_FRESHNESS_HEAD_SHA}" "$(( ${sync_done:-0} + 1 ))" "${sync_max}" "${PR_BASE_SYNC_BASE_SHA}" "${PR_BASE_SYNC_MERGE_SHA}"
					_pr_base_sync_dispatch_final_ci "${pr_number}" "${PR_BASE_FRESHNESS_HEAD_SHA}" "${PR_BASE_SYNC_MERGE_SHA}"
				else
					echo "MERGE_BASE_SYNC_MARKER pr=${pr_number} head_sha=${PR_BASE_FRESHNESS_HEAD_SHA:-unknown} outcome=skipped reason=${PR_BASE_SYNC_OBSERVE_REASON:-head_not_observed}"
				fi
			fi
			return 1
			;;
		unknown)
			# Fail closed: no verified overlap, so no branch update either.
			echo "::warning::MERGE_BASE_FRESHNESS pr=${pr_number} head_sha=${PR_BASE_FRESHNESS_HEAD_SHA:-${head_sha:-unknown}} base=${base_ref:-unknown} outcome=unknown reason=${PR_BASE_FRESHNESS_LAST_REASON} action=defer"
			echo "  [base-freshness] PR #${pr_number}: could not verify the base against this PR's files (${PR_BASE_FRESHNESS_LAST_REASON}); deferring the merge to the next round."
			return 1
			;;
		*)
			# fresh / clean: no update is needed, but a merge that touches the
			# lease holder's files would make the holder's combined-tree CI run
			# stale, so it waits for the holder (Q3: A). disabled skips the lease.
			if [ "${PR_BASE_FRESHNESS_OUTCOME}" != "disabled" ] \
				&& ! _merge_lease_gate "${pr_number}" "${base_ref:-${PR_BASE_FRESHNESS_BASE_REF:-}}" "${PR_BASE_FRESHNESS_HEAD_SHA:-${head_sha:-}}" merge; then
				echo "MERGE_BASE_FRESHNESS pr=${pr_number} head_sha=${PR_BASE_FRESHNESS_HEAD_SHA:-${head_sha:-unknown}} base=${base_ref:-unknown} outcome=${PR_BASE_FRESHNESS_OUTCOME} reason=${PR_BASE_FRESHNESS_LAST_REASON} behind_by=${PR_BASE_FRESHNESS_BEHIND_BY:--} action=lease_wait soft_overlap=${PR_BASE_FRESHNESS_SOFT_OVERLAP:--}"
				PR_BASE_FRESHNESS_OUTCOME="lease_wait"
				PR_BASE_FRESHNESS_LAST_REASON="merge_lease_${MERGE_LEASE_REASON:-held}"
				# Phase 5: a PR that is itself a live holder waits unlabelled on an
				# earlier holder (_merge_lease_gate_multi); the review sweep retries it.
				if [ "${MERGE_LEASE_REASON:-}" = "holder_shares_paths" ] && declare -F _merge_lease_holder_row >/dev/null 2>&1 \
					&& [ -n "$(_merge_lease_holder_row "${pr_number}")" ]; then
					echo "  [merge-lease] PR #${pr_number}: this PR holds the merge lease but now changes a file that earlier holder PR #${MERGE_LEASE_BLOCKER:-?} changes; merging now would make its CI run stale. No wait label is added; the review sweep retries this PR."
				elif [ "${MERGE_LEASE_REASON:-}" = "claude_live_copy_hold" ] && [ "${CLAUDE_LIVE_COPY_HOLD_REASON:-}" = "review_mirror_commit" ]; then
					# Issue #11344: the copies already match; a person releases the head.
					echo "  [merge-lease] PR #${pr_number}: the review loop mirrored .claude/ live copies on ${PR_BASE_FRESHNESS_HEAD_SHA:-${head_sha:-this head}}; not merging; a merge lease slot it held is given back unless the release is skipped (a MERGE_LEASE outcome=released line confirms it). A maintainer must approve this head or comment /release-claude-live <sha12> (the poll tick posts the paths and sets ai:needs-human)."
				elif [ "${MERGE_LEASE_REASON:-}" = "claude_live_copy_hold" ]; then
					# Issue #10888: no other PR holds the lease in this case.
					echo "  [merge-lease] PR #${pr_number}: it changes workflow-templates/.claude/ files but leaves their .claude/ live copies different on ${PR_BASE_FRESHNESS_HEAD_SHA:-${head_sha:-this head}}; not merging; a merge lease slot it held is given back unless the release is skipped (a MERGE_LEASE outcome=released line confirms it). Copy each template to its live copy on this branch (the poll tick posts the paths and sets ai:needs-human)."
				elif [ "${MERGE_LEASE_REASON:-}" = "claude_live_copy_unknown" ]; then
					echo "  [merge-lease] PR #${pr_number}: the .claude live-copy check could not run (${CLAUDE_LIVE_COPY_HOLD_REASON:-unknown}); not merging this time; a merge lease slot it held is given back unless the release is skipped (a MERGE_LEASE outcome=released line confirms it). Waiting under ${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}; the merge-train tick checks again."
				else
					echo "  [merge-lease] PR #${pr_number}: PR #${MERGE_LEASE_BLOCKER:-?} holds the merge lease and changes a file this PR changes; merging now would make its CI run stale. Waiting under ${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}."
				fi
				return 1
			fi
			echo "MERGE_BASE_FRESHNESS pr=${pr_number} head_sha=${PR_BASE_FRESHNESS_HEAD_SHA:-${head_sha:-unknown}} base=${base_ref:-unknown} outcome=${PR_BASE_FRESHNESS_OUTCOME} reason=${PR_BASE_FRESHNESS_LAST_REASON} behind_by=${PR_BASE_FRESHNESS_BEHIND_BY:--} action=proceed soft_overlap=${PR_BASE_FRESHNESS_SOFT_OVERLAP:--}"
			return 0
			;;
	esac
}

# ---------------------------------------------------------------------------
# Inline update-and-merge (docs/plans/merge-lease-short-critical-section-plan.md
# Phase 4). When _pr_base_fresh_for_merge updated a lease holder's branch in
# this job, the job that made the update merges it instead of ending with
# "updated, waiting" and leaving the merge to the pushed synchronize run.
#
#   _pr_base_sync_inline_merge <repo> <pr> <approved head> <update head> <base ref>
#
# Callers (review_autofix.yml deterministic-skip-merge, review_enable_auto_merge.sh,
# review_rb_judge.sh) run it right after `PR_BASE_SYNC_INLINE_CALLER=true
# _pr_base_fresh_for_merge` returned 1, and continue to their existing merge
# call (with its --match-head-commit) on 0, using PR_BASE_SYNC_INLINE_HEAD as
# the head. The poller and review_merge_train.sh never call it: they keep the
# update-and-return behaviour (no 45-minute wait in the poller).
# Precondition (silent return 1, no log, no dispatch, exactly today's
# result): MERGE_LEASE_INLINE_SYNC_ENABLED is on (default true) and this
# call's marker carried inline_run=<this run> (PR_BASE_SYNC_INLINE_MARKED).
# Then, each failure returns 1 ("updated, waiting"):
#   invalid_input     the side channels do not describe this update;
#   not_quick         no quick final-CI run was dispatched for the update head;
#   1 freshness_sync  review_head_gate.sh freshness-sync must give the skip
#                     verdict on the update head (one `user` read, one
#                     paginated comments read, plus the verifier's own reads);
#   2 head_gate_status ai-review/head-gate success on the update head through
#                     review_head_gate_post_status (the freshness_sync skip's text);
#   3 security_pass   when the single-issue security pass applies (the gate's
#                     predicate), review_autofix_step_deterministic_skip_security_pass.sh
#                     runs on a detached worktree of the update head and must
#                     write hold=false (AUTOFIX_SKIP_RUNS_SECURITY_PASS=true and
#                     the .codex-skip-pr-head checkout are required; no PR code runs);
#   4 required_checks _pr_wait_for_required_checks on the update head
#                     (AUTO_MERGE_CHECKS_WAIT_MINUTES);
#   5 ok              the head-gate success is posted again (a pushed run's early
#                     `pending` may have replaced it), PR_BASE_SYNC_INLINE_HEAD is
#                     set to the update head and 0 is returned. A failed post
#                     (here or in step 2) is reason=head_gate_status. An empty
#                     DEFAULT_BRANCH with the pass switch on counts as "pass
#                     required" (fail closed); the codex-agent callers have no
#                     .codex-skip-pr-head checkout, so there it hands off.
# Every failure after the precondition dispatches the PR's review once
# (_mt_dispatch_review's call), so a head the marker names as owned by this
# run is never left without an owner; the dispatched run is workflow_dispatch,
# which the gate's owner skip never applies to. An exhausted security pass
# already dispatched the review itself (dispatch=by_security_pass).
# Log (one line once the precondition holds):
#   MERGE_BASE_FRESHNESS pr=<n> outcome=inline_merge reason=<ok|token> head=<sha> dispatch=<none|dispatched|dispatch_failed|by_security_pass>
# Rollback: MERGE_LEASE_INLINE_SYNC_ENABLED=false (no marker field, no call).
_pr_base_sync_inline_enabled()
{
	case "$(printf '%s' "${MERGE_LEASE_INLINE_SYNC_ENABLED:-true}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')" in
		true|1|yes|on) return 0 ;;
	esac
	return 1
}

# _pr_base_sync_inline_handoff <repo> <pr>: the _mt_dispatch_review call
# (scripts/review_merge_train.sh). Prints dispatched or dispatch_failed.
_pr_base_sync_inline_handoff()
{
	local handoff_repo="$1" handoff_pr="$2" handoff_wf
	local -a handoff_workflows=()
	if ! [[ "${handoff_pr}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${handoff_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
		echo "dispatch_failed"
		return 0
	fi
	IFS=$' \t\n' read -r -d '' -a handoff_workflows \
		<<< "${MERGE_TRAIN_DISPATCH_WORKFLOWS:-ai-review.yml internal-review.yml review_autofix.yml}" || true
	for handoff_wf in "${handoff_workflows[@]}"; do
		if gh_retry gh workflow run "${handoff_wf}" --repo "${handoff_repo}" \
			-f pr_number="${handoff_pr}" -f allow_workflow_edits="${MERGE_TRAIN_ALLOW_WORKFLOW_EDITS:-true}" >/dev/null 2>&1; then
			echo "dispatched"
			return 0
		fi
	done
	echo "dispatch_failed"
	return 0
}

# _pr_base_sync_inline_post_status <lib dir> <repo> <pr> <sha>: the head-gate
# success through review_head_gate_post_status, in a subshell from the
# library's own (verified) directory. Returns 1 when the helpers cannot load
# or the POST did not land: review_head_gate_post_status always returns 0, so
# its outcome line is read (as review_head_gate_updater_exempt does). A status
# switched off by REVIEW_HEAD_GATE_STATUS_ENABLED=false (outcome=disabled) passes.
_pr_base_sync_inline_post_status()
{
	local status_lib="$1" status_repo="$2" status_pr="$3" status_sha="$4" status_out=""
	[ -f "${status_lib}/review_head_gate.sh" ] && [ -f "${status_lib}/gh_helpers.sh" ] || return 1
	# shellcheck source=/dev/null
	status_out="$(
		cd "${status_lib}" \
			&& source "${status_lib}/gh_helpers.sh" \
			&& source "${status_lib}/review_head_gate.sh" \
			&& PR_NUMBER="${status_pr}" review_head_gate_post_status "${status_repo}" "${status_sha}" success "deterministic skip evaluated this head"
	)" || return 1
	[ -z "${status_out}" ] || printf '%s\n' "${status_out}"
	case "${status_out}" in
		*"state=success outcome=posted"*|*"state=success outcome=disabled"*) return 0 ;;
	esac
	return 1
}

_pr_base_sync_inline_merge()
{
	local inline_repo="${1:-}" inline_pr="${2:-}" inline_approved="${3:-}" inline_update="${4:-}" inline_base="${5:-}"
	local inline_lib="${BASH_SOURCE[0]%/*}" inline_dispatch="none" inline_reason=""
	local inline_login="" inline_comments="" inline_pull="" inline_pass_required="false"
	local inline_base_ref="" inline_head_repo="" inline_head_ref="" inline_labels=""
	local inline_checkout="" inline_tmp="" inline_wt="" inline_out="" inline_pass_rc=0
	PR_BASE_SYNC_INLINE_HEAD=""
	_pr_base_sync_inline_enabled || return 1
	[ "${PR_BASE_SYNC_INLINE_MARKED:-false}" = "true" ] || return 1
	[ -n "${inline_lib}" ] && [ -d "${inline_lib}" ] || inline_lib="."
	# Absolute from here on: the deterministic-skip-merge job sources this
	# library by the relative path .codex-freshness-src/scripts, and
	# _pr_base_sync_inline_post_status cd's into the directory before sourcing.
	inline_lib="$(cd "${inline_lib}" 2>/dev/null && pwd -P)" || inline_lib="$(pwd -P)"
	_pr_base_sync_inline_finish()
	{
		inline_reason="$1"
		if [ "${inline_reason}" != "ok" ] && [ "${inline_dispatch}" = "none" ]; then
			inline_dispatch="$(_pr_base_sync_inline_handoff "${inline_repo}" "${inline_pr}")"
		fi
		echo "MERGE_BASE_FRESHNESS pr=${inline_pr:-?} outcome=inline_merge reason=${inline_reason} head=${inline_update:-?} dispatch=${inline_dispatch}"
	}
	if [ "${PR_BASE_FRESHNESS_OUTCOME:-}" != "overlap" ] \
		|| ! [[ "${inline_approved}" =~ ^[0-9a-f]{40}$ ]] || ! [[ "${inline_update}" =~ ^[0-9a-f]{40}$ ]] \
		|| [ "${inline_approved}" != "${PR_BASE_FRESHNESS_HEAD_SHA:-}" ] || [ "${inline_update}" != "${PR_BASE_SYNC_MERGE_SHA:-}" ] \
		|| ! [[ "${inline_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [[ "${inline_repo}" == *..* ]] \
		|| ! [[ "${inline_pr}" =~ ^[1-9][0-9]*$ ]] \
		|| ! [[ "${inline_base}" =~ ^[A-Za-z0-9._/-]{1,200}$ ]] || [[ "${inline_base}" == *..* ]]; then
		_pr_base_sync_inline_finish invalid_input
		return 1
	fi
	if [ "${PR_BASE_SYNC_CI_QUICK:-false}" != "true" ]; then
		_pr_base_sync_inline_finish not_quick
		return 1
	fi
	case "${PR_BASE_SYNC_CI_OUTCOME:-}" in
		dispatched|exists) ;;
		*) _pr_base_sync_inline_finish not_quick; return 1 ;;
	esac

	# Step 1: the freshness_sync verifier on the update head (same marker
	# rules as the gate's fast path). The comments are read after the marker
	# POST (the comment cache was evicted then), in the gate's projected shape.
	inline_login="$(gh_retry _safe_gh_jq user 2>/dev/null | jq -r 'if type == "object" then (.login // "") else "" end' 2>/dev/null | tail -n1)"
	if ! [[ "${inline_login}" =~ ^[A-Za-z0-9][A-Za-z0-9-]*(\[bot\])?$ ]] \
		|| ! inline_comments="$(mktemp "${RUNNER_TEMP:-/tmp}/inline_sync_comments.XXXXXX" 2>/dev/null)"; then
		_pr_base_sync_inline_finish freshness_sync
		return 1
	fi
	if ! gh_retry _safe_gh_jq --paginate --slurp "repos/${inline_repo}/issues/${inline_pr}/comments?per_page=100" 2>/dev/null \
		| jq -c '[ .[]? | if type == "array" then .[] else . end | select(type == "object") | {author_login: (.user.login // ""), author_type: (.user.type // ""), body: (.body // "")} ]' \
			> "${inline_comments}" 2>/dev/null \
		|| ! jq -e 'type == "array"' "${inline_comments}" >/dev/null 2>&1 \
		|| ! bash "${inline_lib}/review_head_gate.sh" freshness-sync "${inline_repo}" "${inline_pr}" "${inline_update}" \
			"${inline_base}" "${inline_login}" "${inline_comments}"; then
		rm -f "${inline_comments}"
		_pr_base_sync_inline_finish freshness_sync
		return 1
	fi
	rm -f "${inline_comments}"

	# Step 2: the head-gate success the freshness_sync skip posts.
	if ! _pr_base_sync_inline_post_status "${inline_lib}" "${inline_repo}" "${inline_pr}" "${inline_update}"; then
		_pr_base_sync_inline_finish head_gate_status
		return 1
	fi

	# Step 3: the security audit carry, exactly as the deterministic-skip-merge
	# job runs it. The predicate is the gate's (freshness fast path), read from
	# the observe step's PR read of the update head (no new pulls read).
	inline_pull="${PR_BASE_SYNC_PULL_JSON:-}"
	if ! jq -e --arg sha "${inline_update}" 'type == "object" and (.head.sha // "") == $sha' <<< "${inline_pull:-null}" >/dev/null 2>&1; then
		_pr_base_sync_inline_finish security_pass
		return 1
	fi
	inline_base_ref="$(jq -r '.base.ref // ""' <<< "${inline_pull}" 2>/dev/null || true)"
	inline_head_repo="$(jq -r '.head.repo.full_name // ""' <<< "${inline_pull}" 2>/dev/null || true)"
	inline_head_ref="$(jq -r '.head.ref // ""' <<< "${inline_pull}" 2>/dev/null || true)"
	inline_labels="$(jq -r '[.labels[]?.name // empty] | join(",")' <<< "${inline_pull}" 2>/dev/null || true)"
	if [ "${SINGLE_ISSUE_SECURITY_PASS_ENABLED:-false}" != "false" ] && [ -z "${DEFAULT_BRANCH:-}" ]; then
		# Fail closed: without the default branch the gate's predicate cannot
		# be evaluated, so the carry is treated as required (and hands off
		# below unless its inputs are present).
		inline_pass_required="true"
	elif [ "${SINGLE_ISSUE_SECURITY_PASS_ENABLED:-false}" != "false" ] \
		&& [ -n "${DEFAULT_BRANCH:-}" ] && [ "${inline_base_ref}" = "${DEFAULT_BRANCH}" ] \
		&& [ "${inline_head_repo}" = "${inline_repo}" ] \
		&& ! [[ "${inline_head_ref}" =~ ${ORCH_INTEGRATION_BRANCH_PATTERN:-^orchestrator/project-} ]] \
		&& [[ ",${inline_labels}," != *,e2e-smoke-test,* ]]; then
		inline_pass_required="true"
	fi
	if [ "${inline_pass_required}" = "true" ]; then
		inline_checkout="${DET_SKIP_SECURITY_PASS_CHECKOUT:-${GITHUB_WORKSPACE:-.}/.codex-skip-pr-head}"
		if [ "${AUTOFIX_SKIP_RUNS_SECURITY_PASS:-false}" != "true" ] \
			|| [[ ",${inline_labels}," == *,ai:security-pass-failed,* ]] \
			|| [ ! -f "${inline_lib}/review_autofix_step_deterministic_skip_security_pass.sh" ] \
			|| [ "$(git -C "${inline_checkout}" rev-parse --is-inside-work-tree 2>/dev/null)" != "true" ] \
			|| ! inline_tmp="$(mktemp -d "${RUNNER_TEMP:-/tmp}/inline_sync_pass.XXXXXX" 2>/dev/null)"; then
			_pr_base_sync_inline_finish security_pass
			return 1
		fi
		inline_wt="${inline_tmp}/head"
		inline_out="${inline_tmp}/output"
		: > "${inline_out}"
		inline_pass_rc=1
		if git -C "${inline_checkout}" fetch --no-tags --depth=2 origin "${inline_update}" >/dev/null 2>&1 \
			&& git -C "${inline_checkout}" worktree add --detach "${inline_wt}" "${inline_update}" >/dev/null 2>&1; then
			inline_pass_rc=0
			(
				PR_NUMBER="${inline_pr}" PR_HEAD_SHA="${inline_update}" REPOSITORY="${inline_repo}" \
					DET_SKIP_SECURITY_PASS_PR_JSON="${inline_pull}" \
					DET_SKIP_SECURITY_PASS_CHECKOUT="${inline_wt}" \
					DET_SKIP_SECURITY_PASS_SUPPORT_DIR="${inline_lib}" \
					GITHUB_OUTPUT="${inline_out}" \
					bash "${inline_lib}/review_autofix_step_deterministic_skip_security_pass.sh"
			) || inline_pass_rc=$?
		fi
		# Removed on every path: the worktree registration and the temp dir
		# this call created.
		git -C "${inline_checkout}" worktree remove --force "${inline_wt}" >/dev/null 2>&1 || true
		if grep -qx 'exhausted=true' "${inline_out}" 2>/dev/null; then
			inline_dispatch="by_security_pass"
		fi
		if [ "${inline_pass_rc}" -ne 0 ] || ! grep -qx 'hold=false' "${inline_out}" 2>/dev/null \
			|| grep -qx 'hold=true' "${inline_out}" 2>/dev/null; then
			rm -rf "${inline_tmp}"
			_pr_base_sync_inline_finish security_pass
			return 1
		fi
		rm -rf "${inline_tmp}"
	fi

	# Step 4: wait for the quick (or delta) run on the update head.
	if ! PR_CHECKS_REPOSITORY="${inline_repo}" _pr_wait_for_required_checks "${inline_pr}" "${inline_update}" "${inline_base}"; then
		_pr_base_sync_inline_finish required_checks
		return 1
	fi

	# Step 5: the pushed run's early gate call may have posted `pending` on
	# the update head after step 2; post the success again (idempotent). A
	# failed post would leave the merge waiting on a `pending` head-gate with
	# no owner (the pushed run skips for this live run), so it hands off.
	if ! _pr_base_sync_inline_post_status "${inline_lib}" "${inline_repo}" "${inline_pr}" "${inline_update}"; then
		_pr_base_sync_inline_finish head_gate_status
		return 1
	fi
	PR_BASE_SYNC_INLINE_HEAD="${inline_update}"
	export PR_BASE_SYNC_INLINE_HEAD
	_pr_base_sync_inline_finish ok
	return 0
}

# Base update for a refused final-CI dispatch (operator decision Q2: A,
# 2026-11-17; PR #9579). `gh workflow run` refuses a branch whose copy of
# REVIEW_FINAL_CI_WORKFLOW has no workflow_dispatch trigger (branches cut
# before cut-ci-runner-time Phase 4b, #9563), so such an approved head can
# never get the required `lint` and never merges.
#
#   _pr_final_ci_refused_base_update <pr> <approved head> [<base ref>]
#
# Called only from _pr_wait_for_required_checks after _pr_ensure_final_ci
# ended `dispatch_failed reason=dispatch_refused`. Every caller of that wait
# first ran _pr_base_fresh_for_merge on the same approved head, so it acts
# only when PR_BASE_FRESHNESS_OUTCOME is `clean` for this head (the base is
# ahead and shares no file with the PR; `fresh` means an update cannot help).
# It then confirms the cause: the head's workflow file must exist and name no
# `workflow_dispatch` (one contents read), while the base's copy must have it
# (one contents read). After one update the head carries the base's file, so
# this runs at most once per PR for this cause. Then, exactly like the
# freshness overlap path: head-bound update-branch, verified update commit,
# the ai:merge-base-sync:v1 marker (so the update head skips the reviewer
# panel and only waits for CI) and the update head's final-CI dispatch.
# Switch: FINAL_CI_REFUSED_BASE_UPDATE_ENABLED (default true; true/1/yes/on).
# API budget (§15): two contents reads, then the freshness path's PUT,
# observe reads, marker POST and final-CI dispatch; nothing on other paths.
# Always returns 0 (the wait still ends `timeout`; the synchronize run merges).
# Log: `REVIEW_FINAL_CI_BASE_UPDATE pr=<n> head=<sha> outcome=updated|requested|skipped|failed reason=<token>`.
_pr_final_ci_refused_base_update()
{
	local refused_pr="$1" refused_head="$2" refused_base="${3:-}"
	local repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" refused_wf="${REVIEW_FINAL_CI_WORKFLOW:-}"
	local refused_head_has="" refused_base_has="" refused_base_ref refused_sync_number
	refused_log()
	{
		echo "REVIEW_FINAL_CI_BASE_UPDATE pr=${refused_pr:-?} head=${refused_head:-?} outcome=$1 reason=$2"
	}
	# Issue #11087: updated|requested when this call issued the update
	# (empty otherwise). Read only by _merge_lease_deadlock_kick.
	PR_FINAL_CI_REFUSED_UPDATE_OUTCOME=""
	case "$(printf '%s' "${FINAL_CI_REFUSED_BASE_UPDATE_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
		true|1|yes|on) ;;
		*) refused_log skipped disabled; return 0 ;;
	esac
	if ! [[ "${refused_pr}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${refused_head}" =~ ^[0-9a-f]{40}$ ]] \
		|| ! [[ "${refused_wf}" =~ ^[A-Za-z0-9._-]+\.ya?ml$ ]] || ! [[ "${repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
		refused_log skipped invalid_input
		return 0
	fi
	if [ "${PR_BASE_FRESHNESS_HEAD_SHA:-}" != "${refused_head}" ] || [ "${PR_BASE_FRESHNESS_OUTCOME:-}" != "clean" ]; then
		refused_log skipped "freshness_${PR_BASE_FRESHNESS_OUTCOME:-unchecked}"
		return 0
	fi
	refused_base_ref="${refused_base:-${PR_BASE_FRESHNESS_BASE_REF:-}}"
	if ! [[ "${refused_base_ref}" =~ ^[A-Za-z0-9._/-]+$ ]] || [[ "${refused_base_ref}" == *..* ]]; then
		refused_log skipped base_ref_unknown
		return 0
	fi
	# `yes` when the file at <ref> declares a workflow_dispatch trigger, `no`
	# when it does not, empty when the read failed or the file is missing.
	refused_has_dispatch()
	{
		gh_retry _safe_gh_jq "repos/${repo}/contents/.github/workflows/${refused_wf}?ref=$1" 2>/dev/null \
			| jq -r 'if type == "object" and (.encoding // "") == "base64" and ((.content // "") | type) == "string"
				then ((.content | gsub("\\s"; "") | @base64d) | if test("(^|\\n)\\s*\"?workflow_dispatch\"?\\s*:|[\\[,{]\\s*\"?workflow_dispatch\"?\\s*[\\],}:]") then "yes" else "no" end)
				else "" end' 2>/dev/null | tail -n1
	}
	refused_head_has="$(refused_has_dispatch "${refused_head}")"
	if [ "${refused_head_has}" != "no" ]; then
		refused_log skipped "head_workflow_${refused_head_has:-unreadable}"
		return 0
	fi
	refused_base_has="$(refused_has_dispatch "${refused_base_ref}")"
	if [ "${refused_base_has}" != "yes" ]; then
		refused_log skipped "base_workflow_${refused_base_has:-unreadable}"
		return 0
	fi
	if ! _pr_base_sync_for_fresh_ci "${refused_pr}" "${refused_head}"; then
		refused_log failed update_branch_refused
		return 0
	fi
	if _pr_base_sync_observe_update_commit "${refused_pr}" "${refused_head}" "${refused_base_ref}"; then
		# The update number counts earlier sync markers (freshness updates
		# included); an unreadable count falls back to 1.
		refused_sync_number=1
		if _pr_base_sync_count "${refused_pr}"; then
			refused_sync_number=$(( PR_BASE_SYNC_COUNT + 1 ))
		fi
		PR_BASE_SYNC_MARKER_LEAD="$(printf 'This branch'"'"'s `%s` predates its `workflow_dispatch` trigger, so the final CI run that the merge requires could not be started on it; `%s` (%s commit(s) ahead, none touching files this PR changes) has the trigger.' "${refused_wf}" "${refused_base_ref}" "${PR_BASE_FRESHNESS_BEHIND_BY:-?}")" \
			_pr_base_sync_marker_post "${refused_pr}" "${refused_head}" "${refused_sync_number}" "${MERGE_BASE_FRESHNESS_MAX_SYNCS:-2}" \
			"${PR_BASE_SYNC_BASE_SHA}" "${PR_BASE_SYNC_MERGE_SHA}"
		_pr_base_sync_dispatch_final_ci "${refused_pr}" "${refused_head}" "${PR_BASE_SYNC_MERGE_SHA}"
		PR_FINAL_CI_REFUSED_UPDATE_OUTCOME="updated"
		refused_log updated workflow_predates_dispatch
	else
		echo "MERGE_BASE_SYNC_MARKER pr=${refused_pr} head_sha=${refused_head} outcome=skipped reason=${PR_BASE_SYNC_OBSERVE_REASON:-head_not_observed}"
		PR_FINAL_CI_REFUSED_UPDATE_OUTCOME="requested"
		refused_log requested "${PR_BASE_SYNC_OBSERVE_REASON:-head_not_observed}"
	fi
	return 0
}

# ---------------------------------------------------------------------------
# Final CI on a branch whose CI wiring is behind its base (issue #9993).
#
# The final CI is dispatched on the PR's head ref, so GitHub runs the head
# branch's own copy of REVIEW_FINAL_CI_WORKFLOW, while its jobs check out the
# merge ref and run the base's scripts. A branch that lacks the base's commits
# to that workflow file runs old steps against new scripts: false failures
# (CI [pr:9725], run 45159799693: `not our ref` after #9727's
# CI_FINAL_MERGE_REF_LOCAL_MERGE handling) or no `ci/final` status at all
# (branches cut before #9956). _pr_base_fresh_for_merge does not help: it
# updates a branch only when the base moved under files the PR touches.
#
#   _pr_final_ci_wiring_enabled
#       0 when FINAL_CI_WIRING_BEHIND_UPDATE_ENABLED (default true;
#       true/1/yes/on, any case) is on.
#   _pr_final_ci_wiring_behind_update <pr> <head sha> <base ref> <workflow file> <entry>
#       <entry> is `dispatch` (from _pr_ensure_final_ci, before a dispatch)
#       or `blocked_status` (from _pr_sync_merge_blocked_guard, when the only
#       blocker is `<FINAL_CI_WIRING_STATUS_CONTEXT> (missing)`; it then also
#       requires a `success` final CI run on the head) or
#       `stall_final_ci_failed` (issue #11554: from invoke_stall_judge in
#       scripts/orchestrate_poll_process.sh, after the branch listing showed a
#       failed final CI run on the head; no runs read). For that entry the
#       update marker's lead says the final CI failed under the branch's older
#       workflow and carries `<!-- ai:final-ci-base-sync:v1 pr=<n> -->`, so
#       the update counts in PR_BASE_SYNC_FINAL_CI_COUNT (the cap shared with
#       the review sweep), and a refused update on an unmoved head posts a
#       stall-worded note (held update_branch_refused; held head_moved and no
#       note when one PR read shows the head moved): the first refusal per head carries
#       reason=update_branch_failed, the second reason=update_branch_refused,
#       so later calls hold as `recorded` before the lease.
#       Or `stall_inherited_check` (issue #12279: from
#       _stall_inherited_check_sync in scripts/orchestrate_poll_process.sh,
#       after every failed check of the head was seen `success` on the base
#       tip; no runs read). For that entry only, <workflow file> may be empty
#       (final CI off in a consumer: the chain dispatches no final CI), and
#       "behind" means the head lacks any base commit (`ahead_by > 0`), not a
#       workflow-file change: the side channel PR_BASE_FRESHNESS_HEAD_SHA /
#       _BASE_REF / _BEHIND_BY / _BASE_SHA (the caller's own compare) is used
#       when it covers this head and base, otherwise one compare. Its marker
#       lead says the failed checks pass on the base tip and carries
#       `<!-- ai:inherited-check-sync:v1 pr=<n> base=<tip> -->` (counted in
#       PR_BASE_SYNC_INHERITED_CHECK_COUNT / _TIPS, never in the
#       final-ci-base-sync cap), and a refusal follows the
#       stall_final_ci_failed rules above with its own wording.
#       "Behind" means the base has commits to `.github/workflows/<file>`
#       that the head lacks: the file is in the base-side file list of
#       `compare/<head>...<base>`. A PR that edits the file itself is not
#       behind by this rule alone (G5). Only that one path is checked: ci.yml
#       calls no local reusable workflow (tests/test_review_final_ci.py pins
#       that), and local actions resolve from the checked-out merge ref, so
#       they already come from the base.
#       When behind: a recorded refusal for this head (below) holds without a
#       new attempt; otherwise the merge lease (`_merge_lease_gate ... update`)
#       must allow the update, then the freshness path's chain runs: head-bound
#       update-branch, verified update commit, the ai:merge-base-sync:v1
#       marker (so the update head only waits for CI) and the update head's
#       final CI. A refused update posts one comment ending in
#         <!-- ai:final-ci-wiring-behind:v1 pr=<n> head=<sha> reason=update_branch_refused -->
#       (only when the comment read succeeded, so a failing read cannot post
#       one comment per tick), and later calls for that head hold with
#       reason=recorded. Only comments by the token's own login count, so a
#       commenter cannot forge the marker to stall a PR. Before posting, one
#       PR read: a head that already moved (a concurrent caller updated the
#       branch) holds with reason=head_moved and posts nothing. The hold
#       marker needs `mergeable: false`; any other read (true, null, failed)
#       on the first refusal posts a one-time retry note ending in
#         <!-- ai:final-ci-wiring-behind:v1 pr=<n> head=<sha> reason=update_branch_failed -->
#       and holds with reason=update_branch_failed; the next call tries once
#       more, and a second refusal posts the hold marker. So the update lease
#       is taken at most twice per head without progress.
#       With PR_FINAL_CI_WIRING_NO_UPDATE=true (check-only callers; also set
#       by _pr_ensure_final_ci for a PR labelled e2e-smoke-test in its PR
#       read), a behind head holds with reason=no_update_path: no lease and no
#       update; one note per head ending in
#         <!-- ai:final-ci-wiring-behind:v1 pr=<n> head=<sha> reason=no_update_path -->
#       (only when the comment read succeeded), which is not a hold.
#       The update chain runs with an unset REVIEW_FINAL_CI_WORKFLOW
#       defaulted to <workflow file>, so the poller's calls also dispatch the
#       update head's final CI; a set-but-empty value (final CI off) stays
#       empty, and the blocked_status hooks then make no call at all
#       (_pr_final_ci_wiring_workflow).
#       Sets PR_FINAL_CI_WIRING_OUTCOME = current | updated | requested |
#       held | unknown and PR_FINAL_CI_WIRING_REASON; always returns 0.
#       Callers dispatch (or defer) as before on current and unknown.
# Env: FINAL_CI_WIRING_BEHIND_UPDATE_ENABLED (default true; off restores the
# behaviour before issue #9993 with no API call; read from the job
# environment, no workflow maps a repository variable to it),
# FINAL_CI_WIRING_STATUS_CONTEXT (default ci/final, the context
# scripts/ci_final_status.sh posts; read by the guard),
# PR_FINAL_CI_WIRING_NO_UPDATE (default unset).
# API budget (§14/§15 API hygiene): 0 calls to decide "behind" when the
# freshness side channel (PR_BASE_FRESHNESS_HEAD_SHA / _BASE_REF /
# _BASE_PATHS / _OUTCOME) covers this head and base; otherwise one
# `GET compare/<head>...<base>`, plus, only when that compare lists 300+
# files, one `GET commits?sha=<base>&path=<file>&per_page=1` and one
# `GET compare/<that commit>...<head>` (`stall_final_ci_failed`: the same as
# `dispatch`; `stall_inherited_check`: 0 calls when its side channel covers
# the head, otherwise one compare and never the 300-file follow-up reads).
# `blocked_status` adds one
# `GET actions/workflows/<file>/runs?head_sha=<head>&per_page=20` first. Only
# when behind: one `GET user` and one paginated issue-comments read, the
# lease gate's own calls, then the freshness update path's PUT, observe
# reads, sync count (_pr_base_sync_count reads `user` and the comments a
# second time: two of each on an updated head, once per head), marker POST
# and final-CI dispatch, or, when the update is refused, one `GET pulls/<pr>`
# and at most one comment POST (two refusals per head at most). A
# check-only hold reads `user` and the comments once and posts at most one
# note per head. No earlier call in these paths reads the
# compare for a head the side channel does not cover. A held head that
# stays a final-CI sweep candidate pays the compare, `GET user` and comments
# read again on each sweep tick (at most FINAL_CI_SWEEP_MAX_PER_TICK heads).
# Log (one line per decision): `REVIEW_FINAL_CI_WIRING pr=<n> head=<sha>
# entry=dispatch|blocked_status|stall_final_ci_failed|stall_inherited_check outcome=<word> reason=<token>`; on invalid
# input `pr=`, `head=` and `entry=` may read `invalid`
# (outcome=unknown reason=invalid_input).
_pr_final_ci_wiring_enabled()
{
	case "$(printf '%s' "${FINAL_CI_WIRING_BEHIND_UPDATE_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
		true|1|yes|on) return 0 ;;
	esac
	return 1
}

# _pr_final_ci_wiring_workflow: prints the workflow file the blocked_status
# hooks (_pr_sync_merge_blocked_guard, the poller's final merge) check. An
# unset REVIEW_FINAL_CI_WORKFLOW (the poller never sets it) means ci.yml; a
# set-but-empty one is the documented "final CI off" (README), so it prints
# nothing and returns 1 and the hook makes no call. No API call.
_pr_final_ci_wiring_workflow()
{
	if [ "${REVIEW_FINAL_CI_WORKFLOW+set}" = "set" ]; then
		[ -n "${REVIEW_FINAL_CI_WORKFLOW}" ] || return 1
		printf '%s\n' "${REVIEW_FINAL_CI_WORKFLOW}"
		return 0
	fi
	printf '%s\n' "ci.yml"
}

# _pr_final_ci_wiring_note_seen <pr> <head sha>: 0 when the token's own login
# already posted the ai:final-ci-wiring-behind:v1 hold marker for this head
# (any reason except update_branch_failed), 3 when it posted only the
# one-time retry note (reason=update_branch_failed: a refusal without a
# reported conflict, so one more attempt is allowed), 1 when it posted
# neither, 2 when the login or the comments could not be read. The check-only
# note (reason=no_update_path) is not a hold either: it is counted apart in
# PR_FINAL_CI_WIRING_NOTE_NO_UPDATE_SEEN (0 or more; empty unless the read
# succeeded), so a merge path or the sweep still updates the branch.
_pr_final_ci_wiring_note_seen()
{
	local seen_pr="$1" seen_head="$2"
	local repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" seen_login="" seen_comments="" seen_count="" seen_hold="" seen_retry="" seen_no_update=""
	PR_FINAL_CI_WIRING_NOTE_NO_UPDATE_SEEN=""
	seen_login="$(gh_retry _safe_gh_jq user 2>/dev/null | jq -r 'if type == "object" then (.login // "") else "" end' 2>/dev/null | tail -n1)"
	[[ "${seen_login}" =~ ^[A-Za-z0-9][A-Za-z0-9-]*(\[bot\])?$ ]] || return 2
	seen_comments="$(gh_retry _safe_gh_jq --paginate --slurp "repos/${repo}/issues/${seen_pr}/comments?per_page=100" 2>/dev/null)" || return 2
	seen_count="$(printf '%s' "${seen_comments}" | jq -r --arg login "${seen_login}" --arg pr "${seen_pr}" --arg head "${seen_head}" '
		[ .[]? | if type == "array" then .[] else . end
		  | select(type == "object" and ((.user.login // "") == $login))
		  | (.body // "") | select(type == "string")
		  | (capture("<!-- ai:final-ci-wiring-behind:v1 pr=" + $pr + " head=" + $head + " reason=(?<r>[a-z_]+) -->\\s*$")? | .r) ]
		| "\(map(select(. != "update_branch_failed" and . != "no_update_path")) | length) \(map(select(. == "update_branch_failed")) | length) \(map(select(. == "no_update_path")) | length)"' 2>/dev/null | tail -n1)"
	read -r seen_hold seen_retry seen_no_update <<< "${seen_count}"
	[[ "${seen_hold}" =~ ^[0-9]+$ ]] && [[ "${seen_retry}" =~ ^[0-9]+$ ]] && [[ "${seen_no_update}" =~ ^[0-9]+$ ]] || return 2
	PR_FINAL_CI_WIRING_NOTE_NO_UPDATE_SEEN="${seen_no_update}"
	[ "${seen_hold}" -gt 0 ] && return 0
	[ "${seen_retry}" -gt 0 ] && return 3
	return 1
}

_pr_final_ci_wiring_behind_update()
{
	local wiring_pr="${1:-}" wiring_head="${2:-}" wiring_base="${3:-}" wiring_wf="${4:-}" wiring_entry="${5:-}"
	local repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local wiring_path="" wiring_paths="" wiring_behind="" wiring_tip="" wiring_behind_by="" wiring_compare="" wiring_count=""
	local wiring_runs="" wiring_decision="" wiring_file_sha="" wiring_status="" wiring_seen_rc=0 wiring_sync_number=1 wiring_body=""
	PR_FINAL_CI_WIRING_OUTCOME=""
	PR_FINAL_CI_WIRING_REASON=""
	_pr_final_ci_wiring_log()
	{
		PR_FINAL_CI_WIRING_OUTCOME="$1"
		# shellcheck disable=SC2034  # output for callers (documented above)
		PR_FINAL_CI_WIRING_REASON="$2"
		echo "REVIEW_FINAL_CI_WIRING pr=${wiring_pr:-?} head=${wiring_head:-?} entry=${wiring_entry:-?} outcome=$1 reason=$2"
	}
	if ! _pr_final_ci_wiring_enabled; then
		_pr_final_ci_wiring_log current disabled
		return 0
	fi
	# Issue #12279: only the stall_inherited_check entry accepts an empty
	# workflow (final CI off); a non-empty one is validated as for the others.
	if ! [[ "${wiring_pr}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${wiring_head}" =~ ^[0-9a-f]{40}$ ]] \
		|| { ! [[ "${wiring_wf}" =~ ^[A-Za-z0-9._-]+\.ya?ml$ ]] && { [ "${wiring_entry}" != "stall_inherited_check" ] || [ -n "${wiring_wf}" ]; }; } \
		|| ! [[ "${repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [[ "${repo}" == *..* ]] \
		|| ! [[ "${wiring_base}" =~ ^[A-Za-z0-9._/-]+$ ]] || [[ "${wiring_base}" == *..* ]] || [[ "${wiring_base}" == -* ]] \
		|| { [ "${wiring_entry}" != "dispatch" ] && [ "${wiring_entry}" != "blocked_status" ] && [ "${wiring_entry}" != "stall_final_ci_failed" ] && [ "${wiring_entry}" != "stall_inherited_check" ]; }; then
		[[ "${wiring_head}" =~ ^[0-9a-f]{40}$ ]] || wiring_head="invalid"
		[[ "${wiring_pr}" =~ ^[1-9][0-9]*$ ]] || wiring_pr="invalid"
		[ "${wiring_entry}" = "dispatch" ] || [ "${wiring_entry}" = "blocked_status" ] || [ "${wiring_entry}" = "stall_final_ci_failed" ] || [ "${wiring_entry}" = "stall_inherited_check" ] || wiring_entry="invalid"
		_pr_final_ci_wiring_log unknown invalid_input
		return 0
	fi
	# Built from the validated name only, never from API data.
	[ -z "${wiring_wf}" ] || wiring_path=".github/workflows/${wiring_wf}"

	# G3: act only on a head whose final CI run succeeded (a run in flight or
	# a red run is not a wiring problem).
	if [ "${wiring_entry}" = "blocked_status" ]; then
		wiring_runs="$(gh_retry _safe_gh_jq "repos/${repo}/actions/workflows/${wiring_wf}/runs?head_sha=${wiring_head}&per_page=20" 2>/dev/null || echo "")"
		wiring_decision="$(printf '%s' "${wiring_runs}" | jq -r --arg path "${wiring_path}" --arg sha "${wiring_head}" "${PR_FINAL_CI_JQ_DECISION_DEF}"' _pr_final_ci_decision' 2>/dev/null | tail -n1)"
		case "${wiring_decision}" in
			"exists success") ;;
			"exists "*|"dispatch "*)
				_pr_final_ci_wiring_log current "final_ci_${wiring_decision#* }"
				return 0
				;;
			*)
				_pr_final_ci_wiring_log unknown final_ci_read_failed
				return 0
				;;
		esac
	fi

	# Issue #12279: for stall_inherited_check "behind" is any base commit the
	# head lacks (the failed checks passed on the base tip), so the base-side
	# file list and the workflow path are not consulted. The caller's own
	# compare rides the side channel (no call); otherwise one compare.
	if [ "${wiring_entry}" = "stall_inherited_check" ]; then
		if [ "${PR_BASE_FRESHNESS_HEAD_SHA:-}" = "${wiring_head}" ] && [ "${PR_BASE_FRESHNESS_BASE_REF:-}" = "${wiring_base}" ] \
			&& [[ "${PR_BASE_FRESHNESS_BEHIND_BY:-}" =~ ^[0-9]+$ ]]; then
			wiring_behind_by="${PR_BASE_FRESHNESS_BEHIND_BY}"
			wiring_tip="${PR_BASE_FRESHNESS_BASE_SHA:-}"
		else
			wiring_compare="$(gh_retry _safe_gh_jq "repos/${repo}/compare/${wiring_head}...${wiring_base}" 2>/dev/null || echo "")"
			wiring_behind_by="$(printf '%s' "${wiring_compare}" | jq -r 'if (type == "object" and (.ahead_by | type) == "number") then .ahead_by else empty end' 2>/dev/null | tail -n1)"
			if ! [[ "${wiring_behind_by}" =~ ^[0-9]+$ ]]; then
				_pr_final_ci_wiring_log unknown compare_failed
				return 0
			fi
			wiring_tip="$(printf '%s' "${wiring_compare}" | jq -r '
				if (type == "object" and (.commits | type) == "array" and (.commits | length) > 0 and (.commits | length) == .ahead_by)
				then (.commits[-1].sha // "") else "" end' 2>/dev/null | tail -n1)"
		fi
		if [ "${wiring_behind_by}" -gt 0 ]; then
			wiring_behind="yes"
		else
			wiring_behind="no"
		fi
	fi
	# "Behind": the freshness side channel first (no call), then one compare.
	if [ -z "${wiring_behind}" ] && [ "${PR_BASE_FRESHNESS_HEAD_SHA:-}" = "${wiring_head}" ] && [ "${PR_BASE_FRESHNESS_BASE_REF:-}" = "${wiring_base}" ]; then
		if [ "${PR_BASE_FRESHNESS_OUTCOME:-}" = "fresh" ]; then
			wiring_behind="no"
		elif [ -n "${PR_BASE_FRESHNESS_BASE_PATHS:-}" ]; then
			# Set only after a successful compare for this head; an empty list
			# is ambiguous (never set, or no base-side file) and re-reads below.
			wiring_paths="${PR_BASE_FRESHNESS_BASE_PATHS}"
			wiring_tip="${PR_BASE_FRESHNESS_BASE_SHA:-}"
			wiring_behind_by="${PR_BASE_FRESHNESS_BEHIND_BY:-}"
		fi
	fi
	if [ -z "${wiring_behind}" ] && [ -z "${wiring_paths}" ]; then
		wiring_compare="$(gh_retry _safe_gh_jq "repos/${repo}/compare/${wiring_head}...${wiring_base}" 2>/dev/null || echo "")"
		wiring_behind_by="$(printf '%s' "${wiring_compare}" | jq -r 'if (type == "object" and (.ahead_by | type) == "number") then .ahead_by else empty end' 2>/dev/null | tail -n1)"
		if ! [[ "${wiring_behind_by}" =~ ^[0-9]+$ ]]; then
			_pr_final_ci_wiring_log unknown compare_failed
			return 0
		fi
		if [ "${wiring_behind_by}" -eq 0 ]; then
			wiring_behind="no"
		else
			wiring_count="$(printf '%s' "${wiring_compare}" | jq -r 'if (type == "object") then ((.files // []) | length) else empty end' 2>/dev/null | tail -n1)"
			if ! [[ "${wiring_count}" =~ ^[0-9]+$ ]]; then
				_pr_final_ci_wiring_log unknown compare_failed
				return 0
			fi
			# Same base tip rule as _pr_base_freshness: the last listed commit,
			# only when the commit list is complete.
			wiring_tip="$(printf '%s' "${wiring_compare}" | jq -r '
				if (type == "object" and (.commits | type) == "array" and (.commits | length) > 0 and (.commits | length) == .ahead_by)
				then (.commits[-1].sha // "") else "" end' 2>/dev/null | tail -n1)"
			if [ "${wiring_count}" -ge 300 ]; then
				wiring_paths="__truncated__"
			else
				wiring_paths="$(printf '%s' "${wiring_compare}" | jq -r '
					[ (.files // [])[]? | select(type == "object") | (.filename // empty), (.previous_filename // empty)
					  | select(type == "string") ] | unique | .[]' 2>/dev/null || true)"
				[ -n "${wiring_paths}" ] || wiring_behind="no"
			fi
		fi
	fi
	[[ "${wiring_tip}" =~ ^[0-9a-f]{40}$ ]] || wiring_tip=""
	if [ -z "${wiring_behind}" ]; then
		if [ "${wiring_paths}" = "__truncated__" ]; then
			# GitHub lists at most 300 files: ask whether the newest base commit
			# to the file is in the head. An older base commit to the file that
			# is not its ancestor (unusual merge histories) is not seen; that
			# fails toward dispatching as before.
			wiring_file_sha="$(gh_retry _safe_gh_jq "repos/${repo}/commits?sha=${wiring_base}&path=${wiring_path}&per_page=1" 2>/dev/null \
				| jq -r 'if type == "array" and length > 0 and (.[0] | type) == "object" then (.[0].sha // "") else "" end' 2>/dev/null | tail -n1)"
			if ! [[ "${wiring_file_sha}" =~ ^[0-9a-f]{40}$ ]]; then
				_pr_final_ci_wiring_log unknown compare_failed
				return 0
			fi
			wiring_status="$(gh_retry _safe_gh_jq "repos/${repo}/compare/${wiring_file_sha}...${wiring_head}" 2>/dev/null \
				| jq -r 'if type == "object" then (.status // "") else "" end' 2>/dev/null | tail -n1)"
			case "${wiring_status}" in
				ahead|identical) wiring_behind="no" ;;
				behind|diverged) wiring_behind="yes" ;;
				*)
					_pr_final_ci_wiring_log unknown compare_failed
					return 0
					;;
			esac
		# Here-string, not a pipe into grep -q: under pipefail an early match
		# SIGPIPEs the writer on a long path list and reads as no match (#11846).
		elif grep -Fxq -- "${wiring_path}" <<<"${wiring_paths}"; then
			wiring_behind="yes"
		else
			wiring_behind="no"
		fi
	fi
	if [ "${wiring_behind}" != "yes" ]; then
		_pr_final_ci_wiring_log current not_behind
		return 0
	fi
	# Check-only callers (scripts/review_enable_auto_merge.sh on its exits
	# that never merge, and an e2e-smoke-test PR reached by the sweep): no
	# lease, no branch update, and no dispatch on the stale workflow copy
	# (G2). One note per head records the reason on the PR (G2), only when
	# the comment read succeeded and nothing is recorded for the head yet;
	# it is not a hold, so a merge path or the final-CI sweep still updates
	# the branch.
	if [ "${PR_FINAL_CI_WIRING_NO_UPDATE:-}" = "true" ]; then
		wiring_seen_rc=0
		_pr_final_ci_wiring_note_seen "${wiring_pr}" "${wiring_head}" || wiring_seen_rc=$?
		if [ "${wiring_seen_rc}" -eq 1 ] && [ "${PR_FINAL_CI_WIRING_NOTE_NO_UPDATE_SEEN:-}" = "0" ]; then
			# shellcheck disable=SC2016  # Markdown backticks, not expansions
			wiring_body="$(printf '**Final CI held: this branch'"'"'s `%s` is behind `%s`**\n\n`%s` has commits to `%s` that this branch lacks. The final CI run starts from the branch'"'"'s own copy of that workflow but runs the scripts from `%s`, so on this head it would fail or never report its result. This review step does not update branches (auto-merge is off, or the PR is an e2e smoke test), so the final CI was not started on head `%s`. Update the branch from `%s`; the final CI then runs on the new head.\n\n<!-- ai:final-ci-wiring-behind:v1 pr=%s head=%s reason=no_update_path -->' \
				"${wiring_wf}" "${wiring_base}" "${wiring_base}" "${wiring_path}" "${wiring_base}" "${wiring_head}" "${wiring_base}" "${wiring_pr}" "${wiring_head}")"
			# One attempt only: a retried POST whose first response was lost
			# would post a duplicate.
			_safe_gh_jq -X POST "repos/${repo}/issues/${wiring_pr}/comments" -f "body=${wiring_body}" >/dev/null 2>&1 \
				|| echo "::warning::REVIEW_FINAL_CI_WIRING pr=${wiring_pr} head=${wiring_head} comment=post_failed (the next call posts the note again)"
		fi
		_pr_final_ci_wiring_log held no_update_path
		return 0
	fi

	# Once per head (an update costs a new review and a new final CI): a
	# recorded refusal holds without another attempt. Read before the lease,
	# so a held PR never takes the lease without updating.
	wiring_seen_rc=0
	_pr_final_ci_wiring_note_seen "${wiring_pr}" "${wiring_head}" || wiring_seen_rc=$?
	if [ "${wiring_seen_rc}" -eq 0 ]; then
		_pr_final_ci_wiring_log held recorded
		return 0
	fi
	if ! _merge_lease_gate "${wiring_pr}" "${wiring_base}" "${wiring_head}" update; then
		if [ "${MERGE_LEASE_REASON:-}" = "source_issue_not_planned" ]; then
			# Issue #10241 (G4): the gate unlabelled an orphan; no grant will come.
			echo "  [merge-lease] PR #${wiring_pr}: its ai/issue-<n> source issue is closed as not planned, so the merge lease for ${wiring_base} is not granted to it; not updating the branch's CI wiring."
		else
			echo "  [merge-lease] PR #${wiring_pr}: the merge lease for ${wiring_base} is held by or queued for PR #${MERGE_LEASE_BLOCKER:-?}; not updating the branch's CI wiring. This PR is labelled ${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait} and is re-dispatched when the lease is granted to it."
		fi
		_pr_final_ci_wiring_log held "merge_lease_${MERGE_LEASE_REASON:-held}"
		return 0
	fi

	# The freshness update chain reads these side channels; shadow them for
	# this call only (bash dynamic scope), so a stale result for another head
	# never binds the marker and nothing leaks to the caller. No overlap: the
	# update head gets the full suite.
	local PR_BASE_FRESHNESS_BASE_SHA="${wiring_tip}" PR_BASE_FRESHNESS_BASE_REF="${wiring_base}"
	local PR_BASE_FRESHNESS_BEHIND_BY="${wiring_behind_by}" PR_BASE_FRESHNESS_OVERLAP=""
	# The update chain dispatches the update head's final CI only when this
	# is set; the poller never sets it, so default an unset value to the
	# workflow checked. A set-but-empty value (final CI off) stays empty.
	local REVIEW_FINAL_CI_WORKFLOW="${REVIEW_FINAL_CI_WORKFLOW-${wiring_wf}}"
	if ! _pr_base_sync_for_fresh_ci "${wiring_pr}" "${wiring_head}"; then
		if [ "${wiring_entry}" = "stall_final_ci_failed" ] || [ "${wiring_entry}" = "stall_inherited_check" ]; then
			# Issue #11554: the "Final CI held ... not started" notes do not fit a
			# head whose final CI already ran and failed, so this entry posts its
			# own wording, with the same once-per-head markers: the first
			# refusal posts the retry note (update_branch_failed), the second
			# the hold (update_branch_refused), so _pr_final_ci_wiring_note_seen
			# stops later calls before the lease (at most two lease takes per
			# head). The stall judge decides the refused update meanwhile.
			local wiring_stall_reason="update_branch_failed" wiring_stall_after_head=""
			[ "${wiring_seen_rc}" -eq 3 ] && wiring_stall_reason="update_branch_refused"
			if [ "${wiring_seen_rc}" -eq 1 ] || [ "${wiring_seen_rc}" -eq 3 ]; then
				# One PR read, only before a note would be posted, as the dispatch
				# path: a head another caller already moved records nothing.
				wiring_stall_after_head="$(gh_retry _safe_gh_jq "repos/${repo}/pulls/${wiring_pr}" 2>/dev/null \
					| jq -r 'if type == "object" then (.head.sha // "") else "" end' 2>/dev/null | tail -n1)"
				if [[ "${wiring_stall_after_head}" =~ ^[0-9a-f]{40}$ ]] && [ "${wiring_stall_after_head}" != "${wiring_head}" ]; then
					_pr_final_ci_wiring_log held head_moved
					return 0
				fi
				[[ "${wiring_stall_after_head}" =~ ^[0-9a-f]{40}$ ]] \
					|| echo "::warning::REVIEW_FINAL_CI_WIRING pr=${wiring_pr} head=${wiring_head} headcheck=unreadable (the refusal note posts without a confirmed head check)"
				# shellcheck disable=SC2016  # Markdown backticks, not expansions
				wiring_body="$(printf '**Branch update refused after a failed final CI**\n\nThe final CI run on head `%s` failed under this branch'"'"'s older `%s`, and `%s` has commits to that file that this branch lacks. GitHub refused to update the branch from `%s` (for example because of a merge conflict). The stall check tries the update at most twice per head; update the branch from `%s` (resolving any conflict) so the final CI tests the current workflow.\n\n<!-- ai:final-ci-wiring-behind:v1 pr=%s head=%s reason=%s -->' \
					"${wiring_head}" "${wiring_path}" "${wiring_base}" "${wiring_base}" "${wiring_base}" "${wiring_pr}" "${wiring_head}" "${wiring_stall_reason}")"
				if [ "${wiring_entry}" = "stall_inherited_check" ]; then
					# Issue #12279: same once-per-head markers (shared with the
					# entry above per head), its own wording.
					# shellcheck disable=SC2016  # Markdown backticks, not expansions
					wiring_body="$(printf '**Branch update refused after inherited check failures**\n\nThe checks that failed on head `%s` pass on the current tip of `%s`, so they most likely failed on code this branch inherited from an older `%s`. GitHub refused to update the branch from `%s` (for example because of a merge conflict). The stall check tries the update at most twice per head; update the branch from `%s` (resolving any conflict) so the checks run again on the current base.\n\n<!-- ai:final-ci-wiring-behind:v1 pr=%s head=%s reason=%s -->' \
						"${wiring_head}" "${wiring_base}" "${wiring_base}" "${wiring_base}" "${wiring_base}" "${wiring_pr}" "${wiring_head}" "${wiring_stall_reason}")"
				fi
				# One attempt only: a retried POST whose first response was lost
				# would post a duplicate.
				_safe_gh_jq -X POST "repos/${repo}/issues/${wiring_pr}/comments" -f "body=${wiring_body}" >/dev/null 2>&1 \
					|| echo "::warning::REVIEW_FINAL_CI_WIRING pr=${wiring_pr} head=${wiring_head} comment=post_failed (the next call tries the update again)"
			else
				echo "::warning::REVIEW_FINAL_CI_WIRING pr=${wiring_pr} head=${wiring_head} comment=skipped reason=notes_unreadable (the branch update was refused; the next call tries again)"
			fi
			_pr_final_ci_wiring_log held update_branch_refused
			return 0
		fi
		if [ "${wiring_seen_rc}" -eq 1 ] || [ "${wiring_seen_rc}" -eq 3 ]; then
			# One PR read, only before a note would be posted: a head that
			# moved (another caller updated the branch) records nothing. The
			# hold marker needs a confirmed conflict (`mergeable: false`); any
			# other result (true, null while GitHub computes it, an unreadable
			# read) posts the one-time retry note first, so the next call tries
			# once more and the update lease is renewed at most twice per head.
			local wiring_after_json="" wiring_after_head="" wiring_after_mergeable=""
			wiring_after_json="$(gh_retry _safe_gh_jq "repos/${repo}/pulls/${wiring_pr}" 2>/dev/null || echo "")"
			wiring_after_head="$(printf '%s' "${wiring_after_json}" | jq -r 'if type == "object" then (.head.sha // "") else "" end' 2>/dev/null | tail -n1)"
			wiring_after_mergeable="$(printf '%s' "${wiring_after_json}" | jq -r 'if type == "object" then (.mergeable | tostring) else "" end' 2>/dev/null | tail -n1)"
			if [[ "${wiring_after_head}" =~ ^[0-9a-f]{40}$ ]] && [ "${wiring_after_head}" != "${wiring_head}" ]; then
				_pr_final_ci_wiring_log held head_moved
				return 0
			fi
			if [ "${wiring_after_mergeable}" != "false" ] && [ "${wiring_seen_rc}" -eq 1 ]; then
				# shellcheck disable=SC2016  # Markdown backticks, not expansions
				wiring_body="$(printf '**Final CI held: this branch'"'"'s `%s` is behind `%s`**\n\n`%s` has commits to `%s` that this branch lacks, and GitHub did not update the branch from `%s` this time (no merge conflict was reported), so the final CI was not started on head `%s`. The next check tries the update once more; if that also fails, the final CI waits until the branch is updated from `%s`.\n\n<!-- ai:final-ci-wiring-behind:v1 pr=%s head=%s reason=update_branch_failed -->' \
					"${wiring_wf}" "${wiring_base}" "${wiring_base}" "${wiring_path}" "${wiring_base}" "${wiring_head}" "${wiring_base}" "${wiring_pr}" "${wiring_head}")"
				# One attempt only: a retried POST whose first response was lost
				# would post a duplicate.
				_safe_gh_jq -X POST "repos/${repo}/issues/${wiring_pr}/comments" -f "body=${wiring_body}" >/dev/null 2>&1 \
					|| echo "::warning::REVIEW_FINAL_CI_WIRING pr=${wiring_pr} head=${wiring_head} comment=post_failed (the next call tries the update again)"
				_pr_final_ci_wiring_log held update_branch_failed
				return 0
			fi
			# The cause sentence follows the PR read: a conflict only when GitHub
			# reported one (a second refusal may come without one).
			local wiring_cause="because of a merge conflict"
			[ "${wiring_after_mergeable}" = "false" ] || wiring_cause="twice, without reporting a merge conflict"
			# shellcheck disable=SC2016  # Markdown backticks, not expansions
			wiring_body="$(printf '**Final CI held: this branch'"'"'s `%s` is behind `%s`**\n\n`%s` has commits to `%s` that this branch lacks. The final CI run starts from the branch'"'"'s own copy of that workflow but runs the scripts from `%s`, so on this head it would fail or never report its result. GitHub refused to update the branch from `%s` %s, so the final CI was not started on head `%s`. Update the branch from `%s` (resolving any conflict); the final CI then runs on the new head.\n\n<!-- ai:final-ci-wiring-behind:v1 pr=%s head=%s reason=update_branch_refused -->' \
				"${wiring_wf}" "${wiring_base}" "${wiring_base}" "${wiring_path}" "${wiring_base}" "${wiring_base}" "${wiring_cause}" "${wiring_head}" "${wiring_base}" "${wiring_pr}" "${wiring_head}")"
			# One attempt only: a retried POST whose first response was lost
			# would post a duplicate.
			_safe_gh_jq -X POST "repos/${repo}/issues/${wiring_pr}/comments" -f "body=${wiring_body}" >/dev/null 2>&1 \
				|| echo "::warning::REVIEW_FINAL_CI_WIRING pr=${wiring_pr} head=${wiring_head} comment=post_failed (the next call tries the update again)"
		else
			# The comment read failed: nothing is posted (no comment per tick),
			# so surface the refusal as a run-level warning instead.
			echo "::warning::REVIEW_FINAL_CI_WIRING pr=${wiring_pr} head=${wiring_head} comment=skipped reason=notes_unreadable (the branch update was refused; the next call tries again)"
		fi
		_pr_final_ci_wiring_log held update_branch_refused
		return 0
	fi
	if _pr_base_sync_observe_update_commit "${wiring_pr}" "${wiring_head}" "${wiring_base}"; then
		# The update number counts earlier sync markers; an unreadable count
		# falls back to 1 (as _pr_final_ci_refused_base_update).
		wiring_sync_number=1
		if _pr_base_sync_count "${wiring_pr}"; then
			wiring_sync_number=$(( PR_BASE_SYNC_COUNT + 1 ))
		fi
		local wiring_lead=""
		# shellcheck disable=SC2016  # Markdown backticks, not expansions
		wiring_lead="$(printf 'This branch'"'"'s `%s` lacks commits that `%s` (%s commit(s) ahead) made to it. The final CI run that the merge requires runs the branch'"'"'s copy of that workflow with the scripts from `%s`, so on the old head it would fail or never report its result.' "${wiring_path}" "${wiring_base}" "${wiring_behind_by:-?}" "${wiring_base}")"
		if [ "${wiring_entry}" = "stall_final_ci_failed" ]; then
			# Issue #11554: the stall path's update follows a failed final CI, so
			# it carries the review sweep's final-ci-base-sync tag and counts
			# against the shared FINAL_CI_SWEEP_BASE_SYNC_MAX cap
			# (_pr_base_sync_count's PR_BASE_SYNC_FINAL_CI_COUNT).
			# shellcheck disable=SC2016  # Markdown backticks, not expansions
			wiring_lead="$(printf 'The final CI run on this head failed under the branch'"'"'s older `%s`; `%s` (%s commit(s) ahead) changed it since, so the run tested the base'"'"'s scripts against the old workflow steps. The branch now carries the current base and the final CI run tests that combination. <!-- ai:final-ci-base-sync:v1 pr=%s -->' "${wiring_path}" "${wiring_base}" "${wiring_behind_by:-?}" "${wiring_pr}")"
		elif [ "${wiring_entry}" = "stall_inherited_check" ]; then
			# Issue #12279: never the final-ci-base-sync tag (not the sweep's
			# cap); the inherited-check tag binds the cap to the base tip the
			# caller checked (_pr_base_sync_count's PR_BASE_SYNC_INHERITED_CHECK_*).
			# shellcheck disable=SC2016  # Markdown backticks, not expansions
			wiring_lead="$(printf 'The checks that failed on this head pass on `%s`'"'"'s current tip `%s` (%s commit(s) ahead), so they failed on code the branch inherited from an older base. The branch now carries the current base, and the checks run again on the update head. <!-- ai:inherited-check-sync:v1 pr=%s base=%s -->' "${wiring_base}" "${wiring_tip:-?}" "${wiring_behind_by:-?}" "${wiring_pr}" "${wiring_tip}")"
		fi
		PR_BASE_SYNC_MARKER_LEAD="${wiring_lead}" \
			_pr_base_sync_marker_post "${wiring_pr}" "${wiring_head}" "${wiring_sync_number}" "${MERGE_BASE_FRESHNESS_MAX_SYNCS:-2}" \
			"${PR_BASE_SYNC_BASE_SHA}" "${PR_BASE_SYNC_MERGE_SHA}"
		_pr_base_sync_dispatch_final_ci "${wiring_pr}" "${wiring_head}" "${PR_BASE_SYNC_MERGE_SHA}"
		_pr_final_ci_wiring_log updated ci_wiring_behind
	else
		echo "MERGE_BASE_SYNC_MARKER pr=${wiring_pr} head_sha=${wiring_head} outcome=skipped reason=${PR_BASE_SYNC_OBSERVE_REASON:-head_not_observed}"
		_pr_final_ci_wiring_log requested "${PR_BASE_SYNC_OBSERVE_REASON:-head_not_observed}"
	fi
	return 0
}

# ---------------------------------------------------------------------------
# Shared merge-tree conflict probe (merge-lease Phase 4, Refs #9781; plan
# docs/plans/merge-lease-parallel-merges-plan.md D9).
#
# Lifted near-verbatim from scripts/review_merge_train.sh _mt_conflict_probe
# (issue #6570) under the plan's `_pr_*` names, so the freshness gate and
# the merge lease can probe without sourcing the merge train. The train's
# `_mt_git`, `_mt_git_fetch`, `_mt_probe_repo_init`, `_mt_probe_repo_cleanup`
# and `_mt_conflict_probe` are thin wrappers over these (plan D9) whenever the
# staged library has them (`declare -F`); they keep their own body only as the
# fallback for an older staged library. The wrappers set these optional
# overrides as `local` variables, so they apply to that call only (bash
# dynamic scope) and never leak into the lease or freshness callers:
#   _PR_PROBE_DIR_PREFIX  probe directory name prefix (default
#                         pr-merge-tree-probe; the train: merge-train-probe)
#   _PR_PROBE_REPO_SLUG   owner/repo of the origin (default
#                         PR_CHECKS_REPOSITORY, then GITHUB_REPOSITORY)
#   _PR_PROBE_LOG_PREFIX  log prefix (default PR_MERGE_TREE_PROBE_REPO)
#   _PR_PROBE_LOG_FN      a function that prints the log line (default: echo
#                         to stderr; the train passes _mt_log, its stdout)
# One probe repository serves the whole process, whichever caller creates it.
#
#   _pr_merge_tree_probe <sha_a> <sha_b>
#       Sets _PR_PROBE_RESULT to none (the two commits merge cleanly),
#       conflict (_PR_PROBE_PATHS lists the conflicted paths) or unknown
#       (bad input, missing objects, fetch failure, too-shallow history, or
#       any other git outcome). Always returns 0 and prints nothing on
#       stdout, so callers that print one word stay intact.
#
# API budget: none. Missing commits are fetched by SHA (120 s timeout,
# --no-tags --no-write-fetch-head; --depth=200 only in the private
# repository or an already-shallow clone). Outside a git checkout the probe
# uses a private bare repository under RUNNER_TEMP (or TMPDIR) whose origin
# is ${GITHUB_SERVER_URL}/<repo>.git; GH_TOKEN (or GITHUB_TOKEN)
# authenticates the fetch through GIT_CONFIG_* variables exported in a
# subshell, never argv or a config file. Logs
# `PR_MERGE_TREE_PROBE_REPO outcome=created|unavailable` on stderr.
# merge-tree writes only objects; it runs no hooks.
declare -gA _PR_PROBE_FETCHED_SHA=()
_PR_GIT_PROBE_OK=""
_PR_PROBE_RESULT="unknown"
_PR_PROBE_PATHS=""
_PR_PROBE_TREE=""
_PR_PROBE_GIT_DIR=""
# Prefix of the probe directory this process created (the EXIT-trap cleanup
# runs outside the creating call, so it cannot read the caller's override).
_PR_PROBE_DIR_ACTIVE_PREFIX="pr-merge-tree-probe"

# git in the probe repository when one was created, else in the cwd checkout.
_pr_mt_git()
{
	if [ -n "${_PR_PROBE_GIT_DIR}" ]; then
		git --git-dir="${_PR_PROBE_GIT_DIR}" "$@"
	else
		git "$@"
	fi
}

# `_pr_mt_git_fetch <seconds> <fetch args...>`: git fetch under `timeout`, in
# the probe repository when one exists. For an https origin the token rides
# as an HTTP extraheader through GIT_CONFIG_* variables exported in a
# subshell, so it never reaches argv (ps) or a config file.
_pr_mt_git_fetch()
{
	local fetch_timeout="$1"
	shift
	(
		local token="${GH_TOKEN:-${GITHUB_TOKEN:-}}" server="${GITHUB_SERVER_URL:-https://github.com}" basic
		local -a git_dir_args=()
		if [ -n "${_PR_PROBE_GIT_DIR}" ]; then
			git_dir_args=(--git-dir="${_PR_PROBE_GIT_DIR}")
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

_pr_probe_repo_cleanup()
{
	if [ -n "${_PR_PROBE_GIT_DIR}" ] && [[ "${_PR_PROBE_GIT_DIR}" == */"${_PR_PROBE_DIR_ACTIVE_PREFIX:-pr-merge-tree-probe}".* ]]; then
		rm -rf -- "${_PR_PROBE_GIT_DIR}"
	fi
}

# `_pr_probe_repo_log <message>`: one probe-repository log line through
# _PR_PROBE_LOG_FN when it names a function, else on stderr.
_pr_probe_repo_log()
{
	if [ -n "${_PR_PROBE_LOG_FN:-}" ] && declare -F "${_PR_PROBE_LOG_FN}" >/dev/null 2>&1; then
		"${_PR_PROBE_LOG_FN}" "$1"
	else
		echo "$1" >&2
	fi
}

# Create the private probe repository; returns 1 (probe stays unknown) when
# the repository slug is unusable or git cannot create it. The cleanup is
# chained onto the caller's EXIT trap instead of replacing it.
_pr_probe_repo_init()
{
	local server="${GITHUB_SERVER_URL:-https://github.com}" probe_dir
	local probe_repo="${_PR_PROBE_REPO_SLUG:-${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}}" probe_prev_trap=""
	local probe_log="${_PR_PROBE_LOG_PREFIX:-PR_MERGE_TREE_PROBE_REPO}" probe_prefix="${_PR_PROBE_DIR_PREFIX:-pr-merge-tree-probe}"
	# Overrides come from code, never from input: anything but [A-Za-z0-9_-]
	# falls back to the defaults.
	[[ "${probe_log}" =~ ^[A-Za-z0-9_]+$ ]] || probe_log="PR_MERGE_TREE_PROBE_REPO"
	[[ "${probe_prefix}" =~ ^[A-Za-z0-9_-]+$ ]] || probe_prefix="pr-merge-tree-probe"
	# `..` is rejected as in _pr_ensure_final_ci: the slug becomes part of the origin URL.
	if ! [[ "${probe_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [[ "${probe_repo}" == *..* ]]; then
		_pr_probe_repo_log "${probe_log} outcome=unavailable reason=invalid_repository"
		return 1
	fi
	if ! probe_dir="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/${probe_prefix}.XXXXXX" 2>/dev/null)" \
		|| ! env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE -u GIT_OBJECT_DIRECTORY -u GIT_COMMON_DIR git init -q --bare "${probe_dir}" >/dev/null 2>&1 \
		|| ! env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE -u GIT_OBJECT_DIRECTORY -u GIT_COMMON_DIR git --git-dir="${probe_dir}" remote add origin "${server%/}/${probe_repo}.git" >/dev/null 2>&1; then
		[ -n "${probe_dir:-}" ] && rm -rf -- "${probe_dir}"
		_pr_probe_repo_log "${probe_log} outcome=unavailable reason=init_failed"
		return 1
	fi
	_PR_PROBE_GIT_DIR="${probe_dir}"
	_PR_PROBE_DIR_ACTIVE_PREFIX="${probe_prefix}"
	probe_prev_trap="$(trap -p EXIT)"
	if [ -n "${probe_prev_trap}" ]; then
		eval "set -- ${probe_prev_trap}"
		probe_prev_trap="${3:-}"
	fi
	# shellcheck disable=SC2064
	trap -- "_pr_probe_repo_cleanup${probe_prev_trap:+; ${probe_prev_trap}}" EXIT
	_pr_probe_repo_log "${probe_log} outcome=created origin=${server%/}/${probe_repo}.git"
	return 0
}

# 0 when merge-tree probes can run here (issue #10664: extracted from
# _pr_merge_tree_probe so a caller can fetch into the probe repository
# before probing). The first call decides once per process: a merge-tree
# self-test in the cwd checkout, else the private probe repository outside a
# checkout, else no.
_pr_merge_tree_probe_ready()
{
	if [ -z "${_PR_GIT_PROBE_OK}" ]; then
		if git merge-tree --write-tree --name-only --no-messages HEAD HEAD >/dev/null 2>&1; then
			_PR_GIT_PROBE_OK="yes"
		elif ! git rev-parse --git-dir >/dev/null 2>&1 && _pr_probe_repo_init; then
			# No checkout here: probe in the private repository instead.
			_PR_GIT_PROBE_OK="yes"
		else
			_PR_GIT_PROBE_OK="no"
		fi
	fi
	[ "${_PR_GIT_PROBE_OK}" = "yes" ]
}

_pr_merge_tree_probe()
{
	local own_sha="$1" other_sha="$2" probe_sha probe_out="" probe_rc=0
	local -a probe_missing=() probe_depth=()
	_PR_PROBE_RESULT="unknown"
	_PR_PROBE_PATHS=""
	_PR_PROBE_TREE=""
	if ! [[ "${own_sha}" =~ ^[0-9a-f]{40}$ && "${other_sha}" =~ ^[0-9a-f]{40}$ ]]; then
		return 0
	fi
	_pr_merge_tree_probe_ready || return 0
	for probe_sha in "${own_sha}" "${other_sha}"; do
		if ! _pr_mt_git cat-file -e "${probe_sha}^{commit}" 2>/dev/null; then
			[ "${_PR_PROBE_FETCHED_SHA[${probe_sha}]:-}" = "failed" ] && return 0
			probe_missing+=("${probe_sha}")
		fi
	done
	if [ "${#probe_missing[@]}" -gt 0 ]; then
		# The private probe repository starts empty: fetch shallow there too.
		if [ -n "${_PR_PROBE_GIT_DIR}" ] || [ "$(git rev-parse --is-shallow-repository 2>/dev/null || true)" = "true" ]; then
			probe_depth=(--depth=200)
		fi
		if ! _pr_mt_git_fetch 120 --no-tags --quiet --no-write-fetch-head \
			${probe_depth[@]+"${probe_depth[@]}"} origin "${probe_missing[@]}" >/dev/null 2>&1; then
			for probe_sha in "${probe_missing[@]}"; do
				_PR_PROBE_FETCHED_SHA[${probe_sha}]="failed"
			done
			return 0
		fi
		for probe_sha in "${probe_missing[@]}"; do
			if _pr_mt_git cat-file -e "${probe_sha}^{commit}" 2>/dev/null; then
				_PR_PROBE_FETCHED_SHA[${probe_sha}]="ok"
			else
				_PR_PROBE_FETCHED_SHA[${probe_sha}]="failed"
				return 0
			fi
		done
	fi
	probe_out="$(_pr_mt_git merge-tree --write-tree --name-only --no-messages "${own_sha}" "${other_sha}" 2>/dev/null)" || probe_rc=$?
	case "${probe_rc}" in
		0)
			_PR_PROBE_RESULT="none"
			_PR_PROBE_TREE="$(printf '%s\n' "${probe_out}" | sed -n '1p')"
			;;
		1)
			_PR_PROBE_RESULT="conflict"
			_PR_PROBE_PATHS="$(printf '%s\n' "${probe_out}" | sed '1d' | sed '/^$/d' | sort -u)"
			;;
		*) _PR_PROBE_RESULT="unknown" ;;
	esac
	return 0
}

# `_pr_soft_merge_tree_probe <own_sha> <other_sha>`: the probe the soft path
# class uses (freshness and merge-mode lease). A clean merge counts only when
# every path whose merged content matches neither side (content combined
# from both) is soft. merge-ort follows renames, and git before 2.45 has no
# switch to turn that off in merge-tree, so a soft path renamed to a hard
# path on one side and edited on the other merges "clean" into the hard
# path. That path then differs from both sides, and the result drops to
# unknown (fail closed: overlap / wait). _PR_PROBE_HARD_COMBINED lists such
# paths. Always returns 0 and prints nothing on stdout.
_PR_PROBE_HARD_COMBINED=""
_pr_soft_merge_tree_probe()
{
	local soft_own="$1" soft_other="$2" soft_from_own soft_from_other soft_combined soft_chk_entries soft_chk_p
	_PR_PROBE_HARD_COMBINED=""
	_pr_merge_tree_probe "${soft_own}" "${soft_other}"
	[ "${_PR_PROBE_RESULT}" = "none" ] || return 0
	if ! [[ "${_PR_PROBE_TREE}" =~ ^[0-9a-f]{40}$ ]] \
		|| ! soft_from_own="$(_pr_mt_git diff-tree -r --no-renames --name-only "${soft_own}" "${_PR_PROBE_TREE}" 2>/dev/null)" \
		|| ! soft_from_other="$(_pr_mt_git diff-tree -r --no-renames --name-only "${soft_other}" "${_PR_PROBE_TREE}" 2>/dev/null)"; then
		_PR_PROBE_RESULT="unknown"
		return 0
	fi
	[ -n "${soft_from_own}" ] && [ -n "${soft_from_other}" ] || return 0
	soft_combined="$(grep -Fx -f <(printf '%s\n' "${soft_from_own}") <(printf '%s\n' "${soft_from_other}") | sort -u || true)"
	soft_chk_entries="$(_merge_lease_soft_entries 2>/dev/null)"
	while IFS= read -r soft_chk_p; do
		[ -n "${soft_chk_p}" ] || continue
		_merge_lease_soft_path "${soft_chk_p}" "${soft_chk_entries}" && continue
		_PR_PROBE_HARD_COMBINED+="${soft_chk_p}"$'\n'
	done <<< "${soft_combined}"
	_PR_PROBE_HARD_COMBINED="${_PR_PROBE_HARD_COMBINED%$'\n'}"
	[ -z "${_PR_PROBE_HARD_COMBINED}" ] || _PR_PROBE_RESULT="unknown"
	return 0
}

# ---------------------------------------------------------------------------
# Soft path class (merge-lease Phase 4, Refs #9781; plan D1/D2).
#
# Paths in MERGE_LEASE_SOFT_PATHS (fragment directories and generated or
# append-mostly docs) do not count as overlap on their own: when every path
# a PR shares with the base (freshness) or with the lease holder (merge
# mode) is soft, a `git merge-tree` probe decides, and only a clean merge
# relaxes the decision. Any shared non-soft path keeps today's rule before
# any probe runs; a probe that cannot decide keeps it too.
#
# Env: MERGE_LEASE_SOFT_PATHS (default
# README.md,agents.md,AGENTS.md,docs/INVENTORY.md,CHANGELOG.md,agents.d/,changelog.d/).
# Comma-separated; an entry ending in `/` is a literal directory prefix,
# any other entry an exact path. Entries with glob characters (`*`, `?`,
# `[`), a leading `/` or a `..` segment are skipped with a warning. An empty
# value, `none` or `off` (case-insensitive) turns the class off, which is
# exactly the behaviour before Phase 4.

# Prints the usable entries, one per line.
_merge_lease_soft_entries()
{
	local soft_raw soft_entry
	soft_raw="${MERGE_LEASE_SOFT_PATHS-README.md,agents.md,AGENTS.md,docs/INVENTORY.md,CHANGELOG.md,agents.d/,changelog.d/}"
	case "$(printf '%s' "${soft_raw}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" in
		""|none|off) return 0 ;;
	esac
	local -a soft_parts=()
	IFS=',' read -r -a soft_parts <<< "${soft_raw}"
	for soft_entry in ${soft_parts[@]+"${soft_parts[@]}"}; do
		soft_entry="${soft_entry#"${soft_entry%%[![:space:]]*}"}"
		soft_entry="${soft_entry%"${soft_entry##*[![:space:]]}"}"
		[ -n "${soft_entry}" ] || continue
		case "${soft_entry}" in
			*'*'*|*'?'*|*'['*|/*|..|../*|*/..|*/../*)
				echo "::warning::MERGE_LEASE_SOFT_PATHS entry '${soft_entry}' is not a literal relative path or directory prefix; ignoring it." >&2
				continue
				;;
		esac
		printf '%s\n' "${soft_entry}"
	done
	return 0
}

# 0 when <path> is in the soft class (literal comparison; no glob is
# evaluated). Optional <entries> (newline list) skips re-reading the env.
_merge_lease_soft_path()
{
	local soft_p="$1" soft_entries soft_e
	if [ "$#" -ge 2 ]; then
		soft_entries="$2"
	else
		soft_entries="$(_merge_lease_soft_entries 2>/dev/null)"
	fi
	[ -n "${soft_p}" ] && [ -n "${soft_entries}" ] || return 1
	while IFS= read -r soft_e; do
		[ -n "${soft_e}" ] || continue
		[[ "${soft_p}" == "${soft_e}" ]] && return 0
		[[ "${soft_e}" == */ && "${soft_p}" == "${soft_e}"* ]] && return 0
	done <<< "${soft_entries}"
	return 1
}

# `_merge_lease_split_soft <newline list>`: sets _MERGE_LEASE_HARD_LIST and
# _MERGE_LEASE_SOFT_LIST (newline-separated) in the caller's shell. With the
# class off every path is hard.
_merge_lease_split_soft()
{
	local split_list="$1" split_p split_entries
	_MERGE_LEASE_HARD_LIST=""
	_MERGE_LEASE_SOFT_LIST=""
	split_entries="$(_merge_lease_soft_entries 2>/dev/null)"
	# Ignored MERGE_LEASE_SOFT_PATHS entries warn once per process, not once
	# per call (the multi-holder paths call this per holder per candidate).
	if [ -z "${_MERGE_LEASE_SOFT_WARNED:-}" ]; then
		_MERGE_LEASE_SOFT_WARNED=1
		_merge_lease_soft_entries >/dev/null
	fi
	while IFS= read -r split_p; do
		[ -n "${split_p}" ] || continue
		if [ -n "${split_entries}" ] && _merge_lease_soft_path "${split_p}" "${split_entries}"; then
			_MERGE_LEASE_SOFT_LIST+="${split_p}"$'\n'
		else
			_MERGE_LEASE_HARD_LIST+="${split_p}"$'\n'
		fi
	done <<< "${split_list}"
	_MERGE_LEASE_HARD_LIST="${_MERGE_LEASE_HARD_LIST%$'\n'}"
	_MERGE_LEASE_SOFT_LIST="${_MERGE_LEASE_SOFT_LIST%$'\n'}"
	return 0
}

# ---------------------------------------------------------------------------
# Merge lease (2026-11-17; follow-up to #9642, answers Q1-Q5: A).
#
# Why: approved PRs into `main` were updated from `main` up to six times
# without merging (#9367 update 6, #9368 update 5). Every update made a head
# that needed a full CI run, which took 1.5-2.5 hours on the congested runner
# pool, and `main` moved again under a shared file before it finished. N
# approved PRs racing meant every merge invalidated the others.
#
# The lease serializes the expensive part per base branch. Only the PR that
# holds the lease for a base may update its branch from that base (and so
# start the combined-tree CI run). Another PR that needs an update waits
# without updating, labelled MERGE_LEASE_WAIT_LABEL. While a lease is held, a
# PR that needs no update still merges at once unless it changes a file the
# holder changes (that merge would make the holder's CI run stale).
#
# Storage: one ref per base, MERGE_LEASE_REF_PREFIX<base> (default
# refs/merge-lease/<base>), pointing at a commit whose message is the lease
# record:
#   merge-lease v1 / state=held|released / base= / pr= / head= / expires=<epoch>
#   / updated=<epoch> / paths: followed by one path per line, or `*`
# Every write creates a child of the commit the writer read and moves the ref
# with a fast-forward-only PATCH (force=false), so two writers that read the
# same record cannot both win: the second PATCH is not a fast-forward and is
# refused. That is the compare-and-swap. A ref outside refs/heads and
# refs/tags starts no workflow. The first write creates the ref (POST
# git/refs; a concurrent create loses with "already exists").
#
# Order (who gets a free lease): MERGE_TRAIN_PRIORITY_LABELS on the PR first,
# then the lowest PR number, the merge train's rule. Issue #10980: a
# same-repository PR whose diff adds or changes a `changelog.d/*.md` fragment
# whose first line is `<!-- changelog: security -->` ranks with the priority
# group in the gate call and gets `ai:security` at its wait label (only while
# `ai:security` is in MERGE_TRAIN_PRIORITY_LABELS; see
# _merge_lease_security_priority_apply). The merge-train release
# step (scripts/review_merge_train.sh, every poll tick and every PR close)
# frees a lease whose holder closed or whose expiry passed, then reserves it
# for the first waiter and re-dispatches that waiter's review.
#
# Fail-open: the lease only ever delays an update or a merge. Any read or
# write failure logs MERGE_LEASE ... outcome=unavailable and the caller
# behaves as before the lease existed.
#
# Env: MERGE_LEASE_ENABLED (default true; true/1/yes/on), MERGE_LEASE_TTL_MINUTES
# (default 480, 30-1440; renewed each time the holder updates),
# MERGE_LEASE_MAX_HOLD_MINUTES (default 720, at least the TTL; no renewal
# after that long since first acquisition),
# MERGE_LEASE_REF_PREFIX (default refs/merge-lease/), MERGE_LEASE_WAIT_LABEL
# (default ai:merge-lease-wait), MERGE_LEASE_MAX_PATHS (default 200; a holder
# with more paths is recorded as `*`, which every PR overlaps).
#
# API budget (§15): a read is one `git/matching-refs` call plus one
# `git/commits/<sha>` read when the ref exists. A read seeded through
# _MERGE_LEASE_READ_SEED_SHA (merge-train tick only) is that one
# `git/commits/<sha>` read. A write adds one `git/commits`
# POST, one ref PATCH (or POST on first use) and, on first use only, one
# `commits/<base>` read for a tree. The update path adds one paginated
# `pulls?base=` listing when the lease is free (queue order). A wait adds one
# label POST. The holder's paths come from _pr_base_freshness's existing
# files read (PR_BASE_FRESHNESS_PR_PATHS); a merge-mode check against a
# holder reads the PR's files only when that cache is for another PR.
# Issue #10980: the security-fragment scan reuses that same files read
# (PR_BASE_FRESHNESS_SECURITY_FRAGMENT) and the gate's listing; a wait adds at
# most one `pulls/<n>` read (only when the caller holds no listing row; §14
# audit: the held and final-CI wait paths hold no labels for the PR) plus one
# `ai:security` label POST, once per process, and only for a same-repository
# PR whose security fragment was detected. A PR whose freshness check never
# read its files (up to date) is scanned from the merge-mode gate's own paths
# read (_merge_lease_security_files_prefetch, no extra call); elsewhere only
# the review job reads it, at most once per PR per process through
# gh_pr_cached_read (_merge_lease_security_fragment_fill; keyed without a head
# SHA, so it can be one live files read), so a tick adds no files read.
#
# Log: `MERGE_LEASE pr=<n> base=<ref> mode=update|merge|tick outcome=<word>
# reason=<token> holder=<n|-> blocker=<n|->`.
# Metrics (observability only; merge-lease-parallel Phase 1, Refs #9781):
# `MERGE_LEASE_METRIC event=<e> base=<ref|-> pr=<n|-> mode=update|merge|tick
# reason=<token> holder=<n|-> hold_s=<n|-> waiters=<n|-> ts=<epoch|->`, one
# line after each gate and tick decision (_merge_lease_metric). Env:
# MERGE_LEASE_METRICS_ENABLED (default true; true/1/yes/on). No API call;
# a metric failure never changes a decision.
# Revocation, grant-time eligibility and skip-until-head-changes
# (merge-lease-parallel Phase 2, Refs #9781): _merge_lease_pr_eligible tells
# whether a holder or waiter can still merge (not draft, no `[skip ai]` title,
# a pipeline-posted ai-review/head-gate success on the head, final CI not
# failed). The merge-train tick revokes an ineligible or idle holder and
# grants only to an eligible waiter. A PR released for being expired or
# ineligible is recorded as `skip=<pr>:<head>` lines in the lease record
# (between `updated=` and `paths:`, at most 50) and is passed over in queue
# order until its head SHA changes. Env (defaults here):
# MERGE_LEASE_REVOKE_ENABLED (default true; false turns off revocation,
# eligibility, the skip list and `skip=` writes, so the record is byte-for-byte
# the old format), MERGE_LEASE_IDLE_MINUTES (default 180, 0-1440; 0 turns the
# idle test off). Every read failure is eligible (fail-open).
# Hold labels (Refs #9969): a PR carrying a label listed in
# MERGE_LEASE_HOLD_LABELS (default ai:needs-human,ai:security-pass-failed,
# ai:review-blocked,ai:scope-blocked; comma-separated, case-insensitive exact
# names; empty, none or off turns the test off; the wait label is never a
# hold label) is ineligible at once (reason hold_label, revoked_hold_label
# for a holder). Labels come from the open-PR listing already read; no call.
# Forward-merge priority (merge-lease-parallel Phase 3, Refs #9781): the
# order is a priority label or a same-repository head ref starting with an
# entry of MERGE_LEASE_PRIORITY_HEAD_PREFIXES, then the lowest PR number.
# Env (default here): MERGE_LEASE_PRIORITY_HEAD_PREFIXES (default
# auto/forward-merge-stable-; comma-separated literal prefixes; empty, none
# or off turns it off). The head ref comes from the listing already read.
# Several holders per base (merge-lease-parallel Phase 5, Refs #9781):
# MERGE_LEASE_MAX_HOLDERS (default 2 since #10124, 1-5; set 1 for the
# single-holder lease; empty or whitespace-only gives 2 without a warning,
# any other value that is not a whole number of at most three digits gives 2
# with a warning, 0 gives 1 and 6-999 give 5) PRs whose paths are pairwise disjoint
# (Phase 4 soft class included) may hold one base's lease at once. With 2+
# live holders the record keeps pr=/head=/acquired=/updated= for the primary,
# expires= is the latest holder expiry (an old v1 reader then sees the primary
# plus the union of paths: a stricter lease, never a weaker one), and lines
# before `paths:` list every holder:
#   holder=<pr> head=<sha|> expires=<epoch> acquired=<epoch> updated=<epoch>
#   holder_path=<pr> <path>   (one per path; `*` for a holder over the cap)
# `paths:` holds the union, or `*`. One holder is written in the v1 shape, so
# with MERGE_LEASE_MAX_HOLDERS=1 the code path, record bytes, log lines and API
# calls are those of Phases 1-4. _merge_lease_read sets MERGE_LEASE_HOLDER_ROWS
# (live rows `pr head expires acquired updated`, head `-` when unknown,
# primary first), MERGE_LEASE_HOLDER_ALL_ROWS (expired rows too),
# MERGE_LEASE_HOLDER_PATHS (`pr<TAB>path` lines) and MERGE_LEASE_HOLDER_COUNT;
# the scalar MERGE_LEASE_* fields describe the primary (an expired primary
# is replaced in memory by the oldest-acquired live holder) and
# MERGE_LEASE_PATHS is the union. MERGE_LEASE_BLOCKER stays one PR number.
# The `MERGE_LEASE` line gains a trailing ` holders=<n>` only with 2+ live
# holders. API: none extra at 1; above 1 an update-mode acquisition reads the
# files of each queue candidate ahead of the caller (at most 10).
# ---------------------------------------------------------------------------

_merge_lease_enabled()
{
	case "$(printf '%s' "${MERGE_LEASE_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
		true|1|yes|on) return 0 ;;
	esac
	return 1
}

_merge_lease_ttl_seconds()
{
	local lease_ttl_minutes="${MERGE_LEASE_TTL_MINUTES:-480}"
	[[ "${lease_ttl_minutes}" =~ ^[0-9]+$ ]] || lease_ttl_minutes=480
	[ "${lease_ttl_minutes}" -ge 30 ] || lease_ttl_minutes=30
	[ "${lease_ttl_minutes}" -le 1440 ] || lease_ttl_minutes=1440
	echo $((lease_ttl_minutes * 60))
}

# Longest total hold from first acquisition (MERGE_LEASE_MAX_HOLD_MINUTES,
# default 720, never below the TTL), after which the holder stops renewing.
_merge_lease_max_hold_seconds()
{
	local lease_hold_minutes="${MERGE_LEASE_MAX_HOLD_MINUTES:-720}" lease_hold_ttl
	[[ "${lease_hold_minutes}" =~ ^[0-9]+$ ]] || lease_hold_minutes=720
	lease_hold_ttl="$(_merge_lease_ttl_seconds)"
	[ $((lease_hold_minutes * 60)) -ge "${lease_hold_ttl}" ] || lease_hold_minutes=$((lease_hold_ttl / 60))
	echo $((lease_hold_minutes * 60))
}

# Judge-decision grant signal (issue #9987): the review-blocked judge posts a
# `success` commit status under this context on the judged head when it decided
# to merge but deferred for the lease (_pr_judge_merge_pending_mark). The tick
# counts it, for a waiter only, in place of a pending or absent head-gate
# (_merge_lease_pr_eligible). Not an env input: a fixed contract name, like
# REVIEW_HEAD_GATE_CONTEXT in scripts/review_head_gate.sh.
MERGE_LEASE_JUDGE_DECISION_CONTEXT="ai-review/judge-merge-pending"

# Phase 2 kill switch: MERGE_LEASE_REVOKE_ENABLED (default true; true/1/yes/on).
_merge_lease_revoke_enabled()
{
	case "$(printf '%s' "${MERGE_LEASE_REVOKE_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
		true|1|yes|on) return 0 ;;
	esac
	return 1
}

# Waiter recovery (issue #11227): MERGE_LEASE_WAITER_RECOVERY_ENABLED. Unset,
# empty or `true` (any case) keeps _merge_lease_waiter_recovery on; `false`
# turns it off; any other value also turns it off and prints one ::warning::
# per process (the value itself is not echoed). Gates only the new writers;
# existing lease, release and merge paths never read it.
_MERGE_LEASE_WAITER_RECOVERY_WARNED=""
_merge_lease_waiter_recovery_enabled()
{
	local wr_flag=""
	wr_flag="$(printf '%s' "${MERGE_LEASE_WAITER_RECOVERY_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')" || wr_flag=""
	case "${wr_flag}" in
		""|true) return 0 ;;
		false) return 1 ;;
	esac
	if [ -z "${_MERGE_LEASE_WAITER_RECOVERY_WARNED}" ]; then
		_MERGE_LEASE_WAITER_RECOVERY_WARNED="true"
		echo "::warning::MERGE_LEASE_WAITER_RECOVERY_ENABLED=<invalid> is not true/false; waiter recovery is off"
	fi
	return 1
}

# Source-issue guard (issue #10241, G4): MERGE_LEASE_SOURCE_ISSUE_GUARD_ENABLED
# (default true). Only `false` (any case) turns it off; any other value keeps it.
_merge_lease_source_issue_guard_enabled()
{
	[ "$(printf '%s' "${MERGE_LEASE_SOURCE_ISSUE_GUARD_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" != "false" ]
}

# _merge_lease_not_planned_source_prs <rows_json> [<base>] [<candidate>] [<mode>]
# (issue #10241, G4): the waiters whose source issue was closed as not
# planned, so neither the tick nor the update-mode gate grants the lease to an
# orphan of an unblock re-issue.
# Batching contract (CLAUDE.md §14):
#   input     - a JSON array of open-PR rows: the tick's per-base rows {number,
#               head, head_repo, labels, ...} or a REST `pulls` listing (also
#               slurped pages) whose `head` is an object (the gate's listing;
#               no extra listing read).
#   selection - rows carrying the wait label (or numbered <candidate>, the
#               gate's caller, labelled or not) whose head repository is this
#               repository and whose head is `ai/issue-<n>`; at most 50
#               distinct issues in ascending PR order (the rest stay
#               unchecked: fail open).
#   calls     - exactly one `gh api graphql` with aliases
#               `i<n>: issue(number:<n>){number state stateReason}`, and none
#               when no row qualifies. Aliases are built from integers only.
#   output    - newline-separated PR numbers whose source issue is CLOSED with
#               stateReason NOT_PLANNED.
#   fail-open - a failed, empty or unreadable read prints nothing, logs
#               `MERGE_LEASE pr=- base=<b> mode=<mode> outcome=unavailable
#               reason=source_issue_read_failed` on stderr and returns 0 (the
#               caller grants as before). gh_retry drops a failed attempt's
#               stdout, so a reply with an error on one alias (a deleted
#               issue) is also a failed read. <mode> defaults to `tick`.
_merge_lease_not_planned_source_prs()
{
	local lease_rows="$1" lease_base="${2:--}" lease_cand="${3:-}" lease_mode="${4:-tick}" lease_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local lease_pairs lease_issues lease_issue lease_query="" lease_out="" lease_closed lease_total
	[ -n "${lease_repo}" ] || return 0
	[[ "${lease_cand}" =~ ^[1-9][0-9]*$ ]] || lease_cand=""
	[[ "${lease_mode}" =~ ^[a-z]{1,10}$ ]] || lease_mode="tick"
	lease_pairs="$(jq -r --arg l "${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}" --arg r "${lease_repo}" --arg c "${lease_cand}" '
		[ .[]? | if type == "array" then .[] else . end
		| select(type == "object" and (.number | type) == "number")
		| { number,
			head: (if (.head | type) == "object" then (.head.ref // "") else (.head // "") end),
			head_repo: (if (.head | type) == "object" then (.head.repo.full_name // "") else (.head_repo // "") end),
			names: [ (.labels // [])[] | if type == "object" then .name else . end ] }
		| select(((.head_repo | tostring) | ascii_downcase) == ($r | ascii_downcase))
		| select(((.number | tostring) == $c) or (.names | index($l) != null))
		| select(.head | type == "string" and test("^ai/issue-[1-9][0-9]{0,8}$"))
		| {pr: .number, issue: (.head | ltrimstr("ai/issue-"))} ] | unique_by(.pr) | sort_by(.pr) | .[] | "\(.pr) \(.issue)"' <<< "${lease_rows}" 2>/dev/null)" || lease_pairs=""
	[ -n "${lease_pairs}" ] || return 0
	lease_issues="$(awk '!seen[$2]++ { print $2 }' <<< "${lease_pairs}")"
	lease_total="$(grep -c . <<< "${lease_issues}" || true)"
	if [ "${lease_total:-0}" -gt 50 ]; then
		echo "MERGE_LEASE pr=- base=${lease_base} mode=${lease_mode} outcome=truncated reason=source_issue_cap checked=50 total=${lease_total}" >&2
		lease_issues="$(head -n 50 <<< "${lease_issues}")"
	fi
	while IFS= read -r lease_issue; do
		[[ "${lease_issue}" =~ ^[1-9][0-9]{0,8}$ ]] || continue
		lease_query="${lease_query} i${lease_issue}:issue(number:${lease_issue}){number state stateReason}"
	done <<< "${lease_issues}"
	[ -n "${lease_query}" ] || return 0
	# gh_retry hands back only a successful attempt's stdout: a failed read
	# (an error on one alias included) leaves lease_out empty, checked below.
	# shellcheck disable=SC2016
	lease_out="$(gh_retry gh api graphql -f query='query($owner:String!,$name:String!){repository(owner:$owner,name:$name){'"${lease_query}"' }}' \
		-f owner="${lease_repo%%/*}" -f name="${lease_repo#*/}" 2>/dev/null)" || true
	if [ -z "${lease_out//[[:space:]]/}" ] || ! jq -e '.data.repository | type == "object"' >/dev/null 2>&1 <<< "${lease_out}" \
		|| ! lease_closed="$(jq -r '.data.repository
		| to_entries[] | select(.key | test("^i[0-9]+$")) | .value
		| select(type == "object" and .state == "CLOSED" and .stateReason == "NOT_PLANNED" and (.number | type) == "number") | .number' <<< "${lease_out}" 2>/dev/null)"; then
		echo "MERGE_LEASE pr=- base=${lease_base} mode=${lease_mode} outcome=unavailable reason=source_issue_read_failed" >&2
		return 0
	fi
	[ -n "${lease_closed}" ] || return 0
	awk 'NR == FNR { if ($1 != "") closed[$1] = 1; next } ($2 in closed) { print $1 }' <(printf '%s\n' "${lease_closed}") - <<< "${lease_pairs}"
	return 0
}

# Idle window in seconds (MERGE_LEASE_IDLE_MINUTES, default 180, clamped to
# 0-1440; anything that is not a number uses 180). 0 turns the idle test off.
_merge_lease_idle_seconds()
{
	local lease_idle_minutes="${MERGE_LEASE_IDLE_MINUTES:-180}"
	[[ "${lease_idle_minutes}" =~ ^[0-9]+$ ]] || lease_idle_minutes=180
	if [ "${#lease_idle_minutes}" -gt 4 ]; then
		lease_idle_minutes=1440
	fi
	lease_idle_minutes=$((10#${lease_idle_minutes}))
	[ "${lease_idle_minutes}" -le 1440 ] || lease_idle_minutes=1440
	echo $((lease_idle_minutes * 60))
}

# Phase 5 (Refs #9781): holders allowed per base. MERGE_LEASE_MAX_HOLDERS
# (default 2 since #10124, range 1-5; 1 restores the single-holder lease). An
# empty or whitespace-only value uses 2 without a warning. A value that is not
# a whole number of at most three digits uses 2 and prints one ::warning:: to
# stderr (the value shown is cut to [0-9A-Za-z_-] and 32 characters); 0 gives
# 1, above 5 gives 5.
_merge_lease_max_holders()
{
	local lease_mh_raw="${MERGE_LEASE_MAX_HOLDERS:-2}" lease_mh_shown
	lease_mh_raw="${lease_mh_raw#"${lease_mh_raw%%[![:space:]]*}"}"
	lease_mh_raw="${lease_mh_raw%"${lease_mh_raw##*[![:space:]]}"}"
	[ -n "${lease_mh_raw}" ] || lease_mh_raw=2
	if ! [[ "${lease_mh_raw}" =~ ^[0-9]{1,3}$ ]]; then
		lease_mh_shown="$(printf '%s' "${lease_mh_raw}" | tr -cd '0-9A-Za-z_-' | cut -c1-32)"
		echo "::warning::MERGE_LEASE_MAX_HOLDERS=${lease_mh_shown} is not an integer; using 2" >&2
		echo 2
		return 0
	fi
	lease_mh_raw=$((10#${lease_mh_raw}))
	[ "${lease_mh_raw}" -ge 1 ] || lease_mh_raw=1
	[ "${lease_mh_raw}" -le 5 ] || lease_mh_raw=5
	echo "${lease_mh_raw}"
}

# _merge_lease_skips_normalize <skips> [<drop pr>]: the skip list (newline-
# separated `pr:head` or, since #9983, `pr:head:reason`) with malformed
# entries and <drop pr>'s entries removed, duplicates (same `pr:head`)
# collapsed to their last position (so a newer reason replaces an older one),
# and only the newest 50 kept. The reason is `[a-z][a-z_]{0,39}`, never
# evaluated.
_merge_lease_skips_normalize()
{
	local lease_skip_drop="${2:-}"
	{ printf '%s\n' "${1:-}" | grep -E '^[1-9][0-9]*:[0-9a-f]{40}(:[a-z][a-z_]{0,39})?$' || true; } \
		| awk -F: -v drop="${lease_skip_drop}" '$1 != drop { key = $1 ":" $2; line[NR] = $0; lkey[NR] = key; last[key] = NR }
			END { for (i = 1; i <= NR; i++) if ((i in line) && last[lkey[i]] == i) print line[i] }' \
		| tail -n 50
	return 0
}

# Skip-entry classes (issue #9983, G5/G6). A "soft" entry was written for
# revoked_no_head_gate, or has no reason field (every entry written before
# #9983 is read that way, so PRs parked by the old rule are released once):
# it stops blocking once the PR's pipeline head-gate is `success` on the
# entry head. Any other reason is "hard": it blocks until the head changes.
# Issue #10044: `expired` and `revoked_idle` are soft too (a hold spent
# waiting for runners leaves a healthy PR on an unchanged head). Each is
# soft once per head: the grant write turns the new holder's own entry into
# `expired_unparked` / `revoked_idle_unparked` (_merge_lease_skip_block), and
# a later expired/revoked_idle release on that head keeps the `_unparked`
# token (_merge_lease_skip_release_token), which is hard. Every other reason
# (revoked_draft, revoked_skip_ai, revoked_final_ci_failed, the `_unparked`
# tokens, any unknown one) stays hard; older libraries read every reason but
# revoked_no_head_gate as hard (the safe direction).
# `revoked_no_head_gate_unparked` (a head-gate revocation of a head that
# already used its un-park) stays soft like revoked_no_head_gate, but carries
# the marker through that release so the once-per-head budget is not reset
# (_merge_lease_skip_release_token, _merge_lease_skip_block). Older libraries
# read it as hard (the safe direction).
# Issue #11227: `waiter_recovery` is soft, `waiter_recovered` is hard. Only
# _merge_lease_waiter_recovery writes `waiter_recovery`, once per head, over
# an `expired_unparked` / `revoked_idle_unparked` entry whose head has had a
# pipeline head-gate and `ci/final` at `success` for 2 x
# MERGE_LEASE_MAX_HOLD_MINUTES. The grant write turns it into
# `waiter_recovered` (_merge_lease_skip_block), and a later expired /
# revoked_idle / revoked_no_head_gate release, or any hard release except
# released_conflict, on that head writes
# `waiter_recovered` (_merge_lease_skip_release_token), so a head is not
# recovered twice while that marker is kept. Known residual (as for the
# `_unparked` marker, see _merge_lease_skip_block): the marker is an ordinary
# entry under the 50-entry cap, so 50 newer entries evict it. Older libraries
# read both tokens as hard (the safe direction).
# Issue #11224 (Refs #11209): a hard `expired_unparked` /
# `revoked_idle_unparked` entry whose `ci/final` and pipeline head-gate are
# both `success` is reached as a candidate once more after
# 2 x MERGE_LEASE_MAX_HOLD_MINUTES (_merge_lease_green_unpark_due, measured
# from its `parked_at=<pr>:<head>:<epoch>` record line, else from the
# record's updated=). The grant turns it into `unparked_green_spent`, which
# stays hard under these classifiers (and in older libraries) and is kept for
# good on that head (_merge_lease_skip_release_token, _merge_lease_skip_block).
# Switch: MERGE_LEASE_GREEN_UNPARK_ENABLED (default true; only `false` turns
# it off, and with it the `parked_at=` lines).
# Issue #11787: a hard `revoked_final_ci_failed` /
# `revoked_final_ci_job_failed` entry (written when the holder's final CI
# failed on its head) is reached as a candidate again at once
# (_merge_lease_final_ci_green_due), with no age cap. It is granted only when
# _merge_lease_green_unpark_confirmed <head> passes: a confirmed pipeline
# head-gate success and a newest `ci/final` `success` in the same statuses
# read. Statuses come newest first and the entry was written while the
# newest `ci/final` was a failure, so a newest success shows the final CI
# went green after the entry was written. The grant write then drops the
# entry (_merge_lease_skip_block keeps neither token), and no
# `unparked_green_spent` marker is written: a new failure writes a new hard
# entry. The same switch turns it off. Both ticks also refuse the grant
# while that eligibility call reports MERGE_LEASE_CI_ACTIVE=true:
# `revoked_final_ci_job_failed` is written while the final-CI run is still
# running, before any new `ci/final` is posted, so until the run concludes
# the newest `ci/final` can still be an older success on the same head.
# A required-checks read that did not end ok, allow_all or timeout
# (query_failed, blocked), or an ok / timeout whose actions/runs listing
# could not be read, leaves MERGE_LEASE_CI_ACTIVE=unknown, so it also keeps
# the entry (_mt_merge_lease_fci_checks_read_ok). An `ok` read with the runs
# listing turned off on purpose (AUTO_MERGE_WAIT_WORKFLOWS empty, none or
# off: PR_CHECKS_RUNS_READ=disabled) is accepted, as is allow_all, which
# reads no runs listing.
# No API call in any of these.
# _merge_lease_skip_reason_is_soft <reason>: 0 when <reason> (the third
# field; empty for a two-field entry) is a soft reason.
_merge_lease_skip_reason_is_soft()
{
	case "${1:-}" in
		""|revoked_no_head_gate|revoked_no_head_gate_unparked|expired|revoked_idle) return 0 ;;
		# Issue #11227: the one-time waiter recovery of a parked head.
		waiter_recovery) return 0 ;;
		# Issue #10612: a failed `.claude` live-copy check never parks a head.
		claude_live_copy_unknown|revoked_claude_live_copy_unknown) return 0 ;;
	esac
	return 1
}

# _merge_lease_skip_is_soft <entry>: 0 when <entry> is a valid soft entry.
_merge_lease_skip_is_soft()
{
	local lease_soft_entry="${1:-}"
	[[ "${lease_soft_entry}" =~ ^[1-9][0-9]*:[0-9a-f]{40}(:([a-z][a-z_]{0,39}))?$ ]] || return 1
	_merge_lease_skip_reason_is_soft "${BASH_REMATCH[2]:-}"
}

# _merge_lease_skips_hard <skips> / _merge_lease_skips_soft <skips>: the valid
# entries of one class, in list order (newline-separated, may be empty). The
# soft set is _merge_lease_skip_reason_is_soft's.
_merge_lease_skips_hard()
{
	{ printf '%s\n' "${1:-}" | grep -E '^[1-9][0-9]*:[0-9a-f]{40}(:[a-z][a-z_]{0,39})?$' || true; } \
		| awk -F: 'NF == 3 && $3 != "revoked_no_head_gate" && $3 != "revoked_no_head_gate_unparked" && $3 != "expired" && $3 != "revoked_idle" && $3 != "claude_live_copy_unknown" && $3 != "revoked_claude_live_copy_unknown" && $3 != "waiter_recovery"'
	return 0
}

_merge_lease_skips_soft()
{
	{ printf '%s\n' "${1:-}" | grep -E '^[1-9][0-9]*:[0-9a-f]{40}(:[a-z][a-z_]{0,39})?$' || true; } \
		| awk -F: 'NF == 2 || $3 == "revoked_no_head_gate" || $3 == "revoked_no_head_gate_unparked" || $3 == "expired" || $3 == "revoked_idle" || $3 == "claude_live_copy_unknown" || $3 == "revoked_claude_live_copy_unknown" || $3 == "waiter_recovery"'
	return 0
}

# _merge_lease_skip_release_token <pr> <head> <reason> (issue #10044, G2):
# the reason token of a release entry for <pr>:<head>. `<reason>_unparked`
# when <reason> is expired, revoked_idle or revoked_no_head_gate and the
# newest MERGE_LEASE_SKIPS entry for <pr>:<head> is an `_unparked` marker
# (that head already used its one un-park, whatever the earlier reason was);
# <reason> otherwise. `revoked_no_head_gate_unparked` stays soft, so a failed
# head-gate still clears once it passes (#9983), but the next grant keeps the
# marker, so a head-gate failure cannot reset the once-per-head budget.
# Issue #11224: `unparked_green_spent` when the newest entry for <pr>:<head>
# is that marker and <reason> is expired, revoked_idle, revoked_no_head_gate
# or any hard reason except released_conflict (a soft live-copy reason keeps
# its own token; released_conflict keeps its own hard token, which
# _mt_merge_lease_conflict_unlabel_due reads by exact name, so it replaces the
# marker but still holds the head until it changes). No API
# call. The tick also uses its presence as the version guard for writing
# `_unparked` tokens. Issue #11227: when that newest entry is
# `waiter_recovery` or `waiter_recovered` and <reason> is expired,
# revoked_idle, revoked_no_head_gate or any hard reason except
# released_conflict, the token is `waiter_recovered` (hard) instead; a soft
# live-copy reason and released_conflict keep their own token, as above.
_merge_lease_skip_release_token()
{
	local rt_pr="${1:-}" rt_head="${2:-}" rt_reason="${3:-}" rt_prev=""
	case "${rt_reason}" in
		expired|revoked_idle|revoked_no_head_gate)
			if [[ "${rt_pr}" =~ ^[1-9][0-9]*$ && "${rt_head}" =~ ^[0-9a-f]{40}$ ]]; then
				rt_prev="$(_merge_lease_skips_normalize "${MERGE_LEASE_SKIPS:-}" | { grep -E "^${rt_pr}:${rt_head}:[a-z][a-z_]{0,39}\$" || true; } | tail -n1 | cut -d: -f3)"
				case "${rt_prev}" in
					# Issue #11227: a recovered head stays hard (never twice).
					waiter_recovery|waiter_recovered)
						printf 'waiter_recovered\n'
						return 0
						;;
					# Issue #11224: a head that already used its green un-park
					# stays parked for good (hard), whatever the release reason.
					unparked_green_spent)
						printf 'unparked_green_spent\n'
						return 0
						;;
					*_unparked)
						printf '%s_unparked\n' "${rt_reason}"
						return 0
						;;
				esac
			fi
			;;
		released_conflict)
			# Issue #11224: keeps its own (hard) token even on a spent head;
			# _mt_merge_lease_conflict_unlabel_due reads it by exact name (D6).
			;;
		*)
			# Issue #11224: a hard release reason (revoked_draft,
			# revoked_final_ci_failed, ...) of a spent head keeps the hard
			# `unparked_green_spent` marker (both hard, so the waiter is held
			# the same way), so a later grant's _merge_lease_skip_block keeps it
			# rather than dropping the unknown token and resetting the budget.
			# A soft reason (the #10612 live-copy one) keeps its own soft token
			# so a transient check failure never parks a head for good.
			if [[ "${rt_pr}" =~ ^[1-9][0-9]*$ && "${rt_head}" =~ ^[0-9a-f]{40}$ ]] \
				&& ! _merge_lease_skip_reason_is_soft "${rt_reason}"; then
				rt_prev="$(_merge_lease_skips_normalize "${MERGE_LEASE_SKIPS:-}" | { grep -E "^${rt_pr}:${rt_head}:[a-z][a-z_]{0,39}\$" || true; } | tail -n1 | cut -d: -f3)"
				case "${rt_prev}" in
					unparked_green_spent)
						printf 'unparked_green_spent\n'
						return 0
						;;
					# Issue #11227: a hard release of a recovered head keeps
					# the hard `waiter_recovered` marker (never twice).
					waiter_recovery|waiter_recovered)
						printf 'waiter_recovered\n'
						return 0
						;;
				esac
			fi
			;;
	esac
	printf '%s\n' "${rt_reason}"
	return 0
}

# Green un-park after the cap (issue #11224, Refs #11209). A head released
# twice as expired / revoked_idle carries a hard `<reason>_unparked` entry and
# was passed over until it changed, even with green final CI (#11005, #11013,
# #11022, #11044 waited 16-34 hours). Once per head, such an entry whose wait
# reached 2 x MERGE_LEASE_MAX_HOLD_MINUTES is reached as a candidate again and
# granted only on a confirmed pipeline head-gate success and a newest
# `ci/final` success in the candidate's existing statuses read. No helper
# below makes an API call.
# _merge_lease_green_unpark_enabled: 1 only when
# MERGE_LEASE_GREEN_UNPARK_ENABLED is the literal `false` (default true here).
_merge_lease_green_unpark_enabled()
{
	[ "${MERGE_LEASE_GREEN_UNPARK_ENABLED:-true}" != "false" ] || return 1
	return 0
}

# _merge_lease_parked_at_normalize <lines>: the valid
# `<pr>:<40-hex head>:<epoch>` entries, duplicates (same `pr:head`) collapsed
# to their last position, the newest 50 kept. Never evaluated.
_merge_lease_parked_at_normalize()
{
	{ printf '%s\n' "${1:-}" | grep -E '^[1-9][0-9]*:[0-9a-f]{40}:[0-9]{1,12}$' || true; } \
		| awk -F: '{ key = $1 ":" $2; line[NR] = $0; lkey[NR] = key; last[key] = NR }
			END { for (i = 1; i <= NR; i++) if (last[lkey[i]] == i) print line[i] }' \
		| tail -n 50
	return 0
}

# _merge_lease_parked_block <skip lines> <drop>...: the `parked_at=` lines of
# the next write (no trailing newline; may be empty): one per
# `expired_unparked` / `revoked_idle_unparked` entry in <skip lines> (the
# write's skip entries, without the `skip=` prefix) whose PR is not a <drop>
# (`<pr>` or `<pr>:<head>`, a holder of that write). The time is the entry's
# MERGE_LEASE_PARKED_AT time when it has one, else now, so the clock starts
# at the first write that leaves the entry on a non-holder (the release).
# Empty with revocation or MERGE_LEASE_GREEN_UNPARK_ENABLED off.
_merge_lease_parked_block()
{
	local pb_skips="${1:-}" pb_now pb_line pb_pr pb_head pb_why pb_arg pb_held pb_at pb_known pb_out=""
	shift || true
	_merge_lease_revoke_enabled || return 0
	_merge_lease_green_unpark_enabled || return 0
	[ -n "${pb_skips}" ] || return 0
	pb_now="$(date -u +%s)"
	pb_known="$(_merge_lease_parked_at_normalize "${MERGE_LEASE_PARKED_AT:-}")"
	while IFS= read -r pb_line; do
		[[ "${pb_line}" =~ ^([1-9][0-9]*):([0-9a-f]{40}):([a-z][a-z_]{0,39})$ ]] || continue
		pb_pr="${BASH_REMATCH[1]}"
		pb_head="${BASH_REMATCH[2]}"
		pb_why="${BASH_REMATCH[3]}"
		case "${pb_why}" in
			expired_unparked|revoked_idle_unparked) ;;
			*) continue ;;
		esac
		pb_held=0
		for pb_arg in "$@"; do
			if [ "${pb_arg%%:*}" = "${pb_pr}" ]; then
				pb_held=1
				break
			fi
		done
		[ "${pb_held}" = 0 ] || continue
		pb_at="$({ grep -E "^${pb_pr}:${pb_head}:[0-9]{1,12}\$" <<< "${pb_known}" || true; } | tail -n1 | cut -d: -f3)"
		[ -n "${pb_at}" ] || pb_at="${pb_now}"
		pb_out+="${pb_pr}:${pb_head}:${pb_at}"$'\n'
	done <<< "${pb_skips}"
	pb_out="$(_merge_lease_parked_at_normalize "${pb_out}")"
	[ -z "${pb_out}" ] || printf '%s' "$(printf '%s\n' "${pb_out}" | sed 's/^/parked_at=/')"
	return 0
}

# _merge_lease_green_unpark_due <exclude PRs>: the `pr:head` pairs (one per
# line) whose newest MERGE_LEASE_SKIPS entry is `expired_unparked` or
# `revoked_idle_unparked` and whose wait (now minus its MERGE_LEASE_PARKED_AT
# time, else minus MERGE_LEASE_UPDATED) is at least
# 2 x _merge_lease_max_hold_seconds. <exclude PRs> (whitespace- or
# comma-separated) are the PRs holding a row in the record as read. Nothing
# with the switch or revocation off; a zero, non-numeric or future time is
# never due (fail closed).
_merge_lease_green_unpark_due()
{
	local gd_exclude gd_now gd_cap gd_known gd_line gd_pr gd_head gd_why gd_at
	_merge_lease_revoke_enabled || return 0
	_merge_lease_green_unpark_enabled || return 0
	[ -n "${MERGE_LEASE_SKIPS:-}" ] || return 0
	gd_exclude=" $(printf '%s' "${1:-}" | tr ',\n\t' '   ') "
	gd_now="$(date -u +%s)"
	[[ "${gd_now}" =~ ^[0-9]+$ ]] || return 0
	gd_cap=$((2 * $(_merge_lease_max_hold_seconds)))
	gd_known="$(_merge_lease_parked_at_normalize "${MERGE_LEASE_PARKED_AT:-}")"
	while IFS= read -r gd_line; do
		[[ "${gd_line}" =~ ^([1-9][0-9]*):([0-9a-f]{40}):([a-z][a-z_]{0,39})$ ]] || continue
		gd_pr="${BASH_REMATCH[1]}"
		gd_head="${BASH_REMATCH[2]}"
		gd_why="${BASH_REMATCH[3]}"
		case "${gd_why}" in
			expired_unparked|revoked_idle_unparked) ;;
			*) continue ;;
		esac
		case "${gd_exclude}" in
			*" ${gd_pr} "*) continue ;;
		esac
		gd_at="$({ grep -E "^${gd_pr}:${gd_head}:[0-9]{1,12}\$" <<< "${gd_known}" || true; } | tail -n1 | cut -d: -f3)"
		[ -n "${gd_at}" ] || gd_at="${MERGE_LEASE_UPDATED:-0}"
		[[ "${gd_at}" =~ ^[0-9]{1,12}$ ]] || continue
		gd_at=$((10#${gd_at}))
		[ "${gd_at}" -gt 0 ] && [ "${gd_at}" -le "${gd_now}" ] || continue
		[ $((gd_now - gd_at)) -ge "${gd_cap}" ] || continue
		printf '%s:%s\n' "${gd_pr}" "${gd_head}"
	done <<< "$(_merge_lease_skips_normalize "${MERGE_LEASE_SKIPS:-}")"
	return 0
}

# _merge_lease_final_ci_green_due <exclude PRs> (issue #11787): the `pr:head`
# pairs (one per line) whose newest MERGE_LEASE_SKIPS entry is
# `revoked_final_ci_failed` or `revoked_final_ci_job_failed`. <exclude PRs>
# (whitespace- or comma-separated) are the PRs holding a row in the record as
# read. No age cap: the caller grants such a head only on
# _merge_lease_green_unpark_confirmed and while MERGE_LEASE_CI_ACTIVE is not
# `true` (a running final CI has not posted its `ci/final` yet), and only
# after a required-checks read that ended allow_all, or ok or timeout with
# the runs listing read (MERGE_LEASE_CI_ACTIVE=false), or ok with the runs
# listing turned off (PR_CHECKS_RUNS_READ=disabled). Nothing
# with revocation or MERGE_LEASE_GREEN_UNPARK_ENABLED off. No API call.
_merge_lease_final_ci_green_due()
{
	local fgd_exclude fgd_line fgd_pr fgd_head fgd_why
	_merge_lease_revoke_enabled || return 0
	_merge_lease_green_unpark_enabled || return 0
	[ -n "${MERGE_LEASE_SKIPS:-}" ] || return 0
	fgd_exclude=" $(printf '%s' "${1:-}" | tr ',\n\t' '   ') "
	while IFS= read -r fgd_line; do
		[[ "${fgd_line}" =~ ^([1-9][0-9]*):([0-9a-f]{40}):([a-z][a-z_]{0,39})$ ]] || continue
		fgd_pr="${BASH_REMATCH[1]}"
		fgd_head="${BASH_REMATCH[2]}"
		fgd_why="${BASH_REMATCH[3]}"
		case "${fgd_why}" in
			revoked_final_ci_failed|revoked_final_ci_job_failed) ;;
			*) continue ;;
		esac
		case "${fgd_exclude}" in
			*" ${fgd_pr} "*) continue ;;
		esac
		printf '%s:%s\n' "${fgd_pr}" "${fgd_head}"
	done <<< "$(_merge_lease_skips_normalize "${MERGE_LEASE_SKIPS:-}")"
	return 0
}

# _merge_lease_green_unpark_confirmed <head>: 0 only when the
# _merge_lease_pr_eligible call just made for <head> confirmed a pipeline
# head-gate success (MERGE_LEASE_GATE_CONFIRMED=true) and the newest `ci/final`
# status (any creator, as _merge_lease_pr_ready reads it) in the same kept
# statuses response is `success`. A response for another head, an absent or
# non-success status, or a jq failure returns 1.
_merge_lease_green_unpark_confirmed()
{
	local gc_head="${1:-}" gc_final=""
	[[ "${gc_head}" =~ ^[0-9a-f]{40}$ ]] || return 1
	[ "${MERGE_LEASE_GATE_CONFIRMED:-false}" = "true" ] || return 1
	[ -n "${MERGE_LEASE_ELIGIBLE_STATUSES_JSON:-}" ] || return 1
	[ "${MERGE_LEASE_ELIGIBLE_STATUSES_HEAD:-}" = "${gc_head}" ] || return 1
	gc_final="$(jq -r '[ .[] | select(type == "object" and .context == "ci/final") ][0] | if . == null then "absent" else ((.state // "") | tostring) end' <<< "${MERGE_LEASE_ELIGIBLE_STATUSES_JSON}" 2>/dev/null)" || return 1
	[ "${gc_final}" = "success" ] || return 1
	return 0
}

# _merge_lease_green_unpark_spend <pr> <head>: records, in MERGE_LEASE_SKIPS
# only, that <pr>:<head> used its green un-park (`unparked_green_spent`
# replaces the `_unparked` entry); the grant write that follows keeps it on
# the new holder's head (_merge_lease_skip_block). 1 for a malformed pair.
_merge_lease_green_unpark_spend()
{
	local gs_pr="${1:-}" gs_head="${2:-}"
	[[ "${gs_pr}" =~ ^[1-9][0-9]*$ && "${gs_head}" =~ ^[0-9a-f]{40}$ ]] || return 1
	MERGE_LEASE_SKIPS="$(_merge_lease_skips_normalize "$(printf '%s\n%s\n' "${MERGE_LEASE_SKIPS:-}" "${gs_pr}:${gs_head}:unparked_green_spent")")"
	return 0
}

# _merge_lease_wedged_queued_seconds (issue #9983, G3): the age in seconds at
# which a queued run counts as wedged, not as activity. Reuses the #9473
# reaper's ZOMBIE_RUN_MAX_QUEUED_HOURS (default 24 here, as in
# scripts/review_autofix_sweep_reaper.sh); a value that is not a positive
# whole number of at most six digits uses 24 and prints one ::warning:: to
# stderr (the value itself is not echoed). No API call.
_merge_lease_wedged_queued_seconds()
{
	local lease_wedged_hours="${ZOMBIE_RUN_MAX_QUEUED_HOURS:-24}"
	if ! [[ "${lease_wedged_hours}" =~ ^[1-9][0-9]{0,5}$ ]]; then
		echo "::warning::ZOMBIE_RUN_MAX_QUEUED_HOURS is not a positive whole number of hours; using 24" >&2
		lease_wedged_hours=24
	fi
	echo $((lease_wedged_hours * 3600))
}

# Review workflow names whose runs on a holder's head count as activity for
# the head-gate grace (issue #9983, G1): `name:` of
# .github/workflows/internal-review.yml ("Internal: AI Review & Autofix") and
# of workflow-templates/ai-review.yml ("AI Review"). A library constant, not
# an env var. Their `[pr:<n>]` dispatch runs also match through
# PR_CHECKS_JQ_WAIT_WORKFLOW_KEY_DEF when they run on the head.
_MERGE_LEASE_REVIEW_RUN_NAMES="Internal: AI Review & Autofix,AI Review"

# Ref name without the leading "refs/" (the git/ref API path form).
_merge_lease_ref_name()
{
	local lease_prefix="${MERGE_LEASE_REF_PREFIX:-refs/merge-lease/}"
	case "${lease_prefix}" in
		refs/*/) ;;
		*) lease_prefix="refs/merge-lease/" ;;
	esac
	printf '%s%s' "${lease_prefix#refs/}" "$1"
}

_merge_lease_valid_base()
{
	[[ "${1:-}" =~ ^[A-Za-z0-9._/-]+$ ]] && [[ "$1" != *..* ]] && [[ "$1" != /* ]] && [[ "$1" != */ ]]
}

# _merge_lease_read <base>: 0 found (MERGE_LEASE_* set), 2 no lease ref yet,
# 1 read failed. MERGE_LEASE_SHA is the record commit the next write must
# descend from. MERGE_LEASE_RECORD_MESSAGE (issue #11227) is the raw record
# message (empty unless rc 0).
# Optional one-shot seed: _MERGE_LEASE_READ_SEED_SHA (a 40-hex record commit
# SHA from a matching-refs listing the caller already holds) replaces the
# `git/matching-refs/<lease ref>` read, so a seeded read costs 1 commit read.
# It is copied and cleared on entry, so it applies to exactly this call and
# never reaches a later or nested read (such as the re-read in
# _merge_lease_cas_commit). An absent or malformed seed takes the listing path
# unchanged. Only the merge-train tick (_mt_merge_lease_tick) sets it.
_merge_lease_read()
{
	local lease_base="$1" lease_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local lease_ref lease_refs_json lease_commit_json lease_message
	local lease_seed_sha="${_MERGE_LEASE_READ_SEED_SHA:-}"
	_MERGE_LEASE_READ_SEED_SHA=""
	MERGE_LEASE_SHA=""
	MERGE_LEASE_TREE=""
	MERGE_LEASE_STATE=""
	MERGE_LEASE_PR=""
	MERGE_LEASE_HEAD=""
	MERGE_LEASE_EXPIRES=0
	MERGE_LEASE_ACQUIRED=0
	MERGE_LEASE_PATHS=""
	MERGE_LEASE_UPDATED=0
	MERGE_LEASE_SKIPS=""
	MERGE_LEASE_REDISPATCHED=""
	MERGE_LEASE_PARKED_AT=""
	MERGE_LEASE_HOLDER_ROWS=""
	MERGE_LEASE_HOLDER_ALL_ROWS=""
	MERGE_LEASE_HOLDER_PATHS=""
	MERGE_LEASE_HOLDER_COUNT=0
	MERGE_LEASE_RECORD_MESSAGE=""
	lease_ref="$(_merge_lease_ref_name "${lease_base}")"
	if [[ "${lease_seed_sha}" =~ ^[0-9a-f]{40}$ ]]; then
		# Seeded: the caller's listing already holds this ref's SHA. A stale
		# seed fails closed on write (_merge_lease_cas_commit's parent +
		# fast-forward-only PATCH), see the tick's comment.
		MERGE_LEASE_SHA="${lease_seed_sha}"
	else
		lease_refs_json="$(gh_retry _safe_gh_jq "repos/${lease_repo}/git/matching-refs/${lease_ref}" 2>/dev/null)" || return 1
		jq -e 'type == "array"' >/dev/null 2>&1 <<< "${lease_refs_json}" || return 1
		MERGE_LEASE_SHA="$(jq -r --arg r "refs/${lease_ref}" '[ .[] | select(type == "object" and .ref == $r) | .object.sha // empty ][0] // ""' <<< "${lease_refs_json}" 2>/dev/null)"
		if [ -z "${MERGE_LEASE_SHA}" ]; then
			return 2
		fi
	fi
	[[ "${MERGE_LEASE_SHA}" =~ ^[0-9a-f]{40}$ ]] || { MERGE_LEASE_SHA=""; return 1; }
	lease_commit_json="$(gh_retry _safe_gh_jq "repos/${lease_repo}/git/commits/${MERGE_LEASE_SHA}" 2>/dev/null)" || return 1
	MERGE_LEASE_TREE="$(jq -r '.tree.sha // ""' <<< "${lease_commit_json}" 2>/dev/null)"
	lease_message="$(jq -r '.message // ""' <<< "${lease_commit_json}" 2>/dev/null)"
	[[ "${MERGE_LEASE_TREE}" =~ ^[0-9a-f]{40}$ ]] || return 1
	[ "$(head -n1 <<<"${lease_message}")" = "merge-lease v1" ] || return 1
	MERGE_LEASE_RECORD_MESSAGE="${lease_message}"
	MERGE_LEASE_STATE="$(printf '%s\n' "${lease_message}" | sed -n 's/^state=//p' | head -n1)"
	MERGE_LEASE_PR="$(printf '%s\n' "${lease_message}" | sed -n 's/^pr=//p' | head -n1)"
	MERGE_LEASE_HEAD="$(printf '%s\n' "${lease_message}" | sed -n 's/^head=//p' | head -n1)"
	MERGE_LEASE_EXPIRES="$(printf '%s\n' "${lease_message}" | sed -n 's/^expires=//p' | head -n1)"
	MERGE_LEASE_ACQUIRED="$(printf '%s\n' "${lease_message}" | sed -n 's/^acquired=//p' | head -n1)"
	MERGE_LEASE_PATHS="$(printf '%s\n' "${lease_message}" | sed -n '/^paths:$/,$p' | tail -n +2)"
	# Phase 2 fields (optional; a record without them parses as before).
	MERGE_LEASE_UPDATED="$(printf '%s\n' "${lease_message}" | sed -n 's/^updated=//p' | head -n1)"
	MERGE_LEASE_SKIPS="$(_merge_lease_skips_normalize "$(printf '%s\n' "${lease_message}" | sed -n '/^paths:$/q; s/^skip=//p')")"
	# Issue #10571: holder re-dispatch markers (optional; see
	# _merge_lease_redispatch_block). Older readers ignore the line.
	MERGE_LEASE_REDISPATCHED="$(_merge_lease_redispatched_normalize "$(printf '%s\n' "${lease_message}" | sed -n '/^paths:$/q; s/^redispatch=//p')")"
	# Issue #11224: park times of `_unparked` entries (optional; see
	# _merge_lease_parked_block). Older readers ignore the line.
	MERGE_LEASE_PARKED_AT="$(_merge_lease_parked_at_normalize "$(printf '%s\n' "${lease_message}" | sed -n '/^paths:$/q; s/^parked_at=//p')")"
	[[ "${MERGE_LEASE_UPDATED}" =~ ^[0-9]+$ ]] || MERGE_LEASE_UPDATED=0
	[[ "${MERGE_LEASE_EXPIRES}" =~ ^[0-9]+$ ]] || MERGE_LEASE_EXPIRES=0
	[[ "${MERGE_LEASE_ACQUIRED}" =~ ^[0-9]+$ ]] || MERGE_LEASE_ACQUIRED=0
	[[ "${MERGE_LEASE_PR}" =~ ^[1-9][0-9]*$ ]] || MERGE_LEASE_PR=""
	case "${MERGE_LEASE_STATE}" in
		held|released) ;;
		*) MERGE_LEASE_STATE="released" ;;
	esac
	[ -n "${MERGE_LEASE_PR}" ] || MERGE_LEASE_STATE="released"
	# Phase 5 (Refs #9781): the holder list (see the header).
	_merge_lease_parse_holders "${lease_message}"
	return 0
}

# _merge_lease_parse_holders <record message> (Phase 5, Refs #9781): sets
# MERGE_LEASE_HOLDER_ROWS/ALL_ROWS/PATHS/COUNT from the record
# _merge_lease_read just parsed. Optional `holder=` / `holder_path=` lines
# before `paths:` are matched strictly (malformed lines are dropped; the first
# line for a PR wins). Without them a held record is its one holder, with
# the union `paths:` as its paths. With them the primary's scalars come from
# its own `holder=` line, so another holder's renewal never looks like the
# primary's activity (Phase 2 idle test); an expired primary is replaced in
# memory by the oldest-acquired live holder (then the lowest PR number).
_merge_lease_parse_holders()
{
	local hold_msg="$1" hold_line hold_now hold_all="" hold_paths="" hold_seen="," hold_pr hold_head hold_live="" hold_rest
	local hold_re='^holder=([1-9][0-9]{0,9}) head=([0-9a-f]{40})? expires=([0-9]{1,12}) acquired=([0-9]{1,12}) updated=([0-9]{1,12})$'
	local hold_path_re='^holder_path=([1-9][0-9]{0,9}) (.+)$'
	local hold_primary_row="" hold_f_pr hold_f_head hold_f_exp hold_f_acq hold_f_upd
	MERGE_LEASE_HOLDER_ROWS=""
	MERGE_LEASE_HOLDER_ALL_ROWS=""
	MERGE_LEASE_HOLDER_PATHS=""
	MERGE_LEASE_HOLDER_COUNT=0
	[ "${MERGE_LEASE_STATE:-}" = "held" ] && [ -n "${MERGE_LEASE_PR:-}" ] || return 0
	hold_now="$(date -u +%s 2>/dev/null)"
	[[ "${hold_now}" =~ ^[0-9]+$ ]] || hold_now=0
	while IFS= read -r hold_line; do
		if [[ "${hold_line}" =~ ${hold_re} ]]; then
			hold_pr="${BASH_REMATCH[1]}"
			case "${hold_seen}" in *",${hold_pr},"*) continue ;; esac
			hold_seen+="${hold_pr},"
			hold_all+="${hold_pr} ${BASH_REMATCH[2]:--} $((10#${BASH_REMATCH[3]})) $((10#${BASH_REMATCH[4]})) $((10#${BASH_REMATCH[5]}))"$'\n'
		elif [[ "${hold_line}" =~ ${hold_path_re} ]]; then
			hold_paths+="${BASH_REMATCH[1]}"$'\t'"${BASH_REMATCH[2]}"$'\n'
		fi
	done < <(printf '%s\n' "${hold_msg}" | sed -n '/^paths:$/q; /^holder/p')
	if [ -z "${hold_all}" ]; then
		# A v1 or single-holder record: the record itself is the one holder.
		hold_head="${MERGE_LEASE_HEAD:-}"
		[[ "${hold_head}" =~ ^[0-9a-f]{40}$ ]] || hold_head="-"
		MERGE_LEASE_HOLDER_ALL_ROWS="${MERGE_LEASE_PR} ${hold_head} ${MERGE_LEASE_EXPIRES:-0} ${MERGE_LEASE_ACQUIRED:-0} ${MERGE_LEASE_UPDATED:-0}"
		if [ "${MERGE_LEASE_EXPIRES:-0}" -gt "${hold_now}" ]; then
			MERGE_LEASE_HOLDER_ROWS="${MERGE_LEASE_HOLDER_ALL_ROWS}"
			MERGE_LEASE_HOLDER_COUNT=1
		fi
		while IFS= read -r hold_line; do
			[ -n "${hold_line}" ] || continue
			MERGE_LEASE_HOLDER_PATHS+="${MERGE_LEASE_PR}"$'\t'"${hold_line}"$'\n'
		done <<< "${MERGE_LEASE_PATHS}"
		MERGE_LEASE_HOLDER_PATHS="${MERGE_LEASE_HOLDER_PATHS%$'\n'}"
		return 0
	fi
	hold_all="${hold_all%$'\n'}"
	MERGE_LEASE_HOLDER_PATHS="${hold_paths%$'\n'}"
	hold_primary_row="$(printf '%s\n' "${hold_all}" | awk -v p="${MERGE_LEASE_PR}" '$1 == p' | head -n1)"
	if [ -n "${hold_primary_row}" ]; then
		hold_rest="$(printf '%s\n' "${hold_all}" | awk -v p="${MERGE_LEASE_PR}" 'NF && $1 != p')"
		hold_all="$(printf '%s\n%s\n' "${hold_primary_row}" "${hold_rest}" | sed '/^$/d')"
	fi
	MERGE_LEASE_HOLDER_ALL_ROWS="${hold_all}"
	hold_live="$(printf '%s\n' "${hold_all}" | awk -v now="${hold_now}" 'NF && ($3 + 0) > (now + 0)')"
	if [ -n "${hold_primary_row}" ] && printf '%s\n' "${hold_live}" | awk -v p="${MERGE_LEASE_PR}" '$1 == p { found = 1 } END { exit found ? 0 : 1 }'; then
		:
	elif [ -n "${hold_live}" ]; then
		hold_primary_row="$(printf '%s\n' "${hold_live}" | sort -k4,4n -k1,1n | head -n1)"
		hold_f_pr="${hold_primary_row%% *}"
		hold_rest="$(printf '%s\n' "${hold_live}" | awk -v p="${hold_f_pr}" 'NF && $1 != p')"
		hold_live="$(printf '%s\n%s\n' "${hold_primary_row}" "${hold_rest}" | sed '/^$/d')"
	fi
	if [ -n "${hold_primary_row}" ]; then
		read -r hold_f_pr hold_f_head hold_f_exp hold_f_acq hold_f_upd <<< "${hold_primary_row}"
		[ "${hold_f_head}" != "-" ] || hold_f_head=""
		MERGE_LEASE_PR="${hold_f_pr}"
		MERGE_LEASE_HEAD="${hold_f_head}"
		MERGE_LEASE_EXPIRES="${hold_f_exp}"
		MERGE_LEASE_ACQUIRED="${hold_f_acq}"
		MERGE_LEASE_UPDATED="${hold_f_upd}"
	fi
	MERGE_LEASE_HOLDER_ROWS="${hold_live}"
	[ -z "${hold_live}" ] || MERGE_LEASE_HOLDER_COUNT="$(printf '%s\n' "${hold_live}" | grep -c .)"
	return 0
}

# Phase 5 helpers over the globals _merge_lease_read sets (no API call).
# _merge_lease_holder_paths <pr>: that holder's paths, one per line; the
# record's union `paths:` when it has no `holder_path=` lines, `*` when that
# is empty too (the stricter reading).
_merge_lease_holder_paths()
{
	local hp_pr="$1" hp_line hp_out=""
	while IFS= read -r hp_line; do
		[[ "${hp_line}" == *$'\t'* ]] || continue
		[ "${hp_line%%$'\t'*}" = "${hp_pr}" ] || continue
		hp_out+="${hp_line#*$'\t'}"$'\n'
	done <<< "${MERGE_LEASE_HOLDER_PATHS:-}"
	hp_out="${hp_out%$'\n'}"
	[ -n "${hp_out}" ] || hp_out="${MERGE_LEASE_PATHS:-}"
	[ -n "${hp_out}" ] || hp_out="*"
	printf '%s\n' "${hp_out}"
}

# _merge_lease_holder_paths_set <pr> <paths>: replaces <pr>'s lines in
# MERGE_LEASE_HOLDER_PATHS (the writer reads them from there).
_merge_lease_holder_paths_set()
{
	local hps_pr="$1" hps_paths="${2:-}" hps_line hps_out=""
	while IFS= read -r hps_line; do
		[ -n "${hps_line}" ] || continue
		[ "${hps_line%%$'\t'*}" != "${hps_pr}" ] || continue
		hps_out+="${hps_line}"$'\n'
	done <<< "${MERGE_LEASE_HOLDER_PATHS:-}"
	[ -n "${hps_paths}" ] || hps_paths="*"
	while IFS= read -r hps_line; do
		[ -n "${hps_line}" ] || continue
		hps_out+="${hps_pr}"$'\t'"${hps_line}"$'\n'
	done <<< "${hps_paths}"
	MERGE_LEASE_HOLDER_PATHS="${hps_out%$'\n'}"
}

# _merge_lease_holder_row <pr> [<rows>]: that PR's row (default: the live rows).
_merge_lease_holder_row()
{
	printf '%s\n' "${2-${MERGE_LEASE_HOLDER_ROWS:-}}" | awk -v p="$1" 'NF && $1 == p { print; exit }'
}

# _merge_lease_rows_without <pr> [<rows>]: the rows without <pr>. When <pr>
# is the primary (first row) the rest is re-ordered oldest acquired first,
# then lowest PR number, so that holder becomes the primary (plan step 5.1).
_merge_lease_rows_without()
{
	local rw_pr="$1" rw_rows rw_first rw_rest
	rw_rows="$(printf '%s\n' "${2-${MERGE_LEASE_HOLDER_ROWS:-}}" | sed '/^$/d')"
	rw_first="$(head -n1 <<<"${rw_rows}" | awk '{ print $1 }')"
	rw_rest="$(printf '%s\n' "${rw_rows}" | awk -v p="${rw_pr}" 'NF && $1 != p')"
	if [ -n "${rw_rest}" ] && [ "${rw_first}" = "${rw_pr}" ]; then
		rw_rest="$(printf '%s\n' "${rw_rest}" | sort -k4,4n -k1,1n)"
	fi
	[ -z "${rw_rest}" ] || printf '%s\n' "${rw_rest}"
}

# True when the record just read is a live lease (held and not expired).
# Phase 5: or any holder in it is still live.
_merge_lease_is_held()
{
	[ "${MERGE_LEASE_STATE:-}" = "held" ] || return 1
	[ "${MERGE_LEASE_EXPIRES:-0}" -gt "$(date -u +%s)" ] && return 0
	[ "${MERGE_LEASE_HOLDER_COUNT:-0}" -gt 0 ] 2>/dev/null
}

# _merge_lease_write <base> <state> <pr> <head> <paths> [<acquired epoch>]:
# writes a record (acquired defaults to now; a renewal passes the original) that
# descends from the one _merge_lease_read saw (MERGE_LEASE_SHA; empty = create
# the ref). 0 written, 3 lost the race (re-read shows another record), 1 error.
# With MERGE_LEASE_REVOKE_ENABLED on, MERGE_LEASE_SKIPS is written as `skip=`
# lines (normalized; a held write drops the new holder's own entries).
_merge_lease_write()
{
	local lease_base="$1" lease_state="$2" lease_pr="$3" lease_head="$4" lease_paths="$5" lease_acquired="${6:-}"
	local lease_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local lease_now lease_expires lease_msg lease_max_paths
	lease_now="$(date -u +%s)"
	[[ "${lease_acquired}" =~ ^[1-9][0-9]*$ ]] || lease_acquired="${lease_now}"
	lease_expires=0
	[ "${lease_state}" = "held" ] && lease_expires=$((lease_now + $(_merge_lease_ttl_seconds)))
	lease_max_paths="${MERGE_LEASE_MAX_PATHS:-200}"
	[[ "${lease_max_paths}" =~ ^[1-9][0-9]*$ ]] || lease_max_paths=200
	lease_paths="$(printf '%s\n' "${lease_paths}" | sed '/^$/d')"
	if [ -z "${lease_paths}" ] || [ "$(printf '%s\n' "${lease_paths}" | wc -l | tr -d ' ')" -gt "${lease_max_paths}" ]; then
		lease_paths="*"
	fi
	[ "${lease_state}" = "released" ] && lease_paths=""
	local lease_skip_lines="" lease_skip_block="" lease_skip_drop=""
	if [ "${lease_state}" = "held" ]; then
		# Issue #10044: `<pr>:<head>` keeps the holder's own un-park marker.
		lease_skip_drop="${lease_pr}"
		[[ "${lease_head}" =~ ^[0-9a-f]{40}$ ]] && lease_skip_drop="${lease_pr}:${lease_head}"
	fi
	lease_skip_lines="$(_merge_lease_skip_block "${lease_skip_drop}")"
	[ -z "${lease_skip_lines}" ] || lease_skip_block="${lease_skip_lines}"$'\n'
	# Issue #11224: `parked_at=` lines follow the skip lines (none without
	# the staged helper or with the switch off).
	if [ -n "${lease_skip_lines}" ]; then
		local lease_parked_lines=""
		lease_parked_lines="$(_merge_lease_parked_block "$(printf '%s\n' "${lease_skip_lines}" | sed 's/^skip=//')" "${lease_skip_drop}")"
		[ -z "${lease_parked_lines}" ] || lease_skip_block+="${lease_parked_lines}"$'\n'
	fi
	# Issue #10571: a held write keeps the holder's own re-dispatch markers
	# (any head); a released write carries none of them. Issue #12275: both
	# keep the forced final-CI markers (_merge_lease_redispatch_block).
	local lease_rd_lines=""
	if [ "${lease_state}" = "held" ] && [[ "${lease_pr}" =~ ^[1-9][0-9]*$ ]]; then
		lease_rd_lines="$(_merge_lease_redispatch_block "${lease_pr}")"
	else
		lease_rd_lines="$(_merge_lease_redispatch_block)"
	fi
	[ -z "${lease_rd_lines}" ] || lease_skip_block+="${lease_rd_lines}"$'\n'

	lease_msg="merge-lease v1
state=${lease_state}
base=${lease_base}
pr=${lease_pr}
head=${lease_head}
expires=${lease_expires}
acquired=${lease_acquired}
updated=${lease_now}
${lease_skip_block}paths:
${lease_paths}"
	_merge_lease_cas_commit "${lease_base}" "${lease_msg}"
}

# _merge_lease_skip_block <drop>...: the `skip=` lines of the next write
# (no trailing newline; empty with MERGE_LEASE_REVOKE_ENABLED off), with each
# <drop>'s own entries removed (a holder is never on the skip list, except
# its one `_unparked` marker on its own head). <drop> is `<pr>` (drop all of
# that PR's entries) or, since issue #10044, `<pr>:<40-hex head>`: all of the
# PR's entries are dropped too, but its entry for exactly that head is kept
# as the un-park marker when its reason is expired or revoked_idle (rewritten
# to `<reason>_unparked`, hard) or already `expired_unparked` /
# `revoked_idle_unparked` (kept unchanged), or `revoked_no_head_gate_unparked`
# (soft; kept as the hard `expired_unparked` marker so a head-gate failure
# never resets the once-per-head budget), or `waiter_recovery` /
# `waiter_recovered` (issue #11227; kept as the hard `waiter_recovered`).
# The kept entry is appended as the newest, so the 50-entry cap evicts it
# last. No API call.
# Known residual: the marker is still an ordinary capped entry, so 50 newer
# entries from other PRs before the same head is released again evict it
# (_merge_lease_skips_normalize's `tail -n 50`), and that head can then be
# un-parked once more (one extra queue cycle, never a permanent park).
# The same holds for `unparked_green_spent` (issue #11224), and for a spent
# head released with a soft reason other than expired / revoked_idle /
# revoked_no_head_gate (the #10612 live-copy one): that soft token replaces
# the marker, so the head can be green-un-parked once more after two further
# releases and the wait (bounded, never a permanent park). A
# `released_conflict` release of a spent head also replaces the marker (its
# token is read by exact name, D6); that entry is hard and never due for a
# green un-park, so the head stays held until it changes.
# Issue #11227: the same residual holds for the `waiter_recovered` marker: a
# soft live-copy release of a recovered head replaces it, so that head can be
# recovered once more after a later expiry and the 2 x hold wait (bounded,
# never a permanent park); a `released_conflict` release also replaces it
# but holds the head until it changes.
_merge_lease_skip_block()
{
	local skip_lines="${MERGE_LEASE_SKIPS:-}" skip_drop skip_drop_pr skip_drop_head skip_keep skip_keep_why
	_merge_lease_revoke_enabled || return 0
	skip_lines="$(_merge_lease_skips_normalize "${skip_lines}")"
	for skip_drop in "$@"; do
		skip_keep=""
		if [[ "${skip_drop}" =~ ^([1-9][0-9]*):([0-9a-f]{40})$ ]]; then
			skip_drop_pr="${BASH_REMATCH[1]}"
			skip_drop_head="${BASH_REMATCH[2]}"
			skip_keep_why="$(printf '%s\n' "${skip_lines}" | { grep -E "^${skip_drop_pr}:${skip_drop_head}:[a-z][a-z_]{0,39}\$" || true; } | tail -n1 | cut -d: -f3)"
			case "${skip_keep_why}" in
				expired|revoked_idle) skip_keep="${skip_drop_pr}:${skip_drop_head}:${skip_keep_why}_unparked" ;;
				expired_unparked|revoked_idle_unparked) skip_keep="${skip_drop_pr}:${skip_drop_head}:${skip_keep_why}" ;;
				revoked_no_head_gate_unparked) skip_keep="${skip_drop_pr}:${skip_drop_head}:expired_unparked" ;;
				# Issue #11227: the grant of a recovered waiter keeps a
				# permanent hard marker for that head.
				waiter_recovery|waiter_recovered) skip_keep="${skip_drop_pr}:${skip_drop_head}:waiter_recovered" ;;
				# Issue #11224: the green un-park is spent for good on this head.
				unparked_green_spent) skip_keep="${skip_drop_pr}:${skip_drop_head}:unparked_green_spent" ;;
			esac
			skip_drop="${skip_drop_pr}"
		fi
		skip_lines="$(_merge_lease_skips_normalize "${skip_lines}" "${skip_drop}")"
		[ -z "${skip_keep}" ] || skip_lines="$(_merge_lease_skips_normalize "$(printf '%s\n%s\n' "${skip_lines}" "${skip_keep}")")"
	done
	[ -z "${skip_lines}" ] || printf '%s\n' "${skip_lines}" | sed 's/^/skip=/'
}

# Holder re-dispatch markers (issue #10571). The merge-lease tick
# (_mt_merge_lease_tick_multi in scripts/review_merge_train.sh) re-dispatches
# the review of a holder that no earlier holder blocks any more at most once
# per (PR, head) per hold, and records that as a `redispatch=<pr>:<head>` line
# after the `skip=` lines and before the `holder=` / `paths:` lines. Older
# readers ignore the line (_merge_lease_parse_holders reads only `holder`
# lines); an older writer drops it, which costs at most one extra dispatch.
# A `redispatch=<pr>:waited` line marks a holder the tick saw share paths
# with an earlier holder; the tick lists active runs only for such a holder
# (or one whose blocker it released) and drops the line when it dispatches.
# Forced final-CI markers (issue #12275, Refs #12239): a
# `redispatch=<pr>:<40-hex head>:unposted` line records the one forced
# final-CI dispatch the merge-lease tick made for a waiter whose finished run
# never posted ci/final (_merge_lease_final_ci_force_mark); `:infra` is
# accepted too, so a later phase's entries survive this writer. Unlike the
# holder markers they are kept by every write (held, released, multi-holder),
# because a waiter is not a holder.
# _merge_lease_redispatched_normalize <lines>: the valid `<pr>:<40-hex head>`
# and `<pr>:waited` entries, duplicates collapsed to their last position, the
# newest 20 kept; then, capped separately at 20, the valid forced markers.
# No API call.
_merge_lease_redispatched_normalize()
{
	local rdn_all
	rdn_all="$({ printf '%s\n' "${1:-}" | grep -E '^[1-9][0-9]*:([0-9a-f]{40}|waited|[0-9a-f]{40}:(unposted|infra))$' || true; } \
		| awk '{ line[NR] = $0; last[$0] = NR } END { for (i = 1; i <= NR; i++) if (last[line[i]] == i) print line[i] }')"
	{ printf '%s\n' "${rdn_all}" | grep -E '^[1-9][0-9]*:([0-9a-f]{40}|waited)$' || true; } | tail -n 20
	{ printf '%s\n' "${rdn_all}" | grep -E '^[1-9][0-9]*:[0-9a-f]{40}:(unposted|infra)$' || true; } | tail -n 20
	return 0
}

# _merge_lease_redispatch_block <pr|pr:head>...: the `redispatch=` lines of
# the next write (no trailing newline; may be empty): only the
# MERGE_LEASE_REDISPATCHED entries whose `<pr>` is a bare argument (a holder
# row of that write; any head, because the row head is written before a
# freshness-sync push and is not the PR head the marker names) or whose exact
# `<pr>:<head>` is an argument. A marker lives only as long as that PR holds;
# the dedupe stays per (PR, head) because the tick checks `<pr>:<PR head>`.
# Forced final-CI markers (`<pr>:<head>:unposted|infra`, issue #12275) are
# emitted whatever the arguments (also with none). No API call.
_merge_lease_redispatch_block()
{
	local rdb_lines rdb_line rdb_arg rdb_out=""
	rdb_lines="$(_merge_lease_redispatched_normalize "${MERGE_LEASE_REDISPATCHED:-}")"
	[ -n "${rdb_lines}" ] || return 0
	while IFS= read -r rdb_line; do
		[ -n "${rdb_line}" ] || continue
		if [[ "${rdb_line}" =~ ^[1-9][0-9]*:[0-9a-f]{40}:(unposted|infra)$ ]]; then
			rdb_out+="redispatch=${rdb_line}"$'\n'
			continue
		fi
		for rdb_arg in "$@"; do
			if [ "${rdb_arg}" = "${rdb_line}" ] || [ "${rdb_arg}" = "${rdb_line%%:*}" ]; then
				rdb_out+="redispatch=${rdb_line}"$'\n'
				break
			fi
		done
	done <<< "${rdb_lines}"
	[ -z "${rdb_out}" ] || printf '%s' "${rdb_out}"
	return 0
}

# _merge_lease_cas_commit <base> <message>: the compare-and-swap shared by
# _merge_lease_write and _merge_lease_write_holders (Phase 5 extraction, body
# unchanged). Commits <message> as a child of MERGE_LEASE_SHA (empty: create
# the ref) and moves the ref with a fast-forward-only PATCH. 0 written, 3 lost
# the race (re-read shows another record), 1 error.
_merge_lease_cas_commit()
{
	local lease_base="$1" lease_msg="$2"
	local lease_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local lease_ref lease_tree lease_parent lease_new_sha
	local -a lease_commit_args=()
	lease_ref="$(_merge_lease_ref_name "${lease_base}")"
	lease_parent="${MERGE_LEASE_SHA:-}"
	lease_tree="${MERGE_LEASE_TREE:-}"
	if [ -z "${lease_tree}" ]; then
		# First use only: any existing tree will do; take the base tip's.
		lease_tree="$(gh_retry _safe_gh_jq "repos/${lease_repo}/commits/${lease_base}" --jq '.commit.tree.sha // ""' 2>/dev/null | tail -n1)"
		[[ "${lease_tree}" =~ ^[0-9a-f]{40}$ ]] || return 1
	fi
	lease_commit_args=(-X POST "repos/${lease_repo}/git/commits" -f "message=${lease_msg}" -f "tree=${lease_tree}")
	[ -n "${lease_parent}" ] && lease_commit_args+=(-f "parents[]=${lease_parent}")
	lease_new_sha="$(GH_RETRY_IDEMPOTENT=true gh_retry _safe_gh_jq "${lease_commit_args[@]}" --jq '.sha // ""' 2>/dev/null | tail -n1)"
	[[ "${lease_new_sha}" =~ ^[0-9a-f]{40}$ ]] || return 1
	if [ -n "${lease_parent}" ]; then
		if gh_retry _safe_gh_jq -X PATCH "repos/${lease_repo}/git/refs/${lease_ref}" -f "sha=${lease_new_sha}" -F force=false >/dev/null 2>&1; then
			MERGE_LEASE_SHA="${lease_new_sha}"
			# Issue #12275: the raw message follows MERGE_LEASE_SHA, so a later
			# record edit (_merge_lease_final_ci_force_mark) in the same tick
			# starts from what was just written, never from an older record.
			MERGE_LEASE_RECORD_MESSAGE="${lease_msg}"
			return 0
		fi
	elif gh_retry _safe_gh_jq -X POST "repos/${lease_repo}/git/refs" -f "ref=refs/${lease_ref}" -f "sha=${lease_new_sha}" >/dev/null 2>&1; then
		MERGE_LEASE_SHA="${lease_new_sha}"
		MERGE_LEASE_TREE="${lease_tree}"
		MERGE_LEASE_RECORD_MESSAGE="${lease_msg}"
		return 0
	fi
	# Refused: a lost compare-and-swap, or an error. Re-read to tell them apart.
	local lease_reread_rc=0
	_merge_lease_read "${lease_base}" || lease_reread_rc=$?
	if [ "${lease_reread_rc}" -eq 0 ] && [ "${MERGE_LEASE_SHA}" != "${lease_parent}" ]; then
		return 3
	fi
	return 1
}

# _merge_lease_final_ci_force_mark <pr> <head> add|drop (issue #12275,
# Refs #12239): adds (or drops) the `redispatch=<pr>:<head>:unposted` line of
# the record _merge_lease_read last read or this tick last wrote
# (MERGE_LEASE_RECORD_MESSAGE, which follows MERGE_LEASE_SHA), before its
# `paths:` line, and commits it through _merge_lease_cas_commit to the base
# its `base=` line names. On success MERGE_LEASE_REDISPATCHED is updated too,
# so later writes of the same tick keep the marker. Exact-line edit of a
# validated literal only. 0 written, 3 lost the race, 1 write error, 2 no
# usable record or bad input (nothing written). On 1 or 3 the record globals
# are restored to their values before the call. No read beyond the
# compare-and-swap's own.
_merge_lease_final_ci_force_mark()
{
	local fm_pr="${1:-}" fm_head="${2:-}" fm_action="${3:-}" fm_line fm_base fm_msg fm_rc=0
	[[ "${fm_pr}" =~ ^[1-9][0-9]*$ ]] && [[ "${fm_head}" =~ ^[0-9a-f]{40}$ ]] || return 2
	case "${fm_action}" in
		add|drop) ;;
		*) return 2 ;;
	esac
	[ -n "${MERGE_LEASE_RECORD_MESSAGE:-}" ] || return 2
	[ "$(head -n1 <<<"${MERGE_LEASE_RECORD_MESSAGE}")" = "merge-lease v1" ] || return 2
	[[ "${MERGE_LEASE_SHA:-}" =~ ^[0-9a-f]{40}$ ]] || return 2
	grep -qx 'paths:' <<< "${MERGE_LEASE_RECORD_MESSAGE}" || return 2
	fm_base="$(printf '%s\n' "${MERGE_LEASE_RECORD_MESSAGE}" | sed -n '/^paths:$/q; s/^base=//p' | head -n1)"
	_merge_lease_valid_base "${fm_base}" || return 2
	fm_line="redispatch=${fm_pr}:${fm_head}:unposted"
	fm_msg="$(printf '%s\n' "${MERGE_LEASE_RECORD_MESSAGE}" | awk -v line="${fm_line}" -v act="${fm_action}" '
		!done_paths && $0 == line { next }
		!done_paths && $0 == "paths:" { done_paths = 1; if (act == "add") print line }
		{ print }')" || return 1
	[ -n "${fm_msg}" ] || return 1
	# A refused compare-and-swap re-reads the record (_merge_lease_cas_commit)
	# and so replaces the tick's record globals with a competitor's record, or
	# with a partial one. They are put back, so any later write of this tick
	# still names the parent the tick decided on and fails its own
	# compare-and-swap (as before this marker existed) instead of overwriting
	# the competitor's grant or erasing skip=/parked_at=/redispatch= lines.
	local fm_name
	local -A fm_saved=()
	for fm_name in MERGE_LEASE_SHA MERGE_LEASE_TREE MERGE_LEASE_STATE MERGE_LEASE_PR MERGE_LEASE_HEAD \
		MERGE_LEASE_EXPIRES MERGE_LEASE_ACQUIRED MERGE_LEASE_PATHS MERGE_LEASE_UPDATED MERGE_LEASE_SKIPS \
		MERGE_LEASE_REDISPATCHED MERGE_LEASE_PARKED_AT MERGE_LEASE_HOLDER_ROWS MERGE_LEASE_HOLDER_ALL_ROWS \
		MERGE_LEASE_HOLDER_PATHS MERGE_LEASE_HOLDER_COUNT MERGE_LEASE_RECORD_MESSAGE; do
		fm_saved["${fm_name}"]="${!fm_name-}"
	done
	_merge_lease_cas_commit "${fm_base}" "${fm_msg}" || fm_rc=$?
	if [ "${fm_rc}" -ne 0 ]; then
		for fm_name in "${!fm_saved[@]}"; do
			printf -v "${fm_name}" '%s' "${fm_saved[${fm_name}]}"
		done
		return "${fm_rc}"
	fi
	MERGE_LEASE_RECORD_MESSAGE="${fm_msg}"
	if [ "${fm_action}" = "add" ]; then
		MERGE_LEASE_REDISPATCHED="$(_merge_lease_redispatched_normalize "$(printf '%s\n%s\n' "${MERGE_LEASE_REDISPATCHED:-}" "${fm_pr}:${fm_head}:unposted")")"
	else
		MERGE_LEASE_REDISPATCHED="$(printf '%s\n' "${MERGE_LEASE_REDISPATCHED:-}" | { grep -Fxv -- "${fm_pr}:${fm_head}:unposted" || true; } | sed '/^$/d')"
	fi
	return 0
}

# _merge_lease_paths_record_form <paths> <max>: one holder's paths as written
# to the record: `*` when empty, over <max>, or when any path holds CR or
# starts with `*` (fails closed; a path can never forge a record line).
_merge_lease_paths_record_form()
{
	local rf_paths rf_max="${2:-200}"
	rf_paths="$(printf '%s\n' "${1:-}" | sed '/^$/d')"
	if [ -z "${rf_paths}" ] || [ "$(printf '%s\n' "${rf_paths}" | wc -l | tr -d ' ')" -gt "${rf_max}" ] \
		|| grep -q -e $'\r' -e '^\*' <<<"${rf_paths}"; then
		echo "*"
		return 0
	fi
	printf '%s\n' "${rf_paths}"
}

# _merge_lease_write_holders <base> <rows> (Phase 5, Refs #9781): writes a
# held record for the ordered holder list <rows> (`pr head expires acquired
# updated`, head `-` when unknown; the first row is the primary). Each
# holder's paths come from _merge_lease_holder_paths. One row writes the v1
# shape with that row's own times, byte-identical to a single-holder record,
# so releasing the other holder never extends this one's lease. Two or more
# rows write pr=/head=/acquired=/updated= of the primary, expires= the latest
# expiry, the skip lines (every holder's own entries dropped, but for its
# `_unparked` marker on its own head, issue #10044), one `holder=`
# line per row, the `holder_path=` lines, then `paths:` with the union (`*`
# when a holder is `*` or the union exceeds MERGE_LEASE_MAX_PATHS). Same
# compare-and-swap and return codes as _merge_lease_write (1 also for
# malformed rows).
_merge_lease_write_holders()
{
	local wh_base="$1" wh_rows wh_pr wh_head wh_exp wh_acq wh_upd wh_max_exp=0 wh_n=0 wh_max_paths wh_line
	local wh_paths wh_union="" wh_union_star=0 wh_holder_lines="" wh_path_lines="" wh_skip_lines wh_skip_block="" wh_msg
	local wh_p_pr="" wh_p_head="" wh_p_acq="" wh_p_upd="" wh_p_paths=""
	local -a wh_drop=() wh_row_arr=() wh_rd_keep=()
	local wh_rd_lines=""
	wh_rows="$(printf '%s\n' "${2:-}" | sed '/^$/d')"
	[ -n "${wh_rows}" ] || return 1
	wh_max_paths="${MERGE_LEASE_MAX_PATHS:-200}"
	[[ "${wh_max_paths}" =~ ^[1-9][0-9]*$ ]] || wh_max_paths=200
	mapfile -t wh_row_arr <<< "${wh_rows}"
	for wh_line in "${wh_row_arr[@]}"; do
		read -r wh_pr wh_head wh_exp wh_acq wh_upd <<< "${wh_line}"
		[[ "${wh_pr}" =~ ^[1-9][0-9]*$ && "${wh_exp}" =~ ^[0-9]+$ && "${wh_acq}" =~ ^[0-9]+$ && "${wh_upd}" =~ ^[0-9]+$ ]] || return 1
		[[ "${wh_head}" =~ ^[0-9a-f]{40}$ ]] || wh_head=""
		wh_n=$((wh_n + 1))
		# Issue #10044: `<pr>:<head>` keeps the holder's own un-park marker.
		if [ -n "${wh_head}" ]; then
			wh_drop+=("${wh_pr}:${wh_head}")
		else
			wh_drop+=("${wh_pr}")
		fi
		# Issue #10571: that holder's re-dispatch markers (any head: the row
		# head predates a freshness-sync push, the marker is on the PR head).
		wh_rd_keep+=("${wh_pr}")
		[ "${wh_exp}" -le "${wh_max_exp}" ] || wh_max_exp="${wh_exp}"
		wh_paths="$(_merge_lease_paths_record_form "$(_merge_lease_holder_paths "${wh_pr}")" "${wh_max_paths}")"
		if [ "${wh_n}" -eq 1 ]; then
			wh_p_pr="${wh_pr}"
			wh_p_head="${wh_head}"
			wh_p_acq="${wh_acq}"
			wh_p_upd="${wh_upd}"
			wh_p_paths="${wh_paths}"
		fi
		wh_holder_lines+="holder=${wh_pr} head=${wh_head} expires=${wh_exp} acquired=${wh_acq} updated=${wh_upd}"$'\n'
		while IFS= read -r wh_line; do
			[ -n "${wh_line}" ] || continue
			wh_path_lines+="holder_path=${wh_pr} ${wh_line}"$'\n'
		done <<< "${wh_paths}"
		if [ "${wh_paths}" = "*" ]; then
			wh_union_star=1
		else
			wh_union+="${wh_paths}"$'\n'
		fi
	done
	wh_skip_lines="$(_merge_lease_skip_block "${wh_drop[@]}")"
	[ -z "${wh_skip_lines}" ] || wh_skip_block="${wh_skip_lines}"$'\n'
	# Issue #11224: `parked_at=` lines follow the skip lines in both shapes.
	if [ -n "${wh_skip_lines}" ]; then
		local wh_parked_lines=""
		wh_parked_lines="$(_merge_lease_parked_block "$(printf '%s\n' "${wh_skip_lines}" | sed 's/^skip=//')" "${wh_drop[@]}")"
		[ -z "${wh_parked_lines}" ] || wh_skip_block+="${wh_parked_lines}"$'\n'
	fi
	# Issue #10571: the `redispatch=` lines follow the skip lines in both shapes.
	wh_rd_lines="$(_merge_lease_redispatch_block ${wh_rd_keep[@]+"${wh_rd_keep[@]}"})"
	[ -z "${wh_rd_lines}" ] || wh_skip_block+="${wh_rd_lines}"$'\n'
	if [ "${wh_n}" -eq 1 ]; then
		wh_msg="merge-lease v1
state=held
base=${wh_base}
pr=${wh_p_pr}
head=${wh_p_head}
expires=${wh_max_exp}
acquired=${wh_p_acq}
updated=${wh_p_upd}
${wh_skip_block}paths:
${wh_p_paths}"
	else
		wh_union="$(printf '%s' "${wh_union}" | sed '/^$/d' | awk '!seen[$0]++')"
		if [ "${wh_union_star}" = 1 ] || [ -z "${wh_union}" ] \
			|| [ "$(printf '%s\n' "${wh_union}" | wc -l | tr -d ' ')" -gt "${wh_max_paths}" ]; then
			wh_union="*"
		fi
		wh_msg="merge-lease v1
state=held
base=${wh_base}
pr=${wh_p_pr}
head=${wh_p_head}
expires=${wh_max_exp}
acquired=${wh_p_acq}
updated=${wh_p_upd}
${wh_skip_block}${wh_holder_lines}${wh_path_lines}paths:
${wh_union}"
	fi
	_merge_lease_cas_commit "${wh_base}" "${wh_msg}"
}

# Paths this PR changes, newline-separated: the freshness check's cache when
# it is for this PR, else one paginated files read. Returns 1 on failure.
_merge_lease_pr_paths()
{
	local lease_pr="$1" lease_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" lease_files_json
	if [ "${PR_BASE_FRESHNESS_PR_PATHS_FOR:-}" = "${lease_pr}" ] && [ -n "${PR_BASE_FRESHNESS_PR_PATHS:-}" ]; then
		printf '%s\n' "${PR_BASE_FRESHNESS_PR_PATHS}"
		return 0
	fi
	# Issue #10980: the merge-mode gate may hold this PR's files JSON
	# (_merge_lease_security_files_prefetch), read once for both the paths and
	# the security-fragment scan; otherwise read it here as before. A prefetch
	# whose read failed for this PR fails here too, without a second retried read.
	[ "${_MERGE_LEASE_PR_FILES_FAILED_FOR:-}" != "${lease_pr}" ] || return 1
	if [ -n "${_MERGE_LEASE_PR_FILES_JSON:-}" ] && [ "${_MERGE_LEASE_PR_FILES_JSON_FOR:-}" = "${lease_pr}" ]; then
		lease_files_json="${_MERGE_LEASE_PR_FILES_JSON}"
	else
		lease_files_json="$(gh_retry _safe_gh_jq --paginate --slurp "repos/${lease_repo}/pulls/${lease_pr}/files?per_page=100" 2>/dev/null)" || return 1
	fi
	jq -e 'type == "array"' >/dev/null 2>&1 <<< "${lease_files_json}" || return 1
	# Phase 4 (Refs #9781): with the soft class on, a path holding CR/LF
	# yields `*` (fail closed) instead of newline-split fragments that could
	# each look soft; so does a non-string name, which would otherwise make
	# jq fail and the gate take its fail-open pr_files_failed path. With the
	# class off the list is as before.
	local lease_soft_on=""
	[ -z "$(_merge_lease_soft_entries 2>/dev/null)" ] || lease_soft_on="1"
	jq -r --arg soft_on "${lease_soft_on}" '[ .[]? | if type == "array" then .[] else . end | select(type == "object")
		| (.filename // empty), (.previous_filename // empty) ] | unique
		| if $soft_on != "" and any(.[]; (type != "string") or test("[\n\r]")) then "*" else .[] end' <<< "${lease_files_json}" 2>/dev/null
}

# ---------------------------------------------------------------------------
# Issue #10612: pre-merge hold for a PR that leaves a `.claude/` live copy
# behind its template.
#
# `_claude_live_copy_premerge_hold <check|apply> <pr> <head_sha> [<base_ref>]`
# Returns 0 for clear, exempt, disabled or skipped; 1 for held; 2 for unknown
# (a pull read, fetch or helper error: the caller keeps the PR off the merge
# lease and never merges on it). `skipped` (reason paths_unavailable|
# paths_unreadable) is the one fail-open case: the PR's file list could not be
# read, which the lease's own path check already treats as fail-open
# (pr_files_failed). Sets CLAUDE_LIVE_COPY_HOLD_OUTCOME (held|clear|exempt|
# unknown|disabled|skipped), CLAUDE_LIVE_COPY_HOLD_REASON, CLAUDE_LIVE_COPY_HOLD_PATHS
# (newline-separated paths under `.claude/`) and CLAUDE_LIVE_COPY_HOLD_INHERITED.
# The drift and provenance rules are scripts/sync_claude_live_copies.py's
# (`premerge-hold`: `is_pipeline_head_ref`, `is_foreign_head_repo`,
# `pending_template_split`); only drift this PR causes holds it, drift
# inherited from the base is only counted. In apply mode a held PR gets, once
# per head: the trusted latch comment ending in
# `<!-- ai:claude-live-copy-premerge-hold:v1 pr=<n> head=<sha> -->` (comment
# first), then ai:needs-human, then auto-merge withdrawn when it is on, then
# the operator-step entry `claude-live-copy-pr-<n>`. The poller's
# release_head_bound_needs_human_latches removes the label once a later head
# is clear. CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED=false|0|no|off turns the
# hold off (no API call). Outside CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY
# (default shubhodeep1/coding-workflows) the result is exempt with no API call.
# API (§14): a PR's paths are read at most once per process
# (_claude_live_copy_hold_pr_paths: the merge train's _MT_FILES_CACHE when the
# train is loaded, else _merge_lease_pr_paths, which reuses the freshness
# check's cache; both are reads the lease path already makes for a grant).
# Nothing else for a PR that changes no `workflow-templates/.claude/` path;
# otherwise one `pulls/<n>` read per PR head per process
# (cached in _CLAUDE_LIVE_COPY_HOLD_CACHE) plus one git fetch (depth 200) into
# a private bare repository removed after the call; the token rides through
# _pr_mt_git_fetch's extraheader, never argv. Apply mode on a held head adds one
# paginated comments read and up to four writes (auto-merge withdrawal first,
# then comment, label, operator-step upsert). A head whose latch is already
# present still withdraws auto-merge that is on and re-runs the keyed
# operator-step upsert (1 identity read, 1 listing, 1 paginated comments read;
# a write only when the entry is missing or differs), once per head per
# process. Log: one
# `CLAUDE_LIVE_COPY_PREMERGE_HOLD pr= head= mode= paths= inherited= outcome= reason=`
# line on stderr per evaluation.
# Issue #11344: a PR whose commits carry `AI-Claude-Live-Mirror: .claude/<p>`
# trailers (review_commit_changes.sh mirrored a template edit to its live
# copy) is held as reason review_mirror_commit even with no drift and on any
# branch (CLAUDE_LIVE_COPY_HOLD_MIRROR=true); drift holds keep precedence. A
# person releases it per head (_claude_live_copy_mirror_release: an approving
# review on the head, or `/release-claude-live <sha>`), which reads clear as
# mirror_released_review|mirror_released_command; unreadable release evidence
# is unknown (mirror_release_unavailable). Such a held head adds one paginated
# reviews read and one paginated comments read (reused by apply mode) per
# head per process; apply mode posts the mirror latch
# (_claude_live_copy_premerge_hold_apply_mirror).
# Issue #12257: a third release route, mirror_released_auto_check. The review
# step scripts/review_autofix_step_claude_live_premerge_check.sh posts one
# signed record per head (`<!-- ai:claude-live-premerge-check:v1 ... -->`);
# only when the comments already read carry an `approve` record for this pr
# and head does _claude_live_copy_mirror_release fetch the PR again (one git
# fetch, depth 200, into a private bare repository) so mirror-release can
# verify the signature and recompute the paths, digest and tripwires. No extra
# API read. CLAUDE_LIVE_COPY_HOLD_BASE holds the PR base the call used, and
# _CLAUDE_LIVE_COPY_MIRROR_COMMENTS (keyed by _CLAUDE_LIVE_COPY_MIRROR_COMMENTS_KEY
# = pr:head) the comments the release read, for that step.
declare -gA _CLAUDE_LIVE_COPY_HOLD_CACHE=()
declare -gA _CLAUDE_LIVE_COPY_HOLD_APPLIED=()
declare -gA _CLAUDE_LIVE_COPY_HOLD_PATHS_CACHE=()
_CLAUDE_LIVE_COPY_HOLD_ELIGIBLE_MODE="${_CLAUDE_LIVE_COPY_HOLD_ELIGIBLE_MODE:-check}"
_CLAUDE_LIVE_COPY_HOLD_PATH_RE='^[A-Za-z0-9._/-]{1,200}$'

_claude_live_copy_hold_enabled()
{
	case "$(printf '%s' "${CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" in
		false|0|no|off) return 1 ;;
	esac
	return 0
}

# `_claude_live_copy_hold_pr_paths <pr>`: the PR's changed paths into
# _CLAUDE_LIVE_COPY_HOLD_PR_PATHS (newline-separated; `*` = unknown names);
# returns 1 when they cannot be read. One read per PR per process.
_claude_live_copy_hold_pr_paths()
{
	local cp_pr="$1" cp_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" cp_out=""
	_CLAUDE_LIVE_COPY_HOLD_PR_PATHS=""
	if [ -n "${_CLAUDE_LIVE_COPY_HOLD_PATHS_CACHE[${cp_pr}]+set}" ]; then
		_CLAUDE_LIVE_COPY_HOLD_PR_PATHS="${_CLAUDE_LIVE_COPY_HOLD_PATHS_CACHE[${cp_pr}]}"
		return 0
	fi
	if declare -F _mt_pr_files_into >/dev/null 2>&1 && [ -n "${MT_REPO:-}" ] && [ "${MT_REPO}" = "${cp_repo}" ]; then
		_mt_pr_files_into cp_out "${cp_pr}" || return 1
	else
		cp_out="$(_merge_lease_pr_paths "${cp_pr}" 2>/dev/null)" || return 1
	fi
	_CLAUDE_LIVE_COPY_HOLD_PATHS_CACHE[${cp_pr}]="${cp_out}"
	_CLAUDE_LIVE_COPY_HOLD_PR_PATHS="${cp_out}"
	return 0
}

_claude_live_copy_hold_log()
{
	echo "CLAUDE_LIVE_COPY_PREMERGE_HOLD pr=$1 head=${2:0:12} mode=$3 paths=$4 inherited=$5 outcome=$6 reason=$7" >&2
}

# `_claude_live_copy_hold_eval <pr> <head> <base_ref> <head_ref> <head_repo>
# [<author_login> <author_type> <author_association>]`:
# fetch the PR head and base into a private bare repository and run the
# premerge-hold helper. Sets the CLAUDE_LIVE_COPY_HOLD_* variables; returns
# as _claude_live_copy_premerge_hold. The repository is removed on return.
# When the depth-200 histories do not meet (helper reason
# merge_base_unavailable), both refs are fetched once more at depth 2000 and
# the helper runs a second time, so a PR far behind its base is not stuck at
# unknown. The same re-fetch runs when the helper's provenance count reached
# the shallow boundary (held, reason provenance_history_shallow).
_claude_live_copy_hold_eval()
{
	local ce_pr="$1" ce_head="$2" ce_base="$3" ce_head_ref="$4" ce_head_repo="$5"
	local ce_author_login="${6:-}" ce_author_type="${7:-}" ce_author_association="${8:-}" ce_title="${9:-}" ce_attempt
	local ce_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" ce_server="${GITHUB_SERVER_URL:-https://github.com}"
	local ce_script ce_dir="" ce_fetched="" ce_base_sha="" ce_json="" ce_rc=0 ce_outcome ce_reason ce_path
	ce_script="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)/sync_claude_live_copies.py"
	if [ ! -f "${ce_script}" ] || [ -L "${ce_script}" ] || ! grep -q 'premerge-hold' "${ce_script}" 2>/dev/null; then
		CLAUDE_LIVE_COPY_HOLD_REASON="helper_unavailable"
		return 2
	fi
	if ! [[ "${ce_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [[ "${ce_repo}" == *..* ]]; then
		CLAUDE_LIVE_COPY_HOLD_REASON="invalid_repository"
		return 2
	fi
	if ! git check-ref-format --branch "${ce_base}" >/dev/null 2>&1 || [[ "${ce_base}" == -* ]]; then
		CLAUDE_LIVE_COPY_HOLD_REASON="invalid_base"
		return 2
	fi
	# Issue #10888: the three init steps run one at a time so a
	# probe_init_failed names its failing stage, exit code and error text
	# (CLAUDE_LIVE_COPY_HOLD_PROBE_*; _claude_live_copy_premerge_hold prints
	# them). None of the three commands takes a token.
	# The review job exports GIT_DIR and GIT_WORK_TREE (step
	# "Activate workspace shell context"), and `git init --bare` refuses
	# GIT_WORK_TREE without GIT_DIR, so both init steps run with the git
	# repository variables removed (as the helper call below does).
	local ce_init_out="" ce_init_rc=0 ce_init_stage=""
	ce_init_out="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/claude-live-copy-hold.XXXXXX" 2>&1)" || ce_init_rc=$?
	if [ "${ce_init_rc}" -eq 0 ] && [ -n "${ce_init_out}" ] && [ -d "${ce_init_out}" ]; then
		ce_dir="${ce_init_out}"
		ce_init_out="$(env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE -u GIT_OBJECT_DIRECTORY -u GIT_COMMON_DIR git init -q --bare "${ce_dir}" 2>&1 >/dev/null)" || ce_init_rc=$?
		if [ "${ce_init_rc}" -ne 0 ]; then
			ce_init_stage="init"
		else
			ce_init_out="$(env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE -u GIT_OBJECT_DIRECTORY -u GIT_COMMON_DIR git --git-dir="${ce_dir}" remote add origin "${ce_server%/}/${ce_repo}.git" 2>&1 >/dev/null)" || ce_init_rc=$?
			[ "${ce_init_rc}" -eq 0 ] || ce_init_stage="remote_add"
		fi
	else
		ce_init_stage="mktemp"
		[ "${ce_init_rc}" -ne 0 ] || ce_init_rc=1
	fi
	if [ -n "${ce_init_stage}" ]; then
		[ -n "${ce_dir}" ] && rm -rf -- "${ce_dir}"
		CLAUDE_LIVE_COPY_HOLD_REASON="probe_init_failed"
		CLAUDE_LIVE_COPY_HOLD_PROBE_STAGE="${ce_init_stage}"
		CLAUDE_LIVE_COPY_HOLD_PROBE_RC="${ce_init_rc}"
		# One line (CR/LF become spaces), URL userinfo redacted, at most 300 bytes.
		CLAUDE_LIVE_COPY_HOLD_PROBE_ERR="$(printf '%s' "${ce_init_out}" | tr '\r\n' '  ' | sed -E 's#://[^/@ ]*@#://***@#g' | head -c 300)" || true
		return 2
	fi
	# Call-scoped: _pr_mt_git_fetch fetches into this repository only.
	local _PR_PROBE_GIT_DIR="${ce_dir}"
	if ! _pr_mt_git_fetch 120 --quiet --no-tags --no-write-fetch-head --depth=200 origin \
		"+refs/pull/${ce_pr}/head:refs/claude-live-copy-hold/head" \
		"+refs/heads/${ce_base}:refs/claude-live-copy-hold/base" >/dev/null 2>&1; then
		rm -rf -- "${ce_dir}"
		CLAUDE_LIVE_COPY_HOLD_REASON="fetch_failed"
		return 2
	fi
	ce_fetched="$(git --git-dir="${ce_dir}" rev-parse --verify --quiet 'refs/claude-live-copy-hold/head^{commit}' 2>/dev/null || true)"
	ce_base_sha="$(git --git-dir="${ce_dir}" rev-parse --verify --quiet 'refs/claude-live-copy-hold/base^{commit}' 2>/dev/null || true)"
	if [ "${ce_fetched}" != "${ce_head}" ]; then
		rm -rf -- "${ce_dir}"
		CLAUDE_LIVE_COPY_HOLD_REASON="head_moved"
		return 2
	fi
	if ! [[ "${ce_base_sha}" =~ ^[0-9a-f]{40}$ ]]; then
		rm -rf -- "${ce_dir}"
		CLAUDE_LIVE_COPY_HOLD_REASON="base_unavailable"
		return 2
	fi
	for ce_attempt in 1 2; do
		ce_rc=0
		# Only stdout (the JSON line) is captured; the helper's stderr, its
		# contractual `CLAUDE_LIVE_SYNC premerge_hold ...` line, reaches the job log.
		ce_json="$(env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE -u GIT_OBJECT_DIRECTORY PYTHONDONTWRITEBYTECODE=1 \
			timeout 120 python3 "${ce_script}" premerge-hold --git-dir "${ce_dir}" --base "${ce_base_sha}" --head "${ce_head}" \
			--head-ref "${ce_head_ref}" --head-repo "${ce_head_repo}" --repository "${ce_repo}" \
			--author-login "${ce_author_login}" --author-type "${ce_author_type}" --author-association "${ce_author_association}" \
			--title="${ce_title}")" || ce_rc=$?
		[ "${ce_attempt}" = "1" ] || break
		# Issue #10612: also when the provenance count ran into the shallow
		# boundary (held, reason provenance_history_shallow).
		case "$(jq -r 'if type == "object" then (.reason // "") else "" end' <<< "${ce_json}" 2>/dev/null || true)" in
			merge_base_unavailable|provenance_history_shallow) ;;
			*) break ;;
		esac
		# One bounded deeper fetch; a failure keeps the first result.
		_pr_mt_git_fetch 180 --quiet --no-tags --no-write-fetch-head --depth=2000 origin \
			"+refs/pull/${ce_pr}/head:refs/claude-live-copy-hold/head" \
			"+refs/heads/${ce_base}:refs/claude-live-copy-hold/base" >/dev/null 2>&1 || break
		ce_fetched="$(git --git-dir="${ce_dir}" rev-parse --verify --quiet 'refs/claude-live-copy-hold/head^{commit}' 2>/dev/null || true)"
		ce_base_sha="$(git --git-dir="${ce_dir}" rev-parse --verify --quiet 'refs/claude-live-copy-hold/base^{commit}' 2>/dev/null || true)"
		if [ "${ce_fetched}" != "${ce_head}" ]; then
			rm -rf -- "${ce_dir}"
			CLAUDE_LIVE_COPY_HOLD_REASON="head_moved"
			return 2
		fi
		if ! [[ "${ce_base_sha}" =~ ^[0-9a-f]{40}$ ]]; then
			rm -rf -- "${ce_dir}"
			CLAUDE_LIVE_COPY_HOLD_REASON="base_unavailable"
			return 2
		fi
	done
	rm -rf -- "${ce_dir}"
	ce_outcome="$(jq -r 'if type == "object" then (.outcome // "") else "" end' <<< "${ce_json}" 2>/dev/null || true)"
	ce_reason="$(jq -r 'if type == "object" then (.reason // "") else "" end' <<< "${ce_json}" 2>/dev/null || true)"
	[[ "${ce_reason}" =~ ^[A-Za-z0-9_]{1,64}$ ]] || ce_reason="unparsed"
	CLAUDE_LIVE_COPY_HOLD_INHERITED="$(jq -r 'if type == "object" and (.inherited | type) == "number" then .inherited else 0 end' <<< "${ce_json}" 2>/dev/null || echo 0)"
	[[ "${CLAUDE_LIVE_COPY_HOLD_INHERITED}" =~ ^[0-9]+$ ]] || CLAUDE_LIVE_COPY_HOLD_INHERITED=0
	if [ "${ce_rc}" -ne 0 ] || [ "${ce_outcome}" = "error" ]; then
		CLAUDE_LIVE_COPY_HOLD_REASON="helper_${ce_reason}"
		return 2
	fi
	case "${ce_outcome}" in
		clear|exempt)
			CLAUDE_LIVE_COPY_HOLD_OUTCOME="${ce_outcome}"
			CLAUDE_LIVE_COPY_HOLD_REASON="${ce_reason}"
			return 0
			;;
		held)
			CLAUDE_LIVE_COPY_HOLD_PATHS="$(jq -r '(.paths // []) | if type == "array" then .[] else empty end | select(type == "string")' <<< "${ce_json}" 2>/dev/null || true)"
			if [ -z "${CLAUDE_LIVE_COPY_HOLD_PATHS}" ]; then
				CLAUDE_LIVE_COPY_HOLD_REASON="helper_no_paths"
				return 2
			fi
			# Same pattern as the helper: these paths reach comments and logs.
			while IFS= read -r ce_path; do
				if ! [[ "${ce_path}" =~ ${_CLAUDE_LIVE_COPY_HOLD_PATH_RE} ]] || [[ "${ce_path}" == *..* ]]; then
					CLAUDE_LIVE_COPY_HOLD_PATHS=""
					CLAUDE_LIVE_COPY_HOLD_REASON="unsafe_path"
					return 2
				fi
			done <<< "${CLAUDE_LIVE_COPY_HOLD_PATHS}"
			# Held paths the helper left out of its capped list (named only as a count).
			CLAUDE_LIVE_COPY_HOLD_OMITTED="$(jq -r 'if type == "object" and (.omitted | type) == "number" then .omitted else 0 end' <<< "${ce_json}" 2>/dev/null || echo 0)"
			[[ "${CLAUDE_LIVE_COPY_HOLD_OMITTED}" =~ ^[0-9]+$ ]] || CLAUDE_LIVE_COPY_HOLD_OMITTED=0
			# Issue #11344: a review mirror commit (reason review_mirror_commit).
			CLAUDE_LIVE_COPY_HOLD_MIRROR="false"
			if [ "${ce_reason}" = "review_mirror_commit" ] && jq -e 'type == "object" and .mirror == true' >/dev/null 2>&1 <<< "${ce_json}"; then
				CLAUDE_LIVE_COPY_HOLD_MIRROR="true"
			fi
			CLAUDE_LIVE_COPY_HOLD_OUTCOME="held"
			CLAUDE_LIVE_COPY_HOLD_REASON="${ce_reason}"
			return 1
			;;
	esac
	CLAUDE_LIVE_COPY_HOLD_REASON="helper_unparsed"
	return 2
}

# `_claude_live_copy_mirror_release <pr> <head>` (issue #11344): for a head
# held as review_mirror_commit, decide whether a person released it. One
# paginated `pulls/<n>/reviews` read (no existing read carries review state)
# and one paginated `issues/<n>/comments` read (kept in the caller's
# ch_mirror_comments, so apply mode in the same call does not read it again),
# then `sync_claude_live_copies.py mirror-release` decides: an APPROVED
# review on exactly <head>, or a `/release-claude-live <sha>` comment naming
# <head> (or its 12-character prefix), from a non-bot OWNER/MEMBER/COLLABORATOR
# `User`; signed, marker-carrying or app-posted comments never count.
# Released: returns 0, outcome clear, reason mirror_released_review|
# mirror_released_command. Not released: returns 1 (still held). A failed read
# or helper: returns 2, outcome unknown, reason mirror_release_unavailable
# (fail closed). A new head needs a new release.
# Issue #12257: with <base> (the PR's base branch) and a signed `approve`
# record of the pre-merge check for this pr and head among the comments,
# mirror-release also gets --git-dir/--base/--repository/--pr and may answer
# via=auto_check (reason mirror_released_auto_check). A failed fetch passes no
# auto arguments, so only the person routes can release.
_claude_live_copy_mirror_release()
{
	local mr_pr="$1" mr_head="$2" mr_base="${3:-}" mr_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local mr_script mr_reviews="" mr_comments="" mr_dir="" mr_out="" mr_released="" mr_via=""
	local -a mr_auto_args=()
	mr_script="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)/sync_claude_live_copies.py"
	# The two reads are captured before jq (as the apply path does): piped
	# straight into `jq -s`, a failed read would look like an empty list.
	if [ -f "${mr_script}" ] && [ ! -L "${mr_script}" ] && grep -q 'mirror-release' "${mr_script}" 2>/dev/null \
		&& mr_reviews="$(gh_retry gh api --paginate "repos/${mr_repo}/pulls/${mr_pr}/reviews?per_page=100" 2>/dev/null)" \
		&& mr_reviews="$(jq -s 'add // []' <<< "${mr_reviews}" 2>/dev/null)" \
		&& jq -e 'type == "array"' >/dev/null 2>&1 <<< "${mr_reviews}" \
		&& mr_comments="$(gh_retry gh api --paginate "repos/${mr_repo}/issues/${mr_pr}/comments?per_page=100" 2>/dev/null)" \
		&& mr_comments="$(jq -s 'add // []' <<< "${mr_comments}" 2>/dev/null)" \
		&& jq -e 'type == "array"' >/dev/null 2>&1 <<< "${mr_comments}" \
		&& mr_dir="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/claude-live-copy-mirror.XXXXXX" 2>/dev/null)" \
		&& printf '%s' "${mr_reviews}" > "${mr_dir}/reviews.json" \
		&& printf '%s' "${mr_comments}" > "${mr_dir}/comments.json" \
		&& _claude_live_copy_auto_check_args "${mr_pr}" "${mr_head}" "${mr_base}" "${mr_comments}" \
		&& mr_out="$(env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE -u GIT_OBJECT_DIRECTORY -u GIT_COMMON_DIR \
			PYTHONDONTWRITEBYTECODE=1 PYTHONSAFEPATH=1 timeout 300 python3 -I -B "${mr_script}" mirror-release --head "${mr_head}" \
			--reviews-file "${mr_dir}/reviews.json" --comments-file "${mr_dir}/comments.json" "${mr_auto_args[@]}" 2>/dev/null)" \
		&& mr_released="$(jq -r 'if type == "object" and (.released | type) == "boolean" then (.released | tostring) else "" end' <<< "${mr_out}" 2>/dev/null)" \
		&& [ -n "${mr_released}" ]; then
		[ -z "${mr_dir}" ] || rm -rf -- "${mr_dir}"
		[ -z "${CLAUDE_LIVE_COPY_AUTO_GIT_DIR:-}" ] || rm -rf -- "${CLAUDE_LIVE_COPY_AUTO_GIT_DIR}"
		CLAUDE_LIVE_COPY_AUTO_GIT_DIR=""
		ch_mirror_comments="${mr_comments}"
		_CLAUDE_LIVE_COPY_MIRROR_COMMENTS="${mr_comments}"
		_CLAUDE_LIVE_COPY_MIRROR_COMMENTS_KEY="${mr_pr}:${mr_head}"
		if [ "${mr_released}" = "true" ]; then
			mr_via="$(jq -r '.via // ""' <<< "${mr_out}" 2>/dev/null || true)"
			case "${mr_via}" in
				review|command|auto_check) ;;
				*) mr_via="review" ;;
			esac
			CLAUDE_LIVE_COPY_HOLD_OUTCOME="clear"
			CLAUDE_LIVE_COPY_HOLD_REASON="mirror_released_${mr_via}"
			return 0
		fi
		return 1
	fi
	[ -z "${mr_dir}" ] || rm -rf -- "${mr_dir}"
	[ -z "${CLAUDE_LIVE_COPY_AUTO_GIT_DIR:-}" ] || rm -rf -- "${CLAUDE_LIVE_COPY_AUTO_GIT_DIR}"
	CLAUDE_LIVE_COPY_AUTO_GIT_DIR=""
	CLAUDE_LIVE_COPY_HOLD_OUTCOME="unknown"
	CLAUDE_LIVE_COPY_HOLD_REASON="mirror_release_unavailable"
	return 2
}

# `_claude_live_copy_auto_check_args <pr> <head> <base_ref> <comments_json>`
# (issue #12257): fills the caller's mr_auto_args with the mirror-release
# auto_check arguments when <comments_json> holds a comment whose first line
# starts with this pr and head's `approve` record marker and the PR fetches
# (CLAUDE_LIVE_COPY_AUTO_GIT_DIR; the caller removes it). Always returns 0:
# no record, no base or a failed fetch leaves the arguments empty.
_claude_live_copy_auto_check_args()
{
	local aa_pr="$1" aa_head="$2" aa_base="$3" aa_comments="$4" aa_prefix
	mr_auto_args=()
	[ -n "${aa_base}" ] || return 0
	aa_prefix="<!-- ai:claude-live-premerge-check:v1 pr=${aa_pr} head=${aa_head} verdict=approve "
	jq -e --arg prefix "${aa_prefix}" 'type == "array" and any(.[]; (.body // "") | type == "string" and (sub("^\\s+"; "") | startswith($prefix)))' \
		>/dev/null 2>&1 <<< "${aa_comments}" || return 0
	_claude_live_copy_auto_check_git "${aa_pr}" "${aa_head}" "${aa_base}" || return 0
	mr_auto_args=(--git-dir "${CLAUDE_LIVE_COPY_AUTO_GIT_DIR}" --base "${CLAUDE_LIVE_COPY_AUTO_BASE_SHA}" \
		--repository "${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" --pr "${aa_pr}")
	return 0
}

# `_claude_live_copy_auto_check_git <pr> <head> <base_ref>` (issue #12257):
# fetch refs/pull/<pr>/head and <base_ref> (depth 200, once more at depth 2000
# when they do not meet) into a private bare repository. Sets
# CLAUDE_LIVE_COPY_AUTO_GIT_DIR and CLAUDE_LIVE_COPY_AUTO_BASE_SHA; the caller
# removes the directory. Returns 1 (directory removed) on any failure or
# when the fetched head is not <head>. The token rides through
# _pr_mt_git_fetch's extraheader, never argv.
_claude_live_copy_auto_check_git()
{
	local ag_pr="$1" ag_head="$2" ag_base="$3" ag_dir="" ag_fetched="" ag_base_sha="" ag_depth
	local ag_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" ag_server="${GITHUB_SERVER_URL:-https://github.com}"
	CLAUDE_LIVE_COPY_AUTO_GIT_DIR=""
	CLAUDE_LIVE_COPY_AUTO_BASE_SHA=""
	if ! [[ "${ag_pr}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${ag_head}" =~ ^[0-9a-f]{40}$ ]] \
		|| ! [[ "${ag_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [[ "${ag_repo}" == *..* ]] \
		|| ! git check-ref-format --branch "${ag_base}" >/dev/null 2>&1 || [[ "${ag_base}" == -* ]]; then
		return 1
	fi
	ag_dir="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/claude-live-copy-auto.XXXXXX" 2>/dev/null)" || return 1
	if [ -z "${ag_dir}" ] || [ ! -d "${ag_dir}" ] \
		|| ! env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE -u GIT_OBJECT_DIRECTORY -u GIT_COMMON_DIR git init -q --bare "${ag_dir}" >/dev/null 2>&1 \
		|| ! env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE -u GIT_OBJECT_DIRECTORY -u GIT_COMMON_DIR git --git-dir="${ag_dir}" remote add origin "${ag_server%/}/${ag_repo}.git" >/dev/null 2>&1; then
		[ -z "${ag_dir}" ] || rm -rf -- "${ag_dir}"
		return 1
	fi
	local _PR_PROBE_GIT_DIR="${ag_dir}"
	for ag_depth in 200 2000; do
		if ! _pr_mt_git_fetch 180 --quiet --no-tags --no-write-fetch-head "--depth=${ag_depth}" origin \
			"+refs/pull/${ag_pr}/head:refs/claude-live-copy-auto/head" \
			"+refs/heads/${ag_base}:refs/claude-live-copy-auto/base" >/dev/null 2>&1; then
			rm -rf -- "${ag_dir}"
			return 1
		fi
		ag_fetched="$(env -u GIT_DIR -u GIT_WORK_TREE git --git-dir="${ag_dir}" rev-parse --verify --quiet 'refs/claude-live-copy-auto/head^{commit}' 2>/dev/null || true)"
		ag_base_sha="$(env -u GIT_DIR -u GIT_WORK_TREE git --git-dir="${ag_dir}" rev-parse --verify --quiet 'refs/claude-live-copy-auto/base^{commit}' 2>/dev/null || true)"
		if [ "${ag_fetched}" != "${ag_head}" ] || ! [[ "${ag_base_sha}" =~ ^[0-9a-f]{40}$ ]]; then
			rm -rf -- "${ag_dir}"
			return 1
		fi
		env -u GIT_DIR -u GIT_WORK_TREE git --git-dir="${ag_dir}" merge-base "${ag_base_sha}" "${ag_head}" >/dev/null 2>&1 && break
	done
	CLAUDE_LIVE_COPY_AUTO_GIT_DIR="${ag_dir}"
	CLAUDE_LIVE_COPY_AUTO_BASE_SHA="${ag_base_sha}"
	return 0
}

# `_claude_live_copy_hold_cache_drop <pr> <head>` (issue #12257): forget the
# cached verdict for pr:head, so the next call evaluates the head again (the
# pre-merge check calls it after posting its record).
_claude_live_copy_hold_cache_drop()
{
	unset "_CLAUDE_LIVE_COPY_HOLD_CACHE[$1:$2]"
	return 0
}

# `_claude_live_copy_premerge_hold_apply <pr> <head> <auto_merge> <labels_csv>`:
# the visible hold for a held head, at most once per head (a trusted comment
# carrying this head's marker means it is already applied). Best-effort after
# the comment: a failed comment adds no label (comment first, so the latch
# release can bind the label to it) and the next tick retries.
_claude_live_copy_premerge_hold_apply()
{
	local ca_pr="$1" ca_head="$2" ca_auto_merge="$3" ca_labels="$4"
	local ca_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" ca_comments ca_marker ca_body ca_path ca_lines="" ca_count=0
	local ca_lib_dir ca_steps_file ca_step_script ca_outcome="applied" ca_reason="latch_posted"
	ca_marker="<!-- ai:claude-live-copy-premerge-hold:v1 pr=${ca_pr} head=${ca_head} -->"
	# Auto-merge first, before any read that can fail: GitHub auto-merge never
	# passes through the merge lease or the final-CI resume, so a tick whose
	# comments read or comment post fails must still withdraw it (from this
	# call's pulls/<n> read, no extra read).
	if [ "${ca_auto_merge}" = "true" ]; then
		gh_retry gh pr merge "${ca_pr}" --repo "${ca_repo}" --disable-auto >/dev/null 2>&1 \
			|| echo "::warning::CLAUDE_LIVE_COPY_PREMERGE_HOLD pr=${ca_pr} outcome=auto_merge_withdraw_failed"
	fi
	# The read is captured before jq: piped straight into `jq -s`, a failed
	# read (without pipefail) would look like an empty list and post the
	# latch comment again.
	if [ -n "${ch_mirror_comments:-}" ]; then
		# Issue #11344: read moments ago by the mirror release check.
		ca_comments="${ch_mirror_comments}"
	elif ! ca_comments="$(gh_retry gh api --paginate "repos/${ca_repo}/issues/${ca_pr}/comments?per_page=100" 2>/dev/null)" \
		|| ! ca_comments="$(jq -s 'add // []' <<< "${ca_comments}" 2>/dev/null)" \
		|| ! jq -e 'type == "array"' >/dev/null 2>&1 <<< "${ca_comments}"; then
		echo "CLAUDE_LIVE_COPY_PREMERGE_HOLD pr=${ca_pr} head=${ca_head:0:12} mode=apply outcome=apply_skipped reason=comments_unavailable" >&2
		return 1
	fi
	if jq -e --arg m "${ca_marker}" 'any(.[]; type == "object"
		and ((((.user.login // "") | test("\\[bot\\]$")) or ((.author_association // "") | IN("OWNER", "MEMBER", "COLLABORATOR"))))
		and ((.body // "") | contains($m)))' >/dev/null 2>&1 <<< "${ca_comments}"; then
		# The comment alone does not prove the rest landed. Auto-merge was
		# withdrawn above, and the keyed operator-step upsert below runs again
		# (it writes only when the entry text differs). A missing
		# ai:needs-human is not re-added here: a label added later than 30
		# minutes after the comment would not bind to the latch, so the poller
		# could never release it; the lease and final-CI checks hold the PR
		# without the label.
		ca_outcome="already_applied"
		ca_reason="latch_present"
	fi
	if [ "${CLAUDE_LIVE_COPY_HOLD_MIRROR:-false}" = "true" ]; then
		_claude_live_copy_premerge_hold_apply_mirror "${ca_pr}" "${ca_head}" "${ca_labels}" "${ca_outcome}" "${ca_reason}"
		return $?
	fi
	while IFS= read -r ca_path; do
		[ -n "${ca_path}" ] || continue
		ca_lines+="- copy \`workflow-templates/.claude/${ca_path}\` to \`.claude/${ca_path}\` on this PR branch after review"$'\n'
		ca_count=$((ca_count + 1))
	done <<< "${CLAUDE_LIVE_COPY_HOLD_PATHS}"
	if [[ "${CLAUDE_LIVE_COPY_HOLD_OMITTED:-0}" =~ ^[1-9][0-9]*$ ]]; then
		ca_lines+="- and ${CLAUDE_LIVE_COPY_HOLD_OMITTED} more paths not listed here (this comment names at most ${ca_count}): copy every \`workflow-templates/.claude/\` file that differs from its \`.claude/\` live copy on this PR branch after review"$'\n'
	fi
	# First apply on this head: the latch comment, then the label.
	if [ "${ca_outcome}" = "applied" ]; then
	ca_body="**\`.claude\` live copy behind its template: merge held**

This PR changes \`workflow-templates/.claude/\` files on head \`${ca_head:0:12}\` but leaves their live copies under \`.claude/\` different. The pipeline's editors cannot write \`.claude/**\`, and after a merge the post-merge sync holds this copy for a person, so \`main\` would fail \`tests/test_claude_template_live_parity.py\` until then. The merge lease is not granted and \`ai:needs-human\` is set until the live copies match on this branch:

${ca_lines}
Push the copies as a new head; once the live copies match, the poller removes \`ai:needs-human\` and the merge path resumes on its own. Repo variable \`CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED=false\` turns this hold off.

${ca_marker}"
	if ! gh_retry gh api "repos/${ca_repo}/issues/${ca_pr}/comments" -f body="${ca_body}" >/dev/null 2>&1; then
		echo "::warning::CLAUDE_LIVE_COPY_PREMERGE_HOLD pr=${ca_pr} head=${ca_head:0:12} mode=apply outcome=apply_failed reason=comment_failed (the PR stays off the merge lease; the next tick retries)"
		return 1
	fi
	if ! printf ',%s,' "${ca_labels}" | grep -Fq ',ai:needs-human,'; then
		declare -F ensure_label_exists >/dev/null 2>&1 && { ensure_label_exists "ai:needs-human" "${ca_repo}" >/dev/null 2>&1 || true; }
		gh_retry gh issue edit "${ca_pr}" --repo "${ca_repo}" --add-label "ai:needs-human" >/dev/null 2>&1 \
			|| echo "::warning::CLAUDE_LIVE_COPY_PREMERGE_HOLD pr=${ca_pr} outcome=label_failed (the PR stays off the merge lease)"
	fi
	fi
	ca_lib_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)"
	ca_step_script="${ca_lib_dir}/operator_step_issue.py"
	if [ -f "${ca_step_script}" ] && [ ! -L "${ca_step_script}" ] && ca_steps_file="$(mktemp "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/claude-live-copy-steps.XXXXXX" 2>/dev/null)"; then
		# One step per path; operator_step_issue.py takes at most 20 steps, so
		# the 20th step names every further listed path and counts the held
		# paths the helper left out of its list (CLAUDE_LIVE_COPY_HOLD_OMITTED).
		# The count comes first: operator_step_issue.py cuts a field at 2000
		# characters, which may shorten the path list but not the count.
		local ca_omitted="${CLAUDE_LIVE_COPY_HOLD_OMITTED:-0}"
		[[ "${ca_omitted}" =~ ^(0|[1-9][0-9]{0,8})$ ]] || ca_omitted=0
		printf '%s\n' "${CLAUDE_LIVE_COPY_HOLD_PATHS}" | jq -R -s --arg pr "${ca_pr}" --argjson omitted "${ca_omitted}" '
			[split("\n")[] | select(length > 0)] as $p
			| ($p[19:]) as $rest
			| ([$p[0:19][] | {title: ("Copy .claude/" + . + " on PR #" + $pr),
				instructions: ("copy `workflow-templates/.claude/" + . + "` to `.claude/" + . + "` on this PR branch after review")}])
			+ (if (($p | length) + $omitted) > 19 then [{title: ("Copy " + (($rest | length) + $omitted | tostring) + " more .claude live copies on PR #" + $pr),
				instructions: ((if $omitted > 0 then "And " + ($omitted | tostring) + " more paths the hold comment on PR #" + $pr + " counts but does not name: copy every `workflow-templates/.claude/` file that differs from its `.claude/` live copy on that branch after review." else "" end)
					+ (if ($rest | length) > 0 then (if $omitted > 0 then " " else "" end) + "copy `workflow-templates/.claude/<path>` to `.claude/<path>` on this PR branch after review for each of: " + ($rest | map("`" + . + "`") | join(", ")) + "." else "" end))}] else [] end)' \
			> "${ca_steps_file}" 2>/dev/null
		if ! PYTHONDONTWRITEBYTECODE=1 timeout 120 python3 "${ca_step_script}" upsert --repo "${ca_repo}" --key "claude-live-copy-pr-${ca_pr}" \
			--source "PR #${ca_pr}: .claude live copies behind their templates" --steps-file "${ca_steps_file}" >/dev/null 2>&1; then
			echo "::warning::CLAUDE_LIVE_COPY_PREMERGE_HOLD pr=${ca_pr} outcome=operator_step_failed (the hold comment on the PR carries the same steps)"
		fi
		rm -f -- "${ca_steps_file}"
	else
		echo "::warning::CLAUDE_LIVE_COPY_PREMERGE_HOLD pr=${ca_pr} outcome=operator_step_failed reason=steps_unavailable (the hold comment on the PR carries the same steps)"
	fi
	echo "CLAUDE_LIVE_COPY_PREMERGE_HOLD pr=${ca_pr} head=${ca_head:0:12} mode=apply paths=${ca_count} outcome=${ca_outcome} reason=${ca_reason}" >&2
	return 0
}

# `_claude_live_copy_premerge_hold_apply_mirror <pr> <head> <labels_csv>
# <outcome> <reason>` (issue #11344): the latch for a head held as
# review_mirror_commit. Called by _claude_live_copy_premerge_hold_apply after
# its auto-merge withdrawal and latch-presence check (<outcome> applied or
# already_applied); same order (comment first, then ai:needs-human, then the
# keyed operator step `claude-live-copy-pr-<n>`). The comment names the
# mirrored live copies and how a person releases this head; it carries
# `<!-- ai:claude-live-copy-mirror-hold:v1 pr=<n> head=<sha> -->` just above
# the unchanged latch marker (still the last line), which lets the poller's
# release_head_bound_needs_human_latches release the label on this same head
# once the hold reads clear (mirror_released_*).
_claude_live_copy_premerge_hold_apply_mirror()
{
	local cm_pr="$1" cm_head="$2" cm_labels="$3" cm_outcome="$4" cm_reason="$5"
	local cm_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" cm_path cm_lines="" cm_count=0 cm_body
	local cm_lib_dir cm_step_script cm_steps_file cm_release
	cm_release="an approving review on head \`${cm_head:0:12}\` from a maintainer, or a comment whose first line is \`/release-claude-live ${cm_head:0:12}\`"
	while IFS= read -r cm_path; do
		[ -n "${cm_path}" ] || continue
		cm_lines+="- \`.claude/${cm_path}\` (template: \`workflow-templates/.claude/${cm_path}\`)"$'\n'
		cm_count=$((cm_count + 1))
	done <<< "${CLAUDE_LIVE_COPY_HOLD_PATHS}"
	if [[ "${CLAUDE_LIVE_COPY_HOLD_OMITTED:-0}" =~ ^[1-9][0-9]*$ ]]; then
		cm_lines+="- and ${CLAUDE_LIVE_COPY_HOLD_OMITTED} more mirrored live copies not listed here (see the \`AI-Claude-Live-Mirror:\` lines in this PR's commit messages)"$'\n'
	fi
	if [ "${cm_outcome}" = "applied" ]; then
	cm_body="**\`.claude\` live copies written by the review loop: merge held for a person**

The review loop wrote these \`.claude/\` live copies on head \`${cm_head:0:12}\`: a copy of the reviewed template, or an editor edit to a live copy that differs from its template on purpose (listed in \`.github/ai/claude_template_divergence.json\`). Live \`.claude/\` hooks and settings run in every session, so a person must approve or release this head before it merges. The merge lease is not granted and \`ai:needs-human\` is set until then:

${cm_lines}
To release this head: ${cm_release}. A new push needs a new release. Once released, the poller removes \`ai:needs-human\` and the merge path resumes on its own. Repo variable \`REVIEW_CLAUDE_TWIN_MIRROR_ENABLED=false\` stops the review loop from mirroring.

<!-- ai:claude-live-copy-mirror-hold:v1 pr=${cm_pr} head=${cm_head} -->
<!-- ai:claude-live-copy-premerge-hold:v1 pr=${cm_pr} head=${cm_head} -->"
	if ! gh_retry gh api "repos/${cm_repo}/issues/${cm_pr}/comments" -f body="${cm_body}" >/dev/null 2>&1; then
		echo "::warning::CLAUDE_LIVE_COPY_PREMERGE_HOLD pr=${cm_pr} head=${cm_head:0:12} mode=apply outcome=apply_failed reason=comment_failed (the PR stays off the merge lease; the next tick retries)"
		return 1
	fi
	if ! printf ',%s,' "${cm_labels}" | grep -Fq ',ai:needs-human,'; then
		declare -F ensure_label_exists >/dev/null 2>&1 && { ensure_label_exists "ai:needs-human" "${cm_repo}" >/dev/null 2>&1 || true; }
		gh_retry gh issue edit "${cm_pr}" --repo "${cm_repo}" --add-label "ai:needs-human" >/dev/null 2>&1 \
			|| echo "::warning::CLAUDE_LIVE_COPY_PREMERGE_HOLD pr=${cm_pr} outcome=label_failed (the PR stays off the merge lease)"
	fi
	fi
	cm_lib_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)"
	cm_step_script="${cm_lib_dir}/operator_step_issue.py"
	if [ -f "${cm_step_script}" ] && [ ! -L "${cm_step_script}" ] && cm_steps_file="$(mktemp "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/claude-live-copy-steps.XXXXXX" 2>/dev/null)"; then
		jq -n --arg pr "${cm_pr}" --arg release "${cm_release}" \
			'[{title: ("Release the .claude live-copy mirror on PR #" + $pr),
				instructions: ("Review the `.claude/` live copies the review loop mirrored on PR #" + $pr + ", then release this head: " + $release + ".")}]' \
			> "${cm_steps_file}" 2>/dev/null
		if ! PYTHONDONTWRITEBYTECODE=1 timeout 120 python3 "${cm_step_script}" upsert --repo "${cm_repo}" --key "claude-live-copy-pr-${cm_pr}" \
			--source "PR #${cm_pr}: .claude live copies mirrored by the review loop" --steps-file "${cm_steps_file}" >/dev/null 2>&1; then
			echo "::warning::CLAUDE_LIVE_COPY_PREMERGE_HOLD pr=${cm_pr} outcome=operator_step_failed (the hold comment on the PR carries the same steps)"
		fi
		rm -f -- "${cm_steps_file}"
	else
		echo "::warning::CLAUDE_LIVE_COPY_PREMERGE_HOLD pr=${cm_pr} outcome=operator_step_failed reason=steps_unavailable (the hold comment on the PR carries the same steps)"
	fi
	echo "CLAUDE_LIVE_COPY_PREMERGE_HOLD pr=${cm_pr} head=${cm_head:0:12} mode=apply paths=${cm_count} outcome=${cm_outcome} reason=${cm_reason} mirror=true" >&2
	return 0
}

_claude_live_copy_premerge_hold()
{
	local ch_mode="${1:-check}" ch_pr="${2:-}" ch_head="${3:-}" ch_base="${4:-}"
	local ch_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" ch_key ch_paths ch_pull ch_rc=0 ch_count=0
	local ch_head_ref="" ch_head_repo="" ch_auto_merge="false" ch_labels="" ch_cached ch_checked_at
	# Issue #11344: the comments read for a mirror release, reused by the
	# apply path in this same call (dynamic scope) instead of a second read.
	local ch_mirror_comments=""
	CLAUDE_LIVE_COPY_HOLD_MIRROR="false"
	CLAUDE_LIVE_COPY_HOLD_OUTCOME=""
	CLAUDE_LIVE_COPY_HOLD_REASON=""
	CLAUDE_LIVE_COPY_HOLD_PATHS=""
	CLAUDE_LIVE_COPY_HOLD_INHERITED=0
	CLAUDE_LIVE_COPY_HOLD_OMITTED=0
	CLAUDE_LIVE_COPY_HOLD_PROBE_STAGE=""
	CLAUDE_LIVE_COPY_HOLD_PROBE_RC=""
	CLAUDE_LIVE_COPY_HOLD_PROBE_ERR=""
	CLAUDE_LIVE_COPY_HOLD_BASE="${ch_base}"
	[ "${ch_mode}" = "apply" ] || ch_mode="check"
	if ! _claude_live_copy_hold_enabled; then
		CLAUDE_LIVE_COPY_HOLD_OUTCOME="disabled"
		CLAUDE_LIVE_COPY_HOLD_REASON="switch_off"
		_claude_live_copy_hold_log "${ch_pr:-?}" "${ch_head:-?}" "${ch_mode}" 0 0 disabled switch_off
		return 0
	fi
	if ! [[ "${ch_pr}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${ch_head}" =~ ^[0-9a-f]{40}$ ]]; then
		CLAUDE_LIVE_COPY_HOLD_OUTCOME="unknown"
		CLAUDE_LIVE_COPY_HOLD_REASON="invalid_input"
		_claude_live_copy_hold_log "${ch_pr:-?}" "${ch_head:-?}" "${ch_mode}" 0 0 unknown invalid_input
		return 2
	fi
	# Only the repository whose post-merge sync (sync-claude-live-copies.yml,
	# not shipped to consumers) holds the copy-back can go red this way, so
	# every other repository is exempt before any API read (§14).
	# CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY (default
	# shubhodeep1/coding-workflows; `*` = every repository) names it.
	if [ "${CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY:-shubhodeep1/coding-workflows}" != "*" ] \
		&& [ "$(printf '%s' "${CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY:-shubhodeep1/coding-workflows}" | tr '[:upper:]' '[:lower:]')" != "$(printf '%s' "${ch_repo}" | tr '[:upper:]' '[:lower:]')" ]; then
		CLAUDE_LIVE_COPY_HOLD_OUTCOME="exempt"
		CLAUDE_LIVE_COPY_HOLD_REASON="not_sync_repository"
		_claude_live_copy_hold_log "${ch_pr:-?}" "${ch_head:-?}" "${ch_mode}" 0 0 exempt not_sync_repository
		return 0
	fi
	ch_key="${ch_pr}:${ch_head}"
	if [ -n "${_CLAUDE_LIVE_COPY_HOLD_CACHE[${ch_key}]+set}" ]; then
		ch_cached="${_CLAUDE_LIVE_COPY_HOLD_CACHE[${ch_key}]}"
		ch_rc="$(jq -r '.rc' <<< "${ch_cached}")"
		CLAUDE_LIVE_COPY_HOLD_OUTCOME="$(jq -r '.outcome' <<< "${ch_cached}")"
		CLAUDE_LIVE_COPY_HOLD_REASON="$(jq -r '.reason' <<< "${ch_cached}")"
		CLAUDE_LIVE_COPY_HOLD_PATHS="$(jq -r '.paths' <<< "${ch_cached}")"
		CLAUDE_LIVE_COPY_HOLD_INHERITED="$(jq -r '.inherited' <<< "${ch_cached}")"
		CLAUDE_LIVE_COPY_HOLD_OMITTED="$(jq -r '.omitted // "0"' <<< "${ch_cached}")"
		CLAUDE_LIVE_COPY_HOLD_MIRROR="$(jq -r '.mirror // "false"' <<< "${ch_cached}")"
		ch_auto_merge="$(jq -r '.auto_merge' <<< "${ch_cached}")"
		ch_labels="$(jq -r '.labels' <<< "${ch_cached}")"
		# Issue #12257: the PR base the evaluation used (auto_check release).
		ch_base="$(jq -r '.base // ""' <<< "${ch_cached}")"
		[ -n "${ch_base}" ] || ch_base="${4:-}"
		CLAUDE_LIVE_COPY_HOLD_BASE="${ch_base}"
		# Issue #11344: the git verdict stays cached, but a person may release a
		# held mirror head later in a long-lived process, so its release is
		# read again (at most every 300 seconds per pr:head).
		ch_checked_at="$(jq -r '.checked_at // "0"' <<< "${ch_cached}")"
		[[ "${ch_checked_at}" =~ ^[0-9]+$ ]] || ch_checked_at=0
		if [ "${CLAUDE_LIVE_COPY_HOLD_MIRROR}" = "true" ] && [ "${ch_rc}" != "0" ] && [ $(( $(date +%s) - ch_checked_at )) -ge 300 ]; then
			CLAUDE_LIVE_COPY_HOLD_OUTCOME="held"
			CLAUDE_LIVE_COPY_HOLD_REASON="review_mirror_commit"
			ch_rc=0
			_claude_live_copy_mirror_release "${ch_pr}" "${ch_head}" "${ch_base}" || ch_rc=$?
			_CLAUDE_LIVE_COPY_HOLD_CACHE[${ch_key}]="$(jq -c --arg rc "${ch_rc}" --arg outcome "${CLAUDE_LIVE_COPY_HOLD_OUTCOME}" \
				--arg reason "${CLAUDE_LIVE_COPY_HOLD_REASON}" --arg checked_at "$(date +%s)" \
				'.rc = $rc | .outcome = $outcome | .reason = $reason | .checked_at = $checked_at' <<< "${ch_cached}")"
		fi
	else
		if ! _claude_live_copy_hold_pr_paths "${ch_pr}" || [ "${_CLAUDE_LIVE_COPY_HOLD_PR_PATHS}" = "*" ]; then
			# The file list is the lease's own read, which fails open
			# (pr_files_failed; a `*` list of unreadable names is a shared-path
			# wait there): without it the hold cannot tell a template PR from
			# any other, and failing closed would hold every PR (consumer
			# repositories included) on one API error. The post-merge sync and
			# the next call still check it. Not cached, so the next call retries.
			ch_rc=0
			CLAUDE_LIVE_COPY_HOLD_OUTCOME="skipped"
			CLAUDE_LIVE_COPY_HOLD_REASON="paths_unavailable"
			[ "${_CLAUDE_LIVE_COPY_HOLD_PR_PATHS}" = "*" ] && CLAUDE_LIVE_COPY_HOLD_REASON="paths_unreadable"
			_claude_live_copy_hold_log "${ch_pr}" "${ch_head}" "${ch_mode}" 0 0 skipped "${CLAUDE_LIVE_COPY_HOLD_REASON}"
			return 0
		elif ch_paths="${_CLAUDE_LIVE_COPY_HOLD_PR_PATHS}" && ! grep -Eq '^(workflow-templates/)?\.claude/' <<< "${ch_paths}"; then
			# Consumer repositories (no template tree) always stop here.
			# Issue #11344: a PR that changes only live `.claude/` paths reaches
			# the helper, which holds it on review-mirror trailers.
			ch_rc=0
			CLAUDE_LIVE_COPY_HOLD_OUTCOME="clear"
			CLAUDE_LIVE_COPY_HOLD_REASON="no_template_change"
		elif ! ch_pull="$(gh_retry _safe_gh_jq "repos/${ch_repo}/pulls/${ch_pr}" 2>/dev/null)" \
			|| ! ch_pull="$(jq -c 'if type == "object" then {state: (.state // ""), head: (.head.sha // ""), ref: (.head.ref // ""),
				head_repo: (.head.repo.full_name // ""), base: (.base.ref // ""), auto_merge: (.auto_merge != null),
				user_login: (.user.login // ""), user_type: (.user.type // ""), author_association: (.author_association // ""),
				title: (.title // "" | if type == "string" then . else "" end),
				labels: ([.labels[]? | if type == "object" then (.name // "") else . end] | join(","))} else error("not an object") end' <<< "${ch_pull}" 2>/dev/null)"; then
			ch_rc=2
			CLAUDE_LIVE_COPY_HOLD_OUTCOME="unknown"
			CLAUDE_LIVE_COPY_HOLD_REASON="pull_unavailable"
		elif [ "$(jq -r '.state' <<< "${ch_pull}")" != "open" ]; then
			ch_rc=2
			CLAUDE_LIVE_COPY_HOLD_OUTCOME="unknown"
			CLAUDE_LIVE_COPY_HOLD_REASON="pull_not_open"
		elif [ "$(jq -r '.head' <<< "${ch_pull}")" != "${ch_head}" ]; then
			ch_rc=2
			CLAUDE_LIVE_COPY_HOLD_OUTCOME="unknown"
			CLAUDE_LIVE_COPY_HOLD_REASON="head_moved"
		else
			ch_head_ref="$(jq -r '.ref' <<< "${ch_pull}")"
			ch_head_repo="$(jq -r '.head_repo' <<< "${ch_pull}")"
			ch_auto_merge="$(jq -r '.auto_merge' <<< "${ch_pull}")"
			ch_labels="$(jq -r '.labels' <<< "${ch_pull}")"
			# The PR's own base wins over the caller's (a retargeted PR).
			ch_base="$(jq -r '.base' <<< "${ch_pull}")"
			CLAUDE_LIVE_COPY_HOLD_BASE="${ch_base}"
			_claude_live_copy_hold_eval "${ch_pr}" "${ch_head}" "${ch_base}" "${ch_head_ref}" "${ch_head_repo}" \
				"$(jq -r '.user_login' <<< "${ch_pull}")" "$(jq -r '.user_type' <<< "${ch_pull}")" "$(jq -r '.author_association' <<< "${ch_pull}")" \
				"$(jq -r '.title' <<< "${ch_pull}")" || ch_rc=$?
			[ "${ch_rc}" -eq 2 ] && CLAUDE_LIVE_COPY_HOLD_OUTCOME="unknown"
			if [ "${ch_rc}" -eq 1 ] && [ "${CLAUDE_LIVE_COPY_HOLD_MIRROR}" = "true" ]; then
				ch_rc=0
				_claude_live_copy_mirror_release "${ch_pr}" "${ch_head}" "${ch_base}" || ch_rc=$?
			fi
		fi
		_CLAUDE_LIVE_COPY_HOLD_CACHE[${ch_key}]="$(jq -cn --arg rc "${ch_rc}" --arg outcome "${CLAUDE_LIVE_COPY_HOLD_OUTCOME}" \
			--arg reason "${CLAUDE_LIVE_COPY_HOLD_REASON}" --arg paths "${CLAUDE_LIVE_COPY_HOLD_PATHS}" \
			--arg inherited "${CLAUDE_LIVE_COPY_HOLD_INHERITED}" --arg auto_merge "${ch_auto_merge}" --arg labels "${ch_labels}" \
			--arg omitted "${CLAUDE_LIVE_COPY_HOLD_OMITTED}" --arg mirror "${CLAUDE_LIVE_COPY_HOLD_MIRROR}" --arg checked_at "$(date +%s)" \
			--arg base "${ch_base}" \
			'{rc: $rc, outcome: $outcome, reason: $reason, paths: $paths, inherited: $inherited, auto_merge: $auto_merge, labels: $labels, omitted: $omitted, mirror: $mirror, checked_at: $checked_at, base: $base}')"
	fi
	# Issue #11344: an unreadable review-mirror trailer keeps the PR off the
	# merge lease (unknown) without a latch, so say why where a person sees it.
	if [ "${ch_rc}" = "2" ] && [[ "${CLAUDE_LIVE_COPY_HOLD_REASON}" =~ ^mirror_trailer(_invalid|s_truncated)$ ]]; then
		echo "::warning::CLAUDE_LIVE_COPY_PREMERGE_HOLD pr=${ch_pr} head=${ch_head:0:12} reason=${CLAUDE_LIVE_COPY_HOLD_REASON}: a commit message line starting with AI-Claude-Live-Mirror: does not name a valid .claude/<path>; the PR stays off the merge lease until that commit is reworded or dropped" >&2
	fi
	[ -n "${CLAUDE_LIVE_COPY_HOLD_PATHS}" ] && ch_count="$(printf '%s\n' "${CLAUDE_LIVE_COPY_HOLD_PATHS}" | grep -c .)"
	# paths= counts every held path, including those left out of the list.
	[[ "${CLAUDE_LIVE_COPY_HOLD_OMITTED}" =~ ^[0-9]+$ ]] && ch_count=$((ch_count + CLAUDE_LIVE_COPY_HOLD_OMITTED))
	_claude_live_copy_hold_log "${ch_pr}" "${ch_head}" "${ch_mode}" "${ch_count}" "${CLAUDE_LIVE_COPY_HOLD_INHERITED}" \
		"${CLAUDE_LIVE_COPY_HOLD_OUTCOME}" "${CLAUDE_LIVE_COPY_HOLD_REASON}"
	# Issue #10888: a probe_init_failed names its failing stage (err= last:
	# it may hold spaces). Set only by a fresh eval, so once per pr:head.
	if [ -n "${CLAUDE_LIVE_COPY_HOLD_PROBE_STAGE}" ]; then
		echo "CLAUDE_LIVE_COPY_PREMERGE_HOLD_PROBE pr=${ch_pr} stage=${CLAUDE_LIVE_COPY_HOLD_PROBE_STAGE} rc=${CLAUDE_LIVE_COPY_HOLD_PROBE_RC:-?} err=${CLAUDE_LIVE_COPY_HOLD_PROBE_ERR}" >&2
	fi
	if [ "${ch_rc}" = "1" ] && [ "${ch_mode}" = "apply" ] && [ -z "${_CLAUDE_LIVE_COPY_HOLD_APPLIED[${ch_key}]+set}" ]; then
		if _claude_live_copy_premerge_hold_apply "${ch_pr}" "${ch_head}" "${ch_auto_merge}" "${ch_labels}"; then
			_CLAUDE_LIVE_COPY_HOLD_APPLIED[${ch_key}]=1
		fi
	fi
	return "${ch_rc}"
}

# --- Merge-mode soft probe: holder's current head and base drift (#10664) ---
#
# On 2026-12-04 holder #10631 waited holder_shares_paths on #10252 for 49
# minutes although they shared only README.md (soft): the probe merged
# #10631's head with #10252's row head from acquisition, whose older base
# made merge-tree combine three hard paths that `main` had changed since
# and only #10252 edits. These helpers make the soft probe use the holder's
# current head and drop such base-drift paths. No REST or GraphQL call:
# each holder costs at most one git fetch of refs/pull/<n>/head per process,
# each base one fetch of its tip, both through _pr_mt_git_fetch (token as an
# extraheader, never argv). Scratch refs live under refs/merge-lease-probe/
# only for the call and are deleted after reading.

# Fetch depth rule of _pr_merge_tree_probe: --depth=200 in the private
# probe repository or an already-shallow checkout, else full.
_merge_lease_probe_depth_args()
{
	_MERGE_LEASE_PROBE_DEPTH_ARGS=()
	if [ -n "${_PR_PROBE_GIT_DIR}" ] || [ "$(git rev-parse --is-shallow-repository 2>/dev/null || true)" = "true" ]; then
		_MERGE_LEASE_PROBE_DEPTH_ARGS=(--depth=200)
	fi
}

# `_merge_lease_probe_fetch_ref <src_ref> <scratch_ref>`: fetch one ref from
# origin into a scratch ref, print nothing, set _MERGE_LEASE_PROBE_FETCHED_SHA
# to its commit (40-hex) or empty, and delete the scratch ref.
_merge_lease_probe_fetch_ref()
{
	local probe_src="$1" probe_dst="$2" probe_got=""
	_MERGE_LEASE_PROBE_FETCHED_SHA=""
	_merge_lease_probe_depth_args
	if _pr_mt_git_fetch 120 --no-tags --quiet --no-write-fetch-head \
		${_MERGE_LEASE_PROBE_DEPTH_ARGS[@]+"${_MERGE_LEASE_PROBE_DEPTH_ARGS[@]}"} \
		origin "+${probe_src}:${probe_dst}" >/dev/null 2>&1; then
		probe_got="$(_pr_mt_git rev-parse --verify --quiet "${probe_dst}^{commit}" 2>/dev/null || true)"
	fi
	_pr_mt_git update-ref -d "${probe_dst}" >/dev/null 2>&1 || true
	[[ "${probe_got}" =~ ^[0-9a-f]{40}$ ]] && _MERGE_LEASE_PROBE_FETCHED_SHA="${probe_got}"
	return 0
}

# `_merge_lease_holder_current_head <holder_pr> <row_head>`: sets
# _MERGE_LEASE_HOLDER_HEAD_RESULT to the holder's current PR head
# (refs/pull/<n>/head), or to <row_head> when the number is not a positive
# integer, no probe can run, or the fetch fails, times out or gives no
# 40-hex commit (fail open: today's row-head behaviour). Cached per holder
# and row head per process, failures included, so a refreshed lease row
# head starts a new fetch. A global, not stdout: a command
# substitution would lose the cache and the probe repository.
declare -gA _MERGE_LEASE_HOLDER_HEAD_CACHE=()
_MERGE_LEASE_HOLDER_HEAD_RESULT=""
_merge_lease_holder_current_head()
{
	local head_pr="${1:-}" head_row="${2:-}" head_cached head_key
	_MERGE_LEASE_HOLDER_HEAD_RESULT="${head_row}"
	[[ "${head_pr}" =~ ^[1-9][0-9]*$ ]] || return 0
	head_key="${head_pr}:${head_row}"
	head_cached="${_MERGE_LEASE_HOLDER_HEAD_CACHE[${head_key}]:-}"
	if [ -z "${head_cached}" ]; then
		_pr_merge_tree_probe_ready || return 0
		_merge_lease_probe_fetch_ref "refs/pull/${head_pr}/head" "refs/merge-lease-probe/holder-${head_pr}"
		head_cached="${_MERGE_LEASE_PROBE_FETCHED_SHA:-failed}"
		_MERGE_LEASE_HOLDER_HEAD_CACHE[${head_key}]="${head_cached}"
	fi
	[[ "${head_cached}" =~ ^[0-9a-f]{40}$ ]] && _MERGE_LEASE_HOLDER_HEAD_RESULT="${head_cached}"
	return 0
}

# `_merge_lease_base_tip <base>`: sets _MERGE_LEASE_BASE_TIP_RESULT to the
# base branch tip fetched from origin, or empty (the drift filter then
# cannot decide and drops nothing: fail closed). Cached per base per process.
declare -gA _MERGE_LEASE_BASE_TIP_CACHE=()
_MERGE_LEASE_BASE_TIP_RESULT=""
_merge_lease_base_tip()
{
	local tip_base="${1:-}" tip_cached
	_MERGE_LEASE_BASE_TIP_RESULT=""
	[ -n "${tip_base}" ] && [[ "${tip_base}" != -* ]] || return 0
	_merge_lease_valid_base "${tip_base}" || return 0
	git check-ref-format "refs/heads/${tip_base}" >/dev/null 2>&1 || return 0
	tip_cached="${_MERGE_LEASE_BASE_TIP_CACHE[${tip_base}]:-}"
	if [ -z "${tip_cached}" ]; then
		_pr_merge_tree_probe_ready || return 0
		_merge_lease_probe_fetch_ref "refs/heads/${tip_base}" "refs/merge-lease-probe/base/${tip_base}"
		tip_cached="${_MERGE_LEASE_PROBE_FETCHED_SHA:-failed}"
		_MERGE_LEASE_BASE_TIP_CACHE[${tip_base}]="${tip_cached}"
	fi
	[[ "${tip_cached}" =~ ^[0-9a-f]{40}$ ]] && _MERGE_LEASE_BASE_TIP_RESULT="${tip_cached}"
	return 0
}

# `_merge_lease_drift_filter <base_sha> <holder_sha> <own_paths>`: run right
# after _pr_soft_merge_tree_probe left `unknown` with hard combined paths.
# A clean merge of <base_sha> with <holder_sha> that combines the same path
# shows the combination comes from base drift, not from the caller's PR:
# such a path is dropped unless <own_paths> (the caller's live file list)
# lists it and its merged blob in the own-versus-holder tree equals its
# merged blob in the base-versus-holder tree. A path only the own-versus-
# holder merge combines (the rename guard) is never dropped; nor is one
# whose blobs differ, because the caller's change also reached it (for
# example a soft path the holder renamed to a hard path that `main` and the
# caller both edited). When nothing is left the result becomes `none`. The
# base probe failing, conflicting, or a diff-tree or blob read failing
# drops nothing. Adds the dropped count to MERGE_LEASE_SOFT_DRIFT only when
# the result becomes `none`, so the log counts only drops that decided the
# outcome. Always returns 0.
MERGE_LEASE_SOFT_DRIFT=0
_merge_lease_drift_filter()
{
	local drift_base="$1" drift_holder="$2" drift_own="$3"
	local drift_saved_result="${_PR_PROBE_RESULT}" drift_saved_paths="${_PR_PROBE_PATHS}"
	local drift_saved_tree="${_PR_PROBE_TREE}" drift_saved_hard="${_PR_PROBE_HARD_COMBINED}"
	local drift_from_base="" drift_from_holder="" drift_set="" drift_p drift_kept="" drift_dropped=0 drift_ok=0
	local drift_base_tree="" drift_own_blob drift_base_blob
	_pr_merge_tree_probe "${drift_base}" "${drift_holder}"
	if [ "${_PR_PROBE_RESULT}" = "none" ] && [[ "${_PR_PROBE_TREE}" =~ ^[0-9a-f]{40}$ ]] \
		&& drift_from_base="$(_pr_mt_git diff-tree -r --no-renames --name-only "${drift_base}" "${_PR_PROBE_TREE}" 2>/dev/null)" \
		&& drift_from_holder="$(_pr_mt_git diff-tree -r --no-renames --name-only "${drift_holder}" "${_PR_PROBE_TREE}" 2>/dev/null)"; then
		drift_ok=1
		drift_base_tree="${_PR_PROBE_TREE}"
		if [ -n "${drift_from_base}" ] && [ -n "${drift_from_holder}" ]; then
			drift_set="$(grep -Fx -f <(printf '%s\n' "${drift_from_base}") <(printf '%s\n' "${drift_from_holder}") | sort -u || true)"
		fi
	fi
	_PR_PROBE_RESULT="${drift_saved_result}"
	_PR_PROBE_PATHS="${drift_saved_paths}"
	_PR_PROBE_TREE="${drift_saved_tree}"
	_PR_PROBE_HARD_COMBINED="${drift_saved_hard}"
	[ "${drift_ok}" = 1 ] && [ -n "${drift_set}" ] || return 0
	while IFS= read -r drift_p; do
		[ -n "${drift_p}" ] || continue
		if grep -Fxq -e "${drift_p}" <<<"${drift_set}" \
			&& ! grep -Fxq -e "${drift_p}" <<<"${drift_own}"; then
			drift_own_blob="$(_pr_mt_git rev-parse -q --verify "${drift_saved_tree}:${drift_p}" 2>/dev/null || true)"
			drift_base_blob="$(_pr_mt_git rev-parse -q --verify "${drift_base_tree}:${drift_p}" 2>/dev/null || true)"
			if [[ "${drift_own_blob}" =~ ^[0-9a-f]{40}$ ]] && [ "${drift_own_blob}" = "${drift_base_blob}" ]; then
				drift_dropped=$((drift_dropped + 1))
				continue
			fi
		fi
		drift_kept+="${drift_p}"$'\n'
	done <<< "${drift_saved_hard}"
	_PR_PROBE_HARD_COMBINED="${drift_kept%$'\n'}"
	[ -z "${_PR_PROBE_HARD_COMBINED}" ] || return 0
	_PR_PROBE_RESULT="none"
	[[ "${MERGE_LEASE_SOFT_DRIFT:-0}" =~ ^[0-9]+$ ]] || MERGE_LEASE_SOFT_DRIFT=0
	MERGE_LEASE_SOFT_DRIFT=$(( ${MERGE_LEASE_SOFT_DRIFT:-0} + drift_dropped ))
	return 0
}

# 0 when the two newline lists share a path (`*` shares every path).
# Optional <own_head> <holder_head> (Phase 4, Refs #9781): when every shared
# path is in the soft class (MERGE_LEASE_SOFT_PATHS) and both heads are full
# SHAs, a merge-tree probe of the two heads decides; only a clean merge
# returns 1, and sets MERGE_LEASE_SOFT_SHARED to the shared soft paths
# (comma-separated). Any shared hard path, or a probe that cannot decide
# (including a clean merge that combines content in a non-soft path, see
# _pr_soft_merge_tree_probe), returns 0. With two arguments, or the class off, the check is as before.
# Optional <holder_pr> <base> (issue #10664; the merge-mode lease call sites
# only): argument 2 must then be the caller's own live file list. Only where
# the soft probe runs, the probe uses the holder's current PR head
# (_merge_lease_holder_current_head; the row head when it cannot be read),
# and hard paths the probe combines only because <base> moved past the
# holder's base are dropped (_merge_lease_drift_filter). With four
# arguments the check is as before and fetches nothing.
_merge_lease_paths_intersect()
{
	local lease_left="$1" lease_right="$2"
	local lease_own_head="${3:-}" lease_holder_head="${4:-}" lease_shared="" lease_soft_entries=""
	local lease_holder_pr="${5:-}" lease_drift_base="${6:-}" lease_drift_on=0
	[ "$#" -ge 6 ] && lease_drift_on=1
	[ "${lease_left}" = "*" ] && return 0
	[ "${lease_right}" = "*" ] && return 0
	[ -n "${lease_left}" ] && [ -n "${lease_right}" ] || return 1
	if [ "$#" -ge 4 ]; then
		lease_soft_entries="$(_merge_lease_soft_entries 2>/dev/null)"
		# Same once-per-process warning as _merge_lease_split_soft.
		if [ -z "${_MERGE_LEASE_SOFT_WARNED:-}" ]; then
			_MERGE_LEASE_SOFT_WARNED=1
			_merge_lease_soft_entries >/dev/null
		fi
	fi
	if [ -z "${lease_soft_entries}" ]; then
		grep -Fxq -f <(printf '%s\n' "${lease_left}" | sed '/^$/d') <(printf '%s\n' "${lease_right}" | sed '/^$/d')
		return
	fi
	lease_shared="$(grep -Fx -f <(printf '%s\n' "${lease_left}" | sed '/^$/d') <(printf '%s\n' "${lease_right}" | sed '/^$/d') | sort -u)"
	[ -n "${lease_shared}" ] || return 1
	_merge_lease_split_soft "${lease_shared}"
	[ -z "${_MERGE_LEASE_HARD_LIST}" ] || return 0
	[[ "${lease_own_head}" =~ ^[0-9a-f]{40}$ && "${lease_holder_head}" =~ ^[0-9a-f]{40}$ ]] || return 0
	if [ "${lease_drift_on}" = 1 ]; then
		_merge_lease_holder_current_head "${lease_holder_pr}" "${lease_holder_head}"
		lease_holder_head="${_MERGE_LEASE_HOLDER_HEAD_RESULT}"
	fi
	_pr_soft_merge_tree_probe "${lease_own_head}" "${lease_holder_head}"
	if [ "${lease_drift_on}" = 1 ] && [ "${_PR_PROBE_RESULT}" = "unknown" ] && [ -n "${_PR_PROBE_HARD_COMBINED}" ] \
		&& [[ "${_PR_PROBE_TREE}" =~ ^[0-9a-f]{40}$ ]]; then
		_merge_lease_base_tip "${lease_drift_base}"
		if [[ "${_MERGE_LEASE_BASE_TIP_RESULT}" =~ ^[0-9a-f]{40}$ ]]; then
			_merge_lease_drift_filter "${_MERGE_LEASE_BASE_TIP_RESULT}" "${lease_holder_head}" "${lease_right}"
		fi
	fi
	if [ "${_PR_PROBE_RESULT}" = "none" ]; then
		MERGE_LEASE_SOFT_SHARED="$(printf '%s' "${_MERGE_LEASE_SOFT_LIST}" | paste -sd, -)"
		return 1
	fi
	return 0
}

# Order key for queue position: "0" for a PR carrying a priority label, "1"
# otherwise, then the zero-padded PR number. Lower sorts first.
# Optional <head_ref> (Phase 3, Refs #9781): a ref starting with an entry of
# MERGE_LEASE_PRIORITY_HEAD_PREFIXES (default auto/forward-merge-stable-;
# comma-separated literal prefixes, no globs; empty, none or off turns it
# off) also gives "0". The caller passes the ref only for a same-repository
# head. Without it, or with an empty ref, the key is as before.
# Optional <linked_priority> (issue #10048): only the literal `1` gives "0";
# the merge train passes it for a PR whose linked issue it verified as
# priority (_mt_pr_is_priority). Absent or any other value: the key is as
# before.
_merge_lease_order_key()
{
	local lease_pr="$1" lease_labels="$2" lease_prio_raw lease_label lease_prio=1
	local lease_head_ref="${3:-}" lease_head_prefix
	lease_prio_raw="${MERGE_TRAIN_PRIORITY_LABELS-ai:workflow-heal,ai:security,ai:priority}"
	case "$(printf '%s' "${lease_prio_raw}" | tr '[:upper:]' '[:lower:]')" in
		""|none|off) lease_prio_raw="" ;;
	esac
	while IFS= read -r lease_label; do
		[ -n "${lease_label}" ] || continue
		if printf ',%s,' "${lease_prio_raw}" | grep -Fq ",${lease_label},"; then
			lease_prio=0
			break
		fi
	done < <(printf '%s\n' "${lease_labels}" | tr ',' '\n')
	if [ "${lease_prio}" = 1 ] && [ -n "${lease_head_ref}" ]; then
		while IFS= read -r lease_head_prefix; do
			[ -n "${lease_head_prefix}" ] || continue
			# Quoted pattern: the prefix is literal, `*`, `?` and `[` never glob.
			if [[ "${lease_head_ref}" == "${lease_head_prefix}"* ]]; then
				lease_prio=0
				break
			fi
		done < <(_merge_lease_priority_head_prefixes)
	fi
	[ "${4:-}" = "1" ] && lease_prio=0
	printf '%s%012d' "${lease_prio}" "${lease_pr}"
}

# _merge_lease_priority_head_prefixes: prints the priority head-branch
# prefixes, one per line, trimmed, empty entries dropped. The one source for
# _merge_lease_order_key (lease queue) and _pr_priority_lane_settings (review
# sweep and final-CI priority lane, issue #11108), so the two cannot drift.
# Env: MERGE_LEASE_PRIORITY_HEAD_PREFIXES (default auto/forward-merge-stable-;
# comma-separated literal prefixes; empty, none or off print nothing). No API
# call.
_merge_lease_priority_head_prefixes()
{
	local lease_head_prefixes_raw lease_head_prefix
	lease_head_prefixes_raw="${MERGE_LEASE_PRIORITY_HEAD_PREFIXES-auto/forward-merge-stable-}"
	case "$(printf '%s' "${lease_head_prefixes_raw}" | tr '[:upper:]' '[:lower:]')" in
		""|none|off) return 0 ;;
	esac
	while IFS= read -r lease_head_prefix; do
		lease_head_prefix="${lease_head_prefix#"${lease_head_prefix%%[![:space:]]*}"}"
		lease_head_prefix="${lease_head_prefix%"${lease_head_prefix##*[![:space:]]}"}"
		[ -n "${lease_head_prefix}" ] || continue
		printf '%s\n' "${lease_head_prefix}"
	done < <(printf '%s\n' "${lease_head_prefixes_raw}" | tr ',' '\n')
	return 0
}

# First waiter for <base> from a `pulls` listing (array of PR objects, the
# REST shape), or the given candidate PR when it orders before every waiter.
# Prints a PR number; empty when nobody waits and no candidate was given.
# Optional (Phase 2): <skips> (newline `pr:head`) passes over a row whose
# number and current head match an entry; <exclude_csv> passes over those
# numbers. Both apply to the candidate too. The head is `.head.sha` (REST
# listing) or `.head_sha` (merge-train listing).
# Phase 3 (Refs #9781): the head ref, `.head.ref` (REST listing, when
# `.head.repo.full_name` is this repository) or `.head` (merge-train listing,
# when `.head_repo` is this repository), feeds _merge_lease_order_key's
# forward-merge priority. A fork head or an unknown repository gives no ref,
# so no priority; it never blocks a PR.
# Phase 1 queue snapshot (Refs #9781): also sets MERGE_LEASE_QUEUE_LEN (the
# rows considered: waiters, plus the candidate, after the skip and exclude
# filters) and MERGE_LEASE_QUEUE_PRS (their numbers in queue order, comma-
# separated; empty when none). Callers that read the line through `$(...)`
# lose them; _merge_lease_queue_order prints the list instead.
# Optional <priority_csv> (issue #10048): comma-separated PR numbers whose
# linked issue the merge train verified as priority; each gets
# _merge_lease_order_key's <linked_priority> 1. A value that is not a list of
# positive numbers is ignored; empty gives exactly the order as before.
# Optional <hold_skip> (6th, issue #11342): only the literal `1` turns it on.
# Then every row other than the candidate whose labels match a configured
# hold label (_merge_lease_hold_labels, read once per call) is passed over
# before the skip, exclude and order-key logic, and does not count towards
# MERGE_LEASE_QUEUE_LEN / MERGE_LEASE_QUEUE_PRS. Each such row logs
# `MERGE_LEASE_QUEUE_HOLD_SKIP pr=<n> label=<configured label>` once per
# call on stderr (stdout is the returned PR number). Only the update-mode
# gates pass it (with revocation on): the tick passes hold-labelled waiters
# over itself (_merge_lease_pr_eligible, reason=hold_label, which also
# unlabels them), so the tick callers and _merge_lease_queue_order never do.
_merge_lease_queue_first()
{
	local lease_pulls_json="$1" lease_candidate="${2:-}" lease_label="${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}"
	local lease_skips="${3:-}" lease_exclude="${4:-}" lease_row_head lease_row_rest lease_row_ref
	local lease_linked_csv="${5:-}" lease_linked_flag
	local lease_hold_list="" lease_hold_hit="" lease_hold_logged=","
	if [ "${6:-}" = "1" ]; then
		lease_hold_list="$(_merge_lease_hold_labels)"
	fi
	[[ "${lease_linked_csv}" =~ ^[1-9][0-9]*(,[1-9][0-9]*)*$ ]] || lease_linked_csv=""
	local lease_row_repo
	lease_row_repo="$(printf '%s' "${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" | tr '[:upper:]' '[:lower:]')"
	local lease_best="" lease_best_key="" lease_row lease_num lease_labels lease_key lease_queue_keys=""
	MERGE_LEASE_QUEUE_LEN=0
	MERGE_LEASE_QUEUE_PRS=""
	while IFS= read -r lease_row; do
		[ -n "${lease_row}" ] || continue
		lease_num="${lease_row%%$'\t'*}"
		lease_row_rest="${lease_row#*$'\t'}"
		lease_row_head="${lease_row_rest%%$'\t'*}"
		lease_row_rest="${lease_row_rest#*$'\t'}"
		lease_row_ref="${lease_row_rest%%$'\t'*}"
		lease_labels="${lease_row_rest#*$'\t'}"
		[[ "${lease_num}" =~ ^[1-9][0-9]*$ ]] || continue
		if [ "${lease_num}" != "${lease_candidate}" ] && ! printf ',%s,' "${lease_labels}" | grep -Fq ",${lease_label},"; then
			continue
		fi
		# Issue #11342: a parked (hold-labelled) waiter never takes the lease,
		# so it must not rank ahead of the others in update mode.
		if [ -n "${lease_hold_list}" ] && [ "${lease_num}" != "${lease_candidate}" ] \
			&& lease_hold_hit="$(_merge_lease_hold_label_match "$(printf '%s' "${lease_labels}" | tr ',' '\n')" "${lease_hold_list}")"; then
			if [[ "${lease_hold_logged}" != *",${lease_num},"* ]]; then
				echo "MERGE_LEASE_QUEUE_HOLD_SKIP pr=${lease_num} label=${lease_hold_hit}" >&2
				lease_hold_logged+="${lease_num},"
			fi
			continue
		fi
		if [ -n "${lease_exclude}" ] && printf ',%s,' "${lease_exclude}" | grep -Fq ",${lease_num},"; then
			continue
		fi
		# An entry matches on its first two fields, so `pr:head` and
		# `pr:head:reason` (issue #9983) both apply. Both values are validated
		# (digits, 40 hex) before they go into the pattern.
		if [ -n "${lease_skips}" ] && [[ "${lease_row_head}" =~ ^[0-9a-f]{40}$ ]] \
			&& grep -Eq -- "^${lease_num}:${lease_row_head}(:|\$)" <<<"${lease_skips}"; then
			continue
		fi
		lease_linked_flag=""
		if [ -n "${lease_linked_csv}" ] && printf ',%s,' "${lease_linked_csv}" | grep -Fq ",${lease_num},"; then
			lease_linked_flag=1
		fi
		if [ -n "${lease_linked_flag}" ]; then
			lease_key="$(_merge_lease_order_key "${lease_num}" "${lease_labels}" "${lease_row_ref}" 1)"
		else
			lease_key="$(_merge_lease_order_key "${lease_num}" "${lease_labels}" "${lease_row_ref}")"
		fi
		lease_queue_keys+="${lease_key} ${lease_num}"$'\n'
		if [ -z "${lease_best_key}" ] || [[ "${lease_key}" < "${lease_best_key}" ]]; then
			lease_best_key="${lease_key}"
			lease_best="${lease_num}"
		fi
	done < <(jq -r --arg repo "${lease_row_repo}" '[ .[]? | if type == "array" then .[] else . end | select(type == "object" and (.draft // false) == false)
		| "\(.number)\t\(((if (.head | type) == "object" then .head.sha else .head_sha end) // "") | tostring)\t\((if $repo == "" then ""
			elif (.head | type) == "object" then (if ((.head.repo.full_name // "") | tostring | ascii_downcase) == $repo then (.head.ref // "") else "" end)
			elif (.head | type) == "string" then (if ((.head_repo // "") | tostring | ascii_downcase) == $repo then .head else "" end)
			else "" end) | tostring | gsub("[\t\n\r]"; ""))\t\([ (.labels // [])[] | if type == "object" then .name else . end ] | join(","))" ] | .[]' <<< "${lease_pulls_json}" 2>/dev/null)
	if [ -n "${lease_queue_keys}" ]; then
		# The order keys are fixed width (priority digit plus 12 digits), so a
		# plain sort gives queue order; duplicate numbers collapse.
		MERGE_LEASE_QUEUE_PRS="$(printf '%s' "${lease_queue_keys}" | sort -u | awk '!seen[$2]++ { print $2 }' | paste -sd, -)"
		MERGE_LEASE_QUEUE_LEN="$(printf '%s\n' "${MERGE_LEASE_QUEUE_PRS}" | tr ',' '\n' | grep -c .)"
	fi
	printf '%s' "${lease_best}"
}

# _merge_lease_queue_order <pulls> [<skips>] [<exclude_csv>] (Phase 1, Refs
# #9781): the labelled waiters of a `pulls` listing in queue order, comma-
# separated (empty when none), with the same skip and exclude filters as
# _merge_lease_queue_first. No API call; prints only digits and commas.
# Optional <priority_csv> (issue #10048) is forwarded to _merge_lease_queue_first.
_merge_lease_queue_order()
{
	_merge_lease_queue_first "${1:-}" "" "${2:-}" "${3:-}" "${4:-}" >/dev/null 2>&1 || true
	[[ "${MERGE_LEASE_QUEUE_PRS:-}" =~ ^[1-9][0-9]*(,[1-9][0-9]*)*$ ]] || return 0
	printf '%s' "${MERGE_LEASE_QUEUE_PRS}"
}

# ---------------------------------------------------------------------------
# Priority lane (issue #10048). An operator label (default `ai:priority`, any
# MERGE_TRAIN_PRIORITY_LABELS entry) on a PR's verified linked issue puts the
# PR first in the review sweep, the final-CI sweep and the merge-lease grant.
# While a priority PR's review, security-audit or final-CI run has waited in
# `queued` for PRIORITY_LANE_WAIT_MINUTES (wedged runs, the #9473 rule, never
# count), new review / final-CI dispatches and lease grants for other PRs are
# held back, each for at most PRIORITY_LANE_MAX_DEFER_MINUTES measured from
# when the hold started (the oldest qualifying queued priority run's
# created_at plus the wait; the PR's `updated_at` only when that start is
# unknown). Runs already queued or running are never cancelled.
# Known limit: no state persists between ticks, so the hold start is worked
# out again each tick from the runs queued at that moment. When the oldest
# priority run leaves the queue while a younger one still qualifies, a new
# hold starts and the cap counts from it. Each such restart extends a
# deferral by less than the time the previous priority run sat in the queue,
# so the total is bounded by the chain of priority runs queued back to back.
# None of these helpers makes an API call.
# Env: PRIORITY_LANE_ENABLED (default true; only true/1/yes/on turn it on, any
# other value restores the behaviour from before), PRIORITY_LANE_WAIT_MINUTES
# (default 15, 1-1440), PRIORITY_LANE_MAX_DEFER_MINUTES (default 120,
# 0-10080; 0 keeps the ordering and turns the hold off).
# Log: `PRIORITY_LANE pr=<n> outcome=first|deferred|released reason=<token>
# surface=<sweep|final_ci|lease>` on stdout.
# Lease holders (issue #11418): with PRIORITY_LANE_LEASE_HOLDERS_ENABLED on
# (default true; only true/1/yes/on turn it on, `false` restores the behaviour
# from before), the review sweep also treats the live merge-lease holders of
# the default branch as priority PRs for the pressure check: a holder's
# queued run starts the same hold, on the same wait and cap
# (_pr_priority_lane_lease_holders reads the lease record once per sweep
# tick). A holder passed to _pr_priority_lane_decide as `holder` is never
# deferred; while a hold is active it logs `outcome=exempt
# reason=lease_holder`. The lease-grant surface is unchanged.
# ---------------------------------------------------------------------------
_pr_priority_lane_enabled()
{
	case "$(printf '%s' "${PRIORITY_LANE_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" in
		true|1|yes|on) return 0 ;;
	esac
	return 1
}

# _pr_priority_lane_settings: sets PRIORITY_LANE_WAIT_S,
# PRIORITY_LANE_MAX_DEFER_S, PRIORITY_LANE_LABELS_JSON (the
# MERGE_TRAIN_PRIORITY_LABELS list parsed as scripts/review_merge_train.sh
# parses it; empty, none or off give []) and PRIORITY_LANE_HEAD_PREFIXES_JSON
# (issue #11108: the _merge_lease_priority_head_prefixes list as a JSON array;
# any failure gives [], i.e. no head-prefix priority). An invalid number warns
# on stderr (the value is not echoed) and uses the default.
_pr_priority_lane_settings()
{
	local pl_wait="${PRIORITY_LANE_WAIT_MINUTES:-15}" pl_cap="${PRIORITY_LANE_MAX_DEFER_MINUTES:-120}" pl_raw pl_json pl_head_json
	if ! [[ "${pl_wait}" =~ ^[0-9]{1,4}$ ]] || [ "$((10#${pl_wait}))" -lt 1 ] || [ "$((10#${pl_wait}))" -gt 1440 ]; then
		echo "::warning::PRIORITY_LANE_WAIT_MINUTES is not a whole number from 1 to 1440; using 15" >&2
		pl_wait=15
	fi
	if ! [[ "${pl_cap}" =~ ^[0-9]{1,5}$ ]] || [ "$((10#${pl_cap}))" -gt 10080 ]; then
		echo "::warning::PRIORITY_LANE_MAX_DEFER_MINUTES is not a whole number from 0 to 10080; using 120" >&2
		pl_cap=120
	fi
	PRIORITY_LANE_WAIT_S=$((10#${pl_wait} * 60))
	PRIORITY_LANE_MAX_DEFER_S=$((10#${pl_cap} * 60))
	pl_raw="${MERGE_TRAIN_PRIORITY_LABELS-ai:workflow-heal,ai:security,ai:priority}"
	case "$(printf '%s' "${pl_raw}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" in
		''|none|off) PRIORITY_LANE_LABELS_JSON='[]' ;;
		*)
			if pl_json="$(printf '%s' "${pl_raw}" | jq -Rsc 'split(",") | map(gsub("^\\s+|\\s+$"; "")) | map(select(length > 0)) | unique' 2>/dev/null)" \
				&& [[ "${pl_json}" == \[* ]]; then
				PRIORITY_LANE_LABELS_JSON="${pl_json}"
			else
				PRIORITY_LANE_LABELS_JSON='[]'
			fi
			;;
	esac
	if pl_head_json="$(_merge_lease_priority_head_prefixes | jq -Rsc 'split("\n") | map(select(length > 0))' 2>/dev/null)" \
		&& [[ "${pl_head_json}" == \[* ]]; then
		PRIORITY_LANE_HEAD_PREFIXES_JSON="${pl_head_json}"
	else
		PRIORITY_LANE_HEAD_PREFIXES_JSON='[]'
	fi
	return 0
}

# PR_PRIORITY_LANE_JQ_DEF (issue #10048): jq definitions.
#   pr_priority_lane_verified($prefix; $wanted) over
#     {head_ref, gh_head_ref, cross_repo, closing: [{number, labels: [name]}]}
#   gives true, false or null (unknown) by the rules of _mt_pr_is_priority in
#   scripts/review_merge_train.sh: head `$prefix<M>`, GitHub's headRefName
#   equal to it, not a cross-repository (fork) head, M among GitHub's
#   closingIssuesReferences, and issue M carrying a label from $wanted.
#   Issue #11757: the optional field pr_labels ([name] or null; GitHub's
#   labels on the PR itself, from the same GraphQL read) also gives true, for
#   any listed head, when it holds a label from $wanted, the head is not a
#   fork head (cross_repo false) and GitHub's headRefName equals the listed
#   head; with such a label a fork head gives false and an unknown cross_repo
#   or headRefName null, except that a `$prefix<M>` head then falls through
#   to the linked-issue rules (its result as before). A missing, null or
#   truncated pr_labels never removes priority: the rules above apply as
#   before. A PR title, body or branch name alone never gives priority.
#   pr_priority_lane_verified($prefix; $wanted; $head_prefixes) (issue
#   #11108) also gives true, with no closing issue, for a head that starts
#   with a non-empty string entry of $head_prefixes (literal startswith),
#   when it is not a fork head (cross_repo false) and GitHub's headRefName
#   equals it; a fork head gives false, an unknown cross_repo or headRefName
#   null. $head_prefixes is PRIORITY_LANE_HEAD_PREFIXES_JSON, taken from
#   _merge_lease_priority_head_prefixes, the source _merge_lease_order_key
#   reads, so the lane and the lease queue rank the same heads. Any other
#   head uses the linked-issue rules above. The 2-arity form passes [].
#   pr_priority_lane_run_pr($default_branch) maps a workflow run to the PR its
#   `workflow_dispatch` title names, or "": `Internal: AI Review & Autofix
#   [pr:N]` / `AI Review [pr:N]` (only from the default branch or with no
#   head branch, as the sweep dispatches them), `Security Audit (PR #N)` and
#   `CI [pr:N]` (optionally ` [<mode>]`).
PR_PRIORITY_LANE_JQ_DEF='
	def pr_priority_lane_verified($prefix; $wanted):
		if type != "object" then null
		else ((.head_ref // "") | tostring) as $h
			| (if $prefix != "" and ($h | startswith($prefix)) then ($h | ltrimstr($prefix)) else "" end) as $m
			# Issue #11757: a wanted label on the PR itself. `$pl_label`, not
			# `$label`: jq 1.6 reads `label` as a keyword.
			| (if $h != "" and (.pr_labels | type) == "array"
					and any(.pr_labels[]; . as $pl_label | type == "string" and any($wanted[]; . == $pl_label)) then
				(if .cross_repo == true then false
				elif .cross_repo != false then null
				elif ((.gh_head_ref // null) | type) != "string" or .gh_head_ref != $h then null
				else true end)
				else "none" end) as $own
			| if $own == true then true
			elif ($m | test("^[1-9][0-9]*$") | not) then (if $own == "none" then false else $own end)
			elif .cross_repo == true then false
			elif .cross_repo != false then null
			elif ((.gh_head_ref // null) | type) != "string" or .gh_head_ref != $h then null
			elif (.closing | type) != "array" then null
			else any(.closing[]; type == "object" and .number == ($m | tonumber)
				and any((.labels // [])[]; . as $l | any($wanted[]; . == $l)))
			end
		end;
	def pr_priority_lane_verified($prefix; $wanted; $head_prefixes):
		if type != "object" then null
		else ((.head_ref // "") | tostring) as $h
			| if ($h != "" and ($head_prefixes | type) == "array"
					and any($head_prefixes[]; . as $hp_entry | type == "string" and $hp_entry != "" and ($h | startswith($hp_entry)))) then
				(if .cross_repo == true then false
				elif .cross_repo != false then null
				elif ((.gh_head_ref // null) | type) != "string" or .gh_head_ref != $h then null
				else true end)
			else pr_priority_lane_verified($prefix; $wanted) end
		end;
	def pr_priority_lane_title_pr:
		if type != "string" then ""
		else ([capture("^(Internal: AI Review & Autofix|AI Review) \\[pr:(?<n>[1-9][0-9]*)\\]$")? | "review:" + .n] | first)
			// ([capture("^Security Audit \\(PR #(?<n>[1-9][0-9]*)\\)$")? | "run:" + .n] | first)
			// ([capture("^CI \\[pr:(?<n>[1-9][0-9]*)\\]( \\[[a-z0-9-]+\\])?$")? | "run:" + .n] | first)
			// ""
		end;
	def pr_priority_lane_run_pr($default_branch):
		if type != "object" or (.event // "") != "workflow_dispatch" then ""
		else . as $run
			| ([(.display_title // ""), (.name // "")] | map(pr_priority_lane_title_pr) | map(select(. != "")) | first // "") as $hit
			| if $hit == "" then ""
			elif ($hit | startswith("review:")) then
				(if $run.head_branch == null or ($default_branch != "" and $run.head_branch == $default_branch)
					then ($hit | ltrimstr("review:")) else "" end)
			else ($hit | ltrimstr("run:")) end
		end;
'

# _pr_priority_lane_lease_holders_enabled (issue #11418): 0 when
# PRIORITY_LANE_LEASE_HOLDERS_ENABLED (default true) is true/1/yes/on.
_pr_priority_lane_lease_holders_enabled()
{
	case "$(printf '%s' "${PRIORITY_LANE_LEASE_HOLDERS_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" in
		true|1|yes|on) return 0 ;;
	esac
	return 1
}

# _pr_priority_lane_lease_holders <owner/repo> <base> (issue #11418): prints
# the live merge-lease holder PRs of <base> as a comma-separated list (unique,
# sorted by number; empty when there is no live lease). Returns 0, or 1 when
# the lease read failed (the caller holds nothing back for holders then).
# Prints nothing and makes no call when the switch or the merge lease is off,
# or <owner/repo> / <base> is not valid. _merge_lease_read runs in a subshell,
# so the caller's MERGE_LEASE_* globals are not touched.
# [<snapshot file>] (optional): after a successful read (a record or no lease
# ref) the subshell writes `tick=<$$>`, `rc=<0|2>`, `pr=<n|->`,
# `held=<true|false>` and `rows=<live holder csv in record order|->` there,
# so a later reader in the same shell (the sweep's verdict-wait alert) can
# reuse this read instead of reading the lease again. The file is removed
# first; a failed read or write leaves no file.
# API: one `GET git/matching-refs/<lease ref>`, plus one `GET git/commits/<sha>`
# when the ref exists; never one per PR.
_pr_priority_lane_lease_holders()
{
	local plh_lh_repo="${1:-}" plh_lh_base="${2:-}" plh_lh_snap="${3:-}" plh_lh_out plh_lh_rc=0
	[ -z "${plh_lh_snap}" ] || rm -f -- "${plh_lh_snap}" 2>/dev/null || true
	_pr_priority_lane_lease_holders_enabled || return 0
	declare -F _merge_lease_read >/dev/null 2>&1 || return 0
	_merge_lease_enabled || return 0
	_merge_lease_valid_base "${plh_lh_base}" || return 0
	[[ "${plh_lh_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] && [[ "${plh_lh_repo}" != *..* ]] || return 0
	plh_lh_out="$(
		declare -F gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }
		declare -F _safe_gh_jq >/dev/null 2>&1 || _safe_gh_jq() { gh api "$@"; }
		PR_CHECKS_REPOSITORY="${plh_lh_repo}"
		plh_lh_read_rc=0
		_merge_lease_read "${plh_lh_base}" >/dev/null 2>&1 || plh_lh_read_rc=$?
		case "${plh_lh_read_rc}" in
			0|2) ;;
			*) exit 1 ;;
		esac
		plh_lh_held=false plh_lh_rows=""
		if [ "${plh_lh_read_rc}" -eq 0 ] && _merge_lease_is_held; then
			plh_lh_held=true
			plh_lh_rows="$(printf '%s\n' "${MERGE_LEASE_HOLDER_ROWS:-}" | awk '$1 ~ /^[1-9][0-9]*$/ { print $1 }')"
		fi
		if [ -n "${plh_lh_snap}" ]; then
			plh_lh_rows_csv="$(printf '%s\n' "${plh_lh_rows}" | grep -E '^[1-9][0-9]{0,9}$' | awk '!seen[$1]++' | paste -sd, -)"
			printf 'tick=%s\nrc=%s\npr=%s\nheld=%s\nrows=%s\n' "$$" "${plh_lh_read_rc}" "${MERGE_LEASE_PR:--}" "${plh_lh_held}" \
				"${plh_lh_rows_csv:--}" > "${plh_lh_snap}" 2>/dev/null || rm -f -- "${plh_lh_snap}" 2>/dev/null || true
		fi
		[ -z "${plh_lh_rows}" ] || printf '%s\n' "${plh_lh_rows}"
	)" || plh_lh_rc=$?
	[ "${plh_lh_rc}" -eq 0 ] || return 1
	printf '%s\n' "${plh_lh_out}" | grep -E '^[1-9][0-9]{0,9}$' | sort -un | paste -sd, -
	return 0
}

# _pr_priority_lane_pressure <runs_json> <priority_csv> <wedged_cutoff_epoch>
# <now_epoch> [<default_branch>]: prints `<pr> <age_minutes> <hold_since_epoch>`
# for the oldest run whose status is `queued`, whose pr_priority_lane_run_pr is in
# <priority_csv>, that was created at least PRIORITY_LANE_WAIT_S ago, and
# that is not wedged (created after <wedged_cutoff_epoch>; 0 turns that
# filter off, the #9473 rule). <runs_json> is an array of runs, a runs page
# ({workflow_runs: [...]}) or an array of pages. Prints nothing when no run
# qualifies or the input is malformed (fail-open: no hold). No API call.
# <hold_since_epoch> is the moment that run reached PRIORITY_LANE_WAIT_S in
# the queue (its created_at plus the wait), i.e. when the hold started; the
# callers pass it to _pr_priority_lane_decide as the starvation-cap origin.
_pr_priority_lane_pressure()
{
	local plp_runs="${1:-}" plp_csv="${2:-}" plp_cutoff="${3:-0}" plp_now="${4:-}" plp_db="${5:-}"
	[[ "${plp_csv}" =~ ^[1-9][0-9]*(,[1-9][0-9]*)*$ ]] || return 0
	[[ "${plp_cutoff}" =~ ^[0-9]+$ ]] || plp_cutoff=0
	[[ "${plp_now}" =~ ^[0-9]+$ ]] || plp_now="$(date -u +%s 2>/dev/null)"
	[[ "${plp_now}" =~ ^[0-9]+$ ]] || return 0
	[ -n "${PRIORITY_LANE_WAIT_S:-}" ] || _pr_priority_lane_settings
	printf '%s' "${plp_runs}" | jq -r --arg csv "${plp_csv}" --arg db "${plp_db}" --argjson cutoff "${plp_cutoff}" \
		--argjson now "${plp_now}" --argjson wait_s "${PRIORITY_LANE_WAIT_S:-900}" "${PR_PRIORITY_LANE_JQ_DEF}"'
		($csv | split(",")) as $prio
		| [(if type == "array" then .[] else . end)
			| if type == "object" and (.workflow_runs | type) == "array" then .workflow_runs[] else . end
			| select(type == "object" and (.status // "") == "queued")
			| pr_priority_lane_run_pr($db) as $p
			| select($p != "" and ($prio | index($p)) != null)
			| (.created_at | if type == "string" and test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\\.[0-9]+)?Z$")
				then (sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601) else null end) as $c
			| select($c != null and ($now - $c) >= $wait_s and ($cutoff == 0 or $c > $cutoff))
			| {p: $p, c: $c}]
		| sort_by(.c) | first
		| if . == null then empty else "\(.p) \((($now - .c) / 60) | floor) \(.c + $wait_s)" end' 2>/dev/null | head -n1
	return 0
}

# _pr_priority_lane_decide <surface> <pr> <is_priority:true|false>
# <hold:true|false> <since_iso> [<now_epoch>] [<hold_since_epoch>]: returns 0
# to dispatch (or grant), 1 to defer. The cap is counted from
# <hold_since_epoch> (when the current hold started, from
# _pr_priority_lane_pressure) when it is a positive number, so a PR whose
# updated_at is already old is still held and later PR activity does not
# restart the clock; without it the cap is counted from <since_iso> (the PR's
# updated_at). Prints at most one PRIORITY_LANE line:
#   priority PR: outcome=first reason=verified_label, 0;
#   merge-lease holder (<is_priority> `holder`, issue #11418): with a hold
#     and a cap above 0, outcome=exempt reason=lease_holder, 0; else no line, 0;
#   other PR, no hold, lane off or deferral off (cap 0): no line, 0;
#   other PR, hold, held for less than the cap since <since_iso>:
#     outcome=deferred reason=priority_run_queued, 1;
#   other PR, hold, past the cap or <since_iso> unparseable:
#     outcome=released reason=max_defer|since_unknown, 0.
_pr_priority_lane_decide()
{
	local pld_surface pld_pr="${2:-}" pld_prio="${3:-false}" pld_hold="${4:-false}" pld_since="${5:-}" pld_now="${6:-}" pld_since_epoch
	local pld_hold_since="${7:-}"
	pld_surface="$(printf '%s' "${1:-}" | tr -cd 'a-z_')"
	[ -n "${pld_surface}" ] || pld_surface="unknown"
	[[ "${pld_pr}" =~ ^[1-9][0-9]*$ ]] || return 0
	_pr_priority_lane_enabled || return 0
	if [ "${pld_prio}" = "true" ]; then
		echo "PRIORITY_LANE pr=${pld_pr} outcome=first reason=verified_label surface=${pld_surface}"
		return 0
	fi
	# Issue #11418: a live merge-lease holder counts as a priority PR, so it is
	# never held back; the line is printed only while a hold is active.
	if [ "${pld_prio}" = "holder" ]; then
		[ "${pld_hold}" = "true" ] || return 0
		[ -n "${PRIORITY_LANE_MAX_DEFER_S:-}" ] || _pr_priority_lane_settings
		[ "${PRIORITY_LANE_MAX_DEFER_S:-0}" -gt 0 ] 2>/dev/null || return 0
		echo "PRIORITY_LANE pr=${pld_pr} outcome=exempt reason=lease_holder surface=${pld_surface}"
		return 0
	fi
	[ "${pld_hold}" = "true" ] || return 0
	[ -n "${PRIORITY_LANE_MAX_DEFER_S:-}" ] || _pr_priority_lane_settings
	[ "${PRIORITY_LANE_MAX_DEFER_S:-0}" -gt 0 ] 2>/dev/null || return 0
	[[ "${pld_now}" =~ ^[0-9]+$ ]] || pld_now="$(date -u +%s 2>/dev/null)"
	# GNU date reads "" as today's midnight, so only an ISO timestamp counts.
	if [[ "${pld_hold_since}" =~ ^[1-9][0-9]{0,11}$ ]] && [[ "${pld_now}" =~ ^[0-9]+$ ]]; then
		pld_since_epoch="${pld_hold_since}"
	elif ! [[ "${pld_since}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z$ ]] \
		|| ! pld_since_epoch="$(date -u -d "${pld_since}" +%s 2>/dev/null)" || ! [[ "${pld_now}" =~ ^[0-9]+$ ]]; then
		echo "PRIORITY_LANE pr=${pld_pr} outcome=released reason=since_unknown surface=${pld_surface}"
		return 0
	fi
	if [ $(( pld_now - pld_since_epoch )) -ge "${PRIORITY_LANE_MAX_DEFER_S}" ]; then
		echo "PRIORITY_LANE pr=${pld_pr} outcome=released reason=max_defer surface=${pld_surface}"
		return 0
	fi
	echo "PRIORITY_LANE pr=${pld_pr} outcome=deferred reason=priority_run_queued surface=${pld_surface}"
	return 1
}

# _merge_lease_hold_labels
# Prints the configured hold labels (Refs #9969), one per line:
# MERGE_LEASE_HOLD_LABELS (unset gives the default list; empty, none or off
# prints nothing), split on commas and trimmed. An entry equal to the wait
# label is dropped, so a misconfiguration never makes every waiter
# ineligible. A `none`/`off` entry inside a list is dropped too (so `none,`
# prints nothing; `off,<label>` keeps <label>). No API call.
_merge_lease_hold_labels()
{
	local hold_raw hold_entry hold_wait_lc hold_entry_lc
	local -a hold_entries=()
	hold_raw="${MERGE_LEASE_HOLD_LABELS-ai:needs-human,ai:security-pass-failed,ai:review-blocked,ai:scope-blocked}"
	hold_entry_lc="$(printf '%s' "${hold_raw}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')"
	case "${hold_entry_lc}" in
		''|none|off) return 0 ;;
	esac
	hold_wait_lc="$(printf '%s' "${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}" | tr '[:upper:]' '[:lower:]')"
	IFS=',' read -r -a hold_entries <<< "${hold_raw}"
	for hold_entry in ${hold_entries[@]+"${hold_entries[@]}"}; do
		hold_entry="${hold_entry#"${hold_entry%%[![:space:]]*}"}"
		hold_entry="${hold_entry%"${hold_entry##*[![:space:]]}"}"
		[ -n "${hold_entry}" ] || continue
		hold_entry_lc="$(printf '%s' "${hold_entry}" | tr '[:upper:]' '[:lower:]')"
		# A stray off token inside a list (`none,`) is never a label name.
		case "${hold_entry_lc}" in none|off) continue ;; esac
		[ "${hold_entry_lc}" != "${hold_wait_lc}" ] || continue
		printf '%s\n' "${hold_entry}"
	done
}

# _merge_lease_has_hold_label <labels_nl>
# 0 when a line of <labels_nl> (newline-separated label names) matches a
# configured hold label exactly (fixed-string, whole-line, case-insensitive:
# GitHub label names are case-insensitive), 1 otherwise or when the test is
# off. Label names are never printed, logged or evaluated. No API call.
_merge_lease_has_hold_label()
{
	local hold_have="${1:-}" hold_list
	[ -n "${hold_have}" ] || return 1
	hold_list="$(_merge_lease_hold_labels)"
	[ -n "${hold_list}" ] || return 1
	grep -Fxiq -f <(printf '%s\n' "${hold_list}") <<<"${hold_have}" 2>/dev/null
}

# _merge_lease_hold_label_match <labels_nl> [<hold_list>] (issue #11342)
# As _merge_lease_has_hold_label, but prints the first configured hold label
# (a _merge_lease_hold_labels entry, never the PR's own label text) that
# matches a line of <labels_nl> (fixed-string, whole-line, case-insensitive),
# with every character outside [A-Za-z0-9:._/-] printed as `_`. 0 on a match,
# 1 otherwise or when the hold list is off. Optional <hold_list>: the list
# already computed by the caller (an empty value means the list is off), so a
# caller looping over rows reads it once. No API call.
_merge_lease_hold_label_match()
{
	local hlm_have="${1:-}" hlm_list hlm_entry
	[ -n "${hlm_have}" ] || return 1
	if [ "$#" -ge 2 ]; then
		hlm_list="${2:-}"
	else
		hlm_list="$(_merge_lease_hold_labels)"
	fi
	[ -n "${hlm_list}" ] || return 1
	while IFS= read -r hlm_entry; do
		[ -n "${hlm_entry}" ] || continue
		if grep -Fxiq -- "${hlm_entry}" <<<"${hlm_have}" 2>/dev/null; then
			printf '%s' "${hlm_entry}" | tr -c 'A-Za-z0-9:._/-' '_'
			return 0
		fi
	done <<< "${hlm_list}"
	return 1
}

# Issue #10963: release the merge lease as soon as a holder's final-CI run for
# its current head already holds a failed job, instead of when the whole run
# concludes (with a full runner queue the last shards can wait hours while the
# holder blocks every waiter). Switch MERGE_LEASE_EARLY_JOB_FAILURE_RELEASE,
# default true (the default lives here; not wired as a repository variable);
# only a case-insensitive `false` turns it off and keeps the old behaviour
# (revoke only once the run concluded). No API call.
_merge_lease_early_job_failure_release_enabled()
{
	case "$(printf '%s' "${MERGE_LEASE_EARLY_JOB_FAILURE_RELEASE:-true}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')" in
		false) return 1 ;;
	esac
	return 0
}

# Per-process verdict cache for _merge_lease_final_ci_job_failed, keyed by
# `<run_id>:<run_attempt>`; value `failed <sanitized job>`. A `none` verdict
# (the run is still running, so it can go stale) and a failed or unclear read
# are never cached.
declare -gA _MERGE_LEASE_EARLY_JOBS_CACHE=()

# _merge_lease_final_ci_job_failed <pr> <head_sha> (issue #10963)
# Returns 0 when the newest final-CI run for <head_sha> is still running and
# already holds a completed job with conclusion `failure` (the `lint`
# aggregate and `final-ci-failed` jobs are not counted), 1 when it holds none
# (or there is no such running run, or final CI is off), 2 when it cannot tell
# (invalid input, no runs listing, unreadable or malformed jobs listing).
# Sets MERGE_LEASE_EARLY_FAIL_RUN (run id) and MERGE_LEASE_EARLY_FAIL_JOB (job
# name reduced to [A-Za-z0-9._-], at most 80 characters: job names come from
# the PR head's workflow file), both cleared on entry.
# The final-CI run is the `workflow_dispatch` run of the
# _pr_final_ci_wiring_workflow file (default ci.yml) on <head_sha> whose title
# is exactly `CI [pr:<pr>]` or `CI [pr:<pr>] [delta]`; the highest id wins.
# Batching contract (section 14): input is the actions/runs?head_sha listing
# _pr_head_ci_runs_pending already read (PR_CHECKS_RUNS_RAW_JSON with
# PR_CHECKS_RUNS_READ=true); this helper never reads actions/runs itself. At
# most one `GET actions/runs/<id>/jobs?filter=latest&per_page=100` per holder
# whose run is still running; a failed-job verdict is cached per process by
# run id and attempt. The run's `path` may end in `@<ref>` (stripped before the
# comparison, as in the sibling final-CI filters). Audit: the check-runs _pr_checks_completed reads mix every run and attempt
# on the head and cannot be tied to the newest final-CI run without a
# check_suite lookup, so they cannot stand in for the jobs listing.
# Fail-open: every read or parse failure returns 2 and the caller keeps the
# holder (today's behaviour). Only the first page of jobs is checked.
_merge_lease_final_ci_job_failed()
{
	local efj_pr="$1" efj_head="$2" efj_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local efj_wf efj_run efj_id efj_attempt efj_status efj_key efj_jobs efj_found efj_job
	MERGE_LEASE_EARLY_FAIL_RUN=""
	MERGE_LEASE_EARLY_FAIL_JOB=""
	[[ "${efj_pr}" =~ ^[1-9][0-9]*$ ]] || return 2
	[[ "${efj_head}" =~ ^[0-9a-f]{40}$ ]] || return 2
	[[ "${efj_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || return 2
	efj_wf="$(_pr_final_ci_wiring_workflow 2>/dev/null)" || return 1
	[ -n "${efj_wf}" ] || return 1
	[ "${PR_CHECKS_RUNS_READ:-}" = "true" ] && [ -n "${PR_CHECKS_RUNS_RAW_JSON:-}" ] || return 2
	efj_run="$(printf '%s' "${PR_CHECKS_RUNS_RAW_JSON}" | jq -r --arg head "${efj_head}" \
		--arg path ".github/workflows/${efj_wf}" --arg title_re "^CI \\[pr:${efj_pr}\\]( \\[delta\\])?$" '
		if type == "object" and (.workflow_runs | type) == "array" then
			([ .workflow_runs[] | select(type == "object")
				| select((.event // "") == "workflow_dispatch" and (.head_sha // "") == $head and (((.path // "") | split("@") | .[0]) == $path))
				| select([.display_title, .name] | any(type == "string" and test($title_re))) ]
				| max_by(.id // 0)) as $r
			| if $r == null then "none"
			else "\($r.id // 0) \($r.run_attempt // 1) \($r.status // "unknown")" end
		else "invalid" end' 2>/dev/null | tail -n1)" || return 2
	case "${efj_run}" in
		none) return 1 ;;
		""|invalid) return 2 ;;
	esac
	read -r efj_id efj_attempt efj_status _ <<< "${efj_run}" || return 2
	[[ "${efj_id}" =~ ^[1-9][0-9]*$ ]] || return 2
	[[ "${efj_attempt}" =~ ^[1-9][0-9]*$ ]] || efj_attempt=1
	# A concluded run stays with the existing final_ci_failed path (plan D3 of
	# #10097: cancelled and startup_failure runs are not a failure).
	[ "${efj_status}" != "completed" ] || return 1
	# Only an `in_progress` run can already hold a completed failed job in its
	# latest attempt; a queued, waiting, requested or pending run keeps the
	# holder without the jobs read (issue #10963: the read is made only for a
	# holder whose run is in progress).
	[ "${efj_status}" = "in_progress" ] || return 1
	efj_key="${efj_id}:${efj_attempt}"
	if [ -z "${_MERGE_LEASE_EARLY_JOBS_CACHE[${efj_key}]+set}" ]; then
		efj_jobs="$(gh_retry _safe_gh_jq "repos/${efj_repo}/actions/runs/${efj_id}/jobs?filter=latest&per_page=100" 2>/dev/null)" || return 2
		efj_found="$(printf '%s' "${efj_jobs}" | jq -r --arg head "${efj_head}" '
			if type == "object" and (.jobs | type) == "array" then
				([ .jobs[] | select(type == "object")
					| select((.status // "") == "completed" and (.conclusion // "") == "failure")
					| select((.name // "") as $n | $n != "lint" and $n != "final-ci-failed")
					| select((.head_sha // $head) == $head) ][0]) as $j
				| if $j == null then "none" else "failed " + (($j.name // "") | tostring) end
			else "invalid" end' 2>/dev/null | head -n1)" || return 2
		case "${efj_found}" in
			# A `none` verdict is not cached: the run is still running, so a
			# later job can still fail within this process.
			none) return 1 ;;
			"failed "*)
				efj_job="$(printf '%s' "${efj_found#failed }" | LC_ALL=C tr -c 'A-Za-z0-9._-' '_' | head -c 80)"
				[ -n "${efj_job}" ] || efj_job="_"
				_MERGE_LEASE_EARLY_JOBS_CACHE["${efj_key}"]="failed ${efj_job}"
				;;
			*) return 2 ;;
		esac
	fi
	case "${_MERGE_LEASE_EARLY_JOBS_CACHE[${efj_key}]}" in
		"failed "*)
			MERGE_LEASE_EARLY_FAIL_RUN="${efj_id}"
			MERGE_LEASE_EARLY_FAIL_JOB="${_MERGE_LEASE_EARLY_JOBS_CACHE[${efj_key}]#failed }"
			return 0
			;;
	esac
	return 1
}

# _merge_lease_final_ci_infra_rerun_hold <repo> <pr> <head> <base> <runs listing json> <workflow file>
# (issue #11419; closes the "issue #10440 item 3" gap). Returns 0 when a lease
# holder whose final CI failed should keep the lease because the failure is
# infrastructure the review sweep re-runs once ("Re-run cancelled CI failed
# jobs once", review_autofix_sweep.yml), 1 to revoke it as before
# (final_ci_failed). It never sends the re-run itself (the sweep owns the one
# re-run per head) and never calls `gh`.
# Checks, in order (the first three return 1 with no log line, so the
# ordinary revoke logs as before):
#   1. MERGE_LEASE_INFRA_RERUN_HOLD_ENABLED: unset, empty or `true` (any case)
#      = on; `false` = off; anything else = off with a ::warning:: (the value
#      is never echoed).
#   2. The gates of review_final_ci_failed_infra_verdict
#      (scripts/review_final_ci_failed.sh): <repo> is
#      shubhodeep1/coding-workflows (the only place the sweep re-runs),
#      FINAL_CI_FAILED_INFRA_RERUN_ENABLED is ''/true and
#      CI_CANCELLED_AUTO_RERUN_ENABLED is unset or `true`.
#   3. PR_FINAL_CI_JQ_DECISION_DEF over <runs listing json> answers
#      `exists failure` or `exists success` (no run in flight). The shared
#      decision ranks any success first, also an older or `[sync-quick]` /
#      `[delta]` one, while the sweep re-runs the newest run; so `exists
#      success` goes on to step 4, which reads the newest run itself (a
#      green one skips as newest_not_failed).
#   4. The newest run of <workflow file> on <head> (by created_at, id, no
#      title filter, as the sweep picks it) is a full run (a newer
#      `[sync-quick]` / `[delta]` dispatch skips as newest_not_full, as the
#      sweep skips not_final_ci), concluded `failure` at run_attempt 1 and
#      no run of that workflow on the
#      head is at run_attempt > 1 (one re-run per head, like the sweep's
#      already_retried cap).
#   5. Its updated_at is less than _merge_lease_idle_seconds old (0 falls
#      back to 10800, as the head-gate grace does), so a re-run the sweep
#      never sends ends the hold.
#   6. ci_cancelled_rerun.py sits next to this library.
#   7. One `classify-run` call (90 s timeout), with the stale-workflow
#      arguments only when the budget class is usable (valid base ref and
#      CI_BUDGET_TIMEOUT_RERUN_ENABLED ''/true), as the in-run deferral does.
#   8. Hold verdicts: shutdown|action_resolution|checkout_fetch|abandoned, and
#      budget_timeout only with the budget class on. Keep this list equal to
#      the `case` lists of review_final_ci_failed_infra_verdict
#      (tests/test_merge_lease.py pins the parity with INFRA_VERDICTS).
# Steps 4-8 log one line to stderr:
#   MERGE_LEASE_INFRA_RERUN_HOLD pr=<n> head=<sha> run=<id|none> outcome=hold|skip reason=<verdict|token>
# and on hold set MERGE_LEASE_INFRA_RERUN_RUN / MERGE_LEASE_INFRA_RERUN_VERDICT.
# Every unclear input (unparsable attempt or timestamp, missing helper,
# classifier error or timeout) revokes as before (fail toward today).
# API budget (§14): no call for steps 1-6 (the listing is the one
# _pr_head_ci_runs_pending already read); the classifier reads one jobs page
# plus at most 10 annotation GETs (one issues GET and two contents GETs more
# on the budget-timeout path), once per held holder per tick while the hold
# lasts (until attempt 2 starts or rerun_window_passed). Audit: _merge_lease_final_ci_job_failed reads
# only a running run's latest jobs, and _pr_final_ci_delta_foreign_rerun only
# `[delta]` runs; neither answers the infra question.
_merge_lease_final_ci_infra_rerun_hold()
{
	local irh_repo="$1" irh_pr="$2" irh_head="$3" irh_base="$4" irh_runs_json="$5" irh_wf="$6"
	local irh_switch irh_decision irh_run irh_id="" irh_attempt="" irh_conclusion="" irh_retried="" irh_updated=""
	local irh_now irh_window irh_helper irh_budget_switch irh_budget_ok=false irh_budget_env=false irh_verdict="" irh_skip=""
	local irh_newest_kind=""
	local -a irh_stale_args=()
	MERGE_LEASE_INFRA_RERUN_RUN=""
	MERGE_LEASE_INFRA_RERUN_VERDICT=""
	irh_switch="$(printf '%s' "${MERGE_LEASE_INFRA_RERUN_HOLD_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	case "${irh_switch}" in
		''|true) ;;
		false) return 1 ;;
		*)
			echo "::warning::MERGE_LEASE_INFRA_RERUN_HOLD_ENABLED has an unrecognised value; a lease holder whose final CI failed on infrastructure is revoked as before. Use true or false." >&2
			return 1
			;;
	esac
	[ "${irh_repo}" = "shubhodeep1/coding-workflows" ] || return 1
	case "$(printf '%s' "${FINAL_CI_FAILED_INFRA_RERUN_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
		''|true) ;;
		*) return 1 ;;
	esac
	[ "$(printf '%s' "${CI_CANCELLED_AUTO_RERUN_ENABLED-true}" | tr '[:upper:]' '[:lower:]')" = "true" ] || return 1
	[[ "${irh_pr}" =~ ^[1-9][0-9]*$ ]] && [[ "${irh_head}" =~ ^[0-9a-f]{40}$ ]] || return 1
	[[ "${irh_wf}" =~ ^[A-Za-z0-9._-]+\.ya?ml$ ]] || return 1
	irh_decision="$(printf '%s' "${irh_runs_json}" | jq -r --arg path ".github/workflows/${irh_wf}" --arg sha "${irh_head}" "${PR_FINAL_CI_JQ_DECISION_DEF}"' _pr_final_ci_decision' 2>/dev/null | tail -n1)"
	case "${irh_decision}" in
		"exists failure"|"exists success") ;;
		*) return 1 ;;
	esac
	# The newest full run of the head, from the listing (no API call).
	irh_run="$(printf '%s' "${irh_runs_json}" | jq -r --arg path ".github/workflows/${irh_wf}" --arg sha "${irh_head}" '
		[.workflow_runs[]? | select(type == "object")
			| select(((.path // "") | split("@") | .[0]) == $path and (.head_sha // "") == $sha)] as $runs
		| ([$runs[] | select((.display_title // "") as $irh_title
				| ($irh_title | endswith(" [sync-quick]")) or ($irh_title | endswith(" [delta]")) | not)]
			| sort_by((.created_at // "" | tostring), (.id // 0 | tonumber? // 0)) | last) as $run
		| ([$runs[] | select(((.run_attempt // 1) | tonumber? // 1) > 1)] | length) as $retried
		| ($runs | sort_by((.created_at // "" | tostring), (.id // 0 | tonumber? // 0)) | last) as $irh_newest
		| if ($run | type) == "object" then
			"\($run.id // "-") \($run.run_attempt // "-") \($run.conclusion // "-") \($retried) \(
				$run.updated_at
				| if type == "string" and test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\\.[0-9]+)?Z$")
					then (try (sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601 | floor | tostring) catch "-")
					else "-" end) \(if ($irh_newest | type) == "object" and ($irh_newest.id // null) == ($run.id // null)
					then "full" else "other" end)"
		else "" end' 2>/dev/null | tail -n1)"
	read -r irh_id irh_attempt irh_conclusion irh_retried irh_updated irh_newest_kind <<<"${irh_run}"
	if ! [[ "${irh_id:-}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${irh_attempt:-}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${irh_retried:-}" =~ ^[0-9]+$ ]]; then
		irh_skip="attempt_unknown"
		[[ "${irh_id:-}" =~ ^[1-9][0-9]*$ ]] || irh_id=""
	elif [ "${irh_newest_kind:-}" != "full" ]; then
		# The head's newest run is a [sync-quick] / [delta] dispatch newer
		# than the full run: the sweep skips it as not_final_ci
		# (ci_cancelled_rerun.py process) and sends no re-run, so no hold.
		irh_skip="newest_not_full"
	elif [ "${irh_conclusion}" != "failure" ]; then
		irh_skip="newest_not_failed"
	elif [ "${irh_attempt}" != "1" ] || [ "${irh_retried}" != "0" ]; then
		irh_skip="not_attempt_one"
	elif ! [[ "${irh_updated:-}" =~ ^[0-9]+$ ]]; then
		irh_skip="attempt_unknown"
	fi
	if [ -z "${irh_skip}" ]; then
		irh_window="$(_merge_lease_idle_seconds)"
		[[ "${irh_window}" =~ ^[0-9]+$ ]] && [ "${irh_window}" -gt 0 ] || irh_window=10800
		irh_now="$(date -u +%s)"
		if [ $((irh_now - irh_updated)) -ge "${irh_window}" ]; then
			irh_skip="rerun_window_passed"
		fi
	fi
	# dirname also covers a library sourced by a bare file name.
	irh_helper="$(dirname -- "${BASH_SOURCE[0]}")/ci_cancelled_rerun.py"
	if [ -z "${irh_skip}" ] && [ ! -f "${irh_helper}" ]; then
		irh_skip="helper_missing"
	fi
	if [ -z "${irh_skip}" ]; then
		irh_budget_switch="$(printf '%s' "${CI_BUDGET_TIMEOUT_RERUN_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
		if [[ "${irh_base}" =~ ^[A-Za-z0-9._/-]+$ ]] && [[ "${irh_base}" != *..* ]] && [[ "${irh_base}" != -* ]] \
			&& { [ -z "${irh_budget_switch}" ] || [ "${irh_budget_switch}" = "true" ]; }; then
			irh_budget_ok=true
			irh_budget_env="${CI_BUDGET_TIMEOUT_RERUN_ENABLED:-true}"
			irh_stale_args=(--stale-workflow-head "${irh_head}" --stale-workflow-base "${irh_base}")
		fi
		irh_verdict="$(CI_BUDGET_TIMEOUT_RERUN_ENABLED="${irh_budget_env}" PYTHONDONTWRITEBYTECODE=1 timeout 90 python3 "${irh_helper}" classify-run \
			--repo "${irh_repo}" --run-id "${irh_id}" --ignore-job final-ci-failed \
			${irh_stale_args[@]+"${irh_stale_args[@]}"} 2>/dev/null | tail -n1)"
		case "${irh_verdict}" in
			shutdown|action_resolution|checkout_fetch|abandoned) ;;
			budget_timeout)
				[ "${irh_budget_ok}" = "true" ] || irh_skip="verdict_budget_timeout"
				;;
			*)
				if [[ "${irh_verdict}" =~ ^[a-z_]{1,40}$ ]]; then
					irh_skip="verdict_${irh_verdict}"
				else
					irh_skip="classifier_failed"
				fi
				;;
		esac
	fi
	if [ -n "${irh_skip}" ]; then
		echo "MERGE_LEASE_INFRA_RERUN_HOLD pr=${irh_pr} head=${irh_head} run=${irh_id:-none} outcome=skip reason=${irh_skip}" >&2
		return 1
	fi
	MERGE_LEASE_INFRA_RERUN_RUN="${irh_id}"
	MERGE_LEASE_INFRA_RERUN_VERDICT="${irh_verdict}"
	echo "MERGE_LEASE_INFRA_RERUN_HOLD pr=${irh_pr} head=${irh_head} run=${irh_id} outcome=hold reason=${irh_verdict}" >&2
	return 0
}

# _merge_lease_pr_eligible <pr> <head_sha> <title> <draft> [<base>] [<trusted_login>] [<hold_since_epoch>] [<labels_nl>]
# Phase 2 (Refs #9781): 0 when the PR can still merge or eligibility cannot
# be read (fail-open), 1 when it cannot (MERGE_LEASE_INELIGIBLE_REASON =
# draft|skip_ai|hold_label|no_head_gate|final_ci_failed|final_ci_job_failed). Also sets MERGE_LEASE_CI_ACTIVE
# (true|false|unknown): whether a CI run or required check is still running.
# Checks, cheapest first: draft, a `[skip ai]` title (fixed-string,
# case-insensitive; the title is never logged or evaluated), a hold label in
# <labels_nl> (newline-separated names from the listing; see
# _merge_lease_has_hold_label, Refs #9969; omitted or empty skips it), the newest
# ai-review/head-gate status on the head (counted only when <trusted_login>
# created it; failure/error is ineligible; absent or pending is ineligible
# for a waiter, and for a holder (<hold_since_epoch> given) only once
# MERGE_LEASE_IDLE_MINUTES have passed since it, so a holder whose updated
# head is still being reviewed keeps the lease), then the required checks
# with a 0-minute budget (no final-CI dispatch, no pending marker).
# Judge decision (issue #9987): a waiter whose head-gate is absent or pending
# is still eligible when the newest MERGE_LEASE_JUDGE_DECISION_CONTEXT status
# on the head is `success` and <trusted_login> created it (the review-blocked
# judge decided to merge and deferred for the lease). A head-gate failure or
# error still wins; holders are unchanged. Sets MERGE_LEASE_ELIGIBLE_GATE to
# head_gate|judge_decision (empty when eligibility did not rest on a status,
# e.g. fail-open or no valid login/head).
# Issue #9983 (G1, G3): once a holder's grace has passed with the head-gate
# still absent or pending, the runs on its head are read once (the
# AUTO_MERGE_WAIT_WORKFLOWS list, default CI, plus the review workflows in
# _MERGE_LEASE_REVIEW_RUN_NAMES). A queued or in-progress run that is not
# wedged (PR_CHECKS_RUNS_PENDING_LIVE > 0) keeps the holder eligible with
# MERGE_LEASE_CI_ACTIVE=true; a failed read keeps it eligible with
# MERGE_LEASE_CI_ACTIVE=unknown (fail-open; the TTL and maximum hold still
# end the hold); no live run gives no_head_gate as before. Sets
# MERGE_LEASE_HEAD_RUNS_READ=true when that read was made, so the tick's idle
# test does not read the head runs a second time. The CI-activity reads below
# also use the live count, so a wedged run never counts as activity.
# That read sees only runs on the head; the tick also checks its cached
# active-run listing for a `[pr:<n>]` review dispatch on the default branch
# before it revokes for no_head_gate (scripts/review_merge_train.sh).
# MERGE_LEASE_GATE_CONFIRMED=true only when the newest head-gate status was
# read as `success` by <login>; every fail-open return leaves it false, so a
# soft skip entry (#9983 G5) is cleared only on a confirmed success.
# API: 1 statuses read plus the reads of _pr_wait_for_required_checks; none
# for draft, `[skip ai]` or a hold label, or without a valid login or head; +1
# actions/runs?head_sha read for a holder past the grace with a pending
# head-gate (that path makes no required-checks read). The judge status is
# read from the same statuses response (no extra call). Issue #10963: +1
# actions/runs/<id>/jobs read (only a failed-job verdict is cached per run
# attempt; a no-failure verdict is read again) for a holder whose
# required checks are still pending with its newest final-CI run running
# (_merge_lease_final_ci_job_failed; MERGE_LEASE_EARLY_JOB_FAILURE_RELEASE).
# Issue #10098 (merge-lease short critical section, Phase 1): the statuses
# response is kept in MERGE_LEASE_ELIGIBLE_STATUSES_JSON, with the head it
# belongs to in MERGE_LEASE_ELIGIBLE_STATUSES_HEAD (both empty when it was not
# read), so _merge_lease_pr_ready reads `ci/final` without another call.
# Issue #11263 (idle holder whose final CI just passed): two more outputs,
# both from reads made above (no extra API call).
# MERGE_LEASE_REQUIRED_CHECKS_GREEN=true only for a holder (<hold_since_epoch>
# given) with a confirmed pipeline head-gate success whose 0-minute
# required-checks wait ended `ok` (not allow_all or timeout) with at least one
# check-run, the runs on the head read with none live, and the named CI check
# (when one is required, i.e. not `none`) at success; every unclear value
# leaves it false. MERGE_LEASE_HEAD_LAST_RUN_COMPLETED_EPOCH copies
# PR_CHECKS_RUNS_LAST_COMPLETED_EPOCH from the head-runs read this call made
# (0 when none was made). The tick's idle test keeps a green holder
# (reason=holder_final_ci_green) and counts a recently completed run as
# activity (reason=holder_recent_run_completed).
# Issue #11419 (infra re-run hold): a holder (<hold_since_epoch> given)
# whose wait ended `failed` is kept (return 0, MERGE_LEASE_CI_ACTIVE=true,
# MERGE_LEASE_INFRA_RERUN_HELD=true; MERGE_LEASE_INFRA_RERUN_RUN and
# MERGE_LEASE_INFRA_RERUN_VERDICT name the run and verdict) when
# _merge_lease_final_ci_infra_rerun_hold says its full final-CI run failed at
# attempt 1 on an infrastructure verdict the sweep re-runs once. The tick logs
# `outcome=held reason=final_ci_infra_rerun`. Switch
# MERGE_LEASE_INFRA_RERUN_HOLD_ENABLED (default true; false = revoke as
# before). API: +1 classify-run call (see that helper) only on that path;
# the runs listing is the one the wait already read. Waiters are unchanged.
# Issue #12119 (cancelled final CI keeps the queue place): a waiter (no
# <hold_since_epoch>) whose wait ended `failed` is kept eligible (return 0,
# MERGE_LEASE_CI_ACTIVE=false) instead of final_ci_failed when
# _merge_lease_final_ci_cancelled_retry_ok says every final-CI run on its
# head was cancelled or hit startup_failure (shared decision
# `dispatch only_unfinished`, at most 2 such runs), none is in flight
# (PR_CHECKS_RUNS_PENDING_LIVE=0), every blocking check-run (on the
# `blocking` path) belongs to those runs, REVIEW_FINAL_CI_WORKFLOW is set in
# the caller's environment and MERGE_LEASE_READY_GRANT_ENABLED is on (so
# _merge_lease_pr_ready still needs `ci/final` success and the cancelled run
# never grants). Logs `MERGE_LEASE pr=<n> base=<b> mode=tick outcome=held
# reason=final_ci_cancelled` to stderr. A run that concluded failure, a third
# cancelled run, or any unclear read keeps final_ci_failed. API: none (the
# runs listing is the one the wait already read). Holders are unchanged.
_merge_lease_pr_eligible()
{
	local elig_pr="$1" elig_head="$2" elig_title="$3" elig_draft="$4" elig_base="${5:-}" elig_login="${6:-}" elig_since="${7:-}"
	local elig_labels="${8:-}"
	local elig_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" elig_statuses elig_gate elig_idle elig_now elig_rc=0
	local elig_run_names
	MERGE_LEASE_INELIGIBLE_REASON=""
	MERGE_LEASE_ELIGIBLE_GATE=""
	MERGE_LEASE_CI_ACTIVE="unknown"
	MERGE_LEASE_HEAD_RUNS_READ="false"
	MERGE_LEASE_GATE_CONFIRMED="false"
	MERGE_LEASE_REQUIRED_CHECKS_GREEN="false"
	MERGE_LEASE_HEAD_LAST_RUN_COMPLETED_EPOCH=0
	MERGE_LEASE_ELIGIBLE_STATUSES_JSON=""
	MERGE_LEASE_ELIGIBLE_STATUSES_HEAD=""
	MERGE_LEASE_INFRA_RERUN_HELD="false"
	MERGE_LEASE_INFRA_RERUN_RUN=""
	MERGE_LEASE_INFRA_RERUN_VERDICT=""
	# Issue #12227: true only when the #12119 final_ci_cancelled branch kept
	# the waiter; the ticks never take such a waiter as the ready fallback.
	# shellcheck disable=SC2034  # read by review_merge_train.sh
	MERGE_LEASE_FINAL_CI_CANCELLED_HELD="false"
	if [ "${elig_draft}" = "true" ]; then
		MERGE_LEASE_INELIGIBLE_REASON="draft"
		return 1
	fi
	if printf '%s' "${elig_title}" | grep -Fqi -- '[skip ai]'; then
		MERGE_LEASE_INELIGIBLE_REASON="skip_ai"
		return 1
	fi
	if [ -n "${elig_labels}" ] && _merge_lease_has_hold_label "${elig_labels}"; then
		MERGE_LEASE_INELIGIBLE_REASON="hold_label"
		return 1
	fi
	elig_login="$(printf '%s' "${elig_login}" | tr '[:upper:]' '[:lower:]')"
	[[ "${elig_login}" =~ ^[a-z0-9][a-z0-9-]*(\[bot\])?$ ]] || return 0
	[[ "${elig_head}" =~ ^[0-9a-f]{40}$ ]] || return 0
	[[ "${elig_pr}" =~ ^[1-9][0-9]*$ ]] || return 0
	# Issue #10612: a PR whose template change left a `.claude/` live copy
	# behind is never granted (or kept on) the lease; an unknown result fails
	# closed for this tick (soft skip reason). The tick sets
	# _CLAUDE_LIVE_COPY_HOLD_ELIGIBLE_MODE=apply, which posts the visible hold.
	if declare -F _claude_live_copy_premerge_hold >/dev/null 2>&1; then
		local elig_hold_rc=0
		_claude_live_copy_premerge_hold "${_CLAUDE_LIVE_COPY_HOLD_ELIGIBLE_MODE:-check}" "${elig_pr}" "${elig_head}" "${elig_base}" || elig_hold_rc=$?
		case "${elig_hold_rc}" in
			0) ;;
			1)
				MERGE_LEASE_INELIGIBLE_REASON="claude_live_copy_hold"
				return 1
				;;
			*)
				MERGE_LEASE_INELIGIBLE_REASON="claude_live_copy_unknown"
				return 1
				;;
		esac
	fi
	elig_statuses="$(gh_retry _safe_gh_jq "repos/${elig_repo}/commits/${elig_head}/statuses?per_page=100" 2>/dev/null)" || return 0
	jq -e 'type == "array"' >/dev/null 2>&1 <<< "${elig_statuses}" || return 0
	MERGE_LEASE_ELIGIBLE_STATUSES_JSON="${elig_statuses}"
	MERGE_LEASE_ELIGIBLE_STATUSES_HEAD="${elig_head}"
	# Newest first: the latest head-gate status decides.
	elig_gate="$(jq -r '[ .[] | select(type == "object" and .context == "ai-review/head-gate") ][0] | if . == null then "" else "\(.state) \((.creator.login // "") | ascii_downcase)" end' <<< "${elig_statuses}" 2>/dev/null)" || return 0
	case "${elig_gate}" in
		"success ${elig_login}")
			MERGE_LEASE_ELIGIBLE_GATE="head_gate"
			MERGE_LEASE_GATE_CONFIRMED="true"
			;;
		"failure ${elig_login}"|"error ${elig_login}")
			MERGE_LEASE_INELIGIBLE_REASON="no_head_gate"
			return 1
			;;
		*)
			if [ -n "${elig_since}" ]; then
				[[ "${elig_since}" =~ ^[0-9]+$ ]] || return 0
				elig_idle="$(_merge_lease_idle_seconds)"
				# MERGE_LEASE_IDLE_MINUTES=0 turns off only the idle test (plan
				# 2.3): the head-gate grace then uses the 180-minute default.
				[ "${elig_idle}" -gt 0 ] || elig_idle=10800
				elig_now="$(date -u +%s)"
				if [ "$((10#${elig_since}))" -gt 0 ] && [ "${elig_idle}" -gt 0 ] && [ $((elig_now - 10#${elig_since})) -ge "${elig_idle}" ]; then
					# Issue #9983 G1: a review or CI run still queued or running
					# on the head (not wedged) keeps the holder; one read.
					elig_run_names="${AUTO_MERGE_WAIT_WORKFLOWS-CI}"
					case "$(printf '%s' "${elig_run_names}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" in
						""|none|off) elig_run_names="" ;;
					esac
					elig_run_names="${elig_run_names:+${elig_run_names},}${_MERGE_LEASE_REVIEW_RUN_NAMES}"
					AUTO_MERGE_WAIT_WORKFLOWS="${elig_run_names}" PR_CHECKS_REPOSITORY="${elig_repo}" \
						_pr_head_ci_runs_pending "${elig_head}" || true
					MERGE_LEASE_HEAD_RUNS_READ="true"
					if [ "${PR_CHECKS_RUNS_READ:-}" != "true" ]; then
						MERGE_LEASE_CI_ACTIVE="unknown"
						return 0
					fi
					MERGE_LEASE_HEAD_LAST_RUN_COMPLETED_EPOCH="${PR_CHECKS_RUNS_LAST_COMPLETED_EPOCH:-0}"
					[[ "${MERGE_LEASE_HEAD_LAST_RUN_COMPLETED_EPOCH}" =~ ^[0-9]+$ ]] || MERGE_LEASE_HEAD_LAST_RUN_COMPLETED_EPOCH=0
					if [ "${PR_CHECKS_RUNS_PENDING_LIVE:-0}" -gt 0 ]; then
						MERGE_LEASE_CI_ACTIVE="true"
						return 0
					fi
					MERGE_LEASE_CI_ACTIVE="false"
					MERGE_LEASE_INELIGIBLE_REASON="no_head_gate"
					return 1
				fi
				return 0
			fi
			# Waiter (issue #9987): a pipeline judge-decision status on this
			# head stands in for an absent head-gate or a pending one from
			# <trusted_login> only (a head-gate in any state from another
			# login keeps no_head_gate; the pipeline posts its pending
			# head-gate with the same token); a jq failure counts as no judge
			# status (today's no_head_gate).
			case "${elig_gate}" in
				""|"pending ${elig_login}") ;;
				*)
					MERGE_LEASE_INELIGIBLE_REASON="no_head_gate"
					return 1
					;;
			esac
			if [ "$(jq -r --arg c "${MERGE_LEASE_JUDGE_DECISION_CONTEXT:-ai-review/judge-merge-pending}" '[ .[] | select(type == "object" and .context == $c) ][0] | if . == null then "" else "\(.state) \((.creator.login // "") | ascii_downcase)" end' <<< "${elig_statuses}" 2>/dev/null)" != "success ${elig_login}" ]; then
				MERGE_LEASE_INELIGIBLE_REASON="no_head_gate"
				return 1
			fi
			MERGE_LEASE_ELIGIBLE_GATE="judge_decision"
			;;
	esac
	PR_CHECKS_RUNS_READ=""
	PR_CHECKS_RUNS_PENDING=0
	PR_CHECKS_RUNS_PENDING_LIVE=0
	PR_CHECKS_RUNS_LAST_COMPLETED_EPOCH=0
	PR_CHECKS_LAST_PENDING=0
	PR_CHECKS_RUNS_UNRUN=0
	PR_CHECKS_WAIT_OUTCOME=""
	PR_CHECKS_REPOSITORY="${elig_repo}" REVIEW_FINAL_CI_WORKFLOW="" FINAL_CI_MERGE_RESUME_ENABLED=false \
		_pr_wait_for_required_checks "${elig_pr}" "${elig_head}" "${elig_base}" 0 || elig_rc=$?
	# Plan D3 revokes only for a CI run that concluded with failure: runs that
	# were all cancelled or hit startup_failure (reason=ci_run_cancelled) are
	# not a failure, so they stay eligible (fail-open; the idle test still
	# applies to a holder).
	if [ "${elig_rc}" -ne 0 ] && [ "${PR_CHECKS_WAIT_OUTCOME:-}" = "failed" ] \
		&& [ "${PR_CHECKS_LAST_REASON:-}" = "ok" ] && [ "${PR_CHECKS_RUNS_UNRUN:-0}" -gt 0 ]; then
		# The runs were read on this path: report them so the tick's idle
		# test does not read actions/runs again (section 14 budget).
		if [ "${PR_CHECKS_RUNS_READ:-}" = "true" ]; then
			MERGE_LEASE_CI_ACTIVE="false"
			[ "${PR_CHECKS_RUNS_PENDING_LIVE:-0}" -eq 0 ] || MERGE_LEASE_CI_ACTIVE="true"
			# Issue #11263: the tick does not re-read the runs on this path
			# (CI_ACTIVE is known), so hand it the newest completed run too.
			MERGE_LEASE_HEAD_LAST_RUN_COMPLETED_EPOCH="${PR_CHECKS_RUNS_LAST_COMPLETED_EPOCH:-0}"
			[[ "${MERGE_LEASE_HEAD_LAST_RUN_COMPLETED_EPOCH}" =~ ^[0-9]+$ ]] || MERGE_LEASE_HEAD_LAST_RUN_COMPLETED_EPOCH=0
		fi
		return 0
	fi
	if [ "${elig_rc}" -ne 0 ] && [ "${PR_CHECKS_WAIT_OUTCOME:-}" = "failed" ]; then
		# Issue #10925: a failed delta final-CI run deferred to one re-run of
		# its failed jobs (no full run queued) is not revoked here; its re-run
		# is sent now from the runs listing the wait just read, and the head
		# stays eligible with CI active. Any other answer revokes as before.
		# The workflow resolves like the wiring check (unset = ci.yml; set but
		# empty = final CI off, so nothing is sent and the head is revoked).
		local elig_final_ci_wf=""
		if [ "${PR_CHECKS_RUNS_READ:-}" = "true" ] && [ -n "${PR_CHECKS_RUNS_RAW_JSON:-}" ] \
			&& elig_final_ci_wf="$(_pr_final_ci_wiring_workflow 2>/dev/null)" \
			&& _pr_final_ci_delta_foreign_rerun "${elig_repo}" "${elig_pr}" "${elig_head}" "${PR_CHECKS_RUNS_RAW_JSON}" "${elig_final_ci_wf}"; then
			MERGE_LEASE_CI_ACTIVE="true"
			return 0
		fi
		# Issue #11419: a holder whose full final-CI run failed at attempt 1
		# on an infrastructure verdict keeps the lease while the review
		# sweep's one re-run of its failed jobs is pending or running (CI
		# counts as active, so the idle test and the kept-holder re-dispatch
		# leave it alone). Waiters are still skipped as final_ci_failed.
		elig_final_ci_wf=""
		if [ -n "${elig_since}" ] && [ "${PR_CHECKS_RUNS_READ:-}" = "true" ] && [ -n "${PR_CHECKS_RUNS_RAW_JSON:-}" ] \
			&& elig_final_ci_wf="$(_pr_final_ci_wiring_workflow 2>/dev/null)" && [ -n "${elig_final_ci_wf}" ] \
			&& _merge_lease_final_ci_infra_rerun_hold "${elig_repo}" "${elig_pr}" "${elig_head}" "${elig_base}" "${PR_CHECKS_RUNS_RAW_JSON}" "${elig_final_ci_wf}"; then
			MERGE_LEASE_INFRA_RERUN_HELD="true"
			MERGE_LEASE_CI_ACTIVE="true"
			return 0
		fi
		# Issue #12119: a waiter whose every final-CI run on this head was
		# cancelled or hit startup_failure (at most 2), with nothing in flight,
		# keeps its queue place: the failed summary check (`lint`) belongs to
		# the cancelled run, not to the code. Only when the `ci/final` ready
		# check is active (REVIEW_FINAL_CI_WORKFLOW set in the caller's
		# environment and the ready-grant switch on), so it is never granted on
		# the cancelled run; on the `blocking` path every blocking check-run
		# must belong to those cancelled runs. Reads the listing the wait
		# already read (no API call). Holders keep today's rules.
		# Issue #12227: only a confirmed head-gate waiter; both ticks grant an
		# unconfirmed (judge_decision) waiter without the `ci/final` readiness
		# check, so it keeps today's final_ci_failed.
		local elig_cancel_blocking="" elig_cancel_usable=1
		if [ -z "${elig_since}" ] && [ "${MERGE_LEASE_GATE_CONFIRMED:-false}" = "true" ] \
			&& [ "${PR_CHECKS_RUNS_READ:-}" = "true" ] && [ -n "${PR_CHECKS_RUNS_RAW_JSON:-}" ] \
			&& [ "${PR_CHECKS_RUNS_PENDING_LIVE:-0}" = "0" ] && [ -n "${REVIEW_FINAL_CI_WORKFLOW:-}" ] \
			&& declare -F _merge_lease_ready_grant_enabled >/dev/null 2>&1 && _merge_lease_ready_grant_enabled; then
			# The `blocking` path with no blocking run ids cannot be bound to
			# the cancelled runs: fail closed to today's final_ci_failed.
			if [ "${PR_CHECKS_LAST_REASON:-}" = "blocking" ]; then
				elig_cancel_blocking="${PR_CHECKS_LAST_BLOCKING_RUN_IDS:-}"
				[ -n "${elig_cancel_blocking}" ] || elig_cancel_usable=0
			elif [ "${PR_CHECKS_LAST_CI_STATE:-}" = "failure" ]; then
				# Issue #12227: on the named-check path the failed check is
				# bound to PR_CHECKS_RUNS_IDS (runs of AUTO_MERGE_WAIT_WORKFLOWS
				# on this head), so every bound run must be one of the
				# cancelled final-CI runs; none bound fails closed.
				elig_cancel_blocking="$(printf '%s' "${PR_CHECKS_RUNS_IDS:-}" | tr ',' '\n' | awk 'NF { print $0 ":bound" }')"
				[ -n "${elig_cancel_blocking}" ] || elig_cancel_usable=0
			else
				elig_cancel_usable=0
			fi
			if [ "${elig_cancel_usable}" = 1 ]; then
				if _merge_lease_final_ci_cancelled_retry_ok "${PR_CHECKS_RUNS_RAW_JSON}" "${elig_head}" "${REVIEW_FINAL_CI_WORKFLOW}" "${elig_cancel_blocking}"; then
					MERGE_LEASE_CI_ACTIVE="false"
					MERGE_LEASE_HEAD_LAST_RUN_COMPLETED_EPOCH="${PR_CHECKS_RUNS_LAST_COMPLETED_EPOCH:-0}"
					[[ "${MERGE_LEASE_HEAD_LAST_RUN_COMPLETED_EPOCH}" =~ ^[0-9]+$ ]] || MERGE_LEASE_HEAD_LAST_RUN_COMPLETED_EPOCH=0
					# shellcheck disable=SC2034  # read by review_merge_train.sh
					MERGE_LEASE_FINAL_CI_CANCELLED_HELD="true"
					# Issue #12227: one line per PR head per process.
					if [ -z "${_MERGE_LEASE_FINAL_CI_CANCELLED_LOGGED["${elig_pr}:${elig_head}"]+x}" ]; then
						_MERGE_LEASE_FINAL_CI_CANCELLED_LOGGED["${elig_pr}:${elig_head}"]=1
						echo "MERGE_LEASE pr=${elig_pr} base=${elig_base:--} mode=tick outcome=held reason=final_ci_cancelled" >&2
					fi
					return 0
				fi
			fi
		fi
		MERGE_LEASE_INELIGIBLE_REASON="final_ci_failed"
		return 1
	fi
	# Issue #10963: a holder whose final-CI run on this head is still running
	# but already holds a failed job (not `lint` or `final-ci-failed`) cannot
	# merge on this head, so free the lease now instead of when the run
	# concludes. The run itself keeps going, so review still gets the full
	# list of failing tests through the existing final-ci-failed job. Holders
	# only (<hold_since_epoch> given); every unclear read keeps the holder.
	if [ -n "${elig_since}" ] && [ "${PR_CHECKS_WAIT_OUTCOME:-}" = "timeout" ] \
		&& [ "${PR_CHECKS_RUNS_READ:-}" = "true" ] && [ "${PR_CHECKS_RUNS_PENDING_LIVE:-0}" -gt 0 ] \
		&& _merge_lease_early_job_failure_release_enabled \
		&& PR_CHECKS_REPOSITORY="${elig_repo}" _merge_lease_final_ci_job_failed "${elig_pr}" "${elig_head}"; then
		MERGE_LEASE_INELIGIBLE_REASON="final_ci_job_failed"
		MERGE_LEASE_CI_ACTIVE="true"
		echo "MERGE_LEASE pr=${elig_pr} base=${elig_base:--} mode=tick outcome=revoked reason=final_ci_job_failed run=${MERGE_LEASE_EARLY_FAIL_RUN} job=${MERGE_LEASE_EARLY_FAIL_JOB}" >&2
		return 1
	fi
	case "${PR_CHECKS_WAIT_OUTCOME:-}" in
		ok|allow_all|timeout)
			if [ "${PR_CHECKS_RUNS_READ:-}" = "true" ] && [ "${PR_CHECKS_RUNS_PENDING_LIVE:-0}" -gt 0 ]; then
				MERGE_LEASE_CI_ACTIVE="true"
			elif [ "${PR_CHECKS_WAIT_OUTCOME}" = "timeout" ] && [ "${PR_CHECKS_LAST_PENDING:-0}" -gt 0 ]; then
				MERGE_LEASE_CI_ACTIVE="true"
			elif [ "${PR_CHECKS_RUNS_READ:-}" = "true" ]; then
				MERGE_LEASE_CI_ACTIVE="false"
			fi
			# Issue #11263: outputs for the tick's idle test (no extra call).
			if [ "${PR_CHECKS_RUNS_READ:-}" = "true" ]; then
				MERGE_LEASE_HEAD_LAST_RUN_COMPLETED_EPOCH="${PR_CHECKS_RUNS_LAST_COMPLETED_EPOCH:-0}"
				[[ "${MERGE_LEASE_HEAD_LAST_RUN_COMPLETED_EPOCH}" =~ ^[0-9]+$ ]] || MERGE_LEASE_HEAD_LAST_RUN_COMPLETED_EPOCH=0
			fi
			if [ -n "${elig_since}" ] && [ "${MERGE_LEASE_GATE_CONFIRMED}" = "true" ] \
				&& [ "${PR_CHECKS_WAIT_OUTCOME}" = "ok" ] \
				&& [[ "${PR_CHECKS_LAST_TOTAL:-}" =~ ^[0-9]+$ ]] && [ "${PR_CHECKS_LAST_TOTAL}" -gt 0 ] \
				&& [ "${PR_CHECKS_RUNS_READ:-}" = "true" ] && [ "${PR_CHECKS_RUNS_PENDING_LIVE:-0}" -eq 0 ]; then
				# shellcheck disable=SC2034  # output for the tick's idle test (documented above)
				case "${PR_CHECKS_LAST_CI_NAME:-}" in
					none) MERGE_LEASE_REQUIRED_CHECKS_GREEN="true" ;;
					"") ;;
					*) [ "${PR_CHECKS_LAST_CI_STATE:-}" != "success" ] || MERGE_LEASE_REQUIRED_CHECKS_GREEN="true" ;;
				esac
			fi
			;;
	esac
	return 0
}

# Merge-lease ready-first grant (issue #10098, Phase 1 of
# docs/plans/merge-lease-short-critical-section-plan.md). The tick grants a
# slot only to a waiter that can merge now, and releases a holder that
# conflicts with its base once per PR while another waiter is ready.
# Switches (each default true; only a case-insensitive `false` turns it off;
# the defaults live here too, so a helper run without the workflow env lines
# behaves the same): MERGE_LEASE_READY_GRANT_ENABLED (readiness check at
# grant time, ready_fallback) and MERGE_LEASE_CONFLICT_RELEASE_ENABLED
# (released_conflict). Rollback: set both to false.
_merge_lease_ready_grant_enabled()
{
	case "$(printf '%s' "${MERGE_LEASE_READY_GRANT_ENABLED:-true}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')" in
		false) return 1 ;;
	esac
	return 0
}

_merge_lease_conflict_release_enabled()
{
	case "$(printf '%s' "${MERGE_LEASE_CONFLICT_RELEASE_ENABLED:-true}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')" in
		false) return 1 ;;
	esac
	return 0
}

# Merge-lease queue ready-only (issue #11420; Refs #11342, #11057, #10098).
# The tick hands a waiter its readiness check found not ready for a reason the
# lease cannot wait out (red ci/final, a conflict, or a ci/final it could
# not dispatch this tick) back to the path that fixes it:
# it removes ai:merge-lease-wait, and the review / final-CI sweep picks the PR
# up (scripts/review_merge_train.sh, _mt_merge_lease_not_ready_handback).
# MERGE_LEASE_QUEUE_READY_ONLY_ENABLED defaults to true here (section 8);
# only a case-insensitive `false` turns it off and keeps every not-ready
# waiter labelled, as before.
_merge_lease_queue_ready_only_enabled()
{
	case "$(printf '%s' "${MERGE_LEASE_QUEUE_READY_ONLY_ENABLED:-true}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')" in
		false) return 1 ;;
	esac
	return 0
}

# The label the pre-push acceptance gate sets on a PR whose acceptance tests
# are unmet (scripts/label_helpers.sh; scripts/review_autofix_step_prepush_test_gate.sh).
# Issue #11779: _merge_lease_not_ready_class no longer reads it; the name is
# kept for compatibility.
_MERGE_LEASE_ACCEPTANCE_UNMET_LABEL="ai:acceptance-unmet"

# _merge_lease_not_ready_class <labels_nl> <not_ready_reason> <final_ci_state>
# <head_repo> <repo> (issue #11420): the hand-back class of a waiter
# _merge_lease_pr_ready found not ready, from data the tick already holds (no
# API call; always returns 0). Prints one of conflict, final_ci_failed,
# final_ci_missing, or nothing (keep the label, as before):
# - reason not_mergeable -> conflict;
# - reason final_ci_pending with state failure|error -> final_ci_failed;
# - reason final_ci_pending with state absent and a same-repo head ->
#   final_ci_missing (a fork head keeps its only route, the idle fallback);
# - anything else (a pending ci/final run, unknown or empty input) -> nothing.
# Issue #11779: ai:acceptance-unmet is advisory, not a merge gate, and the tick
# classifies only waiters whose head gate is confirmed (review already approved
# this head), so a labelled waiter is classified by its real reason like any
# other. The class acceptance_unmet is no longer produced; <labels_nl> is still
# accepted (unused) so the callers do not change.
_merge_lease_not_ready_class()
{
	# shellcheck disable=SC2034  # nrc_labels: kept argument, unused since #11779
	local nrc_labels="${1:-}" nrc_reason="${2:-}" nrc_state="${3:-}" nrc_head_repo="${4:-}" nrc_repo="${5:-}"
	case "${nrc_reason}" in
		not_mergeable)
			echo "conflict"
			;;
		final_ci_pending)
			case "${nrc_state}" in
				failure|error) echo "final_ci_failed" ;;
				absent)
					if [ -n "${nrc_repo}" ] && [ "${nrc_head_repo,,}" = "${nrc_repo,,}" ]; then
						echo "final_ci_missing"
					fi
					;;
			esac
			;;
	esac
	return 0
}

# The label a holder gets when it is released for a conflict
# (MERGE_LEASE_CONFLICT_RELEASED_LABEL, default ai:merge-lease-conflict-released).
# A value longer than 50 characters or holding a comma or a control character
# (newline included) prints the default. No API call.
_merge_lease_conflict_released_label()
{
	local crl_label="${MERGE_LEASE_CONFLICT_RELEASED_LABEL:-ai:merge-lease-conflict-released}"
	if [ "${#crl_label}" -gt 50 ] || [[ "${crl_label}" == *,* ]] || [[ "${crl_label}" =~ [[:cntrl:]] ]]; then
		crl_label="ai:merge-lease-conflict-released"
	fi
	printf '%s\n' "${crl_label}"
}

# _merge_lease_has_conflict_released_label <labels_nl>: 0 when a line of
# <labels_nl> (newline-separated names from the listing) is the conflict-
# released label (whole line, case-insensitive). No API call.
_merge_lease_has_conflict_released_label()
{
	[ -n "${1:-}" ] || return 1
	grep -Fxiq -- "$(_merge_lease_conflict_released_label)" <<<"${1}" 2>/dev/null
}

# _merge_lease_pr_mergeable <pr> [<head_sha>]: sets MERGE_LEASE_PR_MERGEABLE
# to true|false|null|unknown and MERGE_LEASE_PR_MERGEABLE_STATE to the PR's
# mergeable_state ([a-z_] only; empty when unknown). A failed read, a response
# that is not an object, or a head other than <head_sha> gives unknown.
# Always returns 0 (fail-open). API: one `GET pulls/<pr>`.
_merge_lease_pr_mergeable()
{
	local mg_pr="${1:-}" mg_head="${2:-}" mg_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" mg_json mg_fields
	local mg_val="" mg_state="" mg_sha=""
	MERGE_LEASE_PR_MERGEABLE="unknown"
	MERGE_LEASE_PR_MERGEABLE_STATE=""
	[[ "${mg_pr}" =~ ^[1-9][0-9]*$ ]] || return 0
	[[ "${mg_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || return 0
	# The open-PR listing (_mt_list_open_prs) does not carry `mergeable`, so
	# this is the only per-PR read of the readiness check; callers make it only
	# for a candidate that passed every cheaper check (section 14).
	mg_json="$(gh_retry _safe_gh_jq "repos/${mg_repo}/pulls/${mg_pr}" 2>/dev/null)" || return 0
	mg_fields="$(jq -r 'if type == "object" then
		"\(if .mergeable == true then "true" elif .mergeable == false then "false" elif .mergeable == null then "null" else "unknown" end) \((.mergeable_state // "") | tostring | gsub("[^a-z_]"; "") | if . == "" then "-" else .[0:40] end) \((.head.sha // "-") | tostring | gsub("[^0-9a-f]"; "") | if . == "" then "-" else . end)"
		else empty end' <<< "${mg_json}" 2>/dev/null | tail -n1)" || return 0
	read -r mg_val mg_state mg_sha <<< "${mg_fields}"
	if [[ "${mg_head}" =~ ^[0-9a-f]{40}$ ]] && [ "${mg_sha}" != "${mg_head}" ]; then
		return 0
	fi
	case "${mg_val}" in
		true|false|null) MERGE_LEASE_PR_MERGEABLE="${mg_val}" ;;
		*) return 0 ;;
	esac
	[ "${mg_state:--}" = "-" ] || MERGE_LEASE_PR_MERGEABLE_STATE="${mg_state}"
	return 0
}

# _merge_lease_pr_ready <pr> <head_sha> <base>
# Called only for a waiter _merge_lease_pr_eligible accepted with
# MERGE_LEASE_GATE_CONFIRMED=true. 0 when the waiter is ready or a read fails
# (fail-open); 1 with MERGE_LEASE_NOT_READY_REASON=final_ci_pending|not_mergeable.
# - ci/final (only when REVIEW_FINAL_CI_WORKFLOW is set): the newest
#   `ci/final` status (any creator) in the statuses response
#   _merge_lease_pr_eligible kept for this head (no new call). success passes;
#   absent, pending, failure or error gives final_ci_pending. A response for
#   another head, or a jq failure, skips the check. MERGE_LEASE_FINAL_CI_STATE
#   is that state (empty when not checked).
# - Mergeability: _merge_lease_pr_mergeable (one `GET pulls/<pr>`, only when
#   ci/final passed). mergeable == false or mergeable_state == dirty gives
#   not_mergeable; null, true and unknown pass.
_merge_lease_pr_ready()
{
	local rdy_pr="${1:-}" rdy_head="${2:-}" rdy_final=""
	MERGE_LEASE_NOT_READY_REASON=""
	MERGE_LEASE_FINAL_CI_STATE=""
	[[ "${rdy_pr}" =~ ^[1-9][0-9]*$ ]] || return 0
	[[ "${rdy_head}" =~ ^[0-9a-f]{40}$ ]] || return 0
	if [ -n "${REVIEW_FINAL_CI_WORKFLOW:-}" ] && [ -n "${MERGE_LEASE_ELIGIBLE_STATUSES_JSON:-}" ] \
		&& [ "${MERGE_LEASE_ELIGIBLE_STATUSES_HEAD:-}" = "${rdy_head}" ]; then
		# Newest first, as the head-gate read.
		if rdy_final="$(jq -r '[ .[] | select(type == "object" and .context == "ci/final") ][0] | if . == null then "absent" else ((.state // "") | tostring) end' <<< "${MERGE_LEASE_ELIGIBLE_STATUSES_JSON}" 2>/dev/null)"; then
			case "${rdy_final}" in
				success) MERGE_LEASE_FINAL_CI_STATE="success" ;;
				absent|pending|failure|error)
					MERGE_LEASE_FINAL_CI_STATE="${rdy_final}"
					MERGE_LEASE_NOT_READY_REASON="final_ci_pending"
					return 1
					;;
			esac
		fi
	fi
	_merge_lease_pr_mergeable "${rdy_pr}" "${rdy_head}" || true
	if [ "${MERGE_LEASE_PR_MERGEABLE:-unknown}" = "false" ] || [ "${MERGE_LEASE_PR_MERGEABLE_STATE:-}" = "dirty" ]; then
		MERGE_LEASE_NOT_READY_REASON="not_mergeable"
		return 1
	fi
	return 0
}

# _merge_lease_direct_ready <pr> <base> <head> [<pulls_json>]
# Issue #10317 (Refs #10098): the ready-first rule on the path that takes a
# free slot directly (_merge_lease_gate ... update ready_first, passed only by
# _pr_base_fresh_for_merge's overlap branch). A PR whose head gate is green
# but whose head has no `ci/final` success gets its full final CI dispatched
# and waits without a slot, so the update head's final CI can then take the
# delta / sync-quick arm instead of approved_head_not_full_green.
# 0 = proceed (acquire as before), 1 = wait (MERGE_LEASE_REASON=final_ci_pending).
# Inactive (0, no call): MERGE_LEASE_READY_GRANT_ENABLED off, an empty
# REVIEW_FINAL_CI_WORKFLOW, an invalid PR / head / repo, or a head whose CI
# wiring is not known to be current: the freshness side channel must be for
# this head (PR_BASE_FRESHNESS_HEAD_SHA) and list the base-side paths
# (PR_BASE_FRESHNESS_BASE_PATHS, not __truncated__) without
# .github/workflows/<REVIEW_FINAL_CI_WORKFLOW>. A wiring-behind head cannot
# get a valid `ci/final`, so it acquires and updates as before.
# One `GET commits/<head>/statuses` read (no listing carries statuses; the
# tick's read runs in another job). Fail-open: a failed read or a response
# that is not an array proceeds. The newest ai-review/head-gate must be
# `success` (any creator), else proceed (the tick's fail-open grant covers an
# unconfirmed gate). Newest `ci/final`: success proceeds; pending, failure
# and error wait without a dispatch (as _merge_lease_pr_ready treats them: a
# red head goes back to review/autofix through the final-CI hand-back, and
# holding the slot for it would run the full suite on the update head);
# absent waits and calls _pr_ensure_final_ci once for a same-repo head (its
# runs read dedupes repeat calls: outcome=exists). A head known to be on a
# fork proceeds (acquires as before): nothing in the pipeline dispatches a
# final CI for a fork head, so the wait could only end through the tick's
# idle fallback. When the ensure call cannot start the run (fails,
# outcome=dispatch_failed, which includes a fork head found by its own PR
# read, or outcome=deferred for a wiring-behind head) the PR also proceeds
# (fail-open). The ensure call runs with
# PR_FINAL_CI_WIRING_NO_UPDATE=true, so it never re-enters the lease gate.
# Sets MERGE_LEASE_FINAL_CI_STATE (empty when not checked).
_merge_lease_direct_ready()
{
	local drd_pr="${1:-}" drd_head="${3:-}" drd_pulls="${4:-}"
	local drd_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" drd_wf="${REVIEW_FINAL_CI_WORKFLOW:-}"
	local drd_statuses="" drd_states="" drd_gate="" drd_final="" drd_row="" drd_ref="" drd_head_repo=""
	MERGE_LEASE_FINAL_CI_STATE=""
	_merge_lease_ready_grant_enabled || return 0
	[ -n "${drd_wf}" ] || return 0
	[[ "${drd_wf}" =~ ^[A-Za-z0-9._-]+\.ya?ml$ ]] || return 0
	[[ "${drd_pr}" =~ ^[1-9][0-9]*$ ]] || return 0
	[[ "${drd_head}" =~ ^[0-9a-f]{40}$ ]] || return 0
	[[ "${drd_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] && [[ "${drd_repo}" != *..* ]] || return 0
	[ "${PR_BASE_FRESHNESS_HEAD_SHA:-}" = "${drd_head}" ] || return 0
	[ -n "${PR_BASE_FRESHNESS_BASE_PATHS:-}" ] && [ "${PR_BASE_FRESHNESS_BASE_PATHS}" != "__truncated__" ] || return 0
	if grep -Fxq -- ".github/workflows/${drd_wf}" <<<"${PR_BASE_FRESHNESS_BASE_PATHS}"; then
		return 0
	fi
	drd_statuses="$(gh_retry _safe_gh_jq "repos/${drd_repo}/commits/${drd_head}/statuses?per_page=100" 2>/dev/null)" || return 0
	# Newest first, as the head-gate read of _merge_lease_pr_eligible.
	drd_states="$(jq -r 'def newest($c): ([ .[] | select(type == "object" and .context == $c) ][0] // {}) | ((.state // "absent") | tostring | gsub("[^a-z]"; "")) | if . == "" then "absent" else . end;
		if type == "array" then "\(newest("ai-review/head-gate")) \(newest("ci/final"))" else empty end' <<< "${drd_statuses}" 2>/dev/null | tail -n1)" || return 0
	read -r drd_gate drd_final <<< "${drd_states}"
	[ "${drd_gate}" = "success" ] || return 0
	case "${drd_final}" in
		absent|pending|failure|error) MERGE_LEASE_FINAL_CI_STATE="${drd_final}" ;;
		success) MERGE_LEASE_FINAL_CI_STATE="${drd_final}"; return 0 ;;
		*) return 0 ;;
	esac
	if [ "${drd_final}" = "absent" ]; then
		drd_row="$(jq -r --argjson n "${drd_pr}" '[ .[]? | if type == "array" then .[] else . end | select(type == "object" and .number == $n) ][0]
			| if . == null then "" else "\((.head.ref // "") | tostring | gsub(":"; "")):\((.head.repo.full_name // "") | tostring | gsub(":"; ""))" end' <<< "${drd_pulls:-[]}" 2>/dev/null | tail -n1)" || drd_row=""
		if [ -n "${drd_row}" ]; then
			# `:` is not valid in a ref or a repository name, and a non-blank
			# IFS keeps an empty first field.
			IFS=':' read -r drd_ref drd_head_repo <<< "${drd_row}"
		fi
		if [ -n "${drd_head_repo}" ] && [ "${drd_head_repo}" != "${drd_repo}" ]; then
			echo "  [merge-lease] PR #${drd_pr}: the head branch is on a fork, where no final CI can be dispatched; taking the merge lease as before."
			return 0
		else
			# Unknown head repo: an empty ref makes _pr_ensure_final_ci read the
			# PR itself and refuse a fork head.
			if [ -z "${drd_head_repo}" ]; then
				drd_ref=""
			elif [ -z "${drd_ref}" ]; then
				drd_ref="${PR_CHECKS_HEAD_REF:-}"
			fi
			# Fail-open: a final CI that could not be started would never end
			# the wait, so the PR acquires as before. `deferred`
			# (ci_wiring_behind, the ensure call resolved a base the side
			# channel did not cover) starts no run either, and a wiring-behind
			# head cannot get a valid `ci/final`, so it also acquires and
			# updates as before. `exists` with reason `failure` (a failed full
			# run that never posted `ci/final`) is a red head and keeps
			# waiting, as failure/error above; the final-CI sweep's base sync
			# (scripts/review_final_ci_sweep.sh) and the tick's idle fallback
			# are its backstops.
			if ! PR_FINAL_CI_WIRING_NO_UPDATE=true _pr_ensure_final_ci "${drd_repo}" "${drd_pr}" "${drd_head}" "${drd_ref}" \
				|| [ "${PR_FINAL_CI_OUTCOME:-}" = "dispatch_failed" ] || [ "${PR_FINAL_CI_OUTCOME:-}" = "deferred" ]; then
				return 0
			fi
		fi
	fi
	MERGE_LEASE_REASON="final_ci_pending"
	return 1
}

# Issue #11087 (unblock fix-up for #10944): the merge-lease / final-CI
# deadlock. A PR under MERGE_LEASE_WAIT_LABEL whose head gate is green but
# whose head has no `ci/final` status waits for that status
# (_merge_lease_direct_ready), and only the overlap -> ready_first path ever
# starts the missing run. The standalone stall attempt_merge arm calls this
# only after _standalone_attempt_merge_required_checks refused the merge
# (base_not_fresh or checks_incomplete) with no final CI in flight; every
# path that runs today is left as it is.
#
#   _merge_lease_deadlock_has_wait_label <pr_json>
#   Returns 0 when the REST PR payload's labels ([{name}] or [name]) carry
#   MERGE_LEASE_WAIT_LABEL (default ai:merge-lease-wait). No API call.
_merge_lease_deadlock_has_wait_label()
{
	# Some jq builds exit 0 on empty input under -e; an empty payload is no label.
	[ -n "${1:-}" ] || return 1
	printf '%s' "${1:-}" | jq -e --arg l "${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}" \
		'type == "object" and ([(.labels // [])[]? | if type == "object" then (.name // "") else . end] | index($l) != null)' >/dev/null 2>&1
}

# _merge_lease_deadlock_log <pr> <head>: one line from the side channels;
# action and reason keep only [a-z0-9_] (no forged workflow command).
_merge_lease_deadlock_log()
{
	local mldl_action mldl_reason
	mldl_action="$(printf '%s' "${MERGE_LEASE_DEADLOCK_ACTION:-none}" | tr -cd 'a-z0-9_')"
	mldl_reason="$(printf '%s' "${MERGE_LEASE_DEADLOCK_REASON:-unknown}" | tr -cd 'a-z0-9_')"
	echo "STALL_LEASE_DEADLOCK pr=${1:-unknown} head=${2:-unknown} action=${mldl_action:-none} reason=${mldl_reason:-unknown}"
}

#   _merge_lease_deadlock_kick <pr> <head_sha> <base_ref> <head_ref> <refusal_reason> <pr_json>
# Sets MERGE_LEASE_DEADLOCK_ACTION (base_sync|final_ci|none) and
# MERGE_LEASE_DEADLOCK_REASON. Returns 0 when the case is handled (progress
# made or under way: the caller does not count the refusal) and 1 otherwise
# (the caller counts it as today, so the recovery ladder still escalates).
# Prints one `STALL_LEASE_DEADLOCK pr= head= action= reason=` line once the
# PR is a candidate (valid input, refusal base_not_fresh|checks_incomplete,
# lease label present). Order:
#   1. no REVIEW_FINAL_CI_WORKFLOW (or invalid)  none/final_ci_workflow_unset  1
#   2. statuses: read failed / not an array      none/statuses_unavailable    1
#      newest ai-review/head-gate not success    none/gate_not_success        1
#      newest ci/final not absent                none/final_ci_status_<state> 1
#   3. checks_incomplete only, the arm's wait already ran _pr_ensure_final_ci
#      on this head (the arm resets PR_FINAL_CI_OUTCOME before that wait):
#      first, a refused dispatch the wait answered with a base update
#      (PR_FINAL_CI_REFUSED_UPDATE_OUTCOME updated|requested, whatever
#      PR_FINAL_CI_OUTCOME the update head's own ensure left)
#      base_sync/dispatch_refused_base_update 0;
#      dispatched none/final_ci_in_flight 0 (never a second dispatch);
#      deferred after a lease-gated CI-wiring update base_sync/ci_wiring_behind 0;
#      any other deferral none/final_ci_deferred 1;
#      any other dispatch_failed none/final_ci_dispatch_failed 1 (no second attempt)
#   3b. base_not_fresh whose freshness update this call was accepted
#      base_sync/freshness_update_accepted 0, before (and without) the runs read
#   4. final-CI runs (PR_FINAL_CI_JQ_DECISION_DEF): read_failed none/runs_unavailable 1;
#      in flight none/final_ci_in_flight 0; success none/final_ci_run_without_status 1;
#      failure none/final_ci_failed 1 (the final-CI hand-back owns a red head)
#   5. base_not_fresh: freshness's own lease-gated update this call accepted
#      base_sync/freshness_update_accepted 0, failed none/base_sync_failed 1;
#      no update (freshness failed closed, e.g. outcome unknown)
#      none/freshness_<outcome> 1. The kick never issues an update-branch
#      itself: a lease-waiting PR is updated only through _merge_lease_gate.
#   6. checks_incomplete: an empty head ref (fork or unconfirmed head, which
#      the arm blanks on purpose) none/head_ref_unavailable 1; otherwise
#      _pr_ensure_final_ci with the arm's head and base refs, in the same
#      update mode as the arm's wait (a CI-wiring-behind branch is updated
#      only through the lease gate; an e2e-smoke-test PR stays check-only):
#      dispatched final_ci/<reason> 0; deferred after a wiring update
#      base_sync/ci_wiring_behind 0; any other outcome none/final_ci_<outcome> 1.
# API (§14): one `GET commits/<head>/statuses` (the PR payload, the
# check-runs read and the runs listing the arm already made carry no commit
# statuses); one `GET actions/workflows/<wf>/runs?head_sha=` unless the
# checks_incomplete wait already read this head's runs
# (PR_CHECKS_RUNS_RAW_JSON); then _pr_ensure_final_ci's dispatch budget.
# Fail-closed for the budget: any failed read or write returns 1.
_merge_lease_deadlock_kick()
{
	local mldk_pr="${1:-}" mldk_head="${2:-}" mldk_base="${3:-}" mldk_ref="${4:-}" mldk_refusal="${5:-}" mldk_pr_json="${6:-}"
	local mldk_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" mldk_wf="${REVIEW_FINAL_CI_WORKFLOW:-}"
	local mldk_statuses="" mldk_states="" mldk_gate="" mldk_final="" mldk_runs="" mldk_decision="" mldk_no_update=""
	local mldk_wait_outcome="" mldk_wait_reason="" mldk_wait_wiring="" mldk_wait_refused_update=""
	MERGE_LEASE_DEADLOCK_ACTION="none"
	MERGE_LEASE_DEADLOCK_REASON=""
	[[ "${mldk_pr}" =~ ^[1-9][0-9]*$ ]] || return 1
	[[ "${mldk_head}" =~ ^[0-9a-f]{40}$ ]] || return 1
	[[ "${mldk_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] && [[ "${mldk_repo}" != *..* ]] || return 1
	case "${mldk_refusal}" in
		base_not_fresh|checks_incomplete) ;;
		*) return 1 ;;
	esac
	_merge_lease_deadlock_has_wait_label "${mldk_pr_json}" || return 1
	# Issue #12389: a PR the merge queue controller owns is not kicked.
	if _mc_owns_enabled 2>/dev/null && _mc_owns "${mldk_base}" \
		"$(jq -r 'if type == "object" then (.head.repo.full_name // .head_repo // "-") else "-" end' <<< "${mldk_pr_json:-null}" 2>/dev/null || echo -)" - - "${mldk_pr}" "${mldk_head}"; then
		echo "MERGE_CONTROLLER_STANDDOWN actor=lease_deadlock_kick pr=${mldk_pr}"
		MERGE_LEASE_DEADLOCK_REASON="merge_controller_owned"
		return 1
	fi
	# Only a checks_incomplete refusal follows the arm's reset of these side
	# channels and its wait; base_not_fresh returns before that reset, so
	# their values could belong to another PR and are not read.
	if [ "${mldk_refusal}" = "checks_incomplete" ]; then
		mldk_wait_outcome="${PR_FINAL_CI_OUTCOME:-}"
		mldk_wait_reason="${PR_FINAL_CI_REASON:-}"
		mldk_wait_wiring="${PR_FINAL_CI_WIRING_OUTCOME:-}"
		mldk_wait_refused_update="${PR_FINAL_CI_REFUSED_UPDATE_OUTCOME:-}"
	fi
	if [ -z "${mldk_wf}" ] || ! [[ "${mldk_wf}" =~ ^[A-Za-z0-9._-]+\.ya?ml$ ]]; then
		MERGE_LEASE_DEADLOCK_REASON="final_ci_workflow_unset"
		_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
		return 1
	fi
	# Same newest-first selection as _merge_lease_direct_ready.
	mldk_statuses="$(gh_retry _safe_gh_jq "repos/${mldk_repo}/commits/${mldk_head}/statuses?per_page=100" 2>/dev/null)" || mldk_statuses=""
	mldk_states="$(jq -r 'def newest($c): ([ .[] | select(type == "object" and .context == $c) ][0] // {}) | ((.state // "absent") | tostring | gsub("[^a-z]"; "")) | if . == "" then "absent" else . end;
		if type == "array" then "\(newest("ai-review/head-gate")) \(newest("ci/final"))" else empty end' <<< "${mldk_statuses}" 2>/dev/null | tail -n1)" || mldk_states=""
	if [ -z "${mldk_states}" ]; then
		MERGE_LEASE_DEADLOCK_REASON="statuses_unavailable"
		_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
		return 1
	fi
	read -r mldk_gate mldk_final <<< "${mldk_states}"
	if [ "${mldk_gate}" != "success" ]; then
		MERGE_LEASE_DEADLOCK_REASON="gate_not_success"
		_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
		return 1
	fi
	if [ "${mldk_final}" != "absent" ]; then
		MERGE_LEASE_DEADLOCK_REASON="final_ci_status_${mldk_final}"
		_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
		return 1
	fi
	# The wait's refused dispatch was answered with a base update
	# (_pr_final_ci_refused_base_update; read for checks_incomplete only, and
	# reset by the arm and by that helper, so it belongs to this head). On
	# `updated` that helper already ran _pr_ensure_final_ci on the update
	# head, which overwrote PR_FINAL_CI_OUTCOME / _REASON, so this side
	# channel alone decides: a base sync, never a second dispatch.
	if [ "${mldk_wait_refused_update}" = "updated" ] || [ "${mldk_wait_refused_update}" = "requested" ]; then
		MERGE_LEASE_DEADLOCK_ACTION="base_sync"
		MERGE_LEASE_DEADLOCK_REASON="dispatch_refused_base_update"
		_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
		return 0
	fi
	# The 0-minute wait can dispatch final CI and still return failed (the
	# arm marks in flight only for a timeout), and its runs listing predates
	# that dispatch: never dispatch a second time from that listing.
	case "${mldk_wait_outcome}" in
		dispatched)
			MERGE_LEASE_DEADLOCK_REASON="final_ci_in_flight"
			_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
			return 0
			;;
		deferred)
			if [ "${mldk_wait_reason}" = "ci_wiring_behind" ] && { [ "${mldk_wait_wiring}" = "updated" ] || [ "${mldk_wait_wiring}" = "requested" ]; }; then
				MERGE_LEASE_DEADLOCK_ACTION="base_sync"
				MERGE_LEASE_DEADLOCK_REASON="ci_wiring_behind"
				_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
				return 0
			fi
			MERGE_LEASE_DEADLOCK_REASON="final_ci_deferred"
			_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
			return 1
			;;
		dispatch_failed)
			# The wait already tried this head; a lost success response may
			# have started a run, so never try again this pass ("One
			# attempt" in _pr_ensure_final_ci). A refused dispatch answered
			# with a base update returned above; any other failure is
			# counted, as before.
			MERGE_LEASE_DEADLOCK_REASON="final_ci_dispatch_failed"
			_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
			return 1
			;;
	esac
	# base_not_fresh whose lease-gated freshness update this call accepted:
	# the head moves, so the old head's runs cannot change the outcome and a
	# failed runs read must not count a pass that made progress (§14: no read).
	if [ "${mldk_refusal}" = "base_not_fresh" ] && [ "${PR_BASE_FRESH_UPDATE_OUTCOME:-}" = "accepted" ]; then
		MERGE_LEASE_DEADLOCK_ACTION="base_sync"
		MERGE_LEASE_DEADLOCK_REASON="freshness_update_accepted"
		_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
		return 0
	fi
	# A checks_incomplete refusal means the wait just read this head's runs.
	if [ "${mldk_refusal}" = "checks_incomplete" ] && [ "${PR_CHECKS_RUNS_READ:-}" = "true" ] && [ -n "${PR_CHECKS_RUNS_RAW_JSON:-}" ]; then
		mldk_runs="${PR_CHECKS_RUNS_RAW_JSON}"
	else
		mldk_runs="$(gh_retry _safe_gh_jq "repos/${mldk_repo}/actions/workflows/${mldk_wf}/runs?head_sha=${mldk_head}&per_page=20" 2>/dev/null)" || mldk_runs=""
	fi
	mldk_decision="$(printf '%s' "${mldk_runs}" | jq -r --arg path ".github/workflows/${mldk_wf}" --arg sha "${mldk_head}" "${PR_FINAL_CI_JQ_DECISION_DEF}"' _pr_final_ci_decision' 2>/dev/null | tail -n1)" || mldk_decision=""
	case "${mldk_decision}" in
		"exists in_flight")
			MERGE_LEASE_DEADLOCK_REASON="final_ci_in_flight"
			_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
			return 0
			;;
		"exists success")
			MERGE_LEASE_DEADLOCK_REASON="final_ci_run_without_status"
			_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
			return 1
			;;
		"exists failure")
			MERGE_LEASE_DEADLOCK_REASON="final_ci_failed"
			_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
			return 1
			;;
		"dispatch "*) ;;
		*)
			MERGE_LEASE_DEADLOCK_REASON="runs_unavailable"
			_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
			return 1
			;;
	esac
	if [ "${mldk_refusal}" = "base_not_fresh" ]; then
		case "${PR_BASE_FRESH_UPDATE_OUTCOME:-}" in
			accepted)
				MERGE_LEASE_DEADLOCK_ACTION="base_sync"
				MERGE_LEASE_DEADLOCK_REASON="freshness_update_accepted"
				_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
				return 0
				;;
			failed)
				MERGE_LEASE_DEADLOCK_REASON="base_sync_failed"
				_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
				return 1
				;;
		esac
		# No update this call: _pr_base_fresh_for_merge failed closed (it
		# updates only an overlap branch, and only under the merge lease). A
		# direct update-branch here would bypass the lease another PR may
		# hold, so the refusal is counted as before.
		MERGE_LEASE_DEADLOCK_REASON="freshness_${PR_BASE_FRESHNESS_OUTCOME:-unknown}"
		_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
		return 1
	fi
	# The arm blanks the head ref for a head it cannot confirm in this
	# repository; _pr_ensure_final_ci would re-read it and let a null
	# head.repo through, so nothing is dispatched (#9732 guard).
	if [ -z "${mldk_ref}" ]; then
		MERGE_LEASE_DEADLOCK_REASON="head_ref_unavailable"
		_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
		return 1
	fi
	# Both refs are passed, so _pr_ensure_final_ci makes no PR read and
	# cannot see the e2e-smoke-test label itself (its contract: such a
	# caller sets check-only mode). Otherwise the arm wait's mode.
	if printf '%s' "${mldk_pr_json}" | jq -e 'type == "object" and ([(.labels // [])[]? | if type == "object" then (.name // "") else . end] | index("e2e-smoke-test") != null)' >/dev/null 2>&1; then
		mldk_no_update="true"
	fi
	PR_FINAL_CI_OUTCOME=""
	PR_FINAL_CI_REASON=""
	PR_FINAL_CI_WIRING_OUTCOME=""
	PR_FINAL_CI_RUNS_JSON="${mldk_runs}" PR_FINAL_CI_BASE_REF="${mldk_base}" PR_FINAL_CI_WIRING_NO_UPDATE="${mldk_no_update}" \
		_pr_ensure_final_ci "${mldk_repo}" "${mldk_pr}" "${mldk_head}" "${mldk_ref}" || true
	if [ "${PR_FINAL_CI_OUTCOME:-}" = "dispatched" ]; then
		MERGE_LEASE_DEADLOCK_ACTION="final_ci"
		MERGE_LEASE_DEADLOCK_REASON="${PR_FINAL_CI_REASON:-no_run}"
		_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
		return 0
	fi
	if [ "${PR_FINAL_CI_OUTCOME:-}" = "deferred" ] && [ "${PR_FINAL_CI_REASON:-}" = "ci_wiring_behind" ] \
		&& { [ "${PR_FINAL_CI_WIRING_OUTCOME:-}" = "updated" ] || [ "${PR_FINAL_CI_WIRING_OUTCOME:-}" = "requested" ]; }; then
		MERGE_LEASE_DEADLOCK_ACTION="base_sync"
		MERGE_LEASE_DEADLOCK_REASON="ci_wiring_behind"
		_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
		return 0
	fi
	MERGE_LEASE_DEADLOCK_REASON="final_ci_${PR_FINAL_CI_OUTCOME:-unknown}"
	_merge_lease_deadlock_log "${mldk_pr}" "${mldk_head}"
	return 1
}

# _merge_lease_label_conflict_released <pr>: adds the conflict-released label
# (ensure_label_exists first when label_helpers.sh is loaded). Returns the
# label POST's exit code; a failure prints one ::warning:: line. The tick
# releases a conflicting holder only after this succeeded (at most one
# release per PR).
_merge_lease_label_conflict_released()
{
	local lcr_pr="${1:-}" lcr_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" lcr_label
	[[ "${lcr_pr}" =~ ^[1-9][0-9]*$ ]] || return 1
	[[ "${lcr_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || return 1
	lcr_label="$(_merge_lease_conflict_released_label)"
	if declare -F ensure_label_exists >/dev/null 2>&1; then
		ensure_label_exists "${lcr_label}" "${lcr_repo}" >/dev/null 2>&1 || true
	fi
	if GH_RETRY_IDEMPOTENT=true gh_retry _safe_gh_jq -X POST "repos/${lcr_repo}/issues/${lcr_pr}/labels" \
		-f "labels[]=${lcr_label}" >/dev/null 2>&1; then
		return 0
	fi
	echo "::warning::MERGE_LEASE pr=${lcr_pr} outcome=label_failed reason=conflict_released_label (the holder keeps its slot this tick)"
	return 1
}

# _merge_lease_unlabel_conflict_released <pr>: removes the conflict-released
# label again (best effort, always returns 0). The tick calls it when the
# release write after a successful label POST failed or lost the race, so a
# holder that was never released does not keep the one-time marker (D6).
_merge_lease_unlabel_conflict_released()
{
	local ucr_pr="${1:-}" ucr_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	[[ "${ucr_pr}" =~ ^[1-9][0-9]*$ ]] || return 0
	[[ "${ucr_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || return 0
	gh_retry _safe_gh_jq -X DELETE "repos/${ucr_repo}/issues/${ucr_pr}/labels/$(_merge_lease_conflict_released_label | jq -sRr 'rtrimstr("\n") | @uri')" >/dev/null 2>&1 || true
	return 0
}

# _merge_lease_skips_effective <skips> <pulls_json> <candidate> (issue #9983,
# G5 in the update-mode gates): sets MERGE_LEASE_SKIPS_EFFECTIVE to <skips>
# without each soft entry (_merge_lease_skip_is_soft) whose PR is open in
# <pulls_json> on the entry head, is <candidate> or carries
# MERGE_LEASE_WAIT_LABEL, and whose newest ai-review/head-gate status on that
# head is `success` created by the pipeline login. Hard entries always stay.
# Runs in the caller's shell (not $(...)) so the login cache persists.
# API: none when no soft entry qualifies; otherwise one `GET user` per
# process and token (cached in _MERGE_LEASE_GATE_LOGIN and the token-keyed
# PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE) and at most 10 commit-statuses
# reads per call (entries past the cap stay). Fail-closed for the skip: a
# failed login or statuses read keeps the entry (today's rule). Returns 0.
# Issue #11342: an entry of a PR other than <candidate> is dropped only when
# the tick could grant that PR, so a parked PR never blocks the queue:
# (a) a PR whose listing labels match a configured hold label
# (_merge_lease_hold_labels) keeps its entry, decided before any read (a hold
# label costs no API read), and so does a PR whose listing title carries
# `[skip ai]` (the tick's skip_ai refusal); (b) with MERGE_LEASE_READY_GRANT_ENABLED on and
# REVIEW_FINAL_CI_WORKFLOW non-empty, a PR whose newest `ci/final` status in
# the same statuses response is not `success` (absent, pending, failure,
# error, or a jq failure) keeps its entry, as _merge_lease_pr_ready decides.
# No extra API call. The candidate keeps the rule above (its own final-CI
# wait is _merge_lease_direct_ready's).
_MERGE_LEASE_GATE_LOGIN=""
_merge_lease_skips_effective()
{
	local eff_skips="${1:-}" eff_pulls="${2:-}" eff_cand="${3:-}" eff_label="${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}"
	local eff_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" eff_rows eff_entry eff_pair eff_head eff_reads=0
	local eff_statuses eff_gate eff_login="" eff_drop="" eff_token_fp=""
	local eff_hold_list="" eff_held="" eff_hnum eff_hlabels eff_num eff_final eff_hskip
	MERGE_LEASE_SKIPS_EFFECTIVE="${eff_skips}"
	[ -n "${eff_skips}" ] || return 0
	[[ "${eff_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || return 0
	eff_rows="$(jq -r --arg l "${eff_label}" --arg c "${eff_cand}" '[ .[]? | if type == "array" then .[] else . end | select(type == "object")
		| ((if (.head | type) == "object" then .head.sha else .head_sha end) // "" | tostring) as $hs
		| select(((.number // "") | tostring) == $c or ([ (.labels // [])[] | if type == "object" then .name else . end ] | index($l) != null))
		| "\(.number):\($hs)" ] | .[]' <<< "${eff_pulls}" 2>/dev/null)" || eff_rows=""
	[ -n "${eff_rows}" ] || return 0
	# Issue #11342 (a): the open, wait-labelled, non-candidate PRs that carry
	# a hold label, or a `[skip ai]` title (case-insensitive, as
	# _merge_lease_pr_eligible's skip_ai refusal), from the listing already
	# passed in (no call).
	eff_hold_list="$(_merge_lease_hold_labels)"
	while IFS=$'\t' read -r eff_hnum eff_hskip eff_hlabels; do
		[[ "${eff_hnum}" =~ ^[1-9][0-9]*$ ]] || continue
		if [ "${eff_hskip}" = "1" ] || { [ -n "${eff_hold_list}" ] \
			&& _merge_lease_hold_label_match "$(printf '%s' "${eff_hlabels}" | tr ',' '\n')" "${eff_hold_list}" >/dev/null; }; then
			eff_held+="${eff_hnum}"$'\n'
		fi
	done < <(jq -r --arg l "${eff_label}" --arg c "${eff_cand}" '[ .[]? | if type == "array" then .[] else . end | select(type == "object")
		| [ (.labels // [])[] | if type == "object" then .name else . end | tostring | gsub("[\t\n\r,]"; "") ] as $ls
		| select(((.number // "") | tostring) != $c and ($ls | index($l) != null))
		| (if ((.title // "") | tostring | ascii_downcase | contains("[skip ai]")) then "1" else "0" end) as $sk
		| "\(.number)\t\($sk)\t\($ls | join(","))" ] | .[]' <<< "${eff_pulls}" 2>/dev/null)
	while IFS= read -r eff_entry; do
		_merge_lease_skip_is_soft "${eff_entry}" || continue
		eff_pair="${eff_entry%%:*}:$(printf '%s' "${eff_entry#*:}" | cut -d: -f1)"
		grep -Fxq -- "${eff_pair}" <<<"${eff_rows}" || continue
		eff_num="${eff_entry%%:*}"
		if [ "${eff_num}" != "${eff_cand}" ] && [ -n "${eff_held}" ] && grep -Fxq -- "${eff_num}" <<<"${eff_held}"; then
			continue
		fi
		[ "${eff_reads}" -lt 10 ] || break
		if [ -z "${eff_login}" ]; then
			# Once per call, from the token-keyed login cache of the head-gate
			# supersede check (PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE), so a token
			# switch reads the login again and one token reads `user` once.
			eff_token_fp="$(printf '%s|%s' "${GH_TOKEN:-}" "${GITHUB_TOKEN:-}" | sha256sum 2>/dev/null | cut -c1-64)"
			if [ -n "${eff_token_fp}" ] && [ "${PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE_KEY:-}" = "${eff_token_fp}" ]; then
				eff_login="${PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE:-}"
			fi
			if [ -z "${eff_login}" ]; then
				eff_login="$(gh_retry _safe_gh_jq user 2>/dev/null | jq -r 'if type == "object" then (.login // "") else "" end' 2>/dev/null | tail -n1)" || eff_login=""
				if [ -n "${eff_token_fp}" ] && [[ "${eff_login}" =~ ^[A-Za-z0-9][A-Za-z0-9-]*(\[bot\])?$ ]]; then
					PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE="${eff_login}"
					PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE_KEY="${eff_token_fp}"
				fi
			fi
			eff_login="$(printf '%s' "${eff_login}" | tr '[:upper:]' '[:lower:]')"
			[[ "${eff_login}" =~ ^[a-z0-9][a-z0-9-]*(\[bot\])?$ ]] || return 0
			_MERGE_LEASE_GATE_LOGIN="${eff_login}"
		fi
		eff_head="${eff_pair#*:}"
		eff_reads=$((eff_reads + 1))
		eff_statuses="$(gh_retry _safe_gh_jq "repos/${eff_repo}/commits/${eff_head}/statuses?per_page=100" 2>/dev/null)" || continue
		eff_gate="$(jq -r '[ .[]? | select(type == "object" and .context == "ai-review/head-gate") ][0] | if . == null then "" else "\(.state) \((.creator.login // "") | ascii_downcase)" end' <<< "${eff_statuses}" 2>/dev/null)" || continue
		[ "${eff_gate}" = "success ${_MERGE_LEASE_GATE_LOGIN}" ] || continue
		# Issue #11342 (b): newest first, as _merge_lease_pr_ready's read.
		if [ "${eff_num}" != "${eff_cand}" ] && _merge_lease_ready_grant_enabled && [ -n "${REVIEW_FINAL_CI_WORKFLOW:-}" ]; then
			eff_final="$(jq -r '[ .[]? | select(type == "object" and .context == "ci/final") ][0] | if . == null then "absent" else ((.state // "") | tostring) end' <<< "${eff_statuses}" 2>/dev/null)" || continue
			[ "${eff_final}" = "success" ] || continue
		fi
		eff_drop+="${eff_entry}"$'\n'
	done < <(printf '%s\n' "${eff_skips}" | sed '/^$/d')
	[ -n "${eff_drop}" ] || return 0
	MERGE_LEASE_SKIPS_EFFECTIVE="$(printf '%s\n' "${eff_skips}" | sed '/^$/d' | grep -Fxv -f <(printf '%s' "${eff_drop}") || true)"
	return 0
}

# _merge_lease_waiter_recovery <pr> <head> <base_ref> <head_ref> (issue
# #11227): recovery for a merge-lease waiter parked on an unchanged head.
# The poller's standalone attempt_merge calls it on a lease_wait refusal
# (scripts/orchestrate_poll_process.sh,
# _standalone_attempt_merge_required_checks). Always returns 0.
# Off (no call, no write) with MERGE_LEASE_WAITER_RECOVERY_ENABLED off
# (_merge_lease_waiter_recovery_enabled) or an invalid PR / head / repo /
# base. One `GET commits/<head>/statuses` read (no read on that path carries
# statuses); a failed read or a non-array response does nothing. Then:
#   (a) head-gate `success` (any creator), `ci/final` absent, a valid
#       REVIEW_FINAL_CI_WORKFLOW and a non-empty <head_ref> (a fork or
#       unknown head gets no dispatch): calls _pr_ensure_final_ci once per
#       <pr>:<head> per process (_MERGE_LEASE_WAITER_RECOVERY_FCI_DONE; its
#       own runs read dedupes across polls: outcome=exists) with
#       PR_FINAL_CI_WIRING_NO_UPDATE=true, so it takes no lease and pushes no
#       head. Logs action=final_ci_<outcome> (or final_ci_failed).
#   (b) head-gate `success` created by the pipeline login (the token-keyed
#       PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE, else one `GET user`; a failed
#       read skips), `ci/final` `success`, and the later of the two
#       green-since times (oldest `created_at` of each context's current run
#       of `success` statuses; a re-posted `success` keeps it) at least
#       2 x _merge_lease_max_hold_seconds ago: reads
#       the lease record of <base_ref>; when <pr> is no holder and the newest
#       skip entry for <pr>:<head> is `expired_unparked` or
#       `revoked_idle_unparked`, rewrites exactly that `skip=` line (before
#       `paths:`) to `waiter_recovery` (soft) through _merge_lease_cas_commit
#       and logs action=softened, soften_lost_race (rc 3) or soften_failed
#       (any other rc, also a ::warning::). The tick then grants the slot
#       through its own eligibility and ready-first checks, and the grant
#       write turns the entry into the hard `waiter_recovered`, so a head is
#       recovered at most once while that marker is kept (the same 50-entry
#       cap residual as _merge_lease_skip_block's `_unparked` marker).
# One `MERGE_LEASE_WAITER_RECOVERY pr= head= action=` line per action taken;
# nothing is logged when no action applies.
_MERGE_LEASE_WAITER_RECOVERY_FCI_DONE=""
_merge_lease_waiter_recovery()
{
	local wr_pr="${1:-}" wr_head="${2:-}" wr_base="${3:-}" wr_ref="${4:-}"
	local wr_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" wr_wf="${REVIEW_FINAL_CI_WORKFLOW:-}"
	local wr_statuses="" wr_fields="" wr_gate="" wr_gate_login="" wr_gate_at="" wr_final="" wr_final_at=""
	local wr_outcome="" wr_login="" wr_token_fp="" wr_now="" wr_newest="" wr_hold="" wr_msg="" wr_cas_rc=0 wr_holder=""
	_merge_lease_waiter_recovery_enabled || return 0
	[[ "${wr_pr}" =~ ^[1-9][0-9]*$ ]] || return 0
	[[ "${wr_head}" =~ ^[0-9a-f]{40}$ ]] || return 0
	[[ "${wr_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] && [[ "${wr_repo}" != *..* ]] || return 0
	_merge_lease_valid_base "${wr_base}" || return 0
	# Issue #12389: a PR the merge queue controller owns is left to it.
	if _mc_owns_enabled 2>/dev/null && _mc_owns "${wr_base}" - - - "${wr_pr}" "${wr_head}"; then
		echo "MERGE_CONTROLLER_STANDDOWN actor=lease_waiter_recovery pr=${wr_pr}"
		return 0
	fi
	wr_statuses="$(gh_retry _safe_gh_jq "repos/${wr_repo}/commits/${wr_head}/statuses?per_page=100" 2>/dev/null)" || return 0
	# Newest first, as in _merge_lease_direct_ready. Fields: gate state,
	# gate creator login (lowercased, `-` when empty), gate green-since epoch,
	# ci/final state, ci/final green-since epoch (0 when absent or invalid).
	# Green-since is the created_at of the oldest status in the unbroken
	# newest-first run of `success` statuses of that context, so a review or
	# judge run that re-posts `success` on the unchanged head does not restart
	# the 2 x hold window. Only the newest 100 statuses are read, so a longer
	# history can only make the window start later (the safe direction).
	# For the head-gate the run also ends at the first status whose creator
	# differs from the newest status's creator, so an older success posted by
	# another login cannot start the window of the pipeline's own success.
	wr_fields="$(jq -r 'def newest($c): ([ .[] | select(type == "object" and .context == $c) ][0] // {});
		def st: ((.state // "absent") | tostring | gsub("[^a-z]"; "")) | if . == "" then "absent" else . end;
		def at: ((.created_at // "") | tostring | (try fromdateiso8601 catch 0)) | floor;
		def who: ((.creator.login // "") | tostring | ascii_downcase) | if test("^[a-z0-9][a-z0-9-]*(\\[bot\\])?$") then . else "-" end;
		def since($c; $by): [ .[] | select(type == "object" and .context == $c) ] as $s
			| (([ range(0; $s | length) | select((($s[.].state // "") | tostring) != "success" or ($by and (($s[.] | who) != ($s[0] | who)))) ] | first) // ($s | length)) as $n
			| (if $n > 0 then $s[$n - 1] else {} end);
		if type == "array" then (newest("ai-review/head-gate") as $g | newest("ci/final") as $f
			| "\($g | st) \($g | who) \(since("ai-review/head-gate"; true) | at) \($f | st) \(since("ci/final"; false) | at)") else empty end' <<< "${wr_statuses}" 2>/dev/null | tail -n1)" || return 0
	[ -n "${wr_fields}" ] || return 0
	read -r wr_gate wr_gate_login wr_gate_at wr_final wr_final_at <<< "${wr_fields}"
	[ "${wr_gate}" = "success" ] || return 0
	[[ "${wr_gate_at}" =~ ^[0-9]+$ ]] || wr_gate_at=0
	[[ "${wr_final_at}" =~ ^[0-9]+$ ]] || wr_final_at=0
	# (a) Dispatch the missing final CI once per PR head.
	if [ "${wr_final}" = "absent" ]; then
		[[ "${wr_wf}" =~ ^[A-Za-z0-9._-]+\.ya?ml$ ]] || return 0
		[ -n "${wr_ref}" ] || return 0
		if grep -Fxq -- "${wr_pr}:${wr_head}" <<< "${_MERGE_LEASE_WAITER_RECOVERY_FCI_DONE}"; then
			return 0
		fi
		_MERGE_LEASE_WAITER_RECOVERY_FCI_DONE+="${wr_pr}:${wr_head}"$'\n'
		PR_FINAL_CI_OUTCOME=""
		if PR_FINAL_CI_WIRING_NO_UPDATE=true _pr_ensure_final_ci "${wr_repo}" "${wr_pr}" "${wr_head}" "${wr_ref}"; then
			wr_outcome="$(printf '%s' "${PR_FINAL_CI_OUTCOME:-}" | tr -cd 'a-z_')"
		fi
		[ -n "${wr_outcome}" ] || wr_outcome="failed"
		echo "MERGE_LEASE_WAITER_RECOVERY pr=${wr_pr} head=${wr_head} action=final_ci_${wr_outcome}"
		return 0
	fi
	# (b) Make a parked `*_unparked` entry soft once.
	[ "${wr_final}" = "success" ] || return 0
	[ "${wr_gate_at}" -gt 0 ] && [ "${wr_final_at}" -gt 0 ] || return 0
	wr_now="$(date -u +%s 2>/dev/null)"
	[[ "${wr_now}" =~ ^[0-9]+$ ]] || return 0
	wr_hold="$(_merge_lease_max_hold_seconds)"
	[[ "${wr_hold}" =~ ^[0-9]+$ ]] || return 0
	[ "${wr_gate_at}" -ge "${wr_final_at}" ] || wr_gate_at="${wr_final_at}"
	[ $((wr_now - wr_gate_at)) -ge $((2 * wr_hold)) ] || return 0
	wr_token_fp="$(printf '%s|%s' "${GH_TOKEN:-}" "${GITHUB_TOKEN:-}" | sha256sum 2>/dev/null | cut -c1-64)"
	if [ -n "${wr_token_fp}" ] && [ "${PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE_KEY:-}" = "${wr_token_fp}" ]; then
		wr_login="${PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE:-}"
	fi
	if [ -z "${wr_login}" ]; then
		wr_login="$(gh_retry _safe_gh_jq user 2>/dev/null | jq -r 'if type == "object" then (.login // "") else "" end' 2>/dev/null | tail -n1)" || wr_login=""
		if [ -n "${wr_token_fp}" ] && [[ "${wr_login}" =~ ^[A-Za-z0-9][A-Za-z0-9-]*(\[bot\])?$ ]]; then
			PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE="${wr_login}"
			PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE_KEY="${wr_token_fp}"
		fi
	fi
	wr_login="$(printf '%s' "${wr_login}" | tr '[:upper:]' '[:lower:]')"
	[[ "${wr_login}" =~ ^[a-z0-9][a-z0-9-]*(\[bot\])?$ ]] || return 0
	[ "${wr_gate_login}" = "${wr_login}" ] || return 0
	_merge_lease_read "${wr_base}" || wr_cas_rc=$?
	if [ "${wr_cas_rc}" -ne 0 ]; then
		# rc 2: no lease record, so no parked entry. rc 1: a read error.
		if [ "${wr_cas_rc}" -eq 1 ]; then
			echo "::warning::MERGE_LEASE_WAITER_RECOVERY pr=${wr_pr}: the merge-lease record read failed; the next poll retries."
			echo "MERGE_LEASE_WAITER_RECOVERY pr=${wr_pr} head=${wr_head} action=soften_failed"
		fi
		return 0
	fi
	wr_holder="$(printf '%s\n' "${MERGE_LEASE_HOLDER_ALL_ROWS:-}" | awk -v p="${wr_pr}" '$1 == p { print "yes"; exit }')"
	[ -z "${wr_holder}" ] || return 0
	wr_newest="$(printf '%s\n' "${MERGE_LEASE_SKIPS:-}" | { grep -E "^${wr_pr}:${wr_head}(:[a-z][a-z_]{0,39})?\$" || true; } | tail -n1)"
	case "${wr_newest}" in
		"${wr_pr}:${wr_head}:expired_unparked"|"${wr_pr}:${wr_head}:revoked_idle_unparked") ;;
		*) return 0 ;;
	esac
	wr_msg="$(printf '%s\n' "${MERGE_LEASE_RECORD_MESSAGE:-}" | awk -v old="skip=${wr_newest}" -v new="skip=${wr_pr}:${wr_head}:waiter_recovery" '
		!done_paths && $0 == "paths:" { done_paths = 1 }
		!done_paths && $0 == old { print new; next }
		{ print }')" || return 0
	[ -n "${wr_msg}" ] && [ "${wr_msg}" != "${MERGE_LEASE_RECORD_MESSAGE:-}" ] || return 0
	_merge_lease_cas_commit "${wr_base}" "${wr_msg}" || wr_cas_rc=$?
	case "${wr_cas_rc}" in
		0) echo "MERGE_LEASE_WAITER_RECOVERY pr=${wr_pr} head=${wr_head} action=softened" ;;
		3) echo "MERGE_LEASE_WAITER_RECOVERY pr=${wr_pr} head=${wr_head} action=soften_lost_race" ;;
		*)
			echo "::warning::MERGE_LEASE_WAITER_RECOVERY pr=${wr_pr}: the merge-lease record write failed; the next poll retries."
			echo "MERGE_LEASE_WAITER_RECOVERY pr=${wr_pr} head=${wr_head} action=soften_failed"
			;;
	esac
	return 0
}

# _merge_lease_reported_holder [<pulls_json>] (issue #11342): the holder to
# report for the record _merge_lease_read just read: MERGE_LEASE_PR only when
# the lease is live (_merge_lease_is_held) and the PR is a number, and, when
# <pulls_json> (an open-PR listing array) is given, only when that listing
# shows it open; else `-`. A released or expired record keeps its last
# holder in MERGE_LEASE_PR (the record write path and many log lines rely on
# that), so callers that report a live holder use this instead. No API call.
_merge_lease_reported_holder()
{
	local rph_pr="${MERGE_LEASE_PR:-}" rph_pulls="${1:-}"
	if ! [[ "${rph_pr}" =~ ^[1-9][0-9]*$ ]] || ! _merge_lease_is_held 2>/dev/null; then
		printf '%s' "-"
		return 0
	fi
	if [ -n "${rph_pulls}" ] && jq -e 'type == "array"' >/dev/null 2>&1 <<< "${rph_pulls}" \
		&& ! jq -e --argjson n "${rph_pr}" '[ .[]? | if type == "array" then .[] else . end
			| select(type == "object" and .number == $n and (((.state // "open") | tostring | ascii_downcase) == "open")) ] | length > 0' >/dev/null 2>&1 <<< "${rph_pulls}"; then
		printf '%s' "-"
		return 0
	fi
	printf '%s' "${rph_pr}"
}

# Phase 5 (Refs #9781): ` holders=<n>` is appended only with 2+ live holders;
# otherwise the line is unchanged. holder= is the primary.
_merge_lease_log()
{
	local lease_log_holders=""
	if [[ "${MERGE_LEASE_HOLDER_COUNT:-0}" =~ ^[0-9]+$ ]] && [ "${MERGE_LEASE_HOLDER_COUNT:-0}" -gt 1 ]; then
		lease_log_holders=" holders=${MERGE_LEASE_HOLDER_COUNT}"
	fi
	# Issue #10664: ` soft_drift=<n>` (merge mode, n > 0 only) counts hard
	# paths the soft probe dropped as base drift; otherwise the line is unchanged.
	# Proceed lines only: the counter spans every holder checked in one gate
	# call, so on a wait line it would describe an earlier holder, not the blocker.
	local lease_log_drift=""
	if [ "${3:-}" = "merge" ] && [ "${4:-}" = "proceed" ] && [[ "${MERGE_LEASE_SOFT_DRIFT:-0}" =~ ^[0-9]+$ ]] && [ "${MERGE_LEASE_SOFT_DRIFT:-0}" -gt 0 ]; then
		lease_log_drift=" soft_drift=${MERGE_LEASE_SOFT_DRIFT}"
	fi
	echo "MERGE_LEASE pr=${1:-?} base=${2:-?} mode=${3:-?} outcome=${4:-?} reason=${5:-?} holder=${MERGE_LEASE_PR:--} blocker=${MERGE_LEASE_BLOCKER:--}${lease_log_holders}${lease_log_drift}"
}

# Metric kill switch: MERGE_LEASE_METRICS_ENABLED (default true; true/1/yes/on).
_merge_lease_metrics_enabled()
{
	case "$(printf '%s' "${MERGE_LEASE_METRICS_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
		true|1|yes|on) return 0 ;;
	esac
	return 1
}

# Seconds since <acquired epoch>; empty when the record has no acquired= (0).
_merge_lease_metric_hold_seconds()
{
	local metric_acquired="${1:-0}" metric_now
	[[ "${metric_acquired}" =~ ^[1-9][0-9]*$ ]] || return 0
	metric_now="$(date -u +%s 2>/dev/null)" || return 0
	[[ "${metric_now}" =~ ^[0-9]+$ ]] || return 0
	[ "${metric_now}" -ge "${metric_acquired}" ] || return 0
	printf '%s' "$((metric_now - metric_acquired))"
}

# _merge_lease_metric <event> <base> <pr> <mode> <reason> [<hold_s>] [<waiters>] [<holder>] [<ts>] [<merged>]
# Prints one MERGE_LEASE_METRIC line (stdout, like _merge_lease_log). Holder
# defaults to MERGE_LEASE_PR (pass `-` for "no holder"; an empty argument still
# falls back). ts defaults to now; a caller passes the decision's epoch when
# the line is printed after later API calls (the tick's grant). Numbers that
# are not digits and tokens outside [a-z_] print as `-`; no path, label or
# record text is printed. Makes no gh call, sets no MERGE_LEASE_* global and always returns 0 (fail-open).
_merge_lease_metric()
{
	{
		_merge_lease_metrics_enabled || return 0
		local metric_event="${1:-}" metric_base="${2:-}" metric_pr="${3:-}" metric_mode="${4:-}" metric_reason="${5:-}"
		local metric_hold="${6:-}" metric_waiters="${7:-}" metric_holder="${8:-${MERGE_LEASE_PR:-}}" metric_ts="${9:-}"
		# Optional <merged> (10th; the tick's `released` lines): a trailing
		# ` merged=true|false` for the wasted-hold share (plan K1). Anything else
		# prints nothing, so every other line keeps its exact format.
		local metric_merged_field=""
		case "${10:-}" in true|false) metric_merged_field=" merged=${10}" ;; esac
		[[ "${metric_event}" =~ ^[a-z_]+$ ]] || metric_event="-"
		[[ "${metric_mode}" =~ ^[a-z_]+$ ]] || metric_mode="-"
		[[ "${metric_reason}" =~ ^[a-z_]+$ ]] || metric_reason="-"
		_merge_lease_valid_base "${metric_base}" || metric_base="-"
		[[ "${metric_pr}" =~ ^[0-9]+$ ]] || metric_pr="-"
		[[ "${metric_holder}" =~ ^[0-9]+$ ]] || metric_holder="-"
		[[ "${metric_hold}" =~ ^[0-9]+$ ]] || metric_hold="-"
		[[ "${metric_waiters}" =~ ^[0-9]+$ ]] || metric_waiters="-"
		[[ "${metric_ts}" =~ ^[0-9]+$ ]] || { metric_ts="$(date -u +%s)" || metric_ts=""; }
		[[ "${metric_ts}" =~ ^[0-9]+$ ]] || metric_ts="-"
		echo "MERGE_LEASE_METRIC event=${metric_event} base=${metric_base} pr=${metric_pr} mode=${metric_mode} reason=${metric_reason} holder=${metric_holder} hold_s=${metric_hold} waiters=${metric_waiters} ts=${metric_ts}${metric_merged_field}" || true
	} 2>/dev/null
	return 0
}

# ---------------------------------------------------------------------------
# Security-fragment lease priority (issue #10980). A PR into a lease-managed
# base whose diff adds or changes a top-level `changelog.d/*.md` fragment
# whose first line is `<!-- changelog: security -->` ranks with the
# `ai:security` priority group for the lease, without a person adding the
# label: the gate orders it first in the same call (the existing
# <priority_csv> argument of _merge_lease_queue_first), and the wait path adds
# `ai:security` once so the merge-train tick orders it first too.
# - Switch: only while `ai:security` is an exact entry of
#   MERGE_TRAIN_PRIORITY_LABELS (and the lease is on). No new env var.
# - Same-repository heads only: a fork head never gets priority (as
#   MERGE_LEASE_PRIORITY_HEAD_PREFIXES).
# - Fail open: an unreadable files list, a cache for another PR or an
#   unknown scan gives today's number order and no label.
# - Order only: no pre-emption of a live holder; hold labels, eligibility,
#   final CI and review gates are unchanged.
# Log: `MERGE_LEASE_PRIORITY pr=<n> source=changelog_security|linked_issue
# outcome=labelled|already` (`::warning::...outcome=label_failed` on a failed
# POST). Prints only digits and fixed tokens; fragment text is never echoed.
# ---------------------------------------------------------------------------

# _merge_lease_security_fragment_scan: a PR files JSON on stdin (the
# `--paginate --slurp` pages or the flat array of gh_pr_cached_read files).
# Prints `1` when a file `changelog.d/<name>.md` (top level), not removed,
# has a `patch` whose first hunk starts at new-side line 1 and whose first
# new-side line is the security marker (case-insensitive, the tolerance of
# CATEGORY_MARKER in scripts/assemble_changelog.py); `0` when none does;
# nothing when the input is not a files array (jq may then exit non-zero).
# Only new-side line 1 is
# examined, so a marker further down (a code fence included) never counts.
# A changed fragment whose first hunk does not include line 1, a file with
# no `patch` (binary, oversized, rename-only) and a marker after a leading
# blank line are conservative misses (number order). No API call.
_merge_lease_security_fragment_scan()
{
	jq -r '
		def first_new_line:
			split("\n") as $l
			| ([ range(0; $l | length) | select($l[.] | startswith("@@")) ][0]) as $h
			| if $h == null then null
			  elif ($l[$h] | test("^@@ -[0-9]+(,[0-9]+)? \\+1(,[0-9]+)? @@") | not) then null
			  else
				($l[($h + 1):]) as $rest
				| ([ range(0; $rest | length) | select($rest[.] | startswith("@@")) ][0] // ($rest | length)) as $stop
				| ([ $rest[0:$stop][] | select(startswith(" ") or startswith("+")) ][0])
			  end;
		def is_marker:
			type == "string"
			and (.[1:] | sub("\r$"; "") | test("^\\s*<!--\\s*changelog:\\s*security\\s*-->\\s*$"; "i"));
		if type != "array" then empty
		else
			[ .[]? | if type == "array" then .[] else . end | select(type == "object") ]
			| if any(.[];
				((.filename | type) == "string")
				and (.filename | test("^changelog\\.d/[^/]+\\.md$"))
				and ((.status // "") != "removed")
				and ((.patch | type) == "string")
				and (.patch | first_new_line | is_marker))
			  then "1" else "0" end
		end
	' 2>/dev/null
}

# _merge_lease_security_priority_on <pr>: 0 when `ai:security` is an exact
# MERGE_TRAIN_PRIORITY_LABELS entry (parsed as _merge_lease_order_key:
# empty, none or off mean no list) and _pr_base_freshness (or
# _merge_lease_security_fragment_fill) found a security fragment for this PR; 1 otherwise (another PR's cache, unknown scan).
_merge_lease_security_priority_on()
{
	local lsp_pr="$1"
	[[ "${lsp_pr}" =~ ^[1-9][0-9]*$ ]] || return 1
	[ "${PR_BASE_FRESHNESS_SECURITY_FRAGMENT_FOR:-}" = "${lsp_pr}" ] || return 1
	[ "${PR_BASE_FRESHNESS_SECURITY_FRAGMENT:-}" = "1" ] || return 1
	_merge_lease_security_label_listed
}

# _merge_lease_security_label_listed: 0 when `ai:security` is an exact
# MERGE_TRAIN_PRIORITY_LABELS entry (empty, none or off mean no list).
_merge_lease_security_label_listed()
{
	local lsll_raw="${MERGE_TRAIN_PRIORITY_LABELS-ai:workflow-heal,ai:security,ai:priority}"
	case "$(printf '%s' "${lsll_raw}" | tr '[:upper:]' '[:lower:]')" in
		""|none|off) return 1 ;;
	esac
	printf ',%s,' "${lsll_raw}" | grep -Fq ",ai:security,"
}

# _merge_lease_security_files_prefetch <pr>: called by the merge-mode gates
# just before their `_merge_lease_pr_paths <pr>` read. A PR whose
# _pr_base_freshness returned before its files read (ahead_by == 0: an
# up-to-date PR) has no scan; read its files here instead of in
# _merge_lease_pr_paths (the same single read, §14: no extra call), hold the
# JSON in _MERGE_LEASE_PR_FILES_JSON for that path read (the caller clears it
# right after) and scan it. Only while `ai:security` is a priority label and
# the freshness check did not already read this PR's files. A failed read
# holds nothing, sets _MERGE_LEASE_PR_FILES_FAILED_FOR (so _merge_lease_pr_paths
# fails without re-reading; the caller clears it too) and leaves the scan
# unknown for this PR, so the wait never reads it again. Always returns 0.
_MERGE_LEASE_PR_FILES_JSON=""
_MERGE_LEASE_PR_FILES_JSON_FOR=""
_MERGE_LEASE_PR_FILES_FAILED_FOR=""
_merge_lease_security_files_prefetch()
{
	local lsfp_pr="$1" lsfp_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" lsfp_json="" lsfp_scan=""
	_MERGE_LEASE_PR_FILES_JSON=""
	_MERGE_LEASE_PR_FILES_JSON_FOR=""
	_MERGE_LEASE_PR_FILES_FAILED_FOR=""
	[[ "${lsfp_pr}" =~ ^[1-9][0-9]*$ ]] || return 0
	[ "${PR_BASE_FRESHNESS_SECURITY_FRAGMENT_FOR:-}" != "${lsfp_pr}" ] || return 0
	{ [ "${PR_BASE_FRESHNESS_PR_PATHS_FOR:-}" = "${lsfp_pr}" ] && [ -n "${PR_BASE_FRESHNESS_PR_PATHS:-}" ]; } && return 0
	_merge_lease_security_label_listed || return 0
	[ -n "${lsfp_repo}" ] || return 0
	lsfp_json="$(gh_retry _safe_gh_jq --paginate --slurp "repos/${lsfp_repo}/pulls/${lsfp_pr}/files?per_page=100" 2>/dev/null)" || lsfp_json=""
	if [ -n "${lsfp_json}" ] && jq -e 'type == "array"' >/dev/null 2>&1 <<< "${lsfp_json}"; then
		_MERGE_LEASE_PR_FILES_JSON="${lsfp_json}"
		_MERGE_LEASE_PR_FILES_JSON_FOR="${lsfp_pr}"
		lsfp_scan="$(_merge_lease_security_fragment_scan <<< "${lsfp_json}" 2>/dev/null | tail -n1)" || lsfp_scan=""
	else
		_MERGE_LEASE_PR_FILES_FAILED_FOR="${lsfp_pr}"
	fi
	case "${lsfp_scan}" in
		0|1) ;;
		*) lsfp_scan="" ;;
	esac
	_MERGE_LEASE_SECURITY_FILL_PR="${lsfp_pr}"
	_MERGE_LEASE_SECURITY_FILL_VALUE="${lsfp_scan}"
	PR_BASE_FRESHNESS_SECURITY_FRAGMENT="${lsfp_scan}"
	PR_BASE_FRESHNESS_SECURITY_FRAGMENT_FOR="${lsfp_pr}"
	return 0
}

# _merge_lease_security_fragment_fill <pr>: a PR that reached its wait with
# no scan (its freshness check returned before its files read and no
# merge-mode prefetch ran, e.g. a holder with unknown paths or the claude
# live-copy hold). Only in the review job: one files read through
# gh_pr_cached_read (§14 audit: it passes no head SHA, so it is keyed `na`
# and does not reuse the freshness check's head-SHA entry; a miss is one live
# paginated `pulls/<n>/files` read, memoised below). A merge-train tick or
# other process makes no read here (no new per-tick API call) and keeps number
# order. Only while `ai:security` is a priority label, at most once per PR per
# process (the result is memoised); a cache already for this PR, including an
# unreadable list, is never re-read. A failed read leaves the scan unknown
# (number order). Always returns 0.
_MERGE_LEASE_SECURITY_FILL_PR=""
_MERGE_LEASE_SECURITY_FILL_VALUE=""
_merge_lease_security_fragment_fill()
{
	local lsf_pr="$1" lsf_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" lsf_json="" lsf_scan=""
	[[ "${lsf_pr}" =~ ^[1-9][0-9]*$ ]] || return 0
	[ "${PR_BASE_FRESHNESS_SECURITY_FRAGMENT_FOR:-}" != "${lsf_pr}" ] || return 0
	_merge_lease_security_label_listed || return 0
	if [ "${_MERGE_LEASE_SECURITY_FILL_PR}" != "${lsf_pr}" ]; then
		[ -n "${lsf_repo}" ] || return 0
		# Issue #10980 (§14): no files read outside the review job (there, at
		# most one per PR per process through gh_pr_cached_read).
		{ [ -n "${GH_PR_READ_CACHE_JOB:-}" ] && type gh_pr_cached_read >/dev/null 2>&1; } || return 0
		lsf_json="$(gh_pr_cached_read files "${lsf_repo}" "${lsf_pr}" 2>/dev/null)" || lsf_json=""
		lsf_scan="$(_merge_lease_security_fragment_scan <<< "${lsf_json}" 2>/dev/null | tail -n1)" || lsf_scan=""
		case "${lsf_scan}" in
			0|1) ;;
			*) lsf_scan="" ;;
		esac
		_MERGE_LEASE_SECURITY_FILL_PR="${lsf_pr}"
		_MERGE_LEASE_SECURITY_FILL_VALUE="${lsf_scan}"
	fi
	PR_BASE_FRESHNESS_SECURITY_FRAGMENT="${_MERGE_LEASE_SECURITY_FILL_VALUE}"
	PR_BASE_FRESHNESS_SECURITY_FRAGMENT_FOR="${lsf_pr}"
	return 0
}

# _merge_lease_security_priority_csv <pr> <pulls_json>: prints <pr> (the
# <priority_csv> for _merge_lease_queue_first) when the security priority is
# on for it and its row in the listing the gate already read has a
# same-repository head; prints nothing otherwise. No API call.
_merge_lease_security_priority_csv()
{
	local lspc_pr="$1" lspc_pulls="${2:-}" lspc_repo
	_merge_lease_security_priority_on "${lspc_pr}" || return 0
	lspc_repo="$(printf '%s' "${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" | tr '[:upper:]' '[:lower:]')"
	[ -n "${lspc_repo}" ] || return 0
	jq -e --argjson n "${lspc_pr}" --arg repo "${lspc_repo}" '
		[ .[]? | if type == "array" then .[] else . end | select(type == "object" and .number == $n)
		  | select(((if (.head | type) == "object" then (.head.repo.full_name // "") else (.head_repo // "") end) | tostring | ascii_downcase) == $repo) ]
		| length > 0' >/dev/null 2>&1 <<< "${lspc_pulls}" || return 0
	printf '%s' "${lspc_pr}"
}

# _merge_lease_security_priority_apply <pr> [<pulls_json>]: called from the
# wait path (_merge_lease_label_wait). When the security priority is on for
# <pr>, adds `ai:security` to it once per process (idempotent POST) and logs
# MERGE_LEASE_PRIORITY. Labels and head repository come from <pr>'s row in
# <pulls_json> when given, else the run-local PR read cache, else one
# `pulls/<n>` read (§14: the PR's labels are not otherwise held on the held
# and final-CI wait paths). A fork head or any read failure adds nothing.
# Always returns 0.
_MERGE_LEASE_SECURITY_PRIORITY_SEEN=""
_merge_lease_security_priority_apply()
{
	local lspa_pr="$1" lspa_pulls="${2:-}" lspa_repo lspa_repo_lc lspa_row="" lspa_state=""
	# An up-to-date PR has no scan from _pr_base_freshness; fill it here.
	_merge_lease_security_fragment_fill "${lspa_pr}"
	_merge_lease_security_priority_on "${lspa_pr}" || return 0
	case ",${_MERGE_LEASE_SECURITY_PRIORITY_SEEN}," in
		*",${lspa_pr},"*) return 0 ;;
	esac
	lspa_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	lspa_repo_lc="$(printf '%s' "${lspa_repo}" | tr '[:upper:]' '[:lower:]')"
	[ -n "${lspa_repo_lc}" ] || return 0
	if [ -n "${lspa_pulls}" ]; then
		lspa_row="$(jq -c --argjson n "${lspa_pr}" '[ .[]? | if type == "array" then .[] else . end | select(type == "object" and .number == $n) ][0] // empty' \
			<<< "${lspa_pulls}" 2>/dev/null)" || lspa_row=""
	fi
	if [ -z "${lspa_row}" ]; then
		if [ -n "${GH_PR_READ_CACHE_JOB:-}" ] && type gh_pr_cached_read >/dev/null 2>&1; then
			lspa_row="$(gh_pr_cached_read pull "${lspa_repo}" "${lspa_pr}" 2>/dev/null)" || lspa_row=""
		else
			lspa_row="$(gh_retry _safe_gh_jq "repos/${lspa_repo}/pulls/${lspa_pr}" 2>/dev/null)" || lspa_row=""
		fi
	fi
	[ -n "${lspa_row}" ] || return 0
	lspa_state="$(jq -r --arg repo "${lspa_repo_lc}" '
		if type != "object" or (.head | type) != "object" then "unknown"
		elif ((.head.repo.full_name // "") | tostring | ascii_downcase) != $repo then "fork"
		elif ([ (.labels // [])[]? | if type == "object" then .name else . end ] | index("ai:security")) != null then "already"
		else "missing" end' <<< "${lspa_row}" 2>/dev/null | tail -n1)" || lspa_state=""
	case "${lspa_state}" in
		fork)
			_MERGE_LEASE_SECURITY_PRIORITY_SEEN="${_MERGE_LEASE_SECURITY_PRIORITY_SEEN:+${_MERGE_LEASE_SECURITY_PRIORITY_SEEN},}${lspa_pr}"
			;;
		already)
			_MERGE_LEASE_SECURITY_PRIORITY_SEEN="${_MERGE_LEASE_SECURITY_PRIORITY_SEEN:+${_MERGE_LEASE_SECURITY_PRIORITY_SEEN},}${lspa_pr}"
			echo "MERGE_LEASE_PRIORITY pr=${lspa_pr} source=changelog_security outcome=already"
			;;
		missing)
			if GH_RETRY_IDEMPOTENT=true gh_retry _safe_gh_jq -X POST "repos/${lspa_repo}/issues/${lspa_pr}/labels" \
				-f "labels[]=ai:security" >/dev/null 2>&1; then
				_MERGE_LEASE_SECURITY_PRIORITY_SEEN="${_MERGE_LEASE_SECURITY_PRIORITY_SEEN:+${_MERGE_LEASE_SECURITY_PRIORITY_SEEN},}${lspa_pr}"
				echo "MERGE_LEASE_PRIORITY pr=${lspa_pr} source=changelog_security outcome=labelled"
			else
				echo "::warning::MERGE_LEASE_PRIORITY pr=${lspa_pr} source=changelog_security outcome=label_failed"
			fi
			;;
	esac
	return 0
}

# ---------------------------------------------------------------------------
# Merge queue controller, Phase 3: ownership check (issue #12389; Refs #12239).
#
# _mc_owns_enabled: 0 only when MERGE_CONTROLLER_MODE resolves to `on` (the
# same parse as _mc_mode in scripts/review_merge_train.sh: empty means shadow
# in shubhodeep1/coding-workflows and off elsewhere; lowercased, whitespace
# removed). Pure, no output, no API call. Callers check it first, so off and
# shadow add no work at any stand-down site.
#
# _mc_owns <base_ref> <head_repo> <head_gate_state> <gate_creator> [<pr> <head_sha>]
# Returns 0 only when every check passes; any doubt returns 1 and the old
# path continues:
#   - the mode is `on`;
#   - merge_controller.py and merge_controller_act.sh are regular files in
#     this library's own directory;
#   - head_repo is `-` (not in the caller's hand) or equals the repository
#     (case-insensitive);
#   - head_gate_state is `success` or `-`;
#   - gate_creator is `-`, or equals MT_AUTOMATION_LOGIN when that is cached
#     (a creator that cannot be compared returns 1);
#   - pr and head_sha are given and valid;
#   - the controller record refs/merge-controller/<base_ref> starts with
#     `merge-controller v1`, carries a `tick=<epoch>` no older than 3600 s and
#     no more than 300 s in the future (a stalled controller hands every PR
#     back to the old actors on its own), and holds
#     `since=<pr> <head_sha> <decision> <reason> <epoch>` with a reason other
#     than facts_unreadable. Only the default branch gets a record, so a
#     missing record also covers "base is not the default branch".
#     The record must also carry an `act=on` line, which only the act step's
#     claims write (_mc_act_compose in scripts/merge_controller_act.sh), after
#     merge_controller.py decided every PR. A shadow write, a record left from
#     before a shadow-to-on flip, and the mode-`on` act_unavailable fallback
#     write (review_merge_train.sh _mc_tick_run) carry no such line, so they
#     grant no ownership and the old actors keep acting. An act pass
#     interrupted after its tick claim leaves PRs owned until the next release
#     pass re-decides them, and never for longer than the 3600 s bound above.
#     A `live_copy` or `live_copy:unverified` entry also returns 1: the old
#     merge-lease path is what runs the live-copy check and fills the verdict
#     the controller reads on its next decision.
# On 0 it sets _MC_OWNS_DECISION, and _MC_OWNS_HOLD=true when the decision is
# `hold`, or `wait` for at least MERGE_CONTROLLER_STALL_HOURS (default 6,
# 1-48, anything else 6, as in scripts/merge_controller.py).
# The record is read once per process per base and cached (a failed read is
# cached as failed, so the process makes no further call). A subshell loses
# the cache, which costs at most one more record read there.
# §14: audited calls - the open-PR listing, the active-run listing, the
# lease record read and the head status reads the callers already hold carry
# no controller record, so the record read below is new: one
# `git/matching-refs/merge-controller/<base>` plus one `git/commits/<sha>`
# (the same shape as _mc_record_read), fail-open to 1.
# Never prints to stdout; set -u safe.
# ---------------------------------------------------------------------------
_MC_OWNS_CACHE_BASE=""
_MC_OWNS_CACHE_STATE=""
_MC_OWNS_CACHE_MSG=""
_MC_OWNS_DECISION=""
_MC_OWNS_HOLD=""

_mc_owns_enabled()
{
	local mcoe_mode="${MERGE_CONTROLLER_MODE:-}" mcoe_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	if [ -z "${mcoe_mode}" ]; then
		if [ "$(printf '%s' "${mcoe_repo}" | tr '[:upper:]' '[:lower:]')" = "shubhodeep1/coding-workflows" ]; then
			mcoe_mode="shadow"
		else
			mcoe_mode="off"
		fi
	fi
	mcoe_mode="$(printf '%s' "${mcoe_mode}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
	[ "${mcoe_mode}" = "on" ]
}

_mc_owns()
{
	local mco_base="${1:-}" mco_head_repo="${2:-}" mco_gate="${3:-}" mco_creator="${4:-}" mco_pr="${5:-}" mco_head="${6:-}"
	local mco_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" mco_dir="" mco_refs="" mco_sha="" mco_commit=""
	local mco_tick="" mco_now="" mco_entry="" mco_decision="" mco_reason="" mco_since="" mco_stall="${MERGE_CONTROLLER_STALL_HOURS:-6}"
	_MC_OWNS_DECISION=""
	_MC_OWNS_HOLD=""
	_mc_owns_enabled 2>/dev/null || return 1
	mco_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)" || return 1
	[ -f "${mco_dir}/merge_controller.py" ] && [ -f "${mco_dir}/merge_controller_act.sh" ] || return 1
	[[ "${mco_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] && [[ "${mco_repo}" != *..* ]] || return 1
	[[ "${mco_pr}" =~ ^[1-9][0-9]{0,9}$ ]] && [[ "${mco_head}" =~ ^[0-9a-f]{40}$ ]] || return 1
	declare -F _merge_lease_valid_base >/dev/null 2>&1 && _merge_lease_valid_base "${mco_base}" || return 1
	if [ "${mco_head_repo}" != "-" ] \
		&& [ "$(printf '%s' "${mco_head_repo}" | tr '[:upper:]' '[:lower:]')" != "$(printf '%s' "${mco_repo}" | tr '[:upper:]' '[:lower:]')" ]; then
		return 1
	fi
	case "${mco_gate}" in
		success|-) ;;
		*) return 1 ;;
	esac
	if [ "${mco_creator}" != "-" ]; then
		[ -n "${MT_AUTOMATION_LOGIN:-}" ] || return 1
		[ "$(printf '%s' "${mco_creator}" | tr '[:upper:]' '[:lower:]')" = "$(printf '%s' "${MT_AUTOMATION_LOGIN}" | tr '[:upper:]' '[:lower:]')" ] || return 1
	fi
	if [ "${_MC_OWNS_CACHE_BASE}" != "${mco_base}" ] || [ -z "${_MC_OWNS_CACHE_STATE}" ]; then
		_MC_OWNS_CACHE_BASE="${mco_base}"
		_MC_OWNS_CACHE_STATE="failed"
		_MC_OWNS_CACHE_MSG=""
		declare -F gh_retry >/dev/null 2>&1 && declare -F _safe_gh_jq >/dev/null 2>&1 || return 1
		mco_refs="$(gh_retry _safe_gh_jq "repos/${mco_repo}/git/matching-refs/merge-controller/${mco_base}" 2>/dev/null)" || return 1
		mco_sha="$(jq -r --arg r "refs/merge-controller/${mco_base}" 'if type == "array" then ([ .[] | select(type == "object" and .ref == $r) | .object.sha // empty ][0] // "") else "!" end' <<< "${mco_refs}" 2>/dev/null)" || return 1
		if [ -z "${mco_sha}" ]; then
			_MC_OWNS_CACHE_STATE="absent"
			return 1
		fi
		[[ "${mco_sha}" =~ ^[0-9a-f]{40}$ ]] || return 1
		mco_commit="$(gh_retry _safe_gh_jq "repos/${mco_repo}/git/commits/${mco_sha}" 2>/dev/null)" || return 1
		_MC_OWNS_CACHE_MSG="$(jq -r 'if type == "object" then (.message // "") else "" end' <<< "${mco_commit}" 2>/dev/null)" || return 1
		_MC_OWNS_CACHE_STATE="ok"
	fi
	[ "${_MC_OWNS_CACHE_STATE}" = "ok" ] || return 1
	[ "$(head -n1 <<<"${_MC_OWNS_CACHE_MSG}")" = "merge-controller v1" ] || return 1
	mco_tick="$(printf '%s\n' "${_MC_OWNS_CACHE_MSG}" | sed -n 's/^tick=\([0-9]\{1,12\}\)$/\1/p' | head -n1)"
	[[ "${mco_tick}" =~ ^[0-9]{1,12}$ ]] || return 1
	mco_now="$(date -u +%s 2>/dev/null)"
	[[ "${mco_now}" =~ ^[0-9]{1,12}$ ]] || return 1
	[ $((10#${mco_now} - 10#${mco_tick})) -le 3600 ] && [ $((10#${mco_tick} - 10#${mco_now})) -le 300 ] || return 1
	# Issue #12389: only a record the act step wrote grants ownership.
	grep -Fxq -- 'act=on' <<<"${_MC_OWNS_CACHE_MSG}" || return 1
	mco_entry="$(printf '%s\n' "${_MC_OWNS_CACHE_MSG}" | awk -v k="since=${mco_pr}" -v h="${mco_head}" 'NF == 5 && $1 == k && $2 == h { print $3, $4, $5; exit }')"
	read -r mco_decision mco_reason mco_since _ <<< "${mco_entry}" || true
	[[ "${mco_decision:-}" =~ ^(wait|hold|merge|sync_base|dispatch_review|dispatch_final_ci)$ ]] || return 1
	[[ "${mco_reason:-}" =~ ^[A-Za-z0-9:._/=@,-]{1,120}$ ]] && [ "${mco_reason}" != "facts_unreadable" ] || return 1
	# `hold live_copy:unverified` only means no live-copy verdict was cached
	# this tick. The verdict comes from the merge-lease path
	# (_claude_live_copy_premerge_hold check), so such a PR is handed back to
	# the old actors instead of being stood down forever. A confirmed
	# `live_copy` hold is handed back too: standing the lease path down would
	# leave the cache empty, so the next decision would flip to
	# `live_copy:unverified` and back on every tick (comment and alert churn).
	case "${mco_reason}" in
		live_copy|live_copy:unverified) return 1 ;;
	esac
	[[ "${mco_since:-}" =~ ^[0-9]{1,12}$ ]] || return 1
	[[ "${mco_stall}" =~ ^[0-9]{1,2}$ ]] && [ "$((10#${mco_stall}))" -ge 1 ] && [ "$((10#${mco_stall}))" -le 48 ] || mco_stall=6
	_MC_OWNS_DECISION="${mco_decision}"
	if [ "${mco_decision}" = "hold" ] \
		|| { [ "${mco_decision}" = "wait" ] && [ $((10#${mco_now} - 10#${mco_since})) -ge $((10#${mco_stall} * 3600)) ]; }; then
		_MC_OWNS_HOLD="true"
	fi
	return 0
}

# _merge_lease_label_wait <pr> [<pulls_json>]: adds the wait label. Issue
# #10980: then _merge_lease_security_priority_apply (the optional listing
# the caller already read saves its PR read); never changes the result.
_merge_lease_label_wait()
{
	local lease_pr="$1" lease_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	# Issue #12389: the auto-merge fast path sets this call-scoped switch for
	# a PR the merge queue controller owns; the controller takes the next
	# step, so no wait label is written. Default empty: unchanged.
	if [ "${MERGE_CONTROLLER_OWNED_SKIP_WAIT_LABEL:-}" = "true" ]; then
		echo "MERGE_CONTROLLER_STANDDOWN actor=lease_wait_label pr=${lease_pr}"
		return 0
	fi
	GH_RETRY_IDEMPOTENT=true gh_retry _safe_gh_jq -X POST "repos/${lease_repo}/issues/${lease_pr}/labels" \
		-f "labels[]=${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}" >/dev/null 2>&1 \
		|| { echo "::warning::MERGE_LEASE pr=${lease_pr} outcome=label_failed (the merge-train release cannot find this waiter; the review sweep still re-dispatches it)"; return 1; }
	# Issue #10888: 1 on a failed label POST (callers that ignore it are
	# unchanged; each is followed by its own return).
	_merge_lease_security_priority_apply "${lease_pr}" "${2:-}" 2>/dev/null || true
	return 0
}

_merge_lease_unlabel_wait()
{
	local lease_pr="$1" lease_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	gh_retry _safe_gh_jq -X DELETE "repos/${lease_repo}/issues/${lease_pr}/labels/$(printf '%s' "${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}" | jq -sRr @uri)" >/dev/null 2>&1 || true
}

# _merge_lease_gate_multi_wait <pr> <base> <mode> <reason> [<holder>] [<pulls_json>]:
# the Phase 5 wait (log, metric, wait label); always returns 1. The optional
# listing is forwarded to _merge_lease_label_wait (issue #10980).
_merge_lease_gate_multi_wait()
{
	MERGE_LEASE_OUTCOME="wait"
	MERGE_LEASE_REASON="$4"
	_merge_lease_log "$1" "$2" "$3" wait "$4"
	_merge_lease_metric wait "$2" "$1" "$3" "$4" "" "" "${5:-}" || true
	_merge_lease_label_wait "$1" "${6:-}"
	return 1
}

# _merge_lease_gate_multi <pr> <base> <head> update|merge <max_holders> [ready_first]
# Phase 5 (Refs #9781): _merge_lease_gate's decision when the record just
# read has a live holder and MERGE_LEASE_MAX_HOLDERS > 1, or 2+ live holders.
# 0 proceed, 1 wait (labelled, except a holder's merge-mode wait), 3 lost the compare-and-swap (the caller reads
# again and decides on the winning record). Outcome and reason words are the
# single-holder ones; MERGE_LEASE_BLOCKER is one PR: the first holder (record
# order) sharing a path, the primary at the holder cap, or the first waiter
# ahead in queue order whose paths are disjoint from every holder.
# - merge: a holder proceeds (self) unless its current files now share a path
#   with an earlier holder in record order (then it waits holder_shares_paths
#   on that holder); another PR waits on the first holder it
#   shares a path with (_merge_lease_paths_intersect with both heads, so the
#   Phase 4 soft class applies), else proceeds. Its own unreadable files fail
#   open (pr_files_failed), as in the single-holder path.
# - update: a holder renews its own row (max-hold on its own acquired time);
#   at the cap a newcomer waits `held`; below it a newcomer waits on a holder
#   it shares a path with, then on the first disjoint waiter ahead (waiters
#   overlapping a holder are passed over; at most 10 are read), else is added
#   as a holder. Unreadable files of the caller or a waiter count as `*`.
_merge_lease_gate_multi()
{
	local gm_pr="$1" gm_base="$2" gm_head="$3" gm_mode="$4" gm_max="$5" gm_ready_first="${6:-}"
	local gm_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}" gm_rows="${MERGE_LEASE_HOLDER_ROWS:-}"
	local gm_count="${MERGE_LEASE_HOLDER_COUNT:-0}" gm_own_row gm_own_paths="" gm_own_read=0 gm_line gm_h gm_h_head gm_hpaths
	local gm_soft="" gm_now gm_rc=0 gm_keep_acq gm_new_rows gm_pulls_json gm_first gm_excluded="" gm_cand_n=0 gm_cand_paths
	local gm_cand_head gm_overlap gm_was_waiting=0 gm_skips="" gm_ttl gm_row_head gm_security_csv=""
	local -a gm_row_arr=()
	mapfile -t gm_row_arr < <(printf '%s\n' "${gm_rows}" | sed '/^$/d')
	gm_own_row="$(_merge_lease_holder_row "${gm_pr}" "${gm_rows}")"
	if [ "${gm_mode}" = "merge" ]; then
		if [ -n "${gm_own_row}" ]; then
			# A holder whose PR grew onto an earlier holder's paths (record
			# order) after it joined waits on that holder; a later holder waits
			# on it instead, so two holders never block each other. One files
			# read, only when an earlier holder exists; an unreadable or empty
			# list proceeds as before (fail-open).
			for gm_line in ${gm_row_arr[@]+"${gm_row_arr[@]}"}; do
				read -r gm_h gm_h_head _ <<< "${gm_line}"
				[ "${gm_h}" != "${gm_pr}" ] || break
				[ "${gm_h_head}" != "-" ] || gm_h_head=""
				if [ "${gm_own_read}" = 0 ]; then
					gm_own_read=1
					gm_own_paths="$(_merge_lease_pr_paths "${gm_pr}" 2>/dev/null)" || break
					[ -n "${gm_own_paths}" ] || break
				fi
				MERGE_LEASE_SOFT_SHARED=""
				if _merge_lease_paths_intersect "$(_merge_lease_holder_paths "${gm_h}")" "${gm_own_paths}" "${gm_head}" "${gm_h_head}" "${gm_h}" "${gm_base}"; then
					MERGE_LEASE_BLOCKER="${gm_h}"
					MERGE_LEASE_SOFT_SHARED=""
					# No wait label here: this PR is still a holder, and the
					# tick excludes holders from its grant pass while the sweep
					# skips labelled PRs, so a label would leave nothing to
					# re-dispatch it once the earlier holder merges. Unlabelled,
					# the review sweep retries it as before the lease.
					MERGE_LEASE_OUTCOME="wait"
					MERGE_LEASE_REASON="holder_shares_paths"
					_merge_lease_log "${gm_pr}" "${gm_base}" merge wait holder_shares_paths
					_merge_lease_metric wait "${gm_base}" "${gm_pr}" merge holder_shares_paths "" "" "${gm_h}" || true
					return 1
				fi
			done
			MERGE_LEASE_SOFT_SHARED=""
			MERGE_LEASE_OUTCOME="self"
			MERGE_LEASE_REASON="self"
			_merge_lease_log "${gm_pr}" "${gm_base}" merge proceed self
			_merge_lease_metric proceed "${gm_base}" "${gm_pr}" merge self "" "" "${gm_pr}" || true
			return 0
		fi
		MERGE_LEASE_BLOCKER="${MERGE_LEASE_PR}"
		for gm_line in ${gm_row_arr[@]+"${gm_row_arr[@]}"}; do
			read -r gm_h gm_h_head _ <<< "${gm_line}"
			[ "${gm_h_head}" != "-" ] || gm_h_head=""
			gm_hpaths="$(_merge_lease_holder_paths "${gm_h}")"
			if [ "${gm_hpaths}" != "*" ] && [ "${gm_own_read}" = 0 ]; then
				gm_own_read=1
				# Issue #10980: one files read for the paths and the security scan.
				_merge_lease_security_files_prefetch "${gm_pr}"
				if ! gm_own_paths="$(_merge_lease_pr_paths "${gm_pr}")"; then
					_MERGE_LEASE_PR_FILES_JSON=""
					_MERGE_LEASE_PR_FILES_JSON_FOR=""
					_MERGE_LEASE_PR_FILES_FAILED_FOR=""
					MERGE_LEASE_OUTCOME="unavailable"
					MERGE_LEASE_REASON="pr_files_failed"
					echo "::warning::$(_merge_lease_log "${gm_pr}" "${gm_base}" merge unavailable pr_files_failed) (fail-open)"
					_merge_lease_metric unavailable "${gm_base}" "${gm_pr}" merge pr_files_failed || true
					return 0
				fi
				_MERGE_LEASE_PR_FILES_JSON=""
				_MERGE_LEASE_PR_FILES_JSON_FOR=""
				_MERGE_LEASE_PR_FILES_FAILED_FOR=""
			fi
			MERGE_LEASE_SOFT_SHARED=""
			if _merge_lease_paths_intersect "${gm_hpaths}" "${gm_own_paths:-*}" "${gm_head}" "${gm_h_head}" "${gm_h}" "${gm_base}"; then
				MERGE_LEASE_BLOCKER="${gm_h}"
				MERGE_LEASE_SOFT_SHARED=""
				_merge_lease_gate_multi_wait "${gm_pr}" "${gm_base}" merge holder_shares_paths "${gm_h}"
				return 1
			fi
			[ -z "${MERGE_LEASE_SOFT_SHARED}" ] || gm_soft="${gm_soft:+${gm_soft},}${MERGE_LEASE_SOFT_SHARED}"
		done
		MERGE_LEASE_SOFT_SHARED="${gm_soft}"
		MERGE_LEASE_OUTCOME="no_overlap"
		MERGE_LEASE_REASON="no_shared_paths_with_holder"
		[ -n "${gm_soft}" ] && MERGE_LEASE_REASON="soft_paths_merge_clean"
		_merge_lease_log "${gm_pr}" "${gm_base}" merge proceed "${MERGE_LEASE_REASON}"
		_merge_lease_metric proceed "${gm_base}" "${gm_pr}" merge "${MERGE_LEASE_REASON}" || true
		return 0
	fi
	gm_now="$(date -u +%s)"
	gm_ttl="$(_merge_lease_ttl_seconds)"
	gm_row_head="${gm_head}"
	[[ "${gm_row_head}" =~ ^[0-9a-f]{40}$ ]] || gm_row_head="-"
	if [ -n "${gm_own_row}" ]; then
		# Renewal of our own row; the other holders' rows are kept as read.
		read -r _ _ _ gm_keep_acq _ <<< "${gm_own_row}"
		if [ "${gm_keep_acq}" -gt 0 ] && [ $((gm_now - gm_keep_acq)) -ge "$(_merge_lease_max_hold_seconds)" ]; then
			MERGE_LEASE_OUTCOME="self"
			MERGE_LEASE_REASON="max_hold_reached"
			_merge_lease_log "${gm_pr}" "${gm_base}" update proceed max_hold_reached
			_merge_lease_metric proceed "${gm_base}" "${gm_pr}" update max_hold_reached "$(_merge_lease_metric_hold_seconds "${gm_keep_acq}" 2>/dev/null)" "" "${gm_pr}" || true
			return 0
		fi
		[ "${gm_keep_acq}" -gt 0 ] || gm_keep_acq="${gm_now}"
		# An unreadable files list keeps the paths already recorded for this
		# holder instead of widening it to `*`.
		if ! gm_own_paths="$(_merge_lease_pr_paths "${gm_pr}" 2>/dev/null)"; then
			gm_own_paths="$(_merge_lease_holder_paths "${gm_pr}")"
			# No holder_path= line of its own with 2+ holder rows (expired rows
			# included): the helper fell back to the union of every holder;
			# record `*` (unknown) instead.
			if [ "$(printf '%s\n' "${MERGE_LEASE_HOLDER_ALL_ROWS:-}" | grep -c .)" -gt 1 ] && ! grep -q "^${gm_pr}"$'\t' <<<"${MERGE_LEASE_HOLDER_PATHS:-}"; then
				gm_own_paths="*"
			fi
		fi
		_merge_lease_holder_paths_set "${gm_pr}" "${gm_own_paths:-*}"
		gm_new_rows="$(printf '%s\n' "${gm_rows}" | awk -v p="${gm_pr}" -v row="${gm_pr} ${gm_row_head} $((gm_now + gm_ttl)) ${gm_keep_acq} ${gm_now}" 'NF { if ($1 == p) print row; else print }')"
		_merge_lease_write_holders "${gm_base}" "${gm_new_rows}" || gm_rc=$?
		case "${gm_rc}" in
			0)
				MERGE_LEASE_OUTCOME="renewed"
				MERGE_LEASE_REASON="renewed"
				_merge_lease_log "${gm_pr}" "${gm_base}" update renewed "ttl_s=${gm_ttl}"
				_merge_lease_metric renewed "${gm_base}" "${gm_pr}" update renewed "$(_merge_lease_metric_hold_seconds "${gm_keep_acq}" 2>/dev/null)" "" "${gm_pr}" || true
				return 0
				;;
			3)
				_merge_lease_log "${gm_pr}" "${gm_base}" update retry lost_race
				_merge_lease_metric retry "${gm_base}" "${gm_pr}" update lost_race || true
				return 3
				;;
			*)
				MERGE_LEASE_OUTCOME="unavailable"
				MERGE_LEASE_REASON="write_failed"
				echo "::warning::$(_merge_lease_log "${gm_pr}" "${gm_base}" update unavailable write_failed) (fail-open: updating as before the lease)"
				_merge_lease_metric unavailable "${gm_base}" "${gm_pr}" update write_failed || true
				return 0
				;;
		esac
	fi
	# Issue #11342: the `held` and `holder_shares_paths` waits keep naming the
	# live row's PR as holder (it is also the blocker=): no open-PR listing is
	# loaded yet here, and checking it would add an update-path API call.
	if [ "${gm_count}" -ge "${gm_max}" ]; then
		MERGE_LEASE_BLOCKER="${MERGE_LEASE_PR}"
		_merge_lease_gate_multi_wait "${gm_pr}" "${gm_base}" update held
		return 1
	fi
	gm_own_paths="$(_merge_lease_pr_paths "${gm_pr}" 2>/dev/null)" || gm_own_paths="*"
	[ -n "${gm_own_paths}" ] || gm_own_paths="*"
	for gm_line in ${gm_row_arr[@]+"${gm_row_arr[@]}"}; do
		read -r gm_h gm_h_head _ <<< "${gm_line}"
		[ "${gm_h_head}" != "-" ] || gm_h_head=""
		gm_excluded="${gm_excluded:+${gm_excluded},}${gm_h}"
		MERGE_LEASE_SOFT_SHARED=""
		if _merge_lease_paths_intersect "$(_merge_lease_holder_paths "${gm_h}")" "${gm_own_paths}" "${gm_head}" "${gm_h_head}"; then
			MERGE_LEASE_BLOCKER="${gm_h}"
			MERGE_LEASE_SOFT_SHARED=""
			_merge_lease_gate_multi_wait "${gm_pr}" "${gm_base}" update holder_shares_paths "${gm_h}"
			return 1
		fi
	done
	MERGE_LEASE_SOFT_SHARED=""
	# Queue: the first waiter ahead whose paths are disjoint from every holder
	# goes first. The listing is the single-holder path's call.
	gm_pulls_json="$(gh_retry _safe_gh_jq --paginate --slurp "repos/${gm_repo}/pulls?state=open&base=$(printf '%s' "${gm_base}" | jq -sRr @uri)&per_page=100" 2>/dev/null)" || gm_pulls_json=""
	if jq -e 'type == "array"' >/dev/null 2>&1 <<< "${gm_pulls_json}"; then
		if _merge_lease_revoke_enabled; then
			# Issue #9983 G5: a soft entry whose head-gate passed no longer blocks.
			_merge_lease_skips_effective "${MERGE_LEASE_SKIPS:-}" "${gm_pulls_json}" "${gm_pr}"
			gm_skips="${MERGE_LEASE_SKIPS_EFFECTIVE:-}"
		fi
		if printf '%s' "${gm_pulls_json}" | jq -e --argjson n "${gm_pr}" --arg l "${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}" \
			'[ .[]? | if type == "array" then .[] else . end | select(type == "object" and .number == $n) | (.labels // [])[] | (if type == "object" then .name else . end) | select(. == $l) ] | length > 0' >/dev/null 2>&1; then
			gm_was_waiting=1
		fi
		# Issue #10241 (G4): as the single-holder gate, an orphan never joins.
		if _merge_lease_revoke_enabled && _merge_lease_source_issue_guard_enabled \
			&& grep -qx -- "${gm_pr}" <<< "$(_merge_lease_not_planned_source_prs "$(jq -c --argjson n "${gm_pr}" '[ .[]? | if type == "array" then .[] else . end | select(type == "object" and .number == $n) ]' <<< "${gm_pulls_json}" 2>/dev/null || echo '[]')" \
				"${gm_base}" "${gm_pr}" update)"; then
			MERGE_LEASE_OUTCOME="wait"
			MERGE_LEASE_REASON="source_issue_not_planned"
			_merge_lease_log "${gm_pr}" "${gm_base}" update skipped source_issue_not_planned
			_merge_lease_metric skipped "${gm_base}" "${gm_pr}" update source_issue_not_planned || true
			[ "${gm_was_waiting}" = "1" ] && _merge_lease_unlabel_wait "${gm_pr}"
			return 1
		fi
		# Issue #10980: the security-fragment priority, as the single-holder gate.
		gm_security_csv="$(_merge_lease_security_priority_csv "${gm_pr}" "${gm_pulls_json}")" || gm_security_csv=""
		# Issue #11342: with revocation on (as the tick), a hold-labelled waiter
		# is passed over in the ranking.
		local gm_hold_skip=""
		_merge_lease_revoke_enabled && gm_hold_skip=1
		# Issue #11342 (plan step 3): the queued_behind waits below report the
		# primary holder only while the listing shows it open, else `-` (no
		# call). MERGE_LEASE_PR itself is kept (call-scoped prefix).
		local gm_rep_holder
		gm_rep_holder="$(_merge_lease_reported_holder "${gm_pulls_json}")"
		# With 2+ live holders, a merged primary must not hide an open one:
		# report the first live row the listing shows open (no call).
		if [ "${gm_rep_holder}" = "-" ] && [ "${gm_count}" -gt 1 ]; then
			for gm_line in ${gm_row_arr[@]+"${gm_row_arr[@]}"}; do
				read -r gm_h _ <<< "${gm_line}"
				gm_rep_holder="$(MERGE_LEASE_PR="${gm_h}" _merge_lease_reported_holder "${gm_pulls_json}")"
				[ "${gm_rep_holder}" = "-" ] || break
			done
		fi
		while :; do
			gm_first="$(_merge_lease_queue_first "${gm_pulls_json}" "${gm_pr}" "${gm_skips}" "${gm_excluded}" "${gm_security_csv}" "${gm_hold_skip}")"
			[ -n "${gm_first}" ] && [ "${gm_first}" != "${gm_pr}" ] || break
			gm_cand_n=$((gm_cand_n + 1))
			if [ "${gm_cand_n}" -gt 10 ]; then
				MERGE_LEASE_BLOCKER="${gm_first}"
				MERGE_LEASE_PR="${gm_rep_holder}" _merge_lease_gate_multi_wait "${gm_pr}" "${gm_base}" update queued_behind "${gm_rep_holder}" "${gm_pulls_json}"
				return 1
			fi
			gm_cand_head="$(jq -r --argjson n "${gm_first}" '[ .[]? | if type == "array" then .[] else . end | select(type == "object" and .number == $n)
				| (if (.head | type) == "object" then .head.sha else .head_sha end) // "" ][0] // ""' <<< "${gm_pulls_json}" 2>/dev/null)" || gm_cand_head=""
			gm_cand_paths="$(_merge_lease_pr_paths "${gm_first}" 2>/dev/null)" || gm_cand_paths="*"
			[ -n "${gm_cand_paths}" ] || gm_cand_paths="*"
			gm_overlap=0
			for gm_line in ${gm_row_arr[@]+"${gm_row_arr[@]}"}; do
				read -r gm_h gm_h_head _ <<< "${gm_line}"
				[ "${gm_h_head}" != "-" ] || gm_h_head=""
				if _merge_lease_paths_intersect "$(_merge_lease_holder_paths "${gm_h}")" "${gm_cand_paths}" "${gm_cand_head}" "${gm_h_head}"; then
					gm_overlap=1
					break
				fi
			done
			MERGE_LEASE_SOFT_SHARED=""
			if [ "${gm_overlap}" = 1 ]; then
				gm_excluded="${gm_excluded:+${gm_excluded},}${gm_first}"
				continue
			fi
			MERGE_LEASE_BLOCKER="${gm_first}"
			MERGE_LEASE_PR="${gm_rep_holder}" _merge_lease_gate_multi_wait "${gm_pr}" "${gm_base}" update queued_behind "${gm_rep_holder}" "${gm_pulls_json}"
			return 1
		done
	fi
	# Issue #10317: a fresh join with ready_first waits for its final CI
	# (_merge_lease_direct_ready); a renewal above is never checked.
	if [ "${gm_ready_first}" = "ready_first" ] && ! _merge_lease_direct_ready "${gm_pr}" "${gm_base}" "${gm_head}" "${gm_pulls_json:-}"; then
		MERGE_LEASE_BLOCKER=""
		_merge_lease_gate_multi_wait "${gm_pr}" "${gm_base}" update final_ci_pending - "${gm_pulls_json:-}"
		return 1
	fi
	# Disjoint from every holder and first among the disjoint waiters: join.
	_merge_lease_holder_paths_set "${gm_pr}" "${gm_own_paths}"
	gm_new_rows="$(printf '%s\n%s\n' "${gm_rows}" "${gm_pr} ${gm_row_head} $((gm_now + gm_ttl)) ${gm_now} ${gm_now}" | sed '/^$/d')"
	_merge_lease_write_holders "${gm_base}" "${gm_new_rows}" || gm_rc=$?
	case "${gm_rc}" in
		0)
			MERGE_LEASE_OUTCOME="acquired"
			MERGE_LEASE_REASON="acquired"
			MERGE_LEASE_HOLDER_ROWS="${gm_new_rows}"
			MERGE_LEASE_HOLDER_COUNT=$((gm_count + 1))
			_merge_lease_log "${gm_pr}" "${gm_base}" update acquired "ttl_s=${gm_ttl}"
			_merge_lease_metric acquired "${gm_base}" "${gm_pr}" update acquired 0 "" "${gm_pr}" || true
			[ "${gm_was_waiting}" = "1" ] && _merge_lease_unlabel_wait "${gm_pr}"
			return 0
			;;
		3)
			_merge_lease_log "${gm_pr}" "${gm_base}" update retry lost_race
			_merge_lease_metric retry "${gm_base}" "${gm_pr}" update lost_race || true
			return 3
			;;
		*)
			MERGE_LEASE_OUTCOME="unavailable"
			MERGE_LEASE_REASON="write_failed"
			echo "::warning::$(_merge_lease_log "${gm_pr}" "${gm_base}" update unavailable write_failed) (fail-open: updating as before the lease)"
			_merge_lease_metric unavailable "${gm_base}" "${gm_pr}" update write_failed || true
			return 0
			;;
	esac
}

# _merge_lease_gate <pr> <base> <head> update|merge [ready_first]
# ready_first (issue #10317; update mode only, opt-in): a fresh acquire or
# join first runs _merge_lease_direct_ready; a PR whose head has no `ci/final`
# success yet waits labelled with MERGE_LEASE_REASON=final_ci_pending and
# an empty MERGE_LEASE_BLOCKER. A renewal is never checked.
# Returns 0 to proceed (MERGE_LEASE_OUTCOME acquired|renewed|free|no_overlap|
# self|unavailable|disabled), 1 to wait (MERGE_LEASE_OUTCOME=wait,
# MERGE_LEASE_REASON, MERGE_LEASE_BLOCKER = the PR waited on). A waiting PR is
# labelled MERGE_LEASE_WAIT_LABEL; a PR that acquires the lease is unlabelled.
# Phase 5 exception: a live holder whose files now share a path with an
# earlier holder waits in merge mode (holder_shares_paths) without the label,
# because the tick never grants a holder; the review sweep retries it.
_merge_lease_gate()
{
	local lease_pr="$1" lease_base="$2" lease_head="$3" lease_mode="$4" lease_ready_first="${5:-}"
	local lease_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	[ "${lease_mode}" = "update" ] || lease_ready_first=""
	local lease_rc=0 lease_own_paths="" lease_pulls_json="" lease_first="" lease_attempt lease_was_waiting=0
	local lease_max_holders=1 lease_multi_rc=0
	MERGE_LEASE_OUTCOME=""
	MERGE_LEASE_REASON=""
	MERGE_LEASE_BLOCKER=""
	MERGE_LEASE_SOFT_SHARED=""
	MERGE_LEASE_SOFT_DRIFT=0
	if ! _merge_lease_enabled; then
		MERGE_LEASE_OUTCOME="disabled"
		return 0
	fi
	if ! [[ "${lease_pr}" =~ ^[1-9][0-9]*$ ]] || ! _merge_lease_valid_base "${lease_base}"; then
		MERGE_LEASE_OUTCOME="unavailable"
		MERGE_LEASE_REASON="invalid_input"
		_merge_lease_log "${lease_pr}" "${lease_base}" "${lease_mode}" unavailable invalid_input
		# No record was read in this call: holder `-`, not a stale MERGE_LEASE_PR.
		_merge_lease_metric unavailable "${lease_base}" "${lease_pr}" "${lease_mode}" invalid_input "" "" - || true
		return 0
	fi
	# Issue #10612: a PR whose template change left a `.claude/` live copy
	# behind (or whose check failed) waits, labelled like the final_ci_pending
	# wait, in update and merge mode, before any record read: it never takes
	# a lease slot, and a PR that already holds a slot gives it back with no
	# skip entry (issue #10888; after the label, so the tick sees a queued
	# waiter and re-checks it). Check mode only; the tick (apply mode) posts
	# the visible hold. Outside the sync repository no API call; inside it, the
	# PR's file list (reused from the freshness check or the train when they
	# already read it, else one pulls/<n>/files read per PR per process).
	if declare -F _claude_live_copy_premerge_hold >/dev/null 2>&1; then
		local lease_hold_rc=0
		_claude_live_copy_premerge_hold check "${lease_pr}" "${lease_head}" "${lease_base}" || lease_hold_rc=$?
		if [ "${lease_hold_rc}" -ne 0 ]; then
			MERGE_LEASE_BLOCKER=""
			MERGE_LEASE_OUTCOME="wait"
			MERGE_LEASE_REASON="claude_live_copy_hold"
			[ "${lease_hold_rc}" -eq 1 ] || MERGE_LEASE_REASON="claude_live_copy_unknown"
			_merge_lease_log "${lease_pr}" "${lease_base}" "${lease_mode}" wait "${MERGE_LEASE_REASON}"
			_merge_lease_metric wait "${lease_base}" "${lease_pr}" "${lease_mode}" "${MERGE_LEASE_REASON}" || true
			# A failed label keeps the slot: without the label the tick would
			# see neither a holder nor a waiter, and its holder path (idle
			# revoke, TTL) still recovers a PR that keeps its row.
			local lease_hold_labelled=0
			_merge_lease_label_wait "${lease_pr}" && lease_hold_labelled=1
			# A head_moved result means a newer push (and run) owns the PR:
			# that run's slot is not this run's to give back.
			if [ "${lease_hold_labelled}" = 1 ] && declare -F _merge_lease_release_hold_holder >/dev/null 2>&1 \
				&& [ "${CLAUDE_LIVE_COPY_HOLD_REASON:-}" != "head_moved" ]; then
				# Subshell: the release re-reads the record, and callers keep
				# seeing exactly the globals of a wait that read no record.
				( _merge_lease_release_hold_holder "${lease_pr}" "${lease_base}" "${lease_head}" "${MERGE_LEASE_REASON}" "${lease_mode}" ) || true
			fi
			return 1
		fi
	fi
	# Phase 5 (Refs #9781): above 1, or with 2+ live holders in the record,
	# _merge_lease_gate_multi decides; otherwise the single-holder code below
	# runs unchanged.
	lease_max_holders="$(_merge_lease_max_holders)"
	for lease_attempt in 1 2; do
		lease_rc=0
		_merge_lease_read "${lease_base}" || lease_rc=$?
		if [ "${lease_rc}" -eq 1 ]; then
			MERGE_LEASE_OUTCOME="unavailable"
			MERGE_LEASE_REASON="read_failed"
			echo "::warning::$(_merge_lease_log "${lease_pr}" "${lease_base}" "${lease_mode}" unavailable read_failed) (fail-open: proceeding as before the lease)"
			_merge_lease_metric unavailable "${lease_base}" "${lease_pr}" "${lease_mode}" read_failed || true
			return 0
		fi
		if [ "${lease_rc}" -eq 0 ] && [ "${MERGE_LEASE_HOLDER_COUNT:-0}" -ge 1 ] \
			&& { [ "${lease_max_holders}" -gt 1 ] || [ "${MERGE_LEASE_HOLDER_COUNT:-0}" -gt 1 ]; }; then
			lease_multi_rc=0
			_merge_lease_gate_multi "${lease_pr}" "${lease_base}" "${lease_head}" "${lease_mode}" "${lease_max_holders}" "${lease_ready_first}" || lease_multi_rc=$?
			[ "${lease_multi_rc}" -eq 3 ] && continue
			return "${lease_multi_rc}"
		fi
		if [ "${lease_rc}" -eq 0 ] && _merge_lease_is_held && [ "${MERGE_LEASE_PR}" != "${lease_pr}" ]; then
			MERGE_LEASE_BLOCKER="${MERGE_LEASE_PR}"
			if [ "${lease_mode}" = "merge" ]; then
				if [ "${MERGE_LEASE_PATHS}" != "*" ]; then
					# Issue #10980: one files read for the paths and the security scan.
					_merge_lease_security_files_prefetch "${lease_pr}"
					if ! lease_own_paths="$(_merge_lease_pr_paths "${lease_pr}")"; then
						_MERGE_LEASE_PR_FILES_JSON=""
						_MERGE_LEASE_PR_FILES_JSON_FOR=""
						_MERGE_LEASE_PR_FILES_FAILED_FOR=""
						MERGE_LEASE_OUTCOME="unavailable"
						MERGE_LEASE_REASON="pr_files_failed"
						echo "::warning::$(_merge_lease_log "${lease_pr}" "${lease_base}" merge unavailable pr_files_failed) (fail-open)"
						_merge_lease_metric unavailable "${lease_base}" "${lease_pr}" merge pr_files_failed || true
						return 0
					fi
					_MERGE_LEASE_PR_FILES_JSON=""
					_MERGE_LEASE_PR_FILES_JSON_FOR=""
					_MERGE_LEASE_PR_FILES_FAILED_FOR=""
				fi
				MERGE_LEASE_SOFT_SHARED=""
				if ! _merge_lease_paths_intersect "${MERGE_LEASE_PATHS}" "${lease_own_paths:-*}" "${lease_head}" "${MERGE_LEASE_HEAD:-}" "${MERGE_LEASE_PR}" "${lease_base}"; then
					MERGE_LEASE_OUTCOME="no_overlap"
					MERGE_LEASE_REASON="no_shared_paths_with_holder"
					# Phase 4 (Refs #9781): cleared only by a clean merge-tree
					# probe of soft paths shared with the holder.
					[ -n "${MERGE_LEASE_SOFT_SHARED}" ] && MERGE_LEASE_REASON="soft_paths_merge_clean"
					_merge_lease_log "${lease_pr}" "${lease_base}" merge proceed "${MERGE_LEASE_REASON}"
					_merge_lease_metric proceed "${lease_base}" "${lease_pr}" merge "${MERGE_LEASE_REASON}" || true
					return 0
				fi
				MERGE_LEASE_REASON="holder_shares_paths"
			else
				MERGE_LEASE_REASON="held"
			fi
			MERGE_LEASE_OUTCOME="wait"
			_merge_lease_log "${lease_pr}" "${lease_base}" "${lease_mode}" wait "${MERGE_LEASE_REASON}"
			_merge_lease_metric wait "${lease_base}" "${lease_pr}" "${lease_mode}" "${MERGE_LEASE_REASON}" || true
			_merge_lease_label_wait "${lease_pr}"
			return 1
		fi
		if [ "${lease_mode}" = "merge" ]; then
			MERGE_LEASE_OUTCOME="free"
			[ "${lease_rc}" -eq 0 ] && _merge_lease_is_held && MERGE_LEASE_OUTCOME="self"
			MERGE_LEASE_REASON="${MERGE_LEASE_OUTCOME}"
			_merge_lease_log "${lease_pr}" "${lease_base}" merge proceed "${MERGE_LEASE_OUTCOME}"
			_merge_lease_metric proceed "${lease_base}" "${lease_pr}" merge "${MERGE_LEASE_OUTCOME}" || true
			return 0
		fi
		# Update mode, lease free or already ours. A free lease goes to the
		# first PR in queue order; ours is renewed.
		if ! { [ "${lease_rc}" -eq 0 ] && _merge_lease_is_held && [ "${MERGE_LEASE_PR}" = "${lease_pr}" ]; }; then
			lease_pulls_json="$(gh_retry _safe_gh_jq --paginate --slurp "repos/${lease_repo}/pulls?state=open&base=$(printf '%s' "${lease_base}" | jq -sRr @uri)&per_page=100" 2>/dev/null)" || lease_pulls_json=""
			if jq -e 'type == "array"' >/dev/null 2>&1 <<< "${lease_pulls_json}"; then
				# Issue #10980: a same-repository PR whose diff carries a security
				# changelog fragment ranks with the priority group in this call.
				local lease_security_csv=""
				lease_security_csv="$(_merge_lease_security_priority_csv "${lease_pr}" "${lease_pulls_json}")" || lease_security_csv=""
				if _merge_lease_revoke_enabled; then
					# Phase 2: a PR on the record's skip list (unchanged head) does
					# not jump ahead of another waiter; with no other waiter it
					# still acquires, and its write drops its own entry. Issue #9983
					# G5: a soft entry whose head-gate passed no longer blocks.
					_merge_lease_skips_effective "${MERGE_LEASE_SKIPS:-}" "${lease_pulls_json}" "${lease_pr}"
					# Issue #11342: a hold-labelled waiter is passed over in the
					# ranking (the tick never grants it either).
					lease_first="$(_merge_lease_queue_first "${lease_pulls_json}" "${lease_pr}" "${MERGE_LEASE_SKIPS_EFFECTIVE:-}" "" "${lease_security_csv}" 1)"
				else
					lease_first="$(_merge_lease_queue_first "${lease_pulls_json}" "${lease_pr}" "" "" "${lease_security_csv}")"
				fi
				if printf '%s' "${lease_pulls_json}" | jq -e --argjson n "${lease_pr}" --arg l "${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}" \
					'[ .[]? | if type == "array" then .[] else . end | select(type == "object" and .number == $n) | (.labels // [])[] | (if type == "object" then .name else . end) | select(. == $l) ] | length > 0' >/dev/null 2>&1; then
					lease_was_waiting=1
				fi
				# Issue #10241 (G4): a caller whose `ai/issue-<n>` source issue is
				# closed as not planned never acquires a free lease; one batched read
				# of the caller's own row (fail open). Unlabelled, like the tick.
				if _merge_lease_revoke_enabled && _merge_lease_source_issue_guard_enabled \
					&& grep -qx -- "${lease_pr}" <<< "$(_merge_lease_not_planned_source_prs "$(jq -c --argjson n "${lease_pr}" '[ .[]? | if type == "array" then .[] else . end | select(type == "object" and .number == $n) ]' <<< "${lease_pulls_json}" 2>/dev/null || echo '[]')" \
						"${lease_base}" "${lease_pr}" update)"; then
					MERGE_LEASE_OUTCOME="wait"
					MERGE_LEASE_REASON="source_issue_not_planned"
					_merge_lease_log "${lease_pr}" "${lease_base}" update skipped source_issue_not_planned
					_merge_lease_metric skipped "${lease_base}" "${lease_pr}" update source_issue_not_planned || true
					[ "${lease_was_waiting}" = "1" ] && _merge_lease_unlabel_wait "${lease_pr}"
					return 1
				fi
				if [ -n "${lease_first}" ] && [ "${lease_first}" != "${lease_pr}" ]; then
					MERGE_LEASE_BLOCKER="${lease_first}"
					MERGE_LEASE_OUTCOME="wait"
					MERGE_LEASE_REASON="queued_behind"
					# Issue #11342: report the live holder (`-` here), not the
					# released record's last pr=; MERGE_LEASE_PR itself is kept.
					local lease_reported_holder
					lease_reported_holder="$(_merge_lease_reported_holder "${lease_pulls_json}")"
					MERGE_LEASE_PR="${lease_reported_holder}" _merge_lease_log "${lease_pr}" "${lease_base}" update wait queued_behind
					_merge_lease_metric wait "${lease_base}" "${lease_pr}" update queued_behind "" "" "${lease_reported_holder}" || true
					_merge_lease_label_wait "${lease_pr}" "${lease_pulls_json}"
					return 1
				fi
			fi
			# An unreadable listing proves no queue: take the lease (fail-open).
		fi
		local lease_keep_acquired=""
		if [ "${lease_rc}" -eq 0 ] && _merge_lease_is_held && [ "${MERGE_LEASE_PR}" = "${lease_pr}" ]; then
			# Renewal. A holder past MERGE_LEASE_MAX_HOLD_MINUTES since it
			# first acquired keeps the lease only until its current expiry,
			# so a holder whose update keeps failing cannot hold it forever.
			lease_keep_acquired="${MERGE_LEASE_ACQUIRED:-0}"
			if [ "${lease_keep_acquired}" -gt 0 ] && [ $(( $(date -u +%s) - lease_keep_acquired )) -ge "$(_merge_lease_max_hold_seconds)" ]; then
				MERGE_LEASE_OUTCOME="self"
				MERGE_LEASE_REASON="max_hold_reached"
				_merge_lease_log "${lease_pr}" "${lease_base}" update proceed max_hold_reached
				_merge_lease_metric proceed "${lease_base}" "${lease_pr}" update max_hold_reached "$(_merge_lease_metric_hold_seconds "${lease_keep_acquired}" 2>/dev/null)" || true
				return 0
			fi
		fi
		# Issue #10317: ready-first on a fresh direct acquire. Our own record
		# (held, live or past expiry) is a renewal and is never checked.
		if [ "${lease_ready_first}" = "ready_first" ] \
			&& ! { [ "${lease_rc}" -eq 0 ] && [ "${MERGE_LEASE_PR:-}" = "${lease_pr}" ] && [ "${MERGE_LEASE_STATE:-}" = "held" ]; } \
			&& ! _merge_lease_direct_ready "${lease_pr}" "${lease_base}" "${lease_head}" "${lease_pulls_json}"; then
			MERGE_LEASE_BLOCKER=""
			MERGE_LEASE_OUTCOME="wait"
			MERGE_LEASE_REASON="final_ci_pending"
			# Issue #11342: the live holder, not the record's last pr=.
			local lease_fcp_holder
			lease_fcp_holder="$(_merge_lease_reported_holder "${lease_pulls_json}")"
			MERGE_LEASE_PR="${lease_fcp_holder}" _merge_lease_log "${lease_pr}" "${lease_base}" update wait final_ci_pending
			_merge_lease_metric wait "${lease_base}" "${lease_pr}" update final_ci_pending "" "" "${lease_fcp_holder}" || true
			_merge_lease_label_wait "${lease_pr}" "${lease_pulls_json}"
			return 1
		fi
		[ -n "${lease_own_paths}" ] || lease_own_paths="$(_merge_lease_pr_paths "${lease_pr}" 2>/dev/null || true)"
		lease_rc=0
		_merge_lease_write "${lease_base}" held "${lease_pr}" "${lease_head}" "${lease_own_paths:-*}" "${lease_keep_acquired}" || lease_rc=$?
		case "${lease_rc}" in
			0)
				if [ "${MERGE_LEASE_PR:-}" = "${lease_pr}" ] && [ "${MERGE_LEASE_STATE:-}" = "held" ]; then
					MERGE_LEASE_OUTCOME="renewed"
				else
					MERGE_LEASE_OUTCOME="acquired"
				fi
				MERGE_LEASE_PR="${lease_pr}"
				MERGE_LEASE_STATE="held"
				MERGE_LEASE_REASON="${MERGE_LEASE_OUTCOME}"
				_merge_lease_log "${lease_pr}" "${lease_base}" update "${MERGE_LEASE_OUTCOME}" "ttl_s=$(_merge_lease_ttl_seconds)"
				# Our own record past expiry leaves lease_keep_acquired empty, so the
				# write stamped acquired=now: for the metric that is a new hold
				# (event=acquired hold_s=0). The MERGE_LEASE line keeps `renewed`.
				if [ "${MERGE_LEASE_OUTCOME}" = "renewed" ] && [ -n "${lease_keep_acquired}" ]; then
					_merge_lease_metric renewed "${lease_base}" "${lease_pr}" update renewed "$(_merge_lease_metric_hold_seconds "${lease_keep_acquired}" 2>/dev/null)" || true
				else
					_merge_lease_metric acquired "${lease_base}" "${lease_pr}" update acquired 0 || true
				fi
				[ "${lease_was_waiting}" = "1" ] && _merge_lease_unlabel_wait "${lease_pr}"
				return 0
				;;
			3)
				# Lost the race: decide again on the record that won.
				_merge_lease_log "${lease_pr}" "${lease_base}" update retry lost_race
				_merge_lease_metric retry "${lease_base}" "${lease_pr}" update lost_race || true
				continue
				;;
			*)
				MERGE_LEASE_OUTCOME="unavailable"
				MERGE_LEASE_REASON="write_failed"
				echo "::warning::$(_merge_lease_log "${lease_pr}" "${lease_base}" update unavailable write_failed) (fail-open: updating as before the lease; check that GitHub accepts ${MERGE_LEASE_REF_PREFIX:-refs/merge-lease/} refs)"
				_merge_lease_metric unavailable "${lease_base}" "${lease_pr}" update write_failed || true
				return 0
				;;
		esac
	done
	MERGE_LEASE_OUTCOME="unavailable"
	MERGE_LEASE_REASON="contended"
	echo "::warning::$(_merge_lease_log "${lease_pr}" "${lease_base}" "${lease_mode}" unavailable contended) (fail-open)"
	_merge_lease_metric unavailable "${lease_base}" "${lease_pr}" "${lease_mode}" contended || true
	return 0
}

# ---------------------------------------------------------------------------
# Final-CI merge resume (2026-11-17, Q4: A).
#
# Why: the merge paths wait at most AUTO_MERGE_CHECKS_WAIT_MINUTES (45) for
# the head's final CI run, holding a runner. With the pool congested a final
# run took 1.5-2.5 hours, so the wait timed out (#9603 gave up 76 s before
# its run went green) and nothing merged the PR when CI later passed: only the
# 30-minute sweep re-dispatched a whole review run, which then queued for
# hours behind ~66 others (#9545, #9597, #9603 on 2026-11-17).
#
# When a merge path's wait (AUTO_MERGE_CHECKS_WAIT_MINUTES > 0) times out,
# _pr_final_ci_merge_pending_mark records the approval on the head itself: a
# `pending` commit status FINAL_CI_MERGE_PENDING_CONTEXT
# (default ai-review/final-ci-merge-pending) on that SHA, posted by the
# pipeline token, plus the PR label FINAL_CI_MERGE_PENDING_LABEL
# (default ai:final-ci-merge-pending) so the tick can find it with the open-PR
# listing it already reads. The status is the authorization (SHA-bound, only
# writers can post statuses, and the tick checks its creator); the label is
# only an index. The merge-train release step (every poll tick) then enables
# head-bound auto-merge once the final CI run is green (see
# scripts/review_merge_train.sh _mt_final_ci_merge_resume).
#
# Issue #11511: an optional third argument names why the head is marked.
# `checks_wait_timeout` (the default; any unknown value maps to it) is the
# timed-out wait above, byte-for-byte as before. `open_guard_unavailable` is a
# review merge path whose live PR read (_pr_merge_open_guard) failed with
# reason=pr_state_unavailable (e.g. GH_PAT budget at remaining=0): the status
# description then carries the `(open_guard_unavailable)` token, and the tick
# retries that head with a time bound (MERGE_OPEN_GUARD_RETRY_MAX_HOURS,
# default 24) and also on a base without a named CI check. Incident:
# fun-token-multi-chain PR 1086 sat green and approved for 9 days because no
# new review run came after the read failed.
#
# Issue #11721: `ci_attempt_cancelled` is a merge-path wait that saw the
# head's final CI attempt cancelled (_pr_final_ci_attempt_cancelled, or every
# CI run cancelled: reason=ci_run_cancelled). The description carries the
# `(ci_attempt_cancelled)` token; the tick merges once a rerun on the same
# head passes and drops the label when the rerun really fails. Incident:
# PR #11694 (2026-12-22) was refused on attempt 1's cancelled jobs and stayed
# open after attempt 2 passed.
#
# Env: FINAL_CI_MERGE_RESUME_ENABLED (default true). API: one status POST and
# one label POST per timed-out wait or refused merge path. Log:
# `FINAL_CI_MERGE_PENDING pr=<n> head=<sha>
# outcome=marked|failed|disabled|skipped reason=<token>`.
# Output: PR_FINAL_CI_MERGE_PENDING_OUTCOME=marked|failed|disabled|skipped
# (callers word their own warning from it). Always returns 0.
# ---------------------------------------------------------------------------
# shellcheck disable=SC2034  # PR_FINAL_CI_MERGE_PENDING_OUTCOME is read by callers
_pr_final_ci_merge_pending_mark()
{
	local pending_pr="$1" pending_head="$2" pending_reason="${3:-checks_wait_timeout}" pending_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local pending_description="Approved; merges when this head's final CI run passes"
	PR_FINAL_CI_MERGE_PENDING_OUTCOME=""
	case "${pending_reason}" in
		open_guard_unavailable)
			pending_description="Merge open-guard read failed (open_guard_unavailable); the merge-train poll tick retries the merge"
			;;
		ci_attempt_cancelled)
			pending_description="Final CI attempt cancelled (ci_attempt_cancelled); merges when a rerun on this head passes"
			;;
		*)
			pending_reason="checks_wait_timeout"
			;;
	esac
	case "$(printf '%s' "${FINAL_CI_MERGE_RESUME_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
		true|1|yes|on) ;;
		*)
			PR_FINAL_CI_MERGE_PENDING_OUTCOME="disabled"
			echo "FINAL_CI_MERGE_PENDING pr=${pending_pr:-?} head=${pending_head:-?} outcome=disabled reason=switch_off"
			return 0
			;;
	esac
	if ! [[ "${pending_pr}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${pending_head}" =~ ^[0-9a-f]{40}$ ]]; then
		PR_FINAL_CI_MERGE_PENDING_OUTCOME="skipped"
		echo "FINAL_CI_MERGE_PENDING pr=${pending_pr:-?} head=${pending_head:-?} outcome=skipped reason=invalid_input"
		return 0
	fi
	if ! gh_retry _safe_gh_jq -X POST "repos/${pending_repo}/statuses/${pending_head}" \
		-f state=pending -f "context=${FINAL_CI_MERGE_PENDING_CONTEXT:-ai-review/final-ci-merge-pending}" \
		-f "description=${pending_description}" >/dev/null 2>&1; then
		PR_FINAL_CI_MERGE_PENDING_OUTCOME="failed"
		echo "::warning::FINAL_CI_MERGE_PENDING pr=${pending_pr} head=${pending_head} outcome=failed reason=status_post_failed (the review sweep still retries)"
		return 0
	fi
	if ! GH_RETRY_IDEMPOTENT=true gh_retry _safe_gh_jq -X POST "repos/${pending_repo}/issues/${pending_pr}/labels" \
		-f "labels[]=${FINAL_CI_MERGE_PENDING_LABEL:-ai:final-ci-merge-pending}" >/dev/null 2>&1; then
		PR_FINAL_CI_MERGE_PENDING_OUTCOME="failed"
		echo "::warning::FINAL_CI_MERGE_PENDING pr=${pending_pr} head=${pending_head} outcome=failed reason=label_post_failed (the review sweep still retries)"
		return 0
	fi
	PR_FINAL_CI_MERGE_PENDING_OUTCOME="marked"
	echo "FINAL_CI_MERGE_PENDING pr=${pending_pr} head=${pending_head} outcome=marked reason=${pending_reason}"
	return 0
}

# ---------------------------------------------------------------------------
# _pr_final_ci_attempt_cancelled <ci_name> [<blocking_run_ids_lines>] (issue #11721)
#
# Why: when a final CI run's attempt is cancelled (no droplet took its jobs,
# the scaler rerouted them, a backstop cancelled them) and rerun, the
# aggregate `lint` job of the cancelled attempt fails ("CI jobs that did not
# succeed: ..."). The review merge path read that as a real failure and
# refused the merge, the rerun then passed, and nothing merged the PR (PR
# #11694 and #11693 on 2026-12-22; #11694 was merged by hand an hour later).
#
# Input: the CI check name (the aggregate job). Optional second argument (the
# wait's blocking arm passes PR_CHECKS_LAST_BLOCKING_RUN_IDS): every
# `<run_id>:<conclusion>` line must name the candidate run, otherwise another
# required check failed for real (`false`); an empty list there is `unknown`.
# Reads only state _pr_head_ci_runs_pending filled in this poll
# (PR_CHECKS_RUNS_RAW_JSON, PR_CHECKS_RUNS_IDS, PR_CHECKS_RUNS_READ; §14).
# Candidate: the single bound CI run that is completed with conclusion
# `failure`; when no bound run failed, the single one completed `cancelled`
# (the jobs still decide). An earlier cancelled run next to a redispatched
# run that failed therefore picks the failed run. It must carry an integer id
# and run_attempt >= 1. The listing shows each run's latest attempt, so a
# started rerun is not completed and never reaches this probe.
# Classification of that attempt's jobs: `true` when every job completed, a
# job named <ci_name> is among them, every job that did not succeed, skip or
# stay neutral is either <ci_name> with conclusion `failure` or `cancelled`,
# and at least one `cancelled` job never started (no positive runner_id and a
# steps array with no step concluded success/failure). That is the
# no-annotation path of classify_cancelled_run in scripts/ci_cancelled_rerun.py:
# every ci.yml matrix sets `fail-fast: false`, so a job cut off at its own
# timeout-minutes (also `cancelled`) never leaves a never-started cancelled
# sibling, while a whole-run cancel mid-flight (backstop, scaler, a person)
# does. The annotation fallback for a run whose cancelled jobs all started is
# not available here, so that shape stays `false`. `false` otherwise (a real
# failure, timed_out, action_required, only started cancelled jobs, a
# fail-fast matrix whose failed leg cancelled the others, a null conclusion,
# a cancelled job without a steps array); `unknown` when the state cannot be
# read.
# Output: PR_CHECKS_WAIT_CI_CANCELLED=true|false|unknown and
# PR_CHECKS_WAIT_CI_CANCELLED_RUN=<run_id>/<attempt> (empty without a
# candidate). Always returns 0.
# API calls: at most one `actions/runs/<id>/attempts/<n>/jobs?per_page=100`
# read through _pr_checks_wait_read; none without a candidate or when another
# run blocks. Fail-open to today's behaviour: a failed, malformed or
# truncated read (total_count above the listed jobs) is `unknown`, and the
# caller then refuses without a mark exactly as before. Job names and
# conclusions reach jq only via --arg or stdin; the run id and attempt are
# validated as integers before they go into the URL path.
# ---------------------------------------------------------------------------
# shellcheck disable=SC2034  # PR_CHECKS_WAIT_CI_CANCELLED_RUN is read by callers
_pr_final_ci_attempt_cancelled()
{
	local cancel_ci_name="${1:-}" cancel_blocking="${2:-}" cancel_check_blocking=0
	local cancel_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local cancel_candidate="" cancel_run_id="" cancel_attempt="" cancel_line="" cancel_jobs="" cancel_verdict=""
	[ "$#" -ge 2 ] && cancel_check_blocking=1
	PR_CHECKS_WAIT_CI_CANCELLED="unknown"
	PR_CHECKS_WAIT_CI_CANCELLED_RUN=""
	[ "${PR_CHECKS_RUNS_READ:-}" = "true" ] && [ -n "${PR_CHECKS_RUNS_RAW_JSON:-}" ] || return 0
	[[ "${cancel_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || return 0
	case "${cancel_ci_name}" in
		""|none|__invalid__) return 0 ;;
	esac
	cancel_candidate="$(printf '%s' "${PR_CHECKS_RUNS_RAW_JSON}" | jq -r --arg ids "${PR_CHECKS_RUNS_IDS:-}" '
		($ids | split(",") | map(select(length > 0))) as $bound
		| [(.workflow_runs // [])[]? | select(type == "object")
			| select(((.id // "") | tostring) as $rid | ($bound | index($rid)) != null)
			| select(.status == "completed" and (.conclusion == "failure" or .conclusion == "cancelled"))]
		| (map(select(.conclusion == "failure"))) as $failed
		| (if ($failed | length) > 0 then $failed else . end)
		| if length == 1 and ((.[0].id | type) == "number") and ((.[0].run_attempt | type) == "number") and (.[0].run_attempt >= 1)
			then "\(.[0].id | floor) \(.[0].run_attempt | floor)"
			else "" end' 2>/dev/null | tail -n1)" || cancel_candidate=""
	read -r cancel_run_id cancel_attempt _ <<< "${cancel_candidate}" || true
	[[ "${cancel_run_id}" =~ ^[1-9][0-9]{0,19}$ ]] && [[ "${cancel_attempt}" =~ ^[1-9][0-9]{0,5}$ ]] || return 0
	PR_CHECKS_WAIT_CI_CANCELLED_RUN="${cancel_run_id}/${cancel_attempt}"
	if [ "${cancel_check_blocking}" = "1" ]; then
		[ -n "${cancel_blocking}" ] || return 0
		while IFS= read -r cancel_line; do
			[ -n "${cancel_line}" ] || continue
			if [ "${cancel_line%%:*}" != "${cancel_run_id}" ]; then
				PR_CHECKS_WAIT_CI_CANCELLED="false"
				return 0
			fi
		done <<< "${cancel_blocking}"
	fi
	cancel_jobs="$(_pr_checks_wait_read "repos/${cancel_repo}/actions/runs/${cancel_run_id}/attempts/${cancel_attempt}/jobs?per_page=100" 2>/dev/null)" || return 0
	cancel_verdict="$(printf '%s' "${cancel_jobs}" | jq -r --arg ci "${cancel_ci_name}" '
		def _never_started:
			((.runner_id | type) != "number" or .runner_id <= 0)
			and ((.steps | type) == "array")
			and all(.steps[]; (type == "object") and (((.conclusion // "") as $s | ($s == "success" or $s == "failure")) | not));
		if (type != "object") or ((.jobs | type) != "array") then "unknown"
		elif ((.total_count // 0) | type) != "number" then "unknown"
		elif (.total_count // 0) > (.jobs | length) then "unknown"
		elif any(.jobs[]; (type != "object") or (.status != "completed")) then "unknown"
		elif (any(.jobs[]; .name == $ci) | not) then "unknown"
		else
			[.jobs[] | select((.conclusion // "") as $c | ($c == "success" or $c == "skipped" or $c == "neutral") | not)] as $bad
			| if ($bad | all(.[]; (.name == $ci and .conclusion == "failure") or .conclusion == "cancelled"))
				and any(.jobs[]; .conclusion == "cancelled" and _never_started)
			then "true" else "false" end
		end' 2>/dev/null | tail -n1)" || cancel_verdict=""
	case "${cancel_verdict}" in
		true|false) PR_CHECKS_WAIT_CI_CANCELLED="${cancel_verdict}" ;;
	esac
	return 0
}

# Maps PR_CHECKS_WAIT_CI_CANCELLED to the `ci_attempt=` token of the
# AUTOFIX_AUTO_MERGE_CHECKS line (issue #11721): cancelled|failed|unknown.
_pr_wait_ci_attempt_token()
{
	case "${PR_CHECKS_WAIT_CI_CANCELLED:-}" in
		true) echo "cancelled" ;;
		false) echo "failed" ;;
		*) echo "unknown" ;;
	esac
}

# ---------------------------------------------------------------------------
# _pr_judge_merge_pending_mark <pr> <head_sha> <decision> [<base_sha>] [<wait kind>] (issue #9987)
#
# Why: the review-blocked judge waits for the merge lease before it posts
# ai-review/head-gate ("gates first"), and the lease tick refused a waiter
# without head-gate success (reason=no_head_gate), so a judge-approved PR on
# a busy lease never merged without a person (#9956 on 2026-11-23).
#
# When the judge defers a merge decision (merge, merge_with_followup or the
# terminal fix merge) with PR_BASE_FRESHNESS_OUTCOME=lease_wait, this posts a
# `success` commit status MERGE_LEASE_JUDGE_DECISION_CONTEXT on the judged
# head with the pipeline token. It only makes the waiter eligible for a lease
# grant (_merge_lease_pr_eligible); the merge itself still runs the judge's
# gates. ai-review/head-gate is not posted here.
#
# Off with MERGE_LEASE_REVOKE_ENABLED=false (Phase 2 off: no grant-time
# eligibility check reads it). API: one status POST per call, none when off
# or on invalid input. Fail-open: every outcome returns 0. Log:
# `JUDGE_MERGE_PENDING pr=<n> head=<sha> decision=<token>
# outcome=marked|failed|disabled|skipped reason=<token>`.
#
# <base_sha> (optional, issue #9991): the base tip the judge's freshness check
# compared (PR_BASE_FRESHNESS_BASE_SHA). When it is a full 40-hex SHA the
# description gains `; base=<sha>` (at most 123 characters, under GitHub's
# 140), so stall recovery (_rb_judge_verdict_wait_check in
# scripts/orchestrate_poll_process.sh) can tell whether the base moved under
# the PR's files since the decision. Without it the text is unchanged.
#
# <wait kind> (optional fifth argument, issue #11092): `lease_wait` (default;
# the text and log above) or `final_ci`, posted when the judge's checks wait
# timed out with the required CI check not green (final CI not dispatched,
# deferred or still running). The description is then `Review-blocked judge
# decided <decision>; waiting for final CI` (plus `; base=<sha>`, at most 117
# characters) and the log reason `final_ci_wait`. The review sweep reads that
# text back (judge_merge_pending_reason=final_ci, scripts/review_sweep_head_gate.sh)
# and dispatches final CI instead of re-running the judge. Any other value is
# treated as lease_wait. Every exit sets PR_JUDGE_MERGE_PENDING_OUTCOME
# (marked|failed|disabled|skipped).
# ---------------------------------------------------------------------------
# PR_JUDGE_MERGE_PENDING_OUTCOME is read by the caller (rb_judge_mark_final_ci_wait).
# shellcheck disable=SC2034
_pr_judge_merge_pending_mark()
{
	local jmp_pr="${1:-}" jmp_head="${2:-}" jmp_decision="${3:-}" jmp_repo="${PR_CHECKS_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
	local jmp_base="${4:-}" jmp_description="" jmp_kind="${5:-lease_wait}" jmp_reason="lease_wait"
	local -a jmp_url_args=()
	PR_JUDGE_MERGE_PENDING_OUTCOME=""
	[ "${jmp_kind}" = "final_ci" ] || jmp_kind="lease_wait"
	if ! _merge_lease_revoke_enabled; then
		PR_JUDGE_MERGE_PENDING_OUTCOME="disabled"
		echo "JUDGE_MERGE_PENDING pr=${jmp_pr:-?} head=${jmp_head:-?} decision=${jmp_decision:-?} outcome=disabled reason=switch_off"
		return 0
	fi
	if ! [[ "${jmp_pr}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${jmp_head}" =~ ^[0-9a-f]{40}$ ]]; then
		PR_JUDGE_MERGE_PENDING_OUTCOME="skipped"
		echo "JUDGE_MERGE_PENDING pr=? head=? decision=? outcome=skipped reason=invalid_input"
		return 0
	fi
	case "${jmp_decision}" in
		merge|merge_with_followup|terminal) ;;
		*)
			PR_JUDGE_MERGE_PENDING_OUTCOME="skipped"
			echo "JUDGE_MERGE_PENDING pr=${jmp_pr} head=${jmp_head} decision=? outcome=skipped reason=invalid_input"
			return 0
			;;
	esac
	if [[ "${RUN_URL:-}" =~ ^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/actions/runs/[0-9]+$ ]]; then
		jmp_url_args=(-f "target_url=${RUN_URL}")
	fi
	if [ "${jmp_kind}" = "final_ci" ]; then
		jmp_description="Review-blocked judge decided ${jmp_decision}; waiting for final CI"
		jmp_reason="final_ci_wait"
	else
		jmp_description="Review-blocked judge decided ${jmp_decision}; waiting for the merge lease"
	fi
	if [[ "${jmp_base}" =~ ^[0-9a-f]{40}$ ]]; then
		jmp_description="${jmp_description}; base=${jmp_base}"
	fi
	if ! gh_retry _safe_gh_jq -X POST "repos/${jmp_repo}/statuses/${jmp_head}" \
		-f state=success -f "context=${MERGE_LEASE_JUDGE_DECISION_CONTEXT:-ai-review/judge-merge-pending}" \
		-f "description=${jmp_description}" \
		${jmp_url_args[@]+"${jmp_url_args[@]}"} >/dev/null 2>&1; then
		PR_JUDGE_MERGE_PENDING_OUTCOME="failed"
		echo "::warning::JUDGE_MERGE_PENDING pr=${jmp_pr} head=${jmp_head} decision=${jmp_decision} outcome=failed reason=status_post_failed (stall recovery still re-runs the judge)"
		return 0
	fi
	PR_JUDGE_MERGE_PENDING_OUTCOME="marked"
	echo "JUDGE_MERGE_PENDING pr=${jmp_pr} head=${jmp_head} decision=${jmp_decision} outcome=marked reason=${jmp_reason}"
	return 0
}

# ---------------------------------------------------------------------------
# Verdict-wait dispatch skip switches (issue #9991; Refs #9987, #9939).
#
# _pr_verdict_wait_enabled: VERDICT_WAIT_DISPATCH_SKIP_ENABLED (default true;
# true/1/yes/on, case-insensitive). Shared by the review sweep
# (scripts/review_sweep_head_gate.sh, scripts/review_sweep_round_cap.sh) and
# stall recovery (_rb_judge_verdict_wait_check in
# scripts/orchestrate_poll_process.sh). Off restores the old dispatches, the
# old round-cap rule and no verdict-wait alerts.
#
# _pr_verdict_wait_alert_hours: prints VERDICT_WAIT_ALERT_HOURS (default 6);
# a value that is not a non-negative integer warns on stderr and prints 6.
# 0 turns the alert off. No API call in either.
# ---------------------------------------------------------------------------
_pr_verdict_wait_enabled()
{
	case "$(printf '%s' "${VERDICT_WAIT_DISPATCH_SKIP_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
		true|1|yes|on) return 0 ;;
	esac
	return 1
}

_pr_verdict_wait_alert_hours()
{
	local vwa_hours="${VERDICT_WAIT_ALERT_HOURS:-6}"
	if ! [[ "${vwa_hours}" =~ ^[0-9]{1,5}$ ]]; then
		echo "::warning::VERDICT_WAIT_ALERT_HOURS is not a non-negative integer; using 6." >&2
		vwa_hours=6
	fi
	echo "$((10#${vwa_hours}))"
}

# Issue #12533 (Q254 A): the merge hold for a must-fix review finding whose
# follow-up issue is routed to the PR's head branch.
#
# A PR is held exactly while an OPEN issue in the same repository, written by
# the pipeline account, has the title
#   Review findings the autofix editor cannot reach - PR #<pr>
# and, on lines outside code fences, both
#   <!-- AI_REVIEW_UNREACHABLE_ROUTE pr=<pr> route=pr_branch blocking=<k> -->
# (k > 0, exact PR number) and <!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr=<pr> -->.
# Closing that issue, for any reason, ends the hold; there is no clearing
# step and no ledger field, so a lost ledger cache cannot drop the hold.
# Reviewer excerpts sit inside fences, so reviewer text never creates a hold.
#
# Args: <repo> <pr> [pipeline login]. Prints one line, `held <n>` (highest
# matching issue), `clear` or `unreadable`, and sets
# PR_UNREACHABLE_MUST_FIX_HOLD_RESULT (held|clear|unreadable) and
# PR_UNREACHABLE_MUST_FIX_HOLD_ISSUE (0 unless held). `unreadable` counts as
# held for the attempt (fail closed); callers post the ai:must-fix-hold:v1
# marker with issue=0 so the review sweep retries it.
# Cost: one `gh issue list --state open --limit 500` (no --search: the index
# lags right after a create, #10564); one title search only when the list is
# full and nothing matched; one `GET user` only when a title-and-marker
# candidate exists and PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE has no login for
# this token. held/clear are cached per <repo>#<pr> for the rest of the shell
# (call it in the current shell to reuse the cache); unreadable never is.
# REVIEW_UNREACHABLE_FOLLOWUP_ENABLED=false|0|no|off turns the hold off (no
# call), as it does for the #10057 security hold. Logs one
# UNREACHABLE_MUST_FIX_HOLD pr= state= issue= source=read|cache reason=<token>
# line to stderr; no body text is logged.
_pr_must_fix_hold_self_login()
{
	local sl_token_fp="" sl_login=""
	PR_MUST_FIX_HOLD_SELF_LOGIN=""
	sl_token_fp="$(printf '%s|%s' "${GH_TOKEN:-}" "${GITHUB_TOKEN:-}" | sha256sum 2>/dev/null | cut -c1-64)"
	if [ -n "${sl_token_fp}" ] && [ "${PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE_KEY:-}" = "${sl_token_fp}" ]; then
		sl_login="${PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE:-}"
	fi
	if [ -z "${sl_login}" ]; then
		sl_login="$(gh_retry _safe_gh_jq user 2>/dev/null | jq -r 'if type == "object" then (.login // "") else "" end' 2>/dev/null | tail -n1)" || sl_login=""
		if [ -n "${sl_token_fp}" ] && [[ "${sl_login}" =~ ^[A-Za-z0-9][A-Za-z0-9-]*(\[bot\])?$ ]]; then
			PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE="${sl_login}"
			PR_CHECKS_GATE_SUP_SELF_LOGIN_CACHE_KEY="${sl_token_fp}"
		fi
	fi
	[[ "${sl_login}" =~ ^[A-Za-z0-9][A-Za-z0-9-]*(\[bot\])?$ ]] || return 1
	PR_MUST_FIX_HOLD_SELF_LOGIN="${sl_login}"
	return 0
}

# Reads the issue-list JSON on stdin; prints "<number>\t<login>" for every
# issue whose title and both markers (outside fences) match PR $1.
_pr_must_fix_hold_candidates()
{
	PYTHONDONTWRITEBYTECODE=1 python3 -I -B -c '
import json, re, sys
pr = sys.argv[1]
raw = sys.stdin.read()
# gh prints [] for no issues, so an empty stdout is an unusable read
# (unreadable, fail closed), not an empty list.
if not raw.strip():
	sys.exit(3)
try:
	rows = json.loads(raw)
except ValueError:
	sys.exit(3)
if not isinstance(rows, list):
	sys.exit(3)
title = "Review findings the autofix editor cannot reach - PR #" + pr
route_re = re.compile(r"<!-- AI_REVIEW_UNREACHABLE_ROUTE pr=" + pr + r" route=pr_branch blocking=([0-9]{1,7}) -->")
followup_line = "<!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr=" + pr + " -->"
fence_re = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
def outside_fence_lines(text):
	fence = None
	for raw in text.splitlines():
		match = fence_re.match(raw)
		if fence is None:
			if match:
				fence = match.group(1)
				continue
			yield raw.strip()
		elif match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence) and not match.group(2).strip():
			fence = None
for row in rows:
	if not isinstance(row, dict) or row.get("title") != title:
		continue
	number = row.get("number")
	body = row.get("body")
	author = row.get("author") or {}
	login = author.get("login") if isinstance(author, dict) else None
	if not isinstance(number, int) or number < 1 or not isinstance(body, str) or not isinstance(login, str) or not login:
		continue
	routed = False
	followup = False
	for line in outside_fence_lines(body):
		route_match = route_re.fullmatch(line)
		if route_match and int(route_match.group(1)) > 0:
			routed = True
		elif line == followup_line:
			followup = True
	if routed and followup:
		print(f"{number}\t{login}")
' "$1"
}

_pr_unreachable_must_fix_hold()
{
	local mf_repo="${1:-}" mf_pr="${2:-}" mf_login="${3:-}"
	local mf_switch="" mf_key="" mf_json="" mf_rows="" mf_cands="" mf_reason="none" mf_issue=0 mf_n="" mf_author="" mf_title=""
	PR_UNREACHABLE_MUST_FIX_HOLD_RESULT="unreadable"
	PR_UNREACHABLE_MUST_FIX_HOLD_ISSUE="0"
	mf_switch="$(printf '%s' "${REVIEW_UNREACHABLE_FOLLOWUP_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	case "${mf_switch}" in
		false|0|no|off)
			PR_UNREACHABLE_MUST_FIX_HOLD_RESULT="clear"
			echo "UNREACHABLE_MUST_FIX_HOLD pr=${mf_pr:-?} state=clear issue=0 source=read reason=disabled" >&2
			echo "clear"
			return 0
			;;
	esac
	if ! [[ "${mf_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || ! [[ "${mf_pr}" =~ ^[1-9][0-9]{0,9}$ ]]; then
		echo "UNREACHABLE_MUST_FIX_HOLD pr=unknown state=unreadable issue=0 source=read reason=invalid_input" >&2
		echo "unreadable"
		return 0
	fi
	mf_key="${mf_repo}#${mf_pr}"
	if [ "${PR_UNREACHABLE_MUST_FIX_HOLD_CACHE_KEY:-}" = "${mf_key}" ]; then
		case "${PR_UNREACHABLE_MUST_FIX_HOLD_CACHE_VALUE:-}" in
			clear)
				PR_UNREACHABLE_MUST_FIX_HOLD_RESULT="clear"
				echo "UNREACHABLE_MUST_FIX_HOLD pr=${mf_pr} state=clear issue=0 source=cache reason=none" >&2
				echo "clear"
				return 0
				;;
			held\ [1-9]*)
				PR_UNREACHABLE_MUST_FIX_HOLD_RESULT="held"
				PR_UNREACHABLE_MUST_FIX_HOLD_ISSUE="${PR_UNREACHABLE_MUST_FIX_HOLD_CACHE_VALUE#held }"
				echo "UNREACHABLE_MUST_FIX_HOLD pr=${mf_pr} state=held issue=${PR_UNREACHABLE_MUST_FIX_HOLD_ISSUE} source=cache reason=none" >&2
				echo "held ${PR_UNREACHABLE_MUST_FIX_HOLD_ISSUE}"
				return 0
				;;
		esac
	fi
	if ! mf_json="$(gh_retry gh issue list --repo "${mf_repo}" --state open --limit 500 --json number,title,body,author 2>/dev/null)" \
		|| ! mf_cands="$(printf '%s' "${mf_json}" | _pr_must_fix_hold_candidates "${mf_pr}")"; then
		echo "UNREACHABLE_MUST_FIX_HOLD pr=${mf_pr} state=unreadable issue=0 source=read reason=read_failed" >&2
		echo "unreadable"
		return 0
	fi
	if [ -z "${mf_cands}" ]; then
		mf_rows="$(printf '%s' "${mf_json}" | jq -r 'if type == "array" then length else 0 end' 2>/dev/null || echo 0)"
		if [[ "${mf_rows}" =~ ^[0-9]+$ ]] && [ "${mf_rows}" -ge 500 ]; then
			# The list is full: an older follow-up may sit beyond it. It is
			# not fresh, so the search index has it (one call, this path only).
			mf_title="Review findings the autofix editor cannot reach - PR #${mf_pr}"
			if ! mf_json="$(gh_retry gh issue list --repo "${mf_repo}" --state open --search "\"${mf_title}\" in:title" --limit 100 --json number,title,body,author 2>/dev/null)" \
				|| ! mf_cands="$(printf '%s' "${mf_json}" | _pr_must_fix_hold_candidates "${mf_pr}")"; then
				echo "UNREACHABLE_MUST_FIX_HOLD pr=${mf_pr} state=unreadable issue=0 source=read reason=read_failed" >&2
				echo "unreadable"
				return 0
			fi
		fi
	fi
	if [ -n "${mf_cands}" ]; then
		# Identity only with a candidate, as in the closed-follow-up lookup.
		if [ -z "${mf_login}" ]; then
			if _pr_must_fix_hold_self_login; then
				mf_login="${PR_MUST_FIX_HOLD_SELF_LOGIN}"
			fi
		fi
		if ! [[ "${mf_login}" =~ ^[A-Za-z0-9][A-Za-z0-9-]*(\[bot\])?$ ]]; then
			echo "UNREACHABLE_MUST_FIX_HOLD pr=${mf_pr} state=unreadable issue=0 source=read reason=identity_failed" >&2
			echo "unreadable"
			return 0
		fi
		mf_login="$(printf '%s' "${mf_login}" | tr '[:upper:]' '[:lower:]')"
		while IFS=$'\t' read -r mf_n mf_author; do
			[[ "${mf_n}" =~ ^[1-9][0-9]{0,9}$ ]] || continue
			[ "$(printf '%s' "${mf_author}" | tr '[:upper:]' '[:lower:]')" = "${mf_login}" ] || continue
			[ "${mf_n}" -gt "${mf_issue}" ] && mf_issue="${mf_n}"
		done <<< "${mf_cands}"
	fi
	PR_UNREACHABLE_MUST_FIX_HOLD_CACHE_KEY="${mf_key}"
	if [ "${mf_issue}" -gt 0 ]; then
		PR_UNREACHABLE_MUST_FIX_HOLD_RESULT="held"
		PR_UNREACHABLE_MUST_FIX_HOLD_ISSUE="${mf_issue}"
		PR_UNREACHABLE_MUST_FIX_HOLD_CACHE_VALUE="held ${mf_issue}"
		echo "UNREACHABLE_MUST_FIX_HOLD pr=${mf_pr} state=held issue=${mf_issue} source=read reason=${mf_reason}" >&2
		echo "held ${mf_issue}"
		return 0
	fi
	PR_UNREACHABLE_MUST_FIX_HOLD_RESULT="clear"
	PR_UNREACHABLE_MUST_FIX_HOLD_CACHE_VALUE="clear"
	echo "UNREACHABLE_MUST_FIX_HOLD pr=${mf_pr} state=clear issue=0 source=read reason=${mf_reason}" >&2
	echo "clear"
	return 0
}

# Issue #12533: one PR comment per head and issue when a merge is refused for
# the must-fix hold. Args: <repo> <pr> <head> <issue> (issue 0: the
# follow-up state could not be read). The last line is exactly
#   <!-- ai:must-fix-hold:v1 head=<sha> issue=<n> -->
# which scripts/review_security_hold_sweep.py reads to re-dispatch a review
# once the issue closes without a new commit (or, for issue=0, after 30
# minutes). Dedupe: one comment read (gh_pr_cached_read when the job cache is
# on), skipped when a comment by the pipeline login (or the signed-comment
# bot) already carries the marker line. One single-attempt POST. Logs
# UNREACHABLE_MUST_FIX_HOLD op=marker pr= head= issue= outcome=posted|exists|failed|skipped.
# Always returns 0.
_pr_must_fix_hold_marker_post()
{
	local mp_repo="${1:-}" mp_pr="${2:-}" mp_head="${3:-}" mp_issue="${4:-}"
	local mp_marker="" mp_comments="" mp_found="" mp_body="" mp_login=""
	if ! [[ "${mp_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || ! [[ "${mp_pr}" =~ ^[1-9][0-9]{0,9}$ ]] \
		|| ! [[ "${mp_head}" =~ ^[0-9a-f]{40}$ ]] || ! [[ "${mp_issue}" =~ ^(0|[1-9][0-9]{0,9})$ ]]; then
		echo "UNREACHABLE_MUST_FIX_HOLD op=marker pr=${mp_pr:-?} head=${mp_head:-?} issue=${mp_issue:-?} outcome=skipped"
		return 0
	fi
	mp_marker="<!-- ai:must-fix-hold:v1 head=${mp_head} issue=${mp_issue} -->"
	if _pr_must_fix_hold_self_login; then
		mp_login="$(printf '%s' "${PR_MUST_FIX_HOLD_SELF_LOGIN}" | tr '[:upper:]' '[:lower:]')"
	fi
	if [ -n "${GH_PR_READ_CACHE_JOB:-}" ] && type gh_pr_cached_read >/dev/null 2>&1; then
		mp_comments="$(gh_pr_cached_read issue_comments "${mp_repo}" "${mp_pr}" 2>/dev/null)" || mp_comments=""
	else
		mp_comments="$(gh_retry _safe_gh_jq --paginate --slurp "repos/${mp_repo}/issues/${mp_pr}/comments?per_page=100" 2>/dev/null)" || mp_comments=""
	fi
	# A failed identity read still dedupes against the signed-comment bot, so
	# it does not post a second marker every round.
	if [ -n "${mp_comments}" ]; then
		mp_found="$(printf '%s' "${mp_comments}" | jq -r --arg login "${mp_login}" --arg marker "${mp_marker}" '
			[ .[]? | if type == "array" then .[] else . end
			  | select(type == "object")
			  | select(((.user.login // "") | ascii_downcase) as $l | ($login != "" and $l == $login) or $l == "github-actions[bot]")
			  | (.body // "") | select(type == "string")
			  | select(split("\n") | map(gsub("^\\s+|\\s+$"; "")) | index($marker) != null) ]
			| length' 2>/dev/null | tail -n1)" || mp_found=""
	fi
	if [[ "${mp_found}" =~ ^[1-9][0-9]*$ ]]; then
		echo "UNREACHABLE_MUST_FIX_HOLD op=marker pr=${mp_pr} head=${mp_head} issue=${mp_issue} outcome=exists"
		return 0
	fi
	if [ "${mp_issue}" = "0" ]; then
		mp_body="$(printf '**Merge held.** The review could not read whether a must-fix follow-up issue for this PR is still open, so the merge of `%s` is held (fail closed). The scheduled sweep re-runs the review in about 30 minutes.\n\n%s' "${mp_head}" "${mp_marker}")"
	else
		mp_body="$(printf '**Merge held.** A must-fix review finding on a file the review editor may not change is tracked in follow-up issue #%s and is fixed on this PR'"'"'s head branch. The merge continues by itself once that issue closes.\n\n%s' "${mp_issue}" "${mp_marker}")"
	fi
	# One attempt only: a retried POST whose first response was lost would
	# post a duplicate marker.
	if _safe_gh_jq -X POST "repos/${mp_repo}/issues/${mp_pr}/comments" -f "body=${mp_body}" >/dev/null 2>&1; then
		echo "UNREACHABLE_MUST_FIX_HOLD op=marker pr=${mp_pr} head=${mp_head} issue=${mp_issue} outcome=posted"
	else
		echo "UNREACHABLE_MUST_FIX_HOLD op=marker pr=${mp_pr} head=${mp_head} issue=${mp_issue} outcome=failed"
	fi
	if type gh_pr_cache_evict >/dev/null 2>&1; then
		gh_pr_cache_evict "${mp_repo}" "${mp_pr}" issue_comments >/dev/null 2>&1 || true
	fi
	return 0
}

# Issue #12765: durable record of an unreachable security finding (#10057).
#
# The review ledger lives in the Actions cache, which is scoped by ref, so a
# workflow_dispatch run restores an older ledger than a pull_request run
# (PR #12745). The hold is therefore also written as pipeline-authored PR
# comments, which every run reads:
#   <!-- ai:security-hold:v1 pr=<pr> entry=<iss_id> path=<16hex> followup=<n|0> tracker=<n|0> -->
#   <!-- ai:security-hold-release:v1 pr=<pr> entry=<iss_id> head=<sha40> run=<id> -->
# path= is the first 16 hex of sha256(<file path>). followup= is the
# follow-up issue; tracker= is the operator-step tracker issue for a
# live-copy finding (#11917). Only full lines outside code fences count.
# Records (which only add a hold) are trusted from the pipeline login or
# github-actions[bot]; releases (which remove one) only from the pipeline
# login, or from a bot comment whose signature comment_signature.py verifies
# (it then reads as the pipeline login). The newest record line per entry
# wins, and a record line revokes every earlier release of its entry: a
# review that raises the finding again after a release re-posts the record
# (_pr_security_hold_record_post, rows with raised=1), so a release never
# outlives a later re-raise on the same head.
#
# The hold of an entry ends only when (1) its follow-up is CLOSED with
# stateReason COMPLETED (or its operator-step entry
# `review-live-copy-<pr>` is done) and (2) a trusted release marker names the
# PR's exact current head. A release is written only by a full review of that
# head, started after the close, whose fresh ledger raised no security
# finding on the same path (review_security_hold_release_decide in
# scripts/review_apply_fixes.sh). A local ledger / runtime TSV security entry
# with no record holds (reason=record_missing) and the review writes the
# record; fewer entries in a restored ledger never release anything.

# Prints the 16-hex path hash the markers carry.
_pr_security_hold_path_hash()
{
	printf '%s' "${1:-}" | sha256sum 2>/dev/null | cut -c1-16
}

# Reads the PR comment JSON (REST, flat or --slurp pages) on stdin. Args:
# <pr> <pipeline login, lowercase, may be empty> <ledger path|""> <tsv
# path|""> <comment_signature.py path|"">. Prints
#   REC\t<entry>\t<path hash>\t<followup>\t<tracker>   newest trusted record per entry
#   REL\t<entry>\t<head>                              trusted release
#   MISS\t<entry>\t<path hash>\t<followup>\t<tracker>  local security entry with no record
# Exit 3 on unusable input (fail closed).
_pr_security_hold_parse()
{
	PYTHONDONTWRITEBYTECODE=1 python3 -I -B -c '
import hashlib, json, os, re, sys
pr, login, ledger, tsv, sig_py = (sys.argv[1:6] + [""] * 5)[:5]
raw = sys.stdin.read()
if not raw.strip():
	sys.exit(3)
try:
	data = json.loads(raw)
except ValueError:
	sys.exit(3)
if not isinstance(data, list):
	sys.exit(3)
comments = []
for item in data:
	if isinstance(item, list):
		comments.extend(c for c in item if isinstance(c, dict))
	elif isinstance(item, dict):
		comments.append(item)
	else:
		sys.exit(3)
secret = os.environ.get("AI_COMMENT_SIGNING_SECRET", "")
if secret and sig_py and os.path.isfile(sig_py):
	try:
		import importlib.util
		spec = importlib.util.spec_from_file_location("_sec_hold_comment_signature", sig_py)
		module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(module)
		comments = [module.normalize_comment(c, secret) for c in comments]
	except Exception:
		pass
def order(c):
	cid = c.get("id")
	return (str(c.get("created_at") or ""), cid if isinstance(cid, int) else 0)
comments.sort(key=order)
ENTRY = r"iss_[0-9a-f]{16}(?::[0-9]{1,4})?"
NUM = r"(0|[1-9][0-9]{0,9})"
rec_re = re.compile(r"<!-- ai:security-hold:v1 pr=" + re.escape(pr) + r" entry=(" + ENTRY + r") path=([0-9a-f]{16}) followup=" + NUM + r" tracker=" + NUM + r" -->")
rel_re = re.compile(r"<!-- ai:security-hold-release:v1 pr=" + re.escape(pr) + r" entry=(" + ENTRY + r") head=([0-9a-f]{40}) run=([0-9]{1,20}) -->")
fence_re = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
def outside_fence_lines(text):
	fence = None
	for line in text.splitlines():
		match = fence_re.match(line)
		if fence is None:
			if match:
				fence = match.group(1)
				continue
			yield line.strip()
		elif match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence) and not match.group(2).strip():
			fence = None
records = {}
releases = []
for c in comments:
	user = c.get("user") if isinstance(c.get("user"), dict) else {}
	author = str(user.get("login") or "").lower()
	body = c.get("body")
	if not author or not isinstance(body, str):
		continue
	pipeline = bool(login) and author == login
	if not pipeline and author != "github-actions[bot]":
		continue
	for line in outside_fence_lines(body):
		match = rec_re.fullmatch(line)
		if match:
			records[match.group(1)] = (match.group(2), match.group(3), match.group(4))
			# A newer record revokes the earlier releases of its entry.
			releases = [rel for rel in releases if rel[0] != match.group(1)]
			continue
		match = rel_re.fullmatch(line)
		if match and pipeline and (match.group(1), match.group(2)) not in releases:
			releases.append((match.group(1), match.group(2)))
def path_hash(path):
	return hashlib.sha256(path.encode("utf-8", "surrogateescape")).hexdigest()[:16]
local = {}
if tsv and os.path.isfile(tsv):
	with open(tsv, encoding="utf-8", errors="replace") as fh:
		for line in fh:
			cols = line.rstrip("\n").split("\t")
			if len(cols) >= 5 and cols[4] == "true" and re.fullmatch(ENTRY, cols[0]):
				local[cols[0]] = cols[1]
if ledger and os.path.isfile(ledger):
	entry = None
	fields = {}
	with open(ledger, encoding="utf-8", errors="replace") as fh:
		for line in fh:
			line = line.rstrip("\n")
			if line.startswith("=== ENTRY ") and line.endswith(" ==="):
				entry = line[10:-4]
				fields = {}
			elif line == "=== END ENTRY ===":
				if entry and fields.get("STATUS") == "unreachable" and fields.get("UNREACHABLE_SECURITY") == "true" and re.fullmatch(ENTRY, entry):
					local.setdefault(entry, fields.get("FILE", ""))
				entry = None
			elif entry is not None and ": " in line:
				key, value = line.split(": ", 1)
				if key in ("FILE", "STATUS", "UNREACHABLE_SECURITY"):
					fields[key] = value
for entry in sorted(records):
	print("REC\t%s\t%s\t%s\t%s" % ((entry,) + records[entry]))
for entry, head in releases:
	print("REL\t%s\t%s" % (entry, head))
for entry in sorted(local):
	if entry not in records:
		print("MISS\t%s\t%s\t0\t0" % (entry, path_hash(local[entry])))
' "$@"
}

# Reads an operator-step tracker comment JSON on stdin. Args: <pr> <pipeline
# login, lowercase> [comment_signature.py]. Prints `done <updated_at>` when
# the newest pipeline-authored comment whose first line is
#   <!-- ai:operator-step:entry key=review-live-copy-<pr> -->
# has a done / resolved line or no `- [ ]` row (the rules of
# scripts/operator_step_issue.py), else `open` (also when no such entry).
# Exit 3 on unusable input.
_pr_security_hold_tracker_state()
{
	PYTHONDONTWRITEBYTECODE=1 python3 -I -B -c '
import json, os, re, sys
pr, login, sig_py = (sys.argv[1:4] + [""] * 3)[:3]
raw = sys.stdin.read()
if not raw.strip():
	sys.exit(3)
try:
	data = json.loads(raw)
except ValueError:
	sys.exit(3)
if not isinstance(data, list):
	sys.exit(3)
comments = []
for item in data:
	if isinstance(item, list):
		comments.extend(c for c in item if isinstance(c, dict))
	elif isinstance(item, dict):
		comments.append(item)
secret = os.environ.get("AI_COMMENT_SIGNING_SECRET", "")
if secret and sig_py and os.path.isfile(sig_py):
	try:
		import importlib.util
		spec = importlib.util.spec_from_file_location("_sec_hold_comment_signature", sig_py)
		module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(module)
		comments = [module.normalize_comment(c, secret) for c in comments]
	except Exception:
		pass
DONE_RE = re.compile(r"^<!-- ai:operator-step:done stable=([0-9a-f]{40}) -->$")
DONE_HEAD_RE = re.compile(r"^<!-- ai:operator-step:done head=([0-9a-f]{40}) reason=([a-z][a-z0-9_]{0,63}) -->$")
RESOLVED_RE = re.compile(r"^<!-- ai:operator-step:resolved release=stable status=(ahead|identical) -->$")
first = "<!-- ai:operator-step:entry key=review-live-copy-" + pr + " -->"
best = None
for c in comments:
	user = c.get("user") if isinstance(c.get("user"), dict) else {}
	body = c.get("body")
	cid = c.get("id")
	if not login or str(user.get("login") or "").lower() != login or not isinstance(body, str) or not isinstance(cid, int):
		continue
	raw_lines = body.replace("\r\n", "\n").split("\n")
	if raw_lines[0].strip() != first:
		continue
	if best is None or cid > best.get("id"):
		best = c
if best is None:
	print("open")
	sys.exit(0)
raw_lines = best["body"].replace("\r\n", "\n").split("\n")
lines = [line.strip() for line in raw_lines]
if any(DONE_RE.match(l) or DONE_HEAD_RE.match(l) or RESOLVED_RE.match(l) for l in lines) or not any(l.startswith("- [ ]") for l in raw_lines):
	print("done " + str(best.get("updated_at") or best.get("created_at") or ""))
else:
	print("open")
' "$@"
}

# Reads the PR comments for the security hold: the job cache when it is on,
# else one paginated read. Prints the JSON; returns 1 on a failed read.
_pr_security_hold_comments()
{
	local sc_repo="$1" sc_pr="$2" sc_out=""
	if [ -n "${GH_PR_READ_CACHE_JOB:-}" ] && type gh_pr_cached_read >/dev/null 2>&1; then
		sc_out="$(gh_pr_cached_read issue_comments "${sc_repo}" "${sc_pr}" 2>/dev/null)" || return 1
	else
		sc_out="$(gh_retry _safe_gh_jq --paginate --slurp "repos/${sc_repo}/issues/${sc_pr}/comments?per_page=100" 2>/dev/null)" || return 1
	fi
	[ -n "${sc_out}" ] || return 1
	printf '%s' "${sc_out}"
}

# _pr_unreachable_security_hold <repo> <pr> <head_sha> [pipeline login]
# The one reader of the #10057 security hold for every merge path. Prints
# `held <reason>`, `clear` or `unreadable`, and sets
# PR_UNREACHABLE_SECURITY_HOLD_RESULT (held|clear|unreadable),
# PR_UNREACHABLE_SECURITY_HOLD_REASON, PR_UNREACHABLE_SECURITY_HOLD_FOLLOWUP
# and PR_UNREACHABLE_SECURITY_HOLD_TRACKER (0 unless a held entry names one).
# Callers treat anything but `clear` as held (unreadable fails closed).
# Reasons: disabled, invalid_input, record_write_failed, read_failed,
# identity_failed, none, record_missing, head_unavailable,
# followup_read_failed, followup_pending, followup_open,
# followup_not_completed, release_missing, released.
# Cost: one PR comment read (gh_pr_cached_read issue_comments when the job
# cache is on); one `GET user` only when a marker is present (shared cache
# with the must-fix hold); one aliased GraphQL state read for every distinct
# follow-up, and one paginated comment read per distinct tracker, only when
# records exist. No existing call returns the follow-up state or the PR
# comments at these call sites, which is why the reads are made here (§14).
# held/clear are cached per <repo>#<pr>#<head> for the shell; unreadable
# never is. With PR_UNREACHABLE_SECURITY_HOLD_DETAIL_FILE set (no cache),
# one row per record is written there:
#   entry\tpath\tfollowup\ttracker\tcompleted(0|1)\tclosed_at\treleased(0|1)
# REVIEW_UNREACHABLE_FOLLOWUP_ENABLED=false|0|no|off returns clear (no call).
# Logs one UNREACHABLE_SECURITY_HOLD line to stderr; no body text.
_pr_unreachable_security_hold()
{
	local sh_repo="${1:-}" sh_pr="${2:-}" sh_head="${3:-}" sh_login="${4:-}"
	local sh_key="" sh_json="" sh_rows="" sh_sig_py="" sh_ledger="" sh_tsv="" sh_reason="none" sh_state=""
	local sh_records=0 sh_released=0 sh_fu=0 sh_tr=0 sh_query="" sh_aliases="" sh_states="" sh_n=""
	local sh_kind="" sh_entry="" sh_path="" sh_f="" sh_t="" sh_completed=0 sh_closed="" sh_rel=0 sh_st="" sh_sr="" sh_ca=""
	local sh_tracker_json="" sh_tracker_state="" sh_detail="${PR_UNREACHABLE_SECURITY_HOLD_DETAIL_FILE:-}"
	local -A sh_fstate=() sh_tstate=()
	PR_UNREACHABLE_SECURITY_HOLD_RESULT="unreadable"
	PR_UNREACHABLE_SECURITY_HOLD_REASON="unknown"
	PR_UNREACHABLE_SECURITY_HOLD_FOLLOWUP="0"
	PR_UNREACHABLE_SECURITY_HOLD_TRACKER="0"
	sh_head="$(printf '%s' "${sh_head}" | tr 'A-F' 'a-f')"
	_pr_security_hold_result()
	{
		PR_UNREACHABLE_SECURITY_HOLD_RESULT="$1"
		PR_UNREACHABLE_SECURITY_HOLD_REASON="$2"
		echo "UNREACHABLE_SECURITY_HOLD pr=${sh_pr:-?} head=${sh_head:-unknown} state=$1 records=${sh_records} released=${sh_released} followup=${PR_UNREACHABLE_SECURITY_HOLD_FOLLOWUP} tracker=${PR_UNREACHABLE_SECURITY_HOLD_TRACKER} source=$3 reason=$2" >&2
		case "$1" in
			held) echo "held $2" ;;
			*) echo "$1" ;;
		esac
	}
	case "$(printf '%s' "${REVIEW_UNREACHABLE_FOLLOWUP_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
		false|0|no|off)
			_pr_security_hold_result clear disabled read
			return 0
			;;
	esac
	if ! [[ "${sh_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || ! [[ "${sh_pr}" =~ ^[1-9][0-9]{0,9}$ ]]; then
		sh_pr="unknown"
		_pr_security_hold_result unreadable invalid_input read
		return 0
	fi
	[[ "${sh_head}" =~ ^[0-9a-f]{40}$ ]] || sh_head="unknown"
	if [ -n "${RUNTIME_DIR:-}" ] && [ -e "${RUNTIME_DIR}/review_security_hold_record_failed" ]; then
		_pr_security_hold_result unreadable record_write_failed read
		return 0
	fi
	sh_key="${sh_repo}#${sh_pr}#${sh_head}"
	if [ -z "${sh_detail}" ] && [ "${PR_UNREACHABLE_SECURITY_HOLD_CACHE_KEY:-}" = "${sh_key}" ]; then
		case "${PR_UNREACHABLE_SECURITY_HOLD_CACHE_VALUE:-}" in
			clear\ *)
				_pr_security_hold_result clear "${PR_UNREACHABLE_SECURITY_HOLD_CACHE_VALUE#clear }" cache
				return 0
				;;
			held\ *)
				_pr_security_hold_result held "${PR_UNREACHABLE_SECURITY_HOLD_CACHE_VALUE#held }" cache
				return 0
				;;
		esac
	fi
	if ! sh_json="$(_pr_security_hold_comments "${sh_repo}" "${sh_pr}")"; then
		_pr_security_hold_result unreadable read_failed read
		return 0
	fi
	if [ -z "${sh_login}" ] && grep -q 'ai:security-hold' <<<"${sh_json}"; then
		if _pr_must_fix_hold_self_login; then
			sh_login="${PR_MUST_FIX_HOLD_SELF_LOGIN}"
		else
			_pr_security_hold_result unreadable identity_failed read
			return 0
		fi
	fi
	sh_login="$(printf '%s' "${sh_login}" | tr '[:upper:]' '[:lower:]')"
	sh_sig_py="${BASH_SOURCE[0]%/*}/comment_signature.py"
	sh_ledger="${REVIEW_LEDGER_PATH:-.ai/review_issue_ledger/pr-${sh_pr}.txt}"
	[ -n "${RUNTIME_DIR:-}" ] && sh_tsv="${RUNTIME_DIR}/review_unreachable_all.tsv"
	if ! sh_rows="$(printf '%s' "${sh_json}" | _pr_security_hold_parse "${sh_pr}" "${sh_login}" "${sh_ledger}" "${sh_tsv}" "${sh_sig_py}")"; then
		_pr_security_hold_result unreadable read_failed read
		return 0
	fi
	sh_records="$(printf '%s\n' "${sh_rows}" | grep -c '^REC' || true)"
	if grep -q '^MISS' <<<"${sh_rows}"; then
		PR_UNREACHABLE_SECURITY_HOLD_CACHE_KEY="${sh_key}"
		PR_UNREACHABLE_SECURITY_HOLD_CACHE_VALUE="held record_missing"
		_pr_security_hold_result held record_missing read
		return 0
	fi
	if [ "${sh_records}" -eq 0 ]; then
		PR_UNREACHABLE_SECURITY_HOLD_CACHE_KEY="${sh_key}"
		PR_UNREACHABLE_SECURITY_HOLD_CACHE_VALUE="clear none"
		_pr_security_hold_result clear none read
		return 0
	fi
	if [ "${sh_head}" = "unknown" ]; then
		_pr_security_hold_result unreadable head_unavailable read
		return 0
	fi
	# Follow-up states: one aliased GraphQL call for every distinct number.
	sh_aliases="$(printf '%s\n' "${sh_rows}" | awk -F '\t' '$1 == "REC" && $4 != "0" { print $4 }' | LC_ALL=C sort -un | awk '{ printf "i%s: issue(number:%s){state stateReason closedAt} ", $1, $1 }')"
	if [ -n "${sh_aliases}" ]; then
		sh_query="query(\$owner:String!,\$name:String!){repository(owner:\$owner,name:\$name){ ${sh_aliases}}}"
		if ! sh_states="$(gh_retry _safe_gh_jq graphql -f "query=${sh_query}" -f "owner=${sh_repo%%/*}" -f "name=${sh_repo#*/}" 2>/dev/null \
			| jq -r 'if (.data.repository | type) == "object" then (.data.repository | to_entries[] | select(.key | test("^i[0-9]+$")) | select(.value | type == "object") | [(.key | ltrimstr("i")), (.value.state // ""), (.value.stateReason // ""), (.value.closedAt // "")] | @tsv) else error("no repository") end' 2>/dev/null)"; then
			_pr_security_hold_result unreadable followup_read_failed read
			return 0
		fi
		while IFS=$'\t' read -r sh_n sh_st sh_sr sh_ca; do
			[[ "${sh_n}" =~ ^[1-9][0-9]{0,9}$ ]] || continue
			sh_fstate["${sh_n}"]="${sh_st}|${sh_sr}|${sh_ca}"
		done <<< "${sh_states}"
		for sh_n in $(printf '%s\n' "${sh_rows}" | awk -F '\t' '$1 == "REC" && $4 != "0" { print $4 }' | LC_ALL=C sort -un); do
			if [ -z "${sh_fstate["${sh_n}"]:-}" ]; then
				_pr_security_hold_result unreadable followup_read_failed read
				return 0
			fi
		done
	fi
	# Operator-step trackers (live-copy findings): one read per tracker.
	for sh_n in $(printf '%s\n' "${sh_rows}" | awk -F '\t' '$1 == "REC" && $4 == "0" && $5 != "0" { print $5 }' | LC_ALL=C sort -un); do
		if ! sh_tracker_json="$(gh_retry _safe_gh_jq --paginate --slurp "repos/${sh_repo}/issues/${sh_n}/comments?per_page=100" 2>/dev/null)" \
			|| [ -z "${sh_login}" ] \
			|| ! sh_tracker_state="$(printf '%s' "${sh_tracker_json}" | _pr_security_hold_tracker_state "${sh_pr}" "${sh_login}" "${sh_sig_py}")"; then
			_pr_security_hold_result unreadable followup_read_failed read
			return 0
		fi
		sh_tstate["${sh_n}"]="${sh_tracker_state}"
	done
	[ -n "${sh_detail}" ] && : > "${sh_detail}"
	sh_state="clear"
	sh_reason="released"
	while IFS=$'\t' read -r sh_kind sh_entry sh_path sh_f sh_t; do
		[ "${sh_kind}" = "REC" ] || continue
		sh_completed=0
		sh_closed=""
		sh_rel=0
		sh_n=""
		if [ "${sh_f}" != "0" ]; then
			IFS='|' read -r sh_st sh_sr sh_ca <<< "${sh_fstate["${sh_f}"]}"
			if [ "${sh_st}" = "CLOSED" ] && [ "${sh_sr}" = "COMPLETED" ]; then
				sh_completed=1
				sh_closed="${sh_ca}"
			elif [ "${sh_st}" = "OPEN" ]; then
				sh_n="followup_open"
			else
				sh_n="followup_not_completed"
			fi
		elif [ "${sh_t}" != "0" ]; then
			case "${sh_tstate["${sh_t}"]:-open}" in
				done\ *)
					sh_completed=1
					sh_closed="${sh_tstate["${sh_t}"]#done }"
					;;
				*) sh_n="followup_open" ;;
			esac
		else
			sh_n="followup_pending"
		fi
		if [ "${sh_completed}" = "1" ]; then
			if grep -qxF -- "REL"$'\t'"${sh_entry}"$'\t'"${sh_head}" <<<"${sh_rows}"; then
				sh_rel=1
				sh_released=$((sh_released + 1))
			else
				sh_n="release_missing"
			fi
		fi
		[ -n "${sh_detail}" ] && printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "${sh_entry}" "${sh_path}" "${sh_f}" "${sh_t}" "${sh_completed}" "${sh_closed:--}" "${sh_rel}" >> "${sh_detail}"
		if [ -n "${sh_n}" ] && [ "${sh_state}" = "clear" ]; then
			sh_state="held"
			sh_reason="${sh_n}"
			sh_fu="${sh_f}"
			sh_tr="${sh_t}"
		fi
	done <<< "${sh_rows}"
	PR_UNREACHABLE_SECURITY_HOLD_FOLLOWUP="${sh_fu}"
	PR_UNREACHABLE_SECURITY_HOLD_TRACKER="${sh_tr}"
	if [ -z "${sh_detail}" ]; then
		PR_UNREACHABLE_SECURITY_HOLD_CACHE_KEY="${sh_key}"
		PR_UNREACHABLE_SECURITY_HOLD_CACHE_VALUE="${sh_state} ${sh_reason}"
	fi
	_pr_security_hold_result "${sh_state}" "${sh_reason}" read
	return 0
}

# _pr_security_hold_record_post <repo> <pr> <rows_file>
# Rows: entry\tfile path\tfollowup\ttracker[\traised] (0 when unknown).
# Posts one PR comment holding an ai:security-hold:v1 line for every row whose
# record is missing or changed (dedupe against trusted records from one
# comment read; a known follow-up is never replaced by 0/0). A row with
# raised=1 (this round raised a security finding on the file) whose entry has
# a live release is re-posted with the known numbers, which revokes the
# release (see _pr_security_hold_parse). The comment names each path in
# prose; the marker carries only its hash. One single-attempt POST (a retried
# POST whose response was lost would duplicate it), then the issue_comments
# job cache entry is evicted. On a failed POST, or a missing rows file, it
# touches ${RUNTIME_DIR}/review_security_hold_record_failed (every merge path
# of the job then reads unreadable) and returns 1; posted/exists clear that
# flag. A failed POST also writes the body to
# ${RUNTIME_DIR}/review_security_hold_record_pending.md, which the
# editor-summary comment carries, so runs without this job's flag (the
# poller's final merge) still read the hold. Logs UNREACHABLE_SECURITY_HOLD op=record pr= entries= outcome=posted|exists|failed|skipped.
_pr_security_hold_record_post()
{
	local rp_repo="${1:-}" rp_pr="${2:-}" rp_rows="${3:-}" rp_json="" rp_login="" rp_body="" rp_count=0
	if ! [[ "${rp_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || ! [[ "${rp_pr}" =~ ^[1-9][0-9]{0,9}$ ]] \
		|| [ -z "${rp_rows}" ] || [ ! -f "${rp_rows}" ]; then
		echo "UNREACHABLE_SECURITY_HOLD op=record pr=${rp_pr:-?} entries=0 outcome=skipped"
		[ -n "${RUNTIME_DIR:-}" ] && : > "${RUNTIME_DIR}/review_security_hold_record_failed"
		return 1
	fi
	if _pr_must_fix_hold_self_login; then
		rp_login="$(printf '%s' "${PR_MUST_FIX_HOLD_SELF_LOGIN}" | tr '[:upper:]' '[:lower:]')"
	fi
	# A failed read dedupes against nothing: a duplicate record is harmless
	# (same values, newest wins), a missing one is not.
	rp_json="$(_pr_security_hold_comments "${rp_repo}" "${rp_pr}")" || rp_json="[]"
	rp_body="$(printf '%s' "${rp_json}" | PYTHONDONTWRITEBYTECODE=1 python3 -I -B -c '
import hashlib, json, re, subprocess, sys
pr, login, rows_path, parse_out = sys.argv[1:5]
existing = {}
released = set()
for line in parse_out.splitlines():
	cols = line.split("\t")
	if len(cols) == 5 and cols[0] == "REC":
		existing[cols[1]] = (cols[2], cols[3], cols[4])
	elif len(cols) == 3 and cols[0] == "REL":
		released.add(cols[1])
ENTRY = re.compile(r"iss_[0-9a-f]{16}(?::[0-9]{1,4})?")
NUM = re.compile(r"0|[1-9][0-9]{0,9}")
def clean(text):
	text = re.sub(r"[\x00-\x1f\x7f`<>@\[\]()]", "", text)
	return text[:200] or "(unnamed file)"
bullets = []
markers = []
seen = set()
with open(rows_path, encoding="utf-8", errors="surrogateescape") as fh:
	for line in fh:
		cols = line.rstrip("\n").split("\t")
		if len(cols) < 4 or not ENTRY.fullmatch(cols[0]) or cols[0] in seen:
			continue
		seen.add(cols[0])
		followup = cols[2] if NUM.fullmatch(cols[2]) else "0"
		tracker = cols[3] if NUM.fullmatch(cols[3]) else "0"
		digest = hashlib.sha256(cols[1].encode("utf-8", "surrogateescape")).hexdigest()[:16]
		have = existing.get(cols[0])
		raised = len(cols) >= 5 and cols[4] == "1"
		if raised and have and cols[0] in released:
			# Raised again after a release: re-post to revoke it.
			if followup == "0" and tracker == "0":
				followup, tracker = have[1], have[2]
		elif have == (digest, followup, tracker):
			continue
		elif have and have[0] == digest and followup == "0" and tracker == "0" and (have[1] != "0" or have[2] != "0"):
			continue
		if followup != "0":
			where = "follow-up issue #" + followup
		elif tracker != "0":
			where = "operator-step entry on tracker issue #" + tracker
		else:
			where = "follow-up issue not filed yet"
		bullets.append("- `" + clean(cols[1]) + "` (" + where + ")")
		markers.append("<!-- ai:security-hold:v1 pr=%s entry=%s path=%s followup=%s tracker=%s -->" % (pr, cols[0], digest, followup, tracker))
if markers:
	print("**Merge held: security finding on a file the review editor may not change.**\n")
	print("The merge of this PR stays held until the follow-up below is closed as completed (or its operator-step entry is done) and a full review of the PR'"'"'s current head, started after that, no longer raises a security finding on the file. A person can still merge by hand.\n")
	print("\n".join(bullets))
	print("")
	print("\n".join(markers))
' "${rp_pr}" "${rp_login}" "${rp_rows}" "$(printf '%s' "${rp_json}" | _pr_security_hold_parse "${rp_pr}" "${rp_login}" "" "" "${BASH_SOURCE[0]%/*}/comment_signature.py" 2>/dev/null || true)")" || rp_body=""
	rp_count="$(printf '%s\n' "${rp_body}" | grep -c '^<!-- ai:security-hold:v1 ' || true)"
	if [ "${rp_count}" -eq 0 ]; then
		echo "UNREACHABLE_SECURITY_HOLD op=record pr=${rp_pr} entries=0 outcome=exists"
		[ -n "${RUNTIME_DIR:-}" ] && rm -f "${RUNTIME_DIR}/review_security_hold_record_failed" "${RUNTIME_DIR}/review_security_hold_record_pending.md"
		return 0
	fi
	if _safe_gh_jq -X POST "repos/${rp_repo}/issues/${rp_pr}/comments" -f "body=${rp_body}" >/dev/null 2>&1; then
		echo "UNREACHABLE_SECURITY_HOLD op=record pr=${rp_pr} entries=${rp_count} outcome=posted"
		[ -n "${RUNTIME_DIR:-}" ] && rm -f "${RUNTIME_DIR}/review_security_hold_record_failed" "${RUNTIME_DIR}/review_security_hold_record_pending.md"
		if type gh_pr_cache_evict >/dev/null 2>&1; then
			gh_pr_cache_evict "${rp_repo}" "${rp_pr}" issue_comments >/dev/null 2>&1 || true
		fi
		PR_UNREACHABLE_SECURITY_HOLD_CACHE_KEY=""
		return 0
	fi
	echo "UNREACHABLE_SECURITY_HOLD op=record pr=${rp_pr} entries=${rp_count} outcome=failed"
	if [ -n "${RUNTIME_DIR:-}" ]; then
		: > "${RUNTIME_DIR}/review_security_hold_record_failed"
		# The local flag holds only this job's merge paths. Keep the record
		# body so the editor-summary comment (posted later with retries,
		# scripts/review_autofix_step_post_editor_summary.sh) carries the
		# marker lines, and the poller and later runs read the hold too.
		printf '%s\n' "${rp_body}" > "${RUNTIME_DIR}/review_security_hold_record_pending.md" 2>/dev/null || true
	fi
	PR_UNREACHABLE_SECURITY_HOLD_CACHE_KEY=""
	return 1
}

# _pr_security_hold_release_post <repo> <pr> <head> <run_id> <entries_file>
# Entries: entry\thead, written by review_security_hold_release_decide. Posts
# one PR comment with an ai:security-hold-release:v1 line for every entry of
# <head> that has no trusted release for that head yet. One single-attempt
# POST, then the issue_comments cache entry is evicted. Returns 1 on a failed
# POST (the PR stays held; the next full review of the head writes it again).
# Logs UNREACHABLE_SECURITY_HOLD op=release pr= head= entries= outcome=posted|exists|failed|skipped.
_pr_security_hold_release_post()
{
	local lp_repo="${1:-}" lp_pr="${2:-}" lp_head="${3:-}" lp_run="${4:-}" lp_file="${5:-}" lp_json="" lp_login="" lp_parsed="" lp_body="" lp_count=0
	lp_head="$(printf '%s' "${lp_head}" | tr 'A-F' 'a-f')"
	if ! [[ "${lp_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || ! [[ "${lp_pr}" =~ ^[1-9][0-9]{0,9}$ ]] \
		|| ! [[ "${lp_head}" =~ ^[0-9a-f]{40}$ ]] || ! [[ "${lp_run}" =~ ^[0-9]{1,20}$ ]] || [ -z "${lp_file}" ] || [ ! -s "${lp_file}" ]; then
		echo "UNREACHABLE_SECURITY_HOLD op=release pr=${lp_pr:-?} head=${lp_head:-?} entries=0 outcome=skipped"
		return 0
	fi
	if _pr_must_fix_hold_self_login; then
		lp_login="$(printf '%s' "${PR_MUST_FIX_HOLD_SELF_LOGIN}" | tr '[:upper:]' '[:lower:]')"
	fi
	if lp_json="$(_pr_security_hold_comments "${lp_repo}" "${lp_pr}")"; then
		lp_parsed="$(printf '%s' "${lp_json}" | _pr_security_hold_parse "${lp_pr}" "${lp_login}" "" "" "${BASH_SOURCE[0]%/*}/comment_signature.py" 2>/dev/null || true)"
	fi
	lp_body="$(LP_PARSED="${lp_parsed}" awk -F '\t' -v head="${lp_head}" -v pr="${lp_pr}" -v run="${lp_run}" '
		BEGIN {
			k = split(ENVIRON["LP_PARSED"], parsed, "\n")
			for (i = 1; i <= k; i++) {
				if (split(parsed[i], cols, "\t") == 3 && cols[1] == "REL") have[cols[2] "\t" cols[3]] = 1
			}
		}
		$2 == head && $1 ~ /^iss_[0-9a-f]{16}(:[0-9]{1,4})?$/ && !(($1 "\t" head) in have) && !($1 in seen) {
			seen[$1] = 1
			lines[++n] = "<!-- ai:security-hold-release:v1 pr=" pr " entry=" $1 " head=" head " run=" run " -->"
		}
		END {
			if (n == 0) exit
			print "**Security hold released for `" head "`.** The follow-up of each finding below is closed as completed, and a full review of this exact head, started after that, raised no security finding on the same file. A new commit needs its own full review."
			print ""
			for (i = 1; i <= n; i++) print lines[i]
		}
	' "${lp_file}" 2>/dev/null)" || lp_body=""
	lp_count="$(printf '%s\n' "${lp_body}" | grep -c '^<!-- ai:security-hold-release:v1 ' || true)"
	if [ "${lp_count}" -eq 0 ]; then
		echo "UNREACHABLE_SECURITY_HOLD op=release pr=${lp_pr} head=${lp_head} entries=0 outcome=exists"
		return 0
	fi
	if _safe_gh_jq -X POST "repos/${lp_repo}/issues/${lp_pr}/comments" -f "body=${lp_body}" >/dev/null 2>&1; then
		echo "UNREACHABLE_SECURITY_HOLD op=release pr=${lp_pr} head=${lp_head} entries=${lp_count} outcome=posted"
		if type gh_pr_cache_evict >/dev/null 2>&1; then
			gh_pr_cache_evict "${lp_repo}" "${lp_pr}" issue_comments >/dev/null 2>&1 || true
		fi
		PR_UNREACHABLE_SECURITY_HOLD_CACHE_KEY=""
		return 0
	fi
	echo "UNREACHABLE_SECURITY_HOLD op=release pr=${lp_pr} head=${lp_head} entries=${lp_count} outcome=failed"
	return 1
}

# _pr_security_hold_record_missing_post <repo> <pr>
# Issue #12765: writes the durable record for every local security entry
# (ledger STATUS: unreachable + UNREACHABLE_SECURITY: true, or a runtime TSV
# row with column 5 `true`) so a merge path that read `held record_missing`
# outside the editor flow (the judge, auto-merge) makes the hold durable
# before a restored ledger can lose it. Follow-up / tracker numbers come from
# the runtime TSV column 7 (`#N`) or the ledger's UNREACHABLE_FOLLOWUP, split
# as review_security_hold_record_sync does; a `pending` follow-up records 0/0
# (held as followup_pending until the next review's record sync fills it in;
# a known record is never replaced by 0/0). Delegates to _pr_security_hold_record_post
# (one comment read, at most one POST; a failed write fails closed through
# ${RUNTIME_DIR}/review_security_hold_record_failed). Returns its status.
_pr_security_hold_record_missing_post()
{
	local mp_repo="${1:-}" mp_pr="${2:-}" mp_rows="" mp_ledger="" mp_tsv="" mp_rc=0 mp_header=""
	[[ "${mp_pr}" =~ ^[1-9][0-9]{0,9}$ ]] || return 1
	mp_ledger="${REVIEW_LEDGER_PATH:-.ai/review_issue_ledger/pr-${mp_pr}.txt}"
	[ -n "${RUNTIME_DIR:-}" ] && mp_tsv="${RUNTIME_DIR}/review_unreachable_all.tsv"
	# The follow-up / tracker split of review_security_hold_record_sync
	# (scripts/review_apply_fixes.sh): in the workflow source repo a
	# live_safety_hook "#N" that is not the ledger header's follow-up issue is
	# the operator-step tracker; any other "#N" is the follow-up. A record
	# with real numbers lets the sweep resume it (0/0 is never resumed).
	[ -f "${mp_ledger}" ] && mp_header="$(sed -n -E 's/^UNREACHABLE_FOLLOWUP_ISSUE: ([1-9][0-9]{0,9})$/\1/p' "${mp_ledger}" 2>/dev/null | head -n 1)"
	mp_rows="$(mktemp "${TMPDIR:-/tmp}/security_hold_missing_rows.XXXXXX")" || return 1
	{
		if [ -n "${mp_tsv}" ] && [ -f "${mp_tsv}" ]; then
			awk -F '\t' -v header="${mp_header}" -v src="${IS_WORKFLOW_SOURCE_REPO:-false}" 'NF >= 5 && $5 == "true" {
				f = 0; t = 0
				if ($7 ~ /^#[1-9][0-9]*$/) { n = substr($7, 2); if (src == "true" && $6 == "live_safety_hook" && n != header) t = n; else f = n }
				print $1 "\t" $2 "\t" f "\t" t }' "${mp_tsv}" 2>/dev/null
		fi
		if [ -f "${mp_ledger}" ]; then
			awk -v header="${mp_header}" -v src="${IS_WORKFLOW_SOURCE_REPO:-false}" '/^=== ENTRY .* ===$/ { id = substr($0, 11, length($0) - 14); file = ""; st = 0; sec = 0; fu = ""; rs = ""; next }
				/^FILE: / { file = substr($0, 7) } /^STATUS: unreachable$/ { st = 1 } /^UNREACHABLE_SECURITY: true$/ { sec = 1 }
				/^UNREACHABLE_FOLLOWUP: #[1-9][0-9]*$/ { fu = substr($0, 24) } /^UNREACHABLE_REASON: / { rs = substr($0, 21) }
				/^=== END ENTRY ===$/ { if (st && sec && id != "") { f = 0; t = 0; if (fu != "") { if (src == "true" && rs == "live_safety_hook" && fu != header) t = fu; else f = fu }; print id "\t" file "\t" f "\t" t }; id = "" }' "${mp_ledger}" 2>/dev/null
		fi
	} > "${mp_rows}"
	if [ ! -s "${mp_rows}" ]; then
		rm -f "${mp_rows}"
		return 0
	fi
	_pr_security_hold_record_post "${mp_repo}" "${mp_pr}" "${mp_rows}" || mp_rc=$?
	rm -f "${mp_rows}"
	return "${mp_rc}"
}
