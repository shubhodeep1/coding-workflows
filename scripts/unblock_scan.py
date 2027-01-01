#!/usr/bin/env python3
"""Pick the blocked items the unblock judge looks at this tick.

The poller (`run_unblock_scan` in scripts/orchestrate_poll_process.sh,
docs/plans/replace-claude-sessions-with-cli-engine-plan.md Phase 7) fetches
the candidates and hands them to this script, which decides offline:

  select --search-file PATH --details-file PATH --runs-file PATH
         [--failed-projects-file PATH] [--parked-items-file PATH]
         [--fixup-states-file PATH] [--hold-states-file PATH]
         [--watchdog-items-file PATH]
         --trusted-login LOGIN --now ISO8601
         [--min-blocked-minutes 30] [--marker-hours 6]
         [--inflight-minutes 60] [--escalated-recheck-hours 24] [--max 5]
  hold-refs --details-file PATH --trusted-login LOGIN [--now ISO8601 --marker-hours N]

Inputs:
  --search-file           `items` of one REST `search/issues` call for open
                          issues and PRs carrying any block label
                          (`unblock_ledger.py labels`): number, title
                          (optional), labels, pull_request, created_at,
                          updated_at.
  --details-file          JSON object keyed by item number (string): each
                          `{"labeled": [{"label", "created_at"}],
                          "comments": [{"login", "body", "created_at"}]}`,
                          from one batched GraphQL query. A missing entry is
                          judged from `updated_at` alone and is never picked
                          on a fresh-marker guess. An optional `title` is read
                          when the search item carries none.
  --runs-file             `workflow_runs` of unblock_judge_dispatch.yml (its
                          run name is `Unblock judge #<n>`).
  --failed-projects-file  JSON array of tracking issue numbers whose project
                          state is `failed` this tick (no API call: the poller
                          already holds the state).
  --parked-items-file     JSON array of item numbers the needs-human digest
                          lists this tick (`items` of
                          `operator_step_issue.py needs-human prune`).
  --fixup-states-file     JSON object keyed by fix-up issue number (string):
                          `{"state": "closed"|"open", "closed_at": ISO8601|null,
                          "merged_label": bool}` (issue #10984), from one
                          batched GraphQL read of the fix-ups named by the
                          candidates' newest open fix-up wait markers. Advisory:
                          an unreadable or non-object file is treated as `{}`
                          with one stderr warning, never as exit 2.
  --hold-states-file      JSON object (issue #11531) `{"pr_on_branch": {"<pr>":
                          {"state", "merged": bool, "merged_at": ISO8601|null,
                          "base_ref"}}, "workflow_run": {"<file>@<branch>":
                          [{"started_at", "completed_at", "conclusion"}]}}`, the
                          poller's reads for the refs `hold-refs` printed.
                          Advisory like --fixup-states-file: unreadable or not
                          an object is `{}` with one stderr warning.
  --watchdog-items-file   JSON array of `{"number", "kind": "issue"|"pr",
                          "since"}` the pipeline watchdog routed this tick
                          (#10796, scripts/pipeline_watchdog.py). They pass the
                          `no_block_label` gate (the judge substitutes the
                          `watchdog-stall` stop from its trusted routing
                          marker); every other gate is unchanged, and they are
                          never judged as a project.

An item whose title matches the E2E test-title pattern (`[E2E Smoke Test`,
`[E2E Orchestrate Smoke`, `[E2E Clarify Negative Test`, case-insensitive; the
same pattern as `_SMOKE_TITLE_RE` in scripts/workflow_failure_heal.py) is a
pipeline fixture whose block is the expected test result (#9782), so it is
skipped as `e2e_test_item` before any other check. The title comes from the
search item, else from its details entry; a missing title never skips.
UNBLOCK_SKIP_E2E_TEST_ITEMS_ENABLED is the off switch: unset, empty or `true`
(any case) keeps the skip on, `false` turns it off, and any other value also
turns it off and logs a warning on stderr.

An item labelled `ai:security-audit` (the long-lived security-audit tracker,
issue #3576) is skipped as `security_audit_tracker`, also when it is a failed
project (issue #9730, see below); SECURITY_AUDIT_TRACKER_PIPELINE_EXCLUDE_ENABLED=false
turns that off.
An item that carries `ai:needs-human` and whose newest trusted
`ai:unblock:v1` marker is a `close` verdict is parked in the needs-human
digest (scripts/operator_step_issue.py) and skipped as `parked`. With
--parked-items-file, only an item the digest lists counts as parked: one left
labelled after a failed digest write is judged (and parked) again. Without it
(prune failed this tick) the label and marker alone decide, as before.
Two terminal states are not judged again while nothing material changed:
  - an escalated fix-up: the judge posted `<!-- ai:unblock-fixup-escalated:v1
    item=<n> -->` (a fix-up of its own that is blocked; scripts/unblock_judge.sh
    `unblock_escalate_fixup`), after which every judge run only logs
    `reason=fixup_escalated`. The scan skips it as `fixup_escalated` and lets
    one judge run through per --escalated-recheck-hours (default 24; 0 turns
    the skip off), so a scope-blocked fix-up still gets its automation-path
    re-grant check (`unblock_try_regrant`) when the guard changes. The last run
    time comes from --runs-file; a run that fell out of its window dispatches;
  - a parked terminal verdict whose park was dropped: the newest trusted
    `close` marker names the item's current stop, `ai:needs-human` was applied
    right after it (the digest park ran) but is gone now (the poller's label
    repair keeps `ai:blocked` over it on a managed issue), and since the marker
    there is no new block label event and no comment other than the judge's own
    markers, state comments and bots (the fingerprint of an issue or project is
    a function of its stop and its newest pipeline comment). The scan skips it
    as `terminal_unchanged`. Pull requests are not covered (their fingerprint
    holds failing check names the scan cannot see), nor failed projects, nor
    the kill switch NEEDS_HUMAN_DIGEST_ENABLED=false (the judge then closes it).
An issue labelled `ai:security-audit` (the long-lived security-audit tracker,
issue #9730) is not a work item and is skipped as `security_audit_tracker`,
also when it is in the failed-project set, so the judge can never close it;
SECURITY_AUDIT_TRACKER_PIPELINE_EXCLUDE_ENABLED (unset, empty or `true` in any
case is on; `false` is off; any other value is off with one stderr warning)
turns it off. A failed project the search did not return (its block label
was released) carries no labels here; it gets `ai:security-audit` back when
its fetched body carries `<!-- ai:security-audit-tracker:v1 -->` on its own
line, so it is still skipped, and otherwise keeps the project path.
Audit holds (issue #10613, scripts/issue_pr_audit_items.py). Markers are
`<!-- ai:audit-hold:v1 item=<n> fix=<ref> cycle=<k>[ state=done|expired] -->`
as the comment's last non-empty line by --trusted-login, parsed with
`unblock_ledger.AUDIT_HOLD_RE`:
  - an item whose newest such marker has no `state=` waits for an audit fix
    issue to merge; the daily audit resumes it. It is skipped as `audit_hold`
    (checked right after `no_details`);
  - an item reopened by the audit (the newest of its first
    `unblock_ledger.MAX_AUDIT_REOPENS` `state=done` markers is newer than its
    newest `close` verdict marker) is skipped neither as `parked` nor as
    `terminal_unchanged`: the judge takes it again with fresh per-item rounds
    (`unblock_ledger.py decide`). A third `state=done` marker reopens nothing.
  The poller fetches only the newest 30 comments (issue #10654). An open hold
  marker outside an incomplete window (`history_incomplete`) is found by the
  full-history check (`unverified_marker_history` / `verify_history`), so the
  window alone never dispatches such an item. A `state=done` marker outside
  the window is not seen before the `parked` and `terminal_unchanged` skips,
  so the item stays parked (conservative).
An issue (not a pull request, not a failed project) that carries
`ai:waiting-on-dependency` and whose newest trusted wait is a pending heal
`already-fixed` release wait (orchestrate_lib.heal_release_wait_pending_marker
on the fetched comment window, with the scan's --now; issue #11007) is skipped
as `heal_release_wait`, unless heal_release_wait_relabel_plan's label rule says
the item moved to another phase. The window carries no author association, so
any later `/approved`, `/answer` or `/reclarify` from another login counts as a
hand-off here and the item is dispatched; the judge then re-checks with the real
associations. A wait older than DEPENDENCY_WAIT_ESCALATE_DAYS (default 7) is
judged as before. If orchestrate_lib.py cannot be loaded the skip is off.
An item is picked when all hold:
  - it has been blocked for at least --min-blocked-minutes (the newest
    `labeled` event of a block label it still carries; for a failed project
    without one, the newest trusted orchestrator state comment, which the
    poller posts when the project fails; else `updated_at`);
  - its newest trusted unblock marker (`<!-- ai:unblock:v1 ` or
    `<!-- ai:unblock-wait:v1 `, as the comment's last non-empty line, by
    --trusted-login) is older than --marker-hours, or there is none; an
    incomplete comment window cannot rule out an older edited marker until
    the poller verifies its full comment history;
  - no judge run for it is queued or in progress, and no non-cancelled run
    started in the last --inflight-minutes.
Fix-up delivered (issue #10984): when an item's newest trusted unblock marker
(the one the --marker-hours gate reads) is an open fix-up wait
`<!-- ai:unblock-wait:v1 item=<n> fixup=<m> -->` (no ` done`), and
--fixup-states-file shows fix-up <m> closed strictly after that marker, the
--marker-hours gate does not hold the item: the fix-up it waited on is over, so
the judge resumes it on the next eligible tick instead of up to
--marker-hours later. Every other gate still applies, and such items sort
ahead of the oldest-first queue; their dispatch entry carries
`"fixup_closed": <m>`. UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED is the off
switch (unset, empty or `true` in any case is on; `false` is off; any other
value is off with a stderr warning). Without the states file the gate is
unchanged.
Hold satisfied (issue #11531): when an item's newest trusted unblock marker is
an open hold `<!-- ai:unblock-wait:v1 item=<n> hold=<kind> ref=<ref> -->` (no
`done`/`expired`; parsed with `unblock_ledger.HOLD_MARKER_RE` and checked
canonical with `unblock_ledger.hold_ref`) of kind `workflow_run` or
`pr_on_branch`, and --hold-states-file shows the condition met since the
marker's last edit, the --marker-hours gate does not hold the item, exactly as
for a delivered fix-up (same priority, one bypassed judge run per met
condition, every other gate unchanged). Met means:
  - `workflow_run <file>@<branch>`: a listed run whose conclusion did work (not
    cancelled, skipped, startup_failure, stale or action_required, the judge's
    list) started after the marker was first posted (the comment's `posted_at`,
    else its `created_at`, which the poller sets to the last edit) and
    completed after its last edit;
  - `pr_on_branch <pr>@<branch>`: the PR is merged into <branch> after the
    marker's last edit.
The dispatch entry carries `"hold_satisfied": "<kind>"` and, when hold states
were supplied, the output carries `"hold_satisfied": <n>` (items whose
--marker-hours gate a met hold lifted).
UNBLOCK_JUDGE_HOLD_SATISFIED_BYPASS_ENABLED is the off switch (same rule as
UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED). Without the states file the gate is
unchanged.
`hold-refs` prints `{"workflow_run": [{"ref", "file", "branch", "since"}],
"pr_on_branch": [<pr>]}` for every details entry whose newest trusted marker is
an open hold of those two kinds (`since` is the earliest `posted_at`), so the
poller knows what to read without copying the hold regex. With `--now` and
`--marker-hours` it leaves out holds whose marker is already past the gate.
Oldest block first, at most one dispatch per tick. --max=0 disables dispatch;
larger values are capped at one. An active judge holds the queue until it
finishes.
Output: one JSON line
`{"dispatch": [{"item", "kind"[, "fixup_closed"][, "hold_satisfied"]}], "skipped": {<reason>: <count>}, "verify_history": n|null[, "hold_satisfied": n]}`,
where kind is `project` (label ai:orchestrator-tracking), `pr` or `issue`.
`verify_history` asks the poller to read one complete history and rerun selection.

No GitHub API calls and no network (CLAUDE.md §15). Exit 0 ok, 1 bad
arguments, 2 unreadable input.
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import os
import re
import sys
from pathlib import Path

_LEDGER_SPEC = importlib.util.spec_from_file_location("unblock_ledger", Path(__file__).with_name("unblock_ledger.py"))
unblock_ledger = importlib.util.module_from_spec(_LEDGER_SPEC)
sys.modules.setdefault("unblock_ledger", unblock_ledger)
_LEDGER_SPEC.loader.exec_module(unblock_ledger)


# Issue #11007: the heal release wait helpers, loaded from this script's own
# directory only. A failed load disables the `heal_release_wait` skip (the
# judge still decides), so it never blocks the scan.
_ORCH_LIB_STATE: dict = {"loaded": False, "lib": None}


def _heal_wait_lib() -> object:
	if not _ORCH_LIB_STATE["loaded"]:
		_ORCH_LIB_STATE["loaded"] = True
		name = "_unblock_scan_heal_wait_lib"
		try:
			_ORCH_LIB_SPEC = importlib.util.spec_from_file_location(name, Path(__file__).with_name("orchestrate_lib.py"))
			if _ORCH_LIB_SPEC is None or _ORCH_LIB_SPEC.loader is None:
				return None
			module = importlib.util.module_from_spec(_ORCH_LIB_SPEC)
			sys.modules[name] = module
			_ORCH_LIB_SPEC.loader.exec_module(module)
			if callable(getattr(module, "heal_release_wait_pending_marker", None)) \
					and callable(getattr(module, "heal_release_wait_relabel_plan", None)):
				_ORCH_LIB_STATE["lib"] = module
		except Exception:
			sys.modules.pop(name, None)
			_ORCH_LIB_STATE["lib"] = None
	return _ORCH_LIB_STATE["lib"]


# Issue #9473: wedged-queued run filter. A queued run older than
# ZOMBIE_RUN_MAX_QUEUED_HOURS (default 24; 0 or invalid disables) has zero
# jobs and cannot be cancelled, so it must not count as active. The shared
# predicate lives in orchestrate_lib.py, loaded from this script's own
# directory only (never the cwd or a PR checkout). If it cannot be loaded,
# every queued run stays active (pre-#9473 behaviour).
_ZOMBIE_LIB_STATE: dict = {"loaded": False, "lib": None, "hours": 0}


def _zombie_lib() -> object:
	if not _ZOMBIE_LIB_STATE["loaded"]:
		_ZOMBIE_LIB_STATE["loaded"] = True
		name = "_unblock_scan_orchestrate_lib"
		try:
			spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name("orchestrate_lib.py"))
			if spec is None or spec.loader is None:
				return None
			module = importlib.util.module_from_spec(spec)
			sys.modules[name] = module
			spec.loader.exec_module(module)
			if callable(getattr(module, "is_wedged_queued_run", None)) and callable(getattr(module, "log_zombie_run_ignored", None)):
				_ZOMBIE_LIB_STATE["lib"] = module
				_ZOMBIE_LIB_STATE["hours"] = int(module.zombie_run_max_queued_hours())
		except Exception:
			sys.modules.pop(name, None)
			_ZOMBIE_LIB_STATE["lib"] = None
	return _ZOMBIE_LIB_STATE["lib"]


def _is_wedged_queued(run: object, now_epoch: int, guard: str) -> bool:
	"""True (and logs ZOMBIE_RUN_IGNORED once) when ``run`` is wedged."""
	lib = _zombie_lib()
	if lib is None:
		return False
	try:
		if not lib.is_wedged_queued_run(run, int(now_epoch), _ZOMBIE_LIB_STATE["hours"]):
			return False
		lib.log_zombie_run_ignored(run, guard, int(now_epoch))
		return True
	except Exception:
		return False

TRACKING_LABEL = "ai:orchestrator-tracking"
# Issue #3576: the long-lived security-audit tracker is not a work item; the
# scan skips it, also when its project failed (issue #9730).
# SECURITY_AUDIT_TRACKER_PIPELINE_EXCLUDE_ENABLED=false restores the previous selection.
SECURITY_AUDIT_LABEL = "ai:security-audit"
CLOSED_LABEL = "ai:unblock-closed"
MARKER_PREFIXES = ("<!-- ai:unblock:v1 ", "<!-- ai:unblock-wait:v1 ")
STATE_PREFIX = "<!-- ORCHESTRATOR_STATE_V"
NEEDS_HUMAN_LABEL = "ai:needs-human"
HEAL_WAIT_LABEL = "ai:waiting-on-dependency"
SECURITY_AUDIT_TRACKER_MARKER_RE = re.compile(r"^[ \t]*<!-- ai:security-audit-tracker:v1 -->[ \t]*\r?$", re.M)
VERDICT_PREFIX = "<!-- ai:unblock:v1 "
VERDICT_RE = re.compile(r" verdict=([a-z_]+) ")
RUN_NAME_RE = re.compile(r"^Unblock judge #([1-9][0-9]*)$")
ACTIVE_RUN_STATES = ("queued", "in_progress", "waiting", "requested", "pending")
VERDICT_MARKER_RE = re.compile(
	r"^<!-- ai:unblock:v1 item=(?P<item>[1-9][0-9]*) stop=(?P<stop>[a-z-]+) fingerprint=[0-9a-f]{12} "
	r"verdict=(?P<verdict>[a-z_]+) round=[1-9][0-9]*(?: override=[a-z_]+)? -->$"
)
ESCALATED_MARKER_RE = re.compile(r"^<!-- ai:unblock-fixup-escalated:v1 item=(?P<item>[1-9][0-9]*) -->$")
# Issue #10984: the fix-up wait marker, as read by `unblock_latest_wait` in
# scripts/unblock_judge.sh; the judge appends ` done` once it saw the fix-up closed.
FIXUP_WAIT_MARKER_RE = re.compile(
	r"^<!-- ai:unblock-wait:v1 item=(?P<item>[1-9][0-9]*) fixup=(?P<fixup>[1-9][0-9]*)(?P<done> done)? -->$"
)
FIXUP_BYPASS_FLAG = "UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED"
# Issue #11531: holds whose met condition lifts the --marker-hours gate.
HOLD_SATISFIED_BYPASS_FLAG = "UNBLOCK_JUDGE_HOLD_SATISFIED_BYPASS_ENABLED"
HOLD_BYPASS_KINDS = ("workflow_run", "pr_on_branch")
# Runs that did no work, copied from `unblock_workflow_run_condition` in
# scripts/unblock_judge.sh (the judge ignores them when it checks the hold).
HOLD_NO_WORK_CONCLUSIONS = ("cancelled", "skipped", "startup_failure", "stale", "action_required")
# Verbatim copy of `_SMOKE_TITLE_RE` in scripts/workflow_failure_heal.py
# (copied rather than imported: that module is large and this scan runs every
# tick). tests/test_unblock_scan.py keeps the two copies identical.
E2E_TEST_TITLE_RE = re.compile(r"\[E2E (?:Smoke Test|Orchestrate Smoke|Clarify Negative Test)\b", re.IGNORECASE)
E2E_SKIP_FLAG = "UNBLOCK_SKIP_E2E_TEST_ITEMS_ENABLED"
# Comments the judge's evidence ignores (unblock_judge.sh `unblock_evidence`).
LEDGER_BODY_MARKERS = ("ai:unblock", "ORCHESTRATOR_STATE")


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
		return json.loads(Path(path).read_text(encoding="utf-8") or "null")
	except (OSError, UnicodeDecodeError, ValueError) as exc:
		raise InputError(f"cannot read {flag} {path}: {exc}") from exc


def _time(value: object) -> dt.datetime | None:
	if not isinstance(value, str) or not value:
		return None
	try:
		parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
	except ValueError:
		return None
	return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


_SECURITY_AUDIT_EXCLUDE_WARNED = False


def _security_audit_exclude_enabled() -> bool:
	"""Issue #9730 switch; same rule as the poller's shell reader (no trimming).

	An unrecognised value turns the exclusion off and warns once per process on
	stderr (stdout carries the selection JSON).
	"""
	global _SECURITY_AUDIT_EXCLUDE_WARNED
	raw = os.environ.get("SECURITY_AUDIT_TRACKER_PIPELINE_EXCLUDE_ENABLED", "")
	value = raw.lower()
	if value in ("", "true"):
		return True
	if value != "false" and not _SECURITY_AUDIT_EXCLUDE_WARNED:
		_SECURITY_AUDIT_EXCLUDE_WARNED = True
		print(f"::warning::SECURITY_AUDIT_TRACKER_PIPELINE_EXCLUDE_ENABLED={raw} is not true/false; tracker exclusion is off", file=sys.stderr)
	return False


def _label_names(item: dict) -> set[str]:
	names = set()
	for label in item.get("labels") or []:
		name = label.get("name") if isinstance(label, dict) else label
		if isinstance(name, str):
			names.add(name)
	return names


def _skip_e2e_test_items_enabled() -> bool:
	"""The E2E fixture skip's off switch: unset, empty or `true` keep it on; anything else turns it off."""
	raw = os.environ.get(E2E_SKIP_FLAG)
	value = (raw or "").strip().lower()
	if value in ("", "true"):
		return True
	if value != "false":
		# stderr only: the poller parses stdout as the single JSON result line.
		print(f"UNBLOCK_SCAN warning=invalid_flag name={E2E_SKIP_FLAG} value={repr(raw)[:40]} e2e_skip=off", file=sys.stderr)
	return False


