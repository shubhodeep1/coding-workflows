#!/usr/bin/env python3
"""Resume, re-clarify or escalate issues parked in ``ai:waiting-on-dependency``.

Stuck-states P8b (Refs #8291); delivers Phase 4b of
``docs/plans/confine-human-steps-to-activation-plan.md`` as widened by the
stuck-states plan's P8 step 2. The ``orchestrate_poll.yml`` step
"Resume dependency waits" runs it on every poller tick, before the
tracking-issue gate, so standalone issues resume even when no orchestrator
project is open::

  python3 -I -B scripts/dependency_wait_resume.py scan --repo <owner/repo>

Batching contract (§14):

- **Input.** ``--repo`` plus the env switches ``DEPENDENCY_WAIT_RESUME_ENABLED``
  (default ``true``; only ``false``/``0``/``no``/``off`` disable it) and
  ``DEPENDENCY_WAIT_ESCALATE_DAYS`` (default ``7``; outside 1-9999 uses ``7``).
  Both defaults live here because the helper is staged from a git ref and may
  run without the workflow's env rows (§8).
- **Call 1.** One GraphQL query returns ``viewer.login`` (the trusted
  pipeline identity), the open ``ai:waiting-on-dependency`` issues (50 per page,
  at most 4 more pages) and the 50 most recently updated open ``ai:blocked``
  issues (first page only, used for one-time ``Depends on: #N`` seeding), each
  with its last 30 comments. With nothing waiting and nothing to seed the scan
  ends after this single call.
- **Call 2.** One aliased GraphQL query reads every distinct dependency target
  (``issueOrPullRequest``) for the tick. Release targets then make one REST
  ``compare/<sha>...stable`` per distinct merge SHA, cached for the tick.
  A pull request node also carries ``mergedAt``, ``baseRefName``,
  ``baseRef { name }`` and ``baseRepository { defaultBranchRef { name } }``
  (#11010). A ``pr`` wait whose target merged into a branch other than its
  repository's default branch (an orchestrator project branch) resumes only
  once that code is on the default branch, where planning reads. That needs
  one REST read per distinct merged project-branch target per tick, cached:
  ``compare/<default>...<mergeCommit>`` (``identical`` / ``behind``) while
  the base branch exists, or ``pulls?state=closed&head=<owner>:<base>&base=<default>``
  (a landing PR merged at or after the target) once the branch is deleted,
  because the orchestrator squash-merges and deletes the project branch, so
  the sub-PR's merge commit never becomes reachable. §14 audit: call 2 is the
  only read of the target and GraphQL cannot answer commit reachability or
  list a deleted branch's landing PR, so no existing call can carry this.
  Until then the item logs ``outcome=waiting detail=base_not_default`` and
  ages into the usual escalation; a missing base or default branch name, or
  an unreadable compare or pulls list, is ``read_failed``. A name present but
  unsafe for a REST path makes no REST call and never resumes on its own: it
  logs ``outcome=waiting detail=base_name_unsafe`` and ages into escalation.
- **Conditional reads.** One paginated REST comments read (at most 10 pages)
  only when a write is due and the 30-comment window is incomplete, and one
  paginated ``issues/<n>/events`` read only when clearing this wait's own
  ``ai:needs-human`` latch or when a blocked issue's newest trusted comment is
  its seed marker (to tell a half-applied seed from a deliberate move back).
  A deliberate move back gets one ``AI_DEPENDENCY_WAIT_SEED_DECLINED_V1``
  note, so that read happens at most once per issue.
- **Writes.** At most one idempotent ``/answer`` or ``/reclarify`` comment per
  resolved dependent (deduplicated by ``AI_DEPENDENCY_WAIT_RESUMED_V1``), and
  one comment plus one label change per escalation, seed or switch-off move.
- **Park (stuck-states P8a-2).** ``parse-waiting`` reads one agent output
  file and makes no API call. ``park`` (clarify and plan, after a validated
  ``WAITING:`` line) makes one aliased GraphQL target read, at most one REST
  read (a ``compare`` for a merged release PR or, #11010, for a ``pr`` target
  merged into a live non-default branch; or one closed-pulls listing for a
  ``pr`` target merged into a deleted non-default branch), one marker comment
  and one label write. Both print exactly one JSON line on stdout, log one
  ``DEPENDENCY_WAIT_PARK op=parse|park issue=<n> target=<t> phase=<p> outcome=<o>``
  line on stderr and always exit 0; ``{"status":"error"}`` on any failure.
- **Requeue resolved (#11079).** ``requeue-resolved`` runs in clarify and
  plan only after ``park`` returned ``already_resolved``: the dependency is
  already done, so the item goes on instead of to ``ai:blocked``. It makes
  one aliased GraphQL target read (plus at most one REST ``compare`` for a
  release target, or the #11010 default-branch read for a ``pr`` target
  merged into a project branch), one GraphQL viewer-and-issue read, at most
  one paginated comments read, at most 3 stage-label removals, one
  ``ai:blocked`` add for ``/answer`` only, one comment and one wait-label
  removal (HTTP 404 tolerated) through ``resume()``; after a timed-out comment
  POST only, one more GraphQL issue read (plus at most one paginated comments
  read) checks whether the marker landed. §14 audit: ``park``
  reads no issue comments or labels and the poller's cache is not available
  inside clarify or plan, so no existing call can carry this. A trusted
  ``AI_DEPENDENCY_WAIT_ALREADY_RESOLVED_V1`` marker bounds it to one requeue
  per (issue, phase, target) and ``ALREADY_RESOLVED_REQUEUE_MAX_PER_PHASE``
  per (issue, phase); past that it answers ``repeat`` and the workflow keeps
  today's ``ai:blocked`` path. A clarify-phase target closed without merging
  answers ``unsupported`` (a ``/reclarify`` would cancel the running clarify
  job). It prints one JSON line, logs one
  ``DEPENDENCY_WAIT_ALREADY_RESOLVED issue=<n> phase=<p> target=<t> outcome=<o>``
  line on stderr and always exits 0.
- **Heal fix waits (#10835).** A release wait that carries ``fix_sha`` (no
  ``number``) waits for the consumer's own wrapper pin, not for ``stable``.
  The scan makes one REST contents read of ``.github/workflows/ai-<phase>.yml``
  per phase per tick, only when such a wait is pending (no node is added to
  call 2), and one REST ``compare/<fix>...<pin>`` per distinct ``(fix, pin)``
  per tick. ``park-release-fix`` (the heal intake's ``already-fixed`` arm)
  first reads the consumer's own ``DEPENDENCY_WAIT_RESUME_ENABLED`` Actions
  variable (one REST call; the intake's environment is not the consumer's,
  HTTP 404 means on, any other error parks nothing), then makes one GraphQL
  read (viewer plus the issue), at most one paginated comments read, one
  ``issues/<n>/events`` read only when ``ai:needs-human`` is set or a
  half-applied park is repaired, one contents read, one compare, then one
  marker comment, one label add, the removal of the phase's stage labels and
  at most one ``ai:needs-human`` removal. It prints one JSON line, logs one
  ``DEPENDENCY_WAIT_PARK op=park ... target=release:<fix>`` line on stderr and
  always exits 0; an unreadable pin or compare writes nothing. Before a fix
  wait resumes, the scan holds it (``outcome=held``) while a human latch is
  set or, for implement, a plan comment is newer than the last trusted
  ``/approved``. An implement fix wait whose item went back to clarification
  (a comment after the park marker that opens with ``/reclarify`` from the
  pipeline login or an OWNER/MEMBER/COLLABORATOR, or ``ai:clarification`` on
  the live labels; issue #11007) is retired before the pin reads: one label
  removal of ``ai:waiting-on-dependency`` (plus this wait's own escalation
  latch), logged ``outcome=retired detail=reclarify|clarification``; a failed
  removal logs ``outcome=held`` with the same detail. No ``/approved`` is
  posted in that state.
- **Unreachable-findings follow-ups (#11514).** Call 1 also reads each
  issue's ``author { login }`` and call 2 each pull request's ``headRefName
  isCrossRepository number``; no new read. A pending ``pr`` wait whose issue
  body the pipeline login wrote with ``<!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr=N -->``,
  that waits on that same open, same-repository PR N and holds at least one
  finding that keeps the PR blocked (a security or must-fix bullet outside
  code fences in the body or a trusted comment, or a trusted route marker)
  is routed once to the PR's head branch instead of waiting for the merge:
  +1 REST ``PATCH issues/<n>`` per newly routed follow-up (only when the body
  lacks the ``AI_REVIEW_UNREACHABLE_ROUTE`` marker) that puts a
  ``- **Target branch:** `<head>``` line at the top of the body, then the
  usual ``/answer`` resume (label swap, one comment carrying the standard
  resume marker plus ``AI_REVIEW_UNREACHABLE_ROUTED_V1``). A trusted routed
  marker already on the issue stops any second route (``detail=already_routed``).
  A body that already names a different integration or target branch fails
  closed (``detail=branch_line_conflict``). Each such follow-up logs one
  ``REVIEW_UNREACHABLE_ROUTE pr=<n> issue=<n> route=<pr_branch|after_merge> blocking=<k>``
  line.
- **Output.** One ``DEPENDENCY_WAIT_RESUME issue=<n> target=<t> outcome=<o>``
  line per issue acted on, plus one ``DEPENDENCY_WAIT_RESUME op=scan ...``
  summary line.
- **Fail-open.** Every failure leaves the issue for the next tick and the
  process always exits 0. A missing or unreadable target is never treated as
  satisfied.

Trust: every marker (wait, resume, disabled, latch) counts only when the
comment author equals ``viewer.login`` of the token used for call 1.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import os
import re
import subprocess
import sys
import urllib.parse
from typing import Any, Callable

WAIT_LABEL = "ai:waiting-on-dependency"
BLOCKED_LABEL = "ai:blocked"
NEEDS_HUMAN_LABEL = "ai:needs-human"
# Human-latch labels that stop dependency-wait seeding (stuck-states P8d).
# The set is workflow_failure_heal.HUMAN_NEEDED_LABELS plus every
# orchestrate_lib.STALL_RECOVERY_LATCH_LABELS entry, which today adds
# ai:workflow-heal-escalated (#9248, Refs #9432). That heal escalation label
# stays out of HUMAN_NEEDED_LABELS on purpose: that set starts heal reports
# (it drives the heal-intake ``if:`` predicates).
# Copied, not imported: the helper runs as ``python3 -I`` without sibling
# imports. A parity test keeps them aligned.
SEED_HUMAN_LATCH_LABELS: frozenset[str] = frozenset((
	NEEDS_HUMAN_LABEL,
	"ai:check-triage-escalated",
	"ai:destructive-blocked",
	"ai:scope-blocked",
	"ai:harness-broken",
	"ai:resolver-escalated",
	"ai:security-pass-failed",
	"ai:workflow-heal-escalated",
))
MERGED_LABEL = "ai:merged"
# A pipeline issue is closed by its PR's merge a few minutes before the
# post-merge step adds ai:merged (#10924: closed 03:23:59, labelled 03:30:41,
# resumed as "closed without merging" at 03:24:07). A target closed as
# completed without ai:merged keeps waiting this long before it counts as
# closed without merging.
MERGED_LABEL_SETTLE_MINUTES = 60
SECURITY_LABEL = "ai:security"
ORCHESTRATOR_MANAGED_LABEL = "ai:orchestrator-managed"
UPSTREAM_REPO = "shubhodeep1/coding-workflows"
UPSTREAM_RELEASE_REF = "stable"

WAIT_MARKER_TOKEN = "AI_DEPENDENCY_WAIT_V1"
WAIT_MARKER_RE = re.compile(r"<!--\s*AI_DEPENDENCY_WAIT_V1\s+(\{[^<>]{1,1000}\})\s*-->")
RESUME_MARKER = "AI_DEPENDENCY_WAIT_RESUMED_V1"
RESUME_MARKER_RE = re.compile(
	r"<!--\s*AI_DEPENDENCY_WAIT_RESUMED_V1 issue=([0-9]{1,10}) target=(\S{1,200}) since=(\S{1,64}) outcome=(answer|reclarify|approved)\s*-->"
)
DISABLED_MARKER = "AI_DEPENDENCY_WAIT_DISABLED_V1"
SEED_DECLINED_MARKER = "AI_DEPENDENCY_WAIT_SEED_DECLINED_V1"
DISABLED_MARKER_RE = re.compile(r"<!--\s*AI_DEPENDENCY_WAIT_DISABLED_V1 issue=([0-9]{1,10})\s*-->")
LATCH_MARKER_PREFIX = "<!-- ai:needs-human-latch "
LATCH_MARKER_RE = re.compile(r"<!-- ai:needs-human-latch reason=dependency_wait target=(\S{1,200}) since=(\S{1,64}) -->")
SECURITY_FINDING_MARKER = "<!-- ai:security-finding:"
# Issue #11079: a WAITING: target already resolved at park time is requeued
# once per (issue, phase, target) through resume(); the marker rides in the
# same comment as the resume command and counts only from the pipeline login.
ALREADY_RESOLVED_MARKER = "AI_DEPENDENCY_WAIT_ALREADY_RESOLVED_V1"
ALREADY_RESOLVED_MARKER_RE = re.compile(
	r"<!--\s*AI_DEPENDENCY_WAIT_ALREADY_RESOLVED_V1 issue=([0-9]{1,10}) phase=(clarify|plan) target=(\S{1,200})\s*-->"
)
ALREADY_RESOLVED_LOG_PREFIX = "DEPENDENCY_WAIT_ALREADY_RESOLVED"
# Bounds an agent that names a different resolved target on every run.
ALREADY_RESOLVED_REQUEUE_MAX_PER_PHASE = 3
# The stage labels the workflows' `parked` branch removes, without ai:blocked
# (resume() adds ai:blocked for /answer itself).
REQUEUE_STRIP_LABELS = ("ai:clarification", "ai:planning", "ai:awaiting-approval")
# Issue #11514: review-unreachable follow-ups (scripts/review_apply_fixes.sh,
# review_unreachable_followup_sync) that keep their own PR blocked.
UNREACHABLE_FOLLOWUP_MARKER_RE = re.compile(r"<!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr=([1-9][0-9]{0,9}) -->")
UNREACHABLE_ROUTE_MARKER = "AI_REVIEW_UNREACHABLE_ROUTE"
UNREACHABLE_ROUTE_MARKER_RE = re.compile(r"<!-- AI_REVIEW_UNREACHABLE_ROUTE pr=([1-9][0-9]{0,9}) route=pr_branch blocking=([0-9]{1,6}) -->")
UNREACHABLE_ROUTED_MARKER = "AI_REVIEW_UNREACHABLE_ROUTED_V1"
UNREACHABLE_ROUTED_MARKER_RE = re.compile(r"<!-- AI_REVIEW_UNREACHABLE_ROUTED_V1 issue=([0-9]{1,10}) pr=([0-9]{1,10}) -->")
UNREACHABLE_BLOCKING_LINE_RE = re.compile(r"^- (?:Security finding: it still keeps the PR blocked|Must-fix:)")
UNREACHABLE_ROUTE_LOG_PREFIX = "REVIEW_UNREACHABLE_ROUTE"
# Copies of orchestrate_lib.INTEGRATION_BRANCH_LINE_RE / TARGET_BRANCH_LINE_RE
# (not imported: ``python3 -I``); a test keeps the patterns equal.
INTEGRATION_BRANCH_LINE_RE = re.compile(
	r"^\s*(?:-\s*)?(?:\*\*Integration branch:\*\*|Integration branch:)\s*`?\s*([^`\n]+?)\s*`?\s*$",
	re.MULTILINE,
)
TARGET_BRANCH_LINE_RE = re.compile(
	r"^\s*(?:-\s*)?(?:\*\*Target branch:\*\*|Target branch:)\s*(?:`\s*([^`\n]+?)\s*`(?:\s.*)?|([^`\s]+))\s*$",
	re.MULTILINE,
)
GENERIC_DEPENDS_RE = re.compile(r"(?mi)^\s*-?\s*Depends\s+on\s*:\s*#([1-9][0-9]{0,9})\s*$")
GENERIC_DEPENDS_LINE_RE = re.compile(r"(?mi)^\s*-?\s*Depends\s+on\s*:")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
# Branch names that may go into a REST path or query (#11010); see _valid_branch.
# ``+`` is legal in Git branch names and both REST helpers URL-encode it.
BRANCH_REF_RE = re.compile(r"^[A-Za-z0-9._/+-]{1,200}$")
LANDING_PULLS_PAGE_SIZE = 20
WAIT_KINDS = ("pr", "release", "issue")
COMMENT_WINDOW = 30
PAGE_SIZE = 50
MAX_EXTRA_WAITING_PAGES = 4
MAX_COMMENT_PAGES = 10
MAX_EVENT_PAGES = 10
DEFAULT_ESCALATE_DAYS = 7
LOG_PREFIX = "DEPENDENCY_WAIT_RESUME"
PARK_LOG_PREFIX = "DEPENDENCY_WAIT_PARK"
PARK_PHASES = ("clarify", "plan")
WAITING_LINE_RE = re.compile(r"^\s*WAITING:\s*(.*\S)\s*$", re.IGNORECASE)
WAITING_FENCE_RE = re.compile(r"^\s*(?:```|~~~)")
_WAITING_REPO = r"([A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100})"
_WAITING_NUMBER = r"([1-9][0-9]{0,9})"
WAITING_PR_RE = re.compile(r"^pr=" + _WAITING_REPO + "#" + _WAITING_NUMBER + r"$", re.IGNORECASE)
WAITING_ISSUE_RE = re.compile(r"^issue=" + _WAITING_REPO + "#" + _WAITING_NUMBER + r"$", re.IGNORECASE)
WAITING_RELEASE_RE = re.compile(
	r"^release=" + _WAITING_REPO + r"@([A-Za-z0-9_.-]{1,100})\s+contains=" + _WAITING_REPO + "#" + _WAITING_NUMBER + r"$",
	re.IGNORECASE,
)
WAITING_LINE_LIMIT = 300
WAITING_OUTPUT_LIMIT = 4 * 1024 * 1024
RUN_URL_RE = re.compile(r"^https://\S{1,300}$")

# Heal fix waits (#10835): the heal intake parks a consumer item whose failure
# is already fixed on ``stable`` until the consumer's own wrapper pin contains
# the fix commit. The marker carries ``fix_sha`` and ``phase`` and no
# ``number``, so helpers older than this change log ``invalid_marker`` and
# never resume it early with the wrong command.
HEAL_PARK_SOURCE = "heal_already_fixed"
HEAL_PARK_PHASES = ("plan", "implement")
# phase -> (consumer wrapper file, upstream reusable workflow it calls)
PHASE_WRAPPER: dict[str, tuple[str, str]] = {
	"plan": ("ai-plan.yml", "plan.yml"),
	"implement": ("ai-implement.yml", "implement.yml"),
}
# Live stage labels -> phase group a heal fix wait resumes.
HEAL_PARK_PHASE_LABELS: dict[str, tuple[str, ...]] = {
	"implement": ("ai:awaiting-approval", "ai:implementing", "ai:implementation-failed"),
	"plan": ("ai:planning", "ai:plan-failed"),
}
AWAITING_APPROVAL_LABEL = "ai:awaiting-approval"
IMPLEMENTING_LABEL = "ai:implementing"
IMPLEMENTATION_FAILED_LABEL = "ai:implementation-failed"
WRAPPER_FILE_LIMIT = 256 * 1024
WRAPPER_PIN_RES: dict[str, re.Pattern[str]] = {
	phase: re.compile(
		r"^\s*uses:\s*" + re.escape(UPSTREAM_REPO) + r"/\.github/workflows/" + re.escape(reusable)
		+ r"@([0-9a-f]{40}|" + re.escape(UPSTREAM_RELEASE_REF) + r")\s*(?:#.*)?$"
	)
	for phase, (_wrapper, reusable) in PHASE_WRAPPER.items()
}
# Comment orchestrate_poll_process.sh posts when standalone stall recovery
# runs out and adds ai:needs-human; the park clears only that latch.
STALL_EXHAUSTED_TEXT = "Stall recovery exhausted: escalated for the unblock judge"
STALL_EXHAUSTED_PHASE_RE = re.compile(r"in '(ai:[a-z-]{1,40})' phase")
STALL_LATCH_WINDOW_SECONDS = 600
# Run column of the "Recent failure fingerprints" table in that comment; the
# park clears the latch only when it lists a run the heal diagnosed.
STALL_EXHAUSTED_RUN_RE = re.compile(r"^\|\s*`[a-z][a-z0-9-]{0,31}`\s*\|\s*`[0-9a-f]{12}`\s*\|\s*([1-9][0-9]{0,19})\s*\|\s*$", re.MULTILINE)
# First line of the comment the repeated-failure breaker posts when it adds
# ai:needs-human (orchestrate_poll_process.sh _failure_fingerprint_breaker_apply);
# the park clears that latch on the same terms as the exhaustion latch.
STALL_BREAKER_MARKER_RE = re.compile(
	r"<!--\s*AI_FAILURE_FINGERPRINT_BREAKER_V1 phase=([a-z][a-z0-9-]{0,31}) fp=\S{1,80} runs=([0-9,]{1,500})\s*-->"
)
# First line of every heal fix-wait comment. A fix-wait marker counts only in a
# comment that starts with it, so a marker quoted inside another pipeline
# comment (the heal outcome comment embeds the model's diagnosis) never does.
FIX_WAIT_HEADING = "Waiting on release: fix `"
# plan.yml rolls a failed plan back from ai:planning to ai:clarification before
# the heal report, so a verified plan failure may carry only that label.
PLAN_ROLLBACK_LABEL = "ai:clarification"
# The labels a park takes off (the wait label replaces them); resume and
# switch-off put the phase's resume label back.
HEAL_PARK_STRIP_LABELS: dict[str, tuple[str, ...]] = {
	"implement": ("ai:awaiting-approval", "ai:implementing", "ai:implementation-failed"),
	"plan": ("ai:planning", "ai:plan-failed", PLAN_ROLLBACK_LABEL),
}
# implement.yml runs the newest plan comment before the triggering /approved.
PLAN_COMMENT_RE = re.compile(r"(?im)^\s*implementation\s+plan\b")
# An approval is a comment that opens with /approved (used with .match): every
# plan comment ends with a "To proceed reply: /approved" footer line, which is
# an instruction, not an approval. Same gate as implement.yml's trigger
# (startsWith(body, '/approved'): no leading whitespace, and GitHub's
# startsWith ignores letter case).
APPROVED_COMMAND_RE = re.compile(r"/approved\b", re.IGNORECASE)
# Issue #11007: a /reclarify that opens the comment (used with .match, like the
# wrappers' startsWith) sends a parked implement item back to clarification.
RECLARIFY_COMMAND_RE = re.compile(r"/reclarify\b", re.IGNORECASE)
# The consumer wrapper (workflow-templates/ai-implement.yml) rejects a
# collaborator's /approved carrying this marker when AI_PIPELINE_APPROVER_LOGIN
# is set. The helper cannot read that consumer variable, so such a comment
# counts as an approval only from the pipeline login or an OWNER (fail closed:
# an uncounted approval holds the wait, it never approves a plan).
AUTO_APPROVAL_BODY_MARKER = "[auto-approved-by-plan]"
TRUSTED_ASSOCIATIONS = frozenset(("OWNER", "MEMBER", "COLLABORATOR"))
# implement.yml ("Extract approved plan") selects a plan only from these bot
# logins (REST ``[bot]`` form and GraphQL form) with a Bot account type, or an
# OWNER/MEMBER/COLLABORATOR.
PLAN_AUTHOR_BOT_LOGINS = frozenset(("github-actions[bot]", "codex-bot[bot]", "github-actions", "codex-bot"))
CONSUMER_SWITCH_VARIABLE = "DEPENDENCY_WAIT_RESUME_ENABLED"
PARK_ISSUE_QUERY_TEMPLATE = (
	"query($owner: String!, $name: String!) { viewer { login } "
	"repository(owner: $owner, name: $name) { issueOrPullRequest(number: %d) { __typename "
	"... on Issue { state %s } } } }"
)
# Issue #11319: park reads the issue's own body and author with the query
# above, to refuse a wait on the pull request a security-audit follow-up
# audits (the two would wait on each other).
PARK_AUDIT_ISSUE_FIELDS = "body author { login }"
# Copied from orchestrate_lib._PLAN_SECURITY_PR_LINE_RE: this helper runs under
# ``python3 -I`` and cannot import it. security_audit.sh writes the line as
# ``- Pull request: #<N>`` in the consolidated follow-up body. Per-finding
# (non-consolidated) follow-up bodies carry no such line, so this guard does not
# cover them. Only the script-written header above the ``## Findings`` heading
# is read: the text after it is model-written finding prose.
AUDITED_PR_LINE_RE = re.compile(r"^\s*-\s*Pull request:\s*#([0-9]+)\s*$", re.MULTILINE)
AUDITED_PR_FINDINGS_HEADING_RE = re.compile(r"^## Findings\s*$", re.MULTILINE)
AUDITED_PR_MAX = 9_999_999_999

_ISSUE_FIELDS = (
	"number body author { login } labels(first: 50) { nodes { name } } "
	"comments(last: %d) { totalCount nodes { author { login __typename } authorAssociation body createdAt } }" % COMMENT_WINDOW
)
CANDIDATES_QUERY = (
	"query($owner: String!, $name: String!) { viewer { login } "
	"repository(owner: $owner, name: $name) { "
	'waiting: issues(labels: ["%s"], states: OPEN, first: %d) { pageInfo { hasNextPage endCursor } nodes { %s } } '
	'blocked: issues(labels: ["%s"], states: OPEN, first: %d, orderBy: {field: UPDATED_AT, direction: DESC}) { nodes { %s } } '
	"} }"
) % (WAIT_LABEL, PAGE_SIZE, _ISSUE_FIELDS, BLOCKED_LABEL, PAGE_SIZE, _ISSUE_FIELDS)
WAITING_PAGE_QUERY = (
	"query($owner: String!, $name: String!, $cursor: String!) { "
	"repository(owner: $owner, name: $name) { "
	'waiting: issues(labels: ["%s"], states: OPEN, first: %d, after: $cursor) { pageInfo { hasNextPage endCursor } nodes { %s } } '
	"} }"
) % (WAIT_LABEL, PAGE_SIZE, _ISSUE_FIELDS)
_TARGET_FIELDS = (
	"__typename ... on PullRequest { number state merged mergedAt mergeCommit { oid } headRefName isCrossRepository "
	"baseRefName baseRef { name } baseRepository { defaultBranchRef { name } } } "
	"... on Issue { state stateReason closedAt labels(first: 50) { nodes { name } } }"
)


def _resume_enabled() -> bool:
	"""DEPENDENCY_WAIT_RESUME_ENABLED, default on; only an explicit off value disables it.

	Copied from ``security_dependency._dependency_wait_resume_enabled`` (not
	imported: ``python3 -I`` keeps the script directory off ``sys.path``). A
	parity test pins the two together.
	"""
	value = os.environ.get("DEPENDENCY_WAIT_RESUME_ENABLED", "true").strip().lower()
	return value not in ("false", "0", "no", "off")


def _escalate_days() -> int:
	raw = os.environ.get("DEPENDENCY_WAIT_ESCALATE_DAYS", str(DEFAULT_ESCALATE_DAYS)).strip()
	if not re.fullmatch(r"[0-9]{1,4}", raw):
		return DEFAULT_ESCALATE_DAYS
	value = int(raw)
	return value if 1 <= value <= 9999 else DEFAULT_ESCALATE_DAYS


def _now() -> dt.datetime:
	return dt.datetime.now(dt.timezone.utc)


def _iso(moment: dt.datetime) -> str:
	return moment.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_ts(value: Any) -> dt.datetime | None:
	if not isinstance(value, str) or not value or len(value) > 64:
		return None
	try:
		parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
	except ValueError:
		return None
	if parsed.tzinfo is None:
		return None
	return parsed.astimezone(dt.timezone.utc)


def _token(value: Any, limit: int = 200) -> str:
	text = re.sub(r"[^A-Za-z0-9_.:/#@=-]", "_", str(value))
	return text[:limit] or "-"


def _log(issue: Any, target: str, outcome: str, detail: str = "") -> None:
	line = f"{LOG_PREFIX} issue={_token(issue, 12)} target={_token(target)} outcome={outcome}"
	if detail:
		line += f" detail={_token(detail, 80)}"
	print(line, flush=True)


# ---------------------------------------------------------------------------
# GitHub access (one class so tests can swap it for a fake)
# ---------------------------------------------------------------------------


class GitHub:
	def __init__(self, repository: str):
		self.repository = repository
		self.calls = 0
		# True when the last call timed out: a write may still have landed.
		self.last_timed_out = False
		# #11079: set by resume() right before its comment POST, so a caller can
		# tell a timed-out POST from an earlier label-write timeout.
		self.resume_comment_attempted = False

	def _run(self, arguments: list[str]) -> subprocess.CompletedProcess[str]:
		self.calls += 1
		self.last_timed_out = False
		try:
			return subprocess.run(["gh", *arguments], capture_output=True, text=True, check=False, timeout=120)
		except subprocess.TimeoutExpired:
			# A slow read is an unreadable result for this target, not a failed tick.
			self.last_timed_out = True
			return subprocess.CompletedProcess(["gh", *arguments], 124, "", "timeout")

	def _json(self, arguments: list[str]) -> Any | None:
		result = self._run(arguments)
		if result.returncode != 0:
			return None
		try:
			return json.loads(result.stdout)
		except json.JSONDecodeError:
			return None

	def graphql(self, query: str, variables: dict[str, str]) -> dict[str, Any] | None:
		"""Raw GraphQL response (``data`` plus any ``errors``), or None when the call failed.

		``gh api graphql`` exits non-zero on a partial ``errors[]`` response but
		still prints the body, so the body is parsed regardless of the exit code.
		"""
		arguments = ["api", "graphql", "-f", f"query={query}"]
		for key, value in variables.items():
			arguments.extend(["-f", f"{key}={value}"])
		result = self._run(arguments)
		try:
			data = json.loads(result.stdout or "")
		except json.JSONDecodeError:
			return None
		if not isinstance(data, dict):
			return None
		if result.returncode != 0 and not data.get("errors"):
			return None
		return data

	def comments(self, number: int) -> list[dict[str, Any]] | None:
		pages = self._json(["api", "--paginate", "--slurp", f"repos/{self.repository}/issues/{number}/comments?per_page=100"])
		if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages) or len(pages) > MAX_COMMENT_PAGES:
			return None
		return [comment for page in pages for comment in page if isinstance(comment, dict)]

	def comment(self, number: int, body: str) -> bool:
		return self._run(["api", f"repos/{self.repository}/issues/{number}/comments", "-f", f"body={body}"]).returncode == 0

	def add_labels(self, number: int, labels: list[str]) -> bool:
		arguments = ["api", "-X", "POST", f"repos/{self.repository}/issues/{number}/labels"]
		for label in labels:
			arguments.extend(["-f", f"labels[]={label}"])
		return self._run(arguments).returncode == 0

	def remove_label(self, number: int, label: str) -> bool:
		# HTTP 404 means the label is already gone: the goal is met.
		result = self._run(["api", "-X", "DELETE", f"repos/{self.repository}/issues/{number}/labels/{label}"])
		return result.returncode == 0 or "HTTP 404" in (result.stderr or "") + (result.stdout or "")

	def compare(self, sha: str) -> dict[str, Any] | None:
		data = self._json(["api", f"repos/{UPSTREAM_REPO}/compare/{sha}...{UPSTREAM_RELEASE_REF}"])
		return data if isinstance(data, dict) else None

	def compare_refs(self, base: str, head: str) -> dict[str, Any] | None:
		"""``compare/<base>...<head>`` in the upstream repo; both are validated by the caller."""
		data = self._json(["api", f"repos/{UPSTREAM_REPO}/compare/{base}...{head}"])
		return data if isinstance(data, dict) else None

	def compare_repo_refs(self, repo: str, base: str, head: str) -> dict[str, Any] | None:
		"""``compare/<base>...<head>`` in ``repo`` (#11010); the caller validates repo, base and head."""
		data = self._json(["api", f"repos/{repo}/compare/{urllib.parse.quote(base, safe='/')}...{head}"])
		return data if isinstance(data, dict) else None

	def merged_pulls_from_head(self, repo: str, owner: str, branch: str, base: str) -> list[dict[str, Any]] | None:
		"""Closed PRs from ``<owner>:<branch>`` into ``base`` in ``repo`` as ``{merged_at}`` rows (#11010), or None."""
		head = urllib.parse.quote(f"{owner}:{branch}", safe="")
		data = self._json([
			"api",
			f"repos/{repo}/pulls?state=closed&head={head}&base={urllib.parse.quote(base, safe='')}&per_page={LANDING_PULLS_PAGE_SIZE}",
		])
		if not isinstance(data, list):
			return None
		return [{"merged_at": row.get("merged_at")} for row in data if isinstance(row, dict)]

	def wrapper_file(self, path: str) -> str | None:
		"""Raw text of ``.github/workflows/<path>`` on the default branch, or None."""
		if path not in {wrapper for wrapper, _reusable in PHASE_WRAPPER.values()}:
			return None
		result = self._run(["api", "-H", "Accept: application/vnd.github.raw", f"repos/{self.repository}/contents/.github/workflows/{path}"])
		if result.returncode != 0 or not isinstance(result.stdout, str) or len(result.stdout) > WRAPPER_FILE_LIMIT:
			return None
		return result.stdout

	def repo_variable(self, name: str) -> tuple[str, str]:
		"""("set", value) | ("unset", "") on HTTP 404 | ("error", "") for this repository's Actions variable."""
		if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,99}", name):
			return "error", ""
		result = self._run(["api", f"repos/{self.repository}/actions/variables/{name}"])
		if result.returncode != 0:
			return ("unset", "") if "HTTP 404" in (result.stderr or "") + (result.stdout or "") else ("error", "")
		try:
			data = json.loads(result.stdout or "")
		except json.JSONDecodeError:
			return "error", ""
		value = data.get("value") if isinstance(data, dict) else None
		return ("set", value) if isinstance(value, str) else ("error", "")

	def edit_body(self, number: int, body: str) -> bool:
		"""One REST ``PATCH issues/<n>`` replacing the issue body (#11514)."""
		return self._run(["api", "-X", "PATCH", f"repos/{self.repository}/issues/{number}", "-f", f"body={body}"]).returncode == 0

	def label_events(self, number: int) -> list[dict[str, Any]] | None:
		pages = self._json(["api", "--paginate", "--slurp", f"repos/{self.repository}/issues/{number}/events?per_page=100"])
		if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages) or len(pages) > MAX_EVENT_PAGES:
			return None
		return [event for page in pages for event in page if isinstance(event, dict)]


