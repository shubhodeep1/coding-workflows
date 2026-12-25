#!/usr/bin/env bash
# Per-PR cap on dispatched review rounds for the review sweep
# (review_autofix_sweep.yml).
#
# Sourced by the "Enumerate open PRs and dispatch internal-review.yml" step
# from the trusted default-branch checkout (.ci-rerun-support). Not a manual
# script: nothing here runs when the file is executed directly.
#
# Why: the sweep dispatches internal-review.yml for every open non-draft PR
# that has no active review run, every 30 minutes, for as long as the PR stays
# open. Each mechanism inside a review run has its own cap (autofix iterations,
# security-pass cycles, the fingerprint cap), but nothing bounded the number of
# runs per PR. Between 2026-11-10 and 2026-11-17 `Internal: AI Review &
# Autofix` ran 3,778 times over 398 PRs: median 4 per PR, 90th percentile 26,
# and 81 on PR #9178 (#9134: 74, #9010 and #9180: 70 each); 2,430 of those
# runs were workflow_dispatch runs. PR #9134 was dispatched every two to five
# hours for four days (run 44153595157: autofix count 5 of 5, security pass
# cycle 14), and each round ended without a merge.
#
# review_sweep_round_counts <owner/repo> <default branch> <window hours> [<snapshot json>]
#   stdout: one JSON object mapping PR number (string) to the number of
#           dispatched review runs for that PR created in the last <window
#           hours>, e.g. {"9134":17,"9178":21}. A PR with no run is absent.
#           Prints nothing when the listing failed (callers then apply no cap).
#   Head scope: <snapshot json> is the sweep's annotated open-PR array; when
#           the argument is omitted, the caller's `prs_json` (the sweep step's
#           snapshot variable) is used if set. With a snapshot, a PR's runs
#           count only from its current head's `head_committed_at`
#           (scripts/review_sweep_head_gate.sh, same GraphQL read, no extra
#           call) and a PR without that field is left out (no cap). The
#           count starts at the commit's committer date, not at the push, so
#           a commit made well before it was pushed keeps the rounds
#           dispatched in between. When no row has the field the listing is
#           skipped (`read_failed reason=head_date_unavailable`). Without
#           this, the cheap same-head dispatches an approved head drew while
#           it waited for CI or a merge (about 48 a day) counted against the
#           next push, which was then escalated before any round on it.
#           Without a snapshot every run in the window counts.
#   Counted: workflow_dispatch runs of internal-review.yml that GitHub reports
#           on the default branch (or with a null head_branch, #4928), whose
#           path is internal-review.yml and whose title is exactly
#           `Internal: AI Review & Autofix [pr:<N>]` — the provenance rule the
#           sweep's active-run snapshot uses (issue #6629), so a run from a
#           branch copy of the workflow cannot count against another PR.
#           Every dispatcher counts (the sweep, the poller, the security pass,
#           a manual dispatch). Cancelled runs are not counted: they reviewed
#           nothing. pull_request-event runs are not counted either: each one
#           answers a push, which is progress, not a repeat. A run that ended
#           at the gate's cheap same-head skip cannot be told from a full
#           round in the listing, which is why the caller never caps a PR
#           whose head is already approved (see the sweep step).
#   API:    one paginated listing per tick for all PRs, never one per PR (§15):
#           `GET actions/workflows/internal-review.yml/runs?event=workflow_dispatch
#           &created=>=<cutoff>&per_page=100`, ceil(runs in window / 100) calls
#           (about 7 at 350 dispatched runs a day and the default 48 hours;
#           fewer as the cap takes effect). Each page is projected to the
#           fields the count and the runs file need. The sweep's own snapshot only lists active
#           runs, so it cannot supply completed ones. Uses gh_api_retry when
#           the caller defined it.
#   Limit:  GitHub returns at most 1,000 runs for a filtered listing. When the
#           window holds more, the oldest are missing and the counts are lower
#           bounds; the log line then carries `truncated=true`. A lower count
#           only means a PR is capped later, never wrongly.
#   Fail-open: a failed listing (any page), or an unparseable one, prints
#           nothing and logs `REVIEW_SWEEP_ROUND_CAP outcome=read_failed`; the
#           tick then dispatches exactly as before this helper existed.
#   Infra-failed rounds (issue #9917): a review run whose engine was refused
#           for lack of credentials (or found every pool account gated, or the
#           pool broker refused it) reviewed nothing, so it does not count.
#           review_autofix.yml's "Classify infra-failed review round" step
#           (review_round_infra_failure_reason below) uploads an artifact named
#           `review-round-infra-failed` from such a dispatched run; one more
#           paginated listing per tick, `GET actions/artifacts?name=
#           review-round-infra-failed&per_page=100`, yields their run ids, and
#           a counted run whose `id` is in that set is dropped (logged
#           `REVIEW_ROUND_INFRA_EXCLUDED pr=<n> run=<id> reason=infra_failed`
#           on stderr). Only the dispatched run itself can upload into its own
#           run id. A failed or unparseable artifacts listing excludes nothing
#           (`outcome=infra_marker_read_failed`, today's count).
#           REVIEW_INFRA_FAILURE_EXCLUDED_ENABLED=false (default true) skips
#           the listing and counts every round, as before.
#   Raw counts: when REVIEW_SWEEP_ROUND_RAW_COUNTS_FILE (default unset) names a
#           path, the counts before the infra exclusion are written there as
#           the same JSON shape (the sweep's dispatch backoff reads them).
#   Runs:   when REVIEW_SWEEP_ROUND_RUNS_FILE (default unset) names a path
#           that is not a symlink, the same rows (same trust filters and head
#           scope, but cancelled runs kept) are written there per PR, for the
#           sweep's final-CI repair retry (issue #10712):
#           {"truncated": <bool>, "window_start": "<cutoff iso>", "prs": {"<pr>": [{"run": <id>, "status":
#           "<s>", "conclusion": "<c>|null", "created_at": "<iso>",
#           "run_attempt": <n>}, ...]}}. The listing projection carries
#           `status` and `run_attempt` for this; no extra call. stdout is
#           unchanged; nothing is written when the listing failed.
#
# review_sweep_round_cap_escalate <owner/repo> <pr> <rounds> <max> <window hours> <labels json> <dry run>
#   Called for a PR at or over the cap, in place of its dispatch. When the PR
#   does not carry `ai:needs-human` yet, posts one comment (marker
#   `<!-- ai:review-round-cap:v1 -->`) and then adds the label; when it does,
#   writes nothing, so a capped PR costs no write per tick. The comment goes
#   first so a failed comment write leaves nothing behind and the next tick
#   retries both; a failed label write after the comment makes the next tick
#   post the comment again with the label. <dry run> = true writes nothing.
#   `ai:needs-human` is the pipeline's existing hand-over label: the
#   workflow-failure-heal reporter, the unblock scan and the merge train all
#   read it, so the escalation reaches the same consumers as every other
#   needs-human hold. Nothing here removes the label. When the optional 8th
#   argument <head sha> is a 40-hex SHA, the comment also carries
#   `<!-- ai:review-round-cap-head:v1 head=<sha> -->`, and the poller's
#   `release_head_bound_needs_human_latches` removes the label once the PR's
#   head has moved past that SHA (the count is head-scoped, so a new head
#   starts at zero). Without it, a person removes the label.
#   API: 1 label write + 1 comment, once per escalation. Never fails the tick.
#
# Logs (stderr for the counts, stdout for the escalation):
#   REVIEW_SWEEP_ROUND_CAP outcome=counted window_hours=<n> runs=<n> prs=<n> truncated=<true|false>
#   REVIEW_SWEEP_ROUND_CAP outcome=read_failed reason=<invalid_input|head_date_unavailable|cutoff|listing|parse> window_hours=<n>
#   REVIEW_SWEEP_ROUND_CAP outcome=<escalated|already_escalated|dry_run> pr=#<n> rounds=<n> max=<n> window_hours=<n>
#   REVIEW_SWEEP_ROUND_CAP outcome=escalate_failed reason=<invalid_input|comment_write|label_write> pr=#<n> ...
#   REVIEW_SWEEP_ROUND_CAP outcome=infra_marker_read_failed window_hours=<n>
#   REVIEW_ROUND_INFRA_EXCLUDED pr=<n> run=<id> reason=<infra_failed|no_credential|all_gated|broker_refused_<code>>
#
# review_round_infra_failure_reason
#   Called by review_autofix.yml's "Classify infra-failed review round" step.
#   Prints one reason ([a-z0-9_], at most 64 characters) when the round is
#   infra-failed, otherwise nothing; never fails. A round is infra-failed only
#   when REVIEW_INFRA_FAILURE_EXCLUDED_ENABLED is not false/0/no/off, the
#   editor produced no usable output (EDITOR_SUMMARY_FILE missing, empty, or
#   the editor's fallback summary), and one infra signal is present:
#     - an AI_ENGINE_FALLBACK_RECORDS_FILE v1 record (scripts/ai_engine.sh:
#       v1, ts, role, reason, class, action, policy) for a REVIEW* role with
#       action refused or wait and reason no_credential or all_gated;
#     - an `::error::AI_ENGINE_FALLBACK_REFUSED role=REVIEW* reason=
#       <no_credential|all_gated>` line (at line start) in ${RUNTIME_DIR}/editor_stage_stderr.txt
#       or ${RUNTIME_DIR}/reviewers_stage_stderr.txt (a sandboxed call whose
#       record never reached the host file);
#     - CLAUDE_POOL_STEP_AVAILABLE=false with CLAUDE_POOL_STEP_REASON
#       broker_refused_<code>;
#     - CLAUDE_CAPACITY_WAIT_STEP_OUTCOME=failure (the all_gated capacity
#       defer step failed, so neither reviewers nor editor ran) with
#       CLAUDE_POOL_STEP_REASON all_gated.
#   The editor's partial-finalize summaries (scripts/review_apply_fixes.sh,
#   "unavailable (partial finalize ...)") are not usable output.
#   Symlinked or unreadable files count as absent. A round that landed real
#   editor output keeps counting. No API call.

