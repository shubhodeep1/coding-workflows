#!/usr/bin/env python3
"""Never-repeat ledger and hard limits for the unblock judge.

The unblock judge (docs/plans/replace-claude-sessions-with-cli-engine-plan.md,
Phase 7) takes an issue, PR or project that a pipeline stop left blocked and
picks one verdict from a fixed menu. This script is its memory and its
guard rail; the judge decides nothing that this script refuses. It is the
port of `escalation_ledger.py` from PR #5164: the ledger moved from a
session progress log to the pipeline's own comments, so it works in Actions.

Ledger. Every verdict the judge acts on is posted as a comment whose last
non-empty line is its marker:

  <!-- ai:unblock:v1 item=<n> stop=<id> fingerprint=<12 hex> verdict=<v> round=<k> -->

(`override=bulk_delete` follows `round=` on an `override_guard` verdict for
the destructive latch; implement.yml honours it once, for that issue's next
run.)

on the blocked item, and, for an item of an orchestrator project, also on
the project's tracking issue. Only comments by the trusted pipeline login
count, so a marker quoted or forged by anyone else is ignored.

Rules enforced here:
  - a verdict already recorded for the same stop id and fingerprint is never
    offered again, on this item or anywhere in the same project;
  - at most UNBLOCK_MAX_ROUNDS_PER_ITEM rounds per item (repository variable,
    default MAX_ROUNDS_PER_ITEM = 3, integers clamped to 1-5, anything else
    falls back to the default with a stderr warning) and
    MAX_ROUNDS_PER_PROJECT per project; past a cap, or BLOCKED_AFTER_LAST_ROUND_HOURS after the last
    round on the same stop id and fingerprint with the item still blocked,
    the only outcome is the terminal close;
  - `override_guard` exists only for the scope and destructive latches on an
    issue, and its paths never include `.github/`, `.claude/` or
    `workflow-templates/` (case-insensitive) in any repository, or `scripts/`
    in shubhodeep1/coding-workflows; for the destructive latch no path may be
    a canonical workflow source (CANONICAL_SOURCE_RE, the list
    scripts/implement_commit_changes.sh guards);
  - `auto_answer` and `override_guard` are offered only for an issue, never for
    a pull request or a project;
  - `reissue` is never offered for a whole project;
  - the optional verdict field `no_code_change` (issue #11213) must be a JSON
    boolean on any verdict; only an `operator_step` keeps `true`, and only
    then may it leave `placeholder` out (it requires operator_instructions);
  - `accept_with_followup` is never offered for a failed security pass, a
    failed validation, or an `ai:security` issue (`decide --security-issue`)
    (no waiver, no validation pass);
  - `close` is offered and accepted only once a round cap, the 24-hour rule,
    an exhausted menu or INVALID_VERDICT_PARK_AFTER refused answers in a row
    applies (TERMINAL_REASONS), never on the model's choice alone: comment
    text the judge reads is evidence, not a reason to abandon the work
    (issue #6557). A refused answer posts

      <!-- ai:unblock-wait:v1 item=<n> reason=invalid_verdict stop=<id> fingerprint=<12 hex> -->

    which is not a round; `decide` counts the trailing run of these for the
    same stop and fingerprint (older markers without stop/fingerprint are
    not counted) and, with `--pending-invalid-verdicts`, the refusal the
    caller has not posted yet;
  - `wait` holds the item until a named condition the pipeline can check
    itself holds (HOLD_KINDS). It records a hold marker, not a round, so it
    uses no round and never counts toward the caps:

      <!-- ai:unblock-wait:v1 item=<n> hold=<kind> ref=<ref>[ delivers=true][ done| expired] -->

    ` delivers=true` (issue #10881, `wait_for.delivers`, pr_on_branch only)
    records that the pull request delivers the item: once the hold is met,
    scripts/unblock_judge.sh closes a standalone issue as completed instead
    of resuming it.

    A `pr_mergeable` hold (#11273) has ref `<pr>` and is met once that pull
    request is merged, or open and free of merge conflicts.

    A `workflow_run` hold (#11231) has ref `<file>@<branch>` (for example
    `hold=workflow_run ref=release-gate.yml@main`) and is met once a run of
    that workflow on that branch, started after the hold comment's
    `created_at`, has completed.

    It is offered at most MAX_HOLDS_PER_ITEM times per item, never for a
    condition this item already saw met (except `workflow_run`, whose bound
    moves with each new hold comment, and `pr_mergeable`, which can conflict
    again; and #10881: a
    `delivers: true` pr_on_branch wait may reuse, once, a condition an
    ordinary hold met, never one listed in the decision's
    `holds_met_delivers`), and not at all when the caller
    passes `decide --wait-disabled` (UNBLOCK_JUDGE_WAIT_ENABLED=false).
    A `placeholder_retired` wait is accepted only for a name in the decision's
    `variable_step_placeholders`: the item's newest trusted operator_step
    verdict comment records `Operator step kind: `variable_or_secret`.` for it
    (issue #9484). Any other operator step is escalated to a person instead.
  - a trusted `<!-- ai:audit-hold:v1 item=<n> fix=<ref> cycle=<k> state=done -->`
    marker (the daily issue/PR audit resumed the item after its fix merged,
    scripts/issue_pr_audit_items.py, issue #10613) gives the item a fresh set
    of rounds: verdict markers, hold markers and refused answers at or before
    the newest of the first MAX_AUDIT_REOPENS such markers no longer count
    toward the per-item caps (item_cap, still_blocked_24h, menu_exhausted,
    invalid_verdicts, MAX_HOLDS_PER_ITEM). A marker without a parseable time
    keeps counting. The per-project cap still counts every round, and a third
    `state=done` marker changes nothing. Round numbers keep counting up after a
    reset (`next_round` is past every earlier round on the item), so a new
    marker never repeats an old one. `decide` prints `audit_reset_at`.
  - Phase 5a (#10658): with UNBLOCK_OPERATOR_STEP_RESUME_ENABLED on (unset,
    empty or `true`; `false` turns it off; anything else stays on with a
    stderr warning), `decide` lists every `_UNSET_OPERATOR_STEP` placeholder a
    trusted `operator_step` verdict already recorded on the item
    (`recorded_operator_step_placeholders`), and `validate` refuses an
    `operator_step` verdict naming one of them again: once a fix-up merges the
    item resumes with that code off, so the same step must not loop.

Subcommands (one JSON line on stdout; exit 0 ok, 1 bad arguments or a refused
verdict, 2 unreadable input):

  labels
      The block labels the scan searches for, in a fixed order.
  stop --labels-json <json> [--project-failed] [--watchdog-stall]
      The stop id for an item from its labels (the first block label in
      `labels` order wins); `project-failed` for a failed project.
  fingerprint --stop <id> --evidence-file <path>
      12 hex of SHA-1 over the stop id and the normalised evidence.
  decide --item <n> --stop <id> --fingerprint <fp> --comments-file <path>
         [--project-comments-file <path>] --trusted-login <login>
         --now <iso8601> [--kind issue|pr|project] [--last-activity <iso8601>]
         [--security-issue] [--wait-disabled] [--host-terminal fixup_escalated]
      Rounds used, the verdicts still allowed, and whether the item is
      terminal (and why); `holds_used` and `holds_met` count the item's
      trusted hold markers. `--host-terminal` (issue #10383) is a terminal
      fact the judge verified itself (HOST_TERMINAL_REASONS: the item's hold
      waits on a fix-up that is blocked and escalated); it makes the item
      terminal with that reason ahead of every other one.
  validate --verdict-file <path> --decision-file <path> --repo <owner/repo>
           [--sandbox-check] [--linked-pr-file <path>]
      Check a judge verdict against the `decide` output and the hard limits,
      and print the normalised verdict. With --sandbox-check, instructions a
      fix-up would run in the network-less implement sandbox are refused with
      `sandbox_incompatible:<id>` (SANDBOX_INCOMPATIBLE_PATTERNS).
      `target_repo` (`consumer` | `harness`) is kept for the instruction
      verdicts (TARGET_REPO_VERDICTS); a missing or empty value becomes
      `consumer`, any other value refuses the verdict. With
      --linked-pr-file naming the issue's open pull request, `retry_budget`
      and `reissue` are refused with `linked_open_pr:<n>` (issue #10149).
      With --pr-head-file (`head-cap` output for a PR item, issue #10754),
      `retry_budget` is refused with `head_capped_non_retryable:<reason>`
      when the PR head carries a non-retryable review failure cap, and, with
      --sandbox-check, with `review_editor_path_excluded:<path>` when its
      instructions name a path the review editor sandbox never admits.
  head-cap --item <n> --head-sha <40 hex> --comments-file <path> --trusted-login <login>
      The newest trusted `review-autofix-failure-cap:v1` marker for that PR
      head: `{status: capped|none, head_sha, reason, fp, non_retryable}`.
  rejection --item <n> --stop <id> --comments-file <path> --trusted-login <login>
      Find the latest trusted, unused guard rejection on the blocked item.
  protected-rejection --item <n> --comments-file <path> --trusted-login <login>
      Find whether the newest trusted guard comment on the item is an
      automation-path grant rejection, and whether a trusted operator-handoff
      hold marker (<!-- ai:unblock-wait:v1 item=<n> reason=operator_handoff
      run=<r> -->) already follows it. Read-only: it never makes
      `override_guard` available (UNBLOCK_PROTECTED_HANDOFF_ENABLED, #7060).
      `prior_handoff_verdict` names a trusted descope / operator_step verdict
      recorded after the rejection (#7287), else null.
  automation-rejection --item <n> --comments-file <path> --trusted-login <login>
      The newest trusted guard rejection on the item when it is an
      automation-path one not yet re-granted: `{status: ok, run, paths}`;
      otherwise `{status: none, reason}`.
  marker --item <n> --stop <id> --fingerprint <fp> --verdict <v> --round <k>
         [--override bulk_delete]
      The marker line to end the verdict comment with (never for `wait`).
  hold-marker --item <n> --kind <kind> --ref <ref> [--state done|expired] [--delivers]
      The hold marker line for a `wait` verdict or an operator-step hold.
  workflow-run-branch-check --workflow <f> --branch <b> --repository <owner/repo>
                            --ever-runs-file <path> [--recent-runs-file <path>]
      Issue #11512: whether a workflow_run hold names a branch the workflow
      runs on. `{decision: keep|correct|reject, reason, to, observed,
      observed_count}`; `keep` with reason `needs_recent` asks the caller for
      the recent-runs read on any branch, bounded by the same `created>=`
      window as the branch-filtered read. Unreadable input files give `keep`.
  cancel-plan-refs --tracking-file <path> --trusted-login <login>
      The `Path:` / `Branch:` plan pairs of a trusted tracking issue (#11082);
      `{refs: []}` for an untrusted or unreadable one.
  cancel-target --verdict-file <path> --tracking-file <path> --trusted-login <login>
                --default-branch <branch> [--has-tracking]
      For a validated `cancelled` verdict with plan evidence: the plan path and
      refs the caller may read (`{status: fetch, path, ref, refs}`) or
      `{status: missing, reason}`.
  cancel-evidence --verdict-file <path> --item <n> --title <t> --comments-file <path>
                  --trusted-login <login> [--plan-file <path> --path <p> --ref <r>]
      Verify the claim against the plan text or the item comments the caller
      read: `{status: verified, kind, ...}` or `{status: missing, reason}`.
      `decide --cancel-disabled` (UNBLOCK_JUDGE_CANCELLED_ENABLED=false) takes
      `cancelled` off the menu; `validate` refuses bad evidence with
      `cancel_evidence_missing:<token>`.

No GitHub API calls and no network (CLAUDE.md §15): callers pass the
comments they already fetched.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import sys
import unicodedata
import zipfile
from pathlib import Path
from urllib.parse import quote, unquote

# Labels a pipeline stop leaves on an item that only a human used to clear.
# ai:review-blocked is not here: the review-blocked judge owns it and hands
# over by adding ai:needs-human when it gives up (a red final CI it cannot
# repair, or a merge conflict after a conflict-resolver stop, #11754).
# ai:implementation-failed is
# re-issued by the poller on its own. The two guard latches come first, so an
# item that also carries ai:needs-human keeps `override_guard` on its menu.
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
PROJECT_FAILED_STOP = "project-failed"
# #10796: an item the pipeline watchdog routed to the judge without any block
# label. The judge substitutes it only from a fresh routing marker posted by
# the pipeline login (WATCHDOG_ROUTE_MARKER_RE, scripts/unblock_judge.sh).
WATCHDOG_STALL_STOP = "watchdog-stall"
STOP_IDS = tuple(label[len("ai:"):] for label in BLOCK_LABELS) + (PROJECT_FAILED_STOP, WATCHDOG_STALL_STOP)
# The pipeline watchdog's routing marker (scripts/pipeline_watchdog.py
# render-marker): the last non-empty line of a pipeline-login comment.
WATCHDOG_ROUTE_MARKER_RE = re.compile(
	r"^<!-- ai:pipeline-watchdog-route:v1 item=(?P<item>[1-9][0-9]*) kind=(?P<kind>[1-7]) "
	r"reason=(?P<reason>[a-z0-9_]{1,60}) fp=(?P<fp>[0-9a-f]{12})(?: head=(?P<head>[0-9a-f]{40}))? -->$"
)

VERDICTS = (
	"retry_budget",
	"auto_answer",
	"descope",
	"override_guard",
	"reissue",
	"accept_with_followup",
	"operator_step",
	"wait",
	"cancelled",
	"base_delivered",
	"close",
)
TERMINAL_VERDICT = "close"
# Issue #11754: the base branch already delivers the open PR's goal through
# another merged pull request. Offered only for an issue whose linked PR the
# review-blocked judge handed over after a conflict-resolver stop on its
# current head, and only with base-commit evidence (`decide
# --base-delivered-ready`, `validate --base-commits-file`). Acting on it parks
# the item for a person: it never closes the PR or the issue.
BASE_DELIVERED_VERDICT = "base_delivered"
BASE_DELIVERED_MAX_ACCEPTANCE = 20
BASE_DELIVERED_TEXT_MAX = 300
BASE_DELIVERED_PARTIAL_STATUSES = ("partial", "partially_delivered", "missing", "not_delivered", "absent")
# Issue #11082: the owner cancelled the item (a plan line names it superseded
# or not planned, or a trusted person said so on the item). Offered only for
# an issue that is not a security finding and not under a no-waiver stop, and
# acted on only after the pipeline re-checks the cited evidence itself
# (cancel_target / cancel_evidence); the model's word alone never closes.
CANCELLED_VERDICT = "cancelled"
CANCEL_EVIDENCE_KINDS = ("plan", "comment")
CANCEL_EVIDENCE_MAX_LINES = 40
CANCEL_EVIDENCE_ERROR_PREFIX = "cancel_evidence_missing"
CANCEL_ENABLED_ENV = "UNBLOCK_JUDGE_CANCELLED_ENABLED"
# A verified plan window: our reference, then a cancel word at most this many
# lines further on, with no heading and no other phase or item in between.
CANCEL_WINDOW_LINES = 5
CANCEL_EXCERPT_MAX = 300
CANCEL_TRUSTED_ASSOCIATIONS = ("OWNER", "MEMBER", "COLLABORATOR")
CANCEL_WORD_RE = re.compile(
	r"\b(?:superseded|cancell?ed|canceled|not[\s-]+planned|must\s+not\s+be\s+built|will\s+not\s+be\s+built|withdrawn)\b",
	re.IGNORECASE,
)
# A cancel word right after one of these does not count ("is not superseded",
# "was never cancelled", "won't be cancelled", "is no longer withdrawn").
CANCEL_NEGATION_RE = re.compile(
	r"(?:\bnot|\bnever|\bno\s+longer|n't)(?:\s+(?:be|been|being|yet|get|got|is|was))?\s*$",
	re.IGNORECASE,
)
# Phase labels and issue references in a plan line. `#<n>` after a word
# character or `/` belongs to another repository (`org/repo#<n>`).
CANCEL_REF_RE = re.compile(
	r"(?<![\w/])#(?P<num>[0-9]+)(?![0-9])|\bphase[\s-]*(?P<phase>[0-9]+[a-z]?)(?![a-z0-9])",
	re.IGNORECASE,
)
CANCEL_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s")
# What may stand between a reference and its cancel word: punctuation, an
# HTML comment and status words only, so the word states that the reference
# is cancelled (`Phase 5b - superseded`, `#7 was cancelled`) rather than
# describing the work (`Phase 5b: replace the superseded scorer`).
CANCEL_GAP_MAX = 80
CANCEL_GAP_RE = re.compile(
	r"(?:[\s\-\u2013\u2014:;,.()\[\]*_~|]|<!--[^>]*-->"
	r"|\b(?:is|was|were|are|has|have|had|been|be|being|now|status|marked|as|already|officially|and|got|it"
	r"|this\s+(?:phase|item|issue))\b)*",
	re.IGNORECASE,
)
CANCEL_LIST_PREFIX_RE = re.compile(r"^\s*(?:[-*+>]|\d{1,3}[.)])\s+")
# A comment names its item as `#<item>`, the phase label or `this issue`
# (never `this step` / `this change`, which name a CI step or a diff).
CANCEL_SELF_REF_RE = re.compile(r"\bthis\s+(?:issue|phase|item|ticket)\b", re.IGNORECASE)
# What may follow a cancel word for it to state a status rather than modify a
# noun (`Cancelled orders`, `Superseded-token cleanup`, `Withdrawn deposits`,
# `superseded Phase 4`): the end of the line, punctuation, a date or one of
# these continuation words. Anything else fails closed. Closing emphasis
# (`**Cancelled** orders`) is stepped over first, so it never stands in for
# punctuation; an ISO date is the only number accepted (`superseded 2
# scorers` describes work, not a status). A date, a parenthesised date
# (`superseded (2026-12-08)`) or an HTML comment must itself end the clause,
# so `superseded 2026-12-08 then rebuilt` and `superseded <!-- x --> refund
# the deposit` fail closed. Words that mark a temporary hold (`until`, `for`
# as in `cancelled for now`, `as` other than `as of`, `any` other than `any
# more` / `any longer`) are not continuation words, so `#7 is cancelled until
# the contract is signed` never reads as a cancellation.
CANCEL_TAIL_CLAUSE_END = r"(?=\s*(?:$|[.,;:!?)\]|\u2013\u2014]|-(?![\w-])))"
CANCEL_TAIL_RE = re.compile(
	r"\s*$|\s*(?:[.,;:!?)\]|\u2013\u2014]|-(?![\w-]))"
	r"|\s*<!--(?:(?!-->).)*-->" + CANCEL_TAIL_CLAUSE_END
	+ r"|\s+[0-9]{4}-[0-9]{2}-[0-9]{2}\b" + CANCEL_TAIL_CLAUSE_END
	+ r"|\s*\(\s*[0-9]{4}-[0-9]{2}-[0-9]{2}\s*\)" + CANCEL_TAIL_CLAUSE_END
	+ r"|\s+(?:on|by|since|as\s+of|per|any\s+(?:more|longer)|now|already|effective|after|because|due|entirely|indefinitely|today)\b(?!-)",
	re.IGNORECASE,
)
# Bounds on the per-line work (issue #11082 review): at most this many cancel
# words are evaluated per call, and the negation check looks only at the text
# just before the word. Past the cap a line fails closed.
CANCEL_WORD_HITS_MAX = 16
CANCEL_NEGATION_WINDOW = 200
# A hold word anywhere in the cancel word's own clause (up to the first
# CANCEL_CLAUSE_SPLIT_RE separator) marks a pause, not a cancellation, also
# when a continuation word comes first (`withdrawn now until further notice`,
# `cancelled by the vendor until the contract is signed`, `superseded today
# pending sign-off`). Later clauses are checked the same way through
# _cancel_later_clauses_ok.
CANCEL_HOLD_RE = re.compile(
	r"\b(?:until|pending|for\s+now|for\s+the\s+time\s+being|temporar(?:y|ily))\b", re.IGNORECASE
)
CANCEL_EMPHASIS_CLOSE_RE = re.compile(r"[*_~]*")
# Every clause of the line after the cancel word's own clause must be blank,
# a date, or another cancel statement, so a clause that goes on with other
# prose (`Cancelled: release the hold`, `#7 is cancelled, but do not close
# this item yet`, `Cancelled after timeout: refund the deposit.`) fails closed.
CANCEL_CLAUSE_SPLIT_RE = re.compile(r"[,;|\u2013\u2014]|[:.!?](?=\s|$)|(?<=\s)-(?=\s)|\bbut\b", re.IGNORECASE)
CANCEL_CLAUSE_DATE_RE = re.compile(
	r"(?:(?:on|since|effective|as\s+of)\s+)?[0-9]{4}-[0-9]{2}-[0-9]{2}", re.IGNORECASE
)
CANCEL_INTEGRATION_REF_RE = re.compile(r"^orchestrator/", re.IGNORECASE)
# What a `wait` verdict may hold an item for: conditions the judge checks
# itself on its next runs (scripts/unblock_judge.sh unblock_hold_condition).
# pr_on_branch: pull request <pr> merged and its merge commit is on <branch>;
# item_closed: issue or pull request <n> is closed; placeholder_retired: the
# `_UNSET_OPERATOR_STEP` operator step is done (set as a repository variable
# or secret; a name missing from code alone does not count); pr_check_green
# (issue #8671): pull request <pr>'s current head passes check <check>, read
# from the check-triage gate (scripts/check_triage_resolution.py). Its ref is
# <pr>@<percent-encoded check name>, because check names often hold spaces.
# workflow_run (issue #11231): a run of workflow file <file> on branch <branch>
# in this repository completes, and that run started after the hold marker
# comment's `created_at` (no marker field, so old markers parse unchanged).
# Its ref is <file>@<branch>.
# pr_mergeable (issue #11273, re-issue of #11203): pull request <pr> (an
# orchestrator project's integration PR) is merged, or open with
# `mergeable == true` and `mergeable_state != "dirty"` (the conflict signal;
# failing checks are not a merge conflict). Its ref is <pr>.
HOLD_KINDS = ("pr_on_branch", "item_closed", "placeholder_retired", "pr_check_green", "workflow_run", "pr_mergeable")
HOLD_STATES = ("done", "expired")
MAX_HOLDS_PER_ITEM = 3
# The deterministic conditions under which `decide` makes an item terminal;
# `validate` accepts the terminal close only with one of these.
_LEDGER_TERMINAL_REASONS = ("item_cap", "project_cap", "still_blocked_24h", "menu_exhausted", "invalid_verdicts")
# Issue #10383: a terminal close the judge forces from a verified host fact,
# never from the model: `fixup_escalated` is a hold on a fix-up that is
# blocked and escalated to an operator (`decide --host-terminal`).
HOST_TERMINAL_REASONS = ("fixup_escalated",)
TERMINAL_REASONS = _LEDGER_TERMINAL_REASONS + HOST_TERMINAL_REASONS
GUARD_STOPS = ("scope-blocked", "destructive-blocked")
GUARD_FOR_STOP = {"scope-blocked": "scope", "destructive-blocked": "destructive"}
OVERRIDABLE_DESTRUCTIVE_REASONS = ("bulk-delete",)
ITEM_KINDS = ("issue", "pr", "project")
ISSUE_ONLY_VERDICTS = ("auto_answer", "override_guard")
NOT_FOR_PROJECT_VERDICTS = ("reissue",)
OVERRIDES = ("bulk_delete",)
# The canonical workflow sources scripts/implement_commit_changes.sh refuses to
# delete without ALLOW_WORKFLOW_EDITS; kept in step with its grep pattern.
CANONICAL_SOURCE_RE = re.compile(
	r"^(agents\.md|ai_pipeline\.md|unattended_system_instructions\.md|CLAUDE\.md|prompts/|scripts/|\.github/ai/|\.github/scripts/)"
)
# Every override_guard verdict uses this denylist (including case-insensitive
# matches). Both implement deletion guards keep their protected-path grep in step.
PROTECTED_AUTOMATION_OVERRIDE_RE = re.compile(r"^(\.github|\.claude|workflow-templates)(/|$)", re.IGNORECASE)
NO_WAIVER_STOPS = ("security-pass-failed", "validation-failed", "validate-failed", "harness-broken")

# The default for the UNBLOCK_MAX_ROUNDS_PER_ITEM repository variable (issue
# #8813); resolve_max_rounds_per_item() reads the variable when decide() runs
# and clamps it to MAX_ROUNDS_PER_ITEM_FLOOR..MAX_ROUNDS_PER_ITEM_CEILING, so a
# bad value can neither remove the bound nor make every item terminal on sight.
MAX_ROUNDS_PER_ITEM = 3
MAX_ROUNDS_PER_ITEM_FLOOR = 1
MAX_ROUNDS_PER_ITEM_CEILING = 5
UNBLOCK_MAX_ROUNDS_ENV = "UNBLOCK_MAX_ROUNDS_PER_ITEM"
# Chain depth cap. `reissue`, `accept_with_followup`, `descope` and
# `operator_step` each open a new issue that restarts clarify, plan and
# implement, and that issue (or its PR) can block and be split again:
# #9190 -> #9261 -> PR #9283 -> #9398 / #9670 in coding-workflows, 24 such
# issues in one week. An item's depth is the number of chain prefixes its
# title starts with; for a trusted PR, unblock_judge.sh passes the title of
# the issue the PR implements. At MAX_CHAIN_DEPTH those four verdicts leave
# the menu, so the judge can only continue on the item itself (retry_budget,
# auto_answer, override_guard, wait); once nothing is left the item is
# terminal (`menu_exhausted`) and is parked for a person like any other
# exhausted item. Titles are editable, so this is a brake on the pipeline's
# own chains, not a trust boundary: removing a prefix restores the full menu,
# adding one only shortens it.
MAX_CHAIN_DEPTH = 2
CHAIN_VERDICTS = ("reissue", "accept_with_followup", "descope", "operator_step")
CHAIN_TITLE_PREFIX_PATTERN = r"(?:Re-issue of|Follow-up to|Unblock (?:descope|operator step|fix-up) for) #[1-9][0-9]*: "
_CHAIN_TITLE_PREFIX_RE = re.compile(CHAIN_TITLE_PREFIX_PATTERN)
MAX_ROUNDS_PER_PROJECT = 6
BLOCKED_AFTER_LAST_ROUND_HOURS = 24
# Refused judge answers in a row on one block before the item is terminal
# (`invalid_verdicts`) and parked for a person. A refused answer is not a
# round, so without this cap no other terminal condition could ever hold and
# the item was retried silently forever (tele-funtoken-msg-scoring#4770).
INVALID_VERDICT_PARK_AFTER = 2

SOURCE_REPO = "shubhodeep1/coding-workflows"
FORBIDDEN_OVERRIDE_PREFIXES = (".github/workflows/", ".claude/", "scripts/")
MAX_OVERRIDE_PATHS = 20
MAX_TEXT = 1200
OPERATOR_PLACEHOLDER_SUFFIX = "_UNSET_OPERATOR_STEP"
ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")
REJECTION_MAX_BYTES = 1024 * 1024
IMPLEMENT_WORKFLOW_PATHS = {
	".github/workflows/implement.yml",
	".github/workflows/internal-implement.yml",
	".github/workflows/ai-implement.yml",
}

EVIDENCE_LIST_KEYS = ("checks", "findings", "issues", "paths")
EVIDENCE_SCALAR_KEYS = ("reason", "validation_class", "validation_status", "pr", "linked_pr")
FINGERPRINT_RE = re.compile(r"^[0-9a-f]{12}$")
MARKER_RE = re.compile(
	r"^<!-- ai:unblock:v1 item=(?P<item>[1-9][0-9]*) stop=(?P<stop>[a-z-]+) "
	r"fingerprint=(?P<fp>[0-9a-f]{12}) verdict=(?P<verdict>[a-z_]+) round=(?P<round>[1-9][0-9]*)"
	r"(?: override=(?P<override>[a-z_]+))? -->$"
)
REJECTION_RE = re.compile(
	r"^<!-- ai:guard-rejection:v1 item=(?P<item>[1-9][0-9]*) guard=(?P<guard>scope|scope-lock|destructive) "
	r"reason=(?P<reason>[a-z-]+) run=(?P<run>[0-9]+) count=(?P<count>[0-9]+) "
	r"truncated=(?P<truncated>true|false) paths=(?P<paths>[A-Za-z0-9+/=]+) -->$"
)
# The automation-path grant guard's marker (scripts/implement_handle_guard_block.sh).
# Deliberately separate from REJECTION_RE: an automation-path rejection must
# never feed override_guard eligibility; it only drives the operator handoff.
AUTOMATION_PATH_REJECTION_RE = re.compile(
	r"^<!-- ai:guard-rejection:v1 item=(?P<item>[1-9][0-9]*) guard=automation-path reason=automation-path "
	r"run=(?P<run>[0-9]+) count=(?P<count>[0-9]+) truncated=(?P<truncated>true|false) "
	r"paths=(?P<paths>[A-Za-z0-9+/=]+) -->$"
)
HOLD_MARKER_RE = re.compile(
	r"^<!-- ai:unblock-wait:v1 item=(?P<item>[1-9][0-9]*) hold=(?P<kind>[a-z_]+) "
	r"ref=(?P<ref>[A-Za-z0-9_./@%-]{1,120})(?: (?P<delivers>delivers=true))?(?: (?P<state>done|expired))? -->$"
)
# Issue #10881: the only hold kind whose marker may carry ` delivers=true`
# (the pull request delivers the item, so a met hold closes it as completed).
DELIVERS_HOLD_KINDS = ("pr_on_branch",)
# A branch name a hold may name: no option-like start, no `..`, `//`, `@{`,
# trailing `/` or `.`, or `.lock` suffix, as `git check-ref-format` refuses.
HOLD_BRANCH_RE = re.compile(r"^(?![-./])(?!.*\.\.)(?!.*//)(?!.*\.lock$)[A-Za-z0-9._/-]{1,100}(?<![./])$")
# A workflow file a workflow_run hold may name (#11231): a bare file name under
# .github/workflows/ (no `/`, `@` or `..`), ending in .yml or .yaml.
HOLD_WORKFLOW_FILE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}\.ya?ml$")
# Issue #11512: the owner/repo a workflow-run-branch-check compares run head
# repositories against.
BRANCH_CHECK_REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
# At most this many observed branch names are returned (and so shown in a comment).
BRANCH_CHECK_OBSERVED_MAX = 20
# The page size of the branch-filtered check 1 read (`per_page` in
# unblock_workflow_run_branch_read, scripts/unblock_judge.sh). A full page with
# no qualifying run (all fork or pull request runs) may hide an older run of
# this repository on the branch, so it is not evidence that it did not run there
# within check 1's time window (`created>=`, one hold lifetime).
BRANCH_CHECK_EVER_PAGE = 30
OPERATOR_HANDOFF_RE = re.compile(
	r"^<!-- ai:unblock-wait:v1 item=(?P<item>[1-9][0-9]*) reason=operator_handoff run=(?P<run>[0-9]+) -->$"
)
# The automation-path grant guard writes the same marker with its own guard
# name. It is never overridable by a verdict; the judge only re-runs that guard
# (automation-rejection) to clear a latch the current guard would not set.
AUTOMATION_REJECTION_RE = re.compile(
	r"^<!-- ai:guard-rejection:v1 item=(?P<item>[1-9][0-9]*) guard=automation-path "
	r"reason=(?P<reason>[a-z-]+) run=(?P<run>[0-9]+) count=(?P<count>[0-9]+) "
	r"truncated=(?P<truncated>true|false) paths=(?P<paths>[A-Za-z0-9+/=]+) -->$"
)
REGRANT_MARKER_RE = re.compile(r"^<!-- ai:unblock-regrant:v1 item=(?P<item>[1-9][0-9]*) run=(?P<run>[0-9]+) -->$")
# The unblock judge's own per-item markers (scripts/unblock_scan.py MARKER_PREFIXES).
MARKER_PREFIXES_FOR_STREAK = ("<!-- ai:unblock:v1 ", "<!-- ai:unblock-wait:v1 ")
INVALID_VERDICT_MARKER_RE = re.compile(
	r"^<!-- ai:unblock-wait:v1 item=(?P<item>[1-9][0-9]*) reason=invalid_verdict "
	r"stop=(?P<stop>[a-z-]+) fingerprint=(?P<fp>[0-9a-f]{12}) -->$"
)
GUARD_REJECTION_HEADERS = (
	"🚨 **files_touched scope guard rejected this implementation run.**",
	"🚨 **Issue scope-lock rejected this implementation run.**",
	"🚨 **Automation-path grant guard rejected this implementation run.**",
	"🚨 **Destructive-commit guard rejected this implementation run.**",
	# A routed planning scope block (scripts/plan_scope_block_route.sh, #9534).
	"🚨 **files_touched scope guard rejected this planning run.**",
	"🚨 **Auto-heal remediation guard rejected this implementation run: no code change.**",
)
LOGIN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*(\[bot\])?$")
# Commands the implement sandbox (scripts/codex_isolated_exec.sh: no network,
# no git remote, no GitHub token) cannot run. `validate --sandbox-check`
# refuses verdict instructions that name one (fun-token-multi-chain#639).
# The alternatives are disjoint (a token, or an option value, can start only
# one of them: an unquoted value never starts with a quote), so each option run
# parses one way and a long run such as `git -c -c -c ... status` cannot
# backtrack exponentially; the run is therefore unbounded (`*`), since any cap
# lets one more option hide a remote command. An option value may be quoted
# and contain spaces.
_GIT_OPT_VALUE = r"""(?:"[^"\n]*"|'[^'\n]*'|[^\s"'][^\s]*)"""
_GIT_GLOBAL_OPTS = (
	r"(?:\s+(?:-[Cc]\s+" + _GIT_OPT_VALUE
	+ r"|--(?:git-dir|work-tree|namespace)(?:=\S+|\s+" + _GIT_OPT_VALUE + r")"
	+ r"|--(?!(?:git-dir|work-tree|namespace)(?![\w-]))[A-Za-z][\w-]*(?:=\S+)?"
	+ r"|-(?![Cc](?![\w-]))[A-Za-z][\w-]*))*"
)
# Quoted runs are replaced by one placeholder character before a second search,
# so an option value with an embedded quoted run (`-c user.name="A B"`) still
# reads as one token; the replacement is linear and only adds matches.
_QUOTED_RUN_RE = re.compile(r""""[^"\n]*"|'[^'\n]*'""")
SANDBOX_INCOMPATIBLE_PATTERNS = (
	# `git remote` counts only as a command (a subcommand or flag follows), so
	# prose such as "no git remote" from the judge prompt itself is not refused.
	# Git global options may sit before the subcommand (`git -C <dir> fetch`,
	# `git -c k=v pull`, `git --git-dir=.git fetch`); _GIT_GLOBAL_OPTS skips them.
	("git_remote_op", re.compile(
		r"\bgit" + _GIT_GLOBAL_OPTS + r"\s+(fetch|pull|clone|push|ls-remote)\b"
		r"|\bgit" + _GIT_GLOBAL_OPTS + r"\s+remote\s+(add|set-url|get-url|set-head|set-branches|update|show|prune|remove|rm|rename|-v|--verbose)\b",
		re.IGNORECASE,
	)),
	("git_history_deepen", re.compile(r"--unshallow|--deepen", re.IGNORECASE)),
	("origin_ref", re.compile(r"\borigin/[A-Za-z0-9._/-]+", re.IGNORECASE)),
	("package_install", re.compile(
		r"\b(npm\s+(ci|install|i)|yarn(\s+install)?|pnpm\s+(install|i)|pip3?\s+install|pipx\s+install|conda\s+install|poetry\s+install|bundle\s+install|cargo\s+fetch|go\s+mod\s+download)\b",
		re.IGNORECASE,
	)),
	("http_fetch", re.compile(r"\b(curl|wget)\s", re.IGNORECASE)),
	("gh_cli", re.compile(r"\bgh\s+(api|pr|issue|run|repo|release|workflow|label|auth|secret|search|status|gist|codespace)\b", re.IGNORECASE)),
)
SANDBOX_CHECKED_VERDICTS = ("retry_budget", "descope", "reissue", "accept_with_followup", "operator_step")
# Where the change an instruction verdict asks for belongs: `consumer` (this
# repository) or `harness` (shubhodeep1/coding-workflows, which
# scripts/unblock_actions.py routes to a heal report instead of a fix-up).
TARGET_REPOS = ("consumer", "harness")
TARGET_REPO_VERDICTS = SANDBOX_CHECKED_VERDICTS
# Issue #10149: while an issue's own open pull request carries the work
# (`validate --linked-pr-file`), these verdicts would implement it again from
# the default branch; they are refused with `linked_open_pr:<n>`.
LINKED_PR_REFUSED_VERDICTS = ("retry_budget", "reissue")
# Issue #10754: the review gate skips every review on a PR head that carries a
# non-retryable identical-failure cap (`AUTOFIX_GATE_SKIP reason=fingerprint_cap`),
# so a `retry_budget` (dispatch_review) on that head changes nothing. The cap
# marker (scripts/review_autofix_step_fingerprint_cap_block.sh) has no
# non_retryable field: a cap is non-retryable when its reason is in this set,
# a copy of workflow_failure_heal.NON_RETRYABLE_FAILURE_REASONS kept equal by
# tests/test_unblock_judge.py (importing the heal module here would be too
# heavy). The gate re-arms such a cap once per new review-support SHA (#6911);
# the judge cannot see that SHA, so it refuses conservatively and leaves
# descope / operator_step open.
REVIEW_NON_RETRYABLE_CAP_REASONS = frozenset(
	{
		"conflict_resolver_no_progress",
		"conflict_resolver_provenance_rejected",
		"conflict_resolver_provenance_foreign_hunks",
		"conflict_resolver_sandbox_path_host_only",
		"conflict_resolver_sandbox_path_unsupported",
		"conflict_resolver_sandbox_support_missing",
		"review_editor_sandbox_path_excluded",
	}
)
HEAD_CAPPED_REFUSED_VERDICTS = ("retry_budget",)
HEAD_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
FAILURE_CAP_MARKER_RE = re.compile(
	r"^<!-- review-autofix-failure-cap:v1 head=(?P<head>[0-9a-f]{40})(?P<fields>(?: [^ >\n]+)*) -->\s*$"
)
FAILURE_CAP_REASON_RE = re.compile(r"^[a-z0-9_]{1,80}$")
FAILURE_CAP_FP_RE = re.compile(r"^[0-9a-f]{6,64}$")
# Issue #10613: the daily issue/PR audit's hold marker on a blocked item
# (scripts/issue_pr_audit_items.py writes it, scripts/unblock_scan.py and
# `decide` read it; one regex for all three). Trusted only from the pipeline
# login. `state=done` gives the item a fresh set of per-item rounds, at most
# MAX_AUDIT_REOPENS times per item.
AUDIT_HOLD_RE = re.compile(
	r"^<!-- ai:audit-hold:v1 item=(?P<item>[1-9][0-9]*) "
	r"fix=(?P<fix>operator-step|[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[1-9][0-9]*) "
	r"cycle=(?P<cycle>[1-9][0-9]*)(?: state=(?P<state>done|expired))? -->$"
)
MAX_AUDIT_REOPENS = 2