# ---------------------------------------------------------------------------
# Issue snapshots and marker parsing
# ---------------------------------------------------------------------------


def _normalize_comment(raw: Any) -> dict[str, Any] | None:
	"""Same shape for GraphQL (author.login/createdAt) and REST (user.login/created_at) comments."""
	if not isinstance(raw, dict):
		return None
	author = raw.get("author") if isinstance(raw.get("author"), dict) else raw.get("user")
	login = author.get("login") if isinstance(author, dict) else ""
	# GraphQL author.__typename or REST user.type ("Bot" / "User").
	author_type = (author.get("__typename") or author.get("type") or "") if isinstance(author, dict) else ""
	body = raw.get("body")
	return {
		"author": login if isinstance(login, str) else "",
		"body": body if isinstance(body, str) else "",
		"created_at": raw.get("createdAt") or raw.get("created_at") or "",
		"association": raw.get("authorAssociation") or raw.get("author_association") or "",
		"author_type": author_type if isinstance(author_type, str) else "",
	}


class IssueSnapshot:
	def __init__(self, node: dict[str, Any]):
		self.number = node.get("number") if isinstance(node.get("number"), int) else 0
		self.body = node.get("body") if isinstance(node.get("body"), str) else ""
		author = node.get("author")
		author_login = author.get("login") if isinstance(author, dict) else ""
		self.author = author_login if isinstance(author_login, str) else ""
		labels = ((node.get("labels") or {}).get("nodes")) or []
		self.labels = {label.get("name") for label in labels if isinstance(label, dict) and isinstance(label.get("name"), str)}
		comments = node.get("comments") or {}
		window = [c for c in (_normalize_comment(raw) for raw in (comments.get("nodes") or [])) if c]
		total = comments.get("totalCount")
		self.total_comments = total if isinstance(total, int) else len(window)
		self.comments = window
		self.complete = self.total_comments <= len(window)

	def ensure_full_history(self, gh: Any) -> bool:
		"""Bounded paginated REST read when the 30-comment window is incomplete."""
		if self.complete:
			return True
		history = gh.comments(self.number)
		if history is None:
			return False
		self.comments = [c for c in (_normalize_comment(raw) for raw in history) if c]
		self.complete = True
		return True