def _fixup_closed_bypass_enabled() -> bool:
	"""Issue #10984 switch: unset, empty or `true` keep the bypass on; anything else turns it off."""
	raw = os.environ.get(FIXUP_BYPASS_FLAG)
	value = (raw or "").strip().lower()
	if value in ("", "true"):
		return True
	if value != "false":
		# stderr only: the poller parses stdout as the single JSON result line.
		print(f"UNBLOCK_SCAN warning=invalid_flag name={FIXUP_BYPASS_FLAG} value={repr(raw)[:40]} fixup_bypass=off", file=sys.stderr)
	return False


def _hold_satisfied_bypass_enabled() -> bool:
	"""Issue #11531 switch: unset, empty or `true` keep the bypass on; anything else turns it off."""
	raw = os.environ.get(HOLD_SATISFIED_BYPASS_FLAG)
	value = (raw or "").strip().lower()
	if value in ("", "true"):
		return True
	if value != "false":
		# stderr only: the poller parses stdout as the single JSON result line.
		print(f"UNBLOCK_SCAN warning=invalid_flag name={HOLD_SATISFIED_BYPASS_FLAG} value={repr(raw)[:40]} hold_bypass=off", file=sys.stderr)
	return False


def _item_title(item: dict, info: dict | None) -> str:
	"""The item's title from the search payload, else from its details entry, else ''."""
	title = item.get("title")
	if isinstance(title, str) and title:
		return title
	if isinstance(info, dict):
		title = info.get("title")
		if isinstance(title, str) and title:
			return title
	return ""