# review_sweep_round_cap_applies <row json> (issue #9991)
#   Returns 0 when the sweep may escalate (label ai:needs-human + comment) a
#   capped row's PR: its head_gate_state is present and not `success` (the
#   rule the sweep caps by) and its head carries no review-blocked judge
#   verdict (judge_merge_pending_state != success,
#   scripts/review_sweep_head_gate.sh). The sweep still applies the cap's
#   dispatch skip and infra backoff by the head-gate rule alone, so a
#   judge-decided head waiting for the merge lease stays bounded but is not
#   labelled ai:needs-human (#9515, #9839; logged `label=skipped_verdict`). With
#   VERDICT_WAIT_DISPATCH_SKIP_ENABLED=false only the old rule applies.
#   Dispatches the sweep skips for a verdict-wait reason create no run, so
#   they never count as rounds. No API call.

# review_sweep_head_desync_check <owner/repo> <pr> <head_ref> <head_sha> <head_repo> (issue #10385)
#   Called by the sweep only for a capped, unlabelled PR it is about to escalate.
#   GitHub once never moved a PR's recorded head to the commit pushed to its
#   branch (PR #10123), so 22 review rounds ran on a head that could not change
#   and the round cap parked the PR. Prints one of three things: the branch
#   tip on a confirmed desync; `snapshot_stale` when the live head moved
#   during the tick but is still not the tip (the caller skips the PR for this
#   tick; never pass it on as a SHA); nothing otherwise (the caller then
#   escalates as today). Reads nothing and logs `outcome=skipped reason=<disabled|cross_repo|
#   invalid_input>` when PR_HEAD_DESYNC_GUARD_ENABLED is false/0/no/off, when
#   <head_repo> is not <owner/repo> (a fork, or a deleted fork, whose branch
#   name could match a base-repo branch), or when an argument fails validation.
#   API: one `GET repos/<repo>/git/ref/heads/<head_ref>`, plus, only when the
#   tip differs from <head_sha>, a live `GET repos/<repo>/pulls/<pr>` (up to 2
#   reads, see below):
#   <head_sha> comes from the tick-start snapshot, so the desync is reported
#   only when the live recorded head is still <head_sha>. A live head equal to
#   the tip logs `outcome=in_sync reason=snapshot_stale` and prints nothing.
#   A live head that differs from both <head_sha> and the tip (the head moved
#   during the tick but is still not the tip) logs `outcome=skipped
#   reason=snapshot_stale` and prints `snapshot_stale`: the caller then skips
#   the PR for this tick without escalating, so neither the round-cap text
#   (pinned to a head the PR no longer has) nor a desync park is written, and
#   the next tick re-checks with a fresh snapshot. The live read goes through
#   gh_pr_head_wait (gh_helpers.sh) when it is defined: up to 2 reads,
#   PR_HEAD_DESYNC_READ_INTERVAL_SECONDS apart, stopping once the head moved
#   from <head_sha>, so a branch ref GitHub moved seconds before the PR head
#   is not taken for a desync; otherwise one plain read. A failed read or a
#   non-40-hex answer logs `outcome=read_failed` and prints nothing (fail
#   open). Logs go to stderr.
#
# review_sweep_head_desync_escalate <owner/repo> <pr> <pr_head> <branch_tip> <labels json> <dry run>
#   Always returns 0. Prints `resynced` (stdout) when the caller should skip the
#   PR without parking it, `parked` once the comment and the label were
#   both written, and `comment_only` when the comment landed but the label
#   write failed (issue #10734); nothing otherwise. Every log line goes to stderr. Already labelled
#   `ai:needs-human`: writes nothing (`outcome=already_escalated`). <dry run> =
#   true writes nothing (`outcome=dry_run`).
#   Resync: unless PR_HEAD_DESYNC_RESYNC_ENABLED is false/0/no/off (default
#   true), one `PUT pulls/<pr>/update-branch -f expected_head_sha=<branch_tip>`
#   with the caller's GH_TOKEN (the sweep's PAT, so the merge commit starts a
#   synchronize review). Measured on PR #10123: accepted with the real branch
#   tip when the branch is behind its base, and the PR head moved; refused (422)
#   with the stale head. It is also refused when the branch is up to date or on
#   a conflict. When accepted, gh_pr_head_wait (gh_helpers.sh, if defined)
#   confirms the head moved: `outcome=resynced`, prints `resynced`. Otherwise
#   the PR is parked with resync=<refused|not_confirmed|disabled>. Never closes
#   or reopens the PR and never pushes a commit.
#   Park: one comment naming both commits (marker
#   `<!-- ai:review-head-desync:v1 pr_head=<sha> branch_tip=<sha> -->`, no
#   round-cap text or markers), then the `ai:needs-human` label (comment first,
#   as in review_sweep_round_cap_escalate), then one CRITICAL Telegram alert
#   when tg_alert_configured/tg_send_msg are defined. The label stops every
#   later tick from reaching this function, so the alert is sent once. The
#   poller does not release this label: a person removes it once the PR shows
#   the branch tip.
#   API: at most 1 PUT + 3 `GET pulls/<pr>` + 1 comment + 1 label write.
#
# review_sweep_head_desync_idle_pass <owner/repo> <prs json> <state file> <dry run> (issue #10734)
#   The check above runs only for a round-capped PR, so a desynced PR that
#   never draws review rounds sat idle with no label or alert (consumer PRs
#   tele-funtoken-msg-scoring #5831 and #5834, 11 days). This pass runs the
#   same check on idle pipeline PRs.
#   Input: <prs json> is the caller's open-PR array (the sweep's `prs_json`;
#   fields number, head_ref, head_sha, head_repo, labels, updated_at). A PR
#   is a candidate when its head ref is `ai/issue-<n>` or `orchestrator/*`,
#   head_repo is <owner/repo>, it contains HEAD_REF_FILTER (when set), it
#   lacks `ai:needs-human`, head_sha is 40-hex and updated_at is older than
#   PR_HEAD_DESYNC_IDLE_HOURS (default 6; 0 turns the pass off). Order: heads
#   never checked first, then least recently checked, then oldest updated_at,
#   so the per-tick cap rotates through every candidate.
#   <state file>: `{"v":1,"checked":{"<pr>":{"at":<epoch>,"head":"<sha>"[,"desync":true]}}}`.
#   A PR with the same head checked within IDLE_HOURS is skipped. A
#   missing file is empty; a symlinked, >64 KiB (it is passed to jq as one
#   argument) or malformed one is empty plus a warning. Every checked PR is
#   recorded (read failures too, so a deleted branch does not take a slot
#   every tick), except `snapshot_stale` ones and a confirmed desync that was
#   neither resynced, parked nor `comment_only` (a dry run or a failed comment
#   write is retried next tick; after a failed label write the label is retried
#   after IDLE_HOURS, so the comment is not posted every tick); an entry older
#   than 2 x IDLE_HOURS is dropped only when its PR is not in <prs json> (a
#   listed PR keeps its last check, so a pruned entry cannot rank as never
#   checked; <prs json> is pre-filtered, so a PR left out briefly keeps it).
#   A state that would exceed 65,000 bytes is trimmed before the write to 700
#   entries (desync entries first, then the most recently checked;
#   `::warning::... outcome=state_oversize`), so the reader never rejects it.
#   Written atomically (temp file + mv), never through a symlink; nothing is
#   written when <dry run> is true. A failed write only warns.
#   Per PR: review_sweep_head_desync_check with READ_TOKEN (same cross-repo,
#   validation and fail-open rules); a confirmed desync goes to
#   review_sweep_head_desync_escalate with the caller's GH_TOKEN (resync,
#   else park, exactly as on the capped path). Both are called with
#   REVIEW_SWEEP_HEAD_DESYNC_TRIGGER=idle, which appends `trigger=idle` to
#   their log lines; the capped path does not set it, so its lines are
#   unchanged.
#   Output (stdout): one PR number per line that the caller must not
#   dispatch this tick (resynced, parked, or `snapshot_stale`).
#   Sticky skip: a parked or `comment_only` PR is recorded with
#   `"desync":true`; on every later tick any PR of <prs json> whose entry has
#   it and whose head_sha still equals the recorded head is printed too
#   (whatever its labels or updated_at; `outcome=skipped
#   reason=desync_confirmed`), because the dispatch loop has no
#   `ai:needs-human` gate of its own. A labelled one is re-recorded each tick
#   so the prune keeps it while it stays parked; an unlabelled one keeps its
#   time and is re-checked once due (its label retried, with the comment).
#   When that re-check cannot read the tip or the live head, the PR is
#   still printed and its `"desync":true` entry is re-recorded, so a failed
#   read never ends the skip; an `in_sync` re-check ends it (the check prints
#   `in_sync` on stdout only when REVIEW_SWEEP_HEAD_DESYNC_TRIGGER is set and
#   the tip equals <head_sha>; a live head already moved to the tip prints
#   `snapshot_stale` then, so the stale row is skipped this tick).
#   The sticky flag lives only in <state file>: after a cache miss a parked
#   (labelled) PR is no longer a candidate and is not skipped by this pass;
#   the round cap still bounds its reviews.
#   API: at most PR_HEAD_DESYNC_IDLE_MAX_PER_TICK (default 10, 0 off; a value
#   above 100 or not an integer uses 10) checks per tick, each one `GET git/ref/heads/<ref>`, plus up to 2
#   live `GET pulls/<n>` reads only when a tip differs, plus the escalate
#   budget per confirmed desync. The PR list is the caller's; no listing.
#   Fail-open: bad input, a bad state file or a failed read never blocks the
#   sweep; always returns 0.
#   Caller tag (issue #10834): REVIEW_SWEEP_HEAD_DESYNC_CALLER (default
#   unset) appends ` caller=<v>` after `trigger=idle` on every line of the
#   pass and of the check/escalate calls it makes, when <v> matches
#   ^[a-z_]{1,16}$ (any other value is ignored). The orchestrator poller
#   (scripts/orchestrate_poll_process.sh, _poll_head_desync_idle_pass) sets
#   `poll`; the sweep sets nothing, so its lines are unchanged.
#   Logs (stderr): `REVIEW_SWEEP_HEAD_DESYNC outcome=skipped reason=<disabled|
#   idle_disabled|idle_cap_zero|invalid_input|desync_confirmed> trigger=idle` and one summary
#   `REVIEW_SWEEP_HEAD_DESYNC outcome=idle_pass trigger=idle candidates=<n>
#   idle=<n> recent=<n> checked=<n> capped=<n> desync=<n> resynced=<n>
#   escalated=<n> snapshot_stale=<n> idle_hours=<h> max_per_tick=<m>
#   sticky=<n> comment_only=<n>`.
#
# Logs (stderr):
#   REVIEW_SWEEP_HEAD_DESYNC outcome=<skipped|read_failed|in_sync|desync> pr=#<n> ...
#   REVIEW_SWEEP_HEAD_DESYNC outcome=<already_escalated|dry_run|resynced|escalated> pr=#<n> pr_head=<sha> branch_tip=<sha> ...
#   (lines from the idle pass end with ` trigger=idle`)
#   ::warning::REVIEW_SWEEP_HEAD_DESYNC outcome=escalate_failed reason=<invalid_input|comment_write|label_write> pr=#<n> ...

