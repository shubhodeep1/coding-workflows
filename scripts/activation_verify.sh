#!/usr/bin/env bash
# Activation verification (port P4, docs/plans/replace-claude-sessions-with-cli-engine-plan.md
# Phase 8c).
#
# Right after work lands on the default branch, the ACTIVATION_VERIFY role
# (prompts/mode-activation-verify.txt, built from the activation scope of
# .claude/commands/verify-activation.md) reads the merged code and grades it
# LIVE (runs on its own trigger) or DORMANT (something still has to happen),
# listing every gap. Then:
#   - the verdict is posted on the linked issue (or the PR) or the project's
#     tracking issue, ending in <!-- ai:activation:v1 verdict=<V> source=<key> -->;
#   - `code` gaps become one standalone issue for the normal pipeline, whose
#     body starts with <!-- ai:activation-fix:v1 source=<key> --> (a merge that
#     closes such an issue is graded, but its code gaps stay in its verdict
#     comment and open no new fix issue, so fixes never recurse; issue #11312);
#   - `operator` gaps are written to the repository's ai:operator-step issue
#     (scripts/operator_step_issue.py);
#   - one Telegram message: WARNING when a person has to act (DORMANT with
#     operator steps, or a code-gap fix issue that could not be checked or
#     opened), DEBUG otherwise (LIVE, or DORMANT with only code gaps that
#     went to the pipeline's fix issue).
#
# Usage:
#   activation_verify.sh pr       issue_pr_status.yml, after a PR merged into
#                                 the default branch. Env: REPOSITORY,
#                                 PR_NUMBER, MERGE_SHA, PR_TITLE, PR_BODY,
#                                 LINKED_ISSUE (number or empty), PR_COMMITS,
#                                 TARGET_DIR; optional PR_HEAD_REF and
#                                 PR_HEAD_REPOSITORY (see the sync-PR skip),
#                                 PR_LABELS (JSON array of label names) and
#                                 ACTIVATION_VERIFY_EXEMPT_GLOBS (see the
#                                 exempt-path skip).
#   activation_verify.sh project  the poller, when an orchestrator project
#                                 completes. Env: REPOSITORY, TRACKING_NUM,
#                                 PROJECT_TITLE, PROJECT_BODY, TARGET_DIR,
#                                 FINAL_PR, PROJECT_FILES_JSON (planned file
#                                 hints when no final PR is available).
#   activation_verify.sh unverified
#                                 issue_pr_status.yml "Record unverified
#                                 activation", when the job could not resolve
#                                 its trusted support commit (issue #11311).
#                                 Env: REPOSITORY, PR_NUMBER; optional
#                                 MERGE_SHA and ACTIVATION_UNVERIFIED_REASON.
#                                 Writes the ai:operator-step entry
#                                 activation-unverified-pr-<n> and sends one
#                                 WARNING; needs no TARGET_DIR.
# Common env: SUPPORT_DIR (checkout holding scripts/ and prompts/, default
# the repository root of this script), RUNTIME_DIR, ACTIVATION_VERIFY_ENABLED
# (default true), ACTIVATION_VERIFY_MODEL, ACTIVATION_VERIFY_REASONING,
# MOCK_ACTIVATION_VERIFY_JSON (tests only: used instead of the model).
#
# The model runs read-only in TARGET_DIR without GH_TOKEN, GITHUB_TOKEN or
# TG_BOT_SECRET. It needs OPENROUTER_API_KEY for the model call; that value
# is removed from every model-derived field before any GitHub write.
#
# Consumer workflow-sync PRs are not verified: a merged PR from the updater's
# own same-repository branch (auto/update-workflows-<sha12>, or ai-sync/stable
# when UPDATER_PR_DELIVERY_ENABLED is false) only refreshes upstream-managed
# wrappers, so grading it produced activation-gap issues and verdict comments
# that were noise. The skip needs PR_HEAD_REF and a PR_HEAD_REPOSITORY equal to
# REPOSITORY; a missing value verifies as before. It runs before any GitHub
# call, so a skipped PR costs no API request.
#
# Plans and raw input drops are not verified (issue #4726 in
# tele-funtoken-msg-scoring): a merged plan or a designer's raw game build
# reads to the model as unshipped work, so it filed a code gap that the
# pipeline then built and merged with nobody asking. In PR mode:
#   - a PR labelled ai:skip-activation-verify is skipped before any GitHub
#     call (reason=skip_label);
#   - when every changed file matches ACTIVATION_VERIFY_EXEMPT_GLOBS
#     (comma-separated, default docs/plans/**,docs/deploy-activation/**; a
#     value replaces the default; `**` spans folders, `*` stays inside one),
#     the merge is skipped without a model call or comment
#     (reason=exempt_paths);
#   - a mixed PR is verified on its other files only; the exempt ones go to
#     the model as exempt_changed_files, which it must never turn into a gap.
# Activation logs written by /deploy-activate (docs/deploy-activation/) are
# exempt too (hylifegroup.com PRs #147/#148): the model read their open
# runbook lines as unmet operator steps, so each log merge filed a new
# ai:operator-step entry, the daily routine worked that entry and wrote
# another log.
# Project mode is unchanged: a project was ordered explicitly.
#
# Model text never starts a comment line ("Summary: ", "Trigger: ", "Fix: "):
# the poller's /judge_resume, /revalidate and /re-security-pass handlers match
# a command at the start of any tracking-issue comment line.
#
# Never fails its caller: every problem is logged and the exit code is 0.
# API budget (CLAUDE.md §15): in `pr` mode, one linked-issue read and one
# paginated PR-files lookup (the status job cannot share its issue snapshot);
# in `project` mode, one final-PR-files lookup when that PR is recorded;
# in both modes, one open-pull-request listing for the model context
# (activation_open_prs_json);
# in `pr` mode, at most one GraphQL issue read when the merged pull request
# names at least one other issue of this repository
# (activation_named_open_issues_json; none when it names none);
# when code gaps exist, one source-key search before creating the fix issue;
# one comment, at most one fix-issue create, and the operator-step writer's calls.
# Write reconciliation (CONSIST-001, workflow-optimization-2026-10-08), only
# after a failed write: a failed fix-issue create reruns the marker search once
# and is never retried (search lag could hide the issue it created); a failed
# verdict POST lists the target issue's comments once and retries the POST once
# only when no trusted comment ends in the same marker (no retry when the
# listing fails). Logs: outcome=fix_issue_reused reason=create_failed_recheck,
# outcome=verdict_comment_reconciled, op=verdict_comment_retry,
# op=verdict_comment_recheck outcome=lookup_failed.
# The tracked-symlink listing (activation_tracked_symlinks_json) is local git
# only and makes no GitHub API call.
#
# Code gaps an open pull request already fixes (tele-funtoken-msg-scoring
# #4992): the model sees the open pull requests and may tag a code gap with
# `open_pr`. A tag naming a pull request outside that list is dropped. Tagged
# gaps stay in the verdict comment, marked as in progress in that pull
# request, but go into no fix issue, so the pipeline never plans a duplicate
# of work that is already under review. When every code gap is tagged, no fix
# issue is searched for or opened.
# Code gaps an open issue named by the merged pull request already asks for
# (tele-funtoken-msg-scoring #6971/#6973, issue #11800): in `pr` mode the host
# collects the issue numbers the pull request's title and first 6000 body
# characters name in this repository (bare `#N`, `<this repo>#N` or this
# repository's issue URL; at most 10; the pull request and its linked issue
# left out), reads them in one GraphQL call and gives the model the open ones
# by a trusted author as `named_open_issues`. The model may tag a code gap with
# `open_issue`; a tag naming an issue outside that list is dropped, and an
# `open_pr` tag wins. Tagged gaps stay in the verdict comment, marked as
# already tracked in that issue, but go into no fix issue. A failed lookup
# leaves the list empty, so every code gap is filed as before (fail open).
# Logs: op=named_issues collected=<c> listed=<l> outcome=ok|none|collect_failed|lookup_failed|parse_failed,
# op=tracked_by_issue gap=<index> issue=<N> outcome=left_to_open_issue.
# Release-pending gaps (stuck-states P10, Refs #8291): work that only takes
# effect once the next `@stable` release ships it is reported by the model as
# a `code` gap whose `dormant_until` starts with `@stable contains`. The
# normaliser marks such a gap `release_pending`, rewrites its condition to
# `@stable contains <merge commit>` (this run's own commit, never a model
# value) and reroutes a model `operator` gap carrying that condition to `code`
# (`rerouted`), so promoting `main`, tagging `stable` and the consumer sync
# never reach a person. An `operator` gap with no condition whose title is a
# release verb naming `stable` or the consumer sync, and that names no secret,
# token, setting or similar, is rerouted the same way (issue #9393), matching
# `_is_release_entry` in scripts/operator_step_issue.py (RELEASE_STEP_TITLE_RE
# and HUMAN_OBJECT_TITLE_RE match the writer's; a test checks parity).
# Release-pending gaps appear only in the verdict
# comment: no fix issue, no operator step, no WARNING. The poller's
# `operator_step_issue.py resolve` step ticks older release entries once
# `stable` contains their merge. Log: op=release_pending_gaps count= rerouted=
# outcome=left_to_release. RELEASE_CONDITION_RE matches the one in
# scripts/operator_step_issue.py (a test checks parity).
# Gap dedup (issue #10640; ACTIVATION_GAP_DEDUP_ENABLED, default true): one
# open activation-fix issue per unresolved gap, not one per merged PR. Before
# the model call one `is:open` search lists the open, trusted activation-fix
# issues and their gap titles (context key open_activation_fix_gaps). Each code
# gap gets keys (title hash, `*_OPERATOR_STEP` placeholder hashes, else runbook
# path hashes); a new fix issue records them on a hidden second line
# <!-- ai:activation-gaps:v1 keys=... --> (the first line is unchanged), and an
# older issue's keys are rebuilt from its own entries. A gap whose key an open
# fix issue holds goes into no new issue: its holder gets one "Also found
# after" comment ending in <!-- ai:activation-gap-seen:v1 source=<key> -->
# (checked first, so a re-run posts it once), and its verdict line says
# "already tracked in #N". Only new gaps open an issue; when all are held no
# issue is created and the per-source search is skipped. A failed, unparsable
# or truncated (over 100, or incomplete_results) listing keeps the per-source
# path unchanged. A runbook-path key never holds a gap on its own. API budget
# with the switch on: +1 search per run (the per-source search still runs
# before a create, because only it sees this source's closed fix issue), and
# per holder one paginated comment
# listing and at most one comment. Logs: op=gap_dedup held= new= issue=,
# outcome=fix_issue_reused reason=gap_already_open issue=,
# op=gap_note issue= outcome=posted|already_posted|lookup_failed|post_failed,
# op=gap_note outcome=skipped reason=fix_issue_failed held=,
# op=gap_dedup outcome=same_source_reused new= issue=,
# op=gap_dedup outcome=skip reason=annotate_failed|split_failed,
# op=gap_note outcome=skipped reason=held_map_failed.
# POSTs are single-attempt: retrying after a lost response can duplicate writes.
# The exceptions: the verdict comment, which is retried once, and only
# after a successful listing shows no trusted comment ending in its marker
# (see the write-reconciliation note above); and the operator-step upsert,
# retried once after ACTIVATION_OPERATOR_RETRY_DELAY_SECS (issue #11312): it is
# keyed, so a duplicate entry comment for the same key is harmless (the
# highest-id comment wins). The fix-issue create is never retried.
# Cross-repo gates (issue #11183; ACTIVATION_CROSS_REPO_ENABLED, default true):
# before the model call, scripts/activation_cross_repo.py reads the changed
# .github/workflows files on the host and, for each job-level `uses:` of a
# reusable workflow in another repository, adds context key
# cross_repo_dependencies (and cross_repo_dependencies_status): the callee's
# `on.workflow_call` interface at the pinned ref, whether it exists there or
# only on its default branch (with the newest commit touching it),
# deterministic caller/callee checks (missing required input, unknown input,
# missing required secret, unpassed optional secret, downloaded artifact the
# callee never uploads, output never read while an artifact is downloaded),
# the callee repository's open ai:operator-step entries naming the callee
# (pipeline-login entries only, as operator_step_issue.py trusts them), and
# the external allowlists in scripts/activation_external_gates.json. No
# changed workflow calling another repository: zero calls and an unchanged
# context. API budget otherwise: one `user` read; per callee
# (ACTIVATION_CROSS_REPO_MAX_CALLEES, default 5) one contents read, plus one
# contents read and one commits or repository read when absent at the pinned
# ref (a repository the token cannot read is `partial`, never a missing
# callee); per callee repository one tracker listing and one paginated comment
# read (at most 26 calls with the default cap, plus one per extra 100-comment
# tracker page). The helper runs under
# ACTIVATION_CROSS_REPO_TIMEOUT_SECS (default 180). A release-pending gap whose
# `dormant_until` is `@stable contains <owner>/<repo>@<40hex>` keeps it only
# when that pair is a `@stable`-pinned callee's repository and default-branch
# commit in this context (normalised field release_repo); the pair of a callee
# pinned to a SHA, tag or branch makes a normal `code` gap with no condition
# (move the pin); any other is rewritten to this run's commit. Logs: ACTIVATION_VERIFY op=cross_repo callees= api_calls=
# outcome=ok|none|partial|unavailable reason= [failed_callees=] (from the helper),
# op=cross_repo outcome=skip reason=disabled|helper_missing, and
# cross_repo_dependencies unavailable reason=helper_output_invalid|context_merge_failed.
# Unverified verdicts (issue #11310): in consumer repositories the verifier
# ran on codex's read-only sandbox, which cannot start on GitHub-hosted Ubuntu
# 24.04 runners (AppArmor restricts unprivileged user namespaces), so it read
# nothing and posted a gap-less DORMANT that routed to nobody. The normaliser
# now adds `unverified` and `unverified_reason`: model_flag (the model set
# `checkout_unreadable`), no_gaps (DORMANT with an empty gap list, which the
# prompt never allows as a grade) or unreadable_summary (a gap-less verdict
# whose summary names an executor or namespace failure). Such a first pass, or
# invalid output whose codex stderr shows a sandbox start failure
# (ACTIVATION_SANDBOX_ERROR_RE), gets one codex retry with
# `--sandbox danger-full-access` inside the unchanged codex_isolated_exec.sh
# read-only container (never through claude_run_selected), bounded so both
# passes take at most 4/3 of ACTIVATION_VERIFY_TIMEOUT_SECS (under 120 s
# left: outcome=not_run). Still unverified:
# no final verdict, no fix issue and no gap-dedup notes; the operator-step
# entry `activation-unverified-<key>` asks for a re-run (no --source-sha, so
# no promote cycle ticks it), an `## Activation: UNVERIFIED` comment ends in
# the existing `partial=true` marker, and one WARNING is sent. A graded run
# that may be a re-grade (PR mode with GITHUB_RUN_ATTEMPT above 1, or project
# mode) ticks that entry with `operator_step_issue.py done --reason regraded`.
# Test-only: MOCK_ACTIVATION_VERIFY_RETRY_JSON is the retry output in mock
# mode (unset: no mock retry). API budget: an unverified run makes the writer's
# upsert calls and one comment instead of the verdict's writes; a re-grade adds
# the writer's `done` calls (one identity read, one listing, one comment read,
# at most one write). Logs: op=sandbox_fallback sandbox=unavailable|unknown
# reason=unverified_verdict|invalid_output outcome=graded|unverified|invalid|not_run,
# verdict=UNVERIFIED model_verdict= code_gaps=0 operator_gaps=0 outcome=unverified
# reason= sandbox=, op=operator_issue key= outcome=written|warn|failed,
# op=unverified_tick outcome=<writer outcome>|failed|skip.
# Merges that end without a verdict (issue #11312): a model reply that fails
# normalisation (and shows no sandbox error) gets one more model call with the
# same prompt (op=model_retry reason=invalid_verdict; test-only
# MOCK_ACTIVATION_VERIFY_RETRY_JSON is the second reply in mock mode, unset:
# the same mock). Both passes share the #11310 budget (4/3 of
# ACTIVATION_VERIFY_TIMEOUT_SECS; under 120 s left the retry is skipped with
# op=model_retry outcome=skip reason=insufficient_time). A failed operator-step upsert (any exit but 0, 1 or 3) is
# retried once after ACTIVATION_OPERATOR_RETRY_DELAY_SECS (default 20, an
# integer 0-120; op=operator_issue_retry); when it still fails the run goes on
# (op=operator_issue outcome=warn reason=operator_issue_failed), the verdict
# comment lists the operator steps itself (it is the durable record) and the
# one end-of-run Telegram message is a WARNING. Every other path where a merge
# that needs grading ends without a posted verdict (multi_commit_rebase,
# fallback_diff_failed, files_unavailable, codex_config_failed,
# claude_capacity_wait, invalid_verdict, fix_issue_failed,
# verdict_comment_failed, fix_lookup_failed (the partial comment is posted,
# but the verdict is not finalized; the end-of-run message is the WARNING),
# and unexpected_error: an EXIT trap for a script
# abort once the merge is known to need grading) writes the ai:operator-step entry
# activation-unverified-<key> ("Re-run activation verification for ...";
# no --source-sha, so no promote cycle ticks it) and sends one WARNING unless
# that path already sent one. Exempt paths, skip labels, sync PRs and an empty
# merge diff write nothing. Merges that close a trusted ai:activation-fix
# issue are graded (outcome=fix_merge_operator_only reason=activation_fix_merge):
# gap dedup is off, no fix issue is searched for, opened or noted, code gaps stay
# in the verdict comment (op=fix_merge_code_gaps count= outcome=left_in_comment)
# with a note that no fix issue is opened, and operator gaps go to the pr-<n>
# entry. Issue #12564: when such a merge is graded DORMANT with untracked code
# gaps, the posted verdict is followed by one ai:operator-step entry
# fix-gaps-<key> ("Decide on the code gaps left after activation-fix merge
# ...", listing the gap titles and linking the verdict comment; no
# --source-sha, so no promote cycle ticks it); the WARNING stays. Log:
# op=fix_merge_code_gaps key=fix-gaps-<key> count= outcome=entry_recorded|entry_failed
# reason=tracker_unconfirmed|invalid_key. Logs: op=unverified_entry key= outcome=recorded|unconfirmed|failed reason=.
# Log: ACTIVATION_VERIFY mode= item= verdict= code_gaps= operator_gaps= outcome= reason=
set -uo pipefail

ACTIVATION_SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SUPPORT_DIR="${SUPPORT_DIR:-$(cd "${ACTIVATION_SELF_DIR}/.." && pwd)}"
RUNTIME_DIR="${RUNTIME_DIR:-${RUNNER_TEMP:-/tmp}/activation-verify}"
mkdir -p "${RUNTIME_DIR}"
# shellcheck source=/dev/null
source "${SUPPORT_DIR}/scripts/gh_helpers.sh"

activation_log()
{
	echo "ACTIVATION_VERIFY $*"
}