def _latest_marker(comments: object, trusted_login: str) -> dt.datetime | None:
	newest = None
	for comment in comments if isinstance(comments, list) else []:
		if not isinstance(comment, dict) or comment.get("login") != trusted_login:
			continue
		lines = [line.strip() for line in str(comment.get("body") or "").splitlines() if line.strip()]
		if not lines or not lines[-1].startswith(MARKER_PREFIXES):
			continue
		created = _time(comment.get("created_at"))
		if created and (newest is None or created > newest):
			newest = created
	return newest


def _newest_marker_line(comments: object, trusted_login: str) -> tuple[dt.datetime, str] | None:
	"""The newest trusted unblock marker and its line, chosen exactly like `_latest_marker`."""
	newest = None
	for comment in comments if isinstance(comments, list) else []:
		if not isinstance(comment, dict) or comment.get("login") != trusted_login:
			continue
		lines = [line.strip() for line in str(comment.get("body") or "").splitlines() if line.strip()]
		if not lines or not lines[-1].startswith(MARKER_PREFIXES):
			continue
		created = _time(comment.get("created_at"))
		if created and (newest is None or created > newest[0]):
			newest = (created, lines[-1])
	return newest


def _newest_marker_comment(comments: object, trusted_login: str) -> tuple[dt.datetime, str, dt.datetime] | None:
	"""`(edit_at, line, posted_at)` of the comment `_newest_marker_line` picks.

	`posted_at` is the comment's original creation time when the poller passed
	it, else the edit time (later, so stricter for the hold start bound).
	"""
	newest = None
	for comment in comments if isinstance(comments, list) else []:
		if not isinstance(comment, dict) or comment.get("login") != trusted_login:
			continue
		lines = [line.strip() for line in str(comment.get("body") or "").splitlines() if line.strip()]
		if not lines or not lines[-1].startswith(MARKER_PREFIXES):
			continue
		created = _time(comment.get("created_at"))
		if created and (newest is None or created > newest[0]):
			newest = (created, lines[-1], _time(comment.get("posted_at")) or created)
	return newest