REVIEW_SWEEP_ROUND_CAP_LABEL="ai:needs-human"
REVIEW_SWEEP_ROUND_CAP_MARKER="<!-- ai:review-round-cap:v1 -->"
REVIEW_ROUND_INFRA_ARTIFACT_NAME="review-round-infra-failed"

# True when REVIEW_INFRA_FAILURE_EXCLUDED_ENABLED (default true) is on.
_review_round_infra_exclusion_enabled()
{
	case "$(printf '%s' "${REVIEW_INFRA_FAILURE_EXCLUDED_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
		false|0|no|off) return 1 ;;
	esac
	return 0
}

_review_round_infra_readable()
{
	[ -n "${1:-}" ] && [ -f "$1" ] && [ ! -L "$1" ] && [ -r "$1" ]
}

review_round_infra_failure_reason()
{
	local rif_summary="${EDITOR_SUMMARY_FILE:-}" rif_records rif_file rif_reason=""
	_review_round_infra_exclusion_enabled || return 0
	# A round whose editor wrote a real summary did work: it keeps counting.
	# The partial-finalize summaries scripts/review_apply_fixes.sh writes when
	# every editor attempt failed (soft_deadline, refusal, recoverable_failure)
	# all carry "unavailable (partial finalize ...)": they are not usable output.
	if _review_round_infra_readable "${rif_summary}" && [ -s "${rif_summary}" ] \
		&& ! grep -qiE 'editor failed before producing|unavailable \(editor fallback\)|unavailable \(partial finalize' "${rif_summary}" 2>/dev/null; then
		return 0
	fi
	rif_records="${AI_ENGINE_FALLBACK_RECORDS_FILE:-${RUNNER_TEMP:-/tmp}/ai-engine-fallback-records.tsv}"
	if _review_round_infra_readable "${rif_records}"; then
		rif_reason="$(awk -F '\t' '$1 == "v1" && $3 ~ /^REVIEW/ && ($6 == "refused" || $6 == "wait") && ($4 == "no_credential" || $4 == "all_gated") { print $4; exit }' "${rif_records}" 2>/dev/null || true)"
	fi
	if [ -z "${rif_reason}" ] && [ -n "${RUNTIME_DIR:-}" ]; then
		for rif_file in "${RUNTIME_DIR}/editor_stage_stderr.txt" "${RUNTIME_DIR}/reviewers_stage_stderr.txt"; do
			_review_round_infra_readable "${rif_file}" || continue
			rif_reason="$(grep -oE '^::error::AI_ENGINE_FALLBACK_REFUSED role=REVIEW[A-Z0-9_]* reason=(no_credential|all_gated)([^a-z0-9_]|$)' "${rif_file}" 2>/dev/null \
				| head -n 1 | sed -E 's/.* reason=([a-z_]+).*/\1/' || true)"
			[ -z "${rif_reason}" ] || break
		done
	fi
	if [ -z "${rif_reason}" ] && [ "${CLAUDE_POOL_STEP_AVAILABLE:-}" = "false" ] \
		&& [[ "${CLAUDE_POOL_STEP_REASON:-}" =~ ^broker_refused_[a-z0-9_]+$ ]]; then
		rif_reason="${CLAUDE_POOL_STEP_REASON}"
	fi
	# The all_gated capacity defer ("Defer review on Claude capacity") fails
	# before the reviewers and editor run; its `wait` record is only appended
	# later, by "Record Claude capacity wait", so the step outcome is the signal.
	if [ -z "${rif_reason}" ] && [ "${CLAUDE_CAPACITY_WAIT_STEP_OUTCOME:-}" = "failure" ] \
		&& [ "${CLAUDE_POOL_STEP_REASON:-}" = "all_gated" ]; then
		rif_reason="all_gated"
	fi
	[[ "${rif_reason}" =~ ^[a-z0-9_]{1,64}$ ]] || return 0
	printf '%s\n' "${rif_reason}"
	return 0
}