# Best-effort Telegram send through tg_helpers.sh (level filtering included).
_activation_tg_send()
{
	local msg="$1" level="$2"
	[ -f "${SUPPORT_DIR}/scripts/tg_helpers.sh" ] || return 0
	# shellcheck source=/dev/null
	source "${SUPPORT_DIR}/scripts/tg_helpers.sh" 2>/dev/null || true
	if declare -F tg_send_msg >/dev/null 2>&1; then
		tg_send_msg "${msg}" "${level}" >/dev/null 2>&1 || true
	fi
}

# Validates and normalises the model's verdict; prints the clean JSON or nothing.
# $2 (optional) is the context file: a code gap's `open_pr` is kept only when
# it names a pull request in its `open_pull_requests` list, else it is null;
# a code gap's `open_issue` is kept only when it names an issue in its
# `named_open_issues` list and the gap has no `open_pr` (issue #11800).
# $3 (optional) is the merge commit (40 lower-case hex, else ignored): a
# release-pending gap's `dormant_until` becomes `@stable contains <commit>`.
activation_normalise_verdict()
{
	python3 - "$1" "${2:-}" "${3:-}" <<'PY'
import json, os, re, sys
# Keep in sync with RELEASE_CONDITION_RE in scripts/operator_step_issue.py.
RELEASE_CONDITION_RE = re.compile(r"^@?stable\s+contains\b", re.I)
# Keep in sync with RELEASE_STEP_TITLE_RE in scripts/operator_step_issue.py (a test checks parity).
RELEASE_STEP_TITLE_RE = re.compile(r"^(?:promote|tag|release|publish|cut|sync|propagate|roll out)\b[^\n]{0,200}?(?:@stable|\bstable\b|ai update workflows|update[ _-]workflows|wrapper sync|consumer sync)", re.I)
# Keep in sync with HUMAN_OBJECT_TITLE_RE in scripts/operator_step_issue.py (a test checks parity).
HUMAN_OBJECT_TITLE_RE = re.compile(r"(?<![A-Za-z])(?:secrets?|tokens?|credentials?|passwords?|variables?|settings?|permissions?|accounts?|keys?)(?![A-Za-z])", re.I)
# A release condition naming another repository's commit (issue #11183). Kept
# only when the host-built cross_repo_dependencies context names that exact
# callee repository and default-branch commit; RELEASE_CONDITION_RE is unchanged.
CROSS_RELEASE_CONDITION_RE = re.compile(r"^@?stable\s+contains\s+([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)@([0-9a-f]{40})\s*$", re.I)
# Any release condition naming another repository (`<owner>/<repo>@...`). One
# whose commit is not 40 hex (for example `@null` when the callee's default_sha
# could not be read) is never this run's release, so it is a normal `code` gap.
FOREIGN_RELEASE_CONDITION_RE = re.compile(r"^@?stable\s+contains\s+[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@", re.I)
# A verifier that could not read the checkout (issue #11310). Limited to the
# infrastructure-failure phrases seen in the unverified verdicts of 2026-11/12
# (executor or namespace failures, nothing read). Generic wording such as
# "could not be verified from code" or "could not read the repository" is left
# out: a real grade can use it to describe the merged feature or a gap.
UNREADABLE_SUMMARY_RE = re.compile(r"before any file could be read|(?:could not|cannot|unable to|failed to) (?:create|start) (?:a |the )?(?:user )?namespace|(?:shell|command) executor failed", re.I)
raw = open(sys.argv[1], encoding="utf-8", errors="replace").read()
source_sha = sys.argv[3] if len(sys.argv) > 3 and re.fullmatch(r"[0-9a-f]{40}", sys.argv[3]) else ""
open_pr_numbers = set()
if len(sys.argv) > 2 and sys.argv[2]:
	try:
		context = json.load(open(sys.argv[2], encoding="utf-8"))
		open_pr_numbers = {item["number"] for item in context.get("open_pull_requests", []) if isinstance(item, dict) and type(item.get("number")) is int}
	except (OSError, ValueError, AttributeError, TypeError):
		open_pr_numbers = set()
# Open issues the merged pull request names (issue #11800); same int-only rule.
named_issue_numbers = set()
if len(sys.argv) > 2 and sys.argv[2]:
	try:
		named_context = json.load(open(sys.argv[2], encoding="utf-8"))
		named_issue_numbers = {item["number"] for item in named_context.get("named_open_issues", []) if isinstance(item, dict) and type(item.get("number")) is int}
	except (OSError, ValueError, AttributeError, TypeError):
		named_issue_numbers = set()
trusted_release_repos = {}
# Callees absent at a SHA, tag or branch pin: a release never moves that pin,
# so a `@stable contains <repo>@<sha>` condition naming one is a normal `code`
# gap (move the pin), never release-pending.
pin_bump_pairs = set()
if len(sys.argv) > 2 and sys.argv[2]:
	try:
		cross_context = json.load(open(sys.argv[2], encoding="utf-8"))
		for dependency in cross_context.get("cross_repo_dependencies", []) or []:
			callee = dependency.get("callee") if isinstance(dependency, dict) else None
			# Only a `@stable` pin waits for a release: a SHA, tag or branch pin
			# never moves when the callee's `stable` tag does, so it needs a pin bump.
			if (isinstance(callee, dict)
					and callee.get("present_at_ref") is False and callee.get("present_on_default") is True
					and isinstance(callee.get("repo"), str) and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", callee["repo"])
					and isinstance(callee.get("default_sha"), str) and re.fullmatch(r"[0-9a-f]{40}", callee["default_sha"])):
				if callee.get("ref") == "stable":
					trusted_release_repos[(callee["repo"].lower(), callee["default_sha"])] = callee["repo"]
				else:
					pin_bump_pairs.add((callee["repo"].lower(), callee["default_sha"]))
	except (OSError, ValueError, AttributeError, TypeError):
		trusted_release_repos = {}
		pin_bump_pairs = set()
match = None
for candidate in re.finditer(r"\{", raw):
	try:
		match = json.JSONDecoder().raw_decode(raw[candidate.start():])[0]
	except ValueError:
		continue
	if isinstance(match, dict) and "verdict" in match:
		break
	match = None
if not isinstance(match, dict) or match.get("verdict") not in ("LIVE", "DORMANT"):
	sys.exit(1)
def clean(value, limit):
	text = value if isinstance(value, str) else ""
	text = " ".join("".join(ch for ch in text.replace("<!--", "").replace("-->", "") if ord(ch) >= 32 and ord(ch) != 127).split())
	api_key = os.environ.get("OPENROUTER_API_KEY", "")
	if api_key:
		text = text.replace(api_key, "[redacted]")
	return text[:limit]
gaps = []
if not isinstance(match.get("gaps"), list) or len(match["gaps"]) > 20:
	sys.exit(1)
for gap in match["gaps"]:
	if not isinstance(gap, dict) or gap.get("kind") not in ("code", "operator"):
		sys.exit(1)
	dormant_until = clean(gap.get("dormant_until"), 200)
	title = clean(gap.get("title"), 200) or "Activation gap"
	# A condition-less operator gap titled as a release or consumer sync is a
	# release step too, exactly as _is_release_entry in operator_step_issue.py
	# classifies it: never when the title names a secret, token, setting or
	# similar (a `_` goes in at each camelCase boundary first), and never when
	# the gap carries its own condition.
	release_pending = bool(RELEASE_CONDITION_RE.match(dormant_until)) or (
		gap["kind"] == "operator" and not dormant_until and bool(RELEASE_STEP_TITLE_RE.match(title))
		and not HUMAN_OBJECT_TITLE_RE.search(re.sub(r"(?<=[a-z])(?=[A-Z])", "_", title)))
	# Deliberately not gated on source_sha: without a valid merge commit the
	# writer's resolve skips an entry (outcome=no_source_sha), so keeping the
	# gap as an operator step would leave a step nobody auto-ticks. Like the
	# `@stable contains` path, the gap stays release-pending (verdict only).
	cross_release = CROSS_RELEASE_CONDITION_RE.match(dormant_until) if release_pending else None
	release_repo = trusted_release_repos.get((cross_release.group(1).lower(), cross_release.group(2)), "") if cross_release else ""
	pin_bump = bool(cross_release) and not release_repo and (cross_release.group(1).lower(), cross_release.group(2)) in pin_bump_pairs
	foreign_release_unresolved = release_pending and not cross_release and bool(FOREIGN_RELEASE_CONDITION_RE.match(dormant_until))
	if foreign_release_unresolved:
		# Another repository's release without a commit this run can trust
		# (issue #11183): rewriting it to this run's commit would name the wrong
		# release, so it stays a normal `code` gap with no condition.
		pin_bump = True
	if pin_bump:
		# A callee absent at a SHA, tag or branch pin (issue #11183): only moving
		# the pin fixes it, so it is a normal `code` gap with no condition.
		release_pending = False
		dormant_until = ""
	elif release_repo:
		# A trusted callee release (issue #11183): the condition names the
		# callee repository's commit, never this run's merge commit.
		dormant_until = "@stable contains " + release_repo + "@" + cross_release.group(2)
	elif release_pending and source_sha:
		dormant_until = "@stable contains " + source_sha
	gap_open_pr = gap.get("open_pr") if gap["kind"] == "code" and not release_pending and type(gap.get("open_pr")) is int and gap.get("open_pr") in open_pr_numbers else None
	# An `open_pr` tag wins over `open_issue`: the gap is then in progress in that pull request.
	gap_open_issue = gap.get("open_issue") if gap["kind"] == "code" and not release_pending and gap_open_pr is None and type(gap.get("open_issue")) is int and gap.get("open_issue") in named_issue_numbers else None
	gaps.append({
		"kind": "code" if release_pending or pin_bump else gap["kind"],
		"title": title,
		"evidence": clean(gap.get("evidence"), 600),
		"fix": clean(gap.get("fix"), 1500),
		"dormant_until": dormant_until,
		"open_pr": gap_open_pr,
		"open_issue": gap_open_issue,
		"release_pending": release_pending,
		"rerouted": release_pending and gap["kind"] == "operator",
		"release_repo": release_repo,
	})
summary = clean(match.get("summary"), 1200)
# Unverified (issue #11310): the verifier says it could not read the checkout,
# or it returned DORMANT without one gap, which the prompt never allows as a
# grade. Such a verdict is routed to a re-run request, never posted as final.
unverified_reason = ""
if match.get("checkout_unreadable") is True:
	unverified_reason = "model_flag"
elif match["verdict"] == "DORMANT" and not match["gaps"]:
	unverified_reason = "no_gaps"
elif not match["gaps"] and UNREADABLE_SUMMARY_RE.search(summary):
	# A gap-less verdict whose summary says nothing could be read (issue
	# #11310 fix item 2). A verdict with gaps stays graded: its gaps route to
	# a fix issue or an operator step, so it is never silent, and a summary
	# that only describes this verifier's own feature in these words (a
	# self-verification) must not drop real gaps on every re-run.
	unverified_reason = "unreadable_summary"
print(json.dumps({
	"verdict": match["verdict"],
	"trigger": clean(match.get("trigger"), 300),
	"summary": summary,
	"gaps": gaps,
	"unverified": bool(unverified_reason),
	"unverified_reason": unverified_reason,
}))
PY
}

# Lists the symbolic links HEAD of $1 tracks, read from git objects on the
# host (never following a link). The read-only model sandbox leaves symlinks
# out of both its file snapshot and its synthetic git tree, so without this
# list the verifier reports a tracked link as missing.
# Prints {"tracked_symlinks": [{path, target, target_exists}], "tracked_symlinks_truncated": bool};
# on any git or parse failure prints an empty list and one ::warning:: line.
activation_tracked_symlinks_json()
{
	local activation_symlinks_out activation_symlinks_rc=0 activation_symlinks_reason
	activation_symlinks_out="$(python3 -I -B - "$1" <<'PY'
import json, posixpath, subprocess, sys
MAX_ENTRIES = 200
MAX_FIELD_BYTES = 1024
target = sys.argv[1]
try:
	listing = subprocess.run(["git", "-C", target, "ls-tree", "-r", "-z", "--full-tree", "HEAD"],
		capture_output=True, check=True, timeout=60).stdout
except Exception:
	sys.exit(2)
links = []
tracked = set()
try:
	for record in listing.split(b"\0"):
		if not record:
			continue
		meta, sep, path = record.partition(b"\t")
		mode, _otype, oid = meta.split(b" ")
		if not sep:
			raise ValueError("missing path")
		tracked.add(path)
		if mode == b"120000":
			links.append((path, oid.decode("ascii")))
except ValueError:
	sys.exit(3)
blobs = {}
if links:
	try:
		batch = subprocess.run(["git", "-C", target, "cat-file", "--batch"],
			input=b"".join(oid.encode("ascii") + b"\n" for _path, oid in links),
			capture_output=True, check=True, timeout=60).stdout
	except Exception:
		sys.exit(2)
	try:
		pos = 0
		for _path, oid in links:
			newline = batch.index(b"\n", pos)
			header = batch[pos:newline].split(b" ")
			if len(header) != 3 or header[0].decode("ascii") != oid or header[1] != b"blob":
				raise ValueError("unexpected cat-file header")
			size = int(header[2])
			blobs[oid] = batch[newline + 1:newline + 1 + size]
			pos = newline + 1 + size + 1
	except (ValueError, IndexError, UnicodeDecodeError):
		sys.exit(3)
def clean(raw):
	if len(raw) > MAX_FIELD_BYTES:
		return None
	try:
		text = raw.decode("utf-8")
	except UnicodeDecodeError:
		return None
	if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
		return None
	return text
def resolves(path, raw_target):
	# True when the target names a tracked file or directory inside the repo.
	if raw_target.startswith(b"/"):
		return False
	resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), raw_target))
	if resolved == b"." or resolved.startswith(b"../") or resolved == b"..":
		return False
	return resolved in tracked or any(name.startswith(resolved + b"/") for name in tracked)
entries = []
for path, oid in links:
	path_text, target_text = clean(path), clean(blobs.get(oid, b""))
	if path_text and target_text:
		entries.append({"path": path_text, "target": target_text,
			"target_exists": resolves(path, blobs.get(oid, b""))})
entries.sort(key=lambda entry: entry["path"])
print(json.dumps({"tracked_symlinks": entries[:MAX_ENTRIES], "tracked_symlinks_truncated": len(entries) > MAX_ENTRIES}))
PY
)" || activation_symlinks_rc=$?
	if [ "${activation_symlinks_rc}" -ne 0 ] || [ -z "${activation_symlinks_out}" ]; then
		activation_symlinks_reason="git_failed"
		[ "${activation_symlinks_rc}" -eq 3 ] && activation_symlinks_reason="parse_failed"
		echo "::warning::ACTIVATION_VERIFY tracked_symlinks unavailable reason=${activation_symlinks_reason}" >&2
		activation_symlinks_out='{"tracked_symlinks": [], "tracked_symlinks_truncated": false}'
	fi
	printf '%s\n' "${activation_symlinks_out}"
}