def _trusted(comments: list[dict[str, Any]], login: str) -> list[tuple[int, dict[str, Any]]]:
	return [(index, comment) for index, comment in enumerate(comments) if login and comment.get("author") == login]


def _validate_fix_wait(payload: dict[str, Any], now: dt.datetime) -> dict[str, Any] | None:
	"""A heal fix wait (#10835): release kind, 40-hex ``fix_sha``, a parkable phase, no ``number``."""
	fix_sha = payload.get("fix_sha")
	phase = payload.get("phase")
	target_repo = payload.get("repo")
	since = _parse_ts(payload.get("since"))
	pin = payload.get("pin", "")
	if "number" in payload or not isinstance(fix_sha, str) or not SHA_RE.match(fix_sha):
		return None
	if phase not in HEAL_PARK_PHASES:
		return None
	if not isinstance(target_repo, str) or target_repo.lower() != UPSTREAM_REPO:
		return None
	if since is None or since > now:
		return None
	if not isinstance(pin, str) or (pin and pin != UPSTREAM_RELEASE_REF and not SHA_RE.match(pin)):
		return None
	source = payload.get("source")
	if source != HEAL_PARK_SOURCE:
		# Only the heal park writes fix waits; any other source is not one.
		return None
	return {"kind": "release", "repo": target_repo, "number": 0, "fix_sha": fix_sha, "phase": phase, "pin": pin, "since": payload["since"], "since_dt": since, "source": source}


def _is_fix_wait(wait: dict[str, Any] | None) -> bool:
	return isinstance(wait, dict) and bool(wait.get("fix_sha"))


def _validate_wait(payload: Any, repo: str, issue_number: int, now: dt.datetime) -> dict[str, Any] | None:
	if not isinstance(payload, dict):
		return None
	if payload.get("kind") == "release" and "fix_sha" in payload:
		return _validate_fix_wait(payload, now)
	kind = payload.get("kind")
	number = payload.get("number")
	target_repo = payload.get("repo")
	since = _parse_ts(payload.get("since"))
	if kind not in WAIT_KINDS or isinstance(number, bool) or not isinstance(number, int) or number <= 0 or number > 9_999_999_999:
		return None
	if not isinstance(target_repo, str) or not REPO_RE.match(target_repo):
		return None
	if since is None or since > now:
		return None
	target_repo_cmp = target_repo.lower()
	if kind == "pr" and target_repo_cmp not in (repo.lower(), UPSTREAM_REPO):
		return None
	if kind == "release" and target_repo_cmp != UPSTREAM_REPO:
		return None
	if kind == "issue" and (target_repo_cmp != repo.lower() or number == issue_number):
		return None
	return {"kind": kind, "repo": target_repo, "number": number, "since": payload["since"], "since_dt": since, "source": payload.get("source") if isinstance(payload.get("source"), str) else ""}


def newest_trusted_wait(comments: list[dict[str, Any]], login: str, repo: str, issue_number: int, now: dt.datetime) -> tuple[int, dict[str, Any] | None] | None:
	"""Index and validated payload of the newest trusted wait marker.

	Returns None when no trusted marker exists, ``(index, None)`` when the
	newest trusted marker is invalid (an older valid one never stands in).
	"""
	for index, comment in reversed(_trusted(comments, login)):
		if WAIT_MARKER_TOKEN not in comment["body"]:
			continue
		matches = WAIT_MARKER_RE.findall(comment["body"])
		if not matches:
			return index, None
		try:
			payload = json.loads(matches[-1])
		except json.JSONDecodeError:
			return index, None
		if isinstance(payload, dict) and payload.get("kind") == "release" and "fix_sha" in payload \
			and not comment["body"].startswith(FIX_WAIT_HEADING):
			# A fix-wait marker quoted inside another pipeline comment is not a wait.
			continue
		return index, _validate_wait(payload, repo, issue_number, now)
	return None


def target_label(wait: dict[str, Any]) -> str:
	if _is_fix_wait(wait):
		return f"release:{wait['fix_sha']}"
	if wait["kind"] == "release":
		return f"release:{wait['repo']}#{wait['number']}@{UPSTREAM_RELEASE_REF}"
	return f"{wait['kind']}:{wait['repo']}#{wait['number']}"


def already_resumed(comments: list[dict[str, Any]], login: str, issue_number: int, since: str, after_index: int) -> bool:
	for index, comment in _trusted(comments, login):
		if index <= after_index:
			continue
		for match in RESUME_MARKER_RE.finditer(comment["body"]):
			if int(match.group(1)) == issue_number and match.group(3) == since:
				return True
	return False


def _has_trusted_latch(comments: list[dict[str, Any]], login: str, since: str) -> bool:
	for _index, comment in _trusted(comments, login):
		for match in LATCH_MARKER_RE.finditer(comment["body"]):
			if match.group(2) == since:
				return True
	return False


def _newest_trusted_latch_is_ours(comments: list[dict[str, Any]], login: str, since: str) -> bool:
	for _index, comment in reversed(_trusted(comments, login)):
		if LATCH_MARKER_PREFIX not in comment["body"]:
			continue
		matches = list(LATCH_MARKER_RE.finditer(comment["body"]))
		return bool(matches) and matches[-1].group(2) == since
	return False


def _has_trusted_disabled(comments: list[dict[str, Any]], login: str, issue_number: int, after_index: int) -> bool:
	for index, comment in _trusted(comments, login):
		if index <= after_index:
			continue
		for match in DISABLED_MARKER_RE.finditer(comment["body"]):
			if int(match.group(1)) == issue_number:
				return True
	return False


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


def fetch_candidates(gh: Any, repo: str) -> dict[str, Any] | None:
	"""Call 1 (plus at most 4 waiting-page follow-ups). None on any failure."""
	owner, name = repo.split("/", 1)
	data = gh.graphql(CANDIDATES_QUERY, {"owner": owner, "name": name})
	if not isinstance(data, dict) or data.get("errors"):
		return None
	payload = data.get("data") or {}
	viewer = payload.get("viewer") or {}
	repository = payload.get("repository")
	if not isinstance(repository, dict):
		return None
	waiting_conn = repository.get("waiting") or {}
	blocked_conn = repository.get("blocked") or {}
	waiting = [node for node in (waiting_conn.get("nodes") or []) if isinstance(node, dict)]
	blocked = [node for node in (blocked_conn.get("nodes") or []) if isinstance(node, dict)]
	page_info = waiting_conn.get("pageInfo") or {}
	overflow = False
	pages = 0
	while page_info.get("hasNextPage") and isinstance(page_info.get("endCursor"), str):
		if pages >= MAX_EXTRA_WAITING_PAGES:
			overflow = True
			break
		pages += 1
		more = gh.graphql(WAITING_PAGE_QUERY, {"owner": owner, "name": name, "cursor": page_info["endCursor"]})
		if not isinstance(more, dict) or more.get("errors"):
			# The first pages are still usable; the rest waits for the next tick.
			overflow = True
			break
		conn = (((more.get("data") or {}).get("repository")) or {}).get("waiting") or {}
		waiting.extend(node for node in (conn.get("nodes") or []) if isinstance(node, dict))
		page_info = conn.get("pageInfo") or {}
	login = viewer.get("login") if isinstance(viewer.get("login"), str) else ""
	return {"login": login, "waiting": waiting, "blocked": blocked, "overflow": overflow}


def build_targets_query(targets: list[tuple[str, int]]) -> tuple[str, dict[tuple[str, int], tuple[str, str]]]:
	"""One aliased query for every distinct target; repo/number are validated before they are inlined."""
	by_repo: dict[str, list[int]] = {}
	for target_repo, number in targets:
		by_repo.setdefault(target_repo, [])
		if number not in by_repo[target_repo]:
			by_repo[target_repo].append(number)
	lines = ["query {"]
	aliases: dict[tuple[str, int], tuple[str, str]] = {}
	for repo_index, (target_repo, numbers) in enumerate(sorted(by_repo.items())):
		owner, name = target_repo.split("/", 1)
		repo_alias = f"r{repo_index}"
		lines.append(f"  {repo_alias}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{")
		for number in sorted(numbers):
			lines.append(f"    n{number}: issueOrPullRequest(number: {int(number)}) {{ {_TARGET_FIELDS} }}")
			aliases[(target_repo, number)] = (repo_alias, f"n{number}")
		lines.append("  }")
	lines.append("}")
	return "\n".join(lines), aliases


def fetch_targets(gh: Any, targets: list[tuple[str, int]]) -> dict[tuple[str, int], dict[str, Any] | None]:
	"""Call 2. A target that errored or is null maps to None (never satisfied)."""
	if not targets:
		return {}
	query, aliases = build_targets_query(targets)
	data = gh.graphql(query, {})
	result: dict[tuple[str, int], dict[str, Any] | None] = {key: None for key in aliases}
	if not isinstance(data, dict):
		return result
	errored: set[tuple[str, ...]] = set()
	for error in data.get("errors") or []:
		path = error.get("path") if isinstance(error, dict) else None
		if isinstance(path, list):
			errored.add(tuple(str(part) for part in path[:2]))
			errored.add(tuple(str(part) for part in path[:1]))
	payload = data.get("data") or {}
	for key, (repo_alias, node_alias) in aliases.items():
		if (repo_alias,) in errored or (repo_alias, node_alias) in errored:
			continue
		repository = payload.get(repo_alias)
		node = repository.get(node_alias) if isinstance(repository, dict) else None
		result[key] = node if isinstance(node, dict) and node.get("__typename") in ("PullRequest", "Issue") else None
	return result


def release_contains(gh: Any, sha: str, cache: dict[str, bool | None]) -> bool | None:
	"""True when ``stable`` contains ``sha``; None when the compare is unreadable.

	In ``<sha>...stable``, ``ahead`` means ``stable`` has the SHA plus newer
	commits (the confine plan's ``behind`` is reversed; stuck-states P10).
	"""
	if not SHA_RE.match(sha):
		return None
	if sha not in cache:
		data = gh.compare(sha)
		status = data.get("status") if isinstance(data, dict) else None
		cache[sha] = None if status not in ("ahead", "identical", "behind", "diverged") else status in ("ahead", "identical")
	return cache[sha]


def _valid_branch(name: Any) -> bool:
	"""A branch name safe to put into a REST path or query (#11010)."""
	return (
		isinstance(name, str) and bool(BRANCH_REF_RE.match(name)) and ".." not in name
		and not name.startswith(("-", "/")) and not name.endswith(("/", ".lock"))
	)


def _lines_outside_fences(text: str) -> list[str]:
	"""Lines of *text* outside fenced code blocks (``` or ~~~, any length >= 3).

	Split on ``\n`` only, the line starts the review loop's ``neutral()``
	sanitizer sees: ``str.splitlines()`` would also break on ``\u2028``,
	``\x0b``, ``\x85`` and similar, so a forged bullet after one of them
	would count here although ``neutral()`` never disarmed it (#11514).
	"""
	kept: list[str] = []
	fence = ""
	for line in text.split("\n"):
		stripped = line.strip()
		match = re.match(r"^(`{3,}|~{3,})", stripped)
		if fence:
			if match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence) and stripped == match.group(1):
				fence = ""
			continue
		if match:
			fence = match.group(1)
			continue
		kept.append(line)
	return kept


def _branch_lines(body: str) -> set[str]:
	"""Every branch named by an ``Integration branch:`` / ``Target branch:`` line."""
	names = {match.group(1).strip() for match in INTEGRATION_BRANCH_LINE_RE.finditer(body)}
	names.update((match.group(1) or match.group(2) or "").strip() for match in TARGET_BRANCH_LINE_RE.finditer(body))
	return names


