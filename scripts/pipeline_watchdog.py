#!/usr/bin/env python3
"""State-based stall detection for the poller (issue #10796).

The pipeline's stuck-work mechanisms pick candidates by label. This helper
looks at every open issue and pull request instead and works out who each one
is waiting on (the pipeline, a person, a release or time). The poller
(`run_pipeline_watchdog` in scripts/orchestrate_poll_process.sh) fetches the
data, calls `classify`, and applies each route through existing mechanisms
only. Like scripts/unblock_scan.py it decides offline:

  classify --open-items-file PATH --details-file PATH --runs-file PATH
           --active-file PATH --state-file PATH --trusted-login LOGIN
           --now ISO8601 [--config-json JSON] [--repo OWNER/NAME]
  render-marker --item N --kind K --reason TOKEN --fp HEX12 [--head SHA]
  record --state-file PATH --now ISO8601 [--routed-file PATH]
         [--needs-action-file PATH] [--open-items-file PATH]

Kinds (`kind` in the output; 0 is never listed):
  1  issue that never entered the pipeline (trusted author, created inside
     the lookback window, older than the no-labels threshold, no clarify run,
     no trusted stall-state marker) -> route `enroll_no_labels`
  2  dedicated-handler phase past its budget -> `unblock_route`
  3  PR with auto-merge on and not merged past its budget: BEHIND ->
     `update_branch` (same-repository PRs only); BLOCKED with a failed
     required check -> `unblock_route reason=required_check_failed`; BLOCKED
     with a required check queued / pending (not running) past its budget ->
     `unblock_route reason=required_check_missing`; a required check still
     running (`checks_running`, also beside a failed one), no required context reported or only green
     ones (`blocked_other`), DIRTY and UNKNOWN route nothing
  4  PR whose current head carries the trusted review fingerprint-cap marker
     past its budget, with no newer trusted `review-autofix-clean:v1` marker
     for the same head (the last line of an "AI autofix editor summary"
     comment, the review gate's rule) -> `unblock_route reason=capped_head`
  5  newest completed clarify / plan / implement / review run failed, was
     cancelled or timed out, left no failure label, no label changed since it
     ended and the item carries no phase label past that family's run
     (FAMILY_MOVED_ON_LABELS) -> `add_failure_label`
  A PR with a required check in progress on its current head routes nothing
  (`checks_running`), whatever its kind. A cap marker counts only as the last
  line of a trusted comment, as the review gate writes it.
  6  waiting on a person (`ai:needs-human`, `ai:scope-blocked`,
     `ai:destructive-blocked`, `ai:blocked` with a trusted "human input
     required" comment, a block-labelled item whose newest trusted unblock
     verdict is `operator_step` with its "until the operator step is done"
     line, an untrusted author's engine-labelled issue) or on a
     release (trusted `WAITING: release=` line); `WAITING: pr=` / `issue=`
     waits on time. Never routed.
  7  a pipeline stall whose fingerprint already has
     `route_attempts_max` recorded attempts and is still stuck after its
     budget -> `heal_report`, at most once per item and fingerprint.
  8  (issue #11780) a trusted author's issue with a trusted plan comment, no
     phase or stop label and no `ai:` label event for `no_phase_minutes`
     -> `restore_awaiting_approval`. A visible plan never falls through to
     kind 1; a thread longer than the fetched window with no visible plan
     is not routed (`plan_not_visible`).
  9  (issue #11780) an issue on `ai:awaiting-approval` (not
     `ai:implementing`) whose newest trusted `/approved` is newer than its
     newest plan, quiet for `approval_unused_minutes` -> `retry_approval`
     (the poller repeats that approval once, with a retry marker naming it).
     An implement preflight refusal that needs the owner is a kind-6 person
     wait; a refusal of the watchdog's own retry means the reason still
     holds, so the item goes straight to the kind-7 report (`force_heal`),
     except `origin_unverified` (issue #12594): its first refusal is retried
     once, and a refusal of that retry is a kind-6 person wait
     (`approval_hold_origin_unverified`), not the kind-7 report.
     The watchdog never creates an approval: it needs one from the pipeline
     login or a User with OWNER / MEMBER / COLLABORATOR association.
  Kinds 8 and 9 hold as a kind-6 person wait (`owner_approval_required`) on an
  issue labelled `ai:owner-approval-required` (issue #11770); kind 9 still
  retries when the owner typed an `/approved` newer than the newest plan,
  which implement's owner gate accepts (`owner_approved_plan`).
  Kinds 8 and 9 hold (kind 6, never routed) on a trusted plan hold marker
  (WIP cap, red base, plan drift, late comment, automation path) newer than
  the plan (kind 8) or the newest approval (kind 9).

Audit coordination (PR comment 7469256512, project #10453): an item whose
newest trusted `ai:audit-hold:v1` marker naming it has no `state=` waits on
its audit fix (kind 6, `waits_on=time`, reason `audit_hold`, never routed).
A kind-7 report is not sent for an item an open trusted `ai:audit-fix` issue
references (`Refs` URL of `--repo`); the entry holds with
`reason_hold=audit_fix_covered` and names that issue in `audit_fix`. Absent
markers, labels or `--repo` mean "not held / not covered" (fail open), so
the order in which this and #10511 merge does not matter. Only the last
non-empty line of a trusted comment is read as a hold marker (a summary that
quotes an older marker does not count). When an item an open audit-fix issue
covers has a comment history longer than the fetched window and the window
shows no hold marker for it, the hold state is unknown and the item is not
routed (`comments_truncated`) until the fix closes.

Exclusions before any kind: tracker labels, `ai:orchestrator-managed`
(detect_stalls owns them), E2E fixture titles, draft PRs, `[skip ai]` titles,
and items with a run in progress (the active set). An item carrying any
unblock block label (scripts/unblock_ledger.py BLOCK_LABELS) is left to the
unblock scan, except for the person labels, which are listed as kind 6.

The fingerprint is sha1("kind|reason|phase")[:12]: it holds no item number,
so one root cause maps to one heal issue.

Inputs are untrusted GitHub data: titles and bodies only feed fixed regex
tests and never reach the output. No GitHub API calls and no network.
Exit 0 ok, 1 bad arguments, 2 unreadable input.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
from pathlib import Path

STATE_SCHEMA = "pipeline_watchdog_state.v1"
STATE_MAX_ENTRIES = 500
STATE_MAX_HISTORY = 20
NEEDS_ACTION_MAX = 200

TRACKER_LABELS = frozenset({
	"ai:operator-step",
	"ai:retro",
	"ai:security-audit",
	"ai:heal-intake-queue",
	"ai:orchestrator-tracking",
})
MANAGED_LABEL = "ai:orchestrator-managed"
ENGINE_LABELS = frozenset({"ai:engine-claude", "ai:codex"})
# Same order and content as scripts/unblock_ledger.py BLOCK_LABELS (copied so
# this helper loads without its sibling; tests keep the two identical).
BLOCK_LABELS = (
	"ai:scope-blocked",
	"ai:destructive-blocked",
	"ai:blocked",
	"ai:needs-human",
	"ai:harness-broken",
	"ai:security-pass-failed",
	"ai:validation-failed",
	"ai:resolver-escalated",
	"ai:check-triage-escalated",
	"ai:workflow-heal-escalated",
	"ai:clarify-failed",
	"ai:clarify-respond-failed",
	"ai:plan-failed",
	"ai:implement-diagnose-failed",
	"ai:review-autofix-failed",
	"ai:validate-failed",
	"ai:integration-judge-failed",
	"ai:log-analysis-failed",
	"ai:memory-maintenance-failed",
)
PERSON_LABELS = ("ai:needs-human", "ai:scope-blocked", "ai:destructive-blocked")
# Dedicated-handler phases (standalone stall recovery skips them) and the
# config key holding each budget in minutes (0 turns the budget off).
DEDICATED_PHASES = {
	"ai:validating": "validating_max_minutes",
	"ai:validation-fixing": "validation_fixing_max_minutes",
	"ai:security-pass": "security_pass_max_minutes",
	"ai:security-pass-fixing": "security_pass_max_minutes",
	"ai:implementation-failed": "implementation_failed_max_minutes",
	"ai:waiting-on-dependency": "waiting_on_dependency_max_minutes",
}
FAILURE_LABEL_BY_FAMILY = {
	"clarify": "ai:clarify-failed",
	"plan": "ai:plan-failed",
	# Clarification Q3:A: the poller re-issues ai:implementation-failed itself.
	"implement": "ai:implementation-failed",
	"review": "ai:review-autofix-failed",
}
# Phase labels past each family's run: an item carrying one moved on (a plan
# run posts its plan and moves the issue to ai:awaiting-approval before a later
# step fails), so kind 5 never labels it. Measured on the item's current labels
# because the run's own relabel happens before its end.
FAMILY_MOVED_ON_LABELS = {
	"clarify": frozenset({"ai:planning", "ai:awaiting-approval", "ai:implementing", "ai:done", "ai:ready-to-merge", "ai:review-blocked"}),
	"plan": frozenset({"ai:awaiting-approval", "ai:implementing", "ai:done", "ai:ready-to-merge", "ai:review-blocked"}),
	"implement": frozenset({"ai:done", "ai:ready-to-merge", "ai:review-blocked"}),
	"review": frozenset(),
}
FAILED_CONCLUSIONS = ("failure", "cancelled", "timed_out")
FAILED_CHECK_STATES = ("FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "STARTUP_FAILURE", "ACTION_REQUIRED")
TRUSTED_ASSOCIATIONS = ("OWNER", "MEMBER", "COLLABORATOR")
TRUSTED_BOT_LOGINS = ("github-actions[bot]", "github-actions")
ROUTES = ("none", "enroll_no_labels", "unblock_route", "update_branch", "add_failure_label", "heal_report",
	"restore_awaiting_approval", "retry_approval")
KIND_MAX = 9
WAITS_ON = ("pipeline", "person", "release", "time")

DEFAULT_CONFIG = {
	"no_labels_minutes": 60,
	"no_labels_lookback_hours": 72,
	"validating_max_minutes": 360,
	"validation_fixing_max_minutes": 360,
	"security_pass_max_minutes": 180,
	"implementation_failed_max_minutes": 120,
	"waiting_on_dependency_max_minutes": 0,
	"automerge_stuck_minutes": 120,
	"capped_head_minutes": 120,
	"failed_run_grace_minutes": 30,
	"route_attempts_max": 2,
	"no_phase_minutes": 120,
	"approval_unused_minutes": 360,
	"runs_truncated": False,
}

# Verbatim copy of scripts/unblock_scan.py E2E_TEST_TITLE_RE.
E2E_TEST_TITLE_RE = re.compile(r"\[E2E (?:Smoke Test|Orchestrate Smoke|Clarify Negative Test)\b", re.IGNORECASE)
# Anywhere in the title, like the poller's owner-hold check (`*"[skip ai]"*`).
SKIP_AI_TITLE_RE = re.compile(r"\[skip ai\]", re.IGNORECASE)
RUN_FAMILY_RES = (
	("clarify", re.compile(r"\bAI Clarify \[issue:([1-9][0-9]*)\]")),
	("plan", re.compile(r"\bAI Plan \[issue:([1-9][0-9]*)\]")),
	("implement", re.compile(r"\bAI Implement \[issue:([1-9][0-9]*)\]")),
	("review", re.compile(r"\bAI Review(?: & Autofix)? \[pr:([1-9][0-9]*)\]")),
)
# The reusable workflow and both shipped callers (internal-review.yml here,
# ai-review.yml in consumers); a pull_request-triggered review run carries the
# caller's path and the PR title, not an `[pr:N]` run name.
REVIEW_PATH_RE = re.compile(r"(^|/)(review_autofix|internal-review|ai-review)[^/]*\.ya?ml(@.*)?$")
# A run name links to an item only for these events and only when the display
# title is exactly `<workflow name> [issue:N]` / `[pr:N]`, or equals the run
# `name` and ends in the family tag (GitHub copies a custom run-name into the
# REST `name`, so a live wrapper run has name == display_title). This is the
# same rule as the poller's build_active_issue_set, so a PR or commit title
# carrying a forged tag cannot suppress enrollment or mislabel another item:
# without a custom run-name, `name` is the workflow's own name.
RUN_LINK_EVENTS = ("issues", "issue_comment", "workflow_dispatch")
UNBLOCK_CLOSED_LABEL = "ai:unblock-closed"
ROUTE_MARKER_PREFIX = "<!-- ai:pipeline-watchdog-route:v1 "
CAP_MARKER_RE = re.compile(r"<!-- review-autofix-failure-cap:v1 head=([0-9a-f]{40}) ")
# scripts/review_autofix_step_evaluate_gate.sh CLEAN_RE: a trusted clean review
# of the head, which clears an older cap on that head.
CLEAN_MARKER_RE = re.compile(
	r"^<!-- review-autofix-clean:v1 head=([0-9a-f]{40}) base=[0-9a-f]{40} support=(?:[0-9a-f]{40}|none) run=[0-9]+ -->$",
	re.MULTILINE,
)
CLEAN_SUMMARY_PREFIX = "AI autofix editor summary"
STATE_MARKER = "<!-- AI_STANDALONE_STALL_STATE_V1"
# docs/plans/issue-pr-audit-act-and-operator-steps-plan.md "Markers".
AUDIT_HOLD_RE = re.compile(r"<!-- ai:audit-hold:v1 item=([1-9][0-9]*) ([^<>]{0,300}?)\s*-->")
# Comment lines a hold marker may sit on: only the last non-empty one.
AUDIT_FIX_LABEL = "ai:audit-fix"
# scripts/dependency_wait_resume.py WAIT_MARKER_RE (the parked dependency).
DEPENDENCY_WAIT_RE = re.compile(r"<!--\s*AI_DEPENDENCY_WAIT_V1\s+(\{[^<>]{1,1000}\})\s*-->")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
HUMAN_INPUT_RE = re.compile(r"human input required", re.IGNORECASE)
WAITING_RE = re.compile(r"^\s*WAITING:\s*(release|pr|issue)=", re.IGNORECASE | re.MULTILINE)
# scripts/unblock_judge.sh unblock_operator_step_placeholder: the trusted verdict
# comment (its last line the `ai:unblock:v1` marker) is the operator-step record.
UNBLOCK_VERDICT_RE = re.compile(
	r"^<!-- ai:unblock:v1 item=([1-9][0-9]*) stop=[a-z-]+ fingerprint=[0-9a-f]{12} verdict=([a-z_]+) round=[1-9][0-9]*(?: override=[a-z_]+)? -->$"
)
# Only `_UNSET_OPERATOR_STEP` names, the judge's own record rule
# (unblock_operator_step_placeholder / unblock_operator_step_record).
OPERATOR_STEP_LINE_RE = re.compile(
	r"^Stays off behind `(?=[A-Z][A-Z0-9_]{2,63}`)[A-Z0-9_]*_UNSET_OPERATOR_STEP` until the operator step is done\.$", re.MULTILINE
)
# --- Kinds 8 and 9 (issue #11780) ---
AWAITING_APPROVAL_LABEL = "ai:awaiting-approval"
IMPLEMENTING_LABEL = "ai:implementing"
# Issue #11770: on an issue with this label implement starts only from an
# owner-typed /approved, or from a pipeline /approved that follows an
# owner-typed /approved of the newest plan (scripts/orchestrate_lib.py
# owner_approval_verdict, `owner_approved_plan`); it refuses any other pipeline
# approval without writing a preflight marker. Kind 8 always holds it as a
# person wait; kind 9 holds it unless such an owner-typed approval exists.
OWNER_APPROVAL_REQUIRED_LABEL = "ai:owner-approval-required"
# Automation lines of scripts/orchestrate_lib.py is_owner_typed_approval (the
# poller footers). The watchdog's owner-typed test is stricter than implement's:
# any HTML comment or `[auto-` text disqualifies the comment (fail closed).
OWNER_TYPED_AUTOMATION_LINE_RE = re.compile(r"^_(?:Orchestrator\b|Standalone stall recovery\b)", re.MULTILINE)
# Same lists as implement.yml IMPLEMENT_PRECHECK_PHASE_LABELS_JSON and
# IMPLEMENT_PRECHECK_STOP_LABELS_JSON (inline there), plus the block labels and
# ai:not-planned-decision. An issue carrying any of these (or any `-failed`
# label) has a phase or a stop, so kind 8 never restores a label on it.
IMPLEMENT_PRECHECK_PHASE_LABELS = (
	"ai:done", "ai:implementing", "ai:awaiting-approval", "ai:planning", "ai:clarification", "ai:validating",
	"ai:validated", "ai:validation-failed", "ai:validation-fixing", "ai:validation-recovery", "ai:security-pass",
	"ai:security-pass-fixing", "ai:security-pass-failed", "ai:ready-to-merge", "ai:needs-human", "ai:blocked",
	"ai:waiting-on-dependency", "ai:review-blocked", "ai:implementation-failed", "ai:merged", "ai:closed",
)
IMPLEMENT_PRECHECK_STOP_LABELS = (
	"ai:scope-blocked", "ai:destructive-blocked", "ai:needs-human", "ai:blocked", "ai:orchestrator-tracking",
	"ai:claude-capacity-wait", "ai:merge-lease-wait", "ai:split-to-project",
)
NO_PHASE_BLOCKING_LABELS = frozenset(IMPLEMENT_PRECHECK_PHASE_LABELS + IMPLEMENT_PRECHECK_STOP_LABELS + BLOCK_LABELS
	+ ("ai:not-planned-decision",))
# The plan comment: plan.yml's `ai:plan-proposal:v1` line, or a first line that
# opens with "Implementation Plan" (implement's plan signal).
PLAN_PROPOSAL_RE = re.compile(r"^<!-- ai:plan-proposal:v1 -->$", re.MULTILINE)
PLAN_FIRST_LINE_RE = re.compile(r"^\s*implementation\s+plan\b", re.IGNORECASE)
# The watchdog's own approval retry: its comment's last line.
APPROVAL_RETRY_MARKER_RE = re.compile(r"^<!-- ai:pipeline-watchdog-approval-retry:v1 item=([1-9][0-9]*) approval=([1-9][0-9]*) -->$")
# scripts/implement_approval_hold_preflight.sh: marker on the last line, reason line in the body.
APPROVAL_HOLD_PREFLIGHT_RE = re.compile(
	r"^<!-- ai:approval-hold-preflight:v1 issue=([1-9][0-9]*) approval=([0-9]+|none) paths=[0-9]+ -->$"
)
APPROVAL_HOLD_REASON_RE = re.compile(r"^Reason: `([a-z_]{1,40})`$", re.MULTILINE)
# Refusals only the owner can clear (an issue-body grant, a new issue or the
# ALLOW_WORKFLOW_EDITS setting): the preflight would repeat them, so never retried.
# Refusals retried once first are in APPROVAL_RETRY_ONCE_REASONS below.
APPROVAL_OWNER_REASONS = ("path_not_granted", "no_allowlist", "malformed_allowlist", "untrusted_origin",
	"workflow_edits_disabled", "untrusted_author")
# Issue #12594: the watchdog retries the approval once (the issue's source may
# have been briefly unreadable). When the preflight refuses the watchdog's own
# retry with a reason in this list, only a person can clear it (fix the footer or
# re-file the work), so the item is a kind-6 person wait, not a heal report.
APPROVAL_RETRY_ONCE_REASONS = ("origin_unverified",)
# Tags of the original approval that a retry repeats (no other text is copied).
APPROVAL_TAG_ALLOWLIST = ("[auto-approved-by-plan]", "[repro-required]")
# Trusted plan holds: (marker line, reason token, waits_on).
PLAN_HOLD_MARKERS = (
	(re.compile(r"^<!-- ai:pipeline-wip-cap-hold:v1\b[^\n]*-->$", re.MULTILINE), "wip_cap_hold", "time"),
	(re.compile(r"^<!-- ai:red-base-approval-hold:v1\b[^\n]*-->$", re.MULTILINE), "red_base_hold", "time"),
	(re.compile(r"^<!-- ai:plan-drift:v1\b[^\n]*\bhold=true\b[^\n]*-->$", re.MULTILINE), "plan_drift_hold", "time"),
	(re.compile(r"^<!-- ai:plan-late-comment-hold:v1\b[^\n]*-->$", re.MULTILINE), "late_comment_hold", "person"),
	(re.compile(r"^<!-- ai:automation-path-plan-hold:v1\b[^\n]*-->$", re.MULTILINE), "automation_path_hold", "person"),
)
TOKEN_RE = re.compile(r"^[a-z0-9_]{1,60}$")
FP_RE = re.compile(r"^[0-9a-f]{12}$")
PHASE_TOKEN_RE = re.compile(r"^[a-z0-9][a-z0-9_:.-]{0,59}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
LOGIN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*(\[bot\])?$")


class UsageError(Exception):
	"""Bad arguments: exit 1."""


class InputError(Exception):
	"""An unreadable input file: exit 2."""


class _Parser(argparse.ArgumentParser):
	def error(self, message: str) -> None:
		raise UsageError(message)


def _read_json(path: str | None, flag: str, default: object) -> object:
	if not path:
		return default
	try:
		text = Path(path).read_text(encoding="utf-8")
	except FileNotFoundError:
		return default
	except (OSError, UnicodeDecodeError) as exc:
		raise InputError(f"cannot read {flag} {path}: {exc}") from exc
	if not text.strip():
		return default
	try:
		return json.loads(text)
	except ValueError as exc:
		raise InputError(f"cannot read {flag} {path}: {exc}") from exc


def _time(value: object) -> dt.datetime | None:
	if not isinstance(value, str) or not value:
		return None
	try:
		parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
	except ValueError:
		return None
	return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


def _iso(value: dt.datetime) -> str:
	return value.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _minutes(delta: dt.timedelta) -> int:
	return max(0, int(delta.total_seconds() // 60))


def fingerprint(kind: int, reason: str, phase: str) -> str:
	"""12 hex of sha1 over kind, reason and phase (no item number)."""
	return hashlib.sha1(f"{kind}|{reason}|{phase}".encode("utf-8")).hexdigest()[:12]


def _label_names(item: dict) -> set[str]:
	names = set()
	for label in item.get("labels") or []:
		name = label.get("name") if isinstance(label, dict) else label
		if isinstance(name, str):
			names.add(name)
	return names


def _config(raw: object) -> dict:
	config = dict(DEFAULT_CONFIG)
	if isinstance(raw, dict):
		for key, default in DEFAULT_CONFIG.items():
			value = raw.get(key)
			if isinstance(default, bool):
				if isinstance(value, bool):
					config[key] = value
				elif isinstance(value, str):
					config[key] = value.strip().lower() == "true"
				continue
			try:
				number = int(str(value).strip())
			except (TypeError, ValueError):
				continue
			if 0 <= number <= 1_000_000:
				config[key] = number
	return config


def _trusted_comments(info: dict, trusted_login: str) -> list[tuple[dt.datetime, str]]:
	found = []
	for comment in info.get("comments") or []:
		if not isinstance(comment, dict) or not trusted_login or comment.get("login") != trusted_login:
			continue
		created = _time(comment.get("created_at"))
		if created is not None:
			found.append((created, str(comment.get("body") or "")))
	return sorted(found, key=lambda pair: pair[0])


def _newest_labeled(info: dict, label: str) -> dt.datetime | None:
	newest = None
	for event in info.get("labeled") or []:
		if isinstance(event, dict) and event.get("label") == label and event.get("removed") is not True:
			created = _time(event.get("created_at"))
			if created and (newest is None or created > newest):
				newest = created
	return newest


def _marker_phase_since(trusted: list[tuple[dt.datetime, str]], label: str) -> dt.datetime | None:
	"""The phase start from the newest trusted stall-state marker, when it names this phase."""
	for _, body in reversed(trusted):
		start = body.find(STATE_MARKER)
		if start < 0:
			continue
		end = body.find("AI_STANDALONE_STALL_STATE_V1 -->", start + len(STATE_MARKER))
		try:
			state = json.loads(body[start + len(STATE_MARKER):end if end > 0 else None].strip())
		except ValueError:
			return None
		if not isinstance(state, dict) or str(state.get("last_seen_phase") or "") not in (label, label.removeprefix("ai:")):
			return None
		since_ts = state.get("status_since_ts")
		if isinstance(since_ts, bool) or not isinstance(since_ts, (int, float)) or since_ts <= 0:
			return None
		try:
			return dt.datetime.fromtimestamp(since_ts, dt.timezone.utc)
		except (ValueError, OverflowError, OSError):
			return None
	return None


def _last_line(body: str) -> str:
	lines = [line.strip() for line in str(body or "").splitlines() if line.strip()]
	return lines[-1] if lines else ""


def _audit_hold_marker(trusted: list[tuple[dt.datetime, str]], number: int) -> tuple[dt.datetime, str] | None:
	"""(time, attributes) of the newest trusted audit-hold marker naming this item.

	Only a comment's last non-empty line counts (the producer's contract), so
	a summary quoting an older hold or release changes nothing.
	"""
	for created, body in reversed(trusted):
		match = AUDIT_HOLD_RE.fullmatch(_last_line(body))
		if match and int(match.group(1)) == number:
			return created, match.group(2)
	return None


def _operator_step_since(trusted: list[tuple[dt.datetime, str]], number: int) -> dt.datetime | None:
	"""When the newest trusted unblock verdict on this item is an operator step, its time.

	Same record as the judge's unblock_operator_step_placeholder: the verdict
	marker on the comment's last line, and the "until the operator step is done"
	line in the same comment. A later verdict of any other kind ends the wait.
	"""
	for created, body in reversed(trusted):
		match = UNBLOCK_VERDICT_RE.fullmatch(_last_line(body))
		if not match or int(match.group(1)) != number:
			continue
		# CRLF bodies: the line regex is anchored on `$`, so normalize first.
		if match.group(2) == "operator_step" and OPERATOR_STEP_LINE_RE.search(body.replace("\r\n", "\n")):
			return created
		return None
	return None


def _newest_verdict_since(trusted: list[tuple[dt.datetime, str]], number: int) -> dt.datetime | None:
	"""The time of the newest trusted unblock verdict on this item, of any kind.

	A "human input required" comment older than a later verdict is history:
	the judge has acted on the block since then.
	"""
	for created, body in reversed(trusted):
		match = UNBLOCK_VERDICT_RE.fullmatch(_last_line(body))
		if match and int(match.group(1)) == number:
			return created
	return None


def _audit_held(trusted: list[tuple[dt.datetime, str]], number: int) -> dt.datetime | None:
	"""When the newest trusted audit-hold marker for this item has no `state=`, its time."""
	marker = _audit_hold_marker(trusted, number)
	if marker is None or "state=" in marker[1]:
		return None
	return marker[0]


def _dependency_release_since(trusted: list[tuple[dt.datetime, str]]) -> dt.datetime | None:
	"""The start of a release wait from the newest trusted AI_DEPENDENCY_WAIT_V1 marker."""
	for created, body in reversed(trusted):
		matches = list(DEPENDENCY_WAIT_RE.finditer(body))
		if not matches:
			continue
		try:
			payload = json.loads(matches[-1].group(1))
		except ValueError:
			return None
		if not isinstance(payload, dict) or payload.get("kind") != "release":
			return None
		return _time(payload.get("since")) or created
	return None


def _audit_fix_coverage(open_items: object, trusted_login: str, repo: str) -> dict[int, int]:
	"""Item number -> the open trusted `ai:audit-fix` issue whose body references it."""
	covered: dict[int, int] = {}
	if not trusted_login or not REPO_RE.match(repo or ""):
		return covered
	for item in open_items if isinstance(open_items, list) else []:
		if not isinstance(item, dict) or not str(item.get("number", "")).isdigit() or item.get("is_pr"):
			continue
		fix = item.get("audit_fix")
		if AUDIT_FIX_LABEL not in _label_names(item) or item.get("author_login") != trusted_login \
				or not isinstance(fix, dict) or fix.get("marker") is not True:
			continue
		for ref in fix.get("refs") or []:
			ref_repo, _, ref_number = str(ref).partition("#")
			if ref_repo.lower() == repo.lower() and ref_number.isdigit():
				covered.setdefault(int(ref_number), int(item["number"]))
	return covered


def _comment_id(comment: dict) -> str:
	value = str(comment.get("id") if comment.get("id") is not None else "")
	return value if value.isdigit() and value != "0" else ""


def _trusted_commands(info: dict | None, trusted_login: str, prefixes: tuple[str, ...]) -> list[dict]:
	"""Comments whose body starts with a command, from the pipeline login or a trusted User, oldest first.

	A User counts only with OWNER / MEMBER / COLLABORATOR association; a row
	without the GraphQL author type or association (an older details file)
	counts only from the pipeline login (fail closed).
	"""
	found = []
	for comment in (info or {}).get("comments") or []:
		if not isinstance(comment, dict):
			continue
		body = str(comment.get("body") or "").replace("\r\n", "\n")
		first = body.split("\n", 1)[0].rstrip()
		if not any(first == prefix or first.startswith((prefix + " ", prefix + "\t")) for prefix in prefixes):
			continue
		login = str(comment.get("login") or "")
		if not ((bool(trusted_login) and login == trusted_login)
				or (comment.get("author_type") == "User" and comment.get("association") in TRUSTED_ASSOCIATIONS)):
			continue
		created = _time(comment.get("created_at"))
		if created is not None:
			found.append({"time": created, "id": _comment_id(comment), "body": body, "first": first, "login": login,
				"author_type": comment.get("author_type"), "association": comment.get("association")})
	return sorted(found, key=lambda row: row["time"])


def _approvals(info: dict | None, trusted_login: str, number: int) -> list[dict]:
	"""Trusted `/approved` comments, oldest first; `retry_of` names the approval a watchdog retry repeats."""
	approvals = []
	for row in _trusted_commands(info, trusted_login, ("/approved",)):
		retry_of = ""
		if row["login"] == trusted_login:
			match = APPROVAL_RETRY_MARKER_RE.fullmatch(_last_line(row["body"]))
			if match and int(match.group(1)) == number:
				retry_of = match.group(2)
		tokens = row["first"].split()
		row["retry_of"] = retry_of
		row["tags"] = [tag for tag in APPROVAL_TAG_ALLOWLIST if tag in tokens]
		approvals.append(row)
	return approvals


def _owner_typed(row: dict) -> bool:
	"""An `/approved` row the repository owner typed (a User with OWNER association, no automation text).

	Stricter than orchestrate_lib.is_owner_typed_approval, so a row this accepts
	is one implement's owner gate accepts too; a row without the GraphQL author
	type or association never counts (fail closed).
	"""
	body = str(row.get("body") or "")
	return (row.get("author_type") == "User" and row.get("association") == "OWNER"
		and "<!--" not in body and "[auto-" not in body.lower() and not OWNER_TYPED_AUTOMATION_LINE_RE.search(body))


def _newest_plan(info: dict | None, trusted_login: str) -> dt.datetime | None:
	"""The time of the newest plan comment from the pipeline login (or a trusted bot)."""
	newest = None
	for comment in (info or {}).get("comments") or []:
		if not isinstance(comment, dict):
			continue
		login = str(comment.get("login") or "")
		if not ((bool(trusted_login) and login == trusted_login) or login in TRUSTED_BOT_LOGINS):
			continue
		body = str(comment.get("body") or "").replace("\r\n", "\n")
		first = next((line for line in body.split("\n") if line.strip()), "")
		if not (PLAN_PROPOSAL_RE.fullmatch(_last_line(body)) or PLAN_FIRST_LINE_RE.match(first)):
			continue
		created = _time(comment.get("created_at"))
		if created is not None and (newest is None or created > newest):
			newest = created
	return newest


def _hold_after(trusted: list[tuple[dt.datetime, str]], since: dt.datetime) -> tuple[dt.datetime, str, str] | None:
	"""(time, reason, waits_on) of the newest trusted plan hold marker newer than `since`."""
	for created, body in reversed(trusted):
		if created <= since:
			break
		text = body.replace("\r\n", "\n")
		for pattern, reason, waits_on in PLAN_HOLD_MARKERS:
			if pattern.search(text):
				return created, reason, waits_on
	return None


def _approval_refusals(trusted: list[tuple[dt.datetime, str]], number: int) -> dict[str, str]:
	"""Approval comment id -> the reason of the newest trusted implement preflight refusal naming it."""
	refused: dict[str, str] = {}
	for _, body in trusted:
		text = body.replace("\r\n", "\n")
		match = APPROVAL_HOLD_PREFLIGHT_RE.fullmatch(_last_line(text))
		if not match or int(match.group(1)) != number or match.group(2) == "none":
			continue
		reason = APPROVAL_HOLD_REASON_RE.search(text)
		refused[match.group(2)] = reason.group(1) if reason else "unknown"
	return refused


def _newest_unlabeled(info: dict, names: tuple[str, ...]) -> dt.datetime | None:
	newest = None
	for event in info.get("labeled") or []:
		if isinstance(event, dict) and event.get("removed") is True and event.get("label") in names:
			created = _time(event.get("created_at"))
			if created and (newest is None or created > newest):
				newest = created
	return newest


def _approval_kinds(item: dict, number: int, labels: set[str], info: dict | None, trusted: list[tuple[dt.datetime, str]],
	trusted_login: str, now: dt.datetime, config: dict) -> tuple[dict | None, str, int]:
	"""Kinds 8 and 9 (issue #11780) for an issue; (None, "", 0) when neither applies."""
	if info is None:
		return None, "", 0
	comments = info.get("comments") or []
	truncated = isinstance(info.get("comments_total"), int) and info["comments_total"] > len(comments)
	plan_time = _newest_plan(info, trusted_login)
	phase_or_stop = labels & NO_PHASE_BLOCKING_LABELS
	failed = any(name.endswith("-failed") for name in labels)
	if not phase_or_stop and not failed:
		# Kind 8: a plan was posted, and the issue was left with no phase label.
		if plan_time is None:
			created = _time(item.get("created_at"))
			inside_kind1 = created is not None and now - created <= dt.timedelta(hours=int(config["no_labels_lookback_hours"]))
			# A thread longer than the fetched window may hide a plan: fail closed,
			# except inside the kind-1 window, where kind 1 decides as before.
			return (None, "plan_not_visible", 0) if truncated and not inside_kind1 else (None, "", 0)
		if not _author_trusted(item, trusted_login):
			return None, "untrusted_author", 0
		if any(row["time"] > plan_time for row in _trusted_commands(info, trusted_login, ("/answer", "/reclarify"))):
			return None, "replan_requested", 0
		if OWNER_APPROVAL_REQUIRED_LABEL in labels:
			# A hold only the owner can clear: never relabelled by the watchdog.
			return _entry(number, False, 6, "person", "owner_approval_required", "no_labels", plan_time, now), "", 0
		hold = _hold_after(trusted, plan_time)
		if hold is not None:
			return _entry(number, False, 6, hold[2], hold[1], "no_labels", hold[0], now), "", 0
		budget = int(config["no_phase_minutes"])
		if budget <= 0:
			return None, "phase_budget_off", 0
		removed = _newest_unlabeled(info, ("ai:planning", AWAITING_APPROVAL_LABEL))
		since = max(plan_time, removed) if removed else plan_time
		if now - since < dt.timedelta(minutes=budget) or _labeled_after(info, now - dt.timedelta(minutes=budget)):
			return None, "within_budget", 0
		return _entry(number, False, 8, "pipeline", "no_phase_after_plan", "no_labels", since, now,
			"restore_awaiting_approval"), "", budget

	# Kind 9: an approval for the current plan that implement never used. A
	# leftover ai:planning beside ai:awaiting-approval (plan.yml's removal failed
	# after the add was confirmed) does not hide it: an active plan run is
	# skipped earlier (`active_run`), and a newer plan rules the approval out.
	if AWAITING_APPROVAL_LABEL not in labels or IMPLEMENTING_LABEL in labels or failed \
			or phase_or_stop - {AWAITING_APPROVAL_LABEL, "ai:planning"}:
		return None, "", 0
	if plan_time is None and not truncated:
		# No plan comment at all: nothing to retry an approval for.
		return None, "", 0
	approvals = _approvals(info, trusted_login, number)
	originals = [row for row in approvals if not row["retry_of"]]
	if not originals or not originals[-1]["id"]:
		return None, "no_trusted_approval", 0
	original = originals[-1]
	# A plan outside the fetched window is older than every fetched comment.
	if plan_time is not None and original["time"] <= plan_time:
		return None, "approval_older_than_plan", 0
	chain = [row for row in approvals if row is original or (row["retry_of"] == original["id"] and row["time"] > original["time"])]
	newest = chain[-1]
	if OWNER_APPROVAL_REQUIRED_LABEL in labels and (plan_time is None
			or not any(_owner_typed(row) and row["time"] > plan_time for row in approvals)):
		# implement refuses a pipeline retry here without a preflight marker
		# unless the owner typed an /approved of the newest plan
		# (`owner_approved_plan`): without one, only the owner can start it.
		return _entry(number, False, 6, "person", "owner_approval_required", AWAITING_APPROVAL_LABEL, newest["time"], now), "", 0
	hold = _hold_after(trusted, newest["time"])
	if hold is not None:
		return _entry(number, False, 6, hold[2], hold[1], AWAITING_APPROVAL_LABEL, hold[0], now), "", 0
	refused = _approval_refusals(trusted, number).get(newest["id"]) if newest["id"] else None
	if refused in APPROVAL_OWNER_REASONS:
		# Only the owner can clear it (an issue-body grant or a new issue).
		return _entry(number, False, 6, "person", f"approval_hold_{refused}", AWAITING_APPROVAL_LABEL, newest["time"], now), "", 0
	if refused in APPROVAL_RETRY_ONCE_REASONS and newest is not original:
		# Issue #12594: the watchdog's one retry was refused again, so a person
		# must clear it; a heal report could only end as "build nothing".
		return _entry(number, False, 6, "person", f"approval_hold_{refused}", AWAITING_APPROVAL_LABEL, newest["time"], now), "", 0
	budget = int(config["approval_unused_minutes"])
	if budget <= 0:
		return None, "phase_budget_off", 0
	window = dt.timedelta(minutes=budget)
	if now - newest["time"] < window or _labeled_after(info, now - window):
		return None, "within_budget", 0
	# `since` is the original approval: the watchdog's own retries never start
	# a new episode or reset the attempt count.
	entry = _entry(number, False, 9, "pipeline", "approval_not_used", AWAITING_APPROVAL_LABEL, original["time"], now, "retry_approval")
	entry["approval_id"] = original["id"]
	entry["approval_tags"] = list(original["tags"])
	if refused is not None and newest is not original:
		# The preflight refused the watchdog's own retry: the reason still holds.
		entry["force_heal"] = True
	return entry, "", budget


def _labeled_after(info: dict, since: dt.datetime) -> bool:
	# Additions and removals (`removed: true`) of pipeline labels both count as
	# a phase change; engine labels are metadata, not a phase.
	for event in info.get("labeled") or []:
		if not isinstance(event, dict) or not str(event.get("label") or "").startswith("ai:") \
				or event.get("label") in ENGINE_LABELS:
			continue
		created = _time(event.get("created_at"))
		if created and created > since:
			return True
	return False


def _author_trusted(item: dict, trusted_login: str) -> bool:
	login = str(item.get("author_login") or "")
	return (
		str(item.get("author_association") or "") in TRUSTED_ASSOCIATIONS
		or (bool(trusted_login) and login == trusted_login)
		or login in TRUSTED_BOT_LOGINS
	)


def _runs_by_item(runs: object) -> dict[tuple[int, str], list[dict]]:
	"""Completed runs keyed by (item number, family), newest first."""
	keyed: dict[tuple[int, str], list[dict]] = {}
	for run in runs if isinstance(runs, list) else []:
		if not isinstance(run, dict):
			continue
		name = str(run.get("name") or "")
		title = str(run.get("display_title") or "")
		linked = False
		if str(run.get("event") or "") in RUN_LINK_EVENTS and name:
			for family, pattern in RUN_FAMILY_RES:
				match = pattern.search(title)
				tag = "pr" if family == "review" else "issue"
				if match and (title == f"{name} [{tag}:{match.group(1)}]"
						or (title == name and match.end() == len(title))):
					keyed.setdefault((int(match.group(1)), family), []).append(run)
					linked = True
					break
		if not linked:
			if REVIEW_PATH_RE.search(str(run.get("path") or "")):
				for pr in run.get("pull_requests") or []:
					if isinstance(pr, dict) and str(pr.get("number", "")).isdigit():
						keyed.setdefault((int(pr["number"]), "review"), []).append(run)
	for runs_list in keyed.values():
		runs_list.sort(key=lambda run: str(run.get("created_at") or ""), reverse=True)
	return keyed


def _review_runs_by_head(runs: object) -> dict[str, list[dict]]:
	keyed: dict[str, list[dict]] = {}
	for run in runs if isinstance(runs, list) else []:
		if isinstance(run, dict) and REVIEW_PATH_RE.search(str(run.get("path") or "")):
			head = str(run.get("head_sha") or "").lower()
			if SHA_RE.match(head):
				keyed.setdefault(head, []).append(run)
	for runs_list in keyed.values():
		runs_list.sort(key=lambda run: str(run.get("created_at") or ""), reverse=True)
	return keyed


def _oldest_run(runs: object) -> dt.datetime | None:
	oldest = None
	for run in runs if isinstance(runs, list) else []:
		created = _time(run.get("created_at")) if isinstance(run, dict) else None
		if created and (oldest is None or created < oldest):
			oldest = created
	return oldest


def _state_entries(state: object) -> dict:
	if isinstance(state, dict) and state.get("schema") == STATE_SCHEMA and isinstance(state.get("items"), dict):
		return state["items"]
	return {}


def _entry(item: int, is_pr: bool, kind: int, waits_on: str, reason: str, phase: str, since: dt.datetime | None,
	now: dt.datetime, route: str = "none", head: str = "", label: str = "") -> dict:
	since = since or now
	return {
		"item": item,
		"is_pr": is_pr,
		"kind": kind,
		"waits_on": waits_on,
		"reason": reason,
		"phase": phase,
		"age_minutes": _minutes(now - since),
		"since": _iso(since),
		"route": route,
		"fp": fingerprint(kind, reason, phase),
		"head": head if SHA_RE.match(head or "") else "",
		"label": label,
	}


def _classify_item(item: dict, info: dict | None, keyed_runs: dict, head_runs: dict, trusted_login: str,
	now: dt.datetime, config: dict, oldest_run: dt.datetime | None, covered_by_fix: bool = False) -> tuple[dict | None, str, int]:
	"""(entry or None, skip reason, budget minutes) for one non-excluded item."""
	number = int(item["number"])
	is_pr = bool(item.get("is_pr") or item.get("pull_request"))
	labels = _label_names(item)
	info = info if isinstance(info, dict) else None
	trusted = _trusted_comments(info, trusted_login) if info else []
	pr = info.get("pr") if info and isinstance(info.get("pr"), dict) else {}
	head = str(pr.get("head") or "").lower()

	# Kind 6: an audit-held item waits on its own audit fix (#10453); never routed.
	held_since = _audit_held(trusted, number)
	if held_since is not None:
		return _entry(number, is_pr, 6, "time", "audit_hold", "none", held_since, now), "", 0
	# Kind 6: person and release waits are listed, never routed.
	for label in PERSON_LABELS:
		if label in labels:
			since = (_newest_labeled(info, label) if info else None) or _time(item.get("updated_at"))
			return _entry(number, is_pr, 6, "person", label.removeprefix("ai:").replace("-", "_"), label, since, now), "", 0
	# A "human input required" comment older than a newer trusted unblock
	# verdict of any kind is history: an operator_step verdict is listed below,
	# any other verdict leaves the block to the unblock scan.
	operator_cutoff = _newest_verdict_since(trusted, number) if "ai:blocked" in labels else None
	if "ai:blocked" in labels and any(HUMAN_INPUT_RE.search(body) for created, body in trusted
			if operator_cutoff is None or created > operator_cutoff):
		since = (_newest_labeled(info, "ai:blocked") if info else None) or _time(item.get("updated_at"))
		return _entry(number, is_pr, 6, "person", "human_input_required", "ai:blocked", since, now), "", 0
	# Only the newest trusted pipeline comment (stall-state and routing markers
	# aside) can declare a current wait: an older WAITING: line whose wait has
	# since ended must not park the item for good.
	current = [pair for pair in trusted if STATE_MARKER not in pair[1] and ROUTE_MARKER_PREFIX not in pair[1]]
	if current:
		created, body = current[-1]
		match = WAITING_RE.search(body)
		if match:
			target = match.group(1).lower()
			waits_on = "release" if target == "release" else "time"
			return _entry(number, is_pr, 6, waits_on, f"waiting_{target}", "none", created, now), "", 0
	if "ai:waiting-on-dependency" in labels:
		# The dependency handler's own marker names a release wait.
		release_since = _dependency_release_since(trusted)
		if release_since is not None:
			return _entry(number, is_pr, 6, "release", "waiting_release", "ai:waiting-on-dependency", release_since, now), "", 0
	if labels & set(BLOCK_LABELS):
		# G4: a block parked on an operator step waits on a person; listed with its
		# age, never routed (the unblock scan still owns the block label).
		operator_since = _operator_step_since(trusted, number)
		if operator_since is not None:
			return _entry(number, is_pr, 6, "person", "operator_step", "none", operator_since, now), "", 0
		return None, "unblock_scan_owns", 0
	# Every kind below routes. A comment history longer than the fetched window
	# that shows no hold marker for the item leaves the hold state unknown, but
	# a hold only exists while an open audit-fix issue covers the item. So the
	# item waits (not routed) only while it is covered; the wait ends when the
	# fix closes, and an uncovered item is never excluded for good. A fix filed
	# in another repository is not seen here (fail open, as for #10511).
	if covered_by_fix and info is not None and isinstance(info.get("comments_total"), int) \
			and info["comments_total"] > len(info.get("comments") or []) and _audit_hold_marker(trusted, number) is None:
		return None, "comments_truncated", 0

	# Kind 2: dedicated-handler phases.
	for label, key in DEDICATED_PHASES.items():
		if label not in labels:
			continue
		budget = int(config.get(key) or 0)
		if budget <= 0:
			if label == "ai:waiting-on-dependency":
				# The dependency handler owns it (DEPENDENCY_WAIT_ESCALATE_DAYS):
				# listed as a time wait, never routed.
				since = (_newest_labeled(info, label) if info else None) or _time(item.get("updated_at"))
				return _entry(number, is_pr, 6, "time", "waiting_dependency", label, since, now), "", 0
			return None, "phase_budget_off", 0
		if info is None:
			return None, "no_details", 0
		since = _marker_phase_since(trusted, label) or _newest_labeled(info, label)
		if since is None:
			return None, "phase_age_unknown", 0
		if now - since < dt.timedelta(minutes=budget):
			return None, "within_budget", 0
		return _entry(number, is_pr, 2, "pipeline", "phase_budget_exceeded", label, since, now, "unblock_route", head), "", budget

	if is_pr:
		if info is None:
			return None, "no_details", 0
		# A required check running on the current head is a run in progress:
		# no route for the PR at all (an update-branch would supersede it, and
		# a capped-head or failed-review route would act on a head under test).
		if any(isinstance(check, dict) and check.get("required") and str(check.get("status") or "").upper() == "IN_PROGRESS"
				for check in pr.get("checks") or []):
			return None, "checks_running", 0
		# Kind 3: auto-merge on, not merged.
		enabled_at = _time(pr.get("auto_merge_enabled_at"))
		budget = int(config["automerge_stuck_minutes"])
		# A kind-3 state that routes nothing does not rule out kinds 4 and 5:
		# its reason is only returned when neither of them fires.
		fallback = "not_stalled"
		if enabled_at and now - enabled_at >= dt.timedelta(minutes=budget):
			state = str(pr.get("merge_state") or "").upper()
			if state == "BEHIND":
				if pr.get("cross_repo"):
					return None, "cross_repository", 0
				return _entry(number, True, 3, "pipeline", "automerge_behind", "none", enabled_at, now, "update_branch", head), "", budget
			if state == "BLOCKED":
				checks = [check for check in pr.get("checks") or [] if isinstance(check, dict) and check.get("required")]
				if not checks:
					# No required context reported: the block may be a review
					# approval, CODEOWNERS or conversation resolution (a person),
					# which the rollup cannot tell apart from a missing check.
					fallback = "blocked_other"
				running = any(str(check.get("status") or "").upper() == "IN_PROGRESS" for check in checks)
				if not running and any(str(check.get("conclusion") or "").upper() in FAILED_CHECK_STATES for check in checks):
					return _entry(number, True, 3, "pipeline", "required_check_failed", "none", enabled_at, now, "unblock_route", head), "", budget
				pending = [check for check in checks if str(check.get("status") or "").upper() != "COMPLETED"]
				if not checks:
					pass
				elif running:
					# A required check that is running is a run in progress, never a
					# stall, also when another required check already failed.
					fallback = "checks_running"
				elif pending:
					# Age a pending check from its own start (a fresh push restarts
					# it), not from when auto-merge was turned on.
					started = [t for t in (_time(check.get("started_at")) for check in pending) if t is not None]
					since = max([enabled_at] + started)
					if now - since < dt.timedelta(minutes=budget):
						fallback = "checks_running"
					else:
						return _entry(number, True, 3, "pipeline", "required_check_missing", "none", since, now, "unblock_route", head), "", budget
				else:
					fallback = "blocked_other"
			elif state == "DIRTY":
				fallback = "conflict_sweep_owns"
			elif state in ("", "UNKNOWN"):
				fallback = "merge_state_unknown"
		# Kind 4: review gate capped on the current head.
		if SHA_RE.match(head):
			cap_budget = int(config["capped_head_minutes"])
			for created, body in reversed(trusted):
				clean = CLEAN_MARKER_RE.fullmatch(_last_line(body)) if body.startswith(CLEAN_SUMMARY_PREFIX) else None
				if clean and clean.group(1) == head:
					# A trusted clean review of this head, newer than any cap marker
					# (the gate's rule: editor summary, marker on its last line).
					break
				# The producer writes the cap as its comment's last line
				# (scripts/review_autofix_step_fingerprint_cap_block.sh); an inline
				# quotation of an older cap ("First error") does not count.
				match = CAP_MARKER_RE.match(_last_line(body))
				if match and match.group(1) == head:
					# A green review run is no proof the head was reviewed: the cap
					# gate itself ends `success` without a reviewer
					# (AUTOFIX_FINGERPRINT_CAP_ALREADY_APPLIED). Only a new head ends it.
					if now - created >= dt.timedelta(minutes=cap_budget):
						return _entry(number, True, 4, "pipeline", "capped_head", "none", created, now, "unblock_route", head), "", cap_budget
					break
		# Kind 5: the newest review run failed and left no label.
		review_runs = list(keyed_runs.get((number, "review"), []))
		if SHA_RE.match(head):
			review_runs += head_runs.get(head, [])
		review_runs.sort(key=lambda run: str(run.get("created_at") or ""), reverse=True)
		found = _failed_run_entry(number, True, "review", review_runs, labels, info, now, config, head)
		if found:
			return found, "", int(config["failed_run_grace_minutes"])
		return None, fallback, 0

	# Issues: kind 5 for clarify / plan / implement.
	for family in ("implement", "plan", "clarify"):
		found = _failed_run_entry(number, False, family, keyed_runs.get((number, family), []), labels, info, now, config, "")
		if found:
			return found, "", int(config["failed_run_grace_minutes"])

	# Kinds 8 and 9 (issue #11780): a dropped phase label after a plan, and an
	# approval implement never used.
	found, reason, budget = _approval_kinds(item, number, labels, info, trusted, trusted_login, now, config)
	if found is not None or reason:
		return found, reason, budget

	# Kind 1: an issue that never entered the pipeline.
	if any(label.startswith("ai:") and label not in ENGINE_LABELS for label in labels):
		return None, "not_stalled", 0
	created = _time(item.get("created_at"))
	if created is None:
		return None, "not_stalled", 0
	if now - created > dt.timedelta(hours=int(config["no_labels_lookback_hours"])):
		return None, "outside_lookback", 0
	budget = int(config["no_labels_minutes"])
	if now - created < dt.timedelta(minutes=budget):
		return None, "within_budget", 0
	if keyed_runs.get((number, "clarify")):
		return None, "clarify_ran", 0
	if not _author_trusted(item, trusted_login):
		if labels & ENGINE_LABELS:
			return _entry(number, False, 6, "person", "untrusted_author_engine_label", "none", created, now), "", 0
		return None, "untrusted_author", 0
	if config.get("runs_truncated") and (oldest_run is None or created <= oldest_run):
		return None, "runs_window_incomplete", 0
	if info is None:
		return None, "no_details", 0
	if any(STATE_MARKER in body for _, body in trusted):
		return None, "stall_marker_present", 0
	return _entry(number, False, 1, "pipeline", "never_entered", "no_labels", created, now, "enroll_no_labels"), "", budget


def _failed_run_entry(number: int, is_pr: bool, family: str, runs: list, labels: set[str], info: dict | None,
	now: dt.datetime, config: dict, head: str) -> dict | None:
	if not runs:
		return None
	newest = next((run for run in runs if run.get("conclusion") != "skipped"), None)
	if newest is None or newest.get("conclusion") not in FAILED_CONCLUSIONS:
		return None
	if is_pr and str(newest.get("event") or "") == "workflow_dispatch":
		# A dispatched review runs on the default branch's SHA, so nothing binds
		# it to the PR's current head; a push since then would get the label
		# for a head nobody reviewed. Fail closed (no label).
		return None
	if is_pr and head and str(newest.get("head_sha") or "").lower() not in ("", head):
		return None
	label = FAILURE_LABEL_BY_FAMILY[family]
	if label in labels or any(name.endswith("-failed") for name in labels):
		return None
	if labels & FAMILY_MOVED_ON_LABELS.get(family, frozenset()):
		return None
	started = _time(newest.get("created_at"))
	ended = _time(newest.get("updated_at")) or started
	if started is None or ended is None or info is None:
		return None
	if now - ended < dt.timedelta(minutes=int(config["failed_run_grace_minutes"])):
		return None
	# Measured from the run's end: phase runs relabel the item while they run
	# (plan.yml adds ai:planning), and that change is not progress past the failure.
	if _labeled_after(info, ended):
		return None
	return _entry(number, is_pr, 5, "pipeline", f"{family}_run_{newest.get('conclusion')}", family, ended, now,
		"add_failure_label", head, label)


def classify(open_items: object, details: object, runs: object, active: object, state: object, trusted_login: str,
	now: dt.datetime, raw_config: object = None, repo: str = "") -> dict:
	config = _config(raw_config)
	audit_fix_covered = _audit_fix_coverage(open_items, trusted_login, repo)
	details = details if isinstance(details, dict) else {}
	active_set = {int(n) for n in (active if isinstance(active, list) else []) if str(n).isdigit()}
	entries_state = _state_entries(state)
	keyed_runs = _runs_by_item(runs)
	head_runs = _review_runs_by_head(runs)
	oldest_run = _oldest_run(runs)
	attempts_max = int(config["route_attempts_max"])
	skipped: dict[str, int] = {}
	listed: list[dict] = []
	seen: set[int] = set()
	considered = 0

	def skip(reason: str) -> None:
		skipped[reason] = skipped.get(reason, 0) + 1

	for item in open_items if isinstance(open_items, list) else []:
		if not isinstance(item, dict) or not str(item.get("number", "")).isdigit():
			continue
		number = int(item["number"])
		if number in seen:
			continue
		seen.add(number)
		considered += 1
		labels = _label_names(item)
		title = str(item.get("title") or "")
		if labels & TRACKER_LABELS:
			skip("tracker")
			continue
		if MANAGED_LABEL in labels:
			skip("orchestrator_managed")
			continue
		if E2E_TEST_TITLE_RE.search(title):
			skip("e2e_test_item")
			continue
		if item.get("draft") or SKIP_AI_TITLE_RE.search(title):
			skip("owner_hold")
			continue
		if number in active_set:
			skip("active_run")
			continue
		info = details.get(str(number))
		if isinstance(info, dict) and isinstance(info.get("pr"), dict) and info["pr"].get("draft") is True:
			skip("owner_hold")
			continue
		if UNBLOCK_CLOSED_LABEL in labels:
			skip("unblock_closed")
			continue
		entry, reason, budget = _classify_item(item, info, keyed_runs, head_runs, trusted_login, now, config, oldest_run,
			number in audit_fix_covered)
		if entry is None:
			skip(reason)
			continue
		if entry["route"] != "none":
			recorded = entries_state.get(f"{number}:{entry['fp']}")
			recorded = recorded if isinstance(recorded, dict) else {}
			last_route = _time(recorded.get("last_ts"))
			if last_route is not None and (_time(entry.get("since")) or now) > last_route:
				# The stall started after the last route: a new episode, so the
				# old attempts and heal latch do not carry over; record() starts a
				# fresh entry from the routed row's flag.
				recorded = {}
				entry["new_episode"] = True
			elif entry.get("is_pr") and entry.get("head") and SHA_RE.match(str(recorded.get("head") or "")) \
					and recorded["head"] != entry["head"] \
					and not (recorded.get("route") == "update_branch" and recorded.get("outcome") == "ok"):
				# A new PR head gets its own recovery attempts and heal latch, except
				# after the watchdog's own successful update-branch: moving the head
				# is that route's expected effect, and resetting there would update a
				# PR on a busy base every tick without ever reaching the attempt cap.
				# A failed or deferred update moved nothing, so a new head then is
				# someone else's push and starts its own episode.
				recorded = {}
				entry["new_episode"] = True
			attempts = recorded.get("attempts") if isinstance(recorded.get("attempts"), int) else 0
			last = _time(recorded.get("last_ts"))
			entry["attempts"] = attempts
			if last is not None and now - last < dt.timedelta(minutes=max(budget, 1)):
				# Routed recently: give the route one budget to work. The poller
				# keeps an unblock handoff pending meanwhile (held_route), only when
				# the last write was a delivered routing marker and no heal report
				# ended the item's routing.
				if recorded.get("route") == entry["route"] == "unblock_route" and recorded.get("outcome", "ok") == "ok" \
						and recorded.get("heal_sent") is not True:
					entry["held_route"] = entry["route"]
				entry["route"] = "none"
				entry["reason_hold"] = "route_cooldown"
			elif entry.get("force_heal") and attempts_max <= 0:
				# The refusal repeated, but the heal ladder is off: never retry it.
				entry["route"] = "none"
				entry["reason_hold"] = "reason_still_holds"
			elif attempts >= attempts_max > 0 or entry.get("force_heal"):
				if recorded.get("heal_sent") is True:
					entry["route"] = "none"
					entry["reason_hold"] = "heal_sent"
				elif number in audit_fix_covered:
					# PR comment 7469256512: reference the open audit fix instead.
					entry["route"] = "none"
					entry["reason_hold"] = "audit_fix_covered"
					entry["audit_fix"] = audit_fix_covered[number]
				else:
					entry["stalled_kind"] = entry["kind"]
					entry["kind"] = 7
					entry["route"] = "heal_report"
					history = recorded.get("history") if isinstance(recorded.get("history"), list) else []
					entry["history"] = [h for h in history if isinstance(h, dict)][-STATE_MAX_HISTORY:]
		listed.append(entry)

	listed.sort(key=lambda entry: (-entry["age_minutes"], entry["item"]))
	counts = {"items": considered, "pipeline": 0, "person": 0, "release": 0, "time": 0, "routed": 0, "heal": 0}
	for entry in listed:
		counts[entry["waits_on"]] += 1
		if entry["route"] != "none":
			counts["routed"] += 1
		if entry["route"] == "heal_report":
			counts["heal"] += 1
	return {"items": listed, "counts": counts, "skipped": skipped,
		"audit_fix_covered": {str(n): m for n, m in sorted(audit_fix_covered.items())}}


def render_marker(item: object, kind: object, reason: str, fp: str, head: str = "") -> str:
	if not str(item).isdigit() or int(str(item)) < 1:
		raise UsageError("--item must be a positive integer")
	if not str(kind).isdigit() or not 1 <= int(str(kind)) <= 7:
		raise UsageError("--kind must be 1-7")
	if not TOKEN_RE.match(reason or ""):
		raise UsageError("--reason must match ^[a-z0-9_]{1,60}$")
	if not FP_RE.match(fp or ""):
		raise UsageError("--fp must be 12 lowercase hex characters")
	if head and not SHA_RE.match(head):
		raise UsageError("--head must be a 40-hex commit SHA")
	suffix = f" head={head}" if head else ""
	return f"<!-- ai:pipeline-watchdog-route:v1 item={int(str(item))} kind={int(str(kind))} reason={reason} fp={fp}{suffix} -->"


def record(state: object, now: dt.datetime, routed: object = None, needs_action: object = None, open_items: object = None) -> dict:
	"""The updated state: one attempt per routed entry with outcome `ok`, pruned and capped."""
	entries = {}
	for key, value in _state_entries(state).items():
		if isinstance(key, str) and re.fullmatch(r"[1-9][0-9]*:[0-9a-f]{12}", key) and isinstance(value, dict) \
				and isinstance(value.get("attempts"), int) and _time(value.get("last_ts")):
			entries[key] = value
	stamp = _iso(now)
	for row in routed if isinstance(routed, list) else []:
		if not isinstance(row, dict) or not str(row.get("item", "")).isdigit() or not FP_RE.match(str(row.get("fp") or "")):
			continue
		route = row.get("route")
		# A write that ran and failed counts like one that succeeded (cooldown
		# and the attempt cap apply); a deliberate no-write skip is not recorded.
		# `pending`: a ladder-end report deferred by the tick cap (retried later).
		# `deferred`: an update-branch candidate skipped as ineligible after its
		# PR read (held, merge-queued, ...): a cooldown without an attempt, so it
		# does not take the read slots every tick. `abandoned`: a ladder-end
		# report that can never be delivered (heal off, helper missing, refused
		# destination): recorded, never retried.
		outcome = row.get("outcome")
		if route not in ROUTES or route == "none" or outcome not in ("ok", "failed", "pending", "deferred", "abandoned") \
				or (outcome in ("pending", "abandoned") and route != "heal_report") \
				or (outcome == "deferred" and route != "update_branch"):
			continue
		key = f"{int(row['item'])}:{row['fp']}"
		current = entries.get(key) or {"attempts": 0, "first_ts": stamp, "heal_sent": False, "history": []}
		if row.get("new_episode") is True:
			# classify() saw a stall that began after the last route: a new episode.
			current = {"attempts": 0, "first_ts": stamp, "heal_sent": False, "history": []}
		if route == "heal_report":
			# Only a delivered report latches; a failed one waits one budget.
			if row.get("outcome") == "ok":
				current["heal_sent"] = True
		elif outcome != "deferred":
			current["attempts"] = int(current.get("attempts") or 0) + 1
		history = current.get("history") if isinstance(current.get("history"), list) else []
		if outcome != "deferred":
			current["history"] = (history + [{"route": route, "ts": stamp}])[-STATE_MAX_HISTORY:]
		head = row.get("head")
		if isinstance(head, str) and SHA_RE.match(head):
			current["head"] = head
		ladder_count = row.get("ladder_count")
		if isinstance(ladder_count, int) and not isinstance(ladder_count, bool) and 0 <= ladder_count <= 1000:
			current["ladder_count"] = ladder_count
		current["last_ts"] = stamp
		kind = row.get("kind")
		current["kind"] = kind if isinstance(kind, int) and not isinstance(kind, bool) and 1 <= kind <= KIND_MAX else 0
		current["route"] = route
		current["outcome"] = outcome
		for token_key in ("reason", "phase"):
			value = row.get(token_key)
			if isinstance(value, str) and PHASE_TOKEN_RE.match(value):
				current[token_key] = value
		entries[key] = current
	if isinstance(open_items, list):
		open_numbers = {str(item.get("number")) for item in open_items if isinstance(item, dict)}
		entries = {key: value for key, value in entries.items() if key.split(":", 1)[0] in open_numbers}
	if len(entries) > STATE_MAX_ENTRIES:
		newest = sorted(entries.items(), key=lambda pair: str(pair[1].get("last_ts")), reverse=True)[:STATE_MAX_ENTRIES]
		entries = dict(newest)
	listed = []
	if needs_action is None:
		# Not given (the ladder-end heal latch): keep the last tick's list.
		previous = state.get("needs_action") if isinstance(state, dict) and state.get("schema") == STATE_SCHEMA else None
		needs_action = previous if isinstance(previous, list) else []
	for row in needs_action if isinstance(needs_action, list) else []:
		if isinstance(row, dict) and str(row.get("item", "")).isdigit() and row.get("waits_on") in WAITS_ON:
			listed.append({
				"item": int(row["item"]),
				"waits_on": row["waits_on"],
				"reason": str(row.get("reason") or "") if TOKEN_RE.match(str(row.get("reason") or "")) else "unknown",
				"age_minutes": int(row.get("age_minutes") or 0) if str(row.get("age_minutes") or 0).isdigit() else 0,
			})
	return {"schema": STATE_SCHEMA, "updated_at": stamp, "items": entries, "needs_action": listed[:NEEDS_ACTION_MAX]}


def build_parser() -> argparse.ArgumentParser:
	parser = _Parser(description=__doc__.splitlines()[0])
	sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
	cmd = sub.add_parser("classify")
	cmd.add_argument("--open-items-file", required=True)
	cmd.add_argument("--details-file", required=True)
	cmd.add_argument("--runs-file", required=True)
	cmd.add_argument("--active-file")
	cmd.add_argument("--state-file")
	cmd.add_argument("--trusted-login", required=True)
	cmd.add_argument("--now", required=True)
	cmd.add_argument("--config-json", default="{}")
	cmd.add_argument("--repo", default="")
	marker = sub.add_parser("render-marker")
	marker.add_argument("--item", required=True)
	marker.add_argument("--kind", required=True)
	marker.add_argument("--reason", required=True)
	marker.add_argument("--fp", required=True)
	marker.add_argument("--head", default="")
	rec = sub.add_parser("record")
	rec.add_argument("--state-file", required=True)
	rec.add_argument("--now", required=True)
	rec.add_argument("--routed-file")
	rec.add_argument("--needs-action-file")
	rec.add_argument("--open-items-file")
	return parser


def _now(value: str) -> dt.datetime:
	now = _time(value)
	if now is None:
		raise UsageError(f"--now is not an ISO 8601 time: {value!r}")
	return now


def run(argv: list[str] | None = None) -> tuple[str, object]:
	args = build_parser().parse_args(argv)
	if args.command == "render-marker":
		return "text", render_marker(args.item, args.kind, args.reason, args.fp, args.head)
	if args.command == "record":
		try:
			state = _read_json(args.state_file, "--state-file", {})
		except InputError:
			# A corrupt state file is reset, never fatal.
			state = {}
		updated = record(state, _now(args.now), _read_json(args.routed_file, "--routed-file", []),
			_read_json(args.needs_action_file, "--needs-action-file", None) if args.needs_action_file else None,
			_read_json(args.open_items_file, "--open-items-file", None))
		path = Path(args.state_file)
		path.parent.mkdir(parents=True, exist_ok=True)
		tmp = path.with_name(path.name + ".tmp")
		tmp.write_text(json.dumps(updated, sort_keys=True), encoding="utf-8")
		tmp.replace(path)
		return "json", {"entries": len(updated["items"]), "needs_action": len(updated["needs_action"])}
	if not LOGIN_RE.match(args.trusted_login):
		raise UsageError(f"--trusted-login is not a GitHub login: {args.trusted_login!r}")
	try:
		config = json.loads(args.config_json or "{}")
	except ValueError as exc:
		raise UsageError(f"--config-json is not JSON: {exc}") from exc
	try:
		state = _read_json(args.state_file, "--state-file", {})
	except InputError:
		state = {}
	open_items = _read_json(args.open_items_file, "--open-items-file", [])
	runs = _read_json(args.runs_file, "--runs-file", [])
	if isinstance(runs, dict):
		runs = runs.get("workflow_runs", [])
	return "json", classify(open_items, _read_json(args.details_file, "--details-file", {}), runs,
		_read_json(args.active_file, "--active-file", []), state, args.trusted_login, _now(args.now), config, args.repo)


def main(argv: list[str] | None = None) -> int:
	try:
		mode, result = run(argv)
	except UsageError as exc:
		print(json.dumps({"error": str(exc)}))
		return 1
	except InputError as exc:
		print(json.dumps({"error": str(exc)}))
		return 2
	print(result if mode == "text" else json.dumps(result))
	return 0


if __name__ == "__main__":
	sys.exit(main())