def _open_hold(info: dict, number: int, trusted_login: str) -> tuple[str, str, dict, dt.datetime, dt.datetime] | None:
	"""`(kind, ref, wait_for, edit_at, posted_at)` when the newest marker is an open bypassable hold (issue #11531)."""
	found = _newest_marker_comment(info.get("comments"), trusted_login)
	if not found:
		return None
	edit_at, line, posted_at = found
	match = unblock_ledger.HOLD_MARKER_RE.match(line)
	if not match or match.group("item") != str(number) or match.group("state"):
		return None
	kind, ref = match.group("kind"), match.group("ref")
	if kind not in HOLD_BYPASS_KINDS:
		return None
	try:
		wait_for = unblock_ledger.wait_for_from_ref(kind, ref)
		# The same canonical check `unblock_ledger.hold_marker` applies.
		if unblock_ledger.hold_ref(wait_for, number) != (kind, ref):
			return None
	except unblock_ledger.UsageError:
		return None
	return kind, ref, wait_for, edit_at, posted_at


def _hold_satisfied(info: dict, number: int, trusted_login: str, hold_states: dict) -> tuple[str, dt.datetime] | None:
	"""`(kind, satisfied_at)` when the item's open hold is met since the marker's last edit (issue #11531)."""
	if not hold_states:
		return None
	held = _open_hold(info, number, trusted_login)
	if held is None:
		return None
	kind, ref, wait_for, edit_at, posted_at = held
	if kind == "pr_on_branch":
		prs = hold_states.get("pr_on_branch")
		state = prs.get(str(wait_for["pr"])) if isinstance(prs, dict) else None
		if not isinstance(state, dict) or state.get("merged") is not True or state.get("base_ref") != wait_for["branch"]:
			return None
		merged_at = _time(state.get("merged_at"))
		if merged_at is None or merged_at <= edit_at:
			return None
		return kind, merged_at
	runs_by_ref = hold_states.get("workflow_run")
	runs = runs_by_ref.get(ref) if isinstance(runs_by_ref, dict) else None
	satisfied_at = None
	for run in runs if isinstance(runs, list) else []:
		if not isinstance(run, dict):
			continue
		conclusion = run.get("conclusion")
		if not isinstance(conclusion, str) or not conclusion or conclusion in HOLD_NO_WORK_CONCLUSIONS:
			continue
		started, completed = _time(run.get("started_at")), _time(run.get("completed_at"))
		# The judge's bound (#11231) is the start after the hold was posted; the
		# completion after the last edit means the judge has not seen it yet.
		if started is None or completed is None or started <= posted_at or completed <= edit_at:
			continue
		if satisfied_at is None or completed < satisfied_at:
			satisfied_at = completed
	return (kind, satisfied_at) if satisfied_at is not None else None