def unreachable_followup_route(
	issue: IssueSnapshot, login: str, wait: dict[str, Any], node: dict[str, Any] | None, repo: str,
) -> tuple[str, int, str, str] | None:
	"""(route, blocking, head, detail) for a review-unreachable follow-up, or None (#11514).

	``route`` is ``pr_branch`` only when the pipeline login wrote the body with
	the follow-up marker for PR N, the wait is on that same-repository PR N,
	the PR is open, not from a fork and has a safe head branch name, at least
	one finding keeps the PR blocked, and no other branch line in the body
	names a different branch. Otherwise ``after_merge`` (today's wait).
	"""
	marker = UNREACHABLE_FOLLOWUP_MARKER_RE.search(issue.body)
	if marker is None:
		return None
	pr_number = int(marker.group(1))
	if not login or issue.author != login:
		return "after_merge", 0, "", "untrusted_author"
	blocking = sum(1 for line in _lines_outside_fences(issue.body) if UNREACHABLE_BLOCKING_LINE_RE.match(line))
	for _index, comment in _trusted(issue.comments, login):
		blocking += sum(1 for line in _lines_outside_fences(comment["body"]) if UNREACHABLE_BLOCKING_LINE_RE.match(line))
	for route_marker in UNREACHABLE_ROUTE_MARKER_RE.finditer(issue.body):
		if int(route_marker.group(1)) == pr_number:
			blocking = max(blocking, int(route_marker.group(2)))
	if wait.get("kind") != "pr" or wait.get("repo") != repo or wait.get("number") != pr_number:
		return "after_merge", blocking, "", "wait_target"
	if not isinstance(node, dict) or node.get("__typename") != "PullRequest" or node.get("state") != "OPEN" \
		or node.get("merged") is True or node.get("isCrossRepository") is not False \
		or (node.get("number") is not None and node.get("number") != pr_number):
		return "after_merge", blocking, "", "pr_head"
	head = node.get("headRefName")
	if not _valid_branch(head):
		return "after_merge", blocking, "", "pr_head"
	if blocking <= 0:
		return "after_merge", 0, head, ""
	if _branch_lines(issue.body) - {head}:
		return "after_merge", blocking, head, "branch_line_conflict"
	return "pr_branch", blocking, head, ""


def _already_routed(comments: list[dict[str, Any]], login: str, issue_number: int) -> bool:
	for _index, comment in _trusted(comments, login):
		for match in UNREACHABLE_ROUTED_MARKER_RE.finditer(comment["body"]):
			if int(match.group(1)) == issue_number:
				return True
	return False


def _route_log(pr_number: int, issue_number: int, route: str, blocking: int, detail: str = "") -> None:
	line = f"{UNREACHABLE_ROUTE_LOG_PREFIX} pr={pr_number} issue={issue_number} route={route} blocking={blocking}"
	if detail:
		line += f" detail={_token(detail, 80)}"
	print(line, flush=True)


def _routed_body(body: str, pr_number: int, head: str, blocking: int) -> str:
	"""Route lines first, so the trusted ``Target branch:`` line is the first branch line."""
	return (
		f"This follow-up holds {blocking} finding(s) that keep PR #{pr_number} blocked, so it is fixed on that PR's "
		f"head branch. Do not wait for PR #{pr_number} to merge.\n\n"
		f"- **Target branch:** `{head}`\n"
		f"<!-- {UNREACHABLE_ROUTE_MARKER} pr={pr_number} route=pr_branch blocking={blocking} -->\n\n"
		+ body
	)


def _pr_off_default(wait: dict[str, Any], node: dict[str, Any] | None) -> tuple[str, str] | None:
	"""(base, default) when a ``pr`` target's base branch is not its repository's default branch.

	None when the base is the default branch (or the wait is not a ``pr``
	wait); ``("", "")`` when either name is missing or unsafe. ``decide()``
	treats a missing name as unreadable (``read_failed``) and a name present
	but unsafe as a permanent wait that ages into escalation, with no REST
	call either way. Equal names need no REST call, so they are not held
	to ``_valid_branch`` (an unusual default branch name keeps today's resume).
	"""
	if wait.get("kind") != "pr" or not isinstance(node, dict):
		return None
	base = node.get("baseRefName")
	default = (((node.get("baseRepository") or {}).get("defaultBranchRef")) or {}).get("name") \
		if isinstance(node.get("baseRepository"), dict) else None
	if isinstance(base, str) and base and base == default:
		return None
	if not _valid_branch(base) or not _valid_branch(default):
		return "", ""
	return base, default


def default_branch_contains(gh: Any, repo: str, default: str, oid: Any, cache: dict[tuple[str, str, str], bool | None]) -> bool | None:
	"""True when ``default`` in ``repo`` contains ``oid``; None when unreadable. Cached per tick (#11010).

	In ``<default>...<oid>``, ``behind`` or ``identical`` means the default
	branch already has the commit.
	"""
	if not isinstance(oid, str) or not SHA_RE.match(oid) or not REPO_RE.match(repo) or not _valid_branch(default):
		return None
	key = (repo, default, oid)
	if key not in cache:
		data = gh.compare_repo_refs(repo, default, oid)
		status = data.get("status") if isinstance(data, dict) else None
		cache[key] = None if status not in ("ahead", "identical", "behind", "diverged") else status in ("identical", "behind")
	return cache[key]


def branch_landed(
	gh: Any, repo: str, branch: str, default: str, merged_at: Any,
	cache: dict[tuple[str, str, str], list[dict[str, Any]] | None],
) -> bool | None:
	"""True when a PR from ``branch`` into ``default`` merged at or after ``merged_at`` (#11010).

	For a deleted project branch: the orchestrator squash-merges the branch's
	final PR into the default branch and deletes it. False when no such PR;
	None when the read fails or ``merged_at`` is unreadable. One read per
	``(repo, branch, default)`` per tick.
	"""
	target_merged = _parse_ts(merged_at)
	if target_merged is None or not REPO_RE.match(repo) or not _valid_branch(branch) or not _valid_branch(default):
		return None
	key = (repo, branch, default)
	if key not in cache:
		cache[key] = gh.merged_pulls_from_head(repo, repo.split("/", 1)[0], branch, default)
	rows = cache[key]
	if rows is None:
		return None
	for row in rows:
		landed_at = _parse_ts(row.get("merged_at")) if isinstance(row, dict) else None
		if landed_at is not None and landed_at >= target_merged:
			return True
	return False


def project_branch_on_default(
	gh: Any, wait: dict[str, Any], node: dict[str, Any], base: str, default: str,
	contains_cache: dict[tuple[str, str, str], bool | None],
	landed_cache: dict[tuple[str, str, str], list[dict[str, Any]] | None],
) -> bool | None:
	"""Whether a ``pr`` target merged into ``base`` has reached ``default`` (#11010).

	A live base branch is checked with one compare of its merge commit; a
	deleted one (``baseRef`` null) by its landing PR. A node without the
	``baseRef`` field is unreadable (None).
	"""
	if "baseRef" not in node:
		return None
	if isinstance(node.get("baseRef"), dict):
		oid = (node.get("mergeCommit") or {}).get("oid") if isinstance(node.get("mergeCommit"), dict) else None
		return default_branch_contains(gh, wait["repo"], default, oid, contains_cache)
	return branch_landed(gh, wait["repo"], base, default, node.get("mergedAt"), landed_cache)


def _on_default_callback(gh: Any) -> Callable[[dict[str, Any], dict[str, Any], str, str], bool | None]:
	"""The ``decide(on_default=...)`` callback, with its own per-tick caches."""
	contains_cache: dict[tuple[str, str, str], bool | None] = {}
	landed_cache: dict[tuple[str, str, str], list[dict[str, Any]] | None] = {}

	def on_default(wait: dict[str, Any], node: dict[str, Any], base: str, default: str) -> bool | None:
		return project_branch_on_default(gh, wait, node, base, default, contains_cache, landed_cache)

	return on_default


def _waits_for_default_branch(wait: dict[str, Any], node: dict[str, Any] | None) -> bool:
	"""True for a merged ``pr`` target whose base is a valid non-default branch (log detail, #11010)."""
	if not isinstance(node, dict) or not (node.get("merged") is True or node.get("state") == "MERGED"):
		return False
	off = _pr_off_default(wait, node)
	return off is not None and bool(off[0])


def consumer_wrapper_pin(gh: Any, phase: str, cache: dict[str, str | None]) -> str | None:
	"""The single ref (40-hex SHA or ``stable``) the consumer's ``ai-<phase>.yml`` calls.

	None when the file is unreadable, has no matching ``uses:`` line, or its
	lines disagree. Cached per phase for the tick.
	"""
	if phase not in PHASE_WRAPPER:
		return None
	if phase not in cache:
		text = gh.wrapper_file(PHASE_WRAPPER[phase][0])
		pins: set[str] = set()
		if isinstance(text, str) and len(text) <= WRAPPER_FILE_LIMIT:
			for line in text.splitlines():
				match = WRAPPER_PIN_RES[phase].match(line)
				if match:
					pins.add(match.group(1))
		cache[phase] = next(iter(pins)) if len(pins) == 1 else None
	return cache[phase]


def pin_contains(gh: Any, fix_sha: str, pin: str | None, cache: dict[tuple[str, str], bool | None]) -> bool | None:
	"""True when ``pin`` contains ``fix_sha``; None when unreadable. One compare per ``(fix, pin)`` per tick.

	In ``<fix>...<pin>``, ``ahead`` or ``identical`` means the pin has the fix.
	"""
	if not isinstance(fix_sha, str) or not SHA_RE.match(fix_sha):
		return None
	if not isinstance(pin, str) or (pin != UPSTREAM_RELEASE_REF and not SHA_RE.match(pin)):
		return None
	key = (fix_sha, pin)
	if key not in cache:
		data = gh.compare(fix_sha) if pin == UPSTREAM_RELEASE_REF else gh.compare_refs(fix_sha, pin)
		status = data.get("status") if isinstance(data, dict) else None
		cache[key] = None if status not in ("ahead", "identical", "behind", "diverged") else status in ("ahead", "identical")
	return cache[key]


def decide_fix(wait: dict[str, Any], contained: bool | None, now: dt.datetime, days: int, pin_readable: bool = True) -> str:
	"""resume_approved | resume_answer | waiting | escalate | read_failed for a heal fix wait.

	An unreadable pin still ages toward escalation, so a wrapper that is gone
	for good cannot strand the item silently. An unreadable compare with a
	readable pin is a transient read failure, as in ``decide()``: it never
	escalates, because the pin may already contain the fix.
	"""
	overdue = now - wait["since_dt"] > dt.timedelta(days=days)
	if contained is True:
		return "resume_approved" if wait.get("phase") == "implement" else "resume_answer"
	if contained is False:
		return "escalate" if overdue else "waiting"
	return "escalate" if overdue and not pin_readable else "read_failed"


def _plan_superseded(comments: list[dict[str, Any]], login: str) -> bool:
	"""True when a plan comment is newer than the newest trusted ``/approved``.

	implement.yml runs the newest plan before the triggering ``/approved``, so
	an automatic ``/approved`` after a re-plan would approve a plan nobody
	approved. A plan counts only when implement.yml would select it (the
	pipeline login, its bots, or an OWNER/MEMBER/COLLABORATOR), so an
	outsider's plan-like text cannot hold the wait or escalate it; approvals
	count only from the pipeline login or an OWNER/MEMBER/COLLABORATOR.
	"""
	last_plan = -1
	last_approved = -1
	for index, comment in enumerate(comments):
		body = comment.get("body") or ""
		if PLAN_COMMENT_RE.search(body):
			# A plan comment never approves itself (its footer names /approved).
			# A User account named like a bot is not the bot (implement.yml checks user.type).
			if (login and comment.get("author") == login) \
				or (comment.get("author") in PLAN_AUTHOR_BOT_LOGINS and comment.get("author_type") == "Bot") \
				or comment.get("association") in TRUSTED_ASSOCIATIONS:
				last_plan = index
		elif APPROVED_COMMAND_RE.match(body) and (
			(login and comment.get("author") == login)
			or (
				comment.get("association") in TRUSTED_ASSOCIATIONS
				and (AUTO_APPROVAL_BODY_MARKER not in body or comment.get("association") == "OWNER")
			)
		):
			last_approved = index
	return last_plan > last_approved


def _newest_needs_human_actor(events: list[dict[str, Any]]) -> str | None:
	"""Login that applied the newest ``labeled ai:needs-human`` event, if any."""
	newest_actor = None
	for event in events:
		if event.get("event") == "labeled" and ((event.get("label") or {}).get("name")) == NEEDS_HUMAN_LABEL:
			actor = event.get("actor") or {}
			newest_actor = actor.get("login") if isinstance(actor, dict) else None
	return newest_actor


def _fix_wait_hold(gh: Any, issue: IssueSnapshot, login: str, wait: dict[str, Any]) -> str:
	"""Why a heal fix wait must not resume now (empty when it may).

	A human latch added during the wait holds it, except this wait's own
	escalation latch, and only while the pipeline applied the current
	``ai:needs-human`` (checked before anything is posted; an unreadable
	events list holds). An implement wait also holds when its plan was replaced.
	"""
	if issue.labels & (SEED_HUMAN_LATCH_LABELS - {NEEDS_HUMAN_LABEL}) or SECURITY_LABEL in issue.labels:
		return "human_latch"
	if NEEDS_HUMAN_LABEL in issue.labels:
		if not _newest_trusted_latch_is_ours(issue.comments, login, wait["since"]):
			return "needs_human"
		if wait.get("phase") == "implement" and _plan_superseded(issue.comments, login):
			# Held either way: skip the events read (§14), which an escalated
			# replaced-plan wait would otherwise pay on every tick.
			return "plan_superseded"
		events = gh.label_events(issue.number)
		if events is None or _newest_needs_human_actor(events) != login:
			return "needs_human"
	if wait.get("phase") == "implement" and _plan_superseded(issue.comments, login):
		return "plan_superseded"
	return ""


def _fix_wait_reclarified(issue: IssueSnapshot, login: str, index: int) -> str:
	"""Why an implement heal fix wait is over because the item went back to clarification (issue #11007).

	``reclarify`` when a comment after the park marker at *index* opens with
	``/reclarify`` and comes from the pipeline login or an
	OWNER/MEMBER/COLLABORATOR; else ``clarification`` when the live labels
	carry ``ai:clarification`` (an implement park never leaves it); else empty.
	"""
	for comment in issue.comments[index + 1:]:
		if not RECLARIFY_COMMAND_RE.match(comment.get("body") or ""):
			continue
		if (login and comment.get("author") == login) or comment.get("association") in TRUSTED_ASSOCIATIONS:
			return "reclarify"
	if PLAN_ROLLBACK_LABEL in issue.labels:
		return "clarification"
	return ""


def _resume_hint(wait: dict[str, Any] | None) -> tuple[str, str]:
	"""(label to swap the wait label for, command to reply) when a person resumes by hand."""
	if _is_fix_wait(wait) and wait.get("phase") == "implement":
		return AWAITING_APPROVAL_LABEL, "/approved"
	return BLOCKED_LABEL, "/answer"


# ---------------------------------------------------------------------------
# Decision
# ---------------------------------------------------------------------------