review_sweep_round_counts()
{
	local cap_repo="${1:-}" cap_default_branch="${2:-}" cap_window_hours="${3:-}" cap_cutoff cap_raw cap_rc=0 cap_counts cap_summary
	local cap_snapshot="${4-${prs_json:-}}" cap_since='{}' cap_scoped=false
	local cap_infra='{}' cap_infra_raw cap_infra_rc=0 cap_infra_parsed cap_raw_file="${REVIEW_SWEEP_ROUND_RAW_COUNTS_FILE:-}"
	local cap_runs_file="${REVIEW_SWEEP_ROUND_RUNS_FILE:-}"
	local -a cap_api=(gh api)
	if ! [[ "${cap_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [[ "${cap_repo}" == *..* ]] \
		|| ! [[ "${cap_default_branch}" =~ ^[A-Za-z0-9._/-]+$ ]] \
		|| ! [[ "${cap_window_hours}" =~ ^[1-9][0-9]{0,3}$ ]]; then
		echo "REVIEW_SWEEP_ROUND_CAP outcome=read_failed reason=invalid_input window_hours=${cap_window_hours:-unset}" >&2
		return 0
	fi
	if [ -n "${cap_snapshot}" ]; then
		# Per-PR lower bound: the current head's commit time (UTC, normalised
		# by the head-gate annotation). Rows without it are left out.
		cap_since="$(printf '%s' "${cap_snapshot}" | jq -c 'if type == "array" then
			[.[] | select(type == "object" and ((.number // null) | type) == "number")
				| select(((.head_committed_at // null) | type) == "string")
				| select(.head_committed_at | test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$"))
				| {key: (.number | tostring), value: .head_committed_at}] | from_entries
			else error("snapshot is not an array") end' 2>/dev/null || true)"
		if [ -z "${cap_since}" ]; then
			echo "REVIEW_SWEEP_ROUND_CAP outcome=read_failed reason=invalid_input window_hours=${cap_window_hours}" >&2
			return 0
		fi
		cap_scoped=true
		# No row has a usable head date (the head-gate read failed open): the
		# scoped filter would drop every run, so skip the listing (§14).
		if [ "${cap_since}" = "{}" ]; then
			echo "REVIEW_SWEEP_ROUND_CAP outcome=read_failed reason=head_date_unavailable window_hours=${cap_window_hours}" >&2
			return 0
		fi
	fi
	cap_cutoff="$(date -u -d "-${cap_window_hours} hours" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || true)"
	if [ -z "${cap_cutoff}" ]; then
		echo "REVIEW_SWEEP_ROUND_CAP outcome=read_failed reason=cutoff window_hours=${cap_window_hours}" >&2
		return 0
	fi
	if type gh_api_retry >/dev/null 2>&1; then
		cap_api=(gh_api_retry)
	fi
	# The listing writes to a file so its exit status is checked on its own:
	# a failure on a later page must not pass for a complete, shorter count.
	cap_raw="$(mktemp "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/review-round-cap.XXXXXX" 2>/dev/null || true)"
	if [ -z "${cap_raw}" ]; then
		echo "REVIEW_SWEEP_ROUND_CAP outcome=read_failed reason=listing window_hours=${cap_window_hours}" >&2
		return 0
	fi
	"${cap_api[@]}" --paginate -X GET "repos/${cap_repo}/actions/workflows/internal-review.yml/runs" \
		-f event=workflow_dispatch -f "created=>=${cap_cutoff}" -f per_page=100 \
		--jq '{total_count: .total_count, workflow_runs: [.workflow_runs[]? | {id, event, conclusion, status, run_attempt, head_branch, path, display_title, created_at}]}' \
		> "${cap_raw}" 2>/dev/null || cap_rc=$?
	if [ "${cap_rc}" -ne 0 ]; then
		rm -f -- "${cap_raw}"
		echo "REVIEW_SWEEP_ROUND_CAP outcome=read_failed reason=listing window_hours=${cap_window_hours} rc=${cap_rc}" >&2
		return 0
	fi
	# Infra-failed rounds (issue #9917): one artifacts listing per tick, read
	# into its own file so a failed page is not taken for a shorter set.
	if _review_round_infra_exclusion_enabled; then
		cap_infra_raw="$(mktemp "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/review-round-infra.XXXXXX" 2>/dev/null || true)"
		cap_infra_parsed=""
		if [ -n "${cap_infra_raw}" ]; then
			"${cap_api[@]}" --paginate -X GET "repos/${cap_repo}/actions/artifacts" \
				-f "name=${REVIEW_ROUND_INFRA_ARTIFACT_NAME}" -f per_page=100 \
				--jq '[.artifacts[]? | {run: (.workflow_run.id // null), created_at, expired}]' \
				> "${cap_infra_raw}" 2>/dev/null || cap_infra_rc=$?
			if [ "${cap_infra_rc}" -eq 0 ]; then
				cap_infra_parsed="$(jq -c -s --arg cutoff "${cap_cutoff}" '
					if all(.[]; type == "array") | not then error("bad page") else . end
					| [.[][] | select(type == "object")
						| select((.run | type) == "number")
						| select(((.created_at // "") | type) == "string" and (.created_at // "") >= $cutoff)
						| {key: (.run | tostring), value: true}] | from_entries' "${cap_infra_raw}" 2>/dev/null || true)"
			fi
			rm -f -- "${cap_infra_raw}"
		fi
		if [ -n "${cap_infra_parsed}" ] && printf '%s' "${cap_infra_parsed}" | jq -e 'type == "object"' >/dev/null 2>&1; then
			cap_infra="${cap_infra_parsed}"
		else
			echo "REVIEW_SWEEP_ROUND_CAP outcome=infra_marker_read_failed window_hours=${cap_window_hours}" >&2
		fi
	fi
	cap_counts="$(jq -c -s --arg default_branch "${cap_default_branch}" --argjson since "${cap_since}" --argjson scoped "${cap_scoped}" --argjson infra "${cap_infra}" '
		if length == 0 or (all(.[]; type == "object" and (.workflow_runs | type) == "array") | not) then error("bad page") else . end
		| (([.[].total_count | select(type == "number")] | max) // 0) as $total
		| ([.[].workflow_runs[]] | length) as $received
		| [ .[].workflow_runs[]
					| select(type == "object")
					| select((.event // "") == "workflow_dispatch")
					| select(.head_branch == null or .head_branch == "" or .head_branch == $default_branch)
					| select((((.path // "") | if type == "string" then . else "" end) | sub("@.*$"; "")) == ".github/workflows/internal-review.yml")
					| . as $wr
					| ((.created_at // "") | if type == "string" then . else "" end) as $created
					| ((.id // "") | tostring) as $run
					| ((.display_title // "") | if type == "string" then . else "" end
						| [match("^Internal: AI Review & Autofix \\[pr:([1-9][0-9]*)\\]$").captures[0].string] | first // "")
					| select(. != "")
					| select(($scoped | not) or (($since[.] // null) != null and $created >= $since[.]))
					| {pr: ., run: $run, cancelled: (($wr.conclusion // "") == "cancelled"),
						detail: {run: $wr.id, status: ($wr.status // null), conclusion: ($wr.conclusion // null),
							created_at: $created, run_attempt: ($wr.run_attempt // 1)}} ] as $all_rows
		| [$all_rows[] | select(.cancelled | not) | {pr, run}] as $rows
		| def tally: group_by(.) | map({key: .[0], value: length}) | from_entries;
		{
			truncated: ($total > $received),
			runs: ($all_rows | group_by(.pr) | map({key: .[0].pr, value: [.[].detail]}) | from_entries),
			raw: ([$rows[].pr] | tally),
			excluded: [$rows[] | select($infra[.run] == true)],
			counts: ([$rows[] | select($infra[.run] != true) | .pr] | tally)
		}' "${cap_raw}" 2>/dev/null || true)"
	rm -f -- "${cap_raw}"
	# The empty check matters: jq 1.6 `-e` exits 0 on empty input.
	if [ -z "${cap_counts}" ] || ! printf '%s' "${cap_counts}" | jq -e 'type == "object" and (.counts | type) == "object"' >/dev/null 2>&1; then
		echo "REVIEW_SWEEP_ROUND_CAP outcome=read_failed reason=parse window_hours=${cap_window_hours}" >&2
		return 0
	fi
	printf '%s' "${cap_counts}" | jq -r '.excluded[]? | "REVIEW_ROUND_INFRA_EXCLUDED pr=\(.pr) run=\(.run) reason=infra_failed"' >&2 2>/dev/null || true
	if [ -n "${cap_raw_file}" ] && [ ! -L "${cap_raw_file}" ]; then
		printf '%s' "${cap_counts}" | jq -c '.raw' > "${cap_raw_file}" 2>/dev/null || true
	fi
	# Repair-run side output (issue #10712); cancelled runs are kept here.
	if [ -n "${cap_runs_file}" ] && [ ! -L "${cap_runs_file}" ]; then
		# window_start: the listing's created>= cutoff; the retry helper
		# fails closed when the failed final CI is older than it.
		printf '%s' "${cap_counts}" | jq -c --arg window_start "${cap_cutoff}" '{truncated: .truncated, window_start: $window_start, prs: .runs}' > "${cap_runs_file}" 2>/dev/null || true
	fi
	cap_summary="$(printf '%s' "${cap_counts}" | jq -r '"runs=\([.counts[]] | add // 0) prs=\(.counts | length) truncated=\(.truncated)"')"
	echo "REVIEW_SWEEP_ROUND_CAP outcome=counted window_hours=${cap_window_hours} ${cap_summary}" >&2
	printf '%s' "${cap_counts}" | jq -c '.counts'
	return 0
}

review_sweep_round_cap_escalate()
{
	local cap_repo="${1:-}" cap_pr="${2:-}" cap_rounds="${3:-}" cap_max="${4:-}" cap_window_hours="${5:-}" cap_labels="${6:-[]}" cap_dry_run="${7:-false}" cap_head_sha="${8:-}"
	local cap_fields="pr=#${cap_pr} rounds=${cap_rounds} max=${cap_max} window_hours=${cap_window_hours}" cap_body cap_head_marker=""
	if [[ "${cap_head_sha}" =~ ^[0-9a-f]{40}$ ]]; then
		cap_head_marker="<!-- ai:review-round-cap-head:v1 head=${cap_head_sha} -->"$'\n'
	fi
	if ! [[ "${cap_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [[ "${cap_repo}" == *..* ]] || ! [[ "${cap_pr}" =~ ^[1-9][0-9]*$ ]] \
		|| ! [[ "${cap_rounds}" =~ ^[0-9]+$ ]] || ! [[ "${cap_max}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${cap_window_hours}" =~ ^[1-9][0-9]{0,3}$ ]]; then
		echo "::warning::REVIEW_SWEEP_ROUND_CAP outcome=escalate_failed reason=invalid_input ${cap_fields}"
		return 0
	fi
	if printf '%s' "${cap_labels}" | jq -e --arg l "${REVIEW_SWEEP_ROUND_CAP_LABEL}" 'type == "array" and index($l) != null' >/dev/null 2>&1; then
		echo "REVIEW_SWEEP_ROUND_CAP outcome=already_escalated ${cap_fields}"
		return 0
	fi
	if [ "${cap_dry_run}" = "true" ]; then
		echo "REVIEW_SWEEP_ROUND_CAP outcome=dry_run ${cap_fields}"
		return 0
	fi
	cap_body="The review sweep has stopped dispatching reviews for this PR: it had ${cap_rounds} dispatched review rounds in the last ${cap_window_hours} hours (limit ${cap_max}), its head is still not approved, and another round is unlikely to change that. The PR is labelled \`${REVIEW_SWEEP_ROUND_CAP_LABEL}\`.

What to do: read the latest review and CI results, then fix or close the PR. A new push is reviewed as usual, and \`Internal: AI Review & Autofix\` can be dispatched by hand for this PR. The sweep dispatches again by itself once fewer than ${cap_max} rounds fall inside the last ${cap_window_hours} hours. The label stays until a person removes it or the PR moves to a new head (the poller then removes it, because the count starts again for that head); removing it while the PR is still over the limit makes the next sweep tick add it back.

${cap_head_marker}${REVIEW_SWEEP_ROUND_CAP_MARKER}"
	# Comment first, label second: the label is what stops the next tick from
	# commenting again, so a failed comment write leaves nothing behind and
	# the next tick retries both (a label-first order left a bare label whose
	# comment was never retried).
	if ! gh api "repos/${cap_repo}/issues/${cap_pr}/comments" -f body="${cap_body}" >/dev/null 2>&1; then
		echo "::warning::REVIEW_SWEEP_ROUND_CAP outcome=escalate_failed reason=comment_write ${cap_fields}"
		return 0
	fi
	# Adding a label is idempotent, so it may go through the caller's retry
	# wrapper; a transient failure here would otherwise repeat the comment.
	local -a cap_label_api=(gh api)
	if type gh_api_retry >/dev/null 2>&1; then
		cap_label_api=(gh_api_retry --idempotent)
	fi
	if ! "${cap_label_api[@]}" "repos/${cap_repo}/issues/${cap_pr}/labels" -f "labels[]=${REVIEW_SWEEP_ROUND_CAP_LABEL}" >/dev/null 2>&1; then
		echo "::warning::REVIEW_SWEEP_ROUND_CAP outcome=escalate_failed reason=label_write ${cap_fields}"
		return 0
	fi
	echo "REVIEW_SWEEP_ROUND_CAP outcome=escalated ${cap_fields}"
	return 0
}

review_sweep_round_cap_applies()
{
	local rca_row="${1:-}" rca_verdict_on=false
	case "$(printf '%s' "${VERDICT_WAIT_DISPATCH_SKIP_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
		true|1|yes|on) rca_verdict_on=true ;;
	esac
	printf '%s' "${rca_row}" | jq -e --argjson vw "${rca_verdict_on}" '
		type == "object"
		and ((.head_gate_state // "") as $s | $s != "" and $s != "success")
		and (($vw | not) or (.judge_merge_pending_state != "success"))' >/dev/null 2>&1
}

# PR_HEAD_DESYNC_* switches (issue #10385): on unless false/0/no/off, any case.
_review_head_desync_switch_on()
{
	case "$(printf '%s' "${1:-true}" | tr '[:upper:]' '[:lower:]')" in
		false|0|no|off) return 1 ;;
	esac
	return 0
}

review_sweep_head_desync_check()
{
	local hdc_repo="${1:-}" hdc_pr="${2:-}" hdc_ref="${3:-}" hdc_sha="${4:-}" hdc_head_repo="${5:-}" hdc_tip="" hdc_rc=0 hdc_live=""
	# trigger=<v> (issue #10734): set only by the idle pass; the capped path's lines stay unchanged.
	local hdc_tf=""
	if [[ "${REVIEW_SWEEP_HEAD_DESYNC_TRIGGER:-}" =~ ^[a-z_]{1,16}$ ]]; then
		hdc_tf=" trigger=${REVIEW_SWEEP_HEAD_DESYNC_TRIGGER}"
		# caller=<v> (issue #10834): only with a trigger, only when valid.
		if [[ "${REVIEW_SWEEP_HEAD_DESYNC_CALLER:-}" =~ ^[a-z_]{1,16}$ ]]; then
			hdc_tf+=" caller=${REVIEW_SWEEP_HEAD_DESYNC_CALLER}"
		fi
	fi
	if ! _review_head_desync_switch_on "${PR_HEAD_DESYNC_GUARD_ENABLED:-true}"; then
		echo "REVIEW_SWEEP_HEAD_DESYNC outcome=skipped reason=disabled pr=#${hdc_pr//[^0-9]/}${hdc_tf}" >&2
		return 0
	fi
	if ! [[ "${hdc_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [[ "${hdc_repo}" == *..* ]] \
		|| ! [[ "${hdc_pr}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${hdc_ref}" =~ ^[A-Za-z0-9._/-]+$ ]] || [[ "${hdc_ref}" == *..* ]] \
		|| ! [[ "${hdc_sha}" =~ ^[0-9a-f]{40}$ ]]; then
		echo "REVIEW_SWEEP_HEAD_DESYNC outcome=skipped reason=invalid_input pr=#${hdc_pr//[^0-9]/}${hdc_tf}" >&2
		return 0
	fi
	if [ "${hdc_head_repo}" != "${hdc_repo}" ]; then
		echo "REVIEW_SWEEP_HEAD_DESYNC outcome=skipped reason=cross_repo pr=#${hdc_pr}${hdc_tf}" >&2
		return 0
	fi
	hdc_tip="$(gh api "repos/${hdc_repo}/git/ref/heads/${hdc_ref}" --jq 'if type == "object" then (.object.sha // empty) else empty end' 2>/dev/null)" || hdc_rc=$?
	hdc_tip="$(printf '%s' "${hdc_tip}" | tr -d '[:space:]')"
	if [ "${hdc_rc}" -ne 0 ] || ! [[ "${hdc_tip}" =~ ^[0-9a-f]{40}$ ]]; then
		echo "REVIEW_SWEEP_HEAD_DESYNC outcome=read_failed pr=#${hdc_pr} rc=${hdc_rc}${hdc_tf}" >&2
		return 0
	fi
	if [ "${hdc_tip}" = "${hdc_sha}" ]; then
		echo "REVIEW_SWEEP_HEAD_DESYNC outcome=in_sync pr=#${hdc_pr} pr_head=${hdc_sha}${hdc_tf}" >&2
		# Idle pass only (trigger set, issue #10734): tells in_sync from a failed read.
		[ -z "${hdc_tf}" ] || printf 'in_sync\n'
		return 0
	fi
	# <head_sha> comes from the sweep's tick-start PR snapshot, so a normal push
	# after that snapshot also makes it differ from the tip. Confirm with a live
	# pulls/<pr> read (this path only): two spaced reads when the helper is
	# there (a ref update can land a few seconds before the PR head follows),
	# one plain read otherwise. Live head at the tip -> round cap; still
	# <head_sha> -> desync; neither -> `snapshot_stale` (caller skips the tick).
	if type gh_pr_head_wait >/dev/null 2>&1; then
		hdc_live="$(gh_pr_head_wait "${hdc_repo}" "${hdc_pr}" moved_from "${hdc_sha}" 2 || true)"
	else
		hdc_live="$(gh api "repos/${hdc_repo}/pulls/${hdc_pr}" --jq '.head.sha // ""' 2>/dev/null || true)"
	fi
	hdc_live="$(printf '%s' "${hdc_live}" | tr -d '[:space:]')"
	if ! [[ "${hdc_live}" =~ ^[0-9a-f]{40}$ ]]; then
		echo "REVIEW_SWEEP_HEAD_DESYNC outcome=read_failed reason=pr_head pr=#${hdc_pr} pr_head=${hdc_sha} branch_tip=${hdc_tip}${hdc_tf}" >&2
		return 0
	fi
	if [ "${hdc_live}" = "${hdc_tip}" ]; then
		echo "REVIEW_SWEEP_HEAD_DESYNC outcome=in_sync reason=snapshot_stale pr=#${hdc_pr} pr_head=${hdc_live}${hdc_tf}" >&2
		# Idle pass only: the live head moved off <head_sha> during the tick, so
		# the caller's row is stale; skip it this tick (the capped path prints nothing).
		[ -z "${hdc_tf}" ] || printf 'snapshot_stale\n'
		return 0
	fi
	if [ "${hdc_live}" != "${hdc_sha}" ]; then
		# The head moved during the tick and is still not the tip: neither the
		# round cap (counted for <head_sha>) nor a desync park fits yet. Tell
		# the caller to skip this PR for this tick; the next tick re-checks.
		echo "REVIEW_SWEEP_HEAD_DESYNC outcome=skipped reason=snapshot_stale pr=#${hdc_pr} pr_head=${hdc_sha} pr_head_live=${hdc_live} branch_tip=${hdc_tip}${hdc_tf}" >&2
		printf 'snapshot_stale\n'
		return 0
	fi
	echo "REVIEW_SWEEP_HEAD_DESYNC outcome=desync pr=#${hdc_pr} pr_head=${hdc_sha} branch_tip=${hdc_tip}${hdc_tf}" >&2
	printf '%s\n' "${hdc_tip}"
	return 0
}

review_sweep_head_desync_escalate()
{
	local hde_repo="${1:-}" hde_pr="${2:-}" hde_pr_head="${3:-}" hde_tip="${4:-}" hde_labels="${5:-[]}" hde_dry_run="${6:-false}"
	local hde_fields hde_resync="disabled" hde_resync_text hde_new_head="" hde_wait_rc=0 hde_body hde_alert="helper_missing" hde_msg_id=""
	local hde_tf=""
	if [[ "${REVIEW_SWEEP_HEAD_DESYNC_TRIGGER:-}" =~ ^[a-z_]{1,16}$ ]]; then
		hde_tf=" trigger=${REVIEW_SWEEP_HEAD_DESYNC_TRIGGER}"
		# caller=<v> (issue #10834): only with a trigger, only when valid.
		if [[ "${REVIEW_SWEEP_HEAD_DESYNC_CALLER:-}" =~ ^[a-z_]{1,16}$ ]]; then
			hde_tf+=" caller=${REVIEW_SWEEP_HEAD_DESYNC_CALLER}"
		fi
	fi
	# Caller-aware wording (issue #10834): consumer repositories run no review
	# sweep; there the orchestrator poller parks the PR. The sweep's text is unchanged.
	local hde_lead="The review sweep has stopped dispatching reviews for this PR"
	local hde_alert_lead="The review sweep stopped dispatching" hde_checker="the sweep"
	if [ -n "${hde_tf}" ] && [ "${REVIEW_SWEEP_HEAD_DESYNC_CALLER:-}" = "poll" ]; then
		hde_lead="The orchestrator poller has parked this PR and skips its automatic recovery passes"
		hde_alert_lead="The orchestrator poller parked it"
		hde_checker="the poller"
	fi
	hde_fields="pr=#${hde_pr//[^0-9]/} pr_head=${hde_pr_head//[^0-9a-f]/} branch_tip=${hde_tip//[^0-9a-f]/}"
	if ! [[ "${hde_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [[ "${hde_repo}" == *..* ]] || ! [[ "${hde_pr}" =~ ^[1-9][0-9]*$ ]] \
		|| ! [[ "${hde_pr_head}" =~ ^[0-9a-f]{40}$ ]] || ! [[ "${hde_tip}" =~ ^[0-9a-f]{40}$ ]] || [ "${hde_pr_head}" = "${hde_tip}" ]; then
		echo "::warning::REVIEW_SWEEP_HEAD_DESYNC outcome=escalate_failed reason=invalid_input ${hde_fields}${hde_tf}" >&2
		return 0
	fi
	if printf '%s' "${hde_labels}" | jq -e --arg l "${REVIEW_SWEEP_ROUND_CAP_LABEL}" 'type == "array" and index($l) != null' >/dev/null 2>&1; then
		echo "REVIEW_SWEEP_HEAD_DESYNC outcome=already_escalated ${hde_fields}${hde_tf}" >&2
		return 0
	fi
	if [ "${hde_dry_run}" = "true" ]; then
		echo "REVIEW_SWEEP_HEAD_DESYNC outcome=dry_run ${hde_fields}${hde_tf}" >&2
		return 0
	fi
	if _review_head_desync_switch_on "${PR_HEAD_DESYNC_RESYNC_ENABLED:-true}"; then
		# expected_head_sha is the real branch tip: a push in between makes
		# GitHub refuse the call instead of merging onto another commit.
		# GitHub documents it as "the most recent commit on the pull request's
		# branch". Never send the stale recorded head here: if GitHub accepted
		# it, the base would be merged onto that old commit and the branch
		# tip's commits could drop off the branch. With the tip, the worst case
		# is a 422, which parks the PR below (resync=refused).
		if gh api -X PUT "repos/${hde_repo}/pulls/${hde_pr}/update-branch" -f "expected_head_sha=${hde_tip}" >/dev/null 2>&1; then
			hde_resync="not_confirmed"
			if type gh_pr_head_wait >/dev/null 2>&1; then
				hde_new_head="$(gh_pr_head_wait "${hde_repo}" "${hde_pr}" moved_from "${hde_pr_head}" 3)" || hde_wait_rc=$?
				if [ "${hde_wait_rc}" -eq 0 ] && [[ "${hde_new_head}" =~ ^[0-9a-f]{40}$ ]]; then
					echo "REVIEW_SWEEP_HEAD_DESYNC outcome=resynced ${hde_fields} pr_head_new=${hde_new_head}${hde_tf}" >&2
					printf 'resynced\n'
					return 0
				fi
			fi
		else
			hde_resync="refused"
		fi
	fi
	case "${hde_resync}" in
		refused) hde_resync_text="tried (\"update branch\" with the branch tip) and refused by GitHub, for example because the branch is already up to date with its base or has a conflict." ;;
		not_confirmed) hde_resync_text="requested (\"update branch\" with the branch tip), but the pull request's head had not moved when ${hde_checker} checked again." ;;
		*) hde_resync_text="not tried (turned off by PR_HEAD_DESYNC_RESYNC_ENABLED)." ;;
	esac
	hde_body="${hde_lead}: GitHub did not move the pull request's recorded head to its branch tip after a push, so every review runs against a head that cannot change. The PR is labelled \`${REVIEW_SWEEP_ROUND_CAP_LABEL}\`.

- Head recorded on the pull request: \`${hde_pr_head}\`
- Branch tip: \`${hde_tip}\`
- Automatic resync: ${hde_resync_text}

What to do: use \"Update branch\" on the pull request or push to its branch, check that the pull request now shows the branch tip as its head, then remove \`${REVIEW_SWEEP_ROUND_CAP_LABEL}\`. The label is not removed automatically.

<!-- ai:review-head-desync:v1 pr_head=${hde_pr_head} branch_tip=${hde_tip} -->"
	# Comment first, label second (same reason as review_sweep_round_cap_escalate).
	if ! gh api "repos/${hde_repo}/issues/${hde_pr}/comments" -f body="${hde_body}" >/dev/null 2>&1; then
		echo "::warning::REVIEW_SWEEP_HEAD_DESYNC outcome=escalate_failed reason=comment_write ${hde_fields} resync=${hde_resync}${hde_tf}" >&2
		return 0
	fi
	local -a hde_label_api=(gh api)
	if type gh_api_retry >/dev/null 2>&1; then
		hde_label_api=(gh_api_retry --idempotent)
	fi
	if ! "${hde_label_api[@]}" "repos/${hde_repo}/issues/${hde_pr}/labels" -f "labels[]=${REVIEW_SWEEP_ROUND_CAP_LABEL}" >/dev/null 2>&1; then
		echo "::warning::REVIEW_SWEEP_HEAD_DESYNC outcome=escalate_failed reason=label_write ${hde_fields} resync=${hde_resync}${hde_tf}" >&2
		# The comment already landed (issue #10734): tells the idle pass not to
		# post it again next tick. The capped path compares only to `resynced`.
		printf 'comment_only\n'
		return 0
	fi
	if type tg_alert_configured >/dev/null 2>&1 && type tg_send_msg >/dev/null 2>&1; then
		if tg_alert_configured CRITICAL; then
			hde_msg_id="$(tg_send_msg "${hde_repo} PR ${hde_pr}: the pull request's recorded head ${hde_pr_head} is behind its branch tip ${hde_tip} (GitHub missed a head update; resync ${hde_resync}). ${hde_alert_lead} and labelled it ${REVIEW_SWEEP_ROUND_CAP_LABEL}."$'\n'"https://github.com/${hde_repo}/pull/${hde_pr}" CRITICAL 2>/dev/null || true)"
			if [ -n "${hde_msg_id}" ]; then
				hde_alert="sent"
			else
				hde_alert="not_delivered"
			fi
		else
			hde_alert="telegram_unconfigured"
		fi
	fi
	echo "REVIEW_SWEEP_HEAD_DESYNC outcome=escalated ${hde_fields} resync=${hde_resync} alert=${hde_alert}${hde_tf}" >&2
	# Only after the comment and the label landed (issue #10734): lets the idle
	# pass tell a park from a failed one. The capped path compares to `resynced`.
	printf 'parked\n'
	return 0
}

# Idle head-desync pass (issue #10734; contract in the header block).
review_sweep_head_desync_idle_pass()
{
	local hip_repo="${1:-}" hip_prs="${2:-}" hip_state_file="${3:-}" hip_dry_run="${4:-false}"
	local hip_hours="${PR_HEAD_DESYNC_IDLE_HOURS:-6}" hip_max="${PR_HEAD_DESYNC_IDLE_MAX_PER_TICK:-10}"
	local hip_now hip_state='{}' hip_state_raw hip_size hip_plan hip_row hip_pr hip_ref hip_sha hip_head_repo hip_labels
	local hip_tip hip_resync hip_records="" hip_new_state hip_dir hip_tmp hip_sticky_row hip_sticky_labelled hip_was_desync hip_present
	local hip_checked=0 hip_desync=0 hip_resynced=0 hip_escalated=0 hip_stale=0 hip_sticky=0 hip_comment_only=0
	local -a hip_rows=() hip_sticky_rows=()
	# Log tag (issue #10834): " trigger=idle", plus " caller=<v>" when the
	# caller set a valid REVIEW_SWEEP_HEAD_DESYNC_CALLER (the poller passes
	# `poll`); the sweep sets none, so its lines stay unchanged.
	local hip_tf=" trigger=idle"
	if [[ "${REVIEW_SWEEP_HEAD_DESYNC_CALLER:-}" =~ ^[a-z_]{1,16}$ ]]; then
		hip_tf+=" caller=${REVIEW_SWEEP_HEAD_DESYNC_CALLER}"
	fi
	if ! _review_head_desync_switch_on "${PR_HEAD_DESYNC_GUARD_ENABLED:-true}"; then
		echo "REVIEW_SWEEP_HEAD_DESYNC outcome=skipped reason=disabled${hip_tf}" >&2
		return 0
	fi
	if ! [[ "${hip_hours}" =~ ^[0-9]{1,4}$ ]]; then
		echo "::warning::REVIEW_SWEEP_HEAD_DESYNC outcome=invalid_setting name=PR_HEAD_DESYNC_IDLE_HOURS default=6${hip_tf}" >&2
		hip_hours=6
	fi
	hip_hours=$((10#${hip_hours}))
	if [ "${hip_hours}" -eq 0 ]; then
		echo "REVIEW_SWEEP_HEAD_DESYNC outcome=skipped reason=idle_disabled${hip_tf}" >&2
		return 0
	fi
	if ! [[ "${hip_max}" =~ ^[0-9]{1,3}$ ]] || [ "$((10#${hip_max}))" -gt 100 ]; then
		echo "::warning::REVIEW_SWEEP_HEAD_DESYNC outcome=invalid_setting name=PR_HEAD_DESYNC_IDLE_MAX_PER_TICK default=10${hip_tf}" >&2
		hip_max=10
	fi
	hip_max=$((10#${hip_max}))
	if [ "${hip_max}" -eq 0 ]; then
		echo "REVIEW_SWEEP_HEAD_DESYNC outcome=skipped reason=idle_cap_zero${hip_tf}" >&2
		return 0
	fi
	if ! [[ "${hip_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [[ "${hip_repo}" == *..* ]]; then
		echo "REVIEW_SWEEP_HEAD_DESYNC outcome=skipped reason=invalid_input${hip_tf}" >&2
		return 0
	fi
	hip_now="$(date -u +%s)"
	# "Checked recently" state. Missing -> empty; symlinked, oversized or
	# malformed -> empty plus one warning (fail open to the per-tick cap).
	if [ -n "${hip_state_file}" ] && { [ -e "${hip_state_file}" ] || [ -L "${hip_state_file}" ]; }; then
		hip_state_raw=""
		if [ ! -L "${hip_state_file}" ] && [ -f "${hip_state_file}" ] && [ -r "${hip_state_file}" ]; then
			hip_size="$(wc -c < "${hip_state_file}" 2>/dev/null | tr -d '[:space:]' || true)"
			if [[ "${hip_size}" =~ ^[0-9]+$ ]] && [ "${hip_size}" -le 65536 ]; then
				hip_state_raw="$(jq -c 'if type == "object" and (.v // 0) == 1 and ((.checked // null) | type) == "object" then
					.checked | with_entries(select((.key | test("^[1-9][0-9]*$"))
						and (.value | type) == "object"
						and ((.value.at // null) | type) == "number" and (.value.at | floor) == .value.at
						and ((.value.head // null) | type) == "string" and (.value.head | test("^[0-9a-f]{40}$")))
						| .value |= ({at, head} + (if .desync == true then {desync: true} else {} end)))
				else error("bad state") end' "${hip_state_file}" 2>/dev/null || true)"
			fi
		fi
		if [ -n "${hip_state_raw}" ]; then
			hip_state="${hip_state_raw}"
		else
			echo "::warning::REVIEW_SWEEP_HEAD_DESYNC outcome=state_unreadable${hip_tf}" >&2
		fi
	fi
	# Selection from the caller's snapshot only (no API call).
	hip_plan="$(printf '%s' "${hip_prs}" | jq -c --arg repo "${hip_repo}" --arg filter "${HEAD_REF_FILTER:-}" \
		--arg needs_human "${REVIEW_SWEEP_ROUND_CAP_LABEL}" --argjson now "${hip_now}" --argjson hours "${hip_hours}" \
		--argjson max "${hip_max}" --argjson state "${hip_state}" '
		if type != "array" then error("snapshot is not an array") else . end
		| length as $candidates
		| [ .[] | select(type == "object")
			| select(((.number // null) | type) == "number" and .number >= 1 and (.number | floor) == .number)
			| select(((.head_ref // null) | type) == "string")
			| select((.head_ref | test("^ai/issue-[1-9][0-9]*$")) or (.head_ref | startswith("orchestrator/")))
			| select((.head_repo // "") == $repo)
			| select($filter == "" or (.head_ref | contains($filter)))
			| select(((.labels // []) | if type == "array" then index($needs_human) else null end) == null)
			| select(((.head_sha // null) | type) == "string" and (.head_sha | test("^[0-9a-f]{40}$")))
			| select(((.updated_at // null) | type) == "string")
			| ((.updated_at | sub("\\.[0-9]+Z$"; "Z")) | try fromdateiso8601 catch null) as $u
			| select($u != null and $u <= ($now - $hours * 3600))
			| . + {updated_epoch: $u} ] as $idle
		| [ $idle[] | . as $r | ($state[($r.number | tostring)] // null) as $e
			| $r + {recent: ($e != null and $e.head == $r.head_sha and ($now - $e.at) >= 0 and ($now - $e.at) < ($hours * 3600)),
				last_checked: (if $e != null and $e.head == $r.head_sha then $e.at else 0 end)} ] as $tagged
		# Never-checked heads first, then the least recently checked, then the
		# oldest updated_at: a re-due PR cannot starve a newer unchecked one.
		| ([ $tagged[] | select(.recent | not) ] | sort_by(.last_checked, .updated_epoch, .number)) as $due
		| [ $due[:$max][] | .number ] as $sel
		| {candidates: $candidates, idle: ($idle | length), recent: ([ $tagged[] | select(.recent) ] | length),
			capped: ([($due | length) - $max, 0] | max),
			# Numbers of every input PR: the prune keeps their entries (rotation).
			present: [ .[] | select(type == "object") | (.number // null) | select(type == "number") | tostring ],
			selected: [ $due[:$max][] | ($state[(.number | tostring)] // null) as $e
				| {number, head_ref, head_sha, head_repo, labels: (.labels // []),
					was_desync: ($e != null and $e.desync == true and $e.head == .head_sha)} ],
			sticky: [ .[] | select(type == "object")
				| select(((.number // null) | type) == "number" and .number >= 1 and (.number | floor) == .number)
				| select(((.head_sha // null) | type) == "string" and (.head_sha | test("^[0-9a-f]{40}$")))
				| .number as $n | ($state[($n | tostring)] // null) as $e
				| select($e != null and $e.desync == true and $e.head == .head_sha)
				| select(($sel | any(.[]; . == $n)) | not)
				| {number, head_sha,
					labelled: (((.labels // []) | if type == "array" then index($needs_human) else null end) != null)} ]}' 2>/dev/null || true)"
	if [ -z "${hip_plan}" ]; then
		echo "REVIEW_SWEEP_HEAD_DESYNC outcome=skipped reason=invalid_input${hip_tf}" >&2
		return 0
	fi
	# Confirmed desync still on the same snapshot head (issue #10734): parked
	# or comment_only on an earlier tick. Those PRs now carry ai:needs-human
	# or a fresh updated_at, or are "recent", so the selection above no longer
	# reaches them; without this the dispatch loop would review the stale head
	# again. Skipped (printed) every tick until the head moves. A labelled
	# entry is re-recorded so it outlives the 2 x IDLE_HOURS prune while the
	# PR stays parked; an unlabelled (comment_only) one keeps its time, so it
	# is re-checked, and its label retried, once it is due again.
	mapfile -t hip_sticky_rows < <(printf '%s' "${hip_plan}" | jq -r '.sticky[]? | "\(.number) \(.head_sha) \(.labelled)"' 2>/dev/null || true)
	for hip_sticky_row in "${hip_sticky_rows[@]}"; do
		read -r hip_pr hip_sha hip_sticky_labelled <<< "${hip_sticky_row}"
		[[ "${hip_pr}" =~ ^[1-9][0-9]*$ ]] && [[ "${hip_sha}" =~ ^[0-9a-f]{40}$ ]] || continue
		hip_sticky=$((hip_sticky + 1))
		if [ "${hip_sticky_labelled}" = "true" ]; then
			hip_records+="${hip_pr} ${hip_sha} desync"$'\n'
		fi
		echo "REVIEW_SWEEP_HEAD_DESYNC outcome=skipped reason=desync_confirmed pr=#${hip_pr} pr_head=${hip_sha}${hip_tf}" >&2
		printf '%s\n' "${hip_pr}"
	done
	mapfile -t hip_rows < <(printf '%s' "${hip_plan}" | jq -c '.selected[]' 2>/dev/null || true)
	for hip_row in "${hip_rows[@]}"; do
		hip_pr="$(printf '%s' "${hip_row}" | jq -r '.number')"
		hip_ref="$(printf '%s' "${hip_row}" | jq -r '.head_ref')"
		hip_sha="$(printf '%s' "${hip_row}" | jq -r '.head_sha')"
		hip_head_repo="$(printf '%s' "${hip_row}" | jq -r '.head_repo')"
		hip_labels="$(printf '%s' "${hip_row}" | jq -c '.labels')"
		hip_was_desync="$(printf '%s' "${hip_row}" | jq -r '.was_desync')"
		hip_checked=$((hip_checked + 1))
		hip_tip="$(REVIEW_SWEEP_HEAD_DESYNC_TRIGGER=idle GH_TOKEN="${READ_TOKEN:-${GH_TOKEN:-}}" \
			review_sweep_head_desync_check "${hip_repo}" "${hip_pr}" "${hip_ref}" "${hip_sha}" "${hip_head_repo}" || true)"
		hip_tip="$(printf '%s' "${hip_tip}" | tr -d '[:space:]')"
		if [ "${hip_tip}" = "snapshot_stale" ]; then
			# The head moved during the tick: skip it now, record nothing.
			hip_stale=$((hip_stale + 1))
			printf '%s\n' "${hip_pr}"
			continue
		fi
		if [ "${hip_tip}" = "in_sync" ]; then
			# The branch tip is the PR's head (again): no desync, so a sticky
			# flag from an earlier tick ends here (recorded without it).
			hip_records+="${hip_pr} ${hip_sha}"$'\n'
			continue
		fi
		if ! [[ "${hip_tip}" =~ ^[0-9a-f]{40}$ ]]; then
			if [ "${hip_was_desync}" = "true" ]; then
				# Confirmed desync on this same head earlier (due re-check, issue
				# #10734): a failed re-read proves nothing, so keep the sticky
				# flag and keep skipping; it is re-checked after IDLE_HOURS.
				hip_records+="${hip_pr} ${hip_sha} desync"$'\n'
				printf '%s\n' "${hip_pr}"
				continue
			fi
			hip_records+="${hip_pr} ${hip_sha}"$'\n'
			continue
		fi
		hip_desync=$((hip_desync + 1))
		hip_resync="$(REVIEW_SWEEP_HEAD_DESYNC_TRIGGER=idle \
			review_sweep_head_desync_escalate "${hip_repo}" "${hip_pr}" "${hip_sha}" "${hip_tip}" "${hip_labels}" "${hip_dry_run}" || true)"
		# Record only a final outcome: a dry run or a failed comment write is
		# not recorded, so the next tick checks (and skips) the PR again.
		case "$(printf '%s' "${hip_resync}" | tr -d '[:space:]')" in
			resynced)
				hip_resynced=$((hip_resynced + 1))
				hip_records+="${hip_pr} ${hip_sha}"$'\n'
				;;
			parked)
				hip_escalated=$((hip_escalated + 1))
				hip_records+="${hip_pr} ${hip_sha} desync"$'\n'
				;;
			comment_only)
				# Comment posted, label write failed: recorded so the label is
				# retried after IDLE_HOURS, not with a duplicate comment every tick.
				hip_comment_only=$((hip_comment_only + 1))
				hip_records+="${hip_pr} ${hip_sha} desync"$'\n'
				;;
		esac
		# Either way the snapshot head is stale: the caller must not dispatch on it.
		printf '%s\n' "${hip_pr}"
	done
	if [ "${hip_dry_run}" != "true" ] && [ -n "${hip_state_file}" ]; then
		# Prune: an entry older than 2 x IDLE_HOURS is dropped only when its PR
		# is not in <prs json>. A PR still listed keeps its entry whatever its
		# age, so its last check keeps ranking it behind never-checked heads
		# (a pruned entry would rank as never checked and could starve the
		# newest PR). <prs json> is the caller's pre-filtered list, so a PR left
		# out for one tick (active review run, hold label) keeps its entry for
		# 2 x IDLE_HOURS; closed PRs expire within 2 x IDLE_HOURS.
		hip_present="$(printf '%s' "${hip_plan}" | jq -c '.present // [] | if type == "array" then . else [] end' 2>/dev/null || true)"
		[ -n "${hip_present}" ] || hip_present='[]'
		hip_new_state="$(printf '%s' "${hip_records}" | jq -c -R -s --argjson state "${hip_state}" --argjson now "${hip_now}" \
			--argjson hours "${hip_hours}" --argjson present "${hip_present}" '
			($state | with_entries(select((($now - .value.at) < ($hours * 7200)) or (.key as $k | $present | any(.[]; . == $k))))) as $kept
			| [ split("\n")[] | select(test("^[1-9][0-9]* [0-9a-f]{40}( desync)?$")) | split(" ")
				| {key: .[0], value: ({at: $now, head: .[1]} + (if .[2] == "desync" then {desync: true} else {} end))} ] | from_entries as $fresh
			| {v: 1, checked: ($kept + $fresh)}' 2>/dev/null || true)"
		# The reader above rejects a file over 65,536 bytes, so never write one:
		# trim to 700 entries (at most ~90 bytes each), desync entries first, then
		# the most recently checked. A trimmed PR only ranks as never checked.
		if [ "${#hip_new_state}" -gt 65000 ]; then
			echo "::warning::REVIEW_SWEEP_HEAD_DESYNC outcome=state_oversize bytes=${#hip_new_state}${hip_tf}" >&2
			hip_new_state="$(printf '%s' "${hip_new_state}" | jq -c '.checked |= (to_entries | sort_by((.value.desync != true), -.value.at) | .[:700] | from_entries)' 2>/dev/null || true)"
			# Still over the bound (a future entry shape): write nothing and keep the last valid file.
			[ "${#hip_new_state}" -le 65000 ] || hip_new_state=""
		fi
		hip_dir="$(dirname -- "${hip_state_file}")"
		hip_tmp=""
		if [ -n "${hip_new_state}" ] && [ ! -L "${hip_state_file}" ] && [ ! -L "${hip_dir}" ] && mkdir -p -- "${hip_dir}" 2>/dev/null; then
			hip_tmp="$(mktemp "${hip_dir}/.state.XXXXXX" 2>/dev/null || true)"
		fi
		if [ -n "${hip_tmp}" ] && printf '%s\n' "${hip_new_state}" > "${hip_tmp}" 2>/dev/null && mv -f -- "${hip_tmp}" "${hip_state_file}" 2>/dev/null; then
			:
		else
			[ -z "${hip_tmp}" ] || rm -f -- "${hip_tmp}"
			echo "::warning::REVIEW_SWEEP_HEAD_DESYNC outcome=state_write_failed${hip_tf}" >&2
		fi
	fi
	echo "REVIEW_SWEEP_HEAD_DESYNC outcome=idle_pass${hip_tf} $(printf '%s' "${hip_plan}" | jq -r '"candidates=\(.candidates) idle=\(.idle) recent=\(.recent)"') checked=${hip_checked} capped=$(printf '%s' "${hip_plan}" | jq -r '.capped') desync=${hip_desync} resynced=${hip_resynced} escalated=${hip_escalated} snapshot_stale=${hip_stale} idle_hours=${hip_hours} max_per_tick=${hip_max} sticky=${hip_sticky} comment_only=${hip_comment_only}" >&2
	return 0
}