# Issue #9484: an `_UNSET_OPERATOR_STEP` operator step is held for
# (`placeholder_retired`) only when its operator instructions tell a person to
# set a repository variable or secret with exactly that name, the one thing
# the judge can check. Any other step is escalated to a person once instead.
OPERATOR_STEP_KIND_VARIABLE = "variable_or_secret"
OPERATOR_STEP_KIND_OTHER = "other"
OPERATOR_STEP_KIND_WORD_RE = re.compile(r"\b(variables?|secrets?)\b", re.IGNORECASE)
# Lines of the trusted operator_step verdict comment (scripts/unblock_judge.sh).
STAYS_OFF_LINE_RE = re.compile(r"^Stays off behind `(?P<n>[A-Z][A-Z0-9_]{2,63})` until the operator step is done\.$")
VARIABLE_STEP_KIND_LINE = f"Operator step kind: `{OPERATOR_STEP_KIND_VARIABLE}`."
# Phase 5a (#10658): the switch for resuming an item after its
# `_UNSET_OPERATOR_STEP` fix-up merged (scripts/unblock_judge.sh reads it too).
OPERATOR_STEP_RESUME_ENV = "UNBLOCK_OPERATOR_STEP_RESUME_ENABLED"


class UsageError(Exception):
	"""Bad arguments or a refused verdict: exit 1."""