def decide(
	wait: dict[str, Any], node: dict[str, Any] | None, released: Callable[[str], bool | None], now: dt.datetime, days: int,
	on_default: Callable[[dict[str, Any], dict[str, Any], str, str], bool | None] | None = None,
) -> str:
	"""resume_answer | resume_reclarify | waiting | escalate | invalid_marker | invalid_escalate | read_failed.

	``on_default(wait, node, base, default)`` (#11010) decides whether a ``pr``
	target merged into a non-default base branch has reached the default
	branch: True resumes, False keeps waiting (and ages into escalation),
	None is ``read_failed``. Without it a merged ``pr`` target resumes
	whatever its base, as before.
	"""
	overdue = now - wait["since_dt"] > dt.timedelta(days=days)
	if node is None:
		return "read_failed"
	typename = node.get("__typename")
	expected = "Issue" if wait["kind"] == "issue" else "PullRequest"
	if typename != expected:
		# Never satisfied; still ages so a bad target cannot strand the issue.
		return "invalid_escalate" if overdue else "invalid_marker"
	state = node.get("state")
	if wait["kind"] == "issue":
		labels = ((node.get("labels") or {}).get("nodes")) or []
		names = {label.get("name") for label in labels if isinstance(label, dict)}
		if state == "CLOSED":
			if MERGED_LABEL in names:
				return "resume_answer"
			closed_at = _parse_ts(node.get("closedAt"))
			if (
				node.get("stateReason") == "COMPLETED"
				and closed_at is not None
				and now - closed_at < dt.timedelta(minutes=MERGED_LABEL_SETTLE_MINUTES)
			):
				return "waiting"
			return "resume_reclarify"
		if state != "OPEN":
			return "read_failed"
	else:
		merged = node.get("merged") is True or state == "MERGED"
		if merged:
			if wait["kind"] == "pr":
				off_default = _pr_off_default(wait, node) if on_default is not None else None
				if off_default is None:
					return "resume_answer"
				if not off_default[0]:
					# Never treated as satisfied. A missing name is unreadable; a name
					# present but unsafe for a REST path is permanent, so the wait
					# ages into the usual escalation instead of stalling silently.
					names = (node.get("baseRefName"), (((node.get("baseRepository") or {}).get("defaultBranchRef")) or {}).get("name")
						if isinstance(node.get("baseRepository"), dict) else None)
					if all(isinstance(name, str) and name for name in names):
						return "escalate" if overdue else "waiting"
					return "read_failed"
				on_default_branch = on_default(wait, node, off_default[0], off_default[1])
				if on_default_branch is None:
					return "read_failed"
				if on_default_branch:
					return "resume_answer"
			else:
				oid = ((node.get("mergeCommit") or {}).get("oid")) or ""
				contained = released(oid) if isinstance(oid, str) else None
				if contained is None:
					return "read_failed"
				if contained:
					return "resume_answer"
		elif state == "CLOSED":
			return "resume_reclarify"
		elif state != "OPEN":
			return "read_failed"
	return "escalate" if overdue else "waiting"


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


def clear_latch(gh: Any, issue: IssueSnapshot, login: str, wait: dict[str, Any]) -> str:
	"""Remove ai:needs-human only when this wait's own pipeline latch put it there (P8c rule)."""
	if NEEDS_HUMAN_LABEL not in issue.labels:
		return ""
	if not _newest_trusted_latch_is_ours(issue.comments, login, wait["since"]):
		return "latch_kept"
	events = gh.label_events(issue.number)
	if events is None:
		return "latch_kept"
	newest_actor = None
	for event in events:
		if event.get("event") == "labeled" and ((event.get("label") or {}).get("name")) == NEEDS_HUMAN_LABEL:
			actor = event.get("actor") or {}
			newest_actor = actor.get("login") if isinstance(actor, dict) else None
	if newest_actor != login:
		return "latch_kept"
	if gh.remove_label(issue.number, NEEDS_HUMAN_LABEL):
		issue.labels.discard(NEEDS_HUMAN_LABEL)
		return "latch_cleared"
	return "latch_kept"


def resume(gh: Any, issue: IssueSnapshot, wait: dict[str, Any], decision: str, extra_marker: str = "") -> str:
	"""Post the resume command; ``extra_marker`` (#11079) is appended as one more line when set."""
	target = target_label(wait)
	if decision == "resume_approved":
		command, outcome_token, reason = "/approved", "approved", "Dependency resolved"
	elif decision == "resume_answer":
		command, outcome_token, reason = "/answer [auto-answered-by-poller]", "answer", "Dependency resolved"
	elif decision == "resume_pr_branch":
		# Issue #11514: same /answer flow; the resume marker keeps outcome=answer
		# (its pattern is shared with orchestrate_lib.HEAL_RELEASE_WAIT_RESUMED_RE)
		# and a separate routed marker records the one-time route.
		command, outcome_token = "/answer [auto-answered-by-poller]", "answer"
		reason = f"Routed to the head branch of PR #{wait['number']}, which this follow-up keeps blocked"
	else:
		command, outcome_token, reason = "/reclarify", "reclarify", "Dependency closed without merging; re-checking the premise"
	body = (
		f"{command}\n\n_{reason}: {target}._\n"
		f"<!-- {RESUME_MARKER} issue={issue.number} target={target} since={wait['since']} outcome={outcome_token} -->"
	)
	if extra_marker:
		body += "\n" + extra_marker
	if decision == "resume_pr_branch":
		body += f"\n<!-- {UNREACHABLE_ROUTED_MARKER} issue={issue.number} pr={wait['number']} -->"
	answer_flow = decision in ("resume_answer", "resume_pr_branch")
	added_awaiting = False
	removed_stale: list[str] = []
	gh.resume_comment_attempted = False
	if decision == "resume_approved":
		# implement.yml's approval gate needs ai:awaiting-approval, and its
		# precheck skips the run while ai:implementing is set (the same swap
		# stall recovery makes before /approved). Add the awaiting label first
		# so the item never sits without a stage label; the ai:implementing
		# removal is required (a failure keeps the wait for the next tick), a
		# stale ai:implementation-failed removal is best effort.
		if AWAITING_APPROVAL_LABEL not in issue.labels:
			if not gh.add_labels(issue.number, [AWAITING_APPROVAL_LABEL]):
				return "read_failed"
			added_awaiting = True
			issue.labels.add(AWAITING_APPROVAL_LABEL)
		for stale_label in (IMPLEMENTING_LABEL, IMPLEMENTATION_FAILED_LABEL):
			if stale_label not in issue.labels:
				continue
			if gh.remove_label(issue.number, stale_label):
				issue.labels.discard(stale_label)
				removed_stale.append(stale_label)
			elif stale_label == IMPLEMENTING_LABEL:
				_resume_rollback(gh, issue, target, added_awaiting, removed_stale)
				return "read_failed"
	if answer_flow:
		# plan.yml's /answer gate accepts ai:blocked (-> ai:planning) but not the
		# wait label, so add ai:blocked BEFORE posting: the comment starts plan.yml
		# at once. The wait label stays until the comment has posted, so a failed
		# post (or a failed rollback) never drops the issue out of the waiting scan.
		if not gh.add_labels(issue.number, [BLOCKED_LABEL]):
			return "read_failed"
		issue.labels.add(BLOCKED_LABEL)
	gh.resume_comment_attempted = True
	if not gh.comment(issue.number, body):
		if getattr(gh, "last_timed_out", False):
			# The POST timed out, so the command may have landed: keep the label
			# swap. The next tick either sees the resume marker (already_resumed)
			# or retries this resume, which is idempotent on labels.
			_log(issue.number, target, "read_failed", "comment_timeout")
			return "read_failed"
		if answer_flow and not gh.remove_label(issue.number, BLOCKED_LABEL):
			# Both labels remain: the issue stays in the waiting scan and retries.
			_log(issue.number, target, "read_failed", "rollback_failed")
		_resume_rollback(gh, issue, target, added_awaiting, removed_stale)
		return "read_failed"
	issue.comments.append({"author": "", "body": body, "created_at": ""})
	if gh.remove_label(issue.number, WAIT_LABEL):
		# clarify.yml adds ai:clarification and plan.yml adds ai:planning, but
		# neither removes the wait label. A failed removal is retried by the
		# already_resumed branch of scan().
		issue.labels.discard(WAIT_LABEL)
	return "reclarified" if decision == "resume_reclarify" else "resumed"


def route_unreachable_followup(
	gh: Any, issue: IssueSnapshot, login: str, wait: dict[str, Any], node: dict[str, Any] | None, repo: str, now: dt.datetime,
) -> str | None:
	"""Route a parked review-unreachable follow-up to its PR's head branch once (#11514).

	None when the item was handled here (routed, or a resume/dedupe outcome
	was logged); otherwise the detail ("" or ``already_routed`` /
	``route_body``) for the normal wait or escalation, which then runs as before.
	"""
	route = unreachable_followup_route(issue, login, wait, node, repo)
	if route is None:
		return ""
	marker = UNREACHABLE_FOLLOWUP_MARKER_RE.search(issue.body)
	pr_number = int(marker.group(1)) if marker else 0
	target = target_label(wait)
	if route[0] != "pr_branch":
		_route_log(pr_number, issue.number, "after_merge", route[1], route[3])
		return ""
	# A write is due: the routed-marker and resume dedupe checks need the whole history.
	if not issue.ensure_full_history(gh):
		_log(issue.number, target, "read_failed", "comments")
		_route_log(pr_number, issue.number, "after_merge", route[1], "history_unreadable")
		return ""
	found = newest_trusted_wait(issue.comments, login, repo, issue.number, now)
	if found is None or found[1] is None or found[1]["since"] != wait["since"]:
		_log(issue.number, target, "invalid_marker", "history_changed")
		return None
	if already_resumed(issue.comments, login, issue.number, wait["since"], found[0]):
		_log(issue.number, target, "already_resumed")
		return None
	route = unreachable_followup_route(issue, login, wait, node, repo) or route
	_kind, blocking, head, _detail = route
	if _already_routed(issue.comments, login, issue.number):
		# Routed once already: a re-park ages into the normal escalation, so
		# the poller never loops between park and resume.
		_route_log(pr_number, issue.number, "after_merge", blocking, "already_routed")
		return "already_routed"
	if route[0] != "pr_branch":
		_route_log(pr_number, issue.number, "after_merge", blocking, route[3])
		return ""
	has_route_marker = any(int(match.group(1)) == pr_number for match in UNREACHABLE_ROUTE_MARKER_RE.finditer(issue.body))
	if not has_route_marker:
		routed_body = _routed_body(issue.body, pr_number, head, blocking)
		if not gh.edit_body(issue.number, routed_body):
			# Nothing else is written; the next tick retries the route and the
			# wait keeps ageing toward the normal escalation meanwhile.
			_log(issue.number, target, "read_failed", "route_body")
			_route_log(pr_number, issue.number, "after_merge", blocking, "route_body")
			return "route_body"
		issue.body = routed_body
	outcome = resume(gh, issue, wait, "resume_pr_branch")
	_log(issue.number, target, outcome, "pr_branch")
	_route_log(pr_number, issue.number, "pr_branch", blocking, "" if outcome == "resumed" else f"resume_{outcome}")
	if outcome == "resumed":
		latch = clear_latch(gh, issue, login, wait)
		if latch:
			_log(issue.number, target, latch)
	return None


def _resume_rollback(gh: Any, issue: IssueSnapshot, target: str, added_awaiting: bool, removed_stale: list[str]) -> None:
	"""Undo a failed ``resume_approved`` label swap; the wait label never moved."""
	if added_awaiting:
		if gh.remove_label(issue.number, AWAITING_APPROVAL_LABEL):
			issue.labels.discard(AWAITING_APPROVAL_LABEL)
		else:
			_log(issue.number, target, "read_failed", "rollback_failed")
	if removed_stale:
		if gh.add_labels(issue.number, removed_stale):
			issue.labels.update(removed_stale)
		else:
			_log(issue.number, target, "read_failed", "rollback_failed")


def escalate(gh: Any, issue: IssueSnapshot, login: str, wait: dict[str, Any], days: int) -> str:
	if NEEDS_HUMAN_LABEL in issue.labels:
		return "waiting"
	target = target_label(wait)
	if not _has_trusted_latch(issue.comments, login, wait["since"]):
		hint_label, hint_command = _resume_hint(wait)
		workflow = "implement" if hint_command == "/approved" else "plan"
		body = (
			f"This issue has waited more than {days} day(s) on its dependency {target} "
			f"(waiting since {wait['since']}). It keeps `{WAIT_LABEL}` and still resumes on its own when the "
			f"dependency lands. To resume it now, replace `{WAIT_LABEL}` with `{hint_label}` and then reply "
			f"`{hint_command}` (the {workflow} workflow does not act on `{hint_command}` while only the wait label is set).\n"
			f"<!-- ai:needs-human-latch reason=dependency_wait target={target} since={wait['since']} -->"
		)
		if not gh.comment(issue.number, body):
			return "read_failed"
	if not gh.add_labels(issue.number, [NEEDS_HUMAN_LABEL]):
		return "read_failed"
	issue.labels.add(NEEDS_HUMAN_LABEL)
	return "escalated"


def seed_candidate(node: dict[str, Any]) -> tuple[IssueSnapshot, int] | None:
	"""A blocked issue with exactly one generic same-repo ``Depends on: #N`` line."""
	issue = IssueSnapshot(node)
	if not issue.number or WAIT_LABEL in issue.labels:
		return None
	# Any human latch holds the issue: nothing is written until a person removes it.
	if issue.labels & ({SECURITY_LABEL, ORCHESTRATOR_MANAGED_LABEL} | SEED_HUMAN_LATCH_LABELS) or SECURITY_FINDING_MARKER in issue.body:
		return None
	lines = GENERIC_DEPENDS_LINE_RE.findall(issue.body)
	matches = GENERIC_DEPENDS_RE.findall(issue.body)
	if len(lines) != 1 or len(matches) != 1:
		return None
	dependency = int(matches[0])
	if dependency == issue.number:
		return None
	return issue, dependency


def seed_blocked(gh: Any, issue: IssueSnapshot, dependency: int, repo: str, login: str, now: dt.datetime) -> str:
	if not issue.ensure_full_history(gh):
		return "read_failed"
	if any(WAIT_MARKER_TOKEN in comment["body"] for _index, comment in _trusted(issue.comments, login)):
		found = newest_trusted_wait(issue.comments, login, repo, issue.number, now)
		if found is None or found[1] is None or already_resumed(issue.comments, login, issue.number, found[1]["since"], found[0]):
			return ""
		if found[1]["source"] != "seed" or found[1]["kind"] != "issue" or found[1]["number"] != dependency:
			# Only finish this helper's own half-applied seed for the same
			# dependency; never undo a deliberate move back to ai:blocked.
			return ""
		if any(index > found[0] for index, _comment in _trusted(issue.comments, login)):
			# A failed label write posts nothing after the seed marker, so a
			# later pipeline comment (latch, decline note, ...) means the seed
			# was applied: leave the issue alone without an events read.
			return ""
		events = gh.label_events(issue.number)
		if events is None:
			return "read_failed"
		if any(
			event.get("event") == "labeled"
			and isinstance(event.get("label"), dict) and event["label"].get("name") == WAIT_LABEL
			and isinstance(event.get("actor"), dict) and event["actor"].get("login") == login
			for event in events
		):
			# The pipeline applied the wait label before; it was removed on
			# purpose. Post one note so later ticks skip without an events read.
			body = (
				f"This issue was moved back to `{BLOCKED_LABEL}` after it waited on #{dependency}, so the poller "
				f"no longer moves it to `{WAIT_LABEL}`. Reply `/answer` to resume it.\n"
				f"<!-- {SEED_DECLINED_MARKER} issue={issue.number} -->"
			)
			return "seed_declined" if gh.comment(issue.number, body) else "read_failed"
		# A seed whose marker posted but whose label change failed: finish it
		# without a second marker, or the issue stays ai:blocked for good.
		if not gh.add_labels(issue.number, [WAIT_LABEL]):
			return "read_failed"
		if not gh.remove_label(issue.number, BLOCKED_LABEL):
			_log(issue.number, f"issue:{repo}#{dependency}", "seeded", "blocked_label_kept")
		return "seeded"
	payload = {"kind": "issue", "repo": repo, "number": dependency, "since": _iso(now), "source": "seed"}
	body = (
		f"Waiting on dependency: issue={repo}#{dependency}\n\n"
		f"This issue declares `Depends on: #{dependency}`. It moves from `{BLOCKED_LABEL}` to `{WAIT_LABEL}`, "
		f"and the poller resumes it automatically once #{dependency} closes.\n"
		f"<!-- {WAIT_MARKER_TOKEN} {json.dumps(payload, separators=(',', ':'))} -->"
	)
	if not gh.comment(issue.number, body):
		return "read_failed"
	if not gh.add_labels(issue.number, [WAIT_LABEL]):
		return "read_failed"
	if not gh.remove_label(issue.number, BLOCKED_LABEL):
		_log(issue.number, f"issue:{repo}#{dependency}", "seeded", "blocked_label_kept")
	return "seeded"


