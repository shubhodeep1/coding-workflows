#!/usr/bin/env python3
"""Merge queue controller, Phase 1: decide and log only (issue #12240).

Refs #12239 (merge queue controller project). Two subcommands:

``decide --snapshot <file> --record <file> --now <epoch> [--record-out <file>]``
	Pure: no network, no subprocess. Prints one compact JSON object per owned
	PR (sorted by PR number) with exactly the keys
	``pr, head, base, decision, reason, waits_on, final_ci, since, attempts``.
	With ``--record-out`` it also writes the next record message (the
	``refs/merge-controller/<base>`` commit message) to that local file.
	Invalid input exits 2 and prints nothing.

``snapshot --repo <o/r> --default-branch <b> --login <l> --prs <file>
--runs <file|-|defer> --context <file> --final-ci-workflow <file.yml|""> --out <file>
[--now <epoch>] [--resume <partial>]``
	Reads the facts the decision table needs and writes the snapshot JSON
	(schema ``merge_controller_snapshot.v1``, with ``owned``: the number of
	PRs ``decide`` will report). Invalid arguments exit 2. With ``--runs
	defer`` and at least one approved PR it writes a partial snapshot and
	exits 3; ``--resume <partial>`` then finishes it without re-reading.

Owned PR: open, not a draft, same-repository head, base is the default
branch, no ``[skip ai]`` in the title, and approved at the current head (the
newest ``ai-review/head-gate`` status is ``success``; when that status is
absent or pending, the newest ``ai-review/judge-merge-pending`` status is
``success`` instead; either way created by the pipeline login). Newest means
the highest ``(created_at, id)``.

Batching contract of ``snapshot`` (CLAUDE.md §14). Audited existing calls:
the open-PR listing (``_mt_list_open_prs``) and the active-run listing
(``_mt_inflight_review_branches`` / ``_MT_LEASE_RUNS_JSON``) are passed in by
``_mt_release`` and never re-read here; when the pass holds no run listing,
``--runs defer`` makes the caller read it once, and only on a tick with an
approved PR. Neither carries head statuses with
their creator, ``mergeable``, the PR's files or the linked issue state, so:

* Input: the PR listing lines, the raw active-run JSON (or ``-``), and a
  context JSON built by the shell from caches it already holds.
* One aliased GraphQL query per 25 pre-filtered candidates (owner and name
  are GraphQL variables; only validated integer PR numbers are interpolated).
* One ``actions/workflows/<wf>/runs?per_page=100`` read, plus one
  ``?head_sha=<sha>&per_page=20`` read only for an approved head missing from
  that page.
* At most ``_MC_CLASSIFY_MAX`` ``ci_cancelled_rerun.py classify-run`` runs and
  at most ``_MC_COMPARE_MAX`` ``compare/<head>...<base>`` reads per tick, and
  only for PRs whose evaluation reaches the row that needs them (no batched
  source lists the files the base changed; ``_pr_base_freshness`` reads the
  same endpoint).
* Output: the snapshot JSON file. Total calls per tick: ceil(N/25) GraphQL +
  1 run page + at most N head reads + at most 10 classify runs + at most 10
  compares.
* Fail-open: every call is made once (never retried per PR). A failed or
  malformed read marks the affected facts unknown (JSON ``null``), so the
  decision becomes ``wait facts_unreadable``; the snapshot still exits 0.

Untrusted data: titles, labels, paths and run titles are only compared as
data, never printed raw, never passed to a shell. Hold label names reach the
reason only when they match a safe character set (``label:redacted``
otherwise).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone

SNAPSHOT_SCHEMA = "merge_controller_snapshot.v1"
RECORD_HEADER = "merge-controller v1"
OUTPUT_KEYS = ("pr", "head", "base", "decision", "reason", "waits_on", "final_ci", "since", "attempts")
DECISIONS = ("wait", "hold", "merge", "sync_base", "dispatch_review", "dispatch_final_ci")
ACTIONS = ("merge", "sync_base", "dispatch_review", "dispatch_final_ci")
FINAL_CI_STATES = ("passed", "running", "passed_unposted", "failed_infra", "failed", "partial_failed",
	"cancelled", "missing", "unknown")
# Same set as INFRA_VERDICTS in scripts/ci_cancelled_rerun.py (not imported so
# `decide` stays pure and standalone).
INFRA_VERDICTS = ("shutdown", "action_resolution", "checkout_fetch", "abandoned", "budget_timeout")
FAILED_CONCLUSIONS = ("failure", "timed_out", "startup_failure")
HEAD_GATE = "ai-review/head-gate"
JUDGE_MERGE_PENDING = "ai-review/judge-merge-pending"
CI_FINAL = "ci/final"
ACTIONS_APP_LOGINS = ("github-actions", "github-actions[bot]")
SKIP_AI_MARKER = "[skip ai]"
PARTIAL_RUN_MARKERS = ("[delta]", "[sync-quick]")
SAFE_LABEL = re.compile(r"[A-Za-z0-9:._/-]{1,50}\Z")
SHA_RE = re.compile(r"[0-9a-f]{40}\Z")
REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
BRANCH_RE = re.compile(r"[A-Za-z0-9._/-]{1,200}\Z")
LOGIN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*(\[bot\])?\Z")
WORKFLOW_RE = re.compile(r"[A-Za-z0-9._-]+\.ya?ml\Z")
REASON_RE = re.compile(r"[A-Za-z0-9:._/=@,-]{1,120}\Z")
RECORD_SINCE_RE = re.compile(
	r"since=([1-9][0-9]{0,9}) ([0-9a-f]{40}) (wait|hold|merge|sync_base|dispatch_review|dispatch_final_ci) "
	r"([A-Za-z0-9:._/=@,-]{1,120}) ([0-9]{1,12})\Z")
RECORD_ATTEMPT_RE = re.compile(
	r"attempt=([1-9][0-9]{0,9}) ([0-9a-f]{40}) (merge|sync_base|dispatch_review|dispatch_final_ci) "
	r"([0-9]{1,2}) ([0-9]{1,20}|-)\Z")
RECORD_MAX_LINES = 200
REVIEW_RUN_PATH = re.compile(r"(review|judge|conflict|resolve)", re.IGNORECASE)
# The live-copy hold's own path rule (scripts/pr_checks_lib.sh, the
# `^(workflow-templates/)?\.claude/` grep in the hold check).
LIVE_COPY_PATH = re.compile(r"(workflow-templates/)?\.claude/")
# At most this many holder numbers are named in a `slot:` reason, so the
# reason and its `stalled:` form always fit REASON_RE.
_MC_SLOT_REASON_MAX = 8
ACTIVE_RUN_STATUSES = ("queued", "in_progress", "requested", "pending", "waiting")
_MC_GRAPHQL_BATCH = 25
_MC_CLASSIFY_MAX = 10
_MC_COMPARE_MAX = 10
_MC_CALL_TIMEOUT = 120


class _InvalidInput(Exception):
	pass


class _UnknownFact(Exception):
	pass


class _NeedFact(Exception):
	"""Raised in snapshot probing when a lazy fact has not been read yet."""

	def __init__(self, name: str) -> None:
		super().__init__(name)
		self.name = name


def _int_setting(name: str, default: int, low: int, high: int | None) -> int:
	raw = os.environ.get(name, "").strip()
	if not re.fullmatch(r"[0-9]{1,6}", raw):
		return default
	value = int(raw)
	if value < low or (high is not None and value > high):
		return default
	return value


def settings() -> dict:
	return {
		"max_attempts": _int_setting("MERGE_CONTROLLER_MAX_ATTEMPTS", 2, 1, 5),
		"stall_hours": _int_setting("MERGE_CONTROLLER_STALL_HOURS", 6, 1, 48),
		"stuck_run_hours": _int_setting("MERGE_CONTROLLER_STUCK_RUN_HOURS", 24, 1, None),
	}


def _norm_login(value: object) -> str:
	text = str(value or "").strip().lower()
	return text[:-5] if text.endswith("[bot]") else text


def _iso_epoch(value: object) -> int | None:
	if not isinstance(value, str):
		return None
	match = re.fullmatch(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(\.[0-9]+)?Z", value)
	if not match:
		return None
	try:
		return int(datetime.strptime(match.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp())
	except ValueError:
		return None


def _status_key(status: dict) -> tuple:
	sid = status.get("id")
	return (str(status.get("created_at") or ""), sid if isinstance(sid, int) else 0, str(sid or ""))


def _newest_status(statuses: list, context: str, creators: tuple | None = None) -> dict | None:
	found = [s for s in statuses if isinstance(s, dict) and s.get("context") == context
		and (creators is None or _norm_login((s.get("creator") or {}).get("login")) in creators)]
	return max(found, key=_status_key) if found else None


def _approved(statuses: list, login: str) -> bool:
	"""True when the current head is approved by the pipeline login."""
	want = _norm_login(login)
	if not want:
		return False
	gate = _newest_status(statuses, HEAD_GATE)
	if gate is not None and str(gate.get("state") or "").lower() != "pending":
		return str(gate.get("state") or "").lower() == "success" and _norm_login((gate.get("creator") or {}).get("login")) == want
	judge = _newest_status(statuses, JUDGE_MERGE_PENDING)
	return judge is not None and str(judge.get("state") or "").lower() == "success" \
		and _norm_login((judge.get("creator") or {}).get("login")) == want


def _candidate(pr: dict, repo: str, default_branch: str) -> bool:
	return (pr.get("state", "open") == "open" and pr.get("draft") is False
		and str(pr.get("head_repo") or "").lower() == repo.lower()
		and pr.get("base") == default_branch and pr.get("title_skip") is False)


def _is_partial(run: dict) -> bool:
	title = str(run.get("display_title") or "")
	return any(marker in title for marker in PARTIAL_RUN_MARKERS)


def _run_key(run: dict) -> tuple:
	rid = run.get("id")
	return (str(run.get("created_at") or ""), rid if isinstance(rid, int) else 0)


def _newest_full_failed_run(runs: list) -> dict | None:
	finished = sorted((r for r in runs if r.get("status") == "completed" and not _is_partial(r)), key=_run_key)
	if finished and finished[-1].get("conclusion") in FAILED_CONCLUSIONS:
		return finished[-1]
	return None


def final_ci_state(pr: dict, now: int, stuck_hours: int, probing: bool = False) -> tuple[str, list]:
	"""(state, waits_on run ids) for the PR head, first match wins."""
	statuses = pr.get("statuses")
	runs = pr.get("final_ci_runs")
	if not isinstance(statuses, list) or not isinstance(runs, list):
		return "unknown", []
	ci_final = _newest_status(statuses, CI_FINAL, ACTIONS_APP_LOGINS)
	if ci_final is not None and str(ci_final.get("state") or "").lower() == "success":
		return "passed", []
	stuck_cutoff = now - stuck_hours * 3600
	live = []
	for run in runs:
		if run.get("status") == "completed":
			live.append(run)
			continue
		created = _iso_epoch(run.get("created_at"))
		if created is not None and created > stuck_cutoff:
			live.append(run)
	running = [r for r in live if r.get("status") != "completed"]
	if running:
		return "running", sorted(r["id"] for r in running if isinstance(r.get("id"), int))
	finished = [r for r in live if r.get("status") == "completed"]
	succeeded = [r for r in finished if r.get("conclusion") == "success"]
	if succeeded and (ci_final is None or str(ci_final.get("state") or "").lower() == "pending"):
		return "passed_unposted", []
	failed_full = _newest_full_failed_run(finished)
	if failed_full is not None:
		if "newest_full_failed_verdict" not in pr:
			if probing:
				raise _NeedFact("newest_full_failed_verdict")
			return "unknown", []
		verdict = pr.get("newest_full_failed_verdict")
		if not isinstance(verdict, str) or verdict in ("", "unverified", "unknown"):
			return "unknown", []
		run_ids = [failed_full["id"]] if isinstance(failed_full.get("id"), int) else []
		return ("failed_infra" if verdict in INFRA_VERDICTS else "failed"), run_ids
	if any(_is_partial(r) and r.get("conclusion") in FAILED_CONCLUSIONS for r in finished) \
			and not any(not _is_partial(r) and r.get("conclusion") in FAILED_CONCLUSIONS for r in finished):
		return "partial_failed", []
	if runs:
		return "cancelled", []
	return "missing", []


def _need(pr: dict, name: str, probing: bool):
	if name not in pr:
		if probing:
			raise _NeedFact(name)
		raise _UnknownFact(name)
	value = pr[name]
	if value is None:
		raise _UnknownFact(name)
	return value


def _shares(own: object, other: object) -> bool:
	if own == "*" or other == "*":
		return True
	return bool(set(own or []) & set(other or []))


def _label_reason(name: str) -> str:
	return "label:" + (name if SAFE_LABEL.match(name) else "redacted")


def _live_copy_held(pr: dict, ctx: dict) -> bool | str | None:
	"""True held, False clear, None unknown, "unverified" for a PR that
	changes a hold-rule path with no verdict cached this tick (the lease tick
	did not evaluate it, e.g. on an idle pass)."""
	live = ctx.get("live_copy")
	if not isinstance(live, dict):
		return None
	if live.get("enabled") is False or live.get("repo_applies") is False:
		return False
	cache = live.get("cache") if isinstance(live.get("cache"), dict) else {}
	outcome = cache.get(f"{pr['pr']}:{pr['head']}")
	if isinstance(outcome, str) and outcome:
		if outcome == "held":
			return True
		if outcome == "unknown":
			return None
		return False
	files = pr.get("files")
	if isinstance(files, list) and not any(LIVE_COPY_PATH.match(str(path)) for path in files):
		return False
	if isinstance(files, list):
		# Assumption (fail closed, named): the full hold check needs a pulls read
		# and a git fetch the controller does not make, so an unevaluated
		# template PR is a named hold instead of a facts_unreadable stall.
		return "unverified"
	return None


def _slot_reason(numbers: list) -> str:
	named = ",".join(str(n) for n in numbers[:_MC_SLOT_REASON_MAX])
	return "slot:" + named + (",more" if len(numbers) > _MC_SLOT_REASON_MAX else "")


def decide_table(pr: dict, ctx: dict, now: int, cfg: dict, probing: bool = False) -> tuple[str, str, list, str]:
	"""Rows 1-15 of the decision table: (decision, reason, waits_on, final_ci).

	Facts are lazy: a fact is needed only when evaluation reaches its row.
	`ai:acceptance-unmet` is advisory and never consulted.
	"""
	final_ci = "unknown"
	try:
		labels = _need(pr, "labels", probing)
		hold_lc = {str(h).lower(): str(h) for h in (ctx.get("hold_labels") or []) if isinstance(h, str) and h}
		for label in labels:
			if isinstance(label, str) and label.lower() in hold_lc:
				return "hold", _label_reason(hold_lc[label.lower()]), [], final_ci
		if _need(pr, "linked_not_planned", probing):
			return "hold", "source_issue_not_planned", [], final_ci
		held = _live_copy_held(pr, ctx)
		if held is None:
			raise _UnknownFact("live_copy")
		if held == "unverified":
			return "hold", "live_copy:unverified", [], final_ci
		if held:
			return "hold", "live_copy", [], final_ci
		if _need(pr, "review_running", probing):
			return "wait", "review_running", [], final_ci
		mergeable = _need(pr, "mergeable", probing)
		if mergeable == "CONFLICTING":
			return "dispatch_review", "conflict", [], final_ci
		if mergeable != "MERGEABLE":
			raise _UnknownFact("mergeable")
		final_ci, run_ids = final_ci_state(pr, now, cfg["stuck_run_hours"], probing)
		if final_ci == "unknown":
			raise _UnknownFact("final_ci")
		if final_ci == "running":
			return "wait", "final_ci_running", run_ids, final_ci
		if final_ci == "passed_unposted":
			return "dispatch_final_ci", "unposted", [], final_ci
		if final_ci in ("missing", "cancelled", "partial_failed"):
			return "dispatch_final_ci", final_ci, [], final_ci
		if final_ci == "failed_infra":
			return "dispatch_final_ci", "infra", run_ids, final_ci
		if final_ci == "failed":
			return "dispatch_review", "final_ci_failed", run_ids, final_ci
		# final_ci == "passed"
		if _need(pr, "base_moved_overlap", probing):
			return "sync_base", "base_moved", [], final_ci
		lease = ctx.get("lease")
		if not isinstance(lease, dict) or not isinstance(lease.get("holders"), list):
			raise _UnknownFact("lease")
		holders = [h for h in lease["holders"] if isinstance(h, dict) and isinstance(h.get("pr"), int)]
		if not any(h["pr"] == pr["pr"] for h in holders):
			max_holders = lease.get("max_holders") if isinstance(lease.get("max_holders"), int) else 2
			others = sorted(h["pr"] for h in holders)
			sharing = sorted(h["pr"] for h in holders if _shares(pr.get("files", "*"), h.get("paths", "*")))
			if len(holders) >= max(max_holders, 1):
				return "wait", _slot_reason(others), others, final_ci
			if sharing:
				return "wait", _slot_reason(sharing), sharing, final_ci
		gate = ctx.get("release_gate")
		if gate not in ("active", "idle"):
			raise _UnknownFact("release_gate")
		if gate == "active":
			return "wait", "release_gate", [], final_ci
		lane = ctx.get("priority_lane")
		if not isinstance(lane, dict):
			raise _UnknownFact("priority_lane")
		if lane.get("on") is True and pr["pr"] in (lane.get("defer") or []):
			return "wait", "priority_lane", [], final_ci
		return "merge", "ready", [], final_ci
	except _UnknownFact:
		return "wait", "facts_unreadable", [], final_ci


def parse_record(text: str) -> dict:
	"""{"since": {(pr, head, decision, reason): epoch}, "attempts": {(pr, head): {action: (n, run)}}}."""
	out: dict = {"since": {}, "attempts": {}}
	if not text.strip():
		return out
	lines = text.splitlines()
	if lines[0].strip() != RECORD_HEADER:
		raise _InvalidInput("record header")
	for line in lines[1:]:
		match = RECORD_SINCE_RE.match(line)
		if match:
			key = (int(match.group(1)), match.group(2), match.group(3), match.group(4))
			out["since"].setdefault(key, int(match.group(5)))
			continue
		match = RECORD_ATTEMPT_RE.match(line)
		if match:
			slot = out["attempts"].setdefault((int(match.group(1)), match.group(2)), {})
			slot.setdefault(match.group(3), (int(match.group(4)), match.group(5)))
	return out


def _validate_pr(pr: object) -> dict:
	if not isinstance(pr, dict):
		raise _InvalidInput("pr entry")
	if type(pr.get("pr")) is not int or pr["pr"] <= 0:
		raise _InvalidInput("pr number")
	if not isinstance(pr.get("head"), str) or not SHA_RE.match(pr["head"]):
		raise _InvalidInput("pr head")
	if not isinstance(pr.get("base"), str) or not isinstance(pr.get("head_repo"), str):
		raise _InvalidInput("pr base/head_repo")
	if not isinstance(pr.get("draft"), bool) or not isinstance(pr.get("title_skip"), bool):
		raise _InvalidInput("pr draft/title_skip")
	for key in ("labels", "statuses", "final_ci_runs"):
		if key in pr and pr[key] is not None and not isinstance(pr[key], list):
			raise _InvalidInput(key)
	for run in pr.get("final_ci_runs") or []:
		if not isinstance(run, dict):
			raise _InvalidInput("run")
	if "files" in pr and pr["files"] is not None and pr["files"] != "*" and not isinstance(pr["files"], list):
		raise _InvalidInput("files")
	return pr


def load_snapshot(path: str) -> dict:
	try:
		with open(path, encoding="utf-8") as fh:
			snap = json.load(fh)
	except (OSError, ValueError) as exc:
		raise _InvalidInput("snapshot unreadable") from exc
	if not isinstance(snap, dict) or snap.get("schema") != SNAPSHOT_SCHEMA:
		raise _InvalidInput("schema")
	for key in ("repo", "default_branch", "login"):
		if not isinstance(snap.get(key), str):
			raise _InvalidInput(key)
	if not isinstance(snap.get("prs"), list) or not isinstance(snap.get("context", {}), dict):
		raise _InvalidInput("prs/context")
	for pr in snap["prs"]:
		_validate_pr(pr)
	return snap


def attempt_lines(record: dict, rows: list[dict]) -> list[str]:
	"""The previous record's `attempt=` lines for heads still decided this tick.

	Phase 1 never writes attempts itself; carrying them forward keeps counts
	another writer recorded from being dropped by the next shadow tick.
	"""
	out: list[str] = []
	for row in rows:
		for action, (count, run) in sorted(record["attempts"].get((row["pr"], row["head"]), {}).items()):
			out.append(f"attempt={row['pr']} {row['head']} {action} {count} {run}")
	return out


def decide_all(snap: dict, record: dict, now: int, cfg: dict) -> tuple[list[dict], list[str]]:
	"""Decision rows plus the `since=` lines of the next record."""
	ctx = snap.get("context") or {}
	rows: list[dict] = []
	since_lines: list[str] = []
	seen: set = set()
	for pr in sorted(snap["prs"], key=lambda p: p["pr"]):
		if pr["pr"] in seen:
			continue
		seen.add(pr["pr"])
		if not _candidate(pr, snap["repo"], snap["default_branch"]):
			continue
		statuses = pr.get("statuses")
		if isinstance(statuses, list):
			if not _approved(statuses, snap["login"]):
				continue
			decision, reason, waits_on, final_ci = decide_table(pr, ctx, now, cfg)
		else:
			# Approval cannot be read: report the candidate instead of hiding it.
			decision, reason, waits_on, final_ci = "wait", "facts_unreadable", [], "unknown"
		attempts_slot = record["attempts"].get((pr["pr"], pr["head"]), {})
		attempts = {action: count for action, (count, _run) in sorted(attempts_slot.items())}
		if decision in ACTIONS and attempts.get(decision, 0) >= cfg["max_attempts"]:
			run = attempts_slot[decision][1]
			reason = f"attempts_exhausted:{decision}" + (f":run={run}" if run != "-" else "")
			waits_on = [int(run)] if run != "-" else []
			decision = "hold"
		key_decision, key_reason = decision, reason
		since = record["since"].get((pr["pr"], pr["head"], key_decision, key_reason), now)
		if since > now:
			since = now
		if decision == "wait" and now - since >= cfg["stall_hours"] * 3600:
			decision, reason = "hold", f"stalled:{reason}"
		if not REASON_RE.match(reason) or not REASON_RE.match(key_reason):
			raise _InvalidInput("reason token")
		rows.append({"pr": pr["pr"], "head": pr["head"], "base": pr["base"], "decision": decision, "reason": reason,
			"waits_on": waits_on, "final_ci": final_ci, "since": since, "attempts": attempts})
		if len(since_lines) < RECORD_MAX_LINES:
			since_lines.append(f"since={pr['pr']} {pr['head']} {key_decision} {key_reason} {since}")
	return rows, since_lines


def _arg_map(argv: list[str], allowed: tuple, required: tuple) -> dict:
	out: dict = {}
	args = list(argv)
	while args:
		flag = args.pop(0)
		if flag not in allowed or not args or flag in out:
			raise _InvalidInput("arguments")
		out[flag] = args.pop(0)
	if any(flag not in out for flag in required):
		raise _InvalidInput("arguments")
	return out


def decide_cli(argv: list[str]) -> int:
	try:
		args = _arg_map(argv, ("--snapshot", "--record", "--now", "--record-out"), ("--snapshot", "--record", "--now"))
		if not re.fullmatch(r"[0-9]{1,12}", args["--now"]):
			raise _InvalidInput("now")
		now = int(args["--now"])
		snap = load_snapshot(args["--snapshot"])
		try:
			with open(args["--record"], encoding="utf-8") as fh:
				record_text = fh.read()
		except (OSError, UnicodeDecodeError) as exc:
			raise _InvalidInput("record unreadable") from exc
		record = parse_record(record_text)
		rows, since_lines = decide_all(snap, record, now, settings())
	except _InvalidInput:
		return 2
	if "--record-out" in args:
		try:
			with open(args["--record-out"], "w", encoding="utf-8") as fh:
				extra = attempt_lines(record, rows)[:max(RECORD_MAX_LINES - len(since_lines), 0)]
				fh.write("\n".join([RECORD_HEADER, f"tick={now}"] + since_lines + extra) + "\n")
		except OSError:
			return 2
	for row in rows:
		sys.stdout.write(json.dumps({key: row[key] for key in OUTPUT_KEYS}, separators=(",", ":"), sort_keys=False) + "\n")
	return 0


# ---------------------------------------------------------------- snapshot

def _gh(args: list[str]) -> object | None:
	"""One `gh api` call (argv list, no shell, no retry); parsed JSON or None."""
	try:
		res = subprocess.run(["gh", "api", *args], capture_output=True, text=True, timeout=_MC_CALL_TIMEOUT)
	except (OSError, subprocess.SubprocessError):
		return None
	if res.returncode != 0:
		return None
	try:
		return json.loads(res.stdout)
	except ValueError:
		return None


def _graphql_query(numbers: list[int]) -> str:
	fields = ("number headRefOid mergeable labels(first:50){nodes{name}} files(first:100){totalCount nodes{path}} "
		"closingIssuesReferences(first:10){nodes{number state stateReason}} "
		"commits(last:1){nodes{commit{oid status{contexts{id context state createdAt creator{login}}}}}}")
	aliases = "".join(f"pr_{n}:pullRequest(number:{n}){{{fields}}}" for n in numbers if type(n) is int and n > 0)
	return "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){" + aliases + "}}"


def _apply_graphql(entry: dict, node: object) -> None:
	"""Fill entry facts from one alias; any mismatch leaves them unknown (None)."""
	for key in ("labels", "mergeable", "files", "linked_not_planned", "statuses"):
		entry[key] = None
	if not isinstance(node, dict) or node.get("headRefOid") != entry["head"]:
		return
	labels = ((node.get("labels") or {}).get("nodes"))
	if isinstance(labels, list):
		entry["labels"] = [str(n.get("name")) for n in labels if isinstance(n, dict) and isinstance(n.get("name"), str)]
	if node.get("mergeable") in ("MERGEABLE", "CONFLICTING", "UNKNOWN"):
		entry["mergeable"] = node["mergeable"]
	files = node.get("files")
	if isinstance(files, dict) and isinstance(files.get("nodes"), list) and isinstance(files.get("totalCount"), int):
		paths = [str(n.get("path")) for n in files["nodes"] if isinstance(n, dict) and isinstance(n.get("path"), str)]
		entry["files"] = "*" if files["totalCount"] > len(paths) or files["totalCount"] > 100 else paths
	else:
		entry["files"] = "*"
	issues = (node.get("closingIssuesReferences") or {}).get("nodes")
	if isinstance(issues, list):
		entry["linked_not_planned"] = any(isinstance(i, dict) and i.get("state") == "CLOSED"
			and i.get("stateReason") == "NOT_PLANNED" for i in issues)
	commits = (node.get("commits") or {}).get("nodes")
	if isinstance(commits, list) and len(commits) == 1 and isinstance(commits[0], dict):
		commit = commits[0].get("commit") or {}
		if commit.get("oid") == entry["head"]:
			status = commit.get("status")
			contexts = (status or {}).get("contexts") if status is not None else []
			if isinstance(contexts, list):
				entry["statuses"] = [{"id": c.get("id"), "context": c.get("context"), "state": str(c.get("state") or "").lower(),
					"created_at": c.get("createdAt"), "creator": {"login": ((c.get("creator") or {}).get("login") or "")}}
					for c in contexts if isinstance(c, dict)]


def _slim_run(run: dict) -> dict:
	return {"id": run.get("id"), "status": run.get("status"), "conclusion": run.get("conclusion"),
		"display_title": str(run.get("display_title") or ""), "created_at": run.get("created_at"),
		"head_sha": run.get("head_sha")}


def _review_running(entry: dict, runs: list | None, final_wf: str, dispatched: list, now: int, stuck_hours: int) -> bool | None:
	if entry["pr"] in dispatched:
		return True
	if runs is None:
		return None
	marker = f"[pr:{entry['pr']}]"
	cutoff = now - stuck_hours * 3600
	for run in runs:
		if not isinstance(run, dict) or run.get("status") not in ACTIVE_RUN_STATUSES:
			continue
		path = str(run.get("path") or "").split("@")[0]
		base_name = path.rsplit("/", 1)[-1]
		if final_wf and base_name == final_wf:
			continue
		if not REVIEW_RUN_PATH.search(base_name):
			continue
		created = _iso_epoch(run.get("created_at"))
		# Same cutoff as final_ci_state: an unfinished run older than
		# MERGE_CONTROLLER_STUCK_RUN_HOURS (or with no readable age) no longer
		# counts as running, whatever its status.
		if created is None or created <= cutoff:
			continue
		if run.get("head_sha") == entry["head"] or marker in str(run.get("display_title") or ""):
			return True
	return False


def _classify(repo: str, run_id: object) -> str | None:
	helper = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ci_cancelled_rerun.py")
	if type(run_id) is not int or run_id <= 0 or not os.path.isfile(helper):
		return None
	try:
		res = subprocess.run([sys.executable, "-I", "-B", helper, "classify-run", "--repo", repo, "--run-id", str(run_id)],
			capture_output=True, text=True, timeout=_MC_CALL_TIMEOUT)
	except (OSError, subprocess.SubprocessError):
		return None
	lines = [line.strip() for line in res.stdout.splitlines() if line.strip()]
	if res.returncode != 0 or not lines or not re.fullmatch(r"[a-z_]{1,40}", lines[-1]):
		return None
	return lines[-1]


def _base_moved_overlap(repo: str, entry: dict) -> bool | None:
	data = _gh([f"repos/{repo}/compare/{entry['head']}...{entry['base']}"])
	if not isinstance(data, dict) or not isinstance(data.get("ahead_by"), int):
		return None
	if data["ahead_by"] == 0:
		return False
	files = data.get("files")
	if not isinstance(files, list) or len(files) >= 300:
		return True
	base_paths = {str(f.get("filename")) for f in files if isinstance(f, dict)}
	return _shares(entry.get("files", "*"), sorted(base_paths))


def _load_json_file(path: str) -> object:
	with open(path, encoding="utf-8") as fh:
		return json.load(fh)


def snapshot_cli(argv: list[str]) -> int:
	try:
		args = _arg_map(argv, ("--repo", "--default-branch", "--login", "--prs", "--runs", "--context", "--final-ci-workflow",
			"--out", "--now", "--resume"), ("--repo", "--default-branch", "--login", "--prs", "--runs", "--context", "--final-ci-workflow", "--out"))
		repo, default_branch, login = args["--repo"], args["--default-branch"], args["--login"]
		final_wf = args["--final-ci-workflow"]
		if not REPO_RE.match(repo) or ".." in repo or not BRANCH_RE.match(default_branch) or ".." in default_branch \
				or not LOGIN_RE.match(login) or (final_wf and not WORKFLOW_RE.match(final_wf)):
			raise _InvalidInput("arguments")
		now = int(args["--now"]) if re.fullmatch(r"[0-9]{1,12}", args.get("--now", "")) else int(time.time())
		with open(args["--prs"], encoding="utf-8") as fh:
			pr_lines = fh.read().splitlines()
		ctx = _load_json_file(args["--context"])
		if not isinstance(ctx, dict):
			raise _InvalidInput("context")
		resumed = None
		if "--resume" in args:
			resumed = load_snapshot(args["--resume"])
			if resumed["repo"] != repo or resumed["default_branch"] != default_branch or resumed["login"] != login:
				raise _InvalidInput("resume")
	except (_InvalidInput, OSError, ValueError, UnicodeDecodeError):
		return 2
	cfg = settings()
	# `--runs defer`: no active-run listing is held. Exit 3 after writing the
	# partial snapshot to --out when an approved PR needs it; the caller then
	# reads the listing once and finishes with `--resume <partial>`, which
	# skips the PR listing parse and the GraphQL queries.
	defer_runs = args["--runs"] == "defer" and resumed is None
	active_runs = None
	if args["--runs"] not in ("-", "defer"):
		try:
			loaded = _load_json_file(args["--runs"])
			active_runs = loaded if isinstance(loaded, list) else None
		except (OSError, ValueError, UnicodeDecodeError):
			active_runs = None
	dispatched = [n for n in (ctx.get("active_dispatched") or []) if type(n) is int]
	entries: list[dict] = list(resumed["prs"]) if resumed is not None else []
	for line in (pr_lines if resumed is None else []):
		try:
			row = json.loads(line)
		except ValueError:
			continue
		if not isinstance(row, dict) or type(row.get("number")) is not int or row["number"] <= 0:
			continue
		head = str(row.get("head_sha") or "")
		if not SHA_RE.match(head):
			continue
		entry = {"pr": row["number"], "head": head, "base": str(row.get("base") or ""), "state": "open",
			"draft": row.get("draft") is True, "head_repo": str(row.get("head_repo") or ""),
			"title_skip": SKIP_AI_MARKER in str(row.get("title") or "").lower()}
		if _candidate(entry, repo, default_branch):
			entries.append(entry)
	owner, name = repo.split("/", 1)
	for start in range(0, len(entries) if resumed is None else 0, _MC_GRAPHQL_BATCH):
		batch = entries[start:start + _MC_GRAPHQL_BATCH]
		resp = _gh(["graphql", "-f", "query=" + _graphql_query([e["pr"] for e in batch]), "-f", f"owner={owner}", "-f", f"name={name}"])
		nodes = ((resp or {}).get("data") or {}).get("repository") if isinstance(resp, dict) else None
		for entry in batch:
			_apply_graphql(entry, nodes.get(f"pr_{entry['pr']}") if isinstance(nodes, dict) else None)
	approved = [e for e in entries if isinstance(e.get("statuses"), list) and _approved(e["statuses"], login)]
	# PRs decide_all reports: approved ones plus candidates whose approval
	# could not be read. 0 lets the caller skip the record read and write.
	owned = len(approved) + sum(1 for e in entries if not isinstance(e.get("statuses"), list))
	if defer_runs and approved:
		partial = {"schema": SNAPSHOT_SCHEMA, "repo": repo, "default_branch": default_branch, "login": login,
			"prs": entries, "context": ctx}
		try:
			with open(args["--out"], "w", encoding="utf-8") as fh:
				json.dump(partial, fh, separators=(",", ":"))
		except OSError:
			return 2
		return 3
	page_runs: list | None = []
	if final_wf and approved:
		page = _gh([f"repos/{repo}/actions/workflows/{final_wf}/runs?per_page=100"])
		page_runs = page.get("workflow_runs") if isinstance(page, dict) and isinstance(page.get("workflow_runs"), list) else None
	for entry in approved:
		entry["review_running"] = _review_running(entry, active_runs, final_wf, dispatched, now, cfg["stuck_run_hours"])
		if not final_wf:
			entry["final_ci_runs"] = []
			continue
		if page_runs is None:
			entry["final_ci_runs"] = None
			continue
		mine = [_slim_run(r) for r in page_runs if isinstance(r, dict) and r.get("head_sha") == entry["head"]]
		if not mine:
			extra = _gh([f"repos/{repo}/actions/workflows/{final_wf}/runs?head_sha={entry['head']}&per_page=20"])
			if isinstance(extra, dict) and isinstance(extra.get("workflow_runs"), list):
				mine = [_slim_run(r) for r in extra["workflow_runs"] if isinstance(r, dict) and r.get("head_sha") == entry["head"]]
			else:
				mine = None
		entry["final_ci_runs"] = mine
	# Lazy facts: probe the table and read only the fact the next row needs.
	classify_left, compare_left = _MC_CLASSIFY_MAX, _MC_COMPARE_MAX
	for entry in approved:
		for _ in range(4):
			try:
				decide_table(entry, ctx, now, cfg, probing=True)
				break
			except _NeedFact as need:
				if need.name == "newest_full_failed_verdict":
					run = _newest_full_failed_run([r for r in entry.get("final_ci_runs") or [] if r.get("status") == "completed"])
					verdict = None
					if run is not None and classify_left > 0:
						classify_left -= 1
						verdict = _classify(repo, run.get("id"))
					entry["newest_full_failed_verdict"] = verdict
				elif need.name == "base_moved_overlap":
					value = None
					if compare_left > 0:
						compare_left -= 1
						value = _base_moved_overlap(repo, entry)
					entry["base_moved_overlap"] = value
				else:
					entry[need.name] = None
	snap = {"schema": SNAPSHOT_SCHEMA, "repo": repo, "default_branch": default_branch, "login": login,
		"now_runs_ok": active_runs is not None, "owned": owned, "prs": entries, "context": ctx}
	try:
		with open(args["--out"], "w", encoding="utf-8") as fh:
			json.dump(snap, fh, separators=(",", ":"))
	except OSError:
		return 2
	return 0


def main(argv: list[str]) -> int:
	if argv[:1] == ["decide"]:
		return decide_cli(argv[1:])
	if argv[:1] == ["snapshot"]:
		return snapshot_cli(argv[1:])
	return 2


if __name__ == "__main__":
	raise SystemExit(main(sys.argv[1:]))
