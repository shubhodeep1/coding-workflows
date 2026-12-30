#!/usr/bin/env python3
"""Pipeline watchdog (issue #10796): scripts/pipeline_watchdog.py and its poller wiring."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "pipeline_watchdog.py"
POLLER = ROOT / "scripts" / "orchestrate_poll_process.sh"
POLL_WORKFLOW = ROOT / ".github" / "workflows" / "orchestrate_poll.yml"

SPEC = importlib.util.spec_from_file_location("pipeline_watchdog", SCRIPT)
wd = importlib.util.module_from_spec(SPEC)
sys.modules["pipeline_watchdog"] = wd
SPEC.loader.exec_module(wd)

BOT = "pipeline-bot"
NOW = dt.datetime(2026, 12, 6, 12, 0, tzinfo=dt.timezone.utc)
HEAD = "a" * 40


def _iso(hours_ago: float) -> str:
	return (NOW - dt.timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _issue(number: int, labels: list[str] | None = None, created_hours_ago: float = 3, assoc: str = "OWNER",
	login: str = "alice", title: str = "Add a thing", pr: bool = False, draft: bool = False) -> dict:
	return {"number": number, "title": title, "labels": labels or [], "is_pr": pr, "draft": draft,
		"author_login": login, "author_association": assoc, "created_at": _iso(created_hours_ago), "updated_at": _iso(created_hours_ago)}


def _comment(body: str, hours_ago: float, login: str = BOT, association: str | None = None, author_type: str | None = None,
	cid: int | None = None) -> dict:
	comment = {"login": login, "body": body, "created_at": _iso(hours_ago)}
	# The GraphQL author type, association and id (issue #11780), only when given.
	for key, value in (("association", association), ("author_type", author_type), ("id", cid)):
		if value is not None:
			comment[key] = value
	return comment


def _pr_info(merge_state: str = "CLEAN", auto_merge_hours_ago: float | None = None, checks: list[dict] | None = None,
	comments: list[dict] | None = None, cross_repo: bool = False, head: str = HEAD) -> dict:
	return {"labeled": [], "comments": comments or [], "pr": {
		"head": head, "draft": False, "cross_repo": cross_repo, "merge_state": merge_state,
		"auto_merge_enabled_at": _iso(auto_merge_hours_ago) if auto_merge_hours_ago is not None else None,
		"checks": checks or []}}


def _run(name: str, conclusion: str, hours_ago: float, **extra) -> dict:
	# A real tagged run: workflow name plus the exact ` [issue:N]` / ` [pr:N]` suffix.
	base = re.sub(r" \[(?:issue|pr):[0-9]+\]$", "", name)
	return dict({"id": 1, "name": base, "display_title": name, "event": "issues", "status": "completed", "conclusion": conclusion,
		"created_at": _iso(hours_ago), "updated_at": _iso(hours_ago - 0.1), "head_sha": "", "path": "", "pull_requests": []}, **extra)


def _classify(items, details=None, runs=None, active=None, state=None, config=None) -> dict:
	return wd.classify(items, details or {}, runs or [], active or [], state or {}, BOT, NOW, config or {})


def _only(result: dict) -> dict:
	assert len(result["items"]) == 1, result
	return result["items"][0]


# --- kind 1 -------------------------------------------------------------------

def test_kind1_trusted_issue_that_never_entered_the_pipeline_is_enrolled() -> None:
	entry = _only(_classify([_issue(5)], {"5": {"labeled": [], "comments": []}}))
	assert (entry["kind"], entry["waits_on"], entry["route"], entry["reason"]) == (1, "pipeline", "enroll_no_labels", "never_entered")
	assert entry["fp"] == wd.fingerprint(1, "never_entered", "no_labels")
	# An engine label alone does not count as a pipeline label.
	assert _only(_classify([_issue(5, ["ai:engine-claude"])], {"5": {"labeled": [], "comments": []}}))["kind"] == 1


def test_kind1_negatives() -> None:
	details = {"5": {"labeled": [], "comments": []}}
	# A clarify run of any conclusion (skipped included) means the issue entered the pipeline.
	assert _classify([_issue(5)], details, [_run("AI Clarify [issue:5]", "skipped", 2)])["skipped"] == {"clarify_ran": 1}
	# Outside the lookback window (Q2:A) and younger than the threshold.
	assert _classify([_issue(5, created_hours_ago=80)], details)["skipped"] == {"outside_lookback": 1}
	assert _classify([_issue(5, created_hours_ago=0.5)], details)["skipped"] == {"within_budget": 1}
	# A phase label means the standalone ladder already owns it.
	assert _classify([_issue(5, ["ai:planning"])], details)["skipped"] == {"not_stalled": 1}
	# Untrusted author: never enrolled (D4); with an engine label listed for a person.
	assert _classify([_issue(5, assoc="NONE")], details)["skipped"] == {"untrusted_author": 1}
	person = _only(_classify([_issue(5, ["ai:codex"], assoc="NONE")], details))
	assert (person["kind"], person["waits_on"], person["route"], person["reason"]) == (6, "person", "none", "untrusted_author_engine_label")
	# A trusted stall-state marker means it is already enrolled; a forged one does not.
	marked = {"5": {"labeled": [], "comments": [_comment("<!-- AI_STANDALONE_STALL_STATE_V1\n{}\nAI_STANDALONE_STALL_STATE_V1 -->", 1)]}}
	assert _classify([_issue(5)], marked)["skipped"] == {"stall_marker_present": 1}
	forged = {"5": {"labeled": [], "comments": [_comment("<!-- AI_STANDALONE_STALL_STATE_V1", 1, login="mallory")]}}
	assert _only(_classify([_issue(5)], forged))["kind"] == 1
	# No details: fail closed.
	assert _classify([_issue(5)], {})["skipped"] == {"no_details": 1}


def test_kind1_incomplete_runs_window_fails_closed() -> None:
	details = {"5": {"labeled": [], "comments": []}}
	runs = [_run("Something else", "success", 1)]
	assert _classify([_issue(5, created_hours_ago=3)], details, runs, config={"runs_truncated": True})["skipped"] == {"runs_window_incomplete": 1}
	# An issue created after the oldest listed run is still covered.
	assert _only(_classify([_issue(5, created_hours_ago=3)], details, [_run("x", "success", 4)], config={"runs_truncated": True}))["kind"] == 1


# --- exclusions -----------------------------------------------------------------

def test_trackers_managed_e2e_owner_holds_and_active_items_never_count() -> None:
	details = {str(n): {"labeled": [], "comments": []} for n in range(1, 20)}
	items = [_issue(1, [label]) for label in sorted(wd.TRACKER_LABELS)]
	items += [_issue(10, ["ai:orchestrator-managed"]), _issue(11, title="[E2E Smoke Test] x"),
		_issue(12, title="[skip ai] later"), _issue(13, pr=True, draft=True), _issue(14)]
	numbers = iter(range(1, 20))
	for item in items[:len(wd.TRACKER_LABELS)]:
		item["number"] = next(numbers)
	result = _classify(items, details, active=[14])
	assert result["items"] == []
	assert result["skipped"] == {"tracker": 5, "orchestrator_managed": 1, "e2e_test_item": 1, "owner_hold": 2, "active_run": 1}


def test_block_labels_stay_with_the_unblock_scan() -> None:
	assert wd.BLOCK_LABELS == tuple(json.loads(subprocess.run([sys.executable, str(ROOT / "scripts" / "unblock_ledger.py"), "labels"],
		capture_output=True, text=True, check=True).stdout)["labels"])
	assert _classify([_issue(5, ["ai:plan-failed"])], {"5": {"labeled": [], "comments": []}})["skipped"] == {"unblock_scan_owns": 1}


def test_e2e_pattern_matches_the_unblock_scan() -> None:
	text = (ROOT / "scripts" / "unblock_scan.py").read_text(encoding="utf-8")
	assert f'E2E_TEST_TITLE_RE = re.compile(r"{wd.E2E_TEST_TITLE_RE.pattern}", re.IGNORECASE)' in text


# --- kind 2 -------------------------------------------------------------------

def test_kind2_dedicated_phase_past_its_budget_routes_to_the_judge() -> None:
	info = {"labeled": [{"label": "ai:validating", "created_at": _iso(7)}], "comments": []}
	entry = _only(_classify([_issue(5, ["ai:validating"], created_hours_ago=10)], {"5": info}))
	assert (entry["kind"], entry["route"], entry["phase"], entry["reason"]) == (2, "unblock_route", "ai:validating", "phase_budget_exceeded")
	assert entry["age_minutes"] == 420 and entry["since"] == _iso(7)
	young = {"labeled": [{"label": "ai:validating", "created_at": _iso(2)}], "comments": []}
	assert _classify([_issue(5, ["ai:validating"])], {"5": young})["skipped"] == {"within_budget": 1}
	# waiting-on-dependency is off by default; a missing labeled event fails closed.
	dependency = _only(_classify([_issue(5, ["ai:waiting-on-dependency"])], {"5": info}))
	assert (dependency["kind"], dependency["waits_on"], dependency["route"], dependency["reason"]) == (6, "time", "none", "waiting_dependency")
	assert _classify([_issue(5, ["ai:security-pass"])], {"5": {"labeled": [], "comments": []}})["skipped"] == {"phase_age_unknown": 1}
	impl = {"labeled": [{"label": "ai:implementation-failed", "created_at": _iso(3)}], "comments": []}
	assert _only(_classify([_issue(5, ["ai:implementation-failed"])], {"5": impl}))["kind"] == 2


# --- kind 3 -------------------------------------------------------------------

def test_kind3_fun_token_909_auto_merge_behind_gets_update_branch() -> None:
	# fun-token-multi-chain#909: auto-merge on, workflow-integrity failing, BEHIND.
	checks = [{"name": "workflow-integrity", "required": True, "status": "COMPLETED", "conclusion": "FAILURE"}]
	entry = _only(_classify([_issue(909, pr=True, created_hours_ago=10)], {"909": _pr_info("BEHIND", 5, checks)}))
	assert (entry["kind"], entry["route"], entry["reason"], entry["head"]) == (3, "update_branch", "automerge_behind", HEAD)
	assert _classify([_issue(909, pr=True)], {"909": _pr_info("BEHIND", 5, checks, cross_repo=True)})["skipped"] == {"cross_repository": 1}


def test_kind3_blocked_states() -> None:
	failed = [{"name": "ci", "required": True, "status": "COMPLETED", "conclusion": "TIMED_OUT"}]
	pending = [{"name": "ci", "required": True, "status": "QUEUED", "conclusion": None}]
	green = [{"name": "ci", "required": True, "status": "COMPLETED", "conclusion": "SUCCESS"},
		{"name": "lint", "required": False, "status": "COMPLETED", "conclusion": "FAILURE"}]
	pr = [_issue(7, pr=True)]
	assert _only(_classify(pr, {"7": _pr_info("BLOCKED", 3, failed)}))["reason"] == "required_check_failed"
	assert _only(_classify(pr, {"7": _pr_info("BLOCKED", 3, pending)}))["reason"] == "required_check_missing"
	# A required check that is running is a run in progress, never a stall.
	running = [{"name": "ci", "required": True, "status": "IN_PROGRESS", "conclusion": None}]
	assert _classify(pr, {"7": _pr_info("BLOCKED", 3, running)})["skipped"] == {"checks_running": 1}
	# No required context reported: possibly an approval wait, never a pipeline stall.
	assert _classify(pr, {"7": _pr_info("BLOCKED", 3, [])})["skipped"] == {"blocked_other": 1}
	# A pending check aged from its own start: a fresh push is not missing yet.
	restarted = [dict(pending[0], started_at=_iso(0.5))]
	assert _classify(pr, {"7": _pr_info("BLOCKED", 3, restarted)})["skipped"] == {"checks_running": 1}
	assert _classify(pr, {"7": _pr_info("BLOCKED", 3, green)})["skipped"] == {"blocked_other": 1}
	assert _classify(pr, {"7": _pr_info("DIRTY", 3)})["skipped"] == {"conflict_sweep_owns": 1}
	assert _classify(pr, {"7": _pr_info("UNKNOWN", 3)})["skipped"] == {"merge_state_unknown": 1}
	# Within the auto-merge budget: not stalled.
	assert _classify(pr, {"7": _pr_info("BLOCKED", 1, failed)})["skipped"] == {"not_stalled": 1}


# --- kind 4 -------------------------------------------------------------------

def test_kind4_capped_head_from_10754_routes_to_the_judge() -> None:
	cap = f"Review capped.\n<!-- review-autofix-failure-cap:v1 head={HEAD} fp=0123 reason=same_failure count=3 -->"
	entry = _only(_classify([_issue(8, pr=True)], {"8": _pr_info(comments=[_comment(cap, 3)])}))
	assert (entry["kind"], entry["route"], entry["reason"]) == (4, "unblock_route", "capped_head")
	# A newer push (other head), a forged marker or a fresh marker do not count.
	assert _classify([_issue(8, pr=True)], {"8": _pr_info(comments=[_comment(cap, 3)], head="b" * 40)})["skipped"] == {"not_stalled": 1}
	assert _classify([_issue(8, pr=True)], {"8": _pr_info(comments=[_comment(cap, 3, login="mallory")])})["skipped"] == {"not_stalled": 1}
	assert _classify([_issue(8, pr=True)], {"8": _pr_info(comments=[_comment(cap, 1)])})["skipped"] == {"not_stalled": 1}


# --- kind 5 -------------------------------------------------------------------

def test_kind5_failed_run_without_a_label_gets_the_existing_failure_label() -> None:
	details = {"5": {"labeled": [{"label": "ai:planning", "created_at": _iso(5)}], "comments": []}}
	runs = [_run("Internal: AI Plan [issue:5]", "failure", 2)]
	entry = _only(_classify([_issue(5, ["ai:planning"], created_hours_ago=6)], details, runs))
	assert (entry["kind"], entry["route"], entry["label"], entry["reason"]) == (5, "add_failure_label", "ai:plan-failed", "plan_run_failure")
	impl = _only(_classify([_issue(5, ["ai:implementing"], created_hours_ago=6)], details, [_run("AI Implement [issue:5]", "timed_out", 2)]))
	assert impl["label"] == "ai:implementation-failed"
	# A newer success, a skipped run, a label change after the run, and the grace period all hold it.
	newer = runs + [_run("Internal: AI Plan [issue:5]", "success", 1)]
	assert _classify([_issue(5, ["ai:planning"], created_hours_ago=6)], details, newer)["skipped"] == {"not_stalled": 1}
	assert _classify([_issue(5, ["ai:planning"], created_hours_ago=6)], details, [_run("AI Plan [issue:5]", "skipped", 2)])["skipped"] == {"not_stalled": 1}
	relabeled = {"5": {"labeled": [{"label": "ai:awaiting-approval", "created_at": _iso(1)}], "comments": []}}
	assert _classify([_issue(5, ["ai:awaiting-approval"], created_hours_ago=6)], relabeled, runs)["skipped"] == {"not_stalled": 1}
	assert _classify([_issue(5, ["ai:planning"], created_hours_ago=6)], details, [_run("AI Plan [issue:5]", "failure", 0.3)])["skipped"] == {"not_stalled": 1}


def test_kind5_review_run_matches_by_pr_number_or_head() -> None:
	run = _run("AI Review [pr:9]", "cancelled", 2, head_sha=HEAD)
	entry = _only(_classify([_issue(9, pr=True)], {"9": _pr_info()}, [run]))
	assert (entry["kind"], entry["label"]) == (5, "ai:review-autofix-failed")
	by_head = _run("Review & Autofix", "failure", 2, head_sha=HEAD, path=".github/workflows/review_autofix.yml")
	assert _only(_classify([_issue(9, pr=True)], {"9": _pr_info()}, [by_head]))["kind"] == 5
	# A run on an older head (superseded by a push) is ignored.
	stale = _run("AI Review [pr:9]", "cancelled", 2, head_sha="c" * 40)
	assert _classify([_issue(9, pr=True)], {"9": _pr_info()}, [stale])["skipped"] == {"not_stalled": 1}


# --- kind 6 -------------------------------------------------------------------

def test_kind6_person_release_and_time_waits_are_listed_never_routed() -> None:
	info = {"labeled": [{"label": "ai:needs-human", "created_at": _iso(4)}], "comments": []}
	entry = _only(_classify([_issue(5, ["ai:needs-human"])], {"5": info}))
	assert (entry["kind"], entry["waits_on"], entry["route"], entry["age_minutes"]) == (6, "person", "none", 240)
	blocked = {"labeled": [], "comments": [_comment("Implementation blocked: human input required.", 2)]}
	assert _only(_classify([_issue(5, ["ai:blocked"])], {"5": blocked}))["reason"] == "human_input_required"
	release = {"labeled": [], "comments": [_comment("Plan waits.\nWAITING: release=v2", 2)]}
	assert _only(_classify([_issue(5, ["ai:planning"])], {"5": release}))["waits_on"] == "release"
	time_wait = {"labeled": [], "comments": [_comment("WAITING: pr=12", 2)]}
	assert _only(_classify([_issue(5, ["ai:planning"])], {"5": time_wait}))["waits_on"] == "time"
	forged = {"labeled": [], "comments": [_comment("WAITING: release=v2", 2, login="mallory")]}
	assert _classify([_issue(5, ["ai:planning"])], {"5": forged})["items"] == []
	result = _classify([_issue(5, ["ai:needs-human"])], {"5": info})
	assert result["counts"]["person"] == 1 and result["counts"]["routed"] == 0


# --- kind 7 and state ------------------------------------------------------------

def _state_for(item: int, fp: str, attempts: int, last_hours_ago: float, heal_sent: bool = False) -> dict:
	return {"schema": wd.STATE_SCHEMA, "items": {f"{item}:{fp}": {"attempts": attempts, "first_ts": _iso(20),
		"last_ts": _iso(last_hours_ago), "heal_sent": heal_sent, "history": [{"route": "update_branch", "ts": _iso(last_hours_ago)}]}}}


def test_kind7_hands_off_to_heal_after_the_attempt_cap_once() -> None:
	items = [_issue(909, pr=True)]
	details = {"909": _pr_info("BEHIND", 10)}
	fp = wd.fingerprint(3, "automerge_behind", "none")
	entry = _only(_classify(items, details, state=_state_for(909, fp, 2, 3)))
	assert (entry["kind"], entry["stalled_kind"], entry["route"], entry["fp"]) == (7, 3, "heal_report", fp)
	assert entry["history"] == [{"route": "update_branch", "ts": _iso(3)}]
	# Recently routed: wait one budget. Heal already sent: never again.
	assert _only(_classify(items, details, state=_state_for(909, fp, 2, 1)))["route"] == "none"
	assert _only(_classify(items, details, state=_state_for(909, fp, 2, 3, heal_sent=True)))["route"] == "none"
	# Under the cap: route again.
	assert _only(_classify(items, details, state=_state_for(909, fp, 1, 3)))["route"] == "update_branch"
	# A corrupt or foreign state is ignored.
	assert _only(_classify(items, details, state={"schema": "other", "items": {}}))["route"] == "update_branch"


def test_fingerprint_holds_no_item_number() -> None:
	first = _only(_classify([_issue(5, ["ai:validating"])], {"5": {"labeled": [{"label": "ai:validating", "created_at": _iso(7)}], "comments": []}}))
	second = _only(_classify([_issue(6, ["ai:validating"])], {"6": {"labeled": [{"label": "ai:validating", "created_at": _iso(7)}], "comments": []}}))
	assert first["fp"] == second["fp"] and re.fullmatch(r"[0-9a-f]{12}", first["fp"])


def test_record_counts_attempts_marks_heal_and_prunes(tmp_path: Path) -> None:
	state = wd.record({}, NOW, [{"item": 5, "fp": "0123456789ab", "kind": 3, "route": "update_branch", "outcome": "ok"},
		{"item": 6, "fp": "0123456789ab", "kind": 3, "route": "update_branch", "outcome": "failed"},
		{"item": 7, "fp": "0123456789ab", "kind": 3, "route": "update_branch", "outcome": "skip"}])
	# A failed write counts as an attempt; a no-write skip is not recorded.
	assert state["items"]["5:0123456789ab"]["attempts"] == 1 and state["items"]["6:0123456789ab"]["attempts"] == 1
	assert "7:0123456789ab" not in state["items"]
	state = wd.record(state, NOW, [{"item": 5, "fp": "0123456789ab", "kind": 7, "route": "heal_report", "outcome": "ok"}],
		[{"item": 9, "waits_on": "person", "reason": "needs_human", "age_minutes": 30}], [{"number": 5}])
	assert state["items"]["5:0123456789ab"]["heal_sent"] is True and state["items"]["5:0123456789ab"]["attempts"] == 1
	assert state["needs_action"] == [{"item": 9, "waits_on": "person", "reason": "needs_human", "age_minutes": 30}]
	assert wd.record(state, NOW, [], [], [{"number": 6}])["items"] == {}
	# CLI: a corrupt state file is reset, never fatal.
	path = tmp_path / "state.json"
	path.write_text("{not json", encoding="utf-8")
	routed = tmp_path / "routed.json"
	routed.write_text(json.dumps([{"item": 5, "fp": "0123456789ab", "kind": 2, "route": "unblock_route", "outcome": "ok"}]), encoding="utf-8")
	result = subprocess.run([sys.executable, str(SCRIPT), "record", "--state-file", str(path), "--now", "2026-12-06T12:00:00Z",
		"--routed-file", str(routed)], capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stdout
	assert json.loads(path.read_text(encoding="utf-8"))["items"]["5:0123456789ab"]["attempts"] == 1


def test_render_marker_round_trips_with_the_ledger_regex() -> None:
	ledger_spec = importlib.util.spec_from_file_location("unblock_ledger_wd", ROOT / "scripts" / "unblock_ledger.py")
	ledger = importlib.util.module_from_spec(ledger_spec)
	ledger_spec.loader.exec_module(ledger)
	marker = wd.render_marker(909, 3, "required_check_missing", "0123456789ab", HEAD)
	match = ledger.WATCHDOG_ROUTE_MARKER_RE.match(marker)
	assert match and match.group("item") == "909" and match.group("head") == HEAD
	assert ledger.WATCHDOG_ROUTE_MARKER_RE.match(wd.render_marker(5, 2, "phase_budget_exceeded", "0123456789ab"))
	for bad in ((0, 2, "x", "0123456789ab"), (5, 8, "x", "0123456789ab"), (5, 2, "Bad Reason", "0123456789ab"), (5, 2, "x", "xyz")):
		try:
			wd.render_marker(*bad)
		except wd.UsageError:
			continue
		raise AssertionError(bad)


def test_cli_classify_and_bad_arguments(tmp_path: Path) -> None:
	(tmp_path / "open.json").write_text(json.dumps([_issue(5)]), encoding="utf-8")
	(tmp_path / "details.json").write_text(json.dumps({"5": {"labeled": [], "comments": []}}), encoding="utf-8")
	(tmp_path / "runs.json").write_text(json.dumps({"workflow_runs": []}), encoding="utf-8")
	created = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
	item = dict(_issue(5), created_at=created)
	(tmp_path / "open.json").write_text(json.dumps([item]), encoding="utf-8")
	now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
	base = [sys.executable, str(SCRIPT), "classify", "--open-items-file", str(tmp_path / "open.json"), "--details-file", str(tmp_path / "details.json"),
		"--runs-file", str(tmp_path / "runs.json"), "--state-file", str(tmp_path / "missing.json"), "--trusted-login", BOT, "--now", now]
	result = subprocess.run(base, capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stdout
	assert json.loads(result.stdout)["items"][0]["route"] == "enroll_no_labels"
	assert subprocess.run(base[:-4] + ["--trusted-login", "bad login", "--now", now], capture_output=True, text=True, check=False).returncode == 1
	assert subprocess.run(base + ["--config-json", "{"], capture_output=True, text=True, check=False).returncode == 1


# --- poller and workflow wiring -----------------------------------------------------

def _function(text: str, name: str) -> str:
	start = text.index(f"{name}() {{")
	return text[start:text.index("\n}\n", start)]


def test_poller_runs_the_watchdog_inside_standalone_recovery_before_the_switch() -> None:
	text = POLLER.read_text(encoding="utf-8")
	body = _function(text, "run_standalone_stall_recovery")
	call = body.index('run_pipeline_watchdog || echo "PIPELINE_WATCHDOG outcome=skip reason=error rc=$?"')
	assert call < body.index('if [ "${ENABLE_STANDALONE_STALL_RECOVERY}" != "true" ]; then')
	assert text.count("run_pipeline_watchdog || echo") == 2
	# Idle ticks without standalone recovery run it before the sweep-only scan.
	sweep = text[text.index('if _is_truthy "${UNBLOCK_SCAN_SWEEP_ONLY:-false}"; then'):]
	assert sweep.index('[ "${ENABLE_STANDALONE_STALL_RECOVERY:-true}" != "true" ]') < sweep.index("run_unblock_scan ||")
	# Enrolled issues join the candidates and pass the no-label skip.
	assert '<(printf \'%s\\n\' "${_pw_enrolled:-[]}")' in body
	assert '[ "${has_marker}" -eq 0 ] && ! _pipeline_watchdog_enrolled "${issue_num}"; then' in body
	# The ladder end reports once to heal intake (kind 7, second trigger), only
	# from the verified escalation branch, latched and inside the tick cap.
	verified = body.index('if has_label "${escalated_labels}" "ai:needs-human"; then')
	call = body.index('pipeline_watchdog_ladder_heal "${issue_num}" "${phase:-none}" "${recovery_count:-0}"')
	assert verified < call < body.index("could not verify ai:needs-human label", verified)
	ladder = _function(text, "pipeline_watchdog_ladder_heal")
	assert 'PIPELINE_WATCHDOG_TICK_WRITES:-0}" -ge "${cap}"' in ladder and "heal_sent == true" in ladder
	assert 'pipeline_watchdog_heal_report "${issue_num}" "issue" 7 "ladder_exhausted"' in ladder


def test_poller_switches_defaults_and_fail_open() -> None:
	text = POLLER.read_text(encoding="utf-8")
	for name, default in (("PIPELINE_WATCHDOG_ENABLED", "true"), ("PIPELINE_WATCHDOG_DRY_RUN", "false"),
			("PIPELINE_WATCHDOG_MAX_ACTIONS_PER_TICK", "5"), ("PIPELINE_WATCHDOG_ROUTE_ATTEMPTS_MAX", "2"),
			("PIPELINE_WATCHDOG_NO_LABELS_LOOKBACK_HOURS", "72")):
		assert f'{name}="${{{name}:-{default}}}"' in text
	body = _function(text, "run_pipeline_watchdog")
	assert 'echo "PIPELINE_WATCHDOG outcome=skip reason=disabled"' in body
	assert body.index("reason=disabled") < body.index("gh_retry")
	assert 'outcome=dry_run reason=${reason}' in body
	for reason in ("open_items_failed", "runs_failed", "details_failed", "classify_failed", "support_missing"):
		assert f"PIPELINE_WATCHDOG outcome=skip reason={reason}" in body
	assert 'PIPELINE_WATCHDOG outcome=\\($outcome) items=\\($c.items) pipeline=\\($c.pipeline) person=\\($c.person)' in body
	assert "PIPELINE_WATCHDOG_ROUTE item=${item} kind=${kind} route=${route} age_minutes=${age}" in body
	assert '-X PUT -f expected_head_sha="${head}"' in body
	assert 'printf \'[]\' > "${UNBLOCK_WATCHDOG_ITEMS_FILE}"' in body


def test_api_budget_per_tick() -> None:
	body = _function(POLLER.read_text(encoding="utf-8"), "run_pipeline_watchdog")
	# One open-issue listing loop, one runs listing loop, one GraphQL call per 25 candidates.
	assert body.count('"repos/${GITHUB_REPOSITORY}/issues?state=open&per_page=100&page=${page}"') == 1
	assert body.count("actions/runs?status=completed&created=>=${since_iso}&per_page=100&page=${page}") == 1
	assert body.count("gh api graphql") == 1
	assert "for ((i = 0; i < count; i += 25)); do" in body
	assert "for ((page = 1; page <= max_pages; page++)); do" in body
	assert "for ((page = 1; page <= runs_max_pages; page++)); do" in body
	assert 'if [ "${applied}" -ge "${max_actions}" ]; then' in body


def test_heal_report_requires_identity_and_never_retries() -> None:
	body = _function(POLLER.read_text(encoding="utf-8"), "pipeline_watchdog_heal_report")
	assert "build-stall-payload" in body and "request-report-identity" in body and "wrap-dispatch" in body
	assert 'outcome=skip reason=identity_unavailable' in body
	assert 'GH_RETRY_MAX_ATTEMPTS=1 gh_retry gh api -X POST "repos/${PIPELINE_WATCHDOG_HEAL_REPO}/dispatches"' in body
	assert "umask 077" in body


def test_unblock_scan_reads_the_watchdog_items() -> None:
	body = _function(POLLER.read_text(encoding="utf-8"), "run_unblock_scan")
	assert '"${UNBLOCK_WATCHDOG_ITEMS_FILE:-/nonexistent}" > "${work_dir}/watchdog.json"' in body
	assert body.count('${watchdog_args[@]+"${watchdog_args[@]}"}') == 2
	assert "--slurpfile watchdog" in body


def test_workflow_stages_the_helper_and_passes_the_knobs() -> None:
	text = POLL_WORKFLOW.read_text(encoding="utf-8")
	assert "scripts/orphan_fixup_close.py scripts/pipeline_watchdog.py; do" in text
	for name, default in (("PIPELINE_WATCHDOG_ENABLED", "true"), ("PIPELINE_WATCHDOG_DRY_RUN", "false"),
			("PIPELINE_WATCHDOG_MAX_ACTIONS_PER_TICK", "5"), ("PIPELINE_WATCHDOG_HEAL_REPO", "shubhodeep1/coding-workflows")):
		assert text.count(f"{name}: ${{{{ vars.{name} || '{default}' }}}}") == 3
	yaml.safe_load(text)
	assert len(text.encode("utf-8")) < 480_000


# --- review fixes (#10796 autofix) ----------------------------------------------

def test_forged_run_titles_never_link_to_an_item() -> None:
	details = {"5": {"labeled": [], "comments": []}}
	# A pull_request run titled like a clarify run does not count as one.
	forged = dict(_run("AI Clarify [issue:5]", "success", 2), event="pull_request")
	assert _only(_classify([_issue(5)], details, [forged]))["kind"] == 1
	# Nor does a tag embedded in a longer title.
	embedded = dict(_run("x", "success", 2), name="CI", display_title="fix AI Clarify [issue:5]")
	assert _only(_classify([_issue(5)], details, [embedded]))["kind"] == 1
	# A failed run under a forged title never labels the issue.
	plan = {"5": {"labeled": [{"label": "ai:planning", "created_at": _iso(5)}], "comments": []}}
	forged_plan = dict(_run("AI Plan [issue:5]", "failure", 2), event="push")
	assert _classify([_issue(5, ["ai:planning"], created_hours_ago=6)], plan, [forged_plan])["skipped"] == {"not_stalled": 1}


def test_real_review_runs_are_seen() -> None:
	# PR-event runs of the shipped callers carry the PR title and the caller path.
	for path in (".github/workflows/internal-review.yml", ".github/workflows/ai-review.yml"):
		run = _run("Fix the thing", "failure", 2, head_sha=HEAD, path=path, event="pull_request", pull_requests=[{"number": 9}])
		assert _only(_classify([_issue(9, pr=True)], {"9": _pr_info()}, [run]))["label"] == "ai:review-autofix-failed"
	# A dispatched review runs on the default branch's SHA: nothing binds it to
	# the PR's current head, so it never labels the PR (fail closed).
	dispatched = _run("AI Review & Autofix [pr:9]", "failure", 2, head_sha="d" * 40, event="workflow_dispatch")
	assert _classify([_issue(9, pr=True)], {"9": _pr_info()}, [dispatched])["skipped"] == {"not_stalled": 1}


def test_owner_holds_and_closed_unblocks_are_excluded() -> None:
	assert _classify([_issue(9, pr=True, title="Fix [skip ai] for now")], {"9": _pr_info("BEHIND", 5)})["skipped"] == {"owner_hold": 1}
	draft = _pr_info("BEHIND", 5)
	draft["pr"]["draft"] = True
	assert _classify([_issue(9, pr=True)], {"9": draft})["skipped"] == {"owner_hold": 1}
	assert _classify([_issue(9, ["ai:unblock-closed"], pr=True)], {"9": _pr_info("BEHIND", 5)})["skipped"] == {"unblock_closed": 1}


def test_only_the_current_wait_line_parks_an_item() -> None:
	info = {"labeled": [{"label": "ai:validating", "created_at": _iso(7)}],
		"comments": [_comment("WAITING: release=v2", 9), _comment("Plan approved and implemented.", 8)]}
	assert _only(_classify([_issue(5, ["ai:validating"], created_hours_ago=10)], {"5": info}))["kind"] == 2


def test_kind2_phase_age_from_the_trusted_stall_marker() -> None:
	since = int((NOW - dt.timedelta(hours=8)).timestamp())
	marker = "<!-- AI_STANDALONE_STALL_STATE_V1\n" + json.dumps({"last_seen_phase": "ai:validating", "status_since_ts": since}) + "\nAI_STANDALONE_STALL_STATE_V1 -->"
	entry = _only(_classify([_issue(5, ["ai:validating"], created_hours_ago=10)], {"5": {"labeled": [], "comments": [_comment(marker, 1)]}}))
	assert (entry["kind"], entry["age_minutes"]) == (2, 480)


def test_kind4_gate_skipped_success_does_not_end_the_cap() -> None:
	# The cap gate ends `success` without a reviewer (AUTOFIX_FINGERPRINT_CAP_ALREADY_APPLIED).
	cap = f"<!-- review-autofix-failure-cap:v1 head={HEAD} fp=0123 reason=same_failure count=3 -->"
	ok = _run("Fix", "success", 1, head_sha=HEAD, path=".github/workflows/internal-review.yml", event="pull_request")
	assert _only(_classify([_issue(8, pr=True)], {"8": _pr_info(comments=[_comment(cap, 3)])}, [ok]))["kind"] == 4


def test_kind4_on_a_blocked_auto_merge_pr() -> None:
	# A non-routing kind-3 state (approval wait, no required context) still lets kind 4 fire.
	cap = f"<!-- review-autofix-failure-cap:v1 head={HEAD} fp=0123 reason=same_failure count=3 -->"
	entry = _only(_classify([_issue(8, pr=True)], {"8": _pr_info("BLOCKED", 5, [], comments=[_comment(cap, 3)])}))
	assert (entry["kind"], entry["reason"]) == (4, "capped_head")
	assert _classify([_issue(8, pr=True)], {"8": _pr_info("BLOCKED", 5, [])})["skipped"] == {"blocked_other": 1}


def test_new_stall_episode_resets_attempts_and_heal_latch() -> None:
	fp = wd.fingerprint(3, "automerge_behind", "none")
	# Auto-merge (re)enabled after the last route: a new episode, routed again.
	entry = _only(_classify([_issue(909, pr=True)], {"909": _pr_info("BEHIND", 3)}, state=_state_for(909, fp, 2, 4, heal_sent=True)))
	assert (entry["kind"], entry["route"], entry["attempts"], entry["new_episode"]) == (3, "update_branch", 0, True)
	# Round trip: record() starts a fresh entry, so the next classify does not
	# read the old attempts or heal latch back.
	state = wd.record(_state_for(909, fp, 2, 4, heal_sent=True), NOW,
		[{"item": 909, "fp": fp, "kind": 3, "route": "update_branch", "outcome": "ok", "new_episode": True}])
	stored = state["items"][f"909:{fp}"]
	assert (stored["attempts"], stored["heal_sent"]) == (1, False)
	later = NOW + dt.timedelta(hours=3)
	again = wd.classify([_issue(909, pr=True)], {"909": _pr_info("BEHIND", 3)}, [], [], state, BOT, later, {})
	assert _only(again)["route"] == "update_branch" and _only(again)["attempts"] == 1


def test_cooldown_keeps_the_unblock_handoff_pending() -> None:
	info = {"labeled": [{"label": "ai:validating", "created_at": _iso(9)}], "comments": []}
	fp = wd.fingerprint(2, "phase_budget_exceeded", "ai:validating")
	state = _state_for(5, fp, 1, 1)
	state["items"][f"5:{fp}"].update(route="unblock_route", outcome="ok")
	entry = _only(_classify([_issue(5, ["ai:validating"], created_hours_ago=10)], {"5": info}, state=state))
	assert (entry["route"], entry["reason_hold"], entry["held_route"]) == ("none", "route_cooldown", "unblock_route")
	# A failed marker post, or a delivered heal report, publishes no handoff.
	state["items"][f"5:{fp}"].update(outcome="failed")
	assert "held_route" not in _only(_classify([_issue(5, ["ai:validating"], created_hours_ago=10)], {"5": info}, state=state))
	state["items"][f"5:{fp}"].update(outcome="ok", heal_sent=True)
	assert "held_route" not in _only(_classify([_issue(5, ["ai:validating"], created_hours_ago=10)], {"5": info}, state=state))


def test_record_heal_failure_does_not_latch_and_keeps_needs_action() -> None:
	state = wd.record({}, NOW, [], [{"item": 9, "waits_on": "person", "reason": "needs_human", "age_minutes": 30}])
	state = wd.record(state, NOW, [{"item": 5, "fp": "0123456789ab", "kind": 7, "route": "heal_report", "outcome": "failed"}])
	entry = state["items"]["5:0123456789ab"]
	assert entry["heal_sent"] is False and entry["attempts"] == 0 and entry["last_ts"] == wd._iso(NOW)
	assert state["needs_action"] == [{"item": 9, "waits_on": "person", "reason": "needs_human", "age_minutes": 30}]


def test_poller_guards_evidence_and_destinations() -> None:
	text = POLLER.read_text(encoding="utf-8")
	body = _function(text, "run_pipeline_watchdog")
	assert 'echo "PIPELINE_WATCHDOG outcome=skip reason=active_set_unverifiable"' in body
	assert '[ "${runs_max_pages}" -gt 0 ] || runs_truncated="true"' in body
	assert '[ "${open_truncated}" = "true" ] || prune_args=(--open-items-file' in body
	assert "_linked_pr_is_merge_queued" in body and "_linked_pr_is_capacity_waiting" in body
	assert "applied=$((applied + wrote))" in body and "routed=\\($applied) heal=\\($heal)" in body
	heal = _function(text, "pipeline_watchdog_heal_report")
	assert 'reason=heal_repo_untrusted' in heal
	assert heal.index("heal_repo_untrusted") < heal.index("request-report-identity")


def test_audit_hold_and_audit_fix_coverage() -> None:
	# PR comment 7469256512: an audit-held item waits (no route); an item an open
	# trusted ai:audit-fix issue references gets no kind-7 report. Both fail open.
	hold = _comment("Held for the audit fix.\n<!-- ai:audit-hold:v1 item=909 fix=o/r#77 cycle=1 -->", 2)
	held = _only(_classify([_issue(909, pr=True)], {"909": _pr_info("BEHIND", 10, comments=[hold])}))
	assert (held["kind"], held["waits_on"], held["route"], held["reason"]) == (6, "time", "none", "audit_hold")
	done = _comment("<!-- ai:audit-hold:v1 item=909 fix=o/r#77 cycle=1 state=done -->", 1)
	assert _only(_classify([_issue(909, pr=True)], {"909": _pr_info("BEHIND", 10, comments=[hold, done])}))["kind"] == 3
	forged = _comment("<!-- ai:audit-hold:v1 item=909 fix=o/r#77 cycle=1 -->", 2, login="mallory")
	assert _only(_classify([_issue(909, pr=True)], {"909": _pr_info("BEHIND", 10, comments=[forged])}))["kind"] == 3
	fp = wd.fingerprint(3, "automerge_behind", "none")
	fix = dict(_issue(77, ["ai:audit-fix", "ai:engine-claude"], login=BOT),
		audit_fix={"marker": True, "refs": ["o/r#909"]})
	items = [_issue(909, pr=True), fix]
	details = {"909": _pr_info("BEHIND", 10), "77": {"labeled": [], "comments": []}}
	result = wd.classify(items, details, [], [], _state_for(909, fp, 2, 3), BOT, NOW, {}, "o/r")
	entry = next(e for e in result["items"] if e["item"] == 909)
	assert (entry["route"], entry["reason_hold"], entry["audit_fix"]) == ("none", "audit_fix_covered", 77)
	assert result["audit_fix_covered"] == {"909": 77}
	# No repo, an untrusted author or no marker: not covered, the report goes out.
	assert next(e for e in wd.classify(items, details, [], [], _state_for(909, fp, 2, 3), BOT, NOW, {})["items"] if e["item"] == 909)["route"] == "heal_report"
	untrusted = [items[0], dict(fix, author_login="mallory")]
	assert next(e for e in wd.classify(untrusted, details, [], [], _state_for(909, fp, 2, 3), BOT, NOW, {}, "o/r")["items"] if e["item"] == 909)["route"] == "heal_report"


def test_release_wait_from_the_dependency_marker() -> None:
	marker = '<!-- AI_DEPENDENCY_WAIT_V1 {"kind":"release","repo":"o/r","number":3,"since":"' + _iso(5) + '"} -->'
	info = {"labeled": [{"label": "ai:waiting-on-dependency", "created_at": _iso(5)}], "comments": [_comment("Waiting.\n" + marker, 5)]}
	entry = _only(_classify([_issue(5, ["ai:waiting-on-dependency"])], {"5": info}, config={"waiting_on_dependency_max_minutes": 60}))
	assert (entry["kind"], entry["waits_on"], entry["route"], entry["age_minutes"]) == (6, "release", "none", 300)


def test_out_of_range_stall_marker_time_does_not_abort_classify() -> None:
	marker = "<!-- AI_STANDALONE_STALL_STATE_V1\n" + json.dumps({"last_seen_phase": "ai:validating", "status_since_ts": 10 ** 20}) + "\nAI_STANDALONE_STALL_STATE_V1 -->"
	info = {"labeled": [{"label": "ai:validating", "created_at": _iso(7)}], "comments": [_comment(marker, 1)]}
	assert _only(_classify([_issue(5, ["ai:validating"], created_hours_ago=10)], {"5": info}))["age_minutes"] == 420


def test_record_keeps_pending_ladder_reports_for_retry() -> None:
	state = wd.record({}, NOW, [{"item": 5, "fp": "0123456789ab", "kind": 7, "route": "heal_report", "outcome": "pending",
		"reason": "ladder_exhausted", "phase": "ai:planning"}, {"item": 6, "fp": "0123456789ab", "kind": 3, "route": "update_branch", "outcome": "pending"}])
	entry = state["items"]["5:0123456789ab"]
	assert (entry["heal_sent"], entry["outcome"], entry["reason"], entry["phase"]) == (False, "pending", "ladder_exhausted", "ai:planning")
	assert "6:0123456789ab" not in state["items"]


def test_poller_dry_run_reads_and_ladder_retry_guards() -> None:
	text = POLLER.read_text(encoding="utf-8")
	body = _function(text, "run_pipeline_watchdog")
	# Dry-run publishes no held handoff; update-branch rechecks auto-merge and caps its reads.
	guard = body.index('[ "$(printf \'%s\' "${PIPELINE_WATCHDOG_DRY_RUN}" | tr \'[:upper:]\' \'[:lower:]\')" != "true" ] \\\n    && jq -c --slurpfile held')
	assert guard < body.index('cp -f "${work_dir}/unblock_items.json" "${UNBLOCK_WATCHDOG_ITEMS_FILE}"')
	assert "outcome=\"skip reason=automerge_off\"" in body and "outcome=\"skip reason=read_cap\"" in body
	assert 'if [ "${pr_reads}" -lt "${max_actions}" ]; then' in body
	assert '.value.reason == "ladder_exhausted"' in body and 'pipeline_watchdog_ladder_heal "${retry_row}"' in body
	assert "new_episode: $new_episode" in body and '--repo "${GITHUB_REPOSITORY}"' in body
	ladder = _function(text, "pipeline_watchdog_ladder_heal")
	assert 'ladder_outcome="pending"' in ladder and "reason=audit_fix_covered" in ladder
	assert '[ "${PIPELINE_WATCHDOG_HEAL_DISPATCHED}" != "true" ] || PIPELINE_WATCHDOG_TICK_WRITES=' in ladder
	assert "select(.key | startswith($p))" in ladder


def test_idle_scan_step_passes_the_recovery_switch() -> None:
	data = yaml.safe_load(POLL_WORKFLOW.read_text(encoding="utf-8"))
	steps = [step for job in data["jobs"].values() for step in job.get("steps", []) if step.get("name") == "Run unblock scan without active projects"]
	assert steps and all(step["env"].get("ENABLE_STANDALONE_STALL_RECOVERY") == "${{ vars.ENABLE_STANDALONE_STALL_RECOVERY || 'true' }}" for step in steps)
	assert all("STALL_THRESHOLD_NO_LABELS_MINUTES" in step["env"] for step in steps)


# --- review fixes, round 3 (#10796 autofix) ---------------------------------------

def test_audit_hold_counts_only_on_the_last_line() -> None:
	# A pipeline summary that quotes an older hold marker does not park the item.
	quoted = _comment("Summary quoting <!-- ai:audit-hold:v1 item=909 fix=o/r#77 cycle=1 -->\nDone.", 2)
	assert _only(_classify([_issue(909, pr=True)], {"909": _pr_info("BEHIND", 10, comments=[quoted])}))["kind"] == 3
	hold = _comment("Held.\n<!-- ai:audit-hold:v1 item=909 fix=o/r#77 cycle=1 -->", 2)
	quoted_release = _comment("Quoting <!-- ai:audit-hold:v1 item=909 fix=o/r#77 cycle=1 state=done -->\nStill held.", 1)
	assert _only(_classify([_issue(909, pr=True)], {"909": _pr_info("BEHIND", 10, comments=[hold, quoted_release])}))["kind"] == 6


def test_truncated_comment_history_without_a_hold_marker_is_not_routed() -> None:
	info = _pr_info("BEHIND", 10)
	info["comments_total"] = 45
	# Only an item an open audit-fix issue covers can be held: its unknown hold
	# state keeps it unrouted until the fix closes.
	fix = dict(_issue(77, ["ai:audit-fix"], login=BOT), audit_fix={"marker": True, "refs": ["o/r#909"]})
	covered = wd.classify([_issue(909, pr=True), fix], {"909": info, "77": {"labeled": [], "comments": []}}, [], [], {}, BOT, NOW, {}, "o/r")
	assert covered["skipped"].get("comments_truncated") == 1 and all(e["item"] != 909 for e in covered["items"])
	# An uncovered long thread is never excluded for good: it routes.
	assert _only(_classify([_issue(909, pr=True)], {"909": info}))["kind"] == 3
	# A complete history, or a visible hold marker, decides as before.
	info["comments_total"] = 0
	assert _only(_classify([_issue(909, pr=True)], {"909": info}))["kind"] == 3
	released = _pr_info("BEHIND", 10, comments=[_comment("<!-- ai:audit-hold:v1 item=909 fix=o/r#77 cycle=1 state=done -->", 1)])
	released["comments_total"] = 45
	assert _only(_classify([_issue(909, pr=True)], {"909": released}))["kind"] == 3


def test_kind4_cap_ends_after_a_trusted_clean_marker_on_the_same_head() -> None:
	cap = f"<!-- review-autofix-failure-cap:v1 head={HEAD} fp=0123 reason=same_failure count=3 support={'b' * 40} -->"
	clean = f"AI autofix editor summary\n\nClean.\n<!-- review-autofix-clean:v1 head={HEAD} base={'c' * 40} support={'d' * 40} run=12 -->"
	assert _classify([_issue(8, pr=True)], {"8": _pr_info(comments=[_comment(cap, 4), _comment(clean, 3)])})["skipped"] == {"not_stalled": 1}
	# A forged clean marker, or one for another head, does not clear the cap.
	assert _only(_classify([_issue(8, pr=True)], {"8": _pr_info(comments=[_comment(cap, 4), _comment(clean, 3, login="mallory")])}))["kind"] == 4
	other = clean.replace(f"head={HEAD}", f"head={'e' * 40}")
	assert _only(_classify([_issue(8, pr=True)], {"8": _pr_info(comments=[_comment(cap, 4), _comment(other, 3)])}))["kind"] == 4


def test_kind5_label_removal_after_the_run_counts_as_a_phase_change() -> None:
	runs = [_run("Internal: AI Plan [issue:5]", "failure", 2)]
	removed = {"5": {"labeled": [{"label": "ai:planning", "created_at": _iso(5)},
		{"label": "ai:planning", "created_at": _iso(1), "removed": True}], "comments": []}}
	assert all(e["kind"] != 5 for e in _classify([_issue(5, created_hours_ago=6)], removed, runs)["items"])
	# An engine label added later is metadata, not a phase change.
	engine = {"5": {"labeled": [{"label": "ai:planning", "created_at": _iso(5)}, {"label": "ai:codex", "created_at": _iso(1)}], "comments": []}}
	assert _only(_classify([_issue(5, ["ai:planning", "ai:codex"], created_hours_ago=6)], engine, runs))["kind"] == 5


def test_new_pr_head_gets_its_own_episode() -> None:
	fp = wd.fingerprint(3, "automerge_behind", "none")
	state = _state_for(909, fp, 2, 3, heal_sent=True)
	state["items"][f"909:{fp}"]["head"] = "f" * 40
	entry = _only(_classify([_issue(909, pr=True)], {"909": _pr_info("BEHIND", 10)}, state=state))
	assert (entry["route"], entry["attempts"], entry["new_episode"]) == ("update_branch", 0, True)
	state["items"][f"909:{fp}"]["head"] = HEAD
	assert _only(_classify([_issue(909, pr=True)], {"909": _pr_info("BEHIND", 10)}, state=state))["route"] == "none"


def test_record_deferred_abandoned_and_ladder_count() -> None:
	behind_fp = wd.fingerprint(3, "automerge_behind", "none")
	state = wd.record({}, NOW, [
		{"item": 5, "fp": behind_fp, "kind": 3, "route": "update_branch", "outcome": "deferred", "head": HEAD},
		{"item": 6, "fp": "0123456789ab", "kind": 7, "route": "heal_report", "outcome": "abandoned", "reason": "ladder_exhausted",
			"phase": "ai:planning", "ladder_count": 4},
		{"item": 7, "fp": "0123456789ab", "kind": 2, "route": "unblock_route", "outcome": "deferred"}])
	deferred = state["items"][f"5:{behind_fp}"]
	assert (deferred["attempts"], deferred["outcome"], deferred["history"], deferred["head"]) == (0, "deferred", [], HEAD)
	abandoned = state["items"]["6:0123456789ab"]
	assert (abandoned["heal_sent"], abandoned["outcome"], abandoned["ladder_count"]) == (False, "abandoned", 4)
	assert "7:0123456789ab" not in state["items"]
	# The deferred PR waits one budget without an attempt.
	entry = _only(wd.classify([_issue(5, pr=True)], {"5": _pr_info("BEHIND", 10)}, [], [], state, BOT, NOW, {}))
	assert (entry["route"], entry["reason_hold"], entry["attempts"]) == ("none", "route_cooldown", 0)


def test_poller_round3_guards() -> None:
	text = POLLER.read_text(encoding="utf-8")
	body = _function(text, "run_pipeline_watchdog")
	assert "comments(last: 30) { totalCount nodes" in body and "comments_total: (.value.comments.totalCount // 0)" in body
	assert "UNLABELED_EVENT" in body and 'removed: ((.__typename // "") == "UnlabeledEvent")' in body
	assert 'pw_record_outcome="deferred"' in body and 'skip reason=phase_moved' in body
	assert body.index('"repos/${GITHUB_REPOSITORY}/issues/${item}" --jq') < body.index('--add-label "${label}"')
	assert '((.value.outcome // "") != "abandoned")' in body and '"${retry_count:-0}"' in body
	assert 'unblock_trusted_login >/dev/null 2>&1 || true' in body
	ladder = _function(text, "pipeline_watchdog_ladder_heal")
	assert "reason=audit_hold" in ladder and ladder.index("reason=audit_hold") < ladder.index('-ge "${cap}"')
	assert 'ladder_outcome="abandoned"' in ladder and "ladder_count: $ladder_count" in ladder
	heal = _function(text, "pipeline_watchdog_heal_report")
	# helper_missing is transient (staged per tick): never permanent.
	assert heal.count('PIPELINE_WATCHDOG_HEAL_SKIP_PERMANENT="true"') == 2
	assert 'PIPELINE_WATCHDOG_HEAL_SKIP_PERMANENT="true"' not in heal[heal.index("reason=helper_missing"):heal.index("heal_repo_untrusted")]


def test_watchdog_steps_receive_the_heal_kill_switch() -> None:
	data = yaml.safe_load(POLL_WORKFLOW.read_text(encoding="utf-8"))
	steps = [step for job in data["jobs"].values() for step in job.get("steps", []) if "PIPELINE_WATCHDOG_ENABLED" in (step.get("env") or {})]
	assert len(steps) == 3
	assert all(step["env"].get("WORKFLOW_HEAL_ENABLED") == "${{ vars.WORKFLOW_HEAL_ENABLED || 'true' }}" for step in steps)


# --- review fixes, round 4 (#10796 autofix) ---------------------------------------

def test_kind4_clean_marker_needs_the_gate_shape() -> None:
	cap = f"<!-- review-autofix-failure-cap:v1 head={HEAD} fp=0123 reason=same_failure count=3 -->"
	marker = f"<!-- review-autofix-clean:v1 head={HEAD} base={'c' * 40} support=none run=12 -->"
	# Quoted (not the last line) or outside an editor summary: the cap still holds.
	quoted = _comment(f"AI autofix editor summary\n{marker}\nmore text", 3)
	plain = _comment(f"Clean.\n{marker}", 3)
	for comment in (quoted, plain):
		assert _only(_classify([_issue(8, pr=True)], {"8": _pr_info(comments=[_comment(cap, 4), comment])}))["kind"] == 4


def test_kind5_run_relabel_during_the_run_is_not_progress() -> None:
	# The plan run added ai:planning while it ran (after created_at, before it ended).
	runs = [_run("Internal: AI Plan [issue:5]", "failure", 2)]
	details = {"5": {"labeled": [{"label": "ai:planning", "created_at": _iso(1.95)},
		{"label": "ai:clarification", "created_at": _iso(1.95), "removed": True}], "comments": []}}
	entry = _only(_classify([_issue(5, ["ai:planning"], created_hours_ago=6)], details, runs))
	assert (entry["kind"], entry["label"]) == (5, "ai:plan-failed")


def test_running_required_check_beside_a_failed_one_is_not_a_stall() -> None:
	checks = [{"name": "ci", "required": True, "status": "COMPLETED", "conclusion": "FAILURE"},
		{"name": "lint", "required": True, "status": "IN_PROGRESS", "conclusion": None}]
	assert _classify([_issue(7, pr=True)], {"7": _pr_info("BLOCKED", 3, checks)})["skipped"] == {"checks_running": 1}


def test_update_branch_head_move_is_not_a_new_episode() -> None:
	fp = wd.fingerprint(3, "automerge_behind", "none")
	state = _state_for(909, fp, 1, 1)
	state["items"][f"909:{fp}"].update(head="f" * 40, route="update_branch", outcome="ok")
	entry = _only(_classify([_issue(909, pr=True)], {"909": _pr_info("BEHIND", 10)}, state=state))
	# The watchdog's own update moved the head: still the same episode, in cooldown.
	assert (entry["route"], entry["reason_hold"], entry["attempts"]) == ("none", "route_cooldown", 1)
	assert "new_episode" not in entry
	state = _state_for(909, fp, 2, 3)
	state["items"][f"909:{fp}"].update(head="f" * 40, route="update_branch", outcome="ok")
	assert _only(_classify([_issue(909, pr=True)], {"909": _pr_info("BEHIND", 10)}, state=state))["route"] == "heal_report"


def test_poller_round4_guards() -> None:
	text = POLLER.read_text(encoding="utf-8")
	body = _function(text, "run_pipeline_watchdog")
	label_arm = body[body.index("      add_failure_label)"):body.index("      restore_awaiting_approval|retry_approval)")]
	assert 'elif [ "${pr_reads}" -ge "${max_actions}" ]; then\n          outcome="skip reason=read_cap"' in label_arm
	assert '"repos/${GITHUB_REPOSITORY}/pulls/${item}"' in label_arm and 'outcome="skip reason=head_moved"' in label_arm
	assert label_arm.index("reason=head_moved") < label_arm.index('--add-label "${label}"')
	assert '>> "${PIPELINE_WATCHDOG_ENROLL_SINCE_FILE}"' in body
	ladder = _function(text, "pipeline_watchdog_ladder_heal")
	assert "reason=hold_state_unknown" in ladder and ladder.index("reason=hold_state_unknown") < ladder.index('-ge "${cap}"')
	scan = _function(text, "run_unblock_scan")
	assert '"${work_dir}/watchdog.json" > "${work_dir}/watchdog_unheld.json"' in scan
	recovery = _function(text, "run_standalone_stall_recovery")
	assert 'PIPELINE_WATCHDOG_ENROLL_SINCE_SEED="$(_pipeline_watchdog_enrolled_since "${issue_num}")"' in recovery
	assert 'seed = os.environ.get("PIPELINE_WATCHDOG_ENROLL_SINCE_SEED", "").strip()' in recovery
	assert 'state["status_since_ts"] = fresh_since' in recovery


# --- review fixes, round 5 (#10796 autofix) ---------------------------------------

def test_kind5_skips_an_item_that_moved_past_the_failed_family() -> None:
	# The plan run posted its plan and moved the issue to awaiting approval, then a later step failed.
	runs = [_run("Internal: AI Plan [issue:5]", "failure", 2)]
	details = {"5": {"labeled": [{"label": "ai:awaiting-approval", "created_at": _iso(1.95)}], "comments": []}}
	result = _classify([_issue(5, ["ai:awaiting-approval"], created_hours_ago=6)], details, runs)
	assert all(entry["kind"] != 5 for entry in result["items"])
	# An implement run that failed while the issue is still implementing is labelled.
	impl = {"5": {"labeled": [{"label": "ai:implementing", "created_at": _iso(5)}], "comments": []}}
	entry = _only(_classify([_issue(5, ["ai:implementing"], created_hours_ago=6)], impl, [_run("AI Implement [issue:5]", "failure", 2)]))
	assert entry["label"] == "ai:implementation-failed"


def test_running_required_check_blocks_every_pr_route() -> None:
	running = [{"name": "ci", "required": True, "status": "IN_PROGRESS", "conclusion": None}]
	# BEHIND: no update-branch while the required check runs.
	assert _classify([_issue(909, pr=True)], {"909": _pr_info("BEHIND", 5, running)})["skipped"] == {"checks_running": 1}
	# BLOCKED with an old cap marker: no capped-head route while the required check runs.
	cap = f"<!-- review-autofix-failure-cap:v1 head={HEAD} fp=0123 reason=same_failure count=3 -->"
	assert _classify([_issue(8, pr=True)], {"8": _pr_info("BLOCKED", 5, running, comments=[_comment(cap, 3)])})["skipped"] == {"checks_running": 1}
	# A non-required running check does not hold the PR.
	optional = [dict(running[0], required=False)]
	assert _only(_classify([_issue(909, pr=True)], {"909": _pr_info("BEHIND", 5, optional)}))["route"] == "update_branch"


def test_kind4_inline_cap_quotation_does_not_count() -> None:
	quoted = f"Earlier: <!-- review-autofix-failure-cap:v1 head={HEAD} fp=0123 reason=same_failure count=3 -->\nResolved since."
	assert _classify([_issue(8, pr=True)], {"8": _pr_info(comments=[_comment(quoted, 3)])})["skipped"] == {"not_stalled": 1}


def test_failed_or_deferred_update_branch_does_not_hold_a_new_head() -> None:
	fp = wd.fingerprint(3, "automerge_behind", "none")
	for outcome in ("failed", "deferred"):
		state = _state_for(909, fp, 2, 3)
		state["items"][f"909:{fp}"].update(head="f" * 40, route="update_branch", outcome=outcome)
		entry = _only(_classify([_issue(909, pr=True)], {"909": _pr_info("BEHIND", 10)}, state=state))
		assert (entry["route"], entry["attempts"], entry["new_episode"]) == ("update_branch", 0, True), outcome


def test_poller_round5_guards() -> None:
	text = POLLER.read_text(encoding="utf-8")
	recovery = _function(text, "run_standalone_stall_recovery")
	# The enrollment seed only backdates the `no_labels` phase it was recorded for.
	assert 'fresh_since = int(seed) if phase == "no_labels" and seed.isdigit()' in recovery
	ladder = _function(text, "pipeline_watchdog_ladder_heal")
	# Without the helper, the pending ladder report is still kept (jq), so the hourly retry finds it.
	fallback = ladder.index("if [ ! -f scripts/pipeline_watchdog.py ]; then")
	assert fallback < ladder.index("python3 scripts/pipeline_watchdog.py record")
	assert '> "${PIPELINE_WATCHDOG_STATE_FILE}.tmp"' in ladder[fallback:]
	body = _function(text, "run_pipeline_watchdog")
	# #11780: the Issue branch also reads each comment's id, association and author type.
	assert body.count("comments(last: 30) { totalCount nodes { author { login } body createdAt url } }") == 1
	assert body.count("comments(last: 30) { totalCount nodes { databaseId authorAssociation author { login __typename } body createdAt url } }") == 1


def test_kill_switch_empties_the_unblock_handoff() -> None:
	# The judge is dispatched only by the unblock scan, which reads label-less
	# items from this handoff: the disabled path must leave it empty.
	body = _function(POLLER.read_text(encoding="utf-8"), "run_pipeline_watchdog")
	disabled = body[:body.index('echo "PIPELINE_WATCHDOG outcome=skip reason=disabled"')]
	assert 'printf \'[]\' > "${UNBLOCK_WATCHDOG_ITEMS_FILE}"' in disabled[disabled.index('PIPELINE_WATCHDOG_ENABLED}'):]


# --- review fixes, round 6 (#10796 autofix) ---------------------------------------

def test_operator_step_block_is_listed_as_a_person_wait() -> None:
	# G4: the judge's operator_step verdict on a blocked item is a person wait (listed, never routed).
	marker = "<!-- ai:unblock:v1 item=5 stop=blocked fingerprint=0123456789ab verdict=operator_step round=1 -->"
	verdict = _comment("## Unblock judge: `operator_step` (round 1)\n\nStays off behind `FOO_UNSET_OPERATOR_STEP` until the operator step is done.\n\n" + marker, 3)
	entry = _only(_classify([_issue(5, ["ai:blocked"])], {"5": {"labeled": [], "comments": [verdict]}}))
	assert (entry["kind"], entry["waits_on"], entry["route"], entry["reason"], entry["age_minutes"]) == (6, "person", "none", "operator_step", 180)
	# A later verdict of another kind, a forged verdict or another item's verdict: left to the unblock scan.
	later = _comment("<!-- ai:unblock:v1 item=5 stop=blocked fingerprint=0123456789ab verdict=retry_budget round=2 -->", 1)
	assert _classify([_issue(5, ["ai:blocked"])], {"5": {"labeled": [], "comments": [verdict, later]}})["skipped"] == {"unblock_scan_owns": 1}
	forged = dict(verdict, login="mallory")
	assert _classify([_issue(5, ["ai:blocked"])], {"5": {"labeled": [], "comments": [forged]}})["skipped"] == {"unblock_scan_owns": 1}
	other = _comment(verdict["body"].replace("item=5", "item=6"), 3)
	assert _classify([_issue(5, ["ai:blocked"])], {"5": {"labeled": [], "comments": [other]}})["skipped"] == {"unblock_scan_owns": 1}


# --- review fixes, round 7 (#10796 autofix) ---------------------------------------

def test_operator_step_verdict_newer_than_a_human_input_comment_wins() -> None:
	marker = "<!-- ai:unblock:v1 item=5 stop=blocked fingerprint=0123456789ab verdict=operator_step round=1 -->"
	verdict = _comment("Stays off behind `FOO_UNSET_OPERATOR_STEP` until the operator step is done.\n\n" + marker, 3)
	old_question = _comment("Planning blocked: human input required.", 6)
	info = {"labeled": [{"label": "ai:blocked", "created_at": _iso(6)}], "comments": [old_question, verdict]}
	entry = _only(_classify([_issue(5, ["ai:blocked"])], {"5": info}))
	assert (entry["reason"], entry["age_minutes"]) == ("operator_step", 180)
	# A human-input comment newer than the verdict still decides.
	newer_question = _comment("Planning blocked: human input required.", 1)
	info["comments"] = [verdict, newer_question]
	assert _only(_classify([_issue(5, ["ai:blocked"])], {"5": info}))["reason"] == "human_input_required"


def test_operator_step_line_needs_the_unset_placeholder_suffix() -> None:
	# The judge records an operator step only for `_UNSET_OPERATOR_STEP` names.
	marker = "<!-- ai:unblock:v1 item=5 stop=blocked fingerprint=0123456789ab verdict=operator_step round=1 -->"
	verdict = _comment("Stays off behind `SOME_FLAG` until the operator step is done.\n\n" + marker, 3)
	assert _classify([_issue(5, ["ai:blocked"])], {"5": {"labeled": [], "comments": [verdict]}})["skipped"] == {"unblock_scan_owns": 1}


# --- review fixes, round 8 (#10796 autofix) ---------------------------------------

def test_human_input_comment_older_than_any_verdict_is_history() -> None:
	# A newer non-operator-step verdict: the stale question no longer parks the item on a person.
	question = _comment("Planning blocked: human input required.", 6)
	verdict = _comment("<!-- ai:unblock:v1 item=5 stop=blocked fingerprint=0123456789ab verdict=retry_budget round=2 -->", 3)
	info = {"labeled": [{"label": "ai:blocked", "created_at": _iso(6)}], "comments": [question, verdict]}
	assert _classify([_issue(5, ["ai:blocked"])], {"5": info})["skipped"] == {"unblock_scan_owns": 1}
	# A forged verdict does not end the wait.
	info["comments"] = [question, dict(verdict, login="mallory")]
	assert _only(_classify([_issue(5, ["ai:blocked"])], {"5": info}))["reason"] == "human_input_required"


def test_operator_step_verdict_with_crlf_body_is_recognised() -> None:
	marker = "<!-- ai:unblock:v1 item=5 stop=blocked fingerprint=0123456789ab verdict=operator_step round=1 -->"
	verdict = _comment("Stays off behind `FOO_UNSET_OPERATOR_STEP` until the operator step is done.\r\n\r\n" + marker, 3)
	assert _only(_classify([_issue(5, ["ai:blocked"])], {"5": {"labeled": [], "comments": [verdict]}}))["reason"] == "operator_step"


def test_detail_slots_rotate_across_ticks() -> None:
	body = _function(POLLER.read_text(encoding="utf-8"), "run_pipeline_watchdog")
	start = body.index('candidates="$(jq -c --argjson max')
	program = body[start:].split("'", 1)[1].split("' \"${work_dir}/open_items.json\"", 1)[0]
	assert "(now / 900 | floor)" in program
	items = [{"number": n, "labels": [], "is_pr": True, "draft": False, "created_at": _iso(500), "updated_at": _iso(400 - n)}
		for n in range(1, 61)]
	out = json.loads(subprocess.run(["jq", "-c", "--argjson", "max", "10", "--arg", "since", "", program],
		input=json.dumps(items), capture_output=True, text=True, check=True).stdout)
	# Half the slots stay on the oldest-updated items, the rest is a rotating window.
	assert len(out) == 10 == len(set(out)) and out[:5] == [1, 2, 3, 4, 5]
	assert all(6 <= n <= 60 for n in out[5:])
	# The window follows issue numbers, so reordering `updated_at` among the
	# rotating items does not move it, and a number listed twice takes one slot.
	shuffled = [dict(item, updated_at=_iso(300 - (item["number"] * 7) % 50)) if item["number"] > 5 else item for item in items]
	again = json.loads(subprocess.run(["jq", "-c", "--argjson", "max", "10", "--arg", "since", "", program],
		input=json.dumps(shuffled + [items[0], items[0]]), capture_output=True, text=True, check=True).stdout)
	assert len(again) == 10 == len(set(again)) and again[:5] == [1, 2, 3, 4, 5]


# --- follow-up cleanups (#11201) ------------------------------------------------------

def test_watchdog_followup_cleanups(tmp_path: Path) -> None:
	text = POLLER.read_text(encoding="utf-8")
	# The enrolled-since lookup carries no `{m,n}` interval, which mawk lacks.
	since = _function(text, "_pipeline_watchdog_enrolled_since")
	assert "{1,12}" not in since and "$2 ~ /^[0-9]+$/ && length($2) <= 12" in since
	# Same accepted set under every awk on the runner: 1-12 digits only.
	program = "$1 == n && $2 ~ /^[0-9]+$/ && length($2) <= 12 { print $2; exit }"
	rows = tmp_path / "since.txt"
	rows.write_text("5 123456789012\n6 1234567890123\n7 12a\n8 1797084483\n", encoding="utf-8")
	for awk in ("awk", "mawk", "gawk"):
		if subprocess.run(["sh", "-c", f"command -v {awk}"], capture_output=True, check=False).returncode != 0:
			continue
		found = {n: subprocess.run([awk, "-v", f"n={n}", program, str(rows)], capture_output=True, text=True, check=True).stdout.strip()
			for n in ("5", "6", "7", "8")}
		assert found == {"5": "123456789012", "6": "", "7": "", "8": "1797084483"}, awk
	# The ladder's abandoned branch no longer names the (transient) missing helper.
	ladder = _function(text, "pipeline_watchdog_ladder_heal")
	assert "Heal off, helper missing" not in ladder and "# Heal off or a refused destination" in ladder
	body = _function(text, "run_pipeline_watchdog")
	# The add_failure_label pre-write read carries the item state and skips a closed item.
	label_arm = body[body.index("      add_failure_label)"):body.index("      restore_awaiting_approval|retry_approval)")]
	assert label_arm.count('state: (.state // "")') == 2
	assert "/issues/${item}/labels" not in label_arm
	closed = label_arm.index('outcome="skip reason=item_closed"')
	assert label_arm.index("reason=labels_unreadable") < closed < label_arm.index('--add-label "${label}"')
	# The update-branch (BEHIND) route passes the stall age, so the merge-lease hold applies.
	update_arm = body[body.index("      update_branch)"):body.index("      add_failure_label)")]
	assert '_stall_pr_ai_hold_reason "${pr_json}" "$(_pipeline_watchdog_int "${age}" 0)"' in update_arm
	assert '_stall_pr_ai_hold_reason "${pr_json}" ""' not in update_arm
	# stderr stays visible, so the once-per-PR STALL_MERGE_LEASE_HOLD_LAPSED line is logged.
	assert '_stall_pr_ai_hold_reason "${pr_json}" "$(_pipeline_watchdog_int "${age}" 0)" || true)"' in update_arm


# --- live wrapper run shape (#11995) -------------------------------------------

def _live_run(title: str, conclusion: str, hours_ago: float, **extra) -> dict:
	# GitHub copies a custom run-name into the REST `name` (run 51721739645).
	return dict(_run(title, conclusion, hours_ago), name=title, **extra)


def test_live_run_name_shape_links_to_its_item() -> None:
	details = {"5": {"labeled": [], "comments": []}}
	assert wd._runs_by_item([_live_run("AI Plan [issue:5]", "failure", 2)]).keys() == {(5, "plan")}
	# A clarify run in the live shape counts, so the issue is not enrolled.
	assert _classify([_issue(5)], details, [_live_run("AI Clarify [issue:5]", "success", 2)])["skipped"] == {"clarify_ran": 1}
	# The same shape on a pull_request event, or with the tag inside a longer
	# title, does not link.
	assert wd._runs_by_item([_live_run("AI Plan [issue:5]", "failure", 2, event="pull_request")]) == {}
	assert wd._runs_by_item([_live_run("x AI Plan [issue:5] extra", "failure", 2)]) == {}
	assert _only(_classify([_issue(5)], details, [_live_run("AI Clarify [issue:5]", "success", 2, event="pull_request")]))["kind"] == 1


def _watchdog_active_pr_filter() -> str:
	body = _function(POLLER.read_text(encoding="utf-8"), "run_pipeline_watchdog")
	start = body.index('active_pr_nums="$(_load_actions_runs_cached 2>/dev/null | jq -r \'')
	start = body.index("'", start) + 1
	return body[start:body.index("' 2>/dev/null || true)\"", start)]


def test_poller_active_filter_links_live_ai_runs_but_not_dispatched_ci() -> None:
	def run(title: str, event: str, name: str | None = None) -> dict:
		return {"status": "in_progress", "name": title if name is None else name, "display_title": title, "event": event}
	runs = [
		run("CI [pr:9]", "workflow_dispatch"),
		run("AI Review & Autofix [pr:10]", "workflow_dispatch"),
		run("Internal: AI Implement [issue:11]", "issue_comment"),
		run("AI Plan [issue:12]", "pull_request"),
		run("AI Plan [issue:13]", "issues", name="AI Plan"),
		run("xAI Plan [issue:14]", "issues"),
		run("Fix [issue:15]", "issue_comment", name="AI Clarify"),
	]
	result = subprocess.run(["jq", "-r", _watchdog_active_pr_filter()], input=json.dumps({"workflow_runs": runs}),
		capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stderr
	assert result.stdout.split() == ["10", "11", "13"]


# --- issue #11780: kinds 8 and 9 (approved plans that were never used) ------------

PLAN_BODY = "Implementation Plan\n\n## Files likely to change\n- `src/app.py`\n\nSTATUS: CLEAR\n<!-- ai:plan-proposal:v1 -->"


def _owner_approval(hours_ago: float, cid: int, body: str = "/approved") -> dict:
	return _comment(body, hours_ago, login="owner", association="OWNER", author_type="User", cid=cid)


def _refusal(item: int, approval: int, reason: str, hours_ago: float, login: str = BOT) -> dict:
	body = (f"**Implementation not started: the automation-path hold on this plan is still open.**\n\nReason: `{reason}`\n\n"
		f"```\n- scripts/x.sh\n```\n\n<!-- ai:approval-hold-preflight:v1 issue={item} approval={approval} paths=1 -->")
	return _comment(body, hours_ago, login=login)


def _retry(item: int, approval: int, hours_ago: float, cid: int, tags: str = "") -> dict:
	body = (f"/approved{(' ' + tags) if tags else ''}\n\nThe pipeline watchdog repeats approval comment {approval}.\n\n"
		f"<!-- ai:pipeline-watchdog-approval-retry:v1 item={item} approval={approval} -->")
	return _comment(body, hours_ago, cid=cid)


def _state_kind9(item: int, attempts: int, last_hours_ago: float, heal_sent: bool = False) -> dict:
	fp = wd.fingerprint(9, "approval_not_used", "ai:awaiting-approval")
	return {"schema": wd.STATE_SCHEMA, "items": {f"{item}:{fp}": {"attempts": attempts, "first_ts": _iso(20),
		"last_ts": _iso(last_hours_ago), "heal_sent": heal_sent, "route": "retry_approval", "outcome": "ok",
		"history": [{"route": "retry_approval", "ts": _iso(last_hours_ago)}]}}}


def _issue_11279(extra: list | None = None, reason: str = "origin_unverified") -> tuple[list, dict]:
	items = [_issue(11279, ["ai:awaiting-approval"], created_hours_ago=300)]
	comments = [_comment(PLAN_BODY, 30, cid=400), _owner_approval(20, 501), _refusal(11279, 501, reason, 19.9)]
	return items, {"11279": {"labeled": [{"label": "ai:awaiting-approval", "created_at": _iso(19.9)}],
		"comments": comments + (extra or []), "comments_total": len(comments) + len(extra or [])}}


def test_kind8_plan_posted_without_phase_label_restores_awaiting_approval() -> None:
	# #11076: the plan run dropped ai:planning, never added ai:awaiting-approval,
	# and its automatic /approved was then refused (wrong_phase).
	details = {"11076": {"labeled": [{"label": "ai:planning", "created_at": _iso(20)},
		{"label": "ai:planning", "created_at": _iso(10), "removed": True}],
		"comments": [_comment(PLAN_BODY, 10.1, cid=1), _comment("/approved [auto-approved-by-plan]\n\nAuto approval was posted.", 10, cid=2)]}}
	items = [_issue(11076, ["ai:engine-claude"], created_hours_ago=300)]
	entry = _only(_classify(items, details))
	assert (entry["kind"], entry["waits_on"], entry["route"], entry["reason"], entry["phase"]) == (
		8, "pipeline", "restore_awaiting_approval", "no_phase_after_plan", "no_labels")
	assert entry["since"] == _iso(10) and entry["fp"] == wd.fingerprint(8, "no_phase_after_plan", "no_labels")
	# Inside the quiet period: not yet.
	recent = {"11076": dict(details["11076"], labeled=[{"label": "ai:planning", "created_at": _iso(1), "removed": True}])}
	assert _classify(items, recent)["skipped"] == {"within_budget": 1}
	assert _classify(items, details, config={"no_phase_minutes": 0})["skipped"] == {"phase_budget_off": 1}
	# An untrusted author's issue is never relabelled; a replan request waits.
	assert _classify([_issue(11076, created_hours_ago=300, assoc="NONE", login="mallory")], details)["skipped"] == {"untrusted_author": 1}
	replan = {"11076": dict(details["11076"], comments=details["11076"]["comments"] + [_owner_approval(5, 3, "/answer redo it")])}
	assert _classify(items, replan)["skipped"] == {"replan_requested": 1}
	# A plan hold newer than the plan is a wait, never routed.
	held = {"11076": dict(details["11076"], comments=details["11076"]["comments"] + [_comment("Held.\n\n<!-- ai:pipeline-wip-cap-hold:v1 -->", 9)])}
	wait = _only(_classify(items, held))
	assert (wait["kind"], wait["waits_on"], wait["route"], wait["reason"]) == (6, "time", "none", "wip_cap_hold")
	# A forged plan from another login is not a plan (kind 1 would also not enroll: outside the lookback).
	forged = {"11076": {"labeled": [], "comments": [_comment(PLAN_BODY, 10, login="mallory")]}}
	assert _classify(items, forged)["skipped"] == {"outside_lookback": 1}
	# A long thread without a visible plan fails closed; a phase or stop label is left alone.
	long_thread = {"11076": {"labeled": [], "comments": [_comment("chatter", 5, login="bob")], "comments_total": 80}}
	assert _classify(items, long_thread)["skipped"] == {"plan_not_visible": 1}
	for label in ("ai:planning", "ai:done", "ai:claude-capacity-wait", "ai:not-planned-decision", "ai:plan-failed"):
		result = _classify([_issue(11076, [label], created_hours_ago=300)], details)
		assert all(entry["route"] == "none" for entry in result["items"]), (label, result)


def test_kind9_unused_trusted_approval_is_retried() -> None:
	# #11279: the owner's /approved was refused (origin_unverified); nothing retried it.
	# #12594: the first origin_unverified refusal still gets its one retry.
	items, details = _issue_11279()
	entry = _only(_classify(items, details))
	assert (entry["kind"], entry["route"], entry["reason"], entry["phase"]) == (9, "retry_approval", "approval_not_used", "ai:awaiting-approval")
	assert entry["approval_id"] == "501" and entry["approval_tags"] == [] and "force_heal" not in entry
	assert entry["since"] == _iso(20)
	# #11207: the owner's /approved started implement, which gave up; the label came back.
	details_11207 = {"11207": {"labeled": [{"label": "ai:awaiting-approval", "created_at": _iso(30), "removed": True},
		{"label": "ai:implementing", "created_at": _iso(30)}, {"label": "ai:implementing", "created_at": _iso(29), "removed": True},
		{"label": "ai:awaiting-approval", "created_at": _iso(29)}],
		"comments": [_comment(PLAN_BODY, 40), _owner_approval(30, 600), _comment("Implementation workflow failed after 2 attempts.", 29)]}}
	items_11207 = [_issue(11207, ["ai:awaiting-approval"], created_hours_ago=300)]
	entry = _only(_classify(items_11207, details_11207))
	assert (entry["kind"], entry["route"], entry["approval_id"]) == (9, "retry_approval", "600")
	# The watchdog's own retry never starts a new episode: since stays on the original.
	retried = {"11207": dict(details_11207["11207"], comments=details_11207["11207"]["comments"] + [_retry(11207, 600, 10, 700)])}
	again = _only(_classify(items_11207, retried, state=_state_kind9(11207, 1, 10)))
	assert (again["route"], again["since"], again["attempts"]) == ("retry_approval", _iso(30), 1)
	assert "new_episode" not in again
	# An automatic approval keeps its allowlisted tags only.
	tagged = {"11207": dict(details_11207["11207"], comments=[_comment(PLAN_BODY, 40),
		_comment("/approved [auto-approved-by-plan] [repro-required] [other]\n\nAuto approval.", 30, cid=601)])}
	assert _only(_classify(items_11207, tagged))["approval_tags"] == ["[auto-approved-by-plan]", "[repro-required]"]


def test_kind9_refusal_repeated_after_retry_goes_to_heal() -> None:
	# A reason outside the owner and retry-once lists (#12594 moved
	# origin_unverified to a person wait): the refused retry goes to the heal report.
	items, details = _issue_11279([_retry(11279, 501, 8, 777), _refusal(11279, 777, "guard_refused", 7.9)], reason="guard_refused")
	entry = _only(_classify(items, details, state=_state_kind9(11279, 1, 8)))
	assert (entry["kind"], entry["stalled_kind"], entry["route"], entry["force_heal"]) == (7, 9, "heal_report", True)
	assert entry["history"] == [{"route": "retry_approval", "ts": _iso(8)}]
	# Already reported: never again; heal ladder off: never retried either.
	assert _only(_classify(items, details, state=_state_kind9(11279, 1, 8, heal_sent=True)))["route"] == "none"
	off = _only(_classify(items, details, state=_state_kind9(11279, 1, 8), config={"route_attempts_max": 0}))
	assert (off["route"], off["reason_hold"]) == ("none", "reason_still_holds")
	# A forged refusal of the retry does not count.
	items, forged = _issue_11279([_retry(11279, 501, 8, 777), _refusal(11279, 777, "guard_refused", 7.9, login="mallory")],
		reason="guard_refused")
	assert _only(_classify(items, forged, state=_state_kind9(11279, 1, 8)))["route"] == "retry_approval"


def test_kind9_origin_unverified_after_retry_waits_on_person() -> None:
	# #12594: an origin_unverified refusal of the watchdog's own retry can only be
	# cleared by a person (fix the footer or re-file), so it is a person wait.
	items, details = _issue_11279([_retry(11279, 501, 8, 777), _refusal(11279, 777, "origin_unverified", 7.9)])
	entry = _only(_classify(items, details, state=_state_kind9(11279, 1, 8)))
	assert (entry["kind"], entry["waits_on"], entry["route"], entry["reason"]) == (
		6, "person", "none", "approval_hold_origin_unverified")
	assert "force_heal" not in entry and entry["since"] == _iso(8)
	# The heal ladder off changes nothing.
	off = _only(_classify(items, details, state=_state_kind9(11279, 1, 8), config={"route_attempts_max": 0}))
	assert (off["kind"], off["waits_on"], off["route"], off["reason"]) == (6, "person", "none", "approval_hold_origin_unverified")
	# A forged refusal of the retry does not count.
	items, forged = _issue_11279([_retry(11279, 501, 8, 777), _refusal(11279, 777, "origin_unverified", 7.9, login="mallory")])
	assert _only(_classify(items, forged, state=_state_kind9(11279, 1, 8)))["route"] == "retry_approval"


def test_kind9_negatives_plan_newer_untrusted_and_holds() -> None:
	items, details = _issue_11279()
	info = details["11279"]
	# A plan newer than the approval: that approval is not for the current plan.
	newer_plan = {"11279": dict(info, comments=info["comments"] + [_comment(PLAN_BODY, 10)])}
	assert _classify(items, newer_plan)["skipped"] == {"approval_older_than_plan": 1}
	# Untrusted /approved comments are ignored, and so is a forged retry marker.
	plan = _comment(PLAN_BODY, 30)
	for approval in (_comment("/approved", 20, login="mallory", association="NONE", author_type="User", cid=9),
			_comment("/approved", 20, login="somebot", association="OWNER", author_type="Bot", cid=9),
			_comment("/approved", 20, login="owner", cid=9),
			_comment("/approved\n\n<!-- ai:pipeline-watchdog-approval-retry:v1 item=11279 approval=9 -->", 20, login="mallory", cid=9)):
		assert _classify(items, {"11279": {"labeled": [], "comments": [plan, approval]}})["skipped"] == {"no_trusted_approval": 1}, approval
	# Plan holds newer than the approval are waits, never routed.
	for marker, reason in (("<!-- ai:pipeline-wip-cap-hold:v1 -->", "wip_cap_hold"),
			("<!-- ai:red-base-approval-hold:v1 heal=12 -->", "red_base_hold")):
		held = {"11279": dict(info, comments=info["comments"] + [_comment("Held.\n\n" + marker, 10)])}
		wait = _only(_classify(items, held))
		assert (wait["kind"], wait["waits_on"], wait["route"], wait["reason"]) == (6, "time", "none", reason)
	# A forged hold does not hold.
	forged_hold = {"11279": dict(info, comments=info["comments"] + [_comment("<!-- ai:pipeline-wip-cap-hold:v1 -->", 10, login="mallory")])}
	assert _only(_classify(items, forged_hold))["route"] == "retry_approval"
	# A refusal only the owner can clear is a person wait.
	owner = {"11279": dict(info, comments=[_comment(PLAN_BODY, 30), _owner_approval(20, 501), _refusal(11279, 501, "path_not_granted", 19.9)])}
	wait = _only(_classify(items, owner))
	assert (wait["kind"], wait["waits_on"], wait["route"], wait["reason"]) == (6, "person", "none", "approval_hold_path_not_granted")
	# Stop labels, an implementing run, an owner hold title and the quiet period.
	assert _only(_classify([_issue(11279, ["ai:awaiting-approval", "ai:needs-human"], created_hours_ago=300)], details))["kind"] == 6
	for labels in (["ai:awaiting-approval", "ai:claude-capacity-wait"], ["ai:awaiting-approval", "ai:implementing"]):
		assert _classify([_issue(11279, labels, created_hours_ago=300)], details)["skipped"] == {"not_stalled": 1}, labels
	assert _classify([_issue(11279, ["ai:awaiting-approval"], created_hours_ago=300, title="[skip ai] x")], details)["skipped"] == {"owner_hold": 1}
	recent = {"11279": dict(info, labeled=[{"label": "ai:awaiting-approval", "created_at": _iso(1)}])}
	assert _classify(items, recent)["skipped"] == {"within_budget": 1}
	assert _classify(items, details, active=[11279])["skipped"] == {"active_run": 1}


def test_kind9_attempts_stop_at_max() -> None:
	items, details = _issue_11279([_retry(11279, 501, 14, 777), _retry(11279, 501, 7, 778)])
	entry = _only(_classify(items, details, state=_state_kind9(11279, 2, 7)))
	assert (entry["kind"], entry["stalled_kind"], entry["route"]) == (7, 9, "heal_report")
	# Under the cap it retries; inside the cooldown it waits.
	assert _only(_classify(items, details, state=_state_kind9(11279, 1, 7)))["route"] == "retry_approval"
	assert _only(_classify(items, details, state=_state_kind9(11279, 1, 1)))["route"] == "none"


def test_kind9_lasting_refusals_and_leftover_planning_label() -> None:
	# Refusals the preflight would repeat are person waits, never retried.
	for reason in ("workflow_edits_disabled", "untrusted_author"):
		details = {"11279": {"labeled": [], "comments": [_comment(PLAN_BODY, 30), _owner_approval(20, 501),
			_refusal(11279, 501, reason, 19.9)]}}
		wait = _only(_classify([_issue(11279, ["ai:awaiting-approval"], created_hours_ago=300)], details))
		assert (wait["kind"], wait["waits_on"], wait["route"], wait["reason"]) == (6, "person", "none", f"approval_hold_{reason}")
	# plan.yml could not remove ai:planning after confirming ai:awaiting-approval:
	# the unused approval is still found.
	items, details = _issue_11279()
	leftover = _only(_classify([_issue(11279, ["ai:awaiting-approval", "ai:planning"], created_hours_ago=300)], details))
	assert (leftover["kind"], leftover["route"], leftover["approval_id"]) == (9, "retry_approval", "501")
	# ai:planning alone (no ai:awaiting-approval) is still left alone.
	assert _classify([_issue(11279, ["ai:planning"], created_hours_ago=300)], details)["skipped"] == {"not_stalled": 1}


def test_record_accepts_the_approval_routes_and_kinds() -> None:
	state = wd.record({}, NOW, [{"item": 5, "fp": "0123456789ab", "kind": 8, "route": "restore_awaiting_approval", "outcome": "ok"},
		{"item": 6, "fp": "0123456789ab", "kind": 9, "route": "retry_approval", "outcome": "failed"},
		{"item": 7, "fp": "0123456789ab", "kind": 10, "route": "retry_approval", "outcome": "ok"}])
	assert state["items"]["5:0123456789ab"]["kind"] == 8 and state["items"]["5:0123456789ab"]["attempts"] == 1
	assert state["items"]["6:0123456789ab"]["kind"] == 9 and state["items"]["6:0123456789ab"]["route"] == "retry_approval"
	assert state["items"]["7:0123456789ab"]["kind"] == 0


def test_poller_approval_routes_contract() -> None:
	text = POLLER.read_text(encoding="utf-8")
	for name, default in (("PIPELINE_WATCHDOG_NO_PHASE_MINUTES", "120"), ("PIPELINE_WATCHDOG_APPROVAL_UNUSED_MINUTES", "360")):
		assert f'{name}="${{{name}:-{default}}}"' in text
	body = _function(text, "run_pipeline_watchdog")
	assert body.count("gh api graphql") == 1
	assert "comments(last: 30) { totalCount nodes { databaseId authorAssociation author { login __typename } body createdAt url } } }" in body
	assert 'id: (.databaseId // null), association: (.authorAssociation // ""), author_type: (.author.__typename // "")' in body
	assert "no_phase_minutes: $no_phase, approval_unused_minutes: $approval_unused" in body
	arm = body[body.index("      restore_awaiting_approval|retry_approval)"):body.index("      heal_report)")]
	assert 'elif [ "${pr_reads}" -ge "${max_actions}" ]; then' in arm and "pr_reads=$((pr_reads + 1))" in arm
	assert arm.index('outcome="skip reason=read_cap"') < arm.index("-f 'labels[]=ai:awaiting-approval'")
	assert 'outcome="skip reason=item_closed"' in arm and 'outcome="skip reason=phase_moved"' in arm
	# A label add is idempotent: gh_retry may repeat the POST.
	assert 'pw_label_resp="$(GH_RETRY_IDEMPOTENT=true gh_retry gh api -X POST' in arm
	for label in ("ai:harness-broken", "ai:resolver-escalated", "ai:check-triage-escalated", "ai:workflow-heal-escalated"):
		assert f'"{label}"' in body[body.index("local pw_stop_labels_json="):body.index(": > \"${work_dir}/routed.jsonl\"")]
	assert '[ -z "${pw_label_resp}" ] || ! jq -e \'type == "array" and any(.[]?; (.name // "") == "ai:awaiting-approval")\'' in arm
	assert 'labels/ai%3Aawaiting-approval" >/dev/null 2>&1 || true' in arm and 'outcome="skip reason=stop_label"' in arm
	assert "<!-- ai:pipeline-watchdog-approval-retry:v1 item=${item} approval=${pw_approval_id} -->" in arm
	assert 'select(. == "[auto-approved-by-plan]" or . == "[repro-required]")' in arm
	assert arm.count("wrote=1") == 2
	# The retry marker the poller writes is the one classify reads.
	marker = "<!-- ai:pipeline-watchdog-approval-retry:v1 item=12 approval=34 -->"
	assert wd.APPROVAL_RETRY_MARKER_RE.fullmatch(marker)
	workflow = POLL_WORKFLOW.read_text(encoding="utf-8")
	for name, default in (("PIPELINE_WATCHDOG_NO_PHASE_MINUTES", "120"), ("PIPELINE_WATCHDOG_APPROVAL_UNUSED_MINUTES", "360")):
		assert workflow.count(f"{name}: ${{{{ vars.{name} || '{default}' }}}}") == 3


def test_poller_approval_routes_run(tmp_path: Path) -> None:
	# The route arms themselves, against a fake gh: a restore checks the POST
	# response and undoes it beside a stop label; a retry posts one comment.
	text = POLLER.read_text(encoding="utf-8")
	body = _function(text, "run_pipeline_watchdog")
	start = body.index("    case \"${route}\" in")
	arm = body[body.index("      restore_awaiting_approval|retry_approval)", start):body.index("      heal_report)", start)]
	work = tmp_path / "work"
	work.mkdir()
	(work / "open_items.json").write_text(json.dumps([{"number": 5, "labels": ["ai:awaiting-approval"]}]), encoding="utf-8")
	script = tmp_path / "arm.sh"
	script.write_text(
		'gh_retry() { "$@"; }\n'
		'_safe_gh_jq() { printf \'%s\' "${ISSUE_READ}"; }\n'
		'gh() { printf \'%s\\n\' "$*" >> "${GH_LOG}"; [ "$3" = "POST" ] && printf \'%s\' "${POST_RESPONSE}"; return 0; }\n'
		'max_actions=5; pr_reads=0; wrote=0; outcome=failed; item=5; is_pr=false; age=400\n'
		"pw_stop_labels_json='[\"ai:needs-human\"]'\n"
		'case "${route}" in\n' + arm + '\nesac\n'
		'echo "outcome=${outcome} wrote=${wrote}"\n', encoding="utf-8")

	def run(route: str, row: dict, post_response: str = "", labels: list | None = None) -> tuple[str, list[str]]:
		log = tmp_path / f"gh_{route}.log"
		log.write_text("", encoding="utf-8")
		env = {"PATH": "/usr/bin:/bin", "route": route, "row": json.dumps(row), "work_dir": str(work), "GH_LOG": str(log),
			"GITHUB_REPOSITORY": "o/r", "POST_RESPONSE": post_response,
			"ISSUE_READ": json.dumps({"labels": labels if labels is not None else ["ai:awaiting-approval"], "state": "open"})}
		result = subprocess.run(["bash", str(script)], env=env, text=True, capture_output=True, check=True)
		return result.stdout.strip().splitlines()[-1], log.read_text(encoding="utf-8").splitlines()

	out, calls = run("retry_approval", {"approval_id": "501", "approval_tags": ["[auto-approved-by-plan]", "[bogus]"]})
	assert out == "outcome=ok wrote=1"
	assert calls[0] == "api repos/o/r/issues/5/comments -f body=/approved [auto-approved-by-plan]"
	assert calls[-1] == "<!-- ai:pipeline-watchdog-approval-retry:v1 item=5 approval=501 -->"
	assert "[bogus]" not in "\n".join(calls) and sum(line.startswith("api ") for line in calls) == 1
	out, calls = run("retry_approval", {"approval_id": ""})
	assert out == "outcome=skip reason=no_approval wrote=0" and calls == []
	out, calls = run("retry_approval", {"approval_id": "501"}, labels=["ai:awaiting-approval", "ai:implementing"])
	assert out == "outcome=skip reason=phase_moved wrote=0" and calls == []
	(work / "open_items.json").write_text(json.dumps([{"number": 5, "labels": []}]), encoding="utf-8")
	out, calls = run("restore_awaiting_approval", {}, '[{"name":"ai:awaiting-approval"}]', labels=[])
	assert out == "outcome=ok wrote=1" and calls == ["api -X POST repos/o/r/issues/5/labels -f labels[]=ai:awaiting-approval"]
	out, calls = run("restore_awaiting_approval", {}, "", labels=[])
	assert out == "outcome=failed wrote=1"
	out, calls = run("restore_awaiting_approval", {}, '[{"name":"ai:awaiting-approval"},{"name":"ai:needs-human"}]', labels=[])
	assert out == "outcome=skip reason=stop_label wrote=1"
	assert calls[-1] == "api -X DELETE repos/o/r/issues/5/labels/ai%3Aawaiting-approval"


def test_owner_approval_required_label_is_a_person_wait() -> None:
	# Issue #11770 hold: implement refuses a pipeline /approved on such an issue
	# without a preflight marker unless the owner typed an /approved of the newest
	# plan (`owner_approved_plan`), so kind 9 retries only then; kind 8 never relabels.
	owner_held = [_issue(11279, ["ai:awaiting-approval", "ai:owner-approval-required"], created_hours_ago=300)]
	_, details = _issue_11279()
	retried = _only(_classify(owner_held, details))
	assert (retried["kind"], retried["route"], retried["approval_id"]) == (9, "retry_approval", "501")
	# Automation approvals (pipeline auto-approval, a marker, a poller footer, no
	# GraphQL author data) or an owner approval older than the plan: held.
	plan = _comment(PLAN_BODY, 30, cid=400)
	for comments in ([plan, _comment("/approved [auto-approved-by-plan]\n\nAuto approval.", 20, cid=601)],
			[plan, _owner_approval(20, 602, "/approved [auto-approved-by-plan]")],
			[plan, _owner_approval(20, 603, "/approved\n\n<!-- ai:stall-retry:v1 -->")],
			[plan, _owner_approval(20, 604, "/approved\n\n_Orchestrator: resumed_")],
			[plan, _comment("/approved", 20, cid=605)],
			[_owner_approval(40, 606), plan, _comment("/approved", 20, cid=607)]):
		held = _only(_classify(owner_held, {"11279": {"labeled": [], "comments": comments}}))
		assert (held["kind"], held["waits_on"], held["route"], held["reason"], held["phase"]) == (
			6, "person", "none", "owner_approval_required", "ai:awaiting-approval"), comments
	no_phase = {"11076": {"labeled": [{"label": "ai:planning", "created_at": _iso(10), "removed": True}],
		"comments": [_comment(PLAN_BODY, 10.1, cid=1)]}}
	wait = _only(_classify([_issue(11076, ["ai:owner-approval-required"], created_hours_ago=300)], no_phase))
	assert (wait["kind"], wait["waits_on"], wait["route"], wait["reason"], wait["phase"]) == (
		6, "person", "none", "owner_approval_required", "no_labels")