def switch_off(gh: Any, issue: IssueSnapshot, repo: str, login: str, now: dt.datetime) -> str:
	if not issue.ensure_full_history(gh):
		return "read_failed"
	found = newest_trusted_wait(issue.comments, login, repo, issue.number, now)
	after_index = found[0] if found else -1
	if found is not None and found[1] is not None and already_resumed(issue.comments, login, issue.number, found[1]["since"], found[0]):
		# Already resumed into another phase: drop the stale wait label only,
		# never add ai:blocked beside the issue's current phase label.
		return "disabled_moved" if gh.remove_label(issue.number, WAIT_LABEL) else "read_failed"
	# An implement-phase heal fix wait goes back to ai:awaiting-approval (the
	# pre-#10835 stall-recovery state); every other wait goes to ai:blocked.
	back_label, back_command = _resume_hint(found[1] if found is not None else {})
	if not _has_trusted_disabled(issue.comments, login, issue.number, after_index):
		body = (
			"Automatic dependency resume is disabled (`DEPENDENCY_WAIT_RESUME_ENABLED=false`), so this issue moves "
			f"back to `{back_label}`. Reply `{back_command}` once the dependency lands.\n"
			f"<!-- {DISABLED_MARKER} issue={issue.number} -->"
		)
		if not gh.comment(issue.number, body):
			return "read_failed"
	if not gh.add_labels(issue.number, [back_label]):
		return "read_failed"
	if back_label == AWAITING_APPROVAL_LABEL:
		# The instructed /approved is skipped while ai:implementing is set.
		for stale_label in (IMPLEMENTING_LABEL, IMPLEMENTATION_FAILED_LABEL):
			if stale_label in issue.labels and not gh.remove_label(issue.number, stale_label):
				return "read_failed"
	if not gh.remove_label(issue.number, WAIT_LABEL):
		return "read_failed"
	return "disabled_moved"


# ---------------------------------------------------------------------------
# Park (stuck-states P8a-2): clarify and plan turn a WAITING: line into a wait
# ---------------------------------------------------------------------------


def _park_log(op: str, issue: Any, target: str, phase: str, outcome: str, detail: str = "") -> None:
	"""stderr, so stdout carries only the one JSON result line."""
	line = f"{PARK_LOG_PREFIX} op={op} issue={_token(issue, 12)} target={_token(target)} phase={_token(phase, 16)} outcome={outcome}"
	if detail:
		line += f" detail={_token(detail, 80)}"
	print(line, file=sys.stderr, flush=True)


def _clean_waiting_line(value: str) -> str:
	return re.sub(r"[\x00-\x1f\x7f]", "", value)[:WAITING_LINE_LIMIT]


def first_waiting_line(text: str, ignore_fences: bool = False) -> str | None:
	"""Value of the first ``WAITING:`` line outside ```/~~~ fences (clarify's BLOCKED toggle).

	``ignore_fences`` matches plan's scan, whose input already has closed
	fences removed and whose BLOCKED scan does not skip fenced lines.
	"""
	in_code = False
	for line in text.splitlines():
		if not ignore_fences and WAITING_FENCE_RE.match(line):
			in_code = not in_code
			continue
		if in_code:
			continue
		match = WAITING_LINE_RE.match(line)
		if match:
			return match.group(1)
	return None


def _is_self_target(kind: str, target_repo: str, number: int, repo: str, issue_number: int) -> bool:
	return kind in ("pr", "issue") and target_repo.lower() == repo.lower() and number == issue_number


def parse_waiting(text: str, repo: str, issue_number: int, now: dt.datetime | None = None, ignore_fences: bool = False) -> dict[str, Any]:
	"""none | disabled | invalid | waiting, for the first unfenced WAITING: line.

	The target is validated with the scan's own ``_validate_wait`` so the
	writer (park) and the reader (scan) cannot disagree on what is valid.
	"""
	now = now or _now()
	raw = first_waiting_line(text, ignore_fences)
	if raw is None:
		return {"status": "none"}
	line = _clean_waiting_line(raw)
	if not _resume_enabled():
		return {"status": "disabled", "line": line}
	value = raw.strip()
	if len(value) >= 2 and value.startswith("`") and value.endswith("`"):
		value = value[1:-1].strip()
	pr_match = WAITING_PR_RE.match(value)
	issue_match = WAITING_ISSUE_RE.match(value)
	if pr_match:
		kind, target_repo, number = "pr", pr_match.group(1), int(pr_match.group(2))
	elif issue_match:
		kind, target_repo, number = "issue", issue_match.group(1), int(issue_match.group(2))
	else:
		release = WAITING_RELEASE_RE.match(value)
		if not release:
			return {"status": "invalid", "reason": "grammar", "line": line}
		if release.group(1).lower() != UPSTREAM_REPO or release.group(2) != UPSTREAM_RELEASE_REF:
			return {"status": "invalid", "reason": "release_not_upstream", "line": line}
		kind, target_repo, number = "release", release.group(3), int(release.group(4))
	if _is_self_target(kind, target_repo, number, repo, issue_number):
		return {"status": "invalid", "reason": "self_reference", "line": line}
	wait = _validate_wait({"kind": kind, "repo": target_repo, "number": number, "since": _iso(now)}, repo, issue_number, now)
	if wait is None:
		return {"status": "invalid", "reason": "target_not_allowed", "line": line}
	return {"status": "waiting", "kind": kind, "repo": wait["repo"], "number": number, "target": target_label(wait), "line": line}


def park_target_line(wait: dict[str, Any]) -> str:
	if wait["kind"] == "release":
		return f"release={UPSTREAM_REPO}@{UPSTREAM_RELEASE_REF} contains={wait['repo']}#{wait['number']}"
	return f"{wait['kind']}={wait['repo']}#{wait['number']}"


def audited_pull_requests(body: Any, author: Any, login: Any) -> set[int]:
	"""PR numbers a trusted security-audit follow-up body names (issue #11319).

	The body counts only when the pipeline identity wrote it (the same trust
	model as ``_trusted`` and ``orchestrate_lib.plan_security_link``) and it
	starts with the audit's ``ai:security-finding`` marker.
	"""
	if not isinstance(login, str) or not login or author != login:
		return set()
	if not isinstance(body, str) or not body.lstrip().startswith(SECURITY_FINDING_MARKER):
		return set()
	header = AUDITED_PR_FINDINGS_HEADING_RE.split(body, maxsplit=1)[0]
	numbers: set[int] = set()
	for match in AUDITED_PR_LINE_RE.findall(header):
		if len(match) > len(str(AUDITED_PR_MAX)):
			continue
		value = int(match)
		if 1 <= value <= AUDITED_PR_MAX:
			numbers.add(value)
	return numbers


def _park_audited_pr(gh: Any, repo: str, issue_number: int, wait: dict[str, Any]) -> str:
	"""clear | audited_pr | read_failed.

	Only a same-repository PR wait can name the audited PR, so every other
	wait returns ``clear`` without an API call. A failed read refuses the
	park: parking on the audited PR is the deadlock this guard exists for,
	and every status other than ``parked`` takes the visible ai:blocked path.
	"""
	if wait.get("kind") != "pr" or str(wait.get("repo", "")).lower() != repo.lower():
		return "clear"
	owner, name = repo.split("/", 1)
	data = gh.graphql(PARK_ISSUE_QUERY_TEMPLATE % (int(issue_number), PARK_AUDIT_ISSUE_FIELDS), {"owner": owner, "name": name})
	if not isinstance(data, dict) or data.get("errors"):
		return "read_failed"
	payload = data.get("data") or {}
	if not isinstance(payload, dict):
		return "read_failed"
	login = (payload.get("viewer") or {}).get("login") or ""
	node = (payload.get("repository") or {}).get("issueOrPullRequest")
	if not isinstance(login, str) or not login:
		return "read_failed"
	if not isinstance(node, dict) or node.get("__typename") != "Issue":
		return "read_failed"
	author = (node.get("author") or {}).get("login") if isinstance(node.get("author"), dict) else None
	if wait["number"] in audited_pull_requests(node.get("body"), author, login):
		return "audited_pr"
	return "clear"


def park(gh: Any, repo: str, issue_number: int, kind: str, target_repo: str, number: int, phase: str, run_url: str = "", now: dt.datetime | None = None) -> str:
	"""parked | disabled | invalid_args | audited_pr | already_resolved | invalid_target | read_failed | comment_failed | label_failed.

	``audited_pr`` (issue #11319): the issue is a trusted security-audit
	follow-up and the wait names the pull request it audits; nothing is
	written, and the CLI reports it as ``status=invalid``.

	The marker comment posts before the label, so the wait label never sits
	on an issue without the trusted marker the scan needs.
	"""
	now = now or _now()
	if not _resume_enabled():
		return "disabled"
	if phase not in PARK_PHASES or isinstance(issue_number, bool) or not isinstance(issue_number, int) or issue_number <= 0:
		return "invalid_args"
	if not isinstance(target_repo, str) or not isinstance(kind, str) or _is_self_target(kind, target_repo, number, repo, issue_number):
		return "invalid_args"
	since = _iso(now)
	wait = _validate_wait({"kind": kind, "repo": target_repo, "number": number, "since": since}, repo, issue_number, now)
	if wait is None:
		return "invalid_args"
	audit = _park_audited_pr(gh, repo, issue_number, wait)
	if audit != "clear":
		return audit
	nodes = fetch_targets(gh, [(wait["repo"], wait["number"])])
	days = _escalate_days()
	release_cache: dict[str, bool | None] = {}
	decision = decide(
		wait, nodes.get((wait["repo"], wait["number"])), lambda sha: release_contains(gh, sha, release_cache), now, days,
		on_default=_on_default_callback(gh),
	)
	if decision in ("resume_answer", "resume_reclarify"):
		return "already_resolved"
	if decision in ("invalid_marker", "invalid_escalate"):
		return "invalid_target"
	if decision not in ("waiting", "escalate"):
		return "read_failed"
	payload = {"kind": wait["kind"], "repo": wait["repo"], "number": wait["number"], "since": since}
	lines = [
		f"Waiting on dependency: {park_target_line(wait)}",
		"",
		f"The {phase} agent found that this issue has to wait for the dependency above, so it is parked in "
		f"`{WAIT_LABEL}` instead of `{BLOCKED_LABEL}`. The poller replies `/answer` once the dependency lands, "
		f"or `/reclarify` if it closes without merging, and asks for a person after {days} day(s) "
		f"(`DEPENDENCY_WAIT_ESCALATE_DAYS`). To resume sooner, replace `{WAIT_LABEL}` with `{BLOCKED_LABEL}` "
		f"and then reply `/answer`.",
	]
	if isinstance(run_url, str) and RUN_URL_RE.match(run_url):
		lines.extend(["", f"Run: {run_url}"])
	lines.append(f"<!-- {WAIT_MARKER_TOKEN} {json.dumps(payload, separators=(',', ':'))} -->")
	if not gh.comment(issue_number, "\n".join(lines)):
		return "comment_failed"
	if not gh.add_labels(issue_number, [WAIT_LABEL]):
		return "label_failed"
	return "parked"


def _parse_waiting_command(args: argparse.Namespace) -> dict[str, Any]:
	phase = args.phase or "-"
	if not REPO_RE.match(args.repo or "") or not re.fullmatch(r"[1-9][0-9]{0,9}", args.issue_number or ""):
		_park_log("parse", args.issue_number or "-", "-", phase, "error", "invalid_arguments")
		return {"status": "error"}
	try:
		with open(args.output_file, "r", encoding="utf-8", errors="replace") as handle:
			text = handle.read(WAITING_OUTPUT_LIMIT)
	except OSError:
		_park_log("parse", args.issue_number, "-", phase, "error", "output_unreadable")
		return {"status": "error"}
	result = parse_waiting(text, args.repo, int(args.issue_number), ignore_fences=bool(args.ignore_fences))
	if result["status"] != "none":
		_park_log("parse", args.issue_number, result.get("target", "-"), phase, result["status"], result.get("reason", ""))
	return result


def _park_command(args: argparse.Namespace, github_factory: Callable[[str], Any]) -> dict[str, Any]:
	target = "-"
	if not REPO_RE.match(args.repo or "") or not re.fullmatch(r"[1-9][0-9]{0,9}", args.issue_number or "") \
		or not re.fullmatch(r"[1-9][0-9]{0,9}", args.number or "") or not REPO_RE.match(args.target_repo or ""):
		_park_log("park", args.issue_number or "-", target, args.phase, "invalid_args")
		return {"status": "invalid_args", "target": target}
	number = int(args.number)
	if args.kind in WAIT_KINDS:
		target = target_label({"kind": args.kind, "repo": args.target_repo, "number": number})
	status = park(github_factory(args.repo), args.repo, int(args.issue_number), args.kind, args.target_repo, number, args.phase, args.run_url or "")
	if status == "audited_pr":
		# Same shape parse prints for self_reference; the workflows read only
		# .status and .target, so invalid takes the existing ai:blocked path.
		_park_log("park", args.issue_number, target, args.phase, "invalid", "audited_pr")
		return {"status": "invalid", "reason": "audited_pr", "target": target}
	# label_failed means the trusted marker comment already posted: say so, so an
	# operator can spot a marker stranded on an issue that went to ai:blocked.
	_park_log("park", args.issue_number, target, args.phase, status, "marker_posted" if status == "label_failed" else "")
	return {"status": status, "target": target}


# ---------------------------------------------------------------------------
# Requeue a WAITING: target that park found already resolved (#11079)
# ---------------------------------------------------------------------------


def _already_resolved_log(issue: Any, phase: Any, target: Any, outcome: str, reason: str = "", detail: str = "", command: str = "") -> None:
	"""stderr, so stdout carries only the one JSON result line."""
	line = (
		f"{ALREADY_RESOLVED_LOG_PREFIX} issue={_token(issue, 12)} phase={_token(phase, 16)} "
		f"target={_token(target)} outcome={outcome}"
	)
	if command:
		line += f" command={_token(command, 16)}"
	if reason:
		line += f" reason={_token(reason, 40)}"
	if detail:
		line += f" detail={_token(detail, 80)}"
	print(line, file=sys.stderr, flush=True)


def _requeue_resolved_outcome(
	gh: Any, repo: str, issue_number: int, kind: str, target_repo: str, number: int, phase: str, now: dt.datetime,
) -> dict[str, str]:
	result = {"status": "", "target": "-", "command": "", "detail": ""}
	if not _resume_enabled():
		return dict(result, status="disabled")
	if phase not in PARK_PHASES or not isinstance(repo, str) or not REPO_RE.match(repo) \
		or isinstance(issue_number, bool) or not isinstance(issue_number, int) or not 0 < issue_number <= 9_999_999_999:
		return dict(result, status="invalid_args")
	if not isinstance(target_repo, str) or not isinstance(kind, str) or isinstance(number, bool) or not isinstance(number, int) \
		or _is_self_target(kind, target_repo, number, repo, issue_number):
		return dict(result, status="invalid_args")
	wait = _validate_wait({"kind": kind, "repo": target_repo, "number": number, "since": _iso(now)}, repo, issue_number, now)
	if wait is None:
		return dict(result, status="invalid_args")
	target = target_label(wait)
	result["target"] = target
	# Re-read the target: the model's claim is never trusted, and a target
	# reopened since park is not requeued.
	nodes = fetch_targets(gh, [(wait["repo"], wait["number"])])
	release_cache: dict[str, bool | None] = {}
	decision = decide(
		wait, nodes.get((wait["repo"], wait["number"])), lambda sha: release_contains(gh, sha, release_cache), now, _escalate_days(),
		on_default=_on_default_callback(gh),
	)
	if decision in ("waiting", "escalate"):
		return dict(result, status="not_resolved")
	if decision not in ("resume_answer", "resume_reclarify"):
		return dict(result, status="read_failed", detail="target")
	if phase == "clarify" and decision == "resume_reclarify":
		# A /reclarify would cancel this running clarify job (cancel-in-progress
		# concurrency group), so this case keeps today's ai:blocked path.
		return dict(result, status="unsupported")
	owner, name = repo.split("/", 1)
	data = gh.graphql(PARK_ISSUE_QUERY_TEMPLATE % (int(issue_number), _ISSUE_FIELDS), {"owner": owner, "name": name})
	if not isinstance(data, dict) or data.get("errors"):
		return dict(result, status="read_failed", detail="issue")
	payload = data.get("data") or {}
	login = ((payload.get("viewer") or {}).get("login")) or ""
	node = ((payload.get("repository") or {}).get("issueOrPullRequest"))
	if not isinstance(login, str) or not login:
		return dict(result, status="read_failed", detail="identity")
	if not isinstance(node, dict) or node.get("__typename") != "Issue" or node.get("state") != "OPEN":
		return dict(result, status="not_issue")
	issue = IssueSnapshot(dict(node, number=issue_number))
	if not issue.ensure_full_history(gh):
		return dict(result, status="read_failed", detail="comments")
	same_target = False
	phase_count = 0
	for _index, comment in _trusted(issue.comments, login):
		for match in ALREADY_RESOLVED_MARKER_RE.finditer(comment["body"]):
			if int(match.group(1)) != issue.number or match.group(2) != phase:
				continue
			phase_count += 1
			if match.group(3).lower() == target.lower():
				same_target = True
	if same_target:
		return dict(result, status="repeat", detail="same_target")
	if phase_count >= ALREADY_RESOLVED_REQUEUE_MAX_PER_PHASE:
		return dict(result, status="repeat", detail="cap")
	# Strip the stage labels before the command posts, so the run it starts
	# never sees ai:planning or ai:clarification beside ai:blocked.
	for stage_label in REQUEUE_STRIP_LABELS:
		if stage_label in issue.labels:
			if not gh.remove_label(issue.number, stage_label):
				return dict(result, status="label_failed", detail=stage_label)
			issue.labels.discard(stage_label)
	marker = f"<!-- {ALREADY_RESOLVED_MARKER} issue={issue.number} phase={phase} target={target} -->"
	outcome = resume(gh, issue, wait, decision, extra_marker=marker)
	if outcome == "resumed":
		return dict(result, status="resumed", command="answer")
	if outcome == "reclarified":
		return dict(result, status="reclarified", command="reclarify")
	if not getattr(gh, "resume_comment_attempted", False):
		# A label write failed (or timed out) before the POST: no comment can have landed.
		return dict(result, status="read_failed", detail="resume")
	if getattr(gh, "last_timed_out", False):
		# resume() keeps its label swap after a timed-out comment POST because the
		# command may have landed. Re-read the issue once: the trusted marker means
		# the requeue went through, so the workflow must not block and page. No
		# marker, or an unreadable issue, keeps the ai:blocked path, so the item is
		# never left silently without a stage label.
		recheck = gh.graphql(PARK_ISSUE_QUERY_TEMPLATE % (int(issue_number), _ISSUE_FIELDS), {"owner": owner, "name": name})
		recheck_node = None
		if isinstance(recheck, dict) and not recheck.get("errors"):
			recheck_node = ((recheck.get("data") or {}).get("repository") or {}).get("issueOrPullRequest")
		if isinstance(recheck_node, dict):
			fresh = IssueSnapshot(dict(recheck_node, number=issue_number))
			if fresh.ensure_full_history(gh) and any(marker in comment["body"] for _index, comment in _trusted(fresh.comments, login)):
				if decision == "resume_reclarify":
					return dict(result, status="reclarified", command="reclarify")
				return dict(result, status="resumed", command="answer")
		return dict(result, status="read_failed", detail="comment_timeout")
	return dict(result, status="read_failed", detail="resume")