class InputError(Exception):
	"""An unreadable input file: exit 2."""


class _Parser(argparse.ArgumentParser):
	def error(self, message: str) -> None:
		raise UsageError(message)


def _read_json(path: str, flag: str) -> object:
	try:
		return json.loads(Path(path).read_text(encoding="utf-8"))
	except (OSError, UnicodeDecodeError, ValueError) as exc:
		raise InputError(f"cannot read {flag} {path}: {exc}") from exc


def _check_stop(stop: str) -> str:
	if stop not in STOP_IDS:
		raise UsageError(f"unknown stop id {stop!r}; expected one of {list(STOP_IDS)}")
	return stop


def _check_fingerprint(value: str) -> str:
	if not FINGERPRINT_RE.match(value):
		raise UsageError(f"fingerprint must be 12 lower-case hex characters, got {value!r}")
	return value


def _check_item(value: str) -> int:
	if not re.fullmatch(r"[1-9][0-9]*", value or ""):
		raise UsageError(f"item must be an issue or PR number, got {value!r}")
	return int(value)


def _text(value: object) -> str:
	if isinstance(value, bool) or not isinstance(value, (str, int)):
		raise UsageError(f"evidence values must be strings or integers, got {value!r}")
	return " ".join(str(value).split()).lower()


def normalise_evidence(evidence: object) -> dict:
	"""Canonical evidence: trimmed, lower-cased, de-duplicated and sorted."""
	if not isinstance(evidence, dict):
		raise UsageError("evidence must be a JSON object")
	unknown = sorted(set(evidence) - set(EVIDENCE_LIST_KEYS + EVIDENCE_SCALAR_KEYS))
	if unknown:
		raise UsageError(f"unknown evidence keys: {unknown}")
	canonical: dict = {}
	for key in EVIDENCE_LIST_KEYS:
		values = evidence.get(key)
		if values is None:
			continue
		if not isinstance(values, list):
			raise UsageError(f"evidence key {key!r} must be a list")
		items = sorted({_text(item) for item in values} - {""})
		if items:
			canonical[key] = items
	for key in EVIDENCE_SCALAR_KEYS:
		if evidence.get(key) is None:
			continue
		value = _text(evidence[key]).lstrip("#") if key in ("pr", "linked_pr") else _text(evidence[key])
		if value:
			canonical[key] = value
	return canonical


def fingerprint(stop: str, evidence: object) -> str:
	payload = {"stop": _check_stop(stop), "evidence": normalise_evidence(evidence)}
	canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
	return hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:12]


def stop_for_labels(labels: object, project_failed: bool, watchdog_stall: bool = False) -> str:
	if project_failed:
		return PROJECT_FAILED_STOP
	if not isinstance(labels, list):
		raise UsageError("--labels-json must be a JSON array")
	names = {item.get("name") if isinstance(item, dict) else item for item in labels}
	for label in BLOCK_LABELS:
		if label in names:
			return label[len("ai:"):]
	# #10796: only when no block label is present; a real label always wins.
	if watchdog_stall:
		return WATCHDOG_STALL_STOP
	raise UsageError("no block label on this item")


def _parse_time(value: str) -> dt.datetime:
	try:
		parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
	except (AttributeError, ValueError) as exc:
		raise UsageError(f"not an ISO 8601 time: {value!r}") from exc
	if parsed.tzinfo is None:
		parsed = parsed.replace(tzinfo=dt.timezone.utc)
	return parsed


def parse_markers(comments: object, trusted_login: str) -> list[dict]:
	"""Markers from comments by the trusted login; the marker must be the last non-empty line."""
	if not isinstance(comments, list):
		raise InputError("comments must be a JSON array")
	entries = []
	for comment in comments:
		if not isinstance(comment, dict):
			continue
		user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
		login = user.get("login") or comment.get("author_login") or ""
		if login != trusted_login:
			continue
		lines = [line.strip() for line in str(comment.get("body") or "").splitlines() if line.strip()]
		if not lines:
			continue
		match = MARKER_RE.match(lines[-1])
		if not match or match.group("stop") not in STOP_IDS or match.group("verdict") not in VERDICTS \
			or match.group("verdict") == "wait":
			continue
		created = comment.get("created_at") or ""
		try:
			created_at = _parse_time(created) if created else None
		except UsageError:
			created_at = None
		entries.append(
			{
				"item": int(match.group("item")),
				"stop": match.group("stop"),
				"fingerprint": match.group("fp"),
				"verdict": match.group("verdict"),
				"round": int(match.group("round")),
				"override": match.group("override") or "",
				"created_at": created_at.isoformat() if created_at else "",
			}
		)
	return entries


def hold_ref(wait_for: object, item: int | None = None) -> tuple[str, str]:
	"""(kind, ref) for a `wait` condition; refuses anything the judge cannot check."""
	if not isinstance(wait_for, dict):
		raise UsageError("wait needs 'wait_for': an object naming the condition")
	kind = wait_for.get("kind")
	if kind not in HOLD_KINDS:
		raise UsageError(f"wait_for kind must be one of {list(HOLD_KINDS)}")
	if kind == "pr_on_branch":
		pr, branch = wait_for.get("pr"), wait_for.get("branch")
		if type(pr) is not int or pr < 1:
			raise UsageError("wait_for pr_on_branch needs 'pr': a positive pull request number")
		if not isinstance(branch, str) or not HOLD_BRANCH_RE.match(branch):
			raise UsageError("wait_for pr_on_branch needs 'branch': a plain branch name")
		return kind, f"{pr}@{branch}"
	if kind == "item_closed":
		number = wait_for.get("item")
		if type(number) is not int or number < 1:
			raise UsageError("wait_for item_closed needs 'item': a positive issue or pull request number")
		if item is not None and number == item:
			raise UsageError("wait_for item_closed cannot wait for the blocked item itself")
		return kind, str(number)
	if kind == "pr_mergeable":
		pr = wait_for.get("pr")
		if type(pr) is not int or pr < 1:
			raise UsageError("wait_for pr_mergeable needs 'pr': a positive pull request number")
		return kind, str(pr)
	if kind == "pr_check_green":
		pr, check = wait_for.get("pr"), wait_for.get("check")
		if type(pr) is not int or pr < 1:
			raise UsageError("wait_for pr_check_green needs 'pr': a positive pull request number")
		if (
			not isinstance(check, str) or not 1 <= len(check) <= 100
			or any(unicodedata.category(char).startswith("C") or char in ",`<>" for char in check)
		):
			raise UsageError("wait_for pr_check_green needs 'check': a check name of 1-100 plain characters")
		ref = f"{pr}@{quote(check, safe='').replace('~', '%7E')}"
		if len(ref) > 120:
			raise UsageError("wait_for pr_check_green check name is too long for a hold marker")
		return kind, ref
	if kind == "workflow_run":
		workflow, branch = wait_for.get("workflow"), wait_for.get("branch")
		if not isinstance(workflow, str) or not HOLD_WORKFLOW_FILE_RE.match(workflow) or ".." in workflow:
			raise UsageError("wait_for workflow_run needs 'workflow': a bare workflow file name ending in .yml or .yaml")
		# Also refuse a path component git refuses (`/.` start, `.lock` end); only
		# here, so the other kinds keep accepting what they accept today.
		if not isinstance(branch, str) or not HOLD_BRANCH_RE.match(branch) or "/." in branch or ".lock/" in branch:
			raise UsageError("wait_for workflow_run needs 'branch': a plain branch name")
		ref = f"{workflow}@{branch}"
		if len(ref) > 120:
			raise UsageError("wait_for workflow_run ref is too long for a hold marker")
		return kind, ref
	name = wait_for.get("placeholder")
	if not isinstance(name, str) or not ENV_NAME_RE.match(name) or not name.endswith(OPERATOR_PLACEHOLDER_SUFFIX):
		raise UsageError(f"wait_for placeholder_retired needs 'placeholder': a name ending in {OPERATOR_PLACEHOLDER_SUFFIX}")
	return kind, name


def wait_for_from_ref(kind: str, ref: str) -> dict:
	"""The `wait_for` object a hold marker's kind and ref stand for (inverse of hold_ref)."""
	if kind == "pr_on_branch":
		pr, sep, branch = ref.partition("@")
		if not sep or not pr.isdigit():
			raise UsageError(f"hold ref {ref!r} is not <pr>@<branch>")
		return {"kind": kind, "pr": int(pr), "branch": branch}
	if kind == "item_closed":
		if not ref.isdigit():
			raise UsageError(f"hold ref {ref!r} is not an issue number")
		return {"kind": kind, "item": int(ref)}
	if kind == "pr_check_green":
		pr, sep, check = ref.partition("@")
		if not sep or not pr.isdigit() or not check:
			raise UsageError(f"hold ref {ref!r} is not <pr>@<check>")
		return {"kind": kind, "pr": int(pr), "check": unquote(check)}
	if kind == "workflow_run":
		workflow, sep, branch = ref.partition("@")
		if not sep or not workflow or not branch:
			raise UsageError(f"hold ref {ref!r} is not <file>@<branch>")
		return {"kind": kind, "workflow": workflow, "branch": branch}
	if kind == "pr_mergeable":
		if not ref.isdigit():
			raise UsageError(f"hold ref {ref!r} is not a pull request number")
		return {"kind": kind, "pr": int(ref)}
	return {"kind": kind, "placeholder": ref}


def hold_marker(item: int, kind: str, ref: str, state: str = "", delivers: bool = False) -> str:
	if kind not in HOLD_KINDS:
		raise UsageError(f"unknown hold kind {kind!r}")
	if delivers and kind not in DELIVERS_HOLD_KINDS:
		raise UsageError("delivers is only for pr_on_branch")
	if hold_ref(wait_for_from_ref(kind, ref), item) != (kind, ref):
		raise UsageError(f"hold ref {ref!r} is not a canonical {kind} reference")
	if state and state not in HOLD_STATES:
		raise UsageError(f"hold state must be one of {list(HOLD_STATES)}")
	line = (
		f"<!-- ai:unblock-wait:v1 item={item} hold={kind} ref={ref}"
		f"{' delivers=true' if delivers else ''}{' ' + state if state else ''} -->"
	)
	match = HOLD_MARKER_RE.match(line)
	if not match or match.group("kind") != kind:
		raise UsageError(f"hold ref {ref!r} is not a valid {kind} reference")
	return line



def _branch_check_runs(payload: object) -> list | None:
	"""The `runs` list of a projected runs read, or None when it is not one."""
	if not isinstance(payload, dict):
		return None
	runs = payload.get("runs")
	if not isinstance(runs, list):
		return None
	return [run for run in runs if isinstance(run, dict)]


def _branch_check_str(run: dict, key: str) -> str:
	value = run.get(key)
	return value if isinstance(value, str) else ""


def workflow_run_branch_check(workflow: str, branch: str, repository: str, ever: object, recent: object) -> dict:
	"""Issue #11512: keep, correct or reject a workflow_run hold's branch.

	`ever` is the projected branch-filtered read (check 1) and `recent` the
	projected newest-runs read on any branch (check 2, bounded by the same
	time window as check 1), or None when check 2 has not run. Both look like {"runs": [{"repo", "event", "branch"}, ...]}.
	Only clear evidence that the workflow did not run on `branch` within check
	1's time window (the caller bounds it by one hold lifetime) changes the
	hold; anything unclear keeps it. Runs of another repository (a fork) and
	pull request runs never steer a correction.
	"""
	repo_lc = repository.lower()

	def result(decision: str, reason: str, to: str | None = None, observed: list | None = None) -> dict:
		names = observed or []
		return {
			"decision": decision,
			"reason": reason,
			"to": to,
			"observed": [name for name in names if HOLD_BRANCH_RE.match(name)][:BRANCH_CHECK_OBSERVED_MAX],
			"observed_count": len(names),
		}

	ever_runs = _branch_check_runs(ever)
	if ever_runs is None:
		return result("keep", "ever_unreadable")
	# Same rule as unblock_workflow_run_condition (scripts/unblock_judge.sh):
	# this repository's run, or no head repository and not a pull request run.
	for run in ever_runs:
		run_repo = _branch_check_str(run, "repo").lower()
		event = run.get("event")
		if run_repo == repo_lc or (
			run_repo == "" and (not isinstance(event, str) or not event.startswith("pull_request"))
		):
			return result("keep", "branch_has_runs")
	if len(ever_runs) >= BRANCH_CHECK_EVER_PAGE:
		return result("keep", "ever_inconclusive")
	if recent is None:
		return result("keep", "needs_recent")
	recent_runs = _branch_check_runs(recent)
	if recent_runs is None:
		return result("keep", "recent_unreadable")
	observed = sorted({
		_branch_check_str(run, "branch")
		for run in recent_runs
		if _branch_check_str(run, "repo").lower() == repo_lc
		and isinstance(run.get("event"), str)
		and not run["event"].startswith("pull_request")
		and _branch_check_str(run, "branch")
	})
	if not observed:
		return result("keep", "no_recent_runs")
	if branch in observed:
		return result("keep", "branch_seen_recent", observed=observed)
	if len(observed) > 1:
		return result("reject", "several_branches", observed=observed)
	target = observed[0]
	try:
		hold_ref({"kind": "workflow_run", "workflow": workflow, "branch": target})
	except UsageError:
		return result("reject", "invalid_branch", observed=observed)
	return result("correct", "single_branch", to=target, observed=observed)


def parse_holds(comments: object, trusted_login: str, item: int) -> list[dict]:
	"""This item's hold markers from comments by the trusted login (last non-empty line)."""
	if not isinstance(comments, list):
		raise InputError("comments must be a JSON array")
	holds = []
	for comment in comments:
		if not isinstance(comment, dict):
			continue
		user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
		if (user.get("login") or comment.get("author_login") or "") != trusted_login:
			continue
		lines = [line.strip() for line in str(comment.get("body") or "").splitlines() if line.strip()]
		match = HOLD_MARKER_RE.match(lines[-1]) if lines else None
		if not match or int(match.group("item")) != item or match.group("kind") not in HOLD_KINDS:
			continue
		holds.append({
			"kind": match.group("kind"),
			"ref": match.group("ref"),
			"state": match.group("state") or "open",
			"created_at": comment.get("created_at") or "",
			"delivers": bool(match.group("delivers")),
		})
	return holds