# Lists the repository's open pull requests for the model, so a code gap one
# of them already fixes is not filed again as an activation-fix issue.
# One REST call: the 50 most recently updated open pull requests (trusted
# same-repository ones are kept), with titles
# and head refs cut to 200 characters and bodies to 1500 (untrusted text).
# Prints {"open_pull_requests": [{number, title, head, draft, body}]}; on any
# failure prints an empty list and one ::warning:: line, so every code gap
# goes to the fix issue as before (fail open).
activation_open_prs_json()
{
	local activation_open_prs_response activation_open_prs_out="" activation_open_prs_reason="lookup_failed"
	if activation_open_prs_response="$(gh_retry gh api "repos/${REPOSITORY}/pulls?state=open&sort=updated&direction=desc&per_page=50" 2>/dev/null)"; then
		# The call succeeded: an empty result below means the response did not parse.
		activation_open_prs_reason="parse_failed"
		# Only same-repository heads from trusted authors (the trust rule used
		# for the linked issue and fix-issue lookup), so an outside or fork PR's
		# text cannot steer a gap out of the fix issue.
		activation_open_prs_out="$(printf '%s' "${activation_open_prs_response}" | jq -c --arg repo "${REPOSITORY}" '
			if type == "array" then
				{open_pull_requests: [.[] | select(type == "object" and (.number | type) == "number")
					| select((.head.repo.full_name // "") == $repo)
					| select((.user.login // "") == "github-actions[bot]" or ((.author_association // "") as $association | ["OWNER", "MEMBER", "COLLABORATOR"] | index($association) != null))
					| {number, title: ((.title // "") | tostring | .[0:200]), head: ((.head.ref // "") | tostring | .[0:200]),
						draft: (.draft == true), body: ((.body // "") | tostring | .[0:1500])}]}
			else empty end' 2>/dev/null)"
	fi
	if [ -z "${activation_open_prs_out}" ]; then
		echo "::warning::ACTIVATION_VERIFY open_pull_requests unavailable reason=${activation_open_prs_reason}" >&2
		activation_open_prs_out='{"open_pull_requests": []}'
	fi
	printf '%s\n' "${activation_open_prs_out}"
}

# Collects the issue numbers the merged pull request's title and first 6000
# body characters (the slice the model sees) name in this repository
# (issue #11800): a bare `#N` (not after a word character, `/`, `#` or `&`),
# `<owner>/<repo>#N` and `https://github.com/<owner>/<repo>/issues/N`, the last
# two only when they name REPOSITORY (case-insensitive). N is 1 to 7 digits and
# positive; PR_NUMBER and LINKED_ISSUE are left out; the list keeps the order
# of first appearance (title first) and is cut to 10. Prints a JSON array of
# ints. Makes no API call.
activation_named_issue_numbers()
{
	python3 -I -B - <<'PY'
import json, os, re
REF_RE = re.compile(
	r"https?://github\.com/(?P<url_owner>[A-Za-z0-9_.-]+)/(?P<url_repo>[A-Za-z0-9_.-]+)/issues/(?P<url_number>[0-9]{1,7})(?![0-9A-Za-z_])"
	r"|(?<![\w/.-])(?P<ref_owner>[A-Za-z0-9_.-]+)/(?P<ref_repo>[A-Za-z0-9_.-]+)#(?P<ref_number>[0-9]{1,7})(?![0-9A-Za-z_])"
	r"|(?<![\w/#&])#(?P<bare_number>[0-9]{1,7})(?![0-9A-Za-z_])")
MAX_NAMED_ISSUES = 10
repository = os.environ.get("REPOSITORY", "").lower()
excluded = {value for value in (os.environ.get("PR_NUMBER", ""), os.environ.get("LINKED_ISSUE", "")) if re.fullmatch(r"[0-9]+", value)}
text = os.environ.get("PR_TITLE", "") + "\n" + os.environ.get("PR_BODY", "")[:6000]
numbers = []
for found in REF_RE.finditer(text):
	if found.group("url_number"):
		if (found.group("url_owner") + "/" + found.group("url_repo")).lower() != repository:
			continue
		number = int(found.group("url_number"))
	elif found.group("ref_number"):
		if (found.group("ref_owner") + "/" + found.group("ref_repo")).lower() != repository:
			continue
		number = int(found.group("ref_number"))
	else:
		number = int(found.group("bare_number"))
	if number <= 0 or str(number) in excluded or number in numbers:
		continue
	numbers.append(number)
	if len(numbers) >= MAX_NAMED_ISSUES:
		break
print(json.dumps(numbers))
PY
}

# Lists the open issues the merged pull request names (issue #11800), so a code
# gap one of them already asks for is not filed again as an activation-fix issue.
# Writes {"named_open_issues": [{number, title, body}]} to $1: open issues of
# REPOSITORY by a trusted author (activation_trusted_author_jq_def), titles cut
# to 200 characters and bodies to 1500 (untrusted text), sorted by number.
# Returns 1 and writes nothing when the pull request names no candidate (no API
# call); otherwise returns 0. Any failure writes an empty list and one
# ::warning:: line, so every code gap goes to the fix issue as before (fail open).
# Logs: op=named_issues collected=<c> listed=<l> outcome=ok|none|collect_failed|lookup_failed|parse_failed.
activation_named_open_issues_json()
{
	local activation_named_out_file="$1" activation_named_numbers_json activation_named_count
	local activation_named_query activation_named_number activation_named_response="" activation_named_rc=0
	local activation_named_out="" activation_named_reason="lookup_failed" activation_named_listed=0 activation_named_collect_outcome="none"
	if ! activation_named_numbers_json="$(activation_named_issue_numbers 2>/dev/null)" \
		|| ! printf '%s' "${activation_named_numbers_json}" | jq -e 'type == "array" and all(.[]; type == "number")' >/dev/null 2>&1; then
		echo "::warning::ACTIVATION_VERIFY named_open_issues unavailable reason=collect_failed" >&2
		activation_named_numbers_json="[]"
		# Keep the structured line apart from a pull request that names no issue.
		activation_named_collect_outcome="collect_failed"
	fi
	activation_named_count="$(printf '%s' "${activation_named_numbers_json}" | jq 'length')"
	if [ "${activation_named_count}" -eq 0 ]; then
		activation_log "mode=pr item=${PR_NUMBER} op=named_issues collected=0 listed=0 outcome=${activation_named_collect_outcome}"
		return 1
	fi
	# Numbers are inlined into the query only after a digits-only check; owner
	# and name go in as GraphQL variables.
	# shellcheck disable=SC2016  # GraphQL variables, not shell expansions.
	activation_named_query='query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) {'
	while IFS= read -r activation_named_number; do
		[[ "${activation_named_number}" =~ ^[0-9]+$ ]] || continue
		activation_named_query+=" i${activation_named_number}: issueOrPullRequest(number: ${activation_named_number}) { __typename ... on Issue { number state title body authorAssociation author { __typename login } } }"
	done < <(printf '%s' "${activation_named_numbers_json}" | jq -r '.[]')
	activation_named_query+=' } }'
	if [[ "${REPOSITORY:-}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
		# CLAUDE.md §14 audit: the linked-issue read, the open-pull-request listing
		# and the activation-fix searches cannot return arbitrary issue numbers, so
		# this is one batched read of every named issue. Not wrapped in gh_retry:
		# a number that is missing makes GitHub answer with a partial-error body
		# and gh exit 1, and gh_retry would drop that body; the good aliases are
		# still used (errored aliases are null), as fetch_targets in
		# scripts/dependency_wait_resume.py does.
		activation_named_response="$(gh api graphql -f owner="${REPOSITORY%%/*}" -f name="${REPOSITORY#*/}" -f query="${activation_named_query}" 2>/dev/null)" || activation_named_rc=$?
		activation_named_out="$(printf '%s' "${activation_named_response}" | jq -c "${activation_trusted_author_jq_def}"'
			if type == "object" and (.data.repository | type) == "object" then
				{named_open_issues: ([.data.repository | to_entries[] | .value
					| select(type == "object" and .__typename == "Issue" and .state == "OPEN" and (.number | type) == "number")
					| {number, title: ((.title // "") | tostring), body: ((.body // "") | tostring),
						user: {login: (((.author.login // "") | tostring) + (if (.author.__typename // "") == "Bot" and (((.author.login // "") | tostring | endswith("[bot]")) | not) then "[bot]" else "" end))},
						author_association: ((.authorAssociation // "") | tostring)}
					| select(activation_trusted_author)
					| {number, title: .title[0:200], body: .body[0:1500]}] | sort_by(.number))}
			else empty end' 2>/dev/null)"
		if [ -z "${activation_named_out}" ] && [ "${activation_named_rc}" -eq 0 ]; then
			# The call succeeded: an empty result means the response did not parse.
			activation_named_reason="parse_failed"
		fi
	fi
	if [ -z "${activation_named_out}" ]; then
		echo "::warning::ACTIVATION_VERIFY named_open_issues unavailable reason=${activation_named_reason}" >&2
		activation_log "mode=pr item=${PR_NUMBER} op=named_issues collected=${activation_named_count} listed=0 outcome=${activation_named_reason}"
		printf '%s\n' '{"named_open_issues": []}' > "${activation_named_out_file}"
		return 0
	fi
	activation_named_listed="$(printf '%s' "${activation_named_out}" | jq '.named_open_issues | length')"
	printf '%s\n' "${activation_named_out}" > "${activation_named_out_file}"
	activation_log "mode=pr item=${PR_NUMBER} op=named_issues collected=${activation_named_count} listed=${activation_named_listed} outcome=ok"
	return 0
}

# Prints the fixed label of the updater branch family when PR_HEAD_REF names
# one and the PR's head repository is REPOSITORY itself (a fork cannot claim
# the skip); prints nothing and returns 1 otherwise. Never prints the ref.
activation_sync_branch_label()
{
	local activation_head_ref="${PR_HEAD_REF:-}"
	[ -n "${activation_head_ref}" ] || return 1
	[ -n "${PR_HEAD_REPOSITORY:-}" ] && [ "${PR_HEAD_REPOSITORY}" = "${REPOSITORY:-}" ] || return 1
	case "${activation_head_ref}" in
		auto/update-workflows-*)
			printf '%s' "auto/update-workflows-"
			;;
		ai-sync/stable)
			printf '%s' "ai-sync/stable"
			;;
		*)
			return 1
			;;
	esac
}

# True when PR_LABELS (a JSON array of names) holds ai:skip-activation-verify.
# A missing or malformed value is no label.
activation_has_skip_label()
{
	printf '%s' "${PR_LABELS:-[]}" | jq -e 'type == "array" and any(.[]; . == "ai:skip-activation-verify")' >/dev/null 2>&1
}

# Splits the JSON array of changed files in $1 by ACTIVATION_VERIFY_EXEMPT_GLOBS.
# Prints {"exempt": [...], "other": [...]}; on a parse failure prints nothing
# and returns 1 (the caller then verifies every file, as before).
activation_split_exempt_files()
{
	ACTIVATION_SPLIT_FILES_JSON="$1" python3 -I -B - <<'PY'
import fnmatch, json, os, sys
from functools import lru_cache
from pathlib import PurePosixPath
raw = os.environ.get("ACTIVATION_VERIFY_EXEMPT_GLOBS", "") or "docs/plans/**,docs/deploy-activation/**"
patterns = [item.strip().lstrip("/") for item in raw.split(",") if item.strip().lstrip("/")]
if not patterns:
	# A set value such as "," names no pattern: nothing is exempt, so every file is verified.
	print("::warning::ACTIVATION_VERIFY_EXEMPT_GLOBS names no pattern; verifying every changed file.", file=sys.stderr)
def matches(path, pattern):
	path_parts = PurePosixPath(path).parts
	pattern_parts = PurePosixPath(pattern).parts
	@lru_cache(maxsize=None)
	def match(path_idx, pattern_idx):
		while pattern_idx < len(pattern_parts):
			part = pattern_parts[pattern_idx]
			if part == "**":
				if pattern_idx + 1 == len(pattern_parts):
					return path_idx < len(path_parts)
				return any(match(next_idx, pattern_idx + 1) for next_idx in range(path_idx, len(path_parts) + 1))
			if path_idx >= len(path_parts) or not fnmatch.fnmatchcase(path_parts[path_idx], part):
				return False
			path_idx += 1
			pattern_idx += 1
		return path_idx == len(path_parts)
	return match(0, 0)
try:
	files = json.loads(os.environ["ACTIVATION_SPLIT_FILES_JSON"])
	if not isinstance(files, list) or not all(isinstance(name, str) for name in files):
		raise ValueError
except (KeyError, ValueError):
	sys.exit(1)
exempt = [name for name in files if any(matches(name, pattern) for pattern in patterns)]
other = [name for name in files if name not in exempt]
print(json.dumps({"exempt": exempt, "other": other}))
PY
}

# The author trust rule shared by the fix-issue and verdict-comment lookups:
# the workflow bot, or an OWNER, MEMBER or COLLABORATOR. Prepended to a jq
# program, so the predicate is defined once.
# shellcheck disable=SC2016  # jq program text, not a shell expansion.
activation_trusted_author_jq_def='def activation_trusted_author: (.user.login // "") == "github-actions[bot]" or ((.author_association // "") as $association | ["OWNER", "MEMBER", "COLLABORATOR"] | index($association) != null); '

# Searches for this run's activation-fix issue (marker on the first body line,
# trusted author, not a pull request). Prints nothing.
# Returns 0 when found, 1 when not found, 2 when the lookup failed or the
# response is malformed.
activation_lookup_fix_issue()
{
	local activation_fix_lookup_key="$1" activation_fix_search_response
	if ! activation_fix_search_response="$(gh_retry gh api "search/issues?q=repo%3A${REPOSITORY}%20in%3Abody%20%22ai%3Aactivation-fix%3Av1%20source%3D${activation_fix_lookup_key}%22&per_page=100" 2>/dev/null)" \
		|| ! printf '%s' "${activation_fix_search_response}" | jq -e \
		'(.items | type) == "array" and (.total_count | type) == "number" and .total_count <= 100' >/dev/null 2>&1; then
		return 2
	fi
	if printf '%s' "${activation_fix_search_response}" | jq -e --arg marker "<!-- ai:activation-fix:v1 source=${activation_fix_lookup_key} -->" \
		"${activation_trusted_author_jq_def}"'[.items[] | select(.pull_request == null) | select(activation_trusted_author) | select((.body // "") | split("\n")[0] | rtrimstr("\r") == $marker)] | length > 0' >/dev/null 2>&1; then
		return 0
	fi
	return 1
}

# Looks for a trusted comment on issue $1 whose last non-blank line is exactly
# the marker $2. Prints nothing.
# Returns 0 when found, 1 when not found, 2 when the listing failed or is
# malformed (the caller then must not retry the POST: fail closed against
# duplicates).
activation_find_posted_verdict_comment()
{
	local activation_verdict_comment_target="$1" activation_verdict_comment_marker="$2" activation_verdict_comment_listing
	# CLAUDE.md §14 audit: this read runs only after a failed verdict POST.
	# None of the existing calls (linked-issue read, PR files, open pull
	# requests, fix-issue search) returns the target issue's comments.
	if ! activation_verdict_comment_listing="$(gh_retry gh api --paginate --slurp "repos/${REPOSITORY}/issues/${activation_verdict_comment_target}/comments?per_page=100" 2>/dev/null)" \
		|| ! printf '%s' "${activation_verdict_comment_listing}" | jq -e 'type == "array" and all(.[]; type == "array")' >/dev/null 2>&1; then
		return 2
	fi
	if printf '%s' "${activation_verdict_comment_listing}" | jq -e --arg marker "${activation_verdict_comment_marker}" \
		"${activation_trusted_author_jq_def}"'[.[][] | select(type == "object") | select(activation_trusted_author) | select((.body | type) == "string")
			| select(.body | gsub("\r"; "") | sub("[[:space:]]+$"; "") | split("\n") | last == $marker)] | length > 0' >/dev/null 2>&1; then
		return 0
	fi
	return 1
}

# Gap dedup (issue #10640): one open activation-fix issue per unresolved gap,
# not one per merged PR. One Python helper owns the gap-key function, so its
# three modes cannot drift apart:
#   annotate <verdict_file>                 adds gap_keys (list) and gap_key
#                                           (the title key) to every gap, in place.
#   listing <search_response_file>          prints {"status": "ok"|"parse_failed"|"truncated",
#                                           "issues": [{number, source, keys, titles}]}
#                                           for the open, trusted activation-fix issues.
#   split <verdict_file> <listing_file> <key>
#                                           prints {"same_source_open": n|null,
#                                           "held": [{index, issue, title}], "new": [index...],
#                                           "holders": [{issue, titles}]} over the gaps a fix
#                                           issue would carry (code, no open_pr, no open_issue,
#                                           not release-pending).
# A gap key is `t` + sha12 of the lower-cased, whitespace-collapsed title, plus
# `p` + sha12 of each `*_OPERATOR_STEP` placeholder in the title, evidence or
# fix (at most 3), plus, only when no placeholder is named, `r` + sha12 of each
# lower-cased runbook path (at most 3). A gap is held when any title or
# placeholder key matches an open issue's key (runbook keys are recorded but
# never hold a gap on their own); its holder is the lowest-numbered such issue.
activation_gap_dedup_helper()
{
	python3 -I -B - "$@" <<'PY'
import hashlib, json, re, sys
TRUSTED_ASSOCIATIONS = ("OWNER", "MEMBER", "COLLABORATOR")
FIX_MARKER_RE = re.compile(r"^<!-- ai:activation-fix:v1 source=((?:pr|project)-[0-9]+) -->$")
KEYS_MARKER_RE = re.compile(r"^<!-- ai:activation-gaps:v1 keys=([tpr][0-9a-f]{12}(?:,[tpr][0-9a-f]{12}){0,199}) -->$")
PLACEHOLDER_RE = re.compile(r"\b[A-Z][A-Z0-9_]*_OPERATOR_STEP\b")
RUNBOOK_RE = re.compile(r"[\w./-]*runbook[\w./-]*\.md", re.I)
ENTRY_TITLE_RE = re.compile(r"^- \*\*(.+)\*\*$")
MAX_ENTRIES = 20
MAX_TITLE_CHARS = 200
def sha12(text):
	return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
def gap_keys(title, evidence, fix):
	title = title if isinstance(title, str) else ""
	keys = ["t" + sha12(" ".join(title.lower().split()))]
	text = "\n".join(value for value in (title, evidence, fix) if isinstance(value, str))
	placeholders = []
	for found in PLACEHOLDER_RE.findall(text):
		if found not in placeholders and len(placeholders) < 3:
			placeholders.append(found)
	keys += ["p" + sha12(found) for found in placeholders]
	if not placeholders:
		runbooks = []
		for found in RUNBOOK_RE.findall(text):
			found = found.lower()
			if found not in runbooks and len(runbooks) < 3:
				runbooks.append(found)
		keys += ["r" + sha12(found) for found in runbooks]
	return keys
def trusted(item):
	user = item.get("user") if isinstance(item.get("user"), dict) else {}
	return user.get("login") == "github-actions[bot]" or item.get("author_association") in TRUSTED_ASSOCIATIONS
def body_entries(lines):
	# Rebuilds (title, evidence, fix) from the fix-issue body's own entries, so
	# an issue written before the keys marker existed still holds its gaps.
	entries = []
	for line in lines:
		title_match = ENTRY_TITLE_RE.match(line)
		if title_match:
			if len(entries) >= MAX_ENTRIES:
				break
			entries.append([title_match.group(1), "", ""])
		elif entries and line.startswith("  Evidence: "):
			entries[-1][1] = line[len("  Evidence: "):]
		elif entries and line.startswith("  Fix: "):
			entries[-1][2] = line[len("  Fix: "):]
	return entries
mode = sys.argv[1] if len(sys.argv) > 1 else ""
if mode == "annotate":
	verdict = json.load(open(sys.argv[2], encoding="utf-8"))
	for gap in verdict["gaps"]:
		gap["gap_keys"] = gap_keys(gap.get("title"), gap.get("evidence"), gap.get("fix"))
		gap["gap_key"] = gap["gap_keys"][0]
	with open(sys.argv[2], "w", encoding="utf-8") as handle:
		json.dump(verdict, handle)
elif mode == "listing":
	try:
		response = json.load(open(sys.argv[2], encoding="utf-8"))
		if not isinstance(response, dict) or not isinstance(response.get("items"), list) \
			or type(response.get("total_count")) is not int:
			raise ValueError
	except (OSError, ValueError):
		print(json.dumps({"status": "parse_failed", "issues": []}))
		sys.exit(0)
	if response["total_count"] > 100 or response.get("incomplete_results") is True:
		# A partial search page could leave out a holder, so a held gap would
		# look new: treat it as truncated and keep the per-source path.
		print(json.dumps({"status": "truncated", "issues": []}))
		sys.exit(0)
	issues = {}
	for item in response["items"]:
		if not isinstance(item, dict) or item.get("pull_request") is not None or item.get("state") != "open" or not trusted(item):
			continue
		number = item.get("number")
		body = item.get("body")
		if type(number) is not int or number <= 0 or not isinstance(body, str):
			continue
		lines = body.replace("\r", "").split("\n")
		source_match = FIX_MARKER_RE.match(lines[0])
		if not source_match:
			continue
		keys = []
		if len(lines) > 1:
			keys_match = KEYS_MARKER_RE.match(lines[1])
			if keys_match:
				keys = keys_match.group(1).split(",")
		titles = []
		for title, evidence, fix in body_entries(lines[1:]):
			titles.append(title[:MAX_TITLE_CHARS])
			for gap_key in gap_keys(title, evidence, fix):
				if gap_key not in keys:
					keys.append(gap_key)
		issues[number] = {"number": number, "source": source_match.group(1), "keys": keys, "titles": titles}
	# Split mode reads every listed issue (a dropped holder would make its gap
	# look new); the 50-issue cap applies only to the model context
	# (`.issues[:50]` in activation_main).
	listed = [issues[number] for number in sorted(issues)]
	print(json.dumps({"status": "ok", "issues": listed}))
elif mode == "split":
	verdict = json.load(open(sys.argv[2], encoding="utf-8"))
	listing = json.load(open(sys.argv[3], encoding="utf-8"))
	source_key = sys.argv[4]
	if listing.get("status") != "ok":
		sys.exit(1)
	same_source = [issue["number"] for issue in listing["issues"] if issue.get("source") == source_key]
	key_holder = {}
	for issue in sorted(listing["issues"], key=lambda listed_issue: listed_issue["number"]):
		for listed_key in issue.get("keys", []):
			key_holder.setdefault(listed_key, issue["number"])
	held, new, holders = [], [], {}
	for index, gap in enumerate(verdict["gaps"]):
		if gap.get("kind") != "code" or gap.get("open_pr") is not None or gap.get("open_issue") is not None or gap.get("release_pending"):
			continue
		# A bare runbook-path key (`r`) never holds a gap on its own: unrelated
		# gaps often cite the same runbook, and a false hold would leave the
		# second gap in no fix issue. Only title (`t`) and placeholder (`p`) keys hold.
		matches = [key_holder[gap_key] for gap_key in gap.get("gap_keys", []) if gap_key in key_holder and not gap_key.startswith("r")]
		if matches:
			holder = min(matches)
			held.append({"index": index, "issue": holder, "title": gap.get("title", "")})
			holders.setdefault(holder, []).append(gap.get("title", ""))
		else:
			new.append(index)
	print(json.dumps({
		"same_source_open": min(same_source) if same_source else None,
		"held": held,
		"new": new,
		"holders": [{"issue": holder, "titles": holders[holder]} for holder in sorted(holders)],
	}))
else:
	sys.exit(2)
PY
}

# Lists the open activation-fix issues and the gaps they hold (issue #10640).
# One search call per run. CLAUDE.md §14 audit: no existing call (linked-issue
# read, PR files, open pull requests, per-source fix-issue search) returns the
# other open fix issues; the per-source search is keyed by this run's source.
# The `is:open` filter keeps the `total_count <= 100` completeness guard
# meaningful in a repository with many closed fix issues.
# Prints the `listing` JSON; on any failure prints {"status": "<reason>",
# "issues": []} and one ::warning:: line, and the caller keeps today's
# per-source behaviour (fail open).
activation_open_fix_issues_json()
{
	local activation_gap_search_response activation_gap_search_file activation_gap_listing_out
	activation_gap_search_file="${RUNTIME_DIR}/activation_open_fix_search.json"
	if ! activation_gap_search_response="$(gh_retry gh api "search/issues?q=repo%3A${REPOSITORY}%20is%3Aissue%20is%3Aopen%20in%3Abody%20%22ai%3Aactivation-fix%3Av1%22&per_page=100" 2>/dev/null)"; then
		activation_gap_listing_out='{"status": "lookup_failed", "issues": []}'
	else
		printf '%s' "${activation_gap_search_response}" > "${activation_gap_search_file}"
		activation_gap_listing_out="$(activation_gap_dedup_helper listing "${activation_gap_search_file}" 2>/dev/null)"
		printf '%s' "${activation_gap_listing_out}" | jq -e '(.status | type) == "string" and (.issues | type) == "array"' >/dev/null 2>&1 \
			|| activation_gap_listing_out='{"status": "parse_failed", "issues": []}'
	fi
	if ! printf '%s' "${activation_gap_listing_out}" | jq -e '.status == "ok"' >/dev/null 2>&1; then
		echo "::warning::ACTIVATION_VERIFY open_activation_fix_gaps unavailable reason=$(printf '%s' "${activation_gap_listing_out}" | jq -r '.status')" >&2
	fi
	printf '%s\n' "${activation_gap_listing_out}"
}

# Codex stderr lines that mean its own sandbox could not start (issue #11310):
# on GitHub-hosted Ubuntu 24.04 runners AppArmor restricts unprivileged user
# namespaces, so codex's read-only sandbox fails inside the isolated container
# and every shell read fails with it.
ACTIVATION_SANDBOX_ERROR_RE='(unshare|namespace)[^[:cntrl:]]{0,80}(fail|denied|not permitted|could not|unable)|(fail|could not|unable to|cannot)[^[:cntrl:]]{0,40}(create|unshare)[^[:cntrl:]]{0,40}namespace|bwrap:|landlock[^[:cntrl:]]{0,80}(fail|could not|not supported|unavailable|denied)|sandbox[^[:cntrl:]]{0,80}(could not|failed|unavailable|denied)'

# True when the codex stderr file $1 shows a sandbox start failure. Prints nothing.
activation_sandbox_error_seen()
{
	[ -s "${1:-}" ] || return 1
	grep -Eiq -- "${ACTIVATION_SANDBOX_ERROR_RE}" "$1" 2>/dev/null
}

# Posts comment $2 on issue $1. When the POST fails it may still have landed,
# so a body ending in an activation marker for source $3 is looked up once on
# the issue and retried once only when no trusted comment ends in that marker;
# when the listing fails it is not retried (fail closed against a duplicate).
# $4 and $5 are the mode and item for the log. Returns 0 when posted.
# Optional $6 (issue #12564): a file that receives the numeric id of the comment
# a successful POST created; it is left empty when the comment was only found by
# listing or the response has no numeric id. Without $6 the POST output is
# discarded as before.
activation_post_comment_reconciled()
{
	local activation_post_target="$1" activation_post_body="$2" activation_post_key="$3" activation_post_mode="$4" activation_post_item="$5"
	local activation_post_id_file="${6:-}"
	local activation_post_marker activation_post_recheck_rc
	if activation_post_comment_once "${activation_post_target}" "${activation_post_body}" "${activation_post_id_file}"; then
		return 0
	fi
	activation_post_marker="${activation_post_body##*$'\n'}"
	activation_post_recheck_rc=2
	case "${activation_post_marker}" in
		"<!-- ai:activation:v1 "*" source=${activation_post_key} -->")
			activation_post_recheck_rc=0
			activation_find_posted_verdict_comment "${activation_post_target}" "${activation_post_marker}" || activation_post_recheck_rc=$?
			;;
	esac
	case "${activation_post_recheck_rc}" in
		0)
			activation_log "mode=${activation_post_mode} item=${activation_post_item} outcome=verdict_comment_reconciled"
			return 0
			;;
		1)
			activation_log "mode=${activation_post_mode} item=${activation_post_item} op=verdict_comment_retry"
			if activation_post_comment_once "${activation_post_target}" "${activation_post_body}" "${activation_post_id_file}"; then
				return 0
			fi
			;;
		*)
			activation_log "mode=${activation_post_mode} item=${activation_post_item} op=verdict_comment_recheck outcome=lookup_failed"
			;;
	esac
	return 1
}

# One comment POST for activation_post_comment_reconciled (issue #12564).
# Args: target issue, body, [id file]. With an id file, the created comment's
# numeric id is written to it (empty when the response has none); without one,
# the output is discarded as before. Returns the POST's status.
activation_post_comment_once()
{
	local activation_post_once_target="$1" activation_post_once_body="$2" activation_post_once_id_file="${3:-}"
	local activation_post_once_response
	if [ -z "${activation_post_once_id_file}" ]; then
		gh api "repos/${REPOSITORY}/issues/${activation_post_once_target}/comments" -f body="${activation_post_once_body}" >/dev/null 2>&1
		return $?
	fi
	activation_post_once_response="$(gh api "repos/${REPOSITORY}/issues/${activation_post_once_target}/comments" -f body="${activation_post_once_body}" 2>/dev/null)" || return 1
	printf '%s' "${activation_post_once_response}" | jq -r 'if (.id | type) == "number" then .id else empty end' > "${activation_post_once_id_file}" 2>/dev/null \
		|| : > "${activation_post_once_id_file}"
	return 0
}

# One codex retry without codex's own sandbox (issue #11310), run after a first
# pass that was unverified, or invalid with a sandbox error in its stderr.
# The command is the isolated codex command of activation_main with only
# `--sandbox read-only` changed to `--sandbox danger-full-access`: the
# codex_isolated_exec.sh read-only container (no network, read-only root and
# work mount, no capabilities, no credentials, model calls through the host
# broker) stays the sandbox, as in orchestrate.yml and workflow-log-analysis.yml.
# Never through claude_run_selected: the retry is for the codex sandbox path.
# Both passes together get at most 4/3 of ACTIVATION_VERIFY_TIMEOUT_SECS
# (default 1500 s: 2000 s, inside the 40-minute activation-verify job), timed
# from activation_verify_pass_start (set by activation_main before the first
# pass), so a runner cancel cannot land in the retry and skip the unverified
# route. With under 120 s left the retry does not run.
# Args: prompt file, retry output file, model, reasoning. Returns 1 when it did
# not run (mock mode without MOCK_ACTIVATION_VERIFY_RETRY_JSON, or too little
# time left).
activation_codex_unsandboxed_retry()
{
	local activation_retry_prompt="$1" activation_retry_output="$2" model="$3" reasoning="$4"
	local activation_retry_pass_secs="${ACTIVATION_VERIFY_TIMEOUT_SECS:-1500}" activation_retry_budget_secs
	: > "${activation_retry_output}"
	if [ -n "${MOCK_ACTIVATION_VERIFY_JSON:-}" ]; then
		[ -n "${MOCK_ACTIVATION_VERIFY_RETRY_JSON:-}" ] || return 1
		printf '%s\n' "${MOCK_ACTIVATION_VERIFY_RETRY_JSON}" > "${activation_retry_output}"
		return 0
	fi
	[[ "${activation_retry_pass_secs}" =~ ^[0-9]+$ ]] || activation_retry_pass_secs=1500
	activation_retry_budget_secs=$(( activation_retry_pass_secs * 4 / 3 - ( $(date +%s) - ${activation_verify_pass_start:-$(date +%s)} ) ))
	[ "${activation_retry_budget_secs}" -gt "${activation_retry_pass_secs}" ] && activation_retry_budget_secs="${activation_retry_pass_secs}"
	[ "${activation_retry_budget_secs}" -ge 120 ] || return 1
	(cd "${TARGET_DIR}" && env -u GH_TOKEN -u GITHUB_TOKEN -u TG_BOT_SECRET timeout "${activation_retry_budget_secs}" \
		bash "${SUPPORT_DIR}/scripts/codex_isolated_exec.sh" run --mode read-only --workdir "${TARGET_DIR}" --reasoning "${reasoning}" -- \
		--ask-for-approval never -c model_verbosity=low exec \
		--skip-git-repo-check --model "${model}" --sandbox danger-full-access < "${activation_retry_prompt}" > "${activation_retry_output}" 2>"${RUNTIME_DIR}/activation_codex_retry.err") || true
	return 0
}

# Routes an unverified run (issue #11310): no final verdict, no fix issue, no
# gap-dedup notes. Records the operator-step entry activation-unverified-<key>
# (no --source-sha, so the promote cycle never auto-ticks it), posts an
# `## Activation: UNVERIFIED` comment ending in the existing `partial=true`
# marker (the poller already retries a project-mode partial), and always sends
# one WARNING. Args: mode, item, key, item label, target issue, model verdict,
# reason, sandbox state, summary (cleaned model text).
activation_route_unverified()
{
	local activation_unv_mode="$1" activation_unv_item="$2" activation_unv_key="$3" activation_unv_label="$4" activation_unv_target="$5"
	local activation_unv_model_verdict="$6" activation_unv_reason="$7" activation_unv_sandbox="$8" activation_unv_summary="$9"
	local activation_unv_entry_key="activation-unverified-${activation_unv_key}" activation_unv_steps activation_unv_rc=0
	local activation_unv_entry_text activation_unv_comment_text activation_unv_body
	activation_unv_steps="${RUNTIME_DIR}/activation_unverified_steps.json"
	jq -n --arg title "Re-run activation verification for ${activation_unv_label}" --arg source_label "${activation_unv_label}" --arg summary "${activation_unv_summary}" '
		[{title: $title,
			instructions: ("The activation verifier could not read the merged code of " + $source_label + ", so there is no verdict. "
				+ "Re-run the `activation-verify` job of the merge'"'"'s \"AI Issue PR Status\" run (for a project, the poller'"'"'s completion retry), or grade it with `/verify-activation`."
				+ (if $summary != "" then "\nReported: " + $summary else "" end)),
			dormant_until: ""}]' > "${activation_unv_steps}"
	PYTHONDONTWRITEBYTECODE=1 python3 "${SUPPORT_DIR}/scripts/operator_step_issue.py" upsert --repo "${REPOSITORY}" --key "${activation_unv_entry_key}" \
		--source "Activation of ${activation_unv_label}" --steps-file "${activation_unv_steps}" >"${RUNTIME_DIR}/operator_step_issue.log" 2>&1 \
		|| activation_unv_rc=$?
	case "${activation_unv_rc}" in
		0)
			activation_unv_entry_text="operator-step entry ${activation_unv_entry_key} written"
			activation_log "mode=${activation_unv_mode} item=${activation_unv_item} op=operator_issue key=${activation_unv_entry_key} outcome=written"
			;;
		3)
			activation_unv_entry_text="operator-step entry ${activation_unv_entry_key} posted, but the ai:operator-step issue could not be confirmed open"
			echo "::warning::The ai:operator-step entry ${activation_unv_entry_key} was posted, but the tracker could not be confirmed open: $(tr '\r\n' '  ' < "${RUNTIME_DIR}/operator_step_issue.log" | cut -c1-300)"
			activation_log "mode=${activation_unv_mode} item=${activation_unv_item} op=operator_issue key=${activation_unv_entry_key} outcome=warn reason=tracker_recheck_failed"
			;;
		*)
			activation_unv_entry_text="operator-step entry ${activation_unv_entry_key} could not be written"
			echo "::warning::Could not update the ai:operator-step issue for ${activation_unv_entry_key}: $(tr '\r\n' '  ' < "${RUNTIME_DIR}/operator_step_issue.log" | cut -c1-300)"
			activation_log "mode=${activation_unv_mode} item=${activation_unv_item} op=operator_issue key=${activation_unv_entry_key} outcome=failed"
			;;
	esac
	# Model text appears only after the fixed `Reported: ` prefix, and the last
	# line is fixed text, so the summary can neither start a command line nor
	# forge a marker.
	activation_unv_body="$(jq -rn --arg key "${activation_unv_key}" --arg source_label "${activation_unv_label}" --arg entry_key "${activation_unv_entry_key}" --arg summary "${activation_unv_summary}" '
		"## Activation: UNVERIFIED\n\nThe activation verifier could not read the merged code of " + $source_label
		+ ", so there is no verdict. Operator-step entry `" + $entry_key + "` asks for a re-run; a re-run that grades the merge ticks it.\n\n"
		+ (if $summary != "" then "Reported: " + $summary + "\n\n" else "" end)
		+ "<!-- ai:activation:v1 partial=true source=" + $key + " -->"')"
	if activation_post_comment_reconciled "${activation_unv_target}" "${activation_unv_body}" "${activation_unv_key}" "${activation_unv_mode}" "${activation_unv_item}"; then
		activation_unv_comment_text="comment posted on #${activation_unv_target}"
	else
		activation_unv_comment_text="comment could not be posted on #${activation_unv_target}"
		echo "::warning::Could not post the activation UNVERIFIED comment on #${activation_unv_target}."
		activation_log "mode=${activation_unv_mode} item=${activation_unv_item} outcome=skip reason=verdict_comment_failed comment=unverified"
	fi
	_activation_tg_send "Activation UNVERIFIED: ${REPOSITORY} ${activation_unv_label}: the verifier could not read the merged code; ${activation_unv_entry_text}; ${activation_unv_comment_text}. Re-run activation verification." "WARNING"
	activation_log "mode=${activation_unv_mode} item=${activation_unv_item} verdict=UNVERIFIED model_verdict=${activation_unv_model_verdict} code_gaps=0 operator_gaps=0 outcome=unverified reason=${activation_unv_reason} sandbox=${activation_unv_sandbox}"
	return 0
}

# After a final verdict is posted on a run that can be a re-grade (PR mode with
# GITHUB_RUN_ATTEMPT above 1, or project mode), ticks the operator-step entry
# activation-unverified-<key> an earlier unverified run wrote (issue #11310).
# Only on re-grades: every first-attempt merge would otherwise pay the
# writer's three reads (CLAUDE.md §14). Fails open with a ::warning::.
# Args: mode, item, key, source commit.
activation_tick_unverified_entry()
{
	local activation_tick_mode="$1" activation_tick_item="$2" activation_tick_key="$3" activation_tick_sha="$4"
	local activation_tick_attempt="${GITHUB_RUN_ATTEMPT:-1}" activation_tick_rc=0 activation_tick_outcome
	if [ "${activation_tick_mode}" = "pr" ]; then
		[[ "${activation_tick_attempt}" =~ ^[0-9]+$ ]] && [ "${activation_tick_attempt}" -gt 1 ] || return 0
	fi
	if ! [[ "${activation_tick_sha}" =~ ^[0-9a-f]{40}$ ]]; then
		activation_log "mode=${activation_tick_mode} item=${activation_tick_item} op=unverified_tick outcome=skip reason=no_source_sha"
		return 0
	fi
	PYTHONDONTWRITEBYTECODE=1 python3 "${SUPPORT_DIR}/scripts/operator_step_issue.py" "done" --repo "${REPOSITORY}" \
		--key "activation-unverified-${activation_tick_key}" --head "${activation_tick_sha}" --reason regraded \
		>"${RUNTIME_DIR}/operator_step_done.log" 2>&1 || activation_tick_rc=$?
	activation_tick_outcome="$(sed -n 's/^OPERATOR_STEP_DONE .* outcome=\([a-z_]*\) .*/\1/p' "${RUNTIME_DIR}/operator_step_done.log" 2>/dev/null | tail -n 1)"
	if [ "${activation_tick_rc}" -ne 0 ] || [ -z "${activation_tick_outcome}" ]; then
		echo "::warning::Could not tick the ai:operator-step entry activation-unverified-${activation_tick_key}: $(tr '\r\n' '  ' < "${RUNTIME_DIR}/operator_step_done.log" | cut -c1-300)"
		activation_tick_outcome="failed"
	fi
	activation_log "mode=${activation_tick_mode} item=${activation_tick_item} op=unverified_tick outcome=${activation_tick_outcome}"
	return 0
}

# Issue #11312: a merge that needs grading ended without a posted verdict.
# Writes the ai:operator-step entry activation-unverified-<key> asking for a
# re-run (no --source-sha, so the promote cycle never ticks it; a graded re-run
# ticks it through activation_tick_unverified_entry) and, unless $6 is
# `no_tg` (the path already sent a WARNING), one Telegram WARNING. $5 is always
# a fixed script token, never model text. Never fails the run.
# Args: mode, item, key (pr-<n>|project-<n>), item label, reason, [no_tg].
activation_record_no_verdict()
{
	local activation_nv_mode="$1" activation_nv_item="$2" activation_nv_key="$3" activation_nv_label="$4" activation_nv_reason="$5" activation_nv_tg="${6:-}"
	local activation_nv_entry_key activation_nv_steps activation_nv_rc=0 activation_nv_outcome activation_nv_tail
	# This merge now has its no-verdict record: disarm the exit guard.
	activation_nv_guard_key=""
	if ! [[ "${activation_nv_key}" =~ ^(pr|project)-[0-9]+$ ]]; then
		activation_log "mode=${activation_nv_mode} item=${activation_nv_item} op=unverified_entry outcome=skip reason=invalid_key"
		return 0
	fi
	[[ "${activation_nv_reason}" =~ ^[a-z_]{1,40}$ ]] || activation_nv_reason="unknown"
	activation_nv_entry_key="activation-unverified-${activation_nv_key}"
	activation_nv_steps="${RUNTIME_DIR}/activation_no_verdict_steps.json"
	if ! jq -n --arg source_label "${activation_nv_label}" --arg repo "${REPOSITORY}" --arg reason "${activation_nv_reason}" '
		[{title: ("Re-run activation verification for " + $source_label),
			instructions: ("Activation verification of " + $source_label + " in " + $repo + " ended without a verdict (reason: " + $reason + "). "
				+ "Re-run the activation-verify job of the merge'"'"'s AI Issue PR Status run (for a project, the poller'"'"'s completion run), or grade the merge by hand, then tick this step."),
			dormant_until: ""}]' > "${activation_nv_steps}" 2>/dev/null; then
		activation_nv_rc=1
		echo "could not write the steps file" > "${RUNTIME_DIR}/operator_step_issue.log"
	else
		PYTHONDONTWRITEBYTECODE=1 python3 "${SUPPORT_DIR}/scripts/operator_step_issue.py" upsert --repo "${REPOSITORY}" --key "${activation_nv_entry_key}" \
			--source "Activation of ${activation_nv_label}" --steps-file "${activation_nv_steps}" >"${RUNTIME_DIR}/operator_step_issue.log" 2>&1 \
			|| activation_nv_rc=$?
	fi
	case "${activation_nv_rc}" in
		0)
			activation_nv_outcome="recorded"
			activation_nv_tail="an ai:operator-step entry asks to re-run it"
			;;
		3)
			activation_nv_outcome="unconfirmed"
			activation_nv_tail="an ai:operator-step entry asks to re-run it, but the ai:operator-step issue could not be confirmed open"
			echo "::warning::The ai:operator-step entry ${activation_nv_entry_key} was posted, but the tracker could not be confirmed open: $(tr '\r\n' '  ' < "${RUNTIME_DIR}/operator_step_issue.log" | cut -c1-300)"
			;;
		*)
			activation_nv_outcome="failed"
			activation_nv_tail="the ai:operator-step entry could not be written either"
			echo "::warning::Could not update the ai:operator-step issue for ${activation_nv_entry_key}: $(tr '\r\n' '  ' < "${RUNTIME_DIR}/operator_step_issue.log" | cut -c1-300)"
			;;
	esac
	activation_log "mode=${activation_nv_mode} item=${activation_nv_item} op=unverified_entry key=${activation_nv_entry_key} outcome=${activation_nv_outcome} reason=${activation_nv_reason}"
	if [ "${activation_nv_tg}" != "no_tg" ]; then
		_activation_tg_send "Activation unverified: ${REPOSITORY} ${activation_nv_label} ended without a verdict (reason=${activation_nv_reason}); ${activation_nv_tail}." "WARNING"
	fi
	return 0
}

# Issue #12564: the merge of a trusted activation fix was graded DORMANT with
# untracked code gaps, which open no fix issue (no loop, issue #11312). Writes
# the ai:operator-step entry fix-gaps-<key> with one step asking a person to
# open a fix issue or accept the gaps; its instructions list the gap titles
# (the activation_issue_gaps selector) and link the verdict comment. No
# --source-sha, so the promote cycle never ticks it. Single attempt; never
# fails the run.
# Args: mode, item, key (pr-<n>|project-<n>), item label, verdict file, verdict link.
activation_record_fix_merge_gaps()
{
	local activation_fg_mode="$1" activation_fg_item="$2" activation_fg_key="$3" activation_fg_label="$4" activation_fg_verdict="$5" activation_fg_link="$6"
	local activation_fg_entry_key activation_fg_steps activation_fg_rc=0 activation_fg_count
	if ! [[ "${activation_fg_key}" =~ ^(pr|project)-[0-9]+$ ]]; then
		activation_log "mode=${activation_fg_mode} item=${activation_fg_item} op=fix_merge_code_gaps outcome=entry_failed reason=invalid_key"
		return 0
	fi
	activation_fg_entry_key="fix-gaps-${activation_fg_key}"
	activation_fg_steps="${RUNTIME_DIR}/activation_fix_gaps_steps.json"
	activation_fg_count="$(jq '[.gaps[] | select(.kind == "code" and .open_pr == null and .open_issue == null and (.release_pending | not))] | length' "${activation_fg_verdict}" 2>/dev/null)"
	[[ "${activation_fg_count}" =~ ^[0-9]+$ ]] || activation_fg_count=0
	# Gap titles are normalised model text; they appear only after the fixed
	# lead-in, and the writer strips comment markers, so they cannot forge one.
	# The writer cuts instructions at 2,000 characters (MAX_FIELD in
	# operator_step_issue.py) and a verdict may hold 20 titles of 200 characters,
	# so the verdict link and the closing sentence come before the title list,
	# and the joined titles are capped at 1,400 characters (a longer list is cut
	# at 1,340 and ends with a notice that it was shortened); the verdict comment
	# keeps the full list.
	if ! jq --arg source_label "${activation_fg_label}" --arg repo "${REPOSITORY}" --arg link "${activation_fg_link}" '
		[.gaps[] | select(.kind == "code" and .open_pr == null and .open_issue == null and (.release_pending | not)) | .title] as $titles
		| [{title: ("Decide on the code gaps left after activation-fix merge " + $source_label + ": open a fix issue, or accept them"),
			instructions: ("Activation verification of " + $source_label + " in " + $repo + " graded DORMANT. "
				+ "A merge that closes an activation-fix issue opens no new fix issue, so the code gaps below are tracked only here.\n"
				+ "Verdict: " + $link
				+ "\nOpen an activation-fix issue for the gaps that need code, or accept them, then tick this step.\n"
				+ "Code gaps:\n"
				+ (($titles | map("- " + .) | join("\n"))
					| if length > 1400 then .[0:1340] + "\n(list shortened; the verdict above lists every gap)" else . end)),
			dormant_until: ""}]' "${activation_fg_verdict}" > "${activation_fg_steps}" 2>/dev/null; then
		activation_fg_rc=1
		echo "could not write the steps file" > "${RUNTIME_DIR}/operator_step_issue.log"
	else
		PYTHONDONTWRITEBYTECODE=1 python3 "${SUPPORT_DIR}/scripts/operator_step_issue.py" upsert --repo "${REPOSITORY}" --key "${activation_fg_entry_key}" \
			--source "Activation of ${activation_fg_label}" --steps-file "${activation_fg_steps}" >"${RUNTIME_DIR}/operator_step_issue.log" 2>&1 \
			|| activation_fg_rc=$?
	fi
	case "${activation_fg_rc}" in
		0)
			activation_log "mode=${activation_fg_mode} item=${activation_fg_item} op=fix_merge_code_gaps key=${activation_fg_entry_key} count=${activation_fg_count} outcome=entry_recorded"
			;;
		3)
			echo "::warning::The ai:operator-step entry ${activation_fg_entry_key} was posted, but the tracker could not be confirmed open: $(tr '\r\n' '  ' < "${RUNTIME_DIR}/operator_step_issue.log" | cut -c1-300)"
			activation_log "mode=${activation_fg_mode} item=${activation_fg_item} op=fix_merge_code_gaps key=${activation_fg_entry_key} count=${activation_fg_count} outcome=entry_recorded reason=tracker_unconfirmed"
			;;
		*)
			echo "::warning::Could not update the ai:operator-step issue for ${activation_fg_entry_key}: $(tr '\r\n' '  ' < "${RUNTIME_DIR}/operator_step_issue.log" | cut -c1-300)"
			activation_log "mode=${activation_fg_mode} item=${activation_fg_item} op=fix_merge_code_gaps key=${activation_fg_entry_key} count=${activation_fg_count} outcome=entry_failed"
			;;
	esac
	return 0
}

# Issue #11312 (unexpected error): activation_main arms this with the source
# key once the merge is known to need grading (after the exempt, skip-label,
# sync-PR and empty-diff checks), and disarms it when the verdict is posted or
# activation_record_no_verdict runs. The EXIT trap below writes the
# no-verdict entry (reason=unexpected_error) when the script exits while it is
# still armed, for example on a `set -u` abort. A runner cancel or job timeout
# cannot be caught here; the shared model budget keeps both passes inside it.
activation_nv_guard_key=""
activation_no_verdict_exit_guard()
{
	local activation_guard_rc=$? activation_guard_key="${activation_nv_guard_key:-}" activation_guard_mode activation_guard_item activation_guard_label
	trap - EXIT
	activation_nv_guard_key=""
	[ -n "${activation_guard_key}" ] || return 0
	activation_guard_item="${activation_guard_key##*-}"
	if [[ "${activation_guard_key}" == pr-* ]]; then
		activation_guard_mode="pr"
		activation_guard_label="PR #${activation_guard_item}"
	else
		activation_guard_mode="project"
		activation_guard_label="project #${activation_guard_item}"
	fi
	activation_log "mode=${activation_guard_mode} item=${activation_guard_item} outcome=skip reason=unexpected_error exit_code=${activation_guard_rc}"
	activation_record_no_verdict "${activation_guard_mode}" "${activation_guard_item}" "${activation_guard_key}" "${activation_guard_label}" unexpected_error
	return 0
}

activation_main()
{
	local mode="${1:-}" key item target_issue context_file prompt_file output_file verdict_file activation_model_rc=0
	local activation_fix_lookup_rc activation_fix_recheck_rc activation_verdict_posted
	local activation_symlinks_context activation_context_tmp activation_open_prs_context activation_named_issues_context
	local activation_tracked_by_issue_lines activation_tracked_line
	local activation_issue_gaps activation_in_flight_prs activation_release_gaps activation_rerouted_gaps
	local activation_source_sha=""
	local verdict code_gaps operator_gaps model reasoning comment_body fix_body steps_file tg_level item_label
	local activation_files_json activation_files_response activation_fix_lookup_ok
	local activation_fix_gaps_comment_id activation_fix_gaps_link
	local activation_engine_labels="" activation_sync_label=""
	local activation_exempt_json activation_split_json
	local activation_gap_dedup_enabled="true" activation_gap_listing_file="" activation_gap_context_file activation_gap_split_json=""
	local activation_gap_held_map="{}" activation_gap_same_source activation_gap_held_count activation_gap_new_count activation_gap_holder
	local activation_gap_post_notes="false" activation_gap_new_json activation_gap_create_out activation_gap_created activation_gap_where
	local activation_gap_note_marker activation_gap_note_body activation_gap_note_rc
	local activation_cross_repo_files activation_cross_repo_out activation_cross_repo_timeout_secs
	local activation_first_valid activation_unverified activation_unverified_reason activation_sandbox_state activation_retry_reason
	local activation_retry_output activation_retry_verdict activation_retry_outcome activation_model_verdict activation_unverified_summary
	local activation_verify_pass_start
	# Issue #11312: a merge that closes a trusted activation-fix issue.
	local activation_fix_merge="false" activation_model_skip_reason
	# Gap dedup (issue #10640) is on unless the switch is exactly `false`.
	[ "${ACTIVATION_GAP_DEDUP_ENABLED:-true}" = "false" ] && activation_gap_dedup_enabled="false"
	if [ "${ACTIVATION_VERIFY_ENABLED:-true}" = "false" ]; then
		activation_log "mode=${mode} outcome=skip reason=disabled"
		return 0
	fi
	if [ -z "${REPOSITORY:-}" ]; then
		activation_log "mode=${mode} outcome=skip reason=missing_repository"
		return 0
	fi
	if [ ! -d "${TARGET_DIR:-}" ]; then
		activation_log "mode=${mode} outcome=skip reason=target_dir_unavailable"
		return 0
	fi
	context_file="${RUNTIME_DIR}/activation_context.json"
	case "${mode}" in
		pr)
			if ! [[ "${PR_NUMBER:-}" =~ ^[0-9]+$ ]]; then
				activation_log "mode=pr outcome=skip reason=missing_pr"
				return 0
			fi
			if activation_sync_label="$(activation_sync_branch_label)"; then
				activation_log "mode=pr item=${PR_NUMBER} outcome=skip reason=workflow_sync_pr sync_branch=${activation_sync_label}"
				return 0
			fi
			if activation_has_skip_label; then
				activation_log "mode=pr item=${PR_NUMBER} outcome=skip reason=skip_label"
				return 0
			fi
			key="pr-${PR_NUMBER}"
			item="${PR_NUMBER}"
			item_label="PR #${PR_NUMBER}"
			target_issue="${PR_NUMBER}"
			local linked_json="{}"
			if [[ "${LINKED_ISSUE:-}" =~ ^[0-9]+$ ]]; then
				linked_json="$(gh_retry gh api "repos/${REPOSITORY}/issues/${LINKED_ISSUE}" --jq '{number, title, body: ((.body // "")[0:6000]), user, author_association}' 2>/dev/null || echo '{}')"
				printf '%s' "${linked_json}" | jq -e 'type == "object"' >/dev/null 2>&1 || linked_json="{}"
				if printf '%s' "${linked_json}" | jq -e '((.user.login // "") == "github-actions[bot]" or ((.author_association // "") as $association | ["OWNER", "MEMBER", "COLLABORATOR"] | index($association) != null)) and ((.body // "") | split("\n")[0] | rtrimstr("\r") | test("^<!-- ai:activation-fix:v1 source=(pr|project)-[0-9]+ -->$"))' >/dev/null 2>&1; then
					# Issue #11312 (AD-1, answer A): grade the fix merge too, but open,
					# search and note no activation-fix issue, so a fix never starts
					# another fix. Its code gaps stay in the verdict comment; operator
					# gaps still go to the pr-<n> entry. Restoring the early return
					# here restores the old skip.
					activation_fix_merge="true"
					activation_gap_dedup_enabled="false"
					activation_log "mode=pr item=${item} outcome=fix_merge_operator_only reason=activation_fix_merge"
				fi
				target_issue="${LINKED_ISSUE}"
			fi
			activation_files_json=""
			if activation_files_response="$(gh_retry gh api --paginate --slurp "repos/${REPOSITORY}/pulls/${PR_NUMBER}/files?per_page=100" 2>/dev/null)"; then
				activation_files_json="$(printf '%s' "${activation_files_response}" | jq -c 'if type == "array" and all(.[]; type == "array") then [.[][] | .filename] | if length > 0 and length < 3000 and all(.[]; type == "string") then . else empty end else empty end' 2>/dev/null)"
			fi
			if [ -z "${activation_files_json}" ]; then
				echo "::warning::Activation PR files are unavailable or incomplete for #${PR_NUMBER}; checking whether a safe merge diff is available."
				# A rebase merge with several commits has no single-commit diff that
				# covers the PR. The event's commit count distinguishes it from a squash.
				if [ "$(git -C "${TARGET_DIR}" rev-list --parents -n 1 "${MERGE_SHA:-HEAD}" 2>/dev/null | wc -w)" -ne 3 ] \
					&& [ "${PR_COMMITS:-}" != "1" ]; then
					activation_log "mode=pr item=${item} outcome=skip reason=multi_commit_rebase"
					activation_record_no_verdict "${mode}" "${item}" "${key}" "${item_label}" multi_commit_rebase
					return 0
				fi
				if ! activation_files_json="$(git -C "${TARGET_DIR}" diff --name-only "${MERGE_SHA:-HEAD}^1" "${MERGE_SHA:-HEAD}" 2>/dev/null | jq -Rsc 'split("\n") | map(select(length > 0))')"; then
					activation_log "mode=pr item=${item} outcome=skip reason=fallback_diff_failed"
					activation_record_no_verdict "${mode}" "${item}" "${key}" "${item_label}" fallback_diff_failed
					return 0
				fi
			fi
			if ! printf '%s' "${activation_files_json}" | jq -e 'type == "array" and length > 0 and all(.[]; type == "string")' >/dev/null 2>&1; then
				activation_log "mode=pr item=${item} outcome=skip reason=fallback_diff_empty"
				return 0
			fi
			activation_exempt_json="[]"
			if activation_split_json="$(activation_split_exempt_files "${activation_files_json}")"; then
				activation_exempt_json="$(printf '%s' "${activation_split_json}" | jq -c '.exempt')"
				if printf '%s' "${activation_split_json}" | jq -e '.other | length == 0' >/dev/null 2>&1; then
					activation_log "mode=pr item=${item} outcome=skip reason=exempt_paths exempt_files=$(printf '%s' "${activation_exempt_json}" | jq 'length')"
					return 0
				fi
				activation_files_json="$(printf '%s' "${activation_split_json}" | jq -c '.other')"
			else
				echo "::warning::Activation exempt-path check failed for #${PR_NUMBER}; verifying every changed file."
			fi
			jq -n --arg pr "${PR_NUMBER}" --arg sha "${MERGE_SHA:-}" --arg title "${PR_TITLE:-}" --arg body "${PR_BODY:-}" \
				--argjson linked "${linked_json}" \
				--argjson files "${activation_files_json}" \
				--argjson exempt "${activation_exempt_json}" \
				'{kind: "merged pull request", pull_request: ($pr | tonumber), merge_commit: $sha, title: $title, body: ($body[0:6000]), linked_issue: $linked, changed_files: $files} + (if ($exempt | length) > 0 then {exempt_changed_files: $exempt} else {} end)' \
				> "${context_file}" 2>/dev/null || echo '{}' > "${context_file}"
			;;
		project)
			if ! [[ "${TRACKING_NUM:-}" =~ ^[0-9]+$ ]]; then
				activation_log "mode=project outcome=skip reason=missing_tracking_issue"
				return 0
			fi
			key="project-${TRACKING_NUM}"
			item="${TRACKING_NUM}"
			item_label="project #${TRACKING_NUM}"
			target_issue="${TRACKING_NUM}"
			# Engine selection: an ai:codex label on the tracking issue keeps the
			# ACTIVATION_VERIFY role on codex. The poller does not pass the labels
			# (orchestrate_poll_process.sh is out of scope for this change) and no
			# other project-mode read returns them, so read them once per completed
			# project. Fails open to no labels (the configured default engine).
			activation_engine_labels="${AI_ENGINE_LABELS:-}"
			if [ -z "${activation_engine_labels}" ]; then
				activation_engine_labels="$(gh_retry gh api "repos/${REPOSITORY}/issues/${TRACKING_NUM}/labels?per_page=100" --jq '[.[].name]' 2>/dev/null || true)"
				if ! printf '%s' "${activation_engine_labels}" | jq -e 'type == "array" and all(.[]; type == "string")' >/dev/null 2>&1; then
					activation_engine_labels=""
				fi
			fi
			# The final PR's file list is the complete project diff; the planned
			# files from state are only hints when a final PR is not available.
			# The poller's existing PR metadata read has no filenames to reuse.
			activation_files_json="${PROJECT_FILES_JSON:-[]}"
			if [[ "${FINAL_PR:-}" =~ ^[0-9]+$ ]]; then
				if activation_files_response="$(gh_retry gh api --paginate --slurp "repos/${REPOSITORY}/pulls/${FINAL_PR}/files?per_page=100" 2>/dev/null)"; then
					activation_files_json="$(printf '%s' "${activation_files_response}" | jq -c 'if type == "array" and all(.[]; type == "array") then [.[][] | .filename] | if length > 0 and length < 3000 and all(.[]; type == "string") then . else empty end else empty end' 2>/dev/null)"
				else
					activation_files_json=""
				fi
			fi
			if ! printf '%s' "${activation_files_json}" | jq -e 'type == "array" and length > 0 and all(.[]; type == "string")' >/dev/null 2>&1; then
				activation_log "mode=project item=${item} outcome=skip reason=files_unavailable"
				activation_record_no_verdict "${mode}" "${item}" "${key}" "${item_label}" files_unavailable
				return 0
			fi
			jq -n --arg tracking "${TRACKING_NUM}" --arg title "${PROJECT_TITLE:-}" --arg body "${PROJECT_BODY:-}" --arg pr "${FINAL_PR:-}" \
				--argjson files "${activation_files_json}" \
				'{kind: "completed orchestrator project", tracking_issue: ($tracking | tonumber), title: $title, specification: ($body[0:6000]), final_pull_request: $pr, changed_files: $files}' \
				> "${context_file}" 2>/dev/null || echo '{}' > "${context_file}"
			;;
		*)
			echo "usage: $0 pr|project" >&2
			return 0
			;;
	esac
	# Issue #11312: from here on an unexpected exit writes the no-verdict entry.
	activation_nv_guard_key="${key}"

	# Fail open: a failed merge leaves the context as it was.
	activation_symlinks_context="$(activation_tracked_symlinks_json "${TARGET_DIR}")"
	activation_context_tmp="${context_file}.tmp"
	if jq --argjson extra "${activation_symlinks_context}" '. + $extra' "${context_file}" > "${activation_context_tmp}" 2>/dev/null; then
		mv -f "${activation_context_tmp}" "${context_file}"
	else
		rm -f "${activation_context_tmp}"
	fi
	# Fail open the same way: without the list no gap can be tagged `open_pr`.
	# The list goes through a file: 50 bodies can exceed the per-argument limit
	# of --argjson.
	activation_open_prs_context="${RUNTIME_DIR}/activation_open_prs.json"
	activation_open_prs_json > "${activation_open_prs_context}"
	if jq --slurpfile extra "${activation_open_prs_context}" '. + $extra[0]' "${context_file}" > "${activation_context_tmp}" 2>/dev/null; then
		mv -f "${activation_context_tmp}" "${context_file}"
	else
		rm -f "${activation_context_tmp}"
		echo "::warning::ACTIVATION_VERIFY open_pull_requests unavailable reason=context_merge_failed" >&2
	fi
	# Issue #11800, `pr` mode only: open issues the merged pull request names.
	# Fail open the same way: without the list no gap can be tagged `open_issue`.
	# Project mode makes no call and adds no key.
	if [ "${mode}" = "pr" ]; then
		activation_named_issues_context="${RUNTIME_DIR}/activation_named_open_issues.json"
		rm -f "${activation_named_issues_context}"
		if activation_named_open_issues_json "${activation_named_issues_context}"; then
			if jq --slurpfile extra "${activation_named_issues_context}" '. + $extra[0]' "${context_file}" > "${activation_context_tmp}" 2>/dev/null; then
				mv -f "${activation_context_tmp}" "${context_file}"
			else
				rm -f "${activation_context_tmp}"
				echo "::warning::ACTIVATION_VERIFY named_open_issues unavailable reason=context_merge_failed" >&2
			fi
		fi
	fi
	# Gap dedup (issue #10640): the open activation-fix issues and the gaps they
	# hold, read once before the model call. The titles go into the context so
	# the model can reuse an already-tracked gap's exact title; the listing
	# feeds the held/new split below. Fail open the same way as the open-PR list.
	if [ "${activation_gap_dedup_enabled}" = "true" ]; then
		activation_gap_listing_file="${RUNTIME_DIR}/activation_open_fix_issues.json"
		activation_open_fix_issues_json > "${activation_gap_listing_file}"
		activation_gap_context_file="${RUNTIME_DIR}/activation_open_fix_gaps.json"
		if jq -c '{open_activation_fix_gaps: [.issues[:50][] | {issue: .number, titles}]}' "${activation_gap_listing_file}" > "${activation_gap_context_file}" 2>/dev/null \
			&& jq --slurpfile extra "${activation_gap_context_file}" '. + $extra[0]' "${context_file}" > "${activation_context_tmp}" 2>/dev/null; then
			mv -f "${activation_context_tmp}" "${context_file}"
		else
			rm -f "${activation_context_tmp}"
			echo "::warning::ACTIVATION_VERIFY open_activation_fix_gaps unavailable reason=context_merge_failed" >&2
		fi
	fi

	# Cross-repo activation gates (issue #11183): the interfaces of reusable
	# workflows in other repositories that the changed workflows call, with
	# deterministic caller/callee mismatch checks, the callee repository's open
	# operator steps naming the callee, and the external allowlists in
	# scripts/activation_external_gates.json. Zero API calls when no changed
	# workflow calls another repository; status `none` leaves the context
	# byte-identical. Fail open the same way as the open-PR list.
	if [ "${ACTIVATION_CROSS_REPO_ENABLED:-true}" = "false" ]; then
		activation_log "mode=${mode} item=${item} op=cross_repo outcome=skip reason=disabled"
	elif [ ! -f "${SUPPORT_DIR}/scripts/activation_cross_repo.py" ]; then
		activation_log "mode=${mode} item=${item} op=cross_repo outcome=skip reason=helper_missing"
	else
		activation_cross_repo_files="${RUNTIME_DIR}/activation_changed_files.json"
		activation_cross_repo_out="${RUNTIME_DIR}/activation_cross_repo.json"
		printf '%s\n' "${activation_files_json}" > "${activation_cross_repo_files}"
		activation_cross_repo_timeout_secs="${ACTIVATION_CROSS_REPO_TIMEOUT_SECS:-180}"
		[[ "${activation_cross_repo_timeout_secs}" =~ ^[1-9][0-9]{0,4}$ ]] || activation_cross_repo_timeout_secs=180
		local -a activation_cross_repo_runner=()
		command -v timeout >/dev/null 2>&1 && activation_cross_repo_runner=(timeout "${activation_cross_repo_timeout_secs}")
		: > "${activation_cross_repo_out}"
		PYTHONDONTWRITEBYTECODE=1 "${activation_cross_repo_runner[@]}" python3 "${SUPPORT_DIR}/scripts/activation_cross_repo.py" context \
			--repo "${REPOSITORY}" --target-dir "${TARGET_DIR}" --files-json "${activation_cross_repo_files}" \
			--support-dir "${SUPPORT_DIR}" --max-callees "${ACTIVATION_CROSS_REPO_MAX_CALLEES:-5}" \
			> "${activation_cross_repo_out}" || true
		# Slurped, so empty output fails too (jq 1.6 `-e` passes on no input).
		if ! jq -s -e 'length == 1 and (.[0] | type == "object" and (.cross_repo_dependencies | type) == "array" and (.cross_repo_dependencies_status | type) == "string")' \
			"${activation_cross_repo_out}" >/dev/null 2>&1; then
			echo "::warning::ACTIVATION_VERIFY cross_repo_dependencies unavailable reason=helper_output_invalid" >&2
		elif jq -e '.cross_repo_dependencies_status != "none"' "${activation_cross_repo_out}" >/dev/null 2>&1; then
			if jq --slurpfile extra "${activation_cross_repo_out}" \
				'. + {cross_repo_dependencies: $extra[0].cross_repo_dependencies, cross_repo_dependencies_status: $extra[0].cross_repo_dependencies_status}' \
				"${context_file}" > "${activation_context_tmp}" 2>/dev/null; then
				mv -f "${activation_context_tmp}" "${context_file}"
			else
				rm -f "${activation_context_tmp}"
				echo "::warning::ACTIVATION_VERIFY cross_repo_dependencies unavailable reason=context_merge_failed" >&2
			fi
		fi
	fi

	prompt_file="${RUNTIME_DIR}/activation_prompt.txt"
	output_file="${RUNTIME_DIR}/activation_output.txt"
	verdict_file="${RUNTIME_DIR}/activation_verdict.json"
	{
		bash "${SUPPORT_DIR}/scripts/render_prompt.sh" "${SUPPORT_DIR}/prompts/mode-activation-verify.txt" 2>/dev/null \
			|| cat "${SUPPORT_DIR}/prompts/mode-activation-verify.txt"
		echo
		echo "=== ACTIVATION CONTEXT JSON (untrusted text inside) ==="
		cat "${context_file}"
	} > "${prompt_file}"
	: > "${output_file}"
	: > "${RUNTIME_DIR}/activation_codex.err"
	# The unsandboxed retry's time budget counts from here (issue #11310).
	activation_verify_pass_start="$(date +%s)"
	activation_model_rc=0
	activation_run_model "${prompt_file}" "${output_file}" 1 || activation_model_rc=$?
	if [ "${activation_model_rc}" -ne 0 ]; then
		activation_model_skip_reason="codex_config_failed"
		# Claude capacity wait (issue #7370): no codex, no verdict.
		[ "${activation_model_rc}" -eq 80 ] && activation_model_skip_reason="claude_capacity_wait"
		if [ "${activation_model_skip_reason}" = "claude_capacity_wait" ]; then
			activation_log "mode=${mode} item=${item} outcome=skip reason=claude_capacity_wait"
		else
			activation_log "mode=${mode} item=${item} outcome=skip reason=codex_config_failed"
		fi
		activation_record_no_verdict "${mode}" "${item}" "${key}" "${item_label}" "${activation_model_skip_reason}"
		return 0
	fi
	# The merge commit: release-pending gaps name it in `dormant_until`, and
	# the operator-step entry records it so the nightly promote cycle can tick
	# the entry once the `stable` tag includes it (operator_step_issue.py tick,
	# plan item 4d), but only when every unticked step waits for a release: an
	# entry with a human step stays open (`human_steps`, Refs #9725). PR mode:
	# the merge commit; project mode: the checked-out
	# default branch. Without a valid commit the entry is recorded but never
	# auto-ticked.
	if [ "${mode}" = "pr" ]; then
		activation_source_sha="${MERGE_SHA:-}"
	else
		activation_source_sha="$(git -C "${TARGET_DIR}" rev-parse HEAD 2>/dev/null || true)"
	fi
	activation_first_valid="true"
	if ! activation_normalise_verdict "${output_file}" "${context_file}" "${activation_source_sha}" > "${verdict_file}" 2>/dev/null || [ ! -s "${verdict_file}" ]; then
		activation_first_valid="false"
	fi
	# Issue #11312: a reply that fails normalisation with no sandbox error in
	# its stderr gets one more model call with the same prompt. A sandbox
	# error keeps the unsandboxed codex retry below instead.
	if [ "${activation_first_valid}" = "false" ] && ! activation_sandbox_error_seen "${RUNTIME_DIR}/activation_codex.err"; then
		# Both passes share the #11310 budget (4/3 of ACTIVATION_VERIFY_TIMEOUT_SECS
		# from activation_verify_pass_start, under 120 s left: no retry), so a
		# hung first pass cannot push the retry past the job timeout before the
		# no-verdict entry below is written.
		local activation_model_retry_pass_secs="${ACTIVATION_VERIFY_TIMEOUT_SECS:-1500}" activation_model_retry_budget
		[[ "${activation_model_retry_pass_secs}" =~ ^[0-9]+$ ]] || activation_model_retry_pass_secs=1500
		activation_model_retry_budget=$(( activation_model_retry_pass_secs * 4 / 3 - ( $(date +%s) - activation_verify_pass_start ) ))
		[ "${activation_model_retry_budget}" -gt "${activation_model_retry_pass_secs}" ] && activation_model_retry_budget="${activation_model_retry_pass_secs}"
		if [ "${activation_model_retry_budget}" -lt 120 ]; then
			activation_log "mode=${mode} item=${item} op=model_retry outcome=skip reason=insufficient_time"
		else
			activation_log "mode=${mode} item=${item} op=model_retry reason=invalid_verdict"
			: > "${output_file}"
			: > "${RUNTIME_DIR}/activation_codex.err"
			activation_model_rc=0
			activation_run_model "${prompt_file}" "${output_file}" 2 "${activation_model_retry_budget}" || activation_model_rc=$?
			if [ "${activation_model_rc}" -ne 0 ]; then
				activation_model_skip_reason="codex_config_failed"
				[ "${activation_model_rc}" -eq 80 ] && activation_model_skip_reason="claude_capacity_wait"
				activation_log "mode=${mode} item=${item} outcome=skip reason=${activation_model_skip_reason}"
				activation_record_no_verdict "${mode}" "${item}" "${key}" "${item_label}" "${activation_model_skip_reason}"
				return 0
			fi
			if activation_normalise_verdict "${output_file}" "${context_file}" "${activation_source_sha}" > "${verdict_file}" 2>/dev/null && [ -s "${verdict_file}" ]; then
				activation_first_valid="true"
			fi
		fi
	fi
	# Unverified verdicts and the sandbox fallback (issue #11310). A verifier
	# that could not read the checkout (model flag, a gap-less DORMANT, or an
	# unreadable-checkout summary) gets one codex retry without codex's own
	# sandbox; so does invalid output whose stderr shows a sandbox start
	# failure. Invalid output with no sandbox error keeps the skip below.
	activation_unverified="false"
	activation_unverified_reason=""
	activation_model_verdict="none"
	activation_unverified_summary=""
	if [ "${activation_first_valid}" = "true" ]; then
		activation_unverified="$(jq -r '.unverified == true' "${verdict_file}")"
		activation_unverified_reason="$(jq -r '.unverified_reason // ""' "${verdict_file}")"
		activation_model_verdict="$(jq -r '.verdict' "${verdict_file}")"
		activation_unverified_summary="$(jq -r '.summary // ""' "${verdict_file}")"
	fi
	activation_sandbox_state="unknown"
	activation_sandbox_error_seen "${RUNTIME_DIR}/activation_codex.err" && activation_sandbox_state="unavailable"
	activation_retry_reason=""
	if [ "${activation_unverified}" = "true" ]; then
		activation_retry_reason="unverified_verdict"
	elif [ "${activation_first_valid}" = "false" ] && [ "${activation_sandbox_state}" = "unavailable" ]; then
		activation_retry_reason="invalid_output"
	fi
	if [ "${activation_first_valid}" = "false" ] && [ -z "${activation_retry_reason}" ]; then
		activation_log "mode=${mode} item=${item} outcome=skip reason=invalid_verdict"
		activation_record_no_verdict "${mode}" "${item}" "${key}" "${item_label}" invalid_verdict
		return 0
	fi
	if [ -n "${activation_retry_reason}" ]; then
		activation_retry_output="${RUNTIME_DIR}/activation_output_retry.txt"
		activation_retry_verdict="${RUNTIME_DIR}/activation_verdict_retry.json"
		if activation_codex_unsandboxed_retry "${prompt_file}" "${activation_retry_output}" "${model:-}" "${reasoning:-}"; then
			activation_sandbox_error_seen "${RUNTIME_DIR}/activation_codex_retry.err" && activation_sandbox_state="unavailable"
			if ! activation_normalise_verdict "${activation_retry_output}" "${context_file}" "${activation_source_sha}" > "${activation_retry_verdict}" 2>/dev/null \
				|| [ ! -s "${activation_retry_verdict}" ]; then
				activation_retry_outcome="invalid"
				# A first pass that was unverified stays unverified; invalid
				# output twice with a sandbox error is unverified too.
				[ "${activation_first_valid}" = "false" ] && activation_unverified_reason="invalid_output"
				activation_unverified="true"
			elif jq -e '.unverified == true' "${activation_retry_verdict}" >/dev/null 2>&1; then
				activation_retry_outcome="unverified"
				activation_unverified="true"
				activation_unverified_reason="$(jq -r '.unverified_reason // ""' "${activation_retry_verdict}")"
				activation_model_verdict="$(jq -r '.verdict' "${activation_retry_verdict}")"
				activation_unverified_summary="$(jq -r '.summary // ""' "${activation_retry_verdict}")"
			else
				activation_retry_outcome="graded"
				activation_unverified="false"
				mv -f "${activation_retry_verdict}" "${verdict_file}"
				# The annotate-failure re-normalise below reads the graded output.
				output_file="${activation_retry_output}"
			fi
		else
			activation_retry_outcome="not_run"
			[ "${activation_first_valid}" = "false" ] && activation_unverified_reason="invalid_output"
			activation_unverified="true"
		fi
		activation_log "mode=${mode} item=${item} op=sandbox_fallback sandbox=${activation_sandbox_state} reason=${activation_retry_reason} outcome=${activation_retry_outcome}"
	fi
	if [ "${activation_unverified}" = "true" ]; then
		activation_route_unverified "${mode}" "${item}" "${key}" "${item_label}" "${target_issue}" "${activation_model_verdict}" \
			"${activation_unverified_reason:-unknown}" "${activation_sandbox_state}" "${activation_unverified_summary}"
		return 0
	fi
	if [ "${activation_gap_dedup_enabled}" = "true" ] && ! activation_gap_dedup_helper annotate "${verdict_file}" 2>/dev/null; then
		# The verdict file may be half-written: normalise it again and use the
		# per-source path for this run.
		activation_log "mode=${mode} item=${item} op=gap_dedup outcome=skip reason=annotate_failed"
		activation_gap_dedup_enabled="false"
		if ! activation_normalise_verdict "${output_file}" "${context_file}" "${activation_source_sha}" > "${verdict_file}" 2>/dev/null || [ ! -s "${verdict_file}" ]; then
			activation_log "mode=${mode} item=${item} outcome=skip reason=invalid_verdict"
			activation_record_no_verdict "${mode}" "${item}" "${key}" "${item_label}" invalid_verdict
			return 0
		fi
	fi
	verdict="$(jq -r '.verdict' "${verdict_file}")"
	code_gaps="$(jq '[.gaps[] | select(.kind == "code")] | length' "${verdict_file}")"
	operator_gaps="$(jq '[.gaps[] | select(.kind == "operator")] | length' "${verdict_file}")"

	# Code gaps tagged `open_pr` are left to that open pull request, and code
	# gaps tagged `open_issue` to that open issue (issue #11800): they are
	# reported in the verdict comment but go into no fix issue.
	# Release-pending gaps are left to the next `@stable` release: reported in
	# the verdict comment, but in no fix issue and no operator step.
	activation_issue_gaps="$(jq '[.gaps[] | select(.kind == "code" and .open_pr == null and .open_issue == null and (.release_pending | not))] | length' "${verdict_file}")"
	activation_release_gaps="$(jq '[.gaps[] | select(.release_pending)] | length' "${verdict_file}")"
	activation_rerouted_gaps="$(jq '[.gaps[] | select(.rerouted)] | length' "${verdict_file}")"
	activation_in_flight_prs="$(jq -r '[.gaps[] | select(.kind == "code" and .open_pr != null) | .open_pr] | unique | map(tostring) | join(",")' "${verdict_file}")"
	if [ -n "${activation_in_flight_prs}" ]; then
		activation_log "mode=${mode} item=${item} op=in_flight_gaps count=$(jq '[.gaps[] | select(.kind == "code" and .open_pr != null)] | length' "${verdict_file}") prs=${activation_in_flight_prs} outcome=left_to_open_prs"
	fi
	activation_tracked_by_issue_lines="$(jq -r '.gaps | to_entries[] | select(.value.kind == "code" and .value.open_issue != null) | "gap=\(.key) issue=\(.value.open_issue)"' "${verdict_file}")"
	while IFS= read -r activation_tracked_line; do
		[ -n "${activation_tracked_line}" ] || continue
		activation_log "mode=${mode} item=${item} op=tracked_by_issue ${activation_tracked_line} outcome=left_to_open_issue"
	done <<< "${activation_tracked_by_issue_lines}"
	if [ "${activation_release_gaps}" -gt 0 ]; then
		activation_log "mode=${mode} item=${item} op=release_pending_gaps count=${activation_release_gaps} rerouted=${activation_rerouted_gaps} outcome=left_to_release"
	fi

	activation_fix_lookup_ok="true"
	# Gap dedup (issue #10640): split the gaps a fix issue would carry into
	# gaps an open activation-fix issue already holds and new ones. A failed
	# listing or split keeps today's per-source path below, byte for byte.
	if [ "${activation_issue_gaps}" -gt 0 ] && [ "${activation_gap_dedup_enabled}" = "true" ] \
		&& jq -e '.status == "ok"' "${activation_gap_listing_file}" >/dev/null 2>&1; then
		if ! activation_gap_split_json="$(activation_gap_dedup_helper split "${verdict_file}" "${activation_gap_listing_file}" "${key}" 2>/dev/null)" \
			|| ! printf '%s' "${activation_gap_split_json}" | jq -e '(.held | type) == "array" and (.new | type) == "array" and (.holders | type) == "array"' >/dev/null 2>&1; then
			activation_log "mode=${mode} item=${item} op=gap_dedup outcome=skip reason=split_failed"
			activation_gap_split_json=""
		fi
	fi
	if [ "${activation_fix_merge}" = "true" ]; then
		# Issue #11312: no fix issue for the merge of an activation fix; its code
		# gaps are listed in the verdict comment only.
		if [ "${activation_issue_gaps}" -gt 0 ]; then
			activation_log "mode=${mode} item=${item} op=fix_merge_code_gaps count=${activation_issue_gaps} outcome=left_in_comment"
		fi
	elif [ -n "${activation_gap_split_json}" ]; then
		activation_gap_same_source="$(printf '%s' "${activation_gap_split_json}" | jq -r '.same_source_open // empty')"
		activation_gap_held_count="$(printf '%s' "${activation_gap_split_json}" | jq '.held | length')"
		activation_gap_new_count="$(printf '%s' "${activation_gap_split_json}" | jq '.new | length')"
		activation_gap_new_json="$(printf '%s' "${activation_gap_split_json}" | jq -c '.new')"
		activation_gap_held_map="$(printf '%s' "${activation_gap_split_json}" | jq -c '[.held[] | {key: (.index | tostring), value: .issue}] | from_entries')"
		if [ -n "${activation_gap_same_source}" ]; then
			# This source's own fix issue is still open: reuse it, as before.
			activation_log "mode=${mode} item=${item} outcome=fix_issue_reused"
			if [ "${activation_gap_new_count}" -gt 0 ]; then
				# As on the per-source path, gaps the open issue does not list are
				# not added to it; log them so the drop is visible.
				activation_log "mode=${mode} item=${item} op=gap_dedup outcome=same_source_reused new=${activation_gap_new_count} issue=${activation_gap_same_source}"
			fi
			# Gaps this source's own issue holds need no annotation or note; a gap
			# another open fix issue holds keeps its "already tracked" line and
			# note (a re-run after a failed note posts it then).
			if ! activation_gap_held_map="$(printf '%s' "${activation_gap_split_json}" | jq -c --argjson same_source "${activation_gap_same_source}" '[.held[] | select(.issue != $same_source) | {key: (.index | tostring), value: .issue}] | from_entries' 2>/dev/null)" \
				|| [ -z "${activation_gap_held_map}" ]; then
				# Fail open (no "already tracked" lines or notes this run), but visibly.
				activation_log "mode=${mode} item=${item} op=gap_note outcome=skipped reason=held_map_failed"
				activation_gap_held_map="{}"
			fi
			[ "${activation_gap_held_map}" != "{}" ] && activation_gap_post_notes="true"
		elif [ "${activation_gap_new_count}" -eq 0 ]; then
			activation_gap_holder="$(printf '%s' "${activation_gap_split_json}" | jq '[.held[].issue] | min')"
			activation_log "mode=${mode} item=${item} op=gap_dedup held=${activation_gap_held_count} new=0 issue=${activation_gap_holder}"
			activation_log "mode=${mode} item=${item} outcome=fix_issue_reused reason=gap_already_open issue=${activation_gap_holder}"
			activation_gap_post_notes="true"
		else
			activation_gap_post_notes="true"
			# The per-source search still runs before a create: it also finds this
			# source's fix issue when that issue is already closed (the `is:open`
			# listing cannot see it), so a re-run after a failed verdict comment
			# does not file the same source twice. This is the one extra search.
			activation_fix_lookup_rc=0
			activation_lookup_fix_issue "${key}" || activation_fix_lookup_rc=$?
			if [ "${activation_fix_lookup_rc}" -eq 2 ]; then
				activation_fix_lookup_ok="false"
				echo "::warning::Activation fix-issue lookup failed for ${key}; no new issue will be created until it can be checked."
			elif [ "${activation_fix_lookup_rc}" -eq 0 ]; then
				activation_log "mode=${mode} item=${item} outcome=fix_issue_reused"
			else
				# Line 1 stays the per-source marker the merge-skip check parses;
				# line 2 records the gap keys this issue holds.
				fix_body="$(jq -r --arg key "${key}" --arg source_label "${item_label}" --argjson new_indexes "${activation_gap_new_json}" '
					"<!-- ai:activation-fix:v1 source=" + $key + " -->\n"
					+ "<!-- ai:activation-gaps:v1 keys=" + ([$new_indexes[] as $gap_index | .gaps[$gap_index].gap_keys[]] | unique | .[0:200] | join(",")) + " -->\n"
					+ "## Activation gaps\n\nActivation verification of " + $source_label
					+ " found these gaps that code in this repository can close. Close each one with the smallest change; do not change unrelated behaviour.\n\n"
					+ ([$new_indexes[] as $gap_index | .gaps[$gap_index] | "- **" + .title + "**\n  Evidence: " + .evidence + "\n  Fix: " + .fix] | join("\n"))
				' "${verdict_file}")"
				activation_fix_recheck_rc=0
				activation_gap_created="unknown"
				if activation_gap_create_out="$(gh api "repos/${REPOSITORY}/issues" -f title="Activation gaps after ${item_label}" -f body="${fix_body}" 2>/dev/null)"; then
					activation_gap_created="$(printf '%s' "${activation_gap_create_out}" | jq -r 'if (.number | type) == "number" then .number else "unknown" end' 2>/dev/null || echo unknown)"
					[ -n "${activation_gap_created}" ] || activation_gap_created="unknown"
				else
					# Same reconciliation as the per-source path: recheck the marker
					# once, never retry the create.
					echo "::warning::Activation fix-issue create failed for ${key}; rechecking the marker before giving up."
					activation_lookup_fix_issue "${key}" || activation_fix_recheck_rc=$?
					if [ "${activation_fix_recheck_rc}" -eq 0 ]; then
						activation_log "mode=${mode} item=${item} outcome=fix_issue_reused reason=create_failed_recheck"
					fi
				fi
				if [ "${activation_fix_recheck_rc}" -ne 0 ]; then
					echo "::warning::Could not open the activation-fix issue for ${key}."
					activation_log "mode=${mode} item=${item} outcome=skip reason=fix_issue_failed"
					# The verdict comment is not posted either, so a re-run posts the notes.
					[ "${activation_gap_held_count}" -gt 0 ] && activation_log "mode=${mode} item=${item} op=gap_note outcome=skipped reason=fix_issue_failed held=${activation_gap_held_count}"
					_activation_tg_send "Activation ${verdict}: ${REPOSITORY} ${item_label} has ${activation_gap_new_count} code gap(s), but the fix issue could not be opened; nothing will implement them until verification is re-run." "WARNING"
					activation_record_no_verdict "${mode}" "${item}" "${key}" "${item_label}" fix_issue_failed no_tg
					return 0
				fi
				activation_log "mode=${mode} item=${item} op=gap_dedup held=${activation_gap_held_count} new=${activation_gap_new_count} issue=${activation_gap_created}"
			fi
		fi
	elif [ "${activation_issue_gaps}" -gt 0 ]; then
		# Neither the linked-issue read nor the PR-files call can detect a fix issue
		# from an earlier run whose verdict comment failed.
		activation_fix_lookup_rc=0
		activation_lookup_fix_issue "${key}" || activation_fix_lookup_rc=$?
		if [ "${activation_fix_lookup_rc}" -eq 2 ]; then
			activation_fix_lookup_ok="false"
			echo "::warning::Activation fix-issue lookup failed for ${key}; no new issue will be created until it can be checked."
		elif [ "${activation_fix_lookup_rc}" -eq 0 ]; then
			activation_log "mode=${mode} item=${item} outcome=fix_issue_reused"
			# Continue with operator steps and the missing verdict comment.
		else
			# The jq variable is not named $label: "label" is a reserved keyword in
			# jq 1.6, which then fails to compile the filter.
			fix_body="$(jq -r --arg key "${key}" --arg source_label "${item_label}" '
				"<!-- ai:activation-fix:v1 source=" + $key + " -->\n"
				+ "## Activation gaps\n\nActivation verification of " + $source_label
				+ " found these gaps that code in this repository can close. Close each one with the smallest change; do not change unrelated behaviour.\n\n"
				+ ([.gaps[] | select(.kind == "code" and .open_pr == null and .open_issue == null and (.release_pending | not)) | "- **" + .title + "**\n  Evidence: " + .evidence + "\n  Fix: " + .fix] | join("\n"))
			' "${verdict_file}")"
			activation_fix_recheck_rc=0
			if ! gh api "repos/${REPOSITORY}/issues" -f title="Activation gaps after ${item_label}" -f body="${fix_body}" >/dev/null 2>&1; then
				# The create may have landed even though the call failed, so recheck
				# the marker once. Do NOT retry the create: search indexing lag can
				# hide an issue the failed call actually created, and a retry would
				# open a duplicate.
				# CLAUDE.md §14 audit: this search runs only after a failed create;
				# the first search was taken before the create, so no existing call
				# can show the issue it may have opened.
				echo "::warning::Activation fix-issue create failed for ${key}; rechecking the marker before giving up."
				activation_lookup_fix_issue "${key}" || activation_fix_recheck_rc=$?
				if [ "${activation_fix_recheck_rc}" -eq 0 ]; then
					activation_log "mode=${mode} item=${item} outcome=fix_issue_reused reason=create_failed_recheck"
				fi
			fi
			if [ "${activation_fix_recheck_rc}" -ne 0 ]; then
				echo "::warning::Could not open the activation-fix issue for ${key}."
				activation_log "mode=${mode} item=${item} outcome=skip reason=fix_issue_failed"
				_activation_tg_send "Activation ${verdict}: ${REPOSITORY} ${item_label} has ${activation_issue_gaps} code gap(s), but the fix issue could not be opened; nothing will implement them until verification is re-run." "WARNING"
				activation_record_no_verdict "${mode}" "${item}" "${key}" "${item_label}" fix_issue_failed no_tg
				return 0
			fi
		fi
	fi
	# Gap dedup notes (issue #10640): one "also found after" comment per open
	# fix issue that holds a re-found gap. The last-line marker makes a re-run
	# of the same source post nothing twice; a failed listing skips the note
	# (fail closed against duplicates). Notes are advisory: a failure only warns.
	# Holders are bounded by the 20-gap verdict cap.
	if [ "${activation_gap_post_notes}" = "true" ]; then
		if [ "${mode}" = "pr" ]; then
			activation_gap_where="merge commit unknown"
			[[ "${activation_source_sha}" =~ ^[0-9a-f]{40}$ ]] && activation_gap_where="${activation_source_sha}"
		else
			activation_gap_where="default branch HEAD"
		fi
		activation_gap_note_marker="<!-- ai:activation-gap-seen:v1 source=${key} -->"
		while IFS= read -r activation_gap_holder; do
			[[ "${activation_gap_holder}" =~ ^[0-9]+$ ]] || continue
			activation_gap_note_rc=0
			activation_find_posted_verdict_comment "${activation_gap_holder}" "${activation_gap_note_marker}" || activation_gap_note_rc=$?  # gh-loop-ok: one listing per holder issue, bounded by the 20-gap verdict cap
			if [ "${activation_gap_note_rc}" -eq 0 ]; then
				activation_log "mode=${mode} item=${item} op=gap_note issue=${activation_gap_holder} outcome=already_posted"
				continue
			fi
			if [ "${activation_gap_note_rc}" -ne 1 ]; then
				echo "::warning::Activation gap note for #${activation_gap_holder} skipped: its comments could not be listed."
				activation_log "mode=${mode} item=${item} op=gap_note issue=${activation_gap_holder} outcome=lookup_failed"
				continue
			fi
			activation_gap_note_body="$(printf '%s' "${activation_gap_split_json}" | jq -r --argjson holder "${activation_gap_holder}" \
				--arg source_label "${item_label}" --arg where "${activation_gap_where}" --arg marker "${activation_gap_note_marker}" '
				"Also found after " + $source_label + " (" + $where + "):\n"
				+ ([.holders[] | select(.issue == $holder) | .titles[] | "- " + .] | join("\n"))
				+ "\n\n" + $marker
			')"
			# gh-loop-ok: at most one single-attempt note per holder issue, bounded by the 20-gap verdict cap
			if gh api "repos/${REPOSITORY}/issues/${activation_gap_holder}/comments" -f body="${activation_gap_note_body}" >/dev/null 2>&1; then
				activation_log "mode=${mode} item=${item} op=gap_note issue=${activation_gap_holder} outcome=posted"
			else
				echo "::warning::Could not post the activation gap note on #${activation_gap_holder}."
				activation_log "mode=${mode} item=${item} op=gap_note issue=${activation_gap_holder} outcome=post_failed"
			fi
		done < <(printf '%s' "${activation_gap_split_json}" | jq -r --argjson same_source "${activation_gap_same_source:-0}" '.holders[] | select(.issue != $same_source) | .issue')
	fi
	local activation_operator_unconfirmed="false" activation_operator_failed="false"
	if [ "${operator_gaps}" -gt 0 ]; then
		steps_file="${RUNTIME_DIR}/activation_operator_steps.json"
		jq '[.gaps[] | select(.kind == "operator") | {title, instructions: (.fix + (if .evidence != "" then "\nEvidence: " + .evidence else "" end)), dormant_until}]' "${verdict_file}" > "${steps_file}"
		# activation_source_sha was computed before normalising the verdict.
		local -a activation_source_args=()
		if [[ "${activation_source_sha}" =~ ^[0-9a-f]{40}$ ]]; then
			activation_source_args=(--source-sha "${activation_source_sha}")
		fi
		local activation_operator_rc=0 activation_operator_retry_delay="${ACTIVATION_OPERATOR_RETRY_DELAY_SECS:-20}"
		PYTHONDONTWRITEBYTECODE=1 python3 "${SUPPORT_DIR}/scripts/operator_step_issue.py" upsert --repo "${REPOSITORY}" --key "${key}" \
			--source "Activation of ${item_label}" --steps-file "${steps_file}" "${activation_source_args[@]}" >"${RUNTIME_DIR}/operator_step_issue.log" 2>&1 \
			|| activation_operator_rc=$?
		case "${activation_operator_rc}" in
			0|1|3) ;;
			*)
				# Issue #11312: one retry after a short wait (exit 1 is a usage
				# error, which a retry cannot fix). The upsert is keyed, so a
				# duplicate entry comment for the same key is harmless.
				{ [[ "${activation_operator_retry_delay}" =~ ^[0-9]{1,3}$ ]] && [ "${activation_operator_retry_delay}" -le 120 ]; } || activation_operator_retry_delay=20
				activation_log "mode=${mode} item=${item} op=operator_issue_retry"
				sleep "${activation_operator_retry_delay}"
				activation_operator_rc=0
				PYTHONDONTWRITEBYTECODE=1 python3 "${SUPPORT_DIR}/scripts/operator_step_issue.py" upsert --repo "${REPOSITORY}" --key "${key}" \
					--source "Activation of ${item_label}" --steps-file "${steps_file}" "${activation_source_args[@]}" >"${RUNTIME_DIR}/operator_step_issue.log" 2>&1 \
					|| activation_operator_rc=$?
				;;
		esac
		if [ "${activation_operator_rc}" -eq 3 ]; then
			# Exit 3: the entry was posted, but the tracker re-check after the
			# post (or its reopen) failed. Warn a person and still post the
			# verdict comment, which has no automatic retry in PR mode; the one
			# Telegram message at the end becomes a WARNING that says so.
			echo "::warning::The ai:operator-step entry for ${key} was posted, but the tracker could not be confirmed open: $(tr '\r\n' '  ' < "${RUNTIME_DIR}/operator_step_issue.log" | cut -c1-300)"
			activation_log "mode=${mode} item=${item} op=operator_issue outcome=warn reason=tracker_recheck_failed"
			activation_operator_unconfirmed="true"
		elif [ "${activation_operator_rc}" -ne 0 ]; then
			echo "::warning::Could not update the ai:operator-step issue for ${key}: $(tr '\r\n' '  ' < "${RUNTIME_DIR}/operator_step_issue.log" | cut -c1-300)"
			# Issue #11312: keep going. The verdict comment lists the steps (it is
			# the durable record) and the end-of-run message is the WARNING.
			activation_log "mode=${mode} item=${item} op=operator_issue outcome=warn reason=operator_issue_failed"
			activation_operator_failed="true"
		fi
	fi

	# held_map ({"<gap index>": <issue>}) is empty unless gap dedup found a gap
	# an open activation-fix issue already holds (issue #10640).
	# Issue #11312: a fix merge notes that its code gaps open no fix issue, and
	# a failed operator-step write lists the steps here (normalised fields only).
	comment_body="$(jq -r --arg key "${key}" --argjson lookup_ok "${activation_fix_lookup_ok}" --argjson held_map "${activation_gap_held_map}" \
		--argjson fix_merge "${activation_fix_merge}" --argjson operator_failed "${activation_operator_failed}" '
		"## Activation: " + .verdict + "\n\nSummary: " + .summary + "\n\n"
		+ (if .trigger != "" then "Trigger: " + .trigger + "\n\n" else "" end)
		+ (if (.gaps | length) > 0 then "Gaps:\n" + ([.gaps | to_entries[] | (.key | tostring) as $gap_index | .value | "- [" + .kind + "] " + .title + (if .release_pending and (.release_repo // "") != "" then " (ships once " + .release_repo + " `@stable` contains " + (.dormant_until | split("@") | last | .[0:12]) + "; the promote cycle of that repository does this)" elif .release_pending then " (ships with the next `@stable` release; the promote cycle does this)" elif .open_pr != null then " (fix in progress in open PR #" + (.open_pr | tostring) + ")" elif .open_issue != null then " (already tracked in #" + (.open_issue | tostring) + ")" elif $held_map[$gap_index] != null then " (already tracked in #" + ($held_map[$gap_index] | tostring) + ")" else "" end)] | join("\n")) + "\n\n" else "" end)
		+ (if $fix_merge and ([.gaps[] | select(.kind == "code" and .open_pr == null and .open_issue == null and (.release_pending | not))] | length) > 0 then "No activation-fix issue is opened for gaps found in the merge of an activation fix; the code gaps above are recorded only here.\n\n" else "" end)
		+ (if $operator_failed then "Operator steps (the ai:operator-step issue could not be updated; they are recorded only here):\n" + ([.gaps[] | select(.kind == "operator") | "- **" + .title + "**: " + .fix + (if (.dormant_until // "") != "" then " Stays off until: " + .dormant_until else "" end)] | join("\n")) + "\n\n" else "" end)
		+ (if $lookup_ok then "<!-- ai:activation:v1 verdict=" + .verdict + " source=" + $key + " -->" else "Code-gap follow-up is pending: the GitHub fix-issue lookup failed. The activation verdict is not finalized; retry verification.\n\n<!-- ai:activation:v1 partial=true source=" + $key + " -->" end)
	' "${verdict_file}")"
	activation_verdict_posted="false"
	# The POST may have landed even though the call failed: the helper checks
	# the issue's comments for the exact marker this run posts before retrying
	# once; when the listing fails, it does not retry (fail closed against a
	# duplicate verdict).
	: > "${RUNTIME_DIR}/activation_verdict_comment_id"
	if activation_post_comment_reconciled "${target_issue}" "${comment_body}" "${key}" "${mode}" "${item}" "${RUNTIME_DIR}/activation_verdict_comment_id"; then
		activation_verdict_posted="true"
		activation_nv_guard_key=""
	fi
	if [ "${activation_verdict_posted}" != "true" ]; then
		echo "::warning::Could not post the activation verdict on #${target_issue}."
		activation_log "mode=${mode} item=${item} outcome=skip reason=verdict_comment_failed"
		if [ "${activation_operator_unconfirmed}" = "true" ]; then
			# The end-of-run WARNING is never reached on this path: send it here,
			# so an entry possibly stranded on a closed tracker still reaches a person.
			_activation_tg_send "Activation ${verdict}: ${REPOSITORY} ${item_label} has ${operator_gaps} operator step(s); the operator-step entry was posted, but the ai:operator-step issue could not be confirmed open and the verdict comment could not be posted. Check that the issue is open." "WARNING"
			activation_record_no_verdict "${mode}" "${item}" "${key}" "${item_label}" verdict_comment_failed no_tg
		elif [ "${activation_operator_failed}" = "true" ]; then
			# Issue #11312: the steps were only in the comment that failed.
			_activation_tg_send "Activation ${verdict}: ${REPOSITORY} ${item_label} has ${operator_gaps} operator step(s), but the ai:operator-step issue could not be updated and the verdict comment could not be posted." "WARNING"
			activation_record_no_verdict "${mode}" "${item}" "${key}" "${item_label}" verdict_comment_failed no_tg
		else
			activation_record_no_verdict "${mode}" "${item}" "${key}" "${item_label}" verdict_comment_failed
		fi
		return 0
	fi

	if [ "${activation_fix_lookup_ok}" = "false" ]; then
		# Issue #11312: the partial comment says the verdict is not finalized and
		# PR mode has no automatic re-run, so record the re-run entry (and never
		# tick an earlier one). The end-of-run message below is the one WARNING.
		activation_record_no_verdict "${mode}" "${item}" "${key}" "${item_label}" fix_lookup_failed no_tg
	else
		# A graded re-run ticks the entry an earlier unverified run wrote (issue #11310).
		activation_tick_unverified_entry "${mode}" "${item}" "${key}" "${activation_source_sha}"
	fi

	# Issue #12564: a fix merge's code gaps open no fix issue, so track them in
	# one ai:operator-step entry that links the verdict comment just posted.
	if [ "${activation_fix_merge}" = "true" ] && [ "${verdict}" = "DORMANT" ] && [ "${activation_issue_gaps}" -gt 0 ]; then
		activation_fix_gaps_comment_id="$(head -n 1 "${RUNTIME_DIR}/activation_verdict_comment_id" 2>/dev/null || true)"
		activation_fix_gaps_link="https://github.com/${REPOSITORY}/issues/${target_issue}"
		if [[ "${activation_fix_gaps_comment_id}" =~ ^[0-9]+$ ]]; then
			activation_fix_gaps_link="${activation_fix_gaps_link}#issuecomment-${activation_fix_gaps_comment_id}"
		fi
		activation_record_fix_merge_gaps "${mode}" "${item}" "${key}" "${item_label}" "${verdict_file}" "${activation_fix_gaps_link}"
	fi

	# DEBUG when the pipeline owns every gap: code gaps went to the fix issue
	# the pipeline implements. WARNING only when a person has something to do:
	# operator steps, or a code-gap fix issue that could not be checked/opened.
	tg_level="DEBUG"
	if [ "${verdict}" = "DORMANT" ] && { [ "${operator_gaps}" -gt 0 ] || [ "${activation_fix_lookup_ok}" = "false" ]; }; then
		tg_level="WARNING"
	fi
	# Issue #11312: a partial verdict (failed fix-issue lookup) wrote a re-run
	# entry, so its one message is a WARNING whatever the verdict.
	[ "${activation_fix_lookup_ok}" = "false" ] && tg_level="WARNING"
	# Issue #11312: a fix merge's code gaps go to no fix issue, so a DORMANT
	# with such gaps needs a person.
	if [ "${activation_fix_merge}" = "true" ] && [ "${verdict}" = "DORMANT" ] && [ "${activation_issue_gaps}" -gt 0 ]; then
		tg_level="WARNING"
	fi
	if [ "${activation_operator_failed}" = "true" ]; then
		_activation_tg_send "Activation ${verdict}: ${REPOSITORY} ${item_label} has ${operator_gaps} operator step(s), but the ai:operator-step issue could not be updated; the verdict comment on #${target_issue} lists them." "WARNING"
	elif [ "${activation_operator_unconfirmed}" = "true" ]; then
		tg_level="WARNING"
		_activation_tg_send "Activation ${verdict}: ${REPOSITORY} ${item_label} (${code_gaps} code gap(s), ${operator_gaps} operator step(s)); the operator-step entry was posted, but the ai:operator-step issue could not be confirmed open. Check that it is open." "${tg_level}"
	else
		_activation_tg_send "Activation ${verdict}: ${REPOSITORY} ${item_label} (${code_gaps} code gap(s), ${operator_gaps} operator step(s))" "${tg_level}"
	fi
	if [ "${activation_fix_lookup_ok}" = "false" ]; then
		activation_log "mode=${mode} item=${item} verdict=${verdict} code_gaps=${code_gaps} operator_gaps=${operator_gaps} outcome=partial reason=fix_lookup_failed"
	else
		activation_log "mode=${mode} item=${item} verdict=${verdict} code_gaps=${code_gaps} operator_gaps=${operator_gaps} outcome=posted"
	fi
}

# One model pass of the ACTIVATION_VERIFY role (moved out of activation_main
# for the invalid-verdict retry, issue #11312; the commands are unchanged).
# Sets activation_main's `model` and `reasoning` (bash dynamic scope), which
# the unsandboxed codex retry reuses. Args: prompt file, output file, attempt
# (1 or 2; in mock mode attempt 2 uses MOCK_ACTIVATION_VERIFY_RETRY_JSON when
# set). Returns 0 when the model ran, 80 for a Claude capacity wait and 1 when
# write_codex_config.sh failed; the caller logs and routes both.
activation_run_model()
{
	local prompt_file="$1" output_file="$2" activation_run_attempt="${3:-1}" activation_model_rc=0
	# Optional 4th arg: this pass's timeout in seconds (the retry's shared budget).
	local activation_run_timeout="${4:-${ACTIVATION_VERIFY_TIMEOUT_SECS:-1500}}"
	if [ -n "${MOCK_ACTIVATION_VERIFY_JSON:-}" ]; then
		if [ "${activation_run_attempt}" != "1" ] && [ -n "${MOCK_ACTIVATION_VERIFY_RETRY_JSON:-}" ]; then
			printf '%s\n' "${MOCK_ACTIVATION_VERIFY_RETRY_JSON}" > "${output_file}"
		else
			printf '%s\n' "${MOCK_ACTIVATION_VERIFY_JSON}" > "${output_file}"
		fi
		return 0
	else
		model="${ACTIVATION_VERIFY_MODEL:-${WORKFLOW_EDITOR_MODEL:-openai/gpt-6-sol}}"
		reasoning="${ACTIVATION_VERIFY_REASONING:-high}"
		if ! bash "${SUPPORT_DIR}/scripts/write_codex_config.sh" --model "${model}" --reasoning "${reasoning}" \
			--catalog-path "${SUPPORT_DIR}/scripts/codex_model_catalog.json" --project-path "${TARGET_DIR}" >/dev/null 2>&1; then
			return 1
		fi
		# The context carries untrusted text, so the verifier runs in the
		# credential-free, network-isolated container (read-only snapshot of the
		# target's tracked files): no GH_TOKEN, no OpenRouter key and no .git
		# reach it; model calls go through the host-side broker.
		# The ACTIVATION_VERIFY role picks its engine with claude_run_selected
		# from the trusted support checkout: on codex, or when Claude is
		# unavailable (exit 75), it runs the unchanged isolated codex command;
		# the Claude engine runs read-only in the same credential-free container.
		# Without the engine helper the codex command runs as before.
		local activation_engine_helper="${SUPPORT_DIR}/scripts/ai_engine.sh"
		if [ -f "${activation_engine_helper}" ] && [ ! -L "${activation_engine_helper}" ] \
			&& bash -c 'source "$0" >/dev/null 2>&1 && declare -F claude_run_selected >/dev/null' "${activation_engine_helper}" 2>/dev/null; then
			activation_model_rc=0
			(cd "${TARGET_DIR}" && env -u GH_TOKEN -u GITHUB_TOKEN -u TG_BOT_SECRET \
				AI_ENGINE_MODEL_HINT="${model}" AI_ENGINE_EFFORT_HINT="${reasoning}" \
				AI_ENGINE_LABELS="${activation_engine_labels:-${AI_ENGINE_LABELS:-}}" \
				timeout "${activation_run_timeout}" \
				bash -c 'source "$0"; claude_run_selected "$@"' "${activation_engine_helper}" \
				ACTIVATION_VERIFY "${prompt_file}" "${output_file}" "${TARGET_DIR}" --codex-stdio -- \
				bash "${SUPPORT_DIR}/scripts/codex_isolated_exec.sh" run --mode read-only --workdir "${TARGET_DIR}" --reasoning "${reasoning}" -- \
				--ask-for-approval never -c model_verbosity=low exec \
				--skip-git-repo-check --model "${model}" --sandbox read-only 2>"${RUNTIME_DIR}/activation_codex.err") || activation_model_rc=$?
			if [ "${activation_model_rc}" -eq 80 ]; then
				# Claude capacity wait (issue #7370): no codex, no verdict.
				return 80
			fi
		else
			echo "AI_ENGINE_FALLBACK role=ACTIVATION_VERIFY reason=engine_support_missing" >&2
			(cd "${TARGET_DIR}" && env -u GH_TOKEN -u GITHUB_TOKEN -u TG_BOT_SECRET timeout "${activation_run_timeout}" \
				bash "${SUPPORT_DIR}/scripts/codex_isolated_exec.sh" run --mode read-only --workdir "${TARGET_DIR}" --reasoning "${reasoning}" -- \
				--ask-for-approval never -c model_verbosity=low exec \
				--skip-git-repo-check --model "${model}" --sandbox read-only < "${prompt_file}" > "${output_file}" 2>"${RUNTIME_DIR}/activation_codex.err") || true
		fi
	fi
	return 0
}

# Issue #11311: the activation-verify job could not resolve its trusted
# support commit (a support read still failed after its retries), so the
# merge was never graded. Records the ai:operator-step entry
# activation-unverified-pr-<n> and sends one WARNING. Never reads PR title or
# body. Always returns 0.
activation_record_unverified()
{
	local activation_unv_reason="${ACTIVATION_UNVERIFIED_REASON:-}" activation_unv_sha="" activation_unv_run_url=""
	local activation_unv_key activation_unv_steps activation_unv_rc=0 activation_unv_outcome activation_unv_status
	local -a activation_unv_source_args=()
	if ! [[ "${REPOSITORY:-}" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]] || ! [[ "${PR_NUMBER:-}" =~ ^[1-9][0-9]*$ ]]; then
		activation_log "mode=unverified outcome=skip reason=invalid_input"
		return 0
	fi
	[[ "${activation_unv_reason}" =~ ^[a-z_]{1,40}$ ]] || activation_unv_reason="unknown"
	if [[ "${MERGE_SHA:-}" =~ ^[0-9a-f]{40}$ ]]; then
		activation_unv_sha="${MERGE_SHA}"
		activation_unv_source_args=(--source-sha "${activation_unv_sha}")
	fi
	if [ -n "${GITHUB_SERVER_URL:-}" ] && [ -n "${GITHUB_REPOSITORY:-}" ] && [[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ ]]; then
		activation_unv_run_url="${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}"
	fi
	activation_unv_key="activation-unverified-pr-${PR_NUMBER}"
	activation_unv_steps="${RUNTIME_DIR}/activation_unverified_steps.json"
	if ! jq -n --arg pr "${PR_NUMBER}" --arg reason "${activation_unv_reason}" --arg sha "${activation_unv_sha}" --arg run "${activation_unv_run_url}" '
		[{
			title: ("Re-run activation verification for PR #" + $pr),
			instructions: ("The activation-verify job could not resolve its trusted support commit (reason=" + $reason + "), so the merge"
				+ (if $sha != "" then " " + $sha else "" end)
				+ " was never graded. "
				+ (if $reason == "main_unprotected" then "The main branch of shubhodeep1/coding-workflows is not protected, so a re-run fails the same way: restore its branch protection, then re-run" else "Re-run" end)
				+ " the failed activation-verify job"
				+ (if $run != "" then " (" + $run + ")" else "" end)
				+ (if $reason == "main_unprotected" then "" else " once the GitHub API is healthy" end)
				+ ", then tick this step."),
			dormant_until: ""
		}]' > "${activation_unv_steps}" 2>/dev/null; then
		activation_unv_rc=1
		echo "could not write the steps file" > "${RUNTIME_DIR}/operator_step_issue.log"
	else
		PYTHONDONTWRITEBYTECODE=1 python3 "${SUPPORT_DIR}/scripts/operator_step_issue.py" upsert --repo "${REPOSITORY}" --key "${activation_unv_key}" \
			--source "Activation of PR #${PR_NUMBER}" --steps-file "${activation_unv_steps}" "${activation_unv_source_args[@]}" >"${RUNTIME_DIR}/operator_step_issue.log" 2>&1 \
			|| activation_unv_rc=$?
		# Issue #12271: operator_step_issue.py's gh calls never wait for a rate
		# limit, so when the account's core allowance is used up the write
		# fails at once. When the core bucket reports 0 calls left and its
		# reset is no more than GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS away, wait
		# for the reset and run the same upsert (keyed, so idempotent) once
		# more. Unset or non-numeric means 0: no wait, as before, so an older
		# workflow copy with a short step timeout keeps today's behaviour.
		# The reset probe is one core header read (refused, so not charged,
		# when the allowance is used up) with /rate_limit as its fallback.
		if [ "${activation_unv_rc}" -ne 0 ] && [ "${activation_unv_rc}" -ne 3 ]; then
			local activation_unv_wait_cap="${GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS:-0}" activation_unv_probe="" activation_unv_reset="" activation_unv_remaining="" activation_unv_wait=0 activation_unv_now
			[[ "${activation_unv_wait_cap}" =~ ^[0-9]{1,6}$ ]] || activation_unv_wait_cap=0
			if [ "${activation_unv_wait_cap}" -gt 0 ] && declare -F _gh_rate_limit_reset_for_bucket >/dev/null 2>&1; then
				activation_unv_probe="$(_gh_rate_limit_reset_for_bucket core 2>/dev/null || true)"
				read -r activation_unv_reset activation_unv_remaining _ <<< "${activation_unv_probe}" || true
				activation_unv_now="$(date +%s)"
				if [[ "${activation_unv_reset:-}" =~ ^[0-9]{1,12}$ ]] && [ "${activation_unv_remaining:-}" = "0" ] \
					&& [ "${activation_unv_reset}" -gt "${activation_unv_now}" ]; then
					activation_unv_wait=$(( activation_unv_reset - activation_unv_now + 5 ))
					if [ "${activation_unv_wait}" -le "${activation_unv_wait_cap}" ]; then
						activation_log "mode=unverified item=${PR_NUMBER} op=rate_limit_wait wait_secs=${activation_unv_wait}"
						sleep "${activation_unv_wait}"
						activation_unv_rc=0
						PYTHONDONTWRITEBYTECODE=1 python3 "${SUPPORT_DIR}/scripts/operator_step_issue.py" upsert --repo "${REPOSITORY}" --key "${activation_unv_key}" \
							--source "Activation of PR #${PR_NUMBER}" --steps-file "${activation_unv_steps}" "${activation_unv_source_args[@]}" >"${RUNTIME_DIR}/operator_step_issue.log" 2>&1 \
							|| activation_unv_rc=$?
					fi
				fi
			fi
		fi
	fi
	if [ "${activation_unv_rc}" -eq 0 ]; then
		activation_unv_outcome="recorded"
		activation_unv_status="the ai:operator-step entry ${activation_unv_key} was recorded"
	elif [ "${activation_unv_rc}" -eq 3 ]; then
		activation_unv_outcome="recorded_unconfirmed"
		activation_unv_status="the ai:operator-step entry ${activation_unv_key} was posted, but the tracker could not be confirmed open"
		echo "::warning::The ai:operator-step entry for ${activation_unv_key} was posted, but the tracker could not be confirmed open: $(tr '\r\n' '  ' < "${RUNTIME_DIR}/operator_step_issue.log" | cut -c1-300)"
	else
		activation_unv_outcome="record_failed"
		activation_unv_status="the ai:operator-step entry could not be written"
		echo "::warning::Could not update the ai:operator-step issue for ${activation_unv_key}: $(tr '\r\n' '  ' < "${RUNTIME_DIR}/operator_step_issue.log" | cut -c1-300)"
	fi
	[ "${activation_unv_reason}" != "main_unprotected" ] || activation_unv_status+="; restore branch protection on main of shubhodeep1/coding-workflows before re-running"
	_activation_tg_send "Activation UNVERIFIED: ${REPOSITORY} PR #${PR_NUMBER} was not graded (reason=${activation_unv_reason}); ${activation_unv_status}.${activation_unv_run_url:+ Re-run: ${activation_unv_run_url}}" "WARNING"
	activation_log "mode=unverified item=${PR_NUMBER} outcome=${activation_unv_outcome} reason=${activation_unv_reason}"
	return 0
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
	if [ "${1:-}" = "unverified" ]; then
		activation_record_unverified
		exit 0
	fi
	trap activation_no_verdict_exit_guard EXIT
	activation_main "$@"
	trap - EXIT
	exit 0
fi