def requeue_resolved(
	gh: Any, repo: str, issue_number: int, kind: str, target_repo: str, number: int, phase: str, now: dt.datetime | None = None,
) -> dict[str, str]:
	"""resumed | reclarified | repeat | unsupported | not_resolved | not_issue | disabled | invalid_args | read_failed | label_failed.

	Only ``resumed`` / ``reclarified`` post a command (the poller's own
	``resume()`` path); every other status leaves the workflow on today's
	``ai:blocked`` path. Logs exactly one ``DEPENDENCY_WAIT_ALREADY_RESOLVED``
	line on stderr.
	"""
	now = now or _now()
	result = _requeue_resolved_outcome(gh, repo, issue_number, kind, target_repo, number, phase, now)
	status = result["status"]
	if status in ("resumed", "reclarified"):
		_already_resolved_log(issue_number, phase, result["target"], "resumed", command=result["command"])
	elif status == "repeat":
		_already_resolved_log(issue_number, phase, result["target"], "blocked", "already_resolved_repeat", result["detail"])
	else:
		_already_resolved_log(issue_number, phase, result["target"], "blocked", status, result["detail"])
	return result


def _requeue_resolved_command(args: argparse.Namespace, github_factory: Callable[[str], Any]) -> dict[str, Any]:
	if not REPO_RE.match(args.repo or "") or not re.fullmatch(r"[1-9][0-9]{0,9}", args.issue_number or "") \
		or not re.fullmatch(r"[1-9][0-9]{0,9}", args.number or "") or not REPO_RE.match(args.target_repo or ""):
		_already_resolved_log(args.issue_number or "-", args.phase, "-", "blocked", "invalid_args")
		return {"status": "invalid_args", "target": "-", "command": ""}
	# resume() logs failures with _log (stdout): keep stdout to the one JSON line.
	with contextlib.redirect_stdout(sys.stderr):
		outcome = requeue_resolved(
			github_factory(args.repo), args.repo, int(args.issue_number), args.kind, args.target_repo, int(args.number), args.phase,
		)
	return {"status": outcome["status"], "target": outcome["target"], "command": outcome["command"]}


# ---------------------------------------------------------------------------
# Park a heal ``already-fixed`` item until the consumer's wrapper pin has the fix (#10835)
# ---------------------------------------------------------------------------


def _heal_park_phase(labels: set[str], failed_phase: str) -> str:
	"""implement | plan from the live stage labels; empty when none or both match.

	``ai:clarification`` counts as the plan state only when the heal diagnosed a
	failed plan run (plan.yml rolls a failed plan back to it); a genuine
	clarification item is never parked.
	"""
	groups = {phase: set(names) for phase, names in HEAL_PARK_PHASE_LABELS.items()}
	if failed_phase == "plan":
		groups["plan"].add(PLAN_ROLLBACK_LABEL)
	matched = [phase for phase, names in groups.items() if labels & names]
	return matched[0] if len(matched) == 1 else ""


def _stall_latch_is_ours(gh: Any, issue: IssueSnapshot, login: str, phase: str, run_ids: tuple[str, ...] = ()) -> str:
	"""ours | not_ours | read_failed for the issue's ai:needs-human label.

	Ours only when the newest ``labeled ai:needs-human`` event's actor is the
	pipeline login and the newest trusted stall-exhaustion comment was posted
	0-600 s after it, naming a stage label of the same phase group, and its
	failure table lists one of the runs the heal diagnosed (this same failure).
	"""
	if not run_ids:
		return "not_ours"
	events = gh.label_events(issue.number)
	if events is None:
		return "read_failed"
	newest: dict[str, Any] | None = None
	for event in events:
		if event.get("event") == "labeled" and isinstance(event.get("label"), dict) and event["label"].get("name") == NEEDS_HUMAN_LABEL:
			newest = event
	if newest is None:
		return "not_ours"
	actor = newest.get("actor")
	labeled_at = _parse_ts(newest.get("created_at"))
	if not isinstance(actor, dict) or actor.get("login") != login or labeled_at is None:
		return "not_ours"
	for _index, comment in reversed(_trusted(issue.comments, login)):
		body = comment["body"]
		# Only the canonical first line counts, never a quoted sentence.
		first_line = body.lstrip().split("\n", 1)[0]
		breaker = STALL_BREAKER_MARKER_RE.match(first_line)
		exhausted = first_line.startswith("## ") and STALL_EXHAUSTED_TEXT in first_line
		if breaker is None and not exhausted:
			continue
		posted_at = _parse_ts(comment.get("created_at"))
		if posted_at is None:
			return "not_ours"
		delta = (posted_at - labeled_at).total_seconds()
		if not 0 <= delta <= STALL_LATCH_WINDOW_SECONDS:
			return "not_ours"
		if breaker is not None:
			# The repeated-failure breaker names the phase (implement / plan) and runs.
			if breaker.group(1) != phase:
				return "not_ours"
			listed = {run_id for run_id in breaker.group(2).split(",") if run_id}
		else:
			match = STALL_EXHAUSTED_PHASE_RE.search(body)
			# Same label set the park accepts (plan includes the ai:clarification rollback).
			if match is None or match.group(1) not in HEAL_PARK_STRIP_LABELS.get(phase, ()):
				return "not_ours"
			listed = set(STALL_EXHAUSTED_RUN_RE.findall(body))
		return "ours" if listed & set(run_ids) else "not_ours"
	return "not_ours"


def _consumer_switch_off(gh: Any) -> str:
	"""off | on | read_failed for the consumer's own DEPENDENCY_WAIT_RESUME_ENABLED.

	The park runs in the heal intake of coding-workflows, whose environment is
	not the consumer's, so the consumer's repository variable is read directly
	(one REST call). Unset (HTTP 404) is the default (on); any other read error
	fails closed (no park, today's behaviour).
	"""
	status, value = gh.repo_variable(CONSUMER_SWITCH_VARIABLE)
	if status == "unset":
		return "on"
	if status != "set":
		return "read_failed"
	return "off" if value.strip().lower() in ("false", "0", "no", "off") else "on"


def _strip_stage_labels(gh: Any, issue: IssueSnapshot, phase: str) -> bool:
	"""Take the phase's stage labels off a parked item (best effort).

	A parked item must not be runnable: a queued ``/approved`` would otherwise
	pass implement's gate and retry against the old pin. Resume and switch-off
	put the phase's resume label back.
	"""
	ok = True
	for stale_label in HEAL_PARK_STRIP_LABELS.get(phase, ()):
		if stale_label in issue.labels:
			if gh.remove_label(issue.number, stale_label):
				issue.labels.discard(stale_label)
			else:
				ok = False
	return ok


def _clear_stall_latch(gh: Any, issue: IssueSnapshot, login: str, phase: str, run_ids: tuple[str, ...]) -> str:
	if NEEDS_HUMAN_LABEL not in issue.labels:
		return ""
	if _stall_latch_is_ours(gh, issue, login, phase, run_ids) != "ours":
		return "latch_kept"
	if gh.remove_label(issue.number, NEEDS_HUMAN_LABEL):
		issue.labels.discard(NEEDS_HUMAN_LABEL)
		return "latch_cleared"
	return "latch_kept"


def _remove_verified_latch(gh: Any, issue: IssueSnapshot, clear_needs_human: bool) -> str:
	"""Remove the verified stall latch BEFORE the wait label goes on.

	A parked item must never keep ``ai:needs-human``: the scan holds such a
	wait (``held detail=needs_human``) once the pin moves, and only this
	wait's own escalation latch is cleared there. A failed removal therefore
	stops the park before the wait label (``label_failed detail=latch_kept``):
	the item keeps today's ``ai:needs-human`` state and a retried heal finishes
	the park through ``_repair_half_park``. Empty when nothing was to remove.
	"""
	if not clear_needs_human:
		return ""
	if gh.remove_label(issue.number, NEEDS_HUMAN_LABEL):
		issue.labels.discard(NEEDS_HUMAN_LABEL)
		return "latch_cleared"
	return "latch_kept"


def _repair_half_park(
	gh: Any, issue: IssueSnapshot, login: str, found: tuple[int, dict[str, Any]], run_ids: tuple[str, ...],
	result: dict[str, str], clear_needs_human: bool = False,
) -> dict[str, str]:
	"""Finish this helper's own park when its marker posted but a label write failed.

	Never posts a second marker. With the wait label present it retries the
	stage-label strip and the latch removal. Without it (called only after
	park_release_fix's normal gates passed), a wait the pipeline labelled at or
	after this wait's ``since``, or one switched off since, was released on
	purpose and is left alone.
	"""
	index, wait = found
	phase = wait["phase"]
	result = dict(result, phase=phase)
	if WAIT_LABEL in issue.labels:
		details = [] if _strip_stage_labels(gh, issue, phase) else ["stage_label_kept"]
		latch = _clear_stall_latch(gh, issue, login, phase, run_ids)
		if latch:
			details.append(latch)
		return dict(result, status="already_parked", detail=",".join(details))
	if _has_trusted_disabled(issue.comments, login, issue.number, index):
		return dict(result, status="already_parked", detail="released")
	events = gh.label_events(issue.number)
	if events is None:
		return dict(result, status="read_failed", detail="events")
	if any(
		event.get("event") == "labeled"
		and isinstance(event.get("label"), dict) and event["label"].get("name") == WAIT_LABEL
		and isinstance(event.get("actor"), dict) and event["actor"].get("login") == login
		# An earlier, finished wait's label event says nothing about this one.
		and (_parse_ts(event.get("created_at")) or wait["since_dt"] - dt.timedelta(seconds=1)) >= wait["since_dt"]
		for event in events
	):
		return dict(result, status="already_parked", detail="released")
	latch_detail = _remove_verified_latch(gh, issue, clear_needs_human)
	if latch_detail == "latch_kept":
		return dict(result, status="label_failed", detail="latch_kept")
	if not gh.add_labels(issue.number, [WAIT_LABEL]):
		return dict(result, status="label_failed", detail="marker_posted")
	issue.labels.add(WAIT_LABEL)
	details = ["repaired"] + ([] if _strip_stage_labels(gh, issue, phase) else ["stage_label_kept"])
	if latch_detail:
		details.append(latch_detail)
	return dict(result, status="parked", detail=",".join(details))


def park_release_fix(
	gh: Any, repo: str, issue_number: int, fix_sha: str, run_url: str = "", now: dt.datetime | None = None,
	failed_phase: str = "", run_ids: tuple[str, ...] = (),
) -> dict[str, str]:
	"""Park a consumer item whose failure is fixed on ``stable`` but not in its wrapper pin.

	status: parked | already_parked | already_resolved | disabled | invalid_args |
	not_issue | phase_unsupported | phase_mismatch | plan_superseded | latched |
	pin_unreadable | read_failed | comment_failed | label_failed. Only
	``parked`` / ``label_failed`` write. ``failed_phase`` is the phase of the
	run the heal diagnosed; ``run_ids`` are its run ids. Never adds
	ai:needs-human; removes it only when stall exhaustion set it for one of
	``run_ids``.
	"""
	now = now or _now()
	result = {"status": "", "phase": "", "detail": ""}
	if not _resume_enabled():
		return dict(result, status="disabled")
	if not isinstance(repo, str) or not REPO_RE.match(repo) or isinstance(issue_number, bool) or not isinstance(issue_number, int) \
		or not 0 < issue_number <= 9_999_999_999 or not isinstance(fix_sha, str) or not SHA_RE.match(fix_sha) \
		or failed_phase not in HEAL_PARK_PHASES:
		return dict(result, status="invalid_args")
	run_ids = tuple(run_id for run_id in run_ids if isinstance(run_id, str) and re.fullmatch(r"[1-9][0-9]{0,19}", run_id))
	switch = _consumer_switch_off(gh)
	if switch == "read_failed":
		return dict(result, status="read_failed", detail="consumer_switch")
	if switch == "off":
		return dict(result, status="disabled", detail="consumer_switch")
	owner, name = repo.split("/", 1)
	data = gh.graphql(PARK_ISSUE_QUERY_TEMPLATE % (int(issue_number), _ISSUE_FIELDS), {"owner": owner, "name": name})
	if not isinstance(data, dict) or data.get("errors"):
		return dict(result, status="read_failed", detail="issue")
	payload = data.get("data") or {}
	login = ((payload.get("viewer") or {}).get("login")) or ""
	node = ((payload.get("repository") or {}).get("issueOrPullRequest"))
	if not isinstance(login, str) or not login:
		return dict(result, status="read_failed", detail="identity")
	if not isinstance(node, dict) or node.get("__typename") != "Issue" or node.get("state") != "OPEN":
		return dict(result, status="not_issue")
	node = dict(node, number=issue_number)
	issue = IssueSnapshot(node)
	if not issue.ensure_full_history(gh):
		return dict(result, status="read_failed", detail="comments")
	found = newest_trusted_wait(issue.comments, login, repo, issue.number, now)
	own = found is not None and _is_fix_wait(found[1]) and found[1]["fix_sha"] == fix_sha \
		and not already_resumed(issue.comments, login, issue.number, found[1]["since"], found[0])
	if own and WAIT_LABEL in issue.labels:
		return _repair_half_park(gh, issue, login, found, run_ids, result)
	if WAIT_LABEL in issue.labels:
		# Already waiting on another dependency: never replace that wait.
		return dict(result, status="already_parked", detail="other_wait")
	phase = _heal_park_phase(issue.labels, failed_phase)
	if not phase:
		return dict(result, status="phase_unsupported")
	result["phase"] = phase
	if phase != failed_phase:
		# The item moved on since the diagnosed run (for example a re-plan).
		return dict(result, status="phase_mismatch")
	if issue.labels & (SEED_HUMAN_LATCH_LABELS - {NEEDS_HUMAN_LABEL}) or SECURITY_LABEL in issue.labels:
		return dict(result, status="latched")
	if phase == "implement" and _plan_superseded(issue.comments, login):
		return dict(result, status="plan_superseded")
	clear_needs_human = False
	if NEEDS_HUMAN_LABEL in issue.labels:
		ours = _stall_latch_is_ours(gh, issue, login, phase, run_ids)
		if ours == "read_failed":
			return dict(result, status="read_failed", detail="events")
		if ours != "ours":
			return dict(result, status="latched")
		clear_needs_human = True
	pin = consumer_wrapper_pin(gh, phase, {})
	if pin is None:
		return dict(result, status="pin_unreadable")
	contained = pin_contains(gh, fix_sha, pin, {})
	if contained is None:
		return dict(result, status="read_failed", detail="compare")
	if contained:
		return dict(result, status="already_resolved")
	if own:
		# Our marker posted but its label did not: finish that park (no second
		# marker), now that the live phase, latches, plan and pin still allow it.
		if found[1]["phase"] != phase:
			return dict(result, status="phase_mismatch")
		return _repair_half_park(gh, issue, login, found, run_ids, result, clear_needs_human)
	days = _escalate_days()
	since = _iso(now)
	hint_label, hint_command = (AWAITING_APPROVAL_LABEL, "/approved") if phase == "implement" else (BLOCKED_LABEL, "/answer")
	resume_command = "`/approved`" if phase == "implement" else "`/answer`"
	marker = {"kind": "release", "repo": UPSTREAM_REPO, "fix_sha": fix_sha, "phase": phase, "pin": pin, "since": since, "source": HEAL_PARK_SOURCE}
	wrapper = PHASE_WRAPPER[phase][0]
	lines = [
		f"{FIX_WAIT_HEADING}{fix_sha[:12]}` is on `{UPSTREAM_RELEASE_REF}`, but `{wrapper}` pins `{pin[:12]}`, which does not contain it yet.",
		"",
		f"Workflow failure heal classified the last {phase} failure as `already-fixed`, so this issue is parked in "
		f"`{WAIT_LABEL}` instead of being retried. The poller replies {resume_command} once this repository's "
		f"wrapper pin contains the fix, and asks for a person after {days} day(s) (`DEPENDENCY_WAIT_ESCALATE_DAYS`). "
		f"To resume sooner, replace `{WAIT_LABEL}` with `{hint_label}` and then reply `{hint_command}`.",
	]
	if isinstance(run_url, str) and RUN_URL_RE.match(run_url):
		lines.extend(["", f"Run: {run_url}"])
	lines.append(f"<!-- {WAIT_MARKER_TOKEN} {json.dumps(marker, separators=(',', ':'))} -->")
	if not gh.comment(issue.number, "\n".join(lines)):
		return dict(result, status="comment_failed")
	latch_detail = _remove_verified_latch(gh, issue, clear_needs_human)
	if latch_detail == "latch_kept":
		return dict(result, status="label_failed", detail="latch_kept")
	if not gh.add_labels(issue.number, [WAIT_LABEL]):
		return dict(result, status="label_failed", detail="marker_posted")
	issue.labels.add(WAIT_LABEL)
	details = [] if _strip_stage_labels(gh, issue, phase) else ["stage_label_kept"]
	if latch_detail:
		details.append(latch_detail)
	return dict(result, status="parked", detail=",".join(details))