def latest_rejection(comments: object, trusted_login: str, item: int, stop: str) -> dict:
	"""Select the newest trusted guard rejection after the last item verdict."""
	if not isinstance(comments, list):
		raise InputError("comments must be a JSON array")
	newest_rejection = None
	newest_verdict_index = -1
	untrusted = False
	for index, comment in enumerate(comments):
		if not isinstance(comment, dict):
			continue
		lines = [line.strip() for line in str(comment.get("body") or "").splitlines() if line.strip()]
		if not lines:
			continue
		line = lines[-1]
		match = REJECTION_RE.fullmatch(line)
		rejection_item = re.match(r"^<!-- ai:guard-rejection:v1 item=([1-9][0-9]*)\b", line)
		user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
		login = user.get("login") or comment.get("author_login") or ""
		if login != trusted_login:
			if rejection_item and int(rejection_item.group(1)) == item:
				untrusted = True
			continue
		if any(entry["item"] == item for entry in parse_markers([comment], trusted_login)):
			newest_verdict_index = index
		if rejection_item and int(rejection_item.group(1)) == item:
			newest_rejection = (index, match, comment)
		elif lines[0] in GUARD_REJECTION_HEADERS:
			# A later handler that could not encode its marker must not leave
			# an older, otherwise-valid rejection available for override.
			newest_rejection = (index, None, comment)
	if newest_rejection is None:
		return {"status": "none", "reason": "untrusted" if untrusted else "missing"}
	index, match, comment = newest_rejection
	if index <= newest_verdict_index:
		return {"status": "none", "reason": "stale"}
	if match is None:
		return {"status": "none", "reason": "malformed"}
	if match.group("guard") != GUARD_FOR_STOP.get(stop) or (
		stop == "scope-blocked" and match.group("reason") != "out-of-scope"
	):
		return {"status": "none", "reason": "guard_mismatch"}
	if stop == "destructive-blocked" and match.group("reason") not in OVERRIDABLE_DESTRUCTIVE_REASONS:
		return {"status": "none", "reason": "reason_not_overridable"}
	if match.group("truncated") == "true":
		return {"status": "none", "reason": "truncated"}
	try:
		cleaned = _decode_rejection_paths(match.group("paths"), int(match.group("count")), 99)
	except (ValueError, UnicodeDecodeError, binascii.Error, UsageError):
		return {"status": "none", "reason": "malformed"}
	return {
		"status": "ok", "guard": match.group("guard"), "reason": match.group("reason"),
		"run": match.group("run"), "paths": cleaned, "comment_id": comment.get("id"),
		"created_at": comment.get("created_at", ""),
	}


def _decode_rejection_paths(encoded: str, count: int, max_count: int) -> list[str]:
	"""Decode a guard-rejection marker's base64 path list; raise ValueError/UsageError when invalid."""
	if len(encoded) > 512000:
		raise ValueError("oversized rejection")
	paths = json.loads(base64.b64decode(encoded, validate=True))
	if not isinstance(paths, list) or not 0 < count <= max_count or len(paths) != count:
		raise ValueError("invalid rejection count")
	if not all(isinstance(path, str) for path in paths):
		raise ValueError("invalid rejection path")
	cleaned = [_clean_path(path) for path in paths]
	if len(set(cleaned)) != len(cleaned):
		raise ValueError("duplicate rejection path")
	return cleaned


def latest_protected_rejection(comments: object, trusted_login: str, item: int) -> dict:
	"""The newest trusted guard comment on the item, when it is an automation-path rejection.

	Unlike latest_rejection, a later verdict marker does not make the rejection
	stale: the handoff only removes the automatic fix-up. `handoff_pending` is
	true when a trusted operator-handoff hold marker follows the rejection.
	`prior_handoff_verdict` is the newest trusted `scope-blocked` verdict marker
	for the item when it follows the rejection and is `descope` or
	`operator_step`; otherwise null.
	"""
	if not isinstance(comments, list):
		raise InputError("comments must be a JSON array")
	newest_guard = None
	newest_handoff_index = -1
	newest_handoff_id = None
	newest_verdict = (-1, "")
	untrusted = False
	for index, comment in enumerate(comments):
		if not isinstance(comment, dict):
			continue
		lines = [line.strip() for line in str(comment.get("body") or "").splitlines() if line.strip()]
		if not lines:
			continue
		line = lines[-1]
		rejection_item = re.match(r"^<!-- ai:guard-rejection:v1 item=([1-9][0-9]*)\b", line)
		user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
		login = user.get("login") or comment.get("author_login") or ""
		if login != trusted_login:
			if rejection_item and int(rejection_item.group(1)) == item:
				untrusted = True
			continue
		verdict_marker = MARKER_RE.fullmatch(line)
		if verdict_marker and int(verdict_marker.group("item")) == item \
			and verdict_marker.group("stop") == "scope-blocked" and verdict_marker.group("verdict") in VERDICTS:
			newest_verdict = (index, verdict_marker.group("verdict"))
		handoff = OPERATOR_HANDOFF_RE.fullmatch(line)
		if handoff and int(handoff.group("item")) == item:
			newest_handoff_index = index
			newest_handoff_id = comment.get("id")
		elif rejection_item and int(rejection_item.group(1)) == item:
			newest_guard = (index, AUTOMATION_PATH_REJECTION_RE.fullmatch(line), comment, line)
		elif lines[0] in GUARD_REJECTION_HEADERS:
			newest_guard = (index, None, comment, line)
	if newest_guard is None:
		return {"status": "none", "reason": "untrusted" if untrusted else "missing"}
	index, match, comment, line = newest_guard
	if match is None:
		if line.startswith("<!-- ai:guard-rejection:v1 ") and " guard=automation-path " in line:
			return {"status": "none", "reason": "malformed"}
		return {"status": "none", "reason": "superseded"}
	if int(match.group("item")) != item:
		return {"status": "none", "reason": "malformed"}
	try:
		cleaned = _decode_rejection_paths(match.group("paths"), int(match.group("count")), 100)
	except (ValueError, UnicodeDecodeError, binascii.Error, UsageError):
		return {"status": "none", "reason": "malformed"}
	return {
		"status": "ok", "guard": "automation-path", "reason": "automation-path",
		"run": match.group("run"), "paths": cleaned, "truncated": match.group("truncated") == "true",
		"comment_id": comment.get("id"), "created_at": comment.get("created_at", ""),
		"handoff_pending": newest_handoff_index > index,
		"handoff_comment_id": newest_handoff_id if newest_handoff_index > index else None,
		# The newest trusted scope-blocked verdict after the rejection, when it
		# would have been a handoff: a fix-up filed for it must not resume the
		# item into the same guard (#7287).
		"prior_handoff_verdict": newest_verdict[1]
		if newest_verdict[0] > index and newest_verdict[1] in ("descope", "operator_step") else None,
	}


def latest_automation_rejection(comments: object, trusted_login: str, item: int) -> dict:
	"""The newest trusted guard rejection on the item, when it is an automation-path one.

	`status: ok` carries its `run` and `paths` so the caller can re-run the
	current guard on them. Any other newest rejection (scope, scope-lock,
	destructive, an unencodable one), a truncated or malformed marker, or a run
	already re-granted once (`<!-- ai:unblock-regrant:v1 item=<n> run=<r> -->`)
	gives `status: none`: the item goes to the judge as before. Only comments by
	`trusted_login` count.
	"""
	if not isinstance(comments, list):
		raise InputError("comments must be a JSON array")
	newest = None
	regranted: set[str] = set()
	for comment in comments:
		if not isinstance(comment, dict):
			continue
		user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
		if (user.get("login") or comment.get("author_login") or "") != trusted_login:
			continue
		lines = [line.strip() for line in str(comment.get("body") or "").splitlines() if line.strip()]
		if not lines:
			continue
		last = lines[-1]
		regrant = REGRANT_MARKER_RE.fullmatch(last)
		if regrant and int(regrant.group("item")) == item:
			regranted.add(regrant.group("run"))
			continue
		rejection_item = re.match(r"^<!-- ai:guard-rejection:v1 item=([1-9][0-9]*)\b", last)
		if rejection_item and int(rejection_item.group(1)) == item:
			newest = last
		elif lines[0] in GUARD_REJECTION_HEADERS:
			# A rejection that could not encode its marker is the newest one,
			# and it is not re-checkable.
			newest = ""
	if newest is None:
		return {"status": "none", "reason": "missing"}
	match = AUTOMATION_REJECTION_RE.fullmatch(newest)
	if not match:
		return {"status": "none", "reason": "not_automation_path"}
	if match.group("truncated") == "true":
		return {"status": "none", "reason": "truncated"}
	try:
		encoded = match.group("paths")
		if len(encoded) > 512000:
			raise ValueError("oversized rejection")
		paths = json.loads(base64.b64decode(encoded, validate=True))
		count = int(match.group("count"))
		if not isinstance(paths, list) or not 0 < count < 100 or len(paths) != count:
			raise ValueError("invalid rejection count")
		cleaned = [_clean_path(path) for path in paths]
		if len(set(cleaned)) != len(cleaned):
			raise ValueError("duplicate rejection path")
	except (ValueError, UnicodeDecodeError, binascii.Error, UsageError):
		return {"status": "none", "reason": "malformed"}
	if match.group("run") in regranted:
		return {"status": "none", "reason": "already_regranted", "run": match.group("run")}
	return {"status": "ok", "run": match.group("run"), "paths": cleaned}


def head_failure_cap(comments: object, trusted_login: str, head_sha: str) -> dict:
	"""The newest trusted review failure-cap marker for this PR head (issue #10754).

	Only comments by `trusted_login` count (the author test parse_markers
	uses), and the marker must sit on a line of its own. `reason` is kept only
	when it is a plain token; anything else is never non-retryable. No API call.
	"""
	if not isinstance(comments, list):
		raise InputError("comments must be a JSON array")
	if not isinstance(head_sha, str) or not HEAD_SHA_RE.fullmatch(head_sha):
		raise UsageError("--head-sha must be 40 lower-case hex characters")
	newest = None
	for index, comment in enumerate(comments):
		if not isinstance(comment, dict):
			continue
		user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
		if (user.get("login") or comment.get("author_login") or "") != trusted_login:
			continue
		for line in str(comment.get("body") or "").splitlines():
			match = FAILURE_CAP_MARKER_RE.match(line.strip())
			if not match or match.group("head") != head_sha:
				continue
			fields = dict(
				part.split("=", 1) for part in match.group("fields").split() if "=" in part
			)
			key = (str(comment.get("created_at") or ""), index)
			if newest is None or key >= newest[0]:
				newest = (key, fields)
	if newest is None:
		return {"status": "none", "head_sha": head_sha, "reason": "", "fp": "", "non_retryable": False}
	fields = newest[1]
	reason = fields.get("reason", "")
	reason = reason if FAILURE_CAP_REASON_RE.match(reason) else ""
	fp = fields.get("fp", "")
	fp = fp if FAILURE_CAP_FP_RE.match(fp) else ""
	return {
		"status": "capped",
		"head_sha": head_sha,
		"reason": reason,
		"fp": fp,
		"non_retryable": reason in REVIEW_NON_RETRYABLE_CAP_REASONS,
	}


_REVIEW_EDITOR_HELPERS: dict = {}


def _load_review_editor_helpers():
	"""(_instruction_paths, allowed) from the scripts next to this file, or None (fail open).

	Imported by explicit path under private module names, never through the
	current directory, as unblock_actions._load_ownership does.
	"""
	if "helpers" in _REVIEW_EDITOR_HELPERS:
		return _REVIEW_EDITOR_HELPERS["helpers"]
	helpers = None
	try:
		here = Path(__file__).resolve()
		loaded = []
		for module_name, file_name, attr in (
			("_unblock_ledger_actions", "unblock_actions.py", "_instruction_paths"),
			("_unblock_ledger_review_ws", "review_untrusted_workspace.py", "allowed"),
		):
			spec = importlib.util.spec_from_file_location(module_name, here.with_name(file_name))
			if spec is None or spec.loader is None:
				raise ImportError(file_name)
			module = importlib.util.module_from_spec(spec)
			spec.loader.exec_module(module)
			function = getattr(module, attr, None)
			if not callable(function):
				raise ImportError(attr)
			loaded.append(function)
		helpers = tuple(loaded)
	except Exception:
		helpers = None
		print("warning: review editor path check unavailable (helper import failed); skipping it", file=sys.stderr)
	_REVIEW_EDITOR_HELPERS["helpers"] = helpers
	return helpers


def _review_editor_path_inventory_dependent(path: str) -> bool:
	"""Paths whose admission depends on the run's frozen inventory or plan grant."""
	parts = path.split("/")
	if len(parts) == 3 and parts[0] == ".claude" and parts[1] in ("commands", "docs") and parts[2].endswith(".md"):
		return True
	return len(parts) == 3 and parts[:2] == [".github", "ai"]


def _check_review_editor_paths(text: str, repo: str = "") -> None:
	"""Refuse instructions that need the review editor to write a path it never admits (#10754).

	Uses the review editor's own admission rule (review_untrusted_workspace.
	allowed); inventory- or grant-dependent paths are skipped, and a helper
	that cannot load or raises leaves the check open.
	"""
	if not text:
		return
	helpers = _load_review_editor_helpers()
	if helpers is None:
		return
	instruction_paths, allowed = helpers
	try:
		for path in instruction_paths(text, repo):
			if _review_editor_path_inventory_dependent(path):
				continue
			if not allowed(path):
				slug = re.sub(r"[^A-Za-z0-9._/-]", "", path)[:120]
				raise UsageError(f"review_editor_path_excluded:{slug}")
	except UsageError:
		raise
	except Exception:
		print("warning: review editor path check raised; skipping it", file=sys.stderr)
		return


def operator_step_kind(placeholder: str, operator_instructions: str) -> str:
	"""How an operator step ends: `variable_or_secret`, `other`, or '' for an _ENABLED off switch.

	`variable_or_secret` only when the instructions name the exact placeholder
	as a whole token and say variable or secret (case-insensitive): only such a
	step ends by itself through the judge's variable/secret check (#9484).
	"""
	if not isinstance(placeholder, str) or not placeholder.endswith(OPERATOR_PLACEHOLDER_SUFFIX):
		return ""
	text = operator_instructions if isinstance(operator_instructions, str) else ""
	names_it = re.search(r"(?<![A-Za-z0-9_])" + re.escape(placeholder) + r"(?![A-Za-z0-9_])", text)
	if names_it and OPERATOR_STEP_KIND_WORD_RE.search(text):
		return OPERATOR_STEP_KIND_VARIABLE
	return OPERATOR_STEP_KIND_OTHER


def variable_step_placeholders_from_comments(comments: object, trusted_login: str, item: int) -> list[str]:
	"""The placeholder of the item's newest trusted operator_step verdict, when it is a variable step.

	Looks at the newest comment by the trusted login whose last non-empty line
	is an `ai:unblock:v1` marker for this item; returns `[NAME]` only when that
	verdict is `operator_step` and its comment has both the "Stays off behind
	`NAME`" line and the `variable_or_secret` kind line. Otherwise `[]`: a
	verdict comment from before #9484 (no kind line) is never a variable step.
	"""
	if not isinstance(comments, list):
		raise InputError("comments must be a JSON array")
	newest = None
	for comment in comments:
		if not isinstance(comment, dict):
			continue
		user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
		if (user.get("login") or comment.get("author_login") or "") != trusted_login:
			continue
		lines = [line.strip() for line in str(comment.get("body") or "").splitlines() if line.strip()]
		if not lines:
			continue
		match = MARKER_RE.match(lines[-1])
		if not match or int(match.group("item")) != item:
			continue
		created = str(comment.get("created_at") or "")
		if newest is None or created >= newest[0]:
			newest = (created, match.group("verdict"), lines)
	if newest is None or newest[1] != "operator_step":
		return []
	names = [m.group("n") for m in (STAYS_OFF_LINE_RE.match(line) for line in newest[2]) if m]
	if not names or not names[0].endswith(OPERATOR_PLACEHOLDER_SUFFIX) or VARIABLE_STEP_KIND_LINE not in newest[2]:
		return []
	return [names[0]]


def recorded_operator_step_placeholders_from_comments(comments: object, trusted_login: str, item: int) -> list[str]:
	"""Every `_UNSET_OPERATOR_STEP` placeholder a trusted operator_step verdict recorded on the item.

	Phase 5a (#10658): reads each comment by the trusted login whose last
	non-empty line is an `ai:unblock:v1` marker for this item with
	`verdict=operator_step`, and collects its "Stays off behind `NAME`" name
	when that name ends in OPERATOR_PLACEHOLDER_SUFFIX. Sorted and unique.
	Every such verdict counts, including those before an audit reset.
	"""
	if not isinstance(comments, list):
		raise InputError("comments must be a JSON array")
	names: set[str] = set()
	for comment in comments:
		if not isinstance(comment, dict):
			continue
		user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
		if (user.get("login") or comment.get("author_login") or "") != trusted_login:
			continue
		lines = [line.strip() for line in str(comment.get("body") or "").splitlines() if line.strip()]
		if not lines:
			continue
		match = MARKER_RE.match(lines[-1])
		if not match or int(match.group("item")) != item or match.group("verdict") != "operator_step":
			continue
		for line in lines:
			stays_off = STAYS_OFF_LINE_RE.match(line)
			if stays_off and stays_off.group("n").endswith(OPERATOR_PLACEHOLDER_SUFFIX):
				names.add(stays_off.group("n"))
				break
	return sorted(names)


def _operator_step_resume_enabled(raw: str | None = None) -> bool:
	"""UNBLOCK_OPERATOR_STEP_RESUME_ENABLED (or `raw`): unset, empty or `true` on; `false` off.

	Any other value stays on and prints one `::warning::` line on stderr
	(stdout carries the JSON result, so it is never written here).
	"""
	if raw is None:
		raw = os.environ.get(OPERATOR_STEP_RESUME_ENV, "")
	value = str(raw).strip().lower()
	if value in ("", "true"):
		return True
	if value == "false":
		return False
	print(
		f"::warning::{OPERATOR_STEP_RESUME_ENV} is not true or false; operator-step resume stays on",
		file=sys.stderr,
	)
	return True


