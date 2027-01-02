#!/usr/bin/env python3
"""Plan autopilot: audit docs/plans/ unattended and start the next plan.

Run only by the `plan_autopilot` job of .github/workflows/orchestrate_poll.yml
(issue #10091). The poll job makes the job due when PLAN_AUTOPILOT_ENABLED is
`true`, no open ai:orchestrator-tracking project blocks and the
(default-branch SHA, UTC day) cache marker is missing. Since issue #11978 a
project waits, and does not block, when every open sub-issue carries
ai:blocked under an open pipeline hold for an operator step
(`placeholder_retired`) that is at least 24 hours old, with no newer trusted
slash command and no open pull request into its integration branch; at most
MAX_OPEN_PROJECTS projects may be open in total (classify_open_projects).
Since issue #12665 a finished project (ai:validated, no open sub-issue, no
open pull request into its integration branch and a "Final merge complete"
comment by the pipeline login) does not block either and does not count
toward MAX_OPEN_PROJECTS; its plans stay in flight, and the status issue
lists it so a person can close its tracking issue.
There is no manual entry point.

Subcommands, in job order:

  projects  Poll step (not a job step): with open projects and the day's
            marker missing, write proceed=true only when every open project
            is waiting or finished; any error writes proceed=false.
  gate      Re-check that no open project blocks (waiting projects are kept
            in in_flight and waiting_projects, finished ones in in_flight
            and finished_projects) and pick the orchestrate wrapper. Skips
            with save_marker=true for deterministic reasons (no_plans,
            no_orchestrator, project_open, maintenance_pr_open,
            dispatch_pending) and save_marker=false on read_failed, or on a
            project_open verdict built on a failed read. Since issue #12704
            it skips with stale_checkout (save_marker=false) when the
            checked-out commit is not the default branch's tip, and it
            closes the oldest maintenance PR (comment, branch kept) when the
            pipeline login opened it, GitHub reported mergeable=false on two
            gate runs at least MAINTENANCE_CONFLICT_MIN_SECONDS apart on the
            same head SHA (first observation in the state marker under
            maintenance_pr_conflict, save_marker=false while it waits;
            mergeable=null is no observation), every commit is a pipeline or
            github-actions[bot] commit with an autopilot subject and no
            person left a review comment.
            own_maintenance_only (issue #12682): the last audit ran on the
            same UTC day, did not end with recommended_plan_edited, and every
            commit since its SHA belongs to a merged autopilot maintenance
            PR into the default branch.
  collect   Write the model's input bundle (.plan-autopilot/audit_input.json
            in the checkout): the waiting and finished projects
            (open_tracking), open
            pull requests and the decision answers repository members left
            on open ai:plan-decision issues.
  engine    Write the Codex config and resolve the PLAN_AUDIT engine.
  audit     Run the PLAN_AUDIT role in the isolated container
            (scripts/codex_isolated_exec.sh --mode workspace) with no GitHub
            token, then validate its JSON result against RESULT_SCHEMA.
  apply     Check the workspace diff against the path allowlist and the
            result, commit (refresh / archive / sweep), push
            ai/plan-autopilot-<YYYYMMDD>-<sha7>, lint the PR body with
            scripts/lint_pr_body_auto_close.py and open the maintenance PR.
            Since issue #12704 it first drops the audit result (outcome
            skip, reason default_branch_moved: no push, PR, decisions,
            dispatch or marker) when the default branch moved past the
            audited commit with a change under docs/plans/, docs/completed/
            or docs/scripts-pending-removal.md.
  decisions Upsert one ai:plan-decision issue per NEEDS DECISION plan and
            close the ones whose answers this run applied. Unless
            PLAN_AUTOPILOT_AUTO_DECIDE_ENABLED is `false` (issue #10848), it
            also posts or updates one `<!-- ai:auto-decisions:v1 -->` comment
            per decision issue that picks each question's RECOMMENDED option,
            except the human-only questions (funds, trading behaviour, keys,
            wallets, accounts), which wait for a repository member.
  dispatch  Start the recommended plan (or bundle) as one orchestrator
            project with engine=claude, after re-checking that every open
            project is still one the gate saw waiting or finished and still
            is (the same classify_open_projects rule).
  report    Upsert the ai:plan-autopilot status issue (report plus state
            marker), write the job summary and log one PLAN_AUTOPILOT line.

Batching contract (unattended §14). Every read is a REST call through `gh api`
with GH_TOKEN (the GH_PAT); listings follow at most PAGE_CAP pages of 100.
  gate:      one ai:orchestrator-tracking issue listing, one state=open pulls
             listing, one actions/workflows/<wrapper>/runs?per_page=20
             listing (statuses filtered locally), one ai:plan-autopilot
             issue listing (the status issue and its state marker). A
             no_plans / no_orchestrator skip makes only the status-issue
             listing (fail open). With open projects (fewer than
             MAX_OPEN_PROJECTS), one ai:orchestrator-managed issue listing,
             and only when every open sub-issue is ai:blocked: one GET user
             and one comments listing per blocked sub-issue (at most
             MAX_WAIT_COMMENT_READS; above that the project blocks). The
             tracking and pulls listings above are reused. Only when the
             gate would otherwise proceed and the state shows a same-day
             audit at another commit (issue #12682): one compare call, then
             one commits/{sha}/pulls read per commit, at most
             OWN_MAINTENANCE_MAX_COMMITS; a failed read runs the audit.
             Finished check (#12665): only for an ai:validated project with no open
             sub-issue, one GET user (shared with the hold reads) and one
             comments listing per such project; the sub-issue listing also
             runs at MAX_OPEN_PROJECTS or more open when a project carries
             ai:validated (with none, the cap still reads nothing).
             Issue #12704: one git/ref/heads/<default> read only when the
             gate would proceed. With a maintenance PR open whose author is
             set: one GET user and, when that is the pipeline login, one GET
             pulls/{n} (the pulls listing has no mergeable field); the
             pulls/{n}/commits and pulls/{n}/comments listings only on a
             second mergeable=false at least 15 minutes after the first, and
             one PATCH pulls/{n} plus one issue comment only on a close.
  projects:  the same reads as the gate's open-project check, plus one
             tracking re-listing for the bodies and one state=open pulls
             listing, both only when every open sub-issue is ai:blocked or
             an ai:validated project has no open sub-issue (each read at
             most once per check; tracking_issues.json from find_tracking
             has labels but no bodies; a missing file costs one tracking
             listing up front).
  collect:   one ai:plan-decision issue listing, plus one comments listing
             only for decision issues whose comment count changed since the
             state marker recorded it. Auto-decide (#10848) reads the
             auto-decisions comment from that same listing: no new call,
             except one comments listing per decision issue that has
             comments but no auto comment ID on record yet (once).
  apply:     one ai:orchestrator-tracking re-listing (projects started
             during the audit own their plans), one GET /issues/{n} per
             archived plan's Refs issue (at most MAX_REFS_LOOKUPS), the
             lint's own lookups, one PR create, and (#12704) two
             git/ref/heads/<default> reads (before staging and again right
             before the push), each followed by one compare/{sha}...{tip}
             read only when the tip moved; on the first run only (no
             status issue yet) one label create and one status-issue create,
             so the PR body and commits can carry `Refs #N`.
  decisions: one label create per label, one create or edit per decision
             issue, one comment and one close per applied decision. With
             auto-decide on, at most one comment create or edit per decision
             issue (two when the edit of a deleted comment falls back to a
             create), and none when the rendered comment is unchanged.
             A plan asked again within PLAN_AUTOPILOT_DECISION_REASK_HOURS
             of a decision applied for it (state marker, no call) costs at
             most one GET pulls/{n} per applying PR, only when the audit
             base still has the plan as it was before that PR (#12598).
  dispatch:  one ai:orchestrator-tracking re-listing and one wrapper runs
             listing (the idle re-check right before dispatching; with open
             waiting projects, the gate's open-project reads again, with one
             fresh pulls listing), one
             dispatch POST (two on the engine fallback), at most
             RUN_LOOKUPS run listings and, on the engine fallback only, at
             most ENGINE_LABEL_LOOKUPS tracking-issue listings.
  report:    one status-issue create or edit.
No call runs per plan, and no listing is repeated inside a loop. A failed read
fails closed: the run skips (or errors) without saving the cache marker, so a
later poll tick retries; an extra audit or dispatch costs more than a missed
tick.

Outputs go to $GITHUB_OUTPUT; stage results are kept in
$RUNNER_TEMP/plan-autopilot/state.json for the later subcommands.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

LOG_PREFIX = "PLAN_AUTOPILOT"
BRANCH_PREFIX = "ai/plan-autopilot-"
# The exact names branch_name() and run_apply push (base, then -2 / -3).
MAINTENANCE_BRANCH_RE = re.compile(r"ai/plan-autopilot-[0-9]{8}-[0-9a-f]{7}(?:-[23])?")
STATUS_LABEL = "ai:plan-autopilot"
DECISION_LABEL = "ai:plan-decision"
TRACKING_LABEL = "ai:orchestrator-tracking"
ENGINE_LABEL = "ai:engine-claude"
TRACKER_MARKER = "<!-- ai:plan-autopilot-tracker:v1 -->"
STATE_MARKER_PREFIX = "<!-- ai:plan-autopilot-state:v1 "
STATE_MARKER_RE = re.compile(r"<!-- ai:plan-autopilot-state:v1 (\{.{0,60000}?\}) -->", re.S)
DECISION_MARKER_RE = re.compile(r"<!-- ai:plan-decision:v1 plan=(docs/plans/[A-Za-z0-9._-]{1,200}\.md) -->")
PLAN_PATH_RE = re.compile(r"^docs/plans/[A-Za-z0-9._-]{1,200}\.md$")
PLAN_MENTION_RE = re.compile(r"docs/plans/[A-Za-z0-9._-]{1,200}\.md")
TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
PENDING_RUN_STATUSES = frozenset({"queued", "in_progress", "waiting", "requested", "pending"})
# Consumer wrapper first, then this repository's own wrapper.
ORCHESTRATE_WRAPPERS = ("ai-orchestrate.yml", "internal-orchestrate.yml")
LABEL_CONTRACT = {
	STATUS_LABEL: ("5319e7", "Stable status issue for the plan autopilot"),
	DECISION_LABEL: ("fbca04", "Plan the autopilot cannot refresh without a decision"),
}
ROLE = "PLAN_AUDIT"
PAGE_CAP = 10
MAX_REFS_LOOKUPS = 20
RUN_LOOKUPS = 3
ENGINE_LABEL_LOOKUPS = 10
ENGINE_LABEL_WAIT_SECONDS = 60
# A dispatch recorded on the status issue this recently still counts as
# pending even when its run is not listed yet (closes the double-dispatch
# window between the dispatch POST and the run / tracking issue appearing).
DISPATCH_GRACE_SECONDS = 30 * 60
# Issue #12704: an own maintenance PR GitHub reports as not mergeable on two
# gate runs at least this far apart (same head SHA) is closed so the audit can
# run again; the first observation is kept in the status issue's state marker
# under MAINTENANCE_CONFLICT_KEY.
MAINTENANCE_CONFLICT_MIN_SECONDS = 15 * 60
MAINTENANCE_CONFLICT_KEY = "maintenance_pr_conflict"
# Issue #12704: a default-branch commit after the audited SHA that touched one
# of these paths (or REGISTRY_PATH) supersedes the audit result.
SUPERSEDING_PATH_PREFIXES = ("docs/plans/", "docs/completed/")
# GitHub lists at most this many files in a compare response.
COMPARE_FILES_CAP = 300
# The commit subjects run_apply writes (refresh / archive / sweep); the
# conflicting-PR close accepts only commits with one of these first lines
# (author and committer the pipeline login or github-actions[bot]), or the
# review autofix pipeline's own fix commits below.
MAINTENANCE_COMMIT_SUBJECTS = {
	"refresh": "docs(plans): refresh stale plans (plan autopilot)",
	"archive": "docs(plans): archive verified-complete plans (plan autopilot)",
	"sweep": "chore: remove scripts whose removal trigger is met (plan autopilot)",
}
# The review autofix pipeline also commits to the PRs it reviews (the
# maintenance branch is not exempt): scripts/review_commit_changes.sh commits
# "[ai-autofix] apply PR fixes" as claude-bot or codex-bot on the reserved
# .invalid domain, so GitHub links the commit to no account (author and
# committer come back null). Such a commit counts as the pipeline's only when
# both git-level emails are in PIPELINE_FIX_COMMIT_EMAILS and the whole first
# line is PIPELINE_FIX_COMMIT_SUBJECT. A git email can be set by anyone who
# can push to the branch, but push access already implies write access, and
# the exact subject is required as well. ("Apply the review fix to <path>
# (PR #<n>)" from scripts/review_apply_fixes.sh is a command a person runs by
# hand, so it is never accepted.)
PIPELINE_FIX_COMMIT_SUBJECT = "[ai-autofix] apply PR fixes"
PIPELINE_FIX_COMMIT_EMAILS = frozenset({"claude-bot@users.noreply.invalid", "codex-bot@users.noreply.invalid"})
# The review conflict resolver (scripts/review_conflict_prepare.sh,
# scripts/review_conflict_resolve.sh) commits with the same .invalid identity
# and this exact first line; it is accepted under the same email check.
PIPELINE_RESOLVE_COMMIT_SUBJECT = "[ai-merge-resolve] resolve merge conflicts"
# The only inline review comments the pipeline posts are its thread
# resolution replies (scripts/review_resolve_review_threads.sh), which start
# with this marker. Any other review comment by a User account, the pipeline
# login included (it can be a person's account), counts as a person's.
PIPELINE_REVIEW_REPLY_MARKER = "<!-- ai-autofix-review-resolution:"
BOT_COMMIT_LOGIN = "github-actions[bot]"
# The review pipeline's merge-freshness gate (scripts/pr_checks_lib.sh,
# _pr_base_sync_for_fresh_ci) calls PUT pulls/{n}/update-branch, which makes
# GitHub write a verified two-parent merge commit committed by this login,
# authored by the account whose token asked for it, with the first line
# "Merge branch '<default>' into <head ref>". The conflicting-PR close accepts
# such a commit only with all of these properties and the pipeline login as
# author. Residual: the web UI's "Update branch" button or conflict editor
# used from the pipeline login's own account looks the same; the close keeps
# the branch, so it can be undone.
UPDATE_BRANCH_COMMITTER_LOGIN = "web-flow"
SHA_RE = re.compile(r"[0-9a-f]{40}")
# Issue #12682: at most this many commits since the last audit are looked up
# for the own_maintenance_only gate skip; more commits run the audit.
OWN_MAINTENANCE_MAX_COMMITS = 5
AUDIT_TIMEOUT_SECONDS = 75 * 60
DEFAULT_STALE_HOURS = 24
# Issue #12598: a decision the autopilot applied within this many hours is not
# asked again while the plan file is unchanged (0 turns the guard off).
DECISION_REASK_ENV = "PLAN_AUTOPILOT_DECISION_REASK_HOURS"
DEFAULT_DECISION_REASK_HOURS = 72
MAX_DECISION_REASK_HOURS = 720
# Issue #12895: a complete auto-decided answer set forwarded this many hours ago
# and still not applied is logged (outcome=unapplied), re-armed and listed in
# the status report (0 turns the bound off). Default set here (CLAUDE.md §8).
DECISION_UNAPPLIED_ENV = "PLAN_AUTOPILOT_DECISION_UNAPPLIED_HOURS"
DEFAULT_DECISION_UNAPPLIED_HOURS = 48
MAX_DECISION_UNAPPLIED_HOURS = 720
# State-marker fields of one decision issue (issue #12895).
AUTO_FORWARDED_FIELD = "auto_forwarded_at"
AUTO_UNAPPLIED_LOGGED_FIELD = "auto_unapplied_logged_at"
DECISION_LOG_PREFIX = "PLAN_AUTOPILOT_DECISION"
# Issue #12671: one line per stored keyword-guard hold released because the
# current HUMAN_ONLY_GUARD_RE no longer matches its unchanged question.
GUARD_HOLD_LOG_PREFIX = "PLAN_AUTOPILOT_GUARD_HOLD"
# Key in the status-issue state marker: {plan: {issue, pr, closed_at, blob_before, blob_after}}.
RECENT_APPLIED_KEY = "recent_applied_decisions"
RECENT_APPLIED_MAX = 50
# The oldest records are dropped while the rendered state marker is longer than
# this, well under the 60000-char payload cap of STATE_MARKER_RE.
RECENT_APPLIED_MARKER_MAX_CHARS = 50000
MAX_RESULT_BYTES = 2 * 1024 * 1024
MAX_TEXT = 4000
CAPACITY_WAIT_RC = 80
SECRET_ENV = ("GH_TOKEN", "GITHUB_TOKEN", "GH_PAT", "ACTIONS_ID_TOKEN_REQUEST_TOKEN", "ACTIONS_ID_TOKEN_REQUEST_URL")
REGISTRY_PATH = "docs/scripts-pending-removal.md"
INPUT_DIR = ".plan-autopilot"
INPUT_FILE = f"{INPUT_DIR}/audit_input.json"
# The unattended sweep never deletes these, whatever a registry entry names:
# workflow, prompt and agent configuration, and the autopilot itself. The
# allowlist, not the prompt, is the security boundary (the push uses GH_PAT).
PROTECTED_PREFIXES = (".github/", ".claude/", "prompts/", "workflow-templates/", ".git/")
PROTECTED_PATHS = frozenset({"scripts/plan_autopilot.py", REGISTRY_PATH})
PERMANENT_RE = re.compile(r"permanent\s*[\u2014\u2013-]+\s*review annually", re.I)
# Same shapes as scripts/lint_pr_body_auto_close.py: `#N`, `owner/repo#N` and
# the `https://github.com/owner/repo/issues/N` URL form.
AUTO_CLOSE_RE = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b\s*:?\s*(?:(?:[\w.-]+/[\w.-]+)?#\d+|https?://github\.com/[\w.-]+/[\w.-]+/issues/\d+)", re.I)
# A preflight result the model itself reports as not passed. The prompt makes
# `unrunnable` a fail; the apply side refuses it instead of trusting the prompt.
# The failure words are checked only in the verdict, right after `passed:`
# ("passed: FAILED, 2 callers remain", "passed: could not verify ..."), not
# in the evidence prose, so "passed: 0 callers, the script cannot be reached"
# is accepted. `unrunnable`, and wording that says the check itself could not
# be verified or confirmed, are refused anywhere in the result.
PREFLIGHT_NOT_PASSED_RE = re.compile(
	r"^\s*pass(?:ed)?\s*:\s*\W*(?:fail(?:ed|s|ure)?|error(?:ed|s)?|skip(?:ped|s)?|unrunnable|n/?a|not (?:run|pass(?:ed)?|verified|checked|executed|met)|did ?n[o']t|could ?n[o']t|cannot|can't|unable)\b"
	r"|\bunrunnable\b"
	r"|\b(?:could ?n[o']t|cannot|can't|unable to) (?:be )?(?:verif(?:y|ied)|check(?:ed)?|confirm(?:ed)?)\b",
	re.IGNORECASE,
)
# Every preflight result must open with an explicit pass verdict
# (`passed: <evidence>`, as the prompt asks); any other wording is a fail. An
# allow-list, not a list of failure phrasings: "did not pass", "not passed" or
# a trailing "FAILED" can never slip through, and a passing result that says
# "has not run since" is not refused.
# The verdict must be followed by a colon and non-empty evidence, as the
# prompt asks: a bare "pass" (or "Pass-through") carries no evidence.
PREFLIGHT_PASSED_RE = re.compile(r"\s*pass(?:ed)?\s*:\s*\S", re.IGNORECASE)

# Auto-decide for plan decision issues (issue #10848). Only the literal value
# `false` turns it off; any other value (or none) keeps it on.
AUTO_DECIDE_ENV = "PLAN_AUTOPILOT_AUTO_DECIDE_ENABLED"
AUTO_DECIDE_LOG_PREFIX = "PLAN_AUTOPILOT_AUTO_DECIDE"
AUTO_DECIDE_SOURCE = "plan-autopilot"
AUTO_DECIDE_HEADER = "Auto-decided by the plan autopilot (RECOMMENDED options):"
# One entry line auto_decisions._format_entry writes with source plan-autopilot:
# question ID, cleaned question text, pick.
AUTO_ENTRY_RE = re.compile(r"^- \*\*AD-[1-9][0-9]*\*\* \(plan-autopilot, (Q[1-9][0-9]*)\) (.*?) → \*\*([A-Za-z](?:\+[A-Za-z])*)\*\*", re.M)
# A member's `Q2: B` answer line. The upper-case pick must end the line, or
# be followed by a closing `.`/`)` at the end of the line, ` - <reason>` or
# ` (<reason>)`, so prose such as `Q3: A bit later` or `Q2: a decision is
# pending` never counts as choosing option A (auto_decisions.ANSWER_RE is
# stricter still).
MEMBER_ANSWER_RE = re.compile(r"^[ \t]*\*?\*?(Q[1-9][0-9]*)\*?\*?[ \t]*:[ \t]*\*?\*?([A-Z](?:\+[A-Z])*)\*?\*?(?=[ \t]*$|[.)][ \t]*$|[ \t]+[-—–][ \t]|[ \t]*\()", re.M)
QUESTION_ID_RE = re.compile(r"Q[1-9][0-9]*")
# A question header behind a heading or list marker (`### Q2:`, `- Q2:`,
# `1. Q2:`). auto_decisions.QUESTION_RE does not read it, so its options
# would merge into the previous question and it would never be asked or
# required; validation refuses it while auto-decide is on (#10848).
UNREAD_QUESTION_HEADER_RE = re.compile(r"^\s*(?:#{1,6}[ \t]*|[-*+][ \t]+|[0-9]+[.)][ \t]+)(?:>\s*)*\*?\*?Q[0-9]+\*?\*?\s*[:.)]")
# Deterministic safety net next to the model's `human_only` tag: a question
# whose text or options mention funds, trading parameters, keys, wallets or
# accounts is never auto-decided, whatever the model listed. Plan text can
# steer the model; a false positive only leaves a question for a person.
# The idioms "in order to", "edge case", "into account" and "trade-off" never
# mean money and are not matched; every other use of those words still is.
# "routing" counts only in its money-qualified forms (order, trade, payment
# and smart order routing): a bare "routing" in this repository means label
# or work routing (Refs #11851). Those forms come first in the group so the
# reported match names the whole phrase, not just "order" or "trade"; the
# model's `human_only` tag still covers venue routing of orders. A hyphen or
# a plural ("payment-routing", "payments routing") counts as the same form.
HUMAN_ONLY_GUARD_RE = re.compile(
	r"\b(?:(?:smart[\s-]+)?(?:orders?|trades?|payments?)[\s-]+routings?|fund(?:s|ed|ing)?|seed(?:s|ed|ing)?|budgets?|siz(?:e|es|ed|ing)|edges?(?![- ]cases?\b)|hedg(?:e|es|ed|ing)"
	r"|(?<!in )orders?|venues?|ladders?|wallets?|keys?|(?<!into )accounts?|trad(?:e|es|ed|ing)(?!-offs?\b)"
	r"|capital|leverage|positions?|withdraw\w*|deposit\w*|transfer\w*|balances?|treasury|liquidity"
	r"|pric(?:e|es|ed|ing)|spreads?|slippage|margins?|stak(?:e|es|ed|ing)|allocations?|tokens?)\b",
	re.IGNORECASE,
)
# Optional needs_decision fields (absent means []).
NEEDS_DECISION_OPTIONAL: dict[str, Any] = {"human_only": list}

RESULT_KEYS = (
	"classification", "refreshed", "needs_decision", "applied_decisions", "archived",
	"removals", "kept_removals", "recommendation", "summary",
)
# RESULT_SCHEMA v1: the JSON object the PLAN_AUDIT role returns
# (prompts/mode-plan-audit.txt writes the same schema out for the model).
RESULT_SCHEMA: dict[str, Any] = {
	"classification": {"path": str, "status": ("COMPLETE", "PARTIAL", "NOT_IMPLEMENTED"), "freshness": ("CURRENT", "STALE", "n/a"), "evidence": str},
	"refreshed": {"path": str, "stale": str, "changed": str},
	"needs_decision": {"path": str, "questions": str},
	"applied_decisions": {"path": str, "issue": int},
	"archived": {"from": str, "to": str, "refs_issue": int},
	"removals": {"entry_title": str, "script_path": str, "preflight": list},
	"kept_removals": {"entry_title": str, "reason": str},
	"recommendation": {"kind": ("none", "single", "bundle"), "plans": list, "rationale": str},
	"summary": str,
}


class ReadError(Exception):
	"""A GitHub read (or write) failed; callers fail closed."""


class ApplyError(Exception):
	def __init__(self, reason: str, detail: str = ""):
		super().__init__(f"{reason}: {detail}")
		self.reason = reason
		self.detail = detail


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def _now() -> dt.datetime:
	return dt.datetime.now(dt.timezone.utc)


def _iso(value: dt.datetime) -> str:
	return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_ts(value: Any) -> dt.datetime | None:
	if not isinstance(value, str):
		return None
	try:
		return dt.datetime.strptime(value[:20], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
	except ValueError:
		return None


def _sleep(seconds: float) -> None:
	time.sleep(seconds)


def _clean(text: Any, limit: int = MAX_TEXT) -> str:
	"""Untrusted model or issue text, made safe to embed in an issue body."""
	value = str(text or "")
	value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", value)
	value = value.replace("<!--", "&lt;!--").replace("-->", "--&gt;")
	# Break @-mentions so model text never pings anyone.
	value = re.sub(r"@(?=[A-Za-z0-9])", "@\u200b", value)
	return value[:limit]


def _one_line(text: Any, limit: int = 200) -> str:
	return re.sub(r"\s+", " ", _clean(text, limit * 2)).strip()[:limit]


def log_line(outcome: str, reason: str, **fields: Any) -> str:
	parts = [f"{LOG_PREFIX} outcome={outcome}", f"reason={reason or 'none'}"]
	for key, value in fields.items():
		parts.append(f"{key}={value if value not in (None, '') else 'none'}")
	line = " ".join(parts)
	print(line)
	return line


def write_outputs(values: dict[str, Any]) -> None:
	target = os.environ.get("GITHUB_OUTPUT", "")
	lines = [f"{k}={'' if v is None else str(v).replace(chr(10), ' ')}" for k, v in values.items()]
	if target:
		with open(target, "a", encoding="utf-8") as fh:
			fh.write("\n".join(lines) + "\n")
	else:
		for line in lines:
			print(f"output: {line}")


def state_dir() -> Path:
	root = Path(os.environ.get("PLAN_AUTOPILOT_STATE_DIR") or Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir()) / "plan-autopilot")
	root.mkdir(parents=True, exist_ok=True)
	return root


def load_state() -> dict[str, Any]:
	path = state_dir() / "state.json"
	try:
		data = json.loads(path.read_text(encoding="utf-8"))
		return data if isinstance(data, dict) else {}
	except (OSError, ValueError):
		return {}


def save_state(state: dict[str, Any]) -> None:
	path = state_dir() / "state.json"
	tmp = path.with_suffix(".tmp")
	tmp.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
	os.replace(tmp, path)


def stale_hours_from_env(raw: str | None) -> int:
	value = (raw or "").strip()
	if re.fullmatch(r"[1-9][0-9]{0,2}", value) and int(value) <= 720:
		return int(value)
	if value:
		shown = re.sub(r"[^A-Za-z0-9_-]", "", value)[:32]
		print(f"::warning::PLAN_AUTOPILOT_MAINTENANCE_PR_STALE_HOURS is invalid (configured='{shown}'; must be an integer 1-720); using {DEFAULT_STALE_HOURS}.")
	return DEFAULT_STALE_HOURS


def decision_reask_hours_from_env(raw: str | None) -> int:
	"""PLAN_AUTOPILOT_DECISION_REASK_HOURS: an integer 0-720 (0 = guard off); otherwise 72."""
	value = (raw or "").strip()
	if re.fullmatch(r"0|[1-9][0-9]{0,2}", value) and int(value) <= MAX_DECISION_REASK_HOURS:
		return int(value)
	if value:
		shown = re.sub(r"[^A-Za-z0-9_-]", "", value)[:32]
		print(f"::warning::{DECISION_REASK_ENV} is invalid (configured='{shown}'; must be an integer 0-{MAX_DECISION_REASK_HOURS}); using {DEFAULT_DECISION_REASK_HOURS}.")
	return DEFAULT_DECISION_REASK_HOURS


def decision_unapplied_hours_from_env(raw: str | None) -> int:
	"""PLAN_AUTOPILOT_DECISION_UNAPPLIED_HOURS: an integer 0-720 (0 = bound off); otherwise 48 (issue #12895)."""
	value = (raw or "").strip()
	if re.fullmatch(r"0|[1-9][0-9]{0,2}", value) and int(value) <= MAX_DECISION_UNAPPLIED_HOURS:
		return int(value)
	if value:
		shown = re.sub(r"[^A-Za-z0-9_-]", "", value)[:32]
		print(f"::warning::{DECISION_UNAPPLIED_ENV} is invalid (configured='{shown}'; must be an integer 0-{MAX_DECISION_UNAPPLIED_HOURS}); using {DEFAULT_DECISION_UNAPPLIED_HOURS}.")
	return DEFAULT_DECISION_UNAPPLIED_HOURS


def _valid_marker_ts(raw: Any, now: dt.datetime) -> dt.datetime | None:
	"""A state-marker timestamp, or None when malformed or more than 5 minutes ahead (issue #12895).

	The marker is untrusted: a forged future value is dropped, so it can neither
	hold the unapplied line back nor repeat it.
	"""
	stamp = _parse_ts(raw)
	if stamp is None or stamp > now + dt.timedelta(minutes=5):
		return None
	return stamp


def _unapplied_since(entry: Any, now: dt.datetime, hours: int) -> dt.datetime | None:
	"""When a complete auto answer set was first forwarded, if that is at least ``hours`` ago and not refused."""
	if hours <= 0 or not isinstance(entry, dict) or entry.get("auto_refused"):
		return None
	forwarded_at = _valid_marker_ts(entry.get(AUTO_FORWARDED_FIELD), now)
	if forwarded_at is None or now - forwarded_at < dt.timedelta(hours=hours):
		return None
	return forwarded_at


def valid_repo(repo: str) -> bool:
	return bool(re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", repo or ""))


def valid_branch(name: str) -> bool:
	return bool(re.fullmatch(r"[A-Za-z0-9._/-]{1,200}", name or "")) and ".." not in name


# --------------------------------------------------------------------------
# Auto-decide helpers (issue #10848)
# --------------------------------------------------------------------------

_AUTO_DECISIONS_CACHE: dict[str, Any] = {}


def auto_decide_enabled() -> bool:
	return os.environ.get(AUTO_DECIDE_ENV, "true").strip().lower() != "false"


def _auto_decisions_module() -> Any:
	"""scripts/auto_decisions.py next to this script, loaded once; None when it cannot load.

	The job runs `python3 -I`, which keeps the script directory off sys.path,
	so a plain import would not find it. Callers treat None as auto-decide off.
	"""
	if "module" in _AUTO_DECISIONS_CACHE:
		return _AUTO_DECISIONS_CACHE["module"]
	module = None
	try:
		spec = importlib.util.spec_from_file_location("plan_autopilot_auto_decisions", Path(__file__).resolve().parent / "auto_decisions.py")
		if spec is None or spec.loader is None:
			raise ImportError("no loader")
		module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(module)
	except Exception as exc:  # any load failure turns auto-decide off for this run
		print(f"::warning::plan autopilot: scripts/auto_decisions.py could not be loaded ({type(exc).__name__}); auto-decide is off this run.")
		module = None
	_AUTO_DECISIONS_CACHE["module"] = module
	return module


def _guard_terms(parsed: dict[str, Any], raw_text: str = "") -> dict[str, str]:
	"""Q-ID -> the first HUMAN_ONLY_GUARD_RE match for each guard-held question; no GitHub call.

	Each question's full raw block (when raw_text is given) is checked first,
	then the parsed question and option texts. The term is lowercased with
	whitespace collapsed, so the decision issue can name what held it.
	"""
	terms: dict[str, str] = {}
	helper = _auto_decisions_module() if raw_text else None
	if helper is not None:
		for qid, block in _question_raw_blocks(helper, raw_text)[0].items():
			match = HUMAN_ONLY_GUARD_RE.search(block)
			if match:
				terms[qid] = " ".join(match.group(0).lower().split())
	for decision in parsed.get("decisions") or []:
		qid = str(decision["qid"])
		if qid in terms:
			continue
		texts = [str(decision.get("question") or "")]
		texts += [str(o.get("text") or "") for o in (decision.get("picked") or []) + (decision.get("alternatives") or [])]
		for text in texts:
			match = HUMAN_ONLY_GUARD_RE.search(text)
			if match:
				terms[qid] = " ".join(match.group(0).lower().split())
				break
	return terms


def _human_only_set(parsed: dict[str, Any], declared: list[str], raw_text: str = "") -> set[str]:
	"""Questions never auto-decided: the model's tag, questions without a pick, and guard matches.

	raw_text, when given, is the question text the parse came from: the guard
	also runs on each question's full block, because the parsed question and
	option texts are cut at 400 characters and skip continuation lines.
	"""
	human = {q for q in declared if isinstance(q, str)}
	human.update(str(q) for q in parsed.get("undecided") or [])
	human.update(_guard_terms(parsed, raw_text))
	for decision in parsed.get("decisions") or []:
		# A combined pick ("A+B") or a Q-ID the answer regexes cannot read
		# back (Q0, Q01) is never auto-decided.
		if len(decision.get("picked") or []) != 1 or not QUESTION_ID_RE.fullmatch(str(decision["qid"])):
			human.add(str(decision["qid"]))
	return human


def _question_raw_blocks(helper: Any, text: str) -> tuple[dict[str, str], dict[str, int]]:
	"""Full, uncut text per Q-ID and header count per Q-ID.

	Split the way auto_decisions._question_blocks splits (a question header
	starts a block; every later line, option or not, belongs to it), but
	without its 400-character cut, so the keyword guard sees every word and
	a repeated header is counted instead of merged.
	"""
	raw: dict[str, list[str]] = {}
	headers: dict[str, int] = {}
	current = None
	for line in str(text or "").splitlines():
		question = helper.QUESTION_RE.match(line)
		if question and not helper.OPTION_RE.match(line):
			current = f"Q{question.group(1)}"
			headers[current] = headers.get(current, 0) + 1
		if current is not None:
			raw.setdefault(current, []).append(line)
	return {q: "\n".join(lines) for q, lines in raw.items()}, headers


def _unchanged_question_ids(old_text: str, new_text: str, ids: list[str]) -> list[str]:
	"""IDs from `ids` whose full question block reads the same in both question texts (#10848)."""
	helper = _auto_decisions_module()
	if helper is None or not old_text:
		return []
	old_blocks = _question_raw_blocks(helper, old_text)[0]
	new_blocks = _question_raw_blocks(helper, new_text)[0]
	return [q for q in ids if q in old_blocks and old_blocks[q].strip() == new_blocks.get(q, "").strip()]


def _question_order(parsed: dict[str, Any]) -> list[str]:
	"""Q-IDs in the order the questions appear (decisions and undecided interleaved)."""
	ids = [str(d["qid"]) for d in parsed.get("decisions") or []] + [str(q) for q in parsed.get("undecided") or []]
	return sorted(set(ids), key=lambda q: int(q[1:]))


def auto_log_line(path: str, number: Any, decided: int, human_only: int, outcome: str) -> str:
	line = f"{AUTO_DECIDE_LOG_PREFIX} plan={path} issue={number or 'none'} decided={decided} human_only={human_only} outcome={outcome}"
	print(line)
	return line


def decision_log_line(outcome: str, reason: str, plan: str, issue: Any) -> str:
	"""Issue #12598: one line per needs_decision plan that has a recently applied decision."""
	line = f"{DECISION_LOG_PREFIX} outcome={outcome} reason={reason or 'none'} plan={plan} issue={issue or 'none'}"
	print(line)
	return line


def guard_hold_log_line(plan: str, issue: Any, qid: str) -> str:
	"""Issue #12671: one line per guard-only hold released after the guard stopped matching."""
	line = f"{GUARD_HOLD_LOG_PREFIX} outcome=released plan={plan} issue={issue or 'none'} qid={qid}"
	print(line)
	return line


def _released_guard_holds(body: str, stored_guard: list[str], model_tagged: Any, member_qids: Any) -> list[str]:
	"""Stored guard-only holds the current keyword guard no longer matches (issue #12671); no GitHub call.

	stored_guard holds Q-IDs recorded in guard_hold_ids: questions held only
	because HUMAN_ONLY_GUARD_RE matched them. One is released when the guard
	in the current code does not match the current question text, the model
	did not tag it human_only in this run, and no member answered it. The
	model tag (#10848) and member answers stay sticky. With auto-decide off
	or the helper missing nothing is released (fail closed).
	"""
	if not stored_guard or not auto_decide_enabled():
		return []
	helper = _auto_decisions_module()
	if helper is None:
		return []
	body_questions = decision_questions(body)
	current = _guard_terms(helper.parse_questions(body_questions), body_questions)
	tagged = {str(q) for q in (model_tagged or [])}
	members = {str(q) for q in member_qids} if isinstance(member_qids, list) else set()
	return [q for q in dict.fromkeys(stored_guard) if q not in current and q not in tagged and q not in members]


# --------------------------------------------------------------------------
# GitHub access
# --------------------------------------------------------------------------

def gh_api(path: str, method: str = "GET", body: Any = None) -> Any:
	"""One `gh api` call. Raises ReadError on any failure; never logs a token."""
	cmd = ["gh", "api", "-X", method, "-H", "Accept: application/vnd.github+json", path]
	stdin = None
	if body is not None:
		cmd += ["--input", "-"]
		stdin = json.dumps(body)
	try:
		proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=120)
	except (OSError, subprocess.SubprocessError) as exc:
		raise ReadError(f"{method} {path.split('?')[0]}: {type(exc).__name__}") from None
	if proc.returncode != 0:
		detail = (proc.stdout or "")[-600:] + " " + (proc.stderr or "")[-600:]
		raise ReadError(f"{method} {path.split('?')[0]}: rc={proc.returncode} {detail.strip()}")
	text = (proc.stdout or "").strip()
	if not text:
		return None
	try:
		return json.loads(text)
	except ValueError:
		raise ReadError(f"{method} {path.split('?')[0]}: response was not JSON") from None


def gh_list(path: str) -> list[dict[str, Any]]:
	"""Read a listing to its last page (at most PAGE_CAP pages of 100)."""
	items: list[dict[str, Any]] = []
	sep = "&" if "?" in path else "?"
	for page in range(1, PAGE_CAP + 1):
		chunk = gh_api(f"{path}{sep}per_page=100&page={page}")
		if not isinstance(chunk, list):
			raise ReadError(f"GET {path.split('?')[0]}: listing was not an array")
		items.extend(x for x in chunk if isinstance(x, dict))
		if len(chunk) < 100:
			return items
	raise ReadError(f"GET {path.split('?')[0]}: listing truncated at {PAGE_CAP} pages")


def read_default_branch_tip(repo: str, branch: str) -> str:
	"""Issue #12704: the default branch's current tip SHA (one call).

	Raises ReadError unless the ref resolves to a 40-hex commit SHA, so a
	caller never builds a path from an unvalidated value.
	"""
	if not valid_branch(branch):
		raise ReadError("default branch name is not valid")
	ref = gh_api(f"repos/{repo}/git/ref/heads/{branch}")
	sha = str(((ref or {}).get("object") or {}).get("sha") or "") if isinstance(ref, dict) else ""
	if not SHA_RE.fullmatch(sha):
		raise ReadError(f"GET repos/{repo}/git/ref/heads/{branch}: no commit SHA in the response")
	return sha


def trusted(item: dict[str, Any]) -> bool:
	return str(item.get("author_association") or "") in TRUSTED_ASSOCIATIONS


def find_status_issue(issues: list[dict[str, Any]]) -> dict[str, Any] | None:
	for issue in issues:
		if issue.get("pull_request") or not trusted(issue):
			continue
		if TRACKER_MARKER in str(issue.get("body") or ""):
			return issue
	return None


def parse_state_marker(body: str) -> dict[str, Any]:
	match = STATE_MARKER_RE.search(body or "")
	if not match:
		return {}
	try:
		data = json.loads(match.group(1))
	except ValueError:
		return {}
	return data if isinstance(data, dict) else {}


def render_state_marker(data: dict[str, Any]) -> str:
	payload = json.dumps(data, sort_keys=True, separators=(",", ":"))
	payload = payload.replace("--", "-\\u002d")
	return f"{STATE_MARKER_PREFIX}{payload} -->"


def select_wrapper(workdir: Path) -> str:
	for name in ORCHESTRATE_WRAPPERS:
		candidate = workdir / ".github" / "workflows" / name
		if candidate.is_file() and not candidate.is_symlink():
			return name
	return ""


def list_plans(workdir: Path) -> list[str]:
	root = workdir / "docs" / "plans"
	if not root.is_dir() or root.is_symlink():
		return []
	return sorted(f"docs/plans/{p.name}" for p in root.glob("*.md") if p.is_file() and not p.is_symlink())


def in_flight_plans(tracking: list[dict[str, Any]]) -> list[str]:
	found: set[str] = set()
	for issue in tracking:
		text = f"{issue.get('title') or ''}\n{issue.get('body') or ''}"
		found.update(PLAN_MENTION_RE.findall(text))
	return sorted(found)


# --------------------------------------------------------------------------
# Waiting projects (issue #11978)
# --------------------------------------------------------------------------
# An open orchestrator project that only waits on something outside the
# pipeline (an operator step) no longer stops the autopilot. Anything the
# helper below cannot prove, including a failed or truncated read, keeps
# today's rule: the project blocks.

MANAGED_LABEL = "ai:orchestrator-managed"
BLOCKED_LABEL = "ai:blocked"
# At most this many open projects in total; with this many open, every one blocks.
MAX_OPEN_PROJECTS = 3
PROJECT_WAIT_MIN_HOURS = 24
MAX_WAIT_COMMENT_READS = 20
WAIT_LOG_PREFIX = "PLAN_AUTOPILOT_PROJECT_WAIT"
# The only hold kind scripts/unblock_ledger.py records for a wait outside this
# repository's pipeline. No kind encodes another repository in its ref today
# (HOLD_MARKER_RE / hold_ref), so no other kind counts as external.
EXTERNAL_HOLD_KINDS = ("placeholder_retired",)
# A sub-issue's `- Tracking issue: #<n>` body line, plain or bold
# (`- **Tracking issue:** #<n>`, written by scripts/workflow_failure_heal.py
# on heal issues that carry ai:orchestrator-managed); the same alternation as
# TRACKING_ISSUE_LINE_RE in scripts/orchestrate_lib.py. A sub-issue this
# misses would be left out of the blocked-label check.
# Like TRACKING_ISSUE_LINE_RE, the line must end after the number, and
# `[ \t]*` keeps a match on one line; `\r?` accepts a CRLF body (web-edited
# issues), which TRACKING_ISSUE_LINE_RE's trailing `\s*$` accepts too.
SUBISSUE_TRACKING_RE = re.compile(r"^[ \t]*(?:-[ \t]*)?(?:\*\*Tracking issue:\*\*|Tracking issue:)[ \t]*#([0-9]{1,10})[ \t]*\r?$", re.MULTILINE)
# Copies of INTEGRATION_BRANCH_LINE_RE and TARGET_BRANCH_LINE_RE in
# scripts/orchestrate_lib.py; copied, not imported, because the job runs
# `python3 -I`, which keeps the script directory off sys.path.
PROJECT_INTEGRATION_LINE_RE = re.compile(
	r"^\s*(?:-\s*)?(?:\*\*Integration branch:\*\*|Integration branch:)\s*`?\s*([^`\n]+?)\s*`?\s*$",
	re.MULTILINE,
)
PROJECT_TARGET_LINE_RE = re.compile(
	r"^\s*(?:-\s*)?(?:\*\*Target branch:\*\*|Target branch:)\s*(?:`\s*([^`\n]+?)\s*`(?:\s.*)?|([^`\s]+))\s*$",
	re.MULTILINE,
)
# Issue #12665: a merged and validated project whose tracking issue is still
# open (its activation check ended without a verdict) is "finished": it does
# not block and does not count toward MAX_OPEN_PROJECTS. The label is set by
# the validation phase; the heading is the first line of the comment
# post_tracking_comment writes in scripts/orchestrate_poll_process.sh after
# the final squash merge ("## ✅ Final merge complete"). Only the first line of
# a comment by the pipeline login counts; a quote further down does not.
VALIDATED_LABEL = "ai:validated"
FINAL_MERGE_COMMENT_RE = re.compile(r"^##[ \t]*(?:\u2705\ufe0f?[ \t]*)?Final merge complete[ \t]*\r?$")
# Fixed reason codes of the PLAN_AUTOPILOT_PROJECT_WAIT line.
PROJECT_WAIT_REASONS = frozenset({
	"waiting_external", "open_cap", "no_open_subissue", "subissue_not_blocked",
	"integration_pr_open", "integration_branch_unknown", "read_capped", "read_failed",
	"ledger_unavailable", "no_hold", "hold_ended", "hold_not_external", "hold_resumed",
	"hold_too_young", "tracking_changed", "unchecked", "project_complete",
})
# A verdict built on these could change on a retry: the gate keeps the marker unsaved.
PROJECT_WAIT_RETRY_REASONS = frozenset({"read_failed", "ledger_unavailable", "tracking_changed"})
SLASH_COMMAND_RE = re.compile(r"/[A-Za-z]")

_UNBLOCK_LEDGER_CACHE: dict[str, Any] = {}


def _as_int(value: Any) -> int:
	try:
		return int(value)
	except (TypeError, ValueError):
		return 0


def _unblock_ledger_module() -> Any:
	"""scripts/unblock_ledger.py next to this script, loaded once; None when it cannot load.

	Mirrors _auto_decisions_module. Callers treat None as "every open project blocks".
	"""
	if "module" in _UNBLOCK_LEDGER_CACHE:
		return _UNBLOCK_LEDGER_CACHE["module"]
	module = None
	try:
		spec = importlib.util.spec_from_file_location("plan_autopilot_unblock_ledger", Path(__file__).resolve().parent / "unblock_ledger.py")
		if spec is None or spec.loader is None:
			raise ImportError("no loader")
		module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(module)
		if not callable(getattr(module, "parse_holds", None)):
			raise ImportError("parse_holds missing")
	except Exception as exc:  # any load failure means no project counts as waiting
		print(f"::warning::plan autopilot: scripts/unblock_ledger.py could not be loaded ({type(exc).__name__}); every open project counts as blocking.")
		module = None
	_UNBLOCK_LEDGER_CACHE["module"] = module
	return module


def _hold_resumed_since(comments: list[dict[str, Any]], login: str, hold_at: dt.datetime) -> bool:
	"""Port of unblock_hold_resumed_since (scripts/unblock_judge.sh).

	True when a comment newer than the hold, by the pipeline login or an
	OWNER / MEMBER / COLLABORATOR, opens with a slash command. A trusted slash
	command with an unreadable time counts as newer (blocking is the safe side).
	"""
	for comment in comments:
		if not isinstance(comment, dict):
			continue
		user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
		if not ((login and str(user.get("login") or "") == login) or trusted(comment)):
			continue
		if not SLASH_COMMAND_RE.match(str(comment.get("body") or "").lstrip()):
			continue
		created = _parse_ts(comment.get("created_at"))
		if created is None or created > hold_at:
			return True
	return False


def _project_integration_branch(issue: dict[str, Any], default_branch: str) -> str:
	"""The project's integration branch from its tracking body; "" when unknown or the default branch."""
	body = str(issue.get("body") or "")
	branch = ""
	match = PROJECT_INTEGRATION_LINE_RE.search(body)
	if match:
		branch = match.group(1).strip()
	else:
		match = PROJECT_TARGET_LINE_RE.search(body)
		if match:
			branch = (match.group(1) or match.group(2) or "").strip()
	# No branch line means the default branch (extract_integration_branch in
	# scripts/orchestrate_lib.py; build_tracking_issue_body writes the line
	# only when a branch exists), so the project blocks.
	if not branch or branch in (default_branch, "(default branch)") or not valid_branch(branch):
		return ""
	return branch


def _issue_label_names(issue: dict[str, Any]) -> set[str]:
	"""Label names of an issue: objects with a `name` (REST, `gh --json labels`) or plain strings.

	A missing or malformed `labels` value gives no names (the blocking side).
	"""
	labels = issue.get("labels") if isinstance(issue, dict) else None
	if not isinstance(labels, list):
		return set()
	names: set[str] = set()
	for lab in labels:
		name = lab.get("name") if isinstance(lab, dict) else lab
		if isinstance(name, str) and name:
			names.add(name)
	return names


_COMMENT_SIGNATURE_CACHE: dict[str, Any] = {}


def _comment_signature_module() -> Any:
	"""scripts/comment_signature.py next to this script, loaded once; None when it cannot load.

	Mirrors _unblock_ledger_module. None means a signed comment stays an
	unverified `github-actions[bot]` comment (the blocking side).
	"""
	if "module" in _COMMENT_SIGNATURE_CACHE:
		return _COMMENT_SIGNATURE_CACHE["module"]
	module = None
	try:
		spec = importlib.util.spec_from_file_location("plan_autopilot_comment_signature", Path(__file__).resolve().parent / "comment_signature.py")
		if spec is None or spec.loader is None:
			raise ImportError("no loader")
		module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(module)
		if not callable(getattr(module, "normalize_comment", None)):
			raise ImportError("normalize_comment missing")  # noqa: TRY004 - caught below as a load failure
	except Exception as exc:  # noqa: BLE001 - any load failure leaves signed comments unverified
		print(f"::warning::plan autopilot: scripts/comment_signature.py could not be loaded ({type(exc).__name__}); signed comments stay unverified.")
		module = None
	_COMMENT_SIGNATURE_CACHE["module"] = module
	return module


def _verified_comment(comment: dict[str, Any], repo: str, number: int) -> dict[str, Any]:
	"""A signed job-token comment as the signing (PAT) login wrote it; anything else unchanged.

	Signed comments (scripts/comment_signature.py) are posted as
	`github-actions[bot]` and name the real login only in their signature
	line; post_tracking_comment's final-merge comment is signed that way when
	the poller signs comments. With AI_COMMENT_SIGNING_SECRET set, the
	signature is verified (and bound to the issue whose comments were listed:
	`issue_url` is set to it, so a signature for another issue fails); without the secret, a
	missing module or an invalid signature the comment stays a bot comment,
	which never counts. No API call.
	"""
	user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
	secret = os.environ.get("AI_COMMENT_SIGNING_SECRET", "")
	if not secret or user.get("login") != "github-actions[bot]":
		return comment
	module = _comment_signature_module()
	if module is None:
		return comment
	bound = dict(comment)
	if repo and number > 0:
		bound["issue_url"] = f"https://api.github.com/repos/{repo}/issues/{number}"
	try:
		normalized = module.normalize_comment(bound, secret)
	except Exception:  # noqa: BLE001 - an unexpected shape stays unverified
		return comment
	return normalized if isinstance(normalized, dict) else comment


def _final_merge_commented(comments: list[dict[str, Any]], login: str, repo: str = "", number: int = 0) -> bool:
	"""True when a comment by the pipeline login opens with the final-merge heading (#12665).

	A validly signed job-token comment counts as written by its signing
	login (_verified_comment); an unsigned or unverified bot comment does not.
	"""
	if not login:
		return False
	for comment in comments:
		if not isinstance(comment, dict):
			continue
		comment = _verified_comment(comment, repo, number)
		user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
		if str(user.get("login") or "") != login:
			continue
		first = str(comment.get("body") or "").lstrip().split("\n", 1)[0]
		if FINAL_MERGE_COMMENT_RE.match(first):
			return True
	return False


def classify_open_projects(repo: str, tracking: list[dict[str, Any]], now: dt.datetime, prs: list[dict[str, Any]] | None = None, default_branch: str | None = None) -> dict[str, Any]:
	"""Sort the open tracking issues into waiting, finished and blocking projects (issues #11978, #12665).

	A project is waiting only when it has an open sub-issue, every open
	sub-issue carries ai:blocked, the newest pipeline-login hold marker of
	each is open (not done / expired), external (EXTERNAL_HOLD_KINDS), not
	resumed by a newer trusted slash command and at least
	PROJECT_WAIT_MIN_HOURS old, and no open pull request targets the
	project's integration branch.

	A project is finished (issue #12665: merged and validated, tracking issue
	still open) only when its tracking issue carries ai:validated, it has no
	open sub-issue, its integration branch is known (not the default branch)
	and no open pull request targets it, and a comment by the pipeline login
	opens with the "Final merge complete" heading. A candidate that misses a
	condition keeps today's no_open_subissue reason; a failed read gives
	read_failed. Finished projects do not count toward MAX_OPEN_PROJECTS.

	Anything else, including a failed or truncated read, is blocking. With
	MAX_OPEN_PROJECTS or more open and none carrying ai:validated, every
	project blocks (open_cap) and nothing is read; otherwise only the
	projects that are not finished count toward the cap.

	Returns {"proceed", "read_failed", "projects": [{"number", "title",
	"plans", "verdict", "reason", "holds": [{"item", "kind", "ref", "since"}]}]}
	and prints one PLAN_AUTOPILOT_PROJECT_WAIT line per open project
	(verdict waiting, finished or blocking).

	Reads (only as far as needed, stopping at the first blocking stage): one
	ai:orchestrator-managed issue listing; then, only for an ai:validated
	project with no open sub-issue, one tracking re-listing when an entry has
	no body, one state=open pulls listing when `prs` is None, one GET user
	and one comments listing per such project; then, only when every open
	sub-issue of every project that is not finished is blocked, the same
	tracking re-listing, pulls listing and GET user (each read at most once
	per call) and one comments listing per blocked sub-issue (at most
	MAX_WAIT_COMMENT_READS in total; above that, read_capped).
	"""
	default_branch = default_branch or _default_branch()
	projects: list[dict[str, Any]] = []
	for issue in tracking:
		projects.append({
			"number": _as_int(issue.get("number")),
			"title": _one_line(issue.get("title"), 200),
			"plans": in_flight_plans([issue]),
			"verdict": "blocking",
			"reason": "",
			"holds": [],
		})
	by_number = {p["number"]: p for p in projects}

	def mark(reason: str) -> None:
		for project in projects:
			if not project["reason"]:
				project["reason"] = reason

	def finish() -> dict[str, Any]:
		mark("unchecked")
		for project in projects:
			if project["reason"] not in PROJECT_WAIT_REASONS:
				project["reason"] = "unchecked"
			if project["reason"] == "waiting_external":
				project["verdict"] = "waiting"
			elif project["reason"] == "project_complete":
				project["verdict"] = "finished"
			else:
				project["verdict"] = "blocking"
			if project["verdict"] != "waiting":
				project["holds"] = []
			print(f"{WAIT_LOG_PREFIX} tracking={project['number']} verdict={project['verdict']} reason={project['reason']}")
		return {
			"proceed": all(p["verdict"] in ("waiting", "finished") for p in projects),
			"read_failed": any(p["reason"] in PROJECT_WAIT_RETRY_REASONS for p in projects),
			"projects": projects,
		}

	# Each shared read runs at most once per call; the finished check and the
	# waiting check below reuse it (issue #12665).
	shared: dict[str, Any] = {}

	def tracking_bodies() -> dict[int, dict[str, Any]] | None:
		"""Tracking entries with bodies by number; None when the open set changed. Raises ReadError."""
		if "bodies" not in shared:
			bodies = {p["number"]: issue for p, issue in zip(projects, tracking)}
			if any(issue.get("body") is None for issue in tracking):
				fresh = [t for t in gh_list(f"repos/{repo}/issues?labels={TRACKING_LABEL}&state=open") if not t.get("pull_request")]
				if {_as_int(t.get("number")) for t in fresh} != set(by_number) or len(fresh) != len(by_number):
					shared["bodies"] = None
					return None
				bodies = {_as_int(t.get("number")): t for t in fresh}
				for number, project in by_number.items():
					project["plans"] = in_flight_plans([bodies[number]])
			shared["bodies"] = bodies
		return shared["bodies"]

	def open_base_refs() -> set[str]:
		"""Base refs of the open pull requests. Raises ReadError."""
		if "base_refs" not in shared:
			listing = prs if prs is not None else gh_list(f"repos/{repo}/pulls?state=open")
			shared["base_refs"] = {str((p.get("base") or {}).get("ref") or "") for p in listing if isinstance(p, dict)}
		return shared["base_refs"]

	def pipeline_login() -> str:
		"""The login of the token's user; "" when the read failed (blocking)."""
		if "login" not in shared:
			try:
				user = gh_api("user")
			except ReadError as exc:
				print(f"::warning::plan autopilot pipeline login read failed: {_one_line(exc, 300)}")
				user = None
			shared["login"] = str(user.get("login") or "") if isinstance(user, dict) else ""
		return shared["login"]

	if any(p["number"] <= 0 for p in projects) or len(by_number) != len(projects):
		mark("read_failed")
		return finish()
	# a2. Label pre-filter (no call): only an ai:validated project can be finished.
	validated = {p["number"] for p, issue in zip(projects, tracking) if VALIDATED_LABEL in _issue_label_names(issue)}
	if len(projects) >= MAX_OPEN_PROJECTS and not validated:
		mark("open_cap")
		return finish()
	if not projects:
		# Idle path: no open project, so nothing blocks (proceed is all([]) == True).
		return finish()
	# b. Sub-issues: one listing, mapped by their `- Tracking issue: #<n>` line.
	try:
		managed = gh_list(f"repos/{repo}/issues?labels={MANAGED_LABEL}&state=open")
	except ReadError as exc:
		print(f"::warning::plan autopilot sub-issue listing failed: {_one_line(exc, 300)}")
		mark("read_failed")
		return finish()
	subs: dict[int, list[dict[str, Any]]] = {n: [] for n in by_number}
	for issue in managed:
		if issue.get("pull_request"):
			continue
		labels = {str(lab.get("name") or "") for lab in issue.get("labels") or [] if isinstance(lab, dict)}
		if TRACKING_LABEL in labels:
			continue
		match = SUBISSUE_TRACKING_RE.search(str(issue.get("body") or ""))
		if match and int(match.group(1)) in subs and _as_int(issue.get("number")) > 0:
			subs[int(match.group(1))].append(issue)
	# c. Labels. An ai:validated project with no open sub-issue is a finished candidate.
	candidates: list[int] = []
	for number, project in by_number.items():
		if not subs[number]:
			if number in validated:
				candidates.append(number)
			else:
				project["reason"] = "no_open_subissue"
		elif any(BLOCKED_LABEL not in {str(lab.get("name") or "") for lab in s.get("labels") or [] if isinstance(lab, dict)} for s in subs[number]):
			project["reason"] = "subissue_not_blocked"
	# c2. Finished check (issue #12665), only for the candidates.
	if candidates:
		try:
			bodies = tracking_bodies()
			if bodies is None:
				mark("tracking_changed")
				return finish()
			base_refs = open_base_refs()
		except ReadError as exc:
			print(f"::warning::plan autopilot finished-project read failed: {_one_line(exc, 300)}")
			for number in candidates:
				by_number[number]["reason"] = "read_failed"
		else:
			if len(candidates) > MAX_WAIT_COMMENT_READS:
				# Bounded like the hold reads: too many candidates read
				# nothing and block (the outcome before issue #12665).
				for number in candidates:
					by_number[number]["reason"] = "read_capped"
				candidates = []
			for number in candidates:
				project = by_number[number]
				entry = bodies[number]
				branch = _project_integration_branch(entry, default_branch)
				if VALIDATED_LABEL not in _issue_label_names(entry) or not branch or branch in base_refs:
					project["reason"] = "no_open_subissue"
					continue
				login = pipeline_login()
				if not login:
					project["reason"] = "read_failed"
					continue
				try:
					comments = gh_list(f"repos/{repo}/issues/{number}/comments")
				except ReadError as exc:
					print(f"::warning::plan autopilot final-merge comment read failed for #{number}: {_one_line(exc, 300)}")
					project["reason"] = "read_failed"
					continue
				project["reason"] = "project_complete" if _final_merge_commented(comments, login, repo, number) else "no_open_subissue"
	# c3. The cap counts only the projects that are not finished.
	active = [p for p in projects if p["reason"] != "project_complete"]
	if len(active) >= MAX_OPEN_PROJECTS:
		for project in active:
			if project["reason"] not in PROJECT_WAIT_RETRY_REASONS:
				project["reason"] = "open_cap"
		return finish()
	# d. Comments are read only when every open sub-issue of every project
	# that is not finished is blocked.
	if not active or any(p["reason"] for p in active):
		return finish()
	# e. Tracking bodies (the poll's listing has none) and integration pull requests.
	try:
		bodies = tracking_bodies()
		if bodies is None:
			mark("tracking_changed")
			return finish()
		base_refs = open_base_refs()
	except ReadError as exc:
		print(f"::warning::plan autopilot open-project read failed: {_one_line(exc, 300)}")
		mark("read_failed")
		return finish()
	for project in active:
		branch = _project_integration_branch(bodies[project["number"]], default_branch)
		if not branch:
			project["reason"] = "integration_branch_unknown"
		elif branch in base_refs:
			project["reason"] = "integration_pr_open"
	if any(p["reason"] for p in active):
		return finish()
	# f. Bounded comment reads.
	if sum(len(subs[p["number"]]) for p in active) > MAX_WAIT_COMMENT_READS:
		mark("read_capped")
		return finish()
	# g. The ledger and the pipeline login that writes the hold markers.
	ledger = _unblock_ledger_module()
	if ledger is None:
		mark("ledger_unavailable")
		return finish()
	login = pipeline_login()
	if not login:
		mark("read_failed")
		return finish()
	# h. The newest hold of every blocked sub-issue.
	for project in active:
		number = project["number"]
		for sub in subs[number]:
			item = _as_int(sub.get("number"))
			try:
				comments = gh_list(f"repos/{repo}/issues/{item}/comments")
				holds = ledger.parse_holds(comments, login, item)
			except Exception as exc:  # ReadError, or the ledger refusing the listing
				print(f"::warning::plan autopilot hold read failed for #{item}: {_one_line(exc, 300)}")
				project["reason"] = "read_failed"
				break
			if not holds:
				project["reason"] = "no_hold"
				break
			# unblock_latest_hold: sort_by(created_at) | last (a tie goes to the later comment).
			newest = holds[max(range(len(holds)), key=lambda i: (str(holds[i].get("created_at") or ""), i))]
			since = _parse_ts(newest.get("created_at"))
			if newest.get("state") != "open":
				project["reason"] = "hold_ended"
			elif newest.get("kind") not in EXTERNAL_HOLD_KINDS:
				project["reason"] = "hold_not_external"
			elif since is None:
				project["reason"] = "hold_too_young"
			elif _hold_resumed_since(comments, login, since):
				project["reason"] = "hold_resumed"
			elif (now - since) < dt.timedelta(hours=PROJECT_WAIT_MIN_HOURS):
				project["reason"] = "hold_too_young"
			if project["reason"]:
				break
			project["holds"].append({"item": item, "kind": str(newest.get("kind")), "ref": str(newest.get("ref") or ""), "since": _iso(since)})
		if project["reason"]:
			return finish()
		project["reason"] = "waiting_external"
	return finish()


def _waiting_project_summaries(projects: list[dict[str, Any]]) -> list[dict[str, Any]]:
	"""The fields of the waiting projects the later subcommands and the report keep."""
	return [
		{"number": p["number"], "title": p["title"], "plans": list(p["plans"]), "holds": list(p["holds"])}
		for p in projects if p.get("verdict") == "waiting"
	]


def _waiting_project_texts(gate: dict[str, Any]) -> list[str]:
	"""One line per waiting project: number, title and what it waits for."""
	texts = []
	for project in gate.get("waiting_projects") or []:
		if not isinstance(project, dict):
			continue
		waits = "; ".join(
			f"operator step `{_one_line(h.get('ref'), 120)}` (sub-issue #{_as_int(h.get('item'))}, since {_one_line(h.get('since'), 40)})"
			for h in project.get("holds") or [] if isinstance(h, dict)
		) or "an operator step"
		texts.append(f"#{_as_int(project.get('number'))} {_one_line(project.get('title'), 200)} — waits for {waits}")
	return texts


def _finished_project_summaries(projects: list[dict[str, Any]]) -> list[dict[str, Any]]:
	"""The fields of the finished projects (issue #12665) the later subcommands and the report keep."""
	return [
		{"number": p["number"], "title": p["title"], "plans": list(p["plans"])}
		for p in projects if p.get("verdict") == "finished"
	]


def _finished_project_texts(gate: dict[str, Any]) -> list[str]:
	"""One line per finished project whose tracking issue is still open (issue #12665)."""
	return [
		f"#{_as_int(project.get('number'))} {_one_line(project.get('title'), 200)} — merged and validated; its tracking issue is still open and can be closed"
		for project in gate.get("finished_projects") or [] if isinstance(project, dict)
	]


# --------------------------------------------------------------------------
# gate
# --------------------------------------------------------------------------

def run_gate(repo: str, workdir: Path, stale_hours: int, now: dt.datetime | None = None) -> dict[str, Any]:
	now = now or _now()
	result: dict[str, Any] = {
		"proceed": False, "reason": "", "save_marker": False, "status_issue": "",
		"stale_pr": "", "wrapper": "", "open_prs": [], "in_flight": [], "prior_state": {},
		"status_issue_body": "", "waiting_projects": [], "finished_projects": [],
	}
	if not list_plans(workdir):
		result.update(reason="no_plans", save_marker=True)
		_attach_status_issue(repo, result)
		return result
	wrapper = select_wrapper(workdir)
	if not wrapper:
		result.update(reason="no_orchestrator", save_marker=True)
		_attach_status_issue(repo, result)
		return result
	result["wrapper"] = wrapper
	try:
		tracking = gh_list(f"repos/{repo}/issues?labels={TRACKING_LABEL}&state=open")
		tracking = [t for t in tracking if not t.get("pull_request")]
		prs = gh_list(f"repos/{repo}/pulls?state=open")
		runs = gh_api(f"repos/{repo}/actions/workflows/{wrapper}/runs?per_page=20")
		status_issues = gh_list(f"repos/{repo}/issues?labels={STATUS_LABEL}&state=open")
	except ReadError as exc:
		print(f"::warning::plan autopilot gate read failed: {_one_line(exc, 300)}")
		result.update(reason="read_failed", save_marker=False)
		return result
	if not isinstance(runs, dict) or not isinstance(runs.get("workflow_runs"), list):
		result.update(reason="read_failed", save_marker=False)
		return result
	_set_status_issue(result, status_issues)
	result["in_flight"] = in_flight_plans(tracking)
	result["open_prs"] = [
		{"number": p.get("number"), "head_ref": (p.get("head") or {}).get("ref", ""), "base_ref": (p.get("base") or {}).get("ref", ""), "title": _one_line(p.get("title"), 200)}
		for p in prs
	]
	if tracking:
		# Issue #11978: only projects that wait on an operator step let the
		# autopilot through; in_flight above still names their plans.
		# Issue #12665: finished projects (merged and validated, tracking
		# issue still open) do not block either; they stay in in_flight, and
		# finished_projects is kept even on a project_open skip so the status
		# issue names them for a person to close.
		verdict = classify_open_projects(repo, tracking, now, prs=prs, default_branch=_default_branch())
		result["finished_projects"] = _finished_project_summaries(verdict["projects"])
		if not verdict["proceed"]:
			# A verdict built on a failed read is retried by a later tick.
			result.update(reason="project_open", save_marker=not verdict["read_failed"])
			return result
		result["waiting_projects"] = _waiting_project_summaries(verdict["projects"])
	maintenance = [p for p in prs if is_maintenance_pr(p, repo)]
	if maintenance:
		# The pulls listing is newest-first; flag the longest-waiting PR.
		oldest = min(maintenance, key=lambda p: str(p.get("created_at") or ""))
		created = _parse_ts(oldest.get("created_at"))
		if created is not None and (now - created).total_seconds() >= stale_hours * 3600:
			result["stale_pr"] = str(oldest.get("number") or "")
		# Issue #12704: an own maintenance PR that conflicts with the default
		# branch would otherwise stop every later audit until a person closed
		# it. Only the oldest one is handled per run.
		try:
			conflict = _maintenance_pr_conflict(repo, oldest, result["prior_state"] or {}, now)
		except ReadError as exc:
			print(f"::warning::plan autopilot maintenance PR check failed: {_one_line(exc, 300)}")
			result.update(reason="read_failed", save_marker=False)
			return result
		if "observation" in conflict:
			result[MAINTENANCE_CONFLICT_KEY] = conflict["observation"]
		if not conflict["close"]:
			result.update(reason="maintenance_pr_open", save_marker=bool(conflict["save_marker"]))
			return result
		closed_number = _as_int(oldest.get("number"))
		print(f"::notice::plan autopilot closed conflicting maintenance PR #{closed_number}")
		# The audit input must not list the PR just closed as open.
		result["open_prs"] = [p for p in result["open_prs"] if _as_int(p.get("number")) != closed_number]
		remaining = [p for p in maintenance if p is not oldest]
		result["stale_pr"] = ""
		if remaining:
			next_oldest = min(remaining, key=lambda p: str(p.get("created_at") or ""))
			next_created = _parse_ts(next_oldest.get("created_at"))
			if next_created is not None and (now - next_created).total_seconds() >= stale_hours * 3600:
				result["stale_pr"] = str(next_oldest.get("number") or "")
			# Another maintenance PR is still open: a later tick checks it.
			result.update(reason="maintenance_pr_open", save_marker=False)
			return result
	elif MAINTENANCE_CONFLICT_KEY in (result["prior_state"] or {}):
		# The PR was merged or closed by someone else: drop the dead record.
		result[MAINTENANCE_CONFLICT_KEY] = None
	if any(str(r.get("status") or "") in PENDING_RUN_STATUSES for r in runs["workflow_runs"] if isinstance(r, dict)):
		result.update(reason="dispatch_pending", save_marker=True)
		return result
	dispatched_at = _parse_ts((result["prior_state"] or {}).get("dispatched_at"))
	if dispatched_at is not None and 0 <= (now - dispatched_at).total_seconds() < DISPATCH_GRACE_SECONDS:
		result.update(reason="dispatch_pending", save_marker=False)
		return result
	# Issue #12704: the poll run's commit can be older than the default branch
	# by the time this job starts (it waits in the plan-autopilot concurrency
	# group behind an audit of up to AUDIT_TIMEOUT_SECONDS). Audit only the
	# current tip; the next poll run checks out the new commit. This check
	# runs before every proceed=True exit.
	head = _git_head(workdir)
	try:
		if not head:
			raise ReadError("git rev-parse HEAD gave no commit SHA")
		tip = read_default_branch_tip(repo, _default_branch())
	except ReadError as exc:
		print(f"::warning::plan autopilot default-branch tip read failed: {_one_line(exc, 300)}")
		result.update(reason="read_failed", save_marker=False)
		return result
	if head != tip:
		print(f"::notice::plan autopilot checkout {head[:7]} is not the default-branch tip {tip[:7]}; the next poll run audits the new commit")
		result.update(reason="stale_checkout", save_marker=False)
		return result
	# Issue #12682: checked last, so its reads run only when the gate would
	# otherwise start an audit.
	if _own_maintenance_only(repo, workdir, result["prior_state"] or {}, now):
		result.update(reason="own_maintenance_only", save_marker=True)
		return result
	result.update(proceed=True, reason="idle")
	return result


def _conflict_first_seen(raw: Any, number: int, head_sha: str, now: dt.datetime) -> dt.datetime | None:
	"""The recorded first not-mergeable observation, when it is for this PR and head."""
	if not isinstance(raw, dict) or number <= 0:
		return None
	if _as_int(raw.get("pr")) != number or str(raw.get("head_sha") or "") != head_sha:
		return None
	seen = _parse_ts(raw.get("first_seen_at"))
	if seen is None or seen > now:
		return None
	return seen


def _maintenance_pr_conflict(repo: str, pr: dict[str, Any], prior_state: dict[str, Any], now: dt.datetime) -> dict[str, Any]:
	"""Issue #12704: decide whether the oldest maintenance PR is closed.

	Returns {"close": bool, "save_marker": bool} plus, when the stored
	observation changes, "observation" (a dict to store, or None to remove
	it). Closes the PR (and comments on it) only when it was opened by the
	pipeline login, GitHub reported mergeable=false on two gate runs at least
	MAINTENANCE_CONFLICT_MIN_SECONDS apart on the same head SHA, every commit
	is a pipeline or github-actions[bot] commit with one of the autopilot's
	subjects or a review autofix commit (null GitHub author and committer,
	PIPELINE_FIX_COMMIT_EMAILS, PIPELINE_FIX_COMMIT_SUBJECT) or GitHub's
	update-branch merge asked for by the pipeline login (verified, two
	parents, UPDATE_BRANCH_COMMITTER_LOGIN committer, the exact "Merge branch
	'<default>' into <head ref>" first line), and no person left a review
	comment. A review comment by the pipeline login counts as
	a person's unless it is a pipeline thread-resolution reply
	(PIPELINE_REVIEW_REPLY_MARKER), because the pipeline login can be a
	person's account. mergeable=null is no observation. The branch is never
	deleted. Raises ReadError on a failed read or close (nothing is closed
	then).
	"""
	wait_daily = {"close": False, "save_marker": True, "observation": None}
	number = _as_int(pr.get("number"))
	author = str(((pr.get("user") or {}) if isinstance(pr.get("user"), dict) else {}).get("login") or "")
	if number <= 0 or not author:
		return wait_daily
	user = gh_api("user")
	login = str(user.get("login") or "") if isinstance(user, dict) else ""
	if not login:
		raise ReadError("GET user: no login")
	if author != login:
		return wait_daily
	detail = gh_api(f"repos/{repo}/pulls/{number}")
	if not isinstance(detail, dict):
		raise ReadError(f"GET repos/{repo}/pulls/{number}: not an object")
	mergeable = detail.get("mergeable")
	if mergeable is None:
		# GitHub has not computed it yet: no observation; ask again next tick.
		return {"close": False, "save_marker": False}
	if mergeable is not False:
		return wait_daily
	head_sha = str((detail.get("head") or {}).get("sha") or "") if isinstance(detail.get("head"), dict) else ""
	if not SHA_RE.fullmatch(head_sha):
		raise ReadError(f"GET repos/{repo}/pulls/{number}: no head SHA")
	prior = prior_state.get(MAINTENANCE_CONFLICT_KEY)
	first_seen = _conflict_first_seen(prior, number, head_sha, now)
	if first_seen is None:
		# First observation: record it, and keep the marker unsaved so the
		# next poll tick (not the next day) makes the second observation.
		return {"close": False, "save_marker": False, "observation": {"pr": number, "head_sha": head_sha, "first_seen_at": _iso(now)}}
	if (now - first_seen).total_seconds() < MAINTENANCE_CONFLICT_MIN_SECONDS:
		return {"close": False, "save_marker": False}
	allowed = {login, BOT_COMMIT_LOGIN}
	subjects = set(MAINTENANCE_COMMIT_SUBJECTS.values())
	head_ref = str((pr.get("head") or {}).get("ref") or "") if isinstance(pr.get("head"), dict) else ""
	base_name = _default_branch()
	update_merge_subject = f"Merge branch '{base_name}' into {head_ref}" if valid_branch(head_ref) else ""
	commits = gh_list(f"repos/{repo}/pulls/{number}/commits")
	own_commits = bool(commits)
	for commit in commits:
		git_commit = commit.get("commit") if isinstance(commit.get("commit"), dict) else {}
		message = str(git_commit.get("message") or "")
		subject = (message.splitlines() or [""])[0].strip()
		people = [commit.get("author"), commit.get("committer")]
		parents = commit.get("parents") if isinstance(commit.get("parents"), list) else []
		verification = git_commit.get("verification") if isinstance(git_commit.get("verification"), dict) else {}
		if (
			update_merge_subject
			and subject == update_merge_subject
			and len(parents) == 2
			and verification.get("verified") is True
			and isinstance(people[0], dict) and str(people[0].get("login") or "") == login
			and isinstance(people[1], dict) and str(people[1].get("login") or "") == UPDATE_BRANCH_COMMITTER_LOGIN
		):
			# GitHub's update-branch merge asked for by the pipeline (see
			# UPDATE_BRANCH_COMMITTER_LOGIN).
			continue
		if all(p is None for p in people):
			# A review autofix commit: linked to no account (see
			# PIPELINE_FIX_COMMIT_EMAILS).
			emails = [str((git_commit.get(k) or {}).get("email") or "") if isinstance(git_commit.get(k), dict) else "" for k in ("author", "committer")]
			if subject not in (PIPELINE_FIX_COMMIT_SUBJECT, PIPELINE_RESOLVE_COMMIT_SUBJECT) or not all(e in PIPELINE_FIX_COMMIT_EMAILS for e in emails):
				own_commits = False
				break
			continue
		if not all(isinstance(p, dict) and str(p.get("login") or "") in allowed for p in people):
			own_commits = False
			break
		if subject not in subjects:
			own_commits = False
			break
	if not own_commits:
		print(f"::notice::plan autopilot maintenance PR #{number} conflicts but has a commit from someone else; waiting for a person")
		return wait_daily
	comments = gh_list(f"repos/{repo}/pulls/{number}/comments")
	for comment in comments:
		who = comment.get("user") if isinstance(comment.get("user"), dict) else {}
		if str(who.get("type") or "") != "User":
			continue
		if str(who.get("login") or "") == login and str(comment.get("body") or "").lstrip().startswith(PIPELINE_REVIEW_REPLY_MARKER):
			continue
		print(f"::notice::plan autopilot maintenance PR #{number} conflicts but has a review comment by a person; waiting for a person")
		return wait_daily
	# Re-read the PR right before the close so a push or a review comment that
	# landed after the reads above is not missed: a moved head, a closed PR or
	# more review comments than were checked closes nothing (the next tick
	# observes again). The remaining window is the PATCH call itself.
	again = gh_api(f"repos/{repo}/pulls/{number}")
	if not isinstance(again, dict):
		raise ReadError(f"GET repos/{repo}/pulls/{number}: not an object")
	again_head = str((again.get("head") or {}).get("sha") or "") if isinstance(again.get("head"), dict) else ""
	if again_head != head_sha or str(again.get("state") or "open") != "open" or _as_int(again.get("review_comments")) > len(comments):
		print(f"::notice::plan autopilot maintenance PR #{number} changed during the conflict check; not closing it")
		return {"close": False, "save_marker": False}
	gh_api(f"repos/{repo}/pulls/{number}", "PATCH", {"state": "closed"})
	body = (
		f"The plan autopilot closed this maintenance pull request. GitHub has reported it as not mergeable since {_iso(first_seen)} "
		f"(two gate runs at least {MAINTENANCE_CONFLICT_MIN_SECONDS // 60} minutes apart on the same head commit), so it conflicts with the default branch. "
		"The autopilot will audit the current default branch again. The branch is not deleted."
	)
	try:
		gh_api(f"repos/{repo}/issues/{number}/comments", "POST", {"body": body})
	except ReadError as exc:
		print(f"::warning::plan autopilot could not comment on closed maintenance PR #{number}: {_one_line(exc, 300)}")
	return {"close": True, "save_marker": True, "observation": None}


_SHA40_RE = re.compile(r"[0-9a-f]{40}")


def _own_maintenance_only(repo: str, workdir: Path, prior: dict[str, Any], now: dt.datetime) -> bool:
	"""True only when the default branch moved since today's audit by maintenance merges alone.

	Issue #12682: the autopilot's own maintenance PR merging changes the
	default-branch SHA, which misses the (SHA, UTC day) cache marker and would
	start a new audit the same day. Every condition must hold; anything else
	(old state, a failed read, an unexpected response, a history that is not
	a plain fast-forward, more than OWN_MAINTENANCE_MAX_COMMITS commits)
	returns False and the audit runs as before. The commit title is never
	read: each commit must belong to a merged same-repository maintenance PR
	(is_maintenance_pr) whose base is the default branch.
	"""
	if not isinstance(prior, dict):
		return False
	last_at = _parse_ts(prior.get("last_audit_at"))
	if last_at is None or last_at > now or last_at.date() != now.astimezone(dt.timezone.utc).date():
		return False
	last_sha = prior.get("last_audit_sha")
	if not isinstance(last_sha, str) or not _SHA40_RE.fullmatch(last_sha):
		return False
	skip_reason = prior.get("last_audit_skip_reason")
	if not isinstance(skip_reason, str) or not skip_reason or skip_reason == "recommended_plan_edited":
		return False
	head = _git_head(workdir)
	if not head or head == last_sha:
		return False
	default_branch = _default_branch()
	merged: list[str] = []
	try:
		compare = gh_api(f"repos/{repo}/compare/{last_sha}...{head}?per_page=10")
		if not isinstance(compare, dict) or compare.get("status") != "ahead" or compare.get("behind_by") != 0:
			return False
		total = compare.get("total_commits")
		if not isinstance(total, int) or isinstance(total, bool) or not 1 <= total <= OWN_MAINTENANCE_MAX_COMMITS:
			return False
		commits = compare.get("commits")
		if not isinstance(commits, list) or len(commits) != total:
			return False
		shas = [c.get("sha") if isinstance(c, dict) else None for c in commits]
		if not all(isinstance(sha, str) and _SHA40_RE.fullmatch(sha) for sha in shas):
			return False
		for sha in shas:
			pulls = gh_api(f"repos/{repo}/commits/{sha}/pulls")
			if not isinstance(pulls, list):
				return False
			match = next((
				pr for pr in pulls
				if isinstance(pr, dict) and is_maintenance_pr(pr, repo) and pr.get("merged_at")
				and str((pr.get("base") or {}).get("ref") or "") == default_branch
			), None)
			if match is None:
				return False
			number = str(match.get("number") or "")
			if number and number not in merged:
				merged.append(number)
	except ReadError as exc:
		print(f"::warning::plan autopilot own-maintenance check failed: {_one_line(exc, 300)}")
		return False
	print(f"plan autopilot: only maintenance PR merges since the audit at {last_sha[:7]}: {', '.join('#' + n for n in merged) or 'none'}")
	return True


def is_maintenance_pr(pr: dict[str, Any], repo: str) -> bool:
	"""Only a PR this script could have opened counts as the maintenance PR.

	The head must be a branch of this repository (a fork author picks any
	branch name, and a fork PR named ai/plan-autopilot-* would otherwise pause
	the autopilot and be flagged on the status issue), and its name must have
	the exact shape branch_name() pushes. A deleted fork (null head.repo)
	never counts.
	"""
	head = pr.get("head") or {}
	head_repo = head.get("repo") if isinstance(head.get("repo"), dict) else {}
	if str(head_repo.get("full_name") or "").lower() != (repo or "").lower():
		return False
	return bool(MAINTENANCE_BRANCH_RE.fullmatch(str(head.get("ref") or "")))


def _set_status_issue(result: dict[str, Any], status_issues: list[dict[str, Any]]) -> None:
	status = find_status_issue(status_issues)
	if status:
		result["status_issue"] = str(status.get("number") or "")
		result["status_issue_body"] = str(status.get("body") or "")
		result["prior_state"] = parse_state_marker(result["status_issue_body"])


def _attach_status_issue(repo: str, result: dict[str, Any]) -> None:
	"""Early skips still find the status issue so report can update it; fails open."""
	try:
		_set_status_issue(result, gh_list(f"repos/{repo}/issues?labels={STATUS_LABEL}&state=open"))
	except ReadError as exc:
		print(f"::warning::plan autopilot status issue lookup failed: {_one_line(exc, 300)}")
		# Not "no status issue": report must not create a duplicate, and a
		# later tick retries the lookup.
		result.update(status_lookup_failed=True, save_marker=False)


def cmd_gate(args: argparse.Namespace) -> int:
	stale_hours = stale_hours_from_env(os.environ.get("PLAN_AUTOPILOT_MAINTENANCE_PR_STALE_HOURS"))
	result = run_gate(args.repo, Path(args.workdir), stale_hours)
	state = {"gate": result, "repo": args.repo}
	save_state(state)
	# The report step logs the one PLAN_AUTOPILOT outcome line for a skip.
	write_outputs({k: str(result[k]).lower() if isinstance(result[k], bool) else result[k] for k in ("proceed", "reason", "save_marker", "status_issue", "stale_pr", "wrapper")})
	return 0


# --------------------------------------------------------------------------
# collect
# --------------------------------------------------------------------------

def decision_issues_from_listing(issues: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
	"""Map plan path -> pipeline decision issue (first match wins, never duplicated)."""
	found: dict[str, dict[str, Any]] = {}
	for issue in issues:
		if issue.get("pull_request") or not trusted(issue):
			continue
		match = DECISION_MARKER_RE.search(str(issue.get("body") or ""))
		if match and match.group(1) not in found:
			found[match.group(1)] = issue
	return found


def trusted_answers(comments: list[dict[str, Any]], asked_at: str = "", full: list[str] | None = None) -> list[str]:
	"""Trusted answer comments in the window, cut at MAX_TEXT.

	full, when given, receives the same comments uncut with line endings
	normalised to `\n` (#10848: answer lines are read from these, so a `Q<n>:`
	line past the cut or in a CRLF comment is not lost).
	"""
	cutoff = _parse_ts(asked_at)
	answers: list[str] = []
	for comment in comments:
		body = str(comment.get("body") or "")
		if not trusted(comment) or "<!-- ai:" in body:
			continue
		created = _parse_ts(comment.get("created_at"))
		if cutoff is not None and (created is None or created < cutoff):
			continue
		if body.strip():
			answers.append(_clean(body))
			if full is not None:
				full.append(body.replace("\r\n", "\n").replace("\r", "\n"))
	return answers


def decision_questions(body: str) -> str:
	"""The "## Questions" section of a decision issue body (text before the marker)."""
	text = body.split("## Questions", 1)[1] if "## Questions" in body else ""
	text = text.split("<!-- ai:plan-decision:v1 ", 1)[0]
	return _clean(text.strip(), MAX_TEXT)


_HEX40_RE = re.compile(r"[0-9a-f]{40}")


def _plan_blob(workdir: Path | None, rev: str, path: str) -> str:
	"""The git blob ID of a plan file at `rev` (HEAD or a full SHA), or "" when unknown. Never raises."""
	if workdir is None or not isinstance(path, str) or not PLAN_PATH_RE.match(path):
		return ""
	if not isinstance(rev, str) or (rev != "HEAD" and not _HEX40_RE.fullmatch(rev)):
		return ""
	try:
		proc = _git(workdir, "rev-parse", "--verify", "-q", f"{rev}:{path}", check=False)
	except (OSError, ApplyError):
		return ""
	value = (proc.stdout or "").strip()
	return value if proc.returncode == 0 and _HEX40_RE.fullmatch(value) else ""


def _valid_recent_applied(raw: Any, now: dt.datetime, hours: int) -> dict[str, dict[str, Any]]:
	"""Well-formed recently applied decision records inside the window (issue #12598).

	The records come from the status-issue state marker: every field is checked
	before it reaches a git argument or an API path, and a malformed record is
	dropped. A record more than a few minutes in the future is dropped too, so a
	forged timestamp cannot hold a question back past the window.
	"""
	if hours <= 0 or not isinstance(raw, dict):
		return {}
	oldest = now - dt.timedelta(hours=hours)
	newest = now + dt.timedelta(minutes=5)
	kept: dict[str, dict[str, Any]] = {}
	for path, entry in raw.items():
		if not isinstance(path, str) or not PLAN_PATH_RE.match(path) or not isinstance(entry, dict):
			continue
		issue = entry.get("issue")
		pr = entry.get("pr", "")
		before = entry.get("blob_before", "")
		after = entry.get("blob_after", "")
		if type(issue) is not int or issue <= 0:
			continue
		if not isinstance(pr, str) or not re.fullmatch(r"|[1-9][0-9]{0,9}", pr):
			continue
		if not all(isinstance(b, str) and (b == "" or _HEX40_RE.fullmatch(b)) for b in (before, after)):
			continue
		closed = _parse_ts(entry.get("closed_at"))
		if closed is None or not oldest <= closed <= newest:
			continue
		kept[path] = {"issue": issue, "pr": pr, "closed_at": _iso(closed), "blob_before": before, "blob_after": after}
	return kept


def recent_applied_for_collect(prior: Any, workdir: Path | None, now: dt.datetime, hours: int) -> dict[str, dict[str, Any]]:
	"""The status marker's recently applied decisions, with each plan's blob at the audit base.

	No API call. At collect time HEAD is the audit base (only apply commits).
	"""
	raw = prior.get(RECENT_APPLIED_KEY) if isinstance(prior, dict) else None
	kept = _valid_recent_applied(raw, now, hours)
	for path, entry in kept.items():
		entry["head_blob"] = _plan_blob(workdir, "HEAD", path)
	return kept


def run_collect(repo: str, workdir: Path, state: dict[str, Any], today: str, head_sha: str, default_branch: str) -> dict[str, Any]:
	gate = state.get("gate") or {}
	prior = (gate.get("prior_state") or {}).get("decision_issues") or {}
	# Taken before the comments are read: the next run's answer window starts
	# here, so an answer posted while this run audits is not dropped.
	collected_at = _iso(_now())
	listing = gh_list(f"repos/{repo}/issues?labels={DECISION_LABEL}&state=open")
	decisions = decision_issues_from_listing(listing)
	answers: dict[str, str] = {}
	questions: dict[str, str] = {}
	# The questions every open decision issue asks now (run state only, not
	# the status marker): decisions keeps the answer window when it re-asks
	# the same questions and restarts it when the questions change.
	asked_questions: dict[str, str] = {}
	seen: dict[str, dict[str, Any]] = {}
	# Issue #10848: only consulted when auto-decide is on; off keeps today's flow.
	helper = _auto_decisions_module() if auto_decide_enabled() else None
	# Plans whose answers are held until every question has one (run state).
	held: list[str] = []
	for path, issue in sorted(decisions.items()):
		number = int(issue.get("number") or 0)
		count = int(issue.get("comments") or 0)
		before = prior.get(path) if isinstance(prior.get(path), dict) else {}
		seen[path] = {"number": number, "comments": count, "asked_at": str(before.get("asked_at") or "")}
		# The auto fields describe one issue: a replaced issue for the same
		# plan starts clean, and an issue with no comment has no auto comment.
		if helper is not None and int(before.get("number") or 0) == number:
			for field in ("auto_comment_id", "auto_hash", "auto_decided", "human_only_open", "human_only_ids", "guard_hold_ids", "member_qids", "auto_refused", "auto_unclassified", AUTO_FORWARDED_FIELD, AUTO_UNAPPLIED_LOGGED_FIELD):
				if field in before:
					seen[path][field] = before[field]
			if count == 0:
				seen[path].pop("auto_comment_id", None)
				seen[path].pop("auto_hash", None)
		asked_questions[path] = decision_questions(str(issue.get("body") or ""))
		# With auto-decide on and no auto comment ID on record (first run with
		# the switch on, or the switch was off), read the comments once so an
		# existing auto-decisions comment is edited, never posted twice.
		rediscover = helper is not None and "auto_comment_id" not in seen[path]
		if count == 0 or (count == int(before.get("comments") or -1) and not rediscover):
			continue
		comments = gh_list(f"repos/{repo}/issues/{number}/comments")
		member_texts: list[str] = []
		found = trusted_answers(comments, str(before.get("asked_at") or ""), member_texts)
		if helper is not None:
			declared_open = seen[path].get("human_only_open")
			if not isinstance(declared_open, list):
				declared_open = None
				if rediscover or seen[path].get("auto_unclassified"):
					# No classification on record for these questions (the
					# switch was off, or a state was lost): the comment ID is
					# rediscovered for editing only, and its picks count once
					# decisions has classified the current questions. The
					# `auto_unclassified` flag keeps that rule for later
					# collects too; decisions drops it when it classifies.
					seen[path]["auto_unclassified"] = True
					declared_open = _question_order(helper.parse_questions(asked_questions[path]))
			if isinstance(declared_open, list) and isinstance(seen[path].get("human_only_ids"), list):
				# The full human-only classification: unlike human_only_open it
				# keeps a question a member answered, so a leftover AD pick for
				# it is refused after the reply is edited or deleted.
				declared_open = declared_open + [str(q) for q in seen[path]["human_only_ids"] if str(q) not in declared_open]
			auto = _collect_auto_answers(helper, comments, asked_questions[path], found, declared_open, member_texts=member_texts)
			seen[path]["auto_comment_id"] = auto["comment_id"]
			if not auto["comment_id"]:
				seen[path].pop("auto_hash", None)
			seen[path]["member_qids"] = auto["member_qids"]
			if isinstance(seen[path].get("human_only_open"), list):
				# The status report lists only questions nobody has answered yet.
				seen[path]["human_only_open"] = [q for q in seen[path]["human_only_open"] if q not in auto["member_qids"]]
			if auto["active"]:
				if not auto["complete"]:
					# Applied only once every question has an answer, auto or human.
					# The set is no longer complete, so its unapplied timer stops (#12895).
					seen[path].pop(AUTO_FORWARDED_FIELD, None)
					seen[path].pop(AUTO_UNAPPLIED_LOGGED_FIELD, None)
					held.append(path)
					continue
				# Issue #12895: the first forward of the complete auto set starts
				# the unapplied timer; later forwards keep it.
				first = _valid_marker_ts(seen[path].get(AUTO_FORWARDED_FIELD), _parse_ts(collected_at) or _now())
				seen[path][AUTO_FORWARDED_FIELD] = _iso(first) if first is not None else collected_at
				answers[path] = auto["text"][:MAX_TEXT * 2]
				questions[path] = decision_questions(str(issue.get("body") or ""))
				continue
		if found:
			answers[path] = "\n\n".join(found)[:MAX_TEXT * 2]
			# The questions the answer refers to, from the issue body this
			# listing already returned (no extra call).
			questions[path] = decision_questions(str(issue.get("body") or ""))
	bundle = {
		# Issue #11978: the waiting projects; the audit treats their plans as
		# in flight and never recommends them. Issue #12665: the finished
		# projects too, so the audit never recommends a plan dispatch refuses.
		"open_tracking": [
			{"number": _as_int(p.get("number")), "title": _one_line(p.get("title"), 200),
				"plans": [x for x in p.get("plans") or [] if isinstance(x, str) and PLAN_PATH_RE.match(x)]}
			for p in list(gate.get("waiting_projects") or []) + list(gate.get("finished_projects") or []) if isinstance(p, dict)
		],
		"open_prs": gate.get("open_prs") or [],
		"decision_answers": answers,
		"decision_questions": questions,
		"default_branch": default_branch,
		"head_sha": head_sha,
		"today": today,
	}
	target = workdir / INPUT_FILE
	target.parent.mkdir(parents=True, exist_ok=True)
	target.write_text(json.dumps(bundle, indent=2, sort_keys=True), encoding="utf-8")
	# Issue #12598: read from the state marker the gate already fetched (no call).
	recent_applied = recent_applied_for_collect(gate.get("prior_state") or {}, workdir, _now(), decision_reask_hours_from_env(os.environ.get(DECISION_REASK_ENV)))
	return {"decision_issues": seen, "answers": sorted(answers), "input": bundle, "collected_at": collected_at, "asked_questions": asked_questions, "held": held, "recent_applied": recent_applied}


def _collect_auto_answers(helper: Any, comments: list[dict[str, Any]], questions_text: str, found: list[str], declared: list[str] | None = None, *, member_texts: list[str] | None = None) -> dict[str, Any]:
	"""Merge the trusted auto-decisions comment with member answers (issue #10848).

	Only OWNER / MEMBER / COLLABORATOR comments count (find_comment alone would
	also trust any `[bot]` login). An AD entry counts only when its question ID
	and cleaned question text match the issue's current questions, so a stale
	comment for older questions is ignored. A member's `Q<n>:` line overrides
	the auto pick for that question.

	An AD pick must also equal the question's current RECOMMENDED option and
	the question must not be human-only by the keyword guard, so a pick left
	from older options is refused. A member line counts only when every
	letter is one of that question's options, and free text without a
	`Q<n>:` line answers no question: every question without an auto pick
	needs an explicit member answer before the plan is complete.

	`declared` is the decision issue's stored `human_only_open` list: an AD
	entry for a question the audit tagged human-only is never accepted (a
	failed comment edit can leave an older pick on the issue), and a listed
	question that is not on the issue (cut at MAX_TEXT) keeps the plan
	incomplete. The validated picks are forwarded first, so the MAX_TEXT
	slice in run_collect can only cut the members' free-form comments.

	member_texts are the same member comments uncut with `\n` line endings
	(from trusted_answers' `full`); answer lines are read from them when
	given, else from `found`.
	"""
	declared_ids = {str(q) for q in declared or [] if QUESTION_ID_RE.fullmatch(str(q))}
	parsed = helper.parse_questions(questions_text)
	order = _question_order(parsed)
	texts: dict[str, str] = {}
	current: dict[str, str] = {}
	for decision in parsed.get("decisions") or []:
		texts[str(decision["qid"])] = str(decision.get("question") or "") or "(question text not parsed)"
		current[str(decision["qid"])] = str(decision.get("pick") or "").upper()
	guarded = _human_only_set(parsed, sorted(declared_ids), questions_text)
	blocks, _block_order = helper._question_blocks(questions_text)
	letters = {str(q): {str(o.get("letter") or "").upper() for o in b.get("options") or []} for q, b in blocks.items()}
	comment = helper.find_comment([c for c in comments if isinstance(c, dict) and trusted(c)])
	picks: dict[str, str] = {}
	if comment:
		for qid, question, pick in AUTO_ENTRY_RE.findall(str(comment.get("body") or "")):
			if qid in texts and question == texts[qid] and pick.upper() == current.get(qid) and qid not in guarded and qid not in picks:
				picks[qid] = pick.upper()
	# The latest valid member line per question wins (comments are in order).
	member_picks: dict[str, str] = {}
	for answer in member_texts if member_texts is not None else found:
		for m in MEMBER_ANSWER_RE.finditer(answer.replace("\r\n", "\n").replace("\r", "\n")):
			if m.group(1) in letters and set(m.group(2).split("+")) <= letters[m.group(1)]:
				member_picks[m.group(1)] = m.group(2)
	member_qids = sorted(member_picks, key=lambda q: int(q[1:]))
	hidden = declared_ids - set(order)
	complete = bool(order) and not hidden and all(q in picks or q in member_qids for q in order)
	auto_lines = [f"{q}: {picks[q]}" for q in order if q in picks and q not in member_qids]
	parts: list[str] = []
	if auto_lines:
		parts.append("\n".join([AUTO_DECIDE_HEADER, *auto_lines]))
	if member_qids:
		parts.append("\n".join(["Member answers:", *[f"{q}: {member_picks[q]}" for q in member_qids]]))
	if found:
		parts.append(("Member comments:\n" if auto_lines or member_qids else "") + "\n\n".join(found))
	try:
		comment_id = int((comment or {}).get("id") or 0)
	except (TypeError, ValueError):
		comment_id = 0
	# active: the completeness rule applies (an auto pick, or a member answer to
	# a question set that carries RECOMMENDED options); a question set written
	# before #10848 (no RECOMMENDED option, maybe inline options) keeps the
	# legacy path.
	active = bool(parsed.get("decisions")) and (bool(picks) or bool(found))
	return {"comment_id": comment_id, "has_entries": bool(picks), "active": active, "complete": complete, "member_qids": member_qids, "text": "\n\n".join(parts)}


def _git_head(workdir: Path) -> str:
	proc = subprocess.run(["git", "-C", str(workdir), "rev-parse", "HEAD"], capture_output=True, text=True,
		env={k: v for k, v in os.environ.items() if k not in SECRET_ENV})
	sha = proc.stdout.strip()
	return sha if re.fullmatch(r"[0-9a-f]{40}", sha) else ""


def _default_branch() -> str:
	value = os.environ.get("PLAN_AUTOPILOT_DEFAULT_BRANCH", "").strip() or "main"
	return value if valid_branch(value) else "main"


def cmd_collect(args: argparse.Namespace) -> int:
	state = load_state()
	workdir = Path(args.workdir)
	try:
		collected = run_collect(args.repo, workdir, state, _now().strftime("%Y%m%d"), _git_head(workdir), _default_branch())
	except ReadError as exc:
		print(f"::warning::plan autopilot collect read failed: {_one_line(exc, 300)}")
		state["error"] = {"stage": "collect", "reason": "read_failed"}
		save_state(state)
		log_line("skip", "read_failed", stage="collect")
		return 1
	state["collect"] = collected
	save_state(state)
	write_outputs({"collected": "true"})
	return 0


# --------------------------------------------------------------------------
# engine + audit
# --------------------------------------------------------------------------

def cmd_engine(args: argparse.Namespace) -> int:
	support = Path(args.support)
	home = Path(os.environ.get("HOME") or tempfile.gettempdir())
	config = subprocess.run(
		["bash", str(support / "scripts" / "write_codex_config.sh"), "--model", args.codex_model, "--reasoning", "xhigh",
			"--catalog-path", str((support / "scripts" / "codex_model_catalog.json").resolve())],
		capture_output=True, text=True,
	)
	if config.returncode != 0:
		print(f"::warning::plan autopilot: write_codex_config.sh failed rc={config.returncode}")
	env_file = os.environ.get("GITHUB_ENV", "")
	if env_file:
		with open(env_file, "a", encoding="utf-8") as fh:
			fh.write(f"CODEX_HOME={home / '.codex'}\n")
	resolved = subprocess.run(
		["bash", "-c", 'source "$0" >/dev/null 2>&1 || { echo codex; exit 0; }; ai_engine_for_role "$1" || echo codex',
			str(support / "scripts" / "ai_engine.sh"), ROLE],
		capture_output=True, text=True, env={**os.environ, "SUPPORT_ROOT_DIR": str(support)},
	)
	sys.stderr.write(resolved.stderr[-2000:])
	engine = resolved.stdout.strip().splitlines()[-1] if resolved.stdout.strip() else "codex"
	engine = engine if engine == "claude" else "codex"
	write_outputs({"engine": engine})
	return 0


def extract_result(text: str) -> dict[str, Any] | None:
	"""The last fenced (or bare) top-level JSON object in the model's output."""
	text = text[-MAX_RESULT_BYTES:]
	fences = re.findall(r"```(?:json)?\s*\n(\{.*?\})\s*\n```", text, re.S)
	for candidate in reversed(fences):
		try:
			obj = json.loads(candidate)
		except ValueError:
			continue
		if isinstance(obj, dict):
			return obj
	decoder = json.JSONDecoder()
	last: dict[str, Any] | None = None
	idx = text.find("{")
	while idx != -1:
		try:
			obj, end = decoder.raw_decode(text, idx)
		except ValueError:
			idx = text.find("{", idx + 1)
			continue
		if isinstance(obj, dict) and any(k in obj for k in RESULT_KEYS):
			last = obj
		idx = text.find("{", end)
	return last


def validate_result(obj: Any) -> list[str]:
	errors: list[str] = []
	if not isinstance(obj, dict):
		return ["result is not an object"]
	missing = [k for k in RESULT_KEYS if k not in obj]
	extra = [k for k in obj if k not in RESULT_KEYS]
	if missing:
		errors.append(f"missing keys: {', '.join(missing)}")
	if extra:
		errors.append(f"unknown keys: {', '.join(sorted(extra))}")
	if errors:
		return errors
	if not isinstance(obj["summary"], str):
		errors.append("summary must be a string")
	for key in RESULT_KEYS:
		if key in ("summary", "recommendation"):
			continue
		value = obj[key]
		if not isinstance(value, list):
			errors.append(f"{key} must be an array")
			continue
		spec = RESULT_SCHEMA[key]
		# Switch off: the exact pre-#10848 field set (no `human_only`).
		optional = NEEDS_DECISION_OPTIONAL if key == "needs_decision" and auto_decide_enabled() else None
		for index, item in enumerate(value):
			errors.extend(f"{key}[{index}].{e}" for e in _check_fields(item, spec, optional))
	rec = obj["recommendation"]
	errors.extend(f"recommendation.{e}" for e in _check_fields(rec, RESULT_SCHEMA["recommendation"]))
	if not errors:
		errors.extend(_semantic_errors(obj))
	return errors


def _check_fields(item: Any, spec: dict[str, Any], optional: dict[str, Any] | None = None) -> list[str]:
	"""Exact field set; fields named in `optional` may be absent (typed when present)."""
	if not isinstance(item, dict):
		return ["must be an object"]
	errors = []
	optional = optional or {}
	if not set(spec) <= set(item) or not set(item) <= set(spec) | set(optional):
		errors.append(f"fields must be exactly {sorted(spec)}" + (f" (optional: {sorted(optional)})" if optional else ""))
		return errors
	present = {**spec, **{k: v for k, v in optional.items() if k in item}}
	for field, kind in present.items():
		value = item[field]
		if isinstance(kind, tuple):
			if value not in kind:
				errors.append(f"{field} must be one of {list(kind)}")
		elif kind is int:
			if not isinstance(value, int) or isinstance(value, bool) or value < 0:
				errors.append(f"{field} must be a non-negative integer")
		elif not isinstance(value, kind):
			errors.append(f"{field} must be {kind.__name__}")
	return errors


def _semantic_errors(obj: dict[str, Any]) -> list[str]:
	errors: list[str] = []
	for key in ("classification", "refreshed", "needs_decision", "applied_decisions"):
		for item in obj[key]:
			if not PLAN_PATH_RE.match(item["path"]) and not (key == "classification" and re.fullmatch(r"docs/completed/[A-Za-z0-9._-]{1,200}\.md", item["path"])):
				errors.append(f"{key}: invalid plan path {_one_line(item['path'], 80)!r}")
	errors.extend(_needs_decision_errors(obj["needs_decision"]))
	for item in obj["archived"]:
		if not PLAN_PATH_RE.match(item["from"]) or item["to"] != "docs/completed/" + item["from"].rsplit("/", 1)[1]:
			errors.append(f"archived: invalid move {_one_line(item['from'], 80)!r}")
		if item["refs_issue"] < 1:
			errors.append("archived: refs_issue must be a positive integer")
	# /audit-plans step 7: only a plan classified COMPLETE is archived. The
	# script enforces it (apply pushes with GH_PAT); the classification may
	# name the plan by its docs/plans/ path or its docs/completed/ path. The
	# plan's own docs/plans/ entry decides when it exists: a PARTIAL source
	# never passes on a COMPLETE entry for its same-name docs/completed/ file.
	# A path listed twice would let the last entry decide the guard below
	# (PARTIAL then COMPLETE passes), so duplicates are refused outright.
	classified = [c["path"] for c in obj["classification"]]
	if len(classified) != len(set(classified)):
		errors.append("classification: duplicate plan path")
	statuses = {c["path"]: c["status"] for c in obj["classification"]}
	for item in obj["archived"]:
		own = statuses.get(item["from"], statuses.get(item["to"]))
		if own != "COMPLETE":
			errors.append(f"archived: plan is not classified COMPLETE {_one_line(item['from'], 80)!r}")
	for item in obj["removals"]:
		path = item["script_path"]
		if not re.fullmatch(r"[A-Za-z0-9._/-]{1,300}", path) or path.startswith("/") or ".." in path.split("/") or path.startswith(".git/"):
			errors.append(f"removals: invalid script_path {_one_line(path, 80)!r}")
		if not item["preflight"] or not all(isinstance(c, dict) and set(c) == {"check", "result"} and all(isinstance(v, str) for v in c.values()) for c in item["preflight"]):
			errors.append("removals: preflight must list {check, result} evidence")
		elif any(not PREFLIGHT_PASSED_RE.match(c["result"]) or PREFLIGHT_NOT_PASSED_RE.search(c["result"]) for c in item["preflight"]):
			errors.append("removals: a preflight check did not pass (unrunnable is a fail)")
	rec = obj["recommendation"]
	plans = rec["plans"]
	if not all(isinstance(p, str) and PLAN_PATH_RE.match(p) for p in plans):
		errors.append("recommendation.plans: invalid plan path")
	elif len(set(plans)) != len(plans):
		errors.append("recommendation.plans: duplicate plan")
	else:
		expected = {"none": (0, 0), "single": (1, 1), "bundle": (2, 3)}[rec["kind"]]
		if not expected[0] <= len(plans) <= expected[1]:
			errors.append(f"recommendation.plans: {rec['kind']} needs {expected[0]}-{expected[1]} plans")
		blocked = {item["path"] for item in obj["needs_decision"]}
		if blocked & set(plans):
			errors.append("recommendation.plans: a plan that needs a decision is never recommended")
	return errors


def _needs_decision_errors(items: list[dict[str, Any]]) -> list[str]:
	"""Issue #10848: `human_only` names questions of its item; every question has one RECOMMENDED option.

	The RECOMMENDED and Q-ID rules apply only while auto-decide is on.

	An item with no parseable `Q<n>` question is not rejected (it stays fully
	human). Without the helper module only the type checks run, and
	auto-decide is off in that case.
	"""
	errors: list[str] = []
	helper = None
	paths = [item.get("path") for item in items]
	if auto_decide_enabled() and len(paths) != len(set(paths)):
		# One decision issue per plan: a second item would replace the first
		# question set (and its human-only tags) on the same issue.
		errors.append("needs_decision: duplicate plan path")
	for item in items:
		declared = item.get("human_only", [])
		if not all(isinstance(q, str) and QUESTION_ID_RE.fullmatch(q) for q in declared) or len(set(declared)) != len(declared):
			errors.append("needs_decision: human_only must list Q-IDs")
			continue
		helper = helper or _auto_decisions_module()
		if helper is None:
			continue
		if not auto_decide_enabled():
			# Switch off: a result the audit accepted before #10848 stays valid
			# (`human_only` is then only type-checked, never matched).
			continue
		parsed = helper.parse_questions(str(item["questions"]))
		known = {d["qid"] for d in parsed["decisions"]} | set(parsed["undecided"])
		for qid in declared:
			if qid not in known:
				errors.append(f"needs_decision: human_only names unknown question {qid}")
		questions_text = str(item["questions"])
		# Cut at MAX_TEXT + 1: _clean lengthens the text (`<!--`, `-->`,
		# @-mentions) before it cuts, so a raw-length cut could hide the overflow.
		if len(_clean(questions_text, MAX_TEXT + 1)) > MAX_TEXT:
			# The decision issue body cuts the questions at MAX_TEXT: a question
			# (or option) past the cut could never be shown or answered.
			errors.append(f"needs_decision: questions longer than {MAX_TEXT} characters")
		for qid, count in sorted(_question_raw_blocks(helper, questions_text)[1].items()):
			if count > 1:
				# _question_blocks merges a repeated header into the first
				# question, so one pick would answer two different questions.
				errors.append(f"needs_decision: question {qid} appears more than once")
		for line in questions_text.splitlines():
			if UNREAD_QUESTION_HEADER_RE.match(line) and not helper.QUESTION_RE.match(line):
				# The parser skips this header: its question would silently
				# drop out of the decision issue's question set.
				errors.append(f"needs_decision: question header {_one_line(line, 60)!r} must start the line with its Q-ID")
		for qid in parsed["undecided"]:
			errors.append(f"needs_decision: question {qid} has no (RECOMMENDED) option")
		for decision in parsed["decisions"]:
			if len(decision.get("picked") or []) != 1:
				errors.append(f"needs_decision: question {decision['qid']} has more than one (RECOMMENDED) option")
		for qid in sorted(known):
			if not QUESTION_ID_RE.fullmatch(qid):
				errors.append(f"needs_decision: question ID {qid} must be Q1, Q2, ...")
	return errors


# Prompt lines #10848 added for auto-decide; legacy_audit_prompt drops them
# (by prefix) when PLAN_AUTOPILOT_AUTO_DECIDE_ENABLED is `false`.
AUTO_DECIDE_PROMPT_PREFIXES = (
	"- Mark exactly one option per question with `(RECOMMENDED)`",
	"- List a question's Q-ID in `human_only`",
	"- `decision_answers` may begin with lines the plan autopilot auto-decided",
)
AUTO_DECIDE_PROMPT_NEEDS_DECISION = '  - `needs_decision`: array of `{"path", "questions", "human_only"}`'
LEGACY_PROMPT_NEEDS_DECISION = '  - `needs_decision`: array of `{"path", "questions"}`; `questions` is the Q/A text.'


def legacy_audit_prompt(text: str) -> str:
	"""The PLAN_AUDIT prompt without the auto-decide instructions (switch off, #10848).

	The audit then asks for questions without `(RECOMMENDED)` options or
	`human_only` tags, as before #10848. Lines that do not match are kept.
	"""
	lines: list[str] = []
	for line in text.split("\n"):
		if line.startswith(AUTO_DECIDE_PROMPT_PREFIXES):
			continue
		if line.startswith(AUTO_DECIDE_PROMPT_NEEDS_DECISION):
			line = LEGACY_PROMPT_NEEDS_DECISION
		lines.append(line.replace("`B)`, ...), one option per line. A NEEDS DECISION", "`B)`, ...). A NEEDS DECISION"))
	return "\n".join(lines)


def cmd_audit(args: argparse.Namespace) -> int:
	state = load_state()
	support = Path(args.support).resolve()
	workdir = Path(args.workdir).resolve()
	out_dir = state_dir()
	prompt = out_dir / "prompt.md"
	output = out_dir / "audit_output.txt"
	render = subprocess.run(["bash", str(support / "scripts" / "render_prompt.sh"), str(support / "prompts" / "mode-plan-audit.txt")],
		cwd=str(support), capture_output=True, text=True)
	if render.returncode != 0 or not render.stdout.strip():
		return _audit_fail(state, "prompt_render")
	prompt.write_text(render.stdout if auto_decide_enabled() else legacy_audit_prompt(render.stdout), encoding="utf-8")
	# Taken before the model runs: an archive moves a plan out of docs/plans/.
	plans_before = list_plans(workdir)
	env = {k: v for k, v in os.environ.items() if k not in SECRET_ENV and k != "AI_ENGINE_READ_ONLY"}
	# claude_run_selected forces the read profile (a read-only, tracked-files
	# snapshot), but PLAN_AUDIT must edit plans and read the untracked input
	# bundle. So claude_run runs with the role's configured write profile
	# (isolated --mode workspace, no secrets), and only its exit 75 runs the
	# same isolated codex command; 76 and 80 are returned as they are, as in
	# claude_run_selected.
	env["SUPPORT_ROOT_DIR"] = str(support)
	instructions = support / "unattended_system_instructions.md"
	if instructions.is_file() and not instructions.is_symlink():
		env["SUPPORT_INSTRUCTIONS_FILE"] = str(instructions)
	runner = (
		'source "$0" || exit 2; role="$1"; prompt="$2"; out="$3"; work="$4"; shift 4; '
		'engine="$(ai_engine_for_role "${role}")" || engine=codex; '
		'if [ "${engine}" = "claude" ]; then rc=0; claude_run "${role}" "${prompt}" "${out}" "${work}" || rc=$?; '
		'[ "${rc}" -eq 75 ] || exit "${rc}"; fi; '
		'"$@" < "${prompt}" > "${out}"'
	)
	cmd = [
		"timeout", "-k", "30", str(AUDIT_TIMEOUT_SECONDS),
		"bash", "-c", runner, str(support / "scripts" / "ai_engine.sh"),
		ROLE, str(prompt), str(output), str(workdir),
		"bash", str(support / "scripts" / "codex_isolated_exec.sh"), "run", "--mode", "workspace", "--workdir", str(workdir), "--",
		"--ask-for-approval", "never", "exec", "--skip-git-repo-check", "--model", args.codex_model, "--sandbox", "workspace-write",
	]
	rc = subprocess.run(cmd, env=env).returncode
	return finish_audit(state, rc, output, plans_before)


def missing_plans(result: dict[str, Any], plans: list[str]) -> list[str]:
	"""Plans under docs/plans/ before the audit that classification[] does not list.

	The docs/completed/ alias counts only for a plan this result archives: an
	older completed plan with the same file name never hides a live plan.
	"""
	listed = {str(c.get("path") or "") for c in result.get("classification") or [] if isinstance(c, dict)}
	moved = {str(a.get("from") or "") for a in result.get("archived") or [] if isinstance(a, dict)}
	return [p for p in plans if p not in listed and not (p in moved and "docs/completed/" + p.rsplit("/", 1)[1] in listed)]


def finish_audit(state: dict[str, Any], rc: int, output: Path, plans: list[str] | None = None) -> int:
	if rc == CAPACITY_WAIT_RC:
		print(f"AI_ENGINE_CAPACITY_WAIT role={ROLE} outcome=deferred stage=plan_autopilot")
		state["audit"] = {"completed": False, "capacity_wait": True}
		save_state(state)
		write_outputs({"completed": "false", "capacity_wait": "true"})
		return 0
	if rc in (124, 137):
		return _audit_fail(state, "timeout")
	if rc != 0:
		return _audit_fail(state, f"engine_rc_{rc}")
	try:
		text = output.read_text(encoding="utf-8", errors="replace")
	except OSError:
		return _audit_fail(state, "no_output")
	result = extract_result(text)
	errors = validate_result(result) if result is not None else ["no JSON object found"]
	if not errors and plans is not None:
		# Every plan must be audited: a result that leaves plans out would be
		# reported as idle_all_done and save the marker.
		omitted = missing_plans(result, plans)
		if omitted:
			errors = [f"classification omits {len(omitted)} plan(s), e.g. {omitted[0]}"]
	if errors:
		for error in errors[:10]:
			print(f"::warning::plan audit result invalid: {_one_line(error, 200)}")
		return _audit_fail(state, "result_invalid")
	# Audit size for cost-per-plan accounting (issue #12060): integer counts
	# only, printed only once the result has validated. A new prefix, so the
	# PLAN_AUTOPILOT outcome= lines and their parsers stay unchanged.
	audit_plan_count = str(len(plans)) if plans is not None else "unknown"
	print(
		f"PLAN_AUTOPILOT_AUDIT_SIZE plans={audit_plan_count}"
		f" classified={len(result.get('classification') or [])}"
		f" archived={len(result.get('archived') or [])}"
		f" refreshed={len(result.get('refreshed') or [])}"
	)
	state["audit"] = {"completed": True, "result": result}
	save_state(state)
	write_outputs({"completed": "true", "capacity_wait": "false"})
	return 0


def _audit_fail(state: dict[str, Any], reason: str) -> int:
	state["audit"] = {"completed": False}
	state["error"] = {"stage": "audit", "reason": reason}
	save_state(state)
	log_line("error", reason, stage="audit")
	write_outputs({"completed": "false", "capacity_wait": "false"})
	return 1


# --------------------------------------------------------------------------
# apply
# --------------------------------------------------------------------------

def _git(workdir: Path, *args: str, env: dict[str, str] | None = None, check: bool = True, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
	base_env = {k: v for k, v in os.environ.items() if k not in SECRET_ENV}
	base_env.update({
		"GIT_TERMINAL_PROMPT": "0",
		"GIT_AUTHOR_NAME": "github-actions[bot]", "GIT_COMMITTER_NAME": "github-actions[bot]",
		"GIT_AUTHOR_EMAIL": "41898282+github-actions[bot]@users.noreply.github.com",
		"GIT_COMMITTER_EMAIL": "41898282+github-actions[bot]@users.noreply.github.com",
	})
	base_env.update(env or {})
	proc = subprocess.run(["git", "-C", str(workdir), *args], capture_output=True, text=True, env=base_env, input=input_text)
	if check and proc.returncode != 0:
		raise ApplyError("git_failed", f"git {args[0]} rc={proc.returncode}")
	return proc


def staged_changes(workdir: Path) -> list[dict[str, str]]:
	"""Parse `git diff --cached --raw -M -z` into {status, old_mode, new_mode, old_sha, new_sha, path, from}."""
	raw = _git(workdir, "diff", "--cached", "--raw", "-M", "-z", "--no-abbrev", "HEAD").stdout
	parts = raw.split("\0")
	changes: list[dict[str, str]] = []
	i = 0
	while i < len(parts):
		head = parts[i]
		if not head:
			i += 1
			continue
		fields = head.lstrip(":").split()
		if len(fields) < 5:
			raise ApplyError("diff_unparsable", head[:80])
		old_mode, new_mode, status = fields[0], fields[1], fields[4]
		shas = {"old_sha": fields[2], "new_sha": fields[3]}
		if status.startswith(("R", "C")):
			changes.append({"status": status[0], "old_mode": old_mode, "new_mode": new_mode, "from": parts[i + 1], "path": parts[i + 2], **shas})
			i += 3
		else:
			changes.append({"status": status[0], "old_mode": old_mode, "new_mode": new_mode, "from": "", "path": parts[i + 1], **shas})
			i += 2
	return changes


def registry_blocks(text: str) -> tuple[str, dict[str, str]]:
	preamble: list[str] = []
	blocks: dict[str, list[str]] = {}
	current: str | None = None
	for line in text.splitlines(keepends=True):
		if line.startswith("### "):
			current = line.strip()
			blocks.setdefault(current, [])
		if current is None:
			preamble.append(line)
		else:
			blocks[current].append(line)
	return "".join(preamble), {k: "".join(v).rstrip() for k, v in blocks.items()}


def removed_registry_paths(old_text: str, new_text: str) -> tuple[list[str], list[str]]:
	"""Return (removed headings, paths they name). Raise when the edit is not a pure removal."""
	old_pre, old_blocks = registry_blocks(old_text)
	new_pre, new_blocks = registry_blocks(new_text)
	if old_pre.rstrip() != new_pre.rstrip():
		raise ApplyError("diff_outside_allowlist", "registry preamble changed")
	for heading, body in new_blocks.items():
		if old_blocks.get(heading) != body:
			raise ApplyError("diff_outside_allowlist", "registry entry added or edited")
	removed = [h for h in old_blocks if h not in new_blocks]
	paths: list[str] = []
	for heading in removed:
		if PERMANENT_RE.search(old_blocks[heading]):
			raise ApplyError("diff_outside_allowlist", "a permanent registry entry was removed")
		for span in re.findall(r"`([^`]+)`", heading):
			if re.fullmatch(r"[A-Za-z0-9._/-]{1,300}", span) and "/" in span and ".." not in span.split("/"):
				if _protected(span):
					raise ApplyError("diff_outside_allowlist", f"registry entry names a protected path: {span}")
				paths.append(span)
	return removed, paths


def _protected(path: str) -> bool:
	"""Directories and protected paths are never deleted by the unattended sweep."""
	return path.endswith("/") or path.startswith(PROTECTED_PREFIXES) or path in PROTECTED_PATHS


def _covered(path: str, named: list[str]) -> bool:
	return any(path == n or (n.endswith("/") and path.startswith(n)) for n in named)


def check_diff(changes: list[dict[str, str]], result: dict[str, Any], in_flight: list[str], registry_old: str, registry_new: str | None, changelog_name: str, completed_exists: set[str], completed_head_blobs: dict[str, str] | None = None) -> dict[str, list[str]]:
	"""Validate staged changes against the allowlist and the result. Returns commit groups.

	completed_head_blobs maps a docs/completed/ path to its blob at HEAD; an
	archive of a plan whose identical copy is already there is just the
	deletion of the live copy (/audit-plans step 7, byte-identical case).
	"""
	refreshed = {r["path"] for r in result["refreshed"]}
	archived = {a["from"]: a["to"] for a in result["archived"]}
	removal_paths = [r["script_path"] for r in result["removals"]]
	in_flight_set = set(in_flight)
	groups: dict[str, list[str]] = {"refresh": [], "archive": [], "sweep": []}
	modified_plans: set[str] = set()
	moved_plans: set[str] = set()
	deletions: list[str] = []
	# Archive halves written as delete + add: source plan -> deleted blob, and
	# completed target -> written blob. Both must pair up with equal content.
	archive_deleted: dict[str, str] = {}
	archive_written: dict[str, str] = {}
	registry_touched = False
	for change in changes:
		status, path, old = change["status"], change["path"], change["from"]
		if change["new_mode"] in ("120000", "160000") or change["old_mode"] in ("120000", "160000"):
			raise ApplyError("diff_outside_allowlist", f"symlink or submodule {path}")
		if status in ("M", "R") and change["old_mode"] != change["new_mode"]:
			raise ApplyError("diff_outside_allowlist", f"mode change {path}")
		if status == "A" and change["new_mode"] != "100644":
			raise ApplyError("diff_outside_allowlist", f"mode {change['new_mode']} {path}")
		for touched in (path, old):
			if touched and touched in in_flight_set:
				raise ApplyError("diff_outside_allowlist", f"in-flight plan {touched}")
		if status == "M" and PLAN_PATH_RE.match(path):
			modified_plans.add(path)
			groups["refresh"].append(path)
		elif status == "R" and PLAN_PATH_RE.match(old) and archived.get(old) == path:
			if change.get("old_sha") != change.get("new_sha"):
				raise ApplyError("diff_outside_allowlist", f"archive changed the plan content: {old}")
			moved_plans.add(old)
			groups["archive"] += [old, path]
		elif status == "D" and PLAN_PATH_RE.match(path) and path in archived and archived[path] in completed_exists:
			moved_plans.add(path)
			archive_deleted[path] = change.get("old_sha", "")
			groups["archive"].append(path)
		elif status == "A" and path in archived.values() and path in completed_exists:
			# Only a new file: an `M` would replace an earlier completed plan.
			archive_written[path] = change.get("new_sha", "")
			groups["archive"].append(path)
		elif status == "M" and path == REGISTRY_PATH:
			registry_touched = True
			groups["sweep"].append(path)
		elif status == "A" and path == changelog_name and result["removals"]:
			groups["sweep"].append(path)
		elif status == "D":
			deletions.append(path)
			groups["sweep"].append(path)
		else:
			raise ApplyError("diff_outside_allowlist", f"{status} {path}")
	head_blobs = completed_head_blobs or {}
	for source, blob in archive_deleted.items():
		target = archived[source]
		if blob and archive_written.get(target) == blob:
			continue
		# The identical plan is already archived and left untouched (an `M` or
		# `D` of it is refused above or below): removing the live copy is the
		# whole archive. A different archive copy is never replaced.
		if blob and target not in archive_written and head_blobs.get(target) == blob:
			continue
		raise ApplyError("diff_outside_allowlist", f"archive target does not carry the plan content: {archived[source]}")
	for target in archive_written:
		if not any(archived[source] == target for source in archive_deleted):
			raise ApplyError("diff_outside_allowlist", f"completed plan written without its archive move: {target}")
	for path in deletions:
		if _protected(path):
			raise ApplyError("diff_outside_allowlist", f"deletion of a protected path: {path}")
	named: list[str] = []
	if registry_touched:
		if registry_new is None:
			raise ApplyError("diff_outside_allowlist", "registry missing")
		removed, named = removed_registry_paths(registry_old, registry_new)
		if not removed:
			raise ApplyError("diff_outside_allowlist", "registry edited without removing an entry")
	for path in deletions:
		if not _covered(path, named):
			raise ApplyError("diff_outside_allowlist", f"deletion not named by a removed registry entry: {path}")
	if modified_plans != refreshed - moved_plans:
		raise ApplyError("result_mismatch", "modified plans differ from refreshed[]")
	if moved_plans != set(archived):
		raise ApplyError("result_mismatch", "moved plans differ from archived[]")
	for path in deletions:
		if not _covered(path, removal_paths):
			raise ApplyError("result_mismatch", f"deletion not listed in removals[]: {path}")
	for removal in removal_paths:
		if removal not in named or not any(_covered(d, [removal]) for d in deletions):
			raise ApplyError("result_mismatch", f"removal without a deletion or registry entry: {removal}")
	if result["removals"] and not registry_touched:
		raise ApplyError("result_mismatch", "removals[] without a registry edit")
	# The reverse: every removed registry entry must be a reported removal,
	# so no entry is dropped without preflight evidence.
	if registry_touched:
		if len(removed) > len(result["removals"]):
			raise ApplyError("result_mismatch", "registry entry removed without a removals[] entry")
		for path in named:
			if path not in removal_paths:
				raise ApplyError("result_mismatch", f"registry entry removed without a removals[] entry: {path}")
	return groups


def completed_blobs_at_head(workdir: Path) -> dict[str, str]:
	"""docs/completed/*.md path -> blob SHA at HEAD (regular files only); {} on any error."""
	proc = _git(workdir, "ls-tree", "-z", "HEAD", "--", "docs/completed/", check=False)
	blobs: dict[str, str] = {}
	if proc.returncode != 0:
		print(f"::warning::plan autopilot: git ls-tree of docs/completed/ failed rc={proc.returncode}; identical-archive dedup disabled")
		return blobs
	for entry in proc.stdout.split("\0"):
		meta, _, path = entry.partition("\t")
		fields = meta.split()
		if len(fields) == 3 and fields[0] == "100644" and fields[1] == "blob" and re.fullmatch(r"docs/completed/[A-Za-z0-9._-]{1,200}\.md", path):
			blobs[path] = fields[2]
	return blobs


def branch_name(today: str, sha: str) -> str:
	return f"{BRANCH_PREFIX}{today}-{sha[:7]}"


def push_env(token: str) -> dict[str, str]:
	header = base64.b64encode(f"x-access-token:{token}".encode()).decode()
	return {
		"GIT_TERMINAL_PROMPT": "0",
		"GIT_CONFIG_COUNT": "1",
		"GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
		"GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {header}",
	}


def _strip_auto_close(text: str) -> str:
	"""Remove auto-close references until none is left.

	One pass is not enough: removing `fix #1` from `Fixes fix #1#2` leaves
	`Fixes #2`. Every substitution shortens the text, so the loop ends.
	"""
	previous = None
	while previous != text:
		previous, text = text, AUTO_CLOSE_RE.sub("", text)
	return text


def _pr_text(text: Any, limit: int) -> str:
	"""Model- or plan-derived PR body text with auto-close references removed.

	The lint refuses keywords against tracking issues only; a "Closes #N" for
	an ordinary issue would pass it and close #N when the maintenance PR merges.
	"""
	return _strip_auto_close(_one_line(text, limit)).strip()


def build_pr_body(result: dict[str, Any], refs_info: dict[int, dict[str, Any]], status_issue: str) -> str:
	lines = ["Plan autopilot maintenance from an unattended `/audit-plans` run (`scripts/plan_autopilot.py`).", ""]
	if result["refreshed"]:
		lines += ["## Refreshed plans", ""]
		for item in result["refreshed"]:
			lines.append(f"- `{item['path']}` — stale: {_pr_text(item['stale'], 400)} → changed: {_pr_text(item['changed'], 400)}")
		lines.append("")
	if result["archived"]:
		lines += ["## Archived plans", ""]
		for item in result["archived"]:
			lines.append(f"- `{item['from']}` → `{item['to']}` — Refs #{int(item['refs_issue'])}")
		lines.append("")
	descoped: list[str] = []
	for number, info in sorted(refs_info.items()):
		if TRACKING_LABEL in info.get("labels", []) and info.get("unchecked"):
			for box in info["unchecked"]:
				descoped.append(f"- #{number}: {_pr_text(box, 200)} — not shipped by the project; the plan autopilot audit found every plan goal present on the default branch (see the evidence above).")
	if descoped:
		lines += ["## De-scoped phases", ""] + descoped + [""]
	if result["removals"]:
		lines += ["## Removed scripts", ""]
		for item in result["removals"]:
			lines.append(f"- `{item['script_path']}` ({_pr_text(item['entry_title'], 200)}) — trigger met; preflight evidence:")
			for check in item["preflight"][:20]:
				lines.append(f"  - {_pr_text(check['check'], 300)} → {_pr_text(check['result'], 300)}")
		lines.append("")
	if status_issue:
		lines.append(f"Refs #{status_issue}")
	return "\n".join(lines).strip() + "\n"


def lookup_refs(repo: str, result: dict[str, Any]) -> dict[int, dict[str, Any]]:
	info: dict[int, dict[str, Any]] = {}
	for item in result["archived"][:MAX_REFS_LOOKUPS]:
		number = int(item["refs_issue"])
		if number in info:
			continue
		issue = gh_api(f"repos/{repo}/issues/{number}")
		if not isinstance(issue, dict):
			raise ReadError(f"issue {number} unreadable")
		labels = [str(label.get("name") or "") for label in issue.get("labels") or [] if isinstance(label, dict)]
		unchecked = re.findall(r"^\s*[-*] \[ \] (.+)$", str(issue.get("body") or ""), re.M)
		info[number] = {"labels": labels, "unchecked": unchecked[:50]}
	return info


def run_lint(support: Path, body: str, commits: str, repo: str) -> bool:
	out_dir = state_dir()
	body_file = out_dir / "pr_body.md"
	commit_file = out_dir / "commit_messages.txt"
	body_file.write_text(body, encoding="utf-8")
	commit_file.write_text(commits, encoding="utf-8")
	proc = subprocess.run([sys.executable, "-I", "-B", str(support / "scripts" / "lint_pr_body_auto_close.py"),
		"--pr-body-file", str(body_file), "--commit-messages-file", str(commit_file), "--repo", repo], capture_output=True, text=True)
	sys.stdout.write(proc.stdout[-2000:])
	sys.stderr.write(proc.stderr[-2000:])
	return proc.returncode == 0


def audit_base_superseded(repo: str, sha: str) -> bool:
	"""Issue #12704: True when the default branch moved past the audited SHA
	with a change under docs/plans/, docs/completed/ or REGISTRY_PATH.

	One git/ref read, plus one compare read only when the tip moved. Fails
	safe: a non-`ahead` status (force push), a missing or possibly truncated
	file list also count as superseded. Raises ReadError on a failed read.
	"""
	if not SHA_RE.fullmatch(sha or ""):
		raise ReadError("audited commit SHA is not valid")
	tip = read_default_branch_tip(repo, _default_branch())
	if tip == sha:
		return False
	compare = gh_api(f"repos/{repo}/compare/{sha}...{tip}")
	if not isinstance(compare, dict):
		raise ReadError(f"GET repos/{repo}/compare: not an object")
	files = compare.get("files")
	if str(compare.get("status") or "") != "ahead" or not isinstance(files, list) or len(files) >= COMPARE_FILES_CAP:
		return True
	for item in files:
		if not isinstance(item, dict):
			return True
		for key in ("filename", "previous_filename"):
			name = str(item.get(key) or "")
			if name == REGISTRY_PATH or name.startswith(SUPERSEDING_PATH_PREFIXES):
				return True
	return False


def run_apply(repo: str, workdir: Path, support: Path, state: dict[str, Any], token: str, today: str) -> dict[str, Any]:
	result = (state.get("audit") or {}).get("result")
	if not isinstance(result, dict):
		raise ApplyError("no_result", "audit result missing")
	if auto_decide_enabled():
		# Issue #10848: a decision is applied only once collect forwarded a
		# complete answer set for it; a held (or never answered) plan reported
		# as applied would land in the maintenance PR without that answer.
		forwarded = set((state.get("collect") or {}).get("answers") or [])
		unbacked = sorted({str(i.get("path")) for i in result.get("applied_decisions") or [] if isinstance(i, dict)} - forwarded)
		if unbacked:
			raise ApplyError("result_mismatch", f"applied_decisions without a collected answer: {', '.join(_one_line(p, 120) for p in unbacked[:5])}")
	gate = state.get("gate") or {}
	status_issue = str(gate.get("status_issue") or "")
	input_dir = workdir / INPUT_DIR
	# The model's input bundle never reaches the maintenance PR.
	if input_dir.is_symlink() or input_dir.is_file():
		input_dir.unlink()
	elif input_dir.is_dir():
		shutil.rmtree(input_dir)
	sha = _git(workdir, "rev-parse", "HEAD").stdout.strip()
	# Issue #12704: checked before anything is written, so a superseded audit
	# pushes, opens, dispatches and records nothing (also when it changed no
	# file: its recommendation is just as stale).
	if audit_base_superseded(repo, sha):
		print(f"::notice::plan autopilot dropped the audit result: the default branch changed plan files since {sha[:7]}")
		return {"pr_number": "", "edited_plans": [], "branch": "", "dropped": "default_branch_moved"}
	_git(workdir, "add", "-A")
	changes = staged_changes(workdir)
	if not changes:
		_git(workdir, "reset", "-q")
		return {"pr_number": "", "edited_plans": [], "branch": ""}
	registry_old = _git(workdir, "show", f"HEAD:{REGISTRY_PATH}", check=False).stdout
	registry_file = workdir / REGISTRY_PATH
	registry_new = registry_file.read_text(encoding="utf-8") if registry_file.is_file() and not registry_file.is_symlink() else None
	completed_exists = {f"docs/completed/{p.name}" for p in (workdir / "docs" / "completed").glob("*.md")} if (workdir / "docs" / "completed").is_dir() else set()
	changelog = f"changelog.d/plan-autopilot-{today}-{sha[:7]}.md"
	# The gate's listing is up to an audit old: a project that started since
	# then owns its plans, so they are re-read here (one listing).
	tracking = [t for t in gh_list(f"repos/{repo}/issues?labels={TRACKING_LABEL}&state=open") if not t.get("pull_request")]
	in_flight = sorted(set(gate.get("in_flight") or []) | set(in_flight_plans(tracking)))
	groups = check_diff(changes, result, in_flight, registry_old, registry_new, changelog, completed_exists, completed_blobs_at_head(workdir))
	refs_info = lookup_refs(repo, result)
	_git(workdir, "reset", "-q")
	if not status_issue:
		# First run: report creates the status issue only after this step, so
		# create it now (report then fills in its body) and the maintenance
		# PR body and commits can carry `Refs #N`. The gate proceeded, so its
		# status-issue listing succeeded and found none: no duplicate.
		ensure_label(repo, STATUS_LABEL)
		created = gh_api(f"repos/{repo}/issues", "POST", {"title": "Plan autopilot status", "body": f"# Plan autopilot status\n\nAudit in progress.\n\n{TRACKER_MARKER}\n", "labels": [STATUS_LABEL]})
		status_issue = str((created or {}).get("number") or "")
		if status_issue:
			gate["status_issue"] = status_issue
			state["gate"] = gate
	ref_suffix = f"\n\nRefs #{status_issue}" if status_issue else ""
	messages = MAINTENANCE_COMMIT_SUBJECTS
	commit_log: list[str] = []
	for key in ("refresh", "archive", "sweep"):
		paths = groups[key]
		if not paths:
			continue
		_git(workdir, "add", "-A", "--", *sorted(set(paths)))
		message = messages[key] + ref_suffix
		_git(workdir, "commit", "-q", "-F", "-", input_text=message)
		commit_log.append(message)
	body = build_pr_body(result, refs_info, status_issue)
	if not run_lint(support, body, "\n\n".join(commit_log), repo):
		raise ApplyError("pr_body_lint", "lint_pr_body_auto_close.py rejected the PR body")
	env = push_env(token)
	base = branch_name(today, sha)
	branch = ""
	for candidate in (base, f"{base}-2", f"{base}-3"):
		probe = _git(workdir, "ls-remote", "--heads", "origin", f"refs/heads/{candidate}", env=env, check=False)
		if probe.returncode != 0:
			raise ApplyError("push_failed", "ls-remote failed")
		if not probe.stdout.strip():
			branch = candidate
			break
	if not branch:
		raise ApplyError("push_failed", "branch name collision")
	# Issue #12704: read the tip again right before the push, so a plan
	# change that landed during the lookups and lint above is not missed.
	if audit_base_superseded(repo, sha):
		print(f"::notice::plan autopilot dropped the audit result before the push: the default branch changed plan files since {sha[:7]}")
		return {"pr_number": "", "edited_plans": [], "branch": "", "dropped": "default_branch_moved"}
	if _git(workdir, "push", "-q", "origin", f"HEAD:refs/heads/{branch}", env=env, check=False).returncode != 0:
		raise ApplyError("push_failed", "git push failed")
	title = "Plan autopilot: refresh, archive and sweep plans"
	pr = gh_api(f"repos/{repo}/pulls", "POST", {"title": title, "head": branch, "base": _default_branch(), "body": body, "draft": False})
	number = str((pr or {}).get("number") or "")
	edited = sorted({r["path"] for r in result["refreshed"]} | {a["from"] for a in result["archived"]})
	return {"pr_number": number, "edited_plans": edited, "branch": branch}


def cmd_apply(args: argparse.Namespace) -> int:
	state = load_state()
	try:
		# The date the model was given (collect), so the changelog fragment
		# name still matches when the audit crosses 00:00 UTC.
		today = str(((state.get("collect") or {}).get("input") or {}).get("today") or "")
		if not re.fullmatch(r"[0-9]{8}", today):
			today = _now().strftime("%Y%m%d")
		applied = run_apply(args.repo, Path(args.workdir), Path(args.support), state, os.environ.get("GH_TOKEN", ""), today)
	except (ApplyError, ReadError) as exc:
		reason = exc.reason if isinstance(exc, ApplyError) else "read_failed"
		detail = exc.detail if isinstance(exc, ApplyError) else str(exc)
		print(f"::error::plan autopilot apply refused: {_one_line(detail, 300)}")
		state["error"] = {"stage": "apply", "reason": reason}
		save_state(state)
		log_line("error", reason, stage="apply")
		return 1
	except Exception as exc:
		# Observability only (workflow log analysis 2027-01-02, R3/C1): the apply
		# step failed with a traceback and no structured line. Log a reason built
		# from the class name only (never the message), sanitized to the
		# collector's [a-z_]{1,40} pattern, then re-raise unchanged so the exit
		# code and traceback stay as before.
		unexpected_reason = "unexpected_" + re.sub(r"[^a-z_]", "_", type(exc).__name__.lower())
		log_line("error", unexpected_reason[:40], stage="apply")
		raise
	state["apply"] = applied
	save_state(state)
	write_outputs({"pr_number": applied["pr_number"], "edited_plans": ",".join(applied["edited_plans"])})
	return 0


# --------------------------------------------------------------------------
# decisions
# --------------------------------------------------------------------------

def ensure_label(repo: str, name: str) -> None:
	color, description = LABEL_CONTRACT[name]
	try:
		gh_api(f"repos/{repo}/labels", "POST", {"name": name, "color": color, "description": description})
	except ReadError as exc:
		if "already_exists" not in str(exc) and "already exists" not in str(exc):
			raise


def decision_body(path: str, questions: str, auto_status: dict[str, Any] | None = None) -> str:
	"""The decision issue body. auto_status=None gives exactly the pre-#10848 body."""
	lines = [
		f"The plan autopilot could not refresh `{path}` without a decision.",
		"",
		"Answer in a comment with one line per question, for example `Q1: A`.",
		"Do not start the comment with `/answer`: that command starts the plan workflow on this issue.",
		"A later audit applies the answer in its maintenance PR and then closes this issue.",
		"",
	]
	decided = [q for q in (auto_status or {}).get("decided") or [] if QUESTION_ID_RE.fullmatch(str(q))]
	waiting = [q for q in (auto_status or {}).get("waiting") or [] if QUESTION_ID_RE.fullmatch(str(q))]
	if decided or waiting:
		lines += [
			f"Auto-decided: {', '.join(decided)}. The plan autopilot picked each question's RECOMMENDED option (see the auto-decisions comment). To change a pick, reply with a line such as `{decided[0]}: B`."
			if decided else "Auto-decided: none. Every question below waits for a repository member.",
			f"Waiting for you: {', '.join(waiting)} (funds, trading behaviour, keys, wallets or accounts)." if waiting else "Waiting for you: none. The next audit applies these decisions.",
		]
		# Which keyword held each guard-held question, so a false positive is
		# visible without a code read (#12367). A question held only by the
		# model's tag or a stored hold has no entry.
		guard_terms = (auto_status or {}).get("guard_terms") or {}
		matched = [f"{q} (`{guard_terms[q]}`)" for q in waiting if isinstance(guard_terms.get(q), str) and guard_terms[q]]
		if matched:
			lines.append(f"Keyword guard matches: {', '.join(matched)}.")
		lines.append("")
	return "\n".join(lines + [
		"## Questions",
		"",
		_clean(questions),
		"",
		f"<!-- ai:plan-decision:v1 plan={path} -->",
	])


def _auto_intro(waiting: list[str]) -> str:
	return (
		"The plan autopilot picked each question's RECOMMENDED option from the repository evidence its audit read "
		"(`PLAN_AUTOPILOT_AUTO_DECIDE_ENABLED`). To change a pick, reply with a line such as `Q1: B`: a repository "
		"member's reply overrides the pick for that question. Do not start the comment with `/answer`. "
		"Questions that commit funds, set trading behaviour or touch keys, wallets or accounts are never auto-decided. "
		f"Waiting for you: {', '.join(waiting) if waiting else 'none'}."
	)


def _auto_decide_plan(path: str, plain_body: str, declared: list[str], entry: dict[str, Any], same_questions: bool, full_questions: str = "", refused: bool = False, refused_now: bool = False, sticky_human: list[str] | None = None, released_guard: list[str] | None = None) -> dict[str, Any]:
	"""What auto-decide writes for one decision issue (issue #10848); no GitHub call.

	outcome is "disabled" (switch off), "skipped" (helper missing) or "pending"
	(write decided by _auto_decide_write). refused: the audit asked the same
	questions again after collect forwarded a complete answer set, so it did
	not take those answers; every question then waits for a member (until the
	questions change) instead of re-forwarding the same picks. refused_now:
	this run is the one that refused (collect forwarded the set); only then
	are the carried member answers dropped, so answers members give after
	the refusal still count. sticky_human (issue #12671): the holds that did
	not come from the keyword guard (this run's model tags plus stored holds
	not in guard_hold_ids); guard_hold lists the guard-only holds a later
	run may release. None (no origin known) records no guard-only hold.
	released_guard: stored guard-only holds run_decisions released this
	run; one held again here (truncated or refused) stays in guard_hold so
	a later run can still release it.
	"""
	if not auto_decide_enabled():
		return {"outcome": "disabled", "status": None, "decided": [], "human": set(), "guard_hold": []}
	helper = _auto_decisions_module()
	if helper is None:
		return {"outcome": "skipped", "status": None, "decided": [], "human": set(), "guard_hold": []}
	# The text collect parses later: the issue body's own Questions section.
	body_questions = decision_questions(plain_body)
	parsed = helper.parse_questions(body_questions)
	human = _human_only_set(parsed, declared, body_questions)
	guard_terms = _guard_terms(parsed, body_questions)
	order = _question_order(parsed)
	hidden: list[str] = []
	truncated = False
	if full_questions:
		hidden = sorted(set(_question_order(helper.parse_questions(full_questions))) - set(order), key=lambda q: int(q[1:]))
		# A cut inside a question's options is a cut too, even with no Q-ID lost.
		truncated = bool(hidden) or len(_clean(full_questions, MAX_TEXT + 1)) > MAX_TEXT
	if truncated or refused:
		# The issue body cut the questions at MAX_TEXT: a question past the
		# cut (maybe human-only) is not on the issue, so nothing is decided.
		# A refused answer set is not offered again either.
		human.update(order)
	decided = [d for d in parsed.get("decisions") or [] if str(d["qid"]) not in human]
	answered = set(entry.get("member_qids") or []) if same_questions and not refused_now else set()
	waiting = [q for q in order if q in human and q not in answered]
	guard_hold: list[str] = []
	if sticky_human is not None:
		# Issue #12671: holds that came only from HUMAN_ONLY_GUARD_RE. A
		# model tag, a member answer (current or carried), a question with
		# no RECOMMENDED pick, a combined pick or an unreadable Q-ID keeps
		# the hold sticky instead.
		sticky = {str(q) for q in sticky_human}
		sticky.update(str(q) for q in entry.get("member_qids") or [])
		sticky.update(answered)
		sticky.update(str(q) for q in parsed.get("undecided") or [])
		for decision in parsed.get("decisions") or []:
			if len(decision.get("picked") or []) != 1:
				sticky.add(str(decision["qid"]))
		guard_origin = set(guard_terms) | {str(q) for q in released_guard or []}
		guard_hold = sorted((q for q in guard_origin if q in human and q not in sticky and QUESTION_ID_RE.fullmatch(q)), key=lambda q: int(q[1:]))
	if not parsed.get("decisions"):
		# No question carries a RECOMMENDED option (a question set written
		# before #10848): nothing to decide and no waiting list to announce.
		waiting = []
	else:
		# A question past the cut stays waiting (it is stored in
		# human_only_open), so collect never counts the plan complete and
		# dispatch skips it until the audit asks a shorter question set.
		waiting += hidden
	body = ""
	if decided or waiting or entry.get("auto_comment_id"):
		# Rendered from scratch for the current question set: AD numbering
		# restarts at 1 and entries left from older questions drop out, so a
		# re-run edits the one comment in place instead of appending.
		body = helper.render([], {"decisions": decided}, AUTO_DECIDE_SOURCE, intro=_auto_intro(waiting))["body"]
	return {
		"outcome": "pending",
		"status": {"decided": [str(d["qid"]) for d in decided], "waiting": waiting, "guard_terms": {q: guard_terms[q] for q in waiting if q in guard_terms}},
		"decided": decided,
		"human": human,
		"waiting": waiting,
		"member_qids": sorted(answered, key=lambda q: int(q[1:])),
		"body": body,
		"plain_body": plain_body,
		"refused": refused,
		"guard_hold": guard_hold,
	}


def _auto_status_shown(plan: dict[str, Any]) -> bool:
	"""Whether the decision issue body carries the auto-decide status lines."""
	status = plan.get("status") or {}
	return bool(status.get("decided") or status.get("waiting"))


def _comment_missing(exc: Exception) -> bool:
	"""A failed comment edit that proves the comment is gone (HTTP 404)."""
	text = str(exc)
	return "HTTP 404" in text or "Not Found" in text


def _auto_decide_write(repo: str, path: str, number: int, plan: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
	"""Post or edit the auto-decisions comment; returns the marker fields to keep."""
	outcome = plan["outcome"]
	fields: dict[str, Any] = {}
	failed = False
	if outcome == "pending":
		body = plan["body"]
		digest = hashlib.sha256(body.encode("utf-8")).hexdigest() if body else ""
		try:
			comment_id = max(int(entry.get("auto_comment_id") or 0), 0)
		except (TypeError, ValueError):
			comment_id = 0
		if not body:
			outcome = "skipped"
		elif comment_id and digest == entry.get("auto_hash"):
			outcome = "skipped"
		else:
			try:
				if comment_id:
					try:
						gh_api(f"repos/{repo}/issues/comments/{comment_id}", "PATCH", {"body": body})
						outcome = "updated"
					except ReadError as exc:
						# Only a comment that is gone is replaced; any other
						# failure (timeout, 5xx, rate limit) is retried next run.
						if not _comment_missing(exc):
							raise
						print(f"::warning::plan autopilot: auto-decisions comment {comment_id} is gone ({_one_line(exc, 200)}); posting a new one.")
						comment_id = 0
				if not comment_id:
					created = gh_api(f"repos/{repo}/issues/{number}/comments", "POST", {"body": body})
					comment_id = int((created or {}).get("id") or 0)
					outcome = "posted"
			except ReadError as exc:
				# Fail open: the comment is optional, so its write never stops
				# the other decision issues, the closes or the dispatch. Nothing
				# is recorded as written, so the next run writes it again.
				print(f"::warning::plan autopilot: auto-decisions comment write for issue #{number} failed ({_one_line(exc, 200)}); the next run retries it.")
				outcome = "skipped"
				failed = True
				digest = ""
				if _auto_status_shown(plan):
					# The body must not point at a comment that was not written.
					try:
						gh_api(f"repos/{repo}/issues/{number}", "PATCH", {"body": plan["plain_body"]})
					except ReadError as body_exc:
						print(f"::warning::plan autopilot: decision issue #{number} body reset failed ({_one_line(body_exc, 200)}).")
			# The next collect must read the new or edited comment.
			fields["comments"] = -1
		fields.update({
			"auto_comment_id": comment_id,
			"auto_hash": digest if comment_id else "",
			"auto_decided": 0 if failed else len(plan["decided"]),
			"human_only_open": list(plan["waiting"]),
			# Never stripped when a member answers (human_only_open is): the
			# hold outlives the reply while the question is unchanged.
			"human_only_ids": sorted((str(q) for q in plan["human"] if QUESTION_ID_RE.fullmatch(str(q))), key=lambda q: int(q[1:])),
			# Issue #12671: the subset held only by the keyword guard; a
			# later run releases one once the guard stops matching it.
			"guard_hold_ids": list(plan.get("guard_hold") or []),
			"member_qids": list(plan["member_qids"]),
		})
		if plan.get("refused"):
			fields["auto_refused"] = True
	auto_log_line(path, number, 0 if failed else len(plan["decided"]), len(plan["human"]), outcome)
	return fields


def _reask_decision(repo: str, entry: dict[str, Any], pr_cache: dict[str, str]) -> tuple[bool, str]:
	"""Whether a recently applied decision's plan is asked again (issue #12598).

	Returns (skip, reason). Anything unknown asks again, as before the guard.
	"""
	head = str(entry.get("head_blob") or "")
	before = str(entry.get("blob_before") or "")
	after = str(entry.get("blob_after") or "")
	if not head or not after:
		return False, "unknown_blob"
	if head == after:
		# Unchanged since the decision was applied (also when it needed no edit).
		return True, "recently_applied"
	pr = str(entry.get("pr") or "")
	if pr and before and head == before:
		# The audit base does not carry the applying PR yet: merged (the base
		# predates it) or closed unmerged (the decision never landed).
		# §14 audit: the gate lists only open PRs and collect only open issues,
		# so no existing call says whether this PR merged. Read lazily, at most
		# once per PR per run, and only in this case.
		if pr not in pr_cache:
			try:
				got = gh_api(f"repos/{repo}/pulls/{pr}")
			except ReadError as exc:
				print(f"::warning::plan autopilot PR #{pr} read failed: {_one_line(exc, 300)}")
				got = None
			if not isinstance(got, dict):
				pr_cache[pr] = "read_failed"
			elif got.get("merged_at"):
				pr_cache[pr] = "merged"
			elif got.get("state") == "closed":
				pr_cache[pr] = "closed"
			else:
				pr_cache[pr] = "open"
		status = pr_cache[pr]
		if status == "merged":
			return True, "recently_applied"
		if status == "read_failed":
			return False, "pr_read_failed"
		if status == "closed":
			return False, "applying_pr_not_merged"
		return False, "applying_pr_open"
	return False, "plan_changed"


def run_decisions(repo: str, state: dict[str, Any], workdir: Path | None = None, applied_sink: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
	result = (state.get("audit") or {}).get("result") or {}
	known = dict(((state.get("collect") or {}).get("decision_issues") or {}))
	pr_number = str((state.get("apply") or {}).get("pr_number") or "")
	# The answer window restarts at the moment collect read the comments (the
	# comment count saved below is from then too), never at this later step.
	now = str((state.get("collect") or {}).get("collected_at") or "") or _iso(_now())
	asked_questions = (state.get("collect") or {}).get("asked_questions") or {}
	held = set((state.get("collect") or {}).get("held") or [])
	# Plans whose complete answer set collect forwarded to this audit.
	forwarded = set((state.get("collect") or {}).get("answers") or [])
	opened: dict[str, int] = {}
	closed: list[int] = []
	# Issue #12598: a plan with no open decision issue whose decision this
	# autopilot applied recently is not asked again while its file is unchanged.
	recent = (state.get("collect") or {}).get("recent_applied") or {}
	if not isinstance(recent, dict):
		recent = {}
	pr_cache: dict[str, str] = {}
	suppressed: set[str] = set()
	pending: list[dict[str, Any]] = []
	for item in result.get("needs_decision") or []:
		path = item["path"]
		entry = recent.get(path)
		if not known.get(path) and isinstance(entry, dict):
			skip, why = _reask_decision(repo, entry, pr_cache)
			if skip:
				decision_log_line("skip", why, path, entry.get("issue"))
				suppressed.add(path)
				continue
			decision_log_line("open", why, path, entry.get("issue"))
		pending.append(item)
	if pending:
		ensure_label(repo, DECISION_LABEL)
	for item in pending:
		path = item["path"]
		body = decision_body(path, item["questions"])
		existing = known.get(path)
		# Same questions as the issue already asks: an answer posted during
		# the audit still fits them, so the window keeps starting at collect.
		# New or changed questions: the window starts when they are written,
		# so a late answer to the old questions is never paired with them.
		same_questions = bool(existing) and asked_questions.get(path) == decision_questions(body)
		refused = same_questions and (path in forwarded or bool((existing or {}).get("auto_refused")))
		declared_human = list(item.get("human_only") or [])
		# Issue #12671: holds that are not guard-only (model tags and stored
		# holds outside guard_hold_ids) never become releasable.
		sticky_human = list(declared_human)
		released: list[str] = []
		if existing:
			# A human-only hold lasts while its question is unchanged, also
			# after a member answered it (human_only_ids keeps it) and when
			# other questions changed: an audit that re-asks it without the
			# optional tag never releases it (#10848).
			stored_hold = [str(q) for q in [*(existing.get("human_only_open") or []), *(existing.get("human_only_ids") or [])] if QUESTION_ID_RE.fullmatch(str(q))]
			if not same_questions:
				stored_hold = _unchanged_question_ids(str(asked_questions.get(path) or ""), decision_questions(body), stored_hold)
			# Issue #12671: a stored hold recorded as guard-only is released
			# when the current guard no longer matches its unchanged question.
			# State without guard_hold_ids releases nothing (fail closed).
			raw_guard = existing.get("guard_hold_ids")
			stored_guard = [str(q) for q in raw_guard if QUESTION_ID_RE.fullmatch(str(q))] if isinstance(raw_guard, list) else []
			stored_guard = [q for q in stored_guard if q in stored_hold]
			released = _released_guard_holds(body, stored_guard, item.get("human_only"), existing.get("member_qids"))
			stored_hold = [q for q in stored_hold if q not in released]
			declared_human += [q for q in dict.fromkeys(stored_hold) if q not in declared_human]
			sticky_human += [q for q in dict.fromkeys(stored_hold) if q not in stored_guard and q not in sticky_human]
		auto_plan = _auto_decide_plan(path, body, declared_human, existing or {}, same_questions, str(item["questions"]), refused, refused_now=same_questions and path in forwarded, sticky_human=sticky_human, released_guard=released)
		if _auto_status_shown(auto_plan):
			body = decision_body(path, item["questions"], auto_plan["status"])
		if existing and int(existing.get("number") or 0) > 0:
			number = int(existing["number"])
			gh_api(f"repos/{repo}/issues/{number}", "PATCH", {"body": body})
		else:
			created = gh_api(f"repos/{repo}/issues", "POST", {"title": f"Plan decision needed: {path.rsplit('/', 1)[1]}", "body": body, "labels": [DECISION_LABEL]})
			number = int((created or {}).get("number") or 0)
		asked_at = now if same_questions else _iso(_now())
		if same_questions and path not in forwarded and (path in held or (existing or {}).get("member_qids")):
			# Partial answers held for the human-only questions (#10848): keep
			# the earlier window so they still count once the rest arrive,
			# also in a run whose collect did not re-read the comments. An
			# answer set the audit received and did not take (asked again)
			# restarts the window, so it is never paired with them again.
			asked_at = str((existing or {}).get("asked_at") or "")
		known[path] = {"number": number, "comments": int((known.get(path) or {}).get("comments") or 0), "asked_at": asked_at}
		known[path].update(_auto_decide_write(repo, path, number, auto_plan, existing or {}))
		if same_questions and not refused and not auto_plan.get("refused") and not known[path].get("auto_refused"):
			# Issue #12895: the same questions asked again keep the unapplied
			# timer; changed questions or a refused set start without it.
			for field in (AUTO_FORWARDED_FIELD, AUTO_UNAPPLIED_LOGGED_FIELD):
				if field in (existing or {}):
					known[path][field] = existing[field]
			if path not in forwarded and auto_plan.get("decided") and not auto_plan.get("waiting"):
				# A complete auto set asked again but not forwarded this run
				# (the collect skip on an unchanged comment count, or state
				# written before the timer existed): the next collect re-reads
				# the comments, forwards the set and starts its timer.
				known[path]["comments"] = -1
		# Logged only once the issue and state entry are written, and only for
		# a release this run did not hold again (truncated or refused).
		for qid in released:
			if qid not in auto_plan["human"]:
				guard_hold_log_line(path, number, qid)
		if not same_questions and auto_plan.get("decided"):
			# Changed questions whose rendered comment is unchanged (the hash
			# skip writes nothing): the next collect must still read the
			# comments, or the auto answers are never forwarded.
			known[path]["comments"] = -1
		opened[path] = number
	# Only plans with a trusted (OWNER / MEMBER / COLLABORATOR) answer collected
	# this run can be closed; the model's applied_decisions alone is not proof.
	answered = set((state.get("collect") or {}).get("answers") or [])
	# The plans the maintenance PR changed: only those name the PR (#12598).
	edited = set((state.get("apply") or {}).get("edited_plans") or [])
	head_sha = str(((state.get("collect") or {}).get("input") or {}).get("head_sha") or "")
	# Filled as each issue closes, so cmd_decisions keeps the records of the
	# issues already closed when a later call fails (issue #12598).
	applied: dict[str, dict[str, Any]] = applied_sink if applied_sink is not None else {}
	# An answer applied without a file change opens no PR; it is still
	# applied, so its issue closes too (apply succeeded, or this step would
	# not run).
	for item in result.get("applied_decisions") or []:
		entry = known.get(item["path"])
		if not entry or item["path"] in opened or item["path"] not in answered:
			continue
		number = int(entry.get("number") or 0)
		if number <= 0:
			continue
		if not pr_number and (state.get("apply") or {}).get("branch"):
			# A branch was pushed but no PR number came back: the change is
			# not reviewable yet, so the issue stays open (the answer is kept
			# for a later audit below).
			continue
		if pr_number and item["path"] in edited:
			comment = f"The plan autopilot applied this decision in #{pr_number}."
		elif pr_number:
			comment = "The plan autopilot applied this decision; it needed no change to this plan's file, so no maintenance PR carries it."
		else:
			comment = "The plan autopilot applied this decision; it needed no file change, so there is no maintenance PR."
		gh_api(f"repos/{repo}/issues/{number}/comments", "POST", {"body": comment})
		# Persisted by report in the state marker; the next collect compares
		# these blobs with the plan at its audit base (issue #12598). After
		# apply, HEAD is the last maintenance commit (or the audit head).
		# Recorded before the close PATCH, so a close GitHub accepted whose
		# response was lost (ReadError) still keeps its record. A close that
		# really failed leaves the issue open: the next collect lists it, and
		# the re-ask guard only runs for plans with no open decision issue.
		applied[item["path"]] = {
			"issue": number,
			"pr": pr_number if item["path"] in edited else "",
			"closed_at": _iso(_now()),
			"blob_before": _plan_blob(workdir, head_sha, item["path"]),
			"blob_after": _plan_blob(workdir, "HEAD", item["path"]),
		}
		gh_api(f"repos/{repo}/issues/{number}", "PATCH", {"state": "closed", "state_reason": "completed"})
		closed.append(number)
		known.pop(item["path"], None)
	# A trusted answer collected this run but not closed (not applied, or the
	# plan was asked again) must reach a later audit: keep the earlier answer
	# window and force the next collect to re-read the comments (-1 never
	# equals a comment count), instead of storing the count that already
	# includes the answer.
	collected = (state.get("collect") or {}).get("decision_issues") or {}
	for path in answered:
		# A plan asked again keeps the new window (asked_at = collect time):
		# an answer to the old questions must not be applied to the new ones.
		if path in known and path not in opened:
			before = collected.get(path) if isinstance(collected.get(path), dict) else {}
			# No earlier window stays empty (every trusted answer counts): the
			# collect time would postdate the answer and drop it.
			known[path] = dict(known[path], comments=-1, asked_at=str(before.get("asked_at") or known[path].get("asked_at") or ""))
	# Issue #12895: a complete auto answer set forwarded at least the bound ago
	# that the audit did not apply is logged once per bound, and the next
	# collect re-reads the comments so the set is forwarded again. A plan asked
	# again counts too: it keeps its timer only when this run neither forwarded
	# nor refused its set (a refused or changed set carries no timer).
	unapplied_hours = decision_unapplied_hours_from_env(os.environ.get(DECISION_UNAPPLIED_ENV))
	unapplied_now = _now()
	unapplied: list[str] = []
	for path in sorted(known):
		entry = known[path]
		if _unapplied_since(entry, unapplied_now, unapplied_hours) is None:
			continue
		logged_at = _valid_marker_ts(entry.get(AUTO_UNAPPLIED_LOGGED_FIELD), unapplied_now)
		if logged_at is not None and unapplied_now - logged_at < dt.timedelta(hours=unapplied_hours):
			continue
		decision_log_line("unapplied", "auto_complete_not_applied", path, entry.get("number"))
		known[path] = dict(entry, comments=-1, **{AUTO_UNAPPLIED_LOGGED_FIELD: _iso(unapplied_now)})
		unapplied.append(path)
	return {"decision_issues": known, "opened": opened, "closed": closed, "applied": applied, "suppressed": sorted(suppressed), "unapplied": unapplied}


def cmd_decisions(args: argparse.Namespace) -> int:
	state = load_state()
	if (state.get("apply") or {}).get("dropped"):
		# Issue #12704: a superseded audit result is never acted on.
		return 0
	applied_partial: dict[str, dict[str, Any]] = {}
	try:
		state["decisions"] = run_decisions(args.repo, state, Path(args.workdir), applied_partial)
	except ReadError as exc:
		print(f"::error::plan autopilot decisions failed: {_one_line(exc, 300)}")
		state["error"] = {"stage": "decisions", "reason": "write_failed"}
		if applied_partial:
			# Issue #12598: these decision issues are already closed; report
			# still records them so the next audit does not ask them again.
			state["decisions"] = {"applied": applied_partial}
		save_state(state)
		log_line("error", "write_failed", stage="decisions")
		return 1
	save_state(state)
	return 0


# --------------------------------------------------------------------------
# dispatch
# --------------------------------------------------------------------------

def plan_title(workdir: Path, path: str) -> str:
	try:
		for line in (workdir / path).read_text(encoding="utf-8", errors="replace").splitlines():
			if line.startswith("# "):
				return _one_line(line[2:], 150)
	except OSError:
		pass
	return path.rsplit("/", 1)[1][:-3]


def compose_description(workdir: Path, plans: list[str], default_branch: str, head_sha: str) -> str:
	titles = [plan_title(workdir, p) for p in plans]
	if len(plans) == 1:
		title = f"Implement plan: {titles[0]}"
	else:
		title = f"Implement plan bundle: {' + '.join(titles)}"
	title = _strip_auto_close(_one_line(title, 200)).strip()[:200]
	lines = [
		title,
		"",
		"This project implements a pre-written plan that is already clarified. Read the plan file(s) below from the default branch; they are the specification. Keep each plan's Phases & Merge Strategy split: one phase per issue, in the plan's order.",
	]
	if len(plans) > 1:
		lines.append("The plans are one bundle, listed in dependency order (prerequisites first); sequence them in one issue DAG.")
	lines += [
		"",
		f"Engine requested: Claude ({ENGINE_LABEL}); every model role of this project runs on Claude.",
		"",
		"Reference:",
	]
	lines += [f"- Plan: `{p}`" for p in plans]
	lines += [f"- Default branch: `{default_branch}` at `{head_sha}`", "- Started by the plan autopilot (`scripts/plan_autopilot.py`)."]
	return _strip_auto_close("\n".join(lines))


def run_dispatch(repo: str, workdir: Path, state: dict[str, Any], start: dt.datetime | None = None) -> dict[str, Any]:
	result = (state.get("audit") or {}).get("result") or {}
	rec = result.get("recommendation") or {"kind": "none", "plans": []}
	edited = set((state.get("apply") or {}).get("edited_plans") or [])
	wrapper = str((state.get("gate") or {}).get("wrapper") or "")
	out: dict[str, Any] = {"dispatched_run": "", "dispatched_plans": [], "skip_reason": "", "engine_label_pending": False}
	if (state.get("apply") or {}).get("dropped"):
		# Issue #12704: apply dropped a superseded audit; start nothing.
		out["skip_reason"] = "default_branch_moved"
		return out
	plans = [p for p in rec.get("plans") or [] if isinstance(p, str)]
	if rec.get("kind") == "none" or not plans:
		out["skip_reason"] = "no_recommendation"
		return out
	if any(p in edited for p in plans):
		out["skip_reason"] = "recommended_plan_edited"
		return out
	# Issue #10848: a plan held for a human-only answer is never started, even
	# when this audit did not list it in needs_decision again.
	decision_state = (state.get("decisions") or {}).get("decision_issues") or (state.get("collect") or {}).get("decision_issues") or {}
	waiting_plans = set((state.get("collect") or {}).get("held") or [])
	waiting_plans |= {p for p, v in decision_state.items() if isinstance(v, dict) and v.get("human_only_open")}
	if any(p in waiting_plans for p in plans):
		out["skip_reason"] = "plan_decision_waiting"
		return out
	if not all(PLAN_PATH_RE.match(p) and (workdir / p).is_file() and not (workdir / p).is_symlink() for p in plans):
		out["skip_reason"] = "recommended_plan_missing"
		return out
	if wrapper not in ORCHESTRATE_WRAPPERS:
		out["skip_reason"] = "no_orchestrator"
		return out
	gate = state.get("gate") or {}
	# Issue #11978: a plan of an open (waiting) project is never started twice.
	if any(p in set(gate.get("in_flight") or []) for p in plans):
		out["skip_reason"] = "recommended_plan_in_flight"
		return out
	# The gate's idle check is up to an audit old: re-check right before the
	# dispatch so a project started meanwhile is never doubled.
	tracking = [t for t in gh_list(f"repos/{repo}/issues?labels={TRACKING_LABEL}&state=open") if not t.get("pull_request")]
	if tracking:
		# Issue #11978: only the projects the gate saw waiting may stay open,
		# and each must still be waiting (a fresh pulls listing). Issue
		# #12665: or finished, re-checked by the same rule.
		allowed_open = {_as_int(p.get("number")) for p in list(gate.get("waiting_projects") or []) + list(gate.get("finished_projects") or []) if isinstance(p, dict)}
		if any(_as_int(t.get("number")) not in allowed_open for t in tracking):
			out["skip_reason"] = "project_open"
			return out
		verdict = classify_open_projects(repo, tracking, start or _now(), default_branch=_default_branch())
		if verdict["read_failed"]:
			raise ReadError("open project re-check: a read failed")
		if not verdict["proceed"]:
			out["skip_reason"] = "project_open"
			return out
	pending = gh_api(f"repos/{repo}/actions/workflows/{wrapper}/runs?per_page=20")
	if not isinstance(pending, dict) or not isinstance(pending.get("workflow_runs"), list):
		raise ReadError("GET workflow runs: unexpected response")
	if any(str(r.get("status") or "") in PENDING_RUN_STATUSES for r in pending["workflow_runs"] if isinstance(r, dict)):
		out["skip_reason"] = "dispatch_pending"
		return out
	default_branch = _default_branch()
	head_sha = str(((state.get("collect") or {}).get("input") or {}).get("head_sha") or _git_head(workdir))
	description = compose_description(workdir, plans, default_branch, head_sha)
	start = start or _now()
	endpoint = f"repos/{repo}/actions/workflows/{wrapper}/dispatches"
	engine_fallback = False
	try:
		gh_api(endpoint, "POST", {"ref": default_branch, "inputs": {"project_description": description, "engine": "claude"}})
	except ReadError as exc:
		text = str(exc)
		if "422" in text and "engine" in text:
			engine_fallback = True
			gh_api(endpoint, "POST", {"ref": default_branch, "inputs": {"project_description": description}})
		else:
			raise
	out["dispatched_plans"] = plans
	floor = start - dt.timedelta(seconds=30)
	for attempt in range(RUN_LOOKUPS):
		runs = gh_api(f"repos/{repo}/actions/workflows/{wrapper}/runs?event=workflow_dispatch&per_page=5")
		candidates = [r for r in (runs or {}).get("workflow_runs") or [] if isinstance(r, dict) and (_parse_ts(r.get("created_at")) or floor) >= floor]
		if candidates:
			newest = max(candidates, key=lambda r: str(r.get("created_at") or ""))
			out["dispatched_run"] = str(newest.get("id") or "")
			break
		if attempt + 1 < RUN_LOOKUPS:
			_sleep(5)
	if not out["dispatched_run"]:
		out["dispatched_run"] = "unknown"
	if engine_fallback:
		out["engine_label_pending"] = True
		title_line = description.splitlines()[0]
		for attempt in range(ENGINE_LABEL_LOOKUPS):
			_sleep(ENGINE_LABEL_WAIT_SECONDS)
			issues = gh_api(f"repos/{repo}/issues?labels={TRACKING_LABEL}&state=open&per_page=100")
			match = [i for i in issues or [] if isinstance(i, dict) and not i.get("pull_request") and (_parse_ts(i.get("created_at")) or floor) >= floor and title_line[:80] in str(i.get("title") or "") + str(i.get("body") or "")]
			if match:
				gh_api(f"repos/{repo}/issues/{int(match[0]['number'])}/labels", "POST", {"labels": [ENGINE_LABEL]})
				out["engine_label_pending"] = False
				break
	return out


def cmd_dispatch(args: argparse.Namespace) -> int:
	state = load_state()
	start = _now()
	try:
		state["dispatch"] = run_dispatch(args.repo, Path(args.workdir), state, start)
		state["dispatch"]["dispatched_at"] = _iso(start) if state["dispatch"]["dispatched_plans"] else ""
	except ReadError as exc:
		print(f"::error::plan autopilot dispatch failed: {_one_line(exc, 300)}")
		state["error"] = {"stage": "dispatch", "reason": "dispatch_failed"}
		save_state(state)
		log_line("error", "dispatch_failed", stage="dispatch")
		return 1
	save_state(state)
	write_outputs({"dispatched_run": state["dispatch"]["dispatched_run"], "dispatched_plans": ",".join(state["dispatch"]["dispatched_plans"])})
	return 0


# --------------------------------------------------------------------------
# report
# --------------------------------------------------------------------------

def decide_outcome(state: dict[str, Any]) -> tuple[str, str]:
	gate = state.get("gate") or {}
	if not gate.get("proceed"):
		return "skip", str(gate.get("reason") or "unknown")
	error = state.get("error") or {}
	if error:
		return "error", str(error.get("reason") or "unknown")
	dropped = (state.get("apply") or {}).get("dropped")
	if dropped:
		return "skip", str(dropped)
	audit = state.get("audit") or {}
	if audit.get("capacity_wait"):
		return "skip", "capacity_wait"
	if not audit.get("completed"):
		return "error", "audit_incomplete"
	dispatch = state.get("dispatch") or {}
	if dispatch.get("dispatched_plans"):
		return "dispatched", "recommendation"
	if (state.get("apply") or {}).get("pr_number"):
		return "maintenance_pr", str(dispatch.get("skip_reason") or "changes")
	result = audit.get("result") or {}
	if (result.get("recommendation") or {}).get("kind", "none") != "none":
		return "no_change", str(dispatch.get("skip_reason") or "not_dispatched")
	open_work = [c for c in result.get("classification") or [] if c.get("status") != "COMPLETE" and str(c.get("path", "")).startswith("docs/plans/")]
	if not open_work and not result.get("needs_decision"):
		return "idle_all_done", "no_open_plans"
	return "idle_blocked", "no_candidate"


def next_state(state: dict[str, Any], now: dt.datetime) -> dict[str, Any]:
	gate = state.get("gate") or {}
	data = dict(gate.get("prior_state") or {})
	audit = state.get("audit") or {}
	collect_seen = (state.get("collect") or {}).get("decision_issues")
	dropped = bool((state.get("apply") or {}).get("dropped"))
	if audit.get("completed") and not state.get("error") and not dropped:
		data["last_audit_sha"] = str(((state.get("collect") or {}).get("input") or {}).get("head_sha") or "")
		data["last_audit_at"] = _iso(now)
		decisions = (state.get("decisions") or {}).get("decision_issues")
		data["decision_issues"] = decisions if decisions is not None else (collect_seen or data.get("decision_issues") or {})
		# Issue #12682: the gate's own_maintenance_only skip needs to know the
		# last audit did not end with recommended_plan_edited. Without a
		# dispatch result the field is dropped, so the next gate runs the audit.
		dispatch_stage = state.get("dispatch")
		if isinstance(dispatch_stage, dict) and dispatch_stage:
			data["last_audit_skip_reason"] = str(dispatch_stage.get("skip_reason") or "none")
		else:
			data.pop("last_audit_skip_reason", None)
	dispatch = state.get("dispatch") or {}
	if dispatch.get("dispatched_plans"):
		data["dispatched_run"] = dispatch.get("dispatched_run", "")
		data["dispatched_at"] = dispatch.get("dispatched_at", "")
		data["dispatched_plans"] = dispatch.get("dispatched_plans", [])
		data["engine_label_pending"] = bool(dispatch.get("engine_label_pending"))
	if (state.get("apply") or {}).get("pr_number"):
		data["maintenance_pr"] = (state.get("apply") or {}).get("pr_number")
	decisions_state = state.get("decisions")
	if isinstance(decisions_state, dict):
		# Issue #12598: kept even when a later stage errored, because the
		# decision issues were already closed.
		hours = decision_reask_hours_from_env(os.environ.get(DECISION_REASK_ENV))
		recent_kept = _valid_recent_applied(data.get(RECENT_APPLIED_KEY), now, hours)
		recent_kept.update(_valid_recent_applied(decisions_state.get("applied"), now, hours))
		if len(recent_kept) > RECENT_APPLIED_MAX:
			newest = sorted(recent_kept, key=lambda k: recent_kept[k]["closed_at"], reverse=True)[:RECENT_APPLIED_MAX]
			recent_kept = {k: recent_kept[k] for k in newest}
		# Never let the records push the marker past its parse cap (that would
		# lose all state); a dropped record only asks again.
		while recent_kept and len(render_state_marker(dict(data, **{RECENT_APPLIED_KEY: recent_kept}))) > RECENT_APPLIED_MARKER_MAX_CHARS:
			recent_kept.pop(min(recent_kept, key=lambda k: recent_kept[k]["closed_at"]))
		if recent_kept:
			data[RECENT_APPLIED_KEY] = recent_kept
		else:
			data.pop(RECENT_APPLIED_KEY, None)
	if MAINTENANCE_CONFLICT_KEY in gate:
		# Issue #12704: the first not-mergeable observation of the own
		# maintenance PR (None removes it).
		if gate[MAINTENANCE_CONFLICT_KEY] is None:
			data.pop(MAINTENANCE_CONFLICT_KEY, None)
		else:
			data[MAINTENANCE_CONFLICT_KEY] = gate[MAINTENANCE_CONFLICT_KEY]
	return data


def _stale_pr_lines(gate: dict[str, Any]) -> list[str]:
	if not gate.get("stale_pr"):
		return []
	return [f"**Maintenance PR #{gate['stale_pr']} has been open longer than `PLAN_AUTOPILOT_MAINTENANCE_PR_STALE_HOURS`; the autopilot waits until it merges or closes.**", ""]


def _waiting_project_skip_lines(gate: dict[str, Any]) -> list[str]:
	texts = _waiting_project_texts(gate)
	if not texts:
		return []
	return [f"**Waiting project {text}.**" for text in texts] + [""]


def _finished_project_skip_lines(gate: dict[str, Any]) -> list[str]:
	texts = _finished_project_texts(gate)
	if not texts:
		return []
	return [f"**Finished project {text}.**" for text in texts] + [""]


def render_skip_report(prior_body: str, gate: dict[str, Any], reason: str, data: dict[str, Any], now: dt.datetime) -> str | None:
	"""A gate skip keeps the last audit's sections and refreshes only the header.

	Returns None when the prior body is not a report this script rendered.
	"""
	if TRACKER_MARKER not in (prior_body or ""):
		return None
	lines = prior_body.split(TRACKER_MARKER)[0].rstrip().splitlines()
	idx = next((i for i, line in enumerate(lines) if line.startswith("Last run: ")), None)
	if idx is None:
		return None
	rest = lines[idx + 2:] if idx + 1 < len(lines) and lines[idx + 1].startswith("Updated by ") else lines[idx + 1:]
	while rest and (not rest[0].strip() or rest[0].startswith(("**Maintenance PR #", "**Waiting project #", "**Finished project #"))):
		rest = rest[1:]
	# The audited report's `## Waiting projects` and `## Finished projects
	# still open` sections are stale on a skip: drop their headings and their
	# `- #<n>` bullets only (the fresh lines come from the gate), so the
	# unheaded Maintenance PR / Project started lines and the audit details
	# that may follow are kept.
	stale_headings = ("## Waiting projects", "## Finished projects still open")
	while rest and rest[0].strip() in stale_headings:
		rest = rest[1:]
		while rest and (not rest[0].strip() or rest[0].startswith("- #")):
			rest = rest[1:]
	audited = str(data.get("last_audit_at") or "unknown")
	header = [
		"# Plan autopilot status",
		"",
		f"Last run: {_iso(now)} — outcome `skip`, reason `{reason}`. The sections below are from the last audit ({_one_line(audited, 40)}).",
		"Updated by the `plan_autopilot` job of `orchestrate_poll.yml` (repo variable `PLAN_AUTOPILOT_ENABLED`).",
		"",
	]
	return "\n".join(header + _stale_pr_lines(gate) + _waiting_project_skip_lines(gate) + _finished_project_skip_lines(gate) + rest + ["", TRACKER_MARKER, render_state_marker(data)]) + "\n"


def render_report(state: dict[str, Any], outcome: str, reason: str, data: dict[str, Any], now: dt.datetime) -> str:
	gate = state.get("gate") or {}
	result = (state.get("audit") or {}).get("result") or {}
	lines = [
		"# Plan autopilot status",
		"",
		f"Last run: {_iso(now)} — outcome `{outcome}`, reason `{reason}`.",
		"Updated by the `plan_autopilot` job of `orchestrate_poll.yml` (repo variable `PLAN_AUTOPILOT_ENABLED`).",
		"",
	]
	lines += _stale_pr_lines(gate)
	waiting_texts = _waiting_project_texts(gate)
	if waiting_texts:
		# Issue #11978: open projects that only wait on an operator step.
		lines += ["## Waiting projects", ""] + [f"- {text}" for text in waiting_texts] + [""]
	finished_texts = _finished_project_texts(gate)
	if finished_texts:
		# Issue #12665: merged and validated projects whose tracking issue is still open.
		lines += ["## Finished projects still open", ""] + [f"- {text}" for text in finished_texts] + [""]
	if result.get("classification"):
		lines += ["## Classification", "", "| Plan | Status | Freshness |", "| --- | --- | --- |"]
		for item in result["classification"][:200]:
			lines.append(f"| `{item['path']}` | {item['status']} | {item['freshness']} |")
		lines.append("")
	if result.get("refreshed"):
		lines += ["## Refreshed", ""] + [f"- `{r['path']}` — {_one_line(r['changed'], 300)}" for r in result["refreshed"]] + [""]
	pending = (state.get("decisions") or {}).get("decision_issues") or data.get("decision_issues") or {}
	if pending:
		lines += ["## Decisions pending", ""] + [f"- `{p}` — #{v.get('number')}{_auto_report_suffix(v)}" for p, v in sorted(pending.items()) if isinstance(v, dict)] + [""]
		# Issue #12895: complete auto answer sets forwarded at least the bound
		# ago and still not applied (computed from the entries, every run).
		unapplied_hours = decision_unapplied_hours_from_env(os.environ.get(DECISION_UNAPPLIED_ENV))
		stuck = [(p, v, _unapplied_since(v, now, unapplied_hours)) for p, v in sorted(pending.items())]
		stuck_lines = [f"- `{p}` — #{v.get('number')}: auto answers forwarded since {_iso(since)}, not applied yet" for p, v, since in stuck if since is not None]
		if stuck_lines:
			lines += ["## Decisions not applied", ""] + stuck_lines + [""]
	pr = (state.get("apply") or {}).get("pr_number")
	lines.append(f"Maintenance PR: {'#' + str(pr) if pr else 'none'}")
	dispatch = state.get("dispatch") or {}
	if dispatch.get("dispatched_plans"):
		lines.append(f"Project started: run {dispatch.get('dispatched_run')} for " + ", ".join(f"`{p}`" for p in dispatch["dispatched_plans"]))
		if dispatch.get("engine_label_pending"):
			lines.append(f"The orchestrate wrapper did not accept `engine`; add `{ENGINE_LABEL}` to the new tracking issue.")
	else:
		lines.append(f"Project started: none ({reason})")
	if result.get("summary"):
		lines += ["", "<details><summary>Audit report</summary>", "", "```text", _clean(result["summary"], 30000).replace("```", "'''"), "```", "", "</details>"]
	lines += ["", TRACKER_MARKER, render_state_marker(data)]
	return "\n".join(lines) + "\n"


def _auto_report_suffix(entry: dict[str, Any]) -> str:
	"""Auto-decided count and open human-only questions of one decision issue (#10848)."""
	if "auto_decided" not in entry:
		return ""
	waiting = [str(q) for q in entry.get("human_only_open") or [] if QUESTION_ID_RE.fullmatch(str(q))]
	try:
		count = int(entry.get("auto_decided") or 0)
	except (TypeError, ValueError):
		count = 0
	return f" — auto-decided: {count}; waiting for you: {', '.join(waiting) if waiting else 'none'}"


def run_report(repo: str, state: dict[str, Any], now: dt.datetime | None = None) -> dict[str, Any]:
	now = now or _now()
	outcome, reason = decide_outcome(state)
	data = next_state(state, now)
	gate = state.get("gate") or {}
	dropped = bool((state.get("apply") or {}).get("dropped"))
	body = None
	if not gate.get("proceed") or dropped:
		body = render_skip_report(str(gate.get("status_issue_body") or ""), gate, reason, data, now)
	if body is None and dropped:
		# Issue #12704: never show the superseded audit's classification.
		hidden = dict(state, audit={k: v for k, v in (state.get("audit") or {}).items() if k != "result"})
		body = render_report(hidden, outcome, reason, data, now)
	if body is None:
		body = render_report(state, outcome, reason, data, now)
	status_issue = str(gate.get("status_issue") or "")
	audit_ran = bool((state.get("audit") or {}).get("completed"))
	# Skips the operator must see get a status issue even before any audit.
	visible_skip = not gate.get("proceed") and not gate.get("status_lookup_failed") and (gate.get("reason") in ("no_plans", "no_orchestrator") or bool(gate.get("stale_pr")))
	wrote = ""
	write_failed = False
	try:
		if status_issue:
			gh_api(f"repos/{repo}/issues/{status_issue}", "PATCH", {"body": body})
			wrote = status_issue
		elif audit_ran or outcome == "error" or visible_skip:
			ensure_label(repo, STATUS_LABEL)
			created = gh_api(f"repos/{repo}/issues", "POST", {"title": "Plan autopilot status", "body": body, "labels": [STATUS_LABEL]})
			wrote = str((created or {}).get("number") or "")
	except ReadError as exc:
		write_failed = True
		print(f"::warning::plan autopilot status issue update failed: {_one_line(exc, 300)}")
	summary = os.environ.get("GITHUB_STEP_SUMMARY", "")
	if summary:
		with open(summary, "a", encoding="utf-8") as fh:
			fh.write(body.split(TRACKER_MARKER)[0])
	# An unpublished report (and its state marker) is retried by a later tick.
	save_marker = (bool(gate.get("save_marker")) and not write_failed) if not gate.get("proceed") else (audit_ran and not state.get("error") and not write_failed and not dropped)
	pending = (state.get("decisions") or {}).get("decision_issues") or data.get("decision_issues") or {}
	line = log_line(outcome, reason, pr=(state.get("apply") or {}).get("pr_number") or "none",
		dispatched=(state.get("dispatch") or {}).get("dispatched_run") or "none", decisions_open=len(pending))
	return {"outcome": outcome, "reason": reason, "save_marker": save_marker, "status_issue": wrote, "line": line}


def cmd_report(args: argparse.Namespace) -> int:
	state = load_state()
	report = run_report(args.repo, state)
	write_outputs({"outcome": report["outcome"], "save_marker": str(report["save_marker"]).lower(), "status_issue": report["status_issue"]})
	return 0


# --------------------------------------------------------------------------
# projects (poll step, issue #11978)
# --------------------------------------------------------------------------

def _tracking_from_file(path: str) -> list[dict[str, Any]] | None:
	"""find_tracking's tracking_issues.json as [{number, title, labels}]; None when missing or malformed.

	labels keeps only string names as [{"name": ...}] (issue #12665: the
	ai:validated pre-filter needs no call); a non-list value gives [].
	"""
	if not path:
		return None
	try:
		data = json.loads(Path(path).read_text(encoding="utf-8"))
	except (OSError, ValueError):
		return None
	if not isinstance(data, list) or not data:
		return None
	entries = []
	for item in data:
		if not isinstance(item, dict) or _as_int(item.get("number")) <= 0:
			return None
		raw_labels = item.get("labels")
		labels = [
			{"name": lab["name"]} for lab in (raw_labels if isinstance(raw_labels, list) else [])
			if isinstance(lab, dict) and isinstance(lab.get("name"), str)
		]
		entries.append({"number": _as_int(item.get("number")), "title": str(item.get("title") or ""), "labels": labels})
	return entries


def cmd_projects(args: argparse.Namespace) -> int:
	"""Poll step: proceed=true only when every open project is waiting or finished.

	Runs only after the day's marker lookup missed. Never fails on a verdict:
	any error writes proceed=false, so the plan_autopilot job is not due.
	"""
	proceed = False
	try:
		tracking = _tracking_from_file(args.tracking_file)
		if tracking is None:
			tracking = [t for t in gh_list(f"repos/{args.repo}/issues?labels={TRACKING_LABEL}&state=open") if not t.get("pull_request")]
		proceed = bool(classify_open_projects(args.repo, tracking, _now(), default_branch=_default_branch())["proceed"])
	except Exception as exc:  # fail closed: the job is not due this tick
		print(f"::warning::plan autopilot open-project check failed ({type(exc).__name__}: {_one_line(exc, 200)}); the plan autopilot is not due this tick.")
		proceed = False
	write_outputs({"proceed": str(proceed).lower()})
	return 0


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description="Plan autopilot (run by orchestrate_poll.yml's plan_autopilot job).")
	sub = parser.add_subparsers(dest="command", required=True)
	for name in ("gate", "collect", "engine", "audit", "apply", "decisions", "dispatch", "report", "projects"):
		p = sub.add_parser(name)
		if name == "projects":
			p.add_argument("--tracking-file", default="")
		p.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
		p.add_argument("--workdir", default="repo")
		p.add_argument("--support", default=".codex-workflow-src")
		p.add_argument("--codex-model", default=os.environ.get("PLAN_AUTOPILOT_CODEX_MODEL") or "openai/gpt-6-sol")
	args = parser.parse_args(argv)
	if not valid_repo(args.repo):
		print("::error::plan autopilot: --repo must be owner/name")
		return 2
	handlers = {
		"gate": cmd_gate, "collect": cmd_collect, "engine": cmd_engine, "audit": cmd_audit,
		"apply": cmd_apply, "decisions": cmd_decisions, "dispatch": cmd_dispatch, "report": cmd_report,
		"projects": cmd_projects,
	}
	return handlers[args.command](args)


if __name__ == "__main__":
	sys.exit(main())