def _park_release_fix_command(args: argparse.Namespace, github_factory: Callable[[str], Any]) -> dict[str, Any]:
	fix_sha = args.fix_sha or ""
	target = f"release:{fix_sha}" if SHA_RE.match(fix_sha) else "-"
	run_ids = tuple(part for part in (args.run_ids or "").split(",") if part)
	if not REPO_RE.match(args.repo or "") or not re.fullmatch(r"[1-9][0-9]{0,9}", args.issue_number or "") or target == "-" \
		or not all(re.fullmatch(r"[1-9][0-9]{0,19}", run_id) for run_id in run_ids):
		_park_log("park", args.issue_number or "-", target, args.failed_phase or "-", "invalid_args")
		return {"status": "invalid_args", "target": target}
	outcome = park_release_fix(
		github_factory(args.repo), args.repo, int(args.issue_number), fix_sha, args.run_url or "",
		failed_phase=args.failed_phase, run_ids=run_ids,
	)
	_park_log("park", args.issue_number, target, outcome.get("phase") or "-", outcome["status"], outcome.get("detail", ""))
	return {"status": outcome["status"], "target": target, "phase": outcome.get("phase", "")}


# ---------------------------------------------------------------------------
# Scan
# ---------------------------------------------------------------------------


def scan(gh: Any, repo: str, now: dt.datetime | None = None) -> dict[str, int]:
	now = now or _now()
	summary = {"waiting": 0, "seeded": 0}
	candidates = fetch_candidates(gh, repo)
	if candidates is None:
		print(f"{LOG_PREFIX} op=scan outcome=read_failed api_calls={gh.calls}", flush=True)
		return summary
	login = candidates["login"]
	waiting_nodes = candidates["waiting"]
	summary["waiting"] = len(waiting_nodes)
	if candidates["overflow"]:
		print(f"{LOG_PREFIX} op=scan outcome=overflow waiting_read={len(waiting_nodes)}", flush=True)
	if not login:
		if waiting_nodes or candidates["blocked"]:
			_log("-", "-", "identity_unavailable")
		print(f"{LOG_PREFIX} op=scan waiting={summary['waiting']} seeded=0 api_calls={gh.calls}", flush=True)
		return summary

	if not _resume_enabled():
		for node in waiting_nodes:
			issue = IssueSnapshot(node)
			if issue.number:
				_log(issue.number, "-", switch_off(gh, issue, repo, login, now))
		print(f"{LOG_PREFIX} op=scan waiting={summary['waiting']} seeded=0 api_calls={gh.calls} enabled=false", flush=True)
		return summary

	for node in candidates["blocked"]:
		seed = seed_candidate(node)
		if seed is None:
			continue
		issue, dependency = seed
		outcome = seed_blocked(gh, issue, dependency, repo, login, now)
		if outcome:
			_log(issue.number, f"issue:{repo}#{dependency}", outcome)
			if outcome == "seeded":
				summary["seeded"] += 1

	days = _escalate_days()
	pending: list[tuple[IssueSnapshot, dict[str, Any], int]] = []
	for node in waiting_nodes:
		issue = IssueSnapshot(node)
		if not issue.number:
			continue
		found = newest_trusted_wait(issue.comments, login, repo, issue.number, now)
		if found is None and not issue.complete:
			if not issue.ensure_full_history(gh):
				_log(issue.number, "-", "read_failed", "comments")
				continue
			found = newest_trusted_wait(issue.comments, login, repo, issue.number, now)
		if found is None or found[1] is None:
			_log(issue.number, "-", "invalid_marker")
			continue
		index, wait = found
		if already_resumed(issue.comments, login, issue.number, wait["since"], index):
			# Retry a wait-label removal that failed after the resume comment.
			if WAIT_LABEL in issue.labels and gh.remove_label(issue.number, WAIT_LABEL):
				issue.labels.discard(WAIT_LABEL)
			latch = clear_latch(gh, issue, login, wait)
			_log(issue.number, target_label(wait), latch or "already_resumed")
			continue
		pending.append((issue, wait, index))

	# Heal fix waits (#10835) resolve on the consumer's wrapper pin and add no
	# node to the batched target query.
	targets = sorted({(wait["repo"], wait["number"]) for _issue, wait, _index in pending if not _is_fix_wait(wait)})
	nodes = fetch_targets(gh, targets) if targets else {}
	release_cache: dict[str, bool | None] = {}
	pin_cache: dict[str, str | None] = {}
	contains_cache: dict[tuple[str, str], bool | None] = {}
	on_default = _on_default_callback(gh)
	for issue, wait, index in pending:
		target = target_label(wait)
		fix_detail = ""
		if _is_fix_wait(wait):
			reclarified = _fix_wait_reclarified(issue, login, index) if wait.get("phase") == "implement" else ""
			if reclarified:
				# Issue #11007: the item is back in clarification, so a resume
				# /approved would run implement on a plan being redone. Retire
				# the wait (before the pin reads); a failed removal holds and
				# the next tick retries. No /approved, marker or escalation.
				if gh.remove_label(issue.number, WAIT_LABEL):
					issue.labels.discard(WAIT_LABEL)
					latch = clear_latch(gh, issue, login, wait)
					_log(issue.number, target, "retired", reclarified)
					if latch:
						_log(issue.number, target, latch)
				else:
					_log(issue.number, target, "held", reclarified)
				continue
			pin = consumer_wrapper_pin(gh, wait["phase"], pin_cache)
			contained = pin_contains(gh, wait["fix_sha"], pin, contains_cache) if pin is not None else None
			if contained is None:
				fix_detail = "pin_unreadable" if pin is None else "compare_unreadable"
			decision = decide_fix(wait, contained, now, days, pin_readable=pin is not None)
		else:
			target_node = nodes.get((wait["repo"], wait["number"]))
			decision = decide(wait, target_node, lambda sha: release_contains(gh, sha, release_cache), now, days, on_default=on_default)
			if decision in ("waiting", "escalate") and _waits_for_default_branch(wait, target_node):
				# Merged into a project branch whose code is not on the default branch yet (#11010).
				fix_detail = "base_not_default"
			elif decision in ("waiting", "escalate") and isinstance(target_node, dict) \
				and (target_node.get("merged") is True or target_node.get("state") == "MERGED") \
				and _pr_off_default(wait, target_node) == ("", ""):
				# Merged, but a branch name is unsafe for a REST path: this wait cannot resume on its own.
				fix_detail = "base_name_unsafe"
			elif decision == "waiting" and isinstance(target_node, dict) and target_node.get("__typename") == "Issue" \
				and target_node.get("state") == "CLOSED":
				# Closed as completed, ai:merged not added yet: the settle window holds the wait (#10924).
				fix_detail = "merged_label_settle"
			if decision in ("waiting", "escalate"):
				# Issue #11514: a review-unreachable follow-up that keeps its own
				# PR blocked can never see that PR merge; route it to the PR's
				# head branch once instead of waiting or escalating.
				route_detail = route_unreachable_followup(gh, issue, login, wait, target_node, repo, now)
				if route_detail is None:
					continue
				fix_detail = fix_detail or route_detail
		if decision in ("waiting", "invalid_marker", "read_failed"):
			_log(issue.number, target, decision, fix_detail)
			continue
		# A write is due: make sure the dedupe checks saw the whole history.
		if not issue.complete:
			if not issue.ensure_full_history(gh):
				_log(issue.number, target, "read_failed", "comments")
				continue
			found = newest_trusted_wait(issue.comments, login, repo, issue.number, now)
			if found is None or found[1] is None or found[1]["since"] != wait["since"]:
				_log(issue.number, target, "invalid_marker", "history_changed")
				continue
			if already_resumed(issue.comments, login, issue.number, wait["since"], found[0]):
				_log(issue.number, target, "already_resumed")
				continue
		if _is_fix_wait(wait) and decision in ("resume_answer", "resume_approved"):
			hold = _fix_wait_hold(gh, issue, login, wait)
			if hold:
				if hold == "plan_superseded" and now - wait["since_dt"] > dt.timedelta(days=days):
					# A replaced plan nobody approved would hold forever without a
					# person-facing label: escalate once, as an overdue wait does.
					_log(issue.number, target, escalate(gh, issue, login, wait, days), hold)
					continue
				# Nothing is written: the wait stays pending until the hold lifts.
				_log(issue.number, target, "held", hold)
				continue
		if decision in ("resume_answer", "resume_reclarify", "resume_approved"):
			outcome = resume(gh, issue, wait, decision)
			_log(issue.number, target, outcome)
			if outcome in ("resumed", "reclarified"):
				latch = clear_latch(gh, issue, login, wait)
				if latch:
					_log(issue.number, target, latch)
		else:
			outcome = escalate(gh, issue, login, wait, days)
			_log(issue.number, target, outcome, "invalid_target" if decision == "invalid_escalate" else fix_detail)
	print(f"{LOG_PREFIX} op=scan waiting={summary['waiting']} seeded={summary['seeded']} api_calls={gh.calls}", flush=True)
	return summary


def main(argv: list[str] | None = None, github_factory: Callable[[str], Any] = GitHub) -> int:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	sub = parser.add_subparsers(dest="command", required=True)
	scan_parser = sub.add_parser("scan")
	scan_parser.add_argument("--repo", required=True)
	parse_parser = sub.add_parser("parse-waiting")
	parse_parser.add_argument("--output-file", required=True)
	parse_parser.add_argument("--repo", required=True)
	parse_parser.add_argument("--issue-number", required=True)
	parse_parser.add_argument("--phase", choices=PARK_PHASES, default=None)
	parse_parser.add_argument("--ignore-fences", action="store_true")
	park_parser = sub.add_parser("park")
	park_parser.add_argument("--repo", required=True)
	park_parser.add_argument("--issue-number", required=True)
	park_parser.add_argument("--kind", required=True, choices=WAIT_KINDS)
	park_parser.add_argument("--target-repo", required=True)
	park_parser.add_argument("--number", required=True)
	park_parser.add_argument("--phase", required=True, choices=PARK_PHASES)
	park_parser.add_argument("--run-url", default="")
	requeue_parser = sub.add_parser("requeue-resolved")
	requeue_parser.add_argument("--repo", required=True)
	requeue_parser.add_argument("--issue-number", required=True)
	requeue_parser.add_argument("--kind", required=True, choices=WAIT_KINDS)
	requeue_parser.add_argument("--target-repo", required=True)
	requeue_parser.add_argument("--number", required=True)
	requeue_parser.add_argument("--phase", required=True, choices=PARK_PHASES)
	park_fix_parser = sub.add_parser("park-release-fix")
	park_fix_parser.add_argument("--repo", required=True)
	park_fix_parser.add_argument("--issue-number", required=True)
	park_fix_parser.add_argument("--fix-sha", required=True)
	park_fix_parser.add_argument("--run-url", default="")
	park_fix_parser.add_argument("--failed-phase", required=True, choices=HEAL_PARK_PHASES)
	park_fix_parser.add_argument("--run-ids", default="")
	argv_list = list(sys.argv[1:] if argv is None else argv)
	json_command = bool(argv_list) and argv_list[0] in ("parse-waiting", "park", "park-release-fix", "requeue-resolved")
	try:
		args = parser.parse_args(argv_list)
	except SystemExit:
		if json_command:
			# One JSON line on stdout is the contract the workflows parse.
			print(json.dumps({"status": "error"}), flush=True)
			if argv_list[0] == "requeue-resolved":
				_already_resolved_log("-", "-", "-", "blocked", "error", "bad_arguments")
			else:
				_park_log("parse" if argv_list[0] == "parse-waiting" else "park", "-", "-", "-", "error", "bad_arguments")
			return 0
		print(f"{LOG_PREFIX} op=scan outcome=skip reason=bad_arguments", flush=True)
		return 0
	if args.command in ("parse-waiting", "park", "park-release-fix", "requeue-resolved"):
		try:
			if args.command == "parse-waiting":
				result = _parse_waiting_command(args)
			elif args.command == "requeue-resolved":
				result = _requeue_resolved_command(args, github_factory)
			elif args.command == "park-release-fix":
				result = _park_release_fix_command(args, github_factory)
			else:
				result = _park_command(args, github_factory)
		except Exception as exc:  # noqa: BLE001 - fail-open: the caller takes the BLOCKED path
			if args.command == "requeue-resolved":
				_already_resolved_log("-", "-", "-", "blocked", "error", type(exc).__name__)
			else:
				_park_log("parse" if args.command == "parse-waiting" else "park", "-", "-", "-", "error", type(exc).__name__)
			result = {"status": "error"}
		print(json.dumps(result, separators=(",", ":")), flush=True)
		return 0
	if not REPO_RE.match(args.repo or ""):
		print(f"{LOG_PREFIX} op=scan outcome=skip reason=invalid_repo", flush=True)
		return 0
	try:
		scan(github_factory(args.repo), args.repo)
	except Exception as exc:  # noqa: BLE001 - fail-open: the poll must continue
		print(f"{LOG_PREFIX} op=scan outcome=error error={type(exc).__name__}", flush=True)
		print(f"::warning::{LOG_PREFIX} scan failed ({type(exc).__name__}); retrying next tick.", flush=True)
	return 0


if __name__ == "__main__":
	sys.exit(main())