def invalid_verdict_streak(
	comments: object, trusted_login: str, item: int, stop: str, fp: str, since: dt.datetime | None = None,
) -> int:
	"""Refused judge answers in a row for this item, stop and fingerprint.

	Walks the trusted login's comments in order and looks only at those whose
	last non-empty line is an unblock marker for this item (`ai:unblock:v1` or
	`ai:unblock-wait:v1`). An invalid-verdict marker for the same stop and
	fingerprint adds one; any other unblock marker for the item (a round, a
	hold, a fix-up wait, an invalid verdict on another block) ends the run.
	The older invalid-verdict marker without stop and fingerprint is neither
	counted nor a break. The judge also posts it when the model gave no answer
	(bad config, isolation failure), so a run with no answer between two
	refused answers leaves them in a row: no other answer came between them,
	and the no-answer run itself never parks. With ``since`` (the audit reset,
	issue #10613), a comment created at or before it is skipped; one without a
	parseable time still counts. No API call.
	"""
	if not isinstance(comments, list):
		raise InputError("comments must be a JSON array")
	streak = 0
	item_prefixes = tuple(f"{prefix}item={item} " for prefix in MARKER_PREFIXES_FOR_STREAK)
	legacy_line = f"<!-- ai:unblock-wait:v1 item={item} reason=invalid_verdict -->"
	for comment in comments:
		if not isinstance(comment, dict):
			continue
		user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
		if (user.get("login") or comment.get("author_login") or "") != trusted_login:
			continue
		lines = [line.strip() for line in str(comment.get("body") or "").splitlines() if line.strip()]
		if not lines or not lines[-1].startswith(item_prefixes):
			continue
		if since is not None and _created_at_or_before(comment, since):
			continue
		last = lines[-1]
		if last == legacy_line:
			continue
		match = INVALID_VERDICT_MARKER_RE.match(last)
		if match and int(match.group("item")) == item and match.group("stop") == stop and match.group("fp") == fp:
			streak += 1
		else:
			streak = 0
	return streak


def _comment_time(comment: dict) -> dt.datetime | None:
	"""The comment's ``created_at`` as a UTC-aware time, or None when missing or unparseable."""
	created = comment.get("created_at") if isinstance(comment, dict) else None
	if not isinstance(created, str) or not created:
		return None
	try:
		return _parse_time(created)
	except UsageError:
		return None


def _created_at_or_before(comment: dict, reset_at: dt.datetime) -> bool:
	"""True only for a comment with a parseable time at or before ``reset_at`` (no time keeps counting)."""
	created = _comment_time(comment)
	return created is not None and created <= reset_at


def audit_reset_time(comments: object, trusted_login: str, item: int) -> dt.datetime | None:
	"""The time of the item's audit reset (issue #10613), or None.

	Takes the trusted login's comments whose last non-empty line is an
	``ai:audit-hold:v1`` marker for this item with ``state=done``, in time
	order (a comment without a parseable time is skipped), keeps the first
	MAX_AUDIT_REOPENS of them, and returns the newest of those. A later
	``state=done`` marker changes nothing, so the audit can reset an item's
	rounds at most MAX_AUDIT_REOPENS times. No API call.
	"""
	if not isinstance(comments, list):
		raise InputError("comments must be a JSON array")
	stamps: list[dt.datetime] = []
	for comment in comments:
		if not isinstance(comment, dict):
			continue
		user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
		if (user.get("login") or comment.get("author_login") or "") != trusted_login:
			continue
		lines = [line.strip() for line in str(comment.get("body") or "").splitlines() if line.strip()]
		match = AUDIT_HOLD_RE.match(lines[-1]) if lines else None
		if not match or int(match.group("item")) != item or match.group("state") != "done":
			continue
		created = _comment_time(comment)
		if created is not None:
			stamps.append(created)
	kept = sorted(stamps)[:MAX_AUDIT_REOPENS]
	return kept[-1] if kept else None


def resolve_max_rounds_per_item(raw: str | None = None) -> int:
	"""The per-item round cap from UNBLOCK_MAX_ROUNDS_PER_ITEM (or `raw`).

	Unset or empty gives MAX_ROUNDS_PER_ITEM. Only an ASCII decimal integer is
	accepted; anything else falls back to the default, and an integer outside
	the floor..ceiling range is clamped, each with one `::warning::` line on
	stderr. stdout is never written: `decide` output is redirected into the
	decision file. A bad value never fails `decide`, so the item is still judged.
	"""
	if raw is None:
		raw = os.environ.get(UNBLOCK_MAX_ROUNDS_ENV, "")
	value = str(raw).strip()
	if not value:
		return MAX_ROUNDS_PER_ITEM
	if not re.fullmatch(r"[0-9]+", value, flags=re.ASCII):
		shown = "".join(char for char in value[:32] if char.isprintable())
		print(
			f"::warning::{UNBLOCK_MAX_ROUNDS_ENV}='{shown}' is not an integer; using {MAX_ROUNDS_PER_ITEM}",
			file=sys.stderr,
		)
		return MAX_ROUNDS_PER_ITEM
	# int() refuses more than 4300 digits on Python 3.11+ (ValueError); any value
	# longer than 3 significant digits is above the ceiling, so skip the parse.
	digits = value.lstrip("0") or "0"
	number = int(digits) if len(digits) <= 3 else MAX_ROUNDS_PER_ITEM_CEILING + 1
	clamped = min(max(number, MAX_ROUNDS_PER_ITEM_FLOOR), MAX_ROUNDS_PER_ITEM_CEILING)
	if clamped != number:
		shown = value[:32]
		print(
			f"::warning::{UNBLOCK_MAX_ROUNDS_ENV}='{shown}' is out of range "
			f"{MAX_ROUNDS_PER_ITEM_FLOOR}-{MAX_ROUNDS_PER_ITEM_CEILING}; using {clamped}",
			file=sys.stderr,
		)
	return clamped


def chain_depth(title: object) -> int:
	"""How many chain prefixes the title starts with (0 for an ordinary title)."""
	text = title if isinstance(title, str) else ""
	depth, position = 0, 0
	while True:
		prefix = _CHAIN_TITLE_PREFIX_RE.match(text, position)
		if prefix is None:
			return depth
		depth += 1
		position = prefix.end()


def decide(
	item: int,
	stop: str,
	fp: str,
	item_entries: list[dict],
	project_entries: list[dict] | None,
	now: dt.datetime,
	kind: str = "issue",
	last_activity: dt.datetime | None = None,
	rejection: dict | None = None,
	*,
	security_issue: bool = False,
	holds: list[dict] | None = None,
	wait_enabled: bool = True,
	invalid_verdicts_in_row: int = 0,
	max_rounds_per_item: int | None = None,
	variable_step_placeholders: list[str] | None = None,
	chain_title: str = "",
	host_terminal: str = "",
	audit_reset_at: dt.datetime | None = None,
	recorded_operator_step_placeholders: list[str] | None = None,
	cancel_enabled: bool = True,
	base_delivered_ready: bool = False,
) -> dict:
	"""What the judge may still do for this item.

	``base_delivered_ready`` (issue #11754) true puts `base_delivered` on an
	issue's menu; the judge sets it only after the merge-conflict hand-over
	gate passed and the base-commit evidence was read. False (the default)
	keeps every menu as before.

	``cancel_enabled`` (issue #11082, UNBLOCK_JUDGE_CANCELLED_ENABLED) false
	takes `cancelled` off the menu; it is also off for anything but an issue,
	an ai:security issue and a no-waiver stop.

	``recorded_operator_step_placeholders`` (Phase 5a, #10658): the
	`_UNSET_OPERATOR_STEP` placeholders already recorded on this item; output
	as a sorted list so `validate` refuses them again. None means none.

	``audit_reset_at`` (issue #10613, ``audit_reset_time``): this item's
	verdict entries and hold markers created at or before it are left out of
	the per-item counters; entries without a time keep counting, and
	``project_rounds`` still counts the full pool. None changes nothing.

	``host_terminal`` (issue #10383) is one of HOST_TERMINAL_REASONS when the
	judge verified a terminal host fact; it is the terminal reason ahead of
	every other one. Empty (the default) changes nothing.

	``chain_title`` is the title the item's chain depth is read from (the
	item's own title, or for a trusted PR the title of the issue it
	implements); see "Chain depth cap" above. Empty means depth 0.
	"""
	if kind not in ITEM_KINDS:
		raise UsageError(f"unknown item kind {kind!r}; expected one of {list(ITEM_KINDS)}")
	if max_rounds_per_item is None:
		max_rounds_per_item = resolve_max_rounds_per_item()
	own = [entry for entry in item_entries if entry["item"] == item]
	# A marker posted on both the item and the tracking issue counts once.
	seen = set()
	pool = []
	for entry in own + list(project_entries or []):
		key = (entry["item"], entry["round"], entry["fingerprint"], entry["verdict"])
		if key in seen:
			continue
		seen.add(key)
		pool.append(entry)
	project_rounds = len(
		{(entry["item"], entry["round"]) for entry in pool}
	) if project_entries is not None else None
	# Every round number this item ever used, before any audit reset: the next
	# round continues past them, so a new marker never repeats an old one.
	all_item_rounds = {entry["round"] for entry in pool if entry["item"] == item}

	def _before_reset(entry: dict) -> bool:
		if audit_reset_at is None or entry["item"] != item or not entry.get("created_at"):
			return False
		try:
			return _parse_time(entry["created_at"]) <= audit_reset_at
		except UsageError:
			return False

	pool = [entry for entry in pool if not _before_reset(entry)]
	item_rounds = len({entry["round"] for entry in pool if entry["item"] == item})
	next_round = item_rounds + 1
	if audit_reset_at is not None and all_item_rounds:
		next_round = max(next_round, max(all_item_rounds) + 1)
	used = sorted({entry["verdict"] for entry in pool if entry["stop"] == stop and entry["fingerprint"] == fp})
	# Issue #11082: `cancelled` files nothing and acts only on evidence the
	# judge re-checks every time, but its marker is recorded before its close
	# runs; a used one stays on the menu so a failed close can be retried. It
	# never keeps an otherwise exhausted menu open (see menu_exhausted below).
	allowed = [
		verdict
		for verdict in VERDICTS
		if verdict in (TERMINAL_VERDICT, CANCELLED_VERDICT) or verdict not in used
	]
	if stop not in GUARD_STOPS or not isinstance(rejection, dict) or rejection.get("status") != "ok" \
		or rejection.get("guard") != GUARD_FOR_STOP.get(stop) or not isinstance(rejection.get("paths"), list) \
		or not rejection["paths"] or (stop == "scope-blocked" and len(rejection["paths"]) > MAX_OVERRIDE_PATHS) \
		or (stop == "scope-blocked" and rejection.get("reason") != "out-of-scope") \
		or (stop == "destructive-blocked" and rejection.get("reason") not in OVERRIDABLE_DESTRUCTIVE_REASONS):
		allowed = [verdict for verdict in allowed if verdict != "override_guard"]
	if stop in NO_WAIVER_STOPS:
		allowed = [verdict for verdict in allowed if verdict != "accept_with_followup"]
	# An ai:security issue is a security finding: it is never waived with a
	# follow-up, whatever stop it is blocked under (#6541). A split goes
	# through `reissue`, which carries the finding marker and label.
	if kind == "issue" and security_issue:
		allowed = [verdict for verdict in allowed if verdict != "accept_with_followup"]
	if kind != "issue":
		allowed = [verdict for verdict in allowed if verdict not in ISSUE_ONLY_VERDICTS]
	if kind == "project":
		allowed = [verdict for verdict in allowed if verdict not in NOT_FOR_PROJECT_VERDICTS]
	# Issue #11082: a cancellation closes the item, so it never waives a
	# security finding or a failed security pass / validation.
	if kind != "issue" or security_issue or stop in NO_WAIVER_STOPS or not cancel_enabled:
		allowed = [verdict for verdict in allowed if verdict != CANCELLED_VERDICT]
	if kind != "issue" or not base_delivered_ready:
		allowed = [verdict for verdict in allowed if verdict != BASE_DELIVERED_VERDICT]
	item_chain_depth = chain_depth(chain_title)
	chain_capped = item_chain_depth >= MAX_CHAIN_DEPTH
	if chain_capped:
		allowed = [verdict for verdict in allowed if verdict not in CHAIN_VERDICTS]
	# A hold is not a round, so it is bounded by its own count instead.
	holds = [hold for hold in (holds or []) if isinstance(hold, dict)]
	holds_met = sorted({f"{hold.get('kind')}:{hold.get('ref')}" for hold in holds if hold.get("state") == "done"})
	# Issue #10881: the met holds that carried ` delivers=true`; a delivers wait
	# may reuse a condition an ordinary hold met, never one a delivers hold met.
	holds_met_delivers = sorted({
		f"{hold.get('kind')}:{hold.get('ref')}" for hold in holds if hold.get("state") == "done" and hold.get("delivers") is True
	})
	if audit_reset_at is not None:
		holds = [hold for hold in holds if not _created_at_or_before(hold, audit_reset_at)]
	if not wait_enabled or len(holds) >= MAX_HOLDS_PER_ITEM:
		allowed = [verdict for verdict in allowed if verdict != "wait"]
	# The terminal close is never on the model's menu (issue #6557): the judge
	# reads public comments, so a comment steering it to `close` must not be
	# able to abandon a blocked item. `close` is offered only below, once a
	# deterministic terminal condition holds.
	options = [verdict for verdict in allowed if verdict != TERMINAL_VERDICT]
	# The 24-hour clock measures how long *this* block has outlived its last
	# round, so only rounds on the same stop and fingerprint count. A round on
	# an earlier, cleared block must not make a new block terminal on sight:
	# binance-blessings#249 was closed on the first round of a new
	# harness-broken block because its previous round, on another
	# fingerprint, was three days old. The item and project caps still bound
	# an item whose fingerprint keeps changing.
	last_times = [
		_parse_time(entry["created_at"])
		for entry in pool
		if entry["item"] == item and entry["created_at"] and entry["stop"] == stop and entry["fingerprint"] == fp
	]
	# A fix-up's follow-up (the reset posted after it merged) restarts the
	# 24-hour clock, so the reset gets its chance before the terminal close.
	if last_times and last_activity is not None:
		last_times.append(last_activity)
	terminal_reason = ""
	if host_terminal and host_terminal not in HOST_TERMINAL_REASONS:
		raise UsageError(f"unknown host terminal {host_terminal!r}; expected one of {list(HOST_TERMINAL_REASONS)}")
	if host_terminal:
		terminal_reason = host_terminal
	elif item_rounds >= max_rounds_per_item:
		terminal_reason = "item_cap"
	elif project_rounds is not None and project_rounds >= MAX_ROUNDS_PER_PROJECT:
		terminal_reason = "project_cap"
	elif last_times and now - max(last_times) >= dt.timedelta(hours=BLOCKED_AFTER_LAST_ROUND_HOURS):
		terminal_reason = "still_blocked_24h"
	elif not [verdict for verdict in options if verdict != CANCELLED_VERDICT]:
		terminal_reason = "menu_exhausted"
	elif invalid_verdicts_in_row >= INVALID_VERDICT_PARK_AFTER:
		terminal_reason = "invalid_verdicts"
	result = {
		"item": item,
		"kind": kind,
		"stop": stop,
		"fingerprint": fp,
		"item_rounds": item_rounds,
		"project_rounds": project_rounds,
		"next_round": next_round,
		"used": used,
		"allowed": [TERMINAL_VERDICT] if terminal_reason else options,
		"terminal": bool(terminal_reason),
		"terminal_reason": terminal_reason,
		"chain_depth": item_chain_depth,
		"chain_capped": chain_capped,
		"holds_used": len(holds),
		"holds_met": holds_met,
		"invalid_verdict_streak": invalid_verdicts_in_row,
		"invalid_verdict_park_after": INVALID_VERDICT_PARK_AFTER,
		"max_rounds_per_item": max_rounds_per_item,
		# Placeholders a `wait` on placeholder_retired may name (#9484).
		"variable_step_placeholders": sorted(
			{name for name in (variable_step_placeholders or []) if isinstance(name, str)}
		),
		# Issue #10613: the audit reset the per-item counters at this time ("" = none).
		"audit_reset_at": audit_reset_at.isoformat() if audit_reset_at is not None else "",
		# Phase 5a (#10658): placeholders an `operator_step` verdict may not name again.
		"recorded_operator_step_placeholders": sorted(
			{name for name in (recorded_operator_step_placeholders or []) if isinstance(name, str)}
		),
	}
	# Issue #10881: only present once a delivers hold was met, so every other
	# decision (and the judge context built from it) stays byte-identical.
	if holds_met_delivers:
		result["holds_met_delivers"] = holds_met_delivers
	return result


def _strip_comment_delimiters(text: str) -> str:
	"""Remove every `<!--` and `-->`, repeating until none is left.

	Verdict text is posted in comments whose last line is a trusted
	`<!-- ai:... -->` marker, so it must never carry a comment delimiter.
	Removing them, instead of refusing the whole verdict, keeps an answer that
	only quotes one, such as a changelog fragment's `<!-- changelog: fixed -->`
	line (tele-funtoken-msg-scoring#4770). Repeating to a fixed point means a
	removal cannot join two halves into a new delimiter (`<!<!---- ` gives
	`<!-- ` after one pass and nothing after the next).
	"""
	while True:
		stripped = text.replace("<!--", "").replace("-->", "")
		if stripped == text:
			return stripped
		text = stripped


def _clean_text(value: object, field: str, required: bool) -> str:
	if value is None:
		value = ""
	if not isinstance(value, str):
		raise UsageError(f"verdict field {field!r} must be a string")
	text = " ".join(_strip_comment_delimiters(value).split())
	if required and not text:
		raise UsageError(f"verdict field {field!r} must not be empty")
	return text[:MAX_TEXT]


def _clean_text_word_cut(value: str) -> str:
	"""`_clean_text` for a descope's follow-up text (#10772): cut at MAX_TEXT on a word boundary.

	The cut falls on the last space within the cap when there is one, so an
	issue reference such as `#10585` is never split into `#1058`; a single
	token longer than the cap is still hard-cut.
	"""
	text = " ".join(_strip_comment_delimiters(value).split())
	if len(text) <= MAX_TEXT:
		return text
	window = text[: MAX_TEXT + 1]
	if " " not in window:
		return text[:MAX_TEXT]
	return window.rsplit(" ", 1)[0]


# Issue references kept by `_clean_dropped_scope`, as whole tokens: an issue
# URL, `owner/repo#N` or `#N`, so a cross-repository reference is never
# re-emitted as a bare local `#N` (#10772 review). A `#N` that is the label of
# a Markdown link (`[#42](https://github.com/acme/other/issues/42)`) is not a
# reference of its own: the link destination names the issue.
_DROPPED_SCOPE_REF_RE = re.compile(
	r"https?://github\.com/[\w.-]+/[\w.-]+/issues/[0-9]+(?![0-9A-Za-z_])|(?:[\w.-]+/[\w.-]+)?#[0-9]+(?![0-9A-Za-z_]|\]\()"
)


def _trim_cut_reference(head: str, rest: str) -> str:
	"""Drop the digits of a reference a plain slice cut in two (`#10585` -> `#105`), so it is not read as another issue."""
	if rest[:1].isalnum() or rest[:1] == "_":
		# \Z, not $: `$` also matches before a trailing newline, which would
		# trim a complete reference such as "#105\n".
		return re.sub(r"(#|/issues/)[0-9]+\Z", r"\1", head)
	return head