def hold_refs(details: object, trusted_login: str, gate_open_at: dt.datetime | None = None) -> dict:
	"""The refs the poller reads for open `workflow_run` / `pr_on_branch` holds (issue #11531).

	With `gate_open_at` (`--now` minus `--marker-hours`), a hold whose marker
	was last edited at or before it is left out: the --marker-hours gate is
	already open for that item, so reading its state cannot change selection
	and would only spend the poller's capped reads.
	"""
	workflows: dict[str, tuple[str, str, dt.datetime]] = {}
	prs: set[int] = set()
	for key, info in (details.items() if isinstance(details, dict) else []):
		if not re.fullmatch(r"[1-9][0-9]{0,9}", str(key)) or not isinstance(info, dict):
			continue
		held = _open_hold(info, int(key), trusted_login)
		if held is None:
			continue
		kind, ref, wait_for, edit_at, posted_at = held
		if gate_open_at is not None and edit_at <= gate_open_at:
			continue
		if kind == "pr_on_branch":
			prs.add(int(wait_for["pr"]))
			continue
		known = workflows.get(ref)
		if known is None or posted_at < known[2]:
			workflows[ref] = (wait_for["workflow"], wait_for["branch"], posted_at)
	return {
		"workflow_run": [
			{"ref": ref, "file": file, "branch": branch,
				"since": since.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
			for ref, (file, branch, since) in sorted(workflows.items())
		],
		"pr_on_branch": sorted(prs),
	}


def _fixup_delivered(info: dict, number: int, trusted_login: str, fixup_states: dict) -> int | None:
	"""The fix-up number when the item's newest marker is an open wait on a fix-up closed after it (issue #10984)."""
	if not fixup_states:
		return None
	found = _newest_marker_line(info.get("comments"), trusted_login)
	if not found:
		return None
	match = FIXUP_WAIT_MARKER_RE.match(found[1])
	if not match or match.group("item") != str(number) or match.group("done"):
		return None
	state = fixup_states.get(match.group("fixup"))
	# Case-insensitive, so a states file holding the raw GraphQL enum (`CLOSED`) still counts.
	if not isinstance(state, dict) or str(state.get("state") or "").strip().lower() != "closed":
		return None
	closed_at = _time(state.get("closed_at"))
	if closed_at is None or closed_at <= found[0]:
		return None
	return int(match.group("fixup"))


def _latest_verdict(comments: object, trusted_login: str) -> str:
	"""The verdict name of the newest trusted `ai:unblock:v1` marker, or ''."""
	newest = None
	verdict = ""
	for comment in comments if isinstance(comments, list) else []:
		if not isinstance(comment, dict) or comment.get("login") != trusted_login:
			continue
		lines = [line.strip() for line in str(comment.get("body") or "").splitlines() if line.strip()]
		if not lines or not lines[-1].startswith(VERDICT_PREFIX):
			continue
		created = _time(comment.get("created_at"))
		match = VERDICT_RE.search(lines[-1])
		if created and match and (newest is None or created >= newest):
			newest, verdict = created, match.group(1)
	return verdict


def _latest_state_comment(comments: object, trusted_login: str) -> dt.datetime | None:
	newest = None
	for comment in comments if isinstance(comments, list) else []:
		if not isinstance(comment, dict) or comment.get("login") != trusted_login:
			continue
		if not str(comment.get("body") or "").startswith(STATE_PREFIX):
			continue
		created = _time(comment.get("created_at"))
		if created and (newest is None or created > newest):
			newest = created
	return newest


def _newest_trusted_marker(comments: object, trusted_login: str, pattern: re.Pattern, item: int) -> tuple[dt.datetime, re.Match] | None:
	"""The newest trusted comment whose last non-empty line matches `pattern` for `item`."""
	newest = None
	for comment in comments if isinstance(comments, list) else []:
		if not isinstance(comment, dict) or comment.get("login") != trusted_login:
			continue
		lines = [line.strip() for line in str(comment.get("body") or "").splitlines() if line.strip()]
		match = pattern.match(lines[-1]) if lines else None
		created = _time(comment.get("created_at"))
		if match and created and match.group("item") == str(item) and (newest is None or created >= newest[0]):
			newest = (created, match)
	return newest


def _audit_reopened(comments: object, trusted_login: str, item: int) -> bool:
	"""Whether the audit reopened the item after its newest trusted `close` verdict (issue #10613).

	The reset time is the newest of the first MAX_AUDIT_REOPENS trusted
	`ai:audit-hold:v1 ... state=done` markers (the same rule as
	`unblock_ledger.audit_reset_time`). False when there is none, or when a
	`close` verdict marker is as new or newer.
	"""
	stamps: list[dt.datetime] = []
	newest_close = None
	for comment in comments if isinstance(comments, list) else []:
		if not isinstance(comment, dict) or comment.get("login") != trusted_login:
			continue
		lines = [line.strip() for line in str(comment.get("body") or "").splitlines() if line.strip()]
		created = _time(comment.get("created_at"))
		if not lines or created is None:
			continue
		hold = unblock_ledger.AUDIT_HOLD_RE.match(lines[-1])
		if hold and hold.group("item") == str(item) and hold.group("state") == "done":
			stamps.append(created)
			continue
		verdict = VERDICT_MARKER_RE.match(lines[-1])
		if verdict and verdict.group("item") == str(item) and verdict.group("verdict") == "close":
			if newest_close is None or created > newest_close:
				newest_close = created
	kept = sorted(stamps)[:unblock_ledger.MAX_AUDIT_REOPENS]
	if not kept:
		return False
	return newest_close is None or kept[-1] > newest_close


def _has_new_evidence(comments: object, trusted_login: str, since: dt.datetime) -> bool:
	"""Whether a comment newer than `since` could change the item's fingerprint or call for a human look."""
	for comment in comments if isinstance(comments, list) else []:
		if not isinstance(comment, dict):
			continue
		created = _time(comment.get("created_at"))
		if created is None or created <= since:
			continue
		login = str(comment.get("login") or "")
		body = str(comment.get("body") or "")
		if login.endswith("[bot]"):
			continue
		if login == trusted_login and any(marker in body for marker in LEDGER_BODY_MARKERS):
			continue
		return True
	return False


def _terminal_unchanged(info: dict, labels: set[str], number: int, trusted_login: str) -> bool:
	"""A parked terminal `close` whose park label was dropped, with nothing new since (see the module docstring)."""
	if NEEDS_HUMAN_LABEL in labels:
		return False
	try:
		stop = unblock_ledger.stop_for_labels(sorted(labels), False)
	except unblock_ledger.UsageError:
		return False
	found = _newest_trusted_marker(info.get("comments"), trusted_login, VERDICT_MARKER_RE, number)
	if not found or found[1].group("verdict") != "close" or found[1].group("stop") != stop:
		return False
	closed_at = found[0]
	# Any block label applied after the verdict re-arms the item, including one
	# that was removed again; only the park's own ai:needs-human does not.
	carried = set(unblock_ledger.BLOCK_LABELS) - {NEEDS_HUMAN_LABEL}
	parked = False
	episode = None
	for event in info.get("labeled") or []:
		if not isinstance(event, dict):
			continue
		created = _time(event.get("created_at"))
		if created is None:
			continue
		if event.get("label") == NEEDS_HUMAN_LABEL and created >= closed_at:
			parked = True
		if event.get("label") in carried and (episode is None or created > episode):
			episode = created
	if not parked or episode is None or episode > closed_at:
		return False
	return not _has_new_evidence(info.get("comments"), trusted_login, closed_at)


def _heal_release_wait_pending(info: dict, labels: set[str], trusted_login: str, now: dt.datetime) -> bool:
	"""A pending heal release wait the judge would skip (issue #11007; see the module docstring)."""
	if HEAL_WAIT_LABEL not in labels:
		return False
	lib = _heal_wait_lib()
	if lib is None:
		return False
	comments = []
	for comment in info.get("comments") or []:
		if not isinstance(comment, dict):
			continue
		login = str(comment.get("login") or "")
		comments.append({
			"user": {"login": login},
			"body": comment.get("body"),
			# Unknown association: count every other login as a possible hand-off.
			"author_association": "" if login == trusted_login else "COLLABORATOR",
		})
	try:
		marker = lib.heal_release_wait_pending_marker(comments, trusted_login, now)
		if marker is None:
			return False
		decision, _strip = lib.heal_release_wait_relabel_plan([], trusted_login, marker, sorted(labels))
	except Exception:
		return False
	return decision != "released"


def _last_run_times(runs: object) -> dict[int, dt.datetime]:
	"""Newest start time of a judge run per item (cancelled and skipped runs never judged it)."""
	newest: dict[int, dt.datetime] = {}
	for run in runs if isinstance(runs, list) else []:
		if not isinstance(run, dict) or run.get("status") in ("cancelled", "skipped"):
			continue
		# GitHub reports these outcomes as status=completed with a conclusion.
		if run.get("conclusion") in ("cancelled", "skipped", "startup_failure"):
			continue
		match = RUN_NAME_RE.match(str(run.get("display_title") or run.get("name") or ""))
		created = _time(run.get("created_at"))
		if match and created and (int(match.group(1)) not in newest or created > newest[int(match.group(1))]):
			newest[int(match.group(1))] = created
	return newest


def _busy_items(runs: object, now: dt.datetime, inflight: dt.timedelta) -> set[int]:
	busy = set()
	for run in runs if isinstance(runs, list) else []:
		if not isinstance(run, dict):
			continue
		match = RUN_NAME_RE.match(str(run.get("display_title") or run.get("name") or ""))
		if not match:
			continue
		created = _time(run.get("created_at"))
		if run.get("status") in ("cancelled", "skipped"):
			continue
		# Issue #9473: a wedged queued run is never busy, not even through the
		# recency window below (UNBLOCK_JUDGE_INFLIGHT_MINUTES may exceed 24h).
		run_is_wedged = _is_wedged_queued(run, int(now.timestamp()), "unblock_scan_busy")
		status_active = run.get("status") in ACTIVE_RUN_STATES and not run_is_wedged
		if not run_is_wedged and (status_active or (created and now - created < inflight)):
			busy.add(int(match.group(1)))
	return busy


def _watchdog_entries(watchdog_items: object) -> dict[int, tuple[str, str]]:
	"""The valid `{number, kind, since}` entries of --watchdog-items-file, by number (#10796)."""
	entries: dict[int, tuple[str, str]] = {}
	for entry in watchdog_items if isinstance(watchdog_items, list) else []:
		if not isinstance(entry, dict) or not re.fullmatch(r"[1-9][0-9]{0,9}", str(entry.get("number", ""))):
			continue
		kind = entry.get("kind")
		since = entry.get("since")
		if kind not in ("issue", "pr") or _time(since) is None:
			continue
		entries.setdefault(int(str(entry["number"])), (kind, str(since)))
	return entries


def select(
	search: object,
	details: object,
	runs: object,
	failed_projects: object,
	trusted_login: str,
	now: dt.datetime,
	min_blocked: dt.timedelta,
	marker_age: dt.timedelta,
	inflight: dt.timedelta,
	limit: int,
	parked_items: object = None,
	escalated_recheck: dt.timedelta = dt.timedelta(hours=24),
	watchdog_items: object = None,
	fixup_states: object = None,
	hold_states: object = None,
) -> dict:
	# Issue #10984: no states (or the switch off) keeps the --marker-hours gate as before.
	fixup_map = fixup_states if isinstance(fixup_states, dict) and fixup_states and _fixup_closed_bypass_enabled() else {}
	# Issue #11531: the same rule for met workflow_run / pr_on_branch holds.
	hold_map = hold_states if isinstance(hold_states, dict) and hold_states and _hold_satisfied_bypass_enabled() else {}
	hold_lifted = 0
	watchdog = _watchdog_entries(watchdog_items)
	parked_set = {int(n) for n in parked_items if str(n).isdigit()} if isinstance(parked_items, list) else None
	block_labels = set(unblock_ledger.BLOCK_LABELS)
	details = details if isinstance(details, dict) else {}
	failed = {int(n) for n in (failed_projects if isinstance(failed_projects, list) else []) if str(n).isdigit()}
	busy = _busy_items(runs, now, inflight)
	last_runs = _last_run_times(runs)
	skipped: dict[str, int] = {}
	# (priority, since, number, kind, fixup, hold_kind): priority 0 is a delivered
	# fix-up wait or a met hold (issue #11531).
	candidates: list[tuple[int, dt.datetime, int, str, int | None, str | None]] = []
	# (priority, since, number): priority 0 keeps a delivered fix-up wait's status
	# while its comment history is verified (issue #10984).
	unverified: list[tuple[int, dt.datetime, int]] = []
	seen: set[int] = set()
	skip_e2e = _skip_e2e_test_items_enabled()

	def skip(reason: str) -> None:
		skipped[reason] = skipped.get(reason, 0) + 1

	items = [item for item in (search if isinstance(search, list) else []) if isinstance(item, dict)]
	known = {int(item["number"]) for item in items if str(item.get("number", "")).isdigit()}
	# A failed project the search did not return (no block label on it) is
	# still judged; its labels are unknown here, so it is a project by origin.
	# Issue #9730: a tracker whose block label was released drops out of the
	# search but stays a failed project; its body marker (same rule as the
	# poller) restores its label so the skip below still holds on later ticks.
	def _rebuilt_labels(number: int) -> list[str]:
		info = details.get(str(number))
		body = info.get("body") if isinstance(info, dict) else None
		if isinstance(body, str) and SECURITY_AUDIT_TRACKER_MARKER_RE.search(body):
			return [TRACKING_LABEL, SECURITY_AUDIT_LABEL]
		return [TRACKING_LABEL]
	items += [{"number": number, "labels": _rebuilt_labels(number), "updated_at": ""} for number in sorted(failed - known)]
	# #10796: a watchdog-routed item the search did not return (it carries no
	# block label): an issue or PR by the file's kind, aged from its `since`.
	items += [
		{"number": number, "labels": [], "pull_request": watchdog[number][0] == "pr", "updated_at": watchdog[number][1]}
		for number in sorted(set(watchdog) - known - failed)
	]
	for item in items:
		if not str(item.get("number", "")).isdigit():
			continue
		number = int(item["number"])
		if number in seen:
			continue
		seen.add(number)
		# E2E fixture issues (e.g. the clarify negative test) are blocked by design.
		if skip_e2e:
			e2e_info = details.get(str(number)) if isinstance(details.get(str(number)), dict) else None
			if E2E_TEST_TITLE_RE.search(_item_title(item, e2e_info)):
				skip("e2e_test_item")
				continue
		labels = _label_names(item)
		# Issue #9730: no failed-project exemption. A tracker must never reach the
		# judge, whose project path can give it a close verdict.
		if SECURITY_AUDIT_LABEL in labels and _security_audit_exclude_enabled():
			skip("security_audit_tracker")
			continue
		if CLOSED_LABEL in labels and number not in failed:
			skip("closed_by_judge")
			continue
		carried = labels & block_labels
		if not carried and number not in failed and number not in watchdog:
			skip("no_block_label")
			continue
		if number in busy:
			skip("judge_running")
			continue
		info = details.get(str(number)) if isinstance(details.get(str(number)), dict) else None
		since = None
		if info:
			for event in info.get("labeled") or []:
				if isinstance(event, dict) and event.get("label") in carried:
					created = _time(event.get("created_at"))
					if created and (since is None or created > since):
						since = created
		if since is None and info and not carried and number in failed:
			since = _latest_state_comment(info.get("comments"), trusted_login)
		since = since or _time(item.get("updated_at"))
		if since is None or now - since < min_blocked:
			skip("blocked_too_recently")
			continue
		if info is None:
			skip("no_details")
			continue
		# Issue #10613: an open audit hold waits for its fix issue to merge;
		# the daily audit (scripts/issue_pr_audit_items.py) resumes the item.
		audit_hold = _newest_trusted_marker(info.get("comments"), trusted_login, unblock_ledger.AUDIT_HOLD_RE, number)
		if audit_hold and not audit_hold[1].group("state"):
			skip("audit_hold")
			continue
		audit_reopened = _audit_reopened(info.get("comments"), trusted_login, number)
		# An escalated fix-up (the judge only logs reason=fixup_escalated for it):
		# one judge run per escalated_recheck, for the automation-path re-grant.
		escalated = _newest_trusted_marker(info.get("comments"), trusted_login, ESCALATED_MARKER_RE, number)
		if escalated and escalated_recheck > dt.timedelta(0) and number in last_runs and now - last_runs[number] < escalated_recheck:
			skip("fixup_escalated")
			continue
		# Parked in the needs-human digest (plan item 4a, D6): every round is
		# spent and a person decides; never re-judge it on every tick.
		# The kill switch (NEEDS_HUMAN_DIGEST_ENABLED=false) lets parked items
		# reach the judge again, whose planner then restores the legacy close.
		if (os.environ.get("NEEDS_HUMAN_DIGEST_ENABLED", "true").strip().lower() != "false"
				and not audit_reopened
				and NEEDS_HUMAN_LABEL in labels and _latest_verdict(info.get("comments"), trusted_login) == "close"
				and (parked_set is None or number in parked_set)):
			skip("parked")
			continue
		if (os.environ.get("NEEDS_HUMAN_DIGEST_ENABLED", "true").strip().lower() != "false"
				and not item.get("pull_request") and number not in failed and not audit_reopened
				and _terminal_unchanged(info, labels, number, trusted_login)):
			skip("terminal_unchanged")
			continue
		# Issue #11007: the judge skips a pending heal release wait and writes
		# no marker, so the scan holds it too instead of re-dispatching it.
		if (not item.get("pull_request") and number not in failed
				and _heal_release_wait_pending(info, labels, trusted_login, now)):
			skip("heal_release_wait")
			continue
		marker = _latest_marker(info.get("comments"), trusted_login)
		delivered = _fixup_delivered(info, number, trusted_login, fixup_map)
		# One bypassed judge run per closed fix-up: a run that started after the
		# fix-up closed but left the wait open (a failed follow-up or record step
		# in scripts/unblock_judge.sh) is retried after --marker-hours, as before.
		if delivered is not None and number in last_runs and last_runs[number] >= _time(fixup_map[str(delivered)].get("closed_at")):
			delivered = None
		held = _hold_satisfied(info, number, trusted_login, hold_map) if delivered is None and hold_map else None
		# One bypassed judge run per met hold, the same rule as for a closed fix-up.
		if held is not None and number in last_runs and last_runs[number] >= held[1]:
			held = None
		hold_kind = held[0] if held is not None else None
		if marker and now - marker < marker_age and delivered is None and held is None:
			skip("recent_verdict")
			continue
		if held is not None and marker and now - marker < marker_age:
			hold_lifted += 1
		bypassed = delivered is not None or held is not None
		if info.get("history_incomplete"):
			unverified.append((0 if bypassed else 1, since, number))
			skip("unverified_marker_history")
			continue
		if TRACKING_LABEL in labels or number in failed:
			kind = "project"
		elif item.get("pull_request"):
			kind = "pr"
		else:
			kind = "issue"
		candidates.append((0 if bypassed else 1, since, number, kind, delivered, hold_kind))
	candidates.sort()
	# A running judge owns this scan's dispatch slot until it finishes.
	active_judge = any(
		isinstance(run, dict)
		and RUN_NAME_RE.match(str(run.get("display_title") or run.get("name") or ""))
		and run.get("status") in ACTIVE_RUN_STATES
		and not _is_wedged_queued(run, int(now.timestamp()), "unblock_scan_active_judge")
		for run in (runs if isinstance(runs, list) else [])
	)
	effective_limit = 0 if active_judge else min(limit, 1)
	chosen = candidates[:effective_limit]
	verify_history = None
	# A delivered fix-up wait is not pre-empted by an unverified history check,
	# and a delivered item whose history is incomplete is verified ahead of the
	# oldest-first queue (issue #10984): the rotation picks among delivered
	# unverified items first.
	if effective_limit and unverified and (not chosen or (chosen[0][0] != 0 and min(unverified) < chosen[0][:3])):
		verify_pool = sorted(pending for pending in unverified if pending[0] == min(unverified)[0])
		verify_history = verify_pool[int(now.timestamp() // 300) % len(verify_pool)][2]
		chosen = []
	if len(candidates) > effective_limit:
		reason = "judge_running" if active_judge else "over_tick_cap"
		skipped[reason] = skipped.get(reason, 0) + len(candidates) - effective_limit
	dispatch = []
	for _, _, number, kind, fixup, hold_kind in chosen:
		entry: dict = {"item": number, "kind": kind}
		if fixup is not None:
			entry["fixup_closed"] = fixup
		if hold_kind is not None:
			entry["hold_satisfied"] = hold_kind
		dispatch.append(entry)
	result = {"dispatch": dispatch, "skipped": skipped, "verify_history": verify_history}
	if hold_map:
		result["hold_satisfied"] = hold_lifted
	return result


def build_parser() -> argparse.ArgumentParser:
	parser = _Parser(description=__doc__.splitlines()[0])
	sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
	cmd = sub.add_parser("select")
	cmd.add_argument("--search-file", required=True)
	cmd.add_argument("--details-file", required=True)
	cmd.add_argument("--runs-file", required=True)
	cmd.add_argument("--failed-projects-file")
	cmd.add_argument("--parked-items-file")
	cmd.add_argument("--fixup-states-file")
	cmd.add_argument("--hold-states-file")
	cmd.add_argument("--watchdog-items-file")
	cmd.add_argument("--trusted-login", required=True)
	cmd.add_argument("--now", required=True)
	cmd.add_argument("--min-blocked-minutes", type=int, default=30)
	cmd.add_argument("--marker-hours", type=int, default=6)
	cmd.add_argument("--inflight-minutes", type=int, default=60)
	cmd.add_argument("--escalated-recheck-hours", type=int, default=24)
	cmd.add_argument("--max", type=int, default=5)
	refs = sub.add_parser("hold-refs")
	refs.add_argument("--details-file", required=True)
	refs.add_argument("--trusted-login", required=True)
	# Optional together: leave out holds whose --marker-hours gate is already open.
	refs.add_argument("--now")
	refs.add_argument("--marker-hours", type=int)
	return parser


def run(argv: list[str] | None = None) -> dict:
	args = build_parser().parse_args(argv)
	if not unblock_ledger.LOGIN_RE.match(args.trusted_login):
		raise UsageError(f"--trusted-login is not a GitHub login: {args.trusted_login!r}")
	if args.command == "hold-refs":
		gate_open_at = None
		if args.now is not None or args.marker_hours is not None:
			refs_now = _time(args.now)
			if refs_now is None or args.marker_hours is None or args.marker_hours < 0:
				raise UsageError("hold-refs: --now (ISO 8601) and a non-negative --marker-hours go together")
			gate_open_at = refs_now - dt.timedelta(hours=args.marker_hours)
		return hold_refs(_read_json(args.details_file, "--details-file", {}), args.trusted_login, gate_open_at)
	now = _time(args.now)
	if now is None:
		raise UsageError(f"--now is not an ISO 8601 time: {args.now!r}")
	for name in ("min_blocked_minutes", "marker_hours", "inflight_minutes", "escalated_recheck_hours", "max"):
		if getattr(args, name) < 0:
			raise UsageError(f"--{name.replace('_', '-')} must not be negative")
	search = _read_json(args.search_file, "--search-file", [])
	if isinstance(search, dict):
		search = search.get("items", [])
	runs = _read_json(args.runs_file, "--runs-file", [])
	if isinstance(runs, dict):
		runs = runs.get("workflow_runs", [])
	# Issue #10984: advisory input, so an unreadable file fails open to `{}`.
	try:
		fixup_states = _read_json(args.fixup_states_file, "--fixup-states-file", {})
	except InputError as exc:
		print(f"UNBLOCK_SCAN warning=fixup_states_unreadable detail={str(exc)[:200]!r}", file=sys.stderr)
		fixup_states = {}
	if not isinstance(fixup_states, dict):
		print("UNBLOCK_SCAN warning=fixup_states_not_object", file=sys.stderr)
		fixup_states = {}
	# Issue #11531: advisory too, so an unreadable file fails open to `{}`.
	try:
		hold_states = _read_json(args.hold_states_file, "--hold-states-file", {})
	except InputError as exc:
		print(f"UNBLOCK_SCAN warning=hold_states_unreadable detail={str(exc)[:200]!r}", file=sys.stderr)
		hold_states = {}
	if not isinstance(hold_states, dict):
		print("UNBLOCK_SCAN warning=hold_states_not_object", file=sys.stderr)
		hold_states = {}
	return select(
		search,
		_read_json(args.details_file, "--details-file", {}),
		runs,
		_read_json(args.failed_projects_file, "--failed-projects-file", []),
		args.trusted_login,
		now,
		dt.timedelta(minutes=args.min_blocked_minutes),
		dt.timedelta(hours=args.marker_hours),
		dt.timedelta(minutes=args.inflight_minutes),
		args.max,
		_read_json(args.parked_items_file, "--parked-items-file", None),
		dt.timedelta(hours=args.escalated_recheck_hours),
		_read_json(args.watchdog_items_file, "--watchdog-items-file", None),
		fixup_states=fixup_states,
		hold_states=hold_states,
	)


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
