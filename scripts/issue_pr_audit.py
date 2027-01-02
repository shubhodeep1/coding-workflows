#!/usr/bin/env python3
"""Daily issue/PR audit: data collection, rule-based tier, state and Telegram (#10153).

Run by ``scripts/issue_pr_audit_run.sh`` from the ``collect-logs`` job of
``.github/workflows/workflow-log-analysis.yml`` (06:00 UTC schedule, or a
``workflow_dispatch`` with ``issue_pr_audit=true``). Every subcommand reads
and writes files under ``--workdir`` (default ``$RUNNER_TEMP/issue-pr-audit``).
Issue and pull request text is untrusted: it is never printed to the log, and
it reaches the model input only inside ``<untrusted_external_data>`` blocks.

Subcommands
-----------
``collect``      discover repositories, read their issues and PRs, fetch
                 details, blocked-item log tails and dedupe sources. Writes
                 ``raw.json``. Needs ``GH_TOKEN`` (the pipeline PAT).
``classify``     tier-1 rules over ``raw.json`` plus the default-branch state
                 file. Writes ``digest.json`` and ``state-next.json``.
``render-input`` ``digest.json`` -> ``model-input.md`` (trusted authors' text
                 only, wrapped, private repositories redacted).
``finalize``     wrap the model's report: trusted first-line marker and
                 ``## Metrics Appendix`` (D4); validate the optional
                 ``## Actions`` block into ``actions.json`` (#10515).
``state-update`` ``state-next.json`` -> the committed state file.
``purge``        list old audit reports the retention purge may delete (D1).
``telegram``     render the daily blocked-items report into part files.
``render-input-private`` (#10730) ``digest.json`` + ``raw.json`` ->
                 ``model-input-private.md`` (mode 0600): full text of the
                 redacted, act-scope, actionable blocked items (D11). Prints
                 the item count only.
``validate-private`` (#10730) the private pass answer -> ``actions-private.json``
                 (mode 0600; ``PRV-###`` fixes, upstream leak check), drops the
                 superseded public actions from ``actions.json`` and adds the
                 ``private pass:`` count lines under the report's Coverage.

GitHub API budget (CLAUDE.md §14 / §15), per run
------------------------------------------------
* 1 ``GET /user`` (pipeline login), 1+ paginated ``GET /user/repos`` pages.
* Per audited repository: the window listing (``issues?state=all&since=``,
  ascending; ``pulls?state=all`` descending for ``has_issues=false``), at
  most ``ISSUE_PR_AUDIT_MAX_WINDOW_PAGES``-capped pages, usually 1 call; the
  open snapshot (``issues?state=open``), at most ``ISSUE_PR_AUDIT_MAX_OPEN_PAGES``
  pages, skipped when the listing's ``open_issues_count`` is 0 (``pulls?state=open``
  for ``has_issues=false``, whose issues endpoint answers 410). A capped
  snapshot is named under Coverage and its known blocked entries are kept.
* Details: one aliased GraphQL query per 25 items (input: ``repo#number``
  keys; output: ``{key: node}``), at most ``ISSUE_PR_AUDIT_MAX_DETAIL_ITEMS``
  items, so ``ceil(K / 25)`` calls. Same pattern as
  ``_fetch_candidate_issue_details_graphql`` in scripts/orchestrate_poll_process.sh.
  A failed batch spanning several repositories is retried once per repository.
* Blocked log tails: at most ``ISSUE_PR_AUDIT_MAX_BLOCKED_LOGS`` new blocked
  items, 2 calls each (``runs/{id}/jobs``, ``jobs/{id}/logs``).
* Dedupe: 1 listing (at most ``HEAL_LIST_MAX_PAGES`` = 5 pages) of open
  ``ai:workflow-heal`` issues in the host repository.
* Open earlier audit report PRs (``open_earlier_reports``): 1 open-PR listing
  of the host (at most ``EARLIER_REPORT_LIST_PAGES`` = 3 pages), then 1 files
  listing and 1 contents read per matching PR, at most
  ``EARLIER_REPORT_MAX_PRS`` = 3 PRs tried, so up to 9 calls.
* Plan autopilot switch (#12684): 1 ``GET repos/{r}/actions/variables/PLAN_AUTOPILOT_ENABLED``
  per act-scope repository whose status issue's ``last_audit_at`` is over 48
  hours old with no tracking issue updated within 24 hours (404 = unset);
  none otherwise. Counted like every other REST call.
* Retries: every API attempt, retries included, is counted.

State: per-repository ``cursor`` and ``last_run``, plus ``recent_titles``
(``<created>|<number>|<12-hex title hash>`` for items created in the last 7
days, at most 300, none for redacted repositories) so ``duplicate_title``
also compares against items outside the window. A trusted heal issue's row
adds ``|heal=<fp12>[.<group12>]`` (the first 12 hex characters of its heal
fingerprint and red-main group, #12600), so a kept heal peer is compared by
heal identity rather than by its fixed title; older three-field rows still
parse and compare by title hash. A PR on an ``auto/`` head adds
``|auto=<12-hex>[|end=<ISO>]`` (a hash of its head kind, with numeric and
hex-SHA suffixes stripped, and its merge or close time, #12897), so a kept
peer of the same kind is a duplicate only while both were open; a row with no
``end=`` counts as still open. A deep-reviewed flagged item
left out at the model input size cap holds its repository's cursor at the
item's earliest in-window event (``state_update``), so the next run reviews it.

Fail open per repository: a listing or detail error marks the repository
``read_failed``. It keeps its old cursor (the next run re-reads the window)
and is listed under the report's Coverage gaps. A failed ``/user/repos``
falls back to the host repository alone. Log tails and the heal listing are
optional: their failure is counted, nothing else changes.

Transport: ``gh api`` with the retry and backoff shape of ``gh_api_json`` in
scripts/collect_workflow_logs.py. That helper accepts JSON objects only and
the listings here are arrays, so this module carries its own small wrapper.

Log lines (stable prefixes): ``ISSUE_PR_AUDIT_REPOS``, ``ISSUE_PR_AUDIT_CURSOR``,
``ISSUE_PR_AUDIT_API``, ``ISSUE_PR_AUDIT_REPO``, ``ISSUE_PR_AUDIT_PURGE``,
``ISSUE_PR_AUDIT_ACTIONS`` (#10515, counts only), ``ISSUE_PR_AUDIT_PRIVATE``
(#10730, counts only; the two private subcommands make no GitHub API call),
``ISSUE_PR_AUDIT_AUTOPILOT`` (#12684, outcome tokens and counts only).

Audit fix issues (#10602): ``collect`` also lists ``ai:audit-fix`` issues of
the host (``state=all``, at most ``AUDIT_FIX_LIST_MAX_PAGES`` = 10 pages, 1
call usually). ``classify`` copies the open ones and the trusted
``ai:audit-fix:v1`` markers (first body line, pipeline author only) into the
digest for ``scripts/issue_pr_audit_act.py``. A failed listing sets
``audit_fix_listing_ok`` false, and the act step lists again itself. The
state keeps ``filed_reports``: reports whose every plan was filed, already
had an issue or was tracked; ``purge`` treats them as processed.
Private repository names are printed redacted when the host repository is
public (D7), because the host's Actions logs are public too.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import json
import os
import random
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

STATE_VERSION = 1
STATE_PATH = "analysis/issue_pr_audit_state.json"
REPORT_GLOB = "issue-pr-audit-*.md"
REPORT_NAME_RE = re.compile(r"^issue-pr-audit-([0-9]{4}-[0-9]{2}-[0-9]{2})(-[0-9]+)?\.md$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
GRAPHQL_BATCH = 25
# GitHub's advisory Copilot reviewer check (#12896, AUD-002). Since 2027-01-01
# it fails on every PR (HTTP 422 custom_instructions_too_large), so a rollup can
# be red while every real check passed. scripts/pr_checks_lib.sh already leaves
# out a completed check run with exactly this name (#12823); effective_rollup
# applies the same exact-name, completed-only rule to the audit.
COPILOT_REVIEW_CHECK_NAME = "copilot-pull-request-reviewer"
# Check-run conclusions and status-context states that count as green when
# effective_rollup clears a Copilot-only red rollup. Anything else is not green.
_ROLLUP_GREEN_CHECK_CONCLUSIONS = ("SUCCESS", "NEUTRAL", "SKIPPED")
HEAL_LIST_MAX_PAGES = 5
TRUSTED_ASSOCIATIONS = ("OWNER", "MEMBER", "COLLABORATOR")
# Copied byte for byte from scripts/partial_delivery.py PR_MARKER_RE (AUD-003,
# #12101): this script imports only the standard library and is staged alone,
# so the pattern is duplicated; a test keeps the two copies identical.
PARTIAL_DELIVERY_PR_MARKER_RE = re.compile(r"^<!--[ \t]*ai:partial-delivery:v1[ \t]+issue=(\d+)[ \t]*-->$")
HARD_BLOCK_LABELS = ("ai:needs-human", "ai:scope-blocked", "ai:destructive-blocked")
# WIP-cap queue latch (#12465). The marker is copied byte for byte from
# PIPELINE_WIP_CAP_HOLD_MARKER in scripts/plan_base_ci_gate.sh, and the two
# patterns from is_plan / is_approved in PIPELINE_WIP_TRUSTED_JQ_DEFS there
# (jq's \z is Python's \Z). This script imports only the standard library and
# is staged alone, so they are duplicated; a test keeps the copies in sync.
AUDIT_WIP_CAP_HOLD_MARKER = "<!-- ai:pipeline-wip-cap-hold:v1 -->"
AUDIT_PLAN_COMMENT_RE = re.compile(r"(^|\n)\s*implementation\s+plan\b", re.IGNORECASE)
AUDIT_APPROVED_COMMENT_RE = re.compile(r"\A\s*/approved(\s|\Z)")
# A latch starting with this prefix means "waiting in a queue with a path to
# completion": counted under Coverage, never listed as blocked.
QUEUED_LATCH_PREFIX = "queued:"
WIP_CAP_QUEUED_LATCH = "queued:wip_cap"
# A WIP-cap queue entry older than ISSUE_PR_AUDIT_QUEUED_MAX_HOURS: blocked.
WIP_CAP_STALLED_LATCH = "stalled_queue:wip_cap"
NEVER_BLOCKED_LABEL = "ai:waiting-on-dependency"
# #12684: a plan autopilot that stopped auditing. Its status issue is a tracker
# (below) and its job is skipped, not failed, while a project is open, so
# nothing else reports the silence. collect flags the status issue (written by
# the pipeline login) when its ai:plan-autopilot-state:v1 last_audit_at is
# more than AUTOPILOT_SILENT_HOURS old, no ai:orchestrator-tracking issue was updated
# within AUTOPILOT_PROJECT_ACTIVE_HOURS and PLAN_AUTOPILOT_ENABLED is on (or
# unreadable); blocked_latch then latches it before the tracker exclusion.
# Constants, not settings (the issue asks for no new setting).
AUTOPILOT_STATUS_LABEL = "ai:plan-autopilot"
AUTOPILOT_TRACKING_LABEL = "ai:orchestrator-tracking"
AUTOPILOT_SILENT_LATCH = "autopilot_silent"
AUTOPILOT_SILENT_HOURS = 48
AUTOPILOT_PROJECT_ACTIVE_HOURS = 24
AUTOPILOT_SWITCH_VARIABLE = "PLAN_AUTOPILOT_ENABLED"
# A local variable in scripts/plan_autopilot.py (run_apply), so it cannot be
# imported; a test keeps the copy in sync.
AUTOPILOT_MAINTENANCE_PR_TITLE = "Plan autopilot: refresh, archive and sweep plans"
AUTOPILOT_HOLDERS_MAX = 5
# Outcomes counted under Coverage only (status not readable): never blocked.
AUTOPILOT_UNREADABLE_OUTCOMES = ("no_status_issue", "marker_unreadable", "parser_unavailable")
# Pipeline-owned parking labels (#10454): an open item that carries one of these
# is a tracker, never a blocked item. ISSUE_PR_AUDIT_TRACKER_LABELS replaces the
# list; "none" turns the exclusion off. ai:plan-autopilot (#12369) is the status
# issue the plan autopilot keeps open on purpose; ai:plan-decision issues stay
# blockable because they wait on a person.
TRACKER_PARKING_LABELS = (
	"ai:operator-step",
	"ai:retro",
	"ai:security-audit",
	"ai:auto-heal-source",
	"ai:consumer-health",
	"ai:provider-outage",
	"ai:heal-intake-queue",
	"ai:scheduled-validation-failed",
	"ai:plan-autopilot",
)
DEFAULT_BLOCKED_LABELS = (
	"ai:needs-human,ai:blocked,ai:scope-blocked,ai:destructive-blocked,ai:review-blocked,"
	"ai:implementation-failed,ai:plan-failed,ai:clarify-failed,ai:validation-failed,"
	"ai:final-ci-failed,ai:security-pass-failed,ai:integration-judge-failed"
)
FIX_TITLE_RE = re.compile(r"\b(fix|fixes|fixed|revert|hotfix)\b", re.IGNORECASE)
FAILED_LABEL_RE = re.compile(r"^ai:.+-failed$")
# AUD-004 (#12106): sink labels kept by design when a later run passes and the sink closes completed.
CLOSE_ON_SUCCESS_LABELS = ("ai:scheduled-validation-failed",)
# AUD-004 (#12464): a PR merged with this label at close merged with unmet acceptance checks.
ACCEPTANCE_UNMET_LABEL = "ai:acceptance-unmet"
# AUD-005 (#12596): the pre-push gate summary line written by write_summary in
# .claude/hooks/prepush_affected_tests.py (and its workflow-templates copy):
# "- Failures caused by this change: <n>". The "### Failures caused by this
# change" heading of the same summary does not match (no "- " and no ":<n>").
PREPUSH_CAUSED_FAILURES_LINE_RE = re.compile(r"^[ \t]*- Failures caused by this change:[ \t]*([0-9]{1,9})[ \t]*\r?$", re.MULTILINE)
# The "## Pre-push test gate" heading write_summary puts above that line. Text
# before it (for example issue-derived "Auto-decisions") is not searched.
PREPUSH_GATE_HEADING_RE = re.compile(r"^## Pre-push test gate[ \t]*\r?$", re.MULTILINE)
# Marker prefix of a review-loop follow-up issue (scripts/review_apply_fixes.sh).
UNREACHABLE_FOLLOWUP_MARKER = "<!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr="
# AUD-002 (#11924): whole-line body markers of issue-creating automations that
# carry no attribution label, as ``(automation, regex)`` pairs checked in order
# (the first match wins). Each regex matches one producer's exact marker line:
#   review-unreachable-followup  scripts/review_apply_fixes.sh (last body line)
#   unblock-judge                scripts/unblock_judge.sh fix-up issues
#   check-triage                 scripts/check_failure_triage.sh (first line)
#   ci-budget-watch              scripts/ci_budget_watch.py
#   security-audit               scripts/security_audit.sh and the review
#                                security pass advisories (same marker)
#   issue-pr-audit-fix           scripts/issue_pr_audit_act.py (first line,
#                                build_issue); fields copy AUDIT_FIX_MARKER_RE
#                                (AUD-002, #12800)
# Body text is untrusted, so creating_automation() honours these only for a
# trusted author (is_trusted_author). normalize_item matches them against the
# uncut body and keeps the first match in ``body_marker_automation``, because the
# review follow-up marker is the body's last line and long follow-ups exceed the
# BODY_MAX * 2 cut of ``body`` (which stays cut: AUD-006 relies on it).
AUTOMATION_BODY_MARKERS: tuple[tuple[str, re.Pattern[str]], ...] = (
	("review-unreachable-followup", re.compile(r"^<!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr=[1-9][0-9]{0,9} -->[ \t]*\r?$", re.MULTILINE)),
	("unblock-judge", re.compile(r"^<!-- ai:unblock-fixup:v1 item=[1-9][0-9]{0,9} round=[1-9][0-9]{0,9} -->[ \t]*\r?$", re.MULTILINE)),
	("check-triage", re.compile(r"^<!-- check-failure-triage:fp=[0-9a-f]{64} -->[ \t]*\r?$", re.MULTILINE)),
	("ci-budget-watch", re.compile(r"^<!-- ai:ci-budget:v1 kind=[^\r\n<>]{1,500} -->[ \t]*\r?$", re.MULTILINE)),
	("security-audit", re.compile(r"^<!-- ai:security-finding:[A-Za-z0-9][A-Za-z0-9._:-]{0,119} -->[ \t]*\r?$", re.MULTILINE)),
	("issue-pr-audit-fix", re.compile(r"^<!-- ai:audit-fix:v1 fp=[0-9a-f]{12} report=[0-9]{4}-[0-9]{2}-[0-9]{2} aud=AUD-[0-9]{3} -->[ \t]*\r?$", re.MULTILINE)),
)
CLASSIFICATION_LINE_RE = re.compile(r"^[ \t]*CLASSIFICATION:[ \t]*(.*?)[ \t]*$", re.MULTILINE)
# AUD-005 (#12468): the ai/plan-autopilot-<YYYYMMDD>-<sha7>[-2|-3] part copies
# MAINTENANCE_BRANCH_RE from scripts/plan_autopilot.py rather than importing it;
# autopilot PRs reuse one fixed title ("Plan autopilot: refresh, archive and sweep plans").
GENERATED_CHORE_REF_RE = re.compile(r"^(?:auto/(workflow-log-analysis-report|validation-selftest-status|issue-pr-audit-report)-[0-9]+-[0-9]+|ai/plan-autopilot-[0-9]{8}-[0-9a-f]{7}(?:-[23])?)$")
# Pipeline producer markers for creating_automation (AUD-005, #12099), copied
# rather than imported. A body marker counts only for a trusted author.
# CI budget watch issue marker (scripts/ci_budget_watch.py, budget_marker).
CI_BUDGET_ISSUE_MARKER = "<!-- ai:ci-budget:v1 "
# Plan-decision issue marker and label (AUD-005, #12468), copied from
# DECISION_MARKER_RE and DECISION_LABEL in scripts/plan_autopilot.py rather than
# imported. Anchored to a whole body line; honoured only for a trusted author.
AUDIT_PLAN_DECISION_MARKER_RE = re.compile(r"^<!-- ai:plan-decision:v1 plan=(docs/plans/[A-Za-z0-9._-]{1,200}\.md) -->[ \t]*\r?$", re.MULTILINE)
PLAN_DECISION_LABEL = "ai:plan-decision"
# #12895: the line decision_body in scripts/plan_autopilot.py writes when every
# question was auto-decided (copied, not imported; a test guards the drift).
# Such an issue waits on the pipeline, not on its owner.
PLAN_DECISION_NO_WAIT_LINE = "Waiting for you: none. The next audit applies these decisions."
PLAN_DECISION_UNAPPLIED_LATCH = "stalled_pipeline:plan-decision-unapplied"
# Unblock-judge fix-up issue marker (scripts/unblock_actions.py).
UNBLOCK_FIXUP_MARKER_PREFIX = "<!-- ai:unblock-fixup:v1 item="
# First body line of an unblock-judge follow-up issue (scripts/unblock_actions.py).
UNBLOCK_FOLLOWUP_FIRST_LINE_RE = re.compile(r"^Accepted with this follow-up by the unblock judge \(#[0-9]{1,10}\)\.")
# Eager orchestrator final PR heads (orchestrator/project-<n>).
ORCHESTRATOR_PROJECT_HEAD_RE = re.compile(r"^orchestrator/project-[0-9]{1,10}$")
# PR titles that one session-scoped producer reuses by design (AUD-005, #12099):
# the /deploy-activate runbooks (.claude/commands/deploy-activate.md and
# workflow-templates/.claude/commands/deploy-activate.md) open one
# "chore: activation log updates" PR per session, each for its own log file.
# duplicate_title skips two such PRs on known, different heads.
FIXED_SESSION_TITLES = ("chore: activation log updates",)
# Heal issue header lines (AUD-007, #11214), copied from scripts/workflow_failure_heal.py
# (MARKER_PREFIX, _HEAL_RED_MAIN_GROUP_MARKER_LINE_RE, parse_red_main_group_marker)
# rather than imported. Matched with fullmatch on the leading header lines only.
AUDIT_HEAL_HEADER_PREFIX = "<!-- workflow-failure-heal:"
AUDIT_HEAL_FP_LINE_RE = re.compile(r"<!-- workflow-failure-heal:fp=([0-9a-f]{64}) -->")
AUDIT_HEAL_RED_MAIN_GROUP_LINE_RE = re.compile(r"<!-- workflow-failure-heal:red-main-group=([0-9a-f]{64}) -->")
# Forward-merge PR heads (AUD-007): one fixed title by design.
FORWARD_MERGE_REF_RE = re.compile(r"^auto/forward-merge-stable-")
# AUD-003 (#12897): pipeline ``auto/`` heads of one kind reuse a fixed title by
# design (the consumer updater's ``auto/update-workflows-<release-sha-12>``).
# The kind strips trailing ``-<digits>`` and ``-<7-40 hex>`` segments, unlike
# creating_automation's slug, which keeps a hex release SHA and so differs
# per release. Same-kind PRs are duplicates only while both were open.
# The numeric (1-6 digits) and hex (7-40) suffix alternatives are disjoint so a
# PR-author-controlled head cannot trigger exponential backtracking; heads
# longer than AUTO_HEAD_MAX_LEN are not matched at all.
AUTO_HEAD_KIND_RE = re.compile(r"^auto/([a-z0-9-]+?)(?:-(?:[0-9]{1,6}|[0-9a-f]{7,40}))*$")
AUTO_HEAD_MAX_LEN = 200
# Stall-recovery and no-op/validation re-issues (scripts/orchestrate_poll_process.sh,
# the "**⚠️ Re-issued from #<n>**" footers) copy the original's title and body
# (AUD-004, #11991). Pattern copied from scripts/files_touched_scope_guard.py and
# scripts/plan_superseded_merged_pr.py rather than imported, but anchored to the
# footer line (optional bold/italic markers and the warning sign before it) so
# prose or a ">" quote that only mentions the phrase does not count.
AUDIT_REISSUE_FROM_RE = re.compile(r"^[ \t]*(?:[*_]{1,2})?(?:\u26a0\ufe0f?[ \t]*)?Re-issued from\s+#([1-9][0-9]{0,9})\b", re.MULTILINE)
# AUD-006 (#12675): an issue and the PR that implements it share a title. A PR
# body line "Refs|Closes|Fixes|Resolves #<n>" links issue <n>; only a bare "#<n>"
# counts (whitespace must come right before "#", so "owner/repo#<n>" does not
# match), and the trailing \b keeps "#12" from matching inside "#123".
AUDIT_PR_ISSUE_LINK_RE = re.compile(r"\b(?:refs|closes|fixes|resolves)[ \t]*:?[ \t]+#([1-9][0-9]{0,9})\b", re.IGNORECASE)
# AUD-006 (#12675): the implement PR head for issue <n>, matched as the whole ref.
# Not RELEASE_GATE_PR_HEAD_RE: that also accepts orchestrator/project-<n>, whose
# number is a tracking issue, not the implemented issue.
AUDIT_PR_ISSUE_HEAD_RE = re.compile(r"^ai/issue-([1-9][0-9]{0,9})$")
# Upper bound on the body links kept per PR (AUD-006, #12675).
AUDIT_PR_ISSUE_LINKS_MAX = 20
# Eager orchestrator integration PR heads (AUD-004 of issue-pr-audit-2026-12-06, #12102).
ORCHESTRATOR_INTEGRATION_REF_RE = re.compile(r"^orchestrator/project-[0-9]{1,10}$")
# Release-gate E2E fixtures (AUD-005, #10729), created under the pipeline token
# by .github/workflows/test-and-mark-stable.yml and closed by its cleanup.
# The label is set on the orchestrate fixture's tracking issue
# (tracking_labels=e2e-smoke-test) and on smoke / alt-model fixture PRs
# (.github/workflows/implement.yml). The orchestrator tracking title is
# model-written and may drop the smoke marker, so it is matched by its label,
# not its title.
RELEASE_GATE_FIXTURE_LABEL = "e2e-smoke-test"
# Fixture titles: "[E2E Smoke Test] ... (run N)", "[E2E Clarify Negative Test]
# ... (run N)", "[E2E Smoke Test alt-model] ... (run N)" and the orchestrate
# project text "[E2E Orchestrate Smoke N]". The "[Orchestrator] " prefix is the
# issue's suggestion; it is kept optional because it is not confirmed in the
# workflow (tracking titles are model-written).
RELEASE_GATE_FIXTURE_TITLE_RE = re.compile(r"^(\[Orchestrator\] )?\[E2E [A-Za-z -]+( [0-9]+)?\]")
# Run id shapes, as captured by the fixture reaper in scripts/auto_release_stable.sh.
RELEASE_GATE_FIXTURE_RUN_RE = re.compile(r"\(run [1-9][0-9]{4,19}\)|E2E Orchestrate Smoke [1-9][0-9]{4,19}")
# Orchestrator child body footer (.github/workflows/orchestrate.yml). Children
# carry neither the fixture label nor an E2E title, so they are found through
# their tracking issue.
RELEASE_GATE_TRACKING_REF_RE = re.compile(r"^[ \t]*- Tracking issue: #([0-9]{1,10})\b", re.MULTILINE)
# PR heads of fixture issues: `ai/issue-<n>`, and the orchestrate fixture's
# integration PR `orchestrator/project-<tracking>`, which the release-gate
# cleanup also closes unmerged (#10729 review).
RELEASE_GATE_PR_HEAD_RE = re.compile(r"^(?:ai/issue|orchestrator/project)-([0-9]{1,10})$")
RUN_URL_RE = re.compile(r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/actions/runs/([0-9]{1,20})")
SECRET_RE = re.compile(r"(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
UNTRUSTED_TAG_RE = re.compile(r"<(/?)untrusted_external_data", re.IGNORECASE)
RETRY_MARKERS = ("rate limit", "secondary rate", "timed out", "timeout", "502", "503", "504", "500", "connection reset", "eof")
TG_PART_LIMIT = 3900
TG_MAX_ITEMS = 50
TELEGRAM_TITLE_MAX = 60
COMMENT_MAX = 2000
BODY_MAX = 3000
TITLE_MAX = 200
LOG_TAIL_LINES = 200
LOG_TAIL_MAX_CHARS = 8000
MODEL_INPUT_MAX_BYTES = 600_000
EARLIER_REPORT_REF_RE = re.compile(r"^auto/issue-pr-audit-report-[0-9]+-[0-9]+$")
EARLIER_REPORT_ITEM_RE = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/(?:issues|pull)/[0-9]+|private:[0-9a-f]{8}#[0-9]+")
EARLIER_REPORT_LIST_PAGES = 3
EARLIER_REPORT_MAX_PRS = 3
EARLIER_REPORT_MAX_ITEMS = 300
RECENT_TITLE_DAYS = 7
RECENT_TITLE_MAX = 300
# Optional ``|heal=<fp12>[.<group12>]`` suffix on trusted heal rows (#12600),
# then optional ``|auto=<12-hex kind hash>[|end=<ISO>]`` on PRs with an ``auto/``
# head (#12897); ``end=`` is only accepted after ``auto=``.
RECENT_TITLE_RE = re.compile(
	r"^([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z)\|([0-9]{1,9})\|([0-9a-f]{12})"
	r"(?:\|heal=([0-9a-f]{12})(?:\.([0-9a-f]{12}))?)?"
	r"(?:\|auto=([0-9a-f]{12})(?:\|end=([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z))?)?$"
)
REPORT_HEADINGS = (
	"Executive Summary",
	"Coverage",
	"Unnecessary Items",
	"Incorrectly Resolved Items",
	"Blocked Items",
	"Fix Plans",
	"Observations",
	"Clean Items",
	"Metrics Appendix",
)
# Action contract (#10515, plan Phase 2): the optional "## Actions" section
# between "## Clean Items" and "## Metrics Appendix" holds one fenced json
# array; validate_actions turns it into actions.json. Nothing executes the
# actions in this phase.
CONSUMER_REPOS_PATH = ".github/ai/consumer_repos.json"
ACT_UNBLOCK_MARKER_PREFIXES = ("<!-- ai:unblock:v1 ", "<!-- ai:unblock-wait:v1 ")  # scripts/unblock_scan.py MARKER_PREFIXES
ACT_AUDIT_HOLD_MARKER_PREFIX = "<!-- ai:audit-hold:v1 "
ACT_UNBLOCK_FRESH_HOURS = 24
ACTION_KINDS = ("fix_issue", "operator_step", "approval_step", "report_only")
ACTION_CATEGORIES = (
	"pipeline_defect",
	"consumer_defect",
	"operator_action",
	"safety_gate",
	"product_decision",
	"in_progress",
	"not_blocked",
	"outside_pipeline",
)
ACTION_FIX_CATEGORIES = ("pipeline_defect", "consumer_defect")
ACTION_REASON_MAX = 300
ACTION_TITLE_MAX = 120
ACTION_INSTRUCTIONS_MAX = 1000
ACTION_PLACEHOLDER_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,43}_UNSET_OPERATOR_STEP$")
ACTION_AUD_RE = re.compile(r"^AUD-[0-9]{3}$")
ACTIONS_HEADING_RE = re.compile(r"^## +Actions\s*$")
# Audit fix issues (#10602): scripts/issue_pr_audit_act.py files them.
AUDIT_FIX_LABEL = "ai:audit-fix"
AUDIT_FIX_MARKER_RE = re.compile(r"^<!-- ai:audit-fix:v1 fp=([0-9a-f]{12}) report=([0-9]{4}-[0-9]{2}-[0-9]{2}) aud=(AUD-[0-9]{3}) -->$")
# 10 pages = 1000 issues: the state=all listing only grows (closed issues keep
# the label), and a listing cut at this cap files nothing (act step logs
# reason=listing_truncated with a ::warning::).
AUDIT_FIX_LIST_MAX_PAGES = 10
# Open audit fix issues written into the model input (newest first, the
# listing order); the rest are counted on one line. The dedupe markers and
# validate_actions keep the full set. Rendered before the budget loop, so
# the cap keeps a large open backlog from crowding out blocked items.
AUDIT_FIX_RENDER_MAX = 100
FILED_REPORTS_MAX = 120
ACTIONS_FENCE_RE = re.compile(r"^[ \t]*```[ \t]*json[ \t]*\n(.*?)^[ \t]*```[ \t]*$", re.M | re.S | re.I)


class ApiError(RuntimeError):
	"""A GitHub API call failed after its retries."""


# --- settings ------------------------------------------------------------------


def _env_int(env: dict[str, str], name: str, default: int, low: int = 0, high: int = 1_000_000) -> int:
	raw = (env.get(name) or "").strip()
	if not re.fullmatch(r"[0-9]{1,7}", raw):
		return default
	value = int(raw)
	return value if low <= value <= high else default


def _env_bool(env: dict[str, str], name: str, default: bool) -> bool:
	raw = (env.get(name) or "").strip().lower()
	if raw in ("true", "1", "yes", "on"):
		return True
	if raw in ("false", "0", "no", "off"):
		return False
	return default


def load_settings(env: dict[str, str] | None = None) -> dict[str, Any]:
	"""Every ``ISSUE_PR_AUDIT_*`` knob with its default; invalid values fall back.

	``ISSUE_PR_AUDIT_TRACKER_LABELS`` (#10454): empty means TRACKER_PARKING_LABELS
	(the default lives here, not only in the workflow), ``none`` means no
	tracker labels, anything else replaces the list.
	"""
	env = dict(os.environ if env is None else env)
	labels = env.get("ISSUE_PR_AUDIT_BLOCKED_LABELS") or DEFAULT_BLOCKED_LABELS
	tracker_raw = (env.get("ISSUE_PR_AUDIT_TRACKER_LABELS") or "").strip()
	if not tracker_raw:
		tracker_labels = TRACKER_PARKING_LABELS
	elif tracker_raw.lower() == "none":
		tracker_labels = ()
	else:
		# A separator-only value (",", ", ,") names no label: treat it as empty
		# (the built-in list), so only the explicit "none" turns exclusion off.
		tracker_labels = tuple(part for part in re.split(r"[,\s]+", tracker_raw) if part) or TRACKER_PARKING_LABELS
	exclude = env.get("ISSUE_PR_AUDIT_EXCLUDE_REPOS") or ""
	return {
		"initial_lookback_hours": _env_int(env, "ISSUE_PR_AUDIT_INITIAL_LOOKBACK_HOURS", 24, 1, 24 * 90),
		"max_window_days": _env_int(env, "ISSUE_PR_AUDIT_MAX_WINDOW_DAYS", 7, 1, 90),
		"exclude_repos": {item.lower() for item in re.split(r"[,\s]+", exclude) if REPO_RE.match(item)},
		"max_repos": _env_int(env, "ISSUE_PR_AUDIT_MAX_REPOS", 200, 1, 5000),
		"max_open_pages": _env_int(env, "ISSUE_PR_AUDIT_MAX_OPEN_PAGES", 5, 0, 100),
		"max_window_pages": _env_int(env, "ISSUE_PR_AUDIT_MAX_WINDOW_PAGES", 10, 1, 100),
		"max_detail_items": _env_int(env, "ISSUE_PR_AUDIT_MAX_DETAIL_ITEMS", 500, 0, 10000),
		"max_deep_items": _env_int(env, "ISSUE_PR_AUDIT_MAX_DEEP_ITEMS", 80, 0, 1000),
		"clean_sample": _env_int(env, "ISSUE_PR_AUDIT_CLEAN_SAMPLE", 10, 0, 500),
		"commits_flag": _env_int(env, "ISSUE_PR_AUDIT_COMMITS_FLAG", 8, 1, 10000),
		"stall_hours": _env_int(env, "ISSUE_PR_AUDIT_STALL_HOURS", 24, 1, 24 * 90),
		# #12465: a WIP-cap queue entry younger than this is queued, not
		# blocked; 0 turns the queue latch off (today's results).
		"queued_max_hours": _env_int(env, "ISSUE_PR_AUDIT_QUEUED_MAX_HOURS", 168, 0, 24 * 90),
		"blocked_labels": tuple(label for label in (part.strip() for part in labels.split(",")) if label),
		"max_blocked_logs": _env_int(env, "ISSUE_PR_AUDIT_MAX_BLOCKED_LOGS", 10, 0, 100),
		"tg_when_empty": _env_bool(env, "ISSUE_PR_AUDIT_TG_WHEN_EMPTY", False),
		"redact_private_in_public": _env_bool(env, "ISSUE_PR_AUDIT_REDACT_PRIVATE_IN_PUBLIC", True),
		"tracker_labels": tracker_labels,
	}


# --- time helpers --------------------------------------------------------------


def parse_time(value: Any) -> dt.datetime | None:
	if not isinstance(value, str) or not value:
		return None
	text = value.strip()
	if text.endswith(("Z", "z")):
		text = text[:-1] + "+00:00"
	try:
		parsed = dt.datetime.fromisoformat(text)
	except ValueError:
		return None
	if parsed.tzinfo is None:
		return None
	return parsed.astimezone(dt.timezone.utc)


def fmt_time(value: dt.datetime) -> str:
	return value.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_now() -> dt.datetime:
	return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def format_age(since: dt.datetime | None, now: dt.datetime) -> str:
	if since is None:
		return "age unknown"
	hours = max(int((now - since).total_seconds() // 3600), 0)
	days, rest = divmod(hours, 24)
	return f"{days}d {rest}h" if days else f"{rest}h"


# --- redaction -----------------------------------------------------------------


def repo_hash(repo: str) -> str:
	return hashlib.sha256(repo.lower().encode("utf-8")).hexdigest()[:8]


def should_redact(repo_meta: dict[str, Any], host_private: bool, settings: dict[str, Any]) -> bool:
	"""D7: a private repository's items are redacted in a public host's report."""
	return bool(repo_meta.get("private")) and not host_private and bool(settings["redact_private_in_public"]) and not repo_meta.get("host")


def repo_display(repo: str, redacted: bool) -> str:
	return f"private:{repo_hash(repo)}" if redacted else repo


def item_key(repo: str, number: int) -> str:
	return f"{repo}#{number}"


# --- act scope (#10515) ----------------------------------------------------------


def act_scope_repos(checkout: Path, host: str, log: Callable[[str], None] = print) -> list[str]:
	"""Repositories where the audit may act: the host plus ``.github/ai/consumer_repos.json``.

	Output: lowercased, deduplicated ``owner/repo`` strings, host first. A
	missing file, unreadable JSON or a non-list falls back to the host alone
	and logs one ``::warning::`` line naming only the reason. No API call.
	"""
	scope: list[str] = [host.lower()] if isinstance(host, str) and REPO_RE.match(host) else []
	reason = ""
	try:
		data = json.loads((checkout / CONSUMER_REPOS_PATH).read_text(encoding="utf-8"))
	except FileNotFoundError:
		reason = "missing"
		data = None
	except (OSError, ValueError, RecursionError):
		reason = "invalid"
		data = None
	if not reason and not isinstance(data, list):
		reason = "invalid"
	if reason:
		log(f"::warning::Issue/PR audit act scope is the host only (consumer_repos.json {reason}).")
		return scope
	for entry in data:
		name = entry.strip() if isinstance(entry, str) else ""
		if REPO_RE.match(name) and name.lower() not in scope:
			scope.append(name.lower())
	return scope


def _act_scope_set(raw: dict[str, Any]) -> set[str]:
	scope = raw.get("act_scope_repos")
	if not isinstance(scope, list):
		scope = [raw.get("host") or ""]
	return {entry.lower() for entry in scope if isinstance(entry, str) and entry}


def item_actionable(item: dict[str, Any], detail: dict[str, Any] | None, pipeline_login: str, now: dt.datetime) -> bool:
	"""Marker part of ``actionable`` (the caller checks ``act_scope``).

	Only comments by the pipeline login count (a collaborator cannot forge a
	marker). True when the item is open, and (a) it carries ``ai:needs-human``
	or no pipeline-login comment newer than 24 hours holds an unblock marker,
	and (b) the newest pipeline-login ``ai:audit-hold:v1`` marker, if any,
	carries ``state=``. Reads only the comments collect already fetched.
	"""
	if item.get("state") != "open":
		return False
	# Fail closed: without the pipeline login no unblock or hold marker can be
	# trusted, so the item's handling state is unknown.
	if not pipeline_login:
		return False
	trusted = [
		comment for comment in (detail or {}).get("comments") or []
		if isinstance(comment, dict) and comment.get("author") == pipeline_login and isinstance(comment.get("body"), str)
	]
	# A long comment keeps its trailing marker line in ``marker_tail``
	# (parse_detail_node); check it together with the cut body (#10515).
	trusted = [
		dict(comment, body=comment["body"] + "\n" + comment["marker_tail"])
		if isinstance(comment.get("marker_tail"), str) and comment["marker_tail"].startswith("<!-- ai:") and comment["marker_tail"] not in comment["body"]
		else comment
		for comment in trusted
	]
	trusted.sort(key=lambda comment: parse_time(comment.get("at")) or dt.datetime.min.replace(tzinfo=dt.timezone.utc))
	if "ai:needs-human" not in (item.get("labels") or []):
		fresh_floor = now - dt.timedelta(hours=ACT_UNBLOCK_FRESH_HOURS)
		for comment in trusted:
			stamp = parse_time(comment.get("at"))
			if stamp is not None and stamp >= fresh_floor and any(prefix in comment["body"] for prefix in ACT_UNBLOCK_MARKER_PREFIXES):
				return False
	holds = [comment for comment in trusted if ACT_AUDIT_HOLD_MARKER_PREFIX in comment["body"]]
	if holds:
		marker_lines = [line for line in holds[-1]["body"].splitlines() if ACT_AUDIT_HOLD_MARKER_PREFIX in line]
		if not marker_lines or " state=" not in marker_lines[-1]:
			return False
	return True


# --- plan autopilot marker (#12684) ----------------------------------------------

# Cache for _plan_autopilot_module: {"module": <module or None>} once loaded.
_PLAN_AUTOPILOT_MODULE_CACHE: dict[str, Any] = {}


def _plan_autopilot_module() -> Any:
	"""``scripts/plan_autopilot.py`` loaded once from this script's directory, or ``None``.

	The issue asks to import the state-marker parser instead of copying it.
	This script is otherwise staged alone (see the copied markers above), so
	the import is lazy and fails open: a missing file, an exception while
	loading or a missing name returns ``None`` and the repository is counted
	as ``parser_unavailable`` (never blocked). plan_autopilot.py imports only
	the standard library at module level.
	"""
	if "module" in _PLAN_AUTOPILOT_MODULE_CACHE:
		return _PLAN_AUTOPILOT_MODULE_CACHE["module"]
	module: Any = None
	try:
		import importlib.util

		path = Path(__file__).with_name("plan_autopilot.py")
		if path.is_file():
			spec = importlib.util.spec_from_file_location("plan_autopilot_for_issue_pr_audit", path)
			if spec is not None and spec.loader is not None:
				loaded = importlib.util.module_from_spec(spec)
				spec.loader.exec_module(loaded)
				if all(hasattr(loaded, name) for name in ("parse_state_marker", "STATE_MARKER_PREFIX", "MAINTENANCE_BRANCH_RE")):
					module = loaded
	except Exception:  # noqa: BLE001 - fail open: the audit must not depend on this module loading
		module = None
	_PLAN_AUTOPILOT_MODULE_CACHE["module"] = module
	return module


def _autopilot_marker_fields(body: str) -> tuple[str, str]:
	"""``(autopilot_marker, autopilot_last_audit_at)`` of a status issue body.

	``autopilot_marker`` is ``ok``, ``missing`` (no state marker),
	``unreadable`` (marker present, but no JSON object or no parseable
	``last_audit_at``) or ``parser_unavailable``.
	"""
	module = _plan_autopilot_module()
	if module is None:
		return "parser_unavailable", ""
	try:
		if str(module.STATE_MARKER_PREFIX) not in (body or ""):
			return "missing", ""
		data = module.parse_state_marker(body or "")
	except Exception:  # noqa: BLE001 - an imported parser error is an unreadable marker
		return "unreadable", ""
	last = parse_time(data.get("last_audit_at")) if isinstance(data, dict) else None
	if last is None:
		return "unreadable", ""
	return "ok", fmt_time(last)


# --- transport -----------------------------------------------------------------


class GhTransport:
	"""``gh api`` with bounded retries; counts calls for ``ISSUE_PR_AUDIT_API``."""

	def __init__(self, retries: int = 3, backoff: float = 2.0, sleep: Callable[[float], None] = time.sleep) -> None:
		self.retries = retries
		self.backoff = backoff
		self.sleep = sleep
		self.counts = {"rest": 0, "graphql": 0, "failed": 0}

	def _run(self, args: list[str], kind: str) -> str:
		last = ""
		for attempt in range(1, self.retries + 1):
			# Counted per attempt, so retries show up in the Metrics Appendix.
			self.counts[kind] += 1
			try:
				proc = subprocess.run(["gh", "api", *args], capture_output=True, text=True, timeout=120)
			except (OSError, subprocess.TimeoutExpired) as exc:
				last = type(exc).__name__
			else:
				if proc.returncode == 0:
					return proc.stdout
				last = (proc.stderr or proc.stdout or "").strip()
				if not any(marker in last.lower() for marker in RETRY_MARKERS):
					break
			if attempt < self.retries:
				self.sleep(self.backoff * attempt)
		self.counts["failed"] += 1
		# Never echo the response body: it may carry untrusted text.
		status = re.search(r"\bHTTP ([0-9]{3})\b", last)
		raise ApiError(f"gh_api_failed status={status.group(1) if status else 'unknown'}")

	def rest(self, endpoint: str) -> Any:
		text = self._run([endpoint, "-H", "Accept: application/vnd.github+json"], "rest")
		try:
			return json.loads(text) if text.strip() else None
		except ValueError as exc:
			self.counts["failed"] += 1
			raise ApiError("gh_api_failed status=invalid_json") from exc

	def raw(self, endpoint: str) -> str:
		# A job log carries ANSI codes; the runners' gh refuses it without the flag.
		return self._run([endpoint, "--allow-escape-sequences"], "rest")

	def graphql(self, query: str) -> dict[str, Any]:
		text = self._run(["graphql", "-f", f"query={query}"], "graphql")
		try:
			payload = json.loads(text)
		except ValueError as exc:
			self.counts["failed"] += 1
			raise ApiError("gh_api_failed status=invalid_json") from exc
		if not isinstance(payload, dict):
			raise ApiError("gh_api_failed status=invalid_json")
		return payload


def paginate(transport: Any, endpoint: str, max_pages: int, stop: Callable[[list[dict[str, Any]]], bool] | None = None) -> tuple[list[dict[str, Any]], bool]:
	"""Pages of a list endpoint. Returns ``(items, truncated)``."""
	items: list[dict[str, Any]] = []
	sep = "&" if "?" in endpoint else "?"
	for page in range(1, max_pages + 1):
		data = transport.rest(f"{endpoint}{sep}page={page}")
		if not isinstance(data, list):
			raise ApiError("gh_api_failed status=not_a_list")
		rows = [row for row in data if isinstance(row, dict)]
		items.extend(rows)
		if len(data) < 100:
			return items, False
		if stop is not None and stop(rows):
			return items, False
	return items, True


# --- discovery -----------------------------------------------------------------


def discover_repos(transport: Any, host: str, settings: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
	"""Every non-archived repository the token reaches, plus the host repository.

	Output: ``([{name, private, open_issues_count, has_issues, host}], stats)``.
	The host comes first; the rest are sorted by name and capped at
	``max_repos`` (``truncated`` counts the rest). On a listing failure only
	the host is returned with ``fallback=self``.
	"""
	stats = {"discovered": 0, "skipped_archived": 0, "excluded": 0, "truncated": 0, "fallback": ""}
	host_meta: dict[str, Any] = {"name": host, "private": None, "open_issues_count": None, "has_issues": True, "host": True}
	others: dict[str, dict[str, Any]] = {}
	try:
		rows, _ = paginate(transport, "user/repos?affiliation=owner,collaborator,organization_member&per_page=100", 50)
	except ApiError:
		stats["fallback"] = "self"
		rows = []
	for row in rows:
		name = row.get("full_name")
		if not isinstance(name, str) or not REPO_RE.match(name):
			continue
		stats["discovered"] += 1
		meta = {
			"name": name,
			"private": row.get("private") is True,
			"open_issues_count": row.get("open_issues_count") if isinstance(row.get("open_issues_count"), int) else None,
			"has_issues": row.get("has_issues") is not False,
			"host": False,
		}
		if name.lower() == host.lower():
			host_meta.update({key: meta[key] for key in ("private", "open_issues_count", "has_issues")})
			continue
		if row.get("archived") is True:
			stats["skipped_archived"] += 1
			continue
		if name.lower() in settings["exclude_repos"]:
			stats["excluded"] += 1
			continue
		others[name.lower()] = meta
	ordered = [others[key] for key in sorted(others)]
	room = max(settings["max_repos"] - 1, 0)
	stats["truncated"] = max(len(ordered) - room, 0)
	repos = [host_meta, *ordered[:room]]
	if host_meta["private"] is None:
		# Unknown host visibility counts as public, so redaction stays on.
		host_meta["private"] = False
	stats["audited"] = len(repos)
	return repos, stats


# --- items ---------------------------------------------------------------------


def normalize_item(repo: str, row: dict[str, Any]) -> dict[str, Any] | None:
	"""One REST issue or pull object to the fields the audit keeps."""
	number = row.get("number")
	if not isinstance(number, int):
		return None
	is_pr = isinstance(row.get("pull_request"), dict) or "head" in row
	merged_at = row.get("merged_at")
	if isinstance(row.get("pull_request"), dict):
		merged_at = row["pull_request"].get("merged_at", merged_at)
	user = row.get("user") if isinstance(row.get("user"), dict) else {}
	labels = [label.get("name") for label in row.get("labels") or [] if isinstance(label, dict) and isinstance(label.get("name"), str)]
	head = row.get("head") if isinstance(row.get("head"), dict) else {}
	body = row.get("body") if isinstance(row.get("body"), str) else ""
	item = {
		"repo": repo,
		"number": number,
		"url": row.get("html_url") if isinstance(row.get("html_url"), str) else f"https://github.com/{repo}/{'pull' if is_pr else 'issues'}/{number}",
		"title": row.get("title") if isinstance(row.get("title"), str) else "",
		"is_pr": is_pr,
		"state": row.get("state") if row.get("state") in ("open", "closed") else "open",
		"state_reason": row.get("state_reason") if isinstance(row.get("state_reason"), str) else "",
		"author": user.get("login") if isinstance(user.get("login"), str) else "",
		"author_association": row.get("author_association") if isinstance(row.get("author_association"), str) else "NONE",
		"created_at": row.get("created_at") or "",
		"updated_at": row.get("updated_at") or "",
		"closed_at": row.get("closed_at") or "",
		"merged_at": merged_at or "",
		"labels": sorted(set(labels)),
		"comments": row.get("comments") if isinstance(row.get("comments"), int) else 0,
		"head_ref": head.get("ref") if isinstance(head.get("ref"), str) else "",
		"body": body[:BODY_MAX * 2],
		# AUD-002 (#11924): matched on the uncut body; honoured only for a trusted, non-PR author.
		"body_marker_automation": next((name for name, marker_re in AUTOMATION_BODY_MARKERS if marker_re.search(body)), ""),
		# AUD-005 (#12468): the decision marker is the body's last line, so it is
		# matched on the uncut body; honoured only by _plan_decision_identity.
		"plan_decision_plan": _single_plan_decision_plan(body),
		# AUD-005 (#12596): the pre-push gate summary can sit past the BODY_MAX * 2
		# cut of a long implement PR body, so it is parsed from the uncut body;
		# honoured only by _acceptance_unmet_exempt.
		"prepush_caused_failures": _caused_failure_count(body),
		# AUD-006 (#12675): issue numbers a PR body links (Refs/Closes/Fixes/Resolves
		# #<n>), parsed from the uncut body because the link line of a long implement
		# PR body can sit past the BODY_MAX * 2 cut; [] for issues. Honoured only
		# by _own_pr_issue_numbers (trusted author, not a redacted repository).
		"pr_issue_links": _pr_issue_links(body) if is_pr else [],
	}
	if not is_pr and AUTOPILOT_STATUS_LABEL in item["labels"]:
		# #12684: the state marker is the body's last line, after a table of up
		# to 200 rows, so it is parsed from the uncut body. Honoured only by
		# evaluate_autopilot, on an issue written by the pipeline login.
		item["autopilot_marker"], item["autopilot_last_audit_at"] = _autopilot_marker_fields(body)
	return item


def _pr_issue_links(body: str) -> list[int]:
	"""The first ``AUDIT_PR_ISSUE_LINKS_MAX`` distinct issue numbers linked by ``AUDIT_PR_ISSUE_LINK_RE``, in body order, then sorted (AUD-006, #12675).

	The cap is applied in body order, not numeric order, so a long list of
	older links cannot push out the (usually newest, largest) implemented issue.
	"""
	distinct = dict.fromkeys(int(number) for number in AUDIT_PR_ISSUE_LINK_RE.findall(body or ""))
	return sorted(list(distinct)[:AUDIT_PR_ISSUE_LINKS_MAX])


def _single_plan_decision_plan(body: str) -> str:
	"""The ``plan=`` path when every ``ai:plan-decision:v1`` marker line names the same plan, else ``""``."""
	plans = set(AUDIT_PLAN_DECISION_MARKER_RE.findall(body or ""))
	return next(iter(plans)) if len(plans) == 1 else ""


def _caused_failure_count(body: str) -> int | None:
	"""Largest ``- Failures caused by this change: <n>`` count in ``body``, else ``None`` (AUD-005, #12596).

	The largest count wins, so one non-zero gate summary among several keeps
	the PR flagged (fails toward flagging). Only the text after the first
	``## Pre-push test gate`` heading is searched, so a quoted line earlier in
	the body cannot stand in for a missing gate summary; without that heading
	the whole body is searched.
	"""
	text = body or ""
	heading = PREPUSH_GATE_HEADING_RE.search(text)
	if heading:
		text = text[heading.end():]
	counts = [int(value) for value in PREPUSH_CAUSED_FAILURES_LINE_RE.findall(text)]
	return max(counts) if counts else None


def resolve_cursor(state: dict[str, Any], key: str, now: dt.datetime, settings: dict[str, Any]) -> tuple[dt.datetime, bool, str]:
	"""``(cursor, clamped, source)``: stored cursor, else ``now - lookback``; clamped to the max window."""
	entry = (state.get("repos") or {}).get(key) if isinstance(state.get("repos"), dict) else None
	cursor = parse_time(entry.get("cursor")) if isinstance(entry, dict) else None
	source = "state"
	if cursor is None or cursor > now:
		cursor = now - dt.timedelta(hours=settings["initial_lookback_hours"])
		source = "initial"
	floor = now - dt.timedelta(days=settings["max_window_days"])
	if cursor < floor:
		return floor, True, source
	return cursor, False, source


def list_window(transport: Any, repo: dict[str, Any], cursor: dt.datetime, settings: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
	"""Items updated since ``cursor``; second value: the next cursor when the listing was capped."""
	name = repo["name"]
	since = fmt_time(cursor)
	if repo.get("has_issues", True):
		rows, truncated = paginate(transport, f"repos/{name}/issues?state=all&since={since}&sort=updated&direction=asc&per_page=100", settings["max_window_pages"])
	else:
		def older(rows: list[dict[str, Any]]) -> bool:
			stamps = [parse_time(row.get("updated_at")) for row in rows]
			return any(stamp is not None and stamp < cursor for stamp in stamps)

		rows, truncated = paginate(transport, f"repos/{name}/pulls?state=all&sort=updated&direction=desc&per_page=100", settings["max_window_pages"], older)
		rows = [row for row in rows if (parse_time(row.get("updated_at")) or cursor) >= cursor]
	items = [item for item in (normalize_item(name, row) for row in rows) if item]
	partial_cursor = None
	if truncated and repo.get("has_issues", True) and items:
		# Ascending order: the last item read is where the next run resumes.
		partial_cursor = max((item["updated_at"] for item in items if parse_time(item["updated_at"])), default=None)
	elif truncated:
		# Descending PR listing: the unread items are the oldest ones, so the
		# cursor stays where it was (overlap, never a gap; the clamp bounds it).
		partial_cursor = since
	return items, partial_cursor


def list_open(transport: Any, repo: dict[str, Any], settings: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
	"""Open items for blocked detection: ``(items, truncated)``.

	A repository with issues disabled answers 410 on the issues endpoint, so
	its open pull requests are listed through ``pulls?state=open`` instead.
	"""
	if repo.get("open_issues_count") == 0:
		return [], False
	if settings["max_open_pages"] == 0:
		# Nothing was read, so the snapshot is not complete: classify keeps
		# the repository's known blocked entries instead of dropping them.
		return [], True
	kind = "issues" if repo.get("has_issues", True) else "pulls"
	rows, truncated = paginate(transport, f"repos/{repo['name']}/{kind}?state=open&per_page=100", settings["max_open_pages"])
	return [item for item in (normalize_item(repo["name"], row) for row in rows) if item], truncated


# --- GraphQL details -----------------------------------------------------------

_DETAIL_FIELDS = """
      __typename
      ... on PullRequest {
        changedFiles additions deletions mergeable headRefName
        commits { totalCount }
        reviews { totalCount }
        statusRollup: commits(last: 1) { nodes { commit { statusCheckRollup { state contexts(first: 100) { pageInfo { hasNextPage } nodes { __typename ... on CheckRun { name status conclusion } ... on StatusContext { context state } } } } } } }
        closingIssuesReferences(first: 5) { nodes { number } }
        timelineItems(last: 40, itemTypes: [REOPENED_EVENT, CLOSED_EVENT, MERGED_EVENT, LABELED_EVENT, UNLABELED_EVENT, CROSS_REFERENCED_EVENT]) {
          nodes {
            __typename
            ... on ReopenedEvent { createdAt }
            ... on ClosedEvent { createdAt closer { __typename } }
            ... on MergedEvent { createdAt }
            ... on LabeledEvent { createdAt label { name } }
            ... on UnlabeledEvent { createdAt label { name } }
            ... on CrossReferencedEvent { createdAt source { __typename ... on Issue { number title createdAt url } ... on PullRequest { number title createdAt url } } }
          }
        }
        comments(last: 5) { nodes { authorAssociation createdAt body author { login } } }
      }
      ... on Issue {
        issueTimelineItems: timelineItems(last: 40, itemTypes: [REOPENED_EVENT, CLOSED_EVENT, LABELED_EVENT, UNLABELED_EVENT, CROSS_REFERENCED_EVENT]) {
          nodes {
            __typename
            ... on ReopenedEvent { createdAt }
            ... on ClosedEvent { createdAt closer { __typename } }
            ... on LabeledEvent { createdAt label { name } }
            ... on UnlabeledEvent { createdAt label { name } }
            ... on CrossReferencedEvent { createdAt source { __typename ... on Issue { number title createdAt url } ... on PullRequest { number title createdAt url } } }
          }
        }
        comments(last: 5) { nodes { authorAssociation createdAt body author { login } } }
      }
"""
# IssueOrPullRequest is a union: every field except __typename sits inside a
# type fragment, and MERGED_EVENT exists only on pull request timelines. The
# Issue timeline is aliased (issueTimelineItems) so the two selections never
# need to merge; parse_detail_node reads either.


def build_detail_query(keys: list[str]) -> str:
	"""One aliased query for up to 25 ``owner/repo#n`` keys (aliases ``i0``…)."""
	parts = []
	for index, key in enumerate(keys):
		repo, number = key.rsplit("#", 1)
		owner, name = repo.split("/", 1)
		if not REPO_RE.match(repo) or not number.isdigit():
			raise ValueError(f"invalid item key {key!r}")
		parts.append(
			f"  i{index}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{\n"
			f"    issueOrPullRequest(number: {int(number)}) {{{_DETAIL_FIELDS}    }}\n  }}"
		)
	return "query {\n" + "\n".join(parts) + "\n}"


def effective_rollup(rollup_node: Any) -> str:
	"""The check-rollup state the audit acts on (#12896, AUD-002).

	Returns ``SUCCESS`` only when all hold: the raw state is ``FAILURE`` or
	``ERROR``; the ``contexts`` list was read in full (``hasNextPage`` is
	false); at least one context fails and every failing context is a
	completed ``CheckRun`` named exactly ``COPILOT_REVIEW_CHECK_NAME``; and
	every other context is green (a completed check run concluding
	``SUCCESS``/``NEUTRAL``/``SKIPPED``, or a ``SUCCESS`` status context).
	Otherwise it returns the raw state: a pending check, an unknown node type,
	missing fields or a cut-short list fail closed to today's flag. Pure and
	never raises.
	"""
	if not isinstance(rollup_node, dict):
		return ""
	raw = rollup_node.get("state")
	raw = raw if isinstance(raw, str) else ""
	if raw not in ("FAILURE", "ERROR"):
		return raw
	contexts = rollup_node.get("contexts")
	if not isinstance(contexts, dict):
		return raw
	page_info = contexts.get("pageInfo")
	if not isinstance(page_info, dict) or page_info.get("hasNextPage") is not False:
		return raw
	nodes = contexts.get("nodes")
	if not isinstance(nodes, list):
		return raw
	copilot_failures = 0
	for context in nodes:
		if not isinstance(context, dict):
			return raw
		kind = context.get("__typename")
		if kind == "CheckRun":
			if context.get("status") != "COMPLETED":
				return raw
			conclusion = context.get("conclusion")
			if not isinstance(conclusion, str) or not conclusion:
				return raw
			if conclusion in _ROLLUP_GREEN_CHECK_CONCLUSIONS:
				continue
			if context.get("name") == COPILOT_REVIEW_CHECK_NAME:
				copilot_failures += 1
				continue
			return raw
		if kind == "StatusContext":
			if context.get("state") == "SUCCESS":
				continue
			return raw
		return raw
	return "SUCCESS" if copilot_failures else raw


def _rollup_for_signals(detail: dict[str, Any] | None) -> str:
	"""The rollup the signals read: ``rollup_effective`` when parsed, else the raw ``rollup`` (#12896)."""
	detail = detail or {}
	if "rollup_effective" in detail:
		return detail.get("rollup_effective") or ""
	return detail.get("rollup") or ""


def parse_detail_node(node: Any) -> dict[str, Any] | None:
	if not isinstance(node, dict):
		return None
	detail: dict[str, Any] = {"type": node.get("__typename") or ""}
	if detail["type"] == "PullRequest":
		rollup = None
		rollup_node: Any = None
		for commit_node in ((node.get("statusRollup") or {}).get("nodes") or []):
			rollup_node = ((commit_node or {}).get("commit") or {}).get("statusCheckRollup") or {}
			rollup = rollup_node.get("state")
		detail.update({
			"changed_files": node.get("changedFiles") if isinstance(node.get("changedFiles"), int) else None,
			"additions": node.get("additions"),
			"deletions": node.get("deletions"),
			"commits": ((node.get("commits") or {}).get("totalCount")),
			"reviews": ((node.get("reviews") or {}).get("totalCount")),
			"mergeable": node.get("mergeable") or "",
			"rollup": rollup or "",
			"rollup_effective": effective_rollup(rollup_node) or "",
			"head_ref": node.get("headRefName") or "",
			"closing_issues": [n.get("number") for n in ((node.get("closingIssuesReferences") or {}).get("nodes") or []) if isinstance(n, dict)],
		})
	events = []
	for event in ((node.get("timelineItems") or node.get("issueTimelineItems") or {}).get("nodes") or []):
		if not isinstance(event, dict):
			continue
		entry = {"type": event.get("__typename") or "", "at": event.get("createdAt") or ""}
		if isinstance(event.get("label"), dict):
			entry["label"] = event["label"].get("name") or ""
		if isinstance(event.get("closer"), dict):
			entry["closer"] = event["closer"].get("__typename") or ""
		source = event.get("source")
		if isinstance(source, dict):
			entry["source"] = {
				"type": source.get("__typename") or "",
				"title": source.get("title") or "",
				"created_at": source.get("createdAt") or "",
				"url": source.get("url") or "",
			}
		events.append(entry)
	detail["events"] = events
	comments = []
	for comment in ((node.get("comments") or {}).get("nodes") or []):
		if not isinstance(comment, dict):
			continue
		full_comment_body = comment.get("body") or ""
		# #10515: pipeline markers sit on the comment's last non-empty line
		# (scripts/unblock_scan.py), which the COMMENT_MAX cut drops on long
		# bodies; item_actionable reads the kept line from ``marker_tail``.
		full_comment_lines = [line.strip() for line in full_comment_body.splitlines() if line.strip()] if len(full_comment_body) > COMMENT_MAX else []
		comments.append({
			"author": ((comment.get("author") or {}).get("login") or ""),
			"association": comment.get("authorAssociation") or "NONE",
			"at": comment.get("createdAt") or "",
			"body": full_comment_body[:COMMENT_MAX],
			"marker_tail": full_comment_lines[-1][:COMMENT_MAX] if full_comment_lines else "",
		})
	detail["comments"] = comments
	return detail


def fetch_details(transport: Any, keys: list[str]) -> tuple[dict[str, dict[str, Any]], set[str]]:
	"""``ceil(len(keys) / 25)`` GraphQL calls (plus one per repository of a failed
	multi-repository batch). Returns ``(details, failed_repos)``."""
	details: dict[str, dict[str, Any]] = {}
	failed: set[str] = set()
	queue = [keys[start:start + GRAPHQL_BATCH] for start in range(0, len(keys), GRAPHQL_BATCH)]
	while queue:
		batch = queue.pop(0)
		try:
			payload = transport.graphql(build_detail_query(batch))
		except ApiError:
			repos = list(dict.fromkeys(key.rsplit("#", 1)[0] for key in batch))
			if len(repos) > 1:
				# One repository's error (NOT_FOUND, SAML) must not fail the
				# others: retry the batch once per repository.
				queue.extend([key for key in batch if key.rsplit("#", 1)[0] == repo] for repo in repos)
				continue
			failed.update(repos)
			continue
		data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
		for index, key in enumerate(batch):
			repo_node = data.get(f"i{index}")
			node = repo_node.get("issueOrPullRequest") if isinstance(repo_node, dict) else None
			parsed = parse_detail_node(node)
			if parsed is not None:
				details[key] = parsed
	return details, failed


# --- attribution and rules -----------------------------------------------------


def is_trusted_author(login: str, association: str, pipeline_login: str) -> bool:
	return association in TRUSTED_ASSOCIATIONS or (bool(pipeline_login) and login == pipeline_login)


def audit_fix_entries(rows: list[dict[str, Any]], pipeline_login: str) -> list[dict[str, Any]]:
	"""``ai:audit-fix`` listing rows -> ``{number, url, title, state, fp}`` (#10602).

	``fp`` is set only from a first body line matching ``AUDIT_FIX_MARKER_RE``
	on an issue the pipeline login opened, so a marker someone else wrote
	cannot suppress a filing. Pull requests are skipped.
	"""
	entries: list[dict[str, Any]] = []
	for row in rows:
		if not isinstance(row, dict) or "pull_request" in row or not isinstance(row.get("number"), int):
			continue
		author = (row.get("user") or {}).get("login") if isinstance(row.get("user"), dict) else ""
		first_line = (row.get("body") or "").replace("\r\n", "\n").split("\n", 1)[0].strip() if isinstance(row.get("body"), str) else ""
		match = AUDIT_FIX_MARKER_RE.match(first_line)
		fp = match.group(1) if match and pipeline_login and author == pipeline_login else ""
		entries.append({
			"number": row["number"],
			"url": row.get("html_url") if isinstance(row.get("html_url"), str) else "",
			"title": (row.get("title") or "")[:TITLE_MAX] if isinstance(row.get("title"), str) else "",
			"state": "open" if row.get("state") == "open" else "closed",
			"fp": fp,
		})
	return entries


def creating_automation(item: dict[str, Any], detail: dict[str, Any] | None, pipeline_login: str = "", *, body_markers: bool = True) -> str:
	"""Which automation created the item, inferred from branch, labels and markers; ``""`` for a person.

	AUD-002 (#11924): an issue whose body carries one of AUTOMATION_BODY_MARKERS
	is attributed to that automation only when its author is trusted (the
	pipeline login or a TRUSTED_ASSOCIATIONS association), because body text is
	untrusted. Branch, orchestrator and heal attribution are checked first.

	``body_markers=False`` skips the pipeline producer body markers (#12099) and
	the ``ai-orchestrator-provenance`` body text (AUD-003 #12807), so a redacted
	item's body cannot shape its public signals, clean category or automation
	category (D7).
	"""
	head = (detail or {}).get("head_ref") or item.get("head_ref") or ""
	labels = set(item.get("labels") or [])
	body = item.get("body") or ""
	if head.startswith("ai/issue-"):
		return "ai-implement"
	match = re.match(r"^auto/([a-z0-9-]+?)(?:-[0-9]+)*$", head)
	if head.startswith("auto/"):
		return f"auto:{match.group(1) if match else 'branch'}"
	if ORCHESTRATOR_PROJECT_HEAD_RE.fullmatch(head):
		return "orchestrator"
	if (body_markers and "ai-orchestrator-provenance" in body) or "ai:orchestrator-managed" in labels or "ai:orchestrator-tracking" in labels:
		return "orchestrator"
	if "ai:workflow-heal" in labels:
		heal = re.search(r"source=([a-z0-9_-]{1,40})", body)
		return f"workflow-heal:{heal.group(1)}" if heal else "workflow-heal"
	if item.get("author", "").endswith("[bot]"):
		return item["author"]
	# Pipeline producer markers (AUD-002 #11924, AUD-005 #12099). The markers are
	# public text, so they count only on an issue by a trusted author, only as a
	# whole line (AUTOMATION_BODY_MARKERS) or the unblock follow-up first line.
	if body_markers and not item.get("is_pr") \
		and is_trusted_author(item.get("author", ""), item.get("author_association", ""), pipeline_login or ""):
		known_marker_automations = {name for name, _ in AUTOMATION_BODY_MARKERS}
		uncut_marker_automation = item.get("body_marker_automation")
		if isinstance(uncut_marker_automation, str) and uncut_marker_automation in known_marker_automations:
			return uncut_marker_automation
		for marker_automation, marker_re in AUTOMATION_BODY_MARKERS:
			if marker_re.search(body):
				return marker_automation
		first_line = body.replace("\r\n", "\n").split("\n", 1)[0]
		if UNBLOCK_FOLLOWUP_FIRST_LINE_RE.match(first_line):
			return "unblock-judge"
	return ""


# AUD-003 (#12807): the only creating-automation values a redacted (private)
# item shows in a public report. ``unknown`` is the fail-closed fallback, so no
# branch slug, heal source, bot login or body-marker name leaves the redaction.
REDACTED_AUTOMATION_CATEGORIES = ("ai-implement", "orchestrator", "workflow-heal", "auto", "bot", "person", "unknown")


def redacted_automation_category(automation: str) -> str:
	"""Map a ``creating_automation`` value onto REDACTED_AUTOMATION_CATEGORIES (AUD-003 #12807)."""
	if not isinstance(automation, str):
		return "unknown"
	if automation == "":
		return "person"
	if automation in ("ai-implement", "orchestrator"):
		return automation
	if automation == "workflow-heal" or automation.startswith("workflow-heal:"):
		return "workflow-heal"
	if automation.startswith("auto:"):
		return "auto"
	if automation.endswith("[bot]"):
		return "bot"
	return "unknown"


def normalize_title(title: str) -> str:
	text = re.sub(r"[^a-z0-9]+", " ", (title or "").lower())
	return re.sub(r"\s+", " ", text).strip()


def title_hash(title_key: str) -> str:
	return hashlib.sha256(title_key.encode("utf-8")).hexdigest()[:12]


# Normalized keys and state-peer hashes of FIXED_SESSION_TITLES (#12099).
FIXED_SESSION_TITLE_KEYS = frozenset(normalize_title(title) for title in FIXED_SESSION_TITLES)
FIXED_SESSION_TITLE_HASHES = frozenset(title_hash(key) for key in FIXED_SESSION_TITLE_KEYS)


def recent_title_peers(entry: Any) -> list[dict[str, Any]]:
	"""``duplicate_title`` peers kept in the state (``recent_titles``) for items
	created in the last RECENT_TITLE_DAYS that may be outside this window.
	Each entry is ``<created ISO>|<number>|<title hash>``: no title text. A
	trusted heal row adds ``|heal=<fp12>[.<group12>]`` (#12600), read back as
	``heal_fp`` and ``heal_group``. A PR on an ``auto/`` head adds
	``|auto=<kind hash>[|end=<ISO>]`` (#12897), read back as ``auto_hash`` and
	``ended_at``."""
	peers: list[dict[str, Any]] = []
	for raw in (entry.get("recent_titles") if isinstance(entry, dict) and isinstance(entry.get("recent_titles"), list) else []):
		match = RECENT_TITLE_RE.match(raw) if isinstance(raw, str) else None
		if match:
			peer = {"created_at": match.group(1), "number": int(match.group(2)), "title_hash": match.group(3)}
			if match.group(4):
				peer["heal_fp"] = match.group(4)
				if match.group(5):
					peer["heal_group"] = match.group(5)
			if match.group(6):
				peer["auto_hash"] = match.group(6)
				if match.group(7):
					peer["ended_at"] = match.group(7)
			peers.append(peer)
	return peers


def _recent_title_row(created: str, number: int, digest: str, heal_fp: str, heal_group: str, auto_hash: str = "", ended_at: str = "") -> str:
	row = f"{created}|{number}|{digest}"
	if heal_fp:
		row += f"|heal={heal_fp}" + (f".{heal_group}" if heal_group else "")
	if auto_hash:
		row += f"|auto={auto_hash}" + (f"|end={ended_at}" if ended_at else "")
	return row


def _auto_head_kind(head: str) -> str:
	"""The kind of a pipeline ``auto/`` head (AUTO_HEAD_KIND_RE, #12897);
	``""`` when it is not an ``auto/`` head, does not fit the pattern or is
	longer than AUTO_HEAD_MAX_LEN, so such heads keep the title comparison."""
	if not isinstance(head, str) or not head.startswith("auto/") or len(head) > AUTO_HEAD_MAX_LEN:
		return ""
	match = AUTO_HEAD_KIND_RE.match(head)
	return match.group(1) if match else ""


def _auto_kind_hash(kind: str) -> str:
	"""The 12-hex hash of an ``auto/`` head kind kept in ``recent_titles`` (no branch text)."""
	return title_hash(f"auto:{kind}")


def next_recent_titles(old_peers: list[dict[str, Any]], items: list[dict[str, Any]], now: dt.datetime, settings: dict[str, Any] | None = None) -> list[str]:
	"""Merge this run's items into the kept peers; drop entries older than the
	7-day comparison window and keep the newest RECENT_TITLE_MAX.

	With ``settings``, a trusted heal issue (``_heal_identity``) also keeps the
	short form of its heal identity (#12600), and a PR on an ``auto/`` head
	keeps its head-kind hash and, once closed, its merge or close time
	(#12897); without it, rows are written as before."""
	floor = now - dt.timedelta(days=RECENT_TITLE_DAYS)
	by_number = {
		peer["number"]: (peer["created_at"], peer["title_hash"], peer.get("heal_fp", ""), peer.get("heal_group", ""), peer.get("auto_hash", ""), peer.get("ended_at", ""))
		for peer in old_peers
	}
	head_refs = (settings.get("peer_head_refs") or {}) if settings is not None else {}
	for item in items:
		key = normalize_title(item.get("title", ""))
		created = parse_time(item.get("created_at"))
		if key and created is not None and isinstance(item.get("number"), int):
			heal = _heal_identity(item, settings) if settings is not None else None
			heal_fp, heal_group = _heal_identity_short(heal) if heal is not None else ("", "")
			auto_hash = ended_at = ""
			if settings is not None and item.get("is_pr"):
				item_head_ref = item.get("head_ref") or head_refs.get(item["number"], "")
				kind = _auto_head_kind(item_head_ref)
				if kind:
					auto_hash = _auto_kind_hash(kind)
				elif not item_head_ref and item["number"] in by_number:
					# No head ref this run (detail cap or failed read): keep the stored kind.
					auto_hash = by_number[item["number"]][4]
				if auto_hash:
					# An open (or reopened) PR has no end: the row counts as still open.
					end = (parse_time(item.get("merged_at")) or parse_time(item.get("closed_at"))) if item.get("state") == "closed" else None
					ended_at = fmt_time(end) if end is not None else ""
			by_number[item["number"]] = (fmt_time(created), title_hash(key), heal_fp, heal_group, auto_hash, ended_at)
	rows = sorted(((created, number, *fields) for number, (created, *fields) in by_number.items() if (parse_time(created) or floor - dt.timedelta(seconds=1)) >= floor), reverse=True)
	return [_recent_title_row(*row) for row in rows[:RECENT_TITLE_MAX]]


def reopened_since(detail: dict[str, Any] | None, cursor: dt.datetime) -> bool:
	"""A ReopenedEvent at or after ``cursor`` (an older item reopened in the window)."""
	return any(
		event.get("type") == "ReopenedEvent" and (parse_time(event.get("at")) or cursor - dt.timedelta(seconds=1)) >= cursor
		for event in (detail or {}).get("events") or []
	)


def in_window(item: dict[str, Any], cursor: dt.datetime) -> bool:
	"""Closed, merged or created since ``cursor`` (only these get tier-1 / deep review)."""
	for field in ("created_at", "closed_at", "merged_at"):
		stamp = parse_time(item.get(field))
		if stamp is not None and stamp >= cursor:
			return True
	return False


def labels_at_close(labels: set[str], events: list[dict[str, Any]], closed_at: dt.datetime | None) -> set[str]:
	"""The label set when the item closed: label events after ``closed_at`` are undone, newest first."""
	result = set(labels)
	if closed_at is None:
		return result
	later = [event for event in events if event.get("type") in ("LabeledEvent", "UnlabeledEvent") and (parse_time(event.get("at")) or closed_at) > closed_at]
	for event in sorted(later, key=lambda event: event.get("at") or "", reverse=True):
		if event.get("type") == "LabeledEvent":
			result.discard(event.get("label") or "")
		elif event.get("label"):
			result.add(event["label"])
	return result


def _release_gate_fixture_marked(item: dict[str, Any], settings: dict[str, Any]) -> bool:
	"""The item's own fixture markers: pipeline-login author plus the label, or an E2E title with a run id."""
	pipeline_login = settings.get("pipeline_login") or ""
	if not pipeline_login or item.get("author") != pipeline_login:
		return False
	if RELEASE_GATE_FIXTURE_LABEL in (item.get("labels") or []):
		return True
	title = item.get("title") or ""
	return bool(RELEASE_GATE_FIXTURE_TITLE_RE.match(title) and RELEASE_GATE_FIXTURE_RUN_RE.search(title))


def release_gate_fixture(item: dict[str, Any], detail: dict[str, Any] | None, settings: dict[str, Any]) -> bool:
	"""A release-gate E2E fixture created by the pipeline login (AUD-005, #10729).

	Beyond the item's own markers, ``settings["release_gate_fixture_issues"]``
	(built per repository by ``classify`` from collected peers; no API calls)
	adds orchestrator fixture children (``- Tracking issue: #N`` footer) and
	pull requests on ``ai/issue-<n>`` or ``orchestrator/project-<n>`` heads of
	fixture issues.
	"""
	if _release_gate_fixture_marked(item, settings):
		return True
	pipeline_login = settings.get("pipeline_login") or ""
	fixture_issues = settings.get("release_gate_fixture_issues") or frozenset()
	if not pipeline_login or item.get("author") != pipeline_login or not fixture_issues:
		return False
	if item.get("is_pr"):
		head = (detail or {}).get("head_ref") or item.get("head_ref") or ""
		match = RELEASE_GATE_PR_HEAD_RE.match(head)
		return bool(match) and int(match.group(1)) in fixture_issues
	if "ai:orchestrator-managed" not in (item.get("labels") or []):
		return False
	# Coverage limit: normalize_item keeps only the first BODY_MAX * 2 characters
	# and the footer sits at the end of the body, so a longer child is not matched
	# (a false flag only, as before AUD-005; fixture children are short smoke tasks).
	return any(int(number) in fixture_issues for number in RELEASE_GATE_TRACKING_REF_RE.findall(item.get("body") or ""))


def release_gate_fixture_issue_numbers(peers: list[dict[str, Any]], settings: dict[str, Any]) -> frozenset[int]:
	"""Issue numbers of fixture issues among ``peers``: marked issues, then
	orchestrator children pointing at them. State peers (title hash only) are skipped."""
	listed = [peer for peer in peers if isinstance(peer, dict) and "title" in peer and not peer.get("is_pr") and isinstance(peer.get("number"), int)]
	marked = frozenset(peer["number"] for peer in listed if _release_gate_fixture_marked(peer, settings))
	if not marked:
		return marked
	child_settings = {**settings, "release_gate_fixture_issues": marked}
	children = {peer["number"] for peer in listed if release_gate_fixture(peer, None, child_settings)}
	return marked | frozenset(children)


def partial_delivery_issue_numbers(peers: list[dict[str, Any]], settings: dict[str, Any]) -> frozenset[int]:
	"""Issue numbers named by the ``ai:partial-delivery:v1`` marker of merged,
	trusted pull requests among ``peers`` (AUD-003, #12101).

	Batching contract: no API calls; the input is the per-repository peers
	``classify`` already holds (listed items, plus state peers that carry only
	a title hash and are skipped). Only merged PRs whose author passes
	``is_trusted_author`` count. Lines are split and stripped and the marker is
	anchored as in ``partial_delivery.parse_pr_body``, and a PR with more than
	one marker line counts as a full delivery, as there. Only the marker line is
	matched: the ``### Deferred scope`` section check of ``parse_pr_body`` is not
	repeated, so a lone marker with a missing or malformed section still counts
	(the signal errs toward flagging; the model review settles it). A missing or
	malformed body yields nothing (fails open).
	"""
	pipeline_login = settings.get("pipeline_login") or ""
	numbers: set[int] = set()
	for peer in peers:
		if not isinstance(peer, dict) or "title" not in peer or not peer.get("is_pr") or not peer.get("merged_at"):
			continue
		if not is_trusted_author(peer.get("author", ""), peer.get("author_association", ""), pipeline_login):
			continue
		lines = str(peer.get("body") or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
		matches = [match for match in (PARTIAL_DELIVERY_PR_MARKER_RE.match(line.strip()) for line in lines) if match]
		if len(matches) != 1:
			continue
		# An overlong digit run is a malformed marker: skip it so int() cannot
		# raise ValueError (Python 3.11+ digit limit) and abort classify.
		if len(matches[0].group(1)) > 18:
			continue
		numbers.add(int(matches[0].group(1)))
	return frozenset(numbers)


def _heal_identity(entry: dict[str, Any], settings: dict[str, Any]) -> tuple[str, str] | None:
	"""``(fp, red_main_group_or_empty)`` of a trusted heal issue; ``None`` otherwise (AUD-007).

	State peers (no ``title`` key) and untrusted authors never count; the
	trust check is the one ``nonactionable_followup`` uses. Only the leading
	run of ``<!-- workflow-failure-heal:`` header lines is read, with exact
	full-line matches, so a marker quoted later in the body never counts
	(same rule as workflow_failure_heal.parse_red_main_group_marker, #9823).
	"""
	if not isinstance(entry, dict) or "title" not in entry:
		return None
	if not is_trusted_author(entry.get("author", ""), entry.get("author_association", ""), settings.get("pipeline_login") or ""):
		return None
	fingerprint = ""
	group = ""
	for line in str(entry.get("body") or "").split("\n"):
		line = line.rstrip("\r")
		if not line.startswith(AUDIT_HEAL_HEADER_PREFIX):
			break
		fp_match = AUDIT_HEAL_FP_LINE_RE.fullmatch(line)
		if fp_match and not fingerprint:
			fingerprint = fp_match.group(1)
			continue
		group_match = AUDIT_HEAL_RED_MAIN_GROUP_LINE_RE.fullmatch(line)
		if group_match and not group:
			group = group_match.group(1)
	if not fingerprint:
		return None
	return fingerprint, group


def _heal_identity_short(identity: tuple[str, str]) -> tuple[str, str]:
	"""12-hex prefixes of a ``_heal_identity`` result, as kept in the state's
	``recent_titles`` rows (#12600). An item's live identity is cut the same
	way only before it is compared with a state peer; two live peers still
	compare full identities."""
	fingerprint, group = identity
	return fingerprint[:12], (group[:12] if group else "")


def _plan_decision_identity(entry: dict[str, Any], settings: dict[str, Any]) -> str | None:
	"""The ``plan=`` path of a trusted ``ai:plan-decision`` issue; ``None`` otherwise (AUD-005, #12468).

	State peers (no ``title`` key), pull requests, items of a redacted
	repository (D7), unlabelled issues and untrusted authors never count; the
	trust check is the one ``_heal_identity`` uses. Conflicting markers give
	``None``, so the title decides.
	"""
	if not isinstance(entry, dict) or "title" not in entry:
		return None
	if entry.get("is_pr"):
		return None
	# D7: body-derived facts about a redacted (private) item stay out of the public report.
	if settings.get("redacted_repo"):
		return None
	if PLAN_DECISION_LABEL not in (entry.get("labels") or []):
		return None
	if not is_trusted_author(entry.get("author", ""), entry.get("author_association", ""), settings.get("pipeline_login") or ""):
		return None
	if "plan_decision_plan" in entry:
		plan = entry.get("plan_decision_plan")
	else:
		plan = _single_plan_decision_plan(str(entry.get("body") or ""))
	return plan if isinstance(plan, str) and plan else None


def _reissue_source_numbers(entry: dict[str, Any], settings: dict[str, Any]) -> frozenset[int]:
	"""Numbers named by ``Re-issued from #<n>`` lines in a trusted body (AUD-004, #11991).

	State peers (no ``title`` key) and untrusted authors return the empty set;
	the trust check is the one ``_heal_identity`` uses. Every marker counts,
	because a re-issue of a re-issue keeps the earlier footer in its copied body.
	"""
	if not isinstance(entry, dict) or "title" not in entry:
		return frozenset()
	# D7: body-derived facts about a redacted (private) item stay out of the public report.
	if settings.get("redacted_repo"):
		return frozenset()
	if not is_trusted_author(entry.get("author", ""), entry.get("author_association", ""), settings.get("pipeline_login") or ""):
		return frozenset()
	return frozenset(int(number) for number in AUDIT_REISSUE_FROM_RE.findall(str(entry.get("body") or "")))


def _own_pr_issue_numbers(entry: dict[str, Any], head: str, settings: dict[str, Any]) -> frozenset[int]:
	"""Issue numbers a trusted PR implements (AUD-006, #12675).

	State peers (no ``title`` key), issues and untrusted authors return the
	empty set; the trust check is the one ``_reissue_source_numbers`` uses and
	it covers the head ref too, because a forked PR can name its branch
	``ai/issue-<n>``. A head ref of exactly ``ai/issue-<n>`` adds ``<n>``. Body
	links (``Refs|Closes|Fixes|Resolves #<n>``) add their numbers unless the
	repository is redacted (D7); the head ref is not body text, so it still
	counts there.
	"""
	if not isinstance(entry, dict) or "title" not in entry:
		return frozenset()
	if not entry.get("is_pr"):
		return frozenset()
	if not is_trusted_author(entry.get("author", ""), entry.get("author_association", ""), settings.get("pipeline_login") or ""):
		return frozenset()
	numbers: set[int] = set()
	head_match = AUDIT_PR_ISSUE_HEAD_RE.match(head if isinstance(head, str) else "")
	if head_match:
		numbers.add(int(head_match.group(1)))
	# D7: body-derived facts about a redacted (private) item stay out of the public report.
	if not settings.get("redacted_repo"):
		if "pr_issue_links" in entry:
			links = entry.get("pr_issue_links")
			links = links if isinstance(links, list) else []
		else:
			links = _pr_issue_links(str(entry.get("body") or ""))
		numbers.update(number for number in links if isinstance(number, int) and not isinstance(number, bool))
	return frozenset(numbers)


def _forward_merge_overlap(item: dict[str, Any], peer: dict[str, Any]) -> bool:
	"""Whether two PRs' open intervals ``[created, merged or closed)`` overlap (AUD-007).

	A missing end means still open (an infinite end, the same as "now" since
	every start is in the past). An unparsable start keeps the flag.
	"""
	starts = (parse_time(item.get("created_at")), parse_time(peer.get("created_at")))
	if starts[0] is None or starts[1] is None:
		return True
	ends = [parse_time(entry.get("merged_at")) or parse_time(entry.get("closed_at")) for entry in (item, peer)]
	a_before_b_ends = ends[1] is None or starts[0] < ends[1]
	b_before_a_ends = ends[0] is None or starts[1] < ends[0]
	return a_before_b_ends and b_before_a_ends


def _acceptance_unmet_exempt(item: dict[str, Any], detail: dict[str, Any] | None, settings: dict[str, Any]) -> bool:
	"""Whether a merged ``ai:acceptance-unmet`` PR merged green on purpose (AUD-005, #12596).

	Public repositories: True only when all hold: the author is trusted (the
	body is author-controlled, so anyone could type the gate line); the check
	rollup is exactly ``SUCCESS``; and the pre-push gate's caused-failure count
	is ``0``. Redacted repositories (AUD-004, #12898): True when the author is
	trusted and the rollup is exactly ``SUCCESS``; the body is never read (D7:
	a private item's body never shapes its public signals). The rollup is the
	last commit's, read at audit time like
	``merged_checks_failing`` (AUD-003), not at merge time. A rollup red only
	because of a completed ``copilot-pull-request-reviewer`` check run, with every
	other context green, counts as ``SUCCESS`` (``effective_rollup``, #12896). Any other
	rollup or a missing detail keeps the flag; in a public repository a missing or
	unparsable gate line keeps it too.
	"""
	if not is_trusted_author(item.get("author", ""), item.get("author_association", ""), settings.get("pipeline_login") or ""):
		return False
	if _rollup_for_signals(detail) != "SUCCESS":
		return False
	# AUD-004 (#12898): decided before any body-derived value is read (D7).
	if settings.get("redacted_repo"):
		return True
	if "prepush_caused_failures" in item:
		count = item.get("prepush_caused_failures")
	else:
		count = _caused_failure_count(str(item.get("body") or ""))
	return isinstance(count, int) and not isinstance(count, bool) and count == 0


def _redacted_acceptance_unmet_green(item: dict[str, Any], detail: dict[str, Any] | None, settings: dict[str, Any]) -> bool:
	"""A redacted repository's merged PR that carried ``ai:acceptance-unmet`` at close and is exempt (AUD-004, #12898).

	Counted clean as ``acceptance_unmet_green_redacted`` so the volume stays
	visible. Uses the same close-time labels as ``waste_signals`` and the same
	rule as ``_acceptance_unmet_exempt``; reads no body (D7).
	"""
	if not settings.get("redacted_repo") or not item.get("is_pr"):
		return False
	if parse_time(item.get("merged_at")) is None:
		return False
	close_labels = labels_at_close(set(item.get("labels") or []), (detail or {}).get("events") or [], parse_time(item.get("closed_at")))
	if ACCEPTANCE_UNMET_LABEL not in close_labels:
		return False
	return _acceptance_unmet_exempt(item, detail, settings)


def waste_signals(item: dict[str, Any], detail: dict[str, Any] | None, peers: list[dict[str, Any]], settings: dict[str, Any], *, duplicate_match: dict[str, int] | None = None) -> list[str]:
	"""Tier-1 waste signals of one in-window item (see the issue's list).

	``duplicate_match`` (AUD-003 #12807), when given, receives ``number``: the
	listed same-repository peer that matched ``duplicate_title``. State peers
	(no ``repo``) and peers of another repository record nothing.
	"""
	signals: list[str] = []
	detail = detail or {}
	events = detail.get("events") or []
	labels = set(item.get("labels") or [])
	closed = item.get("state") == "closed"
	created = parse_time(item.get("created_at"))
	closed_at = parse_time(item.get("closed_at"))
	merged_at = parse_time(item.get("merged_at"))
	automation = creating_automation(item, detail, settings.get("pipeline_login") or "", body_markers=not settings.get("redacted_repo"))
	# Generated chore PRs reuse one fixed title by design (AUD-005, PR #10581).
	generated_chore = bool(GENERATED_CHORE_REF_RE.match(detail.get("head_ref") or item.get("head_ref") or ""))
	# AUD-005 (#10729): release-gate E2E fixtures are closed by cleanup (issues
	# not planned, PRs unmerged); run 47373255811 gave 9 false flags. Only
	# closed_unmerged_pr, issue_not_planned and fast_close are skipped.
	fixture = release_gate_fixture(item, detail, settings)
	if item["is_pr"] and closed and merged_at is None and not fixture:
		signals.append("closed_unmerged_pr")
	if not item["is_pr"] and item.get("state_reason") == "not_planned" and not fixture:
		signals.append("issue_not_planned")
	if item.get("state_reason") == "duplicate" or "duplicate" in labels:
		signals.append("issue_duplicate")
	title_key = normalize_title(item.get("title", ""))
	if title_key and created is not None and not generated_chore:
		key_hash = title_hash(title_key)
		# AUD-007 (#11214): heal issues and forward-merge PRs share a title by
		# design. Trusted heal issues compare their fingerprint (or red-main
		# group); forward-merge PRs are duplicates only while both were open.
		item_heal = _heal_identity(item, settings)
		item_head = detail.get("head_ref") or item.get("head_ref") or ""
		item_forward_merge = bool(item["is_pr"]) and bool(FORWARD_MERGE_REF_RE.match(item_head))
		# AUD-003 (#12897): same-kind pipeline auto/ PRs need overlapping lifetimes too.
		item_auto_kind = _auto_head_kind(item_head) if item["is_pr"] else ""
		peer_head_refs = settings.get("peer_head_refs") or {}
		item_reissue_sources = _reissue_source_numbers(item, settings)
		# AUD-005 (#12468): trusted plan-decision issues compare their plan= marker.
		item_plan_decision = _plan_decision_identity(item, settings)
		# AUD-005 (#12099): fixed-title session PRs (FIXED_SESSION_TITLES) on
		# known, different heads are separate sessions, not duplicates.
		item_fixed_session = bool(item["is_pr"]) and title_key in FIXED_SESSION_TITLE_KEYS and bool(item_head)
		for peer in peers:
			if peer is item or peer.get("number") == item.get("number"):
				continue
			peer_created = parse_time(peer.get("created_at"))
			if peer_created is None or abs((peer_created - created).total_seconds()) > RECENT_TITLE_DAYS * 86400:
				continue
			peer_heal = _heal_identity(peer, settings) if item_heal is not None else None
			if "title_hash" in peer and item_heal is not None and peer.get("heal_fp"):
				# #12600: a kept trusted heal peer carries its short heal identity;
				# compare it like two live heal issues (fixed heal titles repeat).
				item_fp12, item_group12 = _heal_identity_short(item_heal)
				same = item_fp12 == peer["heal_fp"] or (bool(item_group12) and item_group12 == peer.get("heal_group", ""))
			elif "title_hash" in peer:
				# State peers (recent_title_peers) carry only a title hash.
				same = peer.get("title_hash") == key_hash
				# State peers carry no head ref or PR flag (coverage limit): a
				# fixed session title in the state is not a duplicate.
				if same and item_fixed_session and peer.get("title_hash") in FIXED_SESSION_TITLE_HASHES:
					same = False
				# #12897: a kept auto/ PR of the same kind is a duplicate only while
				# both were open; no ended_at means still open, and a row without
				# auto_hash (saved before) keeps the title-hash comparison.
				if same and item_auto_kind and peer.get("auto_hash") == _auto_kind_hash(item_auto_kind):
					same = _forward_merge_overlap(item, {"created_at": peer["created_at"], "closed_at": peer.get("ended_at", "")})
			elif item_heal is not None and peer_heal is not None:
				same = item_heal[0] == peer_heal[0] or (bool(item_heal[1]) and item_heal[1] == peer_heal[1])
			elif item_plan_decision is not None and (peer_plan_decision := _plan_decision_identity(peer, settings)) is not None:
				# Both sides are trusted, labelled decision issues: same plan, same item.
				same = item_plan_decision == peer_plan_decision
			else:
				same = normalize_title(peer.get("title", "")) == title_key
				# Listed peers from /issues carry no head ref; the GraphQL detail's
				# head ref comes in through peer_head_refs (classify). A peer cut by
				# the detail cap has none, so title equality decides (coverage
				# limit). A spoofed forked head can at most drop one advisory flag;
				# concurrent PRs are still flagged.
				peer_head = peer.get("head_ref") or peer_head_refs.get(peer.get("number"), "")
				if same and peer.get("is_pr") and (
					(item_forward_merge and FORWARD_MERGE_REF_RE.match(peer_head or ""))
					or (item_auto_kind and item_auto_kind == _auto_head_kind(peer_head or ""))
				):
					same = _forward_merge_overlap(item, peer)
				if same and item_fixed_session and peer.get("is_pr") and normalize_title(peer.get("title", "")) in FIXED_SESSION_TITLE_KEYS \
					and peer_head and peer_head != item_head:
					same = False
				# AUD-006 (#12675): an issue and the PR that implements it share a
				# title (#11508 and #11509, "Refs #11508"). The link comes from the
				# PR body as well as an ai/issue-<n> head, because #11509's head was
				# ai/scheduled-review-jobs-do-runner. Only a trusted PR author's
				# link counts (_own_pr_issue_numbers), and only for one issue plus
				# one PR, both listed: a PR missing from the window or open lists is
				# only a state peer (no body, no head ref) and is never exempted.
				if same and "title" in peer and bool(item["is_pr"]) != bool(peer.get("is_pr")):
					if item["is_pr"]:
						own_pr, own_pr_head, own_issue = item, item_head, peer
					else:
						own_pr, own_pr_head, own_issue = peer, peer_head, item
					if own_issue.get("number") in _own_pr_issue_numbers(own_pr, own_pr_head, settings):
						same = False
			# AUD-004 (#11991): trusted stall/no-op re-issues repeat the original's
			# title on purpose; untrusted bodies never count. Either side naming the
			# other's number exempts the pair. Coverage limit: normalize_item keeps
			# BODY_MAX * 2 characters and the marker is appended, so a re-issue of a
			# very long body keeps the flag (false positive only).
			if same and (
				peer.get("number") in item_reissue_sources
				or ("title" in peer and item.get("number") in _reissue_source_numbers(peer, settings))
			):
				same = False
			if same:
				signals.append("duplicate_title")
				peer_number = peer.get("number")
				if duplicate_match is not None and isinstance(peer_number, int) and not isinstance(peer_number, bool) \
					and isinstance(peer.get("repo"), str) and peer.get("repo") == item.get("repo"):
					duplicate_match["number"] = peer_number
				break
	if any(event.get("type") == "ReopenedEvent" for event in events):
		signals.append("reopened")
	if item["is_pr"] and ((item.get("title") or "").startswith("Revert") or "This reverts commit" in (item.get("body") or "")):
		signals.append("revert_pr")
	if item["is_pr"] and merged_at is not None:
		for event in events:
			source = event.get("source") or {}
			source_created = parse_time(source.get("created_at"))
			if event.get("type") == "CrossReferencedEvent" and source_created is not None \
				and merged_at <= source_created <= merged_at + dt.timedelta(hours=72) and FIX_TITLE_RE.search(source.get("title") or ""):
				signals.append("follow_up_fix")
				break
	commits = detail.get("commits")
	reviews = detail.get("reviews")
	# AUD-004 (#12102): integration PRs gain one commit/review per merged child; long_cycle and every other signal still apply.
	integration_head = detail.get("head_ref") or item.get("head_ref") or ""
	trusted_integration_pr = bool(item["is_pr"]) and bool(ORCHESTRATOR_INTEGRATION_REF_RE.match(integration_head)) \
		and is_trusted_author(item.get("author", ""), item.get("author_association", ""), settings.get("pipeline_login") or "")
	if ((isinstance(commits, int) and commits > settings["commits_flag"]) or (isinstance(reviews, int) and reviews > 6)) \
		and not trusted_integration_pr:
		signals.append("many_review_rounds")
	# AUD-003 (#12462; PR #12401): a merged PR whose check rollup is red. The rollup is read at audit time from the
	# PR's last commit (`commits(last: 1)` in the GraphQL detail), not at merge time, so a stale superseded `[delta]`
	# failure left on that commit while `ci/final` passed is a false positive the deep review clears. Trusted
	# orchestrator integration PRs are exempt, reusing the AUD-004 (#12102) rule above. SUCCESS, PENDING, EXPECTED
	# and an empty (unknown) rollup are never flagged. No new API call: the field is already in the detail.
	# #12896 (AUD-002): a rollup red only because of a completed `copilot-pull-request-reviewer` check run, with
	# every other context green and the context list complete, is not flagged (`effective_rollup`).
	if item["is_pr"] and merged_at is not None and _rollup_for_signals(detail) in ("FAILURE", "ERROR") and not trusted_integration_pr:
		signals.append("merged_checks_failing")
	closers = [event.get("closer") for event in events if event.get("type") == "ClosedEvent"]
	closed_by_pr = any(closer == "PullRequest" for closer in closers)
	# AUD-004: sweep-closed ai:merged children and validated tracking issues are delivered, not noop (#10722).
	noop_delivered_issue = "ai:merged" in labels or {"ai:orchestrator-tracking", "ai:validated"} <= labels
	if item["is_pr"] and detail.get("changed_files") == 0:
		signals.append("noop")
	elif not item["is_pr"] and closed and automation and item.get("state_reason") == "completed" and not closed_by_pr \
		and not noop_delivered_issue:
		signals.append("noop")
	# #12099: the new producer attributions widen fast_close too, so delivered
	# (sweep-closed ai:merged / validated tracking) issues are exempt as for noop.
	if not item["is_pr"] and closed and automation and created and closed_at and (closed_at - created) <= dt.timedelta(minutes=30) and not closed_by_pr \
		and not fixture and not noop_delivered_issue:
		signals.append("fast_close")
	# AUD-006: a review follow-up whose findings are all non-actionable (#10543, PR #10574).
	# Coverage limit: normalize_item keeps only the first BODY_MAX * 2 characters
	# and the marker is the body's last line, so a longer follow-up is not flagged
	# (a false negative only: a surviving marker means nothing before it was cut).
	# Only trusted authors count, so an outside user cannot copy the public marker;
	# real follow-ups are filed under the pipeline PAT, whose author is trusted.
	body_text = item.get("body") or ""
	trusted_body = is_trusted_author(item.get("author", ""), item.get("author_association", ""), settings.get("pipeline_login") or "")
	if not item["is_pr"] and trusted_body and UNREACHABLE_FOLLOWUP_MARKER in body_text:
		classes = [value.strip().lower() for value in CLASSIFICATION_LINE_RE.findall(body_text)]
		if classes and all(value == "non-actionable" for value in classes):
			signals.append("nonactionable_followup")
	# AUD-003 (#12101; issue #10660, PR #10661): an issue closed completed while a
	# trusted merged PR names it in its ai:partial-delivery:v1 marker. Not exempted
	# for closes by a PR or ai:merged: those exemptions hid the AUD-002 close.
	# Coverage limit: only merged PRs in this run's window are read (classify sets
	# partial_delivery_issues); a partial PR merged before the window is missed
	# (a false negative only). A later legitimate close is left to model review.
	partial_delivery_issues = settings.get("partial_delivery_issues") or frozenset()
	if not item["is_pr"] and closed and item.get("state_reason") == "completed" and item.get("number") in partial_delivery_issues:
		signals.append("partial_delivery_closed")
	if closed and created and closed_at and any(label.startswith("ai:") for label in labels) and (closed_at - created) > dt.timedelta(hours=72):
		signals.append("long_cycle")
	if closed:
		close_labels = labels_at_close(labels, events, closed_at)
		# AUD-004 (#12106): a recovered scheduled-validation sink issue closes
		# `completed` and keeps its label; only that case is exempt.
		if not item["is_pr"] and item.get("state_reason") == "completed":
			close_labels = [label for label in close_labels if label not in CLOSE_ON_SUCCESS_LABELS]
		if any(FAILED_LABEL_RE.match(label) for label in close_labels):
			signals.append("failure_label_at_close")
		# AUD-004 (#12464): `ai:acceptance-unmet` does not match FAILED_LABEL_RE, so a
		# merge with unmet acceptance checks was only caught when an unrelated
		# signal fired (PR #11875 was sampled clean). close_labels is the set
		# labels_at_close rebuilt from events after closed_at (for a merged PR, the
		# merge time); the CLOSE_ON_SUCCESS_LABELS filter above only applies to
		# issues, so a PR's set is unchanged. Closed-unmerged PRs and issues are not
		# flagged by this signal.
		# AUD-005 (#12596): since #11779 the label is advisory, never a merge gate,
		# so a merge with a `SUCCESS` rollup and a pre-push gate line of zero
		# failures caused by the change is exempt (_acceptance_unmet_exempt).
		# AUD-004 (#12898): a redacted repository's body is never read (D7), so
		# there a trusted author and a `SUCCESS` rollup alone exempt the merge;
		# clean_category counts it as `acceptance_unmet_green_redacted` so the
		# volume stays visible. Accepted risk: a private PR merged green that the
		# pre-push gate blamed for a failure is no longer flagged; the deep review
		# gets only metadata for private items, so it could not clear or confirm
		# these flags anyway. Accepted risk (public repositories): a
		# failure behind a green rollup that the gate did not count as caused (for
		# example an inherited one) is no longer flagged; the clean sample still
		# covers these merges. The rollup is read at audit time from the last
		# commit (see AUD-003 above), not at merge time: reading the merge-time
		# rollup would need a new API call, which the fix plan rules out. So a
		# red merge whose checks were re-run green before the audit is also
		# exempt (accepted false negative), and a green merge re-run red stays
		# flagged.
		if item["is_pr"] and merged_at is not None and ACCEPTANCE_UNMET_LABEL in close_labels \
			and not _acceptance_unmet_exempt(item, detail, settings):
			signals.append("merged_acceptance_unmet")
	if sum(1 for event in events if event.get("type") in ("LabeledEvent", "UnlabeledEvent")) > 20:
		signals.append("label_churn")
	return signals


def clean_category(item: dict[str, Any], detail: dict[str, Any] | None, settings: dict[str, Any] | None = None) -> str:
	head = (detail or {}).get("head_ref") or item.get("head_ref") or ""
	if GENERATED_CHORE_REF_RE.match(head):
		return "generated_chore_clean"
	if settings is not None and release_gate_fixture(item, detail, settings):
		return "release_gate_fixture_clean"
	if settings is not None and _redacted_acceptance_unmet_green(item, detail, settings):
		return "acceptance_unmet_green_redacted"
	automation = creating_automation(item, detail, (settings or {}).get("pipeline_login") or "", body_markers=not (settings or {}).get("redacted_repo"))
	who = re.sub(r"[^a-z0-9]+", "_", automation.lower()).strip("_") if automation else "human"
	return f"{who}_{'pr' if item['is_pr'] else 'issue'}_clean"


def is_tracker_item(item: dict[str, Any], settings: dict[str, Any]) -> bool:
	"""The item carries a tracker parking label (#10454); such an item is never blocked."""
	tracker_labels = settings.get("tracker_labels", TRACKER_PARKING_LABELS)
	return bool(set(item.get("labels") or []).intersection(tracker_labels))


def wip_cap_hold_since(detail: dict[str, Any] | None, pipeline_login: str) -> dt.datetime | None:
	"""When the item's current WIP-cap queue hold was posted, or ``None`` (#12465).

	Mirrors ``pipeline_wip_cap_hold_marked`` (scripts/plan_base_ci_gate.sh)
	over the comments ``fetch_details`` already read (the last 5): the newest
	trusted comment carrying the hold marker that is newer than the newest
	trusted plan comment and the newest trusted ``/approved``. ``None`` (no
	comments, no current hold, an untrusted author, a timestamp that does not
	parse) means "keep today's result" (fail open).
	"""
	if not isinstance(detail, dict):
		return None
	comments = detail.get("comments")
	if not isinstance(comments, list) or not comments:
		return None
	trusted: list[tuple[tuple[dt.datetime, int], dict[str, Any]]] = []
	for index, comment in enumerate(comments):
		if not isinstance(comment, dict):
			continue
		if not is_trusted_author(str(comment.get("author") or ""), str(comment.get("association") or ""), pipeline_login):
			continue
		posted = parse_time(comment.get("at"))
		if posted is None:
			body_text = str(comment.get("body") or "")
			if AUDIT_WIP_CAP_HOLD_MARKER in body_text or AUDIT_WIP_CAP_HOLD_MARKER in str(comment.get("marker_tail") or "") or AUDIT_PLAN_COMMENT_RE.search(body_text) or AUDIT_APPROVED_COMMENT_RE.search(body_text):
				# Unknown order: the hold cannot be placed against plan/approval.
				return None
			# An unrelated comment does not affect the ordering: skip it.
			continue
		trusted.append(((posted, index), comment))
	trusted.sort(key=lambda pair: pair[0])
	plan_key = None
	approved_key = None
	for order_key, comment in trusted:
		body = str(comment.get("body") or "")
		if AUDIT_PLAN_COMMENT_RE.search(body):
			plan_key = order_key
		if AUDIT_APPROVED_COMMENT_RE.search(body):
			approved_key = order_key
	hold_key = None
	for order_key, comment in trusted:
		if AUDIT_WIP_CAP_HOLD_MARKER not in str(comment.get("body") or "") and AUDIT_WIP_CAP_HOLD_MARKER not in str(comment.get("marker_tail") or ""):
			continue
		if plan_key is not None and not order_key > plan_key:
			continue
		if approved_key is not None and not order_key > approved_key:
			continue
		hold_key = order_key
	return hold_key[0] if hold_key is not None else None


def is_queued_latch(latch: str) -> bool:
	"""The latch names a queue with a path to completion, not a blocked item (#12465)."""
	return bool(latch) and latch.startswith(QUEUED_LATCH_PREFIX)


def _plan_decision_no_owner_wait(item: dict[str, Any], settings: dict[str, Any]) -> bool:
	"""A trusted ``ai:plan-decision`` issue whose body says nothing waits for the owner (#12895).

	Fails closed: pull requests, a missing or true ``redacted_repo`` flag (D7:
	body-derived facts about a private item stay out of the public report),
	unlabelled issues and untrusted authors (the ``_plan_decision_identity``
	trust rule) return False.
	"""
	if item.get("is_pr") or settings.get("redacted_repo") is not False:
		return False
	if PLAN_DECISION_LABEL not in (item.get("labels") or []):
		return False
	if not is_trusted_author(item.get("author", ""), item.get("author_association", ""), settings.get("pipeline_login") or ""):
		return False
	body = str(item.get("body") or "").replace("\r\n", "\n")
	return any(line.strip() == PLAN_DECISION_NO_WAIT_LINE for line in body.split("\n"))


def blocked_latch(item: dict[str, Any], detail: dict[str, Any] | None, now: dt.datetime, settings: dict[str, Any]) -> str:
	"""Why an open item is blocked with no path to completion; ``""`` when it is not.

	A latch starting with ``QUEUED_LATCH_PREFIX`` (#12465) is not blocked: the
	issue waits in the WIP-cap approval queue; callers count it, never list it.
	"""
	if item.get("state") != "open":
		return ""
	labels = set(item.get("labels") or [])
	if NEVER_BLOCKED_LABEL in labels:
		return ""
	# #12684: runs before the tracker exclusion, for this one label only. Only
	# collect (evaluate_autopilot) sets the flag, on the trusted status issue.
	if item.get("autopilot_silent") is True and AUTOPILOT_STATUS_LABEL in labels:
		return AUTOPILOT_SILENT_LATCH
	if is_tracker_item(item, settings):
		return ""
	hard = sorted(labels.intersection(HARD_BLOCK_LABELS))
	if hard:
		return "label:" + ",".join(hard)
	updated = parse_time(item.get("updated_at"))
	stalled = updated is not None and (now - updated) >= dt.timedelta(hours=settings["stall_hours"])
	if not stalled:
		return ""
	listed = sorted(labels.intersection(settings["blocked_labels"]))
	if listed:
		return "stalled_label:" + ",".join(listed)
	detail = detail or {}
	if item["is_pr"] and detail.get("mergeable") == "CONFLICTING":
		return "stalled_pr:conflict"
	if item["is_pr"] and _rollup_for_signals(detail) in ("FAILURE", "ERROR"):
		return "stalled_pr:checks_failing"
	pipeline = sorted(label for label in labels if label.startswith("ai:"))
	if not pipeline:
		return ""
	queued_max_hours = settings.get("queued_max_hours", 168)
	if not item["is_pr"] and isinstance(queued_max_hours, int) and queued_max_hours > 0:
		# #12465: a plan held behind the WIP cap has a path to completion.
		hold_at = wip_cap_hold_since(detail, settings.get("pipeline_login") or "")
		if hold_at is not None:
			if (now - hold_at) < dt.timedelta(hours=queued_max_hours):
				return WIP_CAP_QUEUED_LATCH
			return WIP_CAP_STALLED_LATCH
	if _plan_decision_no_owner_wait(item, settings):
		# #12895: every question was auto-decided; the pipeline owes the apply.
		return PLAN_DECISION_UNAPPLIED_LATCH
	return "stalled_pipeline:" + ",".join(pipeline)


def blocked_fingerprint(item: dict[str, Any], latch: str) -> str:
	text = ",".join(sorted(item.get("labels") or [])) + "|" + latch
	return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def clean_sample(keys: list[str], run_id: int, size: int) -> list[str]:
	"""Seeded by the run id, so a re-run samples the same clean items."""
	ordered = sorted(keys)
	if size <= 0 or not ordered:
		return []
	return sorted(random.Random(run_id).sample(ordered, min(size, len(ordered))))


# --- collect -------------------------------------------------------------------


def _detail_priority(item: dict[str, Any], cursor: dt.datetime) -> int:
	if in_window(item, cursor):
		return 0
	if any(label.startswith("ai:") for label in item.get("labels") or []):
		return 1
	if item["is_pr"] and item.get("state") == "open":
		return 2
	updated = parse_time(item.get("updated_at"))
	if item.get("state") == "open" and updated is not None and updated >= cursor:
		# An older open item updated in the window may have been reopened;
		# classify needs its timeline (reopened_since) to tell.
		return 2
	return 3


def _run_id_from_comments(item: dict[str, Any], detail: dict[str, Any], pipeline_login: str) -> int | None:
	for comment in reversed(detail.get("comments") or []):
		if not is_trusted_author(comment.get("author", ""), comment.get("association", ""), pipeline_login):
			continue
		for repo, run_id in RUN_URL_RE.findall(comment.get("body") or ""):
			if repo.lower() == item["repo"].lower():
				return int(run_id)
	return None


def tail_log(text: str) -> str:
	lines = [SECRET_RE.sub("[redacted]", CONTROL_RE.sub("", line))[:500] for line in (text or "").splitlines()[-LOG_TAIL_LINES:]]
	return "\n".join(lines)[-LOG_TAIL_MAX_CHARS:]


def _autopilot_holders(record: dict[str, Any], details: dict[str, dict[str, Any]], login: str, now: dt.datetime) -> tuple[list[dict[str, Any]], bool]:
	"""``(holders, project_running)`` from the open snapshot (#12684); no API call.

	Holders: open ``ai:orchestrator-tracking`` issues (any author: the label
	needs write access) and open maintenance PRs written by the pipeline login.
	Only numbers and ``updated_at`` are kept, never titles.
	"""
	module = _plan_autopilot_module()
	branch_re = getattr(module, "MAINTENANCE_BRANCH_RE", None) if module is not None else None
	holders: list[dict[str, Any]] = []
	running = False
	for item in record.get("open") or []:
		if not isinstance(item, dict) or item.get("state") != "open" or not isinstance(item.get("number"), int):
			continue
		if not item.get("is_pr") and AUTOPILOT_TRACKING_LABEL in (item.get("labels") or []):
			updated = parse_time(item.get("updated_at"))
			if updated is not None and (now - updated) < dt.timedelta(hours=AUTOPILOT_PROJECT_ACTIVE_HOURS):
				running = True
			holders.append({"kind": "tracking", "number": item["number"], "updated_at": item.get("updated_at") or ""})
			continue
		if item.get("is_pr") and login and str(item.get("author") or "").lower() == login:
			detail = details.get(item_key(str(item.get("repo") or ""), item["number"])) or {}
			head = str(detail.get("head_ref") or item.get("head_ref") or "")
			branch_match = bool(head) and branch_re is not None and bool(branch_re.fullmatch(head))
			if branch_match or item.get("title") == AUTOPILOT_MAINTENANCE_PR_TITLE:
				holders.append({"kind": "maintenance_pr", "number": item["number"], "updated_at": item.get("updated_at") or ""})
	holders.sort(key=lambda holder: (0 if holder["kind"] == "tracking" else 1, holder["number"]))
	return holders, running


def evaluate_autopilot(transport: Any, record: dict[str, Any], details: dict[str, dict[str, Any]], pipeline_login: str, now: dt.datetime, log: Callable[[str], None] = print) -> dict[str, Any]:
	"""Is this repository's plan autopilot silent? (#12684) -> ``record["autopilot"]``.

	Input: one act-scope repository record with ``status == "ok"`` and its open
	snapshot. Output: ``{outcome, issue, last_audit_at, age_hours, switch,
	holders, holders_total, snapshot_truncated}``; ``outcome`` is one of
	``ok``, ``no_status_issue``, ``marker_unreadable``, ``parser_unavailable``,
	``project_running``, ``switched_off``, ``variable_missing`` or ``silent``.
	On ``silent`` the status issue's dict in ``record["open"]`` gets
	``autopilot_silent = True`` (blocked_latch reads it). At most one API call,
	only for a status issue whose last audit is more than AUTOPILOT_SILENT_HOURS old with
	no tracking issue updated within AUTOPILOT_PROJECT_ACTIVE_HOURS.
	"""
	display = record.get("display") or record.get("name") or ""
	login = str(pipeline_login or "").lower()
	info: dict[str, Any] = {
		"outcome": "no_status_issue",
		"issue": None,
		"last_audit_at": "",
		"age_hours": None,
		"switch": "not_read",
		"holders": [],
		"holders_total": 0,
		"snapshot_truncated": bool(record.get("open_truncated")),
	}
	floor = dt.datetime.min.replace(tzinfo=dt.timezone.utc)
	# An empty pipeline login matches nobody: the marker is trusted only on an
	# issue the pipeline wrote.
	status_items = [
		item for item in record.get("open") or []
		if isinstance(item, dict) and not item.get("is_pr") and item.get("state") == "open" and isinstance(item.get("number"), int)
		and AUTOPILOT_STATUS_LABEL in (item.get("labels") or []) and login and str(item.get("author") or "").lower() == login
	]
	if status_items:
		status = max(status_items, key=lambda item: (parse_time(item.get("updated_at")) or floor, item["number"]))
		info["issue"] = status["number"]
		marker = status.get("autopilot_marker")
		last = parse_time(status.get("autopilot_last_audit_at"))
		if marker == "parser_unavailable":
			info["outcome"] = "parser_unavailable"
		elif marker != "ok" or last is None:
			info["outcome"] = "marker_unreadable"
		else:
			info["last_audit_at"] = fmt_time(last)
			age = now - last
			info["age_hours"] = max(int(age.total_seconds() // 3600), 0)
			if age <= dt.timedelta(hours=AUTOPILOT_SILENT_HOURS):
				# Silent only when more than AUTOPILOT_SILENT_HOURS old; a
				# timestamp in the future counts as fresh.
				info["outcome"] = "ok"
			else:
				holders, running = _autopilot_holders(record, details, login, now)
				info["holders_total"] = len(holders)
				info["holders"] = holders[:AUTOPILOT_HOLDERS_MAX]
				if running:
					info["outcome"] = "project_running"
				else:
					# CLAUDE.md §14: neither the open snapshot nor the detail GraphQL
					# query carries repository variables, and the stage switch watch's
					# actions/variables listing runs in another step, for the host
					# only. So this is one REST read, only for a repository that
					# passed the age and running-project tests above.
					try:
						reply = transport.rest(f"repos/{record['name']}/actions/variables/{AUTOPILOT_SWITCH_VARIABLE}")
					except ApiError as exc:
						info["switch"] = "missing" if "status=404" in str(exc) else "read_failed"
					else:
						if isinstance(reply, dict):
							value = reply.get("value")
							info["switch"] = "on" if isinstance(value, str) and value.strip().lower() == "true" else "off"
						else:
							info["switch"] = "read_failed"
					if info["switch"] == "off":
						info["outcome"] = "switched_off"
					elif info["switch"] == "missing":
						info["outcome"] = "variable_missing"
					else:
						# On, or unreadable: fail toward reporting.
						info["outcome"] = "silent"
						status["autopilot_silent"] = True
	if info["outcome"] == "no_status_issue":
		info["issue"] = None
	# Tokens and counts only; the variable's value is never logged.
	log(
		f"ISSUE_PR_AUDIT_AUTOPILOT repo={display} outcome={info['outcome']} issue={info['issue'] if info['issue'] is not None else 'none'}"
		f" age_hours={info['age_hours'] if info['age_hours'] is not None else 'unknown'} switch={info['switch']} holders={info['holders_total']}"
		+ (" snapshot_truncated=true" if info["snapshot_truncated"] else "")
	)
	return info


def autopilot_note(info: dict[str, Any], now: dt.datetime) -> str:
	"""Script-written report line for a silent autopilot (#12684).

	Numbers, ISO times and fixed words only (no titles, no repository names),
	so it is safe for a redacted repository.
	"""
	info = info if isinstance(info, dict) else {}
	last_text = str(info.get("last_audit_at") or "")
	last = parse_time(last_text)
	parts = [f"plan autopilot has not audited for {format_age(last, now)} (last audit {fmt_time(last) if last else 'unknown'})"]
	holder_texts: list[str] = []
	for holder in info.get("holders") or []:
		if not isinstance(holder, dict) or not isinstance(holder.get("number"), int):
			continue
		if holder.get("kind") == "tracking":
			updated = parse_time(holder.get("updated_at"))
			holder_texts.append(f"tracking issue #{holder['number']} " + (f"(no update for {format_age(updated, now)})" if updated else "(last update unknown)"))
		elif holder.get("kind") == "maintenance_pr":
			holder_texts.append(f"maintenance PR #{holder['number']}")
	total = info.get("holders_total")
	if isinstance(total, int) and total > len(holder_texts) and holder_texts:
		holder_texts.append(f"{total - len(holder_texts)} more")
	parts.append("likely holder: " + ("; ".join(holder_texts) if holder_texts else "none found in open items"))
	if info.get("snapshot_truncated"):
		parts.append("holder list may be incomplete (open snapshot truncated)")
	if info.get("switch") == "read_failed":
		parts.append(f"{AUTOPILOT_SWITCH_VARIABLE} could not be read")
	return "; ".join(parts)


def collect(transport: Any, *, host: str, run_id: int, state: dict[str, Any], settings: dict[str, Any], checkout: Path, now: dt.datetime | None = None, log: Callable[[str], None] = print) -> dict[str, Any]:
	"""Read everything the audit needs; see the module docstring for the call budget."""
	now = now or utc_now()
	try:
		user = transport.rest("user")
		pipeline_login = user.get("login", "") if isinstance(user, dict) else ""
	except ApiError:
		pipeline_login = ""
	repos, stats = discover_repos(transport, host, settings)
	host_private = bool(repos[0].get("private"))
	for repo in repos:
		repo["redacted"] = should_redact(repo, host_private, settings)
	log(
		f"ISSUE_PR_AUDIT_REPOS discovered={stats['discovered']} audited={stats['audited']} skipped_archived={stats['skipped_archived']} "
		f"excluded={stats['excluded']} truncated={stats['truncated']}" + (f" fallback={stats['fallback']}" if stats["fallback"] else "")
	)
	# Act scope (#10515): read from the checkout, no API call. Computed once,
	# before the repository pass, for the plan autopilot check (#12684).
	scope = act_scope_repos(checkout, host, log)
	records: list[dict[str, Any]] = []
	for repo in repos:
		display = repo_display(repo["name"], repo["redacted"])
		cursor, clamped, source = resolve_cursor(state, display, now, settings)
		log(f"ISSUE_PR_AUDIT_CURSOR repo={display} cursor={fmt_time(cursor)} clamped={'true' if clamped else 'false'} source={source}")
		record = {**repo, "display": display, "cursor": fmt_time(cursor), "clamped": clamped, "status": "ok", "window": [], "open": [], "next_cursor": fmt_time(now)}
		try:
			window, partial = list_window(transport, repo, cursor, settings)
			record["window"] = window
			if partial:
				record["next_cursor"] = partial
				record["window_truncated"] = True
			record["open"], open_truncated = list_open(transport, repo, settings)
			if open_truncated:
				# Known blocked entries past the cap are kept (classify) and the
				# gap is named under Coverage.
				record["open_truncated"] = True
		except ApiError as exc:
			record["status"] = "read_failed"
			record["error"] = str(exc)
		records.append(record)
	# Details, highest priority first, capped.
	candidates: list[tuple[int, str]] = []
	seen: set[str] = set()
	for record in records:
		if record["status"] != "ok":
			continue
		cursor = parse_time(record["cursor"]) or now
		for item in record["window"] + record["open"]:
			key = item_key(item["repo"], item["number"])
			if key in seen:
				continue
			seen.add(key)
			priority = _detail_priority(item, cursor)
			if priority < 3:
				candidates.append((priority, key))
	candidates.sort()
	keys = [key for _, key in candidates[: settings["max_detail_items"]]]
	details, failed_repos = fetch_details(transport, keys)
	for record in records:
		if record["name"] in failed_repos and record["status"] == "ok":
			record["status"] = "read_failed"
			record["error"] = "details_failed"
	# #12684: plan autopilot silence, per act-scope repository read in full.
	scope_set = set(scope)
	for record in records:
		if record["status"] == "ok" and str(record["name"]).lower() in scope_set:
			record["autopilot"] = evaluate_autopilot(transport, record, details, pipeline_login, now, log)
	# Log tails for new blocked items.
	logs: dict[str, str] = {}
	log_budget = settings["max_blocked_logs"]
	known = state.get("blocked") if isinstance(state.get("blocked"), dict) else {}
	for record in records:
		if record["status"] != "ok":
			continue
		for item in record["open"]:
			if log_budget <= 0:
				break
			key = item_key(item["repo"], item["number"])
			latch = blocked_latch(item, details.get(key), now, {**settings, "pipeline_login": pipeline_login, "redacted_repo": bool(record.get("redacted"))})
			state_key = item_key(record["display"], item["number"])
			# A silent autopilot (#12684) has no run log to read.
			if not latch or is_queued_latch(latch) or latch == AUTOPILOT_SILENT_LATCH or (isinstance(known.get(state_key), dict) and known[state_key].get("fingerprint") == blocked_fingerprint(item, latch)):
				continue
			run = _run_id_from_comments(item, details.get(key) or {}, pipeline_login)
			if run is None:
				continue
			log_budget -= 1
			try:
				jobs = transport.rest(f"repos/{item['repo']}/actions/runs/{run}/jobs?filter=latest&per_page=100")
				failed_job = next((job for job in (jobs or {}).get("jobs") or [] if isinstance(job, dict) and job.get("conclusion") == "failure" and isinstance(job.get("id"), int)), None)
				if failed_job:
					logs[key] = tail_log(transport.raw(f"repos/{item['repo']}/actions/jobs/{failed_job['id']}/logs"))
			except ApiError:
				continue
	heal: list[dict[str, Any]] = []
	try:
		rows, _ = paginate(transport, f"repos/{host}/issues?state=open&labels=ai:workflow-heal&per_page=100", HEAL_LIST_MAX_PAGES)
		heal = [{"number": row.get("number"), "title": (row.get("title") or "")[:TITLE_MAX], "url": row.get("html_url") or ""} for row in rows if isinstance(row.get("number"), int)]
	except ApiError:
		pass
	# #10602: one listing serves the model input and the act step's dedupe.
	audit_fix: list[dict[str, Any]] = []
	audit_fix_ok = False
	try:
		rows, audit_fix_truncated = paginate(transport, f"repos/{host}/issues?labels={AUDIT_FIX_LABEL}&state=all&per_page=100", AUDIT_FIX_LIST_MAX_PAGES)
		audit_fix = audit_fix_entries(rows, pipeline_login)
		# A listing cut at the page cap is not a complete dedupe set; the act
		# step then lists itself and fails closed the same way.
		audit_fix_ok = not audit_fix_truncated
	except ApiError:
		audit_fix = []
	earlier_raw = open_earlier_reports(transport, host, pipeline_login)
	# Owners named by earlier report links, read before their redaction.
	earlier_owners = _url_owners([ref for report in earlier_raw for ref in report.get("items") or []])
	earlier = redact_earlier_items(earlier_raw, records, host_private, settings)
	# The newest report on the checkout may predate redaction too.
	prior_titles = redact_titles(prior_aud_titles(checkout), records, host_private, settings, earlier_owners)
	counts = dict(getattr(transport, "counts", {}))
	log(f"ISSUE_PR_AUDIT_API rest={counts.get('rest', 0)} graphql={counts.get('graphql', 0)} failed={counts.get('failed', 0)}")
	return {
		"version": 1,
		"run_id": run_id,
		"listing_start": fmt_time(now),
		"host": host,
		# Act scope (#10515): read from the checkout, no API call.
		"act_scope_repos": scope,
		"host_private": host_private,
		"pipeline_login": pipeline_login,
		"discovery": stats,
		"repos": records,
		"details": details,
		"logs": logs,
		"heal_issues": heal,
		"audit_fix": audit_fix,
		"audit_fix_listing_ok": audit_fix_ok,
		"prior_aud_titles": prior_titles,
		"earlier_open_reports": earlier,
		"api": counts,
	}


def open_earlier_reports(transport: Any, host: str, pipeline_login: str) -> list[dict[str, Any]]:
	"""Open, unmerged audit report PRs of this host and what they covered.

	The state file moves only when a report PR merges, so while an earlier
	report PR is open this run re-reads its window. The model is told which
	items and ``AUD-###`` plans that report already holds, so it cites them
	instead of planning a cause twice.

	API calls: 1 open-PR listing of the host (at most EARLIER_REPORT_LIST_PAGES
	pages; the delivery script reads the same listing later, after the model
	pass), then per matching PR (at most EARLIER_REPORT_MAX_PRS) 1 files
	listing and 1 contents read. Only same-repository PRs on
	``auto/issue-pr-audit-report-<run>-<attempt>`` opened by the pipeline login
	count. Fails open: any API error returns what was read so far.
	Output: ``[{"pr", "branch", "report", "items", "aud_titles"}]``; the text
	is earlier model output, so it is rendered only as untrusted data. A read
	error on one PR skips that PR; at most EARLIER_REPORT_MAX_PRS matching PRs
	are tried, so failures cannot raise the call count.
	"""
	found: list[dict[str, Any]] = []
	attempted = 0
	if not pipeline_login:
		return found
	try:
		rows, _ = paginate(transport, f"repos/{host}/pulls?state=open&per_page=100", EARLIER_REPORT_LIST_PAGES)
	except ApiError:
		return found
	for row in rows:
		if len(found) >= EARLIER_REPORT_MAX_PRS or attempted >= EARLIER_REPORT_MAX_PRS:
			break
		head = row.get("head") if isinstance(row.get("head"), dict) else {}
		head_repo = head.get("repo") if isinstance(head.get("repo"), dict) else {}
		user = row.get("user") if isinstance(row.get("user"), dict) else {}
		ref = head.get("ref") if isinstance(head.get("ref"), str) else ""
		sha = head.get("sha") if isinstance(head.get("sha"), str) else ""
		number = row.get("number")
		if not EARLIER_REPORT_REF_RE.match(ref) or not re.fullmatch(r"[0-9a-f]{40}", sha) or not isinstance(number, int):
			continue
		if str(head_repo.get("full_name") or "").lower() != host.lower() or user.get("login") != pipeline_login:
			continue
		attempted += 1
		try:
			files = transport.rest(f"repos/{host}/pulls/{number}/files?per_page=100")
			report = next((entry.get("filename") for entry in files or [] if isinstance(entry, dict) and entry.get("status") in ("added", "modified")
				and isinstance(entry.get("filename"), str) and entry["filename"].startswith("analysis/") and REPORT_NAME_RE.match(entry["filename"][len("analysis/"):])), None)
			if not report:
				continue
			content = transport.rest(f"repos/{host}/contents/{report}?ref={sha}")
			text = base64.b64decode((content or {}).get("content") or "").decode("utf-8", errors="replace") if isinstance(content, dict) else ""
		except (ApiError, ValueError):
			continue
		found.append({
			"pr": row.get("html_url") if isinstance(row.get("html_url"), str) else f"https://github.com/{host}/pull/{number}",
			"branch": ref,
			"report": report,
			"items": list(dict.fromkeys(match.group(0) for match in EARLIER_REPORT_ITEM_RE.finditer(text)))[:EARLIER_REPORT_MAX_ITEMS],
			"aud_titles": [match.group(1)[:TITLE_MAX] for match in re.finditer(r"^### (AUD-[0-9]{3}: .+)$", text, re.M)][:200],
		})
	return found


EARLIER_REPORT_URL_RE = re.compile(r"^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/(?:issues|pull)/([0-9]+)$")
EARLIER_REPORT_TITLE_REPO_RE = re.compile(r"github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")
# A bare ``owner/repo`` token in a title (not part of a URL or a longer path).
TITLE_BARE_REPO_RE = re.compile(r"(?<![A-Za-z0-9_.:/-])([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)")


def _url_owners(refs: list[Any]) -> set[str]:
	"""Owners named by ``https://github.com/<owner>/<repo>/...`` item URLs."""
	owners: set[str] = set()
	for ref in refs:
		match = EARLIER_REPORT_URL_RE.match(ref) if isinstance(ref, str) else None
		if match:
			owners.add(match.group(1).split("/", 1)[0].lower())
	return owners


def redact_titles(titles: list[Any], records: list[dict[str, Any]], host_private: bool, settings: dict[str, Any], known_owners: set[str] | None = None) -> list[str]:
	"""Apply this run's redaction (D7) to earlier fix-plan titles (``AUD-###: ...``).

	Used for the titles of open earlier report PRs and for the titles of the
	newest report on the checkout (``prior_aud_titles``), so both sources
	follow one policy. While redaction is active:

	* a redacted repository's ``owner/repo`` becomes ``private:<hash>`` (also
		before sentence punctuation, e.g. ``owner/secret.``);
	* a title that still links (``github.com/owner/repo``) into a repository
		this run did not audit, or did not rewrite, is dropped (fail closed);
	* a title naming a bare ``owner/repo`` whose owner is known (an audited
		repository's owner, or ``known_owners``) and which is not an audited
		public repository is dropped too (excluded, capped or, after a
		discovery fallback, unlisted repositories have unknown visibility).
		Path-like text such as ``scripts/x.py`` has no known owner and is kept.
	"""
	clean = [title for title in titles if isinstance(title, str)]
	if host_private or not settings["redact_private_in_public"]:
		return list(dict.fromkeys(clean))
	audited = {str(record.get("name") or "").lower(): bool(record.get("redacted")) for record in records if record.get("name")}
	redacted_names = sorted({str(record.get("name") or "") for record in records if record.get("redacted") and record.get("name")}, key=len, reverse=True)
	owners = {name.split("/", 1)[0] for name in audited if "/" in name} | {owner.lower() for owner in known_owners or set()}
	kept: list[str] = []
	for title in clean:
		for name in redacted_names:
			# A "." ends the name unless a name character follows it.
			title = re.sub(r"(?<![A-Za-z0-9_.-])" + re.escape(name) + r"(?![A-Za-z0-9_-]|\.[A-Za-z0-9_-])", repo_display(name, True), title, flags=re.IGNORECASE)
		linked = [match.group(1).lower() for match in EARLIER_REPORT_TITLE_REPO_RE.finditer(title)]
		bare = [f"{match.group(1)}/{match.group(2)}".lower().rstrip(".") for match in TITLE_BARE_REPO_RE.finditer(title) if match.group(1).lower() in owners]
		if any(repo not in audited or audited[repo] for repo in linked + bare):
			continue
		kept.append(title)
	return list(dict.fromkeys(kept))


def redact_earlier_items(earlier: list[dict[str, Any]], records: list[dict[str, Any]], host_private: bool, settings: dict[str, Any]) -> list[dict[str, Any]]:
	"""Apply this run's redaction (D7) to item URLs scraped from earlier reports.

	An earlier report may have been written while redaction was off. A URL of
	a repository this run redacts becomes ``private:<hash>#<n>``. While
	redaction is active, a URL of a repository this run did not audit
	(unknown visibility) is dropped, fail closed. The fix-plan titles
	(``aud_titles``) go through ``redact_titles``; owners named by the
	report's own item URLs count as known owners there.
	"""
	active = not host_private and bool(settings["redact_private_in_public"])
	audited = {str(record.get("name") or "").lower(): bool(record.get("redacted")) for record in records}
	for report in earlier:
		owners = _url_owners(report.get("items") or [])
		kept: list[str] = []
		for ref in report.get("items") or []:
			match = EARLIER_REPORT_URL_RE.match(ref)
			if not match:
				kept.append(ref)
				continue
			repo = match.group(1).lower()
			if repo in audited:
				kept.append(f"{repo_display(match.group(1), True)}#{match.group(2)}" if audited[repo] else ref)
			elif not active:
				kept.append(ref)
		report["items"] = list(dict.fromkeys(kept))
		if active:
			report["aud_titles"] = redact_titles(report.get("aud_titles") or [], records, host_private, settings, owners)
	return earlier


def prior_aud_titles(checkout: Path) -> list[str]:
	"""``AUD-###: title`` lines of the newest audit report on the checkout."""
	reports = sorted(
		(path for path in (checkout / "analysis").glob(REPORT_GLOB) if REPORT_NAME_RE.match(path.name)),
		key=lambda path: (REPORT_NAME_RE.match(path.name).group(1), int((REPORT_NAME_RE.match(path.name).group(2) or "-1")[1:])),
	)
	if not reports:
		return []
	try:
		text = reports[-1].read_text(encoding="utf-8", errors="replace")
	except OSError:
		return []
	return [match.group(1)[:TITLE_MAX] for match in re.finditer(r"^### (AUD-[0-9]{3}: .+)$", text, re.M)][:200]


# --- classify ------------------------------------------------------------------


def classify(raw: dict[str, Any], state: dict[str, Any], settings: dict[str, Any], *, now: dt.datetime | None = None, log: Callable[[str], None] = print) -> tuple[dict[str, Any], dict[str, Any]]:
	"""Tier 1: signals, attribution, clean sample and blocked items -> ``(digest, next_state)``."""
	now = now or parse_time(raw.get("listing_start")) or utc_now()
	run_id = int(raw.get("run_id") or 0)
	details = raw.get("details") or {}
	# waste_signals trusts the pipeline login too (nonactionable_followup);
	# load_settings has no such key, so pass collect's login on a copy.
	signal_settings = {**settings, "pipeline_login": raw.get("pipeline_login") or ""}
	old_blocked = state.get("blocked") if isinstance(state.get("blocked"), dict) else {}
	old_repos = state.get("repos") if isinstance(state.get("repos"), dict) else {}
	next_state: dict[str, Any] = {
		"version": STATE_VERSION,
		"repos": {key: value for key, value in old_repos.items() if isinstance(value, dict)},
		"blocked": {},
		"last_tg_date": state.get("last_tg_date") if isinstance(state.get("last_tg_date"), str) else "",
	}
	# #10602: classify rebuilds the state, so filed_reports is carried over here.
	next_state["filed_reports"] = filed_reports_of(state)
	items: list[dict[str, Any]] = []
	blocked: list[dict[str, Any]] = []
	coverage: list[dict[str, Any]] = []
	clean_keys: list[str] = []
	clean_counts: dict[str, int] = {}
	failed_displays: set[str] = set()
	# Repositories whose open snapshot was read in full this run; blocked
	# entries of any other repository (read failure, capped snapshot, or not
	# audited at all, e.g. a discovery fallback) are carried over unchanged.
	full_snapshot_displays: set[str] = set()
	# State keys of items queued behind the WIP cap (#12465): never carried
	# over as blocked, also in a repository whose open snapshot was cut.
	queued_state_keys: set[str] = set()
	for record in raw.get("repos") or []:
		display = record.get("display") or record["name"]
		redacted = bool(record.get("redacted"))
		cursor = parse_time(record.get("cursor")) or now
		window = record.get("window") or []
		cov = {"repo": display, "items": 0, "flagged": 0, "blocked": 0, "queued": 0, "status": record.get("status", "ok"), "clamped": bool(record.get("clamped")), "cursor": record.get("cursor"), "truncated": bool(record.get("window_truncated")), "open_truncated": bool(record.get("open_truncated"))}
		if isinstance(record.get("autopilot"), dict) and record["autopilot"].get("outcome"):
			# #12684: plan autopilot outcome under Coverage.
			cov["autopilot"] = str(record["autopilot"]["outcome"])
		if record.get("status") != "ok":
			failed_displays.add(display)
			log(f"ISSUE_PR_AUDIT_REPO repo={display} items=0 flagged=0 blocked=0 outcome=read_failed")
			coverage.append(cov)
			continue
		next_state["repos"][display] = {"cursor": record.get("next_cursor") or fmt_time(now), "last_run": run_id}
		if not record.get("open_truncated"):
			full_snapshot_displays.add(display)
		peers = window + [item for item in record.get("open") or [] if item not in window]
		# duplicate_title compares within 7 days, also against items outside
		# this window: their title hashes are kept in the state. Redacted
		# repositories keep none, so nothing about their titles is committed.
		state_peers = [] if redacted else recent_title_peers(old_repos.get(display))
		listed_numbers = {item.get("number") for item in peers}
		peers += [peer for peer in state_peers if peer["number"] not in listed_numbers]
		# Per-repository fixture issues for release_gate_fixture (AUD-005).
		repo_signal_settings = {**signal_settings, "release_gate_fixture_issues": release_gate_fixture_issue_numbers(peers, signal_settings)}
		# Issues named by trusted merged partial-delivery PRs (AUD-003). Body-derived,
		# so redacted repositories get none (D7, as nonactionable_followup).
		repo_signal_settings["partial_delivery_issues"] = frozenset() if redacted else partial_delivery_issue_numbers(peers, signal_settings)
		# D7 (#12099): a redacted item's producer body markers do not feed its
		# public signals (noop, fast_close) or clean_counts category.
		repo_signal_settings["redacted_repo"] = redacted
		# Listed peers' head refs from the already-read GraphQL details (AUD-007).
		repo_signal_settings["peer_head_refs"] = {
			peer["number"]: peer_detail["head_ref"]
			for peer, peer_detail in (
				(peer, details.get(item_key(peer["repo"], peer["number"])))
				for peer in peers
				if "title" in peer and isinstance(peer.get("number"), int) and isinstance(peer.get("repo"), str)
			)
			if isinstance(peer_detail, dict) and peer_detail.get("head_ref")
		}
		if not redacted:
			recent = next_recent_titles(state_peers, window + (record.get("open") or []), now, settings=repo_signal_settings)
			if recent:
				next_state["repos"][display]["recent_titles"] = recent
		for item in window:
			key = item_key(item["repo"], item["number"])
			detail = details.get(key)
			if not in_window(item, cursor) and not reopened_since(detail, cursor):
				continue
			peer_match: dict[str, int] = {}
			signals = waste_signals(item, detail, peers, repo_signal_settings, duplicate_match=peer_match)
			if redacted:
				# nonactionable_followup is derived from the body; keep body-derived
				# facts about a private item out of the public report (D7).
				signals = [signal for signal in signals if signal != "nonactionable_followup"]
			entry = _digest_item(item, detail, redacted, raw, settings, now=now)
			# AUD-003 (#12807): the matched twin, rendered for redacted entries.
			if "duplicate_title" in signals and "number" in peer_match:
				entry["duplicate_peer"] = peer_match["number"]
			# Window items are not blocked entries: validate_actions accepts only
			# digest["blocked"], so they never carry the actionable marker (#10515).
			entry["actionable"] = False
			entry["signals"] = signals
			cov["items"] += 1
			if signals:
				entry["flagged"] = True
				cov["flagged"] += 1
			else:
				entry["flagged"] = False
				entry["category"] = clean_category(item, detail, repo_signal_settings)
				clean_counts[entry["category"]] = clean_counts.get(entry["category"], 0) + 1
				clean_keys.append(entry["key"])
			items.append(entry)
		trackers = 0
		for item in record.get("open") or []:
			key = item_key(item["repo"], item["number"])
			detail = details.get(key)
			latch = blocked_latch(item, detail, now, {**signal_settings, "redacted_repo": redacted})
			if not latch:
				if item.get("state") == "open" and NEVER_BLOCKED_LABEL not in (item.get("labels") or []) and is_tracker_item(item, settings):
					trackers += 1
				continue
			state_key = item_key(display, item["number"])
			if is_queued_latch(latch):
				cov["queued"] += 1
				queued_state_keys.add(state_key)
				continue
			fingerprint = blocked_fingerprint(item, latch)
			old = old_blocked.get(state_key) if isinstance(old_blocked.get(state_key), dict) else None
			since = parse_time(old.get("since")) if old else None
			is_new = old is None or old.get("fingerprint") != fingerprint
			if since is None and latch == AUTOPILOT_SILENT_LATCH:
				# #12684: silent since the last audit, not the issue's last edit.
				since = parse_time(item.get("autopilot_last_audit_at"))
			if since is None:
				since = parse_time(item.get("updated_at")) or now
			entry = _digest_item(item, detail, redacted, raw, settings, now=now)
			entry.update({"latch": latch, "since": fmt_time(since), "new": is_new, "fingerprint": fingerprint})
			if latch == AUTOPILOT_SILENT_LATCH:
				entry["autopilot_note"] = autopilot_note(record.get("autopilot") or {}, now)
				# A report-only alarm on the pipeline's own status tracker: never
				# offered for an action, so the hold step leaves the issue alone.
				entry["actionable"] = False
			entry["log_tail"] = (raw.get("logs") or {}).get(key, "") if not redacted else ""
			blocked.append(entry)
			cov["blocked"] += 1
			next_state["blocked"][state_key] = {"since": fmt_time(since), "fingerprint": fingerprint, "diagnosed_run": run_id if is_new else int(old.get("diagnosed_run") or 0) if old else run_id}
		log(f"ISSUE_PR_AUDIT_REPO repo={display} items={cov['items']} flagged={cov['flagged']} blocked={cov['blocked']} outcome=ok trackers={trackers} queued={cov['queued']}")
		coverage.append(cov)
	# A repository that could not be read, or was not read in full, keeps its
	# blocked entries (and their since) instead of losing them. Only
	# repositories this run tried to read count, plus, after a discovery
	# fallback (host only), every repository the run could not list. Entries
	# of a repository dropped on purpose (archived, excluded, past the cap,
	# or shown under another display name, e.g. a plain name after
	# redaction was turned back on) are dropped, so the committed state
	# stays bounded and a plain private name left by an unredacted run is
	# removed on the next run that audits that repository.
	audited_displays = {record.get("display") or record["name"] for record in raw.get("repos") or []}
	partial_displays = failed_displays | {record.get("display") or record["name"] for record in raw.get("repos") or [] if record.get("open_truncated")}
	discovery_fallback = bool((raw.get("discovery") or {}).get("fallback"))
	act_scope = _act_scope_set(raw)
	# Carried entries group under the real repository name (Telegram, sort),
	# like fresh entries; their display stays the redacted state key.
	display_to_name = {record.get("display") or record["name"]: record["name"] for record in raw.get("repos") or []}
	coverage_by_display = {cov["repo"]: cov for cov in coverage}
	for key, value in old_blocked.items():
		repo_part, _, number_text = key.rpartition("#")
		if not isinstance(value, dict) or key in next_state["blocked"] or key in queued_state_keys or repo_part in full_snapshot_displays:
			continue
		if repo_part not in partial_displays and not (discovery_fallback and repo_part not in audited_displays):
			continue
		next_state["blocked"][key] = value
		if repo_part in coverage_by_display:
			coverage_by_display[repo_part]["carried_blocked"] = coverage_by_display[repo_part].get("carried_blocked", 0) + 1
		if not number_text.isdigit():
			continue
		# Listed in the report and on Telegram with its age (no current data).
		redacted_part = repo_part.startswith("private:")
		blocked.append({
			"key": key,
			"repo": display_to_name.get(repo_part, repo_part),
			"number": int(number_text),
			"display": key if redacted_part else f"https://github.com/{repo_part}/issues/{number_text}",
			"redacted": redacted_part,
			"url": "" if redacted_part else f"https://github.com/{repo_part}/issues/{number_text}",
			"title": "",
			"labels": [],
			"latch": "carried_over",
			"since": value.get("since") if isinstance(value.get("since"), str) else "",
			"new": False,
			"carried_over": True,
			# No current labels or comments were read: never actionable (#10515).
			"act_scope": str(display_to_name.get(repo_part, repo_part)).lower() in act_scope,
			"actionable": False,
			"fingerprint": value.get("fingerprint") if isinstance(value.get("fingerprint"), str) else "",
		})
	sample = set(clean_sample(clean_keys, run_id, settings["clean_sample"]))
	flagged = sorted((entry for entry in items if entry["flagged"]), key=lambda entry: (-len(entry["signals"]), entry["key"]))
	deep = flagged[: settings["max_deep_items"]]
	name_to_display = {record["name"]: record.get("display") or record["name"] for record in raw.get("repos") or []}
	coverage_by_repo = {cov["repo"]: cov for cov in coverage}
	for entry in items:
		entry["deep"] = entry in deep
		entry["sample"] = entry["key"] in sample
		cov_entry = coverage_by_repo.get(name_to_display.get(entry["repo"], entry["repo"]))
		if entry["deep"] and cov_entry is not None:
			cov_entry["deep"] = cov_entry.get("deep", 0) + 1
	cursors = [entry.get("cursor") for entry in coverage if entry.get("cursor")]
	digest = {
		"version": 1,
		"run_id": run_id,
		"window_start": min(cursors) if cursors else fmt_time(now),
		"window_end": raw.get("listing_start") or fmt_time(now),
		"host": raw.get("host") or "",
		"host_private": bool(raw.get("host_private")),
		"discovery": raw.get("discovery") or {},
		"coverage": coverage,
		"items": items,
		"blocked": sorted(blocked, key=lambda entry: (entry["repo"], entry["number"])),
		"clean_counts": dict(sorted(clean_counts.items())),
		"heal_issues": raw.get("heal_issues") or [],
		"audit_fix_issues": [
			{"number": entry["number"], "title": entry.get("title") or "", "url": entry.get("url") or ""}
			for entry in raw.get("audit_fix") or [] if isinstance(entry, dict) and entry.get("state") == "open" and isinstance(entry.get("number"), int)
		],
		"audit_fix_markers": {
			entry["fp"]: {"number": entry["number"], "url": entry.get("url") or ""}
			for entry in raw.get("audit_fix") or [] if isinstance(entry, dict) and entry.get("fp") and isinstance(entry.get("number"), int)
		},
		"audit_fix_listing_ok": bool(raw.get("audit_fix_listing_ok")),
		"prior_aud_titles": raw.get("prior_aud_titles") or [],
		"earlier_open_reports": raw.get("earlier_open_reports") or [],
		"api": raw.get("api") or {},
	}
	return digest, next_state


def _digest_item(item: dict[str, Any], detail: dict[str, Any] | None, redacted: bool, raw: dict[str, Any], settings: dict[str, Any], now: dt.datetime | None = None) -> dict[str, Any]:
	repo_shown = repo_display(item["repo"], redacted)
	now = now or parse_time(raw.get("listing_start")) or utc_now()
	# #10515: act_scope = the repository is the host or a listed consumer;
	# actionable = in scope, open and no pipeline-login marker says the item
	# is being handled (item_actionable). Only blocked entries use them.
	act_scope = str(item.get("repo") or "").lower() in _act_scope_set(raw)
	actionable = act_scope and item_actionable(item, detail, str(raw.get("pipeline_login") or ""), now)
	trusted = is_trusted_author(item.get("author", ""), item.get("author_association", ""), raw.get("pipeline_login") or "")
	detail = detail or {}
	comments = [
		{"author": comment.get("author", ""), "at": comment.get("at", ""), "body": comment.get("body", "")}
		for comment in detail.get("comments") or []
		if is_trusted_author(comment.get("author", ""), comment.get("association", ""), raw.get("pipeline_login") or "")
	]
	# AUD-003 (#12807): public metadata for redacted entries. The category is
	# worked out without body markers (D7, #12099) and mapped onto a fixed
	# vocabulary; times are normalised so no raw string passes the redaction.
	created_parsed = parse_time(item.get("created_at"))
	closed_parsed = parse_time(item.get("closed_at"))
	return {
		"key": item_key(item["repo"], item["number"]),
		"repo": item["repo"],
		"number": item["number"],
		"display": f"{repo_shown}#{item['number']}" if redacted else item["url"],
		"redacted": redacted,
		"url": item["url"],
		"title": item.get("title", ""),
		"is_pr": item["is_pr"],
		"state": item.get("state"),
		"state_reason": item.get("state_reason"),
		"author": item.get("author", ""),
		"author_association": item.get("author_association", ""),
		# D7: a redacted item's body markers never shape its reported automation,
		# matching waste_signals and clean_category.
		"automation": creating_automation(item, detail, str(raw.get("pipeline_login") or ""), body_markers=not redacted),
		"automation_category": redacted_automation_category(creating_automation(item, detail, str(raw.get("pipeline_login") or ""), body_markers=False)),
		"created_display": fmt_time(created_parsed) if created_parsed is not None else "?",
		"closed_display": fmt_time(closed_parsed) if closed_parsed is not None else "-",
		"created_at": item.get("created_at"),
		"closed_at": item.get("closed_at"),
		"merged_at": item.get("merged_at"),
		"labels": item.get("labels") or [],
		"head_ref": detail.get("head_ref") or item.get("head_ref") or "",
		"stats": {key: detail.get(key) for key in ("changed_files", "additions", "deletions", "commits", "reviews", "mergeable", "rollup", "rollup_effective") if key in detail},
		"trusted_author": trusted,
		"body": (item.get("body") or "")[:BODY_MAX] if trusted else "",
		"comments": comments,
		"act_scope": act_scope,
		"actionable": actionable,
	}


# --- model input ---------------------------------------------------------------


def wrap_untrusted(text: str, source: str) -> str:
	"""Wrap free text; a literal tag inside the content is escaped so it cannot close the block."""
	safe = UNTRUSTED_TAG_RE.sub(lambda match: "&lt;" + match.group(1) + "untrusted_external_data", text or "")
	safe = CONTROL_RE.sub("", safe)
	return f'<untrusted_external_data source="{source}">\n{safe}\n</untrusted_external_data>'


def _render_entry(entry: dict[str, Any], lines: list[str]) -> None:
	lines.append(f"### {entry['display']}")
	if entry.get("carried_over"):
		# Kept from the previous state: this run did not read the repository
		# in full, so there is no current data for the item.
		lines.append(f"- blocked since {entry.get('since') or '?'}; carried over from the previous audit (repository not read in full this run, no current data)")
		return
	if entry["redacted"]:
		lines.append(f"- kind: {'pull request' if entry['is_pr'] else 'issue'}; state: {entry['state']} {entry.get('state_reason') or ''}".rstrip())
		lines.append("- private repository item: metadata only, never expand this label")
		# AUD-003 (#12807): fixed-vocabulary category and normalised times only;
		# an unexpected value (hand-built or carried entry) renders ``unknown``.
		category = entry.get("automation_category")
		if category not in REDACTED_AUTOMATION_CATEGORIES:
			category = "unknown"
		lines.append(f"- creating automation: {category}")
		created_display = entry.get("created_display")
		closed_display = entry.get("closed_display")
		if not (isinstance(created_display, str) and parse_time(created_display) is not None):
			created_display = "?"
		if not (isinstance(closed_display, str) and parse_time(closed_display) is not None):
			closed_display = "-"
		lines.append(f"- created {created_display}; closed {closed_display}")
	else:
		lines.append(f"- kind: {'pull request' if entry['is_pr'] else 'issue'}; state: {entry['state']} {entry.get('state_reason') or ''}".rstrip())
		lines.append(f"- author: {entry['author']} ({entry['author_association']}); creating automation: {entry['automation'] or 'none (person)'}")
		lines.append(f"- created {entry.get('created_at') or '?'}; closed {entry.get('closed_at') or '-'}; merged {entry.get('merged_at') or '-'}")
		# Labels and branch names are repository-controlled text too.
		lines.append(wrap_untrusted(f"labels: {', '.join(entry['labels']) or 'none'}; head ref: {entry.get('head_ref') or '-'}", "labels-and-head-ref"))
	if entry.get("stats"):
		lines.append("- stats: " + ", ".join(f"{key}={value}" for key, value in entry["stats"].items()))
	if entry.get("signals"):
		lines.append("- tier-1 signals: " + ", ".join(entry["signals"]))
		duplicate_peer = entry.get("duplicate_peer")
		if entry["redacted"] and "duplicate_title" in entry["signals"] and isinstance(duplicate_peer, int) \
			and not isinstance(duplicate_peer, bool) and isinstance(entry.get("repo"), str):
			lines.append(f"- duplicate_title peer: {repo_display(entry['repo'], True)}#{duplicate_peer}")
	if entry.get("latch"):
		lines.append(f"- blocked since {entry['since']}; latch:")
		lines.append(wrap_untrusted(entry["latch"], "latch"))
	if entry.get("autopilot_note"):
		# #12684: script-written (numbers and fixed words), so not wrapped.
		lines.append(f"- plan autopilot: {entry['autopilot_note']}")
	if entry.get("actionable"):
		lines.append("- act: actionable (give exactly one entry in ## Actions)")
	if entry["redacted"]:
		return
	lines.append(wrap_untrusted(entry.get("title", "")[:TITLE_MAX], "title"))
	if entry.get("body"):
		lines.append(wrap_untrusted(entry["body"], "body"))
	for comment in entry.get("comments") or []:
		lines.append(wrap_untrusted(f"{comment['author']} at {comment['at']}:\n{comment['body']}", "comment"))
	if entry.get("log_tail"):
		lines.append(wrap_untrusted(entry["log_tail"], "failed-job-log-tail"))


def render_model_input(digest: dict[str, Any]) -> str:
	"""The data block of the model prompt (flagged, sample, new blocked items)."""
	lines = [
		"## Audit data",
		f"Window: {digest['window_start']} to {digest['window_end']} (run {digest['run_id']}).",
		"",
		"### Coverage",
	]
	for cov in digest["coverage"]:
		lines.append(
			f"- {cov['repo']}: items={cov['items']} flagged={cov['flagged']} deep_reviewed={cov.get('deep', 0)} blocked={cov['blocked']}"
			+ (f" carried_blocked={cov['carried_blocked']}" if cov.get("carried_blocked") else "")
			+ (f" queued_wip_cap={cov['queued']}" if cov.get("queued") else "")
			+ f" status={cov['status']}"
			f" cursor={cov['cursor']} clamped={'true' if cov['clamped'] else 'false'}" + (" listing_truncated=true" if cov.get("truncated") else "")
			+ (" open_snapshot_truncated=true" if cov.get("open_truncated") else "")
			+ (f" autopilot={cov['autopilot']}" if cov.get("autopilot") else "")
		)
	discovery = digest.get("discovery") or {}
	if discovery:
		# Counts only: names cut by the cap are not kept and may be private.
		lines.append(
			f"- discovery: discovered={discovery.get('discovered', 0)} audited={discovery.get('audited', 0)}"
			f" skipped_archived={discovery.get('skipped_archived', 0)} excluded={discovery.get('excluded', 0)}"
			f" truncated_by_repo_cap={discovery.get('truncated', 0)}"
			+ (f" fallback={discovery['fallback']} (repository listing failed: only the host was audited)" if discovery.get("fallback") else "")
		)
	lines += ["", "### Clean item counts"]
	lines += [f"- {category}: {count}" for category, count in digest["clean_counts"].items()] or ["- none"]
	lines += ["", "### Open ai:workflow-heal issues (cite instead of planning again)"]
	lines += [f"- {heal['url']} {wrap_untrusted(heal['title'], 'heal-title')}" for heal in digest["heal_issues"]] or ["- none"]
	lines += ["", "### Open audit fix issues (cite instead of planning again)"]
	audit_fixes = [fix for fix in digest.get("audit_fix_issues") or [] if isinstance(fix, dict)]
	lines += [f"- {fix.get('url', '')} {wrap_untrusted(fix.get('title') or '', 'audit-fix-title')}" for fix in audit_fixes[:AUDIT_FIX_RENDER_MAX]] or ["- none"]
	if len(audit_fixes) > AUDIT_FIX_RENDER_MAX:
		lines.append(f"- ({len(audit_fixes) - AUDIT_FIX_RENDER_MAX} more open audit fix issues not shown)")
	lines += ["", "### Fix plans in the previous audit report (cite instead of planning again)"]
	lines += [f"- {wrap_untrusted(title, 'previous-plan-title')}" for title in digest["prior_aud_titles"]] or ["- none"]
	earlier = [report for report in digest.get("earlier_open_reports") or [] if isinstance(report, dict)]
	lines += ["", "### Open earlier audit report PRs (not merged: this run re-read their window; say so under Coverage, and cite their plans instead of planning again)"]
	if not earlier:
		lines.append("- none")
	for report in earlier:
		lines.append(f"- {report.get('pr', '')} ({report.get('report', '')})")
		lines.append(wrap_untrusted("items covered: " + (", ".join(report.get("items") or []) or "none"), "earlier-report-items"))
		lines.append(wrap_untrusted("fix plans: " + ("; ".join(report.get("aud_titles") or []) or "none"), "earlier-report-plans"))
	# New blocked items come first: G4 needs a diagnosis for each, so they get
	# the input budget before the flagged items.
	# Actionable known blocked items (#10515) get the budget right after the
	# new ones and are rendered with full evidence; the rest of the known
	# blocked items keep their age-only section.
	sections = (
		("## New blocked items (diagnose each to a root cause)", [entry for entry in digest["blocked"] if entry.get("new")]),
		("## Actionable blocked items (one action each)", [entry for entry in digest["blocked"] if not entry.get("new") and entry.get("actionable")]),
		("## Flagged items (every one must appear in a report section)", [entry for entry in digest["items"] if entry.get("deep")]),
		("## Clean sample (verify the tier-1 rules missed nothing)", [entry for entry in digest["items"] if entry.get("sample") and not entry.get("flagged")]),
		("## Known blocked items (list with their age; no new diagnosis needed)", [entry for entry in digest["blocked"] if not entry.get("new") and not entry.get("actionable")]),
	)
	# Whole entries are kept or left out, so no wrapped block is ever cut. An
	# entry left out is marked ``omitted``; required_report_refs and
	# scripts/check_issue_pr_audit_report.py do not require it, so a heavy day
	# cannot fail the report check on items the model never saw.
	size = len(("\n".join(lines) + "\n").encode("utf-8"))
	budget = MODEL_INPUT_MAX_BYTES - 1024
	omitted = 0
	omitted_by_section: list[str] = []
	for heading, entries in sections:
		section_omitted = 0
		lines += ["", heading]
		size += len(heading.encode("utf-8")) + 2
		if not entries:
			lines.append("- none")
		for entry in entries:
			chunk: list[str] = []
			_render_entry(entry, chunk)
			chunk_size = len(("\n".join(chunk) + "\n").encode("utf-8"))
			if size + chunk_size > budget:
				entry["omitted"] = True
				omitted += 1
				section_omitted += 1
				continue
			entry.pop("omitted", None)
			lines.extend(chunk)
			size += chunk_size
		if section_omitted:
			omitted_by_section.append(f"{section_omitted} under {heading[3:].split(' (', 1)[0]}")
	if omitted:
		lines += ["", f"({omitted} items left out at the input size cap; they need no report line: {', '.join(omitted_by_section)})"]
	return "\n".join(lines) + "\n"


def required_report_refs(digest: dict[str, Any]) -> list[str]:
	"""Display strings the report must mention: every deep-reviewed flagged item and every new blocked item."""
	refs = [entry["display"] for entry in digest.get("items") or [] if entry.get("deep") and not entry.get("omitted")]
	refs += [entry["display"] for entry in digest.get("blocked") or [] if entry.get("new") and not entry.get("omitted")]
	return list(dict.fromkeys(refs))


# --- finalize --------------------------------------------------------------------


def _actions_section_bounds(lines: list[str]) -> tuple[int, int] | None:
	"""``(heading_index, end_index)`` of the first ``## Actions`` section, or None."""
	start = next((index for index, line in enumerate(lines) if ACTIONS_HEADING_RE.match(line)), None)
	if start is None:
		return None
	end = next((index for index in range(start + 1, len(lines)) if lines[index].startswith("## ")), len(lines))
	return start, end


def extract_actions_block(body: str) -> tuple[str | None, Any]:
	"""``(section_text, parsed)`` of the model's ``## Actions`` section (#10515).

	``section_text`` is None when there is no such heading. ``parsed`` is the
	first fenced ``json`` block of the section, parsed, or None when the fence
	is missing or the JSON is broken.
	"""
	lines = (body or "").split("\n")
	bounds = _actions_section_bounds(lines)
	if bounds is None:
		return None, None
	section = "\n".join(lines[bounds[0] + 1:bounds[1]])
	match = ACTIONS_FENCE_RE.search(section + "\n")
	if not match:
		return section, None
	try:
		return section, json.loads(match.group(1))
	except (ValueError, RecursionError):
		return section, None


def _clean_action_text(value: Any, limit: int, multiline: bool) -> str:
	"""Model text for an action field: no control characters, no HTML comment
	delimiters (no forged markers), no untrusted-data tags, no leading ``/``
	(no slash commands), cut to ``limit``. Non-strings become ``""``."""
	if not isinstance(value, str):
		return ""
	text = value.replace("\r\n", "\n")
	if not multiline:
		text = re.sub(r"[\n\t]+", " ", text)
	text = CONTROL_RE.sub("", text)
	previous = None
	while previous != text:
		previous = text
		text = text.replace("<!--", "").replace("-->", "")
	text = UNTRUSTED_TAG_RE.sub(lambda match: "&lt;" + match.group(1) + "untrusted_external_data", text)
	text = "\n".join(re.sub(r"^[\s/]+", "", line) for line in text.split("\n")).strip()
	return text[:limit].rstrip()


def validate_actions(actions: Any, digest: dict[str, Any], report_text: str, extra_causes: set[str] | frozenset[str] | None = None) -> tuple[list[dict[str, Any]], int]:
	"""The model's action list (#10515) -> ``(valid_actions, dropped)``.

	Not a list: ``([], 0)`` (the caller treats it as missing). An element is
	dropped (and counted) when it is not an object, names an item that is not
	an ``actionable`` blocked entry of the digest (or one already given an
	action), has an unknown kind or category, breaks its kind's rules, or has
	no reason. ``item`` stays the digest display, so a private item stays
	``private:<hash>#<n>``. Nothing here executes an action.

	``extra_causes`` (#10730, private pass): ``PRV-###`` fix ids that count as
	a listed cause for ``fix_issue``, ``approval_step`` and ``report_only``.
	An ``operator_step`` cause stays ``AUD-###`` only. Without it the
	results are the same as before.
	"""
	if not isinstance(actions, list):
		return [], 0
	actionable = {
		entry["display"] for entry in digest.get("blocked") or []
		if isinstance(entry, dict) and entry.get("actionable") and isinstance(entry.get("display"), str) and entry["display"]
	}
	plans = set(re.findall(r"^### +(AUD-[0-9]{3}):", report_text or "", re.M))
	heal_urls = {heal["url"] for heal in digest.get("heal_issues") or [] if isinstance(heal, dict) and isinstance(heal.get("url"), str) and heal["url"]}
	# #10602: an open ai:audit-fix issue is a listed cause too.
	heal_urls |= {fix["url"] for fix in digest.get("audit_fix_issues") or [] if isinstance(fix, dict) and isinstance(fix.get("url"), str) and fix["url"]}
	valid: list[dict[str, Any]] = []
	seen: set[str] = set()
	dropped = 0
	for action in actions:
		if not isinstance(action, dict):
			dropped += 1
			continue
		item = action.get("item")
		kind = action.get("kind")
		category = action.get("category")
		if not isinstance(item, str) or item not in actionable or item in seen or kind not in ACTION_KINDS or category not in ACTION_CATEGORIES:
			dropped += 1
			continue
		raw_cause = action.get("cause").strip() if isinstance(action.get("cause"), str) else ""
		aud_cause = raw_cause if ACTION_AUD_RE.match(raw_cause) and raw_cause in plans else ""
		listed_cause = aud_cause or (raw_cause if raw_cause in heal_urls else "")
		if not listed_cause and extra_causes and raw_cause in extra_causes:
			listed_cause = raw_cause
		reason = _clean_action_text(action.get("reason"), ACTION_REASON_MAX, False)
		step_in = action.get("step") if isinstance(action.get("step"), dict) else {}
		step = {"title": "", "instructions": "", "placeholder": ""}
		if not reason:
			dropped += 1
			continue
		if kind == "fix_issue":
			if category not in ACTION_FIX_CATEGORIES or not listed_cause:
				dropped += 1
				continue
			cause = listed_cause
		elif kind == "operator_step":
			step = {
				"title": _clean_action_text(step_in.get("title"), ACTION_TITLE_MAX, False),
				"instructions": _clean_action_text(step_in.get("instructions"), ACTION_INSTRUCTIONS_MAX, True),
				"placeholder": _clean_action_text(step_in.get("placeholder"), ACTION_TITLE_MAX, False),
			}
			if category != "operator_action" or not step["title"] or not step["instructions"] or (step["placeholder"] and not ACTION_PLACEHOLDER_RE.match(step["placeholder"])):
				dropped += 1
				continue
			cause = aud_cause
		elif kind == "approval_step":
			# The step text of an approval step comes from the script (a later phase).
			if category != "safety_gate":
				dropped += 1
				continue
			cause = listed_cause
		else:
			cause = listed_cause
		seen.add(item)
		valid.append({"item": item, "kind": kind, "category": category, "cause": cause, "reason": reason, "step": step})
	return valid, dropped


def finalize_report(model_text: str, digest: dict[str, Any], metrics: dict[str, str], actions_result: dict[str, Any] | None = None) -> str:
	"""D4: the trusted marker and Metrics Appendix around the model's sections 1-8.

	#10515: the optional ``## Actions`` section is validated
	(``validate_actions``) and its body replaced by one deterministic line per
	valid action, or ``none``. ``actions_result`` (when given) receives
	``outcome`` (``valid|partial|missing``), ``actions``, ``dropped`` and
	``run_id``. Without the section the report keeps its earlier shape.
	"""
	body_lines = []
	skipping = False
	for line in (model_text or "").replace("\r\n", "\n").split("\n"):
		if line.startswith("<!-- issue-pr-audit:"):
			continue
		if re.match(r"^## +Metrics Appendix\s*$", line):
			skipping = True
			continue
		if skipping and line.startswith("## "):
			skipping = False
		if not skipping:
			body_lines.append(line)
	body = "\n".join(body_lines).strip("\n")
	section, parsed = extract_actions_block(body)
	valid_actions: list[dict[str, Any]] = []
	dropped = 0
	outcome = "missing"
	if section is not None:
		if isinstance(parsed, list):
			valid_actions, dropped = validate_actions(parsed, digest, body)
			expected = {
				entry.get("display") for entry in digest.get("blocked") or []
				if isinstance(entry, dict) and entry.get("actionable") and not entry.get("omitted")
			}
			uncovered = expected - {action["item"] for action in valid_actions}
			outcome = "partial" if dropped or uncovered else "valid"
		body_split = body.split("\n")
		start, end = _actions_section_bounds(body_split) or (len(body_split), len(body_split))
		rendered = [
			f"- {action['item']} — {action['kind']} — {action['category']} — {action['cause'] or 'none'} — {action['reason']}"
			for action in valid_actions
		] or ["none"]
		body = "\n".join(body_split[:start + 1] + rendered + ([""] if end < len(body_split) else []) + body_split[end:]).strip("\n")
	# #10730 (plan Phase 6 step 7): one script-written, counts-only line per
	# redacted act-scope repository under ``## Coverage`` (0/0 here); the
	# private pass replaces it with its counts. A model-written line is dropped.
	body = insert_private_coverage(body, private_coverage_counts(digest, {}, 0))
	if actions_result is not None:
		run_text = str(digest.get("run_id") or 0)
		actions_result.update({
			"outcome": outcome,
			"actions": valid_actions,
			"dropped": dropped,
			"run_id": int(run_text) if run_text.isdigit() else 0,
		})
	marker = (
		f"<!-- issue-pr-audit: window_start={digest['window_start']} window_end={digest['window_end']} "
		f"run={int(digest['run_id'])} repos={len(digest.get('coverage') or [])} -->"
	)
	api = digest.get("api") or {}
	appendix = [
		"## Metrics Appendix",
		"",
		f"- API calls: rest={api.get('rest', 0)} graphql={api.get('graphql', 0)} failed={api.get('failed', 0)}",
		f"- Items in window: {len(digest.get('items') or [])}; flagged: {sum(1 for entry in digest.get('items') or [] if entry.get('flagged'))}; "
		f"deep-reviewed: {sum(1 for entry in digest.get('items') or [] if entry.get('deep'))}; blocked: {len(digest.get('blocked') or [])}",
		(
			f"- Left out at the model input size cap: new blocked {sum(1 for entry in digest.get('blocked') or [] if entry.get('new') and entry.get('omitted'))}; "
			f"flagged {sum(1 for entry in digest.get('items') or [] if entry.get('deep') and entry.get('omitted'))}; "
			f"clean sample {sum(1 for entry in digest.get('items') or [] if entry.get('sample') and not entry.get('flagged') and entry.get('omitted'))}; "
			f"known blocked {sum(1 for entry in digest.get('blocked') or [] if not entry.get('new') and entry.get('omitted'))}"
		),
		f"- Open earlier audit report PRs (window re-read): {len(digest.get('earlier_open_reports') or [])}",
		f"- Queued behind the work-in-progress cap (not blocked): {sum(int(cov.get('queued') or 0) for cov in digest.get('coverage') or [] if isinstance(cov, dict))}",
		f"- Actions: actions={len(valid_actions)} actions_dropped={dropped}",
		(
			"- Plan autopilot status not readable (no status issue, unreadable marker or parser unavailable): "
			f"{sum(1 for cov in digest.get('coverage') or [] if isinstance(cov, dict) and cov.get('autopilot') in AUTOPILOT_UNREADABLE_OUTCOMES)}"
		),
	]
	for key in sorted(metrics):
		if re.fullmatch(r"[a-z_]{1,40}", key) and re.fullmatch(r"[A-Za-z0-9_.:=/ -]{0,120}", metrics[key] or ""):
			appendix.append(f"- {key.replace('_', ' ')}: {metrics[key]}")
	return f"{marker}\n{body}\n\n" + "\n".join(appendix) + "\n"


# --- private pass (#10730) -------------------------------------------------------
#
# D11: consumer items of a private repository reach the public pass as
# metadata only. The private pass gives the model their full text in a second,
# credential-free call; its input and output stay in the runner temp workdir
# (mode 0600) and never reach the report, a log line, an upload or a commit.
# The report gets script-written counts only (``insert_private_coverage``).

PRIVATE_FIX_ID_RE = re.compile(r"^PRV-[0-9]{3}$")
PRIVATE_MAX_ITEMS_DEFAULT = 20
PRIVATE_MAX_ITEMS_LIMIT = 50
PRIVATE_LEAK_TITLE_MIN = 12
PRIVATE_BARE_NAME_MIN = 4
PRIVATE_FIX_TARGETS = ("upstream", "item_repo")
PRIVATE_DISPLAY_RE = re.compile(r"^private:[0-9a-f]{8}$")
PRIVATE_COVERAGE_LINE_RE = re.compile(r"^- private:[0-9a-f]{8} private pass: items=[0-9]+ actions=[0-9]+$")
COVERAGE_HEADING_RE = re.compile(r"^## +Coverage\s*$")
PRIVATE_FENCE_RE = re.compile(r"^```[A-Za-z]*[ \t]*\n(.*)\n[ \t]*```[ \t]*$", re.S)


def _clamp_private_max_items(value: Any) -> int:
	try:
		number = int(value)
	except (TypeError, ValueError):
		return PRIVATE_MAX_ITEMS_DEFAULT
	return max(0, min(PRIVATE_MAX_ITEMS_LIMIT, number))


def private_pass_entries(digest: dict[str, Any], max_items: Any = PRIVATE_MAX_ITEMS_DEFAULT) -> list[dict[str, Any]]:
	"""Blocked entries the private pass reads: redacted, in the act scope,
	actionable and not carried over; new first, then the oldest ``since``,
	at most ``max_items`` (0-50)."""
	eligible = [
		entry for entry in digest.get("blocked") or []
		if isinstance(entry, dict) and entry.get("redacted") and entry.get("act_scope") and entry.get("actionable") and not entry.get("carried_over")
		and isinstance(entry.get("key"), str) and entry["key"] and isinstance(entry.get("display"), str) and entry["display"]
		and isinstance(entry.get("number"), int) and REPO_RE.match(str(entry.get("repo") or ""))
	]
	eligible.sort(key=lambda entry: (not entry.get("new"), str(entry.get("since") or ""), entry["key"]))
	return eligible[:_clamp_private_max_items(max_items)]


def _render_private_entry(entry: dict[str, Any], raw: dict[str, Any], lines: list[str]) -> None:
	lines.append(f"### {entry['key']}")
	lines.append(f"- kind: {'pull request' if entry.get('is_pr') else 'issue'}; state: {entry.get('state') or '?'} {entry.get('state_reason') or ''}".rstrip())
	lines.append(f"- author: {entry.get('author') or '?'} ({entry.get('author_association') or '-'}); creating automation: {entry.get('automation') or 'none (person)'}")
	lines.append(f"- created {entry.get('created_at') or '?'}; blocked since {entry.get('since') or '?'}; {'new' if entry.get('new') else 'known'} blocked item")
	lines.append(wrap_untrusted(f"labels: {', '.join(entry.get('labels') or []) or 'none'}; head ref: {entry.get('head_ref') or '-'}", "labels-and-head-ref"))
	if entry.get("latch"):
		lines.append("- latch:")
		lines.append(wrap_untrusted(str(entry["latch"]), "latch"))
	lines.append("- act: actionable (give exactly one entry in actions)")
	lines.append(wrap_untrusted(str(entry.get("title") or "")[:TITLE_MAX], "title"))
	if entry.get("body"):
		lines.append(wrap_untrusted(str(entry["body"]), "body"))
	for comment in entry.get("comments") or []:
		if isinstance(comment, dict):
			lines.append(wrap_untrusted(f"{comment.get('author', '')} at {comment.get('at', '')}:\n{comment.get('body', '')}", "comment"))
	# The public input leaves a redacted item's log tail out; collect kept it.
	log_text = (raw.get("logs") or {}).get(entry["key"], "") if isinstance(raw.get("logs"), dict) else ""
	if isinstance(log_text, str) and log_text:
		lines.append(wrap_untrusted(tail_log(log_text), "failed-job-log-tail"))


def _private_render_parts(digest: dict[str, Any], raw: dict[str, Any], max_items: Any) -> tuple[list[str], list[str], list[dict[str, Any]]]:
	"""``(lines, causes, sent_entries)`` of the private pass input. Whole
	entries are kept or left out at ``MODEL_INPUT_MAX_BYTES``; ``sent_entries``
	are the kept ones, in input order."""
	raw = raw if isinstance(raw, dict) else {}
	entries = private_pass_entries(digest, max_items)
	causes = ["", "## Open ai:workflow-heal issues (a listed cause)"]
	causes += [f"- {heal.get('url', '')} {wrap_untrusted(str(heal.get('title') or ''), 'heal-title')}" for heal in digest.get("heal_issues") or [] if isinstance(heal, dict)] or ["- none"]
	causes += ["", "## Open audit fix issues (a listed cause)"]
	audit_fixes = [fix for fix in digest.get("audit_fix_issues") or [] if isinstance(fix, dict)]
	causes += [f"- {fix.get('url', '')} {wrap_untrusted(str(fix.get('title') or ''), 'audit-fix-title')}" for fix in audit_fixes[:AUDIT_FIX_RENDER_MAX]] or ["- none"]
	lines = [
		"## Private audit data",
		f"Run {int(digest.get('run_id') or 0)}. Each item below is a blocked item of a private consumer repository, under its full key.",
		"",
		"## Private blocked items (one action each)",
	]
	size = len(("\n".join(lines + causes) + "\n").encode("utf-8"))
	budget = MODEL_INPUT_MAX_BYTES - 1024
	sent: list[dict[str, Any]] = []
	for entry in entries:
		chunk: list[str] = []
		_render_private_entry(entry, raw, chunk)
		chunk_size = len(("\n".join(chunk) + "\n").encode("utf-8"))
		if size + chunk_size > budget:
			continue
		lines.extend(chunk)
		size += chunk_size
		sent.append(entry)
	return lines, causes, sent


def private_sent_entries(digest: dict[str, Any], raw: dict[str, Any], max_items: Any = PRIVATE_MAX_ITEMS_DEFAULT) -> list[dict[str, Any]]:
	"""The entries ``render_private_model_input`` actually sends (selection
	plus byte budget), so validation and Coverage counts use the same set."""
	return _private_render_parts(digest, raw, max_items)[2]


def render_private_model_input(digest: dict[str, Any], raw: dict[str, Any], max_items: Any = PRIVATE_MAX_ITEMS_DEFAULT) -> tuple[str, int]:
	"""``(text, item_count)`` of the private pass input. Whole entries are kept
	or left out at ``MODEL_INPUT_MAX_BYTES``; ``item_count`` counts the kept ones."""
	lines, causes, sent = _private_render_parts(digest, raw, max_items)
	if not sent:
		lines.append("- none")
	return "\n".join(lines + causes) + "\n", len(sent)


def private_fix_leaks(fix: dict[str, Any], redacted_repos: list[str] | set[str], redacted_titles: list[str]) -> bool:
	"""True when an upstream fix's text names a redacted repository (full name,
	``github.com/<owner>/<name>``, bare name of 4+ characters) or the title
	(12+ normalised characters) of a redacted item, case-insensitively."""
	text = "\n".join(str(fix.get(field) or "") for field in ("title", "root_cause", "change", "tests"))
	lower = text.lower()
	normalized = f" {normalize_title(text)} "
	for repo in redacted_repos:
		full = str(repo or "").strip().lower()
		if not full:
			continue
		name = full.rpartition("/")[2]
		if full in lower or f"github.com/{full}" in lower or f" {normalize_title(full)} " in normalized:
			return True
		if len(name) >= PRIVATE_BARE_NAME_MIN and name in lower:
			return True
	for title in redacted_titles:
		key = normalize_title(str(title or ""))
		if len(key) >= PRIVATE_LEAK_TITLE_MIN and f" {key} " in normalized:
			return True
	return False


def _private_redacted_repos(digest: dict[str, Any], raw: dict[str, Any]) -> list[str]:
	names = {
		record["name"] for record in raw.get("repos") or []
		if isinstance(record, dict) and record.get("redacted") and isinstance(record.get("name"), str) and REPO_RE.match(record["name"])
	}
	names |= {
		entry["repo"] for entry in (digest.get("blocked") or []) + (digest.get("items") or [])
		if isinstance(entry, dict) and entry.get("redacted") and isinstance(entry.get("repo"), str) and REPO_RE.match(entry["repo"])
	}
	return sorted(names)


def _parse_private_json(text: str) -> dict[str, Any] | None:
	"""One JSON object: an optional surrounding code fence is stripped, then
	the first ``{`` through the last ``}`` is tried."""
	body = (text or "").replace("\r\n", "\n").strip()
	match = PRIVATE_FENCE_RE.match(body)
	if match:
		body = match.group(1).strip()
	candidates = [body]
	start, end = body.find("{"), body.rfind("}")
	if start != -1 and end > start:
		candidates.append(body[start:end + 1])
	for candidate in candidates:
		try:
			parsed = json.loads(candidate)
		except (ValueError, RecursionError):
			continue
		if isinstance(parsed, dict):
			return parsed
	return None


def validate_private_output(model_text: str, digest: dict[str, Any], raw: dict[str, Any], max_items: Any = PRIVATE_MAX_ITEMS_DEFAULT) -> dict[str, Any] | None:
	"""The private pass answer -> the ``actions-private.json`` object, or None
	when it does not parse.

	``item`` is the full key in the answer and the digest display
	(``private:<hash>#<n>``) in the result, the form the hold step matches.
	A fix needs a unique ``PRV-###`` id, a known target, known items and a
	title and change; ``item_repo`` names the repository of one of its items.
	An ``upstream`` fix whose text names a redacted repository or item title
	is ``leak_rejected``: its text is dropped, actions citing it become
	``report_only`` (listed in ``leak_downgraded``) and its items are listed
	in ``needs_action``. AUD causes
	are never valid here (the pass writes no report).
	"""
	parsed = _parse_private_json(model_text)
	if parsed is None:
		return None
	raw = raw if isinstance(raw, dict) else {}
	# Only items the model was actually given (byte budget included).
	entries = private_sent_entries(digest, raw, max_items)
	by_key = {entry["key"].lower(): entry for entry in entries}
	redacted_repos = _private_redacted_repos(digest, raw)
	redacted_titles = [
		str(entry.get("title") or "") for entry in (digest.get("blocked") or []) + (digest.get("items") or [])
		if isinstance(entry, dict) and entry.get("redacted") and entry.get("title")
	]
	fixes: list[dict[str, Any]] = []
	needs_action: list[dict[str, Any]] = []
	seen_ids: set[str] = set()
	fixes_dropped = 0
	fixes_in = parsed.get("fixes") if isinstance(parsed.get("fixes"), list) else []
	for fix_in in fixes_in:
		if not isinstance(fix_in, dict):
			fixes_dropped += 1
			continue
		fix_id = fix_in.get("id").strip() if isinstance(fix_in.get("id"), str) else ""
		target = fix_in.get("target")
		if not PRIVATE_FIX_ID_RE.match(fix_id) or fix_id in seen_ids or target not in PRIVATE_FIX_TARGETS:
			fixes_dropped += 1
			continue
		seen_ids.add(fix_id)
		item_entries: list[dict[str, Any]] = []
		for item in fix_in.get("items") if isinstance(fix_in.get("items"), list) else []:
			entry = by_key.get(item.strip().lower()) if isinstance(item, str) else None
			if entry is not None and entry not in item_entries:
				item_entries.append(entry)
		repo = ""
		if target == "item_repo":
			wanted = str(fix_in.get("repo") or "").strip().lower()
			repo = next((entry["repo"] for entry in item_entries if str(entry.get("repo") or "").lower() == wanted), "")
		fix = {
			"id": fix_id,
			"target": target,
			"repo": repo,
			"title": _clean_action_text(fix_in.get("title"), ACTION_TITLE_MAX, False),
			"root_cause": _clean_action_text(fix_in.get("root_cause"), ACTION_INSTRUCTIONS_MAX, True),
			"change": _clean_action_text(fix_in.get("change"), ACTION_INSTRUCTIONS_MAX, True),
			"tests": _clean_action_text(fix_in.get("tests"), ACTION_INSTRUCTIONS_MAX, True),
			"items": [entry["display"] for entry in item_entries],
			"outcome": "valid",
		}
		if not item_entries or (target == "item_repo" and not repo) or not fix["title"] or not fix["change"]:
			fixes_dropped += 1
			continue
		if target == "upstream" and private_fix_leaks(fix, redacted_repos, redacted_titles):
			fix.update({"title": "", "root_cause": "", "change": "", "tests": "", "outcome": "leak_rejected"})
			for entry in item_entries:
				if not any(need["item"] == entry["display"] for need in needs_action):
					needs_action.append({"item": entry["display"], "repo": entry["repo"], "number": entry["number"], "reason": "leak_rejected"})
		fixes.append(fix)
	valid_ids = {fix["id"] for fix in fixes if fix["outcome"] == "valid"}
	rejected_ids = {fix["id"] for fix in fixes if fix["outcome"] == "leak_rejected"}
	mapped: list[dict[str, Any]] = []
	# Parallel to ``mapped``: True when that copy cited a leak-rejected fix
	# and was turned report_only.
	mapped_downgraded: list[bool] = []
	actions_dropped = 0
	for action in parsed.get("actions") if isinstance(parsed.get("actions"), list) else []:
		entry = by_key.get(action["item"].strip().lower()) if isinstance(action, dict) and isinstance(action.get("item"), str) else None
		if entry is None:
			actions_dropped += 1
			continue
		copy = dict(action)
		copy["item"] = entry["display"]
		cause = copy.get("cause").strip() if isinstance(copy.get("cause"), str) else ""
		downgraded = cause in rejected_ids
		if downgraded:
			copy.update({"kind": "report_only", "cause": "", "step": {}})
		mapped.append(copy)
		mapped_downgraded.append(downgraded)
	scoped_digest = {"blocked": entries, "heal_issues": digest.get("heal_issues") or [], "audit_fix_issues": digest.get("audit_fix_issues") or []}
	actions, dropped = validate_actions(mapped, scoped_digest, "", extra_causes=valid_ids)
	# Items whose kept action (validate_actions keeps the first valid one per
	# item; its only cross-element state is that per-item ``seen`` set) is a
	# downgraded copy: only these keep their public action (cmd_validate_private).
	# A downgraded copy that validate_actions dropped (duplicate, no reason, bad
	# category) does not mark its item.
	survivor_downgraded: dict[str, bool] = {}
	for copy, downgraded in zip(mapped, mapped_downgraded):
		if copy["item"] in survivor_downgraded:
			continue
		if validate_actions([copy], scoped_digest, "", extra_causes=valid_ids)[0]:
			survivor_downgraded[copy["item"]] = downgraded
	leak_downgraded = [item for item, downgraded in survivor_downgraded.items() if downgraded]
	run_text = str(digest.get("run_id") or 0)
	counts = {
		"items": len(entries),
		"fixes": len(fixes),
		"upstream": sum(1 for fix in fixes if fix["target"] == "upstream" and fix["outcome"] == "valid"),
		"item_repo": sum(1 for fix in fixes if fix["target"] == "item_repo" and fix["outcome"] == "valid"),
		"leak_rejected": len(rejected_ids),
		"fixes_dropped": fixes_dropped,
		"actions": len(actions),
		"actions_dropped": actions_dropped + dropped,
	}
	return {
		"version": 1,
		"run_id": int(run_text) if run_text.isdigit() else 0,
		"actions": actions,
		"fixes": fixes,
		"needs_action": needs_action,
		"leak_downgraded": leak_downgraded,
		"counts": counts,
	}


def private_coverage_counts(digest: dict[str, Any], result: dict[str, Any], max_items: Any = PRIVATE_MAX_ITEMS_DEFAULT, raw: dict[str, Any] | None = None) -> dict[str, tuple[int, int]]:
	"""``{private:<hash>: (items, actions)}`` for every redacted act-scope
	repository with a blocked entry: items sent to the private pass, valid
	private actions."""
	counts: dict[str, list[int]] = {}
	for entry in digest.get("blocked") or []:
		if isinstance(entry, dict) and entry.get("redacted") and entry.get("act_scope"):
			display = str(entry.get("display") or "").partition("#")[0]
			if PRIVATE_DISPLAY_RE.match(display):
				counts.setdefault(display, [0, 0])
	for entry in private_sent_entries(digest, raw or {}, max_items):
		display = entry["display"].partition("#")[0]
		if display in counts:
			counts[display][0] += 1
	for action in (result or {}).get("actions") or []:
		display = str(action.get("item") or "").partition("#")[0] if isinstance(action, dict) else ""
		if display in counts:
			counts[display][1] += 1
	return {display: (value[0], value[1]) for display, value in counts.items()}


def insert_private_coverage(report_text: str, counts_by_repo: dict[str, tuple[int, int]]) -> str:
	"""One ``- private:<hash> private pass: items=<n> actions=<n>`` line per
	repository right under ``## Coverage`` (counts and hash only). Lines of an
	earlier call are replaced; without the heading the text is unchanged."""
	lines = (report_text or "").split("\n")
	kept = [line for line in lines if not PRIVATE_COVERAGE_LINE_RE.match(line)]
	index = next((position for position, line in enumerate(kept) if COVERAGE_HEADING_RE.match(line)), None)
	if index is None:
		return report_text
	added = [
		f"- {display} private pass: items={int(items)} actions={int(actions)}"
		for display, (items, actions) in sorted(counts_by_repo.items()) if PRIVATE_DISPLAY_RE.match(display)
	]
	return "\n".join(kept[:index + 1] + added + kept[index + 1:])


# --- state ---------------------------------------------------------------------


def load_state(path: Path) -> dict[str, Any]:
	"""The committed state; missing or unreadable is an empty v1 state (24-hour first lookback)."""
	try:
		data = json.loads(path.read_text(encoding="utf-8"))
	except (OSError, ValueError):
		return {"version": STATE_VERSION, "repos": {}, "blocked": {}, "last_tg_date": ""}
	if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
		return {"version": STATE_VERSION, "repos": {}, "blocked": {}, "last_tg_date": ""}
	return data


def filed_reports_of(state: dict[str, Any]) -> list[str]:
	"""``filed_reports`` of a state (#10602): report file names only; missing is empty."""
	value = state.get("filed_reports") if isinstance(state, dict) else None
	if not isinstance(value, list):
		return []
	return sorted({name for name in value if isinstance(name, str) and REPORT_NAME_RE.match(name)})


def _merge_filed_reports(current: list[str], complete: Any) -> list[str]:
	"""Sorted, deduplicated, the newest ``FILED_REPORTS_MAX`` kept (names sort by date)."""
	names = set(current)
	if isinstance(complete, list):
		names |= {name for name in complete if isinstance(name, str) and REPORT_NAME_RE.match(name)}
	ordered = sorted(names, key=_report_sort_key)
	return sorted(ordered[-FILED_REPORTS_MAX:]) if ordered else []


def _report_sort_key(name: str) -> tuple[str, int]:
	match = REPORT_NAME_RE.match(name)
	if not match:
		return ("", 0)
	return (match.group(1), int((match.group(2) or "-1")[1:]))


def state_update(next_state: dict[str, Any], digest: dict[str, Any], today: str, *, act_result: dict[str, Any] | None = None) -> dict[str, Any]:
	"""The state to commit: classify's next state, plus today's Telegram date when a report goes out.

	#10602: ``act_result`` (``act-issues.json``) adds its ``complete_reports``
	to ``filed_reports``.
	"""
	final = json.loads(json.dumps(next_state))
	final["filed_reports"] = _merge_filed_reports(filed_reports_of(final), (act_result or {}).get("complete_reports") if isinstance(act_result, dict) else None)
	if not final["filed_reports"]:
		final.pop("filed_reports", None)
	if digest.get("blocked"):
		final["last_tg_date"] = today
	# A new blocked item the model never saw (left out at the input size cap)
	# keeps its since but loses its fingerprint, so the next run treats it as
	# new again and diagnoses it (G4).
	for entry in digest.get("blocked") or []:
		if not (isinstance(entry, dict) and entry.get("new") and entry.get("omitted") and isinstance(entry.get("number"), int)):
			continue
		state_key = item_key(repo_display(str(entry.get("repo") or ""), bool(entry.get("redacted"))), entry["number"])
		if isinstance((final.get("blocked") or {}).get(state_key), dict):
			final["blocked"][state_key]["fingerprint"] = ""
	# A deep-reviewed flagged item the model never saw (left out at the input
	# size cap) holds its repository's cursor at the item's earliest in-window
	# event, so the next run's window still holds it and reviews it (G3).
	cursor_floor = {cov.get("repo"): parse_time(cov.get("cursor")) for cov in digest.get("coverage") or [] if isinstance(cov, dict)}
	for entry in digest.get("items") or []:
		if not (isinstance(entry, dict) and entry.get("deep") and entry.get("omitted")):
			continue
		display = repo_display(str(entry.get("repo") or ""), bool(entry.get("redacted")))
		repo_state = (final.get("repos") or {}).get(display)
		if not isinstance(repo_state, dict):
			continue
		floor = cursor_floor.get(display)
		stamps = [stamp for stamp in (parse_time(entry.get(field)) for field in ("created_at", "closed_at", "merged_at")) if stamp is not None and (floor is None or stamp >= floor)]
		hold = min(stamps) if stamps else floor
		current = parse_time(repo_state.get("cursor"))
		if hold is not None and (current is None or hold < current):
			repo_state["cursor"] = fmt_time(hold)
	final["repos"] = dict(sorted((final.get("repos") or {}).items()))
	final["blocked"] = dict(sorted((final.get("blocked") or {}).items()))
	return final


# --- purge ---------------------------------------------------------------------


def purge_candidates(checkout: Path, *, today: dt.date, retention_days: int, processing_report: Path, in_flight: set[str] | None, log: Callable[[str], None] = print, filed_reports: set[str] | None = None) -> list[str]:
	"""D1: old audit reports the purge may delete (processed, not in flight, past the window).

	Fails closed: no processing report or no in-flight list (``None``) purges nothing.
	The state file never matches the report name pattern.
	#10602: a report in ``filed_reports`` (every plan filed as an issue) counts
	as processed too; with such names an unreadable processing report no longer
	blocks the purge of those reports.
	"""
	if in_flight is None:
		log("ISSUE_PR_AUDIT_PURGE reason=in_flight_unavailable")
		return []
	filed = {name for name in (filed_reports or set()) if isinstance(name, str) and REPORT_NAME_RE.match(name)}
	try:
		listing = processing_report.read_text(encoding="utf-8", errors="replace")
	except OSError:
		if not filed:
			log("ISSUE_PR_AUDIT_PURGE reason=processing_report_unavailable")
			return []
		listing = ""
	cutoff = today - dt.timedelta(days=retention_days)
	purged = []
	for path in sorted((checkout / "analysis").glob(REPORT_GLOB)):
		match = REPORT_NAME_RE.match(path.name)
		if not match or path.is_symlink() or not path.is_file():
			continue
		try:
			stamp = dt.date.fromisoformat(match.group(1))
		except ValueError:
			continue
		if stamp >= cutoff:
			continue
		rel = f"analysis/{path.name}"
		if rel in in_flight:
			log(f"ISSUE_PR_AUDIT_PURGE doc={rel} reason=in_flight_project")
			continue
		if path.name not in listing and path.name not in filed:
			log(f"ISSUE_PR_AUDIT_PURGE doc={rel} reason=unprocessed")
			continue
		purged.append(rel)
		log(f"ISSUE_PR_AUDIT_PURGE doc={rel} outcome=purged")
	return purged


# --- telegram ------------------------------------------------------------------


def _section(text: str, heading: str) -> str:
	match = re.search(rf"^## +{re.escape(heading)}\s*$(.*?)(?=^## |\Z)", text or "", re.M | re.S)
	return match.group(1) if match else ""


def report_counts(report: str) -> dict[str, int]:
	return {
		"unnecessary": len(re.findall(r"^- \S", _section(report, "Unnecessary Items"), re.M)),
		"misresolved": len(re.findall(r"^- \S", _section(report, "Incorrectly Resolved Items"), re.M)),
		"plans": len(re.findall(r"^### AUD-[0-9]{3}:", _section(report, "Fix Plans"), re.M)),
	}


def _clean_text(text: str, limit: int) -> str:
	text = re.sub(r"\s+", " ", CONTROL_RE.sub("", text or "")).strip()
	return text if len(text) <= limit else text[: limit - 1] + "…"


def blocked_causes(report: str) -> dict[str, tuple[str, str]]:
	"""``{display: (cause, plan_or_tracking)}`` from the report's Blocked Items lines."""
	causes: dict[str, tuple[str, str]] = {}
	for line in _section(report, "Blocked Items").splitlines():
		if not line.startswith("- "):
			continue
		parts = [part.strip() for part in line[2:].split(" — ")]
		if len(parts) >= 5:
			causes[parts[0]] = (parts[3], parts[4])
	return causes


# #11296 (Phase 7): the "Needs your action" section. The reason tuple is also
# the display order; the labels are fixed script text.
NEEDS_ACTION_REASONS = ("operator_step", "approval", "decision", "cycle_cap", "hold_overdue", "leak_rejected")
NEEDS_ACTION_SECTION_LABELS = {
	"operator_step": "Operator step:",
	"approval": "Approval:",
	"decision": "Decision:",
	"cycle_cap": "Hold cycle cap reached:",
	"hold_overdue": "Hold overdue:",
	"leak_rejected": "Private fix rejected (leak):",
}
# Must match scripts/operator_step_issue.py TITLE and LABEL (a test pins it).
OPERATOR_TRACKER_TITLE = "Operator steps waiting"
OPERATOR_TRACKER_LABEL = "ai:operator-step"
# Script-only hand-off of the private pass's leak_rejected items (repo, number,
# reason; mode 0600, RUNNER_TEMP only), written by validate-private and read by
# the telegram command. Not a private-pass file: deliver's cleanup keeps it.
ACT_PRIVATE_NEEDS_NAME = "act-private-needs.json"


def _read_act_file(path: Path) -> dict[str, Any] | list[Any] | None:
	"""A workdir act file, or None when it is missing, unreadable or not JSON."""
	try:
		return _read_json(path) if path.is_file() else None
	except (OSError, ValueError, RecursionError):
		return None


def _act_item_url(value: Any, repo: str, number: int, digest_urls: dict[tuple[str, int], str]) -> str:
	if isinstance(value, str) and EARLIER_REPORT_URL_RE.match(value):
		return value
	fallback = digest_urls.get((repo.lower(), number), "")
	if EARLIER_REPORT_URL_RE.match(fallback):
		return fallback
	return f"https://github.com/{repo}/issues/{number}"


def load_act_results(work: Path, raw: dict[str, Any], digest: dict[str, Any]) -> dict[str, Any] | None:
	"""The act results for the Telegram section, or None when neither
	``act-items.json`` nor ``act-issues.json`` is in the workdir (the message
	then stays byte-identical to the one without act steps).

	Output: ``{"needs": [{"repo", "number", "reason", "url"}], "trackers":
	[{"repo", "url"}], "filed": n, "held": n, "resumed": n}``. Only script
	values reach it: a validated repo, a positive int number, a reason from
	``NEEDS_ACTION_REASONS`` and a github.com issue/pull URL (else one built
	here). A malformed file counts as absent. Never raises; no API call.
	"""
	items_path = work / "act-items.json"
	issues_path = work / "act-issues.json"
	if not items_path.is_file() and not issues_path.is_file():
		return None
	raw = raw if isinstance(raw, dict) else {}
	digest = digest if isinstance(digest, dict) else {}
	items_doc = _read_act_file(items_path)
	issues_doc = _read_act_file(issues_path)
	private_doc = _read_act_file(work / ACT_PRIVATE_NEEDS_NAME)
	items_doc = items_doc if isinstance(items_doc, dict) else {}
	issues_doc = issues_doc if isinstance(issues_doc, dict) else {}
	digest_urls: dict[tuple[str, int], str] = {}
	for entry in digest.get("blocked") or []:
		if isinstance(entry, dict) and isinstance(entry.get("repo"), str) and isinstance(entry.get("number"), int) and isinstance(entry.get("url"), str):
			digest_urls.setdefault((entry["repo"].lower(), entry["number"]), entry["url"])
	sources: list[Any] = []
	if isinstance(items_doc.get("needs_action"), list):
		sources.extend(items_doc["needs_action"])
	if isinstance(private_doc, list):
		sources.extend(private_doc)
	needs: list[dict[str, Any]] = []
	seen: set[tuple[str, int, str]] = set()
	for entry in sources:
		if not isinstance(entry, dict):
			continue
		repo, number, reason = entry.get("repo"), entry.get("number"), entry.get("reason")
		if reason not in NEEDS_ACTION_REASONS or not isinstance(repo, str) or not REPO_RE.match(repo):
			continue
		if isinstance(number, bool) or not isinstance(number, int) or number <= 0:
			continue
		key = (repo.lower(), number, reason)
		if key in seen:
			continue
		seen.add(key)
		needs.append({"repo": repo, "number": number, "reason": reason, "url": _act_item_url(entry.get("url"), repo, number, digest_urls)})
	trackers: list[dict[str, Any]] = []
	scope = _act_scope_set(raw)
	tracker_repos: set[str] = set()
	for record in raw.get("repos") or []:
		if not isinstance(record, dict):
			continue
		name = record.get("name")
		if not isinstance(name, str) or not REPO_RE.match(name) or name.lower() not in scope or name.lower() in tracker_repos:
			continue
		for item in record.get("open") or []:
			if not isinstance(item, dict) or item.get("is_pr") or item.get("title") != OPERATOR_TRACKER_TITLE:
				continue
			labels = item.get("labels") if isinstance(item.get("labels"), list) else []
			number = item.get("number")
			if OPERATOR_TRACKER_LABEL not in labels or isinstance(number, bool) or not isinstance(number, int) or number <= 0:
				continue
			url = item.get("url")
			if not (isinstance(url, str) and EARLIER_REPORT_URL_RE.match(url)):
				url = f"https://github.com/{name}/issues/{number}"
			trackers.append({"repo": name, "url": url})
			tracker_repos.add(name.lower())
			break
	issues = issues_doc.get("issues") if isinstance(issues_doc.get("issues"), dict) else {}
	filed = sum(1 for value in issues.values() if isinstance(value, dict) and value.get("outcome") == "filed")
	rows = [row for row in (items_doc.get("items") if isinstance(items_doc.get("items"), list) else []) if isinstance(row, dict)]
	held = sum(1 for row in rows if row.get("action") == "fix_issue" and row.get("outcome") == "placed")
	resumed = sum(1 for row in rows if row.get("action") == "resume" and row.get("outcome") == "met")
	return {"needs": needs, "trackers": trackers, "filed": filed, "held": held, "resumed": resumed}


def render_needs_action(act: dict[str, Any]) -> tuple[list[str], int]:
	"""The section lines and its entry count (needs entries plus tracker
	lines; the "Acted today" line is not an entry). At most ``TG_MAX_ITEMS``
	entry lines, then ``… and N more``."""
	needs = [entry for entry in act.get("needs") or [] if isinstance(entry, dict)]
	trackers = [entry for entry in act.get("trackers") or [] if isinstance(entry, dict)]
	total = len(needs) + len(trackers)
	lines = [f"Needs your action ({total})"]
	listed = 0
	for reason in NEEDS_ACTION_REASONS:
		group = [entry for entry in needs if entry.get("reason") == reason]
		if not group or listed >= TG_MAX_ITEMS:
			continue
		lines.append(NEEDS_ACTION_SECTION_LABELS[reason])
		for entry in group:
			if listed >= TG_MAX_ITEMS:
				break
			lines.append(f"- {entry['repo']}#{entry['number']} — {entry['url']}")
			listed += 1
	if trackers and listed < TG_MAX_ITEMS:
		lines.append("Operator steps waiting:")
		for entry in trackers:
			if listed >= TG_MAX_ITEMS:
				break
			lines.append(f"- {entry['repo']} — {entry['url']}")
			listed += 1
	if total > listed:
		lines.append(f"… and {total - listed} more")
	lines.append(f"Acted today: {int(act.get('filed') or 0)} issues filed, {int(act.get('held') or 0)} items held, {int(act.get('resumed') or 0)} resumed")
	return lines, total


def telegram_decision(digest: dict[str, Any] | None, state: dict[str, Any], today: str, cache_hit: bool, when_empty: bool, section_entries: int = 0) -> tuple[bool, str]:
	if digest is None:
		return False, "no_digest"
	if cache_hit or state.get("last_tg_date") == today:
		return False, "already_sent_today"
	# #11296: a non-empty "Needs your action" section sends on a day with no
	# blocked items too.
	if not digest.get("blocked") and not when_empty and section_entries == 0:
		return False, "empty"
	return True, "ok"


def _prepend_needs_action(parts: list[str], act: dict[str, Any]) -> list[str]:
	"""#11296: the section first, merged into part 1 when it fits, else as its
	own leading part(s); the existing parts are not changed otherwise. Split
	leading parts repeat the section header with an ``(i/k)`` marker."""
	section_lines, _ = render_needs_action(act)
	section_lines = [line[: TG_PART_LIMIT - 1] for line in section_lines]
	section = "\n".join(section_lines)
	if parts and len(section) + 2 + len(parts[0]) <= TG_PART_LIMIT:
		return [f"{section}\n\n{parts[0]}", *parts[1:]]
	header, body = section_lines[0], section_lines[1:]
	# Room for the header line and its " (i/k)" marker, as in the blocked parts.
	budget = TG_PART_LIMIT - len(header) - 12
	chunks: list[list[str]] = [[]]
	size = 0
	for line in body:
		line = line[: budget - 1]
		if chunks[-1] and size + len(line) + 1 > budget:
			chunks.append([])
			size = 0
		chunks[-1].append(line)
		size += len(line) + 1
	total = len(chunks)
	leading = [
		"\n".join([header if total == 1 else f"{header} ({index}/{total})", *chunk])[:TG_PART_LIMIT]
		for index, chunk in enumerate(chunks, 1)
	]
	return [*leading, *parts]


def render_telegram(digest: dict[str, Any], report: str | None, today: str, link: str, now: dt.datetime | None = None, act: dict[str, Any] | None = None) -> list[str]:
	"""Parts of at most 3,900 characters, ``(i/n)`` marked; plain text (no parse mode).

	#11296: with ``act`` (``load_act_results``) the "Needs your action"
	section goes first; with ``act=None`` the output is unchanged."""
	parts = _render_telegram_blocked(digest, report, today, link, now)
	if act is None:
		return parts
	return _prepend_needs_action(parts, act)


def _render_telegram_blocked(digest: dict[str, Any], report: str | None, today: str, link: str, now: dt.datetime | None = None) -> list[str]:
	"""The blocked-items parts (the message before #11296)."""
	now = now or utc_now()
	causes = blocked_causes(report) if report else {}
	blocked = digest.get("blocked") or []
	repos = sorted({entry["repo"] for entry in blocked})
	new = sum(1 for entry in blocked if entry.get("new"))
	header = f"🧱 Blocked items — {today} — {len(blocked)} across {len(repos)} repos ({new} new)"
	lines: list[str] = []
	listed = 0
	for repo in repos:
		entries = [entry for entry in blocked if entry["repo"] == repo]
		group: list[str] = []
		for entry in entries:
			if listed >= TG_MAX_ITEMS:
				break
			cause, ref = causes.get(entry["display"], ("diagnosis unavailable" if report is None else entry.get("latch", ""), "-"))
			cause_limit = 160
			if entry.get("autopilot_note"):
				# #12684: the age and the holder always appear, whatever the model wrote.
				cause, cause_limit = str(entry["autopilot_note"]), 400
			group.append(
				f"#{entry['number']} {_clean_text(entry.get('title', ''), TELEGRAM_TITLE_MAX)} · {format_age(parse_time(entry.get('since')), now)}"
				f" · {_clean_text(cause, cause_limit)} · {_clean_text(ref, 120)}"
			)
			listed += 1
		if group:
			lines.append(repo)
			lines.extend(group)
	if len(blocked) > listed:
		lines.append(f"… and {len(blocked) - listed} more")
	counts = report_counts(report or "")
	footer = f"Audit: {counts['unnecessary']} unnecessary · {counts['misresolved']} mis-resolved · {counts['plans']} fix plans — {link}"
	budget = TG_PART_LIMIT - len(header) - 12
	chunks: list[list[str]] = [[]]
	size = 0
	for line in lines + ["", footer]:
		line = line[: budget - 1]
		if chunks[-1] and size + len(line) + 1 > budget:
			chunks.append([])
			size = 0
		chunks[-1].append(line)
		size += len(line) + 1
	total = len(chunks)
	parts = []
	for index, chunk in enumerate(chunks, 1):
		title = header if total == 1 else f"{header} ({index}/{total})"
		parts.append("\n".join([title, *chunk]).rstrip()[:TG_PART_LIMIT])
	return parts


# --- command line ----------------------------------------------------------------


def _read_json(path: Path) -> Any:
	return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, value: Any) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	tmp = path.with_name(path.name + ".tmp")
	tmp.write_text(json.dumps(value, indent=1, sort_keys=True) + "\n", encoding="utf-8")
	os.replace(tmp, path)


def _workdir(args: argparse.Namespace) -> Path:
	path = Path(args.workdir or os.path.join(os.environ.get("RUNNER_TEMP") or "/tmp", "issue-pr-audit"))
	path.mkdir(parents=True, exist_ok=True)
	return path


def cmd_collect(args: argparse.Namespace) -> int:
	work = _workdir(args)
	host = os.environ.get("GITHUB_REPOSITORY", "")
	if not REPO_RE.match(host):
		print("::error::ISSUE_PR_AUDIT collect needs GITHUB_REPOSITORY=owner/repo", file=sys.stderr)
		return 2
	run_id = int(os.environ.get("GITHUB_RUN_ID") or 0) if (os.environ.get("GITHUB_RUN_ID") or "0").isdigit() else 0
	settings = load_settings()
	state = load_state(Path(args.state))
	raw = collect(GhTransport(), host=host, run_id=run_id, state=state, settings=settings, checkout=Path(args.checkout))
	_write_json(work / "raw.json", raw)
	return 0


def cmd_classify(args: argparse.Namespace) -> int:
	work = _workdir(args)
	digest, next_state = classify(_read_json(work / "raw.json"), load_state(Path(args.state)), load_settings())
	_write_json(work / "digest.json", digest)
	_write_json(work / "state-next.json", next_state)
	return 0


def cmd_render_input(args: argparse.Namespace) -> int:
	work = _workdir(args)
	digest = _read_json(work / "digest.json")
	(work / "model-input.md").write_text(render_model_input(digest), encoding="utf-8")
	# The omitted marks set by render_model_input go back into the digest the
	# report check reads.
	_write_json(work / "digest.json", digest)
	return 0


def cmd_finalize(args: argparse.Namespace) -> int:
	work = _workdir(args)
	metrics = {}
	for pair in args.metric or []:
		key, _, value = pair.partition("=")
		metrics[key] = value
	model_text = Path(args.model_output).read_text(encoding="utf-8", errors="replace") if Path(args.model_output).is_file() else ""
	actions_result: dict[str, Any] = {}
	Path(args.out).write_text(finalize_report(model_text, _read_json(work / "digest.json"), metrics, actions_result), encoding="utf-8")
	# #10515: actions.json exists only when the Actions block parsed; a stale
	# file from an earlier attempt is removed. The log line holds counts only.
	actions_out = Path(args.actions_out) if args.actions_out else work / "actions.json"
	outcome = actions_result.get("outcome", "missing")
	if outcome in ("valid", "partial"):
		_write_json(actions_out, {"version": 1, "run_id": actions_result.get("run_id", 0), "actions": actions_result.get("actions") or []})
	else:
		actions_out.unlink(missing_ok=True)
	print(f"ISSUE_PR_AUDIT_ACTIONS outcome={outcome} count={len(actions_result.get('actions') or [])} dropped={int(actions_result.get('dropped') or 0)}")
	return 0


def cmd_state_update(args: argparse.Namespace) -> int:
	work = _workdir(args)
	act_path = work / "act-issues.json"
	act_result = None
	if act_path.is_file():
		try:
			act_result = _read_json(act_path)
		except (OSError, ValueError):
			act_result = None
	final = state_update(_read_json(work / "state-next.json"), _read_json(work / "digest.json"), args.today or utc_now().strftime("%Y-%m-%d"), act_result=act_result if isinstance(act_result, dict) else None)
	_write_json(Path(args.out), final)
	return 0


def cmd_purge(args: argparse.Namespace) -> int:
	in_flight: set[str] | None = None
	if args.in_flight_file and Path(args.in_flight_file).is_file():
		in_flight = {line.strip() for line in Path(args.in_flight_file).read_text(encoding="utf-8").splitlines() if line.strip()}
	today = dt.date.fromisoformat(args.today) if args.today else utc_now().date()
	retention = args.retention_days if args.retention_days and args.retention_days > 0 else 30
	filed = set(filed_reports_of(load_state(Path(args.state)))) if args.state else set()
	for doc in purge_candidates(Path(args.checkout), today=today, retention_days=retention, processing_report=Path(args.processing_report), in_flight=in_flight, log=lambda line: print(line, file=sys.stderr), filed_reports=filed):
		print(doc)
	return 0


def cmd_telegram(args: argparse.Namespace) -> int:
	work = _workdir(args)
	today = args.today or utc_now().strftime("%Y-%m-%d")
	digest_path = work / "digest.json"
	digest = _read_json(digest_path) if digest_path.is_file() else None
	# #11296: the act results (None without act-items.json / act-issues.json).
	act = load_act_results(work, _read_raw_optional(work), digest if isinstance(digest, dict) else {}) if digest is not None else None
	section_entries = render_needs_action(act)[1] if act is not None else 0
	send, reason = telegram_decision(digest, load_state(Path(args.state)), today, args.cache_hit == "true", load_settings()["tg_when_empty"], section_entries)
	out_dir = Path(args.out_dir)
	out_dir.mkdir(parents=True, exist_ok=True)
	for stale in out_dir.glob("part-*.txt"):
		stale.unlink()
	if not send:
		print(f"reason={reason}")
		return 0
	report = Path(args.report).read_text(encoding="utf-8", errors="replace") if args.report and Path(args.report).is_file() else None
	parts = render_telegram(digest, report, today, args.link or "", act=act)
	for index, part in enumerate(parts, 1):
		(out_dir / f"part-{index:03d}.txt").write_text(part, encoding="utf-8")
	print(f"reason=ok parts={len(parts)}")
	return 0


def _write_private_text(path: Path, text: str) -> None:
	"""#10730: write with mode 0600 (a new temp file, then replace), so private
	item text never exists under a wider mode."""
	path.parent.mkdir(parents=True, exist_ok=True)
	tmp = path.with_name(path.name + ".tmp")
	tmp.unlink(missing_ok=True)
	fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
	with os.fdopen(fd, "w", encoding="utf-8") as handle:
		handle.write(text)
	os.replace(tmp, path)


def _read_raw_optional(work: Path) -> dict[str, Any]:
	path = work / "raw.json"
	try:
		raw = _read_json(path) if path.is_file() else {}
	except (OSError, ValueError):
		raw = {}
	return raw if isinstance(raw, dict) else {}


def cmd_render_input_private(args: argparse.Namespace) -> int:
	"""#10730: ``model-input-private.md`` (mode 0600, only with items); stdout is the item count only."""
	work = _workdir(args)
	target = work / "model-input-private.md"
	target.unlink(missing_ok=True)
	text, count = render_private_model_input(_read_json(work / "digest.json"), _read_raw_optional(work), args.max_items)
	if count:
		_write_private_text(target, text)
	print(count)
	return 0


def cmd_validate_private(args: argparse.Namespace) -> int:
	"""#10730: the private answer -> ``actions-private.json`` (mode 0600, only
	when it parsed); public actions for the same items are superseded and the
	report gets the Coverage count lines. The log line holds counts only."""
	work = _workdir(args)
	out = Path(args.out) if args.out else work / "actions-private.json"
	out.unlink(missing_ok=True)
	# #11296: the leak_rejected hand-off for the Telegram section.
	needs_out = work / ACT_PRIVATE_NEEDS_NAME
	needs_out.unlink(missing_ok=True)
	model_path = Path(args.model_output)
	model_text = model_path.read_text(encoding="utf-8", errors="replace") if model_path.is_file() else ""
	digest = _read_json(work / "digest.json")
	raw = _read_raw_optional(work)
	result = validate_private_output(model_text, digest, raw, args.max_items)
	if result is None:
		print("ISSUE_PR_AUDIT_PRIVATE outcome=invalid reason=parse")
		return 0
	_write_private_text(out, json.dumps(result, indent=1, sort_keys=True) + "\n")
	# Script values only (no title, no model text); no file without entries.
	leak_needs = [
		{"repo": need["repo"], "number": need["number"], "reason": "leak_rejected"}
		for need in result.get("needs_action") or []
		if isinstance(need, dict) and need.get("reason") == "leak_rejected" and isinstance(need.get("repo"), str) and isinstance(need.get("number"), int)
		and not isinstance(need.get("number"), bool)
	]
	if leak_needs:
		_write_private_text(needs_out, json.dumps(leak_needs, indent=1, sort_keys=True) + "\n")
	# The report is written before actions.json is rewritten, so a late write
	# failure (the wrapper then drops actions-private.json) never leaves
	# actions.json stripped of the public actions.
	if args.report and Path(args.report).is_file():
		report_path = Path(args.report)
		text = report_path.read_text(encoding="utf-8", errors="replace")
		updated = insert_private_coverage(text, private_coverage_counts(digest, result, args.max_items, raw))
		if updated != text:
			report_path.write_text(updated, encoding="utf-8")
	# D3: the hold step keeps the first action per item, so the public
	# metadata-only action for an item the private pass acted on is removed.
	# A fix_issue citing a PRV-### fix (not filed yet, the hold step skips it
	# as fix_not_filed) and an action turned report_only by a leak-rejected
	# fix do not supersede: the item keeps its public action.
	superseded = 0
	# Built from the actions actually downgraded (not from the rejected fix's
	# items), so a valid private action of an item the fix also names still
	# supersedes, and a downgraded item outside the fix's items keeps its public one.
	leak_items = set(result.get("leak_downgraded") or [])
	private_items = {
		action["item"] for action in result["actions"]
		if action["item"] not in leak_items
		and not (action.get("kind") == "fix_issue" and PRIVATE_FIX_ID_RE.match(str(action.get("cause") or "")))
	}
	public_path = Path(args.actions) if args.actions else work / "actions.json"
	if private_items and public_path.is_file():
		try:
			public = _read_json(public_path)
		except (OSError, ValueError):
			public = None
		if isinstance(public, dict) and isinstance(public.get("actions"), list):
			kept = [action for action in public["actions"] if not (isinstance(action, dict) and action.get("item") in private_items)]
			superseded = len(public["actions"]) - len(kept)
			if superseded:
				public["actions"] = kept
				_write_json(public_path, public)
	counts = result["counts"]
	print(
		f"ISSUE_PR_AUDIT_PRIVATE fixes={counts['fixes']} upstream={counts['upstream']} item_repo={counts['item_repo']} "
		f"leak_rejected={counts['leak_rejected']} actions={counts['actions']} superseded={superseded} dropped={counts['actions_dropped']}"
	)
	return 0


def build_parser() -> argparse.ArgumentParser:
	parser = argparse.ArgumentParser(description="Daily issue/PR audit (#10153).")
	parser.add_argument("--workdir", default="")
	sub = parser.add_subparsers(dest="command", required=True)
	p = sub.add_parser("collect")
	p.add_argument("--state", default=STATE_PATH)
	p.add_argument("--checkout", default=".")
	p.set_defaults(func=cmd_collect)
	p = sub.add_parser("classify")
	p.add_argument("--state", default=STATE_PATH)
	p.set_defaults(func=cmd_classify)
	p = sub.add_parser("render-input")
	p.set_defaults(func=cmd_render_input)
	p = sub.add_parser("finalize")
	p.add_argument("--model-output", required=True)
	p.add_argument("--out", required=True)
	p.add_argument("--metric", action="append")
	p.add_argument("--actions-out", default="")
	p.set_defaults(func=cmd_finalize)
	p = sub.add_parser("state-update")
	p.add_argument("--out", required=True)
	p.add_argument("--today", default="")
	p.set_defaults(func=cmd_state_update)
	p = sub.add_parser("purge")
	p.add_argument("--checkout", default=".")
	p.add_argument("--processing-report", default="analysis/recommendation-processing-report.md")
	p.add_argument("--in-flight-file", default="")
	p.add_argument("--retention-days", type=int, default=30)
	p.add_argument("--today", default="")
	p.add_argument("--state", default="")
	p.set_defaults(func=cmd_purge)
	p = sub.add_parser("telegram")
	p.add_argument("--state", default=STATE_PATH)
	p.add_argument("--report", default="")
	p.add_argument("--link", default="")
	p.add_argument("--cache-hit", default="false")
	p.add_argument("--out-dir", required=True)
	p.add_argument("--today", default="")
	p.set_defaults(func=cmd_telegram)
	p = sub.add_parser("render-input-private")
	p.add_argument("--max-items", type=int, default=PRIVATE_MAX_ITEMS_DEFAULT)
	p.set_defaults(func=cmd_render_input_private)
	p = sub.add_parser("validate-private")
	p.add_argument("--model-output", required=True)
	p.add_argument("--out", default="")
	p.add_argument("--report", default="")
	p.add_argument("--actions", default="")
	p.add_argument("--max-items", type=int, default=PRIVATE_MAX_ITEMS_DEFAULT)
	p.set_defaults(func=cmd_validate_private)
	return parser


def main(argv: list[str] | None = None) -> int:
	args = build_parser().parse_args(argv)
	return args.func(args)


if __name__ == "__main__":
	sys.exit(main())
