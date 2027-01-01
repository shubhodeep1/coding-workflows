#!/usr/bin/env python3
"""Daily issue/PR audit: file one ``ai:audit-fix`` issue per fix plan (#10602).

Run by ``scripts/issue_pr_audit_run.sh act-issues`` from the ``collect-logs``
job of ``.github/workflows/workflow-log-analysis.yml`` (step "File issue and
PR audit fix issues"), after the model pass and before delivery. Phase 3 of
docs/plans/issue-pr-audit-act-and-operator-steps-plan.md.

Input
-----
* ``<workdir>/digest.json``: ``audit_fix_markers`` (``{fp: {number, url}}``)
  and ``audit_fix_listing_ok`` from ``scripts/issue_pr_audit.py classify``.
* ``<workdir>/raw.json``: ``pipeline_login`` (the PAT's login).
* ``<checkout>/analysis/issue-pr-audit-*.md`` plus today's finalized
  ``<workdir>/report.md`` under the name ``--today-report``, newest report
  date first (a same-day ``-N`` suffix before the plain name; #11929), plans
  in report order. Reports in the state's
  ``filed_reports`` are skipped. Plans of a report that
  the processing report (``APPLY_ANALYSIS_REPORT_PATH``, default
  ``analysis/recommendation-processing-report.md``) lists, or that an open
  orchestrator project still has in flight (``--in-flight-file``), count as
  tracked: the orchestrator already took that report through the old queue.

Tracking (#12669): a plan is ``tracked`` when its report is processed or in
flight (above), or when its **Existing tracking** field does not start with
the word ``none`` (any case, after any leading list bullet, backticks or
emphasis) and names at least one issue or PR URL whose
item (repository, case-insensitive, and number; ``/issues/N`` and
``/pull/N`` are one item) is not also under its **Evidence**. The first such
URL is recorded as the row's ``url``. A URL that is also evidence never
makes a plan tracked: the item cited as evidence of a cause is not the work
that fixes it.

Output
------
``<workdir>/act-issues.json``:
``{"issues": {"<report name>|<AUD>": {"number", "url", "fp", "outcome"}},
"complete_reports": [<report name>, ...]}``. A report is complete when every
plan in it is ``filed``, ``exists``, ``tracked``, ``delivered`` or
``expired`` (a report with no plans is complete too). A ``delivered`` entry also carries
``"pr": <n>``, the merged pull request that delivered it; its ``number``
stays null (#12595). ``state-update`` adds ``complete_reports`` to the state's
``filed_reports``. The file stays in the workdir; it is never uploaded or
committed.

Issue
-----
Title ``Audit fix: <plan title>`` (cleaned, at most 200 characters). Body:
the first line ``<!-- ai:audit-fix:v1 fp=<12 hex> report=<YYYY-MM-DD>
aud=<AUD-###> -->`` built from script values only, a fixed re-validate
sentence, the run URL, the plan inside a fence under a fixed heading, and up
to 10 ``Refs <url>`` lines for the issue and PR URLs named in **Evidence**.
``fp`` is the 12-hex hash of the normalized plan title, so two plans with the
same normalized title file one issue. Labels: ``ai:audit-fix`` and
``ai:engine-claude``. The model text is untrusted: control characters, HTML
comment delimiters, a leading ``/`` and backtick fences are removed, and
auto-close keywords before an issue reference become ``Refs`` (CLAUDE.md
§19). The JSON payload goes to ``gh api`` on stdin, never as an argument.

GitHub API budget (CLAUDE.md §14), per run
------------------------------------------
* Dedupe markers: 0 calls when the digest copy is there
  (``audit_fix_listing_ok``); otherwise 1 listing of ``ai:audit-fix`` issues
  (``state=all``), at most ``AUDIT_FIX_LIST_MAX_PAGES`` = 10 pages.
* Open backlog (#11929): no extra call; the open count comes from the
  digest's ``audit_fix_issues`` (the open subset of the collect listing) or
  from the same fallback listing.
* Label: 1 GET, plus 1 POST when it is missing; only when a plan is filed.
* Creates: at most ``ISSUE_PR_AUDIT_ACT_MAX_ISSUES`` (default 10, 0-50), one
  attempt each, never retried.
* After the first failed create of a run: 1 re-read of the listing (at most
  10 pages), once.
* Delivered check (#12595, ``fetch_delivered``): input is the evidence
  numbers in this repository (``https://github.com/<host>/issues|pull/<n>``
  under **Evidence**) of plans that would be filed or capped and come from a
  report dated before the run's report. Output maps each number to the
  merged pull requests on its timeline (cross-referenced, connected, or the
  closer). Cost: ``ceil(min(n, DELIVERED_QUERY_MAX_REFS) /
  DELIVERED_QUERY_BATCH)`` aliased GraphQL reads, 2 at most (100 numbers,
  50 aliases a call), when every number resolves; 0 when no candidate plan
  is from an older report or has evidence in this repository. A number that
  does not resolve (NOT_FOUND) fails its whole call, so a failed batch is
  halved until that number is isolated. Every batch is read once before any
  split, so a bad number never keeps a later batch unread; the splits stop at
  ``DELIVERED_QUERY_MAX_READS`` (16) reads a run in all, when no read may start
  ``DELIVERED_QUERY_MAX_SECONDS`` (120) after the first, or at a read that
  fails with an HTTP status (a service failure, not a bad number: GraphQL
  NOT_FOUND comes with HTTP 200). A plan is ``delivered`` when a merged
  pull request of this repository, not a generated chore branch and not the
  evidence item itself, merged after the report's ``window_end`` (start of
  the next UTC day when the marker lacks it) and referenced the item no
  later than its merge (or closed it). Fail open: a failed or malformed
  read files every candidate as before.
* Report age (#12799): an ``expired`` plan makes no delivered-check read, no
  label call and no create.
* Wrapper (``ipa_act_issues``), while the act switch is on: 1 in-flight
  listing (``APPLY_ANALYSIS_IN_FLIGHT_DOCS=true apply_analysis_on_main.sh``:
  the comment pages of each open tracking issue plus 1 orchestrate-runs
  listing), the same listing ``ipa_deliver`` runs for the purge. It is not
  reused across the two steps: the purge needs a listing taken right before
  it.

Failure handling: every path exits 0, so the daily job keeps its result.
Filing fails closed on dedupe uncertainty: when the marker listing, the
processing report read, the in-flight list or the label check fails, or the
marker listing is cut at its page cap (``reason=listing_truncated`` plus a
``::warning::``), nothing is filed and no ``act-issues.json`` is written.

Env: ``ISSUE_PR_AUDIT_ACT_ENABLED`` (default true; false makes no API call),
``ISSUE_PR_AUDIT_ACT_MAX_ISSUES`` (default 10, 0-50, invalid -> 10),
``ISSUE_PR_AUDIT_ACT_MAX_OPEN`` (default 10, 0-100, invalid -> 10, 0 = no
limit; #11929): the run's cap is lowered to ``max(0, limit - open)`` where
``open`` counts the open ``ai:audit-fix`` issues; an unknown count keeps the
``ISSUE_PR_AUDIT_ACT_MAX_ISSUES`` cap alone.
``ISSUE_PR_AUDIT_ACT_MAX_REPORT_AGE_DAYS`` (default 7, 0-365, invalid -> 7,
0 = off; #12799): a plan not yet filed whose report is dated more than that
many days before the run's report (``--today-report``; no check when it is not
a report name) is ``expired`` instead of filed, after ``exists`` and before
``delivered``, ``capped`` and a create. The next audit plans the cause again if
it persists (evidence: #12677, filed 13 days after its report and already
fixed elsewhere).

Log lines (stable prefix ``ISSUE_PR_AUDIT_ACT``, never a title or body):
``ISSUE_PR_AUDIT_ACT outcome=skipped reason=<reason>``,
``ISSUE_PR_AUDIT_ACT op=backlog open=<n|unknown> limit=<n> cap=<n>``,
``ISSUE_PR_AUDIT_ACT op=delivered_check refs=<n> queries=<n> outcome=ok|failed|skipped [reason=no_candidates]``,
``ISSUE_PR_AUDIT_ACT op=file_issue report=<name> aud=<AUD> fp=<fp> outcome=filed|exists|tracked|capped|failed|delivered|expired [pr=<n>]``,
``ISSUE_PR_AUDIT_ACT op=file_issues filed= exists= tracked= capped= failed= delivered= expired=``.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import issue_pr_audit as ipa  # noqa: E402

LABELS = (ipa.AUDIT_FIX_LABEL, "ai:engine-claude")
# Mirrors .github/ai/label_contract.v1.json (tests/test_issue_pr_audit_act.py checks it).
LABEL_COLOR = "0e8a16"
LABEL_DESCRIPTION = "Fix issue filed by the daily issue/PR audit"
MAX_ISSUES_DEFAULT = 10
MAX_ISSUES_HIGH = 50
# #11929: open ai:audit-fix issues at which filing stops (0 = no limit).
MAX_OPEN_DEFAULT = 10
MAX_OPEN_HIGH = 100
# #12799: days after which a not-yet-filed plan of an older report expires
# instead of being filed (0 = off). The next audit plans the cause again from
# fresh evidence if it persists (#12677 was filed 13 days after its report).
MAX_REPORT_AGE_DAYS_DEFAULT = 7
MAX_REPORT_AGE_DAYS_HIGH = 365
TITLE_PREFIX = "Audit fix: "
ISSUE_TITLE_MAX = 200
ISSUE_BODY_MAX = 60_000
REFS_MAX = 10
PROCESSING_REPORT = "analysis/recommendation-processing-report.md"
FIX_PLANS_HEADING_RE = re.compile(r"^## +Fix Plans\s*$")
PLAN_HEADING_RE = re.compile(r"^### +(AUD-[0-9]{3}):[ \t]*(.*?)\s*$")
FIELD_RE = re.compile(r"^(?:[-*][ \t]+)?\*\*([A-Za-z][A-Za-z /-]{0,40}?)(?::\*\*|\*\*:)[ \t]*(.*)$")
GITHUB_ITEM_URL_RE = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/(?:issues|pull)/[0-9]{1,9}(?![0-9])")
# #12669: an **Existing tracking** field starting with this word names no tracker.
# Leading Markdown noise is skipped: parse_plans keeps continuation lines as
# written, so a bulleted (`- none.`), backticked or emphasised `none` counts too.
TRACKING_NONE_RE = re.compile(r"[-*`_\s]*none(?![A-Za-z0-9])", re.IGNORECASE)
RUN_URL_RE = re.compile(r"^https://[A-Za-z0-9.-]+/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/actions/runs/[0-9]{1,20}$")
AUTO_CLOSE_RE = re.compile(
	r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b[ \t]*:?[ \t]*"
	r"((?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?#[0-9]+|https?://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/(?:issues|pull)/[0-9]+)",
	re.IGNORECASE,
)
# #12595: `delivered` is appended last so the older `filed= ... failed=` keys keep their order.
# #12799: `expired` is appended after it for the same reason.
OUTCOMES = ("filed", "exists", "tracked", "capped", "failed", "delivered", "expired")
COMPLETE_OUTCOMES = ("filed", "exists", "tracked", "delivered", "expired")
# #12595: delivered check, at most ceil(100 / 50) = 2 GraphQL reads a run.
DELIVERED_QUERY_BATCH = 50
DELIVERED_QUERY_MAX_REFS = 100
# Read budget including the splits that isolate an unresolvable number (one bad
# number in a 50-number batch costs 1 + 2 * 6 = 13 reads).
DELIVERED_QUERY_MAX_READS = 16
# Wall-clock budget: no read starts this long after the check began, so a hung
# GraphQL endpoint (GhTransport retries a 120 s timeout 3 times) ends the check
# inside the step's 10-minute timeout instead of splitting on.
DELIVERED_QUERY_MAX_SECONDS = 120
REPORT_WINDOW_END_RE = re.compile(r"\bwindow_end=([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z)(?=\s)")
HOST_ITEM_URL_RE = re.compile(r"^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/(?:issues|pull)/([0-9]{1,9})$")
_DELIVERED_PR_FIELDS = "number merged mergedAt headRefName repository { nameWithOwner }"
_DELIVERED_EVENTS = (
	"nodes { __typename"
	f" ... on CrossReferencedEvent {{ createdAt isCrossRepository source {{ __typename ... on PullRequest {{ {_DELIVERED_PR_FIELDS} }} }} }}"
	f" ... on ConnectedEvent {{ createdAt isCrossRepository source {{ __typename ... on PullRequest {{ {_DELIVERED_PR_FIELDS} }} }}"
	f" subject {{ __typename ... on PullRequest {{ {_DELIVERED_PR_FIELDS} }} }} }}"
	f" ... on ClosedEvent {{ createdAt closer {{ __typename ... on PullRequest {{ {_DELIVERED_PR_FIELDS} }} }} }}"
	" }"
)
_DELIVERED_TIMELINE_ARGS = "last: 50, itemTypes: [CROSS_REFERENCED_EVENT, CONNECTED_EVENT, CLOSED_EVENT]"
# IssueOrPullRequest is a union: every field but __typename sits in a type
# fragment, and the Issue timeline is aliased so the two never need to merge
# (same shape as ipa._DETAIL_FIELDS).
_DELIVERED_FIELDS = (
	"__typename"
	f" ... on Issue {{ number issueTimelineItems: timelineItems({_DELIVERED_TIMELINE_ARGS}) {{ {_DELIVERED_EVENTS} }} }}"
	f" ... on PullRequest {{ number timelineItems({_DELIVERED_TIMELINE_ARGS}) {{ {_DELIVERED_EVENTS} }} }}"
)


class ActTransport(ipa.GhTransport):
	"""``GhTransport`` plus a single-attempt POST whose JSON goes on stdin."""

	def post(self, endpoint: str, payload: dict[str, Any]) -> Any:
		# One attempt: a create is never retried (a retry could file twice).
		self.counts["rest"] += 1
		try:
			proc = subprocess.run(
				["gh", "api", "-X", "POST", endpoint, "--input", "-", "-H", "Accept: application/vnd.github+json"],
				input=json.dumps(payload), capture_output=True, text=True, timeout=120,
			)
		except (OSError, subprocess.TimeoutExpired) as exc:
			self.counts["failed"] += 1
			raise ipa.ApiError(f"gh_api_failed status={type(exc).__name__}") from exc
		if proc.returncode != 0:
			self.counts["failed"] += 1
			status = re.search(r"\bHTTP ([0-9]{3})\b", (proc.stderr or proc.stdout or ""))
			raise ipa.ApiError(f"gh_api_failed status={status.group(1) if status else 'unknown'}")
		try:
			return json.loads(proc.stdout) if proc.stdout.strip() else None
		except ValueError as exc:
			self.counts["failed"] += 1
			raise ipa.ApiError("gh_api_failed status=invalid_json") from exc


# --- parsing ---------------------------------------------------------------------


def parse_plans(text: str) -> list[dict[str, Any]]:
	"""Every ``### AUD-###: <title>`` section under ``## Fix Plans``.

	Returns ``[{aud, title, text, fields}]`` in report order; ``fields`` maps
	each lower-cased bold label (``**Root cause:**``, ``- **Evidence:**``,
	...) to its text, continuation lines included. A repeated AUD id keeps
	its first section.
	"""
	lines = (text or "").replace("\r\n", "\n").split("\n")
	start = next((index for index, line in enumerate(lines) if FIX_PLANS_HEADING_RE.match(line)), None)
	if start is None:
		return []
	end = next((index for index in range(start + 1, len(lines)) if lines[index].startswith("## ")), len(lines))
	plans: list[dict[str, Any]] = []
	seen: set[str] = set()
	current: dict[str, Any] | None = None
	field = ""
	for line in lines[start + 1:end]:
		heading = PLAN_HEADING_RE.match(line)
		if heading:
			current = None
			if heading.group(1) in seen:
				continue
			seen.add(heading.group(1))
			current = {"aud": heading.group(1), "title": heading.group(2), "lines": [], "fields": {}}
			plans.append(current)
			field = ""
			continue
		if current is None:
			continue
		current["lines"].append(line)
		match = FIELD_RE.match(line)
		if match:
			field = match.group(1).strip().lower()
			current["fields"][field] = match.group(2)
		elif field:
			current["fields"][field] += "\n" + line
	for plan in plans:
		plan["text"] = "\n".join(plan.pop("lines")).strip()
		plan["fields"] = {key: value.strip() for key, value in plan["fields"].items()}
	return plans


def _item_key(url: str) -> tuple[str, int]:
	"""``(owner/repo lower-cased, number)`` of an issue or PR URL (#12669).

	GitHub numbers issues and pull requests from one sequence, so
	``/issues/N`` and ``/pull/N`` of a repository name the same item.
	"""
	match = re.match(r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/(?:issues|pull)/([0-9]{1,9})", url or "")
	return (match.group(1).lower(), int(match.group(2))) if match else ("", 0)


def plan_tracking_url(plan: dict[str, Any]) -> str:
	"""The issue or PR URL that tracks the plan, or ``""`` (#12669).

	The first URL under **Existing tracking** whose item is not also among
	the plan's **Evidence** URLs: an item cited as evidence of the cause is
	not the work that fixes it. A field that starts with the word ``none``
	(any case, after any leading list bullet, backticks or emphasis) names
	no tracker, whatever URLs follow it.
	"""
	fields = plan.get("fields") or {}
	tracking = (fields.get("existing tracking") or "").strip()
	if not tracking or TRACKING_NONE_RE.match(tracking):
		return ""
	# Every evidence URL, not evidence_refs (that stops at REFS_MAX).
	evidence_keys = {_item_key(url) for url in GITHUB_ITEM_URL_RE.findall(fields.get("evidence") or "")}
	for url in GITHUB_ITEM_URL_RE.findall(tracking):
		if _item_key(url) not in evidence_keys:
			return url
	return ""


def plan_fp(plan: dict[str, Any]) -> str:
	return ipa.title_hash(ipa.normalize_title(plan.get("title") or ""))


# --- text safety -------------------------------------------------------------------


def rewrite_auto_close(text: str) -> str:
	"""``Fixes #12`` / ``closes o/r#3`` / ``resolved <issue URL>`` -> ``Refs <ref>`` (§19/§21)."""
	return AUTO_CLOSE_RE.sub(lambda match: f"Refs {match.group(1)}", text or "")


def clean_model_text(text: str, multiline: bool = True) -> str:
	"""Model text: no control characters (newlines and tabs kept when multiline),
	no HTML comment delimiters, no leading ``/`` on any line, no run of three
	or more backticks (it could close the fence)."""
	value = (text or "").replace("\r\n", "\n")
	if not multiline:
		value = re.sub(r"[\n\t]+", " ", value)
	value = ipa.CONTROL_RE.sub("", value)
	previous = None
	while previous != value:
		previous = value
		value = value.replace("<!--", "").replace("-->", "")
		value = re.sub(r"`{3,}", lambda match: " ".join("`" * len(match.group(0))), value)
	value = "\n".join(re.sub(r"^([ \t]*)(?:/+[ \t]*)+", r"\1", line) for line in value.split("\n"))
	return value.strip()


def evidence_refs(plan: dict[str, Any]) -> list[str]:
	urls = GITHUB_ITEM_URL_RE.findall((plan.get("fields") or {}).get("evidence") or "")
	return list(dict.fromkeys(urls))[:REFS_MAX]


def build_issue(plan: dict[str, Any], report_name: str, fp: str, run_url: str, host: str) -> tuple[str, str]:
	"""``(title, body)`` of the issue for one plan; see the module docstring."""
	match = ipa.REPORT_NAME_RE.match(report_name)
	report_date = match.group(1) if match else "0000-00-00"
	aud = plan["aud"] if ipa.ACTION_AUD_RE.match(plan.get("aud") or "") else "AUD-000"
	title_text = clean_model_text(rewrite_auto_close(plan.get("title") or ""), multiline=False) or aud
	title = (TITLE_PREFIX + title_text)[:ISSUE_TITLE_MAX].rstrip()
	head = [
		f"<!-- ai:audit-fix:v1 fp={fp} report={report_date} aud={aud} -->",
		f"This issue was filed by the daily issue/PR audit from fix plan {aud} of `analysis/{report_name}` in {host}. "
		"It is a recommendation, not an approved spec: the plan below was written by a model, so re-validate every claim "
		"against the current repository before planning or implementing it.",
		"",
	]
	if RUN_URL_RE.match(run_url or ""):
		head += [f"Audit run: {run_url}", ""]
	head += ["### Fix plan (model-written, untrusted)", "", "```text"]
	tail = ["```"]
	refs = evidence_refs(plan)
	if refs:
		tail += [""] + [f"Refs {url}" for url in refs]
	plan_text = clean_model_text(rewrite_auto_close(f"{aud}: {plan.get('title') or ''}\n\n{plan.get('text') or ''}"))
	room = ISSUE_BODY_MAX - len("\n".join(head + tail)) - 2
	if len(plan_text) > room:
		plan_text = plan_text[:max(room - 20, 0)].rstrip() + "\n[truncated]"
	return title, "\n".join(head + [plan_text] + tail) + "\n"


# --- delivered check (#12595) --------------------------------------------------------


def _report_cutoff(text: str, report_name: str) -> str:
	"""The time after which a merged PR counts as later than the report.

	``window_end`` from the report's first-line ``<!-- issue-pr-audit: ... -->``
	marker (written by ``scripts/issue_pr_audit.py``); when it is missing or
	malformed, the start of the day after the report date. Never earlier than
	the start of the report date: a later cutoff only suppresses fewer plans.
	"""
	match = ipa.REPORT_NAME_RE.match(report_name or "")
	try:
		day_start = dt.datetime.strptime(match.group(1), "%Y-%m-%d").replace(tzinfo=dt.timezone.utc) if match else None
	except ValueError:
		day_start = None
	first_line = (text or "").lstrip("\ufeff").split("\n", 1)[0]
	window_end = None
	if first_line.startswith("<!-- issue-pr-audit:"):
		found = REPORT_WINDOW_END_RE.search(first_line)
		window_end = ipa.parse_time(found.group(1)) if found else None
	if window_end is not None:
		return ipa.fmt_time(max(window_end, day_start) if day_start is not None else window_end)
	if day_start is not None:
		return ipa.fmt_time(day_start + dt.timedelta(days=1))
	# No usable date at all: a far-future cutoff, so nothing is suppressed.
	return "9999-12-31T23:59:59Z"


def _host_evidence_numbers(plan: dict[str, Any], host: str) -> list[int]:
	"""The numbers of the plan's evidence URLs that point at ``host`` (case-insensitive)."""
	numbers: list[int] = []
	for url in evidence_refs(plan):
		match = HOST_ITEM_URL_RE.match(url)
		if match and match.group(1).lower() == (host or "").lower():
			number = int(match.group(2))
			if number > 0 and number not in numbers:
				numbers.append(number)
	return numbers


def build_delivered_query(host: str, numbers: list[int]) -> str:
	"""One ``repository`` block with an ``e<n>: issueOrPullRequest`` alias per number."""
	if not ipa.REPO_RE.match(host or ""):
		raise ValueError("invalid host")
	owner, name = host.split("/", 1)
	aliases = "\n".join(f"    e{int(number)}: issueOrPullRequest(number: {int(number)}) {{ {_DELIVERED_FIELDS} }}" for number in numbers)
	return f"query {{\n  repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{\n{aliases}\n  }}\n}}"


def _merged_pr_entry(pr: Any, ref_at: Any, via: str, cross: Any) -> dict[str, Any] | None:
	if not isinstance(pr, dict) or pr.get("__typename") != "PullRequest" or pr.get("merged") is not True:
		return None
	number = pr.get("number")
	if not isinstance(number, int) or isinstance(number, bool):
		return None
	repository = pr.get("repository") if isinstance(pr.get("repository"), dict) else {}
	return {
		"pr": number,
		"merged_at": pr.get("mergedAt") if isinstance(pr.get("mergedAt"), str) else "",
		"ref_at": ref_at if isinstance(ref_at, str) else "",
		"head_ref": pr.get("headRefName") if isinstance(pr.get("headRefName"), str) else "",
		"repo": repository.get("nameWithOwner") if isinstance(repository.get("nameWithOwner"), str) else "",
		"via": via,
		"cross": cross is not False,
	}


def _parse_delivered_node(node: Any) -> list[dict[str, Any]]:
	"""Merged PRs on one item's timeline; a null item has none.

	Through ``gh`` a missing number fails its whole query instead (see
	``fetch_delivered``); the null case covers a payload that reports it as null.
	"""
	if not isinstance(node, dict):
		return []
	timeline = node.get("timelineItems") or node.get("issueTimelineItems") or {}
	if not isinstance(timeline, dict):
		raise TypeError("timeline is not an object")
	found: list[dict[str, Any]] = []
	for event in timeline.get("nodes") or []:
		if not isinstance(event, dict):
			continue
		kind = event.get("__typename")
		candidates: list[tuple[Any, str]] = []
		if kind == "CrossReferencedEvent":
			candidates = [(event.get("source"), "reference")]
		elif kind == "ConnectedEvent":
			candidates = [(event.get("source"), "reference"), (event.get("subject"), "reference")]
		elif kind == "ClosedEvent":
			candidates = [(event.get("closer"), "closer")]
		for pr, via in candidates:
			# A closer has no isCrossRepository; its repository is checked later.
			entry = _merged_pr_entry(pr, event.get("createdAt"), via, False if via == "closer" else event.get("isCrossRepository"))
			if entry is not None:
				found.append(entry)
	return found


def fetch_delivered(transport: Any, host: str, wanted: Any, log: Callable[[str], None] = print) -> dict[int, list[dict[str, Any]]] | None:
	"""``{evidence number: [merged PR entries]}`` for up to ``DELIVERED_QUERY_MAX_REFS`` numbers; None on failure.

	``wanted`` is an iterable of evidence numbers (a dict iterates its keys).
	Numbers past the cap are not queried and their plans file as before. Each
	batch is read once; a failed batch is then halved until every unresolvable
	number is isolated, within ``DELIVERED_QUERY_MAX_READS`` reads and
	``DELIVERED_QUERY_MAX_SECONDS``; a read failing with an HTTP status stops
	all further reads. A number left unanswered has no entries, so its plan
	files as before.
	"""
	numbers = [int(number) for number in dict.fromkeys(wanted)][:DELIVERED_QUERY_MAX_REFS]
	if not numbers:
		log("ISSUE_PR_AUDIT_ACT op=delivered_check refs=0 queries=0 outcome=skipped reason=no_candidates")
		return {}
	found: dict[int, list[dict[str, Any]]] = {}
	queries = 0
	deadline = time.monotonic() + DELIVERED_QUERY_MAX_SECONDS
	transport_failed = False

	def can_read() -> bool:
		if transport_failed or queries >= DELIVERED_QUERY_MAX_READS:
			return False
		return queries == 0 or time.monotonic() <= deadline

	def read(batch: list[int]) -> bool:
		nonlocal queries, transport_failed
		if not can_read():
			return False
		queries += 1
		try:
			payload = transport.graphql(build_delivered_query(host, batch))
		except ipa.ApiError as exc:
			# An unknown number is a GraphQL NOT_FOUND error (HTTP 200, so
			# status=unknown) and gh exits non-zero for the whole query; an HTTP
			# status means the service failed, and no split can help.
			if re.search(r"\bstatus=[0-9]{3}\b", str(exc)):
				transport_failed = True
			return False
		if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
			raise ValueError("payload has no data")
		repository = payload["data"].get("repository")
		if not isinstance(repository, dict):
			raise ValueError("payload has no repository")
		for number in batch:
			found[number] = _parse_delivered_node(repository.get(f"e{number}"))
		return True

	def isolate(batch: list[int]) -> None:
		# Halve a failed batch until each unresolvable number is alone. Both
		# halves failing can mean one bad number in each, so both are split
		# further; the read and time budgets bound a failure that is not a
		# bad number.
		if len(batch) < 2 or not can_read():
			return
		halves = [batch[:len(batch) // 2], batch[len(batch) // 2:]]
		results = [read(half) for half in halves]
		for half, ok in zip(halves, results):
			if not ok:
				isolate(half)

	try:
		batches = [numbers[start:start + DELIVERED_QUERY_BATCH] for start in range(0, len(numbers), DELIVERED_QUERY_BATCH)]
		# Every batch gets its own read before any split spends the budget.
		failed = [batch for batch in batches if not read(batch)]
		for batch in failed:
			isolate(batch)
		if not found:
			raise ipa.ApiError("gh_api_failed status=no_answer")
	except (ipa.ApiError, KeyError, TypeError, ValueError):
		log(f"ISSUE_PR_AUDIT_ACT op=delivered_check refs={len(numbers)} queries={queries} outcome=failed")
		return None
	log(f"ISSUE_PR_AUDIT_ACT op=delivered_check refs={len(numbers)} queries={queries} outcome=ok")
	return found


def _delivering_pr(numbers: list[int], found: dict[int, list[dict[str, Any]]], cutoff: str, host: str) -> int | None:
	"""The first-merged PR that delivered the plan, or None; see the module docstring."""
	cutoff_at = ipa.parse_time(cutoff)
	if cutoff_at is None:
		return None
	best: tuple[dt.datetime, int] | None = None
	for number in numbers:
		for entry in found.get(number) or []:
			merged_at = ipa.parse_time(entry.get("merged_at"))
			if merged_at is None or merged_at <= cutoff_at:
				continue
			if entry.get("pr") == number or (entry.get("repo") or "").lower() != (host or "").lower():
				continue
			if ipa.GENERATED_CHORE_REF_RE.match(entry.get("head_ref") or ""):
				continue
			if entry.get("via") != "closer":
				# A reference added after the merge (a later comment) never counts.
				ref_at = ipa.parse_time(entry.get("ref_at"))
				if entry.get("cross") or ref_at is None or ref_at > merged_at:
					continue
			if best is None or (merged_at, entry["pr"]) < best:
				best = (merged_at, entry["pr"])
	return best[1] if best else None


def _run_date(today_name: str) -> str:
	"""The run's report date from ``--today-report``; the current UTC date when it does not match."""
	match = ipa.REPORT_NAME_RE.match(os.path.basename(today_name or ""))
	return match.group(1) if match else dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")


def _report_date(name: str) -> str:
	match = ipa.REPORT_NAME_RE.match(name or "")
	return match.group(1) if match else ""


def _report_age_cutoff(today_name: str, max_age_days: int) -> str:
	"""The ISO date before which a report's pending plans expire (#12799); ``""`` when the check is off.

	Off when ``max_age_days`` is 0 or less, and when ``today_name`` is not a
	report name: unlike ``_run_date`` there is no current-date fallback, so an
	unknown run date never expires anything.
	"""
	if max_age_days <= 0:
		return ""
	match = ipa.REPORT_NAME_RE.match(os.path.basename(today_name or ""))
	if not match:
		return ""
	try:
		run_day = dt.date.fromisoformat(match.group(1))
	except ValueError:
		return ""
	return (run_day - dt.timedelta(days=max_age_days)).isoformat()


# --- sources and markers -------------------------------------------------------------


def report_sources(workdir: Path, checkout: Path, today_name: str, state: dict[str, Any], processing_report: Path, in_flight: set[str] | None = None) -> list[dict[str, Any]] | None:
	"""``[{name, path, processed}]`` newest first (#11929); None when the processing report is unreadable.

	``in_flight`` holds the report file names an open orchestrator project
	still works on (dispatched through the old promote-cycle queue, not yet in
	the processing report); they count as processed too, so their plans are
	not filed a second time.
	"""
	filed = set(ipa.filed_reports_of(state))
	in_flight_names = {os.path.basename(name) for name in (in_flight or set()) if isinstance(name, str)}
	try:
		listing = processing_report.read_text(encoding="utf-8", errors="replace")
	except FileNotFoundError:
		listing = ""
	except OSError:
		return None
	sources: dict[str, Path] = {}
	for path in sorted((checkout / "analysis").glob(ipa.REPORT_GLOB)):
		if ipa.REPORT_NAME_RE.match(path.name) and not path.is_symlink() and path.is_file():
			sources[path.name] = path
	today_base = os.path.basename(today_name or "")
	today_path = workdir / "report.md"
	if ipa.REPORT_NAME_RE.match(today_base) and today_path.is_file() and not today_path.is_symlink():
		sources[today_base] = today_path
	# #11929: newest first, so plans about current problems are filed before
	# older ones; older reports are still filed on later runs.
	ordered = sorted((name for name in sources if name not in filed), key=ipa._report_sort_key, reverse=True)
	return [{"name": name, "path": sources[name], "processed": name in listing or name in in_flight_names} for name in ordered]


def _markers_from_digest(digest: dict[str, Any]) -> dict[str, dict[str, Any]] | None:
	markers = digest.get("audit_fix_markers")
	if digest.get("audit_fix_listing_ok") is not True or not isinstance(markers, dict):
		return None
	return {fp: value for fp, value in markers.items() if isinstance(fp, str) and re.fullmatch(r"[0-9a-f]{12}", fp) and isinstance(value, dict)}


def open_audit_fix_count(digest: dict[str, Any]) -> int | None:
	"""Open ``ai:audit-fix`` issues from the digest, no API call (#11929); None when unknown.

	``classify`` copies only the open issues of the collect listing into
	``audit_fix_issues``, so closed issues and pull requests are not counted.
	"""
	issues = digest.get("audit_fix_issues")
	if digest.get("audit_fix_listing_ok") is not True or not isinstance(issues, list):
		return None
	return len([entry for entry in issues if isinstance(entry, dict) and isinstance(entry.get("number"), int)])


def _list_audit_fix(transport: Any, host: str, login: str) -> tuple[dict[str, dict[str, Any]], int]:
	"""One ``ai:audit-fix`` listing (state=all, at most ``AUDIT_FIX_LIST_MAX_PAGES`` pages) -> ``(trusted markers, open count)``. Raises ApiError.

	A listing cut at the page cap is a dedupe failure, not a complete marker
	set: older markers would be missing and their plans filed again, so it
	raises and nothing is filed (raise ``AUDIT_FIX_LIST_MAX_PAGES`` if the
	label ever holds more issues than the cap reads).
	"""
	rows, truncated = ipa.paginate(transport, f"repos/{host}/issues?labels={ipa.AUDIT_FIX_LABEL}&state=all&per_page=100", ipa.AUDIT_FIX_LIST_MAX_PAGES)
	if truncated:
		raise ipa.ApiError("gh_api_failed status=listing_truncated")
	entries = ipa.audit_fix_entries(rows, login)
	markers = {entry["fp"]: {"number": entry["number"], "url": entry["url"]} for entry in entries if entry["fp"]}
	return markers, sum(1 for entry in entries if entry.get("state") == "open")


def list_markers(transport: Any, host: str, login: str) -> dict[str, dict[str, Any]]:
	"""One ``ai:audit-fix`` listing -> trusted markers; see ``_list_audit_fix``. Raises ApiError."""
	return _list_audit_fix(transport, host, login)[0]


def load_markers_with_open(digest: dict[str, Any], transport: Any, host: str, login: str) -> tuple[dict[str, dict[str, Any]] | None, int | None]:
	"""``(markers, open count)``: the digest copy, or one listing when that copy is missing or failed.

	``(None, None)`` when the listing fails; a truncated listing raises.
	"""
	markers = _markers_from_digest(digest)
	if markers is not None:
		return markers, open_audit_fix_count(digest)
	try:
		return _list_audit_fix(transport, host, login)
	except ipa.ApiError as exc:
		# A truncated listing is not transient: the caller reports it apart.
		if "status=listing_truncated" in str(exc):
			raise
		return None, None


def load_markers(digest: dict[str, Any], transport: Any, host: str, login: str) -> dict[str, dict[str, Any]] | None:
	"""The digest's trusted markers, or one listing when that copy is missing or failed; None on failure."""
	return load_markers_with_open(digest, transport, host, login)[0]


def ensure_label(transport: Any, host: str) -> bool:
	"""1 GET; on 404 1 POST with the contract's colour and description."""
	try:
		transport.rest(f"repos/{host}/labels/{urllib.parse.quote(ipa.AUDIT_FIX_LABEL, safe='')}")
		return True
	except ipa.ApiError as exc:
		if "status=404" not in str(exc):
			return False
	try:
		transport.post(f"repos/{host}/labels", {"name": ipa.AUDIT_FIX_LABEL, "color": LABEL_COLOR, "description": LABEL_DESCRIPTION})
		return True
	except ipa.ApiError as exc:
		# 422: created concurrently, it exists now.
		return "status=422" in str(exc)


# --- filing ------------------------------------------------------------------------


def file_issues(
	transport: Any,
	sources: list[dict[str, Any]],
	digest: dict[str, Any],
	*,
	host: str,
	login: str,
	run_url: str,
	cap: int,
	log: Callable[[str], None] = print,
	max_open: int = 0,
	today_name: str = "",
	max_report_age_days: int = 0,
) -> dict[str, Any] | None:
	"""Walk the plans newest report first; see the module docstring. None when nothing may be filed.

	``max_open`` (#11929): when above 0 and the open ``ai:audit-fix`` count is
	known, the run files at most ``max(0, max_open - open)`` (and never more
	than ``cap``); 0 keeps ``cap`` alone.

	``today_name`` (#12595): the run's report name; plans from reports dated
	before it go through the delivered check.

	``max_report_age_days`` (#12799): when above 0 and ``today_name`` is a
	report name, a plan not yet filed whose report is dated more than that many
	days before the run date is ``expired``: it is not filed, skips the
	delivered check and the label call, and completes its report. 0 keeps
	today's behaviour.
	"""
	reports: list[tuple[str, list[dict[str, Any]], bool, str]] = []
	for source in sources:
		try:
			text = Path(source["path"]).read_text(encoding="utf-8", errors="replace")
		except OSError:
			continue
		reports.append((source["name"], parse_plans(text), bool(source.get("processed")), _report_cutoff(text, source["name"])))
	pending = [(name, plan) for name, plans, processed, _ in reports if not processed for plan in plans if not plan_tracking_url(plan)]
	delivered: dict[tuple[str, str], int] = {}
	expired: set[tuple[str, str]] = set()
	markers: dict[str, dict[str, Any]] = {}
	open_count = open_audit_fix_count(digest)
	run_cap = cap
	if pending:
		try:
			loaded, open_count = load_markers_with_open(digest, transport, host, login)
		except ipa.ApiError:
			# The label holds more issues than AUDIT_FIX_LIST_MAX_PAGES reads:
			# filing stays off until the cap is raised, so say so loudly.
			log("ISSUE_PR_AUDIT_ACT outcome=skipped reason=listing_truncated")
			log(f"::warning::Issue/PR audit fix-issue filing is off: the ai:audit-fix listing exceeds {ipa.AUDIT_FIX_LIST_MAX_PAGES} pages; raise AUDIT_FIX_LIST_MAX_PAGES in scripts/issue_pr_audit.py.")
			return None
		if loaded is None:
			log("ISSUE_PR_AUDIT_ACT outcome=skipped reason=listing_failed")
			return None
		markers = dict(loaded)
		# #12799: pending plans of reports older than the age limit expire unfiled.
		age_cutoff = _report_age_cutoff(today_name, max_report_age_days)
		if age_cutoff:
			expired = {
				(name, plan["aud"])
				for name, plan in pending
				if plan_fp(plan) not in markers and _report_date(name) and _report_date(name) < age_cutoff
			}
		# #12595: plans of older reports whose evidence a later merged PR names.
		run_date = _run_date(today_name)
		cutoffs = {name: cutoff for name, _, _, cutoff in reports}
		candidates = [
			(name, plan, _host_evidence_numbers(plan, host))
			for name, plan in pending
			if plan_fp(plan) not in markers and (name, plan["aud"]) not in expired and _report_date(name) and _report_date(name) < run_date
		]
		wanted = [number for _, _, numbers in candidates for number in numbers]
		found = fetch_delivered(transport, host, wanted, log=log)
		if found:
			for name, plan, numbers in candidates:
				pr = _delivering_pr(numbers, found, cutoffs.get(name) or "", host)
				if pr is not None:
					delivered[(name, plan["aud"])] = pr
	if max_open > 0 and open_count is not None:
		run_cap = min(cap, max(0, max_open - open_count))
	# Logged before the label check so a label_unavailable skip still shows the numbers.
	log(f"ISSUE_PR_AUDIT_ACT op=backlog open={open_count if open_count is not None else 'unknown'} limit={max_open} cap={run_cap}")
	if pending:
		# A run held to 0 by the backlog makes no label call.
		if run_cap > 0 and any(plan_fp(plan) not in markers and (name, plan["aud"]) not in delivered and (name, plan["aud"]) not in expired for name, plan in pending):
			if not ensure_label(transport, host):
				log("ISSUE_PR_AUDIT_ACT outcome=skipped reason=label_unavailable")
				return None
	counts = {outcome: 0 for outcome in OUTCOMES}
	issues: dict[str, dict[str, Any]] = {}
	complete: list[str] = []
	creates = 0
	reread = False
	for name, plans, processed, _ in reports:
		report_complete = True
		for plan in plans:
			fp = plan_fp(plan)
			entry: dict[str, Any] = {"number": None, "url": "", "fp": fp, "outcome": ""}
			tracking = plan_tracking_url(plan)
			if processed or tracking:
				entry.update(outcome="tracked", url=tracking)
			elif fp in markers:
				entry.update(outcome="exists", number=markers[fp].get("number"), url=markers[fp].get("url") or "")
			elif (name, plan["aud"]) in expired:
				entry["outcome"] = "expired"
			elif (name, plan["aud"]) in delivered:
				entry.update(outcome="delivered", pr=delivered[(name, plan["aud"])])
			elif creates >= run_cap:
				entry["outcome"] = "capped"
			else:
				creates += 1
				title, body = build_issue(plan, name, fp, run_url, host)
				try:
					created = transport.post(f"repos/{host}/issues", {"title": title, "body": body, "labels": list(LABELS)})
					if not isinstance(created, dict) or not isinstance(created.get("number"), int):
						raise ipa.ApiError("gh_api_failed status=invalid_json")
					entry.update(outcome="filed", number=created["number"], url=created.get("html_url") or "")
					markers[fp] = {"number": created["number"], "url": entry["url"]}
				except ipa.ApiError:
					entry["outcome"] = "failed"
					if not reread:
						# One re-read per run: a create that landed despite the error shows up here.
						reread = True
						try:
							markers.update(list_markers(transport, host, login))
						except ipa.ApiError:
							pass
						if fp in markers:
							entry.update(outcome="exists", number=markers[fp].get("number"), url=markers[fp].get("url") or "")
			counts[entry["outcome"]] += 1
			if entry["outcome"] not in COMPLETE_OUTCOMES:
				report_complete = False
			issues[f"{name}|{plan['aud']}"] = entry
			pr_suffix = f" pr={entry['pr']}" if entry["outcome"] == "delivered" else ""
			log(f"ISSUE_PR_AUDIT_ACT op=file_issue report={name} aud={plan['aud']} fp={fp} outcome={entry['outcome']}{pr_suffix}")
		if report_complete:
			complete.append(name)
	log("ISSUE_PR_AUDIT_ACT op=file_issues " + " ".join(f"{outcome}={counts[outcome]}" for outcome in OUTCOMES))
	return {"issues": issues, "complete_reports": complete, "counts": counts}


def _read_json_file(path: Path) -> Any:
	try:
		return json.loads(path.read_text(encoding="utf-8"))
	except (OSError, ValueError):
		return None


def cmd_file_issues(args: argparse.Namespace, env: dict[str, str] | None = None, transport: Any = None, log: Callable[[str], None] = print) -> int:
	env = dict(os.environ if env is None else env)
	# Only `true` (unset or empty means the default `true`) turns filing on;
	# any other value, `disabled` or a typo included, stops it (README row).
	if (env.get("ISSUE_PR_AUDIT_ACT_ENABLED") or "true").strip().lower() != "true":
		log("ISSUE_PR_AUDIT_ACT outcome=skipped reason=disabled")
		return 0
	work = Path(args.workdir)
	out = work / "act-issues.json"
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
	cap = ipa._env_int(env, "ISSUE_PR_AUDIT_ACT_MAX_ISSUES", MAX_ISSUES_DEFAULT, 0, MAX_ISSUES_HIGH)
	max_open = ipa._env_int(env, "ISSUE_PR_AUDIT_ACT_MAX_OPEN", MAX_OPEN_DEFAULT, 0, MAX_OPEN_HIGH)
	max_report_age = ipa._env_int(env, "ISSUE_PR_AUDIT_ACT_MAX_REPORT_AGE_DAYS", MAX_REPORT_AGE_DAYS_DEFAULT, 0, MAX_REPORT_AGE_DAYS_HIGH)
	checkout = Path(args.checkout)
	state = ipa.load_state(checkout / ipa.STATE_PATH)
	# The same processing report the purge reads (APPLY_ANALYSIS_REPORT_PATH).
	processing_report = checkout / (env.get("APPLY_ANALYSIS_REPORT_PATH") or PROCESSING_REPORT)
	in_flight: set[str] | None = None
	if args.in_flight_file:
		# The wrapper removes the file when the in-flight listing failed: fail closed.
		try:
			in_flight = {line.strip() for line in Path(args.in_flight_file).read_text(encoding="utf-8").splitlines() if line.strip()}
		except OSError:
			log("ISSUE_PR_AUDIT_ACT outcome=skipped reason=in_flight_unavailable")
			return 0
	sources = report_sources(work, checkout, args.today_report or "", state, processing_report, in_flight=in_flight)
	if sources is None:
		log("ISSUE_PR_AUDIT_ACT outcome=skipped reason=processing_report_unavailable")
		return 0
	try:
		result = file_issues(transport or ActTransport(), sources, digest, host=host, login=login, run_url=args.run_url or "", cap=cap, log=log, max_open=max_open, today_name=args.today_report or "", max_report_age_days=max_report_age)
	except Exception as exc:  # noqa: BLE001 - fail open: the daily job keeps its result
		log(f"ISSUE_PR_AUDIT_ACT outcome=skipped reason=error type={type(exc).__name__}")
		log(f"::warning::Issue/PR audit fix-issue filing stopped on an unexpected {type(exc).__name__}; nothing more was filed this run.")
		return 0
	if result is not None:
		ipa._write_json(out, {"issues": result["issues"], "complete_reports": result["complete_reports"]})
	return 0


def build_parser() -> argparse.ArgumentParser:
	parser = argparse.ArgumentParser(description="Daily issue/PR audit: file ai:audit-fix issues (#10602).")
	sub = parser.add_subparsers(dest="command", required=True)
	p = sub.add_parser("file-issues")
	p.add_argument("--workdir", default=os.path.join(os.environ.get("RUNNER_TEMP") or "/tmp", "issue-pr-audit"))
	p.add_argument("--checkout", default=".")
	p.add_argument("--host", default=os.environ.get("GITHUB_REPOSITORY", ""))
	p.add_argument("--run-url", default="")
	p.add_argument("--today-report", default="")
	# Report paths open orchestrator projects use (APPLY_ANALYSIS_IN_FLIGHT_DOCS);
	# empty skips the check, a named file that is missing files nothing.
	p.add_argument("--in-flight-file", default="")
	p.set_defaults(func=cmd_file_issues)
	return parser


def main(argv: list[str] | None = None) -> int:
	args = build_parser().parse_args(argv)
	return args.func(args)


if __name__ == "__main__":
	sys.exit(main())