def _clean_dropped_scope(value: str) -> str:
	"""`_clean_text_word_cut` for `dropped_scope` that keeps every issue reference (#10772 review).

	The follow-up exists to name the dropped child issues, so when the word cut
	at MAX_TEXT would lose a reference (`#N`, `owner/repo#N` or an issue URL),
	the text is cut at half the cap instead and the lost references follow as
	`(also: #a #b)`, whole references only, within MAX_TEXT.
	"""
	# Bound the model-supplied input before the reference scans (#10772
	# review): the cut keeps at most MAX_TEXT characters anyway.
	value = _trim_cut_reference(value[: MAX_TEXT * 8], value[MAX_TEXT * 8 :])
	cut = _clean_text_word_cut(value)
	text = " ".join(_strip_comment_delimiters(value).split())
	kept = set(_DROPPED_SCOPE_REF_RE.findall(cut))
	if cut == text or all(ref in kept for ref in _DROPPED_SCOPE_REF_RE.findall(text)):
		return cut
	# Here the text is longer than MAX_TEXT, so it is longer than half the cap.
	window = text[: MAX_TEXT // 2 + 1]
	head = window.rsplit(" ", 1)[0] if " " in window else _trim_cut_reference(text[: MAX_TEXT // 2], text[MAX_TEXT // 2 :])
	head_refs = set(_DROPPED_SCOPE_REF_RE.findall(head))
	refs: list[str] = []
	for ref in dict.fromkeys(_DROPPED_SCOPE_REF_RE.findall(text)):
		if ref in head_refs:
			continue
		if len(head) + len(" (also: )") + len(" ".join(refs + [ref])) > MAX_TEXT:
			break
		refs.append(ref)
	return f"{head} (also: {' '.join(refs)})" if refs else cut


DROPPED_SCOPE_REFS_ONLY_PREFIX = "Dropped child issues (description withheld by the sandbox check):"


def _dropped_scope_refs_only(value: str) -> str:
	"""Fixed text naming only the issue references of `value`, within MAX_TEXT, else "" (#10772 review).

	Used when the description matches a sandbox pattern: the references are
	what the follow-up needs to trace the dropped work. The result is checked
	again and is "" when it still matches or names no reference.
	"""
	refs: list[str] = []
	bounded = _trim_cut_reference(value[: MAX_TEXT * 8], value[MAX_TEXT * 8 :])
	for ref in dict.fromkeys(_DROPPED_SCOPE_REF_RE.findall(bounded)):
		# A reference whose own text matches a sandbox pattern (for example
		# `yarnpkg/yarn#9`) is left out alone, so it cannot drop the others.
		try:
			_check_sandbox_instructions(f"{DROPPED_SCOPE_REFS_ONLY_PREFIX} {ref}")
		except UsageError:
			continue
		if len(DROPPED_SCOPE_REFS_ONLY_PREFIX) + len(" ".join(refs + [ref])) + 1 > MAX_TEXT:
			break
		refs.append(ref)
	if not refs:
		return ""
	text = f"{DROPPED_SCOPE_REFS_ONLY_PREFIX} {' '.join(refs)}"
	try:
		_check_sandbox_instructions(text)
	except UsageError:
		return ""
	return text


def _clean_path(value: object) -> str:
	if not isinstance(value, str):
		raise UsageError("override paths must be strings")
	path = value.strip()
	while path.startswith("./"):
		path = path[2:]
	if (
		not path
		or path.startswith("/")
		or "\\" in path
		or any(part in ("", ".", "..") for part in path.rstrip("/").split("/"))
		or any(ch in path for ch in "*?[]{}")
		or any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in path)
	):
		raise UsageError(f"override path {value!r} must be a plain relative path without globs or '..'")
	return path


def rejection_snapshot(run: object, artifact: object, zip_path: str, item: int, repo: str, approved: object = None) -> dict:
	"""Verify an Actions artifact against the failed implement run, not comment text."""
	if not isinstance(run, dict) or not isinstance(artifact, dict):
		raise UsageError("rejection run and artifact must be objects")
	run_id = run.get("id")
	if type(run_id) is not int or run_id < 1 or any(
		(not isinstance(run.get(key), dict) or run[key].get("full_name") != repo)
		for key in ("repository", "head_repository")
	) or not isinstance(run.get("path"), str) or run["path"] not in IMPLEMENT_WORKFLOW_PATHS \
		or run.get("status") != "completed" or run.get("conclusion") != "failure":
		raise UsageError("rejection run is not a failed same-repository implement run")
	artifact_id = artifact.get("id")
	artifact_size = artifact.get("size_in_bytes")
	if (
		type(artifact_id) is not int or artifact_id < 1
		or artifact.get("name") != f"destructive-rejection-issue-{item}"
		or artifact.get("expired") is not False
		or not isinstance(artifact.get("workflow_run"), dict)
		or type(artifact["workflow_run"].get("id")) is not int
		or artifact["workflow_run"].get("id") != run_id
		or type(artifact_size) is not int or not 0 < artifact_size <= REJECTION_MAX_BYTES
	):
		raise UsageError("rejection artifact provenance or size is invalid")
	try:
		if Path(zip_path).stat().st_size > REJECTION_MAX_BYTES:
			raise UsageError("rejection zip exceeds size limit")
		with zipfile.ZipFile(zip_path) as archive:
			entries = archive.infolist()
			if len(entries) != 1 or entries[0].filename != "destructive_rejection.json" or entries[0].file_size > REJECTION_MAX_BYTES:
				raise UsageError("rejection zip must contain exactly one bounded JSON file")
			with archive.open(entries[0]) as stream:
				data = stream.read(REJECTION_MAX_BYTES + 1)
			if len(data) > REJECTION_MAX_BYTES:
				raise UsageError("rejection JSON exceeds size limit")
			snapshot = json.loads(data)
	except (OSError, ValueError, zipfile.BadZipFile, RuntimeError, EOFError) as exc:
		raise UsageError("rejection zip is unreadable") from exc
	if not isinstance(snapshot, dict) or (
		snapshot.get("schema") != "destructive_rejection.v1"
		or type(snapshot.get("issue")) is not int or snapshot["issue"] != item
		or type(snapshot.get("run_id")) is not int or snapshot["run_id"] != run_id
		or type(snapshot.get("run_attempt")) is not int or snapshot["run_attempt"] < 1
		or snapshot["run_attempt"] != run.get("run_attempt")
		or snapshot.get("reason") != "bulk-delete"
	):
		raise UsageError("rejection snapshot does not match the issue and run")
	paths = snapshot.get("paths")
	if not isinstance(paths, list) or not paths or any(not isinstance(path, str) or not path for path in paths):
		raise UsageError("rejection paths must be a non-empty list of strings")
	if approved is not None:
		if not isinstance(approved, list) or not approved or any(not isinstance(path, str) for path in approved):
			raise UsageError("approved deletions must be a non-empty list of strings")
		if not set(approved) <= set(paths):
			raise UsageError("approved_paths_not_rejected")
	return {"run_id": run_id, "reason": "bulk-delete", "paths": paths}


def _check_sandbox_instructions(text: str) -> None:
	"""Refuse instructions the network-less implement sandbox cannot follow."""
	if not text:
		return
	candidates = (text, _QUOTED_RUN_RE.sub("Q", text))
	for pattern_id, pattern in SANDBOX_INCOMPATIBLE_PATTERNS:
		if any(pattern.search(candidate) for candidate in candidates):
			raise UsageError(f"sandbox_incompatible:{pattern_id}")


def validate(
	verdict: object,
	decision: object,
	repo: str,
	rejection: dict | None = None,
	rejected: object = None,
	*,
	sandbox_check: bool = False,
	linked_pr: dict | None = None,
	pr_head: dict | None = None,
	base_commits: dict | None = None,
) -> dict:
	"""Refuse anything outside the menu or the hard limits; return the normalised verdict.

	``base_commits`` (issue #11754) is the judge's base_commits.json; a
	`base_delivered` verdict is refused with ``base_delivered:<reason>`` unless
	its ``delivered_by.pr`` is a PR listed there and every acceptance item is
	``delivered`` with evidence.

	``linked_pr`` is the issue's open pull request (``{"number": <n>, ...}``);
	with a positive integer number, `retry_budget` and `reissue` are refused
	with ``linked_open_pr:<n>``. ``None`` or ``{}`` changes nothing.

	``pr_head`` is `head-cap` output for a PR item (issue #10754): with
	``non_retryable`` true, `retry_budget` is refused with
	``head_capped_non_retryable:<reason>``; with ``sandbox_check``, its
	instructions are also checked against the review editor's paths.
	``None`` or ``{}`` changes nothing for the cap.
	"""
	if not isinstance(verdict, dict) or not isinstance(decision, dict):
		raise UsageError("verdict and decision must be JSON objects")
	name = verdict.get("verdict")
	allowed = decision.get("allowed") or []
	if name not in VERDICTS:
		raise UsageError(f"unknown verdict {name!r}")
	if name not in allowed:
		raise UsageError(f"verdict {name!r} is not allowed here; allowed: {allowed}")
	# Issue #10149: the issue's open pull request already carries the work.
	if name in LINKED_PR_REFUSED_VERDICTS and isinstance(linked_pr, dict):
		linked_number = linked_pr.get("number")
		if type(linked_number) is int and linked_number > 0:
			raise UsageError(f"linked_open_pr:{linked_number}")
	# Issue #10754: the review gate skips every review on a capped head.
	if name in HEAD_CAPPED_REFUSED_VERDICTS and isinstance(pr_head, dict) and pr_head.get("non_retryable") is True:
		cap_reason = pr_head.get("reason")
		cap_reason = cap_reason if isinstance(cap_reason, str) and FAILURE_CAP_REASON_RE.match(cap_reason) else "unknown"
		raise UsageError(f"head_capped_non_retryable:{cap_reason}")
	# Issue #11213: optional strict boolean; never inferred from instruction text.
	# A present JSON null is refused too; only a missing key means "absent".
	no_code_change_value = verdict.get("no_code_change")
	if "no_code_change" in verdict and type(no_code_change_value) is not bool:
		raise UsageError("no_code_change must be true or false")
	# Independent of `allowed`: a hand-built or tampered decision that lists
	# `close` without a deterministic terminal condition is refused (#6557).
	if name == TERMINAL_VERDICT and (
		decision.get("terminal") is not True or decision.get("terminal_reason") not in TERMINAL_REASONS
	):
		raise UsageError(
			"verdict 'close' is accepted only after a round cap, the 24-hour rule, an exhausted menu "
			"or repeated refused answers"
		)
	normalised = {
		"verdict": name,
		"reason": _clean_text(verdict.get("reason"), "reason", True),
		"item": decision.get("item"),
		"stop": decision.get("stop"),
		"fingerprint": decision.get("fingerprint"),
		"round": decision.get("next_round"),
	}
	if decision.get("terminal") is True and decision.get("terminal_reason"):
		# A ledger-forced terminal (every round spent): the actions planner
		# parks the item in the needs-human digest instead of closing it (D6).
		normalised["terminal_reason"] = str(decision["terminal_reason"])
	if name in ("retry_budget", "descope", "reissue", "accept_with_followup"):
		normalised["instructions"] = _clean_text(verdict.get("instructions"), "instructions", True)
	# Issue #10772: a project descope names the scope it drops so the actions
	# planner can file a follow-up. Optional and fail open: a missing, empty or
	# non-string value is ignored and never refuses the verdict.
	# Both feed the follow-up issue body, so they are cut on a word boundary
	# rather than by `_clean_text`'s plain slice, which could split a reference.
	if name == "descope":
		normalised["reason"] = _clean_text_word_cut(verdict["reason"])
	if name == "descope" and isinstance(verdict.get("dropped_scope"), str):
		dropped_scope = _clean_dropped_scope(verdict["dropped_scope"])
		if dropped_scope:
			normalised["dropped_scope"] = dropped_scope
	if name == "auto_answer":
		normalised["answer"] = _clean_text(verdict.get("answer"), "answer", True)
	if name == "override_guard":
		paths = verdict.get("paths")
		if not isinstance(paths, list) or not paths:
			raise UsageError("override_guard needs a non-empty 'paths' list")
		if len(paths) > MAX_OVERRIDE_PATHS:
			raise UsageError(f"override_guard allows at most {MAX_OVERRIDE_PATHS} paths")
		cleaned = sorted({_clean_path(path) for path in paths})
		for path in cleaned:
			if PROTECTED_AUTOMATION_OVERRIDE_RE.match(path):
				raise UsageError(f"override_guard never covers the protected automation path {path!r}")
		if repo.lower() == SOURCE_REPO:
			for path in cleaned:
				if any(path == prefix.rstrip("/") or path.startswith(prefix) for prefix in FORBIDDEN_OVERRIDE_PREFIXES):
					raise UsageError(f"override_guard never covers {path!r} in {SOURCE_REPO}")
		if decision.get("stop") == "destructive-blocked":
			for path in cleaned:
				if CANONICAL_SOURCE_RE.match(path):
					raise UsageError(f"override_guard never allows deleting the canonical workflow source {path!r}")
			if not isinstance(rejected, dict) or rejected.get("reason") != "bulk-delete" \
				or type(rejected.get("run_id")) is not int or rejected["run_id"] < 1 \
				or not isinstance(rejected.get("paths"), list) or not rejected["paths"]:
				raise UsageError("override_guard on destructive-blocked needs a verified rejected-deletion snapshot")
			for path in cleaned:
				if path not in rejected["paths"]:
					raise UsageError(f"approved path was not rejected: {path!r}")
			normalised["override"] = "bulk_delete"
		if not isinstance(rejection, dict) or rejection.get("status") != "ok" \
			or rejection.get("guard") != GUARD_FOR_STOP.get(decision.get("stop")) \
			or (decision.get("stop") == "scope-blocked" and rejection.get("reason") != "out-of-scope") \
			or (decision.get("stop") == "destructive-blocked" and rejection.get("reason") not in OVERRIDABLE_DESTRUCTIVE_REASONS) \
			or not isinstance(rejection.get("paths"), list) or not isinstance(rejection.get("run"), str) \
			or not re.fullmatch(r"[0-9]+", rejection["run"]):
			raise UsageError("override paths must equal the guard-rejected paths; missing: [], additional: [] (no bound rejection)")
		try:
			rejected_paths = {_clean_path(path) for path in rejection["paths"]}
		except UsageError as exc:
			raise UsageError("invalid guard-rejected paths") from exc
		if decision.get("stop") == "destructive-blocked" and not set(cleaned) <= rejected_paths:
			raise UsageError(f"override paths must be within guard-rejected paths; additional: {sorted(set(cleaned) - rejected_paths)}")
		if decision.get("stop") != "destructive-blocked" and set(cleaned) != rejected_paths:
			raise UsageError(
				f"override paths must equal the guard-rejected paths; missing: {sorted(rejected_paths - set(cleaned))}, "
				f"additional: {sorted(set(cleaned) - rejected_paths)}"
			)
		if decision.get("stop") == "destructive-blocked":
			if rejected["run_id"] != int(rejection["run"]):
				raise UsageError("rejected-deletion snapshot does not match the guard rejection run")
			normalised["rejected_run"] = rejected["run_id"]
		normalised["rejection_run"] = rejection["run"]
		normalised["paths"] = cleaned
	if name == "wait":
		hold_kind, ref = hold_ref(verdict.get("wait_for"), decision.get("item") if type(decision.get("item")) is int else None)
		# #9484: hold on an operator step only when a trusted operator_step
		# verdict told a person to set that repository variable or secret; a
		# decision without the key fails closed.
		if hold_kind == "placeholder_retired" and ref not in (decision.get("variable_step_placeholders") or []):
			raise UsageError(
				f"wait placeholder_retired needs an operator step that sets a repository variable or secret named {ref}; "
				"pick another verdict"
			)
		# Issue #10881: optional; a verdict without it gives today's output.
		# Read before the met-condition check: a delivers hold closes the item
		# instead of resuming it, so a condition an ordinary hold already met
		# (the item resumed and blocked again) may still carry it once.
		hold_delivers = verdict["wait_for"].get("delivers")
		if hold_delivers is not None and not isinstance(hold_delivers, bool):
			raise UsageError("wait_for delivers must be true or false")
		if hold_delivers is True and hold_kind not in DELIVERS_HOLD_KINDS:
			raise UsageError("delivers is only for pr_on_branch")
		condition = f"{hold_kind}:{ref}"
		# Issue #11231: a workflow_run hold is bounded by its own comment's
		# created_at, so a repeat wait on the same <file>@<branch> waits for a
		# later run; MAX_HOLDS_PER_ITEM still bounds the repeats.
		# Issue #11273: a pr_mergeable hold is exempt for the same reason in
		# another form: the integration PR can conflict again once the default
		# branch moves, so a met condition says nothing about the next cap.
		if hold_kind not in ("workflow_run", "pr_mergeable") and condition in (decision.get("holds_met") or []) and (
			hold_delivers is not True or condition in (decision.get("holds_met_delivers") or [])
		):
			raise UsageError(f"wait condition {hold_kind}:{ref} was already met on this item; pick another verdict")
		if type(decision.get("item")) is int:
			hold_marker(decision["item"], hold_kind, ref)
		normalised["hold_kind"] = hold_kind
		normalised["hold_ref"] = ref
		if hold_delivers is True:
			normalised["hold_delivers"] = True
	if name == "operator_step" and no_code_change_value is True and verdict.get("placeholder") in (None, ""):
		# Issue #11213: the operator step needs no repository file change, so
		# there is no code path to gate and no placeholder; the planner records
		# only the operator handoff and files no fix-up. A person is paged, so
		# operator_instructions are required.
		normalised["placeholder"] = ""
		normalised["operator_instructions"] = _clean_text(
			verdict.get("operator_instructions"), "operator_instructions", True
		)
		normalised["instructions"] = _clean_text(verdict.get("instructions"), "instructions", True)
		normalised["operator_step_kind"] = operator_step_kind("", normalised["operator_instructions"])
		normalised["no_code_change"] = True
	elif name == "operator_step":
		flag = verdict.get("placeholder")
		if not isinstance(flag, str) or not ENV_NAME_RE.match(flag):
			raise UsageError("operator_step needs 'placeholder': an upper-case flag or env var name")
		if not flag.endswith(OPERATOR_PLACEHOLDER_SUFFIX) and not flag.endswith("_ENABLED"):
			raise UsageError(
				f"operator_step 'placeholder' must be a feature flag ending in _ENABLED (default on, an off switch) "
				f"or a placeholder ending in {OPERATOR_PLACEHOLDER_SUFFIX}"
			)
		# Phase 5a (#10658): a step already recorded on this item resumed it with
		# the code off once its fix-up merged; naming it again would loop.
		if flag.endswith(OPERATOR_PLACEHOLDER_SUFFIX) and flag in (decision.get("recorded_operator_step_placeholders") or []):
			raise UsageError(f"operator step {flag} was already recorded on this item; pick another verdict")
		normalised["placeholder"] = flag
		# Only an _UNSET_OPERATOR_STEP placeholder pages a person, so only it needs
		# operator steps; an _ENABLED off switch is finished by the fix-up alone.
		normalised["operator_instructions"] = _clean_text(
			verdict.get("operator_instructions"), "operator_instructions", flag.endswith(OPERATOR_PLACEHOLDER_SUFFIX)
		)
		normalised["instructions"] = _clean_text(verdict.get("instructions"), "instructions", True)
		normalised["operator_step_kind"] = operator_step_kind(flag, normalised["operator_instructions"])
		if no_code_change_value is True:
			normalised["no_code_change"] = True
	if name == CANCELLED_VERDICT:
		normalised["cancel_evidence_claim"] = _cancel_evidence_claim(verdict.get("evidence"))
	if name == BASE_DELIVERED_VERDICT:
		normalised.update(_base_delivered_claim(verdict, base_commits))
	if name in TARGET_REPO_VERDICTS:
		target_repo = verdict.get("target_repo")
		if target_repo is None or target_repo == "":
			target_repo = "consumer"
		if not isinstance(target_repo, str) or target_repo not in TARGET_REPOS:
			raise UsageError("target_repo must be 'consumer' or 'harness'")
		normalised["target_repo"] = target_repo
	# Only the fix-up specification is checked: operator_instructions are
	# written for a person and `answer` is a reply, neither runs in the sandbox.
	if sandbox_check and name in SANDBOX_CHECKED_VERDICTS:
		_check_sandbox_instructions(normalised.get("instructions", ""))
		# #10772 review: a descope's dropped_scope becomes the follow-up issue's
		# specification, so it gets the same check as accept_with_followup's
		# instructions. The field is optional and fail open: a match never
		# refuses an otherwise valid descope (also when
		# UNBLOCK_DESCOPE_FOLLOWUP_ENABLED is off). The description is
		# replaced by a fixed text that keeps only its child issue references,
		# so the follow-up is still filed; only without any reference is the
		# field dropped (the planner then logs dropped_scope_missing).
		if normalised.get("dropped_scope"):
			try:
				_check_sandbox_instructions(normalised["dropped_scope"])
			except UsageError:
				normalised["dropped_scope"] = _dropped_scope_refs_only(normalised["dropped_scope"])
				if not normalised["dropped_scope"]:
					normalised.pop("dropped_scope", None)
	# Issue #10754: a PR item's retry_budget is a review dispatch, so its
	# instructions must not need the review editor to write an excluded path.
	if sandbox_check and name == "retry_budget" and isinstance(pr_head, dict):
		_check_review_editor_paths(normalised.get("instructions", ""), repo)
	return normalised


def _base_delivered_text(value: object) -> str:
	if not isinstance(value, str):
		return ""
	text = " ".join(_strip_comment_delimiters(value).replace("`", "'").split())
	return text[:BASE_DELIVERED_TEXT_MAX]


def _base_delivered_claim(verdict: dict, base_commits: object) -> dict:
	"""Issue #11754: check a `base_delivered` claim against base_commits.json.

	Every missing or partial piece refuses the verdict, so the item keeps
	today's path: ``unknown_pr`` (no such PR among the base commits, or no
	evidence file), ``no_acceptance`` (not a list of 1 to 20 entries),
	``partial`` (an item the model says is missing or partial),
	``unverifiable`` (any other status) and ``no_evidence``.
	"""
	delivered_by = verdict.get("delivered_by")
	pr = delivered_by.get("pr") if isinstance(delivered_by, dict) else None
	commits = base_commits.get("commits") if isinstance(base_commits, dict) and base_commits.get("status") == "ok" else None
	matched = None
	if type(pr) is int and pr > 0 and isinstance(commits, list):
		for commit in commits:
			if isinstance(commit, dict) and type(commit.get("pr")) is int and commit["pr"] == pr:
				matched = commit
				break
	if matched is None:
		raise UsageError("base_delivered:unknown_pr")
	acceptance = verdict.get("acceptance")
	if not isinstance(acceptance, list) or not 1 <= len(acceptance) <= BASE_DELIVERED_MAX_ACCEPTANCE:
		raise UsageError("base_delivered:no_acceptance")
	cleaned = []
	for entry in acceptance:
		if not isinstance(entry, dict):
			raise UsageError("base_delivered:no_acceptance")
		item_text = _base_delivered_text(entry.get("item"))
		if not item_text:
			raise UsageError("base_delivered:no_acceptance")
		status = entry.get("status")
		status = status.strip().lower() if isinstance(status, str) else ""
		if status != "delivered":
			if status in BASE_DELIVERED_PARTIAL_STATUSES:
				raise UsageError("base_delivered:partial")
			raise UsageError("base_delivered:unverifiable")
		evidence = _base_delivered_text(entry.get("evidence"))
		if not evidence:
			raise UsageError("base_delivered:no_evidence")
		cleaned.append({"item": item_text, "status": "delivered", "evidence": evidence})
	title = _base_delivered_text(matched.get("title"))
	sha = matched.get("sha") if isinstance(matched.get("sha"), str) and HEAD_SHA_RE.fullmatch(matched.get("sha") or "") else ""
	return {"delivered_by": {"pr": pr, "title": title, "sha": sha}, "acceptance": cleaned}


_PLAN_REFERENCE_HELPERS: dict = {}


def _load_plan_reference_helpers():
	"""scripts/orchestrate_plan_reference.py next to this file, or None (fail closed).

	Imported by explicit path under a private module name, as
	_load_review_editor_helpers does; unlike it, a failed import refuses every
	plan evidence claim (issue #11082), because the check authorises a close.
	"""
	if "helpers" in _PLAN_REFERENCE_HELPERS:
		return _PLAN_REFERENCE_HELPERS["helpers"]
	helpers = None
	try:
		spec = importlib.util.spec_from_file_location(
			"_unblock_ledger_plan_reference", Path(__file__).resolve().with_name("orchestrate_plan_reference.py")
		)
		if spec is None or spec.loader is None:
			raise ImportError("orchestrate_plan_reference.py")
		module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(module)
		for attr in ("parse_reference_groups", "valid_plan_path", "valid_ref"):
			if not callable(getattr(module, attr, None)):
				raise ImportError(attr)
		if type(getattr(module, "MAX_PLAN_BYTES", None)) is not int:
			raise ImportError("MAX_PLAN_BYTES")
		helpers = module
	except Exception:
		helpers = None
		print("warning: plan reference helpers unavailable; plan evidence is refused", file=sys.stderr)
	_PLAN_REFERENCE_HELPERS["helpers"] = helpers
	return helpers


def _cancel_missing(token: str) -> UsageError:
	return UsageError(f"{CANCEL_EVIDENCE_ERROR_PREFIX}:{token}")


def _cancel_evidence_claim(evidence: object) -> dict:
	"""The structural check of a `cancelled` verdict's `evidence` (issue #11082)."""
	if not isinstance(evidence, dict):
		raise _cancel_missing("no_evidence")
	kind = evidence.get("kind")
	if kind not in CANCEL_EVIDENCE_KINDS:
		raise _cancel_missing("bad_kind")
	if kind == "comment":
		comment_id = evidence.get("comment_id")
		if type(comment_id) is not int or comment_id < 1:
			raise _cancel_missing("bad_comment_id")
		return {"kind": "comment", "comment_id": comment_id}
	helpers = _load_plan_reference_helpers()
	if helpers is None:
		raise _cancel_missing("helper_unavailable")
	path = evidence.get("path")
	if not isinstance(path, str) or not helpers.valid_plan_path(path):
		raise _cancel_missing("bad_path")
	claim: dict = {"kind": "plan", "path": path}
	ref = evidence.get("ref")
	if ref is not None and ref != "":
		if not isinstance(ref, str) or not helpers.valid_ref(ref) or CANCEL_INTEGRATION_REF_RE.match(ref):
			raise _cancel_missing("bad_ref")
		claim["ref"] = ref
	start, end = evidence.get("line_start"), evidence.get("line_end")
	if start is not None or end is not None:
		if end is None:
			end = start
		if type(start) is not int or type(end) is not int or not 1 <= start <= end \
			or end - start >= CANCEL_EVIDENCE_MAX_LINES:
			raise _cancel_missing("bad_lines")
		claim["line_start"] = start
		claim["line_end"] = end
	return claim


def _cancel_trusted_author(record: object, trusted_login: str) -> bool:
	if not isinstance(record, dict):
		return False
	user = record.get("user") if isinstance(record.get("user"), dict) else {}
	login = user.get("login") if isinstance(user.get("login"), str) else ""
	if login and login.lower() == trusted_login.lower():
		return True
	return record.get("author_association") in CANCEL_TRUSTED_ASSOCIATIONS


def cancel_plan_refs(tracking_issue: object, trusted_login: str) -> list[dict]:
	"""The plan `Path:` / `Branch:` pairs of a trusted tracking issue, for the judge context."""
	helpers = _load_plan_reference_helpers()
	if helpers is None or not _cancel_trusted_author(tracking_issue, trusted_login):
		return []
	body = tracking_issue.get("body") if isinstance(tracking_issue.get("body"), str) else ""
	refs = []
	for group in helpers.parse_reference_groups(body)[0]:
		path = group.get("path") or ""
		if not helpers.valid_plan_path(path):
			continue
		branch = group.get("branch") or ""
		if not branch or not helpers.valid_ref(branch) or CANCEL_INTEGRATION_REF_RE.match(branch):
			branch = ""
		refs.append({"path": path, "branch": branch})
	return refs


def cancel_target(claim: object, tracking_issue: object, trusted_login: str, default_branch: str, item_has_tracking: bool) -> dict:
	"""Which plan file and refs the pipeline may read to check a plan claim (issue #11082).

	Allowed: each `Path:` of a trusted tracking issue at its `Branch:` and the
	same path at the default branch. A tracking issue that names no plan
	allows nothing (`no_plan_reference`): phase labels repeat across plans, so
	another project's plan must never cancel this item. The orchestrator
	integration branch (pipeline-written) is never allowed. Returns {status: "fetch", path, ref,
	refs} (refs: the claim's ref, then the default branch for the same path)
	or {status: "missing", reason}.
	"""
	helpers = _load_plan_reference_helpers()
	if helpers is None:
		return {"status": "missing", "reason": "helper_unavailable"}
	if not isinstance(claim, dict) or claim.get("kind") != "plan":
		return {"status": "missing", "reason": "not_plan_evidence"}
	if not item_has_tracking:
		return {"status": "missing", "reason": "no_project"}
	if not isinstance(default_branch, str) or not helpers.valid_ref(default_branch):
		return {"status": "missing", "reason": "default_branch_unknown"}
	if not _cancel_trusted_author(tracking_issue, trusted_login):
		return {"status": "missing", "reason": "tracking_untrusted"}
	path = claim.get("path")
	if not isinstance(path, str) or not helpers.valid_plan_path(path):
		return {"status": "missing", "reason": "bad_path"}
	refs = cancel_plan_refs(tracking_issue, trusted_login)
	if not refs:
		return {"status": "missing", "reason": "no_plan_reference"}
	allowed: list[str] = []
	for entry in refs:
		if entry["path"] != path:
			continue
		if entry["branch"] and entry["branch"] not in allowed:
			allowed.append(entry["branch"])
		if default_branch not in allowed:
			allowed.append(default_branch)
	if not allowed:
		return {"status": "missing", "reason": "path_not_referenced"}
	ref = claim.get("ref") or allowed[0]
	if ref not in allowed or CANCEL_INTEGRATION_REF_RE.match(ref):
		return {"status": "missing", "reason": "ref_not_allowed"}
	ordered = [ref] + ([default_branch] if default_branch != ref and default_branch in allowed else [])
	return {"status": "fetch", "path": path, "ref": ref, "refs": ordered}


def _cancel_word_hits(text: str, prefix: str = ""):
	"""Positions of non-negated cancel words in ``text`` (``prefix`` is the line text before it)."""
	for evaluated, match in enumerate(CANCEL_WORD_RE.finditer(text)):
		if evaluated >= CANCEL_WORD_HITS_MAX:
			return
		head = text[max(0, match.start() - CANCEL_NEGATION_WINDOW) : match.start()]
		if CANCEL_NEGATION_RE.search((prefix[-CANCEL_NEGATION_WINDOW:] + head)[-CANCEL_NEGATION_WINDOW:]):
			continue
		tail_at = CANCEL_EMPHASIS_CLOSE_RE.match(text, match.end()).end()
		if not CANCEL_TAIL_RE.match(text, tail_at):
			continue
		own_clause = CANCEL_CLAUSE_SPLIT_RE.split(re.sub(r"<!--.*?-->", " ", text[tail_at:]), maxsplit=1)[0]
		if CANCEL_HOLD_RE.search(own_clause):
			continue
		if not _cancel_later_clauses_ok(text[tail_at:]):
			continue
		yield match.start()


def _cancel_later_clauses_ok(rest: str) -> bool:
	"""Whether every clause after the first in ``rest`` is blank, a date or a cancel statement."""
	clauses = CANCEL_CLAUSE_SPLIT_RE.split(re.sub(r"<!--.*?-->", " ", rest))
	for clause in clauses[1:]:
		bare = clause.strip(" \t*_~`()[]")
		if not bare or CANCEL_CLAUSE_DATE_RE.fullmatch(bare):
			continue
		# Strictly shorter text, so the recursion ends.
		if not any(_cancel_gap_ok(clause[:pos]) for pos in _cancel_word_hits(clause)):
			return False
	return True


def _phase_label(title: object) -> str:
	if not isinstance(title, str):
		return ""
	for match in CANCEL_REF_RE.finditer(title):
		if match.group("phase"):
			return match.group("phase").lower()
	return ""


def _cancel_own_ref(match, item: int, phase: str) -> bool:
	"""Whether a CANCEL_REF_RE match names this item (`#<item>`) or its phase label."""
	if match.group("num"):
		return match.group("num") == str(item)
	return bool(phase) and match.group("phase").lower() == phase


def _cancel_gap_ok(gap: str) -> bool:
	return len(gap) <= CANCEL_GAP_MAX and CANCEL_GAP_RE.fullmatch(gap) is not None


def _comment_line_cancels(line: str, item: int, phase: str) -> bool:
	"""A comment line naming this item, then (status words only between) a cancel word."""
	ends = [match.end() for match in CANCEL_REF_RE.finditer(line) if _cancel_own_ref(match, item, phase)]
	ends += [match.end() for match in CANCEL_SELF_REF_RE.finditer(line)]
	for end in ends:
		for pos in _cancel_word_hits(line[end:], line[:end]):
			if _cancel_gap_ok(line[end : end + pos]):
				return True
	return False


def _plan_cancel_window(lines: list[str], lo: int, hi: int, item: int, phase: str) -> tuple[int, int] | None:
	"""The first (i, j) with our reference on line i and a cancel word stating it by line j.

	The cancel word follows the reference on its line with only status words
	between (CANCEL_GAP_RE), or opens the first non-blank line after it (past a
	list marker) when line i is a heading, a bare reference, or the next line
	is indented under it. No heading and no other phase or item may come in
	between, so `Phase 5b replaces Phase 4, which is superseded` and
	`## Phase 5b: replace the superseded scorer` do not cancel Phase 5b.
	"""
	def own(match) -> bool:
		return _cancel_own_ref(match, item, phase)

	def indent(text: str) -> int:
		return len(text) - len(text.lstrip())

	for i in range(max(0, lo), min(hi, len(lines))):
		for ref_match in CANCEL_REF_RE.finditer(lines[i]):
			if not own(ref_match):
				continue
			rest = CANCEL_REF_RE.sub(lambda m: " " if own(m) else m.group(0), lines[i][ref_match.end():])
			found = None
			for j in range(i, min(hi, len(lines), i + CANCEL_WINDOW_LINES)):
				line = lines[j]
				gap_from = 0
				if j > i:
					if not line.strip():
						continue
					if CANCEL_HEADING_RE.match(line):
						break
					if not (CANCEL_HEADING_RE.match(lines[i]) or _cancel_gap_ok(rest) or indent(line) > indent(lines[i])):
						break
					list_prefix = CANCEL_LIST_PREFIX_RE.match(line)
					gap_from = list_prefix.end() if list_prefix else 0
				offset = ref_match.end() if j == i else 0
				segment = line[offset:]
				events = [(pos, pos, "cancel") for pos in _cancel_word_hits(segment, line[:offset])]
				events += [(match.start(), match.end(), "own" if own(match) else "other") for match in CANCEL_REF_RE.finditer(segment)]
				blocked = False
				for pos, end, event in sorted(events):
					if event == "other":
						blocked = True
						break
					if event == "own":
						gap_from = max(gap_from, end)
						continue
					if pos >= gap_from and _cancel_gap_ok(segment[gap_from:pos]):
						found = (i, j)
						break
				# Only the first non-blank line after the reference may carry it.
				if found or blocked or j > i:
					break
			if found:
				return found
	return None


def _cancel_excerpt(lines: list[str]) -> str:
	text = " ".join(_strip_comment_delimiters(" ".join(lines)).replace("`", "'").split())
	return text[:CANCEL_EXCERPT_MAX]


def cancel_evidence(
	claim: object,
	item: int,
	title: object,
	comments: object,
	trusted_login: str,
	plan_text: str | None = None,
	path: str | None = None,
	ref: str | None = None,
) -> dict:
	"""Verify a `cancelled` claim against what the pipeline read itself (issue #11082).

	Plan: a window of the trusted plan text (the cited lines first, else the
	first matching window) names this item (`#<item>`) or its phase label
	(from the title) and then a non-negated cancel word. Comment: the cited
	comment on the item is by a User with OWNER, MEMBER or COLLABORATOR
	association who is not the pipeline login, carries no `<!-- ai:` marker,
	and has a non-quoted line naming this item (`#<item>`, its phase label or
	`this issue` / `this phase` ...) followed by a non-negated cancel word.
	Returns {status: "verified", ...} or {status: "missing", reason}.
	"""
	if not isinstance(claim, dict) or claim.get("kind") not in CANCEL_EVIDENCE_KINDS:
		return {"status": "missing", "reason": "no_claim"}
	if claim["kind"] == "comment":
		comment_id = claim.get("comment_id")
		found = None
		for comment in comments if isinstance(comments, list) else []:
			if isinstance(comment, dict) and type(comment.get("id")) is int and comment["id"] == comment_id:
				found = comment
				break
		if found is None:
			return {"status": "missing", "reason": "comment_not_found"}
		user = found.get("user") if isinstance(found.get("user"), dict) else {}
		login = user.get("login") if isinstance(user.get("login"), str) else ""
		if user.get("type") != "User" or not LOGIN_RE.fullmatch(login or "-"):
			return {"status": "missing", "reason": "comment_not_by_user"}
		if login.lower() == trusted_login.lower():
			return {"status": "missing", "reason": "comment_by_pipeline"}
		if found.get("author_association") not in CANCEL_TRUSTED_ASSOCIATIONS:
			return {"status": "missing", "reason": "comment_untrusted"}
		body = found.get("body") if isinstance(found.get("body"), str) else ""
		if "<!-- ai:" in body:
			return {"status": "missing", "reason": "comment_has_marker"}
		# The cancel word must say this item is cancelled: the same non-quoted
		# line names it (`#<item>`, its phase label or `this issue`) with only
		# status words in between, so "the CI run was cancelled" never counts.
		comment_phase = _phase_label(title)
		if not any(
			_comment_line_cancels(line, item, comment_phase)
			for line in body.splitlines()
			if not line.lstrip().startswith(">")
		):
			return {"status": "missing", "reason": "comment_no_cancel_word"}
		html_url = found.get("html_url") if isinstance(found.get("html_url"), str) else ""
		if not re.fullmatch(r"https://github\.com/[A-Za-z0-9._/-]+#issuecomment-[0-9]+", html_url):
			html_url = ""
		return {"status": "verified", "kind": "comment", "comment_id": comment_id, "html_url": html_url, "author": login}
	if not isinstance(plan_text, str) or not isinstance(path, str) or not isinstance(ref, str):
		return {"status": "missing", "reason": "plan_unread"}
	helpers = _load_plan_reference_helpers()
	if helpers is None:
		return {"status": "missing", "reason": "helper_unavailable"}
	if path != claim.get("path") or not helpers.valid_plan_path(path) or not helpers.valid_ref(ref):
		return {"status": "missing", "reason": "plan_mismatch"}
	text = plan_text.encode("utf-8")[: helpers.MAX_PLAN_BYTES].decode("utf-8", "ignore")
	lines = text.splitlines()
	phase = _phase_label(title)
	window = None
	if type(claim.get("line_start")) is int and type(claim.get("line_end")) is int and claim["line_end"] <= len(lines):
		window = _plan_cancel_window(lines, claim["line_start"] - 1, claim["line_end"], item, phase)
	if window is None:
		window = _plan_cancel_window(lines, 0, len(lines), item, phase)
	if window is None:
		return {"status": "missing", "reason": "no_matching_line"}
	start, end = window
	return {
		"status": "verified",
		"kind": "plan",
		"path": path,
		"ref": ref,
		"line_start": start + 1,
		"line_end": end + 1,
		"excerpt": _cancel_excerpt(lines[start : end + 1]),
	}


def marker(item: int, stop: str, fp: str, verdict: str, round_number: int, override: str = "") -> str:
	if verdict not in VERDICTS:
		raise UsageError(f"unknown verdict {verdict!r}")
	if verdict == "wait":
		raise UsageError("a wait records a hold marker (hold-marker), not a round")
	if round_number < 1:
		raise UsageError("round must be at least 1")
	suffix = ""
	if override:
		if override not in OVERRIDES or verdict != "override_guard" or stop != "destructive-blocked":
			raise UsageError(f"override {override!r} is only for an override_guard verdict on destructive-blocked")
		suffix = f" override={override}"
	return f"<!-- ai:unblock:v1 item={item} stop={stop} fingerprint={fp} verdict={verdict} round={round_number}{suffix} -->"


def build_parser() -> argparse.ArgumentParser:
	parser = _Parser(description=__doc__.splitlines()[0])
	sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
	sub.add_parser("labels")
	stop_cmd = sub.add_parser("stop")
	stop_cmd.add_argument("--labels-json", default="[]")
	stop_cmd.add_argument("--project-failed", action="store_true")
	stop_cmd.add_argument("--watchdog-stall", action="store_true")
	fp_cmd = sub.add_parser("fingerprint")
	fp_cmd.add_argument("--stop", required=True)
	fp_cmd.add_argument("--evidence-file", required=True)
	decide_cmd = sub.add_parser("decide")
	decide_cmd.add_argument("--item", required=True)
	decide_cmd.add_argument("--stop", required=True)
	decide_cmd.add_argument("--fingerprint", required=True)
	decide_cmd.add_argument("--comments-file", required=True)
	decide_cmd.add_argument("--project-comments-file")
	decide_cmd.add_argument("--trusted-login", required=True)
	decide_cmd.add_argument("--now", required=True)
	decide_cmd.add_argument("--kind", default="issue")
	decide_cmd.add_argument("--last-activity", default="")
	decide_cmd.add_argument("--rejection-file")
	decide_cmd.add_argument("--security-issue", action="store_true")
	decide_cmd.add_argument("--wait-disabled", action="store_true")
	decide_cmd.add_argument("--pending-invalid-verdicts", type=int, default=0)
	decide_cmd.add_argument("--chain-title", default="", help="title the chain depth is read from (see MAX_CHAIN_DEPTH)")
	decide_cmd.add_argument("--host-terminal", default="", choices=("",) + HOST_TERMINAL_REASONS,
		help="a terminal host fact the judge verified (issue #10383)")
	decide_cmd.add_argument("--cancel-disabled", action="store_true",
		help=f"take `cancelled` off the menu ({CANCEL_ENABLED_ENV}=false, issue #11082)")
	decide_cmd.add_argument("--base-delivered-ready", action="store_true",
		help="offer `base_delivered` (the merge-conflict hand-over gate passed, issue #11754)")
	# Issue #11082: the `cancelled` evidence check, from files the shell read.
	cancel_refs_cmd = sub.add_parser("cancel-plan-refs")
	cancel_refs_cmd.add_argument("--tracking-file", required=True)
	cancel_refs_cmd.add_argument("--trusted-login", required=True)
	cancel_target_cmd = sub.add_parser("cancel-target")
	cancel_target_cmd.add_argument("--verdict-file", required=True)
	cancel_target_cmd.add_argument("--tracking-file", required=True)
	cancel_target_cmd.add_argument("--trusted-login", required=True)
	cancel_target_cmd.add_argument("--default-branch", default="")
	cancel_target_cmd.add_argument("--has-tracking", action="store_true")
	cancel_evidence_cmd = sub.add_parser("cancel-evidence")
	cancel_evidence_cmd.add_argument("--verdict-file", required=True)
	cancel_evidence_cmd.add_argument("--item", required=True)
	cancel_evidence_cmd.add_argument("--title", default="")
	cancel_evidence_cmd.add_argument("--comments-file", required=True)
	cancel_evidence_cmd.add_argument("--trusted-login", required=True)
	cancel_evidence_cmd.add_argument("--plan-file")
	cancel_evidence_cmd.add_argument("--path")
	cancel_evidence_cmd.add_argument("--ref")
	validate_cmd = sub.add_parser("validate")
	validate_cmd.add_argument("--verdict-file", required=True)
	validate_cmd.add_argument("--decision-file", required=True)
	validate_cmd.add_argument("--repo", required=True)
	validate_cmd.add_argument("--rejected-deletions-file")
	validate_cmd.add_argument("--sandbox-check", action="store_true")
	validate_cmd.add_argument("--linked-pr-file", help="the issue's open pull request (issue #10149)")
	validate_cmd.add_argument("--pr-head-file", help="head-cap output for a PR item (issue #10754)")
	validate_cmd.add_argument("--base-commits-file", help="base_commits.json for a base_delivered verdict (issue #11754)")
	rejection_cmd = sub.add_parser("rejection-snapshot")
	rejection_cmd.add_argument("--run-file", required=True)
	rejection_cmd.add_argument("--artifact-file", required=True)
	rejection_cmd.add_argument("--zip-file", required=True)
	rejection_cmd.add_argument("--item", required=True)
	rejection_cmd.add_argument("--repo", required=True)
	rejection_cmd.add_argument("--approved-json")
	validate_cmd.add_argument("--rejection-file")
	rejection_cmd = sub.add_parser("rejection")
	rejection_cmd.add_argument("--item", required=True)
	rejection_cmd.add_argument("--stop", required=True)
	rejection_cmd.add_argument("--comments-file", required=True)
	rejection_cmd.add_argument("--trusted-login", required=True)
	protected_cmd = sub.add_parser("protected-rejection")
	protected_cmd.add_argument("--item", required=True)
	protected_cmd.add_argument("--comments-file", required=True)
	protected_cmd.add_argument("--trusted-login", required=True)
	head_cap_cmd = sub.add_parser("head-cap")
	head_cap_cmd.add_argument("--item", required=True)
	head_cap_cmd.add_argument("--head-sha", required=True)
	head_cap_cmd.add_argument("--comments-file", required=True)
	head_cap_cmd.add_argument("--trusted-login", required=True)
	automation_cmd = sub.add_parser("automation-rejection")
	automation_cmd.add_argument("--item", required=True)
	automation_cmd.add_argument("--comments-file", required=True)
	automation_cmd.add_argument("--trusted-login", required=True)
	marker_cmd = sub.add_parser("marker")
	marker_cmd.add_argument("--item", required=True)
	marker_cmd.add_argument("--stop", required=True)
	marker_cmd.add_argument("--fingerprint", required=True)
	marker_cmd.add_argument("--verdict", required=True)
	marker_cmd.add_argument("--round", required=True, type=int)
	marker_cmd.add_argument("--override", default="")
	hold_cmd = sub.add_parser("hold-marker")
	hold_cmd.add_argument("--item", required=True)
	hold_cmd.add_argument("--kind", required=True)
	hold_cmd.add_argument("--ref", required=True)
	hold_cmd.add_argument("--state", default="")
	hold_cmd.add_argument("--delivers", action="store_true", help="the pull request delivers the item (pr_on_branch only, #10881)")
	branch_check_cmd = sub.add_parser("workflow-run-branch-check")
	branch_check_cmd.add_argument("--workflow", required=True)
	branch_check_cmd.add_argument("--branch", required=True)
	branch_check_cmd.add_argument("--repository", required=True)
	branch_check_cmd.add_argument("--ever-runs-file", required=True)
	branch_check_cmd.add_argument("--recent-runs-file", default="")
	return parser


def run(argv: list[str] | None = None) -> dict:
	args = build_parser().parse_args(argv)
	if args.command == "labels":
		return {"labels": list(BLOCK_LABELS)}
	if args.command == "stop":
		try:
			labels = json.loads(args.labels_json)
		except ValueError as exc:
			raise UsageError(f"--labels-json is not JSON: {exc}") from exc
		return {"stop": stop_for_labels(labels, args.project_failed, args.watchdog_stall)}
	if args.command == "fingerprint":
		evidence = _read_json(args.evidence_file, "--evidence-file")
		return {"stop": args.stop, "fingerprint": fingerprint(args.stop, evidence)}
	if args.command == "rejection":
		if not LOGIN_RE.fullmatch(args.trusted_login):
			raise UsageError("--trusted-login is not a GitHub login")
		return latest_rejection(_read_json(args.comments_file, "--comments-file"), args.trusted_login,
			_check_item(args.item), _check_stop(args.stop))
	if args.command == "protected-rejection":
		if not LOGIN_RE.fullmatch(args.trusted_login):
			raise UsageError("--trusted-login is not a GitHub login")
		return latest_protected_rejection(_read_json(args.comments_file, "--comments-file"), args.trusted_login,
			_check_item(args.item))
	if args.command == "head-cap":
		if not LOGIN_RE.fullmatch(args.trusted_login):
			raise UsageError("--trusted-login is not a GitHub login")
		_check_item(args.item)
		if not HEAD_SHA_RE.fullmatch(args.head_sha or ""):
			raise UsageError("--head-sha must be 40 lower-case hex characters")
		return head_failure_cap(_read_json(args.comments_file, "--comments-file"), args.trusted_login, args.head_sha)
	if args.command == "automation-rejection":
		if not LOGIN_RE.fullmatch(args.trusted_login):
			raise UsageError("--trusted-login is not a GitHub login")
		return latest_automation_rejection(_read_json(args.comments_file, "--comments-file"), args.trusted_login,
			_check_item(args.item))
	if args.command == "decide":
		if not LOGIN_RE.match(args.trusted_login):
			raise UsageError(f"--trusted-login is not a GitHub login: {args.trusted_login!r}")
		item = _check_item(args.item)
		stop = _check_stop(args.stop)
		fp = _check_fingerprint(args.fingerprint)
		item_comments = _read_json(args.comments_file, "--comments-file")
		item_entries = parse_markers(item_comments, args.trusted_login)
		project_entries = None
		if args.project_comments_file:
			project_entries = parse_markers(_read_json(args.project_comments_file, "--project-comments-file"), args.trusted_login)
		last_activity = _parse_time(args.last_activity) if args.last_activity else None
		rejection = _read_json(args.rejection_file, "--rejection-file") if args.rejection_file else None
		reset_at = audit_reset_time(item_comments, args.trusted_login, item)
		return decide(
			item, stop, fp, item_entries, project_entries, _parse_time(args.now), args.kind, last_activity, rejection,
			security_issue=args.security_issue,
			holds=parse_holds(item_comments, args.trusted_login, item),
			wait_enabled=not args.wait_disabled,
			invalid_verdicts_in_row=invalid_verdict_streak(item_comments, args.trusted_login, item, stop, fp, since=reset_at)
			+ max(0, args.pending_invalid_verdicts),
			variable_step_placeholders=variable_step_placeholders_from_comments(item_comments, args.trusted_login, item),
			chain_title=args.chain_title,
			host_terminal=args.host_terminal,
			audit_reset_at=reset_at,
			recorded_operator_step_placeholders=recorded_operator_step_placeholders_from_comments(
				item_comments, args.trusted_login, item
			) if _operator_step_resume_enabled() else [],
			cancel_enabled=not args.cancel_disabled,
			base_delivered_ready=args.base_delivered_ready,
		)
	if args.command in ("cancel-plan-refs", "cancel-target", "cancel-evidence"):
		if not LOGIN_RE.fullmatch(args.trusted_login):
			raise UsageError("--trusted-login is not a GitHub login")
		if args.command == "cancel-plan-refs":
			try:
				tracking_issue = _read_json(args.tracking_file, "--tracking-file")
			except InputError:
				tracking_issue = None
			return {"refs": cancel_plan_refs(tracking_issue, args.trusted_login)}
		cancel_verdict = _read_json(args.verdict_file, "--verdict-file")
		claim = cancel_verdict.get("cancel_evidence_claim") if isinstance(cancel_verdict, dict) else None
		if args.command == "cancel-target":
			try:
				tracking_issue = _read_json(args.tracking_file, "--tracking-file")
			except InputError:
				tracking_issue = None
			return cancel_target(claim, tracking_issue, args.trusted_login, args.default_branch, args.has_tracking)
		plan_text = None
		if args.plan_file:
			try:
				plan_text = Path(args.plan_file).read_bytes()[:1024 * 1024].decode("utf-8", "ignore")
			except OSError as exc:
				raise InputError(f"cannot read --plan-file: {exc}") from exc
		return cancel_evidence(
			claim, _check_item(args.item), args.title, _read_json(args.comments_file, "--comments-file"),
			args.trusted_login, plan_text, args.path, args.ref,
		)
	if args.command == "validate":
		return validate(
			_read_json(args.verdict_file, "--verdict-file"),
			_read_json(args.decision_file, "--decision-file"),
			args.repo,
			_read_json(args.rejection_file, "--rejection-file") if args.rejection_file else None,
			_read_json(args.rejected_deletions_file, "--rejected-deletions-file") if args.rejected_deletions_file else None,
			sandbox_check=args.sandbox_check,
			linked_pr=_read_json(args.linked_pr_file, "--linked-pr-file") if args.linked_pr_file else None,
			pr_head=_read_json(args.pr_head_file, "--pr-head-file") if args.pr_head_file else None,
			base_commits=_read_json(args.base_commits_file, "--base-commits-file") if args.base_commits_file else None,
		)
	if args.command == "rejection-snapshot":
		try:
			approved = json.loads(args.approved_json) if args.approved_json is not None else None
		except ValueError as exc:
			raise UsageError("--approved-json is not JSON") from exc
		return rejection_snapshot(
			_read_json(args.run_file, "--run-file"), _read_json(args.artifact_file, "--artifact-file"),
			args.zip_file, _check_item(args.item), args.repo, approved,
		)
	if args.command == "workflow-run-branch-check":
		if not HOLD_WORKFLOW_FILE_RE.match(args.workflow) or ".." in args.workflow:
			raise UsageError("--workflow must be a bare workflow file name ending in .yml or .yaml")
		if not HOLD_BRANCH_RE.match(args.branch):
			raise UsageError("--branch must be a plain branch name")
		if not BRANCH_CHECK_REPOSITORY_RE.match(args.repository) or ".." in args.repository:
			raise UsageError("--repository must be owner/repo")
		# Every unclear input means keep: an unreadable file is not evidence.
		try:
			ever = _read_json(args.ever_runs_file, "--ever-runs-file")
		except InputError:
			ever = "unreadable"
		recent = None
		if args.recent_runs_file:
			try:
				recent = _read_json(args.recent_runs_file, "--recent-runs-file")
			except InputError:
				recent = "unreadable"
			if recent is None:
				# A JSON `null` file is not the "check 2 has not run" signal.
				recent = "unreadable"
		return workflow_run_branch_check(args.workflow, args.branch, args.repository, ever, recent)
	item = _check_item(args.item)
	if args.command == "hold-marker":
		return {"marker": hold_marker(item, args.kind, args.ref, args.state, args.delivers)}
	return {
		"marker": marker(
			item, _check_stop(args.stop), _check_fingerprint(args.fingerprint), args.verdict, args.round, args.override
		)
	}


def main(argv: list[str] | None = None) -> int:
	try:
		result = run(argv)
	except UsageError as exc:
		print(json.dumps({"error": str(exc)}))
		return 1
	except InputError as exc:
		print(json.dumps({"error": str(exc)}))
		return 2
	print(json.dumps(result))
	return 0


if __name__ == "__main__":
	sys.exit(main())
