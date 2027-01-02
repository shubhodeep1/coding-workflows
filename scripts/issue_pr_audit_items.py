#!/usr/bin/env python3
"""Daily issue/PR audit: hold, record and resume blocked items (#10613).

Run by ``scripts/issue_pr_audit_run.sh act-items`` from the ``collect-logs``
job of ``.github/workflows/workflow-log-analysis.yml`` (step "Hold and resume
audited items"), after ``act-issues`` and before delivery. Phase 4 of
docs/plans/issue-pr-audit-act-and-operator-steps-plan.md.

Usage::

  issue_pr_audit_items.py run --workdir DIR --checkout DIR --host OWNER/REPO
      [--support-dir DIR] [--today-report analysis/issue-pr-audit-<date>.md]
      [--run-url URL]

Input (all in ``--workdir``)
----------------------------
* ``raw.json``: ``pipeline_login`` (the PAT's login).
* ``digest.json``: ``blocked[]`` entries (``repo``, ``number``, ``display``,
  ``redacted``, ``url``, ``is_pr``, ``labels``, trusted ``comments``,
  ``act_scope``, ``actionable``) and ``audit_fix_markers``.
* ``actions.json`` (``scripts/issue_pr_audit.py finalize``) and
  ``report.valid``: today's validated action list. ``actions-private.json``
  (same shape, a later phase) is appended when present.
* ``act-issues.json`` (``scripts/issue_pr_audit_act.py``): the fix issue of
  each ``<report name>|<AUD>``. Missing optional files are logged no-ops.

Marker
------
``<!-- ai:audit-hold:v1 item=<n> fix=<owner>/<repo>#<m> cycle=<k>[ state=done|expired] -->``
as the last line of a comment on the blocked item, parsed with
``unblock_ledger.AUDIT_HOLD_RE`` (one regex for the audit, the unblock scan
and the ledger). Only comments by the pipeline login count. For an operator
step ``fix=operator-step`` and the marker is written with ``state=done`` at
once.

Order
-----
1. **resume**: every blocked entry in the act scope whose newest trusted hold
   has no ``state=``. The fix issue is read once (``repos/<o>/<r>/issues/<m>``).
   Fix in the item's own repository: closed with ``ai:merged`` -> met, closed
   without it -> failed, open -> unmet. Fix in the host for an item of another
   repository (a consumer): met only when closed with ``ai:merged`` and the
   consumer's pin (the first ``uses: <host>/...@<40 hex>`` line of its
   ``.github/workflows/ai-orchestrate-poll.yml``) has a commit date not older
   than the fix's ``closed_at`` (the comparison ``scripts/orchestrate_poll_process.sh``
   makes near ``_HHAR_PIN_DATE_CACHE``); an unreadable pin or date is unmet.
   Any other fix repository is skipped (``fix_out_of_scope``). Met first
   adds, when the item carries none of ``unblock_ledger.BLOCK_LABELS``,
   ``ai:blocked`` (issue) or ``ai:review-blocked`` (pull request; the
   review-blocked judge owns that label and hands over with ``ai:blocked``,
   so the met comment says so), then posts a fixed sentence plus the marker
   with ``state=done``. A failed label POST posts nothing, so the hold stays
   open and the next run retries. Failed posts the marker with
   ``state=expired``. A hold whose fix is the item itself is ended the same
   way without a read (``failed``, reason ``fix_is_item``). Unmet past
   ``ISSUE_PR_AUDIT_HOLD_MAX_DAYS`` is listed in
   ``needs_action`` (``hold_overdue``).
   The digest carries only the item's last 5 comments. When it shows no hold
   marker, the item's full comment list is read (see the budget below) so a
   hold that left that window is still resumed or listed overdue.
2. **apply**: only when ``actions.json`` and ``report.valid`` both exist
   (else ``ISSUE_PR_AUDIT_ACT outcome=skipped reason=no_actions``). Actions in
   report order, for ``actionable`` items only. An item that resume changed
   this run is skipped (``reason=resumed``): the action was chosen before its
   hold ended. A ``fix_issue`` or ``operator_step`` on an item with an open
   hold places nothing (``reason=hold_open``): a new ``state=done`` marker
   would end the hold before its fix merges. A ``fix_issue`` whose fix is not
   filed, out of scope or the item itself, and an ``operator_step`` without a title or
   instructions, are refused before any read. Before a ``fix_issue`` or
   ``operator_step`` the item's full comment list is read, so an open hold or
   an ended one outside the digest window still counts; an unreadable list
   places nothing (``reason=history_unreadable``). An item with
   ``ISSUE_PR_AUDIT_ACT_MAX_CYCLES`` ended holds gets no new hold or operator
   step (``needs_action`` reason ``cycle_cap``). ``fix_issue`` places a hold
   on the fix named by ``cause`` (an ``AUD-###`` through ``act-issues.json``,
   else through the digest's ``audit_fix_markers``; a listed issue URL as
   given; the fix must be in the item's repository or the host, and never the
   item itself: that is refused as ``fix_is_item``).
   ``operator_step`` upserts the tracker entry ``audit-<n>``
   (``scripts/operator_step_issue.py upsert``) and posts the ``state=done``
   marker. ``approval_step`` upserts ``approve-<n>`` with script-written text
   and writes nothing on the item. ``report_only`` with ``product_decision``
   is listed (``decision``).

Every item write that succeeded (a resume posted met or expired, a hold, an
operator step, an approval step) counts toward ``ISSUE_PR_AUDIT_ACT_MAX_UNSTICKS``;
a failed write does not. At the cap the rest is logged ``outcome=skipped reason=cap``.

Output
------
``<workdir>/act-items.json``: ``{"version": 1, "items": [{"item", "repo",
"number", "action", "outcome", "reason"}], "needs_action": [{"repo",
"number", "reason", "url"}]}``. It holds full repository names (also for
redacted ones) and stays in ``RUNNER_TEMP``: never uploaded or committed.

GitHub API budget (CLAUDE.md §14), per run
------------------------------------------
The blocked items, their labels and their last 5 comments come from the
digest (0 calls). Reads:
* History reads: one paginated ``repos/<o>/<r>/issues/<n>/comments?per_page=100``
  listing (at most ``HISTORY_MAX_PAGES`` pages; a longer list counts as
  unreadable) per item, cached for the run: in resume only for an in-scope
  item whose digest window shows no hold marker, at most
  ``RESUME_HISTORY_READ_MAX`` (20) items, rotated by day; in apply only for
  a ``fix_issue`` or ``operator_step`` action (and an ``ai:destructive-blocked``
  ``approval_step`` whose digest window shows no guard comment), at most
  ``HISTORY_READ_MAX`` (40) items in all. All history reads share one budget
  of ``HISTORY_PAGE_BUDGET`` (40) REST pages a run (every page request a
  listing made counts, the one that failed included, and a request the
  transport retried counts once per attempt; the last listing may overshoot
  by its own retries); a listing the budget cannot finish counts as capped. The digest's
  GraphQL window cannot hold the full history, and no other call of this run
  reads the item's comments.
* Fix reads: 1 GET per distinct fix issue, at most ``FIX_READ_MAX`` (20);
  the rest wait a day (``reason=read_cap``).
* Pin reads (host fix on a consumer item): 1 contents GET per consumer and
  1 commit GET per distinct pin, cached for the run.
* Writes: at most ``ISSUE_PR_AUDIT_ACT_MAX_UNSTICKS`` (default 10, 0-50)
  items, each 1 comment POST (single attempt, never retried) plus at most 1
  label POST, or 1 ``operator_step_issue.py upsert`` (its own bounded calls).

Failure handling: every path exits 0 so the daily job keeps its result. A
failed read leaves the hold open (retried the next day); on resume a failed
label POST writes nothing, and a failed comment POST after the label leaves
the label but no marker, so the hold stays open and the next run retries; a
failed upsert writes no marker. All model text (``reason``, step title and instructions)
is cleaned (control characters, ``<!--``, ``-->``, a leading ``/``, backtick
fences) and auto-close keywords become ``Refs`` (CLAUDE.md §19); markers,
labels, keys and approval text come from this script only.

Env (defaults here): ``ISSUE_PR_AUDIT_ACT_ENABLED`` (true; any other value
logs ``reason=disabled`` and makes no API call), ``ISSUE_PR_AUDIT_ACT_MAX_UNSTICKS``
(10, 0-50), ``ISSUE_PR_AUDIT_ACT_MAX_CYCLES`` (2, 1-5; a value above
``unblock_ledger.MAX_AUDIT_REOPENS`` (2) acts as that value, because the unblock
scan and ledger honour only that many ``state=done`` resets),
``ISSUE_PR_AUDIT_HOLD_MAX_DAYS`` (14, 1-365). Out-of-range values use the default.

Log lines (never a title or body; redacted repositories as ``private:<hash>#<n>``):
``ISSUE_PR_AUDIT_HOLD item=<display> fix=<ref|operator-step> outcome=placed|exists|met|failed|unmet|overdue|skipped reason=<token>``,
``ISSUE_PR_AUDIT_ACT op=operator_step|approval_step item=<display> outcome=upserted|failed|skipped reason=<token>``
(``reason=no_owner_question`` (#12895): an operator step on a trusted ``ai:plan-decision``
issue whose body says ``Waiting for you: none.``, or whose step names a ``Q<n>`` the whole
body's ``## Questions`` section does not ask; refused before any read or write),
``ISSUE_PR_AUDIT_ACT outcome=skipped reason=<token>``,
``ISSUE_PR_AUDIT_ACT op=act_items placed= met= failed= unmet= overdue= operator_steps= approvals= capped=``,
``ISSUE_PR_AUDIT_ACT op=history reads= capped= failed= pages=``.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import issue_pr_audit as ipa  # noqa: E402
import issue_pr_audit_act as act  # noqa: E402

_LEDGER_SPEC = importlib.util.spec_from_file_location("unblock_ledger", Path(__file__).with_name("unblock_ledger.py"))
unblock_ledger = importlib.util.module_from_spec(_LEDGER_SPEC)
sys.modules.setdefault("unblock_ledger", unblock_ledger)
_LEDGER_SPEC.loader.exec_module(unblock_ledger)

MAX_UNSTICKS_DEFAULT = 10
MAX_UNSTICKS_HIGH = 50
MAX_CYCLES_DEFAULT = 2
MAX_CYCLES_LOW = 1
MAX_CYCLES_HIGH = 5
HOLD_MAX_DAYS_DEFAULT = 14
HOLD_MAX_DAYS_LOW = 1
HOLD_MAX_DAYS_HIGH = 365
FIX_READ_MAX = 20
# Item comment-history reads (one paginated listing each), see the budget above.
HISTORY_READ_MAX = 40
RESUME_HISTORY_READ_MAX = 20
HISTORY_MAX_PAGES = 10
# REST pages all history reads of one run may use together (#10613 review).
HISTORY_PAGE_BUDGET = 40
UPSERT_TIMEOUT_SECONDS = 120
MERGED_LABEL = "ai:merged"
ISSUE_RESUME_LABEL = "ai:blocked"
PR_RESUME_LABEL = "ai:review-blocked"
OPERATOR_STEP_FIX = "operator-step"
APPROVE_LABELS = ("ai:awaiting-approval", "ai:scope-blocked")
DESTRUCTIVE_LABEL = "ai:destructive-blocked"
DESTRUCTIVE_HEADER = "🚨 **Destructive-commit guard rejected this implementation run.**"
GUARD_REJECTION_PREFIX = "<!-- ai:guard-rejection:v1 "
APPROVAL_FALLBACK = (
	"Read the guard comment on the item, then either clear its gate label and redispatch it to continue, "
	"or close it to reject the change."
)
# #12895: plan-decision issues (scripts/plan_autopilot.py decision_body).
PLAN_DECISION_LABEL = "ai:plan-decision"
PLAN_DECISION_MARKER_LINE_RE = re.compile(r"^<!-- ai:plan-decision:v1 plan=docs/plans/[A-Za-z0-9._-]{1,200}\.md -->$")
# A question ID in the step text or anywhere in the body's `## Questions`
# section (lenient on the body side, so a real question is never missed).
STEP_QUESTION_ID_RE = re.compile(r"\bQ([1-9][0-9]{0,2})\b")
FIX_ISSUE_URL_RE = re.compile(r"^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/issues/([1-9][0-9]{0,8})$")
PIN_USES_RE_TEMPLATE = r"uses:\s*['\"]?{host}/[^@\s'\"]+@([0-9a-f]{{40}})\b"
CONSUMER_POLL_WORKFLOW = ".github/workflows/ai-orchestrate-poll.yml"
OUTPUT_NAME = "act-items.json"
SUMMARY_KEYS = ("placed", "met", "failed", "unmet", "overdue", "operator_steps", "approvals", "capped")


def _utc_now() -> dt.datetime:
	return dt.datetime.now(dt.timezone.utc)


def _read_json_file(path: Path) -> Any:
	try:
		return json.loads(path.read_text(encoding="utf-8"))
	except (OSError, ValueError):
		return None


def _labels_of(entry: dict[str, Any]) -> set[str]:
	names = set()
	for label in entry.get("labels") or []:
		name = label.get("name") if isinstance(label, dict) else label
		if isinstance(name, str):
			names.add(name)
	return names


def _fence(text: str) -> str:
	"""A backtick fence longer than any backtick run in ``text`` (at least three)."""
	longest = max((len(run) for run in re.findall(r"`+", text or "")), default=0)
	return "`" * max(3, longest + 1)


def _fenced(text: str) -> list[str]:
	fence = _fence(text)
	return [fence + "text", text, fence]


def _model_line(text: Any, limit: int) -> str:
	cleaned = act.clean_model_text(act.rewrite_auto_close(text if isinstance(text, str) else ""), multiline=False)
	return cleaned[:limit].rstrip()


def _model_block(text: Any, limit: int) -> str:
	cleaned = act.clean_model_text(act.rewrite_auto_close(text if isinstance(text, str) else ""), multiline=True)
	return cleaned[:limit].rstrip()


def _plan_decision_no_owner_question(entry: dict[str, Any], step_in: dict[str, Any]) -> bool:
	"""True when an operator step on a plan-decision issue asks the owner nothing real (#12895).

	Only a non-PR, non-redacted entry by a trusted author (the digest body is
	empty otherwise) with the ``ai:plan-decision`` label counts. True when the
	body carries the exact no-wait line, or when the body is whole (its last
	line is the decision marker; the digest cuts bodies at ``ipa.BODY_MAX``)
	and the step names a ``Q<n>`` the ``## Questions`` section does not ask.
	"""
	if entry.get("is_pr") or entry.get("redacted") is not False or entry.get("trusted_author") is not True:
		return False
	if PLAN_DECISION_LABEL not in _labels_of(entry):
		return False
	body = entry.get("body") if isinstance(entry.get("body"), str) else ""
	lines = [line.strip() for line in body.replace("\r\n", "\n").split("\n")]
	if ipa.PLAN_DECISION_NO_WAIT_LINE in lines:
		return True
	filled = [line for line in lines if line]
	if not filled or not PLAN_DECISION_MARKER_LINE_RE.match(filled[-1]) or "## Questions" not in lines:
		return False
	section = "\n".join(lines[lines.index("## Questions") + 1:-1])
	asked = {match.group(1) for match in STEP_QUESTION_ID_RE.finditer(section)}
	step_text = " ".join(str(step_in.get(key) or "") for key in ("title", "instructions"))
	named = {match.group(1) for match in STEP_QUESTION_ID_RE.finditer(step_text)}
	return bool(named - asked)


def hold_marker(number: int, fix: str, cycle: int, state: str = "") -> str:
	line = f"<!-- ai:audit-hold:v1 item={number} fix={fix} cycle={cycle}{' state=' + state if state else ''} -->"
	if not unblock_ledger.AUDIT_HOLD_RE.match(line):
		raise ValueError("audit hold marker does not match AUDIT_HOLD_RE")
	return line


def parse_item_holds(entry: dict[str, Any], login: str) -> tuple[dict[str, Any] | None, int]:
	"""``(newest hold, ended)`` from the entry's comments by ``login``.

	Only the last non-empty line of a comment counts; the marker's ``item=``
	must be the entry number. The digest's comments are cut at
	``ipa.COMMENT_MAX`` and carry no ``marker_tail``; the full history read
	(``ItemsRun.item_history``) has full bodies. A ``marker_tail``, when a
	comment carries one, is checked with the body.
	``newest`` is ``{fix, cycle, state, at}`` (``state`` "" while open);
	``ended`` counts the markers that carry ``state=``.
	"""
	number = entry.get("number")
	found: list[tuple[dt.datetime, int, dict[str, Any]]] = []
	floor = dt.datetime.min.replace(tzinfo=dt.timezone.utc)
	for index, comment in enumerate(entry.get("comments") or []):
		if not isinstance(comment, dict) or not login or comment.get("author") != login:
			continue
		body = comment.get("body") if isinstance(comment.get("body"), str) else ""
		tail = comment.get("marker_tail")
		if isinstance(tail, str) and tail.startswith("<!-- ai:") and tail not in body:
			body = body + "\n" + tail
		lines = [line.strip() for line in body.splitlines() if line.strip()]
		match = unblock_ledger.AUDIT_HOLD_RE.match(lines[-1]) if lines else None
		if not match or str(match.group("item")) != str(number):
			continue
		stamp = ipa.parse_time(comment.get("at"))
		found.append((stamp or floor, index, {
			"fix": match.group("fix"),
			"cycle": int(match.group("cycle")),
			"state": match.group("state") or "",
			"at": stamp,
		}))
	found.sort(key=lambda row: (row[0], row[1]))
	ended = sum(1 for _, _, hold in found if hold["state"])
	return (found[-1][2] if found else None), ended


class ItemsRun:
	"""One ``run``: resume, then apply, sharing the write cap and the caches."""

	def __init__(
		self,
		transport: Any,
		*,
		host: str,
		login: str,
		work: Path,
		support_dir: Path,
		max_unsticks: int,
		max_cycles: int,
		hold_max_days: int,
		now: dt.datetime,
		runner: Callable[..., Any],
		log: Callable[[str], None],
	) -> None:
		self.transport = transport
		self.host = host
		self.login = login
		self.work = work
		self.support_dir = support_dir
		self.max_unsticks = max_unsticks
		self.max_cycles = max_cycles
		self.hold_max_days = hold_max_days
		self.now = now
		self.runner = runner
		self.log = log
		self.writes = 0
		self.fix_cache: dict[str, dict[str, Any] | None] = {}
		self.pin_cache: dict[str, str] = {}
		self.date_cache: dict[str, dt.datetime | None] = {}
		self.history_cache: dict[str, list[dict[str, Any]] | None] = {}
		self.history_counts = {"reads": 0, "capped": 0, "failed": 0, "pages": 0}
		# Items whose hold resume ended this run (met or expired posted).
		self.resumed: set[str] = set()
		self.items: list[dict[str, Any]] = []
		self.needs_action: list[dict[str, Any]] = []
		self.counts = {key: 0 for key in SUMMARY_KEYS}

	# --- bookkeeping ---------------------------------------------------------

	def item_key(self, entry: dict[str, Any]) -> str:
		return f"{str(entry.get('repo') or '').lower()}#{entry.get('number')}"

	def capped(self) -> bool:
		return self.writes >= self.max_unsticks

	def record(self, entry: dict[str, Any], action: str, outcome: str, reason: str) -> None:
		self.items.append({
			"item": entry.get("display") or "",
			"repo": entry.get("repo") or "",
			"number": entry.get("number"),
			"action": action,
			"outcome": outcome,
			"reason": reason,
		})

	def need(self, entry: dict[str, Any], reason: str, url: str = "") -> None:
		self.needs_action.append({
			"repo": entry.get("repo") or "",
			"number": entry.get("number"),
			"reason": reason,
			"url": url or entry.get("url") or "",
		})

	def fix_display(self, entry: dict[str, Any], fix: str) -> str:
		"""The fix ref for a log line: a fix outside the host in a redacted repository is hashed."""
		repo, sep, number = fix.partition("#")
		if sep and entry.get("redacted") and repo.lower() != self.host.lower():
			return f"{ipa.repo_display(repo, True)}#{number}"
		return fix

	def hold_log(self, entry: dict[str, Any], fix: str, outcome: str, reason: str) -> None:
		self.log(f"ISSUE_PR_AUDIT_HOLD item={entry.get('display') or '-'} fix={self.fix_display(entry, fix)} outcome={outcome} reason={reason}")

	def post_comment(self, entry: dict[str, Any], body: str) -> bool:
		try:
			self.transport.post(f"repos/{entry['repo']}/issues/{entry['number']}/comments", {"body": body})
			return True
		except ipa.ApiError:
			return False

	# --- reads ---------------------------------------------------------------

	def read_fix(self, fix: str) -> tuple[dict[str, Any] | None, str]:
		"""``(issue, "")`` or ``(None, reason)``; one GET per distinct fix, at most FIX_READ_MAX."""
		if fix in self.fix_cache:
			cached = self.fix_cache[fix]
			return (cached, "") if cached is not None else (None, "read_failed")
		if len(self.fix_cache) >= FIX_READ_MAX:
			return None, "read_cap"
		repo, _, number = fix.partition("#")
		try:
			data = self.transport.rest(f"repos/{repo}/issues/{number}")
		except ipa.ApiError:
			data = None
		self.fix_cache[fix] = data if isinstance(data, dict) else None
		return (self.fix_cache[fix], "") if self.fix_cache[fix] is not None else (None, "read_failed")

	def consumer_pin_date(self, consumer: str) -> dt.datetime | None:
		"""Commit date of the consumer's pinned host commit; None when unreadable (cached)."""
		key = consumer.lower()
		if key not in self.pin_cache:
			sha = ""
			try:
				data = self.transport.rest(f"repos/{consumer}/contents/{CONSUMER_POLL_WORKFLOW}")
				content = data.get("content") if isinstance(data, dict) else None
				if isinstance(content, str):
					text = base64.b64decode(content.encode("ascii"), validate=False).decode("utf-8", errors="replace")
					pattern = re.compile(PIN_USES_RE_TEMPLATE.format(host=re.escape(self.host)), re.IGNORECASE)
					match = pattern.search(text)
					sha = match.group(1) if match else ""
			except (ipa.ApiError, ValueError, UnicodeError):
				sha = ""
			self.pin_cache[key] = sha
		sha = self.pin_cache[key]
		if not sha:
			return None
		if sha not in self.date_cache:
			try:
				data = self.transport.rest(f"repos/{self.host}/commits/{sha}")
				committer = ((data or {}).get("commit") or {}).get("committer") or {} if isinstance(data, dict) else {}
				self.date_cache[sha] = ipa.parse_time(committer.get("date"))
			except ipa.ApiError:
				self.date_cache[sha] = None
		return self.date_cache[sha]

	def item_history(self, entry: dict[str, Any], limit: int) -> list[dict[str, Any]] | None:
		"""The item's full comment list as ``{author, at, body}``; None when unreadable or past ``limit`` reads.

		The digest's last-5 window misses older hold markers (#10613 review), and
		no other call of this run reads an item's comments, so this is one
		paginated listing per item (cached). The digest's comments are added
		when the listing lacks them, so the result is never narrower than the
		digest. A listing longer than HISTORY_MAX_PAGES pages counts as
		unreadable: its newest comments would be missing.
		"""
		key = self.item_key(entry)
		if key in self.history_cache:
			return self.history_cache[key]
		pages = min(HISTORY_MAX_PAGES, HISTORY_PAGE_BUDGET - self.history_counts["pages"])
		if self.history_counts["reads"] >= limit or pages <= 0:
			self.history_counts["capped"] += 1
			return None
		self.history_counts["reads"] += 1
		# paginate makes one transport.rest call per page and stops at a page that
		# raises, so counting the calls charges exactly the pages this listing
		# requested (a failed one included), never more than its allotment. A
		# transport with an attempt counter (GhTransport.counts["rest"]) retries
		# inside one call, so each call is charged its real attempts.
		requested = [0]

		def _counted_rest(endpoint: str) -> Any:
			counts = getattr(self.transport, "counts", None)
			before = counts.get("rest", 0) if isinstance(counts, dict) else 0
			try:
				return self.transport.rest(endpoint)
			finally:
				after = counts.get("rest", 0) if isinstance(counts, dict) else 0
				requested[0] += max(1, after - before)

		try:
			rows, truncated = ipa.paginate(
				SimpleNamespace(rest=_counted_rest),
				f"repos/{entry['repo']}/issues/{entry['number']}/comments?per_page=100", pages,
			)
		except ipa.ApiError:
			rows, truncated = None, False
		self.history_counts["pages"] += requested[0]
		if rows is None or truncated:
			# A listing cut by the shared page budget (not by its own page cap) is capped.
			self.history_counts["capped" if truncated and pages < HISTORY_MAX_PAGES else "failed"] += 1
			self.history_cache[key] = None
			return None
		history = [
			{
				"author": str((row.get("user") or {}).get("login") or "") if isinstance(row.get("user"), dict) else "",
				"at": str(row.get("created_at") or ""),
				"body": row.get("body") if isinstance(row.get("body"), str) else "",
			}
			for row in rows
		]
		seen = {(comment["author"], comment["at"]) for comment in history}
		history += [
			comment for comment in entry.get("comments") or []
			if isinstance(comment, dict) and (comment.get("author"), comment.get("at")) not in seen
		]
		self.history_cache[key] = history
		return history

	# --- resume --------------------------------------------------------------

	def resume(self, blocked: list[dict[str, Any]]) -> None:
		scoped = [
			entry for entry in blocked
			if isinstance(entry, dict) and entry.get("act_scope") and isinstance(entry.get("number"), int)
			and ipa.REPO_RE.match(str(entry.get("repo") or ""))
		]
		# An item whose digest window shows a hold marker shows its newest one
		# (the window holds the newest comments). Only the others need the full
		# history, at most RESUME_HISTORY_READ_MAX a run, rotated by day so
		# every such item is read within a few days.
		hidden = [index for index, entry in enumerate(scoped) if parse_item_holds(entry, self.login)[0] is None]
		start = self.now.toordinal() % len(hidden) if hidden else 0
		history_set = set((hidden[start:] + hidden[:start])[:RESUME_HISTORY_READ_MAX])
		self.history_counts["capped"] += max(0, len(hidden) - RESUME_HISTORY_READ_MAX)
		for index, entry in enumerate(scoped):
			hold, _ = parse_item_holds(entry, self.login)
			if hold is None and index in history_set:
				history = self.item_history(entry, RESUME_HISTORY_READ_MAX)
				if history is not None:
					hold, _ = parse_item_holds(dict(entry, comments=history), self.login)
			if hold is None or hold["state"]:
				continue
			fix = hold["fix"]
			if fix == OPERATOR_STEP_FIX:
				continue
			fix_repo = fix.partition("#")[0]
			own = fix_repo.lower() == str(entry["repo"]).lower()
			upstream = not own and fix_repo.lower() == self.host.lower()
			if not own and not upstream:
				self.hold_log(entry, fix, "skipped", "fix_out_of_scope")
				self.record(entry, "resume", "skipped", "fix_out_of_scope")
				continue
			if self.capped():
				self.counts["capped"] += 1
				self.hold_log(entry, fix, "skipped", "cap")
				self.record(entry, "resume", "skipped", "cap")
				continue
			if fix.lower() == self.item_key(entry):
				# A hold placed on the item itself (before apply refused fix_is_item)
				# could never be met, and the unblock scan skips the item while it is
				# open. End it as expired without reading anything.
				body = (
					"This audit hold named the item itself as its fix, so it could never be met and has ended. "
					"The next daily issue/PR audit looks at this item again.\n\n"
					+ hold_marker(entry["number"], fix, hold["cycle"], "expired") + "\n"
				)
				if not self.post_comment(entry, body):
					self.hold_log(entry, fix, "skipped", "comment_failed")
					self.record(entry, "resume", "skipped", "comment_failed")
					continue
				self.writes += 1
				self.resumed.add(self.item_key(entry))
				self.counts["failed"] += 1
				self.hold_log(entry, fix, "failed", "fix_is_item")
				self.record(entry, "resume", "failed", "fix_is_item")
				continue
			issue, why = self.read_fix(fix)
			if issue is None:
				self.hold_log(entry, fix, "skipped", why)
				self.record(entry, "resume", "skipped", why)
				continue
			closed = issue.get("state") == "closed"
			merged = MERGED_LABEL in _labels_of(issue)
			outcome, reason = "unmet", "open"
			if closed and not merged:
				outcome, reason = "failed", "closed_unmerged"
			elif closed and merged and own:
				outcome, reason = "met", "merged"
			elif closed and merged:
				pin_date = self.consumer_pin_date(str(entry["repo"]))
				closed_at = ipa.parse_time(issue.get("closed_at"))
				if pin_date is None or closed_at is None:
					reason = "pin_unreadable"
				elif pin_date >= closed_at:
					outcome, reason = "met", "merged"
				else:
					reason = "pin_older"
			if outcome == "unmet":
				placed_at = hold.get("at")
				if placed_at is not None and self.now - placed_at > dt.timedelta(days=self.hold_max_days):
					self.counts["overdue"] += 1
					self.need(entry, "hold_overdue")
					self.hold_log(entry, fix, "overdue", "hold_overdue")
					self.record(entry, "resume", "overdue", reason)
				else:
					self.counts["unmet"] += 1
					self.hold_log(entry, fix, "unmet", reason)
					self.record(entry, "resume", "unmet", reason)
				continue
			repo, _, number = fix.partition("#")
			fix_url = f"https://github.com/{repo}/issues/{number}"
			added = ""
			if outcome == "met":
				# The label goes first: once the state=done marker is posted the
				# hold has ended, so a label that failed after it would never be
				# retried and the scan would never list the item. A failed label
				# posts nothing; the hold stays open and the next run retries.
				if not _labels_of(entry) & set(unblock_ledger.BLOCK_LABELS):
					added = PR_RESUME_LABEL if entry.get("is_pr") else ISSUE_RESUME_LABEL
					try:
						self.transport.post(f"repos/{entry['repo']}/issues/{entry['number']}/labels", {"labels": [added]})
					except ipa.ApiError:
						self.hold_log(entry, fix, "skipped", "label_failed")
						self.record(entry, "resume", "skipped", "label_failed")
						continue
				if added == PR_RESUME_LABEL:
					# Plan Phase 4 names ai:review-blocked for a pull request. That
					# label is not in unblock_ledger.BLOCK_LABELS: the review-blocked
					# judge owns it and hands over with ai:blocked, so the text says so.
					lead = (
						f"Fix {fix_url} merged. The review-blocked judge takes this pull request again; "
						"if it hands it over, the unblock judge takes it with a fresh set of rounds "
					)
				else:
					lead = f"Fix {fix_url} merged. The unblock judge takes this item again with a fresh set of rounds "
				body = (
					lead + f"(audit cycle {hold['cycle']} of {self.max_cycles}).\n\n"
					+ hold_marker(entry["number"], fix, hold["cycle"], "done") + "\n"
				)
			else:
				body = (
					f"Fix {fix_url} was closed without merging, so this audit hold ended. "
					"The next daily issue/PR audit looks at this item again.\n\n"
					+ hold_marker(entry["number"], fix, hold["cycle"], "expired") + "\n"
				)
			if not self.post_comment(entry, body):
				if added:
					# The label changed the item; the open hold is retried next run.
					self.writes += 1
				self.hold_log(entry, fix, "skipped", "comment_failed")
				self.record(entry, "resume", "skipped", "comment_failed")
				continue
			self.writes += 1
			self.resumed.add(self.item_key(entry))
			self.counts[outcome] += 1
			self.hold_log(entry, fix, outcome, reason)
			self.record(entry, "resume", outcome, reason)

	# --- apply ---------------------------------------------------------------

	def resolve_fix(self, cause: str, digest: dict[str, Any], act_issues: dict[str, Any], today_name: str) -> str:
		"""``<owner>/<repo>#<m>`` for an action's ``cause``, or "" when it is not filed yet."""
		cause = (cause or "").strip()
		match = FIX_ISSUE_URL_RE.match(cause)
		if match:
			return f"{match.group(1)}#{match.group(2)}"
		if not ipa.ACTION_AUD_RE.match(cause):
			return ""
		issues = act_issues.get("issues") if isinstance(act_issues.get("issues"), dict) else {}
		row = issues.get(f"{today_name}|{cause}") if today_name else None
		if isinstance(row, dict):
			match = FIX_ISSUE_URL_RE.match(str(row.get("url") or ""))
			if match:
				return f"{match.group(1)}#{match.group(2)}"
		try:
			report = (self.work / "report.md").read_text(encoding="utf-8", errors="replace")
		except OSError:
			return ""
		plan = next((plan for plan in act.parse_plans(report) if plan["aud"] == cause), None)
		markers = digest.get("audit_fix_markers") if isinstance(digest.get("audit_fix_markers"), dict) else {}
		marker = markers.get(act.plan_fp(plan)) if plan else None
		if isinstance(marker, dict):
			match = FIX_ISSUE_URL_RE.match(str(marker.get("url") or ""))
			if match:
				return f"{match.group(1)}#{match.group(2)}"
		return ""

	def upsert(self, repo: str, key: str, source: str, steps: list[dict[str, Any]]) -> dict[str, Any] | None:
		steps_file = self.work / f"act-items-steps-{key}.json"
		ipa._write_json(steps_file, steps)
		command = [
			"python3", "-I", "-B", str(self.support_dir / "scripts" / "operator_step_issue.py"), "upsert",
			"--repo", repo, "--key", key, "--source", source, "--steps-file", str(steps_file),
		]
		try:
			proc = self.runner(command, capture_output=True, text=True, timeout=UPSERT_TIMEOUT_SECONDS)
		except (OSError, subprocess.TimeoutExpired):
			return None
		if getattr(proc, "returncode", 1) != 0:
			return None
		lines = [line for line in str(getattr(proc, "stdout", "") or "").splitlines() if line.strip()]
		try:
			result = json.loads(lines[-1]) if lines else {}
		except ValueError:
			result = {}
		return result if isinstance(result, dict) else {}

	def tracker_url(self, repo: str, result: dict[str, Any]) -> str:
		number = result.get("issue")
		return f"https://github.com/{repo}/issues/{number}" if isinstance(number, int) and number > 0 else ""

	def destructive_hint(self, entry: dict[str, Any]) -> str:
		"""The hint line of the newest trusted destructive guard comment, cleaned; "" when not found."""
		rows = []
		for index, comment in enumerate(entry.get("comments") or []):
			if not isinstance(comment, dict) or comment.get("author") != self.login:
				continue
			body = comment.get("body") if isinstance(comment.get("body"), str) else ""
			lines = [line.strip() for line in body.splitlines() if line.strip()]
			if not lines or (lines[0] != DESTRUCTIVE_HEADER and not any(line.startswith(GUARD_REJECTION_PREFIX + f"item={entry.get('number')} guard=destructive ") for line in lines)):
				continue
			rows.append((ipa.parse_time(comment.get("at")) or dt.datetime.min.replace(tzinfo=dt.timezone.utc), index, lines))
		if not rows:
			return ""
		lines = sorted(rows, key=lambda row: (row[0], row[1]))[-1][2]
		fences = [index for index, line in enumerate(lines) if line.startswith("```")]
		after = lines[fences[-1] + 1:] if fences else []
		hint = next((line for line in after if not line.startswith("<!--")), "")
		return _model_line(hint, ipa.ACTION_INSTRUCTIONS_MAX)

	def apply(self, actions: list[Any], digest: dict[str, Any], act_issues: dict[str, Any], today_name: str) -> None:
		by_display = {
			entry["display"]: entry for entry in digest.get("blocked") or []
			if isinstance(entry, dict) and isinstance(entry.get("display"), str) and entry["display"]
		}
		seen: set[str] = set()
		for action in actions:
			if not isinstance(action, dict) or not isinstance(action.get("item"), str):
				continue
			entry = by_display.get(action["item"])
			kind = action.get("kind")
			if entry is None or action["item"] in seen or not isinstance(entry.get("number"), int) \
				or not ipa.REPO_RE.match(str(entry.get("repo") or "")):
				continue
			seen.add(action["item"])
			if self.item_key(entry) in self.resumed:
				# The model chose this action before resume ended the item's hold.
				self.record(entry, str(kind), "skipped", "resumed")
				continue
			hold, ended = parse_item_holds(entry, self.login)
			if self._hold_open_skip(entry, kind, hold):
				continue
			if not entry.get("actionable") or not entry.get("act_scope"):
				self.record(entry, str(kind), "skipped", "not_actionable")
				continue
			if not self._precheck(entry, kind, action, digest, act_issues, today_name):
				continue
			if kind in ("fix_issue", "operator_step"):
				# The open-hold guard, the cycle cap and the next cycle number need
				# every hold on the item, not just the digest's last-5 window.
				if self._cap_skip(entry, kind):
					continue
				history = self.item_history(entry, HISTORY_READ_MAX)
				if history is None:
					self.record(entry, kind, "skipped", "history_unreadable")
					if kind == "fix_issue":
						self.hold_log(entry, "-", "skipped", "history_unreadable")
					else:
						self.log(f"ISSUE_PR_AUDIT_ACT op=operator_step item={entry['display']} outcome=skipped reason=history_unreadable")
					continue
				hold, ended = parse_item_holds(dict(entry, comments=history), self.login)
				if self._hold_open_skip(entry, kind, hold):
					continue
			if kind in ("fix_issue", "operator_step") and ended >= self.max_cycles:
				self.need(entry, "cycle_cap")
				self.record(entry, kind, "skipped", "cycle_cap")
				if kind == "fix_issue":
					self.hold_log(entry, "-", "skipped", "cycle_cap")
				else:
					self.log(f"ISSUE_PR_AUDIT_ACT op=operator_step item={entry['display']} outcome=skipped reason=cycle_cap")
				continue
			if kind == "fix_issue":
				self.apply_fix_issue(entry, action, ended, digest, act_issues, today_name)
			elif kind == "operator_step":
				self.apply_operator_step(entry, action, ended)
			elif kind == "approval_step":
				self.apply_approval_step(entry)
			elif kind == "report_only":
				if action.get("category") == "product_decision":
					self.need(entry, "decision")
					self.record(entry, kind, "listed", "decision")
				else:
					self.record(entry, kind, "skipped", "report_only")

	def _hold_open_skip(self, entry: dict[str, Any], kind: Any, hold: dict[str, Any] | None) -> bool:
		"""True (and logged) when an open hold refuses a ``fix_issue`` or ``operator_step``.

		An operator step posts a ``state=done`` marker, which would end the open
		hold for the unblock scan before its fix merges.
		"""
		if kind not in ("fix_issue", "operator_step") or hold is None or hold["state"]:
			return False
		if kind == "fix_issue":
			self.hold_log(entry, hold["fix"], "exists", "hold_open")
			self.record(entry, kind, "exists", "hold_open")
		else:
			self.log(f"ISSUE_PR_AUDIT_ACT op=operator_step item={entry['display']} outcome=skipped reason=hold_open")
			self.record(entry, kind, "skipped", "hold_open")
		return True

	def _precheck(self, entry: dict[str, Any], kind: Any, action: dict[str, Any], digest: dict[str, Any], act_issues: dict[str, Any], today_name: str) -> bool:
		"""Refuse, before any read, an action that would be refused anyway."""
		if kind == "operator_step":
			step_in = action.get("step") if isinstance(action.get("step"), dict) else {}
			if not _model_line(step_in.get("title"), ipa.ACTION_TITLE_MAX) or not _model_block(step_in.get("instructions"), ipa.ACTION_INSTRUCTIONS_MAX):
				self.log(f"ISSUE_PR_AUDIT_ACT op=operator_step item={entry['display']} outcome=skipped reason=step_invalid")
				self.record(entry, "operator_step", "skipped", "step_invalid")
				return False
			if _plan_decision_no_owner_question(entry, step_in):
				# #12895: the decision needs no owner answer (all auto-decided) or
				# the step names a question the issue does not ask.
				self.log(f"ISSUE_PR_AUDIT_ACT op=operator_step item={entry['display']} outcome=skipped reason=no_owner_question")
				self.record(entry, "operator_step", "skipped", "no_owner_question")
				return False
		elif kind == "fix_issue":
			fix = self.resolve_fix(str(action.get("cause") or ""), digest, act_issues, today_name)
			if not fix:
				self.hold_log(entry, "-", "skipped", "fix_not_filed")
				self.record(entry, "fix_issue", "skipped", "fix_not_filed")
				return False
			if fix.partition("#")[0].lower() not in (str(entry["repo"]).lower(), self.host.lower()):
				self.hold_log(entry, fix, "skipped", "fix_out_of_scope")
				self.record(entry, "fix_issue", "skipped", "fix_out_of_scope")
				return False
			if fix.lower() == f"{entry['repo']}#{entry['number']}".lower():
				# A hold on the item itself could never be met: the item would wait for
				# its own merge while the unblock judge skips it.
				self.hold_log(entry, fix, "skipped", "fix_is_item")
				self.record(entry, "fix_issue", "skipped", "fix_is_item")
				return False
		return True

	def _cap_skip(self, entry: dict[str, Any], kind: str, fix: str = "-") -> bool:
		if not self.capped():
			return False
		self.counts["capped"] += 1
		self.record(entry, kind, "skipped", "cap")
		if kind == "fix_issue":
			self.hold_log(entry, fix, "skipped", "cap")
		else:
			self.log(f"ISSUE_PR_AUDIT_ACT op={kind} item={entry['display']} outcome=skipped reason=cap")
		return True

	def apply_fix_issue(self, entry: dict[str, Any], action: dict[str, Any], ended: int, digest: dict[str, Any], act_issues: dict[str, Any], today_name: str) -> None:
		fix = self.resolve_fix(str(action.get("cause") or ""), digest, act_issues, today_name)
		if not fix:
			self.hold_log(entry, "-", "skipped", "fix_not_filed")
			self.record(entry, "fix_issue", "skipped", "fix_not_filed")
			return
		fix_repo = fix.partition("#")[0].lower()
		if fix_repo not in (str(entry["repo"]).lower(), self.host.lower()):
			self.hold_log(entry, fix, "skipped", "fix_out_of_scope")
			self.record(entry, "fix_issue", "skipped", "fix_out_of_scope")
			return
		if self._cap_skip(entry, "fix_issue", fix):
			return
		repo, _, number = fix.partition("#")
		cycle = ended + 1
		reason = _model_line(action.get("reason"), ipa.ACTION_REASON_MAX) or "(no diagnosis)"
		body = "\n".join(
			[
				f"The daily issue/PR audit holds this item for the fix issue https://github.com/{repo}/issues/{number}. "
				"It resumes on its own when that fix merges: the audit then hands it back to the unblock judge.",
				"",
				"### Audit diagnosis (model-written)",
				"",
			]
			+ _fenced(reason)
			+ ["", hold_marker(entry["number"], fix, cycle)]
		) + "\n"
		if not self.post_comment(entry, body):
			self.counts["failed"] += 1
			self.hold_log(entry, fix, "failed", "comment_failed")
			self.record(entry, "fix_issue", "failed", "comment_failed")
			return
		self.writes += 1
		self.counts["placed"] += 1
		self.hold_log(entry, fix, "placed", "fix_issue")
		self.record(entry, "fix_issue", "placed", "fix_issue")

	def apply_operator_step(self, entry: dict[str, Any], action: dict[str, Any], ended: int) -> None:
		step_in = action.get("step") if isinstance(action.get("step"), dict) else {}
		title = _model_line(step_in.get("title"), ipa.ACTION_TITLE_MAX)
		instructions = _model_block(step_in.get("instructions"), ipa.ACTION_INSTRUCTIONS_MAX)
		placeholder = str(step_in.get("placeholder") or "").strip()
		if placeholder and not ipa.ACTION_PLACEHOLDER_RE.match(placeholder):
			placeholder = ""
		display = entry["display"]
		if not title or not instructions:
			self.log(f"ISSUE_PR_AUDIT_ACT op=operator_step item={display} outcome=skipped reason=step_invalid")
			self.record(entry, "operator_step", "skipped", "step_invalid")
			return
		if self._cap_skip(entry, "operator_step"):
			return
		step: dict[str, Any] = {"title": title, "instructions": instructions}
		if placeholder:
			step["dormant_until"] = placeholder
		number = entry["number"]
		result = self.upsert(entry["repo"], f"audit-{number}", f"Audit of #{number}", [step])
		if result is None:
			self.counts["failed"] += 1
			self.log(f"ISSUE_PR_AUDIT_ACT op=operator_step item={display} outcome=failed reason=upsert_failed")
			self.record(entry, "operator_step", "failed", "upsert_failed")
			return
		self.writes += 1
		tracker = self.tracker_url(entry["repo"], result)
		lines = [
			"The daily issue/PR audit recorded an operator step for this item"
			+ (f" in the operator-step tracker {tracker}." if tracker else " in the operator-step tracker."),
			"",
			"Operator step (model-written):",
			"",
		] + _fenced(title)
		if placeholder:
			lines += ["", f"Continue this item with the code that needs this step switched off behind `{placeholder}`."]
		lines += ["", hold_marker(number, OPERATOR_STEP_FIX, ended + 1, "done")]
		self.counts["operator_steps"] += 1
		self.need(entry, "operator_step", tracker)
		if not self.post_comment(entry, "\n".join(lines) + "\n"):
			self.log(f"ISSUE_PR_AUDIT_ACT op=operator_step item={display} outcome=upserted reason=comment_failed")
			self.record(entry, "operator_step", "upserted", "comment_failed")
			return
		self.hold_log(entry, OPERATOR_STEP_FIX, "placed", "operator_step")
		self.log(f"ISSUE_PR_AUDIT_ACT op=operator_step item={display} outcome=upserted reason=ok")
		self.record(entry, "operator_step", "upserted", "ok")

	def apply_approval_step(self, entry: dict[str, Any]) -> None:
		number = entry["number"]
		labels = _labels_of(entry)
		item_url = entry.get("url") or f"https://github.com/{entry['repo']}/issues/{number}"
		if self._cap_skip(entry, "approval_step"):
			return
		if DESTRUCTIVE_LABEL in labels:
			hint = self.destructive_hint(entry)
			if not hint:
				# The guard comment may be older than the digest's last-5 window.
				history = self.item_history(entry, HISTORY_READ_MAX)
				if history is not None:
					hint = self.destructive_hint(dict(entry, comments=history))
			instructions = hint or APPROVAL_FALLBACK
		elif labels & set(APPROVE_LABELS):
			instructions = f"Review the stop on {item_url}, then comment `/approved` on it after review to continue, or close it to reject it."
		else:
			instructions = APPROVAL_FALLBACK
		step = {"title": f"Review the stop on #{number} and approve or reject it", "instructions": instructions}
		result = self.upsert(entry["repo"], f"approve-{number}", f"Audit of #{number}", [step])
		if result is None:
			self.counts["failed"] += 1
			self.log(f"ISSUE_PR_AUDIT_ACT op=approval_step item={entry['display']} outcome=failed reason=upsert_failed")
			self.record(entry, "approval_step", "failed", "upsert_failed")
			return
		self.writes += 1
		self.counts["approvals"] += 1
		self.need(entry, "approval", self.tracker_url(entry["repo"], result))
		self.log(f"ISSUE_PR_AUDIT_ACT op=approval_step item={entry['display']} outcome=upserted reason=ok")
		self.record(entry, "approval_step", "upserted", "ok")

	def summary(self) -> None:
		self.log("ISSUE_PR_AUDIT_ACT op=act_items " + " ".join(f"{key}={self.counts[key]}" for key in SUMMARY_KEYS))
		self.log("ISSUE_PR_AUDIT_ACT op=history " + " ".join(f"{key}={value}" for key, value in self.history_counts.items()))

	def result(self) -> dict[str, Any]:
		return {"version": 1, "items": self.items, "needs_action": self.needs_action}


def _load_actions(path: Path) -> list[Any] | None:
	data = _read_json_file(path)
	if isinstance(data, dict) and isinstance(data.get("actions"), list):
		return data["actions"]
	return None


def cmd_run(
	args: argparse.Namespace,
	env: dict[str, str] | None = None,
	transport: Any = None,
	log: Callable[[str], None] = print,
	runner: Callable[..., Any] = subprocess.run,
	now: dt.datetime | None = None,
) -> int:
	env = dict(os.environ if env is None else env)
	# Same rule as issue_pr_audit_act.cmd_file_issues: only `true` (unset or
	# empty means the default) acts; any other value makes no API call.
	if (env.get("ISSUE_PR_AUDIT_ACT_ENABLED") or "true").strip().lower() != "true":
		log("ISSUE_PR_AUDIT_ACT outcome=skipped reason=disabled")
		return 0
	work = Path(args.workdir)
	out = work / OUTPUT_NAME
	out.unlink(missing_ok=True)
	digest = _read_json_file(work / "digest.json")
	if not isinstance(digest, dict):
		log("ISSUE_PR_AUDIT_ACT outcome=skipped reason=no_digest")
		return 0
	raw = _read_json_file(work / "raw.json")
	login = raw.get("pipeline_login") if isinstance(raw, dict) and isinstance(raw.get("pipeline_login"), str) else ""
	if not login:
		log("ISSUE_PR_AUDIT_ACT outcome=skipped reason=login_unknown")
		return 0
	host = args.host or ""
	if not ipa.REPO_RE.match(host):
		log("ISSUE_PR_AUDIT_ACT outcome=skipped reason=host_invalid")
		return 0
	run = ItemsRun(
		transport or act.ActTransport(),
		host=host,
		login=login,
		work=work,
		support_dir=Path(args.support_dir) if args.support_dir else Path(__file__).resolve().parent.parent,
		max_unsticks=ipa._env_int(env, "ISSUE_PR_AUDIT_ACT_MAX_UNSTICKS", MAX_UNSTICKS_DEFAULT, 0, MAX_UNSTICKS_HIGH),
		# The unblock scan and ledger honour only MAX_AUDIT_REOPENS state=done
		# resets per item, so a larger cycle cap would promise rounds nobody gives.
		max_cycles=min(
			ipa._env_int(env, "ISSUE_PR_AUDIT_ACT_MAX_CYCLES", MAX_CYCLES_DEFAULT, MAX_CYCLES_LOW, MAX_CYCLES_HIGH),
			unblock_ledger.MAX_AUDIT_REOPENS,
		),
		hold_max_days=ipa._env_int(env, "ISSUE_PR_AUDIT_HOLD_MAX_DAYS", HOLD_MAX_DAYS_DEFAULT, HOLD_MAX_DAYS_LOW, HOLD_MAX_DAYS_HIGH),
		now=now or _utc_now(),
		runner=runner,
		log=log,
	)
	blocked = [entry for entry in digest.get("blocked") or [] if isinstance(entry, dict)]
	try:
		run.resume(blocked)
		actions = _load_actions(work / "actions.json")
		if actions is None or not (work / "report.valid").is_file():
			log("ISSUE_PR_AUDIT_ACT outcome=skipped reason=no_actions")
		else:
			private = _load_actions(work / "actions-private.json")
			if private is None:
				log("ISSUE_PR_AUDIT_ACT op=act_items input=actions-private.json outcome=missing")
			act_issues = _read_json_file(work / "act-issues.json")
			if not isinstance(act_issues, dict):
				log("ISSUE_PR_AUDIT_ACT op=act_items input=act-issues.json outcome=missing")
				act_issues = {}
			today_name = os.path.basename(args.today_report or "")
			run.apply(actions + (private or []), digest, act_issues, today_name)
	except Exception as exc:  # noqa: BLE001 - fail open: the daily job keeps its result
		log(f"ISSUE_PR_AUDIT_ACT outcome=skipped reason=error type={type(exc).__name__}")
		log(f"::warning::Issue/PR audit hold/resume stopped on an unexpected {type(exc).__name__}; nothing more was changed this run.")
	run.summary()
	ipa._write_json(out, run.result())
	return 0


def build_parser() -> argparse.ArgumentParser:
	parser = argparse.ArgumentParser(description="Daily issue/PR audit: hold, record and resume blocked items (#10613).")
	sub = parser.add_subparsers(dest="command", required=True)
	p = sub.add_parser("run")
	p.add_argument("--workdir", default=os.path.join(os.environ.get("RUNNER_TEMP") or "/tmp", "issue-pr-audit"))
	p.add_argument("--checkout", default=".")
	p.add_argument("--host", default=os.environ.get("GITHUB_REPOSITORY", ""))
	# The checkout whose scripts/operator_step_issue.py runs; default: this script's repository.
	p.add_argument("--support-dir", default="")
	p.add_argument("--today-report", default="")
	p.add_argument("--run-url", default="")
	p.set_defaults(func=cmd_run)
	return parser


def main(argv: list[str] | None = None) -> int:
	args = build_parser().parse_args(argv)
	return args.func(args)


if __name__ == "__main__":
	sys.exit(main())
